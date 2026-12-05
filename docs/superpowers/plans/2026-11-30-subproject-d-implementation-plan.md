# V2.1 Sub-project D (WebDAV Two-Way Merge/Diff, Read-Only Share Links & Scheduled Backups) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver WebDAV remote diff preview + safe pull-merge + line-by-line conflict Diff UI (`worklog-sync` staying read-only per Appendix B-7), password/expiry-protected read-only share links (`#/share/<code >`), and scheduled local ZIP backup archives with retention rotation.

**Architecture:** Perform recursive WebDAV `PROPFIND (Depth: 1)` + atomic local merge & `difflib` diffing inside `SyncService` using `data/logs/sync-manifest.json` as baseline while leaving `worklog-sync` strictly `:ro`. Store `share_links` in SQLite (preserved across 16-step rebuilds) with scoped `aud="share"` JWT unlock for password-protected shares, and store local ZIP archives under `WORKLOG_DATA_DIR/backups/` managed by `BackupService` + the `main.py` 30s scheduler loop.

**Tech Stack:** Python 3.11+, FastAPI, Pydantic v2, SQLite, PyJWT, httpx, stdlib (`xml.etree.ElementTree`, `difflib`, `zipfile`), pytest, Vanilla ES6+, CSS3.

**Spec:** `docs/superpowers/specs/2026-11-30-subproject-d-design.md`

## Global Constraints

1. 严格保持 `docker-compose.yml` 中 `worklog-sync` 对 `./worklog` 的只读挂载（`:ro`，附录 B-7），双向合并仅通过后端原子写入实现。
2. 所有文件操作必须经过 `safe_join`、`atomic_write_text`/`atomic_write_bytes`，并过滤 `.tmp`、`*.tmp.*`、`.sync/` 及路径穿越。
3. 公开分享接口绝不泄露私有元数据（`file_path`、`project_id` 等）、管理员 JWT 或未解锁的正文内容，且 `share_links` 在 16 步 SQLite 重建中必须保留。
4. 本地自动 ZIP 备份目录位于 `WORKLOG_DATA_DIR/backups/`（不在 `worklog/` 内），不新增外部重型依赖。
5. 严格执行 TDD：每个后端任务先写失败测试并观察 RED，再实现并通过测试。

---

## File Structure Map

- `backend/app/services/sync_service.py` & `backend/app/routers/sync.py`: Add `remote_preview`, `pull_merge`, `get_conflict_diff`, enhance `resolve_conflict`, expose `/remote-preview`, `/pull-merge`, `/conflicts/diff`.
- `backend/app/database.py`: Add `share_links` table & indexes to `SCHEMA_SQL`.
- `backend/app/repositories/share_repo.py`, `backend/app/schemas/share.py`, `backend/app/services/share_service.py`, `backend/app/routers/shares.py`: Implement share CRUD + public read & password verification (`/api/v1/shares`, `/api/v1/public/shares`).
- `backend/app/schemas/backup.py`, `backend/app/services/backup_service.py`, `backend/app/routers/backup.py`: Implement local archive creation, retention pruning, restore, download, delete, and schedule settings.
- `backend/app/main.py`: Mount `shares` routers and call `BackupService.run_scheduled_backup()` alongside notifications in `notification_scheduler_loop`.
- `tests/test_subproject_d.py`: Full TDD tests covering WebDAV preview/pull-merge/diff, share CRUD/password/expiry/revoke/rebuild-survival, and local backup archive rotation/restore/scheduling.
- `frontend/js/pages/share.js`, `frontend/js/router.js`, `frontend/js/app.js`, `frontend/js/pages/{notes,knowledge,reports,settings}.js`, `frontend/css/components.css`, `tests/test_frontend_smoke.py`: Integrate anonymous share reader, share buttons, WebDAV preview/merge + conflict Diff modal, backup schedule + archives UI.

---

### Task 1: WebDAV Remote Preview, Pull-Merge & Line-by-Line Conflict Diff

**Files:**
- Modify: `backend/app/services/sync_service.py:1-182`
- Modify: `backend/app/routers/sync.py:1-58`
- Create: `tests/test_subproject_d.py`

