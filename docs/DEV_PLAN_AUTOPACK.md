# 开发计划：新插件 `AutoPack`（一键自动打包流水线）与 OSS 插件改造

> **状态**：规划中（待确认后执行开发）  
> **所属项目**：Ultra Unreal Launcher（Python 3.12 / PySide6 / `.conda`）  
> **通俗说明**：同步更新于 [SIMPLE_DEVDOC.MD](../SIMPLE_DEVDOC.MD)  
> **跨主机协作提示**：本计划涉及修改 `plugins/oss_publisher/`。依据 `AGENTS.md` 约定，**在正式修改 `plugins/oss_publisher/` 任何代码前，必须先更新根目录 [OSS_DEV_HANDOFF.md](../OSS_DEV_HANDOFF.md) 声明改动范围与阶段并提交推送至远端**，完成后再次更新状态并推送。

---

## 一、背景与目标

目前 Ultra Unreal Launcher 的核心能力已分别沉淀在独立插件中：
- `engine_manager`：本机 UE 引擎发现、MSVC 工具链匹配、模块二进制 `BuildId` 检查；
- `vcs_manager`：本机 SVN / Git 工具环境、多配置全局仓库管理（`vcs_svn_repos.json`）、SVN/Git 状态检查、提交/拉取/冲突解决面板；
- `oss_publisher`：打包预设（`oss_publisher.json`）、Editor 编译、无头 Build+Stage、全量/增量 Cook、三档分包（`FULL / COMPACT / PATCH`）、打包预览（Dry-Run）、项目瘦身与 SVN 还原。

但在日常发包时，开发者仍需在多个插件与多个按钮间手动切换并自行判断当前项目状态（有没有拉代码、有没有编译、有没有构建运行时、该全量还是增量 Cook、该打 `PATCH` 还是 `COMPACT` 还是 `FULL`）。

本计划新增独立插件 **`plugins/auto_pack/`（插件 ID：`auto.pack`，中文名：`自动打包` / `AutoPack`）**，通过主程序 `PluginContext` 的服务注册表把现有能力串联成一条**可视化、可自动决策、可断点续跑的一键打包流水线**，同时补齐 `oss_publisher` 预设中缺失的「SVN 仓库地址」字段，使空目录或瘦身清理后的工程也能全自动初始化拉取。

---

## 二、跨插件耦合检查与服务契约（严格遵守 `AGENTS.md`）

### 2.1 禁止事项
- `plugins/auto_pack/` **严禁**在顶层或函数内硬 `import` 其他业务插件（如 `from plugins.oss_publisher import ...`、`from plugins.vcs_manager import ...`、`from plugins.engine_manager import ...`）。
- 不修改主程序 `launcher/` 任何业务硬编码逻辑，仅依赖现有的 `LauncherPlugin` 与 `PluginContext.register_service` / `get_service`。
- **降级保护**：当依赖插件被移除、禁用或加载失败时，`auto_pack` 页面正常打开不报错：
  - 缺少 `oss.publisher` 服务：页面顶部明确提示「未检测到 OSS 发布管理插件，无法执行一键打包」，禁用开始按钮；
  - 缺少 `engine.discovery` / `engine.toolchains` / `engine.binary_status`：在步骤 1/3 给出缺失提示，若预设中已手填引擎路径仍尽量可用，或安全中止并提示启用「引擎管理」插件；
  - 缺少 `vcs.checker` / `vcs.profiles`：禁用「版本控制配置」下拉框并提示「未启用版本控制插件，将跳过外部仓库同步」，项目 SVN 同步则视情况降级为调用 `oss.publisher` 内部已有的只读 SVN 探测/checkout 或提示手动同步。

### 2.2 需要补充/复用的 `PluginContext` 服务清单

