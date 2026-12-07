from __future__ import annotations

import io
import json
import sys
import zipfile
import zlib
from datetime import date
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings, reset_settings_cache
from app.database import Database
from app.exceptions import AppError
from app.plugins.manager import PluginContext, PluginManager

ALL_10_PLUGINS = {
    "web-clipper",
    "plugin-scaffold",
    "ocr-clipper",
    "doc-importer",
    "slide-brief-exporter",
    "daily-context-aggregator",
    "project-retro-aggregator",
    "problem-pattern-miner",
    "semantic-linker",
    "skill-radar-aggregator",
}


def _make_docx_bytes(paragraphs: list[tuple[str, str]]) -> bytes:
    """Create a minimal valid OOXML .docx archive using stdlib zipfile."""
    body_xml = []
    for style, text in paragraphs:
        p_pr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        body_xml.append(f"<w:p>{p_pr}<w:r><w:t>{text}</w:t></w:r></w:p>")
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(body_xml)}</w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types></Types>")
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()


def _make_flate_pdf_bytes(text: str) -> bytes:
    """Build a minimal PDF byte stream containing a FlateDecode BT..ET text object."""
    stream_src = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1", errors="ignore")
    compressed = zlib.compress(stream_src)
    return (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog >> endobj\n"
        b"4 0 obj << /Length " + str(len(compressed)).encode() + b" /Filter /FlateDecode >>\n"
        b"stream\n" + compressed + b"\nendstream\nendobj\n%%EOF"
    )


# ---------------- Unit / SDK tests ----------------


