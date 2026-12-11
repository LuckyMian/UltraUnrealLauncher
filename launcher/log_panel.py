"""主窗口共享的 Unity 风格逐行可选日志终端与三色文本日志控件。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re
import time

from PySide6.QtCore import (
    QAbstractListModel,
    QModelIndex,
    QRect,
    QSize,
    QSortFilterProxyModel,
    QTimer,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QKeyEvent,
    QKeySequence,
    QPainter,
    QPen,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

LOG_COLORS = {"ERROR": "#ff5c5c", "WARNING": "#f5c542", "LOG": "#f0f4f8"}

LOG_COLOR_PRESETS: dict[str, dict[str, str]] = {
    "classic": {"LOG": "#f0f4f8", "WARNING": "#f5c542", "ERROR": "#ff5c5c"},
    "soft": {"LOG": "#dce3ec", "WARNING": "#e7b96b", "ERROR": "#e87a7a"},
    "neon": {"LOG": "#ffffff", "WARNING": "#ffd60a", "ERROR": "#ff3b6b"},
}

_LEVEL_BADGES = {
    "LOG": ("普通", "INFO"),
    "WARNING": ("警告", "WARN"),
    "ERROR": ("报错", "ERR"),
}

_PREFIX_LINE_RE = re.compile(r"^\[([^\[\]\r\n]+)\]\s*(.*)$")
_ZERO_COUNT_RE = re.compile(r"\s*0\s+(?:error\(s\)|errors?|warning\(s\)|warnings?)\s*", re.IGNORECASE)
_ERROR_LINE_RE = re.compile(
    r"(?:\[ERROR\]|\bERR_|\bTraceback\b|\bException:|\berror\s+C\d+\b|\berror\s+LNK\d+\b|\bError:|\bLog[^:]*:\s*Error:)",
    re.IGNORECASE,
)
_WARNING_LINE_RE = re.compile(
    r"(?:\[WARN(?:ING)?\]|\bwarning\s+C\d+\b|\bWarning:|\bLog[^:]*:\s*Warning:)",
    re.IGNORECASE,
)


def detect_log_level(line: str, explicit_level: str | None = None) -> str:
    explicit = str(explicit_level or "").strip().upper()
    if explicit in {"ERROR", "CRITICAL", "FATAL"}:
        return "ERROR"
    if explicit in {"WARN", "WARNING"}:
        return "WARNING"
    if explicit in {"INFO", "DEBUG", "LOG"}:
        return "LOG"
    text = str(line or "")
    if _ZERO_COUNT_RE.fullmatch(text):
        return "LOG"
    if _ERROR_LINE_RE.search(text):
        return "ERROR"
    if _WARNING_LINE_RE.search(text):
        return "WARNING"
    return "LOG"


def _extract_source_and_message(line: str, explicit_source: str = "") -> tuple[str, str]:
    cleaned_source = str(explicit_source or "").strip()
    if cleaned_source:
        return cleaned_source, line
    matched = _PREFIX_LINE_RE.match(line)
    if matched:
        return matched.group(1).strip() or "系统", matched.group(2)
    return "系统", line


class ColorLogView(QPlainTextEdit):
    """向后兼容的纯文本三色日志控件，供独立编译/VCS弹窗复用。"""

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


@dataclass(frozen=True)
class LogEntry:
    timestamp: str
    level: str
    source: str
    message: str

    def full_text(self) -> str:
        return f"[{self.timestamp}] [{self.level}] [{self.source}] {self.message}"


class LogEntryModel(QAbstractListModel):
    """存储逐条结构化日志并维护级别计数与已出现的前缀列表。"""

    MAX_ENTRIES = 10000
    TRIM_BATCH = 500
    ENTRY_ROLE = Qt.ItemDataRole.UserRole + 1

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._entries: list[LogEntry] = []
        self._prefixes: list[str] = []
        self._prefix_counts: dict[str, int] = {}
        self.error_count = 0
        self.warning_count = 0
        self.log_count = 0

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._entries)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._entries):
            return None
        entry = self._entries[row]
        if role == Qt.ItemDataRole.DisplayRole:
            return entry.full_text()
        if role == self.ENTRY_ROLE:
            return entry
        return None

    def append_entries(self, new_entries: list[LogEntry]) -> bool:
        if not new_entries:
            return False
        if len(new_entries) > self.MAX_ENTRIES:
            new_entries = new_entries[-self.MAX_ENTRIES :]

        overflow = len(self._entries) + len(new_entries) - self.MAX_ENTRIES
        prefixes_changed = False
        if overflow > 0 and self._entries:
            # 按批次裁剪头部旧日志，避免满容后每新增 1 条就触发代理模型全量索引搬移。
            remove_count = min(len(self._entries), max(overflow, self.TRIM_BATCH))
            self.beginRemoveRows(QModelIndex(), 0, remove_count - 1)
            removed = self._entries[:remove_count]
            del self._entries[:remove_count]
            removed_zero_prefixes = False
            for item in removed:
                if item.level == "ERROR":
                    self.error_count = max(0, self.error_count - 1)
                elif item.level == "WARNING":
                    self.warning_count = max(0, self.warning_count - 1)
                else:
                    self.log_count = max(0, self.log_count - 1)
                remaining = self._prefix_counts.get(item.source, 0) - 1
                if remaining <= 0:
                    self._prefix_counts.pop(item.source, None)
                    removed_zero_prefixes = True
                else:
                    self._prefix_counts[item.source] = remaining
            self.endRemoveRows()
            if removed_zero_prefixes:
                self._prefixes = [p for p in self._prefixes if p in self._prefix_counts]
                prefixes_changed = True

        start = len(self._entries)
        end = start + len(new_entries) - 1
        self.beginInsertRows(QModelIndex(), start, end)
        for entry in new_entries:
            self._entries.append(entry)
            if entry.level == "ERROR":
                self.error_count += 1
            elif entry.level == "WARNING":
                self.warning_count += 1
            else:
                self.log_count += 1
            prev_count = self._prefix_counts.get(entry.source, 0)
            self._prefix_counts[entry.source] = prev_count + 1
            if prev_count == 0:
                self._prefixes.append(entry.source)
                prefixes_changed = True
        self.endInsertRows()
        return prefixes_changed

    def clear(self) -> None:
        if not self._entries and not self._prefixes:
            return
        self.beginResetModel()
        self._entries.clear()
        self._prefixes.clear()
        self._prefix_counts.clear()
        self.error_count = 0
        self.warning_count = 0
        self.log_count = 0
        self.endResetModel()

    def prefixes(self) -> list[str]:
        return list(self._prefixes)

    def entries(self) -> list[LogEntry]:
        return list(self._entries)


class LogFilterProxyModel(QSortFilterProxyModel):
    """按级别开关、前缀只看/屏蔽以及关键词对日志行进行实时过滤。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._enabled_levels: set[str] = {"LOG", "WARNING", "ERROR"}
        self._only_prefix: str | None = None
        self._muted_prefixes: set[str] = set()
        self._search_text: str = ""

    @property
    def enabled_levels(self) -> set[str]:
        return set(self._enabled_levels)

    @property
    def only_prefix(self) -> str | None:
        return self._only_prefix

    @property
    def muted_prefixes(self) -> set[str]:
        return set(self._muted_prefixes)

    @property
    def search_text(self) -> str:
        return self._search_text

    def has_active_filter(self) -> bool:
        return (
            len(self._enabled_levels) < 3
            or self._only_prefix is not None
            or bool(self._muted_prefixes)
            or bool(self._search_text)
        )

    def set_level_enabled(self, level: str, enabled: bool) -> None:
        lvl = level.upper()
        if enabled:
            self._enabled_levels.add(lvl)
        else:
            self._enabled_levels.discard(lvl)
        self.invalidateFilter()

    def set_only_prefix(self, prefix: str | None) -> None:
        cleaned = str(prefix or "").strip() or None
        self._only_prefix = cleaned
        if cleaned:
            self._muted_prefixes.discard(cleaned)
        self.invalidateFilter()

    def set_prefix_muted(self, prefix: str, muted: bool) -> None:
        cleaned = str(prefix or "").strip()
        if not cleaned:
            return
        if muted:
            if self._only_prefix == cleaned:
                self._only_prefix = None
            self._muted_prefixes.add(cleaned)
        else:
            self._muted_prefixes.discard(cleaned)
        self.invalidateFilter()

    def set_search_text(self, text: str) -> None:
        self._search_text = str(text or "").strip().lower()
        self.invalidateFilter()

    def reset_filters(self) -> None:
        self._enabled_levels = {"LOG", "WARNING", "ERROR"}
        self._only_prefix = None
        self._muted_prefixes.clear()
        self._search_text = ""
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        if not self.has_active_filter():
            return True
        model = self.sourceModel()
        if model is None:
            return True
        entry = model.index(source_row, 0, source_parent).data(LogEntryModel.ENTRY_ROLE)
        if not isinstance(entry, LogEntry):
            return True
        if entry.level not in self._enabled_levels:
            return False
        if self._only_prefix is not None and entry.source != self._only_prefix:
            return False
        if entry.source in self._muted_prefixes:
            return False
        if self._search_text:
            haystack = f"{entry.timestamp} {entry.level} {entry.source} {entry.message}".lower()
            if self._search_text not in haystack:
                return False
        return True


