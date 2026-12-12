"""Qt 跨线程桥接：把后台 asyncio 线程的事件安全派发到 Qt 主线程 Signal。"""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from .contracts.models import ChannelSnapshot, Envelope


class TransportQtBridge(QObject):
    """所有信号在跨线程 emit 时由 Qt 自动以 QueuedConnection 投递到主线程。"""

    inbound_received = Signal(str, object, str)   # (channel_id, Envelope, raw_text)
    outbound_sent = Signal(str, object, str)      # (channel_id, Envelope, raw_text)
    state_changed = Signal(object)                # ChannelSnapshot

    def on_inbound(self, channel_id: str, envelope: Envelope, raw_text: str) -> None:
        self.inbound_received.emit(channel_id, envelope, raw_text)

    def on_outbound(self, channel_id: str, envelope: Envelope, raw_text: str) -> None:
        self.outbound_sent.emit(channel_id, envelope, raw_text)

    def on_state(self, snapshot: ChannelSnapshot) -> None:
        self.state_changed.emit(snapshot)
