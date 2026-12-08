"""引擎/工程已安装插件的批量版本控制检查窗口（支持全选/单选、更新、清理、冲突解决、过滤规则）。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import xml.etree.ElementTree as ET

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .commit_dialog import CommitConfirmDialog
from .conflict_dialog import ConflictItem, ConflictResolveDialog
from .detector import RepoDetectionResult, detect_repo
from .ignore_rules import build_ignore_bat_command, parse_ignore_rules, resolve_ignore_bat_path
from .log_pane import VcsLogPane
from .runner import CommandResult, CommandRunner
from .svn_client import (
    SvnStatusSummary,
    build_cleanup_args,
    build_propget_args,
    build_status_args,
    build_update_args,
    ensure_svn_tmp_dir,
    is_out_of_date_error,
    needs_cleanup_from_error,
    parse_svn_status_xml,
    prepare_add_command,
    prepare_commit_command,
)


@dataclass
class PluginVcsRow:
    plugin_id: str
    name: str
    path: str
    detection: RepoDetectionResult
    status_text: str = "待检查"
    ignore_text: str = "—"
    conflicts: list[ConflictItem] = None

    def __post_init__(self) -> None:
        if self.conflicts is None:
            self.conflicts = []


class BatchPluginsVcsDialog(QDialog):
    def __init__(
        self,
        plugins: list[dict],
        scope_title: str,
        *,
        ensure_svn_cli,
        open_single_panel,
        project_root: Path | None = None,
        parent: QWidget | None = None,
        auto_probe: bool = True,
    ) -> None:
        super().__init__(parent)
        self.raw_plugins = list(plugins)
        self.scope_title = scope_title
        self.ensure_svn_cli = ensure_svn_cli
        self.open_single_panel = open_single_panel
        self.project_root = project_root
        self.closing = False

        self.rows: list[PluginVcsRow] = []
        self.svn_exe = ""
        self.runner = CommandRunner(self)
        self.runner.output_line.connect(self._on_runner_output)
        self.runner.progress_chunk.connect(self._on_runner_progress)

        # 批量队列状态
        self._task_kind = ""  # "probe_ignores" | "check" | "cleanup" | "init_ignore"
        self._queue: list[int] = []
        self._current_row_index: int = -1
        self._current_summary: SvnStatusSummary | None = None
        self._current_retry_cleanup = False
        self._skip_all_commits = False
        self._skip_update_after_commit = False
        self._transfer_processed = 0
        self._transfer_transmitted = 0
        self._ignore_mode = "fix"
        self._bat_path: Path | None = None
        self._global_ign_buf = ""

        self.setWindowTitle(f"检查插件版本状态 · {scope_title}")
        self.resize(1260, 740)
        self.setMinimumSize(940, 560)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 16)
        root_layout.setSpacing(10)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        root_layout.addWidget(splitter, 1)

        left = QWidget(splitter)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 8, 0)
        left_layout.setSpacing(10)

        title = QLabel(f"插件版本控制批量检查 · {scope_title}")
        title.setObjectName("title")
        left_layout.addWidget(title)

        desc = QLabel(
            "勾选需要检查的插件（支持全选或单选），可批量执行 SVN 清理、提交、拉取、冲突解决与过滤规则初始化；"
            "双击任意 SVN 插件行可打开其独立 SVN 详细面板。"
        )
        desc.setObjectName("description")
        desc.setWordWrap(True)
        left_layout.addWidget(desc)

        sel_bar = QHBoxLayout()
        self.select_all_btn = QPushButton("全选")
        self.select_none_btn = QPushButton("取消全选")
        self.select_svn_btn = QPushButton("仅选 SVN 插件")
        self.reprobe_btn = QPushButton("重新探测")
        for btn in (self.select_all_btn, self.select_none_btn, self.select_svn_btn, self.reprobe_btn):
            sel_bar.addWidget(btn)
        sel_bar.addStretch()
        left_layout.addLayout(sel_bar)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["选择", "插件名称", "版本控制", "检查状态", "过滤规则", "安装路径"])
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
        for col, width in enumerate((56, 180, 100, 160, 150, 260)):
            self.table.setColumnWidth(col, width)
        left_layout.addWidget(self.table, 1)

        op_bar = QHBoxLayout()
        self.check_btn = QPushButton("检查选中插件")
        self.cleanup_btn = QPushButton("清理选中")
        self.init_ignore_btn = QPushButton("初始化选中过滤规则")
        self.open_panel_btn = QPushButton("打开详细面板")
        self.resolve_btn = QPushButton("解决冲突…")
        self.resolve_btn.setEnabled(False)
        self.cancel_btn = QPushButton("取消任务")
        self.cancel_btn.setEnabled(False)
        for btn in (
            self.check_btn,
            self.cleanup_btn,
            self.init_ignore_btn,
            self.open_panel_btn,
            self.resolve_btn,
            self.cancel_btn,
        ):
            op_bar.addWidget(btn)
        op_bar.addStretch()
        left_layout.addLayout(op_bar)

        bottom = QHBoxLayout()
        self.state_label = QLabel("正在探测插件版本控制类型…")
        self.state_label.setWordWrap(True)
        bottom.addWidget(self.state_label, 1)
        self.close_btn = QPushButton("关闭")
        bottom.addWidget(self.close_btn)
        left_layout.addLayout(bottom)

        self.log_pane = VcsLogPane("批量检查日志", splitter)
        splitter.addWidget(left)
        splitter.addWidget(self.log_pane)
        splitter.setSizes([800, 440])

        self.select_all_btn.clicked.connect(lambda: self._set_selection("all"))
        self.select_none_btn.clicked.connect(lambda: self._set_selection("none"))
        self.select_svn_btn.clicked.connect(lambda: self._set_selection("svn"))
        self.reprobe_btn.clicked.connect(self.probe_plugins)
        self.check_btn.clicked.connect(self.start_batch_check)
        self.cleanup_btn.clicked.connect(self.start_batch_cleanup)
        self.init_ignore_btn.clicked.connect(self.start_batch_init_ignore)
        self.open_panel_btn.clicked.connect(self.open_current_detail_panel)
        self.resolve_btn.clicked.connect(self.open_batch_conflicts)
        self.cancel_btn.clicked.connect(self.cancel_current_task)
        self.close_btn.clicked.connect(self.accept)
        self.table.cellDoubleClicked.connect(lambda row, _col: self._open_detail_for_row(row))

        if auto_probe:
            QTimer.singleShot(0, self.probe_plugins)

    def _on_runner_output(self, text: str, level: str) -> None:
        self._handle_transfer_line(text)
        self.log_pane.append_log(text, level)

    def _on_runner_progress(self, kind: str, delta: int) -> None:
        if kind == "transmit_dots":
            self._transfer_transmitted += delta
            self.log_pane.update_transfer_progress(transmitted=self._transfer_transmitted, phase="transmit")

    def _handle_transfer_line(self, text: str) -> None:
        stripped = text.strip()
        if stripped.startswith(("Adding", "Sending", "Deleting", "Replacing")):
            self._transfer_processed += 1
            self.log_pane.update_transfer_progress(processed=self._transfer_processed)
        elif len(stripped) >= 2 and stripped[0] in "AU D G C R E" and stripped[1] in " /":
            self._transfer_processed += 1
            self.log_pane.update_transfer_progress(processed=self._transfer_processed)

    def _start_transfer_monitor(self, mode: str, total_files: int = 0) -> None:
        self._transfer_processed = 0
        self._transfer_transmitted = 0
        self.log_pane.start_transfer_monitor(mode, total_files)

    def _set_busy(self, busy: bool) -> None:
        for btn in (
            self.select_all_btn,
            self.select_none_btn,
            self.select_svn_btn,
            self.reprobe_btn,
            self.check_btn,
            self.cleanup_btn,
            self.init_ignore_btn,
            self.open_panel_btn,
        ):
            btn.setEnabled(not busy)
        self.resolve_btn.setEnabled((not busy) and bool(self._all_conflicts()))
        self.cancel_btn.setEnabled(busy)

    def _all_conflicts(self) -> list[ConflictItem]:
        items: list[ConflictItem] = []
        for row in self.rows:
            items.extend(row.conflicts)
        return items

    def _vcs_display(self, vcs_type: str) -> str:
        if vcs_type == "svn":
            return "SVN"
        if vcs_type == "git":
            return "Git（开发中）"
        return "无版本控制"

    def probe_plugins(self) -> None:
        if self.closing or self.runner.is_running():
            return
        self.rows = []
        for item in self.raw_plugins:
            path = str(item.get("path", "") or "")
            name = str(item.get("name", "") or item.get("id", "") or Path(path).name)
            pid = str(item.get("id", "") or name)
            # 引擎插件不向上越级搜索引擎目录，避免误判
            det = detect_repo(path, allow_parent_search=False)
            status = "待检查" if det.vcs_type == "svn" else ("Git 开发中" if det.vcs_type == "git" else "无版本控制")
            self.rows.append(PluginVcsRow(plugin_id=pid, name=name, path=path, detection=det, status_text=status))

        self.table.setRowCount(len(self.rows))
        for idx, row in enumerate(self.rows):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            chk.setCheckState(Qt.CheckState.Checked if row.detection.vcs_type == "svn" else Qt.CheckState.Unchecked)
            self.table.setItem(idx, 0, chk)
            for col, text in enumerate(
                (row.name, self._vcs_display(row.detection.vcs_type), row.status_text, row.ignore_text, row.path),
                start=1,
            ):
                cell = QTableWidgetItem(text)
                cell.setToolTip(row.path if col == 5 else text)
                self.table.setItem(idx, col, cell)

        svn_indices = [i for i, r in enumerate(self.rows) if r.detection.vcs_type == "svn"]
        git_count = sum(1 for r in self.rows if r.detection.vcs_type == "git")
        self.state_label.setText(
            f"共 {len(self.rows)} 个插件：SVN {len(svn_indices)} 个，Git {git_count} 个，无版本控制 {len(self.rows) - len(svn_indices) - git_count} 个。"
        )
        if svn_indices:
            first_svn = self.rows[svn_indices[0]].detection
            if first_svn.has_cli and first_svn.cli_path:
                self.svn_exe = first_svn.cli_path
                self._start_probe_ignores(svn_indices)

    def _update_row_cells(self, row_idx: int) -> None:
        if not (0 <= row_idx < len(self.rows)):
            return
        row = self.rows[row_idx]
        c3 = self.table.item(row_idx, 3)
        c4 = self.table.item(row_idx, 4)
        if c3 is not None:
            c3.setText(row.status_text)
            c3.setToolTip(row.status_text)
        if c4 is not None:
            c4.setText(row.ignore_text)
            c4.setToolTip(row.ignore_text)

    def _set_selection(self, mode: str) -> None:
        for idx, row in enumerate(self.rows):
            item = self.table.item(idx, 0)
            if item is None:
                continue
            if mode == "all":
                checked = True
            elif mode == "svn":
                checked = row.detection.vcs_type == "svn"
            else:
                checked = False
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def _checked_indices(self) -> list[int]:
        indices: list[int] = []
        for idx in range(len(self.rows)):
            item = self.table.item(idx, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                indices.append(idx)
        return indices

    def _ensure_svn_ready(self) -> bool:
        svn_rows = [r for r in self.rows if r.detection.vcs_type == "svn"]
        tortoise_hint = any(r.detection.tortoise_without_cli for r in svn_rows)
        exe = self.ensure_svn_cli(tortoise_without_cli=tortoise_hint, parent=self)
        if not exe:
            return False
        self.svn_exe = exe
        return True

    # ---------------- 探测各 SVN 插件过滤规则 ----------------

    def _start_probe_ignores(self, indices: list[int]) -> None:
        if not indices or not self.svn_exe or self.runner.is_running():
            return
        self._task_kind = "probe_ignores"
        self._queue = list(indices)
        self._set_busy(True)
        self._run_next_in_queue()

    # ---------------- 批量检查选中插件 ----------------

    def start_batch_check(self) -> None:
        if self.closing or self.runner.is_running():
            return
        indices = self._checked_indices()
        if not indices:
            QMessageBox.information(self, "提示", "请先勾选至少一个插件。")
            return
        if any(self.rows[i].detection.vcs_type == "svn" for i in indices):
            if not self._ensure_svn_ready():
                return
        for idx in indices:
            self.rows[idx].conflicts = []
        self._task_kind = "check"
        self._queue = list(indices)
        self._skip_all_commits = False
        self._set_busy(True)
        self.log_pane.log_info(f"========== 开始批量检查 {len(indices)} 个选中插件 ==========")
        self._run_next_in_queue()

    # ---------------- 批量清理 ----------------

    def start_batch_cleanup(self) -> None:
        if self.closing or self.runner.is_running():
            return
        indices = [i for i in self._checked_indices() if self.rows[i].detection.vcs_type == "svn"]
        if not indices:
            QMessageBox.information(self, "提示", "请先勾选至少一个 SVN 插件。")
            return
        if not self._ensure_svn_ready():
            return
        self._task_kind = "cleanup"
        self._queue = list(indices)
        self._set_busy(True)
        self.log_pane.log_info(f"========== 开始批量清理 {len(indices)} 个 SVN 插件 ==========")
        self._run_next_in_queue()

    # ---------------- 批量初始化过滤规则 ----------------

    def start_batch_init_ignore(self) -> None:
        if self.closing or self.runner.is_running():
            return
        indices = [i for i in self._checked_indices() if self.rows[i].detection.vcs_type == "svn"]
        if not indices:
            QMessageBox.information(self, "提示", "请先勾选至少一个 SVN 插件。")
            return
        if not self._ensure_svn_ready():
            return
        bat_path = resolve_ignore_bat_path(self.project_root)
        if bat_path is None:
            QMessageBox.warning(self, "未找到脚本", "未找到项目根目录下的 ue_svn_ignore_v1.1.bat。")
            return

        box = QMessageBox(self)
        box.setWindowTitle("批量初始化 SVN 过滤规则")
        box.setText(f"将为选中的 {len(indices)} 个 SVN 插件依次运行 {bat_path.name} 覆写过滤规则。")
        box.setInformativeText(
            "• 完整初始化（/fix，推荐）：写入规则并将已入库缓存目录移出版本控制（本地文件保留）。\n"
            "• 仅写入忽略规则（/ignore）：只写属性，不移出任何已入库目标。"
        )
        fix_btn = box.addButton("完整初始化 (/fix)", QMessageBox.ButtonRole.AcceptRole)
        ign_btn = box.addButton("仅写入规则 (/ignore)", QMessageBox.ButtonRole.ActionRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked == fix_btn:
            self._ignore_mode = "fix"
        elif clicked == ign_btn:
            self._ignore_mode = "ignore"
        else:
            return

        self._bat_path = bat_path
        self._task_kind = "init_ignore"
        self._queue = list(indices)
        self._set_busy(True)
        self.log_pane.log_info(f"========== 开始批量初始化 {len(indices)} 个 SVN 插件过滤规则 (/{self._ignore_mode}) ==========")
        self._run_next_in_queue()

    # ---------------- 队列调度器 ----------------

    def _run_next_in_queue(self) -> None:
        if self.closing:
            self._set_busy(False)
            return
        if not self._queue:
            self._finish_batch_task()
            return

        idx = self._queue.pop(0)
        self._current_row_index = idx
        row = self.rows[idx]

        if self._task_kind == "probe_ignores":
            self._probe_row_global_ignore(idx)
            return

        if row.detection.vcs_type == "none":
            row.status_text = "无版本控制（已跳过）"
            self._update_row_cells(idx)
            self.log_pane.log_info(f"[{row.name}] 未检测到版本控制，已跳过。")
            self._run_next_in_queue()
            return

        if row.detection.vcs_type == "git":
            row.status_text = "Git（开发中，已跳过）"
            self._update_row_cells(idx)
            self.log_pane.log_warning(f"[{row.name}] 检测到 Git 仓库，Git 功能正在开发中，已跳过。")
            self._run_next_in_queue()
            return

        wc_root = row.detection.root_path or row.path

        if self._task_kind == "cleanup":
            row.status_text = "清理中…"
            self._update_row_cells(idx)
            self.state_label.setText(f"正在清理插件：{row.name}…")
            args = build_cleanup_args(wc_root)
            self.log_pane.log_command(self.svn_exe, args)
            self.runner.run(self.svn_exe, args, self._on_batch_cleanup_one, timeout_ms=180000)
            return

        if self._task_kind == "init_ignore":
            assert self._bat_path is not None
            row.status_text = "初始化过滤规则中…"
            self._update_row_cells(idx)
            self.state_label.setText(f"正在初始化过滤规则：{row.name}…")
            program, args = build_ignore_bat_command(self._bat_path, wc_root, mode=self._ignore_mode)
            self.log_pane.log_command(program, args)
            self.runner.run(
                program,
                args,
                self._on_batch_init_ignore_one,
                working_dir=wc_root,
                encoding="gbk",
                timeout_ms=300000,
                close_stdin_with_newline=True,
            )
            return

        # self._task_kind == "check"
        self._current_retry_cleanup = False
        self._start_check_one_svn(idx)

    def _probe_row_global_ignore(self, idx: int) -> None:
        row = self.rows[idx]
        wc_root = row.detection.root_path or row.path
        args = build_propget_args("svn:global-ignores", wc_root)
        self.runner.run(self.svn_exe, args, self._on_probe_global_ignore, stream_output=False, timeout_ms=30000)

    def _on_probe_global_ignore(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        self._global_ign_buf = result.stdout if result.ok else ""
        row = self.rows[self._current_row_index]
        wc_root = row.detection.root_path or row.path
        args = build_propget_args("svn:ignore", wc_root)
        self.runner.run(self.svn_exe, args, self._on_probe_local_ignore, stream_output=False, timeout_ms=30000)

    def _on_probe_local_ignore(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        local_text = result.stdout if result.ok else ""
        report = parse_ignore_rules(self._global_ign_buf, local_text)
        row = self.rows[self._current_row_index]
        row.ignore_text = report.status_text
        self._update_row_cells(self._current_row_index)
        self._run_next_in_queue()

    def _on_batch_cleanup_one(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        row = self.rows[self._current_row_index]
        if result.ok:
            row.status_text = "清理完成"
            self.log_pane.log_info(f"[{row.name}] svn cleanup 完成。")
        else:
            err = result.stderr.strip() or f"退出码 {result.exit_code}"
            row.status_text = f"清理失败"
            self.log_pane.log_error(f"[{row.name}] 清理失败：{err}")
        self._update_row_cells(self._current_row_index)
        self._run_next_in_queue()

    def _on_batch_init_ignore_one(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        row = self.rows[self._current_row_index]
        if result.ok:
            row.status_text = "过滤规则已初始化"
            self.log_pane.log_info(f"[{row.name}] 过滤规则初始化完成。")
            # 顺手刷新该行的过滤规则状态
            wc_root = row.detection.root_path or row.path
            args = build_propget_args("svn:global-ignores", wc_root)
            self.runner.run(self.svn_exe, args, self._on_after_init_ignore_propget, stream_output=False, timeout_ms=30000)
            return
        err = result.stderr.strip() or f"退出码 {result.exit_code}"
        row.status_text = "过滤规则初始化失败"
        self.log_pane.log_error(f"[{row.name}] 过滤规则初始化失败：{err}")
        self._update_row_cells(self._current_row_index)
        self._run_next_in_queue()

    def _on_after_init_ignore_propget(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        report = parse_ignore_rules(result.stdout if result.ok else "")
        row = self.rows[self._current_row_index]
        row.ignore_text = report.status_text
        self._update_row_cells(self._current_row_index)
        self._run_next_in_queue()

    # ---------------- 单插件 SVN 检查状态机 ----------------

    def _start_check_one_svn(self, idx: int) -> None:
        row = self.rows[idx]
        wc_root = row.detection.root_path or row.path
        row.status_text = "检查状态中…"
        self._update_row_cells(idx)
        self.state_label.setText(f"正在检查插件：{row.name}…")
        self.log_pane.log_info(f"--- 检查插件：{row.name} ({wc_root}) ---")
        args = build_status_args(wc_root, show_updates=True)
        self.log_pane.log_command(self.svn_exe, args)
        self.runner.run(self.svn_exe, args, self._on_check_one_status, stream_output=False, timeout_ms=120000)

    def _on_check_one_status(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        wc_root = row.detection.root_path or row.path
        if not result.ok:
            self.log_pane.stop_transfer_monitor("拉取失败")
            if needs_cleanup_from_error(result.stderr) and not self._current_retry_cleanup:
                self._current_retry_cleanup = True
                self.log_pane.log_warning(f"[{row.name}] 检测到工作副本锁定，自动执行 svn cleanup…")
                self._run_one_cleanup(next_step=lambda: self._start_check_one_svn(idx))
                return
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            row.status_text = "检查失败"
            self._update_row_cells(idx)
            self.log_pane.log_error(f"[{row.name}] 状态查询失败：{err}")
            self._run_next_in_queue()
            return

        try:
            summary = parse_svn_status_xml(result.stdout, wc_root)
        except ET.ParseError as exc:
            row.status_text = "状态解析失败"
            self._update_row_cells(idx)
            self.log_pane.log_error(f"[{row.name}] XML 解析失败：{exc}")
            self._run_next_in_queue()
            return

        self._current_summary = summary
        if summary.locked and not self._current_retry_cleanup:
            self._current_retry_cleanup = True
            self.log_pane.log_warning(f"[{row.name}] 工作副本锁定，自动执行 svn cleanup…")
            self._run_one_cleanup(next_step=self._check_one_commit_or_update)
            return
        self._check_one_commit_or_update()

    def _run_one_cleanup(self, next_step) -> None:
        idx = self._current_row_index
        row = self.rows[idx]
        wc_root = row.detection.root_path or row.path
        row.status_text = "自动清理中…"
        self._update_row_cells(idx)
        args = build_cleanup_args(wc_root)
        self.log_pane.log_command(self.svn_exe, args)
        self.runner.run(self.svn_exe, args, lambda res: self._on_one_cleanup_done(res, next_step), timeout_ms=180000)

    def _on_one_cleanup_done(self, result: CommandResult, next_step) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        if not result.ok:
            err = result.stderr.strip() or f"退出码 {result.exit_code}"
            row.status_text = "清理失败"
            self._update_row_cells(idx)
            self.log_pane.log_error(f"[{row.name}] 自动清理失败：{err}")
            self._run_next_in_queue()
            return
        self.log_pane.log_info(f"[{row.name}] 自动清理完成。")
        next_step()

    def _check_one_commit_or_update(self) -> None:
        idx = self._current_row_index
        row = self.rows[idx]
        summary = self._current_summary or SvnStatusSummary()
        wc_root = row.detection.root_path or row.path

        if summary.conflicts:
            row.conflicts = [ConflictItem(row.name, wc_root, e) for e in summary.conflicts]
            row.status_text = f"存在冲突（{len(row.conflicts)}）"
            self._update_row_cells(idx)
            self.log_pane.log_warning(f"[{row.name}] 已有 {len(row.conflicts)} 个未解决冲突，已记录待解决。")
            self._run_next_in_queue()
            return

        committable = summary.committable
        if committable and not self._skip_all_commits:
            dialog = CommitConfirmDialog(row.name, committable, allow_skip_all=True, parent=self)
            dialog.exec()
            if dialog.chosen_action == CommitConfirmDialog.ACTION_CANCEL:
                self.log_pane.log_warning("用户取消了批量检查。")
                self._queue.clear()
                self._finish_batch_task()
                return
            if dialog.chosen_action == CommitConfirmDialog.ACTION_SKIP:
                if dialog.skip_all_remaining:
                    self._skip_all_commits = True
                self._skip_update_after_commit = False
                self.log_pane.log_info(f"[{row.name}] 跳过提交，直接拉取更新…")
                self._run_one_update()
                return

            self._skip_update_after_commit = dialog.chosen_action == CommitConfirmDialog.ACTION_COMMIT_ONLY
            unversioned = [e.full_path for e in dialog.selected_entries if e.is_unversioned]
            commit_files = [e.full_path for e in dialog.selected_entries]
            msg = dialog.commit_message
            if unversioned:
                row.status_text = "加入版本控制中…"
                self._update_row_cells(idx)
                self._start_transfer_monitor("add", len(unversioned))
                add_args, cleanup_paths = prepare_add_command(unversioned)
                if cleanup_paths:
                    self.log_pane.log_info(f"[{row.name}] 待加入版本控制共 {len(unversioned)} 项，使用目标清单文件执行 svn add。")
                self.log_pane.log_command(self.svn_exe, add_args)
                self.runner.run(
                    self.svn_exe,
                    add_args,
                    lambda res: self._on_one_add_done(res, commit_files, msg),
                    timeout_ms=120000,
                    cleanup_paths=cleanup_paths,
                )
            else:
                self._run_one_commit(commit_files, msg)
            return

        self._run_one_update()

    def _on_one_add_done(self, result: CommandResult, commit_files: list[str], msg: str) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        if not result.ok:
            row = self.rows[self._current_row_index]
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            self.log_pane.log_error(f"[{row.name}] svn add 失败：{err}")
            self._run_one_update()
            return
        self._run_one_commit(commit_files, msg)

    def _run_one_commit(self, commit_files: list[str], msg: str) -> None:
        idx = self._current_row_index
        row = self.rows[idx]
        row.status_text = "提交中…"
        self._update_row_cells(idx)
        self._start_transfer_monitor("commit", len(commit_files))
        args, cleanup_paths = prepare_commit_command(commit_files, msg)
        if cleanup_paths:
            self.log_pane.log_info(f"[{row.name}] 待提交共 {len(commit_files)} 项，使用目标清单文件执行 svn commit。")
        self.log_pane.log_command(self.svn_exe, args)
        self.runner.run(
            self.svn_exe,
            args,
            self._on_one_commit_done,
            timeout_ms=300000,
            cleanup_paths=cleanup_paths,
        )

    def _on_one_commit_done(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self.log_pane.stop_transfer_monitor("任务已取消")
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        if result.ok:
            if self._skip_update_after_commit:
                self.log_pane.log_info(f"[{row.name}] 本地提交完成（仅提交模式），正在刷新工作副本状态…")
                self._run_one_local_status()
                return
            self.log_pane.log_info(f"[{row.name}] 提交成功，继续拉取更新…")
        else:
            self.log_pane.stop_transfer_monitor("提交失败")
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            row.status_text = "提交失败"
            self._update_row_cells(idx)
            if result.failed_to_start:
                self.log_pane.log_error(f"[{row.name}] 无法启动 SVN 提交进程：{err}")
                self._run_next_in_queue()
                return
            if self._skip_update_after_commit and not is_out_of_date_error(err):
                self.log_pane.log_error(f"[{row.name}] 提交失败，已中止：{err}")
                self._run_next_in_queue()
                return
            if is_out_of_date_error(err):
                self.log_pane.log_warning(f"[{row.name}] 远端已有新版本导致提交失败，继续拉取更新：{err}")
            else:
                self.log_pane.log_warning(f"[{row.name}] 提交失败，尝试继续拉取更新：{err}")
        self._run_one_update()

    def _run_one_local_status(self) -> None:
        idx = self._current_row_index
        row = self.rows[idx]
        wc_root = row.detection.root_path or row.path
        row.status_text = "刷新本地状态中…"
        self._update_row_cells(idx)
        self.log_pane.stop_transfer_monitor("本地提交完成，正在刷新工作副本状态…")
        args = build_status_args(wc_root, show_updates=False)
        self.log_pane.log_command(self.svn_exe, args)
        self.runner.run(self.svn_exe, args, self._on_one_post_status, stream_output=False, timeout_ms=120000)

    def _run_one_update(self) -> None:
        idx = self._current_row_index
        row = self.rows[idx]
        wc_root = row.detection.root_path or row.path
        row.status_text = "拉取更新中…"
        self._update_row_cells(idx)
        total = len((self._current_summary or SvnStatusSummary()).remote_updates)
        self._start_transfer_monitor("update", total)
        ensure_svn_tmp_dir(wc_root)
        args = build_update_args(wc_root)
        self.log_pane.log_command(self.svn_exe, args)
        self.runner.run(self.svn_exe, args, self._on_one_update_done, timeout_ms=600000)

    def _on_one_update_done(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        wc_root = row.detection.root_path or row.path
        if not result.ok:
            if needs_cleanup_from_error(result.stderr) and not self._current_retry_cleanup:
                self._current_retry_cleanup = True
                self._run_one_cleanup(next_step=self._run_one_update)
                return
            err = result.stderr.strip() or f"退出码 {result.exit_code}"
            row.status_text = "拉取失败"
            self._update_row_cells(idx)
            self.log_pane.log_error(f"[{row.name}] 拉取失败：{err}")
            self._run_next_in_queue()
            return

        self.log_pane.stop_transfer_monitor("拉取完成，正在刷新工作副本状态…")
        args = build_status_args(wc_root, show_updates=False)
        self.runner.run(self.svn_exe, args, self._on_one_post_status, stream_output=False, timeout_ms=120000)

    def _on_one_post_status(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        wc_root = row.detection.root_path or row.path
        if result.ok:
            try:
                summary = parse_svn_status_xml(result.stdout, wc_root)
                if summary.conflicts:
                    row.conflicts = [ConflictItem(row.name, wc_root, e) for e in summary.conflicts]
                    row.status_text = f"存在冲突（{len(row.conflicts)}）"
                    self.log_pane.log_warning(f"[{row.name}] 拉取完成，发现 {len(row.conflicts)} 个冲突！")
                elif summary.has_local_changes:
                    row.status_text = f"已拉取（本地仍有 {len(summary.committable)} 项改动）"
                    self.log_pane.log_info(f"[{row.name}] 拉取完成，无冲突。")
                else:
                    row.status_text = "已同步（干净）"
                    self.log_pane.log_info(f"[{row.name}] 已同步且本地干净。")
            except ET.ParseError:
                row.status_text = "已拉取"
        else:
            row.status_text = "已拉取"
        self._update_row_cells(idx)
        self._run_next_in_queue()

    def _finish_batch_task(self) -> None:
        kind = self._task_kind
        self._task_kind = ""
        self.log_pane.stop_transfer_monitor("批量操作已完成")
        self._set_busy(False)
        if kind == "probe_ignores":
            self.state_label.setText("探测完成，请勾选插件后执行操作。")
            return
        conflicts = self._all_conflicts()
        if kind == "check" and conflicts:
            self.state_label.setText(f"批量检查完成，共发现 {len(conflicts)} 个冲突文件需要解决。")
            self.log_pane.log_warning(f"========== 批量检查完成，发现 {len(conflicts)} 个冲突 ==========")
            self.open_batch_conflicts()
        else:
            self.state_label.setText("批量操作已完成。")
            self.log_pane.log_info("========== 批量操作已完成 ==========")

    def cancel_current_task(self) -> None:
        self._queue.clear()
        self._task_kind = ""
        self.runner.cancel()
        self.log_pane.stop_transfer_monitor("任务已取消")
        self._set_busy(False)
        self.state_label.setText("已取消批量任务。")
        self.log_pane.log_warning("已取消当前批量任务。")

    def open_batch_conflicts(self) -> None:
        conflicts = self._all_conflicts()
        if not conflicts:
            QMessageBox.information(self, "提示", "当前没有需要解决的冲突。")
            return
        if not self._ensure_svn_ready():
            return
        dialog = ConflictResolveDialog(
            self.svn_exe,
            conflicts,
            show_repo_column=True,
            log_callback=lambda text, lvl="LOG": self.log_pane.append_log(text, lvl),
            parent=self,
        )
        dialog.exec()

    def open_current_detail_panel(self) -> None:
        row_idx = self.table.currentRow()
        if not (0 <= row_idx < len(self.rows)):
            QMessageBox.information(self, "提示", "请先在表格中选中一个插件。")
            return
        self._open_detail_for_row(row_idx)

    def _open_detail_for_row(self, row_idx: int) -> None:
        if not (0 <= row_idx < len(self.rows)):
            return
        row = self.rows[row_idx]
        self.open_single_panel(row.path, row.name, allow_parent_search=False, parent=self)

    def shutdown(self) -> None:
        self.closing = True
        self._queue.clear()
        self.log_pane.stop_transfer_monitor("窗口已关闭")
        self.runner.shutdown()

    def done(self, result: int) -> None:
        self.shutdown()
        super().done(result)
