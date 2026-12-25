# UUL 开发规划：自动打包磁盘空间不足通知云天明 Bot

- **文档状态**：**规划完成，待用户审阅确认后方可执行编码**（当前未修改任何业务代码）
- **编制日期**：`2026-12-25`
- **关联事故场景**：
  - `2026-12-21T09:57:05+08:00` → `09:57:06+08:00`（`run_id=0d8445b050d74c108f84b5bae8da05e3`，项目 `WH_BYBinJiangYuan`，`pack_mode=publish`，步骤 0 前置检查 `disk_check` 失败；记录于 `%LOCALAPPDATA%\UltraUnrealLauncher\auto_pack_timing.jsonl`，因 v1.15 运行目录日志机制于当日落地，本地无对应子目录 `result.json`）
  - `2026-12-24T13:13:06+08:00` → `13:13:07+08:00`（`run_id=40b3684febc14154adc474597a6a0873`，项目 `WH_BYBinJiangYuan`，`pack_mode=publish`，`unattended=false` 即**本地手动触发**，步骤 0 前置检查失败；`logs/auto_pack/40b3684febc14154adc474597a6a0873/result.json` 记录原因：`"硬盘剩余空间不足：磁盘 E:\\（工程目录、打包输出目录）剩余 113.99 GB，低于最低要求 200 GB（还差 86.01 GB）。请清理磁盘空间或调整前置检查阈值后重试"`）
- **涉及插件及拟定版本**（仅在用户确认并完成编码准备提交推送时同步递增）：
  - `plugins/auto_pack/`（`auto.pack`）：`1.15` → **`1.16`**（`+0.1`，常规功能新增与信号缺陷修复）
  - `plugins/remote_sdk/`（`remote.sdk`）：`1.2` → **`1.3`**（`+0.1`，常规功能新增与原因透传修复）
  - `plugins/remote_bridge/`（`remote.bridge`）：`1.4`（**不改动，不升版本号**）
