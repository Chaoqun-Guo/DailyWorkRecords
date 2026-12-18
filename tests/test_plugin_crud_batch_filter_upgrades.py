"""Regression tests for Edit, Filter, Batch, and CSS-token upgrades across all plugins."""

from __future__ import annotations

import glob
import json
import socket
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient


def _enable(client: TestClient, headers: dict[str, str], plugin_id: str) -> None:
    resp = client.post(f"/api/v1/plugins/{plugin_id}/enable", headers=headers)
    assert resp.status_code in (200, 409), f"Failed enabling {plugin_id}: {resp.text}"


def test_all_plugin_frontend_css_tokens_valid():
    bad_tokens = ("--color-bg-card", "--color-bg-subtle", "--color-surface", "--color-text-primary")
    offenders: list[str] = []
    for path_str in sorted(glob.glob("plugins/*/frontend/*")):
        p = Path(path_str)
        if p.suffix not in (".css", ".js"):
            continue
        text = p.read_text(encoding="utf-8")
        for tok in bad_tokens:
            if tok in text:
                offenders.append(f"{path_str}: {tok}")
    assert not offenders, f"Found undefined CSS variables in plugins: {offenders}"


def test_studio_plugins_history_filter_patch_batch(client: TestClient, auth_headers: dict[str, str]):
    # data-studio: import CSV text -> filter -> rename -> batch delete
    _enable(client, auth_headers, "data-studio")
    imp = client.post(
        "/api/v1/plugins/data-studio/import",
        headers=auth_headers,
        data={"title": "季度预算Alpha", "raw_text": "部门,预算\n研发,100\n设计,60"},
    )
    assert imp.status_code == 200
    ds_job = imp.json()["data"]["job_id"]
    assert len(client.get("/api/v1/plugins/data-studio/history?q=Alpha", headers=auth_headers).json()["data"]["items"]) == 1
    assert client.patch(f"/api/v1/plugins/data-studio/history/{ds_job}", headers=auth_headers, json={"title": "季度预算Beta"}).status_code == 200
    assert len(client.get("/api/v1/plugins/data-studio/history?q=Beta", headers=auth_headers).json()["data"]["items"]) == 1
    assert client.post("/api/v1/plugins/data-studio/history/batch", headers=auth_headers, json={"action": "delete", "job_ids": [ds_job]}).json()["data"]["deleted"] == 1

    # diagram-studio: render -> filter -> rename -> batch delete
    _enable(client, auth_headers, "diagram-studio")
    rnd = client.post(
        "/api/v1/plugins/diagram-studio/render",
        headers=auth_headers,
        json={"title": "网关架构图A", "code": "flowchart TD\nA[Client] --> B[API]"},
    )
    assert rnd.status_code == 200
    dg_job = rnd.json()["data"]["job_id"]
    assert len(client.get("/api/v1/plugins/diagram-studio/history?q=架构图A&mode=code", headers=auth_headers).json()["data"]["items"]) == 1
    assert client.patch(f"/api/v1/plugins/diagram-studio/history/{dg_job}", headers=auth_headers, json={"title": "网关架构图B"}).status_code == 200
    assert len(client.get("/api/v1/plugins/diagram-studio/history?q=架构图B", headers=auth_headers).json()["data"]["items"]) == 1
    assert client.post("/api/v1/plugins/diagram-studio/history/batch", headers=auth_headers, json={"action": "delete", "job_ids": [dg_job]}).json()["data"]["deleted"] == 1

    # slide-brief-exporter: build -> filter -> batch delete
    _enable(client, auth_headers, "slide-brief-exporter")
    bld = client.post(
        "/api/v1/plugins/slide-brief-exporter/build",
        headers=auth_headers,
        json={"source_type": "custom", "title": "Q4研发复盘Deck", "raw_markdown": "# 核心成果\n- 交付上线\n", "use_ai": False},
    )
    assert bld.status_code == 200
    deck_id = bld.json()["data"]["deck_id"]
    assert len(client.get("/api/v1/plugins/slide-brief-exporter/history?q=Q4研发复盘", headers=auth_headers).json()["data"]["items"]) == 1
    assert client.post("/api/v1/plugins/slide-brief-exporter/history/batch", headers=auth_headers, json={"action": "delete", "deck_ids": [deck_id]}).json()["data"]["deleted"] == 1

    # audio-transcriber: parse subtitle -> filter -> rename -> batch delete
    _enable(client, auth_headers, "audio-transcriber")
    sub = client.post(
        "/api/v1/plugins/audio-transcriber/parse-transcript",
        headers=auth_headers,
        data={"title": "站会录音Alpha", "raw_text": "1\n00:00:01,000 --> 00:00:03,000\n同步本周进度"},
    )
    assert sub.status_code == 200
    aud_job = sub.json()["data"]["job_id"]
    assert len(client.get("/api/v1/plugins/audio-transcriber/history?q=Alpha&mode=subtitle", headers=auth_headers).json()["data"]["items"]) == 1
    assert client.patch(f"/api/v1/plugins/audio-transcriber/history/{aud_job}", headers=auth_headers, json={"title": "站会录音Beta"}).status_code == 200
    assert client.post("/api/v1/plugins/audio-transcriber/history/batch", headers=auth_headers, json={"action": "delete", "job_ids": [aud_job]}).json()["data"]["deleted"] == 1

    # pdf-toolkit: generate text-to-pdf -> filter -> batch delete
    _enable(client, auth_headers, "pdf-toolkit")
    pdf = client.post(
        "/api/v1/plugins/pdf-toolkit/convert/text-to-pdf",
        headers=auth_headers,
        json={"title": "PDF回归测试Doc", "content": "# 标题\n正文段落", "is_html": False},
    )
    assert pdf.status_code == 200
    pdf_job = pdf.json()["data"]["job_id"]
    assert len(client.get("/api/v1/plugins/pdf-toolkit/history?q=回归测试Doc", headers=auth_headers).json()["data"]["items"]) == 1
    assert client.post("/api/v1/plugins/pdf-toolkit/history/batch", headers=auth_headers, json={"action": "delete", "job_ids": [pdf_job]}).json()["data"]["deleted"] == [pdf_job]