class LogEntryDelegate(QStyledItemDelegate):
    """绘制 Unity Console 风格的固定单行日志（色条、级别胶囊、时间、前缀标签、单行省略正文）。"""

    _PAD_X = 8
    _PAD_Y = 4
    _GAP = 6
    _BADGE_W = 38
    _MAX_PAINT_CHARS = 512

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._colors = dict(LOG_COLORS)
        self._row_tint = True
        self._mono_font = QFont("Consolas", 10)
        self._mono_font.setPixelSize(12)
        self._badge_font = QFont("Consolas", 9, QFont.Weight.Bold)
        self._badge_font.setPixelSize(11)
        self._mono_fm = QFontMetrics(self._mono_font)
        self._badge_fm = QFontMetrics(self._badge_font)
        self._time_w = self._mono_fm.horizontalAdvance("00:00:00") + 2
        self._line_h = max(20, self._mono_fm.height() + 2)
        self._row_height = self._line_h + self._PAD_Y * 2
        self._prefix_cache: dict[str, tuple[int, str]] = {}

    def set_colors(self, colors: dict[str, str], row_tint: bool = True) -> None:
        updated = dict(LOG_COLORS)
        for key in ("LOG", "WARNING", "ERROR"):
            if key in colors and colors[key]:
                updated[key] = str(colors[key])
        self._colors = updated
        self._row_tint = bool(row_tint)

    def _prefix_metrics(self, source: str) -> tuple[int, str]:
        cached = self._prefix_cache.get(source)
        if cached is not None:
            return cached
        prefix_text = f"[{source}]"
        prefix_w = min(140, self._badge_fm.horizontalAdvance(prefix_text) + 12)
        elided_prefix = self._badge_fm.elidedText(prefix_text, Qt.TextElideMode.ElideRight, max(16, prefix_w - 8))
        result = (prefix_w, elided_prefix)
        if len(self._prefix_cache) >= 512:
            self._prefix_cache.clear()
        self._prefix_cache[source] = result
        return result

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(max(200, option.rect.width()), self._row_height)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        entry = index.data(LogEntryModel.ENTRY_ROLE)
        if not isinstance(entry, LogEntry):
            super().paint(painter, option, index)
            return

        painter.save()
        rect = option.rect
        level_hex = self._colors.get(entry.level, LOG_COLORS["LOG"])
        level_color = QColor(level_hex)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)

        # 行背景（默认终端深底 + 可选警告/报错微弱条纹 + 选中态高亮）
        bg_color = QColor("#0f131a")
        if selected:
            bg_color = QColor(189, 147, 249, 58)
        elif self._row_tint and entry.level == "ERROR":
            bg_color = QColor(level_color.red(), level_color.green(), level_color.blue(), 22)
        elif self._row_tint and entry.level == "WARNING":
            bg_color = QColor(level_color.red(), level_color.green(), level_color.blue(), 16)
        painter.fillRect(rect, bg_color)

        # 左侧 3px 级别色条
        if selected or (self._row_tint and entry.level in {"ERROR", "WARNING"}):
            painter.fillRect(QRect(rect.left(), rect.top(), 3, rect.height()), level_color)

        # 底部分隔线
        painter.setPen(QPen(QColor("#1b2130"), 1))
        painter.drawLine(rect.left(), rect.bottom(), rect.right(), rect.bottom())

        badge_w = self._BADGE_W
        time_w = self._time_w
        prefix_w, elided_prefix = self._prefix_metrics(entry.source)
        x = rect.left() + self._PAD_X + 3
        top_y = rect.top() + max(0, (rect.height() - 18) // 2)

        # 级别胶囊徽标
        badge_rect = QRect(x, top_y, badge_w, 18)
        badge_bg = QColor(level_color.red(), level_color.green(), level_color.blue(), 36)
        badge_border = QColor(level_color.red(), level_color.green(), level_color.blue(), 110)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(badge_bg)
        painter.setPen(QPen(badge_border, 1))
        painter.drawRoundedRect(badge_rect, 3, 3)
        painter.setFont(self._badge_font)
        painter.setPen(level_color)
        painter.drawText(badge_rect, int(Qt.AlignmentFlag.AlignCenter), _LEVEL_BADGES[entry.level][1])
        x += badge_w + self._GAP

        # 时间戳
        time_rect = QRect(x, top_y, time_w, 18)
        painter.setFont(self._mono_font)
        painter.setPen(QColor("#7d889e"))
        painter.drawText(time_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), entry.timestamp)
        x += time_w + self._GAP

        # 来源前缀胶囊
        prefix_rect = QRect(x, top_y, prefix_w, 18)
        painter.setBrush(QColor("#1d2433"))
        painter.setPen(QPen(QColor("#2d364a"), 1))
        painter.drawRoundedRect(prefix_rect, 3, 3)
        painter.setFont(self._badge_font)
        painter.setPen(QColor("#b4c2dc"))
        painter.drawText(prefix_rect, int(Qt.AlignmentFlag.AlignCenter), elided_prefix)
        x += prefix_w + self._GAP

        # 日志正文（固定单行省略绘制；超长内容截断后再交由 DirectWrite 塑形，完整内容见下方详情区）
        msg_avail_w = max(40, rect.right() - x - self._PAD_X)
        msg_rect = QRect(x, rect.top() + self._PAD_Y, msg_avail_w, max(16, rect.height() - self._PAD_Y * 2))
        raw_msg = entry.message
        if len(raw_msg) > self._MAX_PAINT_CHARS:
            raw_msg = raw_msg[: self._MAX_PAINT_CHARS] + "…"
        if "\n" in raw_msg or "\r" in raw_msg or "\t" in raw_msg:
            raw_msg = raw_msg.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("\t", " ")
        elided_msg = self._mono_fm.elidedText(raw_msg, Qt.TextElideMode.ElideRight, msg_avail_w)
        painter.setFont(self._mono_font)
        painter.setPen(level_color)
        painter.drawText(
            msg_rect,
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextSingleLine),
            elided_msg,
        )
        painter.restore()


