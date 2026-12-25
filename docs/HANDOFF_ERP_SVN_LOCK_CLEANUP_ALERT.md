# 云天明 Bot / ERP 对接说明：SVN 仓库锁死（E720005 / E155037）清理失败双端告警

- **文档用途**：供云天明 Bot / ERP 侧开发团队直接评审、排期与联调使用
- **编制日期**：`2026-12-25`
- **文档状态**：待 ERP 侧评审确认（与 UUL 侧 [DEV_PLAN_AUTOPACK_SVN_LOCK_CLEANUP_AND_PROC_KILL_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_SVN_LOCK_CLEANUP_AND_PROC_KILL_UUL.md) 配套）
- **通信协议基线**：`uul.ws/1.0` / `pack.v1`（沿用现有 `figgo_erp_dev`、`figgo_erp_prod` 受管 WebSocket 长连接通道，**不开新端口**）
- **统一告警基线**：复用前两轮告警文档 [HANDOFF_ERP_DISK_SPACE_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_DISK_SPACE_ALERT.md) 与 [HANDOFF_ERP_SVN_CONFLICT_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_SVN_CONFLICT_ALERT.md) 定义的统一单向事件 **`event / machine.alert`**（`schema_version=1`）

---

## 1. 背景与事故复盘

`2026-12-24` 打包机 `WH_BYBinJiangYuan` 在步骤 3（项目同步 / 初始化）出现连环失败日志：

| 发生时间（UTC+8） | 本地 `run_id` | 触发方式 | 现象与日志关键报错 |
| --- | --- | --- | --- |
| `2026-12-24 13:14:31` | `f9b97349a0214988bf4674b52651066a` | 本地手动（`unattended=false`） | `svn update` 失败：`E155009: Failed to run the WC DB work queue ... work item 19999` + **`E720005: Can't move '.svn/tmp/svn-D06DFB98' to 'Content/WH_UI/WBP_TextRoll.uasset': 拒绝访问`**（疑似残留进程占用句柄或文件只读） |
| `2026-12-24 13:16:48` | `bf937af3dfac4582b4914075a19e5043` | 本地手动（`unattended=false`） | 检测到 `locked=true, incomplete=true`，UUL 尝试 `svn cleanup` 但**静默丢弃了失败返回值**，继续盲目调用 `svn update`，最终抛出误导性的 **`E155037: Previous operation has not finished; run 'cleanup' if it was interrupted`**，真实 `E720005` 文件被彻底掩盖 |
| `2026-12-24 13:19:15` | `34c4fab88fb7411ea2a9dfbc22cd3b64` | 本地手动（对照恢复） | 外部占用解除后，执行 `cleanup + update` 仅用 `2.6s` 恢复并完成 `1.90` 版本打包发布 |

UUL 侧即将落地 3 项核心改造：

1. **中断时彻底安全清理后台进程**：自动打包失败/暂停/取消/关闭时，除自身子进程树外，还按工程路径安全边界清理残留的 `svn.exe` 与 UE 构建/编辑器相关进程并记录审计日志。
2. **先清理进程再严格清理仓库根目录**：遇到工作副本锁、`incomplete`、`E155009`、`E720005`、`E155037` 时，先释放关联进程（`E720005` 时对受限校验的阻塞目标文件去除只读位并最多重试 1 次），再对**仓库根目录**执行 `svn cleanup` 并严格检查返回结果——成功则继续打包，**失败则立即中止并保留真实错误码与阻塞相对路径**，不再掩盖为 `E155037`。
3. **双端提醒云天明 Bot**：无论是**远程无人值守派单**还是**本地手动自动打包**，只要仓库根目录清理失败，都会将脱敏后的真实原因通知云天明 Bot。

---

## 2. ERP / 云天明 Bot 侧改动总览

