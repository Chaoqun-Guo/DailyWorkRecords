# Phase 1 Multimodal & Office Data Plugins Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build and verify three independent full-stack plugins (`audio-transcriber`, `data-studio`, `diagram-studio`) filling DailyWorkRecords' audio transcription, spreadsheet/pivot analytics, and diagram/whiteboard gaps.

**Architecture:** Each plugin follows DailyWorkRecords' microkernel convention (`plugin.json`, `backend/entry.py:register(ctx)`, `frontend/index.js`, `frontend/style.css`) with `ctx.create_router()`, zero external CDN dependencies, lightweight pure-Python tooling (`openpyxl` for Excel, `pymupdf`/`pillow` for SVG-to-PNG rasterization, stdlib `wave`/`csv`/`xml`), graceful offline fallbacks when STT/LLM keys are unset, and unified `save-to-vault` + Dashboard widgets.

**Tech Stack:** FastAPI, Pydantic, PyMuPDF, Pillow, openpyxl, httpx, Native ESM JS, HTML5 Canvas/SVG, MediaRecorder/SpeechRecognition, Pytest, Chrome CDP.

**Spec:** `docs/superpowers/specs/2026-12-07-phase1-multimodal-design.md`

## Global Constraints

- All plugin routes created via `ctx.create_router()` enforcing `require_auth` and live `is_enabled` (`E-4004`).
- All persisted files live under `ctx.data_dir` using `safe_join`, `atomic_write_text`, and `atomic_write_bytes`.
- Zero external CDN dependencies in frontend scripts/styles; zero heavy ML/media packages (`pandas`, `numpy`, `whisper`, `torch`).
- Outbound Whisper API URLs validated with `validate_external_http_url` (SSRF protection).
- Every plugin must have complete offline fallback behavior when `llm` or `stt_api_url` is not configured.
- Every task ends with passing tests before moving forward.

---

### Task 1: Declare and Install `openpyxl` + Create Shared Test Scaffold

**Files:**
- Modify: `backend/requirements.txt`
- Test: `tests/test_phase1_multimodal_plugins.py`

**Interfaces:**
- Produces: `openpyxl>=3.1.0,<4.0.0` available in `.venv` and Docker `backend/requirements.txt`; baseline auth & enable-guard test harness in `tests/test_phase1_multimodal_plugins.py`.

- [ ] **Step 1: Add `openpyxl>=3.1.0,<4.0.0` to `backend/requirements.txt` and install in `.venv`**
- [ ] **Step 2: Write initial failing auth + enable-guard + manifest validation tests in `tests/test_phase1_multimodal_plugins.py`**
- [ ] **Step 3: Run pytest on `tests/test_phase1_multimodal_plugins.py` to confirm initial fail before plugins exist**

---

### Task 2: Implement `audio-transcriber` Plugin + Meeting Extractor Handoff

**Files:**
- Create: `plugins/audio-transcriber/plugin.json`
- Create: `plugins/audio-transcriber/backend/__init__.py`
- Create: `plugins/audio-transcriber/backend/entry.py`
- Create: `plugins/audio-transcriber/frontend/style.css`
- Create: `plugins/audio-transcriber/frontend/index.js`
- Modify: `plugins/meeting-action-extractor/frontend/index.js` (consume `localStorage.worklog_audio_to_meeting_text` handoff on mount)
- Test: `tests/test_phase1_multimodal_plugins.py` (`test_audio_transcriber_plugin_suite`)

**Interfaces:**
- Produces HTTP API under `/api/v1/plugins/audio-transcriber`: `GET /history`, `DELETE /history`, `DELETE /history/{job_id}`, `GET /media/{job_id}`, `POST /transcribe`, `POST /parse-transcript`, `POST /ai-refine`, `POST /save-to-vault`.
- Produces UI routes/widgets: `#/audio-transcriber`, `audio-transcriber-widget`, and handoff payload `worklog_audio_to_meeting_text` `{ title, raw_text }` read by `meeting-action-extractor`.

- [ ] **Step 1: Write failing backend tests covering WAV fallback, Whisper mock transcription, SRT/VTT parsing, AI/local refine, save-to-vault, SSRF URL rejection, and history cleanup**
- [ ] **Step 2: Run test to verify failure**
- [ ] **Step 3: Write `plugin.json` and `backend/entry.py` for `audio-transcriber`**
- [ ] **Step 4: Run backend tests to verify passing**
- [ ] **Step 5: Write `frontend/style.css`, `frontend/index.js` (MediaRecorder + Web Speech + upload + subtitle paste + timestamp editor + handoff), and add 6-line handoff reader in `plugins/meeting-action-extractor/frontend/index.js`**

---

