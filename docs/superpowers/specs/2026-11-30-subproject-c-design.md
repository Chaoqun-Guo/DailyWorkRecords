# V2.1 子项目 C 设计规格：外部采集（API Token / Webhook）与多渠道消息推送

**版本:** V2.1-C  
**日期:** 2026-11-30  
**前置文档:** `docs/个人工作记录与知识管理系统需求文档.md` (V2.0)  
**架构约束:** 严格遵守 PRD 附录 B（Markdown 文件为唯一正文数据源；SQLite 仅存元数据、可重建索引及系统配置/Token/推送配置；核心采集写入遵循原子落盘；不新增重型第三方依赖，完全兼容 `requirements.txt` 与 Python 3.11+ 标准库）。

---

## 1. 目标与边界

本子项目打通系统的「外部数据快速输入」与「工作动态主动触达」闭环：

1. **外部采集（API Token & Webhook 收件箱）**：在页面上创建/查看/吊销最小权限（`ingest:write`）API Token；外部工具（浏览器剪藏、iOS 快捷指令、脚本/CI）携带 Token 向 `POST /api/v1/ingest/inbox` 发送文本、Markdown 或链接，直接落盘为标准工作记录 Markdown 并进入 Inbox（或指定项目）。
2. **多渠道消息推送（飞书 / 钉钉 / 自定义 Webhook / SMTP 邮件）**：在「系统配置」页维护多个通知渠道（凭据加密落库并在接口中脱敏），支持单渠道连通性测试与一键手动触发推送。
3. **应用内定时调度**：在 FastAPI `lifespan` 启动轻量异步后台调度循环，按 `TZ` 时区比对用户配置的每日推送时间，自动完成「每日工作汇总」与「今日/逾期任务提醒」推送，基于 `app_config` 幂等去重避免容器重启重复发送。

---

## 2. 数据库与安全基础设施

### 2.1 SQLite 新增表结构 (`backend/app/database.py` & `backup_service.py`)
在 `SCHEMA_SQL` 末尾新增 3 张持久化表，并在 `BackupService.rebuild_index()` 的清表列表中**予以保留**（与 `app_config`、`sync_status` 同等对待，16 步索引重建不丢失 Token、推送渠道与推送记录）：

1. **`api_tokens`**：
   - `id TEXT PRIMARY KEY`
   - `name TEXT NOT NULL`
   - `token_prefix TEXT NOT NULL`（如 `wl_9f8e7d6c`）
   - `token_hash TEXT NOT NULL UNIQUE`（SHA-256 十六进制摘要）
   - `scope TEXT NOT NULL DEFAULT 'ingest:write'`
   - `expires_at TEXT`（可空，ISO 8601）
   - `last_used_at TEXT`
   - `revoked_at TEXT`
   - `created_at TEXT NOT NULL`
2. **`notification_channels`**：
   - `id TEXT PRIMARY KEY`
   - `name TEXT NOT NULL`
   - `channel_type TEXT NOT NULL CHECK (channel_type IN ('feishu', 'dingtalk', 'webhook', 'email'))`
   - `config_json TEXT NOT NULL`（JSON 序列化；其中的 `secret`、`smtp_pass` 字段均使用加密密文存储）
   - `is_enabled INTEGER NOT NULL DEFAULT 1`
   - `created_at TEXT NOT NULL`
   - `updated_at TEXT NOT NULL`
3. **`notification_logs`**：
   - `id TEXT PRIMARY KEY`
   - `channel_id TEXT`
   - `channel_name TEXT NOT NULL`
   - `event_type TEXT NOT NULL CHECK (event_type IN ('daily_summary', 'overdue_reminder', 'test'))`
   - `status TEXT NOT NULL CHECK (status IN ('success', 'failed'))`
   - `summary TEXT DEFAULT ''`
   - `error_message TEXT DEFAULT ''`（已脱敏，不含任何 URL 签名秘钥、Token 或密码）
   - `created_at TEXT NOT NULL`

