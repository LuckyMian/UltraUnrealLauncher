"""项目瘦身核心编排：扫描、SVN 只读安全门禁、安全删除、Cleanup 与双模式还原。"""

from __future__ import annotations

from concurrent.futures import CancelledError
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import threading
from typing import Callable

from .analyzer import analyze_project, is_subpath, measure_dir_bytes, resolve_release_dir, validate_safe_project_root
from .models import (
    ALL_CATEGORIES,
    CAT_PROJECT_CONTENT,
    CAT_RELEASE,
    CAT_SAVED,
    CAT_SVN_META,
    SlimError,
    SlimRecord,
    format_bytes,
    make_record_id,
    normalize_path_key,
)
from .store import SlimRecordStore
from .vcs_backend import SvnSlimBackend

BEIJING_TZ = timezone(timedelta(hours=8))


def _now_beijing_str() -> str:
    return datetime.now(BEIJING_TZ).strftime('%Y-%m-%d %H:%M:%S')


def _win_long_path(path: str | Path) -> str:
    raw = os.path.abspath(str(path))
    if os.name == 'nt' and len(raw) >= 240 and not raw.startswith('\\\\?\\'):
        if raw.startswith('\\\\'):
            return '\\\\?\\UNC\\' + raw[2:]
        return '\\\\?\\' + raw
    return raw


def _handle_remove_readonly(func, path, exc_info):
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except OSError:
        raise exc_info[1]


def safe_remove_path(
    target: Path,
    *,
    exclude_key: str = '',
    cancel_event: threading.Event | None = None,
) -> int:
    """安全删除文件或目录（自动解除 Windows 只读属性与支持长路径），返回释放字节数。"""
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError()
    target_key = normalize_path_key(target)
    if exclude_key and target_key == exclude_key:
        return 0
    if not target.exists() and not target.is_symlink():
        return 0

    if target.is_symlink() or target.is_file():
        size = 0
        try:
            if not target.is_symlink():
                size = target.stat().st_size
        except OSError:
            size = 0
        try:
            os.chmod(_win_long_path(target), stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
        os.unlink(_win_long_path(target))
        return size

    # 若 exclude_key 位于 target 内部，逐项删除其他子项以保留 exclude_key
    if exclude_key and exclude_key.startswith(target_key.rstrip(os.sep) + os.sep):
        freed = 0
        with os.scandir(_win_long_path(target)) as entries:
            for entry in entries:
                freed += safe_remove_path(Path(entry.path), exclude_key=exclude_key, cancel_event=cancel_event)
        return freed

    freed = measure_dir_bytes(target, cancel_event=cancel_event)
    shutil.rmtree(_win_long_path(target), onerror=_handle_remove_readonly)
    return freed




def _atomic_copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f'.{target.name}.{os.getpid()}.tmp')
    try:
        with source.open('rb') as src, temporary.open('wb') as dst:
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _backup_pak_manifest(manifest_file: Path, store: SlimRecordStore, record_id: str) -> tuple[Path, str]:
    backup = store.storage.parent / 'oss_slim_manifests' / record_id / 'PakManifest.json'
    _atomic_copy(manifest_file, backup)
    try:
        data = json.loads(manifest_file.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError):
        version = ''
    else:
        version = str(data.get('version', '') or '') if isinstance(data, dict) else ''
    return backup, version

def _make_store(params: dict) -> SlimRecordStore:
    return SlimRecordStore(params.get('records_path') or None)


def _make_backend(params: dict) -> SvnSlimBackend:
    return SvnSlimBackend(svn_exe=str(params.get('svn_exe') or ''))


