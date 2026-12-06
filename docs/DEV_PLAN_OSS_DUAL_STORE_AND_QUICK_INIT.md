# 开发计划：PakManifest.json 纳入版本控制、OSS 本地/云端双选并行存储与 AutoPack 一键初始化

## 一、背景与需求摘要

本次任务包含 3 项紧密衔接的改造与真机验证：

1. **SVN/Git 排除脚本纳入 `Release/PakManifest.json` 并完成全删/还原真机验证**
   - 当工程目录被“完全移除”（连同 `.svn` 一并删除）或在全新目录通过新建配置从 SVN 拉取工程时，如果 `Release/PakManifest.json` 未纳入 SVN 版本控制，拉取后将缺少版本与分包基线，导致版本号被重置或无法继续 `PATCH`。
   - 需修改 `ue_svn_ignore_v1.1.bat`（并同步兼容 `ue_git_ignore_v1.1.bat`），在保留忽略 `Release` 下其他打包产物的同时，将 `Release/PakManifest.json` 纳入白名单并受版本控制。
   - 使用本地测试仓库 `F:\UnrealProject\TEST`（SVN 地址 `https://desktop-s1pa6na:8443/svn/TEST`）进行全流程真机验证：运行修改后的 bat → 初始提交 → 本地打包生成首版 `PakManifest.json` → 提交 `PakManifest.json` → 完全移除整个项目（含 `.svn`）→ 执行还原并核查 `PakManifest.json` 的存在性、内容及 `svn status` 状态。

2. **OSS 发布管理插件：存储与凭证改为“本地存储 + 云端存储”双选并行模式**
   - 现状：「存储与凭证」页签仅提供单个「本地测试存储（FSStore，无需云端凭证）」复选框，勾选后强制禁用云端配置且不会上传云端。
   - 目标：提供两个独立复选框——**本地存储（FSStore）** 与 **云端存储（多吉云 / 阿里云 OSS）**，两者可单独勾选也可同时勾选并行发布：
     - 仅选本地：只提交到本地存储目录；
     - 仅选云端：只提交到云端（多吉云 / 阿里云 OSS）；
     - 两者同时勾选：同时向本地存储与云端存储提交；
     - 若勾选了本地存储但未填写「本地存储目录」，立即报错阻止执行；
     - 若发布/预检/核验时两者均未勾选，报错提示至少勾选一种存储目标。

3. **AutoPack（自动打包）插件：新增「一键初始化自动打包」**
   - 在「自动打包」页面新增「一键初始化自动打包…」入口。
   - 点击后弹窗要求填入 **SVN 仓库地址** 和 **本地工程地址**（可选自定义配置名称），确认后通过 `PluginContext.get_service('oss.publisher')` 自动创建并保存一份 OSS 打包预设并自动选中。
   - 自动生成的 OSS 打包预设默认配置为：
     - 着色器格式：仅 `SM6`（`shader_formats = ['SM6']`）
     - 打包格式：IoStore 打包（`pack_mode = 'io'`）
     - 分包大小：`256` MB（`split_pak_size_mb = 256`）
     - 压缩格式：`Zlib`（`io_compression_format = 'Zlib'`）
     - 打包模式：`PATCH`（`pack_strategy = 'patch'`）
     - 存储与凭证：默认仅开启**本地存储**（`enable_local_store = True, enable_cloud_store = False`）
     - 本地存储目录：自动读取环境变量 `LOCAPACHPATH` 并写入 `local_store_dir`。

---

## 二、技术方案设计

### 阶段 1：修改排除规则脚本与 `F:\UnrealProject\TEST` 真机验证

1. **`ue_svn_ignore_v1.1.bat`（保持 ANSI / GBK cp936 编码）**
   - 在白名单配置段新增：
     ```bat
     call :KEEP_ADD "Release\PakManifest.json"
     ```
   - 在 `:IS_EXCLUDED_NAME` 子程序中补充 `Release`（`if /i "!NM!"=="Release" exit /b 0`，大小写不敏感覆盖 `Release` / `release`）：
     - 这样 `:KEEP_ONE` 将 `Release` 与 `Release\PakManifest.json` 加入版本控制后，`:KEEP_HIDE` 会识别 `Release` 为受保护父目录（避免第 3 步 `/fix` 误把 `Release` 移出版本控制），并自动给 `Release` 目录设置 `svn:ignore = *`，确保 `.pak` / `.utoc` / `.ucas` / `Windows/` 等大体积打包产物仍被 SVN 忽略，唯独 `PakManifest.json` 被持续跟踪提交。
   - 第 1 步根目录 `svn:ignore` 中的 `Build` / `build` 顺手补充 `findstr /x` 去重，避免重复追加。
