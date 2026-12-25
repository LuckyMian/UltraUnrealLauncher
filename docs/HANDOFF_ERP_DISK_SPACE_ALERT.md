# 云天明 Bot / ERP 对接说明：自动打包磁盘空间不足告警

- **文档用途**：供云天明 Bot / ERP 侧开发团队直接评审、排期与联调使用
- **编制日期**：`2026-12-25`
- **文档状态**：待 ERP 侧评审确认（协议与 UUL 侧 [DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_DISK_ALERT_UUL.md) 配套）
- **通信协议基线**：`uul.ws/1.0` / `pack.v1`（沿用现有 `figgo_erp_dev`、`figgo_erp_prod` 受管 WebSocket 长连接通道，**不开新端口**）

---

## 1. 背景与问题复盘

近期在打包机上出现两次因**步骤 0：前置检查磁盘剩余空间不足**导致自动打包立即失败的场景：

| 发生时间（UTC+8） | 本地 `run_id` | 项目 | 发布模式 | 触发方式 | 实际失败原因 |
| --- | --- | --- | --- | --- | --- |
| `2026-12-21 09:57:06` | `0d8445b050d74c108f84b5bae8da05e3` | `WH_BYBinJiangYuan` | `publish` | 前置检查失败 | 步骤 0 `disk_check` 失败（当时运行目录日志尚未上线，记录于本地耗时日志） |
| `2026-12-24 13:13:07` | `40b3684febc14154adc474597a6a0873` | `WH_BYBinJiangYuan` | `publish` | **本地手动**（`unattended=false`） | `硬盘剩余空间不足：磁盘 E:\（工程目录、打包输出目录）剩余 113.99 GB，低于最低要求 200 GB（还差 86.01 GB）。请清理磁盘空间或调整前置检查阈值后重试` |

暴露出两个需要闭环的问题：

1. **远程派单失败（有 `task_id`）**：UUL 之前在上报 `pack.event` 的 `failed` / `interrupted` 事件时未透传真实原因，写死了固定文案 `'任务失败或已取消，请检查打包机日志'`。**UUL 侧将修复为透传真实脱敏中文原因**，请 ERP 侧确认会**原样展示**该字段且字符校验不拦截。
2. **本地手动打包失败（无 `task_id`）**：当操作员直接在打包机 UUL 界面手动触发打包并卡死在步骤 0 磁盘不足时，不会产生 `task_id`，因此目前完全不通知群内。**需要双方新增一条轻量级单向告警事件 `event / machine.alert`**，用于在受管通道在线时主动播报给云天明 Bot。

---

## 2. 改动总览

| 场景 | 协议变化 | ERP / 云天明 Bot 侧工作量 | 是否影响任务锁 / ACK |
| --- | --- | --- | --- |
| **场景 A：远程派单 `pack.event`（`failed` / `interrupted`）** | **无协议变更**（继续沿用 `pack.v1`） | 核对并确认群消息**原样展示 `payload.reason`**，不覆盖、不误拦截中文/盘符反斜杠/小数 | 沿用现有 `response / pack.ack` 与任务锁释放逻辑 |
| **场景 B：本地手动打包磁盘不足主动告警** | **新增入站事件**：`event / machine.alert`（`schema_version=1`） | 新增监听与安全校验、去重冷却、群消息播报模板 | **无需 ACK，绝对不创建或释放远程打包任务锁** |

---

## 3. 场景 A：`pack.v1` 远程派单 `failed.reason` / `interrupted.reason` 展示要求

UUL 修复后，远程派单（`command / pack.start` 触发）在任意步骤失败或暂停时，仍按既有 `pack.v1` 协议串行发送 `event / pack.event` 并等待 `response / pack.ack`，但 `payload.reason` 将改为**真实脱敏的简短中文摘要**（`<= 240` 字符）。

### 3.1 报文示例

**示例 1：前置检查磁盘空间不足（`failed`）**

