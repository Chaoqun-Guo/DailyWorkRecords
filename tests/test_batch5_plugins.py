from __future__ import annotations

import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.services.llm_service import LLMService

BATCH5_IDS = {
    "meeting-action-extractor",
    "obsidian-notion-bridge",
    "reading-tracker",
    "secret-redactor",
    "automation-rules",
}


def test_batch5_plugins_registered_disable_enable_and_require_auth(client: TestClient, auth_headers: dict[str, str]):
    res = client.get("/api/v1/plugins", headers=auth_headers)
    assert res.status_code == 200
    items = res.json()["data"]["items"]
    by_id = {p["id"]: p for p in items}
    assert BATCH5_IDS.issubset(by_id.keys())
    for pid in BATCH5_IDS:
        assert by_id[pid]["has_backend"] is True
        assert by_id[pid]["has_frontend"] is True
        assert by_id[pid]["enabled"] is True

    # All plugin endpoints enforce JWT authentication
    assert client.post("/api/v1/plugins/meeting-action-extractor/extract", json={"raw_text": "hello"}).status_code == 401
    assert client.get("/api/v1/plugins/obsidian-notion-bridge/export/bundle").status_code == 401
    assert client.get("/api/v1/plugins/reading-tracker/books").status_code == 401
    assert client.get("/api/v1/plugins/secret-redactor/scan").status_code == 401
    assert client.get("/api/v1/plugins/automation-rules/rules").status_code == 401

    # Disabling a plugin immediately blocks its API routes with 403 E-4004 and removes it from active list
    dis = client.post("/api/v1/plugins/reading-tracker/disable", headers=auth_headers)
    assert dis.status_code == 200
    blocked = client.get("/api/v1/plugins/reading-tracker/books", headers=auth_headers)
    assert blocked.status_code == 403
    assert blocked.json().get("code") == "E-4004"

    active_ids = {p["id"] for p in client.get("/api/v1/plugins/active", headers=auth_headers).json()["data"]["items"]}
    assert "reading-tracker" not in active_ids

    en = client.post("/api/v1/plugins/reading-tracker/enable", headers=auth_headers)
    assert en.status_code == 200
    assert client.get("/api/v1/plugins/reading-tracker/books", headers=auth_headers).status_code == 200


