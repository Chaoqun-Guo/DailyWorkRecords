"""Comprehensive tests for Phase 4 platform upgrades:
Hybrid Vector+FTS5 Search, RAG semantic fallback, Event Bus & workflow-pipelines, PWA shell.
"""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_pwa_assets_served(client: TestClient):
    m = client.get("/manifest.json")
    assert m.status_code == 200
    assert m.json()["short_name"] == "Worklog"

    sw = client.get("/sw.js")
    assert sw.status_code == 200
    assert "/api/" in sw.text

    icon = client.get("/icon.svg")
    assert icon.status_code == 200 and "<svg" in icon.text


def test_hybrid_and_semantic_search_with_rag_boost(client: TestClient, auth_headers: dict[str, str]):
    # Create an article describing container deployment & memory tuning using phrasing without exact query keyword overlap on one term
    art = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={
            "title": "容器内存优化与镜像瘦身实践",
            "type": "article",
            "content": "通过采用多阶段构建与轻量依赖替代重型组件，Docker 镜像构建时间大幅缩短，运行时常驻内存降低 60%。",
        },
    ).json()["data"]
    aid = art["id"]

    # 1. Semantic / Hybrid mode finds paraphrased query
    sem = client.get("/api/v1/search?q=容器镜像瘦身降低内存&mode=semantic", headers=auth_headers)
    assert sem.status_code == 200
    sem_items = sem.json()["data"]["items"]
    assert any(it["id"] == aid for it in sem_items)

    hyb = client.get("/api/v1/search?q=容器内存瘦身&mode=hybrid", headers=auth_headers)
    assert hyb.status_code == 200
    hyb_items = hyb.json()["data"]["items"]
    assert any(it["id"] == aid for it in hyb_items)
    assert hyb_items[0].get("match_mode") in {"hybrid", "fts", "semantic"}

    # 2. Default mode still works seamlessly
    dft = client.get("/api/v1/search?q=镜像瘦身", headers=auth_headers)
    assert dft.status_code == 200 and dft.json()["data"]["total"] >= 1

    # 3. Unrelated gibberish still yields empty in semantic mode (regression check)
    empty = client.get("/api/v1/search?q=qqqxxxyyyzzz999&mode=hybrid", headers=auth_headers)
    assert empty.status_code == 200 and empty.json()["data"]["total"] == 0

    assert client.delete(f"/api/v1/knowledge/articles/{aid}", headers=auth_headers).status_code == 200


