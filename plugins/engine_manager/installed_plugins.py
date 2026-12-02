"""识别引擎额外安装的插件，优先使用 Epic 文件清单排除自带项。"""

import hashlib
import json
import os
from pathlib import Path
import re
import struct
import zlib

if __package__:
    from .binary_status import binary_status, editor_manifest
    from .discovery import inspect_engine, path_key, scan_engines
else:
    from binary_status import binary_status, editor_manifest
    from discovery import inspect_engine, path_key, scan_engines


def read_descriptor(path: Path) -> dict:
    text = path.read_text(encoding="utf-8-sig")
    # UE 描述文件允许注释与尾逗号；保留字符串中的 URL 等内容。
    text = re.sub(r'"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*[\s\S]*?\*/',
                  lambda match: match[0] if match[0].startswith('"') else " ", text)
    text = re.sub(r'"(?:\\.|[^"\\])*"|,\s*(?=[}\]])',
                  lambda match: match[0] if match[0].startswith('"') else "", text)
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("插件描述必须是 JSON 对象")
    return data


def manifest_plugin_files(path: Path) -> set[str]:
    """读取 BuildPatch 二进制清单中的文件名列表（不处理后续文件数据）。"""
    raw = path.read_bytes()
    if len(raw) < 41:
        raise ValueError("安装清单头不完整")
    magic, header_size, unpacked_size, packed_size = struct.unpack_from("<4I", raw)
    flags = raw[36]
    if magic != 0x44BEC00C or header_size < 41 or flags not in (0, 1):
        raise ValueError("不支持的安装清单格式")
    if header_size + packed_size != len(raw) or unpacked_size > 512 * 1024 * 1024:
        raise ValueError("安装清单长度无效")
    payload = raw[header_size:]
    data = zlib.decompress(payload) if flags else payload
    if len(data) != unpacked_size or hashlib.sha1(data).digest() != raw[16:36]:
        raise ValueError("安装清单校验失败")
    cursor = 0
    # ManifestMeta、ChunkDataList 在 FileManifestList 之前，各自以长度开头。
    for _ in range(2):
        size = struct.unpack_from("<I", data, cursor)[0]
        if size < 5 or cursor + size > len(data):
            raise ValueError("安装清单分段无效")
        cursor += size
    section_size, version, count = struct.unpack_from("<IBI", data, cursor)
    end = cursor + section_size
    cursor += 9
    if version > 2 or end > len(data) or section_size < 9 or count > (end - cursor) // 4:
        raise ValueError("不支持的文件列表格式")
    names = set()
    for _ in range(count):
        if cursor + 4 > end:
            raise ValueError("文件列表不完整")
        length = struct.unpack_from("<i", data, cursor)[0]
        cursor += 4
        size = abs(length) * (2 if length < 0 else 1)
        if cursor + size > end:
            raise ValueError("文件名长度无效")
        name = data[cursor:cursor + size].decode("utf-16-le" if length < 0 else "utf-8").rstrip("\0")
        cursor += size
        if name.casefold().endswith(".uplugin"):
            names.add(name.replace("\\", "/").casefold())
    return names


def default_plugins(root: Path) -> tuple[set[str] | None, list[str]]:
    files = set()
    found_engine = False
    errors = []
    store = root / ".egstore"
    if not store.is_dir():
        return None, []
    try:
        records = list(store.glob("*.mancpn"))
    except OSError as exc:
        return None, [f"安装清单读取失败：{exc}"]
    for record in records:
        try:
            info = json.loads(record.read_text(encoding="utf-8-sig"))
            app_name = str(info.get("AppName", ""))
            if not app_name.startswith(("UE_", "QuixelBridge_", "FabPlugin_")):
                continue
            names = manifest_plugin_files(record.with_suffix(".manifest"))
            files.update(names)
            if app_name.startswith("UE_") and names:
                found_engine = True
        except (OSError, ValueError, TypeError, AttributeError, struct.error, zlib.error) as exc:
            errors.append(f"{record.name}：{exc}")
    return (files if found_engine else None), errors


