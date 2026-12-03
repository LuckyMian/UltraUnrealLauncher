"""远端工程移除与仅保留最新版的安全规划和执行逻辑。"""
from __future__ import annotations
from concurrent.futures import CancelledError
from dataclasses import dataclass, field
import hashlib
from . import contract as c
from .storage import ObjectStore


class RemoteOperationError(ValueError):
    """带稳定错误码的远端维护错误。"""

    def __init__(self, message, code='ERR_INVALID_ARGS', details=None):
        super().__init__(message)
        self.code = code
        self.details = details


def _cancel(cancel_event):
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError('操作已取消')


def _prefix(project_prefix):
    if not isinstance(project_prefix, str):
        raise RemoteOperationError('工程 Prefix 必须为字符串')
    value = project_prefix.strip('/')
    if not value:
        raise RemoteOperationError('工程 Prefix 不能为空，拒绝对整个 Bucket 执行远端维护')
    try:
        c.validate_relative_path(value)
    except (ValueError, TypeError) as exc:
        raise RemoteOperationError(f'工程 Prefix 非法：{value}', 'ERR_INVALID_ARGS') from exc
    return value


def _full_prefix(prefix):
    return prefix + '/'


def _relative(prefix, key):
    start = _full_prefix(prefix)
    return key[len(start):] if key.startswith(start) else None


def _entry_dict(entry):
    return {'key': entry.key, 'size': entry.size}


def _check_manifest_hash(raw, latest):
    if len(raw) != latest.manifest_size or hashlib.sha256(raw).hexdigest() != latest.manifest_sha256:
        raise RemoteOperationError('远端最新清单大小或 SHA-256 校验失败', 'ERR_INTEGRITY')



@dataclass
class RemoteDeletePlan:
    project_prefix: str
    total_objects: int
    total_bytes: int
    channels: list[str] = field(default_factory=list)
    manifests: list[dict] = field(default_factory=list)
    objects: list[dict] = field(default_factory=list)

    @property
    def object_details(self):
        return self.objects

    def to_dict(self):
        return {
            'project_prefix': self.project_prefix,
            'total_objects': self.total_objects,
            'total_bytes': self.total_bytes,
            'channels': list(self.channels),
            'manifests': list(self.manifests),
            'objects': list(self.objects),
            'object_details': list(self.objects),
            'deletable_objects': self.total_objects,
            'deletable_bytes': self.total_bytes,
            'total_size': self.total_bytes,
        }


@dataclass
class RemoteDeleteResult:
    plan: RemoteDeletePlan
    deleted_objects: int
    deleted_bytes: int
    failed_keys: list[str] = field(default_factory=list)
    cancelled: bool = False

    def to_dict(self):
        result = self.plan.to_dict()
        result.update({
            'ok': not self.failed_keys,
            'deleted_objects': self.deleted_objects,
            'deleted_bytes': self.deleted_bytes,
            'failed_keys': list(self.failed_keys),
            'cancelled': self.cancelled,
        })
        return result


def _list_project(store, prefix, cancel_event):
    _cancel(cancel_event)
    entries = store.list_objects(_full_prefix(prefix))
    _cancel(cancel_event)
    return entries


def plan_remote_delete(store: ObjectStore, project_prefix: str, *, cancel_event=None) -> RemoteDeletePlan:
    prefix = _prefix(project_prefix)
    entries = _list_project(store, prefix, cancel_event)
    objects = [_entry_dict(entry) for entry in entries]
    channels = sorted({relative.split('/')[1] for entry in entries
                       if (relative := _relative(prefix, entry.key)) and
                       len(relative.split('/')) == 3 and relative.split('/')[0] == 'channels' and
                       relative.split('/')[2] == 'latest.json'})
    manifests = [_entry_dict(entry) for entry in entries
                 if (relative := _relative(prefix, entry.key)) and relative.startswith('manifests/')]
    return RemoteDeletePlan(prefix, len(entries), sum(entry.size for entry in entries), channels,
                            manifests, objects)


def _emit(on_event, **event):
    if on_event is not None:
        on_event(event)


