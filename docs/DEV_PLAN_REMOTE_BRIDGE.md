# 开发计划：新增「远程通信桥接（WebSocket 双向长连接）」插件（一期拉通通信）

## 一、需求背景与一期/二期边界

### 1.1 背景与目标
为打通 **Ultra Unreal Launcher（简称 UUL）** 与外部远程控制端（当前主要为已搭建好钉钉机器人的另一台电脑，后续可扩展至飞书、自建 Web 控制台、CI/CD 网关等）之间的实时双向通道，需新增一个独立插件 `plugins/remote_bridge/`：
- **双向实时通信**：支持 UUL 主动将内部事件/状态/消息推送出去，也支持外部通过长连接向 UUL 下发指令或消息。
- **平台无关、足够抽象**：通信层不写死钉钉协议或特定业务格式，通过标准消息信封（Envelope）与可扩展通道接口（`TransportChannel`）支持多通道、多对端接入。
- **双模块严格解耦**：插件内部拆分为 **「模块 A：通信传输层（`transport/`）」** 与 **「模块 B：自动化 SDK 层（`sdk/`）」**，两者互不耦合、可独立演进。

### 1.2 项目规范约束
- **独立插件目录**：`plugins/remote_bridge/`，`PluginInfo(id="remote.bridge", name="远程通信桥接", description="...", version="1.0", order=12)`；启动器主程序 `launcher/` **零修改**，由 `PluginManager` 自动发现加载。
- **独立版本管理**：维护 `plugins/remote_bridge/README.md`，记录插件当前版本号（`1.0`）与更新日志，并与 `__init__.py` 中 `PluginInfo.version` 保持一致。
- **跨插件解耦**：严禁在顶层硬 `import` 其他业务插件；对外暴露能力通过 `PluginContext.register_service("remote.transport", ...)` 注册；插件卸载/关闭时由 `PluginManager` 调用 `unregister_owner` 与 `shutdown()` 自动回收资源。
- **表格交互规范**：插件内所有表格均须采用 `QHeaderView.ResizeMode.Interactive` 与 `setStretchLastSection(False)`，支持鼠标拖动列边界调整列宽，并在数据刷新与页面切换时保留用户调整的列宽，内容超出时允许横向滚动。

### 1.3 一期与二期划分
| 阶段 | 核心范围 | 产出与目标 |
| :--- | :--- | :--- |
| **一期（本计划范围）** | **契约层 `contracts/` + 模块 A 通信层 `transport/` + Qt 桥接 + 配置持久化 + 联调 UI + 服务注册** | 彻底拉通 UUL 与外部 WebSocket 服务端（如钉钉机器人所在电脑）的双向长连接通信；支持多通道管理、心跳保活、断线自动重连、Token/Header 鉴权、标准 JSON 与纯文本双向调试、收发流水监控；向 `PluginContext` 注册 `remote.transport` 服务；通过真实本机回环自动化测试与 GUI 冒烟测试。 |
| **二期（后续规划，本期预留接口）** | **模块 B 自动化 SDK 层 `sdk/`** | 基于一期暴露的 `remote.transport` 服务与 `contracts/` 模型独立构建，不改动通信层内部代码；通过 `PluginContext.get_service(...)` 调用 `auto_pack`（需补齐 `auto.pack` 服务）、`oss_publisher`、`vcs_manager`、`engine_manager`、`hardware_info` 等插件，实现钉钉远程一键打包、进度自动播报、日志拉取与权限白名单控制。 |

---

## 二、总体架构与双模块解耦设计

### 2.1 系统分层架构图

