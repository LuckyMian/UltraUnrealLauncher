"""可取消的独立插件编译窗口。"""

from pathlib import Path
import codecs
import json
import sys
from uuid import uuid4
from PySide6.QtCore import QProcess, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout
from .toolchain_config import recover_config
from .build_install import cleanup_build_install
from launcher.log_panel import ColorLogView


class BuildDialog(QDialog):
    installed = Signal(str)

    def __init__(self, engine_path, build_root, selected='', parent=None, context=None):
        super().__init__(parent)
        self.engine_path = engine_path
        self.context = context or self._find_context(parent)
        self.build_root = Path(build_root)
        self.cancelled = False
        self.worker_pid = None
        self.package_path = ''
        self.install_token = ''
        self.closing = False
        self.decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        self.setWindowTitle('独立编译插件 · Win64')
        self.resize(1000, 650)
        layout = QVBoxLayout(self)
        title = QLabel('编译插件')
        title.setObjectName('title')
        layout.addWidget(title)
        hint = QLabel('无需 UE 工程，自动创建临时宿主，编译 Editor 及 Win64 游戏模块。\n编译前按引擎版本自动选择本机 MSVC，缺失时提示安装组件；还需完整 C++ 源码和 Windows SDK。\n编译成功后自动覆盖当前引擎中的插件并刷新列表状态。')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        engine = QLabel('所用引擎：' + engine_path)
        engine.setWordWrap(True)
        layout.addWidget(engine)
        row = QHBoxLayout()
        self.source = QLineEdit(selected)
        self.source.setPlaceholderText('选择包含完整源码的插件文件夹')
        self.browse = QPushButton('浏览…')
        row.addWidget(self.source, 1)
        row.addWidget(self.browse)
        layout.addLayout(row)
        self.log = ColorLogView()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(12000)
        layout.addWidget(self.log, 1)
        self.state = QLabel('就绪。输出目录：' + str(self.build_root))
        self.state.setWordWrap(True)
        layout.addWidget(self.state)
        row = QHBoxLayout()
        self.start_button = QPushButton('开始编译')
        self.cancel_button = QPushButton('取消编译')
        self.cancel_button.setEnabled(False)
        self.open_button = QPushButton('打开构建目录')
        self.install_button = QPushButton('安装编译结果')
        self.install_button.setEnabled(False)
        close = QPushButton('关闭')
        for button in (self.start_button, self.cancel_button, self.install_button, self.open_button, close):
            row.addWidget(button)
        layout.addLayout(row)
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.read_output)
        self.process.finished.connect(self.process_finished)
        self.process.errorOccurred.connect(self.process_error)
        self.process.started.connect(self.worker_started)
        self.install_process = QProcess(self)
        self.install_process.finished.connect(self.install_finished)
        self.install_process.errorOccurred.connect(self.install_error)
        self.install_timer = QTimer(self)
        self.install_timer.setSingleShot(True)
        self.install_timer.timeout.connect(self.install_expired)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.expired)
        self.browse.clicked.connect(self.choose)
        self.start_button.clicked.connect(self.start)
        self.cancel_button.clicked.connect(self.cancel)
        self.install_button.clicked.connect(self.install_result)
        self.source.editingFinished.connect(self.find_existing_build)
        self.open_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.build_root))))
        close.clicked.connect(self.reject)
        self.find_existing_build()

    @staticmethod
    def _find_context(parent):
        current = parent
        while current is not None:
            if hasattr(current, 'context'):
                return current.context
            current = current.parentWidget() if hasattr(current, 'parentWidget') else None
        return None

    def _append_log(self, text, level=None):
        self.log.append_log(text, level, '引擎编译')
        if self.context is not None:
            self.context.append_log(text, level, '引擎编译')

    def find_existing_build(self):
        self.package_path = ''
        if self.source.text().strip():
            source = Path(self.source.text().strip()).resolve()
            records = sorted(self.build_root.glob('*/*/build.json'), key=lambda p: p.stat().st_mtime, reverse=True)
            for path in records:
                try:
                    record = json.loads(path.read_text(encoding='utf-8'))
                    if (record.get('status') == 'succeeded' and Path(record['source']).resolve() == source
                            and Path(record['engine']).resolve() == Path(self.engine_path).resolve()
                            and Path(record['package']).is_dir()):
                        self.package_path = record['package']
                        self.state.setText('已有编译成功的结果，可点击“安装编译结果”更新当前引擎。\n' + self.package_path)
                        break
                except (OSError, ValueError, KeyError, TypeError):
                    continue
        self.install_button.setEnabled(bool(self.package_path))

    def choose(self):
        selected = QFileDialog.getExistingDirectory(self, '选择源码插件文件夹', self.source.text())
        if selected:
            self.source.setText(selected)
            self.find_existing_build()

    def worker_started(self):
        self.worker_pid = self.process.processId()

    def busy(self, value):
        self.source.setEnabled(not value)
        self.browse.setEnabled(not value)
        self.start_button.setEnabled(not value)
        self.cancel_button.setEnabled(value)
        self.install_button.setEnabled(not value and bool(self.package_path))

    def start(self):
        if (self.process.state() != QProcess.ProcessState.NotRunning
                or self.install_process.state() != QProcess.ProcessState.NotRunning):
            return
        if not self.source.text().strip():
            self.state.setText('请先选择源码插件目录。')
            return
        self.cancelled = False
        self.worker_pid = None
        self.decoder.reset()
        self.package_path = ''
        self.log.clear()
        self.busy(True)
        self.state.setText('正在检查源码和 MSVC 工具链，首次构建可能需要较长时间。')
        self.process.start(sys.executable, ['-u', str(Path(__file__).with_name('compiler.py')),
                           self.engine_path, self.source.text().strip(), str(self.build_root)])
        self.timer.start(2 * 60 * 60 * 1000)

    def read_output(self):
        text = self.decoder.decode(bytes(self.process.readAllStandardOutput()))
        if text:
            self._append_log(text)
            if '执行：' in text and not self.cancelled:
                self.state.setText('正在编译，所选 MSVC 和输出目录见日志。')

    def process_finished(self, code, status):
        self.timer.stop()
        self.read_output()
        self.busy(False)
        if self.cancelled:
            self.state.setText('编译已取消，构建目录保留用于排错；原插件未修改。')
        elif code == 0 and status == QProcess.ExitStatus.NormalExit:
            for line in reversed(self.log.toPlainText().splitlines()):
                if line.startswith('UUL_BUILD_RESULT='):
                    try:
                        self.package_path = json.loads(line.split('=', 1)[1])['package']
                    except (ValueError, KeyError, TypeError):
                        pass
                    break
            self.install_button.setEnabled(bool(self.package_path))
            self.state.setText('编译成功，正在自动安装到当前引擎…' if self.package_path else '编译成功，但无法读取输出路径，请检查日志。')
        else:
            error = next((line.split('编译失败：', 1)[1] for line in reversed(self.log.toPlainText().splitlines())
                          if line.startswith('编译失败：')), '请查看日志中的错误；修复依赖或工具链后可重试。')
            self.state.setText(f'编译失败，退出码 {code}：{error}')
        if self.worker_pid is not None:
            try:
                recover_config(expected_pid=self.worker_pid)
            except Exception as exc:
                self._append_log('\u5de5\u5177\u94fe\u914d\u7f6e\u6062\u590d\u5931\u8d25\uff1a' + str(exc), 'ERROR')
                self.state.setText('工具链配置恢复失败，请查看日志并处理后再编译。')
                return
        if self.package_path and not self.closing:
            QTimer.singleShot(0, self.install_result)

    def install_result(self):
        if (self.closing or not self.package_path or self.process.state() != QProcess.ProcessState.NotRunning
                or self.install_process.state() != QProcess.ProcessState.NotRunning):
            return
        self.install_token = uuid4().hex
        self.busy(True)
        self.cancel_button.setEnabled(False)
        self.state.setText('正在校验编译结果并覆盖当前引擎中的插件…')
        self.install_process.start(sys.executable, [str(Path(__file__).with_name('worker.py')), 'install-build',
                                   self.engine_path, self.package_path, str(self.build_root), self.install_token])
        self.install_timer.start(300000)

    def cleanup_install(self):
        if self.install_token:
            cleanup_build_install(self.engine_path, self.install_token)
            self.install_token = ''

    def install_finished(self, code, status):
        self.install_timer.stop()
        output = bytes(self.install_process.readAllStandardOutput()).decode('utf-8-sig', errors='replace')
        stderr = bytes(self.install_process.readAllStandardError()).decode('utf-8-sig', errors='replace')
        try:
            self.cleanup_install()
            if self.closing:
                return
            data = json.loads(output)
            if code or status != QProcess.ExitStatus.NormalExit:
                raise ValueError(f"退出码 {code}：{data.get('error') or stderr or '安装进程异常退出'}")
            message = f"编译结果已安装：{data['id']}\n{data['path']}"
            self.state.setText(message)
            self._append_log(message)
            self.installed.emit(message)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.state.setText('编译成功，但安装失败：' + str(exc))
            if not self.closing:
                QMessageBox.warning(self, '编译结果安装失败', self.state.text())
        finally:
            self.busy(False)

    def install_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.install_timer.stop()
            self.busy(False)
            self.state.setText('安装进程无法启动：' + self.install_process.errorString())

    def install_expired(self):
        self.install_process.kill()
        self.state.setText('安装超时，正在恢复未完成的替换；请检查日志后重试。')

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.timer.stop()
            self.busy(False)
            self.state.setText('无法启动编译进程：' + self.process.errorString())

    def cancel(self):
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.cancelled = True
            self.process.kill()  # worker 的 Job 同步终止 UAT/UBT/编译器整个进程树。
            self.process.waitForFinished(3000)

    def expired(self):
        self.cancel()
        self.state.setText('编译超过 2 小时，已终止。日志与构建目录保留。')

    def done(self, result):
        self.closing = True
        self.timer.stop()
        self.cancel()
        self.install_timer.stop()
        if self.install_process.state() != QProcess.ProcessState.NotRunning:
            self.install_process.kill()
            self.install_process.waitForFinished(3000)
        try:
            self.cleanup_install()
        except (OSError, ValueError) as exc:
            self._append_log('\u5b89\u88c5\u6062\u590d\u5931\u8d25\uff0c\u6682\u5b58\u76ee\u5f55\u5df2\u4fdd\u7559\uff1a' + str(exc), 'ERROR')
        super().done(result)
