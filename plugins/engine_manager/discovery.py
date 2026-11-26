"""有界目录扫描与引擎校验；也作为后台子进程入口。"""

import ctypes
import json
import os
from pathlib import Path
import re
import sys


def path_key(path: str | Path) -> str:
    return os.path.normcase(str(Path(path).expanduser().resolve()))


def inspect_engine(path: str | Path) -> dict:
    root = Path(path).expanduser().resolve()
    if root.name.casefold() == "engine":
        root = root.parent
    binaries = root / "Engine/Binaries/Win64"
    if not any((binaries / name).is_file() for name in ("UnrealEditor.exe", "UE4Editor.exe")):
        raise ValueError("请选择引擎根目录（需包含 Engine/Binaries/Win64 下的编辑器程序）")
    version = "未知版本"
    warning = ""
    try:
        data = json.loads((root / "Engine/Build/Build.version").read_text(encoding="utf-8-sig"))
        version = ".".join(str(int(data[key])) for key in ("MajorVersion", "MinorVersion", "PatchVersion"))
    except (OSError, ValueError, KeyError, TypeError):
        match = re.fullmatch(r"UE_(\d+(?:\.\d+)+)", root.name, re.IGNORECASE)
        if match:
            version = match[1] + "（目录名）"
        warning = "版本文件缺失或无效"
    return {"path": str(root), "version": version, "warning": warning}


def fixed_drives() -> list[Path]:
    if os.name != "nt":
        return []
    kernel = ctypes.windll.kernel32
    mask = kernel.GetLogicalDrives()
    return [Path(f"{chr(65 + i)}:/") for i in range(26)
            if mask & (1 << i) and kernel.GetDriveTypeW(f"{chr(65 + i)}:\\") == 3]


def installation_sources() -> tuple[list[Path], list[tuple[Path, str]], list[str]]:
    containers = []
    candidates = []
    errors = []
    for drive in fixed_drives():
        containers.extend(drive / suffix for suffix in (
            "Program Files/Epic Games", "Program Files (x86)/Epic Games", "Epic Games"))
    for key in ("ProgramFiles", "ProgramFiles(x86)"):
        if os.environ.get(key):
            containers.append(Path(os.environ[key]) / "Epic Games")
    if os.environ.get("ProgramData"):
        record = Path(os.environ["ProgramData"]) / "Epic/UnrealEngineLauncher/LauncherInstalled.dat"
        try:
            if record.is_file():
                data = json.loads(record.read_text(encoding="utf-8-sig"))
                for item in data["InstallationList"]:
                    if str(item.get("AppName", "")).startswith("UE_") and item.get("InstallLocation"):
                        candidates.append((Path(item["InstallLocation"]), "Epic 安装记录"))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            errors.append(f"Epic 安装记录读取失败：{exc}")
    if os.name == "nt":
        import winreg
        locations = [(winreg.HKEY_CURRENT_USER, r"SOFTWARE\Epic Games\Unreal Engine\Builds", True)]
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            locations.append((hive, r"SOFTWARE\EpicGames\Unreal Engine", False))
        for hive, key_name, builds in locations:
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(hive, key_name, 0, winreg.KEY_READ | view) as key:
                        if builds:
                            for i in range(winreg.QueryInfoKey(key)[1]):
                                _, value, _ = winreg.EnumValue(key, i)
                                if isinstance(value, str) and value:
                                    candidates.append((Path(value), "UE 注册路径"))
                        else:
                            for i in range(winreg.QueryInfoKey(key)[0]):
                                with winreg.OpenKey(key, winreg.EnumKey(key, i)) as child:
                                    try:
                                        value, _ = winreg.QueryValueEx(child, "InstalledDirectory")
                                        if isinstance(value, str) and value:
                                            candidates.append((Path(value), "UE 注册路径"))
                                    except FileNotFoundError:
                                        pass
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    errors.append(f"UE 注册路径读取失败：{exc}")
    return containers, candidates, errors


def scan_engines(containers=None, candidates=None, cancelled=lambda: False) -> dict:
    errors = []
    if containers is None:
        containers, candidates, errors = installation_sources()
    candidates = list(candidates or [])
    for container in dict.fromkeys(containers):
        if cancelled():
            break
        try:
            if container.is_dir():
                candidates.extend((child, "安装目录扫描") for child in container.iterdir()
                                  if child.name.upper().startswith("UE_"))
        except OSError as exc:
            errors.append(f"无法扫描 {container}：{exc}")
    found = {}
    for path, source in candidates:
        if cancelled():
            break
        try:
            engine = inspect_engine(path)
            key = path_key(engine["path"])
            if key in found:
                if source not in found[key]["source"]:
                    found[key]["source"] += "、" + source
            else:
                found[key] = {**engine, "source": source}
        except ValueError:
            pass  # 安装记录可能已过期，不能把普通目录当作引擎。
        except OSError as exc:
            errors.append(f"无法检查 {path}：{exc}")
    return {"engines": sorted(found.values(), key=lambda row: row["path"].casefold()), "errors": errors}


if __name__ == "__main__":
    try:
        result = inspect_engine(sys.argv[2]) if sys.argv[1] == "inspect" else scan_engines()
        print(json.dumps(result, ensure_ascii=True))
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=True))
        sys.exit(1)
