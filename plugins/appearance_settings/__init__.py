"""外观设置插件：PyDracula 风格皮肤选择中心。"""

from __future__ import annotations

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QMouseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QFontComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from launcher.log_panel import LOG_COLOR_PRESETS
from launcher.plugin_api import LauncherPlugin, PluginContext, PluginInfo
from launcher.theme import (
    DEFAULT_LOG_COLOR_ERROR,
    DEFAULT_LOG_COLOR_INFO,
    DEFAULT_LOG_COLOR_WARNING,
    ThemeConfig,
)
from launcher.themes import DEFAULT_SKIN_ID, SkinInfo

SOURCE_LABELS = {
    "official": "官方",
    "builtin": "扩展",
    "custom": "自定义",
}
CATEGORY_LABELS = {
    "dark": "暗色",
    "light": "浅色",
}


class SkinCard(QFrame):
    """单个 PyDracula 皮肤预览卡片，点击即可即时切换皮肤。"""

    selected = Signal(str)

    def __init__(self, skin: SkinInfo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.skin = skin
        self.setObjectName("skinCard")
        self.setProperty("selected", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        # 4 色预览色带（背景 / 侧边栏 / 强调色 / 文字色）
        swatch_row = QHBoxLayout()
        swatch_row.setContentsMargins(0, 0, 0, 0)
        swatch_row.setSpacing(6)
        for color in skin.preview_colors:
            swatch = QFrame(self)
            swatch.setFixedHeight(16)
            swatch.setStyleSheet(
                f"background-color: {color}; border: 1px solid rgba(128, 128, 128, 0.45); border-radius: 4px;"
            )
            swatch_row.addWidget(swatch, 1)
        layout.addLayout(swatch_row)

        # 标题与标签行
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        title = QLabel(skin.name, self)
        title.setObjectName("skinCardTitle")
        header.addWidget(title)
        header.addStretch()

        source_text = SOURCE_LABELS.get(skin.source, skin.source)
        category_text = CATEGORY_LABELS.get(skin.category, skin.category)
        self.meta_tag = QLabel(f"{source_text} · {category_text}", self)
        self.meta_tag.setObjectName("skinTag")
        header.addWidget(self.meta_tag)

        self.active_tag = QLabel("当前使用", self)
        self.active_tag.setObjectName("skinActiveTag")
        self.active_tag.hide()
        header.addWidget(self.active_tag)
        layout.addLayout(header)

        desc = QLabel(skin.description, self)
        desc.setObjectName("description")
        desc.setWordWrap(True)
        layout.addWidget(desc, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        file_label = QLabel(skin.qss_path.name, self)
        file_label.setObjectName("description")
        footer.addWidget(file_label)
        footer.addStretch()
        self.apply_button = QPushButton("应用皮肤", self)
        self.apply_button.clicked.connect(lambda: self.selected.emit(self.skin.id))
        footer.addWidget(self.apply_button)
        layout.addLayout(footer)

    def set_selected(self, is_selected: bool) -> None:
        self.setProperty("selected", bool(is_selected))
        self.active_tag.setVisible(bool(is_selected))
        self.apply_button.setText("已启用" if is_selected else "应用皮肤")
        self.apply_button.setEnabled(not is_selected)
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.selected.emit(self.skin.id)
            event.accept()
            return
        super().mousePressEvent(event)


class AppearancePage(QWidget):
    def __init__(self, context: PluginContext) -> None:
        super().__init__()
        self.context = context
        self._loading = False
        self._selected_skin_id = DEFAULT_SKIN_ID
        self._log_colors = {
            "LOG": DEFAULT_LOG_COLOR_INFO,
            "WARNING": DEFAULT_LOG_COLOR_WARNING,
            "ERROR": DEFAULT_LOG_COLOR_ERROR,
        }
        self.skin_cards: dict[str, SkinCard] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(14)

        # 顶部标题与快捷按钮
        header_row = QHBoxLayout()
        header_row.setSpacing(12)
        title_box = QVBoxLayout()
        title_box.setSpacing(4)
        title = QLabel("外观设置 · PyDracula 皮肤中心", self)
        title.setObjectName("title")
        title_box.addWidget(title)
        description = QLabel(
            "点击任意 PyDracula 风格皮肤卡片即可实时切换全局外观；也可将自定义 .qss 放入用户皮肤目录扩展更多皮肤。",
            self,
        )
        description.setObjectName("description")
        description.setWordWrap(True)
        title_box.addWidget(description)
        header_row.addLayout(title_box, 1)

        self.open_skins_dir_button = QPushButton("打开皮肤目录", self)
        self.reload_skins_button = QPushButton("重新扫描", self)
        self.reset_button = QPushButton("恢复默认", self)
        header_row.addWidget(self.open_skins_dir_button)
        header_row.addWidget(self.reload_skins_button)
        header_row.addWidget(self.reset_button)
        layout.addLayout(header_row)

        # 皮肤卡片网格区
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.cards_container = QWidget(self.scroll)
        self.cards_grid = QGridLayout(self.cards_container)
        self.cards_grid.setContentsMargins(0, 4, 8, 4)
        self.cards_grid.setSpacing(14)
        self.scroll.setWidget(self.cards_container)
        layout.addWidget(self.scroll, 1)

        # 底部通用微调与保存栏
        options_bar = QFrame(self)
        options_bar.setObjectName("moduleCard")
        options_root = QVBoxLayout(options_bar)
        options_root.setContentsMargins(16, 12, 16, 12)
        options_root.setSpacing(10)

        options_top = QHBoxLayout()
        options_top.setSpacing(10)
        options_top.addWidget(QLabel("全局字体", options_bar))
        self.font_combo = QFontComboBox(options_bar)
        self.font_combo.setMinimumWidth(150)
        options_top.addWidget(self.font_combo, 1)

        options_top.addWidget(QLabel("字号", options_bar))
        self.font_size_spin = QSpinBox(options_bar)
        self.font_size_spin.setRange(10, 22)
        self.font_size_spin.setSuffix(" px")
        options_top.addWidget(self.font_size_spin)

        self.custom_titlebar_check = QCheckBox("无边框自定义顶栏", options_bar)
        options_top.addWidget(self.custom_titlebar_check)
        options_root.addLayout(options_top)

        log_color_row = QHBoxLayout()
        log_color_row.setSpacing(8)
        log_color_row.addWidget(QLabel("日志终端配色", options_bar))

        self.log_info_color_btn = self._create_color_button("普通", "LOG", options_bar)
        self.log_warning_color_btn = self._create_color_button("警告", "WARNING", options_bar)
        self.log_error_color_btn = self._create_color_button("报错", "ERROR", options_bar)
        log_color_row.addWidget(self.log_info_color_btn)
        log_color_row.addWidget(self.log_warning_color_btn)
        log_color_row.addWidget(self.log_error_color_btn)

        self.log_preset_classic_btn = QPushButton("经典三色", options_bar)
        self.log_preset_soft_btn = QPushButton("护眼柔和", options_bar)
        self.log_preset_neon_btn = QPushButton("高对比霓虹", options_bar)
        log_color_row.addWidget(self.log_preset_classic_btn)
        log_color_row.addWidget(self.log_preset_soft_btn)
        log_color_row.addWidget(self.log_preset_neon_btn)

        self.log_row_tint_check = QCheckBox("警告/报错行微弱底色高亮", options_bar)
        log_color_row.addWidget(self.log_row_tint_check)
        log_color_row.addStretch(1)
        options_root.addLayout(log_color_row)

        options_bottom = QHBoxLayout()
        options_bottom.setSpacing(10)
        self.status = QLabel("", options_bar)
        self.status.setObjectName("description")
        self.status.setWordWrap(True)
        options_bottom.addWidget(self.status, 1)

        self.save_button = QPushButton("保存设置", options_bar)
        self.save_button.setProperty("accent", True)
        options_bottom.addWidget(self.save_button)
        options_root.addLayout(options_bottom)
        layout.addWidget(options_bar)

        self.open_skins_dir_button.clicked.connect(self.open_user_skins_dir)
        self.reload_skins_button.clicked.connect(self.reload_skins)
        self.reset_button.clicked.connect(self.reset)
        self.save_button.clicked.connect(self.save)
        self.font_combo.currentFontChanged.connect(lambda _font: self._preview())
        self.font_size_spin.valueChanged.connect(lambda _value: self._preview())
        self.custom_titlebar_check.toggled.connect(lambda _checked: self._preview())
        self.log_row_tint_check.toggled.connect(lambda _checked: self._preview())
        self.log_preset_classic_btn.clicked.connect(lambda: self.apply_log_color_preset("classic"))
        self.log_preset_soft_btn.clicked.connect(lambda: self.apply_log_color_preset("soft"))
        self.log_preset_neon_btn.clicked.connect(lambda: self.apply_log_color_preset("neon"))

        self._rebuild_skin_cards()
        self.load_config(context.get_theme())

    def _create_color_button(self, label: str, level: str, parent: QWidget) -> QPushButton:
        btn = QPushButton(parent)
        btn.setProperty("logLevel", level)
        btn.setProperty("colorLabel", label)
        btn.setToolTip(f"点击选择「{label}」日志文字颜色")
        btn.clicked.connect(lambda _checked=False, lvl=level: self._pick_log_color(lvl))
        return btn

    def _sync_log_color_buttons(self) -> None:
        mapping = {
            "LOG": self.log_info_color_btn,
            "WARNING": self.log_warning_color_btn,
            "ERROR": self.log_error_color_btn,
        }
        for level, btn in mapping.items():
            hex_color = self._log_colors[level]
            label = str(btn.property("colorLabel") or level)
            btn.setText(f"{label} {hex_color}")
            btn.setStyleSheet(
                f"background-color: #0f131a; color: {hex_color}; border: 1px solid {hex_color}; "
                "border-radius: 5px; padding: 4px 10px; font-weight: 600;"
            )

    def _pick_log_color(self, level: str) -> None:
        current = QColor(self._log_colors.get(level, DEFAULT_LOG_COLOR_INFO))
        chosen = QColorDialog.getColor(current, self, f"选择{level}日志颜色")
        if not chosen.isValid():
            return
        self.set_log_color(level, chosen.name().lower())

    def set_log_color(self, level: str, hex_color: str) -> None:
        lvl = str(level or "").upper()
        if lvl not in self._log_colors:
            return
        self._log_colors[lvl] = str(hex_color).strip().lower()
        self._sync_log_color_buttons()
        self._preview()

    def apply_log_color_preset(self, preset_key: str) -> None:
        preset = LOG_COLOR_PRESETS.get(preset_key)
        if not preset:
            return
        self._log_colors.update(preset)
        self._sync_log_color_buttons()
        self._preview()
        self.status.setText(f"已预览日志配色预设：{preset_key}（点击保存以持久化）")

    def _rebuild_skin_cards(self) -> None:
        while self.cards_grid.count():
            item = self.cards_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.skin_cards.clear()

        skins = self.context.list_skins()
        for idx, skin in enumerate(skins):
            card = SkinCard(skin, self.cards_container)
            card.selected.connect(self.select_skin)
            self.skin_cards[skin.id] = card
            self.cards_grid.addWidget(card, idx // 2, idx % 2)
        self.cards_grid.setColumnStretch(0, 1)
        self.cards_grid.setColumnStretch(1, 1)
        self.cards_grid.setRowStretch((len(skins) + 1) // 2, 1)
        self._sync_selected_card()

    def _sync_selected_card(self) -> None:
        for skin_id, card in self.skin_cards.items():
            card.set_selected(skin_id == self._selected_skin_id)

    def load_config(self, config: ThemeConfig) -> None:
        self._loading = True
        try:
            self._selected_skin_id = config.skin_id
            self.font_combo.setCurrentFont(QFont(config.font_family))
            self.font_size_spin.setValue(config.font_size)
            self.custom_titlebar_check.setChecked(config.use_custom_titlebar)
            self._log_colors = config.log_colors()
            self.log_row_tint_check.setChecked(config.log_row_tint)
            self._sync_log_color_buttons()
            self._sync_selected_card()
        finally:
            self._loading = False

    def config_from_controls(self) -> ThemeConfig:
        return ThemeConfig(
            skin_id=self._selected_skin_id,
            font_family=self.font_combo.currentFont().family(),
            font_size=self.font_size_spin.value(),
            use_custom_titlebar=self.custom_titlebar_check.isChecked(),
            log_color_info=self._log_colors["LOG"],
            log_color_warning=self._log_colors["WARNING"],
            log_color_error=self._log_colors["ERROR"],
            log_row_tint=self.log_row_tint_check.isChecked(),
        )

    def select_skin(self, skin_id: str) -> None:
        if skin_id not in self.skin_cards:
            return
        self._selected_skin_id = skin_id
        self._sync_selected_card()
        self._preview(save=True)
        skin = self.skin_cards[skin_id].skin
        self.status.setText(f"已切换：{skin.name}")
        self.context.log_info(f"已切换皮肤：{skin.name} ({skin.id})", "外观设置")

    def _preview(self, save: bool = False) -> None:
        if self._loading:
            return
        config = self.config_from_controls()
        self.context.apply_theme(config, save=save)
        if not save:
            self.status.setText("预览已应用（点击保存以持久化）")

    def open_user_skins_dir(self) -> None:
        target = self.context.get_user_skins_dir()
        target.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
        self.status.setText(f"已打开皮肤目录：{target}")

    def reload_skins(self) -> None:
        skins = self.context.reload_skins()
        self._rebuild_skin_cards()
        self.status.setText(f"已扫描到 {len(skins)} 套可用皮肤")
        self.context.log_info(f"重新扫描皮肤完成，共 {len(skins)} 套", "外观设置")

    def save(self) -> None:
        self.context.apply_theme(self.config_from_controls(), save=True)
        self.context.log_info("外观设置已保存", "外观设置")
        self.status.setText("设置已保存")

    def reset(self) -> None:
        default_config = self.context.reset_theme()
        self.load_config(default_config)
        self.context.log_info("外观设置已恢复默认（PyDracula Classic Dark）", "外观设置")
        self.status.setText("已恢复默认皮肤")


class AppearanceSettingsPlugin(LauncherPlugin):
    info = PluginInfo(
        "appearance.settings",
        "外观设置",
        "选择 PyDracula 风格皮肤、全局字体、自定义顶栏与右侧日志终端配色",
        version="1.1",
        order=8,
    )

    def create_widget(self, context: PluginContext) -> QWidget:
        self.page = AppearancePage(context)
        return self.page


def create_plugin() -> LauncherPlugin:
    return AppearanceSettingsPlugin()
