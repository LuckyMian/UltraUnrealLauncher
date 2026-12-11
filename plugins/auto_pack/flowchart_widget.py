"""AutoPack 速通计时器风格执行步骤面板（类 Dark Souls LiveSplit UI）。"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .models import (
    NodeStatus,
    STEP_LABELS,
    StepId,
    default_enabled_steps,
    normalize_enabled_steps,
)


# 严格按顺序展示，不允许任何同级别并行任务
ORDERED_STEPS: tuple[StepId, ...] = tuple(StepId)

# 状态圆点与文字配色：重点突出成功（绿）与失败/超时（红）
STATUS_DOT_COLORS: dict[NodeStatus, str] = {
    NodeStatus.PENDING: "#6e7681",
    NodeStatus.RUNNING: "#4f9cff",
    NodeStatus.SKIPPED: "#8b949e",
    NodeStatus.SUCCESS: "#3fb950",
    NodeStatus.PAUSED: "#e4ae52",
    NodeStatus.FAILED: "#f85149",
}

STATUS_TEXT_COLORS: dict[NodeStatus, str] = {
    NodeStatus.PENDING: "#c9d1d9",
    NodeStatus.RUNNING: "#e6edf3",
    NodeStatus.SKIPPED: "#6e7681",
    NodeStatus.SUCCESS: "#56d364",
    NodeStatus.PAUSED: "#f2cc60",
    NodeStatus.FAILED: "#ff7b72",
}

STATUS_BADGE_LABELS: dict[NodeStatus, str] = {
    NodeStatus.PENDING: "",
    NodeStatus.RUNNING: "执行中",
    NodeStatus.SKIPPED: "已跳过",
    NodeStatus.SUCCESS: "完成",
    NodeStatus.PAUSED: "已暂停",
    NodeStatus.FAILED: "失败",
}

_SOURCE_BADGE_META: dict[str, tuple[str, str]] = {
    "history": ("历史参考", "#3fb950"),
    "mixed": ("混合估算", "#4f9cff"),
    "heuristic": ("首次估算", "#e4ae52"),
    "calibrated": ("动态校准", "#79c0ff"),
}

DISABLED_PENDING_DOT_COLOR = "#3d444d"
DISABLED_PENDING_TEXT_COLOR = "#5a6370"
OVERTIME_TEXT_COLOR = "#ff6b6b"

_MONO_FONT_CSS = '"Consolas", "Cascadia Mono", "Courier New", monospace'


def format_split_time(seconds: float | None, *, show_tenths: bool = True) -> str:
    """将单步耗时格式化为速通计时风格（如 0:01.6、1:17 或 --:--）。"""
    if seconds is None:
        return "--:--"
    value = max(0.0, float(seconds))
    if show_tenths:
        total_tenths = int(round(value * 10.0))
        tenths = total_tenths % 10
        total_sec = total_tenths // 10
        hours, rem = divmod(total_sec, 3600)
        minutes, secs = divmod(rem, 60)
        if hours > 0:
            return f"{hours}:{minutes:02d}:{secs:02d}"
        return f"{minutes}:{secs:02d}.{tenths}"
    total_sec = int(round(value))
    hours, rem = divmod(total_sec, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def format_signed_delta(diff_sec: float, *, overtime_prefix: str = "超时 ") -> str:
    """格式化步骤与计划时长的差值：提前为 -Xs，超时为 超时 +Xs。"""
    diff = float(diff_sec)
    if diff > 0.05:
        if diff < 60.0:
            return f"{overtime_prefix}+{diff:.1f}s"
        total_sec = int(round(diff))
        minutes, secs = divmod(total_sec, 60)
        return f"{overtime_prefix}+{minutes}m{secs:02d}s"
    saved = max(0.0, -diff)
    if saved < 60.0:
        return f"-{saved:.1f}s"
    total_sec = int(round(saved))
    minutes, secs = divmod(total_sec, 60)
    return f"-{minutes}m{secs:02d}s"


def format_countdown(remaining_sec: float) -> str:
    """格式化单步实时倒计时（剩余 >= 0 显示倒计，超时显示 超时 +Xs）。"""
    rem = float(remaining_sec)
    if rem < 0.0:
        return format_signed_delta(-rem)
    if rem < 60.0:
        return f"倒计 {rem:.1f}s"
    total_sec = int(round(rem))
    minutes, secs = divmod(total_sec, 60)
    return f"倒计 {minutes}:{secs:02d}"


def format_total_clock_parts(seconds: float | None) -> tuple[str, str]:
    """拆分总耗时大号时钟的整数与小数部分，如 ('00:48', '.8')。"""
    if seconds is None:
        return ("00:00", ".0")
    total_tenths = int(round(max(0.0, float(seconds)) * 10.0))
    tenths = total_tenths % 10
    total_sec = total_tenths // 10
    hours, rem = divmod(total_sec, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return (f"{hours}:{minutes:02d}:{secs:02d}", f".{tenths}")
    return (f"{minutes:02d}:{secs:02d}", f".{tenths}")


class _StatusDot(QWidget):
    """可染色的圆形状态指示点（展示红/绿/蓝/黄/灰等步骤状态）。"""

    def __init__(self, color: str = STATUS_DOT_COLORS[NodeStatus.PENDING], parent=None) -> None:
        super().__init__(parent)
        self._color = QColor(color)
        self._color_hex = str(color)
        self.setFixedSize(12, 12)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def color_hex(self) -> str:
        return self._color_hex

    def set_color(self, color: str | QColor) -> None:
        if isinstance(color, QColor):
            self._color = QColor(color)
            self._color_hex = self._color.name()
        else:
            self._color_hex = str(color)
            self._color = QColor(self._color_hex)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        diameter = 8
        offset_x = (self.width() - diameter) // 2
        offset_y = (self.height() - diameter) // 2
        painter.drawEllipse(offset_x, offset_y, diameter, diameter)
        painter.end()


class _StepListItem(QFrame):
    """单行速通计时步骤项：[勾选框] [圆点] N. 步骤名称  [倒计/差值]  [预计/实际耗时]。"""

    clicked_step = Signal(int)
    toggled_step = Signal(int, bool)

    def __init__(
        self,
        step: StepId,
        *,
        default_checked: bool = True,
        row_index: int = 0,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.step = step
        self._row_index = row_index
        self.setObjectName("autoPackStepRow")
        self._status = NodeStatus.PENDING
        self._enabled = bool(default_checked)
        self._selected = False
        self._custom_dot_color: str | None = None
        self._elapsed: float | None = None
        self._planned: float | None = None
        self._is_overtime = False

        self.setFixedHeight(26)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 0, 10, 0)
        layout.setSpacing(8)

        self.checkbox = QCheckBox(self)
        self.checkbox.setChecked(self._enabled)
        self.checkbox.setCursor(Qt.CursorShape.PointingHandCursor)
        self.checkbox.setToolTip("勾选时执行此步骤，取消勾选则跳过")
        self.checkbox.toggled.connect(self._on_toggled)
        layout.addWidget(self.checkbox, 0, Qt.AlignmentFlag.AlignVCenter)

        self.status_dot = _StatusDot(parent=self)
        self.status_dot.setToolTip("步骤状态指示点（绿：预计内完成，红：超时/失败，蓝：执行中，黄：暂停，灰：未执行/跳过）")
        layout.addWidget(self.status_dot, 0, Qt.AlignmentFlag.AlignVCenter)

        self.label_button = QPushButton(f"{step.display_code}. {STEP_LABELS[step]}", self)
        self.label_button.setFlat(True)
        self.label_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.label_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.label_button.clicked.connect(lambda: self.clicked_step.emit(int(self.step)))
        layout.addWidget(self.label_button, 1)

        self.delta_label = QLabel("", self)
        self.delta_label.setMinimumWidth(96)
        self.delta_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.delta_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.time_label = QLabel("--:--", self)
        self.time_label.setMinimumWidth(70)
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.time_label, 0, Qt.AlignmentFlag.AlignVCenter)

        # 兼容外部属性访问
        self.status_badge = self.delta_label

        self._apply_style()

    def _on_toggled(self, checked: bool) -> None:
        self._enabled = bool(checked)
        self._apply_style()
        self.toggled_step.emit(int(self.step), self._enabled)

    def text(self) -> str:
        return self.label_button.text()

    def setText(self, text: str) -> None:
        self.label_button.setText(text)

    def dot_color(self) -> str:
        return self.status_dot.color_hex()

    def set_dot_color(self, color: str | None) -> None:
        """显式自定义圆点颜色；传入 None 恢复按步骤状态自动着色。"""
        self._custom_dot_color = str(color) if color else None
        self._apply_style()

    def is_step_enabled(self) -> bool:
        return self.checkbox.isChecked()

    def set_step_enabled(self, enabled: bool) -> None:
        target = bool(enabled)
        self._enabled = target
        self.checkbox.blockSignals(True)
        self.checkbox.setChecked(target)
        self.checkbox.blockSignals(False)
        self._apply_style()

    def set_checkbox_interactive(self, enabled: bool) -> None:
        self.checkbox.setEnabled(bool(enabled))

    def set_selected(self, selected: bool) -> None:
        target = bool(selected)
        if self._selected != target:
            self._selected = target
            self._apply_style()

    def is_overtime(self) -> bool:
        return self._is_overtime

    def delta_text(self) -> str:
        return self.delta_label.text()

    def time_text(self) -> str:
        return self.time_label.text()

    def planned_seconds(self) -> float | None:
        return self._planned

    def set_planned(self, planned: float | None) -> None:
        self._planned = float(planned) if planned is not None and float(planned) > 0.05 else None
        self._apply_style()

    def set_visual_status(
        self,
        status: NodeStatus,
        text: str,
        *,
        elapsed: float | None = None,
        planned: float | None = None,
    ) -> None:
        self._status = status
        self._custom_dot_color = None
        self._elapsed = float(elapsed) if elapsed is not None else None
        if planned is not None:
            self._planned = float(planned) if float(planned) > 0.05 else None
        self.label_button.setText(text)
        self._apply_style()

    def _apply_style(self) -> None:
        has_plan = self._planned is not None and self._planned > 0.05
        default_row_bg = "rgba(255, 255, 255, 0.025)" if (self._row_index % 2 == 1) else "transparent"
        row_bg = default_row_bg
        self._is_overtime = False

        if self._status == NodeStatus.PENDING and not self._enabled:
            dot_color = self._custom_dot_color or DISABLED_PENDING_DOT_COLOR
            text_color = DISABLED_PENDING_TEXT_COLOR
            delta_text = "跳过"
            delta_color = DISABLED_PENDING_TEXT_COLOR
            time_text = "--:--"
            time_color = DISABLED_PENDING_TEXT_COLOR
            self.label_button.setToolTip("已取消勾选（执行时将跳过此步骤），点击查看详情")
        elif self._status == NodeStatus.PENDING:
            dot_color = self._custom_dot_color or STATUS_DOT_COLORS[NodeStatus.PENDING]
            text_color = STATUS_TEXT_COLORS[NodeStatus.PENDING]
            delta_text = ""
            delta_color = "#8b949e"
            time_text = format_split_time(self._planned, show_tenths=False) if has_plan else "--:--"
            time_color = "#8b949e"
            self.label_button.setToolTip("点击查看步骤详情")
        elif self._status == NodeStatus.RUNNING:
            self.label_button.setToolTip("点击查看步骤详情")
            if has_plan and self._elapsed is not None and self._elapsed > float(self._planned):
                self._is_overtime = True
                row_bg = "rgba(248, 81, 73, 0.24)"
                dot_color = self._custom_dot_color or STATUS_DOT_COLORS[NodeStatus.FAILED]
                text_color = OVERTIME_TEXT_COLOR
                delta_text = format_signed_delta(self._elapsed - float(self._planned))
                delta_color = OVERTIME_TEXT_COLOR
                time_text = format_split_time(self._elapsed, show_tenths=True)
                time_color = OVERTIME_TEXT_COLOR
            elif has_plan and self._elapsed is not None:
                row_bg = "rgba(56, 139, 253, 0.22)"
                dot_color = self._custom_dot_color or STATUS_DOT_COLORS[NodeStatus.RUNNING]
                text_color = STATUS_TEXT_COLORS[NodeStatus.RUNNING]
                delta_text = format_countdown(float(self._planned) - self._elapsed)
                delta_color = "#58a6ff"
                time_text = format_split_time(self._elapsed, show_tenths=True)
                time_color = "#e6edf3"
            else:
                row_bg = "rgba(56, 139, 253, 0.22)"
                dot_color = self._custom_dot_color or STATUS_DOT_COLORS[NodeStatus.RUNNING]
                text_color = STATUS_TEXT_COLORS[NodeStatus.RUNNING]
                delta_text = "执行中"
                delta_color = "#58a6ff"
                time_text = format_split_time(self._elapsed if self._elapsed is not None else 0.0, show_tenths=True)
                time_color = "#e6edf3"
        elif self._status == NodeStatus.SUCCESS:
            self.label_button.setToolTip("点击查看步骤详情")
            if has_plan and self._elapsed is not None and self._elapsed > float(self._planned):
                self._is_overtime = True
                row_bg = "rgba(248, 81, 73, 0.22)"
                dot_color = self._custom_dot_color or STATUS_DOT_COLORS[NodeStatus.FAILED]
                text_color = OVERTIME_TEXT_COLOR
                delta_text = format_signed_delta(self._elapsed - float(self._planned))
                delta_color = OVERTIME_TEXT_COLOR
                time_text = format_split_time(self._elapsed, show_tenths=True)
                time_color = OVERTIME_TEXT_COLOR
            else:
                row_bg = "rgba(46, 160, 67, 0.11)"
                dot_color = self._custom_dot_color or STATUS_DOT_COLORS[NodeStatus.SUCCESS]
                text_color = STATUS_TEXT_COLORS[NodeStatus.SUCCESS]
                if has_plan and self._elapsed is not None:
                    delta_text = format_signed_delta(self._elapsed - float(self._planned))
                else:
                    delta_text = STATUS_BADGE_LABELS[NodeStatus.SUCCESS]
                delta_color = STATUS_TEXT_COLORS[NodeStatus.SUCCESS]
                time_text = format_split_time(self._elapsed, show_tenths=True) if self._elapsed is not None else ""
                time_color = STATUS_TEXT_COLORS[NodeStatus.SUCCESS]
        elif self._status == NodeStatus.FAILED:
            self.label_button.setToolTip("点击查看步骤详情")
            row_bg = "rgba(248, 81, 73, 0.22)"
            dot_color = self._custom_dot_color or STATUS_DOT_COLORS[NodeStatus.FAILED]
            text_color = STATUS_TEXT_COLORS[NodeStatus.FAILED]
            if has_plan and self._elapsed is not None and self._elapsed > float(self._planned):
                self._is_overtime = True
                delta_text = f"失败 {format_signed_delta(self._elapsed - float(self._planned), overtime_prefix='')}"
            else:
                delta_text = STATUS_BADGE_LABELS[NodeStatus.FAILED]
            delta_color = STATUS_TEXT_COLORS[NodeStatus.FAILED]
            time_text = format_split_time(self._elapsed, show_tenths=True) if self._elapsed is not None else "--:--"
            time_color = STATUS_TEXT_COLORS[NodeStatus.FAILED]
        elif self._status == NodeStatus.PAUSED:
            self.label_button.setToolTip("点击查看步骤详情")
            row_bg = "rgba(228, 174, 82, 0.16)"
            dot_color = self._custom_dot_color or STATUS_DOT_COLORS[NodeStatus.PAUSED]
            text_color = STATUS_TEXT_COLORS[NodeStatus.PAUSED]
            delta_text = STATUS_BADGE_LABELS[NodeStatus.PAUSED]
            delta_color = STATUS_TEXT_COLORS[NodeStatus.PAUSED]
            time_text = format_split_time(self._elapsed, show_tenths=True) if self._elapsed is not None else "--:--"
            time_color = STATUS_TEXT_COLORS[NodeStatus.PAUSED]
        else:
            self.label_button.setToolTip("点击查看步骤详情")
            dot_color = self._custom_dot_color or STATUS_DOT_COLORS[self._status]
            text_color = STATUS_TEXT_COLORS[self._status]
            delta_text = STATUS_BADGE_LABELS[self._status]
            delta_color = text_color
            time_text = "--:--"
            time_color = text_color

        self.status_dot.set_color(dot_color)
        self.delta_label.setText(delta_text)
        self.delta_label.setStyleSheet(
            f"QLabel {{ color: {delta_color}; background: transparent; font-family: {_MONO_FONT_CSS}; "
            "font-size: 12px; font-weight: 700; }}"
        )
        self.time_label.setText(time_text)
        self.time_label.setStyleSheet(
            f"QLabel {{ color: {time_color}; background: transparent; font-family: {_MONO_FONT_CSS}; "
            "font-size: 12px; font-weight: 700; }}"
        )

        left_border = "border-left: 2px solid #58a6ff;" if self._selected else "border-left: 2px solid transparent;"
        self.setStyleSheet(
            f"QFrame#autoPackStepRow {{ background: {row_bg}; border: none; {left_border} border-radius: 3px; }}"
            "QFrame#autoPackStepRow:hover { background: rgba(255, 255, 255, 0.06); }"
        )
        weight = "600" if self._status == NodeStatus.RUNNING or self._is_overtime else "500"
        self.label_button.setStyleSheet(
            f"QPushButton {{ color: {text_color}; background: transparent; border: none; padding: 0px 2px; "
            f"text-align: left; font-weight: {weight}; font-size: 12px; }}"
            f"QPushButton:hover {{ color: {text_color}; background: transparent; border: none; }}"
            f"QPushButton:pressed {{ color: {text_color}; background: transparent; border: none; }}"
        )


# 兼容旧内部类命名
_FlowNode = _StepListItem


class FlowchartWidget(QWidget):
    """类 LiveSplit 速通计时器风格 AutoPack 步骤清单（0..11 严格串行，底部实时总耗时）。"""

    node_selected = Signal(int)
    step_selected = Signal(int)
    step_toggled = Signal(int, bool)
    enabled_steps_changed = Signal(object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("autoPackStepListContainer")
        self._states = {step: NodeStatus.PENDING for step in ORDERED_STEPS}
        self._messages: dict[StepId, str] = {}
        self._nodes: dict[StepId, _StepListItem] = {}
        self._selected_step: StepId | None = None
        self._total_clock_text: str = "00:00.0"

        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        self._panel = QFrame(self)
        self._panel.setObjectName("autoPackSpeedrunPanel")
        self._panel.setStyleSheet(
            "QFrame#autoPackSpeedrunPanel { background: #0a0c10; border: 1px solid #262c36; border-radius: 6px; }"
        )
        panel_layout = QVBoxLayout(self._panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(0)

        # 中间步骤滚动区（移除冗余顶部标题栏，直接展示 0..11 速通步骤行）
        self._scroll = QScrollArea(self._panel)
        self._scroll.setObjectName("autoPackStepScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea#autoPackStepScroll { background: transparent; border: none; }")

        list_container = QWidget(self._scroll)
        list_container.setStyleSheet("background: transparent;")
        list_layout = QVBoxLayout(list_container)
        list_layout.setContentsMargins(4, 6, 4, 4)
        list_layout.setSpacing(1)

        defaults = default_enabled_steps()
        for idx, step in enumerate(ORDERED_STEPS):
            node = _StepListItem(step, default_checked=defaults[step], row_index=idx, parent=list_container)
            node.clicked_step.connect(self._select)
            node.toggled_step.connect(self._on_node_toggled)
            self._nodes[step] = node
            list_layout.addWidget(node)
        list_layout.addStretch(1)

        self._scroll.setWidget(list_container)
        panel_layout.addWidget(self._scroll, 1)

        # LiveSplit 分隔线
        divider = QFrame(self._panel)
        divider.setFixedHeight(1)
        divider.setStyleSheet("background: #3d444d; border: none;")
        panel_layout.addWidget(divider)

        # 底部总耗时大字时钟区
        footer = QFrame(self._panel)
        footer.setObjectName("autoPackSpeedrunFooter")
        footer.setStyleSheet(
            "QFrame#autoPackSpeedrunFooter { background: #0d1016; border: none; "
            "border-bottom-left-radius: 6px; border-bottom-right-radius: 6px; }"
        )
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(12, 6, 12, 8)
        footer_layout.setSpacing(2)

        self.total_timer_label = QLabel(footer)
        self.total_timer_label.setTextFormat(Qt.TextFormat.RichText)
        self.total_timer_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.total_timer_label.setStyleSheet("background: transparent;")
        footer_layout.addWidget(self.total_timer_label)

        summary_row = QHBoxLayout()
        summary_row.setContentsMargins(0, 0, 0, 0)
        summary_row.setSpacing(10)

        self.footer_left_label = QLabel("当前总耗时 · 预计总耗时", footer)
        self.footer_left_label.setStyleSheet("color: #9aa7b8; font-size: 12px; background: transparent;")
        summary_row.addWidget(self.footer_left_label, 0)

        self.source_badge = QLabel("", footer)
        self.source_badge.setVisible(False)
        summary_row.addWidget(self.source_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        summary_row.addStretch(1)

        self.footer_delta_label = QLabel("", footer)
        self.footer_delta_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.footer_delta_label.setStyleSheet(
            f"color: #8b949e; font-family: {_MONO_FONT_CSS}; font-size: 12px; font-weight: 700; background: transparent;"
        )
        summary_row.addWidget(self.footer_delta_label, 0)

        self.footer_planned_label = QLabel("--:--", footer)
        self.footer_planned_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.footer_planned_label.setStyleSheet(
            f"color: #e6edf3; font-family: {_MONO_FONT_CSS}; font-size: 13px; font-weight: 700; background: transparent;"
        )
        summary_row.addWidget(self.footer_planned_label, 0)
        footer_layout.addLayout(summary_row)

        panel_layout.addWidget(footer)
        outer_layout.addWidget(self._panel)

        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(320)
        self.setMinimumWidth(360)

        self.node_states = self._states
        self.reset()
        self.reset_timing()

    def sizeHint(self) -> QSize:
        return QSize(560, 412)

    def _set_source_badge(self, source_key: str) -> None:
        if not source_key:
            self.source_badge.setVisible(False)
            return
        label, color = _SOURCE_BADGE_META.get(source_key, ("首次估算", "#e4ae52"))
        self.source_badge.setText(label)
        self.source_badge.setStyleSheet(
            f"color: {color}; border: 1px solid {color}; background: transparent; "
            "font-size: 11px; padding: 0px 6px; border-radius: 3px;"
        )
        self.source_badge.setVisible(True)

    def _render_total_clock(self, seconds: float | None, color: str) -> None:
        main_part, tenths_part = format_total_clock_parts(seconds)
        self._total_clock_text = f"{main_part}{tenths_part}"
        self.total_timer_label.setText(
            f"<span style='font-family:{_MONO_FONT_CSS}; font-size:32px; font-weight:800; color:{color};'>{main_part}</span>"
            f"<span style='font-family:{_MONO_FONT_CSS}; font-size:19px; font-weight:700; color:{color};'>{tenths_part}</span>"
        )

    def reset_timing(self) -> None:
        """清空计划耗时与总耗时时钟显示。"""
        for node in self._nodes.values():
            node.set_planned(None)
        self._set_source_badge("")
        self._render_total_clock(0.0, "#e6edf3")
        self.footer_left_label.setText("当前总耗时 · 预计总耗时")
        self.footer_delta_label.setText("")
        self.footer_planned_label.setText("--:--")

    def apply_timing_plan(self, plan: Mapping[str, Any] | Any | None) -> None:
        """将估算计划中的各步骤预计时长与总预计时长应用到速通列表。"""
        if plan is None:
            return
        if isinstance(plan, Mapping):
            raw_steps = plan.get("steps") or {}
            planned_total = float(plan.get("planned_total_sec") or 0.0)
            source = str(plan.get("estimate_source") or "heuristic")
        else:
            raw_steps = getattr(plan, "steps", None) or {}
            planned_total = float(getattr(plan, "planned_total_sec", 0.0) or 0.0)
            source = str(getattr(plan, "estimate_source", "heuristic") or "heuristic")

        for raw_key, item in raw_steps.items():
            try:
                step_id = StepId(int(raw_key))
            except (TypeError, ValueError):
                continue
            if isinstance(item, Mapping):
                enabled = bool(item.get("enabled", True))
                planned_sec = float(item.get("planned_sec") or 0.0)
            else:
                enabled = bool(getattr(item, "enabled", True))
                planned_sec = float(getattr(item, "planned_sec", 0.0) or 0.0)
            self._nodes[step_id].set_planned(planned_sec if enabled else None)

        self._set_source_badge(source)
        self.footer_planned_label.setText(format_split_time(planned_total, show_tenths=False) if planned_total > 0.5 else "--:--")

    def update_total_timing(
        self,
        actual_sec: float,
        planned_sec: float,
        *,
        is_overtime: bool = False,
        overtime_sec: float = 0.0,
        current_step_remaining_sec: float | None = None,
        source_key: str = "",
        finished_ok: bool | None = None,
    ) -> None:
        """刷新速通面板底部的当前总耗时、预计总耗时及总差值。"""
        if source_key:
            self._set_source_badge(source_key)

        has_plan = float(planned_sec) > 0.5
        total_overtime = has_plan and float(actual_sec) > float(planned_sec)
        any_overtime = bool(is_overtime or total_overtime)

        if finished_ok is True:
            clock_color = "#ff6b6b" if total_overtime else "#3fb950"
        elif finished_ok is False:
            clock_color = "#f85149"
        elif any_overtime:
            clock_color = "#ff6b6b"
        else:
            clock_color = "#56d364"

        self._render_total_clock(actual_sec, clock_color)

        if finished_ok is True:
            self.footer_left_label.setText("已完成 · 预计总耗时")
        elif finished_ok is False:
            self.footer_left_label.setText("已中断 · 预计总耗时")
        elif current_step_remaining_sec is not None:
            self.footer_left_label.setText(f"预计总耗时（{format_countdown(current_step_remaining_sec)}）")
        else:
            self.footer_left_label.setText("当前总耗时 · 预计总耗时")

        self.footer_planned_label.setText(format_split_time(planned_sec, show_tenths=False) if has_plan else "--:--")

        if finished_ok is not None and has_plan:
            diff = float(actual_sec) - float(planned_sec)
            delta_txt = format_signed_delta(diff)
            delta_color = "#ff6b6b" if diff > 0.05 else "#56d364"
            self.footer_delta_label.setText(delta_txt)
            self.footer_delta_label.setStyleSheet(
                f"color: {delta_color}; font-family: {_MONO_FONT_CSS}; font-size: 12px; font-weight: 700; background: transparent;"
            )
        elif total_overtime:
            over_val = overtime_sec if overtime_sec > 0.05 else (float(actual_sec) - float(planned_sec))
            self.footer_delta_label.setText(format_signed_delta(over_val))
            self.footer_delta_label.setStyleSheet(
                f"color: #ff6b6b; font-family: {_MONO_FONT_CSS}; font-size: 12px; font-weight: 700; background: transparent;"
            )
        else:
            self.footer_delta_label.setText("")

    def reset(self) -> None:
        """将全部步骤项重置为未开始的 PENDING 状态与默认文案（保留当前勾选状态）。"""
        for step in ORDERED_STEPS:
            self._states[step] = NodeStatus.PENDING
            self._messages[step] = ""
            node = self._nodes[step]
            node.set_visual_status(
                NodeStatus.PENDING,
                f"{step.display_code}. {STEP_LABELS[step]}",
                elapsed=None,
                planned=node.planned_seconds(),
            )
        self.update()

    def _select(self, value: int) -> None:
        step = StepId(value)
        if self._selected_step is not None and self._selected_step in self._nodes:
            self._nodes[self._selected_step].set_selected(False)
        self._selected_step = step
        self._nodes[step].set_selected(True)
        self.node_selected.emit(value)
        self.step_selected.emit(value)

    def _on_node_toggled(self, value: int, checked: bool) -> None:
        self.step_toggled.emit(value, checked)
        self.enabled_steps_changed.emit(self.enabled_steps())

    def is_step_enabled(self, step: StepId | int) -> bool:
        return self._nodes[StepId(int(step))].is_step_enabled()

    def set_step_enabled(self, step: StepId | int, enabled: bool) -> None:
        step_id = StepId(int(step))
        self._nodes[step_id].set_step_enabled(enabled)

    def enabled_steps(self) -> dict[StepId, bool]:
        return {step: self._nodes[step].is_step_enabled() for step in ORDERED_STEPS}

    def set_enabled_steps(self, mapping: dict[Any, Any] | None) -> None:
        normalized = normalize_enabled_steps(mapping)
        for step, checked in normalized.items():
            self._nodes[step].set_step_enabled(checked)
        self.update()

    def set_all_steps_enabled(self, enabled: bool = True) -> None:
        target = bool(enabled)
        for step in ORDERED_STEPS:
            self._nodes[step].set_step_enabled(target)
        self.enabled_steps_changed.emit(self.enabled_steps())
        self.update()

    def set_editing_enabled(self, enabled: bool) -> None:
        for node in self._nodes.values():
            node.set_checkbox_interactive(enabled)

    def set_node_status(
        self,
        step: StepId | int,
        status: NodeStatus | str,
        message: str = "",
        elapsed: float | None = None,
        planned: float | None = None,
    ) -> None:
        step = StepId(int(step))
        status = NodeStatus(status)
        self._states[step] = status
        node = self._nodes[step]
        effective_planned = planned if planned is not None else node.planned_seconds()
        text = f"{step.display_code}. {STEP_LABELS[step]}"
        self._messages[step] = message
        node.set_visual_status(status, text, elapsed=elapsed, planned=effective_planned)
        self.update()

    update_status = set_node_status

    def set_dot_color(self, step: StepId | int, color: str | None) -> None:
        """为指定步骤的状态圆点自定义颜色（传入 None 恢复按状态配色）。"""
        self._nodes[StepId(int(step))].set_dot_color(color)

    def dot_color(self, step: StepId | int) -> str:
        """返回指定步骤状态圆点当前的十六进制颜色。"""
        return self._nodes[StepId(int(step))].dot_color()

    def set_statuses(self, statuses: dict[StepId | int, NodeStatus | str]) -> None:
        for step, status in statuses.items():
            self.set_node_status(step, status)

    def status(self, step: StepId | int) -> NodeStatus:
        return self._states[StepId(int(step))]

    def message(self, step: StepId | int) -> str:
        return self._messages.get(StepId(int(step)), "")

    def shutdown(self) -> None:
        for node in self._nodes.values():
            try:
                node.clicked_step.disconnect()
            except RuntimeError:
                pass
            try:
                node.toggled_step.disconnect()
            except RuntimeError:
                pass
