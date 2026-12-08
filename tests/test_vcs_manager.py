"""版本控制检查插件（vcs_manager）单元测试与 GUI 集成测试。"""

from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time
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
from plugins.vcs_manager.runner import CommandResult, CommandRunner
from plugins.vcs_manager.net_monitor import NetworkSpeedMonitor, _uint32_delta, format_speed
from plugins.vcs_manager.log_pane import VcsLogPane
from plugins.vcs_manager.svn_client import (
    SvnStatusEntry,
    is_out_of_date_error,
    needs_cleanup_from_error,
    parse_svn_info_xml,
    parse_svn_log_xml,
    parse_svn_status_xml,
    prepare_add_command,
    prepare_commit_command,
    prepare_resolve_command,
    write_svn_targets_file,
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

    def test_commit_only_button_and_live_transfer_status(self):
        entry = SvnStatusEntry(
            path="Content/Hero.uasset",
            full_path=str(ROOT / "README.md"),
            item_status="modified",
        )
        commit_dlg = CommitConfirmDialog("Demo", [entry])
        self.addCleanup(commit_dlg.close)
        commit_dlg.commit_only_btn.click()
        self.assertEqual(commit_dlg.chosen_action, CommitConfirmDialog.ACTION_COMMIT_ONLY)
        self.assertEqual(commit_dlg.selected_entries, [entry])
        self.assertEqual(commit_dlg.commit_message, "同步本地更改")

        pane = VcsLogPane()
        self.addCleanup(pane.close)
        self.assertIsNotNone(pane.live_status_label)
        pane.start_transfer_monitor("commit", total_files=10)
        pane.update_transfer_progress(processed=4, transmitted=3, phase="transmit")
        self.assertIn("正在提交（传输文件）", pane.live_status_label.text())
        self.assertIn("剩余 7 / 10 项", pane.live_status_label.text())
        self.assertIn("已传输 3", pane.live_status_label.text())
        pane.stop_transfer_monitor("提交完成")
        self.assertEqual(pane.live_status_label.text(), "提交完成")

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

    def test_large_file_lists_use_targets_file_and_error_classification(self):
        # 少量短路径仍保持内联，不生成临时文件
        small_files = [r"F:\Proj\Content\A.uasset", r"F:\Proj\Content\B.uasset"]
        args_small, cleanup_small = prepare_commit_command(small_files, "sync")
        self.assertEqual(cleanup_small, [])
        self.assertNotIn("--targets", args_small)
        self.assertEqual(args_small[-2:], small_files)

        # 大量长路径（总长度远超 Windows 32KB 上限）自动切换为 --targets 清单文件
        many_files = [
            rf"F:\UnrealProject\BJ_JiuKeShu\Content\SubDir_{i:04d}\Asset_With_Long_Name_{i:04d}@2x.uasset"
            for i in range(600)
        ]
        self.assertGreater(sum(len(p) for p in many_files), 40000)

        for prep_args, prep_cleanup in (
            prepare_add_command(many_files),
            prepare_commit_command(many_files, "batch commit"),
            prepare_resolve_command(many_files, "theirs-full"),
        ):
            self.assertEqual(len(prep_cleanup), 1)
            target_file = Path(prep_cleanup[0])
            self.addCleanup(lambda p=target_file: p.unlink(missing_ok=True))
            self.assertTrue(target_file.is_file())
            self.assertIn("--targets", prep_args)
            self.assertLess(sum(len(a) for a in prep_args), 500)
            # 校验清单文件内容（含 @ 路径转义）
            raw_lines = target_file.read_bytes().decode("utf-8", errors="replace").splitlines()
            self.assertEqual(len(raw_lines), 600)
            self.assertTrue(raw_lines[0].endswith("@2x.uasset@"))

        # 错误分类：区分远端过期与进程启动失败
        self.assertTrue(is_out_of_date_error("svn: E170004: Directory '/' is out of date"))
        self.assertTrue(is_out_of_date_error("svn: E155011: File is out of date"))
        self.assertFalse(is_out_of_date_error("Process failed to start: 文件名或扩展名太长。"))
        self.assertFalse(is_out_of_date_error("svn: E170001: Authentication failed"))

    def test_command_runner_line_buffer_and_transmit_progress(self):
        runner = CommandRunner()
        output: list[str] = []
        chunks: list[tuple[str, int]] = []
        runner.output_line.connect(lambda text, _level: output.append(text))
        runner.progress_chunk.connect(lambda kind, delta: chunks.append((kind, delta)))
        runner._consume_stream(b"prefix\nTransmitting file data ..", is_stdout=True)
        self.assertEqual(output, ["prefix"])
        runner._consume_stream(b"..done\nplain\n", is_stdout=True)
        self.assertEqual(chunks, [("transmit_dots", 2), ("transmit_dots", 2)])
        self.assertIn("文件数据传输完成（共 4 项）。", output)
        self.assertIn("plain", output)
        self.assertNotIn(".", output)

    def test_network_speed_format_and_uint32_wraparound(self):
        self.assertEqual(format_speed(0), "0 B/s")
        self.assertEqual(format_speed(128.5 * 1024), "128.5 KB/s")
        self.assertEqual(format_speed(12.4 * 1024 * 1024), "12.4 MB/s")
        self.assertEqual(_uint32_delta(3, 0xFFFFFFFE), 5)
        self.assertEqual(_uint32_delta(100, 40), 60)
        self.assertEqual(NetworkSpeedMonitor().sample(), (0.0, 0.0))

    def test_command_runner_cleans_up_temp_files_on_finish_and_start_failure(self):
        # 1) 命令执行失败（FailedToStart）时自动删除临时清单文件
        tmp_fail = Path(write_svn_targets_file([r"F:\Demo\中文路径\A.uasset"]))
        self.assertTrue(tmp_fail.is_file())
        runner = CommandRunner()
        results: list[CommandResult] = []
        runner.run(
            "definitely_nonexistent_svn_binary_12345.exe",
            ["--version"],
            results.append,
            cleanup_paths=[str(tmp_fail)],
            timeout_ms=5000,
        )
        deadline = time.monotonic() + 5.0
        while not results and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].failed_to_start)
        self.assertFalse(tmp_fail.exists())

        # 2) 命令正常完成时自动删除临时清单文件
        tmp_ok = Path(write_svn_targets_file([r"F:\Demo\B.uasset"]))
        self.assertTrue(tmp_ok.is_file())
        results2: list[CommandResult] = []
        runner.run(
            "cmd.exe",
            ["/d", "/c", "echo", "ok"],
            results2.append,
            cleanup_paths=[str(tmp_ok)],
            timeout_ms=5000,
        )
        deadline = time.monotonic() + 5.0
        while not results2 and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        self.assertEqual(len(results2), 1)
        self.assertTrue(results2[0].ok)
        self.assertFalse(tmp_ok.exists())

    def test_ue_svn_ignore_bat_encoding_and_rules(self):
        bat_path = ROOT / "ue_svn_ignore_v1.1.bat"
        content = bat_path.read_text(encoding="gbk")
        self.assertNotIn("--show-item schedule", content)
        self.assertIn("\n:GET_SCHED\n", content)
        self.assertIn("\n:CHECK_VER\n", content)
        self.assertIn("svn status --depth=empty", content)
        self.assertIn('echo Windows>> "%RIGN_FILE%"', content)
        self.assertIn('echo Release>> "%RIGN_FILE%"', content)
        self.assertIn('echo release>> "%RIGN_FILE%"', content)
        self.assertIn('echo Build>> "%RIGN_FILE%"', content)
        self.assertIn('echo build>> "%RIGN_FILE%"', content)
        self.assertIn('echo build_editor.log>> "%RIGN_FILE%"', content)
        self.assertIn('echo cook.log>> "%RIGN_FILE%"', content)
        self.assertIn('echo stage.log>> "%RIGN_FILE%"', content)
        self.assertIn('findstr /i /x "Windows Release Build"', content)
        self.assertIn("\n:COLLECT_PROT_DIR\n", content)
        self.assertIn("\n:PROT_DIR_ADD\n", content)

    def test_end_to_end_bat_fix_and_targets_commit_on_temp_svn_repo(self):
        if not shutil.which("svn") or not shutil.which("svnadmin"):
            self.skipTest("未安装 svn / svnadmin，跳过真实仓库端到端测试")

        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            wc = base / "wc"
            cfg = base / "cfg"
            cfg.mkdir()

            def run_cmd(cmd, cwd=None, inp=None):
                res = subprocess.run(cmd, cwd=cwd, input=inp, capture_output=True)
                return (
                    res.returncode,
                    res.stdout.decode("gbk", errors="replace"),
                    res.stderr.decode("gbk", errors="replace"),
                )

            rc, _, err = run_cmd(["svnadmin", "create", str(repo)])
            self.assertEqual(rc, 0, err)
            rc, _, err = run_cmd(["svn", "checkout", "--config-dir", str(cfg), repo.as_uri(), str(wc)])
            self.assertEqual(rc, 0, err)

            # 1) 构造 30 个含 @ 符号的文件，触发 --targets 批量 add + commit
            sub = wc / "Content" / "BatchAssets"
            sub.mkdir(parents=True)
            batch_files: list[str] = []
            for i in range(30):
                f = sub / f"Item_{i:02d}@2x.uasset"
                f.write_text(f"payload-{i}", encoding="utf-8")
                batch_files.append(str(f))

            add_args, add_cleanup = prepare_add_command(batch_files)
            self.assertIn("--targets", add_args)
            rc, _, err = run_cmd(["svn", "--config-dir", str(cfg), *add_args])
            for p in add_cleanup:
                Path(p).unlink(missing_ok=True)
            self.assertEqual(rc, 0, err)

            commit_args, commit_cleanup = prepare_commit_command(
                [str(wc / "Content"), str(sub), *batch_files],
                "batch targets commit",
            )
            self.assertIn("--targets", commit_args)
            rc, _, err = run_cmd(["svn", "--config-dir", str(cfg), *commit_args])
            for p in commit_cleanup:
                Path(p).unlink(missing_ok=True)
            self.assertEqual(rc, 0, err)

            # 2) 构造已入库的 Plugins/P1/Intermediate、子目录 Content/Windows（不应被忽略）以及误 add 的根目录 Windows & Release
            (wc / "Plugins" / "P1" / "Intermediate").mkdir(parents=True)
            (wc / "Plugins" / "P1" / "Intermediate" / "a.obj").write_text("obj", encoding="utf-8")
            (wc / "Content" / "Windows").mkdir(parents=True)
            (wc / "Content" / "Windows" / "WindowMesh.uasset").write_text("mesh", encoding="utf-8")
            rc, _, err = run_cmd(["svn", "add", "--config-dir", str(cfg), "--force", str(wc / "Plugins"), str(wc / "Content" / "Windows")])
            self.assertEqual(rc, 0, err)
            rc, _, err = run_cmd(["svn", "commit", "--config-dir", str(cfg), "-m", "add plug", str(wc)])
            self.assertEqual(rc, 0, err)

            (wc / "Windows").mkdir()
            (wc / "Windows" / "Game.exe").write_text("exe", encoding="utf-8")
            (wc / "Release").mkdir()
            (wc / "Release" / "PakManifest.json").write_text("{}", encoding="utf-8")
            (wc / "Build").mkdir()
            (wc / "Build" / "LocalBuild.txt").write_text("keep", encoding="utf-8")
            rc, _, err = run_cmd(["svn", "add", "--config-dir", str(cfg), "--force", str(wc / "Windows"), str(wc / "Release"), str(wc / "Build")])
            self.assertEqual(rc, 0, err)

            # 3) 真实执行 ue_svn_ignore_v1.1.bat /fix
            bat = ROOT / "ue_svn_ignore_v1.1.bat"
            rc, out, err = run_cmd(["cmd.exe", "/d", "/c", "call", str(bat), "/path", str(wc), "/fix"], cwd=str(wc), inp=b"\r\n")
            self.assertEqual(rc, 0, err)
            self.assertEqual(err.strip(), "", f"bat stderr 不应有错误：{err}")
            self.assertNotIn("GET_SCHED", out)

            # 4) 根目录属性变更在混合版本下需先 update，再提交后工作副本应完全干净且本地文件完好保留
            rc, _, err = run_cmd(["svn", "update", "--config-dir", str(cfg), str(wc)])
            self.assertEqual(rc, 0, err)
            rc, _, err = run_cmd(["svn", "commit", "--config-dir", str(cfg), "-m", "apply ignores", str(wc)])
            self.assertEqual(rc, 0, err)
            rc, st, err = run_cmd(["svn", "status", "--config-dir", str(cfg), str(wc)])
            self.assertEqual(rc, 0, err)
            self.assertEqual(st.strip(), "", f"提交后工作副本应干净，实际：{st}")
            self.assertTrue((wc / "Windows" / "Game.exe").is_file())
            self.assertTrue((wc / "Release" / "PakManifest.json").is_file())
            self.assertTrue((wc / "Build" / "LocalBuild.txt").is_file())
            self.assertTrue((wc / "Plugins" / "P1" / "Intermediate" / "a.obj").is_file())
            self.assertTrue((wc / "Content" / "Windows" / "WindowMesh.uasset").is_file())

    def test_ue_svn_ignore_bat_cleans_versioned_siblings_under_whitelisted_binaries_and_logs(self):
        if not shutil.which("svn") or not shutil.which("svnadmin"):
            self.skipTest("未安装 svn / svnadmin，跳过真实仓库端到端测试")

        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            wc = base / "wc"
            cfg = base / "cfg"
            cfg.mkdir()

            def run_cmd(cmd, cwd=None, inp=None):
                res = subprocess.run(cmd, cwd=cwd, input=inp, capture_output=True)
                return (
                    res.returncode,
                    res.stdout.decode("gbk", errors="replace"),
                    res.stderr.decode("gbk", errors="replace"),
                )

            rc, _, err = run_cmd(["svnadmin", "create", str(repo)])
            self.assertEqual(rc, 0, err)
            rc, _, err = run_cmd(["svn", "checkout", "--config-dir", str(cfg), repo.as_uri(), str(wc)])
            self.assertEqual(rc, 0, err)

            # 构造与真实工程一致的场景：
            # 1) 白名单文件 + 同级已入库 Win64 编译产物
            tp_dll = wc / "Plugins" / "UnrealPackTimeVerification" / "Binaries" / "ThirdParty" / "Win64" / "TimeVerificationCrypto.dll"
            tp_dll.parent.mkdir(parents=True)
            tp_dll.write_bytes(b"crypto")
            win64_dir = wc / "Plugins" / "UnrealPackTimeVerification" / "Binaries" / "Win64"
            win64_dir.mkdir(parents=True)
            (win64_dir / "UnrealEditor-TimeVerification.dll").write_bytes(b"dll")
            (win64_dir / "UnrealEditor-TimeVerification.pdb").write_bytes(b"pdb")
            # 2) Release 白名单 PakManifest.json + 同级已入库产物
            (wc / "Release").mkdir()
            (wc / "Release" / "PakManifest.json").write_text("{}", encoding="utf-8")
            (wc / "Release" / "Game.pak").write_bytes(b"pak")
            # 3) 根目录已入库编译/打包日志
            for log_name in ("build_editor.log", "cook.log", "stage.log"):
                (wc / log_name).write_text("old log", encoding="utf-8")

            rc, _, err = run_cmd([
                "svn", "add", "--config-dir", str(cfg), "--force",
                str(wc / "Plugins"), str(wc / "Release"),
                str(wc / "build_editor.log"), str(wc / "cook.log"), str(wc / "stage.log"),
            ])
            self.assertEqual(rc, 0, err)
            rc, _, err = run_cmd(["svn", "commit", "--config-dir", str(cfg), "-m", "initial dirty commit", str(wc)])
            self.assertEqual(rc, 0, err)

            # 执行 ue_svn_ignore_v1.1.bat /fix
            bat = ROOT / "ue_svn_ignore_v1.1.bat"
            rc, out, err = run_cmd(["cmd.exe", "/d", "/c", "call", str(bat), "/path", str(wc), "/fix"], cwd=str(wc), inp=b"\r\n")
            self.assertEqual(rc, 0, err)
            self.assertEqual(err.strip(), "", f"bat stderr 不应有错误：{err}")

            rc, _, err = run_cmd(["svn", "update", "--config-dir", str(cfg), str(wc)])
            self.assertEqual(rc, 0, err)
            rc, _, err = run_cmd(["svn", "commit", "--config-dir", str(cfg), "-m", "apply fixed ignore rules", str(wc)])
            self.assertEqual(rc, 0, err)

            # 1) 修改 Win64 产物、Release/Game.pak 及三个日志文件，svn status 必须保持完全干净
            (win64_dir / "UnrealEditor-TimeVerification.dll").write_bytes(b"dll-rebuilt")
            (win64_dir / "UnrealEditor-TimeVerification.pdb").write_bytes(b"pdb-rebuilt")
            (wc / "Release" / "Game.pak").write_bytes(b"pak-rebuilt")
            for log_name in ("build_editor.log", "cook.log", "stage.log"):
                (wc / log_name).write_text("new log", encoding="utf-8")
            rc, st, err = run_cmd(["svn", "status", "--config-dir", str(cfg), str(wc)])
            self.assertEqual(rc, 0, err)
            self.assertEqual(st.strip(), "", f"重构非白名单文件后工作副本应保持干净，实际：{st}")

            # 2) 白名单文件仍受版本控制，修改它们应正常出现在 svn status 中
            tp_dll.write_bytes(b"crypto-v2")
            (wc / "Release" / "PakManifest.json").write_text('{"v":2}', encoding="utf-8")
            rc, st, err = run_cmd(["svn", "status", "--config-dir", str(cfg), str(wc)])
            self.assertEqual(rc, 0, err)
            self.assertIn("TimeVerificationCrypto.dll", st)
            self.assertIn("PakManifest.json", st)
            self.assertNotIn("UnrealEditor-TimeVerification", st)
            self.assertNotIn("Game.pak", st)
            self.assertNotIn(".log", st)


if __name__ == "__main__":
    unittest.main()
