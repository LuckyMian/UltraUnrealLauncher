"""仓库类型探测（SVN / Git / None）与命令行工具定位。"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess

from PySide6.QtCore import QStandardPaths


COMMON_SVN_PATHS = (
    r"C:\Program Files\SlikSvn\bin\svn.exe",
    r"C:\Program Files\TortoiseSVN\bin\svn.exe",
    r"C:\Program Files (x86)\SlikSvn\bin\svn.exe",
    r"C:\Program Files (x86)\TortoiseSVN\bin\svn.exe",
    r"C:\Program Files\Subversion\bin\svn.exe",
    r"C:\Program Files (x86)\Subversion\bin\svn.exe",
)

COMMON_TORTOISE_PROC_PATHS = (
    r"C:\Program Files\TortoiseSVN\bin\TortoiseProc.exe",
    r"C:\Program Files (x86)\TortoiseSVN\bin\TortoiseProc.exe",
)

COMMON_GIT_PATHS = (
    r"C:\Program Files\Git\cmd\git.exe",
    r"C:\Program Files\Git\bin\git.exe",
    r"C:\Program Files (x86)\Git\cmd\git.exe",
)


@dataclass(frozen=True)
class RepoDetectionResult:
    vcs_type: str  # "svn" | "git" | "none"
    target_path: str
    root_path: str = ""
    has_cli: bool = False
    cli_path: str = ""
    tortoise_without_cli: bool = False
    detail: str = ""


def default_tool_config_path() -> Path:
    base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
    return Path(base) / "UltraUnrealLauncher" / "vcs_tools.json"


def load_tool_config(config_path: Path | None = None) -> dict[str, str]:
    path = config_path or default_tool_config_path()
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {
                    "svn_path": str(data.get("svn_path", "") or "").strip(),
                    "git_path": str(data.get("git_path", "") or "").strip(),
                }
    except (OSError, ValueError, TypeError):
        pass
    return {"svn_path": "", "git_path": ""}


def save_tool_config(config: dict[str, str], config_path: Path | None = None) -> bool:
    path = config_path or default_tool_config_path()
    payload = {
        "svn_path": str(config.get("svn_path", "") or "").strip(),
        "git_path": str(config.get("git_path", "") or "").strip(),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        return True
    except OSError:
        return False


def has_tortoise_svn_gui() -> bool:
    if shutil.which("TortoiseProc.exe"):
        return True
    return any(Path(p).is_file() for p in COMMON_TORTOISE_PROC_PATHS)


def find_svn_executable(custom_path: str = "") -> str:
    candidates: list[str] = []
    if custom_path:
        candidates.append(custom_path)
    which = shutil.which("svn")
    if which:
        candidates.append(which)
    candidates.extend(COMMON_SVN_PATHS)
    for item in candidates:
        if item and Path(item).is_file():
            return str(Path(item))
    return ""


def find_git_executable(custom_path: str = "") -> str:
    candidates: list[str] = []
    if custom_path:
        candidates.append(custom_path)
    which = shutil.which("git")
    if which:
        candidates.append(which)
    candidates.extend(COMMON_GIT_PATHS)
    for item in candidates:
        if item and Path(item).is_file():
            return str(Path(item))
    return ""


def verify_executable(exe_path: str, version_arg: str = "--version") -> tuple[bool, str]:
    if not exe_path or not Path(exe_path).is_file():
        return False, "指定的可执行文件不存在。"
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [exe_path, version_arg],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=flags,
        )
        out = (proc.stdout or proc.stderr or "").strip().splitlines()
        first_line = out[0] if out else ""
        if proc.returncode == 0:
            return True, first_line or "校验通过"
        return False, first_line or f"退出码 {proc.returncode}"
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


def _normalize_target_dir(target_path: str | Path) -> Path | None:
    if not target_path:
        return None
    p = Path(target_path)
    if p.is_file():
        p = p.parent
    if not p.is_dir():
        return None
    try:
        return p.resolve()
    except OSError:
        return p


def _find_marker_dir(start: Path, marker_name: str, allow_parent_search: bool) -> Path | None:
    if not allow_parent_search:
        marker = start / marker_name
        return start if marker.exists() else None
    current = start
    while True:
        marker = current / marker_name
        if marker.exists():
            return current
        parent = current.parent
        if parent == current:
            return None
        current = parent


def detect_repo(
    target_path: str | Path,
    *,
    allow_parent_search: bool = True,
    custom_svn_path: str = "",
    custom_git_path: str = "",
    config_path: Path | None = None,
) -> RepoDetectionResult:
    """探测目录的版本控制类型。即使缺少 CLI 也能通过 .svn / .git 识别。"""
    target_dir = _normalize_target_dir(target_path)
    if target_dir is None:
        return RepoDetectionResult(
            vcs_type="none",
            target_path=str(target_path),
            detail="目标目录不存在。",
        )

    cfg = load_tool_config(config_path) if (not custom_svn_path or not custom_git_path) else {}
    svn_exe = find_svn_executable(custom_svn_path or cfg.get("svn_path", ""))
    git_exe = find_git_executable(custom_git_path or cfg.get("git_path", ""))

    svn_root = _find_marker_dir(target_dir, ".svn", allow_parent_search)
    git_root = _find_marker_dir(target_dir, ".git", allow_parent_search)

    if svn_root is not None:
        detail = "检测到 SVN 工作副本"
        if git_root is not None:
            detail += "（同时检测到 .git，默认优先按 SVN 处理）"
        return RepoDetectionResult(
            vcs_type="svn",
            target_path=str(target_dir),
            root_path=str(svn_root),
            has_cli=bool(svn_exe),
            cli_path=svn_exe,
            tortoise_without_cli=(not svn_exe) and has_tortoise_svn_gui(),
            detail=detail,
        )

    if git_root is not None:
        return RepoDetectionResult(
            vcs_type="git",
            target_path=str(target_dir),
            root_path=str(git_root),
            has_cli=bool(git_exe),
            cli_path=git_exe,
            detail="检测到 Git 仓库（Git 检查功能正在开发中）",
        )

    return RepoDetectionResult(
        vcs_type="none",
        target_path=str(target_dir),
        root_path="",
        has_cli=bool(svn_exe or git_exe),
        cli_path=svn_exe or git_exe,
        detail="未检测到版本控制（无 .svn / .git 目录）",
    )
