# 跨主机开发占用声明（OSS 发布管理插件）

> **致另一台开发主机 / 协作者**：
> 本主机当前正在针对 **`plugins/oss_publisher/`（OSS 发布管理插件）** 开发 **默认多吉云、远端工程移除与远端瘦身（仅留最新版）** 功能，为避免多机并行修改同一模块导致合并冲突，请先阅读本说明。

---

## 一、当前开发中的功能

- **功能名称**：OSS 发布管理 — **默认多吉云、远端工程文件移除与远端瘦身（仅留最新版）**
- **当前阶段**：**开发中（已下发本机 Codex CLI 执行 T1 ~ T5）**
- **详细开发计划**：[docs/DEV_PLAN_OSS_REMOTE_MANAGEMENT.md](docs/DEV_PLAN_OSS_REMOTE_MANAGEMENT.md)
- **通俗说明文档**：[SIMPLE_DEVDOC.MD](SIMPLE_DEVDOC.MD)

---

## 二、预计修改与新增的文件范围

改动严格限定在 `plugins/oss_publisher/` 与 `tests/` 目录内，不修改主程序 `launcher/`：

| 变更类型 | 文件路径 | 说明 |
| :--- | :--- | :--- |
| **修改** | `plugins/oss_publisher/config_store.py`、`page.py`、`worker.py`、`cli.py` | 默认存储服务商切换为 `dogecloud`（兼容历史 `aliyun_oss` 预设与显式参数），接入远端移除/瘦身路由与入口按钮 |
| **修改** | `plugins/oss_publisher/core/storage.py`、`dogecloud_store.py`、`oss_store.py` | 为 `ObjectStore`/`MemStore`/`FSStore`/`DogeCloudStore`/`OSSStore` 补齐分页 `list_objects` 与分批 `delete_objects` |
| **新增模块** | `plugins/oss_publisher/core/remote_ops.py` | 远端工程全量移除与远端瘦身（Mark-and-Sweep 仅留最新版）的预览与执行核心逻辑 |
| **新增界面** | `plugins/oss_publisher/remote_dialog.py` | 远端移除与远端瘦身弹窗（输入工程名、扫描预览表格、二次确认、进度条与取消） |
| **新增测试** | `tests/test_oss_remote_management.py` | 覆盖默认多吉云、全量移除、多渠道共享对象瘦身、损坏清单拦截、`FSStore`/S3/OSS 适配与 GUI 弹窗测试 |

> **请另一台主机注意**：
> 1. 本次开发期间请暂缓修改上述 `plugins/oss_publisher/` 文件，或先在独立分支开发。
> 2. 同期正在排查并编写 `bug-002`（项目瘦身扫描报错 & `release` 删除后 `PakManifest.json` 保护）分析文档，暂不改动 `plugins/oss_publisher/slimming/` 代码。
> 3. 其他插件不受本次修改影响；历史分支 `feat/oss-multiprocess-cook` 仍暂缓合入。
