"""Comprehensive API and functional tests for Phase 3 external ecosystem & AI Agent features:
multi-scope tokens, /api/v1/mcp JSON-RPC 2.0, /api/v1/ingest/clip, agent-companion, im-bot-gateway, issue-tracker-sync.
"""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any

from fastapi.testclient import TestClient


def test_tokens_multi_scope_and_ingest_clip(client: TestClient, auth_headers: dict[str, str]):
    # 1. Create a read-only MCP token
    tk_read = client.post(
        "/api/v1/tokens",
        headers=auth_headers,
        json={"name": "ReadOnlyMCP", "scopes": ["mcp:read"]},
    )
    assert tk_read.status_code == 201
    read_token = tk_read.json()["data"]["token"]
    assert tk_read.json()["data"]["scopes"] == ["mcp:read"]
    read_hdr = {"Authorization": f"Bearer {read_token}"}

    # Read-only MCP token CANNOT call ingest/clip (403)
    bad_clip = client.post(
        "/api/v1/ingest/clip",
        headers=read_hdr,
        json={"url": "https://example.com/post", "title": "不应写入", "content_markdown": "x"},
    )
    assert bad_clip.status_code == 403

    # 2. Create a clipper token -> succeeds on ingest/clip -> cleanup
    tk_clip = client.post(
        "/api/v1/tokens",
        headers=auth_headers,
        json={"name": "BrowserClipper", "scopes": ["clipper:write"]},
    )
    assert tk_clip.status_code == 201
    clip_hdr = {"X-Worklog-Token": tk_clip.json()["data"]["token"]}

    clipped = client.post(
        "/api/v1/ingest/clip",
        headers=clip_hdr,
        json={
            "url": "https://example.com/article",
            "title": "扩展剪藏测试文章",
            "content_markdown": "这是浏览器扩展剪藏的正文内容。",
            "target": "knowledge",
            "tags": ["浏览器扩展"],
        },
    )
    assert clipped.status_code == 201
    cdata = clipped.json()["data"]
    assert cdata["entity_type"] == "knowledge"

    # Cleanup
    assert client.delete(f"/api/v1/knowledge/articles/{cdata['id']}", headers=auth_headers).status_code == 200
    for tid in (tk_read.json()["data"]["id"], tk_clip.json()["data"]["id"]):
        assert client.delete(f"/api/v1/tokens/{tid}?permanent=true", headers=auth_headers).status_code == 200


