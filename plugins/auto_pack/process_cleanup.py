"""AutoPack UE/SVN 残留进程安全匹配器与脱敏审计日志。"""

from __future__ import annotations

import os
from pathlib import Path
import re
import threading
from typing import Any, Iterable

from launcher.process_utils import (
    ProcessCleanupReport,
    ProcessSnapshot,
    collect_descendant_pids,
    get_ancestor_pids,
    list_processes,
    terminate_matching_processes,
)

from .diagnostics import redact

# 绝对保护的系统关键进程映像名（小写）
SYSTEM_PROTECTED_NAMES: frozenset[str] = frozenset(
    {
        "system",
        "system idle process",
        "registry",
        "smss.exe",
        "csrss.exe",
        "wininit.exe",
        "services.exe",
        "lsass.exe",
        "winlogon.exe",
        "fontdrvhost.exe",
        "dwm.exe",
        "explorer.exe",
        "svchost.exe",
        "conhost.exe",
    }
)

# 永不自动终止的 GUI 工具（仅记录警告）
WARN_ONLY_NAMES: frozenset[str] = frozenset({"tortoiseproc.exe"})

# UE 构建与命令行工具映像名（小写）
UE_BUILD_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "unrealbuildtool.exe",
        "automationtool.exe",
        "unrealpak.exe",
        "ubt.exe",
    }
)

# UE 5.7 .NET 承载的编译/自动化宿主 DLL
UE_DOTNET_HOST_DLLS: tuple[str, ...] = (
    "unrealbuildtool.dll",
    "automationtool.dll",
)

# 防止并发重复扫描清理的模块级重入锁
_CLEANUP_REENTRY_LOCK = threading.Lock()


def _norm_path(path: str | Path) -> str:
    text = str(path or "").strip().strip('"').strip("'")
    if not text:
        return ""
    norm = os.path.normpath(text).replace("/", "\\").rstrip("\\")
    return norm.lower()


def _norm_text_for_path_match(text: str) -> str:
    return str(text or "").replace("/", "\\").lower()


def _path_in_text(target_norm: str, text_norm: str) -> bool:
    """精确边界路径匹配：避免 E:\\Proj 误匹配 E:\\Proj2。"""
    if not target_norm or not text_norm:
        return False
    start = 0
    tlen = len(target_norm)
    nlen = len(text_norm)
    while True:
        idx = text_norm.find(target_norm, start)
        if idx == -1:
            return False
        before_ok = idx == 0 or text_norm[idx - 1] in {' ', '\t', '"', "'", "=", ",", ";", "(", "["}
        end_idx = idx + tlen
        after_ok = end_idx == nlen or text_norm[end_idx] in {'\\', ' ', '\t', '"', "'", ",", ";", ")", "]", "\r", "\n"}
        if before_ok and after_ok:
            return True
        start = idx + 1


def _matches_any_path(targets: tuple[str, ...], *texts: str) -> bool:
    if not targets:
        return False
    norm_texts = [_norm_text_for_path_match(t) for t in texts if t]
    if not norm_texts:
        return False
    for target in targets:
        for txt in norm_texts:
            if _path_in_text(target, txt):
                return True
    return False


def sanitize_cmdline(cmdline_text: str, *, max_len: int = 300) -> str:
    """对进程命令行执行敏感信息脱敏与长度截断。"""
    text = redact(str(cmdline_text or "")).strip()
    text = re.sub(r"\s+", " ", text)
    if len(text) > max_len:
        return text[: max_len - 3] + "..."
    return text


