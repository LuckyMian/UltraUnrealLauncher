# 开发计划：版本控制 SVN 仓库支持右键切换「仅拉取不提交」状态

> **文档路径**：`docs/DEV_PLAN_VCS_SVN_PULL_ONLY.md`
> **状态**：已完成（代码实施 + 单元测试全部通过）
> **涉及模块**：
> - `plugins/vcs_manager/repo_store.py`
> - `plugins/vcs_manager/svn_repo_manager_tab.py`
> - `plugins/vcs_manager/svn_panel.py`
> - `plugins/vcs_manager/__init__.py`
> - `tests/test_vcs_manager.py`

---

## 一、需求背景

在「版本控制 → 仓库管理」中统一管理多个 SVN 仓库（例如 UE 引擎插件、公共库或只读依赖库）时，部分 SVN 仓库在本地只需要持续拉取远端更新、不需要（也不希望误操作）向远端提交本地改动。

因此需要支持：
1. 在「版本控制 → 仓库管理」表格中，**右键任意 SVN 仓库**可勾选/取消 **「仅拉取不提交」** 状态，并持久化保存在配置及 JSON 导入导出文件中；
2. 处于「仅拉取不提交」状态的 SVN 仓库，在列表显示、独立 SVN 面板的「检查项目」流程，以及对外暴露的 `vcs.profiles` 批量同步服务（供 AutoPack 步骤 0 外部仓库同步调用）中，均遵循 **只拉取、不提交、不被本地改动阻塞** 的行为约定。

---

## 二、跨插件耦合检查

- 本次修改严格限定在 `plugins/vcs_manager/` 与 `tests/test_vcs_manager.py`。
- 不修改主程序 `launcher/`，不修改 `plugins/auto_pack/` 或其他业务插件，不新增跨插件 `import`。
- `VcsCheckerService.open_repo_checker` 与 `VcsCheckerService.sync_single_repo` 仅新增带默认值（`pull_only: bool = False`）的可选关键字参数，对现有所有调用方保持 100% 向后兼容。
- 所有表格列宽继续保持 `QHeaderView.Interactive`，不锁定列宽。

---

## 三、技术方案设计

### 1. 配置持久化与 JSON 导入导出（`plugins/vcs_manager/repo_store.py`）
- 在 `clean_repo_entries()` 中为每个仓库条目新增可选布尔字段 `pull_only`：
  - 缺省为 `False`（兼容所有历史 `vcs_svn_repos.json` 与外部导入 JSON）；
  - 若提供非布尔值，抛出 `ValueError("pull_only 必须为布尔值")`。
- `export_profile_file()` 与 `import_profile_file()` 自动保留 `pull_only` 字段。

### 2. 仓库管理列表右键菜单与状态展示（`plugins/vcs_manager/svn_repo_manager_tab.py`）
- **`ManagedRepoRow`** 新增字段 `pull_only: bool = False`，在 `_build_row()` 与 `_serialize_current_repos()` 中读写。
- **右键菜单（`create_context_menu`）**：
  - 仅对 SVN 仓库（`is_svn == True`）新增可勾选菜单项 **`仅拉取不提交`**（`setCheckable(True)`，`setChecked(row.pull_only)`，非忙碌状态可用）；
  - 触发后调用 `_toggle_row_pull_only(idx)`：翻转 `row.pull_only`，刷新当前行状态与显示，并调用 `_auto_persist_if_saved_profile()` 立即落盘（未保存配置则标脏），同时在底部状态栏给出明确反馈。
- **表格视觉反馈（`_fill_row_cells` / `_apply_status_summary_to_row`）**：
  - **类型列**：普通 SVN 显示 `SVN`，开启仅拉取后显示 `SVN · 仅拉取`（带完整 Tooltip 说明）；
  - **本地改动列**：开启仅拉取且存在本地改动时显示 `N 项改动（不提交）`，无改动时显示 `干净`；
  - **状态概览列**：开启仅拉取时在概览前缀加上 `[仅拉取]`（例如 `[仅拉取] 远端 2 项待更新`、`[仅拉取] 已同步（干净）`）；
  - **一键检查汇总**：统计「本地不干净」仓库数时跳过已设为 `pull_only` 的 SVN 仓库（仍正常统计其远端更新数与冲突数）。

