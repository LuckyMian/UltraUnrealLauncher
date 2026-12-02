"""缺失 SVN / Git 命令行客户端时的自动安装与环境变量刷新。"""

from __future__ import annotations

import os
import shutil
import sys


WINGET_PACKAGE_IDS = {
    "svn": ("SlikSVN.SlikSVN", "SlikSVN（轻量纯命令行 SVN 客户端，不冲突）"),
    "tortoisesvn": ("TortoiseSVN.TortoiseSVN", "TortoiseSVN（图形化 + 命令行）"),
    "git": ("Git.Git", "Git for Windows"),
}


def find_winget_executable() -> str:
    return shutil.which("winget") or ""


def build_winget_install_command(tool: str = "svn") -> tuple[str, list[str]]:
    winget = find_winget_executable()
    if not winget:
        raise FileNotFoundError("未在本机找到 winget，无法自动安装。")
    key = tool.strip().lower()
    if key not in WINGET_PACKAGE_IDS:
        raise ValueError(f"不支持自动安装的工具类型：{tool}")
    pkg_id, _ = WINGET_PACKAGE_IDS[key]
    args = [
        "install",
        "--id",
        pkg_id,
        "--exact",
        "--silent",
        "--accept-package-agreements",
        "--accept-source-agreements",
    ]
    if key == "tortoisesvn":
        args.extend(["--override", "/qn ADDLOCAL=ALL"])
    return winget, args


def refresh_process_path_from_registry() -> str:
    """从 Windows 注册表重新合并 Machine + User PATH 到当前进程环境。"""
    if sys.platform != "win32":
        return os.environ.get("PATH", "")
    try:
        import winreg
    except ImportError:
        return os.environ.get("PATH", "")

    parts: list[str] = []
    locations = (
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        (winreg.HKEY_CURRENT_USER, r"Environment"),
    )
    for root, subkey in locations:
        try:
            with winreg.OpenKey(root, subkey) as key:
                value, _ = winreg.QueryValueEx(key, "Path")
                if isinstance(value, str) and value.strip():
                    expanded = os.path.expandvars(value)
                    parts.extend(p.strip() for p in expanded.split(";") if p.strip())
        except OSError:
            continue

    current = os.environ.get("PATH", "")
    for item in current.split(";"):
        item = item.strip()
        if item:
            parts.append(item)

    seen: set[str] = set()
    merged: list[str] = []
    for item in parts:
        key = os.path.normcase(item)
        if key not in seen:
            seen.add(key)
            merged.append(item)
    new_path = ";".join(merged)
    os.environ["PATH"] = new_path
    return new_path
