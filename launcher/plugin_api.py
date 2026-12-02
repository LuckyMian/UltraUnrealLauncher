"""插件公共接口，所有业务功能放入独立插件。"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QWidget

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PluginInfo:
    id: str
    name: str
    description: str = ""
    version: str = "0.1.0"
    order: int = 100


@dataclass
class MenuActionSpec:
    label: str
    callback: Callable[[], Any]
    enabled: bool = True
    tooltip: str = ""
    order: int = 100
    group: str = ""
    separator_before: bool = False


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
        self._services: dict[str, tuple[Any, str]] = {}
        self._menu_contributors: dict[str, list[tuple[str, str, Callable[[dict[str, Any]], list[MenuActionSpec]]]]] = {}

    def register_service(self, service_id: str, service: Any, owner_id: str = "") -> None:
        if not isinstance(service_id, str) or not service_id.strip():
            raise ValueError("service_id 不能为空")
        self._services[service_id] = (service, owner_id)

    def unregister_service(self, service_id: str) -> None:
        self._services.pop(service_id, None)

    def get_service(self, service_id: str) -> Any | None:
        entry = self._services.get(service_id)
        return entry[0] if entry is not None else None

    def has_service(self, service_id: str) -> bool:
        return service_id in self._services

    def register_menu_contributor(
        self,
        slot_id: str,
        contributor: Callable[[dict[str, Any]], list[MenuActionSpec]],
        owner_id: str = "",
    ) -> str:
        if not isinstance(slot_id, str) or not slot_id.strip():
            raise ValueError("slot_id 不能为空")
        if not callable(contributor):
            raise TypeError("contributor 必须可调用")
        token = uuid4().hex
        self._menu_contributors.setdefault(slot_id, []).append((token, owner_id, contributor))
        return token

    def unregister_menu_contributor(self, token: str) -> None:
        for slot_id in list(self._menu_contributors):
            remaining = [item for item in self._menu_contributors[slot_id] if item[0] != token]
            if remaining:
                self._menu_contributors[slot_id] = remaining
            else:
                del self._menu_contributors[slot_id]

    def unregister_owner(self, owner_id: str) -> None:
        if not owner_id:
            return
        for service_id in [sid for sid, (_, owner) in self._services.items() if owner == owner_id]:
            del self._services[service_id]
        for slot_id in list(self._menu_contributors):
            remaining = [item for item in self._menu_contributors[slot_id] if item[1] != owner_id]
            if remaining:
                self._menu_contributors[slot_id] = remaining
            else:
                del self._menu_contributors[slot_id]

    def collect_menu_actions(self, slot_id: str, payload: dict[str, Any] | None = None) -> list[MenuActionSpec]:
        contributors = list(self._menu_contributors.get(slot_id, ()))
        if not contributors:
            return []
        data = dict(payload) if payload is not None else {}
        collected: list[tuple[int, int, MenuActionSpec]] = []
        seq = 0
        for _, owner_id, contributor in contributors:
            try:
                items = contributor(dict(data)) or []
            except Exception as exc:
                logger.exception("菜单扩展点 %s 的贡献者（%s）执行失败", slot_id, owner_id or "unknown")
                self.log_warning(f"菜单扩展点 {slot_id} 扩展加载失败：{exc}", source="插件系统")
                continue
            for item in items:
                if isinstance(item, MenuActionSpec) and item.label and callable(item.callback):
                    collected.append((item.order, seq, item))
                    seq += 1
        collected.sort(key=lambda pair: (pair[0], pair[1]))
        return [item for _, _, item in collected]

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
