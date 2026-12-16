"""Cook 静默期即时取消、WorkerJob 与 AutoPackOrchestrator 关闭清剿整棵子进程树专项测试。"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from PySide6.QtWidgets import QApplication

from launcher.plugin_api import PluginContext
from launcher.process_utils import windows_no_window_flags
from plugins.auto_pack.models import PackMode, PipelineConfig, StepId
from plugins.auto_pack.orchestrator import AutoPackOrchestrator
from plugins.oss_publisher.packer.config import PackError
from plugins.oss_publisher.packer.cooker import _run_streaming_process
from plugins.oss_publisher.page import WorkerJob


ROOT = Path(__file__).resolve().parents[1]
app = QApplication.instance() or QApplication([])


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        proc = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            creationflags=windows_no_window_flags(),
            check=False,
        )
        out = (proc.stdout or b"").decode("gbk", errors="replace")
        return str(pid) in out
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _wait_pid_dead(pid: int, timeout: float = 4.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _is_pid_alive(pid):
            return True
        time.sleep(0.05)
    return not _is_pid_alive(pid)


_FAKE_WORKER_WITH_NESTED_CHILD = """
import json, os, subprocess, sys, time
from pathlib import Path

req = json.loads(sys.stdin.read())
pid_file = Path(req['params']['pid_file'])
# 模拟 RunUAT/svn 派生出的深层子进程，并且 worker 故意忽略 cancel_file 以测试强杀兜底
grandchild = subprocess.Popen(
    [sys.executable, '-c', 'import time; time.sleep(60)'],
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
pid_file.write_text(f'{os.getpid()}\\n{grandchild.pid}\\n', encoding='utf-8')
print(json.dumps({'event': 'log', 'level': 'INFO', 'message': 'spawned'}), flush=True)
time.sleep(60)
"""


class _MockContext(PluginContext):
    def __init__(self, services: dict):
        super().__init__(ROOT)
        self._test_services = services

    def get_service(self, service_id: str):
        return self._test_services.get(service_id)


class CookAndSvnCancelCleanupTests(unittest.TestCase):
    def test_cooker_streaming_process_cancels_promptly_during_silent_phase(self):
        """验证 Cook/Stage/Build 子进程在静默无输出期间触发 cancel_event 能立即中止并杀光孙进程。"""
        script = (
            "import subprocess, sys, time; "
            "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
            "print(f'GRANDCHILD_PID={g.pid}', flush=True); "
            "time.sleep(60)"
        )
        lines: list[str] = []
        cancel_event = threading.Event()
        grandchild_box: list[int] = []

        def on_line(line: str) -> None:
            lines.append(line)
            if line.startswith("GRANDCHILD_PID="):
                grandchild_box.append(int(line.split("=", 1)[1]))
                threading.Timer(0.2, cancel_event.set).start()

        popen_kwargs = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "creationflags": windows_no_window_flags(new_process_group=True),
        }
        start = time.monotonic()
        with self.assertRaises(PackError) as ctx:
            _run_streaming_process([sys.executable, "-c", script], popen_kwargs, on_line, cancel_event=cancel_event)
        elapsed = time.monotonic() - start
        self.assertEqual(ctx.exception.code, "ERR_CANCELLED")
        self.assertLess(elapsed, 2.5)
        self.assertEqual(len(grandchild_box), 1)
        self.assertTrue(_wait_pid_dead(grandchild_box[0]))

    def test_worker_job_shutdown_kills_nested_child_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker_script = Path(tmp) / "fake_worker.py"
            worker_script.write_text(_FAKE_WORKER_WITH_NESTED_CHILD, encoding="utf-8")
            pid_file = Path(tmp) / "pids.txt"

            job = WorkerJob(worker_path=worker_script)
            job.start("stage", {"pid_file": str(pid_file)}, tmp)

            deadline = time.monotonic() + 5.0
            while not pid_file.is_file() and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.05)
            self.assertTrue(pid_file.is_file(), "fake worker did not start in time")
            worker_pid, grandchild_pid = [int(x) for x in pid_file.read_text(encoding="utf-8").splitlines()[:2]]
            self.assertTrue(_is_pid_alive(worker_pid))
            self.assertTrue(_is_pid_alive(grandchild_pid))

            job.shutdown()
            self.assertTrue(_wait_pid_dead(worker_pid))
            self.assertTrue(_wait_pid_dead(grandchild_pid))

    def test_orchestrator_shutdown_kills_running_worker_and_grandchild(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker_script = Path(tmp) / "fake_worker.py"
            worker_script.write_text(_FAKE_WORKER_WITH_NESTED_CHILD, encoding="utf-8")
            pid_file = Path(tmp) / "pids.txt"

            oss = {
                "inspect_project_state": lambda _preset: {
                    "project_root": tmp,
                    "project_name": "Demo",
                    "root_exists": True,
                    "dir_empty": False,
                    "has_svn": True,
                    "has_uproject": True,
                    "cooked": {"target_exists": False},
                    "runtime": {"runtime_ready": False},
                },
                "build_operation_params": lambda _preset, op, ov: {"pid_file": str(pid_file), **ov},
                "create_worker_job": lambda _parent=None: WorkerJob(worker_path=worker_script),
                "get_active_credentials": lambda _preset: {},
            }
            ctx = _MockContext({"oss.publisher": oss})
            enabled = {s: False for s in StepId}
            enabled[StepId.RUNTIME_BUILD] = True
            cfg = PipelineConfig(
                preset_id="p1",
                pack_mode=PackMode.LOCAL,
                enabled_steps=enabled,
            )
            orch = AutoPackOrchestrator(ctx)
            started = orch.start({"id": "p1", "project_root": tmp}, cfg)
            self.assertTrue(started)

            deadline = time.monotonic() + 5.0
            while not pid_file.is_file() and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.05)
            self.assertTrue(pid_file.is_file(), "orchestrator worker did not start in time")
            worker_pid, grandchild_pid = [int(x) for x in pid_file.read_text(encoding="utf-8").splitlines()[:2]]
            self.assertTrue(_is_pid_alive(worker_pid))
            self.assertTrue(_is_pid_alive(grandchild_pid))

            orch.shutdown()
            self.assertTrue(_wait_pid_dead(worker_pid))
            self.assertTrue(_wait_pid_dead(grandchild_pid))


if __name__ == "__main__":
    unittest.main()
