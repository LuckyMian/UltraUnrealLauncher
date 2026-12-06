"""Debug 插件：验证按钮、输入和独立页面状态。"""

from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget
from launcher.plugin_api import LauncherPlugin, PluginContext, PluginInfo


class DebugActionsPlugin(LauncherPlugin):
    info = PluginInfo("debug.actions", "Debug · 交互测试", "测试按钮、文本输入和页面状态保留", version="1.0", order=20)

    def create_widget(self, context: PluginContext) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(36, 32, 36, 32)
        layout.setSpacing(18)
        title = QLabel("交互测试")
        title.setObjectName("title")
        layout.addWidget(title)
        description = QLabel("输入测试消息并发送。切换到其他插件后返回，页面状态会保留。")
        description.setObjectName("description")
        description.setWordWrap(True)
        layout.addWidget(description)
        message = QLineEdit()
        message.setObjectName("message_input")
        message.setPlaceholderText("输入一条测试消息")
        layout.addWidget(message)
        result = QLabel("尚未发送测试消息")
        result.setObjectName("result_label")
        result.setWordWrap(True)
        actions = QHBoxLayout()
        send = QPushButton("发送测试消息")
        send.setObjectName("send_button")
        reset = QPushButton("重置")
        reset.setObjectName("reset_button")
        actions.addWidget(send)
        actions.addWidget(reset)
        actions.addStretch()
        layout.addLayout(actions)
        layout.addWidget(result)
        layout.addStretch()
        count = 0

        def send_message() -> None:
            nonlocal count
            text = message.text().strip()
            if not text:
                result.setText("请先输入测试消息。")
                return
            count += 1
            result.setText(f"第 {count} 次发送：{text}")
            context.show_status(f"交互测试：已发送 {count} 条消息")
            context.log_info("debug action sent", "debug")

        def reset_state() -> None:
            nonlocal count
            count = 0
            message.clear()
            result.setText("尚未发送测试消息")
            context.show_status("交互测试已重置")
            context.log_info("debug action reset", "debug")

        send.clicked.connect(send_message)
        message.returnPressed.connect(send_message)
        reset.clicked.connect(reset_state)
        return page


def create_plugin() -> LauncherPlugin:
    return DebugActionsPlugin()
