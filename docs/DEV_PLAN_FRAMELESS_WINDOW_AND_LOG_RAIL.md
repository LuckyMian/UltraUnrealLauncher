# 预览分支开发计划：方案 A 无边框窗口底座（`PySideSix-Frameless-Window`）与右侧日志外置折叠条

> 适用平台：Windows（Python 3.12 + PySide6 6.10.2）
> 分支：`feat/frameless-window-preview`（小范围样式与窗口底座预览，暂不批量改动全部皮肤 `.qss` 与业务插件）

---

## 一、选型依据与问题回顾

1. **原无边框与拖动缺陷**（[launcher/window.py](../launcher/window.py)、[launcher/custom_grips.py](../launcher/custom_grips.py)）：
   - `_TitleBarFrame` 手工拦截鼠标位移调用 `self.move()`，并在最大化时屏蔽拖动，导致**双击最大化后拖动顶部条无法自动还原并跟随鼠标**，且丢失 Windows Aero Snap 与 Win11 Snap Layouts。
   - 自研四边透明遮罩 `CustomGrip` 容易与边缘控件冲突，非最大化时 `#bgApp` 圆角外侧漏出直角底色。
2. **右侧日志面板折叠缺陷**（[launcher/log_panel.py](../launcher/log_panel.py)）：
   - 展开按钮被放在 `QSplitter` 内部的 `LogDrawerPanel` 中，收起时仅通过 `setMaximumWidth(52)` 限制自身宽度而未将其移出分割器，导致窗口放大或最大化后 `QSplitter` 分配给第 2 槽位的空间出现大块深色空白死区。
   - `expand_button` 在 `44~52px` 宽容器内受内外边距挤压，文字被截断为 `...`。
   - `LogDrawerPanel` 继承 `QWidget` 且未开启 `WA_StyledBackground`，导致 `#logDrawerPanel` 的背景与左边框不绘制。
3. **方案 A 选型（Windows）**：
   - 引入开源方案 **`PySideSix-Frameless-Window`**（LGPLv3），以 `FramelessMainWindow` + `TitleBarBase` 接管 Windows `WM_NCHITTEST`、`WM_NCCALCSIZE` 与 DWM 阴影/圆角，原生支持八向缩放、双击最大化、**最大化状态下拖动顶栏自动还原并跟随鼠标**、Aero Snap 与 Win11 Snap Layouts。

---

## 二、本次小范围预览改动边界

- **改动范围**：
  1. `requirements.txt`：追加 `PySideSix-Frameless-Window>=0.8.2`。
  2. `launcher/log_panel.py`：`LogDrawerPanel` 改为 `QFrame` + `WA_StyledBackground=True`，去掉内部 `44~52px` 挤压逻辑并修正 `is_expanded()`；新增独立外置折叠条 `LogCollapsedRail(QFrame)`（固定宽 `36px`，竖排按钮 `#logExpandRailBtn` 显示完整「展开日志」并支持错误/警告计数提示）。
  3. `launcher/window.py`：`LauncherWindow` 改为继承 `FramelessMainWindow`，实现自定义 `_LauncherTitleBar(TitleBarBase)` 保留既有窗口控制按钮与标题显示（并保持 `use_custom_titlebar` 配置开关与测试属性兼容）；移除 `CustomGrip` 挂载；将 `LogCollapsedRail` 放在 `QSplitter` 外部右侧，收起时保存当前宽度并 `hide()` 日志面板、显示外置折叠条。
  4. `launcher/theme.py`：仅在 `build_stylesheet()` 末尾的 `overrides` 区块中按深浅皮肤微调顶栏、外置折叠条、`QSplitter::handle` 与 `#bgApp` 样式，**暂不批量改动 `launcher/themes/skins/*.qss` 全套文件，不修改任何业务插件（`plugins/`）**。
  5. `tests/test_window_layout.py`：补充收起状态下放大/最大化窗口无右侧空白死区且展开按钮文字不被截断的回归测试。
- **保留不变**：保留 `launcher/custom_grips.py` 暂不删除，保留所有业务插件及工作区其他未提交改动；当前分支**不提交不推送**，仅供交互效果验收。

---

## 三、验收标准

1. 双击顶部标题栏进入最大化后，直接按住顶部栏空白/标题区域向下拖动，窗口自动还原为普通窗口并跟随鼠标移动；支持拖至屏幕顶边最大化、拖至左右边缘贴靠。
2. 窗口四角与四边鼠标拖拽缩放灵敏自然，具备 Windows 原生边框阴影与圆角，不再出现直角露底。
3. 右侧日志面板点「收起」后，日志区域彻底收起，仅最右侧保留一条窄而清晰的「展开日志」竖条（文字完整无 `...`）；此时将窗口拉大或最大化，主内容区自动铺满，绝不出现右侧大块空白死区。
4. 点击「展开日志」恢复上次宽度；`tests/test_window_layout.py`、`tests/test_log_panel.py`、`tests/test_theme_and_appearance.py`、`tests/test_plugins.py` 及 `run.ps1 -SmokeTest` 全部通过。