### 2.2 加密与哈希工具 (`backend/app/utils/security_utils.py`)
- **Token 摘要 (`hash_api_token`)**：对完整 `wl_...` Token 计算 `SHA-256` 摘要存入 `token_hash`，校验时比对摘要并验证 `revoked_at IS NULL` 与 `expires_at`（若非空则需 `now_utc < expires_dt`）。
- **渠道凭据轻量对称加密 (`encrypt_secret` / `decrypt_secret`)**：
  - 使用 Python 标准库实现（零外部包依赖）：由 `WORKLOG_SECRET_KEY` 派生加密子密钥与 MAC 子密钥，生成 16 字节随机 `nonce`，通过 `HMAC-SHA256(enc_key, nonce + counter)` 流加密明文后附带 `HMAC-SHA256(mac_key, nonce + ciphertext)` 校验码，输出 `enc_v1$<urlsafe_b64>`。
  - 解密时先以 `hmac.compare_digest` 校验 MAC 再解密；未带 `enc_v1$` 前缀的空值直接返回 `""`。

---

## 3. API 契约

### 3.1 API Token 管理 (`/api/v1/tokens`，需管理员 JWT `require_auth`)
- **`GET /api/v1/tokens`**：返回所有 Token 元数据列表（按 `created_at DESC`，绝不返回 `token_hash` 或明文），附带 `is_active` 计算字段（未撤销且未过期）。
- **`POST /api/v1/tokens`**（`status_code=201`）：
  - 入参 `{ name: str (1..64), expires_days: int | None (1..3650) }`。
  - 生成 `"wl_" + secrets.token_urlsafe(24)`，返回 `{ id, name, token_prefix, scope, expires_at, created_at, token }`（`token` 仅此创建响应返回一次）。
- **`DELETE /api/v1/tokens/{token_id}`**：
  - 若不存在返回 `404 E-2001`；标记 `revoked_at = now_iso` 并返回更新后的状态。

### 3.2 外部采集收件箱 (`/api/v1/ingest`)
- **独立鉴权依赖 (`require_ingest_auth` in `backend/app/auth.py`)**：
  - 提取请求头 `X-Worklog-Token` 或 `Authorization: Bearer <token>`：
    - 若 Token 以 `wl_` 开头：查 `api_tokens` 校验 `token_hash`、未吊销、未过期、`scope == 'ingest:write'`，验证通过后刷新 `last_used_at`；失败抛出 `401 E-1002`（Token 无效/已吊销/已过期）。
    - 若不以 `wl_` 开头：回退走标准管理员 JWT 校验（便于内网统一调试）。
  - 同时，现有 `require_auth` 继续仅接受管理员 JWT，确保 `wl_` Token **绝对无法** 访问 `/records`、`/settings`、`/backup` 等管理接口。
- **`POST /api/v1/ingest/inbox`**（`status_code=201`）：
  - 入参 (`IngestInboxRequest`)：
    - `title: str = ""`
    - `content: str = ""`
    - `text: str = ""` / `body: str = ""`（常见 Webhook 兼容别名：当 `content` 为空时自动取 `text` 或 `body`）
    - `type: RecordType = "inbox"`（支持 `note/log/snippet/meeting/idea/inbox`）
    - `tags: list[str] = []`
    - `source_url: str = ""`（非空且以 `http://` 或 `https://` 开头时自动追加至正文末尾 `[来源链接](url)`，避免冗余字段丢失）
    - `project_id: str | None = None`
    - `record_date: str | None = None`（默认当日）
  - 校验：归一化正文与标题均为空时返回 `400 E-3001`；若指定 `project_id` 不存在按 `RecordService` 语义抛出 `404`。
  - 落盘：调用 `RecordService.create_record(...)`，固定 `source="inbox"`，未指定 `project_id` 且无显式非空 `title` 时 `status="inbox"`（否则 `status="active"`），返回统一 `ok_response`（含 `id`、`file_path`、`record_date`、`status`、`tags`）。

