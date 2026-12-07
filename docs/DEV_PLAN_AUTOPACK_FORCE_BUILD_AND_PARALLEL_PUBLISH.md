# 开发计划：AutoPack 强制重新编译与构建运行时 & 并行执行发布动作

> **状态**：已完成（单元测试与集成测试全部通过）  
> **所属项目**：Ultra Unreal Launcher（Python 3.12 / PySide6 / `.conda`）  
> **通俗说明**：同步更新于 [SIMPLE_DEVDOC.MD](../SIMPLE_DEVDOC.MD)  
> **涉及插件**：仅修改 `plugins/auto_pack/`（不修改 `plugins/oss_publisher/`，无需跨主机 OSS 占用声明）

---

## 一、需求背景与核心变更

结合实际自动打包使用场景，对 `plugins/auto_pack/` 提出两项核心调整：

1. **自动打包中，无论如何都需要重新编译项目和构建运行时**：
   - **步骤 3（工程编译）**：不再因为检测到旧的 `Editor.target` / `.modules` / DLL 已存在或源码时间戳未变化就跳过编译；只要工程包含 C++ 编译目标（或源码插件），每次自动打包都**强制重新编译 Editor**（仅纯蓝图且无源码插件、UBT 无可编译目标的工程安全跳过，避免 UBT 报错）。
   - **步骤 4（构建运行时）**：不再因为 `Windows`（Staged）目录中已有可执行文件或清单就跳过；每次自动打包都**无论如何强制重新执行 `Build+Stage` 构建运行时**。
     - 保留与步骤 5（自动 Cook）的防重复烘焙联动：若本地已有 `Saved/Cooked/Windows`，步骤 4 执行 `stage(skip_cook=True)`，Cook 决策交给步骤 5；若本地尚无 `Saved/Cooked/Windows`，步骤 4 执行 `stage(skip_cook=False)` 一次完成构建与首次全量 Cook，步骤 5 自动跳过避免重复烘焙两遍。
2. **「发布前检查」暂未开发，但「发布动作」需要真实执行，且二者为并行关系**：
   - 此前勾选 **「打包并发布」** 后，流程在步骤 7 本地打包完成后会停在「发布前检查（暂留）」门禁节点（`PAUSED`）且不会执行发布。
   - 调整后，步骤 7（执行打包）之后拆分为两个**并行分支节点**：
     - **并行分支 A：`发布前检查（暂留）`**：当前暂未开发，在「打包并发布」模式下标记为 `SKIPPED`（提示“发布前检查暂未开发，与发布并行，不阻塞发布”），**不再暂停或阻塞发布动作**；在「本地打包」模式下标记为 `SKIPPED`（本地打包模式，无需检查）。
     - **并行分支 B：`执行发布`**：在「打包并发布」模式下**真实调用 `oss.publisher` 的 `publish` 后台任务**，将步骤 7 刚打包生成的版本发布到 OSS 预设配置的目标存储（兼容仅本地存储、仅云端存储、本地 + 云端双存储并行，以及多吉云 CDN 刷新）；在「本地打包」模式下标记为 `SKIPPED`（本地打包模式，跳过发布）。
   - **预检诊断保护**：点击 **「仅预检诊断」** 时，依然不会执行真实打包与真实发布上传。

---

## 二、跨插件耦合检查（遵守 `AGENTS.md`）

- `plugins/auto_pack/` 继续保持**零跨插件硬导入**（不出现 `from plugins.*` / `import plugins.*`）。
- 发布能力完全通过已注册的 `PluginContext.get_service("oss.publisher")` 调用：
  - `build_operation_params(preset, "publish", {"version": version})`（已验证 `plugins/oss_publisher/service.py` 与 `worker.py` 完整支持 `operation == "publish"`、本地/云端双存储开关、凭证透传与多吉云 CDN 刷新，**无需改动 `plugins/oss_publisher/`**）。
  - `create_worker_job(None)` 与 `get_active_credentials(preset)` 复用现有 `_run_worker()` 机制，日志实时流式输出至主窗口右侧三色日志 CMD 面板。
- 当 `oss.publisher` 插件未启用或缺失时，沿用现有降级提示与禁用启动按钮逻辑，绝不报错。

---

## 三、详细技术改造方案

