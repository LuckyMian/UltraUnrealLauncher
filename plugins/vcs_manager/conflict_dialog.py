"""SVN 冲突解决窗口：支持右键使用远端/使用本地/查看提交日志/导出文件。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import shutil
import subprocess
import sys

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .file_log_dialog import FileLogDialog
from .runner import CommandResult, CommandRunner
from .svn_client import SvnStatusEntry, build_cat_head_args, prepare_resolve_command


@dataclass
class ConflictItem:
    repo_label: str
    wc_root: str
    entry: SvnStatusEntry
    resolved_text: str = "待解决"


class ConflictResolveDialog(QDialog):
    conflicts_changed = Signal()

    def __init__(
        self,
        svn_exe: str,
        items: list[ConflictItem],
        *,
        show_repo_column: bool = False,
        log_callback=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.svn_exe = svn_exe
        self.items = list(items)
        self.show_repo_column = show_repo_column
        self.log_callback = log_callback
        self.runner = CommandRunner(self)
        self.runner.output_line.connect(self._forward_log)
        self._pending_indices: list[int] = []
        self._pending_label = ""
        self._export_target = ""

        self.setWindowTitle("SVN 冲突解决")
        self.resize(1040, 580)
        self.setMinimumSize(760, 420)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)

        title = QLabel(f"检测到 {len(self.items)} 个冲突文件")
        title.setObjectName("title")
        layout.addWidget(title)

        hint = QLabel(
            "右键任意冲突文件（支持 Ctrl / Shift 多选）可选择使用远端版本、使用本地版本、查看该文件提交日志（Log）或导出文件。"
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        headers = (
            ["所属仓库/插件", "文件名", "相对路径", "冲突类型", "解决状态"]
            if self.show_repo_column
            else ["文件名", "相对路径", "冲突类型", "解决状态"]
        )
        self.table = QTableWidget(len(self.items), len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(48)
        header.setToolTip("拖动列边界调整列宽，双击列边界按内容适配。")
        widths = (160, 200, 360, 120, 140) if self.show_repo_column else (220, 440, 130, 150)
        for col, width in enumerate(widths):
            self.table.setColumnWidth(col, width)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._open_context_menu)
        layout.addWidget(self.table, 1)

        bottom = QHBoxLayout()
        self.theirs_btn = QPushButton("选中项使用远端版本")
        self.mine_btn = QPushButton("选中项使用本地版本")
        self.log_btn = QPushButton("查看提交日志…")
        self.export_btn = QPushButton("导出文件…")
        self.close_btn = QPushButton("关闭")
        bottom.addWidget(self.theirs_btn)
        bottom.addWidget(self.mine_btn)
        bottom.addWidget(self.log_btn)
        bottom.addWidget(self.export_btn)
        bottom.addStretch()
        bottom.addWidget(self.close_btn)
        layout.addLayout(bottom)

        self.state_label = QLabel("请右键文件或使用下方按钮解决冲突。")
        self.state_label.setWordWrap(True)
        layout.addWidget(self.state_label)

        self.theirs_btn.clicked.connect(lambda: self._resolve_selected("theirs-full", "已解决（使用远端）"))
        self.mine_btn.clicked.connect(lambda: self._resolve_selected("mine-full", "已解决（使用本地）"))
        self.log_btn.clicked.connect(self._open_file_log)
        self.export_btn.clicked.connect(self._export_local_file)
        self.close_btn.clicked.connect(self.accept)

        self._render_rows()

    def _forward_log(self, text: str, level: str = "LOG") -> None:
        if callable(self.log_callback):
            self.log_callback(text, level)

    def _render_rows(self) -> None:
        self.table.setRowCount(len(self.items))
        for row, item in enumerate(self.items):
            name = Path(item.entry.full_path).name
            values = (
                [item.repo_label, name, item.entry.path, item.entry.conflict_label, item.resolved_text]
                if self.show_repo_column
                else [name, item.entry.path, item.entry.conflict_label, item.resolved_text]
            )
            for col, text in enumerate(values):
                cell = QTableWidgetItem(text)
                cell.setToolTip(item.entry.full_path if col in (1, 2) else text)
                self.table.setItem(row, col, cell)

    def _selected_rows(self) -> list[int]:
        rows = sorted({index.row() for index in self.table.selectionModel().selectedRows()})
        return [r for r in rows if 0 <= r < len(self.items)]

    def create_context_menu(self, position) -> QMenu | None:
        item = self.table.itemAt(position)
        if item is None:
            return None
        if item.row() not in self._selected_rows():
            self.table.selectRow(item.row())
        rows = self._selected_rows()
        if not rows:
            return None
        idle = not self.runner.is_running()
        single = len(rows) == 1

        menu = QMenu(self)
        act_theirs = menu.addAction("使用远端版本（Theirs）")
        act_theirs.setEnabled(idle)
        act_theirs.triggered.connect(lambda: self._resolve_selected("theirs-full", "已解决（使用远端）"))

        act_mine = menu.addAction("使用本地版本（Mine）")
        act_mine.setEnabled(idle)
        act_mine.triggered.connect(lambda: self._resolve_selected("mine-full", "已解决（使用本地）"))

        menu.addSeparator()

        act_log = menu.addAction("查看提交日志（Log）…")
        act_log.setEnabled(idle and single)
        act_log.triggered.connect(self._open_file_log)

        act_export_local = menu.addAction("导出文件（本地版本）…")
        act_export_local.setEnabled(idle and single)
        act_export_local.triggered.connect(self._export_local_file)

        act_export_head = menu.addAction("导出文件（远端 HEAD 版本）…")
        act_export_head.setEnabled(idle and single)
        act_export_head.triggered.connect(self._export_remote_file)

        menu.addSeparator()

        act_locate = menu.addAction("在资源管理器中定位")
        act_locate.setEnabled(single)
        act_locate.triggered.connect(self._reveal_in_explorer)

        act_working = menu.addAction("标记为已解决（使用当前工作文件）")
        act_working.setEnabled(idle)
        act_working.triggered.connect(lambda: self._resolve_selected("working", "已解决（当前工作文件）"))
        return menu

    def _open_context_menu(self, position) -> None:
        menu = self.create_context_menu(position)
        if menu is not None:
            menu.exec(self.table.viewport().mapToGlobal(position))
            menu.deleteLater()

    def _set_busy(self, busy: bool) -> None:
        for btn in (self.theirs_btn, self.mine_btn, self.log_btn, self.export_btn):
            btn.setEnabled(not busy)

    def _resolve_selected(self, accept_mode: str, status_label: str) -> None:
        if self.runner.is_running():
            return
        rows = self._selected_rows()
        if not rows:
            QMessageBox.information(self, "提示", "请先选择一个或多个冲突文件。")
            return
        files = [self.items[r].entry.full_path for r in rows]
        args, cleanup_paths = prepare_resolve_command(files, accept_mode)
        self._pending_indices = rows
        self._pending_label = status_label
        self._set_busy(True)
        self.state_label.setText(f"正在解决 {len(rows)} 个冲突文件（{accept_mode}）…")
        if cleanup_paths:
            self._forward_log(f"待解决冲突共 {len(files)} 项，使用目标清单文件执行 svn resolve。", "LOG")
        self._forward_log(f"> {self.svn_exe} {' '.join(args)}", "LOG")
        self.runner.run(
            self.svn_exe,
            args,
            self._on_resolve_finished,
            timeout_ms=120000,
            cleanup_paths=cleanup_paths,
        )

    def _on_resolve_finished(self, result: CommandResult) -> None:
        self._set_busy(False)
        if not result.ok:
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            self.state_label.setText(f"冲突解决失败：{err}")
            self._forward_log(f"冲突解决失败：{err}", "ERROR")
            QMessageBox.warning(self, "冲突解决失败", err)
            return
        for row in self._pending_indices:
            self.items[row].resolved_text = self._pending_label
            status_col = 4 if self.show_repo_column else 3
            cell = self.table.item(row, status_col)
            if cell is not None:
                cell.setText(self._pending_label)
        remaining = sum(1 for item in self.items if item.resolved_text == "待解决")
        self.state_label.setText(
            f"已完成选中项冲突解决，剩余 {remaining} 项待解决。" if remaining else "所有冲突均已解决！"
        )
        self.conflicts_changed.emit()

    def _open_file_log(self) -> None:
        rows = self._selected_rows()
        if not rows:
            QMessageBox.information(self, "提示", "请先选择一个文件查看提交日志。")
            return
        item = self.items[rows[0]]
        dialog = FileLogDialog(self.svn_exe, item.entry.full_path, display_name=item.entry.path, parent=self)
        dialog.exec()

    def _export_local_file(self) -> None:
        rows = self._selected_rows()
        if not rows:
            QMessageBox.information(self, "提示", "请先选择一个文件进行导出。")
            return
        src = Path(self.items[rows[0]].entry.full_path)
        if not src.exists():
            QMessageBox.warning(self, "导出失败", f"本地文件不存在：\n{src}")
            return
        if src.is_dir():
            dest_dir = QFileDialog.getExistingDirectory(self, "选择导出目标目录")
            if not dest_dir:
                return
            target = Path(dest_dir) / src.name
            try:
                if target.exists():
                    shutil.rmtree(target)
                shutil.copytree(src, target)
                self.state_label.setText(f"已导出目录到：{target}")
                self._forward_log(f"已导出本地目录：{src} -> {target}", "LOG")
            except OSError as exc:
                QMessageBox.warning(self, "导出失败", str(exc))
            return

        target_str, _ = QFileDialog.getSaveFileName(self, "导出本地文件", src.name)
        if not target_str:
            return
        try:
            shutil.copy2(src, target_str)
            self.state_label.setText(f"已导出本地文件到：{target_str}")
            self._forward_log(f"已导出本地文件：{src} -> {target_str}", "LOG")
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))

    def _export_remote_file(self) -> None:
        if self.runner.is_running():
            return
        rows = self._selected_rows()
        if not rows:
            return
        src = Path(self.items[rows[0]].entry.full_path)
        default_name = f"{src.stem}.HEAD{src.suffix}"
        target_str, _ = QFileDialog.getSaveFileName(self, "导出远端 HEAD 版本", default_name)
        if not target_str:
            return
        self._export_target = target_str
        args = build_cat_head_args(str(src))
        self._set_busy(True)
        self.state_label.setText("正在从 SVN 远端导出 HEAD 版本…")
        self._forward_log(f"> {self.svn_exe} {' '.join(args)}", "LOG")
        self.runner.run(self.svn_exe, args, self._on_export_remote_finished, stream_output=False, timeout_ms=120000)

    def _on_export_remote_finished(self, result: CommandResult) -> None:
        self._set_busy(False)
        if not result.ok:
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            self.state_label.setText(f"导出远端版本失败：{err}")
            self._forward_log(f"导出远端版本失败：{err}", "ERROR")
            QMessageBox.warning(self, "导出远端版本失败", err)
            return
        try:
            Path(self._export_target).write_bytes(result.stdout_bytes)
            self.state_label.setText(f"已导出远端 HEAD 版本到：{self._export_target}")
            self._forward_log(f"已导出远端 HEAD 版本：{self._export_target}", "LOG")
        except OSError as exc:
            QMessageBox.warning(self, "保存失败", str(exc))

    def _reveal_in_explorer(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        target = Path(self.items[rows[0]].entry.full_path)
        if sys.platform == "win32" and target.exists():
            subprocess.Popen(["explorer", "/select,", str(target)])
        elif target.parent.exists():
            subprocess.Popen(["explorer", str(target.parent)])

    def done(self, result: int) -> None:
        self.runner.shutdown()
        super().done(result)
