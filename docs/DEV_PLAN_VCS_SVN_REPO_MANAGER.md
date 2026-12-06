# 开发计划：「版本控制」插件新增「SVN 仓库管理」选项卡与多配置 JSON 管理

## 1. 需求背景与目标

当前「版本控制（`vcs_manager`）」插件的主页面仅包含本机 SVN / Git 命令行工具及过滤规则脚本的环境检测，实际的 SVN 检查入口分散在「工程管理」右键菜单和「引擎管理 → 已安装插件」弹窗中。对于跨工程、常驻在引擎目录或其他目录里的独立 SVN 版本库（例如放在引擎 `Engine/Plugins/` 下带 `.svn` 的第三方/自研插件、公共资产库、工具库等），缺乏一个**全局统一管理、一键检查本地提交与远端更新、按项目/场景切换配置并可另存为 JSON 文件**的集中入口。

本次改造目标：
1. **选项卡化重构「版本控制」插件页面**：
   - 新增 **「SVN 仓库管理」** 选项卡（作为默认首页签，方便高频日常使用）。
   - 将现有页面全部内容完整移入 **「环境设置」** 选项卡下，保留原有功能与行为。
2. **「SVN 仓库管理」选项卡核心功能**：
   - 支持添加/移除需要全局管理的本地 SVN 仓库目录（支持单目录添加、以及扫描某父目录下全部含 `.svn` 的子目录批量导入，方便一次性添加引擎插件目录中的 SVN 插件）。
   - 支持 **一键检查状态（本地改动 + 远端更新）**：只读并发/队列执行 `svn status -u --xml`，在表格中直观呈现每个仓库的**本地待提交数、远端待更新数、冲突/锁定状态与过滤规则状态**。
   - 支持 **一键同步（清理 → 提交确认 → 拉取更新 → 冲突汇总解决）**：复用现有 `CommitConfirmDialog`、`ConflictResolveDialog`、`svn_client` 与 `ue_svn_ignore_v1.1.bat` 机制。
   - 支持 **单独点开管理某个仓库**：双击表格行、点击「管理仓库…」按钮或右键菜单，直接复用 `VcsCheckerService.open_repo_checker()` 打开独立 `SvnRepoDialog` 进行单仓更新、提交、看日志、解冲突与过滤规则管理。
3. **类 OSS 的多配置文件（预设）体系 + JSON 另存为 / 读取 + 记住上次关闭时的配置**：
   - 参照 `oss_publisher` 的配置管理交互，提供顶部配置栏：配置下拉框、新建配置、保存配置、另存为 JSON…、从 JSON 读取…、删除配置。
   - **重点保障**：每次重新打开启动器，默认加载**上次关闭时所选用的配置文件**（切换配置时立即持久化 `last_profile_id`，关闭插件时再次兜底落盘），绝不会误回退到第一个配置文件。

---

## 2. 跨插件耦合与架构检查

按照 `AGENTS.md` 规定进行耦合检查：
- **改动范围**：全部位于 `plugins/vcs_manager/` 内部及 `tests/`，**不修改主程序 `launcher/`**。
- **跨插件依赖**：零硬导入其他业务插件（不 `import plugins.oss_publisher`、`plugins.engine_manager` 或 `plugins.project_manager`）。
- **服务与菜单扩展点**：继续保留 `vcs.checker` 服务注册与 `project_manager.project_context_menu` 菜单贡献点，对外接口保持 100% 向后兼容。
- **表格列宽约定**：所有新增表格均启用 `QHeaderView.ResizeMode.Interactive`、`setStretchLastSection(False)`，允许鼠标拖动列宽且在数据刷新/切页/切配置时保留用户已调整的列宽，内容超出时支持横向滚动。

---

## 3. 模块与文件规划

### 3.1 新增文件

