---
description: Remediation workspace governance enforcing AGENTS.md, GEMINI.md, and REMEDIATION_SCOPE.md across Phase 0-5 without altering technology baseline or user data.
---

# Remediation Governance Rules

## 1. Governance Hierarchy
- **Global engineering & data contracts**: `AGENTS.md` at repository root governs current engineering and permissions. GEMINI.md provides historical context.
- **Remediation program scope & phase gates**: `REMEDIATION_SCOPE.md` governs all remediation work from Phase 0 through Phase 5.
- **Evidence-first rule**: Never assume implementation matches documentation (`AGENTS.md` §2, `GEMINI.md`). Always inspect actual code under `backend/`, `frontend/`, `plugins/`, `sync/`, `docker/`, and `tests/` before proposing changes or updating architecture docs.

## 2. Preserved Technology & Environment Baseline
- Keep the established stack intact: FastAPI backend, SQLite (WAL + FTS5 rebuildable indexes), authoritative UTF-8 Markdown + YAML Frontmatter files under `./worklog`, vanilla HTML/CSS/ES6+ frontend served by FastAPI, Docker Compose, and read-only `rclone` sync to WebDAV.
- Note on Python runtime: `AGENTS.md`/`GEMINI.md` cite Python/Conda, while the current repo runs `.venv` (`Makefile`) and `python:3.11-slim` (`backend/Dockerfile`). Do not forcibly rewrite build scripts or introduce unapproved frameworks, databases, or microservices without explicit user approval.

## 3. Data Safety & Uncommitted Asset Protection
- Never delete, overwrite, or migrate existing `./worklog` files, `./data` SQLite data, or remote WebDAV backups without verified backup and explicit approval.
- Never allow `worklog-sync` (`./sync`) to gain write access to `./worklog`.
- Preserve existing uncommitted working-tree changes; never run destructive git commands (`git reset --hard`, `git checkout --`, `git clean`).

## 4. Target Business Workflows (`WF-01` ~ `WF-06`)
Validate applicability and end-to-end closure across:
- `WF-01`: Capture → Inbox → Organize
- `WF-02`: Notes → Projects → Tasks → Completion
- `WF-03`: Problem → Resolution → Knowledge
- `WF-04`: Work Records → Daily / Weekly / Monthly Reports
- `WF-05`: Projects → Tasks → Timeline → Review
- `WF-06`: Global Search → Related Content → Historical Retrieval

## 5. Phased Execution Discipline
- **Phase 0**: Baseline & asset protection
- **Phase 1**: Read-only system audit
- **Phase 2**: Architecture governance
- **Phase 3**: Core business workflows
- **Phase 4**: Cross-module integration & UI consistency
- **Phase 5**: System verification & release

Every implemented change must satisfy `AGENTS.md` §5 (Business Closure), §10 (Definition of Done), and §11 (Reporting).
