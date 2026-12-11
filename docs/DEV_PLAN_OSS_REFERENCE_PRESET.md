# 开发计划：OSS 发布管理新增独立参考预设与「从参考预设新建」

> 通俗说明见 [SIMPLE_DEVDOC.MD](../SIMPLE_DEVDOC.MD)

---

## 一、需求背景与长期演进目标

### 1.1 当前痛点与本期目标
在日常使用「OSS 发布管理（`oss_publisher`）」对接多个虚幻引擎（UE）项目时，每接入一个新项目都需要重复填写相似的工程根目录前缀、Release 路径、发布参数、本地/云端存储开关、存储服务商及打包参数，操作繁琐且容易漏配。

本期在「OSS 发布管理」中新增以下核心能力：
1. **独立的「参考预设（默认模板）」配置**：在预设体系之外维护一套可随时修改并持久化的默认参考模板（支持路径与命名字段中的 `*` 通配符占位符）。
2. **「从参考预设新建…」一键生成与落盘（方案 A）**：用户在顶部预设栏点击「从参考预设新建…」，仅需输入 **SVN 仓库地址**（如 `https://desktop-s1pa6na:8443/svn/TEST`），系统即自动：
   - 提取 SVN 地址末级目录名（`TEST`）；
   - 将参考预设中的 `*` 替换为 `TEST`（例如出厂默认 `UE 工程根目录 = F:\UnrealProject\*` 自动计算为 `F:\UnrealProject\TEST`）；
   - 自动推导 `Release 目录`（默认 `F:\UnrealProject\TEST\Release`，若参考预设配置了带 `*` 的模板则按模板替换）；
   - 自动填写发布参数中的 **预设名称**、**工程名** 与 **工程 Prefix**；
   - 完整继承参考预设的 **存储与凭证开关（本地存储 / 云端存储，出厂默认均开启）** 及所有本地打包/发布参数；
   - 点击确认后**直接保存为一条新预设并自动选中**，无需再手动点击「保存预设」。

### 1.2 长期演进目标（为 AutoPack 铺路）
用户最终目标是在「AutoPack（自动打包）」中**只需输入一个 SVN 仓库地址即可直接完成全自动打包**。  
为支持后续平滑演进，本期严格遵循“底层逻辑下沉到 `oss_publisher` 配置层与服务层”的原则：
- 模板持久化、SVN 末级目录提取、`*` 占位符展开与一键创建预设能力全部封装在 `plugins/oss_publisher/config_store.py` 与 `plugins/oss_publisher/service.py`（`oss.publisher` 服务）中；
- 本期**暂不改动 `plugins/auto_pack/`**，待本阶段「OSS 发布管理」一键自动化稳定落地后，下一阶段 AutoPack 即可通过 `PluginContext.get_service('oss.publisher')` 零耦合直接复用。

---

## 二、跨插件耦合检查（遵守 `AGENTS.md`）

1. **改动范围严格收敛**：
   - 本期代码修改仅限 `plugins/oss_publisher/`（`config_store.py`、`service.py`、`page.py`、`__init__.py`、`README.md`）及新增单测 `tests/test_oss_reference_preset.py`。
   - 不修改主程序 `launcher/`，不修改 `plugins/auto_pack/` 或其他业务插件。
2. **零顶层硬导入 & 预设列表零污染**：
   - `reference_preset` 存储在 `oss_publisher.json` 顶层独立字段中，**不混入 `presets` 数组**。
   - 如此可确保：
     - 主界面预设下拉框中不会出现含 `*` 的模板预设，避免用户误用模板直接打包到 `F:\UnrealProject\*`；
     - `OssPublisherService.list_presets()` 返回的仍是纯业务预设列表，不会污染 AutoPack 或其他消费方的预设选择器。
3. **跨插件服务边界清晰**：
   - `OssPublisherService` 新增标准接口 `get_reference_preset()`、`save_reference_preset()`、`preview_preset_from_reference()`、`create_preset_from_reference()`，供未来 AutoPack 等插件通过 `PluginContext.get_service('oss.publisher')` 松耦合调用。

---

## 三、核心数据模型与算法设计（`plugins/oss_publisher/config_store.py`）

### 3.1 `oss_publisher.json` 存储结构与兼容性
- 保持 `schema_version: 1` 不变，保持对存量配置文件 100% 向下兼容：
  ```json
  {
    "schema_version": 1,
    "presets": [ ... ],
    "last_preset_id": "...",
    "reference_preset": { ... }
  }
  ```
