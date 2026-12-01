"""文件与分包差异报告；传输规模按变更文件的唯一内容哈希计算。"""
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from . import contract as c
from .options import ScanValidationError


def load_pak_manifest_details(release_dir: Path | str | None) -> dict[str, dict]:
    """从本地 Release 目录的 PakManifest.json 读取各分包的角色、产物与包内文件清单。"""
    if not release_dir:
        return {}
    root = Path(release_dir)
    if not root.is_dir():
        return {}
    target = root / 'PakManifest.json'
    if not target.is_file():
        return {}
    try:
        raw = json.loads(target.read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    mode = str(raw.get('mode') or '')
    result: dict[str, dict] = {}
    for pak in raw.get('paks') or []:
        if not isinstance(pak, dict) or not pak.get('id'):
            continue
        pak_id = str(pak['id'])
        artifacts = [str(a).replace('\\', '/') for a in (pak.get('artifacts') or []) if isinstance(a, str)]
        is_container = any(a.lower().endswith('.utoc') for a in artifacts) or mode == 'io'
        files_map = pak.get('files')
        files: list[dict] = []
        if isinstance(files_map, dict):
            for rel, rec in sorted(files_map.items(), key=lambda pair: str(pair[0]).lower()):
                size = int(rec.get('size', 0) or 0) if isinstance(rec, dict) else 0
                files.append({'path': str(rel).replace('\\', '/'), 'size': size})
        elif isinstance(files_map, list):
            for item in files_map:
                if isinstance(item, dict) and item.get('path'):
                    files.append({
                        'path': str(item['path']).replace('\\', '/'),
                        'size': int(item.get('size', 0) or 0),
                    })
            files.sort(key=lambda item: item['path'].lower())
        result[pak_id] = {
            'id': pak_id,
            'role': str(pak.get('role') or ''),
            'is_container': is_container,
            'artifacts': sorted(artifacts),
            'files': files,
            'has_inner_files': bool(files),
        }
    return result


@dataclass
class DiffSummary:
    project_name: str
    old_version: str
    new_version: str
    old_pack_mode: str
    new_pack_mode: str
    old_total_files: int
    old_total_bytes: int
    new_total_files: int
    new_total_bytes: int
    added_files: list[c.ManifestFile]
    modified_files: list[c.ManifestFile]
    removed_files: list[c.ManifestFile]
    unchanged_files: list[c.ManifestFile]
    delta_download_bytes: int
    delta_ratio: float
    largest_changed_file: c.ManifestFile | None
    changed_pak_ids: list[str]
    removed_pak_ids: list[str]
    delta_bytes_by_category: dict[str, int]
    added_pak_ids: list[str] = field(default_factory=list)
    modified_pak_ids: list[str] = field(default_factory=list)
    pak_details: dict[str, dict] = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)


def diff_manifests(
    old_manifest: c.Manifest,
    new_manifest: c.Manifest,
    *,
    old_pak_details: dict[str, dict] | None = None,
    new_pak_details: dict[str, dict] | None = None,
) -> DiffSummary:
    old_manifest.validate()
    new_manifest.validate()
    if old_manifest.project_name != new_manifest.project_name:
        raise ScanValidationError('不能对比不同工程', 'ERR_PROJECT_MISMATCH')
    old = {f.path: f for f in old_manifest.files}
    new = {f.path: f for f in new_manifest.files}
    added = [new[p] for p in sorted(new.keys() - old.keys())]
    removed = [old[p] for p in sorted(old.keys() - new.keys())]
    modified, unchanged = [], []
    for path in sorted(old.keys() & new.keys()):
        (unchanged if (old[path].sha256, old[path].size) == (new[path].sha256, new[path].size) else modified).append(new[path])
    changed = sorted(added + modified, key=lambda f: f.path)
    seen, by_category = set(), {}
    for f in changed:
        if f.sha256 not in seen:
            by_category[f.category] = by_category.get(f.category, 0) + f.size
            seen.add(f.sha256)
    delta = sum(by_category.values())
    old_ids = {f.pak_id for f in old.values() if f.pak_id}
    new_ids = {f.pak_id for f in new.values() if f.pak_id}
    added_pak_ids = sorted(new_ids - old_ids)
    removed_pak_ids = sorted(old_ids - new_ids)
    changed_ids_set = {f.pak_id for f in changed if f.pak_id}
    # 同一分包若既有旧产物被删除又保留了部分产物，也归入修改分包
    removed_in_kept = {f.pak_id for f in removed if f.pak_id and f.pak_id in new_ids}
    modified_pak_ids = sorted((changed_ids_set | removed_in_kept) & old_ids & new_ids)
    changed_pak_ids = sorted(set(added_pak_ids) | set(modified_pak_ids))

    old_meta = old_pak_details or {}
    new_meta = new_pak_details or {}
    pak_details: dict[str, dict] = {}
    for pak_id, status in (
        [(pid, 'added') for pid in added_pak_ids]
        + [(pid, 'modified') for pid in modified_pak_ids]
        + [(pid, 'removed') for pid in removed_pak_ids]
    ):
        source_manifest = old_manifest if status == 'removed' else new_manifest
        source_meta = old_meta.get(pak_id) if status == 'removed' else new_meta.get(pak_id)
        pak_artifacts = sorted(
            [f for f in source_manifest.files if f.pak_id == pak_id],
            key=lambda f: f.path.lower(),
        )
        artifact_paths = [f.path for f in pak_artifacts]
        artifact_total_bytes = sum(f.size for f in pak_artifacts)
        delta_bytes = sum(f.size for f in changed if f.pak_id == pak_id) if status != 'removed' else 0
        if source_meta and source_meta.get('files'):
            files = list(source_meta['files'])
            has_inner_files = True
            role = str(source_meta.get('role') or '')
            is_container = bool(source_meta.get('is_container'))
            if not artifact_paths:
                artifact_paths = list(source_meta.get('artifacts') or [])
        else:
            files = [{'path': f.path, 'size': f.size} for f in pak_artifacts]
            has_inner_files = False
            role = str(source_meta.get('role') or '') if source_meta else ''
            is_container = any(p.lower().endswith('.utoc') for p in artifact_paths)
        pak_details[pak_id] = {
            'id': pak_id,
            'status': status,
            'role': role,
            'is_container': is_container,
            'artifacts': artifact_paths,
            'artifact_bytes': artifact_total_bytes,
            'delta_bytes': delta_bytes,
            'file_count': len(files),
            'has_inner_files': has_inner_files,
            'files': files,
        }

    return DiffSummary(
        new_manifest.project_name,
        old_manifest.version,
        new_manifest.version,
        old_manifest.packaging.pack_mode,
        new_manifest.packaging.pack_mode,
        old_manifest.total_files,
        old_manifest.total_size,
        new_manifest.total_files,
        new_manifest.total_size,
        added,
        modified,
        removed,
        unchanged,
        delta,
        delta / new_manifest.total_size if new_manifest.total_size else 0.0,
        max(changed, key=lambda f: f.size) if changed else None,
        changed_pak_ids,
        removed_pak_ids,
        dict(sorted(by_category.items())),
        added_pak_ids,
        modified_pak_ids,
        pak_details,
    )