def evaluate_residual_processes(
    snapshots: list[ProcessSnapshot],
    *,
    project_root: str = "",
    uproject_path: str = "",
    wc_root: str = "",
    output_dirs: Iterable[str] = (),
    protected_pids: Iterable[int] = (),
    uul_descendant_pids: Iterable[int] | None = None,
    include_gui_editor: bool = True,
    current_pid: int | None = None,
) -> tuple[dict[int, str], list[str], list[int]]:
    """根据 UE/SVN 安全边界评估待清理进程。

    返回 `(matched_reasons, warnings, skipped_protected_pids)`：
    - `matched_reasons`: `{pid: reason}` 允许终止的目标进程及原因
    - `warnings`: 需记入审计日志的警告（如 TortoiseProc.exe、未知归属 svn.exe、暂停态保留的 UnrealEditor.exe）
    - `skipped_protected_pids`: 命中保护边界而被跳过的 PID
    """
    self_pid = int(current_pid) if current_pid and int(current_pid) > 0 else os.getpid()
    protected: set[int] = {self_pid}
    protected.update(int(p) for p in protected_pids if int(p) > 0)
    protected.update(get_ancestor_pids(self_pid, snapshots))

    if uul_descendant_pids is None:
        descendants = collect_descendant_pids([self_pid], snapshots)
    else:
        descendants = {int(p) for p in uul_descendant_pids if int(p) > 0}

    project_targets_raw = [project_root, uproject_path, wc_root, *list(output_dirs or ())]
    project_targets = tuple(dict.fromkeys(_norm_path(p) for p in project_targets_raw if _norm_path(p)))
    editor_targets = tuple(dict.fromkeys(_norm_path(p) for p in (project_root, uproject_path, wc_root) if _norm_path(p)))
    svn_targets = tuple(dict.fromkeys(_norm_path(p) for p in (wc_root, project_root) if _norm_path(p)))

    matched: dict[int, str] = {}
    warnings: list[str] = []
    skipped_protected: list[int] = []
    ue_core_pids: set[int] = set()

    # 第一遍：识别核心进程（svn.exe / UE 编辑器与命令行 / UE 构建工具 / UE 5.7 dotnet.exe）
    for snap in snapshots:
        pid = int(snap.pid)
        if pid <= 0:
            continue
        name = (snap.name or "").strip().lower()
        cmd = snap.cmdline_text or (" ".join(snap.cmdline) if snap.cmdline else "")
        cmd_lower = cmd.lower()
        cwd = snap.cwd or ""

        if pid in protected or name in SYSTEM_PROTECTED_NAMES:
            if name in {"svn.exe", "unrealeditor.exe", "unrealeditor-cmd.exe", "dotnet.exe", *UE_BUILD_TOOL_NAMES}:
                skipped_protected.append(pid)
            continue

        if name in WARN_ONLY_NAMES:
            warnings.append(f"检测到 TortoiseSVN 界面进程 {snap.name} (pid={pid})，按安全策略不自动终止")
            skipped_protected.append(pid)
            continue

        is_uul_descendant = pid in descendants

        # 1. SVN 命令行
        if name == "svn.exe":
            if is_uul_descendant:
                matched[pid] = "uul_descendant_svn"
            elif _matches_any_path(svn_targets, cmd, cwd):
                matched[pid] = "wc_matched_svn"
            else:
                if not cmd.strip() and not cwd.strip():
                    warnings.append(f"跳过无命令行/工作目录信息的 svn.exe (pid={pid})，避免误杀其他仓库操作")
                elif svn_targets:
                    warnings.append(f"跳过非当前工作副本归属的 svn.exe (pid={pid})")
            continue

        # 2. UE 编辑器与命令行
        if name == "unrealeditor.exe":
            if is_uul_descendant or _matches_any_path(editor_targets, cmd, cwd):
                if include_gui_editor:
                    matched[pid] = "uul_descendant_ue_editor" if is_uul_descendant else "project_matched_ue_editor"
                    ue_core_pids.add(pid)
                else:
                    warnings.append(f"暂停态保留当前工程 GUI 编辑器 {snap.name} (pid={pid})")
            continue

        if name == "unrealeditor-cmd.exe":
            if is_uul_descendant or _matches_any_path(editor_targets, cmd, cwd):
                matched[pid] = "uul_descendant_ue_cmd" if is_uul_descendant else "project_matched_ue_cmd"
                ue_core_pids.add(pid)
            continue

        # 3. UE 构建工具与 RunUAT.bat (cmd.exe)
        if name in UE_BUILD_TOOL_NAMES:
            if is_uul_descendant or _matches_any_path(project_targets, cmd, cwd):
                matched[pid] = "uul_descendant_ue_tool" if is_uul_descendant else "project_matched_ue_tool"
                ue_core_pids.add(pid)
            continue

        if name == "cmd.exe":
            if "runuat.bat" in cmd_lower and (is_uul_descendant or _matches_any_path(project_targets, cmd, cwd)):
                matched[pid] = "uul_descendant_runuat" if is_uul_descendant else "project_matched_runuat"
                ue_core_pids.add(pid)
            continue

        # 4. UE 5.7 .NET 宿主（必须同时包含 UBT/UAT DLL 且归属当前工程或 UUL 后代）
        if name == "dotnet.exe":
            has_ue_dll = any(dll in cmd_lower for dll in UE_DOTNET_HOST_DLLS)
            if has_ue_dll and (is_uul_descendant or _matches_any_path(project_targets, cmd, cwd)):
                matched[pid] = "uul_descendant_ue_dotnet" if is_uul_descendant else "project_matched_ue_dotnet"
                ue_core_pids.add(pid)
            continue

    # 第二遍：ShaderCompileWorker / CrashReportClient* 后代级联与工程匹配
    ue_descendants = collect_descendant_pids(ue_core_pids, snapshots) if ue_core_pids else set()
    for snap in snapshots:
        pid = int(snap.pid)
        if pid <= 0 or pid in matched or pid in protected:
            continue
        name = (snap.name or "").strip().lower()
        if name in SYSTEM_PROTECTED_NAMES or name in WARN_ONLY_NAMES:
            continue
        if name == "shadercompileworker.exe" or name.startswith("crashreportclient"):
            cmd = snap.cmdline_text or (" ".join(snap.cmdline) if snap.cmdline else "")
            cwd = snap.cwd or ""
            if pid in ue_descendants or int(snap.ppid) in ue_core_pids:
                matched[pid] = "ue_descendant_worker"
            elif pid in descendants:
                matched[pid] = "uul_descendant_worker"
            elif _matches_any_path(editor_targets, cmd, cwd):
                matched[pid] = "project_matched_worker"

    return matched, warnings, skipped_protected


