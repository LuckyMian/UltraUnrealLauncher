"""官方 OSS SDK v2 的唯一入口；本地存储无需安装 SDK。"""
from dataclasses import dataclass, field
from concurrent.futures import CancelledError
import inspect
from pathlib import Path

from . import contract as c
from .storage import ObjectEntry, ObjectMeta, ObjectStore, check_read_size, metadata_read_limit, read_bounded, _validate_keys, _validate_list_prefix


@dataclass
class OSSConfig:
    endpoint: str = ''
    region: str = ''
    bucket: str = ''
    prefix: str = ''  # Informational: keys passed to this adapter are already prefixed.
    access_key_id: str = field(default='', repr=False)
    access_key_secret: str = field(default='', repr=False)
    security_token: str = field(default='', repr=False)
    multipart_threshold: int = 16 * 1024 * 1024
    part_size: int = 4 * 1024 * 1024
    connect_timeout: float = 10
    read_timeout: float = 60


class OSSStore(ObjectStore):
    def __init__(self, config: OSSConfig):
        import alibabacloud_oss_v2 as oss
        self.config = config
        self._oss = oss
        self._secrets = [config.access_key_id, config.access_key_secret, config.security_token]
        if not all((config.endpoint, config.region, config.bucket, config.access_key_id, config.access_key_secret)):
            raise ValueError('OSS Endpoint、Region、Bucket 和凭证不能为空')
        if config.multipart_threshold < 1 or config.part_size < 100 * 1024:
            raise ValueError('OSS 分片阈值或分片大小无效')
        c.join_prefix(config.prefix, 'probe')
        sdk_config = oss.Config(region=config.region, endpoint=config.endpoint,
            credentials_provider=oss.credentials.StaticCredentialsProvider(config.access_key_id, config.access_key_secret, config.security_token or None),
            connect_timeout=config.connect_timeout, readwrite_timeout=config.read_timeout, retry_max_attempts=1)
        self._client = oss.Client(sdk_config)
        self._uploader = oss.Uploader(self._client, part_size=config.part_size, parallel_num=2,
                                      leave_parts_on_error=False, enable_checkpoint=False)

    def _call(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except StopIteration:
            raise
        except Exception as exc:
            detail, seen = exc, set()
            # The real SDK wraps ServiceError inside OperationError and, for
            # multipart uploads, UploadError. Status lives in the inner error.
            while callable(getattr(detail, 'unwrap', None)) and id(detail) not in seen:
                seen.add(id(detail))
                inner = detail.unwrap()
                if not isinstance(inner, Exception):
                    break
                detail = inner
            if isinstance(detail, CancelledError):
                raise CancelledError('操作已取消') from None
            message = str(exc)
            for secret in self._secrets:
                if secret:
                    message = message.replace(secret, '[REDACTED]')
            # Preserve status/code for retry decisions without retaining raw SDK exceptions.
            error = OSError(message)
            error.status_code = getattr(detail, 'status_code', None)
            error.code = getattr(detail, 'code', None) or 'ERR_STORAGE'
            raise error from None

    def head(self, key):
        c.validate_relative_path(key)
        try:
            result = self._call(self._client.head_object, self._oss.HeadObjectRequest(bucket=self.config.bucket, key=key))
        except OSError as exc:
            if exc.status_code == 404 and exc.code in ('NoSuchKey', 'NotFound', 'BadErrorResponse', 'ERR_STORAGE'):
                return None
            raise
        return ObjectMeta(result.content_length, result.content_type or '', result.cache_control or '', result.etag or '')

    def _request(self, key, opts, **kwargs):
        c.validate_relative_path(key)
        if not opts.content_type or not opts.cache_control:
            raise ValueError('必须指定 Content-Type 和 Cache-Control')
        return self._oss.PutObjectRequest(bucket=self.config.bucket, key=key, content_type=opts.content_type,
            cache_control=opts.cache_control, **kwargs)

    def put_file(self, key, local_path, opts, on_bytes=None):
        progress = (lambda increment, transferred, total: on_bytes(increment)) if on_bytes else None
        request = self._request(key, opts, progress_fn=progress)
        upload = self._uploader.upload_file if Path(local_path).stat().st_size >= self.config.multipart_threshold else self._client.put_object_from_file
        self._call(upload, request, str(local_path))

    def put_bytes(self, key, data, opts):
        self._call(self._client.put_object, self._request(key, opts, body=data, content_length=len(data)))

    def get_bytes(self, key):
        c.validate_relative_path(key)
        result = self._call(self._client.get_object, self._oss.GetObjectRequest(bucket=self.config.bucket, key=key))
        try:
            limit = metadata_read_limit(key)
            length = getattr(result, 'content_length', None)
            if isinstance(length, int):
                check_read_size(length, limit)
            # Keep SDK stream errors redacted and close even on an oversize body.
            iter_bytes = getattr(result.body, 'iter_bytes', None)
            if callable(iter_bytes):
                return self._read_iter_bytes(result.body, limit)
            if limit is not None and not _read_accepts_size(result.body):
                data = self._call(result.body.read)
                check_read_size(len(data), limit)
                return data
            return read_bounded(_RedactedBody(self, result.body), limit)
        finally:
            result.body.close()

    def list_objects(self, prefix):
        prefix = _validate_list_prefix(prefix)
        entries = []
        token = ''
        while True:
            request_kwargs = {'bucket': self.config.bucket, 'prefix': prefix}
            if token:
                request_kwargs['continuation_token'] = token
            request = self._oss.ListObjectsV2Request(**request_kwargs)
            result = self._call(self._client.list_objects_v2, request)
            for item in getattr(result, 'contents', None) or []:
                key = getattr(item, 'key', None)
                size = getattr(item, 'size', 0)
                if not isinstance(key, str):
                    raise OSError('OSS invalid next-page token in OSS object listing')
                c.validate_relative_path(key)
                if type(size) is not int or size < 0:
                    raise OSError('invalid OSS object listing response')
                entries.append(ObjectEntry(key, size))
            truncated = bool(getattr(result, 'is_truncated', False))
            if not truncated:
                break
            token = getattr(result, 'next_continuation_token', None)
            if not isinstance(token, str) or not token:
                raise OSError('OSS invalid OSS object listing response')
        return sorted(entries, key=lambda item: item.key)

    def delete_objects(self, keys):
        _validate_keys(keys)
        failed = []
        for start in range(0, len(keys), 1000):
            batch = keys[start:start + 1000]
            if not batch:
                continue
            identifiers = [self._oss.DeleteObject(key=key) for key in batch]
            request = self._oss.DeleteObjectsRequest(
                bucket=self.config.bucket,
                delete=self._oss.DeleteObjects(objects=identifiers, quiet=True),
            )
            result = self._call(self._client.delete_objects, request)
            errors = getattr(result, 'errors', None) or []
            failed_keys = {getattr(item, 'key', None) for item in errors}
            failed.extend(key for key in batch if key in failed_keys)
        return failed

    def _read_iter_bytes(self, body, limit):
        kwargs = {'block_size': 64 * 1024} if limit is not None else {}
        iterator = self._call(body.iter_bytes, **kwargs)
        data = bytearray()
        while True:
            try:
                block = self._call(next, iterator)
            except StopIteration:
                break
            data.extend(block)
            check_read_size(len(data), limit)
        return bytes(data)


def _read_accepts_size(body):
    try:
        inspect.signature(body.read).bind(0)
    except TypeError:
        return False
    except (ValueError, AttributeError):
        return True
    return True


class _RedactedBody:
    def __init__(self, store, body):
        self.store, self.body = store, body

    def read(self, *args):
        return self.store._call(self.body.read, *args)
