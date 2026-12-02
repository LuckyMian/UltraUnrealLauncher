# 开发计划：「OSS 发布管理」支持 UE 5 多进程 Cook 加速（Multiprocess Cook）

## 1. 需求背景与问题诊断

在 `i7-13700KF（16 核 24 线程）+ 64 GB 内存 + UE 5.7.4` 环境下通过「OSS 发布管理」执行 `Cook 工程` 时，用户反馈 CPU 与内存均未跑满、整体表现接近单线程。

结合实测日志（`worker.log`）与 `plugins/oss_publisher/packer/cooker.py` 分析，确认核心原因如下：

1. **当前为单进程 Cook（主要原因）**：
   - `cooker.py` 当前构造的命令为：
     ```text
     RunUAT.bat BuildCookRun -project=... -noP4 -platform=Win64 -clientconfig=Shipping -cook -skipstage -NoCompileEditor -unattended -utf8output -iostore -iterate
     ```
   - 该命令仅拉起单个 `UnrealEditor-Cmd.exe -run=Cook` 进程。虽然着色器编译本身会启用多 Worker（日志显示 `Using 21 local workers for shader compilation`），但 **Cook 主循环（资产加载、依赖分析、蓝图/关卡序列化与落盘）在单个进程内主要由 GameThread 串行驱动**，一旦 Shader 命中 DDC/Zen 缓存，24 线程 CPU 占用率往往停留在 10%～25%，64 GB 内存也远未利用。
   - UE 5.3+（含本机 UE 5.7.4）原生支持 **Multiprocess Cook**，可通过 UAT 参数 `-AdditionalCookerOptions=-CookProcessCount=<N>` 启动多个 Cook Worker 进程并行处理资产包。
2. **冷启动与磁盘 I/O 附加瓶颈（辅助优化与提示）**：
   - 引擎启动后前约 1 分钟处于 `.ini` 加载、ZenServer 启动与默认网格初始化阶段，本身以串行为主；
   - 当工程所在磁盘未开启 NTFS USN Journal 时（日志提示 `NTFS Journal is not active for volume ...`），UE 每次都无法复用 `AssetDiscovery` 缓存，拖慢扫描速度，可在日志摘要中给出一次性友好提示。

因此，本次计划在「OSS 发布管理」中增加**多进程 Cook 并发配置与自动推荐机制**，在不改变现有单进程安全回退能力的前提下，充分利用多核 CPU 与大内存硬件缩短 Cook 耗时。

---

## 2. 架构约束核对（遵循 `AGENTS.md`）

- 改动严格限定在 `plugins/oss_publisher/` 与 `tests/` 目录内，**不修改主程序 `launcher/`**。
- 复用 `oss_publisher` 现有的 `QProcess` 后台工作进程（`worker.py`）、JSONL 事件流协议与右侧日志 CMD 面板，不阻塞 GUI 主线程。
- 新增 `QSpinBox` 控件自动受主程序全局滚轮防护（`launcher/input_guards.py`）保护，无需重复编写拦截逻辑。
- 预设新增字段 `cook_process_count` 保持向后兼容（旧预设缺省为 `0`，表示“自动按硬件与引擎版本推荐”）。
- 不引入任何第三方依赖，硬件内存探测使用 Python 标准库（Windows `ctypes` 调用 `GlobalMemoryStatusEx`，其他平台安全回退）。
- 所有 Python 测试与验证均使用项目 `.conda` 环境执行。

---

## 3. 详细技术方案

### 3.1 硬件探测与多进程推荐策略：`plugins/oss_publisher/packer/cooker.py`

新增轻量级辅助函数 `recommend_cook_process_count(engine_version: str = "", total_memory_gb: float | None = None, cpu_count: int | None = None) -> tuple[int, str]`，返回 `(推荐进程数, 推荐依据说明)`：

1. **引擎版本门禁**：
   - 解析 `engine_version`（复用 `_engine_version()`，如 `5.7.4`）；
   - 若引擎版本 `< 5.3`（或无法解析为 UE 5.3+），自动回退为 `1`（单进程），不传递 `-CookProcessCount`，避免旧引擎出现不支持参数或稳定性问题。