### 3.3 多渠道推送与调度 (`/api/v1/notifications`，需管理员 JWT `require_auth`)
- **渠道类型与配置字段**：
  - `feishu`：`{ webhook_url, secret? }`（敏感字段：`secret`）
  - `dingtalk`：`{ webhook_url, secret? }`（敏感字段：`secret`）
  - `webhook`：`{ webhook_url, secret? }`（敏感字段：`secret`；发送标准 JSON 载荷并可选附带 `X-Worklog-Signature: sha256=...`）
  - `email`：`{ smtp_host, smtp_port (1..65535), smtp_user, smtp_pass, use_ssl (bool), from_email?, to_email }`（敏感字段：`smtp_pass`）
  - **更新与脱敏规则**：接口返回所有渠道配置时，敏感字段统一替换为 `secret_masked: "●●●●●"` / `smtp_pass_masked: "●●●●●"`（不返回明文或密文）；`PUT` 更新渠道时若敏感字段为空或 `"●●●●●"`，则保留原库中已保存密文；若显式传入新非空值则重新加密覆盖。
- **路由清单**：
  - `GET /api/v1/notifications/channels`：列出全部渠道（脱敏）。
  - `POST /api/v1/notifications/channels`（`status_code=201`）：新增渠道并校验对应类型必填字段（如 Webhook URL 仅允许 `http://` / `https://`，Email 需填 `smtp_host` / `to_email` 等）。
  - `PUT /api/v1/notifications/channels/{channel_id}`：修改渠道名称、启停状态或配置。
  - `DELETE /api/v1/notifications/channels/{channel_id}`：删除渠道（404 `E-2001`）。
  - `POST /api/v1/notifications/channels/{channel_id}/test`：向该渠道发送一条测试消息（包含系统当前时间与通道名称）并写入 `notification_logs`，返回 `{ ok, status, message }`。
  - `GET /api/v1/notifications/schedule` & `PUT /api/v1/notifications/schedule`：
    - 配置字段（存 `app_config`）：
      - `daily_summary_enabled: bool`（默认 `False`）
      - `daily_summary_time: str`（`^([01]\d|2[0-3]):[0-5]\d$`，默认 `"21:00"`）
      - `overdue_reminder_enabled: bool`（默认 `False`）
      - `overdue_reminder_time: str`（`^([01]\d|2[0-3]):[0-5]\d$`，默认 `"09:30"`）
      - `last_daily_push_date: str` / `last_overdue_push_date: str`（只读返回，便于前端了解最近自动执行日期）
  - `POST /api/v1/notifications/trigger`：入参 `{ event_type: Literal["daily_summary", "overdue_reminder"] }`，立即构建实时摘要并向所有 `is_enabled = 1` 的渠道分发，记录每条发送结果至 `notification_logs`，返回 `{ event_type, total_channels, sent_count, failed_count, results }`。
  - `GET /api/v1/notifications/logs`：分页/限制条数（`limit` 1..200，默认 50）返回近期推送历史。

### 3.4 推送消息构建与后台调度 (`NotificationService` & `main.py` lifespan)
- **每日工作汇总 (`daily_summary`)**：读取今日（`today_str(settings.tz)`）新增工作记录数、完成任务数/列表、进行中任务数及今日解决问题数，生成简洁 Markdown/文本摘要。
- **逾期与今日待办提醒 (`overdue_reminder`)**：读取 `due_date < today` 的逾期未完成任务（附逾期天数）与 `due_date == today` 的今日到期任务，按优先级 `P0→P3` 排序展示；若今日和逾期均为空，仍可按手动触发提示「今日无待办与逾期任务」（后台自动调度时若无逾期且无今日到期任务则跳过推送或按需提示？**明确规则：自动定时仅在存在至少 1 条今日到期或逾期未完成任务时推送，避免无意义打扰；手动 `trigger` 则总是推送当前状态便于用户验收**）。
- **飞书签名**：`timestamp = str(int(time.time()))`，`string_to_sign = f"{timestamp}\n{secret}"`，`hmac_code = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()`（注：飞书官方自定义机器人签名规范为 `key = f"{timestamp}\n{secret}"`, `msg = b""` 执行 `hmac.new(key, b"", hashlib.sha256).digest()` 后 Base64！），JSON 请求体携带 `timestamp` 与 `sign`。
- **钉钉签名**：`timestamp = str(int(time.time() * 1000))`，`string_to_sign = f"{timestamp}\n{secret}"`，`sign = urllib.parse.quote_plus(base64.b64encode(hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()))`，附加到 URL query `timestamp=...&sign=...`。
- **SMTP 邮件**：使用 `smtplib.SMTP_SSL`（`use_ssl=True`）或 `smtplib.SMTP` + `starttls()`（`use_ssl=False`），超时 15s，执行 `asyncio.to_thread` 或同步封装（路由本身为同步 FastAPI 线程，调度器通过 `asyncio.to_thread` 调用，不阻塞事件循环）。
- **后台调度协程**：在 `main.py` `lifespan` 启动异步 `notification_scheduler_loop`，每 30 秒检查当前时区时间 `HH:MM` 与当日日期 `YYYY-MM-DD`，匹配规则且 `last_*_push_date != today` 时先原子更新或执行推送并记录日期（可通过环境变量或测试禁用/可控调用 `run_pending_schedules()` 供单元测试直接驱动）。

