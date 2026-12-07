# 开发计划：调整 OSS 发布管理 `Saved/Cooked` 容量告警阈值（50 GiB → 100 GiB）

## 1. 背景与目标

在另一台主机执行打包时，`Saved/Cooked` 体积告警默认阈值为 `50 GiB`，对于大型虚幻引擎工程容易频繁触发膨胀提醒。本次改动将默认告警阈值从 `50 GiB` 调整为 `100 GiB`，减少大工程打包时的误告警。

## 2. 现状定位与耦合检查

- **目标文件**：`plugins/oss_publisher/packer/cooker.py`
  - 第 24 行：`DEFAULT_COOKED_BLOAT_WARN_BYTES = 50 * 1024**3`
  - 第 379 行：`inspect_cooked_dir(..., warn_bytes: int = DEFAULT_COOKED_BLOAT_WARN_BYTES)`
  - 第 426–429 行：当 `total_bytes >= warn_bytes` 时输出告警：`Saved/Cooked 总体积已达 ...（阈值 ...），建议执行全量 Cook 或清理 Cooked 缓存`
- **跨插件耦合检查**：该常量属于 `oss_publisher` 内部打包器模块，仅在 `plugins/oss_publisher/packer/cooker.py` 定义和导出，不涉及跨插件硬导入、服务接口变更或 UI 表格列宽改动。

## 3. 计划改动范围

1. **跨主机占用声明（改代码前）**：
   - 更新 `OSS_DEV_HANDOFF.md`，声明正在修改 `plugins/oss_publisher/packer/cooker.py`，并先提交推送至远端。
2. **代码与测试修改**：
   - `plugins/oss_publisher/packer/cooker.py`：将 `DEFAULT_COOKED_BLOAT_WARN_BYTES` 由 `50 * 1024**3` 调整为 `100 * 1024**3`。
   - `tests/test_oss_cooked_cleanup.py`：补充默认阈值校验测试，确认 `DEFAULT_COOKED_BLOAT_WARN_BYTES == 100 * 1024**3` 且小于 100 GiB 不触发告警、达到阈值正常告警。
3. **版本与文档更新（推送前）**：
   - `plugins/oss_publisher/__init__.py`：`PluginInfo.version` 从 `1.2` 升级为 `1.3`（常规小修改 `+0.1`）。
   - `plugins/oss_publisher/README.md`：顶部补充 `v1.3` 更新日志。
   - `README.md`：同步插件总览表中的 `oss_publisher` 版本号。
   - `OSS_DEV_HANDOFF.md` 与 `SIMPLE_DEVDOC.MD`：更新为已完成并释放跨主机占用。

## 4. 验证方案

- 使用项目 `.conda` 环境运行：
  - `tests/test_oss_cooked_cleanup.py`
  - `tests/test_plugin_versions.py`
  - `powershell -NoProfile -ExecutionPolicy Bypass -File .\run.ps1 -SmokeTest`
