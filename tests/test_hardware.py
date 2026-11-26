"""在本机验证真实 CIM 采集、复制及异常状态。"""

from pathlib import Path
import time
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch
from PySide6.QtCore import QProcess
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from launcher.plugin_api import PluginContext
from plugins.hardware_info import HardwarePage
from plugins.hardware_info.report import format_report

ROOT = Path(__file__).resolve().parents[1]
app = QApplication.instance() or QApplication([])


class HardwareTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.cache_path = Path(temporary.name) / "hardware.json"

    def test_real_collection_and_clipboard(self):
        page = HardwarePage(PluginContext(ROOT), self.cache_path)
        self.addCleanup(page.shutdown)
        deadline = time.monotonic() + 35
        while not page.refresh_button.isEnabled() and time.monotonic() < deadline:
            QTest.qWait(50)
        self.assertTrue(page.copy_button.isEnabled(), page.state.text())
        self.assertIn("【处理器 CPU】", page.report)
        self.assertIn("【主板】", page.report)
        self.assertNotIn("【部分信息读取失败】", page.report)
        self.assertNotIn("【处理器 CPU】\n未检测到", page.report)
        self.assertTrue(self.cache_path.is_file())
        with patch.object(HardwarePage, "refresh", autospec=True) as refresh:
            cached = HardwarePage(PluginContext(ROOT), self.cache_path)
            self.addCleanup(cached.shutdown)
            refresh.assert_not_called()
            self.assertEqual(cached.report, page.report)
            self.assertIn("采集时间", cached.state.text())
            cached.refresh_button.click()
            refresh.assert_called_once()
        clipboard = app.clipboard()
        old = clipboard.mimeData()
        from PySide6.QtCore import QMimeData
        saved = QMimeData()
        for kind in old.formats():
            saved.setData(kind, old.data(kind))
        try:
            page.copy_button.click()
            self.assertEqual(clipboard.text(), page.report)
        finally:
            clipboard.setMimeData(saved)
        page.resize(900, 680)
        page.show()
        app.processEvents()
        (ROOT / "logs").mkdir(exist_ok=True)
        self.assertTrue(page.grab().save(str(ROOT / "logs/hardware-window.png")))
        page.close()

    def test_report_handles_missing_values_multiple_devices_and_errors(self):
        report = format_report({
            "cpu": [{"Name": "CPU A"}, {"Name": "CPU B"}],
            "memory": [{"Capacity": 17179869184}],
            "network": [{"NetEnabled": False}],
            "errors": ["GPU query unavailable"],
        })
        for value in ("CPU A", "CPU B", "16.00 GiB", "已启用：否", "未提供", "GPU query unavailable"):
            self.assertIn(value, report)

    def test_failed_start_allows_retry(self):
        page = HardwarePage(PluginContext(ROOT), self.cache_path)
        self.addCleanup(page.shutdown)
        page.process.kill()
        page.process.waitForFinished(1500)
        page.process_error(QProcess.ProcessError.FailedToStart)
        self.assertTrue(page.refresh_button.isEnabled())
        self.assertFalse(page.copy_button.isEnabled())
        self.assertIn("无法启动", page.state.text())

    def test_missing_or_corrupt_cache_collects_once(self):
        for content in (None, "broken json", "[]", '{"version": 1, "report": 42}'):
            if content is not None:
                self.cache_path.write_text(content, encoding="utf-8")
            with patch.object(HardwarePage, "refresh", autospec=True) as refresh:
                page = HardwarePage(PluginContext(ROOT), self.cache_path)
                self.addCleanup(page.shutdown)
                refresh.assert_called_once()

    def test_failed_refresh_keeps_saved_report(self):
        with patch.object(HardwarePage, "refresh", autospec=True):
            page = HardwarePage(PluginContext(ROOT), self.cache_path)
        self.addCleanup(page.shutdown)
        page.report = "previous hardware report"
        page.output.setPlainText(page.report)
        page.copy_button.setEnabled(True)
        page.save_cache()
        with patch.object(page.process, "start"):
            page.refresh()
        page.fail("读取失败")
        self.assertEqual(page.output.toPlainText(), "previous hardware report")
        self.assertTrue(page.copy_button.isEnabled())
        self.assertIn("继续显示", page.state.text())
        with patch.object(HardwarePage, "refresh", autospec=True) as refresh:
            reopened = HardwarePage(PluginContext(ROOT), self.cache_path)
            self.addCleanup(reopened.shutdown)
            refresh.assert_not_called()
            self.assertEqual(reopened.report, page.report)


if __name__ == "__main__":
    unittest.main()
