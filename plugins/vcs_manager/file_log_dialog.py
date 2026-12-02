"""单文件 SVN 提交日志查看弹窗（svn log -v --xml）。"""

from __future__ import annotations

from pathlib import Path
import xml.etree.ElementTree as ET

from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .runner import CommandResult, CommandRunner
from .svn_client import SvnLogEntry, build_log_args, parse_svn_log_xml


class FileLogDialog(QDialog):
    def __init__(
        self,
        svn_exe: str,
        file_path: str,
        *,
        display_name: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.svn_exe = svn_exe
        self.file_path = file_path
        self.limit = 50
        self.entries: list[SvnLogEntry] = []
        self.runner = CommandRunner(self)

        title_name = display_name or Path(file_path).name
        self.setWindowTitle(f"提交日志 · {title_name}")
        self.resize(900, 580)
        self.setMinimumSize(640, 420)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)

        title = QLabel(f"SVN 提交日志：{title_name}")
        title.setObjectName("title")
        layout.addWidget(title)

        path_label = QLabel(file_path)
        path_label.setObjectName("description")
        path_label.setWordWrap(True)
        layout.addWidget(path_label)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["版本号", "作者", "时间（北京时间）", "提交说明"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(48)
        header.setToolTip("拖动列边界调整列宽，双击列边界按内容适配。")
        for col, width in enumerate((90, 130, 175, 440)):
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table, 1)

        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(160)
        self.details.setPlaceholderText("选择一条提交记录查看完整说明及关联变更路径。")
        layout.addWidget(self.details)

        bottom = QHBoxLayout()
        self.state_label = QLabel("正在加载提交日志…")
        self.state_label.setWordWrap(True)
        bottom.addWidget(self.state_label, 1)
        self.more_button = QPushButton("加载更多（+50）")
        self.refresh_button = QPushButton("刷新")
        self.close_button = QPushButton("关闭")
        bottom.addWidget(self.more_button)
        bottom.addWidget(self.refresh_button)
        bottom.addWidget(self.close_button)
        layout.addLayout(bottom)

        self.table.itemSelectionChanged.connect(self._show_selected)
        self.more_button.clicked.connect(self._load_more)
        self.refresh_button.clicked.connect(self.load_logs)
        self.close_button.clicked.connect(self.reject)

        self.load_logs()

    def _load_more(self) -> None:
        self.limit += 50
        self.load_logs()

    def load_logs(self) -> None:
        if self.runner.is_running():
            return
        self.more_button.setEnabled(False)
        self.refresh_button.setEnabled(False)
        self.state_label.setText(f"正在读取最近 {self.limit} 条提交日志…")
        args = build_log_args(self.file_path, limit=self.limit)
        self.runner.run(self.svn_exe, args, self._on_loaded, stream_output=False, timeout_ms=60000)

    def _on_loaded(self, result: CommandResult) -> None:
        self.more_button.setEnabled(True)
        self.refresh_button.setEnabled(True)
        if not result.ok:
            msg = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            self.state_label.setText(f"读取日志失败：{msg}")
            return
        try:
            self.entries = parse_svn_log_xml(result.stdout)
        except ET.ParseError as exc:
            self.state_label.setText(f"解析日志 XML 失败：{exc}")
            return
        self.table.setRowCount(len(self.entries))
        for row, item in enumerate(self.entries):
            first_line = (item.message.splitlines()[0] if item.message else "（无提交说明）").strip()
            for col, text in enumerate((f"r{item.revision}", item.author, item.date_beijing, first_line)):
                cell = QTableWidgetItem(text)
                cell.setToolTip(item.message if col == 3 else text)
                self.table.setItem(row, col, cell)
        self.state_label.setText(f"共加载 {len(self.entries)} 条提交记录。")
        if self.entries:
            self.table.selectRow(0)
        else:
            self.details.clear()

    def _show_selected(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self.entries)):
            self.details.clear()
            return
        entry = self.entries[row]
        lines = [
            f"版本：r{entry.revision}    作者：{entry.author}    时间：{entry.date_beijing}",
            "",
            entry.message or "（无提交说明）",
        ]
        if entry.changed_paths:
            lines.append("")
            lines.append("关联变更路径：")
            for action, path in entry.changed_paths:
                lines.append(f"  [{action}] {path}")
        self.details.setPlainText("\n".join(lines))

    def done(self, result: int) -> None:
        self.runner.shutdown()
        super().done(result)
