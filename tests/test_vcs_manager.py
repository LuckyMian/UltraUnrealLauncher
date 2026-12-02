"""版本控制检查插件（vcs_manager）单元测试与 GUI 集成测试。"""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QHeaderView

from launcher.plugin_api import PluginContext
from launcher.window import LauncherWindow
from plugins.engine_manager.plugin_dialog import EnginePluginsDialog
from plugins.project_manager import ProjectPage
from plugins.vcs_manager.batch_plugins_dialog import BatchPluginsVcsDialog
from plugins.vcs_manager.commit_dialog import CommitConfirmDialog
from plugins.vcs_manager.conflict_dialog import ConflictItem, ConflictResolveDialog
from plugins.vcs_manager.detector import detect_repo
from plugins.vcs_manager.ignore_rules import (
    build_ignore_bat_command,
    parse_ignore_rules,
    resolve_ignore_bat_path,
)
from plugins.vcs_manager.svn_client import (
    SvnStatusEntry,
    needs_cleanup_from_error,
    parse_svn_info_xml,
    parse_svn_log_xml,
    parse_svn_status_xml,
)
from plugins.vcs_manager.svn_panel import SvnRepoDialog

ROOT = Path(__file__).resolve().parents[1]
app = QApplication.instance() or QApplication([])


class VcsManagerCoreTests(unittest.TestCase):
    def test_detect_repo_svn_git_none_and_parent_boundary(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 无版本控制
            plain = base / "PlainProj"
            plain.mkdir()
            res_none = detect_repo(plain, allow_parent_search=True)
            self.assertEqual(res_none.vcs_type, "none")

            # SVN 根目录与子目录
            svn_root = base / "SvnRepo"
            (svn_root / ".svn").mkdir(parents=True)
            sub = svn_root / "SubProject"
            sub.mkdir()
            res_svn = detect_repo(sub, allow_parent_search=True)
            self.assertEqual(res_svn.vcs_type, "svn")
            self.assertEqual(Path(res_svn.root_path).resolve(), svn_root.resolve())

            # 禁止向上查找时（插件边界保护），子目录不应误判为父目录的 SVN
            res_no_parent = detect_repo(sub, allow_parent_search=False)
            self.assertEqual(res_no_parent.vcs_type, "none")

            # Git 仓库
            git_root = base / "GitRepo"
            (git_root / ".git").mkdir(parents=True)
            res_git = detect_repo(git_root, allow_parent_search=True)
            self.assertEqual(res_git.vcs_type, "git")
            self.assertEqual(Path(res_git.root_path).resolve(), git_root.resolve())

    def test_svn_xml_parsers(self):
        info_xml = """<?xml version="1.0" encoding="UTF-8"?>
<info>
  <entry kind="dir" path="D:/Demo" revision="42">
    <url>https://svn.example.com/demo/trunk</url>
    <repository><root>https://svn.example.com/demo</root></repository>
    <wc-info><wcroot-abspath>D:/Demo</wcroot-abspath></wc-info>
    <commit revision="41">
      <author>alice</author>
      <date>2026-05-01T04:00:00.123456Z</date>
    </commit>
  </entry>
</info>"""
        info = parse_svn_info_xml(info_xml)
        self.assertEqual(info.revision, "42")
        self.assertEqual(info.url, "https://svn.example.com/demo/trunk")
        self.assertEqual(info.last_changed_author, "alice")
        self.assertEqual(info.last_changed_date, "2026-05-01 12:00:00")

        status_xml = """<?xml version="1.0" encoding="UTF-8"?>
<status>
  <target path="D:/Demo">
    <entry path="D:/Demo">
      <wc-status item="normal" props="modified" wc-locked="true" revision="42"/>
    </entry>
    <entry path="D:/Demo/Content/Hero.uasset">
      <wc-status item="conflicted" props="none" revision="42"/>
      <repos-status item="modified" props="none"><commit revision="43"/></repos-status>
    </entry>
    <entry path="D:/Demo/Source/Test.cpp">
      <wc-status item="modified" props="none" revision="42"/>
    </entry>
    <entry path="D:/Demo/TempNote.txt">
      <wc-status item="unversioned" props="none"/>
    </entry>
  </target>
</status>"""
        summary = parse_svn_status_xml(status_xml, "D:/Demo")
        self.assertTrue(summary.locked)
        self.assertEqual(len(summary.conflicts), 1)
        self.assertEqual(len(summary.unversioned), 1)
        self.assertTrue(summary.has_remote_updates)
        self.assertTrue(summary.has_local_changes)

        log_xml = """<?xml version="1.0" encoding="UTF-8"?>
<log>
  <logentry revision="43">
    <author>bob</author>
    <date>2026-05-02T01:30:00.000000Z</date>
    <paths><path action="M">/trunk/Content/Hero.uasset</path></paths>
    <msg>修复角色材质</msg>
  </logentry>
</log>"""
        logs = parse_svn_log_xml(log_xml)
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0].revision, "43")
        self.assertEqual(logs[0].date_beijing, "2026-05-02 09:30:00")
        self.assertEqual(logs[0].changed_paths, (("M", "/trunk/Content/Hero.uasset"),))

        self.assertTrue(needs_cleanup_from_error("svn: E155004: Working copy 'D:/Demo' locked."))
        self.assertFalse(needs_cleanup_from_error("svn: E170001: Authentication failed"))

    def test_ignore_rules_parsing_and_bat_command(self):
        empty = parse_ignore_rules("")
        self.assertEqual(empty.status, "empty")

        partial = parse_ignore_rules("Binaries\nIntermediate\n")
        self.assertEqual(partial.status, "incomplete")
        self.assertIn("Saved", partial.missing_standard)

        full = parse_ignore_rules("Binaries\nDerivedDataCache\nIntermediate\nSaved\n.vs\n.vsconfig\n*.sln\n")
        self.assertEqual(full.status, "ok")
        self.assertEqual(full.missing_standard, ())

        bat = resolve_ignore_bat_path(ROOT)
        self.assertIsNotNone(bat)
        prog, args = build_ignore_bat_command(bat, r"D:\WC", mode="fix")
        self.assertEqual(prog, "cmd.exe")
        self.assertIn("/fix", args)
        self.assertIn("/path", args)


