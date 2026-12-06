# 开发计划：修复自动打包 `pack_dry_run` 报错与自定义工程名 Stage 路径映射报错

## 1. 背景与问题定位

在「自动打包（AutoPack）」执行完 Cook 后，连续出现两处报错：

1. **步骤 6（打包预览）报 `ERR_INVALID_ARGS`**：
   - `plugins/auto_pack/orchestrator.py` 在步骤 6 调用 `self._run_worker("pack_dry_run", ...)`，虽然 `plugins/oss_publisher/service.py` 的 `build_operation_params()` 已设置 `dry_run=True`，但 `plugins/oss_publisher/worker.py` 的 `execute()` 未识别 `operation == "pack_dry_run"`，直接抛出 `ERR_INVALID_ARGS`。
   - 同时 `orchestrator.py` 的 `_run_worker()` 未把 worker 的 `error` 事件回写到结果/日志，且步骤 6 未拦截预览失败（`preview.get("ok") is False`），导致流程继续进入步骤 7。

2. **步骤 7（本地打包）报 `ERR_MISSING_SOURCE_FILES`（UFS 清单 13 个源文件缺失）**：
   - 当工程所在目录或预设中填写的自定义 `project_name`（如 `ReleaseTEST1` 或任意自定义名）与磁盘上真实 `.uproject` 工程名（如 `BJ_JiuKeShu`）不同时，`service.build_operation_params()` 将预设 `project_name` 传入 `PackRequest.project_name`。
   - `plugins/oss_publisher/packer/pipeline.py` 中 `requested_project = request.project_name or _infer_project(...)` 优先采用了自定义名称，覆盖了真实 UE 工程名。
   - 导致 `stage_sync._source_for()` 在匹配 UFS 清单中以 `<真实工程名>/` 开头的非 Cooked 文件（`.uproject`、`Config/Default*.ini`、`Plugins/*.uplugin`、`Plugins/<真实工程名>.upluginmanifest`）时前缀不匹配全部返回 `None`，触发 `ERR_MISSING_SOURCE_FILES`；同时 `guards.py`、输出目录 `Release/<UE工程名>/Content/Paks` 也必须使用真实 UE 工程名。

## 2. 跨插件耦合检查

- `plugins/auto_pack/` 不新增对 `plugins/oss_publisher/` 的顶层硬 `import`，仍完全通过 `PluginContext.get_service("oss.publisher")` 调用。
- 本次改动仅涉及 `plugins/oss_publisher/` 内部 worker/packer 逻辑及 `plugins/auto_pack/orchestrator.py` 的步骤 6/7 错误处理。

## 3. 修改方案

1. **支持 `pack_dry_run` 与预览失败拦截**：
   - `plugins/oss_publisher/worker.py`：在 `execute()` 入口将 `operation == "pack_dry_run"` 归一化为 `operation = "pack"` 并强制 `params["dry_run"] = True`。
   - `plugins/auto_pack/orchestrator.py`：
     - `_run_worker()` 捕获 `event == "error"`，记录 `result["error"]` / `result["code"]` 并写入日志；
     - 步骤 6 预览失败（`not preview or preview.get("ok") is False`）时将节点标记为 `FAILED` 并中止流水线，不再盲目进入步骤 7；
     - 步骤 7 失败时展示具体错误原因。

2. **兼容真实工程名与自定义名称打包**：
   - `plugins/oss_publisher/packer/pipeline.py`：新增 `_resolve_ue_project_name(project_root, build_dir, manifest_path, requested_name="")`，按以下优先级确定本地打包与 Stage 映射使用的 UE 真实工程名：
     1. 工程根目录 `*.uproject`（若有多个且 `requested_name` 命中其中之一则优先匹配，否则取首个 `.uproject` 的 stem）；
     2. `Manifest_UFSFiles_Win64.txt` 中非 `Engine` 的顶级目录名（若 `requested_name` 命中其一则保留清单大小写，否则取首个）；
     3. 外部显式传入的 `requested_name`（兼容无 `.uproject`/无清单的纯测试场景）；
     4. `build_dir/*.exe` 的 stem，最后回退 `project_root.name`。
   - 当 `request.project_name` 与解析出的真实 UE 工程名不一致时，输出一条 `INFO` 日志提示本地打包与 Stage 映射将使用真实 UE 工程名，同时**保留**预设自定义 `project_name` 与 `prefix` 用于 OSS/本地存储发布清单与远端路径前缀，确保真实工程名与自定义名字均能正常打包与发布。

3. **测试与版本更新**：
   - 补充自动化测试覆盖：
     - `worker.execute("pack_dry_run", ...)` 正常返回 `dry_run=True` 预览结果；
     - 工程目录名、预设自定义 `project_name` 均与真实 `.uproject` 名称不同时，`run_pack_pipeline`（含 `dry_run=True` 与正式打包）能顺利通过 `sync_stage`、`guards` 并正确输出至 `Release/<真实工程名>/Content/Paks/`；
     - 预设填写与真实 `.uproject` 一致的名称时依然正常打包；
     - `auto_pack` 步骤 6 预览报错时正确中断并展示错误消息。
   - 按 `AGENTS.md` 规范将 `plugins/oss_publisher` 与 `plugins/auto_pack` 版本号从 `1.1` 升级至 `1.2`，同步更新各自 `README.md` 与 `PluginInfo.version`。

## 4. 补充修复：全量 Cook 死循环与敏感删除自动切换 COMPACT

### 4.1 问题定位
1. **反复触发全量 Cook**：当工程 `DefaultEngine.ini` 同时启用 DX11 SM5 与 DX12 SM6 时，UE 5.7 在 Cook 后仍会在 `Saved/Cooked/Windows`（及 `Metadata/ShaderLibrarySource`）产出 `PCD3D_SM5` 文件。`service.py` 的 `_inspect_cooked_shader_mismatch()` 一看到目录中存在未勾选的 SM5 即判定 `shader_mismatch=True`，导致 `decide_cook()` 每次都强制清空 `Saved/Cooked/Windows` 走全量 Cook（并清空哈希缓存），形成死循环；而实际打包前 `refresh_ufs_manifest()` 已会自动过滤未勾选着色器。
2. **PATCH 遇敏感非资产删除未自动转 COMPACT**：当 `pack_dry_run(strategy="patch")` 因敏感 `.ini`/`.uplugin` 删除抛出 `ERR_SHADOWED_SENSITIVE_DELETE` 时，`orchestrator.py` 步骤 6 直接判失败中止，未自动回退 `compact` 重新预览。

### 4.2 修改方案
1. `plugins/oss_publisher/service.py`：`_inspect_cooked_shader_mismatch()` 跳过 `Metadata/` 目录，且仅当 `Saved/Cooked` **缺少已勾选的着色器格式**时才返回 `shader_mismatch=True`；已勾选格式完整存在时不再因额外残留未选着色器而强行触发全量 Cook。
2. `plugins/auto_pack/orchestrator.py`：步骤 6 在 `pack_dry_run(strategy="patch")` 返回 `code == "ERR_SHADOWED_SENSITIVE_DELETE"` 时，自动切换为 `pack_dry_run(strategy="compact")` 重新预览，并将决策策略更新为 `compact`。

