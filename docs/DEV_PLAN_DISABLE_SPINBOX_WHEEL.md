# 开发计划：全局禁用数字输入框鼠标滚轮修改数值（BUG 修复）

## 1. 问题背景与复现场景

当前启动器多个页面（如「OSS 发布管理」、`appearance_settings`「外观设置」等）在可滚动区域（`QScrollArea`）或表单中放置了 `QSpinBox` 数字输入框：

- `plugins/oss_publisher/page.py`：`split_pak_size_mb`（分包上限 MB）、`bloat_warn_patch_count`（补丁包提醒阈值）、`bloat_warn_ratio_pct`（膨胀率提醒阈值 %）、`concurrency`（并发数）；
- `plugins/appearance_settings/__init__.py`：`font_size_spin`（全局字号）。

**问题现象**：
用户在页面中滚动鼠标滚轮浏览表单时，一旦光标经过或停留在数字输入框上方，Qt 默认的 `QAbstractSpinBox.wheelEvent()` 会截获滚轮事件，导致：
1. 页面滚动突然中断；
2. 数字输入框的数值被意外修改，极易造成配置误改。

**本次需求目标**：
1. 彻底关闭所有数字输入框（`QAbstractSpinBox` 及其全部子类：`QSpinBox`、`QDoubleSpinBox` 等）的鼠标滚轮增减值响应（无论是否获得输入焦点）。
2. 当鼠标悬停在数字输入框上滚动滚轮时，滚轮事件正常传递给外层可滚动容器（如 `QScrollArea`），不中断页面滚动。
3. 保留数字输入框的其他正常交互：直接键入数字、使用键盘上下方向键、点击控件右侧上下微调箭头均不受影响。
4. 一次性覆盖现有全部插件、对话框及未来新增的任意插件，无需在每个插件中逐个重复编写禁用代码。

---

## 2. 架构约束核对（遵循 `AGENTS.md`）

- **职责边界**：全局交互防误触属于主程序外壳通用基础设施，收敛在 `launcher/` 目录中实现，不侵入也不硬编码任何具体业务插件。
- **插件零改造成本**：所有插件继续使用标准 `QSpinBox` / `QDoubleSpinBox`，由主程序在 `QApplication` 层统一拦截保护。

---

## 3. 详细技术方案

### 3.1 新增输入保护模块：`launcher/input_guards.py`

1. **`SpinBoxWheelGuard(QObject)`**：
   - 作为事件过滤器安装到 `QApplication` 实例上；
   - 在 `eventFilter(watched, event)` 中仅关注 `event.type() == QEvent.Type.Wheel` 且 `isinstance(watched, QAbstractSpinBox)`：
     - 说明：当光标位于 `QSpinBox` 内部子控件 `QLineEdit` 上时，`QLineEdit` 默认忽略滚轮事件，Qt 会自动将其冒泡至父级 `QSpinBox`，此时 `watched` 即为 `QAbstractSpinBox` 实例，无需额外对子控件重复拦截。
   - **拦截并转发至父级滚动容器**：
     - 若检测到重入保护标记已置位，直接返回 `False` 防止递归；
     - 调用 `event.ignore()`；
     - 沿 `parent = watched.parentWidget()` 逐级向上查找（跳过任何外层 `QAbstractSpinBox`，遇到顶层窗口停止），调用 `QCoreApplication.sendEvent(parent, event)`，一旦 `event.isAccepted()`（例如外层 `QScrollArea` 或其 `viewport` 消费了滚动）即停止转发；
     - 返回 `True`，彻底阻止 `QAbstractSpinBox.wheelEvent()` 修改数值。
2. **幂等安装函数 `install_spinbox_wheel_guard(app: QApplication | None = None) -> SpinBoxWheelGuard | None`**：
   - 若未传入 `app`，自动获取 `QApplication.instance()`；
   - 通过在 `app` 上挂载私有属性/子对象引用，确保同一 `QApplication` 仅安装一次过滤器，避免重复触发与对象被提前 GC。

### 3.2 启动入口与主窗口接入

1. **`main.py`**：
   - 创建 `QApplication` 后调用 `install_spinbox_wheel_guard(app)`，确保整个应用生命周期内（包含早期弹窗与所有插件页面）立即生效。
2. **`launcher/window.py`**：
   - 在 `LauncherWindow.__init__` 中幂等调用 `install_spinbox_wheel_guard()`，确保测试环境或外部直接实例化 `LauncherWindow` 时同样生效。

---

## 4. 实施步骤

1. **步骤 1**：新增 `launcher/input_guards.py`，实现 `SpinBoxWheelGuard` 与幂等安装函数 `install_spinbox_wheel_guard`。
2. **步骤 2**：修改 `main.py` 与 `launcher/window.py`，接入全局数字输入框滚轮保护。
3. **步骤 3**：新增单元测试 `tests/test_input_guards.py`，验证：
   - 未聚焦及已聚焦状态下，向 `QSpinBox`、`QDoubleSpinBox` 发送 `QWheelEvent` 均不改变数值；
   - 位于 `QScrollArea` 内的 `QSpinBox` 收到 `QWheelEvent` 时，数值不变且 `QScrollArea` 垂直滚动条位置正常变化；
   - 键盘上下键 / `stepUp()` / 直接输入仍正常工作；
   - 重复调用 `install_spinbox_wheel_guard` 保持幂等，不会造成二次滚动或异常。
4. **步骤 4**：运行全量 `unittest` 单元测试与 `run.ps1 -SmokeTest` 进行回归验证。

---

## 5. 验证清单

- [x] 在「OSS 发布管理」页面滚动鼠标经过「分包上限 MB」「补丁包提醒阈值」「膨胀率提醒阈值 %」「并发数」时，数值不会变化且页面能顺滑继续滚动。
- [x] 在「外观设置」页面鼠标悬停或点击聚焦「字号」输入框后滚动滚轮，字号不会变化。
- [x] 点击数字输入框右侧上下箭头、键盘上下键、手动输入数字均能正常修改数值。
- [x] 新增单元测试 `tests/test_input_guards.py`、主程序基础设施集成测试及 `--smoke-test` 全部通过。
