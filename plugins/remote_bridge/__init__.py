"""远程通信桥接独立插件入口。"""
from __future__ import annotations

from PySide6.QtWidgets import QWidget

from launcher.plugin_api import LauncherPlugin, PluginContext, PluginInfo

from .page import RemoteBridgePage


class RemoteBridgePlugin(LauncherPlugin):
    info = PluginInfo(
        id="remote.bridge",
        name="远程通信桥接",
        description="基于 WebSocket 长连接的双向通信桥梁（支持多通道、自动重连与服务订阅）",
        version="1.3",
        order=12,
    )

    def __init__(self) -> None:
        self.page: RemoteBridgePage | None = None

    def create_widget(self, context: PluginContext) -> QWidget:
        self.page = RemoteBridgePage(context)
        context.register_service("remote.transport", self.page.facade, owner_id=self.info.id)
        return self.page

    def shutdown(self) -> None:
        if self.page is not None:
            self.page.shutdown()
            self.page = None


def create_plugin() -> RemoteBridgePlugin:
    return RemoteBridgePlugin()
