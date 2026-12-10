"""基于 PyDracula 体系的全局主题引擎、皮肤注册与持久化。

视觉风格与部分交互模式致敬并改编自 Wanderson M. Pimenta 的开源项目
Modern_GUI_PyDracula_PySide6_or_PyQt6（MIT License）。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re

from PySide6.QtCore import QIODevice, QObject, QSaveFile, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QWidget

from launcher.themes import (
    DEFAULT_SKIN_ID,
    ICONS_DIR,
    SkinInfo,
    SkinRegistry,
    default_user_skins_dir,
)

LEGACY_PRESET_MAP = {
    "midnight": "py_dracula_dark",
    "obsidian": "py_dracula_dark",
    "nord": "py_dracula_nord",
    "daylight": "py_dracula_light",
}


DEFAULT_LOG_COLOR_INFO = "#f0f4f8"
DEFAULT_LOG_COLOR_WARNING = "#f5c542"
DEFAULT_LOG_COLOR_ERROR = "#ff5c5c"
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _normalize_hex_color(value: object, default: str) -> str:
    text = str(value or "").strip()
    if _HEX_COLOR_RE.fullmatch(text):
        return text.lower()
    return default


@dataclass
class ThemeConfig:
    skin_id: str = DEFAULT_SKIN_ID
    font_family: str = "Microsoft YaHei UI"
    font_size: int = 14
    use_custom_titlebar: bool = True
    log_color_info: str = DEFAULT_LOG_COLOR_INFO
    log_color_warning: str = DEFAULT_LOG_COLOR_WARNING
    log_color_error: str = DEFAULT_LOG_COLOR_ERROR
    log_row_tint: bool = True

    def __post_init__(self) -> None:
        self.skin_id = str(self.skin_id or DEFAULT_SKIN_ID).strip() or DEFAULT_SKIN_ID
        self.font_family = str(self.font_family or "Microsoft YaHei UI").strip() or "Microsoft YaHei UI"
        try:
            self.font_size = max(10, min(22, int(self.font_size)))
        except (TypeError, ValueError):
            self.font_size = 14
        self.use_custom_titlebar = bool(self.use_custom_titlebar)
        self.log_color_info = _normalize_hex_color(self.log_color_info, DEFAULT_LOG_COLOR_INFO)
        self.log_color_warning = _normalize_hex_color(self.log_color_warning, DEFAULT_LOG_COLOR_WARNING)
        self.log_color_error = _normalize_hex_color(self.log_color_error, DEFAULT_LOG_COLOR_ERROR)
        self.log_row_tint = bool(self.log_row_tint)

    def log_colors(self) -> dict[str, str]:
        return {
            "LOG": self.log_color_info,
            "WARNING": self.log_color_warning,
            "ERROR": self.log_color_error,
        }

    @classmethod
    def from_dict(cls, value: object) -> "ThemeConfig":
        if isinstance(value, cls):
            return cls(
                value.skin_id,
                value.font_family,
                value.font_size,
                value.use_custom_titlebar,
                value.log_color_info,
                value.log_color_warning,
                value.log_color_error,
                value.log_row_tint,
            )
        if not isinstance(value, dict):
            return cls()
        raw_skin = value.get("skin_id")
        if not raw_skin and "preset" in value:
            raw_skin = LEGACY_PRESET_MAP.get(str(value.get("preset") or "").strip().lower(), DEFAULT_SKIN_ID)
        return cls(
            skin_id=str(raw_skin or DEFAULT_SKIN_ID),
            font_family=str(value.get("font_family", "Microsoft YaHei UI")),
            font_size=value.get("font_size", 14),  # type: ignore[arg-type]
            use_custom_titlebar=value.get("use_custom_titlebar", True),
            log_color_info=_normalize_hex_color(value.get("log_color_info"), DEFAULT_LOG_COLOR_INFO),
            log_color_warning=_normalize_hex_color(value.get("log_color_warning"), DEFAULT_LOG_COLOR_WARNING),
            log_color_error=_normalize_hex_color(value.get("log_color_error"), DEFAULT_LOG_COLOR_ERROR),
            log_row_tint=bool(value.get("log_row_tint", True)),
        )


def _rewrite_qss_assets(raw_qss: str, is_light: bool) -> str:
    icon_dir = ICONS_DIR.as_posix()
    check_svg = f"{icon_dir}/{'check_dark.svg' if is_light else 'check_light.svg'}"
    arrow_down_svg = f"{icon_dir}/{'chevron_down_dark.svg' if is_light else 'chevron_down_light.svg'}"
    arrow_up_svg = f"{icon_dir}/{'chevron_up_dark.svg' if is_light else 'chevron_up_light.svg'}"
    text = raw_qss.replace("{{ICON_DIR}}", icon_dir)
    # 兼容直接从 PyDracula 仓库复制过来的 .qss 资源路径
    text = text.replace(":/icons/images/icons/cil-check-alt.png", check_svg)
    text = text.replace(":/icons/images/icons/cil-arrow-bottom.png", arrow_down_svg)
    text = text.replace(":/icons/images/icons/cil-arrow-top.png", arrow_up_svg)
    return text


def build_stylesheet(config: ThemeConfig, registry: SkinRegistry | None = None) -> str:
    config = ThemeConfig.from_dict(config)
    active_registry = registry or SkinRegistry()
    skin = active_registry.resolve(config.skin_id)
    raw_qss = ""
    is_light = False
    if skin is not None:
        is_light = skin.category == "light"
        try:
            raw_qss = skin.qss_path.read_text(encoding="utf-8")
        except OSError:
            fallback = active_registry.resolve(DEFAULT_SKIN_ID)
            if fallback is not None and fallback.qss_path.is_file():
                is_light = fallback.category == "light"
                raw_qss = fallback.qss_path.read_text(encoding="utf-8", errors="ignore")

    qss = _rewrite_qss_assets(raw_qss, is_light=is_light)
    family = config.font_family.replace("'", "\\'")
    link_color = "#6b4ce6" if is_light else "#bd93f9"
    link_hover = "#5235c2" if is_light else "#ff79c6"
    rail_bg = "#eef0f7" if is_light else "#21252b"
    rail_border = "#cfd4e6" if is_light else "#44475a"
    rail_btn_bg = "#ffffff" if is_light else "#2c313c"
    rail_btn_fg = "#282a36" if is_light else "#f8f8f2"
    rail_btn_hover_bg = "#6272a4" if is_light else "#3c4454"
    rail_btn_hover_fg = "#ffffff" if is_light else "#ff79c6"
    badge_fg = "#d93025" if is_light else "#ff79c6"
    # 末尾附加全局字体字号覆盖与三色日志终端底色保护，确保自定义 .qss 也不会破坏可读性
    overrides = f"""
