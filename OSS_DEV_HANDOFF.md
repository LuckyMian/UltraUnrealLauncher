# 跨主机开发占用声明（OSS 发布管理插件）

> 2026-12-21 已完成，占用已释放：AutoPack v1.15 打包诊断、无人值守 SVN 瞬断重试与资源采样；OSS v1.13 远程维护弹窗退出清理；VCS v1.4 状态查询诊断字段。其他主机请同步安装 requirements.txt。专项 55+19 项通过；工程右键菜单启用断言在原基线同样失败。

> 2026-12-16 已完成，占用已释放：OSS v1.12、AutoPack v1.14 & VCS v1.3 实现「SVN 同步未完成误放行及后台子进程树（SVN / Cook）残留修复」（[docs/DEV_PLAN_SVN_SYNC_AND_PROCESS_TREE_CLEANUP.md](docs/DEV_PLAN_SVN_SYNC_AND_PROCESS_TREE_CLEANUP.md)），新增 `launcher/process_utils.py`（Windows Job Object `KILL_ON_JOB_CLOSE` + `terminate_process_tree` + `ActiveSubprocessRegistry`），覆盖 `oss_publisher`（`page.py`、`packer/cooker.py` 非阻塞流式取消、`packer/unrealpak.py`、`slimming/vcs_backend.py`、`slimming/operations.py`）、`auto_pack`（`decision.py`、`orchestrator.py` 步骤 3 门禁与活跃 Worker 跨线程取消清理）及 `vcs_manager`（`svn_client.py` `incomplete` 识别、`runner.py`、`__init__.py` 可取消进程树与空闲超时）；新增 3 个专项测试套件（13/13）并通过全量 34 个测试文件共 228/228 回归测试（含插件版本一致性与加载测试）。

> 2026-12-16 已完成，占用已释放：OSS v1.11 & AutoPack v1.13 实现「打包默认版本号三级基准探测（本地存储 → 云端 OSS → 本地 Release）与首次打包弹窗提示」（[docs/DEV_PLAN_OSS_VERSION_BASELINE_PROBE.md](docs/DEV_PLAN_OSS_VERSION_BASELINE_PROBE.md)），覆盖 `packer/versioning.py`、`packer/pipeline.py`、`worker.py`、`service.py`、`page.py` 及 `auto_pack/models.py`、`orchestrator.py`、`page.py`；新增 `tests/test_oss_version_baseline_probe.py`（10/10）并通过全量 OSS（129/129）、AutoPack 与插件版本一致性回归测试。

> 2026-12-12 已完成，占用已释放：OSS v1.10 新增「冷 DDC 检测 + 自动热复 Cook（锁定确定性基线）」，覆盖 `run_stage` / `run_cook`、预设与参考预设、CLI、Service、Worker 与 UI 勾选框（默认开启），避免首次 `1.0.0` 冷 DDC 产物与后续热 DDC 产物因 UE 5.x 序列化差异触发海量分包假变更；新增 `tests/test_oss_warm_ddc_recook.py` 并通过全量 OSS、AutoPack 及插件版本一致性回归测试。

> 2026-12-12 已完成，占用已释放：OSS v1.9 支持本地存储历史版本补传云端，沿用覆盖和入口更新设置。插件加载、双存储与清单复用等 18 项测试通过，云端使用临时存储模拟。

> 2026-12-12 已完成，占用已释放：自动打包 v1.10 步骤 11 跳过 SVN 状态扫描，OSS v1.8 保留还原元数据校验与手动瘦身检查。自动打包和瘦身测试共 62 项通过。

> **上次交接记录**：
> 本主机已完成 **OSS 独立参考预设与「从参考预设新建」（`v1.7`）**，`oss_publisher` 已升级至 `v1.7` 并同步更新 `README.md`，新增 `tests/test_oss_reference_preset.py` 及相关回归测试（22/22）全部通过，当前跨主机占用已释放。

---

## 一、已完成功能与修复

