# 跨主机开发占用声明（OSS 发布管理插件）

> **致另一台开发主机 / 协作者**：
> 本主机当前正在处理 **`plugins/oss_publisher/slimming/`（项目瘦身子模块）** 的 **`bug-007`（移除项目瘦身内重复的 SVN 提交流程与弹窗，检查仓库状态与瘦身前未提交拦截统一调用 `vcs.checker` 的「SVN 项目检查」窗口）**。
> - **当前阶段**：已完成方案编写与占用声明，即将进入代码重构与测试验证。
> - **预计改动文件**：`plugins/oss_publisher/slimming/tab_widget.py`、`plugins/oss_publisher/slimming/operations.py`、`plugins/oss_publisher/slimming/vcs_backend.py`、`tests/test_oss_slimming.py`、`docs/bug/bug-007.md`、`SIMPLE_DEVDOC.MD`、`OSS_DEV_HANDOFF.md`。
> - 请勿在本次占用释放前并行修改上述 `plugins/oss_publisher/slimming/` 文件。

---

## 一、已完成功能与修复

1. **默认多吉云、远端工程移除与远端瘦身**（[docs/DEV_PLAN_OSS_REMOTE_MANAGEMENT.md](docs/DEV_PLAN_OSS_REMOTE_MANAGEMENT.md)）
   - 已合入并推送至 `origin/master`（`71a16cb`）。
2. **`bug-002`：「项目瘦身」扫描体积报错修复 & `release` 删除保护 `PakManifest.json` 与远端基线复用发布**（[docs/bug/bug-002.md](docs/bug/bug-002.md)）
   - 已合并并推送至 **`origin/master`**（`79333fb`）。
3. **`bug-003`：多吉云 `DeleteObjects` 缺少 `Content-MD5` 请求头修复**（[docs/bug/bug-003.md](docs/bug/bug-003.md)）
   - 已完成实现与验证。
4. **`bug-004`：反复烘焙/打包导致 `Saved/Cooked` 目录持续累加膨胀修复**（[docs/bug/bug-004.md](docs/bug/bug-004.md)）
   - 已在 `plugins/oss_publisher/packer/cooker.py` 实现全量 Cook 前自动清空目标平台 `Saved/Cooked/<Platform>` 并重置 `cook_index.json`、`Stage` 后基于最新 `Manifest_UFSFiles_Win64.txt` 安全清理孤立残留（严格保留 `Metadata/`）、体积监控与多平台/超阈值告警，以及独立的 `inspect_cooked_dir` / `clean_cooked_dir` 能力；
   - 已同步接入 `config_store.py`、`worker.py`、`cli.py` 与 `page.py`（「本地打包」页签新增两个清理开关、Cooked 体积状态与「扫描 Cooked 体积 / 清理 Cooked 缓存…」按钮），补充 `tests/test_oss_cooked_cleanup.py` 并通过 68 项 OSS 单测与 3 项插件集成测试。
5. **`bug-005`：增量 Cook 后自动刷新 UFS 清单，修复新增关卡/资产在打包预览中缺失**（[docs/bug/bug-005.md](docs/bug/bug-005.md)）
   - 已在 `plugins/oss_publisher/packer/stage_sync.py` 实现 `collect_cooked_ufs_rels()`、`merge_ufs_manifest_entries()` 与原子刷新 `refresh_ufs_manifest()`（保留非 Cooked 的 Engine/Project 运行时 UFS 文件、补齐 `Saved/Cooked` 新增资产、移除失效条目、自动排除 `Metadata/` 与未选着色器）；
   - 已在 `cooker.py`（`run_cook()` 成功后自动刷新已存在的 `Manifest_UFSFiles_Win64.txt`）、`pipeline.py`（`run_pack_pipeline()` 只读兜底合并外部手动 Cook 的新增文件）、`worker.py`、`cli.py` 与 `page.py` 完成接入，补充 `tests/test_oss_ufs_manifest_refresh.py` 并通过 73 项 OSS 单测与 7 项插件集成测试。
6. **`bug-006`：项目瘦身前 SVN 提交失败（如工作副本过期 `E170004`）时提示更新并一键跳转至「SVN 仓库检查」面板**（[docs/bug/bug-006.md](docs/bug/bug-006.md)）
   - 已在 `plugins/oss_publisher/slimming/vcs_backend.py` 新增 `classify_svn_commit_error()` 并在 `commit_dirty()` 失败时透传结构化原因（`ERR_SVN_OUT_OF_DATE` / `reason` / `needs_update` / `wc_root`），同时排除 `Plugins/*/Intermediate`、`Binaries`、`Saved`、`DerivedDataCache` 未跟踪编译缓存误 `svn add`；
   - 已在 `plugins/oss_publisher/slimming/operations.py` 修复 `run_slim_check_svn()` 未定义变量隐患；
   - 已在 `plugins/oss_publisher/slimming/tab_widget.py` 增加 `_handle_svn_commit_failed()`，当瘦身前提交失败时提示用户更新，点「是」通过可选服务 `vcs.checker.open_repo_checker()` 跳转至「SVN 仓库检查」面板（无 `vcs_manager` 时优雅降级为警告弹窗），补充 `tests/test_oss_slimming.py` 并通过全量回归测试。

- **通俗说明文档**：[SIMPLE_DEVDOC.MD](SIMPLE_DEVDOC.MD)
- **备注**：历史分支 `feat/oss-multiprocess-cook` 仍暂缓合入 `master`。
