"""Deterministic version, build fingerprint, and 3-tier baseline probe helpers."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_DOWN
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Callable, Iterable, Mapping

from ..core import contract as c

_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", re.ASCII)
_DECIMAL_VERSION = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", re.IGNORECASE)

SOURCE_LABELS = {
    "local_store": "本地存储",
    "cloud_store": "云端 OSS",
    "local_release": "本地 Release",
}


@dataclass
class VersionProbeStep:
    """Single step diagnostic record for baseline version lookup."""

    source: str
    label: str
    checked: bool = False
    found: bool = False
    version: str | None = None
    location: str = ""
    detail: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class BaselineVersionResult:
    """Result of 3-tier baseline version resolution (local_store -> cloud_store -> local_release)."""

    version: str | None = None
    source: str | None = None
    source_label: str = ""
    is_first_pack: bool = True
    steps: list[VersionProbeStep] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "source": self.source,
            "source_label": self.source_label,
            "is_first_pack": self.is_first_pack,
            "steps": [step.to_dict() for step in self.steps],
        }

    def format_first_pack_message(self, project_name: str = "") -> str:
        name_part = f"项目「{project_name}」" if project_name else "当前项目"
        lines = [
            f"以下 3 处均未检测到{name_part}的历史版本号，将判定为第一次打包（初始版本 1.00）：",
            "",
        ]
        for idx, step in enumerate(self.steps, start=1):
            loc = f"（{step.location}）" if step.location else ""
            detail = step.detail or (f"查询失败：{step.error}" if step.error else "未找到历史版本")
            lines.append(f"{idx}. {step.label}{loc}：{detail}")
        lines.append("")
        lines.append("点击「继续打包」将按首次打包（v1.00）继续执行。")
        return "\n".join(lines)


def parse_version(value: str | None) -> Decimal | None:
    """Parse legacy versions into a non-negative Decimal with two places."""
    if not isinstance(value, str) or not value.strip():
        return None
    match = _DECIMAL_VERSION.match(value.strip())
    if not match:
        return None
    try:
        major = Decimal(match.group(1))
        minor = match.group(2) or "0"
        if match.group(3) is not None:
            return (major + Decimal(minor) / Decimal("10") + Decimal(match.group(3)) / Decimal("100")).quantize(Decimal("0.01"))
        scale = Decimal("10") if len(minor) == 1 else Decimal("100")
        return (major + Decimal(minor) / scale).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def format_version(value: Decimal | int | str) -> str:
    parsed = value if isinstance(value, Decimal) else parse_version(str(value))
    if parsed is None:
        raise ValueError("版本号无效")
    if parsed < 0:
        raise ValueError("版本号不能为负数")
    return format(parsed.quantize(Decimal("0.01"), rounding=ROUND_DOWN), ".2f")


def validate_version(value: str) -> str:
    if not isinstance(value, str) or not _VERSION.fullmatch(value):
        raise ValueError("版本号无效")
    return value


def compute_version(previous_version: str | None = None, *, strategy: str = "patch",
                    effective_strategy: str | None = None, no_changes: bool = False,
                    override: str = "") -> str:
    """Return the next two-decimal version using the effective strategy."""
    if strategy not in {"patch", "compact", "full"}:
        raise ValueError("策略必须为 patch、compact 或 full")
    effective = effective_strategy or strategy
    if effective not in {"patch", "compact", "full"}:
        raise ValueError("生效策略无效")
    if override:
        return validate_version(override)
    previous = parse_version(previous_version)
    if previous is None:
        return "1.00"
    previous_text = format_version(previous)
    if no_changes:
        return previous_text
    if effective == "patch":
        return format_version(previous + Decimal("0.01"))
    if effective == "compact":
        tenth = (previous * Decimal("10")).to_integral_value(rounding=ROUND_DOWN) / Decimal("10")
        return format_version(tenth + Decimal("0.1"))
    return format_version(previous.to_integral_value(rounding=ROUND_DOWN) + Decimal("1"))


def _records(values: Iterable | Mapping | None, hash_name: str) -> list[list]:
    result = []
    if values is None:
        return result
    iterable = values.items() if isinstance(values, Mapping) else values
    for item in iterable:
        if isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], Mapping):
            rel, record = item
            row = [str(rel), int(record.get("size", 0)), str(record.get(hash_name, ""))]
        elif isinstance(item, Mapping):
            row = [str(item.get("rel", item.get("path", ""))), int(item.get("size", 0)), str(item.get(hash_name, ""))]
        else:
            rel, size, digest = item
            row = [str(rel), int(size), str(digest)]
        result.append(row)
    return sorted(result, key=lambda row: row[0])


def compute_build_fingerprint(project_name: str, mode: str, split_size_mb: int,
                              effective_strategy: str, artifacts: Iterable | Mapping | None = None,
                              logical_files: Iterable | Mapping | None = None,
                              final_artifacts: Iterable | Mapping | None = None) -> str:
    payload = {
        "fingerprint_schema": 1,
        "project_name": project_name,
        "mode": mode,
        "split_size_mb": int(split_size_mb),
        "effective_strategy": effective_strategy,
        "artifacts": _records(final_artifacts if final_artifacts is not None else artifacts, "sha256"),
        "logical_files": _records(logical_files, "sha1"),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def pick_latest_version(candidates: Iterable[str | None]) -> str | None:
    """Pick the highest version from candidate strings using numeric Decimal comparison."""
    numeric: list[tuple[Decimal, str]] = []
    fallback: list[str] = []
    for raw in candidates:
        if not isinstance(raw, str):
            continue
        text = raw.strip()
        if not text:
            continue
        parsed = parse_version(text)
        if parsed is not None and parsed >= 0:
            numeric.append((parsed, format_version(parsed)))
        elif _VERSION.fullmatch(text):
            fallback.append(text)
    if numeric:
        numeric.sort(key=lambda pair: (pair[0], pair[1]))
        return numeric[-1][1]
    if fallback:
        fallback.sort()
        return fallback[-1]
    return None


def read_manifest_version_fast(manifest_path: Path | str) -> str | None:
    """Fast-path read of top-level 'version' in PakManifest.json without parsing megabytes of paks."""
    path = Path(manifest_path)
    try:
        with path.open("rb") as handle:
            head = handle.read(4096)
    except OSError:
        return None
    if not head:
        return None
    text = head.decode("utf-8-sig", errors="ignore")
    depth = 0
    in_string = False
    escaped = False
    i = 0
    length = len(text)
    while i < length:
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == "{":
            depth += 1
            i += 1
            continue
        if ch == "}":
            depth -= 1
            i += 1
            continue
        if ch == '"':
            if depth == 1:
                match = re.match(r'"version"\s*:\s*(?:"([^"]*)"|null)', text[i:])
                if match:
                    val = str(match.group(1) or "").strip()
                    return val or None
                if re.match(r'"paks"\s*:', text[i:]):
                    break
            in_string = True
            i += 1
            continue
        i += 1
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            val = str(raw.get("version") or "").strip()
            return val or None
    except (OSError, UnicodeError, ValueError, TypeError):
        pass
    return None


def _resolve_prefix_from_params(params: Mapping[str, Any]) -> str:
    prefix = str(params.get("prefix") or "").strip().strip("/")
    if prefix:
        return prefix
    project_name = str(params.get("project_name") or params.get("project") or "").strip()
    if project_name:
        return project_name
    raw_root = str(params.get("project_root") or "").strip()
    if raw_root:
        root = Path(raw_root).expanduser()
        if root.is_dir():
            uprojects = sorted(root.glob("*.uproject"), key=lambda p: p.name.casefold())
            if uprojects:
                return uprojects[0].stem
        if root.name:
            return root.name
    return ""


def _resolve_release_dir_from_params(params: Mapping[str, Any]) -> Path | None:
    raw_release = str(params.get("release_dir") or params.get("dir") or params.get("root_dir") or "").strip()
    if raw_release:
        return Path(raw_release).expanduser()
    raw_root = str(params.get("project_root") or "").strip()
    if raw_root:
        return Path(raw_root).expanduser() / "Release"
    return None


def _probe_object_store_version(store: Any, prefix: str, channel: str = "stable") -> str | None:
    candidates: list[str] = []
    manifests_prefix = c.join_prefix(prefix, "manifests") + "/"
    entries = store.list_objects(manifests_prefix)
    for item in entries:
        key = str(getattr(item, "key", "") or "")
        if not key.endswith(".json") or key.endswith(".meta.json"):
            continue
        stem = Path(key).stem.strip()
        if stem:
            candidates.append(stem)

    if channel:
        try:
            latest_key = c.join_prefix(prefix, c.latest_key_for_channel(channel))
            raw = store.get_bytes(latest_key)
            data = c.load_json(raw)
            if isinstance(data, dict):
                latest_ver = str(data.get("version") or "").strip()
                if latest_ver:
                    candidates.append(latest_ver)
        except FileNotFoundError:
            pass
        except Exception:
            # 远端 404 或 latest.json 缺失不应覆盖 manifests 列表已查到的结果
            if not candidates:
                pass
    return pick_latest_version(candidates)


def _probe_local_fs_version_readonly(local_dir: Path, prefix: str, channel: str = "stable") -> tuple[str | None, str]:
    """Read-only filesystem scan of local FSStore directory (never creates directories)."""
    if not local_dir.is_dir():
        return None, "本地存储目录不存在或未挂载"
    clean_prefix = prefix.strip("/")
    base = local_dir / Path(*clean_prefix.split("/")) if clean_prefix else local_dir
    if not base.is_dir():
        return None, "未找到该项目的本地存储记录"

    candidates: list[str] = []
    manifests_dir = base / "manifests"
    if manifests_dir.is_dir():
        try:
            for item in manifests_dir.iterdir():
                if not item.is_file():
                    continue
                name = item.name
                if not name.endswith(".json") or name.endswith(".meta.json"):
                    continue
                stem = item.stem.strip()
                if stem:
                    candidates.append(stem)
        except OSError as exc:
            return None, f"读取本地存储清单目录失败：{exc}"

    if channel:
        latest_path = base / "channels" / channel / "latest.json"
        if latest_path.is_file():
            try:
                data = json.loads(latest_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    ver = str(data.get("version") or "").strip()
                    if ver:
                        candidates.append(ver)
            except (OSError, UnicodeError, ValueError, TypeError):
                pass

    version = pick_latest_version(candidates)
    if version:
        return version, f"命中版本 {version}"
    return None, "目录存在但未找到已发布版本清单"


def _build_cloud_store_if_configured(
    params: Mapping[str, Any],
    credentials: Mapping[str, str] | None = None,
) -> tuple[Any | None, str, str]:
    """Return (store_or_None, location_label, skip_reason)."""
    creds = dict(credentials or {})
    provider = str(params.get("storage_provider") or os.environ.get("STORAGE_PROVIDER") or "dogecloud").strip().lower()
    prefix = _resolve_prefix_from_params(params)
    if provider == "dogecloud":
        bucket = str(params.get("bucket") or os.environ.get("DOGECLOUD_BUCKET") or os.environ.get("OSS_BUCKET") or "").strip()
        location = f"多吉云 {bucket}/{prefix}".strip("/") if bucket else "多吉云（未配置空间）"
        access_key = str(
            creds.get("DOGECLOUD_ACCESS_KEY")
            or os.environ.get("DOGECLOUD_ACCESS_KEY")
            or params.get("dogecloud_access_key")
            or ""
        ).strip()
        secret_key = str(
            creds.get("DOGECLOUD_SECRET_KEY")
            or os.environ.get("DOGECLOUD_SECRET_KEY")
            or params.get("dogecloud_secret_key")
            or ""
        ).strip()
        if not bucket:
            return None, location, "未配置云端 Bucket，已跳过"
        if not access_key or not secret_key:
            return None, location, "未配置多吉云凭证，已跳过"
        from ..core.dogecloud_store import DogeCloudConfig, DogeCloudStore
        api_base = str(params.get("dogecloud_api_base") or os.environ.get("DOGECLOUD_API_BASE") or "https://api.dogecloud.com").strip()
        store = DogeCloudStore(
            DogeCloudConfig(
                bucket=bucket,
                prefix=prefix,
                access_key=access_key,
                secret_key=secret_key,
                api_base=api_base,
            )
        )
        return store, location, ""

    if provider == "aliyun_oss":
        endpoint = str(params.get("endpoint") or os.environ.get("OSS_ENDPOINT") or "").strip()
        region = str(params.get("region") or os.environ.get("OSS_REGION") or "").strip()
        bucket = str(params.get("bucket") or os.environ.get("OSS_BUCKET") or "").strip()
        location = f"阿里云 OSS {bucket}/{prefix}".strip("/") if bucket else "阿里云 OSS（未配置空间）"
        access_key_id = str(
            creds.get("OSS_ACCESS_KEY_ID")
            or os.environ.get("OSS_ACCESS_KEY_ID")
            or params.get("access_key_id")
            or ""
        ).strip()
        access_key_secret = str(
            creds.get("OSS_ACCESS_KEY_SECRET")
            or os.environ.get("OSS_ACCESS_KEY_SECRET")
            or params.get("access_key_secret")
            or ""
        ).strip()
        security_token = str(
            creds.get("OSS_SECURITY_TOKEN")
            or os.environ.get("OSS_SECURITY_TOKEN")
            or params.get("security_token")
            or ""
        ).strip()
        if not (endpoint and region and bucket):
            return None, location, "未配置完整的阿里云 OSS 连接参数，已跳过"
        if not (access_key_id and access_key_secret):
            return None, location, "未配置阿里云 OSS 凭证，已跳过"
        from ..core.oss_store import OSSConfig, OSSStore
        store = OSSStore(
            OSSConfig(
                endpoint=endpoint,
                region=region,
                bucket=bucket,
                access_key_id=access_key_id,
                access_key_secret=access_key_secret,
                security_token=security_token,
            )
        )
        return store, location, ""

    return None, f"{provider}（不支持）", f"不支持的云端存储服务商：{provider}"


def resolve_baseline_version(
    params: Mapping[str, Any] | None = None,
    *,
    prefix: str | None = None,
    channel: str | None = None,
    local_store_dir: str | Path | None = None,
    release_dir: str | Path | None = None,
    credentials: Mapping[str, str] | None = None,
    include_cloud: bool = True,
    include_local_release: bool = True,
    fallback_env_local_store: bool = True,
    local_store_client: Any = None,
    cloud_store_client: Any = None,
    default_local_store_resolver: Callable[[], str] | None = None,
) -> BaselineVersionResult:
    """Resolve the existing project baseline version in strict 3-tier priority:

    1. Local object store (e.g. ``R:\\`` / ``local_store_dir`` / ``LOCAPACHPATH``) -> return immediately if found
    2. Cloud OSS store (DogeCloud / Aliyun OSS) -> return immediately if found
    3. Local Release ``PakManifest.json`` -> return immediately if found
    4. None of the above -> ``is_first_pack=True`` (defaults to version ``1.00``)
    """
    cfg = dict(params or {})
    resolved_prefix = (prefix if prefix is not None else _resolve_prefix_from_params(cfg)).strip().strip("/")
    resolved_channel = str(channel if channel is not None else (cfg.get("channel") or "stable")).strip() or "stable"

    steps: list[VersionProbeStep] = []

    # ------------------------------------------------------------------
    # 第 1 级：本地对象存储（如 R:\）
    # ------------------------------------------------------------------
    raw_local_dir = str(
        local_store_dir
        if local_store_dir is not None
        else (cfg.get("local_store") or cfg.get("local_store_dir") or "")
    ).strip()
    if not raw_local_dir and fallback_env_local_store:
        if callable(default_local_store_resolver):
            raw_local_dir = str(default_local_store_resolver() or "").strip()
        else:
            try:
                from ..service import resolve_local_patch_path
                raw_local_dir = resolve_local_patch_path()
            except Exception:
                raw_local_dir = ""

    local_location = ""
    if raw_local_dir:
        base_str = raw_local_dir.rstrip("\\/")
        local_location = f"{base_str}\\{resolved_prefix}" if resolved_prefix else raw_local_dir
    elif local_store_client is not None:
        local_location = resolved_prefix or "本地存储"

    if local_store_client is not None:
        step1 = VersionProbeStep(source="local_store", label=SOURCE_LABELS["local_store"], checked=True, location=local_location)
        try:
            ver = _probe_object_store_version(local_store_client, resolved_prefix, resolved_channel)
            if ver:
                step1.found = True
                step1.version = ver
                step1.detail = f"命中版本 {ver}"
                steps.append(step1)
                return BaselineVersionResult(
                    version=ver,
                    source="local_store",
                    source_label=SOURCE_LABELS["local_store"],
                    is_first_pack=False,
                    steps=steps,
                )
            step1.detail = "未找到已发布版本"
        except Exception as exc:
            step1.error = str(exc)
            step1.detail = f"查询失败：{exc}"
        steps.append(step1)
    elif raw_local_dir:
        step1 = VersionProbeStep(source="local_store", label=SOURCE_LABELS["local_store"], checked=True, location=local_location)
        try:
            ver, detail = _probe_local_fs_version_readonly(Path(raw_local_dir).expanduser(), resolved_prefix, resolved_channel)
            step1.detail = detail
            if ver:
                step1.found = True
                step1.version = ver
                steps.append(step1)
                return BaselineVersionResult(
                    version=ver,
                    source="local_store",
                    source_label=SOURCE_LABELS["local_store"],
                    is_first_pack=False,
                    steps=steps,
                )
        except Exception as exc:
            step1.error = str(exc)
            step1.detail = f"查询失败：{exc}"
        steps.append(step1)
    else:
        steps.append(
            VersionProbeStep(
                source="local_store",
                label=SOURCE_LABELS["local_store"],
                checked=False,
                location="未配置",
                detail="未配置本地存储目录且未检测到环境变量 LOCAPACHPATH",
            )
        )

    # ------------------------------------------------------------------
    # 第 2 级：云端 OSS
    # ------------------------------------------------------------------
    if include_cloud:
        if cloud_store_client is not None:
            bucket_label = str(cfg.get("bucket") or "云端存储").strip()
            cloud_loc = f"{bucket_label}/{resolved_prefix}".strip("/")
            step2 = VersionProbeStep(source="cloud_store", label=SOURCE_LABELS["cloud_store"], checked=True, location=cloud_loc)
            try:
                ver = _probe_object_store_version(cloud_store_client, resolved_prefix, resolved_channel)
                if ver:
                    step2.found = True
                    step2.version = ver
                    step2.detail = f"命中版本 {ver}"
                    steps.append(step2)
                    return BaselineVersionResult(
                        version=ver,
                        source="cloud_store",
                        source_label=SOURCE_LABELS["cloud_store"],
                        is_first_pack=False,
                        steps=steps,
                    )
                step2.detail = "未找到已发布版本"
            except Exception as exc:
                step2.error = str(exc)
                step2.detail = f"查询云端失败：{exc}"
            steps.append(step2)
        else:
            store_obj, cloud_loc, skip_reason = _build_cloud_store_if_configured(cfg, credentials=credentials)
            if store_obj is None:
                steps.append(
                    VersionProbeStep(
                        source="cloud_store",
                        label=SOURCE_LABELS["cloud_store"],
                        checked=False,
                        location=cloud_loc,
                        detail=skip_reason or "未配置云端存储，已跳过",
                    )
                )
            else:
                step2 = VersionProbeStep(source="cloud_store", label=SOURCE_LABELS["cloud_store"], checked=True, location=cloud_loc)
                try:
                    ver = _probe_object_store_version(store_obj, resolved_prefix, resolved_channel)
                    if ver:
                        step2.found = True
                        step2.version = ver
                        step2.detail = f"命中版本 {ver}"
                        steps.append(step2)
                        return BaselineVersionResult(
                            version=ver,
                            source="cloud_store",
                            source_label=SOURCE_LABELS["cloud_store"],
                            is_first_pack=False,
                            steps=steps,
                        )
                    step2.detail = "未找到已发布版本"
                except Exception as exc:
                    step2.error = str(exc)
                    step2.detail = f"查询云端失败：{exc}"
                steps.append(step2)
    else:
        steps.append(
            VersionProbeStep(
                source="cloud_store",
                label=SOURCE_LABELS["cloud_store"],
                checked=False,
                location="已跳过",
                detail="本次未启用云端查询",
            )
        )

    # ------------------------------------------------------------------
    # 第 3 级：本地 Release/PakManifest.json
    # ------------------------------------------------------------------
    resolved_release = (
        (Path(release_dir).expanduser() if release_dir is not None and str(release_dir).strip() else _resolve_release_dir_from_params(cfg))
        if include_local_release
        else None
    )
    if not include_local_release:
        steps.append(
            VersionProbeStep(
                source="local_release",
                label=SOURCE_LABELS["local_release"],
                checked=False,
                location="已跳过",
                detail="本次未启用本地 Release 查询",
            )
        )
    elif resolved_release is not None:
        manifest_file = resolved_release / "PakManifest.json"
        step3 = VersionProbeStep(
            source="local_release",
            label=SOURCE_LABELS["local_release"],
            checked=True,
            location=str(manifest_file),
        )
        if manifest_file.is_file():
            raw_ver = read_manifest_version_fast(manifest_file)
            ver = pick_latest_version([raw_ver]) if raw_ver else None
            if ver:
                step3.found = True
                step3.version = ver
                step3.detail = f"命中版本 {ver}"
                steps.append(step3)
                return BaselineVersionResult(
                    version=ver,
                    source="local_release",
                    source_label=SOURCE_LABELS["local_release"],
                    is_first_pack=False,
                    steps=steps,
                )
            step3.detail = "PakManifest.json 存在但未包含有效版本号"
        else:
            step3.detail = "未找到 PakManifest.json"
        steps.append(step3)
    else:
        steps.append(
            VersionProbeStep(
                source="local_release",
                label=SOURCE_LABELS["local_release"],
                checked=False,
                location="未配置",
                detail="未配置 Release 目录",
            )
        )

    return BaselineVersionResult(
        version=None,
        source=None,
        source_label="",
        is_first_pack=True,
        steps=steps,
    )


next_version = compute_version
calculate_version = compute_version

__all__ = [
    "BaselineVersionResult",
    "SOURCE_LABELS",
    "VersionProbeStep",
    "calculate_version",
    "compute_build_fingerprint",
    "compute_version",
    "format_version",
    "next_version",
    "parse_version",
    "pick_latest_version",
    "read_manifest_version_fast",
    "resolve_baseline_version",
    "validate_version",
]
