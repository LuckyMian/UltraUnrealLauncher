# 开发计划：主窗口布局与右侧日志面板宽度持久化

## 1. 问题背景与需求目标

当前 `LauncherWindow`（`launcher/window.py`）在每次启动时均硬编码默认尺寸与右侧日志面板宽度：

- 主窗口默认大小固定为 `1280 × 680`（未保存窗口位置、宽高及最大化状态）；
- 右侧日志 CMD 面板默认展开且宽度固定为 `360px`（`self._log_panel_width = 360`）；
- 拖动 `QSplitter` 调整右侧日志面板宽度后，未监听 `splitterMoved` 同步记录，且关闭窗口时未将布局状态持久化到磁盘。

**本次需求目标**：
1. 用户调整主窗口大小、位置或最大化状态后，重启启动器自动恢复上次布局。
2. 用户拖动右侧日志 CMD 面板宽度、或将其收起/展开后，重启启动器自动恢复上次的展开状态与宽度。
3. 异常场景自动兜底：多显示器拔掉副屏、分辨率变化、配置文件缺失或损坏时，安全回退到可见区域或默认值，绝不出现窗口跑到屏幕外或界面卡死的问题。

---

## 2. 架构约束核对（遵循 `AGENTS.md`）

- **职责边界**：窗口几何与共享右侧日志面板属于主程序外壳基础设施，全部收敛在 `launcher/` 目录内，不涉及也不硬编码任何业务插件。
- **持久化位置**：与 `launcher/theme.py` 保持一致，写入 `%LOCALAPPDATA%/UltraUnrealLauncher/window_layout.json`，不污染 Git 仓库；同时支持构造函数注入自定义存储路径，便于自动化测试隔离。
- **原子写入**：统一使用 `QSaveFile` 原子保存，避免异常退出导致 JSON 半截损坏。

---

## 3. 详细模块设计

### 3.1 新增布局状态管理模块：`launcher/layout_state.py`

- **数据模型 `WindowLayoutConfig`**（`@dataclass`）：
  - `width: int = 1280`：正常（非最大化）状态下的窗口宽度（限制下限 `>= 860`）。
  - `height: int = 680`：正常（非最大化）状态下的窗口高度（限制下限 `>= 480`）。
  - `x: int | None = None`、`y: int | None = None`：正常状态下的窗口左上角坐标（`None` 表示交由系统默认居中/排布）。
  - `maximized: bool = False`：关闭时主窗口是否处于最大化状态。
  - `log_panel_expanded: bool = True`：右侧日志 CMD 面板是否展开。
  - `log_panel_width: int = 360`：右侧日志 CMD 面板展开时的宽度（限制下限 `>= 280`）。
- **容错与清洗**：
  - `from_dict(value)` 对缺失字段、非法类型、负数或越界值做安全钳制，保证任何脏数据都能平滑回退默认值。
- **屏幕可见性校验**：
  - 恢复窗口坐标 `(x, y, width, height)` 前，遍历 `QGuiApplication.screens()` 的 `availableGeometry()`：
    - 若目标窗口标题栏区域与任意屏幕可用区域无有效交集（例如上次在副屏，本次副屏已断开），则丢弃保存的 `(x, y)` 并将宽高钳制在主屏可用范围内，防止“窗口不可见”。
- **管理器 `WindowLayoutManager`**：
  - 默认存储路径：`%LOCALAPPDATA%/UltraUnrealLauncher/window_layout.json`；
  - `load() -> WindowLayoutConfig`：读取 JSON，失败或损坏时返回默认配置；
  - `save(config: WindowLayoutConfig) -> None`：使用 `QSaveFile` 原子写入 UTF-8 JSON；
  - `clamp_log_panel_width(width: int, splitter_width: int) -> int`：结合当前主窗口/分割器可用宽度，确保右侧面板至少 `280px`，且左侧业务页面区至少保留 `300px`。

### 3.2 主窗口集成：`launcher/window.py`