def test_core_crud_plugins_edit_filter_batch(client: TestClient, auth_headers: dict[str, str]):
    # habit-okr
    _enable(client, auth_headers, "habit-okr")
    hb = client.post("/api/v1/plugins/habit-okr/habits", headers=auth_headers, json={"title": "晨读30分"}).json()["data"]
    assert client.patch(f"/api/v1/plugins/habit-okr/habits/{hb['id']}", headers=auth_headers, json={"title": "晨读45分"}).status_code == 200
    assert client.post("/api/v1/plugins/habit-okr/habits/batch", headers=auth_headers, json={"action": "delete", "ids": [hb["id"]]}).status_code == 200

    okr = client.post("/api/v1/plugins/habit-okr/okrs", headers=auth_headers, json={"title": "Q4稳定性99.9%"}).json()["data"]
    assert client.patch(f"/api/v1/plugins/habit-okr/okrs/{okr['id']}", headers=auth_headers, json={"title": "Q4稳定性99.95%"}).status_code == 200
    assert client.post("/api/v1/plugins/habit-okr/okrs/batch", headers=auth_headers, json={"action": "delete", "ids": [okr["id"]]}).status_code == 200

    # people-crm
    _enable(client, auth_headers, "people-crm")
    c = client.post("/api/v1/plugins/people-crm/contacts", headers=auth_headers, json={"name": "李架构", "role": "架构师"}).json()["data"]
    assert client.post("/api/v1/plugins/people-crm/contacts/batch", headers=auth_headers, json={"action": "delete", "ids": [c["id"]]}).status_code == 200

    # expense-ledger
    _enable(client, auth_headers, "expense-ledger")
    exp = client.post(
        "/api/v1/plugins/expense-ledger/expenses",
        headers=auth_headers,
        json={"title": "云主机账单", "amount": 200.0, "category": "软件云服务"},
    ).json()["data"]
    assert client.patch(f"/api/v1/plugins/expense-ledger/expenses/{exp['id']}", headers=auth_headers, json={"title": "云主机账单V2", "amount": 250.0}).status_code == 200
    assert len(client.get("/api/v1/plugins/expense-ledger/summary?q=账单V2", headers=auth_headers).json()["data"]["expenses"]) == 1
    assert client.post("/api/v1/plugins/expense-ledger/expenses/batch", headers=auth_headers, json={"action": "delete", "ids": [exp["id"]]}).status_code == 200

    # issue-tracker-sync
    _enable(client, auth_headers, "issue-tracker-sync")
    its = client.post(
        "/api/v1/plugins/issue-tracker-sync/import-json",
        headers=auth_headers,
        json={
            "repo": "org/app",
            "raw_json": json.dumps([{"provider": "github", "number": 42, "title": "Fix timeout bug", "state": "open"}]),
        },
    )
    assert its.status_code == 200
    listed = client.get("/api/v1/plugins/issue-tracker-sync/items?q=timeout&state=open", headers=auth_headers).json()["data"]["items"]
    assert len(listed) == 1
    assert client.post("/api/v1/plugins/issue-tracker-sync/items/batch", headers=auth_headers, json={"action": "delete", "keys": [listed[0]["ext_key"]]}).status_code == 200

    # private-vault
    _enable(client, auth_headers, "private-vault")
    client.delete("/api/v1/plugins/private-vault/vault/reset", headers=auth_headers)
    assert client.post(
        "/api/v1/plugins/private-vault/vault/init",
        headers=auth_headers,
        json={
            "kdf": {"alg": "PBKDF2-SHA256", "iterations": 200000, "salt_b64": "saltsalt1234"},
            "verifier": {"iv_b64": "iviviviv1234", "ciphertext_b64": "verifiercipher1234"},
        },
    ).status_code == 200
    nv = client.post(
        "/api/v1/plugins/private-vault/vault/notes",
        headers=auth_headers,
        json={"iv_b64": "noteiv123456", "ciphertext_b64": "noteciphertext123456"},
    ).json()["data"]
    assert client.post("/api/v1/plugins/private-vault/vault/notes/batch", headers=auth_headers, json={"action": "delete", "ids": [nv["id"]]}).status_code == 200
    client.delete("/api/v1/plugins/private-vault/vault/reset", headers=auth_headers)

    # rss-digest
    _enable(client, auth_headers, "rss-digest")
    # Keep real URL validation and persistence, but never resolve a public DNS name.
    answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    with patch.object(socket, "getaddrinfo", return_value=answer) as lookup:
        created = client.post("/api/v1/plugins/rss-digest/feeds", headers=auth_headers,
                              json={"title": "Tech Blog", "url": "https://example.com/feed.xml"})
    lookup.assert_called_once_with("example.com", 443, type=socket.SOCK_STREAM)
    assert created.status_code == 201
    fd = created.json()["data"]
    assert fd["url"] == "https://example.com/feed.xml"
    assert client.patch(f"/api/v1/plugins/rss-digest/feeds/{fd['id']}", headers=auth_headers, json={"title": "Tech Blog V2", "enabled": False}).status_code == 200
    assert client.post("/api/v1/plugins/rss-digest/feeds/batch", headers=auth_headers, json={"action": "delete", "ids": [fd["id"]]}).status_code == 200

    # reading-tracker
    _enable(client, auth_headers, "reading-tracker")
    bk = client.post("/api/v1/plugins/reading-tracker/books", headers=auth_headers, json={"title": "DDIA", "total_units": 500}).json()["data"]["item"]
    ex = client.post(f"/api/v1/plugins/reading-tracker/books/{bk['id']}/excerpts", headers=auth_headers, json={"quote": "Consensus matters", "page_ref": "p.12"}).json()["data"]
    ex_id = ex["excerpt"]["id"]
    assert client.patch(f"/api/v1/plugins/reading-tracker/books/{bk['id']}/excerpts/{ex_id}", headers=auth_headers, json={"quote": "Raft consensus matters", "page_ref": "p.15"}).status_code == 200
    assert client.post("/api/v1/plugins/reading-tracker/books/batch", headers=auth_headers, json={"action": "delete", "book_ids": [bk["id"]]}).status_code == 200

    # snippet-vault
    _enable(client, auth_headers, "snippet-vault")
    sn = client.post("/api/v1/plugins/snippet-vault/snippets", headers=auth_headers, json={"title": "Docker Cleanup", "code": "docker system prune -f", "pinned": True}).json()["data"]
    assert len(client.get("/api/v1/plugins/snippet-vault/snippets?pinned_only=true", headers=auth_headers).json()["data"]["items"]) == 1
    assert client.post("/api/v1/plugins/snippet-vault/snippets/batch", headers=auth_headers, json={"action": "delete", "snippet_ids": [sn["snippet_id"]]}).status_code == 200

    # focus-timer
    _enable(client, auth_headers, "focus-timer")
    fs = client.post("/api/v1/plugins/focus-timer/sessions", headers=auth_headers, json={"summary": "架构设计A", "duration_minutes": 25, "mode": "focus"}).json()["data"]["session"]
    assert len(client.get("/api/v1/plugins/focus-timer/sessions?q=架构设计A&mode=focus", headers=auth_headers).json()["data"]["sessions"]) == 1
    assert client.patch(f"/api/v1/plugins/focus-timer/sessions/{fs['session_id']}", headers=auth_headers, json={"summary": "架构设计B"}).status_code == 200
    assert client.post("/api/v1/plugins/focus-timer/sessions/batch", headers=auth_headers, json={"action": "delete", "session_ids": [fs["session_id"]]}).status_code == 200

    # flashcard-review
    _enable(client, auth_headers, "flashcard-review")
    assert client.get("/api/v1/plugins/flashcard-review/due?q=test&art_type=article", headers=auth_headers).status_code == 200
    assert client.get("/api/v1/plugins/flashcard-review/progress", headers=auth_headers).status_code == 200
    assert client.post("/api/v1/plugins/flashcard-review/progress/reset", headers=auth_headers, json={"reset_all": True}).status_code == 200


