"""Read-only integration with the UUL engine registry and discovery plugin."""

from __future__ import annotations

from dataclasses import dataclass, asdict
import json
import os
from pathlib import Path
import re
import sys

if __package__ in (None, ""):
    _project_root = str(Path(__file__).resolve().parents[2])
    if _project_root not in sys.path:
        sys.path.insert(0, _project_root)

MAX_STORAGE_BYTES = 1 << 20


@dataclass
class EngineDiscoveryResult:
    engines: list[dict]
    errors: list[str]

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class EngineMatchResult:
    engine: dict | None
    message: str
    association: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _key(path: str | Path) -> str:
    try:
        return os.path.normcase(str(Path(path).expanduser().resolve()))
    except OSError:
        return os.path.normcase(str(path))


def _storage(storage=None) -> Path:
    if storage:
        return Path(storage)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData/Local")
    return Path(base) / "UltraUnrealLauncher" / "engines.json"


def _inspect(path: str | Path) -> dict:
    root = Path(path).expanduser().resolve()
    if root.name.casefold() == "engine":
        root = root.parent
    if not (root / "Engine").is_dir():
        raise ValueError("不是有效的 UE 引擎目录")
    version = ""
    version_path = root / "Engine/Build/Build.version"
    try:
        raw = json.loads(version_path.read_text(encoding="utf-8-sig"))
        version = ".".join(str(int(raw[key])) for key in ("MajorVersion", "MinorVersion", "PatchVersion"))
    except (OSError, ValueError, KeyError, TypeError):
        match = re.search(r"UE[_-](\d+(?:\.\d+)+)", root.name, re.IGNORECASE)
        version = match.group(1) if match else ""
    if not version:
        raise ValueError("引擎缺少 Build.version")
    return {"path": str(root), "version": version, "warning": ""}


def load_uul_manual_engines(storage=None) -> list[dict]:
    path = _storage(storage)
    try:
        if not path.is_file() or path.stat().st_size > MAX_STORAGE_BYTES:
            return []
        if not path.is_file():
            return []
        raw = path.read_bytes()
        if len(raw) > MAX_STORAGE_BYTES:
            return []
        data = json.loads(raw.decode("utf-8-sig"))
    except (OSError, UnicodeError, ValueError, TypeError):
        return []
    rows = data.get("manual_engines", []) if isinstance(data, dict) else []
    result = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("path"), str):
            continue
        try:
            result.append(_inspect(row["path"]))
        except (OSError, ValueError):
            if row.get("version"):
                result.append({"path": row["path"], "version": str(row["version"]), "warning": row.get("warning", "")})
    return result


def discover_engines(storage=None) -> EngineDiscoveryResult:
    found = {}
    errors = []
    for row in load_uul_manual_engines(storage):
        found[_key(row["path"])] = row
    try:
        from plugins.engine_manager.discovery import scan_engines
        result = scan_engines()
        for row in result.get("engines", []):
            if isinstance(row, dict) and row.get("path"):
                found[_key(row["path"])] = row
        errors.extend(result.get("errors", []))
    except (ImportError, ModuleNotFoundError, AttributeError, OSError, ValueError) as exc:
        if str(exc):
            errors.append(str(exc))
    return EngineDiscoveryResult(sorted(found.values(), key=lambda row: row.get("path", "").casefold()), errors)


def _association(project_root: Path) -> tuple[str, Path | None]:
    files = sorted(project_root.glob("*.uproject"), key=lambda p: p.name.casefold())
    if len(files) != 1:
        return "", None
    try:
        data = json.loads(files[0].read_text(encoding="utf-8-sig"))
        return str(data.get("EngineAssociation", "") or ""), files[0]
    except (OSError, UnicodeError, ValueError, TypeError):
        return "", files[0]


def _registered_engine(association: str) -> dict | None:
    if os.name != "nt" or not association:
        return None
    try:
        import winreg
    except ImportError:
        return None
    probes = (
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Epic Games\Unreal Engine\Builds", association),
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\EpicGames\Unreal Engine\{association}", "InstalledDirectory"),
        (winreg.HKEY_CURRENT_USER, rf"SOFTWARE\EpicGames\Unreal Engine\{association}", "InstalledDirectory"),
    )
    views = (getattr(winreg, "KEY_WOW64_64KEY", 0), getattr(winreg, "KEY_WOW64_32KEY", 0))
    for hive, key, value_name in probes:
        for view in views:
            try:
                with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as handle:
                    path, _ = winreg.QueryValueEx(handle, value_name)
                return _inspect(path)
            except (OSError, ValueError, TypeError):
                continue
    return None


def match_engine_for_project(project_root, engines) -> EngineMatchResult:
    root = Path(project_root).expanduser().resolve()
    association, project = _association(root)
    if project is None:
        return EngineMatchResult(None, "未找到唯一 .uproject")
    if association:
        registered = _registered_engine(association)
        if registered:
            return EngineMatchResult(registered, f"已从注册表匹配 UE {registered.get('version', association)}", association)
    if not association:
        for parent in (root, *root.parents):
            if (parent / "Engine/Build/Build.version").is_file():
                try:
                    return EngineMatchResult(_inspect(parent), "已匹配源码父目录引擎", association)
                except ValueError:
                    pass
        return EngineMatchResult(None, "工程未指定 EngineAssociation")
    candidates = [row for row in (engines or []) if isinstance(row, dict) and
                  (str(row.get("version", "")) == association or
                   str(row.get("version", "")).startswith(association + "."))]
    if len(candidates) == 1:
        return EngineMatchResult(candidates[0], f"已匹配 UE {candidates[0].get('version', association)}", association)
    if not candidates:
        for parent in (root, *root.parents):
            if (parent / "Engine/Build/Build.version").is_file():
                try:
                    source = _inspect(parent)
                    return EngineMatchResult(source, "已匹配源码父目录引擎", association)
                except ValueError:
                    continue
        return EngineMatchResult(None, f"未匹配到 UE {association} 引擎", association)
    return EngineMatchResult(None, f"UE {association} 匹配到多个引擎，请手动选择", association)


def discover_toolchains_safe() -> tuple[list[dict], list[str]]:
    errors = []
    try:
        from plugins.engine_manager.toolchains import discover_toolchains, version_tuple
        items = discover_toolchains()
        ordered = sorted(
            (item for item in items if isinstance(item, dict) and item.get("version")),
            key=lambda item: (version_tuple(item["version"]), str(item.get("compiler", ""))),
            reverse=True,
        )
        return ordered, errors
    except (ImportError, ModuleNotFoundError, AttributeError, OSError, ValueError) as exc:
        if str(exc):
            errors.append(f"MSVC 探测失败：{exc}")
        return [], errors


def main(argv=None):
    args = list(argv or sys.argv[1:])
    if args and args[0] == "discover":
        payload = discover_engines(args[1] if len(args) > 1 else None).to_dict()
        toolchains, tc_errors = discover_toolchains_safe()
        payload["toolchains"] = toolchains
        if tc_errors:
            payload["toolchain_errors"] = tc_errors
        print(json.dumps(payload, ensure_ascii=True))
        return 0
    print(json.dumps({"error": "usage: discover [storage]"}, ensure_ascii=True))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
