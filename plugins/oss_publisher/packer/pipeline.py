"""End-to-end local packaging pipeline."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from .config import PackConfig, PackError
from .cook_index import (
    build_file_cache,
    compute_fingerprint,
    cook_metadata_paths,
    default_cook_index_path,
    extract_file_cache,
    load_index,
    matches,
    save_index,
    stat_extras,
)
from .guards import (
    check_io_container_integrity,
    check_required_global_artifacts,
    check_uproject_plugin_consistency,
    verify_effective_records,
)
from .manifest import PakManifest
from .planner import plan_pack
from .stage_sync import SourceFile, collect_source_files, merge_ufs_manifest_entries, parse_manifest, sync_stage
from .unrealpak import build_plan, find_unrealpak
from .versioning import compute_build_fingerprint, compute_version


def _utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sha1_bytes(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while True:
            chunk = stream.read(4 * 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _manifest_bytes(manifest: PakManifest) -> bytes:
    return (json.dumps(manifest.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def _reject_links(path: Path) -> None:
    current = path.absolute()
    parts = list(current.parts)
    if not parts:
        return
    probe = Path(parts[0])
    for part in parts[1:]:
        probe = probe / part
        try:
            info = probe.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400):
            raise PackError(f"release_dir 不允许符号链接或目录联接: {path}", "ERR_UNSAFE_PATH", [str(path)])


def _infer_project(project_root: Path, build_dir: Path, manifest_path: Path | None) -> str:
    candidates = sorted(project_root.glob("*.uproject"), key=lambda p: p.name.lower())
    if candidates:
        return candidates[0].stem
    if manifest_path and manifest_path.is_file():
        for rel in parse_manifest(manifest_path):
            first = rel.split("/", 1)[0]
            if first.lower() != "engine":
                return first
    exes = sorted(build_dir.glob("*.exe"), key=lambda p: p.name.lower())
    if exes:
        return exes[0].stem
    return project_root.name


def _resolve_ue_project_name(
    project_root: Path,
    build_dir: Path,
    manifest_path: Path | None,
    requested_name: str = "",
) -> str:
    """解析用于 UFS Stage 映射、Cook 校验与 Release 目录结构的真实 UE 工程名。

    当预设中填写了自定义工程名（例如目录名或发布代号）时，仍优先以磁盘上的
    `.uproject` 文件名或 UFS 清单中的非 Engine 顶级目录名为准，确保真实工程名与
    自定义名称均可正常打包。
    """
    requested = str(requested_name or "").strip()
    uprojects = sorted(project_root.glob("*.uproject"), key=lambda p: p.name.lower())
    if uprojects:
        if requested:
            for item in uprojects:
                if item.stem.casefold() == requested.casefold():
                    return item.stem
        return uprojects[0].stem
    if manifest_path and manifest_path.is_file():
        manifest_projects: list[str] = []
        seen: set[str] = set()
        for rel in parse_manifest(manifest_path):
            first = rel.split("/", 1)[0]
            low = first.casefold()
            if low != "engine" and low not in seen:
                seen.add(low)
                manifest_projects.append(first)
        if manifest_projects:
            if requested:
                for item in manifest_projects:
                    if item.casefold() == requested.casefold():
                        return item
            return manifest_projects[0]
    if requested:
        return requested
    return _infer_project(project_root, build_dir, manifest_path)


def _find_manifest(project_root: Path, build_dir: Path) -> Path | None:
    preferred = build_dir / "Manifest_UFSFiles_Win64.txt"
    fallback = project_root / "Saved" / "StagedBuilds" / "Windows" / "Manifest_UFSFiles_Win64.txt"
    for path in (preferred, fallback):
        if path.is_file():
            return path
    return None


def _fallback_manifest(cooked_dir: Path, path: Path) -> Path:
    lines = []
    for item in sorted(cooked_dir.rglob("*"), key=lambda p: p.as_posix().lower()):
        if not item.is_file():
            continue
        rel = item.relative_to(cooked_dir).as_posix()
        if any(part.lower() in {"metadata", "saved", ".git", ".svn"} for part in rel.split("/")):
            continue
        lines.append(rel)
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8", newline="\n")
    return path


@dataclass
class PackRequest:
    project_root: str | Path
    release_dir: str | Path | None = None
    build_dir: str | Path | None = None
    cooked_dir: str | Path | None = None
    engine_dir: str | Path | None = None
    unrealpak: str | Path | None = None
    project_name: str = ""
    pack_mode: str = "io"
    strategy: str = "patch"
    split_size_mb: int = 256
    io_compression_format: str = "Zlib"
    allow_shadowed_deletes: bool = False
    force_full_hash: bool = False
    dry_run: bool = False
    cook_index_path: str | Path | None = None
    bloat_warn_patch_count: int = 10
    bloat_warn_shadowed_bytes: int = 2 * 1024**3
    bloat_warn_ratio: float = 0.20
    version: str = ""
    baseline_version: str | None = None
    baseline_version_source: str | None = None


@dataclass
class PackResult:
    project_name: str
    release_dir: str
    pack_mode: str
    requested_strategy: str
    effective_strategy: str
    downgrade_reason: str | None = None
    dry_run: bool = False
    no_changes: bool = False
    hash_skipped: bool = False
    rebuilt_ids: list[str] = field(default_factory=list)
    local_rebuilt_ids: list[str] = field(default_factory=list)
    added_count: int = 0
    modified_count: int = 0
    deleted_count: int = 0
    sensitive_deleted: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    bloat_stats: dict = field(default_factory=dict)
    artifacts_written: list[str] = field(default_factory=list)
    artifacts_deleted: list[str] = field(default_factory=list)
    pak_count: int = 0
    version: str = ""
    previous_version: str | None = None
    previous_version_source: str | None = None
    built_at: str = ""
    build_fingerprint: str = ""
    paks: list[dict] = field(default_factory=list)
    change_summary: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def _emit(emit, event: dict) -> None:
    if emit:
        emit(event)


def _check_cancel(cancel_event) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise PackError("操作已取消", "ERR_CANCELLED")


def _normal_rel(rel: str) -> str:
    return str(rel).replace("\\", "/")


def _category(rel: str) -> str:
    path = _normal_rel(rel)
    suffix = Path(path).suffix.lower()
    if suffix in {".uasset", ".uexp", ".ubulk", ".uptnl"}:
        return "blueprint_or_asset"
    if suffix == ".umap":
        return "map"
    name = Path(path).name.lower()
    if name == "assetregistry.bin":
        return "asset_registry"
    if any(name.startswith(prefix.lower()) for prefix in ("shaderarchive-", "globalshadercache-", "shadertypeinfo-", "shaderassetinfo-")):
        return "shader_archive"
    return "other"


def _cache_lookup(cache: dict[str, tuple[int, int, str]], rel: str):
    return cache.get(_normal_rel(rel).lower())


def _cache_reuse_counts(metadata_sources, cached_hashes):
    reused = 0
    recomputed_bytes = 0
    for source in metadata_sources:
        cached = _cache_lookup(cached_hashes, source.rel)
        try:
            valid = cached is not None and int(cached[0]) == source.size and int(cached[1]) == source.mtime_ns and bool(str(cached[2]).strip())
        except (TypeError, ValueError):
            valid = False
        if valid:
            reused += 1
        else:
            recomputed_bytes += source.size
    return reused, max(0, len(metadata_sources) - reused), recomputed_bytes


def _change_summary(sources, plan, previous, hash_stats, hash_skipped):
    added = list(plan.added)
    modified = list(plan.modified)
    deleted = list(plan.deleted)
    current = {_normal_rel(source.rel).lower(): source for source in sources}
    old = previous.effective_files() if previous is not None else {}
    old_by_rel = {_normal_rel(key).lower(): record for key, record in old.items()}
    changed_rows = []
    for status, rels in (("added", added), ("modified", modified)):
        for rel in rels:
            source = current.get(_normal_rel(rel).lower())
            size = int(source.size) if source is not None else 0
            changed_rows.append({"path": _normal_rel(rel), "size": size, "status": status, "category": _category(rel)})
    for rel in deleted:
        record = old_by_rel.get(_normal_rel(rel).lower())
        changed_rows.append({"path": _normal_rel(rel), "size": int(record.size) if record is not None else 0, "status": "deleted", "category": _category(rel)})
    by_category = {name: {"count": 0, "bytes": 0} for name in ("blueprint_or_asset", "map", "asset_registry", "shader_archive", "other")}
    for row in changed_rows:
        if row["status"] == "deleted":
            continue
        category = by_category[row["category"]]
        category["count"] += 1
        category["bytes"] += row["size"]
    changed_bytes = sum(row["size"] for row in changed_rows if row["status"] in {"added", "modified"})
    pseudo = 0
    for rel in {_normal_rel(item).lower() for item in hash_stats.get("recomputed_rels", [])}:
        source = current.get(rel)
        old_record = old_by_rel.get(rel)
        if source is not None and old_record is not None and source.size == old_record.size and source.sha1 and source.sha1.lower() == old_record.sha1.lower():
            pseudo += 1
    hash_reused = len(sources) if hash_skipped else int(hash_stats.get("reused_count", 0))
    hash_recomputed = 0 if hash_skipped else int(hash_stats.get("recomputed_count", 0))
    return {
        "hash_reused_count": hash_reused,
        "hash_recomputed_count": hash_recomputed,
        "hash_recomputed_bytes": 0 if hash_skipped else int(hash_stats.get("recomputed_bytes", 0)),
        "pseudo_changed_count": pseudo,
        "changed_files_count": len(added) + len(modified),
        "changed_bytes": changed_bytes,
        "by_category": by_category,
        "top_changed_files": sorted(changed_rows, key=lambda row: (-int(row["size"]), row["path"].lower()))[:20],
    }


def _format_mib(value: int) -> str:
    return f"{value / (1024 * 1024):.1f} MiB"


def _artifact_paths(manifest: PakManifest) -> set[str]:
    return set(manifest.global_artifacts) | {path for entry in manifest.paks for path in entry.artifacts}


def _is_valid_artifact_hash(value) -> bool:
    return (
        isinstance(value, dict)
        and type(value.get("size")) is int
        and value.get("size") >= 0
        and isinstance(value.get("sha256"), str)
        and len(value.get("sha256")) == 64
        and value.get("sha256") == value.get("sha256").lower()
        and all(ch in "0123456789abcdef" for ch in value.get("sha256"))
    )


def _find_local_missing_entries(manifest: PakManifest, release_dir: Path, exclude_ids: set[str]) -> set[str]:
    missing_ids: set[str] = set()
    for entry in manifest.paks:
        if entry.id in exclude_ids:
            continue
        for rel in entry.artifacts:
            candidate = release_dir / rel.replace("\\", "/")
            try:
                if not candidate.is_file() or candidate.stat().st_size <= 0:
                    missing_ids.add(entry.id)
                    break
            except OSError:
                missing_ids.add(entry.id)
                break
    return missing_ids


def _physical_bytes(manifest: PakManifest, temp_root: Path, release_root: Path) -> int:
    total = 0
    for rel in _artifact_paths(manifest):
        candidate = temp_root / rel.replace(chr(92), "/")
        if not candidate.is_file():
            candidate = release_root / rel.replace(chr(92), "/")
        if candidate.is_file():
            total += candidate.stat().st_size
    return total


def _find_non_ufs_manifest(build_dir: Path) -> Path | None:
    direct = build_dir / "Manifest_NonUFSFiles_Win64.txt"
    if direct.is_file():
        return direct
    for candidate in sorted(build_dir.glob("Manifest_NonUFSFiles_*.txt"), key=lambda p: p.name.lower()):
        if candidate.is_file():
            return candidate
    return None


def _copy_runtime(build_dir: Path, release_dir: Path) -> int:
    if not build_dir.is_dir():
        return 0
    excluded_dirs = {".svn", ".git", "saved", "hotpack"}
    non_ufs_manifest = _find_non_ufs_manifest(build_dir)
    if non_ufs_manifest is not None:
        # 优先按 UE 官方 NonUFS 清单精准拷贝运行时文件（.exe / Engine / Binaries），
        # 彻底跳过无 -pak Stage 目录下的松散 .uasset/.umap 资产。
        candidates = []
        build_resolved = build_dir.resolve()
        for rel in parse_manifest(non_ufs_manifest):
            source = (build_dir / Path(*rel.split("/"))).resolve()
            try:
                source.relative_to(build_resolved)
            except ValueError:
                continue
            if source.is_file():
                candidates.append((rel, source))
    else:
        candidates = [
            (source.relative_to(build_dir).as_posix(), source)
            for source in sorted(build_dir.rglob("*"), key=lambda p: p.as_posix().lower())
            if source.is_file()
        ]
    copied = 0
    for rel, source in candidates:
        parts = rel.split("/")
        lower = rel.lower()
        if any(part.lower() in excluded_dirs for part in parts):
            continue
        if parts[-1].lower().startswith("manifest_") and parts[-1].lower().endswith(".txt"):
            continue
        if parts[-1].lower() in {"pakmanifest.json", "readme.md"}:
            continue
        if "/content/paks/" in f"/{lower}" or lower.endswith((".pak", ".utoc", ".ucas")):
            continue
        destination = release_dir / Path(*parts)
        try:
            if source.resolve() == destination.resolve():
                continue
        except OSError:
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        copied += 1
    return copied


def run_pack_pipeline(request: PackRequest, emit=None, cancel_event=None) -> PackResult:
    if not isinstance(request, PackRequest):
        raise PackError("request 必须是 PackRequest", "ERR_INVALID_ARGS")
    project_root = Path(request.project_root).expanduser().absolute()
    build_dir = Path(request.build_dir or project_root / "Windows").expanduser().absolute()
    cooked_dir = Path(request.cooked_dir or project_root / "Saved" / "Cooked" / "Windows").expanduser().absolute()
    release_dir = Path(request.release_dir or project_root / "Release").expanduser().absolute()
    if release_dir == project_root or project_root.is_relative_to(release_dir) or release_dir.is_relative_to(cooked_dir):
        raise PackError("release_dir 路径不安全", "ERR_INVALID_ARGS")
    _reject_links(release_dir)
    if not project_root.is_dir() or not cooked_dir.is_dir():
        raise PackError("project_root 或 cooked_dir 不存在", "ERR_INVALID_ARGS")
    manifest_path = _find_manifest(project_root, build_dir)
    requested_project = _resolve_ue_project_name(project_root, build_dir, manifest_path, request.project_name)
    if not requested_project:
        raise PackError("无法推导 project_name", "ERR_INVALID_ARGS")
    raw_requested_name = str(request.project_name or "").strip()
    if raw_requested_name and raw_requested_name.casefold() != requested_project.casefold():
        _emit(emit, {
            "event": "log",
            "level": "INFO",
            "message": (
                f"[工程名] 预设名称 '{raw_requested_name}' 与 UE 真实工程名 '{requested_project}' 不同，"
                f"本地打包与 Stage 路径映射将使用 '{requested_project}'"
            ),
        })
    resolved_engine: Path = Path(request.engine_dir).expanduser().absolute() if request.engine_dir else project_root
    if not request.engine_dir:
        try:
            from ..engine_resolver import discover_engines, match_engine_for_project
            discovered = discover_engines()
            matched = match_engine_for_project(project_root, discovered.engines)
            if matched.engine and matched.engine.get("path"):
                resolved_engine = Path(matched.engine["path"]).expanduser().resolve()
        except Exception:
            resolved_engine = project_root
    index_path = Path(request.cook_index_path) if request.cook_index_path else default_cook_index_path(project_root)
    _emit(emit, {"event": "phase", "phase": "stage_sync", "message": "正在同步 Stage"})
    with tempfile.TemporaryDirectory(prefix="releasetooss-pack-") as temp_name:
        temp_root = Path(temp_name)
        stage_root = temp_root / "stage"
        disk_manifest_path = manifest_path
        if manifest_path is None:
            manifest_path = _fallback_manifest(cooked_dir, temp_root / "Manifest_UFSFiles_Win64.txt")
        else:
            merged_rels, extra_added, _ = merge_ufs_manifest_entries(
                parse_manifest(manifest_path),
                cooked_dir,
                engine_root=resolved_engine,
                project_root=project_root,
                project_name=requested_project,
                prune_missing=False,
                cancel_event=cancel_event,
            )
            if extra_added:
                merged_manifest = temp_root / "Manifest_UFSFiles_Win64.txt"
                merged_manifest.write_text(
                    "\n".join(merged_rels) + ("\n" if merged_rels else ""),
                    encoding="utf-8",
                    newline="\n",
                )
                manifest_path = merged_manifest
                _emit(emit, {
                    "event": "log",
                    "level": "INFO",
                    "message": f"[UFS 清单] 检测到 Saved/Cooked 中有 {len(extra_added)} 个未登记在旧清单中的新增文件，已自动纳入本次打包/预览",
                })
        sync_stage(
            manifest_path,
            cooked_dir,
            stage_root,
            resolved_engine,
            project_root,
            requested_project,
            cancel_event=cancel_event,
        )
        metadata_sources = collect_source_files(
            manifest_path,
            cooked_dir,
            stage_root,
            resolved_engine,
            project_root,
            requested_project,
            hash_rels=[],
            cancel_event=cancel_event,
        )
        fingerprint = compute_fingerprint(
            metadata_sources,
            extras=stat_extras(cook_metadata_paths(cooked_dir, disk_manifest_path or manifest_path)),
        )
        previous = PakManifest.load(release_dir / "PakManifest.json") if (release_dir / "PakManifest.json").is_file() else None
        previous_index = load_index(index_path)
        previous_manifest_sha = None
        previous_manifest_path = release_dir / "PakManifest.json"
        if previous_manifest_path.is_file():
            try:
                previous_manifest_sha = _sha1_bytes(previous_manifest_path.read_bytes())
            except OSError:
                previous_manifest_sha = None
        try:
            previous_split = int(previous_index.get("split_size_mb", -1)) if previous_index else -1
        except (TypeError, ValueError):
            previous_split = -1
        hash_skipped = bool(
            not request.force_full_hash
            and previous_index
            and previous_index.get("project_name") == requested_project
            and previous_index.get("mode") == request.pack_mode
            and previous_split == int(request.split_size_mb)
            and matches(previous_index, fingerprint, previous_manifest_sha)
        )
        hash_stats: dict = {}
        cached_hashes = {}
        cache_reused, cache_recomputed, cache_recomputed_bytes = 0, len(metadata_sources), sum(item.size for item in metadata_sources)
        if not hash_skipped and not request.force_full_hash and previous_index:
            if previous_index.get("project_name") == requested_project and previous_index.get("mode") == request.pack_mode:
                cached_hashes = {_normal_rel(key).lower(): value for key, value in extract_file_cache(previous_index).items()}
                cache_reused, cache_recomputed, cache_recomputed_bytes = _cache_reuse_counts(metadata_sources, cached_hashes)
        _emit(emit, {"event": "phase", "phase": "hash_diff", "hash_skipped": hash_skipped, "total": len(metadata_sources)})
        _emit(emit, {"event": "log", "level": "INFO", "message": f"增量哈希校验：缓存复用 {cache_reused if not hash_skipped else len(metadata_sources)} 个文件，需重算 {0 if hash_skipped else cache_recomputed} 个文件（{_format_mib(0 if hash_skipped else cache_recomputed_bytes)}）"})
        if hash_skipped and previous is not None:
            old_records = previous.effective_files()
            old_by_rel = {_normal_rel(key).lower(): record for key, record in old_records.items()}
            sources = [
                SourceFile(item.rel, item.src, item.size, old_by_rel.get(_normal_rel(item.rel).lower()).sha1 if _normal_rel(item.rel).lower() in old_by_rel else item.sha1, item.mtime_ns)
                for item in metadata_sources
            ]
            hash_stats = {"reused_count": len(sources), "recomputed_count": 0, "recomputed_bytes": 0, "recomputed_rels": []}
        else:
            progress_stats: dict = {}

            def hash_progress(completed, total, bytes_done, bytes_total, current_rel):
                _emit(emit, {"event": "progress", "phase": "hash_diff", "completed": completed, "total": total, "bytes_done": bytes_done, "bytes_total": bytes_total, "current_item": current_rel})

            sources = collect_source_files(
                manifest_path,
                cooked_dir,
                stage_root,
                resolved_engine,
                project_root,
                requested_project,
                cancel_event=cancel_event,
                cached_hashes=None if request.force_full_hash else cached_hashes,
                on_progress=hash_progress,
                stats=progress_stats,
            )
            hash_stats = progress_stats
        config = PackConfig(
            pack_mode=request.pack_mode,
            strategy=request.strategy,
            split_size_mb=request.split_size_mb,
            io_compression_format=request.io_compression_format,
            allow_shadowed_deletes=request.allow_shadowed_deletes,
            force_full_hash=request.force_full_hash,
            dry_run=request.dry_run,
            bloat_warn_patch_count=request.bloat_warn_patch_count,
            bloat_warn_shadowed_bytes=request.bloat_warn_shadowed_bytes,
            bloat_warn_ratio=request.bloat_warn_ratio,
        )
        _emit(emit, {"event": "phase", "phase": "plan_paks", "message": "正在规划分包"})
        check_uproject_plugin_consistency(sources, requested_project)
        plan = plan_pack(requested_project, sources, previous, config)
        if previous is not None and not plan.manifest.artifact_hashes:
            plan.manifest.artifact_hashes = dict(previous.artifact_hashes)
        check_required_global_artifacts(cooked_dir, sources, plan.manifest)
        check_io_container_integrity(plan.manifest)
        verify_effective_records(plan.manifest, sources)
        manifest_previous_version = previous.version if previous else None
        override_baseline = str(request.baseline_version or "").strip() or None
        if override_baseline is not None:
            previous_version = override_baseline
            previous_version_source = str(request.baseline_version_source or "").strip() or "external"
        else:
            previous_version = manifest_previous_version
            previous_version_source = "local_release" if manifest_previous_version else None
        version = compute_version(previous_version, strategy=request.strategy,
                                  effective_strategy=plan.effective_strategy,
                                  no_changes=plan.no_changes, override=request.version)
        rebuilt_set = set(plan.rebuilt_ids)
        local_missing_ids = _find_local_missing_entries(plan.manifest, release_dir, rebuilt_set)
        if local_missing_ids:
            _emit(emit, {
                "event": "log",
                "level": "INFO",
                "message": (
                    f"[本地补打] 检测到 {len(local_missing_ids)} 个基线分包在本地 Release 缺失，"
                    "将在本地补打以支持直接启动测试（发布到 OSS 时自动复用远端对象，不会重新上传）"
                ),
            })
        change_summary = _change_summary(sources, plan, previous, hash_stats, hash_skipped)
        shader_bytes = change_summary["by_category"]["shader_archive"]["bytes"]
        changed_bytes = change_summary["changed_bytes"]
        if plan.effective_strategy == "compact" and len(rebuilt_set) >= 5:
            plan.warnings.append(f"COMPACT 模式因变更文件分散波及 {len(rebuilt_set)} 个基础分包重建，日常小补丁建议优先使用 PATCH 模式")
        if shader_bytes >= 50 * 1024 * 1024 and changed_bytes and shader_bytes * 2 >= changed_bytes:
            plan.warnings.append(f"本次变更中着色器归档（ShaderArchive）占比较高（{_format_mib(shader_bytes)}），请确认着色器配置与上次基线一致")
        changed_paths = {_normal_rel(rel).lower() for rel in plan.added + plan.modified}
        added_paths = {_normal_rel(rel).lower() for rel in plan.added}
        current_by_rel = {_normal_rel(source.rel).lower(): source for source in sources}
        pak_summaries = []
        for entry in plan.manifest.paks:
            file_rows = [
                {"path": rel, "size": int(rec.size)}
                for rel, rec in sorted(entry.files.items(), key=lambda pair: pair[0].lower())
            ]
            trigger_files = [
                {"path": rel, "size": int(current_by_rel[_normal_rel(rel).lower()].size), "status": "added" if _normal_rel(rel).lower() in added_paths else "modified"}
                for rel in sorted(entry.files, key=str.lower)
                if _normal_rel(rel).lower() in changed_paths and _normal_rel(rel).lower() in current_by_rel
            ]
            summary = {
                "id": entry.id,
                "role": entry.role,
                "is_container": bool(entry.is_container),
                "artifacts": list(entry.artifacts),
                "file_count": len(file_rows),
                "total_bytes": sum(item["size"] for item in file_rows),
                "rebuilt": entry.id in rebuilt_set,
                "files": file_rows,
            }
            if entry.id in local_missing_ids:
                summary["local_rebuild_only"] = True
            if entry.id in rebuilt_set:
                summary["trigger_files"] = trigger_files
                summary["trigger_count"] = len(trigger_files)
            pak_summaries.append(summary)
        result = PackResult(
            project_name=requested_project,
            release_dir=str(release_dir),
            pack_mode=config.pack_mode,
            requested_strategy=config.strategy,
            effective_strategy=plan.effective_strategy,
            downgrade_reason=plan.downgrade_reason,
            dry_run=config.dry_run,
            no_changes=plan.no_changes,
            hash_skipped=hash_skipped,
            rebuilt_ids=sorted(plan.rebuilt_ids),
            local_rebuilt_ids=sorted(local_missing_ids),
            added_count=len(plan.added),
            modified_count=len(plan.modified),
            deleted_count=len(plan.deleted),
            sensitive_deleted=list(plan.sensitive_deleted),
            warnings=list(plan.warnings),
            bloat_stats=dict(plan.manifest.bloat_stats),
            pak_count=len(plan.manifest.paks),
            version=version,
            previous_version=previous_version,
            previous_version_source=previous_version_source,
            paks=pak_summaries,
            change_summary=change_summary,
        )
        if config.dry_run:
            return result
        _emit(emit, {"event": "phase", "phase": "unrealpak", "message": "正在执行 UnrealPak"})
        output = None
        if (not plan.no_changes and plan.rebuilt_ids) or local_missing_ids:
            _check_cancel(cancel_event)
            executable = find_unrealpak(
                request.engine_dir or (resolved_engine if resolved_engine != project_root else None),
                request.unrealpak,
            )
            output = build_plan(
                plan,
                sources,
                unrealpak=executable,
                out_root=temp_root,
                cooked_root=cooked_dir,
                project_name=requested_project,
                io_compression_format=config.io_compression_format,
                emit=emit,
                cancel_event=cancel_event,
                extra_entry_ids=local_missing_ids,
                preserve_manifest_entry_ids=local_missing_ids,
            )
        _emit(emit, {"event": "phase", "phase": "guard_verify", "message": "正在核对构建产物"})
        _check_cancel(cancel_event)
        manifest = plan.manifest
        manifest.version = version
        manifest.previous_version = previous_version
        all_manifest_artifacts = _artifact_paths(manifest)
        previous_hashes = previous.artifact_hashes if previous is not None and isinstance(previous.artifact_hashes, dict) else {}
        previous_remote_reused = {
            _normal_rel(rel)
            for rel in (previous.remote_reused_artifacts if previous is not None else [])
            if _normal_rel(rel) in all_manifest_artifacts
        }
        true_rebuilt_artifacts = {
            _normal_rel(rel)
            for entry in manifest.paks
            if entry.id in rebuilt_set
            for rel in entry.artifacts
        }
        if rebuilt_set and output is not None and "__global__" in output.artifacts:
            true_rebuilt_artifacts.update(_normal_rel(rel) for rel in manifest.global_artifacts)
        local_only_artifacts = {
            _normal_rel(rel)
            for entry in manifest.paks
            if entry.id in local_missing_ids
            for rel in entry.artifacts
        }
        if not rebuilt_set and output is not None and "__global__" in output.artifacts:
            local_only_artifacts.update(_normal_rel(rel) for rel in manifest.global_artifacts)
        remote_reused_set: set[str] = set()
        complete_previous = bool(previous and previous.version and previous.built_at and previous.build_fingerprint)
        if plan.no_changes and complete_previous:
            manifest.version = previous.version
            manifest.built_at = previous.built_at
            manifest.build_fingerprint = previous.build_fingerprint
            artifact_hashes = dict(previous_hashes)
            for rel in sorted(all_manifest_artifacts):
                norm_rel = _normal_rel(rel)
                if norm_rel in local_only_artifacts or norm_rel in previous_remote_reused:
                    inherited = previous_hashes.get(rel)
                    if _is_valid_artifact_hash(inherited):
                        artifact_hashes[rel] = {"size": inherited["size"], "sha256": inherited["sha256"]}
                        remote_reused_set.add(norm_rel)
                    else:
                        candidate = temp_root / norm_rel
                        if not candidate.is_file():
                            candidate = release_dir / norm_rel
                        if candidate.is_file():
                            artifact_hashes[rel] = {"size": candidate.stat().st_size, "sha256": _sha256_file(candidate)}
                            result.warnings.append(f"本地补打分包 {rel} 缺少远端哈希记录，发布时将按内容寻址处理")
            manifest.artifact_hashes = artifact_hashes
            manifest.remote_reused_artifacts = sorted(remote_reused_set)
        else:
            manifest.built_at = _utc()
            logical_files = [(source.rel, source.size, source.sha1) for source in sources]
            artifact_records = []
            artifact_hashes = {}
            for rel in sorted(all_manifest_artifacts):
                norm_rel = _normal_rel(rel)
                if norm_rel in true_rebuilt_artifacts:
                    candidate = temp_root / norm_rel
                    if not candidate.is_file():
                        candidate = release_dir / norm_rel
                    if candidate.is_file():
                        size = candidate.stat().st_size
                        sha256 = _sha256_file(candidate)
                    else:
                        size, sha256 = 0, ""
                elif norm_rel in local_only_artifacts or norm_rel in previous_remote_reused:
                    inherited = previous_hashes.get(rel)
                    if _is_valid_artifact_hash(inherited):
                        size = inherited["size"]
                        sha256 = inherited["sha256"]
                        remote_reused_set.add(norm_rel)
                    else:
                        candidate = temp_root / norm_rel
                        if not candidate.is_file():
                            candidate = release_dir / norm_rel
                        if candidate.is_file():
                            size = candidate.stat().st_size
                            sha256 = _sha256_file(candidate)
                            result.warnings.append(f"本地补打分包 {rel} 缺少远端哈希记录，发布时将按内容寻址处理")
                        else:
                            size, sha256 = 0, ""
                else:
                    candidate = temp_root / norm_rel
                    if not candidate.is_file():
                        candidate = release_dir / norm_rel
                    if candidate.is_file():
                        size = candidate.stat().st_size
                        sha256 = _sha256_file(candidate)
                    else:
                        inherited = previous_hashes.get(rel)
                        if _is_valid_artifact_hash(inherited):
                            size = inherited["size"]
                            sha256 = inherited["sha256"]
                        else:
                            size, sha256 = 0, ""
                if sha256:
                    artifact_hashes[rel] = {"size": size, "sha256": sha256}
                artifact_records.append((rel, size, sha256))
            manifest.artifact_hashes = artifact_hashes
            manifest.remote_reused_artifacts = sorted(remote_reused_set)
            manifest.build_fingerprint = compute_build_fingerprint(
                requested_project, config.pack_mode, config.split_size_mb,
                plan.effective_strategy, final_artifacts=artifact_records,
                logical_files=logical_files,
            )
        result.build_fingerprint = manifest.build_fingerprint or ""
        result.built_at = manifest.built_at or ""
        if output is not None and output.warnings:
            result.warnings.extend(output.warnings)
        manifest.bloat_stats["physical_pak_bytes"] = _physical_bytes(manifest, temp_root, release_dir)
        manifest_bytes = _manifest_bytes(manifest)
        (temp_root / "PakManifest.json").write_bytes(manifest_bytes)
        check_io_container_integrity(manifest)
        verify_effective_records(manifest, sources)
        _emit(emit, {"event": "phase", "phase": "commit_release", "message": "正在提交 Release"})
        _check_cancel(cancel_event)
        release_dir.mkdir(parents=True, exist_ok=True)
        _reject_links(release_dir / requested_project)
        _copy_runtime(build_dir, release_dir)
        if not any(path.is_file() for path in release_dir.glob("*.exe")):
            result.warnings.append(
                "Release 目录未检测到顶层 .exe 可执行文件；请先执行“构建运行时 (Build+Stage)”或指定包含可执行文件的打包输出目录 (build_dir)。"
            )
        pak_root = release_dir / requested_project / "Content" / "Paks"
        pak_root.mkdir(parents=True, exist_ok=True)
        new_artifacts = _artifact_paths(manifest)
        written: list[str] = []
        for rel in sorted(new_artifacts, key=str.lower):
            source = temp_root / rel.replace("\\", "/")
            destination = release_dir / rel.replace("\\", "/")
            if source.is_file():
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
                written.append(rel)
        existing = list(pak_root.glob("*.pak")) + list(pak_root.glob("*.utoc")) + list(pak_root.glob("*.ucas"))
        deleted_artifacts: list[str] = []
        for path in existing:
            rel = path.relative_to(release_dir).as_posix()
            if rel not in new_artifacts:
                path.unlink()
                deleted_artifacts.append(rel)
        manifest_path_out = release_dir / "PakManifest.json"
        temporary_manifest = manifest_path_out.with_suffix(".json.tmp")
        temporary_manifest.write_bytes(manifest_bytes)
        os.replace(temporary_manifest, manifest_path_out)
        save_index(
            index_path,
            fingerprint=fingerprint,
            project_name=requested_project,
            mode=config.pack_mode,
            split_size_mb=config.split_size_mb,
            manifest_sha1=_sha1_bytes(manifest_bytes),
            published_at=_utc(),
            files=build_file_cache(sources),
        )
        result.artifacts_written = written
        result.artifacts_deleted = deleted_artifacts
        result.bloat_stats = dict(manifest.bloat_stats)
        return result


__all__ = ["PackRequest", "PackResult", "run_pack_pipeline"]
