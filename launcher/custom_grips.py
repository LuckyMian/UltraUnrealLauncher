"""无边框窗口边缘缩放手柄。

移植并精简自 Wanderson M. Pimenta 的开源项目
Modern_GUI_PyDracula_PySide6_or_PyQt6（MIT License）。
"""

from __future__ import annotations

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QCursor, QMouseEvent
from PySide6.QtWidgets import QFrame, QHBoxLayout, QSizeGrip, QWidget


class CustomGrip(QWidget):
    """附着在无边框主窗口四边的透明拖拽缩放手柄。"""

    EDGE_THICKNESS = 6

    def __init__(self, parent: QWidget, position: Qt.Edge) -> None:
        super().__init__(parent)
        self.parent_window = parent
        self.position = position
        self._dragging = False
        self._drag_start_pos = None
        self._drag_start_geo: QRect | None = None

        self.setStyleSheet("background: transparent;")
        if position in (Qt.Edge.TopEdge, Qt.Edge.BottomEdge):
            self.setCursor(QCursor(Qt.CursorShape.SizeVerCursor))
            self.setFixedHeight(self.EDGE_THICKNESS)
            layout = QHBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)
            self.left_corner = QSizeGrip(self)
            self.left_corner.setFixedSize(12, self.EDGE_THICKNESS)
            self.left_corner.setStyleSheet("background: transparent;")
            self.bar = QFrame(self)
            self.bar.setStyleSheet("background: transparent;")
            self.right_corner = QSizeGrip(self)
            self.right_corner.setFixedSize(12, self.EDGE_THICKNESS)
            self.right_corner.setStyleSheet("background: transparent;")
            layout.addWidget(self.left_corner)
            layout.addWidget(self.bar, 1)
            layout.addWidget(self.right_corner)
        else:
            self.setCursor(QCursor(Qt.CursorShape.SizeHorCursor))
            self.setFixedWidth(self.EDGE_THICKNESS)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self.parent_window.isMaximized():
            self._dragging = True
            self._drag_start_pos = event.globalPosition().toPoint()
            self._drag_start_geo = QRect(self.parent_window.geometry())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._dragging or self._drag_start_pos is None or self._drag_start_geo is None:
            super().mouseMoveEvent(event)
            return
        delta = event.globalPosition().toPoint() - self._drag_start_pos
        geo = QRect(self._drag_start_geo)
        min_w = self.parent_window.minimumWidth()
        min_h = self.parent_window.minimumHeight()

        if self.position == Qt.Edge.LeftEdge:
            new_left = geo.left() + delta.x()
            if geo.right() - new_left + 1 >= min_w:
                geo.setLeft(new_left)
        elif self.position == Qt.Edge.RightEdge:
            new_width = max(min_w, geo.width() + delta.x())
            geo.setWidth(new_width)
        elif self.position == Qt.Edge.TopEdge:
            new_top = geo.top() + delta.y()
            if geo.bottom() - new_top + 1 >= min_h:
                geo.setTop(new_top)
        elif self.position == Qt.Edge.BottomEdge:
            new_height = max(min_h, geo.height() + delta.y())
            geo.setHeight(new_height)

        self.parent_window.setGeometry(geo)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._dragging = False
        self._drag_start_pos = None
        self._drag_start_geo = None
        super().mouseReleaseEvent(event)
