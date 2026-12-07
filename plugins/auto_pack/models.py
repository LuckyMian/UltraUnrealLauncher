"""AutoPack 数据模型。"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from typing import Any


class StepId(IntEnum):
    EXTERNAL_SYNC = 0
    ENVIRONMENT = 1
    PROJECT_SYNC = 2
    EDITOR_BUILD = 3
    RUNTIME_BUILD = 4
    COOK = 5
    PREVIEW = 6
    PACK = 7
    PRE_PUBLISH = 8
    PUBLISH = 9

    @property
    def label(self) -> str:
        return STEP_LABELS[self]

    @property
    def display_code(self) -> str:
        return STEP_CODES[self]


STEP_CODES = {
    StepId.EXTERNAL_SYNC: "0",
    StepId.ENVIRONMENT: "1",
    StepId.PROJECT_SYNC: "2",
    StepId.EDITOR_BUILD: "3",
    StepId.RUNTIME_BUILD: "4",
    StepId.COOK: "5",
    StepId.PREVIEW: "6",
    StepId.PACK: "7",
    StepId.PRE_PUBLISH: "8a",
    StepId.PUBLISH: "8b",
}


STEP_LABELS = {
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
}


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
    parameters: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class PipelineConfig:
    preset_id: str = ""
    vcs_profile_id: str = ""
    pack_mode: PackMode = PackMode.LOCAL
    auto_continue_after_preview: bool = True

    @property
    def publish_enabled(self) -> bool:
        return self.pack_mode == PackMode.PUBLISH


@dataclass(slots=True)
class PipelineContext:
    config: PipelineConfig = field(default_factory=PipelineConfig)
    preset: dict[str, Any] = field(default_factory=dict)
    project_state: dict[str, Any] = field(default_factory=dict)
    did_build_editor: bool = False
    full_cook_done_in_stage: bool = False
    effective_strategy: PackStrategy | None = None
    preview: dict[str, Any] = field(default_factory=dict)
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

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status.value,
            "message": self.message,
            "effective_strategy": self.effective_strategy,
            "version": self.version,
            "steps": dict(self.steps),
            "preview": dict(self.preview),
        }


STEP_COUNT = len(StepId)
