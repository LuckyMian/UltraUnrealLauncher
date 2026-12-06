# 开发计划：`PATCH` 模式下本地缺失分包自动补打（仅本地运行测试，不上传 OSS）

## 一、背景与需求

### 1.1 现状问题
在执行「项目瘦身（删除 `Release` 目录）」并恢复工程后，本地 `Release/` 仅保留了 `PakManifest.json`（含历史 `Part000` ~ `Part093` 记录及 `artifact_hashes`），本地磁盘上的基础分包实体文件已被删除。

当前使用 `PATCH` 策略再次打包并发布时：
- **OSS 云端发布正常**：通过 `allow_remote_reused_artifacts=True` 复用远端已有的 `Part000` ~ `Part093`，仅上传新生成的 `Patch_N_P` 和变更文件；
- **但本地 `Release/` 是残缺的（稀疏目录）**：`Release/<Project>/Content/Paks/` 下只有 `Patch_1_P`、`Patch_2_P`、`global.*`，缺少全部 94 个基础分包，导致**无法直接双击启动本地 `Release/<Project>.exe` 进行本地测试**。

### 1.2 核心需求
1. **保持 `PATCH` 增量策略**：不降级为 `FULL` 或 `COMPACT`，避免触发大量基础分包重新上传 OSS。
2. **本地 Release 必须可直接启动运行**：打包阶段检测到 `PakManifest.json` 中登记的未变更分包在本地 `Release/` 缺失时，**在本地自动将这些缺失的分包补打出来并写入 `Release/`**。
3. **补打的旧分包绝不上传 OSS**：因为本地重新调用 `UnrealPak` 补打出来的旧分包在字节级（SHA256）上可能与 OSS 远端历史对象不一致，发布阶段必须**强制沿用远端基线的 `artifact_hashes`（`size` + `sha256`）并标记为远端复用，跳过上传**；且后续连续多次 `PATCH` 发布依然持续跳过上传，直到某次 `FULL` / `COMPACT` 真正重建该分包。
4. **保持路径大小写敏感**：保留 `planner.py` 对文件相对路径的大小写敏感比对（支持区分如 `Bim` 与 `BIM`）。

---

## 二、跨插件耦合检查

本次改动完全收敛在 `plugins/oss_publisher/` 内部（`packer/` 与 `core/`）：
- 不引入任何跨插件 `import`；
- 不修改主程序 `launcher/`；
- 不新增对外服务或菜单扩展点，现有 `oss.publisher` 服务接口签名与返回结构保持向后兼容（仅追加可选元数据字段）。

---

## 三、技术方案设计

### 3.1 `PakManifest.json` 新增可选持久化字段 `remote_reused_artifacts`