- **OSS 独立参考预设与「从参考预设新建」（`v1.7`）**（[docs/DEV_PLAN_OSS_REFERENCE_PRESET.md](docs/DEV_PLAN_OSS_REFERENCE_PRESET.md)）：
  - `plugins/oss_publisher/config_store.py`：在 `oss_publisher.json` 顶层新增独立 `reference_preset` 字段（不混入 `presets`），出厂默认 `UE 工程根目录` 为 `F:\UnrealProject\*`，本地存储与云端存储默认均开启；新增 `extract_project_name_from_svn_url()` 与 `materialize_preset_from_reference()`，自动提取 SVN 末级目录名、替换 `*`、推导 `Release` 目录、预设名/工程名/Prefix，并在开启本地存储且目录为空时读取 `LOCAPACHPATH`；
  - `plugins/oss_publisher/service.py`：`OssPublisherService` 新增 `get_reference_preset()`、`save_reference_preset()`、`preview_preset_from_reference()`、`create_preset_from_reference()`；
  - `plugins/oss_publisher/page.py`：顶部预设栏新增「从参考预设新建…」与「参考预设设置…」，支持实时预览并直接保存选中新预设（方案 A），以及可视化编辑/从当前页面导入/恢复出厂默认；
  - 新增 `tests/test_oss_reference_preset.py`，22 项 OSS 与插件版本测试全部通过。

