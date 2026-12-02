# 开发计划：项目与插件版本控制检查功能（SVN 优先 / Git 预留）

## 一、需求背景与目标

### 1.1 业务背景
在日常 Unreal Engine 开发中，UE 工程本身以及引擎下安装的第三方/自研插件大多通过 **SVN**（少数通过 **Git**）进行版本管理。开发者经常需要在打开工程、编译插件或打包前完成以下重复操作：
1. 检查本地工作副本是否干净、是否有未提交改动、远端是否有新版本未拉取；
2. 遇到锁定或中断状态时执行清理（`svn cleanup`）；
3. 先提交本地改动，再拉取远端更新；
4. 拉取产生冲突时，逐个决定采用远端版本还是本地版本，并经常需要查看冲突文件的提交日志（Log）或将其导出备份；
5. 确保 UE 仓库正确配置了 `svn:global-ignores` 忽略规则，避免 `Binaries`、`Intermediate`、`Saved`、`DerivedDataCache` 等编译缓存污染提交列表。

### 1.2 核心目标
1. **工程管理入口**：在「工程管理（`project_manager`）」列表右键菜单中新增 **「检查项目…」**；
   - 自动探测工程所属版本控制类型：
     - **SVN 仓库** → 打开 **SVN 检查面板**；
     - **Git 仓库** → 提示「Git 仓库检查功能正在开发中」（架构预留独立 Git 面板与后端，本期暂不实现）；
     - **无版本控制** → 提示「当前项目没有版本控制」。
2. **命令行工具探测与自动安装引导**：自动检测本机 `svn`（及预留 `git`）命令行工具是否可用；缺失时提供一键安装（优先 `winget`）或手动指定路径引导。
3. **独立右侧日志面板**：SVN 检查面板与插件批量检查窗口右侧均内置实时三色日志终端（红/黄/白高亮，支持清空与复制），便于完整追踪所有 SVN 命令与批处理脚本输出。
4. **SVN 一键检查全流程**：点击「检查项目」后自动串联：健康检测 → 如需清理则先 `cleanup` → 检测本地待提交改动（弹窗确认并提交）→ 拉取远端更新（`svn update --accept postpone`）→ 如有冲突自动弹出冲突解决窗口。
5. **SVN 冲突解决窗口**：风格对齐 TortoiseSVN，支持右键单选/多选操作：
   - 使用远端版本（`theirs-full`）；
   - 使用本地版本（`mine-full`）；
   - 查看当前文件的提交日志（`svn log`）；
   - 导出文件（支持导出本地工作副本文件或远端最新版本）。
6. **SVN 过滤规则只读展示与一键初始化**：自动读取并展示当前仓库已生效的过滤规则（`svn:global-ignores` / `svn:ignore`）及缺失项提示；提供 **「初始化过滤规则」** 按钮，直接调用工作区根目录的 `ue_svn_ignore_v1.1.bat` 覆写规则并可选将已入库的缓存目录移出版本控制。
7. **引擎管理插件批量检查入口**：在「引擎管理（`engine_manager`）→ 已安装插件」弹窗底部新增 **「检查插件状态…」** 按钮，点击后弹出可全选/单选的多插件批量检查窗口，完整复用上述 SVN 检查、清理、提交、更新、冲突解决与过滤规则初始化能力。

---

## 二、总体架构设计（严格遵循插件解耦约定）

遵循 `AGENTS.md` 规范：主程序 `launcher/` 不硬编码具体业务插件；所有业务能力以独立插件形式存放在 `plugins/` 下。

### 2.1 新增独立插件：`plugins/vcs_manager/`
将版本控制检查能力封装为独立插件模块 `plugins/vcs_manager/`，避免在 `project_manager` 和 `engine_manager` 中复制粘贴代码：

