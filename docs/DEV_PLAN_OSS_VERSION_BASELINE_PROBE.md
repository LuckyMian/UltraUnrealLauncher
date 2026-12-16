# 打包默认版本号三级基准探测与首次打包提示开发规划

- **文档状态**：已完成实现与全量回归验证（2026-12-16）
- **创建日期**：2026-12-16
- **涉及插件**：
  - `plugins/oss_publisher/`（当前 `v1.10` → 计划 `v1.11`）
  - `plugins/auto_pack/`（当前 `v1.12` → 计划 `v1.13`）
- **跨插件耦合检查**：`auto_pack` 仅通过 `PluginContext.get_service("oss.publisher")` 调用 `oss_publisher` 暴露的新服务方法，不引入任何插件间顶层硬 `import`；`oss_publisher` 缺失或未提供该方法时优雅降级。

---

## 一、背景与需求目标

### 1.1 问题背景
当本地工程目录或 `Release` 目录在软件「项目瘦身」之外被手动清理时，`Release/PakManifest.json` 会丢失且无瘦身备份。现有打包逻辑仅从本地 `Release/PakManifest.json` 读取上一版本号（`previous_version`），导致即使本地对象存储（如 `R:\`）与云端 OSS 中已存在 `1.00` 版本，打包仍会重置默认版本号为 `1.00`，最终在发布阶段因 `ERR_VERSION_EXISTS`（版本号已发布）被拦截失败。

### 1.2 核心需求
修改打包时的默认基准版本号（`previous_version`）判断逻辑，在未手动指定版本号（`override` 为空）时，严格按以下三级顺序短路探测：

1. **第 1 级：本地对象存储（如 `R:\`）**
   - 优先查询预设配置的 `local_store_dir` / `local_store`（若为空则回退环境变量 `LOCAPACHPATH`）。
   - 读取该工程 `prefix` 下 `manifests/*.json` 与 `channels/<channel>/latest.json` 中的已有版本，取最大版本号；**命中则直接 `return`**，不再查询后两级。
2. **第 2 级：云端 OSS（多吉云 / 阿里云 OSS）**
   - 仅当第 1 级未命中时执行。
   - 查询云端该工程 `prefix` 下 `manifests/*.json`（及兜底 `channels/<channel>/latest.json`）中的已有版本，取最大版本号；**命中则直接 `return`**，不再查询第 3 级。
   - 若云端未配置或网络/凭证异常，记录详细原因到探测报告（不中断探测链），继续回退第 3 级。
3. **第 3 级：本地 `Release` 目录**
   - 仅当前两级均未命中时执行。
   - 读取 `release_dir/PakManifest.json` 的 `version` 字段；**命中则 `return`**。
4. **三级均未命中（首次打包处理）**
   - 判定为**第一次打包**（`previous_version = None`，将使用初始默认版本 `1.00`）。
   - **GUI 交互打包入口**（OSS 发布页 / 自动打包页）弹出提示框，明确告知三处检查结果并提示“判定为第一次打包（初始版本 1.00）”，用户点击「继续打包」后继续执行（同时提供「取消」按钮以便在盘符未挂载或配置写错时及时中止）。
   - **无人值守模式（`unattended`）/ 诊断模式 / CLI 无头执行**：不阻塞弹窗，写入明确日志后自动按首次打包（`1.00`）继续。

### 1.3 版本号递增衔接规则
- 探测得到的 `baseline_version` 作为 `previous_version` 传入 `compute_version(...)`：
  - 例如：本地 `Release` 已清空（`effective_strategy = full`），第 1 级从 `R:\` 命中 `1.00` → 本次全量重打自动进位为 **`2.00`**，不再撞号。
  - 例如：本地 `Release` 为 `1.00`，但 `R:\` 已有其他主机发布的 `1.02` → 本次 `patch` 有变更时自动进位为 **`1.03`**。
  - 若本次无任何资产变更（`no_changes = True`），仍保持不变，不空升版本号。
  - 若用户在输入框或参数中显式填写了版本号（`override` 非空），优先使用显式版本号，跳过默认探测与首次打包弹窗。

---

## 二、任务层级拆分与编号

### `A1` 核心三级版本号基准探测实现（`oss_publisher` 底层）
- **`A1-1`**：在 `plugins/oss_publisher/packer/versioning.py` 新增数据结构 `VersionProbeStep`、`BaselineVersionResult` 及版本号提取辅助函数：
  - 支持从 `manifests/*.json`（自动排除 `*.meta.json`）与 `channels/<channel>/latest.json` 汇总候选版本，基于 `parse_version()` 按 `Decimal` 数值选取最大版本号（避免字符串比较导致 `1.9 > 1.10`）。
  - 本地存储采用只读扫描（先判断目录存在，绝不调用 `mkdir` 建目录或写入只读共享盘 `R:\`）。
- **`A1-2`**：实现核心短路探测函数 `resolve_baseline_version(...)`：
  - 严格执行 `本地存储 (local_store / LOCAPACHPATH) → 云端 OSS → 本地 Release/PakManifest.json` 三级短路顺序。
  - 每一级均记录 `source`、`location`、`checked`、`found`、`version`、`detail`、`error`，便于日志输出与首次打包弹窗展示。
  - 支持依赖注入（如测试传入 `local_store_client` / `cloud_store_client`），保证零真实网络依赖即可完成单元测试。

### `A2` 打包流水线、Worker 与服务层接入（`oss_publisher`）
- **`A2-1`**：更新 `plugins/oss_publisher/packer/pipeline.py`：
  - `PackRequest` 新增可选字段 `baseline_version: str | None = None`、`baseline_version_source: str | None = None`（完全向后兼容既有调用方）。
  - `PackResult` 新增 `previous_version_source: str | None = None`。
  - `run_pack_pipeline()` 在计算 `version` 时，优先采用 `request.baseline_version`（非空时）作为 `previous_version`，否则回退本地 `previous.version`，并在 `plan.no_changes` 场景下保持原有无变更不递增逻辑。
- **`A2-2`**：更新 `plugins/oss_publisher/worker.py`：
  - 新增独立轻量操作 `resolve_baseline_version` 供外部查询。
  - 在 `execute()` 处理 `pack` / `pack_dry_run` / `pack_and_publish` 时，若未显式传入 `version` 且未标记 `baseline_probe_done=True`，自动执行 `resolve_baseline_version()` 作为兜底，将命中的基准版本号与来源写入 `PackRequest` 并通过日志事件输出命中来源（或首次打包提示）。
- **`A2-3`**：更新 `plugins/oss_publisher/service.py`：
  - `OssPublisherService` 新增公开服务方法 `resolve_baseline_version(preset, *, credentials=None, overrides=None) -> dict`，供 `auto_pack` 等插件通过 `PluginContext.get_service("oss.publisher")` 松耦合调用。
  - 在 `inspect_preset_summary()` 中优先做纯本地（微秒级、不查云端）的本地存储版本号读取，再回退本地 `PakManifest.json`，避免主线程卡顿同时展示更准确的当前版本。

### `A3` OSS 发布管理页面 UI 与弹窗接入（`plugins/oss_publisher/page.py`）
- **`A3-1`**：更新 `run_operation()` 中 `pack_dry_run`、`pack`、`pack_and_publish` 启动前流程：
  - 当版本号输入框留空（默认自动计算）时，构造包含本地存储目录（即便未勾选本地发布，只要填了目录或有 `LOCAPACHPATH` 也纳入第 1 级探测）、云端配置/凭证与本地 Release 目录的探测参数，执行三级基准版本探测。
  - 若第 1 / 2 / 3 级命中，将 `baseline_version`、`baseline_version_source`、`baseline_probe_done=True` 透传给 worker（避免重复请求云端），并直接启动打包。
  - 若三条均未命中（`is_first_pack=True`），弹出 `QMessageBox`「首次打包提示」，清晰展示三处探测明细，用户点击「继续打包」后继续执行，点击「取消」则中止启动。
- **`A3-2`**：更新 `refresh_version_preview()`：
  - 仅在本地层面优先读取本地存储（如 `R:\`）最大版本，未命中再读取本地 `Release/PakManifest.json`（不触发同步网络请求，保持 `v1.5` 启动流畅性），在预览标签中注明来源（如 `当前版本: 1.00（本地存储） → 预计版本: 1.01`）。

### `A4` 自动打包插件松耦合接入与首次打包弹窗（`plugins/auto_pack/`）
- **`A4-1`**：更新 `plugins/auto_pack/orchestrator.py`（零跨插件硬导入）：
  - 在步骤 7（打包预览）或步骤 8（执行打包，当步骤 7 跳过时）开始前（此时步骤 3 项目同步 / `slim_restore` 已执行完毕），通过 `oss.publisher` 服务的 `resolve_baseline_version` 执行一次三级基准探测，并缓存结果到 `PipelineContext`，透传给后续 `pack_dry_run` 与 `pack` 调用（避免一次流水线重复查询云端）。
  - 在流水线日志中输出命中的来源及版本号。
  - 当三条均未命中（`is_first_pack=True`）时：
    - `diagnostic=True` 或 `unattended=True` 或无 UI 确认回调：记录日志并自动继续（不阻塞无人值守任务）。
    - 交互式 GUI 模式：通过线程安全机制（主线程信号/同步等待事件）通知 `AutoPackPage` 弹出「首次打包提示」弹窗；用户点「继续打包」后继续，点「取消」则按取消/暂停结束。
- **`A4-2`**：更新 `plugins/auto_pack/page.py`：
  - 连接编排器的首次打包确认请求信号，在主线程弹出与 OSS 页面风格一致的「首次打包提示」对话框并回传确认结果。

### `A5` 单元测试与回归验证
- **`A5-1`**：新增 `tests/test_oss_version_baseline_probe.py`，覆盖以下核心用例：
  1. 第 1 级本地存储命中时直接短路返回（验证云端存储完全不被调用，且优先于本地 Release 版本，如本地 `1.00`、本地存储 `1.02` → 命中 `1.02`）。
  2. 多版本清单排序正确性（如 `1.00`、`1.09`、`1.10`、`2.00` 正确选取 `2.00`；含 `skip_latest` 预发更高版本时仍取最大版本）。
  3. 第 1 级未命中、第 2 级云端 OSS 命中时直接短路返回（验证不回退第 3 级）。
  4. 第 1 级未命中、第 2 级云端异常/未命中时，正常回退第 3 级本地 `Release/PakManifest.json` 并返回其版本。
  5. 三条均未命中时返回 `is_first_pack=True`、`version=None`，并包含 3 步完整排查明细。
  6. 端到端打包测试：模拟清空本地 `Release` 目录但本地存储已有 `1.00`，执行 `run_pack_pipeline` / `worker.execute('pack')` 后自动产出 **`2.00`** 而非 `1.00`。
  7. GUI 弹窗与自动打包编排器测试：验证三级均未命中时触发首次打包确认回调、用户确认后继续产出 `1.00`、取消则中止，以及 `unattended=True` 下不弹窗直接继续。
- **`A5-2`**：运行全量相关回归测试（`tests/test_oss_*.py`、`tests/test_auto_pack_*.py`、`tests/test_plugin_versions.py`、插件加载集成测试），确保全部通过。

### `A6` 版本号升级、README 更新与跨主机交接释放
- **`A6-1`**：按小/常规修改（`+0.1`）更新涉及插件版本及文档：
  - `plugins/oss_publisher/__init__.py` 与 `plugins/oss_publisher/README.md`：`1.10` → `1.11`；
  - `plugins/auto_pack/__init__.py` 与 `plugins/auto_pack/README.md`：`1.12` → `1.13`。
- **`A6-2`**：更新 `OSS_DEV_HANDOFF.md` 记录本次改动与验证结果并释放占用，提交并推送远端。

---

## 三、待确认细节（供审阅）

1. **第 1 级本地存储路径来源**：优先使用当前预设的「本地存储目录」（你这边各预设均已配置为 `R:\`），为空时回退环境变量 `LOCAPACHPATH`；即使取消勾选“发布到本地存储”，只要配置了目录仍可用于第 1 级版本查重。
2. **第 1/2 级版本号选取口径**：同时参考 `manifests/*.json` 与 `channels/<channel>/latest.json` 取最大版本（防止曾经勾过“跳过 latest”预发版本导致撞号）。
3. **三条均未命中时的弹窗行为**：弹窗明确提示「判定为第一次打包（初始版本 1.00）」并列出 3 处检查状态，默认按钮为「继续打包」，附带「取消」按钮（以防 R 盘未挂载时误判首次打包）；无人值守模式不弹窗、仅写日志并继续。

请确认以上规划是否符合你的预期；确认后我将严格按 `A1` → `A6` 顺序开始编码实施。
