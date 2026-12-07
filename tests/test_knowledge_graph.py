from fastapi.testclient import TestClient


def _create_project(client: TestClient, auth_headers: dict[str, str], name: str) -> dict:
    resp = client.post("/api/v1/projects", headers=auth_headers, json={"name": name})
    assert resp.status_code == 201
    return resp.json()["data"]


def _create_article(
    client: TestClient,
    auth_headers: dict[str, str],
    title: str,
    content: str = "",
    project_id: str | None = None,
    art_type: str = "article",
) -> dict:
    resp = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={
            "type": art_type,
            "title": title,
            "content": content,
            "project_id": project_id,
        },
    )
    assert resp.status_code == 201
    return resp.json()["data"]


def _create_record(
    client: TestClient,
    auth_headers: dict[str, str],
    title: str,
    content: str = "",
    project_id: str | None = None,
) -> dict:
    resp = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={
            "title": title,
            "content": content,
            "project_id": project_id,
        },
    )
    assert resp.status_code == 201
    return resp.json()["data"]


def _create_problem(
    client: TestClient,
    auth_headers: dict[str, str],
    title: str,
    phenomenon: str = "",
    project_id: str | None = None,
) -> dict:
    resp = client.post(
        "/api/v1/problems",
        headers=auth_headers,
        json={
            "title": title,
            "phenomenon": phenomenon,
            "project_id": project_id,
        },
    )
    assert resp.status_code == 201
    return resp.json()["data"]


