"""Asynchronous comparison of local releases/manifests or the remote latest."""
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)
from .page import WorkerJob, configure_table


class DiffDialog(QDialog):
    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.setWindowTitle('双版本分包差异')
        self.resize(920, 720)
        self.report = ''
        self.job = WorkerJob(self)
        self.job.event_received.connect(self._event)
        self.job.busy_changed.connect(self._busy)
        self.job.completed.connect(self._completed)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.source = QComboBox()
        self.source.addItems(['本地旧 Release 目录', '本地旧 manifest.json', '当前配置远端 latest.json'])
        self.source.currentIndexChanged.connect(lambda index: self.old_path.setEnabled(index != 2))
        form.addRow('旧版来源', self.source)
        self.old_path = QLineEdit()
        self.new_path = QLineEdit(page.fields['release_dir'].text())
        for label, edit, old in [('旧版位置', self.old_path, True), ('新版目录', self.new_path, False)]:
            row = QHBoxLayout()
            row.addWidget(edit, 1)
            browse = QPushButton('浏览…')
            browse.clicked.connect(lambda checked=False, target=edit, is_old=old: self._browse(target, is_old))
            row.addWidget(browse)
            form.addRow(label, row)
        layout.addLayout(form)
        self.summary = QLabel('选择两个版本后开始对比；不会修改源目录。')
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.table = QTableWidget()
        configure_table(self.table, ['分包/分组 ID', '状态', '增量字节'], [360, 160, 180])
        layout.addWidget(self.table)
        self.report_view = QPlainTextEdit()
        self.report_view.setReadOnly(True)
        layout.addWidget(self.report_view)
        row = QHBoxLayout()
        self.run_button = QPushButton('开始对比')
        self.run_button.clicked.connect(self.run_diff)
        self.copy_button = QPushButton('一键复制 Markdown 报告')
        self.copy_button.setEnabled(False)
        self.copy_button.clicked.connect(self.copy_report)
        self.cancel_button = QPushButton('取消任务')
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.job.cancel)
        row.addWidget(self.run_button)
        row.addWidget(self.copy_button)
        row.addWidget(self.cancel_button)
        layout.addLayout(row)

    def _browse(self, edit, old):
        if old and self.source.currentIndex() == 1:
            value, _ = QFileDialog.getOpenFileName(self, '选择旧版清单', edit.text(), 'JSON (*.json)')
        else:
            value = QFileDialog.getExistingDirectory(self, '选择 Release 目录', edit.text())
        if value:
            edit.setText(value)

    def run_diff(self):
        if self.job.busy:
            return
        try:
            params = self.page.params()
            old = 'remote_latest' if self.source.currentIndex() == 2 else self.old_path.text().strip()
            new = self.new_path.text().strip()
            if not old or not new:
                raise ValueError('请选择旧版本来源和新版目录')
            params.update(old=old, new=new, old_version='old', new_version=params.get('version') or 'new', markdown=True)
            self.job.start('diff', params, self.page.context.project_root, self.page.credentials())
        except (ValueError, OSError, RuntimeError) as exc:
            self.summary.setText(str(exc))

    def _busy(self, busy):
        self.run_button.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)
        if busy:
            self.copy_button.setEnabled(False)
            self.summary.setText('正在对比…')

    def _event(self, event):
        if event.get('event') == 'error':
            self.summary.setText(event.get('message', '对比失败'))
        if event.get('event') == 'result' and event.get('ok'):
            data = event['data']
            self.report = data['report']
            self.report_view.setPlainText(self.report)
            largest = data.get('largest_changed_file')
            self.summary.setText(f"体积 {data['old_total_bytes']:,} → {data['new_total_bytes']:,} 字节；增量 {data['delta_download_bytes']:,} 字节（{data['delta_ratio']:.2%}）\n模式 {data['old_pack_mode']} → {data['new_pack_mode']}；最大变更：{largest['path'] if largest else '无'}")
            rows = [(key, '变更') for key in data['changed_pak_ids']] + [(key, '移除') for key in data['removed_pak_ids']]
            self.table.setRowCount(len(rows))
            for row, (key, status) in enumerate(rows):
                size = sum(f['size'] for f in data['added_files'] + data['modified_files'] if f.get('pak_id') == key)
                for column, value in enumerate([key, status, str(size)]):
                    self.table.setItem(row, column, QTableWidgetItem(value))

    def _completed(self, ok):
        self.copy_button.setEnabled(ok and bool(self.report))
        if not ok and self.summary.text() == '正在对比…':
            self.summary.setText('对比已停止或失败，可重试。')

    def copy_report(self):
        if self.report:
            QApplication.clipboard().setText(self.report)

    def shutdown(self):
        self.job.shutdown()

    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)