def test_meeting_action_extractor_full_closed_loop_ai_validation_and_pruning(
    client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    proj = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "插件闭环测试项目", "description": "验证会议联动"},
    )
    assert proj.status_code == 201
    proj_id = proj.json()["data"]["id"]

    # 1. Mock AI extraction with fenced JSON + unlimited max_tokens (default 0 -> None)
    captured: dict[str, object] = {}

    def fake_chat(self, messages, **kwargs):
        captured["max_tokens"] = kwargs.get("max_tokens")
        return {
            "available": True,
            "content": """```json
{
  "summary": "完成插件发布方案评审，确定周内灰度。",
  "decisions": ["统一插件接口返回 ok_response 标准信封"],
  "action_items": [
    {"title": "完善自动化规则单测", "owner": "张三", "due_date": "2026-12-12", "priority": "P0"},
    {"title": "同步更新用户手册", "owner": "李四", "due_date": "", "priority": "P2"}
  ],
  "risks": [{"title": "历史配置兼容性风险", "severity": "high", "detail": "升级前需验证旧配置迁移"}]
}
```""",
        }

    monkeypatch.setattr(LLMService, "is_configured", lambda self: True)
    monkeypatch.setattr(LLMService, "chat", fake_chat)

    ext_ai = client.post(
        "/api/v1/plugins/meeting-action-extractor/extract",
        headers=auth_headers,
        json={"title": "插件发布评审", "meeting_date": "2026-12-06", "project_id": proj_id, "raw_text": "原始会议记录", "use_ai": True},
    )
    assert ext_ai.status_code == 200
    assert captured["max_tokens"] is None
    edata = ext_ai.json()["data"]
    assert edata["used_ai"] is True
    assert len(edata["action_items"]) == 2

    # 2. Invalid commit parameters rejected cleanly (400)
    bad_commit = client.post(
        "/api/v1/plugins/meeting-action-extractor/commit",
        headers=auth_headers,
        json={"title": "无效日期测试", "meeting_date": "not-a-date", "save_record": True},
    )
    assert bad_commit.status_code == 400

    # 3. Commit across Records + Tasks + Problems linked to Project
    commit = client.post(
        "/api/v1/plugins/meeting-action-extractor/commit",
        headers=auth_headers,
        json={
            "title": "插件发布评审纪要",
            "meeting_date": "2026-12-06",
            "attendees": "张三, 李四",
            "project_id": proj_id,
            "summary": edata["summary"],
            "decisions": edata["decisions"],
            "action_items": edata["action_items"],
            "risks": edata["risks"],
            "save_record": True,
            "create_tasks": True,
            "create_problems": True,
        },
    )
    assert commit.status_code in (200, 201)
    cdata = commit.json()["data"]
    rec_id = cdata["record_id"]
    assert rec_id
    assert len(cdata["tasks"]) == 2
    assert len(cdata["problems"]) == 1

    # Verify core entities exist in Worklog services & survive rebuild-index
    rec = client.get(f"/api/v1/records/{rec_id}", headers=auth_headers).json()["data"]
    assert rec["type"] == "meeting" and rec["project_id"] == proj_id
    tasks = client.get(f"/api/v1/tasks?project_id={proj_id}", headers=auth_headers).json()["data"]["items"]
    assert {t["id"] for t in tasks} >= {t["id"] for t in cdata["tasks"]}
    probs = client.get(f"/api/v1/problems?project_id={proj_id}", headers=auth_headers).json()["data"]["items"]
    assert {p["id"] for p in probs} >= {p["id"] for p in cdata["problems"]}

    assert client.post("/api/v1/backup/rebuild-index", headers=auth_headers).status_code == 200
    assert client.get("/api/v1/system/integrity-check", headers=auth_headers).json()["data"]["is_consistent"] is True

    # 4. Soft-delete meeting record -> history automatically hides orphaned entry
    assert client.delete(f"/api/v1/records/{rec_id}", headers=auth_headers).status_code == 200
    hist = client.get("/api/v1/plugins/meeting-action-extractor/history", headers=auth_headers).json()["data"]
    assert all(it["record_id"] != rec_id for it in hist["items"])


