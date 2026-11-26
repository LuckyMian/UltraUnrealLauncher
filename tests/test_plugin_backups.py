"""验证来源元数据、跨版本还原、完整性校验及备份还原交互。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from plugins.engine_manager.backups import backup_plugin, scan_backups, restore_backup, read_backup
from plugins.engine_manager.installer import install_plugin, remove_plugin
from plugins.engine_manager.plugin_dialog import EnginePluginsDialog

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "manual_test_plugins"
app = QApplication.instance() or QApplication([])


def engine_at(root, version=(5, 7, 4)):
    binary = root / "Engine/Binaries/Win64"
    binary.mkdir(parents=True)
    (binary / "UnrealEditor.exe").touch()
    (root / "Engine/Plugins").mkdir()
    build = root / "Engine/Build"
    build.mkdir()
    (build / "Build.version").write_text(json.dumps(dict(zip(
        ("MajorVersion", "MinorVersion", "PatchVersion"), version))), encoding="utf-8")
    return root.resolve()


class PluginBackupTests(unittest.TestCase):
    def wait_dialog(self, dialog):
        deadline = time.monotonic() + 15
        while not dialog.refresh_button.isEnabled() and time.monotonic() < deadline:
            QTest.qWait(25)
        self.assertTrue(dialog.refresh_button.isEnabled(), dialog.state.text())

    def test_metadata_independent_snapshots_and_restore_to_same_version_engine(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            source = engine_at(base / "source")
            target = engine_at(base / "target")
            backups = base / "launcher/plugin_backups"
            plugin = install_plugin(source, SAMPLES / "UULTestContent")
            first = backup_plugin(source, plugin["path"], plugin["id"], backups)
            second = backup_plugin(source, plugin["path"], plugin["id"], backups)
            self.assertNotEqual(first["path"], second["path"])
            data = json.loads(Path(first["record_path"]).read_text(encoding="utf-8"))
            self.assertEqual(data["engine_version"], "5.7.4")
            self.assertEqual(data["source_engine_path"], str(source))
            self.assertEqual(data["source_plugin_path"], plugin["path"])
            self.assertEqual(data["source_plugin_relative_path"], "Marketplace/UULTestContent")
            self.assertTrue(data["files"])
            self.assertEqual(len(scan_backups(target, backups)["backups"]), 2)
            remove_plugin(source, plugin["path"], plugin["id"])
            restored = restore_backup(target, first["record_path"], backups)
            self.assertTrue((Path(restored["path"]) / "UULTestContent.uplugin").is_file())
            self.assertTrue(Path(first["record_path"]).is_file())
            with self.assertRaisesRegex(ValueError, "同名插件"):
                restore_backup(target, second["record_path"], backups)

    def test_all_versions_listed_and_cross_version_restore_preserves_backup(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            source = engine_at(base / "source", (4, 27, 2))
            target = engine_at(base / "target", (5, 1, 1))
            backups = base / "plugin_backups"
            plugin = install_plugin(source, SAMPLES / "UULTestContent")
            record = backup_plugin(source, plugin["path"], plugin["id"], backups)
            listing = scan_backups(target, backups)
            self.assertEqual(listing['engine_version'], '5.1.1')
            self.assertEqual(listing['backups'][0]['engine_version'], '4.27.2')
            original = Path(record['record_path']).read_bytes()
            restored = restore_backup(target, record['record_path'], backups)
            self.assertEqual(restored['engine_version'], '5.1.1')
            self.assertEqual(restored['backup_engine_version'], '4.27.2')
            self.assertTrue((Path(restored['path']) / 'UULTestContent.uplugin').is_file())
            self.assertEqual(Path(record['record_path']).read_bytes(), original)
            backup_plugin(target, restored['path'], restored['id'], backups)
            self.assertEqual({r['engine_version'] for r in scan_backups(target, backups)['backups']},
                             {'4.27.2', '5.1.1'})
            with self.assertRaisesRegex(ValueError, '同名插件'):
                restore_backup(target, record['record_path'], backups)

    def test_cross_version_dialog_requires_confirmation_and_refreshes_parent(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            source = engine_at(base / 'source', (4, 27, 2))
            target = engine_at(base / 'target', (5, 1, 1))
            project = base / 'launcher'
            plugin = install_plugin(source, SAMPLES / 'UULTestContent')
            backup_plugin(source, plugin['path'], plugin['id'], project / 'plugin_backups')
            dialog = EnginePluginsDialog(str(target), '5.1.1', project_root=project)
            self.addCleanup(dialog.close)
            dialog.show()
            self.wait_dialog(dialog)
            dialog.restore_button.click()
            picker = dialog.restore_dialog
            self.wait_dialog(picker)
            self.assertEqual(picker.table.rowCount(), 1)
            self.assertEqual(picker.table.item(0, 2).text(), '4.27.2')
            picker.table.selectRow(0)
            self.assertIn('5.1.1', picker.details.toPlainText())
            with patch('plugins.engine_manager.restore_dialog.QMessageBox.question',
                       return_value=QMessageBox.StandardButton.No) as question:
                picker.restore_button.click()
                self.assertIn('4.27.2', question.call_args.args[2])
                self.assertIn('5.1.1', question.call_args.args[2])
                self.assertIn('重新编译', question.call_args.args[2])
            self.assertFalse((target / 'Engine/Plugins/Marketplace').exists())
            self.assertEqual(picker.token, '')
            self.assertTrue(picker.restore_button.isEnabled())
            with patch('plugins.engine_manager.restore_dialog.QMessageBox.question',
                       return_value=QMessageBox.StandardButton.Yes):
                picker.restore_button.click()
            self.wait_dialog(picker)
            self.wait_dialog(dialog)
            self.assertIn('已还原', picker.state.text())
            self.assertIn('4.27.2', picker.state.text())
            self.assertIn('5.1.1', picker.state.text())
            self.assertEqual(dialog.table.rowCount(), 1, dialog.state.text())

    def test_invalid_record_skipped_and_modified_payload_rejected(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            source = engine_at(base / "source")
            target = engine_at(base / "target")
            backups = base / "plugin_backups"
            plugin = install_plugin(source, SAMPLES / "UULTestContent")
            valid = backup_plugin(source, plugin["path"], plugin["id"], backups)
            invalid = backup_plugin(source, plugin["path"], plugin["id"], backups)
            Path(invalid["record_path"]).write_text("invalid", encoding="utf-8")
            listing = scan_backups(source, backups)
            self.assertEqual(len(listing["backups"]), 1)
            self.assertEqual(len(listing["errors"]), 1)
            payload = Path(valid["path"]) / "plugin/Content/测试说明.txt"
            payload.write_text("changed", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "校验失败"):
                restore_backup(target, valid["record_path"], backups)
            self.assertFalse((target / "Engine/Plugins/Marketplace").exists())
            with self.assertRaisesRegex(ValueError, "不在项目备份目录"):
                read_backup(valid["record_path"], base / "another_backup_root")

    def test_failed_backup_never_publishes_incomplete_snapshot(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            source = engine_at(base / "source")
            backups = base / "plugin_backups"
            plugin = install_plugin(source, SAMPLES / "UULTestContent")
            def partial_copy(original, target):
                target.mkdir()
                (target / "partial.txt").write_text("partial", encoding="utf-8")
                raise OSError("复制失败")
            with patch("plugins.engine_manager.backups.shutil.copytree", side_effect=partial_copy):
                with self.assertRaises(OSError):
                    backup_plugin(source, plugin["path"], plugin["id"], backups)
            self.assertFalse(list(backups.glob(".pending-*")))
            self.assertFalse(scan_backups(source, backups)["backups"])
            (source / "Engine/Build/Build.version").unlink()
            with self.assertRaisesRegex(ValueError, "完整引擎版本"):
                backup_plugin(source, plugin["path"], plugin["id"], backups)

    def test_buttons_backup_remove_and_restore_with_automatic_parent_refresh(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            engine = engine_at(base / "engine")
            project = base / "launcher"
            plugin = install_plugin(engine, SAMPLES / "UULTestContent")
            dialog = EnginePluginsDialog(str(engine), "5.7.4", project_root=project)
            self.addCleanup(dialog.close)
            dialog.show()
            self.wait_dialog(dialog)
            self.assertFalse(dialog.backup_button.isEnabled())
            dialog.table.selectRow(0)
            self.assertTrue(dialog.backup_button.isEnabled())
            dialog.backup_button.click()
            self.wait_dialog(dialog)
            self.assertIn("已备份", dialog.state.text())
            self.assertEqual(len(list((project / "plugin_backups").glob("*/*/backup.json"))), 1)
            remove_plugin(engine, plugin["path"], plugin["id"])
            dialog.refresh()
            self.wait_dialog(dialog)
            dialog.restore_button.click()
            picker = dialog.restore_dialog
            self.assertIsNotNone(picker)
            self.wait_dialog(picker)
            self.assertEqual(picker.table.rowCount(), 1, picker.state.text())
            picker.table.setColumnWidth(0, 190)
            picker.table.selectRow(0)
            self.assertIn(str(engine), picker.details.toPlainText())
            picker.restore_button.click()
            self.wait_dialog(picker)
            self.wait_dialog(dialog)
            self.assertIn("已还原", picker.state.text())
            self.assertEqual(dialog.table.rowCount(), 1, dialog.state.text())
            self.assertTrue(Path(plugin["path"]).is_dir())
            picker.refresh_button.click()
            self.wait_dialog(picker)
            self.assertEqual(picker.table.columnWidth(0), 190)
            picker.close()
            self.assertIsNone(dialog.restore_dialog)
            QTest.qWait(25)


if __name__ == "__main__":
    unittest.main()