### 3.1 数据模型调整（`plugins/auto_pack/models.py`）
1. 扩展 `StepId` 为 10 个节点（步骤 0~7 串行，步骤 7 之后为两个并行节点）：
   - `StepId.EXTERNAL_SYNC = 0`（外部仓库同步）
   - `StepId.ENVIRONMENT = 1`（引擎与 MSVC 检查）
   - `StepId.PROJECT_SYNC = 2`（项目同步 / 初始化）
   - `StepId.EDITOR_BUILD = 3`（工程编译）
   - `StepId.RUNTIME_BUILD = 4`（构建运行时）
   - `StepId.COOK = 5`（自动 Cook）
   - `StepId.PREVIEW = 6`（打包预览与策略）
   - `StepId.PACK = 7`（执行打包）
   - `StepId.PRE_PUBLISH = 8`（发布前检查（暂留））
   - `StepId.PUBLISH = 9`（执行发布）
2. 调整 `STEP_LABELS` 文案：步骤 3 改为 `"工程编译"`，步骤 4 改为 `"构建运行时"`，步骤 8 保留 `"发布前检查（暂留）"`，新增步骤 9 `"执行发布"`。

### 3.2 纯函数决策引擎调整（`plugins/auto_pack/decision.py`）
1. **`decide_editor_build(editor)`**：
   - 若既无 `editor_targets` 又无 `code_plugins`（纯蓝图工程，UBT 无 Editor Target 可编）→ 返回 `Decision(True, "skip", "纯蓝图工程且没有源码插件，无需编译 Editor", NodeStatus.SKIPPED)`；
   - **其余所有含 C++ Editor 目标或源码插件的情况** → 不再因二进制已就绪而跳过，**始终返回 `Decision(True, "build_editor", ..., NodeStatus.RUNNING)`**；若同时存在缺失/过期项则将具体原因附带展示在说明文本中，否则明确写明「按自动打包规则，始终重新编译工程 Editor」。
2. **`decide_runtime_build(runtime, *, did_build_editor=False, cooked_exists=False)`**：
   - **移除** `if runtime.get("runtime_ready") and not did_build_editor: return skip` 分支；
   - 无论 `runtime_ready` 与 `did_build_editor` 为何值，**始终执行运行时构建**：
     - `cooked_exists == True` → 返回 `action="stage_skip_cook"`（`full_cook_done_in_stage=False`），说明「按自动打包规则始终重新构建运行时，将执行 Build+Stage 并复用现有 Cooked 目录」；
     - `cooked_exists == False` → 返回 `action="stage_with_cook"`（`full_cook_done_in_stage=True`），说明「按自动打包规则始终重新构建运行时，且当前无 Cooked 目录，将 Build+Stage 并在本步骤完成首次全量 Cook」。
3. **`decide_pre_publish(pack_mode)`**：
   - `pack_mode == "publish"` → 返回 `Decision(True, "skip", "发布前检查暂未开发，本次跳过（与发布动作并行，不阻塞发布）", NodeStatus.SKIPPED)`；
   - `pack_mode == "local"` → 返回 `Decision(True, "skip", "本地打包模式，无需发布前检查", NodeStatus.SKIPPED)`。
4. **新增 `decide_publish(pack_mode)`**：
   - `pack_mode == "publish"` → 返回 `Decision(True, "publish", "打包并发布模式，执行发布（与发布前检查并行）", NodeStatus.RUNNING)`；
   - `pack_mode == "local"` → 返回 `Decision(True, "skip", "本地打包模式，跳过发布", NodeStatus.SKIPPED)`。

### 3.3 流水线编排器调整（`plugins/auto_pack/orchestrator.py`）
1. `_run_worker()` 的诊断模式白名单新增 `"publish"`，确保「仅预检诊断」不会触发真实发布。
2. 步骤 7（`StepId.PACK`）本地打包成功后，进入并行发布阶段（步骤 8 `PRE_PUBLISH` 与步骤 9 `PUBLISH` 并行）：
   - **并行分支 A（`StepId.PRE_PUBLISH`）**：
     - 调用 `decide_pre_publish(cfg.pack_mode.value)`，更新节点 8 状态为 `SKIPPED` 并记录原因（预留未来接入并行检查任务的扩展位置）。
   - **并行分支 B（`StepId.PUBLISH`）**：
     - 调用 `decide_publish(cfg.pack_mode.value)`：
       - 若为 `skip`（本地打包模式）：节点 9 标记 `SKIPPED`，调用 `_finish(True, NodeStatus.SUCCESS, f"本地打包完成（版本 {version or '未知'}）", version=version)`；
       - 若为 `publish`（打包并发布模式）：
         - 节点 9 标记 `RUNNING`（`正在执行发布…`）；
         - 调用 `self._run_worker("publish", {"version": version} if version else {})`；
         - 若返回失败或 `ok is False`：提取 `error` 信息，节点 9 标记 `FAILED`，流水线以 `FAILED` 结束；
         - 若返回成功：从返回数据汇总已发布的版本号/目标存储结果，节点 9 标记 `SUCCESS`（例如 `发布完成（版本 X.XX）`），流水线以 `SUCCESS` 结束。