- 若既有配置文件缺少 `reference_preset` 字段，加载时自动使用 `default_reference_preset()`，并在下次 `save()` 时按需落盘（也可在未修改时保持兼容读取）。
- 参考预设字段集合复⽤ `PRESET_FIELDS - {'id'}`（或固定占位 ID 校验后剔除 `id`），**严禁持久化任何敏感凭证**（`OSS_ACCESS_KEY_ID`、`OSS_ACCESS_KEY_SECRET`、`OSS_SECURITY_TOKEN`、`DOGECLOUD_ACCESS_KEY`、`DOGECLOUD_SECRET_KEY`）。

### 3.2 出厂默认参考预设：`default_reference_preset()`
定义常量：
- `DEFAULT_REFERENCE_PROJECT_ROOT = r'F:\UnrealProject\*'`（按用户确认，当前阶段暂时写死为出厂默认值；用户可随时在「参考预设设置…」中修改并持久化覆盖）

`default_reference_preset()` 返回的默认参考预设包含以下关键默认值：
- `project_root`: `r'F:\UnrealProject\*'`
- `release_dir`: `''`（留空表示自动根据展开后的 `project_root` 推导为 `<project_root>\Release`）
- `preset_name`: `''`（留空表示自动使用提取名；若填写含 `*` 模板如 `*_Shipping` 则替换 `*`）
- `project_name`: `''`（留空表示自动使用提取名；若填写含 `*` 模板则替换 `*`）
- `prefix`: `''`（留空表示自动使用提取名；若填写含 `*` 模板则替换 `*`，避免不同项目上传云端时相互覆盖）
- `enable_local_store`: `True`（出厂默认开启本地存储）
- `enable_cloud_store`: `True`（出厂默认开启云端存储）
- `storage_provider`: `'dogecloud'`
- `local_store_dir`: `''`（当 `enable_local_store=True` 且该字段为空时，新建预设时自动回退读取系统环境变量 `LOCAPACHPATH`）
- `endpoint` / `region` / `bucket` / `cdn_base_url`: `''`
- `channel`: `'stable'`
- `concurrency`: `4`
- `latest_cache_control`: `'public, max-age=30, must-revalidate'`
- 其余本地打包与防膨胀字段全部继承 `LOCAL_PACK_DEFAULTS`（`pack_mode='io'`、`pack_strategy='patch'`、`split_pak_size_mb=256`、`io_compression_format='Zlib'`、`cook_config='Shipping'`、`shader_formats=['SM6']`、`clean_cooked_before_full_cook=True`、`prune_orphan_cooked_after_stage=True` 等）。

> **校验规则**：对 `reference_preset` 使用与 `ConfigStore._clean` 同源的字段白名单与类型/范围校验（支持含 `*` 路径及任意有效配置值，但不允许无效枚举值或超限数值）。

### 3.3 SVN 末级目录提取：`extract_project_name_from_svn_url(svn_url: str) -> str`
输入示例：`https://desktop-s1pa6na:8443/svn/TEST` 或 `https://desktop-s1pa6na:8443/svn/TEST/` 或 `svn://192.168.1.10/repos/My%20Game/`。

提取与清洗步骤：
1. `raw = str(svn_url or '').strip()`；若为空，抛出 `ValueError('请输入 SVN 仓库地址')`。
2. 使用 `urllib.parse.urlparse(raw)` 解析路径（同时兼容无 scheme 的异常输入校验，要求包含有效仓库路径）：
   - 去除 `parsed.path` 末尾所有 `/` 与 `\`；
   - 按 `/`（兼顾反斜杠归一）切分非空路径段，取最后一个有效段 `segment`；
   - 对 `segment` 执行 `urllib.parse.unquote(segment).strip()`。
3. 合法性校验：
   - 不能为空；
   - 不能为 `.` 或 `..`；
   - 不能包含 Windows 非法文件名字符（`< > : " / \ | ? *`）或控制字符，不能以空格或 `.` 结尾；
   - 校验不通过时抛出明确中文 `ValueError`，引导用户检查 SVN 地址。
4. 典型结果：`https://desktop-s1pa6na:8443/svn/TEST` → `'TEST'`。

