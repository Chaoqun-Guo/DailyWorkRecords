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
