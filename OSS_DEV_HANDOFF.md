# 跨主机开发占用声明（OSS 发布管理插件）

> **致另一台开发主机 / 协作者**：
> 本主机正在准备针对 **`plugins/oss_publisher/`（OSS 发布管理插件）** 修复 **`bug-003`**（多吉云 `DeleteObjects` 缺少 `Content-MD5` 请求头导致远端瘦身/移除失败）。
> 当前阶段：**已完成根因定位与修复方案编写（未改动业务代码），待确认后提交推送本占用声明再实施代码修改**。

---

## 一、当前计划改动（`bug-003`）

- **问题与方案文档**：[docs/bug/bug-003.md](docs/bug/bug-003.md)
- **预计改动文件**：
  - `plugins/oss_publisher/core/dogecloud_store.py`（为 S3 客户端注册 `before-sign.s3.DeleteObjects` 钩子，补齐 `Content-MD5` 并清理新版 `botocore` 自动附带的柔性校验头）
  - `tests/test_oss_remote_management.py`（补充 `DeleteObjects` 补齐 `Content-MD5` 单元测试）
- **当前状态**：计划文档已编写，等待确认提交推送占用声明并开始代码修复。

---

## 二、已完成并推送的功能

1. **默认多吉云、远端工程移除与远端瘦身**（[docs/DEV_PLAN_OSS_REMOTE_MANAGEMENT.md](docs/DEV_PLAN_OSS_REMOTE_MANAGEMENT.md)）
   - 已合入并推送至 `origin/master`（`71a16cb`）。
2. **`bug-002`：「项目瘦身」扫描体积报错修复 & `release` 删除保护 `PakManifest.json` 与远端基线复用发布**（[docs/bug/bug-002.md](docs/bug/bug-002.md)）
   - 已完成实现、54 项 OSS 单元测试、GUI 冒烟测试及 `BJ_JiuKeShu` 真实 `WorkerJob` 扫描验收，已合并并推送至 **`origin/master`**（`79333fb`）。

- **通俗说明文档**：[SIMPLE_DEVDOC.MD](SIMPLE_DEVDOC.MD)
- **备注**：历史分支 `feat/oss-multiprocess-cook` 仍暂缓合入 `master`。
