# 开发计划：OSS 发布管理 —「项目瘦身」与一键还原（SVN 版）

> **跨主机开发提示**：当前主机正在规划与开发 `plugins/oss_publisher/` 的「项目瘦身」功能，详见根目录 [OSS_DEV_HANDOFF.md](../OSS_DEV_HANDOFF.md)。

---

## 一、需求背景与核心痛点

### 1.1 业务痛点
每次完成 UE 工程打包与 OSS 发布后，本地项目目录占用空间极大，通常包含以下四大块体积大户：
1. **`.svn` 文件夹**：SVN 工作副本包含 `pristine` 原始文件备份，导致“工作区 + `.svn`”接近**双份项目体积**；且随着历史版本累积、频繁更新/切分支，`.svn/pristine` 中会残留大量历史冗余对象，体积持续膨胀。
2. **`Content` 及其他项目内容**：工程本体资产、源码、配置、插件等，动辄数十 GB。
3. **`Saved` 文件夹（含 Cook 缓存）**：`Saved/Cooked` 等本地构建缓存体积庞大；但实际上 **Cook 缓存已托管在 Zen Server 中**，即便本地清空项目重新拉取，再次打包也能借助 Zen Server 快速完成。
4. **`release` 文件夹**：打包/发布生成的 Release 产物目录，体积也很大；**需要特别注意的是：`release` 目录同样需要提交到项目的 SVN 仓库中**，不能在未提交的情况下误删。

### 1.2 核心目标
在「OSS 发布管理」插件现有三个配置页签（`本地打包`、`发布参数`、`存储与凭证`）之后，新增第 4 个页签：**`项目瘦身`**，提供以下完整闭环能力：
1. **可视化的瘦身项勾选与体积统计**：列出 `.svn`、`Content + 其他项目内容`、`Saved`、`release` 四类清理项及各自磁盘占用，由用户自由勾选要删除瘦身的内容。
2. **瘦身前 SVN 状态安全预检**（本期仅支持 SVN，架构预留 Git 扩展）：
   - 强制检查本地 SVN 工作副本是否干净（无未提交修改、冲突、锁定等）；
   - **重点核查 `release` 目录**（及工程核心目录）是否存在未提交或未纳入版本控制（unversioned）的新增文件，防止误删未上库的 `release` 产物或本地改动。
3. **SVN 仓库清理（Cleanup + Vacuum Pristines）**：
   - 提供一键 Cleanup 功能，不仅支持解除工作副本锁定，更支持 `svn cleanup --vacuum-pristines` 回收 `.svn/pristine` 中的冗余历史缓存，直接瘦身 `.svn` 体积并展示释放前后对比。
4. **瘦身前自动持久化元数据（支持全删后还原）**：
   - 在删除前，自动记录当前项目的 **SVN 仓库远端地址（URL）**、**本地存储路径**、`release` 路径及修订号等到插件配置文件中；即使整个项目目录（含 `.svn`）全部删除，依然能随时找到记录并一键还原。
5. **双模式一键还原（绝不还原 Cook 缓存）**：
   - **情况 A：本地仍保留 `.svn`** → 无需走网络重拉，直接基于本地 `.svn` 执行 `svn revert -R`（可选顺带 `svn update`）极速还原工作副本；
   - **情况 B：本地已无 `.svn`（全删或删了 `.svn`）** → 读取配置中记录的 SVN 仓库 URL 和本地路径，执行 `svn checkout` 重新拉取；
   - **Cook 隔离保证**：还原过程绝不恢复 `Saved/Cooked` 等 Cook 缓存文件（Cook 缓存留在 Zen Server 即可）。

---

## 二、跨插件耦合检查（严格遵循 `AGENTS.md`）

在动手前先明确本功能与其他插件的边界：
- **禁止顶层硬导入**：`plugins/oss_publisher/` 严禁出现 `from plugins.vcs_manager import ...` 或引用任何其他业务插件内部模块。
- **可选复用 `vcs.checker` 服务**：
  - `plugins/vcs_manager` 已通过 `PluginContext` 注册了 `"vcs.checker"` 服务（提供 `detect_repo`、`ensure_svn_cli`、`open_repo_checker`）。
  - 当瘦身前预检发现存在未提交改动（例如 `release` 尚未提交到 SVN）时，若 `context.has_service("vcs.checker")` 为 True，界面上显示 **「打开 SVN 检查面板提交…」** 按钮，点击调用 `context.get_service("vcs.checker").open_repo_checker(...)`。
  - 若 `vcs_manager` 插件被移除或禁用，该联动按钮自动隐藏，`oss_publisher` 零报错，且自带独立的轻量 `svn.exe` 探测逻辑（读取 `shutil.which("svn")`、`<GenericDataLocation>/UltraUnrealLauncher/vcs_tools.json` 及 Windows 常见路径）保证自身功能完整可用。
