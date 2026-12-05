# V2.1 Sub-project B (Knowledge Graph, Editor Upgrade & Theme System) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement interactive global/local knowledge graph visualization (`GET /api/v1/knowledge/graph`), `[[wikilink]]` live autocomplete (`GET /api/v1/knowledge/link-suggest`), Markdown editor TOC/drag-upload/fullscreen upgrades, 3-state (`light`/`dark`/`system`) theme switching, and mobile UX polish.

**Architecture:** Extend `KnowledgeService` & `knowledge.py` router with SQLite-backed graph aggregation and cross-entity fuzzy link suggestion without duplicating Markdown bodies. On the zero-build ES6+ frontend, introduce CSS custom-property dark theme tokens + pre-paint theme initialization, upgrade `mountMarkdownEditor`, add a zero-dependency SVG force-directed `graph-view.js` component, and embed local 1-hop graph previews across knowledge/notes/problems detail views.

**Tech Stack:** Python 3.11+, FastAPI, Pydantic v2, SQLite + FTS5, pytest, HTML5/CSS3/Vanilla ES6+, SVG.

**Spec:** `docs/superpowers/specs/2026-11-30-subproject-b-design.md`

## Global Constraints

1. SQLite 不得成为正文的唯一数据源，图谱节点与双链推荐仅读取元数据与 `wikilinks` 索引表（过滤 `is_deleted = 0`）。
2. 核心流程不依赖外部 CDN 或前端打包构建工具，所有 JS/CSS 保持纯静态零构建运行。
3. 所有新增后端端点必须保持 `/api/v1/*` 统一 `{code, message, data, request_id}` 信封并要求 `require_auth` 鉴权。
4. 严格执行 TDD：新增后端逻辑前先写失败测试并运行确认失败，再写最小实现至测试通过。

---

## File Structure Map

- `backend/app/schemas/knowledge.py`: Add `GraphNode`, `GraphEdge`, `GraphStats`, `KnowledgeGraphResponse`, `LinkSuggestItem` schemas.
- `backend/app/services/knowledge_service.py`: Add `get_graph(...)` and `suggest_links(...)` methods.
- `backend/app/routers/knowledge.py`: Expose `GET /api/v1/knowledge/graph` and `GET /api/v1/knowledge/link-suggest`.
- `tests/test_knowledge_graph.py`: Unit & integration tests for graph aggregation, BFS center subgraph extraction, filtering, 404 center handling, fuzzy `link-suggest`, and index rebuild consistency.
- `frontend/css/variables.css`: Add `--color-code-bg`, `--color-accent`, `--color-heatmap-0..4`, and `:root[data-theme="dark"]` palette tokens.
- `frontend/css/components.css`: Replace hardcoded colors in `.skeleton`, `.heatmap-cell`, `mark`, and add `.graph-*` / `.toc-*` / `.wiki-suggest-*` utility styles.
- `frontend/css/markdown.css`: Replace `#f6f8fa` with `var(--color-code-bg)`, add dark-mode `.hljs` syntax rules, TOC panel, drag-drop overlay, wikilink suggestion menu, and fullscreen editor CSS.
- `frontend/css/layout.css` & `frontend/css/responsive.css`: Add topbar theme toggle styling, mobile drawer backdrop, touch target sizing, and mobile split-editor/modal adjustments.
- `frontend/index.html` & `frontend/js/app.js`: Pre-paint theme script in `<head>`, `#theme-toggle-btn` in topbar, `system`/`light`/`dark` switcher + media listener, mobile sidebar backdrop close.
- `frontend/js/markdown-editor.js`: Add `extractMarkdownHeadings` + `findActiveWikilinkQuery` pure helpers, interactive TOC sidebar, `[[` live autocomplete popup, drag-and-drop overlay upload, and fullscreen mode.
- `frontend/js/components/graph-view.js`: Zero-dependency SVG force-directed interactive graph component (global & compact local modes).
- `frontend/js/pages/knowledge.js`, `notes.js`, `problems.js`: Add `关系图谱` tab + `#/knowledge/graph?center=...` focus handling and compact 1-hop local graph previews in detail panels.
- `tests/test_frontend_smoke.py`: Extend smoke test to assert new CSS/JS modules serve HTTP 200 cleanly.

