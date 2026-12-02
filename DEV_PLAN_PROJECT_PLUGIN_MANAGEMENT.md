# 开发计划：跨插件可选协作机制与工程管理「管理工程插件」功能

## 一、需求背景与目标

### 1.1 背景
当前启动器（Ultra Unreal Launcher）各业务功能以独立插件形式存放在 `plugins/` 下，但业务上不可避免地存在跨插件协作需求：
- 例如「OSS 发布管理」与「工程管理」都需要复用「引擎管理」的引擎发现与工具链能力；
- 本次核心需求：在「工程管理（`project_manager`）」的工程列表右键菜单中，新增一个 **「管理工程插件…」**（对应管理当前工程下的插件）入口，打开与「引擎管理」一致的插件管理弹窗，列出当前工程已安装的插件，并完整支持 **刷新、添加、移除、备份、还原、编译插件**，所有底层逻辑沿用「引擎管理（`engine_manager`）」的成熟实现。

### 1.2 核心约束与目标
1. **严格遵守插件解耦原则**：
   - 主程序 `launcher/` 仅提供通用的插件协作基础设施，**不硬编码任何具体业务插件名称或业务逻辑**；
   - 不在 `project_manager` 中复制粘贴一套引擎管理的插件管理代码，也不在顶层硬 `import plugins.engine_manager`。
2. **可选依赖与优雅降级**：
   - 当 `engine_manager` 存在并成功加载时，工程管理右键菜单自动出现「管理工程插件…」按钮；
   - 当 `engine_manager` 不存在、被禁用或加载失败时，工程管理**不报错**，且右键菜单**不显示该按钮**；
   - 不依赖插件目录字母序或加载先后顺序。
3. **体验与能力完全对齐引擎管理**：
   - 弹窗界面、6 列表格（支持 `QHeaderView.Interactive` 拖动列宽且刷新保留）、详情区、按钮栏与交互行为均与「引擎管理 → 已安装插件」弹窗保持一致；
   - 沿用 `engine_manager` 的安全校验（拒绝 symlink/junction、路径越界拦截、原子暂存替换、中断恢复、Windows Job 进程树保护、独立 `QProcess` 后台执行）。

---

## 二、总体架构设计

### 2.1 主程序基础设施扩展（`launcher/plugin_api.py`、`launcher/plugin_manager.py`）

在 `PluginContext` 中新增两套通用、零业务感知的协作原语：

1. **服务注册表（Service Registry）**：用于插件间共享数据与无界面业务能力。
   - `register_service(service_id: str, service: Any) -> None`
   - `unregister_service(service_id: str) -> None`
   - `get_service(service_id: str) -> Any | None`
   - `has_service(service_id: str) -> bool`

2. **菜单扩展点插槽（Menu Extension Point）**：采用**依赖倒置**模式，实现跨插件按需注入右键菜单项。
   - 新增轻量数据类 `MenuActionSpec`：
     - `label: str`：菜单显示文案
     - `callback: Callable[[], None]`：点击回调
     - `enabled: bool = True`：是否可用
     - `tooltip: str = ""`：悬停说明
     - `order: int = 100`：同插槽内排序权重
     - `group: str = ""`：可选分组名（用于决定分隔线）
     - `separator_before: bool = False`：是否在该项前插入分隔线
   - `PluginContext` 提供：
     - `register_menu_contributor(slot_id: str, contributor: Callable[[dict], list[MenuActionSpec]], owner_id: str = "") -> str`
     - `unregister_menu_contributor(token: str) -> None`
     - `unregister_owner(owner_id: str) -> None`（插件卸载/清理时一键回收该插件注册的服务与菜单贡献者）
     - `collect_menu_actions(slot_id: str, payload: dict) -> list[MenuActionSpec]`
   - **Fail-Open 隔离**：`collect_menu_actions` 遍历所有已注册贡献者时捕获单个贡献者的异常并记录到日志，绝不影响宿主插件正常弹出右键菜单。
   - **加载顺序无关（Lazy Lookup）**：菜单扩展点在每次用户右键弹出菜单时才动态收集，服务在业务触发时动态获取，完全不依赖 `PluginManager` 的扫描顺序。
   - 在 `PluginManager` 中，若某个插件加载中途失败或执行 `shutdown()`，调用 `context.unregister_owner(plugin_id)` 自动清理其可能已注册的扩展，避免悬挂回调。

---

### 2.2 工程管理右键菜单插槽（`plugins/project_manager/`）

