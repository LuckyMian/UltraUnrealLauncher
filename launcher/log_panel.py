"""主窗口共享的三色日志终端。"""

from __future__ import annotations

import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QToolButton, QVBoxLayout, QWidget

LOG_COLORS = {"ERROR": "#ff5c5c", "WARNING": "#f5c542", "LOG": "#f0f4f8"}

def detect_log_level(line: str, explicit_level: str | None = None) -> str:
    explicit = str(explicit_level or "").strip().upper()
    if explicit in {"ERROR", "CRITICAL", "FATAL"}:
        return "ERROR"
    if explicit in {"WARN", "WARNING"}:
        return "WARNING"
    if explicit in {"INFO", "DEBUG", "LOG"}:
        return "LOG"
    text = str(line or "")
    if re.fullmatch(r"\s*0\s+(?:error\(s\)|errors?|warning\(s\)|warnings?)\s*", text, re.IGNORECASE):
        return "LOG"
    if re.search(r"(?:\[ERROR\]|\bERR_|\bTraceback\b|\bException:|\berror\s+C\d+\b|\berror\s+LNK\d+\b|\bError:|\bLog[^:]*:\s*Error:)", text, re.IGNORECASE):
        return "ERROR"
    if re.search(r"(?:\[WARN(?:ING)?\]|\bwarning\s+C\d+\b|\bWarning:|\bLog[^:]*:\s*Warning:)", text, re.IGNORECASE):
        return "WARNING"
    return "LOG"

class ColorLogView(QPlainTextEdit):
    counts_changed = Signal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("cmdLogView")
        self.setReadOnly(True)
        self.setMaximumBlockCount(10000)
        self.error_count = 0
        self.warning_count = 0

    def append_log(self, text: str, level: str | None = None, source: str = "") -> None:
        lines = str(text).splitlines() or [""]
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        for line in lines:
            if self.document().characterCount() > 1:
                cursor.insertBlock()
            display = f"[{source}] {line}" if source else line
            detected = detect_log_level(line, level)
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(LOG_COLORS[detected]))
            cursor.insertText(display, fmt)
            if detected == "ERROR":
                self.error_count += 1
            elif detected == "WARNING":
                self.warning_count += 1
        self.setTextCursor(cursor)
        self.ensureCursorVisible()
        self.counts_changed.emit(self.error_count, self.warning_count)

    def clear_log(self) -> None:
        self.clear()
        self.error_count = 0
        self.warning_count = 0
        self.counts_changed.emit(0, 0)

    def copy_all(self) -> None:
        QApplication.clipboard().setText(self.toPlainText())

class LogDrawerPanel(QWidget):
    visibility_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("logDrawerPanel")
        self.setMinimumWidth(280)
        self._expanded = True
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)
        self.expanded = QWidget(self)
        expanded_layout = QVBoxLayout(self.expanded)
        expanded_layout.setContentsMargins(0, 0, 0, 0)
        header = QHBoxLayout()
        title = QLabel("日志终端")
        title.setObjectName("logPanelTitle")
        header.addWidget(title)
        self.badges = QLabel("错误 0 · 警告 0")
        header.addWidget(self.badges)
        header.addStretch()
        clear = QPushButton("清空")
        copy = QPushButton("复制")
        collapse = QPushButton("收起")
        clear.clicked.connect(self.clear_log)
        copy.clicked.connect(self.copy_all)
        collapse.clicked.connect(lambda: self.set_expanded(False))
        header.addWidget(clear)
        header.addWidget(copy)
        header.addWidget(collapse)
        expanded_layout.addLayout(header)
        self.view = ColorLogView()
        self.view.counts_changed.connect(self._update_badges)
        expanded_layout.addWidget(self.view, 1)
        root.addWidget(self.expanded, 1)
        self.expand_button = QToolButton(self)
        self.expand_button.setText("展开\n日志")
        self.expand_button.setToolTip("展开日志终端")
        self.expand_button.clicked.connect(lambda: self.set_expanded(True))
        self.expand_button.setMinimumWidth(34)
        self.expand_button.hide()
        root.addWidget(self.expand_button, 1, Qt.AlignmentFlag.AlignCenter)

    @property
    def error_count(self) -> int:
        return self.view.error_count

    @property
    def warning_count(self) -> int:
        return self.view.warning_count

    def _update_badges(self, errors: int, warnings: int) -> None:
        self.badges.setText(f"错误 {errors} · 警告 {warnings}")

    def append_log(self, text: str, level: str | None = None, source: str = "") -> None:
        self.view.append_log(text, level, source)

    def clear_log(self) -> None:
        self.view.clear_log()

    def copy_all(self) -> None:
        self.view.copy_all()

    def set_expanded(self, expanded: bool) -> None:
        expanded = bool(expanded)
        if self._expanded == expanded:
            return
        self._expanded = expanded
        self.expanded.setVisible(expanded)
        self.expand_button.setVisible(not expanded)
        if expanded:
            self.setMinimumWidth(280)
            self.setMaximumWidth(16777215)
        else:
            self.setMinimumWidth(44)
            self.setMaximumWidth(52)
        self.visibility_changed.emit(expanded)

    def is_expanded(self) -> bool:
        return self.expanded.isVisible()