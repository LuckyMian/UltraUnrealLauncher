# SVN 同步未完成误放行及后台子进程树（SVN / Cook）残留修复规划

- **文档状态**：已完成实现与全量回归验证（2026-12-16，228/228 通过）
- **创建日期**：2026-12-16
- **涉及模块与插件**：
  - `launcher/`：新增纯 OS 级进程树 / Windows Job Object 基础设施（`launcher/process_utils.py`，无业务耦合、不硬编码插件）
  - `plugins/oss_publisher/`（当前 `v1.11` → 计划 `v1.12`）
  - `plugins/auto_pack/`（当前 `v1.13` → 计划 `v1.14`）
  - `plugins/vcs_manager/`（当前 `v1.2` → 计划 `v1.3`）
- **跨插件耦合检查**：
  - `auto_pack`、`oss_publisher`、`vcs_manager` 之间继续严禁顶层硬 `import`，仍通过 `PluginContext.get_service("oss.publisher")` / `get_service("vcs.checker")` 通信；
  - `launcher/process_utils.py` 仅提供操作系统级进程树生命周期管理能力，不涉及任何具体插件或业务逻辑；各插件缺失或禁用时互不影响。
- **跨工作区协作提醒**：
  - 本任务涉及 `plugins/oss_publisher/`，在用户确认并正式修改代码**之前**，须先按 `AGENTS.md` 规范更新 `OSS_DEV_HANDOFF.md` 并推送至远端；完成后再同步更新状态并推送。

---

## 一、问题复盘与根因定位

结合 `2026-12-16` 实机日志（`logs/oss_publisher/20261216-155025-07c7d073`、`20261216-183442-69ea6c79`、`20261216-183945-e1100928` 及 `auto_pack_timing.jsonl`）与源码排查，三个 Bug 的精确根因如下：

### Bug 1：SVN 未更新完 / 工作副本不完整就标记成功并进入下一步
现场表现为：上次全量 `checkout` 中断后重启自动打包，步骤 3 耗时 303 秒后显示 `success`，但目录中连 `.uproject`、`Config`、`Plugins`、`Source` 都未拉完，紧接着进入步骤 5（构建运行时）0.45 秒即报错 `工程根目录必须包含唯一 .uproject`。

根因由 **4 处叠加漏洞** 导致：
1. **不完整 `.svn` 被误当成完整离线备份**：`plugins/oss_publisher/slimming/operations.py:419` 的 `run_slim_restore()` 仅判断 `(root / '.svn').is_dir()` 就执行离线 `svn revert -R`。当 `.svn` 是上次中断 `checkout` 留下的 `incomplete` 工作副本时，`svn revert -R` 无法补全未下载的文件，2 秒返回 `ok: True`。
2. **`svn status --show-updates` 超时错误被静默吞掉**：`plugins/vcs_manager/__init__.py:62` `_run_cli_sync()` 默认 `timeout=300` 秒；当 `inspect_svn_repo()` 超时返回 `{"ok": False, "error": "...timed out..."}` 时，`plugins/auto_pack/orchestrator.py:522-546` 在非无人值守模式下**未校验 `checked.get("ok")`**，直接吞错继续往下走。
3. **未终结的 `RUNNING` 决策被当成 `SUCCESS` 放行**：`orchestrator.py:546` 再次调用 `decide_project_sync()` 仍返回 `Decision(ok=True, action="revert_and_update", status=NodeStatus.RUNNING)`；后续代码仅处理了 `action == "cleanup_and_reinspect"`、`action == "update"` 与 `status in {PAUSED, FAILED}`，第 567 行把其余所有状态一律写入 `NodeStatus.SUCCESS` 放行。
4. **`incomplete` 状态未暴露且缺少终态门禁**：`plugins/vcs_manager/svn_client.py` 虽解析了 `wc-status item="incomplete"`，但未纳入 `local_changes` / `remote_updates` / `locked` 之外的独立告警字段，导致不完整工作副本可能被误判为 `clean=True`；同时步骤 3 结束前未校验 `.uproject` 与工作副本完整性。

### Bug 2：关闭启动器或取消任务后，`svn.exe` 后台进程不会关闭
现场表现为：`18:30:07` 关闭启动器后，`worker.py` 退出，但 `svn.exe`（PID `23708`）成为孤儿进程继续在后台写入，与用户后续手动 TortoiseSVN Update 撞车触发 `Skipped obstructing working copy`。

