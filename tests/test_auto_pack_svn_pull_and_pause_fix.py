"""AutoPack SVN 默认仅拉取、步骤 3 冲突检测收口与无人值守暂停锁死修复回归测试。"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication, QMessageBox

from launcher.plugin_api import PluginContext
from plugins.auto_pack.config_store import AutoPackConfigStore, default_config_values
from plugins.auto_pack.decision import decide_project_sync
from plugins.auto_pack.executor import PackExecutor
from plugins.auto_pack.models import NodeStatus, PackMode, PipelineConfig, PipelineContext, StepId
from plugins.auto_pack.orchestrator import AutoPackOrchestrator, _PipelineTask
from plugins.auto_pack.page import AutoPackPage


ROOT = Path(__file__).resolve().parents[1]
URL = "https://svn.example.com/demo/trunk"
app = QApplication.instance() or QApplication([])


class _MockContext(PluginContext):
    def __init__(self, project_root: Path, services: dict | None = None) -> None:
        super().__init__(project_root)
        self._test_services = dict(services or {})

    def get_service(self, service_id: str):
        return self._test_services.get(service_id)


def _step3_only_config(*, unattended: bool = True, project_pull_only: bool = True) -> PipelineConfig:
    enabled = {s: False for s in StepId}
    enabled[StepId.PROJECT_SYNC] = True
    return PipelineConfig(
        unattended=unattended,
        preset_id="p1",
        pack_mode=PackMode.LOCAL,
        project_pull_only=project_pull_only,
        enabled_steps=enabled,
    )


class AutoPackPullOnlyDefaultTests(unittest.TestCase):
    def test_pull_only_defaults_and_legacy_config_compatibility(self):
        self.assertTrue(PipelineConfig().project_pull_only)
        self.assertTrue(default_config_values()["project_pull_only"])

        # 纯函数默认签名保持 pull_only=False
        dec = decide_project_sync(
            {"root_exists": True, "has_svn": True, "has_uproject": True, "local_changes": [{"path": "a.ini"}]}
        )
        self.assertEqual(dec.status, NodeStatus.PAUSED)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # PackExecutor.prepare 显式产出 project_pull_only=True
            oss = Mock()
            oss.list_presets.return_value = [
                {
                    "id": "p1",
                    "project_root": str(root),
                    "svn_url": URL,
                    "local_store_dir": str(root / "local"),
                    "enable_cloud_store": False,
                }
            ]
            ctx = _MockContext(root, {"oss.publisher": oss})
            controller = AutoPackOrchestrator(ctx)
            executor = PackExecutor(ctx, controller)
            _preset, config, _sec = executor.prepare(URL, False)
            self.assertTrue(config.unattended)
            self.assertTrue(config.project_pull_only)

            # 历史 auto_pack.json：显式 false 保留；缺失键默认 True
            storage = root / "auto_pack.json"
            storage.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "configs": [
                            {"id": "explicit-false", "config_name": "旧显式关", "project_pull_only": False},
                            {"id": "missing-key", "config_name": "旧缺省键"},
                        ],
                        "last_config_id": "explicit-false",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            store = AutoPackConfigStore(storage)
            self.assertFalse(store.get_config("explicit-false")["project_pull_only"])
            self.assertTrue(store.get_config("missing-key")["project_pull_only"])


class AutoPackStep3UnattendedAndConflictTests(unittest.TestCase):
    def _make_task(self, tmp: Path, checker_service: dict, *, unattended: bool = True, pull_only: bool = True):
        (tmp / ".svn").mkdir(exist_ok=True)
        (tmp / "Demo.uproject").write_text("{}", encoding="utf-8")
        state = {
            "project_root": str(tmp),
            "project_name": "DemoGame",
            "root_exists": True,
            "dir_empty": False,
            "has_svn": True,
            "has_uproject": True,
            "svn_url": URL,
        }
        oss_service = {"inspect_project_state": lambda _preset: dict(state)}
        ctx = _MockContext(tmp, {"oss.publisher": oss_service, "vcs.checker": checker_service})
        cfg = _step3_only_config(unattended=unattended, project_pull_only=pull_only)
        pipeline = PipelineContext(
            config=cfg,
            preset={"id": "p1", "project_root": str(tmp), "project_name": "DemoGame", "svn_url": URL},
        )
        task = _PipelineTask(ctx, pipeline, diagnostic=False, cancel_event=threading.Event())
        results: list[dict] = []
        task.completed.connect(results.append)
        return task, pipeline, results

    def test_unattended_ordinary_local_changes_updates_and_logs_pull_only(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            update_calls: list[str] = []
            inspect_calls: list[bool] = []

            def inspect_svn(_root, include_remote=True, cancel_event=None):
                inspect_calls.append(include_remote)
                if include_remote:
                    return {
                        "ok": True,
                        "clean": False,
                        "local_changes": [{"path": "Config/DefaultGame.ini", "status": "M"}],
                        "remote_updates": [{"path": "Content/MapA.umap"}],
                        "conflicts": [],
                    }
                return {"ok": True, "clean": False, "local_changes": [{"path": "Config/DefaultGame.ini", "status": "M"}], "conflicts": []}

            checker = {
                "get_svn_executable": lambda: "svn.exe",
                "inspect_svn_repo": inspect_svn,
                "update_svn_repo": lambda root, cancel_event=None: (update_calls.append(root) or {"ok": True, "updated": True, "conflicts": []}),
            }
            task, pipeline, results = self._make_task(tmp, checker, unattended=True, pull_only=True)
            with patch("plugins.auto_pack.orchestrator.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=URL.encode())):
                task.run()

            self.assertEqual(len(results), 1)
            self.assertTrue(results[0]["ok"])
            self.assertEqual(pipeline.step_states[StepId.PROJECT_SYNC].status, NodeStatus.SUCCESS)
            self.assertEqual(update_calls, [str(tmp)])
            self.assertEqual(inspect_calls, [True, False])

            svn_log = (task.journal.folder / "svn.log").read_text(encoding="utf-8").strip().splitlines()
            first_entry = json.loads(svn_log[0])
            self.assertTrue(first_entry["pull_only"])
            self.assertEqual(first_entry["remote_updates"], 1)

    def test_unattended_ordinary_local_changes_no_remote_updates_succeeds_without_update(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            update_calls: list[str] = []
            checker = {
                "get_svn_executable": lambda: "svn.exe",
                "inspect_svn_repo": lambda _root, include_remote=True, cancel_event=None: {
                    "ok": True,
                    "clean": False,
                    "local_changes": [{"path": "Config/DefaultGame.ini", "status": "M"}],
                    "remote_updates": [],
                    "conflicts": [],
                },
                "update_svn_repo": lambda root, cancel_event=None: (update_calls.append(root) or {"ok": True}),
            }
            task, pipeline, results = self._make_task(tmp, checker, unattended=True, pull_only=True)
            with patch("plugins.auto_pack.orchestrator.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=URL.encode())):
                task.run()

            self.assertTrue(results[0]["ok"])
            self.assertEqual(pipeline.step_states[StepId.PROJECT_SYNC].status, NodeStatus.SUCCESS)
            self.assertEqual(update_calls, [])

    def test_unattended_empty_svn_exe_and_non_utf8_url_output_handled_safely(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            checker_empty = {"get_svn_executable": lambda: ""}
            task, pipeline, results = self._make_task(tmp, checker_empty, unattended=True)
            task.run()
            self.assertFalse(results[0]["ok"])
            self.assertEqual(results[0]["status"], "failed")
            self.assertEqual(pipeline.step_states[StepId.PROJECT_SYNC].status, NodeStatus.FAILED)

            checker_bad_bytes = {"get_svn_executable": lambda: "svn.exe"}
            task2, _pipeline2, results2 = self._make_task(tmp, checker_bad_bytes, unattended=True)
            with patch("plugins.auto_pack.orchestrator.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=b"\xff\xfehttps://other")):
                task2.run()
            self.assertFalse(results2[0]["ok"])
            self.assertEqual(results2[0]["status"], "failed")

    def test_conflict_path1_pre_update_check_sanitized_and_truncated(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            long_rel = "Content/" + ("VeryLongFolderName_" * 6) + "Asset.uasset"
            conflicts = [
                {"path": long_rel, "full_path": r"F:\SecretMachine\SecretUser\DemoGame\Asset.uasset", "status": "C"}
            ] + [
                {"path": f"Content/Maps/Map_{i}.umap", "full_path": rf"F:\Secret\Map_{i}.umap", "status": "C"}
                for i in range(11)
            ]
            checker = {
                "get_svn_executable": lambda: "svn.exe",
                "inspect_svn_repo": lambda _root, include_remote=True, cancel_event=None: {
                    "ok": True,
                    "clean": False,
                    "local_changes": [],
                    "remote_updates": [],
                    "conflicts": conflicts,
                },
            }
            task, pipeline, results = self._make_task(tmp, checker, unattended=True, pull_only=True)
            with patch("plugins.auto_pack.orchestrator.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=URL.encode())):
                task.run()

            self.assertEqual(len(results), 1)
            self.assertFalse(results[0]["ok"])
            self.assertEqual(results[0]["status"], "paused")
            self.assertEqual(results[0]["interrupted_step"], int(StepId.PROJECT_SYNC))
            self.assertLessEqual(len(results[0]["message"]), 240)
            self.assertIn("DemoGame", results[0]["message"])
            self.assertIn("12", results[0]["message"])
            self.assertNotIn("SecretMachine", results[0]["message"])

            step_res = results[0]["steps"][int(StepId.PROJECT_SYNC)]["result"]
            self.assertEqual(step_res["sync_stage"], "pre_update_check")
            self.assertEqual(step_res["project_name"], "DemoGame")
            self.assertEqual(step_res["conflict_count"], 12)
            self.assertTrue(step_res["conflict_truncated"])
            self.assertEqual(len(step_res["conflicts"]), 10)
            for entry in step_res["conflicts"]:
                self.assertLessEqual(len(entry["path"]), 80)
                self.assertNotIn("SecretMachine", entry["path"])
                self.assertNotIn("full_path", entry)

    def test_conflict_path2_post_update_detected_on_post_check(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)

            def inspect_svn(_root, include_remote=True, cancel_event=None):
                if include_remote:
                    return {
                        "ok": True,
                        "clean": False,
                        "local_changes": [{"path": "Config/DefaultEngine.ini", "status": "M"}],
                        "remote_updates": [{"path": "Config/DefaultEngine.ini"}],
                        "conflicts": [],
                    }
                return {
                    "ok": True,
                    "clean": False,
                    "conflicts": [{"path": "Config/DefaultEngine.ini", "full_path": r"F:\Private\DefaultEngine.ini", "status": "C"}],
                }

            checker = {
                "get_svn_executable": lambda: "svn.exe",
                "inspect_svn_repo": inspect_svn,
                "update_svn_repo": lambda _root, cancel_event=None: {"ok": True, "updated": True, "conflicts": []},
            }
            task, _pipeline, results = self._make_task(tmp, checker, unattended=True, pull_only=True)
            with patch("plugins.auto_pack.orchestrator.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=URL.encode())):
                task.run()

            self.assertEqual(results[0]["status"], "paused")
            step_res = results[0]["steps"][int(StepId.PROJECT_SYNC)]["result"]
            self.assertEqual(step_res["sync_stage"], "post_update")
            self.assertEqual(step_res["conflict_count"], 1)
            self.assertEqual(step_res["conflicts"][0]["path"], "Config/DefaultEngine.ini")

    def test_conflict_path3_update_nonzero_triggers_lightweight_reinspect_fallback(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            inspect_calls: list[bool] = []

            def inspect_svn(_root, include_remote=True, cancel_event=None):
                inspect_calls.append(include_remote)
                if include_remote:
                    return {
                        "ok": True,
                        "clean": False,
                        "local_changes": [{"path": "Source/Game.cpp", "status": "M"}],
                        "remote_updates": [{"path": "Source/Game.cpp"}],
                        "conflicts": [],
                    }
                return {
                    "ok": True,
                    "clean": False,
                    "conflicts": [{"path": "Source/Game.cpp", "status": "C"}],
                }

            checker = {
                "get_svn_executable": lambda: "svn.exe",
                "inspect_svn_repo": inspect_svn,
                # vcs_manager 在 svn update 非零退出时直接返回 conflicts: []
                "update_svn_repo": lambda _root, cancel_event=None: {"ok": False, "conflicts": [], "error": "svn update 退出码 1"},
            }
            task, _pipeline, results = self._make_task(tmp, checker, unattended=True, pull_only=True)
            with patch("plugins.auto_pack.orchestrator.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=URL.encode())):
                task.run()

            self.assertEqual(inspect_calls, [True, False])
            self.assertEqual(results[0]["status"], "paused")
            step_res = results[0]["steps"][int(StepId.PROJECT_SYNC)]["result"]
            self.assertEqual(step_res["sync_stage"], "post_update")
            self.assertEqual(step_res["conflict_count"], 1)
            self.assertEqual(step_res["conflicts"][0]["path"], "Source/Game.cpp")

    def test_update_timeout_does_not_trigger_conflict_fallback(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            inspect_calls: list[bool] = []

            def inspect_svn(_root, include_remote=True, cancel_event=None):
                inspect_calls.append(include_remote)
                return {
                    "ok": True,
                    "clean": True,
                    "local_changes": [],
                    "remote_updates": [{"path": "Content/A.uasset"}],
                    "conflicts": [],
                }

            checker = {
                "get_svn_executable": lambda: "svn.exe",
                "inspect_svn_repo": inspect_svn,
                "update_svn_repo": lambda _root, cancel_event=None: {"ok": False, "timed_out": True, "conflicts": [], "error": "超时"},
            }
            task, _pipeline, results = self._make_task(tmp, checker, unattended=True, pull_only=True)
            with patch("plugins.auto_pack.orchestrator.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=URL.encode())):
                task.run()

            self.assertEqual(inspect_calls, [True])
            self.assertEqual(results[0]["status"], "failed")


class AutoPackPauseLockFixTests(unittest.TestCase):
    def test_cancel_race_between_completed_and_thread_finished_emits_unique_failed_before_not_busy(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            root = Path(tmp_str)
            ctx = _MockContext(root)
            controller = AutoPackOrchestrator(ctx)
            executor = PackExecutor(ctx, controller)

            events: list[tuple[str, object]] = []
            controller.completed.connect(lambda res: events.append(("completed", res)))
            controller.running_changed.connect(lambda running: events.append(("running", running)))
            executor.finished.connect(lambda status, label: events.append(("exec_finished", (status, label))))
            executor.busy_changed.connect(lambda busy: events.append(("exec_busy", busy)))

            # 模拟远程任务已启动且 _completed() 刚置 paused=True，但 thread 尚未完成退出
            controller._last_config = PipelineConfig(unattended=True)
            controller.pipeline = PipelineContext(config=controller._last_config)
            controller.thread = Mock()
            controller.thread.deleteLater = Mock()
            controller.task = Mock()
            controller.task.deleteLater = Mock()
            controller.task.request_cancel_active_job = Mock()
            controller._completed({"ok": False, "status": "paused", "message": "SVN 冲突", "interrupted_step": int(StepId.PROJECT_SYNC)})
            self.assertTrue(controller.paused)
            self.assertEqual(controller._paused_step, int(StepId.PROJECT_SYNC))
            events.clear()

            # 竞态窗口：thread 仍非 None 时调用 cancel()
            controller.cancel()
            self.assertTrue(controller.cancel_event.is_set())
            self.assertEqual(events, [])

            # 随后线程退出触发 _thread_finished()
            controller._thread_finished()
            self.assertFalse(controller.paused)
            self.assertIsNone(controller.thread)
            self.assertIsNone(controller.pipeline)
            self.assertFalse(executor.busy)

            # 必须恰好发一次 failed 终态，且严格先于 running_changed(False) / busy_changed(False)
            completed_events = [e for e in events if e[0] == "completed"]
            self.assertEqual(len(completed_events), 1)
            res = completed_events[0][1]
            self.assertEqual(res["status"], "failed")
            self.assertEqual(res["interrupted_step"], int(StepId.PROJECT_SYNC))
            self.assertEqual(res["trigger"], "remote")
            self.assertEqual(res["cancel_source"], "cancel")
            self.assertTrue(res["unattended"])

            idx_exec_finished = next(i for i, e in enumerate(events) if e[0] == "exec_finished")
            idx_exec_busy = next(i for i, e in enumerate(events) if e[0] == "exec_busy")
            self.assertLess(idx_exec_finished, idx_exec_busy)
            self.assertEqual(events[idx_exec_finished][1][0], "failed")
            self.assertFalse(events[idx_exec_busy][1])

            # 重复 cancel() 不会重复发终态
            events.clear()
            controller.cancel()
            self.assertEqual(events, [])

    def test_paused_cancel_populates_fields_clears_pipeline_and_handles_none_last_config(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            root = Path(tmp_str)
            ctx = _MockContext(root)
            controller = AutoPackOrchestrator(ctx)
            # _last_config 为 None 时调用内部判断不抛出 AttributeError
            self.assertFalse(controller._is_last_unattended())
            self.assertFalse(controller.abort_paused_remote())

            controller._last_config = PipelineConfig(unattended=True)
            controller.pipeline = PipelineContext(config=controller._last_config)
            controller.paused = True
            controller._paused_step = int(StepId.PROJECT_SYNC)
            controller._terminal_emitted_for_run = False

            emitted: list[dict] = []
            controller.completed.connect(emitted.append)
            controller.cancel()

            self.assertFalse(controller.paused)
            self.assertIsNone(controller.pipeline)
            self.assertFalse(controller.continue_current())
            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0]["status"], "failed")
            self.assertEqual(emitted[0]["interrupted_step"], int(StepId.PROJECT_SYNC))
            self.assertEqual(emitted[0]["trigger"], "remote")
            self.assertEqual(emitted[0]["cancel_source"], "cancel")
            self.assertTrue(emitted[0]["unattended"])

    def test_page_refresh_presets_does_not_misenable_diagnostic_and_start_prompts_rescue(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            root = Path(tmp_str)
            preset = {
                "id": "p1",
                "preset_name": "DemoPreset",
                "project_root": str(root),
                "svn_url": URL,
                "enable_local_store": True,
                "enable_cloud_store": False,
                "local_store_dir": str(root / "local"),
            }
            oss_service = {
                "list_presets": lambda: [preset],
                "get_preset": lambda _pid: preset,
                "get_last_preset_id": lambda: "p1",
                "inspect_preset_summary": lambda _p: {"project_root": str(root), "manifest": {"version": "1.00"}},
                "inspect_project_state": lambda _p: {
                    "project_root": str(root),
                    "root_exists": True,
                    "dir_empty": False,
                    "has_svn": True,
                    "has_uproject": True,
                    "editor": {"editor_targets": [], "code_plugins": []},
                    "runtime": {"runtime_ready": True},
                    "cooked": {"target_exists": True},
                    "manifest_exists": True,
                    "manifest_valid": True,
                },
            }
            ctx = _MockContext(root, {"oss.publisher": oss_service})
            page = AutoPackPage(ctx, storage=root / "auto_pack.json")
            self.addCleanup(page.shutdown)

            # 模拟远程任务暂停
            page.orchestrator._last_config = PipelineConfig(unattended=True)
            page.orchestrator._last_preset = dict(preset)
            page.orchestrator.pipeline = PipelineContext(config=page.orchestrator._last_config, preset=preset)
            page.orchestrator.paused = True
            page.orchestrator._paused_step = int(StepId.PROJECT_SYNC)
            page.orchestrator._terminal_emitted_for_run = False
            page._completed({"ok": False, "status": "paused", "message": "SVN 冲突", "interrupted_step": int(StepId.PROJECT_SYNC)})

            self.assertEqual(page.continue_button.text(), "继续远程任务")
            self.assertEqual(page.cancel_button.text(), "取消远程任务")
            self.assertTrue(page.continue_button.isEnabled())
            self.assertTrue(page.cancel_button.isEnabled())
            self.assertTrue(page.start_button.isEnabled())
            self.assertFalse(page.diagnostic_button.isEnabled())
            self.assertIn("远程任务已暂停", page.status_title_label.text())

            # 模拟切页返回触发 refresh_presets()：不得误亮 diagnostic_button，文案保持远程暂停态
            page.refresh_presets()
            self.assertFalse(page.diagnostic_button.isEnabled())
            self.assertEqual(page.continue_button.text(), "继续远程任务")
            self.assertEqual(page.cancel_button.text(), "取消远程任务")

            # 点击「一键开始打包」弹出确认框：点 No 不取消远程任务
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
                page.start_pipeline()
            self.assertTrue(page.orchestrator.paused)

            # 点击「一键开始打包」弹出确认框：点 Yes 先取消远程任务（发 failed + busy=False）再启动手动打包
            started_manual: list[tuple[dict, PipelineConfig]] = []
            completed_results: list[dict] = []
            page.orchestrator.completed.connect(completed_results.append)
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes), \
                 patch.object(page.orchestrator, "start", side_effect=lambda p, c: (started_manual.append((p, c)) or True)):
                page.start_pipeline()

            self.assertFalse(page.orchestrator.paused)
            self.assertEqual(len(completed_results), 1)
            self.assertEqual(completed_results[0]["status"], "failed")
            self.assertEqual(completed_results[0]["trigger"], "remote")
            self.assertEqual(completed_results[0]["cancel_source"], "manual_override")
            self.assertEqual(len(started_manual), 1)
            self.assertFalse(started_manual[0][1].unattended)

    def test_start_diagnostic_continue_do_not_stuck_when_orchestrator_returns_false(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            root = Path(tmp_str)
            preset = {
                "id": "p1",
                "preset_name": "DemoPreset",
                "project_root": str(root),
                "svn_url": URL,
                "enable_local_store": True,
                "enable_cloud_store": False,
                "local_store_dir": str(root / "local"),
            }
            oss_service = {
                "list_presets": lambda: [preset],
                "get_preset": lambda _pid: preset,
                "get_last_preset_id": lambda: "p1",
                "inspect_preset_summary": lambda _p: {"project_root": str(root), "manifest": {"version": "1.00"}},
                "inspect_project_state": lambda _p: {
                    "project_root": str(root),
                    "root_exists": True,
                    "dir_empty": False,
                    "has_svn": True,
                    "has_uproject": True,
                    "editor": {"editor_targets": [], "code_plugins": []},
                    "runtime": {"runtime_ready": True},
                    "cooked": {"target_exists": True},
                    "manifest_exists": True,
                    "manifest_valid": True,
                },
            }
            ctx = _MockContext(root, {"oss.publisher": oss_service})
            page = AutoPackPage(ctx, storage=root / "auto_pack.json")
            self.addCleanup(page.shutdown)

            page.flowchart.set_node_status(StepId.PRE_CHECK, NodeStatus.SUCCESS, "已通过")
            page._update_status_card("已有状态", "已成功", "#56d364", "#3fb950", "保留原状态")

            with patch.object(page.orchestrator, "start", return_value=False), \
                 patch.object(QMessageBox, "warning") as warn_mock:
                page.start_pipeline()
            warn_mock.assert_called_once()
            self.assertEqual(page.flowchart.status(StepId.PRE_CHECK), NodeStatus.SUCCESS)
            self.assertEqual(page.status_badge_label.text(), "已成功")

            with patch.object(page.orchestrator, "run_diagnostic", return_value=False), \
                 patch.object(QMessageBox, "warning") as warn_mock2:
                page.run_diagnostic()
            warn_mock2.assert_called_once()
            self.assertEqual(page.flowchart.status(StepId.PRE_CHECK), NodeStatus.SUCCESS)
            self.assertEqual(page.status_badge_label.text(), "已成功")

            with patch.object(page.orchestrator, "continue_current", return_value=False), \
                 patch.object(QMessageBox, "warning") as warn_mock3:
                page.continue_pipeline()
            warn_mock3.assert_called_once()
            self.assertEqual(page.flowchart.status(StepId.PRE_CHECK), NodeStatus.SUCCESS)
            self.assertEqual(page.status_badge_label.text(), "已成功")


if __name__ == "__main__":
    unittest.main()