- **主程序零改动**：不修改 `launcher/` 任何代码。

---

## 三、目录结构与模块设计

为了避免 `plugins/oss_publisher/page.py`（当前已 1460 行）和 `worker.py` 继续膨胀，新增独立子包 `plugins/oss_publisher/slimming/`：

```text
plugins/oss_publisher/
├── page.py                        # 轻微改动：tabs 新增第 4 个页签「项目瘦身」，接入 SlimmingTab
├── worker.py                      # 轻微改动：接入 slim_* 后台动作路由
└── slimming/
    ├── __init__.py                # 子包导出
    ├── models.py                  # 数据结构：SlimCategory、SlimScanResult、SvnCheckReport、SlimRecord 等
    ├── store.py                   # 独立原子配置存储（oss_slim_records.json），记录项目本地路径与 SVN URL
    ├── analyzer.py                # 磁盘空间扫描与四大分类归类逻辑（支持大目录异步扫描与取消）
    ├── vcs_backend.py             # VCS 抽象协议（预留 Git 扩展点）+ SvnSlimBackend 实现
    ├── operations.py              # 核心执行器：安全预检、Windows 只读/长路径安全删除、Cleanup、双模式还原
    └── tab_widget.py              # 「项目瘦身」页签 UI（勾选表格、操作按钮、已记录可还原项目表）
```

---

## 四、核心功能详细设计

### 4.1 四大瘦身分类边界定义（`analyzer.py`）

以当前预设的 `project_root`（以及 `release_dir`）为基准，将目录内容划分为 4 个清晰可勾选的大项：

| 勾选 ID | 显示名称 | 默认勾选 | 覆盖范围 | 说明与风险等级 |
| :--- | :--- | :---: | :--- | :--- |
| `saved` | **Saved（含 Cook 与编译缓存）** | 是 | `<project_root>` 下的 `Saved`、`Intermediate`、`Binaries`、`DerivedDataCache` 及其他非核心构建/临时缓存目录（即除 `.svn`、`release` 及 `Config / Content / Source / Plugins / *.uproject` 外的缓存内容） | **低风险**：Cook 缓存已在 Zen Server 中，编译缓存可随时重建，安全可删 |
| `release` | **release（发布产物目录）** | 否 | 预设配置的 `release_dir`（若未填则默认 `<project_root>/release`） | **中风险（需上库）**：`release` 需提交至 SVN，删除前强制校验是否已提交干净 |
| `project_content` | **Content + 其他核心项目内容** | 否 | 严格限定为 `Config/`、`Content/`、`Source/`、`Plugins/` 及 `*.uproject` | **高风险（依赖 SVN 还原）**：删除前强制校验 SVN 干净；若保留 `.svn`，可离线 `revert -R` 极速还原 |
| `svn_meta` | **`.svn`（版本库元数据）** | 否 | `<project_root>/.svn` | **最高风险**：删除后将释放约一份项目体积，但后续还原需重新从远端 `svn checkout`；删除前强制先落盘记录 SVN URL 与本地路径 |

> **边界保护**：
> - 若 `release_dir` 位于 `project_root` 内部（例如 `D:\Proj\release`），扫描 `project_content` 时必须自动排除 `release_dir`，避免体积重复统计和误删。
> - 若 `release_dir` 位于 `project_root` 外部（独立目录），单独对其统计体积，并在需要时单独检查其 SVN 状态。
> - 严禁删除磁盘根目录或空路径（路径校验护栏：`project_root` 必须是非根目录、且在瘦身前需确认包含 `.uproject` 或有效记录）。

---

### 4.2 瘦身前 SVN 状态安全预检（`vcs_backend.py`）