- **构建与烘焙日志迁移至 UUL 目录 & SVN 忽略脚本白名单目录清理修复（`v1.6`）**：
  - `plugins/oss_publisher/worker.py`：`EventWriter` 记录当前任务日志目录（`log_dir`），新增 `_resolve_operation_log_file()`，未显式传入 `params['log_file']` 时自动将 `build_editor.log`、`cook.log`、`stage.log` 落盘到当前 UUL 任务日志目录（`<UUL>/logs/oss_publisher/<task_id>/`，与 `worker.log` 同目录）；
  - `plugins/oss_publisher/packer/cooker.py`：新增 `default_operation_log_path()`，CLI/直接调用默认落盘至 `<UUL>/logs/oss_publisher/standalone/<工程名>/`（支持 `UUL_OSS_LOG_DIR` 覆写），不再写入 UE 工程根目录；
  - `ue_svn_ignore_v1.1.bat`（GBK 编码）：根目录 `svn:ignore` 与清理列表补充 `build_editor.log`、`cook.log`、`stage.log`；新增 `:PROT_DIR_ADD` / `:COLLECT_PROT_DIR`，对因白名单受保护的排除目录（如 `Plugins\UnrealPackTimeVerification\Binaries`、`Release`）继续扫描直接子项，移出非白名单且已版本化的兄弟目录/文件（如 `Win64\`），同时完整保留白名单文件；
  - 新增 `tests/test_oss_operation_logs.py` 并扩展 `tests/test_vcs_manager.py`，全量相关测试与插件版本一致性测试全部通过。

- **UUL 启动与预设切换主线程卡顿性能优化（`v1.5`）**：
  - `plugins/oss_publisher/service.py`：新增 `inspect_preset_summary()` 轻量预设摘要接口与 `_read_manifest_version_fast()` 顶层版本号快速提取；重构 `_inspect_cooked_shader_mismatch()` 为 `os.scandir` 两阶段浅层优先扫描 + 早退，49,355 文件工程耗时从 `3.34s` 降至 `< 1ms`；
  - `plugins/oss_publisher/page.py`：`_reset_preset_fields()` / `_select_preset()` / `import_preset()` 批量赋值期间加入 `_loading_preset` 保护，`refresh_version_preview()` 复用已读版本号或走快速提取，消除启动时重复解析 `PakManifest.json` 10+ 次的问题（页面初始化 `0.69s → 0.15s`）；
  - 新增 `tests/test_oss_startup_performance.py`，全量 OSS 单测、插件版本一致性测试与 GUI 冒烟测试全部通过。

- **`BUG-009`：IoStore 模式 `COMPACT`/`PATCH` 缺 `.utoc` 裸 `.pak` 修复与门禁加固（`v1.4`）**（[docs/bug/bug-009.md](docs/bug/bug-009.md)）：
  - `plugins/oss_publisher/packer/planner.py`：新增 `_attach_companions_to_containers()` 与 `_pick_smallest_container_unit()`，保证 `mode == "io"` 启用 IoStore 时所有非资产伴生文件均挂入带 `.utoc/.ucas` 的容器分包；`_compact()` 重建大包拆分与新增文件分配绝不拆出无 `.utoc` 裸 `.pak`，且可自动自愈历史受损清单中残留的无 `.utoc` 分包；`_patch()` 在仅变更非资产文件时自动附带最小容器资产作为锚点以产出完整 `.pak/.utoc/.ucas` 三件套；
  - `plugins/oss_publisher/packer/guards.py` & `plugins/oss_publisher/packer/pipeline.py`：新增 `check_io_container_integrity()`（`ERR_IO_MISSING_UTOC`）并在规划及提交门禁阶段拦截缺 `.utoc` 的 IoStore 分包；
  - 新增 `tests/test_oss_io_missing_utoc.py`，101/101 OSS 单测、插件版本一致性测试与 GUI 冒烟测试全部通过。

- **Cook 容量告警阈值上调至 100 GiB 与 `BUG-008` 大工程哈希校验超时修复及多线程并发加速（`v1.3`）**（[docs/DEV_PLAN_OSS_COOKED_WARN_THRESHOLD.md](docs/DEV_PLAN_OSS_COOKED_WARN_THRESHOLD.md)、[docs/bug/bug-008.md](docs/bug/bug-008.md)）：
  - `plugins/oss_publisher/packer/cooker.py`：`DEFAULT_COOKED_BLOAT_WARN_BYTES` 由 `50 * 1024**3`（50 GiB）调整为 `100 * 1024**3`（100 GiB）；
  - `plugins/oss_publisher/page.py`：`WorkerJob` 将 `pack_dry_run`、`dry_run`、`scan`、`diff`、`verify` 纳入长任务超时白名单，并在收到后台 `progress` / `log` / `phase` 活跃事件时自动续期超时计时器；
  - `plugins/oss_publisher/packer/stage_sync.py`：`collect_source_files()` 引入 `ThreadPoolExecutor` 多线程并发 SHA-1 哈希（1–8 线程，线程安全上报进度且支持即时取消）；
  - 新增 `tests/test_oss_hash_timeout_and_parallel.py` 并更新 `tests/test_oss_cooked_cleanup.py`，94/94 OSS 单测、插件版本测试与 GUI 冒烟测试全部通过。

- **自动打包 `pack_dry_run` 报错与自定义工程名 Stage 路径映射报错修复**（[docs/DEV_PLAN_AUTOPACK_DRYRUN_AND_PROJECT_NAME_FIX.md](docs/DEV_PLAN_AUTOPACK_DRYRUN_AND_PROJECT_NAME_FIX.md)）：
  - `plugins/oss_publisher/worker.py`（`v1.2`）：`execute()` 支持 `operation == "pack_dry_run"` 并自动归一化为 `pack` + `dry_run=True`；
  - `plugins/oss_publisher/packer/pipeline.py`（`v1.2`）：新增 `_resolve_ue_project_name()`，本地打包与 Stage 同步优先采用磁盘 `.uproject` / UFS 清单中的真实 UE 工程名，确保预设填写真实工程名或自定义名称均可正常打包；
  - `plugins/oss_publisher/service.py`（`v1.2`）：`_inspect_cooked_shader_mismatch()` 跳过 `Metadata/` 且仅在缺少已勾选着色器格式时判定不匹配，消除工程同时启用 DX11 SM5 导致的反复全量 Cook 死循环；
  - `plugins/auto_pack/orchestrator.py`（`v1.2`）：`_run_worker()` 捕获并记录 worker `error` 事件，步骤 6 遇 `ERR_SHADOWED_SENSITIVE_DELETE` 自动切换 `COMPACT` 重新预览，其余预览失败立即中止并透传错误；
  - 新增 `tests/test_autopack_dryrun_and_custom_project_name.py`，回归测试与插件版本一致性测试全部通过。

- **PakManifest.json 纳入版本控制、OSS 本地/云端双选并行与 AutoPack 一键初始化**（[docs/DEV_PLAN_OSS_DUAL_STORE_AND_QUICK_INIT.md](docs/DEV_PLAN_OSS_DUAL_STORE_AND_QUICK_INIT.md)）：
  - `ue_svn_ignore_v1.1.bat` / `ue_git_ignore_v1.1.bat`（GBK 编码）：将 `Release\PakManifest.json` 加入白名单并在 `:IS_EXCLUDED_NAME` 补充 `Release` 以自动保护目录与设置 `svn:ignore = *`；已在 `F:\UnrealProject\TEST`（`https://desktop-s1pa6na:8443/svn/TEST`）实测本地打包生成 `v1.0.0`、提交、完全移除（52.3 GiB）并 `svn checkout` 还原，SHA-256 100% 一致且工作副本干净；
  - `plugins/oss_publisher/`（`v1.1`）：`config_store.py`、`worker.py`、`service.py`、`page.py`、`cli.py` 支持「本地存储（FSStore）」与「云端存储（多吉云 / 阿里云 OSS）」独立勾选与并行发布/核验，勾选本地但未填目录立即报错，向后兼容旧预设且取消勾选保留本地目录；`OssPublisherService` 新增 `get_default_local_store_dir()`（读取环境变量 `LOCAPACHPATH`，Windows 回退读注册表）与 `create_quick_preset()`；
  - `plugins/auto_pack/`（`v1.1`）：`page.py` 新增「一键初始化自动打包…」弹窗，输入 SVN 地址与本地工程地址即可松耦合生成并选中标准 OSS 预设（仅 SM6 / IoStore / 256M / Zlib / PATCH / 仅本地存储 + `LOCAPACHPATH`）；
  - 新增 `tests/test_oss_dual_store_and_quick_init.py`，全量 OSS（90/90）、AutoPack（14/14）与插件版本一致性（3/3）测试全部通过。

