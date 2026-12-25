"""AutoPack 插件发现、降级、流程图并行分支与编排器契约测试。"""
from __future__ import annotations

from collections import namedtuple
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication, QMessageBox

from launcher.plugin_api import PluginContext
from launcher.plugin_manager import PluginManager
from plugins.auto_pack.config_store import AutoPackConfigStore, export_config_file, import_config_file
from plugins.auto_pack.decision import decide_pre_publish, decide_publish
from plugins.auto_pack.default_preset import PresetDialog, create_from_default
from plugins.auto_pack.flowchart_widget import FlowchartWidget, STATUS_DOT_COLORS
from plugins.auto_pack.models import (
    DEFAULT_MIN_FREE_DISK_GB,
    DEFAULT_SLIM_MODE,
    NodeStatus,
    PackMode,
    PipelineConfig,
    PipelineContext,
    SlimMode,
    StepId,
    default_enabled_steps,
)
from plugins.auto_pack.orchestrator import _PipelineTask
from plugins.auto_pack.page import AutoPackPage
from plugins.auto_pack.pre_check import BYTES_PER_GB

ROOT = Path(__file__).resolve().parents[1]
app = QApplication.instance() or QApplication([])
_DiskUsage = namedtuple("_DiskUsage", ("total", "used", "free"))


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
    def test_default_preset_dialog_and_oss(self):
        from plugins.oss_publisher.service import OssPublisherService

        with tempfile.TemporaryDirectory() as temp, mock.patch.dict('os.environ', {'LOCAPACHPATH': temp}):
            oss = OssPublisherService(lambda: None, storage=Path(temp) / 'oss.json')
            vcs = {'list_profiles': lambda: [{'id': 'v', 'name': '外部仓库'}]}
            ctx = _Context(ROOT, {'oss.publisher': oss, 'vcs.profiles': vcs})
            storage = Path(temp) / 'auto.json'
            page = AutoPackPage(ctx, storage=storage)
            self.addCleanup(page.shutdown)
            editor = PresetDialog(page, edit=True)
            self.assertEqual(editor.publish.currentIndex(), 0)
            editor.publish.setCurrentIndex(1)
            editor.profile.setCurrentIndex(1)
            editor.auto.setChecked(False)
            editor.pull.setChecked(True)
            self.assertEqual(len(editor.steps), 11)
            for step, check in editor.steps.items():
                check.setChecked(bool(step.value % 2))
            editor.slim.setCurrentIndex(editor.slim.findData(SlimMode.KEEP_SVN_ONLY.value))
            with mock.patch.object(QMessageBox, 'warning', side_effect=AssertionError):
                editor.accept()
                dialog = PresetDialog(page, edit=False)
                dialog.url.setText('https://host/svn/GameA')
                dialog.accept()
            self.assertTrue(page._resolve_latest_preset()['enable_cloud_store'])
            page.publish_combo.setCurrentIndex(0)
            local = page._resolve_latest_preset()
            self.assertTrue(local['enable_local_store'])
            self.assertFalse(local['enable_cloud_store'])
            self.assertTrue(oss.get_preset(local['id'])['enable_cloud_store'])
            self.assertEqual(page.config_name_edit.text(), 'GameA')
            self.assertEqual(page.profile_combo.currentData(), 'v')
            self.assertFalse(page.auto_continue_check.isChecked())
            self.assertTrue(page.project_pull_only_check.isChecked())
            self.assertEqual(page.selected_slim_mode(), SlimMode.KEEP_SVN_ONLY)
            for step, check in editor.steps.items():
                self.assertEqual(page.flowchart.enabled_steps()[step], check.isChecked())
            reloaded = AutoPackConfigStore(storage)
            self.assertEqual(reloaded.default_preset, page.store.default_preset)
            self.assertEqual(reloaded.configs[0]['oss_preset_id'], oss.list_presets()[0]['id'])
            other = AutoPackConfigStore(Path(temp) / 'other.json')
            cfg, reused = create_from_default(other, oss, [], 'GameA', 'https://host/svn/Other')
            self.assertTrue(reused)
            self.assertEqual(cfg['oss_preset_id'], page.preset_combo.currentData())
            self.assertEqual(len(oss.list_presets()), 1)
            self.assertEqual(oss.list_presets()[0]['svn_url'], 'https://host/svn/GameA')

    def test_default_preset_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            store = AutoPackConfigStore(Path(temp) / 'auto.json')
            oss = mock.Mock()
            with self.assertRaisesRegex(ValueError, 'SVN'):
                create_from_default(store, oss, [], 'Game', '  ')
            store.default_preset['vcs_profile_id'] = 'missing'
            with self.assertRaisesRegex(ValueError, '版本控制'):
                create_from_default(store, oss, [], 'Game', 'https://host/svn/Game')
            oss.create_preset_from_reference.assert_not_called()
            self.assertFalse(store.configs)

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

    def test_preview_section_removed_and_top_status_card_clean(self):
        page = AutoPackPage(_Context(ROOT))
        self.addCleanup(page.shutdown)
        self.assertFalse(hasattr(page, "preview_table"))
        self.assertFalse(hasattr(page, "preview_summary"))
        self.assertFalse(hasattr(page, "details"))

        self.assertIn("font-size: 18px", page.status_title_label.styleSheet())
        page._step_updated(int(StepId.PREVIEW), NodeStatus.PAUSED.value, {"message": "需人工确认"})
        self.assertIn("步骤 7. 打包预览与策略", page.status_title_label.text())
        self.assertEqual(page.status_badge_label.text(), "已暂停")
        self.assertNotIn("paused", page.status_badge_label.text().lower())
        self.assertIn("需人工确认", page.status_label.toolTip())

        # 详细过程日志不刷屏状态栏（统一由右侧日志 CMD 窗口展示）
        page._log("很长的过程日志 [Cook] Package 123/999 ...", "info")
        self.assertNotIn("[Cook]", page.status_label.toolTip())
        self.assertIn("需人工确认", page.status_label.toolTip())

    def test_flowchart_ordered_list_twelve_steps_with_colored_status_dots(self):
        widget = FlowchartWidget()
        self.addCleanup(widget.deleteLater)
        self.assertEqual(len(widget._nodes), 12)
        self.assertIn("0.", widget._nodes[StepId.PRE_CHECK].text())
        self.assertIn("前置检查", widget._nodes[StepId.PRE_CHECK].text())
        self.assertIn("9.", widget._nodes[StepId.PRE_PUBLISH].text())
        self.assertNotIn("9a.", widget._nodes[StepId.PRE_PUBLISH].text())
        self.assertIn("10.", widget._nodes[StepId.PUBLISH].text())
        self.assertNotIn("9b.", widget._nodes[StepId.PUBLISH].text())
        self.assertIn("11.", widget._nodes[StepId.SLIM].text())
        self.assertIn("项目瘦身", widget._nodes[StepId.SLIM].text())

        # 默认 0..10 勾选，步骤 11 默认不勾选
        self.assertTrue(widget.is_step_enabled(StepId.PRE_CHECK))
        self.assertTrue(widget.is_step_enabled(StepId.PUBLISH))
        self.assertFalse(widget.is_step_enabled(StepId.SLIM))

        # 状态圆点可展示绿/红状态与自定义染色
        widget.set_node_status(StepId.PRE_CHECK, NodeStatus.SUCCESS, "空间充足")
        widget.set_node_status(StepId.PRE_PUBLISH, NodeStatus.SKIPPED, "暂未开发")
        widget.set_node_status(StepId.PUBLISH, NodeStatus.FAILED, "发布失败")
        self.assertEqual(widget.status(StepId.PRE_CHECK), NodeStatus.SUCCESS)
        self.assertEqual(widget.dot_color(StepId.PRE_CHECK), STATUS_DOT_COLORS[NodeStatus.SUCCESS])
        self.assertEqual(widget.status(StepId.PRE_PUBLISH), NodeStatus.SKIPPED)
        self.assertEqual(widget.status(StepId.PUBLISH), NodeStatus.FAILED)
        self.assertEqual(widget.dot_color(StepId.PUBLISH), STATUS_DOT_COLORS[NodeStatus.FAILED])

        widget.set_dot_color(StepId.SLIM, "#22cc66")
        self.assertEqual(widget.dot_color(StepId.SLIM), "#22cc66")

    def test_parallel_publish_decisions(self):
        pre = decide_pre_publish("publish")
        pub = decide_publish("publish")
        self.assertTrue(pre.ok)
        self.assertEqual(pre.status, NodeStatus.SKIPPED)
        self.assertTrue(pub.ok)
        self.assertEqual(pub.action, "publish")

    def _run_pipeline_with_mocks(
        self,
        pack_mode: PackMode,
        *,
        diagnostic: bool = False,
        publish_result: dict | None = None,
        slim_result: dict | None = None,
        free_disk_gb: int = 500,
        min_free_disk_gb: int = DEFAULT_MIN_FREE_DISK_GB,
        enabled_steps: dict[StepId, bool] | None = None,
        slim_mode: SlimMode = DEFAULT_SLIM_MODE,
        preset_overrides: dict | None = None,
    ):
        calls: list[tuple[str, dict]] = []
        worker_results = {
            "build_editor": {"ok": True},
            "stage": {"ok": True},
            "cook": {"ok": True},
            "pack_dry_run": {"ok": True, "added_count": 1, "modified_count": 0, "deleted_count": 0, "version": "1.01"},
            "pack": {"ok": True, "version": "1.01"},
            "publish": publish_result or {"ok": True, "version": "1.01", "targets": ["local"]},
            "slim_execute": slim_result or {"ok": True, "freed_bytes": 2 * 1024 ** 3},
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
        preset = {
            "project_root": "F:/MockProj",
            "engine_dir": "C:/UE_5.7",
            "pack_mode": "io",
            "split_pak_size_mb": 256,
            **(preset_overrides or {}),
        }
        pipeline = PipelineContext(
            config=PipelineConfig(
                preset_id="p1",
                pack_mode=pack_mode,
                auto_continue_after_preview=True,
                min_free_disk_gb=min_free_disk_gb,
                enabled_steps=enabled_steps if enabled_steps is not None else default_enabled_steps(),
                slim_mode=slim_mode,
            ),
            preset=preset,
        )
        completed_payloads: list[dict] = []
        task = _PipelineTask(ctx, pipeline, diagnostic=diagnostic, cancel_event=threading.Event())
        task.completed.connect(completed_payloads.append)
        usage = _DiskUsage(max(free_disk_gb + 100, 1000) * BYTES_PER_GB, 100 * BYTES_PER_GB, free_disk_gb * BYTES_PER_GB)
        with mock.patch("plugins.auto_pack.pre_check.shutil.disk_usage", return_value=usage):
            task.run()
        return calls, pipeline, completed_payloads[-1]

    def test_orchestrator_pre_check_blocks_when_disk_space_insufficient(self):
        calls, pipeline, result = self._run_pipeline_with_mocks(PackMode.LOCAL, free_disk_gb=120, min_free_disk_gb=200)
        self.assertEqual(calls, [])
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], NodeStatus.FAILED.value)
        self.assertEqual(result["interrupted_step"], int(StepId.PRE_CHECK))
        self.assertEqual(result["interrupted_step_label"], "0. 前置检查")
        self.assertEqual(pipeline.step_states[StepId.PRE_CHECK].status, NodeStatus.FAILED)
        self.assertEqual(pipeline.step_states[StepId.EXTERNAL_SYNC].status, NodeStatus.PENDING)
        self.assertIn("200 GB", result["message"])

    def test_orchestrator_pre_check_respects_custom_disk_threshold(self):
        calls, pipeline, result = self._run_pipeline_with_mocks(PackMode.LOCAL, free_disk_gb=120, min_free_disk_gb=100)
        self.assertTrue(result["ok"])
        self.assertEqual(pipeline.step_states[StepId.PRE_CHECK].status, NodeStatus.SUCCESS)
        self.assertIn("pack", [op for op, _ in calls])

    def test_orchestrator_diagnostic_also_fails_on_insufficient_disk_space(self):
        calls, pipeline, result = self._run_pipeline_with_mocks(PackMode.PUBLISH, diagnostic=True, free_disk_gb=50, min_free_disk_gb=200)
        self.assertEqual(calls, [])
        self.assertFalse(result["ok"])
        self.assertEqual(pipeline.step_states[StepId.PRE_CHECK].status, NodeStatus.FAILED)

    def test_page_disk_threshold_setting_persists_and_all_interrupts_show_popup(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp) / "auto_pack.json"
            page = AutoPackPage(_Context(ROOT), storage=storage)
            self.addCleanup(page.shutdown)
            self.assertEqual(page.min_disk_spin.value(), 200)
            self.assertEqual(page.selected_slim_mode(), SlimMode.KEEP_SVN_ONLY)
            self.assertFalse(page.flowchart.is_step_enabled(StepId.SLIM))
            self.assertTrue(all(v for k, v in page.flowchart.enabled_steps().items() if k != StepId.SLIM))

            # 显式保存：未点保存前仅本次生效，点击保存后写入本地配置
            page.config_name_edit.setText("日常发包配置")
            page.min_disk_spin.setValue(350)
            page.flowchart.set_step_enabled(StepId.COOK, False)
            page.flowchart.set_step_enabled(StepId.SLIM, True)
            page.set_slim_mode(SlimMode.REMOVE_ALL)
            self.assertEqual(page._config().min_free_disk_gb, 350)
            self.assertFalse(page._config().is_step_enabled(StepId.COOK))
            self.assertTrue(page._config().is_step_enabled(StepId.SLIM))
            self.assertEqual(page._config().slim_mode, SlimMode.REMOVE_ALL)
            page.save_config()

            reloaded = AutoPackPage(_Context(ROOT), storage=storage)
            self.addCleanup(reloaded.shutdown)
            self.assertEqual(reloaded.min_disk_spin.value(), 350)
            self.assertEqual(reloaded.config_name_edit.text(), "日常发包配置")
            self.assertFalse(reloaded.flowchart.is_step_enabled(StepId.COOK))
            self.assertTrue(reloaded.flowchart.is_step_enabled(StepId.PACK))
            self.assertTrue(reloaded.flowchart.is_step_enabled(StepId.SLIM))
            self.assertEqual(reloaded.selected_slim_mode(), SlimMode.REMOVE_ALL)

            with (
                mock.patch("plugins.auto_pack.page.QMessageBox.critical") as mock_critical,
                mock.patch("plugins.auto_pack.page.QMessageBox.warning") as mock_warning,
            ):
                # 1. 前置检查硬盘空间不足（FAILED） -> 弹出错误提示框
                page._completed({
                    "ok": False,
                    "status": NodeStatus.FAILED.value,
                    "message": "硬盘剩余空间不足：磁盘 F:\\ 剩余 120.00 GB，低于最低要求 200 GB",
                    "interrupted_step": int(StepId.PRE_CHECK),
                    "interrupted_step_label": "0. 前置检查",
                })
                mock_critical.assert_called_once()
                self.assertIn("0. 前置检查", mock_critical.call_args.args[2])
                self.assertIn("200 GB", mock_critical.call_args.args[2])

                # 2. 其他步骤失败（如打包/编译失败，FAILED） -> 弹出错误提示框
                page._completed({
                    "ok": False,
                    "status": NodeStatus.FAILED.value,
                    "message": "Editor 编译失败：UBT 退出码 6",
                    "interrupted_step": int(StepId.EDITOR_BUILD),
                    "interrupted_step_label": "4. 工程编译",
                })
                self.assertEqual(mock_critical.call_count, 2)
                self.assertIn("4. 工程编译", mock_critical.call_args.args[2])

                # 3. 暂停类中断（SVN 冲突/无变更/用户取消，PAUSED） -> 弹出警告提示框
                page._completed({
                    "ok": False,
                    "status": NodeStatus.PAUSED.value,
                    "message": "SVN 存在 2 个冲突文件，请处理后继续",
                    "interrupted_step": int(StepId.PROJECT_SYNC),
                    "interrupted_step_label": "3. 项目同步 / 初始化",
                })
                mock_warning.assert_called_once()
                self.assertIn("3. 项目同步 / 初始化", mock_warning.call_args.args[2])

                # 4. 正常完成不弹窗
                page._completed({
                    "ok": True,
                    "status": NodeStatus.SUCCESS.value,
                    "message": "本地打包完成（版本 1.01）",
                })
                self.assertEqual(mock_critical.call_count, 2)
                self.assertEqual(mock_warning.call_count, 1)

                # 5. 页面关闭中不再弹窗阻塞退出
                page._shutting_down = True
                page._completed({
                    "ok": False,
                    "status": NodeStatus.PAUSED.value,
                    "message": "任务已取消",
                })
                self.assertEqual(mock_warning.call_count, 1)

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

    def test_preset_summary_prefers_lightweight_service_and_falls_back(self):
        with tempfile.TemporaryDirectory() as temp:
            preset = {"id": "p1", "preset_name": "Demo", "project_root": "E:/Demo"}
            summary_calls = 0

            def fake_summary(_preset):
                nonlocal summary_calls
                summary_calls += 1
                return {"svn_url": "svn://demo", "engine_association": "5.7", "manifest": {"version": "2.10"}}

            ctx = _Context(
                ROOT,
                {
                    "oss.publisher": {
                        "list_presets": lambda: [preset],
                        "get_last_preset_id": lambda: "p1",
                        "inspect_preset_summary": fake_summary,
                        "inspect_project_state": lambda _p: self.fail("摘要展示不应回退到重型 inspect_project_state"),
                    }
                },
            )
            page = AutoPackPage(ctx, storage=Path(temp) / "autopack.json")
            try:
                self.assertGreaterEqual(summary_calls, 1)
                self.assertIn("2.10", page.preset_summary.text())
                self.assertIn("5.7", page.preset_summary.text())
            finally:
                page.shutdown()

            ctx_legacy = _Context(
                ROOT,
                {
                    "oss.publisher": {
                        "list_presets": lambda: [preset],
                        "get_last_preset_id": lambda: "p1",
                        "inspect_project_state": lambda _p: {"engine_association": "5.6", "manifest": {"version": "1.02"}},
                    }
                },
            )
            page2 = AutoPackPage(ctx_legacy, storage=Path(temp) / "autopack2.json")
            try:
                self.assertIn("1.02", page2.preset_summary.text())
                self.assertIn("5.6", page2.preset_summary.text())
            finally:
                page2.shutdown()

    def test_flowchart_checkboxes_default_checked_and_preserved_across_reset(self):
        widget = FlowchartWidget()
        self.addCleanup(widget.deleteLater)
        self.assertFalse(widget.is_step_enabled(StepId.SLIM))
        self.assertTrue(all(v for k, v in widget.enabled_steps().items() if k != StepId.SLIM))
        widget.set_step_enabled(StepId.EDITOR_BUILD, False)
        widget.set_step_enabled(StepId.PUBLISH, False)
        self.assertFalse(widget.is_step_enabled(StepId.EDITOR_BUILD))
        self.assertFalse(widget.is_step_enabled(StepId.PUBLISH))
        widget.set_node_status(StepId.EDITOR_BUILD, NodeStatus.SKIPPED, "用户跳过")
        widget.reset()
        self.assertEqual(widget.status(StepId.EDITOR_BUILD), NodeStatus.PENDING)
        self.assertFalse(widget.is_step_enabled(StepId.EDITOR_BUILD))
        widget.set_all_steps_enabled(True)
        self.assertTrue(all(widget.enabled_steps().values()))

    def test_orchestrator_step_11_slim_modes_and_failure(self):
        # 1. 仅移除 Saved 及构建缓存
        steps = default_enabled_steps()
        steps[StepId.SLIM] = True
        calls, pipeline, result = self._run_pipeline_with_mocks(
            PackMode.PUBLISH,
            enabled_steps=steps,
            slim_mode=SlimMode.SAVED_ONLY,
        )
        slim_calls = [params for op, params in calls if op == "slim_execute"]
        self.assertEqual(len(slim_calls), 1)
        self.assertEqual(slim_calls[0]["categories"], ["saved"])
        self.assertTrue(slim_calls[0]["preserve_pak_manifest"])
        self.assertTrue(result["ok"])
        self.assertEqual(pipeline.step_states[StepId.SLIM].status, NodeStatus.SUCCESS)
        self.assertIn("2.00 GB", pipeline.step_states[StepId.SLIM].message)

        # 2. 仅保留 .svn 文件夹
        calls2, pipeline2, result2 = self._run_pipeline_with_mocks(
            PackMode.PUBLISH,
            enabled_steps=steps,
            slim_mode=SlimMode.KEEP_SVN_ONLY,
        )
        slim_calls2 = [params for op, params in calls2 if op == "slim_execute"]
        self.assertEqual(slim_calls2[0]["categories"], ["saved", "release", "project_content"])
        self.assertFalse(slim_calls2[0]["preserve_pak_manifest"])
        self.assertIs(slim_calls2[0]["auto_pack_skip_svn_status"], True)
        self.assertTrue(result2["ok"])
        self.assertEqual(pipeline2.step_states[StepId.SLIM].status, NodeStatus.SUCCESS)

        # 3. 全部移除（仅保留配置，需提供 svn_url）
        calls3, pipeline3, result3 = self._run_pipeline_with_mocks(
            PackMode.PUBLISH,
            enabled_steps=steps,
            slim_mode=SlimMode.REMOVE_ALL,
            preset_overrides={"svn_url": "https://svn.example/demo"},
        )
        slim_calls3 = [params for op, params in calls3 if op == "slim_execute"]
        self.assertEqual(slim_calls3[0]["categories"], ["saved", "release", "project_content", "svn_meta"])
        self.assertFalse(slim_calls3[0]["preserve_pak_manifest"])
        self.assertTrue(result3["ok"])

        # 4. 瘦身失败时中断并标红步骤 11
        calls4, pipeline4, result4 = self._run_pipeline_with_mocks(
            PackMode.PUBLISH,
            enabled_steps=steps,
            slim_mode=SlimMode.KEEP_SVN_ONLY,
            slim_result={"ok": False, "error": "瘦身还原元数据落盘校验失败"},
        )
        self.assertFalse(result4["ok"])
        self.assertEqual(result4["interrupted_step"], int(StepId.SLIM))
        self.assertEqual(result4["interrupted_step_label"], "11. 项目瘦身")
        self.assertEqual(pipeline4.step_states[StepId.SLIM].status, NodeStatus.FAILED)

        # 5. 预检诊断模式跳过真实 slim_execute
        calls5, pipeline5, result5 = self._run_pipeline_with_mocks(
            PackMode.PUBLISH,
            diagnostic=True,
            enabled_steps=steps,
            slim_mode=SlimMode.KEEP_SVN_ONLY,
        )
        self.assertEqual(calls5, [])
        self.assertTrue(result5["ok"])
        self.assertEqual(pipeline5.step_states[StepId.SLIM].status, NodeStatus.SKIPPED)

    def test_orchestrator_skips_unchecked_steps_and_handles_9b_oss_targets(self):
        steps = default_enabled_steps()
        for step in (StepId.PRE_CHECK, StepId.EDITOR_BUILD, StepId.RUNTIME_BUILD, StepId.COOK, StepId.PREVIEW):
            steps[step] = False
        calls, pipeline, result = self._run_pipeline_with_mocks(
            PackMode.PUBLISH,
            free_disk_gb=10,
            enabled_steps=steps,
            preset_overrides={"enable_local_store": False, "enable_cloud_store": False, "pack_strategy": "patch"},
        )
        ops = [op for op, _ in calls]
        self.assertEqual(ops, ["pack"])
        self.assertTrue(result["ok"])
        self.assertEqual(pipeline.step_states[StepId.PRE_CHECK].status, NodeStatus.SKIPPED)
        self.assertEqual(pipeline.step_states[StepId.EDITOR_BUILD].status, NodeStatus.SKIPPED)
        self.assertEqual(pipeline.step_states[StepId.RUNTIME_BUILD].status, NodeStatus.SKIPPED)
        self.assertEqual(pipeline.step_states[StepId.COOK].status, NodeStatus.SKIPPED)
        self.assertEqual(pipeline.step_states[StepId.PREVIEW].status, NodeStatus.SKIPPED)
        self.assertEqual(pipeline.step_states[StepId.PACK].status, NodeStatus.SUCCESS)
        self.assertEqual(pipeline.step_states[StepId.PUBLISH].status, NodeStatus.SKIPPED)
        self.assertIn("未勾选本地存储或云端存储", pipeline.step_states[StepId.PUBLISH].message)

        only_publish = {step: False for step in StepId}
        only_publish[StepId.PUBLISH] = True
        calls2, pipeline2, result2 = self._run_pipeline_with_mocks(
            PackMode.PUBLISH,
            enabled_steps=only_publish,
            preset_overrides={"enable_local_store": False, "enable_cloud_store": True},
            publish_result={"ok": True, "version": "1.00", "targets": ["cloud"]},
        )
        self.assertEqual([op for op, _ in calls2], ["publish"])
        self.assertNotIn("version", calls2[0][1])
        self.assertTrue(result2["ok"])
        self.assertEqual(pipeline2.step_states[StepId.PACK].status, NodeStatus.SKIPPED)
        self.assertEqual(pipeline2.step_states[StepId.PUBLISH].status, NodeStatus.SUCCESS)
        self.assertIn("云端存储", result2["message"])

    def test_config_store_crud_export_import_legacy_migration_and_corruption_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy_path = Path(tmp) / "legacy.json"
            legacy_path.write_text(
                json.dumps(
                    {
                        "last_preset_id": "oss-1",
                        "last_vcs_profile_id": "vcs-1",
                        "pack_mode": "local",
                        "auto_continue_after_preview": False,
                        "min_free_disk_gb": 150,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            migrated_store = AutoPackConfigStore(legacy_path)
            self.assertFalse(migrated_store.storage_error)
            self.assertTrue(migrated_store.migrated_from_legacy)
            self.assertEqual(len(migrated_store.configs), 1)
            self.assertEqual(migrated_store.configs[0]["oss_preset_id"], "oss-1")
            self.assertEqual(migrated_store.configs[0]["min_free_disk_gb"], 150)
            self.assertFalse(migrated_store.configs[0]["auto_continue_after_preview"])
            self.assertEqual(migrated_store.configs[0]["slim_mode"], SlimMode.KEEP_SVN_ONLY.value)
            self.assertFalse(migrated_store.configs[0]["enabled_steps"]["SLIM"])
            self.assertTrue(all(v for k, v in migrated_store.configs[0]["enabled_steps"].items() if k != "SLIM"))

            export_path = Path(tmp) / "demo.auto_pack.json"
            cfg = dict(migrated_store.configs[0])
            cfg["config_name"] = "测试导出方案"
            cfg["oss_preset_name"] = "DemoProject"
            cfg["enabled_steps"]["COOK"] = False
            cfg["enabled_steps"]["SLIM"] = True
            cfg["slim_mode"] = SlimMode.SAVED_ONLY.value
            export_config_file(export_path, cfg)
            imported = import_config_file(export_path)
            self.assertNotIn("id", imported)
            self.assertEqual(imported["config_name"], "测试导出方案")
            self.assertEqual(imported["oss_preset_name"], "DemoProject")
            self.assertFalse(imported["enabled_steps"]["COOK"])
            self.assertTrue(imported["enabled_steps"]["PACK"])
            self.assertTrue(imported["enabled_steps"]["SLIM"])
            self.assertEqual(imported["slim_mode"], SlimMode.SAVED_ONLY.value)

            broken_path = Path(tmp) / "broken.json"
            broken_path.write_text("{not-valid-json", encoding="utf-8")
            broken_store = AutoPackConfigStore(broken_path)
            self.assertTrue(broken_store.storage_error)
            with self.assertRaises(ValueError):
                broken_store.save()
            self.assertEqual(broken_path.read_text(encoding="utf-8"), "{not-valid-json")

    def test_page_config_management_and_prestart_dependency_popup(self):
        oss_service = {
            "list_presets": lambda: [
                {
                    "id": "oss-local-id",
                    "preset_name": "GameAlpha",
                    "project_root": "F:/GameAlpha",
                    "enable_local_store": True,
                    "enable_cloud_store": False,
                    "local_store_dir": "D:/LocalStore",
                }
            ],
            "get_last_preset_id": lambda: "oss-local-id",
            "inspect_preset_summary": lambda _p: {"project_root": "F:/GameAlpha", "manifest": {"version": "1.02"}},
            "inspect_project_state": lambda _p: {
                "project_root": "F:/GameAlpha",
                "root_exists": True,
                "dir_empty": False,
                "has_uproject": True,
                "editor": {"editor_targets": ["GameAlphaEditor"], "receipt_exists": True, "modules_valid": True},
                "runtime": {"runtime_ready": True},
                "cooked": {"target_exists": True},
                "manifest_exists": True,
                "manifest_valid": True,
            },
        }
        vcs_service = {
            "list_profiles": lambda: [{"id": "vcs-local-id", "name": "ArtRepos", "repos": []}],
            "get_last_profile_id": lambda: "",
        }
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp) / "auto_pack.json"
            ctx = _Context(ROOT, {"oss.publisher": oss_service, "vcs.profiles": vcs_service})
            page = AutoPackPage(ctx, storage=storage)
            self.addCleanup(page.shutdown)

            page.new_config()
            page.config_name_edit.setText("仅发布方案")
            page.flowchart.set_step_enabled(StepId.COOK, False)
            page.save_config()
            self.assertEqual(len(page.store.configs), 1)
            self.assertEqual(page.config_combo.currentText(), "仅发布方案")

            import_file = Path(tmp) / "other_machine.auto_pack.json"
            export_config_file(
                import_file,
                {
                    "config_name": "跨机方案",
                    "oss_preset_id": "remote-oss-uuid",
                    "oss_preset_name": "GameAlpha",
                    "vcs_profile_id": "remote-vcs-uuid",
                    "vcs_profile_name": "ArtRepos",
                    "min_free_disk_gb": 120,
                    "auto_continue_after_preview": False,
                    "enabled_steps": {"PRE_CHECK": False, "PREVIEW": False, "SLIM": True},
                    "slim_mode": SlimMode.SAVED_ONLY.value,
                },
            )
            with mock.patch("plugins.auto_pack.page.QFileDialog.getOpenFileName", return_value=(str(import_file), "JSON (*.json)")):
                page.import_config()
            self.assertEqual(page.config_name_edit.text(), "跨机方案")
            self.assertEqual(page.preset_combo.currentData(), "oss-local-id")
            self.assertEqual(page.profile_combo.currentData(), "vcs-local-id")
            self.assertEqual(page.min_disk_spin.value(), 120)
            self.assertFalse(page.flowchart.is_step_enabled(StepId.PRE_CHECK))
            self.assertFalse(page.flowchart.is_step_enabled(StepId.PREVIEW))
            self.assertTrue(page.flowchart.is_step_enabled(StepId.PACK))
            self.assertTrue(page.flowchart.is_step_enabled(StepId.SLIM))
            self.assertEqual(page.selected_slim_mode(), SlimMode.SAVED_ONLY)

            with (
                mock.patch("plugins.auto_pack.page.QMessageBox.question", return_value=QMessageBox.StandardButton.No) as mock_q,
                mock.patch.object(page.orchestrator, "start") as mock_start,
            ):
                page.start_pipeline()
                mock_q.assert_called_once()
                mock_start.assert_not_called()

            with (
                mock.patch("plugins.auto_pack.page.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes) as mock_q,
                mock.patch.object(page.orchestrator, "start") as mock_start,
            ):
                page.start_pipeline()
                mock_q.assert_called_once()
                mock_start.assert_called_once()

            page.flowchart.set_all_steps_enabled(False)
            with (
                mock.patch("plugins.auto_pack.page.QMessageBox.warning") as mock_warn,
                mock.patch.object(page.orchestrator, "start") as mock_start,
            ):
                page.start_pipeline()
                mock_warn.assert_called_once()
                mock_start.assert_not_called()

            page.config_combo.setCurrentIndex(1)
            page.delete_config()
            self.assertEqual(len(page.store.configs), 0)

    def test_page_reloads_latest_oss_preset_on_show_and_before_start(self):
        preset_state = {
            "id": "oss-by-id",
            "preset_name": "WH_BYBinJiangYuan",
            "project_root": "E:/WH_BYBinJiangYuan",
            "svn_url": "",
            "enable_local_store": True,
            "enable_cloud_store": False,
            "local_store_dir": "D:/LocalStore",
        }
        oss_service = {
            "list_presets": lambda: [dict(preset_state)],
            "get_preset": lambda pid: dict(preset_state) if pid == preset_state["id"] else None,
            "get_last_preset_id": lambda: preset_state["id"],
            "inspect_preset_summary": lambda p: {
                "project_root": p.get("project_root", ""),
                "svn_url": p.get("svn_url", ""),
                "manifest": {"version": "1.00"},
            },
            "inspect_project_state": lambda p: {
                "project_root": p.get("project_root", ""),
                "root_exists": False,
                "dir_empty": True,
                "has_svn": False,
                "has_uproject": False,
                "svn_url": p.get("svn_url", ""),
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp) / "auto_pack.json"
            ctx = _Context(ROOT, {"oss.publisher": oss_service})
            page = AutoPackPage(ctx, storage=storage)
            self.addCleanup(page.shutdown)
            page.flowchart.set_step_enabled(StepId.SLIM, True)
            page.set_slim_mode(SlimMode.REMOVE_ALL)
            self.assertIn("SVN：未填写", page.preset_summary.text())

            # 未填 SVN 地址时应被步骤 11（全部移除）安全校验阻断
            with (
                mock.patch("plugins.auto_pack.page.QMessageBox.warning") as mock_warn,
                mock.patch.object(page.orchestrator, "start") as mock_start,
            ):
                page.start_pipeline()
                mock_warn.assert_called_once()
                mock_start.assert_not_called()

            # 模拟用户在「OSS 发布管理」补填并保存了 SVN 仓库地址（未手动点击自动打包页「刷新」）
            preset_state["svn_url"] = "http://172.16.1.13:3690/WH_BYBinJiangYuan"

            # 1) 直接点击开始打包应自动读取最新 OSS 预设并通过校验
            with (
                mock.patch("plugins.auto_pack.page.QMessageBox.warning") as mock_warn,
                mock.patch.object(page.orchestrator, "start") as mock_start,
            ):
                page.start_pipeline()
                mock_warn.assert_not_called()
                mock_start.assert_called_once()
                passed_preset = mock_start.call_args.args[0]
                self.assertEqual(passed_preset["svn_url"], "http://172.16.1.13:3690/WH_BYBinJiangYuan")
                self.assertIn("http://172.16.1.13:3690/WH_BYBinJiangYuan", page.preset_summary.text())

            # 2) 继续执行也应透传最新 OSS 预设而不是沿用旧 _last_preset
            preset_state["svn_url"] = "http://172.16.1.13:3690/WH_BYBinJiangYuan_v2"
            page.orchestrator._last_preset = {"id": "oss-by-id", "svn_url": ""}
            with (
                mock.patch("plugins.auto_pack.page.QMessageBox.warning") as mock_warn,
                mock.patch.object(page.orchestrator, "continue_current", return_value=True) as mock_cont,
            ):
                page.continue_pipeline()
                mock_warn.assert_not_called()
                mock_cont.assert_called_once()
                self.assertEqual(mock_cont.call_args.kwargs["preset"]["svn_url"], "http://172.16.1.13:3690/WH_BYBinJiangYuan_v2")

            # 3) 切换回自动打包页面（showEvent）自动刷新关键摘要
            preset_state["svn_url"] = "http://172.16.1.13:3690/WH_BYBinJiangYuan_v3"
            page.show()
            app.processEvents()
            page.hide()
            self.assertIn("http://172.16.1.13:3690/WH_BYBinJiangYuan_v3", page.preset_summary.text())

    def test_orchestrator_passes_path_to_editor_manifest_service(self):
        from plugins.engine_manager.binary_status import editor_manifest

        received_args: list[object] = []

        def _wrapped_editor_manifest(engine_root):
            received_args.append(engine_root)
            return editor_manifest(engine_root)

        with tempfile.TemporaryDirectory() as tmp:
            engine_root = Path(tmp) / "UE_5.7"
            binaries = engine_root / "Engine/Binaries/Win64"
            binaries.mkdir(parents=True)
            (binaries / "UnrealEditor.exe").touch()
            (binaries / "UnrealEditor.modules").write_text(
                json.dumps({"BuildId": "engine-build-new"}),
                encoding="utf-8",
            )

            calls: list[tuple[str, dict]] = []
            oss_service = {
                "inspect_project_state": lambda _preset: {
                    "project_root": tmp,
                    "root_exists": True,
                    "has_svn": False,
                    "has_uproject": True,
                    "engine": {"version": "5.7.4", "path": str(engine_root)},
                    "engine_association": "5.7",
                    "manifest_exists": True,
                    "manifest_valid": True,
                    "manifest": {"mode": "io", "split_size_mb": 256, "io_response_version": 2, "version": "1.00"},
                    "cooked": {"target_exists": True, "has_metadata": True, "shader_mismatch": False},
                    "editor": {
                        "editor_targets": ["MockProjEditor"],
                        "receipt_exists": True,
                        "modules_valid": True,
                        "modules_build_id": "engine-build-old",
                        "source_newer": False,
                        "plugin_binaries_valid": True,
                    },
                    "runtime": {"runtime_ready": True},
                },
                "build_operation_params": lambda preset, op, overrides=None: {**preset, "operation": op, **(overrides or {})},
                "create_worker_job": lambda _parent=None: _FakeWorkerJob(calls, {"build_editor": {"ok": True}}),
                "get_active_credentials": lambda _preset=None: {},
            }
            ctx = _Context(
                ROOT,
                {
                    "oss.publisher": oss_service,
                    "engine.discovery": {
                        "inspect_engine": lambda path: {"version": "5.7.4", "path": path},
                        "scan_engines": lambda: {"engines": [{"version": "5.7.4", "path": str(engine_root)}]},
                    },
                    "engine.toolchains": {
                        "discover_toolchains": lambda: [{"version": "14.44.35230", "family": "14.44"}],
                    },
                    "engine.binary_status": {
                        "editor_manifest": _wrapped_editor_manifest,
                    },
                },
            )
            enabled = {step: False for step in StepId}
            enabled[StepId.EDITOR_BUILD] = True
            pipeline = PipelineContext(
                config=PipelineConfig(
                    preset_id="p1",
                    pack_mode=PackMode.LOCAL,
                    enabled_steps=enabled,
                ),
                preset={
                    "project_root": tmp,
                    "engine_dir": str(engine_root),
                    "pack_mode": "io",
                    "split_pak_size_mb": 256,
                },
            )
            logs: list[tuple[str, str]] = []
            task = _PipelineTask(ctx, pipeline, diagnostic=False, cancel_event=threading.Event())
            task.log_message.connect(lambda msg, lvl: logs.append((msg, lvl)))
            task.run()

            self.assertEqual(len(received_args), 1)
            self.assertIsInstance(received_args[0], Path)
            self.assertEqual(received_args[0], engine_root)
            self.assertFalse(any("调用服务 editor_manifest 失败" in msg for msg, _ in logs))
            self.assertTrue(any("BuildId 与当前引擎不一致" in msg for msg, _ in logs))

    def test_project_pull_only_option_persists_and_pulls_despite_local_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp) / "auto_pack.json"
            page = AutoPackPage(_Context(ROOT), storage=storage)
            self.addCleanup(page.shutdown)

            self.assertTrue(page.project_pull_only_check.isChecked())
            page.config_name_edit.setText("仅拉取配置")
            page.project_pull_only_check.setChecked(False)
            page.save_config()

            reloaded_false = AutoPackPage(_Context(ROOT), storage=storage)
            self.addCleanup(reloaded_false.shutdown)
            self.assertFalse(reloaded_false.project_pull_only_check.isChecked())
            self.assertFalse(reloaded_false._config().project_pull_only)

            reloaded_false.project_pull_only_check.setChecked(True)
            reloaded_false.save_config()

            reloaded = AutoPackPage(_Context(ROOT), storage=storage)
            self.addCleanup(reloaded.shutdown)
            self.assertTrue(reloaded.project_pull_only_check.isChecked())
            self.assertTrue(reloaded._config().project_pull_only)

            export_path = Path(tmp) / "exported.auto_pack.json"
            export_config_file(export_path, reloaded._current_config_dict())
            imported = import_config_file(export_path)
            self.assertTrue(imported["project_pull_only"])

            update_calls: list[str] = []
            oss_service = {
                "inspect_project_state": lambda preset: {
                    "root_exists": True,
                    "has_svn": True,
                    "has_uproject": True,
                    "project_root": tmp,
                    "local_changes": [{"path": "Config/DefaultGame.ini", "status": "M"}],
                    "remote_updates": [{"path": "Content/NewMap.umap"}],
                },
                "list_presets": lambda: [],
            }
            checker_service = {
                "inspect_svn_repo": lambda root, include_remote=True: {
                    "ok": True,
                    "local_changes": [{"path": "Config/DefaultGame.ini", "status": "M"}],
                    "remote_updates": [{"path": "Content/NewMap.umap"}],
                    "conflicts": [],
                },
                "update_svn_repo": lambda root: (update_calls.append(root) or {"ok": True, "updated": True}),
            }
            ctx = _Context(ROOT, {"oss.publisher": oss_service, "vcs.checker": checker_service})
            enabled = {step: False for step in StepId}
            enabled[StepId.PROJECT_SYNC] = True
            pipeline = PipelineContext(
                config=PipelineConfig(
                    preset_id="p1",
                    pack_mode=PackMode.LOCAL,
                    project_pull_only=True,
                    enabled_steps=enabled,
                ),
                preset={"project_root": tmp},
            )
            results: list[dict] = []
            task = _PipelineTask(ctx, pipeline, diagnostic=False, cancel_event=threading.Event())
            task.completed.connect(results.append)
            task.run()

            self.assertEqual(len(results), 1)
            self.assertTrue(results[0]["ok"])
            self.assertEqual(update_calls, [tmp])
            self.assertEqual(pipeline.step_states[StepId.PROJECT_SYNC].status, NodeStatus.SUCCESS)


if __name__ == "__main__":
    unittest.main()