**Interfaces:**
- Consumes: `safe_join`, `atomic_write_bytes`, `BackupService.rebuild_index`, `WEBDAV_*` settings.
- Produces:
  - `GET /api/v1/sync/remote-preview`
  - `POST /api/v1/sync/pull-merge`
  - `GET /api/v1/sync/conflicts/diff?conflict_path=...`

- [ ] **Step 1: Write failing WebDAV two-way & Diff tests in `tests/test_subproject_d.py`**

Test using mocked `httpx` WebDAV (`PROPFIND` XML + `GET`) against real `isolated_env["worklog"]` & SQLite DB:
- `remote-preview` detects `remote_only`, `remote_newer`, `local_only`, `conflicts_potential`.
- `pull-merge` pulls `remote_only` `.md` via `atomic_write_bytes`, skips `.tmp` & `.sync/`, leaves identical files unchanged, updates cleanly when baseline local SHA matches, writes `.conflict-<ts>` preserving local original when both modified independently, and automatically rebuilds SQLite index when files pulled/updated.
- `GET /api/v1/sync/conflicts/diff` returns line-by-line `equal`/`add`/`del` diff array (`404 E-2001` on missing file, `is_binary: true` on binary `.png`/NUL payload).
- `POST /api/v1/sync/conflicts/resolve` with `keep="conflict"` updates original file & keeps SQLite index synced.

- [ ] **Step 2: Run test to verify RED**

Run: `.venv/bin/pytest tests/test_subproject_d.py -v`
Expected: FAIL (404 Not Found)

- [ ] **Step 3: Implement `remote_preview`, `pull_merge`, `get_conflict_diff`, and routes in `sync_service.py` & `routers/sync.py`**

- [ ] **Step 4: Run test to verify GREEN**

Run: `.venv/bin/pytest tests/test_subproject_d.py tests/test_integrity_sync.py tests/test_sync_and_milestones.py -v`
Expected: PASS

---

### Task 2: Read-Only Share Links (`share_links` DDL, Admin CRUD & Anonymous Reader APIs)

**Files:**
- Modify: `backend/app/database.py`
- Create: `backend/app/repositories/share_repo.py`
- Create: `backend/app/schemas/share.py`
- Create: `backend/app/services/share_service.py`
- Create: `backend/app/routers/shares.py`
- Modify: `backend/app/main.py`
- Modify: `tests/test_subproject_d.py`

**Interfaces:**
- Consumes: `hash_password`, `verify_password`, `RecordRepo`, `KnowledgeRepo`, `ReportRepo`, `MarkdownRepo`, `PyJWT`
- Produces:
  - `GET/POST /api/v1/shares`, `DELETE /api/v1/shares/{share_id}`
  - `GET /api/v1/public/shares/{share_code}`, `POST /api/v1/public/shares/{share_code}/verify`

- [ ] **Step 1: Append failing share link tests to `tests/test_subproject_d.py`**

Test:
- Create shares for `record`, `knowledge`, `report` (`404 E-2001` on missing/soft-deleted entity).
- Anonymous `GET /api/v1/public/shares/{code}` succeeds without auth header when unpassworded, strips `file_path` / `project_id`, and increments `view_count`.
- Password-protected share returns `requires_password=True, unlocked=False` without `content` until verified; wrong password -> `401 E-1003`; right password -> signed `aud="share"` JWT -> `X-Share-Token` unlocks content (and rejects token reused on a different `share_code`!).
- Revoked / expired / soft-deleted target returns `404 E-2001`.
- `share_links` survives `POST /api/v1/backup/rebuild-index`.

- [ ] **Step 2: Run test to verify RED**

Run: `.venv/bin/pytest tests/test_subproject_d.py -v`
Expected: FAIL

- [ ] **Step 3: Implement `share_links` DDL, `share_repo.py`, `schemas/share.py`, `share_service.py`, `routers/shares.py`, mount in `main.py`**

- [ ] **Step 4: Run test to verify GREEN**

Run: `.venv/bin/pytest tests/test_subproject_d.py -v`
Expected: PASS

---

### Task 3: Scheduled Local ZIP Backups & Retention Rotation

