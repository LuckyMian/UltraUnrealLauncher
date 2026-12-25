# 自动化 SDK（`remote_sdk`）

- **插件 ID**：`remote.sdk`
- **当前版本**：`1.3`
- **最近更新**：`2026-12-25`

## 使用

只连接可信的 ERP DEV 或正式服务。受管任务直接提供 SVN 地址和发布模式，客户端不再逐仓库授权。ERP 必须限制可编译、执行构建脚本和发布的仓库。建议使用 HTTPS 和独立干净的工作副本。

在 OSS 发布管理中准备唯一匹配的预设，或设置参考预设的工程父目录和本地存储。新工程使用临时参考配置，不写回原预设。测试包只写本地，正式包还需配置多吉云。暂停后在自动打包页处理并继续或取消。

机器身份与任务库按安装路径保存在 `%LOCALAPPDATA%/UltraUnrealLauncher/remote_sdk/`，不得跨机复制。相同安装仅一个实例接单。通信服务缺失时不接单。

## 更新日志

### v1.3（2026-12-25）
- `PackCommand` 优先绑定 `auto_pack.executor.finished_detail`（兼容回退 `finished`），纯标准库二次脱敏后原样透传远程派单 `failed` / `interrupted` 真实中文原因（`<= 240` 字符）。
- 新增 `alerts.py`（`MachineAlertReporter`），接入本地手动打包统一主动告警事件 `event / machine.alert`（支持 `disk_space_low`、`disk_probe_error`、`svn_conflict`、`svn_lock_cleanup_failed`），默认 `prefer_prod` 受管通道选路、`300s` 指纹冷却防刷屏、无需 ACK、断线或 `SendResult.accepted=False` 静默降级且不写冷却。

### v1.2（2026-12-12）
- 对接 ERP v1.2.11.3。按受管通道校验来源、去重、确认和补报，旧任务自动归 DEV。两端共享机器身份、执行器和忙碌状态，发布模式独立于环境。
- 跳过自动 Cook 时只报告一次 `cook_skipped`，不发送开始、完成事件。

### v1.1（2026-12-12）
- 移除本机 SVN 地址配置和白名单校验，保留受管会话及地址格式检查。

### v1.0（2026-12-12）
- 通过 `remote.transport` 与 `auto_pack.executor` 接入 `pack.v1`，支持仓库授权、任务去重、串行确认、断线补报与重启失败恢复。
