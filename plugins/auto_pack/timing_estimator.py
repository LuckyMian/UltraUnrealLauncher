"""AutoPack 纯函数耗时估算与实时进度计算引擎（无 Qt 依赖，可独立单测）。"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
import os
from pathlib import Path
from typing import Any

from .decision import (
    decide_cook,
    decide_editor_build,
    decide_pre_publish,
    decide_project_sync,
    decide_publish,
    decide_runtime_build,
)
from .models import NodeStatus, PackMode, PipelineConfig, StepId, StepState
from .timing_store import TimingLogStore

COOK_ASSET_EXTENSIONS = frozenset({".uasset", ".umap"})
COOK_SCAN_SKIP_DIRS = frozenset({"developers", "collections", ".svn", ".git", "saved", "intermediate", "binaries"})


@dataclass(slots=True)
class EstimateParams:
    """首次打包（无历史数据）估算基准参数。"""

    pre_check_sec: float = 0.5
    external_sync_per_repo_sec: float = 6.0
    environment_sec: float = 2.0
    svn_bandwidth_mbps: float = 20.0
    svn_checkout_default_sec: float = 600.0
    svn_revert_disk_mbps: float = 150.0
    svn_revert_min_sec: float = 5.0
    svn_update_base_sec: float = 3.0
    svn_update_per_file_sec: float = 0.6
    editor_build_cold_sec: float = 240.0
    editor_build_inc_sec: float = 90.0
    runtime_stage_sec: float = 120.0
    cook_base_sec: float = 60.0
    cook_sec_per_asset: float = 0.10
    cook_default_full_sec: float = 600.0
    cook_incremental_default_sec: float = 90.0
    preview_default_sec: float = 15.0
    pack_full_sec: float = 180.0
    pack_compact_sec: float = 150.0
    pack_patch_sec: float = 30.0
    publish_local_sec: float = 25.0
    publish_cloud_sec: float = 60.0
    slim_saved_sec: float = 10.0
    slim_keep_svn_sec: float = 15.0
    slim_remove_all_sec: float = 20.0


@dataclass(slots=True)
class StepTimingPlan:
    step_id: StepId
    enabled: bool
    sub_mode: str = ""
    planned_sec: float = 0.0
    source: str = "heuristic"  # "history" | "heuristic" | "skip"
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "step_id": int(self.step_id),
            "enabled": self.enabled,
            "sub_mode": self.sub_mode,
            "planned_sec": round(float(self.planned_sec), 2),
            "source": self.source,
            "reason": self.reason,
        }


@dataclass(slots=True)
class PipelineTimingPlan:
    steps: dict[StepId, StepTimingPlan] = field(default_factory=dict)
    planned_total_sec: float = 0.0
    estimate_source: str = "heuristic"  # "history" | "heuristic" | "mixed"
    cook_asset_count: int | None = None

    def step_plan(self, step: StepId | int) -> StepTimingPlan | None:
        return self.steps.get(StepId(int(step)))

    def as_dict(self) -> dict[str, Any]:
        return {
            "planned_total_sec": round(float(self.planned_total_sec), 2),
            "estimate_source": self.estimate_source,
            "cook_asset_count": self.cook_asset_count,
            "steps": {int(step): item.as_dict() for step, item in self.steps.items()},
        }


@dataclass(slots=True)
class LiveTimingSnapshot:
    progress_ratio: float
    progress_percent: int
    actual_total_sec: float
    effective_planned_total_sec: float
    remaining_sec: float
    overtime_sec: float
    is_overtime: bool
    current_step: StepId | None = None
    current_step_elapsed_sec: float = 0.0
    current_step_planned_sec: float = 0.0
    current_step_overtime_sec: float = 0.0
    estimate_source: str = "heuristic"
    sub_progress_calibrated: bool = False

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["current_step"] = int(self.current_step) if self.current_step is not None else None
        return data


def format_duration(seconds: float | None, *, include_decimal: bool = False) -> str:
    """将秒数格式化为可读的 MM:SS 或 H:MM:SS（短于 10s 且 include_decimal=True 时保留一位小数）。"""
    if seconds is None:
        return "--:--"
    value = max(0.0, float(seconds))
    if include_decimal and value < 60.0:
        return f"{value:.1f}s"
    total_sec = int(round(value))
    hours, rem = divmod(total_sec, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def aggregate_history_seconds(samples: Sequence[float], *, decay: float = 0.75) -> float | None:
    """对历史耗时样本（按时间从旧到新排列）做截尾 + 时间衰减加权平均。

    - 样本数 == 0：返回 None
    - 样本数 1..3：按时间衰减加权平均（最新样本权重 1.0，越旧按 decay 衰减）
    - 样本数 >= 4：先剔除 1 个最大值和 1 个最小值，再对剩余样本按时间顺序做衰减加权平均
    """
    valid = [float(v) for v in samples if isinstance(v, (int, float)) and float(v) >= 0.0]
    if not valid:
        return None
    indexed = list(enumerate(valid))
    if len(indexed) >= 4:
        min_idx = min(indexed, key=lambda pair: pair[1])[0]
        max_idx = max(indexed, key=lambda pair: pair[1])[0]
        if min_idx != max_idx:
            indexed = [pair for pair in indexed if pair[0] not in {min_idx, max_idx}]
        else:
            indexed = indexed[1:-1]
    if not indexed:
        return round(valid[-1], 2)

    # 最新样本（列表末尾）权重最高 = 1.0，依次向左乘 decay
    total_weight = 0.0
    weighted_sum = 0.0
    count = len(indexed)
    for pos, (_, value) in enumerate(indexed):
        age = (count - 1) - pos
        weight = float(decay) ** age
        weighted_sum += value * weight
        total_weight += weight
    if total_weight <= 0.0:
        return round(valid[-1], 2)
    return round(weighted_sum / total_weight, 2)


def count_project_cook_assets(project_root: str | Path | None) -> int | None:
    """快速递归统计 UE 工程 Content/ 与 Plugins/*/Content/ 下的 .uasset/.umap 文件数量。

    目录不存在或未包含 Content 目录时返回 None。
    """
    if not project_root:
        return None
    root = Path(project_root).expanduser()
    if not root.is_dir():
        return None

    scan_roots: list[Path] = []
    main_content = root / "Content"
    if main_content.is_dir():
        scan_roots.append(main_content)
    plugins_dir = root / "Plugins"
    if plugins_dir.is_dir():
        try:
            for entry in os.scandir(plugins_dir):
                if not entry.is_dir(follow_symlinks=False):
                    continue
                sub_content = Path(entry.path) / "Content"
                if sub_content.is_dir():
                    scan_roots.append(sub_content)
        except OSError:
            pass

    if not scan_roots:
        return None

    count = 0
    stack = list(scan_roots)
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    name_low = entry.name.casefold()
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if name_low not in COOK_SCAN_SKIP_DIRS:
                                stack.append(Path(entry.path))
                            continue
                        if entry.is_file(follow_symlinks=False):
                            dot_idx = name_low.rfind(".")
                            if dot_idx != -1 and name_low[dot_idx:] in COOK_ASSET_EXTENSIONS:
                                count += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return count


def measure_svn_pristine_bytes(project_root: str | Path | None) -> int:
    """统计本地 .svn/pristine 目录总字节数（用于估算瘦身态离线 svn revert -R 耗时）。"""
    if not project_root:
        return 0
    pristine = Path(project_root).expanduser() / ".svn" / "pristine"
    if not pristine.is_dir():
        return 0
    total = 0
    stack = [pristine]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _heuristic_project_sync(
    state: Mapping[str, Any],
    preset: Mapping[str, Any],
    params: EstimateParams,
    *,
    pull_only: bool = False,
    remote_size_bytes: int | None = None,
    remote_update_count: int | None = None,
) -> tuple[str, float, str]:
    decision = decide_project_sync(state, pull_only=pull_only)
    action = decision.action
    if decision.status == NodeStatus.SKIPPED or action == "local_only":
        return "local_only", 0.0, "非 SVN 工程，跳过远端同步"
    if action == "ready":
        return "ready", 2.0, "工作副本已是最新，仅需状态检查"
    if action == "slim_restore":
        if remote_size_bytes and remote_size_bytes > 0:
            bps = max(1.0, params.svn_bandwidth_mbps) * 1024 * 1024
            # 乘以 1.3 折算磁盘小文件写入与 .svn/pristine 开销
            sec = max(10.0, (remote_size_bytes / bps) * 1.3)
            return "slim_restore", round(sec, 1), f"按远端体量与 {params.svn_bandwidth_mbps:.0f} MB/s 估算全量拉取"
        return "slim_restore", params.svn_checkout_default_sec, "首次全量拉取采用默认基准时长"
    if action == "revert_and_update":
        project_root = str(state.get("project_root") or preset.get("project_root") or "")
        pristine_bytes = measure_svn_pristine_bytes(project_root)
        if pristine_bytes > 0:
            disk_bps = max(10.0, params.svn_revert_disk_mbps) * 1024 * 1024
            sec = max(params.svn_revert_min_sec, pristine_bytes / disk_bps + params.svn_update_base_sec)
            return "revert_and_update", round(sec, 1), "按本地 .svn/pristine 体积与磁盘写速估算还原"
        return "revert_and_update", max(params.svn_revert_min_sec, 30.0), "瘦身态保留 .svn 还原默认估算"
    if action in {"update", "cleanup_and_reinspect"}:
        updates = remote_update_count
        if updates is None:
            raw_updates = state.get("remote_updates")
            updates = len(raw_updates) if isinstance(raw_updates, (list, tuple)) else 0
        sec = params.svn_update_base_sec + max(0, int(updates)) * params.svn_update_per_file_sec
        return "update", round(sec, 1), f"增量更新估算（待更新 {updates} 项）"
    return action or "check", params.svn_update_base_sec, "SVN 状态检查估算"


def _heuristic_cook_full(asset_count: int | None, params: EstimateParams) -> tuple[float, str]:
    if asset_count is not None and asset_count > 0:
        sec = params.cook_base_sec + asset_count * params.cook_sec_per_asset
        return round(sec, 1), f"按工程 {asset_count} 个资产换算全量 Cook"
    return params.cook_default_full_sec, "工程目录尚未就绪，暂用全量 Cook 默认基准"


def estimate_pipeline_plan(
    config: PipelineConfig,
    preset: Mapping[str, Any],
    project_state: Mapping[str, Any] | None = None,
    *,
    history_store: TimingLogStore | None = None,
    params: EstimateParams | None = None,
    external_repo_count: int = 0,
    asset_count_override: int | None = None,
    remote_size_bytes: int | None = None,
    remote_update_count: int | None = None,
) -> PipelineTimingPlan:
    """结合历史耗时日志与启发式规则，生成完整的 12 步计划耗时方案。"""
    cfg_params = params or EstimateParams()
    state = dict(project_state or {})
    preset_map = dict(preset or {})
    preset_id = str(preset_map.get("id") or config.preset_id or "").strip()
    project_name = str(state.get("project_name") or preset_map.get("project_name") or "").strip()
    project_root = str(state.get("project_root") or preset_map.get("project_root") or "").strip()

    cached_runs = history_store.load_runs() if history_store is not None else []

    if asset_count_override is not None:
        asset_count: int | None = asset_count_override
    else:
        asset_count = count_project_cook_assets(project_root)

    # 先推导各步骤的预期 sub_mode 与启发式默认时长
    effective_pack_mode = PackMode.PUBLISH if config.publish_enabled else PackMode.LOCAL
    cooked_info = state.get("cooked") if isinstance(state.get("cooked"), Mapping) else {}
    cooked_exists = bool(cooked_info.get("target_exists") or state.get("cooked_target_exists"))

    editor_state = state.get("editor") if isinstance(state.get("editor"), Mapping) else state
    editor_dec = decide_editor_build(editor_state)

    runtime_dec = decide_runtime_build(
        state.get("runtime", state) if isinstance(state.get("runtime"), Mapping) else state,
        did_build_editor=(editor_dec.action == "build_editor"),
        cooked_exists=cooked_exists,
    )
    will_cook_in_stage = config.is_step_enabled(StepId.RUNTIME_BUILD) and runtime_dec.action == "stage_with_cook"

    cook_dec = decide_cook(state, preset_map, full_cook_done_in_stage=will_cook_in_stage)
    pre_pub_dec = decide_pre_publish(effective_pack_mode.value)
    pub_dec = decide_publish(effective_pack_mode.value, preset_map)

    step_plans: dict[StepId, StepTimingPlan] = {}
    history_hits = 0
    heuristic_hits = 0

    def _resolve_step(step: StepId, sub_mode: str, heuristic_sec: float, heuristic_reason: str, *, force_skip: bool = False) -> StepTimingPlan:
        nonlocal history_hits, heuristic_hits
        enabled = config.is_step_enabled(step)
        if not enabled:
            return StepTimingPlan(step, False, sub_mode, 0.0, "skip", "用户取消勾选")
        if force_skip:
            return StepTimingPlan(step, True, sub_mode, 0.0, "skip", heuristic_reason)
        if cached_runs and history_store is not None:
            samples = history_store.query_step_samples(
                preset_id=preset_id,
                project_name=project_name,
                step_id=int(step),
                sub_mode=sub_mode,
                limit=8,
                runs=cached_runs,
            )
            hist_val = aggregate_history_seconds([s["actual_sec"] for s in samples])
            if hist_val is not None:
                history_hits += 1
                return StepTimingPlan(step, True, sub_mode, hist_val, "history", f"基于近 {len(samples)} 次历史记录")
        heuristic_hits += 1
        return StepTimingPlan(step, True, sub_mode, max(0.0, float(heuristic_sec)), "heuristic", heuristic_reason)

    # 0. PRE_CHECK
    step_plans[StepId.PRE_CHECK] = _resolve_step(StepId.PRE_CHECK, "disk_check", cfg_params.pre_check_sec, "本地磁盘空间检查")

    # 1. EXTERNAL_SYNC
    if not config.vcs_profile_id.strip():
        step_plans[StepId.EXTERNAL_SYNC] = _resolve_step(StepId.EXTERNAL_SYNC, "none", 0.0, "未选择外部仓库配置", force_skip=True)
    else:
        ext_sec = max(1, int(external_repo_count or 1)) * cfg_params.external_sync_per_repo_sec
        step_plans[StepId.EXTERNAL_SYNC] = _resolve_step(StepId.EXTERNAL_SYNC, "sync", ext_sec, f"外部仓库同步估算（{max(1, external_repo_count)} 个仓库）")

    # 2. ENVIRONMENT
    step_plans[StepId.ENVIRONMENT] = _resolve_step(StepId.ENVIRONMENT, "env_check", cfg_params.environment_sec, "引擎与 MSVC 检查")

    # 3. PROJECT_SYNC
    sync_sub, sync_sec, sync_reason = _heuristic_project_sync(
        state,
        preset_map,
        cfg_params,
        pull_only=bool(getattr(config, "project_pull_only", False)),
        remote_size_bytes=remote_size_bytes,
        remote_update_count=remote_update_count,
    )
    step_plans[StepId.PROJECT_SYNC] = _resolve_step(
        StepId.PROJECT_SYNC,
        sync_sub,
        sync_sec,
        sync_reason,
        force_skip=(sync_sub == "local_only"),
    )

    # 4. EDITOR_BUILD
    if editor_dec.action == "skip":
        step_plans[StepId.EDITOR_BUILD] = _resolve_step(StepId.EDITOR_BUILD, "skip", 0.0, "纯蓝图工程跳过编译", force_skip=True)
    else:
        has_receipt = bool(editor_state.get("receipt_exists"))
        build_sub = "incremental_build" if has_receipt else "cold_build"
        build_sec = cfg_params.editor_build_inc_sec if has_receipt else cfg_params.editor_build_cold_sec
        step_plans[StepId.EDITOR_BUILD] = _resolve_step(StepId.EDITOR_BUILD, build_sub, build_sec, "工程编译基准估算")

    # 5. RUNTIME_BUILD
    if runtime_dec.action == "stage_with_cook":
        cook_full_sec, cook_full_reason = _heuristic_cook_full(asset_count, cfg_params)
        stage_cook_sec = cfg_params.runtime_stage_sec + cook_full_sec
        step_plans[StepId.RUNTIME_BUILD] = _resolve_step(
            StepId.RUNTIME_BUILD,
            "stage_with_cook",
            stage_cook_sec,
            f"构建运行时 + {cook_full_reason}",
        )
    else:
        step_plans[StepId.RUNTIME_BUILD] = _resolve_step(
            StepId.RUNTIME_BUILD,
            "stage_skip_cook",
            cfg_params.runtime_stage_sec,
            "构建运行时（复用现有 Cooked）基准估算",
        )

    # 6. COOK
    if cook_dec.action == "skip":
        step_plans[StepId.COOK] = _resolve_step(StepId.COOK, "skip", 0.0, "步骤 5 已完成全量 Cook", force_skip=True)
    elif cook_dec.action == "full_cook":
        cook_sec, cook_reason = _heuristic_cook_full(asset_count, cfg_params)
        step_plans[StepId.COOK] = _resolve_step(StepId.COOK, "full_cook", cook_sec, cook_reason)
    else:
        step_plans[StepId.COOK] = _resolve_step(StepId.COOK, "incremental_cook", cfg_params.cook_incremental_default_sec, "增量 Cook 默认基准")

    # 7. PREVIEW
    step_plans[StepId.PREVIEW] = _resolve_step(StepId.PREVIEW, "dry_run", cfg_params.preview_default_sec, "打包预览默认基准")

    # 8. PACK
    manifest_ok = bool(state.get("manifest_exists") and state.get("manifest_valid"))
    pack_sub = str(preset_map.get("pack_strategy") or "patch").strip().lower() if manifest_ok else "full"
    pack_sec_map = {
        "full": cfg_params.pack_full_sec,
        "compact": cfg_params.pack_compact_sec,
        "patch": cfg_params.pack_patch_sec,
    }
    step_plans[StepId.PACK] = _resolve_step(
        StepId.PACK,
        pack_sub,
        pack_sec_map.get(pack_sub, cfg_params.pack_patch_sec),
        f"打包策略 {pack_sub.upper()} 默认基准",
    )

    # 9. PRE_PUBLISH
    step_plans[StepId.PRE_PUBLISH] = _resolve_step(
        StepId.PRE_PUBLISH,
        "skip",
        0.0,
        pre_pub_dec.reason,
        force_skip=(pre_pub_dec.status == NodeStatus.SKIPPED),
    )

    # 10. PUBLISH
    if pub_dec.action != "publish":
        step_plans[StepId.PUBLISH] = _resolve_step(StepId.PUBLISH, "skip", 0.0, pub_dec.reason, force_skip=True)
    else:
        en_local = bool(pub_dec.details.get("enable_local_store", False))
        en_cloud = bool(pub_dec.details.get("enable_cloud_store", False))
        if en_local and en_cloud:
            pub_sub, pub_sec = "publish_both", cfg_params.publish_local_sec + cfg_params.publish_cloud_sec
        elif en_local:
            pub_sub, pub_sec = "publish_local", cfg_params.publish_local_sec
        else:
            pub_sub, pub_sec = "publish_cloud", cfg_params.publish_cloud_sec
        step_plans[StepId.PUBLISH] = _resolve_step(StepId.PUBLISH, pub_sub, pub_sec, "发布上传默认基准")

    # 11. SLIM
    slim_val = config.slim_mode.value
    slim_sec_map = {
        "saved_only": cfg_params.slim_saved_sec,
        "keep_svn_only": cfg_params.slim_keep_svn_sec,
        "remove_all": cfg_params.slim_remove_all_sec,
    }
    step_plans[StepId.SLIM] = _resolve_step(
        StepId.SLIM,
        slim_val,
        slim_sec_map.get(slim_val, cfg_params.slim_keep_svn_sec),
        "项目瘦身默认基准",
    )

    total_planned = round(sum(item.planned_sec for item in step_plans.values()), 2)
    if history_hits > 0 and heuristic_hits == 0:
        overall_source = "history"
    elif history_hits > 0 and heuristic_hits > 0:
        overall_source = "mixed"
    else:
        overall_source = "heuristic"

    return PipelineTimingPlan(
        steps=step_plans,
        planned_total_sec=total_planned,
        estimate_source=overall_source,
        cook_asset_count=asset_count,
    )


def compute_live_progress(
    plan: PipelineTimingPlan,
    step_states: Mapping[StepId, StepState],
    *,
    current_step: StepId | None = None,
    current_elapsed_sec: float = 0.0,
    current_sub_progress: Mapping[str, Any] | None = None,
    finished_ok: bool = False,
) -> LiveTimingSnapshot:
    """根据计划方案、各步已测状态与当前运行步的实时耗时，计算双时间进度快照。

    规则：
    - 动态跳过（status == SKIPPED）的步骤不计入 effective_planned_total_sec；
    - 已完成步骤按计划权重占满其区段，防止进度条因前步快于预期而倒退；
    - 当前步骤收到 WorkerJob 子进度（如 Cook 包数 completed/total）时，自动校准当前步骤的预计总时长；
    - 实际耗时超出计划时，运行中进度上限钳制在 0.99（99%），同时准确输出 overtime_sec 与 remaining_sec。
    """
    effective_planned_total = 0.0
    completed_planned_weight = 0.0
    completed_actual_total = 0.0
    remaining_future_planned = 0.0

    cur_step_planned = 0.0
    cur_step_elapsed = max(0.0, float(current_elapsed_sec))
    sub_calibrated = False

    # 若当前步有子进度（如 Cook: completed / total），在进度足够稳定时反推当前步预计总耗时
    raw_cur_plan = plan.step_plan(current_step).planned_sec if (current_step is not None and plan.step_plan(current_step)) else 0.0
    calibrated_cur_plan = raw_cur_plan
    if current_step is not None and isinstance(current_sub_progress, Mapping):
        try:
            sub_done = float(current_sub_progress.get("completed") or 0)
            sub_total = float(current_sub_progress.get("total") or 0)
        except (TypeError, ValueError):
            sub_done, sub_total = 0.0, 0.0
        if sub_total > 0 and sub_done > 0 and cur_step_elapsed >= 3.0:
            sub_ratio = min(0.99, sub_done / sub_total)
            if sub_ratio >= 0.02:
                calibrated_cur_plan = max(cur_step_elapsed, cur_step_elapsed / sub_ratio)
                sub_calibrated = True

    for step in StepId:
        step_plan = plan.step_plan(step)
        planned_sec = step_plan.planned_sec if step_plan is not None else 0.0
        state = step_states.get(step)
        status = state.status if state is not None else NodeStatus.PENDING

        if status == NodeStatus.SKIPPED:
            continue

        if step == current_step and status == NodeStatus.RUNNING:
            step_eff_plan = calibrated_cur_plan if calibrated_cur_plan > 0 else planned_sec
            effective_planned_total += step_eff_plan
            cur_step_planned = step_eff_plan
            continue

        effective_planned_total += planned_sec

        if status == NodeStatus.SUCCESS:
            completed_planned_weight += planned_sec
            if state is not None and state.elapsed_seconds is not None:
                completed_actual_total += max(0.0, float(state.elapsed_seconds))
        elif status in {NodeStatus.FAILED, NodeStatus.PAUSED}:
            if state is not None and state.elapsed_seconds is not None:
                completed_actual_total += max(0.0, float(state.elapsed_seconds))
        else:
            remaining_future_planned += planned_sec

    if current_step is not None:
        cur_state = step_states.get(current_step)
        if cur_state is not None and cur_state.status == NodeStatus.RUNNING:
            actual_total = completed_actual_total + cur_step_elapsed
        else:
            actual_total = completed_actual_total
            cur_step_elapsed = 0.0
    else:
        actual_total = completed_actual_total

    cur_step_overtime = max(0.0, cur_step_elapsed - cur_step_planned) if cur_step_planned > 0 else 0.0
    total_overtime = max(0.0, actual_total - effective_planned_total) if effective_planned_total > 0 else 0.0
    is_overtime = (total_overtime > 0.5) or (cur_step_overtime > 0.5)

    if finished_ok:
        ratio = 1.0
        remaining = 0.0
    elif effective_planned_total <= 0.0:
        ratio = 0.0
        remaining = 0.0
    else:
        cur_contrib = min(cur_step_elapsed, cur_step_planned) if cur_step_planned > 0 else 0.0
        ratio = (completed_planned_weight + cur_contrib) / effective_planned_total
        ratio = max(0.0, min(0.99, ratio))
        cur_rem = max(0.0, cur_step_planned - cur_step_elapsed)
        remaining = max(0.0, cur_rem + remaining_future_planned)

    return LiveTimingSnapshot(
        progress_ratio=round(ratio, 4),
        progress_percent=int(round(ratio * 100)),
        actual_total_sec=round(actual_total, 2),
        effective_planned_total_sec=round(effective_planned_total, 2),
        remaining_sec=round(remaining, 2),
        overtime_sec=round(total_overtime, 2),
        is_overtime=is_overtime,
        current_step=current_step,
        current_step_elapsed_sec=round(cur_step_elapsed, 2),
        current_step_planned_sec=round(cur_step_planned, 2),
        current_step_overtime_sec=round(cur_step_overtime, 2),
        estimate_source=plan.estimate_source,
        sub_progress_calibrated=sub_calibrated,
    )
