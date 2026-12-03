# 跨主机开发占用声明（OSS 发布管理插件）

> **致另一台开发主机 / 协作者**：
> 本主机针对 **`plugins/oss_publisher/`（OSS 发布管理插件）** 并行开展的两项任务已全部完成合入与验收，当前占用已释放。

---

## 一、已完成并合入的功能

1. **多吉云 CDN 自动刷新**（[docs/DEV_PLAN_OSS_DOGECLOUD_CDN_REFRESH.md](docs/DEV_PLAN_OSS_DOGECLOUD_CDN_REFRESH.md)）
   - 发布写入 `latest.json` 后自动调用多吉云 `/cdn/refresh/add.json`（`rtype=url`）刷新对应渠道缓存，失败降级告警不阻断发布，完整兼容阿里云 OSS 与本地存储。
2. **`bug-001`：OSS 增量哈希文件级缓存（v2）、实时进度条与变更归因预览增强**（[docs/bug/bug-001.md](docs/bug/bug-001.md)）
   - `cook_index.json` 升级 v2 记录文件级 `[size, mtime_ns, sha1]` 并兼容 v1；`hash_diff` 阶段增加实时进度条与状态栏展示；预览与弹窗补充变更归因、伪变更过滤统计及「仅显示本次变更文件」筛选。

- **当前阶段**：**已完成实现、全量测试与冒烟验收，并合并推送至 `origin/master`（另一台主机可直接 `git pull` 实测）**
- **通俗说明文档**：[SIMPLE_DEVDOC.MD](SIMPLE_DEVDOC.MD)

---

## 二、本次合入涉及的文件范围

| 变更类型 | 文件路径 | 说明 |
| :--- | :--- | :--- |
| **修改** | `plugins/oss_publisher/core/dogecloud_store.py`、`plugins/oss_publisher/core/publisher.py`、`plugins/oss_publisher/cli.py`、`plugins/oss_publisher/worker.py` | 多吉云 CDN 自动刷新接口、发布流程衔接、参数校验与降级告警 |
| **修改** | `plugins/oss_publisher/packer/cook_index.py`、`plugins/oss_publisher/packer/stage_sync.py`、`plugins/oss_publisher/packer/pipeline.py` | 文件级增量哈希缓存 v2、`hash_diff` 进度回调、变更归因摘要与高波及告警 |
| **修改** | `plugins/oss_publisher/page.py` | 整合 `cdn_base_url` / CDN 刷新失败提示、哈希计算实时进度条、预览归因摘要与弹窗「仅显示本次变更文件」筛选 |
| **新增测试** | `tests/test_oss_dogecloud_cdn_refresh.py`、`tests/test_oss_incremental_hash.py` | 覆盖两项功能的离线单元测试与 UI 回归 |
| **文档同步** | `docs/bug/bug-001.md`、`docs/bug/PUBLISHER_DOGECLOUD_CDN_REFRESH_SPEC.md`、`docs/DEV_PLAN_OSS_DOGECLOUD_CDN_REFRESH.md`、`SIMPLE_DEVDOC.MD`、`OSS_DEV_HANDOFF.md` | 同步分析、规范与交接状态 |

> **备注**：本机仍保留暂缓合入的历史分支 `feat/oss-multiprocess-cook`（UE 5 多进程 Cook 并发配置），本次不合入 `master`。
