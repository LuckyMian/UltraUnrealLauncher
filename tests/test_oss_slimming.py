"""OSS 发布管理 — 项目瘦身、SVN 预检/自动提交续跑、Cleanup 与双模式还原测试。"""

from __future__ import annotations

import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from PySide6.QtWidgets import QApplication, QHeaderView, QMessageBox

from launcher.plugin_api import PluginContext
from plugins.oss_publisher.page import OssPublisherPage
from plugins.oss_publisher.slimming.analyzer import analyze_project
from plugins.oss_publisher.slimming.models import (
    CAT_PROJECT_CONTENT,
    CAT_RELEASE,
    CAT_SAVED,
    CAT_SVN_META,
    SlimError,
    SlimRecord,
    SvnCheckReport,
    SvnDirtyItem,
)
from plugins.oss_publisher.slimming.operations import (
    run_slim_check_svn,
    run_slim_cleanup_svn,
    run_slim_execute,
    run_slim_restore,
)
from plugins.oss_publisher.slimming.store import SlimRecordStore
from plugins.oss_publisher.slimming.tab_widget import DirtySvnCommitDialog
from plugins.oss_publisher.slimming.vcs_backend import (
    SvnSlimBackend,
    classify_svn_commit_error,
    parse_svn_info_xml,
    parse_svn_status_xml,
    parse_svn_version,
)

APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[1]


def _make_sample_project(base: Path, *, with_svn: bool = True) -> Path:
    proj = base / 'DemoGame'
    proj.mkdir(parents=True, exist_ok=True)
    (proj / 'DemoGame.uproject').write_text('{"FileVersion": 3}', encoding='utf-8')
    for rel, content in [
        ('Config/DefaultEngine.ini', 'engine=1'),
        ('Content/Maps/Main.umap', 'x' * 2048),
        ('Source/DemoGame/DemoGame.cpp', 'int main() {}'),
        ('Plugins/MyPlugin/MyPlugin.uplugin', '{}'),
        ('Saved/Cooked/Windows/asset.uasset', 'c' * 4096),
        ('Intermediate/Build/temp.obj', 'i' * 1024),
        ('Binaries/Win64/DemoGame.dll', 'b' * 512),
        ('DerivedDataCache/cache.ddc', 'd' * 512),
        ('release/v1.0/PakManifest.json', '{"schema": 2}'),
    ]:
        p = proj / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding='utf-8')
    if with_svn:
        pristine = proj / '.svn' / 'pristine' / 'ab' / 'ab1234.svn-base'
        pristine.parent.mkdir(parents=True, exist_ok=True)
        pristine.write_bytes(b'p' * 3072)
        # 模拟 Windows 下 .svn 文件只读属性
        os.chmod(pristine, stat.S_IREAD)
    return proj


