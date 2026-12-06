# 开发计划：「版本控制」插件支持 SVN + Git 混管、独立 Git 仓库管理面板与 `ue_git_ignore_v1.1.bat`

## 1. 需求背景与范围

在完成「版本控制」插件的双选项卡结构与全局仓库配置管理后，实际需要管理的 UE 工程与引擎插件中同时存在 **SVN** 和 **Git** 两类仓库。本期聚焦于：
1. **全局「仓库管理」选项卡升级为 SVN + Git 混管**：
   - 选项卡名称由「SVN 仓库管理」调整为 **「仓库管理」**，同一配置文件可同时存放并管理 SVN 与 Git 仓库。
   - 移除仅针对 SVN 的 **「仅选 SVN」** 按钮与 **「清理选中」** 按钮（SVN 清理留在独立 SVN 管理面板内操作）。
   - 扫描子目录添加时同时识别 `.svn` 与 `.git` 仓库；表格中明确展示仓库类型（`SVN` / `Git`）。
   - **两个批量一键功能同时支持 SVN + Git 混管**：
     - **「一键检查状态」**：纯只读检查每个勾选仓库（SVN 执行 `svn status -u --xml`，Git 执行 `git fetch` + `git status --porcelain=v2 --branch`），精准汇总哪些仓库**本地不干净（有未提交改动）、存在冲突、有本地提交尚未推送（Git Ahead）、或远端有新版本待拉取（SVN 远端更新 / Git Behind）**，并同步检测过滤规则状态。
     - **「一键同步选中（拉取远端）」**：对勾选的 SVN 与 Git 仓库统一执行远端拉取（SVN 执行 `svn update`，遇锁自动 `cleanup`；Git 执行 `git pull --no-edit`）；若存在冲突或因本地改动产生冲突/阻塞，明确标记并汇总提示用户**手动解决**（双击对应行即可打开独立管理面板手动处理，暂不自动弹批量提交或批量冲突解决弹窗）。
2. **「管理选中仓库…」统一路由（同步生效于工程管理右键「检查项目…」）**：
   - **SVN 仓库**：直接打开现有 `SvnRepoDialog`，所有功能逻辑保持不变。
   - **Git 仓库**：打开全新的 **独立 Git 仓库管理面板（`GitRepoDialog`）**。
3. **独立 Git 仓库管理面板（`GitRepoDialog`）核心能力**：
   - **切换分支**（切换本地分支、基于远端分支检出本地跟踪分支、新建分支）。
   - **合并（Merge）**（选择分支合并到当前分支；遇冲突支持冲突解决与 `git merge --abort` 中止合并）。
   - **放弃本地更改**（支持放弃选中/单个文件修改，或放弃全部本地更改并可选清理未跟踪文件，带二次确认）。
   - **Commit**（选择改动文件、填写提交说明、`git add` + `git commit`）。
   - **Pull / Push / Fetch**（拉取远端更新、推送本地提交并自动处理首次推送 `-u origin <branch>`）。
   - **提交日志（Log）与冲突解决**（查看文件/仓库提交日志；冲突时支持选择本地 Mine / 远端 Theirs / 导出备份 / 标记解决并继续合并）。
   - **UE Git 过滤规则初始化**：参照根目录 `ue_svn_ignore_v1.1.bat` 编写配套的 **`ue_git_ignore_v1.1.bat`**，在 Git 面板中展示 `.gitignore` 规则状态并支持一键初始化（`/fix` 与 `/ignore`）。
4. **「环境设置」选项卡补齐 Git 配置**：
   - 支持手动指定/校验 `git.exe` 路径与安装向导，并展示 `ue_git_ignore_v1.1.bat` 脚本就绪状态。

---

## 2. 跨插件耦合与架构检查

按照 `AGENTS.md` 规定检查：
- **改动范围**：工作区根目录新增 `ue_git_ignore_v1.1.bat`，代码改动全部位于 `plugins/vcs_manager/` 与 `tests/`，**不修改主程序 `launcher/`**。
- **跨插件依赖**：零硬导入其他业务插件；`vcs.checker` 服务签名保持不变，工程管理右键「检查项目…」自动获得 Git 面板支持。
- **表格列宽约定**：所有新增/修改的表格均采用 `QHeaderView.ResizeMode.Interactive`、`setStretchLastSection(False)`，刷新与切页保持用户拖动的列宽。

---

## 3. 模块与文件规划

### 3.1 新增文件

