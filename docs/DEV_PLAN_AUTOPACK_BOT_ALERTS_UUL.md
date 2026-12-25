# UUL 开发规划：自动打包双端提醒与主动告警统一改造

- **文档状态**：**规划完成，待用户审阅确认后方可执行编码**（当前未修改任何业务代码或测试代码）
- **编制日期**：`2026-12-25`
- **文档职责**：集中收敛 **UUL 侧所有面向云天明 Bot / ERP 的提醒与主动告警改动**（涵盖磁盘空间不足/探测异常、SVN 冲突中断、SVN 仓库锁死清理失败三类场景）。
- **配套文档**：
  - 云天明 Bot / ERP 侧统一对接说明：[HANDOFF_ERP_AUTOPACK_ALERTS.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_AUTOPACK_ALERTS.md)
  - UUL 侧 SVN 仅拉取与无人值守暂停锁死修复：[DEV_PLAN_AUTOPACK_SVN_PULL_AND_PAUSE_FIX_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_SVN_PULL_AND_PAUSE_FIX_UUL.md)
  - UUL 侧中断进程清理与 SVN 根目录锁清理：[DEV_PLAN_AUTOPACK_SVN_LOCK_CLEANUP_AND_PROC_KILL_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_SVN_LOCK_CLEANUP_AND_PROC_KILL_UUL.md)
  - 协议基线：[REMOTE_SDK_DEV_HANDOFF.md](file:///e:/UltraUnrealLauncher/docs/REMOTE_SDK_DEV_HANDOFF.md)（`uul.ws/1.0` / `pack.v1`）
- **涉及插件及版本规划**（仅在准备提交推送远端前同步递增）：
  - `plugins/auto_pack/`（`auto.pack`）：`1.15` → **`1.16`**（与其余两份 UUL 规划合并推送计为一次版本更新；若分批推送则按次 `+0.1`）
  - `plugins/remote_sdk/`（`remote.sdk`）：`1.2` → **`1.3`**
  - `plugins/remote_bridge/`（`remote.bridge`）：`1.4`（**不改动，不升版本号**）

---

## 1. 背景与现状根因

近期打包机 `WH_BYBinJiangYuan` 接连发生 3 类阻断事故（`2026-12-21` / `12-24` 磁盘不足、`12-21` / `12-23` 步骤 3 SVN 同步中断、`12-24` `E155009 / E720005` 锁死清理失败），但云天明 Bot 群内收不到具体原因或完全无感知，根因集中在以下两条路径：

| 场景 | 触发方式 | 有无 `task_id` | 现状缺陷 | 源码位置 |
| --- | --- | --- | --- | --- |
| **场景 A：远程派单失败/暂停** | ERP 下发 `command / pack.start`（`unattended=true`） | 有 | `PackExecutor.finished` 仅发出 `(status, label)` 丢弃了 `result["message"]`；`PackCommand.finish()` 写死兜底文案 `'任务失败或已取消，请检查打包机日志'` / `'请在打包机检查并继续任务'` | [executor.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/executor.py#L14)、[L65-L69](file:///e:/UltraUnrealLauncher/plugins/auto_pack/executor.py#L65-L69)、[commands/pack.py](file:///e:/UltraUnrealLauncher/plugins/remote_sdk/commands/pack.py#L104-L115) |
| **场景 B：本地手动打包阻断** | 操作员在 UUL 界面手动点击打包（`unattended=false`） | 无 | `PackCommand.finish()` 在 `self.task is None` 时直接 `return`，本地任务无面向 `remote.sdk` 的机台告警事件通道 | [commands/pack.py](file:///e:/UltraUnrealLauncher/plugins/remote_sdk/commands/pack.py#L104-L106)、[orchestrator.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L487-L509) |

关联边界缺陷（一并修复）：
1. [orchestrator.py L1143-L1167](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L1143-L1167) 输出的 `result` 未显式携带 `trigger`（`manual` / `remote` / `diagnostic`）、`unattended`、`run_id`、`project_name`、`preset_name`、`preset_id`、`pack_mode`；且 [L1152](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L1152) 序列化 `state.reason` 始终为空（权威原因在 `result["message"]` 与 `steps[step_id]["message"]`）。
2. [service.py L64-L69](file:///e:/UltraUnrealLauncher/plugins/remote_sdk/service.py#L64-L69) 中 `SDK.send()` 未校验 `transport.send_envelope()` 返回的 `SendResult.accepted`，发送被拒时缺少告警日志。

---

## 2. 总体架构与设计约束

```mermaid
flowchart LR
    subgraph AutoPack["auto_pack 插件"]
        OR["orchestrator.py<br/>_finish() 补充 trigger/steps 结构化明细"]
        EX["executor.py<br/>PackExecutor"]
    end

    subgraph RemoteSDK["remote_sdk 插件"]
        PK["commands/pack.py<br/>PackCommand"]
        AL["alerts.py<br/>MachineAlertReporter<br/>(选路 / 冷却 / 降级)"]
        OB["event_outbox.py<br/>SQLite 串行 ACK"]
        SV["service.py<br/>SDK"]
    end

    subgraph Bridge["remote_bridge (不改动)"]
        TR["remote.transport<br/>figgo_erp_prod / figgo_erp_dev"]
    end

    OR -->|"completed(result)"| EX
    EX -->|"场景 A: finished_detail(status, label, reason)"| PK
    PK -->|"pack.event failed/interrupted"| OB --> SV
    EX -->|"场景 B: machine_alert(payload)"| AL
    AL -->|"event / machine.alert (无需 ACK)"| SV
    SV -->|"send_envelope()"| TR
```

### 硬性边界约束
1. **零跨插件硬导入**：`auto_pack` 与 `remote_sdk` 禁止彼此 `import`，仅通过 `PluginContext.get_service("auto_pack.executor")`、`PluginContext.get_service("remote.transport")` 及 Qt 信号通信。
2. **可选依赖静默降级**：`remote.sdk` / `remote.bridge` 缺失、禁用、未连接或发送被拒时，记录本地日志并跳过，**绝不阻塞或打断本地打包与 UI 弹窗**。
3. **防双发与免打扰**：
   - 远程派单（`trigger="remote"`）只走 `pack.event`，**绝不再发** `machine.alert`；
   - 预检诊断（`trigger="diagnostic"`）与用户主动取消（`cancelled=true`）**绝不发** `machine.alert`。
4. **严格脱敏与长度上限**：透传 `reason` 与 `summary` 剥离 URL、Token/密钥、命令行、堆栈与换行符并截断至 **`<= 240` 字符**；SVN 路径仅传相对路径（单条 `<= 80` 字符，严禁传 `full_path` / `wc_root` 绝对路径）；磁盘 `disk_path` 默认仅传规范化盘符（如 `E:\`）及目录角色标签。
5. **无需 ACK & 断线不补报**：`event / machine.alert` 采用 Fire-and-Forget 语义（同 `event / pack.status`），不进 `Outbox` 串行确认队列，不触碰 ERP 任务锁；一期不做离线持久化补报，避免问题解决后重连误报。

---

## 3. 详细技术方案

### 3.1 场景 A：远程派单真实 `reason` 透传（`pack.v1` 兼容）

1. **`plugins/auto_pack/orchestrator.py`**：
   - `_finish()` 返回字典显式补齐 `trigger`（`'diagnostic'` / `'remote'` / `'manual'`）、`unattended`、`run_id`、`project_name`、`preset_name`、`preset_id`、`pack_mode`。
   - `_completed()` 在 `cancel_event.is_set() and unattended` 时归一化取消文案；`cancel()` 暂停态取消补齐 `interrupted_step`、`trigger`、`unattended`。
2. **`plugins/auto_pack/executor.py`**：
   - 保留 `finished = Signal(str, str)` 向后兼容；新增 `finished_detail = Signal(str, str, str)`（参数 `(status, label, reason)`）。
   - 封装脱敏截断函数（复用 `diagnostics.redact()`，折叠换行并限制 `<= 240` 字符），从 `result["message"]`（回退 `steps[interrupted_step]["message"]`）提取真实原因，覆盖所有步骤（含磁盘不足、SVN 冲突、SVN 锁清理失败、人工取消等）。
3. **`plugins/remote_sdk/commands/pack.py`**：
   - `__init__` 优先连接 `executor.finished_detail`，仅当属性不存在时回退连接 `executor.finished`（同一实例只连其一，防双发）；`close()` 完整解绑。
   - 新增纯标准库二次脱敏函数 `sanitize_reason(text, max_len=240)`（不导入 `auto_pack`）。
   - `finish(status, label, reason='')`：
     - `paused` → `event='interrupted'`, `reason=clean or '请在打包机检查并继续任务'`
     - `failed`（或非 `success`）→ `event='failed'`, `reason=clean or '任务失败或已取消，请检查打包机日志'`
     - `success` → `event='completed'`（不变）

### 3.2 场景 B：本地手动打包统一主动告警（`event / machine.alert`）

在 `plugins/auto_pack/executor.py` 新增 `machine_alert = Signal(dict)`，在 `_finished(result)` 中仅当 `result.get("trigger") == "manual"` 时，按以下 3 类触发器分发构造载荷（不含 `machine_id` / `hostname`，由 `remote_sdk` 统一注入）：

| 告警类别 | `alert_type` 枚举 | 触发条件（均要求 `trigger == "manual"`） | 默认 `severity` | 上游结构化数据源 | 专属字段 |
| --- | --- | --- | --- | --- | --- |
| **1. 磁盘空间不足** | `disk_space_low` | `status == "failed"`、`interrupted_step == 0`、`disk_space` 检查项失败且存在 `free_bytes < required_bytes` | `"error"` | `pre_check.py` `check_disk_space()` 现有输出（不改核心判定逻辑） | `min_free_gb`、`disks[]`（含 `drive`、`disk_path`、`labels`、`free_gb`、`total_gb`、`required_gb`、`shortage_gb`、`error`） |
| **2. 磁盘读取异常** | `disk_probe_error` | 同上，但仅存在 `OSError` 或未配置有效工程目录 | `"error"` | 同上 | 同上（无盘符时 `disks=[]`） |
| **3. SVN 冲突中断** | `svn_conflict` | `status in {"paused", "failed"}`、`interrupted_step == 3`、步骤 3 `result` 含非空 `conflicts` | `"warning"`（若策略定为 `FAILED` 用 `"error"`） | 见 [SVN 仅拉取与冲突文档](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_SVN_PULL_AND_PAUSE_FIX_UUL.md) 步骤 3 结构化结果 | `sync_stage`（`pre_update_check` / `post_update`）、`conflict_count`、`conflict_files[]`（最多 10 条相对路径）、`conflict_truncated` |
| **4. SVN 锁死清理失败** | `svn_lock_cleanup_failed` | `status == "failed"`、`interrupted_step == 3`、步骤 3 `result["failure_kind"] == "svn_lock_cleanup_failed"` 且非取消 | `"error"` | 见 [SVN 锁清理文档](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_SVN_LOCK_CLEANUP_AND_PROC_KILL_UUL.md) 步骤 3 结构化结果 | `error_codes[]`、`blocked_files[]`（最多 10 条相对路径）、`blocked_files_truncated`、`cleanup_attempts`、`access_denied`、`readonly_cleared[]`、`process_cleanup`、`original_error_summary` |

### 3.3 `remote_sdk` 统一上报器与防刷屏设计

1. **新增 `plugins/remote_sdk/alerts.py`（`MachineAlertReporter`）**：
   - **受管通道选路**：基于 `self.online` 与 `transport.is_managed_channel(ch)`，默认策略 **`prefer_prod`**（`figgo_erp_prod` 在线则仅发 `prod`，否则发 `figgo_erp_dev`，防止双连机器向同一群发两条重复告警）；预留 `all_connected` / `prod_only` / `dev_only` 可配。
   - **统一内存冷却去重（默认 `300 秒`，支持单测注入时钟）**：
     - 磁盘告警：`(channel_id, alert_type, project_key, sorted_drives)`
     - SVN 冲突：`(channel_id, "svn_conflict", project_key, conflict_fingerprint)`（排序后前 10 条相对路径 + 总数短哈希，冲突文件集变化立即放行）
     - SVN 锁清理失败：`(channel_id, "svn_lock_cleanup_failed", project_key, error_fingerprint)`（排序后 `error_codes` + 前 10 条阻塞相对路径短哈希，错误码或文件变化立即放行）
   - **信封封装与回执降级**：
     - 组装 `uul.ws/1.0` 信封（`type="event"`, `topic="machine.alert"`, `source="uul"`, `correlation_id=""`, `msg_id=uuid4().hex`），注入 `machine_id=self.outbox.machine`、`hostname=socket.gethostname()`、`dedup_key`、`occurred_at`。
     - 校验 `SendResult.accepted` 并捕获 `(RuntimeError, TimeoutError)`：发送被拒或异常时写本地警告日志且**不写入冷却时间**，不抛异常。
2. **改造 `plugins/remote_sdk/service.py`**：
   - `SDK.__init__` 实例化 `MachineAlertReporter`，若 `executor` 具有 `machine_alert` 信号则连接 `self.on_machine_alert`。
   - `on_machine_alert(alert)` 执行双防重门禁：`not self.closed` 且 `alert.get("trigger") == "manual"` 且 `not (self.pack and self.pack.task)`。
   - 新增 `send_with_result(channel, message)`（保留原 `send()` 兼容 `Outbox` / `pack.status`），在 `close()` 中完整解绑信号。

---

## 4. 任务层级拆分与执行计划

> 当前全部任务均待用户审阅确认后方可执行编码。

### A1：契约确认与跨插件信号冻结
- **A1-1**：将 [HANDOFF_ERP_AUTOPACK_ALERTS.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_AUTOPACK_ALERTS.md) 交云天明 Bot / ERP 团队评审，锁定 `pack.event.reason` 放行字符、4 类 `alert_type` 字段、`prefer_prod` 路由及 `300s` 冷却。
- **A1-2**：冻结 `PackExecutor.finished_detail(str, str, str)` 与 `PackExecutor.machine_alert(dict)` 信号签名及脱敏规范（全部采用基础 Python 类型，零跨插件导入）。

### A2：`auto_pack` 提醒信号与载荷构造
- **A2-1**（`plugins/auto_pack/orchestrator.py`）：`_finish()` 补齐 `trigger` / `unattended` / `run_id` / 项目与预设元信息；归一化取消文案与暂停态取消字段。
- **A2-2**（`plugins/auto_pack/executor.py`）：新增脱敏截断函数、`finished_detail` 与 `machine_alert` 信号；分别实现 `_build_disk_alert_payload()`、`_build_svn_conflict_alert_payload()`、`_build_svn_lock_cleanup_alert_payload()`（仅只读确认 `pre_check.py` 输出兼容，不改 `pre_check.py` 核心逻辑）。

### A3：`remote_sdk` 真实原因透传与统一主动告警上报
- **A3-1**（`plugins/remote_sdk/commands/pack.py`）：接入 `finished_detail`（含 `finished` 回退兼容）与纯标准库 `sanitize_reason()`，透传 `failed` / `interrupted` 真实原因。
- **A3-2**（`plugins/remote_sdk/alerts.py`，新增）：实现 `MachineAlertReporter`（4 类 `alert_type` 校验与指纹冷却、通道选路、`uul.ws/1.0` 信封封装、`SendResult` 校验与降级）。
- **A3-3**（`plugins/remote_sdk/service.py`）：绑定 `machine_alert`、双防重门禁、`send_with_result()`、`close()` 断连。

### A4：自动化测试与回归验证
- **A4-1**（`tests/test_remote_sdk.py` 及新增 `tests/test_autopack_alerts.py`）：覆盖全部 3 类场景的远程透传、手动主动告警、防双发、脱敏与截断、诊断/取消免打扰、双通道选路、冷却防刷屏与指纹变更放行、断线/`SendResult(accepted=False)`/异常静默降级、旧信号 `finished(str, str)` 回退兼容及静态零跨插件导入检查。
- **A4-2**：使用项目 `.conda` 环境运行 `test_remote_sdk.py`、`test_autopack_alerts.py`、`test_remote_bridge_*.py`、`test_auto_pack_*.py`、`test_plugins.py`、`test_plugin_versions.py`。

### A5：版本更新、文档回填与 DEV 联调
- **A5-1**：提交推送前同步递增 `auto_pack`、`remote_sdk` 的 `PluginInfo.version` 与 `README.md` 更新日志，回填 [REMOTE_SDK_DEV_HANDOFF.md](file:///e:/UltraUnrealLauncher/docs/REMOTE_SDK_DEV_HANDOFF.md)。
- **A5-2**：对照 [HANDOFF_ERP_AUTOPACK_ALERTS.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_AUTOPACK_ALERTS.md) 联调清单在 `figgo_erp_dev` 逐项验收。

---

## 5. 预计改动文件清单

| 文件路径 | 操作 | 所属任务 | 说明 |
| --- | --- | --- | --- |
| `plugins/auto_pack/orchestrator.py` | 修改 | A2-1 | `_finish()` 补 `trigger` / `unattended` / 元信息，取消边界归一化 |
| `plugins/auto_pack/executor.py` | 修改 | A2-2 | 新增 `finished_detail`、`machine_alert`、脱敏摘要与 3 类告警载荷构造 |
| `plugins/remote_sdk/commands/pack.py` | 修改 | A3-1 | 接入 `finished_detail`（含回退）与纯标准库 `sanitize_reason()` |
| `plugins/remote_sdk/alerts.py` | 新增 | A3-2 | `MachineAlertReporter`（选路、3 类指纹冷却、信封封装与降级） |
| `plugins/remote_sdk/service.py` | 修改 | A3-3 | 绑定 `machine_alert`、双防重门禁、`send_with_result()`、`close()` 解绑 |
| `plugins/auto_pack/__init__.py` & `README.md` | 修改 | A5-1 | 同步版本与更新日志 |
| `plugins/remote_sdk/__init__.py` & `README.md` | 修改 | A5-1 | 同步版本与更新日志 |
| `tests/test_remote_sdk.py`、`tests/test_autopack_alerts.py` | 修改/新增 | A4-1 | 3 类告警全链路、脱敏、降级与解耦测试 |
| `docs/REMOTE_SDK_DEV_HANDOFF.md` | 修改 | A5-1 | 交付后回填验证结论 |
| `plugins/remote_bridge/*`、`launcher/*` | **不改动** | — | 既有受管通道与 `SendResult` 已满足需求 |

---

## 6. 待用户审阅确认的决策点

1. **双通道同时在线时的告警路由策略**：默认 **`prefer_prod`**（优先 `figgo_erp_prod`，未连时发 `figgo_erp_dev`），避免向同一钉钉群发两条重复告警；若 DEV 与 PROD 对应不同群且希望双推，请改为 `all_connected`。
2. **`disk_path` 脱敏粒度**：默认仅传规范化盘符（如 `E:\`）+ 目录角色标签，不上传完整绝对路径；SVN 冲突与锁清理失败仅传相对路径。是否确认？
3. **客户端冷却窗口**：默认内存冷却 **`300 秒`（5 分钟）**，断线不做持久化离线补报，**无需 ACK**。是否确认？
4. **磁盘探测异常范围**：同步覆盖 `disk_space_low` 与 `disk_probe_error`（磁盘不可读/未配置工程目录）。是否保留？
5. **实施与发版节奏**：本规划与其余两份 UUL 业务规划（SVN 仅拉取+暂停修复、进程清理+SVN 锁清理）是否**合并为一轮提交落地**（各受改动插件统一 `+0.1`）？
