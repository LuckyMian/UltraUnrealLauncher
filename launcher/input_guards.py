"""应用级输入保护工具：全局关闭数字输入框的鼠标滚轮改值并保留外层页面滚动。"""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QEvent, QObject
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QWidget

_GUARD_ATTR = "_uul_spinbox_wheel_guard"


def _find_enclosing_spinbox(watched: QObject) -> QAbstractSpinBox | None:
    if isinstance(watched, QAbstractSpinBox):
        return watched
    if isinstance(watched, QWidget):
        parent = watched.parentWidget()
        if isinstance(parent, QAbstractSpinBox):
            return parent
    return None


class SpinBoxWheelGuard(QObject):
    """拦截所有 QAbstractSpinBox 的鼠标滚轮事件，并将滚轮继续传递给外层滚动容器。"""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._forwarding = False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() != QEvent.Type.Wheel or self._forwarding:
            return False

        spinbox = _find_enclosing_spinbox(watched)
        if spinbox is None:
            return False

        self._forwarding = True
        try:
            event.ignore()
            parent = spinbox.parentWidget()
            while parent is not None:
                if not isinstance(parent, QAbstractSpinBox):
                    QCoreApplication.sendEvent(parent, event)
                    if event.isAccepted():
                        break
                if parent.isWindow():
                    break
                parent = parent.parentWidget()
        finally:
            self._forwarding = False
        return True


def install_spinbox_wheel_guard(app: QCoreApplication | None = None) -> SpinBoxWheelGuard | None:
    """向 QApplication 幂等安装数字输入框滚轮拦截器。"""
    target_app = app or QApplication.instance()
    if target_app is None:
        return None
    existing = getattr(target_app, _GUARD_ATTR, None)
    if isinstance(existing, SpinBoxWheelGuard):
        return existing
    guard = SpinBoxWheelGuard(target_app)
    target_app.installEventFilter(guard)
    setattr(target_app, _GUARD_ATTR, guard)
    return guard
