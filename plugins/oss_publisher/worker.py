"""UUL QProcess 后台入口：stdin 单请求，stdout UTF-8 JSONL。"""
from concurrent.futures import CancelledError
from dataclasses import fields
from datetime import datetime, timezone
import json
import hashlib
import os
from pathlib import Path
import signal
import sys
import threading

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from plugins.oss_publisher.core import contract as c
from plugins.oss_publisher.core.diff import diff_manifests, format_diff_summary, load_pak_manifest_details
from plugins.oss_publisher.core.options import ScanOptions
from plugins.oss_publisher.core.publisher import PublishConfig, publish_release
from plugins.oss_publisher.core.scanner import scan_dir
from plugins.oss_publisher.core.storage import FSStore
from plugins.oss_publisher.core.verify import verify_remote
from plugins.oss_publisher.core.remote_ops import (
    execute_remote_delete, execute_remote_prune, plan_remote_delete, plan_remote_prune,
)
from plugins.oss_publisher.packer import PackError, PackRequest, resolve_baseline_version, run_pack_pipeline
from plugins.oss_publisher.packer.cooker import (
    BuildRequest, CookRequest, StageRequest,
    clean_cooked_dir, inspect_cooked_dir, run_build_editor, run_cook, run_stage,
)
from plugins.oss_publisher.slimming.operations import (
    run_slim_check_svn,
    run_slim_cleanup_svn,
    run_slim_execute,
    run_slim_restore,
    run_slim_scan,
)

SECRET_NAMES = ('OSS_ACCESS_KEY_ID', 'OSS_ACCESS_KEY_SECRET', 'OSS_SECURITY_TOKEN',
                'DOGECLOUD_ACCESS_KEY', 'DOGECLOUD_SECRET_KEY')


def secret_values(params):
    values = [os.environ.get(name, '') for name in SECRET_NAMES]
    if isinstance(params, dict):
        values.extend(params.get(name, '') for name in (
            'access_key_id', 'access_key_secret', 'security_token', 'dogecloud_access_key',
            'dogecloud_secret_key', 'access_key', 'secret_key',
        ))
    return sorted({s for s in values if isinstance(s, str) and s}, key=len, reverse=True)


def redact(value, secrets):
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, '[REDACTED]')
        return value
    if isinstance(value, dict):
        return {redact(k, secrets): redact(v, secrets) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v, secrets) for v in value]
    return value


class EventWriter:
    def __init__(self, params=None, log_file=None):
        self.secrets = secret_values(params)
        self._lock = threading.RLock()
        self._log = None
        self.log_file = Path(log_file) if log_file else None
        self.log_dir = self.log_file.parent if self.log_file else None
        if self.log_file:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            self._log = self.log_file.open('a', encoding='utf-8', newline='\n')

    def __call__(self, event):
        with self._lock:
            event = redact({'ts': c.format_utc_rfc3339(datetime.now(timezone.utc)), **event}, self.secrets)
            line = json.dumps(event, ensure_ascii=False, allow_nan=False)
            print(line, flush=True)
            if self._log:
                self._log.write(line + '\n')
                self._log.flush()

    def close(self):
        if self._log:
            self._log.close()


def _resolve_operation_log_file(params, emit, filename: str) -> str | None:
    """优先使用显式 params['log_file']，其次落盘到当前 UUL 任务日志目录（与 worker.log 同目录）。"""
    explicit = params.get('log_file')
    if explicit:
        return str(explicit)
    log_dir = getattr(emit, 'log_dir', None)
    if log_dir:
        return str(Path(log_dir) / filename)
    return None


