"""全局数字输入框滚轮保护测试。"""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QDoubleSpinBox,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from launcher.input_guards import install_spinbox_wheel_guard
from launcher.layout_state import WindowLayoutManager
from launcher.theme import ThemeManager
from launcher.window import LauncherWindow


APP = QApplication.instance() or QApplication([])


def _wheel_event(widget: QWidget, angle_y: int) -> QWheelEvent:
    local_pos = QPointF(widget.rect().center())
    global_pos = QPointF(widget.mapToGlobal(widget.rect().center()))
    return QWheelEvent(
        local_pos,
        global_pos,
        QPoint(0, 0),
        QPoint(0, angle_y),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )


class SpinBoxWheelGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        install_spinbox_wheel_guard(APP)

    def test_install_is_idempotent(self) -> None:
        first = install_spinbox_wheel_guard(APP)
        second = install_spinbox_wheel_guard(APP)
        self.assertIsNotNone(first)
        self.assertIs(first, second)

    def test_wheel_does_not_change_spinbox_or_double_spinbox(self) -> None:
        host = QWidget()
        layout = QVBoxLayout(host)
        spin = QSpinBox(host)
        spin.setRange(0, 100)
        spin.setValue(42)
        double_spin = QDoubleSpinBox(host)
        double_spin.setRange(0.0, 100.0)
        double_spin.setValue(12.5)
        layout.addWidget(spin)
        layout.addWidget(double_spin)
        host.show()
        APP.processEvents()

        try:
            # 未聚焦状态
            APP.sendEvent(spin, _wheel_event(spin, 120))
            APP.sendEvent(spin.lineEdit(), _wheel_event(spin.lineEdit(), -120))
            APP.sendEvent(double_spin, _wheel_event(double_spin, 120))
            self.assertEqual(spin.value(), 42)
            self.assertAlmostEqual(double_spin.value(), 12.5)

            # 已聚焦状态
            spin.setFocus()
            APP.processEvents()
            APP.sendEvent(spin, _wheel_event(spin, 120))
            APP.sendEvent(spin.lineEdit(), _wheel_event(spin.lineEdit(), 120))
            self.assertEqual(spin.value(), 42)

            double_spin.setFocus()
            APP.processEvents()
            APP.sendEvent(double_spin, _wheel_event(double_spin, -120))
            self.assertAlmostEqual(double_spin.value(), 12.5)

            # 键盘上下键与按钮步进仍正常工作
            spin.setFocus()
            APP.processEvents()
            up_event = QKeyEvent(
                QKeyEvent.Type.KeyPress,
                Qt.Key.Key_Up,
                Qt.KeyboardModifier.NoModifier,
            )
            APP.sendEvent(spin, up_event)
            self.assertEqual(spin.value(), 43)
            spin.stepDown()
            self.assertEqual(spin.value(), 42)
        finally:
            host.close()

    def test_wheel_on_spinbox_forwards_to_parent_scroll_area(self) -> None:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.resize(320, 200)

        content = QWidget()
        content.setMinimumHeight(1200)
        layout = QVBoxLayout(content)
        spin = QSpinBox(content)
        spin.setRange(0, 100)
        spin.setValue(10)
        layout.addWidget(spin)
        layout.addStretch(1)
        scroll.setWidget(content)
        scroll.show()
        APP.processEvents()

        try:
            bar = scroll.verticalScrollBar()
            self.assertGreater(bar.maximum(), 0)
            self.assertEqual(bar.value(), 0)

            APP.sendEvent(spin, _wheel_event(spin, -120))
            APP.processEvents()
            self.assertEqual(spin.value(), 10)
            after_first = bar.value()
            self.assertGreater(after_first, 0)

            APP.sendEvent(spin.lineEdit(), _wheel_event(spin.lineEdit(), -120))
            APP.processEvents()
            self.assertEqual(spin.value(), 10)
            self.assertGreater(bar.value(), after_first)
        finally:
            scroll.close()

    def test_launcher_window_protects_loaded_plugin_spinboxes(self) -> None:
        project_root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as temporary:
            temp_root = Path(temporary)
            window = LauncherWindow(
                project_root,
                layout_manager=WindowLayoutManager(temp_root / "window_layout.json"),
                persist_layout=False,
                theme_manager=ThemeManager(temp_root / "appearance.json"),
            )
            try:
                spinboxes = window.findChildren(QSpinBox)
                self.assertTrue(spinboxes, "应至少包含已加载插件中的 QSpinBox")
                for spin in spinboxes:
                    before = spin.value()
                    APP.sendEvent(spin, _wheel_event(spin, 120))
                    APP.sendEvent(spin, _wheel_event(spin, -120))
                    self.assertEqual(spin.value(), before)
            finally:
                window.close()


if __name__ == "__main__":
    unittest.main()