def execute_remote_delete(store: ObjectStore, project_prefix: str, *, batch_size=500,
                          on_event=None, cancel_event=None) -> RemoteDeleteResult:
    if type(batch_size) is not int or batch_size < 1:
        raise RemoteOperationError('batch_size 必须为正整数')
    plan = plan_remote_delete(store, project_prefix, cancel_event=cancel_event)
    keys = [item['key'] for item in plan.objects]
    sizes = {item['key']: item['size'] for item in plan.objects}
    failed = []
    completed = 0
    bytes_done = 0
    for start in range(0, len(keys), batch_size):
        _cancel(cancel_event)
        batch = keys[start:start + batch_size]
        batch_failed = store.delete_objects(batch)
        failed.extend(batch_failed)
        failed_set = set(batch_failed)
        completed += len(batch) - len(failed_set)
        bytes_done += sum(sizes[key] for key in batch if key not in failed_set)
        _emit(on_event, event='progress', phase='remote_delete', completed=completed,
              total=len(keys), bytes_done=bytes_done, bytes_total=plan.total_bytes,
              current_item=batch[-1] if batch else '')
    return RemoteDeleteResult(plan, completed, bytes_done, failed)


@dataclass
class RemotePruneResult:
    plan: RemotePrunePlan
    deleted_manifest_objects: int
    deleted_object_objects: int
    deleted_bytes: int
    failed_keys: list[str] = field(default_factory=list)
    cancelled: bool = False

    def to_dict(self):
        result = self.plan.to_dict()
        result.update({
            'ok': not self.failed_keys,
            'deleted_manifest_objects': self.deleted_manifest_objects,
            'deleted_object_objects': self.deleted_object_objects,
            'deleted_objects': self.deleted_manifest_objects + self.deleted_object_objects,
            'deleted_manifests': self.deleted_manifest_objects,
            'deleted_orphan_objects': self.deleted_object_objects,
            'deleted_bytes': self.deleted_bytes,
            'failed_keys': list(self.failed_keys),
            'cancelled': self.cancelled,
        })
        return result


@dataclass
class RemotePrunePlan:
    project_prefix: str
    kept_channels: list[dict]
    keep_keys: list[str]
    retained_objects: int
    retained_bytes: int
    delete_manifest_keys: list[str]
    delete_object_keys: list[str]
    old_manifests: list[dict]
    orphan_objects: list[dict]
    estimated_release_bytes: int

    @property
    def keep_object_count(self):
        return self.retained_objects

    @property
    def keep_bytes(self):
        return self.retained_bytes

    @property
    def total_delete_objects(self):
        return len(self.delete_manifest_keys) + len(self.delete_object_keys)

    @property
    def total_delete_bytes(self):
        return self.estimated_release_bytes

    def to_dict(self):
        kept_versions = [{'channel': item['channel'], 'version': item['version']} for item in self.kept_channels]
        return {
            'project_prefix': self.project_prefix,
            'kept_channels': list(self.kept_channels),
            'kept_versions': kept_versions,
            'keep_keys': list(self.keep_keys),
            'retained_objects': self.retained_objects,
            'retained_bytes': self.retained_bytes,
            'keep_object_count': self.retained_objects,
            'keep_bytes': self.retained_bytes,
            'delete_manifest_keys': list(self.delete_manifest_keys),
            'delete_object_keys': list(self.delete_object_keys),
            'old_manifests': list(self.old_manifests),
            'orphan_objects': list(self.orphan_objects),
            'old_manifest_count': len(self.delete_manifest_keys),
            'orphan_object_count': len(self.delete_object_keys),
            'estimated_release_bytes': self.estimated_release_bytes,
            'estimated_freed_bytes': self.estimated_release_bytes,
            'total_delete_objects': self.total_delete_objects,
            'total_delete_bytes': self.total_delete_bytes,
            'deletable_objects': self.total_delete_objects,
            'deletable_bytes': self.total_delete_bytes,
        }


def _latest_entries(prefix, entries):
    result = []
    for entry in entries:
        relative = _relative(prefix, entry.key)
        if not relative:
            continue
        parts = relative.split('/')
        if len(parts) == 3 and parts[0] == 'channels' and parts[2] == 'latest.json':
            try:
                c.validate_relative_path(parts[1])
                c.latest_key_for_channel(parts[1])
            except (ValueError, TypeError) as exc:
                raise RemoteOperationError(f'invalid latest entry path: {entry.key}', 'ERR_INTEGRITY') from exc
            result.append((parts[1], entry))
    return sorted(result, key=lambda item: item[0])


