---
description: Enforces strict read-only guarantees whenever executing Phase 1 system audit or running the system-audit workflow/skill.
---

# Read-Only System Audit Guardrails

When executing `/system-audit` or any Phase 1 audit task:

1. **Zero Business Code Mutations**:
   - Do NOT create, edit, delete, or format files under `backend/`, `frontend/`, `plugins/`, `sync/`, `docker/`, `scripts/`, or `tests/`.
2. **Zero Data & Backup Mutations**:
   - Do NOT write, delete, migrate, rebuild, or reset files in `./worklog`, `./data`, SQLite databases, `.env`, or remote WebDAV targets.
   - Only use read-only inspections (`read_file`, `grep`, `ls`, `git status`, `git diff`, SQLite `SELECT` / read-only inspection, or read-only API `GET` checks if checking a live instance).
3. **Permitted Output Destination Only**:
   - Audit findings and evidence reports may ONLY be written to `docs/remediation/` (e.g., `docs/remediation/audit-report.md`) or presented directly in chat artifacts/responses.
4. **Halt Before Phase 2/3**:
   - Complete all audit verification, cite exact file paths and symbol/line evidence, and stop standalone audits with findings. An already authorized engineering workflow may then resume under AGENTS.md.
