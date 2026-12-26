"""Comprehensive tests for PluginContext SDK, read-only permission proxies,
zero private-coupling static gate, and core Event Bus automatic emissions.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.exceptions import AppError
from app.plugins.manager import PluginContext, PluginManager
from app.schemas.record import RecordCreate


ROOT = Path(__file__).resolve().parents[1]


def test_plugins_have_zero_private_manager_or_service_coupling():
    offenders: list[str] = []
    for py_file in sorted((ROOT / "plugins").glob("*/backend/**/*.py")):
        txt = py_file.read_text(encoding="utf-8")
        for lineno, line in enumerate(txt.splitlines(), 1):
            if any(private in line for private in (
                "_manager", "from app.services", "from app.repositories", "from app.plugins.manager",
            )):
                offenders.append(f"{py_file.relative_to(ROOT)}:{lineno}: {line.strip()}")
    assert not offenders, "Plugins must use public PluginContext / app.plugins.sdk:\n" + "\n".join(offenders)


def test_plugin_context_sdk_and_readonly_service_proxy(tmp_path: Path, client: TestClient):
    mgr: PluginManager = client.app.state.plugin_manager

    # Read-only plugin context (only records:read + knowledge:read, no write perms, no llm, no notify)
    ro_manifest: dict[str, Any] = {
        "id": "ro-probe",
        "name": "RO Probe",
        "version": "1.0.0",
        "default_enabled": True,
        "permissions": ["records:read", "knowledge:read", "tasks:read"],
    }
    ro_ctx = PluginContext("ro-probe", tmp_path, ro_manifest, mgr)

    # Read methods succeed
    items, _ = ro_ctx.records.list_records(page=1, page_size=5)
    assert isinstance(items, list)
    articles, _ = ro_ctx.knowledge.list_articles(page=1, page_size=5)
    assert isinstance(articles, list)
    tasks, _ = ro_ctx.tasks.list_tasks(scope="active", page=1, page_size=5)
    assert isinstance(tasks, list)

    # Mutating methods blocked with 403 E-1003
    with pytest.raises(AppError) as exc_rec:
        ro_ctx.records.create_record(RecordCreate(type="note", title="bad", content="nope"))
    assert exc_rec.value.status_code == 403 and exc_rec.value.code == "E-1003"

    with pytest.raises(AppError) as exc_kn:
        ro_ctx.knowledge.soft_delete_article("nonexistent")
    assert exc_kn.value.status_code == 403

    with pytest.raises(AppError) as exc_tk:
        ro_ctx.tasks.change_status("nonexistent", "done")
    assert exc_tk.value.status_code == 403

    # Missing rag / notify permissions raise 403
    with pytest.raises(AppError) as exc_rag:
        _ = ro_ctx.rag
    assert exc_rag.value.status_code == 403

    with pytest.raises(AppError) as exc_notify:
        _ = ro_ctx.notify
    assert exc_notify.value.status_code == 403

    # Search SDK works with records:read
    search_res = ro_ctx.search.search(q="test", mode="hybrid")
    assert "items" in search_res and "total" in search_res

    # parse_json_object SDK utility works
    parsed = ro_ctx.parse_json_object('```json\n{"ok": true, "n": 2}\n```')
    assert parsed == {"ok": True, "n": 2}

    # Public is_enabled() reflects live plugin state
    assert isinstance(PluginContext("daily-hotspots", ROOT / "plugins/daily-hotspots", {"id": "daily-hotspots"}, mgr).is_enabled(), bool)

    # Context with llm:invoke + knowledge:read + notifications:send can access rag & notify
    full_manifest: dict[str, Any] = {
        "id": "full-probe",
        "name": "Full Probe",
        "version": "1.0.0",
        "default_enabled": True,
        "permissions": ["records:read", "knowledge:read", "llm:invoke", "notifications:send"],
    }
    full_ctx = PluginContext("full-probe", tmp_path, full_manifest, mgr)
    assert isinstance(full_ctx.notify.list_channels(), list)
    rag_out = full_ctx.rag.ask("测试知识库检索问题")
    assert "answer" in rag_out


def test_core_routes_emit_event_bus_and_isolate_subscriber_errors(
    client: TestClient, auth_headers: dict[str, str]
):
    mgr: PluginManager = client.app.state.plugin_manager

    # Register an error-throwing subscriber to verify isolation + capture topic log
    seen_topics: list[str] = []

    def _recording_sub(topic: str, payload: dict[str, Any]):
        seen_topics.append(topic)
        if payload.get("force_error"):
            raise RuntimeError("boom in subscriber")
        return "ok"

    # Subscribe on another active plugin cleanly via SDK without overwriting workflow-pipelines's own '*' subscriber
    mgr.subscribe_event("daily-hotspots", "*", _recording_sub)

    # Enable a custom pipeline for keyword-matched record.created -> creates task
    pipe = client.post(
        "/api/v1/plugins/workflow-pipelines/pipelines",
        headers=auth_headers,
        json={
            "name": "核心事件联动自动化",
            "trigger_topic": "record.created",
            "keyword_filter": "自动触发关键词XYZ",
            "action_type": "create_task",
            "action_config": {"title_prefix": "[Event联动] ", "priority": "P1"},
            "enabled": True,
        },
    ).json()["data"]

    # 1. Record create & update emit record.created & record.updated
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"type": "note", "title": "事件测试", "content": "包含自动触发关键词XYZ的记录"},
    )
    assert rec.status_code == 201
    rid = rec.json()["data"]["id"]
    assert "record.created" in seen_topics

    upd = client.put(
        f"/api/v1/records/{rid}",
        headers=auth_headers,
        json={"title": "事件测试更新"},
    )
    assert upd.status_code == 200
    assert "record.updated" in seen_topics

    # Pipeline auto-created the follow-up task
    tasks_res = client.get("/api/v1/tasks?scope=active&page_size=50", headers=auth_headers).json()["data"]["items"]
    linked_tasks = [t for t in tasks_res if t["title"].startswith("[Event联动]")]
    assert len(linked_tasks) >= 1

    # 2. Task create & complete emit task.created & task.completed
    t_res = client.post("/api/v1/tasks", headers=auth_headers, json={"title": "总线任务", "priority": "P2"})
    assert t_res.status_code == 201
    tid = t_res.json()["data"]["id"]
    assert "task.created" in seen_topics
    assert client.patch(f"/api/v1/tasks/{tid}/status", headers=auth_headers, json={"status": "done"}).status_code == 200
    assert "task.completed" in seen_topics

    # 3. Problem create & resolve emit problem.created & problem.resolved
    p_res = client.post("/api/v1/problems", headers=auth_headers, json={"title": "总线问题", "severity": "medium"})
    assert p_res.status_code == 201
    pid_prob = p_res.json()["data"]["id"]
    assert "problem.created" in seen_topics
    assert client.patch(f"/api/v1/problems/{pid_prob}/status", headers=auth_headers, json={"status": "resolved"}).status_code == 200
    assert "problem.resolved" in seen_topics

    # 4. Knowledge create emits knowledge.created
    k_res = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"title": "总线知识", "type": "memory", "content": "测试事件"},
    )
    assert k_res.status_code == 201
    kid = k_res.json()["data"]["id"]
    assert "knowledge.created" in seen_topics

    # 5. Ingest clip emits clip.saved
    tk_res = client.post("/api/v1/tokens", headers=auth_headers, json={"name": "sdk-clip", "scopes": ["ingest:write"]}).json()["data"]
    clip_res = client.post(
        "/api/v1/ingest/clip",
        headers={"X-Worklog-Token": tk_res["token"]},
        json={"url": "https://example.com/post", "title": "剪藏事件测试", "content": "内容正文"},
    )
    assert clip_res.status_code == 201
    clip_rid = clip_res.json()["data"]["id"]
    assert "clip.saved" in seen_topics

    # Cleanup
    for lt in linked_tasks:
        client.delete(f"/api/v1/tasks/{lt['id']}", headers=auth_headers)
    client.delete(f"/api/v1/tasks/{tid}", headers=auth_headers)
    client.delete(f"/api/v1/problems/{pid_prob}", headers=auth_headers)
    client.delete(f"/api/v1/knowledge/articles/{kid}", headers=auth_headers)
    client.delete(f"/api/v1/records/{rid}", headers=auth_headers)
    client.delete(f"/api/v1/records/{clip_rid}", headers=auth_headers)
    client.delete(f"/api/v1/plugins/workflow-pipelines/pipelines/{pipe['id']}", headers=auth_headers)


def test_plugin_db_proxy_tags_sdk_and_http_ssrf_guard(tmp_path: Path, client: TestClient, auth_headers: dict[str, str]):
    mgr: PluginManager = client.app.state.plugin_manager

    # Zero plugins use raw ctx.db.transaction()
    tx_users = [
        str(p.relative_to(ROOT))
        for p in sorted((ROOT / "plugins").glob("*/backend/**/*.py"))
        if "ctx.db.transaction" in p.read_text(encoding="utf-8")
    ]
    assert not tx_users, f"Plugins should not use ctx.db.transaction(): {tx_users}"

    # Read-only DB proxy checks
    ro_ctx = PluginContext(
        "ro-db-probe",
        tmp_path,
        {"id": "ro-db-probe", "permissions": ["records:read", "knowledge:write"]},
        mgr,
    )
    with ro_ctx.db.read_conn() as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
        assert isinstance(cnt, int)
        with pytest.raises(AppError) as exc_ins:
            conn.execute("DELETE FROM records")
        assert exc_ins.value.status_code == 403 and exc_ins.value.code == "E-1003"
        with pytest.raises(AppError) as exc_multi:
            conn.execute("SELECT 1; DELETE FROM records")
        assert exc_multi.value.status_code == 403
        with pytest.raises(AppError) as exc_script:
            conn.executescript("DELETE FROM records;")
        assert exc_script.value.status_code == 403

    with pytest.raises(AppError) as exc_tx:
        with ro_ctx.db.transaction():
            pass
    assert exc_tx.value.status_code == 403 and exc_tx.value.code == "E-1003"

    # Even with db:write, DDL escapes remain blocked
    dbw_ctx = PluginContext(
        "dbw-probe",
        tmp_path,
        {"id": "dbw-probe", "permissions": ["db:write"]},
        mgr,
    )
    with dbw_ctx.db.transaction() as wconn:
        with pytest.raises(AppError) as exc_ddl:
            wconn.execute("DROP TABLE records")
        assert exc_ddl.value.status_code == 403

    # Tags SDK lists & merges cleanly
    t1 = client.post("/api/v1/knowledge/tags", headers=auth_headers, json={"name": "SdkSrcTag"}).json()["data"]
    t2 = client.post("/api/v1/knowledge/tags", headers=auth_headers, json={"name": "SdkTgtTag"}).json()["data"]
    tags_list = ro_ctx.tags.list_tags()
    assert any(t["id"] == t1["id"] for t in tags_list)
    merged = ro_ctx.tags.merge_tags(t1["id"], t2["id"])
    assert merged["target_tag_id"] == t2["id"]
    client.delete(f"/api/v1/knowledge/tags/{t2['id']}", headers=auth_headers)

    # HTTP SDK permission + SSRF protection
    with pytest.raises(AppError) as exc_http_perm:
        _ = ro_ctx.http
    assert exc_http_perm.value.status_code == 403

    net_ctx = PluginContext(
        "net-probe",
        tmp_path,
        {"id": "net-probe", "permissions": ["network:outbound"]},
        mgr,
    )
    assert net_ctx.http.validate_url("https://api.github.com/zen") == "https://api.github.com/zen"
    for blocked in (
        "http://127.0.0.1:8080/api/v1/system/health",
        "http://localhost:8080/",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.1/admin",
        "file:///etc/passwd",
    ):
        with pytest.raises(AppError) as exc_ssrf:
            net_ctx.http.validate_url(blocked)
        assert exc_ssrf.value.status_code in (400, 403)


def test_plugin_domain_boundaries(tmp_path, client):
    import sqlite3

    def context(*permissions):
        return PluginContext("limited", tmp_path, {"id": "limited", "permissions": permissions},
                             client.app.state.plugin_manager)

    reader = context("records:read")
    with reader.db.read_conn() as conn:
        assert conn.execute("SELECT count(*) FROM records").fetchone()[0] == 0
        for table in ("app_config", "api_tokens", "share_links", "tasks", "record_versions"):
            with pytest.raises(sqlite3.DatabaseError) as denied:
                conn.cursor().execute(f"SELECT COUNT(*) FROM {table}")
            assert denied.value.sqlite_errorcode == sqlite3.SQLITE_AUTH
    with context("db:write").db.transaction() as conn:
        with pytest.raises(sqlite3.DatabaseError) as denied:
            conn.execute("SELECT count(*) FROM app_config")
        assert denied.value.sqlite_errorcode == sqlite3.SQLITE_AUTH
    with pytest.raises(AppError) as denied:
        reader.tags.merge_tags(1, 2)
    assert denied.value.status_code == 403
    with pytest.raises(AppError) as denied:
        reader.search.search("test", types=["task"])
    assert denied.value.status_code == 403
    with pytest.raises(AppError):
        _ = context("network:outbound").notify


def test_plugin_network_policy(tmp_path, client, monkeypatch):
    import socket
    import httpx

    ctx = PluginContext("net", tmp_path, {"permissions": ["network:outbound"]},
                        client.app.state.plugin_manager)
    answers = ["93.184.216.34", "127.0.0.1"]
    def lookup(*args, **kw):
        return [(2, 1, 6, "", (ip, 443)) for ip in answers]
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    sent = []
    def transport(self, request):
        sent.append((request.url.host, request.headers["host"], request.extensions["sni_hostname"]))
        return httpx.Response(302, headers={"location": "https://other.invalid/"})
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", transport)
    for url in ["https://mixed.invalid/", "https://user:pw@mixed.invalid/"]:
        with pytest.raises(AppError):
            ctx.http.get(url)
    answers.clear()
    with pytest.raises(AppError):
        ctx.http.get("https://missing.invalid")
    assert not sent
    answers.append("93.184.216.34")
    response = ctx.http.get("https://demo.invalid:8443/info")
    assert response.status_code == 302
    assert sent == [("93.184.216.34", "demo.invalid:8443", "demo.invalid")]
    assert response.request.url.host == "demo.invalid"


def test_scoped_markdown_reader(tmp_path, client, auth_headers):
    mgr = client.app.state.plugin_manager
    ctx = PluginContext("probe", tmp_path, {"permissions": ["records:read"]}, mgr)
    res = client.post("/api/v1/records", headers=auth_headers, json={"content": "SDK body"})
    rid = res.json()["data"]["id"]
    row, = ctx.iter_markdown("records", [str(i) for i in range(500)] + [rid, rid])
    assert row["content"].strip() == "SDK body" and "file_path" not in row
    assert not list(ctx.iter_markdown("records", []))
    with pytest.raises(AppError) as exc:
        list(ctx.iter_markdown("knowledge"))
    assert exc.value.status_code == 403
    source = mgr.settings.root_path / res.json()["data"]["file_path"]
    original = source.read_bytes()
    source.write_text("---\nid: another\n---\nprivate")
    with pytest.raises(AppError) as mismatch:
        list(ctx.iter_markdown("records"))
    assert mismatch.value.status_code == 403
    source.write_bytes(original)
    assert client.delete("/api/v1/records/" + rid, headers=auth_headers).is_success
    assert not list(ctx.iter_markdown("records"))