| 服务 ID | 提供方插件 | 现有状态 | 本期新增 / 扩展能力 |
| :--- | :--- | :--- | :--- |
| `engine.discovery` | `engine_manager` | 已注册 | 复用 `scan_engines`、`inspect_engine`、`resolve_project_engine` |
| `engine.toolchains` | `engine_manager` | 已注册 | 复用 `select_toolchain`，**补充注册 `discover_toolchains`**（供 AutoPack 校验预设指定的 `msvc_version`） |
| `engine.binary_status` | `engine_manager` | 已注册 | 复用 `editor_manifest`、`binary_status`、`read_descriptor` |
| `oss.publisher` | `oss_publisher` | **未注册，本期新增** | 注册只读与受控执行接口：<br>1. `list_presets()` / `get_preset(preset_id)` / `get_last_preset_id()` / `reload_presets()`<br>2. `build_operation_params(preset, operation, overrides=None)`（统一组装 worker 参数，复用 `page.py` 的参数构造逻辑）<br>3. `create_worker_job(parent)`（返回受管 `WorkerJob` 实例，支持 JSONL 流式日志与协作取消）<br>4. `inspect_project_state(preset)`（只读检查 `PakManifest.json`、版本号、`bloat_stats`、`Saved/Cooked`、Staged 运行时、`Editor` 编译产物）<br>5. `get_slim_record(project_root)`（用于当预设未填 `svn_url` 时从瘦身历史兜底读取） |
| `vcs.checker` | `vcs_manager` | 已注册 | 复用 `detect_repo`、`ensure_svn_cli`、`ensure_git_cli`、`open_repo_checker`；**补充无界面异步检查与拉取方法**（`inspect_svn_repo`、`update_svn_repo`、`cleanup_svn_repo`） |
| `vcs.profiles` | `vcs_manager` | **未注册，本期新增** | 暴露全局仓库配置方案能力：<br>1. `list_profiles()` / `get_profile(profile_id)` / `get_last_profile_id()`<br>2. `sync_profile_repos(profile_id, *, exclude_paths=..., on_log=..., on_repo_state=..., cancel_event=...)`（复用 `vcs_manager` 的 SVN/Git 检查与拉取逻辑，遇本地未提交或冲突返回阻塞清单，不静默覆盖） |

---

## 三、模块一：`OSS 发布管理` 插件改造（`plugins/oss_publisher/`）

### 3.1 新增「SVN 仓库地址」为「本地打包」第一行
1. **数据层（`config_store.py`）**：
   - `PRESET_FIELDS` 与 `LOCAL_PACK_DEFAULTS` 新增字段 `svn_url: ''`（纯字符串，允许留空以完全兼容老预设，导入导出 JSON 自动包含）。
2. **界面层（`page.py` → 「本地打包」页签）**：
   - 将 **「SVN 仓库地址」** 置于 `local_form` **第 1 行**（位于「UE 工程根目录」正上方），提供：
     - 输入框（占位提示：`例如 svn://... 或 https://...（为空时自动尝试从本地 .svn 读取）`）；
     - 快捷按钮 **「从工程读取」**：若当前填写的 `project_root` 包含 `.svn`，自动读取 `svn info` 填入 `svn_url`；
   - 第 2 行紧接 **「UE 工程根目录」**；当用户通过「浏览…」选择了一个包含 `.svn` 的工程目录且当前 `svn_url` 为空时，自动异步回填 `svn_url`（不覆盖用户已手填的内容）。
3. **项目初始化拉取逻辑增强（`slimming/operations.py` & `slimming/vcs_backend.py`）**：
   - 统一封装「项目初始化拉取 / 同步」支持 4 种目录状态：
     1. **目录不存在** → 自动创建父目录并执行 `svn checkout <svn_url> <project_root>`；
     2. **目录为空** → 直接 `svn checkout <svn_url> <project_root>`；
     3. **被项目瘦身清理了 `.svn` 的状态**（目录无 `.svn`，可能仅保留了 `release/PakManifest.json` 等文件）→
        - 先自动备份残留的 `release/PakManifest.json`（若存在）至临时安全位置；
        - 执行 `svn checkout --force <svn_url> <project_root>`（或清理非关键空目录后 checkout）；
        - Checkout 完成后确保 `PakManifest.json` 完整存在（若原被覆盖或缺失则从备份恢复），避免版本号被错误重置回 `1.00`；
     4. **目录存在 `.svn`**：
        - 若缺少 `*.uproject`（仅保留 `.svn` 但核心项目文件被瘦身删掉）→ 先执行 `svn revert -R` 恢复，再执行同步拉取；
        - 正常已有内容 → 交由步骤 2 的 SVN 状态检查与 `svn update` 同步流程。

---

## 四、模块二：`AutoPack` 插件界面与可视化流程图（`plugins/auto_pack/`）

