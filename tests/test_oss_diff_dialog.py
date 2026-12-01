"""测试双版本分包差异的新增/修改/移除分类、包内文件明细报告及双击查看弹窗。"""

from pathlib import Path
import json
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QHeaderView, QLineEdit, QWidget

from plugins.oss_publisher.core import contract as c
from plugins.oss_publisher.core.diff import (
    diff_manifests,
    format_diff_summary,
    load_pak_manifest_details,
)
from plugins.oss_publisher.diff_dialog import DiffDialog
from plugins.oss_publisher.page import PakContentsDialog


def _manifest_file(path: str, size: int, sha_char: str, category: str, pak_id: str) -> c.ManifestFile:
    sha = sha_char * 64
    return c.ManifestFile(
        path=path,
        size=size,
        sha256=sha,
        object_key=f"objects/sha256/{sha[:2]}/{sha}",
        category=category,
        pak_id=pak_id,
    )


def _make_manifest(version: str, files: list[c.ManifestFile], paks: list[c.PakGroup]) -> c.Manifest:
    all_files = sorted(files, key=lambda f: f.path)
    global_artifacts = sorted(f.path for f in all_files if f.pak_id == c.GLOBAL_PAK_ID)
    return c.Manifest(
        schema_version=c.CURRENT_SCHEMA_VERSION,
        project_name="HotPackTest",
        version=version,
        channel="stable",
        created_at="2026-11-30T15:30:00Z",
        app=c.AppInfo(
            game_exe="HotPackTest.exe",
            project_dir="HotPackTest",
            paks_dir="HotPackTest/Content/Paks",
            preserved_user_dirs=[],
        ),
        packaging=c.PackagingInfo(
            pack_mode="io",
            split_pak_size_mb=256,
            io_compression_format="Zlib",
            io_response_version=1,
            pak_count=len(paks),
            global_artifacts=global_artifacts,
            paks=sorted(paks, key=lambda p: p.id),
        ),
        total_files=len(all_files),
        total_size=sum(f.size for f in all_files),
        files=all_files,
    )


class _DummyPage(QWidget):
    def __init__(self, release_dir: str = ""):
        super().__init__()
        self.fields = {"release_dir": QLineEdit(release_dir)}
        self.context = type("Ctx", (), {"project_root": "."})()

    def params(self):
        return {"version": "1.03"}

    def credentials(self):
        return {}


class OssDiffDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_diff_manifests_distinguishes_added_modified_removed_and_inner_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_dir = root / "old"
            new_dir = root / "new"
            old_dir.mkdir()
            new_dir.mkdir()

            (old_dir / "PakManifest.json").write_text(
                json.dumps(
                    {
                        "schema": 2,
                        "mode": "io",
                        "paks": [
                            {
                                "id": "HotPackTest-Windows_Part000",
                                "role": "base",
                                "artifacts": ["HotPackTest/Content/Paks/HotPackTest-Windows_Part000.ucas"],
                                "files": {
                                    "HotPackTest/Content/Asset/NewMaterial.uasset": {"size": 656},
                                },
                            },
                            {
                                "id": "HotPackTest-Windows_Patch_1_P",
                                "role": "patch",
                                "artifacts": ["HotPackTest/Content/Paks/HotPackTest-Windows_Patch_1_P.ucas"],
                                "files": {
                                    "HotPackTest/Content/Asset/OldTemp.uasset": {"size": 512},
                                },
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (new_dir / "PakManifest.json").write_text(
                json.dumps(
                    {
                        "schema": 2,
                        "mode": "io",
                        "paks": [
                            {
                                "id": "HotPackTest-Windows_Part000",
                                "role": "base",
                                "artifacts": ["HotPackTest/Content/Paks/HotPackTest-Windows_Part000.ucas"],
                                "files": {
                                    "HotPackTest/Content/Asset/NewMaterial.uasset": {"size": 700},
                                },
                            },
                            {
                                "id": "HotPackTest-Windows_Patch_3_P",
                                "role": "patch",
                                "artifacts": [
                                    "HotPackTest/Content/Paks/HotPackTest-Windows_Patch_3_P.pak",
                                    "HotPackTest/Content/Paks/HotPackTest-Windows_Patch_3_P.ucas",
                                    "HotPackTest/Content/Paks/HotPackTest-Windows_Patch_3_P.utoc",
                                ],
                                "files": {
                                    "HotPackTest/AssetRegistry.bin": {"size": 145600},
                                    "HotPackTest/Content/Asset/NewMaterial3.uasset": {"size": 659},
                                    "HotPackTest/Content/Asset/NewMaterial3.uexp": {"size": 8192},
                                    "HotPackTest/Content/Maps/Main.umap": {"size": 7880},
                                },
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            global_files = [
                _manifest_file("HotPackTest/Content/Paks/global.ucas", 500, "a", "iostore", c.GLOBAL_PAK_ID),
                _manifest_file("HotPackTest/Content/Paks/global.utoc", 100, "b", "iostore", c.GLOBAL_PAK_ID),
            ]
            old_manifest = _make_manifest(
                "1.02",
                [
                    _manifest_file("HotPackTest.exe", 1000, "1", "executable", ""),
                    *global_files,
                    _manifest_file("HotPackTest/Content/Paks/HotPackTest-Windows_Part000.pak", 339, "2", "pak", "HotPackTest-Windows_Part000"),
                    _manifest_file("HotPackTest/Content/Paks/HotPackTest-Windows_Part000.ucas", 2000, "c", "iostore", "HotPackTest-Windows_Part000"),
                    _manifest_file("HotPackTest/Content/Paks/HotPackTest-Windows_Part000.utoc", 200, "d", "iostore", "HotPackTest-Windows_Part000"),
                    _manifest_file("HotPackTest/Content/Paks/HotPackTest-Windows_Patch_1_P.pak", 339, "3", "pak", "HotPackTest-Windows_Patch_1_P"),
                    _manifest_file("HotPackTest/Content/Paks/HotPackTest-Windows_Patch_1_P.ucas", 1500, "e", "iostore", "HotPackTest-Windows_Patch_1_P"),
                    _manifest_file("HotPackTest/Content/Paks/HotPackTest-Windows_Patch_1_P.utoc", 200, "f", "iostore", "HotPackTest-Windows_Patch_1_P"),
                ],
                [
                    c.PakGroup(
                        "HotPackTest-Windows_Part000",
                        True,
                        [
                            "HotPackTest/Content/Paks/HotPackTest-Windows_Part000.pak",
                            "HotPackTest/Content/Paks/HotPackTest-Windows_Part000.ucas",
                            "HotPackTest/Content/Paks/HotPackTest-Windows_Part000.utoc",
                        ],
                    ),
                    c.PakGroup(
                        "HotPackTest-Windows_Patch_1_P",
                        True,
                        [
                            "HotPackTest/Content/Paks/HotPackTest-Windows_Patch_1_P.pak",
                            "HotPackTest/Content/Paks/HotPackTest-Windows_Patch_1_P.ucas",
                            "HotPackTest/Content/Paks/HotPackTest-Windows_Patch_1_P.utoc",
                        ],
                    ),
                ],
            )
            new_manifest = _make_manifest(
                "1.03",
                [
                    _manifest_file("HotPackTest.exe", 1000, "1", "executable", ""),
                    *global_files,
                    _manifest_file("HotPackTest/Content/Paks/HotPackTest-Windows_Part000.pak", 339, "2", "pak", "HotPackTest-Windows_Part000"),
                    _manifest_file("HotPackTest/Content/Paks/HotPackTest-Windows_Part000.ucas", 2100, "4", "iostore", "HotPackTest-Windows_Part000"),
                    _manifest_file("HotPackTest/Content/Paks/HotPackTest-Windows_Part000.utoc", 200, "d", "iostore", "HotPackTest-Windows_Part000"),
                    _manifest_file("HotPackTest/Content/Paks/HotPackTest-Windows_Patch_3_P.pak", 42693, "5", "pak", "HotPackTest-Windows_Patch_3_P"),
                    _manifest_file("HotPackTest/Content/Paks/HotPackTest-Windows_Patch_3_P.ucas", 18862496, "6", "iostore", "HotPackTest-Windows_Patch_3_P"),
                    _manifest_file("HotPackTest/Content/Paks/HotPackTest-Windows_Patch_3_P.utoc", 24953, "7", "iostore", "HotPackTest-Windows_Patch_3_P"),
                ],
                [
                    c.PakGroup(
                        "HotPackTest-Windows_Part000",
                        True,
                        [
                            "HotPackTest/Content/Paks/HotPackTest-Windows_Part000.pak",
                            "HotPackTest/Content/Paks/HotPackTest-Windows_Part000.ucas",
                            "HotPackTest/Content/Paks/HotPackTest-Windows_Part000.utoc",
                        ],
                    ),
                    c.PakGroup(
                        "HotPackTest-Windows_Patch_3_P",
                        True,
                        [
                            "HotPackTest/Content/Paks/HotPackTest-Windows_Patch_3_P.pak",
                            "HotPackTest/Content/Paks/HotPackTest-Windows_Patch_3_P.ucas",
                            "HotPackTest/Content/Paks/HotPackTest-Windows_Patch_3_P.utoc",
                        ],
                    ),
                ],
            )

            summary = diff_manifests(
                old_manifest,
                new_manifest,
                old_pak_details=load_pak_manifest_details(old_dir),
                new_pak_details=load_pak_manifest_details(new_dir),
            )
            self.assertEqual(summary.added_pak_ids, ["HotPackTest-Windows_Patch_3_P"])
            self.assertEqual(summary.modified_pak_ids, ["HotPackTest-Windows_Part000"])
            self.assertEqual(summary.removed_pak_ids, ["HotPackTest-Windows_Patch_1_P"])
            self.assertEqual(
                summary.changed_pak_ids,
                ["HotPackTest-Windows_Part000", "HotPackTest-Windows_Patch_3_P"],
            )

            patch_detail = summary.pak_details["HotPackTest-Windows_Patch_3_P"]
            self.assertTrue(patch_detail["has_inner_files"])
            self.assertEqual(patch_detail["file_count"], 4)
            self.assertIn(
                "HotPackTest/Content/Asset/NewMaterial3.uasset",
                [item["path"] for item in patch_detail["files"]],
            )

            report = format_diff_summary(summary, markdown=True)
            self.assertIn("新增分包 (1): HotPackTest-Windows_Patch_3_P", report)
            self.assertIn("修改分包 (1): HotPackTest-Windows_Part000", report)
            self.assertIn("移除分包 (1): HotPackTest-Windows_Patch_1_P", report)
            self.assertIn("## 分包明细", report)
            self.assertIn("HotPackTest/Content/Asset/NewMaterial3.uasset", report)
            self.assertIn("HotPackTest/Content/Asset/OldTemp.uasset", report)

            page = _DummyPage(str(new_dir))
            dialog = DiffDialog(page)
            try:
                # 验证列宽可交互拖动，刷新数据时不重置用户已调整列宽
                self.assertEqual(
                    dialog.table.horizontalHeader().sectionResizeMode(0),
                    QHeaderView.ResizeMode.Interactive,
                )
                dialog.table.setColumnWidth(0, 333)
                dialog._event(
                    {
                        "event": "result",
                        "ok": True,
                        "data": {**summary.to_dict(), "report": report},
                    }
                )
                self.assertEqual(dialog.table.columnWidth(0), 333)
                self.assertEqual(dialog.table.rowCount(), 3)
                self.assertEqual(dialog.table.item(0, 0).text(), "HotPackTest-Windows_Patch_3_P")
                self.assertEqual(dialog.table.item(0, 1).text(), "新增")
                self.assertIn("4 (3产物)", dialog.table.item(0, 2).text())
                self.assertIn("NewMaterial3.uasset", dialog.table.item(0, 4).text())
                self.assertEqual(dialog.table.item(1, 1).text(), "修改")
                self.assertEqual(dialog.table.item(2, 1).text(), "移除")
                self.assertIn("新增分包 1 个（HotPackTest-Windows_Patch_3_P）", dialog.summary.text())

                child = dialog._show_pak_contents(0, 0)
                self.assertIsInstance(child, PakContentsDialog)
                self.assertEqual(child.windowTitle(), "包内文件清单 · HotPackTest-Windows_Patch_3_P")
                self.assertEqual(child.table.rowCount(), 4)
                child.search.setText("NewMaterial3")
                self.assertEqual(child.table.rowCount(), 2)
            finally:
                dialog.shutdown()
                dialog.close()
                page.close()


if __name__ == "__main__":
    unittest.main()
