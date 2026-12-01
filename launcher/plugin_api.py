"""插件公共接口，所有业务功能放入独立插件。"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QWidget


@dataclass(frozen=True)
class PluginInfo:
    id: str
    name: str
    description: str = ""
    version: str = "0.1.0"
    order: int = 100


class PluginContext(QObject):
    status_changed = Signal(str)
    log_appended = Signal(str, str, str)
    log_cleared = Signal()
    log_panel_visibility_requested = Signal(bool)
    theme_changed = Signal(object)

    def __init__(self, project_root: Path, theme_manager: Any = None) -> None:
        super().__init__()
        self.project_root = project_root
        self._theme_manager = theme_manager
        self.recent_logs: list[tuple[str, str, str]] = []

    def configure_services(self, theme_manager: Any = None) -> None:
        if theme_manager is not None:
            self._theme_manager = theme_manager

    def show_status(self, message: str) -> None:
        self.status_changed.emit(message)

    def append_log(self, message: str, level: str | None = None, source: str = "") -> None:
        item = (str(message), str(level or ""), str(source))
        self.recent_logs.append(item)
        if len(self.recent_logs) > 1000:
            del self.recent_logs[:-1000]
        self.log_appended.emit(*item)

    def log_info(self, message: str, source: str = "") -> None:
        self.append_log(message, "LOG", source)

    def log_warning(self, message: str, source: str = "") -> None:
        self.append_log(message, "WARNING", source)

    def log_error(self, message: str, source: str = "") -> None:
        self.append_log(message, "ERROR", source)

    def clear_log(self) -> None:
        self.recent_logs.clear()
        self.log_cleared.emit()

    def set_log_panel_visible(self, visible: bool) -> None:
        self.log_panel_visibility_requested.emit(bool(visible))

    def get_theme(self):
        if self._theme_manager is None:
            from launcher.theme import ThemeConfig
            return ThemeConfig()
        return self._theme_manager.config

    def list_skins(self):
        if self._theme_manager is None:
            from launcher.themes import SkinRegistry
            return SkinRegistry().list_skins()
        return self._theme_manager.list_skins()

    def reload_skins(self):
        if self._theme_manager is None:
            from launcher.themes import SkinRegistry
            return SkinRegistry().reload()
        return self._theme_manager.reload_skins()

    def get_skin(self, skin_id: str | None = None):
        if self._theme_manager is None:
            from launcher.themes import SkinRegistry
            return SkinRegistry().resolve(skin_id or "")
        return self._theme_manager.get_skin(skin_id)

    def get_user_skins_dir(self) -> Path:
        if self._theme_manager is None:
            from launcher.themes import default_user_skins_dir
            return default_user_skins_dir()
        return self._theme_manager.user_skins_dir

    def apply_theme(self, config, save: bool = True):
        from launcher.theme import ThemeConfig
        if self._theme_manager is None:
            result = ThemeConfig.from_dict(config)
            self.theme_changed.emit(result)
            return result
        result = self._theme_manager.apply(config, save=save)
        self.theme_changed.emit(result)
        return result

    def reset_theme(self):
        if self._theme_manager is None:
            from launcher.theme import ThemeConfig
            result = ThemeConfig()
            self.theme_changed.emit(result)
            return result
        result = self._theme_manager.reset()
        self.theme_changed.emit(result)
        return result


class LauncherPlugin(ABC):
    @property
    @abstractmethod
    def info(self) -> PluginInfo:
        """稳定的唯一标识与菜单信息。"""

    @abstractmethod
    def create_widget(self, context: PluginContext) -> QWidget:
        """创建页面；耗时工作须在后台线程执行。"""

    def shutdown(self) -> None:
        """关闭时释放线程等资源。"""
