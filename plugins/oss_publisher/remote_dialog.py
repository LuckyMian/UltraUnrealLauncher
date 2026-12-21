"""远端工程移除和瘦身的异步预览与确认弹窗。"""
from PySide6.QtWidgets import (
    QDialog, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMessageBox, QProgressBar, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout,
)


class RemoteMaintenanceDialog(QDialog):
    def __init__(self, mode, page, parent=None):
        super().__init__(parent or page)
        if mode not in ('delete', 'prune'):
            raise ValueError('未知的远端维护模式')
        self.mode = mode
        self.page = page
        self.plan = None
        self._busy = False
        self.setWindowTitle('移除远端文件' if mode == 'delete' else '远端瘦身（仅留最新版）')
        self.resize(900, 620)

        layout = QVBoxLayout(self)
        form = QGridLayout()
        form.addWidget(QLabel('工程名称（远端 Prefix）'), 0, 0)
        self.prefix_edit = QLineEdit()
        current = page.fields.get('prefix').text().strip() or page.fields.get('project_name').text().strip()
        self.prefix_edit.setText(current)
        form.addWidget(self.prefix_edit, 0, 1)
        self.scan_button = QPushButton('扫描远端预览')
        self.scan_button.clicked.connect(self.scan)
        form.addWidget(self.scan_button, 0, 2)
        layout.addLayout(form)

        self.summary = QLabel('请输入工程 Prefix 后扫描远端。')
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.table = QTableWidget()
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(['类型', '对象键', '大小'])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.setColumnWidth(0, 130)
        self.table.setColumnWidth(1, 560)
        self.table.setColumnWidth(2, 120)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(False)
        layout.addWidget(self.table, 1)

        self.confirm_edit = None
        if mode == 'delete':
            confirm_row = QHBoxLayout()
            confirm_row.addWidget(QLabel('再次输入工程名称确认移除'))
            self.confirm_edit = QLineEdit()
            self.confirm_edit.textChanged.connect(self._refresh_buttons)
            confirm_row.addWidget(self.confirm_edit, 1)
            layout.addLayout(confirm_row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        layout.addWidget(self.progress)
        buttons = QHBoxLayout()
        self.execute_button = QPushButton('确认彻底移除' if mode == 'delete' else '确认执行瘦身')
        self.execute_button.setEnabled(False)
        self.execute_button.clicked.connect(self.execute)
        if mode == 'delete':
            self.execute_button.setStyleSheet('color: #b42318; font-weight: 600;')
        buttons.addWidget(self.execute_button)
        self.cancel_button = QPushButton('取消任务')
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel)
        buttons.addWidget(self.cancel_button)
        close_button = QPushButton('关闭')
        close_button.clicked.connect(self.close)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)
        self.prefix_edit.textChanged.connect(self._prefix_changed)

    def _params(self):
        params = self.page.params()
        prefix = self.prefix_edit.text().strip().strip('/')
        if not prefix:
            raise ValueError('工程 Prefix 不能为空')
        params['project_prefix'] = prefix
        params['prefix'] = prefix
        params['batch_size'] = 500
        return params

    def _start(self, operation):
        if self._busy:
            return
        try:
            params = self._params()
            self.plan = None
            self.table.setRowCount(0)
            self.progress.setValue(0)
            self._busy = True
            self.scan_button.setEnabled(False)
            self.execute_button.setEnabled(False)
            self.cancel_button.setEnabled(True)
            self.summary.setText('正在扫描远端，请稍候…')
            job_type = type(self.page.job)
            self.job = job_type(self)
            self.job.event_received.connect(self._event)
            self.job.completed.connect(self._completed)
            self.job.start(operation, params, self.page.context.project_root, self.page.credentials())
        except (ValueError, OSError, RuntimeError) as exc:
            self._busy = False
            self.summary.setText(str(exc))

    def scan(self):
        operation = 'remote_delete_plan' if self.mode == 'delete' else 'remote_prune_plan'
        self._start(operation)

    def execute(self):
        if self.plan is None:
            return
        if self.mode == 'delete':
            target = self.prefix_edit.text().strip().strip('/')
            if not self.confirm_edit or self.confirm_edit.text().strip().strip('/') != target:
                return
            answer = QMessageBox.question(
                self, '确认彻底移除', f'将移除工程 {target} 的全部远端文件。确认继续？',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        operation = 'remote_delete_execute' if self.mode == 'delete' else 'remote_prune_execute'
        self._start(operation)

    def cancel(self):
        if self._busy:
            self.job.cancel()

    def _event(self, event):
        self.page._event(event)
        if event.get('event') == 'progress':
            total = int(event.get('bytes_total') or event.get('total') or 0)
            done = int(event.get('bytes_done') if event.get('bytes_total') else event.get('completed', 0) or 0)
            self.progress.setValue(min(100, int(done * 100 / total)) if total else 0)
            return
        if event.get('event') == 'error':
            self.summary.setText(str(event.get('message', '远端维护失败')))

    def _completed(self, ok):
        self._busy = False
        self.scan_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        result = self.job.last_result or {}
        data = result.get('data', {}) if isinstance(result, dict) else {}
        operation = result.get('operation') if isinstance(result, dict) else ''
        if not ok:
            self._refresh_buttons()
            return
        self.plan = data
        self._render_plan(data)
        if not operation.endswith('_plan'):
            self.summary.setText(self.summary.text() + '执行完成。')
        self.progress.setValue(100)
        self._refresh_buttons()

    @staticmethod
    def _format_bytes(value):
        value = int(value or 0)
        units = ('B', 'KiB', 'MiB', 'GiB', 'TiB')
        index = 0
        amount = float(value)
        while amount >= 1024 and index < len(units) - 1:
            amount /= 1024
            index += 1
        return f'{amount:.1f} {units[index]}' if index else f'{value} B'

    def _render_plan(self, data):
        if self.mode == 'delete':
            total = int(data.get('total_objects', 0) or 0)
            size = int(data.get('total_bytes', 0) or 0)
            channels = ', '.join(data.get('channels', [])) or '无'
            self.summary.setText(f'扫描到 {total} 个对象，共 {self._format_bytes(size)}。渠道：{channels}')
            rows = [('待移除', item) for item in data.get('objects', [])]
        else:
            old_count = int(data.get('old_manifest_count', 0) or 0)
            orphan_count = int(data.get('orphan_object_count', 0) or 0)
            release = int(data.get('estimated_release_bytes', 0) or 0)
            kept = ', '.join(f'{item.get("channel")}={item.get("version")}' for item in data.get('kept_channels', [])) or '无'
            self.summary.setText(f'保留最新版：{kept}' + chr(10) + f'拟删除旧清单 {old_count} 个、孤立对象 {orphan_count} 个，预计释放 {self._format_bytes(release)}。')
            rows = [('旧清单', item) for item in data.get('old_manifests', [])]
            rows.extend(('孤立对象', item) for item in data.get('orphan_objects', []))
        self.table.setRowCount(len(rows))
        for row, (kind, item) in enumerate(rows):
            self.table.setItem(row, 0, QTableWidgetItem(kind))
            self.table.setItem(row, 1, QTableWidgetItem(str(item.get('key', ''))))
            self.table.setItem(row, 2, QTableWidgetItem(self._format_bytes(item.get('size', 0))))

    def _prefix_changed(self):
        if not self._busy:
            self.plan = None
            self.table.setRowCount(0)
            self.summary.setText('请输入工程 Prefix 后扫描远端。')
        self._refresh_buttons()

    def _refresh_buttons(self):
        if self._busy or self.plan is None:
            self.execute_button.setEnabled(False)
            return
        if self.mode == 'delete':
            target = self.prefix_edit.text().strip().strip('/')
            confirmed = self.confirm_edit and self.confirm_edit.text().strip().strip('/') == target
            self.execute_button.setEnabled(bool(target and confirmed and self.plan.get('total_objects', 0)))
        else:
            self.execute_button.setEnabled(bool(self.plan.get('total_delete_objects', 0)))

    def shutdown(self):
        job = getattr(self, 'job', None)
        if job is not None:
            job.shutdown()
            self.job = None
        self._busy = False

    def closeEvent(self, event):
        if self._busy:
            self.job.cancel()
        event.accept()
