"""引擎目录校验、去重、持久化以及真实后台扫描交互。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QProcess
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from launcher.plugin_api import PluginContext
from launcher.window import LauncherWindow
from plugins.engine_manager import EnginePage
from plugins.engine_manager.discovery import inspect_engine, path_key, scan_engines

ROOT = Path(__file__).resolve().parents[1]
app = QApplication.instance() or QApplication([])


def make_engine(root, version=(5, 7, 1)):
    binaries = root / "Engine/Binaries/Win64"
    binaries.mkdir(parents=True)
    (binaries / "UnrealEditor.exe").touch()
    build = root / "Engine/Build"
    build.mkdir()
    (build / "Build.version").write_text(json.dumps(dict(zip(
        ("MajorVersion", "MinorVersion", "PatchVersion"), version))), encoding="utf-8")
    return root


class EngineTests(unittest.TestCase):
    def wait_page(self, page):
        deadline = time.monotonic() + 35
        while not page.scan_button.isEnabled() and time.monotonic() < deadline:
            QTest.qWait(25)
        self.assertTrue(page.scan_button.isEnabled(), page.state.text())
        self.assertEqual(page.process.state(), QProcess.ProcessState.NotRunning)

    def test_scan_custom_drive_layout_dedup_and_validation(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            containers = [base / drive / "Program Files/Epic Games" for drive in ("C", "F")]
            one = make_engine(containers[0] / "UE_5.7")
            two = make_engine(containers[1] / "UE_5.6", (5, 6, 2))
            (containers[0] / "UE_invalid").mkdir()
            custom = make_engine(base / "源码引擎")
            result = scan_engines(containers, [(one / "Engine", "UE 注册路径"), (custom, "Epic 安装记录")])
            self.assertEqual(len(result["engines"]), 3)
            self.assertEqual({row["version"] for row in result["engines"]}, {"5.7.1", "5.6.2"})
            self.assertFalse(result["errors"])
            self.assertEqual(inspect_engine(two / "Engine")["path"], str(two.resolve()))
            with self.assertRaises(ValueError):
                inspect_engine(base)
            (two / "Engine/Build/Build.version").write_text("bad", encoding="utf-8")
            self.assertEqual(inspect_engine(two)["version"], "5.6（目录名）")

    def test_manual_add_duplicate_reload_remove_and_invalid(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            engine = make_engine(base / "自定义引擎")
            storage = base / "settings/engines.json"
            page = EnginePage(PluginContext(ROOT), storage, auto_scan=False)
            self.addCleanup(page.shutdown)
            page.path_input.setText(str(base))
            page.add_button.click()
            self.wait_page(page)
            self.assertIn("退出码 1", page.state.text())
            self.assertEqual(page.table.rowCount(), 0)
            page.path_input.setText(str(engine))
            page.add_button.click()
            self.wait_page(page)
            self.assertEqual(page.table.rowCount(), 1)
            self.assertEqual(page.table.item(0, 0).text(), "5.7.1")
            page.path_input.setText(str(engine / "Engine"))
            page.add_path()
            self.wait_page(page)
            self.assertIn("已添加", page.state.text())
            self.assertEqual(len(page.manual), 1)
            reopened = EnginePage(PluginContext(ROOT), storage, auto_scan=False)
            self.addCleanup(reopened.shutdown)
            self.assertEqual(reopened.table.rowCount(), 1)
            reopened.table.selectRow(0)
            reopened.remove_button.click()
            self.assertEqual(reopened.table.rowCount(), 0)
            self.assertTrue(engine.is_dir())
            self.assertEqual(json.loads(storage.read_text(encoding="utf-8"))["manual_engines"], [])

    def test_storage_failure_keeps_previous_records(self):
        with TemporaryDirectory() as temporary:
            page = EnginePage(PluginContext(ROOT), Path(temporary) / "engines.json", auto_scan=False)
            self.addCleanup(page.shutdown)
            with patch.object(Path, "replace", side_effect=PermissionError("拒绝写入")):
                self.assertFalse(page.save_paths({"test": {"path": "test", "version": "5.7"}}))
            self.assertEqual(page.manual, {})
            self.assertIn("保存失败", page.state.text())

    def test_missing_saved_engine_is_retained_and_marked_unavailable(self):
        with TemporaryDirectory() as temporary:
            storage = Path(temporary) / "engines.json"
            missing = str(Path(temporary) / "removed_engine")
            storage.write_text(json.dumps({"manual_engines": [
                {"path": missing, "version": "5.7.1"}]}), encoding="utf-8")
            page = EnginePage(PluginContext(ROOT), storage, auto_scan=False)
            self.addCleanup(page.shutdown)
            page.scan()
            self.wait_page(page)
            row = next(index for index in range(page.table.rowCount())
                       if page.table.item(index, 1).text() == missing)
            self.assertIn("不可用", page.table.item(row, 2).text())
            self.assertIn(path_key(missing), page.manual)
            page.table.selectRow(row)
            self.assertTrue(page.remove_button.isEnabled())
            page.remove_button.click()
            self.assertNotIn(path_key(missing), page.manual)

    def test_real_scan_navigation_and_shutdown(self):
        with TemporaryDirectory() as temporary:
            window = LauncherWindow(ROOT)
            self.addCleanup(window.close)
            page = next(p.widget for p in window.manager.loaded if p.info.id == "engine.manager")
            page.storage = Path(temporary) / "engines.json"
            page.manual = {}
            window.show()
            window.menu.setCurrentRow(1)
            page.scan()
            self.wait_page(page)
            self.assertIn("扫描完成", page.state.text())
            window.menu.setCurrentRow(2)
            window.menu.setCurrentRow(1)
            self.assertIs(window.pages.currentWidget(), page)
            (ROOT / "logs").mkdir(exist_ok=True)
            self.assertTrue(window.grab().save(str(ROOT / "logs/engine-window.png")))
            page.scan()
            window.close()
            self.assertEqual(page.process.state(), QProcess.ProcessState.NotRunning)

    def test_timeout_allows_retry(self):
        with TemporaryDirectory() as temporary:
            page = EnginePage(PluginContext(ROOT), Path(temporary) / "engines.json", auto_scan=False)
            self.addCleanup(page.shutdown)
            page.scan()
            page.expired()
            self.wait_page(page)
            self.assertIn("超时", page.state.text())
            page.scan()
            self.wait_page(page)
            self.assertIn("扫描完成", page.state.text())


if __name__ == "__main__":
    unittest.main()
