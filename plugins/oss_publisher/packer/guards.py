"""发布前全局产物、防漏和删除门禁。"""

from __future__ import annotations

import fnmatch
import json
import os
from pathlib import Path
from typing import Iterable

from .config import IO_CONTAINER_EXTS, PackError

_SENSITIVE_SUFFIXES = {".uplugin", ".upluginmanifest", ".locres", ".json", ".csv"}
_ASSET_SUFFIXES = {".uasset", ".umap", ".uexp", ".ubulk", ".uptnl"}


def _rel(value) -> str:
    return str(getattr(value, "rel", value)).replace("\\", "/").lstrip("./")


def check_required_global_artifacts(cooked_root, collected_rels: Iterable, manifest) -> None:
    root = Path(cooked_root)
    collected = {_rel(item).lower(): _rel(item) for item in collected_rels}
    effective = {str(key).replace("\\", "/").lower() for key in manifest.effective_files()}
    required = []
    patterns = ("**/ShaderArchive-*.ushaderbytecode", "**/ShaderTypeInfo-*.stinfo", "**/GlobalShaderCache-*.bin", "**/AssetRegistry.bin")
    for current_root, directories, filenames in os.walk(root):
        directories[:] = [name for name in directories if name.lower() not in {".git", "saved", "metadata"}]
        for filename in filenames:
            path = Path(current_root) / filename
            relative = path.relative_to(root).as_posix()
            if any(fnmatch.fnmatch(relative.lower(), pattern.lower()) or fnmatch.fnmatch(path.name.lower(), pattern.replace("**/", "").lower()) for pattern in patterns):
                required.append(path)
    missing = []
    for path in required:
        rel = path.relative_to(root).as_posix()
        if rel.lower() not in collected or rel.lower() not in effective:
            missing.append(rel)
    if missing:
        raise PackError("Cooked 全局产物未进入收集结果或逻辑生效层", "ERR_SHADER_ARTIFACT_MISSING", sorted(missing))


def verify_effective_records(manifest, sources: Iterable) -> None:
    source_map = {_rel(item): item for item in sources}
    normalized = {key.lower(): value for key, value in source_map.items()}
    details = []
    effective = manifest.effective_files()
    for rel, record in sorted(effective.items()):
        source = normalized.get(rel.lower())
        if source is None:
            details.append(rel)
            continue
        if int(getattr(source, "size", -1)) != int(record.size):
            details.append(f"{rel}: size")
            continue
        if record.sha1 and str(getattr(source, "sha1", "")).lower() != record.sha1.lower():
            details.append(f"{rel}: sha1")
    effective_keys = {rel.lower() for rel in effective}
    source_keys = set(source_map)
    for rel, source in source_map.items():
        if rel.lower() in effective_keys:
            continue
        if manifest.mode == "io" and rel.lower().endswith(".uexp"):
            stem = Path(rel).with_suffix("").as_posix().lower()
            has_container_source = any(
                Path(key).with_suffix("").as_posix().lower() == stem
                and Path(key).suffix.lower() in IO_CONTAINER_EXTS
                for key in source_keys
            )
            if not has_container_source:
                continue
        details.append(f"{rel}: orphan")
    if details:
        raise PackError("PakManifest 与磁盘源文件不一致", "ERR_PACK_VERIFICATION_FAILED", sorted(details))


def classify_deleted_files(deleted_rels: Iterable[str]) -> dict[str, list[str]]:
    assets: list[str] = []
    sensitive: list[str] = []
    for raw in deleted_rels:
        rel = str(raw).replace("\\", "/")
        lower = rel.lower()
        parts = lower.split("/")
        is_sensitive = (
            (len(parts) >= 2 and parts[-2] == "config" and lower.endswith(".ini"))
            or lower.endswith(tuple(_SENSITIVE_SUFFIXES))
            or lower.startswith("data/")
            or "/data/" in lower
        )
        if is_sensitive:
            sensitive.append(rel)
        elif lower.endswith(tuple(_ASSET_SUFFIXES)):
            assets.append(rel)
        else:
            sensitive.append(rel)
    return {"assets": sorted(assets), "sensitive": sorted(sensitive)}


def check_sensitive_deletions(deleted_rels: Iterable[str], allow_shadowed_deletes: bool = False) -> list[str]:
    sensitive = classify_deleted_files(deleted_rels)["sensitive"]
    if sensitive and not allow_shadowed_deletes:
        raise PackError("检测到敏感非资产删除，建议改用 compact", "ERR_SHADOWED_SENSITIVE_DELETE", sensitive)
    return sensitive


def _source_rel(value) -> str:
    return str(getattr(value, "rel", value)).replace("\\", "/").strip().lstrip("./")


def _manifest_rel(value: str) -> str:
    rel = str(value).replace("\\", "/").strip()
    while rel.startswith("../"):
        rel = rel[3:]
    while rel.startswith("./"):
        rel = rel[2:]
    return rel.lstrip("/")


def _plugin_name_from_path(value: str) -> str:
    return Path(value).stem.lower()


def _runtime_plugins(project_data: dict) -> list[str]:
    required: list[str] = []
    for item in project_data.get("Plugins", []):
        if not isinstance(item, dict) or item.get("Enabled") is not True:
            continue
        if item.get("Optional") is True:
            continue
        allow = item.get("TargetAllowList")
        if isinstance(allow, list) and allow and not {str(value).lower() for value in allow} & {"game", "client"}:
            continue
        deny = item.get("TargetDenyList")
        if isinstance(deny, list) and "game" in {str(value).lower() for value in deny}:
            continue
        supported = item.get("SupportedTargetPlatforms")
        if isinstance(supported, list) and supported and not {str(value).lower() for value in supported} & {"win64", "windows"}:
            continue
        name = item.get("Name")
        if isinstance(name, str) and name.strip():
            required.append(name.strip())
    return required


