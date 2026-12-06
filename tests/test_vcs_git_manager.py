"""版本控制插件 Git 支持、SVN+Git 混管与 ue_git_ignore_v1.1.bat 自动化测试。"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QHeaderView

from launcher.plugin_api import PluginContext
from plugins.vcs_manager import VcsCheckerService, VcsSettingsPage
from plugins.vcs_manager.git_client import (
    build_git_checkout_branch_args,
    build_git_push_args,
    parse_git_branches,
    parse_git_status_porcelain_v2,
)
from plugins.vcs_manager.git_panel import GitRepoDialog
from plugins.vcs_manager.ignore_rules import (
    build_git_ignore_bat_command,
    parse_git_ignore_rules,
    resolve_git_ignore_bat_path,
)
from plugins.vcs_manager.repo_store import SvnRepoStore, scan_vcs_subdirectories
from plugins.vcs_manager.runner import CommandResult
from plugins.vcs_manager.svn_panel import SvnRepoDialog

ROOT = Path(__file__).resolve().parents[1]
app = QApplication.instance() or QApplication([])


class _MixedFakeRunner:
    """支持按 (program, subcmd) 返回模拟结果的同步执行器。"""

    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls: list[tuple[str, list[str]]] = []

    def is_running(self) -> bool:
        return False

    def run(self, program: str, args: list[str], callback, **_kwargs) -> None:
        self.calls.append((program, list(args)))
        callback(self.handler(program, args))

    def cancel(self) -> None:
        pass

    def shutdown(self) -> None:
        pass


class _StubMixedService(VcsCheckerService):
    def ensure_svn_cli(self, *, tortoise_without_cli: bool = False, parent=None) -> str:
        return "svn"

    def ensure_git_cli(self, *, parent=None) -> str:
        return "git"


class GitClientAndIgnoreTests(unittest.TestCase):
    def test_parse_git_status_porcelain_v2_and_branches_and_commands(self):
        with TemporaryDirectory() as tmp:
            repo = Path(tmp) / "MyGitPlug"
            (repo / ".git").mkdir(parents=True)
            porcelain = "\n".join(
                [
                    "# branch.oid abcdef123456",
                    "# branch.head feature/ui",
                    "# branch.upstream origin/feature/ui",
                    "# branch.ab +2 -3",
                    "1 .M N... 100644 100644 100644 h1 h2 Source/Demo.cpp",
                    "u UU N... 100644 100644 100644 100644 h1 h2 h3 Content/Map.umap",
                    "? Notes.txt",
                ]
            )
            summary = parse_git_status_porcelain_v2(porcelain, str(repo))
            self.assertEqual(summary.branch, "feature/ui")
            self.assertEqual(summary.upstream, "origin/feature/ui")
            self.assertEqual(summary.ahead, 2)
            self.assertEqual(summary.behind, 3)
            self.assertEqual(len(summary.conflicts), 1)
            self.assertEqual(len(summary.untracked), 1)
            self.assertTrue(summary.is_dirty)

            branch_out = "\n".join(
                [
                    "* main",
                    "  dev",
                    "  remotes/origin/HEAD -> origin/main",
                    "  remotes/origin/release/1.0",
                ]
            )
            branches = parse_git_branches(branch_out)
            names = [b.name for b in branches]
            self.assertIn("main", names)
            self.assertIn("dev", names)
            self.assertTrue(any(b.is_remote and "release/1.0" in b.name for b in branches))

            push_no_upstream = build_git_push_args(str(repo), branch="dev", upstream="")
            self.assertIn("-u", push_no_upstream)
            self.assertIn("dev", push_no_upstream)

            checkout_remote = build_git_checkout_branch_args(str(repo), "origin/release/1.0")
            self.assertIn("checkout", checkout_remote)

    def test_ue_git_ignore_bat_encoding_and_rules_parser(self):
        bat = resolve_git_ignore_bat_path(ROOT)
        self.assertIsNotNone(bat)
        raw = bat.read_bytes()
        text = raw.decode("gbk")
        self.assertIn("chcp 936", text)
        self.assertIn("UE_GIT_IGNORE_START", text)
        self.assertIn("UE_GIT_IGNORE_END", text)
        self.assertIn("git rm -r --cached", text)

        prog, args = build_git_ignore_bat_command(bat, r"D:\GitRepo", mode="fix")
        self.assertEqual(prog, "cmd.exe")
        self.assertIn("/fix", args)

        empty = parse_git_ignore_rules("# comment only\n\n")
        self.assertEqual(empty.status, "empty")

        full = parse_git_ignore_rules(
            "Binaries/\nDerivedDataCache/\nIntermediate/\nSaved/\n.vs/\n.vsconfig\n*.sln\n/Windows/\n/Release/\n/release/\n"
        )
        self.assertEqual(full.status, "ok")
        self.assertEqual(full.missing_standard, ())

    def test_scan_vcs_subdirectories_finds_both_svn_and_git(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "Plugins"
            (root / "PlugSvn" / ".svn").mkdir(parents=True)
            (root / "Marketplace" / "PlugGit" / ".git").mkdir(parents=True)
            (root / "PlainDir").mkdir(parents=True)

            found = scan_vcs_subdirectories(root, max_depth=2)
            by_name = {item["name"]: item.get("vcs_type") for item in found}
            self.assertEqual(by_name, {"PlugSvn": "svn", "PlugGit": "git"})


class MixedRepoManagerAndGitPanelGuiTests(unittest.TestCase):
    def test_mixed_ui_removed_svn_only_buttons_and_routes_to_git_or_svn_panel(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            svn_repo = base / "RepoSvn"
            git_repo = base / "RepoGit"
            (svn_repo / ".svn").mkdir(parents=True)
            (git_repo / ".git").mkdir(parents=True)

            ctx = PluginContext(ROOT)
            svc = _StubMixedService(ctx)
            self.addCleanup(svc.shutdown)
            page = VcsSettingsPage(ctx, svc, repo_store=SvnRepoStore(base / "repos.json"))
            self.addCleanup(page.shutdown)

            self.assertEqual(page.tabs.tabText(0), "仓库管理")
            self.assertEqual(page.tabs.tabText(1), "环境设置")

            tab = page.repo_manager_tab
            self.assertFalse(hasattr(tab, "select_svn_btn"))
            self.assertFalse(hasattr(tab, "cleanup_btn"))

            # 路由测试：SVN 打开 SvnRepoDialog，Git 打开 GitRepoDialog
            dlg_svn = svc.open_repo_checker(str(svn_repo), "RepoSvn", allow_parent_search=False)
            self.assertIsInstance(dlg_svn, SvnRepoDialog)
            dlg_git = svc.open_repo_checker(str(git_repo), "RepoGit", allow_parent_search=False)
            self.assertIsInstance(dlg_git, GitRepoDialog)

            # Git 面板表头 Interactive 与核心控件存在
            hdr = dlg_git.table.horizontalHeader()
            self.assertEqual(hdr.sectionResizeMode(0), QHeaderView.ResizeMode.Interactive)
            self.assertFalse(hdr.stretchLastSection())
            for attr in (
                "branch_combo",
                "switch_branch_btn",
                "create_branch_btn",
                "merge_branch_btn",
                "init_ignore_btn",
                "refresh_btn",
                "commit_btn",
                "pull_btn",
                "push_btn",
                "discard_btn",
                "log_btn",
            ):
                self.assertTrue(hasattr(dlg_git, attr), f"缺少 GitRepoDialog 控件：{attr}")

    def test_mixed_one_click_check_and_pull_with_conflict_notice(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            svn_repo = base / "PlugSvn"
            git_repo = base / "PlugGit"
            (svn_repo / ".svn").mkdir(parents=True)
            (git_repo / ".git").mkdir(parents=True)
            (git_repo / ".gitignore").write_text(
                "Binaries/\nDerivedDataCache/\nIntermediate/\nSaved/\n.vs/\n.vsconfig\n*.sln\n/Windows/\n/Release/\n/release/\n",
                encoding="utf-8",
            )

            ctx = PluginContext(ROOT)
            svc = _StubMixedService(ctx)
            page = VcsSettingsPage(ctx, svc, repo_store=SvnRepoStore(base / "repos.json"))
            self.addCleanup(page.shutdown)
            tab = page.repo_manager_tab
            tab._notify_manual_attention = False

            tab.add_directory_path(svn_repo, interactive=False)
            tab.add_directory_path(git_repo, interactive=False)

            svn_status_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<status><target path="{svn_repo}">
  <entry path="{svn_repo / 'A.cpp'}"><wc-status item="modified" props="none" revision="1"/></entry>
</target></status>"""
            git_status_out = "\n".join(
                [
                    "# branch.oid 1234",
                    "# branch.head main",
                    "# branch.upstream origin/main",
                    "# branch.ab +1 -2",
                    "1 .M N... 100644 100644 100644 h1 h2 Src/X.cpp",
                ]
            )
            git_conflict_out = "\n".join(
                [
                    "# branch.oid 1234",
                    "# branch.head main",
                    "# branch.upstream origin/main",
                    "# branch.ab +1 -0",
                    "u UU N... 100644 100644 100644 100644 h1 h2 h3 Src/X.cpp",
                ]
            )

            pull_phase = {"pulled": False}

            def _handler(program: str, args: list[str]) -> CommandResult:
                if program == "svn":
                    if "status" in args:
                        return CommandResult(0, svn_status_xml, "", svn_status_xml.encode("utf-8"), b"")
                    if "update" in args:
                        return CommandResult(0, "Updated to revision 2.\n", "", b"", b"")
                    return CommandResult(0, "", "", b"", b"")
                # git
                if "fetch" in args:
                    return CommandResult(0, "", "", b"", b"")
                if "pull" in args:
                    pull_phase["pulled"] = True
                    return CommandResult(1, "", "CONFLICT (content): Merge conflict in Src/X.cpp", b"", b"")
                if "status" in args:
                    out = git_conflict_out if pull_phase["pulled"] else git_status_out
                    return CommandResult(0, out, "", out.encode("utf-8"), b"")
                return CommandResult(0, "", "", b"", b"")

            tab.runner = _MixedFakeRunner(_handler)

            # 1) 一键检查状态：同时检查 SVN + Git
            tab.start_check_status()
            self.assertEqual(tab.rows[0].local_count, 1)
            self.assertEqual(tab.rows[1].local_count, 1)
            self.assertEqual(tab.rows[1].ahead_count, 1)
            self.assertEqual(tab.rows[1].remote_count, 2)
            self.assertIn("↑1 待推送", tab.table.item(1, 4).text())
            self.assertIn("↓2 待拉取", tab.table.item(1, 5).text())
            self.assertIn("正常", tab.table.item(1, 6).text())

            # 2) 一键同步选中（拉取远端）：Git 遇冲突应标记并记录需手动解决
            tab.start_batch_sync()
            self.assertIn("存在冲突（请手动解决）", tab.table.item(1, 3).text())
            self.assertTrue(any(name == "PlugGit" for name, _reason in tab._manual_attention_repos))


if __name__ == "__main__":
    unittest.main()
