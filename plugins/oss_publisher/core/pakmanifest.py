"""只读解析上游 schema=2 的 PakManifest；不导入上游 SVN/打包代码。"""
from dataclasses import dataclass, field
from pathlib import Path
import re
import stat
import os

from . import contract as c
from .options import ScanOptions, ScanValidationError, check_cancel


def fingerprint(info):
    # CPython 3.12 on Windows can report creation time for stat().st_ctime
    # and change time for fstat().st_ctime. Compare the explicit birth time
    # there; POSIX ctime still detects metadata/replacement changes.
    change_time = getattr(info, 'st_birthtime_ns', 0) if os.name == 'nt' else info.st_ctime_ns
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, change_time


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def safe_source(root: Path, rel: str, follow: bool = False) -> Path:
    """Validate each existing component, including Windows junctions."""
    c.validate_relative_path(rel)
    current = root
    for part in rel.split('/'):
        current = current / part
        info = current.lstat()
        if is_link(info):
            if not follow:
                raise ScanValidationError(f'不允许符号链接或目录联接: {rel}', 'ERR_UNSAFE_PATH', [rel])
            if not current.resolve().is_relative_to(root.resolve()):
                raise ScanValidationError(f'链接越出 Release 目录: {rel}', 'ERR_UNSAFE_PATH', [rel])
    return current.resolve() if follow else current


def read_metadata(root, rel, follow, snapshots):
    path = safe_source(root, rel, follow)
    before = path.stat()
    if not stat.S_ISREG(before.st_mode):
        raise ScanValidationError(f'元数据不是常规文件: {rel}')
    data = path.read_bytes()
    if fingerprint(before) != fingerprint(path.stat()) or len(data) != before.st_size:
        raise ScanValidationError(f'读取期间元数据发生变化: {rel}', 'ERR_SOURCE_CHANGED')
    snapshots[rel] = fingerprint(before)
    return data


@dataclass
class PakMetadata:
    project_name: str
    game_exe: str
    packaging: c.PackagingInfo
    path_to_pak: dict[str, str]
    snapshots: dict = field(default_factory=dict)
    pack_strategy: str = ""
    bloat_stats: dict = field(default_factory=dict)
    pak_roles: dict[str, str] = field(default_factory=dict)
    version: str = ""
    built_at: str = ""
    build_fingerprint: str = ""


