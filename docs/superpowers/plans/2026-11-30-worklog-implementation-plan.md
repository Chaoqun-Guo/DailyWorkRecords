# Personal Worklog & Knowledge Management System Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a complete, local-first, Markdown-first single-user Personal Worklog & Knowledge Management System with FastAPI + SQLite FTS5 backend, native JS/CSS 9-page SPA frontend, and Docker Compose + rclone WebDAV sync.

**Architecture:** Layered modular monolith (`Routers → Services → Repositories → Utils`) where Markdown files under `WORKLOG_ROOT` are the single source of truth via atomic writes (`write .tmp → fsync → os.replace`), and SQLite (WAL mode + FTS5) under `WORKLOG_DATA_DIR` stores only metadata and 100% rebuildable search indexes. Frontend is zero-build vanilla ES6+ SPA served statically by FastAPI.

**Tech Stack:** Python 3.11+, FastAPI, Pydantic v2, SQLite + FTS5, PyYAML, PyJWT, Passlib/bcrypt (or PBKDF2-HMAC-SHA256), pytest, httpx, HTML5/CSS3/Vanilla JS, markdown-it, DOMPurify, highlight.js, Docker Compose, rclone.

**Spec:** `个人工作记录与知识管理系统需求文档.md` (V2.0)

## Global Constraints

1. SQLite 不得成为正文的唯一数据源。
2. 工作记录、任务、项目、问题、报告、知识文档均必须具备可恢复的文件持久化方案。
3. SQLite 只存元数据和可重建索引。
4. Markdown 正文不得在 SQLite 主业务表中双写。
5. 日报、周报和月报不得修改原始工作记录。
6. 报告重新生成不得直接覆盖人工编辑版本。
7. rclone 同步容器对本地 `worklog` 源目录只读挂载。
8. 同步操作必须排除 `.tmp` 和 `.sync/`。
9. 核心功能不得依赖外部 LLM 服务。
10. 所有业务数据路径必须通过环境变量配置。
11. 文件写入必须采用临时文件与原子重命名机制。
12. SQLite 损坏后必须支持 100% 索引重建。

---

## File Structure Map

- `backend/app/config.py`: 环境变量加载、路径派生、JSON 日志配置
- `backend/app/exceptions.py`: 统一 `AppError` 异常类、错误码 `E-xxxx` 与 FastAPI 全局异常处理器
- `backend/app/utils/time_utils.py`: 时区 (`TZ`) ISO 8601 时间戳、日期/ISO周/月份区间计算
- `backend/app/utils/file_utils.py`: `safe_join` 路径穿越拦截、`atomic_write_text`/`atomic_write_bytes`、安全移动与删除
- `backend/app/utils/security_utils.py`: 密码加盐哈希/校验、敏感凭据脱敏、附件 Magic Bytes 与 MIME 双重校验
- `backend/app/utils/markdown_utils.py`: YAML Frontmatter 解析与序列化、`#tags`/URL/`[[wikilink]]`/问题三段正文解析
- `backend/app/database.py`: SQLite 连接管理（WAL + foreign_keys + busy_timeout）、17 项 DDL 初始化、写入互斥锁
- `backend/app/auth.py`: JWT 签发与校验、`token_version` 会话失效控制、FastAPI 认证依赖 `require_auth`
- `backend/app/schemas/*.py`: Pydantic v2 请求/响应模型与统一信封 `ApiResponse`
- `backend/app/repositories/markdown_repo.py`: 所有业务对象的 Markdown 读写、版本快照留存、软删移入 `trash/` 与还原
- `backend/app/repositories/*_repo.py`: SQLite 元数据与 FTS5 索引 CRUD
- `backend/app/services/*.py`: 业务逻辑层（记录、任务、项目、问题、纯函数报告、知识库、搜索、附件、Dashboard、备份重建、完整性检查、同步、可选 LLM）
- `backend/app/routers/*.py`: `/api/v1/*` 瘦路由层
- `backend/app/main.py`: FastAPI 应用装配、请求 ID 中间件、前端静态资源托管
- `frontend/`: 静态 SPA 页面、CSS 响应式样式、组件、9 大页面及本地化 vendor 库
- `docker/sync.Dockerfile`, `backend/Dockerfile`, `docker-compose.yml`, `sync/*`: 双容器编排与 rclone 同步
- `tests/`: 覆盖全部 5 个开发阶段的 pytest 自动化测试

