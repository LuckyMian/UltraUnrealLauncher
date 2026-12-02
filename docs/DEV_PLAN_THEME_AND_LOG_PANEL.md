# 开发计划：外观设置插件与右侧可折叠三色日志 CMD 面板

## 1. 需求目标

1. **新增「外观设置」插件**：支持用户可视化设置 Ultra Unreal Launcher (UUL) 的**皮肤（预设主题）**、**全局字体与字号**、**主背景色**，实时生效并持久化到本机配置。
2. **右侧整列可折叠日志 CMD 面板**：
   - 将所有页面的日志 CMD 输出统一整合到主窗口**最右侧整列**；
   - 支持**一键收回（折叠）与展开**，展开时支持鼠标拖动调节宽度；
   - CMD 窗口中 `ERROR`、`WARNING`、`LOG` 严格按 **红色、黄色、白色** 三色区分显示。

---

## 2. 架构约束核对（遵循 `AGENTS.md`）

- **微内核解耦**：主程序 `launcher/` 仅提供通用基础设施（窗口外壳、主题引擎、右侧日志面板、插件接口），**不硬编码任何具体业务插件**。
- **插件化交付**：外观设置功能作为独立插件放在 `plugins/appearance_settings/`，由 `PluginManager` 启动时自动发现；删除该插件不影响主程序启动与主题默认渲染。
- **表格列宽约定**：涉及的所有表格（如有）均使用 `QHeaderView.Interactive`。
- **数据持久化位置**：本机用户配置写入 `%LOCALAPPDATA%/UltraUnrealLauncher/`，不污染 Git 仓库。

---

## 3. 详细模块设计

### 3.1 通用主题引擎：`launcher/theme.py`

- **数据模型 `ThemeConfig`**：
  - `preset: str`：内置皮肤预设 ID，提供 4 套开箱即用的皮肤：
    - `midnight`：深空暗蓝（保留当前默认配色）
    - `obsidian`：极夜纯黑
    - `nord`：北欧冷灰
    - `daylight`：明亮浅灰
  - `font_family: str`：全局 UI 字体（默认 `Microsoft YaHei UI`）。
  - `font_size: int`：全局 UI 字号（默认 `14`，允许范围 `11–20`）。
  - `background_color: str`：主背景色十六进制值（空字符串表示跟随预设；指定自定义颜色时自动计算次级面板色、边框色与高对比度文字色，避免浅底白字或深底黑字）。
- **样式表生成 `build_stylesheet(config)`**：
  - 统一生成覆盖 `QMainWindow`、`QWidget`、`QDialog`、`QTableWidget`、`QHeaderView::section`、`QTabWidget`、`QTabBar`、`QProgressBar`、`QPushButton`（含 `:disabled`）、`QLineEdit`、`QComboBox`、`QSpinBox`、`QPlainTextEdit`、`QListWidget`、`QSplitter`、`QStatusBar` 的完整 QSS。
  - 样式作用于 `QApplication` 级别，确保主窗口及所有子对话框实时联动。
- **配置持久化**：
  - 存储于 `%LOCALAPPDATA%/UltraUnrealLauncher/appearance.json`，使用 `QSaveFile` 原子保存；读取失败或损坏时自动回退默认主题。

### 3.2 右侧三色日志 CMD 面板：`launcher/log_panel.py`

- **三色配色规范**：
  - `ERROR`：**红色**（`#ff5c5c`）
  - `WARNING`：**黄色**（`#f5c542`）
  - `LOG`（普通日志 / INFO / DEBUG）：**白色**（`#f0f4f8`）
- **日志区独立终端底色**：
  - 通过 `objectName="cmdLogView"` 为 CMD 文本区固定深色终端背景（`#0f131a`）与等宽字体（`Consolas`），确保即使用户切换到浅色皮肤，红/黄/白三色日志依然高对比、清晰可读。
- **智能级别识别 `detect_log_level(line, explicit_level=None)`**：
  - 优先使用调用方显式传入的级别（`ERROR` / `WARNING` / `LOG`）。
  - 对未标注级别的原始命令行输出（UE UBT/UAT/UnrealPak/PowerShell 等），基于正则自动判定：
    - 识别 `Error:`、`Log...: Error:`、`error C\d+`、`error LNK\d+`、`ERR_`、`[ERROR]`、`Traceback`、`Exception:` 等为 `ERROR`（排除 `0 Error(s)` 等汇总误判）。
    - 识别 `Warning:`、`Log...: Warning:`、`warning C\d+`、`[WARN]`、`[WARNING]` 等为 `WARNING`（排除 `0 Warning(s)` 误判）。
    - 其余全部归为 `LOG`。
- **可复用控件 `ColorLogView` 与侧边容器 `LogDrawerPanel`**：
  - `ColorLogView`：基于 `QPlainTextEdit` + `QTextCharFormat`，支持最大行数限制（如 `10000` 行）防止内存暴涨，支持追加多行文本、一键清空、一键复制。
  - `LogDrawerPanel`：占据主窗口最右侧整列，包含：
    - 顶部操作栏：标题「日志终端」、错误/警告计数提示、「清空」「复制」「收起」按钮；
    - 折叠后右侧显示细窄竖向「展开日志」按钮条（并显示最新错误/警告计数），点击随时展开并恢复上次拖拽宽度。

