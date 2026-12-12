"""远程通信桥接插件配置原子持久化（默认位于 GenericDataLocation/UltraUnrealLauncher/remote_bridge.json）。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from typing import Any

from PySide6.QtCore import QStandardPaths

from .contracts.models import ChannelConfig

SCHEMA_VERSION = 1


def default_config_path() -> Path:
    base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
    root = Path(base) if base else (Path.home() / ".local/share")
    return root / "UltraUnrealLauncher" / "remote_bridge.json"


class RemoteBridgeConfigStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path if path is not None else default_config_path()

    def load(self) -> list[ChannelConfig]:
        if not self.path.is_file():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        items = raw.get("channels") if isinstance(raw, dict) else None
        if not isinstance(items, list):
            return []
        configs: list[ChannelConfig] = []
        seen: set[str] = set()
        for item in items:
            try:
                cfg = ChannelConfig.from_dict(item)
            except ValueError:
                continue
            if cfg.channel_id in seen:
                continue
            seen.add(cfg.channel_id)
            configs.append(cfg)
        return configs

    def save(self, channels: list[ChannelConfig]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "channels": [cfg.to_dict() for cfg in channels],
        }
        data = json.dumps(payload, ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(prefix=".remote_bridge_", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(data)
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
