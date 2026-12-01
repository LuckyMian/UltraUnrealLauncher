"""Asynchronous comparison of local releases/manifests or the remote latest."""
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)
from .page import PakContentsDialog, WorkerJob, configure_table


def _format_bytes(value):
    size = float(max(0, int(value or 0)))
    for unit in ('B', 'KiB', 'MiB', 'GiB'):
        if size < 1024.0 or unit == 'GiB':
            return f'{int(size)} B' if unit == 'B' else f'{size:.1f} {unit}'
        size /= 1024.0
    return f'{int(value or 0)} B'


def _preview_files(entries, has_inner_files):
    if not entries:
        return '无文件'
    names = [Path(str(item.get('path', ''))).name for item in entries[:3] if item.get('path')]
    head = '、'.join(names)
    kind = '个包内文件' if has_inner_files else '个产物文件'
    if len(entries) > 3:
        return f'{head} 等 {len(entries)} {kind}'
    return f'{head}（共 {len(entries)} {kind}）'


class DiffDialog(QDialog):
    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.setWindowTitle('双版本分包差异')
        self.resize(980, 740)
        self.report = ''
        self._rows = []
        self._child_dialogs = []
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
        configure_table(
            self.table,
            ['分包/分组 ID', '状态', '包内文件数', '增量大小', '包内内容摘要（双击查看全部）'],
            [260, 80, 120, 120, 340],
        )
        self.table.cellDoubleClicked.connect(self._show_pak_contents)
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

    def _build_rows(self, data):
        added_paks = list(data.get('added_pak_ids') or [])
        modified_paks = list(data.get('modified_pak_ids') or [])
        removed_paks = list(data.get('removed_pak_ids') or [])
        if not added_paks and not modified_paks and data.get('changed_pak_ids'):
            modified_paks = list(data['changed_pak_ids'])
        pak_details = data.get('pak_details') or {}
        changed_files = list(data.get('added_files') or []) + list(data.get('modified_files') or [])
        removed_files = list(data.get('removed_files') or [])
        rows = []
        for pak_id, status_label in (
            [(pid, '新增') for pid in added_paks]
            + [(pid, '修改') for pid in modified_paks]
            + [(pid, '移除') for pid in removed_paks]
        ):
            detail = pak_details.get(pak_id)
            if isinstance(detail, dict):
                entries = list(detail.get('files') or [])
                artifacts = list(detail.get('artifacts') or [])
                has_inner = bool(detail.get('has_inner_files'))
                role = str(detail.get('role') or '')
                is_container = bool(detail.get('is_container'))
                delta_bytes = int(detail.get('delta_bytes', 0) or 0)
                total_bytes = int(detail.get('artifact_bytes', delta_bytes) or 0)
            else:
                src = removed_files if status_label == '移除' else changed_files
                matched = [f for f in src if f.get('pak_id') == pak_id]
                entries = [{'path': f['path'], 'size': int(f.get('size', 0) or 0)} for f in matched]
                artifacts = [f['path'] for f in matched]
                has_inner = False
                role = ''
                is_container = any(p.lower().endswith('.utoc') for p in artifacts)
                delta_bytes = 0 if status_label == '移除' else sum(int(f.get('size', 0) or 0) for f in matched)
                total_bytes = sum(int(f.get('size', 0) or 0) for f in matched)
            kind = 'IoStore' if is_container else 'pak / 其他'
            if role:
                kind = f'{kind} · {role}'
            rows.append({
                'id': pak_id,
                'status': status_label,
                'kind': kind,
                'artifacts': artifacts,
                'files': entries,
                'has_inner_files': has_inner,
                'delta_bytes': delta_bytes,
                'total_bytes': total_bytes,
            })
        runtime_changed = [f for f in changed_files if not f.get('pak_id')]
        runtime_removed = [f for f in removed_files if not f.get('pak_id')]
        if runtime_changed or runtime_removed:
            runtime_entries = [
                {'path': f['path'], 'size': int(f.get('size', 0) or 0)}
                for f in sorted(runtime_changed + runtime_removed, key=lambda item: str(item.get('path', '')).lower())
            ]
            runtime_delta = sum(int(f.get('size', 0) or 0) for f in runtime_changed)
            runtime_status = '移除' if not runtime_changed else '变更'
            rows.append({
                'id': '运行时文件',
                'status': runtime_status,
                'kind': '非分包文件',
                'artifacts': [item['path'] for item in runtime_entries],
                'files': runtime_entries,
                'has_inner_files': False,
                'delta_bytes': runtime_delta,
                'total_bytes': sum(item['size'] for item in runtime_entries),
            })
        return rows, added_paks, modified_paks, removed_paks

    def _event(self, event):
        if event.get('event') == 'error':
            self.summary.setText(event.get('message', '对比失败'))
        if event.get('event') == 'result' and event.get('ok'):
            data = event['data']
            self.report = data['report']
            self.report_view.setPlainText(self.report)
            largest = data.get('largest_changed_file')
            rows, added_paks, modified_paks, removed_paks = self._build_rows(data)
            self._rows = rows
            pak_summary_parts = []
            if added_paks:
                pak_summary_parts.append(f"新增分包 {len(added_paks)} 个（{'、'.join(added_paks[:4])}{'…' if len(added_paks) > 4 else ''}）")
            else:
                pak_summary_parts.append('新增分包 0 个')
            if modified_paks:
                pak_summary_parts.append(f"修改分包 {len(modified_paks)} 个（{'、'.join(modified_paks[:4])}{'…' if len(modified_paks) > 4 else ''}）")
            else:
                pak_summary_parts.append('修改分包 0 个')
            if removed_paks:
                pak_summary_parts.append(f"移除分包 {len(removed_paks)} 个（{'、'.join(removed_paks[:4])}{'…' if len(removed_paks) > 4 else ''}）")
            else:
                pak_summary_parts.append('移除分包 0 个')
            self.summary.setText(
                f"体积 {data['old_total_bytes']:,} → {data['new_total_bytes']:,} 字节；"
                f"增量 {data['delta_download_bytes']:,} 字节（{data['delta_ratio']:.2%}）\n"
                f"模式 {data['old_pack_mode']} → {data['new_pack_mode']}；"
                f"最大变更：{largest['path'] if largest else '无'}\n"
                f"{' | '.join(pak_summary_parts)}；双击任意行可查看包内文件清单"
            )
            self.table.setRowCount(len(rows))
            for row, item in enumerate(rows):
                entries = item['files']
                artifacts = item['artifacts']
                count_text = (
                    f"{len(entries)} ({len(artifacts)}产物)"
                    if item['has_inner_files']
                    else f"{len(entries)} 产物"
                )
                delta_text = '—' if item['status'] == '移除' else _format_bytes(item['delta_bytes'])
                preview = _preview_files(entries, item['has_inner_files'])
                values = [item['id'], item['status'], count_text, delta_text, preview]
                tooltip_files = '\n'.join(str(entry.get('path', '')) for entry in entries[:12])
                if len(entries) > 12:
                    tooltip_files += f'\n… 共 {len(entries)} 项（双击查看全部）'
                for column, value in enumerate(values):
                    cell = QTableWidgetItem(value)
                    if column == 3 and item['status'] != '移除':
                        cell.setToolTip(f"{item['delta_bytes']:,} 字节")
                    elif column == 4 and tooltip_files:
                        cell.setToolTip(tooltip_files)
                    else:
                        cell.setToolTip(value)
                    self.table.setItem(row, column, cell)

    def _show_pak_contents(self, row, _column):
        if row < 0 or row >= len(self._rows):
            return None
        item = self._rows[row]
        entries = list(item.get('files') or [])
        artifacts = list(item.get('artifacts') or [])
        summary_parts = [
            f"分组：{item['id']}",
            f"差异状态：{item['status']}",
            f"类型：{item['kind']}",
            f"{'包内文件' if item.get('has_inner_files') else '文件数量'}：{len(entries)} 个",
            f"体积：{_format_bytes(item.get('total_bytes', 0))}",
        ]
        summary = ' | '.join(summary_parts)
        if not item.get('has_inner_files') and item['id'] != '运行时文件':
            summary += '\n提示：该版本来源未提供 PakManifest.json，当前仅显示物理产物文件。'
        if artifacts and item['id'] != '运行时文件':
            summary += '\n产物文件：' + '、'.join(artifacts[:6]) + (f' 等 {len(artifacts)} 个' if len(artifacts) > 6 else '')
        dialog = PakContentsDialog(item['id'], summary, entries, _format_bytes, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._child_dialogs.append(dialog)
        dialog.finished.connect(lambda _result, d=dialog: self._forget_child(d))
        dialog.show()
        return dialog

    def _forget_child(self, dialog):
        if dialog in self._child_dialogs:
            self._child_dialogs.remove(dialog)

    def _completed(self, ok):
        self.copy_button.setEnabled(ok and bool(self.report))
        if not ok and self.summary.text() == '正在对比…':
            self.summary.setText('对比已停止或失败，可重试。')

    def copy_report(self):
        if self.report:
            QApplication.clipboard().setText(self.report)

    def shutdown(self):
        for dialog in list(self._child_dialogs):
            dialog.close()
        self._child_dialogs.clear()
        self.job.shutdown()

    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)
