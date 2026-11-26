"""引擎附加插件识别、二进制安装清单及双击交互验证。"""

import hashlib
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import time
import unittest
import zlib

from PySide6.QtCore import QProcess, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from launcher.plugin_api import PluginContext
from plugins.engine_manager import EnginePage
from plugins.engine_manager.installed_plugins import manifest_plugin_files, read_descriptor, scan_installed_plugins

app = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[1]


def descriptor(root, relative, **data):
    path = root / "Engine/Plugins" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8-sig")
    return path


def write_manifest(root, files, compressed=True):
    store = root / ".egstore"
    store.mkdir(exist_ok=True)
    (store / "engine.mancpn").write_text(json.dumps({"AppName": "UE_5.7"}), encoding="utf-8")
    names = b"".join(struct.pack("<i", len(name.encode()) + 1) + name.encode() + b"\0" for name in files)
    data = struct.pack("<IB", 5, 2) * 2 + struct.pack("<IBI", len(names) + 9, 2, len(files)) + names
    packed = zlib.compress(data) if compressed else data
    raw = (struct.pack("<4I", 0x44BEC00C, 41, len(data), len(packed)) + hashlib.sha1(data).digest() +
           struct.pack("<BI", int(compressed), 21) + packed)
    path = store / "engine.manifest"
    path.write_bytes(raw)
    return path


class EnginePluginTests(unittest.TestCase):
    def wait_dialog(self, dialog):
        deadline = time.monotonic() + 35
        while not dialog.refresh_button.isEnabled() and time.monotonic() < deadline:
            QTest.qWait(25)
        self.assertTrue(dialog.refresh_button.isEnabled(), dialog.state.text())

    def test_manifest_excludes_builtins_keeps_manual_and_marketplace(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            stock = descriptor(root, "Runtime/BuiltIn/BuiltIn.uplugin", CreatedBy="Vendor", Installed=True)
            descriptor(root, "Runtime/Manual/Manual.uplugin", FriendlyName="手动插件", Installed=False)
            descriptor(root, "Marketplace/Shop/Shop.uplugin", FriendlyName="商店插件", Installed=True)
            descriptor(root, "Custom/Custom.uplugin", FriendlyName="自定义插件", Installed=False)
            name = stock.relative_to(root).as_posix()
            for compressed in (False, True):
                path = write_manifest(root, [name], compressed)
                self.assertIn(name.casefold(), manifest_plugin_files(path))
                result = scan_installed_plugins(root)
                self.assertEqual(result["mode"], "安装清单")
                self.assertEqual({row["id"] for row in result["plugins"]}, {"Manual", "Shop", "Custom"})
                self.assertFalse(result["errors"])
            raw = bytearray(path.read_bytes())
            raw[16] ^= 1
            path.write_bytes(raw)
            with self.assertRaisesRegex(ValueError, "校验失败"):
                manifest_plugin_files(path)
            fallback = scan_installed_plugins(root)
            self.assertEqual(fallback["mode"], "目录及描述信息推断")
            self.assertTrue(fallback["errors"])

    def test_fallback_tolerates_ue_json_and_excludes_default_plugins(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            descriptor(root, "Fab/Fab.uplugin", CreatedBy="Epic Games, Inc.")
            descriptor(root, "Bridge/Bridge.uplugin", CreatedBy="Quixel")
            descriptor(root, "Runtime/Stock/Stock.uplugin", CreatedBy="NVIDIA")
            descriptor(root, "Manual/Manual.uplugin", Installed=False)
            descriptor(root, "Marketplace/Shop/Shop.uplugin", Installed=True)
            path = descriptor(root, "Custom/Custom.uplugin")
            path.write_text('''{
                // UE 注释
                "FriendlyName": "Custom", "DocsURL": "https://example.com/a//b",
                "Description": "literal ,} and /*text*/", /* 注释 */
                "Modules": [{"Name": "Custom",},],
            }''', encoding="utf-8-sig")
            data = read_descriptor(path)
            self.assertEqual(data["DocsURL"], "https://example.com/a//b")
            self.assertEqual(data["Description"], "literal ,} and /*text*/")
            result = scan_installed_plugins(root)
            self.assertEqual({row["id"] for row in result["plugins"]}, {"Manual", "Shop", "Custom"})
            self.assertFalse(result["errors"])
            path.write_text("invalid", encoding="utf-8")
            result = scan_installed_plugins(root)
            self.assertTrue(result["errors"])
            self.assertTrue(next(row for row in result["plugins"] if row["id"] == "Custom")["warning"])

    def test_double_click_refresh_and_close_cleanup(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            descriptor(root, "Manual/Manual.uplugin", FriendlyName="测试插件", VersionName="1.2", CreatedBy="Tester")
            page = EnginePage(PluginContext(ROOT), root / "settings.json", auto_scan=False)
            self.addCleanup(page.shutdown)
            self.addCleanup(page.close)
            page.detected = {str(root): {"path": str(root), "version": "5.7", "source": "测试", "warning": ""}}
            page.render()
            page.resize(1000, 680)
            page.show()
            QTest.qWait(50)
            point = page.table.visualItemRect(page.table.item(0, 0)).center()
            QTest.mouseClick(page.table.viewport(), Qt.LeftButton, Qt.NoModifier, point)
            QTest.mouseDClick(page.table.viewport(), Qt.LeftButton, Qt.NoModifier, point)
            self.assertEqual(len(page.plugin_dialogs), 1)
            dialog = next(iter(page.plugin_dialogs.values()))
            self.wait_dialog(dialog)
            self.assertEqual(dialog.table.rowCount(), 1, dialog.state.text())
            self.assertEqual(dialog.table.item(0, 0).text(), "测试插件")
            dialog.table.selectRow(0)
            self.assertIn("Tester", dialog.table.item(0, 2).text())
            self.assertIn(str(root.resolve()), dialog.details.toPlainText())
            self.assertEqual(dialog.table.item(0, 4).text(), str(root.resolve() / "Engine/Plugins/Manual"))
            self.assertFalse(dialog.table.wordWrap())
            dialog.table.setColumnWidth(4, 900)
            self.assertEqual(dialog.table.item(0, 4).text(), dialog.plugins[0]["path"])
            self.assertEqual(dialog.build_button.parentWidget(), dialog.restore_button.parentWidget())
            self.assertEqual(dialog.build_button.y(), dialog.restore_button.y())
            header = dialog.table.horizontalHeader()
            width = header.sectionSize(0)
            start = header.sectionViewportPosition(0) + width - 1
            from PySide6.QtCore import QPoint
            QTest.mousePress(header.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(start, 10))
            QTest.mouseMove(header.viewport(), QPoint(start - 20, 10), 20)
            QTest.mouseRelease(header.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(start - 20, 10))
            self.assertLess(header.sectionSize(0), width)
            width = header.sectionSize(0)
            dialog.refresh_button.click()
            self.wait_dialog(dialog)
            self.assertEqual(header.sectionSize(0), width)
            self.assertEqual(header.sectionSize(4), 900)
            page.open_plugins(0)
            self.assertEqual(len(page.plugin_dialogs), 1)
            dialog.refresh()
            page.shutdown()
            self.assertEqual(dialog.process.state(), QProcess.ProcessState.NotRunning)
            self.assertFalse(page.plugin_dialogs)


if __name__ == "__main__":
    unittest.main()
