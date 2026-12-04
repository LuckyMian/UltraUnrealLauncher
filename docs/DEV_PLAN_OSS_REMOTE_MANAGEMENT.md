# 开发计划：「OSS 发布管理」默认多吉云、远端工程移除与远端瘦身（仅留最新版）

> **文档路径**：`docs/DEV_PLAN_OSS_REMOTE_MANAGEMENT.md`
> **状态**：规划完成，待确认后实施
> **涉及模块**：`plugins/oss_publisher/`、`tests/`

---

## 一、需求背景与目标

在日常使用「OSS 发布管理」向多吉云（DogeCloud）发布多个 UE 工程版本时，存在三项高频诉求：

1. **存储与凭证默认改为多吉云（DogeCloud）**：
   - 当前默认存储服务商为阿里云 OSS，新建预设或首次打开时每次都需手动切换为多吉云。
   - 目标：将默认存储服务商统一改为 **多吉云 (`dogecloud`)**，同时 100% 保持已保存为 `aliyun_oss` 的历史预设与 CLI `--provider aliyun_oss` 兼容。
2. **新增「移除远端文件」功能**：
   - 点击按钮弹出窗口，输入**工程名称**（远端 Prefix），先扫描预览该工程在远端的所有文件数量与体积，经二次确认后彻底移除该工程在远端存储上的全部文件。
3. **新增「远端瘦身」功能（只保留最新版本）**：
   - 点击按钮弹出窗口，输入**工程名称**（远端 Prefix），精准识别该工程各渠道当前最新版本及其引用的全部内容寻址对象，将所有旧版本清单与不再被引用的旧对象安全移除，仅保留最新版本以释放云端存储空间。

---

## 二、架构与安全红线（遵循 `AGENTS.md`）

1. **模块边界与跨插件耦合检查**：
   - 改动严格限定在 `plugins/oss_publisher/` 与 `tests/` 目录内，不修改主程序 `launcher/`。
   - 不新增任何跨插件硬 `import` 或跨插件服务耦合。
2. **表格列宽约定**：
   - 弹窗内预览表格表头统一使用 `QHeaderView.Interactive`，支持鼠标拖动调整列宽。
3. **多主机协作约定**：
   - 正式修改代码前先更新 `OSS_DEV_HANDOFF.md` 并提交推送至远端。
4. **云端删除安全红线（防误删机制）**：
   - **禁止空 Prefix**：`project_prefix` 必须经 `contract.validate_relative_path()` 校验为非空合法路径，严禁为空或根目录，彻底杜绝误删整个 Bucket。
   - **先预览后执行**：所有删除操作均拆分为 `plan`（只读扫描预览）与 `execute`（确认执行）两步。
   - **瘦身 Mark-and-Sweep 保护**：远端对象按 SHA-256 内容寻址共享，必须遍历该工程下**所有活跃渠道**（`<prefix>/channels/*/latest.json`）及其指向的最新 `manifest.json`，完整校验通过后才构造保留集合；若无有效 `latest.json` 或任意最新清单校验失败，**直接硬拦截中止，绝不误删线上版本**。
   - **安全删除顺序**：瘦身执行时先删除旧版 `manifests/*.json`，再删除不再被引用的 `objects/sha256/...`，确保即使中途取消也不会产生悬空损坏清单。
   - **未知文件保护**：远端瘦身仅清理 `<prefix>/manifests/` 与 `<prefix>/objects/` 下的过期文件，不误删工程前缀下其他自定义文件。
   - **凭证脱敏**：所有列举/删除错误均经过存储适配器与 `worker.py` 的密钥脱敏处理。

---

## 三、技术方案设计

### 3.1 默认存储服务商切换为多吉云（`dogecloud`）