1. **仓库类型探测**：
   - 检查 `project_root`（及必要时的 `release_dir`）是否存在 `.svn` 或 `.git`；
   - 若检测到 `.git` 且无 `.svn` → 提示「检测到 Git 仓库：Git 项目瘦身检查暂未实现，本期仅支持 SVN 仓库」，中止危险删除操作；
   - 若无版本控制 → 当用户勾选了 `project_content`、`release` 或 `svn_meta` 时，阻止执行并明确警告「未检测到 SVN 仓库，删除后无法通过 SVN 还原」（仅勾选 `saved` 时允许用户确认后清理）。
2. **SVN 干净度校验（`svn status --xml --non-interactive`）**：
   - 解析以下阻塞项并分类展示：
     - **已修改 / 新增 / 删除 / 替换 / 缺失**（`M / A / D / R / !`）
     - **冲突项**（`C` 或树冲突）
     - **工作副本锁定**（`wc-locked`）
     - **未纳入版本控制的文件（`?`）**：
       - **重点突出 `release` 目录下的 `?` 与 `M/A/D` 项**，明确提示“`release` 目录存在未提交到 SVN 的文件，请先提交后再瘦身”；
       - 工程核心目录（`Content`、`Source`、`Config`、`Plugins`、`*.uproject` 等）下的 `?` 项同样拦截提示；
       - 已被 SVN 忽略的目录（如 `Saved/`）不作为阻塞项。
3. **硬拦截 + 弹窗引导一键提交并自动继续瘦身**：
   - 检查未通过时，**完全硬拦截**，不提供“强制跳过删除”选项，避免误删不可恢复的本地改动或未上库的 `release` 产物；
   - 弹出专门的 **「发现未提交的 SVN 改动」确认窗口**：
     - 以可拖动列宽的表格（`QHeaderView.Interactive`）列出所有待提交/未纳入版本控制的文件（高亮标出 `release` 相关条目）；
     - 询问用户：**「是否先将这些改动提交到 SVN，提交完成后自动继续执行瘦身？」**，并提供提交说明输入框（带默认模板，如 `chore(release): 瘦身前提交本地改动与 release 产物`）；
     - 用户点击 **「是，提交并继续瘦身」**：后台自动对未版本化文件（含 `release` 下的新文件）执行 `svn add --force` 后执行 `svn commit`，**提交成功并复检 SVN 干净后，自动无缝继续执行瘦身删除**；若提交失败或遇到冲突，则中止瘦身并输出详细日志；
     - 用户点击 **「否（取消瘦身）」**：安全中止，不删除任何文件；
     - 若 `vcs.checker` 服务可用，弹窗底部同时提供辅助按钮 **「打开完整 SVN 检查面板…」** 供需要处理复杂冲突/过滤规则时使用。
   - **特例**：如果用户**仅勾选了 `Saved`**（未勾选 `.svn`、`Content + 其他核心项目内容`、`release`），因为 `Saved` 及编译缓存本身不受 SVN 管控，允许跳过 SVN 干净校验直接清理（仍弹出确认摘要）。

---

### 4.3 持久化还原档案（`store.py`）

为了在**全删项目（包括 `.svn`）**后仍能可靠还原，新增独立原子配置文件：
- **路径**：`<GenericDataLocation>/UltraUnrealLauncher/oss_slim_records.json`（与 `oss_publisher.json` 同目录，不影响现有预设导出/导入兼容性）
- **写入方式**：`tempfile.mkstemp` + `fsync` + `os.replace` 原子写入，损坏时不覆盖原文件。
- **数据结构（`schema_version: 1`）**：

```json
{
  "schema_version": 1,
  "records": [
    {
      "id": "normcase_path_hash",
      "project_name": "MyGame",
      "preset_id": "preset-uuid-if-any",
      "local_project_root": "D:\\Projects\\MyGame",
      "release_dir": "D:\\Projects\\MyGame\\release",
      "vcs_type": "svn",
      "svn_url": "https://svn.example.com/repos/MyGame/trunk",
      "svn_repo_root": "https://svn.example.com/repos/MyGame",
      "release_svn_url": "",
      "last_revision": "12345",
      "last_slim_at": "2026-12-02 19:20:00",
      "last_deleted_categories": ["saved", "release", "project_content", "svn_meta"],
      "last_freed_bytes": 48318382080
    }
  ]
}
```

