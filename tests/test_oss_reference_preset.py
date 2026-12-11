"""验证 OSS 独立参考预设（默认模板）与「从参考预设新建」完整链路。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from launcher.plugin_api import PluginContext
from plugins.oss_publisher.config_store import (
    ConfigStore,
    DEFAULT_REFERENCE_PROJECT_ROOT,
    default_reference_preset,
    extract_project_name_from_svn_url,
    materialize_preset_from_reference,
)
from plugins.oss_publisher.page import (
    CreateFromReferencePresetDialog,
    OssPublisherPage,
    ReferencePresetDialog,
)
from plugins.oss_publisher.service import OssPublisherService


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class TestOssReferencePreset(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_qapp()

    def test_extract_project_name_from_svn_url(self) -> None:
        self.assertEqual(
            extract_project_name_from_svn_url('https://desktop-s1pa6na:8443/svn/TEST'),
            'TEST',
        )
        self.assertEqual(
            extract_project_name_from_svn_url('https://desktop-s1pa6na:8443/svn/TEST/'),
            'TEST',
        )
        self.assertEqual(
            extract_project_name_from_svn_url('svn://192.168.1.10/repos/My%20Game/'),
            'My Game',
        )
        for bad in ('', '   ', 'https://desktop-s1pa6na:8443/', 'https://host/svn/..', 'https://host/svn/a*b'):
            with self.assertRaises(ValueError):
                extract_project_name_from_svn_url(bad)

    def test_config_store_reference_preset_compat_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            storage = Path(td) / 'oss_publisher.json'
            storage.write_text(json.dumps({
                'schema_version': 1,
                'last_preset_id': 'p1',
                'presets': [{'id': 'p1', 'preset_name': 'Existing'}],
            }), encoding='utf-8')

            store = ConfigStore(storage)
            self.assertFalse(store.storage_error)
            self.assertEqual(store.reference_preset['project_root'], DEFAULT_REFERENCE_PROJECT_ROOT)
            self.assertTrue(store.reference_preset['enable_local_store'])
            self.assertTrue(store.reference_preset['enable_cloud_store'])

            store.reference_preset['project_root'] = r'D:\UEProjects\*'
            store.reference_preset['enable_cloud_store'] = False
            store.reference_preset['DOGECLOUD_SECRET_KEY'] = 'should-not-persist'
            store.save()

            reloaded = ConfigStore(storage)
            self.assertEqual(reloaded.reference_preset['project_root'], r'D:\UEProjects\*')
            self.assertFalse(reloaded.reference_preset['enable_cloud_store'])
            self.assertNotIn('DOGECLOUD_SECRET_KEY', reloaded.reference_preset)
            self.assertEqual(len(reloaded.presets), 1)
            self.assertEqual(reloaded.presets[0]['preset_name'], 'Existing')

    def test_materialize_preset_from_reference(self) -> None:
        ref = default_reference_preset()
        preset = materialize_preset_from_reference(
            ref,
            'https://desktop-s1pa6na:8443/svn/TEST',
            existing_names={'TEST'},
            default_local_store_dir=r'E:\LocalPatchStore',
        )
        self.assertEqual(preset['svn_url'], 'https://desktop-s1pa6na:8443/svn/TEST')
        self.assertEqual(preset['project_root'], r'F:\UnrealProject\TEST')
        self.assertEqual(preset['release_dir'], r'F:\UnrealProject\TEST\Release')
        self.assertEqual(preset['project_name'], 'TEST')
        self.assertEqual(preset['prefix'], 'TEST')
        self.assertEqual(preset['preset_name'], 'TEST (2)')
        self.assertTrue(preset['enable_local_store'])
        self.assertTrue(preset['enable_cloud_store'])
        self.assertEqual(preset['local_store_dir'], r'E:\LocalPatchStore')

        # 自定义带 * 模板 & 关闭云端存储
        custom_ref = {
            **ref,
            'release_dir': r'G:\Releases\*_Win64',
            'preset_name': '*_Shipping',
            'enable_cloud_store': False,
            'enable_local_store': True,
        }
        custom = materialize_preset_from_reference(custom_ref, 'https://host/svn/GameA')
        self.assertEqual(custom['release_dir'], r'G:\Releases\GameA_Win64')
        self.assertEqual(custom['preset_name'], 'GameA_Shipping')
        self.assertFalse(custom['enable_cloud_store'])
        self.assertTrue(custom['enable_local_store'])

    def test_service_and_ui_create_from_reference_preset(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            storage = tmp_path / 'oss.json'
            ctx = PluginContext(project_root=tmp_path)
            with patch.dict(os.environ, {'LOCAPACHPATH': r'E:\PatchCache'}, clear=False):
                page = OssPublisherPage(ctx, storage=storage)
                try:
                    btn_texts = [btn.text() for btn in page.preset_buttons]
                    self.assertIn('从参考预设新建…', btn_texts)
                    self.assertIn('参考预设设置…', btn_texts)

                    # 验证服务层不影响 list_presets()
                    svc = OssPublisherService(lambda: page, storage=storage)
                    self.assertEqual(svc.list_presets(), [])

                    # 弹窗编辑参考预设
                    ref_dlg = ReferencePresetDialog(page)
                    self.assertEqual(ref_dlg.fields['project_root'].text(), DEFAULT_REFERENCE_PROJECT_ROOT)
                    self.assertTrue(ref_dlg.local_mode.isChecked())
                    self.assertTrue(ref_dlg.cloud_mode.isChecked())
                    ref_dlg.fields['bucket'].setText('my-oss-bucket')
                    ref_dlg._save_and_accept()

                    # 弹窗从参考预设新建（方案 A：直接保存并选中）
                    create_dlg = CreateFromReferencePresetDialog(page)
                    create_dlg.svn_url_edit.setText('https://desktop-s1pa6na:8443/svn/TEST')
                    self.assertIn(r'F:\UnrealProject\TEST', create_dlg.preview_label.text())
                    self.assertIn(r'F:\UnrealProject\TEST\Release', create_dlg.preview_label.text())
                    create_dlg._create_and_accept()

                    self.assertEqual(len(page.config.presets), 1)
                    created = page.config.presets[0]
                    self.assertEqual(created['preset_name'], 'TEST')
                    self.assertEqual(created['project_name'], 'TEST')
                    self.assertEqual(created['project_root'], r'F:\UnrealProject\TEST')
                    self.assertEqual(created['release_dir'], r'F:\UnrealProject\TEST\Release')
                    self.assertEqual(created['bucket'], 'my-oss-bucket')
                    self.assertEqual(created['local_store_dir'], r'E:\PatchCache')
                    self.assertTrue(created['enable_local_store'])
                    self.assertTrue(created['enable_cloud_store'])
                    self.assertEqual(page.presets.currentData(), created['id'])
                finally:
                    page.shutdown()
