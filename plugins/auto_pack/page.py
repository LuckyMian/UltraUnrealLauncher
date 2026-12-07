"""AutoPack 主页面。"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import QTimer, Qt, Slot
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QHeaderView,
)

from .config_store import AutoPackConfigStore
from .flowchart_widget import FlowchartWidget
from .models import NodeStatus, PackMode, PipelineConfig, StepId
from .orchestrator import AutoPackOrchestrator


class QuickInitAutoPackDialog(QDialog):
    """一键初始化自动打包：输入 SVN 地址与本地工程地址，自动生成标准 OSS 打包配置。"""

    def __init__(self, default_local_store_dir: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("一键初始化自动打包")
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.svn_url_edit = QLineEdit()
        self.svn_url_edit.setPlaceholderText("例如：https://server:8443/svn/MyProject")
        form.addRow("SVN 仓库地址 *", self.svn_url_edit)

        root_row = QHBoxLayout()
        self.project_root_edit = QLineEdit()
        self.project_root_edit.setPlaceholderText(r"例如：F:\UnrealProject\MyProject")
        self.browse_button = QPushButton("浏览…")
        self.browse_button.clicked.connect(self._browse_project_root)
        root_row.addWidget(self.project_root_edit, 1)
        root_row.addWidget(self.browse_button)
        form.addRow("本地工程地址 *", root_row)

        self.preset_name_edit = QLineEdit()
        self.preset_name_edit.setPlaceholderText("留空则自动按工程名或目录名命名")
        form.addRow("配置名称（可选）", self.preset_name_edit)
        layout.addLayout(form)

        defaults_box = QGroupBox("将自动写入的 OSS 打包默认配置")
        defaults_layout = QVBoxLayout(defaults_box)
        env_text = (
            default_local_store_dir
            if default_local_store_dir
            else "未检测到环境变量 LOCAPACHPATH（请确认已在系统环境变量中保存，或创建后在 OSS 页面补填）"
        )
        summary = QLabel(
            "• 着色器格式：仅 SM6\n"
            "• 打包格式与分包：IoStore 打包 · 分包 256 MB · Zlib 压缩 · 打包模式 PATCH\n"
            "• 存储与凭证：默认仅开启本地存储（不勾选云端存储）\n"
            f"• 本地存储目录（环境变量 LOCAPACHPATH）：{env_text}"
        )
        summary.setWordWrap(True)
        defaults_layout.addWidget(summary)
        layout.addWidget(defaults_box)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("生成并选中配置")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse_project_root(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择本地工程目录", self.project_root_edit.text().strip())
        if chosen:
            self.project_root_edit.setText(chosen)

    def _validate_and_accept(self) -> None:
        if not self.svn_url_edit.text().strip():
            QMessageBox.warning(self, "缺少必填项", "请填写 SVN 仓库地址。")
            self.svn_url_edit.setFocus()
            return
        if not self.project_root_edit.text().strip():
            QMessageBox.warning(self, "缺少必填项", "请填写本地工程地址。")
            self.project_root_edit.setFocus()
            return
        self.accept()

    def values(self) -> dict[str, str]:
        return {
            "svn_url": self.svn_url_edit.text().strip(),
            "project_root": self.project_root_edit.text().strip(),
            "preset_name": self.preset_name_edit.text().strip(),
        }


class AutoPackPage(QWidget):
    def __init__(self, context, storage=None, parent=None) -> None:
        super().__init__(parent)
        self.context = context
        self.store = AutoPackConfigStore(storage)
        self.orchestrator = AutoPackOrchestrator(context, self)
        self._presets: list[dict[str, Any]] = []
        self._profiles: list[dict[str, Any]] = []
        self._selected_step = StepId.EXTERNAL_SYNC
        self._build_ui()
        self._connect_signals()
        self.refresh_presets()
        self.refresh_profiles()
        # ?????????AutoPack ?????? OSS/VCS ?????
        # ???????????????????????????????
        QTimer.singleShot(0, self._refresh_dependencies)

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(12, 12, 12, 12)
        config_box = QGroupBox("打包配置")
        form = QFormLayout(config_box)

        self.preset_combo = QComboBox()
        self.quick_init_button = QPushButton("一键初始化自动打包…")
        self.preset_refresh = QPushButton("刷新")
        preset_row = QHBoxLayout()
        preset_row.addWidget(self.preset_combo, 1)
        preset_row.addWidget(self.quick_init_button)
        preset_row.addWidget(self.preset_refresh)
        form.addRow("OSS 打包配置（预设）", preset_row)
        self.preset_summary = QLabel("未选择预设")
        self.preset_summary.setWordWrap(True)
        self.preset_summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        form.addRow("关键摘要", self.preset_summary)

        self.profile_combo = QComboBox()
        self.profile_refresh = QPushButton("刷新")
        profile_row = QHBoxLayout()
        profile_row.addWidget(self.profile_combo, 1)
        profile_row.addWidget(self.profile_refresh)
        form.addRow("版本控制配置", profile_row)
        self.profile_summary = QLabel("未额外同步外部仓库")
        form.addRow("仓库数", self.profile_summary)

        mode_row = QHBoxLayout()
        self.local_radio = QRadioButton("本地打包")
        self.publish_radio = QRadioButton("打包并发布")
        self.publish_radio.setToolTip("完成本地打包后自动执行发布（发布前检查暂未开发，与发布并行跳过不阻塞）")
        self.local_radio.setChecked(True)
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.local_radio)
        self.mode_group.addButton(self.publish_radio)
        mode_row.addWidget(self.local_radio)
        mode_row.addWidget(self.publish_radio)
        mode_row.addStretch(1)
        form.addRow("打包目标", mode_row)
        self.auto_continue_check = QCheckBox("打包预览后自动继续执行打包")
        self.auto_continue_check.setChecked(True)
        form.addRow("辅助选项", self.auto_continue_check)
        root_layout.addWidget(config_box)

        self.service_notice = QLabel()
        self.service_notice.setWordWrap(True)
        self.service_notice.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.service_notice.setStyleSheet("color: #e4ae52;")
        root_layout.addWidget(self.service_notice)

        self.flowchart = FlowchartWidget()
        root_layout.addWidget(self.flowchart)

        action_row = QHBoxLayout()
        self.start_button = QPushButton("一键开始打包")
        self.continue_button = QPushButton("从当前步继续")
        self.diagnostic_button = QPushButton("仅预检诊断")
        self.cancel_button = QPushButton("取消任务")
        self.continue_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
        for button in (self.start_button, self.continue_button, self.diagnostic_button, self.cancel_button):
            action_row.addWidget(button)
        root_layout.addLayout(action_row)
        self.progress = QProgressBar()
        self.progress.setRange(0, len(StepId))
        self.progress.setValue(0)
        root_layout.addWidget(self.progress)
        self.status_label = QLabel("就绪")
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.status_label.setMinimumWidth(0)
        root_layout.addWidget(self.status_label)

        splitter = QSplitter(Qt.Orientation.Vertical)
        details_panel = QWidget()
        details_layout = QVBoxLayout(details_panel)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlaceholderText("点击流程图节点查看步骤详情")
        details_layout.addWidget(self.details)
        self.open_svn_button = QPushButton("打开 SVN 仓库检查窗口")
        self.open_svn_button.setEnabled(False)
        details_layout.addWidget(self.open_svn_button)
        splitter.addWidget(details_panel)

        preview_box = QGroupBox("打包预览")
        preview_layout = QVBoxLayout(preview_box)
        self.preview_summary = QLabel("尚无预览结果")
        self.preview_summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.preview_summary.setWordWrap(True)
        preview_layout.addWidget(self.preview_summary)
        self.preview_table = QTableWidget(0, 5)
        self.preview_table.setHorizontalHeaderLabels(["分包", "角色", "文件数", "大小", "状态"])
        header = self.preview_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        self.preview_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        preview_layout.addWidget(self.preview_table)
        splitter.addWidget(preview_box)
        splitter.setSizes([160, 220])
        root_layout.addWidget(splitter, 1)

    def _connect_signals(self) -> None:
        self.quick_init_button.clicked.connect(self.quick_init_preset)
        self.preset_refresh.clicked.connect(self.refresh_presets)
        self.profile_refresh.clicked.connect(self.refresh_profiles)
        self.preset_combo.currentIndexChanged.connect(self._preset_changed)
        self.profile_combo.currentIndexChanged.connect(self._profile_changed)
        self.start_button.clicked.connect(self.start_pipeline)
        self.continue_button.clicked.connect(self.continue_pipeline)
        self.diagnostic_button.clicked.connect(self.run_diagnostic)
        self.cancel_button.clicked.connect(self.cancel_pipeline)
        self.flowchart.node_selected.connect(self._select_step)
        self.open_svn_button.clicked.connect(self._open_repo_checker)
        self.orchestrator.step_updated.connect(self._step_updated)
        self.orchestrator.log_message.connect(self._log)
        self.orchestrator.completed.connect(self._completed)
        self.orchestrator.running_changed.connect(self._running_changed)

    def _service(self, name: str):
        try:
            return self.context.get_service(name)
        except Exception:
            return None

    def _refresh_dependencies(self) -> None:
        self.refresh_presets()
        self.refresh_profiles()

    @staticmethod
    def _call(service, name: str, *args, **kwargs):
        if service is None:
            return None
        method = service.get(name) if isinstance(service, dict) else getattr(service, name, None)
        if not callable(method):
            return None
        try:
            return method(*args, **kwargs)
        except Exception:
            return None

    def refresh_presets(self) -> None:
        service = self._service("oss.publisher")
        self._presets = list(self._call(service, "list_presets") or [])
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        for preset in self._presets:
            self.preset_combo.addItem(str(preset.get("preset_name") or preset.get("name") or preset.get("id") or "未命名预设"), str(preset.get("id") or ""))
        last_id = self.store.last_preset_id or str(self._call(service, "get_last_preset_id") or "")
        index = self.preset_combo.findData(last_id)
        if index >= 0:
            self.preset_combo.setCurrentIndex(index)
        self.preset_combo.blockSignals(False)
        if service is None:
            self.service_notice.setText("未检测到 OSS 发布管理插件，无法执行一键打包")
            self.quick_init_button.setEnabled(False)
            self.start_button.setEnabled(False)
            self.diagnostic_button.setEnabled(False)
        else:
            self.service_notice.setText("")
            self.quick_init_button.setEnabled(not self.orchestrator.running)
            self.start_button.setEnabled(bool(self._presets))
            self.diagnostic_button.setEnabled(bool(self._presets))
        self._update_preset_summary()

    @Slot()
    def quick_init_preset(self) -> None:
        service = self._service("oss.publisher")
        if service is None:
            QMessageBox.warning(self, "无法初始化", "未检测到 OSS 发布管理插件，无法生成打包配置。")
            return
        default_local_dir = str(self._call(service, "get_default_local_store_dir") or "")
        dialog = QuickInitAutoPackDialog(default_local_dir, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        data = dialog.values()
        try:
            creator = service.get("create_quick_preset") if isinstance(service, dict) else getattr(service, "create_quick_preset", None)
            if not callable(creator):
                raise RuntimeError("当前 OSS 发布管理服务不支持一键初始化预设")
            created = creator(
                data["svn_url"],
                data["project_root"],
                preset_name=data["preset_name"],
            )
        except Exception as exc:
            QMessageBox.warning(self, "初始化失败", f"生成 OSS 打包配置失败：{exc}")
            return
        preset = created.get("preset") if isinstance(created, dict) else None
        preset_id = str(preset.get("id") or "") if isinstance(preset, dict) else ""
        if preset_id:
            self.store.save(last_preset_id=preset_id)
        self.refresh_presets()
        if preset_id:
            idx = self.preset_combo.findData(preset_id)
            if idx >= 0:
                self.preset_combo.setCurrentIndex(idx)
        local_dir = str((created or {}).get("local_store_dir") or "") if isinstance(created, dict) else ""
        if local_dir:
            self._set_status_text(f"已一键初始化配置「{(preset or {}).get('preset_name', '')}」（本地存储：{local_dir}）")
        else:
            self._set_status_text(f"已一键初始化配置「{(preset or {}).get('preset_name', '')}」（提示：未检测到 LOCAPACHPATH）")

    def refresh_profiles(self) -> None:
        service = self._service("vcs.profiles")
        self._profiles = list(self._call(service, "list_profiles") or [])
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        self.profile_combo.addItem("（不额外同步外部仓库）", "")
        for profile in self._profiles:
            self.profile_combo.addItem(str(profile.get("name") or profile.get("id") or "未命名配置"), str(profile.get("id") or ""))
        last_id = self.store.last_vcs_profile_id or str(self._call(service, "get_last_profile_id") or "")
        index = self.profile_combo.findData(last_id)
        self.profile_combo.setCurrentIndex(index if index >= 0 else 0)
        self.profile_combo.setEnabled(service is not None)
        self.profile_combo.blockSignals(False)
        if service is None:
            self.profile_summary.setText("未启用版本控制插件，将跳过外部仓库同步")
        self._update_profile_summary()

    def _selected_preset(self) -> dict[str, Any]:
        preset_id = self.preset_combo.currentData()
        return next((dict(row) for row in self._presets if row.get("id") == preset_id), {})

    def _update_preset_summary(self) -> None:
        preset = self._selected_preset()
        if not preset:
            self.preset_summary.setText("未选择预设")
            return
        state = self._call(self._service("oss.publisher"), "inspect_project_state", preset) or {}
        svn = str(preset.get("svn_url") or state.get("svn_url") or "未填写")
        root = str(preset.get("project_root") or "未填写")
        engine = str(preset.get("engine_dir") or state.get("engine", {}).get("version") or state.get("engine_association") or "自动匹配")
        version = str(state.get("manifest", {}).get("version") or "1.00")
        self.preset_summary.setText(f"SVN：{svn}  |  工程：{root}  |  引擎：{engine}  |  当前版本：{version}")

    def _update_profile_summary(self) -> None:
        profile_id = self.profile_combo.currentData()
        profile = next((row for row in self._profiles if row.get("id") == profile_id), None)
        if not profile:
            self.profile_summary.setText("0 个外部仓库")
            return
        root = str(self._selected_preset().get("project_root") or "").casefold()
        repos = [row for row in profile.get("repos", []) if row.get("enabled", True) and str(row.get("path", "")).casefold() != root]
        self.profile_summary.setText(f"{len(repos)} 个外部仓库将同步")

    def _preset_changed(self, _index: int) -> None:
        self.store.save(last_preset_id=str(self.preset_combo.currentData() or ""))
        self._update_preset_summary()
        self._update_profile_summary()

    def _profile_changed(self, _index: int) -> None:
        self.store.save(last_vcs_profile_id=str(self.profile_combo.currentData() or ""))
        self._update_profile_summary()

    def _config(self) -> PipelineConfig:
        mode = PackMode.PUBLISH if self.publish_radio.isChecked() else PackMode.LOCAL
        config = PipelineConfig(str(self.preset_combo.currentData() or ""), str(self.profile_combo.currentData() or ""), mode, self.auto_continue_check.isChecked())
        self.store.save(last_preset_id=config.preset_id, last_vcs_profile_id=config.vcs_profile_id, pack_mode=mode.value, auto_continue_after_preview=config.auto_continue_after_preview)
        return config

    def _set_status_text(self, text: str) -> None:
        raw = str(text or "").replace("\r", " ").replace("\n", " ").strip()
        self.status_label.setToolTip(raw)
        width = max(self.status_label.width(), 120)
        elided = self.status_label.fontMetrics().elidedText(raw, Qt.TextElideMode.ElideRight, width)
        self.status_label.setText(elided)

    @Slot()
    def start_pipeline(self) -> None:
        preset = self._selected_preset()
        if preset:
            self.flowchart.reset()
            self.progress.setValue(0)
            self._set_status_text("正在启动自动打包…")
            self.continue_button.setEnabled(False)
            self.orchestrator.start(preset, self._config())

    @Slot()
    def continue_pipeline(self) -> None:
        self.flowchart.reset()
        self.progress.setValue(0)
        self._set_status_text("正在继续执行自动打包…")
        if self.orchestrator.continue_current():
            self.continue_button.setEnabled(False)

    @Slot()
    def run_diagnostic(self) -> None:
        preset = self._selected_preset()
        if preset:
            self.flowchart.reset()
            self.progress.setValue(0)
            self._set_status_text("正在执行预检诊断…")
            self.orchestrator.run_diagnostic(preset, self._config())

    @Slot()
    def cancel_pipeline(self) -> None:
        self.orchestrator.cancel()
        self._set_status_text("正在取消任务…")

    @Slot(int)
    def _select_step(self, step: int) -> None:
        self._selected_step = StepId(step)
        state = self.orchestrator.pipeline.step_states.get(self._selected_step) if self.orchestrator.pipeline else None
        if state:
            self.details.setPlainText(
                f"步骤 {self._selected_step.display_code}. {self._selected_step.label}\n"
                f"状态：{state.status.value}\n\n{state.message}\n\n参数：{state.parameters}\n结果：{state.result}"
            )
        else:
            self.details.setPlainText(f"步骤 {self._selected_step.display_code}. {self._selected_step.label}\n尚未执行")
        self.open_svn_button.setEnabled(self._selected_step == StepId.PROJECT_SYNC and self._service("vcs.checker") is not None)

    @Slot()
    def _open_repo_checker(self) -> None:
        checker = self._service("vcs.checker")
        preset = self._selected_preset()
        root = str(preset.get("project_root") or "")
        self._call(checker, "open_repo_checker", root, "项目工程", parent=self)

    @Slot(int, str, dict)
    def _step_updated(self, step: int, status: str, details: dict) -> None:
        self.flowchart.set_node_status(step, status, str(details.get("message") or ""))
        done_count = sum(
            1
            for node_status in self.flowchart.node_states.values()
            if node_status in {NodeStatus.SUCCESS, NodeStatus.SKIPPED}
        )
        self.progress.setValue(min(max(done_count, step + 1 if status == NodeStatus.RUNNING.value else done_count), len(StepId)))
        self._set_status_text(str(details.get("message") or status))
        self._select_step(step)

    @Slot(dict)
    def _completed(self, result: dict) -> None:
        self._set_status_text(str(result.get("message") or "任务完成"))
        self.continue_button.setEnabled(result.get("status") in {NodeStatus.PAUSED.value, NodeStatus.FAILED.value})
        preview = result.get("preview") or {}
        strategy = str(result.get("effective_strategy") or preview.get("effective_strategy") or "").upper()
        version = str(result.get("version") or preview.get("version") or "")
        self.preview_summary.setText(f"目标版本：{version or '未知'}  |  策略：{strategy or '未知'}  |  新增：{preview.get('added_count', 0)}  修改：{preview.get('modified_count', 0)}  删除：{preview.get('deleted_count', 0)}")
        self._fill_preview(preview)

    def _fill_preview(self, preview: dict[str, Any]) -> None:
        rows = list(preview.get("paks") or preview.get("packages") or [])
        self.preview_table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            values = [row.get("id", ""), row.get("role", ""), row.get("file_count", ""), row.get("total_bytes", ""), "待重建" if row.get("rebuilt") else "复用"]
            for column, value in enumerate(values):
                self.preview_table.setItem(row_index, column, QTableWidgetItem(str(value)))

    @Slot(str, str)
    def _log(self, message: str, level: str) -> None:
        self._set_status_text(message)

    @Slot(bool)
    def _running_changed(self, running: bool) -> None:
        self.quick_init_button.setEnabled(not running and self._service("oss.publisher") is not None)
        self.start_button.setEnabled(not running and bool(self._presets))
        self.diagnostic_button.setEnabled(not running and bool(self._presets))
        self.cancel_button.setEnabled(running)
        if running:
            self.continue_button.setEnabled(False)

    def shutdown(self) -> None:
        self.orchestrator.shutdown()
        self.flowchart.shutdown()