### 4.1 目录结构规划
```text
plugins/auto_pack/
├── __init__.py          # AutoPackPlugin（PluginInfo id="auto.pack", order=6 或 9）
├── page.py              # AutoPackPage 主页面（配置区、流程图、操作栏、预览/详情区）
├── flowchart_widget.py  # 可视化流程图组件（节点卡片、连线箭头、状态配色、点击查看节点详情）
├── models.py            # 步骤枚举、节点状态、流水线上下文与判定结果数据模型
├── decision.py          # 纯函数自动决策引擎（编译检查、运行时检查、全量/增量 Cook、FULL/COMPACT/PATCH 策略）
├── orchestrator.py      # 流水线状态机与步骤编排（通过 PluginContext 服务异步调度，支持取消与断点续跑）
└── config_store.py      # AutoPack 自身轻量偏好持久化（记住上次选中的 OSS 预设、VCS 配置、打包模式开关）
```

### 4.2 页面布局设计（适配 PyDracula 皮肤与暗/亮主题）
1. **顶部配置与模式区**：
   - **OSS 打包配置**：下拉框（读取 `oss.publisher` 的全部预设，默认选中上次使用）+「刷新」按钮；下方一行紧凑摘要展示：`SVN 地址 | 工程根目录 | 目标引擎 | 当前版本（PakManifest）`。
   - **版本控制配置（外部仓库同步）**：下拉框（首项为 `（不额外同步外部仓库）`，其余读取 `vcs.profiles` 的配置方案）+「刷新」按钮；展示将同步的外部仓库数量（自动排除与当前工程根目录重复的路径）。
   - **打包目标勾选（互斥单选）**：
     - `● 本地打包`（执行至步骤 7 完成本地产物打包，跳过步骤 8）
     - `○ 打包并发布`（执行至步骤 7 完成本地打包后，进入步骤 8「发布前检查门禁（暂留）」）
   - **辅助开关**：
     - `☑ 打包预览后自动继续执行打包`（默认勾选以实现一键到底；取消勾选时会在步骤 6 预览完成后暂停，待人工确认再点「继续打包」）。
2. **核心区：可视化流水线流程图（`FlowchartWidget`）**：
   - 使用 `QWidget` + 自定义样式卡片与连线箭头绘制，支持窗口宽度变化时自适应折行（如 2 行 × 4~5 节点），节点之间用有向箭头连接，当前正在运行的连接线高亮。
   - **流程图节点一览**：
     - `0. 外部仓库同步`（仅在选择了版本控制配置时高亮激活，否则灰显标“未启用”）
     - `1. 环境检查`（引擎版本 & MSVC）
     - `2. 项目同步 / 初始化`（SVN 状态检查 / 更新 / 瘦身或空目录初始化拉取）
     - `3. 工程编译`（检查 Editor 二进制 / 自动编译）
     - `4. 构建运行时`（检查 Staged 运行时 / Build+Stage）
     - `5. 自动 Cook`（自动判断全量 Cook / 增量 Cook）
     - `6. 打包预览与策略`（Dry-Run 预览 + 自动判断 FULL / COMPACT / PATCH）
     - `7. 执行打包`（本地生成分包产物）
     - `8. 发布前检查（暂留）`（仅「打包并发布」模式激活；本期占位不上传）
   - **节点 6 种状态样式**：
     - `待执行`（中性灰）
     - `执行中`（主题强调蓝 + 动态进度文本）
     - `已跳过 / 已就绪`（浅青绿，如“已编译，跳过”）
     - `已完成`（绿色 + 实际耗时）
     - `需人工处理 / 暂停`（琥珀黄，如 SVN 未提交/冲突、或步骤 8 暂留拦截）
     - `失败`（红色 + 简短错误码/原因）
   - **交互**：点击任意节点，下方「步骤详情」面板立即切换显示该步骤的**自动判断依据、输入参数与执行结果**。
3. **主操作与进度栏**：
   - 按钮：`一键开始打包`、`从当前步继续`（仅暂停/失败后可用）、`仅预检诊断`（不改文件、只跑检查与策略推演）、`取消任务`。
   - 进度条 + 当前阶段提示文本。