def test_knowledge_and_tool_plugins_filter_batch_delete(client: TestClient, auth_headers: dict[str, str]):
    # web-clipper
    _enable(client, auth_headers, "web-clipper")
    wc = client.post(
        "/api/v1/plugins/web-clipper/save",
        headers=auth_headers,
        json={"title": "Clip Alpha", "content": "Clip body", "target": "knowledge", "source_url": "https://example.com/a"},
    ).json()["data"]
    assert len(client.get("/api/v1/plugins/web-clipper/history?q=Alpha&target=knowledge", headers=auth_headers).json()["data"]["items"]) == 1
    assert client.post("/api/v1/plugins/web-clipper/history/batch", headers=auth_headers, json={"action": "delete", "clip_ids": [wc["clip_id"]]}).json()["data"]["deleted"] == 1

    # ocr-clipper
    _enable(client, auth_headers, "ocr-clipper")
    oc = client.post(
        "/api/v1/plugins/ocr-clipper/save",
        headers=auth_headers,
        json={"title": "OCR Beta", "content": "OCR text", "target": "record"},
    ).json()["data"]
    assert len(client.get("/api/v1/plugins/ocr-clipper/history?q=Beta&target=record", headers=auth_headers).json()["data"]["items"]) == 1
    assert client.post("/api/v1/plugins/ocr-clipper/history/batch", headers=auth_headers, json={"action": "delete", "item_ids": [oc["item_id"]]}).json()["data"]["deleted"] == 1

    # im-bot-gateway
    _enable(client, auth_headers, "im-bot-gateway")
    assert client.post("/api/v1/plugins/im-bot-gateway/simulate", headers=auth_headers, json={"payload": {"text": "/help"}}).status_code == 200
    logs = client.get("/api/v1/plugins/im-bot-gateway/logs?q=/help&platform=webhook", headers=auth_headers).json()["data"]["items"]
    assert len(logs) >= 1
    assert client.post("/api/v1/plugins/im-bot-gateway/logs/batch", headers=auth_headers, json={"action": "delete", "log_ids": [logs[0]["id"]]}).json()["data"]["deleted"] == 1

    # secret-redactor
    _enable(client, auth_headers, "secret-redactor")
    assert client.get("/api/v1/plugins/secret-redactor/scan?q=nonexistent", headers=auth_headers).status_code == 200
    assert client.get("/api/v1/plugins/secret-redactor/history?q=nonexistent", headers=auth_headers).status_code == 200
    assert client.delete("/api/v1/plugins/secret-redactor/history", headers=auth_headers).status_code == 200

    # obsidian-notion-bridge
    _enable(client, auth_headers, "obsidian-notion-bridge")
    onb = client.post(
        "/api/v1/plugins/obsidian-notion-bridge/import/commit",
        headers=auth_headers,
        json={"items": [{"title": "ObsidianNoteX", "content": "# Hi", "tags": ["onb"]}], "target": "knowledge"},
    ).json()["data"]
    eid = onb["items"][0]["entry_id"]
    assert len(client.get("/api/v1/plugins/obsidian-notion-bridge/history?q=ObsidianNoteX", headers=auth_headers).json()["data"]["items"]) == 1
    assert client.delete(f"/api/v1/plugins/obsidian-notion-bridge/history/{eid}", headers=auth_headers).status_code == 200

    # semantic-linker
    _enable(client, auth_headers, "semantic-linker")
    assert client.get("/api/v1/plugins/semantic-linker/suggestions?q=Obsidian", headers=auth_headers).status_code == 200
    a1 = client.post("/api/v1/knowledge/articles", headers=auth_headers, json={"title": "SL Source", "type": "article", "content": "Testing semantic batch"}).json()["data"]
    a2 = client.post("/api/v1/knowledge/articles", headers=auth_headers, json={"title": "SL Target", "type": "article", "content": "Target body"}).json()["data"]
    bl = client.post(
        "/api/v1/plugins/semantic-linker/apply-links-batch",
        headers=auth_headers,
        json={"items": [{"source_type": "knowledge", "source_id": a1["id"], "target_title": "SL Target"}]},
    )
    assert bl.status_code == 200 and bl.json()["data"]["applied_count"] == 1
    assert client.delete(f"/api/v1/knowledge/articles/{a1['id']}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/knowledge/articles/{a2['id']}", headers=auth_headers).status_code == 200

    # project-retro-aggregator
    _enable(client, auth_headers, "project-retro-aggregator")
    proj = client.post("/api/v1/projects", headers=auth_headers, json={"name": "RetroProjZ"}).json()["data"]
    rt = client.post(
        "/api/v1/plugins/project-retro-aggregator/save",
        headers=auth_headers,
        json={"project_id": proj["id"], "target": "knowledge", "title": "Retro的白皮书", "content": "总结内容"},
    ).json()["data"]
    assert len(client.get("/api/v1/plugins/project-retro-aggregator/history?q=RetroProjZ", headers=auth_headers).json()["data"]["items"]) == 1
    assert client.delete(f"/api/v1/plugins/project-retro-aggregator/history/{rt['retro_id']}", headers=auth_headers).status_code == 200

    # ical-agenda
    _enable(client, auth_headers, "ical-agenda")
    assert client.delete("/api/v1/plugins/ical-agenda/events/imported", headers=auth_headers).status_code == 200
