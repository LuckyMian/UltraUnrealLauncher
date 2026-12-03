import hashlib
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from plugins.oss_publisher.packer.cook_index import (
    CookFingerprint,
    build_file_cache,
    extract_file_cache,
    load_index,
    save_index,
)
from plugins.oss_publisher.packer.config import PackError
from plugins.oss_publisher.packer.manifest import FileRecord, PakEntry, PakManifest
from plugins.oss_publisher.packer.pipeline import _change_summary
from plugins.oss_publisher.packer.stage_sync import SourceFile, collect_source_files
from plugins.oss_publisher.page import PakContentsDialog


class IncrementalHashTests(unittest.TestCase):
    def _fixture(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        cooked = root / "cooked"
        cooked.mkdir()
        (cooked / "Demo").mkdir()
        (cooked / "Demo" / "A.uasset").write_bytes(b"old-a")
        (cooked / "Demo" / "B.umap").write_bytes(b"old-bb")
        manifest = root / "Manifest_UFSFiles_Win64.txt"
        manifest.write_text("Demo/A.uasset\nDemo/B.umap\n", encoding="utf-8")
        return temp, root, cooked, manifest

    def test_index_v1_compatibility_and_v2_file_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cook_index.json"
            path.write_text(json.dumps({"version": 1, "project_name": "Demo"}), encoding="utf-8")
            self.assertEqual(load_index(path)["version"], 1)
            source = SimpleNamespace(rel="Demo\\A.uasset", size=5, mtime_ns=7, sha1="a" * 40)
            cached = build_file_cache([source])
            self.assertEqual(cached, {"Demo/A.uasset": [5, 7, "a" * 40]})
            save_index(
                path,
                fingerprint=CookFingerprint("f" * 40, 1, 5),
                project_name="Demo",
                mode="io",
                split_size_mb=256,
                manifest_sha1="m" * 40,
                published_at="2026-12-03T00:00:00Z",
                files=cached,
            )
            loaded = load_index(path)
            self.assertEqual(loaded["version"], 2)
            self.assertEqual(extract_file_cache(loaded), {"Demo/A.uasset": (5, 7, "a" * 40)})
            loaded["files"]["bad"] = [1, 2, ""]
            loaded["files"]["invalid"] = [1]
            self.assertEqual(extract_file_cache(loaded), {"Demo/A.uasset": (5, 7, "a" * 40)})

    def test_collect_reuses_matching_cache_and_reports_recomputed_progress(self):
        temp, root, cooked, manifest = self._fixture()
        self.addCleanup(temp.cleanup)
        initial = collect_source_files(manifest, cooked, project_root=root, project_name="Demo")
        cache = build_file_cache(initial)
        (cooked / "Demo" / "A.uasset").write_bytes(b"new-a-content")
        events = []
        stats = {}
        current = collect_source_files(
            manifest,
            cooked,
            project_root=root,
            project_name="Demo",
            cached_hashes=cache,
            on_progress=lambda *event: events.append(event),
            stats=stats,
        )
        self.assertEqual(stats["reused_count"], 1)
        self.assertEqual(stats["recomputed_count"], 1)
        self.assertEqual(stats["recomputed_rels"], ["Demo/A.uasset"])
        self.assertEqual(current[1].sha1, initial[1].sha1)
        self.assertNotEqual(current[0].sha1, initial[0].sha1)
        self.assertGreaterEqual(len(events), 2)
        self.assertEqual(events[-1][:4], (1, 1, events[-1][3], events[-1][3]))
        self.assertEqual(events[-1][4], "Demo/A.uasset")

    def test_hash_cancel_is_observed_during_read(self):
        temp, root, cooked, manifest = self._fixture()
        self.addCleanup(temp.cleanup)
        cancel = threading.Event()
        with self.assertRaises(PackError) as caught:
            collect_source_files(
                manifest,
                cooked,
                project_root=root,
                project_name="Demo",
                on_progress=lambda *event: cancel.set(),
                cancel_event=cancel,
            )
        self.assertEqual(caught.exception.code, "ERR_CANCELLED")

    def test_change_summary_counts_categories_and_pseudo_changes(self):
        old_sha = hashlib.sha1(b"same").hexdigest()
        previous = PakManifest(
            paks=[PakEntry("Demo-Part000", files={"Demo/A.uasset": FileRecord(4, old_sha), "Demo/Old.umap": FileRecord(3, "d" * 40)})]
        )
        sources = [
            SourceFile("Demo/A.uasset", Path("A"), 4, old_sha, 1),
            SourceFile("Demo/New.umap", Path("B"), 8, "e" * 40, 1),
        ]
        plan = SimpleNamespace(added=["Demo/New.umap"], modified=[], deleted=["Demo/Old.umap"])
        summary = _change_summary(
            sources,
            plan,
            previous,
            {"reused_count": 1, "recomputed_count": 1, "recomputed_bytes": 4, "recomputed_rels": ["Demo/A.uasset"]},
            False,
        )
        self.assertEqual(summary["pseudo_changed_count"], 1)
        self.assertEqual(summary["changed_files_count"], 1)
        self.assertEqual(summary["changed_bytes"], 8)
        self.assertEqual(summary["by_category"]["map"], {"count": 1, "bytes": 8})
        self.assertEqual(summary["top_changed_files"][0]["status"], "added")


class IncrementalHashUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_trigger_file_filter_keeps_search_and_interactive_columns(self):
        dialog = PakContentsDialog(
            "Demo-Part000",
            "summary",
            [{"path": "Demo/A.uasset", "size": 4}, {"path": "Demo/B.umap", "size": 8}],
            lambda value: f"{value} B",
            trigger_files=[{"path": "Demo/B.umap", "size": 8, "status": "modified"}],
        )
        self.addCleanup(dialog.close)
        dialog.changed_only.setChecked(True)
        self.assertEqual(dialog.table.rowCount(), 1)
        self.assertEqual(dialog.table.item(0, 0).text(), "Demo/B.umap")
        dialog.search.setText("B.umap")
        self.assertEqual(dialog.table.rowCount(), 1)
        dialog.search.setText("A.uasset")
        self.assertEqual(dialog.table.rowCount(), 0)
        self.assertEqual(dialog.table.horizontalHeader().sectionResizeMode(0).name, "Interactive")


if __name__ == "__main__":
    unittest.main()
