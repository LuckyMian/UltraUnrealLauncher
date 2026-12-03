# 发布端改造需求：发布更新 `latest.json` 后自动刷新多吉云 CDN 缓存

> **用途**：本需求单用于交接给发布端工作区（`uul-plugin/`）独立实施开发与回归测试。  
> **背景**：实测多吉云融合 CDN（`unpak.iyunwu.cn`）在“全部文件 30 天”默认规则下会忽略源站 `Cache-Control: max-age=30`；即使后续在 CDN 控制台为 `.json` 配置了「遵循源站 / 30 秒」规则，发布端在写入 `channels/<channel>/latest.json` 后主动调用一次多吉云 CDN URL 刷新 API，仍能保证新版本秒级可见、避免 30 秒缓存窗口或人工漏配控制台规则导致客户端迟迟看不到更新。

---

## 1. 范围与红线

### 允许修改范围
仅限发布端插件与测试/文档目录：
- `uul-plugin/plugins/oss_publisher/core/dogecloud_store.py`
- `uul-plugin/plugins/oss_publisher/core/publisher.py`
- `uul-plugin/plugins/oss_publisher/worker.py`
- `uul-plugin/plugins/oss_publisher/cli.py`
- `uul-plugin/plugins/oss_publisher/page.py`
- `uul-plugin/tests/test_dogecloud_store.py`
- `uul-plugin/tests/test_publisher_and_storage.py`
- `uul-plugin/tests/test_uul_plugin_ui.py`
- `uul-plugin/README.md`（若在主仓同步，按规则同步 `docs/SIMPLE-GUIDE.md`）

### 严禁触碰（红线）
- **不改客户端与门禁**：严禁改动 `cmd/`、`internal/`、Go 更新器/启动器/门禁代码（客户端暂不做 URL 兜底）。
- **不改共享契约**：严禁修改 `docs/02-DATA-CONTRACTS.md`、`testdata/contracts/`、`uul-plugin/plugins/oss_publisher/core/contract.py` 中的 `manifest.json` / `latest.json` 结构。
- **不改 UUL 主程序**：严禁修改 UUL 外壳 `main.py` 与 `launcher/`。
- **凭证安全红线**：严禁将真实 `DOGECLOUD_ACCESS_KEY` / `DOGECLOUD_SECRET_KEY` 写入代码、预设文件或明文日志；所有报错与事件必须继续经 `DogeCloudStore._secrets` 和 `worker.py` 的 `redact` 脱敏。
- **向后兼容**：`aliyun_oss`、`FSStore`、`MemStore` 及未填写 `cdn_base_url` 的场景必须保持 100% 兼容，不得报错。

---

## 2. 多吉云 CDN 刷新接口规范

多吉云与现有临时凭证接口 `/auth/tmp_token.json` 使用**完全一致的 HMAC-SHA1 鉴权算法**，可直接复用 `DogeCloudStore` 的 `access_key`、`secret_key`、`api_base`、`connect_timeout` 和 `_ssl_context_for_url()`。

- **接口路径**：`/cdn/refresh/add.json`（完整地址：`self.config.api_base.rstrip('/') + '/cdn/refresh/add.json'`，便于离线单测指向本地回环 HTTP 服务）
- **HTTP 方法**：`POST`
- **Content-Type**：`application/x-www-form-urlencoded`
- **请求体**：
  ```python
  body = urllib.parse.urlencode({
      'rtype': 'url',
      'urls': json.dumps(urls, ensure_ascii=False, separators=(',', ':')),
  }).encode('utf-8')
  ```
  - `rtype` 固定为 `'url'`（精准刷新 `latest.json`，**不要用 `path` 目录刷新**，避免把已缓存的 `objects/` 或其他渠道一并清掉）。
  - `urls` **必须是 JSON 序列化后的字符串**（如 `'["http://unpak.iyunwu.cn/WH_CTJinShaJing/channels/stable/latest.json"]'`），每条 URL 均须带 `http://` 或 `https://` 协议头。
- **鉴权头**：
  ```python
  signature = hmac.new(
      self.config.secret_key.encode('utf-8'),
      api_path.encode('utf-8') + b'\n' + body,
      hashlib.sha1,
  ).hexdigest()
  # Authorization: TOKEN <access_key>:<signature>
  ```
