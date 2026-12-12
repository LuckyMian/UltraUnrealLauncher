"""AutoPack 多配置方案原子持久化与导入导出（参考 OSS 打包预设规范）。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import tempfile
from typing import Any

from PySide6.QtCore import QStandardPaths

from .models import DEFAULT_MIN_FREE_DISK_GB, DEFAULT_SLIM_MODE, SlimMode, serialize_enabled_steps

SCHEMA_VERSION = 1
EXPORT_KIND = "auto_pack_config"
MAX_CONFIG_BYTES = 1 << 20

VALID_SLIM_MODES = frozenset(mode.value for mode in SlimMode)

CONFIG_FIELDS = frozenset(
    {
        "id",
        "config_name",
        "oss_preset_id",
        "oss_preset_name",
        "vcs_profile_id",
        "vcs_profile_name",
        "min_free_disk_gb",
        "auto_continue_after_preview",
        "publish_online",
        "project_pull_only",
        "enabled_steps",
        "slim_mode",
    }
)

LEGACY_PREFERENCE_FIELDS = frozenset(
    {
        "last_preset_id",
        "last_vcs_profile_id",
        "pack_mode",
        "auto_continue_after_preview",
        "min_free_disk_gb",
    }
)


def default_config_values() -> dict[str, Any]:
    """返回单条自动打包配置的默认值（不含 id）。"""
    return {
        "config_name": "",
        "oss_preset_id": "",
        "oss_preset_name": "",
        "vcs_profile_id": "",
        "vcs_profile_name": "",
        "min_free_disk_gb": DEFAULT_MIN_FREE_DISK_GB,
        "auto_continue_after_preview": True,
        "publish_online": False,
        "project_pull_only": False,
        "enabled_steps": serialize_enabled_steps(None),
        "slim_mode": DEFAULT_SLIM_MODE.value,
    }


def _clean_single_config(raw: Any, *, require_id: bool = True) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("自动打包配置项无效")
    item = default_config_values()
    if require_id:
        cfg_id = raw.get("id")
        if not isinstance(cfg_id, str) or not cfg_id.strip():
            raise ValueError("配置 ID 缺失或无效")
        item["id"] = cfg_id.strip()
    elif isinstance(raw.get("id"), str) and raw["id"].strip():
        item["id"] = raw["id"].strip()

    for str_key in ("config_name", "oss_preset_id", "oss_preset_name", "vcs_profile_id", "vcs_profile_name"):
        if str_key in raw:
            val = raw[str_key]
            if not isinstance(val, str):
                raise ValueError(f"{str_key} 必须为字符串")
            item[str_key] = val.strip()

    if "auto_continue_after_preview" in raw:
        val = raw["auto_continue_after_preview"]
        if type(val) is not bool:
            raise ValueError("auto_continue_after_preview 必须为布尔值")
        item["auto_continue_after_preview"] = val

    if "publish_online" in raw:
        if not isinstance(raw["publish_online"], bool):
            raise ValueError("publish_online 必须为布尔值")
        item["publish_online"] = raw["publish_online"]
    if "project_pull_only" in raw:
        val = raw["project_pull_only"]
        if type(val) is not bool:
            raise ValueError("project_pull_only 必须为布尔值")
        item["project_pull_only"] = val

    if "min_free_disk_gb" in raw:
        val = raw["min_free_disk_gb"]
        if type(val) is not int or not 0 <= val <= 100000:
            raise ValueError("min_free_disk_gb 必须为 0 到 100000 之间的整数")
        item["min_free_disk_gb"] = val

    if "enabled_steps" in raw:
        steps_raw = raw["enabled_steps"]
        if not isinstance(steps_raw, dict):
            raise ValueError("enabled_steps 必须为对象")
        for step_key, step_val in steps_raw.items():
            if not isinstance(step_key, str) or type(step_val) is not bool:
                raise ValueError("enabled_steps 的键必须为字符串且值必须为布尔值")
        item["enabled_steps"] = serialize_enabled_steps(steps_raw)
    else:
        item["enabled_steps"] = serialize_enabled_steps(None)

    if "slim_mode" in raw:
        slim_raw = raw["slim_mode"]
        if not isinstance(slim_raw, str) or slim_raw.strip().lower() not in VALID_SLIM_MODES:
            raise ValueError("slim_mode 必须为有效的项目瘦身选项")
        item["slim_mode"] = slim_raw.strip().lower()

    return item


class AutoPackConfigStore:
    """支持多配置方案、原子写入、损坏保留与旧版偏好自动迁移的存储类。"""

    def __init__(self, storage: str | Path | None = None) -> None:
        if storage is None:
            base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
            storage = Path(base) / "UltraUnrealLauncher" / "auto_pack.json"
        self.storage = Path(storage)
        self.storage_error = False
        self.migrated_from_legacy = False
        self.configs: list[dict[str, Any]] = []
        self.last_config_id: str = ""
        self.load()

    @staticmethod
    def _clean(configs: Any) -> list[dict[str, Any]]:
        if not isinstance(configs, list):
            raise ValueError("配置列表无效")
        cleaned: list[dict[str, Any]] = []
        ids: set[str] = set()
        for raw in configs:
            item = _clean_single_config(raw, require_id=True)
            if item["id"] in ids:
                raise ValueError("配置 ID 重复")
            ids.add(item["id"])
            cleaned.append(item)
        return cleaned

    @staticmethod
    def _migrate_legacy_dict(raw: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
        try:
            min_disk = int(raw.get("min_free_disk_gb", DEFAULT_MIN_FREE_DISK_GB))
        except (ValueError, TypeError):
            min_disk = DEFAULT_MIN_FREE_DISK_GB
        min_disk = max(0, min(100000, min_disk))
        migrated = _clean_single_config(
            {
                "id": "migrated-default",
                "config_name": "默认配置",
                "oss_preset_id": str(raw.get("last_preset_id") or ""),
                "oss_preset_name": "",
                "vcs_profile_id": str(raw.get("last_vcs_profile_id") or ""),
                "vcs_profile_name": "",
                "min_free_disk_gb": min_disk,
                "auto_continue_after_preview": bool(raw.get("auto_continue_after_preview", True)),
                "enabled_steps": serialize_enabled_steps(None),
            },
            require_id=True,
        )
        return [migrated], migrated["id"]

    def load(self) -> None:
        self.storage_error = False
        self.migrated_from_legacy = False
        self.configs = []
        self.default_preset = default_config_values()
        self.last_config_id = ""
        if not self.storage.exists():
            return
        try:
            metadata = self.storage.stat()
            if not stat.S_ISREG(metadata.st_mode):
                raise ValueError("配置必须是普通文件")
            if metadata.st_size > MAX_CONFIG_BYTES:
                raise ValueError("配置过大")
            with self.storage.open("rb") as stream:
                raw_bytes = stream.read(MAX_CONFIG_BYTES + 1)
            if len(raw_bytes) > MAX_CONFIG_BYTES:
                raise ValueError("配置过大")
            value = json.loads(raw_bytes.decode("utf-8-sig"))
            if not isinstance(value, dict):
                raise ValueError("配置根节点必须为对象")

            if "schema_version" in value or "configs" in value:
                if type(value.get("schema_version")) is not int or value["schema_version"] != SCHEMA_VERSION:
                    raise ValueError("不支持的配置格式版本")
                self.configs = self._clean(value.get("configs"))
                self.default_preset = _clean_single_config(value.get("default_preset", {}), require_id=False)
                last_id = value.get("last_config_id", "")
                if not isinstance(last_id, str):
                    raise ValueError("最后选用配置 ID 无效")
                self.last_config_id = last_id
            elif any(key in value for key in LEGACY_PREFERENCE_FIELDS):
                self.configs, self.last_config_id = self._migrate_legacy_dict(value)
                self.migrated_from_legacy = True
            else:
                raise ValueError("不支持的配置格式")
        except (OSError, UnicodeError, ValueError, KeyError, TypeError, AttributeError):
            self.storage_error = True
            self.configs = []
            self.last_config_id = ""

    def save(self) -> None:
        if self.storage_error:
            raise ValueError("配置文件损坏，原文件已保留，请先修复或移走配置文件再保存")
        configs = self._clean(self.configs)
        if not isinstance(self.last_config_id, str):
            raise ValueError("最后选用配置 ID 无效")
        payload = {
            "schema_version": SCHEMA_VERSION,
            "configs": configs,
            "default_preset": _clean_single_config(self.default_preset, require_id=False),
            "last_config_id": self.last_config_id,
        }
        raw = (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        if len(raw) > MAX_CONFIG_BYTES:
            raise ValueError("配置过大（最大 1 MiB），原配置已保留")
        self.storage.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".auto-pack-", suffix=".tmp", dir=self.storage.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.storage)
            self.configs = configs
            self.migrated_from_legacy = False
        finally:
            Path(name).unlink(missing_ok=True)

    def get_config(self, config_id: str) -> dict[str, Any] | None:
        target = str(config_id or "").strip()
        if not target:
            return None
        for cfg in self.configs:
            if cfg["id"] == target:
                return dict(cfg)
        return None

    def set_last_config_id(self, config_id: str) -> None:
        target = str(config_id or "").strip()
        if self.storage_error or target == self.last_config_id:
            return
        if not self.configs and not self.storage.exists():
            self.last_config_id = target
            return
        self.last_config_id = target
        try:
            self.save()
        except (OSError, ValueError):
            pass


def _clean_export_config(config: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(config, dict):
        raise ValueError("配置无效")
    candidate = dict(config)
    candidate.setdefault("id", "exported")
    cleaned = _clean_single_config(candidate, require_id=True)
    return {key: value for key, value in cleaned.items() if key in CONFIG_FIELDS}


def export_config_file(path: str | Path, config: dict[str, Any]) -> None:
    target = Path(path)
    if target.exists() and not target.is_file():
        raise ValueError("目标必须是普通文件")
    payload = {
        "schema_version": SCHEMA_VERSION,
        "kind": EXPORT_KIND,
        "config": _clean_export_config(config),
    }
    raw = (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError("配置文件过大")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".auto-pack-export-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, target)
    finally:
        Path(name).unlink(missing_ok=True)


def import_config_file(path: str | Path) -> dict[str, Any]:
    target = Path(path)
    if not target.is_file() or target.stat().st_size > MAX_CONFIG_BYTES:
        raise ValueError("配置文件必须是 1 MiB 以内的普通文件")
    raw = target.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raise ValueError("配置文件不允许 UTF-8 BOM")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise ValueError("配置文件不是有效 UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("配置文件根节点无效")
    if value.get("kind") == EXPORT_KIND:
        config = value.get("config")
    elif "configs" in value:
        configs = value.get("configs")
        if not isinstance(configs, list) or len(configs) != 1:
            raise ValueError("auto_pack.json 必须只包含一条配置")
        config = configs[0]
    else:
        config = value
    if not isinstance(config, dict):
        raise ValueError("配置对象无效")
    cleaned = _clean_single_config(config, require_id=False)
    return {key: value for key, value in cleaned.items() if key in CONFIG_FIELDS and key != "id"}


ConfigStore = AutoPackConfigStore
