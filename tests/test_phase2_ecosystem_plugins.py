from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

PHASE2_PLUGINS = {
    "focus-timer",
    "snippet-vault",
    "rss-digest",
    "flashcard-review",
    "ical-agenda",
    "git-activity-sync",
    "vault-janitor",
}


def test_all_seventeen_plugins_healthy_and_phase2_disable_guards(
    client: TestClient, auth_headers: dict[str, str]
):
    res = client.get("/api/v1/plugins", headers=auth_headers)
    assert res.status_code == 200
    items = {p["id"]: p for p in res.json()["data"]["items"]}
    assert len(items) >= 17
    for pid in PHASE2_PLUGINS:
        assert pid in items
        assert items[pid]["load_error"] is None
        assert items[pid]["enabled"] is True

    # Disable guard immediately enforces 403 E-4004
    assert client.post("/api/v1/plugins/focus-timer/disable", headers=auth_headers).status_code == 200
    blocked = client.get("/api/v1/plugins/focus-timer/sessions", headers=auth_headers)
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "E-4004"
    assert client.post("/api/v1/plugins/focus-timer/enable", headers=auth_headers).status_code == 200


def test_focus_timer_and_snippet_vault_end_to_end(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    proj = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "研发专项", "slug": "dev-special"},
    ).json()["data"]
    task = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "完成番茄钟集成", "project_id": proj["id"], "status": "doing"},
    ).json()["data"]

    # Focus session with auto-create work record
    sess = client.post(
        "/api/v1/plugins/focus-timer/sessions",
        headers=auth_headers,
        json={
            "duration_minutes": 25,
            "mode": "focus",
            "project_id": proj["id"],
            "task_id": task["id"],
            "summary": "实现倒计时与工作记录联动",
            "tags": ["focus", "backend"],
            "save_as_record": True,
        },
    )
    assert sess.status_code == 201
    sdata = sess.json()["data"]["session"]
    assert sdata["record_id"]
    assert (isolated_env["data"] / "plugins" / "focus-timer" / "sessions.json").is_file()

    listed = client.get("/api/v1/plugins/focus-timer/sessions", headers=auth_headers).json()["data"]
    assert listed["stats"]["today_minutes"] >= 25
    assert listed["stats"]["total_sessions"] == 1

    # Delete session cleanly
    assert client.delete(f"/api/v1/plugins/focus-timer/sessions/{sdata['session_id']}", headers=auth_headers).status_code == 200

    # Snippet Vault starts empty, rejects bad payload, seeds presets idempotently, saves to record
    empty_snips = client.get("/api/v1/plugins/snippet-vault/snippets", headers=auth_headers).json()["data"]
    assert empty_snips["total"] == 0
    assert client.post("/api/v1/plugins/snippet-vault/snippets", headers=auth_headers, json={"title": "", "code": ""}).status_code == 400

    assert client.post("/api/v1/plugins/snippet-vault/snippets/seed-presets", headers=auth_headers).status_code == 200
    assert client.post("/api/v1/plugins/snippet-vault/snippets/seed-presets", headers=auth_headers).status_code == 200
    snips = client.get("/api/v1/plugins/snippet-vault/snippets", headers=auth_headers).json()["data"]
    assert snips["total"] == 4

    custom = client.post(
        "/api/v1/plugins/snippet-vault/snippets",
        headers=auth_headers,
        json={"title": "查看容器日志", "language": "docker", "code": "docker logs -f --tail {{LINES}} {{CONTAINER}}", "pinned": True},
    )
    assert custom.status_code == 201
    sid = custom.json()["data"]["snippet_id"]
    assert client.post(f"/api/v1/plugins/snippet-vault/snippets/{sid}/use", headers=auth_headers).json()["data"]["use_count"] == 1
    to_rec = client.post(f"/api/v1/plugins/snippet-vault/snippets/{sid}/to-record", headers=auth_headers)
    assert to_rec.status_code == 200


