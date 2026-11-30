"""Python/Go 共享发布契约。字段顺序即 canonical JSON 顺序。"""
from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime, timezone
import json
import re
from typing import Any, get_origin, get_args, get_type_hints

CURRENT_SCHEMA_VERSION = 1
FAT32_MAX_FILE_SIZE = 4294967295
GLOBAL_PAK_ID = "__global__"
PACK_MODE_PAK = "pak"
PACK_MODE_IO = "io"
CATEGORY_EXECUTABLE = "executable"
CATEGORY_ENGINE = "engine"
CATEGORY_PAK = "pak"
CATEGORY_IOSTORE = "iostore"
CATEGORY_UE_MANIFEST = "ue_manifest"
CATEGORY_PROJECT_DATA = "project_data"
CATEGORIES = frozenset((CATEGORY_EXECUTABLE, CATEGORY_ENGINE, CATEGORY_PAK,
                        CATEGORY_IOSTORE, CATEGORY_UE_MANIFEST, CATEGORY_PROJECT_DATA))
CONTENT_TYPE_BINARY = "application/octet-stream"
CONTENT_TYPE_JSON = "application/json; charset=utf-8"
CACHE_CONTROL_IMMUTABLE = "public, max-age=31536000, immutable"
CACHE_CONTROL_LATEST_DEFAULT = "public, max-age=30, must-revalidate"
STATE_DIR = ".release-updater"
INSTALLED_MANIFEST = "installed_manifest.json"
TRANSACTION_FILE = "tx.json"
UPDATE_LOCK = "update.lock"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z", re.ASCII)
_CHANNEL = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}\Z", re.ASCII)
_HASH = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z", re.ASCII)
_DEVICES = {"con", "prn", "aux", "nul"} | {f"{p}{n}" for p in ("com", "lpt") for n in range(1, 10)}


class ContractValidationError(ValueError):
    code = "ERR_INVALID_MANIFEST"


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ContractValidationError(message)


def _string(value: Any) -> bool:
    return type(value) is str and not any(0xD800 <= ord(c) <= 0xDFFF for c in value)


def validate_relative_path(path: str) -> None:
    _require(_string(path) and bool(path), "路径必须为非空 Unicode 字符串")
    _require(not any(ord(c) < 32 or c in '\\<>:"|?*' for c in path), f"非法路径字符: {path!r}")
    parts = path.split("/")
    _require(all(p not in ("", ".", "..") for p in parts), f"非法路径段: {path!r}")
    _require(parts[0].lower() != STATE_DIR, "禁止访问更新器内部状态目录")
    for part in parts:
        _require(not part.endswith((" ", ".")), f"路径段不能以空格或句点结尾: {path!r}")
        _require(part.split(".")[0].rstrip(" ").lower() not in _DEVICES, f"Windows 保留设备名: {path!r}")


def normalize_relative_path(path: str) -> str:
    _require(_string(path), "路径必须为字符串")
    path = path.replace("\\", "/")
    validate_relative_path(path)
    return path


def is_under_dir_prefix(rel_path: str, dir_prefix: str) -> bool:
    rel, prefix = rel_path.lower(), dir_prefix.lower()
    return rel == prefix or rel.startswith(prefix + "/")


def _name(value: str, label: str, pattern=_NAME) -> None:
    _require(_string(value) and bool(pattern.fullmatch(value)), f"非法{label}: {value!r}")


def object_key_for_sha256(sha256_hex: str) -> str:
    _name(sha256_hex, "SHA-256", _HASH)
    return f"objects/sha256/{sha256_hex[:2]}/{sha256_hex}"


def manifest_key_for_version(version: str) -> str:
    _name(version, "版本号")
    return f"manifests/{version}.json"


def latest_key_for_channel(channel: str) -> str:
    _name(channel, "渠道", _CHANNEL)
    return f"channels/{channel}/latest.json"