```text
  外部平台（钉钉机器人所在电脑 / 飞书网关 / 自建控制台 / 其他 WS 服务端）
                 ▲                                      │
                 │ 出站（事件 / 回复 / 测试消息）         │ 入站（指令 / 控制 / 通知）
                 │                                      ▼
┌────────────────────────────────────────────────────────────────────────────┐
│                    plugins/remote_bridge/ （独立插件）                      │
│                                                                            │
│  ┌──────────────────────────────────────────────────────────────────────┐  │
│  │  模块 A：通信传输层 transport/ （独立 asyncio 后台线程，零 UI/业务依赖） │  │
│  │  • AsyncioTransportRuntime（专属事件循环线程与生命周期管理）           │  │
│  │  • ChannelManager（多通道调度、线程安全出站队列、事件回调派发）          │  │
│  │  • WsClientChannel（基于 websockets 的异步全双工客户端 + 自动重连）     │  │
│  │  • EnvelopeCodec（JSON 信封编解码 + 非标准 JSON/纯文本宽松兜底）       │  │
│  └──────────────────────────▲─────────────────────────┬─────────────────┘  │
│                             │                         │                    │
│  ═══════════════════════════╧═════════════════════════▼══════════════════  │
│   contracts/ （纯 Python 数据契约与抽象接口，双方唯一共享层）               │
│   • models.py: Envelope, ChannelConfig, ChannelState, ChannelSnapshot...   │
│   • interfaces.py: TransportChannel, RemoteTransportService, InboundHandler│
│  ═══════════════════════════▲═════════════════════════┬══════════════════  │
│                             │                         │                    │
│  ┌──────────────────────────┴─────────────────────────▼─────────────────┐  │
│  │  qt_bridge.py（Signal 跨线程主线程派发） + service.py（服务门面）       │  │
│  │  → 注册至 PluginContext: context.register_service("remote.transport") │  │
│  └──────────────────────────┬─────────────────────────┬─────────────────┘  │
│                             │                         │                    │
│              ┌──────────────▼──────────┐   ┌──────────▼─────────────────┐  │
│              │ 一期：插件 UI 与调试台   │   │ 二期（预留）：模块 B 自动化 SDK│  │
│              │ page.py / dialog.py     │   │ sdk/（订阅 remote.transport │  │
│              │ 通道表 / 发送调试 / 流水 │   │ 调用 auto.pack 等插件服务） │  │
│              └─────────────────────────┘   └────────────────────────────┘  │
└────────────────────────────────────────────────────────────────────────────┘
```

### 2.2 模块 A 与模块 B 的解耦硬边界
1. **单向依赖规则**：
   - `contracts/` 为纯标准库 Python 数据类与抽象协议（`typing.Protocol` / `abc.ABC`），**零第三方库与 Qt 依赖**。
   - `transport/` 只依赖 `contracts/` 与 `websockets`，**严禁导入 PySide6、严禁导入 `launcher.*`、严禁导入任何业务插件**；可完全脱离 Qt 与 UUL 主程序独立运行单元测试。
   - `sdk/`（二期）只依赖 `contracts/` 与 `PluginContext.get_service("remote.transport")`，**严禁直接导入 `transport/` 内部实现类**；通信底层的断线重连、心跳、帧编解码、线程切换对 SDK 完全透明。
2. **多通道与未来扩展性**：
   - 通道抽象为 `TransportChannel`；一期优先实现最核心的 `WsClientChannel`（`type="ws_client"`，UUL 主动连对端 WS 服务端）；
   - 未来如需让 UUL 本机充当服务端（`ws_server`）或直连钉钉 Stream / 飞书 / MQTT，只需在 `transport/` 下新增对应的 `TransportChannel` 子类并在 `ChannelManager` 注册类型即可，`service.py`、`page.py` 和二期 `sdk/` 均无需修改。

---

## 三、WebSocket 开源库选型与线程模型

### 3.1 开源 WebSocket 库对比与选型结论
已核查项目 `.conda`（Python 3.12）当前尚未安装任何独立 WebSocket 第三方库。对主流开源 Python WebSocket 库对比如下：

