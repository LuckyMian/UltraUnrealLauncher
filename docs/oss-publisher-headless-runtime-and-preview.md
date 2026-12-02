# OSS 发布插件：无头构建运行时与分包预览说明

本文记录 Ultra Unreal Launcher 工作区环境配置、问题排查以及 `oss_publisher` 插件无头构建运行时与分包预览功能的实现总结。

## 1. 环境配置与网络代理规则

- 项目使用根目录独立的 `.conda` 环境（Python 3.12 + `PySide6==6.10.2`），通过 `setup.ps1` 创建，`run.ps1` / `run.cmd` 启动。
- 已在 [conda-environment-setup.md](conda-environment-setup.md) 补充网络代理规则：若访问 Conda 仓库或 PyPI 超时/缓慢，在当前 PowerShell 进程设置本地代理 `127.0.0.1:10809` 后重试：

```powershell
$env:HTTP_PROXY = 'http://127.0.0.1:10809'
$env:HTTPS_PROXY = 'http://127.0.0.1:10809'
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
```

## 2. 问题一：分包成功但 `Release` 缺少可执行文件

### 现象
- 执行「Cook 工程」+「仅本地打包」后，`Release` 目录仅生成了 `PakManifest.json` 与 `Content/Paks/*.pak|.utoc|.ucas`，缺少 `<Project>.exe`、`Engine/`、`<Project>/Binaries/`。
- 执行预检扫描时报错：`ERR_INVALID_MANIFEST: game_exe 未在清单登记`。

### 原因
1. `cooker.py` 中的 `run_cook` 执行 `BuildCookRun ... -cook -skipstage`，只负责 Cook 资产到 `Saved/Cooked/Windows`，不执行 `-build` 与 `-stage`。
2. `pipeline.py` 中的 `_copy_runtime` 默认从 `<工程根目录>/Windows`（或指定的 `build_dir`）拷贝运行时文件；该目录不存在时被静默跳过。

### 解决方案：无头构建运行时（零双倍资产拷贝）

为避免手动打开 UE 编辑器执行标准打包，同时避免几十 GB 大项目在 `Saved/Cooked/Windows` 和 `Windows/<Project>/Content` 出现双倍资产占用，实现了以下改动：

1. **新增无头 `Build+Stage`**（`plugins/oss_publisher/packer/cooker.py`）：
   - 新增 `StageRequest`、`StageResult` 与 `run_stage`。
   - 调用 `RunUAT.bat BuildCookRun -build -stage -skippak -nodebuginfo -stagingdirectory=... -NoCompileEditor -unattended -utf8output`：
     - **`-skippak`**：让 UAT 跳过将 UFS 松散资产复制到 `Windows/<Project>/Content`，同时跳过调用 UnrealPak 打整包；`Saved/Cooked/Windows` 保持唯一一份资产。
     - **`-nodebuginfo`**：跳过拷贝体积较大的 `.pdb` 调试符号。
     - **自动检测 Cook 状态**：若 `Saved/Cooked/Windows` 已有产物，自动传 `-skipcook`；否则自动补 `-cook`。
     - 照常输出纯净的运行时文件（`<Project>.exe`、`Engine/`、`<Project>/Binaries/`）以及完整的 `Manifest_NonUFSFiles_Win64.txt`、`Manifest_UFSFiles_Win64.txt`。
2. **按 NonUFS 清单精准拷贝运行时**（`plugins/oss_publisher/packer/pipeline.py`）：
   - `_copy_runtime` 优先读取 `Manifest_NonUFSFiles_*.txt`，仅拷贝非 UFS 运行时文件，杜绝松散 `.uasset/.umap` 混入 `Release`；无该清单时向后兼容原有目录遍历逻辑。
   - 若提交后 `Release` 未检测到顶层 `.exe`，在 `warnings` 与界面提示中明确告警。
   - `run_pack_pipeline` 在未显式传 `engine_dir` 时自动通过 `engine_resolver` 匹配工程关联引擎。
3. **接入 Worker / CLI / GUI**：
   - `plugins/oss_publisher/worker.py` 新增 `stage` 操作，`plugins/oss_publisher/cli.py` 新增 `stage` 子命令。
   - `plugins/oss_publisher/page.py` 在操作区新增 **「构建运行时 (Build+Stage)」** 按钮。

## 3. 问题二：打包预览 (`Dry-Run`) 界面无展示 & 查看包内文件

### 现象
- 点击「打包预览 (Dry-Run)」后日志显示规划成功（`ok: true`），但因不写盘且未渲染规划表格，界面中间的分包表格保持空白；且双击分包行时原弹窗仅用 `QMessageBox` 展示产物文件名，无法查看包内具体包含哪些资产文件。

### 解决方案
1. **返回分包明细**（`plugins/oss_publisher/packer/pipeline.py`）：
   - `PackResult` 新增 `paks` 字段，携带每个分包的 ID、类型（IoStore/Pak）、角色（base/patch）、是否重建、产物列表以及包内所有资产文件的路径与大小。
2. **渲染预览表格与双击查看弹窗**（`plugins/oss_publisher/page.py`）：
   - 新增 `render_pack_result`：无论「打包预览 (Dry-Run)」「仅本地打包」还是「打包并发布」，完成后均立即渲染中间分包表格。
   - 新增 `PakContentsDialog` 弹窗：双击任意分包行（兼容预览、本地打包与预检扫描三种来源）均可打开包内文件清单，支持按路径/文件名关键词实时筛选，表头采用 `QHeaderView.Interactive` 支持鼠标拖动调整列宽。

## 4. 日常推荐流程

- **首次发布或修改了 C++ 代码**：`Cook 工程` → `构建运行时 (Build+Stage)` → `打包预览 (Dry-Run)`（可选）→ `仅本地打包` / `打包并发布`。
- **仅修改资产或蓝图**：`Cook 工程` → `仅本地打包` / `打包并发布`（直接复用已有的 `Windows` 运行时目录）。

## 5. 验证记录

- **单元测试**：新增 `tests/test_oss_stage_runtime.py`，5 项测试全部通过（覆盖 NonUFS 精准过滤、无清单回退、Staging 目录解析、`-skippak`/`-nodebuginfo` 命令构造、预览表格渲染与双击弹窗筛选）。
- **GUI 冒烟测试**：`powershell -NoProfile -ExecutionPolicy Bypass -File .\run.ps1 -SmokeTest` 输出 `GUI smoke test: PASS`。
- **真实工程验证（`E:\UnrealProject\HotPackTest`，UE 5.7）**：
  - 无头 `stage`（`-skipcook -skippak -nodebuginfo`）：Stage 阶段耗时 `0.44s`（总耗时 `3.0s`），`Windows/` 目录仅输出 18 个纯运行时文件与 2 个清单文件，零资产重复拷贝。
  - `pack` + `scan`：`Release/` 产出 18 个运行时文件 + 8 个 IoStore/Pak 分包 + `PakManifest.json`，`scan` 全部 26 个文件校验通过，`game_exe` 正常登记为 `HotPackTest.exe`。