def join_prefix(prefix: str, key: str) -> str:
    _require(_string(prefix), "prefix 必须为字符串")
    validate_relative_path(key)
    if prefix:
        validate_relative_path(prefix)
        return prefix + "/" + key
    return key


def format_utc_rfc3339(dt: datetime) -> str:
    _require(isinstance(dt, datetime) and dt.tzinfo is not None, "时间必须带时区")
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _timestamp(value: str) -> None:
    _require(_string(value) and bool(_TIME.fullmatch(value)), "时间必须是 UTC 秒级 RFC3339")
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ContractValidationError("无效日期") from exc


def _typed(value: Any, kind: Any, name: str) -> Any:
    if get_origin(kind) is list:
        _require(type(value) is list, f"{name} 必须为数组，不能为 null")
        return [_typed(v, get_args(kind)[0], name) for v in value]
    if isinstance(kind, type) and is_dataclass(kind):
        if isinstance(value, kind):
            return value
        return kind.from_dict(value)
    _require(type(value) is kind and (kind is not str or _string(value)), f"{name} 类型错误")
    if kind is int:
        _require(-(2**63) <= value < 2**63, f"{name} 超出 int64")
    return value


class _Data:
    @classmethod
    def from_dict(cls, data: dict):
        _require(type(data) is dict, f"{cls.__name__} 必须为对象")
        hints = get_type_hints(cls)
        optional = _OPTIONAL.get(cls.__name__, set())
        values = {}
        for f in fields(cls):
            _require(f.name in data or f.name in optional, f"缺少 {cls.__name__}.{f.name}")
            if f.name in data:
                values[f.name] = _typed(data[f.name], hints[f.name], f.name)
        obj = cls(**values)
        obj.validate()
        return obj

    def _types(self):
        for name, kind in get_type_hints(type(self)).items():
            _typed(getattr(self, name), kind, name)

    def to_dict(self) -> dict:
        result = {}
        for f in fields(self):
            value = getattr(self, f.name)
            if f.name in _OPTIONAL.get(type(self).__name__, set()) and value in ("", 0):
                continue
            result[f.name] = _plain(value)
        return result


def _plain(value):
    if isinstance(value, _Data):
        return value.to_dict()
    if type(value) is list:
        return [_plain(v) for v in value]
    return value


@dataclass
class AppInfo(_Data):
    game_exe: str = ""
    project_dir: str = ""
    paks_dir: str = ""
    preserved_user_dirs: list[str] = field(default_factory=list)

    def validate(self):
        self._types()
        for path in (self.game_exe, self.project_dir, self.paks_dir, *self.preserved_user_dirs):
            validate_relative_path(path)


@dataclass
class PakGroup(_Data):
    id: str = ""
    is_container: bool = False
    artifacts: list[str] = field(default_factory=list)

    def validate(self):
        self._types()
        validate_relative_path(self.id)
        _require("/" not in self.id and self.id != GLOBAL_PAK_ID, "非法分包 ID")
        _sorted_unique(self.artifacts, "分包产物")
        _require(bool(self.artifacts), "分包产物不能为空")
        for path in self.artifacts:
            validate_relative_path(path)
        if self.is_container:
            _container(self.artifacts, self.id, sibling=True)
        else:
            _require(all(p.lower().endswith(".pak") for p in self.artifacts), "经典分包仅允许 .pak")


@dataclass
class PackagingInfo(_Data):
    pack_mode: str = "pak"
    split_pak_size_mb: int = 0
    io_compression_format: str = ""
    io_response_version: int = 0
    pak_count: int = 0
    global_artifacts: list[str] = field(default_factory=list)
    paks: list[PakGroup] = field(default_factory=list)

    def validate(self):
        self._types()
        _require(self.pack_mode in ("pak", "io"), "未知打包模式")
        _require(0 <= self.split_pak_size_mb <= 4096, "分包大小超出范围")
        _require(self.io_response_version >= 0, "IoStore 响应版本不能为负数")
        _require(self.pak_count == len(self.paks), "pak_count 不匹配")
        _sorted_unique([p.id for p in self.paks], "分包 ID")
        _sorted_unique(self.global_artifacts, "全局产物")
        for p in self.paks:
            p.validate()
        for p in self.global_artifacts:
            validate_relative_path(p)
        if self.pack_mode == "pak":
            _require(not self.global_artifacts and not any(p.is_container for p in self.paks), "pak 模式不能包含 IoStore 容器")
        else:
            _container(self.global_artifacts, "global", sibling=False)


