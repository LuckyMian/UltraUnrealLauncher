"""AutoPack 插件发现、降级、流程图并行分支与编排器契约测试。"""
from __future__ import annotations

from pathlib import Path
import threading
import unittest

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from launcher.plugin_api import PluginContext
from launcher.plugin_manager import PluginManager
from plugins.auto_pack.decision import decide_pre_publish, decide_publish
from plugins.auto_pack.flowchart_widget import FlowchartWidget
from plugins.auto_pack.models import NodeStatus, PackMode, PipelineConfig, PipelineContext, StepId
from plugins.auto_pack.orchestrator import _PipelineTask
from plugins.auto_pack.page import AutoPackPage

ROOT = Path(__file__).resolve().parents[1]
app = QApplication.instance() or QApplication([])


class _Context(PluginContext):
    def __init__(self, root, services=None):
        super().__init__(root)
        self._test_services = services or {}

    def get_service(self, service_id):
        return self._test_services.get(service_id)


class _FakeWorkerJob(QObject):
    event_received = Signal(dict)
    completed = Signal(bool)

    def __init__(self, recorder: list[tuple[str, dict]], results: dict[str, dict]) -> None:
        super().__init__()
        self._recorder = recorder
        self._results = results

    def start(self, operation: str, params: dict, launcher_root: str, credentials: dict | None = None) -> None:
        self._recorder.append((operation, dict(params)))
        payload = dict(self._results.get(operation) or {"ok": True})
        ok = bool(payload.pop("ok", True))

        def _deliver() -> None:
            if not ok and payload.get("error"):
                self.event_received.emit({"event": "error", "message": payload["error"]})
            if payload:
                self.event_received.emit({"event": "result", "data": payload})
            self.completed.emit(ok)

        QTimer.singleShot(0, _deliver)

    def shutdown(self) -> None:
        pass


