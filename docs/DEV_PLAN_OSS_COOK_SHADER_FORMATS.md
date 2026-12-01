# 开发计划：「OSS 发布管理」新增 SM5 / SM6 着色器编译勾选选项

## 1. 需求背景

在 UE 5 Windows 打包实测日志中发现，项目默认同时编译 `PCD3D_SM6` 和 `PCD3D_SM5` 两套着色器，导致首次全量 Cook 时需额外编译数千个 SM5 Shader 变体，显著拉长 Cook 时间并增大包体体积。

本次计划在「OSS 发布管理」→「本地打包」中新增 **SM6 / SM5 着色器编译勾选选项**：
- 支持自由勾选 **SM6** 和 **SM5**（至少保留一项）；
- **默认仅勾选 SM6**；
- 通过 UE 5 命令行 `-ini:Engine` 覆盖 `WindowsTargetSettings`，**不修改工程目录中的 `Config/DefaultEngine.ini`**（不污染 SVN 工作区）。

---

## 2. 架构约束核对（遵循 `AGENTS.md`）

- 改动严格限定在 `plugins/oss_publisher/` 与 `tests/` 目录内，不修改主程序 `launcher/`。
- 预设新增字段 `shader_formats` 保持向后兼容（旧预设缺省时自动按默认 `["SM6"]` 处理）。
- 所有测试使用项目 `.conda` 环境运行。

---

## 3. 技术方案

### 3.1 底层命令构造：`plugins/oss_publisher/packer/cooker.py`

1. 新增常量与校验：
   - `VALID_SHADER_FORMATS = ("SM6", "SM5")`，`DEFAULT_SHADER_FORMATS = ("SM6",)`；
   - `normalize_shader_formats(value) -> tuple[str, ...]`：规范化列表/元组/逗号字符串，为空或含非法值时抛出 `PackError(..., "ERR_INVALID_ARGS")`。
2. 命令行参数生成 `_shader_format_cooker_args(shader_formats)`：
   - 针对 `[/Script/WindowsTargetPlatform.WindowsTargetSettings]` 先清空 `D3D12TargetedShaderFormats`、`D3D11TargetedShaderFormats`、`TargetedRHIs`，再按勾选项精准追加：
     - 勾选 `SM6`：`+D3D12TargetedShaderFormats=PCD3D_SM6`、`+TargetedRHIs=PCD3D_SM6`；
     - 勾选 `SM5`：`+D3D12TargetedShaderFormats=PCD3D_SM5`、`+D3D11TargetedShaderFormats=PCD3D_SM5`、`+TargetedRHIs=PCD3D_SM5`。
   - 仅在 Windows 平台（`Win64`/`Windows`）执行 Cook（`run_cook`，或 `run_stage` 且 `not skip_cook`）时通过 `-AdditionalCookerOptions=...` 传入 `BuildCookRun`。
3. `CookRequest` / `CookResult` 与 `StageRequest` / `StageResult` 新增 `shader_formats` 字段，启动前向日志输出目标着色器格式摘要。

### 3.2 预设、Worker 与 CLI

- `config_store.py`：`PRESET_FIELDS` 与 `LOCAL_PACK_DEFAULTS` 新增 `'shader_formats': ['SM6']`，`_clean()` 校验非空且仅含 `'SM6'`/`'SM5'`。
- `worker.py`：`cook` 与 `stage` 分支透传 `shader_formats`。
- `cli.py`：`cook` 与 `stage` 子命令新增 `--shader-formats`（默认 `SM6`）。

### 3.3 UI 交互：`plugins/oss_publisher/page.py`

- 在「本地打包」表单中「Cook 配置档」下方新增 **「着色器格式」** 一行，包含两个 `QCheckBox`：
  - `SM6 (DX12)`（默认勾选）
  - `SM5 (DX11/兼容)`（默认不勾选）
- 防止两个同时取消勾选：尝试取消最后一项时自动恢复勾选并提示用户。
- 完整接入预设新建、保存、切换、导入、导出与任务下发参数。

---

## 4. 验证清单

- [x] 「OSS 发布管理」→「本地打包」显示 SM6 / SM5 复选框，默认仅勾选 SM6，不能同时取消两项。
- [x] `Cook` 与 `Stage (含 Cook)` 命令正确透传 `-AdditionalCookerOptions=...` 覆盖 `D3D12TargetedShaderFormats` / `D3D11TargetedShaderFormats` / `TargetedRHIs`。
- [x] 预设保存/切换/导入/导出及旧预设向后兼容正常。
- [x] `tests/test_oss_shader_formats.py` 及既有 `tests/` 全部通过。