根因：
1. **`auto_pack` 取消/关闭断链**：`plugins/auto_pack/orchestrator.py:306-357` 的 `_run_worker()` 将 `job` 与 `QEventLoop` 作为局部变量运行，既未保存 `job` 引用，也未在循环内响应 `cancel_event`。`orchestrator.cancel()` / `shutdown()` 无法停止正在运行的 `WorkerJob`。
2. **`WorkerJob` 强杀只杀 `worker.py` 不杀子进程树**：`plugins/oss_publisher/page.py:323-345` 中 `shutdown()` 仅等 `300 ms`（`cancel()` 等 `1500 ms`）就调用 `self.process.kill()`。Windows 下 `TerminateProcess` 仅杀 `worker.py` 自身，其子进程 `svn.exe` 直接被放生。
3. **`vcs_manager` 同步 CLI 不可取消且无进程树清理**：`plugins/vcs_manager/__init__.py:62` `_run_cli_sync()` 使用阻塞 `subprocess.run()`，无法响应 `cancel_event` 与插件 `shutdown()`；`plugins/vcs_manager/runner.py`（`CommandRunner`）与 `plugins/oss_publisher/slimming/vcs_backend.py`（`run_svn_command`）终止时均未按进程树清理。

### Bug 3：关闭启动器或取消任务后，Cook / Stage / Build 后台进程不会关闭
根因与 Bug 2 同源，外加一处 **`cooker.py` 专属阻塞陷阱**：
1. **阻塞式 `readline()` 导致取消信号失效**：`plugins/oss_publisher/packer/cooker.py` 的 `_stream_cook_pass`（L839）、`_stream_stage_pass`（L903）、`run_build_editor`（L1470）均在主线程直接 `for raw in iter(process.stdout.readline, b""):`。当 UE Cook / Shader 编译静默无日志输出时，主线程死死阻塞在 `readline()`，无法醒来检查 `cancel_event`。
2. **`worker.py` 被强杀后整棵 UE 进程树存活**：等待超时后 `WorkerJob` 调用 `self.process.kill()` 秒杀 `worker.py`，`cooker.py` 中的 `except BaseException: _terminate(process)` 根本没有机会运行，导致 `RunUAT.bat` → `AutomationTool.exe` → `UnrealEditor-Cmd.exe` → `ShaderCompileWorker.exe` 整棵进程树全部残留后台。

---

## 二、任务层级拆分与编号

### `A1` 增强 SVN `incomplete` 状态识别与不完整工作副本续拉能力（`vcs_manager` + `oss_publisher/slimming`）
- **`A1-1`**：升级 `plugins/vcs_manager/svn_client.py` 与 `plugins/vcs_manager/__init__.py` 的状态模型与检查服务：
  - `SvnStatusEntry` 新增 `is_incomplete` 属性（`item_status == "incomplete"`）；`SvnStatusSummary` 新增 `incomplete_entries` 与 `has_incomplete` 属性。
  - `inspect_svn_repo()` 返回结构新增 `incomplete: bool`、`incomplete_items: list[dict]`、`timed_out: bool` 字段；`clean` 字段必须满足 `not summary.has_incomplete`。
  - `inspect_svn_repo()`、`cleanup_svn_repo()`、`update_svn_repo()` 均新增可选参数 `cancel_event: threading.Event | None = None` 与可配置超时；对大仓库/慢服务端场景：
    - `inspect_svn_repo` 允许更稳健的超时上限（或按需调优）并在超时时明确返回 `ok=False, timed_out=True, error="SVN 状态检查超时（...秒）..."`。
    - `update_svn_repo` 采用“活动输出空闲超时（例如无任何输出持续 N 秒才判定卡死）”替代固定总时长 1800 秒硬超时，避免慢速但仍在正常传输的大仓库 `update` 中途被强杀；同时支持 `cancel_event` 即时中断。
- **`A1-2`**：升级 `plugins/oss_publisher/slimming/vcs_backend.py` 与 `plugins/oss_publisher/slimming/operations.py`：
  - 在 `SvnSlimBackend` 新增本地工作副本完整性探测方法（纯本地不联网执行 `svn status --xml --non-interactive` 检查 `incomplete` / 缺失核心项）及断点续拉方法 `resume_incomplete_checkout(project_root, ...)`（先 `svn cleanup` 解除遗留锁，再执行 `svn update --non-interactive --accept postpone` 补全工作副本）。
  - 修改 `run_slim_restore()`：当 `(root / '.svn').is_dir()` 时，先探测工作副本是否处于 `incomplete`（或 `svn revert -R` 后仍缺失 `.uproject`）；若为 `incomplete`，自动转为 `cleanup + svn update` 断点续拉补全并在日志明确提示，绝不以离线 `revert` 假成功返回。