1. `plugins/vcs_manager/repo_store.py` — **SVN 仓库配置存储与 JSON 导入/导出模块**
   - 默认本地配置库路径：`%LOCALAPPDATA%/UltraUnrealLauncher/vcs_svn_repos.json`（与 `vcs_tools.json`、`oss_publisher.json` 同级）。
   - 数据结构（`schema_version: 1`）：
     ```json
     {
       "schema_version": 1,
       "last_profile_id": "prof-uuid-1",
       "last_tab_index": 0,
       "profiles": [
         {
           "id": "prof-uuid-1",
           "name": "UE5.7 引擎插件库",
           "repos": [
             {
               "name": "MyEnginePlugin",
               "path": "D:/UE_5.7/Engine/Plugins/Marketplace/MyEnginePlugin",
               "enabled": true,
               "note": ""
             }
           ]
         }
       ]
     }
     ```
   - 外部另存为 / 读取的单配置 JSON 格式：
     ```json
     {
       "schema_version": 1,
       "kind": "vcs_svn_repo_profile",
       "profile": {
         "name": "UE5.7 引擎插件库",
         "repos": [ ... ]
       }
     }
     ```
   - **安全与原子性**：
     - 原子写入（`tempfile.mkstemp` + `fsync` + `os.replace`），单文件上限 `1 MiB`，禁止 UTF-8 BOM。
     - 配置文件损坏时设置 `storage_error = True` 并保留原文件不静默覆盖，在界面给出明确修复提示。
     - 路径归一化与同配置内去重（Windows 下 `os.path.normcase(os.path.normpath(...))`）。
   - **「记住上次关闭配置」核心保证**：
     - 切换配置下拉框时，**立即**更新 `store.last_profile_id` 并原子保存（区别于 `oss_publisher` 仅在点击“保存预设”时才写 `last_preset_id` 的旧行为）。
     - 通过「从 JSON 读取…」导入外部 JSON 时：自动将其登记为一个新配置（或覆盖同名配置，支持用户确认），立即设为当前激活配置并写入 `last_profile_id`，避免“上次读取了一个外部 JSON，重启后又回到第一个配置”。
     - 在插件 `shutdown()` / 页面关闭时再次同步当前 `last_profile_id`（以及可选的 `last_tab_index`），防止任何遗漏。
     - 启动加载时严格按 `last_profile_id` 定位；仅当该 ID 已被删除或配置库为空时才回退到第一项或空状态。

2. `plugins/vcs_manager/svn_repo_manager_tab.py` — **「SVN 仓库管理」选项卡界面与批量调度器**
   - **顶部配置管理栏**：
     - 配置下拉框（`QComboBox`）、当前配置名称输入框（或随下拉框/保存编辑）、按钮：`新建配置`、`保存配置`、`另存为 JSON…`、`从 JSON 读取…`、`删除配置`。
     - 展示未保存改动提示（例如增删目录后自动保存或显式提示并自动更新当前配置，具体策略：对已命名的当前配置，增删目录/勾选变更时可选择自动保存或点击“保存配置”；建议在增删目录后**直接持久化到当前已保存配置**，若当前为未保存的新配置则提醒点击「保存配置」，同时下拉切换时强制保存 `last_profile_id`）。
   - **目录管理栏**：
     - `添加目录…`：选择单个目录加入列表，自动检测 `.svn`（默认 `allow_parent_search=False`，若目录本身无 `.svn` 但位于某 SVN 副本内，提示是否改用其 SVN 根目录或按原路径保留）。
     - `扫描子目录添加…`：选择一个父目录（例如 `Engine/Plugins`），自动扫描其 1~2 层子目录中含 `.svn` 的仓库，弹出勾选框一键批量加入，专门服务于“引擎中带 SVN 仓库的插件”。
     - `移除选中`、`编辑名称/备注`、`全选`、`取消全选`、`仅选 SVN`。
   - **仓库列表表格（`QTableWidget`，`QHeaderView.Interactive`）**：
     - 列定义（共 7 列）：
       1. `选择`（复选框，默认勾选有效 SVN 仓库）
       2. `仓库名称`（默认目录名，可自定义）
       3. `状态概览`（如 `待检查` / `已同步（干净）` / `本地 3 项待提交 · 远端 2 项待更新` / `存在冲突（1）` / `需清理` / `非 SVN` / `目录不存在`）
       4. `本地改动`（数字或明细摘要，如 `3 项` / `干净`）
       5. `远端更新`（数字或明细摘要，如 `2 项可拉取` / `最新`）
       6. `过滤规则`（如 `已配置` / `缺少规则` / `未检测`）
       7. `本地目录`（完整路径 + ToolTip）
     - 支持右键菜单：`打开独立 SVN 管理面板…`、`仅检查此仓库状态`、`同步此仓库（提交+拉取）`、`打开所在文件夹`、`编辑名称`、`从列表移除`。
     - 双击任意行直接打开该仓库的独立 `SvnRepoDialog`（调用 `service.open_repo_checker()`）。
   - **批量操作栏**：
     - `一键检查状态`（推荐高频操作）：对所有勾选的 SVN 仓库依次执行 `svn status -u --xml`（只读，不改动文件）+ `svn propget` 检查过滤规则，汇总输出“多少个有本地待提交、多少个有远端更新、多少个有冲突”。
     - `一键同步选中（提交 + 更新）`：复用 `BatchPluginsVcsDialog` 的状态机流程：自动 `cleanup` → 有本地改动弹出 `CommitConfirmDialog`（支持跳过本次/跳过后续全部提交）→ 执行 `svn update` → 刷新状态 → 汇总冲突并弹出 `ConflictResolveDialog`。
     - `管理选中仓库…`：打开当前高亮行的独立 `SvnRepoDialog`。
     - `清理选中`（批量 `svn cleanup`）、`初始化过滤规则`（批量运行 `ue_svn_ignore_v1.1.bat`）、`解决冲突…`、`取消任务`。
   - **日志与状态反馈**：
     - 所有 SVN 命令执行过程与结果同步写入主窗口右侧三色日志终端（`self.context.append_log(text, level, "VCS")`），同时在选项卡底部提供实时状态栏（进度如 `正在检查 (2/8)：MyPlugin…`）。

