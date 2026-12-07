"""BUG-004：Saved/Cooked 防膨胀清理、Stage 孤立文件裁剪与体积监控单元测试。"""

from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from plugins.oss_publisher import cli, worker
from plugins.oss_publisher.config_store import ConfigStore
from plugins.oss_publisher.packer.config import PackError
from plugins.oss_publisher.packer.cooker import (
    CookRequest,
    StageRequest,
    clean_cooked_dir,
    inspect_cooked_dir,
    prune_orphan_cooked_files,
    run_cook,
    run_stage,
)


class _FakePopen:
    def __init__(self, command, on_start=None, lines=None, returncode=0):
        self.command = command
        self.pid = 4242
        self._returncode = returncode
        if on_start is not None:
            on_start(command)
        payload = "".join(f"{line}\n" for line in (lines or ["LogCook: Display: Done"])).encode("utf-8")
        self.stdout = io.BytesIO(payload)

    def poll(self):
        return self._returncode

    def wait(self, timeout=None):
        return self._returncode


def _make_fake_project(tmp: Path) -> tuple[Path, Path]:
    project_root = tmp / "DemoProject"
    project_root.mkdir(parents=True, exist_ok=True)
    (project_root / "DemoProject.uproject").write_text("{}", encoding="utf-8")
    engine_dir = tmp / "UE_5.7"
    run_uat = engine_dir / "Engine" / "Build" / "BatchFiles" / "RunUAT.bat"
    run_uat.parent.mkdir(parents=True, exist_ok=True)
    run_uat.write_text("@echo off\n", encoding="utf-8")
    return project_root, engine_dir


