# 跨主机开发占用声明（OSS 发布管理插件）

> **致另一台开发主机 / 协作者**：
> 本主机正在开发 **`plugins/oss_publisher/`（OSS 发布管理插件）** 的 **`bug-004`（反复烘焙导致 `Saved/Cooked` 目录持续累加膨胀修复）**，请暂缓修改 `plugins/oss_publisher/` 相关文件，待本主机完成测试并推送释放后再拉取协作。

---

## 一、当前进行中任务（占用中）

- **任务编号**：`bug-004` — 反复烘焙/打包导致 `Saved/Cooked` 目录持续累加膨胀修复
- **设计文档**：[docs/bug/bug-004.md](docs/bug/bug-004.md)
- **当前阶段**：代码实现中
- **预计改动文件范围**：
  - `plugins/oss_publisher/packer/cooker.py`（全量 Cook 前清理 `Saved/Cooked/<Platform>`、`Stage` 后基于最新 UFS 清单安全清理孤立 Cooked 残留、体积统计与多平台/膨胀告警、独立 `inspect_cooked_dir` / `clean_cooked_dir` 能力）
  - `plugins/oss_publisher/config_store.py`（新增 `clean_cooked_before_full_cook`、`prune_orphan_cooked_after_stage` 预设项）
  - `plugins/oss_publisher/worker.py`（透传参数并新增 `inspect_cooked` / `clean_cooked` 后台操作）
  - `plugins/oss_publisher/cli.py`（补齐 `cook` / `stage` 清理参数与 `clean-cooked` 子命令）
  - `plugins/oss_publisher/page.py`（本地打包页签新增清理开关、Cooked 体积状态与一键清理 Cooked 缓存入口）
  - `tests/test_oss_cooked_cleanup.py`（新增自动化单元测试）

---

## 二、已完成功能与修复

1. **默认多吉云、远端工程移除与远端瘦身**（[docs/DEV_PLAN_OSS_REMOTE_MANAGEMENT.md](docs/DEV_PLAN_OSS_REMOTE_MANAGEMENT.md)）
   - 已合入并推送至 `origin/master`（`71a16cb`）。
2. **`bug-002`：「项目瘦身」扫描体积报错修复 & `release` 删除保护 `PakManifest.json` 与远端基线复用发布**（[docs/bug/bug-002.md](docs/bug/bug-002.md)）
   - 已合并并推送至 **`origin/master`**（`79333fb`）。
3. **`bug-003`：多吉云 `DeleteObjects` 缺少 `Content-MD5` 请求头修复**（[docs/bug/bug-003.md](docs/bug/bug-003.md)）
   - 已完成实现与验证。

- **通俗说明文档**：[SIMPLE_DEVDOC.MD](SIMPLE_DEVDOC.MD)
- **备注**：历史分支 `feat/oss-multiprocess-cook` 仍暂缓合入 `master`。