@dataclass
class ManifestFile(_Data):
    path: str = ""
    size: int = 0
    sha256: str = ""
    object_key: str = ""
    category: str = ""
    pak_id: str = ""

    def validate(self):
        self._types()
        validate_relative_path(self.path)
        _require(0 <= self.size <= FAT32_MAX_FILE_SIZE, "单文件大小超出 FAT32 上限")
        _require(self.object_key == object_key_for_sha256(self.sha256), "object_key 与 SHA-256 不匹配")
        _require(self.category in CATEGORIES, "未知文件类别")


@dataclass
class Manifest(_Data):
    schema_version: int = CURRENT_SCHEMA_VERSION
    project_name: str = ""
    version: str = ""
    channel: str = "stable"
    created_at: str = ""
    built_at: str = ""
    build_fingerprint: str = ""
    app: AppInfo = field(default_factory=AppInfo)
    packaging: PackagingInfo = field(default_factory=PackagingInfo)
    total_files: int = 0
    total_size: int = 0
    files: list[ManifestFile] = field(default_factory=list)

    def validate(self):
        self._types()
        _require(self.schema_version == CURRENT_SCHEMA_VERSION, "不支持的清单版本")
        _name(self.project_name, "工程名")
        _name(self.version, "版本号")
        _name(self.channel, "渠道", _CHANNEL)
        _timestamp(self.created_at)
        if self.built_at:
            _timestamp(self.built_at)
        if self.build_fingerprint:
            _name(self.build_fingerprint, "build fingerprint", _HASH)
        self.app.validate()
        self.packaging.validate()
        for f in self.files:
            f.validate()
        _require(self.total_files == len(self.files), "total_files 不匹配")
        _require(self.total_size == sum(f.size for f in self.files) and self.total_size >= 0, "total_size 不匹配")
        paths = [f.path for f in self.files]
        _sorted_unique(paths, "文件路径")
        path_set = set(paths)
        _require(self.app.game_exe in path_set, "game_exe 未在清单登记")
        owners = {}
        for pak_id, artifacts in [(GLOBAL_PAK_ID, self.packaging.global_artifacts), *((p.id, p.artifacts) for p in self.packaging.paks)]:
            for path in artifacts:
                _require(path not in owners and path in path_set, "产物缺失或重复归组")
                _require(is_under_dir_prefix(path, self.app.paks_dir) and path != self.app.paks_dir, "产物不在 paks_dir 中")
                owners[path] = pak_id
        hashes = {}
        for f in self.files:
            f.validate()
            _require(not any(is_under_dir_prefix(f.path, p) for p in self.app.preserved_user_dirs), "文件侵入用户保护目录")
            _require(f.pak_id == owners.get(f.path, ""), "文件 pak_id 与产物归组不一致")
            _require(f.category not in ("pak", "iostore") or f.path in owners, "分包文件未登记分组")
            if f.path in owners:
                category = "pak" if f.path.lower().endswith(".pak") else "iostore"
                _require(f.category == category, "产物类别与扩展名不一致")
            _require(f.sha256 not in hashes or hashes[f.sha256] == f.size, "相同哈希的文件大小不一致")
            hashes[f.sha256] = f.size


