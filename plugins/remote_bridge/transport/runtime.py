"""独立后台 asyncio 运行时与多通道管理器（零 Qt / 零业务依赖）。"""
from __future__ import annotations

import asyncio
from concurrent.futures import Future
import contextlib
import logging
import threading
from typing import Any

from ..contracts.interfaces import InboundCallback, OutboundCallback, StateCallback, TransportChannel
from ..contracts.models import ChannelConfig, ChannelSnapshot, ChannelState, Envelope, SendResult
from .ws_client import WsClientChannel

logger = logging.getLogger(__name__)


class ChannelManager:
    """运行在 asyncio 事件循环内的多通道调度器。"""

    def __init__(
        self,
        *,
        on_inbound: InboundCallback | None = None,
        on_outbound: OutboundCallback | None = None,
        on_state: StateCallback | None = None,
    ) -> None:
        self._on_inbound = on_inbound
        self._on_outbound = on_outbound
        self._on_state = on_state
        self._configs: dict[str, ChannelConfig] = {}
        self._channels: dict[str, TransportChannel] = {}
        self.hello_fields: dict[str, dict] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def _create_channel(self, config: ChannelConfig) -> TransportChannel:
        if config.transport_type == "ws_client":
            return WsClientChannel(
                config,
                on_inbound=self._on_inbound,
                hello_fields=self.hello_fields,
                on_outbound=self._on_outbound,
                on_state=self._on_state,
            )
        raise ValueError(f"不支持的通道类型：{config.transport_type}")

    async def sync_configs(self, configs: list[ChannelConfig]) -> None:
        incoming = {cfg.channel_id: cfg for cfg in configs}
        # 移除已删除的通道
        for cid in list(self._configs):
            if cid not in incoming:
                await self.remove_channel(cid)
        # 新增或更新通道
        for cid, cfg in incoming.items():
            old = self._configs.get(cid)
            self._configs[cid] = cfg
            if old is None:
                self._channels[cid] = self._create_channel(cfg)
            elif old != cfg:
                was_running = cid in self._tasks and not self._tasks[cid].done()
                await self.disconnect_channel(cid)
                self._channels[cid] = self._create_channel(cfg)
                if was_running and cfg.enabled:
                    await self.connect_channel(cid)

    async def upsert_channel(self, config: ChannelConfig) -> None:
        cid = config.channel_id
        was_running = cid in self._tasks and not self._tasks[cid].done()
        if cid in self._channels:
            await self.disconnect_channel(cid)
        self._configs[cid] = config
        self._channels[cid] = self._create_channel(config)
        if was_running and config.enabled:
            await self.connect_channel(cid)

    async def remove_channel(self, channel_id: str) -> None:
        await self.disconnect_channel(channel_id)
        self._channels.pop(channel_id, None)
        self._configs.pop(channel_id, None)

    async def connect_channel(self, channel_id: str) -> bool:
        ch = self._channels.get(channel_id)
        cfg = self._configs.get(channel_id)
        if ch is None or cfg is None or not cfg.enabled:
            return False
        task = self._tasks.get(channel_id)
        if task is not None and not task.done():
            return True
        self._tasks[channel_id] = asyncio.create_task(ch.run(), name=f"ws-{channel_id}")
        return True

    async def disconnect_channel(self, channel_id: str) -> bool:
        ch = self._channels.get(channel_id)
        task = self._tasks.pop(channel_id, None)
        if ch is not None:
            await ch.stop()
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        return ch is not None

    async def connect_auto_channels(self) -> None:
        for cid, cfg in list(self._configs.items()):
            if cfg.enabled and cfg.auto_connect and cfg.url.strip():
                await self.connect_channel(cid)

    async def disconnect_all(self) -> None:
        for cid in list(self._tasks):
            await self.disconnect_channel(cid)

    def enqueue(self, channel_id: str, envelope: Envelope | None, raw_text: str | None = None) -> SendResult:
        ch = self._channels.get(channel_id)
        if ch is None:
            return SendResult(
                accepted=False,
                channel_id=channel_id,
                msg_id=envelope.msg_id if envelope else "",
                error_code="CHANNEL_NOT_FOUND",
                error_message=f"未找到通道：{channel_id}",
            )
        return ch.enqueue(envelope, raw_text)

    def broadcast(self, envelope: Envelope, *, only_connected: bool = True) -> list[SendResult]:
        results: list[SendResult] = []
        for cid, ch in list(self._channels.items()):
            snap = ch.snapshot()
            if only_connected and snap.state != ChannelState.CONNECTED:
                continue
            results.append(ch.enqueue(envelope, None))
        return results

    def snapshots(self) -> dict[str, ChannelSnapshot]:
        return {cid: ch.snapshot() for cid, ch in self._channels.items()}

    def snapshot(self, channel_id: str) -> ChannelSnapshot | None:
        ch = self._channels.get(channel_id)
        return ch.snapshot() if ch is not None else None


