"""核验入口与清单的原始字节、元数据以及内容对象的存在性和大小。"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
import hashlib

from . import contract as c
from .options import check_cancel
from .publisher import PublishError


@dataclass
class VerifyResult:
    version: str
    total_objects: int
    passed_objects: int
    missing_objects: list[dict] = field(default_factory=list)
    size_mismatches: list[dict] = field(default_factory=list)

    @property
    def ok(self):
        return not self.missing_objects and not self.size_mismatches

    def to_dict(self):
        return {'ok': self.ok, **asdict(self)}


def verify_remote(store, channel=None, version=None, on_event=None, *, prefix='', concurrency=4, cancel_event=None):
    if channel is not None and version is not None:
        raise ValueError('channel 与 version 只能选择一个')
    if type(concurrency) is not int or not 1 <= concurrency <= 64:
        raise ValueError('并发数必须为 1 到 64')
    actual = lambda key: c.join_prefix(prefix, key)
    def read_metadata(key):
        try:
            return store.get_bytes(actual(key))
        except (FileNotFoundError, KeyError):
            raise PublishError('远端入口或清单不存在', 'ERR_INTEGRITY', [key]) from None
        except OSError as exc:
            if getattr(exc, 'status_code', None) == 404:
                raise PublishError('远端入口或清单不存在', 'ERR_INTEGRITY', [key]) from None
            raise
    latest = None
    check_cancel(cancel_event)
    if on_event:
        on_event({'event': 'phase', 'phase': 'verify', 'message': '正在核验远端版本'})
    if version is None:
        selected_channel = channel or 'stable'
        latest = c.LatestInfo.from_dict(c.load_json(read_metadata(c.latest_key_for_channel(selected_channel))))
        if latest.channel != selected_channel:
            raise PublishError('渠道入口指向了其他渠道', 'ERR_INTEGRITY')
        version = latest.version
    raw = read_metadata(c.manifest_key_for_version(version))
    if latest and (len(raw) != latest.manifest_size or hashlib.sha256(raw).hexdigest() != latest.manifest_sha256):
        raise PublishError('远端清单 SHA-256 或大小不一致', 'ERR_INTEGRITY')
    manifest = c.Manifest.from_dict(c.load_json(raw))
    if manifest.version != version:
        raise PublishError('清单版本与对象键不一致', 'ERR_INTEGRITY')
    if latest:
        c.validate_manifest_matches_latest(manifest, latest)
    unique, paths = {}, {}
    for f in manifest.files:
        unique[f.object_key] = f
        paths.setdefault(f.object_key, []).append(f.path)
    result = VerifyResult(version, len(unique), 0)

    def head(key):
        check_cancel(cancel_event)
        return store.head(actual(key))

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = {pool.submit(head, key): key for key in unique}
        for future in as_completed(futures):
            check_cancel(cancel_event)
            key, meta = futures[future], future.result()
            detail = {'object_key': key, 'paths': paths[key], 'expected_size': unique[key].size}
            if meta is None:
                result.missing_objects.append(detail)
            elif meta.size != unique[key].size:
                result.size_mismatches.append({**detail, 'actual_size': meta.size})
            else:
                result.passed_objects += 1
            if on_event:
                on_event({'event': 'progress', 'phase': 'verify', 'completed': result.passed_objects + len(result.missing_objects) + len(result.size_mismatches),
                          'total': result.total_objects, 'current_item': key})
    result.missing_objects.sort(key=lambda d: d['object_key'])
    result.size_mismatches.sort(key=lambda d: d['object_key'])
    return result
