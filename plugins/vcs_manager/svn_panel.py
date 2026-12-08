"""单仓库 SVN 检查面板：左侧操作/过滤规则/状态列表，右侧实时日志终端。"""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .commit_dialog import CommitConfirmDialog
from .conflict_dialog import ConflictItem, ConflictResolveDialog
from .file_log_dialog import FileLogDialog
from .ignore_rules import (
    IgnoreRuleReport,
    build_ignore_bat_command,
    parse_ignore_rules,
    resolve_ignore_bat_path,
)
from .log_pane import VcsLogPane
from .runner import CommandResult, CommandRunner
from .svn_client import (
    SvnRepoInfo,
    SvnStatusEntry,
    SvnStatusSummary,
    build_cat_head_args,
    build_cleanup_args,
    build_info_args,
    build_propget_args,
    build_resolve_args,
    build_status_args,
    build_update_args,
    ensure_svn_tmp_dir,
    is_out_of_date_error,
    needs_cleanup_from_error,
    parse_svn_info_xml,
    parse_svn_status_xml,
    prepare_add_command,
    prepare_commit_command,
)


class SvnRepoDialog(QDialog):
    def __init__(
        self,
        wc_root: str,
        display_name: str,
        svn_exe: str,
        *,
        project_root: Path | None = None,
        pull_only: bool = False,
        parent: QWidget | None = None,
        auto_load: bool = True,
    ) -> None:
        super().__init__(parent)
        self.wc_root = str(Path(wc_root))
        self.display_name = display_name or Path(wc_root).name
        self.svn_exe = svn_exe
        self.project_root = project_root
        self.pull_only = bool(pull_only)
        self.closing = False

        self.repo_info = SvnRepoInfo(wc_root=self.wc_root)
        self.status_summary = SvnStatusSummary()
        self.ignore_report: IgnoreRuleReport | None = None
        self._global_ignore_text = ""
        self._local_ignore_text = ""
        self._workflow_active = False
        self._retry_cleanup_done = False
        self._export_target = ""
        self._skip_update_after_commit = False
        self._transfer_processed = 0
        self._transfer_transmitted = 0
        self._transfer_total = 0

        self.runner = CommandRunner(self)
        self.runner.output_line.connect(self._on_runner_output)
        self.runner.progress_chunk.connect(self._on_runner_progress)

        self.setWindowTitle(f"SVN 项目检查 · {self.display_name}")
        self.resize(1220, 740)
        self.setMinimumSize(920, 560)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 16)
        root_layout.setSpacing(10)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        root_layout.addWidget(splitter, 1)

        # ---- 左侧工作区 ----
        left = QWidget(splitter)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 8, 0)
        left_layout.setSpacing(10)

        self.title_label = QLabel(f"SVN 仓库检查 · {self.display_name}")
        self.title_label.setObjectName("title")
        left_layout.addWidget(self.title_label)

        self.info_label = QLabel(f"工作副本：{self.wc_root}")
        self.info_label.setObjectName("description")
        self.info_label.setWordWrap(True)
        left_layout.addWidget(self.info_label)

        self.summary_badge = QLabel("状态：待检查")
        self.summary_badge.setWordWrap(True)
        left_layout.addWidget(self.summary_badge)

        # 主操作栏
        action_bar = QHBoxLayout()
        self.check_btn = QPushButton("检查项目")
        self.check_btn.setToolTip("自动清理(按需) → 检测并提交本地改动 → 拉取远端更新 → 冲突弹窗解决")
        self.refresh_btn = QPushButton("仅刷新状态")
        self.cleanup_btn = QPushButton("清理 (Cleanup)")
        self.resolve_btn = QPushButton("解决冲突…")
        self.resolve_btn.setEnabled(False)
        self.cancel_btn = QPushButton("取消任务")
        self.cancel_btn.setEnabled(False)
        for btn in (self.check_btn, self.refresh_btn, self.cleanup_btn, self.resolve_btn, self.cancel_btn):
            action_bar.addWidget(btn)
        action_bar.addStretch()
        left_layout.addLayout(action_bar)

        # 过滤规则区（只读展示 + 一键初始化）
        ignore_group = QGroupBox("SVN 过滤规则（只读）")
        ignore_layout = QVBoxLayout(ignore_group)
        ignore_layout.setSpacing(6)
        ignore_top = QHBoxLayout()
        self.ignore_status_label = QLabel("过滤规则状态：读取中…")
        self.ignore_status_label.setWordWrap(True)
        self.init_ignore_btn = QPushButton("初始化过滤规则")
        self.init_ignore_btn.setToolTip("调用 ue_svn_ignore_v1.1.bat 覆写当前仓库的 UE 过滤规则")
        ignore_top.addWidget(self.ignore_status_label, 1)
        ignore_top.addWidget(self.init_ignore_btn)
        ignore_layout.addLayout(ignore_top)

        self.ignore_view = QPlainTextEdit()
        self.ignore_view.setReadOnly(True)
        self.ignore_view.setMaximumHeight(96)
        self.ignore_view.setPlaceholderText("当前仓库的 svn:global-ignores / svn:ignore 过滤规则将显示在这里…")
        ignore_layout.addWidget(self.ignore_view)
        left_layout.addWidget(ignore_group)

        # 变更与远端状态表
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["本地状态", "远端状态", "冲突", "文件路径"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(48)
        header.setToolTip("拖动列边界调整列宽，双击列边界按内容适配。")
        for col, width in enumerate((120, 110, 100, 380)):
            self.table.setColumnWidth(col, width)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._open_table_context_menu)
        left_layout.addWidget(self.table, 1)

        bottom = QHBoxLayout()
        self.state_label = QLabel("就绪")
        self.state_label.setWordWrap(True)
        bottom.addWidget(self.state_label, 1)
        self.close_btn = QPushButton("关闭")
        bottom.addWidget(self.close_btn)
        left_layout.addLayout(bottom)

        # ---- 右侧日志面板 ----
        self.log_pane = VcsLogPane("SVN 日志", splitter)

        splitter.addWidget(left)
        splitter.addWidget(self.log_pane)
        splitter.setSizes([760, 440])

        self.check_btn.clicked.connect(self.start_check_project)
        self.refresh_btn.clicked.connect(self.refresh_all)
        self.cleanup_btn.clicked.connect(self.run_cleanup_only)
        self.resolve_btn.clicked.connect(self.open_conflict_dialog)
        self.init_ignore_btn.clicked.connect(self.init_ignore_rules)
        self.cancel_btn.clicked.connect(self.cancel_current_task)
        self.close_btn.clicked.connect(self.accept)
        self.set_pull_only(self.pull_only)

        if auto_load:
            QTimer.singleShot(0, self.refresh_all)

    def set_pull_only(self, pull_only: bool) -> None:
        self.pull_only = bool(pull_only)
        if self.pull_only:
            self.setWindowTitle(f"SVN 项目检查 · {self.display_name} [仅拉取不提交]")
            self.title_label.setText(f"SVN 仓库检查 · {self.display_name}（仅拉取不提交）")
            self.check_btn.setToolTip(
                "当前仓库已设为「仅拉取不提交」：自动清理(按需) → 跳过本地提交 → 直接拉取远端更新 → 冲突弹窗解决"
            )
        else:
            self.setWindowTitle(f"SVN 项目检查 · {self.display_name}")
            self.title_label.setText(f"SVN 仓库检查 · {self.display_name}")
            self.check_btn.setToolTip("自动清理(按需) → 检测并提交本地改动 → 拉取远端更新 → 冲突弹窗解决")

    def _on_runner_output(self, text: str, level: str) -> None:
        self._handle_transfer_line(text)
        self.log_pane.append_log(text, level)

    def _on_runner_progress(self, kind: str, delta: int) -> None:
        if kind == "transmit_dots":
            self._transfer_transmitted += delta
            self.log_pane.update_transfer_progress(
                transmitted=self._transfer_transmitted,
                phase="transmit",
            )

    def _handle_transfer_line(self, text: str) -> None:
        if not text:
            return
        stripped = text.strip()
        if stripped.startswith(("Adding", "Sending", "Deleting", "Replacing")):
            self._transfer_processed += 1
            self.log_pane.update_transfer_progress(processed=self._transfer_processed)
            return
        if len(stripped) >= 2 and stripped[0] in "AU D G C R E" and stripped[1] in " /":
            self._transfer_processed += 1
            self.log_pane.update_transfer_progress(processed=self._transfer_processed)

    def _start_transfer_monitor(self, mode: str, total_files: int = 0) -> None:
        self._transfer_processed = 0
        self._transfer_transmitted = 0
        self._transfer_total = max(0, total_files)
        self.log_pane.start_transfer_monitor(mode, total_files)

    def _set_busy(self, busy: bool) -> None:
        for btn in (self.check_btn, self.refresh_btn, self.cleanup_btn, self.init_ignore_btn):
            btn.setEnabled(not busy)
        self.resolve_btn.setEnabled((not busy) and bool(self.status_summary.conflicts))
        self.cancel_btn.setEnabled(busy)

    def cancel_current_task(self) -> None:
        self._workflow_active = False
        self.runner.cancel()
        self.log_pane.log_warning("已请求中止当前任务。")
        self.state_label.setText("已取消当前任务。")
        self._set_busy(False)

    # ---------------- 刷新基础信息 + 过滤规则 + 状态 ----------------

    def refresh_all(self) -> None:
        if self.closing or self.runner.is_running():
            return
        self._workflow_active = False
        self._set_busy(True)
        self.state_label.setText("正在读取 SVN 仓库信息、过滤规则与状态…")
        args = build_info_args(self.wc_root)
        self.log_pane.log_command(self.svn_exe, args)
        self.runner.run(self.svn_exe, args, self._on_info_loaded, stream_output=False, timeout_ms=60000)

    def _on_info_loaded(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        if result.ok:
            try:
                info = parse_svn_info_xml(result.stdout)
                if info.wc_root:
                    self.wc_root = info.wc_root
                self.repo_info = info
                parts = [f"工作副本：{self.wc_root}"]
                if info.url:
                    parts.append(f"远端地址：{info.url}")
                if info.revision:
                    parts.append(f"当前版本：r{info.revision}")
                self.info_label.setText("\n".join(parts))
            except ET.ParseError as exc:
                self.log_pane.log_warning(f"解析 svn info 失败：{exc}")
        else:
            self.log_pane.log_warning(f"svn info 执行异常：{result.stderr.strip() or result.exit_code}")
        self._load_global_ignores(after=self._load_status_only)

    def _load_global_ignores(self, after) -> None:
        args = build_propget_args("svn:global-ignores", self.wc_root)
        self.runner.run(
            self.svn_exe,
            args,
            lambda res: self._on_global_ignores_loaded(res, after),
            stream_output=False,
            timeout_ms=30000,
        )

    def _on_global_ignores_loaded(self, result: CommandResult, after) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        self._global_ignore_text = result.stdout if result.ok else ""
        args = build_propget_args("svn:ignore", self.wc_root)
        self.runner.run(
            self.svn_exe,
            args,
            lambda res: self._on_local_ignores_loaded(res, after),
            stream_output=False,
            timeout_ms=30000,
        )

    def _on_local_ignores_loaded(self, result: CommandResult, after) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        self._local_ignore_text = result.stdout if result.ok else ""
        self.ignore_report = parse_ignore_rules(self._global_ignore_text, self._local_ignore_text)
        self._render_ignore_rules()
        after()

    def _render_ignore_rules(self) -> None:
        if self.ignore_report is None:
            return
        self.ignore_status_label.setText(f"过滤规则状态：{self.ignore_report.status_text}")
        if not self.ignore_report.all_rules:
            self.ignore_view.setPlainText("（当前仓库未配置任何 svn:global-ignores 或 svn:ignore 规则，建议点击“初始化过滤规则”）")
            return
        lines: list[str] = []
        if self.ignore_report.global_ignores:
            lines.append("[递归忽略 svn:global-ignores]")
            lines.extend(f"  • {item}" for item in self.ignore_report.global_ignores)
        if self.ignore_report.local_ignores:
            if lines:
                lines.append("")
            lines.append("[根目录局部忽略 svn:ignore]")
            lines.extend(f"  • {item}" for item in self.ignore_report.local_ignores)
        self.ignore_view.setPlainText("\n".join(lines))

    def _load_status_only(self) -> None:
        args = build_status_args(self.wc_root, show_updates=True)
        self.log_pane.log_command(self.svn_exe, args)
        self.runner.run(self.svn_exe, args, self._on_status_only_finished, stream_output=False, timeout_ms=120000)

    def _on_status_only_finished(self, result: CommandResult) -> None:
        self._set_busy(False)
        if self.closing or result.cancelled:
            return
        if not result.ok:
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            self.log_pane.log_error(f"查询状态失败：{err}")
            self.state_label.setText(f"状态查询失败：{err}")
            return
        self._apply_status_xml(result.stdout)
        self.state_label.setText("状态已刷新。")

    def _apply_status_xml(self, xml_text: str) -> None:
        try:
            self.status_summary = parse_svn_status_xml(xml_text, self.wc_root)
        except ET.ParseError as exc:
            self.log_pane.log_error(f"解析 svn status XML 失败：{exc}")
            return

        entries = self.status_summary.entries
        self.table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            for col, text in enumerate((entry.local_label, entry.remote_label, entry.conflict_label, entry.path)):
                cell = QTableWidgetItem(text)
                cell.setToolTip(entry.full_path if col == 3 else text)
                self.table.setItem(row, col, cell)

        badges: list[str] = []
        if self.status_summary.locked:
            badges.append("工作副本已锁定（需清理）")
        if self.status_summary.conflicts:
            badges.append(f"冲突 {len(self.status_summary.conflicts)} 项")
        if self.status_summary.local_changes:
            badges.append(f"本地修改 {len(self.status_summary.local_changes)} 项")
        if self.status_summary.unversioned:
            badges.append(f"未版本化 {len(self.status_summary.unversioned)} 项")
        if self.status_summary.remote_updates:
            badges.append(f"远端待拉取 {len(self.status_summary.remote_updates)} 项")
        if not badges:
            badges.append("本地干净且与远端同步")
        self.summary_badge.setText("状态：" + " · ".join(badges))
        self.resolve_btn.setEnabled((not self.runner.is_running()) and bool(self.status_summary.conflicts))

    # ---------------- 核心一键流程：「检查项目」 ----------------

    def start_check_project(self) -> None:
        if self.closing or self.runner.is_running():
            return
        self._workflow_active = True
        self._retry_cleanup_done = False
        self._skip_update_after_commit = False
        self._set_busy(True)
        self.log_pane.log_info(f"========== 开始检查项目：{self.display_name} ==========")
        self.state_label.setText("步骤 1/4：正在检查本地状态与远端更新…")
        args = build_status_args(self.wc_root, show_updates=True)
        self.log_pane.log_command(self.svn_exe, args)
        self.runner.run(self.svn_exe, args, self._wf_after_initial_status, stream_output=False, timeout_ms=120000)

    def _wf_after_initial_status(self, result: CommandResult) -> None:
        if self.closing or not self._workflow_active or result.cancelled:
            self._set_busy(False)
            return
        if not result.ok:
            if needs_cleanup_from_error(result.stderr) and not self._retry_cleanup_done:
                self._retry_cleanup_done = True
                self.log_pane.log_warning("检测到工作副本锁定，先自动执行 svn cleanup…")
                self._wf_run_cleanup(next_step=self.start_check_project)
                return
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            self.log_pane.log_error(f"检查状态失败：{err}")
            self.state_label.setText(f"检查失败：{err}")
            self._workflow_active = False
            self._set_busy(False)
            QMessageBox.warning(self, "检查失败", err)
            return

        self._apply_status_xml(result.stdout)
        if self.status_summary.locked and not self._retry_cleanup_done:
            self._retry_cleanup_done = True
            self.log_pane.log_warning("状态检测到工作副本锁定，正在自动执行 svn cleanup…")
            self._wf_run_cleanup(next_step=self._wf_check_local_changes)
            return
        self._wf_check_local_changes()

    def _wf_run_cleanup(self, next_step) -> None:
        self.state_label.setText("正在清理工作副本（svn cleanup）…")
        args = build_cleanup_args(self.wc_root)
        self.log_pane.log_command(self.svn_exe, args)
        self.runner.run(
            self.svn_exe,
            args,
            lambda res: self._wf_after_cleanup(res, next_step),
            timeout_ms=180000,
        )

    def _wf_after_cleanup(self, result: CommandResult, next_step) -> None:
        if self.closing or not self._workflow_active or result.cancelled:
            self._set_busy(False)
            return
        if not result.ok:
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            self.log_pane.log_error(f"svn cleanup 失败：{err}")
            self.state_label.setText(f"清理失败：{err}")
            self._workflow_active = False
            self._set_busy(False)
            QMessageBox.warning(self, "清理失败", err)
            return
        self.log_pane.log_info("svn cleanup 完成。")
        next_step()

    def _wf_check_local_changes(self) -> None:
        if self.status_summary.conflicts:
            self.log_pane.log_warning(f"当前已存在 {len(self.status_summary.conflicts)} 个未解决冲突，请先解决冲突。")
            self._workflow_active = False
            self._set_busy(False)
            self.open_conflict_dialog()
            return

        committable = self.status_summary.committable
        if not committable:
            self.log_pane.log_info("本地无待提交修改，直接拉取远端更新…")
            self._wf_run_update()
            return

        if self.pull_only:
            self._skip_update_after_commit = False
            self.log_pane.log_info(
                f"当前仓库已设为「仅拉取不提交」，跳过本地提交（保留本地 {len(committable)} 项改动），直接拉取远端更新…"
            )
            self._wf_run_update()
            return

        self.state_label.setText(f"步骤 2/4：检测到 {len(committable)} 项本地变更，等待确认提交…")
        dialog = CommitConfirmDialog(self.display_name, committable, parent=self)
        dialog.exec()
        if dialog.chosen_action == CommitConfirmDialog.ACTION_CANCEL:
            self.log_pane.log_warning("用户取消了本次检查。")
            self.state_label.setText("已取消本次检查。")
            self._workflow_active = False
            self._set_busy(False)
            return
        if dialog.chosen_action == CommitConfirmDialog.ACTION_SKIP:
            self._skip_update_after_commit = False
            self.log_pane.log_info("用户选择跳过提交，直接拉取远端更新…")
            self._wf_run_update()
            return

        self._skip_update_after_commit = dialog.chosen_action == CommitConfirmDialog.ACTION_COMMIT_ONLY

        # 提交选中的项：如有未版本化文件先 svn add
        unversioned_files = [e.full_path for e in dialog.selected_entries if e.is_unversioned]
        commit_files = [e.full_path for e in dialog.selected_entries]
        message = dialog.commit_message
        if unversioned_files:
            self.state_label.setText(f"正在将 {len(unversioned_files)} 个新增文件加入版本控制…")
            self._start_transfer_monitor("add", len(unversioned_files))
            add_args, cleanup_paths = prepare_add_command(unversioned_files)
            if cleanup_paths:
                self.log_pane.log_info(f"待加入版本控制共 {len(unversioned_files)} 项，使用目标清单文件执行 svn add。")
            self.log_pane.log_command(self.svn_exe, add_args)
            self.runner.run(
                self.svn_exe,
                add_args,
                lambda res: self._wf_after_add(res, commit_files, message),
                timeout_ms=120000,
                cleanup_paths=cleanup_paths,
            )
        else:
            self._wf_run_commit(commit_files, message)

    def _wf_after_add(self, result: CommandResult, commit_files: list[str], message: str) -> None:
        if self.closing or not self._workflow_active or result.cancelled:
            self._set_busy(False)
            return
        if not result.ok:
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            self.log_pane.log_error(f"svn add 失败：{err}")
            self.state_label.setText(f"加入版本控制失败：{err}")
            self._workflow_active = False
            self._set_busy(False)
            QMessageBox.warning(self, "提交前加入版本控制失败", err)
            return
        self._wf_run_commit(commit_files, message)

    def _wf_run_commit(self, commit_files: list[str], message: str) -> None:
        self.state_label.setText(f"步骤 2/4：正在提交 {len(commit_files)} 项本地改动…")
        self._start_transfer_monitor("commit", len(commit_files))
        args, cleanup_paths = prepare_commit_command(commit_files, message)
        if cleanup_paths:
            self.log_pane.log_info(f"待提交共 {len(commit_files)} 项，使用目标清单文件执行 svn commit。")
        self.log_pane.log_command(self.svn_exe, args)
        self.runner.run(
            self.svn_exe,
            args,
            self._wf_after_commit,
            timeout_ms=300000,
            cleanup_paths=cleanup_paths,
        )

    def _wf_after_commit(self, result: CommandResult) -> None:
        if self.closing or not self._workflow_active or result.cancelled:
            self.log_pane.stop_transfer_monitor("任务已取消")
            self._set_busy(False)
            return
        if not result.ok:
            self.log_pane.stop_transfer_monitor("提交失败")
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            self.log_pane.log_error(f"svn commit 失败：{err}")
            if result.failed_to_start:
                self.state_label.setText(f"提交失败（进程未能启动）：{err}")
                self._workflow_active = False
                self._set_busy(False)
                QMessageBox.warning(self, "提交失败", f"无法启动 SVN 提交进程（本次未执行提交）：\n\n{err}")
                return
            if self._skip_update_after_commit and not is_out_of_date_error(err):
                self.state_label.setText("提交失败，已中止。")
                self._workflow_active = False
                self._set_busy(False)
                QMessageBox.warning(self, "提交失败", f"提交失败：\n\n{err}")
                return
            if is_out_of_date_error(err):
                prompt = f"提交失败：远端已有新版本，需要先拉取更新（svn update）后再重新提交。\n\n{err}\n\n是否立即执行拉取更新（svn update）？"
                default_btn = QMessageBox.StandardButton.Yes
            else:
                prompt = f"提交失败，原因如下：\n\n{err}\n\n是否仍继续执行拉取更新（svn update）？"
                default_btn = QMessageBox.StandardButton.No
            answer = QMessageBox.question(self, "提交失败", prompt, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, default_btn)
            if answer != QMessageBox.StandardButton.Yes:
                self.state_label.setText("提交失败，已中止。")
                self._workflow_active = False
                self._set_busy(False)
                return
        else:
            if self._skip_update_after_commit:
                self.log_pane.log_info("本地提交完成（仅提交模式），正在刷新工作副本状态…")
                self._wf_run_final_status_after_commit_only()
                return
            self.log_pane.log_info("本地提交完成，开始拉取远端更新…")
        self._wf_run_update()

    def _wf_run_final_status_after_commit_only(self) -> None:
        self.state_label.setText("仅提交完成，正在刷新工作副本状态…")
        args = build_status_args(self.wc_root, show_updates=False)
        self.log_pane.log_command(self.svn_exe, args)
        self.runner.run(self.svn_exe, args, self._wf_after_final_status, stream_output=False, timeout_ms=120000)

    def _wf_run_update(self) -> None:
        self.state_label.setText("步骤 3/4：正在拉取远端更新（svn update --accept postpone）…")
        total = len(self.status_summary.remote_updates)
        self._start_transfer_monitor("update", total)
        ensure_svn_tmp_dir(self.wc_root)
        args = build_update_args(self.wc_root)
        self.log_pane.log_command(self.svn_exe, args)
        self.runner.run(self.svn_exe, args, self._wf_after_update, timeout_ms=600000)

    def _wf_after_update(self, result: CommandResult) -> None:
        if self.closing or not self._workflow_active or result.cancelled:
            self.log_pane.stop_transfer_monitor("任务已取消")
            self._set_busy(False)
            return
        if not result.ok:
            self.log_pane.stop_transfer_monitor("拉取失败")
            if needs_cleanup_from_error(result.stderr) and not self._retry_cleanup_done:
                self._retry_cleanup_done = True
                self.log_pane.log_warning("拉取时检测到工作副本锁定，自动执行 svn cleanup 后重试拉取…")
                self._wf_run_cleanup(next_step=self._wf_run_update)
                return
            err = result.stderr.strip() or result.error_message or f'退出码 {result.exit_code}'
            self.log_pane.log_error(f'svn update 失败：{err}')
            self.state_label.setText(f'拉取失败：{err}')
            self._workflow_active = False
            self._set_busy(False)
            QMessageBox.warning(self, "拉取更新失败", err)
            return

        self.log_pane.stop_transfer_monitor("拉取完成，正在复查工作副本状态…")
        self.log_pane.log_info("拉取完成，正在复查工作副本状态与冲突…")
        self.state_label.setText("步骤 4/4：正在检查拉取后的冲突状态…")
        args = build_status_args(self.wc_root, show_updates=False)
        self.runner.run(self.svn_exe, args, self._wf_after_final_status, stream_output=False, timeout_ms=120000)

    def _wf_after_final_status(self, result: CommandResult) -> None:
        self._workflow_active = False
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        if result.ok:
            self._apply_status_xml(result.stdout)
        self._load_global_ignores(after=self._wf_finish)

    def _wf_finish(self) -> None:
        self._set_busy(False)
        if self.status_summary.conflicts:
            self.log_pane.log_warning(f"检测到 {len(self.status_summary.conflicts)} 个冲突文件，已自动打开冲突解决窗口。")
            self.state_label.setText(f"拉取完成，但存在 {len(self.status_summary.conflicts)} 个冲突需要解决。")
            self.open_conflict_dialog()
        else:
            self.log_pane.log_info("========== 项目检查与同步完成，无冲突 ==========")
            self.state_label.setText("检查与同步完成，无冲突。")

    # ---------------- 单独清理 / 冲突窗口 / 初始化过滤规则 ----------------

    def run_cleanup_only(self) -> None:
        if self.closing or self.runner.is_running():
            return
        self._set_busy(True)
        self.state_label.setText("正在执行 svn cleanup…")
        args = build_cleanup_args(self.wc_root)
        self.log_pane.log_command(self.svn_exe, args)
        self.runner.run(self.svn_exe, args, self._on_cleanup_only_done, timeout_ms=180000)

    def _on_cleanup_only_done(self, result: CommandResult) -> None:
        self._set_busy(False)
        if self.closing or result.cancelled:
            return
        if not result.ok:
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            self.log_pane.log_error(f"清理失败：{err}")
            self.state_label.setText(f"清理失败：{err}")
            QMessageBox.warning(self, "清理失败", err)
            return
        self.log_pane.log_info("svn cleanup 完成。")
        self.refresh_all()

    def open_conflict_dialog(self) -> None:
        conflicts = self.status_summary.conflicts
        if not conflicts:
            QMessageBox.information(self, "提示", "当前没有需要解决的冲突文件。")
            return
        items = [ConflictItem(self.display_name, self.wc_root, entry) for entry in conflicts]
        dialog = ConflictResolveDialog(
            self.svn_exe,
            items,
            show_repo_column=False,
            log_callback=lambda text, lvl="LOG": self.log_pane.append_log(text, lvl),
            parent=self,
        )
        dialog.conflicts_changed.connect(self.refresh_all)
        dialog.exec()

    def init_ignore_rules(self) -> None:
        if self.closing or self.runner.is_running():
            return
        bat_path = resolve_ignore_bat_path(self.project_root)
        if bat_path is None:
            QMessageBox.warning(
                self,
                "未找到过滤规则脚本",
                "未在项目根目录下找到 ue_svn_ignore_v1.1.bat，无法初始化过滤规则。",
            )
            return

        box = QMessageBox(self)
        box.setWindowTitle("初始化 SVN 过滤规则")
        box.setText(f"将对以下 SVN 工作副本运行 {bat_path.name} 覆写过滤规则：\n\n{self.wc_root}")
        box.setInformativeText(
            "• 完整初始化（/fix，推荐）：写入 svn:global-ignores，并将已误入库的 Binaries/Intermediate/Saved 等移出版本控制（本地文件完整保留）。\n"
            "• 仅写入忽略规则（/ignore）：仅覆写属性与白名单，不做任何移出操作。"
        )
        fix_btn = box.addButton("完整初始化 (/fix)", QMessageBox.ButtonRole.AcceptRole)
        ign_btn = box.addButton("仅写入规则 (/ignore)", QMessageBox.ButtonRole.ActionRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked == fix_btn:
            mode = "fix"
        elif clicked == ign_btn:
            mode = "ignore"
        else:
            return

        program, args = build_ignore_bat_command(bat_path, self.wc_root, mode=mode)
        self._set_busy(True)
        self.state_label.setText(f"正在执行 {bat_path.name} (/{mode}) 初始化过滤规则…")
        self.log_pane.log_command(program, args)
        self.runner.run(
            program,
            args,
            self._on_ignore_bat_finished,
            working_dir=self.wc_root,
            encoding="gbk",
            timeout_ms=300000,
            close_stdin_with_newline=True,
        )

    def _on_ignore_bat_finished(self, result: CommandResult) -> None:
        self._set_busy(False)
        if self.closing or result.cancelled:
            return
        if not result.ok:
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            self.log_pane.log_error(f"初始化过滤规则失败：{err}")
            self.state_label.setText(f"初始化过滤规则失败：{err}")
            QMessageBox.warning(self, "初始化过滤规则失败", err)
            return
        self.log_pane.log_info("过滤规则初始化完成（属性变更需提交一次才会同步给团队其他成员）。")
        self.refresh_all()

    # ---------------- 状态表右键菜单（日志 / 导出 / 冲突快捷解决） ----------------

    def _open_table_context_menu(self, position) -> None:
        item = self.table.itemAt(position)
        if item is None:
            return
        row = item.row()
        if not (0 <= row < len(self.status_summary.entries)):
            return
        self.table.selectRow(row)
        entry = self.status_summary.entries[row]
        idle = not self.runner.is_running()

        menu = QMenu(self)
        if entry.conflicted:
            act_theirs = menu.addAction("使用远端版本（Theirs）")
            act_theirs.setEnabled(idle)
            act_theirs.triggered.connect(lambda: self._quick_resolve(entry, "theirs-full"))
            act_mine = menu.addAction("使用本地版本（Mine）")
            act_mine.setEnabled(idle)
            act_mine.triggered.connect(lambda: self._quick_resolve(entry, "mine-full"))
            menu.addSeparator()

        act_log = menu.addAction("查看提交日志（Log）…")
        act_log.setEnabled(idle and not entry.is_unversioned)
        act_log.triggered.connect(lambda: self._open_entry_log(entry))

        act_export_local = menu.addAction("导出文件（本地版本）…")
        act_export_local.setEnabled(idle)
        act_export_local.triggered.connect(lambda: self._export_entry_local(entry))

        act_export_head = menu.addAction("导出文件（远端 HEAD 版本）…")
        act_export_head.setEnabled(idle and not entry.is_unversioned)
        act_export_head.triggered.connect(lambda: self._export_entry_remote(entry))

        menu.addSeparator()
        act_locate = menu.addAction("在资源管理器中定位")
        act_locate.triggered.connect(lambda: self._reveal_entry(entry))

        menu.exec(self.table.viewport().mapToGlobal(position))
        menu.deleteLater()

    def _quick_resolve(self, entry: SvnStatusEntry, mode: str) -> None:
        if self.runner.is_running():
            return
        args = build_resolve_args([entry.full_path], mode)
        self._set_busy(True)
        self.log_pane.log_command(self.svn_exe, args)
        self.runner.run(self.svn_exe, args, self._on_quick_resolve_done, timeout_ms=120000)

    def _on_quick_resolve_done(self, result: CommandResult) -> None:
        self._set_busy(False)
        if not result.ok:
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            self.log_pane.log_error(f"解决冲突失败：{err}")
            QMessageBox.warning(self, "解决冲突失败", err)
            return
        self.log_pane.log_info("已解决选中文件冲突。")
        self.refresh_all()

    def _open_entry_log(self, entry: SvnStatusEntry) -> None:
        dialog = FileLogDialog(self.svn_exe, entry.full_path, display_name=entry.path, parent=self)
        dialog.exec()

    def _export_entry_local(self, entry: SvnStatusEntry) -> None:
        src = Path(entry.full_path)
        if not src.exists():
            QMessageBox.warning(self, "导出失败", f"本地文件不存在：\n{src}")
            return
        if src.is_dir():
            dest_dir = QFileDialog.getExistingDirectory(self, "选择导出目标目录")
            if not dest_dir:
                return
            target = Path(dest_dir) / src.name
            try:
                if target.exists():
                    shutil.rmtree(target)
                shutil.copytree(src, target)
                self.log_pane.log_info(f"已导出本地目录：{src} -> {target}")
            except OSError as exc:
                QMessageBox.warning(self, "导出失败", str(exc))
            return
        target_str, _ = QFileDialog.getSaveFileName(self, "导出本地文件", src.name)
        if not target_str:
            return
        try:
            shutil.copy2(src, target_str)
            self.log_pane.log_info(f"已导出本地文件：{src} -> {target_str}")
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))

    def _export_entry_remote(self, entry: SvnStatusEntry) -> None:
        if self.runner.is_running():
            return
        src = Path(entry.full_path)
        default_name = f"{src.stem}.HEAD{src.suffix}"
        target_str, _ = QFileDialog.getSaveFileName(self, "导出远端 HEAD 版本", default_name)
        if not target_str:
            return
        self._export_target = target_str
        args = build_cat_head_args(str(src))
        self._set_busy(True)
        self.log_pane.log_command(self.svn_exe, args)
        self.runner.run(self.svn_exe, args, self._on_export_remote_done, stream_output=False, timeout_ms=120000)

    def _on_export_remote_done(self, result: CommandResult) -> None:
        self._set_busy(False)
        if not result.ok:
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            self.log_pane.log_error(f"导出远端版本失败：{err}")
            QMessageBox.warning(self, "导出远端版本失败", err)
            return
        try:
            Path(self._export_target).write_bytes(result.stdout_bytes)
            self.log_pane.log_info(f"已导出远端 HEAD 版本到：{self._export_target}")
        except OSError as exc:
            QMessageBox.warning(self, "保存失败", str(exc))

    def _reveal_entry(self, entry: SvnStatusEntry) -> None:
        target = Path(entry.full_path)
        if sys.platform == "win32" and target.exists():
            subprocess.Popen(["explorer", "/select,", str(target)])
        elif target.parent.exists():
            subprocess.Popen(["explorer", str(target.parent)])

    def shutdown(self) -> None:
        self.closing = True
        self._workflow_active = False
        self.log_pane.stop_transfer_monitor("窗口已关闭")
        self.runner.shutdown()

    def done(self, result: int) -> None:
        self.shutdown()
        super().done(result)