| 场景 | 协议与事件 | ERP / 云天明 Bot 侧工作量 | 对任务锁 / ACK 的影响 |
| --- | --- | --- | --- |
| **场景 A：远程无人值守清理失败** | 无新协议（沿用 `pack.v1` `event / pack.event` 的 **`failed`**） | 确认群消息**原样展示 `payload.reason`**，校验规则放行错误码、斜杠、冒号、括号与中文标点 | 沿用 `response / pack.ack` 与终态 `failed` 释放任务锁 |
| **场景 B：本地手动打包清理失败主动告警** | **共用** `event / machine.alert`（`schema_version=1`），新增枚举 **`alert_type: "svn_lock_cleanup_failed"`** | 在 `machine.alert` 分发器中新增该枚举的群播报模板与去重键处理 | **无需 ACK，严禁创建或释放远程打包任务锁** |

---

## 3. 场景 A：远程派单 `pack.event`（`failed.reason` 透传）

当远程派单（`command / pack.start`）在步骤 3 遇到工作副本锁定/不完整、经 UUL 清理进程并严格尝试仓库根目录 `svn cleanup` 后**仍然失败**时，UUL 将立即以终态 `failed` 中断，并通过既有 `pack.v1` 协议发送 `event / pack.event`。

### 3.1 报文示例

```json
{
  "protocol": "uul.ws/1.0",
  "msg_id": "4b6c8d0e2f4a6b8c0d2e4f6a8b0c2d4e",
  "correlation_id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
  "type": "event",
  "topic": "pack.event",
  "source": "uul",
  "timestamp": "2026-12-24T13:16:48+08:00",
  "payload": {
    "task_id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    "seq": 2,
    "event": "failed",
    "step": "项目同步 / 初始化",
    "reason": "SVN 仓库根目录清理失败，已中断：项目 WH_BYBinJiangYuan（E155009、E720005），阻塞文件 Content/WH_UI/WBP_TextRoll.uasset（拒绝访问）；已尝试清理残留进程（终止 1 个）并重试 2 次仍失败，请检查文件占用或权限"
  }
}
```

### 3.2 ERP 侧校验与展示要求

