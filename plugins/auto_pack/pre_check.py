"""AutoPack 前置检查模块。

在流水线启动最前端执行只读预检（当前包含硬盘剩余空间检查，可扩展更多检查项）。
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil
from typing import Any

from .models import DEFAULT_MIN_FREE_DISK_GB, Decision, NodeStatus, PackMode

BYTES_PER_GB = 1024 ** 3


@dataclass(slots=True)
class PreCheckItem:
    """单个前置检查项的执行结果。"""

    check_id: str
    name: str
    ok: bool
    status: NodeStatus
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "name": self.name,
            "ok": self.ok,
            "status": self.status.value,
            "message": self.message,
            "details": dict(self.details),
        }


def _normalize_drive_key(path: Path) -> tuple[str, str]:
    """返回 (归一化去重键, 展示用盘符/挂载点标签)。"""
    anchor = path.anchor
    if anchor:
        display = anchor.upper() if len(anchor) <= 3 and anchor[1:2] == ":" else anchor
        return display.casefold(), display
    resolved = str(path)
    return resolved.casefold(), resolved


def resolve_disk_probe_path(raw_path: str) -> tuple[Path | None, Path, str, str]:
    """向上查找已存在的祖先路径以便查询磁盘空间。

    返回 `(existing_probe_path, target_path, drive_key, drive_label)`。
    """
    target = Path(raw_path).expanduser()
    drive_key, drive_label = _normalize_drive_key(target)
    for candidate in (target, *target.parents):
        try:
            if candidate.exists():
                key, label = _normalize_drive_key(candidate)
                return candidate, target, key or drive_key, label or drive_label
        except OSError:
            continue
    return None, target, drive_key, drive_label


def collect_disk_check_targets(
    preset: Mapping[str, Any],
    state: Mapping[str, Any] | None = None,
    *,
    pack_mode: PackMode | str = PackMode.LOCAL,
) -> list[dict[str, Any]]:
    """收集需要检查剩余空间的目录，并按磁盘/卷去重合并标签。"""
    state_map = state or {}
    mode_value = pack_mode.value if isinstance(pack_mode, PackMode) else str(pack_mode or PackMode.LOCAL.value)

    candidates: list[tuple[str, str]] = []
    project_root = str(state_map.get("project_root") or preset.get("project_root") or "").strip()
    if project_root:
        candidates.append(("工程目录", project_root))

    release_dir = str(state_map.get("release_dir") or preset.get("release_dir") or "").strip()
    if release_dir:
        candidates.append(("打包输出目录", release_dir))

    build_dir = str(preset.get("build_dir") or "").strip()
    if build_dir:
        candidates.append(("构建目录", build_dir))

    cooked_dir = str(preset.get("cooked_dir") or "").strip()
    if cooked_dir:
        candidates.append(("Cook 目录", cooked_dir))

    if mode_value == PackMode.PUBLISH.value:
        local_store_dir = str(preset.get("local_store_dir") or preset.get("local_store") or "").strip()
        enable_local = preset.get("enable_local_store")
        if local_store_dir and (enable_local is True or (enable_local is None and bool(local_store_dir))):
            candidates.append(("本地发布目录", local_store_dir))

    grouped: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for label, raw_path in candidates:
        existing, target, drive_key, drive_label = resolve_disk_probe_path(raw_path)
        if drive_key not in grouped:
            grouped[drive_key] = {
                "drive": drive_label,
                "probe_path": str(existing) if existing is not None else str(target),
                "path_exists": existing is not None,
                "paths": [raw_path],
                "labels": [label],
            }
            order.append(drive_key)
        else:
            entry = grouped[drive_key]
            if label not in entry["labels"]:
                entry["labels"].append(label)
            if raw_path not in entry["paths"]:
                entry["paths"].append(raw_path)
            if not entry["path_exists"] and existing is not None:
                entry["probe_path"] = str(existing)
                entry["path_exists"] = True

    return [grouped[key] for key in order]


def _format_gb(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.2f}"


def check_disk_space(
    preset: Mapping[str, Any],
    state: Mapping[str, Any] | None = None,
    *,
    min_free_gb: int | float = DEFAULT_MIN_FREE_DISK_GB,
    pack_mode: PackMode | str = PackMode.LOCAL,
    disk_usage_fn: Callable[[str | os.PathLike[str]], Any] | None = None,
) -> PreCheckItem:
    """检查目标磁盘剩余空间是否满足最低阈值（默认 200 GB）。"""
    try:
        threshold_gb = float(min_free_gb)
    except (ValueError, TypeError):
        threshold_gb = float(DEFAULT_MIN_FREE_DISK_GB)

    if threshold_gb <= 0:
        return PreCheckItem(
            check_id="disk_space",
            name="硬盘剩余空间检查",
            ok=True,
            status=NodeStatus.SKIPPED,
            message="已跳过硬盘剩余空间检查（阈值设为 0 GB）",
            details={"min_free_disk_gb": 0, "skipped": True, "disks": []},
        )

    targets = collect_disk_check_targets(preset, state, pack_mode=pack_mode)
    if not targets:
        return PreCheckItem(
            check_id="disk_space",
            name="硬盘剩余空间检查",
            ok=False,
            status=NodeStatus.FAILED,
            message="未配置有效的工程目录，无法检查硬盘剩余空间",
            details={"min_free_disk_gb": threshold_gb, "disks": []},
        )

    usage_reader = disk_usage_fn or shutil.disk_usage
    min_free_bytes = int(threshold_gb * BYTES_PER_GB)
    threshold_text = _format_gb(threshold_gb)

    disk_reports: list[dict[str, Any]] = []
    failures: list[str] = []
    summaries: list[str] = []

    for target in targets:
        drive = target["drive"]
        labels_text = "、".join(target["labels"])
        probe_path = target["probe_path"]
        try:
            usage = usage_reader(probe_path)
            free_bytes = int(getattr(usage, "free", usage[2]))
            total_bytes = int(getattr(usage, "total", usage[0]))
        except OSError as exc:
            err = f"磁盘 {drive}（{labels_text}）无法读取剩余空间：{exc}"
            failures.append(err)
            disk_reports.append(
                {
                    "drive": drive,
                    "labels": list(target["labels"]),
                    "probe_path": probe_path,
                    "ok": False,
                    "error": str(exc),
                }
            )
            continue

        free_gb = free_bytes / BYTES_PER_GB
        total_gb = total_bytes / BYTES_PER_GB
        enough = free_bytes >= min_free_bytes
        disk_reports.append(
            {
                "drive": drive,
                "labels": list(target["labels"]),
                "probe_path": probe_path,
                "free_bytes": free_bytes,
                "total_bytes": total_bytes,
                "free_gb": round(free_gb, 2),
                "total_gb": round(total_gb, 2),
                "required_gb": threshold_gb,
                "ok": enough,
            }
        )
        if not enough:
            shortage_gb = max(0.0, threshold_gb - free_gb)
            failures.append(
                f"磁盘 {drive}（{labels_text}）剩余 {free_gb:.2f} GB，低于最低要求 {threshold_text} GB（还差 {shortage_gb:.2f} GB）"
            )
        else:
            summaries.append(f"磁盘 {drive}（{labels_text}）剩余 {free_gb:.2f} GB")

    if failures:
        reason = f"硬盘剩余空间不足：{'；'.join(failures)}。请清理磁盘空间或调整前置检查阈值后重试"
        return PreCheckItem(
            check_id="disk_space",
            name="硬盘剩余空间检查",
            ok=False,
            status=NodeStatus.FAILED,
            message=reason,
            details={"min_free_disk_gb": threshold_gb, "disks": disk_reports},
        )

    reason = f"硬盘剩余空间充足：{'；'.join(summaries)}（最低要求 {threshold_text} GB）"
    return PreCheckItem(
        check_id="disk_space",
        name="硬盘剩余空间检查",
        ok=True,
        status=NodeStatus.SUCCESS,
        message=reason,
        details={"min_free_disk_gb": threshold_gb, "disks": disk_reports},
    )


def run_pre_checks(
    preset: Mapping[str, Any],
    state: Mapping[str, Any] | None = None,
    *,
    min_free_disk_gb: int | float = DEFAULT_MIN_FREE_DISK_GB,
    pack_mode: PackMode | str = PackMode.LOCAL,
    disk_usage_fn: Callable[[str | os.PathLike[str]], Any] | None = None,
    extra_checks: Sequence[Callable[[Mapping[str, Any], Mapping[str, Any] | None], PreCheckItem]] = (),
) -> Decision:
    """运行全部前置检查项并汇总为统一 Decision。"""
    items: list[PreCheckItem] = [
        check_disk_space(
            preset,
            state,
            min_free_gb=min_free_disk_gb,
            pack_mode=pack_mode,
            disk_usage_fn=disk_usage_fn,
        )
    ]
    for extra in extra_checks:
        items.append(extra(preset, state))

    failed = [item for item in items if not item.ok]
    serialized = [item.as_dict() for item in items]
    details: dict[str, Any] = {
        "min_free_disk_gb": min_free_disk_gb,
        "checks": serialized,
    }
    if failed:
        first_status = failed[0].status if failed[0].status in {NodeStatus.FAILED, NodeStatus.PAUSED} else NodeStatus.FAILED
        details["failed_checks"] = [item.as_dict() for item in failed]
        reason = "；".join(item.message for item in failed if item.message) or "前置检查未通过"
        return Decision(False, "pre_check_failed", reason, first_status, details)

    if all(item.status == NodeStatus.SKIPPED for item in items):
        reason = "；".join(item.message for item in items if item.message) or "前置检查已跳过"
        return Decision(True, "skip", reason, NodeStatus.SKIPPED, details)

    reason = "；".join(item.message for item in items if item.message) or "前置检查全部通过"
    return Decision(True, "continue", reason, NodeStatus.SUCCESS, details)