4. **下方详情与预览区（`QTabWidget` 或切换面板）**：
   - **当前步骤详情**：展示自动判断理由（例如“为什么本次选择增量 Cook”、“为什么自动切为 COMPACT”）、遇到阻塞时的快捷动作按钮（如「打开 SVN 仓库检查窗口」）。
   - **打包预览结果**：展示目标版本号、策略徽章（`FULL` / `COMPACT` / `PATCH`）、变更统计（新增/修改/删除/过滤伪变更数）与**待重建分包表格**（严格遵守 `AGENTS.md`：`QHeaderView.Interactive`、`setStretchLastSection(False)`、允许拖动列宽与横向滚动）。
   - 所有子进程与命令日志统一通过 `context.append_log(..., source='自动打包')` 输出到主窗口右侧三色日志 CMD 面板。

---

## 五、模块三：各步骤自动判断与执行逻辑详解

### 步骤 0：版本控制配置（外部仓库同步）
- 若未选择版本控制配置 → 节点标记 `已跳过（未选择）`。
- 若选择了配置 → 读取其中 `enabled=True` 的仓库列表，过滤掉路径与当前 UE 工程根目录相同（或互为父子）的仓库。
- 对每个外部仓库依次检查状态并拉取远端更新（SVN 执行 `svn status -u` + `svn update`，Git 执行 `git fetch` + 状态检查 + `git pull`）：
  - 若某个外部仓库存在**本地未提交修改**或**拉取冲突** → 流程在步骤 0 **暂停**，列出异常仓库并提供快捷入口调用 `vcs.checker.open_repo_checker(...)`，用户处理完毕后点「从当前步继续」。

### 步骤 1：检查引擎版本 & 检查 MSVC 环境
1. **引擎解析与校验**：
   - 若 OSS 预设已指定 `engine_dir`：校验目录存在，且 `Engine/Build/Build.version`、`RunUAT.bat`、`UnrealBuildTool`、`UnrealPak.exe` 齐全；若本地工程目录已有 `*.uproject`，同时校验 `EngineAssociation` 与选定引擎主次版本是否一致（不一致给出明确警告/错误）。
   - 若 OSS 预设未指定 `engine_dir` 且本地已有 `*.uproject`：调用 `engine.discovery.resolve_project_engine` 自动匹配本机引擎。
   - **边界场景处理（空目录首次拉取）**：若预设未填 `engine_dir` 且本地尚未有 `*.uproject`（等步骤 2 才能 checkout 下来），则步骤 1 先校验本机已扫描到可用引擎与至少一套 MSVC 工具链，并标记「待步骤 2 拉取 `.uproject` 后二次匹配精确引擎版本」，拉取完立即补检，避免死锁。
2. **MSVC 环境校验**：
   - 若预设指定了 `msvc_version`：调用 `engine.toolchains.discover_toolchains()` 精确校验该版本已安装且为完整 x64 C++ 工具链；
   - 若预设为“自动”：调用 `engine.toolchains.select_toolchain(engine_dir, engine_version)` 确认存在匹配该 UE 版本的推荐 MSVC 工具链，并在步骤详情记录命中的编译器及版本号。

### 步骤 2：检查项目同步 / 空目录与瘦身态自动初始化拉取
按优先级检测 `project_root`：
1. **情形 A（需项目初始化拉取）**：
   - 条件：`project_root` 不存在，或目录为空，或目录中既无 `.svn` 也无 `*.uproject`（涵盖被「项目瘦身」删掉 `.svn` 与项目内容、仅残留 `release/PakManifest.json` 的场景）。
   - 动作：获取 `svn_url`（优先 OSS 预设第一行，其次兜底查 `SlimRecordStore`）；若仍为空则报错拦截并引导在 OSS 预设第一行填写 SVN 地址。否则调用 `oss.publisher` 的初始化拉取任务（自动保护已有 `release/PakManifest.json` 并执行 `svn checkout`）。
2. **情形 B（保留 `.svn` 的瘦身态）**：
   - 条件：存在 `.svn`，但缺少 `*.uproject`。
   - 动作：先执行 `svn revert -R` 恢复本地工作副本，再转入情形 C 同步远端最新。
