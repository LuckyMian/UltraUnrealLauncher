"""版本控制窗口右侧三色日志面板。"""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from launcher.log_panel import ColorLogView

from .net_monitor import NetworkSpeedMonitor, format_speed


class VcsLogPane(QWidget):
    def __init__(self, title_text: str = "版本控制日志", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("vcsLogPane")
        self.setMinimumWidth(260)
        self._network_monitor = NetworkSpeedMonitor()
        self._transfer_mode = ""
        self._transfer_total = 0
        self._transfer_processed = 0
        self._transfer_transmitted = 0
        self._transfer_phase = ""
        self._last_down_bps = 0.0
        self._last_up_bps = 0.0
        self._transfer_timer = QTimer(self)
        self._transfer_timer.setInterval(500)
        self._transfer_timer.timeout.connect(self._on_transfer_timer_tick)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 0, 0, 0)
        layout.setSpacing(6)
        header = QHBoxLayout()
        self.title_label = QLabel(title_text)
        self.title_label.setObjectName("logPanelTitle")
        header.addWidget(self.title_label)
        self.badges = QLabel("错误 0 · 警告 0")
        header.addWidget(self.badges)
        header.addStretch()
        self.clear_button = QPushButton("清空")
        self.copy_button = QPushButton("复制")
        header.addWidget(self.clear_button)
        header.addWidget(self.copy_button)
        layout.addLayout(header)
        self.live_status_label = QLabel("就绪 · 等待操作")
        self.live_status_label.setObjectName("liveTransferStatus")
        self.live_status_label.setStyleSheet(
            "QLabel#liveTransferStatus { "
            "border: 1px solid #3a6ea5; "
            "border-radius: 4px; "
            "background: #1b2432; "
            "color: #e2ecf8; "
            "padding: 4px 8px; "
            "font-weight: 600; "
            "}"
        )
        self.live_status_label.setMinimumHeight(26)
        layout.addWidget(self.live_status_label)
        self.view = ColorLogView(self)
        self.view.counts_changed.connect(self._update_badges)
        layout.addWidget(self.view, 1)
        self.clear_button.clicked.connect(self.clear_log)
        self.copy_button.clicked.connect(self.copy_all)

    def _update_badges(self, errors: int, warnings: int) -> None:
        self.badges.setText(f"错误 {errors} · 警告 {warnings}")

    def append_log(self, text: str, level: str | None = None, source: str = "") -> None:
        self.view.append_log(text, level, source)

    def log_command(self, program: str, args: list[str]) -> None:
        shown = " ".join(f'"{a}"' if " " in a else a for a in [program, *args])
        self.append_log(f"> {shown}", "LOG")

    def log_info(self, text: str) -> None:
        self.append_log(text, "LOG")

    def log_warning(self, text: str) -> None:
        self.append_log(text, "WARNING")

    def log_error(self, text: str) -> None:
        self.append_log(text, "ERROR")

    def start_transfer_monitor(self, mode: str, total_files: int = 0) -> None:
        self._transfer_mode = mode
        self._transfer_total = max(0, int(total_files))
        self._transfer_processed = 0
        self._transfer_transmitted = 0
        self._transfer_phase = ""
        self._last_down_bps = 0.0
        self._last_up_bps = 0.0
        self._network_monitor = NetworkSpeedMonitor()
        self._network_monitor.sample()  # 建立初始网卡计数基准
        self._transfer_timer.start()
        self._refresh_transfer_status()

    def _on_transfer_timer_tick(self) -> None:
        if not self._transfer_mode:
            return
        self._last_down_bps, self._last_up_bps = self._network_monitor.sample()
        self._refresh_transfer_status()

    def update_transfer_progress(self, *, processed: int | None = None, transmitted: int | None = None, total_files: int | None = None, phase: str = "") -> None:
        if processed is not None:
            self._transfer_processed = max(0, int(processed))
        if transmitted is not None:
            self._transfer_transmitted = max(0, int(transmitted))
        if total_files is not None:
            self._transfer_total = max(0, int(total_files))
        if phase:
            self._transfer_phase = phase
        self._refresh_transfer_status()

    def stop_transfer_monitor(self, summary_text: str = "") -> None:
        self._transfer_timer.stop()
        self._transfer_mode = ""
        self._last_down_bps = 0.0
        self._last_up_bps = 0.0
        self.live_status_label.setText(summary_text.strip() or "就绪 · 等待操作")

    def _refresh_transfer_status(self) -> None:
        if not self._transfer_mode:
            return
        down_bps, up_bps = self._last_down_bps, self._last_up_bps
        mode = self._transfer_mode
        total = self._transfer_total
        processed = self._transfer_processed
        if mode == "commit":
            prefix = "正在提交（传输文件）" if self._transfer_phase == "transmit" else "正在提交"
            speed = f"上传 {format_speed(up_bps)}"
            if total > 0:
                if self._transfer_phase == "transmit":
                    remaining = max(total - self._transfer_transmitted, 0)
                    detail = f"已传输 {self._transfer_transmitted} · 剩余 {remaining} / {total} 项"
                else:
                    remaining = max(total - processed, 0)
                    detail = f"剩余 {remaining} / {total} 项"
            else:
                detail = f"已传输 {self._transfer_transmitted} 项" if self._transfer_phase == "transmit" else f"已处理 {processed} 项"
            self.live_status_label.setText(f"{prefix} · {speed} · {detail}")
        elif mode == "update":
            speed = f"下载 {format_speed(down_bps)}"
            if total > 0 and 0 <= processed <= total:
                detail = f"剩余 {max(total - processed, 0)} / {total} 项"
            else:
                detail = f"已拉取 {processed} 项"
            self.live_status_label.setText(f"正在拉取 · {speed} · {detail}")
        elif mode == "add":
            detail = f"剩余 {max(total - processed, 0)} / {total} 项" if total > 0 else f"已处理 {processed} 项"
            self.live_status_label.setText(f"正在加入版本控制 · {detail}")

    def clear_log(self) -> None:
        self.view.clear_log()

    def copy_all(self) -> None:
        self.view.copy_all()
