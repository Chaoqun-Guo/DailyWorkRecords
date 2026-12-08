# Phase 2 Personal Workflow & Privacy Plugins Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build and verify five independent personal-workflow plugins (`habit-okr`, `people-crm`, `expense-ledger`, `private-vault`, `note-history`) strictly following DailyWorkRecords' microkernel plugin architecture with zero core SQLite schema changes.

**Architecture:** Each plugin stores isolated state under `ctx.data_dir` via `atomic_write_text`/`safe_join`, mounts authenticated routers via `ctx.create_router()`, ships zero-CDN native ESM UIs + Dashboard widgets, and integrates cleanly with existing core entities (`records`, `tasks`, `knowledge`, `attachments`) and `focus-timer` sessions. `private-vault` performs real PBKDF2+AES-GCM client-side encryption via Web Crypto API.

**Tech Stack:** FastAPI, Pydantic, stdlib `difflib`/`json`/`csv`, `openpyxl`, Native ESM JS, Web Crypto API (`crypto.subtle`), Pure SVG visualizations, Pytest, Chrome CDP.

**Spec:** `docs/superpowers/specs/2026-12-07-phase2-personal-workflow-design.md`

## Global Constraints

- Zero core SQLite table modifications; plugin data stays under `ctx.data_dir`.
- All routes use `ctx.create_router()` (`require_auth` + `is_enabled` guard `E-4004`).
- Use `uiCtx.api.del(...)` (NOT `uiCtx.api.delete`), `confirmDialog({ ... })` options object, and `window.location.hash = "#/settings"` for settings buttons.
- Zero plaintext leakage into SQLite/FTS5/RAG/logs from `private-vault`.
- All tasks follow TDD and verify clean cleanup of created test records/tasks/articles.

---

### Task 1: Create Phase 2 Failing Test Suite (`tests/test_phase2_workflow_plugins.py`)

**Files:**
- Create: `tests/test_phase2_workflow_plugins.py`

- [ ] **Step 1: Write failing tests covering auth/enable guards + functional end-to-end assertions for all 5 Phase 2 plugins**
- [ ] **Step 2: Run pytest to confirm expected red state**

---

### Task 2: Build `habit-okr` Plugin (Habits + Streak + Heatmap + OKRs)

**Files:**
- Create: `plugins/habit-okr/plugin.json`
- Create: `plugins/habit-okr/backend/__init__.py`
- Create: `plugins/habit-okr/backend/entry.py`
- Create: `plugins/habit-okr/frontend/style.css`
- Create: `plugins/habit-okr/frontend/index.js`

- [ ] **Step 1: Create `plugin.json` and `backend/entry.py` implementing habit CRUD, checkins, streak calculation, 12-week SVG heatmap, OKR weighted progress, KR->Task, and review export**
- [ ] **Step 2: Run `test_habit_okr_plugin_suite` and verify PASS**
- [ ] **Step 3: Implement `frontend/style.css` and `frontend/index.js` + `habit-okr-widget`**

---

### Task 3: Build `people-crm` Plugin (Contacts + Follow-up + 1v1 + Prep Brief)

**Files:**
- Create: `plugins/people-crm/plugin.json`
- Create: `plugins/people-crm/backend/__init__.py`
- Create: `plugins/people-crm/backend/entry.py`
- Create: `plugins/people-crm/frontend/style.css`
- Create: `plugins/people-crm/frontend/index.js`

- [ ] **Step 1: Create `plugin.json` and `backend/entry.py` implementing contacts CRUD, overdue follow-up calculation, 1v1 interactions (with optional meeting record sync), commitment->task, and prep-brief**
- [ ] **Step 2: Run `test_people_crm_plugin_suite` and verify PASS**
- [ ] **Step 3: Implement `frontend/style.css` and `frontend/index.js` + `people-crm-widget`**

---

### Task 4: Build `expense-ledger` Plugin (Expenses + Focus-Timer Billables + XLSX/SVG)

**Files:**
- Create: `plugins/expense-ledger/plugin.json`
- Create: `plugins/expense-ledger/backend/__init__.py`
- Create: `plugins/expense-ledger/backend/entry.py`
- Create: `plugins/expense-ledger/frontend/style.css`
- Create: `plugins/expense-ledger/frontend/index.js`

- [ ] **Step 1: Create `plugin.json` and `backend/entry.py` implementing expense CRUD + receipt upload, billable hours CRUD + idempotent `focus-timer` import, SVG category chart, XLSX/CSV/MD export, and `save-to-vault`**
- [ ] **Step 2: Run `test_expense_ledger_plugin_suite` and verify PASS**
- [ ] **Step 3: Implement `frontend/style.css` and `frontend/index.js` + `expense-ledger-widget`**

---

### Task 5: Build `private-vault` E2EE Plugin (Zero-Knowledge Web Crypto Notes)

**Files:**
- Create: `plugins/private-vault/plugin.json`
- Create: `plugins/private-vault/backend/__init__.py`
- Create: `plugins/private-vault/backend/entry.py`
- Create: `plugins/private-vault/frontend/style.css`
- Create: `plugins/private-vault/frontend/index.js`

- [ ] **Step 1: Create `plugin.json` and `backend/entry.py` storing opaque encrypted blobs only (`kdf`, `verifier`, `notes`, atomic `rekey`, `export`), verified isolated from FTS5**
- [ ] **Step 2: Run `test_private_vault_plugin_suite` and verify PASS**
- [ ] **Step 3: Implement `frontend/style.css` and `frontend/index.js` with `window.crypto.subtle` PBKDF2-SHA256 + AES-GCM unlock/lock/rekey + `private-vault-widget`**

---

### Task 6: Build `note-history` Plugin (Unified Record & Knowledge Snapshots + Diff + Restore)

**Files:**
- Create: `plugins/note-history/plugin.json`
- Create: `plugins/note-history/backend/__init__.py`
- Create: `plugins/note-history/backend/entry.py`
- Create: `plugins/note-history/frontend/style.css`
- Create: `plugins/note-history/frontend/index.js`

- [ ] **Step 1: Create `plugin.json` and `backend/entry.py` reading native `records` versions + managing `knowledge` snapshots, `difflib` line diff, and safe restore (auto pre-restore backup snapshot)**
- [ ] **Step 2: Run `test_note_history_plugin_suite` and verify PASS**
- [ ] **Step 3: Implement `frontend/style.css` and `frontend/index.js` with red/green line diff view, `registerEntityAction` on `record` & `knowledge`, and `note-history-widget`**

---

### Task 7: Smoke Tests, Full Offline Pytest, Docker Rebuild, Live System & Chrome CDP E2E

**Files:**
- Modify: `tests/test_frontend_smoke.py`
- Modify: `/Users/guocq317/.gemini/antigravity/brain/ab7a1571-73be-4401-91cd-5ff842d3611c/scratch/verify_all_ui_functional.py`

- [ ] **Step 1: Add smoke assertions for all 5 Phase 2 plugins to `tests/test_frontend_smoke.py`**
- [ ] **Step 2: Run `.venv/bin/pytest tests/ -m "not system and not e2e" -q` and confirm 100% pass**
- [ ] **Step 3: Rebuild & restart Docker `backend` container, verify 34 active plugins + `test_system_e2e_live.py`**
- [ ] **Step 4: Add interactive Chrome CDP checks for all 5 Phase 2 plugins (including live Web Crypto E2EE vault init/create/unlock in headless Chrome!) and verify 0 errors & `is_consistent: True`**
