"""工程发现及跨刷新、重启的添加/移除交互。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QProcess
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QHeaderView
from launcher.plugin_api import PluginContext
from launcher.window import LauncherWindow
from plugins.project_manager import ProjectPage, format_recent_time
from plugins.project_manager.discovery import inspect_project, path_key, scan_projects

ROOT = Path(__file__).resolve().parents[1]
app = QApplication.instance() or QApplication([])


def make_project(folder, name="测试工程", association="5.7"):
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / (name + ".uproject")
    file.write_text(json.dumps(dict(FileVersion=3, EngineAssociation=association)), encoding="utf-8-sig")
    return file


class ProjectTests(unittest.TestCase):
    def test_recent_time_is_beijing_including_day_and_year_rollover(self):
        self.assertEqual(format_recent_time("2026.11.14-10.16.02"), "2026-11-14 18:16")
        self.assertEqual(format_recent_time("2026.12.31-20.30.00"), "2027-01-01 04:30")
        self.assertEqual(format_recent_time(""), "—")
        self.assertEqual(format_recent_time("invalid"), "invalid")
        with TemporaryDirectory() as temporary:
            page = ProjectPage(PluginContext(ROOT), Path(temporary) / "projects.json", auto_scan=False)
            self.addCleanup(page.shutdown)
            page.detected = {"example": dict(path=str(Path(temporary) / "Example.uproject"), name="Example",
                                             version="5.4", source="最近打开", recent="2026.11.14-10.16.02")}
            page.render()
            self.assertEqual(page.table.item(0, 2).text(), "2026-11-14 18:16")
            self.assertIn("北京时间", page.table.horizontalHeaderItem(2).text())

    def wait_page(self, page):
        deadline = time.monotonic() + 35
        while not page.scan_button.isEnabled() and time.monotonic() < deadline:
            QTest.qWait(25)
        self.assertTrue(page.scan_button.isEnabled(), page.state.text())
        self.assertEqual(page.process.state(), QProcess.ProcessState.NotRunning)

    def test_configs_directory_dedup_recent_formats_and_missing(self):
        with TemporaryDirectory() as temp:
            base = Path(temp)
            root = base / "工程目录"
            project = make_project(root / "one")
            extra = make_project(root / "two", "额外工程", "{custom-guid}")
            old = base / "local/UnrealEngine/4.27/Saved/Config/Windows/EditorSettings.ini"
            old.parent.mkdir(parents=True)
            old.write_text(f'[/Script/UnrealEd.EditorSettings]\nCreatedProjectPaths={root}\n'
                           f'RecentlyOpenedProjectFiles={project}\n', encoding="utf-8")
            newer = base / "local/UnrealEngine/5.7/Saved/Config/WindowsEditor/EditorSettings.ini"
            newer.parent.mkdir(parents=True)
            missing = base / "gone/gone.uproject"
            newer.write_text('[/Script/UnrealEd.EditorSettings]\n'
                             f'RecentlyOpenedProjectFiles=(ProjectName="{project.as_posix()}",LastOpenTime=2026.11.14-10.20.30)\n'
                             f'RecentlyOpenedProjectFiles=(ProjectName="{missing.as_posix()}",LastOpenTime=2026.01.01-00.00.00)\n', encoding="utf-16")
            epic_project = make_project(base / "EpicRoot/epic", "Epic工程")
            epic = base / "local/EpicGamesLauncher/Saved/Config/Windows/GameUserSettings.ini"
            epic.parent.mkdir(parents=True)
            epic.write_text(f'[Launcher]\nCreatedProjectPaths={epic_project.parent.parent}\n', encoding="utf-8")
            # 默认 Documents 路径也参与发现；深层目录不做无限递归。
            default = make_project(base / "docs/Unreal Projects/default", "默认工程")
            make_project(root / "nested/deep", "不应递归")
            result = scan_projects([dict(path=str(project), added="2026-11-14")], base / "local", base / "docs")
            rows = {path_key(r["path"]): r for r in result["projects"]}
            self.assertEqual(len(rows), 5)
            self.assertFalse(result["errors"])
            self.assertEqual(rows[path_key(project)]["recent"], "2026.11.14-10.20.30")
            self.assertIn("手动添加", rows[path_key(project)]["source"])
            self.assertEqual(rows[path_key(extra)]["version"], "自定义引擎")
            self.assertTrue(rows[path_key(missing)]["warning"])
            self.assertIn(path_key(epic_project), rows)
            self.assertIn(path_key(default), rows)
            with self.assertRaises(ValueError):
                inspect_project(base)
            project.write_text("[]", encoding="utf-8")
            with self.assertRaises(ValueError):
                inspect_project(project)

    def test_add_remove_restore_restart_and_widths(self):
        with TemporaryDirectory() as temp:
            base = Path(temp)
            project = make_project(base / "project")
            storage = base / "settings/projects.json"
            page = ProjectPage(PluginContext(ROOT), storage, auto_scan=False)
            self.addCleanup(page.shutdown)
            page.path_input.setText(str(base))
            page.add_button.click()
            self.wait_page(page)
            self.assertIn("退出码 1", page.state.text())
            page.path_input.setText(str(project.parent))
            page.add_button.click()
            self.wait_page(page)
            self.assertEqual(page.table.rowCount(), 1)
            page.table.setColumnWidth(3, 610)
            page.path_input.setText(str(project))
            page.add_button.click()
            self.wait_page(page)
            self.assertEqual(len(page.manual), 1)
            self.assertEqual(page.table.columnWidth(3), 610)
            self.assertEqual(page.table.horizontalHeader().sectionResizeMode(3), QHeaderView.ResizeMode.Interactive)
            page.search.setText("not found")
            self.assertEqual(page.table.rowCount(), 0)
            page.search.clear()
            page.table.selectRow(0)
            with patch("plugins.project_manager.QDesktopServices.openUrl", return_value=True) as opened:
                page.folder_button.click()
                self.assertEqual(opened.call_args.args[0].toLocalFile(), project.parent.resolve().as_posix())
            page.remove_button.click()
            self.assertEqual(page.table.rowCount(), 0)
            self.assertTrue(project.is_file())
            page.scan()
            self.wait_page(page)
            self.assertNotIn(path_key(project), [page.table.item(i, 0).data(256) for i in range(page.table.rowCount())])
            reopened = ProjectPage(PluginContext(ROOT), storage, auto_scan=False)
            self.addCleanup(reopened.shutdown)
            self.assertIn(path_key(project), reopened.hidden)
            self.assertEqual(reopened.table.rowCount(), 0)
            reopened.restore_button.click()
            self.wait_page(reopened)
            self.assertNotIn(path_key(project), reopened.hidden)
            self.assertIn(path_key(project), reopened.detected)
            # 自动发现记录也可移除，并可通过手动添加恢复。
            reopened.hidden.add(path_key(project))
            reopened.path_input.setText(str(project))
            reopened.add_path()
            self.wait_page(reopened)
            self.assertNotIn(path_key(project), reopened.hidden)

    def test_bad_storage_preserved_and_save_failure(self):
        with TemporaryDirectory() as temp:
            storage = Path(temp) / "projects.json"
            storage.write_text("damaged", encoding="utf-8")
            page = ProjectPage(PluginContext(ROOT), storage, auto_scan=False)
            self.addCleanup(page.shutdown)
            self.assertFalse(page.save({}, set()))
            self.assertEqual(storage.read_text(), "damaged")
            page.storage_error = False
            with patch.object(Path, "replace", side_effect=PermissionError("被占用")):
                self.assertFalse(page.save({}, {"example"}))
            self.assertFalse(page.hidden)

    def test_real_scan_navigation_screenshot_and_shutdown(self):
        window = LauncherWindow(ROOT)
        self.addCleanup(window.close)
        window.show()
        plugin = next(p for p in window.manager.loaded if p.info.id == "project.manager")
        page = plugin.widget
        app.processEvents()
        self.wait_page(page)
        self.assertNotIn("失败", page.state.text())
        self.assertGreater(page.table.rowCount(), 0)
        index = window.manager.loaded.index(plugin)
        window.menu.setCurrentRow(index)
        page.table.setColumnWidth(0, 240)
        window.home_button.click()
        window.menu.setCurrentRow(index)
        self.assertIs(window.pages.currentWidget(), page)
        self.assertEqual(page.table.columnWidth(0), 240)
        app.processEvents()
        (ROOT / "logs").mkdir(exist_ok=True)
        self.assertTrue(window.grab().save(str(ROOT / "logs/projects-window.png")))
        print(f"真实工程扫描：{page.state.text()}")
        page.scan()
        window.close()
        self.assertEqual(page.process.state(), QProcess.ProcessState.NotRunning)


if __name__ == "__main__":
    unittest.main()