---

### Task 1: Backend Knowledge Graph & Link-Suggest APIs

**Files:**
- Modify: `backend/app/schemas/knowledge.py:1-41`
- Modify: `backend/app/services/knowledge_service.py:1-183`
- Modify: `backend/app/routers/knowledge.py:1-134`
- Create: `tests/test_knowledge_graph.py`

**Interfaces:**
- Produces:
  - `GET /api/v1/knowledge/graph?center_type=&center_id=&depth=1&project_id=&entity_type=&include_isolated=true&include_project_edges=true&limit=200`
  - `GET /api/v1/knowledge/link-suggest?q=&limit=12`

- [ ] **Step 1: Write failing tests in `tests/test_knowledge_graph.py`**

```python
from fastapi.testclient import TestClient


def test_knowledge_graph_global_and_center_subgraph(
    client: TestClient, auth_headers: dict[str, str]
):
    proj = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "GraphProject", "slug": "graph-project"},
    ).json()["data"]

    target_art = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={
            "type": "memory",
            "title": "Core Architecture",
            "content": "基础架构原则",
            "project_id": proj["id"],
        },
    ).json()["data"]

    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={
            "title": "Design Review Note",
            "content": "参考 [[Core Architecture]] 设计",
            "project_id": proj["id"],
        },
    ).json()["data"]

    iso = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"type": "article", "title": "Isolated Note", "content": "无关联"},
    ).json()["data"]

    # Global graph includes all 4 nodes + wikilink + project edges
    g = client.get("/api/v1/knowledge/graph", headers=auth_headers)
    assert g.status_code == 200
    data = g.json()["data"]
    node_ids = {n["id"] for n in data["nodes"]}
    assert f"knowledge:{target_art['id']}" in node_ids
    assert f"record:{rec['id']}" in node_ids
    assert f"project:{proj['id']}" in node_ids
    assert f"knowledge:{iso['id']}" in node_ids
    assert any(
        e["source"] == f"record:{rec['id']}"
        and e["target"] == f"knowledge:{target_art['id']}"
        and e["kind"] == "wikilink"
        for e in data["edges"]
    )
    assert data["stats"]["isolated_count"] >= 1

    # Exclude isolated nodes
    g_conn = client.get(
        "/api/v1/knowledge/graph?include_isolated=false", headers=auth_headers
    ).json()["data"]
    assert f"knowledge:{iso['id']}" not in {n["id"] for n in g_conn["nodes"]}

    # Center subgraph (depth=1 around record excludes isolated note)
    sub = client.get(
        f"/api/v1/knowledge/graph?center_type=record&center_id={rec['id']}&depth=1",
        headers=auth_headers,
    )
    assert sub.status_code == 200
    sub_ids = {n["id"] for n in sub.json()["data"]["nodes"]}
    assert f"record:{rec['id']}" in sub_ids
    assert f"knowledge:{target_art['id']}" in sub_ids
    assert f"knowledge:{iso['id']}" not in sub_ids


def test_knowledge_graph_missing_center_returns_404(
    client: TestClient, auth_headers: dict[str, str]
):
    resp = client.get(
        "/api/v1/knowledge/graph?center_type=knowledge&center_id=non-existent",
        headers=auth_headers,
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == "E-2001"


def test_knowledge_link_suggest_and_excludes_deleted(
    client: TestClient, auth_headers: dict[str, str]
):
    a1 = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"type": "article", "title": "Docker Compose Networking", "content": "ok"},
    ).json()["data"]
    a2 = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"type": "article", "title": "Docker Deleted Draft", "content": "del"},
    ).json()["data"]
    client.delete(f"/api/v1/knowledge/articles/{a2['id']}", headers=auth_headers)

    res = client.get("/api/v1/knowledge/link-suggest?q=Docker", headers=auth_headers)
    assert res.status_code == 200
    items = res.json()["data"]["items"]
    titles = [it["title"] for it in items]
    assert "Docker Compose Networking" in titles
    assert "Docker Deleted Draft" not in titles
    assert items[0]["entity_id"] == a1["id"]

    # Survives full 16-step rebuild
    rb = client.post("/api/v1/backup/rebuild-index", headers=auth_headers)
    assert rb.status_code == 200
    res2 = client.get("/api/v1/knowledge/link-suggest?q=Docker", headers=auth_headers)
    assert "Docker Compose Networking" in [it["title"] for it in res2.json()["data"]["items"]]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_knowledge_graph.py -v`
