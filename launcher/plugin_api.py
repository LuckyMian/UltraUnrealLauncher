"""插件公共接口，所有业务功能放入独立插件。"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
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

    def __init__(self, project_root: Path) -> None:
        super().__init__()
        self.project_root = project_root

    def show_status(self, message: str) -> None:
        self.status_changed.emit(message)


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