def test_knowledge_graph_global_filters_and_subgraph(
    client: TestClient, auth_headers: dict[str, str]
):
    proj_a = _create_project(client, auth_headers, "图谱测试项目A")
    proj_b = _create_project(client, auth_headers, "孤立项目B")

    art1 = _create_article(
        client,
        auth_headers,
        title="SQLite WAL 指南",
        content="基础原理说明。",
        project_id=proj_a["id"],
        art_type="memory",
    )
    rec1 = _create_record(
        client,
        auth_headers,
        title="并发压测日志",
        content="参考 [[SQLite WAL 指南]] 进行调优。",
        project_id=proj_a["id"],
    )
    prob1 = _create_problem(
        client,
        auth_headers,
        title="数据库锁冲突",
        phenomenon="关联分析见 [[并发压测日志]]。",
        project_id=None,
    )
    # Record with empty title to verify fallback title, plus isolated article
    rec_untitled = _create_record(
        client,
        auth_headers,
        title="",
        content="无标题孤立工作记录",
        project_id=None,
    )
    art_isolated = _create_article(
        client,
        auth_headers,
        title="完全孤立文档",
        content="没有任何连接。",
        project_id=None,
    )

    # 1. Global graph
    g_resp = client.get("/api/v1/knowledge/graph", headers=auth_headers)
    assert g_resp.status_code == 200
    g_data = g_resp.json()["data"]

    nodes_by_id = {n["id"]: n for n in g_data["nodes"]}
    assert f"project:{proj_a['id']}" in nodes_by_id
    assert f"project:{proj_b['id']}" in nodes_by_id
    assert f"knowledge:{art1['id']}" in nodes_by_id
    assert f"record:{rec1['id']}" in nodes_by_id
    assert f"problem:{prob1['id']}" in nodes_by_id
    assert f"record:{rec_untitled['id']}" in nodes_by_id
    assert f"knowledge:{art_isolated['id']}" in nodes_by_id
    assert nodes_by_id[f"record:{rec_untitled['id']}"]["title"].startswith("工作记录 (")

    edges_set = {(e["source"], e["target"], e["kind"]) for e in g_data["edges"]}
    assert (f"record:{rec1['id']}", f"knowledge:{art1['id']}", "wikilink") in edges_set
    assert (f"problem:{prob1['id']}", f"record:{rec1['id']}", "wikilink") in edges_set
    assert (f"knowledge:{art1['id']}", f"project:{proj_a['id']}", "project") in edges_set
    assert (f"record:{rec1['id']}", f"project:{proj_a['id']}", "project") in edges_set

    stats = g_data["stats"]
    assert stats["total_nodes"] == len(g_data["nodes"])
    assert stats["total_edges"] == len(g_data["edges"])
    assert stats["isolated_count"] == 3  # proj_b, rec_untitled, art_isolated
    assert stats["truncated"] is False

    # 2. include_isolated=false hides isolated nodes
    no_iso_resp = client.get(
        "/api/v1/knowledge/graph?include_isolated=false", headers=auth_headers
    )
    assert no_iso_resp.status_code == 200
    no_iso_ids = {n["id"] for n in no_iso_resp.json()["data"]["nodes"]}
    assert f"project:{proj_b['id']}" not in no_iso_ids
    assert f"record:{rec_untitled['id']}" not in no_iso_ids
    assert f"knowledge:{art_isolated['id']}" not in no_iso_ids
    assert f"knowledge:{art1['id']}" in no_iso_ids
    assert no_iso_resp.json()["data"]["stats"]["isolated_count"] == 0

    # 3. Center depth=1 subgraph around art1:
    # Direct neighbors of art1 are rec1 (wikilink) and proj_a (project edge).
    # prob1 is 2 hops away (prob1 -> rec1 -> art1), so excluded at depth=1.
    sub_resp = client.get(
        f"/api/v1/knowledge/graph?center_type=knowledge&center_id={art1['id']}&depth=1",
        headers=auth_headers,
    )
    assert sub_resp.status_code == 200
    sub_ids = {n["id"] for n in sub_resp.json()["data"]["nodes"]}
    assert sub_ids == {
        f"knowledge:{art1['id']}",
        f"record:{rec1['id']}",
        f"project:{proj_a['id']}",
    }

    # 3b. Center depth=2 subgraph around art1 reaches prob1 across 2 hops (prob1 -> rec1 -> art1)
    sub2_resp = client.get(
        f"/api/v1/knowledge/graph?center_type=knowledge&center_id={art1['id']}&depth=2",
        headers=auth_headers,
    )
    assert sub2_resp.status_code == 200
    sub2_ids = {n["id"] for n in sub2_resp.json()["data"]["nodes"]}
    assert sub2_ids == {
        f"knowledge:{art1['id']}",
        f"record:{rec1['id']}",
        f"project:{proj_a['id']}",
        f"problem:{prob1['id']}",
    }

    # 4. project_id + entity_type + include_project_edges=false
    proj_filter_resp = client.get(
        f"/api/v1/knowledge/graph?project_id={proj_a['id']}&entity_type=knowledge,record&include_project_edges=false",
        headers=auth_headers,
    )
    assert proj_filter_resp.status_code == 200
    pf_data = proj_filter_resp.json()["data"]
    pf_ids = {n["id"] for n in pf_data["nodes"]}
    assert f"knowledge:{art1['id']}" in pf_ids
    assert f"record:{rec1['id']}" in pf_ids
    assert f"problem:{prob1['id']}" not in pf_ids
    assert all(e["kind"] == "wikilink" for e in pf_data["edges"])

    # 5. limit truncation
    lim_resp = client.get("/api/v1/knowledge/graph?limit=2", headers=auth_headers)
    assert lim_resp.status_code == 200
    lim_data = lim_resp.json()["data"]
    assert len(lim_data["nodes"]) == 2
    assert lim_data["stats"]["truncated"] is True


def test_knowledge_graph_missing_center_returns_404(
    client: TestClient, auth_headers: dict[str, str]
):
    resp = client.get(
        "/api/v1/knowledge/graph?center_type=knowledge&center_id=non-existent-id",
        headers=auth_headers,
    )
    assert resp.status_code == 404
    body = resp.json()
    assert body["code"] == "E-2001"


def test_knowledge_graph_partial_or_empty_center_returns_400(
    client: TestClient, auth_headers: dict[str, str]
):
    for query in (
        "center_type=knowledge",
        "center_type=knowledge&center_id=",
        "center_type=knowledge&center_id=%20",
        "center_id=some-id",
    ):
        resp = client.get(f"/api/v1/knowledge/graph?{query}", headers=auth_headers)
        assert resp.status_code == 400
        assert resp.json()["code"] == "E-3001"


