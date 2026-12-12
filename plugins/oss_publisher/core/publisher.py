"""内容寻址上传；所有对象完成后才提交版本清单和渠道入口。"""
from collections import deque
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from urllib.parse import urlsplit

from . import contract as c
from .options import ScanOptions, ScanValidationError, check_cancel
from .pakmanifest import fingerprint, safe_source
from .scanner import scan_dir, HASH_CHUNK_SIZE
from .storage import FSStore, ObjectStore, PutOptions

# Implementation limits match the Go client's bounded metadata readers.
# They do not alter the shared JSON format or the content object size limit.
MAX_LATEST_BYTES = 1 << 20
MAX_MANIFEST_BYTES = 64 << 20


class PublishError(RuntimeError):
    def __init__(self, message, code='ERR_PUBLISH_FAILED', details=None):
        super().__init__(message)
        self.code, self.details = code, details


@dataclass
class PublishConfig:
    release_dir: Path | str
    version: str = ''
    project_name: str = ''
    prefix: str = ''
    channel: str = 'stable'
    release_notes: str = ''
    concurrency: int = 4
    dry_run: bool = False
    skip_latest: bool = False
    force: bool = False
    max_attempts: int = 3
    retry_base_delay: float = 0.25
    latest_cache_control: str = c.CACHE_CONTROL_LATEST_DEFAULT
    include_readme: bool = False
    exclude_globs: list[str] = field(default_factory=list)
    preserved_user_dirs: list[str] = field(default_factory=list)
    created_at: str = ''
    cdn_base_url: str = ''


@dataclass
class PublishResult:
    version: str
    dry_run: bool
    uploaded_objects: int
    reused_objects: int
    uploaded_bytes: int
    manifest_key: str
    latest_updated: bool
    manifest_sha256: str
    manifest_size: int
    changed_pak_ids: list[str]
    cdn_refresh_status: str = 'skipped'
    cdn_refresh_urls: list[str] = field(default_factory=list)
    cdn_refresh_task_id: str | int | None = None
    cdn_refresh_error: str = ''

    def to_dict(self):
        return asdict(self)


def retry_call(fn, config, cancel_event=None, abort_event=None, on_event=None):
    for attempt in range(config.max_attempts):
        check_cancel(cancel_event)
        check_cancel(abort_event)
        try:
            return fn()
        except (CancelledError, ScanValidationError, c.ContractValidationError, PublishError, ValueError):
            raise
        except Exception as exc:
            # Auth/config errors cannot be fixed by retrying the same request.
            status = getattr(exc, 'status_code', None)
            if status is not None and 400 <= status < 500 and status not in (408, 429):
                raise
            if attempt + 1 == config.max_attempts:
                raise
            if on_event:
                on_event({'event': 'log', 'level': 'WARNING', 'message': f'存储请求失败，准备第 {attempt + 2} 次尝试'})
            delay = config.retry_base_delay * 2**attempt
            deadline = time.monotonic() + delay
            while time.monotonic() < deadline:
                check_cancel(cancel_event)
                check_cancel(abort_event)
                time.sleep(min(0.05, max(0, deadline - time.monotonic())))


def parse_cdn_base_urls(value: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, str):
        raise ValueError('cdn_base_url 必须是字符串')
    raw_urls = [item for item in re.split(r'[,;\s]+', value.strip()) if item]
    clean_urls = []
    seen = set()
    for raw_url in raw_urls:
        url = raw_url.rstrip('/')
        if any(ch in url for ch in '?#\r\n'):
            raise ValueError('cdn_base_url 必须是不含查询参数或片段的 HTTP 或 HTTPS 地址')
        parts = urlsplit(url)
        try:
            valid = parts.scheme in ('http', 'https') and bool(parts.netloc) and bool(parts.hostname)
            parts.port
        except ValueError:
            valid = False
        if not valid:
            raise ValueError('cdn_base_url 必须是合法的 HTTP 或 HTTPS 地址')
        if url not in seen:
            seen.add(url)
            clean_urls.append(url)
    return clean_urls


