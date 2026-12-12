"""通信层抽象接口。

二期的自动化 SDK（sdk/）与其他插件只依赖这里的协议与 contracts.models，
不得直接导入 transport/ 的具体实现。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Callable, Protocol, runtime_checkable

from .models import ChannelConfig, ChannelSnapshot, Envelope, SendResult

# (channel_id, envelope, raw_text)
InboundCallback = Callable[[str, Envelope, str], None]
StateCallback = Callable[[ChannelSnapshot], None]
# (channel_id, envelope, raw_text) 出站成功写入网络后回调
OutboundCallback = Callable[[str, Envelope, str], None]
InboundHandler = Callable[[str, Envelope], None]


class TransportChannel(ABC):
    """单条通道（一条长连接）的抽象。实现运行在 transport 的 asyncio 事件循环中。"""

    def __init__(self, config: ChannelConfig) -> None:
        self.config = config

    @property
    def channel_id(self) -> str:
        return self.config.channel_id

    @abstractmethod
    async def run(self) -> None:
        """连接主循环（含重连），直到 stop() 被调用。"""

    @abstractmethod
    async def stop(self) -> None:
        """主动停止并优雅关闭连接，不再重连。"""

    @abstractmethod
    def enqueue(self, envelope: Envelope | None, raw_text: str | None = None) -> SendResult:
        """在事件循环线程内把待发消息放入出站队列（非阻塞）。"""

    @abstractmethod
    def snapshot(self) -> ChannelSnapshot:
        """返回当前运行状态快照。"""


@runtime_checkable
class RemoteTransportService(Protocol):
    """注册到 PluginContext 的 "remote.transport" 服务协议。"""

    def list_channels(self) -> list[dict[str, Any]]: ...

    def set_hello_fields(self, channel_id: str, fields: dict) -> None: ...

    def is_managed_channel(self, channel_id: str) -> bool: ...

    def get_channel_status(self, channel_id: str) -> dict[str, Any] | None: ...

    def connect_channel(self, channel_id: str) -> bool: ...

    def disconnect_channel(self, channel_id: str) -> bool: ...

    def send_envelope(self, channel_id: str, envelope: Envelope | dict[str, Any]) -> SendResult: ...

    def send_text(self, channel_id: str, text: str, *, topic: str = "text",
                  as_envelope: bool | None = None) -> SendResult: ...

    def broadcast(self, envelope: Envelope | dict[str, Any], *, only_connected: bool = True) -> list[SendResult]: ...

    def subscribe_inbound(self, handler: InboundHandler, *, topic_prefix: str = "") -> str: ...

    def unsubscribe_inbound(self, token: str) -> None: ...

    def subscribe_status(self, handler: StateCallback) -> str: ...

    def unsubscribe_status(self, token: str) -> None: ...
