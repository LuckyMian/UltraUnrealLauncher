# 跨主机开发占用声明（OSS 发布管理插件）

> **致另一台开发主机 / 协作者**：
> 1. **默认多吉云、远端工程移除与远端瘦身**已完成验收并推送至 `origin/master`（`71a16cb`）。
> 2. 本主机当前正在新分支 **`fix/oss-bug-002-slimming`** 上进行 **`bug-002`**（项目瘦身扫描报错修复 & `release` 删除保护 `PakManifest.json` 与远端基线复用发布）开发。

---

## 一、当前开发中的任务

- **任务编号 / 名称**：`bug-002` — **「项目瘦身」扫描体积报错修复 & 删除 `release` 后 `PakManifest.json` 保护/备份与远端基线复用发布**
- **开发分支**：`fix/oss-bug-002-slimming`
- **当前阶段**：**开发中（已下发本机 Codex CLI 执行 T1 ~ T4）**
- **详细分析与任务拆分**：[docs/bug/bug-002.md](docs/bug/bug-002.md)
- **通俗说明文档**：[SIMPLE_DEVDOC.MD](SIMPLE_DEVDOC.MD)

---

## 二、预计修改与新增的文件范围

| 变更类型 | 文件路径 | 说明 |
| :--- | :--- | :--- |
| **修改** | `plugins/oss_publisher/slimming/tab_widget.py`、`models.py`、`operations.py`、`page.py` | 修复 `WorkerJob.start()` 传参错误与长耗时白名单；删除 `release` 默认保留并备份 `PakManifest.json`，还原缺失时自动恢复 |
| **修改** | `plugins/oss_publisher/packer/manifest.py`、`pipeline.py`、`core/options.py`、`core/scanner.py`、`core/publisher.py` | `PakManifest.json` 补充 `artifact_hashes`；本地缺旧基础包时经远端 `head` 核验复用远端对象元数据完成增量发布 |
| **修改/新增测试** | `tests/test_oss_slimming.py`、`tests/test_oss_manifest_preserve_and_remote_reuse.py` | 覆盖真实 `WorkerJob` 扫描、保留/备份/恢复 `PakManifest.json`、远端基线复用发布与缺包拦截 |