- **全插件独立版本规范与 `README.md` 基线建立**（[docs/DEV_PLAN_PLUGIN_VERSIONING.md](docs/DEV_PLAN_PLUGIN_VERSIONING.md)）：已为 `plugins/oss_publisher/` 及全部 9 个插件建立 `README.md`（基线版本 `1.0`）、同步 `PluginInfo.version` 并在 `AGENTS.md` 写入版本更新规则，新增 `tests/test_plugin_versions.py` 验证通过。

- **`cooker.py` 孤立 Cooked 清理误删 `ShaderAssetInfo-*.assetinfo.json` 导致 IoStore 崩溃修复 & `AutoPack` 4 项问题修复**（[docs/DEV_PLAN_AUTOPACK_AND_SHADER_FIX.md](docs/DEV_PLAN_AUTOPACK_AND_SHADER_FIX.md)）：已完成并合入 `master`。

- **`PATCH` 模式下本地缺失分包自动补打（不上传 OSS）与 UFS 清单大小写同步**（[docs/DEV_PLAN_OSS_LOCAL_MISSING_PAK_REBUILD.md](docs/DEV_PLAN_OSS_LOCAL_MISSING_PAK_REBUILD.md)）
  - `plugins/oss_publisher/packer/manifest.py`：`PakManifest` 新增可选字段 `remote_reused_artifacts` 持久化记录仅本地补打、发布强制复用远端的产物；
  - `plugins/oss_publisher/packer/stage_sync.py`：`merge_ufs_manifest_entries()` 在命中 `Saved/Cooked` 磁盘文件时同步更新为磁盘真实大小写，保持全链路大小写敏感一致；
  - `plugins/oss_publisher/packer/unrealpak.py` 与 `plugins/oss_publisher/packer/pipeline.py`：检测本地 `Release` 缺失的未变更基线分包并自动在本地补打（含无资产变更场景与空容器保护），同时保留远端基线 `artifact_hashes` 与 `remote_reused_artifacts`；
  - `plugins/oss_publisher/core/scanner.py`：识别 `remote_reused_artifacts`，跳过本地补打包的哈希计算与上传，直接复用远端对象；
  - 补充 `tests/test_oss_manifest_preserve_and_remote_reuse.py` 与 `tests/test_oss_ufs_manifest_refresh.py` 端到端测试，83/83 OSS 测试全部通过。

0. **新插件 `AutoPack（自动打包）` 与 OSS 第 1 行新增 SVN 仓库地址 + 服务底座**（[docs/DEV_PLAN_AUTOPACK.md](docs/DEV_PLAN_AUTOPACK.md)）
   - `plugins/oss_publisher/`：`config_store.py` 与 `page.py` 在「本地打包」第 1 行新增 `svn_url`（支持「从工程读取」与自动回填、预设导入导出兼容）；`slimming/operations.py` 增强无 `.svn` / 空目录初始化拉取并保护残留 `PakManifest.json`；新增 `service.py` 并在 `__init__.py` 注册 `oss.publisher` 服务；
   - `plugins/engine_manager/__init__.py` 与 `plugins/vcs_manager/__init__.py`：分别补充 `discover_toolchains`、`vcs.checker` 无界面辅助方法与 `vcs.profiles` 服务；
   - `plugins/auto_pack/`：完整实现 8+1 步自动决策引擎、9 节点自适应折行可视化流程图、异步状态机编排与步骤 8 发布前检查暂留门禁（严禁误上传），零跨插件硬导入；
   - 已通过 `tests/test_oss_svn_url_and_services.py`、`tests/test_auto_pack_decision.py`、`tests/test_auto_pack_plugin.py`（18/18）及 58 项既有回归测试（总计 76/76）。

1. **默认多吉云、远端工程移除与远端瘦身**（[docs/DEV_PLAN_OSS_REMOTE_MANAGEMENT.md](docs/DEV_PLAN_OSS_REMOTE_MANAGEMENT.md)）
   - 已合入并推送至 `origin/master`（`71a16cb`）。
