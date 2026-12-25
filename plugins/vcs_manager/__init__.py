"""独立版本控制插件：提供 SVN 仓库检查、冲突解决、过滤规则管理与插件批量检查服务。"""

from __future__ import annotations

import inspect
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Any, Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from launcher.plugin_api import LauncherPlugin, MenuActionSpec, PluginContext, PluginInfo
from launcher.process_utils import (
    ActiveSubprocessRegistry,
    ProcessTreeJob,
    terminate_process_tree,
    windows_no_window_flags,
)

from .batch_plugins_dialog import BatchPluginsVcsDialog
from .detector import (
    RepoDetectionResult,
    detect_repo,
    find_git_executable,
    find_svn_executable,
    has_tortoise_svn_gui,
    load_tool_config,
    save_tool_config,
    verify_executable,
)
from .git_client import (
    build_git_fetch_args,
    build_git_pull_args,
    build_git_status_args,
    parse_git_status_porcelain_v2,
)
from .git_panel import GitRepoDialog
from .ignore_rules import resolve_git_ignore_bat_path, resolve_ignore_bat_path
from .repo_store import SvnRepoStore, repo_path_key
from .svn_client import (
    build_cleanup_args,
    build_status_args,
    build_update_args,
    clear_readonly_for_paths,
    ensure_svn_tmp_dir,
    needs_cleanup_from_error,
    parse_svn_error_details,
    parse_svn_status_xml,
    resolve_wc_root_fallback,
)
from .svn_panel import SvnRepoDialog
from .svn_repo_manager_tab import SvnRepoManagerTab
from .tool_install_dialog import ToolInstallDialog


