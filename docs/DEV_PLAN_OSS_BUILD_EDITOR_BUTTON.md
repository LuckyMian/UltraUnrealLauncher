# 开发计划：「OSS 发布管理」新增「编译工程 (Editor)」按钮与 MSVC 版本选择

## 1. 需求背景

用户希望从 SVN 拉取工程后能够直接完成自动化构建与打包，无需每次再打开 Visual Studio 手动编译。
在「OSS 发布管理」页面中，现有的 `Cook 工程` 与 `构建运行时 (Build+Stage)` 均向 `RunUAT BuildCookRun` 传入了 `-NoCompileEditor` 参数。当工程从 SVN 新拉取或尚未编译 `Development Editor` 目标（缺少 `Binaries/Win64/<Project>Editor.target`）时，Cook 阶段会直接报错：

> `System.IO.FileNotFoundException: Could not find file '...\Binaries\Win64\<Project>Editor.target'`

因此，作为构建自动化流水线的第一步，本次计划在「OSS 发布管理」中新增：
1. **「编译工程 (Editor)」** 独立按钮，支持一键无头编译当前工程的 Editor 目标（实时流式日志、可取消）；
2. **「MSVC 工具链」** 下拉选择器，支持**按引擎规则自动选择**（与「引擎管理」「工程管理」共用同一套规则），也支持**手动选择本机已安装的任意 MSVC 版本**（兼容 VS 2019 / VS 2022 / VS 2026）。

---

## 2. 架构约束核对（遵循 `AGENTS.md`）

- 改动严格限定在 `plugins/oss_publisher/`、`plugins/engine_manager/toolchains.py`（仅向后兼容扩展 VS 2026 目录探测）与 `tests/` 目录内，不修改主程序 `launcher/`。
- 复用 `oss_publisher` 现有的 `QProcess` 后台工作进程（`worker.py`）与 JSONL 事件流协议，不阻塞 GUI 主线程，日志自动输出至右侧日志 CMD 面板并写入任务日志目录。
- 工具链探测与引擎规则统一复用 `plugins/engine_manager/toolchains.py`，确保各插件间 MSVC 探测与规则一致。
- 预设新增字段 `msvc_version` 保持向后兼容（旧预设缺省为空字符串，表示“自动推荐”）。
- 所有 Python 测试与验证使用项目 `.conda` 环境执行。

---

## 3. 详细技术方案

### 3.1 工具链探测增强：`plugins/engine_manager/toolchains.py`

1. **兼容 Visual Studio 2026 (`18`) 目录探测**：
   - `msvc_roots()` 中保留 `vswhere.exe` 与 `2019`、`2022` 扫描，同时补充扫描 `18` / `2026` 目录。
   - `discover_toolchains()` 中将父目录名映射到标准 UBT 编译器名：
     - `'2019'` → `'VisualStudio2019'`
     - `'2022'` → `'VisualStudio2022'`
     - `'18'` / `'2026'` → `'VisualStudio2026'`
   - 原有 `select_toolchain()` 与 `engine_policy()` 的全部规则与测试断言保持 100% 不变。

### 3.2 后台工具链发现：`plugins/oss_publisher/engine_resolver.py`

- 新增 `discover_toolchains_safe() -> list[dict]`，调用 `plugins.engine_manager.toolchains.discover_toolchains()` 并按版本号倒序排列（异常时返回空列表并在 `errors` 中记录，不阻断引擎发现）。
- 在 `engine_resolver.py discover` CLI 输出的 JSON 中新增 `toolchains` 字段，使「OSS 发布管理」在后台扫描引擎时一并获取本机 MSVC 列表，不卡顿主界面。

### 3.3 底层无头编译逻辑：`plugins/oss_publisher/packer/cooker.py`

新增数据结构与执行函数：

