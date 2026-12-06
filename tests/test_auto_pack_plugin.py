"""AutoPack 插件发现、降级、流程图与 UI 契约测试。"""
from __future__ import annotations

from pathlib import Path
import unittest

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from launcher.plugin_api import PluginContext
from launcher.plugin_manager import PluginManager
from plugins.auto_pack.decision import decide_pre_publish
from plugins.auto_pack.flowchart_widget import FlowchartWidget
from plugins.auto_pack.models import NodeStatus, StepId
from plugins.auto_pack.page import AutoPackPage

ROOT = Path(__file__).resolve().parents[1]
app = QApplication.instance() or QApplication([])


class _Context(PluginContext):
    def __init__(self, root, services=None):
        super().__init__(root)
        self._test_services = services or {}

    def get_service(self, service_id):
        return self._test_services.get(service_id)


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

    def test_flowchart_has_nine_nodes_and_status_updates(self):
        widget = FlowchartWidget()
        self.addCleanup(widget.deleteLater)
        self.assertEqual(len(widget._nodes), 9)
        widget.set_node_status(StepId.PREVIEW, NodeStatus.PAUSED, "等待确认")
        self.assertEqual(widget.status(StepId.PREVIEW), NodeStatus.PAUSED)
        self.assertEqual(widget.message(StepId.PREVIEW), "等待确认")

    def test_publish_gate_cannot_upload(self):
        result = decide_pre_publish("publish")
        self.assertFalse(result.ok)
        self.assertEqual(result.action, "pause")
        self.assertIn("暂留", result.reason)


if __name__ == "__main__":
    unittest.main()
