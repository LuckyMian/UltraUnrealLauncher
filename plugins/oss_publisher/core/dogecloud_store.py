"""多吉云标准型存储的临时凭证与 S3 适配器。"""
import base64
from concurrent.futures import CancelledError
from dataclasses import dataclass, field
import hashlib
import hmac
import ipaddress
import json
import re
import ssl
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlencode
from urllib.request import Request, urlopen

from . import contract as c
from .storage import ObjectEntry, ObjectMeta, ObjectStore, check_read_size, metadata_read_limit, read_bounded, _validate_keys, _validate_list_prefix

_COS_REGION_RE = re.compile(r'^cos\.([a-z0-9-]+)\.myqcloud\.com$')
_OSS_REGION_RE = re.compile(r'^oss-([a-z0-9-]+?)(?:-internal)?\.aliyuncs\.com$')
_S3_REGION_RE = re.compile(r'^s3[.-]([a-z0-9-]+)\.')
_DELETE_OBJECTS_STRIP_HEADERS = frozenset({'x-amz-checksum-crc32', 'x-amz-sdk-checksum-algorithm'})


def _ensure_delete_objects_content_md5(request, **_kwargs):
    """在 SigV4 签名前为 DeleteObjects 请求补齐 Content-MD5。

    botocore >= 1.36.0 即使配置了 request_checksum_calculation='when_required'，
    对 DeleteObjects 仍默认改发 x-amz-checksum-crc32 而不再发送 Content-MD5；
    多吉云底层 S3 兼容存储（COS/OSS 等）强制校验 Content-MD5，缺少时会返回 InvalidRequest。
    """
    headers = getattr(request, 'headers', None)
    if headers is None:
        return
    for key in list(headers.keys()):
        if str(key).lower() in _DELETE_OBJECTS_STRIP_HEADERS:
            del headers[key]
    if any(str(key).lower() == 'content-md5' for key in headers.keys()):
        return
    body = getattr(request, 'body', None)
    if body is None:
        raw = b''
    elif isinstance(body, str):
        raw = body.encode('utf-8')
    elif isinstance(body, (bytes, bytearray, memoryview)):
        raw = bytes(body)
    else:
        return
    headers['Content-MD5'] = base64.b64encode(hashlib.md5(raw).digest()).decode('ascii')


def _client_options_for_endpoint(endpoint: str) -> tuple[str, str]:
    """根据 S3 Endpoint 推导寻址模式与签名 Region。

    多吉云底层（如腾讯云 COS）强制要求 virtual-hosted-style 域名，
    否则会返回 403 PathStyleDomainForbidden；本地 IP/localhost 回环测试则使用 path 模式。
    """
    host = (urlsplit(endpoint).hostname or '').lower()
    is_ip_or_local = host in ('', 'localhost')
    if not is_ip_or_local:
        try:
            ipaddress.ip_address(host)
            is_ip_or_local = True
        except ValueError:
            is_ip_or_local = False
    addressing_style = 'path' if is_ip_or_local else 'virtual'
    for pattern in (_COS_REGION_RE, _OSS_REGION_RE, _S3_REGION_RE):
        match = pattern.match(host)
        if match:
            return addressing_style, match.group(1)
    return addressing_style, 'automatic'


def _ssl_context_for_url(url: str):
    if not url.lower().startswith('https://'):
        return None
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return None


@dataclass
class DogeCloudConfig:
    bucket: str = ''
    prefix: str = ''
    access_key: str = field(default='', repr=False)
    secret_key: str = field(default='', repr=False)
    api_base: str = 'https://api.dogecloud.com'
    token_ttl_margin: int = 300
    multipart_threshold: int = 16 * 1024 * 1024
    part_size: int = 8 * 1024 * 1024
    connect_timeout: float = 10
    read_timeout: float = 60
    s3_endpoint: str = ''
    s3_bucket: str = ''