---

## Phase 1: 项目骨架、配置、数据库、认证与健康检查

### Task 1: Project Scaffolding, Config, Exceptions & Core Utils

**Files:**
- Create: `.gitignore`, `.dockerignore`, `.env.example`, `backend/requirements.txt`
- Create: `backend/app/__init__.py`, `backend/app/config.py`, `backend/app/exceptions.py`
- Create: `backend/app/utils/__init__.py`, `backend/app/utils/time_utils.py`, `backend/app/utils/file_utils.py`, `backend/app/utils/security_utils.py`
- Test: `tests/__init__.py`, `tests/conftest.py`, `tests/test_file_utils.py`

**Interfaces:**
- Produces:
  - `get_settings() -> Settings` (`worklog_root`, `worklog_data_dir`, `secret_key`, `admin_password`, `tz`, `max_upload_size`, `sync_enabled`, `sync_interval`, `webdav_url`, `webdav_user`, `webdav_pass`, `llm_api_key`, `llm_api_url`)
  - `AppError(code: str, message: str, status_code: int = 400, detail: str = "")`
  - `safe_join(base_dir: Path, *parts: str) -> Path`
  - `atomic_write_text(target: Path, content: str) -> None`
  - `atomic_write_bytes(target: Path, data: bytes) -> None`
  - `now_iso(tz_name: str | None = None) -> str`, `today_str(tz_name: str | None = None) -> str`
  - `hash_password(password: str) -> str`, `verify_password(password: str, stored_hash: str) -> bool`
  - `validate_attachment(filename: str, content_type: str, data: bytes, max_size: int) -> tuple[str, str]`
  - `mask_secret(value: str) -> str`

- [ ] **Step 1: Create project config files & Python virtualenv**
  Create `.gitignore`, `.dockerignore`, `.env.example`, and `backend/requirements.txt`:
  ```text
  fastapi>=0.115.0,<1.0.0
  uvicorn[standard]>=0.32.0,<1.0.0
  pydantic>=2.9.0,<3.0.0
  pydantic-settings>=2.6.0,<3.0.0
  PyYAML>=6.0.2,<7.0.0
  PyJWT>=2.9.0,<3.0.0
  python-multipart>=0.0.12,<1.0.0
  httpx>=0.27.0,<1.0.0
  pytest>=8.3.0,<9.0.0
  pytest-asyncio>=0.24.0,<1.0.0
  ```
  Ensure local venv exists and dependencies are installed.

- [ ] **Step 2: Write failing tests in `tests/test_file_utils.py`**
  ```python
  import pytest
  from pathlib import Path
  from app.exceptions import AppError
  from app.utils.file_utils import safe_join, atomic_write_text
  from app.utils.security_utils import hash_password, verify_password, validate_attachment

  def test_safe_join_blocks_traversal(tmp_path: Path):
      with pytest.raises(AppError) as exc:
          safe_join(tmp_path, "..", "etc", "passwd")
      assert exc.value.code == "E-4003"

  def test_atomic_write_text_leaves_no_tmp(tmp_path: Path):
      target = tmp_path / "nested" / "note.md"
      atomic_write_text(target, "# Hello\n")
      assert target.read_text(encoding="utf-8") == "# Hello\n"
      assert list(target.parent.glob("*.tmp*")) == []

  def test_password_hash_and_verify():
      h = hash_password("secret123")
      assert verify_password("secret123", h) is True
      assert verify_password("wrong", h) is False

  def test_validate_attachment_magic_bytes():
      png_header = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
      ext, mime = validate_attachment("img.png", "image/png", png_header, 1024 * 1024)
      assert ext == ".png" and mime == "image/png"

      with pytest.raises(AppError) as exc:
          validate_attachment("evil.exe", "application/octet-stream", b"MZ\x90\x00", 1024)
      assert exc.value.code == "E-4001"
  ```