- **响应校验**：
  - 响应体限制读取上限 `1 MiB`（与 `_fetch_token` 一致）。
  - 仅当 `HTTP status == 200` 且 JSON 根对象 `code == 200` 时判定为成功；提取 `data.get('task_id')`（容错：若 `data` 缺失或不含 `task_id` 也不报错）。
  - 失败时构造带 `status_code`（若 `status == 200` 且 `code` 为 int，则附带 `api_code`）与脱敏消息的 `OSError`，方便 `retry_call` 区分 4xx（不重试）与 5xx/网络抖动（重试）。

---

## 3. 逐模块修改要求

### 3.1 `core/dogecloud_store.py`
1. 建议将多吉云管理 API 的公共请求与鉴权逻辑抽成内部辅助方法（例如 `_api_request(api_path, body, content_type)`），供 `_fetch_token()` 与 CDN 刷新共用，避免重复写签名、SSL、1 MiB 限读和脱敏逻辑。
2. 在 `DogeCloudStore` 上新增方法：
   ```python
   def refresh_cdn_urls(self, urls: list[str]) -> dict:
   ```
   - 校验 `urls` 非空且均为 `http://` / `https://` 合法 URL（不含换行、`?`、`#` 等非法字符），去重保序。
   - 调用 `POST /cdn/refresh/add.json`（`rtype='url'`）。
   - 返回结构如 `{'task_id': data.get('task_id'), 'urls': list(urls)}`。
   - 所有异常经过 `_call(...)` 脱敏，确保 `access_key` / `secret_key` / STS token 绝不出现在异常信息中。

### 3.2 `core/publisher.py`
1. `PublishConfig` 新增字段：
   - `cdn_base_url: str = ''`（可填单个基础地址如 `http://unpak.iyunwu.cn`，也支持逗号/分号分隔的多个地址，如 `http://unpak.iyunwu.cn,https://unpak.iyunwu.cn`，便于同时刷新 HTTP 与 HTTPS 缓存）。
2. `PublishResult` 新增可观测字段（**必须提供默认值**，避免破坏既有位置参数调用与单测）：
   - `cdn_refresh_status: str = 'skipped'`（枚举：`'skipped'` | `'ok'` | `'failed'`）
   - `cdn_refresh_urls: list[str] = field(default_factory=list)`
   - `cdn_refresh_task_id: str | int | None = None`
   - `cdn_refresh_error: str = ''`
3. 辅助函数解析 `cdn_base_url`：
   - 按 `,` / `;` / 空白拆分、去首尾空格、去末尾 `/`、去重保序；
   - 若配置了非空 `cdn_base_url`，逐项校验必须为 `http://` 或 `https://` 且包含合法 `netloc`、不含 `?`/`#`、不含 `\r`/`\n`（非法时在**上传开始前**就抛 `ValueError` 拦截，不要等传完几个 GB 再报错）。
4. **触发时机与失败降级策略（核心要求）**：
   - 在 `publish_release()` 第 3 步 `store.put_bytes(actual(latest_key), ...)` **成功之后**执行；
   - 以下任一条件满足时保持 `cdn_refresh_status = 'skipped'`：
     - `config.dry_run` 为 `True`；
     - `config.skip_latest` 为 `True`；
     - `cdn_base_urls` 为空（若 `hasattr(store, 'refresh_cdn_urls')` 且为空，发一条 `INFO` 日志提示“未配置 CDN 下载地址，已跳过 CDN 缓存刷新”）；
     - `store` 未实现 `refresh_cdn_urls`（例如 `OSSStore` / `FSStore` / `MemStore`）。
   - 满足触发条件时：
     - 拼接目标 URL：`f'{base}/{actual(latest_key)}'`；
     - 发送 phase 事件：`event('phase', phase='cdn_refresh', message='正在刷新 CDN 渠道入口缓存')`；
     - 通过 `retry_call(lambda: store.refresh_cdn_urls(refresh_urls), config, cancel_event, on_event=on_event)` 执行；
     - **成功**：置 `result.cdn_refresh_status = 'ok'`、`result.cdn_refresh_urls = refresh_urls`、`result.cdn_refresh_task_id = resp.get('task_id')`，输出 `INFO` 日志（含 URL 与 `task_id`）。
     - **失败（除 `CancelledError` 外）**：**绝对不能让已完成的发布整体失败！**（因为对象、`manifest.json` 和 `latest.json` 均已写入源站）。捕获异常后置 `result.cdn_refresh_status = 'failed'`、`result.cdn_refresh_urls = refresh_urls`、`result.cdn_refresh_error = str(exc)`，并输出清晰的 `WARNING` 日志提示“源站发布已完成，但 CDN 缓存自动刷新失败，请前往多吉云控制台手动刷新 `latest.json`”。

