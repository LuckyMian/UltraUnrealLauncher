import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QHeaderView

from plugins.oss_publisher.config_store import ConfigStore
from plugins.oss_publisher.core import contract as c
from plugins.oss_publisher.core.remote_ops import (
    execute_remote_delete, execute_remote_prune, plan_remote_delete, plan_remote_prune,
)
from plugins.oss_publisher.core.storage import FSStore, MemStore, PutOptions
from plugins.oss_publisher.page import OssPublisherPage
from plugins.oss_publisher.remote_dialog import RemoteMaintenanceDialog


class Context:
    def __init__(self, root):
        self.project_root = root
        self.logs = []
        self.statuses = []

    def append_log(self, *args):
        self.logs.append(args)

    def show_status(self, text):
        self.statuses.append(text)


class RemoteManagementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def release_store(self):
        store = MemStore()
        digest = hashlib.sha256(b'shared').hexdigest()
        old_digest = hashlib.sha256(b'old').hexdigest()
        current_file = c.ManifestFile('Game.exe', 6, digest, c.object_key_for_sha256(digest), 'executable')
        manifest = c.Manifest(
            project_name='Demo', version='2', channel='stable', created_at='2024-01-01T00:00:00Z',
            app=c.AppInfo(game_exe='Game.exe', project_dir='Demo', paks_dir='Demo'),
            packaging=c.PackagingInfo(pack_mode='pak', pak_count=0), total_files=1, total_size=6,
            files=[current_file],
        )
        raw = c.marshal_canonical_json(manifest)
        latest = c.LatestInfo(
            project_name='Demo', channel='stable', version='2', pack_mode='pak', game_exe='Game.exe',
            manifest_key='manifests/2.json', manifest_sha256=hashlib.sha256(raw).hexdigest(),
            manifest_size=len(raw), published_at='2024-01-01T00:00:00Z',
        )
        json_opts = PutOptions('application/json', 'public')
        binary_opts = PutOptions('application/octet-stream', 'immutable')
        store.put_bytes('Demo/' + current_file.object_key, b'shared', binary_opts)
        store.put_bytes('Demo/manifests/2.json', raw, json_opts)
        store.put_bytes('Demo/channels/stable/latest.json', c.marshal_canonical_json(latest), json_opts)
        old_key = c.object_key_for_sha256(old_digest)
        store.put_bytes('Demo/manifests/1.json', b'old-manifest', json_opts)
        store.put_bytes('Demo/' + old_key, b'old', binary_opts)
        store.put_bytes('Demo/custom.txt', b'keep', json_opts)
        return store, current_file, old_key

    def test_default_and_legacy_provider(self):
        result = ConfigStore._clean([{'id': 'new'}, {'id': 'old', 'storage_provider': 'aliyun_oss'}])
        self.assertEqual(result[0]['storage_provider'], 'dogecloud')
        self.assertEqual(result[1]['storage_provider'], 'aliyun_oss')

    def test_delete_validates_prefix_and_removes_everything(self):
        store = MemStore()
        opts = PutOptions('application/octet-stream', 'public')
        store.put_bytes('Demo/a', b'1', opts)
        store.put_bytes('Demo/b', b'22', opts)
        plan = plan_remote_delete(store, '/Demo/')
        self.assertEqual(plan.total_objects, 2)
        with self.assertRaises(ValueError) as raised:
            plan_remote_delete(store, '///')
        self.assertEqual(raised.exception.code, 'ERR_INVALID_ARGS')
        result = execute_remote_delete(store, 'Demo', batch_size=1)
        self.assertTrue(result.to_dict()['ok'])
        self.assertEqual(store.list_objects('Demo/'), [])

    def test_prune_keeps_latest_shared_object_and_custom_file(self):
        store, current_file, old_key = self.release_store()
        plan = plan_remote_prune(store, 'Demo')
        self.assertEqual(plan.delete_manifest_keys, ['Demo/manifests/1.json'])
        self.assertEqual(plan.delete_object_keys, ['Demo/' + old_key])
        self.assertNotIn('Demo/custom.txt', plan.delete_object_keys)
        result = execute_remote_prune(store, 'Demo', batch_size=1)
        self.assertEqual(result.deleted_manifest_objects, 1)
        self.assertEqual(result.deleted_object_objects, 1)
        self.assertIsNotNone(store.head('Demo/' + current_file.object_key))
        self.assertIsNone(store.head('Demo/' + old_key))
        self.assertIsNotNone(store.head('Demo/custom.txt'))

    def test_prune_blocks_missing_or_corrupt_latest(self):
        store = MemStore()
        store.put_bytes('Demo/channels/stable/latest.json', b'{}', PutOptions('application/json', 'public'))
        with self.assertRaises(ValueError) as raised:
            plan_remote_prune(store, 'Demo')
        self.assertEqual(raised.exception.code, 'ERR_INTEGRITY')
        with self.assertRaises(ValueError) as raised:
            plan_remote_prune(MemStore(), 'Demo')
        self.assertEqual(raised.exception.code, 'ERR_REMOTE_NO_LATEST')

    def test_fs_store_sidecar_and_empty_directory_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = FSStore(tmp)
            store.put_bytes('Demo/nested/a.bin', b'abc', PutOptions('application/octet-stream', 'public'))
            self.assertEqual([x.key for x in store.list_objects('Demo/')], ['Demo/nested/a.bin'])
            store.delete_objects(['Demo/nested/a.bin'])
            self.assertEqual(store.list_objects('Demo/'), [])
            self.assertTrue(Path(tmp).exists())
            self.assertFalse((Path(tmp) / 'Demo').exists())

    def test_dialog_default_and_interactive_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            context = Context(Path(tmp))
            with mock.patch.object(OssPublisherPage, '_refresh_engines', lambda self: None):
                page = OssPublisherPage(context, storage=Path(tmp) / 'settings.json')
            dialog = RemoteMaintenanceDialog('prune', page)
            self.addCleanup(dialog.close)
            self.assertEqual(page.storage_provider.currentData(), 'dogecloud')
            self.assertEqual(dialog.table.horizontalHeader().sectionResizeMode(0), QHeaderView.ResizeMode.Interactive)
            page.close()


if __name__ == '__main__':
    unittest.main()