1. **`BuildRequest` / `BuildResult`**（dataclass）：
   - `BuildRequest` 字段：`project_root`、`engine_dir`（可选）、`platform`（默认 `"Win64"`）、`configuration`（默认 `"Development"`）、`target`（可选，留空自动探测 `Source/*.Target.cs` 中的 `TargetType.Editor` 目标）、`msvc_version`（默认 `""` 表示自动按引擎规则选择；支持 `"14.44.35228"` 或 `"VisualStudio2022|14.44.35228"` 格式手动指定）、`log_file`（可选，默认 `project_root / "build_editor.log"`）。
   - `BuildResult` 字段：`project_root`、`uproject`、`engine_dir`、`target`、`platform`、`configuration`、`compiler`、`msvc_version`、`command`、`exit_code`、`duration_sec`、`log_file`、`target_receipt`。
2. **目标探测与引擎版本解析**：
   - 扫描 `<project_root>/Source/*.Target.cs`（过滤 `/*...*/` 和 `//...` 注释），匹配 `Type = TargetType.Editor;` 提取 Editor 目标名：
     - 未找到（如纯蓝图工程）抛出 `PackError("未找到 C++ Editor 目标（纯蓝图工程无需编译 Editor）", "ERR_INVALID_ARGS")`；
     - 存在多个 Editor 目标且未指定 `target` 时列出全部候选名。
   - 复用 `_resolve_engine(root, request.engine_dir)` 解析引擎路径，并读取 `Engine/Build/Build.version` 获取引擎版本号（如 `5.7.4`）。
3. **MSVC 工具链选择**：
   - **自动模式**（`msvc_version` 为空）：调用 `select_toolchain(engine, engine_version)` 按引擎规则自动选择已验证工具链；
   - **手动模式**（`msvc_version` 非空）：从 `discover_toolchains()` 结果中精确匹配（支持 `compiler|version` 或 `version`/`family` 匹配），匹配不到时抛出清晰的 `PackError(..., "ERR_TOOLCHAIN_NOT_FOUND")` 并列出本机可用工具链。
4. **UBT 命令构造与执行**：
   - 定位 UBT（优先旧版 `UnrealBuildTool.exe`，否则 `dotnet.exe` + `UnrealBuildTool.dll`）。
   - 命令参数（与 `plugins/project_manager/build.py` 对齐）：
     ```text
     <ubt_cmd...> <EditorTarget> Win64 Development -Project=<uproject> -WaitMutex -NoHotReloadFromIDE -UTF8Output -Compiler=<compiler> -CompilerVersion=<version> [-ToolchainVersion=<version>]
     ```
     （当引擎版本 `>= 5.4` 时附加 `-ToolchainVersion=<version>`）。
   - 启动前发送 `phase` 事件，并输出首行摘要（工程、引擎、目标、所选 MSVC 版本及选择依据），实时流式输出 stdout/stderr 到 `build_editor.log` 与右侧日志面板，支持 `cancel_event` 安全终止整个进程树。

### 3.4 后台 Worker 与预设存储：`plugins/oss_publisher/worker.py` & `config_store.py`

1. **`config_store.py`**：
   - `PRESET_FIELDS` 新增 `'msvc_version'`，`LOCAL_PACK_DEFAULTS` 新增 `'msvc_version': ''`（字符串类型校验）。
   - 导入/导出预设自动支持 `msvc_version`。
2. **`worker.py`**：
   - `execute()` 新增 `operation == 'build_editor'` 分支，校验 `project_root`，透传 `engine_dir`、`platform`、`configuration`、`target`、`msvc_version`、`log_file` 调用 `run_build_editor()`。

### 3.5 页面 UI 与交互：`plugins/oss_publisher/page.py`

1. **「本地打包」页新增「MSVC 工具链」下拉框**：
   - 位置：放在「Cook 配置档」下方，使用 `QComboBox`（`self.msvc_version`）。
   - 选项：首项为 `自动（按引擎规则推荐）`（data = `""`），其余项为后台扫描到的本机 MSVC 列表（例如 `VisualStudio2022 · MSVC 14.44.35228 (目录 14.44.35207)`，data = `"VisualStudio2022|14.44.35228"`）。
   - 点击「刷新引擎」时同步刷新 MSVC 工具链列表；切换/保存/导入/导出预设时自动读写 `msvc_version`；若预设中保存的 MSVC 版本当前未扫描到，仍保留显示项以免丢失配置。
