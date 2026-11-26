"""仅负责导航和页面容器，不实现插件业务。"""

from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow,
    QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)
from launcher.home import HomePage
from launcher.plugin_api import PluginContext
from launcher.plugin_manager import PluginManager


class LauncherWindow(QMainWindow):
    def __init__(self, project_root: Path) -> None:
        super().__init__()
        self.setWindowTitle("Ultra Unreal Launcher · UE 启动器")
        self.resize(1080, 680)
        self.setMinimumSize(760, 480)
        self.context = PluginContext(project_root)
        self.context.status_changed.connect(self.statusBar().showMessage)
        self.manager = PluginManager(project_root / "plugins", self.context)
        content = QWidget()
        layout = QHBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        sidebar = QWidget()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(240)
        navigation = QVBoxLayout(sidebar)
        navigation.setContentsMargins(16, 24, 16, 16)
        navigation.setSpacing(16)
        brand = QLabel("ULTRA\nUnreal Launcher")
        brand.setObjectName("brand")
        navigation.addWidget(brand)
        self.home_button = QPushButton("首页")
        self.home_button.clicked.connect(self.show_home)
        navigation.addWidget(self.home_button)
        navigation.addWidget(QLabel("已加载插件"))
        self.menu = QListWidget()
        navigation.addWidget(self.menu, 1)
        self.plugin_count = QLabel()
        navigation.addWidget(self.plugin_count)
        layout.addWidget(sidebar)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        self.setCentralWidget(content)
        self.menu.currentRowChanged.connect(self.select_plugin)
        self.setStyleSheet("""
            QMainWindow, QWidget { background: #171c26; color: #e8edf5;
                font-family: 'Microsoft YaHei UI'; font-size: 14px; }
            QWidget#sidebar, QWidget#sidebar QLabel { background: #202836; }
            QLabel#brand { font-size: 22px; font-weight: 600; }
            QLabel#title { font-size: 26px; font-weight: 600; }
            QLabel#description { color: #a4b2c8; }
            QWidget#moduleCard { background: #202836; border-radius: 10px; }
            QWidget#moduleCard QLabel { background: transparent; }
            QListWidget { background: #202836; border: none; outline: none; }
            QListWidget::item { padding: 14px 10px; margin: 3px 0; border-radius: 6px; }
            QListWidget::item:selected { background: #3478db; color: white; }
            QListWidget::item:hover:!selected { background: #2b374b; }
            QPushButton { background: #3478db; border: none; border-radius: 6px;
                padding: 10px 18px; color: white; }
            QPushButton:hover { background: #438bea; }
            QPushButton:pressed { background: #2863b8; }
            QLineEdit, QPlainTextEdit { background: #202836; border: 1px solid #39465b;
                border-radius: 6px; padding: 10px; }
            QStatusBar { color: #a4b2c8; }
        """)
        self.manager.load()
        for plugin in self.manager.loaded:
            item = QListWidgetItem(plugin.info.name)
            item.setData(Qt.ItemDataRole.UserRole, plugin.info.id)
            item.setToolTip(f"{plugin.info.description}\n版本 {plugin.info.version}")
            self.menu.addItem(item)
            self.pages.addWidget(plugin.widget)
        count = len(self.manager.loaded)
        self.plugin_count.setText(f"已加载 {count} 个插件")
        self.home = HomePage(self.manager.loaded, self.menu.setCurrentRow)
        self.pages.addWidget(self.home)
        self.show_home()
        if self.manager.errors:
            self.plugin_count.setText(f"已加载 {count} 个 · 失败 {len(self.manager.errors)} 个")
            self.plugin_count.setToolTip("\n".join(self.manager.errors))
            self.statusBar().showMessage("部分插件加载失败，详情见左下角提示及 logs/launcher.log")

    def show_home(self) -> None:
        self.menu.setCurrentRow(-1)
        self.pages.setCurrentWidget(self.home)
        self.statusBar().showMessage("欢迎使用 Ultra Unreal Launcher")

    def select_plugin(self, row: int) -> None:
        if 0 <= row < len(self.manager.loaded):
            self.pages.setCurrentIndex(row)
            self.statusBar().showMessage(f"已加载：{self.manager.loaded[row].info.name}")

    def closeEvent(self, event: QCloseEvent) -> None:
        self.manager.shutdown()
        super().closeEvent(event)