### Task 3: Implement `data-studio` Plugin (Excel / CSV / Vault Tables + Pivot + SVG Charts)

**Files:**
- Create: `plugins/data-studio/plugin.json`
- Create: `plugins/data-studio/backend/__init__.py`
- Create: `plugins/data-studio/backend/entry.py`
- Create: `plugins/data-studio/frontend/style.css`
- Create: `plugins/data-studio/frontend/index.js`
- Test: `tests/test_phase1_multimodal_plugins.py` (`test_data_studio_plugin_suite`)

**Interfaces:**
- Produces HTTP API under `/api/v1/plugins/data-studio`: `GET /history`, `DELETE /history`, `DELETE /history/{job_id}`, `GET /files/{job_id}`, `GET /vault-sources`, `GET /vault-source/{entity_type}/{entity_id}`, `POST /import`, `POST /pivot`, `POST /export`, `POST /save-to-vault`.
- Produces UI routes/widgets: `#/data-studio`, `data-studio-widget`.

- [ ] **Step 1: Write failing backend tests covering multi-sheet XLSX + CSV + Markdown table import, column type inference, filtering, group-by pivot (`sum/avg/count/min/max`), SVG chart output, XLSX/CSV/MD/SVG export, and `save-to-vault`**
- [ ] **Step 2: Run test to verify failure**
- [ ] **Step 3: Write `plugin.json` and `backend/entry.py` for `data-studio`**
- [ ] **Step 4: Run backend tests to verify passing**
- [ ] **Step 5: Write `frontend/style.css` and `frontend/index.js` (upload/paste/vault table selector, column profile bar, filter + pivot configurator, live SVG chart viewer, export & vault archiving)**

---

### Task 4: Implement `diagram-studio` Plugin (Structured Diagram Compiler + AI + Whiteboard Canvas)

**Files:**
- Create: `plugins/diagram-studio/plugin.json`
- Create: `plugins/diagram-studio/backend/__init__.py`
- Create: `plugins/diagram-studio/backend/entry.py`
- Create: `plugins/diagram-studio/frontend/style.css`
- Create: `plugins/diagram-studio/frontend/index.js`
- Test: `tests/test_phase1_multimodal_plugins.py` (`test_diagram_studio_plugin_suite`)

**Interfaces:**
- Produces HTTP API under `/api/v1/plugins/diagram-studio`: `GET /history`, `DELETE /history`, `DELETE /history/{job_id}`, `GET /files/{job_id}`, `GET /templates`, `GET /vault-sources`, `GET /vault-source/{entity_type}/{entity_id}`, `POST /ai-generate`, `POST /render`, `POST /save-whiteboard`, `POST /save-to-vault`.
- Produces UI routes/widgets: `#/diagram-studio`, `diagram-studio-widget`.

- [ ] **Step 1: Write failing backend tests covering `flowchart`, `sequenceDiagram`, `erDiagram`/`classDiagram`, `mindmap` SVG compilation + XSS sanitization, PNG rasterization via PyMuPDF, templates, whiteboard JSON persistence, `save-to-vault`, and history cleanup**
- [ ] **Step 2: Run test to verify failure**
- [ ] **Step 3: Write `plugin.json` and `backend/entry.py` for `diagram-studio`**
- [ ] **Step 4: Run backend tests to verify passing**
- [ ] **Step 5: Write `frontend/style.css` and `frontend/index.js` (Mermaid-style source editor + AI generator + live SVG preview, native Canvas whiteboard with shapes/arrows/freehand/undo-redo/JSON reload, PNG/SVG export & vault archive)**

---

### Task 5: Frontend Smoke Tests, Docker Rebuild, Live System & Chrome CDP E2E Verification

**Files:**
- Modify: `tests/test_frontend_smoke.py`
- Modify: `/Users/guocq317/.gemini/antigravity/brain/ab7a1571-73be-4401-91cd-5ff842d3611c/scratch/verify_all_ui_functional.py`

- [ ] **Step 1: Add smoke assertions for `audio-transcriber`, `data-studio`, `diagram-studio` in `tests/test_frontend_smoke.py`**
- [ ] **Step 2: Run full offline pytest suite (`.venv/bin/pytest tests/ -m "not system and not e2e" -v`) and verify 0 failures**
- [ ] **Step 3: Rebuild & restart live backend container (`docker compose up -d --build backend`) and verify health + 29 enabled plugins**
- [ ] **Step 4: Run live system tests (`.venv/bin/pytest tests/test_system_e2e_live.py -v`)**
- [ ] **Step 5: Extend `verify_all_ui_functional.py` with interactive tests for `audio-transcriber`, `data-studio`, and `diagram-studio`, run full Chrome CDP E2E verification, and confirm 0 errors and `is_consistent: True`**
