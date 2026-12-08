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
        self.opened_pull_only: list[bool] = []

    def ensure_svn_cli(self, *, tortoise_without_cli: bool = False, parent=None) -> str:
        return "svn"

    def open_repo_checker(
        self,
        target_path: str,
        display_name: str = "",
        *,
        allow_parent_search: bool = True,
        pull_only: bool = False,
        parent=None,
    ):
        self.opened_calls.append((target_path, display_name, allow_parent_search))
        self.opened_pull_only.append(pull_only)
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
            self.assertIn("仅拉取不提交", labels)
            menu.deleteLater()

    def test_svn_pull_only_context_menu_persistence_and_dialog_behavior(self):
        from unittest.mock import patch
        from plugins.vcs_manager import VcsProfileService
        from plugins.vcs_manager.svn_client import SvnStatusEntry, SvnStatusSummary
        from plugins.vcs_manager.svn_panel import SvnRepoDialog

        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            storage = base / "vcs_svn_repos.json"
            svn_repo = base / "ReadOnlySvnPlug"
            git_repo = base / "NormalGitPlug"
            (svn_repo / ".svn").mkdir(parents=True)
            (git_repo / ".git").mkdir(parents=True)

            ctx = PluginContext(ROOT)
            svc = _StubService(ctx)
            page = VcsSettingsPage(ctx, svc, repo_store=SvnRepoStore(storage))
            self.addCleanup(page.shutdown)
            tab = page.repo_manager_tab

            tab.profile_name_edit.setText("混管配置")
            tab.add_directory_path(svn_repo, interactive=False)
            tab.add_directory_path(git_repo, interactive=False)
            self.assertTrue(tab.save_profile())

            tab.show()
            app.processEvents()

            # 1) SVN 仓库右键菜单包含可勾选的「仅拉取不提交」，Git 仓库不包含
            rect_svn = tab.table.visualRect(tab.table.model().index(0, 1))
            menu_svn = tab.create_context_menu(rect_svn.center() if rect_svn.isValid() else QPoint(5, 5))
            self.assertIsNotNone(menu_svn)
            pull_action = next((a for a in menu_svn.actions() if a.text() == "仅拉取不提交"), None)
            self.assertIsNotNone(pull_action)
            self.assertTrue(pull_action.isCheckable())
            self.assertFalse(pull_action.isChecked())

            rect_git = tab.table.visualRect(tab.table.model().index(1, 1))
            menu_git = tab.create_context_menu(rect_git.center() if rect_git.isValid() else QPoint(5, 35))
            self.assertIsNotNone(menu_git)
            self.assertFalse(any(a.text() == "仅拉取不提交" for a in menu_git.actions()))
            menu_git.deleteLater()

            # 2) 勾选「仅拉取不提交」并验证界面显示与自动持久化
            pull_action.trigger()
            menu_svn.deleteLater()
            self.assertTrue(tab.rows[0].pull_only)
            self.assertEqual(tab.table.item(0, 2).text(), "SVN · 仅拉取")
            self.assertIn("[仅拉取]", tab.table.item(0, 3).text())

            # 双击打开独立面板时透传 pull_only=True
            tab._on_table_double_clicked(0, 1)
            self.assertTrue(svc.opened_pull_only[-1])

            # 重载存储与 JSON 导出/导入均保留 pull_only=True，历史缺省数据默认为 False
            reloaded = SvnRepoStore(storage)
            self.assertTrue(reloaded.profiles[0]["repos"][0]["pull_only"])
            self.assertFalse(reloaded.profiles[0]["repos"][1]["pull_only"])

            exp = base / "pull_only_export.json"
            export_profile_file(exp, reloaded.profiles[0])
            imp = import_profile_file(exp)
            self.assertTrue(imp["repos"][0]["pull_only"])
            self.assertFalse(imp["repos"][1]["pull_only"])

            with self.assertRaises(ValueError):
                reloaded.upsert_profile(
                    {"name": "坏配置", "repos": [{"name": "Bad", "path": str(svn_repo), "pull_only": "yes"}]}
                )

            # 3) 一键检查状态时，pull_only 仓库本地改动标注「不提交」且不计入本地不干净统计
            status_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<status>
  <target path="{svn_repo}">
    <entry path="{svn_repo / 'LocalOnly.txt'}">
      <wc-status item="modified" props="none" revision="5"/>
    </entry>
    <entry path="{svn_repo / 'Remote.uasset'}">
      <wc-status item="normal" props="none" revision="5"/>
      <repos-status item="modified" props="none"><commit revision="6"/></repos-status>
    </entry>
  </target>
