# V2.1 Sub-project C (External Ingest API Tokens & Multi-Channel Push) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement scoped revocable `wl_` API tokens (`/api/v1/tokens`), external inbox capture (`POST /api/v1/ingest/inbox`), encrypted-credential Feishu/DingTalk/Webhook/SMTP email notification channels & daily/overdue scheduler (`/api/v1/notifications/*`), and full UI management inside `settings.js`.

**Architecture:** Persist `api_tokens`, `notification_channels`, and `notification_logs` in SQLite alongside `app_config` (preserved across 16-step `rebuild_index`), encrypt channel secrets using Python stdlib HMAC-SHA256 stream + MAC (`enc_v1$...`), isolate `wl_` tokens via `require_ingest_auth` while keeping `require_auth` strictly JWT-only, and run an idempotent `lifespan` scheduler checking `TZ`-local `HH:MM` every 30s.

**Tech Stack:** Python 3.11+, FastAPI, Pydantic v2, SQLite, httpx, stdlib (`hashlib`, `hmac`, `smtplib`, `email`, `asyncio`), pytest, Vanilla ES6+, CSS3.

**Spec:** `docs/superpowers/specs/2026-11-30-subproject-c-design.md`

## Global Constraints

1. 外部采集 `wl_` Token 仅可用于 `POST /api/v1/ingest/inbox`（`ingest:write`），绝不可通过管理鉴权 `require_auth`。
2. 渠道秘钥与 SMTP 密码必须加密落库、接口返回仅显示掩码 `●●●●●`，日志严禁泄露明文 Token、秘钥或密码。
3. 外部采集写入真实 Markdown 文件（`RecordService.create_record`），`source="inbox"`；16 步 SQLite 重建不得清除 `api_tokens`、`notification_channels` 与 `notification_logs`。
4. 零外部重型依赖（仅用现有 `requirements.txt` 与 Python 标准库），前后端保持零构建原生静态栈。
5. 严格执行 TDD：每个后端任务先写失败测试并运行确认 RED，再写最小实现至 GREEN。

---

## File Structure Map

- `backend/app/utils/security_utils.py`: Add `hash_api_token`, `encrypt_secret`, `decrypt_secret`.
- `backend/app/database.py`: Add `api_tokens`, `notification_channels`, `notification_logs` tables & indexes to `SCHEMA_SQL`.
- `backend/app/auth.py`: Add `require_ingest_auth` supporting `X-Worklog-Token` / `Authorization: Bearer wl_...` plus JWT fallback.
- `backend/app/repositories/token_repo.py`: CRUD + hash lookup + `last_used_at` + revoke operations for `api_tokens`.
- `backend/app/schemas/ingest.py`: Pydantic models for token creation (`TokenCreateRequest`) and webhook inbox capture (`IngestInboxRequest`).
- `backend/app/routers/tokens.py` & `backend/app/routers/ingest.py`: Expose `/api/v1/tokens` and `/api/v1/ingest/inbox`.
- `backend/app/repositories/notification_repo.py`: CRUD for `notification_channels` and `notification_logs`.
- `backend/app/schemas/notification.py`: Pydantic schemas for channel config (`feishu`, `dingtalk`, `webhook`, `email`), schedule updates, and manual triggers.
- `backend/app/services/notification_service.py`: Feishu/DingTalk/Webhook/SMTP senders, credential encryption/masking, summary/overdue message builders, `run_pending_schedules()`, and log redaction.
- `backend/app/routers/notifications.py`: Expose `/api/v1/notifications/*`.
- `backend/app/main.py`: Mount `tokens`, `ingest`, `notifications` routers and start/cancel `notification_scheduler_loop` inside `lifespan`.
- `tests/test_subproject_c.py`: Full TDD test suite for crypto, tokens, ingest isolation, channels, signatures, schedule idempotency, and index rebuild survival.
- `frontend/js/pages/settings.js`, `frontend/css/components.css`, `tests/test_frontend_smoke.py`: Settings UI cards/modals for API Tokens & Notification Channels/Schedules + smoke checks.

---

### Task 1: Security Crypto Helpers & SQLite Tables (`api_tokens`, `notification_channels`, `notification_logs`)

**Files:**
- Modify: `backend/app/utils/security_utils.py:1-127`
- Modify: `backend/app/database.py:310-325`
- Create: `tests/test_subproject_c.py`