1. **暴露标准插槽常量**：`"project_manager.project_context_menu"`。
2. **改造 `ProjectPage.create_context_menu(self, position)`**：
   - 保留原有 4 项内置菜单：直接打开工程、编译工程、打开目录、移除；
   - 构造标准 `payload` 字典：
     ```python
     payload = {
         "project_path": str(path) if path else "",
         "project_name": row["name"] if row else "",
         "project_version": row.get("version", "") if row else "",
         "engine_association": row.get("association", "") if row else "",
         "idle": idle,
         "parent_widget": self,
     }
     ```
   - 调用 `extra_actions = self.context.collect_menu_actions("project_manager.project_context_menu", payload)`；
   - 若 `extra_actions` 非空，在原菜单后添加分隔线（或按 `order` / `separator_before` 插入），挂载所有扩展 `QAction`；若为空，则菜单与现有一致。
3. **附带解耦清理（可选但推荐纳入本次一并收口）**：
   - 检查 `plugins/project_manager/build.py` 与 `project_plugins.py` 对 `plugins.engine_manager` 的顶层硬导入，改为延迟通过 `PluginContext` 服务或安全可选导入获取，确保真正删除 `engine_manager` 目录时 `project_manager` 也能 100% 正常加载和运行基础功能。

---

### 2.3 引擎管理注册服务与工程插件管理能力（`plugins/engine_manager/`）

`engine_manager` 在 `create_widget(context)` 时向 `PluginContext` 注册：
1. **菜单贡献者**：向 `"project_manager.project_context_menu"` 注册贡献函数：
   - 返回 `MenuActionSpec(label="管理工程插件…", callback=..., enabled=idle and project_file_exists, order=50, separator_before=True)`；
   - 点击回调由 `EngineManagerPlugin` / `EnginePage` 统一管理工程插件弹窗字典 `project_plugin_dialogs[project_key]`：
     - 同一工程重复点击直接 `raise_()` + `activateWindow()`；
     - 启动器关闭或 `engine_manager.shutdown()` 时统一关闭所有已打开的工程插件弹窗，防止后台子进程泄漏。
2. **通用能力服务**（为后续跨插件调用统一入口）：
   - 注册 `"engine.discovery"` 等只读能力接口（扫描引擎、校验引擎、工具链探测、二进制状态检查）。

---

## 三、复用引擎管理插件逻辑的详细适配方案

引擎插件与工程插件在 UI 和核心流程上高度一致，通过引入轻量的 **插件目标抽象（Target Scope：`engine` / `project`）**，让现有 `installed_plugins.py`、`installer.py`、`backups.py`、`build_install.py`、`worker.py`、`plugin_dialog.py`、`restore_dialog.py`、`build_dialog.py` 同时支持“引擎目标”和“工程目标”，避免代码分叉。

### 3.1 五大差异点与处理策略

| 维度 | 引擎模式（现有逻辑，保持不变） | 工程模式（新增适配逻辑） |
| :--- | :--- | :--- |
| **1. 插件扫描目录** | `<Engine>/Engine/Plugins/`（排除引擎自带插件） | `<ProjectRoot>/Plugins/` 下递归查找 `.uplugin`（遇到 `.uplugin` 不再深入，自动跳过 `Binaries`、`Intermediate`、`.git`、`.svn`，拒绝 symlink/junction）。若 `Plugins` 目录不存在，返回空列表而不报错。 |
| **2. 插件安装目标** | `<Engine>/Engine/Plugins/Marketplace/<PluginId>` | `<ProjectRoot>/Plugins/<PluginId>`（不套 `Marketplace` 目录；若 `<ProjectRoot>/Plugins` 不存在则自动创建）。沿用 `validate_plugin()` 校验、包装层自动解包、暂存目录 `.uul-install-<token>` 原子发布及重名拦截。 |
| **3. 移除安全边界** | 仅允许删除 `<Engine>/Engine/Plugins/` 下非内置独立插件 | 仅允许删除 `<ProjectRoot>/Plugins/` 下已扫描到的独立插件，校验路径不越界且无 symlink/junction，删除前弹出二次确认（写明工程名与目标路径）。 |
| **4. 引擎关联与状态检查** | 目标本身即引擎，直接读取 `Engine/Build/Build.version` 与 `UnrealEditor.modules` | 根据 `.uproject` 中的 `EngineAssociation` 自动匹配本机引擎（依次查 Windows 注册表 `Builds`/`InstalledDirectory`、源码树父目录 `Engine`、`scan_engines()` + `engines.json`）。<br>• **匹配到唯一引擎**：完整计算 `binary_status`（正常 / 没有编译 / 版本不匹配 / 纯内容等），与引擎管理一致；<br>• **未匹配到唯一引擎**：列表照常展示，添加/移除/备份/还原均可用，状态列标注“未匹配引擎”或“待核实”，底部状态栏给出清晰提示。 |
| **5. 备份、还原与编译** | 备份到 `<project_root>/plugin_backups/<engine_ver>/<id>`；编译后覆盖到引擎插件目录 | • **备份与还原**：共用 `<project_root>/plugin_backups/`，实现 **引擎插件 ↔ 工程插件互通还原**。`backup.json` 保持 `schema_version: 1` 向前兼容，新增可选字段 `source_scope: "project"`、`source_project_path`。未匹配到引擎版本时使用 `EngineAssociation` 或 `"project"` 归档。还原到工程时目标为 `<ProjectRoot>/Plugins/<PluginId>`，跨版本或跨来源时弹窗确认。<br>• **编译插件**：沿用 `compiler.build_plugin`（独立临时宿主 + `AutomationTool BuildPlugin` + 自动选择本机 MSVC + Windows Job 保护 + 彩色日志）。若工程已自动匹配唯一引擎则自动带入；若未匹配或需切换引擎，允许在编译弹窗中选择本机引擎目录。编译成功后通过 `build_install` 原子覆盖回 `<ProjectRoot>/Plugins/<PluginId>` 并自动刷新列表状态。 |

