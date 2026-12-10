"""主窗口几何和右侧日志面板布局持久化测试。"""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication

from launcher.layout_state import WindowLayoutConfig, WindowLayoutManager
from launcher.window import LauncherWindow


APP = QApplication.instance() or QApplication([])


class _Screen:
    def __init__(self, geometry: QRect) -> None:
        self._geometry = geometry

    def availableGeometry(self) -> QRect:
        return self._geometry


class WindowLayoutTests(unittest.TestCase):
    def _paths(self, temporary: str) -> tuple[Path, Path]:
        root = Path(temporary)
        return root / "appearance.json", root / "window_layout.json"

    def _window(self, project_root: Path, layout_path: Path) -> LauncherWindow:
        return LauncherWindow(
            project_root,
            layout_manager=WindowLayoutManager(layout_path),
        )

    def test_default_config_and_invalid_json_fields_fall_back_safely(self):
        with TemporaryDirectory() as temporary:
            _appearance_path, layout_path = self._paths(temporary)
            manager = WindowLayoutManager(layout_path)
            self.assertEqual(manager.load(), WindowLayoutConfig())

            layout_path.parent.mkdir(parents=True, exist_ok=True)
            layout_path.write_text(
                json.dumps(
                    {
                        "width": "large",
                        "height": -10,
                        "x": "invalid",
                        "y": True,
                        "maximized": "yes",
                        "log_panel_expanded": 1,
                        "log_panel_width": 120,
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                manager.load(),
                WindowLayoutConfig(
                    height=480,
                    log_panel_width=280,
                ),
            )

            layout_path.write_text("{broken", encoding="utf-8")
            self.assertEqual(manager.load(), WindowLayoutConfig())

    def test_off_screen_window_position_is_discarded_and_size_is_clamped(self):
        with TemporaryDirectory() as temporary:
            manager = WindowLayoutManager(Path(temporary) / "window_layout.json")
            config = WindowLayoutConfig(width=2000, height=1200, x=5000, y=5000)
            resolved = manager.resolve_window_rect(
                config,
                screens=[_Screen(QRect(0, 0, 1280, 720))],
            )
            self.assertIsNone(resolved.x)
            self.assertIsNone(resolved.y)
            self.assertEqual(resolved.width, 1280)
            self.assertEqual(resolved.height, 720)

    def test_window_geometry_and_log_panel_width_round_trip(self):
        with TemporaryDirectory() as temporary:
            _appearance_path, layout_path = self._paths(temporary)
            project_root = Path(temporary) / "project"
            (project_root / "plugins").mkdir(parents=True)
            with patch.dict(os.environ, {"LOCALAPPDATA": temporary}, clear=False):
                window = self._window(project_root, layout_path)
                window.show()
                APP.processEvents()
                window.setGeometry(120, 140, 1100, 700)
                window.splitter.setSizes([window.splitter.width() - 420, 420])
                APP.processEvents()
                saved_width = window.splitter.sizes()[1]
                window.close()

                saved = WindowLayoutManager(layout_path).load()
                self.assertEqual(saved.width, 1100)
                self.assertEqual(saved.height, 700)
                self.assertGreaterEqual(saved_width, 280)
                self.assertEqual(saved.log_panel_width, saved_width)

                restored = self._window(project_root, layout_path)
                restored.show()
                APP.processEvents()
                self.addCleanup(restored.close)
                self.assertEqual(restored.width(), saved.width)
                self.assertEqual(restored.height(), saved.height)
                self.assertEqual(restored.splitter.sizes()[1], saved.log_panel_width)

    def test_collapsed_log_panel_state_round_trip_and_reexpand(self):
        with TemporaryDirectory() as temporary:
            layout_path = self._paths(temporary)[1]
            project_root = Path(temporary) / "project"
            (project_root / "plugins").mkdir(parents=True)
            with patch.dict(os.environ, {"LOCALAPPDATA": temporary}, clear=False):
                window = self._window(project_root, layout_path)
                window.show()
                APP.processEvents()
                window.splitter.setSizes([window.splitter.width() - 430, 430])
                APP.processEvents()
                saved_width = window.splitter.sizes()[1]
                window.set_log_panel_visible(False)
                APP.processEvents()
                window.close()

                saved = WindowLayoutManager(layout_path).load()
                self.assertFalse(saved.log_panel_expanded)
                self.assertEqual(saved.log_panel_width, saved_width)

                restored = self._window(project_root, layout_path)
                restored.show()
                APP.processEvents()
                self.addCleanup(restored.close)
                self.assertFalse(restored.is_log_panel_visible())
                restored.log_panel.expand_button.click()
                APP.processEvents()
                self.assertTrue(restored.is_log_panel_visible())
                self.assertEqual(restored.splitter.sizes()[1], saved_width)

    def test_maximized_state_preserves_normal_geometry(self):
        with TemporaryDirectory() as temporary:
            layout_path = self._paths(temporary)[1]
            project_root = Path(temporary) / "project"
            (project_root / "plugins").mkdir(parents=True)
            with patch.dict(os.environ, {"LOCALAPPDATA": temporary}, clear=False):
                window = self._window(project_root, layout_path)
                window.show()
                APP.processEvents()
                window.setGeometry(140, 160, 1040, 640)
                APP.processEvents()
                normal_geometry = window.geometry()
                window.showMaximized()
                APP.processEvents()
                self.assertTrue(window.isMaximized())
                window.close()

                saved = WindowLayoutManager(layout_path).load()
                self.assertTrue(saved.maximized)
                self.assertEqual(saved.width, normal_geometry.width())
                self.assertEqual(saved.height, normal_geometry.height())

                restored = self._window(project_root, layout_path)
                restored.show_with_saved_state()
                APP.processEvents()
                self.addCleanup(restored.close)
                self.assertTrue(restored.isMaximized())
                self.assertEqual(restored.normalGeometry().width(), saved.width)
                self.assertEqual(restored.normalGeometry().height(), saved.height)

    def test_collapsed_log_panel_has_no_dead_space_on_resize_or_maximize(self):
        with TemporaryDirectory() as temporary:
            layout_path = self._paths(temporary)[1]
            project_root = Path(temporary) / "project"
            (project_root / "plugins").mkdir(parents=True)
            with patch.dict(os.environ, {"LOCALAPPDATA": temporary}, clear=False):
                window = self._window(project_root, layout_path)
                self.addCleanup(window.close)
                window.resize(1400, 800)
                window.show()
                APP.processEvents()

                window.set_log_panel_visible(False)
                APP.processEvents()
                self.assertFalse(window.log_panel.isVisible())
                self.assertTrue(window.log_collapsed_rail.isVisible())
                self.assertEqual(window.pages.width(), window.splitter.width())
                self.assertGreaterEqual(
                    window.log_collapsed_rail.expand_button.width(),
                    window.log_collapsed_rail.expand_button.sizeHint().width(),
                )

                window.resize(1900, 900)
                APP.processEvents()
                self.assertFalse(window.log_panel.isVisible())
                self.assertTrue(window.log_collapsed_rail.isVisible())
                self.assertEqual(window.pages.width(), window.splitter.width())

                window.showMaximized()
                APP.processEvents()
                self.assertFalse(window.log_panel.isVisible())
                self.assertTrue(window.log_collapsed_rail.isVisible())
                self.assertEqual(window.pages.width(), window.splitter.width())

    def test_persist_layout_false_does_not_write_layout_file(self):
        with TemporaryDirectory() as temporary:
            layout_path = self._paths(temporary)[1]
            project_root = Path(temporary) / "project"
            (project_root / "plugins").mkdir(parents=True)
            with patch.dict(os.environ, {"LOCALAPPDATA": temporary}, clear=False):
                window = LauncherWindow(
                    project_root,
                    layout_manager=WindowLayoutManager(layout_path),
                    persist_layout=False,
                )
                window.show()
                APP.processEvents()
                window.close()
            self.assertFalse(layout_path.exists())


if __name__ == "__main__":
    unittest.main()