### `A2` 修复 `auto_pack` 步骤 3 决策漏洞与终态完整性门禁（`auto_pack`）
- **`A2-1`**：升级 `plugins/auto_pack/decision.py` 中的 `decide_project_sync()`：
  - 优先处理 `state.get("svn_check_failed")` / `state.get("ok") is False`（如 `inspect_svn_repo` 失败或超时）：直接返回 `Decision(False, "error", f"SVN 状态检查失败：{error}", NodeStatus.FAILED)`（若是 `locked=True` 且未重试过则走 `cleanup_and_reinspect`），绝不静默放行。
  - 优先处理 `state.get("incomplete") is True`：返回 `Decision(True, "update", "检测到 SVN 工作副本不完整（上次拉取中断），将自动 cleanup 并执行 svn update 续拉补全", NodeStatus.RUNNING, {"incomplete": True})`。
- **`A2-2`**：加固 `plugins/auto_pack/orchestrator.py` 步骤 3（`StepId.PROJECT_SYNC`）编排逻辑：
  - 调用 `vcs.checker.inspect_svn_repo`、`cleanup_svn_repo`、`update_svn_repo` 时透传 `cancel_event=self.cancel_event`（采用向后兼容的可选参数探测，防止第三方/mock 服务未接收该参数报错）。
  - 显式检查 `checked` 返回值：
    - 若取消，立即按取消退出；
    - 若 `not checked or checked.get("ok") is False`：若 `checked.get("locked")` 允许自动执行一次 `cleanup_svn_repo` 并复检；若仍失败或超时，立即标记步骤 3 为 `NodeStatus.FAILED` 并终止流水线，把完整错误（如超时、网络/服务端异常）展示给用户。
  - 若 `project_decision.action == "update"`（含 `incomplete` 续拉）：
    - 若存在 `incomplete` 或锁，先执行 `cleanup_svn_repo` 再执行 `update_svn_repo`；
    - `update_svn_repo` 失败/取消/冲突时必须中止，不得继续下一步；
    - `update_svn_repo` 成功后，重新执行本地 `inspect_svn_repo(include_remote=False)` 核验是否仍存在 `incomplete` 或冲突，并刷新 `state = inspect_project_state(preset)`。
  - **严格终态门禁**（替换原有把任意非 `PAUSED/FAILED` 状态一律当作 `SUCCESS` 的漏洞）：
    - 严禁将仍处于 `NodeStatus.RUNNING` 的未消化决策（例如二次 `revert_and_update`）当作成功；
    - 步骤 3 结束前强制校验：非 `local_only` 且目录存在 `.svn` 时，必须满足 `not incomplete` 且 `state.get("has_uproject")`（存在唯一 `.uproject`），否则直接以明确错误信息标记步骤 3 `FAILED`，杜绝残缺工作副本流入步骤 4/5。

### `A3` 新增操作系统级进程树管理与 Windows Job Object 基础设施（`launcher/`）
- **`A3-1`**：新增 `launcher/process_utils.py`（纯基础工具，零业务耦合）：
  - 实现 `ProcessTreeJob`（Windows 基于 `ctypes` 调用 `CreateJobObjectW` + `SetInformationJobObject(JobObjectExtendedLimitInformation, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)` + `AssignProcessToJobObject` + `TerminateJobObject`；非 Windows 提供安全空实现/进程组封装）：
    - 绑定到目标进程 PID 后，无论目标进程孵化多少层子进程（`worker.py -> cmd.exe -> RunUAT.bat -> AutomationTool.exe -> UnrealEditor-Cmd.exe -> ShaderCompileWorker.exe` 或 `worker.py -> svn.exe`），均自动继承该 Job；
    - 主动调用 `terminate()` 可通过内核一次性清剿整棵进程树；
    - 即便主程序崩溃、强退或句柄关闭，Windows 内核也会自动终止整个进程树，彻底杜绝孤儿进程。
    - 兼容旧环境或受限沙箱：`AssignProcessToJobObject` 失败时安全降级记录调试日志而不阻断启动，配合 `taskkill /T /F /PID` 兜底。
  - 实现 `terminate_process_tree(pid, process=None, job=None, grace_sec=0.0)` 统一进程树清理函数（Windows：`job.terminate()` + `taskkill /T /F /PID` + `process.kill()`；POSIX：`os.killpg`）。
  - 实现线程安全的 `ActiveSubprocessRegistry`：登记当前存活的 `Popen` 与 `ProcessTreeJob`，提供 `terminate_all()` 供插件 `shutdown()` 一键清场。