2. **`ue_git_ignore_v1.1.bat`（保持 ANSI / GBK cp936 编码）**
   - 将 `/Release/` 与 `/release/` 调整为 `/Release/*`、`/release/*` 并追加反向白名单 `!/Release/PakManifest.json`、`!/release/PakManifest.json`，以及在 `:remove_tracked_targets` 中保护 `Release/PakManifest.json`。
3. **`F:\UnrealProject\TEST` 真机端到端测试步骤**
   - 核查 `F:\UnrealProject\TEST` 当前 SVN 状态（当前为 Revision 0）；
   - 运行修改后的 `ue_svn_ignore_v1.1.bat /path "F:\UnrealProject\TEST" /fix`；
   - 将测试工程核心文件提交到 `https://desktop-s1pa6na:8443/svn/TEST`；
   - 执行本地打包（Cook / Stage / Pack）生成首版 `Release\PakManifest.json`（确认版本号为初始版本）；
   - 再次运行 `ue_svn_ignore_v1.1.bat /path "F:\UnrealProject\TEST" /fix` 将 `Release\PakManifest.json` 纳入版本控制并提交至 SVN，同时确认 `Release` 下其他 `.pak/.utoc/.ucas` 处于忽略状态；
   - 调用项目瘦身 `run_slim_execute` 执行**完全移除**（包含 `saved`、`release`、`project_content`、`svn_meta`，并确认整个目录/项目移除场景下的行为）；
   - 调用 `run_slim_restore` 从 `https://desktop-s1pa6na:8443/svn/TEST` 重新拉取还原，核查 `Release\PakManifest.json` 的内容、版本号以及 `svn status` 状态。

### 阶段 2：OSS 发布管理插件「本地存储 + 云端存储」并行模式

1. **`plugins/oss_publisher/config_store.py`**
   - `PRESET_FIELDS` 新增 `enable_local_store`、`enable_cloud_store`（均为 `bool` 类型校验）。
   - 向后兼容归一化（`_clean`）：
     - 若旧预设未显式包含这两个字段：有 `local_store_dir` 时自动补为 `enable_local_store=True, enable_cloud_store=False`；否则补为 `enable_local_store=False, enable_cloud_store=True`。
     - 导入导出预设文件（`export_preset_file` / `import_preset_file`）天然兼容新字段与旧文件。
2. **`plugins/oss_publisher/page.py`**
   - 「存储与凭证」页签第 0 行改为两个并排复选框：
     - `self.local_mode = QCheckBox('本地存储（FSStore）')`
     - `self.cloud_mode = QCheckBox('云端存储（多吉云 / 阿里云 OSS）')`
   - `_storage_mode()` 独立控制两组控件可用性：
     - `local_store_dir` 仅受 `local_mode` 控制；
     - `storage_provider`、`endpoint`、`region`、`bucket`、`cdn_base_url`、`credential_fields` 仅受 `cloud_mode` 控制；
     - `credential_hint` 根据 4 种组合状态（未选 / 仅本地 / 仅云端 / 本地+云端并行）给出准确提示。
   - `params()` 与 `run_operation()`：
     - 输出 `enable_local_store`、`enable_cloud_store` 及 `local_store`；
     - 若 `enable_local_store=True` 且 `local_store_dir` 为空，抛出 `ValueError('已勾选本地存储，请填写本地存储目录')`；
     - 对发布/预检/核验/远端维护操作，要求至少勾选一项；勾选云端时校验云端必填参数（多吉云 `bucket`，阿里云 `endpoint/region/bucket`）。
   - 预设保存与加载：取消勾选本地存储时保留 `local_store_dir` 文本内容，避免反复重填。
3. **`plugins/oss_publisher/worker.py`、`service.py`、`cli.py`**
   - `worker.py` 新增 `resolve_storage_targets(params)` 与 `make_stores(params)`：
     - 兼容仅传 `local_store` 的旧 CLI/脚本调用；
     - 支持同时返回 `[('local', FSStore(...)), ('cloud', CloudStore(...))]`；
     - `publish` 与 `pack_and_publish` 支持向全部启用目标依次提交并输出清晰阶段日志（先本地后云端），返回结果保留顶层兼容字段并附带 `targets` 与 `target_results`；
     - `verify` 支持逐目标核验并汇总 `ok` 与 `target_results`；
     - `diff(remote_latest)` / `remote_delete_*` / `remote_prune_*` 在双选模式下默认优先针对云端目标（仅本地时使用本地目标）。
   - `service.py` 在 `build_operation_params` 中透传 `enable_local_store`、`enable_cloud_store`、`local_store`。
   - `cli.py` 补充 `--enable-local-store` / `--enable-cloud-store` 参数并保持完全向后兼容。

