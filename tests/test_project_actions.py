"""工程右键动作、构建参数及失败/取消生命周期。"""

from contextlib import ExitStack
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, QProcess
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from launcher.plugin_api import PluginContext
from launcher.window import LauncherWindow
from plugins.project_manager import ProjectPage
from plugins.project_manager.build import build_project, editor_target, resolve_engine
from plugins.project_manager.discovery import inspect_project, path_key
from plugins.project_manager.build_dialog import ProjectBuildDialog

ROOT = Path(__file__).resolve().parents[1]
app = QApplication.instance() or QApplication([])


def project_file(base, name="Probe"):
    folder = base / name
    (folder / "Source").mkdir(parents=True)
    file = folder / (name + ".uproject")
    file.write_text('{"EngineAssociation":"5.4"}', encoding="utf-8")
    (folder / "Source" / (name + "Editor.Target.cs")).write_text(
        "// Type = TargetType.Game;\nType = TargetType.Editor;", encoding="utf-8")
    return file


class ProjectActionTests(unittest.TestCase):
    def wait_dialog(self, dialog):
        deadline = time.monotonic() + 10
        while (dialog.process.state() != QProcess.ProcessState.NotRunning
               or dialog.maintenance.state() != QProcess.ProcessState.NotRunning) and time.monotonic() < deadline:
            QTest.qWait(25)
        app.processEvents()
        self.assertEqual(dialog.process.state(), QProcess.ProcessState.NotRunning)

    def test_right_click_uses_clicked_row_menu_order_and_double_click_stays_folder(self):
        with TemporaryDirectory() as temp:
            base = Path(temp)
            paths = [project_file(base, name) for name in ("A", "B")]
            page = ProjectPage(PluginContext(ROOT), base / "projects.json", auto_scan=False)
            self.addCleanup(page.shutdown)
            page.detected = {path_key(p): dict(inspect_project(p), source="测试") for p in paths}
            page.render()
            page.show()
            app.processEvents()
            page.table.selectRow(0)
            pos = page.table.visualItemRect(page.table.item(1, 0)).center()
            menu = page.create_context_menu(pos)
            self.assertEqual(page.table.currentRow(), 1)
            self.assertEqual([a.text() for a in menu.actions()], ["直接打开工程", "编译工程", "打开目录", "移除"])
            selected = page.project_path()
            with patch("plugins.project_manager.QDesktopServices.openUrl", return_value=True) as opened:
                menu.actions()[0].trigger()
                self.assertEqual(Path(opened.call_args.args[0].toLocalFile()), selected)
                menu.actions()[2].trigger()
                self.assertEqual(Path(opened.call_args.args[0].toLocalFile()), selected.parent)
                page.table.cellDoubleClicked.emit(1, 0)
                self.assertEqual(Path(opened.call_args.args[0].toLocalFile()), selected.parent)
            menu.actions()[1].trigger()
            self.assertIn(path_key(selected), page.build_dialogs)
            dialog = page.build_dialogs[path_key(selected)]
            self.assertEqual(dialog.project, str(selected))
            dialog.reject()
            app.processEvents()
            self.assertFalse(page.build_dialogs)
            menu.actions()[3].trigger()
            self.assertIn(path_key(selected), page.hidden)
            self.assertTrue(selected.is_file())
            self.assertIsNone(page.create_context_menu(QPoint(-1, -1)))
            menu.deleteLater()
            page.close()

    def test_editor_target_rejects_blueprint_and_ambiguous(self):
        with TemporaryDirectory() as temp:
            file = project_file(Path(temp))
            project = inspect_project(file)
            self.assertEqual(editor_target(project), "ProbeEditor")
            other = file.parent / "Source/OtherEditor.Target.cs"
            other.write_text("Type = TargetType.Editor;", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "多个"):
                editor_target(project)
            self.assertEqual(editor_target(project, "OtherEditor"), "OtherEditor")
            with self.assertRaisesRegex(ValueError, "不存在"):
                editor_target(project, "Nonexistent")
            for target in file.parent.glob("Source/*.Target.cs"):
                target.unlink()
            with self.assertRaisesRegex(ValueError, "纯蓝图"):
                editor_target(project)

    def test_engine_ambiguity_does_not_fall_back_to_wrong_version(self):
        with TemporaryDirectory() as temp:
            file = project_file(Path(temp))
            project = inspect_project(file)
            with patch("plugins.project_manager.build.registered_engine", return_value=None), \
                    patch("plugins.project_manager.build.scan_engines", return_value={"engines": [
                        dict(path="C:/EngineA", version="5.4.4"), dict(path="C:/EngineB", version="5.4.4"),
                        dict(path="C:/EngineC", version="5.7.4")]}):
                with self.assertRaisesRegex(ValueError, "2 个引擎"):
                    resolve_engine(project, storage=Path(temp) / "no.json")

    def test_build_success_failure_command_and_log_with_real_subprocess(self):
        with TemporaryDirectory() as temp:
            base = Path(temp)
            file = project_file(base)
            engine = base / "engine space"
            (engine / "Engine/Build").mkdir(parents=True)
            (engine / "Engine/Build/Build.version").write_text('{"MajorVersion":5,"MinorVersion":4,"PatchVersion":4}')
            toolchain = dict(compiler="VisualStudio2022", version="14.38.33145", policy=dict(source="test"))
            for code in (0, 7):
                output = base / str(code)
                with ExitStack() as stack:
                    stack.enter_context(patch("plugins.project_manager.build.resolve_engine", return_value=dict(path=str(engine))))
                    stack.enter_context(patch("plugins.project_manager.build.select_toolchain", return_value=toolchain))
                    stack.enter_context(patch("plugins.project_manager.build.ubt_command", return_value=[
                        sys.executable, "-c", f'import sys; print("probe build"); sys.exit({code})']))
                    if code:
                        with self.assertRaisesRegex(RuntimeError, "退出码 7"):
                            build_project(str(file), "", "", output, lambda *a, **kw: None)
                    else:
                        build_project(str(file), "", "", output, lambda *a, **kw: None)
                record = json.loads((output / "build.json").read_text(encoding="utf-8"))
                self.assertEqual(record["status"], "succeeded" if not code else "failed")
                self.assertEqual(record["exit_code"], code)
                self.assertIn("-Project=" + str(file.resolve()), record["command"])
                self.assertIn("-CompilerVersion=14.38.33145", record["command"])
                self.assertIn("-ToolchainVersion=14.38.33145", record["command"])
                self.assertIn("probe build", (output / "build.log").read_text(encoding="utf-8"))
            self.assertEqual(json.loads(file.read_text())["EngineAssociation"], "5.4")

    def test_worker_failure_retry_and_close_cancels(self):
        with TemporaryDirectory() as temp:
            dialog = ProjectBuildDialog(str(Path(temp) / "missing.uproject"), Path(temp) / "logs")
            dialog.show()
            dialog.start_button.click()
            self.wait_dialog(dialog)
            self.assertIn("退出码 1", dialog.state.text())
            self.assertIn("工程文件不存在", dialog.log.toPlainText())
            self.assertTrue(dialog.start_button.isEnabled())
            self.assertTrue((dialog.output / "worker.log").is_file())
            dialog.start_button.click()
            self.wait_dialog(dialog)
            self.assertTrue(dialog.start_button.isEnabled())
            dialog.process.start(sys.executable, ["-c", "import time; time.sleep(60)"])
            self.assertTrue(dialog.process.waitForStarted(3000))
            dialog.reject()
            self.assertEqual(dialog.process.state(), QProcess.ProcessState.NotRunning)
            self.assertTrue(dialog.cancelled)

    def test_menu_and_build_dialog_in_real_shell(self):
        window = LauncherWindow(ROOT)
        self.addCleanup(window.close)
        window.show()
        app.processEvents()
        plugin = next(p for p in window.manager.loaded if p.info.id == "project.manager")
        page = plugin.widget
        deadline = time.monotonic() + 35
        while not page.scan_button.isEnabled() and time.monotonic() < deadline:
            QTest.qWait(25)
        window.menu.setCurrentRow(window.manager.loaded.index(plugin))
        app.processEvents()
        menu = page.create_context_menu(page.table.visualItemRect(page.table.item(0, 0)).center())
        menu.popup(page.table.viewport().mapToGlobal(QPoint(120, 50)))
        app.processEvents()
        self.assertTrue(menu.grab().save(str(ROOT / "logs/project-context-menu.png")))
        menu.hide()
        page.compile_project()
        dialog = next(iter(page.build_dialogs.values()))
        app.processEvents()
        self.wait_dialog(dialog)
        self.assertTrue(dialog.grab().save(str(ROOT / "logs/project-build-dialog.png")))
        window.close()
        self.assertFalse(page.build_dialogs)
        menu.deleteLater()


if __name__ == "__main__":
    unittest.main()