class DogeCloudStore(ObjectStore):
    def __init__(self, config: DogeCloudConfig):
        if not all((config.bucket, config.access_key, config.secret_key)):
            raise ValueError('多吉云标准型空间名称和凭证不能为空')
        if config.multipart_threshold < 1 or config.part_size < 5 * 1024 * 1024:
            raise ValueError('多吉云分片阈值必须大于 0，分片大小至少为 5 MiB')
        c.join_prefix(config.prefix, 'probe')
        try:
            import boto3
            from boto3.exceptions import S3UploadFailedError
            from boto3.s3.transfer import TransferConfig
            from botocore.config import Config
            from botocore.exceptions import ClientError
        except ImportError:
            raise ImportError('未安装 boto3，请安装多吉云 S3 依赖') from None

        self.config = config
        self._lock = threading.RLock()
        self._secrets = {config.access_key, config.secret_key}
        self._client = None
        self._bucket = ''
        self._expired_at = 0
        self._client_error = ClientError
        self._upload_error = S3UploadFailedError
        self._config_cls = Config
        self._make_client = boto3.session.Session().client
        # Older botocore versions lack the optional S3 checksum settings.
        self._checksum_options = {key: 'when_required' for key in
                                  ('request_checksum_calculation', 'response_checksum_validation')
                                  if key in Config.OPTION_DEFAULTS}
        self._transfer_config = TransferConfig(
            multipart_threshold=config.multipart_threshold, multipart_chunksize=config.part_size,
            max_concurrency=2, use_threads=True, preferred_transfer_client='classic',
        )

    def _api_request(self, api_path: str, body: bytes, content_type: str, action_label: str) -> dict:
        url = self.config.api_base.rstrip('/') + api_path
        signature = hmac.new(self.config.secret_key.encode('utf-8'),
                             api_path.encode('utf-8') + b'\n' + body, hashlib.sha1).hexdigest()
        request = Request(url, data=body, method='POST', headers={'Content-Type': content_type})
        request.add_unredirected_header('Authorization', f'TOKEN {self.config.access_key}:{signature}')
        try:
            response = urlopen(request, timeout=self.config.connect_timeout, context=_ssl_context_for_url(url))
        except HTTPError as exc:
            response = exc
        with response:
            limit = 1 << 20
            raw = response.read(limit + 1)
            status = response.code
        def api_error(message, api_code=None):
            error = OSError(message)
            error.status_code = api_code if status == 200 and type(api_code) is int else status
            if status == 200 and type(api_code) is int:
                error.api_code = api_code
            return error

        if len(raw) > limit:
            raise api_error(f'{action_label}响应超过 1 MiB（HTTP {status}）')
        try:
            result = json.loads(raw)
        except ValueError:
            raise api_error(f'{action_label}接口返回无效 JSON（HTTP {status}）') from None
        if not isinstance(result, dict):
            raise api_error(f'{action_label}接口返回无效对象（HTTP {status}）')
        data = result.get('data')
        credentials = data.get('Credentials') if isinstance(data, dict) else None
        if isinstance(credentials, dict):
            self._secrets.update(value for value in credentials.values()
                                 if isinstance(value, str) and value)
        if status != 200 or result.get('code') != 200:
            api_code = result.get('code')
            raise api_error(
                f"{action_label}请求失败（HTTP {status}，API {api_code}）"
                f"：{result.get('msg') or '请检查凭证与多吉云服务状态'}",
                api_code,
            )
        return result

    def _fetch_token(self):
        body = json.dumps({'channel': 'OSS_FULL', 'scopes': ['*']}, separators=(',', ':')).encode('utf-8')
        result = self._api_request('/auth/tmp_token.json', body, 'application/json', '多吉云临时凭证')
        data = result.get('data')
        credentials = data.get('Credentials') if isinstance(data, dict) else None
        credential_keys = ('accessKeyId', 'secretAccessKey', 'sessionToken')
        values = tuple(credentials.get(key) for key in credential_keys) if isinstance(credentials, dict) else ()
        self._secrets.update(value for value in values if isinstance(value, str) and value)
        if not values or not all(isinstance(value, str) and value for value in values):
            raise OSError('多吉云临时凭证响应缺少有效凭证')
        expired_at = data.get('ExpiredAt', int(time.time()) + 3600)
        if type(expired_at) is not int:
            raise OSError('多吉云临时凭证响应的 ExpiredAt 无效')
        return values, expired_at, data.get('Buckets', [])

    @staticmethod
    def _clean_refresh_urls(urls):
        if not isinstance(urls, (list, tuple)) or not urls:
            raise ValueError('CDN 刷新 URL 列表不能为空')
        clean_urls = []
        seen = set()
        for url in urls:
            if not isinstance(url, str) or not url or any(ch in url for ch in '\r\n?#') or any(ch.isspace() for ch in url):
                raise ValueError('CDN 刷新 URL 必须是合法的 HTTP 或 HTTPS 地址')
            parts = urlsplit(url)
            try:
                valid = parts.scheme in ('http', 'https') and bool(parts.netloc) and bool(parts.hostname)
                parts.port
            except ValueError:
                valid = False
            if not valid:
                raise ValueError('CDN 刷新 URL 必须是合法的 HTTP 或 HTTPS 地址')
            if url not in seen:
                seen.add(url)
                clean_urls.append(url)
        return clean_urls

    def refresh_cdn_urls(self, urls: list[str]) -> dict:
        clean_urls = self._clean_refresh_urls(urls)
        body = urlencode({
            'rtype': 'url',
            'urls': json.dumps(clean_urls, ensure_ascii=False, separators=(',', ':')),
        }).encode('utf-8')
        result = self._call(self._api_request, '/cdn/refresh/add.json', body,
                            'application/x-www-form-urlencoded', '多吉云 CDN 缓存刷新')
        data = result.get('data')
        return {'task_id': data.get('task_id') if isinstance(data, dict) else None,
                'urls': list(clean_urls)}

    def _target(self, buckets):
        if not isinstance(buckets, list) or any(not isinstance(item, dict) for item in buckets):
            raise OSError('多吉云临时凭证响应的 Buckets 无效')
        match = next((item for item in buckets if self.config.bucket in
                      (item.get('name'), item.get('s3Bucket'))), None)
        if buckets and match is None:
            names = '、'.join(str(item.get('name') or item.get('s3Bucket') or '未知') for item in buckets)
            raise OSError(f'找不到多吉云空间 {self.config.bucket}。可用空间：{names}。请确认已在多吉云控制台创建「标准型」空间（基础型不支持 API/SDK）')
        match = match or {}
        bucket = self.config.s3_bucket or match.get('s3Bucket')
        endpoint = self.config.s3_endpoint or match.get('s3Endpoint')
        if not all(isinstance(value, str) and value for value in (bucket, endpoint)):
            raise OSError('未获得多吉云 S3 Bucket 或 Endpoint，请确认已创建「标准型」空间并核对凭证权限')
        if not endpoint.startswith(('http://', 'https://')):
            endpoint = 'https://' + endpoint
        return bucket, endpoint

    def _connection(self, stale_client=None):
        with self._lock:
            if stale_client is not None and self._client is stale_client:
                self._client = None
            if self._client is None or time.time() >= self._expired_at - self.config.token_ttl_margin:
                credentials, expired_at, buckets = self._call(self._fetch_token)
                bucket, endpoint = self._call(self._target, buckets)
                access_key, secret_key, token = credentials
                style, region = _client_options_for_endpoint(endpoint)
                client_config = self._config_cls(
                    connect_timeout=self.config.connect_timeout, read_timeout=self.config.read_timeout,
                    retries={'max_attempts': 1}, s3={'addressing_style': style},
                    signature_version='s3v4', **self._checksum_options,
                )
                client = self._call(
                    self._make_client, 's3', endpoint_url=endpoint, region_name=region,
                    aws_access_key_id=access_key, aws_secret_access_key=secret_key,
                    aws_session_token=token, config=client_config,
                )
                events = getattr(getattr(client, 'meta', None), 'events', None)
                if events is not None and hasattr(events, 'register'):
                    events.register('before-sign.s3.DeleteObjects', _ensure_delete_objects_content_md5)
                self._client = client
                self._bucket, self._expired_at = bucket, expired_at
            return self._client, self._bucket

    def _call(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except CancelledError:
            raise
        except Exception as exc:
            # boto3's upload_file wraps the underlying ClientError in __cause__ or __context__.
            if isinstance(exc, self._upload_error):
                detail = exc.__cause__ or exc.__context__ or exc
            else:
                detail = exc
            if isinstance(detail, self._client_error):
                status = detail.response.get('ResponseMetadata', {}).get('HTTPStatusCode')
                code = detail.response.get('Error', {}).get('Code')
            else:
                status = getattr(detail, 'status_code', None)
                code = getattr(detail, 'code', None)
            message = str(detail or exc)
            if not code:
                for token_code in ('ExpiredToken', 'InvalidAccessKeyId'):
                    if token_code in message:
                        code = token_code
                        break
            code = str(code or 'ERR_STORAGE')
            with self._lock:
                for secret in sorted(self._secrets, key=len, reverse=True):
                    message = message.replace(secret, '[REDACTED]')
                    code = code.replace(secret, '[REDACTED]')
            error = OSError(message)
            error.status_code = status
            error.code = code
        raise error

    def _s3_call(self, method, **kwargs):
        client, bucket = self._connection()
        try:
            return self._call(getattr(client, method), Bucket=bucket, **kwargs)
        except OSError as exc:
            if exc.status_code not in (401, 403) and exc.code not in ('ExpiredToken', 'InvalidAccessKeyId'):
                raise
        client, bucket = self._connection(stale_client=client)
        return self._call(getattr(client, method), Bucket=bucket, **kwargs)

    def head(self, key):
        c.validate_relative_path(key)
        try:
            result = self._s3_call('head_object', Key=key)
        except OSError as exc:
            if exc.status_code == 404 or exc.code in ('404', 'NoSuchKey', 'NotFound'):
                return None
            raise
        return ObjectMeta(size=int(result.get('ContentLength', 0)), content_type=result.get('ContentType') or '',
                          cache_control=result.get('CacheControl') or '', etag=(result.get('ETag') or '').strip('"'))

    @staticmethod
    def _upload_metadata(key, opts):
        c.validate_relative_path(key)
        if not opts.content_type or not opts.cache_control:
            raise ValueError('必须指定 Content-Type 和 Cache-Control')
        return {'ContentType': opts.content_type, 'CacheControl': opts.cache_control}

    def put_file(self, key, local_path, opts, on_bytes=None):
        metadata = self._upload_metadata(key, opts)
        self._s3_call('upload_file', Key=key, Filename=str(local_path), ExtraArgs=metadata,
                      Config=self._transfer_config, Callback=on_bytes)

    def put_bytes(self, key, data, opts):
        self._s3_call('put_object', Key=key, Body=data, **self._upload_metadata(key, opts))

    def get_bytes(self, key):
        c.validate_relative_path(key)
        result = self._s3_call('get_object', Key=key)
        body = result['Body']
        try:
            limit = metadata_read_limit(key)
            length = result.get('ContentLength')
            if isinstance(length, int):
                check_read_size(length, limit)
            return read_bounded(_RedactedBody(self, body), limit)
        finally:
            try:
                body.close()
            except Exception:
                pass

    def list_objects(self, prefix):
        prefix = _validate_list_prefix(prefix)
        entries = []
        token = None
        while True:
            kwargs = {'Prefix': prefix}
            if token:
                kwargs['ContinuationToken'] = token
            result = self._s3_call('list_objects_v2', **kwargs)
            for item in result.get('Contents') or []:
                if not isinstance(item, dict) or not isinstance(item.get('Key'), str):
                    raise OSError('invalid object listing response')
                key = item['Key']
                c.validate_relative_path(key)
                size = item.get('Size', 0)
                if type(size) is not int or size < 0:
                    raise OSError('invalid object listing response')
                entries.append(ObjectEntry(key, size))
            if not result.get('IsTruncated'):
                break
            token = result.get('NextContinuationToken')
            if not isinstance(token, str) or not token:
                raise OSError('invalid object size in listing response')
        return sorted(entries, key=lambda item: item.key)

    def delete_objects(self, keys):
        _validate_keys(keys)
        failed = []
        for start in range(0, len(keys), 1000):
            batch = keys[start:start + 1000]
            if not batch:
                continue
            result = self._s3_call('delete_objects', Delete={'Objects': [{'Key': key} for key in batch], 'Quiet': True})
            errors = result.get('Errors') or []
            error_keys = set()
            for item in errors:
                if isinstance(item, dict) and isinstance(item.get('Key'), str):
                    error_keys.add(item['Key'])
            failed.extend(key for key in batch if key in error_keys)
        return failed


class _RedactedBody:
    def __init__(self, store, body):
        self.store, self.body = store, body

    def read(self, *args):
        return self.store._call(self.body.read, *args)