### 阶段 3：AutoPack「一键初始化自动打包」

1. **跨插件耦合检查（严格遵循 `AGENTS.md`）**
   - 严禁在 `plugins/auto_pack/` 中 `import plugins.oss_publisher`。
   - 所有预设创建与环境变量读取能力均封装在 `plugins/oss_publisher/service.py` 的 `OssPublisherService` 中，通过 `PluginContext.get_service('oss.publisher')` 调用。
   - 若 `oss_publisher` 插件未启用，「一键初始化自动打包…」按钮自动禁用，不报错。
2. **`plugins/oss_publisher/service.py`**
   - 新增 `resolve_local_patch_path() -> str`：优先读取 `os.environ.get('LOCAPACHPATH', '').strip()`，在 Windows 上进程环境变量为空时回退读取注册表 `HKCU\Environment` 与 `HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment` 中的 `LOCAPACHPATH`。
   - 新增 `create_quick_preset(svn_url: str, project_root: str, *, preset_name: str = '', local_store_dir: str | None = None) -> dict`：
     - 校验 `svn_url`、`project_root` 必填；
     - 自动推导 `project_name`、`preset_name`、`release_dir`（`<project_root>/Release`）、`prefix`；
     - 写入约定默认配置：`shader_formats=['SM6']`、`pack_mode='io'`、`split_pak_size_mb=256`、`io_compression_format='Zlib'`、`pack_strategy='patch'`、`enable_local_store=True`、`enable_cloud_store=False`、`local_store_dir=<LOCAPACHPATH>`；
     - 原子保存到 `ConfigStore`，更新 `last_preset_id`；若 OSS 页面已实例化则同步刷新其预设下拉框。
3. **`plugins/auto_pack/page.py`**
   - 在顶部「打包配置」的 `OSS 打包配置（预设）」行增加 **「一键初始化自动打包…」** 按钮；
   - 点击弹出 `QuickInitAutoPackDialog`：输入 SVN 地址、本地工程目录（含浏览按钮）、可选预设名，并预览将自动生成的默认参数及当前检测到的 `LOCAPACHPATH` 路径；
   - 确认后调用 `oss.publisher` 服务的 `create_quick_preset`，自动刷新并选中新预设。

---

## 三、预计修改文件清单

- `ue_svn_ignore_v1.1.bat`
- `ue_git_ignore_v1.1.bat`
- `plugins/oss_publisher/config_store.py`
- `plugins/oss_publisher/worker.py`
- `plugins/oss_publisher/service.py`
- `plugins/oss_publisher/page.py`
- `plugins/oss_publisher/cli.py`
- `plugins/oss_publisher/__init__.py` & `plugins/oss_publisher/README.md`（提交推送前按规范升级版本号 `1.0` → `1.1`）
- `plugins/auto_pack/page.py`
- `plugins/auto_pack/__init__.py` & `plugins/auto_pack/README.md`（提交推送前按规范升级版本号 `1.0` → `1.1`）
- `tests/test_oss_dual_store_and_quick_init.py`（新增单元测试与回归测试）
- `OSS_DEV_HANDOFF.md` & `SIMPLE_DEVDOC.MD`

---

## 四、测试与验收计划

1. **阶段 1 真机测试**：在 `F:\UnrealProject\TEST` 上完成 bat 规则设置、初始提交、本地打包生成 `PakManifest.json`、提交清单、完全移除、重新 checkout 还原，并核对 `PakManifest.json` 内容与 `svn status`。
2. **阶段 2 自动化测试**：覆盖旧预设向后兼容、仅本地/仅云端/本地+云端并行发布、勾选本地但未填目录报错、两者均未选报错、`pack_and_publish` 双目标提交及 UI 控件联动。
3. **阶段 3 自动化测试**：覆盖 `LOCAPACHPATH` 环境变量读取、`create_quick_preset` 默认参数校验（SM6 / Io / 256M / Zlib / PATCH / 仅本地存储）、AutoPack 弹窗创建与自动选中、OSS 插件禁用时的安全降级。
4. **全量回归**：运行现有 OSS、AutoPack 与插件版本规范测试，确保无回归。
