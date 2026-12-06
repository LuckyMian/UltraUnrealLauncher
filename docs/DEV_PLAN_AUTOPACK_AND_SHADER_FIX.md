# 开发计划：修复 IoStore 打包 ShaderAssetInfo 误删崩溃与 AutoPack 4 项问题

## 一、问题清单与根因

1. **IoStore 打包 `Part022` 崩溃（`ChunkId was added twice ... A1.uasset`）**
   - **根因**：`plugins/oss_publisher/packer/cooker.py` 中 `prune_orphan_cooked_files()` 保留了 `Manifest_UFSFiles_Win64.txt` 中的 `ShaderArchive-*-PCD3D_SM5.ushaderbytecode`，却通过 `_is_unselected_shader_file()` 删除了配对的 `ShaderAssetInfo-*-PCD3D_SM5.assetinfo.json`（仅约 75 KB）。UE 5.7 `UnrealPak` 转换着色器库时因找不到 `.assetinfo.json` 报错，随后触发 IoStoreWriter ChunkId 重复断言崩溃。
   - **修复**：在 `_is_preserved_cooked_rel()` 中始终保留所有 `ShaderAssetInfo-*.assetinfo.json`（与 `Metadata/` 一样属于 IoStore 必需伴生元数据，不打进包且体积微不足道）；同时在 `run_stage(skip_cook=False)` 补齐 `-iostore`。

2. **被瘦身/清理的项目未先执行 SVN 还原就直接报错**
   - **根因**：`plugins/auto_pack/decision.py` 已正确返回 `action == "revert_and_update"`，但 `plugins/auto_pack/orchestrator.py` 步骤 2 漏掉了执行 `slim_restore`（离线 `svn revert -R`）的分支，直接进入 `inspect_svn_repo`，导致满屏缺失文件报错或跳过还原；此外若工作副本中存在未提交改动全为 `!`（missing）文件时也未先执行还原。
   - **修复**：在 `orchestrator.py` 步骤 2 中，遇到 `action == "revert_and_update"`（或检测到工作副本仅有 `!` 缺失项）时，先调用 `slim_restore` 执行 `svn revert -R` 还原项目（并自动恢复备份的 `PakManifest.json`），再执行 `inspect_svn_repo` + `update_svn_repo`；还原后重新校验 `state` 与 `EngineAssociation`。

3. **AutoPack「打包目标」单选框（`QRadioButton`）样式异常**
   - **根因**：`launcher/themes/skins/*.qss` 中 `QRadioButton::indicator` 默认 `width: 16px; height: 16px; border: 2px; border-radius: 9px`，而 `:checked` 将 `border` 改为 `4px`，导致选中时外径从 20px 突增到 24px 且 `border-radius: 9px` 小于半径 12px 出现方角形变。
   - **修复**：统一全部 6 套皮肤 QSS 的 `QRadioButton::indicator` 为固定外径（`width: 12px; height: 12px; border: 2px; border-radius: 8px`，`:checked` 改为 `width: 8px; height: 8px; border: 4px; border-radius: 8px`），确保选中/未选中均为严格正圆、外径完全一致（16px）且不跳动。

4. **自动打包执行过程中右侧日志窗口宽度频繁跳动**
   - **根因**：`plugins/auto_pack/page.py` 的 `self.status_label` 在 `_log()` 中直接设置超长单行 UE/UnrealPak 日志且未设置水平 `QSizePolicy.Policy.Ignored`，导致 `QLabel.minimumSizeHint()` 剧烈波动、不断撑宽左侧面板挤压右侧日志窗口。
   - **修复**：为 `status_label`、`preset_summary`、`preview_summary`、`service_notice` 设置 `QSizePolicy.Policy.Ignored` 水平策略，并对 `status_label` 文本做单行截断省略显示。

5. **打包失败后再次开始打包，顶部流程图节点颜色未全部刷新**
   - **根因**：`FlowchartWidget` 缺少 `reset()` 方法，`AutoPackPage.start_pipeline()` / `run_diagnostic()` 重新执行时未重置所有节点到 `NodeStatus.PENDING`。
   - **修复**：为 `FlowchartWidget` 新增 `reset()` 重置全部 9 个节点样式、文本与状态，并在每次开始/诊断时立即调用 `flowchart.reset()` 与重置进度条。

## 二、预计改动文件

- `plugins/oss_publisher/packer/cooker.py`
- `plugins/auto_pack/orchestrator.py`
- `plugins/auto_pack/flowchart_widget.py`
- `plugins/auto_pack/page.py`
- `launcher/themes/skins/*.qss`（6 套皮肤）
- `tests/test_oss_cooked_cleanup.py`、`tests/test_auto_pack_plugin.py`、`tests/test_theme_and_appearance.py`