Expected: FAIL (404 Not Found for `/api/v1/knowledge/graph` and `/api/v1/knowledge/link-suggest`)

- [ ] **Step 3: Add Pydantic schemas in `backend/app/schemas/knowledge.py`**

Append to `backend/app/schemas/knowledge.py`:

```python
EntityNodeType = Literal["record", "knowledge", "problem", "project"]


class GraphNode(BaseModel):
    id: str
    entity_type: EntityNodeType
    entity_id: str
    title: str
    subtitle: str = ""
    project_id: str | None = None
    degree: int = 0


class GraphEdge(BaseModel):
    source: str
    target: str
    kind: Literal["wikilink", "project"]


class GraphStats(BaseModel):
    total_nodes: int
    total_edges: int
    isolated_count: int
    truncated: bool = False


class KnowledgeGraphResponse(BaseModel):
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    stats: GraphStats


class LinkSuggestItem(BaseModel):
    entity_type: EntityNodeType
    entity_id: str
    title: str
    subtitle: str = ""
    insert_text: str
```

- [ ] **Step 4: Implement `get_graph` and `suggest_links` in `backend/app/services/knowledge_service.py`**

Read lines 120-183 of `backend/app/services/knowledge_service.py` before editing, then add `get_graph(...)` and `suggest_links(...)` on `KnowledgeService` covering:
- Active nodes from `projects`, `knowledge_articles`, `records`, `problems` (`is_deleted = 0`)
- Resolved `wikilinks` edges (deduplicated) + optional `project` membership edges
- Optional BFS subgraph extraction when `center_type` and `center_id` are supplied (raising `AppError("E-2001", "中心节点不存在", status_code=404)` when missing)
- Filtering by `project_id`, `entity_type`, `include_isolated`, and `limit`
- Fuzzy cross-entity `LIKE` search for `suggest_links(q, limit)` ordering prefix matches first then `updated_at DESC`.

- [ ] **Step 5: Expose `/graph` and `/link-suggest` in `backend/app/routers/knowledge.py`**

Add routes:

```python
@router.get("/graph")
def get_knowledge_graph(
    request: Request,
    center_type: str | None = Query(default=None, pattern="^(record|knowledge|problem|project)$"),
    center_id: str | None = None,
    depth: int = Query(default=1, ge=1, le=2),
    project_id: str | None = None,
    entity_type: str | None = None,
    include_isolated: bool = True,
    include_project_edges: bool = True,
    limit: int = Query(default=200, ge=1, le=500),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(
        _svc(request, db).get_graph(
            center_type=center_type,
            center_id=center_id,
            depth=depth,
            project_id=project_id,
            entity_type=entity_type,
            include_isolated=include_isolated,
            include_project_edges=include_project_edges,
            limit=limit,
        )
    )


@router.get("/link-suggest")
def suggest_wikilinks(
    request: Request,
    q: str = Query(default="", max_length=100),
    limit: int = Query(default=12, ge=1, le=30),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response({"items": _svc(request, db).suggest_links(q=q, limit=limit)})
```

