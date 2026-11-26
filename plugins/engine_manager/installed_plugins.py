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
else:
    from binary_status import binary_status, editor_manifest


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
