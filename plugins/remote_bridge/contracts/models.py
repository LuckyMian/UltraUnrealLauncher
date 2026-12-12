"""通信契约数据模型：纯标准库实现，不依赖 Qt、websockets 或任何 UUL 业务插件。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any
from uuid import uuid4

PROTOCOL = "uul.ws/1.0"

ENVELOPE_TYPES = frozenset(
    {"hello", "ping", "pong", "message", "command", "response", "event", "ack", "raw"}
)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_msg_id() -> str:
    return uuid4().hex


class ChannelState(str, Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"
    CLOSING = "closing"
    ERROR = "error"

    @property
    def label(self) -> str:
        return _STATE_LABELS[self]


_STATE_LABELS = {
    ChannelState.DISCONNECTED: "未连接",
    ChannelState.CONNECTING: "连接中",
    ChannelState.CONNECTED: "已连接",
    ChannelState.RECONNECTING: "重连等待",
    ChannelState.CLOSING: "断开中",
    ChannelState.ERROR: "异常",
}


@dataclass
class Envelope:
    """统一通信信封。"""

    type: str = "message"
    topic: str = ""
    payload: Any = field(default_factory=dict)
    source: str = "uul"
    correlation_id: str = ""
    msg_id: str = field(default_factory=new_msg_id)
    timestamp: str = field(default_factory=now_iso)
    protocol: str = PROTOCOL
    managed_session: bool = field(default=False, init=False, compare=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "protocol": self.protocol,
            "msg_id": self.msg_id,
            "correlation_id": self.correlation_id,
            "type": self.type,
            "topic": self.topic,
            "source": self.source,
            "payload": self.payload,
            "timestamp": self.timestamp,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Envelope":
        if not isinstance(data, dict):
            raise TypeError("Envelope 数据必须为 dict")
        return cls(
            type=str(data.get("type") or "message"),
            topic=str(data.get("topic") or ""),
            payload=data.get("payload", {}),
            source=str(data.get("source") or ""),
            correlation_id=str(data.get("correlation_id") or ""),
            msg_id=str(data.get("msg_id") or new_msg_id()),
            timestamp=str(data.get("timestamp") or now_iso()),
            protocol=str(data.get("protocol") or PROTOCOL),
        )

    def reply(self, *, type: str = "response", payload: Any = None, topic: str | None = None,
              source: str = "uul") -> "Envelope":
        return Envelope(
            type=type,
            topic=self.topic if topic is None else topic,
            payload={} if payload is None else payload,
            source=source,
            correlation_id=self.msg_id,
        )


@dataclass
class ChannelConfig:
    channel_id: str
    name: str = ""
    url: str = ""
    transport_type: str = "ws_client"
    enabled: bool = True
    auto_connect: bool = True
    auth_token: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    ping_interval_sec: float = 20.0
    ping_timeout_sec: float = 10.0
    reconnect_enabled: bool = True
    reconnect_min_sec: float = 1.0
    reconnect_max_sec: float = 30.0
    send_hello_on_connect: bool = True
    verify_tls: bool = True
    max_message_bytes: int = 1 << 20
    outbound_mode: str = "envelope"
    source_name: str = ""
    # "" = 直连（默认，避免系统代理劫持内网连接）；"system" = 使用系统代理；其他 = 显式代理 URL
    proxy: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["headers"] = dict(self.headers)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ChannelConfig":
        if not isinstance(data, dict):
            raise ValueError("通道配置必须为对象")
        channel_id = str(data.get("channel_id") or "").strip()
        if not channel_id:
            raise ValueError("通道 ID 不能为空")
        defaults = cls(channel_id=channel_id)
        headers_raw = data.get("headers") or {}
        headers = {str(k): str(v) for k, v in headers_raw.items()} if isinstance(headers_raw, dict) else {}

        def _float(key: str, minimum: float) -> float:
            try:
                return max(minimum, float(data.get(key, getattr(defaults, key))))
            except (TypeError, ValueError):
                return getattr(defaults, key)

        try:
            max_bytes = max(1024, int(data.get("max_message_bytes", defaults.max_message_bytes)))
        except (TypeError, ValueError):
            max_bytes = defaults.max_message_bytes
        mode = str(data.get("outbound_mode") or "envelope")
        if mode not in {"envelope", "raw_text"}:
            mode = "envelope"
        reconnect_min = _float("reconnect_min_sec", 0.05)
        reconnect_max = max(reconnect_min, _float("reconnect_max_sec", 0.05))
        return cls(
            channel_id=channel_id,
            name=str(data.get("name") or channel_id),
            url=str(data.get("url") or "").strip(),
            transport_type=str(data.get("transport_type") or "ws_client"),
            enabled=bool(data.get("enabled", True)),
            auto_connect=bool(data.get("auto_connect", True)),
            auth_token=str(data.get("auth_token") or ""),
            headers=headers,
            ping_interval_sec=_float("ping_interval_sec", 0.0),
            ping_timeout_sec=_float("ping_timeout_sec", 0.0),
            reconnect_enabled=bool(data.get("reconnect_enabled", True)),
            reconnect_min_sec=reconnect_min,
            reconnect_max_sec=reconnect_max,
            send_hello_on_connect=bool(data.get("send_hello_on_connect", True)),
            verify_tls=bool(data.get("verify_tls", True)),
            max_message_bytes=max_bytes,
            outbound_mode=mode,
            source_name=str(data.get("source_name") or ""),
            proxy=str(data.get("proxy") or "").strip(),
        )


@dataclass
class ChannelSnapshot:
    channel_id: str
    name: str
    transport_type: str
    url: str
    state: ChannelState = ChannelState.DISCONNECTED
    reconnect_attempts: int = 0
    sent_count: int = 0
    received_count: int = 0
    connected_at: str = ""
    last_active_at: str = ""
    last_error: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["state"] = self.state.value
        data["state_label"] = self.state.label
        return data


@dataclass
class SendResult:
    accepted: bool
    channel_id: str
    msg_id: str = ""
    error_code: str = ""
    error_message: str = ""


@dataclass
class MessageRecord:
    """消息流水条目（UI 与审计使用）。"""

    direction: str  # "in" / "out"
    channel_id: str
    envelope: Envelope
    raw: str = ""
    at: str = field(default_factory=now_iso)


def mask_secret(value: str) -> str:
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 8:
        return "****"
    return f"{text[:4]}****{text[-4:]}"


SENSITIVE_HEADER_KEYS = frozenset({"authorization", "x-api-key", "x-token", "token", "cookie", "x-auth-token"})


def mask_headers(headers: dict[str, str]) -> dict[str, str]:
    return {
        k: (mask_secret(v) if k.strip().lower() in SENSITIVE_HEADER_KEYS else v)
        for k, v in (headers or {}).items()
    }