1. **原样透传展示**：群内失败消息直接呈现 `payload.reason`（为空时才回退默认文案），不要覆盖为固定提示语。
2. **字符校验放行清单**（避免误判 `pack.ack { status: "invalid" }`）：
   - 错误码大写字母与数字（`E155009`、`E720005`、`E155037`、`E155004`、`E200042`）；
   - 相对路径字符（`/`、`\`、`.`、`_`、`-`）；
   - 中文标点（`：`、`（`、`）`、`、`、`；`、`。`、`，`）；
   - 脱敏占位符（`<URL>`、`***`）。
3. **长度预算**：UUL 保证截断至 **`<= 240` 字符**且折叠换行；建议 ERP 侧允许至少 **`512` 字符**。
4. **群消息转义**：写入钉钉 Markdown 前对 `@`、`` ` ``、`[`、`]`、`\`、`*` 做转义或置于文本/引用块，防止排版损坏或误触发 `@所有人`。
5. **脱敏保证与防双发**：UUL 绝不在 `reason` 中包含本机盘符绝对路径（如 `E:\...`）、用户名目录、SVN URL、密钥或堆栈；且远程派单失败**不会**同时发射 `machine.alert`。
6. **任务锁释放**：`failed` 为终态事件，收到后按既有约定确认 `pack.ack { status: "ok" }` 并释放该任务锁（随后 UUL 会另发 `pack.status { busy: false }`）。

---

## 4. 场景 B：本地手动打包主动告警（`event / machine.alert`）

### 4.1 统一主动告警 `alert_type` 枚举总览

与前两轮告警完全共用 **`event / machine.alert`**（`schema_version=1`），仅新增 `alert_type: "svn_lock_cleanup_failed"`：

| `alert_type` | 场景 | 默认 `severity` | 来源步骤 | 专属载荷字段 |
| --- | --- | --- | --- | --- |
| `"disk_space_low"` | 磁盘剩余空间低于阈值 | `"error"` | `0. 前置检查` | `min_free_gb`、`disks[]` |
| `"disk_probe_error"` | 磁盘空间无法读取或目录缺失 | `"error"` | `0. 前置检查` | `min_free_gb`、`disks[]` |
| `"svn_conflict"` | 手动打包检出 SVN 冲突或更新后冲突 | `"warning"` | `3. 项目同步 / 初始化` | `sync_stage`、`conflict_count`、`conflict_files[]`、`conflict_truncated` |
| **`"svn_lock_cleanup_failed"`**（本次新增） | **工作副本锁定/不完整/拒绝访问，清理进程与仓库根目录 `svn cleanup` 后仍失败** | **`"error"`** | **`3. 项目同步 / 初始化`** | **`error_codes[]`、`blocked_files[]`、`blocked_files_truncated`、`cleanup_attempts`、`access_denied`、`readonly_cleared[]`、`process_cleanup`、`original_error_summary`** |
| *（未知枚举）* | 未来扩展 | — | — | ERP 降级展示 `summary` 或忽略，不报错 |

### 4.2 通信信封格式（与前两份文档完全一致）

| 信封字段 | 类型 | 必填 | 值 / 约束 |
| --- | --- | --- | --- |
| `protocol` | `string` | 是 | 固定 `"uul.ws/1.0"` |
| `msg_id` | `string` | 是 | 本条告警唯一 ID（32 位小写十六进制 UUID4），用于幂等去重 |
| `correlation_id` | `string` | 是 | 固定 `""`（空字符串，明确不关联任何远程 `task_id`） |
| `type` | `string` | 是 | 固定 `"event"` |
| `topic` | `string` | 是 | 固定 `"machine.alert"` |
| `source` | `string` | 是 | 固定 `"uul"` |
| `timestamp` | `string` | 是 | ISO-8601 带时区时间戳 |
| `payload` | `object` | 是 | 见 4.3 节字段定义 |

### 4.3 `payload` 完整示例与字段定义

**示例 1：`E155009 / E720005` 文件被占用拒绝访问（清理重试 2 次仍失败）**

```json
{
  "protocol": "uul.ws/1.0",
  "msg_id": "6d5c4b3a2f1e0d9c8b7a6f5e4d3c2b1a",
  "correlation_id": "",
  "type": "event",
  "topic": "machine.alert",
  "source": "uul",
  "timestamp": "2026-12-24T13:16:48+08:00",
  "payload": {
    "schema_version": 1,
    "alert_type": "svn_lock_cleanup_failed",
    "severity": "error",
    "trigger": "manual",
    "machine_id": "d4e5f60718293a4b5c6d7e8f9a0b1c2d",
    "hostname": "BUILD-PC-01",
    "run_id": "bf937af3dfac4582b4914075a19e5043",
    "project_name": "WH_BYBinJiangYuan",
    "preset_name": "WH_BYBinJiangYuan",
    "preset_id": "54a4891324394106a1abc3a296ee7f0b",
    "pack_mode": "publish",
    "step": "项目同步 / 初始化",
    "step_id": 3,
    "error_codes": ["E155009", "E720005"],
    "blocked_files": [
      "Content/WH_UI/WBP_TextRoll.uasset"
    ],
    "blocked_files_truncated": false,
    "cleanup_attempts": 2,
    "access_denied": true,
    "readonly_cleared": [
      "Content/WH_UI/WBP_TextRoll.uasset"
    ],
    "process_cleanup": {
      "attempted": true,
      "killed_count": 1,
      "failed_count": 0,
      "skipped_count": 2
    },
    "original_error_summary": "svn: E155009 / E720005: Content/WH_UI/WBP_TextRoll.uasset 拒绝访问",
    "summary": "SVN 仓库根目录清理失败，已中断：项目 WH_BYBinJiangYuan（E155009、E720005），阻塞文件 Content/WH_UI/WBP_TextRoll.uasset（拒绝访问）；已尝试清理残留进程（终止 1 个）并重试 2 次仍失败，请检查文件占用或权限",
    "dedup_key": "d4e5f60718293a4b5c6d7e8f9a0b1c2d:svn_lock_cleanup_failed:WH_BYBinJiangYuan:9c7e5a3b1d0f",
    "occurred_at": "2026-12-24T13:16:48+08:00"
  }
}
```

**示例 2：`svn cleanup` 超时或进程清理无权限失败（节选专属字段）**

```json
{
  "alert_type": "svn_lock_cleanup_failed",
  "severity": "error",
  "trigger": "manual",
  "error_codes": [],
  "blocked_files": [],
  "blocked_files_truncated": false,
  "cleanup_attempts": 1,
  "access_denied": false,
  "readonly_cleared": [],
  "process_cleanup": {
    "attempted": true,
    "killed_count": 0,
    "failed_count": 1,
    "skipped_count": 0
  },
  "original_error_summary": "",
  "summary": "SVN 仓库根目录清理失败，已中断：项目 WH_BYBinJiangYuan（svn cleanup 超时），已尝试清理残留进程（失败 1 个），请人工排查打包机 SVN 句柄占用或权限"
}
```

**字段定义表**

| 字段 | 类型 | 必填 | 说明 / 约束 |
| --- | --- | --- | --- |
| `schema_version` | `int` | 是 | 固定 `1` |
| `alert_type` | `string` | 是 | 固定 `"svn_lock_cleanup_failed"` |
| `severity` | `string` | 是 | 固定 `"error"`（阻断流水线失败） |
| `trigger` | `string` | 是 | 固定 `"manual"`（远程派单走 `pack.event`，不会发本事件） |
| `machine_id` | `string` | 是 | UUL 实例持久化 32 位 hex ID，与 `hello.payload.machine_id` 一致 |
| `hostname` | `string` | 是 | 打包机主机名，与 `hello.payload.hostname` 一致 |
| `run_id` | `string` | 否 | 本地运行 ID（对应 `logs/auto_pack/<run_id>/`） |
| `project_name` | `string` | 是 | 项目名（为空时请回退 `preset_name`） |
| `preset_name` | `string` | 是 | 自动打包预设名称 |
| `preset_id` | `string` | 否 | 预设 ID |
| `pack_mode` | `string` | 是 | `"publish"` 或 `"local"` |
| `step` | `string` | 是 | 固定 `"项目同步 / 初始化"` |
| `step_id` | `int` | 是 | 固定 `3` |
| `error_codes` | `array<string>` | 是 | 提取到的去重 SVN 错误码（如 `["E155009", "E720005"]`），超时等无码场景为 `[]` |
| `blocked_files` | `array<string>` | 是 | 最多 **`10`** 条脱敏阻塞文件相对路径（单条 `<= 80` 字符，不含绝对盘符/用户名目录） |
| `blocked_files_truncated` | `bool` | 是 | 阻塞文件总数超过 `len(blocked_files)` 时为 `true` |
| `cleanup_attempts` | `int` | 是 | 根目录 `svn cleanup` 实际尝试次数（`1` 或 `2`） |
| `access_denied` | `bool` | 是 | 是否命中 `E720005` / 拒绝访问 |
| `readonly_cleared` | `array<string>` | 否 | 本次已自动去除只读属性的相对路径列表（最多 `10` 条） |
| `process_cleanup` | `object` | 否 | 残留进程定向清理汇总：`{ attempted: bool, killed_count: int, failed_count: int, skipped_count: int }` |
| `original_error_summary` | `string` | 否 | 触发清理前的原始脱敏错误摘要（如先由 `svn update` 触发），可能为空字符串 |
| `summary` | `string` | 是 | 脱敏简短中文摘要（`<= 240` 字符） |
| `dedup_key` | `string` | 否 | `<machine_id>:svn_lock_cleanup_failed:<project_or_preset>:<error_fingerprint>` |
| `occurred_at` | `string` | 是 | 发生时间（ISO-8601 带时区） |

### 4.4 ACK、安全校验、冷却与双环境路由（与前两轮完全一致）

1. **无需 ACK**：单向 Fire-and-Forget 事件，不进入串行 ACK 队列，**严禁**新建、修改或释放任何远程打包任务锁。
2. **断线不补报**：未连接受管通道或发送被拒时，UUL 静默记本地日志并继续展示界面错误弹窗，**一期不做持久化离线补报**（避免人工解锁后重连误报）。
3. **安全校验**：仅接受完成鉴权与 `hello` 握手的受管会话；校验 `payload.machine_id == 当前会话 hello 绑定的 machine_id`，不一致直接丢弃并记安全审计日志。
4. **双层去重防刷屏**：
   - 客户端内存冷却默认 **`300 秒`（5 分钟）**（按 `(channel_id, "svn_lock_cleanup_failed", project_key, error_fingerprint)` 去重，**若错误码或阻塞文件集变化则立即放行新告警**）；
   - 建议服务端叠加 `msg_id` 幂等（10 分钟）+ `dedup_key` 冷却（`300s～600s`）+ 时效性检查（丢弃 `now - occurred_at > 600s` 过期帧）+ 单机每分钟限流。
5. **双环境路由策略**：UUL 默认 **`prefer_prod`**（同时在线时仅发 `figgo_erp_prod`，仅 `dev` 在线时发 `figgo_erp_dev`）；如两环境推送不同群且需双推，请反馈改为 `all_connected`。
6. **取消与诊断不告警**：用户主动取消或点击「仅预检诊断」不会发送 `svn_lock_cleanup_failed`。

---

## 5. 群消息播报模板示例

**模板 1：本地手动打包 — 仓库根目录清理失败（`E155009 / E720005` 拒绝访问）**

```markdown
🚨 **打包机 SVN 仓库锁死清理失败告警（本地手动打包）**
- **机器**：`BUILD-PC-01`（`d4e5f607...`）
- **项目 / 预设**：WH_BYBinJiangYuan（模式：发布）
- **失败步骤**：3. 项目同步 / 初始化
- **错误码**：`E155009`、`E720005`（拒绝访问）
- **阻塞文件**：
  - `Content/WH_UI/WBP_TextRoll.uasset`（已尝试去除只读属性）