class AsyncioTransportRuntime:
    """在独立 daemon 线程运行 asyncio 事件循环，对外提供线程安全调用。"""

    def __init__(
        self,
        *,
        on_inbound: InboundCallback | None = None,
        on_outbound: OutboundCallback | None = None,
        on_state: StateCallback | None = None,
    ) -> None:
        self.manager = ChannelManager(
            on_inbound=on_inbound,
            on_outbound=on_outbound,
            on_state=on_state,
        )
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and self._loop is not None

    def start(self) -> None:
        with self._lock:
            if self.running:
                return
            self._ready.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="UUL-RemoteTransport",
                daemon=True,
            )
            self._thread.start()
        self._ready.wait(timeout=5.0)

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                with contextlib.suppress(Exception):
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            with contextlib.suppress(Exception):
                loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()
            self._loop = None

    def _submit(self, coro) -> Future:
        if not self.running or self._loop is None:
            coro.close()
            raise RuntimeError("传输运行时尚未启动")
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    def call_sync(self, coro, *, timeout: float = 5.0) -> Any:
        return self._submit(coro).result(timeout=timeout)

    def sync_configs(self, configs: list[ChannelConfig]) -> None:
        if self.running:
            self.call_sync(self.manager.sync_configs(configs))

    def connect_auto_channels(self) -> None:
        if self.running:
            self._submit(self.manager.connect_auto_channels())

    def connect_channel(self, channel_id: str) -> bool:
        if not self.running:
            return False
        return bool(self.call_sync(self.manager.connect_channel(channel_id)))

    def disconnect_channel(self, channel_id: str) -> bool:
        if not self.running:
            return False
        return bool(self.call_sync(self.manager.disconnect_channel(channel_id)))

    def send(self, channel_id: str, envelope: Envelope | None, raw_text: str | None = None) -> SendResult:
        if not self.running or self._loop is None:
            return SendResult(
                accepted=False,
                channel_id=channel_id,
                msg_id=envelope.msg_id if envelope else "",
                error_code="RUNTIME_NOT_RUNNING",
                error_message="传输运行时尚未启动",
            )
        fut: Future[SendResult] = Future()

        def _do() -> None:
            try:
                fut.set_result(self.manager.enqueue(channel_id, envelope, raw_text))
            except Exception as exc:
                fut.set_exception(exc)

        self._loop.call_soon_threadsafe(_do)
        return fut.result(timeout=2.0)

    def broadcast(self, envelope: Envelope, *, only_connected: bool = True) -> list[SendResult]:
        if not self.running or self._loop is None:
            return []
        fut: Future[list[SendResult]] = Future()

        def _do() -> None:
            try:
                fut.set_result(self.manager.broadcast(envelope, only_connected=only_connected))
            except Exception as exc:
                fut.set_exception(exc)

        self._loop.call_soon_threadsafe(_do)
        return fut.result(timeout=2.0)

    def snapshots(self) -> dict[str, ChannelSnapshot]:
        if not self.running or self._loop is None:
            return {}
        fut: Future[dict[str, ChannelSnapshot]] = Future()

        def _do() -> None:
            fut.set_result(self.manager.snapshots())

        self._loop.call_soon_threadsafe(_do)
        return fut.result(timeout=2.0)

    def stop(self, *, timeout: float = 3.0) -> None:
        with self._lock:
            loop = self._loop
            thread = self._thread
            if loop is None or thread is None:
                return
            with contextlib.suppress(Exception):
                asyncio.run_coroutine_threadsafe(self.manager.disconnect_all(), loop).result(timeout=timeout)
            with contextlib.suppress(Exception):
                loop.call_soon_threadsafe(loop.stop)
            thread.join(timeout=timeout)
            self._thread = None