def cleanup_residual_processes(
    *,
    trigger: str,
    project_root: str = "",
    uproject_path: str = "",
    wc_root: str = "",
    output_dirs: Iterable[str] = (),
    protected_pids: Iterable[int] = (),
    include_gui_editor: bool = True,
    budget_sec: float = 8.0,
    grace_sec: float = 1.5,
    wait_handle_release_sec: float = 0.0,
    journal: Any = None,
    snapshots: list[ProcessSnapshot] | None = None,
    dry_run: bool = False,
    terminator: Any = None,
) -> dict[str, Any]:
    """执行第二层 UE/SVN 定向残留进程清理，并写入脱敏审计日志。"""
    if not _CLEANUP_REENTRY_LOCK.acquire(blocking=False):
        payload = {
            "trigger": trigger,
            "skipped": True,
            "reason": "reentrant_locked",
            "include_gui_editor": bool(include_gui_editor),
            "scanned_count": 0,
            "matched_pids": [],
            "terminated_pids": [],
            "already_exited_pids": [],
            "failed_pids": {},
            "warnings": [],
            "elapsed_sec": 0.0,
            "timed_out": False,
        }
        if journal is not None:
            try:
                journal.write("process_cleanup.jsonl", **payload)
            except Exception:
                pass
        return payload

    try:
        proc_list = snapshots if snapshots is not None else list_processes(include_cwd=True, timeout_sec=min(10.0, max(3.0, budget_sec)))
        matched_reasons, eval_warnings, eval_skipped = evaluate_residual_processes(
            proc_list,
            project_root=project_root,
            uproject_path=uproject_path,
            wc_root=wc_root,
            output_dirs=output_dirs,
            protected_pids=protected_pids,
            include_gui_editor=include_gui_editor,
        )

        def _matcher(snap: ProcessSnapshot) -> tuple[bool, str]:
            reason = matched_reasons.get(int(snap.pid), "")
            return (bool(reason), reason)

        report: ProcessCleanupReport = terminate_matching_processes(
            _matcher,
            snapshots=proc_list,
            protected_pids=protected_pids,
            include_ancestors=True,
            grace_sec=grace_sec,
            budget_sec=budget_sec,
            wait_handle_release_sec=wait_handle_release_sec,
            dry_run=dry_run,
            terminator=terminator,
        )
        all_warnings = list(dict.fromkeys([*eval_warnings, *report.warnings]))
        all_skipped = sorted(set(eval_skipped) | set(report.skipped_protected_pids))

        sanitized_details: list[dict[str, Any]] = []
        for item in report.details:
            sanitized_details.append(
                {
                    "pid": item.get("pid"),
                    "ppid": item.get("ppid"),
                    "name": item.get("name", ""),
                    "reason": item.get("reason", ""),
                    "status": item.get("status", ""),
                    "cmdline": sanitize_cmdline(str(item.get("cmdline_text") or "")),
                }
            )

        summary: dict[str, Any] = {
            "trigger": trigger,
            "skipped": False,
            "include_gui_editor": bool(include_gui_editor),
            "scanned_count": report.scanned_count,
            "matched_pids": list(report.matched_pids),
            "terminated_pids": list(report.terminated_pids),
            "already_exited_pids": list(report.already_exited_pids),
            "failed_pids": {str(k): str(v) for k, v in report.failed_pids.items()},
            "skipped_protected_pids": all_skipped,
            "warnings": all_warnings,
            "elapsed_sec": report.elapsed_sec,
            "timed_out": report.timed_out,
            "details": sanitized_details,
        }
        if journal is not None:
            try:
                journal.write("process_cleanup.jsonl", **summary)
            except Exception:
                pass
        return summary
    finally:
        _CLEANUP_REENTRY_LOCK.release()


__all__ = [
    "SYSTEM_PROTECTED_NAMES",
    "UE_BUILD_TOOL_NAMES",
    "UE_DOTNET_HOST_DLLS",
    "WARN_ONLY_NAMES",
    "cleanup_residual_processes",
    "evaluate_residual_processes",
    "sanitize_cmdline",
]
