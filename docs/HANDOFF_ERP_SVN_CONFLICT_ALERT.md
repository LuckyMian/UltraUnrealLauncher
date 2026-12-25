# 云天明 Bot / ERP 对接说明：自动打包 SVN 冲突双端告警与拉取策略调整

- **文档用途**：供云天明 Bot / ERP 侧开发团队直接评审、排期与联调使用
- **编制日期**：`2026-12-25`
- **文档状态**：待 ERP 侧评审确认（与 UUL 侧 [DEV_PLAN_AUTOPACK_SVN_PULL_AND_CONFLICT_ALERT_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_SVN_PULL_AND_CONFLICT_ALERT_UUL.md) 配套）
- **通信协议基线**：`uul.ws/1.0` / `pack.v1`（沿用现有 `figgo_erp_dev`、`figgo_erp_prod` 受管 WebSocket 长连接通道，**不开新端口**）
- **统一告警基线**：复用磁盘空间不足告警文档 [HANDOFF_ERP_DISK_SPACE_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_DISK_SPACE_ALERT.md) 定义的统一单向事件 **`event / machine.alert`**（`schema_version=1`）

---

## 1. 背景与本次调整摘要

近期打包机在步骤 3（项目同步 / 初始化）出现多次远程派单被拦截暂停的记录：

| 发生时间（UTC+8） | 本地 `run_id` | 项目 | 结果 | 原因 |
| --- | --- | --- | --- | --- |
| `2026-12-21 11:50:33` | `39c835bf63b646d0a917e878fa1c2b9d` | `WH_BYBinJiangYuan` | `paused`（步骤 3） | 步骤 3 同步拦截（当日运行目录日志上线前记录于耗时日志） |
| `2026-12-21 19:16:31` | `1bcf2114885f401ba1f3847b54f4fac8` | `WH_BYBinJiangYuan` | `paused`（步骤 3） | 步骤 3 同步拦截 |
| `2026-12-23 21:45:57` | `59c271afa3d14d5cb230ee136a0a541c` | `WH_BYBinJiangYuan` | `paused`（步骤 3） | **远程派单（`unattended=true`）**：`local_changes=16, conflicts=0`，因硬拦截报错 `"请检查 SVN 状态及本地修改后继续：本地修改"` |

UUL 侧即将落地 5 项改造：

1. 自动打包默认策略改为**「项目仓库仅拉取不提交」**（本地与远程无人值守一致生效）。
2. 远端有更新且无冲突时**直接 `svn update` 拉取并继续打包**（不再因普通本地修改直接暂停拦截）。
3. **远程派单**遇到 SVN 冲突时（检查阶段或 `svn update` 后产生冲突），立即中断并通过既有 `pack.event` 透传含**项目名、冲突文件数及摘要列表**的真实脱敏中文原因。
4. **本地手动打包**遇到 SVN 冲突时，同样立即中断，并通过统一主动告警事件 **`event / machine.alert`（`alert_type: "svn_conflict"`）** 主动通知 ERP / 云天明 Bot。
5. 修复无人值守暂停后打包机卡死必须重启 UUL 的 Bug，确保人工取消挂起任务或切回手动打包时，**先可靠向 ERP 回报 `failed` 终态再释放忙碌状态 `busy=false`**。

---

## 2. ERP / 云天明 Bot 侧改动总览

| 场景 | 协议与事件 | ERP / 云天明 Bot 侧工作量 | 对任务锁 / ACK 的影响 |
| --- | --- | --- | --- |
| **场景 A：远程派单 SVN 冲突中断** | 无新协议（继续沿用 `pack.v1` `event / pack.event` 的 `interrupted` 或 `failed`） | 确认群消息**原样展示 `payload.reason`**，校验规则放行中文标点/路径斜杠/数字/括注 | 沿用 `response / pack.ack`；推荐 `interrupted` 保持任务占用（见第 3 节） |
| **场景 B：本地手动打包 SVN 冲突主动告警** | **共用** `event / machine.alert`（`schema_version=1`），新增枚举 `alert_type: "svn_conflict"` | 在 `machine.alert` 分发器中新增 `svn_conflict` 模板与去重键处理 | **无需 ACK，严禁创建或释放远程打包任务锁** |
| **场景 C：人工取消挂起的远程任务** | 既有 `pack.event` `failed` + 既有 `pack.status { busy: false }` | 核对收到人工取消终态 `failed` 后正确释放任务锁并推送群通知 | 严格先 `failed` 终态，再 `busy=false` |

