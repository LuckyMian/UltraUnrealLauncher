# UUL 开发规划：自动打包 SVN 默认仅拉取、冲突检测收口与无人值守暂停锁死修复

- **文档状态**：**规划完成，待用户审阅确认后方可执行编码**（当前未修改任何业务代码或测试代码）
- **编制日期**：`2026-12-25`
- **文档职责**：聚焦 **UUL 侧 `auto_pack` 内部业务改造**——默认「仅拉取不提交」、放宽远程无人值守普通本地修改拦截、步骤 3 冲突检测收口、以及无人值守暂停后界面锁死 Bug 修复。
  - *注：所有面向云天明 Bot / ERP 的提醒与主动告警改造（`PackExecutor.finished_detail` / `machine_alert` 与 `remote_sdk`）已统一抽离至 [DEV_PLAN_AUTOPACK_BOT_ALERTS_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_BOT_ALERTS_UUL.md)。*
  - *注：工作副本 `locked` / `incomplete` 的进程清理与仓库根目录 `svn cleanup` 改造见 [DEV_PLAN_AUTOPACK_SVN_LOCK_CLEANUP_AND_PROC_KILL_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_SVN_LOCK_CLEANUP_AND_PROC_KILL_UUL.md)。*
- **关联事故记录**：
  - `2026-12-21`（`run_id=39c835bf...`、`1bcf2114...`）与 `2026-12-23 21:45:57`（`run_id=59c271af...`，远程无人值守 `unattended=true`，`local_changes=16, conflicts=0`），因步骤 3 硬拦截报 `"请检查 SVN 状态及本地修改后继续：本地修改"` 暂停；随后出现暂停后手动点自动打包无效、只能重启 UUL 的故障。
- **涉及插件及版本规划**：`plugins/auto_pack/`（`1.15` → **`1.16`**，与其余两份 UUL 规划合并推送计为一次版本更新）；`plugins/vcs_manager/`、`plugins/remote_bridge/` 本规划不改动。

---

## 1. 现状根因分析