class OssSlimmingCoreTests(unittest.TestCase):
    def test_analyze_project_strict_classification(self):
        with TemporaryDirectory() as tmp:
            proj = _make_sample_project(Path(tmp), with_svn=True)
            scan = analyze_project(proj)
            by_id = {c.id: c for c in scan.categories}

            # 核心项目内容严格限定为 Config / Content / Source / Plugins / *.uproject
            core_names = {Path(p).name.casefold() for p in by_id[CAT_PROJECT_CONTENT].paths}
            self.assertEqual(core_names, {'config', 'content', 'source', 'plugins', 'demogame.uproject'})

            # Saved 应包含 Saved / Intermediate / Binaries / DerivedDataCache
            saved_names = {Path(p).name.casefold() for p in by_id[CAT_SAVED].paths}
            self.assertEqual(saved_names, {'saved', 'intermediate', 'binaries', 'deriveddatacache'})

            # release 和 .svn 独立分类，不重复归入其他类
            self.assertEqual([Path(p).name.casefold() for p in by_id[CAT_RELEASE].paths], ['release'])
            self.assertEqual([Path(p).name.casefold() for p in by_id[CAT_SVN_META].paths], ['.svn'])
            self.assertTrue(scan.has_svn_meta)
            self.assertEqual(scan.vcs_type, 'svn')
            self.assertGreater(by_id[CAT_SAVED].size_bytes, 5000)

    def test_svn_xml_parsers_flag_release_and_ignore_saved_unversioned(self):
        with TemporaryDirectory() as tmp:
            proj = _make_sample_project(Path(tmp), with_svn=True)
            rel_dir = proj / 'release'

            info_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
            <info>
              <entry revision="456">
                <url>https://svn.example.com/repos/DemoGame/trunk</url>
                <repository><root>https://svn.example.com/repos/DemoGame</root></repository>
                <wc-info><wcroot-abspath>{proj}</wcroot-abspath></wc-info>
              </entry>
            </info>"""
            info = parse_svn_info_xml(info_xml)
            self.assertEqual(info['url'], 'https://svn.example.com/repos/DemoGame/trunk')
            self.assertEqual(info['revision'], '456')

            status_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
            <status>
              <target path="{proj}">
                <entry path="{proj / 'release' / 'new_patch.pak'}">
                  <wc-status item="unversioned" props="none"/>
                </entry>
                <entry path="{proj / 'Content' / 'NewAsset.uasset'}">
                  <wc-status item="modified" props="none"/>
                </entry>
                <entry path="{proj / 'Saved' / 'Cooked' / 'temp.uasset'}">
                  <wc-status item="unversioned" props="none"/>
                </entry>
                <entry path="{proj / 'Intermediate' / 'scratch.tmp'}">
                  <wc-status item="unversioned" props="none"/>
                </entry>
              </target>
            </status>"""
            dirty, locked = parse_svn_status_xml(status_xml, proj, proj, rel_dir)
            self.assertFalse(locked)
            self.assertEqual(len(dirty), 2)
            rel_items = [d for d in dirty if d.in_release]
            self.assertEqual(len(rel_items), 1)
            self.assertIn('new_patch.pak', rel_items[0].path)

    def test_slim_only_saved_works_without_svn_and_preserves_core_and_release(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            proj = _make_sample_project(base, with_svn=False)
            records_file = base / 'records.json'

            res = run_slim_execute(
                {
                    'project_root': str(proj),
                    'categories': [CAT_SAVED],
                    'records_path': str(records_file),
                }
            )
            self.assertTrue(res['ok'])
            self.assertFalse((proj / 'Saved').exists())
            self.assertFalse((proj / 'Intermediate').exists())
            self.assertFalse((proj / 'Binaries').exists())
            self.assertFalse((proj / 'DerivedDataCache').exists())
            # 核心项目内容与 release 完好无损
            self.assertTrue((proj / 'Content' / 'Maps' / 'Main.umap').is_file())
            self.assertTrue((proj / 'Config' / 'DefaultEngine.ini').is_file())
            self.assertTrue((proj / 'Source' / 'DemoGame' / 'DemoGame.cpp').is_file())
            self.assertTrue((proj / 'Plugins' / 'MyPlugin' / 'MyPlugin.uplugin').is_file())
            self.assertTrue((proj / 'DemoGame.uproject').is_file())
            self.assertTrue((proj / 'release' / 'v1.0' / 'PakManifest.json').is_file())

    def test_dirty_svn_hard_intercept_then_auto_commit_and_continue_slim(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            proj = _make_sample_project(base, with_svn=True)
            records_file = base / 'records.json'

            dirty_report = SvnCheckReport(
                vcs_type='svn',
                svn_exe='svn',
                wc_root=str(proj),
                svn_url='https://svn.example.com/repos/DemoGame/trunk',
                repo_root='https://svn.example.com/repos/DemoGame',
                revision='100',
                clean=False,
                dirty_items=[
                    SvnDirtyItem(
                        path='release/v1.0/PakManifest.json',
                        full_path=str(proj / 'release' / 'v1.0' / 'PakManifest.json'),
                        status='unversioned',
                        status_label='未纳入版本控制 (?)',
                        in_release=True,
                    )
                ],
                release_dirty_count=1,
            )
            clean_report = SvnCheckReport(
                vcs_type='svn',
                svn_exe='svn',
                wc_root=str(proj),
                svn_url='https://svn.example.com/repos/DemoGame/trunk',
                repo_root='https://svn.example.com/repos/DemoGame',
                revision='101',
                clean=True,
            )

            # 1) auto_commit=False 时必须硬拦截，不删除任何文件
            with patch.object(SvnSlimBackend, 'check_status', return_value=dirty_report):
                with self.assertRaises(SlimError) as ctx:
                    run_slim_execute(
                        {
                            'project_root': str(proj),
                            'categories': [CAT_SAVED, CAT_RELEASE, CAT_PROJECT_CONTENT, CAT_SVN_META],
                            'auto_commit': False,
                            'records_path': str(records_file),
                        }
                    )
                self.assertEqual(ctx.exception.code, 'ERR_SVN_DIRTY')
                self.assertTrue((proj / 'release' / 'v1.0' / 'PakManifest.json').is_file())
                self.assertTrue((proj / '.svn').is_dir())

            # 2) auto_commit=True 时自动提交 -> 复检干净 -> 落盘记录 -> 全删（含只读 .svn）
            with patch.object(SvnSlimBackend, 'check_status', side_effect=[dirty_report, clean_report]), \
                 patch.object(SvnSlimBackend, 'commit_dirty') as mock_commit:
                res = run_slim_execute(
                    {
                        'project_root': str(proj),
                        'categories': [CAT_SAVED, CAT_RELEASE, CAT_PROJECT_CONTENT, CAT_SVN_META],
                        'auto_commit': True,
                        'commit_message': 'commit release before slim',
                        'records_path': str(records_file),
                    }
                )
                mock_commit.assert_called_once()
                self.assertTrue(res['committed_before_slim'])
                self.assertFalse((proj / '.svn').exists())
                self.assertFalse((proj / 'Content').exists())
                self.assertFalse((proj / 'release').exists())

                # 验证删除前已持久化 SVN URL 到配置文件，便于全删后还原
                store = SlimRecordStore(records_file)
                rec = store.get_by_project_root(proj)
                self.assertIsNotNone(rec)
                self.assertEqual(rec.svn_url, 'https://svn.example.com/repos/DemoGame/trunk')

    def test_restore_branches_revert_only_vs_checkout(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            proj = _make_sample_project(base, with_svn=True)
            records_file = base / 'records.json'
            store = SlimRecordStore(records_file)
            store.upsert(
                SlimRecord(
                    id='rec1',
                    project_name='DemoGame',
                    local_project_root=str(proj),
                    svn_url='https://svn.example.com/repos/DemoGame/trunk',
                )
            )

            # 情况 A：保留 .svn -> 只执行本地 svn revert -R（绝不执行 svn update）
            captured_cmds: list[list[str]] = []

            def fake_run_svn(svn_exe, args, **kwargs):
                captured_cmds.append(list(args))
                return 0, '', ''

            with patch('plugins.oss_publisher.slimming.vcs_backend.find_svn_executable', return_value='svn.exe'), \
                 patch('plugins.oss_publisher.slimming.vcs_backend.run_svn_command', side_effect=fake_run_svn):
                res_a = run_slim_restore({'project_root': str(proj), 'records_path': str(records_file)})
                self.assertEqual(res_a['mode'], 'revert')
                self.assertTrue(any(cmd[0] == 'revert' and '-R' in cmd for cmd in captured_cmds))
                self.assertFalse(any(cmd[0] == 'update' for cmd in captured_cmds))

            # 情况 B：无 .svn（已全删）-> 按记录执行 svn checkout
            captured_cmds.clear()
            proj_deleted = base / 'DeletedGame'
            store.upsert(
                SlimRecord(
                    id='rec2',
                    project_name='DeletedGame',
                    local_project_root=str(proj_deleted),
                    svn_url='https://svn.example.com/repos/DeletedGame/trunk',
                )
            )
            with patch('plugins.oss_publisher.slimming.vcs_backend.find_svn_executable', return_value='svn.exe'), \
                 patch('plugins.oss_publisher.slimming.vcs_backend.run_svn_command', side_effect=fake_run_svn):
                res_b = run_slim_restore({'project_root': str(proj_deleted), 'records_path': str(records_file)})
                self.assertEqual(res_b['mode'], 'checkout')
                self.assertTrue(
                    any(
                        cmd[0] == 'checkout' and 'https://svn.example.com/repos/DeletedGame/trunk' in cmd
                        for cmd in captured_cmds
                    )
                )

    def test_cleanup_svn_uses_vacuum_pristines_and_reports_freed_bytes(self):
        self.assertEqual(parse_svn_version('1.14.3\n'), (1, 14, 3))
        with TemporaryDirectory() as tmp:
            proj = _make_sample_project(Path(tmp), with_svn=True)
            pristine = proj / '.svn' / 'pristine' / 'ab' / 'ab1234.svn-base'
            seen_args: list[list[str]] = []

            def fake_run_svn(svn_exe, args, **kwargs):
                seen_args.append(list(args))
                if args[0] == '--version':
                    return 0, '1.14.3\n', ''
                if args[0] == 'cleanup':
                    # 模拟 vacuum-pristines 清理掉了历史 pristine 文件
                    os.chmod(pristine, stat.S_IWRITE)
                    pristine.unlink()
                    return 0, '', ''
                return 0, '', ''

            with patch('plugins.oss_publisher.slimming.vcs_backend.find_svn_executable', return_value='svn.exe'), \
                 patch('plugins.oss_publisher.slimming.vcs_backend.run_svn_command', side_effect=fake_run_svn):
                res = run_slim_cleanup_svn({'project_root': str(proj), 'vacuum_pristines': True})
                self.assertTrue(res['used_vacuum_pristines'])
                self.assertEqual(res['freed_bytes'], 3072)
                self.assertTrue(any('cleanup' == c[0] and '--vacuum-pristines' in c for c in seen_args))

    def test_classify_svn_commit_error_and_commit_dirty_out_of_date_details(self):
        self.assertEqual(
            classify_svn_commit_error("svn: E170004: Directory '/' is out of date"),
            'out_of_date',
        )
        self.assertEqual(
            classify_svn_commit_error('svn: E155015: Aborting commit: remains in conflict'),
            'conflict',
        )
        self.assertEqual(
            classify_svn_commit_error("svn: E155004: Working copy locked; run 'svn cleanup'"),
            'locked',
        )
        self.assertEqual(classify_svn_commit_error('svn: E175002: Unexpected HTTP status 500'), 'commit_failed')

        with TemporaryDirectory() as tmp:
            proj = _make_sample_project(Path(tmp), with_svn=True)
            report = SvnCheckReport(
                vcs_type='svn',
                svn_exe='svn.exe',
                wc_root=str(proj),
                svn_url='https://svn.example.com/repos/DemoGame/trunk',
                clean=False,
                dirty_items=[
                    SvnDirtyItem(
                        path='.',
                        full_path=str(proj),
                        status='modified',
                        status_label='属性已修改',
                        in_release=False,
                    )
                ],
            )
            backend = SvnSlimBackend('svn.exe')
            err_msg = "svn: E170004: Commit failed (details follow):\nsvn: E170004: Directory '/' is out of date"
            with patch('plugins.oss_publisher.slimming.vcs_backend.run_svn_command', return_value=(1, '', err_msg)):
                with self.assertRaises(SlimError) as ctx:
                    backend.commit_dirty(report, 'test commit')
                self.assertEqual(ctx.exception.code, 'ERR_SVN_OUT_OF_DATE')
                self.assertIsInstance(ctx.exception.details, dict)
                self.assertEqual(ctx.exception.details['reason'], 'out_of_date')
                self.assertTrue(ctx.exception.details['needs_update'])
                self.assertEqual(ctx.exception.details['wc_root'], str(proj))

    def test_parse_svn_status_ignores_unversioned_plugin_build_caches(self):
        with TemporaryDirectory() as tmp:
            proj = _make_sample_project(Path(tmp), with_svn=True)
            rel_dir = proj / 'release'
            status_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
            <status>
              <target path="{proj}">
                <entry path="{proj / 'Plugins' / 'MyPlugin' / 'Intermediate' / 'Build' / 'foo.obj'}">
                  <wc-status item="unversioned" props="none"/>
                </entry>
                <entry path="{proj / 'Plugins' / 'MyPlugin' / 'Binaries' / 'Win64' / 'foo.dll'}">
                  <wc-status item="unversioned" props="none"/>
                </entry>
                <entry path="{proj / 'Plugins' / 'MyPlugin' / 'Source' / 'NewFile.cpp'}">
                  <wc-status item="unversioned" props="none"/>
                </entry>
              </target>
            </status>"""
            dirty, _ = parse_svn_status_xml(status_xml, proj, proj, rel_dir)
            self.assertEqual(len(dirty), 1)
            self.assertIn('NewFile.cpp', dirty[0].path)

    def test_run_slim_check_svn_preserves_existing_manifest_metadata(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            proj = _make_sample_project(base, with_svn=True)
            records_file = base / 'records.json'
            store = SlimRecordStore(records_file)
            store.upsert(
                SlimRecord(
                    id='rec_keep',
                    project_name='DemoGame',
                    local_project_root=str(proj),
                    svn_url='https://svn.example.com/repos/DemoGame/trunk',
                    manifest_backup_path=str(base / 'backup' / 'PakManifest.json'),
                    last_manifest_version='1.05',
                )
            )
            clean_report = SvnCheckReport(
                vcs_type='svn',
                svn_exe='svn.exe',
                wc_root=str(proj),
                svn_url='https://svn.example.com/repos/DemoGame/trunk',
                repo_root='https://svn.example.com/repos/DemoGame',
                revision='42',
                clean=True,
            )
            with patch.object(SvnSlimBackend, 'check_status', return_value=clean_report):
                res = run_slim_check_svn({'project_root': str(proj), 'records_path': str(records_file)})
            self.assertTrue(res['ok'])
            reloaded = SlimRecordStore(records_file).get_by_project_root(proj)
            self.assertIsNotNone(reloaded)
            self.assertEqual(reloaded.last_revision, '42')
            self.assertEqual(reloaded.last_manifest_version, '1.05')
            self.assertEqual(reloaded.manifest_backup_path, str(base / 'backup' / 'PakManifest.json'))


class OssSlimmingGuiTests(unittest.TestCase):
    def test_oss_page_has_slimming_tab_interactive_headers_and_optional_vcs_button(self):
        ctx_without_vcs = PluginContext(ROOT)
        page1 = OssPublisherPage(ctx_without_vcs)
        self.addCleanup(page1.shutdown)

        tab_titles = [page1.tabs.tabText(i) for i in range(page1.tabs.count())]
        self.assertEqual(tab_titles, ['本地打包', '发布参数', '存储与凭证', '项目瘦身'])
        self.assertFalse(page1.slimming_tab.open_vcs_btn.isVisible())
        self.assertTrue(page1.slimming_tab.preserve_pak_manifest_checkbox.isChecked())
        self.assertEqual(
            page1.slimming_tab.category_table.horizontalHeader().sectionResizeMode(0),
            QHeaderView.ResizeMode.Interactive,
        )
        self.assertEqual(
            page1.slimming_tab.records_table.horizontalHeader().sectionResizeMode(0),
            QHeaderView.ResizeMode.Interactive,
        )

        # 有 vcs.checker 服务时显示联动按钮
        ctx_with_vcs = PluginContext(ROOT)
        ctx_with_vcs.register_service('vcs.checker', object(), owner_id='vcs.manager')
        page2 = OssPublisherPage(ctx_with_vcs)
        self.addCleanup(page2.shutdown)
        self.assertFalse(page2.slimming_tab.open_vcs_btn.isHidden())

    def test_dirty_svn_commit_dialog_renders_and_uses_interactive_headers(self):
        report = SvnCheckReport(
            vcs_type='svn',
            wc_root='D:/Proj',
            svn_url='https://svn.example.com/Proj/trunk',
            clean=False,
            dirty_items=[
                SvnDirtyItem('release/v1/a.pak', 'D:/Proj/release/v1/a.pak', 'unversioned', '未纳入版本控制 (?)', True),
                SvnDirtyItem('Content/a.uasset', 'D:/Proj/Content/a.uasset', 'modified', '已修改 (M)', False),
            ],
            release_dirty_count=1,
        )
        dlg = DirtySvnCommitDialog(report)
        self.addCleanup(dlg.close)
        self.assertEqual(dlg.table.rowCount(), 2)
        self.assertEqual(
            dlg.table.horizontalHeader().sectionResizeMode(0),
            QHeaderView.ResizeMode.Interactive,
        )
        self.assertTrue(bool(dlg.commit_message))

    def test_commit_failure_prompts_update_and_jumps_to_vcs_checker_on_yes(self):
        vcs_service = MagicMock()
        ctx = PluginContext(ROOT)
        ctx.register_service('vcs.checker', vcs_service, owner_id='vcs.manager')
        page = OssPublisherPage(ctx)
        self.addCleanup(page.shutdown)
        tab = page.slimming_tab
        tab._current_op = 'slim_execute'
        tab._get_target_info = lambda: {
            'project_root': 'F:/UnrealProject/BJ_JiuKeShu',
            'release_dir': 'F:/UnrealProject/BJ_JiuKeShu/Release',
            'project_name': 'BJ_JiuKeShu',
            'preset_id': '',
        }

        event = {
            'event': 'error',
            'code': 'ERR_SVN_OUT_OF_DATE',
            'message': "执行 svn commit 失败：svn: E170004: Directory '/' is out of date",
            'details': {
                'reason': 'out_of_date',
                'needs_update': True,
                'wc_root': 'F:/UnrealProject/BJ_JiuKeShu',
                'raw_error': "svn: E170004: Directory '/' is out of date",
            },
        }

        # 点击「是」→ 自动跳转到 SVN 仓库检查面板
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes) as mock_q:
            tab._on_worker_event(event)
            mock_q.assert_called_once()
            self.assertIn('更新', mock_q.call_args[0][1])
            self.assertIn('SVN 仓库检查', mock_q.call_args[0][2])
            vcs_service.open_repo_checker.assert_called_once_with(
                'F:/UnrealProject/BJ_JiuKeShu',
                'BJ_JiuKeShu',
                parent=tab,
            )

        # 点击「否」→ 不打开仓库检查面板
        vcs_service.open_repo_checker.reset_mock()
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No):
            tab._on_worker_event(event)
            vcs_service.open_repo_checker.assert_not_called()

    def test_commit_failure_without_vcs_service_falls_back_to_warning(self):
        ctx_without_vcs = PluginContext(ROOT)
        page = OssPublisherPage(ctx_without_vcs)
        self.addCleanup(page.shutdown)
        tab = page.slimming_tab
        tab._current_op = 'slim_execute'

        event = {
            'event': 'error',
            'code': 'ERR_SVN_COMMIT',
            'message': '执行 svn commit 失败：svn: E170004: out of date',
            'details': {
                'reason': 'out_of_date',
                'needs_update': True,
                'wc_root': 'F:/UnrealProject/BJ_JiuKeShu',
                'raw_error': 'svn: E170004: out of date',
            },
        }
        with patch.object(QMessageBox, 'warning') as mock_warn, \
             patch.object(QMessageBox, 'question') as mock_q:
            tab._on_worker_event(event)
            mock_q.assert_not_called()
            mock_warn.assert_called_once()
            self.assertIn('SVN Update', mock_warn.call_args[0][2])


if __name__ == '__main__':
    unittest.main()
