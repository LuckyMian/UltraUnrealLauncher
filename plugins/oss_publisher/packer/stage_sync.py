"""UFS 清单解析、Cooked 优先的 Stage 兜底同步和源文件收集。"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
import threading
from typing import Callable, Iterable

from .config import PackError

LogCallback = Callable[[str], None]
_TIMESTAMP_RE = re.compile(r"^(.+?)\s+\d{4}-\d{2}-\d{2}T")
_EXCLUDED = {".git", ".svn", "saved", "metadata"}
_COOKED_NON_UFS_SUFFIXES = (".tmp",)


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


@dataclass(frozen=True)
class UfsManifestRefreshResult:
    manifest_paths: list[str]
    added: int
    removed: int
    total: int
    updated: bool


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


def _default_hash_workers(total_files: int) -> int:
    if total_files <= 1:
        return 1
    cpu = os.cpu_count() or 4
    return max(1, min(8, cpu, total_files))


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
    hash_workers: int | None = None,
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

    progress_lock = threading.Lock()

    def report_locked(current_rel: str, *, force: bool = False) -> None:
        nonlocal last_report
        if on_progress is None or total_files <= 0:
            return
        now = time.monotonic()
        if force or now - last_report >= 0.05:
            on_progress(completed_files, total_files, bytes_done, bytes_total, current_rel)
            last_report = now

    if total_files > 0:
        with progress_lock:
            report_locked(to_hash[0][0], force=True)
    hashed: dict[str, str] = {}

    def hash_item(rel: str, source: Path, info: os.stat_result) -> None:
        nonlocal bytes_done, completed_files
        _check_cancel(cancel_event)
        file_bytes = 0

        def on_chunk(size: int) -> None:
            nonlocal bytes_done, file_bytes
            file_bytes += size
            with progress_lock:
                bytes_done += size
                report_locked(rel)

        try:
            digest = _sha1(source, on_chunk=on_chunk, cancel_event=cancel_event)
        except OSError:
            with progress_lock:
                missing.append(rel)
            return
        with progress_lock:
            hashed[rel.lower()] = digest
            completed_files += 1
            bytes_done += max(0, int(info.st_size) - file_bytes)
            report_locked(rel, force=completed_files == total_files)

    worker_count = _default_hash_workers(total_files) if hash_workers is None else max(1, min(int(hash_workers), max(1, total_files)))
    if worker_count <= 1 or total_files <= 1:
        for rel, source, info in to_hash:
            hash_item(rel, source, info)
    else:
        item_iter = iter(to_hash)
        iter_lock = threading.Lock()
        first_error: list[BaseException] = []

        def worker_loop() -> None:
            while True:
                if first_error:
                    return
                try:
                    _check_cancel(cancel_event)
                except BaseException as exc:
                    with progress_lock:
                        if not first_error:
                            first_error.append(exc)
                    return
                with iter_lock:
                    try:
                        rel, source, info = next(item_iter)
                    except StopIteration:
                        return
                try:
                    hash_item(rel, source, info)
                except BaseException as exc:
                    with progress_lock:
                        if not first_error:
                            first_error.append(exc)
                    return

        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            futures = [pool.submit(worker_loop) for _ in range(worker_count)]
            for future in futures:
                future.result()
        if first_error:
            raise first_error[0]

    if total_files > 0:
        with progress_lock:
            completed_files = total_files
            bytes_done = bytes_total
            report_locked(to_hash[-1][0], force=True)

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


def _is_reparse_or_link(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _is_unselected_shader_rel(rel: str, shader_formats: tuple[str, ...] | None) -> bool:
    if not shader_formats or shader_formats == ("PROJECT",):
        return False
    selected = {str(item).strip().upper() for item in shader_formats if str(item).strip()}
    if not selected or "PROJECT" in selected:
        return False
    filename = rel.replace("\\", "/").rsplit("/", 1)[-1].lower()
    is_shader_artifact = (
        filename.startswith("globalshadercache-")
        or filename.startswith("shaderarchive-")
        or filename.startswith("shadertypeinfo-")
        or filename.startswith("shaderassetinfo-")
    )
    if not is_shader_artifact:
        return False
    if "pcd3d_sm5" in filename and "SM5" not in selected:
        return True
    if "pcd3d_sm6" in filename and "SM6" not in selected:
        return True
    return False


def _is_excluded_cooked_ufs_rel(rel: str, shader_formats: tuple[str, ...] | None = None) -> bool:
    lower = rel.replace("\\", "/").lower()
    if not lower or _excluded(lower) or "content/paks/" in lower:
        return True
    filename = lower.rsplit("/", 1)[-1]
    if filename.endswith(_COOKED_NON_UFS_SUFFIXES):
        return True
    if filename.startswith("shaderassetinfo-") and filename.endswith(".assetinfo.json"):
        return True
    if _is_unselected_shader_rel(lower, shader_formats):
        return True
    return False


def collect_cooked_ufs_rels(
    cooked_root: str | Path,
    *,
    shader_formats: tuple[str, ...] | None = None,
    cancel_event=None,
) -> list[str]:
    """扫描 Saved/Cooked/<Platform> 中的有效 UFS 文件相对路径，排除 Metadata 与未选着色器。"""
    cooked = Path(cooked_root).resolve()
    if not cooked.is_dir() or _is_reparse_or_link(cooked):
        return []
    rels: list[str] = []
    seen: set[str] = set()
    for current_root, directories, filenames in os.walk(cooked):
        _check_cancel(cancel_event)
        current_path = Path(current_root)
        directories[:] = sorted(
            (
                name for name in directories
                if name.lower() not in _EXCLUDED and not _is_reparse_or_link(current_path / name)
            ),
            key=str.lower,
        )
        for filename in sorted(filenames, key=str.lower):
            _check_cancel(cancel_event)
            file_path = current_path / filename
            if _is_reparse_or_link(file_path):
                continue
            rel = _normal_rel(file_path.relative_to(cooked).as_posix())
            if _is_excluded_cooked_ufs_rel(rel, shader_formats):
                continue
            key = rel.lower()
            if key not in seen:
                seen.add(key)
                rels.append(rel)
    return rels


def _infer_shader_formats_from_rels(rels: Iterable[str]) -> tuple[str, ...] | None:
    found: set[str] = set()
    for rel in rels:
        filename = rel.replace("\\", "/").rsplit("/", 1)[-1].lower()
        is_shader_artifact = (
            filename.startswith("globalshadercache-")
            or filename.startswith("shaderarchive-")
        )
        if not is_shader_artifact:
            continue
        if "pcd3d_sm6" in filename:
            found.add("SM6")
        if "pcd3d_sm5" in filename:
            found.add("SM5")
    if not found:
        return None
    return tuple(fmt for fmt in ("SM6", "SM5") if fmt in found)


def merge_ufs_manifest_entries(
    existing_rels: Iterable[str],
    cooked_root: str | Path,
    *,
    engine_root: str | Path | None = None,
    project_root: str | Path | None = None,
    project_name: str | None = None,
    shader_formats: tuple[str, ...] | None = None,
    prune_missing: bool = True,
    cancel_event=None,
) -> tuple[list[str], list[str], list[str]]:
    """将 Saved/Cooked 中新增的有效资产合并进 UFS 清单，可选移除已失效的旧条目。"""
    cooked = Path(cooked_root).resolve()
    engine = Path(engine_root or cooked_root).resolve()
    project = Path(project_root or cooked_root).resolve()
    normalized_existing: list[str] = []
    existing_seen: set[str] = set()
    for raw in existing_rels:
        rel = _normal_rel(raw)
        if not rel or _excluded(rel) or "content/paks/" in rel.lower():
            continue
        key = rel.lower()
        if key not in existing_seen:
            existing_seen.add(key)
            normalized_existing.append(rel)
    effective_shader_formats = shader_formats
    cooked_rels = collect_cooked_ufs_rels(cooked, shader_formats=None, cancel_event=cancel_event)
    cooked_by_lower = {rel.lower(): rel for rel in cooked_rels}
    resolved_project = project_name or next(
        (p.split("/", 1)[0] for p in normalized_existing + cooked_rels if p.split("/", 1)[0].lower() != "engine"),
        "",
    )
    kept: list[str] = []
    kept_keys: set[str] = set()
    removed: list[str] = []
    added: list[str] = []
    for rel in normalized_existing:
        _check_cancel(cancel_event)
        lower_rel = rel.lower()
        actual_cooked = cooked_by_lower.get(lower_rel)
        if actual_cooked is not None:
            if actual_cooked != rel:
                removed.append(rel)
                added.append(actual_cooked)
                kept.append(actual_cooked)
            else:
                kept.append(rel)
            kept_keys.add(lower_rel)
            continue
        if prune_missing:
            source = _source_for(rel, cooked, cooked, engine, project, resolved_project, include_stage=False)
            if source is None:
                removed.append(rel)
                continue
        kept.append(rel)
        kept_keys.add(lower_rel)
    for rel in cooked_rels:
        _check_cancel(cancel_event)
        key = rel.lower()
        if key not in kept_keys:
            # 若明确指定了 shader_formats 且磁盘文件是未选着色器，但在 guards 要求下必须纳入存在的全局着色器，
            # 这里仍应按磁盘实际存在的 Cooked 文件如实同步，避免与 guards.check_required_global_artifacts / 基线冲突。
            if effective_shader_formats and _is_unselected_shader_rel(rel, effective_shader_formats):
                # 仅当不是 guards 强制要求的全局着色器（如 ShaderAssetInfo）时才跳过；
                # GlobalShaderCache / ShaderArchive / ShaderTypeInfo 只要仍存在于 Saved/Cooked 均须保留。
                filename = rel.replace("\\", "/").rsplit("/", 1)[-1].lower()
                if filename.startswith("shaderassetinfo-"):
                    continue
            kept.append(rel)
            kept_keys.add(key)
            added.append(rel)
    return kept, added, removed


def refresh_ufs_manifest(
    manifest_paths: Iterable[str | Path],
    cooked_root: str | Path,
    *,
    engine_root: str | Path | None = None,
    project_root: str | Path | None = None,
    project_name: str | None = None,
    shader_formats: tuple[str, ...] | None = None,
    cancel_event=None,
) -> UfsManifestRefreshResult:
    """原地原子刷新已存在的 Manifest_UFSFiles_Win64.txt，保留非 Cooked 运行时文件并补齐新增 Cooked 资产。"""
    targets: list[Path] = []
    seen_targets: set[str] = set()
    for raw in manifest_paths:
        if raw is None:
            continue
        candidate = Path(raw).expanduser()
        if not candidate.is_file() or _is_reparse_or_link(candidate):
            continue
        resolved = candidate.resolve()
        key = str(resolved).casefold()
        if key not in seen_targets:
            seen_targets.add(key)
            targets.append(resolved)
    if not targets:
        return UfsManifestRefreshResult([], 0, 0, 0, False)

    primary_added = 0
    primary_removed = 0
    primary_total = 0
    any_updated = False
    for index, target in enumerate(targets):
        _check_cancel(cancel_event)
        existing = parse_manifest(target)
        merged, added, removed = merge_ufs_manifest_entries(
            existing,
            cooked_root,
            engine_root=engine_root,
            project_root=project_root,
            project_name=project_name,
            shader_formats=shader_formats,
            prune_missing=True,
            cancel_event=cancel_event,
        )
        if index == 0:
            primary_added = len(added)
            primary_removed = len(removed)
            primary_total = len(merged)
        if added or removed:
            content = "\n".join(merged) + ("\n" if merged else "")
            temporary = target.with_suffix(target.suffix + ".tmp")
            try:
                temporary.write_text(content, encoding="utf-8", newline="\n")
                os.replace(temporary, target)
                any_updated = True
            except OSError:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
    return UfsManifestRefreshResult(
        manifest_paths=[str(path) for path in targets],
        added=primary_added,
        removed=primary_removed,
        total=primary_total,
        updated=any_updated,
    )


__all__ = [
    "SourceFile",
    "StageSyncResult",
    "UfsManifestRefreshResult",
    "collect_cooked_ufs_rels",
    "collect_source_files",
    "merge_ufs_manifest_entries",
    "parse_manifest",
    "refresh_ufs_manifest",
    "sync_stage",
]
