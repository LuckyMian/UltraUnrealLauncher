# 开发计划：Unity 风格逐行可选日志终端、前缀/级别筛选与外观日志调色

> 适用项目：Ultra Unreal Launcher（Python 3.12 + PySide6 6.10.2）
> 关联插件：`appearance_settings`（升版至 `v1.1`）

---

## 一、需求目标

1. **级别筛选与屏蔽**：右侧日志终端提供 `普通 (LOG)` / `警告 (WARNING)` / `报错 (ERROR)` 实时计数开关按钮，支持一键屏蔽或恢复显示对应级别。
2. **前缀筛选与屏蔽**：支持按日志前缀（如 `[AutoPack]`、`[Cook]`、`[UBT]`、`[SVN]`、`[OSS]`、`[系统]` 等）动态生成标签条，支持「只看此前缀」「屏蔽此前缀」「恢复全部」，并支持关键词搜索过滤。
3. **Unity 风格逐行可选列表与右键复制**：
   - 将主窗口右侧日志区由纯文本 `QPlainTextEdit` 升级为逐行可选的列表视图（支持单击、Ctrl 多选、Shift 连选、Ctrl+C 复制）；
   - 右键菜单支持「复制整条日志」「仅复制日志正文」「复制选中的多条日志」「仅看 [前缀]」「屏蔽 [前缀]」「清空日志」；
   - 底部提供 Unity Console 风格的「选中行详情栏」，可查看完整多行内容并一键复制。
4. **外观设置自定义日志颜色**：
   - 在 `ThemeConfig` 与「外观设置」插件中新增普通、警告、报错三类日志的颜色选择器（含经典/柔和/霓虹快捷预设）及「警告/报错行微弱底色高亮」开关；
   - 调整颜色时主窗口右侧日志终端实时联动，并持久化到 `%LOCALAPPDATA%/UltraUnrealLauncher/appearance.json`。

---

## 二、向后兼容与架构约束

- **保留 `ColorLogView`**：`plugins/engine_manager/build_dialog.py`、`plugins/project_manager/build_dialog.py`、`plugins/vcs_manager/log_pane.py` 及其各自编译/VCS弹窗仍直接使用 `ColorLogView(QPlainTextEdit)`，本次完整保留 `ColorLogView` 及其 `#cmdLogView` QSS 规则不破坏。
- **插件解耦**：日志能力属于主程序 `launcher/log_panel.py` 与 `launcher/theme.py` 基础设施；`plugins/appearance_settings` 仅通过 `PluginContext` 读取/保存 `ThemeConfig` 并触发 `theme_changed` 信号，不直接导入主窗口或日志面板模块。
- **版本同步**：遵循 `AGENTS.md`，将 `plugins/appearance_settings/__init__.py`、`plugins/appearance_settings/README.md` 与根目录 `README.md` 中的外观设置插件版本由 `1.0` 更新至 `1.1`。

---

## 三、模块设计要点

1. **`launcher/theme.py`**：
   - `ThemeConfig` 末尾新增 `log_color_info`（默认 `#f0f4f8`）、`log_color_warning`（默认 `#f5c542`）、`log_color_error`（默认 `#ff5c5c`）、`log_row_tint`（默认 `True`），对非法十六进制颜色做校验回退。
   - `build_stylesheet()` 保留 `#cmdLogView` 规则并补充 `#unityLogList`、`#logDetailPanel`、`#logDetailView`、`#logPrefixScroll`、`#logPrefixChip`、`#logLevelBtn` 样式。
2. **`launcher/log_panel.py`**：
   - 新增 `LogEntry`、`LogEntryModel(QAbstractListModel)`、`LogFilterProxyModel(QSortFilterProxyModel)`、`LogEntryDelegate(QStyledItemDelegate)`、`UnityLogListView(QListView)`。
   - `LogDrawerPanel` 集成搜索框、三态级别开关、动态前缀标签条、上下 `QSplitter`（上：逐行列表；下：选中行完整详情区）。
   - 提供 `apply_log_colors(colors, row_tint)` 供主窗口在启动与换色时同步刷新。
3. **`launcher/window.py` & `plugins/appearance_settings/__init__.py`**：
   - `LauncherWindow` 初始化及 `_on_theme_changed` 时同步将 `ThemeConfig.log_colors()` 与 `log_row_tint` 应用至 `self.log_panel`。
   - `AppearancePage` 新增日志颜色选择器（`QColorDialog`）、快捷预设按钮及行底色条纹开关。

---

## 四、验收标准

1. 在主窗口日志终端点击 `普通` / `警告` / `报错` 开关，列表立即按级别屏蔽/恢复，且按钮计数准确。
2. 点击前缀标签可切换「只看 / 屏蔽 / 全部」，搜索框输入关键词可实时过滤；日志行支持单击、Ctrl 多选、`Ctrl+C` 与右键直接复制整条或正文，底部详情区同步展示完整内容。
3. 在「外观设置」修改三类日志颜色或切换快捷预设/行底色开关，右侧日志列表、级别按钮与详情区即时变色，重启后配置保留。
4. `tests/test_log_panel.py`、`tests/test_window_layout.py`、`tests/test_theme_and_appearance.py` 全部通过，`run.ps1 -SmokeTest` 输出 `GUI smoke test: PASS`。
