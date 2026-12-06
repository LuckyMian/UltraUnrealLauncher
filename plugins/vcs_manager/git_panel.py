"""独立 Git 仓库管理对话框。"""

from __future__ import annotations

from pathlib import Path
from shutil import copy2

from PySide6.QtCore import QPoint, QTimer, Qt, QUrl
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QHeaderView,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .detector import find_git_executable
from .git_client import (
    GitBranchInfo,
    GitStatusEntry,
    GitStatusSummary,
    build_git_add_args,
    build_git_branches_args,
    build_git_checkout_branch_args,
    build_git_clean_untracked_args,
    build_git_commit_args,
    build_git_create_branch_args,
    build_git_discard_all_tracked_args,
    build_git_discard_tracked_args,
    build_git_fetch_args,
    build_git_log_args,
    build_git_merge_abort_args,
    build_git_merge_args,
    build_git_merge_continue_args,
    build_git_pull_args,
    build_git_push_args,
    build_git_remote_url_args,
    build_git_resolve_args,
    build_git_status_args,
    build_git_show_stage_args,
    parse_git_branches,
    parse_git_log,
    parse_git_status_porcelain_v2,
)
from .ignore_rules import (
    IgnoreRuleReport,
    build_git_ignore_bat_command,
    parse_git_ignore_rules,
    resolve_git_ignore_bat_path,
)
from .log_pane import VcsLogPane
from .runner import CommandResult, CommandRunner


