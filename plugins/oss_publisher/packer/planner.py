"""三档本地打包规划器。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from .config import FAT32_MAX_SIZE, IO_CONTAINER_EXTS, IO_RESPONSE_VERSION, MANIFEST_SCHEMA, PackConfig, PackError
from .guards import check_sensitive_deletions
from .manifest import FileRecord, PakEntry, PakManifest, now_utc
from .stage_sync import SourceFile


@dataclass
class PackPlan:
    manifest: PakManifest
    rebuilt_ids: set[str] = field(default_factory=set)
    responses: dict[str, list[str]] = field(default_factory=dict)
    sibling_rels: dict[str, list[str]] = field(default_factory=dict)
    deletions: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    effective_strategy: str = "full"
    downgrade_reason: str | None = None
    sensitive_deleted: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    no_changes: bool = False


def _record(source: SourceFile) -> FileRecord:
    return FileRecord(int(source.size), str(source.sha1 or ""))


def _source_map(sources: Iterable[SourceFile]) -> dict[str, SourceFile]:
    result = {}
    for source in sources:
        rel = str(source.rel).replace("\\", "/")
        result[rel] = source
    return result


def _records_equal(left: FileRecord, right: FileRecord) -> bool:
    if left.size != right.size:
        return False
    if left.sha1 and right.sha1:
        return left.sha1.lower() == right.sha1.lower()
    return True


def _limit(config: PackConfig) -> int:
    if not config.split_size_mb:
        return FAT32_MAX_SIZE
    return min(config.split_size_mb * 1024 * 1024, FAT32_MAX_SIZE)


def _asset_unit_key(rel: str) -> str | None:
    suffix = Path(rel).suffix.lower()
    if suffix in IO_CONTAINER_EXTS or suffix == ".uexp":
        return str(Path(rel).with_suffix("")).replace("\\", "/").lower()
    return None


def _units(sources: Iterable[SourceFile], mode: str, warnings: list[str] | None = None) -> list[tuple[str, list[SourceFile], bool]]:
    ordered = sorted(sources, key=lambda source: source.rel.lower())
    if mode == "pak":
        return [(source.rel, [source], False) for source in ordered]
    warnings = warnings if warnings is not None else []
    container_stems = {
        str(Path(source.rel).with_suffix("")).replace("\\", "/").lower()
        for source in ordered
        if Path(source.rel).suffix.lower() in IO_CONTAINER_EXTS
    }
    grouped: dict[str, list[SourceFile]] = {}
    companions: list[SourceFile] = []
    for source in ordered:
        key = _asset_unit_key(source.rel)
        if Path(source.rel).suffix.lower() == ".uexp" and key not in container_stems:
            warnings.append(f"孤立 .uexp 已跳过: {source.rel}")
            continue
        if key is None:
            companions.append(source)
        else:
            grouped.setdefault(key, []).append(source)
    units = [(key, sorted(files, key=lambda source: source.rel.lower()), True) for key, files in grouped.items()]
    units.extend((source.rel, [source], False) for source in companions)
    units.sort(key=lambda item: item[0].lower())
    return units


def _artifacts(project: str, entry_id: str, mode: str, container: bool) -> list[str]:
    prefix = f"{project}/Content/Paks/{entry_id}"
    if mode == "io" and container:
        return [prefix + ".pak", prefix + ".utoc", prefix + ".ucas"]
    return [prefix + ".pak"]


def _response_files(files: Iterable[SourceFile], container: bool) -> list[str]:
    if not container:
        return [source.rel for source in files]
    return [source.rel for source in files if Path(source.rel).suffix.lower() in IO_CONTAINER_EXTS]


def _manifest_responses(manifest: PakManifest, ids: set[str] | None = None) -> dict[str, list[str]]:
    responses: dict[str, list[str]] = {}
    for entry in manifest.paks:
        if ids is not None and entry.id not in ids:
            continue
        if manifest.mode == "io" and entry.is_container:
            values = [rel for rel in entry.files if Path(rel).suffix.lower() in IO_CONTAINER_EXTS]
        else:
            values = list(entry.files)
        responses[entry.id] = sorted(values, key=str.lower)
    return responses


def _manifest_siblings(manifest: PakManifest, ids: set[str] | None = None) -> dict[str, list[str]]:
    if manifest.mode != "io":
        return {}
    siblings: dict[str, list[str]] = {}
    for entry in manifest.paks:
        if ids is not None and entry.id not in ids:
            continue
        if entry.is_container:
            values = [rel for rel in entry.files if Path(rel).suffix.lower() not in IO_CONTAINER_EXTS and Path(rel).suffix.lower() != ".uexp"]
        else:
            values = list(entry.files)
        if values:
            siblings[entry.id] = sorted(values, key=str.lower)
    return siblings


def _artifact_set(manifest: PakManifest | None) -> set[str]:
    if manifest is None:
        return set()
    return set(manifest.global_artifacts) | {artifact for entry in manifest.paks for artifact in entry.artifacts}


def _physical_deletions(previous: PakManifest | None, current: PakManifest) -> list[str]:
    return sorted(_artifact_set(previous) - _artifact_set(current), key=str.lower)


def _entry(project: str, number: int, files: Iterable[SourceFile], mode: str, role: str, patch_seq: int, *, unsplit: bool = False, forced_id: str | None = None, created_at: str | None = None) -> tuple[PakEntry, list[str]]:
    files = list(files)
    container = mode == "io" and any(_asset_unit_key(source.rel) is not None for source in files)
    if forced_id:
        entry_id = forced_id
    elif role == "patch":
        entry_id = f"{project}-Windows_Patch_{patch_seq}_P"
    elif unsplit:
        entry_id = f"{project}-Windows"
    else:
        entry_id = f"{project}-Windows_Part{number:03d}"
    entry = PakEntry(
        id=entry_id,
        artifacts=_artifacts(project, entry_id, mode, container),
        files={source.rel: _record(source) for source in files},
        role=role,
        patch_seq=patch_seq,
        created_at=created_at,
    )
    return entry, _response_files(files, container)


def _pack_units(project: str, units: list[tuple[str, list[SourceFile], bool]], config: PackConfig, *, role: str = "base", start_number: int = 0, patch_seq: int = 0, patch_ids: list[int] | None = None, warnings: list[str] | None = None) -> tuple[list[PakEntry], dict[str, list[str]]]:
    warnings = warnings if warnings is not None else []
    limit = _limit(config)
    entries: list[PakEntry] = []
    responses: dict[str, list[str]] = {}
    current: list[SourceFile] = []
    current_size = 0
    number = start_number
    patch_index = 0
    total_units_size = sum(sum(source.size for source in files) for _, files, _ in units)
    unsplit = role == "base" and config.split_size_mb == 0

    def close() -> None:
        nonlocal current, current_size, number, patch_index
        if not current:
            return
        seq = patch_ids[patch_index] if patch_ids else patch_seq
        entry, response = _entry(project, number, current, config.pack_mode, role, seq, unsplit=unsplit, created_at=now_utc())
        entries.append(entry)
        responses[entry.id] = response
        current = []
        current_size = 0
        number += 1
        patch_index += 1

    for _, unit_files, _container_unit in units:
        unit_size = sum(source.size for source in unit_files)
        if any(source.size > FAT32_MAX_SIZE for source in unit_files):
            raise PackError("单文件超过 FAT32 4GB 上限", "ERR_FILE_TOO_LARGE", [source.rel for source in unit_files if source.size > FAT32_MAX_SIZE])
        if unit_size > FAT32_MAX_SIZE:
            raise PackError("资产包单元超过 FAT32 4GB 上限", "ERR_FILE_TOO_LARGE", [source.rel for source in unit_files])
        if unit_size > limit and not unsplit:
            close()
            warnings.append(f"单元 {unit_files[0].rel} 超过分包上限，单独成包")
            seq = patch_ids[patch_index] if patch_ids else patch_seq
            entry, response = _entry(project, number, unit_files, config.pack_mode, role, seq, unsplit=False, created_at=now_utc())
            entries.append(entry)
            responses[entry.id] = response
            number += 1
            patch_index += 1
            continue
        if current and not unsplit and current_size + unit_size > limit:
            close()
        current.extend(unit_files)
        current_size += unit_size
    close()
    return entries, responses


def _pick_smallest_container_unit(current: dict[str, SourceFile]) -> list[SourceFile]:
    """从当前有效源文件中选取体积最小的单个 IoStore 容器资产单元作为锚点。"""
    units = _units(current.values(), "io", warnings=[])
    container_units = [unit for unit in units if unit[2]]
    if not container_units:
        return []
    _, files, _ = min(
        container_units,
        key=lambda item: (sum(source.size for source in item[1]), item[0].lower()),
    )
    return list(files)


def _attach_companions_to_containers(
    entries: list[PakEntry],
    companion_units: list[tuple[str, list[SourceFile], bool]],
    limit: int,
    split_size_mb: int,
    *,
    preferred_ids: set[str] | None = None,
    warnings: list[str] | None = None,
) -> set[str]:
    """将 IoStore 非资产伴生单元安全挂载到已有容器分包（is_container=True）中。

    绝不创建无 ``.utoc`` 的纯伴生 ``.pak``，以满足 UE 5.7
    ``FPakPlatformFile::bMountFailOnMissingUtoc = true`` 的挂载要求。
    """
    warnings = warnings if warnings is not None else []
    touched: set[str] = set()
    if not companion_units:
        return touched
    containers = [entry for entry in entries if entry.is_container]
    if not containers:
        return touched
    pref_set = set(preferred_ids or ())
    for _, unit_files, _ in companion_units:
        unit_size = sum(source.size for source in unit_files)
        if any(source.size > FAT32_MAX_SIZE for source in unit_files) or unit_size > FAT32_MAX_SIZE:
            raise PackError("资产包单元超过 FAT32 4GB 上限", "ERR_FILE_TOO_LARGE", [source.rel for source in unit_files])
        if unit_size > limit and split_size_mb > 0:
            warnings.append(f"单元 {unit_files[0].rel} 超过分包上限，挂入现有容器分包")
        preferred = [entry for entry in containers if entry.id in pref_set]
        others = [entry for entry in containers if entry.id not in pref_set]
        target: PakEntry | None = None
        if split_size_mb == 0:
            pool = preferred or others
            target = next((entry for entry in pool if entry.total_size + unit_size <= FAT32_MAX_SIZE), None)
        else:
            for pool in (preferred, others):
                fitting = [entry for entry in pool if entry.total_size + unit_size <= limit and entry.total_size + unit_size <= FAT32_MAX_SIZE]
                if fitting:
                    # 按剩余空间降序、同余量按 id 升序保证确定性
                    target = min(fitting, key=lambda entry: (-(limit - entry.total_size), entry.id.lower()))
                    break
        if target is None:
            for pool in (preferred, containers):
                valid = [entry for entry in pool if entry.total_size + unit_size <= FAT32_MAX_SIZE]
                if valid:
                    target = min(valid, key=lambda entry: (entry.total_size, entry.id.lower()))
                    break
        if target is None:
            raise PackError("IoStore 伴生文件超过容器分包 FAT32 4GB 上限", "ERR_FILE_TOO_LARGE", [source.rel for source in unit_files])
        target.files.update({source.rel: _record(source) for source in unit_files})
        touched.add(target.id)
    return touched


def _full(project: str, current: dict[str, SourceFile], config: PackConfig, warnings: list[str], global_artifacts: list[str] | None = None) -> tuple[PakManifest, dict[str, list[str]], set[str]]:
    units = _units(current.values(), config.pack_mode, warnings)
    container_units = [unit for unit in units if unit[2]]
    companion_units = [unit for unit in units if not unit[2]]
    entries, responses = _pack_units(project, container_units if config.pack_mode == "io" else units, config, warnings=warnings)
    if config.pack_mode == "io" and companion_units:
        if entries:
            _attach_companions_to_containers(
                entries,
                companion_units,
                _limit(config),
                config.split_size_mb,
                warnings=warnings,
            )
        else:
            entries, responses = _pack_units(project, companion_units, config, warnings=warnings)
    if config.pack_mode == "io" and global_artifacts is None and any(entry.is_container for entry in entries):
        global_artifacts = [f"{project}/Content/Paks/global.utoc", f"{project}/Content/Paks/global.ucas"]
    manifest = PakManifest(mode=config.pack_mode, split_size_mb=config.split_size_mb, paks=entries, global_artifacts=list(global_artifacts or []), io_response_version=IO_RESPONSE_VERSION, io_compression_format=config.io_compression_format, pack_strategy="full", next_patch_seq=1)
    manifest.compute_bloat_stats(patch_count_threshold=config.bloat_warn_patch_count, shadowed_bytes_threshold=config.bloat_warn_shadowed_bytes, ratio_threshold=config.bloat_warn_ratio)
    return manifest, {key: sorted(values, key=str.lower) for key, values in responses.items()}, {entry.id for entry in entries}


def _patch(project: str, current: dict[str, SourceFile], previous: PakManifest, config: PackConfig, warnings: list[str]) -> PackPlan:
    old = previous.effective_files()
    added = sorted(set(current) - set(old))
    deleted = sorted(set(old) - set(current))
    modified = sorted(rel for rel in set(current) & set(old) if not _records_equal(_record(current[rel]), old[rel]))
    sensitive = check_sensitive_deletions(deleted, config.allow_shadowed_deletes)
    if not added and not modified and not deleted:
        return PackPlan(previous, set(), _manifest_responses(previous), _manifest_siblings(previous), [], [], [], [], "patch", None, [], warnings, True)
    changed = {rel: current[rel] for rel in added + modified}
    if config.pack_mode == "io" and changed:
        touched_units = {_asset_unit_key(rel) for rel in changed if _asset_unit_key(rel) is not None}
        for rel, source in current.items():
            if _asset_unit_key(rel) in touched_units:
                changed.setdefault(rel, source)
    units = _units(changed.values(), config.pack_mode, warnings)
    next_seq = max(previous.next_patch_seq, max((entry.patch_seq for entry in previous.paks if entry.role == "patch"), default=0) + 1)
    container_units = [unit for unit in units if unit[2]]
    companion_units = [unit for unit in units if not unit[2]]
    patch_ids = list(range(next_seq, next_seq + max(1, len(units))))
    new_entries, responses = _pack_units(project, container_units if config.pack_mode == "io" else units, config, role="patch", patch_seq=next_seq, patch_ids=patch_ids, warnings=warnings)
    has_io_store = config.pack_mode == "io" and (
        bool(previous.global_artifacts) or any(entry.is_container for entry in previous.paks)
    )
    if config.pack_mode == "io" and companion_units:
        if new_entries:
            _attach_companions_to_containers(
                new_entries,
                companion_units,
                _limit(config),
                config.split_size_mb,
                warnings=warnings,
            )
        elif has_io_store:
            anchor_files = _pick_smallest_container_unit(current)
            if anchor_files:
                seq = next_seq
                entry, response = _entry(
                    project,
                    0,
                    anchor_files,
                    config.pack_mode,
                    "patch",
                    seq,
                    forced_id=f"{project}-Windows_Patch_{seq}_P",
                    created_at=now_utc(),
                )
                new_entries = [entry]
                responses = {entry.id: response}
                _attach_companions_to_containers(
                    new_entries,
                    companion_units,
                    _limit(config),
                    config.split_size_mb,
                    warnings=warnings,
                )
                warnings.append(
                    f"IoStore 补丁仅含非资产变更，已自动附带最小容器资产 {anchor_files[0].rel} 以生成 .utoc 兼容 UE 挂载"
                )
            else:
                companion_files = [source for _, files, _ in companion_units for source in files]
                seq = next_seq
                entry, response = _entry(project, 0, companion_files, config.pack_mode, "patch", seq, forced_id=f"{project}-Windows_Patch_{seq}_P", created_at=now_utc())
                new_entries = [entry]
                responses = {entry.id: response}
        else:
            companion_files = [source for _, files, _ in companion_units for source in files]
            seq = next_seq
            entry, response = _entry(project, 0, companion_files, config.pack_mode, "patch", seq, forced_id=f"{project}-Windows_Patch_{seq}_P", created_at=now_utc())
            new_entries = [entry]
            responses = {entry.id: response}
    merged_global = list(previous.global_artifacts)
    if config.pack_mode == "io" and not merged_global and any(entry.is_container for entry in new_entries):
        merged_global = [f"{project}/Content/Paks/global.utoc", f"{project}/Content/Paks/global.ucas"]
    merged = PakManifest(
        schema=previous.schema,
        mode=previous.mode,
        split_size_mb=previous.split_size_mb,
        paks=[PakEntry(e.id, list(e.artifacts), dict(e.files), e.role, e.patch_seq, e.created_at) for e in previous.paks] + new_entries,
        global_artifacts=merged_global,
        io_response_version=previous.io_response_version,
        io_compression_format=previous.io_compression_format or config.io_compression_format,
        pack_strategy="patch",
        next_patch_seq=next_seq + len(new_entries),
        deleted_files=sorted((set(previous.deleted_files) - set(added) - set(modified)) | set(deleted)),
    )
    merged.compute_bloat_stats(patch_count_threshold=config.bloat_warn_patch_count, shadowed_bytes_threshold=config.bloat_warn_shadowed_bytes, ratio_threshold=config.bloat_warn_ratio)
    if merged.bloat_stats.get("compact_recommended"):
        warnings.extend(merged.bloat_stats.get("reasons", []))
    rebuilt_ids = {entry.id for entry in new_entries}
    return PackPlan(merged, rebuilt_ids, _manifest_responses(merged, rebuilt_ids), _manifest_siblings(merged, rebuilt_ids), _physical_deletions(previous, merged), added, modified, deleted, "patch", None, sensitive, warnings, False)


def _compact(project: str, current: dict[str, SourceFile], previous: PakManifest, config: PackConfig, warnings: list[str]) -> PackPlan:
    effective = previous.effective_files()
    added = sorted(set(current) - set(effective))
    deleted = sorted(set(effective) - set(current))
    modified = sorted(rel for rel in set(current) & set(effective) if not _records_equal(_record(current[rel]), effective[rel]))
    base_entries = [entry for entry in previous.paks if entry.role == "base"]
    owner = {rel: entry.id for entry in base_entries for rel in entry.files}
    unit_owner: dict[str, str] = {}
    for entry in base_entries:
        for rel in entry.files:
            key = _asset_unit_key(rel)
            if key is not None:
                unit_owner[key] = entry.id
    patch_touched = {rel for entry in previous.paks if entry.role == "patch" for rel in entry.files}
    restored = [rel for rel in current if rel in previous.deleted_files]
    affected_ids = {owner[rel] for rel in (modified + deleted + restored + sorted(patch_touched)) if rel in owner}
    for rel in current:
        key = _asset_unit_key(rel)
        if key in unit_owner and rel not in owner:
            affected_ids.add(unit_owner[key])

    has_io_containers = config.pack_mode == "io" and (
        bool(previous.global_artifacts)
        or any(entry.is_container for entry in previous.paks)
        or any(_asset_unit_key(rel) is not None for rel in current)
    )
    if has_io_containers:
        # 自动修复历史清单中残留的缺 .utoc 纯 .pak 分包（如受 BUG-009 影响的旧 Release）
        for entry in base_entries:
            if not entry.is_container:
                affected_ids.add(entry.id)

    limit = _limit(config)
    rebuilt: set[str] = set()
    base_result: list[PakEntry] = []
    assigned: set[str] = set()
    deferred_companions: list[tuple[str, list[SourceFile], bool]] = []
    next_number = max(
        (int(entry.id.rsplit("Part", 1)[1]) for entry in base_entries if "-Windows_Part" in entry.id and entry.id.rsplit("Part", 1)[1].isdigit()),
        default=-1,
    ) + 1

    def _chunk_units(unit_list: list[tuple[str, list[SourceFile], bool]]) -> list[list[SourceFile]]:
        chunks: list[list[SourceFile]] = []
        chunk: list[SourceFile] = []
        chunk_size = 0
        for _, unit_files, _ in unit_list:
            unit_size = sum(source.size for source in unit_files)
            if any(source.size > FAT32_MAX_SIZE for source in unit_files) or unit_size > FAT32_MAX_SIZE:
                raise PackError("资产包单元超过 FAT32 4GB 上限", "ERR_FILE_TOO_LARGE", [source.rel for source in unit_files])
            if unit_size > limit and config.split_size_mb > 0:
                warnings.append(f"单元 {unit_files[0].rel} 超过分包上限，单独成包")
            if chunk and config.split_size_mb > 0 and chunk_size + unit_size > limit:
                chunks.append(chunk)
                chunk = []
                chunk_size = 0
            chunk.extend(unit_files)
            chunk_size += unit_size
        if chunk:
            chunks.append(chunk)
        return chunks

    def append_rebuilt(old_entry: PakEntry, files: list[SourceFile]) -> None:
        nonlocal next_number
        units = _units(files, config.pack_mode, warnings)
        if not units:
            return
        if has_io_containers:
            container_units = [unit for unit in units if unit[2]]
            companion_units = [unit for unit in units if not unit[2]]
            if not container_units:
                # 原包不含任何容器资产（如旧裸 .pak 或容器资产已删空），将伴生文件转入待分配池
                deferred_companions.extend(companion_units)
                return
            chunks = _chunk_units(container_units)
            rebuilt_entries: list[PakEntry] = []
            for index, chunk_files in enumerate(chunks):
                if index == 0:
                    entry, _ = _entry(project, 0, chunk_files, config.pack_mode, "base", 0, forced_id=old_entry.id, created_at=now_utc())
                else:
                    entry, _ = _entry(project, next_number, chunk_files, config.pack_mode, "base", 0, created_at=now_utc())
                    next_number += 1
                base_result.append(entry)
                rebuilt_entries.append(entry)
                rebuilt.add(entry.id)
                assigned.update(source.rel for source in chunk_files)
            for unit in companion_units:
                unit_files = unit[1]
                unit_size = sum(source.size for source in unit_files)
                if any(source.size > FAT32_MAX_SIZE for source in unit_files) or unit_size > FAT32_MAX_SIZE:
                    raise PackError("资产包单元超过 FAT32 4GB 上限", "ERR_FILE_TOO_LARGE", [source.rel for source in unit_files])
                fitting = [
                    entry
                    for entry in rebuilt_entries
                    if (config.split_size_mb == 0 or entry.total_size + unit_size <= limit)
                    and entry.total_size + unit_size <= FAT32_MAX_SIZE
                ]
                if fitting:
                    target = min(fitting, key=lambda entry: (-(limit - entry.total_size), entry.id.lower()))
                    target.files.update({source.rel: _record(source) for source in unit_files})
                    assigned.update(source.rel for source in unit_files)
                else:
                    deferred_companions.append(unit)
            return

        chunks = _chunk_units(units)
        for index, chunk_files in enumerate(chunks):
            if index == 0:
                entry, _ = _entry(project, 0, chunk_files, config.pack_mode, "base", 0, forced_id=old_entry.id, created_at=now_utc())
            else:
                entry, _ = _entry(project, next_number, chunk_files, config.pack_mode, "base", 0, created_at=now_utc())
                next_number += 1
            base_result.append(entry)
            rebuilt.add(entry.id)
            assigned.update(source.rel for source in chunk_files)

    for old_entry in base_entries:
        if old_entry.id not in affected_ids:
            kept = PakEntry(old_entry.id, list(old_entry.artifacts), dict(old_entry.files), "base", 0, old_entry.created_at)
            base_result.append(kept)
            assigned.update(kept.files)
            continue
        rels = set(old_entry.files)
        rels.update(rel for rel in current if unit_owner.get(_asset_unit_key(rel)) == old_entry.id and _asset_unit_key(rel) is not None)
        append_rebuilt(old_entry, [current[rel] for rel in sorted(rels) if rel in current])

    deferred_rels = {source.rel for _, unit_files, _ in deferred_companions for source in unit_files}
    new_rels = [rel for rel in current if rel not in assigned and rel not in deferred_rels]
    units = _units((current[rel] for rel in new_rels), config.pack_mode, warnings)
    if has_io_containers:
        new_container_units = [unit for unit in units if unit[2]]
        new_companion_units = [unit for unit in units if not unit[2]]
        for _, files, _ in new_container_units:
            unit_size = sum(source.size for source in files)
            if any(source.size > FAT32_MAX_SIZE for source in files) or unit_size > FAT32_MAX_SIZE:
                raise PackError("资产包单元超过 FAT32 4GB 上限", "ERR_FILE_TOO_LARGE", [source.rel for source in files])
            if unit_size > limit and config.split_size_mb > 0:
                warnings.append(f"单元 {files[0].rel} 超过分包上限，单独成包")
            candidates = sorted((entry for entry in base_result if entry.id in rebuilt and entry.is_container), key=lambda entry: limit - entry.total_size, reverse=True)
            candidates += sorted((entry for entry in base_result if entry.id not in rebuilt and entry.is_container), key=lambda entry: limit - entry.total_size, reverse=True)
            target = next((entry for entry in candidates if (config.split_size_mb == 0 or entry.total_size + unit_size <= limit) and entry.total_size + unit_size <= FAT32_MAX_SIZE), None)
            if target is None:
                target, _ = _entry(project, next_number, files, config.pack_mode, "base", 0, created_at=now_utc())
                next_number += 1
                base_result.append(target)
            else:
                target.files.update({source.rel: _record(source) for source in files})
            rebuilt.add(target.id)
            assigned.update(source.rel for source in files)

        all_companions = sorted(deferred_companions + new_companion_units, key=lambda item: item[0].lower())
        if all_companions:
            if any(entry.is_container for entry in base_result):
                touched = _attach_companions_to_containers(
                    base_result,
                    all_companions,
                    limit,
                    config.split_size_mb,
                    preferred_ids=rebuilt,
                    warnings=warnings,
                )
                rebuilt.update(touched)
                assigned.update(source.rel for _, unit_files, _ in all_companions for source in unit_files)
            else:
                # 极端边界：本次 compact 删除了全部容器资产，项目已无任何 IoStore 容器
                packed_entries, _ = _pack_units(project, all_companions, config, role="base", start_number=next_number, warnings=warnings)
                for entry in packed_entries:
                    base_result.append(entry)
                    rebuilt.add(entry.id)
                    assigned.update(entry.files)
    else:
        for _, files, _ in units:
            unit_size = sum(source.size for source in files)
            if any(source.size > FAT32_MAX_SIZE for source in files) or unit_size > FAT32_MAX_SIZE:
                raise PackError("资产包单元超过 FAT32 4GB 上限", "ERR_FILE_TOO_LARGE", [source.rel for source in files])
            if unit_size > limit and config.split_size_mb > 0:
                warnings.append(f"单元 {files[0].rel} 超过分包上限，单独成包")
            asset_unit = any(_asset_unit_key(source.rel) is not None for source in files)
            candidates = sorted((entry for entry in base_result if entry.id in rebuilt), key=lambda entry: limit - entry.total_size, reverse=True)
            candidates += sorted((entry for entry in base_result if entry.id not in rebuilt), key=lambda entry: limit - entry.total_size, reverse=True)
            target = next((entry for entry in candidates if (not asset_unit or entry.is_container or config.pack_mode == "pak") and (config.split_size_mb == 0 or entry.total_size + unit_size <= limit)), None)
            if target is None:
                target, _ = _entry(project, next_number, files, config.pack_mode, "base", 0, created_at=now_utc())
                next_number += 1
                base_result.append(target)
            else:
                target.files.update({source.rel: _record(source) for source in files})
            rebuilt.add(target.id)
            assigned.update(source.rel for source in files)

    base_result.sort(key=lambda entry: entry.id.lower())
    merged_global = list(previous.global_artifacts)
    if config.pack_mode == "io":
        if any(entry.is_container for entry in base_result):
            if not merged_global:
                merged_global = [f"{project}/Content/Paks/global.utoc", f"{project}/Content/Paks/global.ucas"]
        else:
            merged_global = []
    merged = PakManifest(mode=config.pack_mode, split_size_mb=config.split_size_mb, paks=base_result, global_artifacts=merged_global, io_response_version=IO_RESPONSE_VERSION, io_compression_format=config.io_compression_format, pack_strategy="compact", next_patch_seq=1, deleted_files=[])
    merged.compute_bloat_stats(patch_count_threshold=config.bloat_warn_patch_count, shadowed_bytes_threshold=config.bloat_warn_shadowed_bytes, ratio_threshold=config.bloat_warn_ratio)
    return PackPlan(merged, rebuilt, _manifest_responses(merged, rebuilt), _manifest_siblings(merged, rebuilt), _physical_deletions(previous, merged), added, modified, deleted, "compact", None, [], warnings, False)


def plan_pack(project_name=None, sources=None, prev=None, config: PackConfig | None = None, **kwargs) -> PackPlan:
    """规划 full/patch/compact。

    允许使用 ``previous_manifest``、``current_sources`` 等常见关键字别名，方便
    发布端逐步接入而不改变清单契约。
    """
    if not isinstance(project_name, str):
        positional_sources = project_name
        project_name = kwargs.pop("project", kwargs.pop("project_name", "Project"))
        if sources is None:
            sources = positional_sources
    sources = sources if sources is not None else kwargs.pop("current_sources", [])
    prev = prev if prev is not None else kwargs.pop("previous_manifest", None)
    config = config or kwargs.pop("pack_config", None) or PackConfig(
        pack_mode=kwargs.pop("mode", "io"),
        strategy=kwargs.pop("strategy", "patch"),
        split_size_mb=kwargs.pop("split_size_mb", 256),
        io_compression_format=kwargs.pop("io_compression_format", "Zlib"),
        allow_shadowed_deletes=kwargs.pop("allow_shadowed_deletes", False),
    )
    raw_global_artifacts = kwargs.pop("global_artifacts", None)
    global_artifacts = None if raw_global_artifacts is None else [str(item) for item in raw_global_artifacts]
    if isinstance(prev, dict):
        prev = PakManifest.from_dict(prev)
    current = _source_map(sources)
    warnings: list[str] = []
    strategy = config.strategy
    downgrade_reason = None
    if strategy in {"patch", "compact"} and (prev is None or prev.schema != MANIFEST_SCHEMA):
        downgrade_reason = "缺少有效历史 PakManifest"
        strategy = "full"
    elif strategy in {"patch", "compact"} and (prev.mode != config.pack_mode or prev.split_size_mb != config.split_size_mb or (config.pack_mode == "io" and prev.io_response_version != IO_RESPONSE_VERSION)):
        downgrade_reason = "mode、split_size_mb 或 io_response_version 发生变化"
        strategy = "full"
    if strategy == "full":
        manifest, responses, rebuilt = _full(project_name, current, config, warnings, global_artifacts)
        added: list[str] = []
        modified: list[str] = []
        deleted: list[str] = []
        if prev is not None:
            old = prev.effective_files()
            added = sorted(set(current) - set(old))
            deleted = sorted(set(old) - set(current))
            modified = sorted(rel for rel in set(current) & set(old) if not _records_equal(_record(current[rel]), old[rel]))
        return PackPlan(manifest, rebuilt, responses, _manifest_siblings(manifest), _physical_deletions(prev, manifest), added, modified, deleted, "full", downgrade_reason, [], warnings, False)
    if strategy == "patch":
        plan = _patch(project_name, current, prev, config, warnings)
    else:
        plan = _compact(project_name, current, prev, config, warnings)
    plan.downgrade_reason = downgrade_reason
    return plan


__all__ = ["PackPlan", "plan_pack"]