```text
plugins/vcs_manager/
├── __init__.py               # VcsManagerPlugin：注册侧边栏设置/概览页、菜单贡献者与跨插件服务
├── detector.py               # 仓库类型探测（SVN / Git / None）与命令行工具定位（svn.exe / git.exe）
├── installer.py              # 缺失客户端自动安装逻辑（winget 一键安装 + 路径配置持久化）
├── svn_client.py             # SVN 命令构建与 XML 解析（info / status / cleanup / commit / update / resolve / log / export / propget）
├── ignore_rules.py           # 过滤规则读取、对比标准 UE 规则、调用 ue_svn_ignore_v1.1.bat 封装
├── runner.py                 # 基于 QProcess 的异步命令队列执行器（非阻塞、实时流式日志、可取消、关闭时清理进程）
├── log_pane.py               # 右侧可折叠三色日志面板（复用 launcher.log_panel.ColorLogView）
├── svn_panel.py              # 单仓库 SVN 检查面板（左右分栏：左侧操作/规则/状态，右侧日志）
├── commit_dialog.py          # 本地待提交变更确认弹窗（勾选文件 + 填写提交说明）
├── conflict_dialog.py        # SVN 冲突解决弹窗（右键：使用远端 / 使用本地 / 查看日志 / 导出文件）
├── file_log_dialog.py        # 单文件 SVN 提交历史查看弹窗（svn log -v --xml）
├── batch_plugins_dialog.py   # 引擎/工程插件多选批量检查窗口（复选框全选/单选 + 复用 SVN 核心流程）
└── tool_install_dialog.py    # 缺少 svn/git 时的自动安装与路径指定引导弹窗
```

### 2.2 跨插件协作机制（与既有规划保持一致）
复用 [DEV_PLAN_PROJECT_PLUGIN_MANAGEMENT.md](../DEV_PLAN_PROJECT_PLUGIN_MANAGEMENT.md) 中设计的 `PluginContext` 通用原语（若实施时 `launcher/plugin_api.py` 尚未落地该部分，则作为本需求的前置阶段同步补齐）：
1. **菜单扩展点插槽**：
   - `project_manager` 在右键菜单 `create_context_menu` 中暴露 `"project_manager.project_context_menu"`；
   - `vcs_manager` 在 `create_widget(context)` 时向该插槽注册 **「检查项目…」** 菜单项；
   - 若 `vcs_manager` 被移除或禁用，`project_manager` 零报错且不显示该菜单项。
2. **服务注册表**：
   - `vcs_manager` 向 `PluginContext` 注册 `"vcs.checker"` 服务，提供：
     - `open_repo_checker(target_path: str, display_name: str, parent: QWidget | None = None)`
     - `open_batch_plugin_checker(plugins: list[dict], scope_title: str, parent: QWidget | None = None)`
     - `detect_repo(target_path: str) -> RepoDetectionResult`
   - `engine_manager` 的 `EnginePluginsDialog` 在初始化时查询 `context.get_service("vcs.checker")`：
     - 若服务存在，在底部按钮栏显示 **「检查插件状态…」**；
     - 若服务不存在，自动隐藏该按钮，不影响任何原有功能。
3. **预留 Git 双面板扩展点**：
   - 定义统一抽象分发入口 `open_repo_checker()`：
     - `vcs_type == "svn"` → 弹出 `SvnRepoDialog`；
     - `vcs_type == "git"` → 弹出信息提示框「检测到 Git 仓库：Git 检查面板正在开发中，敬请期待。」（后续新增 `git_panel.py` 即可无缝接入）；
     - `vcs_type == "none"` → 弹出信息提示框「当前项目未检测到版本控制仓库（SVN / Git）。」。

---

## 三、核心模块详细设计

### 3.1 仓库探测逻辑（`detector.py`）
**关键边界**：即使本机尚未安装 `svn.exe` / `git.exe`，也必须能识别出目录属于 SVN 还是 Git，避免误报「没有版本控制」。

1. **快速文件系统探测（无外部依赖）**：
   - 从目标目录向上逐级查找 `.svn` 目录（含 `wc.db`）或 `.git` 目录/文件；
   - **引擎插件边界保护**：当目标为引擎下插件（如 `UE_5.7\Engine\Plugins\MyPlugin`）时，仅在插件自身目录（或配置允许的深度）探测，防止引擎根目录恰好在某个外层仓库中造成误判；项目模式允许向上查找到工作副本根目录。
   - 若同时发现 `.svn` 和 `.git`，优先按 SVN 识别（并在提示中注明）。
