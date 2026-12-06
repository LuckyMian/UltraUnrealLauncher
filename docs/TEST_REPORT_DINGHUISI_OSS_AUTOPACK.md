# `DingHuiSi` 真机全功能测试报告（OSS 发布管理 + AutoPack 自动打包）

> **测试日期**：2026-12-05  
> **测试工程**：`F:\UnrealProject\DingHuiSi`（`DingHuiSi.uproject`，`UE 5.7` C++ 工程，核心内容 `40.72 GB` / `33,126` 文件，含 14 个源码插件）  
> **测试环境**：`UE 5.7.4`（`F:\Program Files\Epic Games\UE_5.7`）· `VisualStudio2022 / MSVC 14.44.35228` · Python 3.12（`.conda`）  
> **隔离保护**：本次所有 `staged`、`release` 与发布存储（`FSStore`）均隔离输出至 `logs/test_dinghuisi/`，**未上传任何真实云端存储桶，未对真实工程执行破坏性瘦身删除**。

---

## 一、测试结论总览

- **总体结论**：OSS 发布管理全部核心链路与新插件 `AutoPack（自动打包）` 的 9 节点自动决策、UI 与服务解耦机制在真实大型 UE 5.7 工程（`DingHuiSi`，Cooked 18.04 GB / 34,520 文件）上**全部跑通验证**。
- **实测中发现并当场修复的 Bug（1 项）**：
  - `plugins/vcs_manager/__init__.py`：`VcsCheckerService.inspect_svn_repo` 调用 `build_status_args` 时误传关键字参数 `include_remote`（应为 `show_updates`），`sync_single_repo` 的 Git 分支调用 `build_git_*_args` 缺少 `repo_root` 参数且误传 `ff_only`。**已当场修复并通过回归验证**。
- **实测中发现的 3 个真实现象 / 改进建议**（详见文末第五节）：
  1. **内网 SVN 远端检查超时**：`svn status --xml --show-updates` 访问 `https://192.168.1.154:8443/svn/CSCHL/DingHuiSi` 耗时超过 300s 超时（本地 `svn status` 仅需 `5.24s`）。
  2. **仅选 `SM6` 时仍触发 `PCD3D_SM5` 编译**：`DefaultEngine.ini` 存在 `+D3D11TargetedShaderFormats=PCD3D_SM5`，经 `-AdditionalCookerOptions` 传入的 `-ini:Engine:...` 未能阻止 SM5 编译，且被 AutoPack 节点 5 精准捕捉到 `Cooked 目录包含未勾选的 SM5 着色器产物`。
  3. **`build_dir` 传入父目录时的运行时拷贝路径差异**：`stage` 当 `build_dir` 不以 `Windows` 结尾时自动输出至 `<build_dir>\Windows`，而 `pack` 直接在 `build_dir` 根目录查找 `Manifest_NonUFSFiles_Win64.txt` 与 `.exe`；传入 `<staged>\Windows` 后即可完全正常拷贝运行文件。

---

## 二、逐节点实测报告（OSS 全功能 + AutoPack 9 节点）

### 节点 0：插件发现、服务注册与外部仓库配置（`vcs.profiles`）
- **测试内容**：通过 `PluginManager` 扫描加载全部 9 个插件，核查 `PluginContext` 跨插件服务注册与零硬导入。
- **实测结果**：**通过（PASS）**
  - 已加载插件（9 个，0 错误）：`hardware.info`、`engine.manager`、`project.manager`、`auto.pack`、`oss.publisher`、`appearance.settings`、`vcs.manager`、`debug.info`、`debug.actions`。
  - 服务注册全部就绪：`oss.publisher`、`vcs.checker`、`vcs.profiles`、`engine.discovery`、`engine.toolchains`、`engine.binary_status`。
  - 读取本机 `vcs.profiles` 成功识别已有配置：`SVN 配置 1`（含外部插件仓库 `UltraControlSystem`）。
  - `plugins/auto_pack/*.py` 跨插件硬导入扫描：`0` 处违规。