- **强制落盘门禁**：
  - 在任何删除操作开始之前，通过 `svn info --xml` 获取精确 `svn_url`、`svn_repo_root`、`revision`，写入 `oss_slim_records.json` 并回读验证；
  - 若写入或获取 SVN URL 失败，**立即中止删除**，确保永不丢失还原线索。

---

### 4.4 双模式一键还原（且不还原 Cook 文件）（`operations.py`）

用户在「项目瘦身」页签点击 **「一键还原项目」**（或从底部的「已记录项目列表」选中某条记录点击 **「还原」**）时，按本地是否存在有效 `.svn` 自动分流：

1. **分支 A：本地仍存在 `.svn`（且 `svn info` 有效）**
   - 场景：瘦身时保留了 `.svn`，只删除了 `Content + 其他核心项目内容`、`release`、`Saved` 等。
   - 执行步骤：
     1. 若检测到工作副本锁定，先执行 `svn cleanup --non-interactive`；
     2. **仅执行本地 `svn revert -R <local_project_root>`**（直接从 `.svn/pristine` 离线极速恢复所有受控文件，包括 `Config`、`Content`、`Source`、`Plugins`、`*.uproject`、`release` 等）；
     3. **不执行 `svn update`**（拉取远端更新由 `vcs_manager` 等版本控制模块负责，职责清晰分离）。
   - 优点：完全离线、零网络流量、速度极快。

2. **分支 B：本地不存在 `.svn`（已全删或勾选删了 `.svn`）**
   - 场景：项目目录已被清空或整个文件夹已删除。
   - 执行步骤：
     1. 从 `oss_slim_records.json` 读取 `svn_url` 与 `local_project_root`，弹窗让用户二次确认仓库地址与目标本地路径（支持微调本地目标目录）；
     2. 自动创建不存在的目标父目录；
     3. 执行 `svn checkout --non-interactive <svn_url> <local_project_root>`（若目录中仅残存 `Saved` 等空壳或非受控目录，使用 `--force` 并在日志中明示）；
     4. 若记录中存在独立于 `project_root` 之外的 `release_svn_url`，一并询问/还原 `release_dir`。

3. **不还原 Cook 文件的保障**：
   - `Saved/Cooked` 正常情况下不在 SVN 版本库中，因此无论 `revert` 还是 `checkout` 都不会恢复 Cook 缓存；
   - 额外防线：若某些旧项目历史上误把 `Saved/Cooked` 提交进过 SVN，还原阶段可检测或支持跳过/提示，并绝不主动从任何备份恢复 `Saved/Cooked`。

---

### 4.5 SVN 仓库清理（Cleanup + Vacuum Pristines）（`vcs_backend.py`）

针对“版本过多时 `.svn` 体积非常大”的痛点，提供专门的 **「清理 SVN 仓库」** 功能：
1. **清理前**：统计 `<project_root>/.svn` 当前体积（重点关注 `.svn/pristine`）。
2. **执行命令**：
   - 执行 `svn cleanup --vacuum-pristines --non-interactive <project_root>`（该命令会同时完成标准 cleanup 解除锁 + 回收所有不再被引用的历史 pristine 副本）。
   - 版本兼容：若检测到本地 `svn.exe` 版本 `< 1.9` 不支持 `--vacuum-pristines`，自动回退执行 `svn cleanup` 并在日志中明确提示升级 SlikSVN / TortoiseSVN CLI 以启用 pristine 瘦身。
3. **清理后**：重新统计 `.svn` 体积，在界面和日志中直接展示：`清理前 XX GB → 清理后 XX GB（本次释放 XX GB）`。

---

### 4.6 安全删除与后台异步执行