### 3.4 可视化流程图并行分支改造（`plugins/auto_pack/flowchart_widget.py`）
1. 节点数由 9 个扩展为 10 个，并直观表达 **步骤 7 →（步骤 8 发布前检查 // 步骤 9 执行发布）** 的并行拓扑关系：
   - 步骤 0~7 按网格从左到右、自适应折行串行排列，彼此以有向箭头连接；
   - 步骤 7 之后将 **步骤 8（发布前检查·暂留）** 与 **步骤 9（执行发布）** 作为**上下并行的两支节点**摆放在同一列（或在最后一行紧接步骤 7 的右侧/下方成对并行），并在 `paintEvent` 中从步骤 7 画出**两条分叉有向连线**分别指向步骤 8 和步骤 9（避免出现 8 → 9 的串行误导箭头）。
   - 调整控件 `minimumHeight` 计算，保证任意窗口宽度下 10 个节点与并行连线均清晰不重叠。
2. 节点标题前缀调整：步骤 8 显示 `8a. 发布前检查（暂留）`、步骤 9 显示 `8b. 执行发布`，一眼就能看出两者同属发布阶段的并行分支。

### 3.5 页面提示与细节更新（`plugins/auto_pack/page.py`）
1. 「打包并发布」单选按钮添加清晰 tooltip，说明：完成本地打包后将自动发布到 OSS 预设配置的目标存储，同时并行展示暂未开发的「发布前检查」占位节点。
2. 进度条 `self.progress.setRange(0, len(StepId))` 与完成进度计算适配并行分支（当步骤 8 与步骤 9 均达到终态时进度条走满 100%）。
3. 节点详情面板点击 `8a` / `8b` 时正常展示各自的判断理由与发布结果字典。

---

## 四、测试与验收计划

1. **更新并扩展决策单元测试（`tests/test_auto_pack_decision.py`）**：
   - 验证 `decide_editor_build`：即使 `receipt_exists=True`、`modules_valid=True`、`build_id_match=True`、`source_newer=False`，含 C++ 目标时仍强制返回 `build_editor`；纯蓝图无源码插件仍安全返回 `skip`。
   - 验证 `decide_runtime_build`：即使 `runtime_ready=True` 且 `did_build_editor=False`，有 Cooked 时仍强制返回 `stage_skip_cook`，无 Cooked 时强制返回 `stage_with_cook`（`full_cook_done_in_stage=True`）。
   - 验证 `decide_pre_publish` 与 `decide_publish`：
     - `local` 模式下两者均为 `SKIPPED`；
     - `publish` 模式下 `pre_publish` 为 `SKIPPED`（`ok=True`，不阻塞），`publish` 为 `RUNNING`（`action="publish"`）。
2. **更新并扩展插件与编排器集成测试（`tests/test_auto_pack_plugin.py`）**：
   - 验证流程图包含 10 个节点且 `PRE_PUBLISH` 与 `PUBLISH` 状态可独立更新；
   - 使用 mock `oss.publisher` 服务验证 `AutoPackOrchestrator`：
     - 每次运行必调用 `build_editor`（含 C++ 目标）与 `stage`；
     - `local` 模式下不调用 `publish`；
     - `publish` 模式下步骤 7 完成后，`PRE_PUBLISH` 标记 `SKIPPED`（不阻塞），同时 `PUBLISH` 真实调用 `publish` worker 并以 `SUCCESS` 结束（以及 `publish` 失败时正确标记 `FAILED`）；
     - 预检诊断模式不调用真实 `publish`。
   - 保持零跨插件硬导入校验与表格 `QHeaderView.Interactive` 校验全部通过。
3. **运行全量测试**：使用 `.conda` Python 环境运行 `tests/` 全部测试确认零回归。
4. **插件版本更新（提交推送前）**：按 `AGENTS.md` 规范，将 `plugins/auto_pack/__init__.py` 与 `plugins/auto_pack/README.md` 版本从 `1.2` 升级至 `1.3`，并在 `README.md` 顶部补充 v1.3 更新日志。