def test_obsidian_notion_bridge_multi_format_wikilink_and_export_closed_loop(
    client: TestClient, auth_headers: dict[str, str]
):
    # 1. ZIP import with Obsidian frontmatter + Notion UUID + code-block wikilink exclusion + traversal guard
    md_zip_buf = io.BytesIO()
    with zipfile.ZipFile(md_zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("__MACOSX/._skip.md", "ignored")
        zf.writestr("../evil.md", "should be skipped")
        zf.writestr(
            "Target Note 0123456789abcdef0123456789abcdef.md",
            "---\ntags: [arch, bridge]\nurl: https://example.com/spec\n---\n\n这是目标知识节点正文。\n",
        )
        zf.writestr(
            "Source Note.md",
            "# 来源笔记\n\n关联参考 [[Target Note|目标别名]] 与 `[[InlineCodeIgnored]]`。\n```\n[[FencedIgnored]]\n```\n",
        )

    prev = client.post(
        "/api/v1/plugins/obsidian-notion-bridge/import/preview",
        headers=auth_headers,
        files={"file": ("export.zip", md_zip_buf.getvalue(), "application/zip")},
        data={"source_format": "auto"},
    )
    assert prev.status_code == 200
    pdata = prev.json()["data"]
    assert pdata["total_parsed"] == 2
    src_item = next(it for it in pdata["items"] if it["title"] == "Source Note")
    tgt_item = next(it for it in pdata["items"] if it["title"] == "Target Note")
    assert src_item["wikilinks"] == ["Target Note"]
    assert tgt_item["source_url"] == "https://example.com/spec"

    commit = client.post(
        "/api/v1/plugins/obsidian-notion-bridge/import/commit",
        headers=auth_headers,
        json={
            "items": pdata["items"],
            "target": "knowledge",
            "reading_status": "reading",
            "link_wikilinks": True,
            "extra_tags": ["bridge-e2e"],
        },
    )
    assert commit.status_code in (200, 201)
    cdata = commit.json()["data"]
    assert cdata["imported_count"] == 2
    assert cdata["wikilinks_linked"] >= 1

    # Verify manual wikilink really created outgoing/backlink relation in Knowledge Graph
    src_id = next(e["entity_id"] for e in cdata["items"] if e["title"] == "Source Note")
    tgt_id = next(e["entity_id"] for e in cdata["items"] if e["title"] == "Target Note")
    src_art = client.get(f"/api/v1/knowledge/articles/{src_id}", headers=auth_headers).json()["data"]
    tgt_art = client.get(f"/api/v1/knowledge/articles/{tgt_id}", headers=auth_headers).json()["data"]
    assert any(lnk["target_id"] == tgt_id for lnk in src_art["outgoing_links"])
    assert any(lnk["source_id"] == src_id for lnk in tgt_art["backlinks"])

    # 2. Bookmarks HTML import preview (folder hierarchy tags + javascript: URL filtered safely)
    bookmarks_html = """<!DOCTYPE NETSCAPE-Bookmark-file-1>
    <DL><p>
      <DT><H3>Engineering</H3>
      <DL><p>
        <DT><A HREF="https://sqlite.org/fts5.html">SQLite FTS5</A>
        <DD>Full-text search documentation
        <DT><A HREF="javascript:alert(1)">XSS Bookmark</A>
      </DL><p>
    </DL><p>"""
    bm_prev = client.post(
        "/api/v1/plugins/obsidian-notion-bridge/import/preview",
        headers=auth_headers,
        data={"pasted_text": bookmarks_html, "source_format": "bookmarks_html"},
    )
    assert bm_prev.status_code == 200
    bm_items = bm_prev.json()["data"]["items"]
    assert len(bm_items) == 1
    assert bm_items[0]["title"] == "SQLite FTS5"
    assert "Engineering" in bm_items[0]["tags"]

    # 3. Export bundle contains Markdown files + YAML frontmatter; integrity stays consistent
    exp = client.get("/api/v1/plugins/obsidian-notion-bridge/export/bundle?scope=all", headers=auth_headers)
    assert exp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(exp.content), "r") as zf:
        names = zf.namelist()
        assert any("Target Note" in n for n in names)
        raw_md = zf.read(next(n for n in names if "Target Note" in n)).decode("utf-8")
        assert "title:" in raw_md and "这是目标知识节点正文" in raw_md

    assert client.post("/api/v1/backup/rebuild-index", headers=auth_headers).status_code == 200
    assert client.get("/api/v1/system/integrity-check", headers=auth_headers).json()["data"]["is_consistent"] is True

    # Soft-delete Source Note -> bridge history hides deleted entity cleanly
    assert client.delete(f"/api/v1/knowledge/articles/{src_id}", headers=auth_headers).status_code == 200
    b_hist = client.get("/api/v1/plugins/obsidian-notion-bridge/history", headers=auth_headers).json()["data"]
    assert all(it["entity_id"] != src_id for it in b_hist["items"])