| 候选库 | 协议与 I/O 模型 | 性能与扩展 | Windows Python 3.12 适配 | 维护活跃度与依赖体积 | 结论 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`websockets`** (`aaugustin/websockets`) | 原生 `asyncio` 异步全双工（客户端 + 服务端） | 内置 **C 扩展 `websockets.speedups`** 加速掩码/帧解析与 UTF-8 校验，支持 `permessage-deflate` 压缩 | **官方提供 `win_amd64` 预编译 wheel**，无需本机 MSVC 编译 | 极活跃（14.x/15.x 系列），纯专注 WS 协议、**零多余传递依赖**，BSD-3-Clause | **选用** |
| `aiohttp` | `asyncio` HTTP+WS 大框架 | Cython 加速，吞吐高 | 有 wheel，但需顺带装一整套 HTTP Client/Server、multidict、yarl 等 | 体积重，大材小用 | 不选 |
| `websocket-client` | 同步阻塞单线程 Socket | 纯 Python 帧处理 | 纯 Python | 需为每个连接手写双线程（读线程+写线程）与锁，并发及资源回收繁琐 | 不选 |
| `picows` | Cython 极低延迟底层 WS | 极致吞吐（高频交易向） | 小众，无官方内置客户端重连/路由等高层稳态工具，需手写更多协议胶水 | 生态与文档较窄，维护风险高于 `websockets` | 不选 |

**最终选型**：选用 **`websockets>=14.0,<16`**。
- 使用新版 `websockets.asyncio.client.connect`（14.x 引入的现代异步 API）及内置指数退避重连循环；
- 配套同步更新 `requirements.txt` 与 `install_deps.bat` 的校验列表（在正式开发阶段执行安装与验证，本次规划阶段不改动）。

### 3.2 后台 `asyncio` 线程 ↔ PySide6 主线程协作模型
由于 `websockets` 基于 `asyncio` 事件循环，而 UUL 桌面界面基于 PySide6 主事件循环，两者采用严格的 **单向跨线程桥接**：

```text
[Qt 主线程]                                        [daemon 后台线程: AsyncioTransportRuntime]
  ├─ UI 操作 / remote.transport.send_*() ──(call_soon_threadsafe)──▶ asyncio.Queue(maxsize=256)
  │                                                                        │
  │                                                                 WsClientChannel
  │                                                                 (send_loop / recv_loop)
  │                                                                        │
  └─ TransportQtBridge (QObject Signal) ◀──(Qt QueuedConnection)── 回调触发 on_inbound / on_state
```

1. **启动与线程模型**：`AsyncioTransportRuntime` 在插件初始化后按配置启动一个守护线程（`daemon=True`，线程名 `UUL-RemoteTransport`），在线程内创建并运行独立的 `asyncio.new_event_loop()`。
2. **出站非阻塞与背压**：主线程调用 `send_envelope` / `send_text` 时，通过 `loop.call_soon_threadsafe(...)` 将消息放入对应通道的有界队列 `asyncio.Queue(maxsize=256)`：
   - 通道未连接时：立即返回 `SendResult(accepted=False, error_code="CHANNEL_NOT_CONNECTED")`（不阻塞 UI，也不静默假装成功）；
   - 队列已满时：立即返回 `SendResult(accepted=False, error_code="OUTBOUND_QUEUE_FULL")`，保护内存不被慢连接拖垮。
3. **入站线程安全切回主线程**：后台协程收到帧或连接状态变化后，回调 `TransportQtBridge` 的内部方法，通过 `QObject.Signal` 发出事件；PySide6 自动以 `Qt.ConnectionType.QueuedConnection` 投递到主线程，保证所有订阅者（UI 页面、`PluginContext` 日志、未来模块 B SDK）都在主线程安全执行，无需业务层加锁。
4. **优雅关闭（Shutdown）**：`RemoteBridgePlugin.shutdown()` 调用 `runtime.stop(timeout=3.0)`，向事件循环投递取消所有通道协程、发送 WS Close 帧（`code=1000, reason="launcher_shutdown"`）、关闭队列与连接后 `loop.stop()`，并 `thread.join(timeout=3.0)`，确保退出 UUL 无残余线程与报错。