### 3.2 界面与交互细节
- **弹窗复用**：扩展 `EnginePluginsDialog`（或提炼公共基类/参数化 `scope="engine" | "project"`），工程模式下：
  - 窗口标题：`<工程名> · 已安装插件`
  - 顶部标题：`<工程名> · 已安装插件`
  - 副标题：显示工程 `.uproject` 路径及关联引擎信息（例如 `关联引擎：UE 5.8.4 (F:\Program Files\Epic Games\UE_5.8)`，未匹配时显示 `关联引擎：未匹配（编译时可手动选择引擎）`）
  - 6 列表格：`插件名称 | 版本 | 作者 | 分类 | 安装路径 | 状态`，列宽全部设为 `QHeaderView.ResizeMode.Interactive`、`setStretchLastSection(False)`，刷新列表时保留用户已手动拖动的列宽；
  - 底部按钮完全对齐截图：`刷新插件列表`、`添加插件…`、`移除插件`、`备份插件`、`还原插件…`、`编译插件…`、`关闭`。
- **子弹窗复用**：
  - `RestoreDialog`：支持 `target_scope="project"` 与 `project_path`，副标题说明“还原到当前工程的 Plugins 目录”。
  - `BuildDialog`：支持 `target_scope="project"` 与 `project_path`；当工程未自动匹配到唯一引擎时，顶部引擎栏提供引擎下拉选择/浏览按钮，选定后方可开始编译；编译成功后自动覆盖安装到 `<ProjectRoot>/Plugins/<PluginId>`。

---

## 四、分阶段实施步骤

### 阶段 1：主程序通用协作基础设施（`launcher/`）
- 修改 `launcher/plugin_api.py`：
  - 新增 `MenuActionSpec` 数据类；
  - 在 `PluginContext` 中实现服务注册表与菜单扩展点插槽及 `unregister_owner()`，做好异常隔离。
- 修改 `launcher/plugin_manager.py`：
  - 插件加载失败回滚及 `shutdown()` 时清理该插件注册的服务与菜单贡献者。

### 阶段 2：引擎管理后端能力泛化为双目标支持（`plugins/engine_manager/`）
- 改造/扩展 `installed_plugins.py`：新增 `scan_project_plugins_for_manager(project_path, engine_path="")`，输出与 `scan_installed_plugins` 一致的数据结构（`id / name / version / author / category / description / path / status / status_detail`）以及解析到的引擎信息。
- 改造/扩展 `installer.py`：支持向 `<ProjectRoot>/Plugins/` 安装与移除插件，复用 `validate_plugin`、`find_plugin` 与暂存目录原子发布逻辑。
- 改造/扩展 `backups.py`：支持备份工程插件（兼容 `backup.json` schema）以及将任意备份还原到工程 `Plugins` 目录。
- 改造/扩展 `build_install.py`：支持将 `BuildPlugin` 编译产物原子替换安装到 `<ProjectRoot>/Plugins/<PluginId>`，保留中断恢复保护。
- 扩展 `worker.py`：新增对应的工程模式子命令（如 `project-plugins`、`project-install`、`project-remove`、`project-backup`、`project-restore`、`project-install-build`），继续保持独立可终止子进程与纯 JSON 输出。

### 阶段 3：引擎管理 UI 适配与菜单注册（`plugins/engine_manager/`）
- 扩展 `plugin_dialog.py`、`restore_dialog.py`、`build_dialog.py` 支持工程目标模式（含未匹配引擎时编译弹窗选引擎能力）。
- 在 `plugins/engine_manager/__init__.py` 中：
  - 注册服务与 `"project_manager.project_context_menu"` 菜单贡献者；
  - 管理工程插件弹窗生命周期（防重复打开、退出时统一关闭）。