### 3.3 `worker.py`、`cli.py`、`page.py`
1. **`page.py`**：
   - 界面和 `config_store.py` **已经存在 `cdn_base_url` 输入框与持久化字段**（`page.py:448`、`config_store.py:14`），但当前 `page.py:748` 的 `params()` 漏传了它！
   - 将 `'cdn_base_url'` 加入 `page.py:748` 传给 worker 的字段列表。
   - 在 `_storage_mode()` 中，选择多吉云时给 `cdn_base_url` 补充友好占位提示，例如：`如 http://unpak.iyunwu.cn（填写后发布自动刷新 latest.json 缓存）`。
   - 在发布完成事件提示（`_event` / `_completed`）中，若 `cdn_refresh_status == 'failed'`，在 `notice` 上温和提示“发布已完成，但 CDN 缓存刷新失败，请查看日志或手动刷新”。
2. **`worker.py`**：
   - `_normal_params()` 补充默认值兜底：`values.setdefault('cdn_base_url', os.environ.get('DOGECLOUD_CDN_BASE_URL') or os.environ.get('OSS_CDN_BASE_URL', ''))`，并校验若存在则为 `str`。
   - `publish` 与 `pack_and_publish` 分支因通过 `fields(PublishConfig)` 自动过滤参数，只要 `PublishConfig` 增加了 `cdn_base_url` 即可自动透传。
3. **`cli.py`**：
   - 在 `publish` 和 `pack-and-publish` 子命令中新增 `--cdn-base-url` 参数（`default=argparse.SUPPRESS`，与 `--prefix` 保持一致，避免覆盖环境变量）。

---

## 4. 离线单元测试与验收清单

必须全部离线可跑通（不依赖真实公网或多吉云账号），使用项目 `.conda\python.exe` 运行：

1. **`test_dogecloud_store.py`**：
   - 本地回环 HTTP Server 拦截 `POST /cdn/refresh/add.json`：
     - 校验 `Authorization: TOKEN <ak>:<hmac-sha1>` 签名完全正确；
     - 校验表单参数 `rtype=url`、`urls` 为合法 JSON 字符串数组；
     - 校验返回 `code=200` 时正确提取 `task_id`；
     - 校验返回 `code!=200` / HTTP 403 / HTTP 500 / 超 1 MiB 响应体时报错且**错误消息中所有 AK/SK 均被脱敏为 `[REDACTED]`**。
2. **`test_publisher_and_storage.py`**：
   - 正常发布（带 `prefix` / 不带 `prefix`、单域名 / 多域名逗号分隔）：确认在 `latest.json` 写入**之后**调用刷新，URL 拼接正确，`cdn_refresh_status == 'ok'`。
   - 边界跳过：`dry_run=True`、`skip_latest=True`、`cdn_base_url=''`、非多吉云 `MemStore`/`FSStore` 时均不触发刷新，`cdn_refresh_status == 'skipped'`。
   - 参数前置校验：非法 `cdn_base_url`（如缺少协议头或含 `?`）在上传前即失败。
   - 降级验证：注入 CDN 刷新接口 500/403 失败时，源站 `manifest.json` 与 `latest.json` 正常发布，`publish_release` 正常返回且 `latest_updated=True`、`cdn_refresh_status='failed'`，并发出 `WARNING` 日志。
   - `worker.py` / `cli.py` 集成：`publish` 与 `pack-and-publish` 正确透传 `--cdn-base-url` 与环境变量 `DOGECLOUD_CDN_BASE_URL`。
3. **`test_uul_plugin_ui.py`**：
   - 验证 `page.params()` 包含 `cdn_base_url` 字段并随预设保存/加载。
4. **全量回归命令**：
   ```powershell
   .conda\python.exe -m unittest discover -s uul-plugin/tests -v
   ```
   要求全部通过、退出码为 `0`。

---

## 5. 联调验证（与 CDN 控制台配置配合）

上线后使用真实多吉云环境做一次增量发布验证：
1. 在 UUL 插件「存储与凭证」填写 `CDN 下载地址` 为 `http://unpak.iyunwu.cn`（如有 HTTPS 则填 `http://unpak.iyunwu.cn,https://unpak.iyunwu.cn`）。
2. 发布一个新补丁版本，查看 Worker 日志确认出现 `phase: cdn_refresh` 及返回有效 `task_id`。
3. 立即在客户端启动器点击「检查更新」，确认无需等待即可拉到新版本号。