```json
{
  "protocol": "uul.ws/1.0",
  "msg_id": "7f3c1b2e4d5a6890123456789abcdef0",
  "correlation_id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
  "type": "event",
  "topic": "pack.event",
  "source": "uul",
  "timestamp": "2026-12-24T13:13:07+08:00",
  "payload": {
    "task_id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    "seq": 2,
    "event": "failed",
    "step": "前置检查",
    "reason": "硬盘剩余空间不足：磁盘 E:\\（工程目录、打包输出目录）剩余 113.99 GB，低于最低要求 200 GB（还差 86.01 GB）。请清理磁盘空间或调整前置检查阈值后重试"
  }
}
```

**示例 2：可恢复暂停（`interrupted`）**

```json
{
  "protocol": "uul.ws/1.0",
  "msg_id": "9c8b7a6d5e4f3210fedcba9876543210",
  "correlation_id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
  "type": "event",
  "topic": "pack.event",
  "source": "uul",
  "timestamp": "2026-12-24T14:02:11+08:00",
  "payload": {
    "task_id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    "seq": 3,
    "event": "interrupted",
    "step": "项目同步 / 初始化",
    "reason": "请检查 SVN 状态及本地修改后继续：本地修改"
  }
}
```

### 3.2 ERP / 云天明 Bot 侧核对要求