2. **操作按钮区新增「编译工程 (Editor)」按钮**：
   - 在 `operation_buttons` 最前面新增 `('build_editor', '编译工程 (Editor)')`，形成 `编译工程 (Editor)` → `Cook 工程` → `构建运行时 (Build+Stage)` → `打包预览 (Dry-Run)` → ... 的自然流水线顺序，刚好填满 3 行 4 列 12 个格子（`取消任务` 仍在右下角 `(2, 3)`）。
3. **长任务超时、状态与错误引导**：
   - `WorkerJob.start()` 的 `long_operation` 加入 `'build_editor'`（2 小时超时）。
   - `run_operation()` 校验 `'build_editor'` 必填 `project_root`，并在 `params()` 中附带 `'msvc_version'`。
   - `_event()` 与 `_completed()` 展示编译完成摘要（目标名、MSVC 版本、耗时）。
   - 当 `cook` 或 `stage` 报错且日志中出现 `Editor.target` 缺失时，友好提示用户先点击「编译工程 (Editor)」。

### 3.6 自动化测试：`tests/test_oss_build_editor.py` & `tests/test_toolchains.py`

1. **`tests/test_toolchains.py`**：补充 VS 2026 (`18/Community/VC/Tools/MSVC/...`) 目录发现测试，验证识别为 `VisualStudio2026` 且原有全部测试通过。
2. **`tests/test_oss_build_editor.py`**：
   - Editor Target 解析测试（单目标、忽略注释、纯蓝图报错、多目标报错）；
   - 自动 MSVC 选择与手动指定 MSVC 选择（含 `VisualStudio2022|14.44.35228` 与 `VisualStudio2026|14.52.37029`）命令构造测试；
   - Mock UBT 子进程执行、日志写入、失败退出码 `ERR_BUILD_FAILED`、取消 `ERR_CANCELLED`；
   - `ConfigStore` 预设 `msvc_version` 持久化与兼容旧预设测试；
   - `OssPublisherPage` GUI 测试：验证「MSVC 工具链」下拉框填充与预设联动、「编译工程 (Editor)」按钮点击下发 `build_editor` 任务及完成状态展示。

---

## 4. 实施步骤

1. 扩展 `plugins/engine_manager/toolchains.py` 兼容 VS 2026 (`18`/`2026`) 探测。
2. 更新 `plugins/oss_publisher/engine_resolver.py` 在后台发现结果中附带 `toolchains`。
3. 在 `plugins/oss_publisher/packer/cooker.py` 实现 `BuildRequest`、`BuildResult` 与 `run_build_editor`。
4. 更新 `plugins/oss_publisher/config_store.py` 与 `plugins/oss_publisher/worker.py` 支持 `msvc_version` 预设与 `build_editor` 操作。
5. 更新 `plugins/oss_publisher/page.py` 增加「MSVC 工具链」下拉框与「编译工程 (Editor)」按钮及状态提示。
6. 编写并运行 `tests/test_oss_build_editor.py` 及全量 `tests/` 回归测试。

---

## 5. 验证清单

- [ ] 「OSS 发布管理」→「本地打包」中显示「MSVC 工具链」下拉框，默认「自动（按引擎规则推荐）」，并列出本机已安装的 VS 2019 / 2022 / 2026 MSVC 版本，且随预设保存/恢复。
- [ ] 操作按钮区整齐显示「编译工程 (Editor)」按钮，点击后右侧日志实时输出所选 MSVC 版本与 UBT 编译日志，支持中途取消。
- [ ] 从 SVN 新拉取的工程点击「编译工程 (Editor)」成功后，紧接着点击「构建运行时 (Build+Stage)」或「Cook 工程」可正常通过。
- [ ] `tests/test_oss_build_editor.py`、`tests/test_toolchains.py` 及项目既有 `tests/` 全部通过。
