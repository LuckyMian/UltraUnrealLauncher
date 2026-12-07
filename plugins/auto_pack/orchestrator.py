"""AutoPack 异步流水线编排器。"""
from __future__ import annotations

import threading
import time
from typing import Any

from PySide6.QtCore import QObject, QEventLoop, QThread, Signal, Slot

from .decision import (
    decide_cook,
    decide_editor_build,
    decide_environment,
    decide_pre_publish,
    decide_project_sync,
    decide_pack_strategy,
    decide_publish,
    decide_runtime_build,
)
from .models import Decision, NodeStatus, PipelineConfig, PipelineContext, PipelineResult, StepId


SOURCE = "自动打包"


class _PipelineTask(QObject):
    step_updated = Signal(int, str, dict)
    log_message = Signal(str, str)
    completed = Signal(dict)

    def __init__(self, context, pipeline: PipelineContext, *, diagnostic: bool, cancel_event: threading.Event) -> None:
        super().__init__()
        self.context = context
        self.pipeline = pipeline
        self.diagnostic = diagnostic
        self.cancel_event = cancel_event

    def _service(self, name: str):
        try:
            return self.context.get_service(name)
        except Exception:
            return None

    def _call(self, service, name: str, *args, **kwargs):
        if service is None:
            return None
        method = service.get(name) if isinstance(service, dict) else getattr(service, name, None)
        if not callable(method):
            return None
        try:
            return method(*args, **kwargs)
        except Exception as exc:
            self._log(f"调用服务 {name} 失败：{exc}", "ERROR")
            return None

    def _log(self, message: str, level: str = "LOG") -> None:
        self.log_message.emit(str(message), level)
        try:
            self.context.append_log(str(message), level=level, source=SOURCE)
        except Exception:
            pass

    def _set_step(self, step: StepId, status: NodeStatus, message: str = "", **details: Any) -> None:
        state = self.pipeline.step_states[step]
        state.status = status
        state.message = message
        state.result.update(details)
        self.step_updated.emit(int(step), status.value, {"message": message, **details})
        if message:
            self._log(f"步骤 {step.display_code} {step.label}：{message}", "ERROR" if status == NodeStatus.FAILED else "LOG")

    def _cancelled(self) -> bool:
        if self.cancel_event.is_set():
            self._set_step(StepId(self.pipeline.step_states[StepId.PROJECT_SYNC].step_id), NodeStatus.PAUSED, "任务已取消")
            return True
        return False

    def _run_worker(self, operation: str, overrides: dict[str, Any] | None = None) -> dict[str, Any] | None:
        oss = self._service("oss.publisher")
        if oss is None:
            self._log("未检测到 OSS 发布管理服务", "ERROR")
            return None
        preset = self.pipeline.preset
        params = self._call(oss, "build_operation_params", preset, operation, overrides or {})
        if params is None:
            return None
        if self.diagnostic and operation in {"build_editor", "stage", "cook", "pack", "pack_dry_run", "publish", "slim_restore"}:
            return {"ok": True, "diagnostic": True, "operation": operation}
        job = self._call(oss, "create_worker_job", None)
        if job is None or not hasattr(job, "completed"):
            return None
        loop = QEventLoop()
        result: dict[str, Any] = {}

        def on_event(event: dict) -> None:
            if isinstance(event, dict):
                if event.get("event") in {"log", "phase"} and event.get("message"):
                    self._log(str(event["message"]), str(event.get("level") or "LOG"))
                if event.get("event") == "error" and event.get("message"):
                    result["error"] = str(event["message"])
                    if event.get("code"):
                        result["code"] = str(event["code"])
                    self._log(str(event["message"]), "ERROR")
                if event.get("event") == "result":
                    result.update(event.get("data") or {})

        def on_done(ok: bool) -> None:
            result["ok"] = bool(ok)
            loop.quit()

        job.event_received.connect(on_event)
        job.completed.connect(on_done)
        credentials = self._call(oss, "get_active_credentials", preset) or {}
        try:
            launcher_root = str(getattr(self.context, "project_root", "") or "")
            if not launcher_root:
                from pathlib import Path
                launcher_root = str(Path(__file__).resolve().parents[2])
            job.start(operation, params, launcher_root, credentials=credentials)
            loop.exec()
        finally:
            try:
                job.shutdown()
            except Exception:
                pass
        return result

    @Slot()
    def run(self) -> None:
        try:
            self._execute()
        except Exception as exc:
            self._log(f"自动打包流水线异常：{exc}", "ERROR")
            self.completed.emit(PipelineResult(False, NodeStatus.FAILED, str(exc)).as_dict())

    def _execute(self) -> None:
        if self._service("oss.publisher") is None:
            self.completed.emit(PipelineResult(False, NodeStatus.FAILED, "未检测到 OSS 发布管理插件，无法执行一键打包").as_dict())
            return
        cfg = self.pipeline.config
        preset = self.pipeline.preset
        oss = self._service("oss.publisher")
        state = self._call(oss, "inspect_project_state", preset) or {}
        self.pipeline.project_state = state

        # 步骤 0
        self._set_step(StepId.EXTERNAL_SYNC, NodeStatus.RUNNING, "检查外部仓库同步配置")
        profile_id = cfg.vcs_profile_id.strip()
        if not profile_id:
            self._set_step(StepId.EXTERNAL_SYNC, NodeStatus.SKIPPED, "未选择外部仓库配置")
        else:
            profiles = self._service("vcs.profiles")
            if profiles is None:
                self._set_step(StepId.EXTERNAL_SYNC, NodeStatus.SKIPPED, "版本控制插件未启用，跳过外部仓库同步")
            else:
                def report_repo_progress(index, total, name, path):
                    self._log(f"?????? {index}/{total}?{name}?{path}?")

                result = self._call(
                    profiles,
                    "sync_profile_repos",
                    profile_id,
                    exclude_paths=[str(state.get("project_root") or preset.get("project_root") or "")],
                    allow_pull=True,
                    on_progress=report_repo_progress,
                    cancel_event=self.cancel_event,
                )
                if not result or result.get("cancelled"):
                    self._set_step(StepId.EXTERNAL_SYNC, NodeStatus.PAUSED, "外部仓库同步已取消或未完成", result=result or {})
                    self._finish(False, NodeStatus.PAUSED, "外部仓库同步暂停")
                    return
                if result.get("blocked"):
                    self._set_step(StepId.EXTERNAL_SYNC, NodeStatus.PAUSED, result.get("error") or "外部仓库需要人工处理", result=result)
                    self._finish(False, NodeStatus.PAUSED, result.get("error") or "外部仓库同步暂停")
                    return
                self._set_step(StepId.EXTERNAL_SYNC, NodeStatus.SUCCESS, "外部仓库同步完成", result=result)
        if self.cancel_event.is_set():
            self._finish(False, NodeStatus.PAUSED, "任务已取消")
            return

        # 步骤 1
        self._set_step(StepId.ENVIRONMENT, NodeStatus.RUNNING, "正在检查引擎和 MSVC")
        engine = self._service("engine.discovery")
        toolchains = self._service("engine.toolchains")
        preset_engine = str(preset.get("engine_dir") or "")
        if preset_engine:
            inspected = self._call(engine, "inspect_engine", preset_engine)
            if inspected:
                state["engine"] = inspected
        elif state.get("has_uproject"):
            resolved = self._call(engine, "resolve_project_engine", state.get("uproject_path") or state.get("project_root") or "", "")
            if isinstance(resolved, tuple):
                state["engine"] = resolved[0] or {}
                state["engine_association"] = resolved[1] or state.get("engine_association", "")
                state["engine_resolve_error"] = resolved[2]
        engines = self._call(engine, "scan_engines") if engine else None
        engine_rows = engines.get("engines", []) if isinstance(engines, dict) else []
        toolchain_rows = self._call(toolchains, "discover_toolchains") if toolchains else []
        env_decision = decide_environment(preset, state, engines=engine_rows, toolchains=toolchain_rows or [])
        if not env_decision.ok:
            self._set_step(StepId.ENVIRONMENT, NodeStatus.FAILED, env_decision.reason)
            self._finish(False, NodeStatus.FAILED, env_decision.reason)
            return
        self._set_step(StepId.ENVIRONMENT, NodeStatus.SUCCESS, env_decision.reason)

        # 步骤 2
        self._set_step(StepId.PROJECT_SYNC, NodeStatus.RUNNING, "正在检查项目目录和 SVN 状态")
        project_decision = decide_project_sync(state)
        checker = self._service("vcs.checker")
        restored_project = False
        if project_decision.action in {"slim_restore", "revert_and_update"}:
            self._log(
                "检测到项目被清理/缺少核心文件，先执行 SVN 还原（slim_restore / svn revert -R）再继续同步远端…",
                "LOG",
            )
            result = self._run_worker("slim_restore")
            if not result or result.get("ok") is False:
                self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, "项目初始化/SVN 还原失败", result=result or {})
                self._finish(False, NodeStatus.FAILED, "项目初始化/SVN 还原失败")
                return
            restored_project = True
            state = self._call(oss, "inspect_project_state", preset) or state
            project_decision = decide_project_sync(state)
        if project_decision.action in {"revert_and_update", "ready", "update", "cleanup_and_reinspect", "pause"} and checker is not None:
            root = str(state.get("project_root") or preset.get("project_root") or "")
            checked = self._call(checker, "inspect_svn_repo", root, include_remote=True) or state
            local_changes = list(checked.get("local_changes") or []) if isinstance(checked, dict) else []
            # 若工作副本缺失文件（状态全为 '!' missing 且无其他修改），自动先执行 SVN 还原再重新检查
            if local_changes and all(
                isinstance(item, dict) and str(item.get("status") or item.get("item") or "").strip().lower() in {"!", "missing"}
                for item in local_changes
            ):
                self._log(f"检测到工作副本有 {len(local_changes)} 项缺失文件（!），先自动执行 SVN 还原…", "LOG")
                restore_res = self._run_worker("slim_restore")
                if not restore_res or restore_res.get("ok") is False:
                    self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, "缺失文件 SVN 还原失败", result=restore_res or {})
                    self._finish(False, NodeStatus.FAILED, "缺失文件 SVN 还原失败")
                    return
                restored_project = True
                state = self._call(oss, "inspect_project_state", preset) or state
                checked = self._call(checker, "inspect_svn_repo", root, include_remote=True) or state
            project_decision = decide_project_sync({**state, **checked})
            if project_decision.action == "cleanup_and_reinspect":
                self._call(checker, "cleanup_svn_repo", root)
                checked = self._call(checker, "inspect_svn_repo", root, include_remote=True) or checked
                project_decision = decide_project_sync({**state, **checked})
            if project_decision.action == "update":
                updated = self._call(checker, "update_svn_repo", root)
                if not updated or not updated.get("ok"):
                    project_decision = project_decision.__class__(False, "pause", updated.get("error", "SVN 更新后存在冲突") if updated else "SVN 更新失败", NodeStatus.PAUSED, {"result": updated or {}})
            if project_decision.status == NodeStatus.PAUSED:
                self._set_step(StepId.PROJECT_SYNC, NodeStatus.PAUSED, project_decision.reason, **project_decision.details)
                self._finish(False, NodeStatus.PAUSED, project_decision.reason)
                return
        if project_decision.status == NodeStatus.FAILED:
            self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, project_decision.reason)
            self._finish(False, NodeStatus.FAILED, project_decision.reason)
            return
        sync_msg = project_decision.reason
        if restored_project and "还原" not in sync_msg:
            sync_msg = f"已完成 SVN 还原，{sync_msg}"
        self._set_step(StepId.PROJECT_SYNC, NodeStatus.SKIPPED if project_decision.status == NodeStatus.SKIPPED else NodeStatus.SUCCESS, sync_msg)

        # 步骤 3
        state = self._call(oss, "inspect_project_state", preset) or state
        editor_state = dict(state.get("editor", state))
        binary_service = self._service("engine.binary_status")
        engine_info = state.get("engine") if isinstance(state.get("engine"), dict) else {}
        engine_path = str(engine_info.get("path") or preset.get("engine_dir") or "")
        if binary_service is not None and engine_path and editor_state.get("modules_build_id"):
            manifest_info = self._call(binary_service, "editor_manifest", engine_path)
            if isinstance(manifest_info, tuple) and len(manifest_info) >= 2:
                editor_state["build_id_match"] = bool(manifest_info[1]) and manifest_info[1] == editor_state.get("modules_build_id")
        editor_decision = decide_editor_build(editor_state)
        self._set_step(StepId.EDITOR_BUILD, NodeStatus.RUNNING if editor_decision.action == "build_editor" else editor_decision.status, editor_decision.reason)
        if editor_decision.action == "build_editor":
            built = self._run_worker("build_editor")
            if not built or built.get("ok") is False:
                self._set_step(StepId.EDITOR_BUILD, NodeStatus.FAILED, "Editor 编译失败", result=built or {})
                self._finish(False, NodeStatus.FAILED, "Editor 编译失败")
                return
            self.pipeline.did_build_editor = True
            self._set_step(StepId.EDITOR_BUILD, NodeStatus.SUCCESS, "Editor 编译完成")

        # 步骤 4
        runtime = state.get("runtime", state)
        cooked = state.get("cooked", {})
        runtime_decision = decide_runtime_build(runtime, did_build_editor=self.pipeline.did_build_editor, cooked_exists=bool(cooked.get("target_exists")))
        self._set_step(StepId.RUNTIME_BUILD, runtime_decision.status, runtime_decision.reason)
        if runtime_decision.action in {"stage_skip_cook", "stage_with_cook"}:
            staged = self._run_worker("stage", {"skip_cook": runtime_decision.action == "stage_skip_cook"})
            if not staged or staged.get("ok") is False:
                self._set_step(StepId.RUNTIME_BUILD, NodeStatus.FAILED, "运行时构建失败", result=staged or {})
                self._finish(False, NodeStatus.FAILED, "运行时构建失败")
                return
            self.pipeline.full_cook_done_in_stage = runtime_decision.action == "stage_with_cook"
            self._set_step(StepId.RUNTIME_BUILD, NodeStatus.SUCCESS, "运行时构建完成")

        # 步骤 5
        cook_decision = decide_cook(state, preset, full_cook_done_in_stage=self.pipeline.full_cook_done_in_stage)
        self._set_step(StepId.COOK, cook_decision.status, cook_decision.reason)
        if cook_decision.action in {"full_cook", "incremental_cook"}:
            cooked_result = self._run_worker("cook", cook_decision.details)
            if not cooked_result or cooked_result.get("ok") is False:
                self._set_step(StepId.COOK, NodeStatus.FAILED, "Cook 失败", result=cooked_result or {})
                self._finish(False, NodeStatus.FAILED, "Cook 失败")
                return
            self._set_step(StepId.COOK, NodeStatus.SUCCESS, "Cook 完成")

        # 步骤 6
        self._set_step(StepId.PREVIEW, NodeStatus.RUNNING, "正在生成打包预览并判断策略")
        compatible_decision = decide_pack_strategy(state, {}, preset)
        if compatible_decision.action == "full":
            preview = self._run_worker("pack_dry_run", {"strategy": "full"}) or {}
        else:
            preview = self._run_worker("pack_dry_run", {"strategy": "patch"}) or {}
            if preview and preview.get("ok") is False and preview.get("code") == "ERR_SHADOWED_SENSITIVE_DELETE":
                self._log("PATCH 预览检测到敏感非资产删除，自动切换为 COMPACT 策略重新预览…", "LOG")
                preview = self._run_worker("pack_dry_run", {"strategy": "compact"}) or {}
                if preview and preview.get("ok") is not False:
                    compatible_decision = Decision(
                        True,
                        "compact",
                        "检测到敏感非资产删除，自动切换为 COMPACT 合包",
                        NodeStatus.SUCCESS,
                        {"strategy": "compact"},
                    )
            elif preview and preview.get("ok") is not False:
                compatible_decision = decide_pack_strategy(state, preview, preset)
                if compatible_decision.action == "compact":
                    preview = self._run_worker("pack_dry_run", {"strategy": "compact"}) or preview
        if not preview or preview.get("ok") is False:
            err_msg = str((preview or {}).get("error") or "打包预览失败")
            self._set_step(StepId.PREVIEW, NodeStatus.FAILED, err_msg, preview=preview or {})
            self._finish(False, NodeStatus.FAILED, err_msg)
            return
        if compatible_decision.status == NodeStatus.PAUSED:
            self._set_step(StepId.PREVIEW, NodeStatus.PAUSED, compatible_decision.reason, preview=preview)
            self.pipeline.preview = preview
            self._finish(False, NodeStatus.PAUSED, compatible_decision.reason)
            return
        self.pipeline.effective_strategy = compatible_decision.details.get("strategy") or compatible_decision.action
        self.pipeline.preview = preview
        self._set_step(StepId.PREVIEW, NodeStatus.SUCCESS, f"策略 {str(self.pipeline.effective_strategy).upper()}，{compatible_decision.reason}", preview=preview)
        if not cfg.auto_continue_after_preview and not self.diagnostic:
            self._set_step(StepId.PREVIEW, NodeStatus.PAUSED, "预览完成，等待用户确认后继续")
            self._finish(False, NodeStatus.PAUSED, "预览完成，等待用户确认")
            return
        if self.diagnostic:
            self._finish(True, NodeStatus.SUCCESS, "预检诊断完成")
            return

        # 步骤 7
        self._set_step(StepId.PACK, NodeStatus.RUNNING, "正在执行本地打包")
        packed = self._run_worker("pack", {"strategy": self.pipeline.effective_strategy})
        if not packed or packed.get("ok") is False:
            err_msg = str((packed or {}).get("error") or "本地打包失败")
            self._set_step(StepId.PACK, NodeStatus.FAILED, err_msg, result=packed or {})
            self._finish(False, NodeStatus.FAILED, err_msg)
            return
        version = str(packed.get("version") or preview.get("version") or "")
        self._set_step(StepId.PACK, NodeStatus.SUCCESS, f"本地打包完成（版本 {version or '未知'}）", result=packed)

        # 步骤 8a / 8b（并行关系）：发布前检查（暂留未开发，不阻塞发布）与执行发布
        pre_check = decide_pre_publish(cfg.pack_mode.value)
        self._set_step(StepId.PRE_PUBLISH, pre_check.status, pre_check.reason, version=version, **pre_check.details)

        publish_decision = decide_publish(cfg.pack_mode.value)
        if publish_decision.action != "publish":
            self._set_step(StepId.PUBLISH, publish_decision.status, publish_decision.reason, version=version, **publish_decision.details)
            self._finish(True, NodeStatus.SUCCESS, f"本地打包完成（版本 {version or '未知'}）", version=version)
            return

        if self.cancel_event.is_set():
            self._set_step(StepId.PUBLISH, NodeStatus.PAUSED, "任务已取消", version=version)
            self._finish(False, NodeStatus.PAUSED, "任务已取消", version=version)
            return

        self._set_step(StepId.PUBLISH, NodeStatus.RUNNING, "正在执行发布…", version=version)
        publish_overrides = {"version": version} if version else {}
        published = self._run_worker("publish", publish_overrides)
        if not published or published.get("ok") is False:
            err_msg = str((published or {}).get("error") or "发布失败")
            self._set_step(StepId.PUBLISH, NodeStatus.FAILED, err_msg, version=version, result=published or {})
            self._finish(False, NodeStatus.FAILED, err_msg, version=version)
            return

        pub_version = str(published.get("version") or version or "")
        targets = published.get("targets") if isinstance(published.get("targets"), dict) else None
        if targets:
            target_labels = {"local": "本地存储", "cloud": "云端存储"}
            target_summary = " + ".join(target_labels.get(str(k), str(k)) for k in targets.keys())
            done_msg = f"发布完成（版本 {pub_version or '未知'} · {target_summary}）"
        else:
            done_msg = f"发布完成（版本 {pub_version or '未知'}）"
        self._set_step(StepId.PUBLISH, NodeStatus.SUCCESS, done_msg, version=pub_version, result=published)
        self._finish(True, NodeStatus.SUCCESS, done_msg, version=pub_version)

    def _finish(self, ok: bool, status: NodeStatus, message: str, *, version: str = "") -> None:
        result = PipelineResult(ok, status, message, str(self.pipeline.effective_strategy or ""), version, {
            int(step): state.__dict__.copy() if hasattr(state, "__dict__") else {
                "status": state.status.value,
                "message": state.message,
                "reason": state.reason,
                "result": dict(state.result),
            } for step, state in self.pipeline.step_states.items()
        }, dict(self.pipeline.preview))
        self.completed.emit(result.as_dict())