### 3. 独立 SVN 面板联动（`plugins/vcs_manager/svn_panel.py` & `__init__.py`）
- `SvnRepoDialog.__init__` 新增可选参数 `pull_only: bool = False`，并提供 `set_pull_only(enabled: bool)` 方法（当面板已打开且用户在列表右键切换状态后再次打开时可实时同步）。
- 当 `pull_only=True` 时：
  - 窗口标题显示 `SVN 项目检查 · {display_name} [仅拉取不提交]`；
  - 「检查项目」按钮 Tooltip 更新为提示跳过提交、直接拉取远端更新；
  - 点击 **「检查项目」** 进入 `_wf_check_local_changes()` 时：
    - 若存在冲突，仍按原流程弹出冲突解决窗口；
    - 若存在本地改动，**不再弹出 `CommitConfirmDialog`**，在右侧日志输出提示（如 `当前仓库已设为「仅拉取不提交」，跳过本地提交（保留 N 项本地改动），直接拉取远端更新…`），并直接执行 `_wf_run_update()` 拉取远端更新。
- `SvnRepoManagerTab._open_detail_for_row()` 打开面板时将 `pull_only=row.pull_only` 传递给 `service.open_repo_checker()`。

### 4. `vcs.profiles` / AutoPack 外部仓库同步联动（`plugins/vcs_manager/__init__.py`）
- `VcsCheckerService.sync_single_repo(repo_path, *, allow_pull=True, pull_only=False)`：
  - 当 `det.vcs_type == "svn"` 且 `pull_only=True` 时：
    - 检测到 `info["local_changes"]` 时**不返回 `status="dirty"` 阻塞**，而是继续判断 `remote_updates` 并在 `allow_pull=True` 时执行 `svn update`（仅当存在冲突、目录缺失或拉取错误时才阻塞）；
    - 返回结果 `message` 中补充说明 `（仅拉取模式，已跳过 N 项本地改动）`，便于日志排查。
- `VcsProfileService.sync_profile_repos()` 调用 `sync_single_repo` 时透传 `pull_only=bool(repo.get("pull_only", False))`。

---

## 四、任务拆分与验证标准

1. **T1（数据层）**：更新 `plugins/vcs_manager/repo_store.py`，支持 `pull_only` 校验、持久化与向后兼容导入导出。
2. **T2（界面与交互）**：更新 `plugins/vcs_manager/svn_repo_manager_tab.py`，为 SVN 仓库右键菜单新增可勾选的「仅拉取不提交」项，更新表格显示、状态汇总与面板透传。
3. **T3（独立面板与服务层）**：更新 `plugins/vcs_manager/svn_panel.py` 与 `plugins/vcs_manager/__init__.py`，实现 `pull_only` 模式下跳过提交弹窗直接拉取，以及 `sync_single_repo` / `sync_profile_repos` 的不阻塞拉取行为。
4. **T4（自动化测试与验证）**：
   - 在 `tests/test_vcs_manager.py` 补充单元测试：
     - `repo_store` 的 `pull_only` 默认值兼容、持久化与导出/导入测试；
     - `SvnRepoManagerTab` 右键菜单：SVN 仓库出现并可切换「仅拉取不提交」且自动保存，Git 仓库不出现该项，表格展示与状态汇总符合预期；
     - `SvnRepoDialog(pull_only=True)` 执行「检查项目」时有本地改动也不弹出提交框、直接触发 `svn update`；
     - `VcsCheckerService.sync_single_repo(..., pull_only=True)` 与 `VcsProfileService.sync_profile_repos` 在 SVN 仓库存在本地改动时不阻塞并正常拉取更新；
   - 运行 `.conda\python.exe -m unittest tests.test_vcs_manager tests.test_plugins -v` 全部通过。
