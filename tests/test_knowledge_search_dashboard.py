from fastapi.testclient import TestClient


def test_knowledge_wikilinks_tags_search_and_dashboard(client: TestClient, auth_headers: dict[str, str]):
    proj = client.post("/api/v1/projects", headers=auth_headers, json={"name": "知识库测试项目"}).json()["data"]

    art = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={
            "type": "memory",
            "title": "SQLite WAL 架构决策",
            "content": "使用 WAL 模式提升读写并发能力。",
            "project_id": proj["id"],
            "tags": ["SQLite", "架构"],
            "reading_status": "read",
        },
    )
    assert art.status_code == 201
    art_id = art.json()["data"]["id"]

    # Record referencing [[SQLite WAL 架构决策]]
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={
            "title": "并发优化复盘",
            "content": "具体方案参考 [[SQLite WAL 架构决策]]，效果显著。",
            "project_id": proj["id"],
            "tags": ["复盘"],
        },
    )
    assert rec.status_code == 201

    # Backlinks check
    bl = client.get(f"/api/v1/knowledge/backlinks/knowledge/{art_id}", headers=auth_headers)
    assert bl.status_code == 200
    assert len(bl.json()["data"]["items"]) == 1
    assert bl.json()["data"]["items"][0]["title"] == "并发优化复盘"

    # Search FTS5 with highlight
    sr = client.get("/api/v1/search?q=WAL", headers=auth_headers)
    assert sr.status_code == 200
    items = sr.json()["data"]["items"]
    assert len(items) >= 1
    assert any("<mark>" in it["snippet"] for it in items)

    # Tag management rename & merge
    t_res = client.post("/api/v1/knowledge/tags", headers=auth_headers, json={"name": "OldTag", "color": "#112233"})
    assert t_res.status_code == 201
    tid = t_res.json()["data"]["id"]
    t_upd = client.put(f"/api/v1/knowledge/tags/{tid}", headers=auth_headers, json={"name": "NewTag"})
    assert t_upd.status_code == 200
    assert t_upd.json()["data"]["name"] == "NewTag"

    # Dashboard endpoints
    d_today = client.get("/api/v1/dashboard/today", headers=auth_headers)
    assert d_today.status_code == 200
    assert d_today.json()["data"]["summary"]["today_records"] >= 0

    d_stats = client.get("/api/v1/dashboard/stats?days=30", headers=auth_headers)
    assert d_stats.status_code == 200
    assert len(d_stats.json()["data"]["heatmap"]) == 30

    d_proj = client.get("/api/v1/dashboard/projects", headers=auth_headers)
    assert d_proj.status_code == 200

    # LLM optional graceful fallback
    llm = client.post(
        "/api/v1/knowledge/llm/assist",
        headers=auth_headers,
        json={"action": "suggest_tags", "content": "测试内容"},
    )
    assert llm.status_code == 200
    assert llm.json()["data"]["available"] is False


def test_knowledge_articles_filters_and_sorting(client: TestClient, auth_headers: dict[str, str]):
    a1 = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={
            "type": "article",
            "title": "Beta 原创精读",
            "content": "包含分布式锁分析",
            "reading_status": "reading",
            "tags": ["后端"],
        },
    ).json()["data"]
    a2 = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={
            "type": "article",
            "title": "Alpha 外部剪藏",
            "content": "包含缓存架构与一致性",
            "source_url": "https://example.com/alpha",
            "reading_status": "unread",
            "tags": ["架构"],
        },
    ).json()["data"]
    a3 = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={
            "type": "article",
            "title": "Gamma 早期笔记",
            "content": "早期索引设计记录",
            "reading_status": "read",
            "tags": ["架构", "历史"],
        },
    ).json()["data"]

    # Assign distinct created_at / updated_at values to deterministically test date filtering & sorting
    db = client.app.state.db
    with db.transaction() as conn:
        conn.execute(
            "UPDATE knowledge_articles SET created_at = ?, updated_at = ? WHERE id = ?",
            ("2026-10-05T09:00:00+08:00", "2026-12-03T18:00:00+08:00", a1["id"]),
        )
        conn.execute(
            "UPDATE knowledge_articles SET created_at = ?, updated_at = ? WHERE id = ?",
            ("2026-11-15T12:00:00+08:00", "2026-11-20T08:00:00+08:00", a2["id"]),
        )
        conn.execute(
            "UPDATE knowledge_articles SET created_at = ?, updated_at = ? WHERE id = ?",
            ("2026-09-01T10:00:00+08:00", "2026-12-05T10:00:00+08:00", a3["id"]),
        )

    # Sort by created_at ASC / DESC vs updated_at DESC / title
    c_asc = [x["title"] for x in client.get("/api/v1/knowledge/articles?type=article&sort=created_at", headers=auth_headers).json()["data"]["items"]]
    assert c_asc == ["Gamma 早期笔记", "Beta 原创精读", "Alpha 外部剪藏"]

    c_desc = [x["title"] for x in client.get("/api/v1/knowledge/articles?type=article&sort=-created_at", headers=auth_headers).json()["data"]["items"]]
    assert c_desc == ["Alpha 外部剪藏", "Beta 原创精读", "Gamma 早期笔记"]

    u_desc = [x["title"] for x in client.get("/api/v1/knowledge/articles?type=article&sort=-updated_at", headers=auth_headers).json()["data"]["items"]]
    assert u_desc == ["Gamma 早期笔记", "Beta 原创精读", "Alpha 外部剪藏"]

    t_asc = [x["title"] for x in client.get("/api/v1/knowledge/articles?type=article&sort=title", headers=auth_headers).json()["data"]["items"]]
    assert t_asc == ["Alpha 外部剪藏", "Beta 原创精读", "Gamma 早期笔记"]

    # Date range filter on created_at
    dr = client.get(
        "/api/v1/knowledge/articles?type=article&start_date=2026-10-01&end_date=2026-11-30",
        headers=auth_headers,
    ).json()["data"]["items"]
    assert {x["title"] for x in dr} == {"Beta 原创精读", "Alpha 外部剪藏"}

    # Invalid date pattern -> 422
    bad = client.get("/api/v1/knowledge/articles?start_date=2026/10/01", headers=auth_headers)
    assert bad.status_code == 422

    # Keyword q (matches content + URL) + has_source + tag
    q_res = client.get("/api/v1/knowledge/articles?type=article&q=分布式锁", headers=auth_headers).json()["data"]["items"]
    assert [x["title"] for x in q_res] == ["Beta 原创精读"]

    src_true = client.get("/api/v1/knowledge/articles?type=article&has_source=true", headers=auth_headers).json()["data"]["items"]
    assert [x["title"] for x in src_true] == ["Alpha 外部剪藏"]

    src_false = client.get("/api/v1/knowledge/articles?type=article&has_source=false", headers=auth_headers).json()["data"]["items"]
    assert {x["title"] for x in src_false} == {"Beta 原创精读", "Gamma 早期笔记"}

    tag_res = client.get("/api/v1/knowledge/articles?type=article&tag=后端", headers=auth_headers).json()["data"]["items"]
    assert [x["title"] for x in tag_res] == ["Beta 原创精读"]
