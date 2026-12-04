"""「OSS 发布管理」→「项目瘦身」页签与未提交改动硬拦截弹窗。"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .models import (
    CAT_PROJECT_CONTENT,
    CAT_RELEASE,
    CAT_SAVED,
    CAT_SVN_META,
    SlimRecord,
    SlimScanResult,
    SvnCheckReport,
    format_bytes,
)
from .store import SlimRecordStore


def _configure_interactive_table(table: QTableWidget, labels: list[str], widths: list[int]) -> None:
    table.setColumnCount(len(labels))
    table.setHorizontalHeaderLabels(labels)
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    header.setStretchLastSection(False)
    for idx, width in enumerate(widths):
        table.setColumnWidth(idx, width)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setAlternatingRowColors(True)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)


class DirtySvnCommitDialog(QDialog):
    """瘦身前检测到未提交 SVN 改动时的硬拦截确认弹窗。"""

    def __init__(
        self,
        report: SvnCheckReport,
        *,
        on_open_vcs_panel: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle('检测到未提交的 SVN 改动 · 已拦截瘦身')
        self.resize(820, 480)
        self._report = report

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        rel_hint = (
            f'，其中包含 {report.release_dirty_count} 项 release 产物改动/未上库文件'
            if report.release_dirty_count > 0
            else ''
        )
        intro = QLabel(
            f'当前项目检测到 {len(report.dirty_items)} 项未提交的 SVN 改动{rel_hint}。\n'
            '为防止误删本地改动或未提交至 SVN 的 release 产物，已硬拦截本次瘦身。\n\n'
            '是否先将这些改动提交到 SVN，提交完成后自动继续执行瘦身清理？'
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.table = QTableWidget()
        _configure_interactive_table(
            self.table,
            ['文件路径', 'SVN 状态', '所属区域'],
            [440, 160, 150],
        )
        self.table.setRowCount(len(report.dirty_items))
        for row, item in enumerate(report.dirty_items):
            path_item = QTableWidgetItem(item.path)
            path_item.setToolTip(item.full_path)
            status_item = QTableWidgetItem(item.status_label)
            area_item = QTableWidgetItem('release 产物（需上库）' if item.in_release else '工程目录')
            self.table.setItem(row, 0, path_item)
            self.table.setItem(row, 1, status_item)
            self.table.setItem(row, 2, area_item)
        layout.addWidget(self.table, 1)

        msg_row = QHBoxLayout()
        msg_row.addWidget(QLabel('提交说明：'))
        self.commit_msg_edit = QLineEdit('chore(release): 瘦身前提交本地改动与 release 产物')
        msg_row.addWidget(self.commit_msg_edit, 1)
        layout.addLayout(msg_row)

        buttons = QHBoxLayout()
        if on_open_vcs_panel is not None:
            open_vcs_btn = QPushButton('打开 SVN 检查面板…')
            open_vcs_btn.clicked.connect(on_open_vcs_panel)
            buttons.addWidget(open_vcs_btn)
        buttons.addStretch()
        cancel_btn = QPushButton('否，取消瘦身')
        cancel_btn.clicked.connect(self.reject)
        commit_btn = QPushButton('是，提交并继续瘦身')
        commit_btn.setDefault(True)
        commit_btn.clicked.connect(self._confirm_commit)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(commit_btn)
        layout.addLayout(buttons)

    def _confirm_commit(self) -> None:
        if not self.commit_msg_edit.text().strip():
            QMessageBox.warning(self, '提示', '请填写 SVN 提交说明。')
            return
        self.accept()

    @property
    def commit_message(self) -> str:
        return self.commit_msg_edit.text().strip()


class SlimmingTab(QWidget):
    """「OSS 发布管理」第 4 个页签：项目瘦身、SVN 清理与一键还原。"""

    def __init__(
        self,
        context,
        get_target_info: Callable[[], dict],
        worker_job_factory: Callable[[QWidget], object],
        *,
        records_path: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName('moduleCard')
        self.context = context
        self._get_target_info = get_target_info
        self._records_path = Path(records_path) if records_path else (
            Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation))
            / 'UltraUnrealLauncher' / 'oss_slim_records.json'
        )
        self.store = SlimRecordStore(self._records_path)
        self._last_scan: SlimScanResult | None = None
        self._last_report: SvnCheckReport | None = None
        self._pending_slim_categories: list[str] = []
        self._current_op = ''

        self.job = worker_job_factory(self)
        self.job.event_received.connect(self._on_worker_event)
        self.job.busy_changed.connect(self._on_busy_changed)
        self.job.completed.connect(self._on_worker_completed)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        # 顶部目标与 SVN 状态概览
        info_group = QGroupBox('当前目标项目与 SVN 状态（SVN 版 · Git 预留）')
        info_layout = QVBoxLayout(info_group)
        self.target_label = QLabel('未选择 UE 工程根目录')
        self.target_label.setWordWrap(True)
        self.svn_label = QLabel('SVN 状态：尚未扫描或检查')
        self.svn_label.setWordWrap(True)
        info_layout.addWidget(self.target_label)
        info_layout.addWidget(self.svn_label)

        top_btns = QHBoxLayout()
        self.scan_btn = QPushButton('扫描体积')
        self.check_svn_btn = QPushButton('SVN 状态预检')
        self.cleanup_svn_btn = QPushButton('清理 SVN 仓库 (Cleanup)')
        self.cleanup_svn_btn.setToolTip('执行 svn cleanup --vacuum-pristines，回收 .svn 历史冗余缓存以缩小体积')
        self.open_vcs_btn = QPushButton('打开 SVN 面板…')
        self.open_vcs_btn.setVisible(self._has_vcs_service())
        for btn in (self.scan_btn, self.check_svn_btn, self.cleanup_svn_btn, self.open_vcs_btn):
            top_btns.addWidget(btn)
        top_btns.addStretch()
        info_layout.addLayout(top_btns)
        layout.addWidget(info_group)

        # 中部：四大瘦身勾选表格
        slim_group = QGroupBox('选择要删除瘦身的内容（删除核心内容 / release / .svn 前将强制硬拦截检查 SVN）')
        slim_layout = QVBoxLayout(slim_group)
        self.category_table = QTableWidget()
        _configure_interactive_table(
            self.category_table,
            ['选择', '瘦身分类', '包含内容', '占用体积', '风险与说明'],
            [64, 210, 220, 110, 320],
        )
        self.category_table.setMinimumHeight(168)
        self.category_table.itemChanged.connect(self._update_selected_summary)
        slim_layout.addWidget(self.category_table)

        slim_action_row = QHBoxLayout()
        self.preserve_pak_manifest_checkbox = QCheckBox('删除 release 时保留 PakManifest.json（防止重打重置为 1.00）')
        self.preserve_pak_manifest_checkbox.setChecked(True)
        slim_action_row.addWidget(self.preserve_pak_manifest_checkbox)
        self.selected_summary_label = QLabel('已勾选预计释放：0 B')
        slim_action_row.addWidget(self.selected_summary_label, 1)
        self.execute_slim_btn = QPushButton('执行项目瘦身…')
        self.restore_current_btn = QPushButton('一键还原当前项目…')
        self.cancel_btn = QPushButton('取消任务')
        self.cancel_btn.setEnabled(False)
        for btn in (self.execute_slim_btn, self.restore_current_btn, self.cancel_btn):
            slim_action_row.addWidget(btn)
        slim_layout.addLayout(slim_action_row)
        layout.addWidget(slim_group)

        # 底部：已记录的可还原项目档案
        rec_group = QGroupBox('已记录的项目瘦身 / 还原档案（即使全删目录也可按记录一键还原，绝不还原 Cook 缓存）')
        rec_layout = QVBoxLayout(rec_group)
        self.records_table = QTableWidget()
        _configure_interactive_table(
            self.records_table,
            ['项目名', '本地路径', 'SVN 仓库地址', '本地现状', '上次瘦身时间', '上次释放'],
            [120, 230, 260, 150, 145, 95],
        )
        self.records_table.setMinimumHeight(130)
        rec_layout.addWidget(self.records_table)

        rec_btns = QHBoxLayout()
        self.restore_record_btn = QPushButton('还原选中项目…')
        self.delete_record_btn = QPushButton('移除选中记录')
        self.refresh_records_btn = QPushButton('刷新档案列表')
        for btn in (self.restore_record_btn, self.delete_record_btn, self.refresh_records_btn):
            rec_btns.addWidget(btn)
        rec_btns.addStretch()
        rec_layout.addLayout(rec_btns)
        layout.addWidget(rec_group)

        self.status_label = QLabel('就绪：点击「扫描体积」查看当前项目占用，或从下方档案直接还原已瘦身项目。')
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        # 信号绑定
        self.scan_btn.clicked.connect(self.start_scan)
        self.check_svn_btn.clicked.connect(self.start_check_svn)
        self.cleanup_svn_btn.clicked.connect(self.start_cleanup_svn)
        self.open_vcs_btn.clicked.connect(self._open_vcs_panel)
        self.execute_slim_btn.clicked.connect(self.start_slim)
        self.restore_current_btn.clicked.connect(self.start_restore_current)
        self.cancel_btn.clicked.connect(self.job.cancel)
        self.restore_record_btn.clicked.connect(self.start_restore_selected_record)
        self.delete_record_btn.clicked.connect(self._delete_selected_record)
        self.refresh_records_btn.clicked.connect(self.reload_records)

        self._init_default_category_rows()
        self.sync_context_display()
        self.reload_records()

    def _has_vcs_service(self) -> bool:
        return bool(self.context is not None and hasattr(self.context, 'has_service') and self.context.has_service('vcs.checker'))

    def _get_vcs_service(self):
        if self._has_vcs_service():
            return self.context.get_service('vcs.checker')
        return None

    def _open_vcs_panel(self, target_root: str | bool = '') -> None:
        service = self._get_vcs_service()
        if service is None:
            return
        info = self._get_target_info()
        root = target_root.strip() if isinstance(target_root, str) and target_root.strip() else info.get('project_root', '').strip()
        if not root:
            QMessageBox.information(self, '提示', '请先在「本地打包」中配置 UE 工程根目录。')
            return
        service.open_repo_checker(root, info.get('project_name') or Path(root).name, parent=self)

    def _log(self, level: str, message: str) -> None:
        if self.context is None:
            return
        if level == 'error' and hasattr(self.context, 'log_error'):
            self.context.log_error(message, '项目瘦身')
        elif level == 'warning' and hasattr(self.context, 'log_warning'):
            self.context.log_warning(message, '项目瘦身')
        elif hasattr(self.context, 'log_info'):
            self.context.log_info(message, '项目瘦身')

    def _init_default_category_rows(self) -> None:
        defaults = [
            (CAT_SAVED, 'Saved（含 Cook 与编译缓存）', 'Saved / Intermediate / Binaries / DerivedDataCache 等', True, 'Cook 缓存已在 Zen Server 中，安全可删'),
            (CAT_RELEASE, 'release（发布产物目录）', 'release/', False, 'release 需提交至 SVN；删除前强制检查是否干净'),
            (CAT_PROJECT_CONTENT, 'Content + 其他核心项目内容', 'Config / Content / Source / Plugins / *.uproject', False, '删前强制检查 SVN 干净；留 .svn 可离线 revert 还原'),
            (CAT_SVN_META, '.svn（版本库元数据）', '.svn/', False, '删后还原需重新 checkout；删前自动记录 SVN 地址'),
        ]
        self.category_table.blockSignals(True)
        self.category_table.setRowCount(len(defaults))
        for row, (cat_id, label, summary, checked, note) in enumerate(defaults):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            chk.setData(Qt.ItemDataRole.UserRole, cat_id)
            chk.setData(Qt.ItemDataRole.UserRole + 1, 0)
            self.category_table.setItem(row, 0, chk)
            self.category_table.setItem(row, 1, QTableWidgetItem(label))
            self.category_table.setItem(row, 2, QTableWidgetItem(summary))
            self.category_table.setItem(row, 3, QTableWidgetItem('未扫描'))
            self.category_table.setItem(row, 4, QTableWidgetItem(note))
        self.category_table.blockSignals(False)
        self._update_selected_summary()

    def sync_context_display(self) -> None:
        info = self._get_target_info()
        root = info.get('project_root', '').strip()
        rel = info.get('release_dir', '').strip() or (str(Path(root) / 'release') if root else '')
        if root:
            self.target_label.setText(f'当前工程：{root}\nRelease 目录：{rel}')
        else:
            self.target_label.setText('未选择 UE 工程根目录（请先在「本地打包」页签填写或选择预设）。')
        self.open_vcs_btn.setVisible(self._has_vcs_service())

    def _base_params(self) -> dict:
        info = self._get_target_info()
        return {
            'project_root': info.get('project_root', '').strip(),
            'release_dir': info.get('release_dir', '').strip(),
            'project_name': info.get('project_name', '').strip(),
            'preset_id': info.get('preset_id', '').strip(),
            'records_path': str(self._records_path),
        }

    def selected_categories(self) -> list[str]:
        result: list[str] = []
        for row in range(self.category_table.rowCount()):
            item = self.category_table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                cat_id = str(item.data(Qt.ItemDataRole.UserRole) or '')
                if cat_id:
                    result.append(cat_id)
        return result

    def _update_selected_summary(self) -> None:
        total = 0
        count = 0
        for row in range(self.category_table.rowCount()):
            item = self.category_table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                count += 1
                size_val = item.data(Qt.ItemDataRole.UserRole + 1)
                if isinstance(size_val, int):
                    total += size_val
        self.selected_summary_label.setText(f'已勾选 {count} 项，预计释放：{format_bytes(total)}')

    def _render_scan(self, scan: SlimScanResult, svn_info: dict | None = None) -> None:
        self._last_scan = scan
        # 保留用户当前的勾选状态
        checked_ids = set(self.selected_categories())
        self.category_table.blockSignals(True)
        self.category_table.setRowCount(len(scan.categories))
        for row, cat in enumerate(scan.categories):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            is_checked = cat.id in checked_ids if checked_ids else cat.default_checked
            chk.setCheckState(Qt.CheckState.Checked if is_checked else Qt.CheckState.Unchecked)
            chk.setData(Qt.ItemDataRole.UserRole, cat.id)
            chk.setData(Qt.ItemDataRole.UserRole + 1, cat.size_bytes)
            self.category_table.setItem(row, 0, chk)
            self.category_table.setItem(row, 1, QTableWidgetItem(cat.label))
            summary_item = QTableWidgetItem(cat.summary)
            summary_item.setToolTip('\n'.join(cat.paths))
            self.category_table.setItem(row, 2, summary_item)
            self.category_table.setItem(row, 3, QTableWidgetItem(format_bytes(cat.size_bytes) if cat.exists else '0 B（无）'))
            note_item = QTableWidgetItem(cat.risk_note)
            note_item.setToolTip(cat.risk_note)
            self.category_table.setItem(row, 4, note_item)
        self.category_table.blockSignals(False)
        self._update_selected_summary()

        if svn_info and svn_info.get('url'):
            rev = svn_info.get('revision', '')
            self.svn_label.setText(f'SVN 仓库：{svn_info["url"]}（r{rev}） | 当前总占用：{format_bytes(scan.total_bytes)}')
        elif scan.vcs_type == 'git':
            self.svn_label.setText(f'检测到 Git 仓库（Git 瘦身暂未实现，本期仅支持 SVN） | 总占用：{format_bytes(scan.total_bytes)}')
        elif not scan.project_exists:
            self.svn_label.setText('本地项目目录不存在（如已全删，请点击「一键还原当前项目…」或从下方档案还原）。')
        elif not scan.has_svn_meta:
            self.svn_label.setText(f'本地未检测到 .svn 目录 | 总占用：{format_bytes(scan.total_bytes)}')
        else:
            self.svn_label.setText(f'已检测到 .svn 工作副本 | 总占用：{format_bytes(scan.total_bytes)}')

    def reload_records(self) -> None:
        self.store.load()
        self._render_records(self.store.records)

    def _render_records(self, records: list[SlimRecord]) -> None:
        self.records_table.setRowCount(len(records))
        for row, rec in enumerate(records):
            root_path = Path(rec.local_project_root)
            if (root_path / '.svn').is_dir():
                local_state = '保留 .svn（可离线 revert）'
            elif root_path.is_dir():
                local_state = '无 .svn（需重新 checkout）'
            else:
                local_state = '目录已清空（需重新 checkout）'

            name_item = QTableWidgetItem(rec.project_name or root_path.name)
            name_item.setData(Qt.ItemDataRole.UserRole, rec.id)
            path_item = QTableWidgetItem(rec.local_project_root)
            path_item.setToolTip(rec.local_project_root)
            url_item = QTableWidgetItem(rec.svn_url or '（未记录）')
            url_item.setToolTip(rec.svn_url)
            state_item = QTableWidgetItem(local_state)
            time_item = QTableWidgetItem(rec.last_slim_at or '—')
            freed_item = QTableWidgetItem(format_bytes(rec.last_freed_bytes) if rec.last_freed_bytes else '—')

            for col, cell in enumerate((name_item, path_item, url_item, state_item, time_item, freed_item)):
                self.records_table.setItem(row, col, cell)

    def _start_op(self, operation: str, params: dict, status_text: str) -> None:
        if self.job.busy:
            QMessageBox.information(self, '提示', '当前已有瘦身/还原任务在运行，请等待完成或先取消。')
            return
        self._current_op = operation
        self.status_label.setText(status_text)
        root_dir = getattr(self.context, 'project_root', None) or Path.cwd()
        self.job.start(operation, params, root_dir, {})

    def start_scan(self) -> None:
        params = self._base_params()
        if not params['project_root']:
            QMessageBox.information(self, '提示', '请先在「本地打包」页签填写或选择 UE 工程根目录。')
            return
        self.sync_context_display()
        self._start_op('slim_scan', params, '正在扫描项目目录体积…')

    def start_check_svn(self) -> None:
        params = self._base_params()
        if not params['project_root']:
            QMessageBox.information(self, '提示', '请先在「本地打包」页签填写或选择 UE 工程根目录。')
            return
        self.sync_context_display()
        self._start_op('slim_check_svn', params, '正在检查 SVN 工作副本与 release 状态…')

    def start_cleanup_svn(self) -> None:
        params = self._base_params()
        if not params['project_root']:
            QMessageBox.information(self, '提示', '请先在「本地打包」页签填写或选择 UE 工程根目录。')
            return
        params['vacuum_pristines'] = True
        self._start_op('slim_cleanup_svn', params, '正在执行 SVN Cleanup 并回收 pristine 冗余缓存…')

    def start_slim(self) -> None:
        params = self._base_params()
        if not params['project_root']:
            QMessageBox.information(self, '提示', '请先在「本地打包」页签填写或选择 UE 工程根目录。')
            return
        categories = self.selected_categories()
        if not categories:
            QMessageBox.information(self, '提示', '请至少勾选一项要瘦身的内容。')
            return

        labels = []
        for row in range(self.category_table.rowCount()):
            item = self.category_table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                labels.append(self.category_table.item(row, 1).text())
        extra_warn = (
            '\n\n⚠ 注意：已勾选删除 .svn，删除前会自动记录 SVN 仓库地址，后续还原需要重新 checkout。'
            if CAT_SVN_META in categories
            else ''
        )
        reply = QMessageBox.question(
            self,
            '确认执行项目瘦身',
            f'即将对以下项目执行瘦身：\n{params["project_root"]}\n\n'
            f'已勾选删除项：\n- ' + '\n- '.join(labels)
            + f'\n\n{self.selected_summary_label.text()}{extra_warn}\n\n'
            '如勾选了核心内容、release 或 .svn，执行前将强制检查 SVN 状态。确定继续？',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._pending_slim_categories = list(categories)
        params['categories'] = categories
        params['auto_commit'] = False
        params['preserve_pak_manifest'] = self.preserve_pak_manifest_checkbox.isChecked()
        self._start_op('slim_execute', params, '正在执行瘦身前检查与清理…')

    def start_restore_current(self) -> None:
        params = self._base_params()
        if not params['project_root']:
            QMessageBox.information(self, '提示', '请先在「本地打包」页签填写 UE 工程根目录，或从下方档案列表选择项目还原。')
            return
        self._confirm_and_restore(params)

    def start_restore_selected_record(self) -> None:
        row = self.records_table.currentRow()
        if row < 0:
            QMessageBox.information(self, '提示', '请先在下方档案列表中选中要还原的项目。')
            return
        rec_id = str(self.records_table.item(row, 0).data(Qt.ItemDataRole.UserRole) or '')
        self.store.load()
        rec = self.store.get_by_id(rec_id)
        if rec is None:
            QMessageBox.warning(self, '提示', '未找到选中的记录，请刷新后重试。')
            return
        params = {
            'record_id': rec.id,
            'project_root': rec.local_project_root,
            'release_dir': rec.release_dir,
            'svn_url': rec.svn_url,
            'release_svn_url': rec.release_svn_url,
            'records_path': str(self._records_path),
        }
        self._confirm_and_restore(params)

    def _confirm_and_restore(self, params: dict) -> None:
        root = Path(params['project_root'])
        has_svn = (root / '.svn').is_dir()
        if has_svn:
            mode_desc = '检测到本地保留了 .svn，将仅执行本地 `svn revert -R` 离线还原（不执行 svn update，不还原 Cook 缓存）。'
        else:
            self.store.load()
            rec = self.store.get_by_project_root(root)
            url = params.get('svn_url') or (rec.svn_url if rec else '')
            if not url:
                QMessageBox.warning(
                    self,
                    '缺少 SVN 仓库地址',
                    '本地已无 .svn，且配置档案中未找到该项目的 SVN 仓库地址，无法自动重新拉取。',
                )
                return
            params['svn_url'] = url
            mode_desc = f'本地无 .svn，将从已记录的 SVN 地址重新 checkout 还原：\n{url}\n（不会还原 Cook 缓存）'

        reply = QMessageBox.question(
            self,
            '确认还原项目',
            f'目标目录：{root}\n\n{mode_desc}\n\n确定开始还原？',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._start_op('slim_restore', params, '正在还原项目工作副本…')

    def _delete_selected_record(self) -> None:
        row = self.records_table.currentRow()
        if row < 0:
            QMessageBox.information(self, '提示', '请先选中要移除的记录。')
            return
        rec_id = str(self.records_table.item(row, 0).data(Qt.ItemDataRole.UserRole) or '')
        name = self.records_table.item(row, 0).text()
        reply = QMessageBox.question(
            self,
            '移除记录',
            f'确定移除「{name}」的瘦身档案记录？（仅删除记录，不影响本地磁盘文件）',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.store.load()
        self.store.delete(rec_id)
        self.reload_records()

    def _on_busy_changed(self, busy: bool) -> None:
        for btn in (
            self.scan_btn,
            self.check_svn_btn,
            self.cleanup_svn_btn,
            self.execute_slim_btn,
            self.restore_current_btn,
            self.restore_record_btn,
            self.delete_record_btn,
            self.refresh_records_btn,
        ):
            btn.setEnabled(not busy)
        self.cancel_btn.setEnabled(busy)

    def _on_worker_event(self, event: dict) -> None:
        kind = event.get('event')
        if kind == 'log':
            self._log(str(event.get('level', 'info')), str(event.get('message', '')))
            return
        if kind == 'result':
            data = event.get('data') or {}
            op = event.get('operation')
            if op == 'slim_scan':
                scan = SlimScanResult.from_dict(data['scan'])
                self._render_scan(scan, data.get('svn_info'))
                self.status_label.setText(f'扫描完成：当前总占用 {format_bytes(scan.total_bytes)}。')
                self.reload_records()
            elif op == 'slim_check_svn':
                report = SvnCheckReport.from_dict(data['report'])
                self._last_report = report
                if report.clean:
                    self.svn_label.setText(f'SVN 仓库：{report.svn_url}（r{report.revision}） | 状态：干净（可安全瘦身）')
                    self.status_label.setText('SVN 状态预检通过：工作副本与 release 均干净。')
                elif report.error:
                    self.svn_label.setText(report.error)
                    self.status_label.setText(report.error)
                else:
                    self.svn_label.setText(
                        f'SVN 仓库：{report.svn_url}（r{report.revision}） | '
                        f'状态：有 {len(report.dirty_items)} 项未提交（含 release {report.release_dirty_count} 项）'
                    )
                    self.status_label.setText('检测到未提交改动，执行瘦身前请先提交。')
                self.reload_records()
            elif op == 'slim_cleanup_svn':
                before = format_bytes(int(data.get('before_bytes', 0)))
                after = format_bytes(int(data.get('after_bytes', 0)))
                freed = format_bytes(int(data.get('freed_bytes', 0)))
                msg = f'SVN 仓库清理完成：{before} → {after}，本次释放 {freed}。'
                self.status_label.setText(msg)
                QMessageBox.information(self, 'SVN 清理完成', msg)
            elif op == 'slim_execute':
                freed = format_bytes(int(data.get('freed_bytes', 0)))
                commit_note = '（已先自动提交未提交改动至 SVN）' if data.get('committed_before_slim') else ''
                msg = f'项目瘦身完成{commit_note}！共释放空间：{freed}。'
                self.status_label.setText(msg)
                self.reload_records()
                QMessageBox.information(self, '项目瘦身完成', msg)
            elif op == 'slim_restore':
                msg = str(data.get('message') or '项目还原完成。')
                self.status_label.setText(msg)
                self.reload_records()
                QMessageBox.information(self, '项目还原完成', msg)
            return
        if kind == 'error':
            code = str(event.get('code', ''))
            message = str(event.get('message', '操作失败'))
            self._log('error', message)
            if code == 'ERR_SVN_DIRTY' and self._current_op == 'slim_execute':
                self._handle_dirty_svn_intercept(event.get('details') or {})
                return
            if (
                code in {'ERR_SVN_OUT_OF_DATE', 'ERR_SVN_COMMIT', 'ERR_SVN_ADD', 'ERR_SVN_CLEANUP'}
                and self._current_op == 'slim_execute'
            ):
                self._handle_svn_commit_failed(code, message, event.get('details') or {})
                return
            self.status_label.setText(f'失败：{message}')
            if code != 'ERR_CANCELLED':
                QMessageBox.warning(self, '操作未完成', message)

    def _handle_svn_commit_failed(self, code: str, message: str, details: dict) -> None:
        reason = str(details.get('reason') or ('out_of_date' if code == 'ERR_SVN_OUT_OF_DATE' else 'commit_failed'))
        wc_root = str(details.get('wc_root') or '').strip()
        raw_error = str(details.get('raw_error') or message).strip()

        if reason == 'out_of_date':
            title = 'SVN 提交失败 · 需要先更新'
            summary = '瘦身前自动提交失败：本地 SVN 工作副本已过期（out of date），需要先执行更新（SVN Update）后再提交。'
            status_text = '瘦身已中止：SVN 工作副本已过期，请先更新后再重新瘦身。'
        elif reason == 'conflict':
            title = 'SVN 提交失败 · 存在冲突'
            summary = '瘦身前自动提交失败：SVN 工作副本存在冲突，需要先更新并解决冲突后再提交。'
            status_text = '瘦身已中止：SVN 存在冲突，请先在仓库检查面板中解决。'
        elif reason == 'locked':
            title = 'SVN 提交失败 · 工作副本已锁定'
            summary = '瘦身前自动提交失败：SVN 工作副本处于锁定状态，需要先清理锁定或更新后再提交。'
            status_text = '瘦身已中止：SVN 工作副本已锁定，请先清理并更新。'
        else:
            title = 'SVN 提交失败 · 建议更新并检查仓库'
            summary = '瘦身前自动提交失败，可能需要先更新（SVN Update）或检查工作副本状态后再提交。'
            status_text = '瘦身已中止：SVN 提交失败，请先更新或检查仓库后再试。'

        self.status_label.setText(status_text)

        if self._has_vcs_service():
            reply = QMessageBox.question(
                self,
                title,
                f'{summary}\n\n是否现在跳转到「SVN 仓库检查」面板进行更新与处理？\n\n错误详情：\n{raw_error}',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._open_vcs_panel(target_root=wc_root)
            return

        QMessageBox.warning(
            self,
            title,
            f'{summary}\n\n请先手动执行 SVN Update 或检查仓库后再重试瘦身。\n\n错误详情：\n{raw_error}',
        )

    def _handle_dirty_svn_intercept(self, details: dict) -> None:
        report = SvnCheckReport.from_dict(details)
        self._last_report = report
        self.status_label.setText(
            f'已硬拦截瘦身：存在 {len(report.dirty_items)} 项未提交改动（含 release {report.release_dirty_count} 项）。'
        )
        dialog = DirtySvnCommitDialog(
            report,
            on_open_vcs_panel=self._open_vcs_panel if self._has_vcs_service() else None,
            parent=self,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            params = self._base_params()
            params['categories'] = list(self._pending_slim_categories)
            params['auto_commit'] = True
            params['commit_message'] = dialog.commit_message
            if not self.job.busy:
                self._start_op('slim_execute', params, '正在自动提交 SVN 改动并继续执行项目瘦身…')
            else:
                self._deferred_resume_params = params
        else:
            self._deferred_resume_params = None

    def _on_worker_completed(self, _ok: bool) -> None:
        resume = getattr(self, '_deferred_resume_params', None)
        if resume is not None:
            self._deferred_resume_params = None
            self._start_op('slim_execute', resume, '正在自动提交 SVN 改动并继续执行项目瘦身…')

    def shutdown(self) -> None:
        self._deferred_resume_params = None
        self.job.shutdown()
