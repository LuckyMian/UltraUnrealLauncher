"""对象存储边界；接口中的 key 已包含调用方决定的工程前缀。"""
from abc import ABC, abstractmethod
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import threading

from . import contract as c
from .pakmanifest import is_link

MAX_LATEST_READ_BYTES = 1 << 20
MAX_MANIFEST_READ_BYTES = 64 << 20
MAX_SIDECAR_READ_BYTES = 1 << 20


class StorageIntegrityError(ValueError):
    code = 'ERR_INTEGRITY'


def metadata_read_limit(key):
    """Recognize metadata keys even when the caller has added a project prefix."""
    parts = key.split('/')
    if len(parts) >= 3 and parts[-3] == 'channels' and parts[-1] == 'latest.json':
        return MAX_LATEST_READ_BYTES
    if len(parts) >= 2 and parts[-2] == 'manifests' and parts[-1].endswith('.json'):
        return MAX_MANIFEST_READ_BYTES
    return None


def check_read_size(size, limit):
    if limit is not None and size > limit:
        raise StorageIntegrityError(f'元数据超过读取上限（{limit} 字节）')


def read_bounded(stream, limit):
    if limit is None:
        return stream.read()
    data = bytearray()
    while block := stream.read(min(64 * 1024, limit + 1 - len(data))):
        data.extend(block)
        check_read_size(len(data), limit)
    return bytes(data)


def regular_file_info(path):
    info = path.lstat()
    if is_link(info) or not stat.S_ISREG(info.st_mode):
        raise StorageIntegrityError('本地存储对象和元数据必须是普通文件')
    return info


def read_regular_file(path, limit):
    info = regular_file_info(path)
    check_read_size(info.st_size, limit)
    with path.open('rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise StorageIntegrityError('本地存储对象和元数据必须是普通文件')
        check_read_size(info.st_size, limit)
        return read_bounded(stream, limit)


@dataclass(frozen=True)
class PutOptions:
    content_type: str
    cache_control: str
    content_size: int = 0


@dataclass(frozen=True)
class ObjectMeta:
    size: int
    content_type: str = ''
    cache_control: str = ''
    etag: str = ''


class ObjectStore(ABC):
    @abstractmethod
    def head(self, key: str) -> ObjectMeta | None: ...

    @abstractmethod
    def put_file(self, key: str, local_path: Path, opts: PutOptions, on_bytes=None) -> None: ...

    @abstractmethod
    def put_bytes(self, key: str, data: bytes, opts: PutOptions) -> None: ...

    @abstractmethod
    def get_bytes(self, key: str) -> bytes: ...


class MemStore(ObjectStore):
    """线程安全测试存储。failures[key]=-1 表示持续失败，其余为剩余失败次数。"""
    def __init__(self, failures=None):
        self.objects: dict[str, bytes] = {}
        self.metadata: dict[str, ObjectMeta] = {}
        self.write_order: list[str] = []
        self.failures = dict(failures or {})
        self.attempts: dict[str, int] = {}
        self._lock = threading.RLock()

    def head(self, key):
        c.validate_relative_path(key)
        with self._lock:
            return self.metadata.get(key)

    def put_bytes(self, key, data, opts):
        c.validate_relative_path(key)
        with self._lock:
            self.attempts[key] = self.attempts.get(key, 0) + 1
            remaining = self.failures.get(key, 0)
            if remaining:
                if remaining > 0:
                    self.failures[key] -= 1
                raise OSError('注入的存储写入失败')
            self.objects[key] = bytes(data)
            self.metadata[key] = ObjectMeta(len(data), opts.content_type, opts.cache_control, hashlib.sha256(data).hexdigest())
            self.write_order.append(key)

    def put_file(self, key, local_path, opts, on_bytes=None):
        data = Path(local_path).read_bytes()
        if on_bytes:
            on_bytes(len(data))
        self.put_bytes(key, data, opts)

    def get_bytes(self, key):
        c.validate_relative_path(key)
        with self._lock:
            try:
                data = self.objects[key]
            except KeyError:
                raise FileNotFoundError(key) from None
            check_read_size(len(data), metadata_read_limit(key))
            return data


class FSStore(ObjectStore):
    """离线存储；正文以同目录临时文件原子替换，元数据保存为旁路文件。"""
    def __init__(self, root: Path | str):
        self.root = Path(root).absolute()
        # Check before resolve so a junction supplied as the root is rejected.
        for current in (self.root, *self.root.parents):
            if current.exists() and is_link(current.lstat()):
                raise ValueError('本地存储目录不能经过符号链接或目录联接')
        self.root.mkdir(parents=True, exist_ok=True)
        self.root = self.root.resolve()
        self._lock = threading.RLock()

    def _path(self, key):
        c.validate_relative_path(key)
        if key.endswith('.meta.json'):
            raise ValueError('对象键与本地元数据后缀冲突')
        current = self.root
        for part in key.split('/'):
            current = current / part
            if current.is_symlink() or (current.exists() and is_link(current.lstat())):
                raise ValueError('本地存储对象路径不能经过链接')
        return current

    @staticmethod
    def _atomic(path, writer, before_replace=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.upload-', delete=False) as out:
                temp_path = Path(out.name)
                writer(out)
                out.flush()
                os.fsync(out.fileno())
            if before_replace is not None:
                before_replace()
            os.replace(temp_path, path)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    def head(self, key):
        with self._lock:
            path = self._path(key)
            try:
                info = regular_file_info(path)
            except FileNotFoundError:
                return None
            sidecar = path.with_name(path.name + '.meta.json')
            if sidecar.is_symlink() or (sidecar.exists() and is_link(sidecar.lstat())):
                raise ValueError('元数据不能是链接')
            meta = json.loads(read_regular_file(sidecar, MAX_SIDECAR_READ_BYTES)) if sidecar.exists() else {}
            if not isinstance(meta, dict):
                raise StorageIntegrityError('本地存储旁路元数据必须是 JSON 对象')
            return ObjectMeta(info.st_size, meta.get('content_type', ''), meta.get('cache_control', ''), meta.get('etag', ''))

    def put_file(self, key, local_path, opts, on_bytes=None):
        with self._lock:
            path = self._path(key)
            digest = hashlib.sha256()
            size = 0

            def copy(out):
                nonlocal size
                with Path(local_path).open('rb') as source:
                    while block := source.read(4 * 1024 * 1024):
                        out.write(block)
                        digest.update(block)
                        size += len(block)
                        if on_bytes:
                            on_bytes(len(block))
            self._atomic(path, copy, before_replace=lambda:
                         self._write_meta(path, opts, size, digest.hexdigest()))

    def _write_meta(self, path, opts, size, etag):
        sidecar = path.with_name(path.name + '.meta.json')
        if sidecar.is_symlink() or (sidecar.exists() and is_link(sidecar.lstat())):
            raise ValueError('元数据不能是链接')
        data = json.dumps({'size': size, 'content_type': opts.content_type, 'cache_control': opts.cache_control, 'etag': etag}).encode('utf-8')
        self._atomic(sidecar, lambda out: out.write(data))

    def put_bytes(self, key, data, opts):
        with self._lock:
            path = self._path(key)
            self._atomic(path, lambda out: out.write(data), before_replace=lambda:
                         self._write_meta(path, opts, len(data), hashlib.sha256(data).hexdigest()))

    def get_bytes(self, key):
        with self._lock:
            return read_regular_file(self._path(key), metadata_read_limit(key))
