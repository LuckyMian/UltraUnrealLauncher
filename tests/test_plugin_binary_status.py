"""插件二进制完整性、当前引擎构建及刷新状态验证。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from plugins.engine_manager.installed_plugins import scan_installed_plugins


class BinaryStatusTests(unittest.TestCase):
    def test_refresh_checks_modules_files_and_current_engine_build(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            engine = root / "Engine/Binaries/Win64"
            engine.mkdir(parents=True)
            (engine / "UnrealEditor.exe").touch()
            manifest = engine / "UnrealEditor.modules"
            manifest.write_text(json.dumps({"BuildId": "current"}))
            plugin = root / "Engine/Plugins/Marketplace/Probe"
            plugin.mkdir(parents=True)
            descriptor = plugin / "Probe.uplugin"
            data = {"Modules": [{"Name": "Probe", "Type": "Runtime"},
                                {"Name": "ProbeEditor", "Type": "Editor"},
                                {"Name": "LinuxOnly", "PlatformAllowList": ["Linux"]}]}
            descriptor.write_text(json.dumps(data))

            def row():
                return scan_installed_plugins(root)["plugins"][0]

            self.assertEqual(row()["status"], "没有编译")
            binaries = plugin / "Binaries/Win64"
            binaries.mkdir(parents=True)
            mapping = {name: f"UnrealEditor-{name}.dll" for name in ("Probe", "ProbeEditor")}
            modules = binaries / "UnrealEditor.modules"
            modules.write_text(json.dumps({"BuildId": "current", "Modules": mapping}))
            (binaries / mapping["Probe"]).write_bytes(b"test binary")
            self.assertIn("ProbeEditor", row()["status_detail"])
            (binaries / mapping["ProbeEditor"]).touch()
            self.assertEqual(row()["status"], "没有编译")
            (binaries / mapping["ProbeEditor"]).write_bytes(b"test binary")
            self.assertEqual(row()["status"], "正常")
            self.assertIn("一致", row()["status_detail"])
            manifest.write_text(json.dumps({"BuildId": "updated"}))
            self.assertEqual(row()["status"], "没有编译")
            self.assertIn("不匹配", row()["status_detail"])
            manifest.unlink()
            self.assertEqual(row()["status"], "正常")
            self.assertIn("无法确认", row()["status_detail"])
            modules.write_text("broken")
            self.assertEqual(row()["status"], "没有编译")
            descriptor.write_text(json.dumps({"CanContainContent": True}))
            self.assertEqual(row()["status"], "纯Content")
            descriptor.write_text("invalid")
            self.assertEqual(row()["status"], "没有编译")
            self.assertIn("描述文件读取失败", row()["status_detail"])

    def test_ue4_manifest_and_editor_target_filters(self):
        from plugins.engine_manager.binary_status import binary_status, editor_manifest
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            binaries = root / "Binaries/Win64"
            binaries.mkdir(parents=True)
            (binaries / "UE4Editor.modules").write_text(json.dumps({
                "BuildId": "ue4", "Modules": {"Probe": "UE4Editor-Probe.dll"}}))
            (binaries / "UE4Editor-Probe.dll").write_bytes(b"test binary")
            self.assertEqual(editor_manifest(root)[0], "UE4Editor")
            data = {"Modules": [{"Name": "Probe", "Type": "RuntimeNoCommandlet"},
                                {"Name": "Program", "Type": "Program"},
                                {"Name": "Linux", "WhitelistPlatforms": ["Linux"]},
                                {"Name": "Game", "TargetDenyList": ["Editor"]}]}
            self.assertEqual(binary_status(root, data, ("UE4Editor", "ue4", ""))["status"], "正常")
            data["Modules"].append({"Name": "MissingEditor", "Type": "Editor"})
            self.assertEqual(binary_status(root, data, ("UE4Editor", "ue4", ""))["status"], "没有编译")

    def test_binary_status_and_editor_manifest_accept_str_paths(self):
        from plugins.engine_manager.binary_status import binary_status, editor_manifest
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            engine_bin = root / "Engine/Binaries/Win64"
            engine_bin.mkdir(parents=True)
            (engine_bin / "UnrealEditor.exe").touch()
            (engine_bin / "UnrealEditor.modules").write_text(json.dumps({"BuildId": "str-build-id"}))
            self.assertEqual(editor_manifest(str(root)), ("UnrealEditor", "str-build-id", ""))

            plugin = root / "PluginA"
            binaries = plugin / "Binaries/Win64"
            binaries.mkdir(parents=True)
            (binaries / "UnrealEditor.modules").write_text(json.dumps({
                "BuildId": "str-build-id",
                "Modules": {"PluginA": "UnrealEditor-PluginA.dll"},
            }))
            (binaries / "UnrealEditor-PluginA.dll").write_bytes(b"ok")
            descriptor = {"Modules": [{"Name": "PluginA", "Type": "Runtime"}]}
            self.assertEqual(
                binary_status(str(plugin), descriptor, ("UnrealEditor", "str-build-id", ""))["status"],
                "正常",
            )
