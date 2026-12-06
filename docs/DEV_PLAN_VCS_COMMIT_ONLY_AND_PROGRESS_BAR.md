# 开发计划：SVN 仓库检查新增「仅提交」、日志置顶实时网速/剩余文件栏、修复满屏点号及根目录 `Build` 剔除

> **文档路径**：`docs/DEV_PLAN_VCS_COMMIT_ONLY_AND_PROGRESS_BAR.md`
> **状态**：已完成（Codex CLI 实施 + 主控 Review Gate 审核收尾 + 15 项单元测试/真实仓库端到端测试全部通过）
> **涉及模块**：
> - `plugins/vcs_manager/commit_dialog.py`
> - `plugins/vcs_manager/runner.py`
> - `plugins/vcs_manager/net_monitor.py`（新增，无第三方依赖）
> - `plugins/vcs_manager/log_pane.py`
> - `plugins/vcs_manager/svn_panel.py`
> - `plugins/vcs_manager/batch_plugins_dialog.py`
> - `ue_svn_ignore_v1.1.bat`
> - `tests/test_vcs_manager.py`

---

## 一、需求背景与问题根因

1. **「仓库检查 → 检查项目」需要支持「仅提交」**
   - 目前点击 **「检查项目」** 弹出提交确认框时，只有 `提交并继续拉取`、`跳过提交，直接拉取`、`取消本次检查` 三个选项，想只把本地改动提交上去（不紧接着拉取）时无法直接完成。
2. **提交/拉取时右侧日志满屏点 `.`，且缺少实时网速与剩余文件数**
   - **满屏 `.` 根因**：`svn commit` 在 `Transmitting file data ....` 阶段会不带换行符地逐字节输出 `.`（每个 `.` 代表 1 个文件正文已传输）。当前 `CommandRunner._on_stdout()` 每次收到字节块就立即 `emit` 一行，导致每个 `.` 都被 `ColorLogView` 渲染成单独一行，瞬间刷屏。
   - **进度不可见**：提交或拉取几百个大资产文件时，用户无法直观看到当前上传/下载网速以及还剩多少个文件未完成。
3. **根目录 `Build` / `build` 文件夹未被过滤脚本剔除**
   - `ue_svn_ignore_v1.1.bat` 目前根目录局部忽略仅包含 `Windows`、`Release`、`release`，未覆盖根目录 `Build` / `build`，导致该目录仍残留在版本控制与远端仓库中。

---

## 二、跨插件耦合检查

- 本次修改严格限定在 `plugins/vcs_manager/`、`ue_svn_ignore_v1.1.bat` 与 `tests/test_vcs_manager.py`。
- 不修改主程序 `launcher/`，不涉及 `plugins/oss_publisher/` 或其他业务插件，不新增跨插件 `import`。
- 表格列宽继续保持 `QHeaderView.Interactive`。

---

## 三、技术方案设计

### 1. 「检查项目」提交确认弹窗新增「仅提交」（`commit_dialog.py`、`svn_panel.py`、`batch_plugins_dialog.py`）
- 在 `CommitConfirmDialog` 新增常量 `ACTION_COMMIT_ONLY = "commit_only"` 与按钮 **`仅提交（不拉取）`**（位于 `提交并继续拉取` 右侧），复用同一套文件勾选与提交日志校验逻辑。
- 在 `SvnRepoDialog` 中记录 `self._skip_update_after_commit: bool`：
  - 选择 `提交并继续拉取`：`False`，提交成功后按原流程继续 `svn update`；
  - 选择 `仅提交（不拉取）`：`True`，提交成功后直接刷新本地状态与过滤规则并结束流程，不执行 `svn update`；若提交失败则按现有错误分类弹窗处理。
- 在 `BatchPluginsVcsDialog` 中同步兼容 `ACTION_COMMIT_ONLY`（仅提交当前插件后直接处理队列下一项，跳过该插件的 `svn update`）。

### 2. 修复满屏 `.` 输出（`runner.py`）
- 在 `CommandRunner` 中引入**按行缓冲**（`_stdout_line_buf`、`_stderr_line_buf`）：
  - 仅对完整的 `\n` 结尾行触发 `output_line.emit(line, level)`，结束时刷出残留缓冲；
  - 实时识别 `Transmitting file data ` 后的连续 `.` 流：统计新增 `.` 的数量并通过新增信号 `progress_chunk = Signal(str, int)`（如 `("transmit_dots", delta)`）上报，**不再**把单个 `.` 刷进日志正文；待该行最终收到换行（`done`）时，仅输出一条简洁日志（如 `文件数据传输完成（共 N 项）。`）。