在 [manifest.py](file:///f:/code/UltraUnrealLauncher/plugins/oss_publisher/packer/manifest.py) 的 `PakManifest` 数据模型中增加可选字段：

```python
remote_reused_artifacts: list[str] = field(default_factory=list)
```

- **语义**：记录当前 `Release/` 中那些“**本地磁盘可能存在补打文件（供本地运行测试），但发布到 OSS 时必须强制复用 `artifact_hashes` 中的远端基线对象、不得重新哈希与上传**”的产物相对路径列表（规范化为 `/` 分隔并排序去重）。
- **向后兼容**：
  - `to_dict()` 仅在列表非空时写入 `"remote_reused_artifacts"`；
  - `from_dict()` 缺省为空列表 `[]`，完全兼容旧版 `PakManifest.json`；
  - 不改变 `artifact_hashes[rel] = {"size": int, "sha256": str}` 的既有契约结构。
- **跨多次 `PATCH` 的继承与清理规则**：
  - 每次打包时，从 `previous.remote_reused_artifacts` 继承；
  - 若某个产物在本次打包中属于**真正变更重建**的包（`plan.rebuilt_ids`）或已被删除（不在 `new_artifacts` 中），则从 `remote_reused_artifacts` 中移除；
  - 若某个产物在本次打包中属于**仅本地补打**的缺失旧包（`local_missing_ids`）且 `previous.artifact_hashes` 中存在合法的远端 `{size, sha256}` 记录，则将其加入 `remote_reused_artifacts`。

---

### 3.2 本地打包阶段（`pipeline.py` & `unrealpak.py`）：检测并补打本地缺失分包

#### 1. 检测本地缺失分包
在 [pipeline.py](file:///f:/code/UltraUnrealLauncher/plugins/oss_publisher/packer/pipeline.py) 的 `run_pack_pipeline()` 中，`plan = plan_pack(...)` 之后：

- 对所有 `entry in plan.manifest.paks` 且 `entry.id not in plan.rebuilt_ids`：
  - 检查 `entry.artifacts` 对应的本地文件 `(release_dir / rel)` 是否全部存在且 `st_size > 0`；
  - 只要有任一产物缺失（或为 0 字节），则将 `entry.id` 加入 `local_missing_ids: set[str]`。
- 同时检查 `plan.manifest.global_artifacts`（仅 IO 模式）：
  - 若 `plan.rebuilt_ids` 为空（`plan.no_changes` 或无新容器）但 `local_missing_ids` 非空，或本地缺少 `global.utoc` / `global.ucas`，则在补打时同步确保本地 `global.*` 存在。
- **Preview（`dry_run=True`）反馈**：
  - 在 `PackResult` 中增加可选字段 `local_rebuilt_ids: list[str] = field(default_factory=list)`（默认空列表），并在 `pak_summaries` 中为仅本地补打的包标注 `"local_rebuild_only": True`，让用户和日志清楚区分「真正变更重建（会上传）」与「本地缺包补打（不上传）」。
  - `dry_run=True` 仍直接返回，不执行 UnrealPak。

#### 2. 合并调用 UnrealPak 执行本地补打
在 `dry_run=False` 时，计算实际需要交给 `UnrealPakExecutor` 构建的分包集合：

```python
effective_build_ids = set(plan.rebuilt_ids) | set(local_missing_ids)
```

- 即使 `plan.no_changes` 为 `True`，只要 `local_missing_ids` 非空，也进入 `unrealpak` 阶段补齐本地缺失分包！
- **关键边界处理（旧分包中的已删除/空文件保护）**：
  - 旧基础包（如 `Part005`）的 `entry.files` 中可能包含极少数后续已被删除的文件（当前 `sources` 中不存在）。
  - 现有 `UnrealPakExecutor._write_response()` 已经过滤 `if rel in source_by_rel`，但需要额外处理**过滤后为空**的情况：
    - 在 [unrealpak.py](file:///f:/code/UltraUnrealLauncher/plugins/oss_publisher/packer/unrealpak.py) 构建 `local_missing_ids` 对应的 `responses` / `siblings` 时，按当前 `source_by_rel` 过滤现存文件；
    - 对于 IO 容器：若某旧容器过滤后仍有有效容器文件（`.uasset`/`.umap` 等），将其加入本次 `IoStoreCommands.txt` 一同生成，保证所有本地容器与本次 `global.utoc`/`global.ucas` 完全一致，本地启动零兼容问题；
    - 若某旧容器过滤后**没有任何有效容器文件**（极罕见：整包资产全被删光），则跳过该容器的 IoStore 命令行并记录一条 warning（不让 `UnrealPak` 因空 response 报错），若它仅有 sibling 非资产文件则仍可生成 `.pak`。
  - 对于 classic `.pak` 或 IO sibling `.pak`：若过滤后无文件则生成空 `.pak` 或安全跳过并告警。
  - **注意 `IoStore` 分区后缀（`_s1.ucas`）**：本地补打出来的分包产物写入 `release_dir` 时，不能覆写 `plan.manifest.paks` 中该旧分包的 `artifacts` 列表（保持与远端基线声明一致），避免引入孤立分区文件或破坏远端清单校验。因此对 `local_missing_ids` 的容器，构建时应确保 `partition_limit` 不小于该包最大文件且不会产生未登记的多余分片；若 `UnrealPak` 仍产生了未登记的额外分片，给出明确告警。

#### 3. `guard_verify` 阶段：保护远端基线哈希与 `build_fingerprint`
在 [pipeline.py](file:///f:/code/UltraUnrealLauncher/plugins/oss_publisher/packer/pipeline.py) 计算 `manifest.artifact_hashes` 与 `manifest.remote_reused_artifacts` 时：

- 定义辅助函数 `_is_valid_artifact_hash(value) -> bool`（校验 `size` 为非负 int、`sha256` 为 64 位小写十六进制）。
- 定义 `true_rebuilt_artifacts: set[str]`：
  - 所有属于 `plan.rebuilt_ids` 的 `entry.artifacts`；
  - 若 `plan.rebuilt_ids` 非空且产生了新的 `global_artifacts`，也包含 `manifest.global_artifacts`（因为新补丁需要配合新 `global` 上传）。
- 定义 `local_only_artifacts: set[str]`：
  - 所有属于 `local_missing_ids` 的 `entry.artifacts`；
  - 若 `plan.rebuilt_ids` 为空（纯本地缺包补打）但本次重新生成了本地 `global_artifacts`，也包含 `manifest.global_artifacts`。
- 遍历 `rel in sorted(_artifact_paths(manifest))`：
  1. 如果 `rel in true_rebuilt_artifacts`：
     - 必须读取 `temp_root / rel` 计算最新 `size` 与 `sha256` 写入 `artifact_hashes[rel]`；
     - 确保 `rel` **不在** `remote_reused_artifacts` 中。
  2. 否则，如果 `rel in local_only_artifacts` 或 `rel in previous_remote_reused`：
     - 检查 `previous_hashes.get(rel)` 是否合法：
       - **若合法**：**保留 `previous_hashes[rel]`（远端基线的 `size` 与 `sha256`）写入 `artifact_hashes[rel]`**，并将 `rel` 加入 `remote_reused_artifacts`！（不读取本地补打文件覆盖哈希！）
       - **若不合法**（历史极老基线没有 `artifact_hashes`）：回退计算本地文件 `size` 与 `sha256`，不加入 `remote_reused_artifacts`，并追加一条 warning 提示该分包缺少远端哈希记录、发布时将按内容寻址处理。
  3. 否则（既未变更、也未缺失、也不是之前标记的本地补打产物）：
     - 维持现有逻辑：本地文件存在则算本地哈希，否则沿用 `previous_hashes`。
- 当 `plan.no_changes` 为 `True` 但 `local_missing_ids` 非空时：
  - 保持 `manifest.version`、`manifest.built_at`、`manifest.build_fingerprint` 沿用 `previous`（不误升版本号），同时更新 `manifest.remote_reused_artifacts` 并写回 `PakManifest.json` 与本地补打的产物文件。

---

### 3.3 发布扫描阶段（`core/scanner.py` & `core/publisher.py`）：强制复用远端、不上传本地补打包

在 [scanner.py](file:///f:/code/UltraUnrealLauncher/plugins/oss_publisher/core/scanner.py) 的 `_scan()` 中：

1. 当 `opts.allow_remote_reused_artifacts` 为 `True` 时，除读取 `raw_manifest["artifact_hashes"]` 外，同时读取 `raw_manifest.get("remote_reused_artifacts", [])`，归一化为集合 `forced_remote_reused: set[str]`。
2. 在 `discover(root)` 扫描完本地文件后，识别需要走远端复用的产物集合：
   ```python
   declared_paks = set(metadata.path_to_pak)
   forced_reused_present = sorted((forced_remote_reused & declared_paks) & discovered)
   missing_declared = sorted(declared_paks - discovered)
   all_remote_reused = sorted(set(missing_declared) | set(forced_reused_present))
   ```
3. 对于 `forced_reused_present` 中的文件（本地磁盘上存在、但明确标记为“仅本地补打，发布复用远端”）：
   - **从待哈希列表 `files` 中剔除**（既省去了对 9 GB 本地补打文件的无意义 SHA256 计算，又避免产出新 SHA256）；
   - 统一走 `remote_reused_records` 分支，读取 `artifact_hashes[rel]` 中的远端 `{size, sha256}`，构造 `ManifestFile(..., remote_reused=True)`；
   - 若 `artifact_hashes[rel]` 缺失或格式非法，按既有规则抛出 `ScanValidationError(..., 'ERR_MISSING_ARTIFACT')`。
4. [publisher.py](file:///f:/code/UltraUnrealLauncher/plugins/oss_publisher/core/publisher.py) **无需大改**：
   - 现有第 179-182 行已经对 `getattr(f, "remote_reused", False)` 执行 `store.head(actual(f.object_key))` 校验远端对象存在且 `meta.size == f.size`，通过后直接 `reused += 1`，**绝不加入 `pending` 上传队列**！
   - 若远端对象真的不存在或大小不一致，仍严格抛出 `PublishError(..., "ERR_MISSING_ARTIFACT")`，杜绝发布残缺线上版本。

---

### 3.4 UFS 清单刷新保持磁盘真实大小写（全链路大小写敏感一致）

- **现状问题**：`planner.py` 是大小写敏感的（严格区分 `Bim.umap` 与 `BIM.umap`），但 [stage_sync.py](file:///f:/code/UltraUnrealLauncher/plugins/oss_publisher/packer/stage_sync.py#L449-L509) 中的 `merge_ufs_manifest_entries()` 目前使用 `rel.lower()` 去重，导致当 `Saved/Cooked` 中文件大小写变化（如 `BIM.umap` → `Bim.umap`）时，Windows 上 `_source_for()` 仍命中磁盘文件从而保留旧大小写，导致 Cook 后刷新清单滞后、直到下次重跑「构建运行时」覆写清单才突然触发多余补丁。
- **改动**：
  - 在 `merge_ufs_manifest_entries()` 中建立 `cooked_by_lower = {rel.lower(): rel for rel in cooked_rels}`；
  - 遍历已有清单条目时，若该条目对应 `Saved/Cooked` 中的真实文件且 `actual_rel != rel`（大小写变化），自动将清单条目同步更新为磁盘真实大小写 `actual_rel`，并将其计入 `added` / `removed` 以触发 `refresh_ufs_manifest()` 原子写回；
  - 保留 `planner.py` 的大小写敏感 diff 逻辑不变，确保“Cook 后清单刷新 → 分包规划”全链路大小写语义一致。

---

### 3.5 日志与 UI 可观测性

- 在 `run_pack_pipeline()` 检测到 `local_missing_ids` 时，输出清晰中文日志：
  - `[本地补打] 检测到 N 个基线分包在本地 Release 缺失，将在本地补打以支持直接启动测试（发布到 OSS 时自动复用远端对象，不会重新上传）`
- 在 `PackResult` 中记录 `local_rebuilt_ids`，不破坏现有 CLI/Worker JSON 字段结构。

---

## 四、预计改动文件清单

| 文件 | 改动内容 |
| --- | --- |
| `plugins/oss_publisher/packer/manifest.py` | `PakManifest` 新增可选字段 `remote_reused_artifacts: list[str]` 及其序列化/反序列化 |
| `plugins/oss_publisher/packer/unrealpak.py` | 支持对 `local_missing_ids` 传入现存文件响应构建，保护空响应边界，不破坏既有 `artifacts` 声明 |
| `plugins/oss_publisher/packer/pipeline.py` | 检测本地缺失分包 `local_missing_ids`、合并调用 UnrealPak 补打、保留远端 `artifact_hashes`、维护 `remote_reused_artifacts`、输出清晰中文日志与 `PackResult.local_rebuilt_ids` |
| `plugins/oss_publisher/packer/stage_sync.py` | `merge_ufs_manifest_entries()` 在命中 `Saved/Cooked` 磁盘文件时同步更新为磁盘真实大小写并触发 `refresh_ufs_manifest()` 原子写回 |
| `plugins/oss_publisher/core/scanner.py` | 识别 `PakManifest.json` 中的 `remote_reused_artifacts`，跳过其本地哈希计算并直接走远端复用记录 |
| `tests/test_oss_manifest_preserve_and_remote_reuse.py` | 补充完整端到端单测覆盖下述全部验收场景 |

> 注：按项目协作约定，实际修改 `plugins/oss_publisher/` 代码前，将先更新 `OSS_DEV_HANDOFF.md` 声明占用并推送至远端，开发完成后更新释放声明并推送。

---

## 五、测试与验收计划

1. **单测场景 1（瘦身后 `PATCH` 打包本地补打 + 远端复用不上传）**：
   - 先全量打一版 `1.00` 并发布到 `MemStore`；
   - 模拟瘦身删除本地 `Release` 中的 `Part000.*`（仅留 `PakManifest.json`）；
   - 修改 1 个资产后以 `strategy="patch"` 执行打包：
     - 断言 `effective_strategy == "patch"`；
     - 断言 `Part000.*` 和 `Patch_1_P.*` **全部存在于本地 `Release/`**（本地可运行）；
     - 断言 `PakManifest.json` 中 `Part000.*` 的 `artifact_hashes` **仍是 `1.00` 的远端 SHA256**，且出现在 `remote_reused_artifacts` 中；
   - 执行 `publish_release`：
     - 断言 `Part000.*` 被复用（`reused_objects` 命中），**绝不上传本地补打出来的 `Part000.*`**；
     - 仅上传 `Patch_1_P.*` 等真正变更对象。
2. **单测场景 2（连续第二次 `PATCH` 发布依然不上传旧补打包）**：
   - 紧接场景 1 再改 1 个资产执行 `patch` 打包并发布 `1.02`：
     - 断言 `Part000.*` 本地已存在，**不再重复补打**；
     - 断言 `remote_reused_artifacts` 仍保留 `Part000.*`，发布 `1.02` 依然不上传 `Part000.*`。
3. **单测场景 3（无资产变更但本地缺包时仍执行本地补打）**：
   - 模拟瘦身删掉本地 `Part000.*` 且不改任何资产，执行 `patch` 打包：
     - 断言本地 `Part000.*` 被补打还原，版本号不变（不误升版），发布仍复用远端。
4. **单测场景 4（后续 `FULL` / `COMPACT` 真正重建分包后自动解除复用标记）**：
   - 对场景 1 之后的 `Release` 执行 `compact` 或 `full` 重建 `Part000`：
     - 断言 `Part000.*` 从 `remote_reused_artifacts` 移除，`artifact_hashes` 更新为新 SHA256，发布时正常上传新包。
5. **单测场景 5（保持大小写敏感不变）**：
   - 验证 `Bim.umap` 与 `BIM.umap` 仍按大小写敏感识别。
6. **全量回归**：
   - 运行 `tests/test_oss_*.py` 及插件集成测试，确保全部通过。