def test_reading_tracker_closed_loop_excerpts_sync_pagination_and_digest(
    client: TestClient, auth_headers: dict[str, str]
):
    kb = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"type": "article", "title": "分布式系统精读长文", "content": "Paxos & Raft", "reading_status": "unread"},
    )
    assert kb.status_code == 201
    art_id = kb.json()["data"]["id"]

    created = client.post(
        "/api/v1/plugins/reading-tracker/books",
        headers=auth_headers,
        json={
            "title": "DDIA 研读",
            "author": "Martin",
            "category": "技术书籍",
            "total_units": 100,
            "current_unit": 20,
            "unit_label": "页",
            "status": "reading",
            "linked_article_id": art_id,
            "tags": ["分布式"],
        },
    )
    assert created.status_code in (200, 201)
    book_id = created.json()["data"]["item"]["id"]

    # Linked article automatically synced to 'reading'
    assert client.get(f"/api/v1/knowledge/articles/{art_id}", headers=auth_headers).json()["data"]["reading_status"] == "reading"

    # Add excerpts targeting both record and knowledge
    ex_rec = client.post(
        f"/api/v1/plugins/reading-tracker/books/{book_id}/excerpts",
        headers=auth_headers,
        json={"chapter": "第5章", "page_ref": "P152", "quote": "线性一致性成本很高", "thought": "需按业务权衡", "save_to": "record"},
    )
    assert ex_rec.status_code in (200, 201)
    rec_id = ex_rec.json()["data"]["excerpt"]["saved_entity_id"]
    assert client.get(f"/api/v1/records/{rec_id}", headers=auth_headers).status_code == 200

    ex_kb = client.post(
        f"/api/v1/plugins/reading-tracker/books/{book_id}/excerpts",
        headers=auth_headers,
        json={"chapter": "第7章", "page_ref": "P220", "quote": "弱隔离级别幻读陷阱", "thought": "需加索引锁", "save_to": "knowledge"},
    )
    assert ex_kb.status_code in (200, 201)
    kb_ex_id = ex_kb.json()["data"]["excerpt"]["saved_entity_id"]
    assert client.get(f"/api/v1/knowledge/articles/{kb_ex_id}", headers=auth_headers).status_code == 200

    # Generate digest and save to Knowledge Base
    dig = client.post(
        f"/api/v1/plugins/reading-tracker/books/{book_id}/digest",
        headers=auth_headers,
        json={"use_ai": False, "save_to_knowledge": True},
    )
    assert dig.status_code == 200
    ddata = dig.json()["data"]
    assert "线性一致性" in ddata["summary"] and "弱隔离级别" in ddata["summary"]
    assert ddata["saved_article"]["id"]

    # Finish reading -> auto marks finished and updates linked KB article reading_status to 'read'
    fin = client.patch(
        f"/api/v1/plugins/reading-tracker/books/{book_id}",
        headers=auth_headers,
        json={"current_unit": 100},
    )
    assert fin.status_code == 200
    assert fin.json()["data"]["item"]["status"] == "finished"
    assert client.get(f"/api/v1/knowledge/articles/{art_id}", headers=auth_headers).json()["data"]["reading_status"] == "read"

    # Pagination & search across multiple books
    for idx in range(4):
        client.post(
            "/api/v1/plugins/reading-tracker/books",
            headers=auth_headers,
            json={"title": f"分页测试读物-{idx}", "status": "want", "total_units": 50},
        )
    p1 = client.get("/api/v1/plugins/reading-tracker/books?page=1&page_size=2", headers=auth_headers).json()["data"]
    p2 = client.get("/api/v1/plugins/reading-tracker/books?page=2&page_size=2", headers=auth_headers).json()["data"]
    assert len(p1["items"]) == 2 and len(p2["items"]) == 2
    assert {b["id"] for b in p1["items"]}.isdisjoint({b["id"] for b in p2["items"]})
    assert client.get("/api/v1/system/integrity-check", headers=auth_headers).json()["data"]["is_consistent"] is True


