# Phase 4 Platform Core & UX Upgrades Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver Hybrid Vector+FTS5 Search (with RAG fallback boost), a Plugin Event Bus with `workflow-pipelines`, a global `Cmd/Ctrl+K` Command Palette covering all 38 plugins & actions, and a secure PWA shell (`manifest.json`, `icon.svg`, `sw.js`).

**Architecture:** Zero heavy ML dependencies (`VectorSearchService` using CJK/ASCII n-gram TF-IDF sparse vectors + RRF fusion cleanly extending `SearchService` & `RagService`); in-process Event Bus in `PluginManager` with depth guard; standalone Command Palette module consuming `getRegisteredRoutes()`; static-only PWA Service Worker bypassing all `/api/` requests.

**Tech Stack:** Python stdlib math/re/json, FastAPI, SQLite FTS5, Native ESM JS, Service Worker API, Pytest, Chrome CDP.

**Spec:** `docs/superpowers/specs/2026-12-07-phase4-platform-upgrades-design.md`

---

### Task 1: Create Phase 4 Failing Test Suite (`tests/test_phase4_platform_upgrades.py`)
- [ ] Write failing tests covering Hybrid/Semantic search mode + RRF ranking + RAG semantic fallback, Event Bus + `workflow-pipelines` auth/trigger execution, and PWA `/manifest.json`, `/sw.js`, `/icon.svg` HTTP endpoints.
- [ ] Run pytest to confirm expected red state.

### Task 2: Implement Hybrid Vector Search & RAG Semantic Boost
- [ ] Create `backend/app/services/vector_search_service.py`.
- [ ] Update `backend/app/services/search_service.py`, `backend/app/routers/search.py`, `backend/app/services/rag_service.py`, and `frontend/js/pages/search.js`.
- [ ] Run `test_hybrid_and_semantic_search_with_rag_boost`.

### Task 3: Add Plugin Event Bus & Build `workflow-pipelines` Plugin
- [ ] Update `backend/app/plugins/manager.py` (`emit_event`, `subscribe_event`, `list_recent_events`) + hook `record.created` / `task.completed` cleanly in `record_service.py` / `task_service.py` (or via app/plugin bus).
- [ ] Create `plugins/workflow-pipelines/{plugin.json,backend/entry.py,frontend/index.js,frontend/style.css}`.
- [ ] Run `test_event_bus_and_workflow_pipelines`.

### Task 4: Implement Global `Cmd/Ctrl+K` Command Palette & PWA Shell
- [ ] Update `frontend/js/plugin-loader.js` (`getRegisteredRoutes`), create `frontend/js/components/command-palette.js`, wire into `frontend/js/app.js` and `frontend/css/components.css`.
- [ ] Create `frontend/manifest.json`, `frontend/icon.svg`, `frontend/sw.js`, update `frontend/index.html` and `backend/app/main.py`.
- [ ] Run `test_pwa_assets_served`.

### Task 5: Full Smoke, Offline Pytest, Docker Rebuild, Live System & Chrome CDP E2E (38 Plugins!)
- [ ] Extend `tests/test_frontend_smoke.py` and `verify_all_ui_functional.py` (including `Cmd/Ctrl+K` palette open/filter/jump, Search hybrid toggle, PWA endpoints, and `workflow-pipelines` interactive run).
- [ ] Run `.venv/bin/pytest tests/ -m "not system and not e2e" -q`, rebuild Docker, run `test_system_e2e_live.py`, and run Chrome CDP E2E (`is_consistent: True`, 0 errors).