class AutoPackOrchestrator(QObject):
    """拥有线程、取消事件和断点状态的流水线控制器。"""

    step_updated = Signal(int, str, dict)
    log_message = Signal(str, str)
    completed = Signal(dict)
    running_changed = Signal(bool)

    def __init__(self, context, parent=None) -> None:
        super().__init__(parent)
        self.context = context
        self.thread: QThread | None = None
        self.task: _PipelineTask | None = None
        self.cancel_event = threading.Event()
        self.pipeline: PipelineContext | None = None
        self._last_config: PipelineConfig | None = None
        self._last_preset: dict[str, Any] = {}

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.isRunning()

    def start(self, preset: dict[str, Any], config: PipelineConfig | None = None, *, diagnostic: bool = False) -> bool:
        if self.running:
            return False
        self.cancel_event.clear()
        self._last_config = config or PipelineConfig()
        self._last_preset = dict(preset or {})
        self.pipeline = PipelineContext(config=self._last_config, preset=self._last_preset)
        self.thread = QThread(self)
        self.task = _PipelineTask(self.context, self.pipeline, diagnostic=diagnostic, cancel_event=self.cancel_event)
        self.task.moveToThread(self.thread)
        self.thread.started.connect(self.task.run)
        self.task.step_updated.connect(self.step_updated)
        self.task.log_message.connect(self.log_message)
        self.task.completed.connect(self._completed)
        self.task.completed.connect(self.thread.quit)
        self.thread.finished.connect(self._thread_finished)
        self.running_changed.emit(True)
        self.thread.start()
        return True

    def continue_current(self) -> bool:
        if self.running or not self.pipeline:
            return False
        return self.start(self._last_preset, self._last_config)

    def run_diagnostic(self, preset: dict[str, Any], config: PipelineConfig | None = None) -> bool:
        return self.start(preset, config, diagnostic=True)

    def cancel(self) -> None:
        self.cancel_event.set()

    def _completed(self, result: dict) -> None:
        self.completed.emit(result)

    def _thread_finished(self) -> None:
        if self.task is not None:
            self.task.deleteLater()
        if self.thread is not None:
            self.thread.deleteLater()
        self.task = None
        self.thread = None
        self.running_changed.emit(False)

    def shutdown(self) -> None:
        self.cancel()
        if self.thread is not None and self.thread.isRunning():
            self.thread.quit()
            self.thread.wait(2000)
        self.task = None
        self.thread = None
