"""Cook 元数据指纹索引。"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

COOK_INDEX_VERSION = 1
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


def load_index(path: str | Path | None) -> dict | None:
    if path is None:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("version") != COOK_INDEX_VERSION:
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
    temporary = target.with_suffix(target.suffix + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, target)
    except OSError:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


__all__ = [
    "COOK_INDEX_VERSION",
    "CookFingerprint",
    "compute_fingerprint",
    "cook_metadata_paths",
    "default_cook_index_path",
    "load_index",
    "matches",
    "save_index",
    "stat_extras",
]