def test_plugin_context_enforces_expanded_domain_permissions(
    isolated_env: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    pdir = tmp_path / "p_test"
    (pdir / "no-perms").mkdir(parents=True)
    (pdir / "no-perms" / "plugin.json").write_text(
        json.dumps({"id": "no-perms", "name": "NoPerms", "version": "0.1.0", "permissions": []}),
        encoding="utf-8",
    )
    monkeypatch.setenv("WORKLOG_PLUGINS_DIR", str(pdir))
    reset_settings_cache()
    settings = get_settings()
    db = Database(settings.db_path)
    db.init_schema()
    mgr = PluginManager(db, settings)
    discovered = mgr.scan_plugins()

    ctx = PluginContext("no-perms", pdir / "no-perms", discovered["no-perms"]["manifest"], mgr)
    for attr in ("attachments", "tasks", "projects", "problems", "reports"):
        with pytest.raises(AppError) as exc:
            getattr(ctx, attr)
        assert exc.value.code == "E-1003"


def test_all_ten_plugins_discovered_healthy_and_toggleable(client: TestClient, auth_headers: dict[str, str]):
    res = client.get("/api/v1/plugins", headers=auth_headers)
    assert res.status_code == 200
    items = {it["id"]: it for it in res.json()["data"]["items"]}
    assert ALL_10_PLUGINS <= set(items.keys())
    for pid in ALL_10_PLUGINS:
        assert items[pid]["load_error"] is None
        assert items[pid]["enabled"] is True

    # Disable guard works immediately across plugins
    assert client.post("/api/v1/plugins/semantic-linker/disable", headers=auth_headers).status_code == 200
    blocked = client.get("/api/v1/plugins/semantic-linker/suggestions", headers=auth_headers)
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "E-4004"
    assert client.post("/api/v1/plugins/semantic-linker/enable", headers=auth_headers).status_code == 200


# ---------------- Input Plugins: ocr-clipper & doc-importer ----------------


def test_ocr_clipper_upload_ssrf_mock_vision_and_save(
    client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    # Invalid binary rejected cleanly by AttachmentService validation
    bad_up = client.post(
        "/api/v1/plugins/ocr-clipper/extract",
        headers=auth_headers,
        files={"file": ("not_img.png", b"PLAIN_TEXT_NOT_PNG", "image/png")},
    )
    assert bad_up.status_code == 400

    # Valid PNG upload without vision key + manual text -> stores attachment cleanly
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 24
    ext_local = client.post(
        "/api/v1/plugins/ocr-clipper/extract",
        headers=auth_headers,
        files={"file": ("whiteboard.png", png_bytes, "image/png")},
        data={"manual_text": "架构关键决策：使用 WAL 模式避免读写阻塞", "use_ai": "false"},
    )
    assert ext_local.status_code == 200
    ed = ext_local.json()["data"]
    assert ed["attachment_id"]
    assert ed["ocr_used"] is False
    assert "WAL 模式" in ed["markdown"]
    assert client.get(ed["attachment_url"], headers=auth_headers).status_code == 200

    # Configure private Vision API URL -> SSRF validation rejects with 400 E-4003
    client.put(
        "/api/v1/plugins/ocr-clipper/settings",
        headers=auth_headers,
        json={"config": {"vision_api_url": "http://127.0.0.1:8081/v1", "vision_api_key": "sk-test-vlm"}},
    )
    ext_ssrf = client.post(
        "/api/v1/plugins/ocr-clipper/extract",
        headers=auth_headers,
        files={"file": ("shot2.png", png_bytes, "image/png")},
        data={"use_ai": "false"},
    )
    assert ext_ssrf.status_code == 400
    assert ext_ssrf.json()["code"] == "E-4003"

    # Public Vision URL with mocked transport + DeepSeek refine
    mod = sys.modules["worklog_plugin_ocr_clipper"]
    orig_client = httpx.Client
    monkeypatch.setattr(mod.socket, "getaddrinfo", lambda h, p, type=0: [(2, 1, 6, "", ("93.184.216.34", p))])

    def fake_vlm_client(*args, **kwargs):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"choices": [{"message": {"content": "# 白板要点\n\n- 微内核隔离"}}]})

        return orig_client(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(mod.httpx, "Client", fake_vlm_client)
    client.put(
        "/api/v1/plugins/ocr-clipper/settings",
        headers=auth_headers,
        json={"config": {"vision_api_url": "https://vision.example.com/v1", "vision_api_key": "sk-vlm"}},
    )
    ext_ok = client.post(
        "/api/v1/plugins/ocr-clipper/extract",
        headers=auth_headers,
        files={"file": ("shot3.png", png_bytes, "image/png")},
        data={"use_ai": "false"},
    )
    assert ext_ok.status_code == 200
    assert ext_ok.json()["data"]["ocr_used"] is True
    assert "微内核隔离" in ext_ok.json()["data"]["markdown"]

    # Save OCR note with bound attachment
    saved = client.post(
        "/api/v1/plugins/ocr-clipper/save",
        headers=auth_headers,
        json={
            "target": "record",
            "title": "白板OCR沉淀",
            "content": "微内核隔离设计",
            "attachment_id": ed["attachment_id"],
            "tags": ["ocr", "architecture"],
        },
    )
    assert saved.status_code == 201
    sdata = saved.json()["data"]
    hist = client.get("/api/v1/plugins/ocr-clipper/history", headers=auth_headers)
    assert hist.json()["data"]["total"] >= 1
    assert client.delete(f"/api/v1/plugins/ocr-clipper/history/{sdata['item_id']}", headers=auth_headers).status_code == 200


def test_doc_importer_multiformat_parse_split_and_batch_import(client: TestClient, auth_headers: dict[str, str]):
    # Markdown split ignores # comments inside code fences
    md_src = (
        "# 架构总览\n\n介绍。\n\n"
        "## 第一章 部署\n\n```bash\n# shell comment must not split\ndocker compose up\n```\n\n"
        "## 第二章 安全\n\n启用 SSRF 防护与鉴权。"
    )
    p_md = client.post(
        "/api/v1/plugins/doc-importer/parse",
        headers=auth_headers,
        data={"raw_text": md_src, "split_mode": "heading", "heading_level": "2"},
    )
    assert p_md.status_code == 200
    secs = p_md.json()["data"]["sections"]
    assert len(secs) == 3
    assert any("shell comment must not split" in s["content"] for s in secs)

    # CSV table conversion
    p_csv = client.post(
        "/api/v1/plugins/doc-importer/parse",
        headers=auth_headers,
        files={"file": ("metrics.csv", "模块,状态\n微内核,完成\n剪藏,完成\n".encode("utf-8"), "text/csv")},
        data={"split_mode": "whole"},
    )
    assert p_csv.status_code == 200
    assert "| 模块 | 状态 |" in p_csv.json()["data"]["sections"][0]["content"]

    # DOCX OOXML extraction
    docx_bytes = _make_docx_bytes([("Heading1", "网关设计"), ("", "统一路由鉴权说明"), ("Heading2", "限流策略"), ("", "令牌桶实现")])
    p_docx = client.post(
        "/api/v1/plugins/doc-importer/parse",
        headers=auth_headers,
        files={"file": ("spec.docx", docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        data={"split_mode": "heading", "heading_level": "2"},
    )
    assert p_docx.status_code == 200
    assert len(p_docx.json()["data"]["sections"]) >= 2

    # FlateDecode PDF extraction & sparse warning check
    pdf_bytes = _make_flate_pdf_bytes("Hello Worklog Doc Importer PDF Text Extract")
    p_pdf = client.post(
        "/api/v1/plugins/doc-importer/parse",
        headers=auth_headers,
        files={"file": ("note.pdf", pdf_bytes, "application/pdf")},
        data={"split_mode": "whole"},
    )
    assert p_pdf.status_code == 200
    assert "Hello Worklog" in p_pdf.json()["data"]["sections"][0]["content"]

    # Batch import into Knowledge Base -> FTS5 searchable + batch log
    imp = client.post(
        "/api/v1/plugins/doc-importer/import",
        headers=auth_headers,
        json={
            "target": "knowledge",
            "source_name": "spec.docx",
            "tags": ["doc-import"],
            "use_ai": False,
            "sections": p_docx.json()["data"]["sections"],
        },
    )
    assert imp.status_code == 201
    assert imp.json()["data"]["count"] >= 2
    assert client.get("/api/v1/search?q=令牌桶实现", headers=auth_headers).json()["data"]["total"] >= 1
    assert client.get("/api/v1/plugins/doc-importer/batches", headers=auth_headers).json()["data"]["total"] == 1
    assert client.delete("/api/v1/plugins/doc-importer/batches", headers=auth_headers).status_code == 200


# ---------------- Output Plugin: slide-brief-exporter ----------------


def test_slide_brief_exporter_report_build_and_xss_safe_html(client: TestClient, auth_headers: dict[str, str]):
    client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "完成核心网关上线", "content": "已上线并验证 100%", "record_date": "2026-12-03"},
    )
    rep = client.post("/api/v1/reports/daily/generate", headers=auth_headers, json={"date": "2026-12-03"}).json()["data"]

    src = client.get("/api/v1/plugins/slide-brief-exporter/sources", headers=auth_headers)
    assert src.status_code == 200
    assert len(src.json()["data"]["reports"]) >= 1

    built = client.post(
        "/api/v1/plugins/slide-brief-exporter/build",
        headers=auth_headers,
        json={"source_type": "report", "report_id": rep["id"], "theme": "dark-tech", "use_ai": False},
    )
    assert built.status_code == 200
    bdata = built.json()["data"]
    assert len(bdata["slides"]) >= 1

    html_res = client.post(
        "/api/v1/plugins/slide-brief-exporter/export-html",
        headers=auth_headers,
        json={
            "deck_title": '周报演示 <script>alert("xss")</script>',
            "presenter": "Alice",
            "theme": "dark-tech",
            "slides": [{"title": "阶段成果", "bullets": ["<b>完成度 100%</b>"]}],
        },
    )
    assert html_res.status_code == 200
    assert "text/html" in html_res.headers["content-type"]
    assert "@media print" in html_res.text
    assert '<script>alert("xss")</script>' not in html_res.text
    assert "&lt;script&gt;" in html_res.text
    assert client.get("/api/v1/plugins/slide-brief-exporter/history", headers=auth_headers).json()["data"]["total"] == 1

    # Build a second custom deck, verify single-item deletion and clear-all history reset
    built2 = client.post(
        "/api/v1/plugins/slide-brief-exporter/build",
        headers=auth_headers,
        json={
            "source_type": "custom",
            "raw_markdown": "# 二号汇报\n\n- 完成端到端测试",
            "title": "二号自定义汇报",
            "use_ai": False,
        },
    )
    assert built2.status_code == 200
    d2_id = built2.json()["data"]["deck_id"]
    assert client.get("/api/v1/plugins/slide-brief-exporter/history", headers=auth_headers).json()["data"]["total"] == 2

    del_one = client.delete(
        f"/api/v1/plugins/slide-brief-exporter/history/{d2_id}", headers=auth_headers
    )
    assert del_one.status_code == 200
    assert del_one.json()["data"]["deleted"] is True
    assert client.delete(
        f"/api/v1/plugins/slide-brief-exporter/history/{d2_id}", headers=auth_headers
    ).status_code == 404
    assert client.get("/api/v1/plugins/slide-brief-exporter/history", headers=auth_headers).json()["data"]["total"] == 1

    clr = client.delete("/api/v1/plugins/slide-brief-exporter/history", headers=auth_headers)
    assert clr.status_code == 200
    assert clr.json()["data"]["removed"] == 1
    assert client.get("/api/v1/plugins/slide-brief-exporter/history", headers=auth_headers).json()["data"]["total"] == 0


# ---------------- Five Aggregation Plugins ----------------


def test_five_aggregation_plugins_end_to_end(client: TestClient, auth_headers: dict[str, str]):
    # 0-data baseline: every aggregator responds 200 cleanly without crashing
    assert client.get("/api/v1/plugins/daily-context-aggregator/timeline?date=2026-12-03", headers=auth_headers).status_code == 200
    assert client.get("/api/v1/plugins/daily-context-aggregator/timeline?date=bad-date", headers=auth_headers).status_code == 400
    assert client.get("/api/v1/plugins/problem-pattern-miner/clusters", headers=auth_headers).json()["data"]["clusters"] == []
    assert client.get("/api/v1/plugins/semantic-linker/suggestions", headers=auth_headers).json()["data"]["items"] == []
    assert client.get("/api/v1/plugins/skill-radar-aggregator/overview?days=90", headers=auth_headers).json()["data"]["totals"]["records"] == 0

    # Seed realistic cross-entity workspace data
    proj = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "插件生态建设", "slug": "plugin-ecosystem", "description": "微内核与多插件落地"},
    ).json()["data"]
    ms = client.post(
        f"/api/v1/projects/{proj['id']}/milestones",
        headers=auth_headers,
        json={"title": "MVP 交付", "target_date": "2026-12-10"},
    ).json()["data"]
    client.put(f"/api/v1/projects/{proj['id']}/milestones/{ms['id']}", headers=auth_headers, json={"status": "completed"})

    task = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "实现 Redis 连接池监控", "project_id": proj["id"], "status": "done", "priority": "P1"},
    ).json()["data"]
    assert task["id"]

    today = date.today().isoformat()
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={
            "title": "Redis 连接池超时调优笔记",
            "content": "排查 Redis 连接池超时与 Docker 502 重试策略优化。",
            "project_id": proj["id"],
            "record_date": today,
            "tags": ["redis", "docker", "timeout"],
        },
    ).json()["data"]
    ka = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={
            "type": "article",
            "title": "Docker 502 与 Redis 超时排查手册",
            "content": "详细介绍 Redis 连接池超时、健康检查与 Nginx 502 调优参数。",
            "project_id": proj["id"],
            "tags": ["redis", "docker"],
            "reading_status": "read",
        },
    ).json()["data"]

    for idx in (1, 2):
        client.post(
            "/api/v1/problems",
            headers=auth_headers,
            json={
                "title": f"Docker 502 上游超时 #{idx}",
                "phenomenon": "Docker 容器高频返回 502 Bad Gateway 与 Redis 连接池超时",
                "root_cause": "keepalive 超时小于上游池回收时间",
                "solution": "统一调整超时阈值并开启健康检查重试",
                "status": "resolved",
                "severity": "high",
                "project_id": proj["id"],
            },
        )

    # 1. daily-context-aggregator
    tl = client.get(f"/api/v1/plugins/daily-context-aggregator/timeline?date={today}", headers=auth_headers)
    assert tl.status_code == 200
    tdata = tl.json()["data"]
    assert tdata["stats"]["records"] >= 1
    assert tdata["stats"]["problems"] >= 2
    syn = client.post(
        "/api/v1/plugins/daily-context-aggregator/synthesize",
        headers=auth_headers,
        json={"date": today, "use_ai": False},
    )
    assert syn.status_code == 200
    saved_daily = client.post(
        "/api/v1/plugins/daily-context-aggregator/save-draft",
        headers=auth_headers,
        json={"date": today, "title": f"{today} 事实流汇总", "content": syn.json()["data"]["markdown"], "tags": ["daily"]},
    )
    assert saved_daily.status_code == 201

    # 2. project-retro-aggregator
    assert client.get("/api/v1/plugins/project-retro-aggregator/preview/missing-id", headers=auth_headers).status_code == 404
    pret = client.get(f"/api/v1/plugins/project-retro-aggregator/preview/{proj['id']}", headers=auth_headers)
    assert pret.status_code == 200
    rdata = pret.json()["data"]
    assert rdata["metrics"]["milestones_completed"] == 1
    assert rdata["metrics"]["problems_resolved"] == 2
    gen_ret = client.post(
        "/api/v1/plugins/project-retro-aggregator/generate",
        headers=auth_headers,
        json={"project_id": proj["id"], "use_ai": False},
    )
    assert gen_ret.status_code == 200
    save_ret = client.post(
        "/api/v1/plugins/project-retro-aggregator/save",
        headers=auth_headers,
        json={"project_id": proj["id"], "target": "knowledge", "title": "插件生态建设复盘白皮书", "content": gen_ret.json()["data"]["markdown"], "tags": ["retro"]},
    )
    assert save_ret.status_code == 201

    # 3. problem-pattern-miner
    cl = client.get("/api/v1/plugins/problem-pattern-miner/clusters?min_size=2", headers=auth_headers)
    assert cl.status_code == 200
    clusters = cl.json()["data"]["clusters"]
    assert len(clusters) >= 1
    first_c = clusters[0]
    sop = client.post(
        "/api/v1/plugins/problem-pattern-miner/draft-sop",
        headers=auth_headers,
        json={"cluster_key": first_c["cluster_key"], "problem_ids": [p["id"] for p in first_c["problems"]], "use_ai": False},
    )
    assert sop.status_code == 200
    save_sop = client.post(
        "/api/v1/plugins/problem-pattern-miner/save-sop",
        headers=auth_headers,
        json={"title": "Docker 502 排查 SOP", "content": sop.json()["data"]["markdown"], "tags": ["sop", "docker"]},
    )
    assert save_sop.status_code == 201

    # 4. semantic-linker: finds unlinked Redis/Docker pair, applies wikilink cleanly, rescan excludes it
    sug = client.get("/api/v1/plugins/semantic-linker/suggestions?min_score=10", headers=auth_headers)
    assert sug.status_code == 200
    items = sug.json()["data"]["items"]
    pair = next(
        (
            it
            for it in items
            if {it["source_id"], it["target_id"]} == {rec["id"], ka["id"]}
        ),
        None,
    )
    assert pair is not None
    app_link = client.post(
        "/api/v1/plugins/semantic-linker/apply-link",
        headers=auth_headers,
        json={"source_type": pair["source_type"], "source_id": pair["source_id"], "target_title": pair["target_title"]},
    )
    assert app_link.status_code == 200
    assert app_link.json()["data"]["already_linked"] is False
    # Idempotent re-apply
    app_again = client.post(
        "/api/v1/plugins/semantic-linker/apply-link",
        headers=auth_headers,
        json={"source_type": pair["source_type"], "source_id": pair["source_id"], "target_title": pair["target_title"]},
    )
    assert app_again.json()["data"]["already_linked"] is True
    # Excluded from subsequent suggestions
    sug2 = client.get("/api/v1/plugins/semantic-linker/suggestions?min_score=10", headers=auth_headers).json()["data"]["items"]
    assert not any({it["source_id"], it["target_id"]} == {rec["id"], ka["id"]} for it in sug2)

    # 5. skill-radar-aggregator
    ov = client.get("/api/v1/plugins/skill-radar-aggregator/overview?days=90", headers=auth_headers)
    assert ov.status_code == 200
    ovdata = ov.json()["data"]
    assert any(ax["name"].lower() in ("redis", "docker") for ax in ovdata["radar_axes"])
    assert ovdata["totals"]["projects"] >= 1
    snap = client.post(
        "/api/v1/plugins/skill-radar-aggregator/export-snapshot",
        headers=auth_headers,
        json={"days": 90, "title": "2026Q4 个人能力雷达快照"},
    )
    assert snap.status_code == 200

    # Finally verify full Markdown/SQLite consistency across everything created by all plugins
    integ = client.get("/api/v1/system/integrity-check", headers=auth_headers)
    assert integ.status_code == 200
    assert integ.json()["data"]["is_consistent"] is True


