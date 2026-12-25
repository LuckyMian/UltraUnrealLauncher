"""自动打包对外接口。启动、恢复和互斥判断均在控制器所属线程串行执行。"""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal

from .diagnostics import redact
from .models import PipelineConfig, StepId, publication_preset
from .timing_estimator import estimate_pipeline_plan

MAX_REASON_LENGTH = 240
MAX_ALERT_ITEMS = 10
MAX_REL_PATH_LENGTH = 80
BYTES_PER_GB = 1024 ** 3

_TRACEBACK_RE = re.compile(r"(?is)\btraceback\s*\(most recent call last\):.*")
_USER_HOME_WIN_RE = re.compile(r"(?i)\b[a-z]:\\users\\[^\\\s]+", re.ASCII)
_USER_HOME_POSIX_RE = re.compile(r"(?i)/(?:home|users)/[^/\s]+", re.ASCII)


def sanitize_reason(text: Any, *, max_len: int = MAX_REASON_LENGTH) -> str:
    """对透传原因或告警摘要执行脱敏、去堆栈、折叠空白并截断至长度上限。"""
    if text is None:
        return ""
    cleaned = str(text)
    if not cleaned.strip():
        return ""
    cleaned = _TRACEBACK_RE.sub("", cleaned)
    cleaned = redact(cleaned)
    cleaned = _USER_HOME_WIN_RE.sub("<USER_DIR>", cleaned)
    cleaned = _USER_HOME_POSIX_RE.sub("<USER_DIR>", cleaned)
    cleaned = re.sub(r"[\r\n\t]+", " ", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    if max_len > 0 and len(cleaned) > max_len:
        if max_len == 1:
            return cleaned[:1]
        return cleaned[: max_len - 1].rstrip() + "…"
    return cleaned


def _normalize_drive(raw_drive: Any, fallback_path: Any = "") -> str:
    """规范化盘符/根锚点（如 E:\\），不暴露完整绝对目录路径。"""
    for candidate in (raw_drive, fallback_path):
        text = str(candidate or "").strip()
        if not text:
            continue
        if len(text) >= 2 and text[1] == ":" and text[0].isalpha():
            return f"{text[0].upper()}:\\"
        anchor = Path(text).anchor
        if anchor:
            if len(anchor) >= 2 and anchor[1] == ":" and anchor[0].isalpha():
                return f"{anchor[0].upper()}:\\"
            return anchor
    return ""


def _sanitize_rel_path(raw_path: Any, *, max_len: int = MAX_REL_PATH_LENGTH) -> str:
    """将 SVN 路径规范化为脱敏相对路径并限制单条长度。"""
    text = str(raw_path or "").strip()
    if not text:
        return ""
    text = text.replace("\\", "/")
    # 剥离意外出现的盘符或根斜杠，严禁上传绝对路径
    text = re.sub(r"^[A-Za-z]:/+", "", text)
    text = text.lstrip("/")
    text = re.sub(r"[\r\n\t]+", " ", text).strip()
    if max_len > 0 and len(text) > max_len:
        if max_len == 1:
            return text[:1]
        return text[: max_len - 1] + "…"
    return text


def _format_number(value: Any) -> int | float:
    num = float(value)
    return int(num) if num.is_integer() else round(num, 2)


def _lookup_step_entry(result: dict[str, Any], step_id: int) -> dict[str, Any]:
    steps = result.get("steps")
    if not isinstance(steps, dict):
        return {}
    entry = steps.get(step_id)
    if entry is None:
        entry = steps.get(str(step_id))
    return entry if isinstance(entry, dict) else {}


def _extract_step_payload(step_entry: dict[str, Any]) -> dict[str, Any]:
    """提取步骤结构化 result，兼容平铺与 step_entry['result']['result'] 嵌套两种形态。"""
    top = step_entry.get("result")
    if not isinstance(top, dict):
        return {}
    nested = top.get("result")
    if isinstance(nested, dict):
        merged = dict(top)
        for key, value in nested.items():
            if key not in merged or merged[key] in (None, "", [], {}):
                merged[key] = value
        return merged
    return dict(top)


def _extract_common_alert_fields(result: dict[str, Any], *, step_id: int) -> dict[str, Any]:
    timing = result.get("timing") if isinstance(result.get("timing"), dict) else {}
    return {
        "schema_version": 1,
        "trigger": "manual",
        "run_id": str(result.get("run_id") or timing.get("run_id") or ""),
        "project_name": str(result.get("project_name") or timing.get("project_name") or ""),
        "preset_name": str(result.get("preset_name") or timing.get("preset_name") or ""),
        "preset_id": str(result.get("preset_id") or timing.get("preset_id") or ""),
        "pack_mode": str(result.get("pack_mode") or timing.get("pack_mode") or "publish"),
        "step": StepId(step_id).label,
        "step_id": int(step_id),
    }


def _build_disk_alert_payload(
    result: dict[str, Any],
    *,
    status: str,
    reason: str,
) -> dict[str, Any] | None:
    if result.get("trigger") != "manual" or result.get("cancelled"):
        return None
    if status != "failed" or result.get("interrupted_step") != int(StepId.PRE_CHECK):
        return None

    step_entry = _lookup_step_entry(result, int(StepId.PRE_CHECK))
    step_res = step_entry.get("result") if isinstance(step_entry.get("result"), dict) else {}
    failed_checks = step_res.get("failed_checks")
    if not isinstance(failed_checks, list):
        checks = step_res.get("checks")
        failed_checks = [c for c in checks if isinstance(c, dict) and not c.get("ok")] if isinstance(checks, list) else []

    disk_check = next(
        (c for c in failed_checks if isinstance(c, dict) and c.get("check_id") == "disk_space"),
        None,
    )
    if disk_check is None:
        return None

    details = disk_check.get("details") if isinstance(disk_check.get("details"), dict) else {}
    raw_min_gb = details.get("min_free_disk_gb", step_res.get("min_free_disk_gb", 0))
    try:
        min_free_gb: int | float = _format_number(raw_min_gb)
    except (TypeError, ValueError):
        min_free_gb = 0
    required_bytes = int(float(min_free_gb) * BYTES_PER_GB) if min_free_gb > 0 else 0

    raw_disks = details.get("disks") if isinstance(details.get("disks"), list) else []
    failed_disks: list[dict[str, Any]] = []
    has_space_low = False

    for item in raw_disks:
        if not isinstance(item, dict) or item.get("ok", False):
            continue
        drive = _normalize_drive(item.get("drive"), item.get("probe_path"))
        labels = [str(lb) for lb in (item.get("labels") or []) if str(lb).strip()]
        raw_req = item.get("required_gb", min_free_gb)
        try:
            req_gb: int | float = _format_number(raw_req)
        except (TypeError, ValueError):
            req_gb = min_free_gb
        err_text = sanitize_reason(item.get("error") or "", max_len=160)

        free_bytes = item.get("free_bytes")
        free_gb_val = item.get("free_gb")
        total_gb_val = item.get("total_gb")

        if free_bytes is not None:
            try:
                fb_int = int(free_bytes)
                req_bytes = int(float(req_gb) * BYTES_PER_GB) if req_gb else required_bytes
                if fb_int < req_bytes:
                    has_space_low = True
                free_gb = round(float(free_gb_val) if free_gb_val is not None else (fb_int / BYTES_PER_GB), 2)
                total_gb = (
                    round(float(total_gb_val), 2)
                    if total_gb_val is not None
                    else (round(int(item["total_bytes"]) / BYTES_PER_GB, 2) if item.get("total_bytes") is not None else None)
                )
                shortage_gb = round(max(0.0, float(req_gb) - free_gb), 2)
                failed_disks.append(
                    {
                        "drive": drive,
                        "disk_path": drive,
                        "labels": labels,
                        "free_gb": free_gb,
                        "total_gb": total_gb,
                        "required_gb": req_gb,
                        "shortage_gb": shortage_gb,
                        "error": err_text,
                    }
                )
                continue
            except (TypeError, ValueError):
                pass

        if free_gb_val is not None and not err_text:
            try:
                free_gb = round(float(free_gb_val), 2)
                if free_gb < float(req_gb):
                    has_space_low = True
                total_gb = round(float(total_gb_val), 2) if total_gb_val is not None else None
                shortage_gb = round(max(0.0, float(req_gb) - free_gb), 2)
                failed_disks.append(
                    {
                        "drive": drive,
                        "disk_path": drive,
                        "labels": labels,
                        "free_gb": free_gb,
                        "total_gb": total_gb,
                        "required_gb": req_gb,
                        "shortage_gb": shortage_gb,
                        "error": "",
                    }
                )
                continue
            except (TypeError, ValueError):
                pass

        failed_disks.append(
            {
                "drive": drive,
                "disk_path": drive,
                "labels": labels,
                "free_gb": None,
                "total_gb": None,
                "required_gb": req_gb,
                "shortage_gb": None,
                "error": err_text or "磁盘空间探测失败",
            }
        )

    alert_type = "disk_space_low" if has_space_low else "disk_probe_error"
    summary = sanitize_reason(disk_check.get("message") or reason or step_entry.get("message"))
    payload = _extract_common_alert_fields(result, step_id=int(StepId.PRE_CHECK))
    payload.update(
        {
            "alert_type": alert_type,
            "severity": "error",
            "min_free_gb": min_free_gb,
            "disks": failed_disks,
            "summary": summary,
        }
    )
    return payload


def _build_svn_conflict_alert_payload(
    result: dict[str, Any],
    *,
    status: str,
    reason: str,
) -> dict[str, Any] | None:
    if result.get("trigger") != "manual" or result.get("cancelled"):
        return None
    if status not in {"paused", "failed"} or result.get("interrupted_step") != int(StepId.PROJECT_SYNC):
        return None

    step_entry = _lookup_step_entry(result, int(StepId.PROJECT_SYNC))
    data = _extract_step_payload(step_entry)
    raw_conflicts = data.get("conflicts")
    if not isinstance(raw_conflicts, list) or not raw_conflicts:
        return None

    conflict_files: list[dict[str, str]] = []
    for item in raw_conflicts[:MAX_ALERT_ITEMS]:
        if isinstance(item, dict):
            rel = _sanitize_rel_path(item.get("path") or item.get("rel_path") or "")
            if not rel:
                continue
            label = sanitize_reason(item.get("label") or item.get("status") or "冲突", max_len=32) or "冲突"
            conflict_files.append({"path": rel, "label": label})
        else:
            rel = _sanitize_rel_path(item)
            if rel:
                conflict_files.append({"path": rel, "label": "冲突"})

    if not conflict_files:
        return None

    try:
        declared_count = int(data.get("conflict_count") or 0)
    except (TypeError, ValueError):
        declared_count = 0
    conflict_count = max(declared_count, len(raw_conflicts), len(conflict_files))
    conflict_truncated = bool(data.get("conflict_truncated")) or conflict_count > len(conflict_files)

    sync_stage = str(data.get("sync_stage") or "").strip()
    if sync_stage not in {"pre_update_check", "post_update"}:
        sync_stage = "post_update"

    payload = _extract_common_alert_fields(result, step_id=int(StepId.PROJECT_SYNC))
    if not payload["project_name"] and data.get("project_name"):
        payload["project_name"] = str(data.get("project_name"))

    summary = sanitize_reason(reason or step_entry.get("message"))
    if not summary:
        preview = "、".join(item["path"] for item in conflict_files[:5])
        suffix = " 等" if conflict_count > 5 else ""
        stage_text = "SVN 更新前检查发现冲突" if sync_stage == "pre_update_check" else "SVN 更新后产生冲突"
        proj = payload["project_name"] or payload["preset_name"] or "当前项目"
        summary = sanitize_reason(
            f"{stage_text}，已中断：项目 {proj} 共 {conflict_count} 个冲突文件（{preview}{suffix}），请人工解决冲突后继续"
        )

    payload.update(
        {
            "alert_type": "svn_conflict",
            "severity": "error" if status == "failed" else "warning",
            "sync_stage": sync_stage,
            "conflict_count": conflict_count,
            "conflict_files": conflict_files,
            "conflict_truncated": conflict_truncated,
            "summary": summary,
        }
    )
    return payload


def _build_svn_lock_cleanup_alert_payload(
    result: dict[str, Any],
    *,
    status: str,
    reason: str,
) -> dict[str, Any] | None:
    if result.get("trigger") != "manual" or result.get("cancelled"):
        return None
    if status != "failed" or result.get("interrupted_step") != int(StepId.PROJECT_SYNC):
        return None

    step_entry = _lookup_step_entry(result, int(StepId.PROJECT_SYNC))
    data = _extract_step_payload(step_entry)
    if data.get("failure_kind") != "svn_lock_cleanup_failed" or data.get("cancelled"):
        return None

    raw_codes = data.get("error_codes") if isinstance(data.get("error_codes"), (list, tuple)) else []
    error_codes: list[str] = []
    for code in raw_codes:
        c_str = str(code or "").strip().upper()
        if c_str and c_str not in error_codes:
            error_codes.append(c_str)

    raw_blocked = data.get("blocked_files")
    if not isinstance(raw_blocked, list):
        raw_blocked = data.get("blocked_rel_paths") if isinstance(data.get("blocked_rel_paths"), list) else []
    blocked_files: list[str] = []
    for path_item in raw_blocked[:MAX_ALERT_ITEMS]:
        rel = _sanitize_rel_path(path_item)
        if rel:
            blocked_files.append(rel)
    blocked_truncated = bool(data.get("blocked_files_truncated")) or len(raw_blocked) > len(blocked_files)

    raw_readonly = data.get("readonly_cleared") if isinstance(data.get("readonly_cleared"), (list, tuple)) else []
    readonly_cleared = [rel for rel in (_sanitize_rel_path(p) for p in raw_readonly[:MAX_ALERT_ITEMS]) if rel]

    try:
        cleanup_attempts = max(1, int(data.get("cleanup_attempts") or data.get("attempts") or 1))
    except (TypeError, ValueError):
        cleanup_attempts = 1

    raw_pc = data.get("process_cleanup") if isinstance(data.get("process_cleanup"), dict) else {}
    process_cleanup = {
        "attempted": bool(raw_pc.get("attempted", False)),
        "killed_count": int(raw_pc.get("killed_count") or 0),
        "failed_count": int(raw_pc.get("failed_count") or 0),
        "skipped_count": int(raw_pc.get("skipped_count") or 0),
    }

    original_error_summary = sanitize_reason(data.get("original_error_summary") or "", max_len=MAX_REASON_LENGTH)
    summary = sanitize_reason(reason or step_entry.get("message") or original_error_summary or "SVN 仓库根目录清理失败，已中断")

    payload = _extract_common_alert_fields(result, step_id=int(StepId.PROJECT_SYNC))
    payload.update(
        {
            "alert_type": "svn_lock_cleanup_failed",
            "severity": "error",
            "error_codes": error_codes,
            "blocked_files": blocked_files,
            "blocked_files_truncated": blocked_truncated,
            "cleanup_attempts": cleanup_attempts,
            "access_denied": bool(data.get("access_denied", False)),
            "readonly_cleared": readonly_cleared,
            "process_cleanup": process_cleanup,
            "original_error_summary": original_error_summary,
            "summary": summary,
        }
    )
    return payload


class PackExecutor(QObject):
    busy_changed = Signal(bool)
    step = Signal(str, str, str, dict)
    estimate = Signal(float)
    finished = Signal(str, str)
    finished_detail = Signal(str, str, str)
    machine_alert = Signal(dict)

    def __init__(self, context, controller):
        super().__init__(controller)
        self.context = context
        self.controller = controller
        controller.running_changed.connect(self._running)
        controller.step_updated.connect(self._step)
        controller.plan_updated.connect(self._plan)
        controller.calibrated.connect(self.estimate)
        controller.completed.connect(self._finished)

    @property
    def busy(self):
        return self.controller.thread is not None or self.controller.paused

    def available(self):
        return all(self.context.get_service(name) is not None for name in (
            'oss.publisher', 'vcs.checker', 'engine.discovery', 'engine.toolchains'))

    def prepare(self, url, online):
        oss = self.context.get_service('oss.publisher')
        matches = [p for p in oss.list_presets() if str(p.get('svn_url') or '').rstrip('/') == url]
        if len(matches) > 1:
            raise ValueError('同一仓库存在多个预设')
        preset = dict(matches[0] if matches else oss.preview_preset_from_reference(url)['preset'])
        if not Path(preset.get('project_root') or '').is_absolute() or not str(preset.get('local_store_dir') or '').strip():
            raise ValueError('缺少工程目录或本地存储目录')
        preset = publication_preset(preset, online)
        preset['svn_url'] = url
        if online:
            preset['storage_provider'] = 'dogecloud'
        config = PipelineConfig(unattended=True, preset_id=preset.get('id', ''), project_pull_only=True)
        plan = estimate_pipeline_plan(config, preset, history_store=self.controller.timing_store)
        return preset, config, plan.planned_total_sec

    def try_start(self, preset, config):
        if QThread.currentThread() != self.thread() or self.busy or not self.available():
            return False
        return self.controller.start(preset, config)

    def _running(self, running):
        self.busy_changed.emit(running or self.busy)

    def _step(self, number, status, details):
        step = StepId(number)
        self.step.emit(step.name, step.label, status, details)

    def _plan(self, plan):
        self.estimate.emit(plan['planned_total_sec'])

    def _extract_reason(self, result: dict[str, Any], number: int | None) -> str:
        raw = str(result.get('message') or '').strip()
        if not raw and number is not None:
            step_entry = _lookup_step_entry(result, int(number))
            raw = str(step_entry.get('message') or step_entry.get('reason') or '').strip()
        return sanitize_reason(raw)

    def _finished(self, result):
        number = result.get('interrupted_step')
        label = StepId(number).label if number is not None else '自动打包'
        status = 'paused' if self.controller.paused else ('success' if result.get('ok') else 'failed')
        reason = self._extract_reason(result, number)
        self.finished.emit(status, label)
        self.finished_detail.emit(status, label, reason)

        if result.get('trigger') == 'manual' and not result.get('cancelled'):
            for builder in (
                _build_disk_alert_payload,
                _build_svn_conflict_alert_payload,
                _build_svn_lock_cleanup_alert_payload,
            ):
                alert_payload = builder(result, status=status, reason=reason)
                if alert_payload:
                    self.machine_alert.emit(alert_payload)
                    break
