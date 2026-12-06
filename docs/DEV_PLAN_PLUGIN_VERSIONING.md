# 开发计划：UUL 插件独立版本管理规范与各插件 README 建设

## 一、背景与目标

当前 Ultra Unreal Launcher（UUL）在 `plugins/` 目录下已有 9 个独立插件，但存在以下问题：
1. 各插件目录中均没有说明文档与版本更新记录，无法快速了解某个插件当前所处版本与近期改动内容。
2. 各插件的 `PluginInfo.version` 大多沿用默认值 `"0.1.0"`（仅 `appearance_settings` 写过 `"0.2.0"`），未与真实迭代进度同步。
3. `AGENTS.md` 中缺少插件版本维护规则，后续修改插件并提交到远端时容易漏改版本号或漏写变更说明。

本次规划目标：
1. 为 `plugins/` 下的 **全部 9 个插件** 规划并确立初始版本号，并在各插件目录下创建 `README.md`（若用户指定严格使用 `read.me` 文件名，则按确认结果调整），记录插件定位、当前版本与版本更新日志。
2. 在工作区规则文件 `AGENTS.md` 中写入明确的**插件版本管理规则**：每次修改插件并准备提交到远端时，必须更新对应插件的版本号（按改动量由 Agent 判断 `+0.1` 或 `+1`）并将新版本变更内容写入该插件的 `README.md`。
3. 同步更新各插件 `__init__.py` 中 `PluginInfo.version`（可选，建议同步），使启动器左侧导航栏悬浮提示显示的版本号与插件 `README.md` 保持一致。

---

## 二、版本命名与递增规则设计

### 1. 版本号格式（推荐两段式 `主版本.次版本`，如 `1.0`）
采用简洁直观的两段式版本号 `X.Y`（例如 `1.0`、`1.1`、`2.0`），直接对应“大修改 `+1`、小修改 `+0.1`”的直觉规则：

| 递增幅度 | 适用场景 | 示例 |
| --- | --- | --- |
| **`+0.1`（次版本升级）** | 日常功能新增、交互优化、Bug 修复、性能改进、兼容的配置项新增或局部重构 | `1.0` → `1.1` → `1.2` → … → `1.9` → `1.10`（不自动进位到大版本，大版本只由重大变更触发） |
| **`+1`（主版本升级）** | 架构级重构、核心工作流重写、不兼容的配置/数据格式变更、或里程碑式重大功能集落地（如 AutoPack 补齐发布门禁形成端到端全自动发布） | `1.3` → `2.0` |

> 说明：次版本达到 `1.9` 后下一常规迭代为 `1.10`（而非 `2.0`），确保主版本号严格代表“大修改/重大里程碑”，避免因小修复次数多而误升大版本。

### 2. 版本更新时机：**每一次提交到远端（push）视为一次版本更新**
- 本地开发过程中的多次临时修改或本地 commit 合并计为**同一次**版本更新，不需要每改一行就升一次版本。
- 在准备将代码提交并推送至远端仓库前：
  1. 检查本次提交涉及修改的插件目录（`plugins/<插件目录>/`）。
  2. **仅对本次实际有代码/功能变动的插件**递增版本号（未改动的插件保持原版本不动）。
  3. 更新对应插件 `README.md` 中的**当前版本号**，并在「更新日志」顶部追加新版本条目（包含版本号、日期、变更摘要）。
  4. 同步更新对应插件 `__init__.py` 中的 `PluginInfo.version`（若启用代码同步方案）。
- 一旦提交并推送至远端，该版本号即视为已发布版本；后续新的远端提交若再次修改该插件，须再次递增版本号。

---

## 三、9 个插件初始版本规划（基线表）

统一以当前 `master` 分支现状作为首版正式基线，建议初始版本如下：

