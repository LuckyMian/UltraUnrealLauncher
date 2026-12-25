# UUL 开发规划：SVN 工作副本锁死（E720005 / E155037）清理、中断进程清理与双端告警

- **文档状态**：**规划完成，待用户审阅确认后方可执行编码**（当前未修改任何业务代码、插件版本号或测试代码）
- **编制日期**：`2026-12-25`
- **关联事故日志**（实测来自本机 `logs/auto_pack/`）：
  - `2026-12-24T13:13:46+08:00` → **`13:14:31+08:00`**（`run_id=f9b97349a0214988bf4674b52651066a`，项目 `WH_BYBinJiangYuan`，`unattended=false` 本地手动，耗时 `44.547s`）：
    - `svn.log`：`ok=true, clean=false, local_changes=17, conflicts=0, locked=false, incomplete=false, returncode=0`；
    - `result.json`（步骤 3 失败）：
      - `svn: E155009: Failed to run the WC DB work queue associated with 'E:\WH_BYBinJiangYuan\Content\WH_UI\Page', work item 19999 (file-install Content/WH_UI/WBP_TextRoll.uasset 1 0 1 1)`
      - `svn: E720005: Can't move 'E:\WH_BYBinJiangYuan\.svn\tmp\svn-D06DFB98' to 'E:\WH_BYBinJiangYuan\Content\WH_UI\WBP_TextRoll.uasset': 拒绝访问。`
      - `svn: E200042: Additional errors:`
      - `svn: E155009: Failed to run the WC DB work queue associated with 'E:\WH_BYBinJiangYuan\Plugins\VaRestPlugin\Config', work item 19999 (file-install Content/WH_UI/WBP_TextRoll.uasset 1 0 1 1)`
      - `svn: E720005: Can't move 'E:\WH_BYBinJiangYuan\.svn\tmp\svn-D2099BBF' to 'E:\WH_BYBinJiangYuan\Content\WH_UI\WBP_TextRoll.uasset': 拒绝访问。`
  - `2026-12-24T13:16:32+08:00` → **`13:16:48+08:00`**（`run_id=bf937af3dfac4582b4914075a19e5043`，项目 `WH_BYBinJiangYuan`，`unattended=false` 本地手动，耗时 `16.047s`）：
    - `svn.log`：`ok=true, clean=false, local_changes=7, conflicts=0, locked=true, incomplete=true, returncode=0`；
    - `task.log`：`13:16:35.010` 输出 `WARNING 检测到工作副本不完整或存在锁，先执行 svn cleanup 再续拉 svn update…`；
    - `result.json`（步骤 3 失败）：`svn: E155037: Previous operation has not finished; run 'cleanup' if it was interrupted`（真实 `E155009`/`E720005` 原因被完全掩盖！）。
  - *对照恢复记录*：`2026-12-24T13:19:10+08:00` → `13:33:03+08:00`（`run_id=34c4fab88fb7411ea2a9dfbc22cd3b64`，`unattended=false`）：`svn.log` 显示 `incomplete=true, locked=false, local_changes=2`（占用解除后），`cleanup + svn update` 于 `2.6s` 内完成并顺利完成后续全量编译、打包、发布与瘦身（版本 `1.90`，释放 `109.05 GB`）。
- **涉及模块与插件版本协同**：
  - `launcher/process_utils.py`（纯 OS 级进程扫描与定向安全清理工具，无业务逻辑、不硬编码插件）
  - `plugins/vcs_manager/`（当前 `1.4`）
  - `plugins/auto_pack/`（当前 `1.15`）
  - `plugins/remote_sdk/`（当前 `1.2`）
  - `plugins/remote_bridge/`（当前 `1.4`，**不改动，不升版本号**）
  - `plugins/oss_publisher/`（当前 `1.13`，**一期不改动**；其 `slimming/vcs_backend.py` 中同源丢弃 `cleanup` 返回值的风险单列为可选二期/跨工作区协作项，修改前须按 `AGENTS.md` 先更新并推送 `OSS_DEV_HANDOFF.md`）
  - **版本协同说明**（与前两轮规划共用 `PackExecutor.finished_detail`、`PackExecutor.machine_alert` 与 `remote_sdk/alerts.py`）：
    - 若与磁盘告警、SVN 冲突告警**合并一次提交推送**：`auto.pack` `1.15` → **`1.16`**、`remote.sdk` `1.2` → **`1.3`**、`vcs.manager` `1.4` → **`1.5`**；
    - 若在前两轮推送之后**单独实施推送**：在彼时版本基础上对应插件各自 `+0.1`。