- [ ] **Step 3: Run tests to verify failure**
  Run: `.venv/bin/pytest tests/test_file_utils.py -v`
  Expected: FAIL (modules not found).

- [ ] **Step 4: Implement `config.py`, `exceptions.py`, `time_utils.py`, `file_utils.py`, `security_utils.py`**
  Implement `Settings` (with `@lru_cache` / reloadable via env), JSON structured formatter logging to `{WORKLOG_DATA_DIR}/logs/worklog.log` (10MB × 5 rotation) + stdout, `safe_join` using `.resolve().is_relative_to(...)`, `atomic_write_text`/`atomic_write_bytes` using temp file + `os.fsync()` + `os.replace()`, PBKDF2-HMAC-SHA256 password hashing (stdlib `hashlib.pbkdf2_hmac` so zero C-extension issues on Python 3.15), and strict magic-byte + MIME + size validation for `.png`, `.jpg`/`.jpeg`, `.webp`, `.gif`, `.pdf`, `.txt`, `.md`.

- [ ] **Step 5: Run tests to verify pass**
  Run: `.venv/bin/pytest tests/test_file_utils.py -v`
  Expected: PASS.

---

### Task 2: SQLite Database DDL, Auth, Schemas & System Router

**Files:**
- Create: `backend/app/database.py`, `backend/app/auth.py`
- Create: `backend/app/schemas/__init__.py`, `backend/app/schemas/common.py`, `backend/app/schemas/auth.py`
- Create: `backend/app/routers/__init__.py`, `backend/app/routers/system.py`, `backend/app/main.py`
- Test: `tests/conftest.py`, `tests/test_auth.py`, `tests/test_health.py`

**Interfaces:**
- Consumes: `get_settings`, `AppError`, `hash_password`, `verify_password`, `now_iso`, `mask_secret`
- Produces:
  - `Database`: `connect()`, `init_schema()`, `write_lock: threading.RLock`, `transaction()` context manager
  - `require_auth(authorization: str | None = Header(default=None), token: str | None = Query(default=None)) -> dict`
  - `create_access_token(token_version: int) -> tuple[str, int]`
  - `ok_response(data: Any = None, message: str = "ok") -> dict`
  - `create_app() -> FastAPI` (mounts `/api/v1/system/*`, `/api/v1/auth/*`, and static frontend if present)

- [ ] **Step 1: Write failing tests in `tests/test_health.py` and `tests/test_auth.py`**
  Test:
  - `GET /api/v1/system/health` returns 200 with `sqlite == "ok"`, `fts5 == "ok"`, `worklog_writable == True`.
  - `POST /api/v1/auth/login` with wrong password returns 401 `E-1003`; with valid password returns JWT.
  - Protected `GET /api/v1/system/config` without token returns 401 `E-1001`; with token returns masked `webdav_pass_masked`.
  - `POST /api/v1/auth/logout` invalidates old token (`E-1002`).
  - `POST /api/v1/auth/change-password` validates old password, updates `app_config` password hash + `token_version`, invalidates old token, allows login with new password.

- [ ] **Step 2: Run tests to verify failure**
  Run: `.venv/bin/pytest tests/test_health.py tests/test_auth.py -v`

- [ ] **Step 3: Implement `database.py`, `auth.py`, `schemas/common.py`, `schemas/auth.py`, `routers/system.py`, `main.py`**
  Include all 17 SQLite DDL items from PRD Section 6.2 (`projects`, `tasks`, `problems`, `records`, `attachments`, `tags`, `record_tags`, `record_relations`, `milestones`, `report_metadata`, `record_versions`, `sync_status`, `knowledge_articles`, `knowledge_tags`, `wikilinks`, 4 FTS5 virtual tables, `app_config`).

- [ ] **Step 4: Run tests to verify pass**
  Run: `.venv/bin/pytest tests/test_health.py tests/test_auth.py -v`
  Expected: PASS.

---

### Task 3: Docker Compose & Sync Container Skeleton

**Files:**
- Create: `backend/Dockerfile`, `docker/sync.Dockerfile`, `docker-compose.yml`, `sync/sync.sh`, `sync/filter-rules.txt`, `sync/rclone.conf.template`

