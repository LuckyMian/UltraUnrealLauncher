# 云天明 Bot / ERP 统一对接说明：自动打包全量告警与真实原因透传

- **文档用途**：供云天明 Bot / ERP 侧开发团队直接评审、排期与联调使用（整合原磁盘不足、SVN 冲突、SVN 锁死清理失败三份对接文档）
- **编制日期**：`2026-12-25`
- **文档状态**：待 ERP 侧评审确认（与 UUL 侧 [DEV_PLAN_AUTOPACK_BOT_ALERTS_UUL.md](file:///e:/UltraUnrealLauncher/docs/DEV_PLAN_AUTOPACK_BOT_ALERTS_UUL.md) 配套）
- **通信协议基线**：`uul.ws/1.0` / `pack.v1`（沿用现有 `figgo_erp_dev`、`figgo_erp_prod` 受管 WebSocket 长连接通道，**不开新端口**）

---

## 1. 背景与本次改动总览

近期打包机 `WH_BYBinJiangYuan` 连续出现 3 类阻断事故（步骤 0 磁盘不足、步骤 3 SVN 同步冲突/拦截、步骤 3 `E155009 / E720005` 锁死清理失败）。UUL 侧改造后，ERP / 云天明 Bot 侧只需对接以下 3 项：

| 场景 | 协议与事件 | ERP / 云天明 Bot 侧改动 | 对任务锁 / ACK 的影响 |
| --- | --- | --- | --- |
| **场景 A：远程派单失败/暂停透传** | 无新协议（沿用 `pack.v1` `event / pack.event` 的 `failed` / `interrupted`） | 确认群消息**原样展示 `payload.reason`**，Schema 校验放行盘符/路径/错误码/中文标点 | 沿用现有 `response / pack.ack` 与任务锁状态机 |
| **场景 B：本地手动打包主动告警** | **新增唯一入站事件**：`event / machine.alert`（`schema_version=1`），含 4 个 `alert_type` 枚举 | 新增统一监听、安全校验、幂等去重冷却、以及 4 类群播报模板 | **无需 ACK，严禁创建、修改或释放任何远程任务锁** |
| **场景 C：挂起远程任务人工解困闭环** | 既有 `pack.event { event: "failed" }` + `pack.status { busy: false }` | 核对收到挂起后人工取消的 `failed` 终态能正确释放任务锁并推送群通知 | 严格先 `failed` 终态，再 `busy=false` |

---

## 2. 场景 A：远程派单 `pack.event` 真实 `reason` 透传要求（`pack.v1`）

远程派单（`command / pack.start` 触发）在任意步骤失败或暂停时，仍按 `pack.v1` 协议发送 `event / pack.event` 并等待 `response / pack.ack`，UUL 将把固定兜底文案改为**真实脱敏简短中文原因**（`<= 240` 字符）。

### 2.1 三类典型 `payload.reason` 报文示例

1. **磁盘空间不足（`event: "failed"`, `step: "前置检查"`）**：
   `"硬盘剩余空间不足：磁盘 E:\\（工程目录、打包输出目录）剩余 113.99 GB，低于最低要求 200 GB（还差 86.01 GB）。请清理磁盘空间或调整前置检查阈值后重试"`
2. **SVN 冲突中断（推荐 `event: "interrupted"` 保持 `busy=true` 保护现场；也可按确认改 `failed`）**：
   `"SVN 更新后产生冲突，已中断：项目 WH_BYBinJiangYuan 共 8 个冲突文件（Content/A.uasset、Content/B.uasset、Content/C.uasset、Content/D.uasset、Content/E.uasset 等），请人工解决冲突后继续"`
3. **SVN 仓库根目录清理失败（`event: "failed"`, `step: "项目同步 / 初始化"`）**：
   `"SVN 仓库根目录清理失败，已中断：项目 WH_BYBinJiangYuan（E155009、E720005），阻塞文件 Content/WH_UI/WBP_TextRoll.uasset（拒绝访问）；已尝试清理残留进程（终止 1 个）并重试 2 次仍失败，请检查文件占用或权限"`
4. **挂起后操作员在打包机取消或切手动打包（`event: "failed"`，紧随 `pack.status { busy: false }`）**：
   `"操作员在打包机取消并改用手动打包"`

### 2.2 ERP / 云天明 Bot 侧核对要求

1. **原样展示**：群消息直接渲染 `payload.reason`（仅为空时回退默认文案），不得覆盖为固定提示语。
2. **Schema 校验放行清单**（避免误返 `pack.ack { status: "invalid" }`）：
   - Windows 盘符反斜杠 `\`、相对路径斜杠 `/`、点号 `.`、下划线 `_`、连字符 `-`；
   - SVN 错误码（如 `E155009`、`E720005`、`E155037`、`E155004`、`E200042`）与小数/单位（`113.99 GB`）；
   - 中文标点（`：`、`（`、`）`、`、`、`；`、`。`、`，`）及脱敏占位符（`<URL>`、`***`）。
3. **长度与安全**：UUL 保证截断至 `<= 240` 字符、折叠换行并剥离 URL/Token/绝对用户路径/堆栈；建议 ERP 侧允许至少 `512` 字符，写入钉钉 Markdown 前转义 `@`、`` ` ``、`[`、`]`、`\`、`*` 防止排版破坏或误触发 `@所有人`。

---

## 3. 场景 B：统一主动告警协议 `event / machine.alert`（`schema_version=1`）

当操作员在打包机**本地手动触发**自动打包遇到阻断故障时，UUL 通过在线受管通道发送统一事件 `event / machine.alert`，通过 `payload.alert_type` 区分场景。

### 3.1 通用通信信封与公共字段

| 层级 | 字段 | 类型 | 必填 | 值 / 说明 |
| --- | --- | --- | --- | --- |
| **信封** | `protocol` / `type` / `topic` / `source` | `string` | 是 | 固定 `"uul.ws/1.0"` / `"event"` / `"machine.alert"` / `"uul"` |
| **信封** | `msg_id` | `string` | 是 | 32 位小写十六进制 UUID4（消息级幂等键） |
| **信封** | `correlation_id` | `string` | 是 | 固定 `""`（明确不关联任何远程 `task_id`） |
| **信封** | `timestamp` | `string` | 是 | ISO-8601 带时区时间戳 |
| **payload** | `schema_version` | `int` | 是 | 固定 `1` |
| **payload** | `alert_type` | `string` | 是 | `"disk_space_low"` / `"disk_probe_error"` / `"svn_conflict"` / `"svn_lock_cleanup_failed"`（未知值请降级展示 `summary` 或忽略，不报错） |
| **payload** | `severity` | `string` | 是 | `"warning"` / `"error"` / `"critical"` |
| **payload** | `trigger` | `string` | 是 | 固定 `"manual"`（远程派单走 `pack.event`，不会发本事件） |
| **payload** | `machine_id` / `hostname` | `string` | 是 | 与握手 `hello.payload` 一致的 32 位 hex 机器 ID 与主机名 |
| **payload** | `run_id` | `string` | 否 | 本地运行 ID（对应打包机 `logs/auto_pack/<run_id>/`） |
| **payload** | `project_name` / `preset_name` / `preset_id` | `string` | 是/是/否 | 工程名（为空请回退 `preset_name`）、预设名、预设 ID |
| **payload** | `pack_mode` | `string` | 是 | `"publish"` 或 `"local"` |
| **payload** | `step` / `step_id` | `string` / `int` | 是 | `"前置检查"`（`0`）或 `"项目同步 / 初始化"`（`3`） |
| **payload** | `summary` | `string` | 是 | 已脱敏简短中文摘要（`<= 240` 字符） |
| **payload** | `dedup_key` | `string` | 否 | 客户端计算的建议去重键：`<machine_id>:<alert_type>:<project_or_preset>:<fingerprint>` |
| **payload** | `occurred_at` | `string` | 是 | 失败发生时间（ISO-8601 带时区） |

### 3.2 四类 `alert_type` 专属字段与报文示例

#### ① `disk_space_low` / ② `disk_probe_error`（步骤 0：前置检查，`severity: "error"`）

- **专属字段**：`min_free_gb`（number）、`disks[]`（仅含失败盘，无盘符如未配置工程目录时为 `[]`）：
  - `drive`（如 `"E:\\"`）、`disk_path`（默认同 `drive`，已脱敏）、`labels`（目录角色数组）、`free_gb` / `total_gb` / `shortage_gb`（`number | null`）、`required_gb`（`number`）、`error`（仅读取失败时有值）。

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
> `disk_probe_error` 示例：`free_gb` / `total_gb` / `shortage_gb` 为 `null`，`error` 为 `"系统找不到指定的路径"`，展示时请优先兼容 `null` 并参考 `summary`。

#### ③ `svn_conflict`（步骤 3：项目同步 / 初始化，默认 `severity: "warning"`）

- **专属字段**：`sync_stage`（`"pre_update_check"` / `"post_update"`）、`conflict_count`（`int >= 1`）、`conflict_files[]`（最多 10 条脱敏相对路径 `{"path": "...", "label": "文本冲突|属性冲突|树冲突"}`）、`conflict_truncated`（`bool`）。

```json
{
  "alert_type": "svn_conflict",
  "severity": "warning",
  "trigger": "manual",
  "step": "项目同步 / 初始化",
  "step_id": 3,
  "sync_stage": "post_update",
  "conflict_count": 3,
  "conflict_files": [
    { "path": "Content/Maps/Main.umap", "label": "文本冲突" },
    { "path": "Config/DefaultGame.ini", "label": "文本冲突" },
    { "path": "Source/Game/Player.cpp", "label": "树冲突" }
  ],
  "conflict_truncated": false,
  "summary": "SVN 更新后产生冲突，已中断：项目 WH_BYBinJiangYuan 共 3 个冲突文件（Content/Maps/Main.umap、Config/DefaultGame.ini、Source/Game/Player.cpp），请人工解决冲突后继续",
  "dedup_key": "d4e5f60718293a4b5c6d7e8f9a0b1c2d:svn_conflict:WH_BYBinJiangYuan:a1b2c3d4e5f6"
}
```

#### ④ `svn_lock_cleanup_failed`（步骤 3：项目同步 / 初始化，`severity: "error"`）

- **专属字段**：`error_codes[]`（如 `["E155009", "E720005"]`，超时等无码场景为 `[]`）、`blocked_files[]`（最多 10 条脱敏相对路径）、`blocked_files_truncated`（`bool`）、`cleanup_attempts`（`1` 或 `2`）、`access_denied`（`bool`）、`readonly_cleared[]`（已去只读相对路径）、`process_cleanup`（`{ attempted, killed_count, failed_count, skipped_count }`）、`original_error_summary`（`string`）。

```json
{
  "alert_type": "svn_lock_cleanup_failed",
  "severity": "error",
  "trigger": "manual",
  "step": "项目同步 / 初始化",
  "step_id": 3,
  "error_codes": ["E155009", "E720005"],
  "blocked_files": ["Content/WH_UI/WBP_TextRoll.uasset"],
  "blocked_files_truncated": false,
  "cleanup_attempts": 2,
  "access_denied": true,
  "readonly_cleared": ["Content/WH_UI/WBP_TextRoll.uasset"],
  "process_cleanup": { "attempted": true, "killed_count": 1, "failed_count": 0, "skipped_count": 2 },
  "original_error_summary": "svn: E155009 / E720005: Content/WH_UI/WBP_TextRoll.uasset 拒绝访问",
  "summary": "SVN 仓库根目录清理失败，已中断：项目 WH_BYBinJiangYuan（E155009、E720005），阻塞文件 Content/WH_UI/WBP_TextRoll.uasset（拒绝访问）；已尝试清理残留进程（终止 1 个）并重试 2 次仍失败，请检查文件占用或权限",
  "dedup_key": "d4e5f60718293a4b5c6d7e8f9a0b1c2d:svn_lock_cleanup_failed:WH_BYBinJiangYuan:9c7e5a3b1d0f"
}
```

### 3.3 ACK、安全校验、防刷屏与双环境路由（四类通用）

1. **无需 ACK & 任务隔离红线**：单向 Fire-and-Forget 事件，不回复 ACK；收到后**严禁**新建、修改、取消或释放任何远程打包任务及任务锁。
2. **安全校验**：仅接受完成受管鉴权与 `hello` 握手的会话；强制校验 `payload.machine_id == 当前会话 hello 绑定的 machine_id`，不一致立即丢弃并记安全审计日志。
3. **双层幂等与防刷屏**：
   - UUL 客户端做内存冷却 **`300 秒`**（按盘符 / 冲突文件指纹 / 错误指纹去重，内容变化立即放行）；
   - 建议 ERP 服务端叠加：`msg_id` 幂等缓存（`10 分钟`）+ `dedup_key` 冷却（`300s～600s`）+ 过期丢弃（`now - occurred_at > 600s`）+ 单机限流（如每分钟最多 3 条）。
4. **断线不补报 & 诊断/取消不打扰**：UUL 离线时一期不做持久化补报；预检诊断与用户取消均不发告警。
5. **双环境路由**：UUL 默认 **`prefer_prod`**（同时在线时仅发 `figgo_erp_prod`，仅 `dev` 在线时发 `figgo_erp_dev`）；如 DEV 与 PROD 推不同群且需双推，请反馈改 `all_connected`。

---

## 4. 群消息播报模板参考

**① 本地手动 — 磁盘空间不足（`disk_space_low`）**
```markdown
⚠️ **打包机磁盘空间不足告警（本地手动打包）**
- **机器**：`BUILD-PC-01`（`d4e5f607...`） | **项目**：WH_BYBinJiangYuan（发布）
- **失败步骤**：0. 前置检查
- **不足磁盘**：
  - `E:\`（工程目录、打包输出目录）：剩余 **113.99 GB** / 要求 **200 GB**（还差 **86.01 GB**）
- **建议处理**：请清理磁盘空间或调整前置检查阈值后重试
- **时间**：2026-12-24 13:13:07（`run_id: 40b3684febc1...`）
```
*(若为 `disk_probe_error`，将「不足磁盘」替换为「异常详情：`summary`」)*

**② 本地手动 — SVN 冲突（`svn_conflict`）**
```markdown
⚠️ **打包机 SVN 冲突告警（本地手动打包）**
- **机器**：`BUILD-PC-01`（`d4e5f607...`） | **项目**：WH_BYBinJiangYuan（发布）
- **中断步骤**：3. 项目同步 / 初始化（SVN 更新后）
- **冲突数量**：**3** 个文件（超 10 条时标注“仅展示前 10 项”）
- **冲突文件**：`Content/Maps/Main.umap`（文本冲突）、`Config/DefaultGame.ini`（文本冲突）、`Source/Game/Player.cpp`（树冲突）
- **建议处理**：请在打包机解决 SVN 冲突后继续打包
- **时间**：2026-12-25 11:32:05
```

**③ 本地手动 — SVN 锁死清理失败（`svn_lock_cleanup_failed`）**
```markdown
🚨 **打包机 SVN 仓库锁死清理失败告警（本地手动打包）**
- **机器**：`BUILD-PC-01`（`d4e5f607...`） | **项目**：WH_BYBinJiangYuan（发布）
- **失败步骤**：3. 项目同步 / 初始化
- **错误码**：`E155009`、`E720005`（拒绝访问）
- **阻塞文件**：`Content/WH_UI/WBP_TextRoll.uasset`（已尝试去除只读属性）
- **自动处理**：已清理残留进程（终止 1 个 / 失败 0 个），并重试根目录 `svn cleanup` 2 次仍失败
- **建议处理**：请检查打包机文件句柄占用（杀毒软件/资源管理器/高权限进程）及权限后手动 Cleanup
- **时间**：2026-12-24 13:16:48
```
*(若 `error_codes` 与 `blocked_files` 均为空如超时场景，降级展示 `summary`)*

**④ 远程派单对照（`pack.event` `failed` / `interrupted` 原样透传）**
```markdown
❌ **远程自动打包失败 / ⏸️ 已暂停**
- **任务 ID**：`a1b2c3d4e5f6...` | **机器**：`BUILD-PC-01` | **步骤**：前置检查 / 项目同步
- **原因**：<原样展示 payload.reason>
```

---

## 5. 统一联调与验收清单

- [ ] **A1（远程真实原因透传）**：DEV 群派单分别触发磁盘不足、SVN 冲突、SVN 根目录清理失败，确认群内原样展示真实原因（含盘符/冲突文件/错误码），无固定文案覆盖且不触发 `machine.alert` 双发。
- [ ] **A2（ACK 放行校验）**：含 `\`、`/`、`E155009`、`E720005`、小数 GB、中文标点的 `pack.event.payload.reason` 均返回 `pack.ack { status: "ok" }`。
- [ ] **A3（普通本地修改自动拉取）**：远程派单时工作副本含普通本地修改（`M`）且无冲突，确认自动 `svn update` 并顺利进入步骤 4+。
- [ ] **B1（手动 4 类主动告警）**：打包机手动打包分别触发 `disk_space_low`（单盘/多盘）、`disk_probe_error`、`svn_conflict`（检查阶段/更新后/超 10 条截断）、`svn_lock_cleanup_failed`（`E720005` / 无阻塞文件超时降级），确认群播报字段齐全无崩溃。
- [ ] **B2（任务锁隔离 & 安全防伪）**：触发 `machine.alert` 不影响 ERP 任务锁；伪造 `payload.machine_id != hello.machine_id` 被丢弃；未知 `alert_type` 优雅降级不崩溃。
- [ ] **B3（冷却防刷屏 & 断线/诊断静默）**：5 分钟内重复触发同指纹告警不刷屏，变更盘符/文件集/错误码立即放行；断线手动触发不报错且重连不补报；预检诊断与主动取消不发告警。
- [ ] **C1（暂停解困闭环）**：远程任务暂停后，在打包机分别测试「继续远程任务」「取消远程任务」「点开始打包并确认切换手动」，核对取消路径按序收到 `pack.event { event: "failed" }` 与 `pack.status { busy: false }`，任务锁释放立即可派下一单。

---

## 6. 待 ERP / 云天明 Bot 团队确认事项

| 编号 | 事项 | UUL 拟定默认 | 请 ERP 侧确认 / 反馈 |
| --- | --- | --- | --- |
| 1 | `pack.event.payload.reason` 校验与展示 | 原样透传，`<= 240` 字符 | 确认不覆盖，且放行 `\`、`/`、错误码、小数 GB、中文标点 |
| 2 | 远程派单 SVN 冲突事件类型 | `interrupted`（保持 `busy=true` 保护现场，取消后发 `failed`） | 确认接受 `interrupted`，还是希望直接发 `failed` 立即释放任务锁 |
| 3 | 统一 `event / machine.alert` 接入 4 类枚举 | 同 topic 区分 `disk_space_low` / `disk_probe_error` / `svn_conflict` / `svn_lock_cleanup_failed` | 确认采用统一监听分发器与群模板 |
| 4 | 双环境同时在线告警路由策略 | `prefer_prod`（避免同群重复） | 确认 DEV 与 PROD 是否共用同一群；如需双推请反馈 `all_connected` |
| 5 | 去重冷却与时效窗口 | 客户端 `300s`，建议服务端 `300s～600s` + 过期 `600s` | 确认最终冷却时间与是否展示抑制次数 |
| 6 | 群消息是否 `@` 负责人 | 默认不带 `@` | 如需 `@` 机器/项目负责人，由 ERP 侧维护映射表 |
| 7 | 脱敏粒度与条数上限 | 磁盘仅盘符+角色；SVN 仅相对路径（`summary` 前 5 条，数组最多 10 条） | 确认是否满足运维快速定位需求 |