3. **情形 C（已有正常项目目录）**：
   - 条件：存在 `.svn` 与 `*.uproject`。
   - 动作：执行 `svn status -u --xml`（如遇工作副本锁定先自动 `svn cleanup`）：
     - 若检测到**本地有未提交改动或冲突** → **暂停流水线**，提示本地未提交文件数，提供按钮「打开 SVN 检查窗口」处理（提交/还原/解冲突），也提供「忽略本地改动直接继续（仅拉取/跳过）」二次确认选项；
     - 若本地干净且远端有更新 → 自动执行 `svn update` 拉取最新代码；若拉取产生冲突则暂停并引导打开 SVN 检查窗口；
     - 若本地干净且远端无更新 → 直接标记 `已完成（已是最新）`。
   - （非 SVN 目录如纯本地目录：给出告警提示“当前目录未纳入 SVN 版本控制，跳过远端同步”，继续后续步骤。）

### 步骤 3：检查项目是否编译，未编译则自动编译
- **自动判断逻辑（纯函数，可单测）**：
  1. 扫描 `<project_root>/Source/*.Target.cs` 识别 `TargetType.Editor` 目标；若无 C++ Editor 目标且工程 `Plugins/` 下无需要编译的源码插件 → 判定 **「纯蓝图工程，无需编译（跳过）」**。
  2. 对含 Editor 目标的工程，检查以下 4 项：
     - `Binaries/Win64/<EditorTarget>.target` 文件存在；
     - `Binaries/Win64/UnrealEditor.modules`（或 `UE4Editor.modules`）存在、JSON 合法、其列出的所有模块 `.dll` 均存在且大小 > 0；
     - 调用 `engine.binary_status.editor_manifest(engine_dir)` 获取当前引擎 `BuildId`，比对与工程 `.modules` 中的 `BuildId` 一致；
     - 检查工程 `Source/` 下 `.h/.cpp/.cs` 最新修改时间是否晚于 `<EditorTarget>.target`（捕获步骤 2 刚拉下来 C++ 代码更新的情况），以及检查工程 `Plugins/` 源码插件二进制状态。
  3. 任一条件不满足 → 调用 `oss.publisher` 的 `build_editor` 后台任务（使用预设 `msvc_version`）执行编译；全部满足 → 标记 `已跳过（Editor 二进制已就绪）`。
  - 记录标志 `did_build_editor = True/False` 传递给步骤 4。

### 步骤 4：检查项目是否有构建运行时文件，无则构建运行时
- **自动判断逻辑**：
  - 解析目标 `staged_dir`（预设 `build_dir` 对应的 `Windows` 目录，默认 `<project_root>/Windows`）。
  - 检查以下运行时关键文件是否齐全：
    1. `staged_dir / Manifest_NonUFSFiles_Win64.txt` 存在且非空；
    2. `staged_dir` 根目录存在启动 `.exe`；
    3. `staged_dir / <ProjectName>/Binaries/Win64/` 下存在对应 `cook_config`（`Shipping` / `Development`）的可执行主程序。
  - **触发重新构建运行时的条件**：上述任一缺失，或 `did_build_editor == True`（说明 C++ 代码有更新，需要刷新运行时可执行文件）。
  - **关键技术细节（步骤 4 与步骤 5 的联动，避免 UE 报错或重复全量 Cook）**：
    - UE 的 `RunUAT BuildCookRun -build -skipcook -stage -skippak` 要求 `Saved/Cooked/Windows` 已有内容，否则 `-stage` 会失败。
    - 因此在需要执行 `stage` 时：
      - 若本地**已有** `Saved/Cooked/Windows` → 调用 `stage` 时传 `skip_cook=True`（仅构建运行时，Cook 决策交给步骤 5）；
      - 若本地**没有** `Saved/Cooked/Windows`（典型如全新项目首次打包 `1.00`）→ 调用 `stage` 时传 `skip_cook=False`（`Build + 全量 Cook + Stage` 一次到位），并记录 `full_cook_done_in_stage = True`，步骤 5 识别该标志后直接标记「已在步骤 4 完成全量 Cook（跳过重复烘焙）」，绝不跑两遍全量 Cook！

### 步骤 5：自动判断全量 Cook vs 增量 Cook（核心决策逻辑）
设计清晰、可解释的决策矩阵（判定原因直接显示在流程图节点详情和日志中）：

1. **跳过条件**：
   - 若步骤 4 已因首次无 Cooked 目录而执行了含全量 Cook 的 `Build+Stage`（`full_cook_done_in_stage == True`）→ 标记 `已跳过（步骤 4 已完成全量 Cook）`。