2. **`bug-002`：「项目瘦身」扫描体积报错修复 & `release` 删除保护 `PakManifest.json` 与远端基线复用发布**（[docs/bug/bug-002.md](docs/bug/bug-002.md)）
   - 已合并并推送至 **`origin/master`**（`79333fb`）。
3. **`bug-003`：多吉云 `DeleteObjects` 缺少 `Content-MD5` 请求头修复**（[docs/bug/bug-003.md](docs/bug/bug-003.md)）
   - 已完成实现与验证。
4. **`bug-004`：反复烘焙/打包导致 `Saved/Cooked` 目录持续累加膨胀修复**（[docs/bug/bug-004.md](docs/bug/bug-004.md)）
   - 已在 `plugins/oss_publisher/packer/cooker.py` 实现全量 Cook 前自动清空目标平台 `Saved/Cooked/<Platform>` 并重置 `cook_index.json`、`Stage` 后基于最新 `Manifest_UFSFiles_Win64.txt` 安全清理孤立残留（严格保留 `Metadata/`）、体积监控与多平台/超阈值告警，以及独立的 `inspect_cooked_dir` / `clean_cooked_dir` 能力；
   - 已同步接入 `config_store.py`、`worker.py`、`cli.py` 与 `page.py`（「本地打包」页签新增两个清理开关、Cooked 体积状态与「扫描 Cooked 体积 / 清理 Cooked 缓存…」按钮），补充 `tests/test_oss_cooked_cleanup.py` 并通过 68 项 OSS 单测与 3 项插件集成测试。
5. **`bug-005`：增量 Cook 后自动刷新 UFS 清单，修复新增关卡/资产在打包预览中缺失**（[docs/bug/bug-005.md](docs/bug/bug-005.md)）
   - 已在 `plugins/oss_publisher/packer/stage_sync.py` 实现 `collect_cooked_ufs_rels()`、`merge_ufs_manifest_entries()` 与原子刷新 `refresh_ufs_manifest()`（保留非 Cooked 的 Engine/Project 运行时 UFS 文件、补齐 `Saved/Cooked` 新增资产、移除失效条目、自动排除 `Metadata/` 与未选着色器）；
   - 已在 `cooker.py`（`run_cook()` 成功后自动刷新已存在的 `Manifest_UFSFiles_Win64.txt`）、`pipeline.py`（`run_pack_pipeline()` 只读兜底合并外部手动 Cook 的新增文件）、`worker.py`、`cli.py` 与 `page.py` 完成接入，补充 `tests/test_oss_ufs_manifest_refresh.py` 并通过 73 项 OSS 单测与 7 项插件集成测试。
6. **`bug-006`：项目瘦身前 SVN 提交失败（如工作副本过期 `E170004`）时提示更新并一键跳转至「SVN 仓库检查」面板**（[docs/bug/bug-006.md](docs/bug/bug-006.md)）
   - 已在 `plugins/oss_publisher/slimming/vcs_backend.py` 排除 `Plugins/*/Intermediate`、`Binaries`、`Saved`、`DerivedDataCache` 未跟踪编译缓存，并在 `operations.py` 修复 `run_slim_check_svn()` 未定义变量隐患（提交失败弹窗逻辑随后在 `bug-007` 中统一收口至 `vcs.checker`）。
7. **`bug-007`：项目瘦身移除重复 SVN 提交流程，统一复用 `vcs.checker`「SVN 项目检查」窗口**（[docs/bug/bug-007.md](docs/bug/bug-007.md)）
   - 已删除 `plugins/oss_publisher/slimming/tab_widget.py` 中的重复弹窗 `DirtySvnCommitDialog`、冗余按钮 `open_vcs_btn`、`auto_commit` 续跑逻辑，以及 `operations.py` / `vcs_backend.py` 中的重复自动提交分支；
   - 顶部「项目检查 (SVN)…」按钮与瘦身前 `ERR_SVN_DIRTY` 未提交拦截均直接通过 `PluginContext.get_service('vcs.checker').open_repo_checker(...)` 弹出统一「SVN 项目检查」窗口（未启用 `vcs_manager` 插件时优雅降级不报错），并完成 11 项瘦身测试、76 项 OSS 单测与 28 项插件集成测试验证。

- **通俗说明文档**：[SIMPLE_DEVDOC.MD](SIMPLE_DEVDOC.MD)
- **备注**：历史分支 `feat/oss-multiprocess-cook` 仍暂缓合入 `master`。