| 问题项 | 现状行为与根因 | 精确代码位置 |
| --- | --- | --- |
| **(1) 默认未开启「仅拉取不提交」** | `project_pull_only` 在模型、默认配置工厂、UI 复选框、配置回填兜底与远程 `prepare()` 中全部默认为 `False`。 | [models.py L244](file:///e:/UltraUnrealLauncher/plugins/auto_pack/models.py#L244)、[config_store.py L60](file:///e:/UltraUnrealLauncher/plugins/auto_pack/config_store.py#L60)、[page.py L264](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L264)、[L479](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L479)、[executor.py L46](file:///e:/UltraUnrealLauncher/plugins/auto_pack/executor.py#L46) |
| **(2) 远程无人值守硬拦截普通本地改动** | `orchestrator.py` 在 `cfg.unattended` 分支对 `local_changes` / `not clean` 无条件 `PAUSED` 并 `return`，完全绕过 `decide_project_sync(state, pull_only=pull_only)`。 | [orchestrator.py L642-L652](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L642-L652) |
| **(3) 冲突检测分散且缺复检兜底** | 检查阶段与 `svn update` 后冲突分散处理，未输出结构化相对路径结果；`vcs_manager` 在 `svn update` 非零退出时直接返回 `conflicts: []`，缺少轻量复检兜底。 | [decision.py L128-L129](file:///e:/UltraUnrealLauncher/plugins/auto_pack/decision.py#L128-L129)、[orchestrator.py L731-L742](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L731-L742)、[vcs_manager L461](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L461) |
| **(4) 无人值守暂停后锁死须重启 UUL** | 由 **1 个硬拦截 + 5 个叠加缺陷/竞态** 引起（见 1.1 节）。 | [orchestrator.py L1224-L1292](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L1224-L1292)、[page.py L723-L725](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L723-L725)、[L954-L994](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L954-L994)、[L1232-L1294](file:///e:/UltraUnrealLauncher/plugins/auto_pack/page.py#L1232-L1294) |

### 1.1 暂停锁死 6 处 Bug 清单
1. **硬拦截缺解困出口**（`orchestrator.py L1225`）：线程退出后仍因 `self.paused and self._last_config.unattended` 锁死 `start()`。
2. **`refresh_presets()` 误亮按钮**（`page.py L723-L725`）：切页切回触发 `showEvent()` → `refresh_presets()` 时未检查 `self.orchestrator.paused`，把「一键开始打包」错误点亮。
3. **预重置 UI 且吞掉 `False` 返回值**（`page.py L954-L993`）：点击按钮后先清空流程图并置「启动中」，`orchestrator.start()` 静默返回 `False` 后既不提示也不回滚，界面永久假死。
4. **`cancel()` 与 `_thread_finished()` 死锁竞态**（`orchestrator.py L1270-L1292`）：`_completed()` 置 `paused=True` 后、`self.thread` 置 `None` 前调用 `cancel()`，L1274 不命中且 `_thread_finished()` 未检查 `cancel_event`，导致 `paused` 与 `busy` 永久为 `True`，ERP 永不收 `failed` 终态。
5. **暂停态 `cancel()` 字段残缺与上下文残留**（`orchestrator.py L1274-L1277`）：缺 `interrupted_step` / `trigger` / `unattended`，且未清理 `self.pipeline`，导致后续误点「继续」又静默失败。
6. **空指针隐患与缺操作指引**：多处未防护 `_last_config is None`；无人值守暂停后既无弹窗也无顶部状态卡操作提示。

---

## 2. 总体技术方案

### 2.1 默认开启「项目仓库仅拉取不提交」
- 将 `PipelineConfig.project_pull_only`、`default_config_values()["project_pull_only"]`、`page.py` 复选框初始态与 `_apply_config_dict()` 兜底、`PackExecutor.prepare()` 统一改为 **`True`**，并同步更新复选框 Tooltip。
- 保留纯函数 `decide_project_sync(state, *, pull_only: bool = False)` 签名默认值不变（兼容显式策略与既有单测）；历史 `auto_pack.json` 中显式写入 `false` 的旧配置默认保留（缺省键自动为 `True`）。

### 2.2 远程无人值守与本地一致执行「仅拉取不提交」
- 改造 `orchestrator.py` 步骤 3（L603-L751），使 `unattended` 与本地共用 `decide_project_sync(..., pull_only=pull_only)`：
  - **保留安全护栏**：目录非空缺 `.svn`/`.uproject` 拦截、SVN URL 一致性校验（顺带加固 `stdout.decode("utf-8", errors="replace")` 与空 `exe` 防护）、检查失败/超时拦截。
  - **与锁清理规划统一口径**：`unattended` 遇到 `locked` / `incomplete` 时，统一接入 [SVN 锁清理文档](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_SVN_LOCK_CLEANUP_AND_PROC_KILL_UUL.md) 的进程清理 + 仓库根目录 `svn cleanup`（清理成功继续更新打包，失败立即置 `FAILED`）。
  - **放宽普通 `local_changes`**：`pull_only=True` 且无冲突/无锁时，有远端更新直接 `svn update` 继续步骤 4+；无远端更新直接 `SUCCESS` 继续打包；`svn.log` 补充记录 `pull_only` 与 `remote_updates` 数量。
  - **纯 `!`（missing）文件保护**：为遵守“不静默 `revert` 丢弃本地修改”原则并兼容 `test_modified_working_copy_never_reverted`，`unattended=True` 下跳过自动 `slim_restore`（遇纯 `!` 缺失文件暂停保护现场）。

### 2.3 步骤 3 冲突检测收口与结构化结果产出
- 统一封装 `_abort_on_svn_conflict(step, conflicts, *, sync_stage, project_name)`，覆盖 3 处路径：
  1. 检查阶段 `checked["conflicts"]` 非空（`sync_stage="pre_update_check"`）；
  2. `svn update` 返回 `conflicts` 或 `post_check` 检出 `conflicts`（`sync_stage="post_update"`）；
  3. `svn update` 非零退出（非取消非超时）时，在 `orchestrator.py` 补一次轻量 `inspect_svn_repo(root, include_remote=False)` 兜底复检，检出冲突即归类为冲突中断。
- **中断策略（默认推荐方案 A）**：置为 `NodeStatus.PAUSED`（对应远程 `interrupted`，保持 `busy=True` 保护现场，配合 2.4 节支持继续或取消释放锁；若需立即释放锁可切为 `FAILED`）。
- **结构化脱敏输出**：仅取相对路径 `path`（绝不用 `full_path`，单条 `<= 80` 字符），生成含项目名、冲突总数与前 `5` 条文件摘要的中文 `message`（`<= 240` 字符），并在步骤 3 `result` 写入 `conflicts`（最多 10 条脱敏相对路径对象）、`conflict_count`、`conflict_truncated`、`sync_stage`、`project_name`，直接供 [统一提醒文档](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_BOT_ALERTS_UUL.md) 消费。

### 2.4 无人值守暂停锁死修复与状态机重构

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> RunningManual: start(manual)
    Idle --> RunningRemote: start(remote)
    RunningManual --> Idle: 完成 / 取消
    RunningManual --> PausedManual: 暂停
    PausedManual --> RunningManual: continue / start 覆盖
    PausedManual --> Idle: cancel()
    RunningRemote --> Idle: 完成 -> 回报 completed/failed + busy=False
    RunningRemote --> PausedRemote: 暂停 -> 回报 interrupted + busy=True
    PausedRemote --> RunningRemote: continue_current()
    PausedRemote --> Idle: cancel() -> 回报 failed + busy=False
    PausedRemote --> RunningManual: 弹窗确认先 abort_paused_remote()<br/>(先发 failed + busy=False -> 再启动手动)
```

1. **`orchestrator.py`**：
   - 新增 `_is_last_unattended()`、`_paused_step`、`_terminal_emitted_for_run` 防护（消除 `None` 空指针与重复发终态）。
   - 修复 `cancel()` / `_thread_finished()` 竞态：`_thread_finished()` 检测到 `self.paused and self.cancel_event.is_set()` 时清零 `paused` 与 `pipeline`、补发唯一终态 `failed`（严格保证 `completed.emit` 先于 `running_changed.emit(False)`，让 ERP 先落盘终态再收 `busy=false`）。
   - 新增显式解困方法 `abort_paused_remote(reason=...) -> bool`；底层 `start()` 仍保持并发互斥与防静默覆盖。
2. **`page.py`**：
   - 抽取单一真源 `_sync_action_buttons()`，在 `_running_changed()`、`refresh_presets()`、`refresh_profiles()`、`_completed()`、`_select_config()` 中统一调用，彻底消除切页误亮按钮。
   - 远程任务暂停时，文案切换为「继续远程任务 / 取消远程任务」并在顶部状态卡展示操作指引；点击「一键开始打包」时弹窗确认“是否先取消远程任务（向 ERP 回报失败）并改用手动打包？”，点“是”则原子执行 `abort_paused_remote()` 后立即启动手动打包。
   - `start_pipeline()`、`run_diagnostic()`、`continue_pipeline()` 全部先检查控制器返回值，返回 `False` 时不清空流程图、不卡在「启动中」并弹明确提示。

---

## 3. 任务层级拆分与执行计划

> 当前全部任务均待用户审阅确认后方可执行编码。

- **A1：策略冻结**
  - **A1-1**：确认第 5 节决策点（冲突 `PAUSED` vs `FAILED`、暂停时点击「开始打包」交互、旧配置显式 `false` 策略、纯 `!` 缺失文件策略、一期仅覆盖步骤 3）。
- **A2：默认「仅拉取不提交」与步骤 3 冲突收口**
  - **A2-1**（`models.py`、`config_store.py`、`page.py`、`executor.py`）：`project_pull_only` 默认统一改为 `True` 并更新 Tooltip。
  - **A2-2**（`orchestrator.py`）：放宽 `unattended` 对普通 `local_changes` 的硬拦截，统一走 `decide_project_sync(..., pull_only=pull_only)`；保留 URL 校验与纯 `!` 保护；加固 `decode` 编码与 `svn.log` 统计。
  - **A2-3**（`orchestrator.py`）：实现 `_abort_on_svn_conflict()`（含 `update` 非零退出轻量复检兜底）与脱敏结构化结果落盘。
- **A3：暂停锁死修复与 UI 解困**
  - **A3-1**（`orchestrator.py`）：修复 `cancel()` / `_thread_finished()` 竞态、补全取消字段与 `_is_last_unattended()` 防护、新增 `abort_paused_remote()`。
  - **A3-2**（`page.py`）：新增 `_sync_action_buttons()`、远程暂停指引、弹窗确认切换手动打包、以及全路径返回值检查防假死。
- **A4：测试与回归验证**
  - **A4-1**（`tests/test_auto_pack_plugin.py`、`tests/test_remote_sdk.py` 等）：更新 `test_auto_pack_plugin.py L945` 默认值断言，补充普通本地修改自动拉取、3 处冲突检测收口、切页 `refresh_presets()` 不误亮、竞态取消必发唯一 `failed` + `busy=false`、弹窗确认切换手动打包及 `start()` 返回 `False` 不假死用例。
  - **A4-2**：使用项目 `.conda` 环境运行 `test_auto_pack_*.py`、`test_remote_sdk.py`、`test_plugins.py`、`test_plugin_versions.py`。

---

## 4. 预计改动文件清单

| 文件路径 | 操作 | 所属任务 | 说明 |
| --- | --- | --- | --- |
| `plugins/auto_pack/models.py` | 修改 | A2-1 | `PipelineConfig.project_pull_only = True` |
| `plugins/auto_pack/config_store.py` | 修改 | A2-1 | `default_config_values()["project_pull_only"] = True` |
| `plugins/auto_pack/executor.py` | 修改 | A2-1 | `prepare()` 显式传入 `project_pull_only=True` |
| `plugins/auto_pack/orchestrator.py` | 修改 | A2-2/A2-3/A3-1 | 放宽 L642 拦截、冲突检测收口与结构化输出、暂停竞态修复与 `abort_paused_remote()` |
| `plugins/auto_pack/page.py` | 修改 | A2-1/A3-2 | 复选框默认值、`_sync_action_buttons()`、远程暂停引导、解困弹窗与返回值检查 |
| `tests/test_auto_pack_plugin.py` 等 | 修改/新增 | A4-1 | 默认值适配及拉取/冲突/锁死全量回归测试 |

---

## 5. 待用户审阅确认的决策点

1. **SVN 冲突中断策略**：推荐 **方案 A（`NodeStatus.PAUSED` / 远程 `interrupted`）**，保持 `busy=True` 保护现场，可继续或取消释放锁；是否采用？（或改 `FAILED` 立即释放锁？）
2. **远程暂停时点击「一键开始打包」的交互**：推荐 **保留可点击并弹窗二次确认**（先取消远程任务回报 `failed` 再启动手动打包），兼顾一键解困与防误操作。是否接受？
3. **历史 `auto_pack.json` 中显式保存的 `"project_pull_only": false`**：推荐 **保留用户显式配置**（仅默认值、新建配置、缺失键与远程 `unattended` 默认 `True`），不做强制覆写。是否同意？
4. **远程 `unattended` 遇纯 `!`（missing）缺失文件**：推荐 **跳过自动 `slim_restore`（仍暂停保护现场）**，仅对普通修改 `M`/`?`/`A` 直接 `update` 续跑。是否同意？
5. **是否覆盖步骤 1（外部仓库）冲突**：一期推荐 **仅覆盖步骤 3（项目仓库）**，字段预留后续扩展。是否接受？
