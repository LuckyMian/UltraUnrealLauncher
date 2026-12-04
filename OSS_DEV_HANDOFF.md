# 跨主机开发占用声明（OSS 发布管理插件）

> **致另一台开发主机 / 协作者**：
> 本主机正在开发 **`plugins/oss_publisher/`（OSS 发布管理插件）** 的 **`bug-005`（增量 Cook 后自动刷新 UFS 清单，修复新增关卡/资产在打包预览中缺失）**。
> - **当前阶段**：已完成根因定位与方案文档（[docs/bug/bug-005.md](docs/bug/bug-005.md)），即将进入代码实现与测试验证阶段；**请暂勿同时修改以下文件**。
> - **预计改动范围**：`plugins/oss_publisher/packer/stage_sync.py`、`plugins/oss_publisher/packer/cooker.py`、`plugins/oss_publisher/packer/pipeline.py`、`plugins/oss_publisher/worker.py`、`plugins/oss_publisher/cli.py`、`plugins/oss_publisher/page.py`、`tests/test_oss_ufs_manifest_refresh.py`。
> - 完成后会第一时间更新本文档状态并推送至远端。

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

- **通俗说明文档**：[SIMPLE_DEVDOC.MD](SIMPLE_DEVDOC.MD)
- **备注**：历史分支 `feat/oss-multiprocess-cook` 仍暂缓合入 `master`。