### 3.4 模板实例化算法：`materialize_preset_from_reference(...)`
函数签名：
```python
def materialize_preset_from_reference(
    reference_preset: dict[str, Any] | None,
    svn_url: str,
    *,
    existing_names: set[str] | None = None,
    default_local_store_dir: str = '',
    preset_name_override: str = '',
) -> dict[str, Any]:
```
展开与推导规则：
1. **合并模板基准**：以 `default_reference_preset()` 为底，覆盖合并传入的 `reference_preset` 并执行字段清洗。
2. **提取项目标识**：`extracted_name = extract_project_name_from_svn_url(svn_url)`。
3. **通配符 `*` 替换辅助函数**：`_expand_placeholder(template: str, name: str) -> str` 将字符串中的 `*` 替换为 `name`。
4. **工程根目录（`project_root`）**：
   - 取模板 `project_root`（若为空则默认回退 `DEFAULT_REFERENCE_PROJECT_ROOT` 即 `F:\UnrealProject\*`）；
   - 将其中的 `*` 替换为 `extracted_name`，并使用 `os.path.normpath`（或 `Path`）规范化分隔符，例如 `F:\UnrealProject\*` → `F:\UnrealProject\TEST`。
   - 若用户编辑了不含 `*` 的目录（如 `F:\UnrealProject`），保留原值或按模板直出（**界面与文档中明确提示 `*` 会被替换为提取出的工程名**）。
5. **Release 目录（`release_dir`）**：
   - 若模板中 `release_dir` 非空：对模板 `release_dir` 执行 `*` 替换并规范化路径；
   - 若模板中 `release_dir` 为空：自动根据展开后的 `project_root` 推导为 `str(Path(expanded_root) / 'Release')`，得出 `F:\UnrealProject\TEST\Release`。
6. **其他可含 `*` 的路径与标识字段**：
   - 支持在 `build_dir`、`cooked_dir`、`local_store_dir`、`cdn_base_url`、`endpoint` 等字符串字段中出现 `*` 时一并替换为 `extracted_name`。
7. **工程名、预设名称与 Prefix**：
   - `project_name`：若模板值为空则取 `extracted_name`，否则对模板值替换 `*`。
   - `prefix`：若模板值为空则取 `extracted_name`（或 `project_name`），否则对模板值替换 `*`。
   - `preset_name`：若传入非空 `preset_name_override` 则优先使用；否则若模板 `preset_name` 非空则对其替换 `*`；否则使用 `extracted_name`。
   - **重名处理**：对比 `existing_names`（忽略大小写去重），若已存在则自动生成 `TEST (2)`、`TEST (3)`……确保不与现有预设重名。
8. **存储与凭证开关及本地存储目录**：
   - `enable_local_store`、`enable_cloud_store`、`storage_provider`、`bucket`、`endpoint`、`region`、`cdn_base_url`、`channel`、`concurrency`、`latest_cache_control` 全部严格依照 `reference_preset` 的设置继承。
   - 若 `enable_local_store` 为 `True` 且展开后的 `local_store_dir` 为空，则自动填入 `default_local_store_dir`（由 `service.py` 通过 `resolve_local_patch_path()` 读取环境变量 `LOCAPACHPATH` 提供）。
9. **最终校验**：
   - 分配新 `id = uuid4().hex`，写入 `svn_url = clean_svn_url`，并通过 `ConfigStore._clean([candidate])[0]` 校验返回完整合规预设字典。

---

## 四、服务层扩展（`plugins/oss_publisher/service.py`）

在 `OssPublisherService` 中新增以下公开方法，供 UI 与后续 AutoPack 统一调用：

1. `get_reference_preset() -> dict[str, Any]`
   - 读取当前 `ConfigStore.reference_preset`（未配置时返回 `default_reference_preset()` 的深拷贝），同时可附带/配合环境变量 `LOCAPACHPATH` 状态供展示。
2. `save_reference_preset(preset: dict[str, Any]) -> dict[str, Any]`
   - 清洗并保存 `store.reference_preset`，原子写入 `oss_publisher.json`。
3. `preview_preset_from_reference(svn_url: str, *, reference_preset: dict[str, Any] | None = None, preset_name: str = '') -> dict[str, Any]`
   - **纯只读预览（不写盘）**：返回提取的 `extracted_name`、生成的完整 `preset` 字段预览，以及 `env_var`（`LOCAPACHPATH`）、`env_value` 等辅助信息，供弹窗实时预览使用。