---

## 四、目录结构与核心接口设计（`plugins/remote_bridge/`）

### 4.1 目录结构规划

```text
plugins/remote_bridge/
├── __init__.py              # RemoteBridgePlugin 入口，创建页面、装配服务、注销清理
├── README.md                # 插件版本号（1.0）与版本更新日志
├── contracts/
│   ├── __init__.py
│   ├── models.py            # Envelope、ChannelConfig、ChannelState、ChannelSnapshot、SendResult、MessageRecord
│   └── interfaces.py        # TransportChannel 抽象基类、RemoteTransportService 协议、回调类型定义
├── transport/
│   ├── __init__.py
│   ├── codec.py             # Envelope JSON 编解码与纯文本/非标准 JSON 宽松兜底解析
│   ├── ws_client.py         # WsClientChannel（基于 websockets 的异步客户端 + 心跳 + 退避重连）
│   └── runtime.py           # AsyncioTransportRuntime 与 ChannelManager（多通道管理）
├── qt_bridge.py             # TransportQtBridge：后台线程事件 -> Qt Signal 安全派发
├── service.py               # RemoteTransportFacade：注册为 PluginContext "remote.transport" 服务
├── config_store.py          # 多通道与全局偏好原子持久化（QSaveFile / 临时文件原子替换 + 密钥脱敏）
├── channel_dialog.py        # 新增 / 编辑 WebSocket 通道弹窗
└── page.py                  # 插件主界面：通道状态表 + 双向调试发送区 + 实时消息流水表与报文详情
```

### 4.2 核心契约模型（`contracts/models.py`）
- **`ChannelState`（枚举）**：`DISCONNECTED`（未连接）、`CONNECTING`（连接中）、`CONNECTED`（已连接）、`RECONNECTING`（重连等待中）、`CLOSING`（断开中）、`ERROR`（异常）。
- **`ChannelConfig`（数据类）**：
  - `channel_id: str`（唯一标识，如 `dingtalk_bot_pc`）
  - `name: str`（显示名称，如 `钉钉机器人主机`）
  - `transport_type: str = "ws_client"`（一期固定 `"ws_client"`，预留扩展）
  - `url: str`（如 `ws://192.168.1.50:8765/uul` 或 `wss://...`）
  - `enabled: bool = True`
  - `auto_connect: bool = True`（启动 UUL 时自动连接）
  - `auth_token: str = ""`（可选 Bearer Token 或握手密钥）
  - `headers: dict[str, str]`（可选自定义请求头，如 `X-Client-Id`）
  - `ping_interval_sec: float = 20.0`（WS Ping 间隔）
  - `ping_timeout_sec: float = 10.0`（Pong 超时判死）
  - `reconnect_enabled: bool = True`
  - `reconnect_min_sec: float = 1.0` / `reconnect_max_sec: float = 30.0`
  - `send_hello_on_connect: bool = True`（建连后是否自动发一条 `hello` 握手包）
  - `verify_tls: bool = True`（`wss://` 证书校验开关，内网自签证书时可关）
  - `max_message_bytes: int = 1048576`（单帧上限，默认 1 MiB）
  - `outbound_mode: str = "envelope"`（默认发送格式：`"envelope"` 标准信封 / `"raw_text"` 纯文本）
- **`Envelope`（统一通信信封）**：
  - `protocol: str = "uul.ws/1.0"`
  - `msg_id: str`（UUID hex）
  - `correlation_id: str = ""`（关联原请求 `msg_id`，用于同步/异步回复匹配）
  - `type: str = "message"`（`hello | ping | pong | message | command | response | event | ack | raw`）
  - `topic: str = ""`（主题或指令名，如 `"system.status"`、`"pack.start"`、`"chat.text"`）
  - `source: str = "uul"`（发送方标识，如主机名或客户端 ID）
  - `payload: dict[str, Any] | str | list | Any`
  - `timestamp: str`（ISO-8601 本地带时区时间戳）
