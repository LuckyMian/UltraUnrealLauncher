"""引擎附加插件列表，后台扫描并在关闭时终止任务。"""

import json
from pathlib import Path
import sys
from uuid import uuid4

from PySide6.QtCore import QProcess, QTimer, Qt
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPlainTextEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)
from .installer import cleanup_staging
from .backups import cleanup_backup
from .restore_dialog import RestoreDialog
from .build_dialog import BuildDialog


class EnginePluginsDialog(QDialog):
    def __init__(self, engine_path: str, version: str, parent=None, project_root=None):
        super().__init__(parent)
        self.engine_path = engine_path
        self.closing = False
        self.timed_out = False
        self.plugins = []
        self.operation = "plugins"
        self.install_token = ""
        self.install_notice = ""
        self.backup_root = Path(project_root or Path(__file__).resolve().parents[2]) / "plugin_backups"
        self.backup_token = ""
        self.restore_dialog = None
        self.build_dialog = None
        self.build_root = Path(project_root or Path(__file__).resolve().parents[2]) / "plugin_builds"
        self.setWindowTitle(f"UE {version} · 已安装插件")
        self.resize(1060, 640)
        self.setMinimumSize(720, 440)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        title = QLabel(f"UE {version} · 已安装插件")
        title.setObjectName("title")
        layout.addWidget(title)
        path = QLabel(engine_path)
        path.setObjectName("description")
        path.setWordWrap(True)
        layout.addWidget(path)
        self.table = QTableWidget(0, 6)
        self.table.setWordWrap(False)
        self.table.setHorizontalHeaderLabels(["插件名称", "版本", "作者", "分类", "安装路径", "状态"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(48)
        header.setToolTip("拖动列边界调整列宽，双击列边界按内容适配。")
        for column, width in enumerate((210, 90, 140, 120, 330, 100)):
            self.table.setColumnWidth(column, width)
        layout.addWidget(self.table, 1)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(100)
        self.details.setPlaceholderText("选择插件查看名称、描述及完整路径。")
        layout.addWidget(self.details)
        self.state = QLabel()
        self.state.setWordWrap(True)
        layout.addWidget(self.state)
        buttons = QHBoxLayout()
        self.refresh_button = QPushButton("刷新插件列表")
        self.add_button = QPushButton("添加插件…")
        self.remove_button = QPushButton("移除插件")
        self.remove_button.setEnabled(False)
        self.backup_button = QPushButton("备份插件")
        self.backup_button.setEnabled(False)
        self.restore_button = QPushButton("还原插件…")
        self.build_button = QPushButton("编译插件…")
        self.build_button.setToolTip("独立生成 Win64 二进制")
        self.close_button = QPushButton("关闭")
        buttons.addWidget(self.refresh_button)
        buttons.addWidget(self.add_button)
        buttons.addWidget(self.remove_button)
        buttons.addWidget(self.backup_button)
        buttons.addWidget(self.restore_button)
        buttons.addWidget(self.build_button)
        buttons.addStretch()
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)
        self.build_button.clicked.connect(self.open_build)
        self.process = QProcess(self)
        self.process.finished.connect(self.process_finished)
        self.process.errorOccurred.connect(self.process_error)
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.setInterval(30000)
        self.timeout.timeout.connect(self.expired)
        self.refresh_button.clicked.connect(self.refresh)
        self.add_button.clicked.connect(self.choose_plugin)
        self.remove_button.clicked.connect(self.remove_selected)
        self.backup_button.clicked.connect(self.backup_selected)
        self.restore_button.clicked.connect(self.open_restore)
        self.close_button.clicked.connect(self.reject)
        self.table.itemSelectionChanged.connect(self.show_details)
        self.refresh()

    def show_details(self):
        row = self.table.currentRow()
        self.remove_button.setEnabled(not self.closing and self.process.state() == QProcess.ProcessState.NotRunning
                                      and 0 <= row < len(self.plugins))
        self.backup_button.setEnabled(self.remove_button.isEnabled())
        if 0 <= row < len(self.plugins):
            plugin = self.plugins[row]
            self.details.setPlainText(f"{plugin['name']}（{plugin['id']}）\n{plugin['description']}\n{plugin['path']}"
                                      f"\n{plugin.get('status', '')}：{plugin.get('status_detail', '')}")
        else:
            self.details.clear()

    def refresh(self):
        if self.closing or self.process.state() != QProcess.ProcessState.NotRunning:
            return
        self.timed_out = False
        self.operation = "plugins"
        self.refresh_button.setEnabled(False)
        self.add_button.setEnabled(False)
        self.remove_button.setEnabled(False)
        self.backup_button.setEnabled(False)
        self.restore_button.setEnabled(False)
        self.plugins = []
        self.table.setRowCount(0)
        self.details.clear()
        self.state.setText("正在读取当前引擎的额外插件…")
        self.process.start(sys.executable, [str(Path(__file__).with_name("worker.py")), "plugins", self.engine_path])
        self.timeout.start(30000)

    def choose_plugin(self):
        selected = QFileDialog.getExistingDirectory(self, "选择插件文件夹（支持单个插件的包装目录）")
        if selected:
            self.install_selected(selected)

    def install_selected(self, selected):
        if self.closing or self.process.state() != QProcess.ProcessState.NotRunning:
            return
        self.operation = "install"
        self.install_notice = ""
        self.install_token = uuid4().hex
        self.timed_out = False
        self.refresh_button.setEnabled(False)
        self.add_button.setEnabled(False)
        self.remove_button.setEnabled(False)
        self.backup_button.setEnabled(False)
        self.restore_button.setEnabled(False)
        self.state.setText("正在校验插件结构并复制到 Marketplace，请稍候…")
        self.process.start(sys.executable, [str(Path(__file__).with_name("worker.py")), "install",
                                          self.engine_path, selected, self.install_token])
        self.timeout.start(300000)

    def remove_selected(self):
        row = self.table.currentRow()
        if self.closing or self.process.state() != QProcess.ProcessState.NotRunning or not 0 <= row < len(self.plugins):
            return
        plugin = dict(self.plugins[row])
        answer = QMessageBox.question(
            self, "确认移除插件",
            f"确定从当前引擎移除插件“{plugin['name']}”吗？\n\n{plugin['path']}\n\n"
            "将删除此插件目录及其中所有文件，原始添加来源目录不受影响。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes or self.closing:
            return
        self.operation = "remove"
        self.install_notice = ""
        self.timed_out = False
        self.refresh_button.setEnabled(False)
        self.add_button.setEnabled(False)
        self.remove_button.setEnabled(False)
        self.backup_button.setEnabled(False)
        self.restore_button.setEnabled(False)
        self.state.setText(f"正在移除插件 {plugin['name']}…")
        self.process.start(sys.executable, [str(Path(__file__).with_name("worker.py")), "remove",
                                          self.engine_path, plugin["path"], plugin["id"]])
        self.timeout.start(300000)

    def backup_selected(self):
        row = self.table.currentRow()
        if self.closing or self.process.state() != QProcess.ProcessState.NotRunning or not 0 <= row < len(self.plugins):
            return
        plugin = self.plugins[row]
        self.operation = "backup"
        self.backup_token = uuid4().hex
        self.timed_out = False
        self.install_notice = ""
        for button in (self.refresh_button, self.add_button, self.remove_button, self.backup_button, self.restore_button):
            button.setEnabled(False)
        self.state.setText(f"正在备份插件 {plugin['name']} 到项目备份目录…")
        self.process.start(sys.executable, [str(Path(__file__).with_name("worker.py")), "backup", self.engine_path,
                                          plugin["path"], plugin["id"], str(self.backup_root), self.backup_token])
        self.timeout.start(300000)

    def open_restore(self):
        if self.closing or self.process.state() != QProcess.ProcessState.NotRunning:
            return
        if self.restore_dialog is None:
            dialog = RestoreDialog(self.engine_path, self.backup_root, self)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.setWindowModality(Qt.WindowModality.WindowModal)
            self.restore_dialog = dialog
            dialog.finished.connect(self.release_restore)
            dialog.restored.connect(self.after_restore)
            dialog.show()
        else:
            self.restore_dialog.raise_()
            self.restore_dialog.activateWindow()

    def release_restore(self, result):
        dialog = self.restore_dialog
        self.restore_dialog = None
        if dialog is not None:
            dialog.setParent(None)

    def open_build(self):
        if self.closing or self.process.state() != QProcess.ProcessState.NotRunning:
            return
        if self.build_dialog is None:
            row = self.table.currentRow()
            selected = self.plugins[row]['path'] if 0 <= row < len(self.plugins) else ''
            dialog = BuildDialog(self.engine_path, self.build_root, selected, self)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.setWindowModality(Qt.WindowModality.WindowModal)
            self.build_dialog = dialog
            dialog.finished.connect(self.release_build)
            dialog.installed.connect(self.after_restore)
            dialog.show()
        else:
            self.build_dialog.raise_()
            self.build_dialog.activateWindow()

    def release_build(self, result):
        dialog = self.build_dialog
        self.build_dialog = None
        if dialog is not None:
            dialog.setParent(None)

    def after_restore(self, message):
        if not self.closing:
            self.install_notice = message
            self.refresh()

    def cleanup_backup_task(self):
        if not self.backup_token:
            return ""
        try:
            cleanup_backup(self.backup_root, self.backup_token)
        except (OSError, ValueError) as exc:
            return f"备份暂存清理失败：{exc}"
        finally:
            self.backup_token = ""
        return ""

    def cleanup_install(self):
        if not self.install_token:
            return ""
        try:
            cleanup_staging(self.engine_path, self.install_token)
        except (OSError, ValueError) as exc:
            return f"暂存目录清理失败：{exc}"
        finally:
            self.install_token = ""
        return ""

    def install_error(self, message):
        self.state.setText(message)
        QMessageBox.warning(self, "插件添加失败", message)

    def process_error(self, error):
        if not self.closing and error == QProcess.ProcessError.FailedToStart:
            self.timeout.stop()
            self.refresh_button.setEnabled(True)
            self.add_button.setEnabled(True)
            self.restore_button.setEnabled(True)
            self.cleanup_install()
            self.cleanup_backup_task()
            self.state.setText("后台进程无法启动：" + self.process.errorString())
            self.show_details()

    def expired(self):
        self.timed_out = True
        self.process.kill()

    def process_finished(self, code, status):
        self.timeout.stop()
        if self.closing:
            return
        self.refresh_button.setEnabled(True)
        self.add_button.setEnabled(True)
        self.restore_button.setEnabled(True)
        self.show_details()
        stdout = bytes(self.process.readAllStandardOutput()).decode("utf-8-sig", errors="replace")
        stderr = bytes(self.process.readAllStandardError()).decode("utf-8-sig", errors="replace").strip()
        if self.timed_out:
            if self.operation == "backup":
                message = "插件备份超时（5 分钟），请检查备份列表后重试。" + self.cleanup_backup_task()
                self.state.setText(message)
                QMessageBox.warning(self, "插件备份失败", message)
            elif self.operation == "remove":
                message = "插件移除超时（5 分钟），可能已移除部分文件，请检查目录并刷新列表。"
                self.state.setText(message)
                QMessageBox.warning(self, "插件移除失败", message)
            elif self.operation == "install":
                cleanup = self.cleanup_install()
                self.install_error("插件安装超时（5 分钟），请刷新检查结果后重试。" + cleanup)
            else:
                self.state.setText("插件读取超时（30 秒），请重试。")
            return
        try:
            data = json.loads(stdout)
            if code or status != QProcess.ExitStatus.NormalExit:
                raise ValueError(f"退出码 {code}：{data.get('error') or stderr or '进程异常退出'}")
            if self.operation == "install":
                cleanup = self.cleanup_install()
                self.install_notice = f"已添加 {data['id']}。" + " ".join(data["repairs"] + data["notes"]) + cleanup
                self.refresh()
                return
            if self.operation == "remove":
                self.install_notice = f"已移除插件 {data['id']}。"
                self.refresh()
                return
            if self.operation == "backup":
                cleanup = self.cleanup_backup_task()
                self.install_notice = f"已备份 {data['id']}（引擎 {data['engine_version']}）。\n{data['path']}" + cleanup
                self.state.setText(self.install_notice)
                self.state.setToolTip(data["record_path"])
                return
            self.plugins = data["plugins"]
            self.table.setRowCount(len(self.plugins))
            for row, plugin in enumerate(self.plugins):
                values = [plugin[key] for key in ("name", "version", "author", "category", "path")]
                values.append(plugin["status"])
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setToolTip(plugin["status_detail"] if column == 5 else value)
                    self.table.setItem(row, column, item)
            text = f"共 {len(self.plugins)} 个额外插件，已排除引擎自带项。识别方式：{data['mode']}。"
            if data["mode"] != "安装清单":
                text += " 缺少引擎安装清单，手动放入内置分类且未标记的插件可能无法识别。"
            if data["errors"]:
                text += f" 有 {len(data['errors'])} 项读取异常（悬停查看详情）。"
            self.state.setText(text)
            if self.install_notice:
                self.state.setText(self.install_notice + "\n" + text)
            self.state.setToolTip("\n".join(data["errors"]))
        except (ValueError, KeyError, TypeError) as exc:
            if self.operation == "backup":
                self.state.setText(f"插件备份失败：{exc}" + self.cleanup_backup_task())
                QMessageBox.warning(self, "插件备份失败", self.state.text())
            elif self.operation == "remove":
                self.state.setText(f"插件移除失败：{exc}")
                QMessageBox.warning(self, "插件移除失败", self.state.text())
            elif self.operation == "install":
                cleanup = self.cleanup_install()
                self.install_error(f"插件添加失败：{exc}。" + cleanup)
            else:
                self.state.setText(f"插件读取失败：{exc}")

    def shutdown(self):
        self.closing = True
        if self.build_dialog is not None:
            self.build_dialog.close()
        if self.restore_dialog is not None:
            self.restore_dialog.close()
        self.timeout.stop()
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.kill()
            self.process.waitForFinished(1500)
        cleanup = self.cleanup_install() + self.cleanup_backup_task()
        if cleanup:
            import logging
            logging.getLogger(__name__).warning(cleanup)

    def done(self, result):
        self.shutdown()
        super().done(result)