def resolve_storage_targets(params) -> tuple[bool, bool]:
    """解析 (enable_local_store, enable_cloud_store)，兼容旧版仅传 local_store 的调用方式。"""
    has_local_flag = 'enable_local_store' in params and params['enable_local_store'] is not None
    has_cloud_flag = 'enable_cloud_store' in params and params['enable_cloud_store'] is not None
    local_dir = str(params.get('local_store') or params.get('local_store_dir') or '').strip()
    if not has_local_flag and not has_cloud_flag:
        if local_dir:
            return True, False
        return False, True
    enable_local = bool(params.get('enable_local_store')) if has_local_flag else bool(local_dir)
    enable_cloud = bool(params.get('enable_cloud_store')) if has_cloud_flag else (not enable_local)
    return enable_local, enable_cloud


def make_cloud_store(params):
    provider = params.get('storage_provider') or os.environ.get('STORAGE_PROVIDER') or 'dogecloud'
    if not isinstance(provider, str):
        raise ValueError('存储服务商必须为字符串')
    provider = provider.strip().lower()
    if provider == 'dogecloud':
        from plugins.oss_publisher.core.dogecloud_store import DogeCloudConfig, DogeCloudStore
        return DogeCloudStore(DogeCloudConfig(
            bucket=params.get('bucket') or os.environ.get('DOGECLOUD_BUCKET') or os.environ.get('OSS_BUCKET', ''),
            prefix=params.get('prefix', ''),
            access_key=os.environ.get('DOGECLOUD_ACCESS_KEY') or params.get('dogecloud_access_key', ''),
            secret_key=os.environ.get('DOGECLOUD_SECRET_KEY') or params.get('dogecloud_secret_key', ''),
            api_base=params.get('dogecloud_api_base') or os.environ.get('DOGECLOUD_API_BASE') or 'https://api.dogecloud.com',
        ))
    if provider != 'aliyun_oss':
        raise ValueError(f'不支持的存储服务商: {provider}')
    from plugins.oss_publisher.core.oss_store import OSSConfig, OSSStore
    config = OSSConfig(**{name: params.get(name, os.environ.get(env, '')) for name, env in
        (('endpoint', 'OSS_ENDPOINT'), ('region', 'OSS_REGION'), ('bucket', 'OSS_BUCKET'))},
        **{name: os.environ.get(env) or params.get(name, '') for name, env in
        (('access_key_id', 'OSS_ACCESS_KEY_ID'), ('access_key_secret', 'OSS_ACCESS_KEY_SECRET'), ('security_token', 'OSS_SECURITY_TOKEN'))})
    return OSSStore(config)


def make_stores(params):
    enable_local, enable_cloud = resolve_storage_targets(params)
    if not enable_local and not enable_cloud:
        raise ValueError('请至少启用本地存储或云端存储')
    stores = []
    if enable_local:
        local_dir = str(params.get('local_store') or params.get('local_store_dir') or '').strip()
        if not local_dir:
            raise ValueError('已启用本地存储，但未填写本地存储目录')
        stores.append(('local', FSStore(local_dir)))
    if enable_cloud:
        stores.append(('cloud', make_cloud_store(params)))
    return stores


def make_store(params):
    stores = make_stores(params)
    for name, store in stores:
        if name == 'cloud':
            return store
    return stores[0][1]


def _publish_to_stores(params, config, emit, cancel_event):
    stores = make_stores(params)
    if len(stores) == 1:
        target_name, store = stores[0]
        res = publish_release(store, config, emit, cancel_event).to_dict()
        res['targets'] = [target_name]
        res['target_results'] = {target_name: dict(res)}
        return res

    target_labels = {'local': '本地存储', 'cloud': '云端存储'}
    target_results = {}
    for idx, (target_name, store) in enumerate(stores, start=1):
        label = target_labels.get(target_name, target_name)
        emit({'event': 'phase', 'phase': f'publish_{target_name}', 'message': f'[{idx}/{len(stores)}] 正在发布到{label}…'})
        try:
            res = publish_release(store, config, emit, cancel_event).to_dict()
        except Exception as exc:
            completed = [target_labels.get(k, k) for k in target_results]
            prefix = f'（已完成：{", ".join(completed)}）' if completed else ''
            raise type(exc)(f'{label}发布失败{prefix}：{exc}') from exc
        target_results[target_name] = res
        emit({'event': 'log', 'level': 'INFO', 'message': f'[{idx}/{len(stores)}] {label}发布完成（上传 {res.get("uploaded_objects", 0)} 个对象，复用 {res.get("reused_objects", 0)} 个对象）'})

    primary = dict(target_results.get('cloud') or next(iter(target_results.values())))
    primary['targets'] = [name for name, _ in stores]
    primary['target_results'] = target_results
    return primary


