"""工程管理插件管理后端与 UI 复用测试：扫描、添加、移除、备份、跨目标还原及编译结果安装。"""

import json
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QHeaderView

from plugins.engine_manager.backups import (
    backup_plugin,
    backup_project_plugin,
    restore_backup,
    restore_project_backup,
    scan_backups,
    scan_project_backups,
)
from plugins.engine_manager.build_install import install_project_build
from plugins.engine_manager.installed_plugins import scan_project_plugins
from plugins.engine_manager.installer import install_plugin, install_project_plugin, remove_project_plugin
from plugins.engine_manager.plugin_dialog import EnginePluginsDialog


def make_fake_engine(root: Path, version="5.8.4", build_id="BUILD-584-TEST") -> Path:
    engine = root / f"UE_{version}"
    (engine / "Engine/Binaries/Win64").mkdir(parents=True, exist_ok=True)
    (engine / "Engine/Binaries/Win64/UnrealEditor.exe").write_bytes(b"MZ")
    (engine / "Engine/Binaries/Win64/UnrealEditor.modules").write_text(
        json.dumps({"BuildId": build_id, "Modules": {}}), encoding="utf-8"
    )
    major, minor, patch = (int(x) for x in version.split("."))
    (engine / "Engine/Build").mkdir(parents=True, exist_ok=True)
    (engine / "Engine/Build/Build.version").write_text(
        json.dumps({"MajorVersion": major, "MinorVersion": minor, "PatchVersion": patch}),
        encoding="utf-8",
    )
    (engine / "Engine/Plugins/Marketplace").mkdir(parents=True, exist_ok=True)
    return engine


def make_fake_project(root: Path, name="MyGame", association="5.8") -> Path:
    project_dir = root / name
    project_dir.mkdir(parents=True, exist_ok=True)
    uproject = project_dir / f"{name}.uproject"
    uproject.write_text(
        json.dumps({"FileVersion": 3, "EngineAssociation": association}),
        encoding="utf-8",
    )
    return uproject


def make_content_plugin(parent: Path, plugin_id="DemoContentPlugin", friendly="Demo Content") -> Path:
    folder = parent / plugin_id
    (folder / "Content").mkdir(parents=True, exist_ok=True)
    (folder / "Content/readme.txt").write_text("asset", encoding="utf-8")
    (folder / f"{plugin_id}.uplugin").write_text(
        json.dumps(
            {
                "FileVersion": 3,
                "Version": 1,
                "VersionName": "1.2.0",
                "FriendlyName": friendly,
                "CreatedBy": "Tester",
                "Category": "Tools",
                "Description": "Test plugin",
                "CanContainContent": True,
                "Modules": [],
            }
        ),
        encoding="utf-8",
    )
    return folder


def make_cpp_plugin(parent: Path, plugin_id="DemoCppPlugin", build_id="BUILD-584-TEST", with_binary=True) -> Path:
    folder = parent / plugin_id
    (folder / f"Source/{plugin_id}").mkdir(parents=True, exist_ok=True)
    (folder / f"Source/{plugin_id}/{plugin_id}.Build.cs").write_text("// build", encoding="utf-8")
    (folder / f"Source/{plugin_id}/{plugin_id}.cpp").write_text("// cpp", encoding="utf-8")
    (folder / f"{plugin_id}.uplugin").write_text(
        json.dumps(
            {
                "FileVersion": 3,
                "Version": 1,
                "VersionName": "2.0.0",
                "FriendlyName": "Demo C++",
                "CreatedBy": "Tester",
                "Category": "Runtime",
                "CanContainContent": False,
                "Modules": [{"Name": plugin_id, "Type": "Runtime"}],
            }
        ),
        encoding="utf-8",
    )
    if with_binary:
        binaries = folder / "Binaries/Win64"
        binaries.mkdir(parents=True, exist_ok=True)
        (binaries / f"UnrealEditor-{plugin_id}.dll").write_bytes(b"DLL")
        (binaries / "UnrealEditor.modules").write_text(
            json.dumps({"BuildId": build_id, "Modules": {plugin_id: f"UnrealEditor-{plugin_id}.dll"}}),
            encoding="utf-8",
        )
    return folder


class ProjectPluginManagementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_scan_install_remove_project_plugins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine = make_fake_engine(root)
            uproject = make_fake_project(root)
            # 包装目录测试：外层多一层文件夹
            wrapper = root / "download_pkg" / "nested_wrap"
            wrapper.mkdir(parents=True)
            make_content_plugin(wrapper, "PackedPlugin", "Packed Plugin")

            # 初始无 Plugins 目录，返回空列表且不报错
            initial = scan_project_plugins(uproject, engine)
            self.assertEqual(initial["plugins"], [])
            self.assertEqual(initial["engine"]["path"], str(engine.resolve()))

            # 安装插件（自动解包到 <Project>/Plugins/PackedPlugin）
            installed = install_project_plugin(uproject, root / "download_pkg")
            self.assertEqual(installed["id"], "PackedPlugin")
            self.assertEqual(Path(installed["path"]), (uproject.parent / "Plugins/PackedPlugin").resolve())

            # 同名拦截
            with self.assertRaises(ValueError):
                install_project_plugin(uproject, root / "download_pkg")

            # 扫描应能识别
            scanned = scan_project_plugins(uproject, engine)
            self.assertEqual(len(scanned["plugins"]), 1)
            self.assertEqual(scanned["plugins"][0]["id"], "PackedPlugin")
            self.assertEqual(scanned["plugins"][0]["status"], "纯Content")

            # 越界移除拒绝
            with self.assertRaises(ValueError):
                remove_project_plugin(uproject, root / "download_pkg", "PackedPlugin")

            # 正常移除
            removed = remove_project_plugin(uproject, installed["path"], "PackedPlugin")
            self.assertEqual(removed["id"], "PackedPlugin")
            self.assertFalse(Path(installed["path"]).exists())

    def test_scan_without_matched_engine_degrades_gracefully(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            uproject = make_fake_project(root, association="{UNREGISTERED-GUID}")
            plugins_dir = uproject.parent / "Plugins"
            make_content_plugin(plugins_dir, "PureContent")
            make_cpp_plugin(plugins_dir, "NoBinCpp", with_binary=False)
            make_cpp_plugin(plugins_dir, "HasBinCpp", with_binary=True)

            result = scan_project_plugins(uproject)
            self.assertIsNone(result["engine"])
            by_id = {p["id"]: p for p in result["plugins"]}
            self.assertEqual(by_id["PureContent"]["status"], "纯Content")
            self.assertEqual(by_id["NoBinCpp"]["status"], "没有编译")
            self.assertEqual(by_id["HasBinCpp"]["status"], "版本待核实")

    def test_bidirectional_backup_and_restore_between_engine_and_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine = make_fake_engine(root, version="5.8.4")
            uproject = make_fake_project(root, association="{UNREGISTERED-GUID}")
            backup_root = root / "plugin_backups"
            src_root = root / "sources"
            src_root.mkdir()
            p1 = make_content_plugin(src_root, "FromProject", "From Project")
            p2 = make_content_plugin(src_root, "FromEngine", "From Engine")

            # 1) 工程备份 -> 还原到引擎
            proj_installed = install_project_plugin(uproject, p1)
            proj_backup = backup_project_plugin(uproject, proj_installed["path"], "FromProject", backup_root)
            self.assertEqual(proj_backup["engine_version"], "project")
            eng_scans = scan_backups(engine, backup_root)
            self.assertTrue(any(b["plugin_id"] == "FromProject" for b in eng_scans["backups"]))
            restored_to_engine = restore_backup(engine, proj_backup["record_path"], backup_root)
            self.assertEqual(restored_to_engine["id"], "FromProject")
            self.assertTrue((engine / "Engine/Plugins/Marketplace/FromProject/FromProject.uplugin").is_file())

            # 2) 引擎备份 -> 还原到工程
            eng_installed = install_plugin(engine, p2)
            eng_backup = backup_plugin(engine, eng_installed["path"], "FromEngine", backup_root)
            proj_scans = scan_project_backups(uproject, backup_root, engine)
            self.assertTrue(any(b["plugin_id"] == "FromEngine" for b in proj_scans["backups"]))
            restored_to_project = restore_project_backup(uproject, eng_backup["record_path"], backup_root, engine_path=engine)
            self.assertEqual(restored_to_project["id"], "FromEngine")
            self.assertTrue((uproject.parent / "Plugins/FromEngine/FromEngine.uplugin").is_file())

    def test_install_project_build_replaces_plugin_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine = make_fake_engine(root, version="5.8.4", build_id="BUILD-584-OK")
            uproject = make_fake_project(root)
            # 工程内原有未编译插件
            target = make_cpp_plugin(uproject.parent / "Plugins", "MyCpp", with_binary=False)
            # 模拟编译产物
            build_root = root / "plugin_builds"
            run_dir = build_root / "5.8.4" / uuid4().hex
            package_dir = run_dir / "Package"
            package_dir.mkdir(parents=True)
            built = make_cpp_plugin(run_dir, "TmpBuild", build_id="BUILD-584-OK", with_binary=True)
            # 构造 Package 内容与插件 ID 匹配
            for child in list(package_dir.iterdir()):
                child.unlink()
            pkg_plugin = make_cpp_plugin(build_root / "staging_src", "MyCpp", build_id="BUILD-584-OK", with_binary=True)
            for item in pkg_plugin.iterdir():
                dest = package_dir / item.name
                if item.is_dir():
                    import shutil
                    shutil.copytree(item, dest)
                else:
                    dest.write_bytes(item.read_bytes())
            (run_dir / "build.json").write_text(
                json.dumps(
                    {
                        "engine": str(engine.resolve()),
                        "engine_version": "5.8.4",
                        "source": str(target.resolve()),
                        "package": str(package_dir.resolve()),
                        "status": "succeeded",
                    }
                ),
                encoding="utf-8",
            )

            res = install_project_build(uproject, engine, package_dir, build_root, uuid4().hex)
            self.assertEqual(res["id"], "MyCpp")
            self.assertTrue((target / "Binaries/Win64/UnrealEditor-MyCpp.dll").is_file())
            scanned = scan_project_plugins(uproject, engine)
            self.assertEqual(scanned["plugins"][0]["status"], "正常")

    def test_project_plugins_dialog_table_interactive_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            uproject = make_fake_project(root, name="UiDemo")
            dialog = EnginePluginsDialog(
                "",
                "",
                project_root=root,
                scope="project",
                project_path=str(uproject),
                project_name="UiDemo",
            )
            try:
                self.assertIn("UiDemo", dialog.windowTitle())
                header = dialog.table.horizontalHeader()
                self.assertEqual(header.sectionResizeMode(0), QHeaderView.ResizeMode.Interactive)
                self.assertFalse(header.stretchLastSection())
                dialog.table.setColumnWidth(0, 275)
                self.assertEqual(dialog.table.columnWidth(0), 275)
            finally:
                dialog.close()


if __name__ == "__main__":
    unittest.main()