1. **原样透传展示**：群内失败/暂停卡片必须直接展示 `payload.reason`（若为空才回退默认文案），**不要**用固定提示词覆盖。
2. **字符校验兼容性（重点排查）**：请确认服务端对 `payload.reason` 的 Schema 校验**不会**因为以下字符返回 `pack.ack { status: "invalid" }`：
   - Windows 盘符反斜杠（JSON 解码后的 `E:\`）；
   - 中文标点（`：`、`（`、`）`、`、`、`；`、`。`）；
   - 浮点数与英文单位（`113.99 GB`、`86.01 GB`）；
   - 脱敏占位符（如 `<URL>`、`***`）。
3. **长度限制**：UUL 侧已保证截断在 **`<= 240` 字符**且折叠换行；建议 ERP 侧允许至少 **`512` 字符**。
4. **群消息转义**：写入钉钉 Markdown 消息前，建议对特殊控制字符（如 `@`、`` ` ``、`[`、`]`、`\` 等）做适当转义或放在引用/文本块内，避免 Markdown 排版损坏或误触发 `@所有人` / 注入。
5. **安全脱敏保证**：UUL 已在发送前剥离完整 URL、Token/Secret/密码、命令行及堆栈信息。

---

## 4. 场景 B：新增主动告警协议 `event / machine.alert`（v1）

当打包机上由**本地手动操作**触发自动打包、且在步骤 0 前置检查因磁盘问题失败时，UUL 通过已连接的受管通道（`figgo_erp_prod` / `figgo_erp_dev`）向 ERP 发送一条 `event / machine.alert` 事件。

> 设计上使用通用的 `machine.alert` topic（而非写死 `pack.disk_alert`），后续如需扩展其他机台级告警，只需新增 `alert_type` 枚举值，无需再改路由表。

### 4.1 通信信封格式

| 信封字段 | 类型 | 必填 | 值 / 约束 |
| --- | --- | --- | --- |
| `protocol` | `string` | 是 | 固定 `"uul.ws/1.0"` |
| `msg_id` | `string` | 是 | 本条告警唯一 ID（32 位小写十六进制 UUID4），用于幂等去重 |
| `correlation_id` | `string` | 是 | 固定 `""`（空字符串，明确表示不关联任何远程 `task_id`） |
| `type` | `string` | 是 | 固定 `"event"` |
| `topic` | `string` | 是 | 固定 `"machine.alert"` |
| `source` | `string` | 是 | 固定 `"uul"` |
| `timestamp` | `string` | 是 | ISO-8601 带时区时间戳，例如 `"2026-12-24T13:13:07+08:00"` |
| `payload` | `object` | 是 | 见 4.2 节字段定义 |

**示例 1：单盘剩余空间不足（`disk_space_low`）**

```json
{
  "protocol": "uul.ws/1.0",
  "msg_id": "3e2f1a0b9c8d7e6f5a4b3c2d1e0f9a8b",
  "correlation_id": "",
  "type": "event",
  "topic": "machine.alert",
  "source": "uul",
  "timestamp": "2026-12-24T13:13:07+08:00",
  "payload": {
    "schema_version": 1,
    "alert_type": "disk_space_low",
    "severity": "error",
    "trigger": "manual",
    "machine_id": "d4e5f60718293a4b5c6d7e8f9a0b1c2d",
    "hostname": "BUILD-PC-01",
    "run_id": "40b3684febc14154adc474597a6a0873",
    "project_name": "WH_BYBinJiangYuan",
    "preset_name": "WH_BYBinJiangYuan",
    "preset_id": "54a4891324394106a1abc3a296ee7f0b",
    "pack_mode": "publish",
    "step": "前置检查",
    "step_id": 0,
    "min_free_gb": 200,
    "disks": [
      {
        "drive": "E:\\",
        "disk_path": "E:\\",
        "labels": ["工程目录", "打包输出目录"],
        "free_gb": 113.99,
        "total_gb": 931.51,
        "required_gb": 200,
        "shortage_gb": 86.01,
        "error": ""
      }
    ],
    "summary": "硬盘剩余空间不足：磁盘 E:\\（工程目录、打包输出目录）剩余 113.99 GB，低于最低要求 200 GB（还差 86.01 GB）。请清理磁盘空间或调整前置检查阈值后重试",
    "dedup_key": "d4e5f60718293a4b5c6d7e8f9a0b1c2d:disk_space_low:WH_BYBinJiangYuan:E:\\",
    "occurred_at": "2026-12-24T13:13:07+08:00"
  }
}
```

**示例 2：多盘同时不足（节选 `payload.disks` 与 `dedup_key`）**

```json
{
  "disks": [
    {
      "drive": "E:\\",
      "disk_path": "E:\\",
      "labels": ["工程目录"],
      "free_gb": 113.99,
      "total_gb": 931.51,
      "required_gb": 200,
      "shortage_gb": 86.01,
      "error": ""
    },
    {
      "drive": "F:\\",
      "disk_path": "F:\\",
      "labels": ["打包输出目录", "本地发布目录"],
      "free_gb": 152.30,
      "total_gb": 1863.00,
      "required_gb": 200,
      "shortage_gb": 47.70,
      "error": ""
    }
  ],
  "dedup_key": "d4e5f60718293a4b5c6d7e8f9a0b1c2d:disk_space_low:WH_BYBinJiangYuan:E:\\,F:\\"
}
```

**示例 3：磁盘空间无法读取（`disk_probe_error`）**

```json
{
  "alert_type": "disk_probe_error",
  "severity": "error",
  "trigger": "manual",
  "disks": [
    {
      "drive": "Z:\\",
      "disk_path": "Z:\\",
      "labels": ["本地发布目录"],
      "free_gb": null,
      "total_gb": null,
      "required_gb": 200,
      "shortage_gb": null,
      "error": "系统找不到指定的路径"
    }
  ],
  "summary": "硬盘剩余空间不足：磁盘 Z:\\（本地发布目录）无法读取剩余空间：系统找不到指定的路径。请清理磁盘空间或调整前置检查阈值后重试"
}
```

> 注：若因「未配置有效的工程目录」导致前置检查失败，`alert_type` 也为 `"disk_probe_error"`，此时 `disks` 可能为空数组 `[]`，展示以 `summary` 为准。

### 4.2 `payload` 字段定义表

| 字段 | 类型 | 必填 | 说明 / 枚举 / 约束 |
| --- | --- | --- | --- |
| `schema_version` | `int` | 是 | 固定 `1`；后续若出现不兼容结构变更再递增 |
| `alert_type` | `string` | 是 | `"disk_space_low"`（空间低于阈值） / `"disk_probe_error"`（磁盘不可读或目录缺失）；ERP 应对未知值做通用降级展示或忽略 |
| `severity` | `string` | 是 | `"warning"` / `"error"` / `"critical"`；前置检查阻断失败固定 `"error"` |
| `trigger` | `string` | 是 | 固定 `"manual"`（远程派单走 `pack.event`，不会发本事件） |
| `machine_id` | `string` | 是 | UUL 实例持久化 32 位 hex ID，与连接握手 `hello.payload.machine_id` 一致 |
| `hostname` | `string` | 是 | 打包机主机名，与 `hello.payload.hostname` 一致 |
| `run_id` | `string` | 否 | UUL 本地运行 ID（32 位 hex），用于对应打包机 `logs/auto_pack/<run_id>/` 排查 |
| `project_name` | `string` | 是 | 工程名称（可能为空字符串，为空时请回退 `preset_name`） |
| `preset_name` | `string` | 是 | 自动打包预设名称（可能为空字符串） |
| `preset_id` | `string` | 否 | 预设 ID（可能为空字符串） |
| `pack_mode` | `string` | 是 | `"publish"`（发布模式，含本地发布目录检查）或 `"local"`（仅本地打包） |
| `step` | `string` | 是 | 固定 `"前置检查"` |
| `step_id` | `int` | 是 | 固定 `0` |
| `min_free_gb` | `number` | 是 | 本次检查的最低磁盘剩余空间阈值（GB，默认 `200`） |
| `disks` | `array<object>` | 是 | **仅包含失败的磁盘条目**（每项字段见下表）；无具体盘符时为 `[]` |
| `summary` | `string` | 是 | 已脱敏的简短中文摘要，`<= 240` 字符 |
| `dedup_key` | `string` | 否 | 客户端计算的建议去重键：`<machine_id>:<alert_type>:<project_or_preset>:<sorted_drives>` |
| `occurred_at` | `string` | 是 | 失败发生时间（ISO-8601 带时区） |

**`disks[]` 单项字段表**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `drive` | `string` | 是 | 规范化盘符/挂载点标签，如 `"E:\\"` |
| `disk_path` | `string` | 是 | 脱敏后的磁盘路径/挂载点（默认同 `drive`，避免泄露本机用户名或绝对目录） |
| `labels` | `array<string>` | 是 | 关联目录角色，如 `["工程目录", "打包输出目录", "构建目录", "Cook 目录", "本地发布目录"]` |
| `free_gb` | `number \| null` | 是 | 剩余空间（GB，保留 2 位小数）；读取失败时为 `null` |
| `total_gb` | `number \| null` | 是 | 磁盘总容量（GB，保留 2 位小数）；读取失败时为 `null` |
| `required_gb` | `number` | 是 | 要求最低剩余空间（GB） |
| `shortage_gb` | `number \| null` | 是 | 缺口空间（GB，保留 2 位小数）；读取失败时为 `null` |
| `error` | `string` | 否 | 仅 `OSError` 读取失败时有值，已脱敏 |

### 4.3 ACK 约定：**无需 ACK**

一期明确采用 **Fire-and-Forget 单向事件语义，无需返回 ACK**，理由如下：

1. 与既有 `event / pack.status`（`busy` 状态通知）保持完全一致的轻量事件约定，ERP 改造成本最低。
2. 本地磁盘告警不驱动任务状态机、不占用或释放任何远程任务锁，无需串行确认序号 `seq`。
3. 打包机离线或发送失败时，UUL 侧仅写本地日志并继续向操作员展示界面失败提示，**一期不做持久化离线补报**，避免磁盘早已清理后重连触发误报。
4. 信封自带唯一 `msg_id`，ERP 仍可做低成本幂等去重；如后续确需强送达保障，二期可扩展 `response / machine.alert.ack`（向后兼容 v1）。

### 4.4 安全与边界校验（ERP 侧必须执行）

1. **会话鉴权**：仅接受已完成受管 WebSocket 鉴权并完成 `hello` 握手的连接发送的 `event / machine.alert`。
2. **信封校验**：校验 `protocol == "uul.ws/1.0"`、`type == "event"`、`topic == "machine.alert"`、`source == "uul"`。
3. **身份一致性防伪造**：校验 `payload.machine_id == 当前会话 hello 绑定的 machine_id`，不一致直接丢弃并记安全审计日志。
4. **任务隔离（红线）**：收到 `machine.alert` **严禁**新建、修改、取消或释放任何远程自动打包任务及任务锁。
5. **输出安全**：向钉钉群推送前对 `hostname`、`project_name`、`preset_name`、`drive`、`summary`、`error` 做文本长度裁剪（例如展示单字段 `<= 128`、`summary <= 512`）与 Markdown 特殊字符转义。

### 4.5 幂等、防刷屏与去重建议

虽然 UUL 客户端会做内存冷却节流（默认 **`300 秒` / 5 分钟**），但客户端重启会清空内存状态，因此**强烈建议 ERP 侧同时实施以下保护**：

1. **消息级幂等**：缓存最近 `10 分钟` 内已处理的 `msg_id`，重复帧直接忽略。
2. **告警级去重/冷却**：按 `dedup_key`（若缺失则自行按 `(machine_id, alert_type, project_name || preset_name, sorted(disks[].drive))` 计算）设置冷却窗口（建议 **`300 秒`～`600 秒`**，可配置）。冷却期内命中时：
   - 默认丢弃不播报（避免操作员连续点重试刷爆群）；
   - 或记录抑制次数，冷却结束后的下一次触发附带提示（如“过去 5 分钟内已累计出现 N 次”）。
3. **时效性检查**：若 `now - occurred_at > 600 秒`，视为过期告警直接归档日志、不播报群消息。
4. **并发限流**：单台 `machine_id` 可附加全局上限（例如每分钟最多播报 3 条 `machine.alert`），防止异常循环冲击群机器人限频。

### 4.6 群消息播报模板示例

**模板 1：本地手动打包 — 磁盘空间不足（`disk_space_low`）**

```markdown
⚠️ **打包机磁盘空间不足告警（本地手动打包）**
- **机器**：`BUILD-PC-01`（`d4e5f607...`）
- **项目 / 预设**：WH_BYBinJiangYuan（模式：发布）
- **失败步骤**：0. 前置检查
- **不足磁盘**：
  - `E:\`（工程目录、打包输出目录）：剩余 **113.99 GB** / 要求 **200 GB**（还差 **86.01 GB**）
- **建议处理**：请清理对应磁盘空间或调整前置检查阈值后重试
- **时间**：2026-12-24 13:13:07（`run_id: 40b3684febc1...`）
```

