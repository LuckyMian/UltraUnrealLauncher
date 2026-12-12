"""模块 A：纯异步通信传输层（零 Qt 与业务插件依赖）。"""
from .codec import decode, encode
from .runtime import AsyncioTransportRuntime, ChannelManager
from .ws_client import WsClientChannel

__all__ = [
    "AsyncioTransportRuntime",
    "ChannelManager",
    "WsClientChannel",
    "decode",
    "encode",
]