### 节点 1：引擎版本匹配与 MSVC 工具链检查
- **测试内容**：自动匹配 `DingHuiSi.uproject`（`EngineAssociation: "5.7"`）与本机引擎及 MSVC 工具链。
- **实测结果**：**通过（PASS）**
  - 引擎匹配：自动命中 `UE 5.7.4`（`F:\Program Files\Epic Games\UE_5.7`），`editor_manifest` 读出 `BuildId = 47537391`。
  - MSVC 工具链发现：识别到 VS 2022 三套版本（`14.29.30159`、`14.38.33145`、`14.44.35228`），按引擎 `Windows_SDK.json` 自动推荐 **`VisualStudio2022 / 14.44.35228`**。
  - AutoPack `decide_environment` 输出：`ok=True, action=continue, status=success`（`引擎检查通过：5.7.4，存在可用的 MSVC 工具链`）。

### 节点 2：OSS 第 1 行 SVN 地址读取、项目 SVN 状态检查与瘦身扫描
- **测试内容**：测试 OSS「本地打包」第 1 行「从工程读取」SVN 地址、`slim_scan`、`slim_check_svn`、AutoPack 项目同步决策。
- **实测结果**：**通过（PASS，含 1 项内网远端超时记录）**
  - **OSS 第 1 行 `svn_url` 读取**：`OssPublisherPage._read_svn_url_from_project()` 秒级读出 `https://192.168.1.154:8443/svn/CSCHL/DingHuiSi`（rev `364`）。
  - **`slim_scan`**（耗时 **4.70s**，退出码 `0`）：准确统计 `Saved/缓存` `820.3 MB`（317 文件）、`Content + 核心内容` `40.72 GB`（33,126 文件）、`.svn` 存在。
  - **`slim_check_svn`**（耗时 **5.24s**，退出码 `0`）：准确检出 3 项本地未提交/未跟踪文件（`Config\DefaultEngine.ini`、`Content\UI\Page\Page_BIM.uasset`、`Plugins\ArtTool.7z`），`clean=False`，并写入 `SlimRecord`。
  - **AutoPack `decide_project_sync`**：检测到本地未提交改动时正确返回 `status=paused`（`SVN 存在未提交改动，请处理后继续`），防止误覆盖。
  - **异常记录**：`vcs.checker.inspect_svn_repo(..., include_remote=True)` 执行 `svn status --show-updates` 连接 `192.168.1.154:8443` 超时（300s）。

### 节点 3：工程编译检查与无头编译（`build_editor`）
- **测试内容**：检测 `DingHuiSiEditor` 二进制、`BuildId` 与源码时间戳，并实跑 `build_editor`。
- **实测结果**：**通过（PASS）**
  - 编译前检测：`receipt_exists=True`、`modules_valid=True`、`BuildId=47537391` 一致，但 `newest_source_mtime` 晚于 `receipt_mtime` 0.41s → AutoPack 判定 `action=build_editor`。
  - 实跑 **`build_editor`**（`DingHuiSiEditor Win64 Development`）：退出码 **`0`**，耗时 **`132.36s`**，成功生成最新 `Binaries/Win64/DingHuiSiEditor.target`。
  - 编译后复检：AutoPack `decide_editor_build` 正确切换为 `action=skip, status=skipped`（`Editor 二进制、模块 DLL、BuildId 和源码时间戳均已就绪`）。

### 节点 4：无头构建运行时（`stage`：`Build + Full Cook + Stage` & `skip_cook Stage`）
- **测试内容**：在无 Cooked 目录下执行 `stage(skip_cook=False)` 首次全量构建与 Cook，以及后续 `stage(skip_cook=True)` 复用 Cooked 快速构建。
- **实测结果**：**通过（PASS）**
  - **首次 `Build + Full Cook (SM6) + Stage`**（`run2`，复用前 8,599 项已热 DDC）：退出码 **`0`**，耗时 **`3094.58s`**（约 51.6 分钟），生成：
    - `DingHuiSi.exe` 与完整 `Shipping` 运行时；
    - `Manifest_NonUFSFiles_Win64.txt` 与 `Manifest_UFSFiles_Win64.txt`；
    - Stage 后自动孤立残留清理（`bug-004`）：自动清理 `2` 个孤立文件（`173,909 B`）。
  - **二次 `skip_cook=True` 快速 `stage`**：退出码 **`0`**，耗时 **`10.70s`**。
  - **AutoPack `decide_runtime_build`**：运行时与 Cooked 就绪后正确返回 `action=skip, status=skipped`。

