"""本地打包规划内核。

该子包只负责文件收集、清单建模、三档规划和发布前门禁，不调用 UnrealPak。
"""

from .config import PackConfig, PackError
from .manifest import FileRecord, PakEntry, PakManifest
from .planner import PackPlan, plan_pack
from .stage_sync import SourceFile
from .guards import check_uproject_plugin_consistency
from .pipeline import PackRequest, PackResult, run_pack_pipeline
from .versioning import (
    BaselineVersionResult,
    VersionProbeStep,
    compute_build_fingerprint,
    compute_version,
    pick_latest_version,
    resolve_baseline_version,
)
from .unrealpak import BuildOutput, UnrealPakExecutor, find_io_metadata, find_unrealpak

__all__ = [
    "BaselineVersionResult",
    "FileRecord",
    "PackConfig",
    "PackError",
    "PakEntry",
    "PakManifest",
    "PackPlan",
    "SourceFile",
    "VersionProbeStep",
    "check_uproject_plugin_consistency",
    "plan_pack",
    "PackRequest",
    "PackResult",
    "run_pack_pipeline",
    "compute_version",
    "compute_build_fingerprint",
    "pick_latest_version",
    "resolve_baseline_version",
    "BuildOutput",
    "UnrealPakExecutor",
    "find_io_metadata",
    "find_unrealpak",
]
