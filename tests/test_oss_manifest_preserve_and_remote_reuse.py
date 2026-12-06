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
from plugins.oss_publisher.packer.pipeline import PackRequest, run_pack_pipeline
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
        current = PakManifest(
            artifact_hashes={'Demo/Content/Paks/base.pak': {'size': 7, 'sha256': 'a' * 64}},
            remote_reused_artifacts=['Demo/Content/Paks/base.pak'],
        )
        decoded = PakManifest.from_dict(current.to_dict())
        self.assertEqual(decoded.artifact_hashes, current.artifact_hashes)
        self.assertEqual(decoded.remote_reused_artifacts, ['Demo/Content/Paks/base.pak'])
        self.assertEqual(PakManifest.from_dict({'schema': 2}).artifact_hashes, {})
        self.assertEqual(PakManifest.from_dict({'schema': 2}).remote_reused_artifacts, [])


class LocalMissingPakRebuildTests(unittest.TestCase):
    def _create_fake_unrealpak(self, root: Path, counter_file: Path) -> Path:
        script = root / 'fake_unrealpak.py'
        script.write_text(
            (
                "import pathlib, sys\n"
                f"counter_path = pathlib.Path({str(counter_file)!r})\n"
                "count = int(counter_path.read_text(encoding='utf-8')) + 1 if counter_path.exists() else 1\n"
                "counter_path.write_text(str(count), encoding='utf-8')\n"
                "args = sys.argv[1:]\n"
                "global_arg = next((a for a in args if a.startswith('-CreateGlobalContainer=')), '')\n"
                "if global_arg:\n"
                "    global_utoc = pathlib.Path(global_arg.split('=', 1)[1])\n"
                "    global_utoc.parent.mkdir(parents=True, exist_ok=True)\n"
                "    global_utoc.write_bytes(f'global-utoc-run-{count}'.encode())\n"
                "    global_utoc.with_suffix('.ucas').write_bytes(f'global-ucas-run-{count}'.encode())\n"
                "    cmd_arg = next(a for a in args if a.startswith('-Commands='))\n"
                "    cmd_file = pathlib.Path(cmd_arg.split('=', 1)[1])\n"
                "    for line in cmd_file.read_text(encoding='utf-8').splitlines():\n"
                "        if not line.strip():\n"
                "            continue\n"
                "        out_tok = next(tok for tok in line.split() if tok.startswith('-Output='))\n"
                "        utoc = pathlib.Path(out_tok.split('=', 1)[1])\n"
                "        utoc.parent.mkdir(parents=True, exist_ok=True)\n"
                "        utoc.write_bytes(f'utoc-{utoc.stem}-run-{count}'.encode())\n"
                "        utoc.with_suffix('.ucas').write_bytes(f'ucas-{utoc.stem}-run-{count}'.encode())\n"
                "else:\n"
                "    out = pathlib.Path(args[0])\n"
                "    out.parent.mkdir(parents=True, exist_ok=True)\n"
                "    out.write_bytes(f'pak-{out.stem}-run-{count}'.encode())\n"
            ),
            encoding='utf-8',
        )
        return script

    def _create_io_project(self, root: Path) -> tuple[Path, Path, Path, Path]:
        project = root / 'Demo'
        cooked = project / 'Saved' / 'Cooked' / 'Windows'
        build_dir = project / 'Windows'
        release_dir = project / 'Release'
        (project / 'Demo.uproject').parent.mkdir(parents=True, exist_ok=True)
        (project / 'Demo.uproject').write_text('{"FileVersion": 3, "Plugins": []}', encoding='utf-8')
        (build_dir).mkdir(parents=True, exist_ok=True)
        (build_dir / 'Demo.exe').write_bytes(b'demo-exe')
        (build_dir / 'Manifest_NonUFSFiles_Win64.txt').write_text('Demo.exe\n', encoding='utf-8')
        meta_dir = cooked / 'Demo' / 'Metadata'
        meta_dir.mkdir(parents=True, exist_ok=True)
        (meta_dir / 'packagestore.manifest').write_text('{}', encoding='utf-8')
        (meta_dir / 'scriptobjects.bin').write_bytes(b'script-objects')
        (meta_dir / 'DevelopmentAssetRegistry.bin').write_bytes(b'dev-registry')

        def write_cooked(rel: str, data: bytes) -> None:
            target = cooked / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

        write_cooked('Demo/AssetRegistry.bin', b'asset-registry-v1')
        write_cooked('Demo/Content/Maps/BaseMap.umap', b'base-map-v1')
        write_cooked('Demo/Content/Maps/BaseMap.uexp', b'base-map-uexp-v1')
        write_cooked('Demo/Content/Maps/SubMap.umap', b'sub-map-v1')
        write_cooked('Demo/Content/Maps/SubMap.uexp', b'sub-map-uexp-v1')
        (build_dir / 'Manifest_UFSFiles_Win64.txt').write_text(
            '\n'.join([
                'Demo/AssetRegistry.bin',
                'Demo/Content/Maps/BaseMap.umap',
                'Demo/Content/Maps/BaseMap.uexp',
                'Demo/Content/Maps/SubMap.umap',
                'Demo/Content/Maps/SubMap.uexp',
            ]) + '\n',
            encoding='utf-8',
        )
        return project, cooked, build_dir, release_dir

    def test_patch_rebuilds_missing_local_base_paks_without_uploading_them_across_multiple_patches(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            counter = root / 'counter.txt'
            fake_upak = self._create_fake_unrealpak(root, counter)
            project, cooked, build_dir, release_dir = self._create_io_project(root)
            store = MemStore()

            # 1) 首次 full 打包并发布 1.00
            r0 = run_pack_pipeline(PackRequest(
                project_root=project,
                release_dir=release_dir,
                build_dir=build_dir,
                cooked_dir=cooked,
                unrealpak=fake_upak,
                pack_mode='io',
                strategy='full',
                split_size_mb=256,
            ))
            self.assertEqual(r0.effective_strategy, 'full')
            pub0 = publish_release(store, PublishConfig(release_dir=release_dir, version=r0.version, project_name='Demo', concurrency=1, max_attempts=1))
            self.assertGreater(pub0.uploaded_objects, 0)

            manifest0 = PakManifest.load(release_dir / 'PakManifest.json')
            base_entry = manifest0.paks[0]
            base_artifacts = list(base_entry.artifacts)
            orig_base_hashes = {rel: dict(manifest0.artifact_hashes[rel]) for rel in base_artifacts}

            # 2) 模拟项目瘦身：删掉本地所有基础分包（保留 PakManifest.json）
            for rel in base_artifacts:
                (release_dir / rel).unlink()
            for rel in base_artifacts:
                self.assertFalse((release_dir / rel).exists())

            # 3) 修改一个地图，执行 patch 打包：应本地补打 Part000，并保留远端哈希不上传
            (cooked / 'Demo/Content/Maps/SubMap.umap').write_bytes(b'sub-map-v2-changed')
            r1 = run_pack_pipeline(PackRequest(
                project_root=project,
                release_dir=release_dir,
                build_dir=build_dir,
                cooked_dir=cooked,
                unrealpak=fake_upak,
                pack_mode='io',
                strategy='patch',
                split_size_mb=256,
                force_full_hash=True,
            ))
            self.assertEqual(r1.effective_strategy, 'patch')
            self.assertEqual(r1.local_rebuilt_ids, [base_entry.id])
            for rel in base_artifacts:
                # 本地实体已补齐，支持本地启动测试
                self.assertTrue((release_dir / rel).is_file())
            manifest1 = PakManifest.load(release_dir / 'PakManifest.json')
            for rel in base_artifacts:
                # 本地字节已变（run-2），但 artifact_hashes 仍保留远端基线哈希且写入 remote_reused_artifacts
                local_sha = hashlib.sha256((release_dir / rel).read_bytes()).hexdigest()
                self.assertNotEqual(local_sha, orig_base_hashes[rel]['sha256'])
                self.assertEqual(manifest1.artifact_hashes[rel], orig_base_hashes[rel])
                self.assertIn(rel, manifest1.remote_reused_artifacts)

            # 发布 1.01：本地补打的 Part000 绝不上传，直接复用远端对象
            writes_before_pub1 = len(store.write_order)
            pub1 = publish_release(store, PublishConfig(release_dir=release_dir, version=r1.version, project_name='Demo', concurrency=1, max_attempts=1))
            self.assertNotIn(base_entry.id, pub1.changed_pak_ids)
            uploaded_keys_pub1 = store.write_order[writes_before_pub1:]
            for rel in base_artifacts:
                local_sha = hashlib.sha256((release_dir / rel).read_bytes()).hexdigest()
                self.assertNotIn(c.object_key_for_sha256(local_sha), uploaded_keys_pub1)

            # 4) 连续第二次 patch 打包发布 1.02：本地 Part000 已存在不再补打，且继续跳过上传
            (cooked / 'Demo/Content/Maps/SubMap.umap').write_bytes(b'sub-map-v3-changed-again')
            r2 = run_pack_pipeline(PackRequest(
                project_root=project,
                release_dir=release_dir,
                build_dir=build_dir,
                cooked_dir=cooked,
                unrealpak=fake_upak,
                pack_mode='io',
                strategy='patch',
                split_size_mb=256,
                force_full_hash=True,
            ))
            self.assertEqual(r2.local_rebuilt_ids, [])
            manifest2 = PakManifest.load(release_dir / 'PakManifest.json')
            for rel in base_artifacts:
                self.assertIn(rel, manifest2.remote_reused_artifacts)
                self.assertEqual(manifest2.artifact_hashes[rel], orig_base_hashes[rel])
            pub2 = publish_release(store, PublishConfig(release_dir=release_dir, version=r2.version, project_name='Demo', concurrency=1, max_attempts=1))
            self.assertNotIn(base_entry.id, pub2.changed_pak_ids)

            # 5) 后续主动执行 full 重建：自动解除 remote_reused_artifacts 并上传新基础包
            r3 = run_pack_pipeline(PackRequest(
                project_root=project,
                release_dir=release_dir,
                build_dir=build_dir,
                cooked_dir=cooked,
                unrealpak=fake_upak,
                pack_mode='io',
                strategy='full',
                split_size_mb=256,
                force_full_hash=True,
            ))
            manifest3 = PakManifest.load(release_dir / 'PakManifest.json')
            self.assertEqual(manifest3.remote_reused_artifacts, [])
            pub3 = publish_release(store, PublishConfig(release_dir=release_dir, version=r3.version, project_name='Demo', concurrency=1, max_attempts=1))
            self.assertIn(manifest3.paks[0].id, pub3.changed_pak_ids)

    def test_no_changes_still_rebuilds_missing_local_paks_without_bumping_version(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            counter = root / 'counter.txt'
            fake_upak = self._create_fake_unrealpak(root, counter)
            project, cooked, build_dir, release_dir = self._create_io_project(root)

            r0 = run_pack_pipeline(PackRequest(
                project_root=project,
                release_dir=release_dir,
                build_dir=build_dir,
                cooked_dir=cooked,
                unrealpak=fake_upak,
                pack_mode='io',
                strategy='full',
                split_size_mb=256,
            ))
            manifest0 = PakManifest.load(release_dir / 'PakManifest.json')
            base_entry = manifest0.paks[0]
            for rel in base_entry.artifacts:
                (release_dir / rel).unlink()

            # 不改任何资产再点 patch 打包：版本号不变，但本地缺失分包自动补齐
            r1 = run_pack_pipeline(PackRequest(
                project_root=project,
                release_dir=release_dir,
                build_dir=build_dir,
                cooked_dir=cooked,
                unrealpak=fake_upak,
                pack_mode='io',
                strategy='patch',
                split_size_mb=256,
            ))
            self.assertTrue(r1.no_changes)
            self.assertEqual(r1.version, r0.version)
            self.assertEqual(r1.local_rebuilt_ids, [base_entry.id])
            for rel in base_entry.artifacts:
                self.assertTrue((release_dir / rel).is_file())
            manifest1 = PakManifest.load(release_dir / 'PakManifest.json')
            for rel in base_entry.artifacts:
                self.assertIn(rel, manifest1.remote_reused_artifacts)


if __name__ == '__main__':
    unittest.main()
