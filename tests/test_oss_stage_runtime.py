"""测试无头构建运行时 (Build+Stage) 与 NonUFS 精准拷贝。"""

from pathlib import Path
import tempfile
import unittest
from unittest import mock

from plugins.oss_publisher.packer.cooker import StageRequest, _resolve_staging_dirs, run_stage
from plugins.oss_publisher.packer.pipeline import _copy_runtime


class _FakeProcess:
    def __init__(self, lines=None, code=0):
        self.stdout = mock.MagicMock()
        self.stdout.readline = mock.MagicMock(side_effect=[*(line.encode("utf-8") for line in (lines or [])), b""])
        self._code = code
        self.pid = 99999

    def wait(self):
        return self._code

    def poll(self):
        return self._code


class StageRuntimeTests(unittest.TestCase):
    def test_copy_runtime_uses_non_ufs_manifest_and_skips_loose_assets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_dir = root / "Windows"
            release_dir = root / "Release"
            (build_dir / "HotPackTest.exe").parent.mkdir(parents=True, exist_ok=True)
            (build_dir / "HotPackTest.exe").write_bytes(b"exe")
            (build_dir / "HotPackTest/Binaries/Win64").mkdir(parents=True, exist_ok=True)
            (build_dir / "HotPackTest/Binaries/Win64/HotPackTest-Win64-Shipping.exe").write_bytes(b"bin")
            (build_dir / "Engine/Binaries/Win64").mkdir(parents=True, exist_ok=True)
            (build_dir / "Engine/Binaries/Win64/tbb.dll").write_bytes(b"dll")
            # 模拟不带 -pak 时 stage 目录中存在的松散资产
            (build_dir / "HotPackTest/Content/Maps").mkdir(parents=True, exist_ok=True)
            (build_dir / "HotPackTest/Content/Maps/Main.umap").write_bytes(b"loose-map")
            (build_dir / "HotPackTest/Content/Paks").mkdir(parents=True, exist_ok=True)
            (build_dir / "HotPackTest/Content/Paks/old.pak").write_bytes(b"old-pak")
            (build_dir / "Manifest_NonUFSFiles_Win64.txt").write_text(
                "HotPackTest.exe\t2026-11-30T15:00:00.000Z\n"
                "HotPackTest\\Binaries\\Win64\\HotPackTest-Win64-Shipping.exe\t2026-11-30T15:00:00.000Z\n"
                "Engine\\Binaries\\Win64\\tbb.dll\t2026-11-30T15:00:00.000Z\n",
                encoding="utf-8",
            )

            copied = _copy_runtime(build_dir, release_dir)

            self.assertEqual(copied, 3)
            self.assertTrue((release_dir / "HotPackTest.exe").is_file())
            self.assertTrue((release_dir / "HotPackTest/Binaries/Win64/HotPackTest-Win64-Shipping.exe").is_file())
            self.assertTrue((release_dir / "Engine/Binaries/Win64/tbb.dll").is_file())
            self.assertFalse((release_dir / "HotPackTest/Content/Maps/Main.umap").exists())
            self.assertFalse((release_dir / "HotPackTest/Content/Paks/old.pak").exists())
            self.assertFalse((release_dir / "Manifest_NonUFSFiles_Win64.txt").exists())

    def test_copy_runtime_fallback_without_non_ufs_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_dir = root / "Windows"
            release_dir = root / "Release"
            (build_dir / "HotPackTest/Content/Paks").mkdir(parents=True, exist_ok=True)
            (build_dir / "HotPackTest.exe").write_bytes(b"exe")
            (build_dir / "HotPackTest/Content/Paks/base.pak").write_bytes(b"pak")

            copied = _copy_runtime(build_dir, release_dir)

            self.assertEqual(copied, 1)
            self.assertTrue((release_dir / "HotPackTest.exe").is_file())
            self.assertFalse((release_dir / "HotPackTest/Content/Paks/base.pak").exists())

    def test_resolve_staging_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            self.assertEqual(_resolve_staging_dirs(root, None, "Win64"), (root, root / "Windows"))
            custom_win = root / "Out" / "Windows"
            self.assertEqual(_resolve_staging_dirs(root, custom_win, "Win64"), (root / "Out", custom_win))
            custom_other = root / "Out" / "Custom"
            self.assertEqual(_resolve_staging_dirs(root, custom_other, "Win64"), (custom_other, custom_other / "Windows"))

    def test_run_stage_command_skips_pak_and_detects_cooked_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_root = root / "DemoProj"
            project_root.mkdir()
            (project_root / "DemoProj.uproject").write_text("{}", encoding="utf-8")
            engine_dir = root / "UE_5.7"
            run_uat = engine_dir / "Engine/Build/BatchFiles/RunUAT.bat"
            run_uat.parent.mkdir(parents=True)
            run_uat.write_text("@echo off\n", encoding="utf-8")

            captured = []

            def fake_popen(cmd, **kwargs):
                captured.append(cmd)
                return _FakeProcess(["BuildCookRun OK\n"], code=0)

            # 1) 尚未 Cook 时自动包含 -cook 且不含 -pak
            with mock.patch("plugins.oss_publisher.packer.cooker.subprocess.Popen", side_effect=fake_popen):
                res1 = run_stage(StageRequest(project_root=project_root, engine_dir=engine_dir))
            self.assertFalse(res1.skip_cook)
            self.assertIn("-build", captured[0])
            self.assertIn("-cook", captured[0])
            self.assertIn("-stage", captured[0])
            self.assertIn("-skippak", captured[0])
            self.assertIn("-nodebuginfo", captured[0])
            self.assertNotIn("-pak", captured[0])
            self.assertEqual(Path(res1.staged_dir), (project_root / "Windows").resolve())

            # 2) 已有 Cooked 内容时自动切换为 -skipcook
            cooked_file = project_root / "Saved/Cooked/Windows/DemoProj/AssetRegistry.bin"
            cooked_file.parent.mkdir(parents=True)
            cooked_file.write_bytes(b"cooked")
            with mock.patch("plugins.oss_publisher.packer.cooker.subprocess.Popen", side_effect=fake_popen):
                res2 = run_stage(StageRequest(project_root=project_root, engine_dir=engine_dir))
            self.assertTrue(res2.skip_cook)
            self.assertIn("-skipcook", captured[1])
            self.assertIn("-skippak", captured[1])
            self.assertNotIn("-pak", captured[1])

    def test_pack_preview_renders_table_and_double_click_shows_pak_files(self):
        from PySide6.QtWidgets import QApplication, QHeaderView
        from launcher.plugin_api import PluginContext
        from plugins.oss_publisher.page import OssPublisherPage, PakContentsDialog

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            page = OssPublisherPage(PluginContext(root), storage=root / "config.json")
            try:
                page._event({
                    "event": "result",
                    "operation": "pack",
                    "ok": True,
                    "data": {
                        "dry_run": True,
                        "version": "1.00",
                        "effective_strategy": "full",
                        "pak_count": 2,
                        "paks": [
                            {
                                "id": "HotPackTest-Windows_Part000",
                                "role": "base",
                                "is_container": True,
                                "artifacts": [
                                    "HotPackTest/Content/Paks/HotPackTest-Windows_Part000.pak",
                                    "HotPackTest/Content/Paks/HotPackTest-Windows_Part000.utoc",
                                    "HotPackTest/Content/Paks/HotPackTest-Windows_Part000.ucas",
                                ],
                                "file_count": 2,
                                "total_bytes": 3072,
                                "rebuilt": True,
                                "files": [
                                    {"path": "HotPackTest/Content/Maps/Main.umap", "size": 2048},
                                    {"path": "Engine/Config/BaseEngine.ini", "size": 1024},
                                ],
                            },
                            {
                                "id": "HotPackTest-Windows_Part001",
                                "role": "base",
                                "is_container": True,
                                "artifacts": ["HotPackTest/Content/Paks/HotPackTest-Windows_Part001.pak"],
                                "file_count": 1,
                                "total_bytes": 512,
                                "rebuilt": True,
                                "files": [{"path": "HotPackTest/Content/Textures/T_Wall.uasset", "size": 512}],
                            },
                        ],
                    },
                })
                self.assertEqual(page.table.rowCount(), 2)
                self.assertEqual(page.table.item(0, 0).text(), "HotPackTest-Windows_Part000")
                self.assertEqual(page.table.item(0, 2).text(), "2")

                dialog = page._show_group(0, 0)
                self.assertIsInstance(dialog, PakContentsDialog)
                self.assertEqual(dialog.table.rowCount(), 2)
                self.assertEqual(
                    dialog.table.horizontalHeader().sectionResizeMode(0),
                    QHeaderView.ResizeMode.Interactive,
                )
                dialog.search.setText("BaseEngine")
                self.assertEqual(dialog.table.rowCount(), 1)
                self.assertEqual(dialog.table.item(0, 0).text(), "Engine/Config/BaseEngine.ini")
                dialog.close()
                app.processEvents()
            finally:
                page.shutdown()
                page.deleteLater()
                app.processEvents()


if __name__ == "__main__":
    unittest.main()
