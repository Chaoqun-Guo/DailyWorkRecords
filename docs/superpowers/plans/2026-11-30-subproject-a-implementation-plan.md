# V2.1 Sub-project A (DeepSeek AI & RAG Productivity) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver multi-turn Markdown-grounded RAG Q&A (`POST /api/v1/knowledge/rag-ask`), non-destructive report AI polish preview (`POST /api/v1/reports/{id}/ai-polish`), and problem root-cause/action-item AI suggestions (`POST /api/v1/problems/{id}/ai-suggest`) with zero-key graceful degradation and full frontend integration.

**Architecture:** Refactor `LLMService` around a unified `chat()` + `parse_json_object()` core preserving existing `suggest_tags` / `summarize` contracts. Retrieve candidate IDs via SQLite FTS5/SearchRepo, load true Markdown excerpts from disk via `MarkdownRepo`, and expose read-only preview endpoints for reports and problems so Appendix B constraints (no SQLite body duplication, no overwriting edited reports, zero core LLM lock-in) stay intact.

**Tech Stack:** Python 3.11+, FastAPI, Pydantic v2, SQLite + FTS5, httpx, pytest, Vanilla ES6+, CSS3.

**Spec:** `docs/superpowers/specs/2026-11-30-subproject-a-design.md`

## Global Constraints

1. 核心功能不得依赖外部 LLM 服务；当 `LLM_API_KEY` 为空或请求超时/报错时必须优雅降级（HTTP 200，`available: false`）。
2. SQLite 只存元数据与可重建索引；RAG 上下文正文从磁盘 Markdown 文件读取（`MarkdownRepo`）。
3. 报告 AI 润色预览接口绝不修改任何原始工作记录，也不直接覆写磁盘或人工编辑版本。
4. 全部新增接口挂载于 `/api/v1/*`，要求 `require_auth` 并返回统一 `{code, message, data, request_id}` 信封。
5. 严格执行 TDD：后端任务先写失败测试并运行确认 RED，再写实现至 GREEN。

---

## File Structure Map

- `backend/app/services/llm_service.py`: Add `LLMService.chat(...)` and `parse_json_object(...)`, refactor `assist()` onto `chat()`.
- `backend/app/schemas/knowledge.py`: Add `RagMessage` and `RagAskRequest`.
- `backend/app/schemas/report.py`: Add `ReportPolishRequest`.
- `backend/app/services/rag_service.py`: Implement `RagService.ask(...)` (multi-stage FTS5/SearchRepo retrieval, disk Markdown excerpt loading, citation formatting, DeepSeek Q&A, offline degradation).
- `backend/app/routers/knowledge.py`: Add `POST /api/v1/knowledge/rag-ask`.
- `backend/app/services/report_service.py` & `backend/app/routers/reports.py`: Add `ReportService.ai_polish(...)` and `POST /api/v1/reports/{report_id}/ai-polish`.
- `backend/app/services/problem_service.py` & `backend/app/routers/problems.py`: Add `ProblemService.ai_suggest(...)` and `POST /api/v1/problems/{problem_id}/ai-suggest`.
- `tests/test_ai_subproject_a.py`: Comprehensive TDD unit & integration tests (chat refactor, offline degradation, RAG multi-keyword recall + soft-delete exclusion + mocked DeepSeek citations, non-destructive report polish preview, problem context + JSON parsing).
- `frontend/js/pages/search.js`, `reports.js`, `problems.js`, `frontend/css/components.css`: Integrate AI Q&A panel (preserving `#sr-q` for `Ctrl+K`), Report AI polish comparison modal, and Problem AI root-cause/action-item append controls.

---

### Task 1: Unified `LLMService.chat` & `parse_json_object` + Request Schemas

**Files:**
- Modify: `backend/app/services/llm_service.py:1-87`
- Modify: `backend/app/schemas/knowledge.py`
- Modify: `backend/app/schemas/report.py:1-23`
- Create: `tests/test_ai_subproject_a.py`

**Interfaces:**
- Produces:
  - `LLMService.chat(messages, *, temperature=0.3, timeout=25.0, max_tokens=None) -> dict[str, Any]` returning `{"available": bool, "content": str | None, "message": str}`
  - `parse_json_object(text: str) -> dict[str, Any] | None`
  - `RagMessage`, `RagAskRequest` (`schemas/knowledge.py`), `ReportPolishRequest` (`schemas/report.py`)

