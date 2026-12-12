"""验证 OSS 本地/云端双选并行存储、AutoPack 一键初始化预设与 bat 白名单规则。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QDialog

from launcher.plugin_api import PluginContext
from plugins.auto_pack.page import AutoPackPage, QuickInitAutoPackDialog
from plugins.oss_publisher.config_store import ConfigStore
from plugins.oss_publisher.core.storage import FSStore
from plugins.oss_publisher.page import OssPublisherPage
from plugins.oss_publisher.service import OssPublisherService, resolve_local_patch_path
from plugins.oss_publisher.worker import execute, make_stores, resolve_storage_targets


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_release(tmp_path: Path) -> Path:
    rel = tmp_path / 'Release'
    (rel / 'Demo' / 'Content' / 'Paks').mkdir(parents=True)
    (rel / 'Demo.exe').write_bytes(b'MZ' + b'\x00' * 32)
    (rel / 'Demo' / 'Content' / 'Paks' / 'Base_P.pak').write_bytes(b'pak-content-v1')
    (rel / 'PakManifest.json').write_text(json.dumps({
        'schema': 2,
        'project': 'Demo',
        'version': '1.0.0',
        'mode': 'pak',
        'split_size_mb': 256,
        'paks': [
            {
                'id': 'Base_P',
                'role': 'base',
                'artifacts': ['Demo/Content/Paks/Base_P.pak'],
                'files': {},
            }
        ],
    }), encoding='utf-8')
    return rel


class TestOssDualStoreAndQuickInit(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_qapp()

    def test_upload_local_version(self):
        from PySide6.QtWidgets import QMessageBox
        from plugins.oss_publisher.core import contract as c
        from plugins.oss_publisher.core.publisher import PublishConfig, publish_release
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            local, cloud = FSStore(root / 'local'), FSStore(root / 'cloud')
            publish_release(local, PublishConfig(_make_release(root), version='1.0.0', prefix='Demo'))
            page = OssPublisherPage(PluginContext(project_root=root), storage=root / 'ui.json')
            try:
                page.tabs.setCurrentIndex(1)
                page.tabs.setCurrentIndex(0)
                page.fields['local_store_dir'].setText(str(local.root))
                params = dict(prefix='Demo', channel='stable', bucket='test', force=False,
                              skip_latest=True, enable_cloud_store=True)
                with patch('PySide6.QtWidgets.QInputDialog.getItem', return_value=('1.0.0', True)) as pick, \
                     patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
                    self.assertTrue(page._select_local_version(params))
                    self.assertEqual(pick.call_args.args[3], ['1.0.0'])
                with patch('plugins.oss_publisher.worker.make_cloud_store', return_value=cloud):
                    execute('upload_local', params, lambda e: None, threading.Event())
                key = 'Demo/manifests/1.0.0.json'
                self.assertEqual(cloud.get_bytes(key), local.get_bytes(key))
                self.assertIsNone(cloud.head('Demo/' + c.latest_key_for_channel('stable')))
                for record in c.load_json(local.get_bytes(key))['files']:
                    obj = 'Demo/' + record['object_key']
                    self.assertEqual(cloud.get_bytes(obj), local.get_bytes(obj))
            finally:
                page.shutdown()

    def test_config_store_legacy_and_dual_flags(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            storage = tmp_path / 'oss.json'
            storage.write_text(json.dumps({
                'schema_version': 1,
                'last_preset_id': 'p1',
                'presets': [
                    {'id': 'p1', 'preset_name': 'LocalLegacy', 'local_store_dir': str(tmp_path / 'local')},
                    {'id': 'p2', 'preset_name': 'CloudLegacy', 'bucket': 'my-bucket'},
                ],
            }), encoding='utf-8')
            store = ConfigStore(storage)
            self.assertFalse(store.storage_error)
            by_id = {p['id']: p for p in store.presets}
            self.assertTrue(by_id['p1']['enable_local_store'])
            self.assertFalse(by_id['p1']['enable_cloud_store'])
            self.assertFalse(by_id['p2']['enable_local_store'])
            self.assertTrue(by_id['p2']['enable_cloud_store'])

            store.presets.append({
                'id': 'p3',
                'preset_name': 'Dual',
                'enable_local_store': True,
                'enable_cloud_store': True,
                'local_store_dir': str(tmp_path / 'local2'),
                'bucket': 'dual-bucket',
            })
            store.save()
            reloaded = ConfigStore(storage)
            dual = next(p for p in reloaded.presets if p['id'] == 'p3')
            self.assertTrue(dual['enable_local_store'])
            self.assertTrue(dual['enable_cloud_store'])
            self.assertEqual(dual['local_store_dir'], str(tmp_path / 'local2'))

    def test_worker_storage_targets_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(resolve_storage_targets({'local_store': td}), (True, False))
            self.assertEqual(resolve_storage_targets({'bucket': 'b'}), (False, True))
            self.assertEqual(
                resolve_storage_targets({'enable_local_store': True, 'enable_cloud_store': True, 'local_store': td}),
                (True, True),
            )
            self.assertEqual(resolve_storage_targets({'enable_local_store': False, 'enable_cloud_store': False}), (False, False))

            with self.assertRaisesRegex(ValueError, '本地存储目录'):
                make_stores({'enable_local_store': True, 'enable_cloud_store': False, 'local_store': ''})

            with self.assertRaisesRegex(ValueError, '至少启用'):
                make_stores({'enable_local_store': False, 'enable_cloud_store': False})

    def test_worker_publish_dual_stores_parallel(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            release_dir = _make_release(tmp_path)
            local_dir = tmp_path / 'local_store'
            cloud_dir = tmp_path / 'mock_cloud_store'
            events = []

            with patch('plugins.oss_publisher.worker.make_cloud_store', return_value=FSStore(cloud_dir)):
                result = execute(
                    'publish',
                    {
                        'release_dir': str(release_dir),
                        'project_name': 'Demo',
                        'prefix': 'Demo',
                        'version': '1.0.0',
                        'channel': 'stable',
                        'enable_local_store': True,
                        'enable_cloud_store': True,
                        'local_store': str(local_dir),
                    },
                    events.append,
                    threading.Event(),
                )

            self.assertEqual(result['targets'], ['local', 'cloud'])
            self.assertIn('local', result['target_results'])
            self.assertIn('cloud', result['target_results'])
            self.assertTrue((local_dir / 'Demo' / 'channels' / 'stable' / 'latest.json').is_file())
            self.assertTrue((cloud_dir / 'Demo' / 'channels' / 'stable' / 'latest.json').is_file())

            with patch('plugins.oss_publisher.worker.make_cloud_store', return_value=FSStore(cloud_dir)):
                verified = execute(
                    'verify',
                    {
                        'prefix': 'Demo',
                        'channel': 'stable',
                        'enable_local_store': True,
                        'enable_cloud_store': True,
                        'local_store': str(local_dir),
                    },
                    events.append,
                    threading.Event(),
                )
            self.assertTrue(verified['ok'])
            self.assertEqual(verified['targets'], ['local', 'cloud'])

    def test_oss_page_dual_checkboxes_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            ctx = PluginContext(project_root=tmp_path)
            page = OssPublisherPage(ctx, storage=tmp_path / 'oss_ui.json')
            try:
                self.assertFalse(page.local_mode.isChecked())
                self.assertTrue(page.cloud_mode.isChecked())
                self.assertFalse(page.fields['local_store_dir'].isEnabled())
                self.assertTrue(page.storage_provider.isEnabled())

                page.local_mode.setChecked(True)
                self.assertTrue(page.fields['local_store_dir'].isEnabled())
                self.assertTrue(page.storage_provider.isEnabled())
                self.assertIn('并行发布', page.credential_hint.text())

                page.fields['local_store_dir'].setText('')
                with self.assertRaisesRegex(ValueError, '本地存储目录'):
                    page.params()

                local_dir = str(tmp_path / 'local_out')
                page.fields['local_store_dir'].setText(local_dir)
                params = page.params()
                self.assertTrue(params['enable_local_store'])
                self.assertTrue(params['enable_cloud_store'])
                self.assertEqual(params['local_store'], local_dir)

                page.local_mode.setChecked(False)
                preset = page._current_preset()
                self.assertFalse(preset['enable_local_store'])
                self.assertTrue(preset['enable_cloud_store'])
                self.assertEqual(preset['local_store_dir'], local_dir)
            finally:
                page.close()

    def test_quick_init_preset_service_and_autopack_dialog(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            storage = tmp_path / 'oss_quick.json'
            proj_dir = tmp_path / 'MyGame'
            proj_dir.mkdir()
            (proj_dir / 'MyGame.uproject').write_text('{}', encoding='utf-8')
            expected_local_dir = str(tmp_path / 'ReleaseTEST')

            with patch.dict(os.environ, {'LOCAPACHPATH': expected_local_dir}, clear=False):
                self.assertEqual(resolve_local_patch_path(), expected_local_dir)
                svc = OssPublisherService(lambda: None, storage=storage)
                created = svc.create_quick_preset('https://desktop-s1pa6na:8443/svn/TEST', str(proj_dir))
                preset = created['preset']
                self.assertEqual(preset['svn_url'], 'https://desktop-s1pa6na:8443/svn/TEST')
                self.assertEqual(preset['project_root'], str(proj_dir))
                self.assertEqual(preset['shader_formats'], ['SM6'])
                self.assertEqual(preset['pack_mode'], 'io')
                self.assertEqual(preset['split_pak_size_mb'], 256)
                self.assertEqual(preset['io_compression_format'], 'Zlib')
                self.assertEqual(preset['pack_strategy'], 'patch')
                self.assertTrue(preset['enable_local_store'])
                self.assertFalse(preset['enable_cloud_store'])
                self.assertEqual(preset['local_store_dir'], expected_local_dir)

                ctx = PluginContext(project_root=tmp_path)
                ctx.register_service('oss.publisher', svc)
                page = AutoPackPage(ctx, storage=tmp_path / 'autopack.json')
                try:
                    self.assertTrue(page.quick_init_button.isEnabled())

                    def fake_exec(dlg):
                        dlg.svn_url_edit.setText('https://desktop-s1pa6na:8443/svn/TEST2')
                        dlg.project_root_edit.setText(str(tmp_path / 'NewProj'))
                        return QDialog.DialogCode.Accepted

                    with patch.object(QuickInitAutoPackDialog, 'exec', fake_exec):
                        page.quick_init_preset()

                    selected = page._selected_preset()
                    self.assertEqual(selected['svn_url'], 'https://desktop-s1pa6na:8443/svn/TEST2')
                    self.assertEqual(selected['shader_formats'], ['SM6'])
                    self.assertEqual(selected['pack_mode'], 'io')
                    self.assertEqual(selected['split_pak_size_mb'], 256)
                    self.assertEqual(selected['io_compression_format'], 'Zlib')
                    self.assertEqual(selected['pack_strategy'], 'patch')
                    self.assertTrue(selected['enable_local_store'])
                    self.assertFalse(selected['enable_cloud_store'])
                    self.assertEqual(selected['local_store_dir'], expected_local_dir)
                finally:
                    page.shutdown()
                    page.close()

    def test_autopack_quick_init_disabled_without_oss_service(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            ctx = PluginContext(project_root=tmp_path)
            page = AutoPackPage(ctx, storage=tmp_path / 'autopack_no_oss.json')
            try:
                self.assertFalse(page.quick_init_button.isEnabled())
            finally:
                page.shutdown()
                page.close()

    def test_bat_scripts_include_pak_manifest_and_gbk_encoding(self) -> None:
        root = Path(__file__).resolve().parents[1]
        svn_text = (root / 'ue_svn_ignore_v1.1.bat').read_bytes().decode('gbk')
        self.assertIn('call :KEEP_ADD "Release\\PakManifest.json"', svn_text)
        self.assertIn('if /i "!NM!"=="Release" exit /b 0', svn_text)

        git_text = (root / 'ue_git_ignore_v1.1.bat').read_bytes().decode('gbk')
        self.assertIn('!/Release/PakManifest.json', git_text)
        self.assertIn('Release/PakManifest.json', git_text)


if __name__ == '__main__':
    unittest.main()
