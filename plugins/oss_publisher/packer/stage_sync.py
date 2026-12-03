"""UFS 清单解析、Cooked 优先的 Stage 兜底同步和源文件收集。"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from .config import PackError

LogCallback = Callable[[str], None]
_TIMESTAMP_RE = re.compile(r"^(.+?)\s+\d{4}-\d{2}-\d{2}T")
_EXCLUDED = {".git", "saved", "metadata"}


@dataclass(frozen=True)
class SourceFile:
    rel: str
    src: Path
    size: int
    sha1: str
    mtime_ns: int = 0


@dataclass(frozen=True)
class StageSyncResult:
    manifest_count: int
    need_stage_count: int
    copied: int
    missing: int
    removed_files: int
    removed_dirs: int


def _normal_rel(raw: str) -> str:
    value = raw.strip().replace("\\", "/")
    if value.startswith("./"):
        value = value[2:]
    parts = [p for p in value.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts) or value.startswith("/") or (len(value) > 1 and value[1] == ":"):
        raise PackError(f"UFS 清单包含路径穿越: {raw}", "ERR_UNSAFE_PATH", [raw])
    return "/".join(parts)


def _excluded(rel: str) -> bool:
    return any(part.lower() in _EXCLUDED for part in rel.split("/"))


def parse_manifest(manifest_path: str | Path) -> list[str]:
    """解析 Manifest_UFSFiles_Win64.txt，兼容带时间戳和反斜杠的行。"""
    paths: list[str] = []
    try:
        lines = Path(manifest_path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise PackError(f"无法读取 UFS 清单: {manifest_path}: {exc}", "ERR_UFS_MANIFEST") from exc
    for raw in lines:
        value = raw.strip()
        if not value:
            continue
        match = _TIMESTAMP_RE.match(value)
        if match:
            value = match.group(1).strip()
        rel = _normal_rel(value)
        if not rel or _excluded(rel) or "content/paks/" in rel.lower():
            continue
        paths.append(rel)
    return list(dict.fromkeys(paths))


def _check_cancel(cancel_event) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise PackError("操作已取消", "ERR_CANCELLED")


def _safe_under(root: Path, rel: str) -> Path:
    rel = _normal_rel(rel)
    candidate = (root / Path(*rel.split("/"))).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise PackError(f"路径越出根目录: {rel}", "ERR_UNSAFE_PATH", [rel]) from exc
    return candidate


def _source_for(rel: str, cooked: Path, stage: Path, engine: Path, project: Path, project_name: str, *, include_stage: bool = True) -> Path | None:
    cooked_path = _safe_under(cooked, rel)
    if cooked_path.is_file():
        return cooked_path
    if include_stage:
        stage_path = _safe_under(stage, rel)
        if stage_path.is_file():
            return stage_path
    lower = rel.lower()
    if lower.startswith("engine/"):
        candidate = _safe_under(engine, rel)
    elif lower == f"{project_name.lower()}/plugins/{project_name.lower()}.upluginmanifest":
        candidate = project / "Intermediate" / "Staging" / "Win64" / f"{project_name}.upluginmanifest"
    elif project_name and lower.startswith(project_name.lower() + "/"):
        candidate = _safe_under(project, rel[len(project_name) + 1 :])
    else:
        return None
    return candidate if candidate.is_file() else None


def sync_stage(
    manifest_path: str | Path,
    cooked_root: str | Path,
    stage_root: str | Path,
    engine_root: str | Path | None = None,
    project_root: str | Path | None = None,
    project_name: str | None = None,
    log: LogCallback | None = None,
    cancel_event=None,
    strict_missing: bool = True,
) -> StageSyncResult:
    emit = log or (lambda _message: None)
    cooked = Path(cooked_root).resolve()
    stage = Path(stage_root).resolve()
    engine = Path(engine_root or cooked_root).resolve()
    project = Path(project_root or cooked_root).resolve()
    stage.mkdir(parents=True, exist_ok=True)
    paths = parse_manifest(manifest_path)
    if not project_name:
        project_name = next((p.split("/", 1)[0] for p in paths if p.split("/", 1)[0].lower() != "engine"), "")
    need = [rel for rel in paths if not _safe_under(cooked, rel).is_file()]
    missing_rels: list[str] = []
    to_copy: list[tuple[str, Path]] = []
    for rel in need:
        _check_cancel(cancel_event)
        source = _source_for(rel, cooked, stage, engine, project, project_name or "", include_stage=False)
        if source is None:
            missing_rels.append(rel)
            emit(f"[Stage] 缺少源文件: {rel}")
            continue
        try:
            if not source.is_file():
                missing_rels.append(rel)
                emit(f"[Stage] 缺少源文件: {rel}")
                continue
            source.stat()
        except OSError:
            missing_rels.append(rel)
            emit(f"[Stage] 缺少源文件: {rel}")
            continue
        to_copy.append((rel, source))
    missing_rels = sorted(set(missing_rels), key=str.lower)
    if strict_missing and missing_rels:
        raise PackError(
            f"UFS 清单中有 {len(missing_rels)} 个源文件缺失，已中止打包以防生成残缺包体",
            "ERR_MISSING_SOURCE_FILES",
            missing_rels,
        )
    expected: set[str] = set()
    copied = 0
    for rel, source in to_copy:
        _check_cancel(cancel_event)
        destination = _safe_under(stage, rel)
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            if source.resolve() != destination.resolve():
                shutil.copy2(source, destination)
        except OSError as exc:
            raise PackError(f"Stage 复制失败: {rel}: {exc}", "ERR_STAGE_COPY", [rel]) from exc
        expected.add(rel.lower())
        copied += 1
    missing = len(missing_rels)
    removed_files = 0
    for path in stage.rglob("*"):
        _check_cancel(cancel_event)
        if path.is_file() and path.relative_to(stage).as_posix().lower() not in expected:
            path.unlink()
            removed_files += 1
    removed_dirs = 0
    for directory in sorted((p for p in stage.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        try:
            directory.rmdir()
            removed_dirs += 1
        except OSError:
            pass
    return StageSyncResult(len(paths), len(need), copied, missing, removed_files, removed_dirs)


def _sha1(path: Path, on_chunk=None, cancel_event=None) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as stream:
        while True:
            _check_cancel(cancel_event)
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            if on_chunk is not None:
                on_chunk(len(chunk))
            _check_cancel(cancel_event)
    return digest.hexdigest()


def collect_source_files(
    manifest_path: str | Path | None = None,
    cooked_root: str | Path | None = None,
    stage_root: str | Path | None = None,
    engine_root: str | Path | None = None,
    project_root: str | Path | None = None,
    project_name: str | None = None,
    hash_rels: Iterable[str] | None = None,
    cancel_event=None,
    strict_missing: bool = True,
    cached_hashes: dict[str, tuple[int, int, str]] | None = None,
    on_progress: Callable[[int, int, int, int, str], None] | None = None,
    stats: dict | None = None,
) -> list[SourceFile]:
    """按清单收集文件，Cooked 优先，Stage/工程/引擎作为兜底。"""
    if manifest_path is None or cooked_root is None:
        raise ValueError("manifest_path 和 cooked_root 必须提供")
    cooked = Path(cooked_root).resolve()
    stage = Path(stage_root or cooked_root).resolve()
    engine = Path(engine_root or cooked_root).resolve()
    project = Path(project_root or cooked_root).resolve()
    paths = parse_manifest(manifest_path)
    if not project_name:
        project_name = next((p.split("/", 1)[0] for p in paths if p.split("/", 1)[0].lower() != "engine"), "")
    wanted_hashes = None if hash_rels is None else {str(p).replace("\\", "/").lower() for p in hash_rels}
    normalized_cache = {
        str(rel).replace("\\", "/").lower(): value
        for rel, value in (cached_hashes or {}).items()
    }
    result: list[SourceFile] = []
    missing: list[str] = []
    candidates: list[tuple[str, Path, os.stat_result]] = []
    for rel in paths:
        _check_cancel(cancel_event)
        source = _source_for(rel, cooked, stage, engine, project, project_name or "")
        if source is None:
            missing.append(rel)
            continue
        try:
            info = source.stat()
        except OSError:
            missing.append(rel)
            continue
        if not source.is_file():
            missing.append(rel)
            continue
        candidates.append((rel, source, info))

    reusable: dict[str, str] = {}
    to_hash: list[tuple[str, Path, os.stat_result]] = []
    for rel, source, info in candidates:
        if wanted_hashes is not None and rel.lower() not in wanted_hashes:
            continue
        cached = normalized_cache.get(rel.replace("\\", "/").lower())
        try:
            cached_size, cached_mtime, cached_sha1 = cached if cached is not None else (None, None, "")
            cache_valid = int(cached_size) == info.st_size and int(cached_mtime) == info.st_mtime_ns and bool(str(cached_sha1).strip())
        except (TypeError, ValueError):
            cache_valid = False
        if cache_valid:
            reusable[rel.lower()] = str(cached_sha1).strip().lower()
        else:
            to_hash.append((rel, source, info))

    total_files = len(to_hash)
    bytes_total = sum(int(info.st_size) for _, _, info in to_hash)
    completed_files = 0
    bytes_done = 0
    last_report = 0.0
    if stats is not None:
        stats.clear()
        stats.update({
            "reused_count": len(reusable),
            "recomputed_count": total_files,
            "recomputed_bytes": bytes_total,
            "total_files": total_files,
            "bytes_total": bytes_total,
            "recomputed_rels": [rel for rel, _, _ in to_hash],
        })

    def report(current_rel: str, *, force: bool = False) -> None:
        nonlocal last_report
        if on_progress is None or total_files <= 0:
            return
        now = time.monotonic()
        if force or now - last_report >= 0.05:
            on_progress(completed_files, total_files, bytes_done, bytes_total, current_rel)
            last_report = now

    if total_files > 0:
        report(to_hash[0][0], force=True)
    hashed: dict[str, str] = {}
    for rel, source, info in to_hash:
        _check_cancel(cancel_event)
        file_bytes = 0

        def on_chunk(size: int) -> None:
            nonlocal bytes_done, file_bytes
            file_bytes += size
            bytes_done += size
            report(rel)

        try:
            hashed[rel.lower()] = _sha1(source, on_chunk=on_chunk, cancel_event=cancel_event)
        except OSError:
            missing.append(rel)
            continue
        completed_files += 1
        bytes_done += max(0, int(info.st_size) - file_bytes)
        report(rel, force=completed_files == total_files)

    if total_files > 0:
        completed_files = total_files
        bytes_done = bytes_total
        report(to_hash[-1][0], force=True)

    for rel, source, info in candidates:
        _check_cancel(cancel_event)
        if wanted_hashes is not None and rel.lower() not in wanted_hashes:
            digest = ""
        else:
            digest = reusable.get(rel.lower()) or hashed.get(rel.lower(), "")
        result.append(SourceFile(rel, source, info.st_size, digest, info.st_mtime_ns))
    missing = sorted(set(missing), key=str.lower)
    if strict_missing and missing:
        raise PackError(
            f"UFS 清单中有 {len(missing)} 个源文件缺失，已中止打包以防生成残缺包体",
            "ERR_MISSING_SOURCE_FILES",
            missing,
        )
    return result

__all__ = ["SourceFile", "StageSyncResult", "parse_manifest", "sync_stage", "collect_source_files"]