def scan_installed_plugins(engine_path: str | Path) -> dict:
    root = Path(engine_path).resolve()
    directory = root / "Engine/Plugins"
    if not directory.is_dir():
        raise ValueError("引擎插件目录不存在：" + str(directory))
    defaults, errors = default_plugins(root)
    engine_info = editor_manifest(root)
    mode = "安装清单" if defaults is not None else "目录及描述信息推断"
    plugins = []
    seen = set()
    skipped = {"binaries", "intermediate", "content", "source", "resources", "saved", ".git"}
    standard_groups = {"2d", "ai", "animation", "cameras", "compositing", "compression", "developer",
                       "editor", "enterprise", "experimental", "fx", "importers", "interchange", "media",
                       "messaging", "metahuman", "moviescene", "nne", "online", "pcginterops", "performance",
                       "portal", "protocols", "runtime", "slate", "tests", "virtualproduction", "web"}
    pending = [directory]
    while pending:
        folder = pending.pop()
        try:
            key = os.path.normcase(str(folder.resolve()))
            if key in seen:
                continue
            seen.add(key)
            entries = list(folder.iterdir())
            descriptors = [p for p in entries if p.suffix.casefold() == ".uplugin" and p.is_file()]
            if not descriptors:
                pending.extend(p for p in entries if p.name.casefold() not in skipped and
                               not p.name.startswith(".uul-install-") and p.is_dir())
                continue
            # 与 UE 发现逻辑一致，遇到插件描述后不进入该插件的内部目录。
            for descriptor in descriptors:
                relative = descriptor.relative_to(root).as_posix().casefold()
                if defaults is not None and relative in defaults:
                    continue
                try:
                    data = read_descriptor(descriptor)
                    parts = descriptor.relative_to(directory).parts
                    author = str(data.get("CreatedBy") or "")
                    if defaults is None:
                        marketplace = parts[0].casefold() == "marketplace"
                        official = "epic games" in author.casefold() or author.casefold() == "quixel"
                        marked = data.get("Installed") is True or bool(data.get("MarketplaceURL"))
                        custom = parts[0].casefold() not in standard_groups and not official
                        if not (marketplace or (marked and not official) or custom):
                            continue
                    plugins.append({"name": str(data.get("FriendlyName") or descriptor.stem),
                                    "id": descriptor.stem,
                                    "version": str(data.get("VersionName") or data.get("Version") or "未提供"),
                                    "author": author or "未提供", "category": str(data.get("Category") or "未分类"),
                                    "description": str(data.get("Description") or ""),
                                    "path": str(descriptor.parent), "warning": "",
                                    **binary_status(descriptor.parent, data, engine_info)})
                except (OSError, ValueError) as exc:
                    errors.append(f"{descriptor}：{exc}")
                    plugins.append({"name": descriptor.stem, "id": descriptor.stem, "version": "未知",
                                    "author": "未知", "category": "未知", "description": "",
                                    "path": str(descriptor.parent), "warning": "描述文件读取失败",
                                    "status": "没有编译", "status_detail": f"描述文件读取失败：{exc}"})
        except OSError as exc:
            errors.append(f"{folder}：{exc}")
    return {"plugins": sorted(plugins, key=lambda row: (row["name"].casefold(), row["path"])),
            "mode": mode, "errors": errors}


def _is_link(path: Path) -> bool:
    try:
        return path.is_symlink() or path.is_junction() or bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)
    except FileNotFoundError:
        return False


def _resolve_uproject(project_path: str | Path) -> Path:
    target = Path(project_path).expanduser().resolve()
    if target.is_dir():
        matches = sorted(target.glob("*.uproject"), key=lambda p: p.name.casefold())
        if len(matches) != 1:
            raise ValueError(f"目录内未找到唯一的 .uproject 文件：{target}")
        target = matches[0]
    if not target.is_file() or target.suffix.casefold() != ".uproject":
        raise ValueError(f"不是有效的 UE 工程文件：{project_path}")
    return target


def _registered_engine(association: str) -> dict | None:
    if os.name != "nt" or not association:
        return None
    import winreg
    for hive, key, value in (
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Epic Games\Unreal Engine\Builds", association),
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\EpicGames\Unreal Engine\{association}", "InstalledDirectory"),
    ):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as handle:
                    path, _ = winreg.QueryValueEx(handle, value)
                    return inspect_engine(path)
            except (OSError, ValueError):
                continue
    return None


def resolve_project_engine(project_path: str | Path, engine_path: str | Path = "", storage=None) -> tuple[dict | None, str, str]:
    uproject = _resolve_uproject(project_path)
    try:
        project_data = read_descriptor(uproject)
    except (OSError, ValueError):
        project_data = {}
    association = str(project_data.get("EngineAssociation") or "").strip()
    if engine_path:
        return inspect_engine(engine_path), association, ""
    if association:
        registered = _registered_engine(association)
        if registered:
            return registered, association, ""
    else:
        for parent in uproject.parents:
            if (parent / "Engine/Build/Build.version").is_file():
                try:
                    return inspect_engine(parent), association, ""
                except (OSError, ValueError):
                    break
    if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", association):
        return None, association, "工程未匹配到本机已注册引擎（编译时可手动选择引擎）。"
    candidates = {path_key(row["path"]): row for row in scan_engines()["engines"]}
    storage_path = Path(storage) if storage else Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData/Local")) / "UltraUnrealLauncher/engines.json"
    if storage_path.is_file():
        try:
            saved = json.loads(storage_path.read_text(encoding="utf-8-sig"))
            for row in saved.get("manual_engines", []):
                if isinstance(row, dict) and isinstance(row.get("path"), str):
                    try:
                        engine = inspect_engine(row["path"])
                        candidates[path_key(engine["path"])] = engine
                    except (OSError, ValueError):
                        continue
        except (OSError, ValueError, TypeError):
            pass
    matches = [row for row in candidates.values()
               if row["version"] == association or row["version"].startswith(association + ".")]
    if len(matches) == 1:
        return matches[0], association, ""
    return None, association, f"UE {association} 匹配到 {len(matches)} 个本机引擎（编译时可手动选择引擎）。"


