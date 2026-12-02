"""列出所有引擎版本的本机备份，跨版本确认后异步还原。"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

from PySide6.QtCore import QProcess, QTimer, Signal
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
                               QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)
from .installer import cleanup_project_staging, cleanup_staging
from .backups import engine_version


class RestoreDialog(QDialog):
    restored = Signal(str)

    def __init__(self, engine_path, backup_root, parent=None, target_scope="engine", project_path=""):
        super().__init__(parent)
        self.target_scope = target_scope
        self.is_project = target_scope == "project"
        self.engine_path = engine_path or ""
        self.project_path = project_path or ""
        self.backup_root = Path(backup_root)
        self.backups = []
        self.operation = "backups"
        self.token = ""
        self.closing = False
        self.timed_out = False
        self.target_version = ""
        self.setWindowTitle("还原插件 · 支持跨引擎版本")
        self.resize(1080, 660)
        self.setMinimumSize(720, 460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        title = QLabel("还原插件")
        title.setObjectName("title")
        layout.addWidget(title)
        target_desc = "当前工程的 Plugins 目录" if self.is_project else "当前引擎的 Marketplace 目录"
        info = QLabel(f"显示所有引擎与工程版本的备份，还原到{target_desc}；跨版本还原时会提示确认。\n备份目录：{self.backup_root}")
        info.setObjectName("description")
        info.setWordWrap(True)
        layout.addWidget(info)
        self.table = QTableWidget(0, 5)
        self.table.setWordWrap(False)
        self.table.setHorizontalHeaderLabels(["插件名称", "插件版本", "备份引擎版本", "备份时间（北京时间）", "原插件路径"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(48)
        for column, width in enumerate((200, 100, 130, 200, 360)):
            self.table.setColumnWidth(column, width)
        layout.addWidget(self.table, 1)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(110)
        layout.addWidget(self.details)
        self.state = QLabel()
        self.state.setWordWrap(True)
        layout.addWidget(self.state)
        buttons = QHBoxLayout()
        self.refresh_button = QPushButton("重新扫描备份")
        self.restore_button = QPushButton("还原所选插件")
        self.restore_button.setEnabled(False)
        close = QPushButton("关闭")
        buttons.addWidget(self.refresh_button)
        buttons.addWidget(self.restore_button)
        buttons.addStretch()
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.process = QProcess(self)
        self.process.finished.connect(self.process_finished)
        self.process.errorOccurred.connect(self.process_error)
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self.expired)
        self.refresh_button.clicked.connect(self.refresh)
        self.restore_button.clicked.connect(self.restore_selected)
        close.clicked.connect(self.reject)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.refresh()

    def selection_changed(self):
        row = self.table.currentRow()
        self.restore_button.setEnabled(not self.closing and self.process.state() == QProcess.ProcessState.NotRunning
                                       and 0 <= row < len(self.backups))
        if 0 <= row < len(self.backups):
            record = self.backups[row]
            self.details.setPlainText(f"备份引擎版本：{record['engine_version']} → 目标引擎版本：{self.target_version}\n"
                                      f"原引擎：{record['source_engine_path']}\n原插件：{record['source_plugin_path']}\n"
                                      f"备份记录：{record['record_path']}")
        else:
            self.details.clear()

    def start(self, operation, args, message):
        if self.closing or self.process.state() != QProcess.ProcessState.NotRunning:
            return
        self.operation = operation
        self.timed_out = False
        self.refresh_button.setEnabled(False)
        self.restore_button.setEnabled(False)
        self.state.setText(message)
        self.process.start(sys.executable, [str(Path(__file__).with_name("worker.py")), operation, *args])
        self.timeout.start(300000 if operation in {"restore", "project-restore"} else 30000)

    def refresh(self):
        if self.is_project:
            args = [self.project_path, str(self.backup_root)]
            if self.engine_path:
                args.append(self.engine_path)
            self.start("project-backups", args, "正在扫描所有版本的插件备份…")
        else:
            self.start("backups", [self.engine_path, str(self.backup_root)], "正在扫描所有引擎版本的备份…")

    def restore_selected(self):
        row = self.table.currentRow()
        if self.closing or self.process.state() != QProcess.ProcessState.NotRunning or not 0 <= row < len(self.backups):
            return
        record = self.backups[row]
        if not self.is_project:
            try:
                self.target_version = engine_version(self.engine_path)
            except ValueError as exc:
                QMessageBox.warning(self, "插件还原失败", str(exc))
                return
        if record["engine_version"] != self.target_version:
            target_label = "当前工程" if self.is_project else "目标引擎"
            answer = QMessageBox.question(
                self, "确认跨版本还原",
                f"插件：{record['plugin_name']}（{record['plugin_version']}）\n"
                f"备份版本：{record['engine_version']}\n{target_label}版本：{self.target_version or '未匹配引擎'}\n\n"
                "此备份来自不同版本的引擎或工程，原有二进制可能无法直接加载。\n"
                "包含 C++ 模块的插件需要使用目标引擎重新编译，可能还需适配源码。\n"
                "还原会复制备份文件，不会自动编译，也不会覆盖已有同名插件。\n\n是否继续还原？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes or self.closing:
                return
        self.token = uuid4().hex
        if self.is_project:
            args = [self.project_path, self.backups[row]["record_path"], str(self.backup_root), self.token]
            if self.engine_path:
                args.append(self.engine_path)
            self.start("project-restore", args, "正在校验备份文件并还原到当前工程…")
        else:
            self.start("restore", [self.engine_path, self.backups[row]["record_path"], str(self.backup_root), self.token],
                       "正在校验备份文件并还原到当前引擎…")

    def cleanup(self):
        if not self.token:
            return ""
        try:
            if self.is_project:
                cleanup_project_staging(self.project_path, self.token)
            else:
                cleanup_staging(self.engine_path, self.token)
        except (OSError, ValueError) as exc:
            return f" 暂存清理失败：{exc}"
        finally:
            self.token = ""
        return ""

    def process_error(self, error):
        if not self.closing and error == QProcess.ProcessError.FailedToStart:
            self.timeout.stop()
            self.refresh_button.setEnabled(True)
            self.selection_changed()
            self.state.setText("后台进程无法启动：" + self.process.errorString() + self.cleanup())

    def expired(self):
        self.timed_out = True
        self.process.kill()

    def process_finished(self, code, status):
        self.timeout.stop()
        if self.closing:
            return
        self.refresh_button.setEnabled(True)
        self.selection_changed()
        stdout = bytes(self.process.readAllStandardOutput()).decode("utf-8-sig", errors="replace")
        stderr = bytes(self.process.readAllStandardError()).decode("utf-8-sig", errors="replace").strip()
        try:
            if self.timed_out:
                raise ValueError("操作超时，请刷新检查结果后重试。")
            data = json.loads(stdout)
            if code or status != QProcess.ExitStatus.NormalExit:
                raise ValueError(f"退出码 {code}：{data.get('error') or stderr or '后台进程异常'}")
            if self.operation in {"restore", "project-restore"}:
                message = f"已还原插件 {data['id']} 到 {data['path']}。" + self.cleanup()
                if data['backup_engine_version'] != data['engine_version']:
                    target_name = "当前工程" if self.is_project else "当前引擎"
                    message += f" 备份版本 {data['backup_engine_version']} → {target_name} {data['engine_version']}；含 C++ 模块时请使用当前引擎重新编译。"
                self.state.setText(message)
                self.restored.emit(message)
                return
            self.target_version = data["engine_version"]
            self.backups = data["backups"]
            self.table.setRowCount(0)
            self.table.setRowCount(len(self.backups))
            for row, record in enumerate(self.backups):
                time = datetime.fromisoformat(record["created_at"]).astimezone(timezone(timedelta(hours=8)))
                values = [record["plugin_name"], record["plugin_version"], record["engine_version"],
                          time.strftime("%Y-%m-%d %H:%M:%S"), record["source_plugin_path"]]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setToolTip(value)
                    self.table.setItem(row, column, item)
            self.selection_changed()
            prefix = f"当前工程（版本 {data['engine_version']}）" if self.is_project else f"当前引擎 {data['engine_version']}"
            message = f"{prefix}，找到 {len(self.backups)} 个备份（包含所有版本）。"
            if data["errors"]:
                message += f" 跳过 {len(data['errors'])} 个无效备份，悬停查看详情。"
            self.state.setText(message)
            self.state.setToolTip("\n".join(data["errors"]))
        except (ValueError, TypeError, KeyError) as exc:
            is_restore = self.operation in {"restore", "project-restore"}
            message = f"还原失败：{exc}" if is_restore else f"备份扫描失败：{exc}"
            self.state.setText(message + self.cleanup())
            if is_restore:
                QMessageBox.warning(self, "插件还原失败", self.state.text())

    def shutdown(self):
        self.closing = True
        self.timeout.stop()
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.kill()
            self.process.waitForFinished(1500)
        message = self.cleanup()
        if message:
            import logging
            logging.getLogger(__name__).warning(message)

    def done(self, result):
        self.shutdown()
        super().done(result)
