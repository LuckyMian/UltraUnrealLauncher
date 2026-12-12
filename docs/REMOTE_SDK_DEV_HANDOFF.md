# UUL 自动化 SDK 开发交接：云天明自动打包

2026-12-12｜协作通知：开发中，请暂避 plugins/remote_sdk、plugins/auto_pack 和对应测试。取消逐仓库配置，自动打包预设增加测试/正式发布，ERP 仍传 svn_url 和 publish_online。通过已有服务调用，不改 OSS、菜单或 ERP。请 ERP 端确保下发仓库可信。

2026-12-12｜阶段：客户端首版实现与模拟验证完成，释放开发占用。已通知 ERP DEV 机器人开发线程。尚未进行真实群、工程或在线发布联调。

## 本轮交付

- `remote.sdk` 1.0：`__init__.py` 提供逐仓库授权与单实例锁，`service.py` 负责订阅和路由，`commands/pack.py` 处理命令和步骤事件，`event_outbox.py` 统一维护 SQLite 身份、任务与待确认事件。
- `remote.bridge` 1.2：入口、页面、服务、契约模型与接口、运行时及 WebSocket 通道增加受管会话标记和 Hello 扩展。`auto.pack` 1.11：入口、`executor.py`、模型、编排器和页面提供 `auto_pack.executor`、工作副本保护、暂停恢复与目标核验。三个插件均已同步 README。未改 OSS、VCS、主程序或 ERP。
- 验证：`tests/test_remote_sdk.py` 新增模拟测试，`tests/test_plugins.py` 更新实际导航顺序。最后一轮通信及 SDK 12 项、自动打包 45 项、导航及版本 6 项通过。此前 offscreen 全量 300 项中 294 项通过；独立复核通过 4 项，仍有 `test_log_panel` 默认可见性及 `test_window_layout` 折叠宽度 2 项未通过。
- 联调前：重启 UUL，在自动化 SDK 页面授权受控工程的完整 SVN 地址并重连 ERP DEV。先验证测试包。正式包真实发布须另获授权。`invalid` 回报会保留并停止重试，需人工排查。

协议基线：Figgo-ERP-DevSrc 仓库 `docs/UUL_AUTO_PACK_HANDOFF.md`（`pack.v1`）。以下保留原设计与验收约定，实际文件分工以上述交付记录为准。

## 工作区分工与预计改动

ERP 负责群菜单、机器和项目选择、SVN 绑定检查、确认派工及群通知。UUL 负责执行与回报。并行开发者请在调整首条 Hello、打包互斥和计时信号前同步接口变更。

| 路径 | 职责与边界 |
| --- | --- |
| `plugins/remote_sdk/`（新增，拟定 `remote.sdk` 1.0） | `__init__.py` 和 `service.py` 管理生命周期与订阅；`dispatcher.py` 路由命令；`machine.py`、`task_store.py`、`event_outbox.py` 负责本机身份、去重和可靠回报。`commands/pack/` 独立实现打包校验、执行适配和事件转换。后续命令按目录扩展。 |
| `plugins/remote_bridge/`（基线 1.1） | 预计涉及 `service.py`、`contracts/interfaces.py`、`transport/runtime.py`、`transport/ws_client.py`。仅扩展通用 Hello 字段注入和发送完成通知，不解析打包命令或 ACK。保留 Hello 测试和 `dingtalk.message`。 |
| `plugins/auto_pack/` | 预计涉及 `__init__.py`、`page.py`、`orchestrator.py` 及新增服务适配层。抽取本地和远程共用的启动入口、互斥检查、状态和计时通知。 |
| `tests/` | 模拟传输、模拟发布、插件生命周期和并发测试。 |

复用 `vcs.checker`、`vcs.profiles` 和 `oss.publisher`。不计划修改 `vcs_manager`、`oss_publisher`、主程序、`launcher/` 或 ERP。每轮修改代码前须先更新阶段与文件范围、提交推送本文并通知协作者；完成后回填实际文件、版本及验证结果。

## 服务契约

- SDK 通过 `PluginContext.get_service` 获取现有 `remote.transport`，使用 `subscribe_inbound`、`subscribe_status`、`send_envelope`。卸载时解除订阅和 Hello 扩展。禁止跨插件硬导入，不新增菜单入口，不从网络线程操作 Qt 控件。
- 拟由 `auto_pack` 注册 `auto_pack.executor`（暂定名），提供可用性快照、原子尝试启动和生命周期订阅。执行器拥有唯一打包锁，SDK 的快照不能代替加锁。远程进度按任务关联，本地任务只影响忙碌状态。
- SDK 禁用时通信照常；通信禁用时本地打包照常。依赖未就绪时不宣告打包能力。实现前确认插件加载顺序、受信连接标记、SVN 允许来源的配置位置。信任无法确认时拒绝执行。