def check_uproject_plugin_consistency(sources, project_name: str) -> None:
    sources = list(sources)
    source_rels = {_source_rel(item) for item in sources}
    source_keys = {rel.lower() for rel in source_rels}
    uproject_rel = f"{project_name}/{project_name}.uproject"
    manifest_rel = f"{project_name}/Plugins/{project_name}.upluginmanifest"
    uproject_key = uproject_rel.lower()
    manifest_key = manifest_rel.lower()
    uproject_source = next((rel for rel in source_rels if rel.lower() == uproject_key), None)
    manifest_source = next((rel for rel in source_rels if rel.lower() == manifest_key), None)
    if uproject_source is None:
        return

    def load_json(rel: str, label: str) -> dict:
        source = next(item for item in sources if _source_rel(item).lower() == rel.lower())
        try:
            data = json.loads(Path(getattr(source, "src", source)).read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            raise PackError(f"无法解析 {label} JSON: {rel}: {exc}", "ERR_PLUGIN_MISMATCH", [rel]) from exc
        if not isinstance(data, dict):
            raise PackError(f"{label} JSON 根节点必须是对象: {rel}", "ERR_PLUGIN_MISMATCH", [rel])
        return data

    project_data = load_json(uproject_source, ".uproject")
    required_plugins = _runtime_plugins(project_data)
    if manifest_source is None:
        if required_plugins:
            details = [f"{manifest_rel} (missing .upluginmanifest)"]
            details.extend(f"{name} (not in upluginmanifest)" for name in required_plugins)
            raise PackError(".uproject 与 upluginmanifest 插件列表不一致，已中止打包以防启动崩溃", "ERR_PLUGIN_MISMATCH", sorted(set(details), key=str.lower))
        return

    manifest_data = load_json(manifest_source, ".upluginmanifest")
    contents = manifest_data.get("Contents")
    if not isinstance(contents, list):
        raise PackError(".upluginmanifest 缺少有效的 Contents 列表", "ERR_PLUGIN_MISMATCH", [manifest_rel])
    manifest_plugins: set[str] = set()
    manifest_paths: dict[str, str] = {}
    for item in contents:
        if not isinstance(item, dict) or not isinstance(item.get("File"), str):
            continue
        rel = _manifest_rel(item["File"])
        if not rel.lower().endswith(".uplugin"):
            continue
        manifest_paths.setdefault(rel.lower(), rel)
        manifest_plugins.add(_plugin_name_from_path(rel))
    packaged_uplugins = {
        Path(rel).stem.lower(): rel
        for rel in source_rels
        if rel.lower().endswith(".uplugin")
    }
    problems: list[str] = []
    for name in required_plugins:
        lowered = name.lower()
        if lowered not in manifest_plugins:
            problems.append(f"{name} (not in upluginmanifest)")
        if lowered not in packaged_uplugins:
            problems.append(f"{name} (missing .uplugin)")
    for key in sorted(manifest_paths):
        if key not in source_keys:
            problems.append(f"{manifest_paths[key]} (missing .uplugin)")
    if problems:
        raise PackError(".uproject 与 upluginmanifest 插件列表不一致，已中止打包以防启动崩溃", "ERR_PLUGIN_MISMATCH", sorted(set(problems), key=str.lower))


def check_io_container_integrity(manifest) -> None:
    """校验 IoStore 模式下所有 .pak 分包均配对同名 .utoc 容器。

    UE 5.7 在启用 IoStore（存在 global.utoc）时默认开启
    ``FPakPlatformFile::bMountFailOnMissingUtoc = true``，任何缺少同名 ``.utoc``
    的纯 ``.pak`` 分包都会被引擎直接拒绝挂载（若 ``.uproject`` 落入该包会导致启动报
    ``Failed to open descriptor file``）。
    """
    if getattr(manifest, "mode", None) != "io":
        return
    paks = list(getattr(manifest, "paks", []) or [])
    has_io_store = bool(getattr(manifest, "global_artifacts", None)) or any(
        bool(getattr(entry, "is_container", False)) for entry in paks
    )
    if not has_io_store:
        return
    invalid_ids: list[str] = []
    for entry in paks:
        artifacts = [str(item).replace("\\", "/") for item in (getattr(entry, "artifacts", []) or [])]
        has_pak = any(path.lower().endswith(".pak") for path in artifacts)
        has_utoc = any(path.lower().endswith(".utoc") for path in artifacts)
        if has_pak and not has_utoc:
            invalid_ids.append(str(getattr(entry, "id", "") or (artifacts[0] if artifacts else "<unknown>")))
    if invalid_ids:
        raise PackError(
            "IoStore 模式下检测到缺少 .utoc 配对容器的纯 .pak 分包，UE 启动时将拒绝挂载",
            "ERR_IO_MISSING_UTOC",
            sorted(invalid_ids, key=str.lower),
        )


__all__ = [
    "check_required_global_artifacts",
    "check_io_container_integrity",
    "verify_effective_records",
    "classify_deleted_files",
    "check_sensitive_deletions",
    "check_uproject_plugin_consistency",
]
