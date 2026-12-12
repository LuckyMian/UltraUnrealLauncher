"""AutoPack 独立插件入口。"""
from __future__ import annotations

from PySide6.QtWidgets import QWidget

from launcher.plugin_api import LauncherPlugin, PluginContext, PluginInfo

from .page import AutoPackPage


class AutoPackPlugin(LauncherPlugin):
    info = PluginInfo("auto.pack", "自动打包", "自动检查、编译、构建运行时、Cook、预览、打包、发布并按配置瘦身 Unreal 工程", version="1.10", order=6)

    def __init__(self) -> None:
        self.page: AutoPackPage | None = None

    def create_widget(self, context: PluginContext) -> QWidget:
        self.page = AutoPackPage(context)
        return self.page

    def shutdown(self) -> None:
        if self.page is not None:
            self.page.shutdown()
            self.page = None


def create_plugin() -> AutoPackPlugin:
    return AutoPackPlugin()