4. `create_preset_from_reference(svn_url: str, *, preset_name: str = '', reference_preset: dict[str, Any] | None = None) -> dict[str, Any]`
   - **方案 A 落盘逻辑**：
     1. 读取当前 `store` 的 `presets`（收集既有 `preset_name` 避免重名）与有效 `reference_preset`；
     2. 调用 `materialize_preset_from_reference(...)` 生成新预设（自动注入 `resolve_local_patch_path()`）；
     3. 追加到 `store.presets`，设置 `store.last_preset_id = new_preset['id']` 并调用 `store.save()`；
     4. 若当前已挂载 `OssPublisherPage`，调用 `page.reload_presets_from_store(select_id=new_preset['id'])` 刷新下拉列表并立即选中新创建的预设；
     5. 返回 `{'extracted_name': ..., 'preset': ..., 'env_var': ..., 'env_value': ...}`。

---

## 五、界面与交互设计（`plugins/oss_publisher/page.py`）

### 5.1 顶部预设工具栏调整
现有预设栏包含：`预设下拉框`、`新建预设`、`保存预设`、`另存为预设…`、`从文件读取预设…`、`删除预设`。  
新增两个按钮并纳入 `self.preset_buttons`（后台任务执行期间统一禁用）：
1. **「从参考预设新建…」**（紧跟在「新建预设」之后）：打开 `CreateFromReferencePresetDialog`。
2. **「参考预设设置…」**（置于预设栏合适位置）：打开 `ReferencePresetDialog`。
- 原有 **「新建预设」** 按钮行为完全保留，不做破坏性修改。

### 5.2 「参考预设设置…」弹窗（`ReferencePresetDialog`）
为用户提供完整、直观的可视化模板编辑界面，包含三组配置（与主页面字段语义一致）：
1. **模板说明提示条**：明确说明可在路径/命名中使用 `*` 作为 SVN 末级目录占位符（例如 `F:\UnrealProject\*` → 输入 `.../svn/TEST` 时展开为 `F:\UnrealProject\TEST`）。
2. **基础路径与发布模板**：
   - `UE 工程根目录模板`（默认 `F:\UnrealProject\*`，支持浏览基准目录并自动追加 `\*` 快捷辅助）
   - `Release 目录模板`（留空则自动生成 `<工程根目录>\Release`）
   - `预设名称模板` / `工程名模板` / `工程 Prefix 模板`（均注明：留空自动填提取名，支持 `*`）
   - `渠道` / `并发数` / `入口缓存策略`
3. **存储与凭证默认开关**：
   - `本地存储（FSStore）` 勾选框（出厂默认勾选） + `本地存储目录模板`（注明：留空时新建自动读取 `LOCAPACHPATH`）
   - `云端存储（多吉云 / 阿里云 OSS）` 勾选框（出厂默认勾选） + `存储服务商`、`OSS Endpoint`、`Region`、`Bucket`、`CDN 下载地址`
   - 动态联动禁用态：取消勾选云端/本地或切换多吉云/阿里云时，与主页面 `_storage_mode()` 保持一致。
4. **本地打包参数模板**：
   - `打包格式`、`分包上限 MB`、`IoStore 压缩格式`、`Cook 配置档`、`着色器格式（SM6 / SM5 / 沿用工程设置）`、`MSVC 工具链`、`补丁包/膨胀率阈值`、`Cooked 防膨胀两个开关`、`build_dir / cooked_dir / engine_dir / unrealpak_path`。
5. **底部操作按钮**：
   - **「从当前页面导入」**：把主界面当前选中的参数快速填入模板（可保留用户已填的 `*` 规则或供二次微调），大幅降低初次配置成本；
   - **「恢复出厂默认」**：重置为 `default_reference_preset()`（`F:\UnrealProject\*`、本地+云端均开启、多吉云等）；
   - **「保存参考预设」** / **「取消」**。

### 5.3 「从参考预设新建…」弹窗（`CreateFromReferencePresetDialog`）
1. **输入区**：
   - `SVN 仓库地址 *`：单行输入框（支持自动 `strip()`，实时触发预览计算），示例占位提示：`例如：https://desktop-s1pa6na:8443/svn/TEST`；
   - `预设名称（可选覆盖）`：留空则按参考预设/SVN 末级名自动填写。
2. **实时推导预览区**（随输入即时更新，只读展示）：
   - 提取目录名（例如 `TEST` 或校验错误提示）
   - `UE 工程根目录`（例如 `F:\UnrealProject\TEST`）
   - `Release 目录`（例如 `F:\UnrealProject\TEST\Release`）
   - `预设名称` / `工程名` / `工程 Prefix`
   - `存储模式与目标`（例如：`本地存储（开启）+ 云端存储（开启 · 多吉云）`，以及本地目录/Bucket 摘要）
   - `本地打包参数摘要`（打包格式、策略、分包上限、Cook 配置档、着色器等）
