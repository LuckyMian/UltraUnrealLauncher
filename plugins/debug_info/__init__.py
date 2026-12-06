"""Debug 插件：查看运行环境。"""

import platform
import sys
from PySide6 import __version__ as pyside_version
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget
from launcher.plugin_api import LauncherPlugin, PluginContext, PluginInfo


class DebugInfoPlugin(LauncherPlugin):
    info = PluginInfo("debug.info", "Debug · 运行信息", "查看运行环境并验证插件刷新", version="1.0", order=10)

    def create_widget(self, context: PluginContext) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(36, 32, 36, 32)
        title = QLabel("运行信息")
        title.setObjectName("title")
        layout.addWidget(title)
        description = QLabel("查看当前启动器使用的 Python、Qt 和项目路径。")
        description.setObjectName("description")
        description.setWordWrap(True)
        layout.addWidget(description)
        output = QPlainTextEdit()
        output.setReadOnly(True)
        layout.addWidget(output, 1)
        refresh = QPushButton("刷新运行信息")
        refresh.setObjectName("refresh_button")
        layout.addWidget(refresh)

        def update_info() -> None:
            output.setPlainText(
                f"插件 ID：{self.info.id}\n插件版本：{self.info.version}\n\n"
                f"Python：{platform.python_version()}\n解释器：{sys.executable}\n"
                f"PySide6：{pyside_version}\n系统：{platform.platform()}\n"
                f"项目路径：{context.project_root}"
            )
            context.show_status("运行信息已刷新")
            context.log_info("runtime information refreshed", "debug")

        refresh.clicked.connect(update_info)
        update_info()
        return page


def create_plugin() -> LauncherPlugin:
    return DebugInfoPlugin()