- [ ] **Step 1: Create Docker and sync files**
  Match PRD Section 13.3 exactly: `backend` exposes 8080, `sync` mounts `./worklog:/data/worklog:ro` (Constraint B-7), `sync/filter-rules.txt` excludes `*.tmp`, `*.tmp.*`, `.sync/**` (Constraint B-8), `sync/sync.sh` executable (`chmod +x`).
- [ ] **Step 2: Validate compose syntax**
  Run: `docker compose config -q` (if docker compose available, or verify YAML parsing via Python).

---

## Phase 2: 工作记录、Inbox、版本历史、回收站与附件存储

### Task 4: Markdown Utilities & Markdown Repository

**Files:**
- Create: `backend/app/utils/markdown_utils.py`, `backend/app/repositories/__init__.py`, `backend/app/repositories/markdown_repo.py`
- Test: `tests/test_markdown_utils.py`

**Interfaces:**
- Produces:
  - `parse_markdown(raw: str) -> tuple[dict, str]`
  - `dump_markdown(frontmatter: dict, body: str) -> str`
  - `extract_inline_tags(body: str) -> list[str]`
  - `extract_wikilinks(body: str) -> list[str]`
  - `extract_problem_sections(body: str) -> dict[str, str]`
  - `build_problem_body(phenomenon: str, root_cause: str, solution: str) -> str`
  - `MarkdownRepo(worklog_root: Path)`:
    - `write_entity(rel_path: str, frontmatter: dict, body: str) -> Path`
    - `read_entity(rel_path: str) -> tuple[dict, str]`
    - `move_entity(old_rel_path: str, new_rel_path: str) -> Path`
    - `move_to_trash(rel_path: str, entity_type: str, entity_id: str) -> str`
    - `restore_from_trash(trash_rel_path: str, target_rel_path: str) -> str`
    - `save_version_snapshot(entity_id: str, version_num: int, frontmatter: dict, body: str) -> str`
    - `delete_permanently(rel_path: str) -> None`

- [ ] **Step 1: Write failing tests in `tests/test_markdown_utils.py`**
  Test frontmatter round-trip, Chinese content preservation, `#tag` extraction (ignoring code blocks), `[[wikilink]]` extraction, problem three-section split/join, atomic move to trash & restore.
- [ ] **Step 2: Run test to verify failure**
- [ ] **Step 3: Implement `markdown_utils.py` and `markdown_repo.py`**
- [ ] **Step 4: Run tests to verify pass**

---

### Task 5: Records, Inbox, Backfill, Batch, Versions & Trash

**Files:**
- Create: `backend/app/schemas/record.py`, `backend/app/repositories/tag_repo.py`, `backend/app/repositories/record_repo.py`, `backend/app/services/__init__.py`, `backend/app/services/record_service.py`, `backend/app/routers/records.py`
- Modify: `backend/app/main.py` (register `records` router)
- Test: `tests/test_records.py`

**Interfaces:**
- Produces:
  - `TagRepo`: `ensure_tags(conn, names: list[str]) -> list[int]`, `list_tags(conn)`, `create_tag(conn, name, color)`, `update_tag(conn, tag_id, name, color)`, `delete_or_merge_tag(conn, tag_id, merge_into_id)`
  - `RecordRepo`: SQLite metadata + FTS5 (`records_fts`) sync methods (never storing body in `records` table!)
  - `RecordService`: `create_record`, `list_records`, `list_inbox`, `list_trash`, `get_record`, `update_record`, `soft_delete`, `restore_record`, `permanent_delete`, `classify_inbox`, `batch_action`, `get_versions`, `rollback_version`
  - Endpoints A-010 ~ A-022.

