"""AutoPack 流程图控件（支持逐步骤勾选跳过、前置检查及 9a/9b 并行分支展示）。"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QCheckBox, QFrame, QHBoxLayout, QSizePolicy, QToolButton, QWidget

from .models import NodeStatus, STEP_LABELS, StepId, normalize_enabled_steps


STATUS_COLORS = {
    NodeStatus.PENDING: ("#687386", "#1b2430"),
    NodeStatus.RUNNING: ("#4f9cff", "#162b46"),
    NodeStatus.SKIPPED: ("#53c7a5", "#173b35"),
    NodeStatus.SUCCESS: ("#69d38a", "#173a26"),
    NodeStatus.PAUSED: ("#e4ae52", "#48351a"),
    NodeStatus.FAILED: ("#ef6b73", "#481f28"),
}

DISABLED_PENDING_COLORS = ("#536073", "#141a23")

SERIAL_STEPS: tuple[StepId, ...] = (
    StepId.PRE_CHECK,
    StepId.EXTERNAL_SYNC,
    StepId.ENVIRONMENT,
    StepId.PROJECT_SYNC,
    StepId.EDITOR_BUILD,
    StepId.RUNTIME_BUILD,
    StepId.COOK,
    StepId.PREVIEW,
    StepId.PACK,
)

PARALLEL_TAIL_STEPS: tuple[StepId, StepId] = (
    StepId.PRE_PUBLISH,
    StepId.PUBLISH,
)


class _FlowNode(QFrame):
    """单个流程图节点：左侧勾选框控制执行/跳过，右侧点击查看步骤详情。"""

    clicked_step = Signal(int)
    toggled_step = Signal(int, bool)

    def __init__(self, step: StepId, parent=None) -> None:
        super().__init__(parent)
        self.step = step
        self.setObjectName("autoPackFlowNode")
        self._status = NodeStatus.PENDING
        self._enabled = True

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 2, 6, 2)
        layout.setSpacing(4)

        self.checkbox = QCheckBox(self)
        self.checkbox.setChecked(True)
        self.checkbox.setCursor(Qt.CursorShape.PointingHandCursor)
        self.checkbox.setToolTip("勾选时执行此步骤，取消勾选则跳过")
        self.checkbox.setStyleSheet("QCheckBox { background: transparent; padding: 0px; margin: 0px; }")
        self.checkbox.toggled.connect(self._on_toggled)
        layout.addWidget(self.checkbox, 0, Qt.AlignmentFlag.AlignVCenter)

        self.label_button = QToolButton(self)
        self.label_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.label_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.label_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.label_button.setText(f"{step.display_code}. {STEP_LABELS[step]}")
        self.label_button.clicked.connect(lambda: self.clicked_step.emit(int(self.step)))
        layout.addWidget(self.label_button, 1)

        self._apply_style()

    def _on_toggled(self, checked: bool) -> None:
        self._enabled = bool(checked)
        self._apply_style()
        self.toggled_step.emit(int(self.step), self._enabled)

    def text(self) -> str:
        return self.label_button.text()

    def setText(self, text: str) -> None:
        self.label_button.setText(text)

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

    def set_visual_status(self, status: NodeStatus, text: str) -> None:
        self._status = status
        self.label_button.setText(text)
        self._apply_style()

    def _apply_style(self) -> None:
        if self._status == NodeStatus.PENDING and not self._enabled:
            foreground, background = DISABLED_PENDING_COLORS
            border_style = "dashed"
            hover_bg = "#202a38"
            hover_fg = "#9fb0c7"
            self.label_button.setToolTip("已取消勾选（执行时将跳过此步骤），点击查看详情")
        else:
            foreground, background = STATUS_COLORS[self._status]
            border_style = "solid"
            hover_bg = foreground
            hover_fg = "#101820"
            self.label_button.setToolTip("点击查看步骤详情")

        self.setStyleSheet(
            f"QFrame#autoPackFlowNode {{ background: {background}; border: 1px {border_style} {foreground}; border-radius: 7px; }}"
        )
        self.label_button.setStyleSheet(
            f"QToolButton {{ color: {foreground}; background: transparent; border: none; padding: 2px 4px; text-align: left; }}"
            f"QToolButton:hover {{ background: {hover_bg}; color: {hover_fg}; border-radius: 4px; }}"
        )


class FlowchartWidget(QWidget):
    node_selected = Signal(int)
    step_selected = Signal(int)
    step_toggled = Signal(int, bool)
    enabled_steps_changed = Signal(object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(180)
        self.setMinimumWidth(520)
        self._states = {step: NodeStatus.PENDING for step in StepId}
        self._messages: dict[StepId, str] = {}
        self._nodes: dict[StepId, _FlowNode] = {}
        for step in StepId:
            node = _FlowNode(step, self)
            node.clicked_step.connect(self._select)
            node.toggled_step.connect(self._on_node_toggled)
            self._nodes[step] = node
        self.node_states = self._states
        self.reset()
        self._layout_nodes()

    def reset(self) -> None:
        """将全部流程图节点重置为未开始的 PENDING 颜色与默认文案（保留当前步骤勾选状态）。"""
        for step in StepId:
            self.set_node_status(step, NodeStatus.PENDING, "")
        self.update()

    def _select(self, value: int) -> None:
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
        return {step: self._nodes[step].is_step_enabled() for step in StepId}

    def set_enabled_steps(self, mapping: dict[Any, Any] | None) -> None:
        normalized = normalize_enabled_steps(mapping)
        for step, checked in normalized.items():
            self._nodes[step].set_step_enabled(checked)
        self.update()

    def set_all_steps_enabled(self, enabled: bool = True) -> None:
        target = bool(enabled)
        for step in StepId:
            self._nodes[step].set_step_enabled(target)
        self.enabled_steps_changed.emit(self.enabled_steps())
        self.update()

    def set_editing_enabled(self, enabled: bool) -> None:
        for node in self._nodes.values():
            node.set_checkbox_interactive(enabled)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout_nodes()

    def _layout_nodes(self) -> None:
        if not self._nodes:
            return
        width = max(self.width(), 520)
        gap_x = 26
        columns = max(1, min(5, width // 190))
        node_width = max(155, (width - (columns - 1) * gap_x) // columns)
        serial_height = 52
        branch_height = 40
        branch_gap = 8
        row_step_y = 84

        # 槽位 0..8 放串行步骤，槽位 9 放 9a/9b 并行分支对
        for index, step in enumerate(SERIAL_STEPS):
            row, column = divmod(index, columns)
            x = column * (node_width + gap_x)
            y = row * row_step_y + 10
            self._nodes[step].setGeometry(QRect(x, y, node_width, serial_height))

        tail_row, tail_col = divmod(len(SERIAL_STEPS), columns)
        tail_x = tail_col * (node_width + gap_x)
        tail_block_height = branch_height * 2 + branch_gap
        if tail_col > 0:
            pack_rect = self._nodes[StepId.PACK].geometry()
            tail_y = max(8, pack_rect.center().y() - tail_block_height // 2)
        else:
            tail_y = tail_row * row_step_y + 10

        self._nodes[StepId.PRE_PUBLISH].setGeometry(QRect(tail_x, tail_y, node_width, branch_height))
        self._nodes[StepId.PUBLISH].setGeometry(
            QRect(tail_x, tail_y + branch_height + branch_gap, node_width, branch_height)
        )

        bottom = max(node.geometry().bottom() for node in self._nodes.values())
        self.setMinimumHeight(bottom + 14)
        self.update()

    def set_node_status(
        self,
        step: StepId | int,
        status: NodeStatus | str,
        message: str = "",
        elapsed: float | None = None,
    ) -> None:
        step = StepId(int(step))
        status = NodeStatus(status)
        self._states[step] = status
        text = f"{step.display_code}. {STEP_LABELS[step]}"
        if elapsed is not None and status == NodeStatus.SUCCESS:
            text += f"  ✓ {elapsed:.1f}s"
        self._messages[step] = message
        self._nodes[step].set_visual_status(status, text)
        self.update()

    update_status = set_node_status

    def set_statuses(self, statuses: dict[StepId | int, NodeStatus | str]) -> None:
        for step, status in statuses.items():
            self.set_node_status(step, status)

    def status(self, step: StepId | int) -> NodeStatus:
        return self._states[StepId(int(step))]

    def message(self, step: StepId | int) -> str:
        return self._messages.get(StepId(int(step)), "")

    @staticmethod
    def _draw_arrow_head(painter: QPainter, tip: QPoint, direction: str) -> None:
        if direction == "right":
            painter.drawLine(QPoint(tip.x() - 5, tip.y() - 4), tip)
            painter.drawLine(QPoint(tip.x() - 5, tip.y() + 4), tip)
        elif direction == "down":
            painter.drawLine(QPoint(tip.x() - 4, tip.y() - 5), tip)
            painter.drawLine(QPoint(tip.x() + 4, tip.y() - 5), tip)

    def _draw_serial_link(self, painter: QPainter, src: QRect, dst: QRect) -> None:
        if abs(src.center().y() - dst.center().y()) <= 20 and dst.left() > src.right():
            y = src.center().y()
            start = QPoint(src.right() + 2, y)
            end = QPoint(dst.left() - 2, y)
            painter.drawLine(start, end)
            self._draw_arrow_head(painter, end, "right")
        else:
            mid_y = (src.bottom() + dst.top()) // 2
            p1 = QPoint(src.center().x(), src.bottom() + 2)
            p2 = QPoint(src.center().x(), mid_y)
            p3 = QPoint(dst.center().x(), mid_y)
            p4 = QPoint(dst.center().x(), dst.top() - 2)
            painter.drawLine(p1, p2)
            painter.drawLine(p2, p3)
            painter.drawLine(p3, p4)
            self._draw_arrow_head(painter, p4, "down")

    def _draw_parallel_fork(self, painter: QPainter, src: QRect, upper: QRect, lower: QRect) -> None:
        if upper.left() > src.right():
            fork_x = (src.right() + upper.left()) // 2
            src_y = src.center().y()
            upper_y = upper.center().y()
            lower_y = lower.center().y()
            painter.drawLine(QPoint(src.right() + 2, src_y), QPoint(fork_x, src_y))
            painter.drawLine(QPoint(fork_x, upper_y), QPoint(fork_x, lower_y))
            upper_end = QPoint(upper.left() - 2, upper_y)
            lower_end = QPoint(lower.left() - 2, lower_y)
            painter.drawLine(QPoint(fork_x, upper_y), upper_end)
            painter.drawLine(QPoint(fork_x, lower_y), lower_end)
            self._draw_arrow_head(painter, upper_end, "right")
            self._draw_arrow_head(painter, lower_end, "right")
        else:
            mid_y = (src.bottom() + upper.top()) // 2
            p1 = QPoint(src.center().x(), src.bottom() + 2)
            p2 = QPoint(src.center().x(), mid_y)
            upper_top = QPoint(upper.center().x(), upper.top() - 2)
            painter.drawLine(p1, p2)
            painter.drawLine(p2, QPoint(upper.center().x(), mid_y))
            painter.drawLine(QPoint(upper.center().x(), mid_y), upper_top)
            self._draw_arrow_head(painter, upper_top, "down")
            side_x = max(4, upper.left() - 10)
            painter.drawLine(QPoint(upper.center().x(), mid_y), QPoint(side_x, mid_y))
            painter.drawLine(QPoint(side_x, mid_y), QPoint(side_x, lower.center().y()))
            lower_end = QPoint(lower.left() - 2, lower.center().y())
            painter.drawLine(QPoint(side_x, lower.center().y()), lower_end)
            self._draw_arrow_head(painter, lower_end, "right")

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor("#526070"), 2)
        painter.setPen(pen)

        for index in range(len(SERIAL_STEPS) - 1):
            src = self._nodes[SERIAL_STEPS[index]].geometry()
            dst = self._nodes[SERIAL_STEPS[index + 1]].geometry()
            self._draw_serial_link(painter, src, dst)

        pack_rect = self._nodes[StepId.PACK].geometry()
        pre_rect = self._nodes[StepId.PRE_PUBLISH].geometry()
        pub_rect = self._nodes[StepId.PUBLISH].geometry()
        self._draw_parallel_fork(painter, pack_rect, pre_rect, pub_rect)

        painter.end()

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