- **配套外部对接文档**：[HANDOFF_ERP_DISK_SPACE_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_DISK_SPACE_ALERT.md)（可直接交付云天明 Bot / ERP 侧团队）
- **协议基线**：[REMOTE_SDK_DEV_HANDOFF.md](file:///e:/UltraUnrealLauncher/docs/REMOTE_SDK_DEV_HANDOFF.md)（`uul.ws/1.0` / `pack.v1`）

---

## 1. 背景与现状根因分析

当打包机在**步骤 0：前置检查**因磁盘剩余空间低于阈值（默认 `200 GB`）失败时，本地日志已记录了完整中文原因与结构化盘符信息（见 [pre_check.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/pre_check.py#L221-L229)），但**云天明 Bot / ERP 群内收不到磁盘不足的具体原因或根本收不到通知**。根因分布在两条独立路径上：

| 场景 | 触发方式 | 有无 `task_id` | 现状问题 | 代码位置 |
| --- | --- | --- | --- | --- |
| **场景 A：远程派单失败/暂停** | 云天明 Bot / ERP 下发 `command / pack.start`（`unattended=true`） | 有 | `PackExecutor.finished` 丢弃了 `result["message"]`，只发出 `(status, label)`；`PackCommand.finish()` 写死了固定文案 `'任务失败或已取消，请检查打包机日志'` / `'请在打包机检查并继续任务'` | [executor.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/executor.py#L14)、[executor.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/executor.py#L65-L69)、[commands/pack.py](file:///e:/UltraUnrealLauncher/plugins/remote_sdk/commands/pack.py#L104-L115) |
| **场景 B：本地手动打包前置检查失败** | 操作员在 UUL 界面点击「开始打包 / 继续执行」（`unattended=false`） | 无 | `PackCommand.finish()` 在 `self.task is None` 时直接返回，本地任务没有任何面向 `remote.sdk` 的机台告警事件通道，ERP 与群内完全无感知 | [commands/pack.py](file:///e:/UltraUnrealLauncher/plugins/remote_sdk/commands/pack.py#L104-L106)、[orchestrator.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L487-L509) |

顺带排查出以下关联边界问题（一并纳入修复）：

1. [orchestrator.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L1152) 序列化 `steps` 时写入了 `state.reason`，但 `_set_step()` 实际写入的是 `state.message`（[models.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/models.py#L134-L147)），`state.reason` 始终为空字符串；权威失败原因在 `result["message"]` 与 `steps[step_id]["message"]`。
2. [orchestrator.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L1143-L1167) 输出的 `result` 未显式携带 `trigger`（`manual` / `remote` / `diagnostic`）与 `unattended` 字段，`PackExecutor` 仅靠 `self.controller._last_config` 间接推断不够稳妥。
3. [orchestrator.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L1270-L1285) 在暂停态调用 `cancel()` 时发出的字典缺少 `interrupted_step`；且 `unattended` 模式中途取消时若 `message` 非取消文案，可能不够清晰。
4. [service.py](file:///e:/UltraUnrealLauncher/plugins/remote_sdk/service.py#L64-L69) 中 `SDK.send()` 未检查 `transport.send_envelope()` 返回的 `SendResult.accepted`（见 [contracts/models.py](file:///e:/UltraUnrealLauncher/plugins/remote_bridge/contracts/models.py#L194-L199)），发送被拒（如未连接、出站队列满）时缺少本地告警日志。

### 现状 vs 目标数据流

```mermaid
flowchart LR
    subgraph AutoPack["auto_pack 插件"]
        PC["pre_check.py<br/>check_disk_space()"]
        OR["orchestrator.py<br/>_execute() / _finish()"]
        EX["executor.py<br/>PackExecutor"]
    end

    subgraph RemoteSDK["remote_sdk 插件"]
        PK["commands/pack.py<br/>PackCommand"]
        AL["machine_alert 上报模块<br/>(选路 / 冷却 / 降级)"]
        OB["event_outbox.py<br/>SQLite 事务"]
        SV["service.py<br/>SDK"]
    end

    subgraph Bridge["remote_bridge 插件 (不改动)"]
        TR["remote.transport<br/>figgo_erp_prod / figgo_erp_dev"]
    end

    PC --> OR
    OR -->|"completed(result 含 message / trigger / steps)"| EX
    EX -->|"场景 A: finished_detail(status, label, reason)"| PK
    PK -->|"pack.event failed/interrupted (含真实 reason)"| OB --> SV
    EX -->|"场景 B: machine_alert(payload)"| AL
    AL -->|"event / machine.alert (无需 ACK)"| SV
    SV -->|"send_envelope()"| TR
```

---

## 2. 设计原则与边界约束

1. **零跨插件硬导入**：`auto_pack` 与 `remote_sdk` 彼此禁止顶层或函数内 `import plugins.<other>`；跨插件通信严格通过 `PluginContext` 注册的 `auto_pack.executor` 与 `remote.transport` 服务以及 Qt 信号完成。
2. **最小改动范围**：不修改主程序、`launcher/`、`plugins/remote_bridge/`、`plugins/oss_publisher/`、`plugins/vcs_manager/`，不新增 UI 表格或菜单入口（不触及 `QHeaderView.Interactive` 列宽规范）。
3. **可选依赖安全降级**：
   - `remote.sdk` 缺失、禁用或加载失败时，`auto_pack` 正常发出 Qt 信号但无监听者，本地打包完全不受影响。
   - `remote.bridge` 缺失、禁用或未连接受管通道时，`remote_sdk` 静默跳过上报并记本地日志，**绝不阻塞或打断本地打包流程**。
   - `auto.pack` 缺失或未就绪时，`remote_sdk` 不绑定相关信号，不报错。
4. **不重复告警、诊断不打扰**：
   - 远程派单任务（`unattended=true` / `trigger="remote"`）走场景 A 的 `pack.event`（`failed.reason`），**不得再触发**场景 B 的 `machine.alert`。
   - 仅预检诊断（`diagnostic=true` / `trigger="diagnostic"`）默认**不触发** `machine.alert`，防止排查调试期间误报群消息。
5. **信息脱敏与安全**：
   - 透传 `reason` 与 `summary` 统一剥离 URL、密钥/Token/密码、命令行参数、堆栈及换行符，并限制最大长度（建议 `<= 240` 字符）。
   - `disk_path` 默认仅传递规范化盘符/挂载点（如 `E:\`）及目录角色标签（如 `工程目录、打包输出目录`），不主动泄露本机用户名目录或完整绝对路径（若后续运维确需更细路径，可通过显式配置开关控制）。
   - `machine.alert` 的 `payload.machine_id` 取自本机持久化 `Outbox.machine`，与握手 `hello.payload.machine_id` 保持一致。

---

## 3. 总体技术方案

### 3.1 场景 A：远程派单真实 `reason` 透传（`pack.v1` 兼容）

1. **信号兼容设计**（`plugins/auto_pack/executor.py`）：
   - 保留现有 `finished = Signal(str, str)` 签名不变，兼容潜在旧消费方与历史测试。
   - 新增 `finished_detail = Signal(str, str, str)`，参数为 `(status, label, reason)`。
   - `_finished(self, result)` 中从 `result.get("message")`（回退至 `steps[interrupted_step]["message"]`）提取真实原因，调用脱敏与截断函数生成简短中文 `reason`（`<= 240` 字符，成功时为空字符串），同时发射 `finished` 和 `finished_detail`。
   - 对 `reason` 保留盘符（如 `E:\`）、目录角色、剩余 GB、阈值 GB、缺少 GB 及常见错误摘要；无有效原因时按状态回退默认中文提示（`'任务失败或已取消，请检查打包机日志'` / `'请在打包机检查并继续任务'`）。
2. **远程命令适配**（`plugins/remote_sdk/commands/pack.py`）：
   - `PackCommand.__init__` 优先绑定 `executor.finished_detail`（通过 `hasattr(executor, 'finished_detail')` 判定，避免单测/旧 stub 缺失新信号时报错）；仅当 `finished_detail` 不存在时回退绑定 `executor.finished`（`reason=""`）。**同一实例只绑定其中之一，避免单次结束触发两次 `finish()`。**
   - `PackCommand.finish(status, label, reason='')` 对传入 `reason` 做**防御性二次脱敏**（仅依赖标准库 `re`，不导入 `auto_pack`）：
     - `status == 'paused'`：`event='interrupted'`, `step=label`, `reason=clean_reason or '请在打包机检查并继续任务'`。
     - `status == 'failed'`（或非 `'success'`）：`event='failed'`, `step=label`, `reason=clean_reason or '任务失败或已取消，请检查打包机日志'`。
     - `status == 'success'`：`event='completed'`, `elapsed_sec=...`（保持不变）。
   - 该方案**不修改 `pack.v1` 信封、序号、SQLite 表结构与 ACK 状态机**；`Outbox` 的持久化、断线补报与重启恢复自动携带真实 `reason`。
3. **关联边界修复**（`plugins/auto_pack/orchestrator.py`）：
   - `_finish()` 在返回字典中显式增加 `trigger`（`'diagnostic'` / `'remote'` / `'manual'`）与 `unattended`（`bool`），不改变原有字段语义。
   - `_completed()` 中若 `self.cancel_event.is_set() and self._last_config.unattended`，确保 `status='failed'` 且当原 `message` 为空或非取消语义时归一化为取消说明（例如 `'任务已取消'` 或 `f'任务已取消（原状态：{orig}）'`）。
   - `cancel()` 在暂停态取消时补充 `interrupted_step`（若 `self.pipeline` 可用则取对应暂停步骤，否则 `None`）及 `unattended` / `trigger`。

### 3.2 场景 B：本地手动打包磁盘空间不足主动告警

1. **告警事件提取**（`plugins/auto_pack/executor.py`）：
   - 新增 `machine_alert = Signal(dict)`。
   - 在 `_finished(self, result)` 中，仅当同时满足以下条件时构建并 emit 告警字典：
     - `not result.get("ok")` 且 `result.get("status") == "failed"`；
     - `result.get("trigger") == "manual"`（等价于 `not unattended and not diagnostic`；若缺少 `trigger` 字段则不误发，避免兼容旧测试时误触发）；
     - `result.get("interrupted_step") == int(StepId.PRE_CHECK)`；
     - `steps[0]["result"]["failed_checks"]`（或 `checks`）中存在 `check_id == "disk_space"` 且 `ok is False`。
   - 依据失败磁盘明细判定 `alert_type`：
     - 存在任意磁盘 `free_bytes < required_bytes`（数值不足）：`alert_type = "disk_space_low"`；
     - 仅存在 `error`（如 `OSError` 无法读取磁盘空间或未配置有效工程目录）：`alert_type = "disk_probe_error"`。
   - 构造结构化字典（不含本机 `machine_id` / `hostname`，由 `remote_sdk` 统一注入）：`schema_version`、`alert_type`、`severity`、`trigger`、`run_id`、`project_name`、`preset_name`、`preset_id`、`pack_mode`、`step`、`step_id`、`min_free_gb`、`disks`（仅保留失败盘，且 `disk_path` 按脱敏策略输出）、`summary`、`occurred_at`。
   - **重要**：不直接修改 `pre_check.py` 核心判定逻辑与返回结构，仅复用现有 `check_disk_space()` 产出的 `disks` 列表；若缺 `shortage_gb`，在 `executor.py` 按 `round(max(0.0, required_gb - free_gb), 2)` 计算即可（避免无谓扩大改动面）。

2. **受管通道选路、冷却防刷屏与降级**（`plugins/remote_sdk/`）：
   - 在 `remote_sdk` 中新增独立小模块（建议 `plugins/remote_sdk/alerts.py`），职责单一：
     - 接收 `machine_alert` 字典；
     - **防双发门禁**：若 `trigger != "manual"` 或当前 `self.pack` 正在持有远程任务（`self.pack.task is not None`），直接忽略；
     - **通道选择策略**（基于 `self.online` 与 `self.transport.is_managed_channel(ch)`）：
       - 拟定默认策略 `prefer_prod`：若 `figgo_erp_prod` 在线且受管，仅发 `figgo_erp_prod`；否则若 `figgo_erp_dev` 在线且受管，发 `figgo_erp_dev`（避免双环境同时在线时向同一群重复播报）；
       - 预留策略参数（`prefer_prod` / `all_connected` / `prod_only` / `dev_only`），待与 ERP 侧确认群拓扑后锁定默认值。
     - **内存冷却去重**：按 `(channel_id, alert_type, project_key, sorted_drives)` 记录上次发送的 `time.monotonic()`，默认冷却期 `300 秒`（5 分钟）；冷却期内跳过发送并输出日志（不影响本地 UI 弹窗/状态栏提示）。
     - **信封组装与发送**：
       - `type="event"`, `topic="machine.alert"`, `source="uul"`, `correlation_id=""`, `msg_id=uuid4().hex`, `protocol="uul.ws/1.0"`；
       - 注入 `machine_id=self.outbox.machine`、`hostname=socket.gethostname()`、`dedup_key`、`occurred_at`；
       - 调用 `self.transport.send_envelope(channel, envelope)` 并**检查返回的 `SendResult`**（当返回值存在 `accepted` 属性且为 `False` 时记录警告日志并**不写入冷却时间**，以便下次真实重试可正常发送；异常 `(RuntimeError, TimeoutError)` 同理捕获并记日志，绝不抛出至 Qt 槽之外）。
     - **未连接/断线降级**：当前无可用受管通道时记录本地信息日志，**一期不做持久化离线补报**（磁盘告警属于实时运维事件，避免数小时或次日磁盘已清理后重连补报产生误报）；`occurred_at` 字段随信封发送，便于 ERP 丢弃过期告警。
   - **ACK 约定**：一期明确**无需 ACK**（与 `event / pack.status` 保持一致），不进入 `event_outbox.py` 的串行确认队列，不触碰 `tasks` 表与 ERP 任务锁。
   - 完整信封格式、字段表与群播报模板见配套文档 [HANDOFF_ERP_DISK_SPACE_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_DISK_SPACE_ALERT.md)。

---

## 4. 任务层级拆分与执行计划

> 严格遵循项目规划规范，按顶层阶段 `A1`～`A5` 及子任务 `A1-1`、`A1-2` 拆分。**当前所有任务均处于“待用户确认”状态。**

### A1：跨团队契约确认与接口冻结

- **A1-1：与 ERP / 云天明 Bot 团队确认对接契约**
  - **依据**：将 [HANDOFF_ERP_DISK_SPACE_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_DISK_SPACE_ALERT.md) 交由云天明 Bot / ERP 团队评审。
  - **确认点**：`pack.event.failed.reason` 是否原样展示且放行反斜杠 `\`/中文标点/小数 GB、双通道选路策略（`prefer_prod` 或 `all_connected`）、`disk_path` 脱敏粒度、冷却窗口 `300s`、是否接收 `disk_probe_error`。
  - **验收标准**：上述 5 项形成明确结论；若仅调整配置参数不阻塞 `A2`/`A3` 架构实现。

- **A1-2：冻结 UUL 跨插件服务信号契约与脱敏规范**
  - **范围**：无业务代码改动（确定 `PackExecutor.finished_detail(str, str, str)` 与 `PackExecutor.machine_alert(dict)` 信号签名、字段集合、脱敏规则及长度上限 `240` 字符）。
  - **验收标准**：确认 `auto_pack` 与 `remote_sdk` 之间零硬导入，所有字段均采用基础 Python 类型（`str`/`int`/`float`/`bool`/`list`/`dict`）。

### A2：`auto_pack` 插件改动（`auto.pack` 1.15 → 1.16）

- **A2-1：补充运行触发来源与取消边界归一化**
  - **文件**：`plugins/auto_pack/orchestrator.py`
  - **改动点**：
    - `_finish()` 返回的 `payload` 增加 `"trigger"`（`'diagnostic'` / `'remote'` / `'manual'`）与 `"unattended"`（`bool`），保持现有字段不变。
    - `_completed()` 在 `self.cancel_event.is_set() and self._last_config.unattended` 分支归一化取消提示文案，避免误报其他步骤提示。
    - `cancel()` 暂停态取消路径补齐 `interrupted_step`、`trigger`、`unattended`。
  - **依赖**：`A1-2`。
  - **验收标准**：手工打包、远程派单、预检诊断三条路径 `completed` 信号中的 `trigger` 值准确唯一；不改变任何既有流水线决策逻辑。

- **A2-2：封装脱敏摘要函数并扩展 `PackExecutor` 信号**
  - **文件**：`plugins/auto_pack/executor.py`
  - **改动点**：
    - 复用 `diagnostics.redact()` 并补充换行折叠与 `240` 字符截断（保留盘符 `E:\`、目录角色、剩余 GB、阈值 GB、还差 GB）。
    - 新增 `finished_detail = Signal(str, str, str)` 与 `machine_alert = Signal(dict)`，保留原有 `finished = Signal(str, str)` 兼容。
    - `_finished(result)` 中解析 `reason`（优先 `result["message"]`，回退 `steps[interrupted_step]["message"]`），同步发射 `finished` 和 `finished_detail`。
    - 新增纯函数 `_build_disk_alert_payload(result)`：仅在 `trigger == "manual"`、`status == "failed"`、`interrupted_step == StepId.PRE_CHECK` 且存在失败 `disk_space` 检查项时生成结构化告警字典（支持 `disk_space_low` 与 `disk_probe_error`），发射 `machine_alert`。
  - **依赖**：`A2-1`。
  - **验收标准**：
    - 远程派单步骤 0 失败时，`finished_detail` 携带真实磁盘不足中文摘要，且**不发射** `machine_alert`；
    - 本地手动步骤 0 磁盘不足失败时，发射合法 `machine_alert`；
    - 诊断模式与成功/非磁盘失败路径**不发射** `machine_alert`；
    - 含 URL/Token/多行堆栈的异常文本被脱敏且截断至 `<= 240` 字符。

- **A2-3：复核 `pre_check.py` 输出稳定性**
  - **文件**：`plugins/auto_pack/pre_check.py`（预期**只读确认，不改动**；仅在 `A2-2` 发现字段缺失如 `shortage_gb` 不便推导时做最小补丁）。
  - **验收标准**：确认 `check_disk_space()` 对多盘不足、单盘不足、`OSError` 读取失败、未配置工程目录四类场景均可被 `_build_disk_alert_payload()` 正确解析，不破坏现有测试。

### A3：`remote_sdk` 插件改动（`remote.sdk` 1.2 → 1.3）

- **A3-1：远程派单 `failed` / `interrupted` 真实 `reason` 透传**
  - **文件**：`plugins/remote_sdk/commands/pack.py`
  - **改动点**：
    - 新增纯标准库脱敏函数 `sanitize_reason(text, max_len=240)`（剥离 URL、凭据/Token 键对、折叠空白/换行、截断；不导入 `auto_pack`）。
    - `__init__` 优先连接 `executor.finished_detail`，仅当属性不存在时回退连接 `executor.finished`（避免双连双发）；`close()` 中按实际 `self.bindings` 完整断开。
    - `finish(status, label, reason='')` 对 `interrupted` 和 `failed` 使用 `sanitize_reason(reason)`，为空时回退现有默认文案。
  - **依赖**：`A1-2`、`A2-2`。
  - **验收标准**：远程派单任意步骤失败或暂停时，`pack.event` 的 `reason` 准确反映真实原因并保持 `pack.v1` 既有序号、ACK 与断线补报机制不变。

- **A3-2：新增本地机台告警上报模块**
  - **文件**：`plugins/remote_sdk/alerts.py`（新增）
  - **改动点**：
    - 实现 `MachineAlertReporter`：
      - 校验 `trigger == "manual"` 且受管 `alert_type` 合法；
      - 基于 `policy`（默认 `prefer_prod`，支持 `all_connected` / `prod_only` / `dev_only`）筛选在线且 `is_managed_channel(ch)` 为真的通道；
      - 按 `(channel_id, alert_type, project_key, sorted_drives)` 维护内存冷却字典（默认 `cooldown_sec=300`，支持单测注入时钟）；
      - 组装 `uul.ws/1.0` `event / machine.alert` 信封（`source="uul"`, `correlation_id=""`, `msg_id=uuid4().hex`），注入 `machine_id`、`hostname`、`dedup_key`；
      - 调用发送回调并校验 `SendResult.accepted`：发送被拒或异常时记录本地警告日志且**不写入冷却时间**；无在线受管通道时记录本地日志并静默降级。
  - **依赖**：`A1-2`。
  - **验收标准**：零跨插件硬导入、零 Qt UI 操作、无在线通道或发送失败时不抛异常不阻塞。

- **A3-3：在 `SDK` 服务中接入 `machine_alert` 与改进发送回执日志**
  - **文件**：`plugins/remote_sdk/service.py`
  - **改动点**：
    - `SDK.__init__` 实例化 `MachineAlertReporter`，当 `executor` 存在且具有 `machine_alert` 信号时连接 `self.on_machine_alert`；
    - `on_machine_alert(alert)` 先检查 `not self.closed` 且 `not (self.pack and self.pack.task)`（双防重门禁），再交由 `reporter.emit(...)` 发送；
    - 新增 `send_with_result(channel, message)`（保留原 `send()` 兼容 `outbox.flush` / `pack.status`），在 `machine_alert` 发送时检测 `SendResult.accepted` 与 `(RuntimeError, TimeoutError)`；
    - `SDK.close()` 中断开 `machine_alert` 信号连接。
    - 确认 `SDK` 不往 `remote_bridge` 的 Hello 字段注入任何非约定变更（保持 `machine_id`、`pack_version=1`、`busy`）。
  - **依赖**：`A3-1`、`A3-2`。
  - **验收标准**：插件启停/卸载无信号泄漏；`executor` 为 `None` 或缺少 `machine_alert` 时初始化不报错。

### A4：自动化测试与回归验证

- **A4-1：更新与新增单元测试**
  - **文件**：`tests/test_remote_sdk.py`（及视需要新增针对 `auto_pack` 告警构造的用例至 `tests/test_auto_pack_plugin.py` 或独立 `tests/test_autopack_disk_alert.py`）
  - **覆盖清单**：
    1. 既有 `test_remote_sdk.py` 适配 `finished_detail` 信号，并新增 mock 仅具 `finished(str, str)` 的回退兼容测试；
    2. 场景 A：远程派单步骤 0 磁盘不足失败 → `pack.event` `failed.reason` 含盘符 `E:\`、剩余 GB、阈值 GB、还差 GB；
    3. 场景 A：远程派单步骤暂停 → `pack.event` `interrupted.reason` 含真实暂停原因；
    4. 场景 A：含 URL / Token / 多行异常堆栈的 `reason` 被脱敏并截断至 `<= 240` 字符；
    5. 场景 A：远程派单磁盘不足失败时，**不发送** `machine.alert`（不双发）；
    6. 场景 B：本地手动步骤 0 单盘/多盘磁盘不足失败 → 发送 `event / machine.alert`（`alert_type="disk_space_low"`、`trigger="manual"`、`correlation_id=""`、`disks` 与 `machine_id` / `hostname` 字段完整）；
    7. 场景 B：本地手动 `OSError` 读取磁盘失败 → `alert_type="disk_probe_error"`；
    8. 场景 B：`diagnostic=True`（预检诊断）→ 不发送 `machine.alert`；
    9. 场景 B：双通道同时连接（`figgo_erp_prod` + `figgo_erp_dev`）时 `prefer_prod` 只发 `prod`；仅 `dev` 在线时发 `dev`；`all_connected` 策略发双路；
    10. 场景 B：未连接受管通道、`is_managed_channel=False`、`SendResult(accepted=False)`、`send_envelope` 抛 `RuntimeError`/`TimeoutError` 时均静默降级、不报错、不写冷却；
    11. 场景 B：冷却期内重复触发同项目同盘符告警被抑制，超过冷却期或换盘符/换项目后恢复上报；
    12. 插件解耦：`remote.sdk` 缺失或 `remote.bridge` 缺失时 `auto.pack` 本地打包与页面切换正常；`auto_pack` 与 `remote_sdk` 代码静态检查无跨插件 `import`。
  - **依赖**：`A2`、`A3`。

- **A4-2：使用 `.conda` 环境执行测试与插件验证**
  - 运行 `test_remote_sdk.py`、`test_remote_bridge_plugin.py`、`test_remote_bridge_transport.py`、`test_auto_pack_plugin.py`、`test_auto_pack_diagnostics.py`、`test_plugins.py`、`test_plugin_versions.py`。
  - **验收标准**：全部新增及关联既有测试通过（如存在历史无关 UI 失败项须单独注明）。

### A5：插件版本更新、文档回填与联调验收

- **A5-1：同步插件版本号与 README**
  - `plugins/auto_pack/__init__.py` & `plugins/auto_pack/README.md`：`1.15` → `1.16`
  - `plugins/remote_sdk/__init__.py` & `plugins/remote_sdk/README.md`：`1.2` → `1.3`
  - `plugins/remote_bridge/` 保持 `1.4` 不变。
  - **时机**：仅在准备提交并推送至远端前执行一次。

- **A5-2：更新开发交接记录**
  - 在 [REMOTE_SDK_DEV_HANDOFF.md](file:///e:/UltraUnrealLauncher/docs/REMOTE_SDK_DEV_HANDOFF.md) 追加本轮交付摘要（实际修改文件、版本号、测试结果与联调状态）。

- **A5-3：协同 ERP DEV 环境联调**
  - 联调前重启 UUL，连接 `figgo_erp_dev`（验证期建议将告警路由切换至 `dev_only` 或仅连 `figgo_erp_dev`），临时将某测试配置前置检查阈值调高至大于磁盘剩余空间，分别验证：
    1. 远程派单触发步骤 0 失败 → 群内正确展示磁盘不足中文摘要；
    2. 本地手动点击打包触发步骤 0 失败 → 群内收到 `machine.alert` 播报且未产生/释放 ERP 打包任务锁；
    3. 连续点击 2 次 → 冷却窗口内不刷屏；
    4. 断开通道后手动打包失败 → UUL 正常提示失败且无异常弹窗。
  - **验收标准**：对照 [HANDOFF_ERP_DISK_SPACE_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_DISK_SPACE_ALERT.md) 第 5 节验收清单逐项打勾。

---

## 5. 预计改动文件清单

| 文件路径 | 操作类型 | 所属任务 | 说明 |
| --- | --- | --- | --- |
| `plugins/auto_pack/orchestrator.py` | 修改 | A2-1 | `completed` 载荷补 `trigger` / `unattended`，归一化取消文案与暂停态取消字段 |
| `plugins/auto_pack/executor.py` | 修改 | A2-2 | 新增 `finished_detail`、`machine_alert` 信号及原因脱敏、磁盘告警载荷构造 |
| `plugins/auto_pack/__init__.py` | 修改 | A5-1 | `PluginInfo.version`: `1.15` → `1.16` |
| `plugins/auto_pack/README.md` | 修改 | A5-1 | 同步版本 `1.16` 与更新日志 |
| `plugins/remote_sdk/commands/pack.py` | 修改 | A3-1 | 接入 `finished_detail`（含回退），二次脱敏后透传真实 `reason` |
| `plugins/remote_sdk/alerts.py` | 新增 | A3-2 | `MachineAlertReporter`（选路、冷却去重、信封封装、`SendResult` 降级） |
| `plugins/remote_sdk/service.py` | 修改 | A3-3 | 绑定 `machine_alert`、双防重门禁、`close()` 断连、发送回执日志 |
| `plugins/remote_sdk/__init__.py` | 修改 | A5-1 | `PluginInfo.version`: `1.2` → `1.3` |
| `plugins/remote_sdk/README.md` | 修改 | A5-1 | 同步版本 `1.3` 与更新日志 |
| `tests/test_remote_sdk.py`（及/或新增单测文件） | 修改/新增 | A4-1 | 场景 A/B、脱敏、降级、防刷屏与兼容性测试 |
| `docs/REMOTE_SDK_DEV_HANDOFF.md` | 修改 | A5-2 | 交付完成后的变更记录与验证结论 |
| `plugins/remote_bridge/*`、`launcher/*`、`plugins/oss_publisher/*`、`plugins/vcs_manager/*` | **不改动** | — | 现有受管通道与 `SendResult` 已满足需求 |

---

## 6. 跨插件耦合与规范检查清单

- [ ] `plugins/auto_pack/` 内零 `import plugins.remote_sdk` / `import plugins.remote_bridge`。
- [ ] `plugins/remote_sdk/` 内零 `import plugins.auto_pack` / `import plugins.remote_bridge`（脱敏函数使用纯标准库独立实现）。
- [ ] 所有跨插件能力仅通过 `PluginContext.get_service("auto_pack.executor")` 与 `PluginContext.get_service("remote.transport")` 访问。
- [ ] 不修改主程序与 `launcher/`，不新增菜单扩展点或 UI 表格。
- [ ] 插件卸载（`SDK.close()`）完整断开 `finished_detail` / `finished` 与 `machine_alert` 信号。
- [ ] 未连接受管通道或可选依赖缺失时，本地打包零报错、零阻塞。
- [ ] 所有 Python 命令与测试均使用项目 `.conda` 环境运行。

---

## 7. 待用户审阅确认的决策点

请在审阅后确认以下默认设计是否符合预期（如无异议可直接回复“确认执行”）：

1. **双通道同时连接时的告警路由策略**：默认 **`prefer_prod`**（优先 `figgo_erp_prod`，仅 `prod` 未连接时发 `figgo_erp_dev`），避免同一台打包机同时连接两环境时向同一钉钉群发两条重复告警。若 DEV 与 PROD 对应不同群且希望同时推送，请指示改为 `all_connected`。
2. **`disk_path` 脱敏粒度**：默认传规范化盘符/挂载点（如 `E:\`）+ 目录角色标签（`["工程目录", "打包输出目录"]`），不默认上传本机完整绝对路径（避免泄露用户名目录）。是否接受？
3. **客户端冷却去重窗口**：默认内存冷却 **`300 秒`（5 分钟）**，按 `(channel_id, alert_type, project_key, sorted_drives)` 节流；是否需要调整为其他时长或落盘配置项？
4. **告警类型范围**：一期建议同时覆盖 **`disk_space_low`**（磁盘剩余空间低于阈值）与 **`disk_probe_error`**（步骤 0 读取磁盘空间发生 `OSError` 或未配置工程目录）。是否保留两者？

---

## 8. 确认声明

> **当前状态**：本阶段仅产出了 2 份设计与对接文档（本文与 [HANDOFF_ERP_DISK_SPACE_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_DISK_SPACE_ALERT.md)），**尚未修改任何业务代码或测试代码**。  
> **执行前提**：请用户审阅本文及第 7 节决策点；**仅在用户明确确认执行后**，才可按 `A1` → `A5` 顺序开始编码与验证。
