"""操作系统级进程树清理、Windows Job Object 与 VCS CLI 取消/空闲超时测试。"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import unittest

from launcher.process_utils import (
    ActiveSubprocessRegistry,
    ProcessTreeJob,
    terminate_process_tree,
    windows_no_window_flags,
)
from plugins.vcs_manager import _run_cli_sync_detailed


_SPAWN_GRANDCHILD_SCRIPT = """
import subprocess, sys, time
g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
print(g.pid, flush=True)
time.sleep(60)
"""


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


def _wait_pid_dead(pid: int, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _is_pid_alive(pid):
            return True
        time.sleep(0.05)
    return not _is_pid_alive(pid)


class ProcessTreeCleanupTests(unittest.TestCase):
    def test_terminate_process_tree_kills_nested_grandchild(self):
        proc = subprocess.Popen(
            [sys.executable, "-c", _SPAWN_GRANDCHILD_SCRIPT],
            stdout=subprocess.PIPE,
            text=True,
            creationflags=windows_no_window_flags(),
        )
        job = ProcessTreeJob()
        job.assign_popen(proc)
        grandchild_pid = int(proc.stdout.readline().strip())
        self.assertTrue(_is_pid_alive(proc.pid))
        self.assertTrue(_is_pid_alive(grandchild_pid))

        terminate_process_tree(proc.pid, process=proc, job=job)
        if proc.stdout:
            proc.stdout.close()
        self.assertTrue(_wait_pid_dead(proc.pid))
        self.assertTrue(_wait_pid_dead(grandchild_pid))

    @unittest.skipUnless(os.name == "nt", "Windows Job Object 专属测试")
    def test_job_close_kills_process_tree_automatically(self):
        proc = subprocess.Popen(
            [sys.executable, "-c", _SPAWN_GRANDCHILD_SCRIPT],
            stdout=subprocess.PIPE,
            text=True,
            creationflags=windows_no_window_flags(),
        )
        job = ProcessTreeJob(kill_on_close=True)
        assigned = job.assign_popen(proc)
        grandchild_pid = int(proc.stdout.readline().strip())
        self.assertTrue(assigned)
        self.assertTrue(_is_pid_alive(grandchild_pid))

        job.close()
        proc.wait(timeout=3)
        if proc.stdout:
            proc.stdout.close()
        self.assertTrue(_wait_pid_dead(proc.pid))
        self.assertTrue(_wait_pid_dead(grandchild_pid))

    def test_active_subprocess_registry_terminate_all(self):
        registry = ActiveSubprocessRegistry()
        pids: list[int] = []
        procs: list[subprocess.Popen] = []
        for _ in range(2):
            proc = subprocess.Popen(
                [sys.executable, "-c", _SPAWN_GRANDCHILD_SCRIPT],
                stdout=subprocess.PIPE,
                text=True,
                creationflags=windows_no_window_flags(),
            )
            job = ProcessTreeJob()
            job.assign_popen(proc)
            gpid = int(proc.stdout.readline().strip())
            registry.register(proc, job=job)
            pids.extend([proc.pid, gpid])
            procs.append(proc)

        self.assertEqual(registry.active_count(), 2)
        registry.terminate_all()
        self.assertEqual(registry.active_count(), 0)
        for proc in procs:
            if proc.stdout:
                proc.stdout.close()
        for pid in pids:
            self.assertTrue(_wait_pid_dead(pid))

    def test_vcs_cli_sync_supports_cancel_and_idle_timeout(self):
        # 1. 验证 cancel_event 可在静默期快速终止并清掉孙进程
        cancel_event = threading.Event()
        pid_file_script = (
            "import subprocess, sys, time; "
            "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
            "print(g.pid, flush=True); "
            "time.sleep(60)"
        )
        timer = threading.Timer(0.35, cancel_event.set)
        timer.start()
        start = time.monotonic()
        try:
            code, stdout, _stderr, timed_out, cancelled = _run_cli_sync_detailed(
                sys.executable,
                ["-c", pid_file_script],
                timeout=30,
                cancel_event=cancel_event,
            )
        finally:
            timer.cancel()
        elapsed = time.monotonic() - start
        self.assertNotEqual(code, 0)
        self.assertTrue(cancelled)
        self.assertFalse(timed_out)
        self.assertLess(elapsed, 3.0)
        gpid = int(stdout.strip().splitlines()[0])
        self.assertTrue(_wait_pid_dead(gpid))

        # 2. 验证持续输出时不触发 idle_timeout，静默超过 idle_timeout 时触发超时
        noisy_script = "import time; [ (print(i, flush=True), time.sleep(0.15)) for i in range(4) ]"
        code2, out2, _err2, timed_out2, cancelled2 = _run_cli_sync_detailed(
            sys.executable,
            ["-c", noisy_script],
            timeout=None,
            idle_timeout=0.45,
        )
        self.assertEqual(code2, 0)
        self.assertFalse(timed_out2)
        self.assertFalse(cancelled2)
        self.assertIn("3", out2)

        silent_script = "import time; time.sleep(10)"
        code3, _out3, err3, timed_out3, cancelled3 = _run_cli_sync_detailed(
            sys.executable,
            ["-c", silent_script],
            timeout=None,
            idle_timeout=0.3,
        )
        self.assertNotEqual(code3, 0)
        self.assertTrue(timed_out3)
        self.assertFalse(cancelled3)
        self.assertIn("无输出", err3)


if __name__ == "__main__":
    unittest.main()