</status>"""
            tab.runner = _FakeRunner(
                {
                    "status": CommandResult(0, status_xml, "", status_xml.encode("utf-8"), b""),
                    "propget:svn:global-ignores": CommandResult(0, "", "", b"", b""),
                    "propget:svn:ignore": CommandResult(0, "", "", b"", b""),
                }
            )
            tab.start_check_status(indices=[0])
            self.assertEqual(tab.table.item(0, 4).text(), "1 项改动（不提交）")
            self.assertIn("[仅拉取]", tab.table.item(0, 3).text())
            self.assertIn("本地不干净 0 个", tab.status_label.text())

            # 4) 独立 SVN 面板在 pull_only=True 时跳过提交弹窗直接拉取远端
            dlg = SvnRepoDialog(str(svn_repo), "ReadOnlySvnPlug", "svn", pull_only=True, auto_load=False)
            self.addCleanup(dlg.close)
            self.assertIn("[仅拉取不提交]", dlg.windowTitle())
            dlg.status_summary = SvnStatusSummary(
                entries=[
                    SvnStatusEntry(
                        path="LocalOnly.txt",
                        full_path=str(svn_repo / "LocalOnly.txt"),
                        item_status="modified",
                    )
                ]
            )
            update_called: list[bool] = []
            dlg._wf_run_update = lambda: update_called.append(True)
            with patch("plugins.vcs_manager.svn_panel.CommitConfirmDialog") as mock_commit_dlg:
                dlg._wf_check_local_changes()
                mock_commit_dlg.assert_not_called()
            self.assertEqual(update_called, [True])

            dlg.set_pull_only(False)
            self.assertNotIn("[仅拉取不提交]", dlg.windowTitle())

            # 5) VcsProfileService.sync_profile_repos 对 pull_only=True 的 SVN 仓库不被本地改动阻塞
            checker = VcsCheckerService(ctx)
            checker.inspect_svn_repo = lambda _p, include_remote=True: {
                "ok": True,
                "svn_exe": "svn",
                "repo_root": str(svn_repo),
                "locked": False,
                "local_changes": [{"path": "LocalOnly.txt", "full_path": str(svn_repo / "LocalOnly.txt"), "status": "modified", "label": "已修改"}],
                "remote_updates": [{"path": "Remote.uasset", "full_path": str(svn_repo / "Remote.uasset"), "status": "modified", "label": "远端修改"}],
                "conflicts": [],
                "clean": False,
                "error": "",
                "entries": [],
            }
            updated_paths: list[str] = []
            checker.update_svn_repo = lambda p: (
                updated_paths.append(p)
                or {"ok": True, "updated": True, "conflicts": [], "stdout": "", "stderr": "", "error": ""}
            )
            # 非 pull_only 应拦截为 dirty
            normal_res = checker.sync_single_repo(str(svn_repo), allow_pull=True, pull_only=False)
            self.assertEqual(normal_res["status"], "dirty")
            self.assertEqual(updated_paths, [])

            # 通过 profile 服务同步（其中 svn_repo 已设为 pull_only=True），排除 git_repo，不阻塞且执行拉取
            prof_svc = VcsProfileService(checker, storage=storage)
            sync_res = prof_svc.sync_profile_repos(
                reloaded.profiles[0]["id"],
                exclude_paths=[str(git_repo)],
                allow_pull=True,
            )
            self.assertTrue(sync_res["ok"])
            self.assertEqual(sync_res["blocked"], [])
            self.assertEqual(len(sync_res["results"]), 1)
            self.assertEqual(sync_res["results"][0]["status"], "updated")
            self.assertIn("仅拉取模式", sync_res["results"][0]["message"])
            self.assertEqual(len(updated_paths), 1)

    def test_ensure_svn_tmp_dir_recovery_and_detailed_profile_sync_error(self) -> None:
        from unittest import mock
        from plugins.vcs_manager import VcsCheckerService, VcsProfileService
        from plugins.vcs_manager.svn_client import ensure_svn_tmp_dir, needs_cleanup_from_error

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "UCS2507"
            (repo / ".svn").mkdir(parents=True)
            sub = repo / "Content" / "Main"
            sub.mkdir(parents=True)
            plain = root / "NotARepo"
            plain.mkdir()

            # 1) 缺失 .svn/tmp 时自动补建，已有时幂等返回 False，非 SVN 目录不误建
            self.assertFalse((repo / ".svn" / "tmp").exists())
            self.assertTrue(ensure_svn_tmp_dir(str(sub)))
            self.assertTrue((repo / ".svn" / "tmp").is_dir())
            self.assertFalse(ensure_svn_tmp_dir(str(repo)))
            self.assertFalse(ensure_svn_tmp_dir(str(plain)))
            self.assertFalse((plain / ".svn").exists())

            # 2) E720003 pristine install stream 错误识别为需要 cleanup 恢复
            self.assertTrue(needs_cleanup_from_error("svn: E720003: Unable to create pristine install stream"))

            # 3) update_svn_repo 遇缺失 .svn/tmp 时先补建；遇锁定/pristine 错误时自动 cleanup 并重试一次
            (repo / ".svn" / "tmp").rmdir()
            ctx = PluginContext(ROOT)
            checker = VcsCheckerService(ctx)
            checker.get_svn_executable = lambda: "svn"
            checker.inspect_svn_repo = lambda _p, include_remote=False: {"ok": True, "conflicts": []}

            call_args: list[list[str]] = []

            def fake_run(_exe, args, **_kwargs):
                call_args.append(list(args))
                if args[0] == "update" and len(call_args) == 1:
                    self.assertTrue((repo / ".svn" / "tmp").is_dir())
                    return 1, "", "svn: E720003: Unable to create pristine install stream"
                return 0, "Updated to revision 54.", ""

            with mock.patch("plugins.vcs_manager._run_cli_sync", side_effect=fake_run):
                upd = checker.update_svn_repo(str(repo))
            self.assertTrue(upd["ok"])
            self.assertEqual([a[0] for a in call_args], ["update", "cleanup", "update"])

            # 4) sync_profile_repos 阻塞时在 error 中明确携带仓库名和具体报错原因
            storage = root / "vcs_svn_repos.json"
            store = SvnRepoStore(storage)
            store.profiles = [{
                "id": "p1",
                "name": "SVN 配置 1",
                "repos": [{"name": "UCS2507", "path": str(repo), "enabled": True, "pull_only": True, "note": ""}],
            }]
            store.last_profile_id = "p1"
            store.save()

            checker.sync_single_repo = lambda *_a, **_kw: {
                "path": str(repo),
                "vcs_type": "svn",
                "status": "error",
                "message": "svn: E720003: Unable to create pristine install stream\nsvn: E720003: 系统找不到指定的路径。",
            }
            prof_svc = VcsProfileService(checker, storage=storage)
            res = prof_svc.sync_profile_repos("p1", allow_pull=True)
            self.assertFalse(res["ok"])
            self.assertEqual(len(res["blocked"]), 1)
            self.assertIn("1 个外部仓库需要处理或同步失败", res["error"])
            self.assertIn("UCS2507", res["error"])
            self.assertIn("Unable to create pristine install stream", res["error"])


if __name__ == "__main__":
    unittest.main()