def test_audit_history_pruning_empty_project_fk_and_unlimited_retro(
    client: TestClient, auth_headers: dict[str, str]
):
    """Verify audit fixes across plugins & core: stale history cleanup, empty project_id unlink, unlimited retro."""
    # 1. Task & Problem unlinking via empty string project_id="" must not fail FK
    proj = client.post("/api/v1/projects", headers=auth_headers, json={"name": "审计测试项目"}).json()["data"]
    tsk = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "审计任务", "project_id": proj["id"]},
    ).json()["data"]
    upd_tsk = client.put(f"/api/v1/tasks/{tsk['id']}", headers=auth_headers, json={"project_id": ""})
    assert upd_tsk.status_code == 200
    assert upd_tsk.json()["data"]["project_id"] is None

    prb = client.post(
        "/api/v1/problems",
        headers=auth_headers,
        json={"title": "审计故障", "phenomenon": "现象", "project_id": proj["id"]},
    ).json()["data"]
    upd_prb = client.put(f"/api/v1/problems/{prb['id']}", headers=auth_headers, json={"project_id": ""})
    assert upd_prb.status_code == 200
    assert not upd_prb.json()["data"]["project_id"]

    # 2. ocr-clipper /history filters deleted entity immediately
    oc = client.post(
        "/api/v1/plugins/ocr-clipper/save",
        headers=auth_headers,
        json={"target": "record", "title": "审计OCR待删记录", "content": "识别正文"},
    ).json()["data"]
    assert any(it["entity_id"] == oc["entity_id"] for it in client.get("/api/v1/plugins/ocr-clipper/history", headers=auth_headers).json()["data"]["items"])
    assert client.delete(f"/api/v1/records/{oc['entity_id']}", headers=auth_headers).status_code == 200
    assert not any(it["entity_id"] == oc["entity_id"] for it in client.get("/api/v1/plugins/ocr-clipper/history", headers=auth_headers).json()["data"]["items"])

    # 3. doc-importer /batches filters deleted articles and hides empty batch
    di_imp = client.post(
        "/api/v1/plugins/doc-importer/import",
        headers=auth_headers,
        json={
            "target": "knowledge",
            "source_name": "audit.md",
            "sections": [{"title": "审计导入章节1", "content": "正文1"}],
        },
    ).json()["data"]
    imp_id = di_imp["items"][0]["id"]
    assert client.get("/api/v1/plugins/doc-importer/batches", headers=auth_headers).json()["data"]["total"] >= 1
    assert client.delete(f"/api/v1/knowledge/articles/{imp_id}", headers=auth_headers).status_code == 200
    assert all(b["batch_id"] != di_imp["batch_id"] for b in client.get("/api/v1/plugins/doc-importer/batches", headers=auth_headers).json()["data"]["items"])

    # 4. project-retro-aggregator unlimited (>25 tasks) & deleted retro hidden from history
    for idx in range(1, 28):
        assert client.post(
            "/api/v1/tasks",
            headers=auth_headers,
            json={"title": f"复盘全量任务-{idx:02d}", "project_id": proj["id"], "status": "todo"},
        ).status_code == 201
    prev_retro = client.get(f"/api/v1/plugins/project-retro-aggregator/preview/{proj['id']}", headers=auth_headers).json()["data"]
    assert "复盘全量任务-27" in prev_retro["markdown"]
    assert "复盘全量任务-01" in prev_retro["markdown"]

    saved_retro = client.post(
        "/api/v1/plugins/project-retro-aggregator/save",
        headers=auth_headers,
        json={"project_id": proj["id"], "target": "knowledge", "title": "审计复盘待删白皮书", "content": prev_retro["markdown"]},
    ).json()["data"]
    assert any(it["retro_id"] == saved_retro["retro_id"] for it in client.get("/api/v1/plugins/project-retro-aggregator/history", headers=auth_headers).json()["data"]["items"])
    assert client.delete(f"/api/v1/knowledge/articles/{saved_retro['entity_id']}", headers=auth_headers).status_code == 200
    assert not any(it["retro_id"] == saved_retro["retro_id"] for it in client.get("/api/v1/plugins/project-retro-aggregator/history", headers=auth_headers).json()["data"]["items"])
