"""AutoPack 流程图控件（支持步骤 7 后 8a/8b 并行分支展示）。"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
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

SERIAL_STEPS: tuple[StepId, ...] = (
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


class _NodeButton(QToolButton):
    clicked_step = Signal(int)

    def __init__(self, step: StepId, parent=None) -> None:
        super().__init__(parent)
        self.step = step
        self.setText(f"{step.display_code}. {STEP_LABELS[step]}")
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.setMinimumHeight(38)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(lambda: self.clicked_step.emit(int(self.step)))


class FlowchartWidget(QWidget):
    node_selected = Signal(int)
    step_selected = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(180)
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
        gap_x = 28
        columns = max(1, min(5, width // 190))
        node_width = max(145, (width - (columns - 1) * gap_x) // columns)
        serial_height = 52
        branch_height = 40
        branch_gap = 8
        row_step_y = 84

        # 槽位 0..7 放串行步骤，槽位 8 放 8a/8b 并行分支对
        for index, step in enumerate(SERIAL_STEPS):
            row, column = divmod(index, columns)
            x = column * (node_width + gap_x)
            y = row * row_step_y + 10
            self._nodes[step].setGeometry(QRect(x, y, node_width, serial_height))

        tail_row, tail_col = divmod(len(SERIAL_STEPS), columns)
        tail_x = tail_col * (node_width + gap_x)
        # 与同行串行节点垂直居中对齐（若在首列则从行顶开始）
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

    def set_node_status(self, step: StepId | int, status: NodeStatus | str, message: str = "", elapsed: float | None = None) -> None:
        step = StepId(int(step))
        status = NodeStatus(status)
        self._states[step] = status
        text = f"{step.display_code}. {STEP_LABELS[step]}"
        if elapsed is not None and status == NodeStatus.SUCCESS:
            text += f"  ✓ {elapsed:.1f}s"
        self._nodes[step].setText(text)
        self._messages[step] = message
        foreground, background = STATUS_COLORS[status]
        self._nodes[step].setStyleSheet(
            f"QToolButton {{ color: {foreground}; background: {background}; border: 1px solid {foreground}; border-radius: 7px; padding: 4px 6px; text-align: center; }}"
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
            # 同一行右侧分叉：从 src 右中点伸出主干后上下分叉，分别指向 8a 与 8b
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
            # 折行到下一行：从 src 下中点引到并行对左侧/上方分叉
            mid_y = (src.bottom() + upper.top()) // 2
            p1 = QPoint(src.center().x(), src.bottom() + 2)
            p2 = QPoint(src.center().x(), mid_y)
            upper_top = QPoint(upper.center().x(), upper.top() - 2)
            painter.drawLine(p1, p2)
            painter.drawLine(p2, QPoint(upper.center().x(), mid_y))
            painter.drawLine(QPoint(upper.center().x(), mid_y), upper_top)
            self._draw_arrow_head(painter, upper_top, "down")
            # 侧边分支连到 lower 左侧（或右侧）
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
            node.clicked_step.disconnect()