**模板 2：本地手动打包 — 多盘同时不足**

```markdown
⚠️ **打包机磁盘空间不足告警（本地手动打包）**
- **机器**：`BUILD-PC-01`（`d4e5f607...`）
- **项目 / 预设**：WH_BYBinJiangYuan（模式：发布）
- **失败步骤**：0. 前置检查
- **不足磁盘**：
  - `E:\`（工程目录）：剩余 **113.99 GB** / 要求 **200 GB**（还差 **86.01 GB**）
  - `F:\`（打包输出目录、本地发布目录）：剩余 **152.30 GB** / 要求 **200 GB**（还差 **47.70 GB**）
- **建议处理**：请清理对应磁盘空间或调整前置检查阈值后重试
- **时间**：2026-12-24 13:13:07
```

**模板 3：本地手动打包 — 磁盘无法读取（`disk_probe_error`）**

```markdown
⚠️ **打包机磁盘检查异常（本地手动打包）**
- **机器**：`BUILD-PC-01`（`d4e5f607...`）
- **项目 / 预设**：WH_BYBinJiangYuan（模式：发布）
- **失败步骤**：0. 前置检查
- **异常详情**：磁盘 `Z:\`（本地发布目录）无法读取剩余空间：系统找不到指定的路径
- **建议处理**：请检查打包机磁盘挂载状态或预设目录配置
- **时间**：2026-12-24 13:13:07
```