2. **精确命令行校验（当 `svn.exe` 可用时）**：
   - 执行 `svn info --show-item wc-root --non-interactive "<target_path>"`，获取精确的工作副本根目录 `wc_root`，以及远端 URL、当前修订号（Revision）。

### 3.2 SVN / Git 客户端探测与自动安装（`detector.py` + `installer.py` + `tool_install_dialog.py`）

#### 探测顺序
1. 读取用户已保存的自定义路径（持久化在 `<GenericDataLocation>/UltraUnrealLauncher/vcs_tools.json`）；
2. `shutil.which("svn")` / `shutil.which("git")`；
3. Windows 常见安装路径兜底扫描：
   - SVN：`C:\Program Files\TortoiseSVN\bin\svn.exe`、`C:\Program Files\SlikSvn\bin\svn.exe`、`C:\Program Files (x86)\Subversion\bin\svn.exe`；
   - 特殊识别：若检测到 `TortoiseProc.exe` 存在但 `svn.exe` 缺失，在提示中明确告知用户：「检测到您已安装 TortoiseSVN，但未安装命令行工具（command line client tools），可直接一键安装轻量 SlikSVN 命令行客户端或重新运行 TortoiseSVN 安装程序勾选该项。」

#### 自动安装策略（Windows）
当需要检查 SVN 仓库但未找到 `svn.exe` 时，弹出 `ToolInstallDialog`（不静默强行装，需用户点击确认），提供三种方式：
1. **一键自动安装（推荐，基于 `winget`）**：
   - 先检测 `shutil.which("winget")`；
   - SVN 优先安装纯命令行客户端 **SlikSVN**（包 ID：`SlikSVN.SlikSVN`），命令：
     ```powershell
     winget install --id SlikSVN.SlikSVN --silent --accept-package-agreements --accept-source-agreements
     ```
     > 选用 SlikSVN 的原因：体积小、纯命令行无右键菜单冲突、不会覆盖用户现有 TortoiseSVN 配置，且安装后即可直接使用 `svn.exe`；同时也提供备选安装 `TortoiseSVN.TortoiseSVN`（需附加参数安装 CLI）。
   - Git（预留）：`winget install --id Git.Git --silent --accept-package-agreements --accept-source-agreements`。
   - 安装过程通过 `QProcess` 后台运行，实时输出日志；安装完成后自动刷新进程内搜索路径（读取注册表 `Machine/User PATH` + 常见目录）并重新探测 `svn.exe`，无需重启启动器。
2. **手动指定 `svn.exe` 路径**：提供文件选择框，选定后校验 `svn --version` 并持久化保存。
3. **离线/无 winget 兜底**：若系统无 `winget` 或安装失败，给出明确原因和官方下载指引，仍允许手动指定路径。

---

### 3.3 SVN 检查面板设计与交互流程（`svn_panel.py`）

#### 界面布局（左右分栏 `QSplitter`）
- **窗口属性**：非阻塞独立窗口（同一仓库重复打开直接置顶激活），默认尺寸 `1200 × 720`，最小 `900 × 560`。
- **左侧主工作区**（约占 62% 宽度）：
  1. **顶部仓库信息栏**：仓库名称、本地工作副本路径、远端 URL、当前 Revision、工作副本状态徽章（干净 / 有本地改动 / 有远端更新 / 存在冲突 / 已锁定）。
  2. **核心操作栏**：
     - **「检查项目」**（主高亮按钮）：执行完整的自动检查工作流；
     - 辅助快捷按钮：**「仅刷新状态」**、**「清理（Cleanup）」**、**「解决冲突…」**（仅存在冲突时高亮可用）、**「取消当前任务」**（任务运行中可用）。
  3. **过滤规则区（只读卡片/折叠区）**：
     - 显示当前仓库已加载的过滤规则列表（来自 `svn propget svn:global-ignores <wc_root>` 及根目录 `svn:ignore`），清晰列出已过滤的文件夹与文件模式（如 `Binaries`、`DerivedDataCache`、`Intermediate`、`Saved`、`.vs`、`.vsconfig`、`*.sln`）；
     - 自动对比 UE 标准过滤清单，显示状态标签：
       - `正常`（已覆盖全部标准规则）
       - `不完整（缺失：xxx）`
       - `未配置过滤规则`
     - 右侧提供 **「初始化过滤规则」** 按钮（不提供手动编辑框，保持简洁）。
  4. **工作副本变更与远端更新列表（`QTableWidget`）**：
     - 列定义：`本地状态 | 远端状态 | 冲突 | 文件路径`；
     - 所有列采用 `QHeaderView.ResizeMode.Interactive`、`setStretchLastSection(False)`，支持鼠标拖动列宽且刷新数据时保留用户调整的宽度；
     - 右键菜单也支持对该条目执行「查看提交日志（Log）」「导出文件」「在资源管理器中定位」；若条目为冲突状态，直接提供冲突解决快捷入口。
