"""自动打包默认预设与 OSS 参考预设联动。"""
from copy import deepcopy
from uuid import uuid4

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGridLayout,
    QGroupBox, QLineEdit, QMessageBox, QVBoxLayout,
)

from .config_store import default_config_values
from .models import SLIM_MODE_DESCRIPTIONS, SLIM_MODE_LABELS, StepId


def reference_api(service):
    names = ("list_presets", "preview_preset_from_reference", "create_preset_from_reference")
    methods = [service.get(n) if isinstance(service, dict) else getattr(service, n, None) for n in names]
    return methods if all(map(callable, methods)) else None


def create_from_default(store, oss, profiles, name, svn_url):
    svn_url = svn_url.strip()
    if not svn_url:
        raise ValueError("请填写 SVN 地址。")
    if store.storage_error:
        raise ValueError("请先修复自动打包配置文件。")
    api = reference_api(oss)
    if not api:
        raise ValueError("OSS 参考预设服务不可用。")
    list_presets, preview, create = api
    cfg = deepcopy(store.default_preset)
    profile_id = cfg["vcs_profile_id"]
    if profile_id:
        profile = next((p for p in profiles if p["id"] == profile_id), None)
        if not profile:
            raise ValueError("默认预设中的版本控制配置不可用，请重新选择。")
        cfg["vcs_profile_name"] = profile.get("name") or profile_id

    name = name.strip() or preview(svn_url)["extracted_name"].strip()
    if not name:
        raise ValueError("无法提取项目名，请填写预设名。")
    if any(c["config_name"].casefold() == name.casefold() for c in store.configs):
        raise ValueError("已有同名自动打包配置，请更换预设名。")
    preset = next((p for p in list_presets() if p["preset_name"].strip().casefold() == name.casefold()), None)
    reused = preset is not None
    if not reused:
        preset = create(svn_url, preset_name=name)["preset"]
    if not preset.get("id"):
        raise ValueError("OSS 未返回有效的预设 ID。")
    cfg.update(id=uuid4().hex, config_name=name, oss_preset_id=preset["id"],
               oss_preset_name=preset["preset_name"])
    previous = store.last_config_id
    store.configs.append(cfg)
    store.last_config_id = cfg["id"]
    try:
        store.save()
    except (OSError, ValueError) as exc:
        store.configs.pop()
        store.last_config_id = previous
        raise ValueError(f"OSS 预设「{preset['preset_name']}」已存在，可重试。自动打包保存失败：{exc}") from exc
    return cfg, reused


class PresetDialog(QDialog):
    def __init__(self, page, *, edit):
        super().__init__(page)
        self.page = page
        self.edit = edit
        self.setWindowTitle("编辑默认预设" if edit else "从默认预设创建")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        if edit:
            self._build_editor(form, layout)
        else:
            self.name = QLineEdit()
            self.name.setPlaceholderText("留空使用 SVN 项目名")
            self.url = QLineEdit()
            form.addRow("预设名", self.name)
            form.addRow("SVN 地址（必填）", self.url)
            self.url.setFocus()
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存" if edit else "创建")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _build_editor(self, form, layout):
        cfg = self.page.store.default_preset
        self.profile = QComboBox()
        self.profile.addItem("（不额外同步外部仓库）", "")
        for item in self.page._profiles:
            self.profile.addItem(item.get("name") or item["id"], item["id"])
        self.profile.setPlaceholderText("原配置不可用，请重新选择")
        self.profile.setCurrentIndex(self.profile.findData(cfg["vcs_profile_id"]))
        form.addRow("版本控制配置", self.profile)
        self.publish = QComboBox()
        source = self.page.publish_combo
        self.publish.addItems([source.itemText(i) for i in range(source.count())])
        self.publish.setCurrentIndex(int(cfg.get('publish_online', False)))
        form.addRow('发布模式', self.publish)
        self.auto = QCheckBox(self.page.auto_continue_check.text())
        self.pull = QCheckBox(self.page.project_pull_only_check.text())
        self.auto.setChecked(cfg["auto_continue_after_preview"])
        self.pull.setChecked(cfg["project_pull_only"])
        form.addRow("辅助选项", self.auto)
        form.addRow("", self.pull)
        box = QGroupBox("执行步骤")
        grid = QGridLayout(box)
        layout.addWidget(box)
        self.steps = {}
        for step in StepId:
            if step == StepId.PRE_CHECK:
                continue
            check = QCheckBox(f"{step.display_code}  {step.label}")
            check.setChecked(cfg["enabled_steps"][step.name])
            self.steps[step] = check
            grid.addWidget(check, (step.value - 1) % 6, (step.value - 1) // 6)
        self.slim = QComboBox()
        for mode, label in SLIM_MODE_LABELS.items():
            self.slim.addItem(label, mode.value)
        self.slim.setCurrentIndex(self.slim.findData(cfg["slim_mode"]))
        self.slim.currentIndexChanged.connect(self._update_description)
        self._update_description()
        options = QFormLayout()
        options.addRow("步骤 11 项目瘦身", self.slim)
        layout.addLayout(options)

    def _update_description(self):
        self.slim.setToolTip(SLIM_MODE_DESCRIPTIONS[self.slim.currentData()])

    def _save_defaults(self):
        if self.profile.currentIndex() < 0:
            raise ValueError("请选择版本控制配置。")
        cfg = default_config_values()
        cfg.update(vcs_profile_id=self.profile.currentData(),
                   vcs_profile_name=self.profile.currentText() if self.profile.currentData() else "",
                   auto_continue_after_preview=self.auto.isChecked(),
                   publish_online=self.publish.currentIndex() == 1,
                   project_pull_only=self.pull.isChecked(), slim_mode=self.slim.currentData())
        for step, check in self.steps.items():
            cfg["enabled_steps"][step.name] = check.isChecked()
        store = self.page.store
        previous = store.default_preset
        store.default_preset = cfg
        try:
            store.save()
        except (OSError, ValueError):
            store.default_preset = previous
            raise

    def accept(self):
        page = self.page
        try:
            if self.edit:
                self._save_defaults()
                page._set_status_text("自动打包默认预设已保存。")
            else:
                page.refresh_profiles()
                cfg, reused = create_from_default(page.store, page._service("oss.publisher"),
                                                  page._profiles, self.name.text(), self.url.text())
                page.refresh_presets()
                page._refresh_configs(cfg["id"])
                action = "复用" if reused else "创建"
                page._set_status_text(f"已创建自动打包配置「{cfg['config_name']}」，已{action}同名 OSS 预设。")
        except Exception as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return
        super().accept()
