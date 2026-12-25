"""SVN incomplete 识别、不完整续拉与 AutoPack 步骤 3 终态门禁专项测试。"""
from __future__ import annotations

from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from launcher.plugin_api import PluginContext
from plugins.auto_pack.decision import decide_project_sync
from plugins.auto_pack.models import NodeStatus, PackMode, PipelineConfig, PipelineContext, StepId
from plugins.auto_pack.orchestrator import _PipelineTask
from plugins.oss_publisher.slimming.operations import run_slim_restore
from plugins.vcs_manager import VcsCheckerService
from plugins.vcs_manager.svn_client import parse_svn_status_xml


ROOT = Path(__file__).resolve().parents[1]
app = QApplication.instance() or QApplication([])


class _MockContext(PluginContext):
    def __init__(self, services: dict):
        super().__init__(ROOT)
        self._test_services = services

    def get_service(self, service_id: str):
        return self._test_services.get(service_id)


class _StubWorkerJob(QObject):
    event_received = Signal(dict)
    completed = Signal(bool)

    def __init__(self, recorder: list[str], results: dict[str, dict]):
        super().__init__()
        self._recorder = recorder
        self._results = results

    def start(self, operation: str, params: dict, launcher_root: str, credentials=None) -> None:
        self._recorder.append(operation)
        payload = dict(self._results.get(operation) or {"ok": True})
        ok = bool(payload.pop("ok", True))

        def _deliver() -> None:
            if not ok and payload.get("error"):
                self.event_received.emit({"event": "error", "message": payload["error"]})
            if payload:
                self.event_received.emit({"event": "result", "data": payload})
            self.completed.emit(ok)

        QTimer.singleShot(0, _deliver)

    def cancel(self) -> None:
        pass

    def shutdown(self) -> None:
        pass


class AutoPackSvnSyncGuardTests(unittest.TestCase):
    def test_parse_svn_status_xml_exposes_incomplete(self):
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<status>
  <target path="E:\\Demo">
    <entry path="E:\\Demo">
      <wc-status item="incomplete" props="none" revision="317"/>
    </entry>
  </target>