def test_secret_redactor_closed_loop_multi_entity_masking_and_rescan(
    client: TestClient, auth_headers: dict[str, str]
):
    fake_sk = "sk-live-9876543210abcdefghijklmnop"
    fake_gh = "ghp_ABCDEF1234567890abcdef123456"
    fake_db = "postgres://admin:superpass123@10.0.0.5/prod"
    fake_custom = "ACME_SEC_topsecret9988"

    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "泄露配置测试记录", "content": f"OPENAI_API_KEY={fake_sk}\nDB={fake_db}\nTOKEN={fake_custom}", "type": "note"},
    )
    assert rec.status_code == 201
    rec_id = rec.json()["data"]["id"]

    kb = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"type": "article", "title": "GitHub 发布配置指南", "content": f"token={fake_gh}\nnode=192.168.10.22"},
    )
    assert kb.status_code == 201
    kb_id = kb.json()["data"]["id"]

    # Scan with custom prefix configured
    scan = client.get("/api/v1/plugins/secret-redactor/scan?custom_prefixes=ACME_SEC_", headers=auth_headers)
    assert scan.status_code == 200
    sdata = scan.json()["data"]
    assert sdata["summary"]["findings_count"] >= 5
    dumped = json.dumps(sdata, ensure_ascii=False)
    for raw_secret in (fake_sk, fake_gh, "superpass123", fake_custom):
        assert raw_secret not in dumped, f"Raw secret leaked in /scan payload: {raw_secret}"

    # Redact both record (placeholder) and knowledge (stars)
    r_red = client.post(
        "/api/v1/plugins/secret-redactor/redact-entity",
        headers=auth_headers,
        json={"entity_type": "record", "entity_id": rec_id, "mask_style": "placeholder", "custom_prefixes": "ACME_SEC_"},
    )
    assert r_red.status_code == 200 and r_red.json()["data"]["redacted_count"] >= 3

    k_red = client.post(
        "/api/v1/plugins/secret-redactor/redact-entity",
        headers=auth_headers,
        json={"entity_type": "knowledge", "entity_id": kb_id, "mask_style": "stars"},
    )
    assert k_red.status_code == 200 and k_red.json()["data"]["redacted_count"] >= 2

    rec_after = client.get(f"/api/v1/records/{rec_id}", headers=auth_headers).json()["data"]
    kb_after = client.get(f"/api/v1/knowledge/articles/{kb_id}", headers=auth_headers).json()["data"]
    assert fake_sk not in rec_after["content"] and "[REDACTED:" in rec_after["content"]
    assert fake_gh not in kb_after["content"] and "****" in kb_after["content"]

    # Re-scan confirms 0 remaining findings across both entities
    rescan = client.get("/api/v1/plugins/secret-redactor/scan?custom_prefixes=ACME_SEC_", headers=auth_headers).json()["data"]
    assert not [it for it in rescan["items"] if it["entity_id"] in {rec_id, kb_id}]

    # History records redactions and respects delete pruning
    hist = client.get("/api/v1/plugins/secret-redactor/history", headers=auth_headers).json()["data"]
    assert {it["entity_id"] for it in hist["items"]} >= {rec_id, kb_id}
    assert client.delete(f"/api/v1/records/{rec_id}", headers=auth_headers).status_code == 200
    hist_after = client.get("/api/v1/plugins/secret-redactor/history", headers=auth_headers).json()["data"]
    assert all(it["entity_id"] != rec_id for it in hist_after["items"])
    assert client.get("/api/v1/system/integrity-check", headers=auth_headers).json()["data"]["is_consistent"] is True


