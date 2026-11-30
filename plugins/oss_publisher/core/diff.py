"""文件与分包差异报告；传输规模按变更文件的唯一内容哈希计算。"""
from dataclasses import asdict, dataclass
from . import contract as c
from .options import ScanValidationError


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

    def to_dict(self):
        return asdict(self)


def diff_manifests(old_manifest: c.Manifest, new_manifest: c.Manifest) -> DiffSummary:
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
    return DiffSummary(new_manifest.project_name, old_manifest.version, new_manifest.version,
        old_manifest.packaging.pack_mode, new_manifest.packaging.pack_mode,
        old_manifest.total_files, old_manifest.total_size, new_manifest.total_files, new_manifest.total_size,
        added, modified, removed, unchanged, delta, delta / new_manifest.total_size if new_manifest.total_size else 0.0,
        max(changed, key=lambda f: f.size) if changed else None, sorted({f.pak_id for f in changed if f.pak_id}),
        sorted(old_ids - new_ids), dict(sorted(by_category.items())))


def format_diff_summary(summary: DiffSummary, markdown: bool = False) -> str:
    largest = summary.largest_changed_file
    lines = [f'{summary.project_name}: {summary.old_version} → {summary.new_version}',
        f'打包模式: {summary.old_pack_mode} → {summary.new_pack_mode}',
        f'文件: {summary.old_total_files} → {summary.new_total_files}；体积: {summary.old_total_bytes} → {summary.new_total_bytes} 字节',
        f'新增 {len(summary.added_files)} / 修改 {len(summary.modified_files)} / 删除 {len(summary.removed_files)} / 不变 {len(summary.unchanged_files)}',
        f'增量下载: {summary.delta_download_bytes} 字节 ({summary.delta_ratio:.2%})',
        f'最大变更: {largest.path + " (" + str(largest.size) + " 字节)" if largest else "无"}',
        f'变更分包: {", ".join(summary.changed_pak_ids) or "无"}',
        f'移除分包: {", ".join(summary.removed_pak_ids) or "无"}']
    lines.extend(f'{category}: {size} 字节' for category, size in summary.delta_bytes_by_category.items())
    if markdown:
        lines[0] = '# ' + lines[0]
        lines.extend(['', '| 类型 | 路径 | 字节 |', '| --- | --- | --- |'])
        for kind, files in [('新增', summary.added_files), ('修改', summary.modified_files), ('删除', summary.removed_files)]:
            lines.extend(f'| {kind} | {f.path} | {f.size} |' for f in files)
    return '\n'.join(lines) + '\n'