- [ ] **Step 6: Run tests to verify Task 1 passes**

Run: `.venv/bin/pytest tests/test_knowledge_graph.py tests/test_knowledge_search_dashboard.py -v`
Expected: PASS (all cases green)

---

### Task 2: Three-State Theme System & Mobile Responsive Polish

**Files:**
- Modify: `frontend/css/variables.css:1-42`
- Modify: `frontend/css/components.css:350-475`
- Modify: `frontend/css/markdown.css:1-139`
- Modify: `frontend/css/layout.css:68-178`
- Modify: `frontend/css/responsive.css:1-95`
- Modify: `frontend/index.html:1-50`
- Modify: `frontend/js/app.js:150-277`

- [ ] **Step 1: Extend CSS tokens & dark theme palette in `frontend/css/variables.css`**

Add `--color-accent: #8b5cf6`, `--color-accent-soft: #f5f3ff`, `--color-code-bg: #f6f8fa`, `--color-heatmap-0..4`, and `:root[data-theme="dark"]` redefining surfaces (`--color-bg: #0f172a`, `--color-bg-secondary: #1e293b`, `--color-bg-muted: #334155`), text (`#f1f5f9`, `#cbd5e1`, `#94a3b8`), borders (`#334155`), soft badges, shadows, `--color-code-bg: #1e293b`, and `--color-heatmap-0..4`.

- [ ] **Step 2: Remove hardcoded colors & add dark syntax/component rules**

Update `frontend/css/components.css` (`.skeleton`, `.heatmap-cell`, `mark`) to use CSS variables, and update `frontend/css/markdown.css` (`.markdown-body pre` -> `var(--color-code-bg)`, plus `[data-theme="dark"] .hljs-*` rules so highlighted code blocks look crisp in dark mode). Add `.sidebar-backdrop` and responsive mobile tweaks (`max-height: 90dvh`, touch button `min-height: 36px`, `.md-toolbar` mobile scrolling) in `layout.css` and `responsive.css`.

- [ ] **Step 3: Add pre-paint theme script & 3-state toggle in `index.html` and `app.js`**

Read lines 150-277 of `frontend/js/app.js` before editing. Add inline pre-paint script in `frontend/index.html` `<head>` resolving `localStorage.getItem("worklog_theme") || "system"`, `#theme-toggle-btn` in `#topbar`, `applyTheme(mode)` + `cycleTheme()` + `matchMedia("(prefers-color-scheme: dark)")` listener + mobile sidebar backdrop click-to-close in `frontend/js/app.js`.

- [ ] **Step 4: Verify JS syntax and static tests**

Run: `find frontend/js -name '*.js' -exec node --check {} + && .venv/bin/pytest tests/test_frontend_smoke.py -v`
Expected: PASS

---

### Task 3: Markdown Editor Enhancements (TOC, `[[` Autocomplete, Drag-Drop Upload, Fullscreen)

**Files:**
- Modify: `frontend/js/markdown-editor.js:1-192`
- Modify: `frontend/css/markdown.css`
- Modify: `frontend/css/responsive.css`

**Interfaces:**
- Produces:
  - Exported pure helpers `extractMarkdownHeadings(markdown: string)` and `findActiveWikilinkQuery(textBeforeCursor: string)` for unit testing.
  - Upgraded `mountMarkdownEditor(container, options)` with TOC toggle, `[[` live suggest popover, drag-and-drop overlay, and fullscreen mode.

- [ ] **Step 1: Add unit test script check for pure Markdown editor helpers**

