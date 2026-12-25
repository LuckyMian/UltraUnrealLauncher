# UUL 开发规划：中断后台进程清理与 SVN 工作副本锁死（E720005 / E155037）严格清理

- **文档状态**：**规划完成，待用户审阅确认后方可执行编码**（当前未修改任何业务代码、插件版本号或测试代码）
- **编制日期**：`2026-12-25`
- **文档职责**：聚焦 **UUL 侧进程清理与 SVN 仓库根目录严格锁清理**（`launcher/process_utils.py`、`plugins/auto_pack/`、`plugins/vcs_manager/`）。
  - *注：清理失败后向云天明 Bot / ERP 的双端提醒改造（`PackExecutor.finished_detail` / `machine_alert` 与 `remote_sdk`）已统一抽离至 [DEV_PLAN_AUTOPACK_BOT_ALERTS_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_BOT_ALERTS_UUL.md)。*
  - *注：SVN 默认仅拉取与无人值守暂停锁死修复见 [DEV_PLAN_AUTOPACK_SVN_PULL_AND_PAUSE_FIX_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_SVN_PULL_AND_PAUSE_FIX_UUL.md)。*
- **关联事故日志**（`2026-12-24` 项目 `WH_BYBinJiangYuan`）：
  - `13:14:31`（`run_id=f9b97349...`）：`svn update` 触发 `E155009`（WC DB work queue item 19999）+ **`E720005`**（无法将 `.svn/tmp/svn-D06DFB98` 移至 `Content/WH_UI/WBP_TextRoll.uasset`：拒绝访问）。
  - `13:16:48`（`run_id=bf937af3...`）：`svn.log` 检测到 `locked=true, incomplete=true`，但 UUL 调用 `svn cleanup` 后**静默丢弃失败返回值**并继续调用 `svn update`，最终抛出误导性的 **`E155037: Previous operation has not finished`**，真实 `E720005` 阻塞文件被彻底掩盖。
  - *对照*：`13:19:15`（`run_id=34c4fab8...`）外部占用解除后，`cleanup + update` 仅用 `2.6s` 恢复并完成 `1.90` 打包发布（实机日志亦证实 UE 5.7 编译宿主为 `dotnet.exe "...\UnrealBuildTool.dll" ... -Project=E:\...`）。
- **涉及模块与插件版本规划**：
  - `launcher/process_utils.py`（纯 OS 级通用进程枚举与定向终止，零业务硬编码）
  - `plugins/vcs_manager/`（`1.4` → **`1.5`**）、`plugins/auto_pack/`（`1.15` → **`1.16`**，与其余 UUL 规划合并推送计为一次版本更新）
  - `plugins/oss_publisher/`（`1.13`，**一期不改动**；其 `slimming/vcs_backend.py` L523/L559 同源丢弃 `cleanup` 返回值列为可选二期 `B1`，改动前须先更新并推送 `OSS_DEV_HANDOFF.md`）

---

## 1. 现状根因清单