---

## 3. 场景 A：远程派单 SVN 冲突事件透传要求（`pack.v1`）

### 3.1 中断语义约定（待确认）

- **推荐默认策略（`PAUSED` / `interrupted`）**：
  - SVN 冲突属于可人工介入恢复的问题，UUL 中断并发送 `event / pack.event`（`event: "interrupted"`），保持 `busy=true` 占用状态，避免其他远程派单覆盖冲突现场。
  - 操作员在打包机解决冲突后可点「继续远程任务」续跑；或点「取消远程任务」/ 切换手动打包确认取消时，UUL 会发送终态 **`event: "failed"`** 并随后上报 `busy=false`，释放 ERP 任务锁。
- *备选策略（`FAILED` / `failed`）*：若 ERP / 运维团队希望冲突时**立即释放任务锁**、人工解决冲突后重新派单，请在第 7 节反馈，UUL 可统一切换为 `event: "failed"`。

### 3.2 报文示例

**示例 1：检查阶段检测到 SVN 冲突（`interrupted`）**

```json
{
  "protocol": "uul.ws/1.0",
  "msg_id": "2a4b6c8d0e1f3a5b7c9d0e1f2a3b4c5d",
  "correlation_id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
  "type": "event",
  "topic": "pack.event",
  "source": "uul",
  "timestamp": "2026-12-25T11:30:12+08:00",
  "payload": {
    "task_id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    "seq": 2,
    "event": "interrupted",
    "step": "项目同步 / 初始化",
    "reason": "SVN 存在冲突，已中断：项目 WH_BYBinJiangYuan 共 3 个冲突文件（Content/Maps/Main.umap、Config/DefaultGame.ini、Source/Game/Player.cpp），请人工解决冲突后继续"
  }
}
```

**示例 2：拉取 `svn update` 后产生冲突且超过 5 个文件（`interrupted`）**

```json
{
  "protocol": "uul.ws/1.0",
  "msg_id": "8e7d6c5b4a39281706f5e4d3c2b1a09f",
  "correlation_id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
  "type": "event",
  "topic": "pack.event",
  "source": "uul",
  "timestamp": "2026-12-25T11:42:08+08:00",
  "payload": {
    "task_id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    "seq": 2,
    "event": "interrupted",
    "step": "项目同步 / 初始化",
    "reason": "SVN 更新后产生冲突，已中断：项目 WH_BYBinJiangYuan 共 8 个冲突文件（Content/A.uasset、Content/B.uasset、Content/C.uasset、Content/D.uasset、Content/E.uasset 等），请人工解决冲突后继续"
  }
}
```

**示例 3：挂起后操作员取消或切换手动打包（`failed` 终态）**

```json
{
  "protocol": "uul.ws/1.0",
  "msg_id": "5c4d3e2f1a0b9c8d7e6f5a4b3c2d1e0f",
  "correlation_id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
  "type": "event",
  "topic": "pack.event",
  "source": "uul",
  "timestamp": "2026-12-25T11:45:30+08:00",
  "payload": {
    "task_id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    "seq": 3,
    "event": "failed",
    "step": "项目同步 / 初始化",
    "reason": "操作员在打包机取消并改用手动打包"
  }
}
```

### 3.3 ERP 侧校验与展示要求