1. `ue_git_ignore_v1.1.bat`（**工作区根目录，必须保存为 GBK / cp936 编码**）
   - 对标 `ue_svn_ignore_v1.1.bat` 的参数与工作流：
     - `ue_git_ignore_v1.1.bat`（默认交互询问）
     - `ue_git_ignore_v1.1.bat /ignore`（仅写入/更新 `.gitignore`，不移出已跟踪文件）
     - `ue_git_ignore_v1.1.bat /fix`（写入 `.gitignore` + 将已被 Git 跟踪的排除目标执行 `git rm -r --cached` 移出版本控制，本地文件完整保留）
     - `ue_git_ignore_v1.1.bat /path "D:\Repo"`
   - 规则区块（用起止标记 `# >>> UE_GIT_IGNORE_START >>>` / `# <<< UE_GIT_IGNORE_END <<<` 幂等维护，不破坏用户原有自定义 `.gitignore`）：
     - 递归排除：`Binaries/`、`DerivedDataCache/`、`Intermediate/`、`Saved/`、`.vs/`、`.vsconfig`、`*.sln`
     - 根目录打包排除：`/Windows/`、`/Release/`、`/release/`
     - 白名单保留段（与 SVN 版保持一致，例如 `!Plugins/UnrealPackTimeVerification/Binaries/ThirdParty/Win64/TimeVerificationCrypto.dll`，附带各级父目录放行规则并在本地存在时 `git add -f` 确保保留跟踪）。

2. `plugins/vcs_manager/git_client.py` — **Git 命令行封装与解析模块**
   - 数据结构：
     - `GitRepoInfo`：仓库根目录、当前分支、上游分支（upstream）、Ahead/Behind 计数、远端 URL、是否 Detached HEAD、是否处于 Merging / Rebasing 状态。
     - `GitStatusEntry`：相对路径、绝对路径、暂存区状态（`index_status`）、工作区状态（`worktree_status`）、是否未跟踪、是否冲突、可读中文标签。
     - `GitStatusSummary`：包含 `info: GitRepoInfo`、`entries: list[GitStatusEntry]`，以及便捷属性 `conflicts`、`committable`、`modified_tracked`、`untracked`。
     - `GitBranchInfo`：分支名、是否当前分支、是否远端分支、上游跟踪名。
     - `GitLogEntry`：短哈希、完整哈希、作者、北京时间、提交说明、变更文件列表。
   - 核心解析器：
     - `parse_git_status_porcelain_v2(output, repo_root)`（解析 `git status --porcelain=v2 --branch -uall`）
     - `parse_git_branches(output)`（解析 `git branch -a` / `git for-each-ref`）
     - `parse_git_log(output)`（使用分隔符稳定解析提交记录与变更路径）
   - 命令构造器（全部附带 `--no-optional-locks` / UTF-8 路径不转义 `-c core.quotepath=false`）：
     - `build_git_status_args`、`build_git_fetch_args`、`build_git_pull_args`、`build_git_push_args`
     - `build_git_add_args`、`build_git_commit_args`
     - `build_git_branches_args`、`build_git_checkout_branch_args`、`build_git_create_branch_args`
     - `build_git_merge_args`、`build_git_merge_abort_args`、`build_git_merge_continue_args`
     - `build_git_discard_files_args`（放弃指定文件：`checkout --` / 清理未跟踪文件）、`build_git_discard_all_args`（`reset --hard HEAD` + 可选 `clean -fd`）
     - `build_git_resolve_args`（`checkout --ours` / `--theirs`）、`build_git_log_args`、`build_git_show_stage_args`