- **配套外部对接文档**：[HANDOFF_ERP_SVN_LOCK_CLEANUP_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_SVN_LOCK_CLEANUP_ALERT.md)（可直接交付云天明 Bot / ERP 侧团队）
- **参考基线文档**：
  - [REMOTE_SDK_DEV_HANDOFF.md](file:///e:/UltraUnrealLauncher/docs/REMOTE_SDK_DEV_HANDOFF.md)（`uul.ws/1.0` / `pack.v1`）
  - [DEV_PLAN_SVN_SYNC_AND_PROCESS_TREE_CLEANUP.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_SVN_SYNC_AND_PROCESS_TREE_CLEANUP.md)（Job Object / 进程树清理基线）
  - [DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md)（统一 `event / machine.alert` 与 `finished_detail` 基线）
  - [HANDOFF_ERP_DISK_SPACE_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_DISK_SPACE_ALERT.md)（ERP 主动告警协议基线）
  - [DEV_PLAN_AUTOPACK_SVN_PULL_AND_CONFLICT_ALERT_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_SVN_PULL_AND_CONFLICT_ALERT_UUL.md)（SVN 冲突与仅拉取协同基线）
  - [HANDOFF_ERP_SVN_CONFLICT_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_SVN_CONFLICT_ALERT.md)（ERP `svn_conflict` 扩展参考）

---

## 1. 问题复盘与现状根因分析

### 1.1 `2026-12-24` 连环失败因果链

```mermaid
flowchart TD
    A["13:13:50 步骤 3 开始<br/>local_changes=17, locked=false, incomplete=false"] --> B["update_svn_repo() 执行 svn update<br/>WC DB work queue item 19999 卡住"]
    B --> C["13:14:31 失败: E155009 / E720005<br/>无法将 .svn/tmp/svn-D06DFB98 移至 WBP_TextRoll.uasset<br/>(拒绝访问: 进程句柄占用或只读属性)"]
    C --> D["13:16:35 重试步骤 3<br/>svn.log: locked=true, incomplete=true"]
    D --> E["orchestrator.py L722 调用 cleanup_svn_repo(root)<br/>静默丢弃返回值（忽略失败!）"]
    E --> F["盲目继续执行 update_svn_repo(root)<br/>vcs_manager L450/L452 同样丢弃 cleanup 返回值"]
    F --> G["13:16:48 抛出误导性错误:<br/>E155037: Previous operation has not finished<br/>(真实 E720005 文件路径完全丢失，且无外部告警)"]
    G --> H["13:19:10 外部占用解除后重试成功<br/>(version 1.90 发布完成)"]
```

### 1.2 精确源码缺陷清单

| 缺陷类别 | 现状问题 | 精确代码位置 |
| --- | --- | --- |
| **丢弃 `cleanup_svn_repo()` 返回值（`auto_pack`）** | 步骤 3 全部 **3 处**调用点均直接忽略返回字典，即使 `svn cleanup` 失败、超时或被拒绝访问仍照常往下执行 `inspect` 或 `update_svn_repo()`，导致抛出误导性 `E155037`。 | [orchestrator.py L655](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L655)、[L703](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L703)、[L722](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L722) |
| **丢弃 `cleanup_svn_repo()` 返回值（`vcs_manager`）** | `update_svn_repo()` 在 `needs_cleanup_from_error(stderr)` 命中时调用 `cleanup_svn_repo()` 后未校验返回值直接重试 `svn update`；`sync_single_repo()` 的 2 处 `_cleanup_svn()` 同样丢弃返回值。 | [vcs_manager/\_\_init\_\_.py L450](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L450)、[L452](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L452)、[L539](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L539)、[L590](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L590) |
| **错误码识别盲区** | `needs_cleanup_from_error()` 未覆盖 `e155037`、`e155009`、`e720005`、`previous operation has not finished`、`failed to run the wc db work queue` 等典型锁死/拒绝访问错误。 | [svn_client.py L342-L350](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/svn_client.py#L342-L350) |
| **未确保指向仓库根目录** | `cleanup_svn_repo(target_path)` 与 `build_cleanup_args(target_path)` 直接透传调用方路径，未解析实际工作副本根目录（`wc-root`），若上层传入子目录可能无法彻底解开根 `.svn/wc.db` 工作队列（日志中出现 `Plugins\VaRestPlugin\Config` 与 `Content\WH_UI\Page` 均关联同一 `work item 19999`）。 | [vcs_manager/\_\_init\_\_.py L384-L416](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L384-L416)、[svn_client.py L437-L438](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/svn_client.py#L437-L438) |
| **中断清理仅覆盖“自身子进程树”** | 现有 `ProcessTreeJob` / `ActiveSubprocessRegistry` 仅管理 UUL 本次启动并登记的子进程；对于上次异常崩溃、外部残留、或脱离父进程树存活的后台 `svn.exe` 与关联当前工程目录/构建链路的 UE 进程，失败/暂停/取消及 `cleanup` 前均缺乏安全定向清理能力，导致文件句柄持续占用引发 `E720005`。 | [orchestrator.py L1270-L1305](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L1270-L1305)、[launcher/process_utils.py](file:///e:/UltraUnrealLauncher/launcher/process_utils.py) |
| **缺少双端失败提醒** | 远程派单 `PackExecutor.finished` 仅传 `(status, label)` 丢弃真实 `reason`，`PackCommand.finish()` 写死兜底文案；本地手动打包无 `task_id`，失败后无任何面向 `remote.sdk` / ERP 的主动告警通道。 | [executor.py L14](file:///e:/UltraUnrealLauncher/plugins/auto_pack/executor.py#L14)、[L65-L69](file:///e:/UltraUnrealLauncher/plugins/auto_pack/executor.py#L65-L69)、[commands/pack.py L104-L115](file:///e:/UltraUnrealLauncher/plugins/remote_sdk/commands/pack.py#L104-L115)、[service.py](file:///e:/UltraUnrealLauncher/plugins/remote_sdk/service.py) |
| *关联风险（跨工作区提示）* | `oss_publisher` 瘦身后端 `resume_incomplete_checkout()` 与 `restore_from_local_svn()` 亦丢弃了 `cleanup` 退出码。 | [vcs_backend.py L523-L529](file:///e:/UltraUnrealLauncher/plugins/oss_publisher/slimming/vcs_backend.py#L523-L529)、[L559-L564](file:///e:/UltraUnrealLauncher/plugins/oss_publisher/slimming/vcs_backend.py#L559-L564) |

> **UE 5.7 实机构建链路补充发现**（来自 `34c4fab88fb7411ea2a9dfbc22cd3b64/task.log`）：  
> UE 5.7 编译 Editor 时实际拉起的是 **`dotnet.exe "...\UnrealBuildTool.dll" <Target> -Project=E:\<Project>\<Project>.uproject ...`**，并非仅存在 `UnrealBuildTool.exe`。因此定向进程清理必须同时识别 `UnrealBuildTool.dll` / `AutomationTool.dll` 的 `dotnet.exe` 宿主进程，避免漏杀！

---

## 2. 设计原则与边界约束

1. **零跨插件硬导入**：`auto_pack`、`vcs_manager`、`remote_sdk`、`oss_publisher` 之间严禁顶层或函数内 `import plugins.<other>`；仅通过 `PluginContext.get_service(...)` 与 Qt 信号协作。
2. **主程序与 `launcher/` 保持业务中立**：`launcher/process_utils.py` 仅新增通用、参数化的 OS 进程枚举与安全终止能力（接收调用方传入的进程名集合、路径关键字、保护 PID 等），**不硬编码** UE/SVN 插件名或业务逻辑。
3. **安全第一，严防误杀**：
   - 严禁触碰当前 UUL 进程及其祖先进程、系统关键进程、以及与当前工程/工作副本无关联的其他 UE 工程窗口；
   - 清理前必须输出完整匹配依据，清理后记录成功/失败/跳过明细；
   - 只读属性解除**仅限** `E720005` 明确报告且严格校验位于工作副本根目录之内的阻塞目标文件，绝不递归修改整个磁盘或无关目录。
4. **真实错误零掩盖**：一旦根目录 `svn cleanup` 失败，**立即中止**后续 `svn update`，严禁再用 `E155037` 覆盖原始 `E155009` / `E720005` / 阻塞文件详情。
5. **统一告警通道与防双发**：
   - 远程无人值守任务（`trigger="remote"`）走既有 `pack.event` `failed.reason`，**不重复发** `machine.alert`；
   - 本地手动任务（`trigger="manual"`）复用 [DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md) 的统一 `event / machine.alert`（新增 `alert_type: "svn_lock_cleanup_failed"`）；
   - 预检诊断模式（`diagnostic=true`）**不触发** `machine.alert` 且**不强杀**外部进程；
   - 用户主动取消（`cancelled=true`）**不触发** `svn_lock_cleanup_failed` 告警。
6. **脱敏与长度控制**：发往 ERP / 云天明 Bot 的 `reason`、`summary`、`blocked_files` **仅使用相对路径**（严禁泄露 `E:\...` 盘符绝对目录、用户名目录、SVN URL、Token/密钥、完整命令行或堆栈），单路径 `<= 80` 字符，摘要 `<= 240` 字符。
7. **可选依赖与断线安全降级**：`remote.sdk`、`remote.bridge` 缺失、禁用、未连接或发送被拒时静默记日志并跳过，**绝不阻塞**本地 UI 报错弹窗或流水线收尾。
8. **跨工作区协作约束**：一期**不修改** `plugins/oss_publisher/`；若后续确认将 `vcs_backend.py` 纳入二期，必须先更新并推送 `OSS_DEV_HANDOFF.md`。

---

## 3. 总体技术方案

### 3.1 需求 (1)：中断时安全彻底清理后台 SVN 进程和 UE 进程

#### (a) 触发时机

在以下 4 类时机统一执行两层进程清理（单次调用内加互斥保护与有界超时，避免重入或卡死 UI）：

1. **自动打包中断收尾**（`orchestrator.py` `_finish()` 当 `not ok` 且 `not self.diagnostic`，以及 `cancel()` / `shutdown()`）：覆盖**失败（`FAILED`）、暂停（`PAUSED`）、取消（`cancelled`）**及关闭启动器。
   - *注*：暂停（`PAUSED`）场景若是由用户希望保留现场排查或本地打开着 `UnrealEditor.exe` 编辑同一工程，是否强杀 `UnrealEditor.exe` 见第 7 节决策点 2；默认建议：暂停时必杀 UUL 子进程树 + 关联构建/命令行工具进程（`svn.exe`、`UnrealEditor-Cmd.exe`、`UnrealBuildTool.*`、`AutomationTool.*`、`ShaderCompileWorker.exe`、`UnrealPak.exe`），对关联当前工程的 GUI `UnrealEditor.exe` 单独设为可配置策略（默认按本次需求在中断清理中纳入，但排除受保护 PID 与非当前工程窗口）。
2. **SVN 锁/不完整清理前置抢占**：步骤 3 检测到工作副本 `locked`、`incomplete`、或捕获到 `E155009` / `E720005` / `E155037` / `E155004` 时，在执行仓库根目录 `svn cleanup` **之前**主动触发一次定向进程清理并等待 OS 句柄释放（轮询确认退出，最多 `2.0s`）。
3. **预检诊断模式（`diagnostic=true`）**：**不执行**系统级残留进程扫描强杀，避免只读预检误杀正在运行的外部编辑器或构建任务。

#### (b) 两层清理架构

| 层级 | 范围 | 实现方式 | 所在模块 |
| --- | --- | --- | --- |
| **第一层：UUL 自身记录的子进程树** | `WorkerJob`（`worker.py` → `RunUAT.bat` → `AutomationTool` → `UnrealEditor-Cmd` → `ShaderCompileWorker`）、`vcs_manager` `_active_procs`（`svn.exe` / `git.exe`） | 复用既有 `ProcessTreeJob.terminate()` + `terminate_process_tree()` + `ActiveSubprocessRegistry.terminate_all()` | 现有 `launcher/process_utils.py`、`orchestrator.py`、`vcs_manager/__init__.py` |
| **第二层：残留进程定向安全扫描清理** | 脱离进程树/上次崩溃遗留/外部并发占用的 `svn.exe` 与当前工程 UE 构建链路进程 | 在 `launcher/process_utils.py` 新增通用 `find_and_terminate_residual_processes(...)`；在 `plugins/auto_pack/process_cleanup.py` 封装 UE + SVN 目标规则与审计日志 | `launcher/process_utils.py`（纯 OS 工具）+ `plugins/auto_pack/process_cleanup.py`（业务规则） |

#### (c) 目标进程名单与安全匹配边界

> 所有进程枚举优先使用 `psutil`（已在 [diagnostics.py](file:///e:/UltraUnrealLauncher/plugins/auto_pack/diagnostics.py#L10-L13) 中作为可选依赖使用）；若运行时缺少 `psutil`，Windows 下自动回退至 `Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine | ConvertTo-Json`（隐藏窗口执行、设 `10s` 超时，无新增第三方强制依赖）。

| 进程类别 | 进程映像名（不区分大小写） | 精确匹配条件（满足才允许终止） | 禁止误杀边界 |
| --- | --- | --- | --- |
| **绝对保护白名单** | 当前 UUL 进程 `os.getpid()` 及其祖先链、`protected_pids`、`explorer.exe`、`svchost.exe`、`csrss.exe`、`wininit.exe`、`services.exe`、`lsass.exe`、`dwm.exe`、`conhost.exe`、`TortoiseProc.exe`（默认仅记录警告不强杀） | — | **永不终止** |
| **SVN 命令行** | `svn.exe` | 满足其一：① UUL 记录的活跃/后代 PID；② 命令行（规范化路径后）包含当前 `wc_root` 或其子路径；③ 进程 `cwd` 位于 `wc_root` 及其子目录内（仅 `psutil` 可读取时）。 | 命令行明确指向**其他无关仓库路径**的 `svn.exe` 不杀；无法确定所属目录且非 UUL 后代的 `svn.exe` 默认**仅记警告不盲杀**（详见第 7 节决策点 3）。 |
| **UE 编辑器与命令行** | `UnrealEditor.exe`、`UnrealEditor-Cmd.exe` | 满足其一：① UUL 后代 PID；② 命令行包含当前 `project_root` 或 `uproject_path`（规范化、不区分大小写、兼容 `/` 与 `\` 及引号）。 | 正在打开**其他项目**或未匹配工程路径的 `UnrealEditor.exe` 绝不误杀。 |
| **UE 构建与自动化工具** | `UnrealBuildTool.exe`、`AutomationTool.exe`、`UnrealPak.exe`、`RunUAT.bat`（对应 `cmd.exe`） | 满足其一：① UUL 后代 PID；② 命令行包含当前 `project_root`、`uproject_path` 或预设打包输出/构建目录。 | 关联其他工程的构建任务不杀。 |
| **UE 5.7 .NET 构建宿主** | `dotnet.exe` | 命令行**同时**包含 `UnrealBuildTool.dll` / `AutomationTool.dll`（或 `BuildGraph`）**且**包含当前 `project_root` / `uproject_path`（或工程名 target 标识）。 | **严禁**无条件杀 `dotnet.exe`（避免误杀 IDE / 其他 .NET 服务）。 |
| **Shader 编译工作进程** | `ShaderCompileWorker.exe` | 满足其一：① 父/祖先 PID 命中已被识别为本工程的目标 UE 进程；② 命令行包含当前 `project_root` 或匹配本次工程 Intermediate/Shader 工作目录。 | 不杀无关工程正在并行编译的 `ShaderCompileWorker.exe`。 |
| **崩溃报告辅助** | `CrashReportClient.exe`、`CrashReportClientEditor.exe` | 仅当其父 PID 命中本次待清理的 UE 进程或命令行明确关联当前 `project_root`。 | 否则跳过。 |

- **终止策略**：
  - 使用 `terminate_process_tree(pid, ...)`（`taskkill /T /F /PID <pid>` 兜底），在终止父进程前按**子 → 父或整树**清理并轮询确认消失（单次清理总预算默认 `8s`，其中 `shutdown()` 场景压缩至 `3s`）。
  - Windows 若提示无权限（如管理员启动的进程），捕获 `AccessDenied` / `OSError` 并记录 `failed` 到清理报告，**绝不抛异常中断流水线或阻塞 UI**。
  - **结构化审计日志**：每次清理生成 `ProcessCleanupReport`，脱敏后写入 `logs/auto_pack/<run_id>/task.log` 与 `process_cleanup.jsonl`（每项含 `pid`、`ppid`、`name`、`matched_rule`、`action: killed|skipped|failed|protected`、`error`、`cmdline_redacted`）。

---

### 3.2 需求 (2)：工作副本锁/不完整时严格清理仓库根目录与根因透传

#### (a) 仓库根目录解析与错误分类（`vcs_manager`）

1. **新增 `resolve_svn_wc_root(target_path, svn_exe="") -> str`**（`plugins/vcs_manager/svn_client.py` / `__init__.py`）：
   - 优先执行 `svn info --show-item wc-root --non-interactive -- <target_path>`（短超时 `15s`，支持 `cancel_event`）；
   - 若失败（例如工作副本极度损坏或 `svn` 暂未就绪），安全回退为从 `target_path` 向上遍历查找**最顶层连续包含 `.svn` 的目录**（注：SVN 1.7+ 单根目录 `.svn` 位于根，遇首个含 `.svn` 目录即根；若有嵌套独立仓库则停在最内层含 `.svn` 目录，避免误清父仓库！）；
   - 确保 `cleanup_svn_repo()` 始终在 **仓库工作副本根目录（`wc_root`）** 上执行。
2. **扩展 `needs_cleanup_from_error(stderr_text)`**（[svn_client.py L342](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/svn_client.py#L342)）：
   - 在现有关键词基础上新增识别：
     - `e155037` / `previous operation has not finished`
     - `e155009` / `failed to run the wc db work queue`
     - `e720005`（**仅当同时包含 `.svn`、`move`、`work queue`、`cleanup` 或 `pristine` 上下文时判定为工作副本锁/拒绝访问**，避免无关报错误判）
     - `e155004`、`working copy ... locked`、`run 'svn cleanup'`、`unable to create pristine install stream`
3. **新增结构化错误解析器 `parse_svn_error_details(stderr_text, stdout_text="", wc_root="") -> dict`**（`plugins/vcs_manager/svn_client.py`）：
   - 提取去重保序的 SVN 错误码列表 `error_codes`（例如 `["E155009", "E720005"]`）；
   - 用正则从 `Can't move '<src>' to '<dst>': ...`、`Can't remove '<path>'`、`Can't open file '<path>'`、`work item <N> (file-install <relpath> ...)` 中提取阻塞文件路径，规范化后拆分为：
     - `blocked_paths`（本地受限修复用，严格校验位于 `wc_root` 内部且非符号链接逃逸）；
     - `blocked_rel_paths`（相对于 `wc_root` 的脱敏相对路径，如 `Content/WH_UI/WBP_TextRoll.uasset`，**用于日志摘要与双端告警**）；
   - 标记 `access_denied: bool`（命中 `E720005` 或 `拒绝访问` / `access is denied`）、`work_queue_stuck: bool`（命中 `E155009`）。
4. **受控只读属性解除 `clear_readonly_for_paths(wc_root, paths) -> list[str]`**（`plugins/vcs_manager/svn_client.py`）：
   - 仅当 `cleanup` 因 `E720005` 失败时触发；
   - **严格安全门禁**：逐个校验 `Path(p).resolve()` 必须位于 `Path(wc_root).resolve()` 之内（`is_relative_to`），拒绝目录与 symlink/junction 重解析点；跳过 `.svn/wc.db*` 等核心数据库文件，仅针对 `blocked_paths` 中被阻塞的工作区目标文件或 `.svn/tmp/svn-*` 临时文件移除只读位（`os.chmod(p, mode | stat.S_IWRITE)`）；
   - 返回实际解除只读属性的文件列表（脱敏相对路径）并记入日志。

#### (b) `VcsCheckerService.cleanup_svn_repo()` 与 `update_svn_repo()` 修复

- **`cleanup_svn_repo(target_path, *, timeout=600, cancel_event=None, auto_clear_readonly=False, pre_cleanup_hook=None)`**：
  - 先解析 `wc_root = resolve_svn_wc_root(target_path)`；
  - 若传入 `pre_cleanup_hook`（由调用方可选注入，保持 `vcs_manager` 不硬编码 UE 逻辑），先执行一次外部 hook（例如 `auto_pack` 注入定向进程清理）并等待句柄释放；
  - `ensure_svn_tmp_dir(wc_root)`；
  - 执行 `svn cleanup --non-interactive <wc_root>`（保持支持 `cancel_event` 与 `ActiveSubprocessRegistry`）；
  - 若首次失败且 `not cancelled`、`not timed_out`、`access_denied=True` 且 `auto_clear_readonly=True`：对校验后的 `blocked_paths` 执行 `clear_readonly_for_paths()`，若确有文件被解除只读属性（或 `pre_cleanup_hook` 刚杀掉了进程），**最多重试 1 次** `svn cleanup --non-interactive <wc_root>`（总尝试上限 `<= 2` 次，防止死循环）；
  - 返回丰富且向后兼容的字典：
    ```python
    {
        "ok": bool,
        "wc_root": wc_root,
        "attempts": 1 | 2,
        "stdout": str,
        "stderr": str,
        "timed_out": bool,
        "cancelled": bool,
        "error": str,                 # 完整真实中文+原始摘要（含 E155009/E720005）
        "error_codes": list[str],     # 如 ["E155009", "E720005"]
        "blocked_paths": list[str],   # 本地路径（供诊断日志）
        "blocked_rel_paths": list[str], # 脱敏相对路径（供摘要与 ERP 告警）
        "access_denied": bool,
        "readonly_cleared": list[str], # 已解除只读的相对路径
    }
    ```
- **`update_svn_repo(target_path, *, idle_timeout=600, cancel_event=None, pre_cleanup_hook=None, auto_clear_readonly=True)`**：
  - 修复 [L450/L452](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L450) 丢弃返回值的致命缺陷：
    - 当 `svn update` 失败（`code != 0 and not cancelled and not timed_out`）且 `needs_cleanup_from_error(stderr)` 命中时，先保留原始错误 `orig_err`；
    - 调用 `cleanup_res = self.cleanup_svn_repo(wc_root, cancel_event=cancel_event, auto_clear_readonly=auto_clear_readonly, pre_cleanup_hook=pre_cleanup_hook)`；
    - **若 `cleanup_res.get("cancelled")`** → 立即返回 `ok=False, cancelled=True, failed_phase="cleanup", ...`；
    - **若 `not cleanup_res.get("ok")`** → **立即返回失败，严禁继续重试 `svn update`！** 返回：
      - `ok=False, failed_phase="cleanup", cleanup_attempted=True, cleanup_ok=False`；
      - `wc_root`、`cleanup_error`、`cleanup_result`、`original_error`、`error_codes`、`blocked_rel_paths`；
      - `error` 为组合后的真实根因（优先保留 `E155009`/`E720005` 及阻塞相对路径，若 `cleanup_res["error"]` 与 `orig_err` 不同则同时附上关键码，绝不掩盖成笼统的 `E155037`）；
    - **仅当 `cleanup_res.get("ok")` 为真时**，才重试 1 次 `svn update`！
- **`sync_single_repo()`**：
  - 修复 [L539](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L539) 与 [L590](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L590) 两处丢弃 `_cleanup_svn()` 返回值的缺陷：若 `cleanup` 失败（或取消），立即按 `cancelled` / `error` 返回真实 `cleanup` 错误详情（附带 `wc_root`、`error_codes`、`blocked_rel_paths`）。

#### (c) `auto_pack/orchestrator.py` 严格执行与中断流程

统一封装辅助方法 **`_cleanup_repo_root_strict(checker, root, *, reason, orig_error="") -> tuple[bool, dict]`**，替换步骤 3 中全部 3 处丢弃返回值的调用点（[L655](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L655)、[L703](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L703)、[L722](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L722)）：

```mermaid
flowchart TD
    S["步骤 3 检测到 locked / incomplete /<br/>E155009 / E720005 / E155037"] --> K["1. 安全清理残留 SVN 与当前工程 UE 进程<br/>等待句柄释放（<= 2.0s），记审计日志"]
    K --> C["2. 解析 wc_root 并调用 cleanup_svn_repo(wc_root)<br/>(E720005 时校验路径后去只读，最多重试 1 次)"]
    C --> CHK{"cleanup_res['ok'] ?"}
    CHK -- "cancelled=True" --> PAUSE["按用户取消退出<br/>(不触发锁清理失败告警)"]
    CHK -- "ok=True" --> OK["日志记录根目录清理成功<br/>继续 svn update / 复检与打包流程"]
    CHK -- "ok=False" --> FAIL["立即中止! 绝不执行 svn update<br/>保留真实错误码与阻塞相对路径<br/>步骤 3 置 FAILED，触发双端告警"]
```

- **向后兼容调用**：调用 `cleanup_svn_repo` / `update_svn_repo` 时先探测方法签名（沿用 `_call_cancellable` 风格），仅在对方接受 `auto_clear_readonly` / `pre_cleanup_hook` 等新参数时传入，防止老版本服务或精简 mock 报错。
- **失败明细落盘**：当根目录清理失败时，将以下结构化字段写入步骤 3 `result`（供 `PackExecutor` 直接构造告警载荷，无需反解中文文案）：
  - `failure_kind`: `"svn_lock_cleanup_failed"`
  - `wc_root`: 本地根路径（**仅存本地日志，发往 ERP 前脱敏/不透传绝对盘符**）
  - `cleanup_attempts`: 实际清理尝试次数（`1` 或 `2`）
  - `error_codes`: 去重错误码列表（如 `["E155009", "E720005"]`）
  - `blocked_files`: 脱敏相对路径列表（最多 `10` 条）
  - `blocked_files_truncated`: `bool`
  - `readonly_cleared`: 解除只读的相对路径列表
  - `original_error_summary`: 触发清理前的原始错误简短脱敏摘要（如 `update` 先报 `E720005`）
  - `process_cleanup`: `{attempted, killed_count, failed_count, skipped_count}` 摘要
- **关于 `unattended=True` 远程无人值守策略说明**（与前轮文档衔接）：
  - 在 [DEV_PLAN_AUTOPACK_SVN_PULL_AND_CONFLICT_ALERT_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_SVN_PULL_AND_CONFLICT_ALERT_UUL.md) 中，曾暂按 v1.15 约定在 `unattended` 下遇 `locked`/`incomplete` 直接 `PAUSED`；
  - 按本轮**新明确需求**：“检测到工作副本有锁/不完整时，先严格尝试清理仓库根目录，成功继续，失败立即中断并提醒云天明 Bot”，建议将 `unattended` 下 `locked` / `incomplete` 统一接入 `_cleanup_repo_root_strict()`：**仅当清理成功且复检无冲突、无未解决错误时继续；清理失败则立即置 `FAILED` 并经 `pack.event` 通知云天明 Bot**（同步列入第 7 节决策点 1 供用户最终拍板）。
- **检查 `update_svn_repo` 失败返回**：若 `updated` 返回 `failed_phase == "cleanup"` 或 `cleanup_ok is False`，**同样视为仓库清理失败**，写入 `failure_kind="svn_lock_cleanup_failed"` 并走相同失败 + 双端告警路径，不再被笼统的 `E155037` 或 `"SVN 更新未完成"` 覆盖！

---

### 3.3 需求 (3)：清理失败双端云天明 Bot 提醒

完全复用前两轮规划确立的统一信号与主动告警通道，**零新 topic、零新端口、零跨插件硬导入**：

| 场景 | 触发条件 | 通知通道 | 协议 / 事件 | 关键内容 | 是否触发 `machine.alert` |
| --- | --- | --- | --- | --- | --- |
| **场景 A：远程无人值守打包清理失败** | `trigger == "remote"`、`status == "failed"`、`failure_kind == "svn_lock_cleanup_failed"` | 既有受管通道（串行 ACK + 断线补报） | `event / pack.event`（`event: "failed"`） | `step: "项目同步 / 初始化"`，`reason`: 脱敏真实原因（含错误码 `E155009`/`E720005`、阻塞相对路径摘要、已尝试清理次数与进程清理概要，`<= 240` 字符） | **否**（防止双发） |
| **场景 B：本地手动自动打包清理失败** | `trigger == "manual"`、`status == "failed"`、`failure_kind == "svn_lock_cleanup_failed"` | 统一主动告警通道（无需 ACK、断线不补报） | `event / machine.alert`（`alert_type: "svn_lock_cleanup_failed"`） | 携带 `error_codes`、`blocked_files[]`、`cleanup_attempts`、`process_cleanup`、`readonly_cleared`、`summary`、`machine_id`、`hostname`、`dedup_key`、`occurred_at` | **是** |
| **场景 C：预检诊断 / 用户主动取消** | `diagnostic == true` 或 `cancelled == true` | — | 不上报告警 | 仅写本地日志与 UI 提示 | **否** |

- **摘要文案示例（脱敏且 `<= 240` 字符）**：
  - `SVN 仓库根目录清理失败，已中断：项目 WH_BYBinJiangYuan（E155009、E720005），阻塞文件 Content/WH_UI/WBP_TextRoll.uasset（拒绝访问）；已尝试清理残留进程（终止 1 个）并重试 2 次仍失败，请检查文件占用或权限`
  - 当无法解析具体阻塞文件（如 `cleanup` 超时）：
    `SVN 仓库根目录清理失败，已中断：项目 WH_BYBinJiangYuan（cleanup 超时），已尝试清理残留进程并执行根目录 cleanup 仍未完成，请人工排查打包机 SVN 与磁盘状态`
- **`PackExecutor` 与 `remote_sdk/alerts.py` 复用说明**：
  - `PackExecutor._finished(result)` 新增纯函数 `_build_svn_lock_cleanup_alert_payload(result)`，仅在 `trigger == "manual"`、`status == "failed"`、`interrupted_step == StepId.PROJECT_SYNC` 且 `steps[3]["result"].get("failure_kind") == "svn_lock_cleanup_failed"` 时 emit `machine_alert(dict)`；
  - `plugins/remote_sdk/alerts.py` 的 `MachineAlertReporter` 增加支持 `alert_type="svn_lock_cleanup_failed"`：
    - 冷却键：`(channel_id, "svn_lock_cleanup_failed", project_key, error_fingerprint)`（`error_fingerprint` 为排序后的 `error_codes` + 前 10 条脱敏 `blocked_files` 短哈希，默认冷却 **`300 秒`**；若阻塞文件或错误码变化立即允许新告警）；
    - 通道路由：沿用默认 **`prefer_prod`**（支持 `all_connected` / `prod_only` / `dev_only`）；
    - 降级：无在线受管通道、`is_managed_channel=False`、`SendResult.accepted=False` 或抛 `(RuntimeError, TimeoutError)` 时仅写本地警告日志，**不写入冷却时间、不抛异常、不阻塞 UI**。
  - 完整信封、字段定义、群消息播报模板与联调清单见 [HANDOFF_ERP_SVN_LOCK_CLEANUP_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_SVN_LOCK_CLEANUP_ALERT.md)。

---

## 4. 任务层级拆分与执行计划

> 严格遵循项目开发任务规划规范，按顶层阶段 `A1`～`A6` 与层级子编号拆分。**当前所有任务均待用户审阅确认后方可执行编码。**

### A1：跨团队契约、安全策略与共享底座冻结

- **A1-1：与云天明 Bot / ERP 侧评审对接文档**
  - **依据**：交付 [HANDOFF_ERP_SVN_LOCK_CLEANUP_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_SVN_LOCK_CLEANUP_ALERT.md)。
  - **确认点**：`pack.event.failed.reason` 放行字符集（错误码、`/`、`:`、中文标点）、`event / machine.alert` 新增枚举 `alert_type: "svn_lock_cleanup_failed"` 字段集、`prefer_prod` 路由、冷却时间 `300s`、模板展示效果。
  - **验收标准**：契约字段与播报策略确认无异议。

- **A1-2：冻结进程清理安全边界与清理策略（第 7 节决策点）**
  - **内容**：确认 `unattended` 是否自动执行进程清理 + 根目录 `cleanup`、中断暂停时是否杀关联当前工程的 GUI `UnrealEditor.exe`、无命令行路径信息的 `svn.exe` 处理策略、是否对 `E720005` 阻塞文件解除只读位、以及与前两轮告警规划的合并/分批发布策略。
  - **验收标准**：第 7 节决策点全部明确。

- **A1-3：核对与前两轮规划的共享接口衔接**
  - **依据**：对照 [DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md) 与 [DEV_PLAN_AUTOPACK_SVN_PULL_AND_CONFLICT_ALERT_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_SVN_PULL_AND_CONFLICT_ALERT_UUL.md)。
  - **验收标准**：复用同一套 `PackExecutor.finished_detail`、`PackExecutor.machine_alert`、`remote_sdk/alerts.py` 与 `commands/pack.py` 脱敏函数，不重复造轮子。

### A2：通用 OS 进程扫描与定向安全清理基础设施

- **A2-1：在 `launcher/process_utils.py` 新增通用进程枚举与定向清理函数**
  - **文件**：`launcher/process_utils.py`
  - **改动点**：
    - 新增数据结构 `ProcessSnapshot(pid, ppid, name, exe, cmdline, cwd)` 与 `ProcessCleanupReport(attempted, killed, skipped, failed, protected)`；
    - 新增 `list_processes()`：优先 `psutil.process_iter`；缺少 `psutil` 时 Windows 回退 `Get-CimInstance Win32_Process | ConvertTo-Json`（隐藏窗口、超时 `10s`）；
    - 新增 `get_ancestor_pids(pid)` 与 `collect_descendant_pids(seed_pids, snapshots)`；
    - 新增 `terminate_matching_processes(snapshots_or_none, matcher, *, protected_pids, timeout_sec=8.0, wait_exit_sec=2.0)`：按白名单保护自身/祖先/受保护 PID，调用 `terminate_process_tree()` 逐项/整树终止并轮询确认退出，返回结构化报告（不抛异常）；
    - 保持**零业务耦合、零硬编码插件名或 UE/SVN 业务逻辑**。
  - **依赖**：`A1-2`。
  - **验收标准**：可在纯 Python / 无 Qt 环境独立单测；模拟自身/祖先 PID 绝对不被命中；无权限或已退出进程不抛异常。

- **A2-2：新增 `plugins/auto_pack/process_cleanup.py`（UE + SVN 业务匹配规则与审计日志）**
  - **文件**：`plugins/auto_pack/process_cleanup.py`（新增）
  - **改动点**：
    - 定义目标进程名集合（`svn.exe`、`UnrealEditor.exe`、`UnrealEditor-Cmd.exe`、`UnrealBuildTool.exe`、`AutomationTool.exe`、`ShaderCompileWorker.exe`、`UnrealPak.exe`、`CrashReportClient.exe`、`CrashReportClientEditor.exe`、`dotnet.exe` 特定 DLL 宿主、`cmd.exe` 承载 `RunUAT.bat`）；
    - 实现路径规范化匹配器 `build_project_process_matcher(project_root, wc_root="", uproject_path="", output_dirs=(), *, include_gui_editor=True, include_unscoped_svn=False, protected_pids=(), seed_pids=())`；
    - 级联纳入匹配父进程的 `ShaderCompileWorker.exe` 与 `CrashReportClient*.exe` 后代；
    - 实现 `cleanup_residual_project_processes(...)`：调用 `launcher.process_utils` 完成清理、执行 `diagnostics.redact()` 脱敏命令行，并返回可序列化摘要（含 `killed_count`、`failed_count`、`skipped_count`、`details`），绝不泄露 URL/密钥。
  - **依赖**：`A2-1`。
  - **验收标准**：
    - 命中当前工程的 `UnrealEditor-Cmd.exe`、`dotnet.exe (UnrealBuildTool.dll)`、`ShaderCompileWorker.exe` 子进程、`svn.exe` 被准确清理；
    - 打开**另一工程**的 `UnrealEditor.exe`、无关 `dotnet.exe`、`TortoiseProc.exe`、`explorer.exe`、自身 PID 与 `protected_pids` **100% 跳过不误杀**。

### A3：`vcs_manager` 仓库根目录清理、错误解析与返回值严格校验（`vcs.manager` 1.4 → +0.1）

- **A3-1：增强 `plugins/vcs_manager/svn_client.py`**
  - **文件**：`plugins/vcs_manager/svn_client.py`
  - **改动点**：
    - 扩展 `needs_cleanup_from_error()` 识别 `e155037`、`e155009`、`previous operation has not finished`、`failed to run the wc db work queue` 及带工作副本上下文的 `e720005`；
    - 新增 `parse_svn_error_details(stderr_text, stdout_text="", wc_root="")` 提取 `error_codes`、`blocked_paths`、`blocked_rel_paths`、`access_denied`、`work_queue_stuck`；
    - 新增 `resolve_wc_root_fallback(target_path)`（本地向上查找最近含 `.svn` 的目录）；
    - 新增 `clear_readonly_for_paths(wc_root, paths)`（严格 `is_relative_to(wc_root)` 校验、拒绝对目录/重解析点/`.svn/wc.db*` 操作、仅去只读位）。
  - **依赖**：`A1-2`。
  - **验收标准**：使用真实 `2026-12-24 13:14:31` 日志文本作为单测样本，准确提取 `["E155009", "E720005"]` 与 `Content/WH_UI/WBP_TextRoll.uasset`；目录逃逸路径与 `wc.db` 被严格拒绝。

- **A3-2：修复 `VcsCheckerService` 的根目录 `cleanup_svn_repo()`、`update_svn_repo()` 与 `sync_single_repo()`**
  - **文件**：`plugins/vcs_manager/__init__.py`
  - **改动点**：
    - 新增 `resolve_svn_wc_root(target_path, cancel_event=None)`（先 `svn info --show-item wc-root`，失败走 `resolve_wc_root_fallback`）；
    - 升级 `cleanup_svn_repo()`：解析 `wc_root`、支持可选 `pre_cleanup_hook` 与 `auto_clear_readonly`、`E720005` 下最多重试 1 次（总 `<= 2` 次），返回完整结构化字典（含 `wc_root`、`attempts`、`error_codes`、`blocked_paths`、`blocked_rel_paths`、`readonly_cleared`、`access_denied`）；
    - 修复 `update_svn_repo()` [L450/L452](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L450)：**严格检查 `cleanup_res.get("ok")`**，失败或取消时立即中止并返回 `failed_phase="cleanup"`、`cleanup_ok=False`、组合后的真实根因（保留 `E155009`/`E720005` 与阻塞相对路径，**严禁**继续盲目重试 `svn update` 掩盖为 `E155037`）；
    - 修复 `sync_single_repo()` [L539/L590](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L539)：检查 `_cleanup_svn()` 返回值，失败或取消立即中止并透传真实原因。
  - **依赖**：`A3-1`。
  - **验收标准**：
    - 传入子目录时 `svn cleanup` 仍作用于仓库根目录 `wc_root`；
    - 模拟 `cleanup` 返回 `E155009`/`E720005` 时，`update_svn_repo()` 与 `sync_single_repo()` **绝不再执行二次 `svn update`**，且返回真实 `E155009`/`E720005` 与 `blocked_rel_paths`。

### A4：`auto_pack` 编排器集成与中断进程清理（`auto.pack` 1.15 → +0.1）

- **A4-1：步骤 3 替换全部丢弃 `cleanup_svn_repo()` 返回值的调用点**
  - **文件**：`plugins/auto_pack/orchestrator.py`
  - **改动点**：
    - 新增 `_cleanup_repo_root_strict(checker, root, *, reason, orig_error="")` 与 `_format_cleanup_failure_summary(...)`（脱敏相对路径、`<= 240` 字符、含错误码/重试次数/进程清理统计）；
    - 替换 [L655](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L655)、[L703](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L703)、[L722](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L722) 三处丢弃返回值的调用，并在调用 `cleanup_svn_repo` 前先执行 `cleanup_residual_project_processes(...)` 释放句柄；
    - 签名兼容调用 `update_svn_repo`（注入 `pre_cleanup_hook`）；若返回 `failed_phase == "cleanup"` 或 `cleanup_ok is False`，同样走清理失败中止与结构化字段落盘（`failure_kind="svn_lock_cleanup_failed"`）；
    - 若 `cleanup` 报 `cancelled=True`，按用户取消退出，**不**打 `svn_lock_cleanup_failed` 标记；
    - 按 `A1-2` 决策接入 `unattended` 锁定/不完整路径（默认推荐远程也先严格尝试进程清理 + 根目录 `cleanup`，成功继续，失败置 `FAILED` 上报真实原因）；
    - 清理成功 → 打印日志并正常继续 `svn update` 与后续步骤；
    - 清理失败 → **立即中止**，写入 `failure_kind`、`error_codes`、`blocked_files`、`blocked_files_truncated`、`cleanup_attempts`、`readonly_cleared`、`process_cleanup`、`original_error_summary` 并置 `NodeStatus.FAILED`。
  - **依赖**：`A2-2`、`A3-2`。
  - **验收标准**：完全复现 `13:16:35` 场景时，日志先记录进程清理 → 根目录 `cleanup` 失败 → 立即中止并展示真实 `E155009` / `E720005` + `Content/WH_UI/WBP_TextRoll.uasset`，绝不再出现掩盖性的 `E155037`。

- **A4-2：中断（失败 / 暂停 / 取消 / 关闭）统一清理后台 SVN 与 UE 进程**
  - **文件**：`plugins/auto_pack/orchestrator.py`
  - **改动点**：
    - 在 `_finish()`（`not ok and not self.diagnostic`）、`cancel()` 与 `shutdown()` 中接入第二层 `cleanup_residual_project_processes(...)`（单次清理加防重入锁、日志写入 `process_cleanup.jsonl` 与 `task.log`）；
    - 注意执行顺序：**先**终止第一层 UUL 子进程树（`WorkerJob` / `cancel_event`），**再**执行第二层残留进程扫描清理（`shutdown()` 使用更短预算 `3s` 防关闭卡顿）；
    - 确认 `cancel()` 暂停态取消路径及 `_finish()` 不阻塞 Qt 主线程（耗时扫描放入工作线程或有界短超时执行）。
  - **依赖**：`A2-2`、`A4-1`。
  - **验收标准**：模拟打包失败、暂停、取消、关闭四种场景均触发两层清理并输出完整审计记录；无关进程不受影响。

- **A4-3：`PackExecutor` 构造 `svn_lock_cleanup_failed` 主动告警载荷并透传真实 `reason`**
  - **文件**：`plugins/auto_pack/executor.py`
  - **改动点**：
    - 若前两轮尚未合入，新增 `finished_detail = Signal(str, str, str)` 与 `machine_alert = Signal(dict)` 及脱敏截断函数；
    - 新增 `_build_svn_lock_cleanup_alert_payload(result)`：仅在 `trigger == "manual"`、`status == "failed"`、`interrupted_step == StepId.PROJECT_SYNC` 且步骤 3 `result["failure_kind"] == "svn_lock_cleanup_failed"` 时生成 `alert_type="svn_lock_cleanup_failed"` 字典（绝不含绝对路径 `wc_root`、`full_path` 或 URL/Token）；
    - 远程派单失败通过 `finished_detail` 透传真实 `reason`（含错误码与阻塞相对路径），**不发射** `machine_alert`。
  - **依赖**：`A1-3`、`A4-1`。
  - **验收标准**：手动清理失败发射 `machine_alert`；远程清理失败发射 `finished_detail` 且不双发 `machine_alert`；用户取消与诊断模式不发告警。

### A5：`remote_sdk` 告警适配（`remote.sdk` 1.2 → +0.1）

- **A5-1：适配 `svn_lock_cleanup_failed` 指纹冷却与字段校验**
  - **文件**：`plugins/remote_sdk/alerts.py`、`plugins/remote_sdk/commands/pack.py`、`plugins/remote_sdk/service.py`
  - **改动点**：
    - `commands/pack.py`：复用 `finished_detail` 与纯标准库 `sanitize_reason()`（`<= 240` 字符）透传 `failed.reason`；
    - `alerts.py`：在 `MachineAlertReporter` 中新增 `alert_type="svn_lock_cleanup_failed"` 的冷却键计算 `(channel_id, "svn_lock_cleanup_failed", project_key, error_fingerprint)`（错误码 + 排序前 10 阻塞文件相对路径短哈希，默认 `300s`），复用 `prefer_prod`、`SendResult.accepted` 校验与断线/异常静默降级；
    - `service.py`：确认双防重门禁（`not self.closed` 且 `not (self.pack and self.pack.task)`）与 `close()` 完整解绑信号。
  - **依赖**：`A1-3`、`A4-3`。
  - **验收标准**：零跨插件硬导入；未连接/断线/拒收时静默降级、不写冷却、不阻塞 UI。

### A6：自动化测试、回归验证、版本更新与联调验收

- **A6-1：新增专项单元测试**
  - **建议文件**：`tests/test_process_residual_cleanup.py`、`tests/test_svn_lock_cleanup_guard.py`（并更新 `tests/test_remote_sdk.py`、`tests/test_auto_pack_svn_sync_guard.py`）
  - **核心用例清单**：
    1. **安全边界**：模拟自身 PID、祖先 PID、`protected_pids`、`TortoiseProc.exe`、打开**其他项目**的 `UnrealEditor.exe`、普通 `dotnet.exe`、指向其他仓库的 `svn.exe` → **100% 跳过不杀**；
    2. **精准清理**：模拟命中当前工程的 `UnrealEditor-Cmd.exe`、`dotnet.exe (UnrealBuildTool.dll)`、其子进程 `ShaderCompileWorker.exe`、以及当前 `wc_root` 的 `svn.exe` → **全部清理成功并产出脱敏审计日志**；
    3. **根目录解析**：传入深层子目录时 `cleanup_svn_repo()` 始终对 `wc_root` 执行 `svn cleanup`；
    4. **错误解析与去只读**：用 `2026-12-24 13:14:31` 真实 stderr 验证提取 `["E155009", "E720005"]` 与 `Content/WH_UI/WBP_TextRoll.uasset`；验证路径逃逸与 `.svn/wc.db` 被拒绝解除只读；验证 `E720005` 解除只读后最多重试 1 次（成功则放行，再失败立即终止）；
    5. **杜绝静默跳过与误导性 `E155037`**：模拟 `orchestrator.py` 三处调用点（L655 / L703 / L722）、`vcs_manager.update_svn_repo()`、`sync_single_repo()` 遇到 `cleanup` 失败 → **绝不再调用 `svn update`**，且返回真实 `E155009`/`E720005`；
    6. **清理成功继续流程**：模拟 `locked=true, incomplete=true`，先清理残留进程再根目录 `cleanup` 成功 → 正常完成 `svn update` 并进入步骤 4；
    7. **中断触发清理**：失败 / 暂停 / 取消 / `shutdown()` 均触发两层清理；诊断模式不强杀外部进程；
    8. **双端告警与防双发**：远程清理失败发 `pack.event { event: "failed", reason: "...E155009...E720005..." }` 且不发 `machine.alert`；手动清理失败发 `event / machine.alert { alert_type: "svn_lock_cleanup_failed" }` 且无绝对盘符；取消/诊断不发告警；断线/`SendResult(accepted=False)` 降级不报错；冷却期防刷屏、错误码或文件变化立即放行。
  - **依赖**：`A2`、`A3`、`A4`、`A5`。

- **A6-2：使用 `.conda` 环境运行相关回归测试**
  - 运行：`test_process_tree_cleanup.py`、`test_process_residual_cleanup.py`、`test_svn_lock_cleanup_guard.py`、`test_auto_pack_svn_sync_guard.py`、`test_cook_and_svn_cancel_cleanup.py`、`test_auto_pack_plugin.py`、`test_auto_pack_diagnostics.py`、`test_vcs_*.py`、`test_remote_sdk.py`、`test_remote_bridge_*.py`、`test_plugins.py`、`test_plugin_versions.py`。
  - **验收标准**：全部通过（若有与本次无关的历史 UI 测试失败须如实列出说明）。

- **A6-3：同步插件版本号、README 与交接文档**
  - 提交推送前同步更新改动插件的 `PluginInfo.version`、`README.md` 更新日志顶部及 [REMOTE_SDK_DEV_HANDOFF.md](file:///e:/UltraUnrealLauncher/docs/REMOTE_SDK_DEV_HANDOFF.md)（按合并/分批策略确认版本号）。

- **A6-4：协同 ERP DEV 环境联调验收**
  - 对照 [HANDOFF_ERP_SVN_LOCK_CLEANUP_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_SVN_LOCK_CLEANUP_ALERT.md) 第 6 节验收清单逐项核验。

### 附：二期可选范围（跨工作区提示）

- **B1（可选，涉及 `plugins/oss_publisher/`）**：修复 [vcs_backend.py L523-L529](file:///e:/UltraUnrealLauncher/plugins/oss_publisher/slimming/vcs_backend.py#L523-L529)（`resume_incomplete_checkout`）与 [L559-L564](file:///e:/UltraUnrealLauncher/plugins/oss_publisher/slimming/vcs_backend.py#L559-L564)（`restore_from_local_svn`）丢弃 `svn cleanup` 返回值的问题。**若纳入实施，按 `AGENTS.md` 必须先更新并推送 `OSS_DEV_HANDOFF.md` 通知其他工作区后再修改代码**。

---

## 5. 预计改动文件清单

| 文件路径 | 操作类型 | 所属任务 | 说明 |
| --- | --- | --- | --- |
| `launcher/process_utils.py` | 修改 | A2-1 | 新增通用进程枚举、祖先/后代追踪与受控定向终止函数（零业务硬编码） |
| `plugins/auto_pack/process_cleanup.py` | 新增 | A2-2 | UE / SVN 进程安全匹配规则、脱敏审计日志与 `ProcessCleanupReport` 汇总 |
| `plugins/vcs_manager/svn_client.py` | 修改 | A3-1 | 扩展 `needs_cleanup_from_error()`；新增 `parse_svn_error_details()`、`resolve_wc_root_fallback()`、`clear_readonly_for_paths()` |
| `plugins/vcs_manager/__init__.py` | 修改 | A3-2 | 新增 `resolve_svn_wc_root()`；修复 `cleanup_svn_repo()`、`update_svn_repo()`（L450/L452）、`sync_single_repo()`（L539/L590）严格校验返回值 |
| `plugins/auto_pack/orchestrator.py` | 修改 | A4-1 / A4-2 | 替换 L655/L703/L722 三处调用；中断/取消/关闭触发两层清理；保留真实失败字段与 `failure_kind` |
| `plugins/auto_pack/executor.py` | 修改 | A4-3 | 构造 `svn_lock_cleanup_failed` 载荷并发射 `machine_alert` / `finished_detail` |
| `plugins/remote_sdk/alerts.py` | 新增/修改 | A5-1 | 复用 `MachineAlertReporter`，支持 `svn_lock_cleanup_failed` 指纹冷却 |
| `plugins/remote_sdk/commands/pack.py` | 修改 | A5-1 | 透传真实 `failed.reason`（含错误码与阻塞相对路径） |
| `plugins/remote_sdk/service.py` | 修改 | A5-1 | 绑定 `machine_alert`、双防重门禁、`close()` 解绑 |
| `plugins/auto_pack/__init__.py` & `README.md` | 修改 | A6-3 | 同步版本号与更新日志 |
| `plugins/vcs_manager/__init__.py` & `README.md` | 修改 | A6-3 | 同步版本号与更新日志 |
| `plugins/remote_sdk/__init__.py` & `README.md` | 修改 | A6-3 | 同步版本号与更新日志 |
| `tests/test_process_residual_cleanup.py`、`tests/test_svn_lock_cleanup_guard.py` 等 | 新增/修改 | A6-1 | 安全边界、根目录清理、去只读、防误导性 `E155037` 与双端告警测试 |
| `docs/REMOTE_SDK_DEV_HANDOFF.md` | 修改 | A6-3 | 交付后回填记录 |
| `plugins/remote_bridge/*`、`plugins/oss_publisher/*` | **一期不改动** | — | 见附 `B1` 跨工作区说明 |

---

## 6. 跨插件耦合与规范检查清单

- [ ] `plugins/auto_pack/` 内零 `import plugins.vcs_manager` / `import plugins.remote_sdk` / `import plugins.remote_bridge` / `import plugins.oss_publisher`。
- [ ] `plugins/vcs_manager/` 内零 `import plugins.auto_pack` / `import plugins.remote_sdk`（进程清理通过可选 `pre_cleanup_hook` 注入）。
- [ ] `plugins/remote_sdk/` 内零 `import plugins.auto_pack` / `import plugins.vcs_manager`。
- [ ] `launcher/process_utils.py` 零业务插件名硬编码（纯 OS 工具）。
- [ ] 不新增 UI 表格或菜单扩展点（不触及 `QHeaderView.Interactive` 要求）。
- [ ] `svn cleanup` 失败绝不放行进入 `svn update`，绝不掩盖原始 `E155009`/`E720005` 错误。
- [ ] 上报至 ERP / Bot 的 `reason`、`summary`、`blocked_files` 均不含绝对盘符、URL、密钥或堆栈。
- [ ] 未连接受管通道或可选依赖缺失时零报错、零阻塞。
- [ ] 所有 Python 命令与测试均使用项目 `.conda` 环境运行。

---

## 7. 待用户审阅确认的决策点

请在审阅后确认以下设计选择（如无异议可直接回复“确认执行”）：

1. **远程无人值守（`unattended=True`）遇锁/不完整时是否自动清理**：推荐 **是**——与本地一致先清理残留进程再执行仓库根目录 `svn cleanup`（清理成功继续更新打包；清理失败立即置 `FAILED` 并通过 `pack.event` 上报真实错误码与阻塞相对路径）。是否确认？
2. **中断清理时是否终止关联当前工程的 GUI `UnrealEditor.exe`**：
   - 推荐默认：**失败/取消/关闭时清理**全部匹配当前工程路径的 `UnrealEditor.exe` 与构建进程（绝不杀其他工程窗口或 `protected_pids`）；
   - 请确认在 **暂停（`PAUSED`）** 场景下（如人工待排查 SVN 冲突），是否也强杀关联当前工程的 GUI `UnrealEditor.exe`，还是**暂停态仅清理构建工具与 `svn.exe`**、仅在失败/取消/根目录 `cleanup` 前清理 `UnrealEditor.exe`？
3. **无路径参数的 `svn.exe` 与 `TortoiseProc.exe` 处理策略**：推荐 **保守安全策略**——`svn.exe` 仅在属于 UUL 后代、或命令行/`cwd` 命中当前 `wc_root` 时强杀，无法判定归属的 `svn.exe` 及 GUI `TortoiseProc.exe` 仅记录警告日志提示人工排查（不盲杀其他项目的 TortoiseSVN 操作）。是否接受？
4. **`E720005` 解除只读属性范围**：推荐 **仅针对 `E720005` stderr 明确点名且校验位于 `wc_root` 内的目标文件 / `.svn/tmp/svn-*`（排除 `.svn/wc.db*`、目录与重解析点）清除只读位，并最多重试 1 次 `svn cleanup`**。是否同意？
5. **实施批次与版本号合并**：本规划与磁盘不足告警、SVN 冲突告警共用 `PackExecutor.finished_detail` / `machine_alert` / `remote_sdk/alerts.py`，请指示是**三者合并一轮提交实施**，还是**分批依次实施**？
6. **是否把 `plugins/oss_publisher/slimming/vcs_backend.py`（B1）纳入本轮**：推荐 **一期不改**（先聚焦 `auto_pack` + `vcs_manager` + `remote_sdk` + `launcher/process_utils.py`）；如确认纳入，我将在修改前先更新并推送 `OSS_DEV_HANDOFF.md`。

---

## 8. 确认声明

> **当前状态**：本阶段仅编写了 2 份简体中文开发文档（本文与 [HANDOFF_ERP_SVN_LOCK_CLEANUP_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_SVN_LOCK_CLEANUP_ALERT.md)），**尚未修改任何业务代码、插件版本号或测试代码**。  
> **执行前提**：请用户审阅本文及第 7 节决策点；**只有在用户明确确认执行后**，才可按 `A1` → `A6` 顺序开始正式编码与验证。