### 3.2 修改文件

1. `plugins/vcs_manager/__init__.py`
   - 将原 `VcsSettingsPage` 拆分为：
     - `VcsEnvironmentTab(QWidget)`：承载原「环境设置」的全部控件与逻辑（SVN 路径、Git 状态、过滤规则脚本、重新检测环境），对外保留兼容方法（如 `refresh_status`、`svn_input`、`svn_status`、`git_status`、`bat_status`）以免破坏既有测试。
     - `VcsMainPage(QWidget)`（或保留类名 `VcsSettingsPage` 作为主容器以保持测试导入兼容）：顶部标题与简介 + `QTabWidget`，包含：
       - Tab 0：**「SVN 仓库管理」**（`SvnRepoManagerTab`）
       - Tab 1：**「环境设置」**（`VcsEnvironmentTab`）
     - 切换选项卡时，切到「环境设置」可按需刷新环境状态；`shutdown()` 时安全终止 `SvnRepoManagerTab` 的后台 `CommandRunner` 并保存当前激活配置 ID。

### 3.3 自动化测试文件

1. `tests/test_vcs_repo_manager.py`（新增）
   - **配置存储单测**：
     - 原子保存与重新加载、多配置增删改、路径归一化去重。
     - **核心回归测试**：创建配置 A、配置 B，切换到配置 B 后不点“保存配置”直接销毁并重新实例化存储/页面，验证重新打开后默认选中**配置 B**（而不是回到配置 A）。
     - 外部 JSON 另存为导出与导入（含无效 JSON、UTF-8 BOM 拒绝、损坏文件保护不覆盖原文件）。
   - **目录扫描单测**：
     - 模拟引擎插件目录（含多个 `.svn` 子目录与非 `.svn` 目录），验证批量扫描准确发现所有 SVN 仓库且不重复添加。
   - **GUI 与状态机冒烟测试**（使用离屏 Qt + Mock `CommandRunner`）：
     - 验证 `VcsManagerPlugin` 创建后的 `QTabWidget` 包含「SVN 仓库管理」和「环境设置」两个选项卡，原有环境设置控件可正常工作。
     - 验证表格表头 `ResizeMode.Interactive` 且刷新后保持用户拖动的列宽。
     - 验证「一键检查状态」能正确解析模拟的 `svn status -u --xml`，在表格中准确显示本地改动数与远端更新数。
     - 验证双击行 / 点击「管理选中仓库…」正确触发 `service.open_repo_checker()`。
2. 回归运行现有 `tests/test_vcs_manager.py` 与 `tests/test_plugins.py`，确保旧功能与插件加载零回归。

---

## 4. 实施步骤

1. 实现 `plugins/vcs_manager/repo_store.py`，完成多配置存储、原子写入、JSON 导出/导入、路径去重与 `last_profile_id` 持久化逻辑。
2. 实现 `plugins/vcs_manager/svn_repo_manager_tab.py`，完成配置管理栏、目录添加/扫描、可拖动列宽表格、只读一键检查状态、一键同步队列状态机及单仓管理入口。
3. 重构 `plugins/vcs_manager/__init__.py`，引入 `QTabWidget`，将现有设置迁入「环境设置」选项卡并接入「SVN 仓库管理」选项卡及 `shutdown()` 持久化钩子。
4. 编写 `tests/test_vcs_repo_manager.py` 并使用 `.conda` 环境运行相关单元测试及现有 `tests/test_vcs_manager.py`、`tests/test_plugins.py`。
5. 更新 `SIMPLE_DEVDOC.MD` 将状态标记为已完成并补充验收结果。

---

## 5. 验收标准

1. 打开「版本控制」插件，顶部显示 **「SVN 仓库管理」** 与 **「环境设置」** 两个选项卡；原 SVN/Git 工具路径及过滤规则脚本检测全部位于「环境设置」下且功能正常。
2. 在「SVN 仓库管理」中可以添加任意本地 SVN 仓库目录，也支持扫描某父目录（如 UE 引擎的 `Engine/Plugins`）一键勾选导入其中的 SVN 仓库。
3. 点击 **「一键检查状态」** 能汇总展示各仓库的本地待提交数量、远端待更新数量、冲突及过滤规则状态；点击 **「一键同步选中」** 能按 清理 → 提交确认 → 拉取更新 → 冲突解决 全流程执行。
4. 双击任意仓库行或点击 **「管理选中仓库…」**，能打开该仓库独立的 SVN 详细管理面板进行单独更新和提交。
5. 支持新建/切换/保存/删除多套配置，支持 **「另存为 JSON…」** 与 **「从 JSON 读取…」**。
6. 切换到非首个配置文件（或读取外部 JSON 配置）后关闭启动器再重新打开，默认加载的依然是**上次关闭时的配置文件**，不会回到第一个配置文件。
7. 表格所有列支持鼠标拖动调整列宽，刷新数据或切换选项卡时保持用户列宽。