| 缺陷类别 | 现状问题 | 精确代码位置 |
| --- | --- | --- |
| **丢弃 `cleanup_svn_repo()` 返回值（`auto_pack`）** | 步骤 3 全部 **3 处**调用均忽略返回值，失败后仍继续 `inspect` 或 `svn update`，导致被 `E155037` 掩盖。 | [orchestrator.py L655](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L655)、[L703](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L703)、[L722](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L722) |
| **丢弃 `cleanup_svn_repo()` 返回值（`vcs_manager`）** | `update_svn_repo()`（L450/L452）与 `sync_single_repo()`（L539/L590）均未校验 `cleanup` 返回值即盲目重试 `svn update`。 | [vcs_manager/\_\_init\_\_.py L450](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L450)、[L452](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L452)、[L539](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L539)、[L590](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L590) |
| **错误码识别盲区** | `needs_cleanup_from_error()` 未覆盖 `e155037`、`e155009`、`e720005`、`previous operation has not finished`、`failed to run the wc db work queue`。 | [svn_client.py L342-L350](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/svn_client.py#L342-L350) |
| **未确保指向仓库根目录** | `cleanup_svn_repo(target_path)` 直接透传路径，未解析 `wc-root`，传入子目录时可能无法解开根 `.svn/wc.db` 工作队列。 | [vcs_manager/\_\_init\_\_.py L384-L416](file:///e:/UltraUnrealLauncher/plugins/vcs_manager/__init__.py#L384-L416) |
| **中断清理仅限自身子进程树** | 现有 `ProcessTreeJob` / `ActiveSubprocessRegistry` 仅管 UUL 本次启动的子进程，无法清理脱离父进程树或上次崩溃遗留的 `svn.exe` / UE 进程，导致句柄持续占用引发 `E720005`。 | [orchestrator.py L1270-L1305](file:///e:/UltraUnrealLauncher/plugins/auto_pack/orchestrator.py#L1270-L1305)、[launcher/process_utils.py](file:///e:/UltraUnrealLauncher/launcher/process_utils.py) |

---

## 2. 总体技术方案

### 2.1 两层安全进程清理（中断收尾 + `cleanup` 前置抢占）

- **触发时机**：① 自动打包失败 / 暂停 / 取消 / `shutdown()` 时（预检诊断 `diagnostic=true` **不强杀**外部进程）；② 步骤 3 检测到 `locked` / `incomplete` / `E155009` / `E720005` / `E155037` / `E155004` 执行根目录 `svn cleanup` 之前（等待 OS 句柄释放 `<= 2.0s`）。
- **两层顺序**：**先**终止第一层 UUL 自身记录的子进程树（`WorkerJob` / `ActiveSubprocessRegistry`），**再**执行第二层定向残留进程扫描（总预算 `8s`，`shutdown()` 压缩至 `3s`，加防重入锁且不阻塞 Qt 主线程）。
- **进程枚举**：优先 `psutil.process_iter`；缺 `psutil` 时 Windows 回退 `Get-CimInstance Win32_Process | ConvertTo-Json`（隐藏窗口、`10s` 超时）。
- **安全匹配规则**（`launcher/process_utils.py` 提供零业务耦合通用函数；`plugins/auto_pack/process_cleanup.py` 封装 UE/SVN 规则与脱敏审计日志写入 `process_cleanup.jsonl`）：

| 类别 | 映像名（不区分大小写） | 允许终止的精确条件 | 绝不误杀边界 |
| --- | --- | --- | --- |
| **绝对保护** | 当前 UUL PID 及祖先链、`protected_pids`、系统关键进程（`explorer`/`svchost`/`csrss`/`wininit`/`services`/`lsass`/`dwm`/`conhost`）、`TortoiseProc.exe` | — | **永不终止**（`TortoiseProc.exe` 仅记警告） |
| **SVN 命令行** | `svn.exe` | UUL 后代 PID，或命令行 / `cwd` 命中当前 `wc_root` | 指向其他仓库或无法判定归属的 `svn.exe` 默认不盲杀（记警告） |
| **UE 编辑器 / 命令行** | `UnrealEditor.exe`、`UnrealEditor-Cmd.exe` | UUL 后代 PID，或命令行包含当前 `project_root` / `uproject_path` | 打开其他工程的 `UnrealEditor.exe` 绝不误杀 |
| **UE 构建工具** | `UnrealBuildTool.exe`、`AutomationTool.exe`、`UnrealPak.exe`、`RunUAT.bat`（`cmd.exe`） | UUL 后代 PID，或命令行包含当前 `project_root` / `uproject_path` / 输出目录 | 其他工程构建任务不杀 |
| **UE 5.7 .NET 宿主** | `dotnet.exe` | 命令行**同时**包含 `UnrealBuildTool.dll` / `AutomationTool.dll` **且** 包含当前工程路径/目标 | **严禁**无条件杀无关 `dotnet.exe` |
| **Shader / 崩溃报告** | `ShaderCompileWorker.exe`、`CrashReportClient*.exe` | 父/祖先 PID 命中待清理的本工程 UE 进程，或命令行包含当前 `project_root` | 其他工程并行编译进程不杀 |

### 2.2 仓库根目录严格 `svn cleanup` 与根因零掩盖

1. **`plugins/vcs_manager/svn_client.py`**：
   - 扩展 `needs_cleanup_from_error()`：识别 `e155037`、`e155009`、`previous operation has not finished`、`failed to run the wc db work queue` 及带工作副本上下文（`.svn`/`move`/`work queue`/`cleanup`/`pristine`）的 `e720005`。
   - 新增 `parse_svn_error_details(stderr, stdout, wc_root)`：提取去重 `error_codes`、`blocked_paths`、`blocked_rel_paths`（脱敏相对路径）、`access_denied`、`work_queue_stuck`。
   - 新增 `resolve_wc_root_fallback(target_path)`（向上查找最近含 `.svn` 目录，避免误清父仓库）。
   - 新增 `clear_readonly_for_paths(wc_root, paths)`：仅在 `E720005` 时针对严格校验 `is_relative_to(wc_root)` 的阻塞文件或 `.svn/tmp/svn-*` 去除只读位（拒绝目录、symlink/junction 与 `.svn/wc.db*`）。
2. **`plugins/vcs_manager/__init__.py`**：
   - 新增 `resolve_svn_wc_root(target_path)`（先 `svn info --show-item wc-root` 短超时 `15s`，失败走 `resolve_wc_root_fallback`）。
   - 升级 `cleanup_svn_repo(target_path, *, ..., auto_clear_readonly=False, pre_cleanup_hook=None)`：始终对 `wc_root` 执行清理；支持可选注入 `pre_cleanup_hook`（保持 `vcs_manager` 零硬编码 UE 逻辑）；`E720005` 解除只读后最多重试 1 次（总 `<= 2` 次）；返回包含 `ok`、`wc_root`、`attempts`、`error_codes`、`blocked_paths`、`blocked_rel_paths`、`readonly_cleared`、`access_denied` 的向后兼容字典。
   - **修复 `update_svn_repo()`（L450/L452）与 `sync_single_repo()`（L539/L590）**：严格校验 `cleanup` 返回值——`cancelled=True` 立即取消退出；`ok=False` **立即失败返回**（带 `failed_phase="cleanup"`、`cleanup_ok=False` 与真实 `error_codes`/`blocked_rel_paths`），**严禁**再盲目重试 `svn update` 掩盖为 `E155037`；仅 `ok=True` 时重试 1 次 `svn update`。
3. **`plugins/auto_pack/orchestrator.py`**：
   - 封装 `_cleanup_repo_root_strict(checker, root, *, reason, orig_error="")`，替换 L655 / L703 / L722 全部 3 处丢弃返回值调用，并对 `update_svn_repo` 签名兼容注入 `pre_cleanup_hook`。
   - **远程 `unattended` 统一接入**：本地与远程遇 `locked` / `incomplete` 均先清理残留进程再执行仓库根目录 `svn cleanup`；成功则继续 `svn update` 与打包；失败立即置 `NodeStatus.FAILED`（若 `cancelled=True` 则按取消退出）。
   - **结构化失败字段落盘**：在步骤 3 `result` 写入 `failure_kind="svn_lock_cleanup_failed"`、`error_codes`、`blocked_files`（最多 10 条脱敏相对路径）、`blocked_files_truncated`、`cleanup_attempts`、`access_denied`、`readonly_cleared`、`process_cleanup`、`original_error_summary` 与脱敏 `message`（`<= 240` 字符），直接供 [统一提醒文档](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_BOT_ALERTS_UUL.md) 消费。

---

## 3. 任务层级拆分与执行计划

> 当前全部任务均待用户审阅确认后方可执行编码。

- **A1：安全策略冻结**
  - **A1-1**：确认第 5 节决策点（`unattended` 自动清理、暂停态是否杀 GUI `UnrealEditor.exe`、无路径 `svn.exe` 策略、`E720005` 去只读范围、是否纳入二期 `B1`）。
- **A2：通用 OS 进程清理与 UE/SVN 业务规则**
  - **A2-1**（`launcher/process_utils.py`）：新增 `ProcessSnapshot`、`ProcessCleanupReport`、`list_processes()`、`get_ancestor_pids()`、`collect_descendant_pids()`、`terminate_matching_processes()`（零业务硬编码）。
  - **A2-2**（`plugins/auto_pack/process_cleanup.py`，新增）：实现 UE/SVN 安全匹配器（含 UE 5.7 `dotnet.exe` 宿主与 `ShaderCompileWorker` 后代级联）与脱敏审计日志。
- **A3：`vcs_manager` 根目录清理与严格校验（`1.4` → `1.5`）**
  - **A3-1**（`plugins/vcs_manager/svn_client.py`）：扩展 `needs_cleanup_from_error()`；新增 `parse_svn_error_details()`、`resolve_wc_root_fallback()`、`clear_readonly_for_paths()`。
  - **A3-2**（`plugins/vcs_manager/__init__.py`）：新增 `resolve_svn_wc_root()`；升级 `cleanup_svn_repo()`；修复 `update_svn_repo()`（L450/L452）与 `sync_single_repo()`（L539/L590）严格校验返回值。
- **A4：`auto_pack` 步骤 3 集成与中断两层清理**
  - **A4-1**（`plugins/auto_pack/orchestrator.py`）：实现 `_cleanup_repo_root_strict()` 替换 L655/L703/L722，接入 `unattended` 锁清理、检测 `update_svn_repo` 的 `failed_phase == "cleanup"`，落盘结构化失败字段。
  - **A4-2**（`plugins/auto_pack/orchestrator.py`）：在 `_finish()`（`not ok and not diagnostic`）、`cancel()`、`shutdown()` 接入两层进程清理与 `process_cleanup.jsonl` 审计日志。
- **A5：专项测试与回归验证**
  - **A5-1**（新增 `tests/test_process_residual_cleanup.py`、`tests/test_svn_lock_cleanup_guard.py`，更新 `tests/test_auto_pack_svn_sync_guard.py`）：覆盖进程白名单防误杀、UE 5.7 `dotnet.exe` 与后代清理、子目录解析 `wc_root`、真实 `13:14:31` 日志错误解析、路径逃逸拒绝去只读、清理失败绝不再调 `svn update` 杜绝 `E155037`、清理成功继续流程、中断两层清理。
  - **A5-2**：使用项目 `.conda` 环境运行 `test_process_*.py`、`test_svn_lock_cleanup_guard.py`、`test_auto_pack_*.py`、`test_cook_and_svn_cancel_cleanup.py`、`test_vcs_*.py`、`test_plugins.py`、`test_plugin_versions.py`。
- **附 B1（可选二期，跨工作区）**：修复 `plugins/oss_publisher/slimming/vcs_backend.py`（L523/L559）丢弃 `cleanup` 返回值（改动前必须先更新并推送 `OSS_DEV_HANDOFF.md`）。

---

## 4. 预计改动文件清单

| 文件路径 | 操作 | 所属任务 | 说明 |
| --- | --- | --- | --- |
| `launcher/process_utils.py` | 修改 | A2-1 | 通用进程枚举、祖先/后代追踪与受控定向终止（零业务硬编码） |
| `plugins/auto_pack/process_cleanup.py` | 新增 | A2-2 | UE/SVN 匹配规则与脱敏审计日志 |
| `plugins/vcs_manager/svn_client.py` | 修改 | A3-1 | 错误识别扩展、错误详情解析、`wc_root` 回退与受控去只读 |
| `plugins/vcs_manager/__init__.py` & `README.md` | 修改 | A3-2 | `resolve_svn_wc_root()`、`cleanup_svn_repo()`、`update_svn_repo()`、`sync_single_repo()` 严格校验及版本更新 |
| `plugins/auto_pack/orchestrator.py` | 修改 | A4-1/A4-2 | 替换 L655/L703/L722、中断两层清理、落盘结构化失败字段 |
| `tests/test_process_residual_cleanup.py`、`tests/test_svn_lock_cleanup_guard.py` 等 | 新增/修改 | A5-1 | 安全边界、根目录清理、防 `E155037` 掩盖专项测试 |
| `plugins/oss_publisher/*` | **一期不改动** | — | 见附 `B1` 跨工作区协作说明 |

---

## 5. 待用户审阅确认的决策点

1. **远程无人值守遇锁/不完整是否自动清理**：推荐 **是**——与本地一致先清理残留进程再执行仓库根目录 `svn cleanup`（成功继续打包，失败立即置 `FAILED` 并通知云天明 Bot）。是否确认？
2. **中断清理时是否终止关联当前工程的 GUI `UnrealEditor.exe`**：失败 / 取消 / 关闭 / `cleanup` 前均推荐清理当前工程的 `UnrealEditor.exe`；请确认 **暂停（`PAUSED`）** 场景下（如人工待排查 SVN 冲突）是仅清理构建工具与 `svn.exe`，还是连同当前工程 `UnrealEditor.exe` 一并清理？
3. **无路径信息的 `svn.exe` 与 `TortoiseProc.exe`**：推荐 **保守策略**——仅清理 UUL 后代或命中当前 `wc_root` 的 `svn.exe`，未知归属的 `svn.exe` 与 `TortoiseProc.exe` 仅记警告日志不盲杀。是否接受？
4. **`E720005` 去只读范围**：推荐仅对 `E720005` 点名且严格位于 `wc_root` 内的目标文件 / `.svn/tmp/svn-*`（排除 `.svn/wc.db*`、目录与重解析点）去只读并最多重试 1 次。是否同意？
5. **是否将 `plugins/oss_publisher/slimming/vcs_backend.py`（B1）纳入本轮**：推荐 **一期不改**；如纳入则先更新并推送 `OSS_DEV_HANDOFF.md`。