1. **原样展示 `payload.reason`**：群通知直接呈现 UUL 透传的脱敏中文原因，不要用固定文案覆盖。
2. **字符校验放行清单**（避免误判 `pack.ack { status: "invalid" }`）：
   - 相对路径中的斜杠 `/`、点号 `.`、下划线 `_`、连字符 `-`、偶发 Windows 分隔符 `\`；
   - 中文标点（`：`、`（`、`）`、`、`、`；`、`。`）；
   - 脱敏占位符（`<URL>`、`***`）。
3. **长度预算**：UUL 保证截断在 **`<= 240` 字符**且折叠换行；建议 ERP 侧上限允许至少 **`512` 字符**。
4. **群消息转义**：写入钉钉 Markdown 前对 `@`、`` ` ``、`[`、`]`、`\`、`*` 等字符做转义或放入引用/纯文本块，避免排版破坏或误触发 `@所有人`。
5. **可选结构化扩展**：一期为了保持 `pack.v1` 100% 兼容、避免触发未知字段拒绝，冲突摘要直接编码在 `payload.reason` 内；若 ERP 后续希望单独消费 `conflict_count` / `conflict_files`，可双方约定作为 `pack.event` 的**可选扩展字段**增加。

---

## 4. 场景 B：本地手动打包 SVN 冲突主动告警（`event / machine.alert`）

### 4.1 统一主动告警通道设计建议

与磁盘空间不足告警 [HANDOFF_ERP_DISK_SPACE_ALERT.md](file:///e:/UltraUnrealLauncher/docs/HANDOFF_ERP_DISK_SPACE_ALERT.md) **共用同一个 topic（`machine.alert`）与同一个信封格式**，通过 `payload.alert_type` 区分告警类型：

| `alert_type` | 场景 | 默认 `severity` | 来源步骤 | 专属载荷字段 |
| --- | --- | --- | --- | --- |
| `"disk_space_low"` | 磁盘剩余空间低于阈值 | `"error"` | `0. 前置检查` | `min_free_gb`、`disks[]` |
| `"disk_probe_error"` | 磁盘空间无法读取或目录缺失 | `"error"` | `0. 前置检查` | `min_free_gb`、`disks[]` |
| **`"svn_conflict"`**（本次新增） | **手动打包检出 SVN 冲突或 `svn update` 后产生冲突** | **`"warning"`**（若定为 `failed` 可用 `"error"`） | **`3. 项目同步 / 初始化`** | **`sync_stage`、`conflict_count`、`conflict_files[]`、`conflict_truncated`** |
| *（未知枚举）* | 未来扩展 | — | — | ERP 按通用模板展示 `summary` 或忽略，不报错 |

### 4.2 通信信封格式（与磁盘告警完全一致）

| 信封字段 | 类型 | 必填 | 值 / 约束 |
| --- | --- | --- | --- |
| `protocol` | `string` | 是 | 固定 `"uul.ws/1.0"` |
| `msg_id` | `string` | 是 | 本条告警唯一 ID（32 位小写十六进制 UUID4），用于幂等去重 |
| `correlation_id` | `string` | 是 | 固定 `""`（不关联任何远程 `task_id`） |
| `type` | `string` | 是 | 固定 `"event"` |
| `topic` | `string` | 是 | 固定 `"machine.alert"` |
| `source` | `string` | 是 | 固定 `"uul"` |
| `timestamp` | `string` | 是 | ISO-8601 带时区时间戳 |
| `payload` | `object` | 是 | 见 4.3 节字段表 |

### 4.3 `payload` 完整示例与字段定义

**示例 1：手动打包检查阶段冲突（`pre_update_check`）**

```json
{
  "protocol": "uul.ws/1.0",
  "msg_id": "9f8e7d6c5b4a3210fedcba9876543210",
  "correlation_id": "",
  "type": "event",
  "topic": "machine.alert",
  "source": "uul",
  "timestamp": "2026-12-25T11:32:05+08:00",
  "payload": {
    "schema_version": 1,
    "alert_type": "svn_conflict",
    "severity": "warning",
    "trigger": "manual",
    "machine_id": "d4e5f60718293a4b5c6d7e8f9a0b1c2d",
    "hostname": "BUILD-PC-01",
    "run_id": "71f0c8b2e3a445669a8b7c6d5e4f3a2b",
    "project_name": "WH_BYBinJiangYuan",
    "preset_name": "WH_BYBinJiangYuan",
    "preset_id": "54a4891324394106a1abc3a296ee7f0b",
    "pack_mode": "publish",
    "step": "项目同步 / 初始化",
    "step_id": 3,
    "sync_stage": "pre_update_check",
    "conflict_count": 3,
    "conflict_files": [
      { "path": "Content/Maps/Main.umap", "label": "文本冲突" },
      { "path": "Config/DefaultGame.ini", "label": "文本冲突" },
      { "path": "Source/Game/Player.cpp", "label": "树冲突" }
    ],
    "conflict_truncated": false,
    "summary": "SVN 存在冲突，已中断：项目 WH_BYBinJiangYuan 共 3 个冲突文件（Content/Maps/Main.umap、Config/DefaultGame.ini、Source/Game/Player.cpp），请人工解决冲突后继续",
    "dedup_key": "d4e5f60718293a4b5c6d7e8f9a0b1c2d:svn_conflict:WH_BYBinJiangYuan:a1b2c3d4e5f6",
    "occurred_at": "2026-12-25T11:32:05+08:00"
  }
}
```

**示例 2：手动打包 `svn update` 后冲突且超过 10 个文件（`conflict_truncated: true`）**

```json
{
  "alert_type": "svn_conflict",
  "severity": "warning",
  "trigger": "manual",
  "step": "项目同步 / 初始化",
  "step_id": 3,
  "sync_stage": "post_update",
  "conflict_count": 14,
  "conflict_files": [
    { "path": "Content/A.uasset", "label": "文本冲突" },
    { "path": "Content/B.uasset", "label": "文本冲突" }
  ],
  "conflict_truncated": true,
  "summary": "SVN 更新后产生冲突，已中断：项目 WH_BYBinJiangYuan 共 14 个冲突文件（Content/A.uasset、Content/B.uasset、Content/C.uasset、Content/D.uasset、Content/E.uasset 等），请人工解决冲突后继续"
}
```

**`svn_conflict` 通用 + 专属字段表**

| 字段 | 类型 | 必填 | 说明 / 约束 |
| --- | --- | --- | --- |
| `schema_version` | `int` | 是 | 固定 `1` |
| `alert_type` | `string` | 是 | 固定 `"svn_conflict"` |
| `severity` | `string` | 是 | `"warning"`（暂停） / `"error"`（若终态策略定为失败） |
| `trigger` | `string` | 是 | 固定 `"manual"`（远程派单走 `pack.event`，不会发本事件） |
| `machine_id` | `string` | 是 | 与 `hello.payload.machine_id` 一致的 32 位 hex |
| `hostname` | `string` | 是 | 打包机主机名，与 `hello.payload.hostname` 一致 |
| `run_id` | `string` | 否 | 本地运行 ID（对应 `logs/auto_pack/<run_id>/`） |
| `project_name` | `string` | 是 | 项目名（为空时请回退 `preset_name`） |
| `preset_name` | `string` | 是 | 自动打包预设名称 |
| `preset_id` | `string` | 否 | 预设 ID |
| `pack_mode` | `string` | 是 | `"publish"` 或 `"local"` |
| `step` | `string` | 是 | 默认 `"项目同步 / 初始化"`（预留后续可扩展 `"外部仓库同步"`） |
| `step_id` | `int` | 是 | 默认 `3`（预留后续可扩展 `1`） |
| `sync_stage` | `string` | 是 | `"pre_update_check"`（检查阶段已存在冲突） / `"post_update"`（拉取 `svn update` 后产生冲突） |
| `conflict_count` | `int` | 是 | 冲突文件总数（`>= 1`） |
| `conflict_files` | `array<object>` | 是 | 最多 **`10`** 条脱敏冲突项（**仅含相对路径**，不含绝对盘符/用户目录） |
| `conflict_files[].path` | `string` | 是 | 脱敏相对路径（`<= 80` 字符） |
| `conflict_files[].label` | `string` | 否 | 冲突类型标签（如 `"文本冲突"`、`"属性冲突"`、`"树冲突"`，可能为空） |
| `conflict_truncated` | `bool` | 是 | `conflict_count > len(conflict_files)` 时为 `true` |
| `summary` | `string` | 是 | 脱敏简短中文摘要（`<= 240` 字符，含项目名、冲突总数与前 5 条文件摘要） |
| `dedup_key` | `string` | 否 | `<machine_id>:svn_conflict:<project_or_preset>:<conflict_fingerprint>` |
| `occurred_at` | `string` | 是 | 发生时间（ISO-8601 带时区） |

### 4.4 ACK、安全、冷却与路由约定（与磁盘告警保持一致）

1. **无需 ACK**：单向 Fire-and-Forget 事件，不入串行 ACK 队列，**严禁**触发/修改/释放远程任务锁。
2. **断线不补报**：打包机未连接受管通道或发送被拒时，UUL 静默写本地日志，**一期不做持久化离线补报**（避免人工早已解决冲突后重连误报）。
3. **安全校验**：仅接受受管且完成 `hello` 握手的会话；强制校验 `payload.machine_id == 当前会话 hello 绑定的 machine_id`，不一致丢弃并审计日志。
4. **双层去重防刷屏**：
   - 客户端内存冷却默认 **`300 秒`（5 分钟）**（按 `(channel_id, "svn_conflict", project_key, conflict_fingerprint)` 去重，**若冲突文件集发生变化则立即允许新告警**）；
   - 建议服务端同时维护 `msg_id` 幂等（10 分钟）+ `dedup_key` 冷却（`300s～600s`）+ 时效性检查（丢弃 `now - occurred_at > 600s` 的过期帧）+ 单机每分钟限流。
5. **双环境路由策略**：UUL 拟定默认 **`prefer_prod`**（同时连 `prod` 与 `dev` 时仅发 `prod`，仅连 `dev` 时发 `dev`）；如两环境推送不同群且需双推，请反馈改为 `all_connected`。
6. **预检诊断不打扰**：`diagnostic=true` 时不发送 `machine.alert`。

---

## 5. 群消息播报模板示例

**模板 1：本地手动打包 — 检查阶段 SVN 冲突**

```markdown
⚠️ **打包机 SVN 冲突告警（本地手动打包）**
- **机器**：`BUILD-PC-01`（`d4e5f607...`）
- **项目 / 预设**：WH_BYBinJiangYuan（模式：发布）
- **中断步骤**：3. 项目同步 / 初始化（检查阶段）
- **冲突数量**：**3** 个文件
- **冲突文件摘要**：
  - `Content/Maps/Main.umap`（文本冲突）
  - `Config/DefaultGame.ini`（文本冲突）
  - `Source/Game/Player.cpp`（树冲突）
