"""供其他插件及二期自动化 SDK 调用的 remote.transport 服务门面。"""
from __future__ import annotations

import logging
import socket
from typing import Any, Callable
from uuid import uuid4

from .contracts.interfaces import InboundHandler, StateCallback
from .contracts.models import (
    ChannelConfig,
    ChannelSnapshot,
    Envelope,
    SendResult,
    mask_headers,
    mask_secret,
)
from .qt_bridge import TransportQtBridge
from .transport.runtime import AsyncioTransportRuntime
from .transport import erp_dev

logger = logging.getLogger(__name__)


class RemoteTransportFacade:
    """实现 RemoteTransportService 协议，并负责订阅分发与 Fail-Open 隔离。"""

    def __init__(self, runtime: AsyncioTransportRuntime, bridge: TransportQtBridge) -> None:
        self._runtime = runtime
        self._bridge = bridge
        self._configs: dict[str, ChannelConfig] = {}
        self._inbound_subs: dict[str, tuple[str, InboundHandler]] = {}
        self._status_subs: dict[str, StateCallback] = {}

        self._bridge.inbound_received.connect(self._dispatch_inbound)
        self._bridge.state_changed.connect(self._dispatch_status)

    def set_configs(self, configs: list[ChannelConfig]) -> None:
        self._configs = {cfg.channel_id: cfg for cfg in configs}
        self._runtime.sync_configs(configs)

    def list_channels(self) -> list[dict[str, Any]]:
        snaps = self._runtime.snapshots()
        result: list[dict[str, Any]] = []
        for cid, cfg in self._configs.items():
            snap = snaps.get(cid)
            item = {
                "channel_id": cfg.channel_id,
                "name": cfg.name or cfg.channel_id,
                "transport_type": cfg.transport_type,
                "url": cfg.url,
                "enabled": cfg.enabled,
                "auto_connect": cfg.auto_connect,
                "auth_token_masked": mask_secret(cfg.auth_token),
                "headers_masked": mask_headers(cfg.headers),
                "outbound_mode": cfg.outbound_mode,
            }
            if snap is not None:
                item.update(snap.to_dict())
            result.append(item)
        return result

    def get_channel_status(self, channel_id: str) -> dict[str, Any] | None:
        snaps = self._runtime.snapshots()
        snap = snaps.get(channel_id)
        return snap.to_dict() if snap is not None else None

    def connect_channel(self, channel_id: str) -> bool:
        return self._runtime.connect_channel(channel_id)

    def set_hello_fields(self, channel_id: str, fields: dict) -> None:
        # 网络线程只读完整快照，不从该线程调用订阅方。
        self._runtime.manager.hello_fields[channel_id] = dict(fields)

    def is_managed_channel(self, channel_id: str) -> bool:
        cfg = self._configs.get(channel_id)
        return bool(cfg and cfg.enabled and channel_id in erp_dev.TARGETS and cfg.url == erp_dev.ADDRESS)

    def disconnect_channel(self, channel_id: str) -> bool:
        return self._runtime.disconnect_channel(channel_id)

    def send_envelope(self, channel_id: str, envelope: Envelope | dict[str, Any]) -> SendResult:
        if isinstance(envelope, dict):
            env = Envelope.from_dict(envelope)
        elif isinstance(envelope, Envelope):
            env = envelope
        else:
            raise TypeError("envelope 必须为 Envelope 或 dict")
        if not env.source:
            cfg = self._configs.get(channel_id)
            env.source = (cfg.source_name.strip() if cfg and cfg.source_name else "") or socket.gethostname()
        return self._runtime.send(channel_id, env, None)

    def send_text(
        self,
        channel_id: str,
        text: str,
        *,
        topic: str = "text",
        as_envelope: bool | None = None,
    ) -> SendResult:
        cfg = self._configs.get(channel_id)
        use_envelope = (cfg.outbound_mode == "envelope") if (as_envelope is None and cfg is not None) else bool(
            True if as_envelope is None else as_envelope
        )
        if not use_envelope:
            return self._runtime.send(channel_id, None, str(text))
        source = (cfg.source_name.strip() if cfg and cfg.source_name else "") or socket.gethostname()
        env = Envelope(type="message", topic=topic, payload={"text": str(text)}, source=source)
        return self._runtime.send(channel_id, env, None)

    def broadcast(self, envelope: Envelope | dict[str, Any], *, only_connected: bool = True) -> list[SendResult]:
        env = Envelope.from_dict(envelope) if isinstance(envelope, dict) else envelope
        if not env.source:
            env.source = socket.gethostname()
        return self._runtime.broadcast(env, only_connected=only_connected)

    def subscribe_inbound(self, handler: InboundHandler, *, topic_prefix: str = "") -> str:
        if not callable(handler):
            raise TypeError("handler 必须可调用")
        token = uuid4().hex
        self._inbound_subs[token] = (str(topic_prefix or ""), handler)
        return token

    def unsubscribe_inbound(self, token: str) -> None:
        self._inbound_subs.pop(token, None)

    def subscribe_status(self, handler: StateCallback) -> str:
        if not callable(handler):
            raise TypeError("handler 必须可调用")
        token = uuid4().hex
        self._status_subs[token] = handler
        return token

    def unsubscribe_status(self, token: str) -> None:
        self._status_subs.pop(token, None)

    def _dispatch_inbound(self, channel_id: str, envelope: Envelope, _raw: str) -> None:
        for prefix, handler in list(self._inbound_subs.values()):
            if prefix and not envelope.topic.startswith(prefix):
                continue
            try:
                handler(channel_id, envelope)
            except Exception:
                logger.exception("remote.transport 入站订阅回调异常（channel=%s）", channel_id)

    def _dispatch_status(self, snapshot: ChannelSnapshot) -> None:
        for handler in list(self._status_subs.values()):
            try:
                handler(snapshot)
            except Exception:
                logger.exception("remote.transport 状态订阅回调异常（channel=%s）", snapshot.channel_id)