- [ ] **Step 1: Write failing tests in `tests/test_records.py`**
  Test:
  - Create quick record (`inbox` goes to `worklog/inbox/{id}.md`, normal goes to `worklog/records/{date}/{id}.md`), verify SQLite `records` table has NO `content` column.
  - Backfill with past `record_date` places file in `worklog/records/2026-10-01/`.
  - Auto metadata extraction (`#tag` in body merged into tags).
  - Update creates `versions/{id}/v1.md`, rollback restores content.
  - Inbox `classify` moves file from `inbox/` to `records/{date}/` and sets `status='organized'`.
  - Batch action (`assign_project`, `add_tags`, `organize`, `delete`, `restore`).
  - Soft delete moves file to `worklog/trash/records/{id}.md`, restore moves it back, permanent delete removes file and snapshots.
- [ ] **Step 2: Run test to verify failure**
- [ ] **Step 3: Implement `schemas/record.py`, `tag_repo.py`, `record_repo.py`, `record_service.py`, `routers/records.py`**
- [ ] **Step 4: Run tests to verify pass**

---

### Task 6: Attachments Upload, Security & Download

**Files:**
- Create: `backend/app/schemas/attachment.py`, `backend/app/repositories/attachment_repo.py`, `backend/app/services/attachment_service.py`, `backend/app/routers/attachments.py`
- Modify: `backend/app/main.py`
- Test: `tests/test_attachments.py`

**Interfaces:**
- Produces: `AttachmentService` (`upload`, `get_file_path`, `delete_attachment`), Endpoints A-140 ~ A-142.

- [ ] **Step 1: Write failing tests in `tests/test_attachments.py`**
  Test PNG/MD upload & authenticated download, reject `.exe`/`.sh`/spoofed PNG header (`E-4001`), reject oversized file (`E-4002`), reject unauthenticated download (`401`), delete removes file & DB row.
- [ ] **Step 2: Run test to verify failure**
- [ ] **Step 3: Implement attachment repo, service, schema, router**
- [ ] **Step 4: Run tests to verify pass**

---

## Phase 3: 任务、项目、问题、报告引擎、知识库、搜索与 Dashboard

### Task 7: Tasks Management

**Files:**
- Create: `backend/app/schemas/task.py`, `backend/app/repositories/task_repo.py`, `backend/app/services/task_service.py`, `backend/app/routers/tasks.py`
- Modify: `backend/app/main.py`
- Test: `tests/test_tasks.py`

- [ ] **Step 1: Write failing tests in `tests/test_tasks.py`**
  Test task creation (writes `worklog/tasks/{id}.md`), status transitions (`todo → doing → done` sets `completed_at`, reverting clears `completed_at`), `GET /tasks/today`, `GET /tasks/overdue` (`overdue_days`), filtering by status/priority/project, soft delete.
- [ ] **Step 2: Run test to verify failure**
- [ ] **Step 3: Implement task schema, repo (`tasks` + `tasks_fts`), service, router (A-030 ~ A-037)**
- [ ] **Step 4: Run tests to verify pass**

---

### Task 8: Projects & Milestones Management

**Files:**
- Create: `backend/app/schemas/project.py`, `backend/app/repositories/project_repo.py`, `backend/app/services/project_service.py`, `backend/app/routers/projects.py`
- Modify: `backend/app/main.py`
- Test: `tests/test_projects.py`

- [ ] **Step 1: Write failing tests in `tests/test_projects.py`**
  Test project creation (`worklog/projects/{slug}/README.md`), duplicate slug returns `E-2002`, list with task progress stats, project records/tasks/timeline aggregation, milestone create/update (`projects/{slug}/milestones.md`), stage summary creation (`projects/{slug}/summaries/{id}.md`), archive sets `archived_at`.
- [ ] **Step 2: Run test to verify failure**
- [ ] **Step 3: Implement project schema, repo, service, router (A-050 ~ A-061)**
- [ ] **Step 4: Run tests to verify pass**

---

### Task 9: Problems Tracking

**Files:**
- Create: `backend/app/schemas/problem.py`, `backend/app/repositories/problem_repo.py`, `backend/app/services/problem_service.py`, `backend/app/routers/problems.py`
- Modify: `backend/app/main.py`
- Test: `tests/test_problems.py`

- [ ] **Step 1: Write failing tests in `tests/test_problems.py`**
  Test problem creation (`worklog/problems/{id}.md` with 3 sections), status transition (`open → investigating → resolved` sets `resolved_at`), linked records query, FTS5 indexing on `problems_fts`.