def test_mcp_jsonrpc_gateway(client: TestClient, auth_headers: dict[str, str]):
    tk_r = client.post("/api/v1/tokens", headers=auth_headers, json={"name": "McpR", "scopes": ["mcp:read"]}).json()["data"]
    tk_rw = client.post("/api/v1/tokens", headers=auth_headers, json={"name": "McpRW", "scopes": ["mcp:read", "mcp:write"]}).json()["data"]
    hdr_r = {"Authorization": f"Bearer {tk_r['token']}"}
    hdr_rw = {"Authorization": f"Bearer {tk_rw['token']}"}

    # 1. initialize & tools/list
    init = client.post("/api/v1/mcp", headers=hdr_r, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init.status_code == 200 and init.json()["result"]["serverInfo"]["name"] == "dailyworkrecords-mcp"
    assert init.json()["result"]["serverInfo"]["version"] == client.app.version

    tl = client.post("/api/v1/mcp", headers=hdr_r, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    assert tl.status_code == 200
    tool_names = {t["name"] for t in tl.json()["result"]["tools"]}
    assert {"search_vault", "ask_rag", "create_record", "create_task"}.issubset(tool_names)

    # 2. mcp:read token blocked from calling write tool
    blocked = client.post(
        "/api/v1/mcp",
        headers=hdr_r,
        json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "create_task", "arguments": {"title": "越权任务"}}},
    )
    assert blocked.status_code == 403 or "error" in blocked.json()

    # 3. mcp:write token creates task + record, then read token searches & reads resource
    mk_task = client.post(
        "/api/v1/mcp",
        headers=hdr_rw,
        json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "create_task", "arguments": {"title": "MCP测试任务", "priority": "P1"}}},
    )
    assert mk_task.status_code == 200
    task_payload = json.loads(mk_task.json()["result"]["content"][0]["text"])
    task_id = task_payload["id"]

    mk_rec = client.post(
        "/api/v1/mcp",
        headers=hdr_rw,
        json={"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "create_record", "arguments": {"title": "MCP测试笔记KeywordXYZ", "content": "MCP正文内容"}}},
    )
    assert mk_rec.status_code == 200
    rec_payload = json.loads(mk_rec.json()["result"]["content"][0]["text"])
    rec_id = rec_payload["id"]

    sr = client.post(
        "/api/v1/mcp",
        headers=hdr_r,
        json={"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "search_vault", "arguments": {"query": "KeywordXYZ"}}},
    )
    assert sr.status_code == 200
    assert "KeywordXYZ" in sr.json()["result"]["content"][0]["text"]

    rr = client.post(
        "/api/v1/mcp",
        headers=hdr_r,
        json={"jsonrpc": "2.0", "id": 7, "method": "resources/read", "params": {"uri": f"worklog://record/{rec_id}"}},
    )
    assert rr.status_code == 200 and "MCP正文内容" in rr.json()["result"]["contents"][0]["text"]

    # Cleanup
    assert client.delete(f"/api/v1/tasks/{task_id}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/records/{rec_id}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/tokens/{tk_r['id']}?permanent=true", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/tokens/{tk_rw['id']}?permanent=true", headers=auth_headers).status_code == 200


def test_phase3_plugins_auth_and_enable_guard(client: TestClient, auth_headers: dict[str, str]):
    endpoints = {
        "agent-companion": "config-preview",
        "im-bot-gateway": "logs",
        "issue-tracker-sync": "items",
    }
    for pid, ep in endpoints.items():
        assert client.get(f"/api/v1/plugins/{pid}/{ep}").status_code == 401
        assert client.post(f"/api/v1/plugins/{pid}/disable", headers=auth_headers).status_code == 200
        assert client.get(f"/api/v1/plugins/{pid}/{ep}", headers=auth_headers).status_code == 403
        assert client.post(f"/api/v1/plugins/{pid}/enable", headers=auth_headers).status_code == 200
        assert client.get(f"/api/v1/plugins/{pid}/{ep}", headers=auth_headers).status_code == 200


def test_agent_companion_plugin_suite(client: TestClient, auth_headers: dict[str, str]):
    z_resp = client.post(
        "/api/v1/plugins/agent-companion/export-extension-zip",
        headers=auth_headers,
        json={"server_url": "http://localhost:8080", "api_token": "wl_demo_token_123"},
    )
    assert z_resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(z_resp.content)) as zf:
        names = set(zf.namelist())
        assert {"manifest.json", "popup.html", "popup.js", "content.js"}.issubset(names)
        mf = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert mf["manifest_version"] == 3

    bridge = client.get("/api/v1/plugins/agent-companion/download-bridge", headers=auth_headers)
    assert bridge.status_code == 200 and b"/api/v1/mcp" in bridge.content

    probe = client.post(
        "/api/v1/plugins/agent-companion/probe-mcp",
        headers=auth_headers,
        json={"tool_name": "list_projects", "arguments": {}},
    )
    assert probe.status_code == 200 and probe.json()["data"]["ok"] is True


def test_im_bot_gateway_plugin_suite(client: TestClient, auth_headers: dict[str, str]):
    # 1. Configure webhook verify secret
    assert (
        client.put(
            "/api/v1/plugins/im-bot-gateway/settings",
            headers=auth_headers,
            json={"config": {"webhook_verify_token": "bot-sec-xyz", "allow_rag_ask": True}},
        ).status_code
        == 200
    )

    # 2. Feishu URL verification challenge
    chal = client.post(
        "/api/v1/ingest/bot-webhook",
        json={"type": "url_verification", "token": "bot-sec-xyz", "challenge": "chal_987"},
    )
    assert chal.status_code == 200 and chal.json()["challenge"] == "chal_987"

    # 3. Wrong secret rejected (401/403)
    bad = client.post("/api/v1/ingest/bot-webhook", json={"token": "wrong", "text": "/help"})
    assert bad.status_code in (401, 403)

    # 4. Commands via bot:chat token: /note, /todo, /ask, /today
    tk_bot = client.post("/api/v1/tokens", headers=auth_headers, json={"name": "Bot", "scopes": ["bot:chat"]}).json()["data"]
    bot_hdr = {"X-Worklog-Token": tk_bot["token"]}

    n_res = client.post("/api/v1/ingest/bot-webhook", headers=bot_hdr, json={"text": "/note 机器人写入测试记录 #IM测试"})
    assert n_res.status_code == 200
    rec_id = n_res.json()["data"]["entity_id"]

    t_res = client.post("/api/v1/ingest/bot-webhook", headers=bot_hdr, json={"text": "/todo 机器人跟进任务 P1"})
    assert t_res.status_code == 200
    task_id = t_res.json()["data"]["entity_id"]

    a_res = client.post("/api/v1/ingest/bot-webhook", headers=bot_hdr, json={"text": "/ask 机器人写入测试记录"})
    assert a_res.status_code == 200 and "reply" in a_res.json()["data"]

    # Reset verify token & cleanup
    client.put("/api/v1/plugins/im-bot-gateway/settings", headers=auth_headers, json={"config": {"webhook_verify_token": ""}})
    assert client.delete(f"/api/v1/records/{rec_id}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/tasks/{task_id}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/tokens/{tk_bot['id']}?permanent=true", headers=auth_headers).status_code == 200
    assert client.delete("/api/v1/plugins/im-bot-gateway/logs", headers=auth_headers).status_code == 200


def test_issue_tracker_sync_plugin_suite(client: TestClient, auth_headers: dict[str, str], monkeypatch):
    # 1. SSRF URL guard
    bad = client.post(
        "/api/v1/plugins/issue-tracker-sync/fetch",
        headers=auth_headers,
        json={"provider": "gitea", "repo": "org/app", "api_base_url": "http://127.0.0.1:3000"},
    )
    assert bad.status_code == 400

    # 2. Mock GitHub Issues fetch & push-status
    import httpx

    class _FakeResp:
        def __init__(self, payload: Any, code: int = 200):
            self._payload = payload
            self.status_code = code

        def json(self) -> Any:
            return self._payload

        @property
        def text(self) -> str:
            return json.dumps(self._payload, ensure_ascii=False)

    def _fake_get(*args, **kwargs):
        return _FakeResp(
            [
                {
                    "number": 42,
                    "title": "修复 WebDAV 断点续传重试逻辑",
                    "body": "偶发网络中断时需要指数退避重试。",
                    "state": "open",
                    "html_url": "https://github.com/demo/app/issues/42",
                    "labels": [{"name": "bug"}, {"name": "P1"}],
                    "updated_at": "2026-12-07T10:00:00Z",
                }
            ]
        )

    def _fake_patch(*args, **kwargs):
        return _FakeResp({"number": 42, "state": "closed"})

    import socket
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("93.184.216.34", 443))])
    def transport(self, request):
        result = {"GET": _fake_get, "PATCH": _fake_patch}[request.method]()
        return httpx.Response(result.status_code, json=result.json())
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", transport)

    fetched = client.post(
        "/api/v1/plugins/issue-tracker-sync/fetch",
        headers=auth_headers,
        json={"provider": "github", "repo": "demo/app", "state": "open"},
    )
    assert fetched.status_code == 200 and len(fetched.json()["data"]["items"]) == 1

    # Import idempotently twice -> creates only 1 task
    imp1 = client.post(
        "/api/v1/plugins/issue-tracker-sync/import-issues",
        headers=auth_headers,
        json={"keys": ["github:demo/app#42"], "target": "task"},
    )
    imp2 = client.post(
        "/api/v1/plugins/issue-tracker-sync/import-issues",
        headers=auth_headers,
        json={"keys": ["github:demo/app#42"], "target": "task"},
    )
    assert imp1.status_code == 200 and imp1.json()["data"]["created"] == 1
    assert imp2.status_code == 200 and imp2.json()["data"]["created"] == 0 and imp2.json()["data"]["updated"] == 1
    task_id = imp1.json()["data"]["entity_ids"][0]

    # Push closed status back upstream
    pushed = client.post(
        "/api/v1/plugins/issue-tracker-sync/push-status",
        headers=auth_headers,
        json={"key": "github:demo/app#42", "target_state": "closed"},
    )
    assert pushed.status_code == 200 and pushed.json()["data"]["remote_state"] == "closed"

    # Cleanup
    assert client.delete(f"/api/v1/tasks/{task_id}", headers=auth_headers).status_code == 200
    assert client.delete("/api/v1/plugins/issue-tracker-sync/items", headers=auth_headers).status_code == 200