class AutoPackPluginTests(unittest.TestCase):
    def test_plugin_is_discovered(self):
        context = _Context(ROOT)
        manager = PluginManager(ROOT / "plugins", context)
        manager.load()
        self.addCleanup(manager.shutdown)
        self.assertIn("auto.pack", [row.info.id for row in manager.loaded])

    def test_zero_cross_plugin_imports(self):
        for path in (ROOT / "plugins" / "auto_pack").glob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("from plugins.", text)
            self.assertNotIn("import plugins.", text)

    def test_missing_optional_services_degrade_safely(self):
        page = AutoPackPage(_Context(ROOT))
        self.addCleanup(page.shutdown)
        self.assertFalse(page.start_button.isEnabled())
        self.assertIn("未检测到 OSS", page.service_notice.text())
        self.assertFalse(page.profile_combo.isEnabled())

    def test_preview_table_header_is_interactive(self):
        page = AutoPackPage(_Context(ROOT))
        self.addCleanup(page.shutdown)
        header = page.preview_table.horizontalHeader()
        self.assertEqual(header.sectionResizeMode(0), header.ResizeMode.Interactive)
        self.assertFalse(header.stretchLastSection())

    def test_flowchart_has_ten_nodes_with_parallel_publish_tail(self):
        widget = FlowchartWidget()
        self.addCleanup(widget.deleteLater)
        self.assertEqual(len(widget._nodes), 10)
        widget.set_node_status(StepId.PRE_PUBLISH, NodeStatus.SKIPPED, "暂未开发")
        widget.set_node_status(StepId.PUBLISH, NodeStatus.SUCCESS, "发布完成")
        self.assertEqual(widget.status(StepId.PRE_PUBLISH), NodeStatus.SKIPPED)
        self.assertEqual(widget.status(StepId.PUBLISH), NodeStatus.SUCCESS)
        self.assertIn("8a.", widget._nodes[StepId.PRE_PUBLISH].text())
        self.assertIn("8b.", widget._nodes[StepId.PUBLISH].text())

    def test_parallel_publish_decisions(self):
        pre = decide_pre_publish("publish")
        pub = decide_publish("publish")
        self.assertTrue(pre.ok)
        self.assertEqual(pre.status, NodeStatus.SKIPPED)
        self.assertTrue(pub.ok)
        self.assertEqual(pub.action, "publish")

    def _run_pipeline_with_mocks(self, pack_mode: PackMode, *, diagnostic: bool = False, publish_result: dict | None = None):
        calls: list[tuple[str, dict]] = []
        worker_results = {
            "build_editor": {"ok": True},
            "stage": {"ok": True},
            "cook": {"ok": True},
            "pack_dry_run": {"ok": True, "added_count": 1, "modified_count": 0, "deleted_count": 0, "version": "1.01"},
            "pack": {"ok": True, "version": "1.01"},
            "publish": publish_result or {"ok": True, "version": "1.01", "targets": {"local": {"version": "1.01"}}},
        }
        oss_service = {
            "inspect_project_state": lambda _preset: {
                "project_root": "F:/MockProj",
                "root_exists": True,
                "has_svn": False,
                "has_uproject": True,
                "engine": {"version": "5.7.4", "path": "C:/UE_5.7"},
                "engine_association": "5.7",
                "manifest_exists": True,
                "manifest_valid": True,
                "manifest": {"mode": "io", "split_size_mb": 256, "io_response_version": 2, "version": "1.00"},
                "cooked": {"target_exists": True, "has_metadata": True, "shader_mismatch": False},
                # 故意标记 Editor 与 Runtime 均已就绪，验证依然强制重编和重建运行时
                "editor": {
                    "editor_targets": ["MockProjEditor"],
                    "receipt_exists": True,
                    "modules_valid": True,
                    "build_id_match": True,
                    "source_newer": False,
                    "plugin_binaries_valid": True,
                },
                "runtime": {"runtime_ready": True},
            },
            "build_operation_params": lambda preset, op, overrides=None: {**preset, "operation": op, **(overrides or {})},
            "create_worker_job": lambda _parent=None: _FakeWorkerJob(calls, worker_results),
            "get_active_credentials": lambda _preset=None: {},
        }
        engine_service = {
            "inspect_engine": lambda path: {"version": "5.7.4", "path": path},
            "scan_engines": lambda: {"engines": [{"version": "5.7.4", "path": "C:/UE_5.7"}]},
        }
        toolchain_service = {
            "discover_toolchains": lambda: [{"version": "14.38.33130", "family": "14.38"}],
        }
        ctx = _Context(
            ROOT,
            {
                "oss.publisher": oss_service,
                "engine.discovery": engine_service,
                "engine.toolchains": toolchain_service,
            },
        )
        preset = {"project_root": "F:/MockProj", "engine_dir": "C:/UE_5.7", "pack_mode": "io", "split_pak_size_mb": 256}
        pipeline = PipelineContext(
            config=PipelineConfig(preset_id="p1", pack_mode=pack_mode, auto_continue_after_preview=True),
            preset=preset,
        )
        completed_payloads: list[dict] = []
        task = _PipelineTask(ctx, pipeline, diagnostic=diagnostic, cancel_event=threading.Event())
        task.completed.connect(completed_payloads.append)
        task.run()
        return calls, pipeline, completed_payloads[-1]

    def test_orchestrator_forces_build_and_executes_parallel_publish(self):
        calls, pipeline, result = self._run_pipeline_with_mocks(PackMode.PUBLISH)
        ops = [op for op, _ in calls]
        self.assertIn("build_editor", ops)
        self.assertIn("stage", ops)
        self.assertIn("cook", ops)
        self.assertIn("pack", ops)
        self.assertIn("publish", ops)
        self.assertTrue(result["ok"])
        self.assertEqual(pipeline.step_states[StepId.PRE_PUBLISH].status, NodeStatus.SKIPPED)
        self.assertEqual(pipeline.step_states[StepId.PUBLISH].status, NodeStatus.SUCCESS)

    def test_orchestrator_local_mode_skips_publish_but_still_forces_build(self):
        calls, pipeline, result = self._run_pipeline_with_mocks(PackMode.LOCAL)
        ops = [op for op, _ in calls]
        self.assertIn("build_editor", ops)
        self.assertIn("stage", ops)
        self.assertIn("pack", ops)
        self.assertNotIn("publish", ops)
        self.assertTrue(result["ok"])
        self.assertEqual(pipeline.step_states[StepId.PRE_PUBLISH].status, NodeStatus.SKIPPED)
        self.assertEqual(pipeline.step_states[StepId.PUBLISH].status, NodeStatus.SKIPPED)

    def test_orchestrator_publish_failure_reports_failed(self):
        calls, pipeline, result = self._run_pipeline_with_mocks(
            PackMode.PUBLISH,
            publish_result={"ok": False, "error": "本地存储目录未配置"},
        )
        self.assertIn("publish", [op for op, _ in calls])
        self.assertFalse(result["ok"])
        self.assertEqual(pipeline.step_states[StepId.PRE_PUBLISH].status, NodeStatus.SKIPPED)
        self.assertEqual(pipeline.step_states[StepId.PUBLISH].status, NodeStatus.FAILED)
        self.assertIn("本地存储目录未配置", result["message"])

    def test_orchestrator_diagnostic_never_calls_publish(self):
        calls, _pipeline, result = self._run_pipeline_with_mocks(PackMode.PUBLISH, diagnostic=True)
        self.assertEqual(calls, [])
        self.assertTrue(result["ok"])


if __name__ == "__main__":
    unittest.main()