def publish_release(store: ObjectStore, config: PublishConfig, on_event=None, cancel_event=None,
                    *, local_source: FSStore | None = None) -> PublishResult:
    def event(kind, **values):
        if on_event:
            on_event({'event': kind, **values})

    if type(config.concurrency) is not int or not 1 <= config.concurrency <= 64:
        raise ValueError('并发数必须为 1 到 64')
    if type(config.max_attempts) is not int or not 1 <= config.max_attempts <= 10 or not math.isfinite(config.retry_base_delay) or config.retry_base_delay < 0:
        raise ValueError('重试参数无效')
    if any(type(getattr(config, name)) is not bool for name in ('force', 'dry_run', 'skip_latest', 'include_readme')):
        raise ValueError('发布开关必须是布尔值')
    if not config.latest_cache_control or any(ch in config.latest_cache_control for ch in '\r\n'):
        raise ValueError('latest 缓存头无效')
    cdn_base_urls = parse_cdn_base_urls(config.cdn_base_url)
    root = local_source.root if local_source else Path(config.release_dir).absolute()
    if isinstance(store, FSStore) and store.root.is_relative_to(root.resolve()):
        raise ValueError('本地对象存储必须放在 Release 目录之外')
    actual = lambda key: c.join_prefix(config.prefix, key)
    check_cancel(cancel_event)

    def scan_progress(p):
        event('progress', phase=p.phase, completed=p.completed_files, total=p.total_files,
              bytes_done=p.hashed_bytes, bytes_total=p.total_bytes, speed_bps=0, current_item=p.current_path)

    if local_source:
        event('phase', phase='scan', message='正在读取本地版本清单')
        manifest_bytes = local_source.get_bytes(actual(c.manifest_key_for_version(config.version)))
        manifest = c.Manifest.from_dict(c.load_json(manifest_bytes))
        manifest.validate()
        if (manifest.version != config.version or manifest.channel != config.channel or
                (config.project_name and config.project_name != manifest.project_name)):
            raise ValueError('所选版本与本地清单的版本、工程或渠道不一致')
    else:
        event('phase', phase='scan', message='正在校验并扫描 Release 目录')
        manifest = scan_dir(root, ScanOptions(config.version, project_name=config.project_name, channel=config.channel,
            include_readme=config.include_readme, exclude_globs=config.exclude_globs,
            preserved_user_dirs=config.preserved_user_dirs, created_at=config.created_at, allow_remote_reused_artifacts=True,
            on_progress=scan_progress, cancel_event=cancel_event))
        manifest_bytes = c.marshal_canonical_json(manifest)
    config.version = manifest.version
    manifest_key = c.manifest_key_for_version(config.version)
    latest_key = c.latest_key_for_channel(config.channel)
    actual(manifest_key)  # Validate prefix before scanning.
    call = lambda fn: retry_call(fn, config, cancel_event, on_event=on_event)
    if call(lambda: store.head(actual(manifest_key))) is not None and not config.force:
        raise PublishError('版本号已发布，请使用新版本号或显式 force', 'ERR_VERSION_EXISTS', [manifest_key])

    unique = {}
    for file_record in reversed(manifest.files):
        existing = unique.get(file_record.sha256)
        if existing is None:
            unique[file_record.sha256] = file_record
        elif getattr(file_record, "remote_reused", False):
            existing.remote_reused = True
    event('phase', phase='deduplicate', message='正在检查远端可复用对象')
    pending, reused = [], 0
    with ThreadPoolExecutor(max_workers=config.concurrency) as pool:
        futures = {pool.submit(call, lambda f=f: store.head(actual(f.object_key))): f for f in unique.values()}
        for future in as_completed(futures):
            check_cancel(cancel_event)
            f, meta = futures[future], future.result()
            if not local_source and getattr(f, "remote_reused", False):
                if meta is None or meta.size != f.size:
                    raise PublishError(f"远端复用产物缺失或大小不一致: {f.path}", "ERR_MISSING_ARTIFACT", [f.path, f.size, getattr(meta, "size", None)])
                reused += 1
            elif meta is not None and meta.size == f.size:
                reused += 1
            else:
                pending.append(f)
    pending.sort(key=lambda f: f.path)
    if len(manifest_bytes) > MAX_MANIFEST_BYTES:
        raise ValueError('manifest.json 超过客户端 64 MiB 读取上限，请减少分发文件数量')
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    latest = c.LatestInfo(schema_version=c.CURRENT_SCHEMA_VERSION, project_name=manifest.project_name,
        version=manifest.version, channel=manifest.channel, pack_mode=manifest.packaging.pack_mode,
        game_exe=manifest.app.game_exe, manifest_key=manifest_key, manifest_sha256=manifest_sha,
        manifest_size=len(manifest_bytes), published_at=c.format_utc_rfc3339(datetime.now(timezone.utc)),
        release_notes=config.release_notes)
    c.validate_manifest_matches_latest(manifest, latest)
    latest_bytes = c.marshal_canonical_json(latest)
    if not config.skip_latest and len(latest_bytes) > MAX_LATEST_BYTES:
        raise ValueError('latest.json 超过客户端 1 MiB 读取上限，请缩短发布说明')
    result = PublishResult(config.version, config.dry_run, len(pending), reused, sum(f.size for f in pending),
        manifest_key, False, manifest_sha, len(manifest_bytes), sorted({f.pak_id for f in pending if f.pak_id}))
    event('log', level='INFO', message=f'复用对象 {reused} 个，拟上传 {len(pending)} 个，共 {result.uploaded_bytes} 字节')
    if config.dry_run:
        return result

    event('phase', phase='upload', message='正在上传内容对象')
    abort = threading.Event()
    lock = threading.Lock()
    completed = 0
    progress = {f.sha256: 0 for f in pending}
    window = deque([(time.monotonic(), 0)])

    def emit_progress(f, increment=0, done=False):
        nonlocal completed
        check_cancel(cancel_event)
        check_cancel(abort)
        with lock:
            progress[f.sha256] = min(f.size, progress[f.sha256] + max(0, increment))
            if done:
                progress[f.sha256] = f.size
                completed += 1
            now, total = time.monotonic(), sum(progress.values())
            window.append((now, total))
            while len(window) > 2 and window[1][0] < now - 3:
                window.popleft()
            elapsed = now - window[0][0]
            event('progress', phase='upload', completed=completed, total=len(pending), bytes_done=total,
                bytes_total=result.uploaded_bytes, speed_bps=max(0, (total - window[0][1]) / elapsed) if elapsed else 0,
                current_item=f.path)

    def upload(f):
        check_cancel(cancel_event)
        check_cancel(abort)
        # Stage a verified, private snapshot. An upstream rebuild during network
        # upload cannot silently place new bytes under an old content hash.
        source = safe_source(root.resolve(), actual(f.object_key) if local_source else f.path)
        before = source.stat()
        digest, size = hashlib.sha256(), 0
        with tempfile.TemporaryDirectory(prefix='releasetooss-upload-') as staging:
            staged = Path(staging) / 'object'
            flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
            with os.fdopen(os.open(source, flags), 'rb') as inp, staged.open('wb') as out:
                if fingerprint(os.fstat(inp.fileno())) != fingerprint(before):
                    raise PublishError('上传前源文件已变化', 'ERR_SOURCE_CHANGED', [f.path])
                while block := inp.read(HASH_CHUNK_SIZE):
                    check_cancel(cancel_event)
                    check_cancel(abort)
                    digest.update(block)
                    size += len(block)
                    out.write(block)
                if fingerprint(os.fstat(inp.fileno())) != fingerprint(before):
                    raise PublishError('复制期间源文件已变化', 'ERR_SOURCE_CHANGED', [f.path])
            if size != f.size or digest.hexdigest() != f.sha256 or fingerprint(source.stat()) != fingerprint(before):
                raise PublishError('源文件与扫描清单不一致，请重新扫描', 'ERR_SOURCE_CHANGED', [f.path])

            def put():
                with lock:
                    progress[f.sha256] = 0
                store.put_file(actual(f.object_key), staged,
                    PutOptions(c.CONTENT_TYPE_BINARY, c.CACHE_CONTROL_IMMUTABLE, f.size),
                    lambda n: emit_progress(f, n))
            retry_call(put, config, cancel_event, abort, on_event)
        emit_progress(f, done=True)

    with ThreadPoolExecutor(max_workers=config.concurrency) as pool:
        futures = [pool.submit(upload, f) for f in pending]
        try:
            for future in as_completed(futures):
                future.result()
        except BaseException:
            abort.set()
            for future in futures:
                future.cancel()
            raise

    check_cancel(cancel_event)
    event('phase', phase='manifest', message='所有内容对象完成，正在提交固定版本清单')
    call(lambda: store.put_bytes(actual(manifest_key), manifest_bytes,
                                PutOptions(c.CONTENT_TYPE_JSON, c.CACHE_CONTROL_IMMUTABLE, len(manifest_bytes))))
    check_cancel(cancel_event)
    if not config.skip_latest:
        event('phase', phase='latest', message='正在切换渠道入口')
        call(lambda: store.put_bytes(actual(latest_key), latest_bytes,
            PutOptions(c.CONTENT_TYPE_JSON, config.latest_cache_control, len(latest_bytes))))
        result.latest_updated = True
        if hasattr(store, 'refresh_cdn_urls'):
            if not cdn_base_urls:
                event('log', level='INFO', message='未配置 CDN 下载地址，已跳过 CDN 缓存刷新')
            else:
                refresh_urls = [f'{base}/{actual(latest_key)}' for base in cdn_base_urls]
                result.cdn_refresh_urls = refresh_urls
                event('phase', phase='cdn_refresh', message='正在刷新 CDN 渠道入口缓存')
                try:
                    response = retry_call(lambda: store.refresh_cdn_urls(refresh_urls), config,
                                          cancel_event, on_event=on_event)
                except CancelledError:
                    raise
                except Exception as exc:
                    result.cdn_refresh_status = 'failed'
                    result.cdn_refresh_error = str(exc)
                    event('log', level='WARNING', message=(
                        '源站发布已完成，但 CDN 缓存自动刷新失败，请前往多吉云控制台手动刷新 '
                        f'latest.json：{exc}'))
                else:
                    result.cdn_refresh_status = 'ok'
                    result.cdn_refresh_task_id = response.get('task_id') if isinstance(response, dict) else None
                    event('log', level='INFO', message=(
                        f'CDN 缓存刷新已提交：URL={refresh_urls}，task_id={result.cdn_refresh_task_id}'))
    return result