**Interfaces:**
- Produces:
  - `hash_api_token(raw_token: str) -> str`
  - `encrypt_secret(plaintext: str, master_key: str) -> str` (`"enc_v1$..."`)
  - `decrypt_secret(stored: str, master_key: str) -> str`
  - SQLite tables `api_tokens`, `notification_channels`, `notification_logs`

- [ ] **Step 1: Write failing crypto & DDL tests in `tests/test_subproject_c.py`**

Test:
- `hash_api_token` produces stable 64-char SHA-256 hex digest.
- `encrypt_secret` / `decrypt_secret` round-trips ASCII, UTF-8 Chinese, and empty strings; random nonces produce distinct ciphertexts; tampered ciphertext or wrong `master_key` raises `ValueError` (or returns empty safely? Raise `AppError`/`ValueError` — test explicitly!).
- `Database.init_schema()` creates `api_tokens`, `notification_channels`, `notification_logs`.

- [ ] **Step 2: Run test to verify RED**

Run: `.venv/bin/pytest tests/test_subproject_c.py -v`
Expected: FAIL (`ImportError: cannot import name 'hash_api_token'`)

- [ ] **Step 3: Implement helpers in `security_utils.py` and DDL in `database.py`**

Implement stdlib-only `hash_api_token`, `encrypt_secret`, `decrypt_secret` (HMAC-SHA256 derived enc/mac subkeys, 16B `os.urandom` nonce, CTR-XOR keystream, `hmac.compare_digest` tag verification) and append the 3 `CREATE TABLE IF NOT EXISTS` statements + indexes to `SCHEMA_SQL` in `backend/app/database.py`.

- [ ] **Step 4: Run test to verify GREEN**

Run: `.venv/bin/pytest tests/test_subproject_c.py tests/test_file_utils.py -v`
Expected: PASS

---

### Task 2: Scoped API Tokens (`/api/v1/tokens`) & Webhook Ingest (`/api/v1/ingest/inbox`)

**Files:**
- Create: `backend/app/repositories/token_repo.py`
- Create: `backend/app/schemas/ingest.py`
- Create: `backend/app/routers/tokens.py`
- Create: `backend/app/routers/ingest.py`
- Modify: `backend/app/auth.py`
- Modify: `backend/app/main.py`
- Modify: `tests/test_subproject_c.py`

**Interfaces:**
- Consumes: `hash_api_token`, `RecordService.create_record`, `RecordCreate`
- Produces: `require_ingest_auth`, `GET/POST /api/v1/tokens`, `DELETE /api/v1/tokens/{id}`, `POST /api/v1/ingest/inbox`

- [ ] **Step 1: Append failing API token & ingest integration tests to `tests/test_subproject_c.py`**

Test:
- Admin creates token (`POST /api/v1/tokens`) -> `201`, gets one-time `wl_...` plaintext; `GET /api/v1/tokens` lists metadata without plaintext/`token_hash`.
- `POST /api/v1/ingest/inbox` with `X-Worklog-Token: wl_...` and `Authorization: Bearer wl_...` supporting `text`/`body` aliases, `source_url`, and `#tags` creates Markdown file in `worklog/` (`source == "inbox"`, `status == "inbox"` when untitled & no project).
- Using `wl_...` token on `GET /api/v1/records` or `GET /api/v1/system/config` returns `401` (`E-1001`).
- Empty payload returns `400 E-3001`; revoked (`DELETE /api/v1/tokens/{id}`) or expired token returns `401 E-1002`.
- Tokens survive `POST /api/v1/backup/rebuild-index`.

- [ ] **Step 2: Run test to verify RED**

Run: `.venv/bin/pytest tests/test_subproject_c.py -v`
Expected: FAIL (404 Not Found)

- [ ] **Step 3: Implement `token_repo.py`, `schemas/ingest.py`, `auth.py:require_ingest_auth`, routers `tokens.py` & `ingest.py`, mount in `main.py`**

- [ ] **Step 4: Run test to verify GREEN**

Run: `.venv/bin/pytest tests/test_subproject_c.py tests/test_auth.py tests/test_records.py -v`
Expected: PASS

---

### Task 3: Multi-Channel Notifications, Scheduler & Lifespan Integration (`/api/v1/notifications/*`)

**Files:**
- Create: `backend/app/repositories/notification_repo.py`
- Create: `backend/app/schemas/notification.py`
- Create: `backend/app/services/notification_service.py`
- Create: `backend/app/routers/notifications.py`
- Modify: `backend/app/main.py`
- Modify: `tests/test_subproject_c.py`