- **`ChannelSnapshot`（状态快照）**：
  - `channel_id`, `name`, `transport_type`, `url`, `state`, `reconnect_attempts`, `sent_count`, `received_count`, `connected_at`, `last_active_at`, `last_error`。
- **`SendResult`（发送回执）**：
  - `accepted: bool`, `channel_id: str`, `msg_id: str`, `error_code: str = ""`, `error_message: str = ""`。

### 4.3 服务层接口（`service.py` → `PluginContext.get_service("remote.transport")`）
一期向 `PluginContext` 注册 `"remote.transport"`（`owner_id="remote.bridge"`），为未来二期模块 B（`sdk/`）及其他插件提供稳定清晰的调用表面：
- `list_channels() -> list[dict[str, Any]]`：获取所有通道配置（脱敏后）与当前运行快照。
- `get_channel_status(channel_id: str) -> dict[str, Any] | None`：查询指定通道运行状态。
- `connect_channel(channel_id: str) -> bool` / `disconnect_channel(channel_id: str) -> bool`：启停指定长连接。
- `send_envelope(channel_id: str, envelope: Envelope | dict[str, Any]) -> SendResult`：向指定通道发送标准信封。
- `send_text(channel_id: str, text: str, *, topic: str = "text", as_envelope: bool | None = None) -> SendResult`：快捷发送纯文本或封装为信封发送。
- `broadcast(envelope: Envelope | dict[str, Any], *, only_connected: bool = True) -> list[SendResult]`：向所有已连接通道广播消息。
- `subscribe_inbound(handler: Callable[[str, Envelope], None], *, topic_prefix: str = "") -> str`：订阅入站消息（支持按 `topic` 前缀过滤，返回订阅 token，异常 Fail-Open 隔离）。
- `unsubscribe_inbound(token: str) -> None`：取消入站订阅。
- `subscribe_status(handler: Callable[[ChannelSnapshot], None]) -> str` / `unsubscribe_status(token: str) -> None`：订阅通道连接状态变化。

---

## 五、双向通信协议规范（Wire Protocol v1.0，供钉钉机器人对端开发参考）

为方便另一台电脑上的钉钉机器人服务端同步开发，确定如下简单、易调试且支持宽松兼容的 Wire Protocol：

### 5.1 建连与鉴权
- UUL 作为 WebSocket Client 主动连接配置的 URL（例如 `ws://<钉钉机器人电脑IP>:8765/ws`）。
- 若配置了 `auth_token`，建连握手 HTTP Header 自动附带 `Authorization: Bearer <auth_token>`，同时附带用户配置的自定义 Header（如 `X-UUL-Client: <主机名>`）。
- 建连成功后，若开启 `send_hello_on_connect`，UUL 自动发送一条 `hello` 握手包告知对端本机身份：
  ```json
  {
    "protocol": "uul.ws/1.0",
    "msg_id": "a1b2c3d4...",
    "correlation_id": "",
    "type": "hello",
    "topic": "uul.online",
    "source": "DESKTOP-BUILD-01",
    "payload": {
      "app": "UltraUnrealLauncher",
      "plugin_version": "1.0",
      "hostname": "DESKTOP-BUILD-01"
    },
    "timestamp": "2026-12-12T00:35:00+08:00"
  }
  ```

### 5.2 双向消息示例
- **UUL 主动发给钉钉机器人电脑（出站 `event` / `message`）**：
  ```json
  {
    "protocol": "uul.ws/1.0",
    "msg_id": "f9e8d7c6...",
    "correlation_id": "",
    "type": "event",
    "topic": "debug.ping",
    "source": "DESKTOP-BUILD-01",
    "payload": {
      "text": "来自 UUL 的测试消息"
    },
    "timestamp": "2026-12-12T00:36:10+08:00"
  }
  ```