**模板 4：对照参考 — 远程派单失败（`pack.event` `failed` 原样透传）**

```markdown
❌ **远程自动打包失败**
- **任务 ID**：`a1b2c3d4e5f6...`
- **机器**：`BUILD-PC-01`
- **失败步骤**：前置检查
- **失败原因**：硬盘剩余空间不足：磁盘 E:\（工程目录、打包输出目录）剩余 113.99 GB，低于最低要求 200 GB（还差 86.01 GB）。请清理磁盘空间或调整前置检查阈值后重试
```

### 4.7 双环境（DEV / PROD）通道与群路由说明

部分打包机可能**同时连接** `figgo_erp_dev` 与 `figgo_erp_prod`：

- UUL 侧拟定默认路由策略为 **`prefer_prod`**：仅当 `figgo_erp_prod` 在线时发送给正式服务；仅 `figgo_erp_dev` 在线时发送给 DEV 服务，避免同一台打包机向同一钉钉群发两条重复告警。
- 若 ERP 侧 DEV 与 PROD 推送到**不同的群**、且希望双连机器在两个群都告警，请反馈给 UUL 侧改为 `all_connected`。
- 联调阶段可仅连接 `figgo_erp_dev`，验证完毕后再上线 PROD。

---

## 5. 联调与验收清单