| 插件目录 | 插件 ID | 显示名称 | 建议初始版本 | 基线核心能力摘要 |
| --- | --- | --- | --- | --- |
| `plugins/engine_manager` | `engine.manager` | 引擎管理 | `1.0` | 本机 UE 引擎自动扫描与手动路径管理、引擎/工程插件安装卸载、备份与跨版本还原、MSVC 自动选型编译、跨插件服务与菜单扩展点 |
| `plugins/project_manager` | `project.manager` | 工程管理 | `1.0` | UE 工程发现与手动管理、搜索过滤、直接启动、编译工程、工程插件二进制校验与清理、右键菜单扩展点 |
| `plugins/oss_publisher` | `oss.publisher` | OSS 发布管理 | `1.0` | Cook/Build+Stage/Editor 编译、SM5/SM6 着色器选择、UnrealPak/IoStore 分包与预览、文件级增量哈希、阿里云 OSS & 多吉云发布与 CDN 刷新、远端移除/瘦身、项目瘦身与缺失分包本地补打 |
| `plugins/vcs_manager` | `vcs.manager` | 版本控制 | `1.0` | SVN + Git 混管仓库总表与多配置 JSON 管理、独立 SVN/Git 管理面板、冲突解决、过滤脚本初始化、大批量 `--targets` 提交与实时网速进度条 |
| `plugins/auto_pack` | `auto.pack` | 自动打包 | `1.0` | 8+1 步自动决策引擎、9 节点可视化流程图、空目录/瘦身态自动 SVN 拉取与还原、全量/增量 Cook 与 `FULL/COMPACT/PATCH` 策略判定（步骤 8 发布门禁暂留） |
| `plugins/appearance_settings` | `appearance.settings` | 外观设置 | `1.0` | PyDracula 6 套内置皮肤预览卡片、自定义皮肤目录加载、全局字体字号调整与自定义顶栏开关 |
| `plugins/hardware_info` | `hardware.info` | 硬件设备信息 | `1.0` | 本机 CPU/GPU/内存/磁盘/主板信息采集、本地缓存与一键复制 |
| `plugins/debug_info` | `debug.info` | Debug · 运行信息 | `1.0` | 查看运行环境（Python、Qt、项目路径）与插件刷新验证 |
| `plugins/debug_actions` | `debug.actions` | Debug · 交互测试 | `1.0` | 按钮、输入控件与页面切回状态保留测试 |

> 注：`auto_pack` 当前步骤 8（发布前检查与上传）为暂留门禁，可选标为 `0.9`（补齐发布闭环后升 `1.0`）或与其余插件统一标为 `1.0`，待用户确认。

---

## 四、各插件 `README.md` 统一模板

每个 `plugins/<插件目录>/README.md` 采用统一简洁结构：

```markdown
# <插件名称>（`<插件目录>`）

- **插件 ID**：`<plugin_id>`
- **当前版本**：`1.0`
- **最近更新**：`YYYY-MM-DD`

## 功能简介
简要列出插件的核心职责与对外提供的服务/扩展点（如有）。

## 更新日志

### v1.0（YYYY-MM-DD）
- 确立插件版本基线，汇总当前已上线核心能力：
  - ……
```

---

## 五、`AGENTS.md` 新增规则草案

将在 `f:\code\UltraUnrealLauncher\AGENTS.md` 中新增一条「插件版本管理与 README 更新」约定：

- **插件独立版本管理与 README 更新**：
  - `plugins/` 下的每个独立插件目录均须维护 `README.md`，记录插件当前版本号与版本更新日志，并与对应插件 `__init__.py` 中 `PluginInfo.version` 保持一致。
  - **每一次提交并推送到远端视为一次版本更新**（本地多次中间修改可合并计为同一次更新；未改动的插件不升版本号）。
  - 每次修改插件代码准备提交到远端前，必须更新对应插件的版本号，并在该插件的 `README.md` 更新日志顶部记录本次版本的新增功能、修复或变更内容。
  - 版本递增幅度由开发者/Agent 按改动规模判断：常规功能新增、交互优化、Bug 修复或兼容重构执行次版本 **`+0.1`**（如 `1.0` → `1.1`，次版本不自动进位至主版本，如 `1.9` → `1.10`）；架构级重构、核心流程重写、不兼容变更或里程碑式大更新执行主版本 **`+1`**（如 `1.3` → `2.0`）。

