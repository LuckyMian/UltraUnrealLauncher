# 开发计划：AutoPack（自动打包）计时、双时间进度条与耗时估算

> **状态**：已完成（第一期 P0 + P1）  
> **所属项目**：Ultra Unreal Launcher（Python 3.12 / PySide6 / `.conda`）  
> **所属模块**：`plugins/auto_pack/`（不改动 `plugins/oss_publisher/` 与 `plugins/vcs_manager/`，零跨插件硬导入）  
> **通俗说明**：同步更新于 [SIMPLE_DEVDOC.MD](../SIMPLE_DEVDOC.MD)

---

## 一、目标与范围

在 `plugins/auto_pack/` 中落地「自动打包计时与耗时估算」核心能力（第一期 P0 + P1）：

1. **分阶段精准计时**：补齐 `StepState` 的 `started_at`、`elapsed_seconds`、`sub_mode`、`planned_seconds` 与量化上下文 `metrics` 采集，打通 `FlowchartWidget` 单步耗时展示。
2. **双时间进度条与实时刷新**：在自动打包页面展示**计划时间**与**实际耗时**对比、预计剩余时间、当前阶段耗时及估算来源；通过 1 秒 `QTimer` 实时刷新；实际耗时超出计划时间时钳制在 99% 并切换琥珀橙超时态，明确显示超出时长。
3. **独立分阶段耗时日志（JSONL）**：每次非诊断打包结束后，以追加写入方式持久化至 `%LOCALAPPDATA%\UltraUnrealLauncher\auto_pack_timing.jsonl`，兼顾后续打包历史参考与外部数据分析，并在页面提供「导出耗时 CSV…」按钮。
4. **双模式耗时估算**：
   - **有历史数据**：按 `(preset_id / project_name, step_id, sub_mode)` 分桶，取最近 8 次成功样本，样本 ≥ 4 时剔除最高与最低极值后按时间衰减加权平均。
   - **无历史数据（首次打包）**：
     - **SVN 拉取**：区分无仓库全量拉取（默认基准）、保留 `.svn` 瘦身态还原（统计 `.svn/pristine` 大小按本地磁盘写速估算）、正常增量更新（按待更新文件数经验公式估算）；
     - **编译与构建**：按步骤与模式采用内置可配置默认基准（纯蓝图跳过=0s，`stage_with_cook` 合并全量 Cook 估算并置步骤 6 计划为 0s）；
     - **Cook 阶段**：通过 `os.scandir` 快速统计 `Content/` 与 `Plugins/*/Content/` 下 `.uasset`/`.umap` 数量换算预计耗时；空目录首次打包在步骤 3 完成后触发二次刷新；运行中消费 `WorkerJob` 的 `progress` 事件动态修正进度与 ETA。
5. **边界与动态修正**：诊断模式不写正式日志；失败/取消步骤不污染历史均值（同次任务已成功的前置步骤仍保留有效样本）；步骤被取消勾选或运行中动态判定 `SKIPPED` 时实时从总计划时间中扣减。

---

## 二、改动文件清单

| 文件 | 变更类型 | 说明 |
| :--- | :--- | :--- |
| `plugins/auto_pack/models.py` | 修改 | 扩展 `StepState` 字段（`sub_mode`、`planned_seconds`、`metrics`），保持向后兼容 |
| `plugins/auto_pack/timing_store.py` | 新增 | 独立 JSONL 耗时日志持久化、安全加载、分桶样本查询与 UTF-8-BOM CSV 导出 |
| `plugins/auto_pack/timing_estimator.py` | 新增 | 纯函数耗时估算引擎（历史截尾加权均值、资产数扫描、`.svn/pristine` 统计、首次估算、动态进度/超时计算） |
| `plugins/auto_pack/timing_progress_widget.py` | 新增 | 双时间进度条与计划/实际/剩余/超时摘要控件，内置「导出耗时 CSV…」入口 |
| `plugins/auto_pack/orchestrator.py` | 修改 | 补齐步骤计时与 `sub_mode`/`metrics` 埋点、转发 `WorkerJob` 的 `progress` 事件、步骤 3 完成后二次刷新计划、结束时落盘耗时日志 |
| `plugins/auto_pack/flowchart_widget.py` | 修改 | 步骤行支持展示计划/实际耗时（兼容原有 `set_node_status` 签名） |
| `plugins/auto_pack/page.py` | 修改 | 集成 `TimingProgressWidget`、1 秒 `QTimer` 实时刷新、详情区展示计划与实际耗时、兼容 `self.progress` 属性 |
| `tests/test_auto_pack_timing.py` | 新增 | 覆盖日志读写、CSV 导出、历史截尾加权算法、首次估算（SVN/编译/Cook）、动态跳过扣减、超时态计算及编排器/页面集成测试 |

---

## 三、验收标准

1. 运行 `test_auto_pack_timing.py` 及全部现有 `test_auto_pack*.py` 测试全部通过。
2. 严禁跨插件硬 `import`，缺失可选插件时安全降级不报错。
3. 实际耗时超过计划时间时不卡死 100%，清晰呈现超时态与超出时长；跳过步骤时计划总时间实时扣减。
4. 每次正式打包后 `auto_pack_timing.jsonl` 准确追加记录，导出 CSV 可被 Excel 正常打开。
