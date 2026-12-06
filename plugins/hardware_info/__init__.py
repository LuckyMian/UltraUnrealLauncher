"""硬件信息插件，使用异步子进程读取本地 Windows CIM。"""

import json
import os
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QIODevice, QProcess, QSaveFile, QStandardPaths, QTimer
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget
from launcher.plugin_api import LauncherPlugin, PluginContext, PluginInfo
from .report import format_report


class HardwarePage(QWidget):
    def __init__(self, context: PluginContext, cache_path: Path | None = None) -> None:
        super().__init__()
        self.context = context
        self.closing = False
        self.timed_out = False
        self.report = ""
        self.cache_path = cache_path if cache_path is not None else Path(
            QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
        ) / "UltraUnrealLauncher/hardware.json"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(36, 32, 36, 32)
        layout.setSpacing(16)
        title = QLabel("硬件设备信息")
        title.setObjectName("title")
        layout.addWidget(title)
        description = QLabel("显示上次保存的本机硬件信息，点击刷新后重新采集。")
        description.setWordWrap(True)
        description.setObjectName("description")
        layout.addWidget(description)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(self.output, 1)
        self.state = QLabel("准备读取")
        self.state.setWordWrap(True)
        layout.addWidget(self.state)
        buttons = QHBoxLayout()
        self.refresh_button = QPushButton("刷新硬件信息")
        self.copy_button = QPushButton("一键复制全部信息")
        self.copy_button.setEnabled(False)
        buttons.addWidget(self.refresh_button)
        buttons.addWidget(self.copy_button)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.process = QProcess(self)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.process_error)
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.setInterval(30000)
        self.timeout.timeout.connect(self.expired)
        self.refresh_button.clicked.connect(self.refresh)
        self.copy_button.clicked.connect(self.copy_report)
        if not self.load_cache():
            self.refresh()

    def load_cache(self) -> bool:
        try:
            cached = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if (cached.get("version") != 1 or not isinstance(cached.get("report"), str)
                    or not cached["report"].strip() or not isinstance(cached.get("collected_at"), str)):
                return False
            self.report = cached["report"]
            self.output.setPlainText(self.report)
            self.copy_button.setEnabled(True)
            self.state.setText(f"已读取本机缓存 · 采集时间：{cached['collected_at']} · 点击刷新重新获取")
            return True
        except (OSError, ValueError, AttributeError):
            return False

    def save_cache(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"version": 1, "report": self.report,
                              "collected_at": f"{datetime.now():%Y-%m-%d %H:%M:%S}"}, ensure_ascii=False).encode("utf-8")
        target = QSaveFile(str(self.cache_path))
        if not target.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(target.errorString())
        if target.write(payload) != len(payload):
            target.cancelWriting()
            raise OSError(target.errorString())
        if not target.commit():
            raise OSError(target.errorString())

    def refresh(self) -> None:
        if self.closing or self.process.state() != QProcess.ProcessState.NotRunning:
            return
        self.timed_out = False
        self.refresh_button.setEnabled(False)
        self.state.setText("正在读取硬件信息…")
        if os.name != "nt":
            self.fail("当前硬件采集仅支持 Windows。")
            return
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        self.process.start(str(powershell), ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                            "-File", str(Path(__file__).with_name("collect.ps1"))])
        self.timeout.start()

    def fail(self, message: str) -> None:
        self.timeout.stop()
        self.refresh_button.setEnabled(True)
        if self.report:
            message += "（继续显示上次采集结果）"
        self.state.setText(message)
        self.context.show_status(message)
        self.context.append_log(message, 'ERROR' if '\u5931\u8d25' in message or '\u65e0\u6cd5' in message else 'LOG', '\u786c\u4ef6\u4fe1\u606f')

    def process_error(self, error: QProcess.ProcessError) -> None:
        if not self.closing and error == QProcess.ProcessError.FailedToStart:
            self.fail(f"无法启动硬件采集：{self.process.errorString()}")

    def expired(self) -> None:
        self.timed_out = True
        self.process.kill()

    def finished(self, code: int, status: QProcess.ExitStatus) -> None:
        self.timeout.stop()
        if self.closing:
            return
        self.refresh_button.setEnabled(True)
        stdout = bytes(self.process.readAllStandardOutput()).decode("utf-8-sig", errors="replace")
        stderr = bytes(self.process.readAllStandardError()).decode("utf-8-sig", errors="replace").strip()
        if self.timed_out:
            self.fail("读取超时（30 秒），请重试。")
        elif code or status != QProcess.ExitStatus.NormalExit:
            self.fail(f"读取失败（退出码 {code}）：{stderr or self.process.errorString()}")
        else:
            try:
                data = json.loads(stdout)
                self.report = format_report(data)
            except (ValueError, TypeError, AttributeError) as exc:
                self.fail(f"硬件信息解析失败：{exc}")
                return
            self.output.setPlainText(self.report)
            self.copy_button.setEnabled(True)
            self.state.setText("读取完成（部分项目不可用）" if data.get("errors") else "硬件信息读取完成")
            try:
                self.save_cache()
            except OSError as exc:
                self.state.setText(f"读取完成，但本机缓存保存失败：{exc}")
            self.context.show_status(self.state.text())
            self.context.append_log(self.state.text(), 'WARNING' if data.get('errors') else 'LOG', '硬件信息')

    def copy_report(self) -> None:
        if self.report:
            QApplication.clipboard().setText(self.report)
            self.state.setText("已复制全部硬件信息到剪贴板")
            self.context.show_status(self.state.text())
            self.context.append_log(self.state.text(), 'LOG', '硬件信息')

    def shutdown(self) -> None:
        self.closing = True
        self.timeout.stop()
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.kill()
            self.process.waitForFinished(1500)


class HardwareInfoPlugin(LauncherPlugin):
    info = PluginInfo("hardware.info", "硬件设备信息", "读取本机硬件配置并一键复制", version="1.0", order=0)

    def create_widget(self, context: PluginContext) -> QWidget:
        self.page = HardwarePage(context)
        return self.page

    def shutdown(self) -> None:
        if hasattr(self, "page"):
            self.page.shutdown()


def create_plugin() -> LauncherPlugin:
    return HardwareInfoPlugin()