2. **命中以下任一条件 → 自动选择「全量 Cook（`iterate=False`）」**：
   - **无 Cooked 产物**：`Saved/Cooked/Windows` 不存在或为空；
   - **增量元数据缺失**：缺少 UE 增量 Cook 必需的元数据目录/文件（如 `Saved/Cooked/Windows/<Project>/Metadata` 不存在）；
   - **首次打包 / 版本 1.00**：`release_dir/PakManifest.json` 不存在、解析无效、或无历史基线版本；
   - **打包格式变更触发全量**：历史 `PakManifest.json` 的 `mode`、`split_size_mb` 或 `io_response_version` 与当前预设不一致；
   - **着色器配置不一致**：`Saved/Cooked/Windows` 中检测到与当前预设 `shader_formats` 冲突的未选着色器产物，或缺少已选着色器产物（如预设仅选 `SM6` 但目录残留 `PCD3D_SM5`）；
   - **引擎版本变化**：上次 Cook 记录（可记录在轻量状态文件或 `cook_index.json`）的引擎版本与当前选定引擎版本不同。
3. **其余情况（版本更新且基线与缓存完整）→ 自动选择「增量 Cook（`iterate=True`）」**：
   - 存在有效历史 `PakManifest.json`（已有基线版本，如 `1.00`、`1.01`…）；
   - `Saved/Cooked/Windows` 及增量元数据完整；
   - 着色器配置与引擎版本兼容。
   - 执行 `cook(iterate=True, refresh_ufs_manifest=True)`，自动复用 `bug-005` 机制刷新 `Manifest_UFSFiles_Win64.txt`。

### 步骤 6：打包预览与自动策略决策（`FULL` / `COMPACT` / `PATCH`）
将用户的“5.打包预览”与“6.检查当前版本 自动判断 FULL / COMPACT / 增量打包”合并为一个逻辑闭环，先算清账、再展示最终预览：

1. **读取历史基线**：加载 `release_dir/PakManifest.json`。
2. **第一层判定（是否必须 `FULL`）**：
   - 若历史 `PakManifest.json` 不存在 / 损坏 / `schema != 2` / `mode` 或 `split_size_mb` 或 `io_response_version` 变更 → 判定策略 **`FULL`**（首次为 `1.00`，否则大版本 `+1.0`），直接执行 `pack(strategy='full', dry_run=True)` 生成预览。
3. **第二层判定（已有基线版本时，预演 `PATCH` 并评估健康度）**：
   - 先执行一次只读 `pack(strategy='patch', dry_run=True)`，获得真实变更集（`added` / `modified` / `deleted`、`sensitive_deleted`、`no_changes`）以及预测后的 `bloat_stats`。
   - **无变更处理**：若 `no_changes == True`，标记「内容无变化，无需重新打包」，暂停并提示用户。
   - **自动升级为 `COMPACT`（瘦身合包 · 版本 `+0.1`）的条件**（满足任一条即切 `compact`，并重跑一次 `dry_run=True` 以展示真实的 `COMPACT` 预览结果）：
     1. 预测后的 `bloat_stats.compact_recommended == True`（即补丁包数 ≥ 预设 `bloat_warn_patch_count`、膨胀率 ≥ 预设 `bloat_warn_ratio_pct`%、或阴影覆盖字节 ≥ 2 GB）；
     2. 存在文件删除（`deleted_count > 0`）且未开启 `allow_shadowed_deletes`（或者存在敏感删除），`PATCH` 无法物理移除旧基础包里的已删资产，自动升 `COMPACT` 彻底清理；
     3. （可配置辅助规则，默认开启）当前版本号补丁位即将满 10（如当前 `1.09`，再打补丁会与 `1.10` 混义）时自动合包进位至 `1.10`。
   - **常规更新**：未触发上述升级条件 → 保持 **`PATCH`（增量补丁 · 版本 `+0.01`）**。
4. **展示预览结果**：
   - 在详情区展示最终判定策略（附通俗判定理由）、目标版本号、新增/修改/删除文件数、过滤伪变更数、待重建分包表格。
   - 若勾选「预览后自动继续执行打包」，直接进入步骤 7；否则暂停等待用户核对后点「从当前步继续」。

