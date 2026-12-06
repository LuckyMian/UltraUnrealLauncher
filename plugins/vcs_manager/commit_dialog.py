"""SVN 提交确认弹窗：勾选待提交文件、输入提交日志，或选择跳过提交直接拉取。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .svn_client import SvnStatusEntry


class CommitConfirmDialog(QDialog):
    ACTION_COMMIT = "commit"
    ACTION_COMMIT_ONLY = "commit_only"
    ACTION_SKIP = "skip"
    ACTION_CANCEL = "cancel"

    def __init__(
        self,
        repo_name: str,
        entries: list[SvnStatusEntry],
        *,
        allow_skip_all: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.entries = list(entries)
        self.chosen_action = self.ACTION_CANCEL
        self.selected_entries: list[SvnStatusEntry] = []
        self.commit_message = ""
        self.skip_all_remaining = False

        self.setWindowTitle(f"提交本地更改 · {repo_name}")
        self.resize(840, 560)
        self.setMinimumSize(640, 420)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)

        title = QLabel(f"检测到「{repo_name}」存在 {len(self.entries)} 项本地未提交变更")
        title.setObjectName("title")
        layout.addWidget(title)

        desc = QLabel(
            "请确认需要提交的文件并填写提交日志。已版本化修改默认勾选，未版本化（?）文件默认不勾选以防误提交。"
        )
        desc.setWordWrap(True)
        layout.addWidget(desc)

        sel_bar = QHBoxLayout()
        self.select_all_btn = QPushButton("全选")
        self.select_versioned_btn = QPushButton("仅选已版本化修改")
        self.select_none_btn = QPushButton("取消全选")
        sel_bar.addWidget(self.select_all_btn)
        sel_bar.addWidget(self.select_versioned_btn)
        sel_bar.addWidget(self.select_none_btn)
        sel_bar.addStretch()
        layout.addLayout(sel_bar)

        self.table = QTableWidget(len(self.entries), 3)
        self.table.setHorizontalHeaderLabels(["提交", "本地状态", "文件路径"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(48)
        header.setToolTip("拖动列边界调整列宽，双击列边界按内容适配。")
        for col, width in enumerate((64, 150, 560)):
            self.table.setColumnWidth(col, width)

        for row, entry in enumerate(self.entries):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            chk.setCheckState(
                Qt.CheckState.Unchecked if entry.is_unversioned else Qt.CheckState.Checked
            )
            self.table.setItem(row, 0, chk)

            status_item = QTableWidgetItem(entry.local_label)
            status_item.setToolTip(entry.local_label)
            self.table.setItem(row, 1, status_item)

            path_item = QTableWidgetItem(entry.path)
            path_item.setToolTip(entry.full_path)
            self.table.setItem(row, 2, path_item)

        layout.addWidget(self.table, 1)

        msg_label = QLabel("提交日志（Commit Message）：")
        layout.addWidget(msg_label)
        self.message_edit = QPlainTextEdit()
        self.message_edit.setMaximumHeight(92)
        self.message_edit.setPlaceholderText("输入本次提交说明（例如：更新资产 / 修复配置 / 初始化 SVN 过滤规则）…")
        self.message_edit.setPlainText("同步本地更改")
        layout.addWidget(self.message_edit)

        self.skip_all_checkbox = QCheckBox("本次批量检查中后续有改动的插件全部跳过提交，直接拉取")
        self.skip_all_checkbox.setVisible(allow_skip_all)
        layout.addWidget(self.skip_all_checkbox)

        buttons = QHBoxLayout()
        self.commit_btn = QPushButton("提交并继续拉取")
        self.commit_only_btn = QPushButton("仅提交（不拉取）")
        self.skip_btn = QPushButton("跳过提交，直接拉取")
        self.cancel_btn = QPushButton("取消本次检查")
        buttons.addWidget(self.commit_btn)
        buttons.addWidget(self.commit_only_btn)
        buttons.addWidget(self.skip_btn)
        buttons.addStretch()
        buttons.addWidget(self.cancel_btn)
        layout.addLayout(buttons)

        self.select_all_btn.clicked.connect(lambda: self._set_checks("all"))
        self.select_versioned_btn.clicked.connect(lambda: self._set_checks("versioned"))
        self.select_none_btn.clicked.connect(lambda: self._set_checks("none"))
        self.commit_btn.clicked.connect(self._on_commit)
        self.commit_only_btn.clicked.connect(self._on_commit_only)
        self.skip_btn.clicked.connect(self._on_skip)
        self.cancel_btn.clicked.connect(self.reject)

    def _set_checks(self, mode: str) -> None:
        for row, entry in enumerate(self.entries):
            item = self.table.item(row, 0)
            if item is None:
                continue
            if mode == "all":
                checked = True
            elif mode == "versioned":
                checked = not entry.is_unversioned
            else:
                checked = False
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def _validate_commit_selection(self) -> bool:
        selected: list[SvnStatusEntry] = []
        for row, entry in enumerate(self.entries):
            item = self.table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                selected.append(entry)
        if not selected:
            QMessageBox.information(self, "提示", "请至少勾选一个要提交的文件，或点击“跳过提交，直接拉取”。")
            return False
        msg = self.message_edit.toPlainText().strip()
        if not msg:
            QMessageBox.information(self, "提示", "请填写提交日志（Commit Message）。")
            self.message_edit.setFocus()
            return False
        self.selected_entries = selected
        self.commit_message = msg
        return True

    def _on_commit(self) -> None:
        if not self._validate_commit_selection():
            return
        self.chosen_action = self.ACTION_COMMIT
        self.accept()

    def _on_commit_only(self) -> None:
        if not self._validate_commit_selection():
            return
        self.chosen_action = self.ACTION_COMMIT_ONLY
        self.accept()

    def _on_skip(self) -> None:
        self.skip_all_remaining = self.skip_all_checkbox.isChecked()
        self.chosen_action = self.ACTION_SKIP
        self.accept()
