import base64
import hashlib
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QHeaderView

from plugins.oss_publisher.config_store import ConfigStore
from plugins.oss_publisher.core import contract as c
from plugins.oss_publisher.core.dogecloud_store import (
    DogeCloudConfig, DogeCloudStore, _ensure_delete_objects_content_md5,
)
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

    def test_delete_objects_content_md5_hook_computes_md5_and_strips_crc32(self):
        body = b'<Delete><Quiet>true</Quiet><Object><Key>Demo/a.pak</Key></Object></Delete>'
        expected_md5 = base64.b64encode(hashlib.md5(body).digest()).decode('ascii')
        request = SimpleNamespace(
            body=body,
            headers={
                'X-Amz-Checksum-CRC32': 'AAAAAA==',
                'x-amz-sdk-checksum-algorithm': 'CRC32',
            },
        )
        _ensure_delete_objects_content_md5(request)
        self.assertEqual(request.headers['Content-MD5'], expected_md5)
        self.assertNotIn('X-Amz-Checksum-CRC32', request.headers)
        self.assertNotIn('x-amz-sdk-checksum-algorithm', request.headers)

        # Existing Content-MD5 should not be overwritten, while CRC32 headers are still stripped.
        existing = SimpleNamespace(
            body=body,
            headers={'content-md5': 'custom-md5==', 'x-amz-checksum-crc32': 'BBBBBB=='},
        )
        _ensure_delete_objects_content_md5(existing)
        self.assertEqual(existing.headers['content-md5'], 'custom-md5==')
        self.assertNotIn('x-amz-checksum-crc32', existing.headers)

    def test_dogecloud_connection_registers_delete_objects_md5_hook(self):
        registered = []
        delete_calls = []

        class FakeEvents:
            def register(self, event_name, handler):
                registered.append((event_name, handler))

        class FakeClient:
            meta = SimpleNamespace(events=FakeEvents())

            def delete_objects(self, **kwargs):
                delete_calls.append(kwargs)
                return {'Errors': [{'Key': 'Demo/b.pak'}]}

        store = object.__new__(DogeCloudStore)
        store.config = DogeCloudConfig(bucket='demo', access_key='ak', secret_key='sk')
        store._lock = threading.RLock()
        store._secrets = {'ak', 'sk'}
        store._client = None
        store._bucket = ''
        store._expired_at = 0
        store._client_error = RuntimeError
        store._upload_error = RuntimeError
        store._config_cls = lambda **kwargs: kwargs
        store._checksum_options = {'request_checksum_calculation': 'when_required'}
        store._make_client = lambda *_args, **_kwargs: FakeClient()
        store._fetch_token = lambda: (
            ('tmp-ak', 'tmp-sk', 'tmp-token'),
            int(time.time()) + 3600,
            [{'name': 'demo', 's3Bucket': 's3-demo', 's3Endpoint': 'https://cos.ap-shanghai.myqcloud.com'}],
        )

        failed = store.delete_objects(['Demo/a.pak', 'Demo/b.pak'])
        self.assertEqual(failed, ['Demo/b.pak'])
        self.assertEqual(registered, [('before-sign.s3.DeleteObjects', _ensure_delete_objects_content_md5)])
        self.assertEqual(len(delete_calls), 1)
        self.assertEqual(delete_calls[0]['Bucket'], 's3-demo')
        self.assertEqual(
            delete_calls[0]['Delete'],
            {'Objects': [{'Key': 'Demo/a.pak'}, {'Key': 'Demo/b.pak'}], 'Quiet': True},
        )


if __name__ == '__main__':
    unittest.main()
