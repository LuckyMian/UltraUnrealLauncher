"""回归测试：BUG-008 大工程哈希超时白名单/保活与多线程并发 SHA-1 哈希。"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from plugins.oss_publisher.packer.config import PackError
from plugins.oss_publisher.packer.stage_sync import collect_source_files


class ParallelHashTests(unittest.TestCase):
    def _build_fixture(self, root: Path, count: int = 32):
        cooked = root / "Saved" / "Cooked" / "Windows"
        stage = root / "Saved" / "StagedBuilds" / "Windows"
        engine = root / "EngineRoot"
        manifest = stage / "Manifest_UFSFiles_Win64.txt"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        lines = []
        for idx in range(count):
            rel = f"DemoProject/Content/Sub{idx % 4}/Asset_{idx:03d}.uasset"
            target = cooked / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(f"payload-{idx}-".encode("utf-8") * ((idx % 7) + 1) * 128)
            lines.append(f"{rel}\t2026-12-07T00:00:00.000Z")
        manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return manifest, cooked, stage, engine

    def test_parallel_hashing_matches_single_thread_order_and_digests(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            manifest, cooked, stage, engine = self._build_fixture(root, count=40)
            progress_events: list[tuple[int, int, int, int, str]] = []
            stats_single: dict = {}
            stats_parallel: dict = {}

            single = collect_source_files(
                manifest, cooked, stage, engine, root, "DemoProject",
                stats=stats_single, hash_workers=1,
            )
            parallel = collect_source_files(
                manifest, cooked, stage, engine, root, "DemoProject",
                on_progress=lambda c, t, bd, bt, rel: progress_events.append((c, t, bd, bt, rel)),
                stats=stats_parallel, hash_workers=4,
            )

            self.assertEqual(len(single), 40)
            self.assertEqual([(f.rel, f.size, f.sha1) for f in parallel], [(f.rel, f.size, f.sha1) for f in single])
            self.assertEqual(stats_parallel["recomputed_count"], 40)
            self.assertEqual(stats_parallel["recomputed_bytes"], stats_single["recomputed_bytes"])
            self.assertTrue(progress_events)
            self.assertEqual(progress_events[-1][0], 40)
            self.assertEqual(progress_events[-1][1], 40)
            completed_seq = [item[0] for item in progress_events]
            self.assertEqual(completed_seq, sorted(completed_seq))

    def test_parallel_hashing_respects_cancel_event(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            manifest, cooked, stage, engine = self._build_fixture(root, count=24)
            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(PackError) as ctx:
                collect_source_files(
                    manifest, cooked, stage, engine, root, "DemoProject",
                    cancel_event=cancel, hash_workers=4,
                )
            self.assertEqual(ctx.exception.code, "ERR_CANCELLED")


class WorkerTimeoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def test_pack_dry_run_and_scan_operations_use_long_timeout(self):
        from plugins.oss_publisher.page import WorkerJob

        for op in ("pack_dry_run", "dry_run", "scan", "diff", "verify", "pack", "publish"):
            self.assertEqual(
                WorkerJob.resolve_timeout_ms(op),
                WorkerJob.DEFAULT_LONG_TIMEOUT_MS,
                msg=f"{op} 应使用长任务超时",
            )
        self.assertEqual(WorkerJob.resolve_timeout_ms("unknown_quick_op"), WorkerJob.DEFAULT_SHORT_TIMEOUT_MS)
        self.assertEqual(WorkerJob.resolve_timeout_ms("pack_dry_run", timeout_ms=12345), 12345)

    def test_stdout_progress_event_refreshes_timeout_timer(self):
        from plugins.oss_publisher.page import WorkerJob

        job = WorkerJob()
        try:
            job.busy = True
            job._timeout_ms = 60_000
            payload = b'{"event":"progress","phase":"hash_diff","completed":10,"total":100}\n'
            with mock.patch.object(job.process, "readAllStandardOutput", return_value=payload):
                with mock.patch.object(job.timeout, "start") as start_mock:
                    job._stdout()
            start_mock.assert_called_once_with(60_000)
        finally:
            job.busy = False


if __name__ == "__main__":
    unittest.main()
