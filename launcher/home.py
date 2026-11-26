"""启动封面，仅提供通用的插件导航入口。"""

from PySide6.QtWidgets import (
    QGridLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)


class HomePage(QWidget):
    def __init__(self, plugins, navigate) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(36, 32, 36, 32)
        layout.setSpacing(16)
        eyebrow = QLabel("ULTRA / WORKSPACE")
        eyebrow.setObjectName("description")
        layout.addWidget(eyebrow)
        title = QLabel("Ultra Unreal Launcher")
        title.setObjectName("title")
        title.setWordWrap(True)
        layout.addWidget(title)
        description = QLabel("欢迎回来\n从下方选择一个模块，开始今天的工作。")
        description.setObjectName("description")
        description.setWordWrap(True)
        layout.addWidget(description)
        layout.addSpacing(20)
        layout.addWidget(QLabel("工作模块"))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        cards = QWidget()
        grid = QGridLayout(cards)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(16)
        self.module_buttons = []
        for row, plugin in enumerate(plugins):
            card = QWidget()
            card.setObjectName("moduleCard")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(20, 20, 20, 20)
            card_layout.setSpacing(12)
            button = QPushButton(plugin.info.name)
            button.clicked.connect(lambda checked=False, index=row: navigate(index))
            self.module_buttons.append(button)
            card_layout.addWidget(button)
            detail = QLabel(plugin.info.description)
            detail.setObjectName("description")
            detail.setWordWrap(True)
            card_layout.addWidget(detail)
            card_layout.addStretch()
            grid.addWidget(card, row // 2, row % 2)
        if not plugins:
            grid.addWidget(QLabel("暂无可用插件，请将插件包放入 plugins 目录后重启。"), 0, 0)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.setRowStretch((len(plugins) + 1) // 2, 1)
        scroll.setWidget(cards)
        layout.addWidget(scroll, 1)