- [ ] **Step 1: Write failing unit tests for `LLMService.chat` and `parse_json_object` in `tests/test_ai_subproject_a.py`**

```python
from app.config import Settings
from app.services.llm_service import LLMService, parse_json_object


def test_llm_chat_offline_fallback_and_json_parser():
    svc = LLMService(Settings(LLM_API_KEY=""))
    res = svc.chat([{"role": "user", "content": "hello"}])
    assert res["available"] is False
    assert res["content"] is None
    assert "LLM_API_KEY" in res["message"]

    assert parse_json_object('```json\n{"a": [1, 2], "b": "ok"}\n```') == {"a": [1, 2], "b": "ok"}
    assert parse_json_object("prefix {\"x\": 1} suffix") == {"x": 1}
    assert parse_json_object("not json at all") is None
```

- [ ] **Step 2: Run test to verify RED**

Run: `.venv/bin/pytest tests/test_ai_subproject_a.py -v`
Expected: FAIL (`ImportError: cannot import name 'parse_json_object'`)

- [ ] **Step 3: Implement `chat()`, `parse_json_object()`, and schemas**

Update `backend/app/services/llm_service.py` to implement `parse_json_object()` and `LLMService.chat()`, refactoring `LLMService.assist()` to call `self.chat(...)`. Add `RagMessage` + `RagAskRequest` to `backend/app/schemas/knowledge.py` and `ReportPolishRequest` to `backend/app/schemas/report.py`.

- [ ] **Step 4: Run tests to verify GREEN**

Run: `.venv/bin/pytest tests/test_ai_subproject_a.py tests/test_reports_search_and_llm.py -v`
Expected: PASS

---

### Task 2: Backend Personal Knowledge RAG Q&A (`POST /api/v1/knowledge/rag-ask`)

**Files:**
- Create: `backend/app/services/rag_service.py`
- Modify: `backend/app/routers/knowledge.py`
- Modify: `tests/test_ai_subproject_a.py`

**Interfaces:**
- Consumes: `LLMService.chat`, `SearchRepo.search_all`, `MarkdownRepo.read_entity`, `RagAskRequest`
- Produces: `RagService.ask(req: RagAskRequest) -> dict[str, Any]`, route `POST /api/v1/knowledge/rag-ask`

- [ ] **Step 1: Add failing RAG tests in `tests/test_ai_subproject_a.py`**

Test offline degradation (returns `available=False` + non-empty matched citations & excerpt fallback), keyword fallback splitting (question containing multiple terms retrieves records whose content comes from disk Markdown), soft-deleted article exclusion, and mocked `httpx.post` verifying multi-turn history forwarding + `[1]` citations payload.

- [ ] **Step 2: Run test to verify RED**

Run: `.venv/bin/pytest tests/test_ai_subproject_a.py -v`
Expected: FAIL (404 Not Found for `/api/v1/knowledge/rag-ask`)

- [ ] **Step 3: Implement `backend/app/services/rag_service.py` and route in `backend/app/routers/knowledge.py`**

Implement:
- `db.rebuilding` guard raising `AppError("E-5003", "索引重建中，请稍后重试", status_code=503)`.
- Multi-stage search (`SearchRepo.search_all` on full question, then token keyword fallback merging/ranking by match score + `updated_at DESC`, slicing `top_k`).
- Load real Markdown content from disk using entity table `file_path` + `MarkdownRepo.read_entity(...)` (capped ~900 chars/doc, ~5500 chars total), assemble `[1]..[N]` prompt + last 6 history messages (max 1000 chars each).
- Return `{ available, answer, citations, message }` with informative offline excerpt summary when LLM unavailable.

- [ ] **Step 4: Run tests to verify GREEN**

Run: `.venv/bin/pytest tests/test_ai_subproject_a.py -v`
Expected: PASS

---

### Task 3: Backend Report AI Polish & Problem AI Suggest Endpoints

**Files:**
- Modify: `backend/app/services/report_service.py`
- Modify: `backend/app/routers/reports.py`
- Modify: `backend/app/services/problem_service.py`
- Modify: `backend/app/routers/problems.py`
- Modify: `tests/test_ai_subproject_a.py`

**Interfaces:**
- Consumes: `LLMService.chat`, `parse_json_object`, `ReportPolishRequest`
- Produces:
  - `POST /api/v1/reports/{report_id}/ai-polish`
  - `POST /api/v1/problems/{problem_id}/ai-suggest`