3. `plugins/vcs_manager/git_panel.py` — **独立 Git 仓库管理面板（`GitRepoDialog`）**
   - 布局对标 `SvnRepoDialog`：`QSplitter` 左侧主控区 + 右侧 `VcsLogPane` 三色日志终端。
   - **顶部信息与分支区**：
     - 仓库路径、远端 `origin` 地址、Ahead / Behind 提示（如 `当前分支：main（领先 2 个提交，落后 1 个提交）`）。
     - 分支管理行：本地/远端分支下拉框 + **「切换分支」** + **「新建分支…」** + **「合并分支…」**（处于合并冲突中时高亮显示 **「中止合并」**）。
     - 过滤规则区：展示 `.gitignore` 规则摘要与状态 + **「初始化过滤规则」** 按钮（调用 `ue_git_ignore_v1.1.bat`，提供 `/fix` 与 `/ignore` 选择）。
   - **文件变更表（`QTableWidget`，`QHeaderView.ResizeMode.Interactive`）**：
     - 列：`["选择", "文件路径", "工作区状态", "暂存状态", "冲突"]`。
     - 右键菜单：
       - `放弃此文件本地更改`（已跟踪文件执行 `git checkout -- <file>`；未跟踪文件二次确认删除）
       - `查看此文件提交日志…`
       - `打开所在文件夹`
       - （冲突文件额外显示）`使用本地版本 (Mine)`、`使用远端版本 (Theirs)`、`导出本地版本…`、`导出远端版本…`。
   - **操作按钮栏**：
     - `刷新状态 (Fetch)`
     - `Commit（提交）…`
     - `Pull（拉取）`
     - `Push（推送）`
     - `放弃本地更改…`（支持弹窗选择“仅放弃勾选文件”或“放弃全部已跟踪更改”，可勾选“同时清理未跟踪文件”，带清晰风险二次确认）
     - `查看提交日志…`
     - `解决冲突…`（有冲突时启用，支持批量按 Mine / Theirs 解决并 `git add` 标记完成）
     - `取消任务`

### 3.2 修改文件

1. `plugins/vcs_manager/ignore_rules.py`
   - 新增 `GIT_IGNORE_BAT_FILENAME = "ue_git_ignore_v1.1.bat"`。
   - 新增 `parse_git_ignore_rules(content: str) -> IgnoreRuleReport`（忽略 `#` 注释行、兼容尾随 `/` 匹配标准 UE 忽略项）。
   - 新增 `resolve_git_ignore_bat_path(project_root)` 与 `build_git_ignore_bat_command(bat_path, repo_root, mode="fix")`。

2. `plugins/vcs_manager/repo_store.py`
   - 新增 `scan_vcs_subdirectories(parent_dir, *, max_depth=2)`：同时扫描 `.svn` 与 `.git` 子目录（保留 `scan_svn_subdirectories` 作为兼容包装）。

3. `plugins/vcs_manager/svn_repo_manager_tab.py`
   - 移除 **「仅选 SVN」** 按钮与 **「清理选中」** 按钮。
   - 「扫描子目录添加…」改用 `scan_vcs_subdirectories`，弹窗显示仓库类型（`SVN` / `Git`）。
   - 表格新增 **「类型」** 列（显示 `SVN` / `Git` / `无`），保持 `QHeaderView.ResizeMode.Interactive`。
   - **「一键检查状态」升级为 SVN + Git 混管只读检查**：
     - SVN 仓库：`svn status -u --xml` + `svn propget`；展示本地改动数、远端待更新数、冲突/锁定与过滤规则。
     - Git 仓库：`git fetch` → `git status --porcelain=v2 --branch -uall` + 读取 `.gitignore`；在「本地改动」列展示本地未提交改动与待推送提交（如 `3 项改动 · ↑2 待推送` / `↑1 待推送` / `干净`），在「远端更新」列展示待拉取提交（如 `↓3 待拉取` / `最新`），在「状态概览」清晰标注分支、不干净、未推送、远端有新版本或存在冲突。
     - 完成后汇总统计：本地不干净仓库数、待推送仓库数、远端有新版本仓库数、存在冲突仓库数。
   - **「一键同步选中（拉取远端）」升级为 SVN + Git 混管一键拉取**：
     - SVN 仓库：检查锁定（必要时自动 `svn cleanup`）→ `svn update --non-interactive --accept postpone` → 刷新状态；如有冲突标记 `存在冲突（请手动解决）`。
     - Git 仓库：先检查状态，如已有冲突直接标记 `存在冲突（请手动解决）` 跳过；否则执行 `git pull --no-edit` → 刷新状态；如拉取产生冲突或被本地改动阻塞，标记 `存在冲突（请手动解决）` / `拉取受阻（请手动处理）`。
     - 全部完成后，如有冲突或受阻仓库，统一弹窗列出仓库名并提示双击对应行手动解决（不做自动提交，也暂不弹自动冲突解决器）。
   - 点击 **「管理选中仓库…」** / 双击行时统一交由 `service.open_repo_checker()` 按类型弹出 `SvnRepoDialog` 或 `GitRepoDialog`。
   - 右键菜单中，SVN 专属项（清理）仅对 SVN 行可用，Git 行支持「管理此仓库（打开独立面板）…」「仅检查此仓库状态」「拉取远端更新」「打开所在文件夹」「编辑名称/备注」「移除」。