### 节点 5：Cooked 体积扫描与增量 Cook（`inspect_cooked` & `cook`）
- **测试内容**：执行 `inspect_cooked` 与增量 Cook（`iterate=True, refresh_ufs_manifest=True`）。
- **实测结果**：**通过（PASS，含 1 项着色器覆盖现象记录）**
  - **`inspect_cooked`**：退出码 **`0`**，耗时 **`0.41s`**，实测 `Saved/Cooked/Windows` 共 **`34,520` 个文件 / `18.04 GB`（`19,366,171,336 B`）**。
  - **增量 Cook（`iterate=True`）**：退出码 **`0`**，耗时 **`73.52s`**，`effective_mode="incremental"`，复用 **`13,669`** 个资产包（`recooked_packages=0`），并完成 `Manifest_UFSFiles_Win64.txt` 同步检查（`bug-005`）。
  - **AutoPack `decide_cook_mode`**：精准捕捉到 Cooked 目录中混入了未勾选的 `PCD3D_SM5` 着色器产物，按规则提示 `full_cook`（验证了着色器不一致防线生效）。

### 节点 6 & 7：打包预览、三档分包策略（`FULL` / `COMPACT` / `PATCH`）与哈希缓存复用
- **测试内容**：在真实 18.04 GB `DingHuiSi` 上依次验证首次预览、FULL `1.00`、无变更二次预览、敏感删除拦截、COMPACT `1.10` 与 PATCH `1.11`。
- **实测结果**：**全部通过（PASS）**

| 测试子项 | 策略 / 版本 | 耗时 | 退出码 | 核心实测数据 |
| :--- | :--- | :---: | :---: | :--- |
| 首次打包预览（Dry-Run） | 请求 `patch` → 自动降级 `full` (`1.00`) | 157.22s | 0 | 降级原因：`缺少有效历史 PakManifest`；规划 **70 个 IoStore 256 MB 分包**（34,501 文件 / 17.65 GB），写入 0 文件 |
| 首次全量打包（FULL） | `full` → `1.00` | 215.73s | 0 | 写入 **212 个产物文件**，物理包体压缩至 **6.57 GB**（`7,058,328,185 B`） |
| 无变更二次预览（Dry-Run） | `patch` → `1.00`（`no_changes=True`） | 84.66s | 0 | **`34,501 / 34,501` 哈希 100% 复用缓存**（`hash_recomputed_count=0`） |
| 敏感非资产删除拦截 | `patch`（切换 UFS 清单排除 4 个 `ShaderAssetInfo`） | 100.97s | 1（预期拦截） | 精准触发 `ERR_SHADOWED_SENSITIVE_DELETE`，阻止 `patch` 并建议改用 `compact` |
| 瘦身合包预览（COMPACT Dry-Run） | `compact` → `1.10` | 108.56s | 0 | 仅重建 3/72 个分包（`Part000/070/071`），复用 `34,497` 个文件哈希 |
| 瘦身合包打包（COMPACT） | `compact` → `1.10` | 118.20s | 0 | 完整拷贝 `DingHuiSi.exe` 及运行时，生成 **72 个 IoStore 分包**，物理包体 **6.99 GB** |
| 增量补丁预览（PATCH Dry-Run） | `patch` → `1.11`（新增 30B 测试配置） | 104.36s | 0 | 仅规划 1 个补丁包 `DingHuiSi-Windows_Patch_1_P`（`added_count=1`） |
| 增量补丁打包（PATCH） | `patch` → `1.11` | 通过 | 0 | 仅写入 `DingHuiSi-Windows_Patch_1_P.pak`（**551 B**）并更新 `PakManifest.json` |

### 节点 8：OSS 发布、差异对比、远端校验、远端瘦身、远端删除与 AutoPack 发布前检查门禁
- **测试内容**：在隔离本地 `FSStore` 上验证 OSS 全部发布运维功能，并验证 AutoPack 步骤 8 暂留门禁。
- **实测结果**：**全部通过（PASS）**

