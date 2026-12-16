"""AutoPack 数据模型。"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from typing import Any


DEFAULT_MIN_FREE_DISK_GB = 200


class StepId(IntEnum):
    PRE_CHECK = 0
    EXTERNAL_SYNC = 1
    ENVIRONMENT = 2
    PROJECT_SYNC = 3
    EDITOR_BUILD = 4
    RUNTIME_BUILD = 5
    COOK = 6
    PREVIEW = 7
    PACK = 8
    PRE_PUBLISH = 9
    PUBLISH = 10
    SLIM = 11

    @property
    def label(self) -> str:
        return STEP_LABELS[self]

    @property
    def display_code(self) -> str:
        return STEP_CODES[self]


STEP_CODES = {
    StepId.PRE_CHECK: "0",
    StepId.EXTERNAL_SYNC: "1",
    StepId.ENVIRONMENT: "2",
    StepId.PROJECT_SYNC: "3",
    StepId.EDITOR_BUILD: "4",
    StepId.RUNTIME_BUILD: "5",
    StepId.COOK: "6",
    StepId.PREVIEW: "7",
    StepId.PACK: "8",
    StepId.PRE_PUBLISH: "9",
    StepId.PUBLISH: "10",
    StepId.SLIM: "11",
}

LEGACY_STEP_CODE_ALIASES = {
    "9a": StepId.PRE_PUBLISH,
    "9b": StepId.PUBLISH,
}


STEP_LABELS = {
    StepId.PRE_CHECK: "前置检查",
    StepId.EXTERNAL_SYNC: "外部仓库同步",
    StepId.ENVIRONMENT: "引擎与 MSVC 检查",
    StepId.PROJECT_SYNC: "项目同步 / 初始化",
    StepId.EDITOR_BUILD: "工程编译",
    StepId.RUNTIME_BUILD: "构建运行时",
    StepId.COOK: "自动 Cook",
    StepId.PREVIEW: "打包预览与策略",
    StepId.PACK: "执行打包",
    StepId.PRE_PUBLISH: "发布前检查（暂留）",
    StepId.PUBLISH: "执行发布",
    StepId.SLIM: "项目瘦身",
}


class SlimMode(StrEnum):
    SAVED_ONLY = "saved_only"
    KEEP_SVN_ONLY = "keep_svn_only"
    REMOVE_ALL = "remove_all"


DEFAULT_SLIM_MODE = SlimMode.KEEP_SVN_ONLY

SLIM_MODE_LABELS: dict[SlimMode, str] = {
    SlimMode.SAVED_ONLY: "仅移除 Saved 及构建缓存",
    SlimMode.KEEP_SVN_ONLY: "仅保留 .svn 文件夹",
    SlimMode.REMOVE_ALL: "全部移除（仅保留配置）",
}

SLIM_MODE_DESCRIPTIONS: dict[SlimMode, str] = {
    SlimMode.SAVED_ONLY: "移除 Saved、Intermediate、Binaries、DerivedDataCache 等构建缓存文件，严格区分并保留 Release 与核心工程文件。",
    SlimMode.KEEP_SVN_ONLY: "移除 Saved/构建缓存、Release 与核心工程内容，仅保留 .svn 文件夹（PakManifest.json 自动备份，下次打包离线 revert 还原）。",
    SlimMode.REMOVE_ALL: "移除工程目录内全部内容（含 .svn），仅保留启动器中的打包配置，下次自动打包将从远端重新拉取 SVN 工程。",
}

SLIM_MODE_CATEGORIES: dict[SlimMode, tuple[str, ...]] = {
    SlimMode.SAVED_ONLY: ("saved",),
    SlimMode.KEEP_SVN_ONLY: ("saved", "release", "project_content"),
    SlimMode.REMOVE_ALL: ("saved", "release", "project_content", "svn_meta"),
}


def normalize_slim_mode(raw: Any) -> SlimMode:
    """将任意值规范化为有效的 SlimMode（无效时回退默认值）。"""
    if isinstance(raw, SlimMode):
        return raw
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        for mode in SlimMode:
            if mode.value == cleaned or mode.name.lower() == cleaned:
                return mode
    return DEFAULT_SLIM_MODE


class NodeStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SKIPPED = "skipped"
    SUCCESS = "success"
    PAUSED = "paused"
    FAILED = "failed"


class PackMode(StrEnum):
    LOCAL = "local"
    PUBLISH = "publish"


class PackStrategy(StrEnum):
    FULL = "full"
    COMPACT = "compact"
    PATCH = "patch"


@dataclass(slots=True)
class StepState:
    step_id: StepId
    status: NodeStatus = NodeStatus.PENDING
    message: str = ""
    reason: str = ""
    started_at: float | None = None
    elapsed_seconds: float | None = None
    planned_seconds: float | None = None
    sub_mode: str = ""
    started_at_iso: str = ""
    finished_at_iso: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)
    parameters: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)


def default_enabled_steps() -> dict[StepId, bool]:
    """返回默认步骤勾选映射（0..10 默认勾选，11 项目瘦身默认不勾选）。"""
    return {step: (step != StepId.SLIM) for step in StepId}


def normalize_enabled_steps(raw: Any) -> dict[StepId, bool]:
    """将任意步骤勾选映射规范化为完整的 StepId -> bool 字典（缺省步骤沿用默认值）。"""
    result = default_enabled_steps()
    if not isinstance(raw, dict):
        return result
    by_name = {step.name.upper(): step for step in StepId}
    by_code = {step.display_code.lower(): step for step in StepId}
    by_code.update(LEGACY_STEP_CODE_ALIASES)
    for key, value in raw.items():
        step: StepId | None = None
        if isinstance(key, StepId):
            step = key
        elif isinstance(key, int):
            try:
                step = StepId(key)
            except ValueError:
                step = None
        elif isinstance(key, str):
            cleaned = key.strip()
            if cleaned.upper() in by_name:
                step = by_name[cleaned.upper()]
            elif cleaned.lower() in by_code:
                step = by_code[cleaned.lower()]
            elif cleaned.isdigit():
                try:
                    step = StepId(int(cleaned))
                except ValueError:
                    step = None
        if step is not None:
            result[step] = bool(value)
    return result


def serialize_enabled_steps(enabled_steps: dict[StepId, bool] | dict[str, bool] | None) -> dict[str, bool]:
    """将步骤勾选状态序列化为稳定语义键（StepId.name -> bool）。"""
    normalized = normalize_enabled_steps(enabled_steps)
    return {step.name: bool(normalized[step]) for step in StepId}


def publication_preset(preset: dict[str, Any], online: bool) -> dict[str, Any]:
    return dict(preset, enable_local_store=True, enable_cloud_store=online) if preset else {}


def resolve_oss_publish_targets(preset: dict[str, Any] | Any) -> tuple[bool, bool]:
    """解析 OSS 预设中的发布存储目标 (enable_local_store, enable_cloud_store)。

    与 oss_publisher/worker.py 的 resolve_storage_targets 保持一致：
    - 显式携带 enable_local_store / enable_cloud_store 时严格按布尔值解析；
    - 两个开关均缺失时（旧预设/最小测试预设），按 local_store_dir 是否填写回退。
    """
    if not isinstance(preset, dict):
        return False, False
    has_local_flag = "enable_local_store" in preset and preset["enable_local_store"] is not None
    has_cloud_flag = "enable_cloud_store" in preset and preset["enable_cloud_store"] is not None
    local_dir = str(preset.get("local_store_dir") or preset.get("local_store") or "").strip()
    if not has_local_flag and not has_cloud_flag:
        if local_dir:
            return True, False
        return False, True
    enable_local = bool(preset.get("enable_local_store")) if has_local_flag else bool(local_dir)
    enable_cloud = bool(preset.get("enable_cloud_store")) if has_cloud_flag else (not enable_local)
    return enable_local, enable_cloud


@dataclass(slots=True)
class StepValidationResult:
    """启动前步骤勾选与前置依赖校验结果。"""

    blocking: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.blocking and not self.warnings

    @property
    def has_blocking(self) -> bool:
        return bool(self.blocking)

    @property
    def has_warnings(self) -> bool:
        return bool(self.warnings)


@dataclass(slots=True)
class PipelineConfig:
    unattended: bool = field(default=False, kw_only=True)
    preset_id: str = ""
    vcs_profile_id: str = ""
    pack_mode: PackMode = PackMode.PUBLISH
    auto_continue_after_preview: bool = True
    project_pull_only: bool = False
    min_free_disk_gb: int = DEFAULT_MIN_FREE_DISK_GB
    enabled_steps: dict[StepId, bool] = field(default_factory=default_enabled_steps)
    slim_mode: SlimMode = DEFAULT_SLIM_MODE

    def __post_init__(self) -> None:
        self.enabled_steps = normalize_enabled_steps(self.enabled_steps)
        self.slim_mode = normalize_slim_mode(self.slim_mode)

    def is_step_enabled(self, step: StepId | int) -> bool:
        step_id = StepId(int(step))
        return bool(self.enabled_steps.get(step_id, step_id != StepId.SLIM))

    @property
    def publish_enabled(self) -> bool:
        return self.pack_mode == PackMode.PUBLISH and self.is_step_enabled(StepId.PUBLISH)


@dataclass(slots=True)
class PipelineContext:
    config: PipelineConfig = field(default_factory=PipelineConfig)
    preset: dict[str, Any] = field(default_factory=dict)
    project_state: dict[str, Any] = field(default_factory=dict)
    did_build_editor: bool = False
    full_cook_done_in_stage: bool = False
    effective_strategy: PackStrategy | None = None
    preview: dict[str, Any] = field(default_factory=dict)
    baseline_probe_done: bool = False
    baseline_version: str = ""
    baseline_version_source: str | None = None
    step_states: dict[StepId, StepState] = field(
        default_factory=lambda: {step: StepState(step) for step in StepId}
    )


@dataclass(slots=True)
class Decision:
    ok: bool = True
    action: str = ""
    reason: str = ""
    status: NodeStatus = NodeStatus.SUCCESS
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "action": self.action,
            "reason": self.reason,
            "status": self.status.value,
            "details": dict(self.details),
        }


@dataclass(slots=True)
class PipelineResult:
    ok: bool
    status: NodeStatus
    message: str = ""
    effective_strategy: str = ""
    version: str = ""
    steps: dict[int, dict[str, Any]] = field(default_factory=dict)
    preview: dict[str, Any] = field(default_factory=dict)
    interrupted_step: int | None = None
    interrupted_step_label: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status.value,
            "message": self.message,
            "effective_strategy": self.effective_strategy,
            "version": self.version,
            "steps": dict(self.steps),
            "preview": dict(self.preview),
            "interrupted_step": self.interrupted_step,
            "interrupted_step_label": self.interrupted_step_label,
        }


STEP_COUNT = len(StepId)