### 3.3 插件公共接口扩展：`launcher/plugin_api.py`

在 `PluginContext` 上扩展通用能力（向后兼容现有插件）：

- **日志接口**：
  - `log_emitted = Signal(str, str, str)`（参数：`message, level, source`）
  - `log_cleared = Signal()`
  - `log_panel_requested = Signal(bool)`
  - 便捷方法：`append_log(text, level=None, source="")`、`log_info(...)`、`log_warning(...)`、`log_error(...)`、`clear_log()`、`set_log_panel_visible(visible)`。
- **主题接口**：
  - `theme_changed = Signal(object)`
  - 便捷方法：`get_theme()`、`apply_theme(config, save=True)`、`reset_theme()`。

### 3.4 主窗口外壳升级：`launcher/window.py`

- 启动时通过 `ThemeManager` 加载本机外观配置并应用到 `QApplication`。
- 将原 `[左侧边栏 | 中间页面栈]` 升级为 `[左侧边栏 | QSplitter(中间页面栈, 右侧日志 CMD 面板) | 折叠展开手柄条]`：
  - 右侧日志面板贯通整个主窗口高度（占整列）；
  - 支持用户拖动分割线调节日志栏宽度；
  - 支持点击按钮收回/展开，并记住折叠状态。
- 挂接轻量 `logging.Handler` 将主程序及插件的 Python 日志同步输出至右侧日志面板（退出时解绑清理）。

### 3.5 新增独立插件：`plugins/appearance_settings/`

- 入口 `plugins/appearance_settings/__init__.py`，提供 `create_plugin()`，菜单名「外观设置」。
- 界面功能：
  1. **皮肤预设**：选择预设皮肤，切换立即预览生效；
  2. **字体设置**：选择系统字体（`QFontComboBox`）与字号（`QSpinBox`）；
  3. **背景色设置**：颜色块预览 + Hex 输入 + 系统取色器（`QColorDialog`）+「跟随预设」按钮；
  4. **操作按钮**：「保存设置」「恢复默认」，并在右侧日志栏输出操作日志。

### 3.6 现有插件适配

1. **`plugins/oss_publisher/page.py`**：
   - 移除页面内硬编码的 `QTableWidget` / `QTabWidget` / `QProgressBar` 样式表（统一由 `launcher/theme.py` 控制）。
   - 将页面底部的旧 `self.log` 输出迁移至主窗口右侧日志 CMD 面板（`context.append_log(...)`），移除页面内冗余日志框，使主操作区更宽敞。
2. **`plugins/engine_manager/` 与 `plugins/project_manager/`**：
   - 页面级扫描/添加/移除/备份/还原等状态事件同步输出到右侧日志面板。
   - 独立编译弹窗（`build_dialog.py`）的日志输出接入三色高亮显示，同时将编译日志同步推送至主窗口右侧日志面板。
3. **`plugins/hardware_info/`、`plugins/debug_actions/`、`plugins/debug_info/`**：
   - 刷新及测试交互时向右侧日志面板输出示例日志，便于随时验证。

---

## 4. 实施步骤

1. **步骤 1**：实现 `launcher/theme.py`（主题模型、4 套皮肤预设、动态 QSS 生成器、原子持久化）。
2. **步骤 2**：实现 `launcher/log_panel.py`（日志级别识别器、`ColorLogView` 三色控件、`LogDrawerPanel` 可折叠右侧栏）。
3. **步骤 3**：扩展 `launcher/plugin_api.py` 与升级 `launcher/window.py`（接入主题服务、三列可折叠布局、日志桥接）。
4. **步骤 4**：新增 `plugins/appearance_settings/` 插件，完成皮肤、字体、背景色可视化配置页面。
5. **步骤 5**：改造 `plugins/oss_publisher/page.py` 等现有插件，移除硬编码样式并将日志接入右侧 CMD 面板与三色渲染。
6. **步骤 6**：编写单元测试与集成测试（`tests/test_theme_and_appearance.py`、`tests/test_log_panel.py`），运行全量 `unittest` 与 `run.ps1 -SmokeTest` 验证。

---

## 5. 验证清单

- [ ] 启动器加载「外观设置」插件无报错，主程序未硬编码该插件。
- [ ] 切换 4 套皮肤、更换字体与字号、自定义背景色时，主窗口与各插件页面（含表格、标签页、弹窗）实时生效，重启后配置保留。
- [ ] 右侧日志 CMD 面板占满右侧整列，支持拖动宽度、一键收回与展开。
- [ ] `ERROR`（红）、`WARNING`（黄）、`LOG`（白）三色区分清晰，含 `0 Error(s)` / `0 Warning(s)` 不误判。
- [ ] 全量单元测试 `& .\.conda\python.exe -m unittest discover -s tests -v` 全部通过。
- [ ] GUI 冒烟测试 `powershell -NoProfile -ExecutionPolicy Bypass -File .\run.ps1 -SmokeTest` 输出 `GUI smoke test: PASS`。