**Interfaces:**
- Consumes: `encrypt_secret`, `decrypt_secret`, `mask_secret`, `RecordRepo`, `TaskRepo`, `ProblemRepo`
- Produces:
  - `GET/POST /api/v1/notifications/channels`, `PUT/DELETE /api/v1/notifications/channels/{id}`, `POST /api/v1/notifications/channels/{id}/test`
  - `GET/PUT /api/v1/notifications/schedule`, `POST /api/v1/notifications/trigger`, `GET /api/v1/notifications/logs`
  - `NotificationService.run_pending_schedules()` & background `lifespan` loop in `main.py`

- [ ] **Step 1: Append failing notification channel, signature, email, trigger, schedule & rebuild-survival tests to `tests/test_subproject_c.py`**

Test:
- Channel CRUD + secret masking (`●●●●●`); updating channel with blank/`●●●●●` secret retains stored encrypted credential.
- Mocked `httpx.post` verifies Feishu (`msg_type="text"` + `timestamp` & `sign` HMAC), DingTalk (`msgtype="markdown"` + URL `timestamp` & `sign`), custom Webhook JSON + `X-Worklog-Signature`.
- Mocked `smtplib.SMTP_SSL` / `smtplib.SMTP` verifies email dispatch (`use_ssl=True` / `False`) and redacts password if error occurs.
- `POST /api/v1/notifications/trigger` (`daily_summary` & `overdue_reminder`) writes logs and skips disabled channels.
- `NotificationService.run_pending_schedules(now_override=...)`: triggers once when `HH:MM` matches and skips on subsequent calls on the same date (`last_*_push_date` idempotency); `overdue_reminder` skips automatic push when no overdue/today tasks exist.
- `POST /api/v1/backup/rebuild-index` preserves `notification_channels` and `notification_logs`.

- [ ] **Step 2: Run test to verify RED**

Run: `.venv/bin/pytest tests/test_subproject_c.py -v`
Expected: FAIL (404 Not Found)

- [ ] **Step 3: Implement notification repo, schemas, service, router, and `main.py` lifespan loop**

- [ ] **Step 4: Run test to verify GREEN**

Run: `.venv/bin/pytest tests/test_subproject_c.py tests/test_backup_rebuild.py -v`
Expected: PASS

---

### Task 4: Frontend Settings UI (`settings.js`, `components.css`), Smoke Tests & Live Docker Verification

**Files:**
- Modify: `frontend/js/pages/settings.js`
- Modify: `frontend/css/components.css`
- Modify: `tests/test_frontend_smoke.py`

- [ ] **Step 1: Add External Ingest (API Tokens) & Notification Push management UI to `frontend/js/pages/settings.js`**

Implement:
- **📥 外部采集（API Token & Webhook 收件箱）** card: list tokens (`token_prefix`, `scope`, `last_used_at`, status badge), `+ 新建采集 Token` modal returning one-time copyable plaintext token + `curl` example, and `吊销` button with confirmation.
- **📣 消息推送与定时提醒** card: schedule toggles & `HH:MM` inputs (`daily_summary`, `overdue_reminder`), `保存规则`, `立即推送每日汇总`, `立即推送逾期提醒`, `查看推送日志` modal, and channel table (`feishu`/`dingtalk`/`webhook`/`email` add/edit modal preserving secrets when blank, enable toggle, `测试发送`, `删除`).
- Style cards/lists cleanly with `--color-*` tokens in `frontend/css/components.css`.

- [ ] **Step 2: Extend `tests/test_frontend_smoke.py` and run full verification**

- Assert `settings.js` includes `/tokens`, `/notifications/channels`, `/notifications/schedule`, and `/ingest/inbox`.
- Run `find frontend/js -name '*.js' -exec node --check {} + && .venv/bin/pytest tests/ -v`.

- [ ] **Step 3: Rebuild Docker `backend` and verify live end-to-end Token ingest + Webhook push on `http://localhost:8080`**

- Rebuild via `docker compose up -d --build backend`.
- Create real `wl_` token -> ingest record via `POST /api/v1/ingest/inbox` -> verify Markdown written in `./worklog/records/...` -> verify token rejected by `/api/v1/records` -> test local HTTP Webhook receiver receiving real push payload -> clean up test record, token, and test channel cleanly.
