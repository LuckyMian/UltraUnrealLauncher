"""工程构建日志、失败重试和取消窗口。"""

import codecs
import json
from pathlib import Path
import sys
from uuid import uuid4

from PySide6.QtCore import QProcess, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from launcher.log_panel import ColorLogView
from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QMessageBox, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout)


class ProjectBuildDialog(QDialog):
    def __init__(self, project, log_root, parent=None):
        super().__init__(parent)
        self.project = project
        self.context = self._find_context(parent)
        self.log_root = Path(log_root)
        self.output = None
        self.cancelled = False
        self.closing = False
        self.maintenance_operation = ""
        self.maintenance_timed_out = False
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.setWindowTitle("编译工程 · " + Path(project).stem)
        self.resize(1000, 650)
        layout = QVBoxLayout(self)
        title = QLabel("编译工程 · Editor / Win64 / Development")
        title.setObjectName("title")
        layout.addWidget(title)
        hint = QLabel("构建结果写入原工程 Binaries / Intermediate。请先关闭该工程的 UE 编辑器。\n"
                      "默认匹配工程关联引擎，自动选择本机 MSVC；可手动指定引擎及 Editor 目标。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        label = QLabel(project)
        label.setWordWrap(True)
        layout.addWidget(label)
        row = QHBoxLayout()
        self.engine_input = QLineEdit()
        self.engine_input.setPlaceholderText("引擎目录（留空按工程关联自动匹配）")
        self.browse_button = QPushButton("选择引擎…")
        row.addWidget(self.engine_input, 1)
        row.addWidget(self.browse_button)
        layout.addLayout(row)
        self.target_input = QLineEdit()
        self.target_input.setPlaceholderText("Editor 目标名（留空自动选择唯一目标，例如 MyProjectEditor）")
        layout.addWidget(self.target_input)
        summary_row = QHBoxLayout()
        self.plugin_summary = QLabel("正在检查工程内插件…")
        self.plugin_summary.setWordWrap(True)
        self.refresh_plugins_button = QPushButton("刷新插件状态")
        summary_row.addWidget(self.plugin_summary, 1)
        summary_row.addWidget(self.refresh_plugins_button)
        layout.addLayout(summary_row)
        self.plugin_table = QTableWidget(0, 4)
        self.plugin_table.setHorizontalHeaderLabels(["工程内插件", "编译状态", "源码", "详情"])
        self.plugin_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.plugin_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.plugin_table.setWordWrap(False)
        self.plugin_table.verticalHeader().hide()
        self.plugin_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.plugin_table.horizontalHeader().setStretchLastSection(False)
        for column, width in enumerate((190, 100, 110, 500)):
            self.plugin_table.setColumnWidth(column, width)
        self.plugin_table.setMaximumHeight(170)
        layout.addWidget(self.plugin_table)
        self.log = ColorLogView()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(12000)
        layout.addWidget(self.log, 1)
        self.state = QLabel("就绪")
        self.state.setWordWrap(True)
        layout.addWidget(self.state)
        row = QHBoxLayout()
        self.start_button = QPushButton("开始编译")
        self.cancel_button = QPushButton("取消编译")
        self.cancel_button.setEnabled(False)
        self.open_button = QPushButton("打开日志目录")
        self.open_button.setEnabled(False)
        self.clean_button = QPushButton("清空所有二进制文件")
        close = QPushButton("关闭")
        for button in (self.start_button, self.cancel_button, self.clean_button, self.open_button, close):
            row.addWidget(button)
        layout.addLayout(row)
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.read_output)
        self.process.finished.connect(self.process_finished)
        self.process.errorOccurred.connect(self.error)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.expired)
        self.maintenance = QProcess(self)
        self.maintenance.finished.connect(self.maintenance_finished)
        self.maintenance.errorOccurred.connect(self.maintenance_error)
        self.maintenance_timer = QTimer(self)
        self.maintenance_timer.setSingleShot(True)
        self.maintenance_timer.timeout.connect(self.maintenance_expired)
        self.engine_timer = QTimer(self)
        self.engine_timer.setSingleShot(True)
        self.engine_timer.setInterval(400)
        self.engine_timer.timeout.connect(self.refresh_plugins)
        self.start_button.clicked.connect(self.start)
        self.cancel_button.clicked.connect(self.cancel)
        self.browse_button.clicked.connect(self.browse)
        self.open_button.clicked.connect(self.open_logs)
        self.refresh_plugins_button.clicked.connect(self.refresh_plugins)
        self.clean_button.clicked.connect(lambda: self.start_maintenance("plan"))
        self.engine_input.textChanged.connect(lambda _: self.engine_timer.start())
        close.clicked.connect(self.reject)
        QTimer.singleShot(0, self.refresh_plugins)

    @staticmethod
    def _find_context(parent):
        current = parent
        while current is not None:
            if hasattr(current, 'context'):
                return current.context
            current = current.parentWidget() if hasattr(current, 'parentWidget') else None
        return None

    def _append_log(self, text, level=None):
        self.log.append_log(text, level, 'ProjectBuild')
        if self.context is not None:
            self.context.append_log(text, level, 'ProjectBuild')

    def browse(self):
        path = QFileDialog.getExistingDirectory(self, "选择引擎根目录", self.engine_input.text())
        if path:
            self.engine_input.setText(path)

    def busy(self, active):
        maintenance_active = self.maintenance.state() != QProcess.ProcessState.NotRunning
        for widget in (self.start_button, self.engine_input, self.target_input, self.browse_button):
            widget.setEnabled(not active and not maintenance_active)
        self.clean_button.setEnabled(not active and not maintenance_active)
        self.refresh_plugins_button.setEnabled(not active and not maintenance_active)
        self.cancel_button.setEnabled(active)

    def refresh_plugins(self):
        self.start_maintenance("scan")

    def start_maintenance(self, operation, approved=None):
        if (self.closing or self.process.state() != QProcess.ProcessState.NotRunning
                or self.maintenance.state() != QProcess.ProcessState.NotRunning):
            return
        self.engine_timer.stop()
        self.maintenance_operation = operation
        self.maintenance_timed_out = False
        self.maintenance.start(sys.executable, [str(Path(__file__).with_name("maintenance_worker.py"))])
        self.maintenance.write(json.dumps(dict(operation=operation, project=self.project,
                                              engine=self.engine_input.text().strip().strip('"'),
                                              approved=approved), ensure_ascii=True).encode("utf-8"))
        self.maintenance.closeWriteChannel()
        self.maintenance_timer.start(300000 if operation == "clean" else 30000)
        self.busy(False)
        self.plugin_summary.setText({"scan": "正在检查工程内插件…", "plan": "正在列出待清理的二进制目录…",
                                     "clean": "正在清空二进制目录…"}[operation])

    def maintenance_finished(self, code, status):
        self.maintenance_timer.stop()
        stdout = bytes(self.maintenance.readAllStandardOutput()).decode("utf-8-sig", errors="replace")
        stderr = bytes(self.maintenance.readAllStandardError()).decode("utf-8-sig", errors="replace")
        if self.closing:
            return
        self.busy(False)
        try:
            if self.maintenance_timed_out:
                raise ValueError("操作超时；清理可能已删除部分目录，请检查后刷新。")
            data = json.loads(stdout)
            if code or status != QProcess.ExitStatus.NormalExit:
                raise ValueError(f"退出码 {code}：{data.get('error') or stderr or '后台进程异常退出'}")
            if self.maintenance_operation == "scan":
                rows = data["plugins"]
                self.plugin_table.setRowCount(len(rows))
                for index, row in enumerate(sorted(rows, key=lambda r: (r["status"] != "待编译", r["name"].casefold()))):
                    for column, text in enumerate((row["name"], row["status"],
                                                   "可用" if row["source"] else "无或不完整", row["detail"])):
                        item = QTableWidgetItem(text)
                        item.setToolTip(row["path"] + "\n" + row["detail"])
                        self.plugin_table.setItem(index, column, item)
                self.plugin_summary.setText(f"工程内插件待编译：{data['pending']} 个 / 共 {len(rows)} 个"
                                            + (f"；待核实/检查失败：{data['unknown']} 个" if data["unknown"] else "")
                                            + ("；引擎版本未完全核实" if data["errors"] else ""))
                self.plugin_summary.setToolTip("仅统计工程 Plugins 内启用的 Win64 Editor 插件；不含引擎及外部插件目录。\n"
                                               + "\n".join(data["errors"]))
            elif self.maintenance_operation == "plan":
                self.confirm_cleanup(data)
            else:
                text = f"已清空 {len(data['removed'])} 个 Binaries 目录，工程源码和内容保留。"
                self._append_log(text)
                self.state.setText(text)
                self.refresh_plugins()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            text = f"工程维护失败：{exc}"
            self.plugin_summary.setText(text)
            self._append_log(text)

    def confirm_cleanup(self, plan):
        targets = plan["targets"]
        if not targets:
            self.plugin_summary.setText("没有需要清空的 Binaries 目录。")
            return
        count = sum(row["files"] for row in targets)
        size = sum(row["bytes"] for row in targets) / (1024 * 1024)
        box = QMessageBox(self)
        box.setWindowTitle("确认清空所有二进制文件")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(f"将永久删除当前工程及工程内插件的 {len(targets)} 个 Binaries 目录，"
                    f"共 {count} 个文件（{size:.1f} MiB）。")
        box.setInformativeText("请先关闭该工程的 UE 编辑器和其它构建任务。工程源码、Content、Intermediate 和引擎目录保留。"
                               "\n此操作无法撤销，部分插件清空后可能无法重新编译。请展开详情核对目录。"
                               + ("\n\n" + "\n".join(plan["warnings"]) if plan["warnings"] else ""))
        box.setDetailedText("\n".join(row["path"] for row in targets))
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        if box.exec() == QMessageBox.StandardButton.Yes:
            self.start_maintenance("clean", plan)
        else:
            self.refresh_plugins()

    def maintenance_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.maintenance_timer.stop()
            self.busy(False)
            self.plugin_summary.setText("工程维护进程无法启动：" + self.maintenance.errorString())

    def maintenance_expired(self):
        self.maintenance_timed_out = True
        self.maintenance.kill()

    def start(self):
        if (self.closing or self.process.state() != QProcess.ProcessState.NotRunning
                or self.maintenance.state() != QProcess.ProcessState.NotRunning):
            return
        self.output = self.log_root / uuid4().hex
        try:
            self.output.mkdir(parents=True)
        except OSError as exc:
            self.state.setText(f"无法创建日志目录：{exc}")
            return
        self.cancelled = False
        self.decoder.reset()
        self.log.clear()
        self.busy(True)
        self.open_button.setEnabled(True)
        self.state.setText("正在检查工程、引擎和 MSVC；完整日志：" + str(self.output))
        self.process.start(sys.executable, ["-u", str(Path(__file__).with_name("build_worker.py")),
                           self.project, self.engine_input.text().strip().strip('"'),
                           self.target_input.text().strip(), str(self.output)])
        self.timer.start(2 * 60 * 60 * 1000)

    def read_output(self):
        text = self.decoder.decode(bytes(self.process.readAllStandardOutput()))
        if text:
            self._append_log(text)
            if self.output:
                try:
                    with (self.output / "worker.log").open("a", encoding="utf-8") as log:
                        log.write(text)
                except OSError as exc:
                    self.state.setText(f"日志保存失败：{exc}")

    def process_finished(self, code, status):
        self.timer.stop()
        self.read_output()
        self.busy(False)
        if self.cancelled:
            self.state.setText("编译已取消，已终止构建进程树；已生成的工程中间文件和日志保留。")
        elif code == 0 and status == QProcess.ExitStatus.NormalExit:
            self.state.setText("工程编译成功。")
        else:
            error = next((line for line in reversed(self.log.toPlainText().splitlines())
                          if line.startswith("编译失败：")), "请查看日志，修复后重试。")
            self.state.setText(f"退出码 {code}，{error}")
        self.refresh_plugins()

    def error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.timer.stop()
            self.busy(False)
            self.state.setText("编译进程无法启动：" + self.process.errorString())

    def cancel(self):
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.cancelled = True
            self.process.kill()

    def expired(self):
        self._append_log("\u7f16\u8bd1\u8d85\u8fc7 2 \u5c0f\u65f6\uff0c\u6b63\u5728\u7ec8\u6b62\u3002", "WARNING")
        self.cancel()

    def open_logs(self):
        if self.output:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.output)))

    def done(self, result):
        self.closing = True
        self.timer.stop()
        self.engine_timer.stop()
        self.maintenance_timer.stop()
        if self.maintenance.state() != QProcess.ProcessState.NotRunning:
            self.maintenance.kill()
            self.maintenance.waitForFinished(1500)
        self.cancel()
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.waitForFinished(1500)
        super().done(result)