- **右侧日志面板**（约占 38% 宽度，`LogPane`）：
  - 复用 `launcher.log_panel.ColorLogView`，深色背景 + 红/黄/白三色高亮；
  - 顶部带错误/警告计数、`清空`、`复制`、`收起/展开` 按钮；
  - 所有执行的 SVN 命令（如 `> svn status --show-updates --xml ...`）、标准输出、错误输出和 `ue_svn_ignore_v1.1.bat` 输出均实时打印在此。

#### 「检查项目」按钮完整执行状态机
```mermaid
flowchart TD
    A["点击「检查项目」"] --> B["1. 检测 svn.exe 是否可用"]
    B -- 缺失 --> B1["弹出安装/配置引导窗口"]
    B -- 可用 --> C["2. 执行 svn status --show-updates --xml"]
    C --> D{"是否检测到工作副本锁定<br/>或异常需清理?"}
    D -- 是 --> E["自动执行 svn cleanup"]
    E --> F["重新获取 svn status --show-updates --xml"]
    D -- 否 --> G{"本地是否存在待提交改动?<br/>(M/A/D/R/属性变更/未版本化)"}
    F --> G
    G -- 是 --> H["弹出「提交确认窗口」<br/>勾选待提交项 + 输入提交日志"]
    H -- 提交并继续 --> I["按需 svn add 未版本化项<br/>执行 svn commit -m ..."]
    I --> J["3. 执行 svn update --non-interactive --accept postpone"]
    H -- 跳过提交直接拉取 --> J
    H -- 取消 --> Z["中止本次检查"]
    G -- 否（本地干净） --> J
    J --> K["4. 重新执行 svn status --xml 检查冲突"]
    K --> L{"是否存在冲突文件?<br/>(内容/属性/树冲突)"}
    L -- 是 --> M["自动弹出「SVN 冲突解决窗口」"]
    L -- 否 --> N["刷新状态表格与过滤规则<br/>提示：检查与同步完成"]
```

> **设计说明**：
> - 所有 `svn` 查询命令（`info`、`status`、`log`）统一加 `--xml --non-interactive`，解析标准 UTF-8 XML，彻底规避 Windows 中文路径乱码及多语言 CLI 输出格式差异。
> - `svn update` 强制附加 `--accept postpone`，确保拉取不会因冲突阻塞在命令行交互提示，而是完整拉取后交由 GUI 冲突窗口统一解决。
> - 如果 `svn update` 过程中报 `E155004`（Working copy locked），自动重试一次 `svn cleanup` 后再提示或重试，减少手动干预。

---

### 3.4 SVN 冲突解决窗口（`conflict_dialog.py`）与文件日志/导出

当拉取后存在任何冲突项时自动弹出（也可从主面板点击「解决冲突…」手动打开）：

- **表格列**（全部 `QHeaderView.ResizeMode.Interactive`，刷新保留列宽）：
  - 单仓库模式：`文件名 | 相对路径 | 冲突类型 | 解决状态`
  - 批量插件模式增加首列：`所属插件 | 文件名 | 相对路径 | 冲突类型 | 解决状态`