| 文件 | 改动内容 |
| :--- | :--- |
| `plugins/oss_publisher/page.py` | `self.storage_provider` 下拉框将 `'多吉云 (DogeCloud)', 'dogecloud'` 置顶为默认选项；新建预设、重置表单、缺省回退均改为 `'dogecloud'`（保留历史预设中显式保存的 `'aliyun_oss'`） |
| `plugins/oss_publisher/config_store.py` | 预设清洗 `_clean()` 中 `storage_provider` 缺省回退改为 `'dogecloud'`；已显式保存 `'aliyun_oss'` 的预设原样保留 |
| `plugins/oss_publisher/worker.py` | `make_store()` 默认服务商改为 `'dogecloud'`（仍支持 `STORAGE_PROVIDER` 环境变量与参数覆盖） |
| `plugins/oss_publisher/cli.py` | `--provider` 帮助文案与默认值同步改为 `dogecloud` |

### 3.2 对象存储适配层扩展列举与批量删除能力

在 `plugins/oss_publisher/core/storage.py` 中新增数据类与抽象方法：
- 新增 `@dataclass(frozen=True) class ObjectEntry: key: str; size: int`
- 为 `ObjectStore` 新增方法（并提供清晰契约）：
  - `list_objects(self, prefix: str) -> list[ObjectEntry]`：按前缀分页列举全部对象。
  - `delete_objects(self, keys: list[str]) -> list[str]`：批量删除指定对象键（返回删除失败的 key 列表或抛出明确异常）。

各存储后端实现：
1. **`DogeCloudStore` (`dogecloud_store.py`)**：
   - `list_objects(prefix)`：基于 `_s3_call('list_objects_v2', Prefix=..., ContinuationToken=...)` 循环分页列举，自动兼容临时凭证过期刷新。
   - `delete_objects(keys)`：每批最多 1000 个调用 `_s3_call('delete_objects', Delete={'Objects': [...], 'Quiet': True})`；检查返回 `Errors` 字段汇总失败项（必要时单键回退重试）。
2. **`OSSStore` (`oss_store.py`)**：
   - `list_objects(prefix)`：使用 `alibabacloud_oss_v2` 的 `list_objects_v2` 分页列举。
   - `delete_objects(keys)`：每批最多 1000 个调用 `delete_multiple_objects`（或循环 `delete_object`）。
3. **`FSStore` (`storage.py`)**：
   - `list_objects(prefix)`：安全遍历 `self.root / prefix`，跳过 `.meta.json` 旁路文件并拒绝符号链接。
   - `delete_objects(keys)`：删除目标文件及其 `.meta.json` 旁路文件，并自底向上清理空目录（不删除 `self.root`）。
4. **`MemStore` (`storage.py`)**：
   - 完整实现内存版 `list_objects` 与 `delete_objects`，支撑全套零网络单元测试。

### 3.3 核心业务逻辑：`plugins/oss_publisher/core/remote_ops.py`（新增）

1. **移除远端工程全部文件**：
   - `plan_remote_delete(store, project_prefix, *, cancel_event=None) -> RemoteDeletePlan`：
     - 校验 `project_prefix` 非空合法；
     - 列举 `<project_prefix>/` 下全部对象，统计 `total_objects`、`total_bytes`、`channels`、`manifests` 与明细列表。
   - `execute_remote_delete(store, project_prefix, *, batch_size=500, on_event=None, cancel_event=None) -> RemoteDeleteResult`：
     - 按批次删除对象，实时发送 `progress` 事件（`phase='remote_delete'`）与汇总日志，支持中途取消。
2. **远端瘦身（仅保留最新版本）**：
   - `plan_remote_prune(store, project_prefix, *, cancel_event=None) -> RemotePrunePlan`：
     - 列举 `<project_prefix>/` 全部对象；
     - 查找所有 `<project_prefix>/channels/<ch>/latest.json`，若为空则抛出 `ERR_REMOTE_NO_LATEST` 拦截；
     - 读取并严格校验每个渠道的 `latest.json` 及对应 `manifests/<ver>.json`（任一损坏或缺失则抛出 `ERR_INTEGRITY` 中止）；
     - 汇总 `keep_keys`（全部活跃 `latest.json` + 最新 `manifest.json` + 最新清单引用的全部 `object_key`）；
     - 计算 `delete_manifest_keys`（旧版本 `manifests/*.json`）与 `delete_object_keys`（不再被任何最新清单引用的 `objects/...`），并统计保留渠道/版本、保留体积、旧版本列表与预计释放空间。
   - `execute_remote_prune(store, project_prefix, *, batch_size=500, on_event=None, cancel_event=None) -> RemotePruneResult`：
     - 先执行一次 `plan_remote_prune` 确认最新安全集合；
     - 按「先删旧 `manifests/*.json` → 再删孤立 `objects/...`」顺序分批删除，实时发射 `progress` 事件（`phase='remote_prune'`），支持中途取消。

