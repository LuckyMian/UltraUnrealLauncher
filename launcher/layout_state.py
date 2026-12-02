"""主窗口几何和共享日志面板布局的持久化。"""

from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path

from PySide6.QtCore import QIODevice, QRect, QSaveFile
from PySide6.QtGui import QGuiApplication


MIN_WINDOW_WIDTH = 860
MIN_WINDOW_HEIGHT = 480
MIN_LOG_PANEL_WIDTH = 280
MIN_CONTENT_WIDTH = 300


@dataclass
class WindowLayoutConfig:
    width: int = 1280
    height: int = 680
    x: int | None = None
    y: int | None = None
    maximized: bool = False
    log_panel_expanded: bool = True
    log_panel_width: int = 360

    def __post_init__(self) -> None:
        if type(self.width) is not int:
            self.width = 1280
        else:
            self.width = max(MIN_WINDOW_WIDTH, self.width)
        if type(self.height) is not int:
            self.height = 680
        else:
            self.height = max(MIN_WINDOW_HEIGHT, self.height)
        if self.x is not None and type(self.x) is not int:
            self.x = None
        if self.y is not None and type(self.y) is not int:
            self.y = None
        if type(self.maximized) is not bool:
            self.maximized = False
        if type(self.log_panel_expanded) is not bool:
            self.log_panel_expanded = True
        if type(self.log_panel_width) is not int:
            self.log_panel_width = 360
        else:
            self.log_panel_width = max(MIN_LOG_PANEL_WIDTH, self.log_panel_width)

    @classmethod
    def from_dict(cls, value: object) -> "WindowLayoutConfig":
        if not isinstance(value, dict):
            return cls()

        def read_int(name: str, default: int, minimum: int) -> int:
            candidate = value.get(name, default)
            if type(candidate) is not int:
                return default
            return max(minimum, candidate)

        def read_coordinate(name: str) -> int | None:
            candidate = value.get(name)
            if candidate is None:
                return None
            return candidate if type(candidate) is int else None

        maximized = value.get("maximized", False)
        if type(maximized) is not bool:
            maximized = False
        expanded = value.get("log_panel_expanded", True)
        if type(expanded) is not bool:
            expanded = True

        return cls(
            width=read_int("width", cls.width, MIN_WINDOW_WIDTH),
            height=read_int("height", cls.height, MIN_WINDOW_HEIGHT),
            x=read_coordinate("x"),
            y=read_coordinate("y"),
            maximized=maximized,
            log_panel_expanded=expanded,
            log_panel_width=read_int("log_panel_width", cls.log_panel_width, MIN_LOG_PANEL_WIDTH),
        )


class WindowLayoutManager:
    """读写窗口布局，并在显示器配置变化后修正窗口几何。"""

    def __init__(self, storage: str | Path | None = None) -> None:
        if storage is None:
            local_app_data = os.environ.get("LOCALAPPDATA")
            base = Path(local_app_data) if local_app_data else Path.home() / "AppData/Local"
            storage = base / "UltraUnrealLauncher" / "window_layout.json"
        self.storage = Path(storage)

    def load(self) -> WindowLayoutConfig:
        try:
            value = json.loads(self.storage.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return WindowLayoutConfig()
        return WindowLayoutConfig.from_dict(value)

    def save(self, config: WindowLayoutConfig) -> None:
        normalized = WindowLayoutConfig.from_dict(asdict(config))
        self.storage.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(asdict(normalized), ensure_ascii=False, indent=2).encode("utf-8")
        target = QSaveFile(str(self.storage))
        if not target.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(target.errorString())
        if target.write(payload) != len(payload):
            target.cancelWriting()
            raise OSError(target.errorString())
        if not target.commit():
            raise OSError(target.errorString())

    def resolve_window_rect(
        self,
        config: WindowLayoutConfig,
        screens: object | None = None,
    ) -> WindowLayoutConfig:
        """将保存的窗口几何限制在当前屏幕可用区域内。"""
        normalized = WindowLayoutConfig.from_dict(asdict(config))
        screen_list = self._screen_list(screens)
        geometries = self._available_geometries(screen_list)
        if not geometries:
            return normalized

        primary_geometry = geometries[0]
        if screens is None:
            application = QGuiApplication.instance()
            primary_screen = application.primaryScreen() if application is not None else None
            if primary_screen is not None:
                primary_geometry = primary_screen.availableGeometry()

        if normalized.x is None or normalized.y is None:
            return replace(
                normalized,
                x=None,
                y=None,
                width=min(normalized.width, primary_geometry.width()),
                height=min(normalized.height, primary_geometry.height()),
            )

        top_region = QRect(
            normalized.x,
            normalized.y,
            min(normalized.width, 120),
            min(normalized.height, 40),
        )
        target_geometry = next(
            (geometry for geometry in geometries if geometry.intersects(top_region)),
            None,
        )
        if target_geometry is None:
            return replace(
                normalized,
                x=None,
                y=None,
                width=min(normalized.width, primary_geometry.width()),
                height=min(normalized.height, primary_geometry.height()),
            )

        width = min(normalized.width, target_geometry.width())
        height = min(normalized.height, target_geometry.height())
        x = min(max(normalized.x, target_geometry.left()), target_geometry.right() - width + 1)
        y = min(max(normalized.y, target_geometry.top()), target_geometry.bottom() - height + 1)
        return replace(normalized, x=x, y=y, width=width, height=height)

    @staticmethod
    def clamp_log_panel_width(width: int, splitter_width: int) -> int:
        try:
            requested_width = int(width)
        except (TypeError, ValueError):
            requested_width = MIN_LOG_PANEL_WIDTH
        try:
            available_width = int(splitter_width)
        except (TypeError, ValueError):
            available_width = 0

        requested_width = max(MIN_LOG_PANEL_WIDTH, requested_width)
        if available_width <= 0 or available_width < MIN_LOG_PANEL_WIDTH + MIN_CONTENT_WIDTH:
            return requested_width
        return min(requested_width, available_width - MIN_CONTENT_WIDTH)

    @staticmethod
    def _screen_list(screens: object | None) -> list[object]:
        if screens is not None:
            try:
                return list(screens)
            except TypeError:
                return []
        application = QGuiApplication.instance()
        return application.screens() if application is not None else []

    @staticmethod
    def _available_geometries(screens: list[object]) -> list[QRect]:
        geometries: list[QRect] = []
        for screen in screens:
            try:
                geometry = screen.availableGeometry()
            except (AttributeError, RuntimeError):
                continue
            if isinstance(geometry, QRect) and not geometry.isEmpty():
                geometries.append(geometry)
        return geometries
