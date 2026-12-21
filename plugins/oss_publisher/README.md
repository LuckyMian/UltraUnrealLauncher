# OSS 发布管理（`oss_publisher`）

- **插件 ID**：`oss.publisher`
- **当前版本**：`1.13`
- **最近更新**：`2026-12-16`

## 功能简介

提供 Unreal Engine 工程的一体化本地构建、分包打包、版本差异预览、云端发布与项目空间瘦身能力，支持阿里云 OSS 与多吉云（DogeCloud）存储及 CDN 刷新，并通过 `PluginContext` 注册 `oss.publisher` 服务供「自动打包（AutoPack）」等插件编排调用。

## 更新日志

### v1.13（2026-12-21）

- 补齐远程维护对话框退出清理，确保未启动任务也能安全退出。

### v1.12（2026-12-16）

- **修复关闭启动器或取消任务后后台 `svn.exe`、Cook / Stage / Build / UnrealPak 子进程树残留问题**：
  - `page.py`：`WorkerJob` 接入 `launcher/process_utils.py` 的 Windows Job Object（`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`）与整棵进程树清理；`cancel()` / `shutdown()` 超时强杀改为连根终止整棵进程树（不再仅杀 `worker.py` 放生子进程），新增线程安全的 `request_cancel_external()` 供自动打包编排器跨线程安全触发清理；同时加固 `_engine_process` 关闭清理。
  - `packer/cooker.py`：新增非阻塞后台读线程执行器 `_run_streaming_process()`，替换 `run_cook`、`run_stage`、`run_build_editor` 中主线程阻塞 `readline()`，解决 UE 静默编译 Shader 期间无法响应取消的问题，并绑定 Job Object 确保取消或退出时瞬间清理 `RunUAT.bat → AutomationTool → UnrealEditor-Cmd → ShaderCompileWorker` 整棵进程树。
  - `packer/unrealpak.py` 与 `slimming/vcs_backend.py`：统一接入 `ProcessTreeJob` 与 `terminate_process_tree()`。
- **修复不完整 `.svn` 工作副本离线 `revert` 假成功问题**：
  - `slimming/vcs_backend.py` / `slimming/operations.py`：新增本地 `incomplete` 工作副本探测与 `resume_incomplete_checkout()`；当本地 `.svn` 为上次 `checkout` 中断遗留的 `incomplete` 状态时，自动转为 `cleanup + svn update` 断点续拉补全并在结束后复检完整性，正常完整 `.svn` 仍严格保持离线 `svn revert -R` 行为。

### v1.11（2026-12-16）

