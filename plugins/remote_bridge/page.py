"""远程通信桥接插件主页面：通道管理、双向调试发送台与实时消息流水。"""
from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from launcher.plugin_api import PluginContext

from .channel_dialog import ChannelConfigDialog
from .config_store import RemoteBridgeConfigStore
from .contracts.models import ChannelConfig, ChannelSnapshot, Envelope, MessageRecord
from .qt_bridge import TransportQtBridge
from .service import RemoteTransportFacade
from .transport.runtime import AsyncioTransportRuntime
from .transport import erp_dev

SOURCE = "远程通信"
MAX_MESSAGE_HISTORY = 500


def _configure_interactive_table(table: QTableWidget, initial_widths: list[int]) -> None:
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    header = table.horizontalHeader()
    header.setStretchLastSection(False)
    for col, width in enumerate(initial_widths):
        header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
        table.setColumnWidth(col, width)


class RemoteBridgePage(QWidget):
    def __init__(
        self,
        context: PluginContext,
        *,
        store: RemoteBridgeConfigStore | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self.store = store if store is not None else RemoteBridgeConfigStore()
        self.bridge = TransportQtBridge(self)
        self.runtime = AsyncioTransportRuntime(
            on_inbound=self.bridge.on_inbound,
            on_outbound=self.bridge.on_outbound,
            on_state=self.bridge.on_state,
        )
        self.facade = RemoteTransportFacade(self.runtime, self.bridge)
        self._configs: list[ChannelConfig] = []
        self._snapshots: dict[str, ChannelSnapshot] = {}
        self._records: list[MessageRecord] = []

        self._build_ui()
        self._connect_signals()

        self.runtime.start()
        self._configs = self.store.load()
        self.facade.set_configs(self._configs)
        self._refresh_channels_table()
        self._refresh_target_combo()
        QTimer.singleShot(0, self, self._defer_connect)

    def _defer_connect(self) -> None:
        QTimer.singleShot(0, self, self._connect_after_scan)

    def _connect_after_scan(self) -> None:
        if self.runtime.running:
            self.runtime.connect_auto_channels()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        title = QLabel("远程通信桥接")
        title.setObjectName("title")
        root.addWidget(title)

        desc = QLabel(
            "基于 WebSocket 长连接的双向通信桥梁（一期拉通通信，预留自动化 SDK 接口）。"
            "可同时连接钉钉机器人主机或其他服务端。"
        )
        desc.setObjectName("description")
        desc.setWordWrap(True)
        root.addWidget(desc)

        # 通道工具栏
        toolbar = QHBoxLayout()
        self.add_btn = QPushButton("新增通道…")
        self.erp_btn = QPushButton("连接 ERP DEV")
        self.prod_btn = QPushButton("连接 ERP 正式")
        self.edit_btn = QPushButton("编辑通道…")
        self.del_btn = QPushButton("删除通道")
        self.connect_btn = QPushButton("连接")
        self.disconnect_btn = QPushButton("断开")
        self.connect_all_btn = QPushButton("全部连接")
        self.disconnect_all_btn = QPushButton("全部断开")
        for btn in (
            self.add_btn,
            self.erp_btn,
            self.prod_btn,
            self.edit_btn,
            self.del_btn,
            self.connect_btn,
            self.disconnect_btn,
            self.connect_all_btn,
            self.disconnect_all_btn,
        ):
            toolbar.addWidget(btn)
        toolbar.addStretch(1)
        root.addLayout(toolbar)

        # 通道列表表
        self.channels_table = QTableWidget(0, 8)
        self.channels_table.setObjectName("channels_table")
        self.channels_table.setHorizontalHeaderLabels(
            ["名称", "类型", "目标地址", "状态", "自动连接", "重连次数", "已发 / 已收", "最近错误"]
        )
        _configure_interactive_table(
            self.channels_table, [140, 90, 240, 95, 75, 75, 95, 220]
        )
        self.channels_table.setMinimumHeight(140)
        self.channels_table.setMaximumHeight(220)
        root.addWidget(self.channels_table)

        # 双向调试发送区
        debug_box = QGroupBox("双向调试发送台")
        debug_layout = QVBoxLayout(debug_box)
        row1 = QHBoxLayout()
        self.target_combo = QComboBox()
        self.target_combo.setMinimumWidth(190)
        self.kind_combo = QComboBox()
        self.kind_combo.addItem("标准信封 · message", "message")
        self.kind_combo.addItem("标准信封 · event", "event")
        self.kind_combo.addItem("标准信封 · ping", "ping")
        self.kind_combo.addItem("纯文本原始帧 (raw_text)", "raw_text")
        self.topic_edit = QLineEdit("debug.ping")
        self.topic_edit.setPlaceholderText("Topic，例如 debug.ping")
        self.topic_edit.setMaximumWidth(200)
        self.send_btn = QPushButton("发送消息")
        self.send_btn.setObjectName("send_button")
        self.hello_btn = QPushButton("发送 Hello 测试")
        row1.addWidget(QLabel("目标:"))
        row1.addWidget(self.target_combo)
        row1.addWidget(QLabel("格式:"))
        row1.addWidget(self.kind_combo)
        row1.addWidget(QLabel("Topic:"))
        row1.addWidget(self.topic_edit)
        row1.addWidget(self.send_btn)
        row1.addWidget(self.hello_btn)
        row1.addStretch(1)
        debug_layout.addLayout(row1)

        self.payload_edit = QPlainTextEdit()
        self.payload_edit.setFixedHeight(64)
        self.payload_edit.setPlaceholderText('输入文本或 JSON 对象，例如：{"text": "来自 UUL 的问候"}')
        debug_layout.addWidget(self.payload_edit)
        root.addWidget(debug_box)

        # 实时收发流水 + 详情
        flow_header = QHBoxLayout()
        flow_header.addWidget(QLabel("实时收发消息流水（最多保留 500 条）"))
        flow_header.addStretch(1)
        self.clear_flow_btn = QPushButton("清空流水")
        flow_header.addWidget(self.clear_flow_btn)
        root.addLayout(flow_header)

        splitter = QSplitter(Qt.Orientation.Vertical)
        self.flow_table = QTableWidget(0, 6)
        self.flow_table.setObjectName("flow_table")
        self.flow_table.setHorizontalHeaderLabels(["时间", "方向", "通道", "类型", "Topic", "摘要"])
        _configure_interactive_table(self.flow_table, [90, 65, 120, 85, 140, 320])
        splitter.addWidget(self.flow_table)

        self.detail_view = QPlainTextEdit()
        self.detail_view.setReadOnly(True)
        self.detail_view.setPlaceholderText("点击上方流水行查看完整报文详情…")
        splitter.addWidget(self.detail_view)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        root.addWidget(splitter, 1)

    def _connect_signals(self) -> None:
        self.add_btn.clicked.connect(self._add_channel)
        self.erp_btn.clicked.connect(lambda: self._connect_erp())
        self.prod_btn.clicked.connect(lambda: self._connect_erp(erp_dev.PROD))
        self.edit_btn.clicked.connect(self._edit_channel)
        self.del_btn.clicked.connect(self._delete_channel)
        self.connect_btn.clicked.connect(self._connect_selected)
        self.disconnect_btn.clicked.connect(self._disconnect_selected)
        self.connect_all_btn.clicked.connect(self._connect_all)
        self.disconnect_all_btn.clicked.connect(self._disconnect_all)
        self.send_btn.clicked.connect(self._send_debug_message)
        self.hello_btn.clicked.connect(self._send_hello_test)
        self.clear_flow_btn.clicked.connect(self._clear_flow)
        self.flow_table.currentCellChanged.connect(self._on_flow_selected)

        self.bridge.state_changed.connect(self._on_state_changed)
        self.bridge.inbound_received.connect(self._on_inbound_record)
        self.bridge.outbound_sent.connect(self._on_outbound_record)

    def _selected_channel_id(self) -> str | None:
        row = self.channels_table.currentRow()
        if row < 0 or row >= len(self._configs):
            return None
        return self._configs[row].channel_id

    def _refresh_channels_table(self) -> None:
        selected = self._selected_channel_id()
        self.channels_table.setRowCount(len(self._configs))
        for row, cfg in enumerate(self._configs):
            snap = self._snapshots.get(cfg.channel_id)
            state_text = snap.state.label if snap else ("未连接" if cfg.enabled else "已禁用")
            reconnects = str(snap.reconnect_attempts) if snap else "0"
            counts = f"{snap.sent_count} / {snap.received_count}" if snap else "0 / 0"
            last_err = snap.last_error if snap else ""
            values = [
                cfg.name or cfg.channel_id,
                cfg.transport_type,
                cfg.url,
                state_text,
                "是" if cfg.auto_connect else "否",
                reconnects,
                counts,
                last_err,
            ]
            for col, val in enumerate(values):
                item = QTableWidgetItem(val)
                item.setToolTip(val)
                self.channels_table.setItem(row, col, item)
            if selected and cfg.channel_id == selected:
                self.channels_table.selectRow(row)

    def _refresh_target_combo(self) -> None:
        prev = self.target_combo.currentData()
        self.target_combo.clear()
        self.target_combo.addItem("全部已连接通道（广播）", "__broadcast__")
        for cfg in self._configs:
            self.target_combo.addItem(f"{cfg.name or cfg.channel_id} ({cfg.channel_id})", cfg.channel_id)
        if prev:
            idx = self.target_combo.findData(prev)
            if idx >= 0:
                self.target_combo.setCurrentIndex(idx)

    def _persist_and_sync(self) -> None:
        self.store.save(self._configs)
        self.facade.set_configs(self._configs)
        self._refresh_channels_table()
        self._refresh_target_combo()

    def _connect_erp(self, channel=erp_dev.CHANNEL) -> None:
        cfg = next((c for c in self._configs if c.channel_id == channel), None)
        if cfg is None:
            name = 'Figgo ERP DEV' if channel == erp_dev.CHANNEL else 'Figgo ERP 正式'
            cfg = ChannelConfig(channel_id=channel, name=name, url=erp_dev.ADDRESS)
            self._configs.append(cfg)
            self._persist_and_sync()
        elif cfg.url != erp_dev.ADDRESS or not cfg.enabled:
            QMessageBox.warning(self, '通道不可用', f'{channel} 已被占用或禁用，请检查现有通道。')
            return
        self.facade.connect_channel(cfg.channel_id)

    def _add_channel(self) -> None:
        dlg = ChannelConfigDialog(parent=self)
        if dlg.exec() != ChannelConfigDialog.DialogCode.Accepted:
            return
        cfg = dlg.build_config()
        if any(c.channel_id == cfg.channel_id for c in self._configs):
            QMessageBox.warning(self, "重复 ID", f"通道 ID「{cfg.channel_id}」已存在。")
            return
        self._configs.append(cfg)
        self._persist_and_sync()
        if cfg.enabled and cfg.auto_connect:
            self.facade.connect_channel(cfg.channel_id)

    def _edit_channel(self) -> None:
        cid = self._selected_channel_id()
        if not cid:
            return
        idx = next((i for i, c in enumerate(self._configs) if c.channel_id == cid), -1)
        if idx < 0:
            return
        dlg = ChannelConfigDialog(self._configs[idx], parent=self)
        if dlg.exec() != ChannelConfigDialog.DialogCode.Accepted:
            return
        self._configs[idx] = dlg.build_config()
        self._persist_and_sync()

    def _delete_channel(self) -> None:
        cid = self._selected_channel_id()
        if not cid:
            return
        self._configs = [c for c in self._configs if c.channel_id != cid]
        self._snapshots.pop(cid, None)
        self._persist_and_sync()

    def _connect_selected(self) -> None:
        cid = self._selected_channel_id()
        if cid:
            self.facade.connect_channel(cid)

    def _disconnect_selected(self) -> None:
        cid = self._selected_channel_id()
        if cid:
            self.facade.disconnect_channel(cid)

    def _connect_all(self) -> None:
        for cfg in self._configs:
            if cfg.enabled:
                self.facade.connect_channel(cfg.channel_id)

    def _disconnect_all(self) -> None:
        for cfg in self._configs:
            self.facade.disconnect_channel(cfg.channel_id)

    def _send_debug_message(self) -> None:
        target = str(self.target_combo.currentData() or "")
        kind = str(self.kind_combo.currentData() or "message")
        topic = self.topic_edit.text().strip() or "debug.message"
        raw_input = self.payload_edit.toPlainText().strip()

        if kind == "raw_text":
            if target == "__broadcast__":
                QMessageBox.information(self, "提示", "纯文本原始帧请先选择单个目标通道。")
                return
            res = self.facade.send_text(target, raw_input, as_envelope=False)
            if not res.accepted:
                self.context.log_warning(f"发送失败：{res.error_message}", source=SOURCE)
            return

        payload: Any = {}
        if raw_input:
            try:
                payload = json.loads(raw_input)
            except ValueError:
                payload = {"text": raw_input}
        env = Envelope(type=kind, topic=topic, payload=payload)
        if target == "__broadcast__":
            results = self.facade.broadcast(env)
            if not results:
                self.context.log_warning("当前没有已连接的通道可广播。", source=SOURCE)
        else:
            res = self.facade.send_envelope(target, env)
            if not res.accepted:
                self.context.log_warning(f"发送失败：{res.error_message}", source=SOURCE)

    def _send_hello_test(self) -> None:
        target = str(self.target_combo.currentData() or "")
        env = Envelope(type="hello", topic="uul.hello.test", payload={"text": "Hello from UUL"})
        if target == "__broadcast__":
            self.facade.broadcast(env)
        elif target:
            res = self.facade.send_envelope(target, env)
            if not res.accepted:
                self.context.log_warning(f"发送失败：{res.error_message}", source=SOURCE)

    def _on_state_changed(self, snapshot: ChannelSnapshot) -> None:
        self._snapshots[snapshot.channel_id] = snapshot
        self._refresh_channels_table()
        if snapshot.last_error:
            self.context.log_warning(
                f"通道 [{snapshot.name}] 状态={snapshot.state.label}：{snapshot.last_error}",
                source=SOURCE,
            )

    def _append_record(self, direction: str, channel_id: str, envelope: Envelope, raw_text: str) -> None:
        rec = MessageRecord(direction=direction, channel_id=channel_id, envelope=envelope, raw=raw_text)
        self._records.append(rec)
        if len(self._records) > MAX_MESSAGE_HISTORY:
            overflow = len(self._records) - MAX_MESSAGE_HISTORY
            del self._records[:overflow]
            for _ in range(overflow):
                self.flow_table.removeRow(0)

        row = self.flow_table.rowCount()
        self.flow_table.insertRow(row)
        time_short = rec.at.split("T")[-1][:8]
        dir_label = "入站 ◀" if direction == "in" else "出站 ▶"
        summary = raw_text if len(raw_text) <= 120 else raw_text[:117] + "..."
        for col, val in enumerate([time_short, dir_label, channel_id, envelope.type, envelope.topic, summary]):
            item = QTableWidgetItem(val)
            item.setToolTip(val)
            self.flow_table.setItem(row, col, item)
        self.flow_table.scrollToBottom()

    def _on_inbound_record(self, channel_id: str, envelope: Envelope, raw_text: str) -> None:
        self._append_record("in", channel_id, envelope, raw_text)

    def _on_outbound_record(self, channel_id: str, envelope: Envelope, raw_text: str) -> None:
        self._append_record("out", channel_id, envelope, raw_text)

    def _on_flow_selected(self, row: int, _col: int, _prev_row: int, _prev_col: int) -> None:
        if 0 <= row < len(self._records):
            rec = self._records[row]
            try:
                formatted = json.dumps(rec.envelope.to_dict(), ensure_ascii=False, indent=2)
            except Exception:
                formatted = rec.raw
            self.detail_view.setPlainText(formatted)

    def _clear_flow(self) -> None:
        self._records.clear()
        self.flow_table.setRowCount(0)
        self.detail_view.clear()

    def shutdown(self) -> None:
        self.runtime.stop(timeout=3.0)