### 步骤 7：执行打包 / 打包并发布
- 使用步骤 6 锁定的最终 `effective_strategy`（`full` / `compact` / `patch`），调用 `oss.publisher` 执行 `pack(dry_run=False)` 完成真实本地打包，写入分包产物与新版 `PakManifest.json`。
- **分流**：
  - 若勾选 **「仅本地打包」**：步骤 7 完成后，步骤 8 标记 `已跳过（本地打包模式）`，整条流水线宣告完成！
  - 若勾选 **「打包并发布」**：步骤 7 完成后，**不直接调用 `publish` 上传**，自动流转至步骤 8。

### 步骤 8：发布前检查门禁（本期暂留，先不开发）
- 当勾选 **「打包并发布」** 且步骤 7 本地打包成功完成后：
  - 流程图停在节点 8 **「发布前检查（暂留）」**，状态置为 `暂停/预留`；
  - 界面清晰展示：
    > 本地打包已完成（版本 `X.XX`，策略 `PATCH / COMPACT / FULL`）。「发布前检查与上传」门禁暂留未开发，为避免未经检查直接推送线上，本次已安全停止于本地产物阶段。
  - 在 `orchestrator.py` 中预留标准扩展接口（`PrePublishGate`），后续开发时只需接入检查步骤（如包体完整性校验、试运行检查、人工审核确认、确认后调用 `publish` + CDN 刷新）即可无缝闭环。

---

## 六、分阶段实施计划与改动文件清单

### 阶段 0：跨主机协作声明（动 OSS 代码前必做）
- 更新 [OSS_DEV_HANDOFF.md](../OSS_DEV_HANDOFF.md) 声明正在对 `plugins/oss_publisher/` 进行「SVN 仓库地址字段 + `oss.publisher` 服务注册」改造，提交并推送至远端。

### 阶段 1：补充现有插件服务注册（解耦底座）
- `plugins/engine_manager/__init__.py`：在 `engine.toolchains` 服务中补充暴露 `discover_toolchains`。
- `plugins/vcs_manager/__init__.py`：
  - 扩展 `vcs.checker` 服务，增加无界面 SVN 检查/更新/清理辅助方法；
  - 注册新服务 `vcs.profiles`，暴露 `SvnRepoStore` 配置方案读取与批量同步方法（复用 `svn_repo_manager_tab.py` 现有逻辑，避免重复造轮子）。
- `plugins/oss_publisher/config_store.py` & `page.py` & `slimming/operations.py` & `__init__.py`：
  - 新增 `svn_url` 字段并置为「本地打包」页签第 1 行；
  - 增强空目录 / 瘦身无 `.svn` 态的初始化拉取（保留 `PakManifest.json`）；
  - 在 `OssPublisherPlugin` 中注册 `oss.publisher` 服务。

### 阶段 2：实现 `plugins/auto_pack/` 新插件
- 编写 `models.py`、`config_store.py`、`decision.py`（纯函数自动判断引擎）；
- 编写 `flowchart_widget.py`（可视化流程图组件，适配 PyDracula 主题与自适应折行）；
- 编写 `orchestrator.py`（8+1 步异步状态机，支持取消、暂停人工介入与断点续跑）；
- 编写 `page.py` 与 `__init__.py`（主界面、预览表格 `QHeaderView.Interactive`、日志接通右侧 CMD 面板）。

### 阶段 3：自动化测试与验收
- 新增单元测试 `tests/test_auto_pack_decision.py`：
  - 覆盖步骤 1/2/3/4/5/6 的所有自动判断分支（空目录/瘦身态/有 `.svn`、纯蓝图/未编译/BuildId 不匹配/源码变更、无运行时/有运行时、全量 Cook vs 增量 Cook 全部触发条件、`FULL / COMPACT / PATCH` 策略升级与无变更处理、步骤 8 暂留拦截绝不误上传）。
- 新增集成测试 `tests/test_auto_pack_plugin.py`：
  - 验证主程序自动发现 `auto.pack` 插件、无顶层跨插件硬导入、缺失可选插件时安全降级不报错、表格列宽 `QHeaderView.Interactive` 配置正确、OSS 预设 `svn_url` 保存与兼容老预设。
- 运行全量现有测试（`tests/`）确认零回归；完成后更新 `OSS_DEV_HANDOFF.md` 释放占用并同步更新 `SIMPLE_DEVDOC.MD`。
