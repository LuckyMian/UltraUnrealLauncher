"""共享三色日志面板测试。"""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from launcher.log_panel import ColorLogView, LOG_COLORS, detect_log_level
from launcher.theme import ThemeManager
from launcher.window import LauncherWindow

ROOT = Path(__file__).resolve().parents[1]
APP = QApplication.instance() or QApplication([])


class LogPanelTests(unittest.TestCase):
    def test_detect_log_level_for_ue_compiler_python_and_explicit_levels(self):
        cases = {
            "LogTemp: Error: failed to load asset": "ERROR",
            "Error: packaging failed": "ERROR",
            "error C2664: cannot convert argument": "ERROR",
            "LINK : fatal error LNK1104: cannot open file": "ERROR",
            "ERR_PAK_MANIFEST_MISSING": "ERROR",
            "Traceback (most recent call last):": "ERROR",
            "Exception: invalid project": "ERROR",
            "LogTemp: Warning: fallback used": "WARNING",
            "Warning: deprecated API": "WARNING",
            "warning C4100: unreferenced parameter": "WARNING",
            "[WARN] retrying": "WARNING",
            "0 Error(s)": "LOG",
            "0 Errors": "LOG",
            "0 Warning(s)": "LOG",
            "0 Warnings": "LOG",
            "build completed": "LOG",
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(detect_log_level(line), expected)
        self.assertEqual(detect_log_level("ordinary text", "CRITICAL"), "ERROR")
        self.assertEqual(detect_log_level("ordinary text", "WARN"), "WARNING")
        self.assertEqual(detect_log_level("ordinary text", "DEBUG"), "LOG")
        self.assertEqual(detect_log_level("ordinary text", "unknown"), "LOG")

    def test_color_log_view_formats_lines_and_counts_levels(self):
        view = ColorLogView()
        self.addCleanup(view.deleteLater)
        view.append_log("Error: red line")
        view.append_log("Warning: yellow line")
        view.append_log("normal white line", "INFO", "测试")
        view.append_log("first\nsecond", "ERROR")
        APP.processEvents()

        self.assertEqual(view.objectName(), "cmdLogView")
        self.assertTrue(view.isReadOnly())
        self.assertEqual(view.maximumBlockCount(), 10000)
        self.assertEqual(view.error_count, 3)
        self.assertEqual(view.warning_count, 1)
        self.assertIn("[测试] normal white line", view.toPlainText())
        for text, level in (("Error: red line", "ERROR"), ("Warning: yellow line", "WARNING"), ("normal white line", "LOG")):
            cursor = view.document().find(text)
            self.assertFalse(cursor.isNull())
            self.assertEqual(cursor.charFormat().foreground().color().name(), LOG_COLORS[level])

        view.copy_all()
        self.assertIn("first", APP.clipboard().text())
        view.clear_log()
        self.assertEqual(view.toPlainText(), "")
        self.assertEqual((view.error_count, view.warning_count), (0, 0))

    def test_launcher_window_exposes_shared_panel_and_context_bridge(self):
        with TemporaryDirectory() as temporary:
            theme_manager = ThemeManager(storage=Path(temporary) / "appearance.json")
            with patch("launcher.window.ThemeManager", return_value=theme_manager):
                window = LauncherWindow(ROOT)
            self.addCleanup(window.close)
            window.show()
            APP.processEvents()
            self.assertTrue(window.is_log_panel_visible())
            window.context.append_log("Error: shared failure", source="测试")
            window.context.log_warning("shared warning", "测试")
            window.context.log_info("shared log", "测试")
            APP.processEvents()
            self.assertIn("shared failure", window.log_panel.view.toPlainText())
            self.assertEqual(window.log_panel.error_count, 1)
            self.assertEqual(window.log_panel.warning_count, 1)

            window.set_log_panel_visible(False)
            APP.processEvents()
            self.assertFalse(window.is_log_panel_visible())
            window.set_log_panel_visible(True)
            APP.processEvents()
            self.assertTrue(window.is_log_panel_visible())


if __name__ == "__main__":
    unittest.main()