def test_link_suggest_fuzzy_soft_delete_and_rebuild_index(
    client: TestClient, auth_headers: dict[str, str]
):
    proj = _create_project(client, auth_headers, "SQLite 索引项目")
    art_prefix = _create_article(
        client,
        auth_headers,
        title="SQLite FTS5 优化",
        content="全文检索细节。",
        project_id=proj["id"],
    )
    art_contains = _create_article(
        client,
        auth_headers,
        title="深入理解 SQLite WAL",
        content="引用 [[SQLite FTS5 优化]]。",
        project_id=proj["id"],
    )
    art_deleted = _create_article(
        client,
        auth_headers,
        title="SQLite 废弃草稿",
        content="即将删除。",
    )

    # Soft delete art_deleted
    del_resp = client.delete(
        f"/api/v1/knowledge/articles/{art_deleted['id']}", headers=auth_headers
    )
    assert del_resp.status_code == 200

    # Empty query returns active items and excludes soft-deleted ones
    empty_resp = client.get("/api/v1/knowledge/link-suggest?q=", headers=auth_headers)
    assert empty_resp.status_code == 200
    empty_titles = [it["title"] for it in empty_resp.json()["data"]["items"]]
    assert "SQLite FTS5 优化" in empty_titles
    assert "SQLite 索引项目" in empty_titles
    assert "深入理解 SQLite WAL" in empty_titles
    assert "SQLite 废弃草稿" not in empty_titles

    # Fuzzy query "sqlite" (case-insensitive)
    s_resp = client.get("/api/v1/knowledge/link-suggest?q=sqlite", headers=auth_headers)
    assert s_resp.status_code == 200
    items = s_resp.json()["data"]["items"]
    titles = [it["title"] for it in items]

    assert "SQLite 废弃草稿" not in titles
    assert "SQLite FTS5 优化" in titles
    assert "SQLite 索引项目" in titles
    assert "深入理解 SQLite WAL" in titles

    # Prefix matches rank before non-prefix matches
    idx_prefix = titles.index("SQLite FTS5 优化")
    idx_contains = titles.index("深入理解 SQLite WAL")
    assert idx_prefix < idx_contains

    # Verify item schema fields
    first_item = items[idx_prefix]
    assert first_item["entity_type"] == "knowledge"
    assert first_item["entity_id"] == art_prefix["id"]
    assert first_item["insert_text"] == "SQLite FTS5 优化"
    assert "subtitle" in first_item

    # Wildcard characters should be escaped, not match arbitrary titles
    wild_resp = client.get("/api/v1/knowledge/link-suggest?q=%25", headers=auth_headers)
    assert wild_resp.status_code == 200
    assert wild_resp.json()["data"]["items"] == []

    # Rebuild index and verify both link-suggest and graph survive
    reb_resp = client.post("/api/v1/backup/rebuild-index", headers=auth_headers)
    assert reb_resp.status_code == 200

    after_suggest = client.get(
        "/api/v1/knowledge/link-suggest?q=SQLite", headers=auth_headers
    )
    assert after_suggest.status_code == 200
    after_titles = [it["title"] for it in after_suggest.json()["data"]["items"]]
    assert "SQLite FTS5 优化" in after_titles
    assert "SQLite 废弃草稿" not in after_titles

    after_graph = client.get("/api/v1/knowledge/graph", headers=auth_headers)
    assert after_graph.status_code == 200
    after_edges = {
        (e["source"], e["target"], e["kind"])
        for e in after_graph.json()["data"]["edges"]
    }
    assert (
        f"knowledge:{art_contains['id']}",
        f"knowledge:{art_prefix['id']}",
        "wikilink",
    ) in after_edges


def test_knowledge_graph_resolves_forward_wikilinks_created_before_target(
    client: TestClient, auth_headers: dict[str, str]
):
    src_art = _create_article(
        client,
        auth_headers,
        title="先创建的源文档",
        content="引用尚未创建的 [[后创建的目标文档]]。",
    )
    tgt_art = _create_article(
        client,
        auth_headers,
        title="后创建的目标文档",
        content="目标正文。",
    )

    graph = client.get("/api/v1/knowledge/graph", headers=auth_headers)
    assert graph.status_code == 200
    edges = {(e["source"], e["target"], e["kind"]) for e in graph.json()["data"]["edges"]}
    assert (f"knowledge:{src_art['id']}", f"knowledge:{tgt_art['id']}", "wikilink") in edges