- **新增打包默认版本号三级基准探测与首次打包弹窗提示**：
  - `packer/versioning.py`：新增 `resolve_baseline_version()`、`pick_latest_version()`、`VersionProbeStep` 与 `BaselineVersionResult`，按 **本地对象存储（如 `R:\` / `LOCAPACHPATH`）→ 云端 OSS → 本地 `Release/PakManifest.json`** 三级顺序短路探测已有最高基准版本号（同时兼顾 `manifests/*.json` 与 `channels/<channel>/latest.json`，本地采用纯只读扫描不创建目录）。
  - `packer/pipeline.py` / `worker.py` / `service.py`：`PackRequest` 支持接收 `baseline_version` 与 `baseline_version_source`，彻底清空本地 `Release` 目录后重打可基于本地/云端已发布版本自动进位（如 `1.00 → 2.00`）而不再回退 `1.00` 撞号；`worker.py` 兜底探测并输出命中来源日志；`OssPublisherService` 新增 `resolve_baseline_version()` 供外部插件松耦合调用，并优化 `inspect_preset_summary()` 优先读取本地存储版本。
  - `page.py`：打包预览/本地打包/打包并发布前若三级均未检测到历史版本，弹出「首次打包提示」列出三处排查明细并由用户确认继续；版本预览标签同步优先展示本地存储基准版本（纯本地毫秒级读取，不阻塞网络）。

### v1.10（2026-12-12）

- **新增「冷 DDC 检测 + 自动热复 Cook（锁定确定性基线）」**：
  - `packer/cooker.py`：新增 `CookDdcStats` 解析 UE `LogCookStats` 中的 `StaticMesh` / `Shader` / `MaterialShader` / `GlobalShader` 现场构建数与 `TotalPuts` / `TotalGetHitPct`；在 `run_stage`（含 Cook）与 `run_cook`（全量 Cook 及增量回退全量 Cook）首次完成后若检测到冷 DDC，自动跳过 C++ 编译（Stage 使用 `-skipbuild`）补跑一次热 DDC 复 Cook，并将结果字段（`cold_ddc_detected`、`warm_recook_performed`、`warm_recook_duration_sec`、`cold_ddc_reason`、`ddc_stats`）与分隔日志完整保留，避免首次 `1.0.0` 冷 DDC 产物与后续热 DDC 产物因 UE 5.x 序列化差异触发海量分包假变更。
  - `config_store.py` / `service.py` / `worker.py` / `cli.py` / `page.py`：新增可持久化配置项 `recook_after_cold_ddc`（默认开启），同步接入预设、参考预设弹窗、CLI（`--recook-after-cold-ddc` / `--no-recook-after-cold-ddc`）、服务参数透传（自动打包同步受益）以及「本地打包」页面勾选框与完成摘要提示。

### v1.9（2026-12-12）

- 新增「本地版本补传到云端」：填写原本地存储目录、工程 Prefix 和对应渠道，勾选云端存储，选择已在本地发布的版本并确认目标。无需 Release 目录或重新打包。
- 复用云端已有对象，校验待上传文件后提交原清单。沿用覆盖和跳过 latest 设置，补传旧版本时可跳过入口更新，避免切换线上版本。

### v1.8（2026-12-12）

- 自动打包步骤 11 可仅记录 SVN 还原信息，不扫描本地改动。手动瘦身仍检查未提交改动。

### v1.7（2026-12-12）
- **新增独立参考预设（默认模板）与「从参考预设新建…」**：
  - `config_store.py`：在 `oss_publisher.json` 顶层新增独立 `reference_preset` 字段（不混入普通预设列表），出厂默认 `UE 工程根目录` 为 `F:\UnrealProject\*`，**本地存储**与**云端存储**默认均开启；新增 `extract_project_name_from_svn_url()` 与 `materialize_preset_from_reference()`，自动提取 SVN 末级目录名并替换 `*` 占位符，自动推导 `Release` 目录、预设名称、工程名、Prefix，并在本地存储开启且未填目录时自动读取环境变量 `LOCAPACHPATH`。
  - `service.py`：`OssPublisherService` 新增 `get_reference_preset()`、`save_reference_preset()`、`preview_preset_from_reference()`、`create_preset_from_reference()`。
  - `page.py`：顶部预设栏新增「从参考预设新建…」与「参考预设设置…」，支持实时预览推导结果并直接保存选中新预设（方案 A），以及可视化编辑/从当前页面导入/恢复出厂默认参考预设。

### v1.6（2026-12-08）
- **构建与烘焙日志迁移至 UUL 日志目录，不再污染 UE 工程仓库**：
  - `worker.py`：`EventWriter` 记录当前任务日志目录（`log_dir`），并新增 `_resolve_operation_log_file()`；当调用方未显式传入 `params['log_file']` 时，`build_editor`、`cook`、`stage` 自动将 `build_editor.log`、`cook.log`、`stage.log` 写入当前 UUL 任务日志目录（`<UUL>/logs/oss_publisher/<task_id>/`，与 `worker.log` 同目录，点击“打开日志目录”即可直接查看）。
  - `packer/cooker.py`：新增 `default_operation_log_path()`，CLI 或直接调用未指定 `log_file` 时默认落盘至 `<UUL>/logs/oss_publisher/standalone/<工程名>/`（支持 `UUL_OSS_LOG_DIR` 环境变量覆写），彻底避免在 UE 工程根目录生成未忽略的 `.log` 文件导致 SVN/Git 反复提交。

### v1.5（2026-12-08）
- **修复启动及切换预设时的主线程长时间卡顿（5–8 秒 → < 1 秒）**：
  - `service.py`：新增轻量预设摘要接口 `inspect_preset_summary()` 与快速顶层版本号读取 `_read_manifest_version_fast()`，供「自动打包」等插件在 UI 主线程查询工程摘要时无需扫描 `Saved/Cooked`、`Source/`、`Plugins/` 或完整解析数 MB 的 `PakManifest.json`；
  - `service.py`：重构 `_inspect_cooked_shader_mismatch()` 为基于 `os.scandir` 的两阶段浅层优先扫描 + 早退策略（跳过 `Metadata/`，命中已勾选着色器格式即返回），在近 5 万文件工程上耗时由 3.3s+ 降至 < 1ms；
  - `page.py`：在 `_reset_preset_fields()`、`_select_preset()`、`import_preset()` 批量赋值期间引入 `_loading_preset` 防重入保护，并让 `refresh_version_preview()` 复用已读版本号或轻量提取，消除启动初始化期间同一 `PakManifest.json` 被重复完整解析 10+ 次的问题，插件页面初始化提速 4–6 倍。

### v1.4（2026-12-07）
- **修复 IoStore 模式 `COMPACT`/`PATCH` 产出无 `.utoc` 纯 `.pak` 导致 UE 5.7 启动报 `Failed to open descriptor file`（`BUG-009`）**：
  - `packer/planner.py`：新增 `_attach_companions_to_containers()` 与 `_pick_smallest_container_unit()`，在 `mode == "io"` 且启用 IoStore 时禁止生成缺少 `.utoc` 的纯伴生 `.pak`；`_full()` 与 `_compact()` 将非资产伴生文件均衡挂入带 `.utoc/.ucas` 的容器分包，`_compact()` 额外支持自动吸收并修复历史清单中已残留的无 `.utoc` 裸 `.pak`；`_patch()` 在仅修改非资产文件时自动附带最小容器资产单元作为锚点，确保生成完整 `.pak/.utoc/.ucas` 三件套并兼容 UE 5.7 `bMountFailOnMissingUtoc = true` 挂载规则。
  - `packer/guards.py` & `packer/pipeline.py`：新增 `check_io_container_integrity()` 打包门禁（错误码 `ERR_IO_MISSING_UTOC`），在规划与提交阶段拦截 IoStore 模式下任何缺少 `.utoc` 的 `.pak` 分包产物。

### v1.3（2026-12-07）
- **上调 `Saved/Cooked` 容量告警阈值至 100 GiB**：`packer/cooker.py` 中的 `DEFAULT_COOKED_BLOAT_WARN_BYTES` 由 `50 GiB` 调整为 `100 GiB`，减少大型虚幻工程打包时的频繁容量告警。
- **修复大工程哈希校验超时并提速（`BUG-008`）**：
  - `page.py` 的 `WorkerJob` 将 `pack_dry_run`、`dry_run`、`scan`、`diff`、`verify` 纳入长任务超时白名单，并在收到后台 `progress` / `log` / `phase` 活跃事件时自动续期超时计时器，避免仍在正常推进的大工程任务被误杀；
  - `packer/stage_sync.py` 的 `collect_source_files()` 引入 `ThreadPoolExecutor` 多线程并发计算 SHA-1（默认按 CPU 核数自动选 1–8 线程，线程安全上报进度且支持即时取消），显著缩短 8 万+ 文件工程的哈希校验耗时。

### v1.2（2026-12-07）
- **支持 `pack_dry_run` 操作**：`worker.execute()` 正式识别 `operation == "pack_dry_run"` 并自动归一化为 `pack` 预览模式（`dry_run=True`），修复自动打包预览步骤报 `ERR_INVALID_ARGS`。
- **兼容真实工程名与自定义工程名打包**：`packer/pipeline.py` 新增 `_resolve_ue_project_name()`，本地 Stage 路径映射、插件一致性校验与 `Release/<工程名>/Content/Paks` 输出优先使用磁盘 `.uproject` 或 UFS 清单中的真实 UE 工程名，避免预设自定义名称导致 `ERR_MISSING_SOURCE_FILES`（同时保留自定义名称用于发布元数据与远端/本地存储前缀）。
- **修复着色器残留误触发反复全量 Cook**：`service.py` 的 `_inspect_cooked_shader_mismatch()` 跳过 `Metadata/` 目录，且仅在缺少已勾选着色器格式时才判定不匹配；当已勾选格式齐全但额外存在未选着色器（如工程配置同时启用 DX11 SM5）时不再强制全量 Cook。

### v1.1（2026-12-06）
- **本地存储 + 云端存储双选并行模式**：「存储与凭证」页签拆分为独立的「本地存储（FSStore）」与「云端存储（多吉云 / 阿里云 OSS）」两个勾选项，支持单选或同时勾选并行提交与核验；勾选本地存储但未填写目录时立即报错拦截；向后兼容旧预设格式，且取消勾选时保留已填本地目录不丢失。
- **服务层支持快速初始化预设**：`OssPublisherService` 新增 `get_default_local_store_dir()`（自动读取环境变量 `LOCAPACHPATH`，Windows 支持回退查注册表）与 `create_quick_preset()`，供 AutoPack 松耦合创建标准预设并实时同步刷新页面。

### v1.0（2026-12-06）
- 确立插件 `1.0` 版本基线，汇总当前核心能力：
  - **本地构建与 Cook**：支持 Editor 目标编译与 MSVC 工具链选择、Build+Stage 无头构建、SM5/SM6 着色器格式勾选、全量 Cook 前清理与 Stage 后孤立 Cooked 清理（保护 `ShaderAssetInfo` 与增量元数据）、Cook 后自动刷新 UFS 清单与大小写同步。
  - **分包打包与增量预览**：支持 UnrealPak / IoStore 分包（`FULL` / `COMPACT` / `PATCH` 策略）、文件级增量哈希缓存与实时进度条、变更归因与差异对比弹窗，以及 `PATCH` 模式下本地缺失基础分包自动补打（发布时复用远端不重复上传）。
  - **云端发布与远端管理**：默认支持多吉云（兼容阿里云 OSS）、发布后自动刷新多吉云 `latest.json` CDN 缓存、多吉云批量删除 `Content-MD5` 兼容处理、远端工程移除与远端瘦身（仅保留最新版本）。
  - **项目瘦身与配置管理**：支持多预设管理与导入导出、「本地打包」第 1 行 SVN 仓库地址配置、按目录统计与清理（保护并备份 `PakManifest.json`）、SVN 离线 `revert` / 远端 `checkout` 还原，以及联动「版本控制」统一项目检查。