| 测试子项 | 耗时 | 退出码 | 核心实测数据 |
| :--- | :---: | :---: | :--- |
| `scan`（扫描 `1.10` Release） | 1.95s | 0 | 识别 `game_exe=DingHuiSi.exe`、72 个 IoStore 分包与全局产物 |
| `publish` 预演（`dry_run=True`） | 2.20s | 0 | 计划上传 `246` 对象 / `6.99 GB`，`latest_updated=False` |
| `publish` 全量发布 `1.10` | 30.36s | 0 | 上传 `246` 对象（`6.99 GB`），原子写入 `manifests/1.10.json` 与 `channels/stable/latest.json` |
| `diff`（`remote_latest` `1.10` vs 本地 `1.11`） | 2.31s | 0 | 精准检出 `added_files=1`（`DingHuiSi-Windows_Patch_1_P.pak`，`551 B`），`modified=0`，`removed=0` |
| `publish` 增量发布 `1.11` | 2.38s | 0 | **内容寻址去重生效**：仅上传 **`1` 个新对象（551 B）**，复用 **`246` 个云端已有对象** |
| `verify`（远端完整性校验 `1.11`） | 0.58s | 0 | **`247 / 247` 对象全部通过校验**（`missing=0, size_mismatches=0`） |
| `remote_prune_plan` + `remote_prune_execute` | 0.44s | 0 | 精准保护 `1.11` 全部 `249` 对象，安全删除旧清单 `DingHuiSi/manifests/1.10.json`（释放 `123,224 B`） |
| 瘦身后 `verify`（验证最新版未受损） | 0.53s | 0 | **`247 / 247` 对象依然完整通过** |
| `remote_delete_plan` + `remote_delete_execute` | 1.00s | 0 | 扫描并清空测试工程全部 `248` 个远端对象（`6.99 GB`） |
| **AutoPack 节点 8（发布前检查门禁）** | 瞬时 | 0 | 选 `local` 返回 `skipped`；选 `publish` 返回 `paused`（`本地打包已完成，发布前检查门禁暂留未开发，未直接推送线上`），**严禁误上传** |

---

## 三、自动化单元测试复验

修复 `plugins/vcs_manager/__init__.py` 后复跑核心单测与集成测试：
- `tests.test_oss_svn_url_and_services` + `tests.test_auto_pack_decision` + `tests.test_auto_pack_plugin`：**`18 / 18` 通过**（0.88s，退出码 `0`）。

---

## 四、发现的问题与后续优化建议

1. **已修复**：`plugins/vcs_manager/__init__.py` 中 `build_status_args` / `build_git_*_args` 调用参数不匹配（本次已修复）。
2. **建议优化 1（SM6 着色器覆盖）**：在 `DingHuiSi` 上 `-AdditionalCookerOptions="-ini:Engine:...:...ClearArray ..."` 未能压制 `DefaultEngine.ini` 中的 `+D3D11TargetedShaderFormats=PCD3D_SM5`，导致多编了 SM5 着色器并触发 AutoPack 的着色器不一致提醒。建议后续专门排查 UE 5.7 `RunUAT` 透传多个 `-ini:Engine` 参数的引号/逗号格式，确保仅选 SM6 时真正跳过 SM5 编译。
3. **建议优化 2（`pack` 自动兼容 `build_dir\Windows`）**：当用户填 `build_dir` 为父目录（如 `.../staged`）时，`stage` 会输出到 `.../staged/Windows`，建议 `packer/pipeline.py` 的 `_copy_runtime` 与 `_find_manifest` 在 `build_dir` 根目录找不到清单/exe 时自动向下兼容探测 `build_dir / "Windows"`，避免误报缺少顶层 `.exe`。
4. **建议优化 3（内网 SVN 远端检查超时控制）**：`VcsCheckerService.inspect_svn_repo` 默认 `timeout=300s`，若内网 SVN 服务器响应极慢或不可达会卡住 5 分钟，建议将远端状态检查超时缩短（如 45~60s）并支持在 AutoPack 节点 2 中提供「跳过远端检查 / 仅检查本地状态」的降级重试选项。
