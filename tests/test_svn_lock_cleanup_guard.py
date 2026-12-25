"""SVN 仓库根目录严格清理、E720005 错误解析、受控去只读与防 E155037 掩盖专项测试。"""
from __future__ import annotations

import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

from launcher.plugin_api import PluginContext
from plugins.vcs_manager import VcsCheckerService
from plugins.vcs_manager.svn_client import (
    clear_readonly_for_paths,
    needs_cleanup_from_error,
    parse_svn_error_details,
    resolve_wc_root_fallback,
)


ROOT = Path(__file__).resolve().parents[1]

REAL_INCIDENT_STDERR = (
    "svn: E155009: Failed to run the WC DB work queue associated with "
    "'E:\\UEProjects\\WH_BYBinJiangYuan', work item 19999 "
    "(file-install Content/WH_UI/WBP_TextRoll.uasset 1 0 1 1)\n"
    "svn: E720005: Can't move 'E:\\UEProjects\\WH_BYBinJiangYuan\\.svn\\tmp\\svn-D06DFB98' "
    "to 'E:\\UEProjects\\WH_BYBinJiangYuan\\Content\\WH_UI\\WBP_TextRoll.uasset': Access is denied.\n"
)


class SvnLockCleanupGuardTests(unittest.TestCase):
    def test_needs_cleanup_from_error_covers_e155037_e155009_and_contextual_e720005(self):
        self.assertTrue(needs_cleanup_from_error("svn: E155037: Previous operation has not finished; run 'cleanup' if it was interrupted"))
        self.assertTrue(needs_cleanup_from_error("svn: E155009: Failed to run the WC DB work queue"))
        self.assertTrue(needs_cleanup_from_error(REAL_INCIDENT_STDERR))
        self.assertTrue(needs_cleanup_from_error("svn: E720005: Can't move '.svn/tmp/svn-1' to 'a.uasset': Access is denied."))
        # 无工作副本上下文的 E720005 或无关错误不应误判
        self.assertFalse(needs_cleanup_from_error("svn: E720005: Access is denied."))
        self.assertFalse(needs_cleanup_from_error("svn: E170001: Authentication failed"))

    def test_parse_svn_error_details_extracts_real_incident_fields_sanitized(self):
        wc_root = r"E:\UEProjects\WH_BYBinJiangYuan"
        details = parse_svn_error_details(REAL_INCIDENT_STDERR, "", wc_root)
        self.assertEqual(details["error_codes"], ["E155009", "E720005"])
        self.assertTrue(details["access_denied"])
        self.assertTrue(details["work_queue_stuck"])
        self.assertIn("Content/WH_UI/WBP_TextRoll.uasset", details["blocked_rel_paths"])
        self.assertIn(".svn/tmp/svn-D06DFB98", details["blocked_rel_paths"])
        # 脱敏相对路径绝不泄露本机盘符
        for rel in details["blocked_rel_paths"]:
            self.assertNotIn("E:", rel)
            self.assertNotIn("UEProjects", rel)

    def test_resolve_wc_root_fallback_and_service_subdir_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent_repo = Path(tmp) / "Outer"
            (parent_repo / ".svn").mkdir(parents=True)
            child_repo = parent_repo / "ChildProj"
            (child_repo / ".svn").mkdir(parents=True)
            sub_dir = child_repo / "Content" / "UI"
            sub_dir.mkdir(parents=True)

            # 应命中最近的 ChildProj，绝不越界清到 Outer
            resolved = resolve_wc_root_fallback(str(sub_dir))
            self.assertEqual(Path(resolved).resolve(), child_repo.resolve())

            svc = VcsCheckerService(PluginContext(ROOT))
            with mock.patch.object(svc, "get_svn_executable", return_value="svn.exe"), \
                 mock.patch("plugins.vcs_manager._run_cli_sync_detailed", return_value=(1, "", "svn info failed", False, False)):
                svc_root = svc.resolve_svn_wc_root(str(sub_dir))
            self.assertEqual(Path(svc_root).resolve(), child_repo.resolve())

    def test_clear_readonly_for_paths_enforces_strict_security_boundaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wc_root = base / "WC"
            (wc_root / ".svn" / "tmp").mkdir(parents=True)
            (wc_root / "Content").mkdir(parents=True)

            target_asset = wc_root / "Content" / "WBP_TextRoll.uasset"
            tmp_svn_file = wc_root / ".svn" / "tmp" / "svn-D06DFB98"
            wc_db = wc_root / ".svn" / "wc.db"
            wc_db_wal = wc_root / ".svn" / "wc.db-wal"
            outside_file = base / "outside.txt"
            sub_dir = wc_root / "Content"

            for f in (target_asset, tmp_svn_file, wc_db, wc_db_wal, outside_file):
                f.write_text("data", encoding="utf-8")
                os.chmod(f, stat.S_IREAD)

            def _restore_writable() -> None:
                for f in (target_asset, tmp_svn_file, wc_db, wc_db_wal, outside_file):
                    if f.exists():
                        try:
                            os.chmod(f, stat.S_IWRITE | stat.S_IREAD)
                        except OSError:
                            pass

            self.addCleanup(_restore_writable)

            cleared = clear_readonly_for_paths(
                str(wc_root),
                [
                    str(target_asset),
                    str(tmp_svn_file),
                    str(wc_db),
                    str(wc_db_wal),
                    str(outside_file),
                    str(wc_root / ".." / "outside.txt"),
                    str(sub_dir),
                ],
            )
            self.assertEqual(set(cleared), {"Content/WBP_TextRoll.uasset", ".svn/tmp/svn-D06DFB98"})
            # 确认 .svn/wc.db* 与外部文件仍保持只读，未被篡改
            self.assertFalse(bool(os.lstat(wc_db).st_mode & stat.S_IWRITE))
            self.assertFalse(bool(os.lstat(wc_db_wal).st_mode & stat.S_IWRITE))
            self.assertFalse(bool(os.lstat(outside_file).st_mode & stat.S_IWRITE))

    def test_cleanup_svn_repo_resolves_wc_root_runs_hook_and_retries_once_after_readonly_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            wc_root = Path(tmp) / "Repo"
            (wc_root / ".svn" / "tmp").mkdir(parents=True)
            sub_dir = wc_root / "Content" / "WH_UI"
            sub_dir.mkdir(parents=True)
            asset = sub_dir / "WBP_TextRoll.uasset"
            asset.write_text("x", encoding="utf-8")
            os.chmod(asset, stat.S_IREAD)
            self.addCleanup(lambda p=asset: os.chmod(p, stat.S_IWRITE | stat.S_IREAD) if p.exists() else None)

            err_msg = (
                f"svn: E155009: Failed to run the WC DB work queue associated with '{wc_root}'\n"
                f"svn: E720005: Can't move '{wc_root / '.svn' / 'tmp' / 'svn-1'}' to '{asset}': Access is denied.\n"
            )
            cli_calls: list[list[str]] = []
            hook_roots: list[str] = []

            def fake_cli(_exe, args, **_kwargs):
                cli_calls.append(list(args))
                if args[0] == "info":
                    return (0, str(wc_root) + "\n", "", False, False)
                if args[0] == "cleanup":
                    cleanup_count = sum(1 for c in cli_calls if c[0] == "cleanup")
                    if cleanup_count == 1:
                        return (1, "", err_msg, False, False)
                    return (0, "", "", False, False)
                return (0, "", "", False, False)

            svc = VcsCheckerService(PluginContext(ROOT))
            with mock.patch.object(svc, "get_svn_executable", return_value="svn.exe"), \
                 mock.patch("plugins.vcs_manager._run_cli_sync_detailed", side_effect=fake_cli):
                res = svc.cleanup_svn_repo(
                    str(sub_dir),
                    auto_clear_readonly=True,
                    pre_cleanup_hook=lambda r: hook_roots.append(r) or {"ok": True},
                )

            self.assertTrue(res["ok"])
            self.assertEqual(res["attempts"], 2)
            self.assertEqual(res["readonly_cleared"], ["Content/WH_UI/WBP_TextRoll.uasset"])
            self.assertEqual(len(hook_roots), 1)
            self.assertEqual(Path(hook_roots[0]).resolve(), wc_root.resolve())
            cleanup_targets = [c[-1] for c in cli_calls if c[0] == "cleanup"]
            self.assertEqual(len(cleanup_targets), 2)
            self.assertEqual(Path(cleanup_targets[0]).resolve(), wc_root.resolve())

    def test_update_svn_repo_never_retries_update_when_cleanup_fails(self):
        """cleanup 失败时严禁再调用 svn update，避免真实 E720005 被 E155037 掩盖。"""
        cli_calls: list[list[str]] = []

        def fake_cli(_exe, args, **_kwargs):
            cli_calls.append(list(args))
            if args[0] == "update":
                return (1, "", REAL_INCIDENT_STDERR, False, False)
            if args[0] == "info":
                return (0, r"E:\UEProjects\WH_BYBinJiangYuan", "", False, False)
            if args[0] == "cleanup":
                return (1, "", REAL_INCIDENT_STDERR, False, False)
            return (0, "", "", False, False)

        svc = VcsCheckerService(PluginContext(ROOT))
        with mock.patch.object(svc, "get_svn_executable", return_value="svn.exe"), \
             mock.patch("plugins.vcs_manager._run_cli_sync_detailed", side_effect=fake_cli):
            res = svc.update_svn_repo(r"E:\UEProjects\WH_BYBinJiangYuan")

        self.assertFalse(res["ok"])
        self.assertEqual(res["failed_phase"], "cleanup")
        self.assertFalse(res["cleanup_ok"])
        self.assertIn("E720005", res["error_codes"])
        self.assertIn("Content/WH_UI/WBP_TextRoll.uasset", res["blocked_rel_paths"])
        self.assertTrue(res["access_denied"])
        # 确认 svn update 仅被调用 1 次，cleanup 失败后绝未盲目重试
        update_calls = [c for c in cli_calls if c[0] == "update"]
        self.assertEqual(len(update_calls), 1)

    def test_sync_single_repo_fails_immediately_when_cleanup_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "Repo"
            (repo / ".svn").mkdir(parents=True)
            svc = VcsCheckerService(PluginContext(ROOT))
            inspect_mock = mock.Mock(
                return_value={
                    "ok": False,
                    "locked": True,
                    "incomplete": False,
                    "cancelled": False,
                    "error": "svn: E155004: Working copy locked",
                }
            )
            cleanup_mock = mock.Mock(
                return_value={
                    "ok": False,
                    "cancelled": False,
                    "error": "svn: E720005: Access is denied",
                    "error_codes": ["E155009", "E720005"],
                    "blocked_rel_paths": ["Content/WH_UI/WBP_TextRoll.uasset"],
                    "access_denied": True,
                    "readonly_cleared": [],
                }
            )
            update_mock = mock.Mock()
            with mock.patch.object(svc, "inspect_svn_repo", inspect_mock), \
                 mock.patch.object(svc, "cleanup_svn_repo", cleanup_mock), \
                 mock.patch.object(svc, "update_svn_repo", update_mock):
                res = svc.sync_single_repo(str(repo), allow_pull=True)

            self.assertEqual(res["status"], "error")
            self.assertEqual(res["failed_phase"], "cleanup")
            self.assertFalse(res["cleanup_ok"])
            self.assertIn("E720005", res["error_codes"])
            self.assertEqual(inspect_mock.call_count, 1)
            update_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