def test_event_bus_and_workflow_pipelines_plugin(client: TestClient, auth_headers: dict[str, str]):
    # Auth & enable guard
    assert client.get("/api/v1/plugins/workflow-pipelines/pipelines").status_code == 401
    assert client.post("/api/v1/plugins/workflow-pipelines/disable", headers=auth_headers).status_code == 200
    assert client.get("/api/v1/plugins/workflow-pipelines/pipelines", headers=auth_headers).status_code == 403
    assert client.post("/api/v1/plugins/workflow-pipelines/enable", headers=auth_headers).status_code == 200

    # List built-in presets
    lst = client.get("/api/v1/plugins/workflow-pipelines/pipelines", headers=auth_headers)
    assert lst.status_code == 200 and len(lst.json()["data"]["items"]) >= 3

    # Create a custom pipeline triggered by record.created -> creates follow-up task when keyword matches
    created = client.post(
        "/api/v1/plugins/workflow-pipelines/pipelines",
        headers=auth_headers,
        json={
            "name": "上线发布单自动跟进",
            "trigger_topic": "record.created",
            "keyword_filter": "灰度发布",
            "action_type": "create_task",
            "action_config": {"title_prefix": "[流水线跟进] ", "priority": "P1"},
            "enabled": True,
        },
    )
    assert created.status_code == 200
    pid = created.json()["data"]["id"]

    # Trigger matching event manually via Event Bus
    trig = client.post(
        "/api/v1/plugins/workflow-pipelines/trigger",
        headers=auth_headers,
        json={"topic": "record.created", "payload": {"id": "rec-demo", "title": "v2.5 灰度发布检查", "content": "灰度发布前确认告警配置"}},
    )
    assert trig.status_code == 200
    tdata = trig.json()["data"]
    assert tdata["matched_count"] >= 1
    created_task_ids = [r["created_entity_id"] for r in tdata["executions"] if r.get("created_entity_type") == "task" and r.get("created_entity_id")]
    assert len(created_task_ids) >= 1

    # Verify recent events feed recorded it
    ev = client.get("/api/v1/plugins/workflow-pipelines/events", headers=auth_headers)
    assert ev.status_code == 200 and len(ev.json()["data"]["items"]) >= 1

    # Edit custom pipeline (name, trigger_topic, keyword_filter, action_type, action_config, enabled)
    edited = client.patch(
        f"/api/v1/plugins/workflow-pipelines/pipelines/{pid}",
        headers=auth_headers,
        json={
            "name": "上线发布单复盘知识沉淀",
            "trigger_topic": "task.completed",
            "keyword_filter": "发布复盘",
            "action_type": "create_knowledge",
            "action_config": {"title_prefix": "[复盘] ", "type": "article"},
            "enabled": False,
        },
    )
    assert edited.status_code == 200
    edata = edited.json()["data"]
    assert edata["name"] == "上线发布单复盘知识沉淀"
    assert edata["trigger_topic"] == "task.completed"
    assert edata["keyword_filter"] == "发布复盘"
    assert edata["action_type"] == "create_knowledge"
    assert edata["action_config"]["type"] == "article"
    assert edata["enabled"] is False

    # Filter & search pipelines
    flt_q = client.get("/api/v1/plugins/workflow-pipelines/pipelines?q=复盘知识", headers=auth_headers)
    assert flt_q.status_code == 200
    assert any(x["id"] == pid for x in flt_q.json()["data"]["items"])

    flt_en = client.get("/api/v1/plugins/workflow-pipelines/pipelines?enabled=enabled&kind=custom", headers=auth_headers)
    assert flt_en.status_code == 200
    assert all(x["id"] != pid for x in flt_en.json()["data"]["items"])

    flt_act = client.get(
        "/api/v1/plugins/workflow-pipelines/pipelines?trigger_topic=task.completed&action_type=create_knowledge&kind=custom",
        headers=auth_headers,
    )
    assert flt_act.status_code == 200
    assert [x["id"] for x in flt_act.json()["data"]["items"]] == [pid]

    # Batch enable -> disable -> delete
    b_en = client.post(
        "/api/v1/plugins/workflow-pipelines/pipelines/batch",
        headers=auth_headers,
        json={"action": "enable", "pipeline_ids": [pid]},
    )
    assert b_en.status_code == 200 and b_en.json()["data"]["affected_count"] == 1

    b_dis = client.post(
        "/api/v1/plugins/workflow-pipelines/pipelines/batch",
        headers=auth_headers,
        json={"action": "disable", "pipeline_ids": [pid]},
    )
    assert b_dis.status_code == 200 and b_dis.json()["data"]["affected_count"] == 1

    # Cleanup
    for tid in created_task_ids:
        assert client.delete(f"/api/v1/tasks/{tid}", headers=auth_headers).status_code == 200
    b_del = client.post(
        "/api/v1/plugins/workflow-pipelines/pipelines/batch",
        headers=auth_headers,
        json={"action": "delete", "pipeline_ids": [pid]},
    )
    assert b_del.status_code == 200 and b_del.json()["data"]["affected_count"] == 1
    assert client.delete(f"/api/v1/plugins/workflow-pipelines/pipelines/{pid}", headers=auth_headers).status_code == 404


def test_site_clip_creates_one_pipeline_task_and_survives_partial_failure(client, auth_headers, monkeypatch):
    import sys

    client.headers.update(auth_headers)
    prefix = "/api/v1/plugins/workflow-pipelines"
    client.post(prefix + "/pipelines", json={
        "name": "Clip follow-up", "trigger_topic": "clip.saved", "enabled": True,
        "action_type": "create_task", "keyword_filter": "clipfixture",
    }).raise_for_status()
    for target in ("knowledge", "record"):
        response = client.post("/api/v1/plugins/web-clipper/save", json={
            "target": target, "title": "clipfixture " + target, "content": "offline sample"})
        assert response.status_code == 201 and not response.json()["data"]["event_failed"]
        clip = response.json()["data"]
        path = "/knowledge/articles/" if target == "knowledge" else "/records/"
        assert "offline sample" in client.get("/api/v1" + path + clip["entity_id"]).json()["data"]["content"]
    assert client.get("/api/v1/tasks?q=clipfixture").json()["data"]["total"] == 2

    def fail_save(*_):
        raise OSError("fixture failure after task creation")

    module = sys.modules["worklog_plugin_workflow_pipelines"]
    monkeypatch.setattr(module, "_save_pipelines", fail_save)
    response = client.post(prefix + "/trigger", json={
        "topic": "clip.saved", "payload": {"title": "clipfixture partial"}})
    assert response.status_code == 503
    assert client.get("/api/v1/tasks?q=clipfixture").json()["data"]["total"] == 3
    assert client.get(prefix + "/events").json()["data"]["items"][0]["topic"] == "clip.saved"