class UnityLogListView(QListView):
    """支持逐行选择、多选、右键菜单复制、前缀/级别过滤的 Unity 风格日志列表。"""

    _FLUSH_INTERVAL_MS = 33

    counts_changed = Signal(int, int)
    entries_changed = Signal()
    only_prefix_requested = Signal(str)
    mute_prefix_requested = Signal(str)
    selection_entry_changed = Signal(object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("unityLogList")
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        # 固定单行高度，避免 QListView 在追加或滚动时全量重算所有行的 sizeHint（O(N) -> O(1)）。
        self.setUniformItemSizes(True)
        self.setResizeMode(QListView.ResizeMode.Fixed)
        self.setWordWrap(False)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        self.entry_model = LogEntryModel(self)
        self.proxy_model = LogFilterProxyModel(self)
        self.proxy_model.setSourceModel(self.entry_model)
        self.setModel(self.proxy_model)

        self.delegate = LogEntryDelegate(self)
        self.setItemDelegate(self.delegate)

        self._pending_entries: list[LogEntry] = []
        self._last_flush_at: float = 0.0
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.timeout.connect(self.flush_pending)

        self.selectionModel().selectionChanged.connect(self._on_selection_changed)
        self.customContextMenuRequested.connect(self._show_context_menu)

    @property
    def error_count(self) -> int:
        if self._pending_entries:
            self.flush_pending()
        return self.entry_model.error_count

    @property
    def warning_count(self) -> int:
        if self._pending_entries:
            self.flush_pending()
        return self.entry_model.warning_count

    @property
    def log_count(self) -> int:
        if self._pending_entries:
            self.flush_pending()
        return self.entry_model.log_count

    def visible_count(self) -> int:
        if self._pending_entries:
            self.flush_pending()
        return self.proxy_model.rowCount()

    def total_count(self) -> int:
        if self._pending_entries:
            self.flush_pending()
        return self.entry_model.rowCount()

    def set_log_colors(self, colors: dict[str, str], row_tint: bool = True) -> None:
        self.delegate.set_colors(colors, row_tint=row_tint)
        self.viewport().update()

    def append_log(self, text: str, level: str | None = None, source: str = "") -> None:
        now_str = datetime.now().strftime("%H:%M:%S")
        lines = str(text).splitlines() or [""]
        for line in lines:
            src, msg = _extract_source_and_message(line, source)
            detected = detect_log_level(msg, level)
            self._pending_entries.append(LogEntry(timestamp=now_str, level=detected, source=src, message=msg))

        # 极端风暴保护：待刷队列本身不超过最大条数，防止内存膨胀。
        max_keep = self.entry_model.MAX_ENTRIES
        if len(self._pending_entries) > max_keep * 2:
            del self._pending_entries[:-max_keep]

        if not self._flush_timer.isActive():
            elapsed_ms = (time.monotonic() - self._last_flush_at) * 1000.0
            delay_ms = 0 if elapsed_ms >= self._FLUSH_INTERVAL_MS else max(1, int(self._FLUSH_INTERVAL_MS - elapsed_ms))
            self._flush_timer.start(delay_ms)

    def flush_pending(self) -> None:
        if self._flush_timer.isActive():
            self._flush_timer.stop()
        if not self._pending_entries:
            return
        batch = self._pending_entries
        self._pending_entries = []
        self._last_flush_at = time.monotonic()

        scroll_bar = self.verticalScrollBar()
        stick_to_bottom = scroll_bar.value() >= max(0, scroll_bar.maximum() - 8)

        self.entry_model.append_entries(batch)
        self.counts_changed.emit(self.entry_model.error_count, self.entry_model.warning_count)
        self.entries_changed.emit()

        if stick_to_bottom and self.proxy_model.rowCount() > 0:
            self.scrollToBottom()

    def clear_log(self) -> None:
        if self._flush_timer.isActive():
            self._flush_timer.stop()
        self._pending_entries.clear()
        self.entry_model.clear()
        self.counts_changed.emit(0, 0)
        self.entries_changed.emit()
        self.selection_entry_changed.emit(None)

    def selected_entries(self) -> list[LogEntry]:
        if self._pending_entries:
            self.flush_pending()
        indexes = sorted(self.selectionModel().selectedRows(), key=lambda idx: idx.row())
        result: list[LogEntry] = []
        for proxy_idx in indexes:
            entry = proxy_idx.data(LogEntryModel.ENTRY_ROLE)
            if isinstance(entry, LogEntry):
                result.append(entry)
        return result

    def copy_selected(self, full: bool = True) -> None:
        entries = self.selected_entries()
        if not entries:
            return
        text = "\n".join(entry.full_text() if full else entry.message for entry in entries)
        QApplication.clipboard().setText(text)

    def copy_all(self) -> None:
        if self._pending_entries:
            self.flush_pending()
        rows = self.proxy_model.rowCount()
        lines: list[str] = []
        for row in range(rows):
            entry = self.proxy_model.index(row, 0).data(LogEntryModel.ENTRY_ROLE)
            if isinstance(entry, LogEntry):
                lines.append(entry.full_text())
        QApplication.clipboard().setText("\n".join(lines))

    def toPlainText(self) -> str:
        if self._pending_entries:
            self.flush_pending()
        return "\n".join(entry.full_text() for entry in self.entry_model.entries())

    def _on_selection_changed(self, *_args) -> None:
        entries = self.selected_entries()
        current_idx = self.selectionModel().currentIndex()
        primary = current_idx.data(LogEntryModel.ENTRY_ROLE) if current_idx.isValid() else None
        if not isinstance(primary, LogEntry) or primary not in entries:
            primary = entries[0] if entries else None
        self.selection_entry_changed.emit(primary)

    def _show_context_menu(self, pos) -> None:
        proxy_idx = self.indexAt(pos)
        if proxy_idx.isValid():
            if not self.selectionModel().isSelected(proxy_idx):
                self.selectionModel().select(
                    proxy_idx,
                    self.selectionModel().SelectionFlag.ClearAndSelect | self.selectionModel().SelectionFlag.Rows,
                )
                self.selectionModel().setCurrentIndex(proxy_idx, self.selectionModel().SelectionFlag.NoUpdate)
        selected = self.selected_entries()
        if not selected:
            return

        target = selected[0]
        menu = QMenu(self)
        act_copy_full = menu.addAction("复制整条日志" if len(selected) == 1 else f"复制选中的 {len(selected)} 条日志")
        act_copy_msg = menu.addAction("仅复制日志正文")
        menu.addSeparator()
        act_only = menu.addAction(f"仅看 [{target.source}]")
        is_muted = target.source in self.proxy_model.muted_prefixes
        act_mute = menu.addAction(f"取消屏蔽 [{target.source}]" if is_muted else f"屏蔽 [{target.source}]")
        menu.addSeparator()
        act_clear = menu.addAction("清空日志")

        chosen = menu.exec(self.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen is act_copy_full:
            self.copy_selected(full=True)
        elif chosen is act_copy_msg:
            self.copy_selected(full=False)
        elif chosen is act_only:
            self.only_prefix_requested.emit(target.source)
        elif chosen is act_mute:
            self.mute_prefix_requested.emit(target.source)
        elif chosen is act_clear:
            self.clear_log()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy_selected(full=True)
            event.accept()
            return
        super().keyPressEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.viewport().update()


class LogCollapsedRail(QFrame):
    """放置在 QSplitter 外侧的独立竖向展开条，避免收起后占用分栏槽位产生空白死区。"""

    expand_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("logCollapsedRail")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(36)
        self._last_counts: tuple[int, int] | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 10, 2, 10)
        layout.setSpacing(8)
        layout.addStretch(1)

        self.expand_button = QToolButton(self)
        self.expand_button.setObjectName("logExpandRailBtn")
        self.expand_button.setText("展\n开\n日\n志")
        self.expand_button.setToolTip("展开日志终端")
        self.expand_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.expand_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.expand_button.clicked.connect(self.expand_requested.emit)
        layout.addWidget(self.expand_button)

        self.count_badge = QLabel("", self)
        self.count_badge.setObjectName("logRailBadge")
        self.count_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.count_badge.hide()
        layout.addWidget(self.count_badge)

        layout.addStretch(1)

    def update_counts(self, errors: int, warnings: int) -> None:
        counts = (errors, warnings)
        if counts == self._last_counts:
            return
        self._last_counts = counts
        if errors > 0 or warnings > 0:
            self.expand_button.setToolTip(f"展开日志终端（错误 {errors} · 警告 {warnings}）")
            self.count_badge.setText(f"E:{errors}\nW:{warnings}")
            self.count_badge.show()
        else:
            self.expand_button.setToolTip("展开日志终端")
            self.count_badge.clear()
            self.count_badge.hide()


class LogDrawerPanel(QFrame):
    """主窗口右侧可折叠、可筛选的 Unity 风格日志终端面板。"""

    visibility_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("logDrawerPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumWidth(280)
        self.setMaximumWidth(16777215)
        self._expanded = True
        self._log_colors = dict(LOG_COLORS)
        self._row_tint = True
        self._prefix_buttons: dict[str, QPushButton] = {}
        self._last_prefix_signature: tuple | None = None
        self._last_level_btn_styles: dict[str, tuple[bool, str]] = {}
        self._last_badge_text: str = ""
        self.expand_button: QToolButton | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        self.expanded = QWidget(self)
        expanded_layout = QVBoxLayout(self.expanded)
        expanded_layout.setContentsMargins(0, 0, 0, 0)
        expanded_layout.setSpacing(6)

        # 1. 顶部操作行
        header = QHBoxLayout()
        header.setSpacing(6)
        title = QLabel("日志终端")
        title.setObjectName("logPanelTitle")
        header.addWidget(title)
        self.badges = QLabel("错误 0 · 警告 0")
        header.addWidget(self.badges)
        header.addStretch()
        self.clear_button = QPushButton("清空")
        self.copy_button = QPushButton("复制")
        self.collapse_button = QPushButton("收起")
        self.clear_button.clicked.connect(self.clear_log)
        self.copy_button.clicked.connect(self.copy_all)
        self.collapse_button.clicked.connect(lambda: self.set_expanded(False))
        header.addWidget(self.clear_button)
        header.addWidget(self.copy_button)
        header.addWidget(self.collapse_button)
        expanded_layout.addLayout(header)

        # 2. 搜索 + 级别过滤开关行（普通 / 警告 / 报错）
        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self.search_input = QLineEdit(self.expanded)
        self.search_input.setPlaceholderText("搜索日志或前缀...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self.set_search_text)
        filter_row.addWidget(self.search_input, 1)

        self.btn_filter_log = self._create_level_button("LOG", "普通")
        self.btn_filter_warning = self._create_level_button("WARNING", "警告")
        self.btn_filter_error = self._create_level_button("ERROR", "报错")
        filter_row.addWidget(self.btn_filter_log)
        filter_row.addWidget(self.btn_filter_warning)
        filter_row.addWidget(self.btn_filter_error)
        expanded_layout.addLayout(filter_row)

        # 3. 动态前缀筛选 / 屏蔽标签条
        prefix_bar = QHBoxLayout()
        prefix_bar.setContentsMargins(0, 0, 0, 0)
        prefix_bar.setSpacing(4)
        self.prefix_scroll = QScrollArea(self.expanded)
        self.prefix_scroll.setObjectName("logPrefixScroll")
        self.prefix_scroll.setWidgetResizable(True)
        self.prefix_scroll.setFixedHeight(30)
        self.prefix_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.prefix_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.prefix_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        self.prefix_container = QWidget(self.prefix_scroll)
        self.prefix_container.setObjectName("logPrefixContainer")
        self.prefix_layout = QHBoxLayout(self.prefix_container)
        self.prefix_layout.setContentsMargins(0, 2, 0, 2)
        self.prefix_layout.setSpacing(4)
        self.prefix_layout.addStretch(1)
        self.prefix_scroll.setWidget(self.prefix_container)
        prefix_bar.addWidget(self.prefix_scroll, 1)

        self.reset_filters_button = QPushButton("重置", self.expanded)
        self.reset_filters_button.setObjectName("logPrefixChip")
        self.reset_filters_button.setToolTip("清除所有级别、前缀与关键词筛选")
        self.reset_filters_button.clicked.connect(self.reset_filters)
        self.reset_filters_button.hide()
        prefix_bar.addWidget(self.reset_filters_button)
        expanded_layout.addLayout(prefix_bar)

        # 4. Unity 风格上下分割区（逐行列表 + 底部选中详情）
        self.body_splitter = QSplitter(Qt.Orientation.Vertical, self.expanded)
        self.body_splitter.setChildrenCollapsible(False)
        self.body_splitter.setHandleWidth(4)

        self.view = UnityLogListView(self.body_splitter)
        self.view.counts_changed.connect(self._update_badges)
        self.view.entries_changed.connect(self._refresh_filter_ui)
        self.view.only_prefix_requested.connect(self.set_only_prefix)
        self.view.mute_prefix_requested.connect(self._toggle_mute_prefix)
        self.view.selection_entry_changed.connect(self._update_detail_panel)
        self.body_splitter.addWidget(self.view)

        self.detail_panel = QFrame(self.body_splitter)
        self.detail_panel.setObjectName("logDetailPanel")
        detail_layout = QVBoxLayout(self.detail_panel)
        detail_layout.setContentsMargins(8, 6, 8, 6)
        detail_layout.setSpacing(4)

        detail_head = QHBoxLayout()
        detail_head.setSpacing(6)
        self.detail_meta = QLabel("点击上方日志行查看详情（支持 Ctrl 多选 / 右键复制）", self.detail_panel)
        self.detail_meta.setObjectName("logDetailMeta")
        detail_head.addWidget(self.detail_meta, 1)

        self.detail_copy_btn = QPushButton("复制整条", self.detail_panel)
        self.detail_copy_btn.setEnabled(False)
        self.detail_copy_btn.clicked.connect(lambda: self.view.copy_selected(full=True))
        detail_head.addWidget(self.detail_copy_btn)
        detail_layout.addLayout(detail_head)

        self.detail_view = QPlainTextEdit(self.detail_panel)
        self.detail_view.setObjectName("logDetailView")
        self.detail_view.setReadOnly(True)
        self.detail_view.setMinimumHeight(48)
        detail_layout.addWidget(self.detail_view, 1)

        self.body_splitter.addWidget(self.detail_panel)
        self.body_splitter.setStretchFactor(0, 4)
        self.body_splitter.setStretchFactor(1, 1)
        self.body_splitter.setSizes([380, 105])
        expanded_layout.addWidget(self.body_splitter, 1)

        root.addWidget(self.expanded, 1)
        self._refresh_filter_ui()
        self.apply_log_colors(self._log_colors, row_tint=self._row_tint)

    def _create_level_button(self, level: str, label: str) -> QPushButton:
        btn = QPushButton(f"{label} 0", self.expanded)
        btn.setObjectName("logLevelBtn")
        btn.setCheckable(True)
        btn.setChecked(True)
        btn.setToolTip(f"点击开启或屏蔽「{label}」级别日志")
        btn.toggled.connect(lambda checked, lvl=level: self.set_level_filter(lvl, checked))
        return btn

    @property
    def error_count(self) -> int:
        return self.view.error_count

    @property
    def warning_count(self) -> int:
        return self.view.warning_count

    def _update_badges(self, errors: int, warnings: int) -> None:
        visible = self.view.visible_count()
        total = self.view.total_count()
        if visible != total:
            text = f"显示 {visible}/{total} · 错误 {errors} · 警告 {warnings}"
        else:
            text = f"错误 {errors} · 警告 {warnings}"
        if text != self._last_badge_text:
            self._last_badge_text = text
            self.badges.setText(text)

    def _refresh_level_buttons(self) -> None:
        counts = {
            "LOG": self.view.log_count,
            "WARNING": self.view.warning_count,
            "ERROR": self.view.error_count,
        }
        buttons = {
            "LOG": self.btn_filter_log,
            "WARNING": self.btn_filter_warning,
            "ERROR": self.btn_filter_error,
        }
        for level, btn in buttons.items():
            label = _LEVEL_BADGES[level][0]
            new_text = f"{label} {counts[level]}"
            if btn.text() != new_text:
                btn.setText(new_text)
            checked = level in self.view.proxy_model.enabled_levels
            if btn.isChecked() != checked:
                btn.blockSignals(True)
                btn.setChecked(checked)
                btn.blockSignals(False)
            color_hex = self._log_colors.get(level, LOG_COLORS[level])
            style_sig = (checked, color_hex)
            if self._last_level_btn_styles.get(level) == style_sig:
                continue
            self._last_level_btn_styles[level] = style_sig
            color = QColor(color_hex)
            if checked:
                bg = f"rgba({color.red()}, {color.green()}, {color.blue()}, 36)"
                btn.setStyleSheet(
                    f"QPushButton#logLevelBtn {{ color: {color_hex}; border: 1px solid {color_hex}; "
                    f"background-color: {bg}; font-weight: 600; padding: 3px 8px; border-radius: 5px; }}"
                )
            else:
                btn.setStyleSheet(
                    "QPushButton#logLevelBtn { color: #7d889e; border: 1px solid #3c4454; "
                    "background-color: transparent; padding: 3px 8px; border-radius: 5px; }"
                )

    def _rebuild_prefix_chips(self) -> None:
        proxy = self.view.proxy_model
        prefixes = tuple(self.view.entry_model.prefixes())
        only_prefix = proxy.only_prefix
        muted_prefixes = proxy.muted_prefixes
        has_active = proxy.has_active_filter()
        signature = (prefixes, only_prefix, frozenset(muted_prefixes), has_active)
        if signature == self._last_prefix_signature:
            return
        self._last_prefix_signature = signature

        while self.prefix_layout.count():
            item = self.prefix_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._prefix_buttons.clear()

        proxy = self.view.proxy_model
        only_prefix = proxy.only_prefix
        muted_prefixes = proxy.muted_prefixes

        all_btn = QPushButton("全部", self.prefix_container)
        all_btn.setObjectName("logPrefixChip")
        all_btn.setProperty("chipState", "only" if (only_prefix is None and not muted_prefixes) else "normal")
        all_btn.clicked.connect(lambda: self.set_only_prefix(None, clear_muted=True))
        self.prefix_layout.addWidget(all_btn)

        for prefix in self.view.entry_model.prefixes():
            btn = QPushButton(f"[{prefix}]", self.prefix_container)
            btn.setObjectName("logPrefixChip")
            if only_prefix == prefix:
                btn.setText(f"只看 [{prefix}]")
                btn.setProperty("chipState", "only")
            elif prefix in muted_prefixes:
                btn.setText(f"屏蔽 [{prefix}]")
                btn.setProperty("chipState", "muted")
            else:
                btn.setProperty("chipState", "normal")
            btn.setToolTip("点击切换：只看此前缀 → 屏蔽此前缀 → 恢复")
            btn.clicked.connect(lambda _checked=False, p=prefix: self._cycle_prefix_state(p))
            self._prefix_buttons[prefix] = btn
            self.prefix_layout.addWidget(btn)

        self.prefix_layout.addStretch(1)
        for btn in [all_btn, *self._prefix_buttons.values()]:
            btn.style().unpolish(btn)
            btn.style().polish(btn)

        self.reset_filters_button.setVisible(proxy.has_active_filter())

    def _cycle_prefix_state(self, prefix: str) -> None:
        proxy = self.view.proxy_model
        if proxy.only_prefix == prefix:
            proxy.set_only_prefix(None)
            proxy.set_prefix_muted(prefix, True)
        elif prefix in proxy.muted_prefixes:
            proxy.set_prefix_muted(prefix, False)
        else:
            proxy.set_only_prefix(prefix)
        self._refresh_filter_ui()

    def _toggle_mute_prefix(self, prefix: str) -> None:
        is_muted = prefix in self.view.proxy_model.muted_prefixes
        self.set_prefix_muted(prefix, not is_muted)

    def _refresh_filter_ui(self) -> None:
        self._refresh_level_buttons()
        self._rebuild_prefix_chips()
        self._update_badges(self.error_count, self.warning_count)

    def _update_detail_panel(self, entry: object) -> None:
        if not isinstance(entry, LogEntry):
            self.detail_meta.setText("点击上方日志行查看详情（支持 Ctrl 多选 / 右键复制）")
            self.detail_view.clear()
            self.detail_copy_btn.setEnabled(False)
            return

        selected_count = len(self.view.selected_entries())
        level_label = _LEVEL_BADGES.get(entry.level, ("普通", "INFO"))[0]
        extra = f" · 已选 {selected_count} 条" if selected_count > 1 else ""
        self.detail_meta.setText(f"[{level_label}] · {entry.timestamp} · [{entry.source}]{extra}")
        color_hex = self._log_colors.get(entry.level, LOG_COLORS["LOG"])
        self.detail_view.setStyleSheet(f"QPlainTextEdit#logDetailView {{ color: {color_hex}; }}")
        self.detail_view.setPlainText(entry.full_text())
        self.detail_copy_btn.setEnabled(True)

    def set_level_filter(self, level: str, enabled: bool) -> None:
        self.view.flush_pending()
        self.view.proxy_model.set_level_enabled(level, enabled)
        self._refresh_filter_ui()

    def set_only_prefix(self, prefix: str | None, clear_muted: bool = False) -> None:
        self.view.flush_pending()
        if clear_muted:
            for existing in list(self.view.proxy_model.muted_prefixes):
                self.view.proxy_model.set_prefix_muted(existing, False)
        self.view.proxy_model.set_only_prefix(prefix)
        self._refresh_filter_ui()

    def set_prefix_muted(self, prefix: str, muted: bool) -> None:
        self.view.flush_pending()
        self.view.proxy_model.set_prefix_muted(prefix, muted)
        self._refresh_filter_ui()

    def set_search_text(self, text: str) -> None:
        self.view.flush_pending()
        self.view.proxy_model.set_search_text(text)
        self._refresh_filter_ui()

    def reset_filters(self) -> None:
        self.view.flush_pending()
        if self.search_input.text():
            self.search_input.blockSignals(True)
            self.search_input.clear()
            self.search_input.blockSignals(False)
        self.view.proxy_model.reset_filters()
        self._refresh_filter_ui()

    def apply_log_colors(self, colors: dict[str, str], row_tint: bool = True) -> None:
        updated = dict(LOG_COLORS)
        for key in ("LOG", "WARNING", "ERROR"):
            if key in colors and colors[key]:
                updated[key] = str(colors[key])
        self._log_colors = updated
        self._row_tint = bool(row_tint)
        self.view.set_log_colors(updated, row_tint=self._row_tint)
        self._refresh_level_buttons()
        selected = self.view.selected_entries()
        if selected:
            self._update_detail_panel(selected[0])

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
        self.visibility_changed.emit(expanded)

    def is_expanded(self) -> bool:
        return bool(self._expanded)
