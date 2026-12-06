"""Tests for bug-005: refreshing Manifest_UFSFiles_Win64.txt after Cook and fallback merging in pack pipeline."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from plugins.oss_publisher import cli, worker
from plugins.oss_publisher.packer.cooker import CookRequest, run_cook
from plugins.oss_publisher.packer.manifest import FileRecord, PakEntry, PakManifest
from plugins.oss_publisher.packer.pipeline import PackRequest, run_pack_pipeline
from plugins.oss_publisher.packer.stage_sync import parse_manifest, refresh_ufs_manifest


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


class _FakeProcess:
    def __init__(self, lines: list[bytes], code: int = 0, on_start=None):
        if on_start is not None:
            on_start()
        self.stdout = io.BytesIO(b"".join(lines))
        self._code = code
        self.pid = 12345

    def poll(self):
        return self._code

    def wait(self, timeout=None):
        return self._code


class TestUfsManifestRefresh(unittest.TestCase):
    def _create_project(self, root: Path) -> tuple[Path, Path, Path, Path]:
        project = root / "DemoProject"
        engine = root / "UE_5.7"
        _write(project / "Demo.uproject", b'{"FileVersion": 3, "Plugins": []}')
        _write(engine / "Engine" / "Build" / "BatchFiles" / "RunUAT.bat", b"@echo off\n")
        _write(engine / "Engine" / "Config" / "Base.ini", b"[Core]\nValue=1\n")

        cooked = project / "Saved" / "Cooked" / "Windows"
        main_data = b"main-map-v1"
        reg_data = b"asset-registry-v1"
        shader_sm6 = b"shader-sm6-v1"
        _write(cooked / "Demo" / "Content" / "Maps" / "main.umap", main_data)
        _write(cooked / "Demo" / "AssetRegistry.bin", reg_data)
        _write(cooked / "Engine" / "GlobalShaderCache-PCD3D_SM6.bin", shader_sm6)
        _write(cooked / "Demo" / "Metadata" / "packagestore.manifest", b'{"ver":1}')

        manifest_path = project / "Windows" / "Manifest_UFSFiles_Win64.txt"
        _write(
            manifest_path,
            (
                "Engine/Config/Base.ini\n"
                "Engine/GlobalShaderCache-PCD3D_SM6.bin\n"
                "Demo/AssetRegistry.bin\n"
                "Demo/Content/Maps/main.umap\n"
            ).encode("utf-8"),
        )

        release_dir = project / "Release"
        release_dir.mkdir(parents=True, exist_ok=True)
        prev = PakManifest(
            mode="pak",
            split_size_mb=256,
            paks=[
                PakEntry(
                    id="Demo-Windows_Part000",
                    artifacts=["Demo/Content/Paks/Demo-Windows_Part000.pak"],
                    files={
                        "Engine/Config/Base.ini": FileRecord(len(b"[Core]\nValue=1\n"), _sha1(b"[Core]\nValue=1\n")),
                        "Engine/GlobalShaderCache-PCD3D_SM6.bin": FileRecord(len(shader_sm6), _sha1(shader_sm6)),
                        "Demo/AssetRegistry.bin": FileRecord(len(reg_data), _sha1(reg_data)),
                        "Demo/Content/Maps/main.umap": FileRecord(len(main_data), _sha1(main_data)),
                    },
                    role="base",
                    patch_seq=0,
                )
            ],
            pack_strategy="full",
            next_patch_seq=1,
            version="1.00",
        )
        _write(release_dir / "PakManifest.json", json.dumps(prev.to_dict()).encode("utf-8"))
        return project, engine, cooked, manifest_path

    def test_incremental_cook_refreshes_ufs_manifest_and_preview_sees_new_level(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project, engine, cooked, manifest_path = self._create_project(root)

            def simulate_incremental_cook():
                # 模拟增量 Cook：修改 main.umap，新增 test.umap / test.uexp，并生成应排除的 Metadata / ShaderAssetInfo
                _write(cooked / "Demo" / "Content" / "Maps" / "main.umap", b"main-map-v2-with-test-sublevel")
                _write(cooked / "Demo" / "Content" / "Maps" / "test.umap", b"new-test-level-with-cube")
                _write(cooked / "Demo" / "Content" / "Maps" / "test.uexp", b"new-test-level-uexp")
                _write(cooked / "Demo" / "Metadata" / "DevelopmentAssetRegistry.bin", b"meta")
                _write(cooked / "Demo" / "Content" / "ShaderAssetInfo-Demo-PCD3D_SM6.assetinfo.json", b"{}")

            events = []
            with patch(
                "plugins.oss_publisher.packer.cooker.subprocess.Popen",
                side_effect=lambda *a, **kw: _FakeProcess(
                    [b"LogCook: Display: Packages Cooked: 2, Packages Incrementally Skipped: 100\n"],
                    code=0,
                    on_start=simulate_incremental_cook,
                ),
            ):
                cook_res = run_cook(
                    CookRequest(
                        project_root=project,
                        engine_dir=engine,
                        iterate=True,
                        shader_formats=("SM6",),
                    ),
                    emit=events.append,
                )

            self.assertTrue(cook_res.ufs_manifest_refreshed)
            self.assertEqual(cook_res.ufs_manifest_added, 2)
            self.assertEqual(cook_res.ufs_manifest_removed, 0)
            self.assertEqual(Path(cook_res.ufs_manifest_path).resolve(), manifest_path.resolve())

            entries = parse_manifest(manifest_path)
            self.assertIn("Engine/Config/Base.ini", entries)
            self.assertIn("Demo/Content/Maps/main.umap", entries)
            self.assertIn("Demo/Content/Maps/test.umap", entries)
            self.assertIn("Demo/Content/Maps/test.uexp", entries)
            self.assertFalse(any("metadata" in item.lower() for item in entries))
            self.assertFalse(any("pcd3d_sm5" in item.lower() for item in entries))
            self.assertFalse(any("shaderassetinfo-" in item.lower() for item in entries))

            # 紧接着执行打包预览 (Dry-Run)，验证新增 test 关卡与修改 main 关卡均被正确识别
            preview = run_pack_pipeline(
                PackRequest(
                    project_root=project,
                    release_dir=project / "Release",
                    engine_dir=engine,
                    pack_mode="pak",
                    strategy="patch",
                    dry_run=True,
                )
            )
            self.assertEqual(preview.added_count, 2)
            self.assertEqual(preview.modified_count, 1)
            top_paths = {row["path"] for row in preview.change_summary["top_changed_files"]}
            self.assertIn("Demo/Content/Maps/test.umap", top_paths)
            self.assertIn("Demo/Content/Maps/test.uexp", top_paths)
            self.assertIn("Demo/Content/Maps/main.umap", top_paths)

    def test_full_cook_refresh_prunes_removed_entries_and_keeps_existing_disk_shaders(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project, engine, cooked, manifest_path = self._create_project(root)
            # 在旧清单里塞入一个已被删掉的旧资产和已删掉的 SM5 着色器（全量 Cook 清空后磁盘上已不存在）
            _write(
                manifest_path,
                (
                    "Engine/Config/Base.ini\n"
                    "Engine/GlobalShaderCache-PCD3D_SM6.bin\n"
                    "Engine/GlobalShaderCache-PCD3D_SM5.bin\n"
                    "Demo/AssetRegistry.bin\n"
                    "Demo/Content/Maps/main.umap\n"
                    "Demo/Content/OldDeleted.uasset\n"
                ).encode("utf-8"),
            )

            res = refresh_ufs_manifest(
                [manifest_path],
                cooked,
                engine_root=engine,
                project_root=project,
                project_name="Demo",
                shader_formats=("SM6",),
            )
            self.assertTrue(res.updated)
            self.assertEqual(res.added, 0)
            self.assertEqual(res.removed, 2)
            entries = parse_manifest(manifest_path)
            self.assertIn("Engine/Config/Base.ini", entries)
            self.assertNotIn("Demo/Content/OldDeleted.uasset", entries)
            self.assertNotIn("Engine/GlobalShaderCache-PCD3D_SM5.bin", entries)

            # 若磁盘上仍存在历史 SM5 着色器（增量 Cook 未清空旧 SM5），刷新不得将其删除，防止 PATCH 触发 ERR_SHADOWED_SENSITIVE_DELETE
            _write(cooked / "Engine" / "GlobalShaderCache-PCD3D_SM5.bin", b"existing-sm5")
            res2 = refresh_ufs_manifest(
                [manifest_path],
                cooked,
                engine_root=engine,
                project_root=project,
                project_name="Demo",
                shader_formats=("SM6",),
            )
            self.assertTrue(res2.updated)
            self.assertEqual(res2.added, 1)
            self.assertEqual(res2.removed, 0)
            self.assertIn("Engine/GlobalShaderCache-PCD3D_SM5.bin", parse_manifest(manifest_path))

    def test_pack_preview_fallback_merges_external_cooked_files_without_writing_disk_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project, engine, cooked, manifest_path = self._create_project(root)
            original_manifest_bytes = manifest_path.read_bytes()

            # 绕过 UUL 直接在 Saved/Cooked 新增 test.umap（旧清单未刷新）
            _write(cooked / "Demo" / "Content" / "Maps" / "test.umap", b"externally-cooked-test-map")

            events = []
            preview = run_pack_pipeline(
                PackRequest(
                    project_root=project,
                    release_dir=project / "Release",
                    engine_dir=engine,
                    pack_mode="pak",
                    strategy="patch",
                    dry_run=True,
                ),
                emit=events.append,
            )
            self.assertEqual(preview.added_count, 1)
            self.assertEqual(preview.modified_count, 0)
            top_paths = {row["path"] for row in preview.change_summary["top_changed_files"]}
            self.assertIn("Demo/Content/Maps/test.umap", top_paths)
            # dry_run 不得修改磁盘上的原清单
            self.assertEqual(manifest_path.read_bytes(), original_manifest_bytes)
            self.assertTrue(any("未登记在旧清单中的新增文件" in str(ev.get("message", "")) for ev in events))

    def test_cook_without_existing_ufs_manifest_does_not_create_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project, engine, _cooked, manifest_path = self._create_project(root)
            manifest_path.unlink()

            with patch(
                "plugins.oss_publisher.packer.cooker.subprocess.Popen",
                side_effect=lambda *a, **kw: _FakeProcess([b"LogCook: Display: Done\n"], code=0),
            ):
                cook_res = run_cook(
                    CookRequest(project_root=project, engine_dir=engine, iterate=True)
                )
            self.assertFalse(cook_res.ufs_manifest_refreshed)
            self.assertEqual(cook_res.ufs_manifest_path, "")
            self.assertFalse(manifest_path.exists())

    def test_cli_and_worker_pass_build_dir_and_refresh_flag(self):
        args = cli.parser().parse_args(
            ["cook", "--project-root", "C:/Proj", "--build-dir", "C:/Out/Windows", "--no-refresh-ufs-manifest"]
        )
        self.assertEqual(args.build_dir, "C:/Out/Windows")
        self.assertFalse(args.refresh_ufs_manifest)

        captured = {}

        def fake_run_cook(request, emit=None, cancel_event=None):
            captured["request"] = request

            class _Res:
                def to_dict(self):
                    return {"ok": True}

            return _Res()

        with patch("plugins.oss_publisher.worker.run_cook", side_effect=fake_run_cook):
            worker.execute(
                "cook",
                {
                    "project_root": "C:/Proj",
                    "build_dir": "C:/Out/Windows",
                    "refresh_ufs_manifest": False,
                },
                lambda _ev: None,
                None,
            )
        self.assertEqual(captured["request"].build_dir, "C:/Out/Windows")
        self.assertFalse(captured["request"].refresh_ufs_manifest)

    def test_refresh_ufs_manifest_syncs_disk_case_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project, engine, cooked, manifest_path = self._create_project(root)
            # 模拟旧清单写的是 BIM.umap，而磁盘实际是 Bim.umap
            _write(cooked / "Demo" / "Content" / "Maps" / "Bim.umap", b"bim-map-v1")
            manifest_path.write_text(
                manifest_path.read_text(encoding="utf-8") + "Demo/Content/Maps/BIM.umap\n",
                encoding="utf-8",
            )
            res = refresh_ufs_manifest(
                [manifest_path],
                cooked,
                engine_root=engine,
                project_root=project,
                project_name="Demo",
            )
            self.assertTrue(res.updated)
            entries = parse_manifest(manifest_path)
            self.assertIn("Demo/Content/Maps/Bim.umap", entries)
            self.assertNotIn("Demo/Content/Maps/BIM.umap", entries)


if __name__ == "__main__":
    unittest.main()