class GitRepoDialog(QDialog):
    def __init__(
        self,
        repo_root: str,
        display_name: str = "",
        git_exe: str = "",
        *,
        project_root: Path | None = None,
        parent: QWidget | None = None,
        auto_load: bool = True,
    ) -> None:
        super().__init__(parent)
        self.repo_root = str(Path(repo_root))
        self.display_name = display_name or Path(repo_root).name
        self.git_exe = git_exe or find_git_executable()
        self.project_root = project_root
        self.closing = False
        self.status_summary = GitStatusSummary(repo_root=self.repo_root)
        self.branches: list[GitBranchInfo] = []
        self.ignore_report: IgnoreRuleReport | None = None
        self.remote_url = ""
        self.runner = CommandRunner(self)
        self.runner.output_line.connect(self._on_runner_output)
        self._busy = False
        self._pending_operation = ""
        self._pending_paths: list[str] = []

        self.setWindowTitle(f"Git 仓库管理 · {self.display_name}")
        self.resize(1280, 760)
        self.setMinimumSize(960, 600)
        self._build_ui()
        if auto_load:
            QTimer.singleShot(0, self.refresh_status)

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 16)
        root_layout.setSpacing(10)
        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        root_layout.addWidget(splitter, 1)

        left = QWidget(splitter)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 8, 0)
        left_layout.setSpacing(8)
        title = QLabel(f"Git 仓库管理 · {self.display_name}")
        title.setObjectName("title")
        left_layout.addWidget(title)
        self.repo_path_label = QLabel(f"仓库路径：{self.repo_root}")
        self.repo_path_label.setWordWrap(True)
        left_layout.addWidget(self.repo_path_label)
        self.remote_label = QLabel("远端地址：读取中…")
        self.remote_label.setWordWrap(True)
        left_layout.addWidget(self.remote_label)
        self.summary_label = QLabel("当前分支：待检查")
        self.summary_label.setWordWrap(True)
        left_layout.addWidget(self.summary_label)

        branch_bar = QHBoxLayout()
        branch_bar.addWidget(QLabel("分支："))
        self.branch_combo = QComboBox()
        self.branch_combo.setMinimumWidth(230)
        branch_bar.addWidget(self.branch_combo, 1)
        self.switch_branch_btn = QPushButton("切换分支")
        self.create_branch_btn = QPushButton("新建分支…")
        self.merge_branch_btn = QPushButton("合并分支…")
        self.abort_merge_btn = QPushButton("中止合并")
        self.abort_merge_btn.setVisible(False)
        for button in (self.switch_branch_btn, self.create_branch_btn, self.merge_branch_btn, self.abort_merge_btn):
            branch_bar.addWidget(button)
        left_layout.addLayout(branch_bar)

        ignore_group = QGroupBox("Git 过滤规则（.gitignore）")
        ignore_layout = QVBoxLayout(ignore_group)
        ignore_bar = QHBoxLayout()
        self.ignore_status_label = QLabel("过滤规则状态：读取中…")
        self.ignore_status_label.setWordWrap(True)
        self.init_ignore_btn = QPushButton("初始化过滤规则")
        ignore_bar.addWidget(self.ignore_status_label, 1)
        ignore_bar.addWidget(self.init_ignore_btn)
        ignore_layout.addLayout(ignore_bar)
        left_layout.addWidget(ignore_group)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["选择", "文件路径", "工作区状态", "暂存状态", "冲突"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(48)
        for col, width in enumerate((52, 360, 120, 120, 100)):
            self.table.setColumnWidth(col, width)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        left_layout.addWidget(self.table, 1)

        action_bar = QHBoxLayout()
        self.refresh_btn = QPushButton("刷新状态 (Fetch)")
        self.commit_btn = QPushButton("Commit（提交）…")
        self.pull_btn = QPushButton("Pull（拉取）")
        self.push_btn = QPushButton("Push（推送）")
        self.discard_btn = QPushButton("放弃本地更改…")
        self.log_btn = QPushButton("查看提交日志…")
        self.resolve_btn = QPushButton("解决冲突…")
        self.resolve_btn.setEnabled(False)
        self.cancel_btn = QPushButton("取消任务")
        self.cancel_btn.setEnabled(False)
        for button in (self.refresh_btn, self.commit_btn, self.pull_btn, self.push_btn, self.discard_btn, self.log_btn, self.resolve_btn, self.cancel_btn):
            action_bar.addWidget(button)
        left_layout.addLayout(action_bar)
        self.state_label = QLabel("就绪")
        self.state_label.setWordWrap(True)
        left_layout.addWidget(self.state_label)
        self.close_btn = QPushButton("关闭")
        close_bar = QHBoxLayout()
        close_bar.addStretch()
        close_bar.addWidget(self.close_btn)
        left_layout.addLayout(close_bar)

        self.log_pane = VcsLogPane("Git 日志", splitter)
        splitter.addWidget(left)
        splitter.addWidget(self.log_pane)
        splitter.setSizes([820, 420])

        self.refresh_btn.clicked.connect(self.refresh_status)
        self.commit_btn.clicked.connect(self.commit_changes)
        self.pull_btn.clicked.connect(self.pull)
        self.push_btn.clicked.connect(self.push)
        self.discard_btn.clicked.connect(self.discard_changes)
        self.log_btn.clicked.connect(self.view_log)
        self.resolve_btn.clicked.connect(self.resolve_conflicts)
        self.cancel_btn.clicked.connect(self.cancel_current_task)
        self.switch_branch_btn.clicked.connect(self.switch_branch)
        self.create_branch_btn.clicked.connect(self.create_branch)
        self.merge_branch_btn.clicked.connect(self.merge_branch)
        self.abort_merge_btn.clicked.connect(self.abort_merge)
        self.init_ignore_btn.clicked.connect(self.init_ignore_rules)
        self.close_btn.clicked.connect(self.accept)

    def _on_runner_output(self, text: str, level: str) -> None:
        self.log_pane.append_log(text, level)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for button in (self.refresh_btn, self.commit_btn, self.pull_btn, self.push_btn, self.discard_btn, self.log_btn, self.switch_branch_btn, self.create_branch_btn, self.merge_branch_btn, self.init_ignore_btn):
            button.setEnabled(not busy)
        self.resolve_btn.setEnabled(not busy and bool(self.status_summary.conflicts))
        self.abort_merge_btn.setEnabled(not busy and self.status_summary.merging)
        self.cancel_btn.setEnabled(busy)

    def _run(self, args: list[str], callback, *, timeout_ms: int = 120000, stream_output: bool = False) -> None:
        if not self.git_exe:
            QMessageBox.warning(self, "Git 不可用", "未找到 git.exe，请先在环境设置中配置 Git 命令行客户端。")
            return
        self.log_pane.log_command(self.git_exe, args)
        self.runner.run(self.git_exe, args, callback, timeout_ms=timeout_ms, stream_output=stream_output)

    def refresh_status(self) -> None:
        if self._busy:
            return
        self._set_busy(True)
        self.state_label.setText("正在 Fetch 并读取 Git 状态…")
        self._run(build_git_fetch_args(self.repo_root), self._on_fetch_done, timeout_ms=300000)

    def _on_fetch_done(self, result: CommandResult) -> None:
        if result.cancelled:
            self._set_busy(False)
            return
        if not result.ok:
            self.log_pane.log_warning(f"git fetch 失败，将继续读取本地状态：{result.stderr.strip() or result.exit_code}")
        self._run(build_git_status_args(self.repo_root), self._on_status_done, stream_output=False)

    def _on_status_done(self, result: CommandResult) -> None:
        if result.cancelled:
            self._set_busy(False)
            return
        if result.ok:
            self.status_summary = parse_git_status_porcelain_v2(result.stdout, self.repo_root)
            self._render_status()
            self._check_ignore_rules()
            self._load_branches()
            self.state_label.setText("状态已刷新。")
        else:
            self.state_label.setText(f"读取 Git 状态失败：{result.stderr.strip() or result.exit_code}")
            self.log_pane.log_error(self.state_label.text())
            self._set_busy(False)

    def _render_status(self) -> None:
        summary = self.status_summary
        branch = summary.branch or "HEAD（游离状态）"
        details = [f"当前分支：{branch}"]
        if summary.upstream:
            details.append(f"↑Ahead {summary.ahead}")
            details.append(f"↓Behind {summary.behind}")
        if summary.merging:
            details.append("合并中")
        if summary.rebasing:
            details.append("变基中")
        self.summary_label.setText(" · ".join(details))
        self.abort_merge_btn.setVisible(summary.merging)
        self.table.setRowCount(len(summary.entries))
        for row_index, entry in enumerate(summary.entries):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            check.setCheckState(Qt.CheckState.Checked if not entry.conflict else Qt.CheckState.Unchecked)
            check.setData(Qt.ItemDataRole.UserRole, entry)
            self.table.setItem(row_index, 0, check)
            values = (entry.path, entry.worktree_label, entry.index_label, "冲突" if entry.conflict else "—")
            for col, text in enumerate(values, 1):
                item = QTableWidgetItem(text)
                item.setToolTip(entry.full_path if col == 1 else text)
                self.table.setItem(row_index, col, item)
        self.resolve_btn.setEnabled(bool(summary.conflicts))

    def _check_ignore_rules(self) -> None:
        target = Path(self.repo_root) / ".gitignore"
        try:
            content = target.read_text(encoding="utf-8-sig") if target.is_file() else ""
        except OSError:
            content = ""
        self.ignore_report = parse_git_ignore_rules(content)
        self.ignore_status_label.setText(f"过滤规则状态：{self.ignore_report.status_text}")
        self._set_busy(False)

    def _load_branches(self) -> None:
        self._run(build_git_branches_args(self.repo_root), self._on_branches_done, stream_output=False)

    def _on_branches_done(self, result: CommandResult) -> None:
        if result.ok:
            self.branches = parse_git_branches(result.stdout)
            self.branch_combo.blockSignals(True)
            self.branch_combo.clear()
            for branch in self.branches:
                label = ("当前 · " if branch.is_current else "远端 · " if branch.is_remote else "") + branch.name
                self.branch_combo.addItem(label, branch.name)
            current = next((index for index, branch in enumerate(self.branches) if branch.is_current), -1)
            if current >= 0:
                self.branch_combo.setCurrentIndex(current)
            self.branch_combo.blockSignals(False)
            self._load_remote_url()

    def _load_remote_url(self) -> None:
        self._run(build_git_remote_url_args(self.repo_root), self._on_remote_done, stream_output=False)

    def _on_remote_done(self, result: CommandResult) -> None:
        if result.ok:
            self.remote_url = result.stdout.strip()
            self.remote_label.setText(f"远端地址：{self.remote_url or '未配置 origin'}")

    def _selected_entries(self) -> list[GitStatusEntry]:
        selected: list[GitStatusEntry] = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                entry = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(entry, GitStatusEntry):
                    selected.append(entry)
        return selected

    def switch_branch(self) -> None:
        branch = self.branch_combo.currentData()
        if not branch:
            return
        remotes = {item.name for item in self.branches if item.is_remote}
        self._set_busy(True)
        self._run(build_git_checkout_branch_args(self.repo_root, branch, remote_branches=remotes), self._on_action_done)

    def create_branch(self) -> None:
        name, accepted = QInputDialog.getText(self, "新建分支", "分支名称：")
        if not accepted or not name.strip():
            return
        self._set_busy(True)
        self._run(build_git_create_branch_args(self.repo_root, name.strip()), self._on_action_done)

    def merge_branch(self) -> None:
        candidates = [item.name for item in self.branches if item.name != self.status_summary.branch]
        if not candidates:
            QMessageBox.information(self, "合并分支", "没有可合并的其他分支。")
            return
        branch, accepted = QInputDialog.getItem(self, "合并分支", "选择要合并的分支：", candidates, 0, False)
        if not accepted:
            return
        self._set_busy(True)
        self._run(build_git_merge_args(self.repo_root, branch), self._on_action_done, timeout_ms=300000)

    def abort_merge(self) -> None:
        if QMessageBox.question(self, "中止合并", "确定中止当前合并并恢复合并前状态吗？") != QMessageBox.StandardButton.Yes:
            return
        self._set_busy(True)
        self._run(build_git_merge_abort_args(self.repo_root), self._on_action_done)

    def commit_changes(self) -> None:
        entries = self._selected_entries()
        if not entries:
            QMessageBox.information(self, "提交", "请先勾选要提交的文件。")
            return
        message, accepted = QInputDialog.getText(self, "Commit（提交）", "提交说明：")
        if not accepted or not message.strip():
            return
        self._pending_operation = message.strip()
        self._pending_paths = [entry.path for entry in entries]
        self._set_busy(True)
        self._run(build_git_add_args(self.repo_root, self._pending_paths), self._on_add_done)

    def _on_add_done(self, result: CommandResult) -> None:
        if not result.ok:
            self._on_action_done(result)
            return
        self._run(build_git_commit_args(self.repo_root, self._pending_operation), self._on_action_done)

    def pull(self) -> None:
        self._set_busy(True)
        self._run(build_git_pull_args(self.repo_root), self._on_action_done, timeout_ms=300000)

    def push(self) -> None:
        self._set_busy(True)
        self._run(build_git_push_args(self.repo_root, self.status_summary.branch, upstream=self.status_summary.upstream), self._on_action_done, timeout_ms=300000)

    def discard_changes(self) -> None:
        entries = self._selected_entries()
        clean_untracked = QMessageBox.question(self, "放弃本地更改", "同时清理未跟踪文件吗？") == QMessageBox.StandardButton.Yes
        if entries:
            text = f"将放弃勾选的 {len(entries)} 个文件的本地更改，是否继续？"
        else:
            text = "未勾选文件，将放弃全部已跟踪本地更改，是否继续？"
        if QMessageBox.question(self, "二次确认", text) != QMessageBox.StandardButton.Yes:
            return
        self._set_busy(True)
        args = build_git_discard_tracked_args(self.repo_root, [entry.path for entry in entries]) if entries else build_git_discard_all_tracked_args(self.repo_root)
        self._pending_operation = "clean" if clean_untracked else ""
        self._run(args, self._on_discard_done)

    def _on_discard_done(self, result: CommandResult) -> None:
        if not result.ok:
            self._on_action_done(result)
            return
        if self._pending_operation == "clean":
            self._run(build_git_clean_untracked_args(self.repo_root), self._on_action_done)
        else:
            self._on_action_done(result)

    def view_log(self) -> None:
        entry = self._selected_entries()
        path = entry[0].path if entry else ""
        self._set_busy(True)
        self._run(build_git_log_args(self.repo_root, path), self._on_log_done, stream_output=False)

    def _on_log_done(self, result: CommandResult) -> None:
        if result.ok:
            logs = parse_git_log(result.stdout)
            self.log_pane.log_info(f"提交日志：{len(logs)} 条")
            for item in logs:
                self.log_pane.log_info(f"{item.date_beijing}  {item.commit[:10]}  {item.author}  {item.subject}")
        self._set_busy(False)

    def resolve_conflicts(self) -> None:
        conflicts = self.status_summary.conflicts
        if not conflicts:
            return
        mode, accepted = QInputDialog.getItem(self, "解决冲突", "选择解决方式：", ["使用本地版本 (Mine)", "使用远端版本 (Theirs)"], 0, False)
        if not accepted:
            return
        choice = "theirs" if "Theirs" in mode else "ours"
        self._pending_paths = [entry.path for entry in conflicts]
        self._set_busy(True)
        self._run(build_git_resolve_args(self.repo_root, self._pending_paths, choice), self._on_resolve_done)

    def _on_resolve_done(self, result: CommandResult) -> None:
        if not result.ok:
            self._on_action_done(result)
            return
        self._run(build_git_add_args(self.repo_root, self._pending_paths), self._on_action_done)

    def init_ignore_rules(self) -> None:
        bat = resolve_git_ignore_bat_path(self.project_root)
        if bat is None:
            QMessageBox.warning(self, "未找到脚本", "未找到 ue_git_ignore_v1.1.bat。")
            return
        box = QMessageBox(self)
        box.setWindowTitle("初始化 Git 过滤规则")
        box.setText(f"将对仓库运行 {bat.name}：\n\n{self.repo_root}")
        fix = box.addButton("完整初始化 (/fix)", QMessageBox.ButtonRole.AcceptRole)
        ignore = box.addButton("仅写入规则 (/ignore)", QMessageBox.ButtonRole.ActionRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked not in (fix, ignore):
            return
        mode = "fix" if clicked is fix else "ignore"
        program, args = build_git_ignore_bat_command(bat, self.repo_root, mode)
        self._set_busy(True)
        self.log_pane.log_command(program, args)
        self.runner.run(program, args, self._on_action_done, timeout_ms=300000)

    def _on_action_done(self, result: CommandResult) -> None:
        if result.cancelled:
            self._set_busy(False)
            return
        if result.ok:
            self.log_pane.log_info("Git 操作完成。")
        else:
            self.log_pane.log_error(result.stderr.strip() or f"Git 操作失败，退出码 {result.exit_code}")
        self._set_busy(False)
        self.refresh_status()

    def create_context_menu(self, pos: QPoint) -> QMenu:
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self)
        row = self.table.rowAt(pos.y())
        if row < 0:
            row = self.table.currentRow()
        entry = None
        item = self.table.item(row, 0) if row >= 0 else None
        if item:
            entry = item.data(Qt.ItemDataRole.UserRole)
        discard = menu.addAction("放弃此文件本地更改")
        log = menu.addAction("查看此文件提交日志…")
        reveal = menu.addAction("打开所在文件夹")
        menu.addSeparator()
        mine = theirs = export_mine = export_theirs = None
        if isinstance(entry, GitStatusEntry) and entry.conflict:
            mine = menu.addAction("使用本地版本 (Mine)")
            theirs = menu.addAction("使用远端版本 (Theirs)")
            export_mine = menu.addAction("导出本地版本…")
            export_theirs = menu.addAction("导出远端版本…")
        if isinstance(entry, GitStatusEntry):
            discard.triggered.connect(lambda _checked=False, e=entry: self._discard_entry(e))
            log.triggered.connect(lambda _checked=False, e=entry: self._view_entry_log(e))
            reveal.triggered.connect(lambda _checked=False, e=entry: QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(e.full_path).parent))))
            if mine:
                mine.triggered.connect(lambda: self._resolve_entries([entry], "ours"))
                theirs.triggered.connect(lambda: self._resolve_entries([entry], "theirs"))
                export_mine.triggered.connect(lambda: self._export_stage(entry, 2))
                export_theirs.triggered.connect(lambda: self._export_stage(entry, 3))
        else:
            discard.setEnabled(False)
            log.setEnabled(False)
            reveal.setEnabled(False)
        return menu

    def _show_context_menu(self, pos: QPoint) -> None:
        menu = self.create_context_menu(pos)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _discard_entry(self, entry: GitStatusEntry) -> None:
        if QMessageBox.question(self, "放弃本地更改", f"确定放弃「{entry.path}」的本地更改吗？") != QMessageBox.StandardButton.Yes:
            return
        self._set_busy(True)
        if entry.untracked:
            try:
                Path(entry.full_path).unlink()
            except OSError as exc:
                QMessageBox.warning(self, "删除失败", str(exc))
            self._set_busy(False)
            self.refresh_status()
            return
        self._run(build_git_discard_tracked_args(self.repo_root, entry.path), self._on_action_done)

    def _view_entry_log(self, entry: GitStatusEntry) -> None:
        self._set_busy(True)
        self._run(build_git_log_args(self.repo_root, entry.path), self._on_log_done, stream_output=False)

    def _resolve_entries(self, entries: list[GitStatusEntry], mode: str) -> None:
        self._pending_paths = [entry.path for entry in entries]
        self._set_busy(True)
        self._run(build_git_resolve_args(self.repo_root, self._pending_paths, mode), self._on_resolve_done)

    def _export_stage(self, entry: GitStatusEntry, stage: int) -> None:
        target, _ = QFileDialog.getSaveFileName(self, "导出冲突版本", str(Path(entry.full_path).with_suffix(Path(entry.full_path).suffix + f".{stage}")))
        if not target:
            return
        self._set_busy(True)
        self._pending_operation = target
        self._run(build_git_show_stage_args(self.repo_root, entry.path, stage), lambda result: self._on_export_done(result, target), stream_output=False)

    def _on_export_done(self, result: CommandResult, target: str) -> None:
        if result.ok:
            try:
                Path(target).write_bytes(result.stdout_bytes)
                self.log_pane.log_info(f"已导出备份：{target}")
            except OSError as exc:
                self.log_pane.log_error(f"导出失败：{exc}")
        else:
            self.log_pane.log_error(result.stderr.strip() or "导出冲突版本失败")
        self._set_busy(False)

    def cancel_current_task(self) -> None:
        self.runner.cancel()
        self._set_busy(False)
        self.state_label.setText("已取消当前任务。")

    def shutdown(self) -> None:
        self.closing = True
        self.runner.shutdown()
