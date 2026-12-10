"""AutoPack 双时间进度条组件（计划时间 + 实际耗时 + 超时态 + 导出耗时日志）。"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .models import STEP_LABELS, StepId
from .timing_estimator import LiveTimingSnapshot, format_duration

_SOURCE_LABELS = {
    "history": ("历史参考", "#3fb950"),
    "mixed": ("混合估算", "#4f9cff"),
    "heuristic": ("首次估算", "#e4ae52"),
    "calibrated": ("动态校准", "#79c0ff"),
}

_BAR_COLORS = {
    "normal": "#4f9cff",
    "overtime": "#e4ae52",
    "success": "#3fb950",
    "failed": "#f85149",
}


class TimingProgressWidget(QWidget):
    """展示计划耗时、实际耗时、预计剩余、当前步骤进度与超时状态的复合进度条。"""

    export_csv_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._bar_state = "normal"

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 2, 0, 2)
        root.setSpacing(4)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)

        self.summary_label = QLabel("实际耗时 00:00 / 计划耗时 --:--")
        self.summary_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.summary_label.setStyleSheet("color: #d0d7de; font-size: 12px;")
        top_row.addWidget(self.summary_label, 1)

        self.source_badge = QLabel("")
        self.source_badge.setStyleSheet("color: #9aa7b8; font-size: 11px; padding: 1px 6px; border-radius: 3px;")
        self.source_badge.setVisible(False)
        top_row.addWidget(self.source_badge, 0)

        self.current_step_label = QLabel("")
        self.current_step_label.setStyleSheet("color: #9aa7b8; font-size: 12px;")
        self.current_step_label.setVisible(False)
        top_row.addWidget(self.current_step_label, 0)

        self.export_csv_button = QPushButton("导出耗时 CSV…")
        self.export_csv_button.setToolTip("将独立记录的各阶段打包耗时日志导出为 CSV 表格，便于 Excel / 数据分析")
        self.export_csv_button.clicked.connect(self.export_csv_requested.emit)
        top_row.addWidget(self.export_csv_button, 0)
        root.addLayout(top_row)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat("%p%")
        self.progress_bar.setFixedHeight(18)
        root.addWidget(self.progress_bar)

        self._apply_bar_style("normal")

    def _apply_bar_style(self, state: str) -> None:
        if state == self._bar_state and self.progress_bar.styleSheet():
            return
        self._bar_state = state
        color = _BAR_COLORS.get(state, _BAR_COLORS["normal"])
        self.progress_bar.setStyleSheet(
            "QProgressBar { background: #21262d; border: 1px solid #30363d; border-radius: 4px; "
            "color: #f0f6fc; text-align: center; font-size: 11px; }"
            f"QProgressBar::chunk {{ background: {color}; border-radius: 3px; }}"
        )

    def _set_source_badge(self, source_key: str) -> None:
        label, color = _SOURCE_LABELS.get(source_key, ("首次估算", "#e4ae52"))
        self.source_badge.setText(label)
        self.source_badge.setStyleSheet(
            f"color: {color}; border: 1px solid {color}; font-size: 11px; padding: 0px 6px; border-radius: 3px;"
        )
        self.source_badge.setVisible(True)

    def reset(self) -> None:
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("0%")
        self._apply_bar_style("normal")
        self.summary_label.setText("实际耗时 00:00 / 计划耗时 --:--")
        self.summary_label.setStyleSheet("color: #d0d7de; font-size: 12px;")
        self.source_badge.setVisible(False)
        self.current_step_label.setText("")
        self.current_step_label.setVisible(False)

    def apply_plan(self, plan_dict: dict[str, Any]) -> None:
        planned = float(plan_dict.get("planned_total_sec") or 0.0)
        source = str(plan_dict.get("estimate_source") or "heuristic")
        self._set_source_badge(source)
        self.summary_label.setText(
            f"实际耗时 00:00 / 计划耗时 {format_duration(planned)} · 预计剩余 {format_duration(planned)}"
        )

    def apply_snapshot(self, snapshot: LiveTimingSnapshot) -> None:
        bar_val = max(0, min(1000, int(round(snapshot.progress_ratio * 1000))))
        self.progress_bar.setValue(bar_val)

        source_key = "calibrated" if snapshot.sub_progress_calibrated else snapshot.estimate_source
        self._set_source_badge(source_key)

        actual_txt = format_duration(snapshot.actual_total_sec)
        planned_txt = format_duration(snapshot.effective_planned_total_sec)
        rem_txt = format_duration(snapshot.remaining_sec)

        if snapshot.is_overtime:
            self._apply_bar_style("overtime")
            if snapshot.overtime_sec > 0.5:
                over_txt = format_duration(snapshot.overtime_sec)
                rem_suffix = f" · 剩余步骤预计 ≥ {rem_txt}" if snapshot.remaining_sec > 0.5 else " · 正在收尾…"
                self.summary_label.setText(
                    f"实际耗时 {actual_txt} / 计划耗时 {planned_txt}（已超出 +{over_txt}）{rem_suffix}"
                )
                self.progress_bar.setFormat(f"{snapshot.progress_percent}%（超时 +{over_txt}）")
            else:
                cur_over_txt = format_duration(snapshot.current_step_overtime_sec)
                self.summary_label.setText(
                    f"实际耗时 {actual_txt} / 计划耗时 {planned_txt} · 当前步已超出 +{cur_over_txt}"
                )
                self.progress_bar.setFormat(f"{snapshot.progress_percent}%（当前步超时）")
            self.summary_label.setStyleSheet("color: #f2cc60; font-size: 12px;")
        else:
            self._apply_bar_style("normal")
            self.summary_label.setText(
                f"实际耗时 {actual_txt} / 计划耗时 {planned_txt} · 预计剩余 {rem_txt}"
            )
            self.summary_label.setStyleSheet("color: #d0d7de; font-size: 12px;")
            self.progress_bar.setFormat(f"{snapshot.progress_percent}%")

        if snapshot.current_step is not None:
            step = StepId(int(snapshot.current_step))
            cur_actual = format_duration(snapshot.current_step_elapsed_sec)
            cur_plan = format_duration(snapshot.current_step_planned_sec)
            cur_extra = (
                f"（+{format_duration(snapshot.current_step_overtime_sec)}）"
                if snapshot.current_step_overtime_sec > 0.5
                else ""
            )
            self.current_step_label.setText(
                f"当前：[{step.display_code}. {STEP_LABELS[step]}] {cur_actual} / {cur_plan}{cur_extra}"
            )
            self.current_step_label.setVisible(True)
        else:
            self.current_step_label.setVisible(False)

    def apply_completed(self, ok: bool, actual_total: float, planned_total: float) -> None:
        actual_txt = format_duration(actual_total)
        planned_txt = format_duration(planned_total)
        diff = actual_total - planned_total
        if ok:
            self.progress_bar.setValue(1000)
            self.progress_bar.setFormat("100% · 已完成")
            self._apply_bar_style("success")
            if planned_total > 0.5:
                diff_txt = f"超出 +{format_duration(diff)}" if diff > 0.5 else (f"提前 -{format_duration(-diff)}" if diff < -0.5 else "与计划一致")
                self.summary_label.setText(f"已完成 · 实际耗时 {actual_txt} / 计划耗时 {planned_txt}（{diff_txt}）")
            else:
                self.summary_label.setText(f"已完成 · 实际耗时 {actual_txt}")
            self.summary_label.setStyleSheet("color: #7ee787; font-size: 12px;")
        else:
            self._apply_bar_style("failed")
            self.summary_label.setText(f"已中断 · 实际耗时 {actual_txt} / 计划耗时 {planned_txt}")
            self.summary_label.setStyleSheet("color: #ff7b72; font-size: 12px;")
        self.current_step_label.setVisible(False)
