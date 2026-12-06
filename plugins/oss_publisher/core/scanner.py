"""只读目录发现与分块哈希；扫描期间变化的源文件不会生成清单。"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import fnmatch
import hashlib
import os
from pathlib import Path
import tempfile
import stat
import threading

from . import contract as c
from .options import EXCLUDED_DIRS, EXCLUDED_FILES, ScanOptions, ScanProgress, ScanValidationError, check_cancel
from . import pakmanifest as _pakmanifest
from .pakmanifest import parse_pak_manifest, safe_source, fingerprint, is_link

HASH_CHUNK_SIZE = 4 * 1024 * 1024


def scan_dir(root_dir: Path | str, opts: ScanOptions) -> c.Manifest:
    root = Path(root_dir).absolute()
    try:
        return _scan(root, opts)
    except c.ContractValidationError as exc:
        raise ScanValidationError(str(exc), 'ERR_INVALID_MANIFEST') from exc
    except OSError as exc:
        raise ScanValidationError(f'Release 文件访问失败: {exc}', 'ERR_SOURCE_IO') from exc


def _scan(root, opts):
    check_cancel(opts.cancel_event)
    if is_link(root.lstat()) and not opts.follow_symlinks:
        raise ScanValidationError('Release 根目录不能是符号链接或目录联接', 'ERR_UNSAFE_PATH')
    if not root.is_dir():
        raise ScanValidationError('Release 根目录不存在或不是目录')
    root = root.resolve()
    c.latest_key_for_channel(opts.channel)
    artifact_hashes = {}
    forced_remote_reused = set()
    virtual_missing = set()
    if opts.allow_remote_reused_artifacts:
        raw_manifest = c.load_json((root / "PakManifest.json").read_bytes())
        raw_hashes = raw_manifest.get("artifact_hashes", {})
        if isinstance(raw_hashes, dict):
            for raw_rel, value in raw_hashes.items():
                if not isinstance(value, dict):
                    continue
                try:
                    normalized = c.normalize_relative_path(str(raw_rel))
                except c.ContractValidationError:
                    continue
                artifact_hashes[normalized] = value
        raw_reused = raw_manifest.get("remote_reused_artifacts", [])
        if isinstance(raw_reused, list):
            for raw_rel in raw_reused:
                if not isinstance(raw_rel, str):
                    continue
                try:
                    forced_remote_reused.add(c.normalize_relative_path(raw_rel))
                except c.ContractValidationError:
                    continue
        declared = set()
        for raw_entry in (raw_manifest.get("paks", []) or []):
            if isinstance(raw_entry, dict):
                declared.update(str(item) for item in (raw_entry.get("artifacts", []) or []))
        declared.update(str(item) for item in (raw_manifest.get("global_artifacts", []) or []))
        for raw_rel in declared:
            try:
                normalized = c.normalize_relative_path(raw_rel)
            except c.ContractValidationError:
                continue
            if not (root / normalized).is_file():
                virtual_missing.add(normalized)
    if virtual_missing:
        with tempfile.TemporaryDirectory(prefix="oss-remote-artifacts-") as virtual_name:
            virtual_root = Path(virtual_name)
            original_safe_source = _pakmanifest.safe_source
            def virtual_safe_source(base, rel, follow=False):
                normalized = c.normalize_relative_path(rel)
                if normalized in virtual_missing:
                    placeholder = virtual_root / normalized.replace(chr(92), "_")
                    placeholder.parent.mkdir(parents=True, exist_ok=True)
                    placeholder.touch(exist_ok=True)
                    return placeholder
                return original_safe_source(base, rel, follow)
            _pakmanifest.safe_source = virtual_safe_source
            try:
                metadata = parse_pak_manifest(root, opts)
            finally:
                _pakmanifest.safe_source = original_safe_source
    else:
        metadata = parse_pak_manifest(root, opts)
    version = opts.version or metadata.version
    if not version:
        raise ScanValidationError('缺少 version，且 PakManifest.json 未提供版本号', 'ERR_VERSION_MISSING')
    c.manifest_key_for_version(version)
    preserved = sorted(set([f'{metadata.project_name}/Saved', *opts.preserved_user_dirs]))
    for p in preserved:
        c.validate_relative_path(p)
    created_at = opts.created_at or c.format_utc_rfc3339(datetime.now(timezone.utc))
    files = []
    discovered = set()
    directories = []

    def excluded(rel, directory):
        parts = rel.split('/')
        if any(part.lower() in EXCLUDED_DIRS for part in parts):
            return True
        if any(c.is_under_dir_prefix(rel, p) for p in preserved):
            return True
        if not directory and (parts[-1].lower() in EXCLUDED_FILES or parts[-1].lower() == f'{metadata.project_name}.uproject'.lower()):
            return True
        if rel == 'PakManifest.json' or (rel == 'README.md' and not opts.include_readme):
            return True
        return any(fnmatch.fnmatchcase(rel.lower(), pattern.replace('\\', '/').lower()) or fnmatch.fnmatchcase(parts[-1].lower(), pattern.lower()) for pattern in opts.exclude_globs)

    def discover(directory, rel_dir='', ancestors=frozenset()):
        check_cancel(opts.cancel_event)
        info = directory.stat()
        directories.append((directory, fingerprint(info)))
        identity = info.st_dev, info.st_ino
        if identity in ancestors:
            raise ScanValidationError('目录链接形成循环', 'ERR_UNSAFE_PATH')
        for entry in sorted(directory.iterdir(), key=lambda p: p.name):
            check_cancel(opts.cancel_event)
            rel = f'{rel_dir}/{entry.name}' if rel_dir else entry.name
            lst = entry.lstat()
            link = is_link(lst)
            # Excluded noise is never traversed, including excluded links.
            if excluded(rel, stat.S_ISDIR(lst.st_mode)):
                continue
            c.validate_relative_path(rel)
            actual = safe_source(root, rel, opts.follow_symlinks)
            info = actual.stat() if link else lst
            if stat.S_ISDIR(info.st_mode):
                discover(actual, rel, ancestors | {identity})
            elif stat.S_ISREG(info.st_mode):
                if info.st_size > c.FAT32_MAX_FILE_SIZE:
                    raise ScanValidationError(f'单文件超出 FAT32 上限: {rel}', 'ERR_FILE_TOO_LARGE', [rel])
                files.append((rel, actual, info))
                discovered.add(rel)
            else:
                raise ScanValidationError(f'不允许非常规文件: {rel}', 'ERR_UNSAFE_PATH')
    discover(root)
    declared_paks = set(metadata.path_to_pak)
    forced_reused_present = sorted((forced_remote_reused & declared_paks) & discovered) if opts.allow_remote_reused_artifacts else []
    if forced_reused_present:
        forced_set = set(forced_reused_present)
        files = [item for item in files if item[0] not in forced_set]
    missing_declared = sorted(declared_paks - discovered)
    remote_reused_targets = sorted(set(missing_declared) | set(forced_reused_present))
    remote_reused_records = []
    if remote_reused_targets:
        if missing_declared and not opts.allow_remote_reused_artifacts:
            raise ScanValidationError("排除规则移除了声明分包产物", "ERR_MISSING_ARTIFACT", missing_declared)
        invalid = []
        for rel in remote_reused_targets:
            value = artifact_hashes.get(rel)
            valid = (isinstance(value, dict) and type(value.get("size")) is int and value.get("size") >= 0 and isinstance(value.get("sha256"), str) and len(value.get("sha256")) == 64 and value.get("sha256") == value.get("sha256").lower() and all(ch in "0123456789abcdef" for ch in value.get("sha256")))
            if not valid:
                invalid.append(rel)
                continue
            remote_reused_records.append((rel, value["size"], value["sha256"], metadata.path_to_pak.get(rel, "")))
        if invalid:
            raise ScanValidationError("缺少声明产物且 PakManifest.artifact_hashes 无合法记录", "ERR_MISSING_ARTIFACT", invalid)
    total_bytes = sum(info.st_size for _, _, info in files) + sum(size for _, size, _, _ in remote_reused_records)
    lock = threading.Lock()
    abort = threading.Event()
    progress = {'completed': 0, 'bytes': 0}

    def emit(phase, current=''):
        if opts.on_progress:
            opts.on_progress(ScanProgress(phase, progress['completed'], len(files), progress['bytes'], total_bytes, current))
    emit('discover')

    def hash_one(item):
        rel, source, before = item
        digest = hashlib.sha256()
        count = 0
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        with os.fdopen(os.open(source, flags), 'rb') as stream:
            if fingerprint(os.fstat(stream.fileno())) != fingerprint(before):
                raise ScanValidationError(f'哈希前文件发生变化: {rel}', 'ERR_SOURCE_CHANGED')
            while True:
                check_cancel(opts.cancel_event)
                check_cancel(abort)
                block = stream.read(HASH_CHUNK_SIZE)
                if not block:
                    break
                digest.update(block)
                count += len(block)
                with lock:
                    progress['bytes'] += len(block)
                    emit('hash', rel)
            after = os.fstat(stream.fileno())
        if count != before.st_size or fingerprint(before) != fingerprint(after) or fingerprint(source.stat()) != fingerprint(before):
            raise ScanValidationError(f'哈希期间文件发生变化: {rel}', 'ERR_SOURCE_CHANGED', [rel])
        with lock:
            progress['completed'] += 1
            emit('hash', rel)
        category = _category(rel, metadata)
        sha = digest.hexdigest()
        return c.ManifestFile(rel, count, sha, c.object_key_for_sha256(sha), category, metadata.path_to_pak.get(rel, ''))

    workers = opts.workers if opts.workers > 0 else min(os.cpu_count() or 4, 8)
    results = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(hash_one, item) for item in files]
        try:
            for future in as_completed(futures):
                results.append(future.result())
        except BaseException:
            abort.set()
            for future in futures:
                future.cancel()
            raise
    check_cancel(opts.cancel_event)
    for rel, _, before in files:
        if fingerprint(safe_source(root, rel, opts.follow_symlinks).stat()) != fingerprint(before):
            raise ScanValidationError(f'扫描结束前源文件发生变化: {rel}', 'ERR_SOURCE_CHANGED', [rel])
    for directory, before in directories:
        if fingerprint(directory.stat()) != before:
            raise ScanValidationError('扫描期间目录内容发生变化', 'ERR_SOURCE_CHANGED')
    for rel, snapshot in metadata.snapshots.items():
        if fingerprint(safe_source(root, rel, opts.follow_symlinks).stat()) != snapshot:
            raise ScanValidationError(f'扫描期间元数据发生变化: {rel}', 'ERR_SOURCE_CHANGED')
    for rel, size, sha, pak_id in remote_reused_records:
        remote_file = c.ManifestFile(rel, size, sha, c.object_key_for_sha256(sha), _category(rel, metadata), pak_id)
        remote_file.remote_reused = True
        results.append(remote_file)
    results.sort(key=lambda f: f.path)
    manifest = c.Manifest(
        schema_version=c.CURRENT_SCHEMA_VERSION,
        project_name=metadata.project_name,
        version=version,
        channel=opts.channel,
        created_at=created_at,
        built_at=metadata.built_at,
        build_fingerprint=metadata.build_fingerprint,
        app=c.AppInfo(metadata.game_exe, metadata.project_name, f'{metadata.project_name}/Content/Paks', preserved),
        packaging=metadata.packaging,
        total_files=len(results),
        total_size=total_bytes,
        files=results,
    )
    manifest.validate()
    return manifest


def _category(path, metadata):
    lowered = path.lower()
    project = metadata.project_name.lower()
    if lowered == metadata.game_exe.lower() or (lowered.startswith(project + '/binaries/') and lowered.endswith(('.exe', '.dll'))):
        return c.CATEGORY_EXECUTABLE
    if lowered.startswith('engine/'):
        return c.CATEGORY_ENGINE
    if lowered.startswith(project + '/content/paks/'):
        if lowered.endswith('.pak'):
            return c.CATEGORY_PAK
        if lowered.endswith(('.ucas', '.utoc')):
            return c.CATEGORY_IOSTORE
    if lowered in ('manifest_nonufsfiles_win64.txt', 'manifest_ufsfiles_win64.txt', 'manifest_debugfiles_win64.txt'):
        return c.CATEGORY_UE_MANIFEST
    return c.CATEGORY_PROJECT_DATA