/* 全局字体覆盖与三色日志终端保护 */
QMainWindow, QDialog, QWidget {{
    font-family: '{family}';
    font-size: {config.font_size}px;
}}
QFrame#bgApp {{
    border: none;
    border-radius: 0px;
}}
QFrame#contentTopBg {{
    padding: 0px;
}}
QFrame#logCollapsedRail {{
    background-color: {rail_bg};
    border-left: 1px solid {rail_border};
}}
QToolButton#logExpandRailBtn {{
    background-color: {rail_btn_bg};
    color: {rail_btn_fg};
    border: 1px solid {rail_border};
    border-radius: 6px;
    padding: 10px 2px;
    font-size: 12px;
    font-weight: 600;
}}
QToolButton#logExpandRailBtn:hover {{
    background-color: {rail_btn_hover_bg};
    color: {rail_btn_hover_fg};
    border-color: {link_hover};
}}
QLabel#logRailBadge {{
    color: {badge_fg};
    font-size: 10px;
    font-weight: 700;
    background: transparent;
}}
QSplitter::handle:horizontal {{
    width: 4px;
}}
QSplitter::handle:vertical {{
    height: 4px;
}}
QSplitter::handle:hover {{
    background-color: {link_hover};
}}
QScrollArea#logPrefixScroll {{
    background: transparent;
    border: none;
}}
QWidget#logPrefixContainer {{
    background: transparent;
}}
QPushButton#logPrefixChip {{
    padding: 2px 8px;
    border-radius: 10px;
    font-size: 11px;
    min-width: 0px;
}}
QPushButton#logPrefixChip[chipState="only"] {{
    background-color: {link_color};
    color: #141622;
    border-color: {link_color};
    font-weight: 700;
}}
QPushButton#logPrefixChip[chipState="muted"] {{
    opacity: 0.55;
    text-decoration: line-through;
}}
QPushButton#logLevelBtn {{
    padding: 3px 8px;
    border-radius: 5px;
    font-size: 11px;
    min-width: 0px;
}}
QListView#unityLogList {{
    background-color: #0f131a;
    color: {config.log_color_info};
    border: 1px solid {rail_border};
    border-radius: 6px;
    font-family: 'Consolas';
    font-size: 13px;
    outline: none;
}}
QFrame#logDetailPanel {{
    background-color: #131822;
    border: 1px solid {rail_border};
    border-radius: 6px;
}}
QLabel#logDetailMeta {{
    color: #c5d0e6;
    font-size: 12px;
    background: transparent;
}}
QPlainTextEdit#logDetailView {{
    background-color: #131822;
    color: {config.log_color_info};
    border: none;
    font-family: 'Consolas';
    font-size: 12px;
    padding: 2px 4px;
}}
QLabel#title {{
    font-size: {config.font_size + 10}px;
}}
QLabel#brand {{
    font-size: {config.font_size + 3}px;
}}
QPushButton#pluginVersionLink {{
    background-color: transparent;
    border: none;
    padding: 0px 2px;
    margin: 0px;
    color: {link_color};
    font-size: {max(11, config.font_size - 1)}px;
    text-align: left;
}}
QPushButton#pluginVersionLink:hover {{
    color: {link_hover};
    text-decoration: underline;
    background-color: transparent;
}}
QPushButton#pluginVersionLink:pressed {{
    color: {link_hover};
    background-color: transparent;
}}
QPlainTextEdit#cmdLogView {{
    background-color: #0f131a;
    color: #f0f4f8;
    font-family: 'Consolas';
    font-size: 13px;
}}
"""
    return f"{qss}\n{overrides}"


class ThemeManager(QObject):
    changed = Signal(object)

    def __init__(
        self,
        storage: str | Path | None = None,
        parent: QObject | None = None,
        user_skins_dir: str | Path | None = None,
        builtin_skins_dir: str | Path | None = None,
    ) -> None:
        super().__init__(parent)
        if storage is None:
            local_app_data = os.environ.get("LOCALAPPDATA")
            base = Path(local_app_data) if local_app_data else Path.home() / "AppData/Local"
            storage = base / "UltraUnrealLauncher" / "appearance.json"
        self.storage = Path(storage)
        self.registry = SkinRegistry(
            builtin_dir=Path(builtin_skins_dir) if builtin_skins_dir is not None else None,
            user_dir=Path(user_skins_dir) if user_skins_dir is not None else default_user_skins_dir(),
        )
        self.config = self.load()

    @property
    def user_skins_dir(self) -> Path:
        return self.registry.user_dir

    def list_skins(self) -> list[SkinInfo]:
        return self.registry.list_skins()

    def reload_skins(self) -> list[SkinInfo]:
        return self.registry.reload()

    def get_skin(self, skin_id: str | None = None) -> SkinInfo | None:
        return self.registry.resolve(skin_id or self.config.skin_id)

    def _normalize_config(self, config: ThemeConfig) -> ThemeConfig:
        normalized = ThemeConfig.from_dict(config)
        resolved = self.registry.resolve(normalized.skin_id)
        if resolved is not None and resolved.id != normalized.skin_id:
            normalized.skin_id = resolved.id
        return normalized

    def load(self) -> ThemeConfig:
        try:
            loaded = ThemeConfig.from_dict(json.loads(self.storage.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            loaded = ThemeConfig()
        return self._normalize_config(loaded)

    def save(self, config: ThemeConfig | None = None) -> None:
        normalized = self._normalize_config(config or self.config)
        self.storage.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(asdict(normalized), ensure_ascii=False, indent=2).encode("utf-8")
        target = QSaveFile(str(self.storage))
        if not target.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(target.errorString())
        if target.write(payload) != len(payload):
            target.cancelWriting()
            raise OSError(target.errorString())
        if not target.commit():
            raise OSError(target.errorString())
        self.config = normalized

    def apply(self, config: ThemeConfig, save: bool = True, target: QWidget | None = None) -> ThemeConfig:
        normalized = self._normalize_config(config)
        self.config = normalized
        if save:
            self.save(normalized)
        app = QApplication.instance()
        stylesheet = build_stylesheet(normalized, registry=self.registry)
        if app is not None:
            app.setFont(QFont(normalized.font_family, normalized.font_size))
            app.setStyleSheet(stylesheet)
        elif target is not None:
            target.setStyleSheet(stylesheet)
        self.changed.emit(normalized)
        return normalized

    def reset(self, save: bool = True, target: QWidget | None = None) -> ThemeConfig:
        return self.apply(ThemeConfig(), save=save, target=target)
