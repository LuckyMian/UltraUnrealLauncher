"""跨平台子进程树管理与 Windows Job Object 基础设施（纯 OS 工具，无业务逻辑）。"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import json
import logging
import os
import shlex
import signal
import subprocess
import threading
import time
from typing import Any, Callable, Iterable
from uuid import uuid4

try:
    import psutil  # type: ignore[import-untyped]
except ImportError:
    psutil = None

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


@dataclass(frozen=True)
class ProcessSnapshot:
    """OS 级进程快照（零业务字段）。"""

    pid: int
    ppid: int = 0
    name: str = ""
    exe: str = ""
    cmdline: tuple[str, ...] = ()
    cmdline_text: str = ""
    cwd: str = ""
    create_time: float | None = None


@dataclass
class ProcessCleanupReport:
    """定向进程终止执行报告。"""

    scanned_count: int = 0
    matched_pids: list[int] = field(default_factory=list)
    terminated_pids: list[int] = field(default_factory=list)
    already_exited_pids: list[int] = field(default_factory=list)
    failed_pids: dict[int, str] = field(default_factory=dict)
    skipped_protected_pids: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    elapsed_sec: float = 0.0
    timed_out: bool = False
    details: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "scanned_count": self.scanned_count,
            "matched_pids": list(self.matched_pids),
            "terminated_pids": list(self.terminated_pids),
            "already_exited_pids": list(self.already_exited_pids),
            "failed_pids": {str(k): str(v) for k, v in self.failed_pids.items()},
            "skipped_protected_pids": list(self.skipped_protected_pids),
            "warnings": list(self.warnings),
            "elapsed_sec": self.elapsed_sec,
            "timed_out": self.timed_out,
            "details": list(self.details),
        }


def _split_cmdline_safe(cmdline_text: str) -> tuple[str, ...]:
    text = (cmdline_text or "").strip()
    if not text:
        return ()
    try:
        return tuple(shlex.split(text, posix=not _IS_WINDOWS))
    except ValueError:
        return tuple(text.split())


def _list_processes_windows_cim(*, timeout_sec: float = 10.0) -> list[ProcessSnapshot]:
    """Windows 无 psutil 时回退：通过 PowerShell Get-CimInstance Win32_Process 隐藏窗口枚举进程。"""
    if not _IS_WINDOWS:
        return []
    ps_cmd = (
        "Get-CimInstance Win32_Process | "
        "Select-Object ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine | "
        "ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=windows_no_window_flags(),
            timeout=max(1.0, float(timeout_sec)),
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("Get-CimInstance 进程枚举失败：%s", exc)
        return []
    raw = (proc.stdout or "").strip()
    if proc.returncode != 0 or not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        logger.debug("解析 Win32_Process JSON 失败：%s", exc)
        return []
    rows = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
    snapshots: list[ProcessSnapshot] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            pid = int(row.get("ProcessId") or 0)
            ppid = int(row.get("ParentProcessId") or 0)
        except (TypeError, ValueError):
            continue
        if pid <= 0:
            continue
        name = str(row.get("Name") or "")
        exe = str(row.get("ExecutablePath") or "")
        cmdline_text = str(row.get("CommandLine") or "")
        snapshots.append(
            ProcessSnapshot(
                pid=pid,
                ppid=ppid,
                name=name,
                exe=exe,
                cmdline=_split_cmdline_safe(cmdline_text),
                cmdline_text=cmdline_text,
                cwd="",
                create_time=None,
            )
        )
    return snapshots


def list_processes(*, include_cwd: bool = True, timeout_sec: float = 10.0) -> list[ProcessSnapshot]:
    """枚举当前系统活跃进程快照。优先使用 psutil，缺省时 Windows 回退 Win32_Process CIM 查询。"""
    if psutil is not None:
        snapshots: list[ProcessSnapshot] = []
        attrs = ["pid", "ppid", "name", "exe", "cmdline", "create_time"]
        try:
            for proc in psutil.process_iter(attrs):
                try:
                    info = proc.info or {}
                    pid = int(info.get("pid") or 0)
                    if pid <= 0:
                        continue
                    ppid = int(info.get("ppid") or 0)
                    name = str(info.get("name") or "")
                    exe = str(info.get("exe") or "")
                    raw_cmdline = info.get("cmdline") or ()
                    cmdline = tuple(str(arg) for arg in raw_cmdline if arg is not None)
                    try:
                        cmdline_text = subprocess.list2cmdline(cmdline) if cmdline else ""
                    except Exception:
                        cmdline_text = " ".join(cmdline)
                    cwd = ""
                    if include_cwd:
                        try:
                            cwd = str(proc.cwd() or "")
                        except (OSError, psutil.Error):
                            cwd = ""
                    ctime = info.get("create_time")
                    create_time = float(ctime) if ctime is not None else None
                    snapshots.append(
                        ProcessSnapshot(
                            pid=pid,
                            ppid=ppid,
                            name=name,
                            exe=exe,
                            cmdline=cmdline,
                            cmdline_text=cmdline_text,
                            cwd=cwd,
                            create_time=create_time,
                        )
                    )
                except (OSError, psutil.Error):
                    continue
            return snapshots
        except Exception as exc:
            logger.debug("psutil.process_iter 异常，尝试回退：%s", exc)
    if _IS_WINDOWS:
        return _list_processes_windows_cim(timeout_sec=timeout_sec)
    return []


def get_ancestor_pids(
    pid: int | None = None,
    snapshots: list[ProcessSnapshot] | None = None,
) -> set[int]:
    """返回指定 PID 及其全部祖先 PID 集合（含自身，防环）。"""
    target_pid = int(pid) if pid and int(pid) > 0 else os.getpid()
    if target_pid <= 0:
        return set()
    proc_list = snapshots if snapshots is not None else list_processes(include_cwd=False)
    ppid_map = {int(s.pid): int(s.ppid) for s in proc_list if int(s.pid) > 0}
    ancestors: set[int] = {target_pid}
    cur = target_pid
    while True:
        parent = ppid_map.get(cur, 0)
        if parent <= 0 or parent in ancestors:
            break
        ancestors.add(parent)
        cur = parent
    return ancestors


def collect_descendant_pids(
    root_pids: Iterable[int],
    snapshots: list[ProcessSnapshot] | None = None,
) -> set[int]:
    """收集给定根 PID 集合的全部后代 PID（不含根自身，防环）。"""
    roots = {int(p) for p in root_pids if int(p) > 0}
    if not roots:
        return set()
    proc_list = snapshots if snapshots is not None else list_processes(include_cwd=False)
    children_map: dict[int, list[int]] = {}
    for snap in proc_list:
        p = int(snap.pid)
        pp = int(snap.ppid)
        if p > 0 and pp > 0:
            children_map.setdefault(pp, []).append(p)
    visited: set[int] = set(roots)
    descendants: set[int] = set()
    queue: deque[int] = deque(roots)
    while queue:
        cur = queue.popleft()
        for child in children_map.get(cur, ()):
            if child not in visited:
                visited.add(child)
                descendants.add(child)
                queue.append(child)
    return descendants


def _terminate_single_pid(pid: int, grace_sec: float = 1.5) -> str:
    """终止单个进程（返回 'terminated' / 'already_exited' / 错误描述）。"""
    if pid <= 0 or pid == os.getpid():
        return "protected_self"
    if psutil is not None:
        try:
            proc = psutil.Process(pid)
        except psutil.NoSuchProcess:
            return "already_exited"
        except psutil.AccessDenied as exc:
            return f"access_denied: {exc}"
        except psutil.Error as exc:
            return f"psutil_error: {exc}"
        try:
            proc.terminate()
            try:
                proc.wait(timeout=max(0.0, float(grace_sec)))
                return "terminated"
            except psutil.TimeoutExpired:
                pass
            if _IS_WINDOWS:
                _run_taskkill_tree(pid)
            else:
                try:
                    proc.kill()
                except psutil.Error:
                    pass
            try:
                proc.wait(timeout=1.5)
                return "terminated"
            except psutil.NoSuchProcess:
                return "terminated"
            except psutil.TimeoutExpired:
                return "still_alive_after_kill"
        except psutil.NoSuchProcess:
            return "already_exited"
        except psutil.AccessDenied as exc:
            if _IS_WINDOWS:
                _run_taskkill_tree(pid)
                try:
                    if not psutil.pid_exists(pid):
                        return "terminated"
                except Exception:
                    pass
            return f"access_denied: {exc}"
        except Exception as exc:
            return str(exc)

    # 无 psutil 回退
    try:
        terminate_process_tree(pid, grace_sec=grace_sec)
        return "terminated"
    except Exception as exc:
        return str(exc)


def _interpret_match_result(raw: Any) -> tuple[bool, str]:
    if isinstance(raw, tuple) and len(raw) >= 1:
        return bool(raw[0]), str(raw[1] if len(raw) >= 2 and raw[1] is not None else "")
    if isinstance(raw, str):
        return bool(raw.strip()), raw.strip()
    return bool(raw), ""


def terminate_matching_processes(
    matcher: Callable[[ProcessSnapshot], bool | str | tuple[bool, str]],
    *,
    snapshots: list[ProcessSnapshot] | None = None,
    protected_pids: Iterable[int] = (),
    include_ancestors: bool = True,
    grace_sec: float = 1.5,
    budget_sec: float = 8.0,
    wait_handle_release_sec: float = 0.0,
    dry_run: bool = False,
    terminator: Callable[[int, float], str | bool] | None = None,
) -> ProcessCleanupReport:
    """按 matcher 筛选并受控终止匹配进程，强制保护自身及祖先链并遵守时间预算。"""
    started = time.monotonic()
    effective_budget = max(0.2, float(budget_sec))
    proc_list = snapshots if snapshots is not None else list_processes(include_cwd=True, timeout_sec=min(10.0, effective_budget))
    report = ProcessCleanupReport(scanned_count=len(proc_list))

    protected: set[int] = {os.getpid()}
    protected.update(int(p) for p in protected_pids if int(p) > 0)
    if include_ancestors:
        protected.update(get_ancestor_pids(os.getpid(), proc_list))

    candidates: list[tuple[ProcessSnapshot, str]] = []
    for snap in proc_list:
        pid = int(snap.pid)
        if pid <= 0:
            continue
        try:
            matched, reason = _interpret_match_result(matcher(snap))
        except Exception as exc:
            report.warnings.append(f"matcher 评估 pid={pid} 异常：{exc}")
            continue
        if not matched:
            continue
        if pid in protected:
            report.skipped_protected_pids.append(pid)
            continue
        candidates.append((snap, reason))
        report.matched_pids.append(pid)

    if dry_run:
        for snap, reason in candidates:
            report.details.append(
                {
                    "pid": snap.pid,
                    "ppid": snap.ppid,
                    "name": snap.name,
                    "reason": reason,
                    "status": "dry_run",
                    "cmdline_text": snap.cmdline_text,
                }
            )
        report.elapsed_sec = round(time.monotonic() - started, 3)
        return report

    for snap, reason in candidates:
        remaining = effective_budget - (time.monotonic() - started)
        if remaining <= 0.0:
            report.timed_out = True
            report.warnings.append(f"进程清理达到时间预算（{effective_budget:.1f}s），停止继续终止剩余目标")
            break
        per_proc_grace = min(max(0.0, float(grace_sec)), max(0.1, remaining * 0.5))
        if terminator is not None:
            try:
                res = terminator(snap.pid, per_proc_grace)
                outcome = "terminated" if res is True else ("failed" if res is False else str(res))
            except Exception as exc:
                outcome = str(exc)
        else:
            outcome = _terminate_single_pid(snap.pid, grace_sec=per_proc_grace)

        if outcome == "terminated":
            report.terminated_pids.append(snap.pid)
        elif outcome == "already_exited":
            report.already_exited_pids.append(snap.pid)
        else:
            report.failed_pids[snap.pid] = outcome

        report.details.append(
            {
                "pid": snap.pid,
                "ppid": snap.ppid,
                "name": snap.name,
                "reason": reason,
                "status": outcome,
                "cmdline_text": snap.cmdline_text,
            }
        )

    if report.terminated_pids and wait_handle_release_sec > 0.0 and not report.timed_out:
        remaining = effective_budget - (time.monotonic() - started)
        pause = min(float(wait_handle_release_sec), 2.0, max(0.0, remaining))
        if pause > 0.0:
            time.sleep(pause)

    report.elapsed_sec = round(time.monotonic() - started, 3)
    return report


__all__ = [
    "ActiveSubprocessRegistry",
    "ProcessCleanupReport",
    "ProcessSnapshot",
    "ProcessTreeJob",
    "collect_descendant_pids",
    "get_ancestor_pids",
    "list_processes",
    "terminate_matching_processes",
    "terminate_process_tree",
    "windows_no_window_flags",
]