def _write_file(path: Path, data: bytes = b"abcd") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class TestOssCookedCleanup(unittest.TestCase):
    def test_full_cook_cleans_old_cooked_and_resets_cook_index(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project_root, engine_dir = _make_fake_project(Path(tmp_name))
            old_asset = _write_file(project_root / "Saved/Cooked/Windows/DemoProject/Content/Old.uasset", b"1" * 1024)
            other_platform = _write_file(project_root / "Saved/Cooked/Android/DemoProject/Content/A.uasset", b"2" * 512)
            keep_config = _write_file(project_root / "Saved/Config/WindowsEditor/Engine.ini", b"[Core]\n")
            cook_index = _write_file(project_root / "Saved/HotPack/cook_index.json", b'{"version":2}')

            seen_state = {}

            def _on_start(command):
                seen_state["old_asset_exists_at_start"] = old_asset.exists()
                seen_state["cook_index_exists_at_start"] = cook_index.exists()
                # 模拟 UE 写入新 Cooked 产物
                _write_file(project_root / "Saved/Cooked/Windows/DemoProject/Content/New.uasset", b"3" * 256)

            with mock.patch(
                "plugins.oss_publisher.packer.cooker.subprocess.Popen",
                side_effect=lambda cmd, **kw: _FakePopen(cmd, on_start=_on_start),
            ):
                result = run_cook(
                    CookRequest(
                        project_root=project_root,
                        engine_dir=engine_dir,
                        iterate=False,
                        shader_formats=("SM6",),
                    )
                )

            self.assertFalse(seen_state["old_asset_exists_at_start"])
            self.assertFalse(seen_state["cook_index_exists_at_start"])
            self.assertTrue(other_platform.is_file())
            self.assertTrue(keep_config.is_file())
            self.assertEqual(result.cleaned_files, 1)
            self.assertEqual(result.cleaned_bytes, 1024)
            self.assertEqual(result.cooked_bytes_before, 1536)
            self.assertEqual(result.cooked_bytes_after, 768)
            self.assertEqual(len(result.extra_platform_dirs), 1)
            self.assertEqual(result.extra_platform_dirs[0]["name"], "Android")
            self.assertIn("Android", result.cooked_bloat_warning)
            self.assertTrue(any("-forcerecook" in arg for arg in result.command))

    def test_full_strategy_without_explicit_iterate_triggers_clean_and_forcerecook(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project_root, engine_dir = _make_fake_project(Path(tmp_name))
            old_asset = _write_file(project_root / "Saved/Cooked/Windows/DemoProject/Content/Old.uasset", b"x" * 100)

            with mock.patch(
                "plugins.oss_publisher.packer.cooker.subprocess.Popen",
                side_effect=lambda cmd, **kw: _FakePopen(cmd),
            ):
                result = run_cook(
                    CookRequest(
                        project_root=project_root,
                        engine_dir=engine_dir,
                        strategy="full",
                        iterate=None,
                    )
                )

            self.assertFalse(old_asset.exists())
            self.assertEqual(result.cleaned_files, 1)
            self.assertNotIn("-iterate", result.command)

    def test_incremental_cook_preserves_cooked_dir(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project_root, engine_dir = _make_fake_project(Path(tmp_name))
            existing = _write_file(project_root / "Saved/Cooked/Windows/DemoProject/Content/Keep.uasset", b"k" * 512)
            cook_index = _write_file(project_root / "Saved/HotPack/cook_index.json", b'{"version":2}')

            with mock.patch(
                "plugins.oss_publisher.packer.cooker.subprocess.Popen",
                side_effect=lambda cmd, **kw: _FakePopen(cmd),
            ):
                result = run_cook(
                    CookRequest(
                        project_root=project_root,
                        engine_dir=engine_dir,
                        iterate=True,
                    )
                )

            self.assertTrue(existing.is_file())
            self.assertTrue(cook_index.is_file())
            self.assertEqual(result.cleaned_files, 0)
            self.assertEqual(result.cleaned_bytes, 0)
            self.assertIn("-iterate", result.command)

    def test_full_cook_clean_disabled_keeps_existing_files(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project_root, engine_dir = _make_fake_project(Path(tmp_name))
            existing = _write_file(project_root / "Saved/Cooked/Windows/DemoProject/Content/Old.uasset", b"o" * 200)

            with mock.patch(
                "plugins.oss_publisher.packer.cooker.subprocess.Popen",
                side_effect=lambda cmd, **kw: _FakePopen(cmd),
            ):
                result = run_cook(
                    CookRequest(
                        project_root=project_root,
                        engine_dir=engine_dir,
                        iterate=False,
                        clean_cooked_before_full_cook=False,
                    )
                )

            self.assertTrue(existing.is_file())
            self.assertEqual(result.cleaned_files, 0)

    def test_clean_cooked_dir_all_platforms_and_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project_root, _ = _make_fake_project(Path(tmp_name))
            win = _write_file(project_root / "Saved/Cooked/Windows/DemoProject/Content/A.uasset", b"a" * 300)
            legacy = _write_file(project_root / "Saved/Cooked/WindowsNoEditor/DemoProject/Content/B.uasset", b"b" * 400)
            cook_index = _write_file(project_root / "Saved/HotPack/cook_index.json", b"{}")

            dry = clean_cooked_dir(project_root, all_platforms=True, dry_run=True)
            self.assertEqual(dry.removed_files, 2)
            self.assertEqual(dry.removed_bytes, 700)
            self.assertTrue(win.is_file())
            self.assertTrue(legacy.is_file())
            self.assertTrue(cook_index.is_file())

            real = clean_cooked_dir(project_root, all_platforms=True, dry_run=False)
            self.assertEqual(real.removed_files, 2)
            self.assertEqual(real.removed_bytes, 700)
            self.assertTrue(real.cook_index_removed)
            self.assertFalse(win.exists())
            self.assertFalse(legacy.exists())
            self.assertFalse(cook_index.exists())

    def test_clean_cooked_dir_permission_error_raises_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project_root, _ = _make_fake_project(Path(tmp_name))
            _write_file(project_root / "Saved/Cooked/Windows/DemoProject/Content/Locked.uasset", b"lock")
            with mock.patch(
                "plugins.oss_publisher.packer.cooker.shutil.rmtree",
                side_effect=PermissionError("locked by UE Editor"),
            ):
                with self.assertRaises(PackError) as ctx:
                    clean_cooked_dir(project_root)
            self.assertEqual(ctx.exception.code, "ERR_COOK_CLEAN_FAILED")

    def test_prune_orphan_cooked_files_preserves_metadata_and_valid_assets(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project_root, _ = _make_fake_project(Path(tmp_name))
            cooked = project_root / "Saved/Cooked/Windows"
            active = _write_file(cooked / "DemoProject/Content/Keep.uasset", b"k" * 100)
            orphan = _write_file(cooked / "DemoProject/Content/RemovedDir/Dead.uasset", b"d" * 500)
            orphan_uexp = _write_file(cooked / "DemoProject/Content/RemovedDir/Dead.uexp", b"e" * 700)
            meta_manifest = _write_file(cooked / "DemoProject/Metadata/packagestore.manifest", b"meta")
            meta_ref = _write_file(cooked / "DemoProject/Metadata/ReferencedSet.txt", b"ref")
            asset_reg = _write_file(cooked / "DemoProject/AssetRegistry.bin", b"reg")
            sm6_shader = _write_file(cooked / "Engine/GlobalShaderCache-PCD3D_SM6.bin", b"sm6")
            sm5_shader = _write_file(cooked / "Engine/GlobalShaderCache-PCD3D_SM5.bin", b"sm5" * 100)

            manifest = project_root / "Windows/Manifest_UFSFiles_Win64.txt"
            manifest.parent.mkdir(parents=True, exist_ok=True)
            manifest.write_text(
                "DemoProject/Content/Keep.uasset\t2026-12-04T00:00:00Z\n"
                "Engine/GlobalShaderCache-PCD3D_SM6.bin\t2026-12-04T00:00:00Z\n",
                encoding="utf-8",
            )

            res = prune_orphan_cooked_files(project_root, manifest, shader_formats=("SM6",))
            self.assertEqual(res.removed_files, 3)
            self.assertEqual(res.removed_bytes, 1500)
            self.assertTrue(active.is_file())
            self.assertTrue(meta_manifest.is_file())
            self.assertTrue(meta_ref.is_file())
            self.assertTrue(asset_reg.is_file())
            self.assertTrue(sm6_shader.is_file())
            self.assertFalse(orphan.exists())
            self.assertFalse(orphan_uexp.exists())
            self.assertFalse((cooked / "DemoProject/Content/RemovedDir").exists())
            self.assertFalse(sm5_shader.exists())

    def test_prune_orphan_skips_when_manifest_missing_or_empty(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project_root, _ = _make_fake_project(Path(tmp_name))
            orphan = _write_file(project_root / "Saved/Cooked/Windows/DemoProject/Content/A.uasset", b"a")
            empty_manifest = _write_file(project_root / "Windows/Manifest_UFSFiles_Win64.txt", b"")

            res_missing = prune_orphan_cooked_files(project_root, project_root / "Windows/NotFound.txt")
            self.assertTrue(res_missing.skipped_reason)
            self.assertTrue(orphan.is_file())

            res_empty = prune_orphan_cooked_files(project_root, empty_manifest)
            self.assertTrue(res_empty.skipped_reason)
            self.assertTrue(orphan.is_file())

    def test_run_stage_cleans_before_cook_and_prunes_orphans_after_stage(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project_root, engine_dir = _make_fake_project(Path(tmp_name))
            pre_stale = _write_file(project_root / "Saved/Cooked/Windows/DemoProject/Content/PreStale.uasset", b"p" * 200)

            def _on_stage_start(_cmd):
                # 模拟 Stage 生成新 Cooked 文件与 UFS 清单（其中 Extra.uasset 不在清单中）
                _write_file(project_root / "Saved/Cooked/Windows/DemoProject/Content/Active.uasset", b"a" * 100)
                _write_file(project_root / "Saved/Cooked/Windows/DemoProject/Content/Extra.uasset", b"x" * 300)
                _write_file(
                    project_root / "Windows/Manifest_UFSFiles_Win64.txt",
                    b"DemoProject/Content/Active.uasset\t2026-12-04T00:00:00Z\n",
                )

            with mock.patch(
                "plugins.oss_publisher.packer.cooker.subprocess.Popen",
                side_effect=lambda cmd, **kw: _FakePopen(cmd, on_start=_on_stage_start),
            ):
                res = run_stage(
                    StageRequest(
                        project_root=project_root,
                        engine_dir=engine_dir,
                        skip_cook=False,
                    )
                )

            self.assertFalse(pre_stale.exists())
            self.assertEqual(res.cleaned_files, 1)
            self.assertEqual(res.cleaned_bytes, 200)
            self.assertEqual(res.pruned_orphan_files, 1)
            self.assertEqual(res.pruned_orphan_bytes, 300)
            self.assertTrue((project_root / "Saved/Cooked/Windows/DemoProject/Content/Active.uasset").is_file())
            self.assertFalse((project_root / "Saved/Cooked/Windows/DemoProject/Content/Extra.uasset").exists())

    def test_inspect_cooked_warns_above_threshold(self):
        from plugins.oss_publisher.packer.cooker import DEFAULT_COOKED_BLOAT_WARN_BYTES

        self.assertEqual(DEFAULT_COOKED_BLOAT_WARN_BYTES, 100 * 1024**3)
        with tempfile.TemporaryDirectory() as tmp_name:
            project_root, _ = _make_fake_project(Path(tmp_name))
            _write_file(project_root / "Saved/Cooked/Windows/DemoProject/Content/Big.uasset", b"z" * 2048)
            info = inspect_cooked_dir(project_root, warn_bytes=1024)
            self.assertTrue(info.target_exists)
            self.assertEqual(info.total_bytes, 2048)
            self.assertIn("阈值", info.bloat_warning)

    def test_config_store_cli_and_worker_integration(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            project_root, _ = _make_fake_project(tmp)
            _write_file(project_root / "Saved/Cooked/Windows/DemoProject/Content/A.uasset", b"a" * 128)

            # ConfigStore 持久化与校验
            cfg_path = tmp / "oss_publisher.json"
            store = ConfigStore(cfg_path)
            store.presets = [{
                "id": "p1",
                "preset_name": "Demo",
                "project_name": "Demo",
                "clean_cooked_before_full_cook": False,
                "prune_orphan_cooked_after_stage": False,
            }]
            store.save()
            reloaded = ConfigStore(cfg_path)
            self.assertFalse(reloaded.presets[0]["clean_cooked_before_full_cook"])
            self.assertFalse(reloaded.presets[0]["prune_orphan_cooked_after_stage"])

            # CLI 解析
            p = cli.parser()
            cook_args = p.parse_args(["cook", "--project-root", str(project_root), "--no-clean-cooked"])
            self.assertFalse(cook_args.clean_cooked_before_full_cook)
            stage_args = p.parse_args(["stage", "--project-root", str(project_root), "--no-prune-orphans"])
            self.assertFalse(stage_args.prune_orphan_cooked_after_stage)
            clean_args = p.parse_args(["clean-cooked", "--project-root", str(project_root), "--all-platforms", "--dry-run"])
            self.assertTrue(clean_args.all_platforms)
            self.assertTrue(clean_args.dry_run)

            # Worker inspect_cooked & clean_cooked
            inspected = worker.execute("inspect_cooked", {"project_root": str(project_root)}, lambda _e: None, None)
            self.assertEqual(inspected["total_bytes"], 128)
            cleaned = worker.execute("clean_cooked", {"project_root": str(project_root)}, lambda _e: None, None)
            self.assertEqual(cleaned["removed_bytes"], 128)

    def test_page_controls_preset_persistence_and_result_events(self):
        from PySide6.QtWidgets import QApplication
        from plugins.oss_publisher.page import OssPublisherPage

        class _FakeContext:
            def __init__(self, project_root):
                self.project_root = project_root

            def show_status(self, _message, _timeout_ms=0):
                pass

            def log_message(self, _level, _message, source=""):
                pass

            def append_log(self, _message, _level="LOG", _source=""):
                pass

            def get_service(self, _name):
                return None

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            project_root, _ = _make_fake_project(tmp)
            cfg_path = tmp / "oss_publisher.json"
            context = _FakeContext(tmp)
            with mock.patch.object(OssPublisherPage, "_refresh_engines", lambda self: None):
                page = OssPublisherPage(context, storage=cfg_path)
            try:
                self.assertTrue(page.clean_cooked_before_full_cook.isChecked())
                self.assertTrue(page.prune_orphan_cooked_after_stage.isChecked())

                page.fields["project_root"].setText(str(project_root))
                page.fields["project_name"].setText("DemoProject")
                page.clean_cooked_before_full_cook.setChecked(False)
                page.prune_orphan_cooked_after_stage.setChecked(False)
                params = page.params()
                self.assertFalse(params["clean_cooked_before_full_cook"])
                self.assertFalse(params["prune_orphan_cooked_after_stage"])

                page.save_preset()
                reloaded = ConfigStore(cfg_path)
                self.assertFalse(reloaded.presets[0]["clean_cooked_before_full_cook"])
                self.assertFalse(reloaded.presets[0]["prune_orphan_cooked_after_stage"])

                page._event({
                    "event": "result",
                    "operation": "inspect_cooked",
                    "data": {
                        "total_bytes": 10 * 1024**3,
                        "total_files": 1200,
                        "platform_dirs": [{"name": "Windows", "bytes": 10 * 1024**3}],
                        "bloat_warning": "",
                    },
                })
                self.assertIn("10.0 GiB", page.cooked_cache_status.text())

                page._event({
                    "event": "result",
                    "operation": "clean_cooked",
                    "data": {
                        "all_platforms": False,
                        "removed_files": 1200,
                        "removed_bytes": 10 * 1024**3,
                    },
                })
                self.assertIn("释放 10.0 GiB", page.notice.text())
                app.processEvents()
            finally:
                page.close()
                page.deleteLater()
                app.processEvents()


if __name__ == "__main__":
    unittest.main()
