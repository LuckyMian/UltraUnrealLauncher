"""模块 A（通信层）真实本机回环测试：不依赖 PySide6，验证纯异步层独立性。"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import unittest

from websockets.asyncio.server import serve

from plugins.remote_bridge.contracts.models import ChannelConfig, ChannelState, Envelope
from plugins.remote_bridge.transport.runtime import AsyncioTransportRuntime


def _wait_until(predicate, timeout: float = 5.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


class _LoopbackWsServer:
    def __init__(self) -> None:
        self.received: list[str] = []
        self.headers_seen: list[dict[str, str]] = []
        self.port: int = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._server = None
        self._clients: set = set()
        self._stop_event: asyncio.Event | None = None

    def start(self, *, port: int = 0) -> None:
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, args=(port,), daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=5.0):
            raise RuntimeError("测试 WS 服务端启动超时")

    def _run(self, port: int) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._stop_event = asyncio.Event()
        loop.run_until_complete(self._main(port))
        loop.close()

    async def _handler(self, ws) -> None:
        self._clients.add(ws)
        self.headers_seen.append({k.lower(): v for k, v in ws.request.headers.items()})
        try:
            async for msg in ws:
                self.received.append(str(msg))
        finally:
            self._clients.discard(ws)

    async def _main(self, port: int) -> None:
        async with serve(self._handler, "127.0.0.1", port) as server:
            self._server = server
            sock = server.sockets[0]
            self.port = sock.getsockname()[1]
            self._ready.set()
            await self._stop_event.wait()

    def push_to_clients(self, text: str) -> None:
        if not self._loop:
            return

        async def _send() -> None:
            for ws in list(self._clients):
                await ws.send(text)

        asyncio.run_coroutine_threadsafe(_send(), self._loop).result(timeout=3.0)

    def stop(self) -> None:
        if self._loop and self._stop_event:
            self._loop.call_soon_threadsafe(self._stop_event.set)
        if self._thread:
            self._thread.join(timeout=3.0)


class RemoteBridgeTransportTests(unittest.TestCase):
    def test_bidirectional_and_raw_fallback(self):
        server = _LoopbackWsServer()
        server.start()
        self.addCleanup(server.stop)

        inbound: list[tuple[str, Envelope, str]] = []
        states: list[ChannelState] = []

        runtime = AsyncioTransportRuntime(
            on_inbound=lambda cid, env, raw: inbound.append((cid, env, raw)),
            on_state=lambda snap: states.append(snap.state),
        )
        runtime.start()
        self.addCleanup(runtime.stop)

        cfg = ChannelConfig(
            channel_id="dingtalk_pc",
            name="钉钉机器人主机",
            url=f"ws://127.0.0.1:{server.port}/ws",
            auth_token="secret_tok_123456",
            headers={"X-Custom": "uul-test"},
            ping_interval_sec=0.0,
            reconnect_min_sec=0.1,
            reconnect_max_sec=0.5,
            send_hello_on_connect=True,
        )
        runtime.sync_configs([cfg])
        self.assertTrue(runtime.connect_channel("dingtalk_pc"))

        self.assertTrue(
            _wait_until(
                lambda: runtime.snapshots().get("dingtalk_pc") is not None
                and runtime.snapshots()["dingtalk_pc"].state == ChannelState.CONNECTED
                and len(server.received) >= 1
            ),
            "未能建连并收到 hello 握手",
        )
        self.assertEqual(server.headers_seen[0].get("authorization"), "Bearer secret_tok_123456")
        self.assertEqual(server.headers_seen[0].get("x-custom"), "uul-test")
        hello_data = json.loads(server.received[0])
        self.assertEqual(hello_data["type"], "hello")
        self.assertEqual(hello_data["topic"], "uul.online")

        # 出站发送标准信封与纯文本
        res1 = runtime.send("dingtalk_pc", Envelope(type="event", topic="uul.ping", payload={"ok": True}))
        res2 = runtime.send("dingtalk_pc", None, "plain outbound")
        self.assertTrue(res1.accepted)
        self.assertTrue(res2.accepted)
        self.assertTrue(_wait_until(lambda: len(server.received) >= 3))
        self.assertEqual(server.received[2], "plain outbound")

        # 入站接收标准信封与纯文本兜底
        server.push_to_clients(
            json.dumps({"protocol": "uul.ws/1.0", "type": "command", "topic": "dingtalk.cmd", "payload": {"a": 1}})
        )
        server.push_to_clients("纯文本你好")
        self.assertTrue(_wait_until(lambda: len(inbound) >= 2))
        self.assertEqual(inbound[0][1].type, "command")
        self.assertEqual(inbound[0][1].topic, "dingtalk.cmd")
        self.assertEqual(inbound[1][1].type, "raw")
        self.assertEqual(inbound[1][1].payload, {"text": "纯文本你好"})

    def test_auto_reconnect_and_not_connected_guard(self):
        server = _LoopbackWsServer()
        server.start()
        port = server.port

        runtime = AsyncioTransportRuntime()
        runtime.start()
        self.addCleanup(runtime.stop)

        cfg = ChannelConfig(
            channel_id="reconn",
            url=f"ws://127.0.0.1:{port}",
            ping_interval_sec=0.0,
            reconnect_min_sec=0.1,
            reconnect_max_sec=0.2,
            send_hello_on_connect=False,
        )
        runtime.sync_configs([cfg])
        # 未连接时立即快速失败
        res = runtime.send("reconn", Envelope(type="message", topic="t", payload={}))
        self.assertFalse(res.accepted)
        self.assertEqual(res.error_code, "CHANNEL_NOT_CONNECTED")

        runtime.connect_channel("reconn")
        self.assertTrue(
            _wait_until(lambda: runtime.snapshots()["reconn"].state == ChannelState.CONNECTED)
        )

        # 模拟对端重启
        server.stop()
        self.assertTrue(
            _wait_until(lambda: runtime.snapshots()["reconn"].state != ChannelState.CONNECTED)
        )
        server2 = _LoopbackWsServer()
        server2.start(port=port)
        self.addCleanup(server2.stop)

        self.assertTrue(
            _wait_until(lambda: runtime.snapshots()["reconn"].state == ChannelState.CONNECTED, timeout=6.0)
        )


if __name__ == "__main__":
    unittest.main()
