"""跨平台子进程树管理与 Windows Job Object 基础设施（纯 OS 工具，无业务逻辑）。"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import threading
from typing import Any
from uuid import uuid4

logger = logging.getLogger(__name__)

_IS_WINDOWS = os.name == "nt"

if _IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _PROCESS_TERMINATE = 0x0001
    _PROCESS_SET_QUOTA = 0x0100

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
            ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE

    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL

    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE

    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL

    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL


def windows_no_window_flags(*, new_process_group: bool = False) -> int:
    """返回 Windows 子进程静默标志（非 Windows 返回 0）。"""
    if not _IS_WINDOWS:
        return 0
    flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if new_process_group:
        flags |= int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    return flags


class ProcessTreeJob:
    """Windows Job Object 封装，带 JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE 保障。

    进程绑定后，所有由其派生的多层子进程均自动归入该 Job：
    - 主动调用 `terminate()` 可原子级终止整棵进程树；
    - 即使宿主进程异常崩溃，句柄关闭时 Windows 内核也会自动清理整个进程树；
    - 非 Windows 平台或受限环境自动降级为空操作，配合 `terminate_process_tree` 兜底。
    """

    def __init__(self, *, kill_on_close: bool = True) -> None:
        self._lock = threading.Lock()
        self._handle: int | None = None
        self._assigned = False
        self._closed = False
        if not _IS_WINDOWS:
            return
        try:
            handle = _kernel32.CreateJobObjectW(None, None)
            if not handle:
                return
            if kill_on_close:
                info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
                info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                ok = _kernel32.SetInformationJobObject(
                    handle,
                    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                    ctypes.byref(info),
                    ctypes.sizeof(info),
                )
                if not ok:
                    _kernel32.CloseHandle(handle)
                    return
            self._handle = int(handle)
        except Exception as exc:
            logger.debug("创建 Windows Job Object 失败，将降级为 taskkill 清理：%s", exc)
            self._handle = None

    @property
    def active(self) -> bool:
        with self._lock:
            return bool(self._handle) and not self._closed

    @property
    def assigned(self) -> bool:
        with self._lock:
            return self._assigned

    def assign_pid(self, pid: int | None) -> bool:
        """将指定 PID 绑定到当前 Job Object。"""
        if not _IS_WINDOWS or not pid or int(pid) <= 0:
            return False
        with self._lock:
            if not self._handle or self._closed:
                return False
            proc_handle = _kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, int(pid))
            if not proc_handle:
                return False
            try:
                ok = bool(_kernel32.AssignProcessToJobObject(self._handle, proc_handle))
                if ok:
                    self._assigned = True
                return ok
            except Exception as exc:
                logger.debug("绑定进程 %s 至 Job Object 失败：%s", pid, exc)
                return False
            finally:
                _kernel32.CloseHandle(proc_handle)

    def assign_popen(self, process: subprocess.Popen[Any] | None) -> bool:
        if process is None:
            return False
        pid = getattr(process, "pid", None)
        return self.assign_pid(pid)

    def terminate(self, exit_code: int = 1) -> bool:
        """立即通过内核终止 Job 内全部进程。"""
        if not _IS_WINDOWS:
            return False
        with self._lock:
            if not self._handle or self._closed:
                return False
            try:
                return bool(_kernel32.TerminateJobObject(self._handle, int(exit_code)))
            except Exception as exc:
                logger.debug("TerminateJobObject 执行失败：%s", exc)
                return False

    def close(self) -> None:
        """释放 Job Object 句柄（若进程仍存活且启用了 KILL_ON_JOB_CLOSE，内核将自动终止进程树）。"""
        if not _IS_WINDOWS:
            self._closed = True
            return
        with self._lock:
            handle = self._handle
            self._handle = None
            self._closed = True
            self._assigned = False
        if handle:
            try:
                _kernel32.CloseHandle(handle)
            except Exception:
                pass

    def __enter__(self) -> ProcessTreeJob:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


def _run_taskkill_tree(pid: int) -> None:
    if not _IS_WINDOWS or pid <= 0:
        return
    try:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=windows_no_window_flags(),
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def terminate_process_tree(
    pid: int | None = None,
    *,
    process: subprocess.Popen[Any] | None = None,
    job: ProcessTreeJob | None = None,
    grace_sec: float = 0.0,
) -> None:
    """尽力彻底终止目标进程及其全部后代子进程（不会抛出异常）。"""
    resolved_pid = int(pid) if pid and int(pid) > 0 else 0
    if resolved_pid <= 0 and process is not None:
        proc_pid = getattr(process, "pid", None)
        if proc_pid and int(proc_pid) > 0:
            resolved_pid = int(proc_pid)

    if _IS_WINDOWS:
        job_terminated = False
        if job is not None and job.assigned:
            job_terminated = job.terminate(1)
        if process is not None and grace_sec > 0 and process.poll() is None and not job_terminated:
            try:
                process.terminate()
                process.wait(timeout=grace_sec)
            except (OSError, subprocess.TimeoutExpired):
                pass
        # 无论 Job 是否已触发，只要未能确认已退出或未绑定 Job，均用 taskkill /T /F 兜底清剿整棵树
        need_taskkill = (not job_terminated) or (process is not None and process.poll() is None)
        if resolved_pid > 0 and need_taskkill:
            _run_taskkill_tree(resolved_pid)
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
            try:
                process.wait(timeout=2.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if job is not None:
            job.close()
        return

    # POSIX 路径：优先终止进程组，再回退到单进程 terminate / kill
    killed_pg = False
    if resolved_pid > 0 and hasattr(os, "killpg"):
        try:
            pgid = os.getpgid(resolved_pid)
            os.killpg(pgid, signal.SIGTERM)
            killed_pg = True
        except OSError:
            pass
    if not killed_pg and process is not None and process.poll() is None:
        try:
            process.terminate()
        except OSError:
            pass
    if process is not None:
        try:
            process.wait(timeout=max(0.2, grace_sec))
        except subprocess.TimeoutExpired:
            if resolved_pid > 0 and hasattr(os, "killpg"):
                try:
                    os.killpg(os.getpgid(resolved_pid), signal.SIGKILL)
                except OSError:
                    pass
            try:
                process.kill()
                process.wait(timeout=2.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
    if job is not None:
        job.close()


class ActiveSubprocessRegistry:
    """线程安全的活跃子进程注册表，用于插件关闭时一键清理所有在途子进程树。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[subprocess.Popen[Any] | None, ProcessTreeJob | None, int]] = {}

    def register(
        self,
        process: subprocess.Popen[Any] | None = None,
        *,
        job: ProcessTreeJob | None = None,
        pid: int | None = None,
    ) -> str:
        token = uuid4().hex
        resolved_pid = int(pid) if pid else int(getattr(process, "pid", 0) or 0)
        with self._lock:
            self._entries[token] = (process, job, resolved_pid)
        return token

    def unregister(self, token: str) -> None:
        if not token:
            return
        with self._lock:
            self._entries.pop(token, None)

    def active_count(self) -> int:
        with self._lock:
            return len(self._entries)

    def terminate_all(self) -> None:
        with self._lock:
            items = list(self._entries.values())
            self._entries.clear()
        for process, job, pid in items:
            terminate_process_tree(pid, process=process, job=job)


__all__ = [
    "ActiveSubprocessRegistry",
    "ProcessTreeJob",
    "terminate_process_tree",
    "windows_no_window_flags",
]