- **Windows 只读文件与长路径处理**：`.svn` 内部大量文件带有只读属性，删除时使用专用递归删除函数（遇 `PermissionError` 自动 `os.chmod(..., stat.S_IWRITE)` 后重试，超长路径自动加 `\\?\` 前缀）。
- **取消与进度反馈**：所有扫描、SVN 命令、删除、还原均通过 `worker.py`（`QProcess`）异步执行，实时发送 JSONL 日志事件到右侧日志面板与状态栏，不卡死主界面；支持取消长耗时任务（如 `svn checkout`）。
- **表格规范（`AGENTS.md`）**：页签内所有 `QTableWidget`（瘦身勾选表、阻塞文件表、已记录项目表）均统一使用 `QHeaderView.ResizeMode.Interactive`，支持鼠标拖动列宽并允许横向滚动。

---

## 五、UI 原型草图（「项目瘦身」页签）

```text
[ 本地打包 ] [ 发布参数 ] [ 存储与凭证 ] [ ★ 项目瘦身 ]
------------------------------------------------------------------------
当前项目：D:\Projects\MyGame   |   Release：D:\Projects\MyGame\release
SVN 仓库：https://svn.example.com/repos/MyGame/trunk  (r12345)   状态：本地干净 / 未检查
[ 扫描体积 ]  [ SVN 状态预检 ]  [ 清理 SVN 仓库 (Cleanup) ]  [ 打开 SVN 面板… ]*
------------------------------------------------------------------------
可勾选瘦身项（表格，列宽可拖动）：
[勾选] | 分类名称                 | 路径摘要                  | 占用体积  | 状态与风险提示
[✓]   | Saved（含 Cook 缓存）     | Saved/                    | 18.4 GB  | Cook 已在 Zen，安全可删
[ ]   | release（发布产物）       | release/                  |  6.2 GB  | 需先确认已提交至 SVN
[ ]   | Content + 其他项目内容    | Content/ Source/ Config/… | 24.1 GB  | 删前校验 SVN 干净
[ ]   | .svn（版本库元数据）      | .svn/ (含 pristine)       | 27.8 GB  | 删后还原需重新 checkout

已勾选预计释放：18.4 GB        [ 执行项目瘦身… ]   [ 一键还原项目… ]
------------------------------------------------------------------------
已记录的项目瘦身/还原档案（即使全删也可在此一键还原，表格列宽可拖动）：
项目名 | 本地路径 | SVN 仓库地址 | 本地现状(有.svn / 已全删) | 上次瘦身时间 | 操作
MyGame | D:\...   | https://...  | 已全删（需重新拉取）      | 2026-12-02   | [还原] [删除记录]
```
> 注：带 `*` 的「打开 SVN 面板…」仅在 `vcs_manager` 插件可用时显示。

---

## 六、分阶段实施计划

1. **阶段 1：数据模型、持久化与磁盘分析（`models.py` / `store.py` / `analyzer.py`）**
   - 实现四大分类识别、`release_dir` 内外路径去重、体积统计、Windows 只读安全删除、`oss_slim_records.json` 原子读写。
2. **阶段 2：SVN 预检、Cleanup 与双模式还原后端（`vcs_backend.py` / `operations.py`）**
   - 实现 `svn.exe` 独立探测、SVN 状态 XML 解析（重点标出 `release` 未提交项）、`svn cleanup --vacuum-pristines`、双模式还原（`revert` vs `checkout`）及不还原 Cook 保护。
3. **阶段 3：Worker 路由与 UI 页签集成（`worker.py` / `tab_widget.py` / `page.py`）**
   - 在 `page.py` 新增第 4 个页签「项目瘦身」，接入异步进度/日志流与可选 `vcs.checker` 联动按钮。
4. **阶段 4：自动化测试与验收（`tests/test_oss_slimming.py`）**
   - 覆盖：目录体积扫描、未提交（含 `release` 未提交）拦截、删除前强制落盘、全删后 `checkout` 还原、保留 `.svn` 时 `revert` 还原、不还原 `Saved/Cooked`、Cleanup 释放统计、无 `vcs_manager` 时零报错降级、表格列宽 `Interactive` 校验。

---

## 七、已确认的需求决策

1. **目录归类边界**：`Intermediate`、`Binaries`、`DerivedDataCache` 等构建/缓存目录全部归入 **`Saved`（缓存类）** 一并清理；只有 **`Config`、`Content`、`Source`、`Plugins`、`*.uproject`** 属于 **`Content + 其他核心项目内容`**。
2. **未提交改动的拦截策略**：采用**硬拦截**（禁止跳过）；拦截后弹窗列出改动并询问是否立即提交，用户点击「是」后自动执行提交，**提交成功并复检干净后自动继续执行瘦身清理**。
3. **保留 `.svn` 时的还原行为**：**只执行本地 `svn revert -R`**，不执行 `svn update`（`update` 交由版本控制模块处理）。
4. **文档先行提交**：先将跨主机开发声明与本计划文档提交推送到 `origin/master`，再进入编码实现阶段。