### 3. 日志面板顶部「永远置顶」实时网速 + 剩余文件数状态条（`net_monitor.py`、`log_pane.py`、`svn_panel.py`、`batch_plugins_dialog.py`）
- **实时网速采样（`plugins/vcs_manager/net_monitor.py`）**：
  - 使用 Python 内置 `ctypes` 调用 Windows `iphlpapi.GetIfTable` 读取活跃物理网卡的 `dwInOctets` / `dwOutOctets`，按网卡 `dwIndex` 做 32 位无符号差分（防 4GB 回绕）计算实时上传/下载字节速率（`B/s` / `KB/s` / `MB/s`），零外部依赖，非 Windows 平台安全降级为 `—`。
- **永远置顶状态条（`VcsLogPane`）**：
  - 在 `VcsLogPane` 标题栏下方、`ColorLogView` 正上方放置一个固定高度的置顶状态条（`QLabel` / 紧凑卡片），不随日志滚动而移出视野；
  - 提供 `set_live_status(text: str, active: bool = False)` / `reset_live_status()` 接口；
  - 内置 500ms `QTimer` 周期刷新实时网速。
- **剩余文件数追踪**：
  - **`svn commit`**：已知勾选总数 `total = len(commit_files)`；实时解析 `Adding` / `Sending` / `Deleting` / `Replacing` 行计数 `staged`，以及 `Transmitting file data` 的 `.` 计数 `transmitted`，置顶栏实时展示：
    `正在提交 · 上传 12.4 MB/s · 剩余 142 / 393 项`（传输正文阶段显示已传输与剩余数）。
  - **`svn update`**：以前置 `svn status --show-updates` 统计的远端变更数 `total = len(remote_updates)` 为基准，实时解析 `svn update` 的 `U/A/D/G/C/R/E` 文件输出行计数 `done`，置顶栏实时展示：
    `正在拉取 · 下载 18.6 MB/s · 剩余 12 / 45 项`（若无前置总数则显示 `已拉取 X 项`）。
  - **`svn add`**：已知总数 `len(unversioned_files)`，实时解析 `A ` 输出行显示剩余数。

### 4. `ue_svn_ignore_v1.1.bat` 剔除根目录 `Build` / `build`（保持 GBK 编码）
- 在根目录局部 `svn:ignore` 写入段中新增 `Build` 与 `build`（与 `Windows`、`Release`、`release` 并列，不放入递归 `svn:global-ignores`，避免误伤 `Plugins` / `Source` 等子目录）；
- 在 `:COLLECT` 根目录检查中将 `findstr /i /x "Windows Release"` 更新为 `findstr /i /x "Windows Release Build"`，使 `/fix` 自动把根目录已入库或已 `A` 的 `Build` / `build` 移出版本控制（保留本地文件）。

---

## 四、任务拆分与验证标准

1. **T1（计划文档）**：编写本方案并更新 `SIMPLE_DEVDOC.MD`（已完成，待确认）。
2. **T2（底层能力）**：新增 `net_monitor.py`，升级 `runner.py` 行缓冲与传输点号计数信号，扩展 `log_pane.py` 永远置顶实时状态栏。
3. **T3（业务界面）**：升级 `commit_dialog.py` 增加 `仅提交（不拉取）`，接入 `svn_panel.py` 与 `batch_plugins_dialog.py` 的仅提交分支及提交/拉取实时网速与剩余文件追踪。
4. **T4（过滤脚本）**：以 GBK 编码更新 `ue_svn_ignore_v1.1.bat`，补充根目录 `Build` / `build` 忽略与 `/fix` 移出。
5. **T5（真实仓库端到端实测 + 全量单测）**：
   - 在 `tests/test_vcs_manager.py` 补充：`CommitConfirmDialog`「仅提交」按钮行为测试、`CommandRunner` 行缓冲与 `.` 过滤防刷屏测试、`net_monitor` 速率计算与格式化测试、`ue_svn_ignore_v1.1.bat` 真实临时 SVN 仓库剔除 `Build` 端到端测试；
   - 运行 `.conda\python.exe -m unittest tests.test_vcs_manager tests.test_plugins -v` 全部通过。