2. **内存与 CPU 保守上限**（每个 Cook Worker 进程通常额外占用 4～8 GB 内存，且需为操作系统、ZenServer 及 ShaderCompileWorker 预留空间）：
   - 内存上限：
     - `< 24 GB` → `1`
     - `24 GB ～ 47 GB` → `2`
     - `48 GB ～ 95 GB` → `4`（例如 64 GB 内存默认推荐 `4`，兼顾速度与稳定性，用户可手动调至 `6`）
     - `>= 96 GB` → `6`
   - CPU 上限：`max(1, cpu_count // 4)`（如 24 线程为 `6`，16 线程为 `4`，8 线程为 `2`）。
   - 最终推荐值：`min(内存上限, CPU 上限)`，并限制在 `[1, 8]` 之间。
3. **有效进程数解析**：
   - `cook_process_count == 0`：采用 `recommend_cook_process_count(...)` 计算的推荐值；
   - `cook_process_count == 1`：强制单进程，不传递 `-CookProcessCount`；
   - `2 <= cook_process_count <= 16`：按用户指定值生效（若检测到引擎版本 `< 5.3`，在日志中输出 WARNING 并仍允许或提示风险，具体实现时默认给出明确警告日志）。

### 3.2 `CookRequest` / `StageRequest` 与命令构造：`plugins/oss_publisher/packer/cooker.py`

1. **数据结构扩展**：
   - `CookRequest` 新增 `cook_process_count: int = 0`；
   - `CookResult` 新增 `cook_process_count: int = 1`（记录本次实际生效的进程数）；
   - `StageRequest` 新增 `cook_process_count: int = 0`（当 `skip_cook=False` 需要随 Stage 一起 Cook 时同步生效）；
   - `StageResult` 新增 `cook_process_count: int = 1`。
2. **`BuildCookRun` 参数追加**：
   - 当实际生效的 `effective_count > 1` 且处于 Cook 路径（`run_cook`，或 `run_stage` 且 `not skip_cook`）时，向 `command` 追加：
     ```python
     f"-AdditionalCookerOptions=-CookProcessCount={effective_count}"
     ```
   - **Windows `RunUAT.bat` 传参兼容性核验**：实测确认 `RunUAT.bat`（批处理脚本）解析含 `=` 的参数时是否需要外层引号或直接传递；实现阶段需在真实 `RunUAT.bat` 环境下验证子进程 `UnrealEditor-Cmd.exe` 命令行确实包含 `-CookProcessCount=<N>`。
3. **启动摘要与性能提示**：
   - 启动 `run_cook` 前发送一条 `INFO` 摘要日志，展示本次实际生效的 Cook 进程数及来源（自动推荐 / 手动指定）。
   - 流式读取输出时，若首次匹配到 `NTFS Journal is not active for volume`，额外向日志输出一条中文优化提示（建议管理员执行 `fsutil usn createJournal <盘符>: m=0x40000000` 以启用 `AssetDiscovery` 缓存），不中断正常流程。

### 3.3 预设存储、后台 Worker 与 CLI 透传

1. **`plugins/oss_publisher/config_store.py`**：
   - `PRESET_FIELDS` 新增 `'cook_process_count'`；
   - `LOCAL_PACK_DEFAULTS` 新增 `'cook_process_count': 0`；
   - `ConfigStore._clean()` 校验 `cook_process_count` 为整数且范围在 `0 <= value <= 16`（旧预设缺省该字段时自动回退为 `0`）。
2. **`plugins/oss_publisher/worker.py`**：
   - `_normal_params()` 将 `'cook_process_count'` 加入整数校验列表，并校验范围 `0..16`；
   - `execute()` 中 `operation == 'cook'` 与 `operation == 'stage'` 分支均透传 `cook_process_count=params.get('cook_process_count', 0)`。
3. **`plugins/oss_publisher/cli.py`**：
   - `cook` 与 `stage` 子命令新增 `--cook-process-count`（`type=int, default=0`，帮助文案说明 `0=自动推荐，1=单进程，2-16=多进程 Cook Worker 数`）。