def _format_size(size: int) -> str:
    value = float(max(0, int(size)))
    for unit in ('B', 'KiB', 'MiB', 'GiB'):
        if value < 1024.0 or unit == 'GiB':
            return f'{int(value)} B' if unit == 'B' else f'{value:.1f} {unit}'
        value /= 1024.0
    return f'{int(size)} B'


def format_diff_summary(summary: DiffSummary, markdown: bool = False, max_inner_files: int = 80) -> str:
    largest = summary.largest_changed_file
    added_paks = summary.added_pak_ids
    modified_paks = summary.modified_pak_ids
    lines = [
        f'{summary.project_name}: {summary.old_version} → {summary.new_version}',
        f'打包模式: {summary.old_pack_mode} → {summary.new_pack_mode}',
        f'文件: {summary.old_total_files} → {summary.new_total_files}；体积: {summary.old_total_bytes} → {summary.new_total_bytes} 字节',
        f'新增 {len(summary.added_files)} / 修改 {len(summary.modified_files)} / 删除 {len(summary.removed_files)} / 不变 {len(summary.unchanged_files)}',
        f'增量下载: {summary.delta_download_bytes} 字节 ({summary.delta_ratio:.2%})',
        f'最大变更: {largest.path + " (" + str(largest.size) + " 字节)" if largest else "无"}',
        f'新增分包 ({len(added_paks)}): {", ".join(added_paks) or "无"}',
        f'修改分包 ({len(modified_paks)}): {", ".join(modified_paks) or "无"}',
        f'移除分包 ({len(summary.removed_pak_ids)}): {", ".join(summary.removed_pak_ids) or "无"}',
    ]
    lines.extend(f'{category}: {size} 字节' for category, size in summary.delta_bytes_by_category.items())
    if markdown:
        lines[0] = '# ' + lines[0]
        ordered_paks = (
            [(pid, '新增') for pid in added_paks]
            + [(pid, '修改') for pid in modified_paks]
            + [(pid, '移除') for pid in summary.removed_pak_ids]
        )
        if ordered_paks and summary.pak_details:
            lines.extend(['', '## 分包明细'])
            for pid, label in ordered_paks:
                detail = summary.pak_details.get(pid)
                if not detail:
                    continue
                files = detail.get('files') or []
                has_inner = bool(detail.get('has_inner_files'))
                role = detail.get('role')
                role_text = f' · {role}' if role else ''
                kind_note = '包内文件' if has_inner else '产物文件（未提供 PakManifest.json）'
                lines.append(
                    f'\n### [{label}] {pid}{role_text}（{kind_note} {len(files)} 个，体积 {_format_size(detail.get("artifact_bytes", 0))}）'
                )
                for item in files[:max_inner_files]:
                    lines.append(f'- `{item["path"]}` ({_format_size(item.get("size", 0))})')
                if len(files) > max_inner_files:
                    lines.append(f'- … 其余 {len(files) - max_inner_files} 个文件（双击该分包行可查看全部）')
        lines.extend(['', '## 物理产物变更', '', '| 类型 | 路径 | 字节 |', '| --- | --- | --- |'])
        for kind, files in [('新增', summary.added_files), ('修改', summary.modified_files), ('删除', summary.removed_files)]:
            lines.extend(f'| {kind} | {f.path} | {f.size} |' for f in files)
    return '\n'.join(lines) + '\n'
