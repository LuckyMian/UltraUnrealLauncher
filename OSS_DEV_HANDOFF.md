# 跨主机开发占用声明（OSS 发布管理插件）

> **致另一台开发主机 / 协作者**：
> 本主机当前正在针对 **`plugins/oss_publisher/`（OSS 发布管理插件）** 进行 **`bug-001`** 修复与优化，为避免多机并行修改同一模块导致合并冲突，请先阅读本说明。

---

## 一、当前开发中的任务

- **任务编号 / 名称**：`bug-001` — **OSS 增量哈希文件级缓存（v2）、哈希计算实时进度条、变更归因与分包预览增强**
- **当前阶段**：**开发中（已下发本机 Codex CLI 执行 T1 ~ T5）**
- **详细分析与任务拆分**：[docs/bug/bug-001.md](docs/bug/bug-001.md)
- **通俗说明文档**：[SIMPLE_DEVDOC.MD](SIMPLE_DEVDOC.MD)

---

## 二、预计修改与新增的文件范围

改动严格限定在 `plugins/oss_publisher/` 与 `tests/` 目录内，不修改主程序 `launcher/`：

| 变更类型 | 文件路径 | 说明 |
| :--- | :--- | :--- |
| **修改** | `plugins/oss_publisher/packer/cook_index.py` | 升级 `cook_index.json` 至 v2（记录文件级 `[size, mtime_ns, sha1]`），向下兼容 v1 |
| **修改** | `plugins/oss_publisher/packer/stage_sync.py` | `collect_source_files()` 支持按文件级缓存复用 SHA1 与节流进度回调 `on_progress` |
| **修改** | `plugins/oss_publisher/packer/pipeline.py` | 接入增量哈希缓存与 `hash_diff` 实时 `progress` 事件，扩展 `PackResult` 变更归因摘要与高波及告警 |
| **修改** | `plugins/oss_publisher/page.py` | 接入 `hash_diff` 进度条与状态栏实时展示，优化 Cook / 预览摘要文案与双击分包弹窗“仅看本次变更”筛选 |
| **新增测试** | `tests/test_oss_incremental_hash.py` | 覆盖 v1→v2 兼容、增量哈希命中与伪变更统计、进度回调与取消、变更归因、UI 进度与弹窗筛选 |
| **文档同步** | `docs/bug/bug-001.md`、`SIMPLE_DEVDOC.MD`、`OSS_DEV_HANDOFF.md` | 同步开发进度与验收记录 |

> **请另一台主机注意**：
> 1. 本次开发期间请暂缓修改上述 `plugins/oss_publisher/packer/` 及 `plugins/oss_publisher/page.py` 文件，或先在独立分支开发。
> 2. 其他插件（如 `engine_manager`、`project_manager`、`vcs_manager`、`appearance_settings` 等）及 `plugins/oss_publisher/slimming/` 不受本次修改影响。

---

## 三、开发完成后的交接方式

功能开发并通过单元测试、GUI 冒烟测试及 `BJ_JiuKeShu` 实测验收后，将更新本文件状态为「已完成」并同步推送至远端分支。
