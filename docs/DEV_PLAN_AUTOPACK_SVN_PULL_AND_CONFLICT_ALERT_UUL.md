# UUL 开发规划：自动打包 SVN 拉取策略改造、冲突双端告警及无人值守暂停锁死 Bug 修复

- **文档状态**：**规划完成，待用户审阅确认后方可执行编码**（当前未修改任何业务代码或测试代码）
- **编制日期**：`2026-12-25`
- **关联事故记录**（实测来自本机 `%LOCALAPPDATA%\UltraUnrealLauncher\auto_pack_timing.jsonl` 与 `logs/auto_pack/`）：
  - `2026-12-21T11:50:33+08:00` → `11:50:35+08:00`（`run_id=39c835bf63b646d0a917e878fa1c2b9d`，项目 `WH_BYBinJiangYuan`，`pack_mode=publish`，`overall_status=paused`，`interrupted_step=3`，耗时 `2.25s`；因 v1.15 运行目录日志机制于当日稍晚落地，本地无对应子目录 `result.json` / `svn.log`）
  - `2026-12-21T19:16:31+08:00` → `19:16:34+08:00`（`run_id=1bcf2114885f401ba1f3847b54f4fac8`，项目 `WH_BYBinJiangYuan`，`pack_mode=publish`，`overall_status=paused`，`interrupted_step=3`，耗时 `2.547s`；无对应子目录日志）
  - `2026-12-23T21:45:57+08:00` → `21:45:59+08:00`（`run_id=59c271afa3d14d5cb230ee136a0a541c`，项目 `WH_BYBinJiangYuan`，`pack_mode=publish`，`overall_status=paused`，`interrupted_step=3`，耗时 `2.344s`）：
    - `diagnostics.jsonl`：**`"unattended": true`**（确认系远程派单无人值守模式）
    - `svn.log`：`{"ok": true, "clean": false, "local_changes": 16, "conflicts": 0, "locked": false, "incomplete": false, "timed_out": false, "cancelled": false, "returncode": 0}`
    - `result.json`：`{"ok": false, "status": "paused", "message": "请检查 SVN 状态及本地修改后继续：本地修改", "step": "项目同步 / 初始化", "elapsed_sec": 2.344}`
    - 后续记录：`2026-12-23T21:48:06+08:00`（`run_id=4a594734f0714097827198352a93b0c6`，手动配置 `publish_local` + 步骤 11 `saved_only`）在约 2 分钟后重新运行并成功，与用户反馈“暂停后手动点击自动打包无效，需重启 UUL”高度吻合。
- **涉及插件及版本协同说明**（仅在用户确认并完成编码准备提交推送时同步递增）：
  - 当前仓库基线：`auto.pack` `1.15`、`remote.sdk` `1.2`、`remote.bridge` `1.4`、`vcs.manager` 无需改动（预期只读确认）。
  - 与同日规划文档 [DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md) 共享统一的 `PackExecutor.finished_detail`、`PackExecutor.machine_alert` 与 `remote_sdk/alerts.py`（`event / machine.alert`）：
    - 若**与磁盘告警方案合并在同一次推送落地**：按项目规则合并计为一次版本更新，`auto.pack` `1.15` → **`1.16`**、`remote.sdk` `1.2` → **`1.3`**；
    - 若**在磁盘告警方案推送之后单独实施推送**：在彼时版本基础上再 `+0.1`（`auto.pack` `1.16` → **`1.17`**、`remote.sdk` `1.3` → **`1.4`**）；
    - `plugins/remote_bridge/` 始终保持 `1.4`（**不改动，不升版本号**）。
