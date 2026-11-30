"""UFS 清单解析、Cooked 优先的 Stage 兜底同步和源文件收集。"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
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


def _sha1(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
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
    result: list[SourceFile] = []
    missing: list[str] = []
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
        try:
            digest = "" if wanted_hashes is not None and rel.lower() not in wanted_hashes else _sha1(source)
        except OSError:
            missing.append(rel)
            continue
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