- **钉钉机器人电脑发给 UUL（入站 `command` / `message`）**：
  ```json
  {
    "protocol": "uul.ws/1.0",
    "msg_id": "11223344...",
    "correlation_id": "",
    "type": "command",
    "topic": "dingtalk.message",
    "source": "dingtalk-bot-pc",
    "payload": {
      "sender": "张三",
      "text": "你好 UUL"
    },
    "timestamp": "2026-12-12T00:36:15+08:00"
  }
  ```
- **宽松兜底（非标准 JSON / 纯文本兼容）**：
  - 如果对端发来的不是标准信封 JSON，甚至是普通纯文本（如 `"hello from dingtalk"`），`codec.py` **不报错、不丢弃**，而是自动包装成 `Envelope(type="raw", topic="raw.text", payload={"text": raw_str})` 上报给 UI 与 `remote.transport` 订阅者；
  - 二进制帧（`bytes`）也记录元数据提示或按 UTF-8 安全解码兜底，并在消息流水表中标注。

### 5.3 钉钉机器人电脑端最小测试服务端示例（联调参考）
在钉钉机器人所在电脑上安装 `websockets` 后，可用以下最小服务端脚本直接与 UUL 一期插件完成双向收发联调：

```python
import asyncio, json
from websockets.asyncio.server import serve

async def handler(ws):
    print("UUL 已连接:", ws.remote_address, "Headers:", dict(ws.request.headers))
    await ws.send(json.dumps({
        "protocol": "uul.ws/1.0",
        "type": "message",
        "topic": "dingtalk.welcome",
        "source": "dingtalk-bot-pc",
        "payload": {"text": "钉钉机器人服务端已收到连接！"}
    }, ensure_ascii=False))
    async for msg in ws:
        print("收到 UUL 消息:", msg)
        await ws.send(json.dumps({
            "protocol": "uul.ws/1.0",
            "type": "ack",
            "topic": "echo",
            "source": "dingtalk-bot-pc",
            "payload": {"received": msg}
        }, ensure_ascii=False))

async def main():
    async with serve(handler, "0.0.0.0", 8765):
        await asyncio.Future()

asyncio.run(main())
```

---

## 六、界面设计、安全与可靠性考量

### 6.1 插件页面布局（`page.py`）
遵循 PyDracula 主题样式体系与现有插件视觉习惯，分为上、中、下三区：
1. **顶部概览与通道管理区**：
   - 工具栏：`新增通道…`、`编辑通道…`、`删除通道`、`连接`、`断开`、`全部连接`、`全部断开`。
   - **通道列表表格**（`QTableWidget` / `QTableView`，`QHeaderView.ResizeMode.Interactive`、`setStretchLastSection(False)`，刷新时保留用户已调整列宽）：
     - 列：`名称 | 类型 | 目标地址 | 状态 | 自动连接 | 重连次数 | 已发 / 已收 | 最近错误`
2. **双向调试发送区（联调测试台）**：
   - 选择目标通道（或“全部已连接通道广播”）、选择消息类型（`message` / `event` / `ping` / `纯文本原始帧`）、填写 `topic` 与发送内容（JSON 或普通文本），一键发送或发送 `Hello` 测试包。
3. **实时收发消息流水与报文详情区**：
   - **消息流水表格**（支持 `QHeaderView.Interactive`、内存最多保留最近 500 条防止长时间运行内存膨胀、提供“清空记录”与“按通道/方向筛选”）：
     - 列：`时间 | 方向（入站/出站） | 通道 | 类型 | Topic | 摘要`
   - 底部只读报文详情框：点击任意流水行查看完整格式化 JSON 报文。

### 6.2 安全、异常隔离与可靠性
1. **配置原子持久化与凭证脱敏**：
   - 通道配置保存在 `QStandardPaths.GenericDataLocation / UltraUnrealLauncher / remote_bridge.json`，采用临时文件写入 + `os.replace` 原子替换（参考 `auto_pack/config_store.py`）。
   - `auth_token` 与 `Authorization` 等敏感 Header 在界面表格、导出日志与右侧日志终端中自动掩码脱敏（如 `tok_****8f9a`），避免截屏或日志泄漏密钥。
