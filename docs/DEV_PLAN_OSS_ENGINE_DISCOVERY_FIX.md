# 开发计划：修复「OSS 发布管理」无法读取「引擎管理」已发现引擎的问题（BUG 修复）

## 1. 问题背景与根因分析

**现象**：
在另一台电脑上，「引擎管理」页面可以正常扫描并显示本机引擎（例如 `5.7.4` · `C:\Program Files\Epic Games\UE_5.7` · 状态 `可用`），但切换到「OSS 发布管理」页面时，「UE 引擎目录」下拉列表为空，提示：
> `未匹配到 UE 5.7 引擎；可从下拉列表选择或点击「浏览…」手动设置。`

**已复现的根因（共 4 处）**：

1. **核心原因 — 子进程缺少项目根路径导致无法导入 `engine_manager`**：
   - `plugins/oss_publisher/page.py`（`_refresh_engines`）直接以脚本方式启动后台进程：
     `python plugins/oss_publisher/engine_resolver.py discover`。
   - 直接运行脚本时，Python 仅将脚本所在目录 `plugins/oss_publisher` 放入 `sys.path[0]`，并未包含项目根目录。
   - `plugins/oss_publisher/engine_resolver.py` 第 99 行执行 `from plugins.engine_manager.discovery import scan_engines` 时必然抛出 `ModuleNotFoundError: No module named 'plugins'`，因此**自动扫描逻辑完全失效**（本机命令行直接运行已 100% 复现：`{"engines": [], "errors": ["No module named 'plugins'"]}`）。
   - 之所以在部分开发机上看起来“正常”，是因为那些机器恰好在注册表 `HKLM\SOFTWARE\EpicGames\Unreal Engine\<版本>` 或手动路径配置 `engines.json` 中存在记录，绕过了 `scan_engines()`；而在另一台通过 Epic 目录扫描、`LauncherInstalled.dat` 或 `HKCU` 注册表发现引擎的电脑上就会彻底读不到。

2. **次生隐患 — Windows 中文环境下的编码不匹配**：
   - `plugins/oss_publisher/engine_resolver.py` 的 `main()` 使用 `json.dumps(..., ensure_ascii=False)` 输出结果，而 `page.py` 启动 `self._engine_process` 时未设置 `PYTHONUTF8=1`（而 `WorkerJob.start()` 中已设置）。
   - 一旦修复根因 1，`scan_engines()` 返回的引擎记录中包含中文来源字段（如 `"安装目录扫描"`、`"Epic 安装记录"`、`"UE 注册路径"`）。在 Windows 默认 GBK（cp936）环境下，子进程 stdout 会输出 GBK 字节，而 `page.py` 按 `utf-8` 解码将抛出 `UnicodeDecodeError`，导致扫描结果再次被丢弃。

3. **诊断提示被覆盖**：
   - `page.py` 的 `_engine_discovery_finished()` 在发现错误或解码失败后，仍然调用了 `self._match_project_engine()`，将原本的错误提示直接覆盖为 `未匹配到 UE 5.7 引擎；可从下拉列表选择或点击「浏览…」手动设置。`，掩盖了底层扫描失败的真实原因。

4. **注册表直查分支不完整**：
   - `engine_resolver.py` 的 `_registered_engine()` 仅查询 `HKCU\SOFTWARE\Epic Games\Unreal Engine\Builds` 与 `HKLM\SOFTWARE\EpicGames\Unreal Engine\{association}`，缺少 `HKCU\SOFTWARE\EpicGames\Unreal Engine\{association}`（而 `plugins/engine_manager/discovery.py` 同时查询 `HKLM` 和 `HKCU`）。

---

## 2. 架构约束核对（遵循 `AGENTS.md`）

- 所有改动均局限在 `plugins/oss_publisher/` 与 `tests/` 目录内，不修改主程序 `launcher/`。
- 保持 `oss_publisher` 对 `engine_manager` 的只读集成边界不变，不改动「引擎管理」的存储格式与扫描逻辑。
- 所有 Python 测试与验证使用项目 `.conda` 环境执行。