- [ ] **场景 A1（远程派单磁盘不足）**：通过 DEV 群派单，将测试机前置检查阈值调高至大于磁盘剩余空间，核对群内收到 `failed` 通知且**完整展示盘符、剩余 GB、阈值 GB、还差 GB**，无固定兜底文案覆盖。
- [ ] **场景 A2（远程派单 ACK 正常）**：确认包含 `\`、中文标点、小数 GB 的 `pack.event.payload.reason` 返回 `pack.ack { status: "ok" }`，不会误判 `invalid`。
- [ ] **场景 A3（远程派单不双发）**：场景 A1 触发时，群内仅出现 1 条远程派单失败消息，**不应**同时触发本地 `machine.alert`。
- [ ] **场景 A4（远程派单暂停原因）**：触发一次可恢复暂停（如本地存在未提交改动），确认 `interrupted.reason` 原样展示真实中文原因。
- [ ] **场景 B1（本地手动单盘不足）**：在打包机 UUL 手动点击「开始打包」触发步骤 0 失败，确认群内收到 `machine.alert` 播报且字段齐全（机器、项目/预设、盘符、剩余/阈值/缺口、时间）。
- [ ] **场景 B2（本地手动多盘不足）**：构造 2 块磁盘低于阈值，确认群消息正确列出全部不足盘符。
- [ ] **场景 B3（本地手动磁盘不可读）**：模拟 `disk_probe_error`，确认群消息正确展示读取异常，无崩溃或 `null GB` 报错。
- [ ] **场景 B4（不干扰任务锁）**：触发 `machine.alert` 后，确认 ERP 未创建新打包任务、未影响其他机器或当前任务锁状态。
- [ ] **场景 B5（防刷屏与冷却）**：5 分钟内连续手动触发 2～3 次同项目同盘符失败，确认群内不刷屏；间隔超过冷却期或切换不同项目/盘符后正常告警。
- [ ] **场景 B6（安全伪造拦截）**：模拟 `payload.machine_id` 与当前会话 `hello.machine_id` 不一致的帧，确认 ERP 丢弃并记日志，不发群消息。
- [ ] **场景 B7（断线降级）**：断开受管通道后在打包机手动触发磁盘不足，确认 UUL 本地正常提示失败、无报错阻塞；重连后不应突然补报过期告警。
- [ ] **场景 B8（预检诊断不打扰）**：在打包机点击「仅预检诊断」触发磁盘不足，确认群内**不**收到告警消息。

---

## 6. 待 ERP / 云天明 Bot 团队确认事项

| 编号 | 事项 | UUL 拟定默认 | 请 ERP 侧确认 / 反馈 |
| --- | --- | --- | --- |
| 1 | `pack.event.payload.reason` 展示与校验 | 原样透传，`<= 240` 字符 | 确认不会覆盖，且放行 `\`、中文标点、小数 GB |
| 2 | 双环境同时在线时的告警投递策略 | `prefer_prod`（避免同群重复） | 确认 DEV 与 PROD 是否共用同一钉钉群；是否需要改为 `all_connected` |
| 3 | 去重冷却窗口时长 | 客户端 `300s`，建议服务端 `300s～600s` | 确认最终冷却时间与是否需要“累计抑制次数”摘要 |
| 4 | 群消息是否需要 `@` 指定负责人 | 模板不带 `@`（避免误扰） | 如需 `@` 机器管理员/值班人，由 ERP 侧维护映射关系 |
| 5 | `disk_path` 脱敏粒度 | 默认传规范化盘符/挂载点（如 `E:\`）+ 目录角色 | 确认是否已满足运维清理定位需求（如需完整绝对路径需另行评估脱敏策略） |
| 6 | 是否同步接收 `disk_probe_error` | 是（与 `disk_space_low` 同 topic） | 确认接受并配置对应文案模板 |
