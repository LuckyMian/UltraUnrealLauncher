"""Publisher workbench: all filesystem/network work runs in a QProcess."""
import codecs
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import threading
from uuid import uuid4

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGridLayout,
    QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QScrollArea, QSpinBox, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)

from launcher.process_utils import ProcessTreeJob, terminate_process_tree

from .config_store import (
    ConfigStore,
    DEFAULT_REFERENCE_PROJECT_ROOT,
    LOCAL_PACK_DEFAULTS,
    PRESET_FIELDS,
    clean_reference_preset,
    default_reference_preset,
    export_preset_file,
    import_preset_file,
)
from .service import OssPublisherService
from .slimming.tab_widget import SlimmingTab


class _PathComboBox(QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setEditable(True)
        self.activated.connect(self._apply_selected_path)

    def _apply_selected_path(self, index):
        data = self.itemData(index)
        if isinstance(data, str) and data:
            self.setEditText(data)

    def text(self):
        current = self.currentText().strip()
        index = self.currentIndex()
        if index >= 0 and current == self.itemText(index).strip():
            data = self.itemData(index)
            if isinstance(data, str) and data:
                return data
        return current

    def setText(self, value):
        self.setEditText(str(value))

CREDENTIAL_NAMES = {
    'aliyun_oss': ('OSS_ACCESS_KEY_ID', 'OSS_ACCESS_KEY_SECRET', 'OSS_SECURITY_TOKEN'),
    'dogecloud': ('DOGECLOUD_ACCESS_KEY', 'DOGECLOUD_SECRET_KEY'),
}
SECRET_NAMES = CREDENTIAL_NAMES['aliyun_oss'] + CREDENTIAL_NAMES['dogecloud']


def redact_text(text, secrets):
    for value in sorted((s for s in secrets if s), key=len, reverse=True):
        text = text.replace(value, '[REDACTED]')
    return text


def redact_event(value, secrets):
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, dict):
        return {redact_text(key, secrets): redact_event(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_event(item, secrets) for item in value]
    return value


def configure_table(table, labels, widths):
    table.setColumnCount(len(labels))
    table.setHorizontalHeaderLabels(labels)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    table.horizontalHeader().setStretchLastSection(False)
    for index, width in enumerate(widths):
        table.setColumnWidth(index, width)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setAlternatingRowColors(True)


class PakContentsDialog(QDialog):
    """查看单个分包或分组内包含的文件列表，支持搜索与拖动列宽。"""

    def __init__(self, title, summary, entries, format_bytes, parent=None, trigger_files=None):
        if trigger_files is None and isinstance(parent, (list, tuple)):
            trigger_files, parent = parent, None
        super().__init__(parent)
        self.setWindowTitle(f'包内文件清单 · {title}')
        self.resize(860, 560)
        self._entries = list(entries)
        self._format_bytes = format_bytes
        self._trigger_files = list(trigger_files or [])
        self._trigger_paths = {str(item.get("path", "")).casefold() for item in self._trigger_files if isinstance(item, dict)}
        layout = QVBoxLayout(self)
        if self._trigger_files:
            summary = f"{summary}\n本次触发重建的变更文件：{len(self._trigger_files)} 个"
        info = QLabel(summary)
        info.setWordWrap(True)
        layout.addWidget(info)
        search_bar = QHBoxLayout()
        search_bar.addWidget(QLabel('筛选路径：'))
        self.search = QLineEdit()
        self.search.setPlaceholderText('输入路径或文件名关键词过滤…')
        self.search.textChanged.connect(self._render)
        search_bar.addWidget(self.search, 1)
        if self._trigger_files:
            self.changed_only = QCheckBox("仅显示本次变更文件")
            self.changed_only.toggled.connect(self._render)
            search_bar.addWidget(self.changed_only)
        else:
            self.changed_only = None
        self.count_label = QLabel()
        search_bar.addWidget(self.count_label)
        layout.addLayout(search_bar)
        self.table = QTableWidget()
        configure_table(self.table, ['包内文件路径', '大小'], [640, 140])
        layout.addWidget(self.table, 1)
        buttons = QHBoxLayout()
        buttons.addStretch()
        close_button = QPushButton('关闭')
        close_button.clicked.connect(self.accept)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)
        self._render()

    def _render(self):
        query = self.search.text().strip().casefold()
        filtered = [
            item for item in self._entries
            if (not query or query in str(item.get('path', '')).casefold())
            and (self.changed_only is None or not self.changed_only.isChecked() or str(item.get('path', '')).casefold() in self._trigger_paths)
        ]
        self.table.setRowCount(len(filtered))
        for row, item in enumerate(filtered):
            path_text = str(item.get('path', ''))
            size_val = item.get('size')
            size_text = self._format_bytes(size_val) if isinstance(size_val, int) else '—'
            path_item = QTableWidgetItem(path_text)
            path_item.setToolTip(path_text)
            size_item = QTableWidgetItem(size_text)
            self.table.setItem(row, 0, path_item)
            self.table.setItem(row, 1, size_item)
        total = len(self._entries)
        self.count_label.setText(f'显示 {len(filtered)} / {total} 项')


class WorkerJob(QObject):
    event_received = Signal(dict)
    completed = Signal(bool)
    busy_changed = Signal(bool)

    def __init__(self, parent=None, worker_path=None):
        super().__init__(parent)
        self.worker_path = Path(worker_path) if worker_path else Path(__file__).with_name('worker.py')
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        self.process.readyReadStandardOutput.connect(self._stdout)
        self.process.readyReadStandardError.connect(self._stderr)
        self.process.started.connect(self._started)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._process_error)
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self._timed_out)
        self.kill_timer = QTimer(self)
        self.kill_timer.setSingleShot(True)
        self.kill_timer.timeout.connect(self._force_kill_tree)
        self.busy = False
        self.last_result = None
        self.last_log_dir = None
        self._buffer = b''
        self._stderr_buffer = ''
        self._decoder = codecs.getincrementaldecoder('utf-8')('replace')
        self._secrets = []
        self._request = b''
        self._cancelled = False
        self._failed = False
        self._cancel_file = None
        self._timeout_ms = 0
        self._proc_lock = threading.Lock()
        self._proc_job: ProcessTreeJob | None = None
        self._proc_pid: int = 0

    LONG_OPERATIONS = frozenset({
        'publish', 'upload_local', 'pack', 'pack_dry_run', 'dry_run', 'scan', 'diff', 'verify',
        'pack_and_publish', 'pack-and-publish', 'build_editor', 'cook', 'stage',
        'clean_cooked', 'slim_execute', 'slim_restore', 'slim_cleanup_svn',
    })
    DEFAULT_LONG_TIMEOUT_MS = 7_200_000
    DEFAULT_SHORT_TIMEOUT_MS = 300_000

    @classmethod
    def resolve_timeout_ms(cls, operation, timeout_ms=None):
        if timeout_ms is not None:
            return int(timeout_ms)
        return cls.DEFAULT_LONG_TIMEOUT_MS if operation in cls.LONG_OPERATIONS else cls.DEFAULT_SHORT_TIMEOUT_MS

    def _refresh_timeout(self):
        if self.busy and not self._cancelled and not self._failed and self._timeout_ms > 0:
            self.timeout.start(self._timeout_ms)

    def start(self, operation, params, project_root, credentials=None, timeout_ms=None):
        if self.busy:
            raise RuntimeError('已有任务运行中')
        self.last_result = None
        self._buffer = b''
        self._stderr_buffer = ''
        self._decoder.reset()
        self._failed = self._cancelled = False
        env = QProcessEnvironment.systemEnvironment()
        self._secrets = [env.value(key) for key in SECRET_NAMES if env.value(key)]
        for key, value in (credentials or {}).items():
            if key in SECRET_NAMES and value:
                env.insert(key, value)
                self._secrets.append(value)
        env.insert('PYTHONUTF8', '1')
        task_id = datetime.now().strftime('%Y%m%d-%H%M%S-') + uuid4().hex[:8]
        self.last_log_dir = Path(project_root) / 'logs/oss_publisher' / task_id
        self._cancel_file = self.last_log_dir / 'cancel.requested'
        env.insert('RELEASETOOSS_CANCEL_FILE', str(self._cancel_file))
        self.process.setProcessEnvironment(env)
        request = {'operation': operation, 'task_id': task_id,
                   'log_file': str(self.last_log_dir / 'worker.log'), 'params': params}
        self._request = json.dumps(request, ensure_ascii=False).encode('utf-8')
        self.busy = True
        self.busy_changed.emit(True)
        self._timeout_ms = self.resolve_timeout_ms(operation, timeout_ms)
        self.timeout.start(self._timeout_ms)
        self.process.start(sys.executable, [str(self.worker_path)])

    def _release_proc_job(self):
        with self._proc_lock:
            job = self._proc_job
            self._proc_job = None
            self._proc_pid = 0
        if job is not None:
            job.close()

    def _force_kill_tree(self):
        with self._proc_lock:
            job = self._proc_job
            pid = self._proc_pid
            self._proc_job = None
            self._proc_pid = 0
        if pid <= 0:
            try:
                pid = int(self.process.processId() or 0)
            except Exception:
                pid = 0
        if pid > 0 or job is not None:
            terminate_process_tree(pid, job=job)
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.kill()

    def _touch_cancel_file(self) -> bool:
        cancel_file = self._cancel_file
        if cancel_file is None:
            return False
        try:
            cancel_file.parent.mkdir(parents=True, exist_ok=True)
            cancel_file.touch()
            return True
        except OSError:
            return False

    def request_cancel_external(self, *, force: bool = False):
        """跨线程安全取消入口：可从主线程安全触发取消文件，force=True 时直接清剿整棵进程树。"""
        self._cancelled = True
        self._touch_cancel_file()
        if force:
            with self._proc_lock:
                job = self._proc_job
                pid = self._proc_pid
                self._proc_job = None
                self._proc_pid = 0
            if pid > 0 or job is not None:
                terminate_process_tree(pid, job=job)

    def _started(self):
        pid = int(self.process.processId() or 0)
        if pid > 0:
            job = ProcessTreeJob()
            job.assign_pid(pid)
            with self._proc_lock:
                old_job = self._proc_job
                self._proc_job = job
                self._proc_pid = pid
            if old_job is not None:
                old_job.close()
        self.process.write(self._request)
        self._request = b''
        self.process.closeWriteChannel()

    def _local_event(self, message, code='ERR_WORKER'):
        self.event_received.emit({'event': 'error', 'code': code,
                                  'message': redact_text(message, self._secrets)})

    def _stdout(self):
        self._buffer += bytes(self.process.readAllStandardOutput())
        if len(self._buffer) > 64 << 20:
            self._failed = True
            self._local_event('后台输出超出限制')
            self.cancel()
            self._buffer = b''
            return
        while b'\n' in self._buffer:
            line, self._buffer = self._buffer.split(b'\n', 1)
            if line.strip():
                try:
                    event = redact_event(json.loads(line.decode('utf-8')), self._secrets)
                    if not isinstance(event, dict) or 'event' not in event:
                        raise ValueError('事件格式无效')
                    if event['event'] == 'result':
                        self.last_result = event
                    elif event['event'] == 'error':
                        self._failed = True
                    elif event['event'] in ('progress', 'log', 'phase'):
                        self._refresh_timeout()
                    self.event_received.emit(event)
                except (ValueError, UnicodeError):
                    self._failed = True
                    self._local_event('后台输出不是有效的 UTF-8 JSON 事件')

    def _stderr(self):
        self._stderr_buffer += self._decoder.decode(bytes(self.process.readAllStandardError()))
        while '\n' in self._stderr_buffer:
            message, self._stderr_buffer = self._stderr_buffer.split('\n', 1)
            self._stderr_line(message)
        if len(self._stderr_buffer) > 4 << 20:
            self._stderr_buffer = ''
            self._failed = True
            self._local_event('后台错误输出超出限制')
            self.cancel()

    def _stderr_line(self, message):
        if message:
            self.event_received.emit({'event': 'log', 'level': 'WARNING',
                                      'message': redact_text(message, self._secrets)})

    def _process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self._failed = True
            self._local_event('无法启动后台任务：' + self.process.errorString())
            self._finish(False)

    def _finished(self, code, status):
        self._stdout()
        self._stderr()
        self._stderr_line(self._stderr_buffer + self._decoder.decode(b'', final=True))
        self._stderr_buffer = ''
        if self._buffer.strip():
            self._failed = True
            self._local_event('后台输出不完整')
            self._buffer = b''
        ok = code == 0 and status == QProcess.ExitStatus.NormalExit and not self._failed and not self._cancelled and bool(self.last_result and self.last_result.get('ok'))
        if not ok and not self._failed and not self._cancelled:
            self._local_event(f'后台任务异常结束（退出码 {code}）')
        self._finish(ok)

    def _finish(self, ok):
        if not self.busy:
            self._release_proc_job()
            return
        self.timeout.stop()
        self.kill_timer.stop()
        self._release_proc_job()
        self.busy = False
        self._request = b''
        self.busy_changed.emit(False)
        self.completed.emit(ok)

    def _timed_out(self):
        self._failed = True
        self._local_event('任务超时，已停止；可重试，已上传对象会自动复用', 'ERR_TIMEOUT')
        self.cancel()

    def cancel(self):
        if self.busy and not self._cancelled:
            self._cancelled = True
            # Windows console workers do not receive a portable SIGTERM from
            # QProcess. Let the real worker unwind its private snapshots first.
            if not self._touch_cancel_file():
                self._force_kill_tree()
                return
            self.kill_timer.start(3000)

    def shutdown(self):
        self.timeout.stop()
        self.kill_timer.stop()
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self._cancelled = True
            self._touch_cancel_file()
            if not self.process.waitForFinished(1500):
                self._force_kill_tree()
                self.process.waitForFinished(2000)
        self._finish(False)
        self._secrets.clear()