- [ ] **Step 1: Add failing tests for `ai-polish` and `ai-suggest` in `tests/test_ai_subproject_a.py`**

Test:
- `/reports/{id}/ai-polish` returns `404 E-2001` when missing; offline fallback preserves `original_content` & leaves DB `status`/`version` and disk `.md` file completely untouched (including manually edited reports); mocked LLM call returns polished markdown without mutating disk/DB.
- `/problems/{id}/ai-suggest` returns `404 E-2001` when missing; offline fallback returns checklist arrays (`root_cause_suggestions`, `action_items`, `summary_markdown`); mocked LLM call includes related records + resolved project problem context and parses structured JSON cleanly.

- [ ] **Step 2: Run test to verify RED**

Run: `.venv/bin/pytest tests/test_ai_subproject_a.py -v`
Expected: FAIL (404 Not Found for new endpoints)

- [ ] **Step 3: Implement `ReportService.ai_polish`, `ProblemService.ai_suggest`, and routes**

Implement read-only preview + prompt builders and mount routes in `backend/app/routers/reports.py` and `backend/app/routers/problems.py`.

- [ ] **Step 4: Run tests to verify GREEN**

Run: `.venv/bin/pytest tests/test_ai_subproject_a.py tests/test_reports.py tests/test_problems.py -v`
Expected: PASS

---

### Task 4: Frontend AI Integrations (`search.js`, `reports.js`, `problems.js`) & Live Deployment

**Files:**
- Modify: `frontend/css/components.css`
- Modify: `frontend/js/pages/search.js`
- Modify: `frontend/js/pages/reports.js`
- Modify: `frontend/js/pages/problems.js`
- Modify: `tests/test_frontend_smoke.py`

- [ ] **Step 1: Add AI UI utility styles in `frontend/css/components.css`**

Add `.rag-panel`, `.rag-messages`, `.rag-msg`, `.rag-citations`, `.polish-compare`, and `.ai-suggest-box` styles using `--color-*` theme variables (supporting both light and dark themes cleanly and stacking vertically on `<= 768px`).

- [ ] **Step 2: Integrate RAG Q&A panel in `frontend/js/pages/search.js`**

Preserve `#sr-q` visibility and `Ctrl+K` focus behavior. Add collapsible/tabbed `"🤖 AI 知识问答"` section with multi-turn chat history, project/type scope selectors, `Ctrl+Enter` / send button, `renderSafeMarkdown` response rendering, offline fallback banner when `res.available === false`, clickable `entityHref` citation chips, and `"清空对话"` button.

- [ ] **Step 3: Integrate AI Polish comparison modal in `frontend/js/pages/reports.js`**

Add style `<select id="rd-polish-style">` (`concise` / `executive` / `technical`) and `"✨ AI 润色"` button in report detail toolbar. On click, call `POST /reports/${rep.id}/ai-polish`, open side-by-side comparison modal (`原稿` vs `AI 润色预览`), and wire:
- `"填入编辑器微调"`: switches `editMode = true`, loads polished text into `mountMarkdownEditor` without immediately writing disk.
- `"直接存为新版本"`: calls `PUT /reports/${rep.id}` saving a new version (preserving historical snapshots).
- `"复制结果"`: `copyToClipboard`.

- [ ] **Step 4: Integrate AI Root-Cause & Action-Item Suggestions in `frontend/js/pages/problems.js`**

Add `"🤖 AI 分析建议"` button in problem detail view. On click, call `POST /problems/${id}/ai-suggest`, display root-cause hypotheses & action items in a modal/card, and provide one-click `"追加到原因分析"` (`#pd-cause`) and `"追加到解决方案"` (`#pd-sol`) buttons (appending formatted bullet items cleanly without overwriting existing user text).

- [ ] **Step 5: Update `tests/test_frontend_smoke.py`, verify, rebuild Docker & run live DeepSeek smoke tests**

- Add assertions in `tests/test_frontend_smoke.py` verifying `search.js` contains `rag-ask`, `reports.js` contains `ai-polish`, `problems.js` contains `ai-suggest`.
- Run `find frontend/js -name '*.js' -exec node --check {} + && .venv/bin/pytest tests/ -v`.
- Rebuild `backend` container (`docker compose up -d --build backend`) and test live DeepSeek responses against `http://localhost:8080`.