def _verify_stores(params, channel, version, emit, cancel_event):
    stores = make_stores(params)
    prefix = params.get('prefix', '')
    concurrency = params.get('concurrency', 4)
    if len(stores) == 1:
        target_name, store = stores[0]
        res = verify_remote(store, channel, version, emit, prefix=prefix, concurrency=concurrency, cancel_event=cancel_event).to_dict()
        res['targets'] = [target_name]
        res['target_results'] = {target_name: dict(res)}
        return res

    target_labels = {'local': '本地存储', 'cloud': '云端存储'}
    target_results = {}
    all_ok = True
    for idx, (target_name, store) in enumerate(stores, start=1):
        label = target_labels.get(target_name, target_name)
        emit({'event': 'phase', 'phase': f'verify_{target_name}', 'message': f'[{idx}/{len(stores)}] 正在核验{label}…'})
        res = verify_remote(store, channel, version, emit, prefix=prefix, concurrency=concurrency, cancel_event=cancel_event).to_dict()
        target_results[target_name] = res
        all_ok = all_ok and bool(res.get('ok', True))
    primary = dict(target_results.get('cloud') or next(iter(target_results.values())))
    primary['ok'] = all_ok
    primary['targets'] = [name for name, _ in stores]
    primary['target_results'] = target_results
    return primary


def _normal_params(params):
    if not isinstance(params, dict):
        raise ValueError('params 必须是 JSON 对象')
    values = dict(params)
    for source, dest in (('dir', 'release_dir'), ('root_dir', 'release_dir'), ('project', 'project_name'), ('notes', 'release_notes'), ('exclude', 'exclude_globs')):
        if source in values:
            if dest in values:
                raise ValueError(f'不能同时指定 {source} 和 {dest}')
            values[dest] = values.pop(source)
    for name in ('dry_run', 'skip_latest', 'force', 'include_readme', 'markdown', 'follow_symlinks',
                 'allow_shadowed_deletes', 'force_full_hash', 'verify_after_publish',
                 'enable_local_store', 'enable_cloud_store', 'baseline_probe_done', 'include_cloud'):
        if name in values and type(values[name]) is not bool:
            raise ValueError(f'{name} 必须是布尔值')
    for name in ('workers', 'concurrency', 'max_attempts', 'split_size_mb'):
        if name in values and type(values[name]) is not int:
            raise ValueError(f'{name} 必须是整数')
    for name in ('exclude_globs', 'preserved_user_dirs'):
        if name in values and (type(values[name]) is not list or any(type(x) is not str for x in values[name])):
            raise ValueError(f'{name} 必须是字符串数组')
    if 'shader_formats' in values and values['shader_formats'] is not None:
        raw_fmts = values['shader_formats']
        if isinstance(raw_fmts, str):
            values['shader_formats'] = [part.strip().upper() for part in raw_fmts.split(',') if part.strip()]
        elif type(raw_fmts) is not list or any(type(x) is not str for x in raw_fmts):
            raise ValueError('shader_formats 必须是字符串数组或逗号分隔字符串')
    values.setdefault('prefix', os.environ.get('OSS_PREFIX', ''))
    values.setdefault('latest_cache_control', os.environ.get('OSS_LATEST_CACHE_CONTROL', c.CACHE_CONTROL_LATEST_DEFAULT))
    values.setdefault('cdn_base_url', os.environ.get('DOGECLOUD_CDN_BASE_URL') or os.environ.get('OSS_CDN_BASE_URL', ''))
    if type(values.get('cdn_base_url')) is not str:
        raise ValueError('cdn_base_url 必须是字符串')
    return values


