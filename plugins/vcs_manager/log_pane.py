"""版本控制窗口右侧三色日志面板。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from launcher.log_panel import ColorLogView


class VcsLogPane(QWidget):
    def __init__(self, title_text: str = "版本控制日志", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("vcsLogPane")
        self.setMinimumWidth(260)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 0, 0, 0)
        layout.setSpacing(6)

        header = QHBoxLayout()
        self.title_label = QLabel(title_text)
        self.title_label.setObjectName("logPanelTitle")
        header.addWidget(self.title_label)

        self.badges = QLabel("错误 0 · 警告 0")
        header.addWidget(self.badges)
        header.addStretch()

        self.clear_button = QPushButton("清空")
        self.copy_button = QPushButton("复制")
        header.addWidget(self.clear_button)
        header.addWidget(self.copy_button)
        layout.addLayout(header)

        self.view = ColorLogView(self)
        self.view.counts_changed.connect(self._update_badges)
        layout.addWidget(self.view, 1)

        self.clear_button.clicked.connect(self.clear_log)
        self.copy_button.clicked.connect(self.copy_all)

    def _update_badges(self, errors: int, warnings: int) -> None:
        self.badges.setText(f"错误 {errors} · 警告 {warnings}")

    def append_log(self, text: str, level: str | None = None, source: str = "") -> None:
        self.view.append_log(text, level, source)

    def log_command(self, program: str, args: list[str]) -> None:
        shown = " ".join(f'"{a}"' if " " in a else a for a in [program, *args])
        self.append_log(f"> {shown}", "LOG")

    def log_info(self, text: str) -> None:
        self.append_log(text, "LOG")

    def log_warning(self, text: str) -> None:
        self.append_log(text, "WARNING")

    def log_error(self, text: str) -> None:
        self.append_log(text, "ERROR")

    def clear_log(self) -> None:
        self.view.clear_log()

    def copy_all(self) -> None:
        self.view.copy_all()