class OssPublisherPage(QWidget):
    def __init__(self, context, storage=None, parent=None):
        super().__init__(parent)
        self.context = context
        self.config = ConfigStore(storage)
        self.dialogs = []
        self.manifest = None
        self.fields = {}
        self.credential_fields = {}
        self.credential_labels = {}
        self.pack_fields = {}
        self._preset_id = ''
        self._loading_preset = False
        self._closing = False
        self._last_error = ''
        self._auto_release_dir = ''
        self._auto_project_name = ''
        self._auto_preset_name = ''
        self._auto_engine_dir = ''
        self._toolchain_rows = []
        self._missing_editor_target_seen = False
        self._engine_process = None
        self._engine_timer = QTimer(self)
        self._engine_timer.setSingleShot(True)
        self._engine_timer.timeout.connect(self._engine_discovery_timeout)
        self._engine_buffer = b''
        self.job = WorkerJob(self)
        self.job.event_received.connect(self._event)
        self.job.busy_changed.connect(self._busy)
        self.job.completed.connect(self._completed)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(36, 32, 36, 32)
        layout.setSpacing(16)
        title = QLabel('OSS 发布管理')
        title.setObjectName('title')
        layout.addWidget(title)
        description = QLabel('面向 UE Windows 打包产物，支持无头 Cook、三档分包（FULL / PATCH / COMPACT）、自动版本及阿里云 OSS / 多吉云（DogeCloud）存储与 CDN 原子发布。')
        description.setObjectName('description')
        description.setWordWrap(True)
        layout.addWidget(description)
        self.notice = QLabel('本地模式可离线演练；真实发布前请核对工程、渠道和目标存储。')
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)

        preset_row = QHBoxLayout()
        self.presets = QComboBox()
        self.presets.currentIndexChanged.connect(self._select_preset)
        preset_row.addWidget(self.presets, 1)
        self.preset_buttons = []
        for text, callback in [('新建预设', self.new_preset),
                               ('从参考预设新建…', self.open_create_from_reference_dialog),
                               ('参考预设设置…', self.open_reference_preset_dialog),
                               ('保存预设', self.save_preset),
                               ('另存为预设…', self.export_preset), ('从文件读取预设…', self.import_preset),
                               ('删除预设', self.delete_preset)]:
            button = QPushButton(text)
            button.clicked.connect(callback)
            self.preset_buttons.append(button)
            preset_row.addWidget(button)
        layout.addLayout(preset_row)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)

        local_tab = QWidget()
        local_tab.setObjectName('moduleCard')
        local_layout = QVBoxLayout(local_tab)
        local_form = QFormLayout()

        self.fields['svn_url'] = QLineEdit()
        self.fields['svn_url'].setPlaceholderText('例如 svn://... 或 https://...（为空时自动尝试从本地 .svn 读取）')
        svn_row = QHBoxLayout()
        svn_row.addWidget(self.fields['svn_url'], 1)
        self.read_svn_url_button = QPushButton('从工程读取')
        self.read_svn_url_button.setToolTip('从当前 UE 工程目录的 .svn 元数据读取 SVN 仓库地址')
        self.read_svn_url_button.clicked.connect(lambda: self._read_svn_url_from_project(silent=False))
        svn_row.addWidget(self.read_svn_url_button)
        local_form.addRow('SVN 仓库地址', svn_row)
        self.pack_fields['svn_url'] = self.fields['svn_url']

        self.fields['project_root'] = QLineEdit()
        project_row = QHBoxLayout()
        project_row.addWidget(self.fields['project_root'], 1)
        browse_project = QPushButton('浏览…')
        browse_project.clicked.connect(lambda: self._browse(self.fields['project_root']))
        project_row.addWidget(browse_project)
        local_form.addRow('UE 工程根目录', project_row)
        self.pack_fields['project_root'] = self.fields['project_root']

        self.fields['release_dir'] = QLineEdit()
        release_row = QHBoxLayout()
        release_row.addWidget(self.fields['release_dir'], 1)
        browse_release = QPushButton('浏览…')
        browse_release.clicked.connect(lambda: self._browse(self.fields['release_dir'], manual=True))
        release_row.addWidget(browse_release)
        reset_release = QPushButton('恢复默认')
        reset_release.clicked.connect(self._reset_release_dir)
        release_row.addWidget(reset_release)
        self.release_default_button = reset_release
        local_form.addRow('Release 目录', release_row)
        self.pack_fields['release_dir'] = self.fields['release_dir']

        for key, label in [('build_dir', '打包输出目录，可留空'), ('cooked_dir', 'Cooked 目录，可留空')]:
            edit = self._edit(key)
            self.pack_fields[key] = edit
            row = QHBoxLayout()
            row.addWidget(edit, 1)
            browse = QPushButton('浏览…')
            browse.clicked.connect(lambda _checked=False, target=edit: self._browse(target, manual=True))
            row.addWidget(browse)
            local_form.addRow(label, row)

        self.fields['engine_dir'] = _PathComboBox()
        self.pack_fields['engine_dir'] = self.fields['engine_dir']
        engine_row = QHBoxLayout()
        engine_row.addWidget(self.fields['engine_dir'], 1)
        self.refresh_engine_button = QPushButton('刷新引擎')
        self.refresh_engine_button.clicked.connect(self._refresh_engines)
        engine_row.addWidget(self.refresh_engine_button)
        browse_engine = QPushButton('浏览…')
        browse_engine.clicked.connect(lambda: self._browse(self.fields['engine_dir'], manual=True))
        engine_row.addWidget(browse_engine)
        local_form.addRow('UE 引擎目录', engine_row)
        self.engine_status = QLabel('正在读取「引擎管理」列表…')
        self.engine_status.setWordWrap(True)
        local_form.addRow('', self.engine_status)

        unrealpak = self._edit('unrealpak_path')
        self.pack_fields['unrealpak_path'] = unrealpak
        unrealpak_row = QHBoxLayout()
        unrealpak_row.addWidget(unrealpak, 1)
        browse_unrealpak = QPushButton('浏览…')
        browse_unrealpak.clicked.connect(lambda: self._browse_file(unrealpak, manual=True))
        unrealpak_row.addWidget(browse_unrealpak)
        local_form.addRow('UnrealPak.exe，可选覆盖', unrealpak_row)

        self.pack_mode = QComboBox()
        self.pack_mode.addItem('IoStore', 'io')
        self.pack_mode.addItem('经典 Pak', 'pak')
        self.cook_config = QComboBox()
        self.cook_config.addItems(['Shipping', 'Development'])
        self.msvc_version = QComboBox()
        self.msvc_version.addItem('自动（按引擎规则推荐）', '')
        self.shader_sm6 = QCheckBox('SM6 (DX12 现代显卡)')
        self.shader_sm6.setChecked(True)
        self.shader_sm5 = QCheckBox('SM5 (DX11/兼容)')
        self.shader_sm5.setChecked(False)
        self.shader_project = QCheckBox('沿用工程设置')
        self.shader_project.setToolTip('读取 UE 工程的目标着色器配置')
        self.shader_project.toggled.connect(self._use_project_shader_formats)
        self.shader_sm6.toggled.connect(lambda checked: self._ensure_shader_format(self.shader_sm6, checked))
        self.shader_sm5.toggled.connect(lambda checked: self._ensure_shader_format(self.shader_sm5, checked))
        shader_row = QHBoxLayout()
        shader_row.setContentsMargins(0, 0, 0, 0)
        shader_row.addWidget(self.shader_sm6)
        shader_row.addWidget(self.shader_sm5)
        shader_row.addWidget(self.shader_project)
        shader_row.addStretch()
        self.split_pak_size_mb = QSpinBox()
        self.split_pak_size_mb.setRange(0, 4095)
        self.split_pak_size_mb.setValue(LOCAL_PACK_DEFAULTS['split_pak_size_mb'])
        self.io_compression_format = self._edit('io_compression_format')
        self.pack_fields['io_compression_format'] = self.io_compression_format
        self.bloat_warn_patch_count = QSpinBox()
        self.bloat_warn_patch_count.setRange(0, 1000000)
        self.bloat_warn_patch_count.setValue(LOCAL_PACK_DEFAULTS['bloat_warn_patch_count'])
        self.bloat_warn_ratio_pct = QSpinBox()
        self.bloat_warn_ratio_pct.setRange(0, 100)
        self.bloat_warn_ratio_pct.setValue(LOCAL_PACK_DEFAULTS['bloat_warn_ratio_pct'])
        local_form.addRow('打包格式', self.pack_mode)
        local_form.addRow('分包上限 MB', self.split_pak_size_mb)
        local_form.addRow('IoStore 压缩格式', self.io_compression_format)
        local_form.addRow('Cook 配置档', self.cook_config)
        local_form.addRow('着色器格式', shader_row)
        local_form.addRow('MSVC 工具链', self.msvc_version)
        local_form.addRow('补丁包提醒阈值', self.bloat_warn_patch_count)
        local_form.addRow('膨胀率提醒阈值 %', self.bloat_warn_ratio_pct)
        self.clean_cooked_before_full_cook = QCheckBox('全量 Cook 前自动清空旧 Cooked 目录')
        self.clean_cooked_before_full_cook.setChecked(LOCAL_PACK_DEFAULTS['clean_cooked_before_full_cook'])
        self.clean_cooked_before_full_cook.setToolTip('执行全量 Cook 或含 Cook 的 Stage 前，自动清空目标平台 Saved/Cooked 目录与旧哈希缓存，防止体积持续累加')
        self.prune_orphan_cooked_after_stage = QCheckBox('Stage 后自动清理孤立 Cooked 残留')
        self.prune_orphan_cooked_after_stage.setChecked(LOCAL_PACK_DEFAULTS['prune_orphan_cooked_after_stage'])
        self.prune_orphan_cooked_after_stage.setToolTip('执行 Build+Stage 生成最新 UFS 清单后，自动删除 Saved/Cooked 中已废弃的孤立资产文件，保留 Metadata 与增量缓存')
        self.recook_after_cold_ddc = QCheckBox('冷 DDC 时自动热复 Cook（锁定基线）')
        self.recook_after_cold_ddc.setChecked(LOCAL_PACK_DEFAULTS['recook_after_cold_ddc'])
        self.recook_after_cold_ddc.setToolTip(
            '首次/全量 Cook 若检测到冷 DDC 现场构建 StaticMesh 或编译 Shader，自动跳过 C++ 编译补跑一次热 DDC 复 Cook，避免后续再打包时因冷/热 DDC 序列化差异触发海量分包假变更'
        )
        cook_clean_row = QHBoxLayout()
        cook_clean_row.setContentsMargins(0, 0, 0, 0)
        cook_clean_row.addWidget(self.clean_cooked_before_full_cook)
        cook_clean_row.addWidget(self.prune_orphan_cooked_after_stage)
        cook_clean_row.addStretch()
        local_form.addRow('Cooked 防膨胀', cook_clean_row)
        local_form.addRow('冷 DDC 防假变更', self.recook_after_cold_ddc)
        local_layout.addLayout(local_form)
        cooked_cache_row = QHBoxLayout()
        cooked_cache_row.setContentsMargins(0, 0, 0, 0)
        self.cooked_cache_status = QLabel('Cooked 缓存：尚未扫描（点击右侧按钮查看或清理 Saved/Cooked）')
        self.cooked_cache_status.setWordWrap(True)
        cooked_cache_row.addWidget(self.cooked_cache_status, 1)
        self.inspect_cooked_button = QPushButton('扫描 Cooked 体积')
        self.inspect_cooked_button.clicked.connect(lambda: self.run_operation('inspect_cooked'))
        cooked_cache_row.addWidget(self.inspect_cooked_button)
        self.clean_cooked_button = QPushButton('清理 Cooked 缓存…')
        self.clean_cooked_button.clicked.connect(self._confirm_and_clean_cooked)
        cooked_cache_row.addWidget(self.clean_cooked_button)
        local_layout.addLayout(cooked_cache_row)
        self.bloat_status = QLabel('包体健康度：尚未读取 PakManifest.json')
        self.bloat_status.setWordWrap(True)
        local_layout.addWidget(self.bloat_status)
        self.compact_button = QPushButton('切换为瘦身合包 (COMPACT)')
        self.compact_button.clicked.connect(lambda: self.pack_strategy.setCurrentIndex(self.pack_strategy.findData('compact')))
        self.compact_button.setVisible(False)
        local_layout.addWidget(self.compact_button)
        self.allow_shadowed_deletes = QCheckBox('允许覆盖删除（仅本次）')
        self.allow_shadowed_deletes.setToolTip('不写入预设，仅对当前打包任务生效')
        local_layout.addWidget(self.allow_shadowed_deletes)

        publish_tab = QWidget()
        publish_tab.setObjectName('moduleCard')
        form = QFormLayout(publish_tab)
        for key, label in [('preset_name', '预设名称'), ('project_name', '工程名'), ('version', '版本号'), ('release_notes', '发布说明')]:
            edit = self._edit(key)
            form.addRow(label, edit)
        self.fields['preset_name'].setPlaceholderText('默认使用工程名')
        self.fields['version'].setPlaceholderText('留空则自动读取 PakManifest.json')
        self.channel = QComboBox()
        self.channel.setEditable(True)
        self.channel.addItems(['stable', 'beta', 'canary'])
        self.concurrency = QSpinBox()
        self.concurrency.setRange(1, 64)
        self.concurrency.setValue(4)
        row = QHBoxLayout()
        row.addWidget(self.channel, 1)
        row.addWidget(QLabel('并发数'))
        row.addWidget(self.concurrency)
        form.addRow('渠道', row)
        self.skip_latest = QCheckBox('仅预发（不更新 latest.json）')
        self.force = QCheckBox('强制覆盖同版本')
        self.force.toggled.connect(self._confirm_force)
        row = QHBoxLayout()
        row.addWidget(self.skip_latest)
        row.addWidget(self.force)
        form.addRow(row)

        storage_tab = QWidget()
        storage_tab.setObjectName('moduleCard')
        storage_form = QGridLayout(storage_tab)
        storage_mode_row = QHBoxLayout()
        self.local_mode = QCheckBox('本地存储（FSStore）')
        self.cloud_mode = QCheckBox('云端存储（多吉云 / 阿里云 OSS）')
        self.cloud_mode.setChecked(True)
        storage_mode_row.addWidget(self.local_mode)
        storage_mode_row.addWidget(self.cloud_mode)
        storage_mode_row.addStretch(1)
        storage_form.addLayout(storage_mode_row, 0, 0, 1, 4)
        self.storage_provider = QComboBox()
        self.storage_provider.addItem('多吉云 (DogeCloud)', 'dogecloud')
        self.storage_provider.addItem('阿里云 OSS', 'aliyun_oss')
        storage_form.addWidget(QLabel('存储服务商'), 1, 0)
        storage_form.addWidget(self.storage_provider, 1, 1, 1, 3)
        storage_fields = [('endpoint', 'OSS Endpoint'), ('region', 'Region'), ('bucket', 'Bucket'), ('prefix', '工程 Prefix'), ('cdn_base_url', 'CDN 下载地址'), ('local_store_dir', '本地存储目录'), ('latest_cache_control', '入口缓存策略')]
        for index, (key, label) in enumerate(storage_fields):
            row, column = 2 + index // 2, (index % 2) * 2
            storage_form.addWidget(QLabel(label), row, column)
            storage_form.addWidget(self._edit(key), row, column + 1)
        self.credential_hint = QLabel()
        self.credential_hint.setWordWrap(True)
        storage_form.addWidget(self.credential_hint, 6, 0, 1, 4)
        remote_bar = QHBoxLayout()
        remote_bar.addWidget(QLabel('远端维护'))
        remote_prune_button = QPushButton('远端瘦身（仅留最新版）…')
        remote_prune_button.clicked.connect(lambda: self._open_remote_dialog('prune'))
        remote_delete_button = QPushButton('移除远端文件…')
        remote_delete_button.clicked.connect(lambda: self._open_remote_dialog('delete'))
        remote_bar.addWidget(remote_prune_button)
        remote_bar.addWidget(remote_delete_button)
        remote_bar.addStretch(1)
        storage_form.addLayout(remote_bar, 7, 0, 1, 4)
        labels = {'aliyun_oss': ('临时 Key ID', '临时 Secret', '临时 Token'),
                  'dogecloud': ('临时 Access Key', '临时 Secret Key')}
        base_rows = {'aliyun_oss': 8, 'dogecloud': 10}
        for provider, names in CREDENTIAL_NAMES.items():
            for index, (key, label) in enumerate(zip(names, labels[provider])):
                edit = QLineEdit()
                edit.setEchoMode(QLineEdit.EchoMode.Password)
                self.credential_fields[key] = edit
                self.credential_labels[key] = QLabel(label)
                row, column = base_rows[provider] + index // 2, (index % 2) * 2
                storage_form.addWidget(self.credential_labels[key], row, column)
                storage_form.addWidget(edit, row, column + 1)
        storage_form.setColumnStretch(1, 1)
        storage_form.setColumnStretch(3, 1)
        storage_form.setRowStretch(11, 1)

        self.slimming_tab = SlimmingTab(
            self.context,
            self._slimming_target_info,
            lambda parent=None: WorkerJob(parent),
            parent=self,
        )

        self.tabs.addTab(local_tab, '本地打包')
        self.tabs.addTab(publish_tab, '发布参数')
        self.tabs.addTab(storage_tab, '存储与凭证')
        self.tabs.addTab(self.slimming_tab, '项目瘦身')
        self.tabs.currentChanged.connect(
            lambda idx: self.slimming_tab.sync_context_display() if self.tabs.widget(idx) is self.slimming_tab else None
        )
        self.tabs.setCurrentIndex(0)

        strategy_bar = QHBoxLayout()
        strategy_bar.addWidget(QLabel('打包模式'))
        self.pack_strategy = QComboBox()
        self.pack_strategy.addItem('PATCH（增量补丁 · +0.01）', 'patch')
        self.pack_strategy.addItem('COMPACT（瘦身合包 · +0.1）', 'compact')
        self.pack_strategy.addItem('FULL（全量重排 · +1.0）', 'full')
        strategy_bar.addWidget(self.pack_strategy)
        self.version_preview_label = QLabel()
        self.version_preview_label.setWordWrap(True)
        strategy_bar.addWidget(self.version_preview_label, 1)
        layout.addLayout(strategy_bar)

        self.table = QTableWidget()
        configure_table(self.table, ['分包/分组 ID', '类型/模式', '文件数', '体积', '状态/说明'], [220, 110, 80, 110, 240])
        self.table.setMinimumHeight(150)
        self.table.cellDoubleClicked.connect(self._show_group)
        layout.addWidget(self.table)

        operations = QGridLayout()
        self.actions = {}
        operation_buttons = [
            ('build_editor', '编译工程 (Editor)'), ('cook_full', '全量 Cook'), ('cook_incremental', '增量 Cook'), ('stage', '构建运行时 (Build+Stage)'), ('pack_dry_run', '打包预览 (Dry-Run)'),
            ('pack', '仅本地打包'), ('pack_and_publish', '打包并发布'), ('scan', '预检扫描'), ('diff', '双版本 Diff'),
            ('dry_run', '试运行 (Dry-Run)'), ('publish', '开始发布'), ('verify', '远端校验 (Verify)'),
            ('upload_local', '本地版本补传到云端'),
        ]
        for index, (key, text) in enumerate(operation_buttons):
            button = QPushButton(text)
            button.clicked.connect(lambda checked=False, op=key: self.run_operation(op))
            if key == 'cook_full':
                button.setToolTip('强制重新 Cook 工程资产')
            elif key == 'cook_incremental':
                button.setToolTip('复用 UE 判定有效的 Cooked 文件，失效时由 UE 转为全量')
            self.actions[key] = button
            operations.addWidget(button, index // 4, index % 4)
        self.cancel_button = QPushButton('取消任务')
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.job.cancel)
        cancel_index = len(operation_buttons)
        operations.addWidget(self.cancel_button, cancel_index // 4, cancel_index % 4)
        layout.addLayout(operations)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        layout.addWidget(self.progress)
        self._log_buffer = []
        open_logs = QPushButton('打开日志目录')
        open_logs.clicked.connect(self.open_logs)
        layout.addWidget(open_logs)

        self.fields['latest_cache_control'].setText('public, max-age=30, must-revalidate')
        self.local_mode.toggled.connect(self._storage_mode)
        self.cloud_mode.toggled.connect(self._storage_mode)
        self.storage_provider.currentIndexChanged.connect(self._storage_mode)
        self.fields['project_root'].textChanged.connect(self._project_root_changed)
        self.fields['release_dir'].textChanged.connect(self._release_dir_changed)
        self.pack_strategy.currentIndexChanged.connect(
            lambda _index: None if self._loading_preset else self.refresh_version_preview()
        )
        self._refresh_presets()
        self._storage_mode()
        self._local_pack_mode()
        self._refresh_engines()
        if self.config.storage_error:
            self.notice.setText('配置文件损坏，原文件已保留。请修复或移走后重新打开页面；当前仍可手动填写并操作。')

    def _open_remote_dialog(self, mode):
        from .remote_dialog import RemoteMaintenanceDialog
        dialog = RemoteMaintenanceDialog(mode, self, self)
        self.dialogs.append(dialog)
        dialog.finished.connect(lambda _result: self._forget_dialog(dialog))
        dialog.show()
        return dialog

    def _project_name_from_root(self, root: str) -> str:
        path = Path(root).expanduser()
        projects = sorted(path.glob('*.uproject'), key=lambda item: item.name.casefold()) if path.is_dir() else []
        return projects[0].stem if projects else (path.name if str(root).strip() else '')

    def _read_svn_url_from_project(self, *, silent: bool = False):
        root_text = self.fields['project_root'].text().strip() if 'project_root' in self.fields else ''
        if not root_text:
            if not silent:
                self.notice.setText('请先填写 UE 工程根目录，再读取 SVN 仓库地址。')
            return ''
        root = Path(root_text).expanduser()
        if not (root / '.svn').is_dir():
            if not silent:
                self.notice.setText('当前 UE 工程目录未检测到 .svn，无法自动读取仓库地址，请手动填写。')
            return ''
        try:
            from .slimming.vcs_backend import SvnSlimBackend
            info = SvnSlimBackend().get_info(root)
            url = str(info.get('url') or '').strip()
        except Exception as exc:
            if not silent:
                self.notice.setText(f'读取 SVN 仓库地址失败：{exc}')
            return ''
        if url:
            self.fields['svn_url'].setText(url)
            if not silent:
                self.notice.setText(f'已从工程目录读取 SVN 仓库地址：{url}')
        elif not silent:
            self.notice.setText('未能从当前工程目录解析到 SVN 仓库地址，请手动填写。')
        return url

    def _project_root_changed(self, text):
        if self._loading_preset:
            return
        root = text.strip()
        project_name = self._project_name_from_root(root)
        current_project = self.fields['project_name'].text().strip()
        if project_name and (not current_project or current_project == self._auto_project_name):
            self.fields['project_name'].setText(project_name)
            self._auto_project_name = project_name
        preset_name = self.fields['preset_name'].text().strip()
        old_defaults = {'新工程预设', '未命名预设', '默认使用工程名'}
        if project_name and (not preset_name or preset_name in old_defaults or preset_name == self._auto_preset_name):
            self.fields['preset_name'].setText(project_name)
            self._auto_preset_name = project_name
        if root:
            auto_release = str(Path(root).expanduser() / 'Release')
            current_release = self.fields['release_dir'].text().strip()
            if not current_release or current_release == self._auto_release_dir:
                self._auto_release_dir = auto_release
                self.fields['release_dir'].setText(auto_release)
            if 'svn_url' in self.fields and not self.fields['svn_url'].text().strip():
                if (Path(root).expanduser() / '.svn').is_dir():
                    self._read_svn_url_from_project(silent=True)
        self._match_project_engine()
        self.refresh_bloat_status()

    def _release_dir_changed(self, text):
        if self._loading_preset:
            return
        value = text.strip()
        if value and value != self._auto_release_dir:
            self._auto_release_dir = ''
        self.refresh_bloat_status()

    def _reset_release_dir(self):
        root = self.fields['project_root'].text().strip()
        if root:
            self._auto_release_dir = str(Path(root).expanduser() / 'Release')
            self.fields['release_dir'].setText(self._auto_release_dir)
        else:
            self.fields['release_dir'].clear()
            self._auto_release_dir = ''

    def _match_project_engine(self):
        root = self.fields['project_root'].text().strip()
        if not root:
            return
        current = self.fields['engine_dir'].text().strip()
        if current and current != self._auto_engine_dir:
            return
        try:
            from .engine_resolver import match_engine_for_project
            result = match_engine_for_project(root, getattr(self, '_engine_rows', []))
        except (OSError, ValueError) as exc:
            self.engine_status.setText(f'引擎匹配失败：{exc}')
            return
        if result.engine:
            path = result.engine.get('path', '')
            self._auto_engine_dir = path
            self.fields['engine_dir'].setText(path)
            self.engine_status.setText(f'已从「引擎管理」自动匹配：{result.message}')
        else:
            self.engine_status.setText(f'{result.message}；可从下拉列表选择或点击「浏览…」手动设置。')

    def _select_msvc_value(self, value):
        target = str(value or '').strip()
        index = self.msvc_version.findData(target)
        if index < 0 and target:
            self.msvc_version.addItem(f'{target}（当前未检测到）', target)
            index = self.msvc_version.count() - 1
        self.msvc_version.setCurrentIndex(max(index, 0))

    def _set_toolchain_rows(self, rows):
        self._toolchain_rows = [row for row in rows if isinstance(row, dict) and row.get('version')]
        current = str(self.msvc_version.currentData() or '').strip()
        self.msvc_version.blockSignals(True)
        self.msvc_version.clear()
        self.msvc_version.addItem('自动（按引擎规则推荐）', '')
        seen = set()
        for row in self._toolchain_rows:
            compiler = str(row.get('compiler') or '')
            version = str(row.get('version') or '')
            family = str(row.get('family') or '')
            value = f'{compiler}|{version}' if compiler else version
            if value in seen:
                continue
            seen.add(value)
            suffix = f' (目录 {family})' if family and family != version else ''
            label = f'{compiler} · MSVC {version}{suffix}' if compiler else f'MSVC {version}{suffix}'
            self.msvc_version.addItem(label, value)
        self._select_msvc_value(current)
        self.msvc_version.blockSignals(False)

    def _set_engine_rows(self, rows, auto_match=True):
        self._engine_rows = [row for row in rows if isinstance(row, dict) and row.get('path')]
        current = self.fields['engine_dir'].text().strip()
        self.fields['engine_dir'].blockSignals(True)
        self.fields['engine_dir'].clear()
        for row in self._engine_rows:
            self.fields['engine_dir'].addItem(f"UE {row.get('version', '未知')} — {row.get('path', '')}", row.get('path', ''))
        self.fields['engine_dir'].setEditText(current)
        self.fields['engine_dir'].blockSignals(False)
        if auto_match:
            self._match_project_engine()

    def _refresh_engines(self):
        if self._closing:
            return
        from .engine_resolver import load_uul_manual_engines
        self._set_engine_rows(load_uul_manual_engines())
        self.engine_status.setText('正在后台扫描「引擎管理」已注册引擎…')
        self._engine_timer.stop()
        if self._engine_process is not None and self._engine_process.state() != QProcess.ProcessState.NotRunning:
            pid = int(self._engine_process.processId() or 0)
            if pid > 0:
                terminate_process_tree(pid)
            self._engine_process.kill()
            self._engine_process.waitForFinished(500)
        self._engine_buffer = b''
        self._engine_process = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert('PYTHONUTF8', '1')
        self._engine_process.setProcessEnvironment(env)
        project_root = getattr(self.context, 'project_root', None)
        if project_root:
            self._engine_process.setWorkingDirectory(str(project_root))
        self._engine_process.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        self._engine_process.readyReadStandardOutput.connect(self._engine_buffer_update)
        self._engine_process.finished.connect(self._engine_discovery_finished)
        self._engine_process.start(sys.executable, [str(Path(__file__).with_name('engine_resolver.py')), 'discover'])
        self._engine_timer.start(15000)

    def _engine_buffer_update(self):
        if self._engine_process is not None:
            self._engine_buffer += bytes(self._engine_process.readAllStandardOutput())

    def _engine_discovery_timeout(self):
        if self._closing:
            return
        if self._engine_process is not None and self._engine_process.state() != QProcess.ProcessState.NotRunning:
            self._engine_process.kill()
            self.engine_status.setText('引擎自动发现超时，可点击「刷新引擎」重试或手动设置路径。')

    def _engine_discovery_finished(self, _code, _status):
        self._engine_timer.stop()
        if self._closing:
            return
        self._engine_buffer_update()
        try:
            data = json.loads(self._engine_buffer.decode('utf-8'))
            rows = data.get('engines', []) if isinstance(data, dict) else []
            merged = {str(row.get('path')).casefold(): row for row in getattr(self, '_engine_rows', [])}
            for row in rows:
                if isinstance(row, dict) and row.get('path'):
                    merged[str(row['path']).casefold()] = row
            self._set_engine_rows(list(merged.values()), auto_match=False)
            toolchains = data.get('toolchains', []) if isinstance(data, dict) else []
            if isinstance(toolchains, list):
                self._set_toolchain_rows(toolchains)
            tc_errors = data.get('toolchain_errors', []) if isinstance(data, dict) else []
            if tc_errors:
                self.context.append_log('；'.join(str(item) for item in tc_errors), 'WARNING', 'OSS')
            errors = data.get('errors', []) if isinstance(data, dict) else []
            if errors:
                error_text = '；'.join(str(item) for item in errors)
                self.context.append_log(f'引擎发现出现警告/错误：{error_text}', 'WARNING', 'OSS')
            if self._engine_rows:
                self.engine_status.setText(f'已从「引擎管理」加载 {len(self._engine_rows)} 个引擎。')
                self._match_project_engine()
            elif errors:
                self.engine_status.setText('引擎扫描失败：' + '；'.join(str(item) for item in errors))
            else:
                self.engine_status.setText('未在「引擎管理」中发现引擎，可点击「浏览…」手动设置。')
                self._match_project_engine()
        except (UnicodeError, ValueError, TypeError, AttributeError) as exc:
            self.context.append_log(f'无法读取「引擎管理」扫描结果：{exc}', 'ERROR', 'OSS')
            self.engine_status.setText('无法读取「引擎管理」扫描结果，请手动设置引擎目录。')

    _MANIFEST_VERSION_UNSET = object()

    def refresh_version_preview(self, manifest_version=_MANIFEST_VERSION_UNSET):
        from .packer.versioning import compute_version, resolve_baseline_version

        strategy = self.pack_strategy.currentData() if hasattr(self, 'pack_strategy') else 'patch'
        release = self.fields.get('release_dir')
        release_text = release.text().strip() if release else ''
        local_store_field = self.fields.get('local_store_dir')
        local_store_text = local_store_field.text().strip() if local_store_field else ''
        prefix_field = self.fields.get('prefix')
        project_field = self.fields.get('project_name')
        project_root_field = self.fields.get('project_root')
        channel_text = self.channel.currentText().strip() if hasattr(self, 'channel') else 'stable'

        probe_params = {
            'local_store_dir': local_store_text,
            'prefix': prefix_field.text().strip() if prefix_field else '',
            'project_name': project_field.text().strip() if project_field else '',
            'project_root': project_root_field.text().strip() if project_root_field else '',
            'release_dir': release_text,
            'channel': channel_text or 'stable',
        }
        # 启动与切换预设时仅执行纯本地探测（本地存储 → 本地 Release），避免主线程网络阻塞
        if manifest_version is self._MANIFEST_VERSION_UNSET:
            probe = resolve_baseline_version(probe_params, include_cloud=False)
            current = probe.version
            source_label = probe.source_label
        else:
            local_only = resolve_baseline_version(probe_params, include_cloud=False, include_local_release=False)
            if local_only.version:
                current = local_only.version
                source_label = local_only.source_label
            else:
                current = manifest_version or None
                source_label = '本地 Release' if current else ''

        effective_strategy = 'full' if (not release_text or not (Path(release_text) / 'PakManifest.json').is_file()) else strategy
        expected = compute_version(current, strategy=strategy, effective_strategy=effective_strategy)
        current_label = f'{current}（{source_label}）' if (current and source_label) else (current or '首次')
        self.version_preview_label.setText(f'当前版本: {current_label} → 预计版本: {expected}')

    def _confirm_first_pack(self, probe, project_name: str = '') -> bool:
        box = QMessageBox(self)
        box.setWindowTitle('首次打包提示')
        box.setIcon(QMessageBox.Icon.Information)
        box.setText('未检测到历史版本，判定为第一次打包（初始版本 1.00）')
        box.setInformativeText(probe.format_first_pack_message(project_name))
        btn_continue = box.addButton('继续打包', QMessageBox.ButtonRole.AcceptRole)
        box.addButton('取消', QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_continue)
        box.exec()
        return box.clickedButton() == btn_continue

    def _resolve_and_confirm_baseline_version(self, params: dict) -> bool:
        """在未显式指定版本号时执行三级基准探测；三条均未命中时弹窗提示首次打包并确认继续。"""
        if str(params.get('version') or '').strip():
            return True
        from .packer.versioning import resolve_baseline_version

        probe_params = dict(params)
        local_store_text = self.fields['local_store_dir'].text().strip() if 'local_store_dir' in self.fields else ''
        if local_store_text and not probe_params.get('local_store'):
            probe_params['local_store_dir'] = local_store_text
        probe = resolve_baseline_version(
            probe_params,
            credentials=self.credentials(),
            include_cloud=True,
        )
        if probe.version:
            params['baseline_version'] = probe.version
            params['baseline_version_source'] = probe.source
            params['baseline_probe_done'] = True
            self.context.append_log(
                f'版本号基线探测命中{probe.source_label}：当前版本 {probe.version}',
                'INFO',
                'OSS',
            )
            return True

        project_name = str(
            params.get('project_name')
            or params.get('prefix')
            or (Path(params['project_root']).name if params.get('project_root') else '')
        )
        self.context.append_log(
            f'本地存储、云端 OSS 与本地 Release 均未找到项目「{project_name or "当前项目"}」的历史版本，提示首次打包',
            'INFO',
            'OSS',
        )
        if not self._confirm_first_pack(probe, project_name):
            self.notice.setText('已取消首次打包。')
            self.context.show_status('已取消首次打包')
            return False
        params['baseline_version'] = ''
        params['baseline_version_source'] = None
        params['baseline_probe_done'] = True
        return True

    def _edit(self, name):
        edit = QLineEdit()
        self.fields[name] = edit
        return edit

    def _browse(self, edit, manual=False):
        directory = QFileDialog.getExistingDirectory(self, '选择目录', edit.text())
        if directory:
            edit.setText(directory)
            if manual and edit is self.fields.get('release_dir'):
                self._auto_release_dir = ''
            if manual and edit is self.fields.get('engine_dir'):
                self._auto_engine_dir = ''

    def _browse_file(self, edit, manual=False):
        filename, _ = QFileDialog.getOpenFileName(self, '选择 UnrealPak.exe', edit.text(), 'Executable (*.exe);;All files (*)')
        if filename:
            edit.setText(filename)

    def _ensure_shader_format(self, checkbox, checked):
        if not checked and not self.shader_sm6.isChecked() and not self.shader_sm5.isChecked():
            checkbox.blockSignals(True)
            checkbox.setChecked(True)
            checkbox.blockSignals(False)
            self.notice.setText('着色器格式至少需要保留 SM6 或 SM5 中的一项。')

    def _use_project_shader_formats(self, checked):
        self.shader_sm6.setEnabled(not checked)
        self.shader_sm5.setEnabled(not checked)

    def _selected_shader_formats(self):
        if self.shader_project.isChecked():
            return ['PROJECT']
        formats = []
        if self.shader_sm6.isChecked():
            formats.append('SM6')
        if self.shader_sm5.isChecked():
            formats.append('SM5')
        return formats or ['SM6']

    def _apply_shader_formats(self, formats):
        normalized = {str(item).strip().upper() for item in (formats or []) if str(item).strip()}
        self.shader_project.setChecked(normalized == {'PROJECT'})
        if not normalized.intersection({'SM6', 'SM5'}):
            normalized = {'SM6'}
        self.shader_sm6.blockSignals(True)
        self.shader_sm5.blockSignals(True)
        self.shader_sm6.setChecked('SM6' in normalized)
        self.shader_sm5.setChecked('SM5' in normalized)
        self.shader_sm6.blockSignals(False)
        self.shader_sm5.blockSignals(False)

    def _local_pack_mode(self, *_):
        enabled = True
        for key in ('svn_url', 'project_root', 'build_dir', 'cooked_dir', 'engine_dir', 'unrealpak_path', 'io_compression_format'):
            self.fields[key].setEnabled(enabled)
        for widget in (self.pack_mode, self.cook_config, self.shader_project, self.msvc_version,
                       self.split_pak_size_mb, self.bloat_warn_patch_count, self.bloat_warn_ratio_pct,
                       self.allow_shadowed_deletes):
            widget.setEnabled(enabled)
        self._use_project_shader_formats(self.shader_project.isChecked())
        self.compact_button.setEnabled(self.compact_button.isVisible())

    def _storage_mode(self, *_):
        local = self.local_mode.isChecked()
        cloud = self.cloud_mode.isChecked()
        provider = self.storage_provider.currentData() or 'dogecloud'
        dogecloud = provider == 'dogecloud'
        names = CREDENTIAL_NAMES[provider]
        self.storage_provider.setEnabled(cloud)
        for key in ('endpoint', 'region'):
            self.fields[key].setEnabled(cloud and not dogecloud)
            self.fields[key].setPlaceholderText('多吉云自动获取，无需填写' if dogecloud else '')
        self.fields['bucket'].setEnabled(cloud)
        self.fields['bucket'].setPlaceholderText('多吉云标准型空间名称' if dogecloud else '')
        self.fields['cdn_base_url'].setEnabled(cloud)
        self.fields['cdn_base_url'].setPlaceholderText(
            '如 http://unpak.iyunwu.cn（填写后发布自动刷新 latest.json 缓存）' if dogecloud else '')
        self.fields['local_store_dir'].setEnabled(local)
        for key, edit in self.credential_fields.items():
            active = key in names
            edit.setEnabled(cloud and active)
            edit.setVisible(active)
            self.credential_labels[key].setVisible(active)
        label = self.storage_provider.currentText()
        has_env_cred = all(os.environ.get(key) for key in names[:2])
        cred_source = '已检测到环境变量' if has_env_cred else '未检测到完整环境变量，可输入仅本次有效的凭证'
        if not local and not cloud:
            hint = '请至少勾选一种存储目标（本地存储或云端存储）'
        elif local and not cloud:
            hint = '当前模式：仅本地存储（FSStore，无需云端凭证）'
        elif cloud and not local:
            hint = f'当前模式：仅云端存储 · {label} 凭证来源：{cred_source}'
        else:
            hint = f'当前模式：并行发布（本地存储 + {label}） · 凭证来源：{cred_source}'
        self.credential_hint.setText(hint)

    def _confirm_force(self, checked):
        if checked and QMessageBox.question(self, '确认覆盖', '覆盖同版本会改变已发布清单。确定启用？', QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            self.force.setChecked(False)

    def credentials(self):
        names = CREDENTIAL_NAMES[self.storage_provider.currentData() or 'dogecloud']
        values = {key: self.credential_fields[key].text() for key in names}
        return {key: value for key, value in values.items() if value}

    def params(self):
        values = {key: edit.text().strip() for key, edit in self.fields.items()}
        params = {key: values[key] for key in ('release_dir', 'project_name', 'version', 'release_notes', 'endpoint', 'region', 'bucket', 'prefix', 'cdn_base_url', 'latest_cache_control')}
        if not params['prefix']:
            params['prefix'] = params['project_name']
        if not params['project_name']:
            params.pop('project_name')
        params.update(channel=self.channel.currentText().strip(), concurrency=self.concurrency.value(),
                      workers=self.concurrency.value(), skip_latest=self.skip_latest.isChecked(), force=self.force.isChecked(),
                      storage_provider=self.storage_provider.currentData() or 'dogecloud',
                      enable_local_store=self.local_mode.isChecked(),
                      enable_cloud_store=self.cloud_mode.isChecked())
        if self.local_mode.isChecked():
            if not values['local_store_dir']:
                raise ValueError('已勾选本地存储，请填写本地存储目录')
            params['local_store'] = values['local_store_dir']
        if values.get('project_root'):
            if not params['release_dir']:
                params['release_dir'] = str(Path(values['project_root']).expanduser() / 'Release')
            params.update({
                'svn_url': values.get('svn_url', ''),
                'project_root': values['project_root'],
                'build_dir': values['build_dir'] or None,
                'cooked_dir': values['cooked_dir'] or None,
                'engine_dir': values['engine_dir'] or None,
                'unrealpak': values['unrealpak_path'] or None,
                'pack_mode': self.pack_mode.currentData(),
                'strategy': self.pack_strategy.currentData(),
                'split_size_mb': self.split_pak_size_mb.value(),
                'io_compression_format': values['io_compression_format'] or 'Zlib',
                'bloat_warn_patch_count': self.bloat_warn_patch_count.value(),
                'bloat_warn_ratio': self.bloat_warn_ratio_pct.value() / 100,
                'allow_shadowed_deletes': self.allow_shadowed_deletes.isChecked(),
                'cook_config': self.cook_config.currentText(),
                'shader_formats': self._selected_shader_formats(),
                'msvc_version': str(self.msvc_version.currentData() or '').strip(),
                'clean_cooked_before_full_cook': self.clean_cooked_before_full_cook.isChecked(),
                'prune_orphan_cooked_after_stage': self.prune_orphan_cooked_after_stage.isChecked(),
                'recook_after_cold_ddc': self.recook_after_cold_ddc.isChecked(),
            })
        return params

    def _confirm_and_clean_cooked(self):
        if self.job.busy or self._closing:
            return
        project_root = self.fields['project_root'].text().strip()
        if not project_root:
            self._event({'event': 'error', 'message': '请填写 UE 工程根目录', 'code': 'ERR_INVALID_ARGS'})
            return
        box = QMessageBox(self)
        box.setWindowTitle('清理 Cooked 缓存')
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(f'选择要清理的 Saved/Cooked 范围（工程：{project_root}）：')
        box.setInformativeText('仅删除 Saved/Cooked 缓存与 Saved/HotPack/cook_index.json，不影响工程源码、.svn 与 release 目录。\n清理前请先关闭打开该工程的 UE 编辑器。')
        btn_current = box.addButton('仅清理当前平台 (Windows)', QMessageBox.ButtonRole.AcceptRole)
        btn_all = box.addButton('清空全部平台 (Saved/Cooked)', QMessageBox.ButtonRole.DestructiveRole)
        box.addButton('取消', QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked == btn_current:
            self._start_clean_cooked(all_platforms=False)
        elif clicked == btn_all:
            self._start_clean_cooked(all_platforms=True)

    def _start_clean_cooked(self, all_platforms=False):
        if self.job.busy or self._closing:
            return
        try:
            params = self.params()
            if not params.get('project_root'):
                raise ValueError('请填写 UE 工程根目录')
            params['all_platforms'] = bool(all_platforms)
            params['dry_run'] = False
            self.job.start('clean_cooked', params, self.context.project_root, self.credentials())
        except (ValueError, OSError, RuntimeError) as exc:
            self._event({'event': 'error', 'message': str(exc), 'code': 'ERR_INVALID_ARGS'})

    def _select_local_version(self, params):
        from PySide6.QtWidgets import QInputDialog
        from .core import contract as c
        from .core.storage import FSStore

        directory = self.fields['local_store_dir'].text().strip()
        if not directory or not Path(directory).is_dir():
            raise ValueError('请填写已有的本地存储目录')
        params['local_store'] = directory
        prefix = c.join_prefix(params['prefix'], 'manifests') + '/'
        versions = sorted((Path(item.key).stem for item in FSStore(directory).list_objects(prefix)
                           if item.key.endswith('.json') and not item.key.endswith('.meta.json')), reverse=True)
        if not versions:
            raise ValueError(f'未找到本地发布版本：{directory}/{prefix}')
        version, ok = QInputDialog.getItem(self, '本地版本补传', '选择本地已发布版本', versions, 0, False)
        if not ok:
            return False
        params['version'] = version
        entry = '不更新渠道入口' if params['skip_latest'] else '将渠道入口切换到此版本'
        overwrite = '允许覆盖同名版本' if params['force'] else '同名版本已存在时停止'
        return QMessageBox.question(self, '确认补传到云端',
            f"版本：{version}\n目标：{params['bucket']}/{params['prefix']}\n渠道：{params['channel']}，{entry}\n{overwrite}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def run_operation(self, operation):
        if self.job.busy or self._closing:
            return
        if operation == 'diff':
            from .diff_dialog import DiffDialog
            dialog = DiffDialog(self)
            self.dialogs.append(dialog)
            dialog.finished.connect(lambda _result: self._forget_dialog(dialog))
            dialog.show()
            return dialog
        try:
            params = self.params()
            if operation in ('scan', 'dry_run', 'publish', 'pack_and_publish') and not params.get('release_dir'):
                raise ValueError('请填写 Release 目录')
            if operation in ('pack_dry_run', 'pack', 'pack_and_publish', 'build_editor', 'cook', 'stage',
                             'cook_full', 'cook_incremental', 'inspect_cooked', 'clean_cooked') and not params.get('project_root'):
                raise ValueError('请填写 UE 工程根目录')
            if operation in ('dry_run', 'publish', 'pack_and_publish', 'verify'):
                if not params.get('enable_local_store') and not params.get('enable_cloud_store'):
                    raise ValueError('请至少勾选本地存储或云端存储')
            if operation == 'upload_local' and not params.get('enable_cloud_store'):
                raise ValueError('请先勾选云端存储并配置补传目标')
            if operation in ('publish', 'pack_and_publish', 'upload_local') and params.get('enable_cloud_store'):
                if params['storage_provider'] == 'dogecloud':
                    if not params['bucket']:
                        raise ValueError('请填写多吉云标准型空间名称')
                elif not all(params.get(key) for key in ('endpoint', 'region', 'bucket')):
                    raise ValueError('发布到云端需要完整的目标存储参数')
            if operation == 'upload_local' and not self._select_local_version(params):
                return
            if operation == 'verify':
                params.pop('version', None)
                if self.skip_latest.isChecked():
                    params.pop('channel', None)
                    params['version'] = self.fields['version'].text().strip()
            if operation in ('pack_dry_run', 'pack', 'pack_and_publish'):
                if not self._resolve_and_confirm_baseline_version(params):
                    return
            worker_operation = operation
            if operation == 'dry_run':
                params['dry_run'] = True
                worker_operation = 'publish'
            elif operation == 'pack_dry_run':
                params['dry_run'] = True
                worker_operation = 'pack'
            elif operation in ('pack', 'pack_and_publish'):
                params['dry_run'] = False
            elif operation in ('cook_full', 'cook_incremental'):
                worker_operation = 'cook'
                params['iterate'] = operation == 'cook_incremental'
            self.job.start(worker_operation, params, self.context.project_root, self.credentials())
        except (ValueError, OSError, RuntimeError) as exc:
            self._event({'event': 'error', 'message': str(exc), 'code': 'ERR_INVALID_ARGS'})

    def _forget_dialog(self, dialog):
        if dialog in self.dialogs:
            self.dialogs.remove(dialog)
        dialog.deleteLater()

    def _busy(self, busy):
        for button in self.actions.values():
            button.setEnabled(not busy)
        for button in self.preset_buttons:
            button.setEnabled(not busy)
        self.presets.setEnabled(not busy)
        self.tabs.setEnabled(not busy)
        self.pack_strategy.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)
        if busy:
            self._last_error = ''
            self._missing_editor_target_seen = False
            self.progress.setValue(0)
            self.notice.setText('任务运行中，可取消；取消后可重试。')

    def _event(self, event):
        secrets = [os.environ.get(key, '') for key in SECRET_NAMES]
        secrets.extend(edit.text() for edit in self.credential_fields.values())
        event = redact_event(event, secrets)
        safe = json.dumps(event, ensure_ascii=False)
        kind = event.get('event')
        if kind == 'progress':
            phase = event.get('phase')
            if phase == 'hash_diff':
                bytes_total = int(event.get('bytes_total') or 0)
                bytes_done = int(event.get('bytes_done') or 0)
                total = int(event.get('total') or 0)
                completed = int(event.get('completed') or 0)
                percent = (bytes_done * 100 / bytes_total) if bytes_total else (completed * 100 / total if total else 0)
                self.progress.setValue(min(100, max(0, int(percent))))
                current = redact_text(str(event.get('current_item', '')), secrets)
                status = f'正在校验文件哈希：{completed} / {total}'
                if bytes_total:
                    status += f'（{self._format_bytes(bytes_done)} / {self._format_bytes(bytes_total)}）'
                if current:
                    status += f' · {current}'
                self.context.show_status(status)
            else:
                total = event.get('bytes_total') or event.get('total', 0)
                done = event.get('bytes_done') if event.get('bytes_total') else event.get('completed', 0)
                if total:
                    self.progress.setValue(min(100, int((done or 0) * 100 / total)))
                self.context.show_status(redact_text(str(event.get('current_item', event.get('phase', ''))), secrets))
            return
        self._log_buffer.append(safe)
        if len(self._log_buffer) > 1000:
            del self._log_buffer[:-1000]
        level = 'ERROR' if kind == 'error' else ('WARNING' if event.get('level') in ('WARN', 'WARNING') else event.get('level'))
        self.context.append_log(safe, level, 'OSS')
        if kind == 'log':
            raw_msg = str(event.get('message', ''))
            if 'Editor.target' in raw_msg and ('Could not find file' in raw_msg or 'FileNotFoundException' in raw_msg):
                self._missing_editor_target_seen = True
        if kind == 'phase':
            self.context.show_status(redact_text(event.get('message', event.get('phase', '')), secrets))
        elif kind == 'error':
            message = redact_text(event.get('message', '任务失败'), secrets)
            if event.get('code') in ('ERR_COOK_FAILED', 'ERR_STAGE_FAILED') and self._missing_editor_target_seen:
                message = f'{message}；检测到缺少 Editor.target，请先点击“编译工程 (Editor)”后再重试。'
            if event.get('code') == 'ERR_PAK_MANIFEST_MISSING':
                message = 'Release 目录缺少 PakManifest.json。若是首次打包，请先点击“打包预览 (Dry-Run)”或“仅本地打包”。'
            if event.get('code') == 'ERR_SHADOWED_SENSITIVE_DELETE':
                paths = event.get('details') or []
                listed = '\n'.join(f'• {path}' for path in paths)
                message = f'{message}\n请切换为 compact 瘦身合包。'
                if listed:
                    message += f'\n敏感删除路径：\n{listed}'
            self._last_error = message
            self.notice.setText(message)
            self.context.show_status(message)
        elif kind == 'result':
            data = event.get('data', {})
            operation = event.get('operation')
            if operation == 'scan':
                self.manifest = data
                self.render_manifest(data)
            if operation in ('pack', 'pack_and_publish'):
                packed = data.get('pack', data) if isinstance(data, dict) else {}
                version = packed.get('version', '')
                self.render_pack_result(packed)
                change = packed.get('change_summary') or {}
                change_text = (
                    f"新增 {packed.get('added_count', 0)} / 修改 {packed.get('modified_count', 0)} / 删除 {packed.get('deleted_count', 0)}"
                    f"（过滤伪变更 {change.get('pseudo_changed_count', 0)} 个），实际变更 {self._format_bytes(change.get('changed_bytes', 0))}"
                )
                if packed.get('dry_run'):
                    ver_text = f'（预计版本 {version}）' if version else ''
                    strategy = packed.get('effective_strategy', packed.get('requested_strategy', ''))
                    pak_count = int(packed.get('pak_count', 0) or 0)
                    self.notice.setText(f'打包预览完成（未写盘）{ver_text}：策略 {strategy or "未知"}，{change_text}，预计重建分包 {len(packed.get("rebuilt_ids", []) or [])} 个；双击表格行可查看包内文件')
                    self.refresh_bloat_status()
                    return
                strategy = packed.get('effective_strategy', packed.get('requested_strategy', ''))
                rebuilt = len(packed.get('rebuilt_ids', []) or [])
                ver_text = f'，版本 {version}' if version else ''
                summary = f'打包完成：生效策略 {strategy or "未知"}{ver_text}，重建分包 {rebuilt} 个，{change_text}'
                warnings = packed.get('warnings') or []
                if warnings:
                    summary += f'；提示：{warnings[0]}'
                self.notice.setText(summary)
                self.refresh_bloat_status()
            if operation == 'build_editor':
                target_name = data.get('target', 'Editor') if isinstance(data, dict) else 'Editor'
                compiler = data.get('compiler', '') if isinstance(data, dict) else ''
                msvc = data.get('msvc_version', '') if isinstance(data, dict) else ''
                duration = float(data.get('duration_sec', 0) or 0) if isinstance(data, dict) else 0.0
                toolchain_text = f' · {compiler} {msvc}'.strip() if (compiler or msvc) else ''
                self.notice.setText(f'工程编译完成：{target_name} (Win64 Development{toolchain_text})，耗时 {duration:.3f}s')
            if operation == 'cook':
                self.notice.setToolTip('')
                config = data.get('cook_config', self.cook_config.currentText()) if isinstance(data, dict) else self.cook_config.currentText()
                iterate = bool(data.get('iterate')) if isinstance(data, dict) else False
                formats = data.get('shader_formats') if isinstance(data, dict) else None
                fmt_text = ''
                if formats:
                    shader_label = '沿用工程设置' if formats == ['PROJECT'] else '/'.join(formats)
                    fmt_text = f'，着色器 {shader_label}'
                duration = float(data.get('duration_sec', 0) or 0) if isinstance(data, dict) else 0.0
                fallback = iterate and data.get('effective_mode') == 'full'
                mode = 'UE 已转为全量' if fallback else ('增量' if iterate else '全量')
                count_text = ''
                if isinstance(data, dict) and data.get('recooked_packages') is not None:
                    count_text = f'，重 Cook {data["recooked_packages"]} 个资产包，复用 {data["reused_packages"]} 个'
                clean_text = ''
                if isinstance(data, dict) and int(data.get('cleaned_bytes') or 0) > 0:
                    clean_text = f'，Cook 前释放 {self._format_bytes(data["cleaned_bytes"])}'
                ufs_text = ''
                if isinstance(data, dict) and data.get('ufs_manifest_refreshed'):
                    ufs_added = int(data.get('ufs_manifest_added') or 0)
                    ufs_removed = int(data.get('ufs_manifest_removed') or 0)
                    ufs_text = f'，UFS 清单已同步（+{ufs_added}/-{ufs_removed}）'
                after_bytes = int(data.get('cooked_bytes_after') or 0) if isinstance(data, dict) else 0
                bloat_warn = str(data.get('cooked_bloat_warning') or '').strip() if isinstance(data, dict) else ''
                if isinstance(data, dict) and 'cooked_bytes_after' in data:
                    status_text = f'Cooked 缓存：当前总计 {self._format_bytes(after_bytes)}'
                    if bloat_warn:
                        status_text += f'（⚠ {bloat_warn}）'
                    self.cooked_cache_status.setText(status_text)
                warm_text = ''
                if isinstance(data, dict) and data.get('warm_recook_performed'):
                    warm_sec = float(data.get('warm_recook_duration_sec') or 0.0)
                    warm_text = f'，已自动热 DDC 复 Cook ({warm_sec:.1f}s)'
                self.notice.setText(f'Cook 完成：{config}，{mode}{count_text}{clean_text}{warm_text}{ufs_text}{fmt_text}，耗时 {duration:.3f}s')
                if fallback and data.get('full_cook_reason'):
                    self.notice.setToolTip(data['full_cook_reason'])
                elif bloat_warn:
                    self.notice.setToolTip(bloat_warn)
            if operation == 'stage':
                config = data.get('cook_config', self.cook_config.currentText()) if isinstance(data, dict) else self.cook_config.currentText()
                staged_dir = data.get('staged_dir', '') if isinstance(data, dict) else ''
                duration = float(data.get('duration_sec', 0) or 0) if isinstance(data, dict) else 0.0
                pruned_files = int(data.get('pruned_orphan_files') or 0) if isinstance(data, dict) else 0
                pruned_bytes = int(data.get('pruned_orphan_bytes') or 0) if isinstance(data, dict) else 0
                prune_text = f'，已清理 {pruned_files} 个孤立 Cooked 残留 ({self._format_bytes(pruned_bytes)})' if pruned_files > 0 else ''
                warm_text = ''
                if isinstance(data, dict) and data.get('warm_recook_performed'):
                    warm_sec = float(data.get('warm_recook_duration_sec') or 0.0)
                    warm_text = f'，已自动热 DDC 复 Cook ({warm_sec:.1f}s)'
                self.notice.setText(f'运行时构建完成：{config}，输出 {staged_dir}{warm_text}{prune_text}，耗时 {duration:.3f}s')
            if operation == 'inspect_cooked' and isinstance(data, dict):
                total_bytes = int(data.get('total_bytes') or 0)
                total_files = int(data.get('total_files') or 0)
                platform_dirs = data.get('platform_dirs') or []
                parts = [f"{item.get('name', '?')} {self._format_bytes(item.get('bytes', 0))}" for item in platform_dirs]
                detail = '、'.join(parts) if parts else '目录为空或不存在'
                bloat_warn = str(data.get('bloat_warning') or '').strip()
                status_text = f'Cooked 缓存：总计 {self._format_bytes(total_bytes)}（{total_files} 个文件；{detail}）'
                if bloat_warn:
                    status_text += f' · ⚠ {bloat_warn}'
                self.cooked_cache_status.setText(status_text)
                self.notice.setText(f'Cooked 体积扫描完成：{self._format_bytes(total_bytes)}（{detail}）')
            if operation == 'clean_cooked' and isinstance(data, dict):
                removed_files = int(data.get('removed_files') or 0)
                removed_bytes = int(data.get('removed_bytes') or 0)
                scope = '全部平台 Saved/Cooked' if data.get('all_platforms') else '当前平台 Saved/Cooked'
                self.cooked_cache_status.setText(
                    f'Cooked 缓存：已清理 {scope}（删除 {removed_files} 个文件，释放 {self._format_bytes(removed_bytes)}）'
                )
                self.notice.setText(f'Cooked 缓存清理完成：删除 {removed_files} 个文件，释放 {self._format_bytes(removed_bytes)}')
            if operation in ('publish', 'pack_and_publish'):
                publish_data = data if operation == 'publish' else data.get('publish', {}) if isinstance(data, dict) else {}
                if isinstance(publish_data, dict) and publish_data.get('cdn_refresh_status') == 'failed':
                    self.notice.setText('发布已完成，但 CDN 缓存刷新失败，请查看日志或手动刷新')

    def _completed(self, ok):
        last_result = self.job.last_result or {}
        result_data = last_result.get('data', {}) if isinstance(last_result, dict) else {}
        operation = last_result.get('operation') if isinstance(last_result, dict) else None
        publish_data = result_data if operation == 'publish' else result_data.get('publish', {}) if operation == 'pack_and_publish' and isinstance(result_data, dict) else {}
        cdn_refresh_failed = isinstance(publish_data, dict) and publish_data.get('cdn_refresh_status') == 'failed'
        if not ok:
            self.notice.setText(self._last_error or '任务已停止或失败，详情见日志，可修正后重试。')
        elif cdn_refresh_failed:
            self.notice.setText('发布已完成，但 CDN 缓存刷新失败，请查看日志或手动刷新')
        elif not self.job.last_result or self.job.last_result.get('operation') not in ('pack', 'pack_and_publish', 'build_editor', 'cook', 'stage', 'inspect_cooked', 'clean_cooked'):
            self.notice.setText('任务完成')
        if ok:
            self.progress.setValue(100)
            if self.job.last_result and self.job.last_result.get('operation') in ('pack', 'pack_and_publish'):
                self.refresh_bloat_status()
        self.context.show_status(self.notice.text())

    @staticmethod
    def _format_bytes(value):
        value = max(0, int(value or 0))
        units = ('B', 'KiB', 'MiB', 'GiB', 'TiB')
        amount = float(value)
        for unit in units:
            if amount < 1024 or unit == units[-1]:
                return f'{amount:.1f} {unit}' if unit != 'B' else f'{int(amount)} B'
            amount /= 1024
        return f'{value} B'

    def refresh_bloat_status(self):
        release = self.fields.get('release_dir')
        target = Path(release.text().strip()) / 'PakManifest.json' if release and release.text().strip() else None
        self.compact_button.setVisible(False)
        self.compact_button.setEnabled(False)
        if target is None:
            self.bloat_status.setText('包体健康度：请先填写 Release 目录')
            self.bloat_status.setStyleSheet('')
            self.bloat_status.setToolTip('')
            self.refresh_version_preview(manifest_version=None)
            return
        if not target.exists():
            self.bloat_status.setText('包体健康度：当前目录尚无 PakManifest.json（将执行 FULL 全量打包）')
            self.bloat_status.setStyleSheet('')
            self.bloat_status.setToolTip('')
            self.refresh_version_preview(manifest_version=None)
            return
        manifest_version = None
        try:
            raw = json.loads(target.read_text(encoding='utf-8'))
            if not isinstance(raw, dict):
                raise ValueError('PakManifest.json 根节点不是对象')
            manifest_version = raw.get('version') or None
            stats = raw.get('bloat_stats')
            if not isinstance(stats, dict):
                paks = raw.get('paks') or []
                base = [p for p in paks if isinstance(p, dict) and p.get('role', 'base') == 'base']
                patches = [p for p in paks if isinstance(p, dict) and p.get('role') == 'patch']
                effective_map = {}
                physical_sum = 0
                for pak in paks:
                    for rel, rec in (pak.get('files') or {}).items():
                        size = int(rec.get('size', 0) or 0) if isinstance(rec, dict) else 0
                        physical_sum += size
                        effective_map[rel] = size
                stats = {
                    'base_pak_count': len(base), 'patch_pak_count': len(patches),
                    'effective_cooked_bytes': sum(effective_map.values()), 'physical_pak_bytes': physical_sum,
                    'shadowed_cooked_bytes': max(0, physical_sum - sum(effective_map.values())),
                    'bloat_ratio': 0.0, 'compact_recommended': False,
                }
            base_count = int(stats.get('base_pak_count', 0) or 0)
            patch_count = int(stats.get('patch_pak_count', 0) or 0)
            effective = int(stats.get('effective_cooked_bytes', 0) or 0)
            physical = int(stats.get('physical_pak_bytes', 0) or 0)
            redundant = int(stats.get('shadowed_cooked_bytes', max(0, physical - effective)) or 0)
            ratio = float(stats.get('bloat_ratio', redundant / (effective + redundant) if effective + redundant else 0.0) or 0.0)
            fingerprint = str(raw.get('build_fingerprint') or '')
            fingerprint_short = fingerprint[:12] if fingerprint else '无'
            metadata = f"版本 {raw.get('version') or '未设置'} | 构建时间 {raw.get('built_at') or '未设置'} | 指纹 {fingerprint_short}"
            self.bloat_status.setToolTip(fingerprint if fingerprint else '')
            text = (
                f'{metadata}\n基础包 {base_count} 个 | 补丁包 {patch_count} 个 | 有效体积 {self._format_bytes(effective)} | '
                f'物理占用 {self._format_bytes(physical)} | 冗余 {self._format_bytes(redundant)} ({ratio:.1%})'
            )
            threshold = self.bloat_warn_ratio_pct.value() / 100
            warning = (patch_count >= self.bloat_warn_patch_count.value() or redundant >= 2 * 1024**3 or
                       ratio >= threshold or bool(stats.get('compact_recommended')))
            self.bloat_status.setText(text + ('\n⚠ 建议切换为 COMPACT 瘦身合包' if warning else ''))
            self.bloat_status.setStyleSheet('color: #d97706; font-weight: bold;' if warning else '')
            self.compact_button.setVisible(warning)
            self.compact_button.setEnabled(warning)
        except (OSError, UnicodeError, ValueError, TypeError, json.JSONDecodeError) as exc:
            self.bloat_status.setText(f'包体健康度：无法读取 PakManifest.json（{exc}）')
            self.bloat_status.setStyleSheet('color: #e5484d; font-weight: bold;')
            self.bloat_status.setToolTip('')
        self.refresh_version_preview(manifest_version=manifest_version)

    def render_pack_result(self, packed):
        paks = list(packed.get('paks') or [])
        if not paks:
            return
        dry_run = bool(packed.get('dry_run'))
        self._groups = []
        self.table.setRowCount(len(paks))
        for row, pak in enumerate(paks):
            pak_id = str(pak.get('id') or '')
            role = str(pak.get('role') or 'base')
            kind = f"{'IoStore' if pak.get('is_container') else 'Pak'} · {role}"
            files = list(pak.get('files') or [])
            file_count = int(pak.get('file_count', len(files)) or 0)
            total_bytes = int(pak.get('total_bytes', sum(int(f.get('size', 0) or 0) for f in files)) or 0)
            rebuilt = bool(pak.get('rebuilt'))
            if dry_run:
                status = '预览 · 将重建；双击查看包内文件' if rebuilt else '预览 · 沿用历史包；双击查看包内文件'
            else:
                status = '已重建；双击查看包内文件' if rebuilt else '沿用历史包；双击查看包内文件'
            self._groups.append({
                'id': pak_id,
                'kind': kind,
                'artifacts': list(pak.get('artifacts') or []),
                'files': files,
                'total_bytes': total_bytes,
                'status': status,
                'trigger_files': list(pak.get('trigger_files') or []),
            })
            values = [pak_id, kind, str(file_count), self._format_bytes(total_bytes), status]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(row, column, item)

    def _load_pak_manifest_files(self):
        release = self.fields.get('release_dir')
        if not release or not release.text().strip():
            return {}
        target = Path(release.text().strip()) / 'PakManifest.json'
        if not target.is_file():
            return {}
        try:
            raw = json.loads(target.read_text(encoding='utf-8'))
            result = {}
            for pak in raw.get('paks') or []:
                if not isinstance(pak, dict) or not pak.get('id'):
                    continue
                files_map = pak.get('files') or {}
                if isinstance(files_map, dict):
                    result[str(pak['id'])] = [
                        {'path': rel, 'size': int(rec.get('size', 0) or 0) if isinstance(rec, dict) else 0}
                        for rel, rec in sorted(files_map.items(), key=lambda pair: pair[0].lower())
                    ]
            return result
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return {}

    def render_manifest(self, manifest):
        groups = list(manifest.get('packaging', {}).get('paks', []))
        global_files = manifest.get('packaging', {}).get('global_artifacts', [])
        if global_files:
            groups.insert(0, {'id': '__global__', 'artifacts': global_files, 'is_container': True})
        owned = {path for group in groups for path in group['artifacts']}
        runtime = [f['path'] for f in manifest.get('files', []) if f['path'] not in owned]
        groups.append({'id': '运行时文件', 'artifacts': runtime, 'is_container': False})
        sizes = {f['path']: f['size'] for f in manifest.get('files', [])}
        pak_contents = self._load_pak_manifest_files()
        self._groups = []
        self.table.setRowCount(len(groups))
        for row, group in enumerate(groups):
            group_id = str(group['id'])
            artifacts = list(group['artifacts'])
            inner_files = pak_contents.get(group_id)
            kind = 'IoStore' if group['is_container'] else 'pak / 其他'
            artifact_bytes = sum(sizes.get(p, 0) for p in artifacts)
            if inner_files is not None:
                entries = inner_files
                count_text = f'{len(inner_files)} ({len(artifacts)}产物)'
                status = '已通过扫描；双击查看包内文件'
            else:
                entries = [{'path': p, 'size': sizes.get(p, 0)} for p in sorted(artifacts, key=str.lower)]
                count_text = str(len(artifacts))
                status = '已通过扫描；双击查看文件'
            self._groups.append({
                'id': group_id,
                'kind': kind,
                'artifacts': artifacts,
                'files': entries,
                'total_bytes': artifact_bytes,
                'status': status,
            })
            values = [group_id, kind, count_text, self._format_bytes(artifact_bytes), status]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(row, column, item)

    def _show_group(self, row, _column):
        if not hasattr(self, '_groups') or row >= len(self._groups):
            return
        group = self._groups[row]
        entries = group.get('files')
        if entries is None:
            entries = [{'path': p, 'size': None} for p in group.get('artifacts') or []]
        artifacts = group.get('artifacts') or []
        summary_parts = [f"分组：{group['id']}"]
        if group.get('kind'):
            summary_parts.append(f"类型：{group['kind']}")
        summary_parts.append(f"包内文件：{len(entries)} 个")
        if group.get('total_bytes') is not None:
            summary_parts.append(f"体积：{self._format_bytes(group['total_bytes'])}")
        summary = ' | '.join(summary_parts)
        if artifacts:
            summary += '\n产物文件：' + '、'.join(artifacts[:6]) + (f' 等 {len(artifacts)} 个' if len(artifacts) > 6 else '')
        dialog = PakContentsDialog(group['id'], summary, entries, self._format_bytes, self, group.get('trigger_files'))
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.dialogs.append(dialog)
        dialog.finished.connect(lambda _result, d=dialog: self._forget_dialog(d))
        dialog.show()
        return dialog

    def _refresh_presets(self, selected=None):
        self.presets.blockSignals(True)
        self.presets.clear()
        self.presets.addItem('未保存预设', '')
        for preset in self.config.presets:
            self.presets.addItem(preset.get('preset_name') or preset['id'], preset['id'])
        index = self.presets.findData(selected or self.config.last_preset_id)
        self.presets.setCurrentIndex(max(index, 0))
        self.presets.blockSignals(False)
        self._select_preset(max(index, 0))

    def _reset_preset_fields(self):
        prev_loading = self._loading_preset
        self._loading_preset = True
        try:
            for key, edit in self.fields.items():
                if key in PRESET_FIELDS:
                    default = 'public, max-age=30, must-revalidate' if key == 'latest_cache_control' else LOCAL_PACK_DEFAULTS.get(key, '')
                    edit.setText(str(default))
            self.channel.setCurrentText('stable')
            self.concurrency.setValue(4)
            self.local_mode.setChecked(False)
            self.cloud_mode.setChecked(True)
            self.storage_provider.setCurrentIndex(self.storage_provider.findData('dogecloud'))
            self.pack_mode.setCurrentIndex(self.pack_mode.findData(LOCAL_PACK_DEFAULTS['pack_mode']))
            self.pack_strategy.setCurrentIndex(self.pack_strategy.findData(LOCAL_PACK_DEFAULTS['pack_strategy']))
            self.cook_config.setCurrentText(LOCAL_PACK_DEFAULTS['cook_config'])
            self._apply_shader_formats(LOCAL_PACK_DEFAULTS['shader_formats'])
            self._select_msvc_value(LOCAL_PACK_DEFAULTS['msvc_version'])
            self.split_pak_size_mb.setValue(LOCAL_PACK_DEFAULTS['split_pak_size_mb'])
            self.bloat_warn_patch_count.setValue(LOCAL_PACK_DEFAULTS['bloat_warn_patch_count'])
            self.bloat_warn_ratio_pct.setValue(LOCAL_PACK_DEFAULTS['bloat_warn_ratio_pct'])
            self.clean_cooked_before_full_cook.setChecked(LOCAL_PACK_DEFAULTS['clean_cooked_before_full_cook'])
            self.prune_orphan_cooked_after_stage.setChecked(LOCAL_PACK_DEFAULTS['prune_orphan_cooked_after_stage'])
            self.recook_after_cold_ddc.setChecked(LOCAL_PACK_DEFAULTS['recook_after_cold_ddc'])
            self.allow_shadowed_deletes.setChecked(False)
        finally:
            self._loading_preset = prev_loading

    def _select_preset(self, index):
        selected = self.presets.itemData(index)
        preset = next((p for p in self.config.presets if p['id'] == selected), None)
        prev_loading = self._loading_preset
        self._loading_preset = True
        try:
            self._reset_preset_fields()
            if not preset:
                self._preset_id = ''
            else:
                for key, edit in self.fields.items():
                    if key in PRESET_FIELDS:
                        default = 'public, max-age=30, must-revalidate' if key == 'latest_cache_control' else LOCAL_PACK_DEFAULTS.get(key, '')
                        edit.setText(str(preset.get(key, default)))
                root = self.fields['project_root'].text().strip()
                if root and not self.fields['release_dir'].text().strip():
                    self._auto_release_dir = str(Path(root).expanduser() / 'Release')
                    self.fields['release_dir'].setText(self._auto_release_dir)
                self.channel.setCurrentText(preset.get('channel', 'stable'))
                self.concurrency.setValue(preset.get('concurrency', 4))
                has_local_dir = bool(str(preset.get('local_store_dir') or '').strip())
                if 'enable_local_store' in preset or 'enable_cloud_store' in preset:
                    self.local_mode.setChecked(bool(preset.get('enable_local_store', has_local_dir)))
                    self.cloud_mode.setChecked(bool(preset.get('enable_cloud_store', True)))
                else:
                    self.local_mode.setChecked(has_local_dir)
                    self.cloud_mode.setChecked(not has_local_dir)
                self.storage_provider.setCurrentIndex(self.storage_provider.findData(preset.get('storage_provider') or 'dogecloud'))
                self.pack_mode.setCurrentIndex(self.pack_mode.findData(preset.get('pack_mode', 'io')))
                self.pack_strategy.setCurrentIndex(self.pack_strategy.findData(preset.get('pack_strategy', 'patch')))
                self.cook_config.setCurrentText(preset.get('cook_config', 'Shipping'))
                self._apply_shader_formats(preset.get('shader_formats', LOCAL_PACK_DEFAULTS['shader_formats']))
                self._select_msvc_value(preset.get('msvc_version', ''))
                self.split_pak_size_mb.setValue(preset.get('split_pak_size_mb', 256))
                self.bloat_warn_patch_count.setValue(preset.get('bloat_warn_patch_count', 10))
                self.bloat_warn_ratio_pct.setValue(preset.get('bloat_warn_ratio_pct', 20))
                self.clean_cooked_before_full_cook.setChecked(bool(preset.get('clean_cooked_before_full_cook', True)))
                self.prune_orphan_cooked_after_stage.setChecked(bool(preset.get('prune_orphan_cooked_after_stage', True)))
                self.recook_after_cold_ddc.setChecked(bool(preset.get('recook_after_cold_ddc', True)))
                self._preset_id = preset['id']
        finally:
            self._loading_preset = prev_loading
        if not preset:
            self.refresh_bloat_status()
            return
        self._match_project_engine()
        self.refresh_bloat_status()
        if hasattr(self, 'slimming_tab'):
            self.slimming_tab.sync_context_display()

    def _slimming_target_info(self):
        return {
            'project_root': self.fields['project_root'].text().strip() if 'project_root' in self.fields else '',
            'release_dir': self.fields['release_dir'].text().strip() if 'release_dir' in self.fields else '',
            'project_name': self.fields['project_name'].text().strip() if 'project_name' in self.fields else '',
            'preset_id': self._preset_id,
        }

    def open_reference_preset_dialog(self):
        if self.job.busy or self._closing:
            return None
        dialog = ReferencePresetDialog(self, parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.notice.setText('参考预设已更新并保存。')
        return dialog

    def open_create_from_reference_dialog(self):
        if self.job.busy or self._closing:
            return None
        dialog = CreateFromReferencePresetDialog(self, parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.created_result:
            preset_name = dialog.created_result.get('preset', {}).get('preset_name', '')
            self.notice.setText(f'已从参考预设创建并保存：{preset_name}')
        return dialog

    def new_preset(self):
        self.presets.setCurrentIndex(0)
        self.storage_provider.setCurrentIndex(self.storage_provider.findData('dogecloud'))
        self._preset_id = uuid4().hex
        project_name = self.fields['project_name'].text().strip()
        self.fields['preset_name'].setText(project_name)
        self.fields['preset_name'].setPlaceholderText('默认使用工程名')
        self._auto_preset_name = project_name

    def _current_preset(self):
        preset = {key: edit.text().strip() for key, edit in self.fields.items() if key not in ('version', 'release_notes')}
        preset.update(
            id=self._preset_id or uuid4().hex,
            channel=self.channel.currentText(),
            concurrency=self.concurrency.value(),
            storage_provider=self.storage_provider.currentData() or 'dogecloud',
            enable_local_store=self.local_mode.isChecked(),
            enable_cloud_store=self.cloud_mode.isChecked(),
            pack_mode=self.pack_mode.currentData(),
            pack_strategy=self.pack_strategy.currentData(),
            cook_config=self.cook_config.currentText(),
            shader_formats=self._selected_shader_formats(),
            msvc_version=str(self.msvc_version.currentData() or '').strip(),
            split_pak_size_mb=self.split_pak_size_mb.value(),
            bloat_warn_patch_count=self.bloat_warn_patch_count.value(),
            bloat_warn_ratio_pct=self.bloat_warn_ratio_pct.value(),
            clean_cooked_before_full_cook=self.clean_cooked_before_full_cook.isChecked(),
            prune_orphan_cooked_after_stage=self.prune_orphan_cooked_after_stage.isChecked(),
            recook_after_cold_ddc=self.recook_after_cold_ddc.isChecked(),
        )
        return preset

    def reload_presets_from_store(self, select_id=''):
        self.config.load()
        self._refresh_presets(select_id or self.config.last_preset_id)

    def export_preset(self):
        project_name = self.fields['project_name'].text().strip() or self.fields['preset_name'].text().strip() or 'oss_preset'
        root = self.fields['project_root'].text().strip()
        default_name = str(Path(root) / f'{project_name}.oss_preset.json') if root else f'{project_name}.oss_preset.json'
        filename, _ = QFileDialog.getSaveFileName(self, '另存为预设', default_name, 'JSON (*.json)')
        if filename:
            try:
                export_preset_file(filename, self._current_preset())
                self.notice.setText('预设已导出到文件（未改动本地预设列表）。')
            except (ValueError, OSError) as exc:
                self.notice.setText(str(exc))

    def import_preset(self):
        filename, _ = QFileDialog.getOpenFileName(self, '从文件读取预设', '', 'JSON (*.json)')
        if not filename:
            return
        try:
            preset = import_preset_file(filename)
            prev_loading = self._loading_preset
            self._loading_preset = True
            try:
                self._reset_preset_fields()
                for key, value in preset.items():
                    if key in self.fields:
                        self.fields[key].setText(str(value))
                root = self.fields['project_root'].text().strip()
                if root and not self.fields['release_dir'].text().strip():
                    self._auto_release_dir = str(Path(root).expanduser() / 'Release')
                    self.fields['release_dir'].setText(self._auto_release_dir)
                self.channel.setCurrentText(preset.get('channel', 'stable'))
                self.concurrency.setValue(preset.get('concurrency', 4))
                has_local_dir = bool(str(preset.get('local_store_dir') or '').strip())
                if 'enable_local_store' in preset or 'enable_cloud_store' in preset:
                    self.local_mode.setChecked(bool(preset.get('enable_local_store', has_local_dir)))
                    self.cloud_mode.setChecked(bool(preset.get('enable_cloud_store', True)))
                else:
                    self.local_mode.setChecked(has_local_dir)
                    self.cloud_mode.setChecked(not has_local_dir)
                self.storage_provider.setCurrentIndex(self.storage_provider.findData(preset.get('storage_provider') or 'dogecloud'))
                self.pack_mode.setCurrentIndex(self.pack_mode.findData(preset.get('pack_mode', 'io')))
                self.pack_strategy.setCurrentIndex(self.pack_strategy.findData(preset.get('pack_strategy', 'patch')))
                self.cook_config.setCurrentText(preset.get('cook_config', 'Shipping'))
                self._apply_shader_formats(preset.get('shader_formats', LOCAL_PACK_DEFAULTS['shader_formats']))
                self._select_msvc_value(preset.get('msvc_version', ''))
                self.split_pak_size_mb.setValue(preset.get('split_pak_size_mb', 256))
                self.bloat_warn_patch_count.setValue(preset.get('bloat_warn_patch_count', 10))
                self.bloat_warn_ratio_pct.setValue(preset.get('bloat_warn_ratio_pct', 20))
                self.clean_cooked_before_full_cook.setChecked(bool(preset.get('clean_cooked_before_full_cook', True)))
                self.prune_orphan_cooked_after_stage.setChecked(bool(preset.get('prune_orphan_cooked_after_stage', True)))
                self.recook_after_cold_ddc.setChecked(bool(preset.get('recook_after_cold_ddc', True)))
                self._preset_id = ''
            finally:
                self._loading_preset = prev_loading
            self._match_project_engine()
            self.refresh_bloat_status()
            self.notice.setText('预设已读取，如需持久化到本地列表请点击「保存预设」。')
        except (ValueError, OSError) as exc:
            self.notice.setText(str(exc))

    def save_preset(self):
        original_presets = self.config.presets
        original_id = self.config.last_preset_id
        try:
            project_name = self.fields['project_name'].text().strip()
            if not self.fields['preset_name'].text().strip():
                self.fields['preset_name'].setText(project_name or '未命名预设')
            preset = self._current_preset()
            if not preset['prefix']:
                preset['prefix'] = preset['project_name']
            self.config.presets = [p for p in self.config.presets if p['id'] != preset['id']] + [preset]
            self.config.last_preset_id = preset['id']
            self.config.save()
            self._refresh_presets(preset['id'])
            self.notice.setText('预设已保存，凭证仅在本次会话有效。')
        except (ValueError, OSError) as exc:
            self.config.presets = original_presets
            self.config.last_preset_id = original_id
            self.notice.setText(str(exc))

    def delete_preset(self):
        if not self._preset_id:
            return
        original_presets = self.config.presets
        original_id = self.config.last_preset_id
        try:
            self.config.presets = [p for p in self.config.presets if p['id'] != self._preset_id]
            self.config.last_preset_id = ''
            self.config.save()
            self._preset_id = ''
            self._refresh_presets()
        except (ValueError, OSError) as exc:
            self.config.presets = original_presets
            self.config.last_preset_id = original_id
            self.notice.setText(str(exc))

    def open_logs(self):
        if self.job.last_log_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.job.last_log_dir)))

    def shutdown(self):
        self._closing = True
        self._engine_timer.stop()
        for dialog in list(self.dialogs):
            dialog.shutdown()
            dialog.close()
        self.dialogs.clear()
        if hasattr(self, 'slimming_tab'):
            self.slimming_tab.shutdown()
        self.job.shutdown()
        if self._engine_process is not None and self._engine_process.state() != QProcess.ProcessState.NotRunning:
            pid = int(self._engine_process.processId() or 0)
            if pid > 0:
                terminate_process_tree(pid)
            self._engine_process.kill()
            self._engine_process.waitForFinished(500)
        self._engine_process = None
        for edit in self.credential_fields.values():
            edit.clear()

    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)


class ReferencePresetDialog(QDialog):
    """独立编辑「默认参考预设」模板，支持 * 通配符与存储开关。"""

    def __init__(self, publisher_page: OssPublisherPage, parent=None):
        super().__init__(parent or publisher_page)
        self.publisher_page = publisher_page
        self.service = OssPublisherService(lambda: publisher_page, storage=publisher_page.config.storage)
        self.setWindowTitle('参考预设设置（默认模板）')
        self.resize(720, 680)
        self.fields: dict[str, QLineEdit] = {}

        outer = QVBoxLayout(self)
        tip = QLabel(
            '参考预设不会混入普通预设列表。路径与命名支持使用 * 作为 SVN 末级目录占位符：\n'
            f'例如 UE 工程根目录填 {DEFAULT_REFERENCE_PROJECT_ROOT}，新建时输入 .../svn/TEST 会自动生成 F:\\UnrealProject\\TEST。'
        )
        tip.setWordWrap(True)
        outer.addWidget(tip)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll, 1)
        body = QWidget()
        scroll.setWidget(body)
        layout = QVBoxLayout(body)

        path_box = QGroupBox('路径与发布模板')
        path_form = QFormLayout(path_box)
        self.fields['project_root'] = QLineEdit()
        self.fields['project_root'].setPlaceholderText(DEFAULT_REFERENCE_PROJECT_ROOT)
        root_row = QHBoxLayout()
        root_row.addWidget(self.fields['project_root'], 1)
        browse_root_btn = QPushButton('选择基准目录…')
        browse_root_btn.clicked.connect(self._browse_project_base_dir)
        root_row.addWidget(browse_root_btn)
        path_form.addRow('UE 工程根目录模板', root_row)

        for key, label, placeholder in [
            ('release_dir', 'Release 目录模板', '留空则自动推导为 <UE 工程根目录>\\Release'),
            ('preset_name', '预设名称模板', '留空则自动使用 SVN 提取名，支持 *'),
            ('project_name', '工程名模板', '留空则自动使用 SVN 提取名，支持 *'),
            ('prefix', '工程 Prefix 模板', '留空则自动使用工程名，支持 *'),
            ('build_dir', '打包输出目录，可留空', '支持 *'),
            ('cooked_dir', 'Cooked 目录，可留空', '支持 *'),
            ('engine_dir', 'UE 引擎目录，可留空', '留空时按工程自动匹配'),
            ('unrealpak_path', 'UnrealPak.exe，可选覆盖', ''),
        ]:
            edit = QLineEdit()
            edit.setPlaceholderText(placeholder)
            self.fields[key] = edit
            path_form.addRow(label, edit)

        self.channel = QComboBox()
        self.channel.setEditable(True)
        self.channel.addItems(['stable', 'beta', 'canary'])
        self.concurrency = QSpinBox()
        self.concurrency.setRange(1, 64)
        ch_row = QHBoxLayout()
        ch_row.addWidget(self.channel, 1)
        ch_row.addWidget(QLabel('并发数'))
        ch_row.addWidget(self.concurrency)
        path_form.addRow('渠道', ch_row)

        self.fields['latest_cache_control'] = QLineEdit()
        path_form.addRow('入口缓存策略', self.fields['latest_cache_control'])
        layout.addWidget(path_box)

        storage_box = QGroupBox('存储与凭证默认开关（新建预设将严格继承此处开关）')
        storage_form = QGridLayout(storage_box)
        self.local_mode = QCheckBox('本地存储（FSStore）')
        self.cloud_mode = QCheckBox('云端存储（多吉云 / 阿里云 OSS）')
        mode_row = QHBoxLayout()
        mode_row.addWidget(self.local_mode)
        mode_row.addWidget(self.cloud_mode)
        mode_row.addStretch(1)
        storage_form.addLayout(mode_row, 0, 0, 1, 4)

        self.storage_provider = QComboBox()
        self.storage_provider.addItem('多吉云 (DogeCloud)', 'dogecloud')
        self.storage_provider.addItem('阿里云 OSS', 'aliyun_oss')
        storage_form.addWidget(QLabel('存储服务商'), 1, 0)
        storage_form.addWidget(self.storage_provider, 1, 1, 1, 3)

        for index, (key, label) in enumerate([
            ('local_store_dir', '本地存储目录'),
            ('bucket', 'Bucket'),
            ('endpoint', 'OSS Endpoint'),
            ('region', 'Region'),
            ('cdn_base_url', 'CDN 下载地址'),
        ]):
            row, col = 2 + index // 2, (index % 2) * 2
            edit = QLineEdit()
            if key == 'local_store_dir':
                edit.setPlaceholderText('留空时自动读取环境变量 LOCAPACHPATH')
            self.fields[key] = edit
            storage_form.addWidget(QLabel(label), row, col)
            storage_form.addWidget(edit, row, col + 1)
        storage_form.setColumnStretch(1, 1)
        storage_form.setColumnStretch(3, 1)
        layout.addWidget(storage_box)

        pack_box = QGroupBox('本地打包参数默认模板')
        pack_form = QFormLayout(pack_box)
        self.pack_mode = QComboBox()
        self.pack_mode.addItem('IoStore', 'io')
        self.pack_mode.addItem('经典 Pak', 'pak')
        self.pack_strategy = QComboBox()
        self.pack_strategy.addItem('PATCH（增量补丁 · +0.01）', 'patch')
        self.pack_strategy.addItem('COMPACT（瘦身合包 · +0.1）', 'compact')
        self.pack_strategy.addItem('FULL（全量重排 · +1.0）', 'full')
        self.split_pak_size_mb = QSpinBox()
        self.split_pak_size_mb.setRange(0, 4095)
        self.fields['io_compression_format'] = QLineEdit()
        self.cook_config = QComboBox()
        self.cook_config.addItems(['Shipping', 'Development'])
        self.shader_sm6 = QCheckBox('SM6')
        self.shader_sm5 = QCheckBox('SM5')
        self.shader_project = QCheckBox('沿用工程设置')
        self.shader_project.toggled.connect(self._toggle_project_shader)
        self.shader_sm6.toggled.connect(lambda checked: self._ensure_shader(self.shader_sm6, checked))
        self.shader_sm5.toggled.connect(lambda checked: self._ensure_shader(self.shader_sm5, checked))
        shader_row = QHBoxLayout()
        shader_row.addWidget(self.shader_sm6)
        shader_row.addWidget(self.shader_sm5)
        shader_row.addWidget(self.shader_project)
        shader_row.addStretch(1)

        self.fields['msvc_version'] = QLineEdit()
        self.fields['msvc_version'].setPlaceholderText('留空表示自动推荐')
        self.bloat_warn_patch_count = QSpinBox()
        self.bloat_warn_patch_count.setRange(0, 1000000)
        self.bloat_warn_ratio_pct = QSpinBox()
        self.bloat_warn_ratio_pct.setRange(0, 100)
        self.clean_cooked_before_full_cook = QCheckBox('全量 Cook 前自动清空旧 Cooked 目录')
        self.prune_orphan_cooked_after_stage = QCheckBox('Stage 后自动清理孤立 Cooked 残留')
        self.recook_after_cold_ddc = QCheckBox('冷 DDC 时自动热复 Cook（锁定基线）')
        pack_form.addRow('打包格式', self.pack_mode)
        pack_form.addRow('打包模式', self.pack_strategy)
        pack_form.addRow('分包上限 MB', self.split_pak_size_mb)
        pack_form.addRow('IoStore 压缩格式', self.fields['io_compression_format'])
        pack_form.addRow('Cook 配置档', self.cook_config)
        pack_form.addRow('着色器格式', shader_row)
        pack_form.addRow('MSVC 工具链', self.fields['msvc_version'])
        pack_form.addRow('补丁包提醒阈值', self.bloat_warn_patch_count)
        pack_form.addRow('膨胀率提醒阈值 %', self.bloat_warn_ratio_pct)
        pack_form.addRow('', self.clean_cooked_before_full_cook)
        pack_form.addRow('', self.prune_orphan_cooked_after_stage)
        pack_form.addRow('', self.recook_after_cold_ddc)
        layout.addWidget(pack_box)

        btn_row = QHBoxLayout()
        import_current_btn = QPushButton('从当前页面导入')
        import_current_btn.clicked.connect(self._import_from_current_page)
        reset_default_btn = QPushButton('恢复出厂默认')
        reset_default_btn.clicked.connect(self._reset_to_factory)
        btn_row.addWidget(import_current_btn)
        btn_row.addWidget(reset_default_btn)
        btn_row.addStretch(1)
        save_btn = QPushButton('保存参考预设')
        save_btn.clicked.connect(self._save_and_accept)
        cancel_btn = QPushButton('取消')
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(save_btn)
        btn_row.addWidget(cancel_btn)
        outer.addLayout(btn_row)

        self.local_mode.toggled.connect(self._sync_storage_widgets)
        self.cloud_mode.toggled.connect(self._sync_storage_widgets)
        self.storage_provider.currentIndexChanged.connect(self._sync_storage_widgets)
        self._load_values(self.service.get_reference_preset())

    def _browse_project_base_dir(self):
        chosen = QFileDialog.getExistingDirectory(self, '选择工程基准目录', '')
        if chosen:
            self.fields['project_root'].setText(str(Path(chosen) / '*'))

    def _toggle_project_shader(self, checked):
        self.shader_sm6.setEnabled(not checked)
        self.shader_sm5.setEnabled(not checked)

    def _ensure_shader(self, checkbox, checked):
        if not checked and not self.shader_sm6.isChecked() and not self.shader_sm5.isChecked():
            checkbox.blockSignals(True)
            checkbox.setChecked(True)
            checkbox.blockSignals(False)

    def _sync_storage_widgets(self, *_):
        local = self.local_mode.isChecked()
        cloud = self.cloud_mode.isChecked()
        provider = self.storage_provider.currentData() or 'dogecloud'
        dogecloud = provider == 'dogecloud'
        self.storage_provider.setEnabled(cloud)
        self.fields['local_store_dir'].setEnabled(local)
        self.fields['bucket'].setEnabled(cloud)
        self.fields['cdn_base_url'].setEnabled(cloud)
        for key in ('endpoint', 'region'):
            self.fields[key].setEnabled(cloud and not dogecloud)

    def _load_values(self, data: dict):
        merged = clean_reference_preset(data)
        for key, edit in self.fields.items():
            edit.setText(str(merged.get(key, '')))
        self.channel.setCurrentText(str(merged.get('channel') or 'stable'))
        self.concurrency.setValue(int(merged.get('concurrency', 4)))
        self.local_mode.setChecked(bool(merged.get('enable_local_store', True)))
        self.cloud_mode.setChecked(bool(merged.get('enable_cloud_store', True)))
        self.storage_provider.setCurrentIndex(max(0, self.storage_provider.findData(merged.get('storage_provider') or 'dogecloud')))
        self.pack_mode.setCurrentIndex(max(0, self.pack_mode.findData(merged.get('pack_mode') or 'io')))
        self.pack_strategy.setCurrentIndex(max(0, self.pack_strategy.findData(merged.get('pack_strategy') or 'patch')))
        self.split_pak_size_mb.setValue(int(merged.get('split_pak_size_mb', 256)))
        self.cook_config.setCurrentText(str(merged.get('cook_config') or 'Shipping'))
        formats = {str(x).strip().upper() for x in (merged.get('shader_formats') or ['SM6'])}
        self.shader_project.setChecked(formats == {'PROJECT'})
        if not formats.intersection({'SM6', 'SM5'}):
            formats = {'SM6'}
        self.shader_sm6.blockSignals(True)
        self.shader_sm5.blockSignals(True)
        self.shader_sm6.setChecked('SM6' in formats)
        self.shader_sm5.setChecked('SM5' in formats)
        self.shader_sm6.blockSignals(False)
        self.shader_sm5.blockSignals(False)
        self.bloat_warn_patch_count.setValue(int(merged.get('bloat_warn_patch_count', 10)))
        self.bloat_warn_ratio_pct.setValue(int(merged.get('bloat_warn_ratio_pct', 20)))
        self.clean_cooked_before_full_cook.setChecked(bool(merged.get('clean_cooked_before_full_cook', True)))
        self.prune_orphan_cooked_after_stage.setChecked(bool(merged.get('prune_orphan_cooked_after_stage', True)))
        self.recook_after_cold_ddc.setChecked(bool(merged.get('recook_after_cold_ddc', True)))
        self._sync_storage_widgets()

    def _collect_values(self) -> dict:
        if self.shader_project.isChecked():
            shader_formats = ['PROJECT']
        else:
            shader_formats = [fmt for fmt, box in (('SM6', self.shader_sm6), ('SM5', self.shader_sm5)) if box.isChecked()] or ['SM6']
        payload = {key: edit.text().strip() for key, edit in self.fields.items()}
        payload.update(
            channel=self.channel.currentText().strip() or 'stable',
            concurrency=self.concurrency.value(),
            enable_local_store=self.local_mode.isChecked(),
            enable_cloud_store=self.cloud_mode.isChecked(),
            storage_provider=self.storage_provider.currentData() or 'dogecloud',
            pack_mode=self.pack_mode.currentData() or 'io',
            pack_strategy=self.pack_strategy.currentData() or 'patch',
            split_pak_size_mb=self.split_pak_size_mb.value(),
            cook_config=self.cook_config.currentText(),
            shader_formats=shader_formats,
            bloat_warn_patch_count=self.bloat_warn_patch_count.value(),
            bloat_warn_ratio_pct=self.bloat_warn_ratio_pct.value(),
            clean_cooked_before_full_cook=self.clean_cooked_before_full_cook.isChecked(),
            prune_orphan_cooked_after_stage=self.prune_orphan_cooked_after_stage.isChecked(),
            recook_after_cold_ddc=self.recook_after_cold_ddc.isChecked(),
        )
        return clean_reference_preset(payload)

    def _import_from_current_page(self):
        current = self.publisher_page._current_preset()
        current.pop('id', None)
        current.pop('svn_url', None)
        self._load_values(current)

    def _reset_to_factory(self):
        self._load_values(default_reference_preset())

    def _save_and_accept(self):
        try:
            saved = self.service.save_reference_preset(self._collect_values())
            self.publisher_page.config.reference_preset = saved
            self.accept()
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, '保存参考预设失败', str(exc))