- **选择模式**：`ExtendedSelection`（支持单选，也支持 Ctrl/Shift 多选批量解决）。
- **右键菜单项**：
  1. **使用远端版本（Theirs）**：对选中项执行 `svn resolve --accept theirs-full --non-interactive "<file>"`；
  2. **使用本地版本（Mine）**：对选中项执行 `svn resolve --accept mine-full --non-interactive "<file>"`；
  3. 分隔线
  4. **查看提交日志（Log）…**：打开 `FileLogDialog`，执行 `svn log -v -l 50 --xml --non-interactive "<file>"`，展示该文件的历史版本表（`版本号 | 作者 | 时间（北京时间） | 提交说明`）及下方详情区（完整说明 + 该次提交改动的文件列表），支持点击「加载更多」；
  5. **导出文件…**：
     - 点击后弹出保存路径选择框（默认保留原文件名），默认导出当前工作副本中的文件；
     - 同时提供子菜单或选项：**导出本地文件** / **导出远端最新版本（HEAD）**（底层调用 `svn cat -r HEAD --non-interactive "<file>"` 写入目标路径，便于二进制资产如 `.uasset` 或代码文件冲突前做双份备份与对比）；
  6. 分隔线
  7. **在资源管理器中定位**：打开文件所在目录并选中该文件；
  8. **标记为已解决（使用当前工作文件）**：`svn resolve --accept working`（适用于用户手动合并完文件后消除冲突标记）。
- **实时状态更新**：每项解决成功后，状态列立刻更新为「已解决（采用远端 / 采用本地）」，全部解决后自动通知父面板刷新状态。

---

### 3.5 SVN 过滤规则加载与 `ue_svn_ignore_v1.1.bat` 集成（`ignore_rules.py`）

#### 读取与展示
- 执行：
  - `svn propget svn:global-ignores --non-interactive "<wc_root>"`
  - `svn propget svn:ignore --non-interactive "<wc_root>"`
- 按行去重整理后，在面板的「过滤规则」只读展示区清晰列出（例如：`Binaries`、`DerivedDataCache`、`Intermediate`、`Saved`、`.vs`、`.vsconfig`、`*.sln`）。
- 与 `ue_svn_ignore_v1.1.bat` 中的标准 UE 排除集合做比对，直观提示是否完整或缺失哪些条目。

#### 「初始化过滤规则」按钮执行逻辑
- 脚本路径：定位到项目根目录下的 `ue_svn_ignore_v1.1.bat`（可通过 `context.project_root / "ue_svn_ignore_v1.1.bat"` 获取；若不存在则报错提示）。
- 点击按钮后弹出简洁确认框，提供两种执行模式（直接对应脚本原生参数）：
  1. **完整初始化并移出已入库的缓存目标（推荐，`/fix`）**：覆写 `svn:global-ignores`、处理白名单，并将已经误入版本控制的 `Binaries / Intermediate / Saved` 等目录标记移出版本控制（本地文件完整保留）；
  2. **仅写入忽略规则（`/ignore`）**：只覆写 `svn:global-ignores` 与白名单，不做任何移出操作。
- **关键技术细节（防卡死 & 防乱码）**：
  - `ue_svn_ignore_v1.1.bat` 为 GBK（CP936）编码，读取其 `stdout/stderr` 时使用 `gbk`（`errors="replace"`）解码并输出到右侧日志面板；
  - 批处理脚本末尾包含 `if /i not "!cmdcmdline!"=="!cmdcmdline:%~nx0=!" pause`，为防止子进程因 `pause` 挂起，通过 `QProcess` 启动 `cmd.exe /c call "<bat_path>" /path "<wc_root>" /fix`（或 `/ignore`）后，立即调用 `process.write(b"\r\n")` 并 `process.closeWriteChannel()`（或重定向 `< nul`），确保脚本执行完毕后自动退出，**无需改动原 `.bat` 文件**。
- 执行完成后自动重新读取 `svn:global-ignores` 并刷新面板过滤规则展示区与状态列表（同时提醒用户：属性变更需提交一次才会同步给团队其他成员）。

---

### 3.6 引擎管理「已安装插件」批量检查窗口（`batch_plugins_dialog.py`）