- **建议处理**：请在打包机解决 SVN 冲突后继续打包
- **时间**：2026-12-25 11:32:05（`run_id: 71f0c8b2e3a4...`）
```

**模板 2：本地手动打包 — `svn update` 后冲突且列表截断**

```markdown
⚠️ **打包机 SVN 冲突告警（本地手动打包）**
- **机器**：`BUILD-PC-01`（`d4e5f607...`）
- **项目 / 预设**：WH_BYBinJiangYuan（模式：发布）
- **中断步骤**：3. 项目同步 / 初始化（SVN 更新后）
- **冲突数量**：**14** 个文件（仅展示前 10 项）
- **冲突文件摘要**：
  - `Content/A.uasset`（文本冲突）
  - `Content/B.uasset`（文本冲突）
  - ……（其余请至打包机查看）
- **建议处理**：请在打包机解决 SVN 冲突后继续打包
- **时间**：2026-12-25 11:42:08
```

**模板 3：对照参考 — 远程派单 SVN 冲突（`pack.event` `interrupted` 原样透传）**

```markdown
⏸️ **远程自动打包已暂停（SVN 冲突）**
- **任务 ID**：`a1b2c3d4e5f6...`
- **机器**：`BUILD-PC-01`
- **暂停步骤**：项目同步 / 初始化
- **原因**：SVN 更新后产生冲突，已中断：项目 WH_BYBinJiangYuan 共 8 个冲突文件（Content/A.uasset、Content/B.uasset、Content/C.uasset、Content/D.uasset、Content/E.uasset 等），请人工解决冲突后继续
- **后续操作**：请在打包机解决冲突后继续任务，或取消任务释放打包机
```

**模板 4：对照参考 — 挂起后操作员取消或切换手动打包（`pack.event` `failed`）**

```markdown
❌ **远程自动打包已终止**
- **任务 ID**：`a1b2c3d4e5f6...`
- **机器**：`BUILD-PC-01`
- **终止步骤**：项目同步 / 初始化
- **原因**：操作员在打包机取消并改用手动打包
```

---

## 6. 联调与验收清单

### 场景 A：远程派单 SVN 拉取与冲突
- [ ] **A1（普通本地修改不再拦截）**：在测试工作副本保留 1 个普通未提交修改（如 `M`），远端推 1 个无冲突新提交，通过 DEV 群派单，确认自动直接 `svn update` 并顺利进入步骤 4 及后续打包，不再在步骤 3 暂停。
- [ ] **A2（远程检查阶段冲突）**：在测试工作副本预置 2 个 SVN 冲突文件，通过 DEV 群派单，确认立即中断且群内收到真实原因（含项目名、冲突文件数 `2` 及相对路径列表），无固定兜底文案覆盖。
- [ ] **A3（远程 `svn update` 后冲突）**：构造与远端冲突的本地改动并派单，确认拉取后立即中断并提醒冲突详情，不进入步骤 4。
- [ ] **A4（ACK 校验正常）**：确认含 `/`、`\`、`.`、`_`、中文标点的 `reason` 返回 `pack.ack { status: "ok" }`，不误判 `invalid`。
- [ ] **A5（不双发）**：场景 A2 / A3 触发时，群内仅发 1 条 `pack.event` 通知，**不**额外发送 `machine.alert`。
- [ ] **A6（脱敏检查）**：确认群消息与日志中**不包含**打包机绝对盘符路径（如 `E:\...`）、用户名目录、SVN 地址或凭据。

### 场景 B：本地手动打包 SVN 冲突主动告警
- [ ] **B1（手动检查阶段冲突）**：打包机手动点「一键开始打包」，确认发送 `event / machine.alert`（`alert_type: "svn_conflict"`、`sync_stage: "pre_update_check"`），群播报字段齐全。
- [ ] **B2（手动 `svn update` 后冲突）**：确认发送 `sync_stage: "post_update"`，并能正确渲染多条及 `conflict_truncated: true` 截断提示。
- [ ] **B3（不干扰任务锁）**：触发 `machine.alert` 后，确认 ERP 未新建/修改/释放任何打包任务锁。
- [ ] **B4（冷却防刷屏）**：5 分钟内连续手动触发同项目同组冲突 2～3 次，确认不刷屏；变更冲突文件集或超冷却期后恢复告警。
- [ ] **B5（安全伪造拦截）**：模拟 `payload.machine_id != hello.machine_id`，确认 ERP 丢弃不推送群消息。
- [ ] **B6（断线静默降级）**：断开受管通道后手动触发冲突，确认 UUL 本地正常暂停提示、无异常报错，重连后不补报过期告警。
- [ ] **B7（未知枚举兼容）**：模拟 `alert_type: "future_test_alert"`，确认 ERP 降级展示或忽略不崩溃。
- [ ] **B8（诊断模式不打扰）**：点击「仅预检诊断」遇到冲突时，确认不向群内发送告警。

### 场景 C：无人值守暂停解困与终态闭环
- [ ] **C1（暂停后取消释放）**：远程任务暂停后，在打包机点击「取消远程任务」，核对 ERP 按序收到 `pack.event { event: "failed" }` 与 `pack.status { busy: false }`，任务锁正确释放且可立刻派发下一单。
- [ ] **C2（暂停后切换手动打包）**：远程任务暂停后，在打包机切页切回确认状态提示不丢失，点击「一键开始打包」并在确认框选“是”，核对 ERP 先收到 `failed` 终态并释放锁，本机无需重启 UUL 即可正常执行手动打包。
- [ ] **C3（暂停后继续远程任务）**：在打包机解决冲突后点击「继续远程任务」，核对任务继续并最终上报 `completed` 终态。

---

## 7. 待 ERP / 云天明 Bot 团队确认事项

| 编号 | 事项 | UUL 拟定默认 | 请 ERP 侧确认 / 反馈 |
| --- | --- | --- | --- |
| 1 | 远程派单 SVN 冲突事件类型 | `interrupted`（保持 `busy=true` 保护现场，取消后发 `failed`） | 确认接受 `interrupted`，还是希望冲突时直接发 `failed` 立即释放任务锁 |
| 2 | `pack.event.payload.reason` 校验与展示 | 原样透传，`<= 240` 字符 | 确认不覆盖，且放行 `/`、`\`、`.`、中文标点 |
| 3 | 与磁盘告警共用 `event / machine.alert` | 同 topic，新增 `alert_type: "svn_conflict"` | 确认复用统一监听与分发路由 |
| 4 | 双环境同时在线告警策略 | `prefer_prod`（避免同群重复） | 确认是否与磁盘告警保持一致；若需双推请反馈 `all_connected` |
| 5 | 冷却去重与时效窗口 | 客户端 `300s`（按项目 + 冲突指纹），建议服务端 `300s～600s` | 确认最终冷却时间与群模板格式 |
| 6 | 群消息是否 `@` 负责人 | 默认不带 `@` | 如需 `@` 项目/机器负责人，由 ERP 侧维护映射表 |
| 7 | 冲突文件展示条数 | `reason` / `summary` 内前 `5` 条，`conflict_files` 数组最多 `10` 条 | 确认是否满足快速定位需求 |
