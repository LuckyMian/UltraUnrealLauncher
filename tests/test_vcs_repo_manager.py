"""版本控制插件「SVN 仓库管理」选项卡与多配置 JSON 持久化测试。"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QHeaderView

from launcher.plugin_api import PluginContext
from plugins.vcs_manager import VcsCheckerService, VcsSettingsPage
from plugins.vcs_manager.repo_store import (
    SvnRepoStore,
    export_profile_file,
    import_profile_file,
    scan_svn_subdirectories,
)
from plugins.vcs_manager.runner import CommandResult

ROOT = Path(__file__).resolve().parents[1]
app = QApplication.instance() or QApplication([])


class _FakeRunner:
    """用于测试一键检查状态机的同步伪命令执行器。"""

    def __init__(self, responses: dict[str, CommandResult]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, list[str]]] = []
        self._running = False

    def is_running(self) -> bool:
        return self._running

    def run(self, program: str, args: list[str], callback, **_kwargs) -> None:
        self.calls.append((program, list(args)))
        cmd_key = args[0] if args else ""
        if cmd_key == "propget" and len(args) >= 2:
            cmd_key = f"propget:{args[1]}"
        result = self.responses.get(
            cmd_key,
            CommandResult(exit_code=0, stdout="", stderr="", stdout_bytes=b"", stderr_bytes=b""),
        )
        callback(result)

    def cancel(self) -> None:
        self._running = False

    def shutdown(self) -> None:
        self._running = False


class _StubService(VcsCheckerService):
    def __init__(self, context: PluginContext) -> None:
        super().__init__(context)
        self.opened_calls: list[tuple[str, str, bool]] = []

    def ensure_svn_cli(self, *, tortoise_without_cli: bool = False, parent=None) -> str:
        return "svn"

    def open_repo_checker(
        self,
        target_path: str,
        display_name: str = "",
        *,
        allow_parent_search: bool = True,
        parent=None,
    ):
        self.opened_calls.append((target_path, display_name, allow_parent_search))
        return None


class SvnRepoStoreTests(unittest.TestCase):
    def test_store_remembers_last_profile_and_deduplicates_paths(self):
        with TemporaryDirectory() as tmp:
            storage = Path(tmp) / "vcs_svn_repos.json"
            store = SvnRepoStore(storage)
            prof_a = store.upsert_profile(
                {
                    "name": "配置A",
                    "repos": [
                        {"name": "Plug1", "path": r"D:\UE\Engine\Plugins\Plug1", "enabled": True},
                        {"name": "Plug1Dup", "path": r"d:/UE/Engine/Plugins/Plug1/", "enabled": True},
                    ],
                },
                set_last=True,
            )
            self.assertEqual(len(prof_a["repos"]), 1)

            prof_b = store.upsert_profile(
                {
                    "name": "配置B",
                    "repos": [{"name": "Plug2", "path": r"D:\UE\Engine\Plugins\Plug2", "enabled": True}],
                },
                set_last=False,
            )
            # 此时 last 仍是 A
            self.assertEqual(store.resolve_initial_profile_id(), prof_a["id"])

            # 切换到 B 后立即落盘，重新加载仍默认 B（不回到第一个配置 A）
            store.set_last_profile(prof_b["id"])
            reloaded = SvnRepoStore(storage)
            self.assertFalse(reloaded.storage_error)
            self.assertEqual(reloaded.resolve_initial_profile_id(), prof_b["id"])

            # 删除 B 后自动回退到 A
            reloaded.delete_profile(prof_b["id"])
            reloaded2 = SvnRepoStore(storage)
            self.assertEqual(reloaded2.resolve_initial_profile_id(), prof_a["id"])

    def test_export_import_json_and_bom_rejection(self):
        with TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "engine_plugins.svn_repos.json"
            export_profile_file(
                out_file,
                {
                    "name": "UE5.7 插件集",
                    "repos": [{"name": "Foo", "path": r"D:\Plugins\Foo", "enabled": True, "note": "核心"}],
                },
            )
            imported = import_profile_file(out_file)
            self.assertEqual(imported["name"], "UE5.7 插件集")
            self.assertEqual(len(imported["repos"]), 1)
            self.assertEqual(imported["repos"][0]["note"], "核心")

            # 拒绝 UTF-8 BOM
            bom_file = Path(tmp) / "bom.json"
            bom_file.write_bytes(b"\xef\xbb\xbf" + out_file.read_bytes())
            with self.assertRaises(ValueError):
                import_profile_file(bom_file)

    def test_damaged_store_is_preserved_not_overwritten(self):
        with TemporaryDirectory() as tmp:
            storage = Path(tmp) / "broken.json"
            storage.write_text("{not valid json", encoding="utf-8")
            store = SvnRepoStore(storage)
            self.assertTrue(store.storage_error)
            with self.assertRaises(ValueError):
                store.save()
            self.assertEqual(storage.read_text(encoding="utf-8"), "{not valid json")

    def test_scan_svn_subdirectories(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "Plugins"
            (root / "PlugA" / ".svn").mkdir(parents=True)
            (root / "PlugA" / "Nested" / ".svn").mkdir(parents=True)  # 已在 PlugA 内，不应重复扫出
            (root / "Marketplace" / "PlugB" / ".svn").mkdir(parents=True)
            (root / "PlainFolder").mkdir(parents=True)
            (root / "Intermediate" / "ShouldSkip" / ".svn").mkdir(parents=True)

            found = scan_svn_subdirectories(root, max_depth=2)
            names = [item["name"] for item in found]
            self.assertEqual(names, ["PlugA", "PlugB"])


class SvnRepoManagerGuiTests(unittest.TestCase):
    def test_tabs_layout_and_last_profile_persistence_across_reopen(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            storage = base / "vcs_svn_repos.json"
            repo1 = base / "PlugOne"
            repo2 = base / "PlugTwo"
            (repo1 / ".svn").mkdir(parents=True)
            (repo2 / ".svn").mkdir(parents=True)

            ctx = PluginContext(ROOT)
            svc = _StubService(ctx)
            page1 = VcsSettingsPage(ctx, svc, repo_store=SvnRepoStore(storage))
            self.addCleanup(page1.shutdown)

            # 1) 验证两个选项卡及顺序
            self.assertEqual(page1.tabs.count(), 2)
            self.assertEqual(page1.tabs.tabText(0), "仓库管理")
            self.assertEqual(page1.tabs.tabText(1), "环境设置")

            tab1 = page1.repo_manager_tab
            # 表格支持拖动列宽
            hdr = tab1.table.horizontalHeader()
            self.assertEqual(hdr.sectionResizeMode(0), QHeaderView.ResizeMode.Interactive)
            self.assertFalse(hdr.stretchLastSection())
            tab1.table.setColumnWidth(1, 245)

            # 创建并保存配置 A
            tab1.new_profile()
            tab1.profile_name_edit.setText("配置A")
            tab1.add_directory_path(repo1, interactive=False)
            self.assertTrue(tab1.save_profile())

            # 创建并保存配置 B
            tab1.new_profile()
            tab1.profile_name_edit.setText("配置B")
            tab1.add_directory_path(repo2, interactive=False)
            self.assertTrue(tab1.save_profile())

            # 切换回配置 A，再切换到配置 B（模拟直接下拉切换后关闭，不点保存）
            idx_a = tab1.profile_combo.findText("配置A")
            idx_b = tab1.profile_combo.findText("配置B")
            self.assertGreater(idx_a, 0)
            self.assertGreater(idx_b, 0)
            tab1.profile_combo.setCurrentIndex(idx_a)
            tab1.profile_combo.setCurrentIndex(idx_b)
            # 切换配置后用户拖动的列宽保持不变
            self.assertEqual(tab1.table.columnWidth(1), 245)
            page1.shutdown()

            # 2) 重新打开页面：默认应停留在上次关闭时的「配置B」，而不是回到第一个「配置A」
            page2 = VcsSettingsPage(ctx, svc, repo_store=SvnRepoStore(storage))
            self.addCleanup(page2.shutdown)
            tab2 = page2.repo_manager_tab
            self.assertEqual(tab2.profile_combo.currentText(), "配置B")
            self.assertEqual(len(tab2.rows), 1)
            self.assertEqual(Path(tab2.rows[0].path).resolve(), repo2.resolve())

            # 3) 从外部 JSON 读取配置 C 后重启，默认应保持为「配置C」
            ext_json = base / "shared_c.svn_repos.json"
            export_profile_file(
                ext_json,
                {"name": "配置C", "repos": [{"name": "PlugOne", "path": str(repo1), "enabled": True}]},
            )
            self.assertTrue(tab2.import_profile_from_path(ext_json))
            self.assertEqual(tab2.profile_combo.currentText(), "配置C")
            page2.shutdown()

            page3 = VcsSettingsPage(ctx, svc, repo_store=SvnRepoStore(storage))
            self.addCleanup(page3.shutdown)
            self.assertEqual(page3.repo_manager_tab.profile_combo.currentText(), "配置C")

    def test_one_click_check_status_and_open_single_repo_panel(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            storage = base / "vcs_svn_repos.json"
            repo = base / "EnginePlug"
            (repo / ".svn").mkdir(parents=True)

            ctx = PluginContext(ROOT)
            svc = _StubService(ctx)
            page = VcsSettingsPage(ctx, svc, repo_store=SvnRepoStore(storage))
            self.addCleanup(page.shutdown)
            tab = page.repo_manager_tab

            tab.profile_name_edit.setText("测试配置")
            tab.add_directory_path(repo, interactive=False)
            tab.save_profile()

            status_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<status>
  <target path="{repo}">
    <entry path="{repo / 'Source' / 'A.cpp'}">
      <wc-status item="modified" props="none" revision="10"/>
    </entry>
    <entry path="{repo / 'NewFile.txt'}">
      <wc-status item="unversioned" props="none"/>
    </entry>
    <entry path="{repo / 'Content' / 'Map.umap'}">
      <wc-status item="normal" props="none" revision="10"/>
      <repos-status item="modified" props="none"><commit revision="11"/></repos-status>
    </entry>
  </target>
</status>"""
            fake_runner = _FakeRunner(
                {
                    "status": CommandResult(0, status_xml, "", status_xml.encode("utf-8"), b""),
                    "propget:svn:global-ignores": CommandResult(
                        0,
                        "Binaries\nDerivedDataCache\nIntermediate\nSaved\n.vs\n.vsconfig\n*.sln\n",
                        "",
                        b"",
                        b"",
                    ),
                    "propget:svn:ignore": CommandResult(0, "", "", b"", b""),
                }
            )
            tab.runner = fake_runner

            tab.start_check_status()
            self.assertEqual(tab.rows[0].local_count, 2)
            self.assertEqual(tab.rows[0].remote_count, 1)
            self.assertEqual(tab.table.item(0, 2).text(), "SVN")
            self.assertEqual(tab.table.item(0, 4).text(), "2 项待提交")
            self.assertEqual(tab.table.item(0, 5).text(), "1 项待更新")
            self.assertIn("2 项待提交", tab.table.item(0, 3).text())
            self.assertIn("1 项待更新", tab.table.item(0, 3).text())

            # 双击行（非第0列）打开独立 SVN 管理面板
            tab._on_table_double_clicked(0, 1)
            self.assertEqual(len(svc.opened_calls), 1)
            self.assertEqual(Path(svc.opened_calls[0][0]).resolve(), repo.resolve())
            self.assertEqual(svc.opened_calls[0][1], "EnginePlug")
            self.assertFalse(svc.opened_calls[0][2])

            # 右键菜单检查
            tab.show()
            app.processEvents()
            rect = tab.table.visualRect(tab.table.model().index(0, 1))
            menu = tab.create_context_menu(rect.center() if rect.isValid() else QPoint(5, 5))
            self.assertIsNotNone(menu)
            labels = [act.text() for act in menu.actions() if not act.isSeparator()]
            self.assertIn("管理此仓库（打开独立面板）…", labels)
            self.assertIn("仅检查此仓库状态", labels)
            self.assertIn("同步此仓库（拉取远端）", labels)
            menu.deleteLater()


if __name__ == "__main__":
    unittest.main()