def test_automation_rules_all_trigger_action_pairs_and_closed_loop(
    client: TestClient, auth_headers: dict[str, str]
):
    # 1. Seed entities for all triggers
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "接口性能压测优化", "content": "需要压测排查", "tags": ["压测待办"]},
    )
    assert rec.status_code == 201

    kb = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"type": "article", "title": "Rust 异步运行时原理", "content": "Tokio work-stealing", "reading_status": "unread", "tags": ["深度精读"]},
    )
    assert kb.status_code == 201
    kb_id = kb.json()["data"]["id"]

    overdue_task = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "历史逾期部署任务", "due_date": "2020-01-01", "status": "todo", "priority": "P0"},
    )
    assert overdue_task.status_code == 201

    # 2. Create 3 rules covering distinct triggers & actions
    r1 = client.post(
        "/api/v1/plugins/automation-rules/rules",
        headers=auth_headers,
        json={
            "name": "压测待办转任务",
            "enabled": True,
            "trigger_type": "record_with_tag",
            "trigger_param": {"tag_or_keyword": "压测待办"},
            "action_type": "create_task",
            "action_param": {"priority": "P0", "due_offset_days": 1, "title_prefix": "[自动] "},
        },
    ).json()["data"]["rule"]

    r2 = client.post(
        "/api/v1/plugins/automation-rules/rules",
        headers=auth_headers,
        json={
            "name": "精读标签自动改在读",
            "enabled": True,
            "trigger_type": "knowledge_with_tag",
            "trigger_param": {"tag_or_keyword": "深度精读"},
            "action_type": "mark_knowledge_status",
            "action_param": {"reading_status": "reading"},
        },
    ).json()["data"]["rule"]

    r3 = client.post(
        "/api/v1/plugins/automation-rules/rules",
        headers=auth_headers,
        json={
            "name": "逾期任务生成提醒日志",
            "enabled": True,
            "trigger_type": "task_overdue",
            "trigger_param": {"max_items": 5},
            "action_type": "create_record",
            "action_param": {"record_type": "log", "tags": ["逾期巡检"]},
        },
    ).json()["data"]["rule"]

    # 3. Dry-run does NOT mutate DB or consume idempotency
    dry = client.post(f"/api/v1/plugins/automation-rules/rules/{r1['id']}/run?dry_run=true", headers=auth_headers)
    assert dry.status_code == 200
    assert dry.json()["data"]["matched_count"] == 1
    assert dry.json()["data"]["dry_run"] is True

    # 4. Run all enabled rules and verify real mutations across Tasks, Knowledge, and Records
    all1 = client.post("/api/v1/plugins/automation-rules/run-all", headers=auth_headers, json={"dry_run": False})
    assert all1.status_code == 200
    assert all1.json()["data"]["total_actions"] == 3

    tasks_after = client.get("/api/v1/tasks", headers=auth_headers).json()["data"]["items"]
    assert any("[自动] 接口性能压测优化" in t["title"] and t["priority"] == "P0" for t in tasks_after)

    kb_after = client.get(f"/api/v1/knowledge/articles/{kb_id}", headers=auth_headers).json()["data"]
    assert kb_after["reading_status"] == "reading"

    recs_after = client.get("/api/v1/records", headers=auth_headers).json()["data"]["items"]
    assert any("逾期任务提醒" in (r.get("title") or "") for r in recs_after)

    # 5. Re-run must be 100% idempotent (0 duplicate executions)
    all2 = client.post("/api/v1/plugins/automation-rules/run-all", headers=auth_headers, json={"dry_run": False})
    assert all2.status_code == 200
    assert all2.json()["data"]["total_actions"] == 0

    logs = client.get("/api/v1/plugins/automation-rules/logs?page=1&page_size=10", headers=auth_headers).json()["data"]
    assert logs["total"] >= 3

    # 6. Deleting rule cleans up fired ledger & leaves index consistent
    assert client.delete(f"/api/v1/plugins/automation-rules/rules/{r2['id']}", headers=auth_headers).status_code == 200
    assert client.post("/api/v1/backup/rebuild-index", headers=auth_headers).status_code == 200
    assert client.get("/api/v1/system/integrity-check", headers=auth_headers).json()["data"]["is_consistent"] is True