Write pure helper functions:
- `extractMarkdownHeadings(text)` skipping ```` ``` ```` / `~~~` fenced blocks and returning `{ level, text, lineIndex, headingIndex }[]` for `H1`–`H4`.
- `findActiveWikilinkQuery(beforeCursor)` returning `{ startOffset, query } | null` when cursor is inside unclosed `[[...` on current line.

- [ ] **Step 2: Implement upgraded `frontend/js/markdown-editor.js` and editor styles in `markdown.css`**

Implement:
- Toolbar buttons: `📑 大纲` (`data-role="toc-btn"`) and `⛶ 全屏` (`data-role="fs-btn"`).
- Collapsible TOC aside inside `.md-body` listing headings; clicking jumps preview heading (`scrollIntoView`) or selects/scrolls textarea line.
- Live `[[` autocomplete menu inside `.md-editor`: debounced `150ms` call to `api.get(\`/knowledge/link-suggest?q=...\`)`, keyboard `ArrowDown`/`ArrowUp`/`Enter`/`Tab`/`Escape` handling, clicking/selecting replaces unclosed `[[query` with `[[title]]`.
- Drag-and-drop overlay (`.md-dropzone`) on `.md-editor` triggering existing `handleFileUpload(file)`.
- Fullscreen toggle `.md-editor--fullscreen` (`Escape` exits fullscreen when suggest popup is closed).

- [ ] **Step 3: Verify helper behavior and JS syntax**

Run via `node --input-type=module` (checking pure functions `extractMarkdownHeadings` and `findActiveWikilinkQuery` without DOM) + `find frontend/js -name '*.js' -exec node --check {} +`.
Expected: exit code 0 with expected headings & wikilink match assertions passing.

---

### Task 4: Interactive SVG Knowledge Graph Component & Page Integrations

**Files:**
- Create: `frontend/js/components/graph-view.js`
- Modify: `frontend/css/components.css`
- Modify: `frontend/js/pages/knowledge.js:1-436`
- Modify: `frontend/js/pages/notes.js:540-590`
- Modify: `frontend/js/pages/problems.js:170-210`
- Modify: `tests/test_frontend_smoke.py`

**Interfaces:**
- Consumes: `GET /api/v1/knowledge/graph`
- Produces: `renderKnowledgeGraph(container, { centerType, centerId, depth, compact, onNavigate })`

- [ ] **Step 1: Create `frontend/js/components/graph-view.js`**

Implement zero-dependency SVG force-directed graph view:
- Toolbar (hidden or compact in `compact: true` local mode): entity type filter, project filter, isolated-node toggle, project-edge toggle, node keyword filter highlight, zoom in/out/reset/re-layout buttons, legend (`knowledge`/`record`/`problem`/`project`).
- Spring-repulsion layout converging cleanly; pan & wheel zoom on SVG canvas; individual node drag; hover highlights node + 1-hop neighbors & edges; click selects node into side info card (`entityHref` link +「设为中心聚焦」button); double-click navigates via `window.location.hash`.

- [ ] **Step 2: Integrate Global `关系图谱` Tab & Local 1-Hop Graph Previews**

- In `frontend/js/pages/knowledge.js`:
  - Support `#/knowledge/graph` (`param === "graph"`) and `?center=type:id` query param.
  - Add `<button class="tab-btn" data-ktab="graph">关系图谱</button>`.
  - Render compact 1-hop preview inside `openArticleDetail`.
- In `frontend/js/pages/notes.js` & `problems.js`:
  - Add collapsible/compact「关系图谱预览（1 跳）」block below backlinks with「在全局图谱中查看」link to `#/knowledge/graph?center=<type>:<id>`.

- [ ] **Step 3: Update `tests/test_frontend_smoke.py`, run full verification & deploy**

- Verify `graph-view.js` and all ES imports resolve HTTP 200 in `tests/test_frontend_smoke.py`.
- Run: `find frontend/js -name '*.js' -exec node --check {} + && .venv/bin/pytest tests/ -v`
- Rebuild and verify Docker Compose (`docker compose up -d --build && docker compose ps`) and smoke-check `/api/v1/knowledge/graph`, `/api/v1/knowledge/link-suggest`, `/js/components/graph-view.js` on `http://localhost:8080`.