### 阶段 4：工程管理接入菜单插槽与可选依赖收口（`plugins/project_manager/`）
- 修改 `plugins/project_manager/__init__.py`：在 `create_context_menu()` 中通过 `context.collect_menu_actions("project_manager.project_context_menu", payload)` 动态挂载扩展菜单项。
- 检查并清理 `plugins/project_manager/build.py` 与 `project_plugins.py` 对 `plugins.engine_manager` 的硬导入，改为可选依赖方式，确保移除 `engine_manager` 后 `project_manager` 可无报错独立运行。

### 阶段 5：自动化测试与集成验证（`tests/`）
- 新增 `tests/test_plugin_extensions.py`：
  - 验证 `PluginContext` 服务注册/获取/注销、菜单插槽收集/排序/异常隔离；
  - 验证有 `engine_manager` 时工程管理右键菜单出现「管理工程插件…」，无 `engine_manager` 时不报错且无该菜单项；
  - 验证打乱插件加载顺序后菜单注入依然正常工作。
- 新增 `tests/test_project_plugin_management.py`：
  - 验证工程插件扫描、外层包装自动解包添加、symlink 拒绝、安全移除；
  - 验证工程插件备份与跨引擎/跨工程还原；
  - 验证编译结果原子覆盖安装到 `<ProjectRoot>/Plugins/` 与未匹配引擎降级逻辑；
  - 验证弹窗表格列宽模式为 `Interactive` 且刷新后保持用户列宽。
- 运行全量 `tests/` 回归测试与真实启动器 GUI 冒烟验证。

---

## 五、风险点与应对措施

1. **工程未关联到本机已安装引擎**：
   - *风险*：纯源码工程或 `.uproject` 指向未安装版本时，`binary_status` 和编译无法自动确定引擎。
   - *应对*：列表浏览、添加、移除、备份、还原完全不阻塞；状态列如实提示“未匹配引擎”；打开「编译插件…」时提供引擎选择器，让用户显式指定引擎目录。
2. **同名插件冲突与目录结构差异**：
   - *风险*：工程 `Plugins/` 下可能按子目录分组（如 `Plugins/ThirdParty/Foo/Foo.uplugin`），与引擎 `Marketplace` 扁平结构不同。
   - *应对*：扫描时递归查找 `.uplugin`；移除、备份与编译覆盖安装均以实际扫描到的插件路径为准；新增安装与还原默认落到 `<ProjectRoot>/Plugins/<PluginId>`，若工程内任意子目录已存在同名插件则拦截并提示先移除，避免 UE 启动报重复插件错误。
3. **跨插件弹窗生命周期与关闭清理**：
   - *风险*：用户在工程管理中打开多个工程插件弹窗后直接关闭启动器，若弹窗归属不清可能导致 `QProcess` 残留。
   - *应对*：弹窗统一登记在 `EngineManagerPlugin` 的实例表中，`shutdown()` 时统一关闭并终止子进程，同时绑定 `WA_DeleteOnClose` 和 `finished` 回调及时释放引用。
4. **插件加载顺序与异常隔离**：
   - *风险*：如果菜单项在 `create_widget` 时静态查询，加载顺序变化会导致按钮丢失。
   - *应对*：坚持右键弹出时延迟调用 `collect_menu_actions`，并在 `PluginContext` 内对单个贡献者做 `try/except` 隔离。

---

## 六、验收标准

1. **有 `engine_manager` 插件时**：在「工程管理」中右键任意有效工程，菜单中出现 **「管理工程插件…」**；点击后打开与引擎管理风格一致的插件管理弹窗，正确列出该工程 `Plugins/` 下的所有插件。
2. **无 `engine_manager` 插件时**：临时移除或屏蔽 `plugins/engine_manager` 后启动程序，启动器和「工程管理」均无报错，右键工程菜单中不出现「管理工程插件…」按钮。
3. **功能完整复用**：在工程插件弹窗中可正常完成 **刷新、添加插件（含包装目录自动解包）、移除插件、备份插件、还原插件（含与引擎备份互通）、编译插件并自动覆盖回工程目录**。
4. **UI 与交互规范**：所有相关弹窗表格均支持鼠标拖动列边界调整列宽，刷新数据后保留用户已调整宽度；耗时操作在后台执行不卡界面，关闭窗口无残留进程。
5. **测试通过**：项目 `.conda` 环境下运行 `tests/` 全部自动化测试通过，无回归问题。