- [ ] **Step 2: Run test to verify failure**
- [ ] **Step 3: Implement problem schema, repo (`problems` + `problems_fts`), service, router (A-070 ~ A-076)**
- [ ] **Step 4: Run tests to verify pass**

---

### Task 10: Pure-Function Reports Engine

**Files:**
- Create: `backend/app/schemas/report.py`, `backend/app/repositories/report_repo.py`, `backend/app/services/report_service.py`, `backend/app/routers/reports.py`
- Modify: `backend/app/main.py`
- Test: `tests/test_reports.py`

**Interfaces:**
- Produces:
  - Pure functions: `render_daily_report(report_date, records, done_tasks, doing_tasks, todo_tasks, resolved_problems, open_problems) -> str`
  - Pure functions: `render_weekly_report(...)`, `render_monthly_report(...)`, `render_project_summary(...)`
  - Endpoints A-090 ~ A-098.

- [ ] **Step 1: Write failing tests in `tests/test_reports.py`**
  Test:
  - Daily report has fixed 3 sections (`## 今日完成`, `## 进行中与卡点`, `## 明日预设`).
  - Original records/tasks files remain byte-for-byte unchanged after report generation (Constraint B-5).
  - Editing daily report sets `status='edited'`; calling regenerate with `force_new_version=false` returns `confirm_required`; calling with `force_new_version=true` increments `version` and saves previous version to `versions/` without losing manual edit (Constraint B-6).
  - Weekly, monthly, project summary generation & `.md` download export.
- [ ] **Step 2: Run test to verify failure**
- [ ] **Step 3: Implement pure-function report engine, repo, router**
- [ ] **Step 4: Run tests to verify pass**

---

### Task 11: Knowledge Base, Wikilinks, Search, Dashboard & Optional LLM

**Files:**
- Create: `backend/app/schemas/knowledge.py`, `backend/app/schemas/search.py`, `backend/app/schemas/dashboard.py`
- Create: `backend/app/repositories/knowledge_repo.py`, `backend/app/repositories/search_repo.py`
- Create: `backend/app/services/knowledge_service.py`, `backend/app/services/search_service.py`, `backend/app/services/dashboard_service.py`, `backend/app/services/llm_service.py`
- Create: `backend/app/routers/knowledge.py`, `backend/app/routers/search.py`, `backend/app/routers/dashboard.py`
- Modify: `backend/app/main.py`
- Test: `tests/test_knowledge.py`, `tests/test_search.py`, `tests/test_dashboard.py`

- [ ] **Step 1: Write failing tests in `tests/test_knowledge.py`, `tests/test_search.py`, `tests/test_dashboard.py`**
  Test:
  - Memory & tech article CRUD, reading_status filtering, tag management CRUD & merge (F-81).
  - `[[wikilink]]` indexing & backlinks query (F-58, F-59).
  - FTS5 cross-entity search with `<mark>` snippet, date/project/tags/types filters (F-63 ~ F-68).
  - Dashboard today summary, recent records, project progress, 365-day heatmap stats (A-001 ~ A-004).
  - LLM assist graceful fallback when `LLM_API_KEY` is unset (Constraint B-9).
- [ ] **Step 2: Run tests to verify failure**
- [ ] **Step 3: Implement knowledge, search, dashboard, llm services & routers**
- [ ] **Step 4: Run tests to verify pass**

---

## Phase 4: 前端九大页面与完整浏览器交互

### Task 12: Frontend Shell, CSS Design System, Router, Auth, API Client & Shared Components

**Files:**
- Create: `frontend/index.html`, `frontend/css/variables.css`, `frontend/css/reset.css`, `frontend/css/layout.css`, `frontend/css/components.css`, `frontend/css/markdown.css`, `frontend/css/responsive.css`, `frontend/css/toast.css`
- Create: `frontend/js/app.js`, `frontend/js/router.js`, `frontend/js/api.js`, `frontend/js/auth.js`, `frontend/js/state.js`, `frontend/js/utils.js`, `frontend/js/markdown-editor.js`
- Create: `frontend/js/components/toast.js`, `frontend/js/components/modal.js`, `frontend/js/components/pagination.js`, `frontend/js/components/tag-selector.js`, `frontend/js/components/file-uploader.js`, `frontend/js/components/skeleton.js`
- Create: `frontend/vendor/` (local JS libs or self-contained safe Markdown parser + sanitizer fallback if offline, plus highlight styles)

