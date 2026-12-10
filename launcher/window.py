"""PyDracula 现代主窗口外壳，仅负责导航、通用主题、窗口布局持久化与共享日志容器，不实现插件业务。

窗口无边框底座基于 PySideSix-Frameless-Window（LGPLv3）；视觉风格参考
Wanderson M. Pimenta 的 Modern_GUI_PyDracula_PySide6_or_PyQt6（MIT License）。
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QEvent, QPropertyAnimation, QSize, Qt
from PySide6.QtGui import QCloseEvent, QColor, QIcon, QResizeEvent, QShowEvent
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
from qframelesswindow import FramelessMainWindow, TitleBarBase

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
from launcher.log_panel import LogCollapsedRail, LogDrawerPanel
from launcher.plugin_api import PluginContext
from launcher.plugin_manager import PluginManager
from launcher.theme import ThemeConfig, ThemeManager
from launcher.themes import ICONS_DIR


class _QtLogHandler(logging.Handler):
    def __init__(self, context: PluginContext) -> None:
        self._custom_titlebar_enabled = True
        super().__init__()
        self.context = context

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.context.append_log(self.format(record), record.levelname, record.name)
        except RuntimeError:
            pass


def _load_icon(filename: str) -> QIcon:
    path = ICONS_DIR / filename
    return QIcon(str(path)) if path.is_file() else QIcon()


class _LauncherTitleBar(TitleBarBase):
    """基于 TitleBarBase 的自定义顶栏，支持原生拖动、双击最大化与最大化拖下还原。"""

    TITLEBAR_HEIGHT = 40

    def __init__(self, window: "LauncherWindow") -> None:
        super().__init__(window)
        self.setObjectName("contentTopBg")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(self.TITLEBAR_HEIGHT)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 0, 0)
        layout.setSpacing(8)

        self.icon_label = QLabel(self)
        self.icon_label.setPixmap(_load_icon("app_logo.svg").pixmap(QSize(20, 20)))
        self.icon_label.setFixedSize(20, 20)
        self.icon_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.icon_label)

        self.title_info = QLabel("Ultra Unreal Launcher · 首页", self)
        self.title_info.setObjectName("titleRightInfo")
        self.title_info.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.title_info)
        layout.addStretch(1)

        self.right_buttons = QFrame(self)
        self.right_buttons.setObjectName("rightButtons")
        buttons_layout = QHBoxLayout(self.right_buttons)
        buttons_layout.setContentsMargins(0, 0, 0, 0)
        buttons_layout.setSpacing(0)

        self.minBtn.setObjectName("minimizeAppBtn")
        self.minBtn.setFixedSize(46, self.TITLEBAR_HEIGHT)
        self.minBtn.setToolTip("最小化")

        self.maxBtn.setObjectName("maximizeRestoreAppBtn")
        self.maxBtn.setFixedSize(46, self.TITLEBAR_HEIGHT)
        self.maxBtn.setToolTip("最大化")

        self.closeBtn.setObjectName("closeAppBtn")
        self.closeBtn.setFixedSize(46, self.TITLEBAR_HEIGHT)
        self.closeBtn.setToolTip("关闭")

        buttons_layout.addWidget(self.minBtn)
        buttons_layout.addWidget(self.maxBtn)
        buttons_layout.addWidget(self.closeBtn)
        layout.addWidget(self.right_buttons)

        self.apply_palette(is_light=False)

    def apply_palette(self, is_light: bool) -> None:
        # PyDracula 浅色皮肤顶栏为紫灰 #6272a4，深色皮肤为深色顶栏，均使用浅色矢量图标保证高对比
        icon_color = QColor("#f8f8f2")
        hover_bg = QColor(255, 255, 255, 36 if is_light else 24)
        pressed_bg = QColor(255, 255, 255, 64 if is_light else 48)
        for btn in (self.minBtn, self.maxBtn):
            btn.setNormalColor(icon_color)
            btn.setHoverColor(QColor("#ffffff"))
            btn.setPressedColor(QColor("#ffffff"))
            btn.setNormalBackgroundColor(QColor(0, 0, 0, 0))
            btn.setHoverBackgroundColor(hover_bg)
            btn.setPressedBackgroundColor(pressed_bg)
        self.closeBtn.setNormalColor(icon_color)

    def eventFilter(self, obj, e):
        result = super().eventFilter(obj, e)
        if obj is self.window() and e.type() == QEvent.Type.WindowStateChange:
            self.maxBtn.setToolTip("还原" if self.window().isMaximized() else "最大化")
        return result


class LauncherWindow(FramelessMainWindow):
    SIDEBAR_EXPANDED_WIDTH = 236
    SIDEBAR_COLLAPSED_WIDTH = 68

    def __init__(
        self,
        project_root: Path,
        layout_manager: WindowLayoutManager | None = None,
        persist_layout: bool = True,
        theme_manager: ThemeManager | None = None,
    ) -> None:
        self._custom_titlebar_enabled = True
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

        # 自定义顶部标题栏（由 FramelessMainWindow 统一接管拖动、八向缩放、双击与最大化拖下还原）
        self.top_bar = _LauncherTitleBar(self)
        self.setTitleBar(self.top_bar)
        self.title_info = self.top_bar.title_info
        self.right_buttons = self.top_bar.right_buttons
        self.minimize_btn = self.top_bar.minBtn
        self.maximize_btn = self.top_bar.maxBtn
        self.close_btn = self.top_bar.closeBtn

        # PyDracula 壳层外框 (#bgApp)
        self.bg_app = QFrame(self)
        self.bg_app.setObjectName("bgApp")
        self.bg_app.setProperty("maximized", False)
        self._root_layout = QHBoxLayout(self.bg_app)
        self._root_layout.setContentsMargins(
            0,
            _LauncherTitleBar.TITLEBAR_HEIGHT if self._custom_titlebar_enabled else 0,
            0,
            0,
        )
        self._root_layout.setSpacing(0)
        root_layout = self._root_layout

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

        # 右侧主体（内容区，顶栏由 FramelessMainWindow 横跨窗口顶部承载）
        right_column = QWidget(self.bg_app)
        right_layout = QVBoxLayout(right_column)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        # 内容底板 (#contentBottom)
        self.content_bottom = QFrame(right_column)
        self.content_bottom.setObjectName("contentBottom")
        bottom_layout = QHBoxLayout(self.content_bottom)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.setSpacing(0)

        self.pages = QStackedWidget(self.content_bottom)
        self.pages.setObjectName("pagesContainer")
        self.log_panel = LogDrawerPanel(self.content_bottom)
        self.log_collapsed_rail = LogCollapsedRail(self.content_bottom)
        self.log_panel.expand_button = self.log_collapsed_rail.expand_button
        self.log_panel.view.counts_changed.connect(self.log_collapsed_rail.update_counts)
        self.log_collapsed_rail.expand_requested.connect(lambda: self.set_log_panel_visible(True))
        self.log_panel.visibility_changed.connect(self._log_panel_state_changed)

        self.splitter = QSplitter(Qt.Orientation.Horizontal, self.content_bottom)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(4)
        self.splitter.addWidget(self.pages)
        self.splitter.addWidget(self.log_panel)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.splitterMoved.connect(self._on_splitter_moved)
        bottom_layout.addWidget(self.splitter, 1)
        bottom_layout.addWidget(self.log_collapsed_rail, 0)
        right_layout.addWidget(self.content_bottom, 1)

        root_layout.addWidget(right_column, 1)
        self.setCentralWidget(self.bg_app)
        self.statusBar().setObjectName("bottomBar")
        self.menu.currentRowChanged.connect(self.select_plugin)

        # 恢复右侧日志栏折叠/展开与宽度
        self.log_panel.set_expanded(saved_layout.log_panel_expanded)
        self._sync_log_panel_widgets(saved_layout.log_panel_expanded)
        if saved_layout.log_panel_expanded:
            self._apply_log_panel_width()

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
        self._sync_titlebar_theme()
        self._sync_log_colors(self.theme_manager.config)

        if self.manager.errors:
            self.plugin_count.setText(f"已加载 {count} 个 · 失败 {len(self.manager.errors)} 个")
            self.plugin_count.setToolTip("\n".join(self.manager.errors))
            self.statusBar().showMessage("部分插件加载失败，详情见左下角提示及 logs/launcher.log")

    def show_with_saved_state(self) -> None:
        if self._initial_maximized:
            self.show()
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
        self.setResizeEnabled(enabled)
        self._root_layout.setContentsMargins(
            0,
            _LauncherTitleBar.TITLEBAR_HEIGHT if enabled else 0,
            0,
            0,
        )
        if changed:
            was_visible = self.isVisible()
            if enabled:
                if not initial:
                    self.updateFrameless()
                self.top_bar.raise_()
                if was_visible and not initial:
                    self.show()
            else:
                self.setWindowFlag(Qt.WindowType.FramelessWindowHint, False)
                if was_visible:
                    self.show()

    def _sync_titlebar_theme(self) -> None:
        skin = self.theme_manager.get_skin()
        is_light = skin is not None and skin.category == "light"
        self.top_bar.apply_palette(is_light=is_light)

    def _sync_log_colors(self, config: ThemeConfig) -> None:
        self.log_panel.apply_log_colors(config.log_colors(), row_tint=config.log_row_tint)

    def _on_theme_changed(self, config: ThemeConfig) -> None:
        if config.use_custom_titlebar != self._custom_titlebar_enabled:
            self._apply_titlebar_mode(config.use_custom_titlebar)
        self._sync_titlebar_theme()
        self._sync_log_colors(config)

    def nativeEvent(self, eventType, message):
        if not getattr(self, "_custom_titlebar_enabled", True):
            return QMainWindow.nativeEvent(self, eventType, message)
        return super().nativeEvent(eventType, message)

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
        self.maximize_btn.setToolTip("还原" if maximized else "最大化")

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self._layout_applied:
            self._layout_applied = True
            if self.log_panel.is_expanded():
                self._apply_log_panel_width()
        if self._custom_titlebar_enabled:
            self.top_bar.raise_()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)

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

    def _sync_log_panel_widgets(self, expanded: bool) -> None:
        self.log_panel.setVisible(expanded)
        self.log_collapsed_rail.setVisible(not expanded)

    def _log_panel_state_changed(self, visible: bool) -> None:
        if visible:
            self._sync_log_panel_widgets(True)
            self._apply_log_panel_width()
        else:
            sizes = self.splitter.sizes()
            if self.log_panel.isVisible() and len(sizes) > 1 and sizes[1] >= MIN_LOG_PANEL_WIDTH:
                self._log_panel_width = sizes[1]
            self._sync_log_panel_widgets(False)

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