---

## 4. 前端集成 (`frontend/js/pages/settings.js` & `components.css`)

在 **「系统配置与数据安全」** 页签下方（或分区卡片）增加两个全新管理区域：

1. **📥 外部采集（API Token & Webhook 收件箱）**：
   - 「+ 新建采集 Token」按钮 -> 弹窗填写名称与可选有效天数 -> 创建后弹出「请立即保存 Token」提示框，展示完整 `wl_...` 令牌（仅此一次）、一键复制按钮，以及可直接复制的 `curl -X POST .../api/v1/ingest/inbox` 示例命令。
   - 展示现有 Token 列表（名称、前缀、作用域、最近使用、状态徽章），提供「吊销」二次确认按钮。
2. **📣 消息推送与定时提醒**：
   - **定时提醒规则卡片**：勾选「每日工作汇总推送」+ 时间选择器（`HH:MM`）、勾选「今日与逾期任务提醒」+ 时间选择器（`HH:MM`），提供「保存推送规则」「立即推送每日汇总」「立即推送逾期提醒」「查看推送日志」按钮。
   - **推送渠道列表与编辑器**：支持「+ 添加推送渠道」，弹窗根据选择类型（`飞书机器人` / `钉钉机器人` / `自定义 Webhook` / `SMTP 邮件`）动态切换表单字段，密码/秘钥留空保留原配置；每条渠道支持启用开关、编辑、「测试发送」与删除。

---

## 5. 测试与验证策略

1. **后端自动化测试 (`tests/test_subproject_c.py`)**：
   - **加密与 Token 校验单元测试**：`encrypt_secret` / `decrypt_secret` 往返、篡改密文检验失败、`hash_api_token`、Token 过期/吊销拦截。
   - **外部采集与权限隔离测试**：创建 `wl_` Token -> `POST /api/v1/ingest/inbox`（含 `text`/`body` 别名、`source_url`、正文 `#标签`、项目关联、空载荷 400）写入真实 Markdown 文件；验证 `wl_` Token 访问 `/api/v1/records` 或 `/api/v1/settings` 等管理接口被拒绝 (`401`)；吊销 Token 后立即返回 `401 E-1002`。
   - **多渠道推送与重建留存测试**：CRUD 渠道 + 掩码脱敏验证（更新时留空秘钥不丢失原密码）；模拟 `httpx.post` / `smtplib` 验证飞书签名、钉钉加签 URL、Webhook 签名与邮件发送；验证 `test`、`trigger(daily_summary / overdue_reminder)` 与调度器 `run_pending_schedules()` 当天只触发一次的幂等性；验证执行 `POST /api/v1/backup/rebuild-index` 后 `api_tokens`、`notification_channels` 与 `notification_logs` 均完整保留。
2. **全量回归与实时 Docker 验证**：
   - 运行 `node --check` 与全量 `pytest tests/ -v`。
   - 重建并部署 `worklog-backend` 容器至 `http://localhost:8080`，实测创建 Token -> `POST /api/v1/ingest/inbox` -> 触发同步 & 验证文件生成 -> 吊销清理 + 配置本地 Webhook 接收端测试推送闭环。
