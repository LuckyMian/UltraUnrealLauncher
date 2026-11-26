"""工程插件待编译统计、清理白名单、确认和后台交互。"""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QProcess
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QHeaderView, QMessageBox
from plugins.project_manager.project_plugins import cleanup_plan, clean_binaries, scan_project_plugins
from plugins.project_manager.build_dialog import ProjectBuildDialog

app = QApplication.instance() or QApplication([])


def fixture(base):
    root = base / "project"
    root.mkdir()
    project = root / "Example.uproject"
    project.write_text(json.dumps(dict(EngineAssociation="5.4", Plugins=[dict(Name="Disabled", Enabled=False)])))
    engine = base / "UE_5.4"
    binaries = engine / "Engine/Binaries/Win64"
    binaries.mkdir(parents=True)
    (binaries / "UnrealEditor.exe").touch()
    (binaries / "UnrealEditor.modules").write_text('{"BuildId":"engine-id"}')
    (engine / "Engine/Build").mkdir()
    (engine / "Engine/Build/Build.version").write_text('{"MajorVersion":5,"MinorVersion":4,"PatchVersion":4}')
    for name in ("Missing", "Ready", "Mismatch", "Disabled", "Content", "ExternalOnly"):
        folder = root / "Plugins" / name
        folder.mkdir(parents=True)
        content = name == "Content"
        descriptor = dict(CanContainContent=content)
        if not content:
            descriptor["Modules"] = [dict(Name=name, Type="Runtime")]
        if name == "ExternalOnly":
            descriptor["Modules"][0]["PlatformAllowList"] = ["Linux"]
        (folder / (name + ".uplugin")).write_text(json.dumps(descriptor))
        if name in ("Ready", "Mismatch"):
            binary = folder / "Binaries/Win64"
            binary.mkdir(parents=True)
            (binary / ("UnrealEditor-" + name + ".dll")).write_bytes(b"dll")
            (binary / "UnrealEditor.modules").write_text(json.dumps(dict(
                BuildId="engine-id" if name == "Ready" else "old-id", Modules={name: "UnrealEditor-" + name + ".dll"})))
        if name == "Missing":
            source = folder / "Source/Missing"
            source.mkdir(parents=True)
            (source / "Missing.Build.cs").touch()
            (source / "Missing.cpp").touch()
    (root / "Binaries/Win64").mkdir(parents=True)
    (root / "Binaries/Win64/Example.dll").write_bytes(b"binary")
    (root / "Intermediate").mkdir()
    (root / "Intermediate/Keep.obj").write_bytes(b"keep")
    return project, engine


class MaintenanceTests(unittest.TestCase):
    def wait_dialog(self, dialog):
        deadline = time.monotonic() + 35
        app.processEvents()
        while dialog.maintenance.state() != QProcess.ProcessState.NotRunning and time.monotonic() < deadline:
            QTest.qWait(25)
        self.assertEqual(dialog.maintenance.state(), QProcess.ProcessState.NotRunning)

    def test_count_excludes_disabled_content_and_other_platform_modules(self):
        with TemporaryDirectory() as temporary:
            project, engine = fixture(Path(temporary))
            result = scan_project_plugins(project, str(engine))
            self.assertEqual(result["pending"], 2)
            self.assertEqual(result["unknown"], 0)
            rows = {r["name"]: r for r in result["plugins"]}
            self.assertEqual(rows["Ready"]["status"], "正常")
            self.assertEqual(rows["Disabled"]["status"], "未启用")
            self.assertEqual(rows["Content"]["status"], "纯Content")
            self.assertEqual(rows["ExternalOnly"]["status"], "正常")
            self.assertTrue(rows["Missing"]["source"])
            self.assertIn("BuildId", rows["Mismatch"]["detail"])
            (project.parent / "Plugins/Bad").mkdir()
            (project.parent / "Plugins/Bad/Bad.uplugin").write_text("invalid")
            result = scan_project_plugins(project, str(engine))
            self.assertEqual(result["pending"], 2)
            self.assertEqual(result["unknown"], 1)

    def test_cleanup_only_planned_binaries_preserves_other_files_and_stale_plan_rejected(self):
        with TemporaryDirectory() as temporary:
            project, engine = fixture(Path(temporary))
            plan = cleanup_plan(project)
            self.assertEqual(len(plan["targets"]), 3)
            self.assertEqual(len(plan["warnings"]), 2)
            (project.parent / "Binaries/new.dll").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "已变化"):
                clean_binaries(project, plan)
            self.assertTrue((project.parent / "Binaries").is_dir())
            plan = cleanup_plan(project)
            tampered = dict(plan, targets=[dict(path=str(engine), files=0, bytes=0)])
            with self.assertRaises(ValueError):
                clean_binaries(project, tampered)
            result = clean_binaries(project, plan)
            self.assertEqual(len(result["removed"]), 3)
            self.assertFalse((project.parent / "Binaries").exists())
            self.assertTrue((project.parent / "Intermediate/Keep.obj").is_file())
            self.assertTrue((project.parent / "Plugins/Missing/Source/Missing/Missing.cpp").is_file())
            self.assertTrue((engine / "Engine/Binaries/Win64/UnrealEditor.exe").is_file())
            self.assertTrue(project.is_file())

    @unittest.skipUnless(os.name == "nt", "Windows 目录联接防护")
    def test_junction_outside_project_is_rejected_without_deleting_files(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            project, engine = fixture(base)
            target = project.parent / "Binaries/linked"
            # 仅调用 cmd 创建测试用目录联接，不通过 shell 删除或移动文件。
            completed = subprocess.run(["cmd", "/c", "mklink", "/J", str(target), str(engine)], capture_output=True)
            self.assertEqual(completed.returncode, 0)
            try:
                with self.assertRaisesRegex(ValueError, "链接|重解析点"):
                    cleanup_plan(project)
                self.assertTrue((engine / "Engine/Binaries/Win64/UnrealEditor.exe").exists())
            finally:
                target.rmdir()

    def test_ui_confirmation_cancel_then_clean_refresh_and_column_width(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            project, engine = fixture(base)
            dialog = ProjectBuildDialog(str(project), base / "logs")
            self.addCleanup(dialog.close)
            dialog.engine_input.setText(str(engine))
            dialog.show()
            self.wait_dialog(dialog)
            self.assertIn("待编译：2 个", dialog.plugin_summary.text())
            dialog.plugin_table.setColumnWidth(0, 250)
            with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.No):
                dialog.clean_button.click()
                self.wait_dialog(dialog)
            self.assertTrue((project.parent / "Binaries").exists())
            with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes):
                dialog.clean_button.click()
                self.wait_dialog(dialog)
            self.assertFalse((project.parent / "Binaries").exists())
            self.assertIn("待编译：3 个", dialog.plugin_summary.text())
            self.assertEqual(dialog.plugin_table.columnWidth(0), 250)
            self.assertEqual(dialog.plugin_table.horizontalHeader().sectionResizeMode(0), QHeaderView.ResizeMode.Interactive)
            self.assertIn("已清空 3 个", dialog.state.text())
            self.assertTrue(dialog.start_button.isEnabled())
            dialog.start()
            self.assertFalse(dialog.clean_button.isEnabled())
            dialog.reject()
            self.assertEqual(dialog.process.state(), QProcess.ProcessState.NotRunning)
            self.assertEqual(dialog.maintenance.state(), QProcess.ProcessState.NotRunning)


if __name__ == "__main__":
    unittest.main()