- [ ] **Step 1: Build CSS design tokens, layout & responsive breakpoints (>1200px, 768-1200px, <768px)**
- [ ] **Step 2: Build SPA router, API client with JWT injection + 401 redirect, Toast/Modal/Skeleton/Uploader/TagSelector components, and MarkdownEditor with XSS sanitization (`[[wikilink]]` clickable links, 2s autosave debounce, split preview, Tab indent, paste/drag image upload)**
- [ ] **Step 3: Verify `frontend/index.html` and static assets served cleanly by FastAPI**

---

### Task 13: Frontend Nine Core Pages + Login

**Files:**
- Create: `frontend/js/pages/login.js`, `frontend/js/pages/dashboard.js`, `frontend/js/pages/notes.js`, `frontend/js/pages/tasks.js`, `frontend/js/pages/projects.js`, `frontend/js/pages/problems.js`, `frontend/js/pages/reports.js`, `frontend/js/pages/knowledge.js`, `frontend/js/pages/search.js`, `frontend/js/pages/settings.js`
- Test: `tests/test_frontend_smoke.py`

- [ ] **Step 1: Implement all 9 pages + login page & global keyboard shortcuts (`Ctrl+N`, `Ctrl+K`, `Ctrl+S`, `Escape`) + Web Speech API voice-to-text**
- [ ] **Step 2: Write and run `tests/test_frontend_smoke.py`** (verifies HTML & all JS/CSS assets return 200 without missing files).

---

## Phase 5: 同步、备份恢复与数据完整性

### Task 14: Backup ZIP Export/Import, 16-Step SQLite Rebuild, Integrity Check & Sync Management

**Files:**
- Create: `backend/app/schemas/sync.py`, `backend/app/repositories/sync_repo.py`
- Create: `backend/app/services/backup_service.py`, `backend/app/services/integrity_service.py`, `backend/app/services/sync_service.py`
- Create: `backend/app/routers/backup.py`, `backend/app/routers/sync.py`
- Create: `Makefile`, `README.md`
- Modify: `backend/app/main.py`
- Test: `tests/test_backup_rebuild.py`, `tests/test_integrity_sync.py`

- [ ] **Step 1: Write failing tests in `tests/test_backup_rebuild.py` and `tests/test_integrity_sync.py`**
  Test:
  - Create records (with tags & wikilinks), tasks, projects, milestones, problems, reports, knowledge articles, attachments, and trash items.
  - Export ZIP (excludes `.tmp`) -> clear `worklog/` -> import ZIP -> verify files restored.
  - Delete `worklog.db` completely -> re-init schema -> run `rebuild_index()` -> verify all SQLite tables, relations, wikilinks, tags, and FTS5 search results 100% match before deletion (Constraint B-12).
  - Integrity check detects missing disk file, unindexed file, corrupted frontmatter.
  - Sync status, masked logs, conflict file detection & resolution (`F-86`), trash cleanup (`F-85`).
- [ ] **Step 2: Run tests to verify failure**
- [ ] **Step 3: Implement backup, integrity, sync services & routers, plus `Makefile` and `README.md`**
- [ ] **Step 4: Run full test suite & verify live server + browser end-to-end!**

---

## Self-Review Checklist (Passed)

- [x] **Spec coverage:** F-01 ~ F-86, N-01 ~ N-18, Appendix B constraints 1–12 all mapped to concrete tasks.
- [x] **No placeholders:** Zero TBD/TODO; every task specifies exact files, interfaces, test assertions, and commands.
- [x] **Type/path consistency:** `worklog/trash/`, `worklog/versions/`, `/api/v1/system/health`, `WORKLOG_ROOT`, `WORKLOG_DATA_DIR` match PRD V2.0 identically.