def test_rss_digest_ssrf_parse_scheduler_and_flashcard_sm2(
    client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    # Verify rss-digest registered scheduler job
    jobs = client.get("/api/v1/plugins/scheduler/jobs", headers=auth_headers).json()["data"]["items"]
    assert any(j["plugin_id"] == "rss-digest" for j in jobs)

    # SSRF blocks loopback RSS URL
    bad_feed = client.post(
        "/api/v1/plugins/rss-digest/feeds",
        headers=auth_headers,
        json={"name": "Internal", "url": "http://127.0.0.1:8081/rss.xml"},
    )
    assert bad_feed.status_code == 400
    assert bad_feed.json()["code"] == "E-4003"

    # Mock public DNS + RSS XML response
    rss_mod = sys.modules["worklog_plugin_rss_digest"]
    orig_client = httpx.Client
    monkeypatch.setattr(rss_mod.socket, "getaddrinfo", lambda h, p, type=0: [(2, 1, 6, "", ("93.184.216.34", p))])

    sample_rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Engineering Feed</title>
      <item>
        <title>SQLite WAL Best Practices</title>
        <link>https://example.com/sqlite-wal</link>
        <description>&lt;p&gt;Using WAL improves concurrent read throughput.&lt;/p&gt;</description>
        <pubDate>Thu, 03 Dec 2026 08:00:00 GMT</pubDate>
      </item>
    </channel></rss>"""

    def fake_rss_client(*args, **kwargs):
        return orig_client(transport=httpx.MockTransport(lambda req: httpx.Response(200, text=sample_rss)))

    monkeypatch.setattr(rss_mod.httpx, "Client", fake_rss_client)
    added = client.post(
        "/api/v1/plugins/rss-digest/feeds",
        headers=auth_headers,
        json={"name": "EngBlog", "url": "https://example.com/feed.xml", "tags": ["sqlite"]},
    )
    assert added.status_code == 201
    feed_id = added.json()["data"]["id"]

    fetched = client.post("/api/v1/plugins/rss-digest/fetch", headers=auth_headers, json={"feed_id": feed_id})
    assert fetched.status_code == 200
    items = client.get("/api/v1/plugins/rss-digest/items", headers=auth_headers).json()["data"]["items"]
    assert len(items) == 1
    assert "concurrent read throughput" in items[0]["summary"]

    # Digest summary (offline deterministic fallback) & save to knowledge base
    dig = client.post("/api/v1/plugins/rss-digest/summarize-digest", headers=auth_headers, json={"use_ai": False})
    assert dig.status_code == 200
    assert "SQLite WAL" in dig.json()["data"]["digest_markdown"]

    saved_ka = client.post(
        "/api/v1/plugins/rss-digest/save-item",
        headers=auth_headers,
        json={"title": items[0]["title"], "link": items[0]["link"], "summary": items[0]["summary"], "tags": ["rss"]},
    )
    assert saved_ka.status_code == 201
    art_id = saved_ka.json()["data"]["id"]

    # Flashcard review picks up the saved knowledge article
    due = client.get("/api/v1/plugins/flashcard-review/due", headers=auth_headers).json()["data"]
    assert any(c["article_id"] == art_id for c in due["cards"])

    quiz = client.post(
        "/api/v1/plugins/flashcard-review/quiz",
        headers=auth_headers,
        json={"article_id": art_id, "use_ai": False},
    )
    assert quiz.status_code == 200
    assert quiz.json()["data"]["question"]

    graded = client.post(
        "/api/v1/plugins/flashcard-review/grade",
        headers=auth_headers,
        json={"article_id": art_id, "quality": 5},
    )
    assert graded.status_code == 200
    assert graded.json()["data"]["interval_days"] >= 1


def test_ical_agenda_git_activity_and_vault_janitor(
    client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    # Create task with due date + milestone for ICS subscription feed
    proj = client.post("/api/v1/projects", headers=auth_headers, json={"name": "日历测试", "slug": "cal-test"}).json()["data"]
    client.post(f"/api/v1/projects/{proj['id']}/milestones", headers=auth_headers, json={"title": "发布里程碑", "target_date": "2026-12-20"})
    client.post("/api/v1/tasks", headers=auth_headers, json={"title": "周度架构评审", "due_date": "2026-12-10", "project_id": proj["id"]})

    # Public ICS feed rejects missing/invalid token, succeeds once rotated
    assert client.get("/api/v1/plugins/ical-agenda/feed.ics?token=wrong").status_code == 401
    rot = client.post("/api/v1/plugins/ical-agenda/token/rotate", headers=auth_headers).json()["data"]
    feed = client.get(rot["feed_path"])
    assert feed.status_code == 200
    assert "BEGIN:VCALENDAR" in feed.text
    assert "周度架构评审" in feed.text
    assert "发布里程碑" in feed.text

    # Disable plugin -> public ICS feed enforces 403 E-4004
    client.post("/api/v1/plugins/ical-agenda/disable", headers=auth_headers)
    assert client.get(rot["feed_path"]).status_code == 403
    client.post("/api/v1/plugins/ical-agenda/enable", headers=auth_headers)

    # Import external ICS text + save agenda meeting record
    ext_ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
        "SUMMARY:产品对齐会\r\nDTSTART:20261203T020000Z\r\nDTEND:20261203T030000Z\r\n"
        "END:VEVENT\r\nEND:VCALENDAR"
    )
    imp = client.post("/api/v1/plugins/ical-agenda/import-ics", headers=auth_headers, data={"raw_ics": ext_ics})
    assert imp.status_code == 200
    assert imp.json()["data"]["count"] == 1
    assert client.post("/api/v1/plugins/ical-agenda/save-agenda-note", headers=auth_headers, json={"date": "2026-12-03"}).status_code == 200

    # Git activity sync: SSRF check + mocked GitHub remote fetch + git log parser + save
    git_mod = sys.modules["worklog_plugin_git_activity_sync"]
    orig_client = httpx.Client
    monkeypatch.setattr(git_mod.socket, "getaddrinfo", lambda h, p, type=0: [(2, 1, 6, "", ("140.82.112.6", p))])

    def fake_git_client(*args, **kwargs):
        payload = [
            {
                "sha": "abc1234567",
                "commit": {
                    "message": "feat: add plugin hot reload",
                    "author": {"name": "dev", "date": "2026-12-03T10:00:00Z"},
                },
            }
        ]
        return orig_client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=payload)))

    monkeypatch.setattr(git_mod.httpx, "Client", fake_git_client)
    remote = client.post(
        "/api/v1/plugins/git-activity-sync/fetch-remote",
        headers=auth_headers,
        json={"repo": "owner/worklog"},
    )
    assert remote.status_code == 200
    assert remote.json()["data"]["total"] == 1

    syn_git = client.post(
        "/api/v1/plugins/git-activity-sync/synthesize",
        headers=auth_headers,
        json={"repo_name": "owner/worklog", "date": "2026-12-03", "commits": remote.json()["data"]["commits"], "use_ai": False},
    )
    assert syn_git.status_code == 200
    assert "plugin hot reload" in syn_git.json()["data"]["markdown"]
    assert client.post(
        "/api/v1/plugins/git-activity-sync/save",
        headers=auth_headers,
        json={"date": "2026-12-03", "title": "Git 每日提交总结", "content": syn_git.json()["data"]["markdown"], "tags": ["git"]},
    ).status_code == 200

    # Vault janitor: detects dangling link, orphan article, similar tags, and merges/marks read cleanly
    a1 = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"type": "article", "title": "孤立未读剪藏", "content": "包含悬空链接 [[不存在的页面]]", "tags": ["Docker"], "reading_status": "unread"},
    ).json()["data"]
    a2 = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"type": "memory", "title": "相似标签测试", "content": "内容", "tags": ["docker"]},
    ).json()["data"]

    scan = client.get("/api/v1/plugins/vault-janitor/scan?stale_days=0", headers=auth_headers)
    assert scan.status_code == 200
    sdata = scan.json()["data"]
    assert any(d["target_title"] == "不存在的页面" for d in sdata["dangling_links"])
    assert any(o["id"] == a2["id"] for o in sdata["orphan_articles"])
    assert any(u["id"] == a1["id"] for u in sdata["stale_unread"])
    assert len(sdata["similar_tags"]) >= 1

    pair = sdata["similar_tags"][0]
    mres = client.post(
        "/api/v1/plugins/vault-janitor/fix/merge-tags",
        headers=auth_headers,
        json={"source_tag_id": pair["source_tag"]["id"], "target_tag_id": pair["target_tag"]["id"]},
    )
    assert mres.status_code == 200
    mr = client.post(
        "/api/v1/plugins/vault-janitor/fix/mark-read",
        headers=auth_headers,
        json={"article_ids": [a1["id"]]},
    )
    assert mr.status_code == 200
    assert mr.json()["data"]["count"] == 1

    # Final integrity check confirms zero SSOT drift across all operations
    assert client.get("/api/v1/system/integrity-check", headers=auth_headers).json()["data"]["is_consistent"] is True