---

## 3. 详细修复方案

### 3.1 修复 `plugins/oss_publisher/engine_resolver.py`
1. **注入项目根目录到 `sys.path`**：
   - 与 `plugins/oss_publisher/worker.py` 保持一致，在文件顶部加入：
     ```python
     if __package__ in (None, ""):
         project_root = str(Path(__file__).resolve().parents[2])
         if project_root not in sys.path:
             sys.path.insert(0, project_root)
     ```
2. **CLI 输出使用 ASCII 安全 JSON**：
   - `main()` 中 `json.dumps(..., ensure_ascii=True)`（与 `plugins/engine_manager/worker.py` 及 `discovery.py` 保持一致），彻底避免 Windows 终端编码导致的 `UnicodeDecodeError`。
3. **补齐 `_registered_engine()` 注册表查询范围**：
   - 增加 `HKCU\SOFTWARE\EpicGames\Unreal Engine\{association}` 探测项，与 `engine_manager/discovery.py` 保持一致。

### 3.2 修复 `plugins/oss_publisher/page.py`
1. **后台扫描进程显式配置 UTF-8 与工作目录**：
   - 在 `_refresh_engines()` 中为 `self._engine_process` 设置 `PYTHONUTF8=1` 环境变量，并将工作目录设为 `str(self.context.project_root)`，进一步提升子进程环境一致性。
2. **保留扫描错误提示且避免重复匹配**：
   - 在 `_engine_discovery_finished()` 中：
     - 解析成功后调用 `_set_engine_rows(...)`（内部会自动匹配当前工程）；
     - 若发现 `errors` 且未扫描到任何引擎，或 JSON 解析失败，保留明确的错误状态提示（同时在无工程或未匹配时不被空白匹配文案覆盖），并在日志中记录错误方便排查。

### 3.3 新增自动化回归测试 `tests/test_oss_engine_resolver.py`
1. **子进程直接调用测试**：使用 `.conda` Python 以无 `PYTHONPATH`、非项目根工作目录的方式直接执行 `plugins/oss_publisher/engine_resolver.py discover`，验证退出码为 0、输出为合法 UTF-8 JSON、且 `errors` 中不再出现 `No module named 'plugins'`。
2. **中文字符与 GBK 编码兼容性测试**：验证 `ensure_ascii=True` 输出中文来源/路径时按 UTF-8 解码无异常。
3. **工程版本匹配测试**：验证 `EngineAssociation="5.7"` 能正确匹配发现列表中的 `5.7.4` 引擎，以及 `OssPublisherPage._engine_discovery_finished()` 能正确填充下拉列表并自动选中匹配引擎。

---

## 4. 实施步骤

1. 修改 `plugins/oss_publisher/engine_resolver.py`（补齐 `sys.path`、`ensure_ascii=True`、补齐 `HKCU` 注册表探测）。
2. 修改 `plugins/oss_publisher/page.py`（为 `_engine_process` 配置 `PYTHONUTF8=1` 与工作目录，优化 `_engine_discovery_finished` 错误展示）。
3. 新增单元测试 `tests/test_oss_engine_resolver.py`。
4. 在 `.conda` 环境下运行新增测试及全量 `tests/` 回归测试，并验证命令行与 GUI 扫描结果一致。

---

## 5. 验证清单

- [x] 直接运行 `.conda\python.exe plugins\oss_publisher\engine_resolver.py discover`（无论当前工作目录在哪）返回与「引擎管理」一致的引擎列表，且无 `No module named 'plugins'` 错误。
- [x] 在「OSS 发布管理」页面点击「刷新引擎」或打开页面后，「UE 引擎目录」下拉框能列出本机所有已发现引擎，并自动匹配当前工程对应的 UE 版本（如 `5.7` → `5.7.4`）。
- [x] `tests/test_oss_engine_resolver.py` 及项目既有测试全部通过。
