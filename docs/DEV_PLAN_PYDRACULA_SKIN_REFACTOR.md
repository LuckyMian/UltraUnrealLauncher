# 需求分析、可行性分析与开发计划：基于 PyDracula 重构外观与皮肤体系

> 参考仓库：[Wanderson-Magalhaes/Modern_GUI_PyDracula_PySide6_or_PyQt6](https://github.com/Wanderson-Magalhaes/Modern_GUI_PyDracula_PySide6_or_PyQt6)
> 适用项目：Ultra Unreal Launcher（Python 3.12 + PySide6）

---

## 一、需求背景与旧版痛点分析

### 1.1 用户需求
1. 彻底重构现有的「外观设置」模块与全局主题引擎，解决旧版换肤效果不明显的问题。
2. 引入并套用 `Modern_GUI_PyDracula_PySide6_or_PyQt6` 的现代桌面视觉体系（壳层结构、图标资源与 QSS 样式体系）。
3. 将原本的「外观设置」插件升级为**PyDracula 风格皮肤选择中心**，支持在多种视觉反差鲜明的 PyDracula 风格皮肤之间一键切换、实时生效并持久化，同时保留良好的可扩展性（支持增减 `.qss` 皮肤包）。

### 1.2 为什么旧版「外观设置」效果不明显？（现状诊断）
经全面审查 `launcher/theme.py`、`launcher/window.py` 及全部 7 个插件代码，根因如下：

| 诊断维度 | 现状问题 | 视觉影响 |
| :--- | :--- | :--- |
| **QSS 覆盖面过窄** | `launcher/theme.py` 仅约 28 行基础样式，未定义 `QScrollBar`、`QCheckBox`、`QMenu`、`QScrollArea`、`QToolButton`、`QToolTip` 等常用控件 | 滚动条、复选框、右键菜单、悬浮提示仍停留在原生 Windows 粗糙样式，割裂感强 |
| **外壳仍是朴素原型** | `launcher/window.py` 使用原生标题栏 + 简单 `QListWidget` 侧边栏，无定制顶栏、无折叠动画侧边栏、无选中态左侧高亮条与统一底部状态栏 | 无论怎么改背景色，整体骨架依然像早期默认 Qt 工具，缺乏现代软件质感 |
| **预设色板趋同** | `midnight` / `obsidian` / `nord` 三套暗色预设仅微调了几个暗灰蓝 Hex 值，控件边框、圆角、阴影、层次完全一致 | 切换皮肤时“几乎看不出变化”，只有切到 `daylight` 才有明显色差 |
| **旧设置页交互单薄** | `plugins/appearance_settings/__init__.py` 仅为一个简单下拉框 + 手工输入背景色，缺少皮肤视觉预览 | 用户无法直观感知不同皮肤的风格差异 |

**有利条件（代码库现状扫描结果）**：
- 全项目 7 个插件中**几乎不存在硬编码内联 `setStyleSheet`**（仅 `plugins/oss_publisher/page.py` 存在 4 处状态文字颜色设置）。
- 全项目主要控件分布集中且规范：`QPushButton`（83）、`QLabel`（79）、`QTableWidget`（48）、`QLineEdit`（25）、`QPlainTextEdit`（16）、`QHeaderView`（13）、`QComboBox`（13）、`QDialog`（13）、`QListWidget`（8）、`QSpinBox`（8）、`QScrollArea`（5）、`QCheckBox`（5）、`QProgressBar`（4）、`QTabWidget`（3）、`QSplitter`（3）、`QMenu`（2）、`QToolButton`（2）。
- 这意味着**只要把主窗口外壳与全局 PyDracula QSS 体系做好，所有 7 个业务插件都会自动焕然一新，业务插件本身几乎无需大改**。

---

## 二、可行性分析

### 2.1 综合结论：**高度可行，推荐采用“架构嫁接 + 壳层对齐 + 完整皮肤包”方案**

不建议直接把 PyDracula 仓库的 `main.py` / `ui_main.py` 生搬硬套覆盖进本项目，而应将其**视觉体系、壳层容器规范、图标资源与 QSS 样式引擎**干净地融入 UUL 的微内核插件架构中。

### 2.2 关键维度评估

| 评估维度 | 结论 | 详细说明与应对策略 |
| :--- | :--- | :--- |
| **1. 框架兼容性（PySide6 vs PyQt6）** | **完全兼容（绿灯）** | 虽然需求中提到 PyQt6，但 `Modern_GUI_PyDracula_PySide6_or_PyQt6` 原生主分支正是基于 **PySide6** 开发的，与本项目 `.conda`（Python 3.12 + PySide6）**100% 匹配**，无需引入 PyQt6，避免双 Qt 绑定冲突与 GPL 协议风险。 |
| **2. 开源协议合规性** | **完全合规（绿灯）** | PyDracula 仓库采用 **MIT License**，允许免费用于个人及商业项目；集成时在相关模块头部与 `THIRD_PARTY_LICENSES` 中保留原作者 Wanderson M. Pimenta 的版权及 MIT 许可声明即可。 |
| **3. 微内核与插件架构兼容（`AGENTS.md`）** | **需结构适配（黄灯可控）** | PyDracula 原仓是 Qt Designer 生成的静态演示壳（左侧菜单写死 5 个按钮）。UUL 要求主程序 `launcher/` 不硬编码任何业务插件，必须动态扫描 `plugins/`，并保留首页卡片（`HomePage`）和右侧整列可折叠三色日志终端（`LogDrawerPanel`）。<br>**方案**：保留 `LauncherWindow` 的动态插件加载、首页与右侧日志栏架构，仅将主窗口外壳的布局容器和 `objectName` 对齐 PyDracula 规范（如 `#bgApp`、`#leftMenuBg`、`#topLogoInfo`、`#leftMenuFrame`、`#contentTopBg`、`#contentBottom`、`#pagesContainer`、`#bottomBar` 等），同时保留 `window.menu`、`window.pages`、`window.home`、`window.home_button`、`window.manager`、`window.statusBar()` 等公开属性以兼容全部现有自动化测试与 `--smoke-test`。 |
| **4. 皮肤数量与风格丰富度** | **需扩展皮肤包（关键点）** | **实测事实**：PyDracula 官方仓库 `themes/` 目录原生只自带 **2 套** `.qss`：`py_dracula_dark.qss`（经典暗紫吸血鬼）和 `py_dracula_light.qss`（明亮紫白）。且原版 `py_dracula_light.qss` 属于叠加在 `main.ui` 默认暗色样式之上的“差量补丁”，单独加载会遗漏部分通用控件规则。<br>**方案**：将每套皮肤做成**自包含、全控件覆盖的完整 `.qss` 文件**，首批内置 **6 套高辨识度 PyDracula 架构皮肤**（含官方原版 2 套 + 4 套同体系扩展皮肤），并支持扫描用户自定义 `.qss` 皮肤文件。 |
| **5. 图标资源（`:/icons/...`）** | **需本地化打包（黄灯可控）** | PyDracula QSS 依赖 `url(:/icons/images/icons/...)` 渲染复选框勾号、下拉箭头、窗口控制图标和侧边栏折叠图标。<br>**方案**：内置精简的 SVG/PNG 图标集并通过 Qt 资源（`pyside6-rcc` 编译为 `launcher/themes/resources_rc.py`）或运行时资源路径注册提供，确保离线环境零缺失、高分屏清晰锐利。 |
| **6. 无边框窗口 vs 系统原生标题栏** | **需明确交互边界（黄灯可控）** | PyDracula 的核心现代感很大程度来自**无边框圆角窗口 + 自定义顶部标题栏（拖动、双击最大化、最小化/最大化/关闭按钮）+ 边缘拖拽缩放（CustomGrip）**。但无边框窗口在 Windows 高 DPI、多屏贴靠和自动化测试中需要仔细处理边界。<br>**方案**：默认启用 PyDracula 自定义顶栏无边框壳层（最大化时自动去除外边距与阴影、支持四边缩放与拖动），并在外观设置中提供“使用系统原生标题栏”安全切换选项（同时兼容已规划的窗口位置/大小持久化机制）。 |
| **7. 右侧三色日志终端保护** | **必须显式隔离（绿灯）** | 无论切换到深色还是浅色 PyDracula 皮肤，`QPlainTextEdit#cmdLogView` 均固定为高对比深色终端底色与等宽字体，保证 `ERROR`（红）/ `WARNING`（黄）/ `LOG`（白）永远清晰可读。 |
| **8. 表格列宽约定（`AGENTS.md`）** | **完全兼容（绿灯）** | PyDracula QSS 仅定义 `QTableWidget` 与 `QHeaderView::section` 的颜色、边框与内边距，不修改任何表格的 `QHeaderView.Interactive` 行为。 |

---

## 三、目标视觉与皮肤体系设计

### 3.1 内置 PyDracula 风格皮肤清单（首批 6 套，高辨识度）

所有皮肤统一存放在 `launcher/themes/skins/` 目录，每个皮肤由「元数据清单（`manifest.json` 或皮肤头注释）+ 完整 `.qss` 样式表」组成，由主题引擎自动扫描发现：

| 皮肤 ID | 显示名称 | 风格类型 | 核心配色特征（主背景 / 侧栏 / 强调色） | 来源定位 |
| :--- | :--- | :--- | :--- | :--- |
| `py_dracula_dark` | **PyDracula Classic Dark（经典暗紫）** | 暗色 · 默认 | `#282a36` / `#21252b` / 粉紫 `#ff79c6` + `#bd93f9` | PyDracula 官方原版暗色复刻与全控件补全 |
| `py_dracula_light` | **PyDracula Classic Light（明亮紫白）** | 浅色 | `#f8f8f2` / `#6272a4` / 紫罗兰 `#bd93f9` + `#ff79c6` | PyDracula 官方原版亮色复刻与全控件补全 |
| `py_dracula_cyberpunk` | **PyDracula Cyberpunk（霓虹赛博）** | 暗色 | `#141622` / `#0e101a` / 霓虹青 `#00e5ff` + 玫红 `#ff2e97` | PyDracula 架构扩展风格 |
| `py_dracula_unreal` | **PyDracula Unreal Pro（虚幻专业灰）** | 暗色 | `#1e1e1e` / `#151515` / UE 蓝 `#0078d4` + 琥珀橙 `#f2994a` | 贴合 UE5 编辑器工作流风格 |
| `py_dracula_nord` | **PyDracula Nordic Frost（北欧极光）** | 暗色 | `#2e3440` / `#242933` / 冰蓝 `#88c0d0` + 极光绿 `#a3be8c` | 低疲劳柔和冷色调 |
| `py_dracula_emerald` | **PyDracula Emerald Slate（深林翡翠）** | 暗色 | `#16201e` / `#101816` / 翡翠绿 `#2ecc71` + 青碧 `#1abc9c` | 鲜明差异化绿色系 |

> **扩展能力**：同时支持用户自定义皮肤目录 `%LOCALAPPDATA%/UltraUnrealLauncher/skins/*.qss`。用户将网上下载或自行修改的 PyDracula `.qss` 放入该目录，点击「重新扫描皮肤」即可直接在界面中选用。

### 3.2 全控件 QSS 覆盖清单（彻底解决旧版“换肤不明显”）
每套 PyDracula 皮肤 `.qss` 均通过统一基础模板/完整样式表覆盖以下 18 类组件与状态：
1. **壳层容器**：`#bgApp`、`#leftMenuBg`、`#topLogoInfo`、`#leftMenuFrame`、`#contentTopBg`、`#rightButtons`、`#contentBottom`、`#pagesContainer`、`#bottomBar`
2. **导航与选中态**：侧边栏折叠按钮（`#toggleButton`）、首页按钮、插件列表项（含悬停与左侧 3~4px 强调色选中指示条）
3. **首页卡片**：`#moduleCard`（背景分层、边框、圆角、悬停高亮边框）
4. **按钮家族**：`QPushButton`（默认、`:hover`、`:pressed`、`:disabled`、主按钮/次按钮属性）、`QToolButton`
5. **数据表格（兼容交互列宽）**：`QTableWidget`（斑马纹、网格线、选中行高亮、角落按钮 `QTableCornerButton::section`）、`QHeaderView::section`
6. **输入与选择控件**：`QLineEdit`（聚焦边框高亮）、`QPlainTextEdit`、`QTextEdit`、`QSpinBox`、`QComboBox`、`QFontComboBox`（含下拉箭头与弹出列表 `QComboBox QAbstractItemView`）
7. **勾选与单选**：`QCheckBox`、`QRadioButton`（带 PyDracula 自定义圆角/勾号指示器）
8. **滚动条与滚动区**：`QScrollBar:vertical` / `QScrollBar:horizontal`（纤细圆角现代滚动条，隐藏冗余上下箭头）、`QScrollArea`
9. **标签页与进度条**：`QTabWidget::pane`、`QTabBar::tab`（选中顶/底强调线）、`QProgressBar` 与 `QProgressBar::chunk`
10. **弹窗、菜单与提示**：`QDialog`、`QMenu`、`QToolTip`、`QSplitter::handle`、`QStatusBar`
11. **日志终端隔离**：`QPlainTextEdit#cmdLogView` 固定终端配色与等宽字体，`LogDrawerPanel` 外框与按钮跟随当前皮肤。

---

## 四、详细架构与模块设计

### 4.1 目录规划

```text
launcher/
├── themes/                        # 【新增】PyDracula 主题与资源包
│   ├── __init__.py
│   ├── registry.py                # 皮肤元数据定义、内置 + 用户目录扫描发现
│   ├── icons/                     # 精简 SVG/PNG 图标（窗口控制、折叠、勾选、箭头等）
│   ├── resources.qrc              # Qt 资源清单（可编译为 resources_rc.py）
│   ├── resources_rc.py            # 编译后的 PySide6 资源模块
│   └── skins/                     # 内置 PyDracula 风格完整 QSS 皮肤包
│       ├── py_dracula_dark.qss
│       ├── py_dracula_light.qss
│       ├── py_dracula_cyberpunk.qss
│       ├── py_dracula_unreal.qss
│       ├── py_dracula_nord.qss
│       └── py_dracula_emerald.qss
├── custom_grips.py                # 【新增】移植自 PyDracula 的无边框窗口四边/四角缩放手柄（保留 MIT 署名）
├── theme.py                       # 【重构】ThemeConfig / SkinInfo / ThemeManager（加载 QSS、字体覆盖、持久化、旧配置迁移）
├── window.py                      # 【重构】PyDracula 现代壳层（自定义顶栏、可折叠侧边栏、动态插件区、右侧日志栏、底部状态栏）
├── home.py                        # 【微调】适配 PyDracula 卡片与标题层级样式
├── log_panel.py                   # 【微调】适配 PyDracula 侧栏按钮与边框，保持三色终端底色隔离
└── plugin_api.py                  # 【扩展】PluginContext 暴露 list_skins() / reload_skins() / get_theme() / apply_theme() / reset_theme()

plugins/
└── appearance_settings/           # 【完全重构】PyDracula 皮肤选择中心插件
    └── __init__.py                # 皮肤卡片网格（带色板预览、风格标签、当前状态）、字体微调、标题栏模式、打开/重载皮肤目录
```

### 4.2 数据模型与旧配置平滑迁移（`launcher/theme.py`）

- **`SkinInfo`（`@dataclass(frozen=True)`）**：
  - `id: str`（如 `"py_dracula_dark"`）
  - `name: str`（如 `"PyDracula Classic Dark"`）
  - `description: str`
  - `category: str`（`"dark"` / `"light"`）
  - `source: str`（`"official"` / `"builtin"` / `"custom"`）
  - `qss_path: Path`
  - `preview_colors: tuple[str, str, str, str]`（主背景、侧栏、强调色、主文字色，用于插件卡片色板展示）
- **`ThemeConfig`（`@dataclass`）**：
  - `skin_id: str = "py_dracula_dark"`（当前选中的 PyDracula 皮肤 ID）
  - `font_family: str = "Microsoft YaHei UI"`（全局字体覆盖，留空则使用皮肤默认字体）
  - `font_size: int = 14`（范围 `10–22`）
  - `use_custom_titlebar: bool = True`（是否启用 PyDracula 无边框自定义顶栏；`False` 时回退系统原生标题栏）
- **旧配置兼容迁移**：
  - 读取 `%LOCALAPPDATA%/UltraUnrealLauncher/appearance.json` 时，若发现旧版字段 `preset` 且无 `skin_id`：
    - `"daylight"` → 自动映射到 `"py_dracula_light"`
    - `"nord"` → 自动映射到 `"py_dracula_nord"`
    - `"midnight"` / `"obsidian"` / 其他 → 自动映射到 `"py_dracula_dark"`
  - 保留 `font_family` 与 `font_size`，忽略已废弃的 `background_color`，损坏文件安全回退默认配置。
- **样式应用流程**：
  1. 根据 `skin_id` 从 `SkinRegistry` 读取对应 `.qss` 文件内容（UTF-8）。
  2. 追加全局字体与字号覆盖规则及 `#cmdLogView` 终端保护规则，生成最终 QSS。
  3. 应用到 `QApplication.instance()`（并触发必要的样式刷新 `unpolish/polish`），发出 `changed` 信号。
  4. 仍使用 `QSaveFile` 原子保存到 `%LOCALAPPDATA%/UltraUnrealLauncher/appearance.json`。

### 4.3 主窗口 PyDracula 壳层升级（`launcher/window.py`）

在严格遵守 `AGENTS.md`（不硬编码业务插件、兼容现有测试公开接口）的前提下，重构主窗口外壳：
1. **外层容器 `#bgApp`**：承载整个应用窗口，实现 PyDracula 标志性的边界描边与整体背景。
2. **左侧可折叠导航栏 `#leftMenuBg`**：
   - 顶部品牌区 `#topLogoInfo`（应用图标 + `ULTRA` / `Unreal Launcher`）。
   - 折叠/展开切换按钮 `#toggleButton`（带 `QPropertyAnimation` 平滑动画，在展开态 `220px` 与紧凑图标/短标签态之间切换）。
   - 首页入口按钮 `self.home_button`（保留原属性名）。
   - 动态插件导航区 `self.menu`（保留 `QListWidget` 及 `currentRowChanged` / `setCurrentRow` 语义，确保 `main.py --smoke-test` 与 `tests/test_plugins.py` 零破坏通过，通过 QSS 实现 PyDracula 风格的左侧强调色竖条与圆角悬停）。
   - 底部已加载插件数量与错误提示 `self.plugin_count`。
3. **顶部自定义标题栏 `#contentTopBg`**（当 `use_custom_titlebar=True` 时显示）：
   - 左侧显示当前页面标题 / 应用副标题；
   - 中间空白区支持鼠标左键拖动移动窗口、双击切换最大化/还原；
   - 右侧 `#rightButtons` 放置自定义「最小化」「最大化/还原」「关闭」按钮（使用 PyDracula 风格图标与悬停高亮，关闭按钮悬停红色警示）。
   - 配合 `launcher/custom_grips.py` 实现无边框窗口四边/四角平滑缩放。
4. **中间内容区 `#contentBottom` / `#pagesContainer`**：
   - 保留 `QSplitter(self.pages, self.log_panel)` 三列架构，右侧日志 CMD 面板依旧贯通内容区全高、可拖动宽度、可收起/展开。
5. **底部信息栏 `#bottomBar`**：
   - 保留 `QMainWindow.statusBar()` 以便 `self.statusBar().showMessage(...)` 与现有测试完全兼容，通过 QSS 将其美化为 PyDracula 风格的精致底栏，右侧显示版本与皮肤名。

### 4.4 「外观设置」插件完全重构（`plugins/appearance_settings/__init__.py`）

保持插件标识 `PluginInfo("appearance.settings", "外观设置", "切换 PyDracula 风格皮肤与界面外观", version="0.2.0", order=8)` 不变，界面彻底重构为 **PyDracula 皮肤中心**：

1. **顶部操作栏**：
   - 标题「外观设置 · PyDracula 皮肤中心」与说明文字；
   - 快捷按钮：「打开自定义皮肤目录」「重新扫描皮肤」「恢复默认」。
2. **皮肤卡片网格区（主体区域，可滚动）**：
   - 2~3 列自适应卡片网格展示全部可用皮肤（官方原版 + 内置扩展 + 用户自定义 `.qss`）。
   - 每张皮肤卡片包含：
     - 4 色横向预览色带（主背景、侧边栏、强调色、文字色）；
     - 皮肤名称 + 来源/明暗徽章（如 `官方 · 暗色`、`扩展 · 浅色`、`自定义`）；
     - 简短风格描述；
     - 选中状态高亮边框与「当前使用」标识。
   - 点击任意皮肤卡片：**全窗口立即切换皮肤预览**，并给出清晰视觉反馈。
3. **基础界面选项区（紧凑折叠/底部表单）**：
   - 界面字体（`QFontComboBox`）与字号（`QSpinBox`，10~22 px）；
   - 标题栏样式复选框：「启用 PyDracula 自定义无边框标题栏（切换后立即或重启生效，确保稳定）」；
   - 「保存设置」按钮（同时支持切皮肤后一键保存或手动保存，明确提示状态并写入右侧日志终端）。

### 4.5 现有插件轻量适配
- 检查并清理 `plugins/oss_publisher/page.py` 中 4 处状态标签内联样式（改为语义化属性或高对比配色，确保在浅色/暗色 PyDracula 皮肤下均清晰可见）。
- 其余 6 个插件（`engine_manager`、`project_manager`、`hardware_info`、`debug_info`、`debug_actions` 及各弹窗）无需修改业务逻辑，由全局 PyDracula QSS 自动统一美化。

---

## 五、分阶段实施计划

1. **阶段 1：主题资源与皮肤引擎（`launcher/themes/` + `launcher/theme.py`）**
   - 建立 `launcher/themes/` 目录结构，整理并编译 PyDracula 精简图标资源（MIT 署名）。
   - 编写并校验 6 套完整自包含的 PyDracula `.qss` 皮肤文件（确保覆盖全部 18 类控件 + `#cmdLogView` 隔离）。
   - 重构 `launcher/theme.py`，实现 `SkinRegistry`、`SkinInfo`、`ThemeConfig`、`ThemeManager`（含旧配置迁移、原子持久化、用户自定义 `.qss` 目录扫描）。
2. **阶段 2：PyDracula 主窗口外壳升级（`launcher/custom_grips.py` + `launcher/window.py` + `launcher/home.py` + `launcher/log_panel.py` + `launcher/plugin_api.py`）**
   - 移植精简版 `CustomGrip` 支持无边框四边缩放。
   - 重构 `LauncherWindow` 壳层命名与布局（自定义顶栏、可折叠侧边栏、保留 `self.menu` / `self.pages` / `self.home` / `self.home_button` / `self.log_panel` / `statusBar()`）。
   - 扩展 `PluginContext` 皮肤列表与重载接口。
3. **阶段 3：「外观设置」插件完全重构（`plugins/appearance_settings/__init__.py`）**
   - 用可视化皮肤卡片网格替换旧表单，支持即时切换、保存、恢复默认、打开/扫描自定义皮肤目录及字体/标题栏选项。
4. **阶段 4：轻量适配与自动化测试回归**
   - 检查 `plugins/oss_publisher/page.py` 等在暗色/浅色皮肤下的文字对比度。
   - 重写并扩充 `tests/test_theme_and_appearance.py`（覆盖 6 套皮肤加载、自定义 `.qss` 扫描、旧配置迁移、插件卡片点击切换与持久化、日志终端隔离等）。
   - 运行全量 `unittest`、`run.ps1 -SmokeTest` 及截图目视检查（重点核对暗色/浅色皮肤下的首页、插件表格页、弹窗与右侧日志终端）。

---

## 六、风险与兜底策略

1. **无边框窗口与窗口布局持久化（`DEV_PLAN_WINDOW_LAYOUT_PERSISTENCE.md`）协同**：
   - 两项功能均涉及 `LauncherWindow` 的几何尺寸与最大化状态；实现时统一以 `normalGeometry()` / `showMaximized()` 配合自定义顶栏最大化按钮状态同步，避免双逻辑打架。
2. **外部/自定义 `.qss` 损坏或语法错误**：
   - 读取自定义 `.qss` 失败时捕获异常并记录到右侧日志终端，自动回退 `py_dracula_dark`，绝不阻塞启动。
3. **浅色皮肤下的对比度问题**：
   - 对 `py_dracula_light` 重点验证表头文字、按钮文字、禁用按钮、首页卡片描述以及 `oss_publisher` 状态标签的可读性。

---

## 七、待用户确认的 2 个关键决策

在正式进入编码前，建议确认以下两点：
1. **标题栏形态**：是否默认启用 **PyDracula 无边框自定义标题栏**（外观最还原 PyDracula，同时保留设置项可一键切回 Windows 原生标题栏）？
2. **首批内置皮肤数量**：按上述方案内置 **6 套**（官方原版 Dark + Light + Cyberpunk / Unreal Pro / Nordic / Emerald 4 套扩展风格，并支持用户自行放 `.qss` 扩展）是否符合预期，还是希望增减特定风格？
