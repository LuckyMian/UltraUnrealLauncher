"""AutoPack 有序步骤列表控件（Markdown 有序列表风格：前方勾选框 + 可染色状态圆点 + 串行步骤项）。"""
from __future__ import annotations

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

# 状态圆点与文字配色：重点突出成功（绿）与失败（红）
STATUS_DOT_COLORS: dict[NodeStatus, str] = {
    NodeStatus.PENDING: "#6e7681",
    NodeStatus.RUNNING: "#4f9cff",
    NodeStatus.SKIPPED: "#8b949e",
    NodeStatus.SUCCESS: "#3fb950",
    NodeStatus.PAUSED: "#e4ae52",
    NodeStatus.FAILED: "#f85149",
}

STATUS_TEXT_COLORS: dict[NodeStatus, str] = {
    NodeStatus.PENDING: "#d0d7de",
    NodeStatus.RUNNING: "#79c0ff",
    NodeStatus.SKIPPED: "#8b949e",
    NodeStatus.SUCCESS: "#7ee787",
    NodeStatus.PAUSED: "#f2cc60",
    NodeStatus.FAILED: "#ff7b72",
}

STATUS_BADGE_LABELS: dict[NodeStatus, str] = {
    NodeStatus.PENDING: "",
    NodeStatus.RUNNING: "执行中",
    NodeStatus.SKIPPED: "已跳过",
    NodeStatus.SUCCESS: "成功",
    NodeStatus.PAUSED: "已暂停",
    NodeStatus.FAILED: "失败",
}

DISABLED_PENDING_DOT_COLOR = "#3d444d"
DISABLED_PENDING_TEXT_COLOR = "#6e7681"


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
    """单行 Markdown 有序列表步骤项：[勾选框] [状态圆点] N. 步骤名称  [状态标签]。"""

    clicked_step = Signal(int)
    toggled_step = Signal(int, bool)

    def __init__(self, step: StepId, *, default_checked: bool = True, parent=None) -> None:
        super().__init__(parent)
        self.step = step
        self.setObjectName("autoPackStepRow")
        self._status = NodeStatus.PENDING
        self._enabled = bool(default_checked)
        self._selected = False
        self._custom_dot_color: str | None = None

        self.setFixedHeight(23)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 0, 8, 0)
        layout.setSpacing(8)

        self.checkbox = QCheckBox(self)
        self.checkbox.setChecked(self._enabled)
        self.checkbox.setCursor(Qt.CursorShape.PointingHandCursor)
        self.checkbox.setToolTip("勾选时执行此步骤，取消勾选则跳过")
        self.checkbox.toggled.connect(self._on_toggled)
        layout.addWidget(self.checkbox, 0, Qt.AlignmentFlag.AlignVCenter)

        self.status_dot = _StatusDot(parent=self)
        self.status_dot.setToolTip("步骤状态指示点（绿：成功，红：失败，蓝：执行中，黄：暂停，灰：未执行/跳过）")
        layout.addWidget(self.status_dot, 0, Qt.AlignmentFlag.AlignVCenter)

        self.label_button = QPushButton(f"{step.display_code}. {STEP_LABELS[step]}", self)
        self.label_button.setFlat(True)
        self.label_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.label_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.label_button.clicked.connect(lambda: self.clicked_step.emit(int(self.step)))
        layout.addWidget(self.label_button, 1)

        self.status_badge = QLabel("", self)
        self.status_badge.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.status_badge, 0, Qt.AlignmentFlag.AlignVCenter)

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

    def set_visual_status(self, status: NodeStatus, text: str) -> None:
        self._status = status
        self._custom_dot_color = None
        self.label_button.setText(text)
        self._apply_style()

    def _apply_style(self) -> None:
        if self._status == NodeStatus.PENDING and not self._enabled:
            dot_color = self._custom_dot_color or DISABLED_PENDING_DOT_COLOR
            text_color = DISABLED_PENDING_TEXT_COLOR
            badge_text = "跳过"
            self.label_button.setToolTip("已取消勾选（执行时将跳过此步骤），点击查看详情")
        else:
            dot_color = self._custom_dot_color or STATUS_DOT_COLORS[self._status]
            text_color = STATUS_TEXT_COLORS[self._status]
            badge_text = STATUS_BADGE_LABELS[self._status]
            self.label_button.setToolTip("点击查看步骤详情")

        self.status_dot.set_color(dot_color)
        self.status_badge.setText(badge_text)
        self.status_badge.setStyleSheet(f"QLabel {{ color: {dot_color}; background: transparent; font-size: 11px; }}")

        row_bg = "rgba(79, 156, 255, 0.12)" if self._selected else "transparent"
        self.setStyleSheet(
            f"QFrame#autoPackStepRow {{ background: {row_bg}; border: none; border-radius: 4px; }}"
            "QFrame#autoPackStepRow:hover { background: rgba(255, 255, 255, 0.05); }"
        )
        self.label_button.setStyleSheet(
            f"QPushButton {{ color: {text_color}; background: transparent; border: none; padding: 0px 2px; text-align: left; }}"
            f"QPushButton:hover {{ color: {text_color}; background: transparent; border: none; }}"
            f"QPushButton:pressed {{ color: {text_color}; background: transparent; border: none; }}"
        )


# 兼容旧内部类命名
_FlowNode = _StepListItem


class FlowchartWidget(QWidget):
    """Markdown 有序列表形态的 AutoPack 步骤清单（0..11 严格串行，无同级并行项）。"""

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

        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("autoPackStepScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.StyledPanel)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(
            "QScrollArea#autoPackStepScroll { background: #161b22; border: 1px solid #30363d; border-radius: 6px; }"
        )

        list_container = QWidget(self._scroll)
        list_container.setStyleSheet("background: transparent;")
        list_layout = QVBoxLayout(list_container)
        list_layout.setContentsMargins(6, 4, 6, 4)
        list_layout.setSpacing(1)

        defaults = default_enabled_steps()
        for step in ORDERED_STEPS:
            node = _StepListItem(step, default_checked=defaults[step], parent=list_container)
            node.clicked_step.connect(self._select)
            node.toggled_step.connect(self._on_node_toggled)
            self._nodes[step] = node
            list_layout.addWidget(node)
        list_layout.addStretch(1)

        self._scroll.setWidget(list_container)
        outer_layout.addWidget(self._scroll)

        # 适中高度：常规窗口下完整呈现 12 步有序列表，小窗口下通过滚动条平滑浏览
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumHeight(250)
        self.setMaximumHeight(308)
        self.setMinimumWidth(360)

        self.node_states = self._states
        self.reset()

    def sizeHint(self) -> QSize:
        return QSize(560, 304)

    def reset(self) -> None:
        """将全部步骤项重置为未开始的 PENDING 状态与默认文案（保留当前勾选状态）。"""
        for step in ORDERED_STEPS:
            self.set_node_status(step, NodeStatus.PENDING, "")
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
        text = f"{step.display_code}. {STEP_LABELS[step]}"
        if elapsed is not None and status == NodeStatus.SUCCESS:
            if planned is not None and planned > 0.5:
                text += f"  ✓ {elapsed:.1f}s（计划 {planned:.0f}s）"
            else:
                text += f"  ✓ {elapsed:.1f}s"
        elif status == NodeStatus.RUNNING and planned is not None and planned > 0.5:
            if elapsed is not None:
                text += f"  {elapsed:.0f}s / ~{planned:.0f}s"
            else:
                text += f"  ~{planned:.0f}s"
        self._messages[step] = message
        self._nodes[step].set_visual_status(status, text)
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