def parse_pak_manifest(root_dir: Path | str, opts: ScanOptions) -> PakMetadata:
    root = Path(root_dir).absolute()
    snapshots = {}
    check_cancel(opts.cancel_event)
    try:
        raw = c.load_json(read_metadata(root, 'PakManifest.json', opts.follow_symlinks, snapshots))
    except FileNotFoundError as exc:
        raise ScanValidationError('Release 缺少 PakManifest.json', 'ERR_PAK_MANIFEST_MISSING') from exc
    except c.ContractValidationError as exc:
        raise ScanValidationError(f'PakManifest.json 无效: {exc}', 'ERR_PAK_MANIFEST_INVALID') from exc
    if type(raw.get('schema')) is not int or raw['schema'] != 2:
        raise ScanValidationError('仅支持 PakManifest schema=2', 'ERR_PAK_MANIFEST_INVALID')
    if raw.get('mode') not in ('pak', 'io') or type(raw.get('split_size_mb')) is not int:
        raise ScanValidationError('PakManifest 模式或分包大小错误', 'ERR_PAK_MANIFEST_INVALID')
    entries = raw.get('paks')
    globals_ = raw.get('global_artifacts', [])
    if type(entries) is not list or type(globals_) is not list:
        raise ScanValidationError('PakManifest 产物数组错误', 'ERR_PAK_MANIFEST_INVALID')
    project = opts.project_name
    root_exes = sorted(p for p in root.iterdir() if p.suffix.lower() == '.exe' and p.is_file())
    inferred = set()
    for entry in entries:
        if type(entry) is not dict or type(entry.get('id')) is not str or type(entry.get('artifacts')) is not list:
            raise ScanValidationError('PakManifest 分包结构错误', 'ERR_PAK_MANIFEST_INVALID')
        for artifact in entry['artifacts']:
            normalized = c.normalize_relative_path(artifact)
            parts = normalized.split('/')
            if len(parts) >= 4 and parts[1:3] == ['Content', 'Paks']:
                inferred.add(parts[0])
    if not project:
        if len(inferred) > 1 or len(root_exes) > 1:
            raise ScanValidationError('工程名不唯一，请显式指定 project_name', 'ERR_PROJECT_AMBIGUOUS')
        project = next(iter(inferred)) if inferred else root_exes[0].stem if len(root_exes) == 1 else ''
    c.manifest_key_for_version(project)  # project_name shares the version identifier grammar.
    if inferred and inferred != {project}:
        raise ScanValidationError('显式工程名与 PakManifest 产物不一致', 'ERR_PROJECT_MISMATCH')
    paks_dir = f'{project}/Content/Paks'
    disk_paks = safe_source(root, paks_dir, opts.follow_symlinks)
    if not disk_paks.is_dir():
        raise ScanValidationError('Content/Paks 不是目录')
    disk_files = {}
    for item in disk_paks.iterdir():
        check_cancel(opts.cancel_event)
        if item.suffix.lower() in ('.pak', '.utoc', '.ucas'):
            rel = f'{paks_dir}/{item.name}'
            path = safe_source(root, rel, opts.follow_symlinks)
            if not path.is_file():
                raise ScanValidationError(f'分包不是常规文件: {rel}')
            disk_files[item.name] = rel

    def normalize_artifacts(values):
        if type(values) is not list or not all(type(p) is str for p in values):
            raise ScanValidationError('artifacts 必须为路径数组')
        result = [c.normalize_relative_path(p) for p in values]
        if len(result) != len(set(result)):
            raise ScanValidationError('PakManifest 含重复产物')
        for rel in result:
            check_cancel(opts.cancel_event)
            try:
                path = safe_source(root, rel, opts.follow_symlinks)
            except FileNotFoundError as exc:
                raise ScanValidationError(f'缺少声明产物: {rel}', 'ERR_MISSING_ARTIFACT', [rel]) from exc
            if not path.is_file():
                raise ScanValidationError(f'声明产物不是文件: {rel}', 'ERR_MISSING_ARTIFACT', [rel])
        return result

    global_artifacts = normalize_artifacts(globals_)
    groups = []
    for entry in entries:
        artifacts = normalize_artifacts(entry['artifacts'])
        container = any(a.lower().endswith('.utoc') for a in artifacts)
        if raw['mode'] == 'io' and container:
            partition_re = re.compile(re.escape(entry['id']) + r'_s[0-9]+\.ucas\Z')
            artifacts += [rel for name, rel in disk_files.items() if partition_re.fullmatch(name) and rel not in artifacts]
        groups.append(c.PakGroup(entry['id'], container, sorted(artifacts)))
    if raw['mode'] == 'io':
        global_artifacts += [rel for name, rel in disk_files.items() if re.fullmatch(r'global_s[0-9]+\.ucas', name) and rel not in global_artifacts]
    owners = {}
    for pak_id, artifacts in [(c.GLOBAL_PAK_ID, global_artifacts), *((g.id, g.artifacts) for g in groups)]:
        for rel in artifacts:
            if rel in owners:
                raise ScanValidationError(f'产物重复归组: {rel}')
            owners[rel] = pak_id
    orphaned = sorted(set(disk_files.values()) - owners.keys())
    if orphaned:
        raise ScanValidationError('Content/Paks 存在孤立旧包，拒绝发布', 'ERR_ORPHAN_PAKS', orphaned)
    readme = {}
    if (root / 'README.md').exists():
        text = read_metadata(root, 'README.md', opts.follow_symlinks, snapshots).decode('utf-8-sig')
        match = re.search(r'<!-- HOTPACK_CONFIG_BEGIN -->(.*?)<!-- HOTPACK_CONFIG_END -->', text, re.S)
        if match:
            block = match.group(1).strip()
            if block.startswith('```json') and block.endswith('```'):
                block = block[7:-3].strip()
            readme = c.load_json(block)
    game_exe = readme.get('game_exe', f'{project}.exe')
    c.validate_relative_path(game_exe)
    compression = opts.io_compression_format or readme.get('io_compression_format', 'Zlib') if raw['mode'] == 'io' else ''
    packaging = c.PackagingInfo(raw['mode'], raw['split_size_mb'], compression,
        raw.get('io_response_version', 1) if raw['mode'] == 'io' else 0, len(groups), sorted(global_artifacts), sorted(groups, key=lambda g: g.id))
    packaging.validate()
    roles = {
        str(entry.get('id')): str(entry.get('role', 'base'))
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get('id'), str)
    }
    version = str(raw.get('version', '') or '')
    built_at = str(raw.get('built_at', '') or '')
    build_fingerprint = str(raw.get('build_fingerprint', '') or '')
    try:
        if version:
            c.manifest_key_for_version(version)
        if built_at:
            c._timestamp(built_at)
        if build_fingerprint:
            c._name(build_fingerprint, '构建指纹', c._HASH)
    except c.ContractValidationError as exc:
        raise ScanValidationError(f'PakManifest 元数据无效: {exc}', 'ERR_PAK_MANIFEST_INVALID') from exc
    return PakMetadata(
        project,
        game_exe,
        packaging,
        owners,
        snapshots,
        str(raw.get('pack_strategy', '') or ''),
        dict(raw.get('bloat_stats', {}) or {}),
        roles,
        version,
        built_at,
        build_fingerprint,
    )
