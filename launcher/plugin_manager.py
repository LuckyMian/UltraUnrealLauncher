"""扫描独立插件包，并隔离各插件的加载及清理错误。"""

from dataclasses import dataclass
import importlib.util
import logging
from pathlib import Path
import sys
from uuid import uuid4
from PySide6.QtWidgets import QWidget
from launcher.plugin_api import LauncherPlugin, PluginContext, PluginInfo
from launcher.plugin_readme import attach_plugin_version_bar

logger = logging.getLogger(__name__)


@dataclass
class LoadedPlugin:
    instance: LauncherPlugin
    info: PluginInfo
    widget: QWidget
    directory: Path | None = None


class PluginManager:
    def __init__(self, directory: Path, context: PluginContext) -> None:
        self.directory = directory
        self.context = context
        self.loaded: list[LoadedPlugin] = []
        self.errors: list[str] = []
        self._started = False

    def load(self) -> None:
        if self._started:
            raise RuntimeError("插件管理器仅支持启动时加载一次")
        self._started = True
        if not self.directory.is_dir():
            self.errors.append(f"插件目录不存在：{self.directory}")
            return
        identifiers: set[str] = set()
        for folder in sorted(self.directory.iterdir()):
            entry = folder / "__init__.py"
            if not folder.is_dir() or folder.name.startswith(('.', '_')) or not entry.is_file():
                continue
            instance = None
            info = None
            widget = None
            try:
                # 独立包名支持插件内部相对导入。
                module_name = f"_uul_plugin_{uuid4().hex}"
                spec = importlib.util.spec_from_file_location(
                    module_name, entry, submodule_search_locations=[str(folder)]
                )
                module = importlib.util.module_from_spec(spec)
                sys.modules[module_name] = module
                spec.loader.exec_module(module)
                instance = module.create_plugin()
                if not isinstance(instance, LauncherPlugin):
                    raise TypeError("create_plugin() 必须返回 LauncherPlugin")
                info = instance.info
                if not isinstance(info, PluginInfo) or not info.id.strip() or not info.name.strip():
                    raise ValueError("插件必须提供有效的 PluginInfo、id 和名称")
                if info.id in identifiers:
                    raise ValueError(f"插件 ID 重复：{info.id}")
                widget = instance.create_widget(self.context)
                if not isinstance(widget, QWidget):
                    raise TypeError("create_widget() 必须返回 QWidget")
                attach_plugin_version_bar(widget, info, folder)
                self.loaded.append(LoadedPlugin(instance, info, widget, folder))
                identifiers.add(info.id)
            except Exception as exc:
                self.errors.append(f"{folder.name}：{exc}")
                logger.exception("插件加载失败：%s", folder.name)
                if isinstance(info, PluginInfo) and info.id.strip():
                    self.context.unregister_owner(info.id)
                if isinstance(widget, QWidget):
                    widget.deleteLater()
                if isinstance(instance, LauncherPlugin):
                    self._shutdown(instance)
        self.loaded.sort(key=lambda plugin: (plugin.info.order, plugin.info.name))

    @staticmethod
    def _shutdown(instance: LauncherPlugin) -> None:
        try:
            instance.shutdown()
        except Exception:
            logger.exception("插件资源清理失败")

    def shutdown(self) -> None:
        for plugin in reversed(self.loaded):
            self.context.unregister_owner(plugin.info.id)
            self._shutdown(plugin.instance)
        self.loaded.clear()
