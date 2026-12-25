"""AutoPack 异步流水线编排器。"""
from __future__ import annotations

import inspect
from pathlib import Path
import re
import threading
import subprocess
import time
from typing import Any
from uuid import uuid4

from PySide6.QtCore import QObject, QEventLoop, QThread, QTimer, Signal, Slot

from .diagnostics import RunLog, redact, retryable, sample
from .process_cleanup import cleanup_residual_processes
from .decision import (
    decide_cook,
    decide_editor_build,
    decide_environment,
    decide_fallback_pack_strategy,
    decide_pre_publish,
    decide_project_sync,
    decide_pack_strategy,
    decide_publish,
    decide_runtime_build,
    decide_slim,
)
from .models import (
    Decision,
    NodeStatus,
    PackMode,
    PipelineConfig,
    PipelineContext,
    PipelineResult,
    SLIM_MODE_LABELS,
    StepId,
)
from .pre_check import run_pre_checks
from .timing_estimator import PipelineTimingPlan, estimate_pipeline_plan
from .timing_store import TimingLogStore, now_iso


SOURCE = "自动打包"


def _format_bytes(size: int) -> str:
    value = float(max(0, int(size)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{value:.2f} TB"


class _PipelineTask(QObject):
    step_updated = Signal(int, str, dict)
    step_progress = Signal(int, dict)
    plan_updated = Signal(dict)
    log_message = Signal(str, str)
    completed = Signal(dict)
    first_pack_confirmation_requested = Signal(dict)

    def __init__(
        self,
        context,
        pipeline: PipelineContext,
        *,
        diagnostic: bool,
        cancel_event: threading.Event,
        timing_store: TimingLogStore | None = None,
        first_pack_confirmer=None,
        has_first_pack_ui: bool = False,
    ) -> None:
        super().__init__()
        self.context = context
        self.pipeline = pipeline
        self.diagnostic = diagnostic
        self.cancel_event = cancel_event
        self.timing_store = timing_store
        self.first_pack_confirmer = first_pack_confirmer
        self.has_first_pack_ui = bool(has_first_pack_ui)
        self._current_step: StepId | None = None
        self._run_id: str = uuid4().hex
        self.journal = RunLog(getattr(context, 'project_root', '.'), self._run_id)
        self._run_started_monotonic: float = time.monotonic()
        self._run_started_iso: str = now_iso()
        self._timing_plan: PipelineTimingPlan | None = None
        self._baseline_probe_attempted: bool = False
        self._job_lock = threading.Lock()
        self._active_job: Any = None
        self._active_loop: QEventLoop | None = None
        self._finish_cleanup_done: bool = False

    def _build_process_cleanup_targets(self, *, wc_root: str = "") -> dict[str, Any]:
        preset = self.pipeline.preset or {}
        state = self.pipeline.project_state or {}
        project_root = str(state.get("project_root") or preset.get("project_root") or "").strip()
        uproject_path = str(state.get("uproject_path") or preset.get("uproject_path") or "").strip()
        output_dirs = [
            str(v).strip()
            for v in (
                preset.get("release_dir"),
                preset.get("staging_dir"),
                preset.get("output_dir"),
                preset.get("local_store_dir"),
            )
            if str(v or "").strip()
        ]
        return {
            "project_root": project_root,
            "uproject_path": uproject_path,
            "wc_root": str(wc_root or project_root).strip(),
            "output_dirs": output_dirs,
        }

    def _run_residual_process_cleanup(
        self,
        *,
        trigger: str,
        include_gui_editor: bool,
        wc_root: str = "",
        budget_sec: float = 8.0,
        wait_handle_release_sec: float = 0.0,
    ) -> dict[str, Any]:
        """执行第二层定向残留进程清理；预检诊断模式不强杀任何外部进程。"""
        if self.diagnostic:
            return {"trigger": trigger, "skipped": True, "reason": "diagnostic"}
        targets = self._build_process_cleanup_targets(wc_root=wc_root)
        try:
            report = cleanup_residual_processes(
                trigger=trigger,
                project_root=targets["project_root"],
                uproject_path=targets["uproject_path"],
                wc_root=targets["wc_root"],
                output_dirs=targets["output_dirs"],
                include_gui_editor=include_gui_editor,
                budget_sec=budget_sec,
                wait_handle_release_sec=wait_handle_release_sec,
                journal=self.journal,
            )
        except Exception as exc:
            report = {
                "trigger": trigger,
                "skipped": False,
                "error": str(exc),
                "terminated_pids": [],
                "warnings": [f"进程清理异常：{exc}"],
            }
        terminated = report.get("terminated_pids") or []
        if terminated:
            self._log(f"残留进程清理（{trigger}）已终止 {len(terminated)} 个进程：{terminated}", "WARNING")
        for warn in (report.get("warnings") or [])[:5]:
            self._log(f"进程清理提示：{warn}", "WARNING")
        return report

    @staticmethod
    def _build_cleanup_failure_payload(
        cleanup_res: dict[str, Any] | None,
        *,
        process_cleanup: dict[str, Any] | None = None,
        orig_error: str = "",
    ) -> tuple[str, dict[str, Any]]:
        data = cleanup_res if isinstance(cleanup_res, dict) else {}
        raw_err = str(data.get("error") or data.get("stderr") or orig_error or "svn cleanup 失败").strip()
        error_codes = [str(c).upper() for c in (data.get("error_codes") or []) if str(c).strip()]
        if not error_codes and raw_err:
            for m in re.finditer(r"\bE\d{6}\b", raw_err, re.IGNORECASE):
                code = m.group(0).upper()
                if code not in error_codes:
                    error_codes.append(code)

        raw_rel_paths = [str(p).strip() for p in (data.get("blocked_rel_paths") or []) if str(p).strip()]
        blocked_files = raw_rel_paths[:10]
        blocked_files_truncated = len(raw_rel_paths) > 10

        access_denied = bool(data.get("access_denied")) or ("E720005" in error_codes) or (
            "access is denied" in raw_err.lower() or "拒绝访问" in raw_err
        )
        readonly_cleared = [str(p) for p in (data.get("readonly_cleared") or []) if str(p).strip()]
        cleanup_attempts = int(data.get("attempts") or data.get("cleanup_attempts") or 1)
        orig_summary = redact(orig_error or raw_err).strip()
        orig_summary = re.sub(r"\s+", " ", orig_summary)[:240]

        parts: list[str] = ["SVN 工作副本根目录清理失败"]
        if error_codes:
            parts.append(f"（{'/'.join(error_codes[:4])}）")
        if blocked_files:
            sample_files = "、".join(blocked_files[:2])
            suffix = f" 等 {len(raw_rel_paths)} 项" if len(raw_rel_paths) > 2 else ""
            parts.append(f"：阻塞文件 {sample_files}{suffix}")
        elif orig_summary:
            parts.append(f"：{orig_summary}")
        message = redact("".join(parts))
        if len(message) > 240:
            message = message[:237] + "..."

        fields: dict[str, Any] = {
            "failure_kind": "svn_lock_cleanup_failed",
            "error_codes": error_codes,
            "blocked_files": blocked_files,
            "blocked_files_truncated": blocked_files_truncated,
            "cleanup_attempts": cleanup_attempts,
            "access_denied": access_denied,
            "readonly_cleared": readonly_cleared,
            "process_cleanup": dict(process_cleanup or {}),
            "original_error_summary": orig_summary,
            "cleanup_result": data,
        }
        return message, fields

    def _call_with_optional_kwargs(self, service, name: str, *args, optional_kwargs: dict[str, Any]) -> Any:
        """按服务方法签名兼容透传可选关键字参数（及 cancel_event）。"""
        if service is None:
            return None
        method = service.get(name) if isinstance(service, dict) else getattr(service, name, None)
        if not callable(method):
            return None
        call_kwargs: dict[str, Any] = {}
        try:
            params = inspect.signature(method).parameters
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            for k, v in optional_kwargs.items():
                if has_var_kw or k in params:
                    call_kwargs[k] = v
            if "cancel_event" not in call_kwargs and (has_var_kw or "cancel_event" in params):
                call_kwargs["cancel_event"] = self.cancel_event
        except (TypeError, ValueError):
            pass
        try:
            return method(*args, **call_kwargs)
        except Exception as exc:
            self._log(f"调用服务 {name} 失败：{exc}", "ERROR")
            return None

    def _cleanup_repo_root_strict(
        self,
        checker,
        root: str,
        *,
        reason: str,
        orig_error: str = "",
    ) -> dict[str, Any]:
        """对 SVN 仓库根目录执行严格清理（前置清理残留进程 + 校验返回值 + 失败结构化落盘）。"""
        resolved_root = ""
        if checker is not None:
            cand_root = self._call_cancellable(checker, "resolve_svn_wc_root", root)
            if isinstance(cand_root, str) and cand_root.strip():
                resolved_root = cand_root.strip()
        wc_root = resolved_root or str(root)

        proc_report_box: dict[str, Any] = {}

        def _pre_hook(target_wc: str) -> dict[str, Any]:
            rep = self._run_residual_process_cleanup(
                trigger=f"pre_cleanup:{reason}",
                include_gui_editor=True,
                wc_root=target_wc or wc_root,
                budget_sec=8.0,
                wait_handle_release_sec=2.0,
            )
            proc_report_box["report"] = rep
            return rep

        method = checker.get("cleanup_svn_repo") if isinstance(checker, dict) else getattr(checker, "cleanup_svn_repo", None)
        supports_hook = False
        if callable(method):
            try:
                params = inspect.signature(method).parameters
                supports_hook = "pre_cleanup_hook" in params or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
                )
            except (TypeError, ValueError):
                supports_hook = False

        if not supports_hook:
            _pre_hook(wc_root)

        res = self._call_with_optional_kwargs(
            checker,
            "cleanup_svn_repo",
            wc_root,
            optional_kwargs={
                "auto_clear_readonly": True,
                "pre_cleanup_hook": _pre_hook,
            },
        )
        data = res if isinstance(res, dict) else {"ok": bool(res), "error": "" if res else "svn cleanup 未返回有效结果"}
        self.journal.write(
            "svn.log",
            action="cleanup_strict",
            reason=reason,
            wc_root=redact(str(data.get("wc_root") or wc_root)),
            ok=bool(data.get("ok")),
            cancelled=bool(data.get("cancelled")),
            attempts=int(data.get("attempts") or 1),
            error_codes=list(data.get("error_codes") or []),
            blocked_rel_paths=list(data.get("blocked_rel_paths") or [])[:10],
            readonly_cleared=list(data.get("readonly_cleared") or []),
            error=redact(str(data.get("error") or "")),
        )
        if self.cancel_event.is_set() or data.get("cancelled"):
            return {"ok": False, "cancelled": True, "wc_root": wc_root, "result": data}
        if data.get("ok"):
            return {
                "ok": True,
                "cancelled": False,
                "wc_root": str(data.get("wc_root") or wc_root),
                "result": data,
                "process_cleanup": proc_report_box.get("report") or {},
            }
        message, failure_fields = self._build_cleanup_failure_payload(
            data,
            process_cleanup=proc_report_box.get("report") or {},
            orig_error=orig_error,
        )
        return {
            "ok": False,
            "cancelled": False,
            "wc_root": str(data.get("wc_root") or wc_root),
            "message": message,
            "failure_fields": failure_fields,
            "result": data,
        }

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

    def _call_cancellable(self, service, name: str, *args, **kwargs):
        """调用服务方法，并在对方签名支持时自动透传 cancel_event。"""
        if service is None:
            return None
        method = service.get(name) if isinstance(service, dict) else getattr(service, name, None)
        if not callable(method):
            return None
        call_kwargs = dict(kwargs)
        if "cancel_event" not in call_kwargs:
            try:
                sig = inspect.signature(method)
                params = sig.parameters
                if "cancel_event" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                    call_kwargs["cancel_event"] = self.cancel_event
            except (TypeError, ValueError):
                pass
        try:
            return method(*args, **call_kwargs)
        except Exception as exc:
            self._log(f"调用服务 {name} 失败：{exc}", "ERROR")
            return None

    def request_cancel_active_job(self, *, force_shutdown: bool = False) -> None:
        """线程安全地向当前运行中的 WorkerJob 发出取消或强制进程树清理请求。"""
        with self._job_lock:
            job = self._active_job
        if job is None:
            return
        ext_fn = getattr(job, "request_cancel_external", None)
        if callable(ext_fn):
            try:
                ext_fn(force=force_shutdown)
                return
            except Exception:
                pass
        if force_shutdown:
            shutdown_fn = getattr(job, "shutdown", None)
            if callable(shutdown_fn):
                try:
                    shutdown_fn()
                except Exception:
                    pass
        else:
            cancel_fn = getattr(job, "cancel", None)
            if callable(cancel_fn):
                try:
                    cancel_fn()
                except Exception:
                    pass

    def _log(self, message: str, level: str = "LOG") -> None:
        self.journal.write('task.log', level=level, message=redact(message))
        self.log_message.emit(str(message), level)
        try:
            self.context.append_log(str(message), level=level, source=SOURCE)
        except Exception:
            pass

    def _apply_timing_plan(self, state: dict[str, Any], *, preserve_done: bool = False) -> None:
        """生成或刷新 12 步计划耗时并通知 UI。"""
        ext_count = 0
        profile_id = self.pipeline.config.vcs_profile_id.strip()
        if profile_id:
            profiles = self._service("vcs.profiles")
            profile = self._call(profiles, "get_profile", profile_id) if profiles is not None else None
            if isinstance(profile, dict):
                root = str(state.get("project_root") or self.pipeline.preset.get("project_root") or "").casefold()
                ext_count = sum(
                    1
                    for r in (profile.get("repos") or [])
                    if isinstance(r, dict) and r.get("enabled", True) and str(r.get("path") or "").casefold() != root
                )
        plan = estimate_pipeline_plan(
            self.pipeline.config,
            self.pipeline.preset,
            state,
            history_store=self.timing_store,
            external_repo_count=ext_count,
        )
        if preserve_done and self._timing_plan is not None:
            for step in StepId:
                st = self.pipeline.step_states[step]
                if st.status in {NodeStatus.SUCCESS, NodeStatus.SKIPPED, NodeStatus.FAILED, NodeStatus.PAUSED}:
                    old_plan = self._timing_plan.step_plan(step)
                    if old_plan is not None:
                        plan.steps[step] = old_plan
            plan.planned_total_sec = round(sum(item.planned_sec for item in plan.steps.values()), 2)
        self._timing_plan = plan
        for step, step_plan in plan.steps.items():
            st = self.pipeline.step_states[step]
            st.planned_seconds = step_plan.planned_sec
            if not st.sub_mode and step_plan.sub_mode:
                st.sub_mode = step_plan.sub_mode
        self.plan_updated.emit(plan.as_dict())

    def _set_step(self, step: StepId, status: NodeStatus, message: str = "", **details: Any) -> None:
        self._current_step = step
        state = self.pipeline.step_states[step]
        now_mono = time.monotonic()
        sub_mode = details.pop("sub_mode", None)
        metrics = details.pop("metrics", None)
        if isinstance(sub_mode, str) and sub_mode.strip():
            state.sub_mode = sub_mode.strip()
        if isinstance(metrics, dict) and metrics:
            state.metrics.update(metrics)

        if status == NodeStatus.RUNNING:
            if state.started_at is None or state.status != NodeStatus.RUNNING:
                state.started_at = now_mono
                state.started_at_iso = now_iso()
                state.elapsed_seconds = None
        elif status == NodeStatus.SKIPPED:
            if state.started_at is None:
                state.started_at = now_mono
                state.started_at_iso = now_iso()
            state.elapsed_seconds = 0.0
            state.finished_at_iso = now_iso()
        elif status in {NodeStatus.SUCCESS, NodeStatus.FAILED, NodeStatus.PAUSED}:
            if state.started_at is not None:
                state.elapsed_seconds = round(max(0.0, now_mono - state.started_at), 3)
            else:
                state.started_at = now_mono
                state.started_at_iso = now_iso()
                state.elapsed_seconds = 0.0
            state.finished_at_iso = now_iso()

        state.status = status
        state.message = message
        state.result.update(details)
        payload = {
            "message": message,
            "elapsed_seconds": state.elapsed_seconds,
            "planned_seconds": state.planned_seconds,
            "sub_mode": state.sub_mode,
            "started_at": state.started_at,
            **details,
        }
        self.step_updated.emit(int(step), status.value, payload)
        if message:
            self._log(f"步骤 {step.display_code} {step.label}：{message}", "ERROR" if status == NodeStatus.FAILED else "LOG")

    def _skip_if_disabled(self, step: StepId) -> bool:
        if not self.pipeline.config.is_step_enabled(step):
            self._set_step(step, NodeStatus.SKIPPED, "用户已取消勾选，跳过此步骤", skipped_by_user=True)
            return True
        return False

    def _abort_if_cancelled(self, step: StepId, *, version: str = "") -> bool:
        if self.cancel_event.is_set():
            self._set_step(step, NodeStatus.PAUSED, "任务已取消")
            self._finish(False, NodeStatus.PAUSED, "任务已取消", version=version, interrupted_step=step)
            return True
        return False

    def _baseline_pack_overrides(self) -> dict[str, Any]:
        if not self.pipeline.baseline_probe_done:
            return {}
        return {
            "baseline_probe_done": True,
            "baseline_version": self.pipeline.baseline_version,
            "baseline_version_source": self.pipeline.baseline_version_source,
        }

    def _ensure_baseline_version(self, step: StepId) -> bool:
        """按 本地存储 → 云端 OSS → 本地 Release 三级探测基准版本号；三条均未命中时提示首次打包。"""
        if self._baseline_probe_attempted or self.pipeline.baseline_probe_done:
            return True
        self._baseline_probe_attempted = True
        oss = self._service("oss.publisher")
        if oss is None:
            return True
        resolver = oss.get("resolve_baseline_version") if isinstance(oss, dict) else getattr(oss, "resolve_baseline_version", None)
        if not callable(resolver):
            return True

        preset = self.pipeline.preset
        credentials = self._call(oss, "get_active_credentials", preset) or {}
        probe = self._call(oss, "resolve_baseline_version", preset, credentials=credentials)
        if not isinstance(probe, dict):
            return True

        version = str(probe.get("version") or "").strip()
        if version:
            source = probe.get("source")
            source_label = str(probe.get("source_label") or source or "存储")
            self.pipeline.baseline_version = version
            self.pipeline.baseline_version_source = str(source) if source else None
            self.pipeline.baseline_probe_done = True
            self._log(f"版本号基线探测命中{source_label}：当前版本 {version}", "LOG")
            return True

        project_name = str(
            self.pipeline.project_state.get("project_name")
            or preset.get("project_name")
            or preset.get("prefix")
            or ""
        ).strip()
        self._log("本地存储、云端 OSS 与本地 Release 均未检测到历史版本号，判定为第一次打包（初始版本 1.00）", "LOG")

        if self.diagnostic or self.pipeline.config.unattended:
            self.pipeline.baseline_version = ""
            self.pipeline.baseline_version_source = None
            self.pipeline.baseline_probe_done = True
            return True

        message = str(probe.get("first_pack_message") or "").strip()
        if not message:
            name_part = f"项目「{project_name}」" if project_name else "当前项目"
            message = f"本地存储、云端 OSS 与本地 Release 均未检测到{name_part}的历史版本号，将判定为第一次打包（初始版本 1.00）。\n\n点击「继续打包」将继续执行。"
        payload = {
            "project_name": project_name,
            "message": message,
            "probe": probe,
        }

        confirmed = True
        if callable(self.first_pack_confirmer):
            try:
                confirmed = bool(self.first_pack_confirmer(payload))
            except Exception as exc:
                self._log(f"首次打包确认回调异常，按继续执行处理：{exc}", "WARNING")
                confirmed = True
        elif self.has_first_pack_ui:
            wait_event = threading.Event()
            box = {"confirmed": True}
            self.first_pack_confirmation_requested.emit({**payload, "_event": wait_event, "_box": box})
            while not wait_event.wait(0.05):
                if self.cancel_event.is_set():
                    confirmed = False
                    break
            else:
                confirmed = bool(box.get("confirmed", True))

        if not confirmed or self.cancel_event.is_set():
            msg = "用户取消首次打包" if not self.cancel_event.is_set() else "任务已取消"
            self._set_step(step, NodeStatus.PAUSED, msg)
            self._finish(False, NodeStatus.PAUSED, msg, interrupted_step=step)
            return False

        self.pipeline.baseline_version = ""
        self.pipeline.baseline_version_source = None
        self.pipeline.baseline_probe_done = True
        return True

    @staticmethod
    def _format_worker_error(default_message: str, worker_result: dict[str, Any] | None) -> str:
        detail = str((worker_result or {}).get("error") or "").strip()
        if not detail:
            return default_message
        if detail.startswith(default_message):
            return detail
        return f"{default_message}：{detail}"

    def _run_worker(self, operation: str, overrides: dict[str, Any] | None = None) -> dict[str, Any] | None:
        if self.cancel_event.is_set():
            return {"ok": False, "error": "操作已取消", "code": "ERR_CANCELLED"}
        oss = self._service("oss.publisher")
        if oss is None:
            self._log("未检测到 OSS 发布管理服务", "ERROR")
            return None
        preset = self.pipeline.preset
        params = self._call(oss, "build_operation_params", preset, operation, overrides or {})
        if params is None:
            return None
        if self.diagnostic and operation in {"build_editor", "stage", "cook", "pack", "pack_dry_run", "publish", "slim_restore", "slim_execute"}:
            return {"ok": True, "diagnostic": True, "operation": operation}
        job = self._call(oss, "create_worker_job", None)
        if job is None or not hasattr(job, "completed"):
            return None
        loop = QEventLoop()
        result: dict[str, Any] = {}
        cancel_dispatched = {"sent": False}

        def on_event(event: dict) -> None:
            if isinstance(event, dict):
                ev_type = event.get("event")
                if ev_type in {"log", "phase"} and event.get("message"):
                    self._log(str(event["message"]), str(event.get("level") or "LOG"))
                if ev_type == "progress" and self._current_step is not None:
                    self.step_progress.emit(int(self._current_step), dict(event))
                if ev_type == "error" and event.get("message"):
                    result["error"] = str(event["message"])
                    if event.get("code"):
                        result["code"] = str(event["code"])
                    self._log(str(event["message"]), "ERROR")
                if ev_type == "result":
                    result.update(event.get("data") or {})

        def on_done(ok: bool) -> None:
            result["ok"] = bool(ok)
            loop.quit()

        poll_timer = QTimer()
        poll_timer.setInterval(100)

        def on_poll_cancel() -> None:
            if not self.cancel_event.is_set() or cancel_dispatched["sent"]:
                return
            cancel_dispatched["sent"] = True
            cancel_fn = getattr(job, "cancel", None)
            if callable(cancel_fn):
                try:
                    cancel_fn()
                    return
                except Exception:
                    pass
            shutdown_fn = getattr(job, "shutdown", None)
            if callable(shutdown_fn):
                try:
                    shutdown_fn()
                except Exception:
                    pass
            loop.quit()

        poll_timer.timeout.connect(on_poll_cancel)
        job.event_received.connect(on_event)
        job.completed.connect(on_done)
        credentials = self._call(oss, "get_active_credentials", preset) or {}
        with self._job_lock:
            self._active_job = job
            self._active_loop = loop
        try:
            launcher_root = str(getattr(self.context, "project_root", "") or "")
            if not launcher_root:
                launcher_root = str(Path(__file__).resolve().parents[2])
            if self.cancel_event.is_set():
                return {"ok": False, "error": "操作已取消", "code": "ERR_CANCELLED"}
            job.start(operation, params, launcher_root, credentials=credentials)
            poll_timer.start()
            loop.exec()
        finally:
            poll_timer.stop()
            with self._job_lock:
                self._active_job = None
                self._active_loop = None
            try:
                job.shutdown()
            except Exception:
                pass
        return result

    @Slot()
    def run(self) -> None:
        try:
            self.journal.write('diagnostics.jsonl', phase='start', resources=sample(self.context),
                               preset=redact(self.pipeline.preset.get('name', '')), unattended=self.pipeline.config.unattended)
            self._execute()
        except Exception as exc:
            self._log(f"自动打包流水线异常：{exc}", "ERROR")
            if self._current_step is not None:
                self._set_step(self._current_step, NodeStatus.FAILED, f"流水线异常：{exc}")
            self._finish(False, NodeStatus.FAILED, f"自动打包流水线异常：{exc}", interrupted_step=self._current_step)

    @staticmethod
    def _sanitize_conflict_path(item: Any, project_root: str = "") -> tuple[str, str]:
        """提取并脱敏单条冲突记录的相对路径（绝不读取 full_path，单条长度 <= 80 字符）。"""
        raw_path = ""
        status = "C"
        if isinstance(item, dict):
            raw_path = str(item.get("path") or "").strip()
            raw_status = str(item.get("status") or item.get("item") or "").strip()
            if raw_status:
                status = raw_status[:24]
        elif isinstance(item, str):
            raw_path = item.strip()
        if not raw_path:
            return "", status
        normalized = raw_path.replace("\\", "/")
        candidate = Path(normalized)
        if candidate.is_absolute() or (len(normalized) >= 2 and normalized[1] == ":") or normalized.startswith("//"):
            rel = ""
            if project_root:
                try:
                    rel = candidate.relative_to(Path(project_root)).as_posix()
                except ValueError:
                    rel = ""
            normalized = rel or candidate.name
        normalized = redact(normalized).replace("\\", "/").lstrip("/")
        if len(normalized) > 80:
            normalized = normalized[:77] + "..."
        return normalized, status

    def _abort_on_svn_conflict(
        self,
        step: StepId,
        conflicts: Any,
        *,
        sync_stage: str,
        project_name: str = "",
    ) -> None:
        """统一收口 SVN 冲突中断：输出脱敏相对路径列表与中文摘要并置为 PAUSED。"""
        raw_list = list(conflicts or []) if isinstance(conflicts, (list, tuple, set)) else ([conflicts] if conflicts else [])
        resolved_project = str(
            project_name
            or self.pipeline.project_state.get("project_name")
            or self.pipeline.preset.get("project_name")
            or self.pipeline.preset.get("preset_name")
            or self.pipeline.preset.get("name")
            or ""
        ).strip()
        root = str(self.pipeline.project_state.get("project_root") or self.pipeline.preset.get("project_root") or "")
        sanitized: list[dict[str, str]] = []
        for item in raw_list:
            rel_path, status = self._sanitize_conflict_path(item, root)
            entry = {"path": rel_path or "<unknown>", "status": status}
            sanitized.append(entry)
        conflict_count = len(raw_list)
        conflict_truncated = conflict_count > 10
        stored_conflicts = sanitized[:10]

        stage_label = "更新前检查" if sync_stage == "pre_update_check" else "SVN 更新后"
        proj_prefix = f"项目「{resolved_project}」" if resolved_project else "项目仓库"
        preview_paths = [c["path"] for c in stored_conflicts[:5] if c.get("path")]
        if preview_paths:
            files_summary = "、".join(preview_paths)
            if conflict_count > len(preview_paths):
                files_summary += f" 等 {conflict_count} 项"
            message = f"{proj_prefix}在{stage_label}检测到 {conflict_count} 个 SVN 冲突，已暂停等待人工处理：{files_summary}"
        else:
            message = f"{proj_prefix}在{stage_label}检测到 {conflict_count} 个 SVN 冲突，已暂停等待人工处理"
        if len(message) > 240:
            message = message[:237] + "..."

        self._set_step(
            step,
            NodeStatus.PAUSED,
            message,
            conflicts=stored_conflicts,
            conflict_count=conflict_count,
            conflict_truncated=conflict_truncated,
            sync_stage=sync_stage,
            project_name=resolved_project,
        )
        self._finish(False, NodeStatus.PAUSED, message, interrupted_step=step)

    def _inspect_svn(self, checker, root, *, include_remote):
        delays = (5, 15, 30) if include_remote and self.pipeline.config.unattended else ()
        for attempt, delay in enumerate((0, *delays), 1):
            if delay:
                self._log(f'SVN 状态查询暂时失败，{delay} 秒后进行第 {attempt} 次检查', 'WARNING')
            if self.cancel_event.wait(delay):
                return {'ok': False, 'cancelled': True}
            result = self._call_cancellable(checker, 'inspect_svn_repo', root, include_remote=include_remote)
            data = result if isinstance(result, dict) else {}
            self.journal.write('svn.log', attempt=attempt, remote=include_remote,
                               pull_only=bool(self.pipeline.config.project_pull_only),
                               error=redact(data.get('error', '') if data else '状态服务未返回有效结果'),
                               stderr=redact(data.get('stderr', '')),
                               local_changes=len(data.get('local_changes') or []),
                               remote_updates=len(data.get('remote_updates') or []),
                               conflicts=len(data.get('conflicts') or []),
                               **{k: data.get(k) for k in ('ok', 'clean', 'locked', 'incomplete',
                                                           'timed_out', 'cancelled', 'returncode')})
            if not retryable(data):
                return data
        return data

    def _execute(self) -> None:
        if self._service("oss.publisher") is None:
            self._finish(False, NodeStatus.FAILED, "未检测到 OSS 发布管理插件，无法执行一键打包")
            return
        cfg = self.pipeline.config
        preset = self.pipeline.preset
        oss = self._service("oss.publisher")
        state = self._call(oss, "inspect_project_state", preset) or {}
        self.pipeline.project_state = state
        self._apply_timing_plan(state, preserve_done=False)

        # 步骤 0：前置检查（硬盘剩余空间等）
        effective_pack_mode = PackMode.PUBLISH if cfg.publish_enabled else PackMode.LOCAL
        if not self._skip_if_disabled(StepId.PRE_CHECK):
            self.pipeline.step_states[StepId.PRE_CHECK].parameters = {
                "min_free_disk_gb": cfg.min_free_disk_gb,
                "pack_mode": effective_pack_mode.value,
            }
            self._set_step(
                StepId.PRE_CHECK,
                NodeStatus.RUNNING,
                f"正在执行前置检查（硬盘剩余空间阈值：{cfg.min_free_disk_gb} GB）",
            )
            pre_decision = run_pre_checks(
                preset,
                state,
                min_free_disk_gb=cfg.min_free_disk_gb,
                pack_mode=effective_pack_mode,
            )
            if not pre_decision.ok:
                self._set_step(StepId.PRE_CHECK, pre_decision.status, pre_decision.reason, **pre_decision.details)
                self._finish(False, pre_decision.status, pre_decision.reason, interrupted_step=StepId.PRE_CHECK)
                return
            self._set_step(StepId.PRE_CHECK, pre_decision.status, pre_decision.reason, **pre_decision.details)
            if self._abort_if_cancelled(StepId.PRE_CHECK):
                return

        # 步骤 1：外部仓库同步
        if not self._skip_if_disabled(StepId.EXTERNAL_SYNC):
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
                        self._log(f"同步外部仓库 {index}/{total}：{name}（{path}）")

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
                        msg = "外部仓库同步已取消或未完成"
                        self._set_step(StepId.EXTERNAL_SYNC, NodeStatus.PAUSED, msg, result=result or {})
                        self._finish(False, NodeStatus.PAUSED, msg, interrupted_step=StepId.EXTERNAL_SYNC)
                        return
                    if result.get("blocked"):
                        blocked_rows = list(result.get("blocked") or [])
                        for item in blocked_rows:
                            if isinstance(item, dict):
                                r_name = str(item.get("name") or item.get("path") or "未知仓库")
                                r_status = str(item.get("status") or "error")
                                r_msg = str(item.get("message") or "同步失败").strip()
                                self._log(f"外部仓库「{r_name}」同步阻塞（{r_status}）：{r_msg}", "ERROR")
                        msg = str(result.get("error") or "外部仓库需要人工处理")
                        self._set_step(StepId.EXTERNAL_SYNC, NodeStatus.PAUSED, msg, result=result)
                        self._finish(False, NodeStatus.PAUSED, msg, interrupted_step=StepId.EXTERNAL_SYNC)
                        return
                    self._set_step(StepId.EXTERNAL_SYNC, NodeStatus.SUCCESS, "外部仓库同步完成", result=result)
            if self._abort_if_cancelled(StepId.EXTERNAL_SYNC):
                return

        # 步骤 2：引擎与 MSVC 检查
        if not self._skip_if_disabled(StepId.ENVIRONMENT):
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
                self._finish(False, NodeStatus.FAILED, env_decision.reason, interrupted_step=StepId.ENVIRONMENT)
                return
            self._set_step(StepId.ENVIRONMENT, NodeStatus.SUCCESS, env_decision.reason)
            if self._abort_if_cancelled(StepId.ENVIRONMENT):
                return

        # 步骤 3：项目同步 / 初始化
        project_synced = False
        if not self._skip_if_disabled(StepId.PROJECT_SYNC):
            pull_only = bool(cfg.project_pull_only)
            self.pipeline.step_states[StepId.PROJECT_SYNC].parameters = {
                "project_pull_only": pull_only,
            }
            self._set_step(StepId.PROJECT_SYNC, NodeStatus.RUNNING, "正在检查项目目录和 SVN 状态")
            project_decision = decide_project_sync(state, pull_only=pull_only)
            checker = self._service("vcs.checker")
            restored_project = False
            if cfg.unattended:
                root = Path(preset["project_root"])
                if root.exists() and any(root.iterdir()) and (
                    not state.get("has_svn") or not state.get("has_uproject")
                ):
                    msg = "目录非空且工程不完整，请手动检查后继续"
                    self._set_step(StepId.PROJECT_SYNC, NodeStatus.PAUSED, msg)
                    self._finish(False, NodeStatus.PAUSED, msg, interrupted_step=StepId.PROJECT_SYNC)
                    return
            if project_decision.action in {"slim_restore", "revert_and_update"}:
                self._log(
                    "检测到项目被清理/缺少核心文件，先执行 SVN 还原（slim_restore / svn revert -R）再继续同步远端…",
                    "LOG",
                )
                result = self._run_worker("slim_restore")
                if self._abort_if_cancelled(StepId.PROJECT_SYNC):
                    return
                if not result or result.get("ok") is False:
                    err_msg = self._format_worker_error("项目初始化/SVN 还原失败", result)
                    self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, err_msg, result=result or {})
                    self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.PROJECT_SYNC)
                    return
                restored_project = True
                state = self._call(oss, "inspect_project_state", preset) or state
                project_decision = decide_project_sync(state, pull_only=pull_only)
            if project_decision.action in {"revert_and_update", "ready", "update", "cleanup_and_reinspect", "pause"} and checker is not None:
                root = str(state.get("project_root") or preset.get("project_root") or "")
                if cfg.unattended:
                    # 状态检查不提供仓库 URL；用同一个 SVN 客户端核对实际工作副本。
                    exe = self._call(checker, "get_svn_executable")
                    if not exe or (isinstance(exe, str) and not exe.strip()):
                        err_msg = "未找到可用的 SVN 客户端，无法校验工作副本仓库地址"
                        self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, err_msg)
                        self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.PROJECT_SYNC)
                        return
                    try:
                        info = subprocess.run(
                            [exe, "info", "--show-item", "url", "--non-interactive", "--", root],
                            capture_output=True,
                            timeout=30,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                    except (OSError, subprocess.SubprocessError) as exc:
                        err_msg = f"校验 SVN 工作副本地址失败：{redact(str(exc))}"
                        self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, err_msg)
                        self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.PROJECT_SYNC)
                        return
                    actual_url = (
                        info.stdout.decode("utf-8", errors="replace")
                        if isinstance(info.stdout, (bytes, bytearray))
                        else str(info.stdout or "")
                    ).strip().rstrip("/")
                    expected_url = str(preset.get("svn_url") or "").strip().rstrip("/")
                    if info.returncode or actual_url != expected_url:
                        self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, "工作副本与任务仓库不一致")
                        self._finish(False, NodeStatus.FAILED, "工作副本与任务仓库不一致", interrupted_step=StepId.PROJECT_SYNC)
                        return
                checked = self._inspect_svn(checker, root, include_remote=True)
                if self._abort_if_cancelled(StepId.PROJECT_SYNC) or (isinstance(checked, dict) and checked.get("cancelled")):
                    if not self.cancel_event.is_set():
                        self._set_step(StepId.PROJECT_SYNC, NodeStatus.PAUSED, "任务已取消")
                        self._finish(False, NodeStatus.PAUSED, "任务已取消", interrupted_step=StepId.PROJECT_SYNC)
                    return
                did_strict_cleanup = False
                if isinstance(checked, dict) and (checked.get("locked") or checked.get("incomplete")):
                    self._log("检测到 SVN 工作副本存在锁或不完整状态，先清理残留进程并执行仓库根目录 svn cleanup…", "WARNING")
                    cleanup_outcome = self._cleanup_repo_root_strict(
                        checker,
                        root,
                        reason="locked_or_incomplete",
                        orig_error=str(checked.get("error") or ""),
                    )
                    if cleanup_outcome.get("cancelled") or self._abort_if_cancelled(StepId.PROJECT_SYNC):
                        if not self.cancel_event.is_set():
                            self._set_step(StepId.PROJECT_SYNC, NodeStatus.PAUSED, "任务已取消")
                            self._finish(False, NodeStatus.PAUSED, "任务已取消", interrupted_step=StepId.PROJECT_SYNC)
                        return
                    if not cleanup_outcome.get("ok"):
                        err_msg = str(cleanup_outcome.get("message") or "SVN 工作副本根目录清理失败")
                        failure_fields = dict(cleanup_outcome.get("failure_fields") or {})
                        self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, err_msg, **failure_fields)
                        self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.PROJECT_SYNC)
                        return
                    did_strict_cleanup = True
                    checked = self._inspect_svn(checker, root, include_remote=True)
                    if self._abort_if_cancelled(StepId.PROJECT_SYNC) or (isinstance(checked, dict) and checked.get("cancelled")):
                        if not self.cancel_event.is_set():
                            self._set_step(StepId.PROJECT_SYNC, NodeStatus.PAUSED, "任务已取消")
                            self._finish(False, NodeStatus.PAUSED, "任务已取消", interrupted_step=StepId.PROJECT_SYNC)
                        return

                if not isinstance(checked, dict) or checked.get("ok") is False:
                    err_detail = str((checked or {}).get("error") or "SVN 状态检查失败或超时").strip()
                    err_msg = f"SVN 状态检查未完成，已阻止进入后续步骤：{err_detail}"
                    self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, err_msg, result=checked or {})
                    self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.PROJECT_SYNC)
                    return

                if checked.get("conflicts"):
                    self._abort_on_svn_conflict(
                        StepId.PROJECT_SYNC,
                        checked.get("conflicts"),
                        sync_stage="pre_update_check",
                    )
                    return

                local_changes = list(checked.get("local_changes") or [])
                # 若工作副本缺失文件（状态全为 '!' missing 且无其他修改）：
                # 本地模式自动执行 SVN 还原；无人值守模式跳过自动还原并暂停保护现场。
                if local_changes and all(
                    isinstance(item, dict) and str(item.get("status") or item.get("item") or "").strip().lower() in {"!", "missing"}
                    for item in local_changes
                ):
                    if cfg.unattended:
                        msg = f"检测到工作副本存在 {len(local_changes)} 项缺失文件（!），无人值守模式跳过自动还原，请手动检查后继续"
                        self._set_step(StepId.PROJECT_SYNC, NodeStatus.PAUSED, msg, local_changes=local_changes)
                        self._finish(False, NodeStatus.PAUSED, msg, interrupted_step=StepId.PROJECT_SYNC)
                        return
                    self._log(f"检测到工作副本有 {len(local_changes)} 项缺失文件（!），先自动执行 SVN 还原…", "LOG")
                    restore_res = self._run_worker("slim_restore")
                    if self._abort_if_cancelled(StepId.PROJECT_SYNC):
                        return
                    if not restore_res or restore_res.get("ok") is False:
                        err_msg = self._format_worker_error("缺失文件 SVN 还原失败", restore_res)
                        self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, err_msg, result=restore_res or {})
                        self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.PROJECT_SYNC)
                        return
                    restored_project = True
                    state = self._call(oss, "inspect_project_state", preset) or state
                    checked = self._inspect_svn(checker, root, include_remote=True)
                    if self._abort_if_cancelled(StepId.PROJECT_SYNC) or (isinstance(checked, dict) and checked.get("cancelled")):
                        if not self.cancel_event.is_set():
                            self._set_step(StepId.PROJECT_SYNC, NodeStatus.PAUSED, "任务已取消")
                            self._finish(False, NodeStatus.PAUSED, "任务已取消", interrupted_step=StepId.PROJECT_SYNC)
                        return
                    if not isinstance(checked, dict) or checked.get("ok") is False:
                        err_detail = str((checked or {}).get("error") or "还原后 SVN 状态复检失败").strip()
                        err_msg = f"还原后 SVN 状态检查失败，已阻止进入后续步骤：{err_detail}"
                        self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, err_msg, result=checked or {})
                        self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.PROJECT_SYNC)
                        return
                    if checked.get("conflicts"):
                        self._abort_on_svn_conflict(
                            StepId.PROJECT_SYNC,
                            checked.get("conflicts"),
                            sync_stage="pre_update_check",
                        )
                        return

                project_decision = decide_project_sync({**state, **checked}, pull_only=pull_only)
                if project_decision.action == "cleanup_and_reinspect":
                    cleanup_outcome = self._cleanup_repo_root_strict(
                        checker,
                        root,
                        reason="cleanup_and_reinspect",
                        orig_error=str(checked.get("error") or ""),
                    )
                    if cleanup_outcome.get("cancelled") or self._abort_if_cancelled(StepId.PROJECT_SYNC):
                        if not self.cancel_event.is_set():
                            self._set_step(StepId.PROJECT_SYNC, NodeStatus.PAUSED, "任务已取消")
                            self._finish(False, NodeStatus.PAUSED, "任务已取消", interrupted_step=StepId.PROJECT_SYNC)
                        return
                    if not cleanup_outcome.get("ok"):
                        err_msg = str(cleanup_outcome.get("message") or "SVN 工作副本根目录清理失败")
                        failure_fields = dict(cleanup_outcome.get("failure_fields") or {})
                        self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, err_msg, **failure_fields)
                        self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.PROJECT_SYNC)
                        return
                    did_strict_cleanup = True
                    checked = self._inspect_svn(checker, root, include_remote=True)
                    if self._abort_if_cancelled(StepId.PROJECT_SYNC) or (isinstance(checked, dict) and checked.get("cancelled")):
                        if not self.cancel_event.is_set():
                            self._set_step(StepId.PROJECT_SYNC, NodeStatus.PAUSED, "任务已取消")
                            self._finish(False, NodeStatus.PAUSED, "任务已取消", interrupted_step=StepId.PROJECT_SYNC)
                        return
                    if not isinstance(checked, dict) or checked.get("ok") is False:
                        err_detail = str((checked or {}).get("error") or "cleanup 后 SVN 状态检查失败").strip()
                        err_msg = f"SVN cleanup 后状态检查仍失败：{err_detail}"
                        self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, err_msg, result=checked or {})
                        self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.PROJECT_SYNC)
                        return
                    if checked.get("conflicts"):
                        self._abort_on_svn_conflict(
                            StepId.PROJECT_SYNC,
                            checked.get("conflicts"),
                            sync_stage="pre_update_check",
                        )
                        return
                    project_decision = decide_project_sync({**state, **checked}, pull_only=pull_only)
                if project_decision.action == "update":
                    if (checked.get("incomplete") or checked.get("locked")) and not did_strict_cleanup:
                        self._log("检测到工作副本不完整或存在锁，先执行仓库根目录 svn cleanup 再续拉 svn update…", "WARNING")
                        cleanup_outcome = self._cleanup_repo_root_strict(
                            checker,
                            root,
                            reason="pre_update",
                            orig_error=str(checked.get("error") or ""),
                        )
                        if cleanup_outcome.get("cancelled") or self._abort_if_cancelled(StepId.PROJECT_SYNC):
                            if not self.cancel_event.is_set():
                                self._set_step(StepId.PROJECT_SYNC, NodeStatus.PAUSED, "任务已取消")
                                self._finish(False, NodeStatus.PAUSED, "任务已取消", interrupted_step=StepId.PROJECT_SYNC)
                            return
                        if not cleanup_outcome.get("ok"):
                            err_msg = str(cleanup_outcome.get("message") or "SVN 工作副本根目录清理失败")
                            failure_fields = dict(cleanup_outcome.get("failure_fields") or {})
                            self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, err_msg, **failure_fields)
                            self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.PROJECT_SYNC)
                            return

                    update_proc_box: dict[str, Any] = {}

                    def _update_pre_cleanup_hook(target_wc: str) -> dict[str, Any]:
                        rep = self._run_residual_process_cleanup(
                            trigger="pre_cleanup:update_retry",
                            include_gui_editor=True,
                            wc_root=target_wc or root,
                            budget_sec=8.0,
                            wait_handle_release_sec=2.0,
                        )
                        update_proc_box["report"] = rep
                        return rep

                    updated = self._call_with_optional_kwargs(
                        checker,
                        "update_svn_repo",
                        root,
                        optional_kwargs={
                            "auto_clear_readonly": True,
                            "pre_cleanup_hook": _update_pre_cleanup_hook,
                        },
                    )
                    if self._abort_if_cancelled(StepId.PROJECT_SYNC) or (isinstance(updated, dict) and updated.get("cancelled")):
                        if not self.cancel_event.is_set():
                            self._set_step(StepId.PROJECT_SYNC, NodeStatus.PAUSED, "任务已取消")
                            self._finish(False, NodeStatus.PAUSED, "任务已取消", interrupted_step=StepId.PROJECT_SYNC)
                        return
                    if not updated or not updated.get("ok"):
                        if isinstance(updated, dict) and updated.get("failed_phase") == "cleanup":
                            err_msg, failure_fields = self._build_cleanup_failure_payload(
                                updated,
                                process_cleanup=update_proc_box.get("report") or {},
                                orig_error=str(updated.get("original_error") or updated.get("error") or ""),
                            )
                            project_decision = Decision(False, "cleanup_failed", err_msg, NodeStatus.FAILED, failure_fields)
                        else:
                            direct_conflicts = list((updated or {}).get("conflicts") or [])
                            if direct_conflicts:
                                self._abort_on_svn_conflict(
                                    StepId.PROJECT_SYNC,
                                    direct_conflicts,
                                    sync_stage="post_update",
                                )
                                return
                            timed_out = bool(isinstance(updated, dict) and updated.get("timed_out"))
                            if not timed_out and not self.cancel_event.is_set():
                                fallback_check = self._inspect_svn(checker, root, include_remote=False)
                                if self._abort_if_cancelled(StepId.PROJECT_SYNC) or (
                                    isinstance(fallback_check, dict) and fallback_check.get("cancelled")
                                ):
                                    if not self.cancel_event.is_set():
                                        self._set_step(StepId.PROJECT_SYNC, NodeStatus.PAUSED, "任务已取消")
                                        self._finish(False, NodeStatus.PAUSED, "任务已取消", interrupted_step=StepId.PROJECT_SYNC)
                                    return
                                if isinstance(fallback_check, dict) and fallback_check.get("conflicts"):
                                    self._abort_on_svn_conflict(
                                        StepId.PROJECT_SYNC,
                                        fallback_check.get("conflicts"),
                                        sync_stage="post_update",
                                    )
                                    return
                            fail_reason = str((updated or {}).get("error") or "SVN 更新未完成")
                            project_decision = Decision(False, "update_failed", fail_reason, NodeStatus.FAILED, {"result": updated or {}})
                    else:
                        if updated.get("conflicts"):
                            self._abort_on_svn_conflict(
                                StepId.PROJECT_SYNC,
                                updated.get("conflicts"),
                                sync_stage="post_update",
                            )
                            return
                        state = self._call(oss, "inspect_project_state", preset) or state
                        post_check = self._inspect_svn(checker, root, include_remote=False)
                        if self._abort_if_cancelled(StepId.PROJECT_SYNC) or (
                            isinstance(post_check, dict) and post_check.get("cancelled")
                        ):
                            if not self.cancel_event.is_set():
                                self._set_step(StepId.PROJECT_SYNC, NodeStatus.PAUSED, "任务已取消")
                                self._finish(False, NodeStatus.PAUSED, "任务已取消", interrupted_step=StepId.PROJECT_SYNC)
                            return
                        if isinstance(post_check, dict) and post_check.get("conflicts"):
                            self._abort_on_svn_conflict(
                                StepId.PROJECT_SYNC,
                                post_check.get("conflicts"),
                                sync_stage="post_update",
                            )
                            return
                        if isinstance(post_check, dict) and (post_check.get("ok") is False or post_check.get("incomplete")):
                            if post_check.get("incomplete"):
                                project_decision = Decision(False, "update_incomplete", "SVN 更新结束后工作副本仍不完整（incomplete），已阻止进入后续步骤", NodeStatus.FAILED, {"result": post_check})
                            else:
                                project_decision = Decision(False, "update_failed", f"SVN 更新后状态核验失败：{post_check.get('error') or '未知错误'}", NodeStatus.FAILED, {"result": post_check})
                        else:
                            project_decision = Decision(True, "update", "已完成 SVN 更新且工作副本校验完整", NodeStatus.SUCCESS, {"result": updated})
                if project_decision.status == NodeStatus.PAUSED:
                    self._set_step(StepId.PROJECT_SYNC, NodeStatus.PAUSED, project_decision.reason, **project_decision.details)
                    self._finish(False, NodeStatus.PAUSED, project_decision.reason, interrupted_step=StepId.PROJECT_SYNC)
                    return
            if project_decision.status == NodeStatus.FAILED:
                self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, project_decision.reason, **project_decision.details)
                self._finish(False, NodeStatus.FAILED, project_decision.reason, interrupted_step=StepId.PROJECT_SYNC)
                return
            if project_decision.status == NodeStatus.RUNNING:
                err_msg = f"项目 SVN 同步尚未完成（待执行动作：{project_decision.action}，{project_decision.reason}），已阻止进入后续步骤"
                self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, err_msg, **project_decision.details)
                self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.PROJECT_SYNC)
                return
            if not self.diagnostic and project_decision.action != "local_only" and state.get("has_svn") and not state.get("has_uproject"):
                state = self._call(oss, "inspect_project_state", preset) or state
                if not state.get("has_uproject"):
                    err_msg = "SVN 同步结束后仍未检测到唯一 .uproject 文件，工作副本可能不完整，已阻止进入后续步骤"
                    self._set_step(StepId.PROJECT_SYNC, NodeStatus.FAILED, err_msg)
                    self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.PROJECT_SYNC)
                    return
            sync_msg = project_decision.reason
            if restored_project and "还原" not in sync_msg:
                sync_msg = f"已完成 SVN 还原，{sync_msg}"
            sync_sub_mode = "slim_restore" if restored_project else (project_decision.action or "ready")
            self._set_step(
                StepId.PROJECT_SYNC,
                NodeStatus.SKIPPED if project_decision.status == NodeStatus.SKIPPED else NodeStatus.SUCCESS,
                sync_msg,
                sub_mode=sync_sub_mode,
            )
            project_synced = True
            if self._abort_if_cancelled(StepId.PROJECT_SYNC):
                return

        if project_synced:
            state = self._call(oss, "inspect_project_state", preset) or state
            self.pipeline.project_state = state
            # 项目同步完成后工程目录已就绪，触发一次计划耗时二次刷新（尤其针对空目录首次拉取后统计资产数）
            self._apply_timing_plan(state, preserve_done=True)

        # 步骤 4：工程编译
        if not self._skip_if_disabled(StepId.EDITOR_BUILD):
            editor_state = dict(state.get("editor", state))
            binary_service = self._service("engine.binary_status")
            engine_info = state.get("engine") if isinstance(state.get("engine"), dict) else {}
            engine_path = str(engine_info.get("path") or preset.get("engine_dir") or "")
            if binary_service is not None and engine_path and editor_state.get("modules_build_id"):
                manifest_info = self._call(binary_service, "editor_manifest", Path(engine_path))
                if isinstance(manifest_info, tuple) and len(manifest_info) >= 2:
                    editor_state["build_id_match"] = bool(manifest_info[1]) and manifest_info[1] == editor_state.get("modules_build_id")
            editor_decision = decide_editor_build(editor_state)
            self._set_step(StepId.EDITOR_BUILD, NodeStatus.RUNNING if editor_decision.action == "build_editor" else editor_decision.status, editor_decision.reason)
            if editor_decision.action == "build_editor":
                built = self._run_worker("build_editor")
                if self._abort_if_cancelled(StepId.EDITOR_BUILD):
                    return
                if not built or built.get("ok") is False:
                    err_msg = self._format_worker_error("Editor 编译失败", built)
                    self._set_step(StepId.EDITOR_BUILD, NodeStatus.FAILED, err_msg, result=built or {})
                    self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.EDITOR_BUILD)
                    return
                self.pipeline.did_build_editor = True
                self._set_step(StepId.EDITOR_BUILD, NodeStatus.SUCCESS, "Editor 编译完成")
            if self._abort_if_cancelled(StepId.EDITOR_BUILD):
                return

        # 步骤 5：构建运行时
        if not self._skip_if_disabled(StepId.RUNTIME_BUILD):
            runtime = state.get("runtime", state)
            cooked = state.get("cooked", {})
            runtime_decision = decide_runtime_build(runtime, did_build_editor=self.pipeline.did_build_editor, cooked_exists=bool(cooked.get("target_exists")))
            self._set_step(StepId.RUNTIME_BUILD, runtime_decision.status, runtime_decision.reason)
            if runtime_decision.action in {"stage_skip_cook", "stage_with_cook"}:
                staged = self._run_worker("stage", {"skip_cook": runtime_decision.action == "stage_skip_cook"})
                if self._abort_if_cancelled(StepId.RUNTIME_BUILD):
                    return
                if not staged or staged.get("ok") is False:
                    err_msg = self._format_worker_error("运行时构建失败", staged)
                    self._set_step(StepId.RUNTIME_BUILD, NodeStatus.FAILED, err_msg, result=staged or {})
                    self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.RUNTIME_BUILD)
                    return
                self.pipeline.full_cook_done_in_stage = runtime_decision.action == "stage_with_cook"
                self._set_step(
                    StepId.RUNTIME_BUILD,
                    NodeStatus.SUCCESS,
                    "运行时构建完成",
                    sub_mode=runtime_decision.action,
                )
            if self._abort_if_cancelled(StepId.RUNTIME_BUILD):
                return

        # 步骤 6：自动 Cook
        if not self._skip_if_disabled(StepId.COOK):
            cook_decision = decide_cook(state, preset, full_cook_done_in_stage=self.pipeline.full_cook_done_in_stage)
            self._set_step(StepId.COOK, cook_decision.status, cook_decision.reason)
            if cook_decision.action in {"full_cook", "incremental_cook"}:
                cooked_result = self._run_worker("cook", cook_decision.details)
                if self._abort_if_cancelled(StepId.COOK):
                    return
                if not cooked_result or cooked_result.get("ok") is False:
                    err_msg = self._format_worker_error("Cook 失败", cooked_result)
                    self._set_step(StepId.COOK, NodeStatus.FAILED, err_msg, result=cooked_result or {})
                    self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.COOK)
                    return
                effective_cook_sub = (
                    "full_cook"
                    if str(cooked_result.get("effective_mode") or "").lower() == "full"
                    else ("incremental_cook" if str(cooked_result.get("effective_mode") or "").lower() == "incremental" else cook_decision.action)
                )
                cook_metrics = {
                    k: cooked_result[k]
                    for k in ("cooked_packages", "recooked_packages", "reused_packages", "effective_mode", "shader_formats")
                    if k in cooked_result and cooked_result[k] is not None
                }
                self._set_step(StepId.COOK, NodeStatus.SUCCESS, "Cook 完成", sub_mode=effective_cook_sub, metrics=cook_metrics)
            if self._abort_if_cancelled(StepId.COOK):
                return

        # 步骤 7：打包预览与策略
        preview: dict[str, Any] = {}
        if not self._skip_if_disabled(StepId.PREVIEW):
            self._set_step(StepId.PREVIEW, NodeStatus.RUNNING, "正在生成打包预览并判断策略")
            if not self._ensure_baseline_version(StepId.PREVIEW):
                return
            baseline_overrides = self._baseline_pack_overrides()
            compatible_decision = decide_pack_strategy(state, {}, preset)
            if compatible_decision.action == "full":
                preview = self._run_worker("pack_dry_run", {**baseline_overrides, "strategy": "full"}) or {}
            else:
                preview = self._run_worker("pack_dry_run", {**baseline_overrides, "strategy": "patch"}) or {}
                if preview and preview.get("ok") is False and preview.get("code") == "ERR_SHADOWED_SENSITIVE_DELETE":
                    self._log("PATCH 预览检测到敏感非资产删除，自动切换为 COMPACT 策略重新预览…", "LOG")
                    preview = self._run_worker("pack_dry_run", {**baseline_overrides, "strategy": "compact"}) or {}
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
                        preview = self._run_worker("pack_dry_run", {**baseline_overrides, "strategy": "compact"}) or preview
            if self._abort_if_cancelled(StepId.PREVIEW):
                return
            if not preview or preview.get("ok") is False:
                err_msg = str((preview or {}).get("error") or "打包预览失败")
                self._set_step(StepId.PREVIEW, NodeStatus.FAILED, err_msg, preview=preview or {})
                self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.PREVIEW)
                return
            if compatible_decision.status == NodeStatus.PAUSED:
                self._set_step(StepId.PREVIEW, NodeStatus.PAUSED, compatible_decision.reason, preview=preview)
                self.pipeline.preview = preview
                self._finish(False, NodeStatus.PAUSED, compatible_decision.reason, interrupted_step=StepId.PREVIEW)
                return
            self.pipeline.effective_strategy = compatible_decision.details.get("strategy") or compatible_decision.action
            self.pipeline.preview = preview
            self._set_step(StepId.PREVIEW, NodeStatus.SUCCESS, f"策略 {str(self.pipeline.effective_strategy).upper()}，{compatible_decision.reason}", preview=preview)
            if not cfg.auto_continue_after_preview and not self.diagnostic:
                self._set_step(StepId.PREVIEW, NodeStatus.PAUSED, "预览完成，等待用户确认后继续")
                self._finish(False, NodeStatus.PAUSED, "预览完成，等待用户确认", interrupted_step=StepId.PREVIEW)
                return

        if self.diagnostic:
            for tail_step in (StepId.PACK, StepId.PRE_PUBLISH, StepId.PUBLISH, StepId.SLIM):
                if not self._skip_if_disabled(tail_step) and tail_step == StepId.SLIM:
                    mode_label = SLIM_MODE_LABELS.get(cfg.slim_mode, cfg.slim_mode.value)
                    self._set_step(
                        StepId.SLIM,
                        NodeStatus.SKIPPED,
                        f"预检诊断模式跳过真实项目瘦身（当前配置：{mode_label}）",
                        diagnostic=True,
                        slim_mode=cfg.slim_mode.value,
                    )
            self._finish(True, NodeStatus.SUCCESS, "预检诊断完成")
            return

        # 步骤 8：执行打包
        packed_version = ""
        did_pack = False
        if not self._skip_if_disabled(StepId.PACK):
            if not self.pipeline.effective_strategy:
                fallback = decide_fallback_pack_strategy(state, preset)
                self.pipeline.effective_strategy = fallback.details.get("strategy") or fallback.action
                self._log(fallback.reason, "LOG")
            self._set_step(
                StepId.PACK,
                NodeStatus.RUNNING,
                f"正在执行本地打包（策略：{str(self.pipeline.effective_strategy).upper()}）",
            )
            if not self._ensure_baseline_version(StepId.PACK):
                return
            packed = self._run_worker("pack", {**self._baseline_pack_overrides(), "strategy": self.pipeline.effective_strategy})
            if self._abort_if_cancelled(StepId.PACK):
                return
            if not packed or packed.get("ok") is False:
                err_msg = str((packed or {}).get("error") or "本地打包失败")
                self._set_step(StepId.PACK, NodeStatus.FAILED, err_msg, result=packed or {})
                self._finish(False, NodeStatus.FAILED, err_msg, interrupted_step=StepId.PACK)
                return
            packed_version = str(packed.get("version") or preview.get("version") or "")
            did_pack = True
            pack_metrics = {
                k: packed[k]
                for k in ("added_count", "modified_count", "deleted_count", "pak_count")
                if k in packed and packed[k] is not None
            }
            self._set_step(
                StepId.PACK,
                NodeStatus.SUCCESS,
                f"本地打包完成（版本 {packed_version or '未知'}）",
                result=packed,
                sub_mode=str(self.pipeline.effective_strategy or "").lower(),
                metrics=pack_metrics,
            )
            if self._abort_if_cancelled(StepId.PACK, version=packed_version):
                return

        version = packed_version or str((state.get("manifest") or {}).get("version") or preview.get("version") or "")

        # 步骤 9：发布前检查（暂留，顺序执行，不阻塞步骤 10）
        if not self._skip_if_disabled(StepId.PRE_PUBLISH):
            pre_check = decide_pre_publish(effective_pack_mode.value)
            self._set_step(StepId.PRE_PUBLISH, pre_check.status, pre_check.reason, version=version, **pre_check.details)

        # 步骤 10：执行发布
        final_version = version
        if self._skip_if_disabled(StepId.PUBLISH):
            done_msg = f"本地打包完成（版本 {version or '未知'}）" if did_pack else "自动打包流程完成（已按勾选步骤执行）"
        else:
            publish_decision = decide_publish(cfg.pack_mode.value, preset)
            if publish_decision.action != "publish":
                if cfg.unattended:
                    self._finish(False, NodeStatus.FAILED, "未完成要求的发布步骤", interrupted_step=StepId.PUBLISH)
                    return
                self._set_step(StepId.PUBLISH, publish_decision.status, publish_decision.reason, version=version, **publish_decision.details)
                done_msg = (
                    f"本地打包完成（版本 {version or '未知'}；{publish_decision.reason}）"
                    if did_pack
                    else f"流程完成（{publish_decision.reason}）"
                )
            else:
                if self._abort_if_cancelled(StepId.PUBLISH, version=version):
                    return
                self._set_step(StepId.PUBLISH, NodeStatus.RUNNING, publish_decision.reason, version=version, **publish_decision.details)
                publish_overrides = {"version": packed_version} if packed_version else {}
                published = self._run_worker("publish", publish_overrides)
                if self._abort_if_cancelled(StepId.PUBLISH, version=version):
                    return
                if not published or published.get("ok") is False:
                    err_msg = str((published or {}).get("error") or "发布失败")
                    self._set_step(StepId.PUBLISH, NodeStatus.FAILED, err_msg, version=version, result=published or {})
                    self._finish(False, NodeStatus.FAILED, err_msg, version=version, interrupted_step=StepId.PUBLISH)
                    return

                final_version = str(published.get("version") or version or "")
                raw_targets = published.get("targets")
                target_keys: list[str] = []
                if isinstance(raw_targets, dict):
                    target_keys = [str(k) for k in raw_targets.keys()]
                elif isinstance(raw_targets, (list, tuple)):
                    target_keys = [str(k) for k in raw_targets]
                if cfg.unattended and set(target_keys) != ({"local", "cloud"} if preset["enable_cloud_store"] else {"local"}):
                    self._finish(False, NodeStatus.FAILED, "发布结果与要求的存储目标不一致", interrupted_step=StepId.PUBLISH)
                    return
                if target_keys:
                    target_labels = {"local": "本地存储", "cloud": "云端存储"}
                    target_summary = " + ".join(target_labels.get(k, k) for k in target_keys)
                    done_msg = f"发布完成（版本 {final_version or '未知'} · {target_summary}）"
                else:
                    done_msg = f"发布完成（版本 {final_version or '未知'}）"
                pub_sub = (
                    "publish_both"
                    if ("local" in target_keys and "cloud" in target_keys)
                    else ("publish_local" if "local" in target_keys else ("publish_cloud" if "cloud" in target_keys else "publish"))
                )
                pub_metrics = {
                    k: published[k]
                    for k in ("uploaded_objects", "reused_objects", "uploaded_bytes")
                    if k in published and published[k] is not None
                }
                if target_keys:
                    pub_metrics["targets"] = list(target_keys)
                self._set_step(StepId.PUBLISH, NodeStatus.SUCCESS, done_msg, version=final_version, result=published, sub_mode=pub_sub, metrics=pub_metrics)
                if self._abort_if_cancelled(StepId.PUBLISH, version=final_version):
                    return

        # 步骤 11：项目瘦身
        if not self._skip_if_disabled(StepId.SLIM):
            slim_decision = decide_slim(cfg.slim_mode, preset, state)
            self.pipeline.step_states[StepId.SLIM].parameters = dict(slim_decision.details)
            if not slim_decision.ok:
                self._set_step(StepId.SLIM, slim_decision.status, slim_decision.reason, **slim_decision.details)
                self._finish(False, slim_decision.status, slim_decision.reason, version=final_version, interrupted_step=StepId.SLIM)
                return
            if self._abort_if_cancelled(StepId.SLIM, version=final_version):
                return
            self._set_step(StepId.SLIM, NodeStatus.RUNNING, slim_decision.reason, **slim_decision.details)
            slim_overrides = {
                "auto_pack_skip_svn_status": True,
                "categories": list(slim_decision.details["categories"]),
                "preserve_pak_manifest": bool(slim_decision.details.get("preserve_pak_manifest", False)),
            }
            slimmed = self._run_worker("slim_execute", slim_overrides)
            if self._abort_if_cancelled(StepId.SLIM, version=final_version):
                return
            if not slimmed or slimmed.get("ok") is False:
                err_msg = self._format_worker_error("项目瘦身失败", slimmed)
                self._set_step(StepId.SLIM, NodeStatus.FAILED, err_msg, result=slimmed or {}, **slim_decision.details)
                self._finish(False, NodeStatus.FAILED, err_msg, version=final_version, interrupted_step=StepId.SLIM)
                return
            freed_bytes = int(slimmed.get("freed_bytes") or 0)
            slim_label = str(slim_decision.details.get("label") or cfg.slim_mode.value)
            slim_msg = f"项目瘦身完成（{slim_label}，释放 {_format_bytes(freed_bytes)}）"
            self._set_step(
                StepId.SLIM,
                NodeStatus.SUCCESS,
                slim_msg,
                result=slimmed,
                sub_mode=cfg.slim_mode.value,
                metrics={"freed_bytes": freed_bytes},
                **slim_decision.details,
            )
            done_msg = f"{done_msg}；{slim_msg}" if done_msg else slim_msg

        self._finish(True, NodeStatus.SUCCESS, done_msg, version=final_version)

    def _persist_timing_record(
        self,
        *,
        ok: bool,
        status: NodeStatus,
        version: str,
        resolved_step: StepId | None,
    ) -> dict[str, Any]:
        total_actual = round(max(0.0, time.monotonic() - self._run_started_monotonic), 3)
        planned_total = round(
            sum(
                float(st.planned_seconds or 0.0)
                for st in self.pipeline.step_states.values()
                if st.status != NodeStatus.SKIPPED
            ),
            2,
        )
        preset = self.pipeline.preset
        state = self.pipeline.project_state
        steps_rows: list[dict[str, Any]] = []
        for step in StepId:
            st = self.pipeline.step_states[step]
            steps_rows.append(
                {
                    "step_id": int(step),
                    "step_code": step.display_code,
                    "step_name": step.label,
                    "enabled": self.pipeline.config.is_step_enabled(step),
                    "status": st.status.value,
                    "sub_mode": st.sub_mode,
                    "planned_sec": round(float(st.planned_seconds), 2) if st.planned_seconds is not None else None,
                    "actual_sec": round(float(st.elapsed_seconds), 3) if st.elapsed_seconds is not None else None,
                    "started_at": st.started_at_iso,
                    "finished_at": st.finished_at_iso,
                    "metrics": dict(st.metrics),
                }
            )
        record = {
            "run_id": self._run_id,
            "started_at": self._run_started_iso,
            "finished_at": now_iso(),
            "overall_status": status.value,
            "ok": bool(ok),
            "interrupted_step": int(resolved_step) if (not ok and resolved_step is not None) else None,
            "diagnostic": bool(self.diagnostic),
            "preset_id": str(preset.get("id") or self.pipeline.config.preset_id or ""),
            "preset_name": str(preset.get("preset_name") or preset.get("name") or ""),
            "project_name": str(state.get("project_name") or preset.get("project_name") or ""),
            "pack_mode": self.pipeline.config.pack_mode.value,
            "effective_strategy": str(self.pipeline.effective_strategy or ""),
            "version": str(version or ""),
            "estimate_source": self._timing_plan.estimate_source if self._timing_plan is not None else "heuristic",
            "planned_total_sec": planned_total,
            "actual_total_sec": total_actual,
            "steps": steps_rows,
        }
        if self.timing_store is not None and not self.diagnostic:
            self.timing_store.append_run(record)
        return record

    def _finish(
        self,
        ok: bool,
        status: NodeStatus,
        message: str,
        *,
        version: str = "",
        interrupted_step: StepId | None = None,
    ) -> None:
        resolved_step: StepId | None = interrupted_step
        if not ok and resolved_step is None:
            for step, state in self.pipeline.step_states.items():
                if state.status in {NodeStatus.FAILED, NodeStatus.PAUSED}:
                    resolved_step = step
                    break
            if resolved_step is None:
                resolved_step = self._current_step

        # 中断/失败收尾：两层进程清理（预检诊断模式不强杀外部进程）
        if not ok and not self.diagnostic and not self._finish_cleanup_done:
            self._finish_cleanup_done = True
            is_paused_without_cancel = status == NodeStatus.PAUSED and not self.cancel_event.is_set()
            # 第一层：清理 UUL 自身记录的活跃子进程树
            self.request_cancel_active_job(force_shutdown=not is_paused_without_cancel)
            # 第二层：定向清理残留构建工具/SVN（PAUSED 态保留 GUI UnrealEditor.exe）
            self._run_residual_process_cleanup(
                trigger=f"finish:{status.value}",
                include_gui_editor=not is_paused_without_cancel,
                budget_sec=8.0,
            )

        self.journal.write('diagnostics.jsonl', phase='finish', resources=sample(self.context))
        self.journal.write('task.log', level=status.value, message=redact(message))
        self.journal.write('result.json', ok=ok, status=status.value, message=redact(message),
                           step=resolved_step.label if resolved_step is not None else None,
                           elapsed_sec=round(time.monotonic() - self._run_started_monotonic, 3))
        timing_record = self._persist_timing_record(
            ok=ok,
            status=status,
            version=version,
            resolved_step=resolved_step,
        )
        step_label = f"{resolved_step.display_code}. {resolved_step.label}" if (not ok and resolved_step is not None) else ""
        result = PipelineResult(
            ok,
            status,
            message,
            str(self.pipeline.effective_strategy or ""),
            version,
            {
                int(step): {
                    "status": state.status.value,
                    "message": state.message,
                    "reason": state.reason,
                    "elapsed_seconds": state.elapsed_seconds,
                    "planned_seconds": state.planned_seconds,
                    "sub_mode": state.sub_mode,
                    "metrics": dict(state.metrics),
                    "result": dict(state.result),
                }
                for step, state in self.pipeline.step_states.items()
            },
            dict(self.pipeline.preview),
            int(resolved_step) if (not ok and resolved_step is not None) else None,
            step_label,
        )
        payload = result.as_dict()
        payload["timing"] = timing_record
        payload["trigger"] = (
            "diagnostic"
            if self.diagnostic
            else ("remote" if self.pipeline.config.unattended else "manual")
        )
        payload["unattended"] = bool(self.pipeline.config.unattended)
        payload["run_id"] = self._run_id
        payload["project_name"] = str(
            self.pipeline.project_state.get("project_name")
            or self.pipeline.preset.get("project_name")
            or ""
        )
        payload["preset_name"] = str(
            self.pipeline.preset.get("preset_name")
            or self.pipeline.preset.get("name")
            or ""
        )
        payload["preset_id"] = str(
            self.pipeline.preset.get("id")
            or self.pipeline.config.preset_id
            or ""
        )
        payload["pack_mode"] = self.pipeline.config.pack_mode.value
        payload["cancelled"] = bool(self.cancel_event.is_set())
        self.completed.emit(payload)


