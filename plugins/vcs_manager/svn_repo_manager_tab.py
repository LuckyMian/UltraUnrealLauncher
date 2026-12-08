"""SVN 全局仓库管理选项卡：多配置 JSON 管理、一键检查本地提交与远端更新、单仓独立管理。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4
import xml.etree.ElementTree as ET

from PySide6.QtCore import QPoint, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from launcher.plugin_api import PluginContext

from .commit_dialog import CommitConfirmDialog
from .conflict_dialog import ConflictItem, ConflictResolveDialog
from .detector import RepoDetectionResult, detect_repo
from .git_client import (
    GitStatusSummary,
    build_git_fetch_args,
    build_git_pull_args,
    build_git_status_args,
    parse_git_status_porcelain_v2,
)
from .ignore_rules import (
    build_git_ignore_bat_command,
    build_ignore_bat_command,
    parse_git_ignore_rules,
    parse_ignore_rules,
    resolve_git_ignore_bat_path,
    resolve_ignore_bat_path,
)
from .repo_store import (
    SvnRepoStore,
    export_profile_file,
    import_profile_file,
    normalize_repo_path,
    repo_path_key,
    scan_vcs_subdirectories,
)
from .runner import CommandResult, CommandRunner
from .svn_client import (
    SvnStatusSummary,
    build_cleanup_args,
    build_propget_args,
    build_status_args,
    build_update_args,
    ensure_svn_tmp_dir,
    needs_cleanup_from_error,
    parse_svn_status_xml,
    prepare_add_command,
    prepare_commit_command,
)


@dataclass
class ManagedRepoRow:
    name: str
    path: str
    enabled: bool = True
    pull_only: bool = False
    note: str = ""
    detection: RepoDetectionResult | None = None
    overview_text: str = "待检查"
    local_text: str = "—"
    remote_text: str = "—"
    ignore_text: str = "—"
    local_count: int = 0
    ahead_count: int = 0
    remote_count: int = 0
    conflict_count: int = 0
    conflicts: list[ConflictItem] = field(default_factory=list)
    vcs_type: str = "none"


class ScanSubdirsDialog(QDialog):
    """扫描父目录下含 .svn 的子目录供用户勾选批量添加。"""

    def __init__(
        self,
        parent_dir: str,
        candidates: list[dict],
        existing_keys: set[str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.candidates = list(candidates)
        self.existing_keys = set(existing_keys)
        self.selected_entries: list[dict] = []

        self.setWindowTitle("扫描并添加 SVN 仓库")
        self.resize(860, 500)

        layout = QVBoxLayout(self)
        info = QLabel(f"在目录「{parent_dir}」中共发现 {len(self.candidates)} 个 SVN 仓库，勾选要加入当前配置的项：")
        info.setWordWrap(True)
        layout.addWidget(info)

        sel_bar = QHBoxLayout()
        btn_all = QPushButton("全选未添加项")
        btn_none = QPushButton("取消全选")
        sel_bar.addWidget(btn_all)
        sel_bar.addWidget(btn_none)
        sel_bar.addStretch()
        layout.addLayout(sel_bar)

        self.table = QTableWidget(len(self.candidates), 5)
        self.table.setHorizontalHeaderLabels(["\u9009\u62e9", "\u4ed3\u5e93\u540d\u79f0", "\u7c7b\u578b", "\u72b6\u6001", "\u672c\u5730\u76ee\u5f55"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        for col, width in enumerate((56, 180, 70, 100, 420)):
            self.table.setColumnWidth(col, width)

        for idx, item in enumerate(self.candidates):
            key = repo_path_key(item["path"])
            exists = key in self.existing_keys
            chk = QTableWidgetItem()
            if exists:
                chk.setFlags(Qt.ItemFlag.ItemIsSelectable)
                chk.setCheckState(Qt.CheckState.Unchecked)
            else:
                chk.setFlags(
                    Qt.ItemFlag.ItemIsUserCheckable
                    | Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                )
                chk.setCheckState(Qt.CheckState.Checked)
            self.table.setItem(idx, 0, chk)

            name_item = QTableWidgetItem(item["name"])
            state_item = QTableWidgetItem("已在列表中" if exists else "可添加")
            path_item = QTableWidgetItem(item["path"])
            path_item.setToolTip(item["path"])
            self.table.setItem(idx, 1, name_item)
            self.table.setItem(idx, 2, state_item)
            self.table.setItem(idx, 3, path_item)

        layout.addWidget(self.table, 1)

        bottom = QHBoxLayout()
        bottom.addStretch()
        ok_btn = QPushButton("添加选中仓库")
        cancel_btn = QPushButton("取消")
        bottom.addWidget(ok_btn)
        bottom.addWidget(cancel_btn)
        layout.addLayout(bottom)

        btn_all.clicked.connect(lambda: self._set_all(True))
        btn_none.clicked.connect(lambda: self._set_all(False))
        ok_btn.clicked.connect(self._accept_selected)
        cancel_btn.clicked.connect(self.reject)

    def _set_all(self, checked: bool) -> None:
        for idx, item in enumerate(self.candidates):
            if repo_path_key(item["path"]) in self.existing_keys:
                continue
            cell = self.table.item(idx, 0)
            if cell is not None:
                cell.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def _accept_selected(self) -> None:
        self.selected_entries = []
        for idx, item in enumerate(self.candidates):
            cell = self.table.item(idx, 0)
            if cell is not None and cell.checkState() == Qt.CheckState.Checked:
                self.selected_entries.append(dict(item))
        self.accept()


class SvnRepoManagerTab(QWidget):
    """「版本控制」插件的「SVN 仓库管理」选项卡。"""

    def __init__(
        self,
        context: PluginContext,
        service,
        store: SvnRepoStore | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self.service = service
        self.store = store or SvnRepoStore()
        self.closing = False

        self._profile_id = ""
        self._dirty = False
        self._rendering_table = False
        self.rows: list[ManagedRepoRow] = []

        self.svn_exe = ""
        self.git_exe = ""
        self.runner = CommandRunner(self)
        self.runner.output_line.connect(self._on_runner_output)

        # 批量队列状态
        self._task_kind = ""  # "check_status" | "sync" | "cleanup" | "init_ignore"
        self._queue: list[int] = []
        self._queue_total = 0
        self._queue_done = 0
        self._current_row_index = -1
        self._current_summary: SvnStatusSummary | None = None
        self._current_retry_cleanup = False
        self._skip_all_commits = False
        self._ignore_mode = "fix"
        self._bat_path: Path | None = None
        self._git_bat_path: Path | None = None
        self._global_ign_buf = ""
        self._manual_attention_repos: list[tuple[str, str]] = []
        self._notify_manual_attention = True

        self._build_ui()
        self._load_initial_profile()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        desc = QLabel(
            "集中管理需要全局跟踪的 SVN / Git 仓库（例如放置在 UE 引擎里的插件或公共库）。"
            "支持一键检查本地不干净/未推送/冲突/远端新版本、一键拉取远端，或双击单行打开独立管理面板；配置支持多套切换与 JSON 另存为，重启自动恢复上次关闭的配置。"
        )
        desc.setObjectName("description")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        # 顶部配置管理栏（类 OSS 预设条）
        profile_bar = QHBoxLayout()
        profile_bar.addWidget(QLabel("配置文件："))
        self.profile_combo = QComboBox()
        self.profile_combo.setMinimumWidth(200)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_combo_changed)
        profile_bar.addWidget(self.profile_combo, 1)

        profile_bar.addWidget(QLabel("配置名称："))
        self.profile_name_edit = QLineEdit()
        self.profile_name_edit.setPlaceholderText("输入配置名称，例如：UE5.7 引擎插件")
        self.profile_name_edit.setMinimumWidth(180)
        self.profile_name_edit.textEdited.connect(self._on_profile_name_edited)
        profile_bar.addWidget(self.profile_name_edit, 1)

        self.new_profile_btn = QPushButton("新建配置")
        self.save_profile_btn = QPushButton("保存配置")
        self.export_profile_btn = QPushButton("另存为 JSON…")
        self.import_profile_btn = QPushButton("从 JSON 读取…")
        self.delete_profile_btn = QPushButton("删除配置")
        self._profile_buttons = [
            self.new_profile_btn,
            self.save_profile_btn,
            self.export_profile_btn,
            self.import_profile_btn,
            self.delete_profile_btn,
        ]
        for btn in self._profile_buttons:
            profile_bar.addWidget(btn)
        layout.addLayout(profile_bar)

        # 仓库目录管理栏
        dir_bar = QHBoxLayout()
        self.add_dir_btn = QPushButton("添加目录…")
        self.scan_dir_btn = QPushButton("扫描子目录添加…")
        self.remove_dir_btn = QPushButton("移除选中")
        self.edit_dir_btn = QPushButton("编辑名称/备注…")
        self.select_all_btn = QPushButton("全选")
        self.select_none_btn = QPushButton("取消全选")
        self._dir_buttons = [
            self.add_dir_btn,
            self.scan_dir_btn,
            self.remove_dir_btn,
            self.edit_dir_btn,
            self.select_all_btn,
            self.select_none_btn,
        ]
        for btn in self._dir_buttons:
            dir_bar.addWidget(btn)
        dir_bar.addStretch()
        layout.addLayout(dir_bar)

        # 仓库列表表格（严格 Interactive 列宽）
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            ["选择", "仓库名称", "类型", "状态概览", "本地改动", "远端更新", "过滤规则", "本地目录"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(48)
        header.setToolTip("拖动列边界调整列宽，双击列边界按内容适配。")
        for col, width in enumerate((52, 170, 70, 220, 110, 110, 120, 320)):
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table, 1)

        # 批量操作栏
        op_bar = QHBoxLayout()
        self.check_status_btn = QPushButton("一键检查状态")
        self.sync_btn = QPushButton("一键同步选中（拉取远端）")
        self.open_panel_btn = QPushButton("管理选中仓库…")
        self.init_ignore_btn = QPushButton("初始化过滤规则")
        self.resolve_btn = QPushButton("解决冲突…")
        self.resolve_btn.setEnabled(False)
        self.cancel_btn = QPushButton("取消任务")
        self.cancel_btn.setEnabled(False)
        self._op_buttons = [
            self.check_status_btn,
            self.sync_btn,
            self.open_panel_btn,
            self.init_ignore_btn,
        ]
        for btn in (*self._op_buttons, self.resolve_btn, self.cancel_btn):
            op_bar.addWidget(btn)
        op_bar.addStretch()
        layout.addLayout(op_bar)

        # 底部状态提示
        self.status_label = QLabel("就绪。")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        # 信号绑定
        self.new_profile_btn.clicked.connect(self.new_profile)
        self.save_profile_btn.clicked.connect(self.save_profile)
        self.export_profile_btn.clicked.connect(self.export_profile)
        self.import_profile_btn.clicked.connect(self.import_profile)
        self.delete_profile_btn.clicked.connect(self.delete_profile)

        self.add_dir_btn.clicked.connect(self.add_directory)
        self.scan_dir_btn.clicked.connect(self.scan_and_add_directories)
        self.remove_dir_btn.clicked.connect(self.remove_selected_directory)
        self.edit_dir_btn.clicked.connect(self.edit_selected_directory)
        self.select_all_btn.clicked.connect(lambda: self._set_selection("all"))
        self.select_none_btn.clicked.connect(lambda: self._set_selection("none"))

        self.check_status_btn.clicked.connect(self.start_check_status)
        self.sync_btn.clicked.connect(self.start_batch_sync)
        self.open_panel_btn.clicked.connect(self.open_selected_repo_panel)
        self.init_ignore_btn.clicked.connect(self.start_batch_init_ignore)
        self.resolve_btn.clicked.connect(self.open_batch_conflicts)
        self.cancel_btn.clicked.connect(self.cancel_current_task)

        self.table.itemChanged.connect(self._on_table_item_changed)
        self.table.cellDoubleClicked.connect(self._on_table_double_clicked)
        self.table.customContextMenuRequested.connect(self._show_context_menu)

    # ---------------- 日志与状态辅助 ----------------

    def _log(self, text: str, level: str = "LOG") -> None:
        if hasattr(self.context, "append_log"):
            self.context.append_log(text, level, "VCS")

    def _set_status(self, text: str) -> None:
        self.status_label.setText(text)
        if hasattr(self.context, "show_status"):
            self.context.show_status(text)

    def _on_runner_output(self, text: str, level: str) -> None:
        self._log(text, level)

    def _set_busy(self, busy: bool) -> None:
        self.profile_combo.setEnabled(not busy)
        self.profile_name_edit.setEnabled(not busy)
        for btn in (*self._profile_buttons, *self._dir_buttons, *self._op_buttons):
            btn.setEnabled(not busy)
        self.resolve_btn.setEnabled((not busy) and bool(self._all_conflicts()))
        self.cancel_btn.setEnabled(busy)

    def _all_conflicts(self) -> list[ConflictItem]:
        items: list[ConflictItem] = []
        for row in self.rows:
            items.extend(row.conflicts)
        return items

    # ---------------- 多配置管理（记住上次关闭的配置） ----------------

    def _load_initial_profile(self) -> None:
        if self.store.storage_error:
            self._refresh_profile_combo(selected_id="")
            self._set_status(
                f"警告：配置文件损坏（{self.store.storage_error_message}），原文件已保留未覆盖：{self.store.storage}"
            )
            return
        initial_id = self.store.resolve_initial_profile_id()
        self._refresh_profile_combo(selected_id=initial_id, persist_selection=False)

    def _refresh_profile_combo(self, selected_id: str = "", *, persist_selection: bool = False) -> None:
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        self.profile_combo.addItem("（未保存配置）", "")
        for profile in self.store.profiles:
            self.profile_combo.addItem(profile["name"], profile["id"])
        target_index = self.profile_combo.findData(selected_id) if selected_id else 0
        if target_index < 0:
            target_index = 0
        self.profile_combo.setCurrentIndex(target_index)
        self.profile_combo.blockSignals(False)
        self._apply_profile_index(target_index, persist_selection=persist_selection)

    def _on_profile_combo_changed(self, index: int) -> None:
        self._apply_profile_index(index, persist_selection=True)

    def _apply_profile_index(self, index: int, *, persist_selection: bool) -> None:
        selected_id = str(self.profile_combo.itemData(index) or "")
        profile = self.store.get_profile(selected_id) if selected_id else None
        if profile is None:
            self._profile_id = ""
            self._dirty = False
            self.profile_name_edit.setText("")
            self._load_rows_from_entries([])
            self._set_status("当前为未保存配置，可添加 SVN 仓库目录后点击「保存配置」。")
            return

        self._profile_id = profile["id"]
        self._dirty = False
        self.profile_name_edit.setText(profile["name"])
        self._load_rows_from_entries(profile.get("repos", []))
        if persist_selection and not self.store.storage_error:
            try:
                self.store.set_last_profile(self._profile_id)
            except (OSError, ValueError) as exc:
                self._set_status(f"记录当前配置失败：{exc}")
                return
        self._set_status(f"已加载配置「{profile['name']}」（共 {len(self.rows)} 个仓库）。")

    def _on_profile_name_edited(self, _text: str) -> None:
        self._dirty = True

    def _serialize_current_repos(self) -> list[dict]:
        return [
            {
                "name": row.name,
                "path": row.path,
                "enabled": row.enabled,
                "pull_only": row.pull_only,
                "note": row.note,
            }
            for row in self.rows
        ]

    def _current_profile_payload(self) -> dict:
        name = self.profile_name_edit.text().strip() or "未命名配置"
        return {
            "id": self._profile_id or uuid4().hex,
            "name": name,
            "repos": self._serialize_current_repos(),
        }

    def _auto_persist_if_saved_profile(self) -> None:
        """若当前正在编辑已保存配置，目录变更自动落盘，减少遗忘保存。"""
        if not self._profile_id or self.store.storage_error:
            self._dirty = True
            return
        try:
            saved = self.store.upsert_profile(self._current_profile_payload(), set_last=True)
            self._dirty = False
            # 同步更新下拉框显示名称（不触发重刷）
            idx = self.profile_combo.findData(saved["id"])
            if idx >= 0 and self.profile_combo.itemText(idx) != saved["name"]:
                self.profile_combo.blockSignals(True)
                self.profile_combo.setItemText(idx, saved["name"])
                self.profile_combo.blockSignals(False)
        except (OSError, ValueError) as exc:
            self._set_status(f"自动保存配置失败：{exc}")

    def new_profile(self) -> None:
        if self.runner.is_running():
            return
        self.profile_combo.blockSignals(True)
        self.profile_combo.setCurrentIndex(0)
        self.profile_combo.blockSignals(False)
        self._profile_id = ""
        self._dirty = False
        self.profile_name_edit.setText("")
        self.profile_name_edit.setFocus()
        self._load_rows_from_entries([])
        self._set_status("已新建空白配置，请填写配置名称并添加 SVN 仓库目录，完成后点击「保存配置」。")

    def save_profile(self) -> bool:
        if self.runner.is_running():
            return False
        name = self.profile_name_edit.text().strip()
        if not name:
            name = f"SVN 配置 {len(self.store.profiles) + 1}"
            self.profile_name_edit.setText(name)
        payload = self._current_profile_payload()
        payload["name"] = name
        try:
            saved = self.store.upsert_profile(payload, set_last=True)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "保存配置失败", str(exc))
            return False
        self._profile_id = saved["id"]
        self._dirty = False
        # 刷新下拉框但不重新清空当前已检测到的状态
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        self.profile_combo.addItem("（未保存配置）", "")
        for prof in self.store.profiles:
            self.profile_combo.addItem(prof["name"], prof["id"])
        idx = self.profile_combo.findData(saved["id"])
        self.profile_combo.setCurrentIndex(max(idx, 0))
        self.profile_combo.blockSignals(False)
        self._set_status(f"已保存配置「{saved['name']}」并设为下次默认配置。")
        return True

    def export_profile(self) -> None:
        if self.runner.is_running():
            return
        name = self.profile_name_edit.text().strip() or "svn_repos"
        safe_name = "".join(ch if ch not in r'\/:*?"<>|' else "_" for ch in name)
        default_file = f"{safe_name}.svn_repos.json"
        filename, _ = QFileDialog.getSaveFileName(self, "另存为 SVN 仓库配置 JSON", default_file, "JSON (*.json)")
        if not filename:
            return
        try:
            export_profile_file(filename, self._current_profile_payload())
            self._set_status(f"配置已另存为：{filename}")
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "另存为失败", str(exc))

    def import_profile(self) -> None:
        if self.runner.is_running():
            return
        filename, _ = QFileDialog.getOpenFileName(self, "从 JSON 读取 SVN 仓库配置", "", "JSON (*.json)")
        if not filename:
            return
        self.import_profile_from_path(filename)

    def import_profile_from_path(self, filename: str | Path) -> bool:
        """从指定 JSON 文件导入配置并持久化为当前默认配置。"""
        try:
            imported = import_profile_file(filename)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "读取配置失败", str(exc))
            return False

        # 若已存在同名配置则复用其 ID 覆盖，否则生成新配置并设为当前默认配置
        existing = next((p for p in self.store.profiles if p["name"] == imported["name"]), None)
        payload = {
            "id": existing["id"] if existing else uuid4().hex,
            "name": imported["name"],
            "repos": imported["repos"],
        }
        try:
            saved = self.store.upsert_profile(payload, set_last=True)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "保存导入的配置失败", str(exc))
            return False

        self._refresh_profile_combo(selected_id=saved["id"], persist_selection=False)
        self._set_status(
            f"已从 JSON 读取配置「{saved['name']}」（{len(saved['repos'])} 个仓库），并设为下次默认配置。"
        )
        return True

    def delete_profile(self) -> None:
        if self.runner.is_running() or not self._profile_id:
            return
        current = self.store.get_profile(self._profile_id)
        if current is None:
            return
        reply = QMessageBox.question(
            self,
            "删除配置",
            f"确定要删除配置「{current['name']}」吗？\n（仅删除启动器内的配置记录，不会删除磁盘上的仓库文件）",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            next_id = self.store.delete_profile(self._profile_id)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "删除失败", str(exc))
            return
        self._refresh_profile_combo(selected_id=next_id, persist_selection=False)
        self._set_status(f"已删除配置「{current['name']}」。")

    # ---------------- 表格构建与目录增删改 ----------------

    def _build_row(self, entry: dict) -> ManagedRepoRow:
        norm_path = normalize_repo_path(entry.get("path", ""))
        name = str(entry.get("name") or "").strip() or Path(norm_path).name or norm_path
        enabled = bool(entry.get("enabled", True))
        pull_only = bool(entry.get("pull_only", False))
        note = str(entry.get("note") or "").strip()
        if not Path(norm_path).is_dir():
            det = RepoDetectionResult(vcs_type="none", target_path=norm_path, detail="目录不存在")
            overview = "目录不存在"
        else:
            det = detect_repo(norm_path, allow_parent_search=False)
            if det.vcs_type == "svn":
                overview = "[仅拉取] 待检查" if pull_only else "待检查"
            elif det.vcs_type == "git":
                overview = "\u5f85\u68c0\u67e5"
            else:
                overview = "\u975e\u4ed3\u5e93\u76ee\u5f55"
        return ManagedRepoRow(
            name=name,
            path=norm_path,
            enabled=enabled,
            pull_only=pull_only,
            note=note,
            detection=det,
            overview_text=overview,
            vcs_type=det.vcs_type,
        )

    def _load_rows_from_entries(self, entries: list[dict]) -> None:
        self.rows = [self._build_row(entry) for entry in entries]
        self._render_table()

    def _render_table(self) -> None:
        self._rendering_table = True
        try:
            self.table.setRowCount(len(self.rows))
            for idx, row in enumerate(self.rows):
                chk = QTableWidgetItem()
                chk.setFlags(
                    Qt.ItemFlag.ItemIsUserCheckable
                    | Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                )
                chk.setCheckState(Qt.CheckState.Checked if row.enabled else Qt.CheckState.Unchecked)
                self.table.setItem(idx, 0, chk)
                self._fill_row_cells(idx)
        finally:
            self._rendering_table = False
        self.resolve_btn.setEnabled((not self.runner.is_running()) and bool(self._all_conflicts()))

    def _fill_row_cells(self, idx: int) -> None:
        if not (0 <= idx < len(self.rows)):
            return
        row = self.rows[idx]
        name_display = f"{row.name} ({row.note})" if row.note else row.name
        if row.vcs_type == "svn":
            type_display = "SVN · 仅拉取" if row.pull_only else "SVN"
        elif row.vcs_type == "git":
            type_display = "GIT"
        else:
            type_display = "\u65e0"
        values = (
            name_display,
            type_display,
            row.overview_text,
            row.local_text,
            row.remote_text,
            row.ignore_text,
            row.path,
        )
        for col, text in enumerate(values, start=1):
            item = self.table.item(idx, col)
            if item is None:
                item = QTableWidgetItem(text)
                self.table.setItem(idx, col, item)
            else:
                item.setText(text)
            if col == 7:
                item.setToolTip(row.path)
            elif col == 2 and row.vcs_type == "svn" and row.pull_only:
                item.setToolTip("SVN 仓库（仅拉取不提交：跳过提交，仅拉取远端更新）")
            else:
                item.setToolTip(text)

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if self._rendering_table or item.column() != 0:
            return
        idx = item.row()
        if 0 <= idx < len(self.rows):
            self.rows[idx].enabled = item.checkState() == Qt.CheckState.Checked
            self._auto_persist_if_saved_profile()

    def _existing_keys(self) -> set[str]:
        return {repo_path_key(r.path) for r in self.rows}

    def add_directory(self) -> None:
        if self.runner.is_running():
            return
        selected = QFileDialog.getExistingDirectory(self, "选择要管理的 SVN 仓库目录")
        if not selected:
            return
        self.add_directory_path(selected)

    def add_directory_path(self, directory: str | Path, *, interactive: bool = True) -> bool:
        norm = normalize_repo_path(directory)
        if not norm:
            return False
        det_exact = detect_repo(norm, allow_parent_search=False)
        if det_exact.vcs_type == "none" and interactive:
            det_parent = detect_repo(norm, allow_parent_search=True)
            if det_parent.vcs_type in {"svn", "git"} and det_parent.root_path:
                reply = QMessageBox.question(
                    self,
                    "检测到上级 SVN 仓库",
                    f"所选目录本身不含 .svn，但位于 SVN 仓库根目录内：\n{det_parent.root_path}\n\n"
                    f"是否改用该 SVN 仓库根目录？（选“否”将按原路径添加）",
                    QMessageBox.StandardButton.Yes
                    | QMessageBox.StandardButton.No
                    | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Yes,
                )
                if reply == QMessageBox.StandardButton.Cancel:
                    return False
                if reply == QMessageBox.StandardButton.Yes:
                    norm = normalize_repo_path(det_parent.root_path)

        key = repo_path_key(norm)
        if key in self._existing_keys():
            self._set_status(f"目录已在当前配置列表中：{norm}")
            return False

        row = self._build_row({"name": Path(norm).name or norm, "path": norm, "enabled": True, "note": ""})
        self.rows.append(row)
        self._render_table()
        self._auto_persist_if_saved_profile()
        self._set_status(f"已添加仓库：{row.name}（{row.path}）")
        return True

    def scan_and_add_directories(self) -> None:
        if self.runner.is_running():
            return
        parent_dir = QFileDialog.getExistingDirectory(self, "选择要扫描的父目录（如 UE 引擎 Plugins 目录）")
        if not parent_dir:
            return
        found = scan_vcs_subdirectories(parent_dir, max_depth=2)
        if not found:
            QMessageBox.information(
                self,
                "未发现 SVN 仓库",
                f"在目录「{parent_dir}」及其 2 层子目录中未发现任何含 .svn 的仓库。",
            )
            return
        dialog = ScanSubdirsDialog(parent_dir, found, self._existing_keys(), parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.selected_entries:
            return
        added = 0
        existing = self._existing_keys()
        for entry in dialog.selected_entries:
            key = repo_path_key(entry["path"])
            if key in existing:
                continue
            existing.add(key)
            self.rows.append(self._build_row(entry))
            added += 1
        if added:
            self._render_table()
            self._auto_persist_if_saved_profile()
            self._set_status(f"已批量添加 {added} 个 SVN 仓库。")

    def remove_selected_directory(self) -> None:
        if self.runner.is_running():
            return
        idx = self.table.currentRow()
        if not (0 <= idx < len(self.rows)):
            QMessageBox.information(self, "提示", "请先在表格中选中要移除的仓库行。")
            return
        removed = self.rows.pop(idx)
        self._render_table()
        self._auto_persist_if_saved_profile()
        self._set_status(f"已从列表移除：{removed.name}")

    def edit_selected_directory(self) -> None:
        if self.runner.is_running():
            return
        idx = self.table.currentRow()
        if not (0 <= idx < len(self.rows)):
            QMessageBox.information(self, "提示", "请先在表格中选中要编辑的仓库行。")
            return
        self._edit_row(idx)

    def _edit_row(self, idx: int) -> None:
        row = self.rows[idx]
        dlg = QDialog(self)
        dlg.setWindowTitle("编辑仓库信息")
        dlg.resize(460, 160)
        form = QFormLayout(dlg)
        name_edit = QLineEdit(row.name)
        note_edit = QLineEdit(row.note)
        note_edit.setPlaceholderText("可选备注，例如：引擎共享插件")
        form.addRow("显示名称：", name_edit)
        form.addRow("备注：", note_edit)
        btns = QHBoxLayout()
        btns.addStretch()
        ok_btn = QPushButton("确定")
        cancel_btn = QPushButton("取消")
        btns.addWidget(ok_btn)
        btns.addWidget(cancel_btn)
        form.addRow(btns)
        ok_btn.clicked.connect(dlg.accept)
        cancel_btn.clicked.connect(dlg.reject)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        new_name = name_edit.text().strip() or Path(row.path).name or row.path
        row.name = new_name
        row.note = note_edit.text().strip()
        self._fill_row_cells(idx)
        self._auto_persist_if_saved_profile()
        self._set_status(f"已更新仓库信息：{row.name}")

    def _set_selection(self, mode: str) -> None:
        self._rendering_table = True
        try:
            for idx, row in enumerate(self.rows):
                if mode == "all":
                    checked = True
                elif mode == "svn":
                    checked = bool(row.detection and row.detection.vcs_type == "svn")
                else:
                    checked = False
                row.enabled = checked
                item = self.table.item(idx, 0)
                if item is not None:
                    item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        finally:
            self._rendering_table = False
        self._auto_persist_if_saved_profile()

    def _checked_indices(self) -> list[int]:
        indices: list[int] = []
        for idx in range(len(self.rows)):
            item = self.table.item(idx, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                indices.append(idx)
        return indices

    def _ensure_svn_ready(self, indices: list[int]) -> bool:
        tortoise_hint = any(
            bool(self.rows[i].detection and self.rows[i].detection.tortoise_without_cli)
            for i in indices
        )
        exe = self.service.ensure_svn_cli(tortoise_without_cli=tortoise_hint, parent=self)
        if not exe:
            return False
        self.svn_exe = exe
        return True

    def _ensure_git_ready(self) -> bool:
        exe = self.service.ensure_git_cli(parent=self)
        if not exe:
            return False
        self.git_exe = exe
        return True

    # ---------------- 右键菜单与单仓管理 ----------------

    def create_context_menu(self, pos: QPoint) -> QMenu | None:
        idx = self.table.indexAt(pos).row()
        if not (0 <= idx < len(self.rows)):
            return None
        self.table.selectRow(idx)
        row = self.rows[idx]
        idle = not self.runner.is_running()
        vcs_type = row.detection.vcs_type if row.detection else "none"
        is_svn = vcs_type == "svn"
        is_vcs = vcs_type in {"svn", "git"}

        menu = QMenu(self)
        act_open = menu.addAction("管理此仓库（打开独立面板）…")
        act_open.setEnabled(idle)
        act_open.triggered.connect(lambda: self._open_detail_for_row(idx))

        act_check = menu.addAction("仅检查此仓库状态")
        act_check.setEnabled(idle and is_vcs)
        act_check.triggered.connect(lambda: self.start_check_status(indices=[idx]))

        act_sync = menu.addAction("同步此仓库（拉取远端）")
        act_sync.setEnabled(idle and is_vcs)
        act_sync.triggered.connect(lambda: self.start_batch_sync(indices=[idx]))

        if is_svn:
            act_pull_only = menu.addAction("仅拉取不提交")
            act_pull_only.setCheckable(True)
            act_pull_only.setChecked(row.pull_only)
            act_pull_only.setEnabled(idle)
            act_pull_only.triggered.connect(lambda checked, i=idx: self._set_row_pull_only(i, checked))

            act_cleanup = menu.addAction("清理此仓库（Cleanup）")
            act_cleanup.setEnabled(idle)
            act_cleanup.triggered.connect(lambda: self.start_batch_cleanup(indices=[idx]))

        act_ignore = menu.addAction("初始化此仓库过滤规则…")
        act_ignore.setEnabled(idle and is_vcs)
        act_ignore.triggered.connect(lambda: self.start_batch_init_ignore(indices=[idx]))

        menu.addSeparator()
        act_folder = menu.addAction("打开所在文件夹")
        act_folder.setEnabled(Path(row.path).is_dir())
        act_folder.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(row.path)))

        act_edit = menu.addAction("编辑名称 / 备注…")
        act_edit.setEnabled(idle)
        act_edit.triggered.connect(lambda: self._edit_row(idx))

        act_remove = menu.addAction("从列表移除")
        act_remove.setEnabled(idle)
        act_remove.triggered.connect(self.remove_selected_directory)
        return menu

    def _show_context_menu(self, pos: QPoint) -> None:
        menu = self.create_context_menu(pos)
        if menu is not None:
            menu.exec(self.table.viewport().mapToGlobal(pos))

    def _on_table_double_clicked(self, row_idx: int, col: int) -> None:
        if col == 0:
            return
        self._open_detail_for_row(row_idx)

    def open_selected_repo_panel(self) -> None:
        idx = self.table.currentRow()
        if not (0 <= idx < len(self.rows)):
            QMessageBox.information(self, "提示", "请先在表格中选中一个仓库。")
            return
        self._open_detail_for_row(idx)

    def _set_row_pull_only(self, idx: int, pull_only: bool) -> None:
        if self.runner.is_running() or not (0 <= idx < len(self.rows)):
            return
        row = self.rows[idx]
        if row.vcs_type != "svn":
            return
        row.pull_only = bool(pull_only)
        if row.local_count > 0:
            row.local_text = f"{row.local_count} 项改动（不提交）" if row.pull_only else f"{row.local_count} 项待提交"
        overview = row.overview_text.removeprefix("[仅拉取] ").strip()
        if row.pull_only:
            overview = overview.replace("项待提交", "项改动(不提交)")
            row.overview_text = f"[仅拉取] {overview}" if overview else "[仅拉取] 待检查"
        else:
            overview = overview.replace("项改动(不提交)", "项待提交")
            row.overview_text = overview or "待检查"
        self._fill_row_cells(idx)
        self._auto_persist_if_saved_profile()
        if row.pull_only:
            self._set_status(f"已将「{row.name}」设为「仅拉取不提交」（跳过提交，仅拉取远端更新）。")
        else:
            self._set_status(f"已取消「{row.name}」的「仅拉取不提交」状态。")

    def _open_detail_for_row(self, row_idx: int) -> None:
        if not (0 <= row_idx < len(self.rows)):
            return
        row = self.rows[row_idx]
        self.service.open_repo_checker(
            row.path,
            row.name,
            allow_parent_search=False,
            pull_only=(row.pull_only if row.vcs_type == "svn" else False),
            parent=self,
        )

    # ---------------- 批量任务入口 ----------------

    def _reprobe_indices(self, indices: list[int]) -> None:
        for idx in indices:
            row = self.rows[idx]
            if not Path(row.path).is_dir():
                row.detection = RepoDetectionResult(vcs_type="none", target_path=row.path, detail="目录不存在")
                row.vcs_type = "none"
                row.overview_text = "目录不存在"
                row.local_text = "—"
                row.remote_text = "—"
            else:
                row.detection = detect_repo(row.path, allow_parent_search=False)
                row.vcs_type = row.detection.vcs_type
            self._fill_row_cells(idx)

    def start_check_status(self, *, indices: list[int] | None = None) -> None:
        """只读一键检查（SVN + Git 混管）：检查本地不干净、冲突、未推送提交与远端新版本。"""
        if self.closing or self.runner.is_running():
            return
        target = list(indices) if indices is not None else self._checked_indices()
        if not target:
            QMessageBox.information(self, "提示", "请先勾选至少一个仓库。")
            return
        self._reprobe_indices(target)
        svn_indices = [i for i in target if self.rows[i].detection and self.rows[i].detection.vcs_type == "svn"]
        git_indices = [i for i in target if self.rows[i].detection and self.rows[i].detection.vcs_type == "git"]
        if svn_indices and not self._ensure_svn_ready(svn_indices):
            return
        if git_indices and not self._ensure_git_ready():
            return
        for idx in target:
            self.rows[idx].conflicts = []
            self.rows[idx].local_count = 0
            self.rows[idx].ahead_count = 0
            self.rows[idx].remote_count = 0
            self.rows[idx].conflict_count = 0
        self._task_kind = "check_status"
        self._queue = list(target)
        self._queue_total = len(target)
        self._queue_done = 0
        self._set_busy(True)
        self._log(f"========== 开始一键检查 {len(target)} 个仓库状态（SVN {len(svn_indices)} / Git {len(git_indices)}） ==========")
        self._run_next_in_queue()

    def start_batch_sync(self, *, indices: list[int] | None = None) -> None:
        """一键同步选中（SVN + Git 混管）：拉取远端最新版本；遇冲突或受阻提示手动解决。"""
        if self.closing or self.runner.is_running():
            return
        target = list(indices) if indices is not None else self._checked_indices()
        if not target:
            QMessageBox.information(self, "提示", "请先勾选至少一个仓库。")
            return
        self._reprobe_indices(target)
        svn_indices = [i for i in target if self.rows[i].detection and self.rows[i].detection.vcs_type == "svn"]
        git_indices = [i for i in target if self.rows[i].detection and self.rows[i].detection.vcs_type == "git"]
        if svn_indices and not self._ensure_svn_ready(svn_indices):
            return
        if git_indices and not self._ensure_git_ready():
            return
        for idx in target:
            self.rows[idx].conflicts = []
            self.rows[idx].conflict_count = 0
        self._task_kind = "sync"
        self._queue = list(target)
        self._queue_total = len(target)
        self._queue_done = 0
        self._manual_attention_repos = []
        self._set_busy(True)
        self._log(f"========== 开始一键拉取 {len(target)} 个选中仓库（SVN {len(svn_indices)} / Git {len(git_indices)}） ==========")
        self._run_next_in_queue()

    def start_batch_cleanup(self, *, indices: list[int] | None = None) -> None:
        if self.closing or self.runner.is_running():
            return
        target = list(indices) if indices is not None else self._checked_indices()
        self._reprobe_indices(target)
        svn_indices = [i for i in target if self.rows[i].detection and self.rows[i].detection.vcs_type == "svn"]
        if not svn_indices:
            QMessageBox.information(self, "提示", "请先勾选至少一个有效的 SVN 仓库。")
            return
        if not self._ensure_svn_ready(svn_indices):
            return
        self._task_kind = "cleanup"
        self._queue = list(svn_indices)
        self._queue_total = len(svn_indices)
        self._queue_done = 0
        self._set_busy(True)
        self._log(f"========== 开始批量清理 {len(svn_indices)} 个 SVN 仓库 ==========")
        self._run_next_in_queue()

    def start_batch_init_ignore(self, *, indices: list[int] | None = None) -> None:
        if self.closing or self.runner.is_running():
            return
        target = list(indices) if indices is not None else self._checked_indices()
        self._reprobe_indices(target)
        vcs_indices = [i for i in target if self.rows[i].detection and self.rows[i].detection.vcs_type in {"svn", "git"}]
        svn_indices = [i for i in vcs_indices if self.rows[i].detection and self.rows[i].detection.vcs_type == "svn"]
        git_indices = [i for i in vcs_indices if self.rows[i].detection and self.rows[i].detection.vcs_type == "git"]
        if not vcs_indices:
            QMessageBox.information(self, "提示", "请先勾选至少一个有效的 SVN 或 Git 仓库。")
            return
        if svn_indices and not self._ensure_svn_ready(svn_indices):
            return
        if git_indices and not self._ensure_git_ready():
            return
        bat_path = resolve_ignore_bat_path(self.context.project_root) if svn_indices else None
        git_bat_path = resolve_git_ignore_bat_path(self.context.project_root) if git_indices else None
        if svn_indices and bat_path is None:
            QMessageBox.warning(self, "未找到脚本", "未找到项目根目录下的 ue_svn_ignore_v1.1.bat。")
            return
        if git_indices and git_bat_path is None:
            QMessageBox.warning(self, "未找到脚本", "未找到项目根目录下的 ue_git_ignore_v1.1.bat。")
            return

        box = QMessageBox(self)
        box.setWindowTitle("批量初始化过滤规则")
        box.setText(f"将为选中的 {len(vcs_indices)} 个仓库（SVN {len(svn_indices)} / Git {len(git_indices)}）依次初始化 UE 过滤规则。")
        box.setInformativeText(
            "• 完整初始化（/fix，推荐）：写入规则并将已入库缓存目录移出版本控制（本地文件保留）。\n"
            "• 仅写入忽略规则（/ignore）：只写规则，不移出任何已入库目标。"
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
        self._git_bat_path = git_bat_path
        self._task_kind = "init_ignore"
        self._queue = list(vcs_indices)
        self._queue_total = len(vcs_indices)
        self._queue_done = 0
        self._set_busy(True)
        self._log(f"========== 开始批量初始化 {len(vcs_indices)} 个仓库过滤规则 (/{self._ignore_mode}) ==========")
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
        self._queue_done += 1
        self._current_row_index = idx
        row = self.rows[idx]

        if not Path(row.path).is_dir():
            row.overview_text = "目录不存在（已跳过）"
            row.local_text = "—"
            row.remote_text = "—"
            self._fill_row_cells(idx)
            self._log(f"[{row.name}] 目录不存在，已跳过：{row.path}", "WARNING")
            self._run_next_in_queue()
            return

        det = row.detection
        if det is None or det.vcs_type == "none":
            row.overview_text = "非仓库目录（已跳过）"
            row.local_text = "—"
            row.remote_text = "—"
            self._fill_row_cells(idx)
            self._log(f"[{row.name}] 非仓库目录，已跳过。", "WARNING")
            self._run_next_in_queue()
            return

        wc_root = det.root_path or row.path
        progress_prefix = f"({self._queue_done}/{self._queue_total})"

        if det.vcs_type == "git":
            if self._task_kind == "init_ignore":
                assert self._git_bat_path is not None
                row.overview_text = "初始化过滤规则中…"
                self._fill_row_cells(idx)
                self._set_status(f"正在初始化 Git 过滤规则 {progress_prefix}：{row.name}…")
                program, args = build_git_ignore_bat_command(self._git_bat_path, wc_root, mode=self._ignore_mode)
                self.runner.run(
                    program,
                    args,
                    self._on_git_init_ignore_one_done,
                    working_dir=wc_root,
                    encoding="gbk",
                    timeout_ms=300000,
                    close_stdin_with_newline=True,
                )
                return
            if self._task_kind == "check_status":
                self._start_check_one_git(idx, wc_root, progress_prefix)
                return
            if self._task_kind == "sync":
                self._start_sync_one_git(idx, wc_root, progress_prefix)
                return
            self._run_next_in_queue()
            return

        if self._task_kind == "cleanup":
            row.overview_text = "清理中…"
            self._fill_row_cells(idx)
            self._set_status(f"正在清理 {progress_prefix}：{row.name}…")
            args = build_cleanup_args(wc_root)
            self.runner.run(self.svn_exe, args, self._on_cleanup_one_done, timeout_ms=180000)
            return

        if self._task_kind == "init_ignore":
            assert self._bat_path is not None
            row.overview_text = "初始化过滤规则中…"
            self._fill_row_cells(idx)
            self._set_status(f"正在初始化过滤规则 {progress_prefix}：{row.name}…")
            program, args = build_ignore_bat_command(self._bat_path, wc_root, mode=self._ignore_mode)
            self.runner.run(
                program,
                args,
                self._on_init_ignore_one_done,
                working_dir=wc_root,
                encoding="gbk",
                timeout_ms=300000,
                close_stdin_with_newline=True,
            )
            return

        if self._task_kind == "check_status":
            row.overview_text = "检查本地与远端状态…"
            self._fill_row_cells(idx)
            self._set_status(f"正在检查状态 {progress_prefix}：{row.name}…")
            args = build_status_args(wc_root, show_updates=True)
            self.runner.run(self.svn_exe, args, self._on_check_status_one_done, stream_output=False, timeout_ms=120000)
            return

        # self._task_kind == "sync"
        self._current_retry_cleanup = False
        self._start_sync_one(idx)

    # ---------------- 只读一键检查状态 ----------------

    def _apply_status_summary_to_row(self, idx: int, summary: SvnStatusSummary, wc_root: str) -> None:
        row = self.rows[idx]
        local_cnt = len(summary.committable)
        remote_cnt = len(summary.remote_updates)
        conflict_cnt = len(summary.conflicts)
        row.local_count = local_cnt
        row.ahead_count = 0
        row.remote_count = remote_cnt
        row.conflict_count = conflict_cnt
        row.conflicts = [ConflictItem(row.name, wc_root, e) for e in summary.conflicts]

        if row.pull_only:
            row.local_text = f"{local_cnt} 项改动（不提交）" if local_cnt else "干净"
        else:
            row.local_text = f"{local_cnt} 项待提交" if local_cnt else "干净"
        row.remote_text = f"{remote_cnt} 项待更新" if remote_cnt else "最新"

        parts: list[str] = []
        if summary.locked:
            parts.append("工作副本已锁定(需Cleanup)")
        if conflict_cnt:
            parts.append(f"存在冲突({conflict_cnt})")
        if local_cnt:
            parts.append(f"本地 {local_cnt} 项改动(不提交)" if row.pull_only else f"本地 {local_cnt} 项待提交")
        if remote_cnt:
            parts.append(f"远端 {remote_cnt} 项待更新")
        overview = " · ".join(parts) if parts else "已同步（干净）"
        row.overview_text = f"[仅拉取] {overview}" if row.pull_only else overview
        self._fill_row_cells(idx)

    def _apply_git_status_summary_to_row(self, idx: int, summary: GitStatusSummary, repo_root: str) -> None:
        row = self.rows[idx]
        local_cnt = len(summary.local_changes)
        ahead_cnt = max(0, int(summary.ahead))
        behind_cnt = max(0, int(summary.behind))
        conflict_cnt = len(summary.conflicts)
        row.local_count = local_cnt
        row.ahead_count = ahead_cnt
        row.remote_count = behind_cnt
        row.conflict_count = conflict_cnt
        row.conflicts = []

        local_parts: list[str] = []
        if local_cnt:
            local_parts.append(f"{local_cnt} 项未提交")
        if ahead_cnt:
            local_parts.append(f"↑{ahead_cnt} 待推送")
        row.local_text = " · ".join(local_parts) if local_parts else "干净"
        row.remote_text = f"↓{behind_cnt} 待拉取" if behind_cnt else "最新"

        branch_tag = f"[{summary.branch or 'HEAD'}]"
        parts: list[str] = []
        if summary.merging or summary.rebasing:
            parts.append("合并/变基进行中")
        if conflict_cnt:
            parts.append(f"存在冲突({conflict_cnt})")
        if local_cnt:
            parts.append(f"本地不干净({local_cnt})")
        if ahead_cnt:
            parts.append(f"↑{ahead_cnt} 未推送")
        if behind_cnt:
            parts.append(f"↓{behind_cnt} 远端新版本")
        row.overview_text = f"{branch_tag} " + (" · ".join(parts) if parts else "已同步（干净）")

        # 读取 .gitignore 评估过滤规则状态
        gi_path = Path(repo_root) / ".gitignore"
        gi_content = ""
        try:
            if gi_path.is_file():
                gi_content = gi_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            gi_content = ""
        row.ignore_text = parse_git_ignore_rules(gi_content).status_text
        self._fill_row_cells(idx)

    def _start_check_one_git(self, idx: int, repo_root: str, progress_prefix: str) -> None:
        row = self.rows[idx]
        row.overview_text = "Fetch 远端状态中…"
        self._fill_row_cells(idx)
        self._set_status(f"正在检查 Git 状态 {progress_prefix}：{row.name}…")
        args = build_git_fetch_args(repo_root)
        self.runner.run(self.git_exe, args, self._on_check_git_fetch_done, stream_output=False, timeout_ms=180000)

    def _on_check_git_fetch_done(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        repo_root = (row.detection.root_path if row.detection else "") or row.path
        if not result.ok:
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            self._log(f"[{row.name}] git fetch 失败，将继续检查本地状态：{err}", "WARNING")
        args = build_git_status_args(repo_root)
        self.runner.run(self.git_exe, args, self._on_check_git_status_done, stream_output=False, timeout_ms=120000)

    def _on_check_git_status_done(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        repo_root = (row.detection.root_path if row.detection else "") or row.path
        if not result.ok:
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            row.overview_text = "检查失败"
            row.local_text = "—"
            row.remote_text = "—"
            self._fill_row_cells(idx)
            self._log(f"[{row.name}] Git 状态检查失败：{err}", "ERROR")
            self._run_next_in_queue()
            return
        summary = parse_git_status_porcelain_v2(result.stdout, repo_root)
        self._apply_git_status_summary_to_row(idx, summary, repo_root)
        self._log(f"[{row.name}] Git 检查完成：{row.overview_text}")
        self._run_next_in_queue()

    def _on_git_init_ignore_one_done(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        repo_root = (row.detection.root_path if row.detection else "") or row.path
        if result.ok:
            row.overview_text = "过滤规则已初始化"
            gi_path = Path(repo_root) / ".gitignore"
            gi_content = gi_path.read_text(encoding="utf-8", errors="replace") if gi_path.is_file() else ""
            row.ignore_text = parse_git_ignore_rules(gi_content).status_text
            self._log(f"[{row.name}] Git 过滤规则初始化完成。")
        else:
            err = result.stderr.strip() or f"退出码 {result.exit_code}"
            row.overview_text = "过滤规则初始化失败"
            self._log(f"[{row.name}] Git 过滤规则初始化失败：{err}", "ERROR")
        self._fill_row_cells(idx)
        self._run_next_in_queue()

    def _start_sync_one_git(self, idx: int, repo_root: str, progress_prefix: str) -> None:
        row = self.rows[idx]
        row.overview_text = "检查 Git 状态中…"
        self._fill_row_cells(idx)
        self._set_status(f"正在拉取 Git 远端 {progress_prefix}：{row.name}…")
        self._log(f"--- 拉取 Git 仓库：{row.name} ({repo_root}) ---")
        args = build_git_status_args(repo_root)
        self.runner.run(self.git_exe, args, self._on_sync_git_pre_status_done, stream_output=False, timeout_ms=120000)

    def _on_sync_git_pre_status_done(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        repo_root = (row.detection.root_path if row.detection else "") or row.path
        if result.ok:
            summary = parse_git_status_porcelain_v2(result.stdout, repo_root)
            self._apply_git_status_summary_to_row(idx, summary, repo_root)
            if summary.conflicts or summary.merging or summary.rebasing:
                row.overview_text = "存在冲突（请手动解决）"
                self._fill_row_cells(idx)
                self._manual_attention_repos.append((row.name, "Git 存在未解决冲突或合并中"))
                self._log(f"[{row.name}] Git 存在未解决冲突，已跳过自动拉取，请手动解决。", "WARNING")
                self._run_next_in_queue()
                return
        row.overview_text = "拉取远端更新中…"
        self._fill_row_cells(idx)
        args = build_git_pull_args(repo_root)
        self.runner.run(self.git_exe, args, self._on_sync_git_pull_done, timeout_ms=600000)

    def _on_sync_git_pull_done(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        repo_root = (row.detection.root_path if row.detection else "") or row.path
        pull_ok = result.ok
        pull_err = (result.stderr or result.stdout or "").strip()
        args = build_git_status_args(repo_root)
        self.runner.run(
            self.git_exe,
            args,
            lambda res, ok=pull_ok, err=pull_err: self._on_sync_git_post_status_done(res, ok, err),
            stream_output=False,
            timeout_ms=120000,
        )

    def _on_sync_git_post_status_done(self, result: CommandResult, pull_ok: bool, pull_err: str) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        repo_root = (row.detection.root_path if row.detection else "") or row.path
        has_conflict = False
        if result.ok:
            summary = parse_git_status_porcelain_v2(result.stdout, repo_root)
            self._apply_git_status_summary_to_row(idx, summary, repo_root)
            has_conflict = bool(summary.conflicts or summary.merging or summary.rebasing)
        if has_conflict:
            row.overview_text = "存在冲突（请手动解决）"
            self._fill_row_cells(idx)
            self._manual_attention_repos.append((row.name, "Git 拉取产生冲突"))
            self._log(f"[{row.name}] Git 拉取产生冲突，请双击打开独立面板手动解决！", "WARNING")
        elif not pull_ok:
            row.overview_text = "拉取受阻（请手动处理）"
            self._fill_row_cells(idx)
            first_line = pull_err.splitlines()[0] if pull_err else "git pull 失败"
            self._manual_attention_repos.append((row.name, f"Git 拉取受阻：{first_line}"))
            self._log(f"[{row.name}] Git 拉取失败：{pull_err}", "ERROR")
        else:
            self._log(f"[{row.name}] Git 拉取完成：{row.overview_text}")
        self._run_next_in_queue()

    def _on_check_status_one_done(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        wc_root = (row.detection.root_path if row.detection else "") or row.path
        if not result.ok:
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            row.overview_text = "需清理（锁定）" if needs_cleanup_from_error(err) else "检查失败"
            row.local_text = "—"
            row.remote_text = "—"
            self._fill_row_cells(idx)
            self._log(f"[{row.name}] 状态检查失败：{err}", "ERROR")
            self._run_next_in_queue()
            return

        try:
            summary = parse_svn_status_xml(result.stdout, wc_root)
        except ET.ParseError as exc:
            row.overview_text = "状态解析失败"
            self._fill_row_cells(idx)
            self._log(f"[{row.name}] XML 解析失败：{exc}", "ERROR")
            self._run_next_in_queue()
            return

        self._apply_status_summary_to_row(idx, summary, wc_root)
        self._log(f"[{row.name}] 检查完成：{row.overview_text}")
        # 顺手查询过滤规则
        args = build_propget_args("svn:global-ignores", wc_root)
        self.runner.run(self.svn_exe, args, self._on_check_global_ignore, stream_output=False, timeout_ms=30000)

    def _on_check_global_ignore(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        self._global_ign_buf = result.stdout if result.ok else ""
        row = self.rows[self._current_row_index]
        wc_root = (row.detection.root_path if row.detection else "") or row.path
        args = build_propget_args("svn:ignore", wc_root)
        self.runner.run(self.svn_exe, args, self._on_check_local_ignore, stream_output=False, timeout_ms=30000)

    def _on_check_local_ignore(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        local_text = result.stdout if result.ok else ""
        report = parse_ignore_rules(self._global_ign_buf, local_text)
        row = self.rows[self._current_row_index]
        row.ignore_text = report.status_text
        self._fill_row_cells(self._current_row_index)
        self._run_next_in_queue()

    # ---------------- 批量清理与过滤规则 ----------------

    def _on_cleanup_one_done(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        if result.ok:
            row.overview_text = "清理完成"
            self._log(f"[{row.name}] svn cleanup 完成。")
        else:
            err = result.stderr.strip() or f"退出码 {result.exit_code}"
            row.overview_text = "清理失败"
            self._log(f"[{row.name}] 清理失败：{err}", "ERROR")
        self._fill_row_cells(idx)
        self._run_next_in_queue()

    def _on_init_ignore_one_done(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        wc_root = (row.detection.root_path if row.detection else "") or row.path
        if result.ok:
            row.overview_text = "过滤规则已初始化"
            self._log(f"[{row.name}] 过滤规则初始化完成。")
            args = build_propget_args("svn:global-ignores", wc_root)
            self.runner.run(self.svn_exe, args, self._on_after_init_ignore_propget, stream_output=False, timeout_ms=30000)
            return
        err = result.stderr.strip() or f"退出码 {result.exit_code}"
        row.overview_text = "过滤规则初始化失败"
        self._fill_row_cells(idx)
        self._log(f"[{row.name}] 过滤规则初始化失败：{err}", "ERROR")
        self._run_next_in_queue()

    def _on_after_init_ignore_propget(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        report = parse_ignore_rules(result.stdout if result.ok else "")
        row = self.rows[self._current_row_index]
        row.ignore_text = report.status_text
        self._fill_row_cells(self._current_row_index)
        self._run_next_in_queue()

    # ---------------- 一键同步状态机（清理 → 提交 → 拉取 → 冲突） ----------------

    def _start_sync_one(self, idx: int) -> None:
        row = self.rows[idx]
        wc_root = (row.detection.root_path if row.detection else "") or row.path
        row.overview_text = "检查状态中…"
        self._fill_row_cells(idx)
        self._set_status(f"正在同步 ({self._queue_done}/{self._queue_total})：{row.name}…")
        self._log(f"--- 同步仓库：{row.name} ({wc_root}) ---")
        args = build_status_args(wc_root, show_updates=True)
        self.runner.run(self.svn_exe, args, self._on_sync_status_done, stream_output=False, timeout_ms=120000)

    def _on_sync_status_done(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        wc_root = (row.detection.root_path if row.detection else "") or row.path
        if not result.ok:
            if needs_cleanup_from_error(result.stderr) and not self._current_retry_cleanup:
                self._current_retry_cleanup = True
                self._log(f"[{row.name}] 检测到工作副本锁定，自动执行 svn cleanup…", "WARNING")
                self._run_sync_cleanup(next_step=lambda: self._start_sync_one(idx))
                return
            err = result.stderr.strip() or result.error_message or f"退出码 {result.exit_code}"
            row.overview_text = "同步失败"
            self._fill_row_cells(idx)
            self._log(f"[{row.name}] 状态查询失败：{err}", "ERROR")
            self._run_next_in_queue()
            return

        try:
            summary = parse_svn_status_xml(result.stdout, wc_root)
        except ET.ParseError as exc:
            row.overview_text = "状态解析失败"
            self._fill_row_cells(idx)
            self._log(f"[{row.name}] XML 解析失败：{exc}", "ERROR")
            self._run_next_in_queue()
            return

        self._current_summary = summary
        self._apply_status_summary_to_row(idx, summary, wc_root)
        if summary.locked and not self._current_retry_cleanup:
            self._current_retry_cleanup = True
            self._log(f"[{row.name}] 工作副本锁定，自动执行 svn cleanup…", "WARNING")
            self._run_sync_cleanup(next_step=self._sync_commit_or_update)
            return
        self._sync_commit_or_update()

    def _run_sync_cleanup(self, next_step) -> None:
        idx = self._current_row_index
        row = self.rows[idx]
        wc_root = (row.detection.root_path if row.detection else "") or row.path
        row.overview_text = "自动清理中…"
        self._fill_row_cells(idx)
        args = build_cleanup_args(wc_root)
        self.runner.run(self.svn_exe, args, lambda res: self._on_sync_cleanup_done(res, next_step), timeout_ms=180000)

    def _on_sync_cleanup_done(self, result: CommandResult, next_step) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        if not result.ok:
            err = result.stderr.strip() or f"退出码 {result.exit_code}"
            row.overview_text = "清理失败"
            self._fill_row_cells(idx)
            self._log(f"[{row.name}] 自动清理失败：{err}", "ERROR")
            self._run_next_in_queue()
            return
        self._log(f"[{row.name}] 自动清理完成。")
        next_step()

    def _sync_commit_or_update(self) -> None:
        idx = self._current_row_index
        row = self.rows[idx]
        summary = self._current_summary or SvnStatusSummary()
        wc_root = (row.detection.root_path if row.detection else "") or row.path

        if summary.conflicts:
            row.conflicts = [ConflictItem(row.name, wc_root, e) for e in summary.conflicts]
            row.conflict_count = len(row.conflicts)
            row.overview_text = f"存在冲突（{len(row.conflicts)}，请手动解决）"
            self._fill_row_cells(idx)
            self._manual_attention_repos.append((row.name, f"SVN 已有 {len(row.conflicts)} 个未解决冲突"))
            self._log(f"[{row.name}] 已有 {len(row.conflicts)} 个未解决冲突，请手动解决。", "WARNING")
            self._run_next_in_queue()
            return

        # 一键同步统一拉取远端最新版本，不自动弹窗提交
        self._run_sync_update()

    @staticmethod
    def _cleanup_temp_files(paths: list[str]) -> None:
        for p in paths:
            try:
                Path(p).unlink(missing_ok=True)
            except OSError:
                pass

    def _on_sync_add_done(
        self,
        result: CommandResult,
        commit_files: list[str],
        msg: str,
        cleanup_files: list[str] | None = None,
    ) -> None:
        if cleanup_files:
            self._cleanup_temp_files(cleanup_files)
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        if not result.ok:
            row = self.rows[self._current_row_index]
            self._log(f"[{row.name}] svn add 失败：{result.stderr.strip()}", "ERROR")
            self._run_sync_update()
            return
        self._run_sync_commit(commit_files, msg)

    def _run_sync_commit(self, commit_files: list[str], msg: str) -> None:
        idx = self._current_row_index
        row = self.rows[idx]
        row.overview_text = "提交中…"
        self._fill_row_cells(idx)
        args, cleanup_files = prepare_commit_command(commit_files, msg)
        self.runner.run(
            self.svn_exe,
            args,
            lambda res, files=cleanup_files: self._on_sync_commit_done(res, files),
            timeout_ms=300000,
        )

    def _on_sync_commit_done(self, result: CommandResult, cleanup_files: list[str] | None = None) -> None:
        if cleanup_files:
            self._cleanup_temp_files(cleanup_files)
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        row = self.rows[self._current_row_index]
        if result.ok:
            self._log(f"[{row.name}] 提交成功，继续拉取更新…")
        else:
            self._log(f"[{row.name}] 提交失败，尝试先拉取更新：{result.stderr.strip()}", "WARNING")
        self._run_sync_update()

    def _run_sync_update(self) -> None:
        idx = self._current_row_index
        row = self.rows[idx]
        wc_root = (row.detection.root_path if row.detection else "") or row.path
        row.overview_text = "拉取更新中…"
        self._fill_row_cells(idx)
        ensure_svn_tmp_dir(wc_root)
        args = build_update_args(wc_root)
        self.runner.run(self.svn_exe, args, self._on_sync_update_done, timeout_ms=600000)

    def _on_sync_update_done(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        wc_root = (row.detection.root_path if row.detection else "") or row.path
        if not result.ok:
            if needs_cleanup_from_error(result.stderr) and not self._current_retry_cleanup:
                self._current_retry_cleanup = True
                self._run_sync_cleanup(next_step=self._run_sync_update)
                return
            err = result.stderr.strip() or f"退出码 {result.exit_code}"
            row.overview_text = "拉取失败（请手动处理）"
            self._fill_row_cells(idx)
            self._manual_attention_repos.append((row.name, f"SVN 拉取失败：{err.splitlines()[0] if err else '未知错误'}"))
            self._log(f"[{row.name}] 拉取失败：{err}", "ERROR")
            self._run_next_in_queue()
            return

        args = build_status_args(wc_root, show_updates=True)
        self.runner.run(self.svn_exe, args, self._on_sync_post_status, stream_output=False, timeout_ms=120000)

    def _on_sync_post_status(self, result: CommandResult) -> None:
        if self.closing or result.cancelled:
            self._set_busy(False)
            return
        idx = self._current_row_index
        row = self.rows[idx]
        wc_root = (row.detection.root_path if row.detection else "") or row.path
        if result.ok:
            try:
                summary = parse_svn_status_xml(result.stdout, wc_root)
                self._apply_status_summary_to_row(idx, summary, wc_root)
                if summary.conflicts:
                    row.overview_text = f"存在冲突（{len(summary.conflicts)}，请手动解决）"
                    self._fill_row_cells(idx)
                    self._manual_attention_repos.append((row.name, f"SVN 拉取产生 {len(summary.conflicts)} 个冲突"))
                    self._log(f"[{row.name}] 拉取完成，发现 {len(summary.conflicts)} 个冲突，请手动解决！", "WARNING")
                else:
                    self._log(f"[{row.name}] 同步完成：{row.overview_text}")
            except ET.ParseError:
                row.overview_text = "已拉取"
                self._fill_row_cells(idx)
        else:
            row.overview_text = "已拉取"
            self._fill_row_cells(idx)
        self._run_next_in_queue()

    # ---------------- 结束、冲突与生命周期 ----------------

    def _finish_batch_task(self) -> None:
        kind = self._task_kind
        self._task_kind = ""
        self._set_busy(False)
        if kind == "check_status":
            dirty_repos = sum(1 for r in self.rows if r.local_count > 0 and not (r.vcs_type == "svn" and r.pull_only))
            ahead_repos = sum(1 for r in self.rows if r.ahead_count > 0)
            remote_repos = sum(1 for r in self.rows if r.remote_count > 0)
            conflict_repos = sum(1 for r in self.rows if r.conflict_count > 0)
            summary_msg = (
                f"状态检查完成：共 {self._queue_total} 个仓库，"
                f"本地不干净 {dirty_repos} 个，未推送 {ahead_repos} 个，"
                f"远端有新版本 {remote_repos} 个，存在冲突 {conflict_repos} 个。"
            )
            self._set_status(summary_msg)
            self._log(f"========== {summary_msg} ==========")
            return

        if kind == "sync" and self._manual_attention_repos:
            msg = f"批量拉取完成，有 {len(self._manual_attention_repos)} 个仓库存在冲突或受阻，请手动解决。"
            self._set_status(msg)
            self._log(f"========== {msg} ==========", "WARNING")
            if self._notify_manual_attention:
                detail = "\n".join(f"• {name}：{reason}" for name, reason in self._manual_attention_repos)
                QMessageBox.warning(
                    self,
                    "存在需要手动解决的仓库",
                    f"以下仓库在拉取远端更新时出现冲突或受阻，请双击对应行（或点击「管理选中仓库…」）手动解决：\n\n{detail}",
                )
            return

        self._set_status("批量操作已完成。")
        self._log("========== 批量操作已完成 ==========")

    def cancel_current_task(self) -> None:
        self._queue.clear()
        self._task_kind = ""
        self.runner.cancel()
        self._set_busy(False)
        self._set_status("已取消当前批量任务。")
        self._log("已取消当前批量任务。", "WARNING")

    def open_batch_conflicts(self) -> None:
        conflicts = self._all_conflicts()
        if not conflicts:
            QMessageBox.information(self, "提示", "当前没有需要解决的冲突。")
            return
        if not self._ensure_svn_ready(list(range(len(self.rows)))):
            return
        dialog = ConflictResolveDialog(
            self.svn_exe,
            conflicts,
            show_repo_column=True,
            log_callback=lambda text, lvl="LOG": self._log(text, lvl),
            parent=self,
        )
        dialog.exec()

    def shutdown(self) -> None:
        self.closing = True
        self._queue.clear()
        self.runner.shutdown()
        # 兜底记住关闭时激活的配置文件
        if self._profile_id and not self.store.storage_error:
            try:
                self.store.set_last_profile(self._profile_id)
            except (OSError, ValueError):
                pass
