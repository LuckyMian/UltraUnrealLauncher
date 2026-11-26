"""安装目录纠正、校验拒绝、复制回滚及按钮交互。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from plugins.engine_manager.installer import install_plugin, validate_plugin, cleanup_staging, staging_path, remove_plugin
from plugins.engine_manager.plugin_dialog import EnginePluginsDialog
from plugins.engine_manager.installed_plugins import scan_installed_plugins

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "manual_test_plugins"
app = QApplication.instance() or QApplication([])


def engine_at(root):
    binaries = root / "Engine/Binaries/Win64"
    binaries.mkdir(parents=True)
    (binaries / "UnrealEditor.exe").touch()
    (root / "Engine/Plugins").mkdir()
    return root.resolve()


class PluginInstallTests(unittest.TestCase):
    def wait_dialog(self, dialog):
        deadline = time.monotonic() + 15
        while not dialog.refresh_button.isEnabled() and time.monotonic() < deadline:
            QTest.qWait(25)
        self.assertTrue(dialog.refresh_button.isEnabled(), dialog.state.text())

    def test_samples_install_normal_wrapped_and_preserve_source(self):
        with TemporaryDirectory() as temporary:
            engine = engine_at(Path(temporary) / "engine")
            normal = install_plugin(engine, SAMPLES / "UULTestContent")
            wrapped = install_plugin(engine, SAMPLES / "WrappedPackage")
            target = engine / "Engine/Plugins/Marketplace"
            self.assertEqual(Path(normal["path"]), target / "UULTestContent")
            self.assertEqual(Path(wrapped["path"]), target / "UULTestWrapped")
            self.assertEqual(len(wrapped["repairs"]), 2)
            for name in ("UULTestContent", "UULTestWrapped"):
                self.assertTrue((target / name / (name + ".uplugin")).is_file())
                self.assertTrue((target / name / "Content/测试说明.txt").is_file())
            self.assertEqual(len(scan_installed_plugins(engine)["plugins"]), 2)
            self.assertFalse(list(target.glob(".uul-install-*")))
            self.assertTrue((SAMPLES / "UULTestContent/UULTestContent.uplugin").is_file())
            fixed = validate_plugin(SAMPLES / "UULTestContent/Content")
            self.assertTrue(fixed["repairs"])
            self.assertEqual(fixed["id"], "UULTestContent")

    def test_duplicate_does_not_overwrite_and_multiple_plugins_rejected(self):
        with TemporaryDirectory() as temporary:
            engine = engine_at(Path(temporary) / "engine")
            installed = install_plugin(engine, SAMPLES / "UULTestContent")
            sentinel = Path(installed["path"]) / "do-not-change.txt"
            sentinel.write_text("original", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "同名插件"):
                install_plugin(engine, SAMPLES / "UULTestContent")
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "original")
            with self.assertRaisesRegex(ValueError, "多个插件"):
                install_plugin(engine, SAMPLES)

    def test_invalid_descriptors_and_missing_module_rejected(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            engine = engine_at(base / "engine")
            source = base / "Broken"
            source.mkdir()
            with self.assertRaisesRegex(ValueError, "未找到"):
                install_plugin(engine, source)
            descriptor = source / "Broken.uplugin"
            descriptor.write_text("invalid", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "格式错误"):
                install_plugin(engine, source)
            descriptor.write_text(json.dumps({"FileVersion": 3, "Modules": [
                {"Name": "Missing", "Type": "Runtime"}]}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "缺少 Source/Missing"):
                install_plugin(engine, source)
            self.assertFalse((engine / "Engine/Plugins/Marketplace").exists())
            module = source / "Source/Missing"
            module.mkdir(parents=True)
            (module / "Missing.Build.cs").write_text("// test source structure", encoding="utf-8")
            self.assertTrue(validate_plugin(source)["notes"])

    def test_copy_failure_rolls_back_only_owned_staging(self):
        with TemporaryDirectory() as temporary:
            engine = engine_at(Path(temporary) / "engine")
            token = uuid4().hex
            def partial_copy(source, target):
                target.mkdir()
                (target / "partial.txt").write_text("partial", encoding="utf-8")
                raise OSError("测试复制失败")

            with patch("plugins.engine_manager.installer.shutil.copytree", side_effect=partial_copy):
                with self.assertRaisesRegex(OSError, "测试复制失败"):
                    install_plugin(engine, SAMPLES / "UULTestContent", token)
            self.assertFalse(staging_path(engine, token).exists())
            self.assertFalse((engine / "Engine/Plugins/Marketplace/UULTestContent").exists())
            with self.assertRaisesRegex(ValueError, "标识无效"):
                cleanup_staging(engine, "../unsafe")

    def test_add_button_installs_refreshes_and_invalid_selection_warns(self):
        with TemporaryDirectory() as temporary:
            engine = engine_at(Path(temporary) / "engine")
            dialog = EnginePluginsDialog(str(engine), "5.7")
            self.addCleanup(dialog.close)
            self.wait_dialog(dialog)
            dialog.table.setColumnWidth(0, 180)
            with patch("plugins.engine_manager.plugin_dialog.QFileDialog.getExistingDirectory",
                       return_value=str(SAMPLES / "WrappedPackage")):
                dialog.add_button.click()
            self.wait_dialog(dialog)
            self.assertEqual(dialog.table.rowCount(), 1, dialog.state.text())
            self.assertIn("已去除外层包装", dialog.state.text())
            self.assertEqual(dialog.table.columnWidth(0), 180)
            with patch("plugins.engine_manager.plugin_dialog.QMessageBox.warning") as warning:
                dialog.install_selected(str(SAMPLES))
                self.wait_dialog(dialog)
                warning.assert_called_once()
                self.assertIn("多个插件", dialog.state.text())
            self.assertTrue(dialog.add_button.isEnabled())
            self.assertEqual(dialog.table.rowCount(), 1)

    def test_remove_only_selected_plugin_preserves_source_and_allows_reinstall(self):
        with TemporaryDirectory() as temporary:
            engine = engine_at(Path(temporary) / "engine")
            installed = install_plugin(engine, SAMPLES / "UULTestContent")
            other = install_plugin(engine, SAMPLES / "WrappedPackage")
            remove_plugin(engine, installed["path"], installed["id"])
            self.assertFalse(Path(installed["path"]).exists())
            self.assertTrue(Path(other["path"]).is_dir())
            self.assertTrue((SAMPLES / "UULTestContent/UULTestContent.uplugin").is_file())
            install_plugin(engine, SAMPLES / "UULTestContent")
            self.assertTrue(Path(installed["path"]).is_dir())

    def test_remove_rejects_outside_parent_wrong_id_and_builtin(self):
        with TemporaryDirectory() as temporary:
            engine = engine_at(Path(temporary) / "engine")
            installed = install_plugin(engine, SAMPLES / "UULTestContent")
            for target, plugin_id in ((SAMPLES / "UULTestContent", installed["id"]),
                                      (engine / "Engine/Plugins", installed["id"]),
                                      (installed["path"], "WrongId")):
                with self.assertRaises(ValueError):
                    remove_plugin(engine, target, plugin_id)
            builtin = "engine/plugins/marketplace/uultestcontent/uultestcontent.uplugin"
            with patch("plugins.engine_manager.installed_plugins.default_plugins", return_value=({builtin}, [])):
                with self.assertRaisesRegex(ValueError, "引擎自带"):
                    remove_plugin(engine, installed["path"], installed["id"])
            self.assertTrue(Path(installed["path"]).exists())
            with patch("plugins.engine_manager.installer.shutil.rmtree", side_effect=PermissionError("文件被占用")):
                with self.assertRaisesRegex(OSError, "可能已删除部分文件"):
                    remove_plugin(engine, installed["path"], installed["id"])

    def test_remove_button_cancel_confirm_and_refresh(self):
        with TemporaryDirectory() as temporary:
            engine = engine_at(Path(temporary) / "engine")
            installed = install_plugin(engine, SAMPLES / "UULTestContent")
            dialog = EnginePluginsDialog(str(engine), "5.7")
            self.addCleanup(dialog.close)
            self.wait_dialog(dialog)
            self.assertFalse(dialog.remove_button.isEnabled())
            dialog.table.selectRow(0)
            self.assertTrue(dialog.remove_button.isEnabled())
            with patch("plugins.engine_manager.plugin_dialog.QMessageBox.question",
                       return_value=QMessageBox.StandardButton.No) as question:
                dialog.remove_button.click()
                self.assertIn(installed["path"], question.call_args.args[2])
            self.assertTrue(Path(installed["path"]).exists())
            with patch("plugins.engine_manager.plugin_dialog.QMessageBox.question",
                       return_value=QMessageBox.StandardButton.Yes):
                dialog.remove_button.click()
            self.assertFalse(dialog.remove_button.isEnabled())
            self.wait_dialog(dialog)
            self.assertEqual(dialog.table.rowCount(), 0, dialog.state.text())
            self.assertIn("已移除插件", dialog.state.text())
            self.assertFalse(Path(installed["path"]).exists())
            self.assertFalse(dialog.remove_button.isEnabled())


if __name__ == "__main__":
    unittest.main()
