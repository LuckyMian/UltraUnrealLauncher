"""PyDracula 现代主窗口外壳，仅负责导航、通用主题、窗口布局持久化与共享日志容器，不实现插件业务。

窗口壳层与自定义顶栏交互参考 Wanderson M. Pimenta 的开源项目
Modern_GUI_PyDracula_PySide6_or_PyQt6（MIT License）。
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QPropertyAnimation, QSize, Qt
from PySide6.QtGui import QCloseEvent, QIcon, QMouseEvent, QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from launcher.custom_grips import CustomGrip
from launcher.home import HomePage
from launcher.input_guards import install_spinbox_wheel_guard
from launcher.layout_state import (
    MIN_CONTENT_WIDTH,
    MIN_LOG_PANEL_WIDTH,
    MIN_WINDOW_HEIGHT,
    MIN_WINDOW_WIDTH,
    WindowLayoutConfig,
    WindowLayoutManager,
)
from launcher.log_panel import LogDrawerPanel
from launcher.plugin_api import PluginContext
from launcher.plugin_manager import PluginManager
from launcher.theme import ThemeConfig, ThemeManager
from launcher.themes import ICONS_DIR


class _QtLogHandler(logging.Handler):
    def __init__(self, context: PluginContext) -> None:
        super().__init__()
        self.context = context

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.context.append_log(self.format(record), record.levelname, record.name)
        except RuntimeError:
            pass


class _TitleBarFrame(QFrame):
    """支持鼠标左键拖动移动窗口与双击最大化/还原的自定义顶栏。"""

    def __init__(self, window: "LauncherWindow") -> None:
        super().__init__(window)
        self._window = window
        self._drag_offset: QPoint | None = None

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._window.uses_custom_titlebar():
            if not self._window.isMaximized():
                self._drag_offset = event.globalPosition().toPoint() - self._window.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if (
            self._drag_offset is not None
            and event.buttons() & Qt.MouseButton.LeftButton
            and self._window.uses_custom_titlebar()
            and not self._window.isMaximized()
        ):
            self._window.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._window.uses_custom_titlebar():
            self._window.toggle_maximize_restore()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


def _load_icon(filename: str) -> QIcon:
    path = ICONS_DIR / filename
    return QIcon(str(path)) if path.is_file() else QIcon()


class LauncherWindow(QMainWindow):
    SIDEBAR_EXPANDED_WIDTH = 236
    SIDEBAR_COLLAPSED_WIDTH = 68

    def __init__(
        self,
        project_root: Path,
        layout_manager: WindowLayoutManager | None = None,
        persist_layout: bool = True,
        theme_manager: ThemeManager | None = None,
    ) -> None:
        super().__init__()
        install_spinbox_wheel_guard()
        self.setWindowTitle("Ultra Unreal Launcher · UE 启动器")
        self.setWindowIcon(_load_icon("app_logo.svg"))
        self.setMinimumSize(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)

        self.layout_manager = layout_manager or WindowLayoutManager()
        self._persist_layout = bool(persist_layout)
        saved_layout = self.layout_manager.resolve_window_rect(self.layout_manager.load())
        self._initial_maximized = saved_layout.maximized
        self._log_panel_width = saved_layout.log_panel_width
        self._layout_applied = False

        self.resize(saved_layout.width, saved_layout.height)
        if saved_layout.x is not None and saved_layout.y is not None:
            self.move(saved_layout.x, saved_layout.y)

        self.theme_manager = theme_manager or ThemeManager()
        self.context = PluginContext(project_root, self.theme_manager)
        self.context.status_changed.connect(self.statusBar().showMessage)
        self.context.log_appended.connect(self._append_log)
        self.context.log_cleared.connect(self._clear_log)
        self.context.log_panel_visibility_requested.connect(self.set_log_panel_visible)
        self.theme_manager.changed.connect(self._on_theme_changed)

        self.manager = PluginManager(project_root / "plugins", self.context)
        self._sidebar_expanded = True
        self._custom_titlebar_enabled = bool(self.theme_manager.config.use_custom_titlebar)
        self._menu_full_labels: list[str] = []

        self._log_handler = _QtLogHandler(self.context)
        self._log_handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        logging.getLogger().addHandler(self._log_handler)

        # PyDracula 壳层外框 (#bgApp)
        self.bg_app = QFrame(self)
        self.bg_app.setObjectName("bgApp")
        self.bg_app.setProperty("maximized", False)
        root_layout = QHBoxLayout(self.bg_app)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 左侧可折叠导航栏 (#leftMenuBg)
        self.sidebar = QFrame(self.bg_app)
        self.sidebar.setObjectName("leftMenuBg")
        self.sidebar.setMinimumWidth(self.SIDEBAR_EXPANDED_WIDTH)
        self.sidebar.setMaximumWidth(self.SIDEBAR_EXPANDED_WIDTH)
        sidebar_layout = QVBoxLayout(self.sidebar)
        sidebar_layout.setContentsMargins(0, 0, 0, 0)
        sidebar_layout.setSpacing(0)

        # 品牌头部 (#topLogoInfo)
        self.top_logo_info = QFrame(self.sidebar)
        self.top_logo_info.setObjectName("topLogoInfo")
        self.top_logo_info.setFixedHeight(64)
        logo_layout = QHBoxLayout(self.top_logo_info)
        logo_layout.setContentsMargins(14, 10, 12, 10)
        logo_layout.setSpacing(10)
        self.logo_icon = QLabel(self.top_logo_info)
        self.logo_icon.setPixmap(_load_icon("app_logo.svg").pixmap(QSize(32, 32)))
        self.logo_icon.setFixedSize(34, 34)
        logo_layout.addWidget(self.logo_icon)
        brand_box = QVBoxLayout()
        brand_box.setContentsMargins(0, 0, 0, 0)
        brand_box.setSpacing(1)
        self.brand_title = QLabel("ULTRA", self.top_logo_info)
        self.brand_title.setObjectName("brand")
        self.brand_subtitle = QLabel("Unreal Launcher", self.top_logo_info)
        self.brand_subtitle.setObjectName("brandSubtitle")
        brand_box.addWidget(self.brand_title)
        brand_box.addWidget(self.brand_subtitle)
        logo_layout.addLayout(brand_box, 1)
        sidebar_layout.addWidget(self.top_logo_info)

        # 导航菜单主体 (#leftMenuFrame)
        self.left_menu_frame = QFrame(self.sidebar)
        self.left_menu_frame.setObjectName("leftMenuFrame")
        navigation = QVBoxLayout(self.left_menu_frame)
        navigation.setContentsMargins(10, 12, 10, 12)
        navigation.setSpacing(10)

        self.toggle_button = QPushButton("  收起导航", self.left_menu_frame)
        self.toggle_button.setObjectName("toggleButton")
        self.toggle_button.setIcon(_load_icon("menu_light.svg"))
        self.toggle_button.setIconSize(QSize(18, 18))
        self.toggle_button.setToolTip("展开或收起左侧导航栏")
        self.toggle_button.clicked.connect(self.toggle_sidebar)
        navigation.addWidget(self.toggle_button)

        self.home_button = QPushButton("首页", self.left_menu_frame)
        self.home_button.setObjectName("homeButton")
        self.home_button.clicked.connect(self.show_home)
        navigation.addWidget(self.home_button)

        self.nav_section_label = QLabel("已加载插件", self.left_menu_frame)
        self.nav_section_label.setObjectName("navSectionLabel")
        navigation.addWidget(self.nav_section_label)

        self.menu = QListWidget(self.left_menu_frame)
        self.menu.setObjectName("pluginMenu")
        navigation.addWidget(self.menu, 1)

        self.plugin_count = QLabel(self.left_menu_frame)
        self.plugin_count.setObjectName("pluginCountLabel")
        navigation.addWidget(self.plugin_count)

        sidebar_layout.addWidget(self.left_menu_frame, 1)
        root_layout.addWidget(self.sidebar)

        # 右侧主体（顶栏 + 内容区）
        right_column = QWidget(self.bg_app)
        right_layout = QVBoxLayout(right_column)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        # 自定义顶部标题栏 (#contentTopBg)
        self.top_bar = _TitleBarFrame(self)
        self.top_bar.setObjectName("contentTopBg")
        self.top_bar.setFixedHeight(46)
        top_layout = QHBoxLayout(self.top_bar)
        top_layout.setContentsMargins(16, 0, 10, 0)
        top_layout.setSpacing(10)

        self.title_info = QLabel("Ultra Unreal Launcher · 首页", self.top_bar)
        self.title_info.setObjectName("titleRightInfo")
        top_layout.addWidget(self.title_info)
        top_layout.addStretch()

        self.right_buttons = QFrame(self.top_bar)
        self.right_buttons.setObjectName("rightButtons")
        buttons_layout = QHBoxLayout(self.right_buttons)
        buttons_layout.setContentsMargins(0, 0, 0, 0)
        buttons_layout.setSpacing(4)

        self.minimize_btn = QPushButton(self.right_buttons)
        self.minimize_btn.setObjectName("minimizeAppBtn")
        self.minimize_btn.setIcon(_load_icon("window_minimize.svg"))
        self.minimize_btn.setIconSize(QSize(14, 14))
        self.minimize_btn.setToolTip("最小化")
        self.minimize_btn.clicked.connect(self.showMinimized)

        self.maximize_btn = QPushButton(self.right_buttons)
        self.maximize_btn.setObjectName("maximizeRestoreAppBtn")
        self.maximize_btn.setIcon(_load_icon("window_maximize.svg"))
        self.maximize_btn.setIconSize(QSize(14, 14))
        self.maximize_btn.setToolTip("最大化")
        self.maximize_btn.clicked.connect(self.toggle_maximize_restore)

        self.close_btn = QPushButton(self.right_buttons)
        self.close_btn.setObjectName("closeAppBtn")
        self.close_btn.setIcon(_load_icon("window_close.svg"))
        self.close_btn.setIconSize(QSize(14, 14))
        self.close_btn.setToolTip("关闭")
        self.close_btn.clicked.connect(self.close)

        buttons_layout.addWidget(self.minimize_btn)
        buttons_layout.addWidget(self.maximize_btn)
        buttons_layout.addWidget(self.close_btn)
        top_layout.addWidget(self.right_buttons)
        right_layout.addWidget(self.top_bar)

        # 内容底板 (#contentBottom)
        self.content_bottom = QFrame(right_column)
        self.content_bottom.setObjectName("contentBottom")
        bottom_layout = QHBoxLayout(self.content_bottom)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.setSpacing(0)

        self.pages = QStackedWidget(self.content_bottom)
        self.pages.setObjectName("pagesContainer")
        self.log_panel = LogDrawerPanel(self.content_bottom)
        self.log_panel.visibility_changed.connect(self._log_panel_state_changed)

        self.splitter = QSplitter(Qt.Orientation.Horizontal, self.content_bottom)
        self.splitter.addWidget(self.pages)
        self.splitter.addWidget(self.log_panel)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.splitterMoved.connect(self._on_splitter_moved)
        bottom_layout.addWidget(self.splitter, 1)
        right_layout.addWidget(self.content_bottom, 1)

        root_layout.addWidget(right_column, 1)
        self.setCentralWidget(self.bg_app)
        self.statusBar().setObjectName("bottomBar")
        self.menu.currentRowChanged.connect(self.select_plugin)

        # 恢复右侧日志栏折叠/展开与宽度
        self.log_panel.set_expanded(saved_layout.log_panel_expanded)
        if saved_layout.log_panel_expanded:
            self._apply_log_panel_width()

        # 无边框窗口四边缩放手柄
        self.left_grip = CustomGrip(self, Qt.Edge.LeftEdge)
        self.right_grip = CustomGrip(self, Qt.Edge.RightEdge)
        self.top_grip = CustomGrip(self, Qt.Edge.TopEdge)
        self.bottom_grip = CustomGrip(self, Qt.Edge.BottomEdge)
        self._sidebar_anim = QPropertyAnimation(self.sidebar, b"minimumWidth", self)
        self._sidebar_anim.setDuration(180)
        self._sidebar_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._sidebar_anim.valueChanged.connect(lambda value: self.sidebar.setMaximumWidth(int(value)))

        # 动态加载所有插件
        self.manager.load()
        for plugin in self.manager.loaded:
            item = QListWidgetItem(plugin.info.name)
            item.setData(Qt.ItemDataRole.UserRole, plugin.info.id)
            item.setToolTip(f"{plugin.info.description}\n版本 {plugin.info.version}")
            self.menu.addItem(item)
            self._menu_full_labels.append(plugin.info.name)
            self.pages.addWidget(plugin.widget)

        count = len(self.manager.loaded)
        self.plugin_count.setText(f"已加载 {count} 个插件")
        self.home = HomePage(self.manager.loaded, self.menu.setCurrentRow)
        self.pages.addWidget(self.home)
        self.show_home()

        self._apply_titlebar_mode(self._custom_titlebar_enabled, initial=True)
        self.theme_manager.apply(self.theme_manager.config, save=False, target=self)

        if self.manager.errors:
            self.plugin_count.setText(f"已加载 {count} 个 · 失败 {len(self.manager.errors)} 个")
            self.plugin_count.setToolTip("\n".join(self.manager.errors))
            self.statusBar().showMessage("部分插件加载失败，详情见左下角提示及 logs/launcher.log")

    def show_with_saved_state(self) -> None:
        if self._initial_maximized:
            self.showMaximized()
        else:
            self.show()

    def uses_custom_titlebar(self) -> bool:
        return self._custom_titlebar_enabled

    def _apply_titlebar_mode(self, enabled: bool, initial: bool = False) -> None:
        enabled = bool(enabled)
        changed = initial or (enabled != self._custom_titlebar_enabled)
        self._custom_titlebar_enabled = enabled
        self.top_bar.setVisible(enabled)
        for grip in (self.left_grip, self.right_grip, self.top_grip, self.bottom_grip):
            grip.setVisible(enabled and not self.isMaximized())
        if changed:
            was_visible = self.isVisible()
            self.setWindowFlag(Qt.WindowType.FramelessWindowHint, enabled)
            if was_visible:
                self.show()
        self._position_grips()

    def _position_grips(self) -> None:
        t = CustomGrip.EDGE_THICKNESS
        w, h = self.width(), self.height()
        self.top_grip.setGeometry(0, 0, w, t)
        self.bottom_grip.setGeometry(0, max(0, h - t), w, t)
        self.left_grip.setGeometry(0, t, t, max(0, h - 2 * t))
        self.right_grip.setGeometry(max(0, w - t), t, t, max(0, h - 2 * t))

    def _on_theme_changed(self, config: ThemeConfig) -> None:
        if config.use_custom_titlebar != self._custom_titlebar_enabled:
            self._apply_titlebar_mode(config.use_custom_titlebar)

    def toggle_sidebar(self) -> None:
        self._sidebar_expanded = not self._sidebar_expanded
        target = self.SIDEBAR_EXPANDED_WIDTH if self._sidebar_expanded else self.SIDEBAR_COLLAPSED_WIDTH
        self._sidebar_anim.stop()
        self._sidebar_anim.setStartValue(self.sidebar.width())
        self._sidebar_anim.setEndValue(target)
        self._sidebar_anim.start()

        self.brand_title.setVisible(self._sidebar_expanded)
        self.brand_subtitle.setVisible(self._sidebar_expanded)
        self.nav_section_label.setVisible(self._sidebar_expanded)
        self.plugin_count.setVisible(self._sidebar_expanded)
        self.toggle_button.setText("  收起导航" if self._sidebar_expanded else "")
        self.home_button.setText("首页" if self._sidebar_expanded else "首")
        for idx, full_text in enumerate(self._menu_full_labels):
            item = self.menu.item(idx)
            if item is not None:
                item.setText(full_text if self._sidebar_expanded else full_text[:2])

    def toggle_maximize_restore(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
        self._sync_maximized_visuals()

    def _sync_maximized_visuals(self) -> None:
        maximized = self.isMaximized()
        self.bg_app.setProperty("maximized", maximized)
        self.bg_app.style().unpolish(self.bg_app)
        self.bg_app.style().polish(self.bg_app)
        self.maximize_btn.setIcon(_load_icon("window_restore.svg" if maximized else "window_maximize.svg"))
        self.maximize_btn.setToolTip("还原" if maximized else "最大化")
        for grip in (self.left_grip, self.right_grip, self.top_grip, self.bottom_grip):
            grip.setVisible(self._custom_titlebar_enabled and not maximized)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self._layout_applied:
            self._layout_applied = True
            if self.log_panel.is_expanded():
                self._apply_log_panel_width()
        self._position_grips()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._position_grips()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._sync_maximized_visuals()

    def _append_log(self, message: str, level: str, source: str) -> None:
        self.log_panel.append_log(message, level, source)

    def _clear_log(self) -> None:
        self.log_panel.clear_log()

    def _apply_log_panel_width(self) -> None:
        splitter_width = self.splitter.width()
        if splitter_width <= 0:
            splitter_width = max(MIN_CONTENT_WIDTH + MIN_LOG_PANEL_WIDTH, self.width() - self.sidebar.width())
        panel_width = self.layout_manager.clamp_log_panel_width(self._log_panel_width, splitter_width)
        self.splitter.setSizes([max(MIN_CONTENT_WIDTH, splitter_width - panel_width), panel_width])

    def _on_splitter_moved(self, _pos: int, _index: int) -> None:
        if not self.log_panel.is_expanded():
            return
        sizes = self.splitter.sizes()
        if len(sizes) > 1 and sizes[1] >= MIN_LOG_PANEL_WIDTH:
            self._log_panel_width = sizes[1]

    def _log_panel_state_changed(self, visible: bool) -> None:
        if visible:
            self._apply_log_panel_width()
        else:
            sizes = self.splitter.sizes()
            if len(sizes) > 1 and sizes[1] >= MIN_LOG_PANEL_WIDTH:
                self._log_panel_width = sizes[1]

    def set_log_panel_visible(self, visible: bool) -> None:
        self.log_panel.set_expanded(bool(visible))

    def is_log_panel_visible(self) -> bool:
        return self.log_panel.is_expanded()

    def show_home(self) -> None:
        self.menu.setCurrentRow(-1)
        self.pages.setCurrentWidget(self.home)
        self.title_info.setText("Ultra Unreal Launcher · 首页")
        self.statusBar().showMessage("欢迎使用 Ultra Unreal Launcher")

    def select_plugin(self, row: int) -> None:
        if 0 <= row < len(self.manager.loaded):
            plugin = self.manager.loaded[row]
            self.pages.setCurrentIndex(row)
            self.title_info.setText(f"Ultra Unreal Launcher · {plugin.info.name}")
            self.statusBar().showMessage(f"已加载：{plugin.info.name}")

    def _save_window_layout(self) -> None:
        if not self._persist_layout:
            return
        if self.log_panel.is_expanded():
            sizes = self.splitter.sizes()
            if len(sizes) > 1 and sizes[1] >= MIN_LOG_PANEL_WIDTH:
                self._log_panel_width = sizes[1]
        maximized = self.isMaximized()
        normal_rect = self.normalGeometry()
        rect = normal_rect if maximized and normal_rect.isValid() and not normal_rect.isEmpty() else self.geometry()
        config = WindowLayoutConfig(
            width=rect.width(),
            height=rect.height(),
            x=rect.x(),
            y=rect.y(),
            maximized=maximized,
            log_panel_expanded=self.log_panel.is_expanded(),
            log_panel_width=self._log_panel_width,
        )
        try:
            self.layout_manager.save(config)
        except OSError:
            pass

    def closeEvent(self, event: QCloseEvent) -> None:
        self._save_window_layout()
        logging.getLogger().removeHandler(self._log_handler)
        self._log_handler.close()
        self.manager.shutdown()
        super().closeEvent(event)