class CreateFromReferencePresetDialog(QDialog):
    """输入 SVN 仓库地址，按参考预设自动推导并直接保存新预设。"""

    def __init__(self, publisher_page: OssPublisherPage, parent=None):
        super().__init__(parent or publisher_page)
        self.publisher_page = publisher_page
        self.service = OssPublisherService(lambda: publisher_page, storage=publisher_page.config.storage)
        self.created_result = None
        self.setWindowTitle('从参考预设新建')
        self.setMinimumWidth(580)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.svn_url_edit = QLineEdit()
        self.svn_url_edit.setPlaceholderText('例如：https://desktop-s1pa6na:8443/svn/TEST')
        form.addRow('SVN 仓库地址 *', self.svn_url_edit)

        self.preset_name_edit = QLineEdit()
        self.preset_name_edit.setPlaceholderText('留空则按参考预设 / SVN 提取名自动填写')
        form.addRow('预设名称（可选）', self.preset_name_edit)
        layout.addLayout(form)

        preview_box = QGroupBox('将自动生成的预设预览')
        preview_layout = QVBoxLayout(preview_box)
        self.preview_label = QLabel()
        self.preview_label.setWordWrap(True)
        preview_layout.addWidget(self.preview_label)
        layout.addWidget(preview_box)

        btn_row = QHBoxLayout()
        edit_ref_btn = QPushButton('编辑参考预设…')
        edit_ref_btn.clicked.connect(self._open_reference_settings)
        btn_row.addWidget(edit_ref_btn)
        btn_row.addStretch(1)
        self.create_btn = QPushButton('创建并保存预设')
        self.create_btn.clicked.connect(self._create_and_accept)
        cancel_btn = QPushButton('取消')
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.create_btn)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

        self.svn_url_edit.textChanged.connect(self._refresh_preview)
        self.preset_name_edit.textChanged.connect(self._refresh_preview)
        self._refresh_preview()

    def _open_reference_settings(self):
        dlg = ReferencePresetDialog(self.publisher_page, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._refresh_preview()

    def _refresh_preview(self):
        svn_url = self.svn_url_edit.text().strip()
        if not svn_url:
            ref = self.service.get_reference_preset()
            local_flag = '开启' if ref.get('enable_local_store') else '关闭'
            cloud_flag = '开启' if ref.get('enable_cloud_store') else '关闭'
            self.preview_label.setText(
                '请输入 SVN 仓库地址以预览自动推导结果。\n'
                f"当前参考预设：工程根目录 {ref.get('project_root')} · 本地存储 {local_flag} · 云端存储 {cloud_flag}"
            )
            return
        try:
            preview = self.service.preview_preset_from_reference(
                svn_url,
                preset_name=self.preset_name_edit.text().strip(),
            )
            p = preview['preset']
            local_flag = '开启' if p.get('enable_local_store') else '关闭'
            cloud_flag = '开启' if p.get('enable_cloud_store') else '关闭'
            local_dir = p.get('local_store_dir') or '（未设置，需补充或配置 LOCAPACHPATH）'
            self.preview_label.setText(
                f"• 提取目录名：{preview['extracted_name']}\n"
                f"• UE 工程根目录：{p.get('project_root')}\n"
                f"• Release 目录：{p.get('release_dir')}\n"
                f"• 预设名称 / 工程名 / Prefix：{p.get('preset_name')} / {p.get('project_name')} / {p.get('prefix')}\n"
                f"• 存储与凭证：本地存储 {local_flag}（{local_dir}） | 云端存储 {cloud_flag}（{p.get('storage_provider')}）\n"
                f"• 打包参数：{p.get('pack_mode')} · {p.get('pack_strategy')} · {p.get('split_pak_size_mb')} MB · {p.get('cook_config')} · {'/'.join(p.get('shader_formats') or [])}"
            )
        except ValueError as exc:
            self.preview_label.setText(f'⚠ {exc}')

    def _create_and_accept(self):
        try:
            self.created_result = self.service.create_preset_from_reference(
                self.svn_url_edit.text().strip(),
                preset_name=self.preset_name_edit.text().strip(),
            )
            self.accept()
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, '创建预设失败', str(exc))
            self.svn_url_edit.setFocus()