### 3.4 页面 UI 与交互：`plugins/oss_publisher/page.py`

1. **「本地打包」表单新增「Cook 并发进程数」控件**：
   - 位置：放在「Cook 配置档」下方、「MSVC 工具链」上方（或紧邻「Cook 配置档」）；
   - 控件：`QSpinBox`（`self.cook_process_count`），范围 `0`～`16`，默认值 `0`，设置 `setSpecialValueText('自动（按硬件与引擎推荐）')`；
   - 提示文案（`setToolTip`）：说明 `0 = 自动推荐（当前本机 UE 5.3+ 推荐值：N），1 = 单进程（兼容排错），2～16 = 多进程 Cook Worker 数量（每个进程约额外占用 4～8 GB 内存，建议 64 GB 内存设为 4～6）`。
2. **预设与任务参数联动**：
   - `current_preset()`、`_apply_preset()`、`params()` 完整读写 `cook_process_count`；
   - 导入/导出预设自动包含 `cook_process_count`；
   - Cook 完成后状态摘要中附带本次使用的进程数与耗时。

### 3.5 自动化测试：`tests/test_oss_multiprocess_cook.py`

1. **推荐策略单元测试**：
   - 验证不同内存（16 GB / 32 GB / 64 GB / 128 GB）、CPU 核数（8 / 16 / 24 线程）及引擎版本（`5.2.1` vs `5.3.0` vs `5.7.4`）的推荐结果。
2. **命令构造与执行测试**：
   - `cook_process_count=1` 时不附加 `-AdditionalCookerOptions`；
   - `cook_process_count=4` 时附加 `-AdditionalCookerOptions=-CookProcessCount=4`；
   - `cook_process_count=0` 时按模拟硬件与引擎版本自动决定是否附加；
   - `run_stage` 在 `skip_cook=True` 时不附加，在 `skip_cook=False` 且进程数 `> 1` 时正确附加；
   - 日志出现 `NTFS Journal is not active` 时触发一次性中文优化提示。
3. **预设、CLI 与 GUI 集成测试**：
   - `ConfigStore` 读写 `cook_process_count`、边界校验（`-1` / `17` / 字符串报错）及旧预设向后兼容；
   - `cli.py` 解析 `--cook-process-count`；
   - `OssPublisherPage` 控件默认值、预设切换回填及下发 `cook` 任务参数校验。

---

## 4. 实施步骤

1. 在 `plugins/oss_publisher/packer/cooker.py` 实现本机内存探测、`recommend_cook_process_count()`、请求/结果字段扩展及 `BuildCookRun` 参数构造与日志提示。
2. 更新 `plugins/oss_publisher/config_store.py`、`plugins/oss_publisher/worker.py` 与 `plugins/oss_publisher/cli.py`，打通 `cook_process_count` 参数校验、持久化与 CLI 支持。
3. 更新 `plugins/oss_publisher/page.py`，在「本地打包」页加入「Cook 并发进程数」配置项并接入预设与任务参数。
4. 在本机 UE 5.7.4 上验证 `RunUAT.bat` 传参后 `UnrealEditor-Cmd.exe` 实际收到的 `-CookProcessCount` 命令行。
5. 编写并运行 `tests/test_oss_multiprocess_cook.py` 及项目全量 `tests/` 回归测试。

---

## 5. 验证清单

- [ ] 「OSS 发布管理」→「本地打包」中显示「Cook 并发进程数」输入框，默认显示「自动（按硬件与引擎推荐）」，鼠标滚轮不会误改数值，预设保存/切换/导入/导出正常。
- [ ] 在 UE 5.7.4 + 64 GB 内存机器上执行「Cook 工程」时，日志首行输出实际生效的并发进程数（自动模式下为 4），且 `UnrealEditor-Cmd.exe` 命令行中正确携带 `-CookProcessCount=4`。
- [ ] 手动设为 `1` 时回退为传统单进程 Cook，命令行不含 `-CookProcessCount`。
- [ ] `tests/test_oss_multiprocess_cook.py` 及项目既有 `tests/` 全部通过。