def test_knowledge_manual_link_and_project_association_lifecycle(
    client: TestClient, auth_headers: dict[str, str]
):
    proj = _create_project(client, auth_headers, "手关联目标项目")
    art_src = _create_article(
        client,
        auth_headers,
        title="知识手动关联源文档",
        content="初始知识正文。",
    )
    art_tgt = _create_article(
        client,
        auth_headers,
        title="知识手动关联目标文档",
        content="目标知识正文。",
    )
    rec_tgt = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "关联测试工作记录", "content": "记录内容", "type": "note", "record_date": "2026-12-05"},
    ).json()["data"]

    # 1. Self-link rejected (400) & missing target rejected (404)
    self_res = client.post(
        f"/api/v1/knowledge/articles/{art_src['id']}/links",
        headers=auth_headers,
        json={"target_type": "knowledge", "target_id": art_src["id"]},
    )
    assert self_res.status_code == 400
    miss_res = client.post(
        f"/api/v1/knowledge/articles/{art_src['id']}/links",
        headers=auth_headers,
        json={"target_type": "knowledge", "target_id": "nonexistent-id"},
    )
    assert miss_res.status_code == 404

    # 2. Manually bind project and clear project cleanly (project_id="" -> None without FK error)
    bind_p = client.put(
        f"/api/v1/knowledge/articles/{art_src['id']}",
        headers=auth_headers,
        json={"project_id": proj["id"]},
    )
    assert bind_p.status_code == 200
    assert bind_p.json()["data"]["project_id"] == proj["id"]

    unbind_p = client.put(
        f"/api/v1/knowledge/articles/{art_src['id']}",
        headers=auth_headers,
        json={"project_id": ""},
    )
    assert unbind_p.status_code == 200
    assert unbind_p.json()["data"]["project_id"] is None

    # 3. Manually link knowledge article & work record
    l1 = client.post(
        f"/api/v1/knowledge/articles/{art_src['id']}/links",
        headers=auth_headers,
        json={"target_type": "knowledge", "target_id": art_tgt["id"]},
    )
    assert l1.status_code == 200
    assert l1.json()["data"]["already_linked"] is False

    l1_dup = client.post(
        f"/api/v1/knowledge/articles/{art_src['id']}/links",
        headers=auth_headers,
        json={"target_type": "knowledge", "target_id": art_tgt["id"]},
    )
    assert l1_dup.status_code == 200
    assert l1_dup.json()["data"]["already_linked"] is True

    l2 = client.post(
        f"/api/v1/knowledge/articles/{art_src['id']}/links",
        headers=auth_headers,
        json={"target_type": "record", "target_id": rec_tgt["id"]},
    )
    assert l2.status_code == 200
    out_titles = [o["target_title"] for o in l2.json()["data"]["article"]["outgoing_links"]]
    assert out_titles == ["知识手动关联目标文档", "关联测试工作记录"]

    # Backlink appears on target article & link-suggest filters by entity_type
    tgt_detail = client.get(f"/api/v1/knowledge/articles/{art_tgt['id']}", headers=auth_headers).json()["data"]
    assert any(b["source_id"] == art_src["id"] for b in tgt_detail["backlinks"])

    rec_suggest = client.get(
        "/api/v1/knowledge/link-suggest?entity_type=record&q=关联测试工作记录",
        headers=auth_headers,
    )
    assert rec_suggest.status_code == 200
    assert all(it["entity_type"] == "record" for it in rec_suggest.json()["data"]["items"])
    assert any(it["entity_id"] == rec_tgt["id"] for it in rec_suggest.json()["data"]["items"])

    # 4. Survives 16-step rebuild-index
    assert client.post("/api/v1/backup/rebuild-index", headers=auth_headers).status_code == 200
    after_reb = client.get(f"/api/v1/knowledge/articles/{art_src['id']}", headers=auth_headers).json()["data"]
    assert {o["target_title"] for o in after_reb["outgoing_links"]} == {"知识手动关联目标文档", "关联测试工作记录"}

    # 5. Remove one manual link cleanly
    rm = client.delete(
        f"/api/v1/knowledge/articles/{art_src['id']}/links?target_title=关联测试工作记录&target_id={rec_tgt['id']}",
        headers=auth_headers,
    )
    assert rm.status_code == 200
    rem_titles = [o["target_title"] for o in rm.json()["data"]["article"]["outgoing_links"]]
    assert rem_titles == ["知识手动关联目标文档"]
    assert "[[关联测试工作记录]]" not in rm.json()["data"]["article"]["content"]