def _fallback_project_plugin_status(plugin_dir: Path, descriptor: dict, note: str) -> dict:
    modules = descriptor.get("Modules", [])
    if not isinstance(modules, list) or not modules:
        if descriptor.get("CanContainContent"):
            return {"status": "纯Content", "status_detail": "纯内容插件，无 C++ 模块，无需编译。"}
        return {"status": "正常", "status_detail": "无 C++ 模块插件，无需编译。"}
    binaries = plugin_dir / "Binaries/Win64"
    missing = []
    for module in modules:
        if not isinstance(module, dict) or not isinstance(module.get("Name"), str):
            continue
        name = module["Name"]
        found = binaries.is_dir() and any(
            p.is_file() and p.suffix.casefold() == ".dll" and p.stem.casefold().endswith("-" + name.casefold())
            for p in binaries.iterdir()
        )
        if not found:
            missing.append(name)
    if missing:
        return {"status": "没有编译", "status_detail": f"缺少 Win64 模块二进制：{', '.join(missing)}。{note}"}
    return {"status": "版本待核实", "status_detail": f"已检测到 Win64 二进制，但{note}"}


def scan_project_plugins(project_path: str | Path, engine_path: str | Path = "", storage=None) -> dict:
    uproject = _resolve_uproject(project_path)
    project_root = uproject.parent.resolve()
    directory = project_root / "Plugins"
    errors = []
    engine, association, engine_note = resolve_project_engine(uproject, engine_path, storage=storage)
    engine_info = None
    if engine is not None:
        engine_info = editor_manifest(Path(engine["path"]))
        if engine_info[2]:
            errors.append(engine_info[2])
    plugins = []
    if directory.exists():
        if _is_link(directory):
            raise ValueError(f"工程插件目录是链接，无法安全扫描：{directory}")
        if not directory.is_dir():
            raise ValueError(f"工程 Plugins 路径不是目录：{directory}")
        seen = set()
        skipped = {"binaries", "intermediate", "content", "source", "resources", "saved", ".git", ".svn"}
        pending = [directory]
        while pending:
            folder = pending.pop()
            try:
                if _is_link(folder):
                    errors.append(f"{folder}：包含链接目录，已跳过")
                    continue
                key = os.path.normcase(str(folder.resolve()))
                if key in seen:
                    continue
                seen.add(key)
                entries = list(folder.iterdir())
                descriptors = [p for p in entries if p.suffix.casefold() == ".uplugin" and p.is_file() and not _is_link(p)]
                if not descriptors:
                    pending.extend(
                        p for p in entries
                        if p.name.casefold() not in skipped
                        and not p.name.startswith(".uul-install-")
                        and p.is_dir()
                    )
                    continue
                for descriptor in descriptors:
                    try:
                        data = read_descriptor(descriptor)
                        author = str(data.get("CreatedBy") or "")
                        if engine_info is not None:
                            status_info = binary_status(descriptor.parent, data, engine_info)
                        else:
                            status_info = _fallback_project_plugin_status(descriptor.parent, data, engine_note)
                        plugins.append({
                            "name": str(data.get("FriendlyName") or descriptor.stem),
                            "id": descriptor.stem,
                            "version": str(data.get("VersionName") or data.get("Version") or "未提供"),
                            "author": author or "未提供",
                            "category": str(data.get("Category") or "未分类"),
                            "description": str(data.get("Description") or ""),
                            "path": str(descriptor.parent),
                            "warning": "",
                            **status_info,
                        })
                    except (OSError, ValueError) as exc:
                        errors.append(f"{descriptor}：{exc}")
                        plugins.append({
                            "name": descriptor.stem,
                            "id": descriptor.stem,
                            "version": "未知",
                            "author": "未知",
                            "category": "未知",
                            "description": "",
                            "path": str(descriptor.parent),
                            "warning": "描述文件读取失败",
                            "status": "没有编译",
                            "status_detail": f"描述文件读取失败：{exc}",
                        })
            except OSError as exc:
                errors.append(f"{folder}：{exc}")
    return {
        "plugins": sorted(plugins, key=lambda row: (row["name"].casefold(), row["path"])),
        "mode": "工程 Plugins 目录",
        "errors": errors,
        "project_path": str(uproject),
        "project_name": uproject.stem,
        "engine": engine,
        "engine_association": association,
        "engine_note": engine_note,
    }
