# 跨主机开发占用声明（OSS 发布管理插件）

> **致另一台开发主机 / 协作者**：
> 本主机当前正在针对 **`plugins/oss_publisher/`（OSS 发布管理插件）** 进行新功能规划与开发，为避免多机并行修改同一模块导致合并冲突，请先阅读本说明。

---

## 一、当前开发中的功能

- **功能名称**：OSS 发布管理 — **「项目瘦身」与一键还原**（SVN 版优先，Git 预留）
- **当前阶段**：**已完成实现、测试验收并已推送至 `origin/master`（另一台主机可直接 `git pull` 并在打包环境实测）**
- **详细开发计划**：[docs/DEV_PLAN_OSS_PROJECT_SLIMMING.md](docs/DEV_PLAN_OSS_PROJECT_SLIMMING.md)
- **通俗说明文档**：[SIMPLE_DEVDOC.MD](SIMPLE_DEVDOC.MD)

---

## 二、预计修改与新增的文件范围

为尽量减少与另一台主机的代码冲突，新功能将高度模块化拆分，对既有文件的改动控制在最小接入点：

| 变更类型 | 文件路径 | 说明 |
| :--- | :--- | :--- |
| **新增模块** | `plugins/oss_publisher/slimming/` | 独立子包：目录体积分析、SVN 预检/清理/还原、瘦身执行、元数据持久化、项目瘦身 Tab UI |
| **新增测试** | `tests/test_oss_slimming.py` | 瘦身、SVN 预检、Cleanup、双模式还原与跨插件降级测试 |
| **轻微修改** | `plugins/oss_publisher/page.py` | 在 `self.tabs` 末尾新增第 4 个页签「项目瘦身」，并透传当前预设路径与 `context` |
| **轻微修改** | `plugins/oss_publisher/worker.py` | 新增项目瘦身/扫描/SVN 清理/还原的后台任务路由 |
| **文档同步** | `SIMPLE_DEVDOC.MD`、`docs/DEV_PLAN_OSS_PROJECT_SLIMMING.md` | 同步开发进度与验收清单 |

> **请另一台主机注意**：
> 1. 如需修改 `plugins/oss_publisher/page.py` 或 `worker.py`，请先同步本机进度或在独立分支开发。
> 2. 此外，本机还保留了一个暂缓合入的本地分支 `feat/oss-multiprocess-cook`（UE 5 多进程 Cook 并发配置），目前未推送到 `master`，后续再统一合并。
> 3. 其他插件（如 `engine_manager`、`project_manager`、`vcs_manager`、`appearance_settings` 等）不受本次开发影响。

---

## 三、开发完成后的交接方式

功能开发并跑通单元测试后，将更新本文件状态为「已完成」并合并推送至 `origin/master`（同时清理或归档本声明）。