def test_automation_rules_filters_and_batch_operations(client, auth_headers):
    # Create two custom rules and verify default presets also exist
    c1 = client.post(
        "/api/v1/plugins/automation-rules/rules",
        headers=auth_headers,
        json={
            "name": "Alpha 紧急记录转任务",
            "description": "测试规则1",
            "enabled": True,
            "trigger_type": "record_with_tag",
            "trigger_param": {"tag_or_keyword": "紧急批量标签"},
            "action_type": "create_task",
            "action_param": {"priority": "P0", "due_offset_days": 0},
        },
    )
    assert c1.status_code == 200
    r1 = c1.json()["data"]["rule"]

    c2 = client.post(
        "/api/v1/plugins/automation-rules/rules",
        headers=auth_headers,
        json={
            "name": "Beta 知识归档状态更新",
            "description": "测试规则2",
            "enabled": False,
            "trigger_type": "knowledge_with_tag",
            "trigger_param": {"tag_or_keyword": "批量精读"},
            "action_type": "mark_knowledge_status",
            "action_param": {"reading_status": "read"},
        },
    )
    assert c2.status_code == 200
    r2 = c2.json()["data"]["rule"]

    # 1. Filters: source_kind, enabled, trigger_type, action_type, q, sort
    custom_only = client.get("/api/v1/plugins/automation-rules/rules?source_kind=custom", headers=auth_headers).json()["data"]["rules"]
    assert {r["id"] for r in custom_only} == {r1["id"], r2["id"]}

    preset_only = client.get("/api/v1/plugins/automation-rules/rules?source_kind=preset", headers=auth_headers).json()["data"]["rules"]
    assert len(preset_only) >= 3 and all(r["is_preset"] for r in preset_only)

    enabled_only = client.get("/api/v1/plugins/automation-rules/rules?enabled=enabled&source_kind=custom", headers=auth_headers).json()["data"]["rules"]
    assert [r["id"] for r in enabled_only] == [r1["id"]]

    by_trig_act = client.get(
        "/api/v1/plugins/automation-rules/rules?trigger_type=knowledge_with_tag&action_type=mark_knowledge_status",
        headers=auth_headers,
    ).json()["data"]["rules"]
    assert [r["id"] for r in by_trig_act] == [r2["id"]]

    by_q = client.get("/api/v1/plugins/automation-rules/rules?q=紧急批量标签", headers=auth_headers).json()["data"]["rules"]
    assert [r["id"] for r in by_q] == [r1["id"]]

    by_name = client.get("/api/v1/plugins/automation-rules/rules?source_kind=custom&sort=name", headers=auth_headers).json()["data"]["rules"]
    assert [r["id"] for r in by_name] == [r1["id"], r2["id"]]

    # 2. Batch enable, batch dry_run, batch run, batch disable, batch delete
    en_res = client.post(
        "/api/v1/plugins/automation-rules/rules/batch",
        headers=auth_headers,
        json={"ids": [r1["id"], r2["id"]], "action": "enable"},
    )
    assert en_res.status_code == 200 and en_res.json()["data"]["affected"] == 2

    # Seed matching record for r1 so batch dry_run and run both execute cleanly
    assert (
        client.post(
            "/api/v1/records",
            headers=auth_headers,
            json={"title": "紧急批量标签测试", "content": "处理线上故障", "type": "log", "tags": ["紧急批量标签"]},
        ).status_code
        == 201
    )

    dry_batch = client.post(
        "/api/v1/plugins/automation-rules/rules/batch",
        headers=auth_headers,
        json={"ids": [r1["id"], r2["id"]], "action": "dry_run"},
    )
    assert dry_batch.status_code == 200
    assert dry_batch.json()["data"]["rules_evaluated"] == 2
    assert dry_batch.json()["data"]["total_matched"] == 1

    run_batch = client.post(
        "/api/v1/plugins/automation-rules/rules/batch",
        headers=auth_headers,
        json={"ids": [r1["id"], r2["id"]], "action": "run"},
    )
    assert run_batch.status_code == 200
    assert run_batch.json()["data"]["total_actions"] == 1

    dis_res = client.post(
        "/api/v1/plugins/automation-rules/rules/batch",
        headers=auth_headers,
        json={"ids": [r1["id"], r2["id"]], "action": "disable"},
    )
    assert dis_res.status_code == 200 and dis_res.json()["data"]["affected"] == 2

    del_res = client.post(
        "/api/v1/plugins/automation-rules/rules/batch",
        headers=auth_headers,
        json={"ids": [r1["id"], r2["id"]], "action": "delete"},
    )
    assert del_res.status_code == 200 and del_res.json()["data"]["affected"] == 2
    rem_custom = client.get("/api/v1/plugins/automation-rules/rules?source_kind=custom", headers=auth_headers).json()["data"]["rules"]
    assert rem_custom == []
