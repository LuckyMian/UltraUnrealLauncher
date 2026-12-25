# 版本控制（`vcs_manager`）

- **插件 ID**：`vcs.manager`
- **当前版本**：`1.5`
- **最近更新**：`2026-12-25`

## 功能简介

统一管理本机 SVN 与 Git 仓库及工具环境，提供「仓库管理（SVN + Git 混管）」多配置总表、独立的 SVN/Git 图形化管理面板、冲突解决与 UE 专属过滤规则初始化脚本调用，并通过 `PluginContext` 注册 `vcs.checker`、`vcs.profiles` 服务及右键菜单扩展。

## 更新日志

### v1.5（2026-12-25）

- 扩展 `svn_client.py` 锁死/工作队列错误识别（`E155037`、`E155009`、带工作副本上下文的 `E720005`），新增 `parse_svn_error_details()`、`resolve_wc_root_fallback()` 与严格限定在 `wc_root` 内的 `clear_readonly_for_paths()`。
- `VcsCheckerService` 新增 `resolve_svn_wc_root()`，升级 `cleanup_svn_repo()` 始终作用于仓库根目录并支持 `pre_cleanup_hook` 与 `E720005` 去只读后最多重试 1 次；修复 `update_svn_repo()` 与 `sync_single_repo()` 丢弃 `cleanup` 返回值的缺陷，清理失败立即返回真实根因（`failed_phase="cleanup"`），不再盲目重试 `svn update` 掩盖为 `E155037`。

### v1.4（2026-12-21）

- SVN 状态服务附带命令退出码及标准错误，供调用方诊断。

### v1.3（2026-12-16）
- **新增 SVN 工作副本 `incomplete`（不完整）状态识别与续拉支持**：
  - `svn_client.py`：`SvnStatusEntry` / `SvnStatusSummary` 新增 `is_incomplete`、`incomplete_entries`、`has_incomplete` 属性。
  - `__init__.py`：`VcsCheckerService.inspect_svn_repo()` 返回结构新增 `incomplete`、`incomplete_items`、`timed_out`、`cancelled` 字段并将 `incomplete` 排除在 `clean` 之外；`update_svn_repo()` 更新完成后复检是否存在残留 `incomplete`；`sync_single_repo()` 遇 `incomplete` 时自动执行 `cleanup` + `update` 补全。
- **修复取消或关闭启动器时后台 `svn.exe` / `git.exe` 进程残留，并优化大仓库拉取超时策略**：
  - `__init__.py`：同步 CLI 执行重构为基于 `Popen` + Windows Job Object + 后台 `read1` 流式读线程的 `_run_cli_sync_detailed()`，支持 `cancel_event` 即时取消、`ActiveSubprocessRegistry` 退出一键清场；`inspect_svn_repo` 默认超时放宽至 `600s`，`update_svn_repo` 改为 `600s` 无输出空闲超时（只要仍在持续传输就不会被固定总时长误杀）。
  - `runner.py`：`CommandRunner` 绑定 `ProcessTreeJob`，取消、超时与 `shutdown()` 统一按进程树彻底终止。

### v1.2（2026-12-08）
- **自动修复 SVN 缺失 `.svn/tmp` 目录导致的 `E720003` 报错**：新增 `ensure_svn_tmp_dir()`，在 `VcsCheckerService`、仓库管理标签页、独立 SVN 面板及插件批量检查对话框执行 `svn cleanup` / `svn update` 前自动补建缺失的 `.svn/tmp` 目录。
- **增强 `svn update` 失败自愈重试**：`needs_cleanup_from_error()` 新增识别 `Unable to create pristine install stream` 错误，`VcsCheckerService.update_svn_repo()` 遇锁定或 pristine 错误时自动补建 `.svn/tmp`、执行 `svn cleanup` 并自动重试拉取。
- **细化多仓库同步阻塞错误透传**：`VcsProfileService.sync_profile_repos()` 在存在阻塞仓库时，于 `error` 文案中明确附带各阻塞仓库名称及具体错误原因。

### v1.1（2026-12-07）
- **SVN 仓库「仅拉取不提交」状态**：
  - 在「仓库管理」列表右键任意 SVN 仓库可勾选/取消 **「仅拉取不提交」**（Git 仓库不显示），自动持久化至配置并支持 JSON 导入导出。
  - 开启后列表直观标识为 `SVN · 仅拉取` 与 `[仅拉取]`，本地改动标注「不提交」且不计入一键检查的待提交不干净统计。
  - 独立 SVN 检查面板点击「检查项目」时自动跳过提交弹窗、保留本地改动并直接拉取远端更新；同时 `vcs.profiles` 外部仓库同步服务（供 AutoPack 步骤 0 调用）不再被该仓库的本地改动阻塞。

### v1.0（2026-12-06）
- 确立插件 `1.0` 版本基线，汇总当前核心能力：
  - **仓库管理（SVN + Git 混管）**：支持手动添加或扫描子目录批量导入 `.svn` / `.git` 仓库、一键检查状态、一键拉取远端同步、多配置切换与 JSON 导入导出（自动记住上次关闭时的配置）。
  - **独立 SVN 检查面板**：集成清理、仅提交/提交并更新、大批量文件 `--targets` 清单提交（规避 Windows 命令行长度限制）、冲突解决（远端/本地/日志/导出）、`ue_svn_ignore_v1.1.bat` 过滤规则初始化与顶部常驻网速/进度条。
  - **独立 Git 管理面板**：支持切换/新建分支、合并与冲突处理、放弃本地更改、Commit / Pull / Push、Fetch 刷新、日志查看与 `ue_git_ignore_v1.1.bat` 过滤规则初始化。
  - **跨插件协作与环境设置**：支持 `svn.exe` / `git.exe` 路径检测与安装引导，向「工程管理」「引擎管理」「OSS 发布管理」及「自动打包」提供统一仓库检查与配置服务。