- **自动处理**：已清理残留进程（终止 1 个 / 失败 0 个），并重试根目录 `svn cleanup` 2 次仍失败
- **建议处理**：请在打包机检查文件句柄占用（如资源管理器、杀毒软件、TortoiseSVN 或高权限 UE 进程）及目录权限后手动执行 Cleanup
- **时间**：2026-12-24 13:16:48（`run_id: bf937af3dfac...`）
```

**模板 2：本地手动打包 — `svn cleanup` 超时 / 进程清理权限不足**

```markdown
🚨 **打包机 SVN 仓库锁死清理失败告警（本地手动打包）**
- **机器**：`BUILD-PC-01`（`d4e5f607...`）
- **项目 / 预设**：WH_BYBinJiangYuan（模式：发布）
- **失败步骤**：3. 项目同步 / 初始化
- **失败详情**：SVN 仓库根目录清理失败，已中断：项目 WH_BYBinJiangYuan（svn cleanup 超时），已尝试清理残留进程（失败 1 个）
- **建议处理**：请在打包机以管理员权限检查卡死的 SVN/UE 进程及磁盘健康状态
- **时间**：2026-12-24 13:16:48
```

**模板 3：对照参考 — 远程派单清理失败（`pack.event` `failed` 原样透传）**

```markdown
❌ **远程自动打包失败（SVN 仓库清理失败）**
- **任务 ID**：`a1b2c3d4e5f6...`
- **机器**：`BUILD-PC-01`
- **失败步骤**：项目同步 / 初始化
- **失败原因**：SVN 仓库根目录清理失败，已中断：项目 WH_BYBinJiangYuan（E155009、E720005），阻塞文件 Content/WH_UI/WBP_TextRoll.uasset（拒绝访问）；已尝试清理残留进程（终止 1 个）并重试 2 次仍失败，请检查文件占用或权限
```

---

## 6. 联调与验收清单

### 场景 A：远程派单 SVN 锁死清理
- [ ] **A1（自动解锁继续打包）**：在测试工作副本制造可清理的 `locked` 或残留进程锁后由 DEV 群派单，确认 UUL 自动清理残留进程并完成根目录 `svn cleanup` 后顺利继续更新与打包。
- [ ] **A2（清理失败真实原因透传）**：用只读/独占句柄锁定某测试文件制造 `E720005`（或模拟 `cleanup` 失败）并由 DEV 群派单，确认立即失败且群消息完整展示真实错误码与阻塞相对路径，**无误导性 `E155037`**、无固定兜底文案覆盖。
- [ ] **A3（ACK 校验兼容）**：确认含 `E155009`、`E720005`、`/`、中文标点的 `pack.event.payload.reason` 返回 `pack.ack { status: "ok" }`，并正确释放任务锁。
- [ ] **A4（不双发）**：场景 A2 触发时，群内仅出现 1 条 `pack.event` 失败消息，**不**额外触发 `machine.alert`。
- [ ] **A5（脱敏核验）**：确认群消息与 ERP 日志均不包含 `E:\...` 绝对路径、用户名目录、SVN URL、Token 或堆栈。

### 场景 B：本地手动打包主动告警
- [ ] **B1（`E720005` 主动告警）**：打包机手动打包触发根目录清理失败，确认群内收到 `event / machine.alert`（`alert_type: "svn_lock_cleanup_failed"`），正确展示错误码、阻塞文件、进程清理统计与重试次数。
- [ ] **B2（无阻塞文件/超时降级模板）**：模拟 `error_codes: []`、`blocked_files: []`、`cleanup_attempts: 1`，确认播报模板优雅渲染不报错。
- [ ] **B3（列表截断展示）**：模拟 `blocked_files_truncated: true`（> 10 个文件），确认群消息不刷屏并正确提示“仅展示前 10 项”。
- [ ] **B4（不干扰任务锁）**：触发 `machine.alert` 后，确认 ERP 未创建、修改或释放任何远程任务锁。
- [ ] **B5（冷却防刷屏）**：5 分钟内连续手动触发同项目同错误码同文件失败 2～3 次，确认不刷屏；变更阻塞文件或错误码后立即允许新告警。
- [ ] **B6（安全伪造拦截）**：模拟 `payload.machine_id != hello.machine_id`，确认 ERP 丢弃并记日志。
- [ ] **B7（断线静默降级）**：断开受管通道后手动触发清理失败，确认 UUL 本地正常弹错、无阻塞，重连后不补报过期告警。
- [ ] **B8（诊断与取消不告警）**：分别测试点击「仅预检诊断」和清理过程中主动点击「取消任务」，确认群内**不**收到告警。
- [ ] **B9（未知枚举兼容）**：模拟 `alert_type: "future_test_alert"`，确认 ERP 降级展示或忽略不崩溃。

---

## 7. 待 ERP / 云天明 Bot 团队确认事项

| 编号 | 事项 | UUL 拟定默认 | 请 ERP 侧确认 / 反馈 |
| --- | --- | --- | --- |
| 1 | `pack.event.payload.reason` 校验与展示 | 原样透传，`<= 240` 字符 | 确认不覆盖，且放行 `E155009`/`E720005`、`/`、中文标点 |
| 2 | 复用 `event / machine.alert` 新增枚举 | `alert_type: "svn_lock_cleanup_failed"` | 确认接入同一分发器与群模板 |
| 3 | 双环境同时在线告警路由 | `prefer_prod`（避免同群重复） | 确认与前两轮保持一致；如需双推请反馈 `all_connected` |
| 4 | 冷却去重与时效窗口 | 客户端 `300s`（按项目 + 错误指纹），建议服务端 `300s～600s` | 确认最终冷却时间及是否展示抑制次数 |
| 5 | 群消息是否 `@` 打包机运维/值班人 | 默认不带 `@` | 如需 `@`，请由 ERP 侧按 `machine_id` 维护责任人映射 |
| 6 | 阻塞文件列表条数上限 | `summary` / `reason` 摘录关键路径，`blocked_files` 最多 `10` 条 | 确认是否满足人工排查需求 |