def _scan(params, emit, cancel_event):
    allowed = {f.name for f in fields(ScanOptions)} - {'on_progress', 'cancel_event'}
    opts = {k: v for k, v in params.items() if k in allowed}
    if opts.get('workers', 0) < 0 or opts.get('workers', 0) > 64:
        raise ValueError('扫描线程数必须为 0 到 64')
    emit({'event': 'phase', 'phase': 'scan', 'message': '正在校验并扫描 Release 目录'})

    def progress(p):
        emit({'event': 'progress', 'phase': p.phase, 'completed': p.completed_files, 'total': p.total_files,
              'bytes_done': p.hashed_bytes, 'bytes_total': p.total_bytes, 'speed_bps': 0, 'current_item': p.current_path})
    return scan_dir(params['release_dir'], ScanOptions(**opts, on_progress=progress, cancel_event=cancel_event))


def execute(operation, params, emit, cancel_event):
    params = _normal_params(params)
    if operation == 'pack-and-publish':
        operation = 'pack_and_publish'
    elif operation == 'pack_dry_run':
        operation = 'pack'
        params = {**params, 'dry_run': True}
    if operation == 'resolve_baseline_version':
        probe = resolve_baseline_version(
            params,
            include_cloud=bool(params.get('include_cloud', True)),
        )
        data = probe.to_dict()
        data['first_pack_message'] = probe.format_first_pack_message(
            str(params.get('project_name') or params.get('prefix') or '')
        )
        return data
    if operation in ('pack', 'pack_and_publish'):
        for name in ('project_root',):
            if not params.get(name):
                raise PackError(f'缺少参数: {name}', 'ERR_INVALID_ARGS')
        explicit_version = str(params.get('version') or '').strip()
        if not explicit_version and not params.get('baseline_probe_done') and not str(params.get('baseline_version') or '').strip():
            probe = resolve_baseline_version(
                params,
                include_cloud=bool(params.get('include_cloud', True)),
            )
            if probe.version:
                params = {
                    **params,
                    'baseline_version': probe.version,
                    'baseline_version_source': probe.source,
                }
                emit({
                    'event': 'log',
                    'level': 'INFO',
                    'message': f'[版本号基线] 命中{probe.source_label}：当前版本 {probe.version}',
                })
            else:
                emit({
                    'event': 'log',
                    'level': 'INFO',
                    'message': '[版本号基线] 本地存储、云端 OSS 与本地 Release 均未找到历史版本，判定为第一次打包（默认 1.00）',
                })
        elif not explicit_version and str(params.get('baseline_version') or '').strip():
            source_map = {'local_store': '本地存储', 'cloud_store': '云端 OSS', 'local_release': '本地 Release'}
            src_label = source_map.get(str(params.get('baseline_version_source') or ''), str(params.get('baseline_version_source') or '外部探测'))
            emit({
                'event': 'log',
                'level': 'INFO',
                'message': f'[版本号基线] 使用已探测基准版本 {params["baseline_version"]}（来源：{src_label}）',
            })
        pack_keys = {
            'project_root', 'release_dir', 'build_dir', 'cooked_dir', 'engine_dir', 'unrealpak',
            'project_name', 'pack_mode', 'strategy', 'split_size_mb', 'io_compression_format',
            'allow_shadowed_deletes', 'force_full_hash', 'dry_run', 'cook_index_path',
            'bloat_warn_patch_count', 'bloat_warn_shadowed_bytes', 'bloat_warn_ratio',
            'version', 'baseline_version', 'baseline_version_source',
        }
        request = PackRequest(**{k: params[k] for k in pack_keys if k in params})
        packed = run_pack_pipeline(request, emit=emit, cancel_event=cancel_event).to_dict()
        if operation == 'pack':
            return packed
        if request.dry_run:
            return {'pack': packed, 'publish': None}
        allowed = {f.name for f in fields(PublishConfig)}
        publish_params = {k: v for k, v in params.items() if k in allowed}
        publish_params.setdefault('release_dir', packed.get('release_dir', str(request.release_dir or '')))
        if not publish_params.get('version'):
            publish_params['version'] = packed.get('version', '')
        published = _publish_to_stores(params, PublishConfig(**publish_params), emit, cancel_event)
        result = {'pack': packed, 'publish': published}
        if params.get('verify_after_publish'):
            verify_channel = None if params.get('skip_latest') else params.get('channel', 'stable')
            verify_version = params.get('version') if params.get('skip_latest') else None
            verified = _verify_stores(params, verify_channel, verify_version, emit, cancel_event)
            result['verify'] = verified
        return result
    if operation == 'scan':
        manifest = _scan(params, emit, cancel_event)
        if params.get('out'):
            Path(params['out']).write_bytes(c.marshal_canonical_json(manifest))
        return manifest.to_dict()
    if operation == 'diff':
        def load(name):
            value = params[name]
            if name == 'old' and value == 'remote_latest':
                from plugins.oss_publisher.core.options import check_cancel
                from plugins.oss_publisher.core.publisher import PublishError
                check_cancel(cancel_event)
                emit({'event': 'phase', 'phase': 'diff', 'message': '正在读取远端最新清单'})
                store = make_store(params)
                channel = params.get('channel', 'stable')
                latest_raw = store.get_bytes(c.join_prefix(params['prefix'], c.latest_key_for_channel(channel)))
                latest = c.LatestInfo.from_dict(c.load_json(latest_raw))
                if latest.channel != channel:
                    raise PublishError('渠道入口不一致', 'ERR_INTEGRITY')
                check_cancel(cancel_event)
                raw = store.get_bytes(c.join_prefix(params['prefix'], latest.manifest_key))
                if len(raw) != latest.manifest_size or hashlib.sha256(raw).hexdigest() != latest.manifest_sha256:
                    raise PublishError('远端清单 SHA-256 或大小不一致', 'ERR_INTEGRITY')
                manifest = c.Manifest.from_dict(c.load_json(raw))
                c.validate_manifest_matches_latest(manifest, latest)
                return manifest, {}
            if isinstance(value, dict):
                return c.Manifest.from_dict(value), {}
            path = Path(value)
            if path.is_dir():
                options = {**params, 'release_dir': path, 'version': params.get(name + '_version', name)}
                return _scan(options, emit, cancel_event), load_pak_manifest_details(path)
            return c.Manifest.from_dict(c.load_json(path.read_bytes())), {}
        old_manifest, old_pak_details = load('old')
        new_manifest, new_pak_details = load('new')
        summary = diff_manifests(
            old_manifest,
            new_manifest,
            old_pak_details=old_pak_details,
            new_pak_details=new_pak_details,
        )
        report = format_diff_summary(summary, params.get('markdown', False))
        if params.get('out'):
            Path(params['out']).write_text(report, encoding='utf-8')
        return {**summary.to_dict(), 'report': report}
    if operation in ('publish', 'upload_local'):
        allowed = {f.name for f in fields(PublishConfig)}
        if operation == 'upload_local':
            if not params.get('enable_cloud_store') or not params.get('local_store'):
                raise ValueError('补传需要本地存储目录和云端目标')
            params['release_dir'] = params['local_store']
        config = PublishConfig(**{k: v for k, v in params.items() if k in allowed})
        if operation == 'upload_local':
            return publish_release(make_cloud_store(params), config, emit, cancel_event,
                                   local_source=FSStore(params['local_store'])).to_dict()
        return _publish_to_stores(params, config, emit, cancel_event)
    if operation == 'build_editor':
        if not params.get('project_root'):
            raise PackError('缺少参数: project_root', 'ERR_INVALID_ARGS')
        request = BuildRequest(
            project_root=params['project_root'],
            engine_dir=params.get('engine_dir', ''),
            platform=params.get('platform', 'Win64'),
            configuration=params.get('configuration', 'Development'),
            target=params.get('target', ''),
            msvc_version=params.get('msvc_version', ''),
            log_file=_resolve_operation_log_file(params, emit, 'build_editor.log'),
        )
        return run_build_editor(request, emit=emit, cancel_event=cancel_event).to_dict()
    if operation == 'cook':
        required = ('project_root',)
        for name in required:
            if not params.get(name):
                raise PackError(f'缺少参数: {name}', 'ERR_INVALID_ARGS')
        request = CookRequest(
            project_root=params['project_root'], engine_dir=params.get('engine_dir', ''),
            build_dir=params.get('build_dir') or None,
            cook_config=params.get('cook_config', 'Shipping'), pack_mode=params.get('pack_mode', 'io'),
            strategy=params.get('strategy', 'patch'), iterate=params.get('iterate'),
            platform=params.get('platform', 'Win64'),
            shader_formats=params.get('shader_formats'),
            log_file=_resolve_operation_log_file(params, emit, 'cook.log'),
            clean_cooked_before_full_cook=bool(params.get('clean_cooked_before_full_cook', True)),
            refresh_ufs_manifest=bool(params.get('refresh_ufs_manifest', True)),
            recook_after_cold_ddc=bool(params.get('recook_after_cold_ddc', True)),
        )
        return run_cook(request, emit=emit, cancel_event=cancel_event).to_dict()
    if operation == 'stage':
        if not params.get('project_root'):
            raise PackError('缺少参数: project_root', 'ERR_INVALID_ARGS')
        request = StageRequest(
            project_root=params['project_root'],
            engine_dir=params.get('engine_dir', ''),
            build_dir=params.get('build_dir') or None,
            cook_config=params.get('cook_config', 'Shipping'),
            platform=params.get('platform', 'Win64'),
            skip_cook=params.get('skip_cook'),
            shader_formats=params.get('shader_formats'),
            log_file=_resolve_operation_log_file(params, emit, 'stage.log'),
            clean_cooked_before_full_cook=bool(params.get('clean_cooked_before_full_cook', True)),
            prune_orphan_cooked_after_stage=bool(params.get('prune_orphan_cooked_after_stage', True)),
            recook_after_cold_ddc=bool(params.get('recook_after_cold_ddc', True)),
        )
        return run_stage(request, emit=emit, cancel_event=cancel_event).to_dict()
    if operation == 'inspect_cooked':
        if not params.get('project_root'):
            raise PackError('缺少参数: project_root', 'ERR_INVALID_ARGS')
        return inspect_cooked_dir(
            params['project_root'],
            platform=params.get('platform', 'Win64'),
            cancel_event=cancel_event,
        ).to_dict()
    if operation == 'clean_cooked':
        if not params.get('project_root'):
            raise PackError('缺少参数: project_root', 'ERR_INVALID_ARGS')
        return clean_cooked_dir(
            params['project_root'],
            platform=params.get('platform', 'Win64'),
            all_platforms=bool(params.get('all_platforms', False)),
            dry_run=bool(params.get('dry_run', False)),
            clear_cook_index=bool(params.get('clear_cook_index', True)),
            emit=emit,
            cancel_event=cancel_event,
        ).to_dict()
    if operation == 'verify':
        return _verify_stores(params, params.get('channel'), params.get('version'), emit, cancel_event)
    if operation == 'remote_delete_plan':
        return plan_remote_delete(make_store(params), params.get('project_prefix') or params.get('prefix', ''),
                                  cancel_event=cancel_event).to_dict()
    if operation == 'remote_delete_execute':
        return execute_remote_delete(make_store(params), params.get('project_prefix') or params.get('prefix', ''),
                                     batch_size=params.get('batch_size', 500), on_event=emit,
                                     cancel_event=cancel_event).to_dict()
    if operation == 'remote_prune_plan':
        return plan_remote_prune(make_store(params), params.get('project_prefix') or params.get('prefix', ''),
                                 cancel_event=cancel_event).to_dict()
    if operation == 'remote_prune_execute':
        return execute_remote_prune(make_store(params), params.get('project_prefix') or params.get('prefix', ''),
                                    batch_size=params.get('batch_size', 500), on_event=emit,
                                    cancel_event=cancel_event).to_dict()
    if operation == 'slim_scan':
        return run_slim_scan(params, emit, cancel_event)
    if operation == 'slim_check_svn':
        return run_slim_check_svn(params, emit, cancel_event)
    if operation == 'slim_cleanup_svn':
        return run_slim_cleanup_svn(params, emit, cancel_event)
    if operation == 'slim_execute':
        return run_slim_execute(params, emit, cancel_event)
    if operation == 'slim_restore':
        return run_slim_restore(params, emit, cancel_event)
    raise ValueError('operation 必须为 scan、diff、publish、verify、pack、pack_dry_run、pack_and_publish、build_editor、cook、stage 或 slim_*')