</status>
"""
        summary = parse_svn_status_xml(xml, r"E:\Demo")
        self.assertTrue(summary.has_incomplete)
        self.assertEqual(len(summary.incomplete_entries), 1)

        svc = VcsCheckerService(PluginContext(ROOT))
        with mock.patch.object(svc, "get_svn_executable", return_value="svn.exe"), \
             mock.patch("plugins.vcs_manager._run_cli_sync_detailed", return_value=(0, xml, "", False, False)):
            res = svc.inspect_svn_repo(r"E:\Demo", include_remote=True)
        self.assertTrue(res["ok"])
        self.assertTrue(res["incomplete"])
        self.assertFalse(res["clean"])
        self.assertEqual(len(res["incomplete_items"]), 1)

    def test_decide_project_sync_blocks_check_failure_and_routes_incomplete(self):
        failed = decide_project_sync(
            {
                "root_exists": True,
                "has_svn": True,
                "has_uproject": False,
                "ok": False,
                "timed_out": True,
                "error": "命令执行超时（超过 600 秒）",
            }
        )
        self.assertFalse(failed.ok)
        self.assertEqual(failed.status, NodeStatus.FAILED)
        self.assertIn("超时", failed.reason)

        incomplete = decide_project_sync(
            {
                "root_exists": True,
                "has_svn": True,
                "has_uproject": False,
                "ok": True,
                "incomplete": True,
            }
        )
        self.assertTrue(incomplete.ok)
        self.assertEqual(incomplete.action, "update")
        self.assertTrue(incomplete.details.get("incomplete"))

    def test_slim_restore_resumes_incomplete_working_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_root = Path(tmp) / "Demo"
            (project_root / ".svn").mkdir(parents=True)
            records_path = Path(tmp) / "records.json"

            fake_backend = mock.Mock()
            fake_backend.has_incomplete_working_copy.return_value = True
            fake_backend.resume_incomplete_checkout.return_value = {
                "mode": "resume_update",
                "project_root": str(project_root),
                "message": "已续拉补全",
            }
            with mock.patch("plugins.oss_publisher.slimming.operations._make_backend", return_value=fake_backend):
                res = run_slim_restore(
                    {"project_root": str(project_root), "records_path": str(records_path)},
                )
            self.assertTrue(res["ok"])
            self.assertEqual(res["mode"], "resume_update")
            fake_backend.resume_incomplete_checkout.assert_called_once()
            fake_backend.restore_from_local_svn.assert_not_called()

            # 完整工作副本仍严格走离线 revert -R，不触发 resume_incomplete_checkout
            fake_backend2 = mock.Mock()
            fake_backend2.has_incomplete_working_copy.return_value = False
            fake_backend2.restore_from_local_svn.return_value = {
                "mode": "revert",
                "project_root": str(project_root),
                "message": "离线还原完成",
            }
            with mock.patch("plugins.oss_publisher.slimming.operations._make_backend", return_value=fake_backend2):
                res2 = run_slim_restore(
                    {"project_root": str(project_root), "records_path": str(records_path)},
                )
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["mode"], "revert")
            fake_backend2.restore_from_local_svn.assert_called_once()
            fake_backend2.resume_incomplete_checkout.assert_not_called()

    def _make_base_config(self) -> PipelineConfig:
        enabled = {s: False for s in StepId}
        enabled[StepId.PROJECT_SYNC] = True
        enabled[StepId.RUNTIME_BUILD] = True
        return PipelineConfig(
            preset_id="p1",
            pack_mode=PackMode.LOCAL,
            enabled_steps=enabled,
        )

    def test_orchestrator_step3_blocks_on_inspect_timeout_and_never_enters_step5(self):
        recorder: list[str] = []
        state = {
            "project_root": "E:/Demo",
            "project_name": "Demo",
            "root_exists": True,
            "dir_empty": False,
            "has_svn": True,
            "has_uproject": False,
            "svn_url": "http://172.16.1.13:3690/Demo",
            "cooked": {"target_exists": False},
            "runtime": {"runtime_ready": False},
        }
        oss = {
            "inspect_project_state": lambda _preset: dict(state),
            "build_operation_params": lambda _preset, op, ov: {"operation": op, **ov},
            "create_worker_job": lambda _parent=None: _StubWorkerJob(recorder, {"slim_restore": {"ok": True}}),
            "get_active_credentials": lambda _preset: {},
        }
        checker = {
            "inspect_svn_repo": lambda _root, include_remote=True, cancel_event=None: {
                "ok": False,
                "locked": False,
                "incomplete": False,
                "timed_out": True,
                "cancelled": False,
                "error": "命令执行超时（超过 600 秒）",
            },
        }
        ctx = _MockContext({"oss.publisher": oss, "vcs.checker": checker})
        pipeline = PipelineContext(preset={"id": "p1", "project_root": "E:/Demo"}, config=self._make_base_config())
        task = _PipelineTask(ctx, pipeline, diagnostic=False, cancel_event=threading.Event())
        completed_payload: list[dict] = []
        task.completed.connect(completed_payload.append)
        task.run()

        self.assertEqual(len(completed_payload), 1)
        self.assertFalse(completed_payload[0]["ok"])
        self.assertEqual(completed_payload[0]["status"], "failed")
        self.assertEqual(completed_payload[0]["interrupted_step"], int(StepId.PROJECT_SYNC))
        self.assertEqual(pipeline.step_states[StepId.PROJECT_SYNC].status, NodeStatus.FAILED)
        self.assertNotIn("stage", recorder)

    def test_orchestrator_step3_resumes_incomplete_and_succeeds_when_uproject_restored(self):
        recorder: list[str] = []
        call_log: list[str] = []
        repo_state = {"has_uproject": False, "incomplete": True}

        def inspect_state(_preset):
            return {
                "project_root": "E:/Demo",
                "project_name": "Demo",
                "root_exists": True,
                "dir_empty": False,
                "has_svn": True,
                "has_uproject": repo_state["has_uproject"],
                "svn_url": "http://172.16.1.13:3690/Demo",
                "cooked": {"target_exists": False},
                "runtime": {"runtime_ready": False},
            }

        def inspect_svn(_root, include_remote=True, cancel_event=None):
            call_log.append(f"inspect:{include_remote}")
            return {
                "ok": True,
                "locked": False,
                "incomplete": repo_state["incomplete"],
                "incomplete_items": [{"path": "."}] if repo_state["incomplete"] else [],
                "local_changes": [],
                "remote_updates": [],
                "conflicts": [],
                "clean": not repo_state["incomplete"],
                "timed_out": False,
                "cancelled": False,
                "error": "",
            }

        def cleanup_svn(_root, cancel_event=None):
            call_log.append("cleanup")
            return {"ok": True}

        def update_svn(_root, cancel_event=None):
            call_log.append("update")
            repo_state["incomplete"] = False
            repo_state["has_uproject"] = True
            return {"ok": True, "updated": True, "conflicts": [], "incomplete": False}

        oss = {
            "inspect_project_state": inspect_state,
            "build_operation_params": lambda _preset, op, ov: {"operation": op, **ov},
            "create_worker_job": lambda _parent=None: _StubWorkerJob(recorder, {"slim_restore": {"ok": True}, "stage": {"ok": True}}),
            "get_active_credentials": lambda _preset: {},
        }
        checker = {
            "inspect_svn_repo": inspect_svn,
            "cleanup_svn_repo": cleanup_svn,
            "update_svn_repo": update_svn,
        }
        ctx = _MockContext({"oss.publisher": oss, "vcs.checker": checker})
        pipeline = PipelineContext(preset={"id": "p1", "project_root": "E:/Demo"}, config=self._make_base_config())
        task = _PipelineTask(ctx, pipeline, diagnostic=False, cancel_event=threading.Event())
        completed_payload: list[dict] = []
        task.completed.connect(completed_payload.append)
        task.run()

        self.assertTrue(completed_payload[0]["ok"])
        self.assertEqual(pipeline.step_states[StepId.PROJECT_SYNC].status, NodeStatus.SUCCESS)
        self.assertIn("cleanup", call_log)
        self.assertIn("update", call_log)
        self.assertIn("stage", recorder)

    def test_orchestrator_step3_blocks_if_uproject_missing_after_sync(self):
        recorder: list[str] = []
        state = {
            "project_root": "E:/Demo",
            "project_name": "Demo",
            "root_exists": True,
            "dir_empty": False,
            "has_svn": True,
            "has_uproject": False,
            "svn_url": "http://172.16.1.13:3690/Demo",
            "cooked": {"target_exists": False},
            "runtime": {"runtime_ready": False},
        }
        oss = {
            "inspect_project_state": lambda _preset: dict(state),
            "build_operation_params": lambda _preset, op, ov: {"operation": op, **ov},
            "create_worker_job": lambda _parent=None: _StubWorkerJob(recorder, {"slim_restore": {"ok": True}}),
            "get_active_credentials": lambda _preset: {},
        }
        checker = {
            "inspect_svn_repo": lambda _root, include_remote=True, cancel_event=None: {
                "ok": True,
                "locked": False,
                "incomplete": False,
                "local_changes": [],
                "remote_updates": [],
                "conflicts": [],
                "clean": True,
                "error": "",
            },
        }
        ctx = _MockContext({"oss.publisher": oss, "vcs.checker": checker})
        pipeline = PipelineContext(preset={"id": "p1", "project_root": "E:/Demo"}, config=self._make_base_config())
        task = _PipelineTask(ctx, pipeline, diagnostic=False, cancel_event=threading.Event())
        completed_payload: list[dict] = []
        task.completed.connect(completed_payload.append)
        task.run()

        self.assertFalse(completed_payload[0]["ok"])
        self.assertEqual(pipeline.step_states[StepId.PROJECT_SYNC].status, NodeStatus.FAILED)
        self.assertNotIn("stage", recorder)

    def test_orchestrator_step3_strict_cleanup_failure_records_structured_fields_and_skips_update(self):
        """步骤 3 遇到 locked/incomplete 且根目录 cleanup 失败时，绝不再调 svn update，并落盘结构化失败字段。"""
        recorder: list[str] = []
        call_log: list[str] = []
        state = {
            "project_root": "E:/Demo",
            "project_name": "Demo",
            "root_exists": True,
            "dir_empty": False,
            "has_svn": True,
            "has_uproject": True,
            "svn_url": "http://172.16.1.13:3690/Demo",
            "cooked": {"target_exists": False},
            "runtime": {"runtime_ready": False},
        }
        oss = {
            "inspect_project_state": lambda _preset: dict(state),
            "build_operation_params": lambda _preset, op, ov: {"operation": op, **ov},
            "create_worker_job": lambda _parent=None: _StubWorkerJob(recorder, {"stage": {"ok": True}}),
            "get_active_credentials": lambda _preset: {},
        }

        def inspect_svn(_root, include_remote=True, cancel_event=None):
            call_log.append("inspect")
            return {
                "ok": False,
                "locked": True,
                "incomplete": True,
                "local_changes": [],
                "remote_updates": [],
                "conflicts": [],
                "clean": False,
                "error": "svn: E155004: Working copy locked",
            }

        def cleanup_svn(root, cancel_event=None, auto_clear_readonly=False, pre_cleanup_hook=None):
            call_log.append(f"cleanup:{root}:{auto_clear_readonly}")
            if callable(pre_cleanup_hook):
                pre_cleanup_hook(root)
            return {
                "ok": False,
                "wc_root": root,
                "attempts": 2,
                "error": "svn: E155009 + E720005: Access is denied",
                "error_codes": ["E155009", "E720005"],
                "blocked_rel_paths": [f"Content/WH_UI/Asset_{i}.uasset" for i in range(12)],
                "access_denied": True,
                "readonly_cleared": ["Content/WH_UI/Asset_0.uasset"],
            }

        def update_svn(_root, cancel_event=None):
            call_log.append("update")
            return {"ok": True}

        checker = {
            "resolve_svn_wc_root": lambda _root, cancel_event=None: "E:/Demo",
            "inspect_svn_repo": inspect_svn,
            "cleanup_svn_repo": cleanup_svn,
            "update_svn_repo": update_svn,
        }
        ctx = _MockContext({"oss.publisher": oss, "vcs.checker": checker})
        pipeline = PipelineContext(preset={"id": "p1", "project_root": "E:/Demo"}, config=self._make_base_config())
        task = _PipelineTask(ctx, pipeline, diagnostic=False, cancel_event=threading.Event())
        completed_payload: list[dict] = []
        task.completed.connect(completed_payload.append)
        with mock.patch("plugins.auto_pack.orchestrator.cleanup_residual_processes", return_value={"terminated_pids": [999], "warnings": []}):
            task.run()

        self.assertFalse(completed_payload[0]["ok"])
        self.assertEqual(completed_payload[0]["status"], "failed")
        step_state = pipeline.step_states[StepId.PROJECT_SYNC]
        self.assertEqual(step_state.status, NodeStatus.FAILED)
        self.assertEqual(step_state.result.get("failure_kind"), "svn_lock_cleanup_failed")
        self.assertEqual(step_state.result.get("error_codes"), ["E155009", "E720005"])
        self.assertEqual(len(step_state.result.get("blocked_files") or []), 10)
        self.assertTrue(step_state.result.get("blocked_files_truncated"))
        self.assertEqual(step_state.result.get("cleanup_attempts"), 2)
        self.assertTrue(step_state.result.get("access_denied"))
        self.assertEqual(step_state.result.get("readonly_cleared"), ["Content/WH_UI/Asset_0.uasset"])
        self.assertEqual(step_state.result.get("process_cleanup", {}).get("terminated_pids"), [999])
        self.assertNotIn("update", call_log)
        self.assertNotIn("stage", recorder)

    def test_orchestrator_unattended_auto_cleans_lock_and_continues(self):
        """远程 unattended 遇 locked/incomplete 自动清理残留进程并执行根目录 cleanup，成功后继续打包。"""
        recorder: list[str] = []
        call_log: list[str] = []
        repo_state = {"locked": True, "incomplete": True}
        with tempfile.TemporaryDirectory() as tmp:
            project_root = Path(tmp) / "Demo"
            (project_root / ".svn").mkdir(parents=True)
            (project_root / "Demo.uproject").write_text("{}", encoding="utf-8")

            state = {
                "project_root": str(project_root),
                "project_name": "Demo",
                "root_exists": True,
                "dir_empty": False,
                "has_svn": True,
                "has_uproject": True,
                "svn_url": "http://172.16.1.13:3690/Demo",
                "cooked": {"target_exists": False},
                "runtime": {"runtime_ready": False},
            }
            oss = {
                "inspect_project_state": lambda _preset: dict(state),
                "build_operation_params": lambda _preset, op, ov: {"operation": op, **ov},
                "create_worker_job": lambda _parent=None: _StubWorkerJob(recorder, {"stage": {"ok": True}}),
                "get_active_credentials": lambda _preset: {},
            }

            def inspect_svn(_root, include_remote=True, cancel_event=None):
                call_log.append(f"inspect:{include_remote}")
                return {
                    "ok": not repo_state["locked"],
                    "locked": repo_state["locked"],
                    "incomplete": repo_state["incomplete"],
                    "local_changes": [],
                    "remote_updates": [],
                    "conflicts": [],
                    "clean": not repo_state["locked"] and not repo_state["incomplete"],
                    "error": "locked" if repo_state["locked"] else "",
                }

            def cleanup_svn(root, cancel_event=None, auto_clear_readonly=False, pre_cleanup_hook=None):
                call_log.append("cleanup")
                repo_state["locked"] = False
                return {"ok": True, "wc_root": root, "attempts": 1}

            def update_svn(_root, cancel_event=None, auto_clear_readonly=True, pre_cleanup_hook=None):
                call_log.append("update")
                repo_state["incomplete"] = False
                return {"ok": True, "updated": True, "conflicts": [], "incomplete": False}

            checker = {
                "get_svn_executable": lambda: "svn.exe",
                "resolve_svn_wc_root": lambda _root, cancel_event=None: str(project_root),
                "inspect_svn_repo": inspect_svn,
                "cleanup_svn_repo": cleanup_svn,
                "update_svn_repo": update_svn,
            }
            cfg = self._make_base_config()
            cfg.unattended = True
            ctx = _MockContext({"oss.publisher": oss, "vcs.checker": checker})
            preset = {"id": "p1", "project_root": str(project_root), "svn_url": "http://172.16.1.13:3690/Demo"}
            pipeline = PipelineContext(preset=preset, config=cfg)
            task = _PipelineTask(ctx, pipeline, diagnostic=False, cancel_event=threading.Event())
            completed_payload: list[dict] = []
            task.completed.connect(completed_payload.append)
            fake_info = mock.Mock(returncode=0, stdout=b"http://172.16.1.13:3690/Demo\n")
            with mock.patch("plugins.auto_pack.orchestrator.subprocess.run", return_value=fake_info), \
                 mock.patch("plugins.auto_pack.orchestrator.cleanup_residual_processes", return_value={"terminated_pids": [], "warnings": []}):
                task.run()

            self.assertTrue(completed_payload[0]["ok"])
            self.assertEqual(pipeline.step_states[StepId.PROJECT_SYNC].status, NodeStatus.SUCCESS)
            self.assertIn("cleanup", call_log)
            self.assertIn("update", call_log)
            self.assertIn("stage", recorder)


if __name__ == "__main__":
    unittest.main()
