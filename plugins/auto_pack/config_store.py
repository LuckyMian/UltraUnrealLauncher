"""AutoPack 偏好设置的轻量持久化。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PySide6.QtCore import QStandardPaths


DEFAULTS: dict[str, Any] = {
    "last_preset_id": "",
    "last_vcs_profile_id": "",
    "pack_mode": "local",
    "auto_continue_after_preview": True,
}


class AutoPackConfigStore:
    def __init__(self, storage: str | Path | None = None) -> None:
        if storage is None:
            base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
            storage = Path(base) / "UltraUnrealLauncher" / "auto_pack.json"
        self.storage = Path(storage)

    def load(self) -> dict[str, Any]:
        values = dict(DEFAULTS)
        try:
            raw = json.loads(self.storage.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                values.update({key: raw[key] for key in DEFAULTS if key in raw})
        except (OSError, ValueError, TypeError):
            pass
        values["last_preset_id"] = str(values["last_preset_id"] or "")
        values["last_vcs_profile_id"] = str(values["last_vcs_profile_id"] or "")
        values["pack_mode"] = "publish" if values["pack_mode"] == "publish" else "local"
        values["auto_continue_after_preview"] = bool(values["auto_continue_after_preview"])
        return values

    def save(self, values: dict[str, Any] | None = None, **updates: Any) -> dict[str, Any]:
        result = self.load()
        if values:
            result.update({key: values[key] for key in DEFAULTS if key in values})
        result.update({key: value for key, value in updates.items() if key in DEFAULTS})
        self.storage.parent.mkdir(parents=True, exist_ok=True)
        temp = self.storage.with_suffix(self.storage.suffix + ".tmp")
        temp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(self.storage)
        return result

    @property
    def last_preset_id(self) -> str:
        return self.load()["last_preset_id"]

    @property
    def last_vcs_profile_id(self) -> str:
        return self.load()["last_vcs_profile_id"]

    @property
    def pack_mode(self) -> str:
        return self.load()["pack_mode"]

    @property
    def auto_continue_after_preview(self) -> bool:
        return self.load()["auto_continue_after_preview"]


ConfigStore = AutoPackConfigStore