## 从上线到完成

1. 每个安装实例持久化随机 `UUID4.hex` 作为 `machine_id`，不随预设导出。连接或重连时，首条 `uul.ws/1.0` 的 `hello / uul.online` 保留原字段和实际通信插件版本；受信通道能力就绪时附加机器 ID、整数 `pack_version=1` 和布尔 `busy`。开始、暂停、恢复、结束时发 `event / pack.status`，暂停仍忙，不等 ACK。
2. 只接受「连接 ERP DEV」建立的受信 `figgo_erp_dev` 会话中的 `command / pack.start`，来源 `erp-dev`。同名通道、聊天或调试回显不能授权。不开新端口，不直连钉钉或 ERP 数据库。
3. 校验 `msg_id == payload.task_id`，按完整 ID 持久化去重。重复任务只补发已有回报，不重新执行。新任务在产生副作用前落盘。忙碌立即拒绝，不排队，不释放其他任务的锁。
4. `project_id` 是字符串，`project_name` 仅展示。校验 `svn_url` 对应本机允许的仓库，拒绝内嵌凭据及任意命令。`publish_online` 限 JSON 布尔值：测试包仅本地，正式包要求本地和多吉云均成功。只覆盖本次存储目标，不改编译模式和持久预设。
5. 复用自动创建配置、Checkout、预检、编译、Cook 和发布流程，不静默清理本地修改。结束时记录唯一终态并另报实际忙碌状态。`busy=false` 不能代替终态释放 ERP 任务锁。

## 事件与恢复

统一发送 `event / pack.event`，`source=uul`，`correlation_id` 为任务 ID。每条事件有独立 `msg_id`，载荷包含 `task_id`、从 1 连续递增的 `seq` 和 `event`。时长为 0 至 31536000 的整数秒。`step`、`reason` 用简短中文，不含命令行、密钥或堆栈。

| 事件 | 触发条件与字段 |
| --- | --- |
| `estimate` | 接受后立即给出预计总耗时 `total_sec`。60 秒无首报是提醒，不是取消。 |
| `editor_done`、`runtime_done`、`cook_start`、`cook_done` | 对应真实成功或开始信号，各一次。跳过的步骤不报。 |
| `interrupted` | 每次可恢复中断报告 `step`、`reason`，保持占用。若首报即中断，恢复后用 `revised` 补预计总耗时。 |
| `delay` | 严重超预算报告 `step`、`delay_sec`，同一超时区间一次。优先沿用已有算法；无规则时建议超出 `max(300 秒, 步骤预算 × 30%)`。 |
| `revised` | 每次实际修正总耗时上报新 `total_sec`，不按倒计时发送，不与延迟合并。 |
| `rejected`、`failed`、`completed` | 分别为未启动拒绝（`reason`）、不可恢复失败或取消（`step`、`reason`）、全部目标成功（`elapsed_sec`）。三者互斥。 |

首报仅限 `estimate`、`rejected`、`interrupted` 或 `failed`。事件先落盘再发，同一任务串行等待 `response / pack.ack`。核对响应关联 ID 与事件 `msg_id` 及序号。

- `ok`、`duplicate`：确认当前事件，发送下一条，保留任务去重记录。
- `out_of_order`：检查缺口和终态，从最早未确认项恢复。`invalid`：停止盲重试，修复原序号。`unknown`：核查机器、任务及 Hello，不重新开工。
- 超时或断线保留原事件标识和序号，本地继续打包。重连完成 Hello 后按序补报。进程重启先恢复关联，已有终态只补报；无法继续的未终结任务补 `failed`，不自动重建或再次发布。

## 验收顺序

1. 使用项目 `.conda` 环境验证加载、禁用、页面切换、订阅清理和原通信功能。模拟依赖缺失、伪造通道、非法仓库、重复派工、本地争锁及暂停占用。
2. 模拟两种存储模式和上传失败；注入一次暂停、一次严重超时、两次预测修正，覆盖 ACK 丢失、乱序、断线重连和进程重启。核对不重复构建或发布、终态后可接新任务。
3. DEV 受控项目联调：未绑定 SVN 不派工；测试包核对群内事件顺序和耗时，无私聊、无上传。正式模式先模拟多吉云，真实在线发布须另获明确授权。
4. 实现提交前同步各改动插件的 `PluginInfo.version`、`README.md` 和更新日志。本次仅交接文档，不升插件版本。
