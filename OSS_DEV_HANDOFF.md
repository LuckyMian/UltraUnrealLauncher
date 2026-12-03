# 跨主机开发占用声明（OSS 发布管理插件）

> **致另一台开发主机 / 协作者**：
> 本主机当前正在独立分支 **`feat/oss-dogecloud-cdn-refresh`** 针对 **`plugins/oss_publisher/`（OSS 发布管理插件）** 进行多吉云 CDN 自动刷新改造，为避免多机并行修改同一模块导致合并冲突，请先阅读本说明。

---

## 一、当前开发中的功能

- **功能名称**：OSS 发布管理 — **发布更新 `latest.json` 后自动刷新多吉云 CDN 缓存**
- **工作分支**：`feat/oss-dogecloud-cdn-refresh`（独立分支开发，暂不直接修改 `master`）
- **当前阶段**：**开发中（已编写开发计划，正在通过本机 Codex CLI 实施代码改造与离线回归测试）**
- **需求规格单**：[docs/bug/PUBLISHER_DOGECLOUD_CDN_REFRESH_SPEC.md](docs/bug/PUBLISHER_DOGECLOUD_CDN_REFRESH_SPEC.md)
- **详细开发计划**：[docs/DEV_PLAN_OSS_DOGECLOUD_CDN_REFRESH.md](docs/DEV_PLAN_OSS_DOGECLOUD_CDN_REFRESH.md)
- **通俗说明文档**：[SIMPLE_DEVDOC.MD](SIMPLE_DEVDOC.MD)

---

## 二、预计修改与新增的文件范围

| 变更类型 | 文件路径 | 说明 |
| :--- | :--- | :--- |
| **修改模块** | `plugins/oss_publisher/core/dogecloud_store.py` | 抽取公共多吉云 API 鉴权/请求方法，新增 `refresh_cdn_urls()` |
| **修改模块** | `plugins/oss_publisher/core/publisher.py` | `PublishConfig`/`PublishResult` 扩展 CDN 刷新字段，写入 `latest.json` 后触发刷新并失败降级 |
| **修改模块** | `plugins/oss_publisher/worker.py` | `_normal_params()` 补齐 `cdn_base_url` 环境变量兜底与类型校验 |
| **修改模块** | `plugins/oss_publisher/cli.py` | `publish` 与 `pack-and-publish` 新增 `--cdn-base-url` |
| **修改模块** | `plugins/oss_publisher/page.py` | `params()` 透传 `cdn_base_url`，多吉云占位提示，刷新失败温和提示 |
| **新增测试** | `tests/test_oss_dogecloud_cdn_refresh.py` | 离线回环 HTTP Server 与 UI/CLI/Worker 全链路单元测试 |
| **文档同步** | `OSS_DEV_HANDOFF.md`、`docs/DEV_PLAN_OSS_DOGECLOUD_CDN_REFRESH.md`、`SIMPLE_DEVDOC.MD` | 同步开发进度与验收清单 |

> **请另一台主机注意**：
> 1. 如需修改 `plugins/oss_publisher/` 下上述文件，请先同步 `feat/oss-dogecloud-cdn-refresh` 分支进度，避免合并冲突。
> 2. 上一期功能「项目瘦身与一键还原」已完成并合入 `origin/master`。
> 3. 其他插件（如 `engine_manager`、`project_manager`、`vcs_manager`、`appearance_settings` 等）不受本次开发影响。

---

## 三、开发完成后的交接方式

功能开发并跑通全量单元测试后，将更新本文件状态为「已完成（待合并/真机联调）」并在 `feat/oss-dogecloud-cdn-refresh` 分支同步状态。