3. **操作区**：
   - 左侧提供 **「编辑参考预设…」** 快捷按钮：不关闭新建窗口即可修改参考预设，保存后立即刷新当前预览结果；
   - 右侧提供 **「创建并保存预设」**（方案 A：直接保存并选中新预设，同时刷新主页面 `notice` 提示）与 **「取消」**。

---

## 六、实施步骤、跨主机交接与版本管理

1. **跨主机交接（遵守 `AGENTS.md`）**：
   - 本期涉及 `plugins/oss_publisher/`，在用户确认本计划后、修改任何代码前，先更新 [OSS_DEV_HANDOFF.md](../OSS_DEV_HANDOFF.md) 声明正在开发「独立参考预设与从参考预设新建」，并经用户确认后提交推送至远端。
2. **分步代码实现**：
   - **Step 1 (`config_store.py`)**：新增 `DEFAULT_REFERENCE_PROJECT_ROOT`、`default_reference_preset()`、`extract_project_name_from_svn_url()`、`materialize_preset_from_reference()`，扩展 `ConfigStore` 读写与校验 `reference_preset`。
   - **Step 2 (`service.py`)**：在 `OssPublisherService` 实现 `get_reference_preset()`、`save_reference_preset()`、`preview_preset_from_reference()`、`create_preset_from_reference()`，并在页面打开时复用服务或保持状态同步。
   - **Step 3 (`page.py`)**：实现 `ReferencePresetDialog` 与 `CreateFromReferencePresetDialog`，接入顶部预设栏按钮与后台忙态联动。
   - **Step 4 (`tests/test_oss_reference_preset.py`)**：编写完整单元测试与 UI 交互测试。
3. **插件版本与文档收口**：
   - 同步更新 `plugins/oss_publisher/__init__.py` 中 `PluginInfo.version` 由 `'1.6'` 升至 `'1.7'`；
   - 更新 `plugins/oss_publisher/README.md` 顶部记录 `v1.7` 变更说明；
   - 测试全部通过后更新 `OSS_DEV_HANDOFF.md` 释放跨主机占用。

---

## 七、测试与验收方案

### 7.1 新增单元测试与 UI 测试（`tests/test_oss_reference_preset.py`）
1. **SVN 地址提取测试**：
   - 标准 HTTPS / SVN 地址（如 `https://desktop-s1pa6na:8443/svn/TEST`）、带尾斜杠 `.../TEST/`、含 URL 编码字符、空输入与非法路径拦截报错。
2. **参考预设存储与兼容性测试**：
   - 旧版无 `reference_preset` 的 `oss_publisher.json` 加载后自动回退 `default_reference_preset()`（`F:\UnrealProject\*`、`enable_local_store=True`、`enable_cloud_store=True`）；
   - 修改并保存 `reference_preset` 后重载完整保留，且 `presets` 列表不被污染；
   - 确认敏感凭证字段不会被序列化进 `reference_preset`。
3. **模板展开与防重名测试**：
   - 验证 `F:\UnrealProject\*` → `F:\UnrealProject\TEST`、`release_dir` → `F:\UnrealProject\TEST\Release`、`preset_name` / `project_name` / `prefix` 自动填充；
   - 验证显式配置含 `*` 的 `release_dir` / `preset_name` 模板替换；
   - 验证开启本地存储且未指定目录时自动读取 `LOCAPACHPATH`；
   - 验证连续两次以同一 SVN 地址新建时自动防重名（`TEST`、`TEST (2)`）；
   - 验证参考预设关闭云端或关闭本地存储时，新建预设严格跟随该开关。
4. **服务层与 UI 弹窗集成测试（无头 Qt 测试）**：
   - 验证 `OssPublisherService.create_preset_from_reference()` 落盘并联动 `OssPublisherPage` 自动选中新预设；
   - 验证页面顶部存在「从参考预设新建…」与「参考预设设置…」按钮，弹窗输入 SVN 地址可实时预览，确认后按方案 A 直接保存并出现在下拉列表中；
   - 验证 `ReferencePresetDialog` 支持修改模板、从当前页面导入与恢复出厂默认。

### 7.2 回归验证命令（使用项目 `.conda` 环境）
```powershell
.conda\python.exe -m unittest tests/test_oss_reference_preset.py tests/test_oss_dual_store_and_quick_init.py tests/test_oss_svn_url_and_services.py tests/test_oss_startup_performance.py tests/test_plugin_versions.py -v
```
同时运行一次主程序与 `oss_publisher` 插件加载/页面切换冒烟测试，确保全部通过。