#### 入口改造（`plugins/engine_manager/plugin_dialog.py`）
- `EnginePluginsDialog` 接收 `context`（若调用方未传入则优雅降级不显示该按钮）；
- 当 `context.has_service("vcs.checker")` 时，在底部按钮栏「编译插件…」右侧新增 **「检查插件状态…」** 按钮；
- 刷新列表或执行其他操作时同步管理该按钮的启用状态；
- 点击后将当前引擎已扫描到的 `self.plugins` 列表传给 `vcs.checker` 服务，打开 `BatchPluginsVcsDialog`。

#### 批量检查窗口布局与交互
- **左右分栏（`QSplitter`）**：右侧复用同一套三色日志面板（`LogPane`）。
- **左侧区域**：
  1. **顶部快捷选择栏**：「全选」「取消全选」「仅选 SVN 插件」「重新探测」。
  2. **插件选择与状态表格（`QTableWidget`）**（所有列 `QHeaderView.ResizeMode.Interactive`，刷新保留列宽）：
     - 列：`选择（复选框） | 插件名称 | 版本控制 | 检查状态 | 过滤规则 | 安装路径`
     - 打开窗口时后台快速探测每个插件目录的 VCS 类型（`SVN` / `Git（开发中）` / `无版本控制`）及 SVN 过滤规则状态；默认自动勾选所有 `SVN` 类型的插件（用户可自由单选、多选或全选）。
  3. **底部批量操作栏**：
     - **「检查选中插件」**：按顺序逐个处理勾选的插件：
       - 无版本控制：日志记录跳过，状态标为「无版本控制（已跳过）」；
       - Git 仓库：日志记录「Git 功能正在开发中（已跳过）」，状态标为「Git（开发中）」；
       - SVN 仓库：复用核心 SVN 流程（自动 cleanup → 若有本地改动则弹出该插件的提交确认窗，支持“全部跳过提交”选项避免多次弹窗打断 → `svn update --accept postpone` → 收集冲突）。
     - **「清理选中（Cleanup）」**：对勾选的 SVN 插件批量执行 `svn cleanup`；
     - **「初始化选中过滤规则」**：对勾选的 SVN 插件批量运行 `ue_svn_ignore_v1.1.bat`（选择 `/fix` 或 `/ignore` 模式后依次执行）；
     - **「打开详细面板」**（也支持双击任意 SVN 插件行）：打开该插件的独立 `SvnRepoDialog`，查看完整过滤规则、变更明细；
     - **「解决冲突…」**：当批量检查结束后若任意插件存在冲突，自动弹出统一的 `ConflictResolveDialog`（汇总所有有冲突的插件及其冲突文件，带「所属插件」列，右键完整支持使用远端/使用本地/查看日志/导出文件）。

---

## 四、实施阶段与任务拆分

### 阶段 1：跨插件协作底座（前置准备）
- 修改 `launcher/plugin_api.py`、`launcher/plugin_manager.py`：新增 `MenuActionSpec`、服务注册表（`register_service` / `get_service` / `has_service`）与菜单插槽（`register_menu_contributor` / `collect_menu_actions` / `unregister_owner`），并确保与 `DEV_PLAN_PROJECT_PLUGIN_MANAGEMENT.md` 完全兼容。
- 修改 `plugins/project_manager/__init__.py`：在 `create_context_menu` 中接入 `"project_manager.project_context_menu"` 插槽。
- 编写/更新集成测试验证主程序插件隔离与可选协作。

### 阶段 2：SVN 核心引擎、工具探测与自动安装
- 创建 `plugins/vcs_manager/detector.py`、`installer.py`、`svn_client.py`、`ignore_rules.py`、`runner.py`。
- 实现：
  - 仓库类型探测（支持无 CLI 时的 `.svn`/`.git` 探测 + 有 CLI 时的 `wc-root` 精确探测）；
  - `svn.exe` 探测、`winget` 一键安装 SlikSVN 与自定义路径持久化；
  - SVN 命令封装与 XML 解析（`info`、`status --show-updates`、`cleanup`、`add`、`commit`、`update --accept postpone`、`resolve`、`log -v`、`cat`、`propget`）；
  - `ue_svn_ignore_v1.1.bat` 非阻塞调用封装（GBK 解码 + 自动跳过 `pause`）。