### `A4` 根治 `oss_publisher` 后台进程树残留（Cook / Stage / Build / UnrealPak / Slim SVN）
- **`A4-1`**：重构 `plugins/oss_publisher/page.py` 中的 `WorkerJob`：
  - 在 `QProcess.started` 时获取 `self.process.processId()` 并立即绑定到 `ProcessTreeJob`（`KILL_ON_JOB_CLOSE`）。
  - 新增内部 `_force_kill_tree()`：先通过 `ProcessTreeJob.terminate()` + `terminate_process_tree(pid)` 清理整棵进程树，再确保 `QProcess` 退出并释放 Job 句柄。
  - `cancel()`：触发取消文件后，将 `kill_timer` 的超时回调从 `self.process.kill` 改为 `self._force_kill_tree`（优雅等待窗口由 `1500 ms` 调整为 `3000 ms`，让 `worker.py` 有充足时间正常收尾；超时则连根杀整棵树）。
  - `shutdown()`：先触发取消文件并等待短暂优雅退出（`1500 ms`），若仍未结束则调用 `_force_kill_tree()` 并 `waitForFinished(2000)`，确保窗口关闭瞬间整棵进程树被彻底清空。
  - 检查并加固 `OssPublisherPage._engine_process`、`SlimmingTab`、`DiffDialog`、`RemoteDialog` 的 `shutdown()`，统一接入进程树清理。
- **`A4-2`**：重构 `plugins/oss_publisher/packer/cooker.py` 的 3 处子进程流式读取（解决 Cook / Stage / Build 静默期无法取消问题）：
  - 抽取公共非阻塞流式运行器 `_run_streaming_process(...)`，替换 `_stream_cook_pass`（L837）、`_stream_stage_pass`（L901）、`run_build_editor`（L1468）中阻塞主线程的 `for raw in iter(process.stdout.readline, b""):`。
  - 使用后台守护线程读取 `stdout` 并推入 `queue.Queue`（或线程安全回调），主循环每 `50 ms` 检查 `cancel_event` 与 `process.poll()`；子进程启动后立即绑定 `ProcessTreeJob`。
  - 一旦检测到 `cancel_event.is_set()`，**无需等待 UE 打印下一行日志**，立即调用 `terminate_process_tree(process.pid, process, job=job)` 杀光 `RunUAT.bat`、`AutomationTool.exe`、`UnrealEditor-Cmd.exe`、`ShaderCompileWorker.exe` 并立即抛出 `PackError("操作已取消", "ERR_CANCELLED")`。
- **`A4-3`**：加固 `plugins/oss_publisher/slimming/vcs_backend.py` 与 `plugins/oss_publisher/packer/unrealpak.py`：
  - `run_svn_command()` 启动 `svn.exe` 时绑定 `ProcessTreeJob`，取消/异常退出时调用 `terminate_process_tree(proc.pid, proc, job=job)`，并在 `finally` 中安全释放句柄与管道。
  - `unrealpak.py` 复用 `ProcessTreeJob` 与 `terminate_process_tree`。

### `A5` 打通 `auto_pack` 与 `vcs_manager` 的全链路取消与退出清场
- **`A5-1`**：重构 `plugins/auto_pack/orchestrator.py` 的 `_run_worker()` 与取消/关闭链路：
  - `PipelineWorker` 保存 `_active_job` 与 `_active_loop`（加锁保护），并在 `_run_worker()` 期间启动轻量 `QTimer`（如每 `100 ms`）监测 `self.cancel_event`；同时暴露线程安全的 `cancel_active_job()` 信号/方法。
  - 当 `AutoPackOrchestrator.cancel()` 被调用时，除了 `self.cancel_event.set()`，立即通知 `PipelineWorker` 调用活跃 `job.cancel()`；当 `shutdown()` 被调用时，立即触发 `job.shutdown()`（连根终止进程树）并等待工作线程退出（上限提升至 `5000 ms`），彻底消除孤儿 `worker.py` / `svn.exe` / Cook 进程。
- **`A5-2`**：重构 `plugins/vcs_manager/__init__.py` 与 `plugins/vcs_manager/runner.py`：
  - 将 `_run_cli_sync()` 改造为基于 `subprocess.Popen` + `ProcessTreeJob` + 后台流式读线程 + `cancel_event` 轮询 + `ActiveSubprocessRegistry` 登记，支持“无输出空闲超时”与“总超时”两种策略；
  - `VcsCheckerService.shutdown()` 调用 `ActiveSubprocessRegistry.terminate_all()`，确保关闭启动器时立刻杀掉所有运行中的 `svn status` / `svn update` / `svn cleanup` / `git fetch` 子进程；
  - `CommandRunner`（`plugins/vcs_manager/runner.py`）在进程启动后绑定 `ProcessTreeJob`，`cancel()` / `shutdown()` / `_on_timeout()` 统一调用 `terminate_process_tree()`。

