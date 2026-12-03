# 开发计划：发布端更新 `latest.json` 后自动刷新多吉云 CDN 缓存

> **需求来源**：[docs/bug/PUBLISHER_DOGECLOUD_CDN_REFRESH_SPEC.md](bug/PUBLISHER_DOGECLOUD_CDN_REFRESH_SPEC.md)  
> **工作分支**：`feat/oss-dogecloud-cdn-refresh`  
> **执行方式**：主控 Agent 规划与审核 + 本机 Codex CLI (`workspace-write`) 编码与离线单测。

---

## 1. 背景与目标

实测多吉云融合 CDN 在默认缓存规则下会忽略源站 `Cache-Control: max-age=30`。为保证新版本发布写入 `channels/<channel>/latest.json` 后客户端能秒级感知更新，在发布端 `plugins/oss_publisher/` 中增加多吉云 CDN URL 精准刷新能力：

1. 在写入 `latest.json` 成功后自动调用多吉云 `/cdn/refresh/add.json`（`rtype=url`），精准刷新对应渠道的 `latest.json` URL。
2. 刷新失败时仅降级告警（绝不让已完成的源站发布整体失败），并在界面 `notice` 与日志中给出明确提示。
3. 100% 保持对 `aliyun_oss`、`FSStore`、`MemStore` 及未填写 `cdn_base_url` 场景的向后兼容。

---

## 2. 跨插件耦合检查与红线

- **跨插件耦合检查**：本次改动完全局限于 `plugins/oss_publisher/` 内部与 `tests/` 单元测试，无任何跨插件 `import`、服务注册表或菜单扩展点变更。
- **严禁触碰**：`main.py`、`launcher/`、`plugins/oss_publisher/core/contract.py`（不改 `manifest.json` / `latest.json` 契约）。
- **凭证安全红线**：严禁硬编码真实密钥，所有报错与事件经 `DogeCloudStore._secrets` 和 `worker.py` 的 `redact` 脱敏。

---

## 3. 本仓库文件改动范围

| 模块 | 文件路径 | 改造内容 |
| :--- | :--- | :--- |
| 多吉云存储适配器 | `plugins/oss_publisher/core/dogecloud_store.py` | 抽取公共管理 API 请求与鉴权辅助方法 `_api_request`；新增 `refresh_cdn_urls(urls: list[str]) -> dict`，使用 `POST /cdn/refresh/add.json`（`rtype=url`）并严格脱敏 |
| 发布核心流程 | `plugins/oss_publisher/core/publisher.py` | `PublishConfig` 新增 `cdn_base_url: str = ''`；`PublishResult` 新增 `cdn_refresh_status` / `cdn_refresh_urls` / `cdn_refresh_task_id` / `cdn_refresh_error`（带默认值）；上传前校验并解析多域名 `cdn_base_url`；`latest.json` 写入后触发刷新并实现失败降级 |
| 后台 Worker | `plugins/oss_publisher/worker.py` | `_normal_params()` 兜底 `DOGECLOUD_CDN_BASE_URL` / `OSS_CDN_BASE_URL` 环境变量并校验字符串类型 |
| 无 GUI CLI | `plugins/oss_publisher/cli.py` | `publish` 与 `pack-and-publish` 子命令新增 `--cdn-base-url`（`default=argparse.SUPPRESS`） |
| 插件 UI | `plugins/oss_publisher/page.py` | `params()` 补传 `cdn_base_url`；`_storage_mode()` 为多吉云补充占位提示；`_event()` / `_completed()` 在 `publish` / `pack_and_publish` 出现 `cdn_refresh_status == 'failed'` 时于 `notice` 温和提示且不被覆盖 |
| 离线单元测试 | `tests/test_oss_dogecloud_cdn_refresh.py` | 本地回环 HTTP Server 覆盖 HMAC-SHA1 签名、表单参数、成功/失败/超限与脱敏、发布触发时机、边界跳过、前置校验、失败降级、CLI/Worker 透传及 UI `params()` 与预设持久化 |

---

## 4. 验收标准

1. 使用 `.conda\python.exe -m unittest discover -s tests -p "test_oss_dogecloud_cdn_refresh.py" -v` 定向通过。
2. 使用 `.conda\python.exe -m unittest discover -s tests -v` 全量回归通过（退出码 `0`）。
3. `git diff --check` 无格式/空白问题，且 diff 中无任何密钥泄露或越界改动。
4. 真实多吉云联调标注为待上线实测项（不把离线回环测试表述为真实公网验收）。