class AutoPackOrchestrator(QObject):
    """拥有线程、取消事件和断点状态的流水线控制器。"""

    step_updated = Signal(int, str, dict)
    step_progress = Signal(int, dict)
    plan_updated = Signal(dict)
    log_message = Signal(str, str)
    completed = Signal(dict)
    running_changed = Signal(bool)
    calibrated = Signal(float)
    first_pack_confirmation_requested = Signal(dict)

    def __init__(self, context, parent=None, *, timing_store: TimingLogStore | None = None, first_pack_confirmer=None) -> None:
        super().__init__(parent)
        self.context = context
        self.timing_store = timing_store if timing_store is not None else TimingLogStore()
        self.first_pack_confirmer = first_pack_confirmer
        self._first_pack_ui_attached = False
        self.thread: QThread | None = None
        self.task: _PipelineTask | None = None
        self.cancel_event = threading.Event()
        self.pipeline: PipelineContext | None = None
        self._last_config: PipelineConfig | None = None
        self._last_preset: dict[str, Any] = {}
        self._last_diagnostic: bool = False
        self.paused = False
        self._paused_step: int | None = None
        self._terminal_emitted_for_run = False

    def _is_last_unattended(self) -> bool:
        return bool(getattr(self._last_config, "unattended", False))

    def _build_cancel_result(self, reason: str = "任务已取消", *, cancel_source: str = "cancel") -> dict[str, Any]:
        step_int = self._paused_step
        step_label = ""
        if step_int is not None:
            try:
                sid = StepId(int(step_int))
                step_label = f"{sid.display_code}. {sid.label}"
            except (TypeError, ValueError):
                step_int = None
        preset = self._last_preset or {}
        project_state = self.pipeline.project_state if self.pipeline is not None else {}
        pack_mode = self._last_config.pack_mode.value if self._last_config is not None else ""
        unattended = self._is_last_unattended()
        run_trigger = "diagnostic" if self._last_diagnostic else ("remote" if unattended else "manual")
        return {
            "ok": False,
            "status": NodeStatus.FAILED.value,
            "message": reason,
            "interrupted_step": step_int,
            "interrupted_step_label": step_label,
            "trigger": run_trigger,
            "cancel_source": cancel_source,
            "unattended": unattended,
            "cancelled": True,
            "project_name": str(project_state.get("project_name") or preset.get("project_name") or ""),
            "preset_name": str(preset.get("preset_name") or preset.get("name") or ""),
            "preset_id": str(preset.get("id") or (self._last_config.preset_id if self._last_config else "")),
            "pack_mode": pack_mode,
        }

    def _cleanup_residual_for_last_run(
        self,
        *,
        trigger: str,
        include_gui_editor: bool,
        budget_sec: float,
        async_run: bool = False,
    ) -> None:
        if self._last_diagnostic:
            return
        preset = self._last_preset or {}
        state = (self.pipeline.project_state if self.pipeline is not None else {}) or {}
        project_root = str(state.get("project_root") or preset.get("project_root") or "").strip()
        uproject_path = str(state.get("uproject_path") or preset.get("uproject_path") or "").strip()
        if not project_root and not uproject_path:
            return
        output_dirs = [
            str(v).strip()
            for v in (
                preset.get("release_dir"),
                preset.get("staging_dir"),
                preset.get("output_dir"),
                preset.get("local_store_dir"),
            )
            if str(v or "").strip()
        ]
        journal = self.task.journal if self.task is not None else None

        def _do_cleanup() -> None:
            try:
                cleanup_residual_processes(
                    trigger=trigger,
                    project_root=project_root,
                    uproject_path=uproject_path,
                    wc_root=project_root,
                    output_dirs=output_dirs,
                    include_gui_editor=include_gui_editor,
                    budget_sec=budget_sec,
                    journal=journal,
                )
            except Exception:
                pass

        if async_run:
            threading.Thread(target=_do_cleanup, name=f"autopack-proc-cleanup-{trigger}", daemon=True).start()
        else:
            _do_cleanup()

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.isRunning()

    def start(self, preset: dict[str, Any], config: PipelineConfig | None = None, *, diagnostic: bool = False) -> bool:
        if self.thread is not None or (self.paused and self._is_last_unattended()):
            return False
        self.paused = False
        self._paused_step = None
        self._terminal_emitted_for_run = False
        self.cancel_event.clear()
        self._last_config = config or PipelineConfig()
        self._last_preset = dict(preset or {})
        self._last_diagnostic = bool(diagnostic)
        self.pipeline = PipelineContext(config=self._last_config, preset=self._last_preset)
        self.thread = QThread(self)
        self.task = _PipelineTask(
            self.context,
            self.pipeline,
            diagnostic=diagnostic,
            cancel_event=self.cancel_event,
            timing_store=self.timing_store,
            first_pack_confirmer=self.first_pack_confirmer,
            has_first_pack_ui=self._first_pack_ui_attached,
        )
        self.task.moveToThread(self.thread)
        self.thread.started.connect(self.task.run)
        self.task.step_updated.connect(self.step_updated)
        self.task.step_progress.connect(self.step_progress)
        self.task.plan_updated.connect(self.plan_updated)
        self.task.log_message.connect(self.log_message)
        self.task.first_pack_confirmation_requested.connect(self.first_pack_confirmation_requested)
        self.task.completed.connect(self._completed)
        self.task.completed.connect(self.thread.quit)
        self.thread.finished.connect(self._thread_finished)
        self.running_changed.emit(True)
        self.thread.start()
        return True

    def continue_current(self, config: PipelineConfig | None = None, preset: dict[str, Any] | None = None) -> bool:
        if self.running or not self.pipeline:
            return False
        if self._is_last_unattended():
            if not self.paused or self.thread is not None:
                return False
            self.paused = False
            self._paused_step = None
            return self.start(self._last_preset, self._last_config)
        effective_preset = dict(preset) if preset else self._last_preset
        return self.start(effective_preset, config or self._last_config)

    def run_diagnostic(self, preset: dict[str, Any], config: PipelineConfig | None = None) -> bool:
        return self.start(preset, config, diagnostic=True)

    def abort_paused_remote(self, reason: str = "用户手动取消远程任务") -> bool:
        if self.thread is not None or not (self.paused and self._is_last_unattended()):
            return False
        self.cancel_event.set()
        cancel_result = self._build_cancel_result(reason, cancel_source="manual_override")
        self.paused = False
        self._paused_step = None
        self.pipeline = None
        if not self._terminal_emitted_for_run:
            self._terminal_emitted_for_run = True
            self.completed.emit(cancel_result)
        self.running_changed.emit(False)
        return True

    def cancel(self) -> None:
        self.cancel_event.set()
        if self.task is not None:
            self.task.request_cancel_active_job(force_shutdown=False)
        if self.paused and self.thread is None:
            cancel_result = self._build_cancel_result("任务已取消", cancel_source="cancel")
            self.paused = False
            self._paused_step = None
            self._cleanup_residual_for_last_run(
                trigger="cancel_paused",
                include_gui_editor=True,
                budget_sec=8.0,
                async_run=True,
            )
            self.pipeline = None
            if not self._terminal_emitted_for_run:
                self._terminal_emitted_for_run = True
                self.completed.emit(cancel_result)
            self.running_changed.emit(False)

    def _completed(self, result: dict) -> None:
        was_cancelled = self.cancel_event.is_set()
        status = str(result.get("status") or "")
        if was_cancelled:
            result = dict(result, cancelled=True)
            if self._is_last_unattended():
                raw_msg = str(result.get("message") or "").strip()
                norm_msg = raw_msg if (raw_msg and "取消" in raw_msg) else "任务已取消"
                result = dict(
                    result,
                    ok=False,
                    status=NodeStatus.FAILED.value,
                    message=norm_msg,
                    trigger=result.get("trigger") or "remote",
                    cancel_source="cancel",
                    unattended=True,
                )
                status = NodeStatus.FAILED.value
        self.paused = (status == NodeStatus.PAUSED.value) and not was_cancelled
        if self.paused:
            raw_step = result.get("interrupted_step")
            self._paused_step = int(raw_step) if raw_step is not None else None
        else:
            self._paused_step = None
            self._terminal_emitted_for_run = True
        self.completed.emit(result)

    def _thread_finished(self) -> None:
        if self.task is not None:
            self.task.deleteLater()
        if self.thread is not None:
            self.thread.deleteLater()
        self.task = None
        self.thread = None
        if self.paused and self.cancel_event.is_set():
            cancel_result = self._build_cancel_result("任务已取消", cancel_source="cancel")
            self.paused = False
            self._paused_step = None
            self.pipeline = None
            if not self._terminal_emitted_for_run:
                self._terminal_emitted_for_run = True
                self.completed.emit(cancel_result)
        self.running_changed.emit(False)

    def shutdown(self) -> None:
        task_ref = self.task
        self.cancel()
        if self.thread is not None and self.thread.isRunning():
            if not self.thread.wait(2500):
                if self.task is not None:
                    self.task.request_cancel_active_job(force_shutdown=True)
                self.thread.quit()
                self.thread.wait(2500)
        elif self.task is not None:
            self.task.request_cancel_active_job(force_shutdown=True)
        need_second_layer = task_ref is None or not getattr(task_ref, "_finish_cleanup_done", False)
        if need_second_layer:
            self._cleanup_residual_for_last_run(
                trigger="shutdown",
                include_gui_editor=True,
                budget_sec=3.0,
                async_run=False,
            )
        self.task = None
        self.thread = None
