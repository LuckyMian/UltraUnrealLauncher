"""基于 websockets.asyncio.client 的全双工长连接客户端通道。"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import socket
import ssl
from typing import Any

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from ..contracts.interfaces import (
    InboundCallback,
    OutboundCallback,
    StateCallback,
    TransportChannel,
)
from ..contracts.models import (
    ChannelConfig,
    ChannelSnapshot,
    ChannelState,
    Envelope,
    SendResult,
    now_iso,
)
from .codec import decode, encode
from . import erp_dev

logger = logging.getLogger(__name__)

_STOP_SENTINEL = object()


class WsClientChannel(TransportChannel):
    """单条 WebSocket 客户端长连接，支持心跳、鉴权头、有界出站队列与指数退避重连。"""

    def __init__(
        self,
        config: ChannelConfig,
        *,
        on_inbound: InboundCallback | None = None,
        on_outbound: OutboundCallback | None = None,
        on_state: StateCallback | None = None,
        queue_maxsize: int = 256,
        hello_fields: dict[str, dict] | None = None,
    ) -> None:
        super().__init__(config)
        self._hello_fields = hello_fields if hello_fields is not None else {}
        self._managed = False
        self._on_inbound = on_inbound
        self._on_outbound = on_outbound
        self._on_state = on_state
        self._queue_maxsize = max(16, int(queue_maxsize))
        self._queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=self._queue_maxsize)

        self._state = ChannelState.DISCONNECTED
        self._reconnect_attempts = 0
        self._sent_count = 0
        self._received_count = 0
        self._connected_at = ""
        self._last_active_at = ""
        self._last_error = ""

        self._stop_requested = False
        self._ws: Any = None
        self._sleep_task: asyncio.Task | None = None

    def snapshot(self) -> ChannelSnapshot:
        return ChannelSnapshot(
            channel_id=self.config.channel_id,
            name=self.config.name or self.config.channel_id,
            transport_type=self.config.transport_type,
            url=self.config.url,
            state=self._state,
            reconnect_attempts=self._reconnect_attempts,
            sent_count=self._sent_count,
            received_count=self._received_count,
            connected_at=self._connected_at,
            last_active_at=self._last_active_at,
            last_error=self._last_error,
        )

    def _emit_state(self, state: ChannelState, *, error: str | None = None) -> None:
        self._state = state
        if error is not None:
            self._last_error = error
        if self._on_state is not None:
            try:
                self._on_state(self.snapshot())
            except Exception:
                logger.exception("通道状态回调异常：%s", self.channel_id)

    def enqueue(self, envelope: Envelope | None, raw_text: str | None = None) -> SendResult:
        msg_id = envelope.msg_id if envelope is not None else ""
        if self._stop_requested or self._state != ChannelState.CONNECTED or self._ws is None:
            return SendResult(
                accepted=False,
                channel_id=self.channel_id,
                msg_id=msg_id,
                error_code="CHANNEL_NOT_CONNECTED",
                error_message=f"通道 {self.channel_id} 当前未连接（{self._state.label}）",
            )
        try:
            text = encode(envelope, raw_text)
        except Exception as exc:
            return SendResult(
                accepted=False,
                channel_id=self.channel_id,
                msg_id=msg_id,
                error_code="ENCODE_ERROR",
                error_message=str(exc),
            )
        try:
            self._queue.put_nowait((envelope, text))
        except asyncio.QueueFull:
            return SendResult(
                accepted=False,
                channel_id=self.channel_id,
                msg_id=msg_id,
                error_code="OUTBOUND_QUEUE_FULL",
                error_message=f"通道 {self.channel_id} 出站队列已满（{self._queue_maxsize}）",
            )
        return SendResult(accepted=True, channel_id=self.channel_id, msg_id=msg_id)

    def _build_headers(self) -> dict[str, str]:
        headers = dict(self.config.headers or {})
        token = self.config.auth_token.strip()
        if token and not any(k.lower() == "authorization" for k in headers):
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _build_ssl(self) -> ssl.SSLContext | None:
        if not self.config.url.lower().startswith("wss://"):
            return None
        if self.config.verify_tls:
            return ssl.create_default_context()
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _resolve_proxy(self) -> Any:
        p = self.config.proxy.strip()
        if not p:
            return None
        if p.lower() == "system":
            return True
        return p

    def _drain_queue(self) -> None:
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    async def _send_hello(self, ws: Any) -> None:
        hostname = socket.gethostname()
        source = self.config.source_name.strip() or hostname
        hello = Envelope(
            type="hello",
            topic="uul.online",
            source=source,
            payload={
                **(self._hello_fields.get(self.channel_id, {}) if self._managed else {}),
                "app": "UltraUnrealLauncher",
                "plugin_version": "1.4",
                "hostname": hostname,
                "channel_id": self.channel_id,
            },
        )
        text = encode(hello)
        await ws.send(text)
        self._sent_count += 1
        self._last_active_at = now_iso()
        if self._on_outbound is not None:
            try:
                self._on_outbound(self.channel_id, hello, text)
            except Exception:
                logger.exception("出站回调异常：%s", self.channel_id)

    async def _send_loop(self, ws: Any) -> None:
        while not self._stop_requested:
            item = await self._queue.get()
            if item is _STOP_SENTINEL:
                break
            envelope, text = item
            await ws.send(text)
            self._sent_count += 1
            self._last_active_at = now_iso()
            if self._on_outbound is not None:
                try:
                    env = envelope if envelope is not None else Envelope(
                        type="raw", topic="raw.text", payload={"text": text}, source="uul"
                    )
                    self._on_outbound(self.channel_id, env, text)
                except Exception:
                    logger.exception("出站回调异常：%s", self.channel_id)

    async def _recv_loop(self, ws: Any) -> None:
        source_fallback = self.config.name or self.channel_id
        async for message in ws:
            self._received_count += 1
            self._last_active_at = now_iso()
            env, raw_text = decode(message, source=source_fallback)
            if self._managed and isinstance(message, str) and env.type in ('command', 'response'):
                # 宽松解码可替普通聊天补齐字段，受管消息必须由对端明确提供。
                wire = json.loads(message)
                env.managed_session = all(wire.get(key) == getattr(env, key)
                                          for key in ('protocol', 'source', 'msg_id', 'type', 'topic'))
            if self._on_inbound is not None:
                try:
                    self._on_inbound(self.channel_id, env, raw_text)
                except Exception:
                    logger.exception("入站回调异常：%s", self.channel_id)

    async def run(self) -> None:
        self._stop_requested = False
        self._reconnect_attempts = 0
        url = self.config.url.strip()
        if not url:
            self._emit_state(ChannelState.ERROR, error="WebSocket 地址不能为空")
            return

        while not self._stop_requested:
            self._emit_state(ChannelState.CONNECTING, error="")
            try:
                headers = self._build_headers()
                ssl_ctx = self._build_ssl()
                ping_interval = self.config.ping_interval_sec if self.config.ping_interval_sec > 0 else None
                ping_timeout = self.config.ping_timeout_sec if self.config.ping_timeout_sec > 0 else None
                connect_kwargs: dict[str, Any] = {
                    "additional_headers": headers or None,
                    "proxy": self._resolve_proxy(),
                    "ping_interval": ping_interval,
                    "ping_timeout": ping_timeout,
                    "max_size": self.config.max_message_bytes,
                    "open_timeout": 10,
                    "close_timeout": 5,
                }
                if ssl_ctx is not None:
                    connect_kwargs["ssl"] = ssl_ctx

                async with contextlib.AsyncExitStack() as stack:
                    target = url
                    self._managed = False
                    if self.channel_id in erp_dev.TARGETS and url == erp_dev.ADDRESS:
                        sock, token = await stack.enter_async_context(erp_dev.open_erp(self.channel_id))
                        self._managed = True
                        if self._stop_requested:
                            break
                        target = f'ws://{erp_dev.TARGETS[self.channel_id][1]}/uul'
                        connect_kwargs.update(sock=sock, proxy=None, additional_headers={'Authorization': 'Bearer ' + token})
                    ws = await stack.enter_async_context(connect(target, **connect_kwargs))
                    self._ws = ws
                    self._reconnect_attempts = 0
                    self._connected_at = now_iso()
                    self._last_active_at = self._connected_at
                    self._drain_queue()
                    if self.config.send_hello_on_connect or self._managed:
                        await self._send_hello(ws)
                    self._emit_state(ChannelState.CONNECTED, error="")

                    send_task = asyncio.create_task(self._send_loop(ws))
                    recv_task = asyncio.create_task(self._recv_loop(ws))
                    done, pending = await asyncio.wait(
                        {send_task, recv_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for task in pending:
                        task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await task
                    for task in done:
                        exc = task.exception()
                        if exc is not None and not isinstance(exc, (asyncio.CancelledError, ConnectionClosed)):
                            raise exc
            except asyncio.CancelledError:
                break
            except Exception as exc:
                if self._stop_requested:
                    break
                self._last_error = str(exc) or exc.__class__.__name__
                logger.warning("通道 %s 连接中断/失败：%s", self.channel_id, self._last_error)
            finally:
                self._ws = None

            if self._stop_requested or not self.config.reconnect_enabled:
                break

            delay = min(
                self.config.reconnect_max_sec,
                self.config.reconnect_min_sec * (2 ** self._reconnect_attempts),
            )
            jitter = delay * random.uniform(-0.2, 0.2)
            wait_sec = max(0.05, delay + jitter)
            self._reconnect_attempts += 1
            self._emit_state(ChannelState.RECONNECTING, error=self._last_error)
            try:
                self._sleep_task = asyncio.create_task(asyncio.sleep(wait_sec))
                await self._sleep_task
            except asyncio.CancelledError:
                break
            finally:
                self._sleep_task = None

        final_state = ChannelState.ERROR if (self._last_error and not self._stop_requested) else ChannelState.DISCONNECTED
        self._emit_state(final_state)

    async def stop(self) -> None:
        self._stop_requested = True
        if self._state in {ChannelState.CONNECTED, ChannelState.CONNECTING, ChannelState.RECONNECTING}:
            self._emit_state(ChannelState.CLOSING)
        if self._sleep_task is not None and not self._sleep_task.done():
            self._sleep_task.cancel()
        with contextlib.suppress(asyncio.QueueFull):
            self._queue.put_nowait(_STOP_SENTINEL)
        ws = self._ws
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close(code=1000, reason="launcher_shutdown")
