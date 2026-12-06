"""AutoPack 8+1 步流程图控件。"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QToolButton, QWidget

from .models import NodeStatus, STEP_LABELS, StepId


STATUS_COLORS = {
    NodeStatus.PENDING: ("#687386", "#1b2430"),
    NodeStatus.RUNNING: ("#4f9cff", "#162b46"),
    NodeStatus.SKIPPED: ("#53c7a5", "#173b35"),
    NodeStatus.SUCCESS: ("#69d38a", "#173a26"),
    NodeStatus.PAUSED: ("#e4ae52", "#48351a"),
    NodeStatus.FAILED: ("#ef6b73", "#481f28"),
}


class _NodeButton(QToolButton):
    clicked_step = Signal(int)

    def __init__(self, step: StepId, parent=None) -> None:
        super().__init__(parent)
        self.step = step
        self.setText(f"{step.value}. {STEP_LABELS[step]}")
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.setMinimumHeight(52)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(lambda: self.clicked_step.emit(int(self.step)))


class FlowchartWidget(QWidget):
    node_selected = Signal(int)
    step_selected = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(142)
        self.setMinimumWidth(500)
        self._states = {step: NodeStatus.PENDING for step in StepId}
        self._messages: dict[StepId, str] = {}
        self._nodes: dict[StepId, _NodeButton] = {}
        for step in StepId:
            node = _NodeButton(step, self)
            node.clicked_step.connect(self._select)
            self._nodes[step] = node
        self.node_states = self._states
        self.reset()
        self._layout_nodes()

    def reset(self) -> None:
        """将全部流程图节点重置为未开始的 PENDING 颜色与默认文案。"""
        for step in StepId:
            self.set_node_status(step, NodeStatus.PENDING, "")
        self.update()

    def _select(self, value: int) -> None:
        self.node_selected.emit(value)
        self.step_selected.emit(value)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout_nodes()

    def _layout_nodes(self) -> None:
        if not self._nodes:
            return
        width = max(self.width(), 500)
        columns = max(1, min(5, width // 190))
        node_width = max(145, (width - (columns - 1) * 24) // columns)
        row_height = 80
        for index, step in enumerate(StepId):
            row, column = divmod(index, columns)
            x = column * (node_width + 24)
            y = row * row_height + 8
            self._nodes[step].setGeometry(QRect(x, y, node_width, 52))
        rows = (len(StepId) + columns - 1) // columns
        self.setMinimumHeight(rows * row_height + 16)
        self.update()

    def set_node_status(self, step: StepId | int, status: NodeStatus | str, message: str = "", elapsed: float | None = None) -> None:
        step = StepId(int(step))
        status = NodeStatus(status)
        self._states[step] = status
        text = f"{step.value}. {STEP_LABELS[step]}"
        if elapsed is not None and status == NodeStatus.SUCCESS:
            text += f"  ✓ {elapsed:.1f}s"
        self._nodes[step].setText(text)
        self._messages[step] = message
        foreground, background = STATUS_COLORS[status]
        self._nodes[step].setStyleSheet(
            f"QToolButton {{ color: {foreground}; background: {background}; border: 1px solid {foreground}; border-radius: 7px; padding: 5px; text-align: center; }}"
            f"QToolButton:hover {{ background: {foreground}; color: #101820; }}"
        )
        self.update()

    update_status = set_node_status

    def set_statuses(self, statuses: dict[StepId | int, NodeStatus | str]) -> None:
        for step, status in statuses.items():
            self.set_node_status(step, status)

    def status(self, step: StepId | int) -> NodeStatus:
        return self._states[StepId(int(step))]

    def message(self, step: StepId | int) -> str:
        return self._messages.get(StepId(int(step)), "")

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width = max(self.width(), 500)
        columns = max(1, min(5, width // 190))
        node_width = max(145, (width - (columns - 1) * 24) // columns)
        pen = QPen(QColor("#526070"), 2)
        painter.setPen(pen)
        for index in range(len(StepId) - 1):
            current_row, current_column = divmod(index, columns)
            next_row, next_column = divmod(index + 1, columns)
            if current_row == next_row:
                x1 = current_column * (node_width + 24) + node_width
                y = current_row * 80 + 34
                x2 = x1 + 18
                painter.drawLine(QPoint(x1 + 2, y), QPoint(x2, y))
                painter.drawLine(QPoint(x2 - 5, y - 4), QPoint(x2, y))
                painter.drawLine(QPoint(x2 - 5, y + 4), QPoint(x2, y))
            else:
                x = current_column * (node_width + 24) + node_width // 2
                y1 = current_row * 80 + 58
                y2 = next_row * 80 + 2
                painter.drawLine(QPoint(x, y1), QPoint(x, y2))
                painter.drawLine(QPoint(x - 4, y2 - 5), QPoint(x, y2))
                painter.drawLine(QPoint(x + 4, y2 - 5), QPoint(x, y2))
        painter.end()

    def shutdown(self) -> None:
        for node in self._nodes.values():
            node.clicked_step.disconnect()