---

## 六、跨插件耦合与协作检查

1. **跨插件耦合**：本次仅新增文档文件、更新 `AGENTS.md` 及（若确认）同步 `PluginInfo.version` 字符串常量，不引入任何跨插件导入或运行时依赖。
2. **跨主机协作规则（`plugins/oss_publisher/`）**：
   - 如本次执行同步修改 `plugins/oss_publisher/__init__.py` 中的 `version` 字段或新增 `plugins/oss_publisher/README.md`，将严格遵守 `AGENTS.md` 约定：先更新 `OSS_DEV_HANDOFF.md` 声明改动范围并提交推送至远端，完成修改与测试后再释放占用。

---

## 七、执行步骤与验证计划

待用户确认方案后按以下步骤执行：
1. 若涉及 `plugins/oss_publisher/` 修改，先更新并推送 `OSS_DEV_HANDOFF.md` 占用声明（推送前向用户确认）。
2. 更新 `AGENTS.md`，写入插件版本管理规范。
3. 为全部 9 个插件创建 `README.md`（写入初始版本号、功能简介与基线更新日志）。
4. 同步更新 9 个插件 `__init__.py` 中的 `PluginInfo.version` 与各自 `README.md` 一致。
5. 新增自动化校验测试（如在 `tests/test_plugins.py` 中校验每个插件目录都存在 `README.md` 且版本号与 `PluginInfo.version` 一致），运行 `.conda\python.exe -m pytest tests/test_plugins.py` 验证通过。
6. 更新 `SIMPLE_DEVDOC.MD` 状态为已完成，并在确认后提交推送。

---

## 八、增量需求：在每个插件标题下展示版本号并支持点击查看 `README.md`

### 1. 设计原则
- 遵守 `AGENTS.md` 壳层与业务分离原则：**由主程序基础设施（`launcher/`）统一自动挂载**，不逐个硬编码修改 9 个插件，未来新增任何插件均可自动获得该能力。
- 保持 `window.pages.currentWidget() is plugin.widget` 兼容，不外包多余容器破坏既有测试与页面引用。

### 2. 实现方案
1. **新增 `launcher/plugin_readme.py`**：
   - `PluginReadmeDialog`：内置 Markdown 查看弹窗，使用 `QTextBrowser.setMarkdown()` 美观渲染插件 `README.md`（含当前版本与更新日志），底部提供「用默认程序打开」「打开插件目录」「关闭」按钮；若插件暂缺 `README.md` 则展示友好的基础信息兜底页不报错。
   - `attach_plugin_version_bar(widget, info, plugin_dir)`：
     - 自动查找插件页面中第一个 `objectName == "title"` 的 `QLabel` 及其直接所在的 `QBoxLayout`，在其正下方（`index + 1`）插入一行紧凑可点击链接按钮 `QPushButton#pluginVersionLink`（如 `版本 v1.0 · 查看 README.md`）。
     - 若插件页面本身未放置 `title` 标签（如 `auto_pack` 或未来极简插件），自动在其顶层 `QBoxLayout` 顶部补齐标题（`QLabel(info.name)`，`objectName="title"`）与紧随其下的版本号链接。
2. **接入 `launcher/plugin_manager.py`**：
   - `LoadedPlugin` 新增可选字段 `directory: Path | None = None` 记录插件所在目录；
   - `PluginManager.load()` 创建插件 widget 成功后调用 `attach_plugin_version_bar(widget, info, folder)`。
3. **接入 `launcher/theme.py`**：
   - 在通用主题覆盖样式中为 `QPushButton#pluginVersionLink` 提供深浅皮肤自适应的扁平链接样式（透明背景、无边框、小手指针、悬停下划线高亮），适配全部内置与用户自定义皮肤。

