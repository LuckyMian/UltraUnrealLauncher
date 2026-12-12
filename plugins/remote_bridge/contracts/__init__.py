"""远程通信契约层：模块 A（通信）与模块 B（SDK）唯一共享的纯数据与接口。"""
from .interfaces import (
    InboundCallback,
    InboundHandler,
    OutboundCallback,
    RemoteTransportService,
    StateCallback,
    TransportChannel,
)
from .models import (
    ENVELOPE_TYPES,
    PROTOCOL,
    ChannelConfig,
    ChannelSnapshot,
    ChannelState,
    Envelope,
    MessageRecord,
    SendResult,
    mask_headers,
    mask_secret,
    new_msg_id,
    now_iso,
)

__all__ = [
    "ENVELOPE_TYPES",
    "PROTOCOL",
    "ChannelConfig",
    "ChannelSnapshot",
    "ChannelState",
    "Envelope",
    "InboundCallback",
    "InboundHandler",
    "MessageRecord",
    "OutboundCallback",
    "RemoteTransportService",
    "SendResult",
    "StateCallback",
    "TransportChannel",
    "mask_headers",
    "mask_secret",
    "new_msg_id",
    "now_iso",
]
