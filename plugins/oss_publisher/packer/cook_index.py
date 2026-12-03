"""Cook 元数据指纹索引。"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

COOK_INDEX_VERSION = 2
COOK_INDEX_FILENAME = "cook_index.json"


@dataclass(frozen=True)
class CookFingerprint:
    digest: str
    file_count: int
    total_size: int


def default_cook_index_path(project_root: str | Path, filename: str = COOK_INDEX_FILENAME) -> Path:
    return Path(project_root) / "Saved" / "HotPack" / filename


def _feed(digest, label: str, size: int, mtime_ns: int) -> None:
    digest.update(str(label).replace("\\", "/").encode("utf-8", "surrogateescape"))
    digest.update(b"\0")
    digest.update(str(int(size)).encode("ascii"))
    digest.update(b"\0")
    digest.update(str(int(mtime_ns)).encode("ascii"))
    digest.update(b"\n")


def compute_fingerprint(sources: Iterable, extras: Iterable[tuple[str, int, int]] = ()) -> CookFingerprint:
    digest = hashlib.sha1()
    count = total = 0
    for source in sorted(sources, key=lambda item: str(getattr(item, "rel", "")).lower()):
        size = int(getattr(source, "size", 0))
        _feed(digest, str(getattr(source, "rel", "")), size, int(getattr(source, "mtime_ns", 0)))
        count += 1
        total += size
    for label, size, mtime_ns in sorted(extras, key=lambda item: item[0].lower()):
        _feed(digest, label, size, mtime_ns)
    return CookFingerprint(digest.hexdigest(), count, total)


def stat_extras(paths: Iterable[str | Path]) -> list[tuple[str, int, int]]:
    extras = []
    for raw in paths:
        if raw is None:
            continue
        path = Path(raw)
        try:
            info = path.stat()
        except OSError:
            continue
        if path.is_file():
            extras.append((str(path), info.st_size, info.st_mtime_ns))
    return extras


def cook_metadata_paths(project_root: str | Path, manifest_path: str | Path | None = None) -> list[Path]:
    root = Path(project_root)
    paths = [Path(manifest_path)] if manifest_path else list(root.rglob("Manifest_UFSFiles_Win64.txt"))
    paths.extend(root.glob("*/Metadata/packagestore.manifest"))
    return paths


def _normal_rel(value: object) -> str:
    return str(value).replace("\\", "/").strip().lstrip("./")


def _cache_tuple(value: object) -> tuple[int, int, str] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    try:
        size = int(value[0])
        mtime_ns = int(value[1])
        sha1 = str(value[2]).strip().lower()
    except (TypeError, ValueError):
        return None
    if size < 0 or mtime_ns < 0 or not re.fullmatch(r"[0-9a-f]{40}", sha1):
        return None
    return size, mtime_ns, sha1


def build_file_cache(sources: Iterable) -> dict[str, list]:
    """从 SourceFile 或兼容对象提取 v2 文件缓存。"""
    result: dict[str, list] = {}
    if sources is None:
        return result
    if isinstance(sources, dict):
        sources = sources.items()
    for item in sources:
        if isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], (list, tuple)):
            rel, value = item
            parsed = _cache_tuple(value)
        else:
            rel = getattr(item, "rel", "")
            parsed = _cache_tuple((
                getattr(item, "size", None),
                getattr(item, "mtime_ns", None),
                getattr(item, "sha1", ""),
            ))
        rel = _normal_rel(rel)
        if rel and parsed is not None:
            result[rel] = list(parsed)
    return dict(sorted(result.items(), key=lambda pair: pair[0].lower()))


def extract_file_cache(index: dict | None) -> dict[str, tuple[int, int, str]]:
    """提取并校验 v2 文件缓存，忽略非法条目与空 SHA1。"""
    if not isinstance(index, dict) or not isinstance(index.get("files"), dict):
        return {}
    result: dict[str, tuple[int, int, str]] = {}
    for raw_rel, raw_value in index["files"].items():
        rel = _normal_rel(raw_rel)
        parsed = _cache_tuple(raw_value)
        if rel and parsed is not None:
            result[rel] = parsed
    return result


def load_index(path: str | Path | None) -> dict | None:
    if path is None:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("version") not in (1, COOK_INDEX_VERSION):
        return None
    return data


def matches(index: dict | None, fingerprint: CookFingerprint, manifest_sha1: str | None) -> bool:
    return bool(index and manifest_sha1 and index.get("fingerprint") == fingerprint.digest and index.get("manifest_sha1") == manifest_sha1)


def save_index(
    path: str | Path | None,
    *,
    fingerprint: CookFingerprint,
    project_name: str,
    mode: str,
    split_size_mb: int,
    manifest_sha1: str,
    published_at: str,
    files: dict[str, list] | Iterable | None = None,
) -> None:
    if path is None:
        return
    target = Path(path)
    payload = {
        "version": COOK_INDEX_VERSION,
        "project_name": project_name,
        "mode": mode,
        "split_size_mb": int(split_size_mb),
        "fingerprint": fingerprint.digest,
        "file_count": fingerprint.file_count,
        "total_size": fingerprint.total_size,
        "manifest_sha1": manifest_sha1,
        "published_at": published_at,
    }
    if files is not None:
        payload["files"] = build_file_cache(files)
    temporary = target.with_suffix(target.suffix + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
        os.replace(temporary, target)
    except OSError:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


__all__ = [
    "COOK_INDEX_VERSION",
    "CookFingerprint",
    "build_file_cache",
    "compute_fingerprint",
    "cook_metadata_paths",
    "default_cook_index_path",
    "extract_file_cache",
    "load_index",
    "matches",
    "save_index",
    "stat_extras",
]