def error_event(exc):
    if isinstance(exc, PackError):
        event = {'event': 'error', 'code': exc.code, 'message': str(exc)}
        if exc.details is not None:
            event['details'] = exc.details
        status = 130 if exc.code == 'ERR_CANCELLED' else 2 if exc.code == 'ERR_INVALID_ARGS' else 1
        return event, status
    if isinstance(exc, CancelledError):
        return {'event': 'error', 'code': 'ERR_CANCELLED', 'message': '操作已取消'}, 130
    code = getattr(exc, 'code', None) or ('ERR_INVALID_ARGS' if isinstance(exc, (ValueError, TypeError, KeyError)) else 'ERR_STORAGE')
    event = {'event': 'error', 'code': code, 'message': str(exc)}
    if getattr(exc, 'details', None) is not None:
        event['details'] = exc.details
    return event, 2 if code == 'ERR_INVALID_ARGS' else 1


def watch_cancel_file(path, cancel_event, stop_event):
    """GUI-only cooperative cancellation; the JSON request format is unchanged."""
    while not stop_event.is_set():
        try:
            if path.exists():
                cancel_event.set()
                return
        except OSError:
            cancel_event.set()
            return
        stop_event.wait(0.05)


def main():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    cancel_event = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: cancel_event.set())
    writer = EventWriter()
    monitor_stop = threading.Event()
    monitor = None
    try:
        request = c.load_json(sys.stdin.read())
        params = request.get('params', {})
        # Install redaction before opening the requested log path, whose errors
        # may include a credential-shaped string supplied in the request.
        writer.secrets = secret_values(params)
        writer = EventWriter(params, request.get('log_file'))
        cancel_file = os.environ.get('RELEASETOOSS_CANCEL_FILE')
        if cancel_file:
            path = Path(cancel_file)
            # Catch a cancel click during process startup before doing any work.
            if path.exists():
                cancel_event.set()
            monitor = threading.Thread(target=watch_cancel_file, args=(path, cancel_event, monitor_stop), daemon=True)
            monitor.start()
        operation = request.get('operation')
        data = execute(operation, params, writer, cancel_event)
        ok = data.get('ok', True)
        writer({'event': 'result', 'operation': operation, 'ok': ok, 'data': data})
        return 0 if ok else 1
    except Exception as exc:
        event, status = error_event(exc)
        writer(event)
        return status
    finally:
        monitor_stop.set()
        if monitor is not None:
            monitor.join(timeout=0.2)
        writer.close()


if __name__ == '__main__':
    sys.exit(main())
