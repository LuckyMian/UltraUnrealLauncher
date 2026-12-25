"""AutoPack 主页面。"""
from __future__ import annotations

from pathlib import Path
import time
from typing import Any
from uuid import uuid4

from PySide6.QtCore import QTimer, Qt, Slot
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .config_store import (
    AutoPackConfigStore,
    default_config_values,
    export_config_file,
    import_config_file,
)
from .decision import validate_pipeline_steps
from .default_preset import PresetDialog, reference_api
from .flowchart_widget import FlowchartWidget
from .models import (
    DEFAULT_MIN_FREE_DISK_GB,
    DEFAULT_SLIM_MODE,
    NodeStatus,
    PackMode,
    PipelineConfig,
    SLIM_MODE_DESCRIPTIONS,
    SLIM_MODE_LABELS,
    SlimMode,
    StepId,
    normalize_slim_mode,
    publication_preset,
    resolve_oss_publish_targets,
    serialize_enabled_steps,
)
from .orchestrator import AutoPackOrchestrator
from .timing_estimator import PipelineTimingPlan, StepTimingPlan, compute_live_progress
from .timing_progress_widget import TimingProgressWidget

# 状态展示映射：(中文标签, 前景文字色, 左侧强调边框色)
_STATUS_ZH: dict[NodeStatus, tuple[str, str, str]] = {
    NodeStatus.PENDING: ("等待执行", "#9aa7b8", "#3d444d"),
    NodeStatus.RUNNING: ("执行中", "#58a6ff", "#4f9cff"),
    NodeStatus.SUCCESS: ("已成功", "#56d364", "#3fb950"),
    NodeStatus.PAUSED: ("已暂停", "#f2cc60", "#e4ae52"),
    NodeStatus.FAILED: ("已失败", "#ff7b72", "#f85149"),
    NodeStatus.SKIPPED: ("已跳过", "#8b949e", "#6e7681"),
}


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
        self._config_id: str = ""
        self._desired_oss_preset_id: str = ""
        self._desired_oss_preset_name: str = ""
        self._desired_vcs_profile_id: str = ""
        self._desired_vcs_profile_name: str = ""
        self._selected_step = StepId.PRE_CHECK
        self._shutting_down = False
        self._timing_plan: PipelineTimingPlan | None = None
        self._active_step: StepId | None = None
        self._active_step_started_mono: float | None = None
        self._active_sub_progress: dict[str, Any] | None = None
        self._reported_progress = None
        self._last_result_continuable: bool = False
        self._timing_timer = QTimer(self)
        self._timing_timer.setInterval(200)
        self._timing_timer.timeout.connect(self._on_timing_tick)
        self._build_ui()
        self._connect_signals()
        self._refresh_configs(self.store.last_config_id)
        self.refresh_presets()
        self.refresh_profiles()
        if self.store.storage_error:
            self._set_status_text("自动打包配置文件损坏，原文件已保留，请先修复或移走后再保存。")
        # 插件启动顺序不确定，延迟一帧再次刷新外部服务依赖（OSS 预设 / VCS 配置）。
        QTimer.singleShot(0, self._refresh_dependencies)

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(12, 12, 12, 12)

        # 顶部自动打包配置工具栏（对标 OSS 发布管理顶部预设栏）
        config_bar = QHBoxLayout()
        config_bar.addWidget(QLabel("自动打包配置"))
        self.config_combo = QComboBox()
        config_bar.addWidget(self.config_combo, 1)
        self.new_config_button = QPushButton("新建配置")
        self.from_default_button = QPushButton("从默认预设创建")
        self.edit_default_button = QPushButton("编辑默认预设")
        self.save_config_button = QPushButton("保存配置")
        self.export_config_button = QPushButton("另存为配置…")
        self.import_config_button = QPushButton("从文件读取配置…")
        self.delete_config_button = QPushButton("删除配置")
        self.config_buttons = [
            self.new_config_button,
            self.from_default_button,
            self.edit_default_button,
            self.save_config_button,
            self.export_config_button,
            self.import_config_button,
            self.delete_config_button,
        ]
        for button in self.config_buttons:
            config_bar.addWidget(button)
        root_layout.addLayout(config_bar)

        config_box = QGroupBox("打包配置")
        form = QFormLayout(config_box)

        self.config_name_edit = QLineEdit()
        self.config_name_edit.setPlaceholderText("留空保存时默认使用所选 OSS 预设名称")
        form.addRow("配置名称", self.config_name_edit)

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

        precheck_row = QHBoxLayout()
        self.min_disk_spin = QSpinBox()
        self.min_disk_spin.setRange(0, 100000)
        self.min_disk_spin.setSingleStep(10)
        self.min_disk_spin.setSuffix(" GB")
        self.min_disk_spin.setValue(DEFAULT_MIN_FREE_DISK_GB)
        self.min_disk_spin.setToolTip("前置检查要求的最小硬盘剩余空间（默认 200 GB，设为 0 表示跳过检查）")
        self.min_disk_hint = QLabel("硬盘剩余空间低于此值时中断并弹窗提示（默认 200 GB，0 为跳过检查）")
        self.min_disk_hint.setWordWrap(True)
        self.min_disk_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        precheck_row.addWidget(self.min_disk_spin)
        precheck_row.addWidget(self.min_disk_hint, 1)
        form.addRow("前置检查（磁盘空间）", precheck_row)

        self.publish_combo = QComboBox()
        self.publish_combo.addItems(["测试发布（仅本地）", "正式发布（本地 + 远端）"])
        form.addRow("发布模式", self.publish_combo)
        aux_row = QHBoxLayout()
        aux_row.setContentsMargins(0, 0, 0, 0)
        aux_row.setSpacing(16)
        self.auto_continue_check = QCheckBox("打包预览后自动继续执行打包")
        self.auto_continue_check.setChecked(True)
        self.project_pull_only_check = QCheckBox("项目仓库仅拉取不提交")
        self.project_pull_only_check.setChecked(True)
        self.project_pull_only_check.setToolTip(
            "默认开启：步骤 3 同步项目 SVN 仓库时忽略普通本地未提交改动并直接拉取远端更新，不执行提交；遇 SVN 冲突仍会暂停等待人工解决（取消勾选则在存在本地改动时暂停拦截）"
        )
        aux_row.addWidget(self.auto_continue_check)
        aux_row.addWidget(self.project_pull_only_check)
        aux_row.addStretch(1)
        form.addRow("辅助选项", aux_row)
        root_layout.addWidget(config_box)

        self.service_notice = QLabel()
        self.service_notice.setWordWrap(True)
        self.service_notice.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.service_notice.setStyleSheet("color: #e4ae52;")
        root_layout.addWidget(self.service_notice)

        # 顶部大字状态卡片（替代原底部小字详情区与刷屏状态栏，详细过程日志只输出在右侧日志窗口）
        self.status_card = QFrame(self)
        self.status_card.setObjectName("autoPackStatusCard")
        status_card_layout = QVBoxLayout(self.status_card)
        status_card_layout.setContentsMargins(14, 10, 14, 10)
        status_card_layout.setSpacing(6)

        status_top_row = QHBoxLayout()
        status_top_row.setContentsMargins(0, 0, 0, 0)
        status_top_row.setSpacing(10)

        self.status_title_label = QLabel("就绪", self.status_card)
        self.status_title_label.setStyleSheet("color: #f0f6fc; font-size: 18px; font-weight: 700; background: transparent;")
        status_top_row.addWidget(self.status_title_label, 1)

        self.status_badge_label = QLabel("就绪", self.status_card)
        self.status_badge_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        status_top_row.addWidget(self.status_badge_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.open_svn_button = QPushButton("打开 SVN 仓库检查窗口", self.status_card)
        self.open_svn_button.setEnabled(False)
        status_top_row.addWidget(self.open_svn_button, 0, Qt.AlignmentFlag.AlignVCenter)
        status_card_layout.addLayout(status_top_row)

        self.status_label = QLabel("请选择配置后点击「一键开始打包」，详细日志请在右侧日志窗口查看", self.status_card)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.status_label.setMinimumWidth(0)
        self.status_label.setStyleSheet("color: #9aa7b8; font-size: 13px; background: transparent;")
        status_card_layout.addWidget(self.status_label)
        self._apply_status_card_theme("#9aa7b8", "#3d444d")
        root_layout.addWidget(self.status_card)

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

        self.timing_widget = TimingProgressWidget(self)
        self.progress = self.timing_widget.progress_bar
        root_layout.addWidget(self.timing_widget)

        flow_header = QHBoxLayout()
        flow_hint = QLabel("执行步骤（勾选执行，未勾选跳过；10 按 OSS 预设存储目标决定上传；11 按下方瘦身配置执行）")
        flow_hint.setStyleSheet("color: #9aa7b8;")
        self.select_all_steps_button = QPushButton("全部勾选")
        self.select_all_steps_button.setToolTip("勾选全部步骤（含步骤 11 项目瘦身）")
        flow_header.addWidget(flow_hint, 1)
        flow_header.addWidget(self.select_all_steps_button)
        root_layout.addLayout(flow_header)

        self.flowchart = FlowchartWidget()
        root_layout.addWidget(self.flowchart, 1)

        # 下方任务 11 项目瘦身配置区（三选一）
        slim_box = QGroupBox("步骤 11 · 打包后项目瘦身配置（勾选步骤 11 时生效）")
        slim_layout = QVBoxLayout(slim_box)
        slim_layout.setContentsMargins(10, 6, 10, 8)
        slim_layout.setSpacing(4)
        slim_radio_row = QHBoxLayout()
        slim_radio_row.setSpacing(14)
        self.slim_mode_group = QButtonGroup(self)
        self.slim_saved_only_radio = QRadioButton(SLIM_MODE_LABELS[SlimMode.SAVED_ONLY])
        self.slim_keep_svn_radio = QRadioButton(SLIM_MODE_LABELS[SlimMode.KEEP_SVN_ONLY])
        self.slim_remove_all_radio = QRadioButton(SLIM_MODE_LABELS[SlimMode.REMOVE_ALL])
        self._slim_mode_buttons: dict[SlimMode, QRadioButton] = {
            SlimMode.SAVED_ONLY: self.slim_saved_only_radio,
            SlimMode.KEEP_SVN_ONLY: self.slim_keep_svn_radio,
            SlimMode.REMOVE_ALL: self.slim_remove_all_radio,
        }
        for mode, radio in self._slim_mode_buttons.items():
            radio.setToolTip(SLIM_MODE_DESCRIPTIONS[mode])
            self.slim_mode_group.addButton(radio)
            slim_radio_row.addWidget(radio)
        slim_radio_row.addStretch(1)
        slim_layout.addLayout(slim_radio_row)

        self.slim_mode_hint = QLabel()
        self.slim_mode_hint.setWordWrap(True)
        self.slim_mode_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.slim_mode_hint.setStyleSheet("color: #9aa7b8; font-size: 12px;")
        slim_layout.addWidget(self.slim_mode_hint)
        self.set_slim_mode(DEFAULT_SLIM_MODE)
        root_layout.addWidget(slim_box)

    def _connect_signals(self) -> None:
        self.from_default_button.clicked.connect(lambda: self._open_default_dialog(False))
        self.edit_default_button.clicked.connect(lambda: self._open_default_dialog(True))
        self.config_combo.currentIndexChanged.connect(self._select_config)
        self.new_config_button.clicked.connect(self.new_config)
        self.save_config_button.clicked.connect(self.save_config)
        self.export_config_button.clicked.connect(self.export_config)
        self.import_config_button.clicked.connect(self.import_config)
        self.delete_config_button.clicked.connect(self.delete_config)
        self.select_all_steps_button.clicked.connect(lambda: self.flowchart.set_all_steps_enabled(True))
        self.quick_init_button.clicked.connect(self.quick_init_preset)
        self.preset_refresh.clicked.connect(self.refresh_presets)
        self.profile_refresh.clicked.connect(self.refresh_profiles)
        self.publish_combo.currentIndexChanged.connect(self._update_preset_summary)
        self.preset_combo.currentIndexChanged.connect(self._preset_changed)
        self.profile_combo.currentIndexChanged.connect(self._profile_changed)
        self.start_button.clicked.connect(self.start_pipeline)
        self.continue_button.clicked.connect(self.continue_pipeline)
        self.diagnostic_button.clicked.connect(self.run_diagnostic)
        self.cancel_button.clicked.connect(self.cancel_pipeline)
        self.flowchart.node_selected.connect(self._select_step)
        self.flowchart.step_toggled.connect(self._on_step_toggled)
        self.slim_mode_group.buttonClicked.connect(self._on_slim_mode_changed)
        self.open_svn_button.clicked.connect(self._open_repo_checker)
        self.orchestrator.step_updated.connect(self._step_updated)
        self.orchestrator.step_progress.connect(self._step_progress)
        self.orchestrator.plan_updated.connect(self._plan_updated)
        self.orchestrator.log_message.connect(self._log)
        self.orchestrator.completed.connect(self._completed)
        self.orchestrator.running_changed.connect(self._running_changed)
        self.orchestrator.first_pack_confirmation_requested.connect(self._on_first_pack_confirmation_requested)
        self.orchestrator._first_pack_ui_attached = True

    def _open_default_dialog(self, edit: bool) -> None:
        self.refresh_profiles()
        dialog = PresetDialog(self, edit=edit)
        dialog.exec()
        dialog.deleteLater()

    def _service(self, name: str):
        try:
            return self.context.get_service(name)
        except Exception:
            return None

    def _refresh_dependencies(self) -> None:
        self.refresh_presets()
        self.refresh_profiles()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._shutting_down and not self.orchestrator.running:
            self._refresh_dependencies()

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

    # ---------- 步骤 11 项目瘦身模式读写 ----------

    def selected_slim_mode(self) -> SlimMode:
        for mode, radio in self._slim_mode_buttons.items():
            if radio.isChecked():
                return mode
        return DEFAULT_SLIM_MODE

    def set_slim_mode(self, mode: SlimMode | str | None) -> None:
        resolved = normalize_slim_mode(mode)
        radio = self._slim_mode_buttons[resolved]
        radio.setChecked(True)
        self.slim_mode_hint.setText(SLIM_MODE_DESCRIPTIONS[resolved])

    def _on_slim_mode_changed(self, _button=None) -> None:
        mode = self.selected_slim_mode()
        self.slim_mode_hint.setText(SLIM_MODE_DESCRIPTIONS[mode])
        if self._selected_step == StepId.SLIM:
            self._select_step(int(StepId.SLIM))

    # ---------- 自动打包配置管理（新建 / 保存 / 另存为 / 读取 / 删除） ----------

    def _reset_config_fields(self) -> None:
        defaults = default_config_values()
        self.config_name_edit.setText(defaults["config_name"])
        self._desired_oss_preset_id = defaults["oss_preset_id"]
        self._desired_oss_preset_name = defaults["oss_preset_name"]
        self._desired_vcs_profile_id = defaults["vcs_profile_id"]
        self._desired_vcs_profile_name = defaults["vcs_profile_name"]
        self.min_disk_spin.setValue(int(defaults["min_free_disk_gb"]))
        self.auto_continue_check.setChecked(bool(defaults["auto_continue_after_preview"]))
        self.publish_combo.setCurrentIndex(int(defaults["publish_online"]))
        self.project_pull_only_check.setChecked(bool(defaults["project_pull_only"]))
        self.flowchart.set_enabled_steps(defaults["enabled_steps"])
        self.set_slim_mode(defaults["slim_mode"])

    def _apply_config_dict(self, cfg: dict[str, Any]) -> list[str]:
        """将配置字典回填到界面控件，返回跨机匹配缺失时的提示列表。"""
        warnings: list[str] = []
        self.config_name_edit.setText(str(cfg.get("config_name") or ""))
        self.min_disk_spin.setValue(int(cfg.get("min_free_disk_gb", DEFAULT_MIN_FREE_DISK_GB)))
        self.auto_continue_check.setChecked(bool(cfg.get("auto_continue_after_preview", True)))
        self.publish_combo.setCurrentIndex(int(cfg.get("publish_online", False)))
        self.project_pull_only_check.setChecked(bool(cfg.get("project_pull_only", True)))
        self.flowchart.set_enabled_steps(cfg.get("enabled_steps"))
        self.set_slim_mode(cfg.get("slim_mode", DEFAULT_SLIM_MODE.value))

        self._desired_oss_preset_id = str(cfg.get("oss_preset_id") or "")
        self._desired_oss_preset_name = str(cfg.get("oss_preset_name") or "")
        self._desired_vcs_profile_id = str(cfg.get("vcs_profile_id") or "")
        self._desired_vcs_profile_name = str(cfg.get("vcs_profile_name") or "")

        if self._presets:
            oss_msg = self._apply_preset_selection(self._desired_oss_preset_id, self._desired_oss_preset_name)
            if oss_msg:
                warnings.append(oss_msg)
        if self.profile_combo.count() > 0:
            vcs_msg = self._apply_profile_selection(self._desired_vcs_profile_id, self._desired_vcs_profile_name)
            if vcs_msg:
                warnings.append(vcs_msg)
        self._update_preset_summary()
        self._update_profile_summary()
        return warnings

    def _current_config_dict(self) -> dict[str, Any]:
        preset = self._selected_preset()
        preset_id = str(self.preset_combo.currentData() or self._desired_oss_preset_id or "")
        preset_name = (
            str(preset.get("preset_name") or preset.get("name") or "")
            if preset
            else (self.preset_combo.currentText().strip() if self.preset_combo.currentIndex() >= 0 else self._desired_oss_preset_name)
        )
        profile_id = str(self.profile_combo.currentData() or "")
        profile = next((row for row in self._profiles if row.get("id") == profile_id), None)
        profile_name = str(profile.get("name") or "") if profile else (self._desired_vcs_profile_name if not self._profiles and profile_id else "")

        return {
            "id": self._config_id or uuid4().hex,
            "config_name": self.config_name_edit.text().strip(),
            "oss_preset_id": preset_id,
            "oss_preset_name": preset_name,
            "vcs_profile_id": profile_id,
            "vcs_profile_name": profile_name,
            "min_free_disk_gb": max(0, int(self.min_disk_spin.value())),
            "auto_continue_after_preview": self.auto_continue_check.isChecked(),
            "publish_online": self.publish_combo.currentIndex() == 1,
            "project_pull_only": self.project_pull_only_check.isChecked(),
            "enabled_steps": serialize_enabled_steps(self.flowchart.enabled_steps()),
            "slim_mode": self.selected_slim_mode().value,
        }

    def _refresh_configs(self, selected: str | None = None) -> None:
        self.config_combo.blockSignals(True)
        self.config_combo.clear()
        self.config_combo.addItem("未保存配置", "")
        for cfg in self.store.configs:
            self.config_combo.addItem(str(cfg.get("config_name") or cfg["id"]), cfg["id"])
        target_id = selected if selected is not None else self.store.last_config_id
        index = self.config_combo.findData(target_id)
        if index < 0:
            index = 0
        self.config_combo.setCurrentIndex(index)
        self.config_combo.blockSignals(False)
        self._select_config(index, persist_last=False)

    @Slot(int)
    def _select_config(self, index: int, *, persist_last: bool = True) -> None:
        selected_id = str(self.config_combo.itemData(index) or "")
        cfg = self.store.get_config(selected_id)
        if not cfg:
            self._config_id = ""
            self._reset_config_fields()
            self._update_preset_summary()
            self._update_profile_summary()
            self._sync_action_buttons()
            if persist_last:
                self.store.set_last_config_id("")
            return
        self._config_id = cfg["id"]
        self._apply_config_dict(cfg)
        self._sync_action_buttons()
        if persist_last:
            self.store.set_last_config_id(cfg["id"])

    @Slot()
    def new_config(self) -> None:
        self.config_combo.blockSignals(True)
        self.config_combo.setCurrentIndex(0)
        self.config_combo.blockSignals(False)
        self._reset_config_fields()
        self._config_id = uuid4().hex
        self.delete_config_button.setEnabled(False)
        self._update_preset_summary()
        self._update_profile_summary()
        self._set_status_text("已新建自动打包配置（默认勾选步骤 0~10，步骤 11 默认不勾选），填写并调整后点击「保存配置」持久化。")

    @Slot()
    def save_config(self) -> None:
        original_configs = list(self.store.configs)
        original_last_id = self.store.last_config_id
        try:
            preset = self._selected_preset()
            fallback_name = str(preset.get("preset_name") or preset.get("name") or "").strip() if preset else ""
            if not self.config_name_edit.text().strip():
                self.config_name_edit.setText(fallback_name or "未命名配置")
            cfg = self._current_config_dict()
            self._config_id = cfg["id"]
            self.store.configs = [c for c in self.store.configs if c["id"] != cfg["id"]] + [cfg]
            self.store.last_config_id = cfg["id"]
            self.store.save()
            self._refresh_configs(cfg["id"])
            self._set_status_text(f"自动打包配置「{cfg['config_name']}」已保存。")
        except (ValueError, OSError) as exc:
            self.store.configs = original_configs
            self.store.last_config_id = original_last_id
            QMessageBox.warning(self, "保存配置失败", str(exc))
            self._set_status_text(f"保存配置失败：{exc}")

    @Slot()
    def export_config(self) -> None:
        cfg = self._current_config_dict()
        preset = self._selected_preset()
        base_name = cfg["config_name"] or cfg["oss_preset_name"] or "auto_pack"
        root = str(preset.get("project_root") or "").strip()
        default_name = str(Path(root) / f"{base_name}.auto_pack.json") if root else f"{base_name}.auto_pack.json"
        filename, _ = QFileDialog.getSaveFileName(self, "另存为自动打包配置", default_name, "JSON (*.json)")
        if not filename:
            return
        try:
            export_config_file(filename, cfg)
            self._set_status_text("自动打包配置已导出到文件（未改动本地配置列表）。")
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "另存为配置失败", str(exc))
            self._set_status_text(f"另存为配置失败：{exc}")

    @Slot()
    def import_config(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "从文件读取自动打包配置", "", "JSON (*.json)")
        if not filename:
            return
        try:
            loaded = import_config_file(filename)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "读取配置失败", str(exc))
            self._set_status_text(f"读取配置失败：{exc}")
            return
        self.config_combo.blockSignals(True)
        self.config_combo.setCurrentIndex(0)
        self.config_combo.blockSignals(False)
        self._config_id = ""
        self.delete_config_button.setEnabled(False)
        notes = self._apply_config_dict(loaded)
        if notes:
            self._set_status_text(f"配置已读取（{'；'.join(notes)}）；如需持久化到本地列表请点击「保存配置」。")
        else:
            self._set_status_text("自动打包配置已读取，如需持久化到本地列表请点击「保存配置」。")

    @Slot()
    def delete_config(self) -> None:
        if not self._config_id or self.store.get_config(self._config_id) is None:
            return
        original_configs = list(self.store.configs)
        original_last_id = self.store.last_config_id
        try:
            self.store.configs = [c for c in self.store.configs if c["id"] != self._config_id]
            self.store.last_config_id = ""
            self.store.save()
            self._config_id = ""
            self._refresh_configs("")
            self._set_status_text("已删除当前自动打包配置。")
        except (ValueError, OSError) as exc:
            self.store.configs = original_configs
            self.store.last_config_id = original_last_id
            QMessageBox.warning(self, "删除配置失败", str(exc))
            self._set_status_text(f"删除配置失败：{exc}")

    # ---------- OSS 预设与版本控制配置下拉刷新 ----------

    def _apply_preset_selection(self, target_id: str, target_name: str = "") -> str:
        self.preset_combo.blockSignals(True)
        try:
            if target_id:
                index = self.preset_combo.findData(target_id)
                if index >= 0:
                    self.preset_combo.setCurrentIndex(index)
                    return ""
            if target_name:
                target_norm = target_name.strip().casefold()
                for idx in range(self.preset_combo.count()):
                    if self.preset_combo.itemText(idx).strip().casefold() == target_norm:
                        self.preset_combo.setCurrentIndex(idx)
                        return ""
                return f"本机未找到关联的 OSS 预设「{target_name}」，请重新选择"
            return ""
        finally:
            self.preset_combo.blockSignals(False)

    def _apply_profile_selection(self, target_id: str, target_name: str = "") -> str:
        self.profile_combo.blockSignals(True)
        try:
            if not target_id and not target_name:
                self.profile_combo.setCurrentIndex(0)
                return ""
            if target_id:
                index = self.profile_combo.findData(target_id)
                if index >= 0:
                    self.profile_combo.setCurrentIndex(index)
                    return ""
            if target_name:
                target_norm = target_name.strip().casefold()
                for idx in range(1, self.profile_combo.count()):
                    if self.profile_combo.itemText(idx).strip().casefold() == target_norm:
                        self.profile_combo.setCurrentIndex(idx)
                        return ""
                self.profile_combo.setCurrentIndex(0)
                return f"本机未找到关联的版本控制配置「{target_name}」"
            self.profile_combo.setCurrentIndex(0)
            return ""
        finally:
            self.profile_combo.blockSignals(False)

    def refresh_presets(self) -> None:
        service = self._service("oss.publisher")
        self.from_default_button.setVisible(reference_api(service) is not None)
        current_selected_id = str(self.preset_combo.currentData() or "")
        self._presets = list(self._call(service, "list_presets") or [])
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        for preset in self._presets:
            self.preset_combo.addItem(
                str(preset.get("preset_name") or preset.get("name") or preset.get("id") or "未命名预设"),
                str(preset.get("id") or ""),
            )
        target_id = self._desired_oss_preset_id or current_selected_id or str(self._call(service, "get_last_preset_id") or "")
        self.preset_combo.blockSignals(False)
        if self._presets:
            self._apply_preset_selection(target_id, self._desired_oss_preset_name)
        if service is None:
            self.service_notice.setText("未检测到 OSS 发布管理插件，无法执行一键打包")
        else:
            if self.store.storage_error:
                self.service_notice.setText("自动打包配置文件损坏，原文件已保留。请修复或移走后重新打开页面；当前仍可手动配置并运行。")
            else:
                self.service_notice.setText("")
        self._sync_action_buttons()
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
        preset_name = str(preset.get("preset_name") or "") if isinstance(preset, dict) else ""
        if preset_id:
            self._desired_oss_preset_id = preset_id
            self._desired_oss_preset_name = preset_name
        self.refresh_presets()
        if preset_id:
            idx = self.preset_combo.findData(preset_id)
            if idx >= 0:
                self.preset_combo.setCurrentIndex(idx)
        if preset_name and not self.config_name_edit.text().strip():
            self.config_name_edit.setText(preset_name)
        local_dir = str((created or {}).get("local_store_dir") or "") if isinstance(created, dict) else ""
        if local_dir:
            self._set_status_text(f"已一键初始化配置「{preset_name}」（本地存储：{local_dir}）")
        else:
            self._set_status_text(f"已一键初始化配置「{preset_name}」（提示：未检测到 LOCAPACHPATH）")

    def refresh_profiles(self) -> None:
        service = self._service("vcs.profiles")
        current_selected_id = str(self.profile_combo.currentData() or "")
        self._profiles = list(self._call(service, "list_profiles") or [])
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        self.profile_combo.addItem("（不额外同步外部仓库）", "")
        for profile in self._profiles:
            self.profile_combo.addItem(
                str(profile.get("name") or profile.get("id") or "未命名配置"),
                str(profile.get("id") or ""),
            )
        target_id = self._desired_vcs_profile_id or current_selected_id
        self.profile_combo.blockSignals(False)
        self._apply_profile_selection(target_id, self._desired_vcs_profile_name)
        if service is None:
            self.profile_summary.setText("未启用版本控制插件，将跳过外部仓库同步")
        self._sync_action_buttons()
        self._update_profile_summary()

    def _selected_preset(self) -> dict[str, Any]:
        preset_id = self.preset_combo.currentData()
        row = next((row for row in self._presets if row.get("id") == preset_id), {})
        return publication_preset(row, self.publish_combo.currentIndex() == 1)

    def _resolve_latest_preset(self) -> dict[str, Any]:
        """重新从 OSS 服务同步当前选中预设的最新配置，避免校验与启动读到过期缓存。"""
        if not self.orchestrator.running:
            self.refresh_presets()
        preset = self._selected_preset()
        if not preset:
            return {}
        preset_id = str(preset.get("id") or "").strip()
        if preset_id:
            fresh = self._call(self._service("oss.publisher"), "get_preset", preset_id)
            if isinstance(fresh, dict) and fresh:
                return publication_preset(fresh, self.publish_combo.currentIndex() == 1)
        return preset

    @staticmethod
    def _format_publish_targets(preset: dict[str, Any]) -> str:
        enable_local, enable_cloud = resolve_oss_publish_targets(preset)
        if enable_local and enable_cloud:
            return "本地 + 云端存储"
        if enable_local:
            return "仅本地存储"
        if enable_cloud:
            return "仅云端存储"
        return "未勾选（10 将跳过上传）"

    def _update_preset_summary(self) -> None:
        preset = self._selected_preset()
        if not preset:
            self.preset_summary.setText("未选择预设")
            return
        oss = self._service("oss.publisher")
        state = self._call(oss, "inspect_preset_summary", preset) or self._call(oss, "inspect_project_state", preset) or {}
        svn = str(preset.get("svn_url") or state.get("svn_url") or "未填写")
        root = str(preset.get("project_root") or "未填写")
        engine = str(preset.get("engine_dir") or state.get("engine", {}).get("version") or state.get("engine_association") or "自动匹配")
        version = str(state.get("manifest", {}).get("version") or "1.00")
        pub_targets = self._format_publish_targets(preset)
        self.preset_summary.setText(
            f"SVN：{svn}  |  工程：{root}  |  引擎：{engine}  |  当前版本：{version}  |  发布目标：{pub_targets}"
        )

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
        self._desired_oss_preset_id = str(self.preset_combo.currentData() or "")
        preset = self._selected_preset()
        self._desired_oss_preset_name = str(preset.get("preset_name") or preset.get("name") or "") if preset else ""
        self._update_preset_summary()
        self._update_profile_summary()

    def _profile_changed(self, _index: int) -> None:
        self._desired_vcs_profile_id = str(self.profile_combo.currentData() or "")
        profile = next((row for row in self._profiles if row.get("id") == self._desired_vcs_profile_id), None)
        self._desired_vcs_profile_name = str(profile.get("name") or "") if profile else ""
        self._update_profile_summary()

    @Slot(int, bool)
    def _on_step_toggled(self, step: int, _checked: bool) -> None:
        if StepId(step) == self._selected_step:
            self._select_step(step)

    def _config(self) -> PipelineConfig:
        enabled_steps = self.flowchart.enabled_steps()
        mode = PackMode.PUBLISH if enabled_steps.get(StepId.PUBLISH, True) else PackMode.LOCAL
        min_free_disk_gb = max(0, int(self.min_disk_spin.value()))
        return PipelineConfig(
            preset_id=str(self.preset_combo.currentData() or ""),
            vcs_profile_id=str(self.profile_combo.currentData() or ""),
            pack_mode=mode,
            auto_continue_after_preview=self.auto_continue_check.isChecked(),
            project_pull_only=self.project_pull_only_check.isChecked(),
            min_free_disk_gb=min_free_disk_gb,
            enabled_steps=enabled_steps,
            slim_mode=self.selected_slim_mode(),
        )

    def _validate_before_start(self, preset: dict[str, Any], config: PipelineConfig) -> bool:
        """在开始打包前校验勾选步骤的前置依赖，发现问题弹窗提示。"""
        state = self._call(self._service("oss.publisher"), "inspect_project_state", preset) or {}
        report = validate_pipeline_steps(config.enabled_steps, preset, state, slim_mode=config.slim_mode)
        if report.has_blocking:
            lines = ["检测到以下必须修正的步骤依赖问题：", ""]
            for idx, item in enumerate(report.blocking, start=1):
                lines.append(f"{idx}. {item}")
            if report.has_warnings:
                lines.append("")
                lines.append("其他风险提示：")
                for item in report.warnings:
                    lines.append(f"• {item}")
            QMessageBox.warning(self, "步骤配置检查未通过", "\n".join(lines))
            return False
        if report.has_warnings:
            lines = ["检测到以下前置步骤风险提示：", ""]
            for idx, item in enumerate(report.warnings, start=1):
                lines.append(f"{idx}. {item}")
            lines.append("")
            lines.append("是否仍要按当前步骤勾选继续执行？")
            reply = QMessageBox.question(
                self,
                "步骤依赖风险提示",
                "\n".join(lines),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            return reply == QMessageBox.StandardButton.Yes
        return True

    def _apply_status_card_theme(self, text_color: str, accent_color: str) -> None:
        self.status_card.setStyleSheet(
            "QFrame#autoPackStatusCard { background: #161b22; border: 1px solid #30363d; "
            f"border-left: 4px solid {accent_color}; border-radius: 6px; }}"
        )
        self.status_badge_label.setStyleSheet(
            f"QLabel {{ color: {text_color}; background: rgba(255, 255, 255, 0.06); "
            f"border: 1px solid {accent_color}; border-radius: 10px; "
            "padding: 2px 10px; font-size: 13px; font-weight: 700; }}"
        )

    def _update_status_card(
        self,
        title: str,
        badge_text: str,
        text_color: str,
        accent_color: str,
        detail_text: str,
    ) -> None:
        self.status_title_label.setText(title)
        self.status_badge_label.setText(badge_text)
        self._apply_status_card_theme(text_color, accent_color)
        self._set_status_text(detail_text)

    def _set_status_text(self, text: str) -> None:
        raw = str(text or "").replace("\r", " ").replace("\n", " ").strip()
        self.status_label.setToolTip(raw)
        width = max(self.status_label.width(), 120)
        elided = self.status_label.fontMetrics().elidedText(raw, Qt.TextElideMode.ElideRight, width)
        self.status_label.setText(elided)

    def _sync_action_buttons(self) -> None:
        """单一真源：根据 orchestrator 运行态、暂停态与依赖服务统一同步全部操作按钮与编辑控件状态。"""
        running = bool(self.orchestrator.running or self.orchestrator.thread is not None)
        paused = bool(self.orchestrator.paused)
        remote_paused = bool(paused and self.orchestrator._is_last_unattended())
        has_oss = self._service("oss.publisher") is not None
        has_vcs = self._service("vcs.profiles") is not None
        has_presets = bool(self._presets)

        self.config_combo.setEnabled(not running)
        for button in self.config_buttons:
            if button is self.delete_config_button:
                button.setEnabled(not running and bool(self._config_id and self.store.get_config(self._config_id)))
            else:
                button.setEnabled(not running)
        self.select_all_steps_button.setEnabled(not running)
        self.auto_continue_check.setEnabled(not running)
        self.publish_combo.setEnabled(not running)
        self.project_pull_only_check.setEnabled(not running)
        self.flowchart.set_editing_enabled(not running)
        for radio in self._slim_mode_buttons.values():
            radio.setEnabled(not running)
        self.quick_init_button.setEnabled(not running and has_oss)
        self.profile_combo.setEnabled(not running and has_vcs)

        # 远程暂停时保留「一键开始打包」可点击（点击后弹窗二次确认先取消远程任务再切换手动打包），
        # 禁用「仅预检诊断」防止切页 refresh_presets() 误亮。
        self.start_button.setEnabled(not running and has_oss and has_presets)
        self.start_button.setToolTip(
            "当前有远程任务处于暂停态，点击后可确认先取消远程任务并改用手动打包"
            if remote_paused
            else ""
        )
        self.diagnostic_button.setEnabled(not running and not remote_paused and has_oss and has_presets)
        self.cancel_button.setEnabled(running or paused)

        if remote_paused:
            self.continue_button.setText("继续远程任务")
            self.cancel_button.setText("取消远程任务")
        else:
            self.continue_button.setText("从当前步继续")
            self.cancel_button.setText("取消任务")

        if running:
            self.continue_button.setEnabled(False)
        elif remote_paused:
            self.continue_button.setEnabled(True)
        else:
            self.continue_button.setEnabled(bool(self.orchestrator.pipeline is not None and self._last_result_continuable))

    @Slot()
    def start_pipeline(self) -> None:
        if self.orchestrator.paused and self.orchestrator._is_last_unattended():
            reply = QMessageBox.question(
                self,
                "远程任务已暂停",
                "当前存在已暂停的远程无人值守任务。\n\n"
                "是否先取消远程任务（向 ERP 回报失败并释放锁），并改用当前配置执行手动打包？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self._sync_action_buttons()
                return
            if not self.orchestrator.abort_paused_remote("用户取消已暂停的远程任务并切换为手动打包"):
                QMessageBox.warning(self, "无法取消远程任务", "当前无法取消已暂停的远程任务，请稍后重试。")
                self._sync_action_buttons()
                return
        preset = self._resolve_latest_preset()
        if not preset:
            self._show_interrupt_dialog({
                "ok": False,
                "status": NodeStatus.FAILED.value,
                "message": "未选择有效的 OSS 打包配置（预设），无法启动自动打包",
            })
            return
        config = self._config()
        if not self._validate_before_start(preset, config):
            return
        if not self.orchestrator.start(preset, config):
            QMessageBox.warning(
                self,
                "无法启动自动打包",
                "当前已有任务正在运行或远程任务尚未释放，无法启动新的自动打包任务。",
            )
            self._sync_action_buttons()
            return
        self._last_result_continuable = False
        self.flowchart.reset()
        self._reset_timing_ui()
        self._update_status_card("准备自动打包…", "启动中", "#58a6ff", "#4f9cff", "正在初始化任务并计算各步骤预计耗时…")
        self._sync_action_buttons()

    @Slot()
    def continue_pipeline(self) -> None:
        if self.orchestrator.paused and self.orchestrator._is_last_unattended():
            if not self.orchestrator.continue_current():
                QMessageBox.warning(
                    self,
                    "无法继续远程任务",
                    "当前远程任务状态不可继续，请检查任务状态或点击「取消远程任务」。",
                )
                self._sync_action_buttons()
                return
            self._last_result_continuable = False
            self._update_status_card("继续执行远程打包…", "启动中", "#58a6ff", "#4f9cff", "正在继续执行已暂停的远程自动打包任务…")
            self._sync_action_buttons()
            return
        preset = self._resolve_latest_preset() or self.orchestrator._last_preset
        if not preset:
            return
        config = self._config()
        if not self._validate_before_start(preset, config):
            return
        if not self.orchestrator.continue_current(config, preset=preset):
            QMessageBox.warning(
                self,
                "无法继续自动打包",
                "当前没有可续跑的任务上下文或已有任务正在运行。",
            )
            self._sync_action_buttons()
            return
        self._last_result_continuable = False
        self.flowchart.reset()
        self._reset_timing_ui()
        self._update_status_card("继续执行自动打包…", "启动中", "#58a6ff", "#4f9cff", "正在从断点续跑并同步各步骤状态…")
        self._sync_action_buttons()

    @Slot()
    def run_diagnostic(self) -> None:
        preset = self._resolve_latest_preset()
        if not preset:
            self._show_interrupt_dialog({
                "ok": False,
                "status": NodeStatus.FAILED.value,
                "message": "未选择有效的 OSS 打包配置（预设），无法执行预检诊断",
            })
            return
        config = self._config()
        if not self._validate_before_start(preset, config):
            return
        if not self.orchestrator.run_diagnostic(preset, config):
            QMessageBox.warning(
                self,
                "无法执行预检诊断",
                "当前已有任务正在运行或远程任务处于暂停态，无法执行预检诊断。",
            )
            self._sync_action_buttons()
            return
        self._last_result_continuable = False
        self.flowchart.reset()
        self._reset_timing_ui()
        self._update_status_card("预检诊断中…", "诊断中", "#58a6ff", "#4f9cff", "正在执行环境与依赖预检（不会触发真实构建与发布）…")
        self._sync_action_buttons()

    @Slot()
    def cancel_pipeline(self) -> None:
        self._update_status_card("正在取消任务…", "取消中", "#f2cc60", "#e4ae52", "正在安全中止当前执行步骤，请稍候…")
        self.orchestrator.cancel()

    @Slot(int)
    def _select_step(self, step: int) -> None:
        self._selected_step = StepId(step)
        enabled = self.flowchart.is_step_enabled(self._selected_step)
        enabled_text = "已勾选（执行）" if enabled else "未勾选（跳过）"
        state = self.orchestrator.pipeline.step_states.get(self._selected_step) if self.orchestrator.pipeline else None
        cur_status = state.status if state is not None else self.flowchart.status(self._selected_step)
        cur_msg = ((state.message if state is not None else "") or self.flowchart.message(self._selected_step)).strip()

        if cur_status == NodeStatus.PENDING and not enabled:
            badge_text, text_color, accent_color = _STATUS_ZH[NodeStatus.SKIPPED]
        else:
            badge_text, text_color, accent_color = _STATUS_ZH[cur_status]

        if cur_msg:
            summary_msg = cur_msg
        elif self._selected_step == StepId.SLIM:
            cur_mode = self.selected_slim_mode()
            summary_msg = f"瘦身模式：{SLIM_MODE_LABELS[cur_mode]}"
        elif cur_status == NodeStatus.PENDING:
            summary_msg = "尚未执行"
        else:
            summary_msg = badge_text

        title = f"步骤 {self._selected_step.display_code}. {self._selected_step.label}"
        self._update_status_card(
            title,
            badge_text,
            text_color,
            accent_color,
            f"勾选状态：{enabled_text}  |  {summary_msg}",
        )
        self.open_svn_button.setEnabled(self._selected_step == StepId.PROJECT_SYNC and self._service("vcs.checker") is not None)

    @Slot()
    def _open_repo_checker(self) -> None:
        checker = self._service("vcs.checker")
        preset = self._resolve_latest_preset()
        root = str(preset.get("project_root") or "")
        self._call(checker, "open_repo_checker", root, "项目工程", parent=self)

    def _reset_timing_ui(self) -> None:
        self._timing_timer.stop()
        self._timing_plan = None
        self._active_step = None
        self._active_step_started_mono = None
        self._active_sub_progress = None
        self.timing_widget.reset()
        self.flowchart.reset_timing()

    @Slot(dict)
    def _plan_updated(self, plan_dict: dict) -> None:
        steps_map: dict[StepId, StepTimingPlan] = {}
        for raw_key, raw_item in (plan_dict.get("steps") or {}).items():
            try:
                sid = StepId(int(raw_key))
            except (TypeError, ValueError):
                continue
            if isinstance(raw_item, dict):
                steps_map[sid] = StepTimingPlan(
                    step_id=sid,
                    enabled=bool(raw_item.get("enabled", True)),
                    sub_mode=str(raw_item.get("sub_mode") or ""),
                    planned_sec=float(raw_item.get("planned_sec") or 0.0),
                    source=str(raw_item.get("source") or "heuristic"),
                    reason=str(raw_item.get("reason") or ""),
                )
        self._timing_plan = PipelineTimingPlan(
            steps=steps_map,
            planned_total_sec=float(plan_dict.get("planned_total_sec") or 0.0),
            estimate_source=str(plan_dict.get("estimate_source") or "heuristic"),
            cook_asset_count=plan_dict.get("cook_asset_count"),
        )
        self.timing_widget.apply_plan(plan_dict)
        self.flowchart.apply_timing_plan(self._timing_plan)
        if self.orchestrator.running and not self._timing_timer.isActive():
            self._timing_timer.start()
        self._refresh_live_timing()

    @Slot(int, dict)
    def _step_progress(self, step: int, event: dict) -> None:
        try:
            sid = StepId(int(step))
        except (TypeError, ValueError):
            return
        if self._active_step == sid:
            self._active_sub_progress = dict(event)
            self._refresh_live_timing()

    @Slot()
    def _on_timing_tick(self) -> None:
        if not self.orchestrator.running:
            self._timing_timer.stop()
            return
        self._refresh_live_timing()

    def _refresh_live_timing(self) -> None:
        if self._timing_plan is None or self.orchestrator.pipeline is None:
            return
        cur_elapsed = 0.0
        if self._active_step is not None and self._active_step_started_mono is not None:
            cur_elapsed = max(0.0, time.monotonic() - self._active_step_started_mono)
        snapshot = compute_live_progress(
            self._timing_plan,
            self.orchestrator.pipeline.step_states,
            current_step=self._active_step,
            current_elapsed_sec=cur_elapsed,
            current_sub_progress=self._active_sub_progress,
        )
        self.timing_widget.apply_snapshot(snapshot)
        if snapshot.sub_progress_calibrated and self._active_sub_progress is not self._reported_progress:
            self._reported_progress = self._active_sub_progress
            self.orchestrator.calibrated.emit(snapshot.effective_planned_total_sec)
        cur_rem = (
            snapshot.current_step_planned_sec - snapshot.current_step_elapsed_sec
            if snapshot.current_step is not None and snapshot.current_step_planned_sec > 0.05
            else None
        )
        self.flowchart.update_total_timing(
            snapshot.actual_total_sec,
            snapshot.effective_planned_total_sec,
            is_overtime=snapshot.is_overtime,
            overtime_sec=snapshot.overtime_sec,
            current_step_remaining_sec=cur_rem,
            source_key="calibrated" if snapshot.sub_progress_calibrated else snapshot.estimate_source,
        )
        if self._active_step is not None:
            cur_state = self.orchestrator.pipeline.step_states.get(self._active_step)
            if cur_state is not None and cur_state.status == NodeStatus.RUNNING:
                planned_sec = cur_state.planned_seconds
                if (planned_sec is None or planned_sec <= 0.05) and self._timing_plan is not None:
                    step_plan = self._timing_plan.step_plan(self._active_step)
                    if step_plan is not None and step_plan.enabled:
                        planned_sec = step_plan.planned_sec
                self.flowchart.set_node_status(
                    self._active_step,
                    NodeStatus.RUNNING,
                    cur_state.message,
                    elapsed=cur_elapsed,
                    planned=planned_sec,
                )

    @Slot(int, str, dict)
    def _step_updated(self, step: int, status: str, details: dict) -> None:
        step_id = StepId(step)
        node_status = NodeStatus(status)
        elapsed = details.get("elapsed_seconds")
        planned = details.get("planned_seconds")
        planned_val = float(planned) if isinstance(planned, (int, float)) else None
        if (planned_val is None or planned_val <= 0.05) and self._timing_plan is not None:
            step_plan = self._timing_plan.step_plan(step_id)
            if step_plan is not None and step_plan.enabled:
                planned_val = step_plan.planned_sec
        if node_status == NodeStatus.RUNNING:
            self._active_step = step_id
            self._active_step_started_mono = details.get("started_at") or time.monotonic()
            self._active_sub_progress = None
            if not self._timing_timer.isActive():
                self._timing_timer.start()
        elif self._active_step == step_id:
            self._active_step = None
            self._active_step_started_mono = None
            self._active_sub_progress = None
        self.flowchart.set_node_status(
            step_id,
            node_status,
            str(details.get("message") or ""),
            elapsed=float(elapsed) if isinstance(elapsed, (int, float)) else None,
            planned=planned_val,
        )
        self._refresh_live_timing()
        self._select_step(step)

    def _show_interrupt_dialog(self, result: dict[str, Any]) -> None:
        if self._shutting_down:
            return
        status = str(result.get("status") or NodeStatus.FAILED.value)
        step_label = str(result.get("interrupted_step_label") or "").strip()
        if not step_label and result.get("interrupted_step") is not None:
            try:
                step_id = StepId(int(result["interrupted_step"]))
                step_label = f"{step_id.display_code}. {step_id.label}"
            except (ValueError, TypeError):
                step_label = ""
        reason = str(result.get("message") or "自动打包因未知原因中断").strip()
        lines: list[str] = []
        if step_label:
            lines.append(f"中断步骤：{step_label}")
        lines.append(f"中断原因：{reason}")
        body = "\n".join(lines)
        if status == NodeStatus.PAUSED.value:
            QMessageBox.warning(self, "自动打包已中断", body)
        else:
            QMessageBox.critical(self, "自动打包已中断", body)

    @Slot(dict)
    def _completed(self, result: dict) -> None:
        self._timing_timer.stop()
        self._active_step = None
        self._active_step_started_mono = None
        self._active_sub_progress = None
        ok = bool(result.get("ok"))
        timing_info = result.get("timing") if isinstance(result.get("timing"), dict) else {}
        actual_total = float(timing_info.get("actual_total_sec") or 0.0)
        planned_total = float(timing_info.get("planned_total_sec") or (self._timing_plan.planned_total_sec if self._timing_plan else 0.0))
        self.timing_widget.apply_completed(ok, actual_total, planned_total)
        self.flowchart.update_total_timing(
            actual_total,
            planned_total,
            is_overtime=(planned_total > 0.5 and actual_total > planned_total),
            overtime_sec=max(0.0, actual_total - planned_total),
            finished_ok=ok,
        )
        status_val = str(result.get("status") or "")
        self._last_result_continuable = bool(
            not ok
            and status_val in {NodeStatus.PAUSED.value, NodeStatus.FAILED.value}
            and self.orchestrator.pipeline is not None
        )

        msg = str(result.get("message") or ("任务完成" if ok else "任务已中断"))
        if ok:
            badge_text, text_color, accent_color = _STATUS_ZH[NodeStatus.SUCCESS]
            self._update_status_card("自动打包已完成", badge_text, text_color, accent_color, msg)
        else:
            interrupted_label = str(result.get("interrupted_step_label") or "").strip()
            if not interrupted_label and result.get("interrupted_step") is not None:
                try:
                    sid = StepId(int(result["interrupted_step"]))
                    interrupted_label = f"步骤 {sid.display_code}. {sid.label}"
                except (ValueError, TypeError):
                    interrupted_label = ""
            node_st = NodeStatus.PAUSED if status_val == NodeStatus.PAUSED.value else NodeStatus.FAILED
            badge_text, text_color, accent_color = _STATUS_ZH[node_st]
            if self.orchestrator.paused and self.orchestrator._is_last_unattended():
                title = f"远程任务已暂停 · {interrupted_label}" if interrupted_label else "远程任务已暂停"
                guide = f"{msg}  |  可处理后点「继续远程任务」，点「取消远程任务」释放锁，或点「一键开始打包」切换手动打包"
                self._update_status_card(title, badge_text, text_color, accent_color, guide)
            else:
                title = interrupted_label or f"自动打包{badge_text}"
                self._update_status_card(title, badge_text, text_color, accent_color, msg)
                if not self.orchestrator._is_last_unattended():
                    self._show_interrupt_dialog(result)
        self._sync_action_buttons()

    @Slot(dict)
    def _on_first_pack_confirmation_requested(self, payload: dict) -> None:
        wait_event = payload.get("_event")
        box = payload.get("_box")
        confirmed = True
        try:
            if self._shutting_down:
                confirmed = False
            else:
                dlg = QMessageBox(self)
                dlg.setWindowTitle("首次打包提示")
                dlg.setIcon(QMessageBox.Icon.Information)
                dlg.setText("未检测到历史版本，判定为第一次打包（初始版本 1.00）")
                dlg.setInformativeText(str(payload.get("message") or ""))
                btn_continue = dlg.addButton("继续打包", QMessageBox.ButtonRole.AcceptRole)
                dlg.addButton("取消", QMessageBox.ButtonRole.RejectRole)
                dlg.setDefaultButton(btn_continue)
                dlg.exec()
                confirmed = dlg.clickedButton() == btn_continue
        finally:
            if isinstance(box, dict):
                box["confirmed"] = confirmed
            if wait_event is not None:
                wait_event.set()

    @Slot(str, str)
    def _log(self, message: str, level: str) -> None:
        # 详细过程日志已完整输出至主窗口右侧日志 CMD 窗口，此处不再写入状态栏刷屏。
        return

    @Slot(bool)
    def _running_changed(self, running: bool) -> None:
        if running and self.orchestrator._is_last_unattended():
            self.flowchart.reset()
            self._reset_timing_ui()
        self._sync_action_buttons()

    def shutdown(self) -> None:
        self._shutting_down = True
        self._timing_timer.stop()
        self.orchestrator.shutdown()
        self.flowchart.shutdown()
