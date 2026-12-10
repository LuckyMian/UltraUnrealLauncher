"""AutoPack 独立分阶段耗时日志持久化（JSONL 追加存储 + 历史查询 + CSV 导出）。"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_TIMING_LOG_FILENAME = "auto_pack_timing.jsonl"
BEIJING_TZ = timezone(timedelta(hours=8))

# 步骤 5 的两种模式耗时量级完全不同（是否包含全量 Cook），禁止互相跨子模式兜底
_STRICT_SUB_MODE_STEPS = frozenset({5})


def now_iso() -> str:
    """返回带东八区时区的 ISO-8601 时间戳（秒级精度）。"""
    return datetime.now(BEIJING_TZ).replace(microsecond=0).isoformat()


def default_timing_log_path() -> Path:
    """返回默认独立耗时日志路径（与 auto_pack.json 同级目录，支持无 Qt 环境回退）。"""
    try:
        from PySide6.QtCore import QStandardPaths

        base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
        if base:
            return Path(base) / "UltraUnrealLauncher" / DEFAULT_TIMING_LOG_FILENAME
    except Exception:
        pass
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        return Path(local_app) / "UltraUnrealLauncher" / DEFAULT_TIMING_LOG_FILENAME
    return Path.home() / ".local" / "share" / "UltraUnrealLauncher" / DEFAULT_TIMING_LOG_FILENAME


class TimingLogStore:
    """分阶段耗时独立日志存储（每行一条完整运行记录的 JSONL 文件）。"""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_timing_log_path()

    def append_run(self, record: dict[str, Any], *, allow_diagnostic: bool = False) -> bool:
        """将单次打包耗时记录追加写入 JSONL 文件；诊断模式默认不写入。"""
        if not isinstance(record, dict):
            return False
        if bool(record.get("diagnostic")) and not allow_diagnostic:
            return False
        payload = {"schema_version": SCHEMA_VERSION, **record}
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(line)
                stream.flush()
                try:
                    os.fsync(stream.fileno())
                except OSError:
                    pass
            return True
        except (OSError, ValueError, TypeError):
            return False

    def load_runs(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        """按时间顺序读取历史运行记录（自动跳过损坏行，limit 从末尾截取最近 N 条）。"""
        if not self.path.is_file():
            return []
        runs: list[dict[str, Any]] = []
        try:
            with self.path.open("r", encoding="utf-8", errors="replace") as stream:
                for raw_line in stream:
                    text = raw_line.strip()
                    if not text:
                        continue
                    try:
                        item = json.loads(text)
                    except ValueError:
                        continue
                    if isinstance(item, dict) and isinstance(item.get("steps"), list):
                        runs.append(item)
        except OSError:
            return []
        if limit is not None and limit > 0:
            return runs[-limit:]
        return runs

    def query_step_samples(
        self,
        *,
        preset_id: str = "",
        project_name: str = "",
        step_id: int,
        sub_mode: str = "",
        limit: int = 8,
        runs: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """按优先级查询某步骤最近的成功耗时样本（返回从旧到新顺序，最多 limit 条）。

        匹配优先级：
        1. 同 preset_id + 同 sub_mode
        2. 同 project_name + 同 sub_mode
        3. 同 preset_id（不限 sub_mode，严格隔离步骤跳过此级）
        4. 同 project_name（不限 sub_mode，严格隔离步骤跳过此级）
        """
        history = list(runs) if runs is not None else self.load_runs()
        if not history:
            return []

        norm_preset = str(preset_id or "").strip()
        norm_project = str(project_name or "").strip().casefold()
        norm_sub = str(sub_mode or "").strip().casefold()
        target_step = int(step_id)
        strict_sub = target_step in _STRICT_SUB_MODE_STEPS and bool(norm_sub)

        def _extract(match_preset: bool, match_project: bool, require_sub: bool) -> list[dict[str, Any]]:
            matched: list[dict[str, Any]] = []
            for run in history:
                if run.get("diagnostic"):
                    continue
                if match_preset:
                    if not norm_preset or str(run.get("preset_id") or "").strip() != norm_preset:
                        continue
                if match_project:
                    if not norm_project or str(run.get("project_name") or "").strip().casefold() != norm_project:
                        continue
                for step in run.get("steps") or ():
                    if not isinstance(step, dict):
                        continue
                    try:
                        sid = int(step.get("step_id", -1))
                    except (TypeError, ValueError):
                        continue
                    if sid != target_step:
                        continue
                    if str(step.get("status") or "").strip().lower() != "success":
                        continue
                    raw_actual = step.get("actual_sec")
                    try:
                        actual = float(raw_actual)
                    except (TypeError, ValueError):
                        continue
                    if actual < 0.0:
                        continue
                    step_sub = str(step.get("sub_mode") or "").strip().casefold()
                    if require_sub and norm_sub and step_sub != norm_sub:
                        continue
                    matched.append(
                        {
                            "run_id": str(run.get("run_id") or ""),
                            "started_at": str(step.get("started_at") or run.get("started_at") or ""),
                            "actual_sec": actual,
                            "planned_sec": step.get("planned_sec"),
                            "sub_mode": step_sub,
                            "metrics": dict(step.get("metrics") or {}),
                        }
                    )
            return matched[-max(1, int(limit)):] if matched else []

        tiers: list[tuple[bool, bool, bool]] = []
        if norm_preset and norm_sub:
            tiers.append((True, False, True))
        if norm_project and norm_sub:
            tiers.append((False, True, True))
        if not strict_sub:
            if norm_preset:
                tiers.append((True, False, False))
            if norm_project:
                tiers.append((False, True, False))

        for m_preset, m_project, req_sub in tiers:
            found = _extract(m_preset, m_project, req_sub)
            if found:
                return found
        return []

    def export_csv(self, csv_path: str | Path) -> int:
        """将全部历史耗时记录展平导出为 UTF-8-BOM CSV（便于 Excel / Pandas 直接分析），返回导出行数。"""
        runs = self.load_runs()
        target = Path(csv_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        fieldnames = [
            "run_id",
            "run_started_at",
            "run_finished_at",
            "overall_status",
            "ok",
            "preset_id",
            "preset_name",
            "project_name",
            "pack_mode",
            "effective_strategy",
            "version",
            "estimate_source",
            "planned_total_sec",
            "actual_total_sec",
            "step_id",
            "step_code",
            "step_name",
            "enabled",
            "step_status",
            "sub_mode",
            "step_planned_sec",
            "step_actual_sec",
            "step_diff_sec",
            "step_started_at",
            "step_finished_at",
            "metrics_json",
        ]
        rows_written = 0
        with target.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fieldnames)
            writer.writeheader()
            for run in runs:
                for step in run.get("steps") or ():
                    if not isinstance(step, dict):
                        continue
                    planned = step.get("planned_sec")
                    actual = step.get("actual_sec")
                    diff = ""
                    if isinstance(planned, (int, float)) and isinstance(actual, (int, float)):
                        diff = round(float(actual) - float(planned), 3)
                    writer.writerow(
                        {
                            "run_id": run.get("run_id", ""),
                            "run_started_at": run.get("started_at", ""),
                            "run_finished_at": run.get("finished_at", ""),
                            "overall_status": run.get("overall_status", ""),
                            "ok": run.get("ok", False),
                            "preset_id": run.get("preset_id", ""),
                            "preset_name": run.get("preset_name", ""),
                            "project_name": run.get("project_name", ""),
                            "pack_mode": run.get("pack_mode", ""),
                            "effective_strategy": run.get("effective_strategy", ""),
                            "version": run.get("version", ""),
                            "estimate_source": run.get("estimate_source", ""),
                            "planned_total_sec": run.get("planned_total_sec", ""),
                            "actual_total_sec": run.get("actual_total_sec", ""),
                            "step_id": step.get("step_id", ""),
                            "step_code": step.get("step_code", ""),
                            "step_name": step.get("step_name", ""),
                            "enabled": step.get("enabled", True),
                            "step_status": step.get("status", ""),
                            "sub_mode": step.get("sub_mode", ""),
                            "step_planned_sec": planned if planned is not None else "",
                            "step_actual_sec": actual if actual is not None else "",
                            "step_diff_sec": diff,
                            "step_started_at": step.get("started_at", ""),
                            "step_finished_at": step.get("finished_at", ""),
                            "metrics_json": json.dumps(step.get("metrics") or {}, ensure_ascii=False, separators=(",", ":")),
                        }
                    )
                    rows_written += 1
        return rows_written
