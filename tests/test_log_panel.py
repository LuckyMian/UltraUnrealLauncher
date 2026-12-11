"""共享三色日志面板测试。"""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtCore import QItemSelectionModel
from PySide6.QtWidgets import QApplication

from launcher.log_panel import (
    ColorLogView,
    LOG_COLORS,
    LogDrawerPanel,
    LogEntry,
    UnityLogListView,
    detect_log_level,
)
from launcher.theme import ThemeConfig, ThemeManager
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

    def test_unity_log_panel_filters_selection_copy_detail_and_colors(self):
        panel = LogDrawerPanel()
        self.addCleanup(panel.deleteLater)
        panel.show()
        APP.processEvents()

        panel.append_log("开始编译编辑器", "LOG", "UBT")
        panel.append_log("warning C4100: unused param", source="UBT")
        panel.append_log("Error: cook failed", source="Cook")
        panel.append_log("上传完成", "LOG", "OSS")
        APP.processEvents()

        self.assertEqual(panel.view.total_count(), 4)
        self.assertEqual(panel.view.visible_count(), 4)
        self.assertEqual(panel.error_count, 1)
        self.assertEqual(panel.warning_count, 1)
        self.assertEqual(panel.view.entry_model.prefixes(), ["UBT", "Cook", "OSS"])

        # 屏蔽普通日志与警告，只保留报错
        panel.btn_filter_log.click()
        panel.btn_filter_warning.click()
        APP.processEvents()
        self.assertEqual(panel.view.visible_count(), 1)
        only_row = panel.view.proxy_model.index(0, 0).data(panel.view.entry_model.ENTRY_ROLE)
        self.assertIsInstance(only_row, LogEntry)
        self.assertEqual(only_row.source, "Cook")

        # 恢复级别开关，按前缀「只看」与「屏蔽」筛选
        panel.reset_filters()
        APP.processEvents()
        self.assertEqual(panel.view.visible_count(), 4)

        panel.set_only_prefix("UBT")
        APP.processEvents()
        self.assertEqual(panel.view.visible_count(), 2)

        panel.set_only_prefix(None)
        panel.set_prefix_muted("UBT", True)
        APP.processEvents()
        self.assertEqual(panel.view.visible_count(), 2)

        # 关键词搜索
        panel.reset_filters()
        panel.search_input.setText("cook")
        APP.processEvents()
        self.assertEqual(panel.view.visible_count(), 1)

        # 选中行联动底部详情 + 单选/多选复制
        panel.reset_filters()
        APP.processEvents()
        sel_model = panel.view.selectionModel()
        idx0 = panel.view.proxy_model.index(0, 0)
        idx2 = panel.view.proxy_model.index(2, 0)
        sel_model.setCurrentIndex(idx0, QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows)
        APP.processEvents()
        self.assertTrue(panel.detail_copy_btn.isEnabled())
        self.assertIn("[UBT] 开始编译编辑器", panel.detail_view.toPlainText())

        panel.view.copy_selected(full=False)
        self.assertEqual(APP.clipboard().text(), "开始编译编辑器")

        sel_model.select(idx2, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        APP.processEvents()
        panel.view.copy_selected(full=True)
        copied = APP.clipboard().text()
        self.assertIn("[UBT] 开始编译编辑器", copied)
        self.assertIn("[Cook] Error: cook failed", copied)

        # 自定义颜色联动
        custom_colors = {"LOG": "#112233", "WARNING": "#445566", "ERROR": "#778899"}
        panel.apply_log_colors(custom_colors, row_tint=False)
        APP.processEvents()
        self.assertEqual(panel.view.delegate._colors["ERROR"], "#778899")
        self.assertFalse(panel.view.delegate._row_tint)
        self.assertIn("#112233", panel.btn_filter_log.styleSheet())

    def test_high_frequency_overflow_logs_do_not_freeze_ui_and_keep_counts_consistent(self):
        import time

        panel = LogDrawerPanel()
        self.addCleanup(panel.deleteLater)
        panel.resize(420, 600)
        panel.show()
        APP.processEvents()

        self.assertTrue(panel.view.uniformItemSizes())

        # 先写入会被淘汰的早期专属前缀，验证块裁剪后前缀集合精确回收
        panel.append_log("early startup line", "LOG", "EARLY_ONLY")
        panel.view.flush_pending()
        self.assertIn("EARLY_ONLY", panel.view.entry_model.prefixes())

        long_payload = '{"event": "log", "level": "INFO", "message": "' + ("LogShaderCompilers: 正在编译着色器 " * 30) + '"}'
        start = time.perf_counter()
        # 模拟 UE Cook / OSS Worker 持续高频逐行写入超过 MAX_ENTRIES（15,000 行）
        for i in range(15000):
            if i % 100 == 0:
                panel.append_log(f"Warning: shader fallback #{i} {long_payload}", "WARNING", "OSS")
            elif i % 250 == 0:
                panel.append_log(f"Error: transient issue #{i} {long_payload}", "ERROR", "OSS")
            else:
                panel.append_log(f"line #{i} {long_payload}", "LOG", "OSS")
            if i % 500 == 0:
                APP.processEvents()
        panel.view.flush_pending()
        APP.processEvents()
        elapsed = time.perf_counter() - start

        # 修复前 10,000+ 行触发全量 DirectWrite sizeHint 会卡死数分钟；修复后应稳定在极短时间内完成
        self.assertLess(elapsed, 3.0, f"高频写入 15,000 条超长日志耗时过长: {elapsed:.2f}s")

        entries = panel.view.entry_model.entries()
        self.assertLessEqual(len(entries), panel.view.entry_model.MAX_ENTRIES)
        self.assertGreaterEqual(len(entries), panel.view.entry_model.MAX_ENTRIES - panel.view.entry_model.TRIM_BATCH)
        self.assertNotIn("EARLY_ONLY", panel.view.entry_model.prefixes())
        self.assertEqual(panel.view.entry_model.prefixes(), ["OSS"])

        expected_err = sum(1 for item in entries if item.level == "ERROR")
        expected_warn = sum(1 for item in entries if item.level == "WARNING")
        expected_log = sum(1 for item in entries if item.level == "LOG")
        self.assertEqual(panel.error_count, expected_err)
        self.assertEqual(panel.warning_count, expected_warn)
        self.assertEqual(panel.view.log_count, expected_log)
        self.assertEqual(panel.view.total_count(), len(entries))

        # 验证超长日志在列表单行省略的同时，选中后底部详情区与复制仍保留完整原文
        last_idx = panel.view.proxy_model.index(panel.view.visible_count() - 1, 0)
        panel.view.selectionModel().setCurrentIndex(
            last_idx,
            QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
        )
        APP.processEvents()
        self.assertIn(long_payload, panel.detail_view.toPlainText())


if __name__ == "__main__":
    unittest.main()