1. **初始化与依赖注入**：
   - `LauncherWindow.__init__(self, project_root: Path, layout_manager: WindowLayoutManager | None = None, persist_layout: bool = True)`：
     - 支持外部传入 `layout_manager` 与 `persist_layout`（默认 `True`），既不破坏现有调用方签名，又方便单元测试与 `--smoke-test` 隔离。
2. **实时记录右侧面板宽度**：
   - 连接 `self.splitter.splitterMoved` 信号到 `_on_splitter_moved`：当右侧日志面板处于展开状态且 `sizes[1] >= 280` 时，立即更新 `self._log_panel_width = sizes[1]`。
   - 优化 `_log_panel_state_changed(visible)`：
     - 收起前：若当前右侧宽度有效，保留到 `self._log_panel_width`；
     - 展开时：按 `clamp_log_panel_width(self._log_panel_width, self.splitter.width())` 计算左右分配宽度。
3. **启动恢复**：
   - 加载 `WindowLayoutConfig`：
     - 应用正常窗口宽高与（经屏幕可见性校验后的）位置；
     - 设置 `self._log_panel_width`；
     - 根据 `config.log_panel_expanded` 恢复右侧面板展开或收起状态，并设置 `QSplitter` 初始尺寸；
     - 若 `config.maximized` 为 `True`，标记待最大化状态，在首次显示时以最大化呈现（同时保留正常几何尺寸，便于点击“还原”时回到上次非最大化大小）。
   - 在首次 `showEvent` 中按当前真实 `splitter.width()` 再应用一次已保存的右侧栏宽度，避免 Qt 首次布局计算冲掉 `setSizes`。
4. **退出保存**：
   - 在 `closeEvent` 中采集当前状态并保存（当 `persist_layout=True` 时）：
     - 若窗口处于最大化状态，使用 `self.normalGeometry()` 记录还原尺寸与位置，并记录 `maximized=True`；
     - 否则使用 `self.geometry()` 记录当前尺寸与位置，并记录 `maximized=False`；
     - 若右侧面板当前展开且宽度有效，刷新 `self._log_panel_width`；
     - 写入 `window_layout.json`。

### 3.3 启动入口适配：`main.py`

- `--smoke-test` 模式下传入 `persist_layout=False`，避免冒烟测试改写用户本机已保存的窗口布局配置。
- 普通启动调用 `window.show_with_saved_state()`（或在 `LauncherWindow` 内部处理），保证最大化状态能平滑恢复。

---

## 4. 实施步骤

1. **步骤 1**：新增 `launcher/layout_state.py`，实现 `WindowLayoutConfig`、`WindowLayoutManager` 及屏幕可见性/宽度钳制逻辑。
2. **步骤 2**：修改 `launcher/window.py`，接入布局加载、首次显示对齐、`splitterMoved` 实时记录及 `closeEvent` 持久化保存。
3. **步骤 3**：微调 `main.py`，确保普通启动正确恢复最大化状态且 `--smoke-test` 不污染用户本机布局文件。
4. **步骤 4**：新增自动化测试 `tests/test_window_layout.py`，覆盖持久化读写、损坏回退、屏幕越界保护、右侧日志栏宽度拖拽/收起重启恢复、最大化状态恢复等场景。
5. **步骤 5**：运行全量 `unittest` 与 `run.ps1 -SmokeTest` 完成回归验证。

---

## 5. 验证清单

- [ ] 调整主窗口宽高与位置后关闭并重启，窗口自动恢复到上次尺寸与位置。
- [ ] 最大化主窗口后关闭并重启，窗口自动最大化；点击“还原”按钮回到上次正常尺寸。
- [ ] 拖动右侧日志 CMD 面板宽度后直接关闭重启，右侧面板保持上次拖拽宽度。
- [ ] 收起右侧日志面板后关闭重启，重启后保持收起状态；再点击“展开日志”时恢复上次拖拽宽度。
- [ ] 删除或损坏 `window_layout.json` 时，启动器平稳回退默认布局不报错。
- [ ] 现有全量单元测试与 GUI 冒烟测试全部通过。