def _path_key(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _decode_cli_bytes(raw: bytes) -> str:
    for enc in ("utf-8", "gbk", "mbcs"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _run_cli_sync_detailed(
    exe: str,
    args: list[str],
    *,
    cwd: str | None = None,
    timeout: int | float | None = 300,
    idle_timeout: int | float | None = None,
    cancel_event: threading.Event | None = None,
    registry: ActiveSubprocessRegistry | None = None,
) -> tuple[int, str, str, bool, bool]:
    """执行同步 CLI 子进程，支持 cancel_event、空闲超时、Job Object 与进程树清理。

    返回 `(returncode, stdout, stderr, timed_out, cancelled)`。
    """
    if cancel_event is not None and cancel_event.is_set():
        return -1, "", "操作已取消", False, True

    creationflags = windows_no_window_flags()
    job = ProcessTreeJob()
    try:
        proc = subprocess.Popen(
            [exe, *args],
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        job.close()
        return -1, "", str(exc), False, False

    job.assign_popen(proc)
    reg_token = registry.register(proc, job=job) if registry is not None else ""

    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []
    activity_lock = threading.Lock()
    last_activity = [time.monotonic()]

    def _pump(stream, bucket: list[bytes]) -> None:
        if stream is None:
            return
        read_fn = getattr(stream, "read1", stream.read)
        try:
            while True:
                chunk = read_fn(4096)
                if not chunk:
                    break
                bucket.append(chunk)
                with activity_lock:
                    last_activity[0] = time.monotonic()
        except OSError:
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

    t_out = threading.Thread(target=_pump, args=(proc.stdout, stdout_chunks), daemon=True)
    t_err = threading.Thread(target=_pump, args=(proc.stderr, stderr_chunks), daemon=True)
    t_out.start()
    t_err.start()

    started_at = time.monotonic()
    timed_out = False
    cancelled = False
    timeout_reason = ""
    try:
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                terminate_process_tree(proc.pid, process=proc, job=job)
                break
            now = time.monotonic()
            if timeout is not None and timeout > 0 and (now - started_at) >= float(timeout):
                timed_out = True
                timeout_reason = f"命令执行超时（超过 {int(timeout)} 秒）"
                terminate_process_tree(proc.pid, process=proc, job=job)
                break
            if idle_timeout is not None and idle_timeout > 0:
                with activity_lock:
                    idle_elapsed = now - last_activity[0]
                if idle_elapsed >= float(idle_timeout):
                    timed_out = True
                    timeout_reason = f"命令长时间无输出响应（空闲超过 {int(idle_timeout)} 秒）"
                    terminate_process_tree(proc.pid, process=proc, job=job)
                    break
            time.sleep(0.05)
    finally:
        if registry is not None and reg_token:
            registry.unregister(reg_token)
        if proc.poll() is None:
            terminate_process_tree(proc.pid, process=proc, job=job)
        else:
            job.close()
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)

    stdout_text = _decode_cli_bytes(b"".join(stdout_chunks))
    stderr_text = _decode_cli_bytes(b"".join(stderr_chunks))
    if cancelled:
        return -1, stdout_text, stderr_text or "操作已取消", False, True
    if timed_out:
        err_msg = f"{timeout_reason}" + (f"：{stderr_text.strip()}" if stderr_text.strip() else "")
        return -1, stdout_text, err_msg, True, False
    return int(proc.returncode or 0), stdout_text, stderr_text, False, False


def _run_cli_sync(
    exe: str,
    args: list[str],
    *,
    cwd: str | None = None,
    timeout: int | float | None = 300,
    idle_timeout: int | float | None = None,
    cancel_event: threading.Event | None = None,
    registry: ActiveSubprocessRegistry | None = None,
) -> tuple[int, str, str]:
    code, stdout, stderr, _timed_out, _cancelled = _run_cli_sync_detailed(
        exe,
        args,
        cwd=cwd,
        timeout=timeout,
        idle_timeout=idle_timeout,
        cancel_event=cancel_event,
        registry=registry,
    )
    return code, stdout, stderr


_DEFAULT_RUN_CLI_SYNC = _run_cli_sync


def _invoke_cli_sync(
    exe: str,
    args: list[str],
    *,
    cwd: str | None = None,
    timeout: int | float | None = 300,
    idle_timeout: int | float | None = None,
    cancel_event: threading.Event | None = None,
    registry: ActiveSubprocessRegistry | None = None,
) -> tuple[int, str, str, bool, bool]:
    """统一入口：正常走 _run_cli_sync_detailed；若单测 monkeypatch 了 _run_cli_sync 则兼容走 mock。"""
    if _run_cli_sync is not _DEFAULT_RUN_CLI_SYNC:
        kwargs: dict = {}
        if cwd is not None:
            kwargs["cwd"] = cwd
        if timeout is not None:
            kwargs["timeout"] = timeout
        code, stdout, stderr = _run_cli_sync(exe, args, **kwargs)
        return int(code), stdout, stderr, False, False
    return _run_cli_sync_detailed(
        exe,
        args,
        cwd=cwd,
        timeout=timeout,
        idle_timeout=idle_timeout,
        cancel_event=cancel_event,
        registry=registry,
    )


def _is_same_or_nested(path_a: str, path_b: str) -> bool:
    key_a = repo_path_key(path_a).rstrip("\\/")
    key_b = repo_path_key(path_b).rstrip("\\/")
    if not key_a or not key_b:
        return False
    if key_a == key_b:
        return True
    sep = os.sep.lower()
    return key_a.startswith(key_b + sep) or key_b.startswith(key_a + sep)


class VcsCheckerService:
    """暴露给工程管理、引擎管理与自动打包的版本控制检查服务。"""

    def __init__(self, context: PluginContext) -> None:
        self.context = context
        self._svn_dialogs: dict[str, SvnRepoDialog] = {}
        self._git_dialogs: dict[str, GitRepoDialog] = {}
        self._batch_dialogs: dict[str, BatchPluginsVcsDialog] = {}
        self._active_procs = ActiveSubprocessRegistry()

    def detect_repo(self, target_path: str, *, allow_parent_search: bool = True) -> RepoDetectionResult:
        return detect_repo(target_path, allow_parent_search=allow_parent_search)

    def get_svn_executable(self) -> str:
        cfg = load_tool_config()
        return find_svn_executable(cfg.get("svn_path", ""))

    def get_git_executable(self) -> str:
        cfg = load_tool_config()
        return find_git_executable(cfg.get("git_path", ""))

    def inspect_svn_repo(
        self,
        target_path: str,
        *,
        include_remote: bool = True,
        timeout: int | float = 600,
        cancel_event: threading.Event | None = None,
    ) -> dict:
        svn_exe = self.get_svn_executable()
        if not svn_exe:
            return {
                "ok": False,
                "svn_exe": "",
                "repo_root": str(target_path),
                "locked": False,
                "incomplete": False,
                "incomplete_items": [],
                "local_changes": [],
                "remote_updates": [],
                "conflicts": [],
                "clean": False,
                "timed_out": False,
                "cancelled": False,
                "error": "未检测到 svn.exe 命令行工具",
                "entries": [],
            }
        args = build_status_args(target_path, show_updates=include_remote)
        code, stdout, stderr, timed_out, cancelled = _invoke_cli_sync(
            svn_exe,
            args,
            timeout=timeout,
            cancel_event=cancel_event,
            registry=self._active_procs,
        )
        if code != 0:
            return {
                "ok": False,
                "returncode": code, "stderr": stderr, "svn_exe": svn_exe,
                "repo_root": str(target_path),
                "locked": needs_cleanup_from_error(stderr),
                "incomplete": False,
                "incomplete_items": [],
                "local_changes": [],
                "remote_updates": [],
                "conflicts": [],
                "clean": False,
                "timed_out": timed_out,
                "cancelled": cancelled,
                "error": stderr.strip() or stdout.strip() or f"svn status 退出码 {code}",
                "entries": [],
            }
        try:
            summary = parse_svn_status_xml(stdout, target_path)
        except Exception as exc:
            return {
                "ok": False,
                "returncode": code, "stderr": stderr, "svn_exe": svn_exe,
                "repo_root": str(target_path),
                "locked": False,
                "incomplete": False,
                "incomplete_items": [],
                "local_changes": [],
                "remote_updates": [],
                "conflicts": [],
                "clean": False,
                "timed_out": False,
                "cancelled": False,
                "error": f"解析 SVN 状态失败：{exc}",
                "entries": [],
            }
        local_list = [
            {"path": e.path, "full_path": e.full_path, "status": e.item_status, "label": e.local_label}
            for e in summary.committable
        ]
        remote_list = [
            {"path": e.path, "full_path": e.full_path, "status": e.repos_item_status, "label": e.remote_label}
            for e in summary.remote_updates
        ]
        conflict_list = [
            {"path": e.path, "full_path": e.full_path, "label": e.conflict_label}
            for e in summary.conflicts
        ]
        incomplete_list = [
            {"path": e.path, "full_path": e.full_path, "status": e.item_status, "label": e.local_label}
            for e in summary.incomplete_entries
        ]
        return {
            "ok": True,
            "returncode": code, "stderr": stderr, "svn_exe": svn_exe,
            "repo_root": str(target_path),
            "locked": summary.locked,
            "incomplete": summary.has_incomplete,
            "incomplete_items": incomplete_list,
            "local_changes": local_list,
            "remote_updates": remote_list,
            "conflicts": conflict_list,
            "clean": (
                not summary.has_local_changes
                and not summary.conflicts
                and not summary.locked
                and not summary.has_incomplete
            ),
            "timed_out": False,
            "cancelled": False,
            "error": "",
            "entries": local_list,
        }

    def resolve_svn_wc_root(
        self,
        target_path: str,
        *,
        timeout: int | float = 15,
        cancel_event: threading.Event | None = None,
    ) -> str:
        """解析 SVN 工作副本根目录：目录自身已含 `.svn` 直接命中，否则优先 `svn info --show-item wc-root`，失败走本地 `.svn` 回退。"""
        raw = str(target_path or "").strip()
        if not raw:
            return ""
        try:
            direct = Path(raw)
            if direct.is_dir() and (direct / ".svn").is_dir():
                return str(direct)
        except OSError:
            pass
        svn_exe = self.get_svn_executable()
        if svn_exe:
            code, stdout, _stderr, _timed_out, cancelled = _invoke_cli_sync(
                svn_exe,
                ["info", "--show-item", "wc-root", "--non-interactive", raw],
                timeout=timeout,
                cancel_event=cancel_event,
                registry=self._active_procs,
            )
            if not cancelled and code == 0:
                first_line = next((line.strip() for line in (stdout or "").splitlines() if line.strip()), "")
                if first_line and (os.sep in first_line or "/" in first_line or ":" in first_line):
                    return str(Path(first_line))
        return resolve_wc_root_fallback(raw)

    def _call_cleanup_compat(
        self,
        target_path: str,
        *,
        cancel_event: threading.Event | None = None,
        auto_clear_readonly: bool = False,
        pre_cleanup_hook: Callable[[str], Any] | None = None,
    ) -> dict:
        """签名兼容地调用 self.cleanup_svn_repo（兼容单测 monkeypatch）。"""
        fn = self.cleanup_svn_repo
        kwargs: dict[str, Any] = {}
        try:
            params = inspect.signature(fn).parameters
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            if cancel_event is not None and (has_var_kw or "cancel_event" in params):
                kwargs["cancel_event"] = cancel_event
            if has_var_kw or "auto_clear_readonly" in params:
                kwargs["auto_clear_readonly"] = auto_clear_readonly
            if pre_cleanup_hook is not None and (has_var_kw or "pre_cleanup_hook" in params):
                kwargs["pre_cleanup_hook"] = pre_cleanup_hook
        except (TypeError, ValueError):
            if cancel_event is not None:
                kwargs["cancel_event"] = cancel_event
        res = fn(target_path, **kwargs)
        return res if isinstance(res, dict) else {"ok": bool(res), "error": "" if res else "svn cleanup 失败"}

    def cleanup_svn_repo(
        self,
        target_path: str,
        *,
        timeout: int | float = 600,
        cancel_event: threading.Event | None = None,
        auto_clear_readonly: bool = False,
        pre_cleanup_hook: Callable[[str], Any] | None = None,
    ) -> dict:
        svn_exe = self.get_svn_executable()
        if not svn_exe:
            return {
                "ok": False,
                "wc_root": str(target_path),
                "attempts": 0,
                "stdout": "",
                "stderr": "",
                "timed_out": False,
                "cancelled": False,
                "error": "未检测到 svn.exe 命令行工具",
                "error_codes": [],
                "blocked_paths": [],
                "blocked_rel_paths": [],
                "readonly_cleared": [],
                "access_denied": False,
                "work_queue_stuck": False,
            }
        wc_root = self.resolve_svn_wc_root(target_path, cancel_event=cancel_event) or str(target_path)
        pre_cleanup_result: Any = None
        if callable(pre_cleanup_hook):
            try:
                pre_cleanup_result = pre_cleanup_hook(wc_root)
            except Exception:
                pre_cleanup_result = None
        if cancel_event is not None and cancel_event.is_set():
            return {
                "ok": False,
                "wc_root": wc_root,
                "attempts": 0,
                "stdout": "",
                "stderr": "操作已取消",
                "timed_out": False,
                "cancelled": True,
                "error": "操作已取消",
                "error_codes": [],
                "blocked_paths": [],
                "blocked_rel_paths": [],
                "readonly_cleared": [],
                "access_denied": False,
                "work_queue_stuck": False,
                "pre_cleanup_result": pre_cleanup_result,
            }

        ensure_svn_tmp_dir(wc_root)
        attempts = 1
        code, stdout, stderr, timed_out, cancelled = _invoke_cli_sync(
            svn_exe,
            build_cleanup_args(wc_root),
            timeout=timeout,
            cancel_event=cancel_event,
            registry=self._active_procs,
        )
        details = parse_svn_error_details(stderr, stdout, wc_root)
        readonly_cleared: list[str] = []

        # E720005 拒绝访问时，按安全边界解除目标文件只读属性后最多重试 1 次（总计 <= 2 次）
        if (
            code != 0
            and not cancelled
            and not timed_out
            and auto_clear_readonly
            and details.get("access_denied")
            and details.get("blocked_paths")
        ):
            cleared = clear_readonly_for_paths(wc_root, details["blocked_paths"])
            if cleared:
                readonly_cleared = cleared
                ensure_svn_tmp_dir(wc_root)
                attempts = 2
                code, stdout, stderr, timed_out, cancelled = _invoke_cli_sync(
                    svn_exe,
                    build_cleanup_args(wc_root),
                    timeout=timeout,
                    cancel_event=cancel_event,
                    registry=self._active_procs,
                )
                details = parse_svn_error_details(stderr, stdout, wc_root)

        return {
            "ok": code == 0,
            "wc_root": wc_root,
            "attempts": attempts,
            "stdout": stdout,
            "stderr": stderr,
            "timed_out": timed_out,
            "cancelled": cancelled,
            "error": "" if code == 0 else (stderr.strip() or stdout.strip() or f"svn cleanup 退出码 {code}"),
            "error_codes": details["error_codes"],
            "blocked_paths": details["blocked_paths"],
            "blocked_rel_paths": details["blocked_rel_paths"],
            "readonly_cleared": readonly_cleared,
            "access_denied": bool(details["access_denied"]),
            "work_queue_stuck": bool(details["work_queue_stuck"]),
            "pre_cleanup_result": pre_cleanup_result,
        }

    def update_svn_repo(
        self,
        target_path: str,
        *,
        idle_timeout: int | float = 600,
        cancel_event: threading.Event | None = None,
        auto_clear_readonly: bool = True,
        pre_cleanup_hook: Callable[[str], Any] | None = None,
    ) -> dict:
        svn_exe = self.get_svn_executable()
        if not svn_exe:
            return {
                "ok": False,
                "updated": False,
                "conflicts": [],
                "incomplete": False,
                "timed_out": False,
                "cancelled": False,
                "stdout": "",
                "stderr": "",
                "error": "未检测到 svn.exe",
            }
        ensure_svn_tmp_dir(target_path)
        code, stdout, stderr, timed_out, cancelled = _invoke_cli_sync(
            svn_exe,
            build_update_args(target_path),
            timeout=None,
            idle_timeout=idle_timeout,
            cancel_event=cancel_event,
            registry=self._active_procs,
        )
        if code != 0 and not cancelled and not timed_out and needs_cleanup_from_error(stderr):
            first_error = stderr.strip() or stdout.strip()
            ensure_svn_tmp_dir(target_path)
            cleanup_res = self._call_cleanup_compat(
                target_path,
                cancel_event=cancel_event,
                auto_clear_readonly=auto_clear_readonly,
                pre_cleanup_hook=pre_cleanup_hook,
            )
            if cleanup_res.get("cancelled"):
                return {
                    "ok": False,
                    "updated": False,
                    "conflicts": [],
                    "incomplete": False,
                    "timed_out": False,
                    "cancelled": True,
                    "failed_phase": "cleanup",
                    "cleanup_ok": False,
                    "cleanup_result": cleanup_res,
                    "stdout": str(cleanup_res.get("stdout") or ""),
                    "stderr": str(cleanup_res.get("stderr") or "操作已取消"),
                    "error": str(cleanup_res.get("error") or "操作已取消"),
                }
            if not cleanup_res.get("ok"):
                # 严禁在 cleanup 失败后盲目重试 svn update，避免真实 E720005 被 E155037 掩盖
                return {
                    "ok": False,
                    "updated": False,
                    "conflicts": [],
                    "incomplete": False,
                    "timed_out": bool(cleanup_res.get("timed_out")),
                    "cancelled": False,
                    "failed_phase": "cleanup",
                    "cleanup_ok": False,
                    "cleanup_result": cleanup_res,
                    "cleanup_attempts": int(cleanup_res.get("attempts") or 1),
                    "error_codes": list(cleanup_res.get("error_codes") or []),
                    "blocked_paths": list(cleanup_res.get("blocked_paths") or []),
                    "blocked_rel_paths": list(cleanup_res.get("blocked_rel_paths") or []),
                    "readonly_cleared": list(cleanup_res.get("readonly_cleared") or []),
                    "access_denied": bool(cleanup_res.get("access_denied")),
                    "original_error": first_error,
                    "stdout": str(cleanup_res.get("stdout") or ""),
                    "stderr": str(cleanup_res.get("stderr") or ""),
                    "error": str(cleanup_res.get("error") or first_error or "svn cleanup 失败"),
                }
            code, stdout, stderr, timed_out, cancelled = _invoke_cli_sync(
                svn_exe,
                build_update_args(target_path),
                timeout=None,
                idle_timeout=idle_timeout,
                cancel_event=cancel_event,
                registry=self._active_procs,
            )
        if code != 0:
            return {
                "ok": False,
                "updated": False,
                "conflicts": [],
                "incomplete": False,
                "timed_out": timed_out,
                "cancelled": cancelled,
                "stdout": stdout,
                "stderr": stderr,
                "error": stderr.strip() or stdout.strip() or f"svn update 退出码 {code}",
            }
        after = (
            self.inspect_svn_repo(target_path, include_remote=False, cancel_event=cancel_event)
            if cancel_event is not None
            else self.inspect_svn_repo(target_path, include_remote=False)
        )
        if not after.get("ok"):
            return {
                "ok": False,
                "updated": False,
                "conflicts": [],
                "incomplete": False,
                "timed_out": bool(after.get("timed_out")),
                "cancelled": bool(after.get("cancelled")),
                "stdout": stdout,
                "stderr": stderr,
                "error": str(after.get("error") or "SVN 更新后状态核验失败"),
            }
        conflicts = after.get("conflicts", [])
        still_incomplete = bool(after.get("incomplete"))
        error_msg = ""
        if conflicts:
            error_msg = f"拉取后存在 {len(conflicts)} 个冲突文件"
        elif still_incomplete:
            error_msg = "SVN 更新结束后工作副本仍处于不完整（incomplete）状态，请检查网络/服务端后重试"
        return {
            "ok": len(conflicts) == 0 and not still_incomplete,
            "updated": True,
            "conflicts": conflicts,
            "incomplete": still_incomplete,
            "timed_out": False,
            "cancelled": False,
            "stdout": stdout,
            "stderr": stderr,
            "error": error_msg,
        }

    def sync_single_repo(
        self,
        repo_path: str,
        *,
        allow_pull: bool = True,
        pull_only: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> dict:
        path = Path(repo_path)
        if not path.is_dir():
            return {"path": str(repo_path), "vcs_type": "none", "status": "missing", "message": "目录不存在"}
        det = self.detect_repo(str(path), allow_parent_search=False)
        if det.vcs_type == "svn":
            def _inspect_svn() -> dict:
                if cancel_event is not None:
                    return self.inspect_svn_repo(str(path), include_remote=True, cancel_event=cancel_event)
                return self.inspect_svn_repo(str(path), include_remote=True)

            def _cleanup_svn() -> dict:
                return self._call_cleanup_compat(
                    str(path),
                    cancel_event=cancel_event,
                    auto_clear_readonly=True,
                )

            def _update_svn() -> dict:
                if cancel_event is not None:
                    return self.update_svn_repo(str(path), cancel_event=cancel_event)
                return self.update_svn_repo(str(path))

            def _cleanup_failed_payload(cleanup_res: dict) -> dict:
                if cleanup_res.get("cancelled"):
                    return {"path": str(path), "vcs_type": "svn", "status": "cancelled", "message": "操作已取消"}
                return {
                    "path": str(path),
                    "vcs_type": "svn",
                    "status": "error",
                    "failed_phase": "cleanup",
                    "cleanup_ok": False,
                    "error_codes": list(cleanup_res.get("error_codes") or []),
                    "blocked_rel_paths": list(cleanup_res.get("blocked_rel_paths") or []),
                    "access_denied": bool(cleanup_res.get("access_denied")),
                    "readonly_cleared": list(cleanup_res.get("readonly_cleared") or []),
                    "message": str(cleanup_res.get("error") or "svn cleanup 失败"),
                }

            info = _inspect_svn()
            if not info["ok"] and info.get("locked") and not info.get("cancelled"):
                cleanup_res = _cleanup_svn()
                if not cleanup_res.get("ok"):
                    return _cleanup_failed_payload(cleanup_res)
                info = _inspect_svn()
            if info.get("cancelled"):
                return {"path": str(path), "vcs_type": "svn", "status": "cancelled", "message": "操作已取消"}
            if not info["ok"]:
                return {"path": str(path), "vcs_type": "svn", "status": "error", "message": info["error"]}
            if info["conflicts"]:
                return {
                    "path": str(path),
                    "vcs_type": "svn",
                    "status": "conflict",
                    "message": f"存在 {len(info['conflicts'])} 个冲突",
                    "conflicts": info["conflicts"],
                }
            local_changes = info["local_changes"]
            if local_changes and not pull_only:
                return {
                    "path": str(path),
                    "vcs_type": "svn",
                    "status": "dirty",
                    "message": f"存在 {len(local_changes)} 项本地未提交改动",
                    "local_changes": local_changes,
                }
            pull_only_note = (
                f"（仅拉取模式，已跳过 {len(local_changes)} 项本地改动）"
                if (pull_only and local_changes)
                else ""
            )
            needs_pull = bool(info["remote_updates"] or info.get("incomplete"))
            if not needs_pull:
                return {
                    "path": str(path),
                    "vcs_type": "svn",
                    "status": "up_to_date",
                    "message": f"已是最新{pull_only_note}",
                }
            if not allow_pull:
                if info.get("incomplete"):
                    return {
                        "path": str(path),
                        "vcs_type": "svn",
                        "status": "outdated",
                        "message": f"工作副本不完整（incomplete），需要执行 svn update 补全{pull_only_note}",
                    }
                return {
                    "path": str(path),
                    "vcs_type": "svn",
                    "status": "outdated",
                    "message": f"远端有 {len(info['remote_updates'])} 项更新待拉取{pull_only_note}",
                }
            if info.get("incomplete"):
                cleanup_res = _cleanup_svn()
                if not cleanup_res.get("ok"):
                    return _cleanup_failed_payload(cleanup_res)
            upd = _update_svn()
            if upd.get("cancelled"):
                return {"path": str(path), "vcs_type": "svn", "status": "cancelled", "message": "操作已取消"}
            if not upd["ok"]:
                status = "conflict" if upd.get("conflicts") else "error"
                err_payload: dict[str, Any] = {
                    "path": str(path),
                    "vcs_type": "svn",
                    "status": status,
                    "message": upd["error"],
                }
                if upd.get("failed_phase"):
                    err_payload["failed_phase"] = upd["failed_phase"]
                    err_payload["cleanup_ok"] = bool(upd.get("cleanup_ok", False))
                    err_payload["error_codes"] = list(upd.get("error_codes") or [])
                    err_payload["blocked_rel_paths"] = list(upd.get("blocked_rel_paths") or [])
                    err_payload["access_denied"] = bool(upd.get("access_denied"))
                return err_payload
            return {
                "path": str(path),
                "vcs_type": "svn",
                "status": "updated",
                "message": (
                    f"已补全不完整工作副本并同步远端{pull_only_note}"
                    if info.get("incomplete")
                    else f"已拉取 {len(info['remote_updates'])} 项远端更新{pull_only_note}"
                ),
            }

        if det.vcs_type == "git":
            git_exe = self.get_git_executable()
            if not git_exe:
                return {"path": str(path), "vcs_type": "git", "status": "error", "message": "未检测到 git.exe"}
            _f_code, _f_out, _f_err, _f_to, f_cancel = _invoke_cli_sync(
                git_exe,
                build_git_fetch_args(str(path)),
                timeout=300,
                cancel_event=cancel_event,
                registry=self._active_procs,
            )
            if f_cancel:
                return {"path": str(path), "vcs_type": "git", "status": "cancelled", "message": "操作已取消"}
            code, stdout, stderr, _s_to, s_cancel = _invoke_cli_sync(
                git_exe,
                build_git_status_args(str(path)),
                timeout=120,
                cancel_event=cancel_event,
                registry=self._active_procs,
            )
            if s_cancel:
                return {"path": str(path), "vcs_type": "git", "status": "cancelled", "message": "操作已取消"}
            if code != 0:
                return {"path": str(path), "vcs_type": "git", "status": "error", "message": stderr.strip() or f"git status 退出码 {code}"}
            summary = parse_git_status_porcelain_v2(stdout, str(path))
            if summary.conflicts or summary.merging or summary.rebasing:
                return {"path": str(path), "vcs_type": "git", "status": "conflict", "message": "Git 仓库存在冲突或未完成合并"}
            if summary.has_local_changes:
                return {
                    "path": str(path),
                    "vcs_type": "git",
                    "status": "dirty",
                    "message": f"存在 {len(summary.local_changes)} 项本地未提交改动",
                }
            if summary.behind <= 0:
                return {"path": str(path), "vcs_type": "git", "status": "up_to_date", "message": "已是最新"}
            if not allow_pull:
                return {"path": str(path), "vcs_type": "git", "status": "outdated", "message": f"落后远端 {summary.behind} 个提交"}
            p_code, p_out, p_err, _p_to, p_cancel = _invoke_cli_sync(
                git_exe,
                build_git_pull_args(str(path)) + ["--ff-only"],
                timeout=600,
                cancel_event=cancel_event,
                registry=self._active_procs,
            )
            if p_cancel:
                return {"path": str(path), "vcs_type": "git", "status": "cancelled", "message": "操作已取消"}
            if p_code != 0:
                return {"path": str(path), "vcs_type": "git", "status": "error", "message": p_err.strip() or p_out.strip() or f"git pull 退出码 {p_code}"}
            return {"path": str(path), "vcs_type": "git", "status": "updated", "message": f"已拉取 {summary.behind} 个远端提交"}

        return {"path": str(path), "vcs_type": "none", "status": "skipped", "message": "未检测到 SVN/Git 仓库"}

    def ensure_svn_cli(
        self,
        *,
        tortoise_without_cli: bool = False,
        parent: QWidget | None = None,
    ) -> str:
        cfg = load_tool_config()
        exe = find_svn_executable(cfg.get("svn_path", ""))
        if exe:
            return exe
        dialog = ToolInstallDialog(
            "svn",
            tortoise_without_cli=tortoise_without_cli or has_tortoise_svn_gui(),
            parent=parent,
        )
        if dialog.exec() == ToolInstallDialog.DialogCode.Accepted and dialog.resolved_path:
            return dialog.resolved_path
        return ""

    def ensure_git_cli(self, *, parent: QWidget | None = None) -> str:
        cfg = load_tool_config()
        exe = find_git_executable(cfg.get("git_path", ""))
        if exe:
            return exe
        dialog = ToolInstallDialog("git", parent=parent)
        if dialog.exec() == ToolInstallDialog.DialogCode.Accepted and dialog.resolved_path:
            return dialog.resolved_path
        return ""

    def open_repo_checker(
        self,
        target_path: str,
        display_name: str = "",
        *,
        allow_parent_search: bool = True,
        pull_only: bool = False,
        parent: QWidget | None = None,
    ) -> SvnRepoDialog | GitRepoDialog | None:
        result = self.detect_repo(target_path, allow_parent_search=allow_parent_search)
        if result.vcs_type == "none":
            QMessageBox.information(
                parent,
                "未检测到版本控制",
                f"当前项目没有版本控制（未检测到 SVN 或 Git 仓库）：\n\n{target_path}",
            )
            return None
        if result.vcs_type == "git":
            git_exe = result.cli_path or self.ensure_git_cli(parent=parent)
            if not git_exe:
                return None
            repo_root = result.root_path or result.target_path
            key = _path_key(repo_root)
            existing = self._git_dialogs.get(key)
            if existing is not None:
                existing.show()
                existing.raise_()
                existing.activateWindow()
                return existing
            dialog = GitRepoDialog(
                repo_root,
                display_name or Path(repo_root).name,
                git_exe,
                project_root=self.context.project_root,
                parent=parent,
            )
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            self._git_dialogs[key] = dialog
            dialog.finished.connect(lambda _res, k=key: self._release_git_dialog(k))
            dialog.show()
            return dialog

        # SVN 分支
        svn_exe = result.cli_path
        if not svn_exe:
            svn_exe = self.ensure_svn_cli(
                tortoise_without_cli=result.tortoise_without_cli,
                parent=parent,
            )
            if not svn_exe:
                return None

        wc_root = result.root_path or result.target_path
        key = _path_key(wc_root)
        existing = self._svn_dialogs.get(key)
        if existing is not None:
            existing.set_pull_only(pull_only)
            existing.show()
            existing.raise_()
            existing.activateWindow()
            return existing

        dialog = SvnRepoDialog(
            wc_root,
            display_name or Path(wc_root).name,
            svn_exe,
            project_root=self.context.project_root,
            pull_only=pull_only,
            parent=parent,
        )
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._svn_dialogs[key] = dialog
        dialog.finished.connect(lambda _res, k=key: self._release_svn_dialog(k))
        dialog.show()
        return dialog

    def open_batch_plugin_checker(
        self,
        plugins: list[dict],
        scope_title: str,
        *,
        parent: QWidget | None = None,
    ) -> BatchPluginsVcsDialog | None:
        if not plugins:
            QMessageBox.information(parent, "提示", "当前没有可检查的已安装插件。")
            return None
        key = scope_title.strip() or "default"
        existing = self._batch_dialogs.get(key)
        if existing is not None:
            existing.close()

        dialog = BatchPluginsVcsDialog(
            plugins,
            scope_title,
            ensure_svn_cli=self.ensure_svn_cli,
            open_single_panel=self.open_repo_checker,
            project_root=self.context.project_root,
            parent=parent,
        )
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._batch_dialogs[key] = dialog
        dialog.finished.connect(lambda _res, k=key: self._release_batch_dialog(k))
        dialog.show()
        return dialog

    def _release_svn_dialog(self, key: str) -> None:
        dialog = self._svn_dialogs.pop(key, None)
        if dialog is not None:
            dialog.setParent(None)

    def _release_git_dialog(self, key: str) -> None:
        dialog = self._git_dialogs.pop(key, None)
        if dialog is not None:
            dialog.setParent(None)

    def _release_batch_dialog(self, key: str) -> None:
        dialog = self._batch_dialogs.pop(key, None)
        if dialog is not None:
            dialog.setParent(None)

    def shutdown(self) -> None:
        self._active_procs.terminate_all()
        for dialog in list(self._svn_dialogs.values()):
            dialog.close()
        self._svn_dialogs.clear()
        for dialog in list(self._git_dialogs.values()):
            dialog.close()
        self._git_dialogs.clear()
        for dialog in list(self._batch_dialogs.values()):
            dialog.close()
        self._batch_dialogs.clear()


class VcsEnvironmentTab(QWidget):
    """\u300c\u73af\u5883\u8bbe\u7f6e\u300d\u9009\u9879\u5361\uff1a\u7ba1\u7406\u672c\u673a SVN / Git \u547d\u4ee4\u884c\u5de5\u5177\u53ca UE \u8fc7\u6ee4\u89c4\u5219\u811a\u672c\u3002"""

    def __init__(self, context: PluginContext, service: VcsCheckerService) -> None:
        super().__init__()
        self.context = context
        self.service = service
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(16)
        desc = QLabel(
            "\u7ba1\u7406\u672c\u673a SVN / Git \u547d\u4ee4\u884c\u5de5\u5177\u53ca UE \u8fc7\u6ee4\u89c4\u5219\u811a\u672c\u3002"
            "\u53ef\u5728\u300c\u5de5\u7a0b\u7ba1\u7406\u300d\u53f3\u952e\u70b9\u51fb\u300c\u68c0\u67e5\u9879\u76ee\u2026\u300d\uff0c\u6216\u5728\u300c\u5f15\u64ce\u7ba1\u7406 \u2192 \u5df2\u5b89\u88c5\u63d2\u4ef6\u300d\u70b9\u51fb\u300c\u68c0\u67e5\u63d2\u4ef6\u72b6\u6001\u2026\u300d\u4f7f\u7528\u5b8c\u6574\u68c0\u67e5\u529f\u80fd\u3002"
        )
        desc.setObjectName("description")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        svn_group = QGroupBox("SVN \u547d\u4ee4\u884c\u5ba2\u6237\u7aef\uff08svn.exe\uff09")
        svn_layout = QVBoxLayout(svn_group)
        self.svn_status = QLabel()
        self.svn_status.setWordWrap(True)
        svn_layout.addWidget(self.svn_status)
        svn_row = QHBoxLayout()
        self.svn_input = QLineEdit()
        self.svn_input.setPlaceholderText("\u7559\u7a7a\u81ea\u52a8\u63a2\u6d4b\uff0c\u6216\u624b\u52a8\u6307\u5b9a svn.exe \u8def\u5f84")
        self.svn_browse_btn = QPushButton("\u6d4f\u89c8\u2026")
        self.svn_save_btn = QPushButton("\u4fdd\u5b58\u5e76\u6821\u9a8c")
        self.svn_install_btn = QPushButton("\u5b89\u88c5 / \u914d\u7f6e\u5411\u5bfc\u2026")
        for widget in (self.svn_input, self.svn_browse_btn, self.svn_save_btn, self.svn_install_btn):
            svn_row.addWidget(widget, 1 if widget is self.svn_input else 0)
        svn_layout.addLayout(svn_row)
        layout.addWidget(svn_group)

        git_group = QGroupBox("Git \u547d\u4ee4\u884c\u5ba2\u6237\u7aef\uff08git.exe\uff09")
        git_layout = QVBoxLayout(git_group)
        self.git_status = QLabel()
        self.git_status.setWordWrap(True)
        git_layout.addWidget(self.git_status)
        git_row = QHBoxLayout()
        self.git_input = QLineEdit()
        self.git_input.setPlaceholderText("\u7559\u7a7a\u81ea\u52a8\u63a2\u6d4b\uff0c\u6216\u624b\u52a8\u6307\u5b9a git.exe \u8def\u5f84")
        self.git_browse_btn = QPushButton("\u6d4f\u89c8\u2026")
        self.git_save_btn = QPushButton("\u4fdd\u5b58\u5e76\u6821\u9a8c")
        self.git_install_btn = QPushButton("\u5b89\u88c5 / \u914d\u7f6e\u5411\u5bfc\u2026")
        for widget in (self.git_input, self.git_browse_btn, self.git_save_btn, self.git_install_btn):
            git_row.addWidget(widget, 1 if widget is self.git_input else 0)
        git_layout.addLayout(git_row)
        layout.addWidget(git_group)

        bat_group = QGroupBox("UE \u8fc7\u6ee4\u89c4\u5219\u521d\u59cb\u5316\u811a\u672c")
        bat_layout = QVBoxLayout(bat_group)
        self.bat_status = QLabel()
        self.bat_status.setWordWrap(True)
        bat_layout.addWidget(self.bat_status)
        layout.addWidget(bat_group)

        bottom = QHBoxLayout()
        self.refresh_btn = QPushButton("\u91cd\u65b0\u68c0\u6d4b\u73af\u5883")
        bottom.addWidget(self.refresh_btn)
        bottom.addStretch()
        layout.addLayout(bottom)
        layout.addStretch()
        self.svn_browse_btn.clicked.connect(self._browse_svn)
        self.svn_save_btn.clicked.connect(self._save_svn_path)
        self.svn_install_btn.clicked.connect(self._open_install_wizard)
        self.git_browse_btn.clicked.connect(self._browse_git)
        self.git_save_btn.clicked.connect(self._save_git_path)
        self.git_install_btn.clicked.connect(self._open_git_install_wizard)
        self.refresh_btn.clicked.connect(self.refresh_status)
        self.refresh_status()

    def refresh_status(self) -> None:
        cfg = load_tool_config()
        self.svn_input.setText(cfg.get("svn_path", ""))
        svn_exe = find_svn_executable(cfg.get("svn_path", ""))
        if svn_exe:
            self.svn_status.setText(f"\u72b6\u6001\uff1a\u5df2\u5c31\u7eea\uff08{svn_exe}\uff09")
        elif has_tortoise_svn_gui():
            self.svn_status.setText("\u72b6\u6001\uff1a\u672a\u627e\u5230 svn.exe\uff08\u68c0\u6d4b\u5230 TortoiseSVN \u4f46\u7f3a\u5c11\u547d\u4ee4\u884c\u5de5\u5177\uff0c\u53ef\u70b9\u51fb\u5b89\u88c5 / \u914d\u7f6e\u5411\u5bfc\uff09\u3002")
        else:
            self.svn_status.setText("\u72b6\u6001\uff1a\u672a\u5b89\u88c5\uff08\u53ef\u70b9\u51fb\u5b89\u88c5 / \u914d\u7f6e\u5411\u5bfc\u6216\u6307\u5b9a\u8def\u5f84\uff09\u3002")
        self.git_input.setText(cfg.get("git_path", ""))
        git_exe = find_git_executable(cfg.get("git_path", ""))
        self.git_status.setText(f"\u72b6\u6001\uff1a\u5df2\u5c31\u7eea\uff08{git_exe}\uff09" if git_exe else "\u72b6\u6001\uff1a\u672a\u68c0\u6d4b\u5230 git.exe\uff08\u53ef\u70b9\u51fb\u5b89\u88c5 / \u914d\u7f6e\u5411\u5bfc\uff09")
        svn_bat = resolve_ignore_bat_path(self.context.project_root)
        git_bat = resolve_git_ignore_bat_path(self.context.project_root)
        self.bat_status.setText(f"SVN\uff1a{'\u5df2\u5c31\u7eea' if svn_bat else '\u7f3a\u5931'}\nGit\uff1a{'\u5df2\u5c31\u7eea' if git_bat else '\u7f3a\u5931'}")

    def _browse_svn(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(self, "\u9009\u62e9 svn.exe", self.svn_input.text().strip(), "svn.exe (svn.exe);;\u6240\u6709\u6587\u4ef6 (*.*)")
        if selected:
            self.svn_input.setText(selected)

    def _save_svn_path(self) -> None:
        raw = self.svn_input.text().strip().strip('"')
        cfg = load_tool_config()
        if raw:
            ok, detail = verify_executable(raw)
            if not ok:
                QMessageBox.warning(self, "\u6821\u9a8c\u5931\u8d25", f"\u6240\u9009 svn.exe \u65e0\u6cd5\u8fd0\u884c\uff1a\n{detail}")
                return
            cfg["svn_path"] = str(Path(raw))
        else:
            cfg["svn_path"] = ""
        save_tool_config(cfg)
        self.refresh_status()
        self.context.show_status("\u5df2\u4fdd\u5b58 SVN \u5de5\u5177\u8def\u5f84\u914d\u7f6e\u3002")

    def _open_install_wizard(self) -> None:
        dialog = ToolInstallDialog("svn", tortoise_without_cli=has_tortoise_svn_gui(), parent=self)
        dialog.exec()
        self.refresh_status()

    def _browse_git(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(self, "\u9009\u62e9 git.exe", self.git_input.text().strip(), "git.exe (git.exe);;\u6240\u6709\u6587\u4ef6 (*.*)")
        if selected:
            self.git_input.setText(selected)

    def _save_git_path(self) -> None:
        raw = self.git_input.text().strip().strip('"')
        cfg = load_tool_config()
        if raw:
            ok, detail = verify_executable(raw)
            if not ok:
                QMessageBox.warning(self, "\u6821\u9a8c\u5931\u8d25", f"\u6240\u9009 git.exe \u65e0\u6cd5\u8fd0\u884c\uff1a\n{detail}")
                return
            cfg["git_path"] = str(Path(raw))
        else:
            cfg["git_path"] = ""
        save_tool_config(cfg)
        self.refresh_status()
        self.context.show_status("\u5df2\u4fdd\u5b58 Git \u5de5\u5177\u8def\u5f84\u914d\u7f6e\u3002")

    def _open_git_install_wizard(self) -> None:
        dialog = ToolInstallDialog("git", parent=self)
        dialog.exec()
        self.refresh_status()


class VcsSettingsPage(QWidget):
    """版本控制主页面：包含「SVN 仓库管理」与「环境设置」两个选项卡。"""

    def __init__(
        self,
        context: PluginContext,
        service: VcsCheckerService,
        repo_store: SvnRepoStore | None = None,
    ) -> None:
        super().__init__()
        self.context = context
        self.service = service

        layout = QVBoxLayout(self)
        layout.setContentsMargins(36, 32, 36, 32)
        layout.setSpacing(14)

        title = QLabel("版本控制（SVN / Git）")
        title.setObjectName("title")
        layout.addWidget(title)

        self.tabs = QTabWidget(self)
        self.repo_manager_tab = SvnRepoManagerTab(context, service, store=repo_store, parent=self)
        self.env_tab = VcsEnvironmentTab(context, service)
        self.tabs.addTab(self.repo_manager_tab, "\u4ed3\u5e93\u7ba1\u7406")
        self.tabs.addTab(self.env_tab, "环境设置")
        layout.addWidget(self.tabs, 1)

        # 兼容外部访问原属性
        self.svn_status = self.env_tab.svn_status
        self.svn_input = self.env_tab.svn_input
        self.git_status = self.env_tab.git_status
        self.git_input = self.env_tab.git_input
        self.bat_status = self.env_tab.bat_status

    def refresh_status(self) -> None:
        self.env_tab.refresh_status()

    def shutdown(self) -> None:
        self.repo_manager_tab.shutdown()


class VcsProfileService:
    """暴露给 AutoPack 等外部插件的版本控制配置方案与批量同步服务。"""

    def __init__(self, checker: VcsCheckerService, storage: Path | None = None) -> None:
        self._checker = checker
        self._storage = storage

    def _store(self) -> SvnRepoStore:
        return SvnRepoStore(self._storage)

    def list_profiles(self) -> list[dict]:
        store = self._store()
        return [
            {
                "id": p["id"],
                "name": p["name"],
                "repos": [dict(r) for r in p.get("repos", [])],
            }
            for p in store.profiles
        ]

    def get_profile(self, profile_id: str) -> dict | None:
        target = (profile_id or "").strip()
        if not target:
            return None
        for profile in self.list_profiles():
            if profile["id"] == target:
                return profile
        return None

    def get_last_profile_id(self) -> str:
        return self._store().resolve_initial_profile_id()

    def sync_profile_repos(
        self,
        profile_id: str,
        *,
        exclude_paths: list[str] | None = None,
        allow_pull: bool = True,
        on_progress=None,
        cancel_event=None,
    ) -> dict:
        profile = self.get_profile(profile_id)
        if profile is None:
            return {
                "ok": False,
                "profile_name": "",
                "total": 0,
                "results": [],
                "blocked": [],
                "cancelled": False,
                "error": f"未找到版本控制配置：{profile_id}",
            }
        excludes = [p for p in (exclude_paths or []) if str(p or "").strip()]
        targets = [
            repo for repo in profile.get("repos", [])
            if repo.get("enabled", True)
            and not any(_is_same_or_nested(repo["path"], ex) for ex in excludes)
        ]
        results: list[dict] = []
        blocked: list[dict] = []
        cancelled = False
        total = len(targets)
        for idx, repo in enumerate(targets, start=1):
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            if callable(on_progress):
                on_progress(idx, total, repo["name"], repo["path"])
            res = self._checker.sync_single_repo(
                repo["path"],
                allow_pull=allow_pull,
                pull_only=bool(repo.get("pull_only", False)),
                cancel_event=cancel_event,
            )
            if res.get("status") == "cancelled":
                cancelled = True
                break
            row = {"name": repo["name"], **res}
            results.append(row)
            if row["status"] in {"dirty", "conflict", "error", "missing"}:
                blocked.append(row)
        error_text = ""
        if blocked:
            details: list[str] = []
            for item in blocked:
                repo_label = str(item.get("name") or item.get("path") or "未知仓库")
                raw_msg = str(item.get("message") or item.get("status") or "同步失败").strip()
                compact_msg = " / ".join(line.strip() for line in raw_msg.splitlines() if line.strip())
                details.append(f"{repo_label}: {compact_msg}")
            error_text = f"{len(blocked)} 个外部仓库需要处理或同步失败（{'；'.join(details)}）"
        return {
            "ok": (not cancelled) and len(blocked) == 0,
            "profile_name": profile["name"],
            "total": total,
            "results": results,
            "blocked": blocked,
            "cancelled": cancelled,
            "error": error_text,
        }


class VcsManagerPlugin(LauncherPlugin):
    info = PluginInfo(
        "vcs.manager",
        "版本控制",
        "SVN 仓库全局管理、冲突解决、过滤规则初始化与工具环境设置",
        version="1.5",
        order=8,
    )

    def create_widget(self, context: PluginContext) -> QWidget:
        self.context = context
        self.service = VcsCheckerService(context)
        self.profile_service = VcsProfileService(self.service)
        context.register_service("vcs.checker", self.service, owner_id=self.info.id)
        context.register_service("vcs.profiles", self.profile_service, owner_id=self.info.id)
        context.register_menu_contributor(
            "project_manager.project_context_menu",
            self._contribute_project_menu,
            owner_id=self.info.id,
        )
        self.page = VcsSettingsPage(context, self.service)
        return self.page

    def _contribute_project_menu(self, payload: dict) -> list[MenuActionSpec]:
        project_dir = str(payload.get("project_dir") or "").strip()
        project_path = str(payload.get("project_path") or "").strip()
        target = project_dir or (str(Path(project_path).parent) if project_path else "")
        project_name = str(payload.get("project_name") or "").strip()
        idle = bool(payload.get("idle", True))
        parent = payload.get("parent_widget")
        valid = bool(target and Path(target).is_dir())
        return [
            MenuActionSpec(
                label="检查项目…",
                callback=lambda t=target, n=project_name, p=parent: self.service.open_repo_checker(
                    t, n, allow_parent_search=True, parent=p
                ),
                enabled=idle and valid,
                tooltip="检查当前工程的 SVN / Git 仓库状态、清理、提交、拉取更新及过滤规则",
                order=60,
                separator_before=True,
            )
        ]

    def shutdown(self) -> None:
        if hasattr(self, "context"):
            self.context.unregister_owner(self.info.id)
        if hasattr(self, "page"):
            self.page.shutdown()
        if hasattr(self, "service"):
            self.service.shutdown()


def create_plugin() -> LauncherPlugin:
    return VcsManagerPlugin()