def run_slim_scan(
    params: dict,
    emit: Callable[[dict], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict:
    root = validate_safe_project_root(params.get('project_root', ''))
    release_dir = str(params.get('release_dir') or '')
    if emit:
        emit({'event': 'log', 'level': 'info', 'message': f'开始扫描项目空间占用：{root}'})
    scan = analyze_project(root, release_dir, cancel_event=cancel_event)
    store = _make_store(params)
    existing_record = store.get_by_project_root(root)

    svn_info: dict[str, str] = {}
    if scan.has_svn_meta:
        try:
            backend = _make_backend(params)
            svn_info = backend.get_info(root, cancel_event=cancel_event)
        except SlimError as exc:
            if emit:
                emit({'event': 'log', 'level': 'warning', 'message': f'读取 SVN 信息提示：{exc}'})

    if emit:
        emit({'event': 'log', 'level': 'info', 'message': f'扫描完成，当前总计占用：{format_bytes(scan.total_bytes)}'})
    return {
        'ok': True,
        'scan': scan.to_dict(),
        'svn_info': svn_info,
        'record': existing_record.to_dict() if existing_record else None,
        'records': [r.to_dict() for r in store.records],
    }


def run_slim_check_svn(
    params: dict,
    emit: Callable[[dict], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict:
    root = validate_safe_project_root(params.get('project_root', ''))
    rel_dir = resolve_release_dir(root, str(params.get('release_dir') or ''))
    backend = _make_backend(params)
    if emit:
        emit({'event': 'log', 'level': 'info', 'message': f'正在检查 SVN 工作副本状态：{root}'})
    report = backend.check_status(root, rel_dir, emit=emit, cancel_event=cancel_event)

    store = _make_store(params)
    existing = store.get_by_project_root(root)
    if report.vcs_type == 'svn' and report.svn_url:
        project_name = str(params.get('project_name') or '').strip() or root.name
        store.upsert(
            SlimRecord(
                id=existing.id if existing else make_record_id(root),
                project_name=project_name,
                local_project_root=str(root),
                release_dir=str(rel_dir),
                preset_id=str(params.get('preset_id') or ''),
                vcs_type='svn',
                svn_url=report.svn_url,
                svn_repo_root=report.repo_root,
                release_svn_url=report.release_svn_url,
                last_revision=report.revision,
                manifest_backup_path=existing.manifest_backup_path if existing else '',
                last_manifest_version=existing.last_manifest_version if existing else '',
            )
        )

    if emit:
        if report.clean:
            emit({'event': 'log', 'level': 'info', 'message': 'SVN 状态检查通过：工作副本与 release 均干净。'})
        elif report.error:
            emit({'event': 'log', 'level': 'warning', 'message': report.error})
        else:
            emit({
                'event': 'log',
                'level': 'warning',
                'message': f'检测到 {len(report.dirty_items)} 项未提交/异常改动（其中 release 相关 {report.release_dirty_count} 项）。',
            })
    return {
        'ok': True,
        'report': report.to_dict(),
        'records': [r.to_dict() for r in store.records],
    }


def run_slim_cleanup_svn(
    params: dict,
    emit: Callable[[dict], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict:
    root = validate_safe_project_root(params.get('project_root', ''))
    vacuum = bool(params.get('vacuum_pristines', True))
    backend = _make_backend(params)
    if emit:
        emit({'event': 'log', 'level': 'info', 'message': f'开始清理 SVN 仓库（vacuum_pristines={vacuum}）：{root}'})
    res = backend.cleanup_repository(root, vacuum_pristines=vacuum, emit=emit, cancel_event=cancel_event)
    if emit:
        emit({
            'event': 'log',
            'level': 'info',
            'message': (
                f'SVN 仓库清理完成：{format_bytes(res["before_bytes"])} → {format_bytes(res["after_bytes"])}'
                f'（释放 {format_bytes(res["freed_bytes"])}）'
            ),
        })
    return {'ok': True, **res}


def run_slim_execute(
    params: dict,
    emit: Callable[[dict], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict:
    root = validate_safe_project_root(params.get('project_root', ''))
    rel_dir = resolve_release_dir(root, str(params.get('release_dir') or ''))
    raw_categories = params.get('categories') or []
    categories = [c for c in raw_categories if c in ALL_CATEGORIES]
    if not categories:
        raise SlimError('请至少勾选一个要瘦身的分类。', 'ERR_INVALID_ARGS')

    project_name = str(params.get('project_name') or '').strip() or root.name
    preset_id = str(params.get('preset_id') or '')

    store = _make_store(params)
    backend = _make_backend(params)
    existing = store.get_by_project_root(root)
    record_id = existing.id if existing else make_record_id(root)
    manifest_backup_path = existing.manifest_backup_path if existing else ''
    last_manifest_version = existing.last_manifest_version if existing else ''
    manifest_file = rel_dir / 'PakManifest.json'
    preserve_pak_manifest = bool(params.get('preserve_pak_manifest', True))
    needs_svn_guard = bool(set(categories) - {CAT_SAVED})

    report = None

    if needs_svn_guard:
        auto_pack = params.get('auto_pack_skip_svn_status') is True
        if emit:
            message = '自动打包步骤 11：跳过未提交检查，仅记录 SVN 还原信息。' if auto_pack else '正在执行瘦身前 SVN 安全预检…'
            emit({'event': 'log', 'level': 'info', 'message': message})
        if auto_pack:
            report = backend.read_restore_info(root, rel_dir, cancel_event=cancel_event)
        else:
            report = backend.check_status(root, rel_dir, emit=emit, cancel_event=cancel_event)
        if report.vcs_type == 'git':
            raise SlimError(report.error or '检测到 Git 仓库：Git 项目瘦身检查暂未实现，本期仅支持 SVN。', 'ERR_GIT_UNSUPPORTED')
        if report.vcs_type != 'svn':
            raise SlimError(
                '未检测到 SVN 仓库，禁止删除核心项目内容、release 或 .svn（避免无法还原）。',
                'ERR_NO_SVN',
            )
        if not auto_pack and not report.clean:
            raise SlimError(
                f'检测到 {len(report.dirty_items)} 项未提交改动（含 release {report.release_dirty_count} 项），已硬拦截瘦身操作。',
                'ERR_SVN_DIRTY',
                details=report.to_dict(),
            )

        # 强制前置落盘：删除前必须先将 SVN 仓库地址和本地路径持久化并回读校验
        if not report.svn_url:
            raise SlimError('未能获取到有效的 SVN 仓库地址，出于安全保护中止瘦身。', 'ERR_MISSING_SVN_URL')
        saved_rec = store.upsert(
            SlimRecord(
                id=make_record_id(root),
                project_name=project_name,
                local_project_root=str(root),
                release_dir=str(rel_dir),
                preset_id=preset_id,
                vcs_type='svn',
                svn_url=report.svn_url,
                svn_repo_root=report.repo_root,
                release_svn_url=report.release_svn_url,
                last_revision=report.revision,
                manifest_backup_path=manifest_backup_path,
                last_manifest_version=last_manifest_version,
            )
        )
        # 回读校验，确保磁盘上已安全记录
        verify_store = _make_store(params)
        verified = verify_store.get_by_project_root(root)
        if verified is None or not verified.svn_url:
            raise SlimError('瘦身还原元数据落盘校验失败，已中止删除操作。', 'ERR_STORE_VERIFY')
        if emit:
            emit({'event': 'log', 'level': 'info', 'message': f'已安全记录 SVN 还原信息：{saved_rec.svn_url}'})

    if CAT_RELEASE in categories and manifest_file.is_file():
        backup_path, last_manifest_version = _backup_pak_manifest(manifest_file, store, record_id)
        manifest_backup_path = str(backup_path)
        if emit:
            emit({'event': 'log', 'level': 'info', 'message': f'已原子备份 PakManifest.json（版本 {last_manifest_version or "未知"}）：{backup_path}'})
    # 重新扫描获取准确待删路径列表
    scan = analyze_project(root, str(rel_dir), cancel_event=cancel_event)
    cat_map = {c.id: c for c in scan.categories}
    rel_inside_root = is_subpath(rel_dir, root) and normalize_path_key(rel_dir) != normalize_path_key(root)
    exclude_release_key = normalize_path_key(rel_dir) if (rel_inside_root and CAT_RELEASE not in categories) else ''
    manifest_exclude_key = normalize_path_key(manifest_file) if (CAT_RELEASE in categories and preserve_pak_manifest and manifest_file.is_file()) else ''

    # 删除顺序：先删普通目录，最后删 .svn，保证中途出错时仍尽量保留 .svn
    delete_order = [CAT_SAVED, CAT_RELEASE, CAT_PROJECT_CONTENT, CAT_SVN_META]
    deleted_paths: list[str] = []
    total_freed = 0

    for cat_id in delete_order:
        if cat_id not in categories:
            continue
        item = cat_map.get(cat_id)
        if item is None or not item.paths:
            continue
        if emit:
            emit({'event': 'log', 'level': 'info', 'message': f'正在删除 [{item.label}]（预计 {format_bytes(item.size_bytes)}）…'})
        for raw_p in item.paths:
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError()
            p = Path(raw_p)
            freed = safe_remove_path(
                p,
                exclude_key=(manifest_exclude_key if cat_id == CAT_RELEASE else exclude_release_key if cat_id in (CAT_SAVED, CAT_PROJECT_CONTENT) else ''),
                cancel_event=cancel_event,
            )
            total_freed += freed
            deleted_paths.append(str(p))

    # 更新瘦身历史记录
    existing = store.get_by_project_root(root)
    updated_record = store.upsert(
        SlimRecord(
            id=existing.id if existing else make_record_id(root),
            project_name=project_name,
            local_project_root=str(root),
            release_dir=str(rel_dir),
            preset_id=preset_id or (existing.preset_id if existing else ''),
            vcs_type='svn' if (report and report.vcs_type == 'svn') else (existing.vcs_type if existing else scan.vcs_type),
            svn_url=(report.svn_url if report and report.svn_url else (existing.svn_url if existing else '')),
            svn_repo_root=(report.repo_root if report and report.repo_root else (existing.svn_repo_root if existing else '')),
            release_svn_url=(report.release_svn_url if report and report.release_svn_url else (existing.release_svn_url if existing else '')),
            last_revision=(report.revision if report and report.revision else (existing.last_revision if existing else '')),
            last_slim_at=_now_beijing_str(),
            last_deleted_categories=categories,
            last_freed_bytes=total_freed,
            manifest_backup_path=manifest_backup_path,
            last_manifest_version=last_manifest_version,
        )
    )

    if emit:
        emit({'event': 'log', 'level': 'info', 'message': f'项目瘦身完成！共释放空间：{format_bytes(total_freed)}'})
    return {
        'ok': True,
        'project_root': str(root),
        'deleted_categories': categories,
        'deleted_paths': deleted_paths,
        'freed_bytes': total_freed,
        'committed_before_slim': False,
        'record': updated_record.to_dict(),
        'records': [r.to_dict() for r in store.records],
    }


def run_slim_restore(
    params: dict,
    emit: Callable[[dict], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict:
    store = _make_store(params)
    record_id = str(params.get('record_id') or '').strip()
    record = store.get_by_id(record_id) if record_id else None

    raw_root = str(params.get('project_root') or '').strip() or (record.local_project_root if record else '')
    root = validate_safe_project_root(raw_root)
    if record is None:
        record = store.get_by_project_root(root)

    svn_url = str(params.get('svn_url') or '').strip() or (record.svn_url if record else '')
    release_svn_url = str(params.get('release_svn_url') or '').strip() or (record.release_svn_url if record else '')
    raw_release_dir = str(params.get('release_dir') or '').strip() or (record.release_dir if record else '')
    rel_dir = resolve_release_dir(root, raw_release_dir) if raw_release_dir else None

    # Checkout 前先内存备份可能残留的 release/PakManifest.json，避免被覆盖或丢失导致版本号重置为 1.00
    pre_manifest_bytes: bytes | None = None
    pre_manifest_target = (rel_dir / 'PakManifest.json') if rel_dir is not None else None
    if pre_manifest_target is not None and pre_manifest_target.is_file():
        try:
            pre_manifest_bytes = pre_manifest_target.read_bytes()
        except OSError:
            pre_manifest_bytes = None

    backend = _make_backend(params)

    # 双模式分流：有 .svn -> 若工作副本不完整（上次 checkout 中断）则 cleanup + update 续拉，否则仅本地 svn revert -R；无 .svn -> 重新 svn checkout
    if (root / '.svn').is_dir():
        has_incomplete = False
        try:
            has_incomplete = backend.has_incomplete_working_copy(root, cancel_event=cancel_event)
        except SlimError:
            has_incomplete = False
        if has_incomplete:
            if emit:
                emit({'event': 'log', 'level': 'warning', 'message': f'检测到本地 .svn 处于不完整（incomplete）状态（上次拉取中断），自动执行 cleanup + svn update 断点续拉：{root}'})
            result = backend.resume_incomplete_checkout(root, emit=emit, cancel_event=cancel_event)
        else:
            if emit:
                emit({'event': 'log', 'level': 'info', 'message': f'检测到本地 .svn，执行离线 svn revert -R 还原：{root}'})
            result = backend.restore_from_local_svn(root, emit=emit, cancel_event=cancel_event)
    else:
        if not svn_url:
            raise SlimError(
                '本地已不存在 .svn，且未找到该项目的 SVN 仓库地址记录，无法自动重新拉取。',
                'ERR_MISSING_SVN_URL',
            )
        if emit:
            emit({'event': 'log', 'level': 'info', 'message': f'本地无 .svn，将从 {svn_url} 重新 checkout 到 {root}'})
        result = backend.restore_via_checkout(
            svn_url,
            root,
            release_svn_url=release_svn_url,
            release_dir=rel_dir,
            emit=emit,
            cancel_event=cancel_event,
        )

    manifest_restored = False
    manifest_restore_message = ''
    if rel_dir is not None:
        target = rel_dir / 'PakManifest.json'
        if not target.exists():
            backup = Path(record.manifest_backup_path) if (record is not None and record.manifest_backup_path) else None
            if backup is not None and backup.is_file():
                _atomic_copy(backup, target)
                manifest_restored = True
                manifest_restore_message = f'已从备份恢复 PakManifest.json（版本 {record.last_manifest_version or "未知"}）：{target}'
                if emit:
                    emit({'event': 'log', 'level': 'info', 'message': manifest_restore_message})
            elif pre_manifest_bytes is not None:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(pre_manifest_bytes)
                manifest_restored = True
                manifest_restore_message = f'已保留原有 PakManifest.json：{target}'
                if emit:
                    emit({'event': 'log', 'level': 'info', 'message': manifest_restore_message})

    return {'ok': True, **result, 'manifest_restored': manifest_restored, 'manifest_restore_message': manifest_restore_message, 'records': [r.to_dict() for r in store.records]}