### `A6` 自动化测试与回归验证
- **`A6-1`**：新增专项测试文件：
  1. `tests/test_process_tree_cleanup.py`：
     - 启动真实的多层嵌套子进程树（父 Python → 子 `cmd`/Python → 孙睡眠进程），分别验证 `ProcessTreeJob.terminate()`、`terminate_process_tree()` 以及持有 Job 的父进程关闭/销毁时，**整棵进程树（含孙进程）100% 退出无残留**。
  2. `tests/test_auto_pack_svn_sync_guard.py`：
     - 覆盖：上次 `checkout` 中断遗留 `incomplete` `.svn` 时 `run_slim_restore` 自动走 `cleanup + update` 续拉而非假成功；
     - 覆盖：`inspect_svn_repo` 超时（`ok=False, timed_out=True`）或报错时，步骤 3 严格 `FAILED` 拦截，绝不进入步骤 4/5；
     - 覆盖：`decide_project_sync` 识别 `incomplete` 强制触发 `update`；
     - 覆盖：步骤 3 结束前缺少 `.uproject` 或仍 `incomplete` 时被终态门禁阻断。
  3. `tests/test_cook_and_svn_cancel_cleanup.py`：
     - 模拟静默无输出的 Cook 子进程树（孵化子进程后 `sleep` 不打印 stdout），触发 `cancel_event` 后验证 **1 秒内** 即时返回取消且父/子进程全部退出；
     - 模拟 `AutoPackOrchestrator` 运行 `_run_worker` 期间调用 `cancel()` 与 `shutdown()`，验证 `WorkerJob` 及其子进程树被彻底终止且线程干净退出。
- **`A6-2`**：运行全量相关回归测试：
  - `tests/test_oss_*.py`、`tests/test_auto_pack_*.py`、`tests/test_vcs_*.py`、`tests/test_plugin_versions.py` 与插件加载集成测试，确认全部通过。

### `A7` 跨工作区交接、版本升级与 README 更新
- **`A7-1`**：编码开始前，先更新 `OSS_DEV_HANDOFF.md` 声明正在修改 `plugins/oss_publisher/` 的具体文件与阶段，并提交推送至远端。
- **`A7-2`**：全部修复并测试通过后，按小/常规修改（`+0.1`）更新各改动插件的版本号与 `README.md` 更新日志顶部：
  - `plugins/oss_publisher/__init__.py` & `plugins/oss_publisher/README.md`：`1.11` → `1.12`
  - `plugins/auto_pack/__init__.py` & `plugins/auto_pack/README.md`：`1.13` → `1.14`
  - `plugins/vcs_manager/__init__.py` & `plugins/vcs_manager/README.md`：`1.2` → `1.3`
  - 同步更新 `OSS_DEV_HANDOFF.md` 为已完成并推送。

---

## 三、待确认细节（供审阅）

1. **SVN 超时策略**：
   - `svn status --show-updates`（状态比对）：建议将默认超时由 `300s` 放宽至 `600s`（大仓库 + 服务端高负载时减少误报超时），但**一旦真的超时则明确失败/暂停报错，绝不静默跳过**；
   - `svn update`（续拉/更新）：建议改为**无输出空闲超时（如 600 秒无任何文件/日志输出才算卡死）**，只要 SVN 仍在持续吐出更新文件就不因总时长超过 30 分钟而被误杀。
2. **关闭启动器时的行为**：
   - 窗口关闭时直接自动清理所有由本启动器拉起的后台任务进程树（`worker.py`、`svn.exe`、`RunUAT.bat`、`UnrealEditor-Cmd.exe`、`ShaderCompileWorker.exe`、`UnrealPak.exe`），但**不会影响**用户手动打开的外部独立进程（如手动启动的 TortoiseSVN 或独立的 UE 编辑器窗口）。
3. **本机当前残留工作副本说明**：
   - 本修复文档仅作规划，尚未改动任何代码；若你希望继续把当前 `E:\CS_JianFaWangJiang` 剩下的部分拉完，可以先用 TortoiseSVN 对 `E:\CS_JianFaWangJiang` 做一次 `Cleanup` + `Update`。

请审阅上述规划文档，确认无误后我将按 `A7-1`（先推交接文档）→ `A1` → `A6` → `A7-2` 的顺序开始实施。