def test_agent_probe_scoped_writes_and_token_free_extension(client, auth_headers):
    import io
    import zipfile

    path = "/api/v1/plugins/agent-companion"
    probe = path + "/probe-mcp"
    request = {"tool_name": "create_task", "arguments": {"title": "probeFixture"}}
    assert client.post(probe, json=request).status_code == 401
    client.headers.update(auth_headers)
    assert client.post(probe, json=request).status_code == 403
    assert client.get("/api/v1/tasks?q=probeFixture").json()["data"]["total"] == 0
    task = client.post(probe, json={**request, "confirm_write": True}).json()["data"]["result"]
    client.post(probe, json={
        "tool_name": "update_task_status", "arguments": {"task_id": task["id"], "status": "done"},
        "confirm_write": True}).raise_for_status()
    assert client.get("/api/v1/tasks/" + task["id"]).json()["data"]["status"] == "done"
    found = client.post(probe, json={"tool_name": "search_vault", "arguments": {"query": "probeFixture"}})
    assert found.json()["data"]["result"]["total"] == 1
    for name, args in (("get_entity", {"entity_type": "problem"}), ("create_problem", {"title": "blocked"}),
                       ("search_vault", {"types": "task,report", "query": "probeFixture"}), ("ask_rag", {})):
        assert client.post(probe, json={
            "tool_name": name, "arguments": args, "confirm_write": True}).status_code == 403
    preview = client.get(path + "/config-preview").json()["data"]
    assert not any("arguments" in item for item in preview["logs"])
    entity = next(t for t in preview["tools"] if t["name"] == "get_entity")
    assert set(entity["inputSchema"]["properties"]["entity_type"]["enum"]) == {"record", "task", "knowledge"}
    assert client.post(probe, json={"tool_name": "get_entity", "arguments": {"entity_type": []}}).status_code == 403
    assert not any(item["name"] in ("create_problem", "ask_rag") for item in preview["tools"])
    response = client.post(path + "/export-extension-zip", json={"api_token": "synthetic-no-archive"})
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert "popup.js" in archive.namelist()
        assert all(b"synthetic-no-archive" not in archive.read(name) for name in archive.namelist())


def test_im_execution_persists_one_task_and_log(client, auth_headers):
    client.headers.update(auth_headers)
    prefix = "/api/v1/plugins/im-bot-gateway"
    sent = client.post(prefix + "/simulate", json={"payload": {"text": "/todo demoT021 P1"}})
    result = sent.json()["data"]
    task = client.get("/api/v1/tasks/" + result["entity_id"]).json()["data"]
    assert task["priority"] == "P1" and "demoT021" in task["title"]
    assert client.get("/api/v1/tasks?q=demoT021").json()["data"]["total"] == 1
    assert any(row.get("entity_id") == task["id"] for row in client.get(prefix + "/logs").json()["data"]["items"])


def test_corrupt_slide_history_is_never_overwritten(client, auth_headers):
    client.headers.update(auth_headers)
    plugin = "slide-brief-exporter"
    folder = client.app.state.plugin_manager._contexts[plugin].data_dir
    path = "/api/v1/plugins/" + plugin
    history = folder / "decks.json"
    for invalid in (b"broken", b"{}", b"[null]"):
        history.write_bytes(invalid)
        assert client.get(path + "/history").status_code == 503
        assert client.post(path + "/build", json={
            "source_type": "custom", "raw_markdown": "# Test\n\nDetails", "use_ai": False}).status_code == 503
        assert history.read_bytes() == invalid
