"""AutoPack 独立插件入口。"""
from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget

from launcher.plugin_api import LauncherPlugin, PluginContext, PluginInfo

from .diagnostics import heartbeat
from .page import AutoPackPage
from .executor import PackExecutor


class AutoPackPlugin(LauncherPlugin):
    info = PluginInfo("auto.pack", "自动打包", "自动检查、编译、构建运行时、Cook、预览、打包、发布并按配置瘦身 Unreal 工程", version="1.16", order=6)

    def __init__(self) -> None:
        self.page: AutoPackPage | None = None

    def create_widget(self, context: PluginContext) -> QWidget:
        self.page = AutoPackPage(context)
        context.register_service("auto_pack.executor", PackExecutor(context, self.page.orchestrator), owner_id=self.info.id)
        self._monitor = QTimer(self.page)
        self._monitor.timeout.connect(lambda: heartbeat(context.project_root, context))
        heartbeat(context.project_root, context)
        self._monitor.start(300_000)
        return self.page

    def shutdown(self) -> None:
        if self.page is not None:
            self._monitor.stop()
            self.page.shutdown()
            self.page = None


def create_plugin() -> AutoPackPlugin:
    return AutoPackPlugin()