def plan_remote_prune(store: ObjectStore, project_prefix: str, *, cancel_event=None) -> RemotePrunePlan:
    prefix = _prefix(project_prefix)
    entries = _list_project(store, prefix, cancel_event)
    by_key = {entry.key: entry for entry in entries}
    latest_entries = _latest_entries(prefix, entries)
    if not latest_entries:
        raise RemoteOperationError(f'no channels/*/latest.json found under {prefix}', 'ERR_REMOTE_NO_LATEST')

    kept_channels = []
    keep_keys = set()
    referenced_objects = set()
    for channel, latest_entry in latest_entries:
        _cancel(cancel_event)
        latest_key = latest_entry.key
        try:
            latest = c.LatestInfo.from_dict(c.load_json(store.get_bytes(latest_key)))
        except Exception as exc:
            if isinstance(exc, RemoteOperationError):
                raise
            raise RemoteOperationError(f'invalid latest entry {latest_key}: {exc}', 'ERR_INTEGRITY') from exc
        if latest.channel != channel:
            raise RemoteOperationError(f'invalid latest entry path {latest_key}', 'ERR_INTEGRITY')
        manifest_key = c.join_prefix(prefix, latest.manifest_key)
        if by_key.get(manifest_key) is None:
            raise RemoteOperationError(f'latest manifest missing: {manifest_key}', 'ERR_INTEGRITY')
        try:
            raw = store.get_bytes(manifest_key)
            _check_manifest_hash(raw, latest)
            manifest = c.Manifest.from_dict(c.load_json(raw))
            c.validate_manifest_matches_latest(manifest, latest)
        except Exception as exc:
            if isinstance(exc, RemoteOperationError):
                raise
            raise RemoteOperationError(f'invalid latest manifest {manifest_key}: {exc}', 'ERR_INTEGRITY') from exc
        keep_keys.add(latest_key)
        keep_keys.add(manifest_key)
        for item in manifest.files:
            referenced_objects.add(c.join_prefix(prefix, item.object_key))
        kept_channels.append({
            'channel': channel, 'version': latest.version,
            'latest_key': latest_key, 'manifest_key': manifest_key,
            'object_count': len(manifest.files), 'object_bytes': manifest.total_size,
        })
    keep_keys.update(referenced_objects)

    delete_manifests = []
    delete_objects = []
    for entry in entries:
        relative = _relative(prefix, entry.key)
        if relative and relative.startswith('manifests/') and relative.endswith('.json') and entry.key not in keep_keys:
            delete_manifests.append(entry)
        elif relative and relative.startswith('objects/') and entry.key not in keep_keys:
            delete_objects.append(entry)
    delete_manifests.sort(key=lambda item: item.key)
    delete_objects.sort(key=lambda item: item.key)
    old_manifests = [_entry_dict(item) for item in delete_manifests]
    orphan_objects = [_entry_dict(item) for item in delete_objects]
    deleted_keys = {item.key for item in delete_manifests} | {item.key for item in delete_objects}
    retained_count = sum(1 for item in entries if item.key not in deleted_keys)
    retained_bytes = sum(item.size for item in entries if item.key not in deleted_keys)
    return RemotePrunePlan(
        prefix, kept_channels, sorted(keep_keys), retained_count, retained_bytes,
        [item.key for item in delete_manifests], [item.key for item in delete_objects],
        old_manifests, orphan_objects,
        sum(item.size for item in delete_manifests) + sum(item.size for item in delete_objects),
    )


def execute_remote_prune(store: ObjectStore, project_prefix: str, *, batch_size=500,
                         on_event=None, cancel_event=None) -> RemotePruneResult:
    if type(batch_size) is not int or batch_size < 1:
        raise RemoteOperationError('batch_size must be a positive integer')
    plan = plan_remote_prune(store, project_prefix, cancel_event=cancel_event)
    all_keys = plan.delete_manifest_keys + plan.delete_object_keys
    sizes = {item['key']: item['size'] for item in plan.old_manifests + plan.orphan_objects}
    failed = []
    completed = 0
    bytes_done = 0
    deleted_manifest_objects = 0
    deleted_object_objects = 0
    for phase, keys in (('manifests', plan.delete_manifest_keys), ('objects', plan.delete_object_keys)):
        for start in range(0, len(keys), batch_size):
            _cancel(cancel_event)
            batch = keys[start:start + batch_size]
            batch_failed = store.delete_objects(batch)
            failed.extend(batch_failed)
            failed_set = set(batch_failed)
            successful = len(batch) - len(failed_set)
            completed += successful
            if phase == 'manifests':
                deleted_manifest_objects += successful
            else:
                deleted_object_objects += successful
            bytes_done += sum(sizes[key] for key in batch if key not in failed_set)
            _emit(on_event, event='progress', phase='remote_prune', stage=phase,
                  completed=completed, total=len(all_keys), bytes_done=bytes_done,
                  bytes_total=plan.estimated_release_bytes, current_item=batch[-1] if batch else '')
    return RemotePruneResult(plan, deleted_manifest_objects, deleted_object_objects, bytes_done, failed)
