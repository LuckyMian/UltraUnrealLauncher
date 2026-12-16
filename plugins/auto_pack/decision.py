"""AutoPack 的纯函数决策引擎。

函数只消费字典和基本值，服务调用及文件操作由 orchestrator 负责，因此可在无 Qt、无外部插件时独立测试。
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .models import (
    DEFAULT_SLIM_MODE,
    SLIM_MODE_CATEGORIES,
    SLIM_MODE_LABELS,
    Decision,
    NodeStatus,
    PackStrategy,
    SlimMode,
    StepId,
    StepValidationResult,
    normalize_enabled_steps,
    normalize_slim_mode,
    resolve_oss_publish_targets,
)
from .pre_check import run_pre_checks


def _bool(value: Any) -> bool:
    return bool(value)


def _manifest_compatible(state: Mapping[str, Any], preset: Mapping[str, Any]) -> tuple[bool, str]:
    if not state.get("manifest_exists") or not state.get("manifest_valid"):
        return False, "缺少有效的历史 PakManifest.json，属于首次打包或历史基线损坏"
    manifest = state.get("manifest") if isinstance(state.get("manifest"), Mapping) else {}
    expected_mode = str(preset.get("pack_mode") or preset.get("expected_pack_mode") or "io")
    expected_size = int(preset.get("split_pak_size_mb", preset.get("expected_split_size_mb", 256)))
    expected_io = int(preset.get("io_response_version", state.get("expected_io_response_version", 2)))
    if str(manifest.get("mode", "")) != expected_mode:
        return False, "历史打包格式与当前预设不一致"
    if int(manifest.get("split_size_mb", -1)) != expected_size:
        return False, "历史分包大小与当前预设不一致"
    if expected_mode == "io" and int(manifest.get("io_response_version", -1)) != expected_io:
        return False, "IO response version 已变化"
    return True, "历史基线与当前打包参数兼容"


def decide_environment(
    preset: Mapping[str, Any],
    project_state: Mapping[str, Any],
    *,
    engines: list[Mapping[str, Any]] | None = None,
    toolchains: list[Mapping[str, Any]] | None = None,
) -> Decision:
    """判断引擎和 MSVC 是否满足执行前提。"""
    engine_dir = str(preset.get("engine_dir") or "").strip()
    association = str(project_state.get("engine_association") or "").strip()
    engine = project_state.get("engine") if isinstance(project_state.get("engine"), Mapping) else {}
    if not engine and project_state.get("engine_version"):
        engine = {"version": str(project_state.get("engine_version"))}
    available_engines = list(engines or [])
    if engine_dir and not engine:
        return Decision(False, "error", "预设指定的引擎目录尚未通过引擎服务校验", NodeStatus.FAILED)
    if engine_dir and engine.get("error"):
        return Decision(False, "error", str(engine["error"]), NodeStatus.FAILED)
    if not engine_dir and project_state.get("has_uproject") and project_state.get("engine_resolve_error"):
        return Decision(False, "error", str(project_state["engine_resolve_error"]), NodeStatus.FAILED)
    if not engine_dir and not project_state.get("has_uproject"):
        if not available_engines:
            return Decision(False, "error", "项目尚未拉取，且本机没有可用 Unreal Engine", NodeStatus.FAILED)
        reason = "项目尚未拉取，先验证本机引擎和 MSVC，项目同步完成后再精确匹配 EngineAssociation"
    else:
        version = str(engine.get("version") or project_state.get("engine_version") or "")
        if association and version and not (version == association or version.startswith(association + ".")):
            return Decision(False, "error", f"工程 EngineAssociation={association} 与引擎版本 {version} 不匹配", NodeStatus.FAILED)
        reason = f"引擎检查通过：{version or engine_dir or '已解析本机引擎'}"
    selected_msvc = str(preset.get("msvc_version") or "").strip()
    available_toolchains = list(toolchains or project_state.get("toolchains") or [])
    if selected_msvc:
        matching = [row for row in available_toolchains if selected_msvc in str(row.get("version", "")) or selected_msvc == str(row.get("family", ""))]
        if not matching:
            return Decision(False, "error", f"未找到预设要求的 MSVC 工具链：{selected_msvc}", NodeStatus.FAILED)
        reason += f"，MSVC {matching[0].get('version') or matching[0].get('family')} 已就绪"
    elif not available_toolchains and project_state.get("requires_compiler", True):
        return Decision(False, "error", "未发现可用的完整 x64 MSVC 工具链", NodeStatus.FAILED)
    else:
        reason += "，存在可用的 MSVC 工具链"
    return Decision(True, "continue", reason, NodeStatus.SUCCESS, {"engine": dict(engine), "association": association})


def decide_project_sync(state: Mapping[str, Any], *, pull_only: bool = False) -> Decision:
    """判断项目是需要 checkout、还原后同步、SVN 更新还是直接通过。"""
    if state.get("svn_check_failed") or state.get("ok") is False:
        if state.get("locked"):
            return Decision(True, "cleanup_and_reinspect", "SVN 工作副本被锁定，先执行 cleanup 后重新检查", NodeStatus.RUNNING)
        detail = str(state.get("error") or "SVN 状态检查失败或超时").strip()
        return Decision(
            False,
            "svn_check_failed",
            f"SVN 状态检查失败：{detail}",
            NodeStatus.FAILED,
            {"error": detail, "timed_out": bool(state.get("timed_out"))},
        )
    if state.get("incomplete"):
        return Decision(
            True,
            "update",
            "检测到 SVN 工作副本不完整（上次拉取中断），将先 cleanup 并执行 svn update 续拉补全",
            NodeStatus.RUNNING,
            {"incomplete": True},
        )
    root_exists = _bool(state.get("root_exists"))
    has_svn = _bool(state.get("has_svn"))
    has_uproject = _bool(state.get("has_uproject"))
    svn_url = str(state.get("svn_url") or "").strip()
    if not root_exists or bool(state.get("dir_empty")) or (not has_svn and not has_uproject):
        if not svn_url:
            return Decision(False, "missing_svn_url", "工程目录需要初始化，但没有可用的 SVN 地址，请在 OSS 预设第一行填写 SVN 地址", NodeStatus.FAILED)
        return Decision(True, "slim_restore", "工程目录为空、缺少版本控制元数据或处于瘦身态，将执行安全还原并 checkout", NodeStatus.RUNNING)
    if has_svn and not has_uproject:
        return Decision(True, "revert_and_update", "保留 .svn 但缺少 .uproject，将先 svn revert -R 再同步远端", NodeStatus.RUNNING)
    if not has_svn and has_uproject:
        return Decision(True, "local_only", "当前目录有工程文件但未纳入 SVN，跳过远端同步", NodeStatus.SKIPPED)
    if state.get("locked"):
        return Decision(True, "cleanup_and_reinspect", "SVN 工作副本被锁定，先执行 cleanup 后重新检查", NodeStatus.RUNNING)
    conflicts = list(state.get("conflicts") or [])
    local_changes = list(state.get("local_changes") or [])
    if conflicts:
        return Decision(False, "pause", f"SVN 存在 {len(conflicts)} 个冲突文件，请处理后继续", NodeStatus.PAUSED, {"conflicts": conflicts})
    if local_changes:
        if pull_only:
            if state.get("remote_updates"):
                return Decision(
                    True,
                    "update",
                    f"已开启「项目仓库仅拉取不提交」，忽略 {len(local_changes)} 项本地改动并自动执行 svn update",
                    NodeStatus.RUNNING,
                    {"local_changes": local_changes, "pull_only": True},
                )
            return Decision(
                True,
                "ready",
                f"已开启「项目仓库仅拉取不提交」，忽略 {len(local_changes)} 项本地改动且远端已是最新",
                NodeStatus.SUCCESS,
                {"local_changes": local_changes, "pull_only": True},
            )
        return Decision(False, "pause", f"SVN 存在 {len(local_changes)} 个未提交改动，请处理后继续", NodeStatus.PAUSED, {"local_changes": local_changes})
    if state.get("remote_updates"):
        return Decision(True, "update", "本地工作副本干净，检测到远端更新，将自动 svn update", NodeStatus.RUNNING)
    return Decision(True, "ready", "SVN 工作副本干净且已是最新", NodeStatus.SUCCESS)


def decide_editor_build(editor: Mapping[str, Any]) -> Decision:
    """判断工程编译动作：含 C++ 目标或源码插件时无论如何均强制重新编译。"""
    targets = list(editor.get("editor_targets") or [])
    code_plugins = list(editor.get("code_plugins") or [])
    if not targets and not code_plugins:
        return Decision(True, "skip", "纯蓝图工程且没有源码插件，无需编译 Editor", NodeStatus.SKIPPED)
    reasons: list[str] = []
    if not editor.get("receipt_exists"):
        reasons.append("缺少 Editor target receipt")
    if not editor.get("modules_valid"):
        reasons.append("Editor modules 或 DLL 不完整")
    if editor.get("build_id_match") is False:
        reasons.append("工程二进制 BuildId 与当前引擎不一致")
    if editor.get("source_newer"):
        reasons.append("Source 或源码插件更新时间晚于 receipt")
    if editor.get("plugin_binaries_valid") is False:
        reasons.append("源码插件二进制不完整")
    prefix = "按自动打包规则强制重新编译工程 Editor"
    reason = f"{prefix}（{'；'.join(reasons)}）" if reasons else prefix
    return Decision(True, "build_editor", reason, NodeStatus.RUNNING, {"reasons": reasons, "forced": True})


def decide_runtime_build(runtime: Mapping[str, Any], *, did_build_editor: bool = False, cooked_exists: bool = False) -> Decision:
    """判断运行时构建动作：无论现有运行时是否就绪，均强制重新构建运行时。"""
    del runtime, did_build_editor
    if cooked_exists:
        return Decision(
            True,
            "stage_skip_cook",
            "按自动打包规则强制重新构建运行时，将执行 Build+Stage 并复用现有 Cooked 目录",
            NodeStatus.RUNNING,
            {"full_cook_done_in_stage": False, "forced": True},
        )
    return Decision(
        True,
        "stage_with_cook",
        "按自动打包规则强制重新构建运行时，且当前无 Cooked 目录，将 Build+Stage 并在本步骤完成首次全量 Cook",
        NodeStatus.RUNNING,
        {"full_cook_done_in_stage": True, "forced": True},
    )


def decide_cook(
    state: Mapping[str, Any],
    preset: Mapping[str, Any] | None = None,
    *,
    full_cook_done_in_stage: bool = False,
) -> Decision:
    if full_cook_done_in_stage:
        return Decision(True, "skip", "构建运行时步骤已完成全量 Cook，跳过重复烘焙", NodeStatus.SKIPPED, {"iterate": False})
    reasons: list[str] = []
    if not state.get("cooked_target_exists") and not state.get("cooked", {}).get("target_exists"):
        reasons.append("Cooked 目录不存在或为空")
    if not state.get("has_metadata") and not state.get("cooked", {}).get("has_metadata"):
        reasons.append("缺少增量 Cook Metadata")
    compatible, compatibility_reason = _manifest_compatible(state, preset or {})
    if not compatible:
        reasons.append(compatibility_reason)
    if state.get("shader_mismatch") or state.get("cooked", {}).get("shader_mismatch"):
        reasons.append(str(state.get("shader_mismatch_reason") or state.get("cooked", {}).get("shader_mismatch_reason") or "着色器产物与预设不一致"))
    if state.get("engine_changed"):
        reasons.append("上次 Cook 使用的引擎版本已变化")
    if reasons:
        return Decision(True, "full_cook", "；".join(dict.fromkeys(reasons)), NodeStatus.RUNNING, {"iterate": False, "refresh_ufs_manifest": True})
    return Decision(True, "incremental_cook", "缓存、Metadata、历史基线和着色器配置完整，执行增量 Cook", NodeStatus.RUNNING, {"iterate": True, "refresh_ufs_manifest": True})


def _is_full_required(state: Mapping[str, Any], preset: Mapping[str, Any]) -> tuple[bool, str]:
    return _manifest_compatible(state, preset)


def decide_pack_strategy(
    state: Mapping[str, Any],
    patch_preview: Mapping[str, Any] | None = None,
    preset: Mapping[str, Any] | None = None,
) -> Decision:
    preset = preset or {}
    compatible, reason = _is_full_required(state, preset)
    if not compatible:
        return Decision(True, "full", reason, NodeStatus.SUCCESS, {"strategy": PackStrategy.FULL.value})
    preview = patch_preview or {}
    if preview.get("no_changes"):
        return Decision(False, "pause", "当前内容没有变化，无需重新打包", NodeStatus.PAUSED, {"strategy": PackStrategy.PATCH.value, "no_changes": True})
    bloat = preview.get("bloat_stats") if isinstance(preview.get("bloat_stats"), Mapping) else {}
    deleted_count = int(preview.get("deleted_count", 0) or 0)
    sensitive_deleted = list(preview.get("sensitive_deleted") or [])
    allow_deletes = bool(preset.get("allow_shadowed_deletes", False))
    compact = bool(bloat.get("compact_recommended")) or (deleted_count > 0 and not allow_deletes) or bool(sensitive_deleted)
    version = str(preview.get("version") or state.get("manifest", {}).get("version") or "")
    # PATCH ??????????????????? 9 ??????????????
    # ?? COMPACT ????????????????????
    if version and preview.get("patch_rollover", False):
        compact = True
    else:
        parts = version.split(".")
        if len(parts) == 2 and parts[1].isdigit() and int(parts[1]) % 10 == 9:
            compact = True
    if compact:
        return Decision(True, "compact", "补丁膨胀、删除文件或敏感删除触发 COMPACT 合包", NodeStatus.SUCCESS, {"strategy": PackStrategy.COMPACT.value})
    return Decision(True, "patch", "历史基线兼容且变更适合增量补丁", NodeStatus.SUCCESS, {"strategy": PackStrategy.PATCH.value})


def decide_fallback_pack_strategy(
    state: Mapping[str, Any],
    preset: Mapping[str, Any] | None = None,
) -> Decision:
    """当步骤 7（打包预览与策略）被跳过、但仍需执行步骤 8（执行打包）时的兜底策略。"""
    preset_map = preset or {}
    compatible, reason = _manifest_compatible(state, preset_map)
    if not compatible:
        return Decision(
            True,
            PackStrategy.FULL.value,
            f"已跳过步骤 7 打包预览；{reason}，自动采用 FULL 全量策略",
            NodeStatus.SUCCESS,
            {"strategy": PackStrategy.FULL.value, "fallback": True},
        )
    configured = str(preset_map.get("pack_strategy") or PackStrategy.PATCH.value).strip().lower()
    if configured not in {PackStrategy.FULL.value, PackStrategy.COMPACT.value, PackStrategy.PATCH.value}:
        configured = PackStrategy.PATCH.value
    return Decision(
        True,
        configured,
        f"已跳过步骤 7 打包预览，沿用 OSS 预设策略 {configured.upper()} 执行打包",
        NodeStatus.SUCCESS,
        {"strategy": configured, "fallback": True},
    )


def validate_pipeline_steps(
    enabled_steps: Mapping[Any, Any] | None,
    preset: Mapping[str, Any] | None = None,
    project_state: Mapping[str, Any] | None = None,
    *,
    slim_mode: SlimMode | str = DEFAULT_SLIM_MODE,
) -> StepValidationResult:
    """在启动自动打包前，根据步骤勾选组合与当前工程磁盘状态检查前置依赖问题。

    - blocking：确定会导致失败或无意义执行的硬性问题（弹窗阻断启动）；
    - warnings：存在明显风险但用户可能有明确意图继续的问题（弹窗确认后可继续）。
    """
    steps = normalize_enabled_steps(dict(enabled_steps) if isinstance(enabled_steps, Mapping) else None)
    preset_map = dict(preset or {})
    state = dict(project_state or {})
    blocking: list[str] = []
    warnings: list[str] = []

    if not any(steps.values()):
        blocking.append("当前未勾选任何步骤，请至少勾选一个要执行的步骤。")
        return StepValidationResult(blocking=blocking, warnings=warnings)

    needs_project_files = any(
        steps[s]
        for s in (
            StepId.EDITOR_BUILD,
            StepId.RUNTIME_BUILD,
            StepId.COOK,
            StepId.PREVIEW,
            StepId.PACK,
        )
    )
    needs_editor_binaries = steps[StepId.RUNTIME_BUILD] or steps[StepId.COOK]
    needs_cooked_and_runtime = steps[StepId.PREVIEW] or steps[StepId.PACK]

    # 1. 前置步骤 3（项目同步 / 初始化）缺失且本地工程未就绪
    if not steps[StepId.PROJECT_SYNC] and needs_project_files and state:
        root_exists = _bool(state.get("root_exists"))
        dir_empty = _bool(state.get("dir_empty"))
        has_uproject = _bool(state.get("has_uproject"))
        if not root_exists or dir_empty or not has_uproject:
            blocking.append(
                "未勾选「3. 项目同步 / 初始化」，但当前本地工程目录不存在、为空或缺少 .uproject，后续编译 / Cook / 打包步骤无法执行。请勾选步骤 3 或先初始化工程。"
            )

    # 2. 前置步骤 4（工程编译）缺失，但 C++ 工程缺少有效 Editor 二进制
    if not steps[StepId.EDITOR_BUILD] and needs_editor_binaries and state:
        editor = state.get("editor") if isinstance(state.get("editor"), Mapping) else {}
        targets = list(editor.get("editor_targets") or [])
        code_plugins = list(editor.get("code_plugins") or [])
        if targets or code_plugins:
            receipt_ok = _bool(editor.get("receipt_exists"))
            modules_ok = _bool(editor.get("modules_valid"))
            if not receipt_ok or not modules_ok:
                warnings.append(
                    "未勾选「4. 工程编译」，但检测到工程含 C++ 目标或源码插件且本地 Editor 二进制不完整，直接执行「构建运行时」或「自动 Cook」可能会失败。"
                )

    # 3. 前置步骤 5（构建运行时）缺失，但本地尚未生成就绪的运行时产物
    if not steps[StepId.RUNTIME_BUILD] and needs_cooked_and_runtime and state:
        runtime = state.get("runtime") if isinstance(state.get("runtime"), Mapping) else {}
        if runtime and not _bool(runtime.get("runtime_ready")):
            warnings.append(
                "未勾选「5. 构建运行时」，且当前未检测到就绪的运行时构建产物（StagedBuilds / NonUFS 清单），直接执行「打包预览」或「执行打包」可能会失败。"
            )

    # 4. 步骤 5 与步骤 6（自动 Cook）同时未勾选，且本地没有 Cooked 目录
    if not steps[StepId.RUNTIME_BUILD] and not steps[StepId.COOK] and needs_cooked_and_runtime and state:
        cooked = state.get("cooked") if isinstance(state.get("cooked"), Mapping) else {}
        cooked_exists = _bool(cooked.get("target_exists")) or _bool(state.get("cooked_target_exists"))
        if cooked and not cooked_exists:
            blocking.append(
                "已同时取消勾选「5. 构建运行时」和「6. 自动 Cook」，但当前本地缺少 Cooked 资产目录，无法执行「打包预览」或「执行打包」。请至少勾选步骤 5 或步骤 6。"
            )

    # 5. 前置步骤 7（打包预览与策略）未勾选，但勾选了步骤 8（执行打包）
    if not steps[StepId.PREVIEW] and steps[StepId.PACK]:
        warnings.append(
            "未勾选「7. 打包预览与策略」但勾选了「8. 执行打包」：将跳过变更预览与自动策略判定（含敏感删除自动转 COMPACT），直接按基线兼容性或 OSS 预设策略打包。"
        )

    # 6. 前置步骤 8（执行打包）未勾选，但勾选了步骤 10（执行发布）
    enable_local, enable_cloud = resolve_oss_publish_targets(preset_map)
    if steps[StepId.PUBLISH]:
        if not steps[StepId.PACK] and (enable_local or enable_cloud) and state:
            manifest_ok = _bool(state.get("manifest_exists")) and _bool(state.get("manifest_valid"))
            if not manifest_ok:
                blocking.append(
                    "未勾选「8. 执行打包」但勾选了「10. 执行发布」，且当前 Release 目录缺少有效的 PakManifest.json 打包产物，无法直接发布。请勾选步骤 8 或先完成本地打包。"
                )
        if enable_local and not str(preset_map.get("local_store_dir") or preset_map.get("local_store") or "").strip():
            warnings.append(
                "已勾选「10. 执行发布」且 OSS 预设启用了本地存储，但未填写本地存储目录，执行发布时将会失败。"
            )

    # 7. 步骤 11（项目瘦身）的瘦身模式安全校验
    if steps[StepId.SLIM]:
        resolved_mode = normalize_slim_mode(slim_mode)
        svn_url = str(preset_map.get("svn_url") or state.get("svn_url") or "").strip()
        has_svn = _bool(state.get("has_svn"))
        if resolved_mode == SlimMode.REMOVE_ALL and state and not svn_url and not has_svn:
            blocking.append(
                "已勾选「11. 项目瘦身（全部移除，仅保留配置）」，但未配置 SVN 仓库地址且本地不存在 .svn，全部移除后下次将无法从远端拉取 SVN 工程。请先在 OSS 预设中填写 SVN 地址或改选其他瘦身模式。"
            )
        if resolved_mode == SlimMode.KEEP_SVN_ONLY and state and not has_svn and not steps[StepId.PROJECT_SYNC]:
            blocking.append(
                "已勾选「11. 项目瘦身（仅保留 .svn 文件夹）」，但当前工程目录未检测到 .svn 且未勾选「3. 项目同步 / 初始化」，无法保留 .svn 瘦身。"
            )
        if resolved_mode in {SlimMode.KEEP_SVN_ONLY, SlimMode.REMOVE_ALL} and steps[StepId.PACK] and not steps[StepId.PUBLISH]:
            warnings.append(
                "已勾选「8. 执行打包」和「11. 项目瘦身」（当前瘦身模式会清理 Release 目录），但未勾选「10. 执行发布」，打包产物在未发布前即会被清理。"
            )

    return StepValidationResult(blocking=blocking, warnings=warnings)


# 兼容可能使用计划中名称的调用方。
decide_pre_check = run_pre_checks
decide_engine_check = decide_environment
decide_project_state = decide_project_sync
decide_runtime = decide_runtime_build
decide_cook_mode = decide_cook
decide_strategy = decide_pack_strategy


def decide_pre_publish(pack_mode: str) -> Decision:
    """步骤 9：发布前检查（当前暂未开发，顺序跳过不阻塞后续步骤 10 执行发布）。"""
    if str(pack_mode) == "publish":
        return Decision(
            True,
            "skip",
            "发布前检查暂未开发，本次跳过并继续执行步骤 10（执行发布）",
            NodeStatus.SKIPPED,
            {"implemented": False},
        )
    return Decision(True, "skip", "本地打包模式，无需发布前检查", NodeStatus.SKIPPED)


def decide_publish(pack_mode: str, preset: Mapping[str, Any] | None = None) -> Decision:
    """步骤 10：执行发布，结合 OSS 预设的本地/云端存储勾选判定实际发布动作。"""
    if str(pack_mode) != "publish":
        return Decision(True, "skip", "本地打包模式，跳过发布", NodeStatus.SKIPPED)
    if preset is not None:
        enable_local, enable_cloud = resolve_oss_publish_targets(dict(preset))
        if not enable_local and not enable_cloud:
            return Decision(
                True,
                "skip",
                "OSS 预设未勾选本地存储或云端存储，跳过上传发布",
                NodeStatus.SKIPPED,
                {"enable_local_store": False, "enable_cloud_store": False},
            )
        targets: list[str] = []
        if enable_local:
            targets.append("本地存储")
        if enable_cloud:
            targets.append("云端存储")
        target_summary = " + ".join(targets)
        return Decision(
            True,
            "publish",
            f"将按 OSS 预设执行发布（目标：{target_summary}）",
            NodeStatus.RUNNING,
            {
                "enable_local_store": enable_local,
                "enable_cloud_store": enable_cloud,
            },
        )
    return Decision(
        True,
        "publish",
        "打包并发布模式，将执行发布",
        NodeStatus.RUNNING,
        {},
    )


def decide_slim(
    slim_mode: SlimMode | str = DEFAULT_SLIM_MODE,
    preset: Mapping[str, Any] | None = None,
    project_state: Mapping[str, Any] | None = None,
) -> Decision:
    """步骤 11：根据所选瘦身模式判定要清理的目录分类与执行参数。"""
    mode = normalize_slim_mode(slim_mode)
    categories = list(SLIM_MODE_CATEGORIES[mode])
    label = SLIM_MODE_LABELS[mode]
    preset_map = dict(preset or {})
    state = dict(project_state or {})
    svn_url = str(preset_map.get("svn_url") or state.get("svn_url") or "").strip()

    if mode == SlimMode.REMOVE_ALL and state and not svn_url and not _bool(state.get("has_svn")):
        return Decision(
            False,
            "missing_svn_url",
            "未配置 SVN 仓库地址且本地不存在 .svn，禁止执行「全部移除」瘦身（避免下次无法从远端拉取 SVN 工程）",
            NodeStatus.FAILED,
            {"slim_mode": mode.value, "categories": categories},
        )

    # 删除 Release 时由 oss_publisher 原子备份 PakManifest.json 到应用数据目录，
    # 此处设 preserve_pak_manifest=False 确保磁盘目录严格符合「仅保留 .svn」或「全部移除」，
    # 下次自动打包通过 slim_restore 时会自动从备份恢复 PakManifest.json。
    preserve_pak_manifest = mode == SlimMode.SAVED_ONLY
    return Decision(
        True,
        "slim",
        f"将执行项目瘦身：{label}",
        NodeStatus.RUNNING,
        {
            "slim_mode": mode.value,
            "label": label,
            "categories": categories,
            "preserve_pak_manifest": preserve_pak_manifest,
        },
    )


def project_root_from_preset(preset: Mapping[str, Any]) -> Path | None:
    raw = str(preset.get("project_root") or "").strip()
    return Path(raw).expanduser() if raw else None