- 编写纯单元测试（覆盖 XML 解析、仓库探测、过滤规则比对、bat 参数构造与 mock 命令执行）。

### 阶段 3：单仓库 SVN 面板、日志面板、冲突解决与提交弹窗
- 创建 `log_pane.py`、`tool_install_dialog.py`、`commit_dialog.py`、`file_log_dialog.py`、`conflict_dialog.py`、`svn_panel.py`。
- 接入 `plugins/vcs_manager/__init__.py`，向工程管理右键菜单注册 **「检查项目…」**。
- 验证：
  - 无版本控制 / Git / SVN 三种提示与弹窗分支；
  - 检查项目全流程（清理 → 提交 → 拉取 → 冲突解决）；
  - 冲突窗口右键四项核心功能（使用远端、使用本地、查看 Log、导出文件）；
  - 过滤规则只读加载与「初始化过滤规则」运行 `ue_svn_ignore_v1.1.bat`；
  - 所有表格列宽支持鼠标拖动且刷新保留。

### 阶段 4：引擎管理「已安装插件」批量检查接入
- 创建 `plugins/vcs_manager/batch_plugins_dialog.py`。
- 修改 `plugins/engine_manager/__init__.py` 与 `plugins/engine_manager/plugin_dialog.py`：向 `EnginePluginsDialog` 传入 `context`，在存在 `"vcs.checker"` 服务时展示 **「检查插件状态…」** 按钮并接入批量检查窗口。
- 验证批量全选/单选检查、批量初始化过滤规则、跨插件汇总冲突解决、双击打开单插件 SVN 面板，以及移除 `vcs_manager` 插件后 `project_manager` 与 `engine_manager` 均正常降级无报错。

### 阶段 5：自动化测试与回归验证
- 新增 `tests/test_vcs_manager.py`（单元测试 + 本地临时 SVN 仓库或 mock `QProcess` 集成测试 + GUI 冒烟测试，验证表格 `QHeaderView.Interactive`、右键菜单注册/降级、弹窗生命周期清理）。
- 运行全量测试套件确认无回归。

---

## 五、验收标准

1. **工程管理右键入口**：
   - 右键非版本控制工程 → 明确提示「当前项目没有版本控制」；
   - 右键 Git 工程 → 明确提示「Git 检查功能正在开发中」；
   - 右键 SVN 工程 → 打开带右侧实时三色日志面板的 SVN 检查窗口。
2. **工具缺失自动安装**：本机无 `svn.exe` 时，弹出安装引导弹窗，支持通过 `winget` 一键安装或手动指定路径，完成后无需重启即可继续检查。
3. **SVN 检查全流程**：点击「检查项目」能自动处理需要 `cleanup` 的工作副本、在有本地改动时弹出提交确认并提交、本地干净或提交后自动拉取远端更新、遇到冲突自动弹出冲突解决窗口。
4. **冲突解决右键能力**：冲突窗口右键支持「使用远端版本」「使用本地版本」「查看提交日志（Log）」「导出文件」，操作后状态实时刷新且日志面板有完整记录。
5. **过滤规则管理**：面板只读清晰展示当前仓库已配置的过滤规则与缺失状态；点击「初始化过滤规则」能顺利调用 `ue_svn_ignore_v1.1.bat` 完成覆写且不卡在 `pause`，日志中文无乱码，完成后规则展示自动刷新。
6. **引擎插件批量检查**：在引擎管理「已安装插件」窗口点击「检查插件状态…」，弹出多选批量检查窗口，支持全选/单选插件执行检查更新、清理、初始化过滤规则及冲突解决，且可双击进入单插件 SVN 面板。
7. **架构与规范合规**：所有表格列宽均可鼠标拖动（`QHeaderView.Interactive`）且刷新不重置；移除 `plugins/vcs_manager/` 后启动器与工程管理、引擎管理均可正常启动运行、零报错。
