from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from plugins.oss_publisher.core import contract as c
from plugins.oss_publisher.core.options import ScanOptions, ScanValidationError
from plugins.oss_publisher.core.publisher import PublishConfig, PublishError, publish_release
from plugins.oss_publisher.core.scanner import scan_dir
from plugins.oss_publisher.core.storage import MemStore, PutOptions
from plugins.oss_publisher.packer.manifest import PakManifest
from plugins.oss_publisher.slimming.models import CAT_RELEASE, SlimRecord, SvnCheckReport
from plugins.oss_publisher.slimming.operations import run_slim_execute, run_slim_restore
from plugins.oss_publisher.slimming.store import SlimRecordStore
from plugins.oss_publisher.slimming.vcs_backend import SvnSlimBackend


class ManifestPreserveTests(unittest.TestCase):
    def test_release_slim_preserves_and_backs_up_manifest_and_restore_recovers_it(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            project = base / 'DemoGame'
            release = project / 'release'
            release.mkdir(parents=True)
            project.mkdir(exist_ok=True)
            manifest = release / 'PakManifest.json'
            manifest.write_text(json.dumps({'schema': 2, 'version': '1.07'}), encoding='utf-8')
            (release / 'large.pak').write_bytes(b'x' * 1024)
            records = base / 'records.json'
            clean_report = SvnCheckReport(
                vcs_type='svn',
                svn_url='https://svn.example/repos/DemoGame/trunk',
                repo_root='https://svn.example/repos/DemoGame',
                revision='42',
                clean=True,
            )
            with patch.object(SvnSlimBackend, 'check_status', return_value=clean_report):
                result = run_slim_execute({
                    'project_root': str(project),
                    'categories': [CAT_RELEASE],
                    'records_path': str(records),
                })
            self.assertTrue(result['ok'])
            self.assertTrue(manifest.is_file())
            self.assertFalse((release / 'large.pak').exists())
            record = SlimRecordStore(records).get_by_project_root(project)
            self.assertIsNotNone(record)
            self.assertEqual(record.last_manifest_version, '1.07')
            backup = Path(record.manifest_backup_path)
            self.assertTrue(backup.is_file())
            self.assertEqual(backup.read_bytes(), b'{"schema": 2, "version": "1.07"}')

            manifest.unlink()
            with patch.object(SvnSlimBackend, 'restore_via_checkout', return_value={'mode': 'checkout'}):
                restored = run_slim_restore({
                    'project_root': str(project),
                    'records_path': str(records),
                    'svn_url': clean_report.svn_url,
                })
            self.assertTrue(restored['manifest_restored'])
            self.assertIn('恢复 PakManifest.json', restored['manifest_restore_message'])
            self.assertEqual(json.loads(manifest.read_text(encoding='utf-8'))['version'], '1.07')

    def test_slim_record_old_dict_is_backward_compatible(self):
        record = SlimRecord.from_dict({'id': 'r', 'project_name': 'Demo', 'local_project_root': 'D:/Demo'})
        self.assertEqual(record.manifest_backup_path, '')
        self.assertEqual(record.last_manifest_version, '')


class RemoteReuseTests(unittest.TestCase):
    def _release(self, root: Path) -> tuple[Path, bytes, str]:
        release = root / 'Release'
        paks = release / 'Demo' / 'Content' / 'Paks'
        paks.mkdir(parents=True)
        (release / 'Demo.exe').write_bytes(b'executable')
        artifact = b'old-base-pak'
        sha = hashlib.sha256(artifact).hexdigest()
        rel = 'Demo/Content/Paks/Demo-Windows_Part000.pak'
        (release / 'PakManifest.json').write_text(json.dumps({
            'schema': 2,
            'mode': 'pak',
            'split_size_mb': 256,
            'version': '1.01',
            'paks': [{'id': 'Demo-Windows_Part000', 'artifacts': [rel]}],
            'global_artifacts': [],
            'artifact_hashes': {rel: {'size': len(artifact), 'sha256': sha}},
        }), encoding='utf-8')
        return release, artifact, sha

    def test_scan_explicitly_reuses_missing_local_artifact_from_hashes(self):
        with TemporaryDirectory() as tmp:
            release, artifact, sha = self._release(Path(tmp))
            manifest = scan_dir(release, ScanOptions(version='1.01', allow_remote_reused_artifacts=True))
            reused = [item for item in manifest.files if item.path.endswith('.pak')]
            self.assertEqual(len(reused), 1)
            self.assertEqual(reused[0].size, len(artifact))
            self.assertEqual(reused[0].sha256, sha)
            self.assertTrue(getattr(reused[0], 'remote_reused', False))
            with self.assertRaises(ScanValidationError) as caught:
                scan_dir(release, ScanOptions(version='1.01'))
            self.assertEqual(caught.exception.code, 'ERR_MISSING_ARTIFACT')

    def test_publish_reuses_remote_baseline_and_rejects_missing_remote_object(self):
        with TemporaryDirectory() as tmp:
            release, artifact, sha = self._release(Path(tmp))
            object_key = c.object_key_for_sha256(sha)
            store = MemStore()
            store.put_bytes(object_key, artifact, PutOptions(c.CONTENT_TYPE_BINARY, c.CACHE_CONTROL_IMMUTABLE, len(artifact)))
            result = publish_release(store, PublishConfig(release_dir=release, version='1.01', project_name='Demo', concurrency=1, max_attempts=1))
            self.assertEqual(result.reused_objects, 1)
            self.assertEqual(store.write_order.count(object_key), 1)
            self.assertIsNotNone(store.head(c.manifest_key_for_version('1.01')))
            self.assertIsNotNone(store.head(c.latest_key_for_channel('stable')))

            release2, _, _ = self._release(Path(tmp) / 'missing')
            with self.assertRaises(PublishError) as caught:
                publish_release(MemStore(), PublishConfig(release_dir=release2, version='1.01', project_name='Demo', concurrency=1, max_attempts=1))
            self.assertEqual(caught.exception.code, 'ERR_MISSING_ARTIFACT')

    def test_pak_manifest_round_trips_artifact_hashes_and_old_manifest(self):
        current = PakManifest(artifact_hashes={'Demo/Content/Paks/base.pak': {'size': 7, 'sha256': 'a' * 64}})
        decoded = PakManifest.from_dict(current.to_dict())
        self.assertEqual(decoded.artifact_hashes, current.artifact_hashes)
        self.assertEqual(PakManifest.from_dict({'schema': 2}).artifact_hashes, {})


if __name__ == '__main__':
    unittest.main()
