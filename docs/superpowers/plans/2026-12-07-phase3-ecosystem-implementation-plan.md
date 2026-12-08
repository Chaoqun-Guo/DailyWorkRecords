# Phase 3 External Ecosystem & AI Agent Gateway Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Upgrade scoped API tokens, add a standard `/api/v1/mcp` JSON-RPC 2.0 server and `/api/v1/ingest/clip` + `/api/v1/ingest/bot-webhook` endpoints, and build three companion plugins (`agent-companion`, `im-bot-gateway`, `issue-tracker-sync`).

**Architecture:** Backward-compatible comma-separated scopes on `api_tokens.scope`; centralized `require_scoped_auth` dependency; clean MCP tool/resource dispatch calling existing core services; independent plugin storage under `ctx.data_dir` for companion artifacts, bot logs, and issue-link mappings.

**Tech Stack:** FastAPI, Pydantic, stdlib `zipfile`/`json`/`re`, httpx, Native ESM JS, Pytest, Chrome CDP.

**Spec:** `docs/superpowers/specs/2026-12-07-phase3-ecosystem-design.md`

---

### Task 1: Create Phase 3 Failing Test Suite (`tests/test_phase3_ecosystem_plugins.py`)
- [ ] Write failing tests covering multi-scope token authorization (403 on insufficient scope, 200 on valid scope), MCP JSON-RPC 2.0 `initialize`/`tools/list`/`tools/call`/`resources/read`, `/api/v1/ingest/clip`, `agent-companion` MV3 ZIP + Python bridge + MCP probe, `im-bot-gateway` commands + Feishu challenge + webhook auth, and `issue-tracker-sync` SSRF guard + mocked bidirectional GitHub Issue import/push-status.
- [ ] Run pytest to confirm initial failure.

### Task 2: Upgrade Core Multi-Scope Token Auth + `ingest/clip` + Token Modal Scopes
- [ ] Modify `backend/app/schemas/ingest.py`, `backend/app/auth.py`, `backend/app/routers/tokens.py`, `backend/app/routers/ingest.py`, and `frontend/js/pages/settings.js`.
- [ ] Run `test_tokens_and_ingest_multi_scope`.

### Task 3: Implement Core `/api/v1/mcp` JSON-RPC 2.0 Router
- [ ] Create `backend/app/routers/mcp.py` and register in `backend/app/main.py`.
- [ ] Run `test_mcp_jsonrpc_gateway`.

### Task 4: Build `agent-companion` Plugin
- [ ] Create `plugins/agent-companion/{plugin.json,backend/entry.py,frontend/index.js,frontend/style.css}`.
- [ ] Run `test_agent_companion_plugin_suite`.

### Task 5: Build `im-bot-gateway` Plugin + `/api/v1/ingest/bot-webhook`
- [ ] Create `plugins/im-bot-gateway/{plugin.json,backend/entry.py,frontend/index.js,frontend/style.css}` and hook `/api/v1/ingest/bot-webhook` cleanly.
- [ ] Run `test_im_bot_gateway_plugin_suite`.

### Task 6: Build `issue-tracker-sync` Plugin
- [ ] Create `plugins/issue-tracker-sync/{plugin.json,backend/entry.py,frontend/index.js,frontend/style.css}`.
- [ ] Run `test_issue_tracker_sync_plugin_suite`.

### Task 7: Smoke Tests, Full Offline Pytest, Docker Rebuild, Live System & Chrome CDP E2E
- [ ] Update `tests/test_frontend_smoke.py` and `verify_all_ui_functional.py` for 37 plugins + MCP/multi-scope checks.
- [ ] Run full offline pytest, rebuild Docker, run `tests/test_system_e2e_live.py`, and run Chrome CDP E2E (`is_consistent: True`).