class VcsManagerGuiTests(unittest.TestCase):
    def test_project_context_menu_registration_and_degradation(self):
        # 1) 完整主窗口（含 vcs.manager）：工程右键菜单包含「检查项目…」
        window = LauncherWindow(ROOT)
        self.addCleanup(window.close)
        self.assertTrue(window.context.has_service("vcs.checker"))
        project_plugin = next(p for p in window.manager.loaded if p.info.id == "project.manager")
        page: ProjectPage = project_plugin.widget
        with TemporaryDirectory() as tmp:
            uproj = Path(tmp) / "Demo.uproject"
            uproj.write_text("{}", encoding="utf-8")
            page.detected = {
                str(uproj).lower(): {
                    "path": str(uproj),
                    "name": "Demo",
                    "version": "5.7",
                    "source": "测试",
                    "recent": "",
                }
            }
            page.render()
            rect = page.table.visualRect(page.table.model().index(0, 0))
            menu = page.create_context_menu(rect.center())
            self.assertIsNotNone(menu)
            labels = [act.text() for act in menu.actions() if not act.isSeparator()]
            self.assertIn("检查项目…", labels)
            menu.deleteLater()

        # 2) 无 vcs.manager 注册时：工程右键菜单与引擎插件弹窗优雅降级，不报错、不显示对应入口
        bare_ctx = PluginContext(ROOT)
        with TemporaryDirectory() as tmp:
            bare_page = ProjectPage(bare_ctx, storage=Path(tmp) / "p.json", auto_scan=False)
            self.addCleanup(bare_page.shutdown)
            uproj = Path(tmp) / "Demo2.uproject"
            uproj.write_text("{}", encoding="utf-8")
            bare_page.detected = {
                str(uproj).lower(): {
                    "path": str(uproj),
                    "name": "Demo2",
                    "version": "5.7",
                    "source": "测试",
                    "recent": "",
                }
            }
            bare_page.render()
            rect = bare_page.table.visualRect(bare_page.table.model().index(0, 0))
            menu = bare_page.create_context_menu(rect.center())
            labels = [act.text() for act in menu.actions() if not act.isSeparator()]
            self.assertNotIn("检查项目…", labels)
            menu.deleteLater()

            eng_dlg = EnginePluginsDialog(tmp, "5.7", project_root=ROOT, context=bare_ctx)
            self.addCleanup(eng_dlg.close)
            self.assertIsNone(eng_dlg.vcs_check_button)

            # 有 vcs.checker 服务时，引擎插件弹窗显示「检查插件状态…」按钮
            eng_dlg_with_vcs = EnginePluginsDialog(tmp, "5.7", project_root=ROOT, context=window.context)
            self.addCleanup(eng_dlg_with_vcs.close)
            self.assertIsNotNone(eng_dlg_with_vcs.vcs_check_button)
            self.assertEqual(eng_dlg_with_vcs.vcs_check_button.text(), "检查插件状态…")

    def test_dialogs_interactive_headers_and_conflict_context_menu(self):
        entry = SvnStatusEntry(
            path="Content/Hero.uasset",
            full_path=str(ROOT / "README.md"),
            item_status="conflicted",
            conflicted=True,
            conflict_types=("内容冲突",),
        )

        # SvnRepoDialog
        svn_dlg = SvnRepoDialog(str(ROOT), "Demo", "svn", project_root=ROOT, auto_load=False)
        self.addCleanup(svn_dlg.close)
        hdr = svn_dlg.table.horizontalHeader()
        self.assertEqual(hdr.sectionResizeMode(0), QHeaderView.ResizeMode.Interactive)
        self.assertFalse(hdr.stretchLastSection())

        # CommitConfirmDialog
        commit_dlg = CommitConfirmDialog("Demo", [entry])
        self.addCleanup(commit_dlg.close)
        self.assertEqual(commit_dlg.table.horizontalHeader().sectionResizeMode(0), QHeaderView.ResizeMode.Interactive)
        self.assertFalse(commit_dlg.table.horizontalHeader().stretchLastSection())

        # ConflictResolveDialog + 右键菜单项检查
        conflict_dlg = ConflictResolveDialog("svn", [ConflictItem("Demo", str(ROOT), entry)], show_repo_column=True)
        self.addCleanup(conflict_dlg.close)
        self.assertEqual(conflict_dlg.table.horizontalHeader().sectionResizeMode(0), QHeaderView.ResizeMode.Interactive)
        self.assertFalse(conflict_dlg.table.horizontalHeader().stretchLastSection())
        conflict_dlg.show()
        app.processEvents()
        rect = conflict_dlg.table.visualRect(conflict_dlg.table.model().index(0, 0))
        menu = conflict_dlg.create_context_menu(rect.center() if rect.isValid() else QPoint(5, 5))
        self.assertIsNotNone(menu)
        labels = [act.text() for act in menu.actions() if not act.isSeparator()]
        self.assertIn("使用远端版本（Theirs）", labels)
        self.assertIn("使用本地版本（Mine）", labels)
        self.assertIn("查看提交日志（Log）…", labels)
        self.assertIn("导出文件（本地版本）…", labels)
        self.assertIn("导出文件（远端 HEAD 版本）…", labels)
        menu.deleteLater()

        # BatchPluginsVcsDialog
        batch_dlg = BatchPluginsVcsDialog(
            [{"id": "MyPlug", "name": "MyPlug", "path": str(ROOT)}],
            "UE 5.7",
            ensure_svn_cli=lambda **_: "svn",
            open_single_panel=lambda *a, **kw: None,
            project_root=ROOT,
            auto_probe=False,
        )
        self.addCleanup(batch_dlg.close)
        self.assertEqual(batch_dlg.table.horizontalHeader().sectionResizeMode(0), QHeaderView.ResizeMode.Interactive)
        self.assertFalse(batch_dlg.table.horizontalHeader().stretchLastSection())


if __name__ == "__main__":
    unittest.main()
