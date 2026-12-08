"""启动性能优化回归测试：轻量预设摘要、快速着色器检测与防重复清单解析。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from launcher.plugin_api import PluginContext
from plugins.oss_publisher.page import OssPublisherPage
from plugins.oss_publisher.service import (
    OssPublisherService,
    _inspect_cooked_shader_mismatch,
    _read_manifest_version_fast,
)


app = QApplication.instance() or QApplication([])


class OssStartupPerformanceTests(unittest.TestCase):
    def test_read_manifest_version_fast_handles_large_head_tail_nested_and_corrupt(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)

            # 1. 标准大清单：version 在文件头部，后跟大量 paks 内容
            normal = root / "normal.json"
            payload = {
                "schema": 2,
                "mode": "io",
                "version": "2.34",
                "paks": [{"id": f"pak_{i}", "version": "9.99", "files": {"a": {"size": i}}} for i in range(500)],
            }
            normal.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            self.assertEqual(_read_manifest_version_fast(normal), "2.34")

            # 2. 嵌套对象含 version 字段在前，顶层 version 在尾部（超过 4KB 走回退）
            tail = root / "tail.json"
            tail_payload = {
                "meta": {"version": "0.01"},
                "paks": [{"id": f"pak_{i}", "files": {"x" * 40: {"size": i}}} for i in range(200)],
                "version": "3.15",
            }
            tail.write_text(json.dumps(tail_payload), encoding="utf-8")
            self.assertEqual(_read_manifest_version_fast(tail), "3.15")

            # 3. version 为 null
            null_ver = root / "null.json"
            null_ver.write_text(json.dumps({"schema": 2, "version": None}), encoding="utf-8")
            self.assertEqual(_read_manifest_version_fast(null_ver), "")

            # 4. 损坏文件安全降级
            corrupt = root / "corrupt.json"
            corrupt.write_text("{not valid json", encoding="utf-8")
            self.assertEqual(_read_manifest_version_fast(corrupt), "")

    def test_inspect_preset_summary_does_not_scan_cooked(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Demo.uproject").write_text(
                json.dumps({"FileVersion": 3, "EngineAssociation": "5.7"}),
                encoding="utf-8",
            )
            release = root / "Release"
            release.mkdir()
            (release / "PakManifest.json").write_text(
                json.dumps({"schema": 2, "version": "1.25", "paks": []}),
                encoding="utf-8",
            )
            preset_path = root / "oss.json"
            service = OssPublisherService(lambda: None, preset_path)
            preset = {
                "id": "p1",
                "project_root": str(root),
                "release_dir": str(release),
                "svn_url": "svn://example/demo",
            }
            with (
                patch("plugins.oss_publisher.service.inspect_cooked_dir", side_effect=AssertionError("不应扫描 Cooked")),
                patch("plugins.oss_publisher.service._inspect_cooked_shader_mismatch", side_effect=AssertionError("不应扫描着色器")),
            ):
                summary = service.inspect_preset_summary(preset)
            self.assertTrue(summary["root_exists"])
            self.assertEqual(summary["project_name"], "Demo")
            self.assertEqual(summary["engine_association"], "5.7")
            self.assertEqual(summary["svn_url"], "svn://example/demo")
            self.assertEqual(summary["manifest"]["version"], "1.25")

    def test_shader_mismatch_early_exits_without_entering_deep_content(self) -> None:
        with TemporaryDirectory() as temp:
            cooked = Path(temp) / "Windows"
            (cooked / "Engine").mkdir(parents=True)
            (cooked / "Engine" / "GlobalShaderCache-PCD3D_SM6.bin").write_bytes(b"sm6")
            deep_dir = cooked / "Game" / "Content" / "Maps" / "HeavyLevel"
            deep_dir.mkdir(parents=True)
            (deep_dir / "Asset.uasset").write_bytes(b"uasset")

            visited: list[Path] = []
            real_scandir = os.scandir

            def tracking_scandir(path):
                visited.append(Path(path))
                return real_scandir(path)

            with patch("plugins.oss_publisher.service.os.scandir", side_effect=tracking_scandir):
                mismatch, reason = _inspect_cooked_shader_mismatch(cooked, ("SM6",))

            self.assertFalse(mismatch)
            self.assertEqual(reason, "")
            self.assertNotIn(deep_dir, visited)

    def test_oss_page_init_reads_manifest_once_for_saved_preset(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            release = root / "Release"
            release.mkdir()
            manifest = release / "PakManifest.json"
            manifest.write_text(
                json.dumps({"schema": 2, "version": "1.08", "paks": []}),
                encoding="utf-8",
            )
            storage = root / "oss_config.json"
            storage.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "last_preset_id": "p1",
                        "presets": [
                            {
                                "id": "p1",
                                "preset_name": "Demo",
                                "project_name": "Demo",
                                "project_root": str(root),
                                "release_dir": str(release),
                                "pack_strategy": "patch",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            bloat_calls = 0
            version_calls = 0
            orig_bloat = OssPublisherPage.refresh_bloat_status
            orig_ver = OssPublisherPage.refresh_version_preview

            def count_bloat(self):
                nonlocal bloat_calls
                bloat_calls += 1
                return orig_bloat(self)

            def count_ver(self, *args, **kwargs):
                nonlocal version_calls
                version_calls += 1
                return orig_ver(self, *args, **kwargs)

            with (
                patch.object(OssPublisherPage, "_refresh_engines", lambda self: None),
                patch.object(OssPublisherPage, "refresh_bloat_status", count_bloat),
                patch.object(OssPublisherPage, "refresh_version_preview", count_ver),
            ):
                page = OssPublisherPage(PluginContext(Path.cwd()), storage=storage)
                try:
                    self.assertIn("1.08", page.version_preview_label.text())
                finally:
                    page.shutdown()

            self.assertEqual(bloat_calls, 1)
            self.assertEqual(version_calls, 1)


if __name__ == "__main__":
    unittest.main()