**Files:**
- Create: `backend/app/schemas/backup.py`
- Modify: `backend/app/services/backup_service.py`
- Modify: `backend/app/routers/backup.py`
- Modify: `backend/app/main.py`
- Modify: `tests/test_subproject_d.py`

**Interfaces:**
- Consumes: `BackupService.export_zip`, `BackupService.import_zip`, `NotificationRepo` (`app_config` helper), `safe_join`, `atomic_write_bytes`
- Produces:
  - `GET/PUT /api/v1/backup/schedule`
  - `GET/POST /api/v1/backup/archives`
  - `GET /api/v1/backup/archives/{filename}/download`, `POST /.../restore`, `DELETE /.../{filename}`
  - `BackupService.run_scheduled_backup(now_override=None)` called from `main.py` lifespan loop

- [ ] **Step 1: Append failing local backup & retention tests to `tests/test_subproject_d.py`**

Test:
- `POST /api/v1/backup/archives` creates ZIP in `data/backups/` (outside `worklog/`), `GET /api/v1/backup/archives` lists sorted archives.
- Retention rotation (`auto_backup_keep=2`) prunes oldest backups when 3+ archives exist.
- Download, restore (recovers deleted `.md` record cleanly via `import_zip`), delete, and filename traversal rejection (`400 E-4003` / `400 E-3001`).
- `run_scheduled_backup(now_override=...)` executes once at configured `HH:MM` and skips repeat on same day.

- [ ] **Step 2: Run test to verify RED**

Run: `.venv/bin/pytest tests/test_subproject_d.py -v`
Expected: FAIL

- [ ] **Step 3: Implement schemas, `BackupService` archive & schedule methods, routes in `routers/backup.py`, and call in `main.py`**

- [ ] **Step 4: Run test to verify GREEN**

Run: `.venv/bin/pytest tests/test_subproject_d.py tests/test_backup_rebuild.py -v`
Expected: PASS

---

### Task 4: Frontend Integrations (`share.js`, `router.js`, `notes/knowledge/reports/settings.js`), Smoke Tests & Live Docker Verification

**Files:**
- Create: `frontend/js/pages/share.js`
- Modify: `frontend/js/router.js`
- Modify: `frontend/js/app.js`
- Modify: `frontend/js/pages/notes.js`
- Modify: `frontend/js/pages/knowledge.js`
- Modify: `frontend/js/pages/reports.js`
- Modify: `frontend/js/pages/settings.js`
- Modify: `frontend/css/components.css`
- Modify: `tests/test_frontend_smoke.py`

- [ ] **Step 1: Add standalone anonymous share page `share.js` + router whitelist (`router.js`, `app.js`)**

Allow `#/share/<share_code>` without login and without shell chrome (`showShell = authed && route !== "login" && route !== "share"`), render password prompt when locked (`sessionStorage` token per `share_code`), and render safe Markdown + tags + updated date cleanly.

- [ ] **Step 2: Add `🔗 分享` button + share modal in `notes.js`, `knowledge.js`, and `reports.js`**

- [ ] **Step 3: Upgrade `settings.js` & `components.css`**

- WebDAV card: `"🔍 检查远端差异"`, `"⬇️ 双向拉取合并"`, conflict rows `"对比 Diff"` opening line-by-line highlighted Diff modal.
- Backup card: `"定时自动备份"` toggle + time + keep count, `"立即本地备份"` button, and archive list (download, restore with high-risk confirm, delete).
- Add `"🔗 只读分享链接管理"` card listing active/revoked/expired shares with copy & revoke buttons.
- Add `.diff-*` and `.share-*` styles in `components.css` using theme tokens (`var(--color-*)`).

- [ ] **Step 4: Update `tests/test_frontend_smoke.py`, verify full suite, rebuild Docker & run live E2E checks**

- Assert `share.js` & `router.js` anonymous whitelist & `settings.js` endpoints in `tests/test_frontend_smoke.py`.
- Run `find frontend/js -name '*.js' -exec node --check {} + && .venv/bin/pytest tests/ -v`.
- Rebuild `backend` container (`docker compose up -d --build backend`) and test live on `http://localhost:8080`: WebDAV `remote-preview` + `pull-merge` + `conflicts/diff`, password-protected anonymous `#/share/...` verify & read, and local ZIP archive backup creation/download/delete.
