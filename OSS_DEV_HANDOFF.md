# 跨主机开发占用声明（OSS 发布管理插件）

> **致另一台开发主机 / 协作者（当前占用中）**：
> 本主机正在执行 **新插件 `AutoPack（自动打包）` 与 OSS 插件改造**（详见 [docs/DEV_PLAN_AUTOPACK.md](docs/DEV_PLAN_AUTOPACK.md)），当前阶段：**阶段 1～2（开发与验证中）**。
>
> - **预计改动 `plugins/oss_publisher/` 范围**：
>   - `plugins/oss_publisher/config_store.py`：预设字段新增 `svn_url`（默认空，兼容老预设）
>   - `plugins/oss_publisher/page.py`：「本地打包」页签第 1 行新增「SVN 仓库地址」输入框与「从工程读取」快捷回填
>   - `plugins/oss_publisher/slimming/operations.py` & `vcs_backend.py`：增强空目录 / 瘦身无 `.svn` 态的初始化拉取并保护 `PakManifest.json`
>   - `plugins/oss_publisher/__init__.py`：通过 `PluginContext.register_service("oss.publisher", ...)` 暴露预设读取、状态检测与受控 Worker 调度服务（供 `plugins/auto_pack/` 无硬导入调用）
> - **协作提示**：请暂缓修改上述 `plugins/oss_publisher/` 文件，待本主机完成测试验证并更新本文档释放占用后再合入。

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
   - 已在 `plugins/oss_publisher/slimming/vcs_backend.py` 排除 `Plugins/*/Intermediate`、`Binaries`、`Saved`、`DerivedDataCache` 未跟踪编译缓存，并在 `operations.py` 修复 `run_slim_check_svn()` 未定义变量隐患（提交失败弹窗逻辑随后在 `bug-007` 中统一收口至 `vcs.checker`）。
7. **`bug-007`：项目瘦身移除重复 SVN 提交流程，统一复用 `vcs.checker`「SVN 项目检查」窗口**（[docs/bug/bug-007.md](docs/bug/bug-007.md)）
   - 已删除 `plugins/oss_publisher/slimming/tab_widget.py` 中的重复弹窗 `DirtySvnCommitDialog`、冗余按钮 `open_vcs_btn`、`auto_commit` 续跑逻辑，以及 `operations.py` / `vcs_backend.py` 中的重复自动提交分支；
   - 顶部「项目检查 (SVN)…」按钮与瘦身前 `ERR_SVN_DIRTY` 未提交拦截均直接通过 `PluginContext.get_service('vcs.checker').open_repo_checker(...)` 弹出统一「SVN 项目检查」窗口（未启用 `vcs_manager` 插件时优雅降级不报错），并完成 11 项瘦身测试、76 项 OSS 单测与 28 项插件集成测试验证。

- **通俗说明文档**：[SIMPLE_DEVDOC.MD](SIMPLE_DEVDOC.MD)
- **备注**：历史分支 `feat/oss-multiprocess-cook` 仍暂缓合入 `master`。