### 3.4 Worker、CLI 与 UI 交互

1. **Worker (`worker.py`)**：新增 4 个后台操作路由（复用现有凭证脱敏、临时凭证注入与取消机制）：
   - `remote_delete_plan` / `remote_delete_execute`
   - `remote_prune_plan` / `remote_prune_execute`
2. **CLI (`cli.py`)**：新增 `remote-delete` 与 `remote-prune` 子命令（默认 `--dry-run` 预览，需显式 `--confirm` 执行删除）。
3. **UI (`page.py` + `remote_dialog.py`)**：
   - 在「存储与凭证」页签底部新增 **「远端维护」** 操作行，放置两个按钮：
     - **「远端瘦身（仅留最新版）…」**
     - **「移除远端文件…」**
   - 弹出独立对话框 `RemoteMaintenanceDialog`（支持 `prune` / `delete` 两种模式）：
     - 输入框：**工程名称（远端 Prefix）**（默认预填当前页面的 `工程 Prefix` 或 `工程名`，可手动输入任意工程名）；
     - **「扫描远端预览」**按钮：后台扫描并渲染结果摘要（**明确展示远端当前文件总数与总占用大小**、保留渠道与最新版及保留体积、拟删除文件数、预计释放空间）及可滚动预览表格（`QHeaderView.Interactive`）；
     - **安全确认**：
       - `delete` 模式需再次输入目标工程名称核对一致后，才解锁红色 **「确认彻底移除」** 按钮；
       - `prune` 模式在预览存在可清理对象后，解锁 **「确认执行瘦身」** 按钮；
     - 内置进度条与取消按钮，执行完成后刷新摘要并写入主窗口日志面板。

---

## 四、任务拆分清单

| 任务编号 | 任务名称 | 预计修改/新增文件 | 核心验收标准 |
| :--- | :--- | :--- | :--- |
| **T0** | 跨主机开发占用声明 | `OSS_DEV_HANDOFF.md` | 改代码前更新并推送占用声明 |
| **T1** | 默认存储服务商切换为多吉云 | `config_store.py`, `page.py`, `worker.py`, `cli.py` | 默认选中多吉云；旧 `aliyun_oss` 预设与显式参数 100% 兼容 |
| **T2** | 存储层列举与批量删除接口 | `core/storage.py`, `core/dogecloud_store.py`, `core/oss_store.py` | `MemStore`/`FSStore`/`DogeCloudStore`/`OSSStore` 均支持分页 `list_objects` 与分批 `delete_objects` |
| **T3** | 远端移除与远端瘦身核心逻辑 | `core/remote_ops.py`（新增） | 空 Prefix 硬拦截；无 `latest.json` 或最新清单损坏硬拦截；共享对象精准保留；先删旧清单再删旧对象；进度与取消正常 |
| **T4** | Worker / CLI / UI 弹窗接入 | `worker.py`, `cli.py`, `remote_dialog.py`（新增）, `page.py` | 「存储与凭证」页签可弹窗输入工程名完成扫描预览与确认执行；表格列宽 `Interactive`；不阻塞主线程 |
| **T5** | 单元测试与冒烟验证 | `tests/test_oss_remote_management.py`（新增）及全量 `tests/` | 覆盖默认多吉云、全量移除、多渠道共享对象瘦身、损坏清单拦截、`FSStore` 清理、S3/DogeCloud 分页与批量删除 mock、GUI 弹窗交互与冒烟测试 |