2. **自动重连与心跳防假死**：
   - 基于 `websockets` 内置 `ping_interval` / `ping_timeout` 自动检测半开连接与网络闪断；
   - 断线后按指数退避 `min * 2^attempt`（上限 `max`，附带 `±20%` 随机抖动）自动重连；用户手动点「断开」则置停标志不再自动重连。
3. **静默容错，不弹窗打断本地打包**：
   - 远端未开机、网络波动或断线重连失败时，**绝不弹出模态错误框**打断 UUL 其他插件工作，仅更新通道状态列并向右侧日志终端输出带 `[远程通信]` 前缀的适度日志（相同重连错误避免每秒刷屏）。
4. **单帧大小与解码安全**：
   - 通过 `max_size=config.max_message_bytes` 限制单帧最大字节，防范异常超大报文撑爆内存；所有 JSON 解析错误均被捕获并降级为 `raw` 事件或记录警告。

---

## 七、分阶段实施步骤与验收标准

### 7.1 编码实施步骤（待用户确认本方案后执行）
1. **阶段 1：引入依赖与项目环境校验**
   - 更新 `requirements.txt`，加入 `websockets>=14.0,<16`；
   - 更新 `install_deps.bat` 第 102 行的导入校验列表，补充 `websockets`；
   - 使用 `.conda\python.exe -m pip install` 安装验证并确认 `websockets.speedups` 可正常加载。
2. **阶段 2：编写契约层 `contracts/` 与模块 A 通信层 `transport/`**
   - 实现 `contracts/models.py`、`contracts/interfaces.py`；
   - 实现 `transport/codec.py`、`transport/ws_client.py`、`transport/runtime.py`；
   - 编写纯异步回环单测 `tests/test_remote_bridge_transport.py`（**不依赖 PySide6 UI**，直接验证模块 A 独立性）。
3. **阶段 3：实现 Qt 桥接、配置存储与服务门面**
   - 实现 `config_store.py`、`qt_bridge.py`、`service.py`；
   - 实现 `__init__.py` 与 `README.md`（版本 `1.0`）。
4. **阶段 4：实现插件管理 UI 与双向调试台**
   - 实现 `channel_dialog.py` 与 `page.py`；
   - 确保所有表格列宽 `QHeaderView.Interactive`、主题切换响应与脱敏展示正常。
5. **阶段 5：集成测试、GUI 冒烟与全量回归**
   - 编写 `tests/test_remote_bridge_plugin.py`（插件扫描加载、`remote.transport` 服务注册/发送/订阅/卸载清理、UI 表格列宽模式与交互冒烟）；
   - 运行插件全部新增测试及 `tests/` 下全量原有测试，确认零回归。

### 7.2 验收标准
1. **架构解耦验收**：`plugins/remote_bridge/transport/` 下所有文件可脱离 PySide6 与 `launcher/` 独立导入并跑通真实 WebSocket 回环测试；`launcher/` 主程序未做任何硬编码改动。
2. **双向通信与重连验收**：
   - 使用真实本机 WebSocket 测试服务端（模拟钉钉机器人电脑），验证 UUL 成功带 Header/Token 建连、自动发 `hello` 握手、从 UUL 发送消息对端收到、从对端下发 JSON/纯文本消息 UUL 实时入站收到；
   - 模拟服务端中途重启断开，UUL 状态切为重连中并自动重连恢复收发，手动断开后不重连。
3. **服务抽象验收**：其他模块或测试脚本通过 `context.get_service("remote.transport")` 可完成发送、广播、订阅入站消息与状态查询；卸载/关闭插件时后台 `asyncio` 线程 cleanly 退出。
4. **界面与规范验收**：通道表与消息流水表均可鼠标拖动调整列宽并在刷新后保留宽度；配置重启后保留；全量单元测试与 GUI 冒烟测试全部通过。