4. `plugins/vcs_manager/__init__.py`
   - 选项卡 0 标题改为 **「仓库管理」**。
   - `VcsCheckerService` 新增 `ensure_git_cli()`，并将 `open_repo_checker()` 的 `git` 分支从提示框升级为打开 `GitRepoDialog`（支持单实例缓存与 `shutdown()` 关闭清理）。
   - `VcsEnvironmentTab` 补齐 `git.exe` 的路径输入、浏览、保存校验与安装向导，以及 `ue_git_ignore_v1.1.bat` 的就绪状态展示。

### 3.3 自动化测试

1. `tests/test_vcs_git_manager.py`（新增）
   - `git_client` 解析单测：`porcelain=v2 --branch`（含普通修改、未跟踪、冲突、Ahead/Behind、Merging、Detached HEAD）、分支列表解析、日志解析、命令构造（含首次 Push 自动 `-u`）。
   - `ignore_rules` Git 单测：`parse_git_ignore_rules`、脚本定位与命令构造、以及在临时真实目录中检验 `ue_git_ignore_v1.1.bat` 文件为合法 GBK 编码且规则完整。
   - GUI 集成测试（离屏 Qt）：
     - 验证选项卡名「仓库管理」与「环境设置」，确认「仅选 SVN」和「清理选中」按钮已移除。
     - 验证 `scan_vcs_subdirectories` 同时发现 `.svn` 和 `.git` 仓库。
     - 验证 `VcsCheckerService.open_repo_checker()` 对 SVN 仓库打开 `SvnRepoDialog`、对 Git 仓库打开 `GitRepoDialog`。
     - 验证 `GitRepoDialog` 的分支列表渲染、表格 `Interactive` 列宽、右键菜单、以及关键按钮（切换分支、合并、放弃本地更改、Commit、Pull、Push、初始化过滤规则）可用性。
2. 回归运行 `tests/test_vcs_repo_manager.py`、`tests/test_vcs_manager.py`、`tests/test_plugins.py`。

---

## 4. 实施步骤

1. 编写 GBK 编码的 `ue_git_ignore_v1.1.bat` 并扩展 `plugins/vcs_manager/ignore_rules.py`。
2. 实现 `plugins/vcs_manager/git_client.py`（Git 输出解析与命令构造）。
3. 实现 `plugins/vcs_manager/git_panel.py`（独立 `GitRepoDialog`：分支切换、合并、放弃本地更改、Commit、Pull、Push、冲突解决、日志与过滤规则初始化）。
4. 升级 `repo_store.py`、`svn_repo_manager_tab.py` 与 `__init__.py`（SVN + Git 混管、去掉「仅选 SVN」与「清理选中」、接入 `GitRepoDialog` 与环境设置 Git 配置）。
5. 编写并运行 `tests/test_vcs_git_manager.py` 及全量版本控制与插件测试，更新 `SIMPLE_DEVDOC.MD`。

---

## 5. 验收标准

1. 「版本控制」第一个选项卡显示为 **「仓库管理」**，不再有「仅选 SVN」和「清理选中」按钮；支持同时添加/扫描 `.svn` 与 `.git` 仓库并在表格中区分类型。
2. 选中 SVN 仓库点击 **「管理选中仓库…」**（或双击）仍弹开原 `SvnRepoDialog`；选中 Git 仓库点击 **「管理选中仓库…」**（或双击、或在工程管理右键「检查项目…」）弹开独立 `GitRepoDialog`。
3. 在 `GitRepoDialog` 中可正常执行：刷新状态（Fetch）、切换分支 / 新建分支、合并分支（含冲突处理与中止合并）、放弃单个或全部本地更改、Commit、Pull、Push、查看提交日志。
4. 根目录存在 GBK 编码的 `ue_git_ignore_v1.1.bat`，在 `GitRepoDialog` 中可查看 `.gitignore` 状态并一键初始化（`/fix` 与 `/ignore`），且可独立双击运行。
5. 点击 **「一键检查状态」** 可同时检查勾选的 SVN 与 Git 仓库，准确标出本地不干净、冲突、未推送（Git Ahead）与远端新版本；点击 **「一键同步选中（拉取远端）」** 可同时对 SVN 与 Git 执行拉取更新，遇冲突明确标记并汇总提示手动解决。
6. 所有表格支持鼠标拖动列宽；新增测试与原有测试全部通过。
