---
name: system-audit
description: Execute a strict read-only Phase 0/Phase 1 system audit of DailyWorkRecords against AGENTS.md, GEMINI.md, and REMEDIATION_SCOPE.md without modifying business code, databases, or user data. Activate when the user invokes /system-audit or asks to audit the codebase, workflows, plugins, or data integrity before remediation.
---

# System Audit Workflow (Phase 1 — Read-Only)

Execute a comprehensive, evidence-grounded audit of the Personal Work & Knowledge Management System (`DailyWorkRecords`) while keeping all source code, databases, user Markdown files, and remote backups **100% untouched**.

> [!CAUTION]
> **STRICT READ-ONLY MODE**: During this workflow, NEVER modify files in `backend/`, `frontend/`, `plugins/`, `sync/`, `docker/`, `tests/`, `./worklog/`, or `./data/`. Do NOT run destructive `git` commands, DB writes, or WebDAV uploads/overwrites. Audit deliverables may ONLY be written under `docs/remediation/` (after confirming with the user if persisting to repo) or returned as structured output.

## Scope & Governance Inputs

Read before auditing:
- [AGENTS.md](../../AGENTS.md)
- [GEMINI.md](../../GEMINI.md)
- [REMEDIATION_SCOPE.md](../../REMEDIATION_SCOPE.md)
- [Governance Baseline](../../docs/remediation/GOVERNANCE_BASELINE.md)

## Audit Execution Steps

### Step 1: Phase 0 Asset & Baseline Check (Read-Only)
1. Inspect `git status -s` and `git log -n 5 --oneline` to record current commit baseline and preserve any uncommitted changes.
2. Check `./worklog` and `./data` existence and inspect top-level counts without modifying any files or SQLite state.
3. Verify technology stack baseline (`backend/requirements.txt`, `backend/Dockerfile`, `docker-compose.yml`, `sync/sync.sh`, `Makefile`) and record discrepancies against `AGENTS.md` / `GEMINI.md` (e.g. `.venv` / Docker Python vs Conda note).

### Step 2: Core Business Modules & `WF-01` ~ `WF-06` Closure Audit
Inspect real implementations in `backend/app/{routers,services,repositories,schemas}/` and `frontend/js/{pages,components}/`:
- Modules: `Dashboard`, `Inbox`, `Notes`, `Tasks`, `Projects`, `Problems`, `Reports`, `Knowledge`, `Search`, `Settings`, and read-only `Share`.
- Verify each target workflow (`WF-01` through `WF-06`) end-to-end:
  - UI interaction & error/loading/empty states (`frontend/js/`)
  - API request/response contract consistency (`routers/` vs `schemas/` vs `frontend/js/api.js`)
  - Business logic & state transitions (`services/`)
  - Markdown-first source of truth vs SQLite index sync & 16-step rebuild coverage (`repositories/`, `database.py`, `integrity_service`)

### Step 3: Microkernel Plugins & Cross-Module Integration Audit
1. Inspect `backend/app/plugins/` (`manager.py`, `sdk.py`, permissions, scheduler, Event Bus).
2. Inventory **every directory** under `plugins/` (check actual count vs `docs/系统架构与设计文档.md` and `README.md`), verifying:
   - Storage isolation (`WORKLOG_DATA_DIR/plugins/<id>` vs `./worklog`)
   - Cross-module hooks (widgets, entity actions, Event Bus, `plugin_registry`)
   - Frontend contract, error handling, confirm guards, and CSS token adherence.

### Step 4: Safety, Sync & Test Suite Audit (Read-Only Execution Allowed)
1. Audit `docker-compose.yml` + `sync/sync.sh` + `sync/filter-rules.txt` to confirm `./worklog` is mounted read-only (`:ro`) into `worklog-sync` and cannot overwrite user data.
2. Review test coverage under `tests/` (`pyproject.toml` pyramid markers); optionally run **read-only / isolated** checks (`pytest --collect-only` or isolated `tests/` suite using `tmp_path`, never touching live `./worklog` or `./data`).

### Step 5: Produce Verified Audit Report & Remediation Backlog
Compile findings strictly from observed file paths, line ranges, symbol names, and command outputs:
1. **Verified Working Baseline** vs **Doc-vs-Code Drift**
2. **`WF-01` ~ `WF-06` Closure & Gap Matrix**
3. **Architecture, Contract, Data Integrity & Plugin Risks** (prioritized `P0` / `P1` / `P2`)
4. **Proposed Phase 2 Architecture & Phase 3–5 Remediation Plan**

Wait for explicit user confirmation before transitioning out of read-only audit into Phase 2/3 changes.