@dataclass
class LatestInfo(_Data):
    schema_version: int = CURRENT_SCHEMA_VERSION
    project_name: str = ""
    channel: str = "stable"
    version: str = ""
    pack_mode: str = "pak"
    game_exe: str = ""
    manifest_key: str = ""
    manifest_sha256: str = ""
    manifest_size: int = 0
    published_at: str = ""
    min_updater_version: str = ""
    release_notes: str = ""

    def validate(self):
        self._types()
        _require(self.schema_version == CURRENT_SCHEMA_VERSION, "不支持的入口版本")
        _name(self.project_name, "工程名")
        _name(self.version, "版本号")
        _name(self.channel, "渠道", _CHANNEL)
        _require(self.pack_mode in ("pak", "io"), "未知打包模式")
        validate_relative_path(self.game_exe)
        _require(self.manifest_key == manifest_key_for_version(self.version), "manifest_key 与版本不匹配")
        _name(self.manifest_sha256, "清单 SHA-256", _HASH)
        _require(self.manifest_size > 0, "清单大小必须为正数")
        _timestamp(self.published_at)


_OPTIONAL = {"ManifestFile": {"pak_id"}, "PackagingInfo": {"io_compression_format", "io_response_version"},
             "Manifest": {"built_at", "build_fingerprint"},
             "LatestInfo": {"min_updater_version", "release_notes"}}


def _sorted_unique(items: list[str], label: str):
    _require(items == sorted(items), f"{label} 必须按字典序排序")
    lowered = {p.lower() for p in items}
    _require(len(lowered) == len(items), f"{label} 有大小写冲突或重复")
    for path in lowered:
        parts = path.split("/")
        _require(not any("/".join(parts[:i]) in lowered for i in range(1, len(parts))), f"{label} 有文件/目录冲突")


def _container(paths: list[str], stem: str, sibling: bool):
    names = [p.rsplit("/", 1)[-1] for p in paths]
    expected = {stem + ".utoc"} | ({stem + ".pak"} if sibling else set())
    _require(expected.issubset(names), f"IoStore {stem} 缺少同名索引或兄弟 pak")
    pattern = re.compile(re.escape(stem) + r"(?:_s[0-9]+)?\.ucas\Z")
    _require(any(pattern.fullmatch(n) for n in names), f"IoStore {stem} 缺少数据分区")
    _require(all(n in expected or pattern.fullmatch(n) for n in names), f"IoStore {stem} 包含其他容器产物")
    _require(len({p.rsplit("/", 1)[0] for p in paths}) == 1, "同一容器的产物必须在同一目录")


def validate_manifest_matches_latest(manifest: Manifest, latest: LatestInfo) -> None:
    manifest.validate()
    latest.validate()
    _require((manifest.project_name, manifest.channel, manifest.version, manifest.packaging.pack_mode, manifest.app.game_exe)
             == (latest.project_name, latest.channel, latest.version, latest.pack_mode, latest.game_exe), "入口与清单元数据不一致")


def marshal_canonical_json(obj: Any) -> bytes:
    if isinstance(obj, _Data):
        obj.validate()
        obj = obj.to_dict()
    try:
        return (json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    except (ValueError, TypeError, UnicodeError) as exc:
        raise ContractValidationError("对象无法编码为规范 JSON") from exc


def load_json(data: bytes | str) -> dict:
    def pairs(items):
        result = {}
        for key, value in items:
            _require(key not in result, f"重复 JSON 字段: {key}")
            result[key] = value
        return result
    try:
        if isinstance(data, bytes):
            data = data.decode("utf-8")
        _require(type(data) is str and not data.startswith("\ufeff"), "JSON 必须是无 BOM UTF-8")
        value = json.loads(data, object_pairs_hook=pairs,
                           parse_constant=lambda value: (_ for _ in ()).throw(ContractValidationError("非法 JSON 数字")))
        _require(type(value) is dict, "JSON 根节点必须为对象")
        return value
    except (ValueError, UnicodeError) as exc:
        raise ContractValidationError(f"无效 JSON: {exc}") from exc