- **配套外部对接文档**：[HANDOFF_ERP_SVN_CONFLICT_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_SVN_CONFLICT_ALERT.md)（可直接交付云天明 Bot / ERP 侧团队）
- **参考基线文档**：
  - [REMOTE_SDK_DEV_HANDOFF.md](file:///e:/UltraUnrealLauncher/docs/REMOTE_SDK_DEV_HANDOFF.md)（`uul.ws/1.0` / `pack.v1`）
  - [DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md)（主动告警通道与 `finished_detail` 基线）
  - [HANDOFF_ERP_DISK_SPACE_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_DISK_SPACE_ALERT.md)（ERP 统一 `event / machine.alert` 协议基线）
  - [DEV_PLAN_VCS_SVN_PULL_ONLY.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_VCS_SVN_PULL_ONLY.md)（SVN 仅拉取语义参考）

---

## 1. 现状根因分析（对应 5 项核心需求）

| 需求 | 现状行为与根因 | 精确代码位置 |
| --- | --- | --- |
| **(1) 默认「不提交只拉取」** | `project_pull_only` 在数据模型、默认配置工厂、UI 复选框及配置回填兜底中**全部默认为 `False`**；远程派单 `PackExecutor.prepare()` 构造 `PipelineConfig(unattended=True, ...)` 未显式开启该项。 | [models.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/models.py#L244)、[config_store.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/config_store.py#L60)、[page.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L264)、[page.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L479)、[executor.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/executor.py#L46) |
| **(2) 远端有更新直接拉取继续打包** | `orchestrator.py` 在 `cfg.unattended` 分支对 `checked.get("local_changes")` 或 `not checked.get("clean")` **无条件执行 `PAUSED` 拦截并提前 `return`**，完全绕过了 `decide_project_sync(state, pull_only=pull_only)`；即使 `project_pull_only=True`，远程无人值守模式也无法忽略普通本地改动直接拉取更新。 | [orchestrator.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L642-L652) |
| **(3) 远程派单遇 SVN 冲突中断并提醒云天明 Bot** | `orchestrator.py` 与 `decision.py` 虽能在检查阶段与 `svn update` 后将冲突置为 `PAUSED`，但：① `PackExecutor.finished` 仅发出 `(status, label)` 丢弃了 `result["message"]` 与冲突列表；② `PackCommand.finish()` 写死固定文案 `'请在打包机检查并继续任务'`，Bot 侧完全看不到项目名、冲突文件数与文件摘要；③ 当 `svn update` 非零退出码中断时，[vcs_manager/__init__.py](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L461) 直接返回 `conflicts: []`，缺少复检兜底。 | [decision.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/decision.py#L128-L129)、[orchestrator.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L731-L742)、[executor.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/executor.py#L14)、[executor.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/executor.py#L65-L69)、[commands/pack.py](file:///e:/UltraUnrealLauncher/plugins/remote_sdk/commands/pack.py#L104-L115) |
| **(4) 手动打包遇 SVN 冲突主动告警 ERP / Bot** | 手动打包（`unattended=false`）无 `task_id`，`PackCommand.finish()` 在 `self.task is None` 时直接 `return`；现有代码不存在从 `auto_pack` 向 `remote_sdk` 投递机台级冲突告警的通道。 | [commands/pack.py](file:///e:/UltraUnrealLauncher/plugins/remote_sdk/commands/pack.py#L104-L106) |
| **(5) 无人值守暂停后手动点自动打包无效、必须重启 UUL** | 经完整排查，系 **1 个硬拦截 + 5 个叠加缺陷/竞态** 共同导致（详见 1.1 节因果图），最典型的用户触发路径是：无人值守暂停 → 切走页面（如查 SVN）再切回 → `refresh_presets()` 把「一键开始打包」重新变亮 → 点击后 UI 被清空置为「启动中」，但 `orchestrator.start()` 静默返回 `False` 且 `page.py` 忽略返回值，界面永久卡死只能重启 UUL。 | [orchestrator.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L1224-L1292)、[page.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L723-L725)、[page.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L954-L994)、[page.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L1232-L1235)、[page.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L1287-L1294) |

### 1.1 需求 (5) 锁死链路深度复盘

```mermaid
flowchart TD
    A["远程派单触发步骤 3 拦截<br/>orchestrator.py L642<br/>(local_changes=16, conflicts=0)"] --> B["_completed(): paused=True<br/>unattended=True, 线程退出"]
    B --> C["_running_changed(False)<br/>page.py L1290 禁用 start/diagnostic<br/>page.py L1232 不弹中断提示"]
    C --> D1["路径 1: 切页检查 SVN 后切回<br/>showEvent() -> refresh_presets()<br/>page.py L724-L725 重新启用 start 按钮!"]
    D1 --> E1["用户点击「一键开始打包」<br/>page.py L954-L958 清空流程图并置「启动中」"]
    E1 --> F1["orchestrator.start() L1225<br/>if self.paused and self._last_config.unattended:<br/>静默 return False"]
    F1 --> G1["page.py 忽略 False 返回值<br/>无提示、无恢复、卡死在「启动中」"]
    C --> D2["路径 2: 在 _completed() 与 _thread_finished()<br/>竞态窗口内调用 cancel()"]
    D2 --> E2["orchestrator.py L1274<br/>if self.paused and self.thread is None 不成立!"]
    E2 --> F2["_thread_finished() L1285 未检查 cancel_event<br/>self.paused 永远保持 True<br/>ERP 永远收不到 failed 终态"]
    C --> D3["路径 3: 用户点「从当前步继续」<br/>page.py L962-L964 无状态刷新、不查返回值"]
    D3 --> E3["若问题未消，2 秒后原地重回 PAUSED<br/>或先 cancel() 后 _last_config.unattended 仍为 True<br/>点继续永远静默 return False"]
```

完整 6 处 Bug 清单：

1. **硬拦截缺解困出口**（[orchestrator.py L1225](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L1225)）：`if self.thread is not None or (self.paused and self._last_config.unattended): return False` 在线程已完全退出后仍锁死 `start()`，导致手动打包与预检诊断全部不可用。
2. **`refresh_presets()` 破坏按钮禁用状态**（[page.py L723-L725](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L723-L725)）：仅判断 `not self.orchestrator.running and bool(self._presets)`，未考虑 `self.orchestrator.paused`；一旦页面触发 `showEvent()` / 点击刷新按钮，`start_button`、`diagnostic_button` 被错误点亮。
3. **UI 调用 `start()` / `run_diagnostic()` / `continue_current()` 未检查返回值且预先破坏界面**（[page.py L954-L958](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L954-L958)、[L962-L964](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L962-L964)、[L990-L993](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L990-L993)）：在控制器返回 `False` 前已 reset 流程图并将状态卡改为「启动中」，返回 `False` 后静默吞掉，无弹窗无状态回滚。
4. **`cancel()` 与 `_thread_finished()` 存在永久死锁竞态**（[orchestrator.py L1270-L1292](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L1270-L1292)）：`_completed()` 先设 `self.paused = True`（此时 `self.thread` 尚未置 `None`），若此窗口内调用 `cancel()`，L1274 条件 `self.paused and self.thread is None` 不成立；随后的 `_thread_finished()` 不检查 `self.cancel_event.is_set()`，导致 `self.paused` 永久为 `True`、`PackExecutor.busy` 永久为 `True`、远程任务永不发 `failed` 终态。
5. **暂停态 `cancel()` 回报字段残缺且 `_last_config` 残留影响后续交互**（[orchestrator.py L1274-L1277](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L1274-L1277)、[page.py L1232-L1235](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L1232-L1235)）：暂停态取消发出 `dict(ok=False, status="failed", message="任务已取消")`，缺少 `interrupted_step`、`trigger`、`unattended`；且未清理残留的 `unattended` 会话上下文标记，或未在 `continue_current()` 中明确区分「续跑已取消的无人值守任务」与「手动启动」。
6. **空指针隐患与缺乏人工引导**（[orchestrator.py L1225](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L1225)、[L1259](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L1259)、[L1281](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L1281)；[page.py L962](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L962)、[L1232](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L1232)、[L1269](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L1269)、[L1290](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L1290)）：未对 `self._last_config is None` 做防护；无人值守暂停后既不弹窗也没有常驻提示横幅告知操作员“远程任务挂起中：解决后点「继续远程任务」或点「取消远程任务」释放机器再手动打包”。

---

## 2. 设计原则与边界约束

1. **零跨插件硬导入**：`auto_pack` 与 `remote_sdk` 彼此严禁顶层或函数内 `import plugins.<other>`；跨插件通信仅通过 `PluginContext.get_service("auto_pack.executor")` / `PluginContext.get_service("remote.transport")` 及 Qt 信号完成。
2. **可选依赖安全降级**：
   - `remote.sdk` 缺失、禁用或加载失败时，`auto_pack` 正常发射信号，本地打包零影响。
   - `remote.bridge` 缺失、禁用、断线或非受管会话时，`remote_sdk` 静默跳过主动告警并记本地日志，**绝不阻塞或中断本地打包**。
3. **统一主动告警通道**：手动打包冲突告警严格复用 [DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md) 规划的 `event / machine.alert`（`schema_version=1`），仅新增 `alert_type: "svn_conflict"`，不另起新 topic。
4. **安全与不静默破坏本地修改**：
   - 放宽 `unattended` 对普通本地修改（如 `M` / `?` / `A`）的拦截以支持「仅拉取不提交」，但**严禁**自动执行 `svn revert`、`svn resolve` 或删除本地改动；
   - 对于工作副本全为 `!`（missing）文件、`locked`、`incomplete`、仓库 URL 不一致、SVN 命令失败/超时等情况保持严格安全护栏（详情见 3.2 节）。
5. **脱敏与长度控制**：
   - 冲突文件列表**仅取相对路径 `item["path"]`**（严禁使用含盘符/用户名目录的 `full_path`）；
   - `reason` / `summary` 统一剥离 URL、凭据/Token/密码、命令行、堆栈与换行符，单路径截断 `<= 80` 字符，摘要列表默认最多取 `5` 条，总文案 `<= 240` 字符。
6. **并发互斥与 ERP 终态严谨性**：
   - 任一时刻最多只允许 1 条流水线线程运行；
   - 远程任务暂停期间仍视为 `busy=True`（防止新派单或误启动覆盖冲突现场），**仅在远程任务通过「取消」或续跑结束达成唯一终态（`completed` / `failed`）并回报 `remote_sdk` 后**，才释放占用并允许新的远程或本地任务启动。
7. **最小改动边界**：不修改主程序、`launcher/`、`plugins/remote_bridge/`、`plugins/oss_publisher/`；`plugins/vcs_manager/` 原则上不改动（仅在 `A2-3` 核查 `update_svn_repo` 非零退出时是否需要补冲突复检——亦可优先放在 `orchestrator.py` 侧完成以保持零跨插件改动）。

---

## 3. 总体技术方案

### 3.1 需求 (1)：默认开启「项目仓库仅拉取不提交」

将 `project_pull_only` 在所有**默认值入口**统一改为 `True`：

| 位置 | 改动前 | 改动后 | 说明 |
| --- | --- | --- | --- |
| [models.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/models.py#L244) `PipelineConfig.project_pull_only` | `False` | **`True`** | 覆盖直接构造 `PipelineConfig(...)` 与远程无人值守 `executor.prepare()` |
| [config_store.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/config_store.py#L60) `default_config_values()` | `False` | **`True`** | 自动覆盖新建配置、默认预设初始值、旧配置缺失该键时的兜底值、JSON 导入缺失该键时的兜底值 |
| [page.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L264) `self.project_pull_only_check.setChecked(...)` | `False` | **`True`** | 界面初始默认勾选；同时更新 Tooltip 文案（将“遇冲突仍会暂停人工解决”同步为“遇冲突仍会立即中断并发送提醒，需人工解决后继续”） |
| [page.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L479) `_apply_config_dict()` 兜底 | `cfg.get("project_pull_only", False)` | **`cfg.get("project_pull_only", True)`** | 防御非标准字典输入缺失字段 |
| [executor.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/executor.py#L46) `PackExecutor.prepare()` | 隐式继承 `False` | 显式传入 **`project_pull_only=True`** | 明确远程无人值守语义，不依赖未来默认值变化 |
| [default_preset.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/default_preset.py#L105) `PresetDialog` | 读取 `cfg["project_pull_only"]` | **无需改逻辑**（自动继承 `default_config_values()` 的 `True`） | 用户仍可在「编辑默认预设」中手动取消勾选 |

**向后兼容说明**：
- **`decide_project_sync(state, *, pull_only: bool = False)` 函数签名默认值建议保持 `False`**：保留该纯函数作为显式策略开关，避免破坏调用方对“显式要求工作副本干净”语义的认知与 [test_auto_pack_decision.py](file:///e:/UltraUnrealLauncher/tests/test_auto_pack_decision.py#L61-L62) 的既有测试；业务编排默认均由 `PipelineConfig.project_pull_only = True` 传入 `pull_only=True`。
- **已落盘 `auto_pack.json` 既有配置策略**（列入第 7 节待确认）：
  - 缺省 `project_pull_only` 键 → 自动变为 `True`；
  - 历史上已显式写入 `"project_pull_only": false` 的旧配置 / `default_preset` → **默认建议保留用户显式配置**（非破坏性升级，由用户按需在界面勾选）；若用户希望本次一次性强制迁移历史 `auto_pack.json` 全部切换为 `true`，可追加 `schema_version` 迁移逻辑。

### 3.2 需求 (2)：远程无人值守与本地一致执行「仅拉取不提交」

改造 [orchestrator.py L603-L751](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L603-L751) 步骤 3 逻辑，让 `unattended` 模式与本地模式**共用同一套 `decide_project_sync(..., pull_only=pull_only)` 分支**，仅保留真正必要的安全护栏：

1. **移除/放宽 L642 硬拦截**：
   - 将原 L642-L652 中把 `local_changes` 和 `not clean` 一刀切拦截为 `PAUSED` 的代码改为精细化判断：
     - **仍保留硬拦截（不可放宽）**：
       - `not checked` 或 `checked.get("ok") is False`（如 SVN 检查超时/失败；注：若 `locked` 可按原逻辑判断——无人值守下是否允许自动 `cleanup`？按 `auto.pack v1.15` 约定，无人值守**不自动处理锁与冲突**，因此 `locked` 仍直接 `PAUSED` 并携带具体原因；`incomplete` 在无人值守下也建议保留拦截或显式决定是否允许续拉 `update`，见下表）。
       - `checked.get("conflicts")` 非空 → **立即走 3.3 节冲突中断 + 双端告警路径**！
       - L603-L609 目录非空且缺少 `.svn` 或 `.uproject` → 仍 `PAUSED` 保护现场。
       - L628-L635 无人值守 SVN 仓库 URL 一致性校验 → 仍严格保留，不一致直接 `FAILED`。
     - **放宽为走统一 `decide_project_sync` 策略**：
       - 当 `pull_only=True` 且无 `conflicts` / `locked` / `incomplete` / 检查错误时，即使存在普通 `local_changes`（`clean=False`），**不再拦截为 `PAUSED`**！而是：
         - 远端有更新（`remote_updates` 非空）→ 打印日志（`已开启「项目仓库仅拉取不提交」，忽略 N 项本地改动并自动执行 svn update`）→ 直接执行 `update_svn_repo` → 复检无冲突无残缺后继续步骤 4～11 打包！
         - 远端无更新 → 打印日志后直接判定 `NodeStatus.SUCCESS`（`ready`）继续打包！
       - 当 `pull_only=False`（用户显式取消勾选）时，仍由 `decide_project_sync` 暂停拦截 `local_changes`，保持语义一致。
2. **关键安全边界：`!`（missing）缺失文件与 `svn revert` 保护**：
   - 注意 [orchestrator.py L673-L686](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L673-L686)：当 `local_changes` 全为 `!`（missing）时，原本地逻辑会自动调用 `self._run_worker("slim_restore")`（内部执行 `svn revert -R`）。
   - **安全规则冲突检查**：[REMOTE_SDK_DEV_HANDOFF.md](file:///e:/UltraUnrealLauncher/docs/REMOTE_SDK_DEV_HANDOFF.md#L43) 明确约定“不静默清理本地修改”，且 [test_remote_sdk.py L210-L222](file:///e:/UltraUnrealLauncher/tests/test_remote_sdk.py#L210-L222) `test_modified_working_copy_never_reverted` 专门验证 `unattended` 遇 `local_changes=[{'status': '!'}]` 时不得触发 `_run_worker`（`slim_restore`）或 `update_svn_repo`！
   - **推荐处理方案**：在 `unattended=True` 下，**跳过** L673 自动 `slim_restore`（若 `local_changes` 全为 `!` 则暂停保护现场，避免静默 `revert` 丢弃删除意图；若含普通修改 `M`/`?`/`A` 等则在 `pull_only=True` 下直接 `update` 继续打包）；并将该策略明确列入第 7 节供用户审阅确认，同时同步明确 `test_modified_working_copy_never_reverted` 的预期！
3. **冲突日志与统计口径增强**：
   - 在 `svn.log` 中保持现有字段不变，放宽后当存在 `local_changes` 但被 `pull_only=True` 忽略继续拉取时，额外记录 `pull_only: true`、`remote_updates: len(...)`，方便后续排障。
4. **注意 `subprocess.run` 编码安全（顺带发现）**：
   - [orchestrator.py L631-L633](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L631-L633) 中 `info.stdout.decode()` 若遇 Windows 中文路径或异常输出可能抛 `UnicodeDecodeError`；顺带改为 `info.stdout.decode("utf-8", errors="replace")`，且若 `exe` 为空提前返回明确中文错误。

### 3.3 需求 (3)：SVN 冲突检测、中断策略定义与远程派单提醒

#### (a) 冲突检测全路径覆盖

步骤 3 同步过程中存在 3 处冲突产生/检出点，全部收口到一个统一的冲突处理辅助方法 `_abort_on_svn_conflict(step, conflicts, *, sync_stage, project_name)`：

1. **检查阶段冲突**（`sync_stage = "pre_update_check"`）：`inspect_svn_repo(..., include_remote=True)` 返回的 `checked["conflicts"]` 非空（含远程 `unattended` 分支与本地分支）。
2. **`svn update` 正常返回但存在冲突**（`sync_stage = "post_update"`）：`update_svn_repo()` 返回 `conflicts` 非空，或紧随其后的 `post_check = _inspect_svn(..., include_remote=False)` 返回 `conflicts` 非空。
3. **`svn update` 非零退出兜底复检**（`sync_stage = "post_update"`）：因 [plugins/vcs_manager/__init__.py L461](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L461) 在 `code != 0` 时直接返回 `conflicts: []`，若未取消且未超时，可在 `orchestrator.py` 立即补一次轻量 `inspect_svn_repo(root, include_remote=False)`：若检出 `conflicts` 则归类为冲突中断，否则按普通 `update_failed` 失败处理。

> 注：**步骤 1（外部仓库同步）扩展说明**：`profiles.sync_profile_repos()` 阻塞项中也存在 `status == "conflict"` 的情况。本规划一期聚焦核心需求步骤 3（项目仓库），但统一载荷结构预留 `step_id` / `step` / `repo_name` 字段，后续可零协议变更扩展覆盖步骤 1（详见第 7 节确认项）。

#### (b) 中断策略明确定义（`PAUSED` vs `FAILED`）

| 对比维度 | **方案 A（推荐）：`NodeStatus.PAUSED` + 远程 `interrupted`** | 方案 B：`NodeStatus.FAILED` + 远程 `failed` |
| --- | --- | --- |
| 业务语义 | SVN 冲突属于**可人工恢复中断**，解决冲突后可直接续跑，符合现有 `decision.py` / `orchestrator.py` 现状 | 视为本次任务终态失败，人工解决冲突后需重新派单/启动 |
| 远程任务锁 / `busy` | 暂停期间保持 `busy=True`（**防止其他派单或误操作覆盖冲突现场**）；配合需求 (5) 修复后，人工解决完可点「继续远程任务」，或点「取消远程任务」立即发 `failed` 终态并释放锁 | 立即发 `failed` 终态并置 `busy=False`，但若人工未解决冲突前有人再派单，新任务仍会在步骤 3 再次撞冲突 |
| 与 `pack.v1` 兼容 | 100% 沿用 `interrupted` 事件与现有契约（仅透传真实脱敏 `reason`） | 沿用 `failed` 事件 |
| 对本地 UI 体验 | 步骤 3 节点标黄「已暂停」，支持「打开 SVN 仓库检查窗口」→ 解决冲突 → 「从当前步继续」 | 步骤 3 节点标红「已失败」 |

**本规划默认推荐方案 A（`NodeStatus.PAUSED` / 远程 `interrupted`）**，并在第 7 节提供明确确认选项。

#### (c) 冲突摘要提取与脱敏格式

- 冲突条目归一化（兼容 `vcs_manager` 返回的 `dict{"path", "full_path", "label"}` 以及单测传入的纯 `str`）：
  - **仅读取 `path`**（相对路径，严禁读取 `full_path`）；
  - 统一规范分隔符（`\` → `/` 可选或保持 SVN 相对路径风格），剥离 URL、凭据、控制字符、换行符，单条路径截断 `<= 80` 字符；
  - `reason` / `summary` 中默认展示前 **`5`** 条文件相对路径，超过 `5` 条追加 `等共 N 个文件`。
- 摘要文案示例（`<= 240` 字符，脱敏简短中文）：
  - **检查阶段冲突**：
    `SVN 存在冲突，已中断：项目 WH_BYBinJiangYuan 共 3 个冲突文件（Content/Maps/Main.umap、Config/DefaultGame.ini、Source/Game/Player.cpp），请人工解决冲突后继续`
  - **`svn update` 后冲突且超 5 条截断**：
    `SVN 更新后产生冲突，已中断：项目 WH_BYBinJiangYuan 共 8 个冲突文件（Content/A.uasset、Content/B.uasset、Content/C.uasset、Content/D.uasset、Content/E.uasset 等），请人工解决冲突后继续`
- **结构化字段写入步骤结果**：在 `self._set_step(StepId.PROJECT_SYNC, ..., **details)` 中同时写入 `conflicts`（脱敏相对路径对象列表）、`conflict_count`、`sync_stage`、`project_name`，供 `PackExecutor` 直接构建 `machine_alert` 载荷，无需二次解析中文文案。

#### (d) 通过 `remote_sdk` 透传至云天明 Bot

- 复用 `DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md` 设计的 `PackExecutor.finished_detail = Signal(str, str, str)`：
  - `orchestrator.py` 步骤 3 冲突中止时，`result["message"]` 为上述脱敏中文摘要；
  - `PackExecutor._finished(result)` 发射 `finished_detail('paused', '项目同步 / 初始化', reason)`（若选方案 B 则 `status='failed'`）；
  - `PackCommand.finish(status, label, reason='')` 对 `reason` 做纯标准库二次脱敏后写入 `pack.event` 的 `interrupted.reason`（或 `failed.reason`），**严格保持 `pack.v1` 信封与 ACK 机制不变**，不新增可能被 ERP 判为 `invalid` 的必填未知字段。
  - 若 ERP 侧需要结构化 `conflict_count` / `conflict_files`，见 [HANDOFF_ERP_SVN_CONFLICT_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_SVN_CONFLICT_ALERT.md#L41-L127) 建议（优先放 `reason`，结构化扩展列为可选项）。

### 3.4 需求 (4)：手动打包遇 SVN 冲突主动告警

完全复用 `DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md` 定义的统一主动告警框架，零重复建设：

1. **告警载荷构造**（`plugins/auto_pack/executor.py`）：
   - 在 `PackExecutor._finished(result)` 中，仅当同时满足以下条件时发射 `machine_alert(dict)`：
     - `result.get("trigger") == "manual"`（**远程派单 `remote` 与预检诊断 `diagnostic` 绝不发射**，杜绝双发与调试误报）；
     - `result.get("interrupted_step") == int(StepId.PROJECT_SYNC)`；
     - `result.get("status") in {"paused", "failed"}` 且步骤 3 `result` 中存在非空 `conflicts`（或 `conflict_count > 0`）。
   - 生成载荷（不含 `machine_id` / `hostname`，由 `remote_sdk` 统一注入）：
     - `schema_version`: `1`
     - `alert_type`: **`"svn_conflict"`**
     - `severity`: **`"warning"`**（若策略定为 `FAILED` 可用 `"error"`）
     - `trigger`: `"manual"`
     - `run_id`、`project_name`、`preset_name`、`preset_id`、`pack_mode`、`step`（`"项目同步 / 初始化"`）、`step_id`（`3`）
     - `sync_stage`: `"pre_update_check"` / `"post_update"`
     - `conflict_count`: 冲突文件总数（整数）
     - `conflict_files`: 脱敏相对路径列表（最多 `10` 条，每项 `{"path": "...", "label": "..."}`）
     - `conflict_truncated`: `bool`（`conflict_count > len(conflict_files)`）
     - `summary`: 脱敏简短中文摘要（`<= 240` 字符）
     - `occurred_at`: ISO-8601 带时区时间戳
2. **选路、冷却、降级与 ACK**（`plugins/remote_sdk/alerts.py`）：
   - 沿用 `MachineAlertReporter`：
     - **防双发门禁**：`trigger != "manual"` 或 `self.pack.task is not None` 时直接忽略；
     - **通道路由**：默认 `prefer_prod`（优先 `figgo_erp_prod`，仅 `prod` 未连时发 `figgo_erp_dev`），支持切换 `all_connected` / `prod_only` / `dev_only`；
     - **冷却键**：`(channel_id, "svn_conflict", project_key, conflict_fingerprint)`，其中 `conflict_fingerprint` 取排序后前 `10` 条脱敏冲突相对路径 + 总数的短哈希（避免同一组冲突 5 分钟内连续重试刷爆群；若冲突文件集变化则立即允许再次告警）；默认冷却 `300 秒`；
     - **未连接 / 断线 / 拒收降级**：无可用受管通道、`is_managed_channel=False`、`SendResult.accepted=False` 或抛 `(RuntimeError, TimeoutError)` 时仅记录本地警告日志，**不写入冷却时间、不抛异常、不阻塞 UI 提示窗口**；一期不做离线持久化补报；
     - **ACK**：**无需 ACK**（与 `pack.status`、`disk_space_low` 一致），**绝不创建或释放 ERP 打包任务锁**。

### 3.5 需求 (5)：无人值守暂停锁死 Bug 修复与状态机重构

#### (a) 状态机设计原则

```mermaid
stateDiagram-v2
    [*] --> Idle: 初始/无任务
    Idle --> RunningManual: start(manual)
    Idle --> RunningRemote: start(remote / unattended=True)
    RunningManual --> Idle: 完成(success/failed) 或 取消
    RunningManual --> PausedManual: 暂停(如冲突/无变更)
    PausedManual --> RunningManual: continue_current() 或 start(manual) 覆盖启动
    PausedManual --> Idle: cancel()
    RunningRemote --> Idle: 完成(success/failed) -> 回报 completed/failed + busy=False
    RunningRemote --> PausedRemote: 暂停(如冲突/锁/异常) -> 回报 interrupted + 保持 busy=True
    PausedRemote --> RunningRemote: continue_current() 续跑远程任务
    PausedRemote --> Idle: cancel() 人工终止远程任务 -> 回报 failed + 清理上下文 + busy=False
    PausedRemote --> RunningManual: 经弹窗确认「先取消远程任务再开始手动打包」<br/>(严格先 emit failed 终态 + 清理上下文 -> 再启动手动)
```

#### (b) 精确修复方案（逐项对应 1.1 节 6 处 Bug）

1. **修复竞态死锁**（`plugins/auto_pack/orchestrator.py`）：
   - 在 `AutoPackOrchestrator` 中显式维护独立状态标记：
     - `self._active_unattended: bool = False`（仅在运行或暂停中为有效会话标记，终态立即归零）；
     - `_last_config` 统一通过属性/辅助函数 `self._is_last_unattended()` 安全读取（`bool(self._last_config and self._last_config.unattended)`），彻底消除 `None` 空指针异常。
   - **修复 `cancel()` 与 `_thread_finished()` 竞态**：
     - 情况 1：`self.paused and self.thread is None` → 立即 `self.paused = False`、`self._active_unattended = False`，发出完整取消终态 `dict(ok=False, status="failed", message="任务已取消", interrupted_step=self._paused_step, trigger=..., unattended=...)`，再 emit `running_changed(False)`；
     - 情况 2：`self.thread is not None`（含 `_completed()` 刚置 `paused=True` 但线程尚未退出的竞态窗口）→ 设置 `self.cancel_event.set()`，取消活跃子进程，并标记 `self._cancel_pending_finalize = True`；在 `_thread_finished()` 中检测 **`if self.paused and self.cancel_event.is_set()`** → 立即清零 `self.paused = False`、`_active_unattended = False`、`_cancel_pending_finalize = False`，**补发终态 `completed(failed)`** 给 `PackExecutor` / `remote_sdk`（确保 ERP 必收 `failed` 终态），随后 emit `running_changed(False)`！
   - 注意确保**不会重复发射两次 `failed`**：维护 `self._terminal_emitted_for_run: bool`，当 `_completed()` 已经发射过终态（`status != "paused"`）时，`_thread_finished()` 不再补发。
2. **明确 `start()` 互斥与安全解困出口**（`plugins/auto_pack/orchestrator.py`）：
   - `start()` 保留硬并发互斥：`if self.running or self.thread is not None: return False`。
   - 对于 `self.paused and self._is_last_unattended()`：
     - **底层 `orchestrator.start()` 默认仍拒绝静默覆盖挂起的远程任务**（保护 ERP 任务锁与并发互斥语义，避免 `PackExecutor.try_start()` 误抢锁）；
     - 新增显式受控解困方法 **`abort_paused_remote(reason="操作员在打包机取消并改用手动打包") -> bool`**：仅在 `self.paused and self.thread is None and self._is_last_unattended()` 时原子执行取消，确保**先向 `remote_sdk` 发送 `failed` 终态并清零 `paused` / `_active_unattended` / `busy`**，之后才允许立即启动新手动任务或接受新远程派单！
     - 当 `cancel()` 被调用且清零暂停态后，**`self.pipeline` 置为 `None`**（或标记已终结），防止用户随后误点「从当前步继续」时又因残留 `_last_config.unattended=True` 静默返回 `False`！
3. **修复 `page.py` 按钮状态与“静默卡死”**（`plugins/auto_pack/page.py`）：
   - 抽取单一真源方法 **`_sync_action_buttons()`**，在 `_running_changed()`、`refresh_presets()`、`refresh_profiles()`、`_completed()`、`_select_config()` 中**统一调用**，绝不允许 `refresh_presets()` 绕过暂停态把按钮错误点亮：
     - 当 `running=True`：仅 `cancel_button` 可用；
     - 当 `paused_remote = (not running and self.orchestrator.paused and self.orchestrator._is_last_unattended())`：
       - `continue_button` 可用，文案切换为 **「继续远程任务」**；
       - `cancel_button` 可用，文案切换为 **「取消远程任务」**；
       - `start_button` 保持**可点击但醒目标识**（或禁用并在旁展示醒目引导——见第 7 节决策点 2：**本规划推荐保留可点击方案，点击时弹窗确认「当前挂起着远程任务，是否取消该远程任务（将向 ERP 回报失败）并改用手动打包？」**，用户点“是”则原子调用 `abort_paused_remote()` → 立即启动手动打包；用户点“否”则保持现状不破坏界面！如此既绝不会出现“点了没反应必须重启 UUL”的死局，又保护了远程任务终态一致性！）；
       - 顶部状态卡明确显示挂起指引（如 `远程任务已暂停（步骤 3）：可解决后点「继续远程任务」，或点「取消远程任务」释放机器`）。
     - 回到普通空闲态（非 `running` 且非 `paused_remote`）：恢复按钮文案为「一键开始打包 / 从当前步继续 / 取消任务」，配置栏与启动按钮正常可用。
   - **修复 `start_pipeline()` / `run_diagnostic()` / `continue_pipeline()` 返回值检查与预重置顺序**：
     - 仅在 `self.orchestrator.start(...)` / `continue_current(...)` / `run_diagnostic(...)` **返回 `True` 之后**（或失败时立即回滚状态卡并弹出明确中文原因），才清空流程图与重置计时 UI！彻底杜绝“点击后界面清空卡在「启动中」却没启动”的假死现象！
   - **`continue_pipeline()` 完善远程续跑反馈**：
     - 若处于 `paused_remote` 续跑，`continue_current()` 返回 `True` 时同样更新状态卡片为「继续执行远程任务…」并禁用 `continue_button`；返回 `False` 时弹提示说明原因（如线程尚未退出或任务已取消）。
4. **验证 `PackExecutor` 忙碌与终态协同**（`plugins/auto_pack/executor.py`）：
   - `PackExecutor.busy` 维持 `self.controller.thread is not None or self.controller.paused`；
   - 增加 `running_changed` 与 `cancel()` / `abort_paused_remote()` 联动核验：当暂停态取消时，确保 `PackExecutor` 按顺序发出：
     1. `finished_detail('failed', paused_step_label, reason)` → `PackCommand` 写入 `pack.event` **`failed`** 终态；
     2. `busy_changed(False)` → `SDK` 刷新 Hello 并广播 `event / pack.status { busy: false }`；
     3. 之后 `PackCommand.task` 已置 `None`，ERP 锁正常释放，本机立即可接新远程单或跑手动打包！
   - （关键检查）在 `AutoPackOrchestrator.cancel()` 中保持 **`completed.emit(...)` 先于 `running_changed.emit(False)`**（现状 L1276 → L1277 顺序正确），保证 `pack.event` 终态先落盘再发 `busy=false`。

> [!NOTE]
> `PackExecutor` 仍可通过 `_finished` 检测暂停后取消的 `result["trigger"]` 与 `result["unattended"]`，确认**远程任务取消绝不触发手动 `machine.alert`**。

---

## 4. 任务层级拆分与执行计划

> 严格遵循项目开发任务规划规范，按顶层阶段 `A1`～`A5` 与层级子编号拆分。**当前全部任务均待用户审阅确认后方可执行编码。**

### A1：跨团队契约与核心策略冻结

- **A1-1：与云天明 Bot / ERP 侧评审对接文档**
  - **依据**：提交 [HANDOFF_ERP_SVN_CONFLICT_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_SVN_CONFLICT_ALERT.md) 评审。
  - **确认点**：冲突中断语义（`PAUSED` / `interrupted` vs `FAILED` / `failed`）、`pack.event.reason` 放行字符与长度、统一 `event / machine.alert` 新增 `alert_type: "svn_conflict"` 字段集、路由策略 `prefer_prod`、冷却窗口 `300s`。
  - **验收标准**：各方对契约无阻断异议。

- **A1-2：核对与磁盘告警方案的共享基础设施衔接**
  - **依据**：对照 [DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md)。
  - **确认点**：确认实施顺序（合并一次提交还是分两次推送，以确定最终插件版本号）；确认共用 `PackExecutor.finished_detail(str, str, str)`、`PackExecutor.machine_alert(dict)` 与 `plugins/remote_sdk/alerts.py`（`MachineAlertReporter`）。
  - **验收标准**：两项功能不产生重复信号、重复 topic 或重复冷却器。

- **A1-3：冻结冲突脱敏规范与状态机边界**
  - **内容**：确认冲突相对路径截断长度（`80`）、`reason` 展示条数上限（`5`）、`conflict_files` 数组上限（`10`）、总摘要上限（`240`）、纯 `!` 缺失文件在 `unattended` 下的处理策略、旧配置显式 `false` 的迁移策略。
  - **验收标准**：第 7 节决策点全部明确。

### A2：`auto_pack` 默认策略与步骤 3 同步改造

- **A2-1：将 `project_pull_only` 默认值统一改为 `True`**
  - **文件**：`plugins/auto_pack/models.py`、`plugins/auto_pack/config_store.py`、`plugins/auto_pack/page.py`、`plugins/auto_pack/executor.py`
  - **改动点**：按 3.1 节表格逐项修改默认值与 Tooltip 文案；保留 `decide_project_sync(state, *, pull_only: bool = False)` 纯函数签名默认值不变。
  - **依赖**：`A1-3`。
  - **验收标准**：新建配置、默认预设初始值、UI 初始状态、远程 `executor.prepare()` 及缺失键的旧 JSON 均默认 `project_pull_only=True`。

- **A2-2：改造 `orchestrator.py` 步骤 3 放宽 `unattended` 对普通 `local_changes` 的硬拦截**
  - **文件**：`plugins/auto_pack/orchestrator.py`
  - **改动点**：
    - 放宽 L642 拦截条件：当 `cfg.unattended` 时，仅对 `not checked`、`ok=False`、`locked`、`incomplete`、`conflicts` 执行前置拦截；普通 `local_changes` 交由 `decide_project_sync({**state, **checked}, pull_only=pull_only)` 处理，直接 `svn update` 并继续后续步骤；
    - 保留 L603-L609 目录完整性校验与 L628-L635 SVN URL 一致性校验（顺带加固 `stdout.decode("utf-8", errors="replace")` 及空 `exe` 防护）；
    - 按 `A1-3` 结论处理 `unattended` 下纯 `!` 缺失文件（默认跳过自动 `slim_restore`，避免静默 `revert`）；
    - `svn.log` 补充记录 `pull_only` 与 `remote_updates` 数量。
  - **依赖**：`A2-1`。
  - **验收标准**：远程 `unattended` 模式在 `local_changes=16, conflicts=0` 且 `pull_only=True` 时不再触发 L642 暂停，有远端更新直接拉取并继续步骤 4；无更新直接通过；`locked` / `incomplete` / URL 不一致仍安全拦截。

- **A2-3：完善步骤 3 冲突检测收口与结构化结果**
  - **文件**：`plugins/auto_pack/orchestrator.py`（`plugins/vcs_manager/__init__.py` 仅作只读核查，预期不改动）
  - **改动点**：
    - 新增 `_build_svn_conflict_summary()` 与 `_abort_on_svn_conflict()`，覆盖检查阶段冲突、`svn update` 返回冲突、`post_check` 冲突、以及 `update_svn_repo` 非零退出（非取消非超时）时的轻量复检兜底；
    - 仅取相对路径 `path`（丢弃 `full_path`），执行脱敏与截断，生成包含**项目名 + 冲突数 + 前 5 条文件摘要**的中文原因；
    - 将脱敏 `conflicts`、`conflict_count`、`sync_stage`、`project_name` 写入步骤 3 `result` 字典，并按 `A1-3` 结论设置 `PAUSED`（默认推荐）或 `FAILED`。
  - **依赖**：`A2-2`。
  - **验收标准**：检查阶段与 `svn update` 后任一冲突均立即中断（不进入步骤 4+），且 `result["message"]` 与 `steps[3]["result"]` 包含完整脱敏冲突摘要。

- **A2-4：确认 `_finish()` 补齐 `trigger`、`unattended` 及 `run_id`**
  - **文件**：`plugins/auto_pack/orchestrator.py`
  - **改动点**：若磁盘告警 `A2-1` 已先合入则直接复用；否则同步在 `_finish()` 返回字典中增加 `trigger`（`manual` / `remote` / `diagnostic`）、`unattended`、`run_id`、`project_name`、`preset_name`、`preset_id`、`pack_mode`。
  - **依赖**：`A1-2`。
  - **验收标准**：三种触发来源的 `completed` 信号可被 `PackExecutor` 精确区分。

### A3：无人值守暂停锁死 Bug 修复与 UI 解困改造

- **A3-1：重构 `AutoPackOrchestrator` 暂停态、取消竞态与解困接口**
  - **文件**：`plugins/auto_pack/orchestrator.py`
  - **改动点**：
    - 增加 `_is_last_unattended()`、`_paused_step`、`_terminal_emitted_for_run` 防护（彻底杜绝 `_last_config is None` 的 `AttributeError`）；
    - 修复 `cancel()` 与 `_thread_finished()` 竞态：在 `_thread_finished()` 中检查 `self.paused and self.cancel_event.is_set()`，补发终态 `failed`（含 `interrupted_step`、`trigger`、`unattended`）并清零 `self.paused` 与 `self.pipeline`（防重复发终态）；
    - 暂停态 `cancel()` 补齐 `interrupted_step`、`trigger`、`unattended` 并清理 `self.pipeline`；
    - 新增显式受控解困方法 `abort_paused_remote(reason=...) -> bool`；
    - 保持 `start()` 对 `running` / `thread is not None` 及未取消 `paused_remote` 的硬互斥，保证并发安全与 `completed` 先于 `running_changed(False)` 的严格顺序。
  - **依赖**：`A2-4`。
  - **验收标准**：无竞态永久锁死；取消暂停中的远程任务后立即发射终态 `failed` 与 `busy_changed(False)`，且随后 `start()` 立即可正常启动手动或新远程任务。

- **A3-2：修复 `AutoPackPage` 按钮同步、预重置假死与挂起提示引导**
  - **文件**：`plugins/auto_pack/page.py`
  - **改动点**：
    - 新增单一真源 `_sync_action_buttons()`，在 `_running_changed()`、`refresh_presets()`、`refresh_profiles()`、`_completed()`、`_select_config()` 中统一调用，消除切页切回时 `refresh_presets()` 误亮按钮 Bug；
    - 远程任务暂停时，更新按钮文案（「继续远程任务 / 取消远程任务」）并在顶部状态卡给出清晰操作指引；
    - 按 `A1-3` 决策实现 `start_pipeline()` / `run_diagnostic()` 解困流程（推荐：遇挂起远程任务时弹窗询问“是否先取消远程任务（将向 ERP 回报失败）并开始手动打包？”，确认后先 `abort_paused_remote()` 再启动）；
    - 修复 `start_pipeline()`、`run_diagnostic()`、`continue_pipeline()` 预 reset 流程图的顺序，全部检查控制器返回值，返回 `False` 时绝不将 UI 卡死在「启动中」；
    - 暂停态 `continue_pipeline()` 补齐状态卡片更新、失败弹窗与返回值检查。
  - **依赖**：`A3-1`。
  - **验收标准**：无人值守暂停后切页往返，按钮状态与提示一致；用户无论选择「继续远程任务」「取消远程任务」还是「点击开始打包→确认切换手动」，均无需重启 UUL 即可恢复正常操作。

### A4：冲突双端告警接入（`auto_pack` + `remote_sdk`）

- **A4-1：在 `PackExecutor` 接入冲突 `machine_alert` 构造与 `finished_detail` 透传**
  - **文件**：`plugins/auto_pack/executor.py`
  - **改动点**：
    - 若磁盘告警未合入，同步新增 `finished_detail = Signal(str, str, str)` 与 `machine_alert = Signal(dict)` 及脱敏截断函数；
    - 新增 `_build_svn_conflict_alert_payload(result)`：仅在 `trigger == "manual"`、`interrupted_step == StepId.PROJECT_SYNC`、`status in {"paused", "failed"}` 且存在非空 `conflicts` 时构造 `alert_type="svn_conflict"` 字典（`conflict_count`、`conflict_files`、`conflict_truncated`、`sync_stage`、`summary`、`project_name` 等）并发射 `machine_alert`；
    - 远程派单冲突时通过 `finished_detail` 透传真实冲突中文摘要，**不发射** `machine_alert`。
  - **依赖**：`A1-2`、`A2-3`、`A3-1`。
  - **验收标准**：手动冲突发 `machine_alert`；远程冲突发 `finished_detail` 不发 `machine_alert`；诊断模式与非冲突暂停不发 `svn_conflict`。

- **A4-2：`remote_sdk` 适配 `svn_conflict` 冷却指纹与理由透传**
  - **文件**：`plugins/remote_sdk/commands/pack.py`、`plugins/remote_sdk/alerts.py`、`plugins/remote_sdk/service.py`
  - **改动点**：
    - `commands/pack.py`：若磁盘告警未合入，接入 `finished_detail`（兼容回退 `finished`）与纯标准库 `sanitize_reason()`（`<= 240` 字符）；透传冲突 `interrupted.reason`（或 `failed.reason`）；
    - `alerts.py`：在 `MachineAlertReporter` 中支持 `alert_type="svn_conflict"` 的冷却键计算（基于 `(channel_id, "svn_conflict", project_key, conflict_fingerprint)`）与字段校验（`conflict_count`、`conflict_files`），复用统一 `prefer_prod` 路由、`SendResult.accepted` 检查与未连接/断线静默降级；
    - `service.py`：确保 `on_machine_alert()` 执行双防重门禁（`not self.closed` 且 `not (self.pack and self.pack.task)`），并在 `close()` 中完整断开信号。
  - **依赖**：`A1-2`、`A4-1`。
  - **验收标准**：零跨插件硬导入；`remote_bridge` 未连接/异常时本地打包正常弹冲突提示无报错；冲突文件列表变化能突破冷却立即告警，相同冲突 5 分钟内不刷屏。

### A5：测试、回归验证、版本同步与联调验收

- **A5-1：更新受影响既有测试并补充全链路单元测试**
  - **文件**：`tests/test_auto_pack_plugin.py`、`tests/test_auto_pack_diagnostics.py`、`tests/test_remote_sdk.py`（及视需要新增 `tests/test_autopack_svn_conflict_alert.py`）
  - **需同步检查的既有测试**：
    - `tests/test_auto_pack_plugin.py` L945：`self.assertFalse(page.project_pull_only_check.isChecked())` → 更新为 `assertTrue`（并新增显式取消勾选后仍拦截 `local_changes` 的验证）；
    - `tests/test_remote_sdk.py` L210-L222 `test_modified_working_copy_never_reverted`：根据 `A1-3` 对纯 `!` 缺失文件的决策确认保留断言或更新用例，并**新增**普通 `local_changes`（如 `status='M'`）+ `remote_updates` 在 `unattended=True` 下直接 `update` 续跑成功的测试。
  - **新增覆盖用例清单**：
    1. 默认值：`PipelineConfig()`、`default_config_values()`、UI 复选框、缺失键旧 JSON、`executor.prepare()` 均默认 `project_pull_only=True`；
    2. 步骤 3 远程 `unattended`：有 `local_changes` + `remote_updates`（无冲突无锁）→ 直接 `svn update` 并进入步骤 4；有 `local_changes` 无远端更新 → 直接 `ready` 继续；`locked` / `incomplete` / URL 不一致 → 仍拦截；
    3. 冲突中断（检查阶段 / `update` 返回冲突 / `update` 非零退出复检）：均立即中断不进入步骤 4，摘要含项目名、冲突数、前 5 条相对路径（无 `full_path`）；
    4. 远程冲突透传：`pack.event` `interrupted.reason`（或 `failed.reason`）含真实脱敏冲突摘要，且**不触发** `machine.alert`；
    5. 手动冲突告警：发送 `event / machine.alert`（`alert_type="svn_conflict"`、`conflict_count`、`conflict_files`、`conflict_truncated`、`sync_stage`、`machine_id`、`hostname`）；超 10 条截断；含 URL/Token 路径脱敏；
    6. 降级与冷却：未连接/断线/`SendResult(accepted=False)`/抛异常时静默降级不写冷却；同冲突 300s 冷却抑制，换冲突文件集立即放行；诊断模式不发告警；
    7. **锁死 Bug 回归**：
       - 模拟远程任务暂停 → 调用 `refresh_presets()`（模拟切页切回）→ 按钮与状态卡保持挂起指引态，不错误点亮；
       - 模拟远程任务暂停 → 用户点「开始打包」并确认取消切换 → 先发 `failed` 终态 + `busy_changed(False)`，再成功启动手动打包；取消对话框则保持挂起态；
       - 模拟 `_completed(paused)` 后、`_thread_finished()` 前调用 `cancel()` 竞态 → `_thread_finished()` 必须清零 `paused`、补发唯一 `failed` 终态并释放 `busy`；
       - 模拟 `_last_config=None` 且 `paused=True` 不抛 `AttributeError`；
       - 模拟 `start()` 返回 `False` 时 UI 不清空流程图、不卡在「启动中」；
       - 模拟暂停态取消后点「从当前步继续」不误入 `unattended` 死分支；
       - 模拟双连并发抢锁：线程运行中 `start()` 与 `try_start()` 均严格返回 `False`。
  - **依赖**：`A2`、`A3`、`A4`。

- **A5-2：使用 `.conda` 环境运行回归测试集**
  - 运行：`test_auto_pack_decision.py`、`test_auto_pack_plugin.py`、`test_auto_pack_diagnostics.py`、`test_auto_pack_svn_sync_guard.py`、`test_remote_sdk.py`、`test_remote_bridge_plugin.py`、`test_remote_bridge_transport.py`、`test_plugins.py`、`test_plugin_versions.py`。
  - **验收标准**：上述测试全部通过（若存在与本次无关的历史 UI 测试失败须如实列出说明）。

- **A5-3：同步插件版本号、README 与交接文档**
  - 按项目独立版本管理规则，在准备提交推送远端前同步更新 `auto_pack` 与 `remote_sdk` 的 `__init__.py`、`README.md`（若与磁盘告警合并推送则 `auto.pack 1.15 → 1.16`、`remote.sdk 1.2 → 1.3`；若分批推送则分别再 `+0.1`），并回填 [REMOTE_SDK_DEV_HANDOFF.md](file:///e:/UltraUnrealLauncher/docs/REMOTE_SDK_DEV_HANDOFF.md)。

- **A5-4：协同 ERP DEV 环境联调验收**
  - 对照 [HANDOFF_ERP_SVN_CONFLICT_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_SVN_CONFLICT_ALERT.md) 第 6 节验收清单，逐项验证：远程带普通本地改动直接拉取打包、远程冲突告警、手动冲突告警、冷却防刷屏、断线降级、暂停后切换/取消/手动重跑无需重启 UUL。

---

## 5. 预计改动文件清单

| 文件路径 | 操作类型 | 所属任务 | 说明 |
| --- | --- | --- | --- |
| `plugins/auto_pack/models.py` | 修改 | A2-1 | `PipelineConfig.project_pull_only` 默认改为 `True` |
| `plugins/auto_pack/config_store.py` | 修改 | A2-1 | `default_config_values()["project_pull_only"]` 默认改为 `True` |
| `plugins/auto_pack/orchestrator.py` | 修改 | A2-2/A2-3/A2-4/A3-1 | 放宽 L642 拦截、统一冲突中断摘要与兜底复检、补 `trigger`/`unattended`、修复暂停锁死与竞态、新增 `abort_paused_remote()` |
| `plugins/auto_pack/executor.py` | 修改 | A2-1/A4-1 | `prepare()` 显式开启 `project_pull_only=True`；新增/复用 `finished_detail`、`machine_alert` 并构造 `svn_conflict` 载荷 |
| `plugins/auto_pack/page.py` | 修改 | A2-1/A3-2 | 复选框默认勾选与 Tooltip 更新；`_sync_action_buttons()` 统一管控；返回值检查防假死；远程暂停态引导与确认解困 |
| `plugins/auto_pack/__init__.py` | 修改 | A5-3 | 同步递增 `PluginInfo.version` |
| `plugins/auto_pack/README.md` | 修改 | A5-3 | 同步版本与更新日志 |
| `plugins/remote_sdk/commands/pack.py` | 修改 | A4-2 | 透传脱敏冲突摘要（兼容回退 `finished`） |
| `plugins/remote_sdk/alerts.py` | 新增/修改 | A4-2 | 复用统一 `MachineAlertReporter`，支持 `svn_conflict` 指纹冷却与字段校验 |
| `plugins/remote_sdk/service.py` | 修改 | A4-2 | 绑定 `machine_alert`、防双发门禁、`close()` 断连 |
| `plugins/remote_sdk/__init__.py` | 修改 | A5-3 | 同步递增 `PluginInfo.version` |
| `plugins/remote_sdk/README.md` | 修改 | A5-3 | 同步版本与更新日志 |
| `tests/test_auto_pack_plugin.py`、`tests/test_remote_sdk.py` 等 | 修改/新增 | A5-1 | 适配新默认值并补充需求 (1)~(5) 全量回归用例 |
| `docs/REMOTE_SDK_DEV_HANDOFF.md` | 修改 | A5-3 | 交付后回填变更与验证结论 |
| `plugins/remote_bridge/*`、`plugins/vcs_manager/*`、`plugins/oss_publisher/*`、`launcher/*` | **不改动** | — | 既有通信与 VCS 能力已满足需求 |

---

## 6. 跨插件耦合与规范检查清单

- [ ] `plugins/auto_pack/` 内零 `import plugins.remote_sdk` / `import plugins.remote_bridge` / `import plugins.vcs_manager`。
- [ ] `plugins/remote_sdk/` 内零 `import plugins.auto_pack` / `import plugins.remote_bridge`（脱敏函数仅用标准库）。
- [ ] 所有跨插件能力仅通过 `PluginContext.get_service(...)` 与 Qt 信号交互。
- [ ] 不修改主程序、`launcher/`，不新增菜单扩展点或 UI 表格（不涉及 `QHeaderView.Interactive` 列宽变更）。
- [ ] 可选依赖（`remote.sdk`、`remote.bridge`、`vcs.checker`）缺失、禁用或断线时无报错、不阻塞。
- [ ] `SDK.close()` 完整断开所有信号，无重复绑定、无卸载泄漏。
- [ ] 冲突路径绝不透传绝对路径（`full_path`），摘要严格脱敏并 `<= 240` 字符。
- [ ] 远程任务取消或冲突切换手动时，严格保证先发终态 `failed` 再发 `busy=false`。
- [ ] 所有 Python 调用与测试均使用项目 `.conda` 环境运行。

---

## 7. 待用户审阅确认的决策点

请在审阅后确认以下设计选择（如全部同意可直接回复“确认执行”）：

1. **SVN 冲突的中断策略（需求 3）**：默认推荐 **方案 A（`NodeStatus.PAUSED` + 远程 `interrupted`）**，保护冲突现场、防止新任务覆盖，操作员可解决后点「继续远程任务」或点「取消远程任务」释放机器。是否采用方案 A？（还是改为 `FAILED` / `failed` 立即释放任务锁？）
2. **远程任务暂停时，用户手动点击「一键开始打包」的交互（需求 5）**：推荐 **保留按钮可点击并弹窗二次确认**（“当前有挂起的远程任务，是否先取消该远程任务（向 ERP 回报失败）并改用手动打包？”），兼顾防误操作与一键解困。是否接受？（另一种方案是禁用「一键开始打包」，要求先手动点「取消远程任务」再点打包。）
3. **旧配置中显式保存的 `"project_pull_only": false`（需求 1）**：默认推荐 **保留用户显式保存值，仅对默认值、新建配置、默认预设初始值、缺失字段与远程 `unattended` 强制默认 `True`**。还是希望做一次性迁移把已有配置文件全部改为 `True`？
4. **远程 `unattended` 遇纯 `!`（missing）缺失文件（需求 2）**：为遵守“不静默 `revert` 丢弃本地修改”原则并保持 `test_modified_working_copy_never_reverted` 安全语义，推荐 **`unattended` 下跳过自动 `slim_restore`（仍暂停提示人工核查），仅对普通本地改动直接 `update` 续跑**。是否同意？
5. **是否同步覆盖步骤 1（外部仓库）冲突告警**：一期建议**仅覆盖步骤 3（项目仓库）**，避免扩大改动面；协议字段预留 `step_id` / `step` / `repo_name` 供后续平滑扩展。是否接受？
6. **主动告警路由与冷却参数（需求 4）**：与磁盘告警保持完全一致，默认 **`prefer_prod`**（优先 `figgo_erp_prod`，未连时发 `figgo_erp_dev`）、内存冷却 **`300 秒`（5 分钟）**（按项目 + 冲突文件指纹去重）、**无需 ACK**、一期**不做离线补报**。是否确认？

---

## 8. 确认声明

> **当前状态**：本阶段仅编写了 2 份开发规划与对接文档（本文与 [HANDOFF_ERP_SVN_CONFLICT_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_SVN_CONFLICT_ALERT.md)），**未修改任何业务代码、插件版本号或测试代码**。  
> **执行前提**：请用户审阅本文及第 7 节决策点；**只有在用户明确确认执行后**，才可按 `A1` → `A5` 顺序开始编码与验证。
