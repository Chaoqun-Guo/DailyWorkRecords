"""Live Docker tests. Require an explicit target and separate opt-in for writes."""

from __future__ import annotations

import json
import os
import re
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Generator

import httpx
import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]


def _live_settings(filename: str | None, *, writes: bool) -> dict[str, str]:
    if not filename:
        raise pytest.UsageError("Live tests require --dwr-live-config outside the repository")
    env_path = Path(filename)
    if not env_path.is_absolute() or env_path.resolve().is_relative_to(ROOT_DIR) or env_path.is_symlink():
        raise pytest.UsageError("Use a separate absolute live configuration path outside the repository")
    out: dict[str, str] = {}
    fd = os.open(env_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            raise pytest.UsageError("Live configuration must be an owner-only regular file")
        lines = stream.read().splitlines()
    for line in lines:
        if "=" in line and not line.strip().startswith("#"):
            k, v = line.split("=", 1)
            if k.strip() in out:
                raise pytest.UsageError("Duplicate live setting")
            out[k.strip()] = v.strip()
    if not out.get("WORKLOG_ADMIN_PASSWORD"):
        raise pytest.UsageError("Missing live admin password")
    for field in (("WORKLOG_PORT", "WEBDAV_PORT") if writes else ("WORKLOG_PORT",)):
        port = out.get(field, "")
        if not (port.isascii() and port.isdecimal() and len(port) <= 5 and 1 <= int(port) <= 65535):
            raise pytest.UsageError(f"Explicit valid {field} required")
        out[field] = str(int(port))
    if writes and (out["WORKLOG_PORT"] == out["WEBDAV_PORT"] or not out.get("WEBDAV_PASS")):
        raise pytest.UsageError("Write tests require a separate WebDAV port and password")
    return out


@pytest.fixture
def live_ctx(request: pytest.FixtureRequest):
    if (request.node.name != "test_system_docker_health_config_and_assets_live"
            and not request.config.getoption("--dwr-live-writes")):
        raise pytest.UsageError("Write tests require --dwr-live-writes on a disposable target")
    return request.getfixturevalue("_live_connection")


@pytest.fixture(scope="module")
def _live_connection(request: pytest.FixtureRequest) -> Generator[tuple[httpx.Client, dict[str, str], dict[str, str]], None, None]:
    env = _live_settings(request.config.getoption("--dwr-live-config"),
                         writes=request.config.getoption("--dwr-live-writes"))
    with httpx.Client(base_url=f"http://127.0.0.1:{env['WORKLOG_PORT']}", timeout=45.0, trust_env=False) as client:
        health = client.get("/api/v1/system/health")
        assert health.status_code == 200, "Live backend unhealthy"
        login = client.post("/api/v1/auth/login", json={"password": env["WORKLOG_ADMIN_PASSWORD"]})
        assert login.status_code == 200, "Failed admin login against live backend"
        token = login.json()["data"]["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        yield client, headers, env


@pytest.mark.system
@pytest.mark.smoke
def test_system_docker_health_config_and_assets_live(
    live_ctx: tuple[httpx.Client, dict[str, str], dict[str, str]],
) -> None:
    """Verify Docker backend health, secret masking, and SPA static assets."""
    c, hdr, env = live_ctx

    health = c.get("/api/v1/system/health").json()["data"]
    assert health["status"] == "healthy"
    assert health["sqlite"] == "ok"
    assert health["fts5"] == "ok"
    assert health["worklog_writable"] is True

    cfg = c.get("/api/v1/system/config", headers=hdr).json()["data"]
    if {"webdav_pass", "llm_api_key", "admin_password"}.intersection(cfg):
        pytest.fail("Raw secret field in system config")
    cfg_dump = json.dumps(cfg, ensure_ascii=False)
    for key in ("WEBDAV_PASS", "LLM_API_KEY", "WORKLOG_ADMIN_PASSWORD"):
        if env.get(key) and env[key] in cfg_dump:
            pytest.fail(f"Config disclosed {key}")

    for asset in (
        "/",
        "/css/variables.css",
        "/css/components.css",
        "/js/app.js",
        "/js/router.js",
        "/js/pages/dashboard.js",
        "/js/pages/notes.js",
        "/js/pages/tasks.js",
        "/js/pages/projects.js",
        "/js/pages/problems.js",
        "/js/pages/reports.js",
        "/js/pages/knowledge.js",
        "/js/pages/search.js",
        "/js/pages/settings.js",
        "/js/pages/share.js",
    ):
        resp = c.get(asset)
        assert resp.status_code == 200, f"Asset {asset} failed with {resp.status_code}"


def _probe_version(wd: httpx.Client, path: str, expected: bytes) -> str:
    response = wd.get(path)
    if response.status_code != 200 or response.content != expected:
        raise AssertionError("Remote probe changed. Stop for manual review")
    tag = response.headers.get("ETag", "")
    if not re.fullmatch(r'"[^"\s]+"', tag):
        raise AssertionError("No strong probe ETag. Stop for manual review")
    return tag


@contextmanager
def _locked_probe(wd: httpx.Client, path: str, body: bytes):
    """rclone may ignore If-Match. Require DAV ownership as well as byte and version checks."""
    lock = wd.request("LOCK", path, headers={"Depth": "0", "Timeout": "Second-300",
                                            "Content-Type": "application/xml"},
                      content=b'<D:lockinfo xmlns:D="DAV:"><D:lockscope><D:exclusive/></D:lockscope>'
                              b'<D:locktype><D:write/></D:locktype></D:lockinfo>')
    token = lock.headers.get("Lock-Token", "")
    if lock.status_code not in (200, 201) or not re.fullmatch(r"<[^<>\s()]+>", token):
        raise AssertionError("Missing exclusive lock. Stop for manual review")
    try:
        if lock.status_code != 201:
            raise AssertionError("Probe target already exists")
        # A new DAV lock materializes a zero-byte resource. It is no longer absent.
        condition = {"If": f"({token})", "If-Match": _probe_version(wd, path, b"")}
        put = wd.put(path, content=body, headers=condition)
        if put.status_code not in (200, 201, 204):
            raise AssertionError(f"Probe creation not confirmed: {put.status_code}")
        version = _probe_version(wd, path, body)
        if put.headers.get("ETag", version) != version:
            raise AssertionError("Remote probe changed after write")
        try:
            yield
        finally:
            if _probe_version(wd, path, body) != version:
                raise AssertionError("Remote probe changed before cleanup")
            removed = wd.delete(path, headers={"If": f"({token})", "If-Match": version})
            if removed.status_code not in (200, 204):
                raise AssertionError(f"Probe cleanup not confirmed: {removed.status_code}")
    finally:
        unlock = wd.request("UNLOCK", path, headers={"Lock-Token": token})
        if unlock.status_code != 204:
            raise AssertionError(f"Probe unlock failed: {unlock.status_code}")


@pytest.mark.system
@pytest.mark.regression
def test_system_webdav_bidirectional_pull_merge_and_search_live(
    live_ctx: tuple[httpx.Client, dict[str, str], dict[str, str]],
) -> None:
    """Test real multi-container WebDAV remote-preview -> pull-merge -> FTS5 search -> cleanup."""
    c, hdr, env = live_ctx
    webdav_url = f"http://127.0.0.1:{env['WEBDAV_PORT']}"
    auth = (env.get("WEBDAV_USER", "worklog"), env.get("WEBDAV_PASS", ""))

    probe_id = str(uuid.uuid4())
    probe_token = f"SysProbeToken_{probe_id[:8]}"
    rel_path = f"records/2026-11-18/{probe_id}.md"
    md_body = (
        f"---\nid: {probe_id}\ntype: note\ntitle: WebDAV系统联调探测\n"
        f"record_date: '2026-11-18'\nstatus: active\nsource: manual\n"
        f"created_at: '2026-11-18T10:00:00+08:00'\nupdated_at: '2026-11-18T10:00:00+08:00'\n---\n\n"
        f"系统测试穿透验证关键字 {probe_token}\n"
    )

    def check_preview(expected: list[str]) -> None:
        response = c.get("/api/v1/sync/remote-preview", headers=hdr)
        response.raise_for_status()
        data = response.json()["data"]
        if ([item["rel_path"] for item in data["remote_only"]] != expected
                or any(data[k] for k in ("remote_newer", "conflicts_potential", "local_only"))):
            raise AssertionError("Unexpected workspace differences, refusing test merge or sync")

    check_preview([])
    body = md_body.encode("utf-8")
    with httpx.Client(base_url=webdav_url, auth=auth, timeout=20.0, trust_env=False) as wd:
        for folder in ("/records", "/records/2026-11-18"):
            created = wd.request("MKCOL", folder)
            assert created.status_code in (201, 405)
        with _locked_probe(wd, f"/{rel_path}", body):
            check_preview([rel_path])
            pull = c.post("/api/v1/sync/pull-merge", headers=hdr, json={"confirm_text": "PULL"})
            if pull.status_code != 200 or pull.json()["data"]["pulled"] != 1:
                raise AssertionError("Probe pull not confirmed")
            srch = c.get("/api/v1/search", params={"q": probe_token}, headers=hdr)

    path = f"/api/v1/records/{probe_id}"
    current = c.get(path, headers=hdr)
    current.raise_for_status()
    record = current.json()["data"]
    if (record["id"] != probe_id
            or record["content"].strip() != f"系统测试穿透验证关键字 {probe_token}"):
        raise AssertionError("Local probe changed. Stop for manual review")
    c.delete(path, headers=hdr).raise_for_status()
    c.delete(f"/api/v1/trash/record/{probe_id}/permanent", headers=hdr).raise_for_status()
    assert srch.status_code == 200
    assert srch.json()["data"]["total"] >= 1

    check_preview([])
    trigger = c.post("/api/v1/sync/trigger", headers=hdr)
    assert trigger.status_code == 200
    chk = c.get("/api/v1/system/integrity-check", headers=hdr).json()["data"]
    assert chk["is_consistent"] is True


@pytest.mark.e2e
@pytest.mark.system
def test_e2e_full_business_lifecycle_live(
    live_ctx: tuple[httpx.Client, dict[str, str], dict[str, str]],
) -> None:
    """Execute complete end-to-end user journey while preserving user's existing & retained demo data."""
    c, hdr, _ = live_ctx

    projects: list[str] = []
    tasks: list[str] = []
    problems: list[str] = []
    knowledge: list[str] = []
    records: list[str] = []
    reports: list[str] = []
    tokens: list[str] = []
    shares: list[str] = []
    archives: list[str] = []
    channels: list[str] = []

    unique_kw = f"E2EJourney_{uuid.uuid4().hex[:8]}"
    backfill_date = "2026-11-18"

    try:
        # Step 1: Project + Milestone CRUD
        proj = c.post(
            "/api/v1/projects",
            headers=hdr,
            json={"name": f"E2E项目_{unique_kw}", "slug": f"e2e-{unique_kw.lower()}"},
        ).json()["data"]
        projects.append(proj["id"])
        ms = c.post(
            f"/api/v1/projects/{proj['id']}/milestones",
            headers=hdr,
            json={"title": "E2E阶段交付", "target_date": "2026-12-20"},
        ).json()["data"]
        assert c.put(
            f"/api/v1/projects/{proj['id']}/milestones/{ms['id']}",
            headers=hdr,
            json={"status": "completed"},
        ).status_code == 200

        # Step 2: Task creation & completion
        task = c.post(
            "/api/v1/tasks",
            headers=hdr,
            json={"title": f"E2E任务_{unique_kw}", "priority": "P0", "due_date": backfill_date, "project_id": proj["id"]},
        ).json()["data"]
        tasks.append(task["id"])
        assert c.patch(f"/api/v1/tasks/{task['id']}/status", headers=hdr, json={"status": "done"}).json()["data"]["completed_at"]

        # Step 3: Scoped API Token -> Webhook Ingest -> Classify -> Attachment -> Version Rollback
        tok = c.post("/api/v1/tokens", headers=hdr, json={"name": f"e2e-tok-{unique_kw}"}).json()["data"]
        tokens.append(tok["id"])
        ing = c.post(
            "/api/v1/ingest/inbox",
            headers={"X-Worklog-Token": tok["token"]},
            json={"title": "", "content": f"Webhook触发内容 {unique_kw}"},
        )
        assert ing.status_code == 201
        rec_id = ing.json()["data"]["id"]
        records.append(rec_id)
        assert c.get("/api/v1/tokens", headers={"X-Worklog-Token": tok["token"]}).status_code == 401

        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 16
        att = c.post(
            "/api/v1/attachments/upload",
            headers=hdr,
            files={"file": ("e2e.png", png_bytes, "image/png")},
        ).json()["data"]
        c.post(
            f"/api/v1/records/{rec_id}/classify",
            headers=hdr,
            json={"title": f"整理记录_{unique_kw}", "type": "note", "project_id": proj["id"]},
        )
        c.put(
            f"/api/v1/records/{rec_id}",
            headers=hdr,
            json={"record_date": backfill_date, "content": f"记录v2 ![p](/api/v1/attachments/{att['id']})", "attachments": [att["id"]]},
        )
        c.put(f"/api/v1/records/{rec_id}", headers=hdr, json={"content": f"记录v3 {unique_kw}"})
        assert c.post(f"/api/v1/records/{rec_id}/versions/1/rollback", headers=hdr).status_code == 200
        c.delete(f"/api/v1/attachments/{att['id']}", headers=hdr)

        # Step 4: Knowledge forward link + Problem AI suggest
        ka_a = c.post(
            "/api/v1/knowledge/articles",
            headers=hdr,
            json={"title": f"E2E源知识_{unique_kw}", "type": "memory", "project_id": proj["id"], "content": f"关联 [[E2E目标知识_{unique_kw}]]"},
        ).json()["data"]
        ka_b = c.post(
            "/api/v1/knowledge/articles",
            headers=hdr,
            json={"title": f"E2E目标知识_{unique_kw}", "type": "article", "project_id": proj["id"], "content": f"包含在线问答核心证据 {unique_kw}"},
        ).json()["data"]
        knowledge.extend([ka_a["id"], ka_b["id"]])

        graph = c.get("/api/v1/knowledge/graph", headers=hdr).json()["data"]
        edges = {(e["source"], e["target"], e["kind"]) for e in graph["edges"]}
        assert (f"knowledge:{ka_a['id']}", f"knowledge:{ka_b['id']}", "wikilink") in edges

        prob = c.post(
            "/api/v1/problems",
            headers=hdr,
            json={"title": f"E2E问题_{unique_kw}", "severity": "high", "project_id": proj["id"], "phenomenon": f"超时现象 {unique_kw}"},
        ).json()["data"]
        problems.append(prob["id"])
        psug = c.post(f"/api/v1/problems/{prob['id']}/ai-suggest", headers=hdr)
        assert psug.status_code == 200 and psug.json()["data"]["available"] is True

        # Step 5: Report generation, B-6 guard, DeepSeek polish, rollback & RAG Q&A
        rep = c.post("/api/v1/reports/daily/generate", headers=hdr, json={"date": backfill_date}).json()["data"]
        reports.append(rep["id"])
        c.put(f"/api/v1/reports/{rep['id']}", headers=hdr, json={"content": "## 人工修改报告\n\n- 关键结果"})
        guard = c.post("/api/v1/reports/daily/generate", headers=hdr, json={"date": backfill_date, "force_new_version": False}).json()["data"]
        assert guard["confirm_required"] is True

        pol = c.post(f"/api/v1/reports/{rep['id']}/ai-polish", headers=hdr, json={"style": "concise"})
        assert pol.status_code == 200 and pol.json()["data"]["available"] is True

        rb_rep = c.post(f"/api/v1/reports/{rep['id']}/versions/1/rollback", headers=hdr)
        assert rb_rep.status_code == 200 and rb_rep.json()["data"]["version"] == 3

        rag = c.post("/api/v1/knowledge/rag-ask", headers=hdr, json={"question": f"{unique_kw} 的核心证据是什么？", "top_k": 5})
        assert rag.status_code == 200 and rag.json()["data"]["available"] is True
        assert len(rag.json()["data"]["citations"]) >= 1

        # Step 6: Share encrypted read + Notification channel CRUD + Backup archive create/delete
        sh = c.post(
            "/api/v1/shares",
            headers=hdr,
            json={"entity_type": "knowledge", "entity_id": ka_b["id"], "password": "pw99"},
        ).json()["data"]
        shares.append(sh["id"])
        assert c.post(f"/api/v1/public/shares/{sh['share_code']}/verify", json={"password": "bad"}).status_code == 401
        stoken = c.post(f"/api/v1/public/shares/{sh['share_code']}/verify", json={"password": "pw99"}).json()["data"]["share_token"]
        unlocked = c.get(f"/api/v1/public/shares/{sh['share_code']}", headers={"X-Share-Token": stoken}).json()["data"]
        assert unique_kw in unlocked["content"] and "entity_id" not in unlocked

        ch = c.post(
            "/api/v1/notifications/channels",
            headers=hdr,
            json={"name": f"e2e-ch-{unique_kw}", "channel_type": "webhook", "is_enabled": False, "config": {"webhook_url": "http://127.0.0.1:8080/api/v1/system/health"}},
        ).json()["data"]
        channels.append(ch["id"])

        arc = c.post("/api/v1/backup/archives", headers=hdr).json()["data"]
        archives.append(arc["filename"])
        assert c.get(f"/api/v1/backup/archives/{arc['filename']}/download", headers=hdr).status_code == 200
    finally:
        for sid in shares:
            c.delete(f"/api/v1/shares/{sid}?permanent=true", headers=hdr)
        for ch_id in channels:
            c.delete(f"/api/v1/notifications/channels/{ch_id}", headers=hdr)
        for tid in tokens:
            c.delete(f"/api/v1/tokens/{tid}?permanent=true", headers=hdr)
        for af in archives:
            c.delete(f"/api/v1/backup/archives/{af}", headers=hdr)
        for rid in reports:
            c.delete(f"/api/v1/reports/{rid}", headers=hdr)
        for kid in knowledge:
            c.delete(f"/api/v1/knowledge/articles/{kid}", headers=hdr)
            c.delete(f"/api/v1/trash/knowledge/{kid}/permanent", headers=hdr)
        for pid in problems:
            c.delete(f"/api/v1/problems/{pid}", headers=hdr)
            c.delete(f"/api/v1/trash/problem/{pid}/permanent", headers=hdr)
        for tid in tasks:
            c.delete(f"/api/v1/tasks/{tid}", headers=hdr)
            c.delete(f"/api/v1/trash/task/{tid}/permanent", headers=hdr)
        for rec_id in records:
            c.delete(f"/api/v1/records/{rec_id}", headers=hdr)
            c.delete(f"/api/v1/trash/record/{rec_id}/permanent", headers=hdr)
        for pid in projects:
            c.delete(f"/api/v1/projects/{pid}", headers=hdr)
            c.delete(f"/api/v1/trash/project/{pid}/permanent", headers=hdr)

    assert c.post("/api/v1/sync/trigger", headers=hdr).status_code == 200
    integ = c.get("/api/v1/system/integrity-check", headers=hdr).json()["data"]
    assert integ["is_consistent"] is True


@pytest.mark.system
@pytest.mark.e2e
def test_system_plugin_web_clipper_live(
    live_ctx: tuple[httpx.Client, dict[str, str], dict[str, str]],
) -> None:
    """Verify plugin microkernel and web-clipper end-to-end against live Docker + DeepSeek."""
    c, hdr, _env = live_ctx
    unique_kw = f"CLIP_LIVE_{uuid.uuid4().hex[:8]}"
    created_knowledge_id: str | None = None
    created_clip_id: str | None = None

    try:
        # 1. Plugin discovery & frontend assets
        plugs = c.get("/api/v1/plugins", headers=hdr)
        assert plugs.status_code == 200
        assert any(p["id"] == "web-clipper" and p["enabled"] for p in plugs.json()["data"]["items"])

        active = c.get("/api/v1/plugins/active", headers=hdr)
        assert active.status_code == 200
        assert any(p["id"] == "web-clipper" for p in active.json()["data"]["items"])

        for asset in (
            "/js/plugin-loader.js",
            "/plugins/web-clipper/frontend/index.js",
            "/plugins/web-clipper/frontend/style.css",
        ):
            assert c.get(asset).status_code == 200

        # 2. SSRF block against live webdav internal port
        ssrf = c.post(
            "/api/v1/plugins/web-clipper/preview",
            headers=hdr,
            json={"url": "http://127.0.0.1:8081/"},
        )
        assert ssrf.status_code == 400
        assert ssrf.json()["code"] == "E-4003"

        # 3. Preview pasted HTML with live DeepSeek LLM
        prev = c.post(
            "/api/v1/plugins/web-clipper/preview",
            headers=hdr,
            json={
                "url": "https://docs.example.com/plugin-spec",
                "raw_html": (
                    f"<html><head><title>插件微内核规范 {unique_kw}</title></head>"
                    f"<body><article><h1>插件扩展接口</h1>"
                    f"<p>通过 plugin.json 声明权限，正文标识 {unique_kw}。</p></article></body></html>"
                ),
                "use_ai": True,
            },
        )
        assert prev.status_code == 200
        pdata = prev.json()["data"]
        assert pdata["ai_used"] is True, pdata.get("ai_message")
        assert unique_kw in pdata["markdown"]

        # 4. Save to knowledge base -> verify FTS5 search & history
        saved = c.post(
            "/api/v1/plugins/web-clipper/save",
            headers=hdr,
            json={
                "target": "knowledge",
                "title": f"Live剪藏验证_{unique_kw}",
                "summary": pdata["summary"],
                "content": pdata["markdown"],
                "source_url": pdata["source_url"],
                "tags": pdata["tags"] or ["web-clip"],
                "reading_status": "unread",
            },
        )
        assert saved.status_code == 201
        sdata = saved.json()["data"]
        created_clip_id = sdata["clip_id"]
        created_knowledge_id = sdata["entity_id"]

        sr = c.get(f"/api/v1/search?q={unique_kw}", headers=hdr)
        assert sr.status_code == 200
        assert sr.json()["data"]["total"] >= 1

        hist = c.get("/api/v1/plugins/web-clipper/history", headers=hdr)
        assert hist.status_code == 200
        assert any(it["clip_id"] == created_clip_id for it in hist.json()["data"]["items"])
    finally:
        if created_clip_id:
            c.delete(f"/api/v1/plugins/web-clipper/history/{created_clip_id}", headers=hdr)
        if created_knowledge_id:
            c.delete(f"/api/v1/knowledge/articles/{created_knowledge_id}", headers=hdr)
            c.delete(f"/api/v1/trash/knowledge/{created_knowledge_id}/permanent", headers=hdr)

    assert c.post("/api/v1/sync/trigger", headers=hdr).status_code == 200
    integ = c.get("/api/v1/system/integrity-check", headers=hdr).json()["data"]
    assert integ["is_consistent"] is True


@pytest.mark.system
@pytest.mark.e2e
def test_system_plugin_scaffold_live(
    live_ctx: tuple[httpx.Client, dict[str, str], dict[str, str]],
) -> None:
    """Verify plugin-scaffold plugin runs cleanly inside live Docker :ro container."""
    c, hdr, _env = live_ctx

    meta = c.get("/api/v1/plugins/plugin-scaffold/meta", headers=hdr)
    assert meta.status_code == 200
    mdata = meta.json()["data"]
    assert mdata["plugins_writable"] is False  # ./plugins mounted :ro in production docker-compose
    assert "web-clipper" in mdata["existing_plugins"]
    assert "plugin-scaffold" in mdata["existing_plugins"]

    for asset in (
        "/plugins/plugin-scaffold/frontend/index.js",
        "/plugins/plugin-scaffold/frontend/style.css",
    ):
        assert c.get(asset).status_code == 200

    spec_payload = {
        "plugin_id": "live-sample-tool",
        "name": "线上脚手架示例",
        "version": "0.2.0",
        "permissions": ["records:read", "llm:invoke"],
        "include_backend": True,
        "include_frontend": True,
        "include_route": True,
        "include_widget": True,
        "include_tests": True,
        "settings_schema": [{"key": "api_token", "label": "API密钥", "type": "secret"}],
    }
    prev = c.post("/api/v1/plugins/plugin-scaffold/preview", headers=hdr, json=spec_payload)
    assert prev.status_code == 200
    pdata = prev.json()["data"]
    assert pdata["file_count"] == 6
    assert "scripts/new_plugin.py" in pdata["cli_command"]

    zresp = c.post("/api/v1/plugins/plugin-scaffold/download-zip", headers=hdr, json=spec_payload)
    assert zresp.status_code == 200
    assert zresp.headers.get("content-type", "").startswith("application/zip")
    assert zresp.content[:2] == b"PK"

    # Read-only :ro protection inside Docker returns clean 400 E-4003 instead of 500
    wresp = c.post("/api/v1/plugins/plugin-scaffold/write", headers=hdr, json=spec_payload)
    assert wresp.status_code == 400
    assert wresp.json()["code"] == "E-4003"


@pytest.mark.system
@pytest.mark.e2e
def test_system_eight_new_plugins_live(
    live_ctx: tuple[httpx.Client, dict[str, str], dict[str, str]],
) -> None:
    """Verify all 10 plugins (2 core + 8 new) run cleanly inside live Docker deployment."""
    c, hdr, _env = live_ctx
    expected_ids = [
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
    ]

    plugs = c.get("/api/v1/plugins", headers=hdr)
    assert plugs.status_code == 200
    plug_map = {p["id"]: p for p in plugs.json()["data"]["items"]}
    for pid in expected_ids:
        assert pid in plug_map
        assert plug_map[pid]["enabled"] is True
        assert plug_map[pid]["load_error"] is None
        assert c.get(f"/plugins/{pid}/frontend/index.js").status_code == 200
        assert c.get(f"/plugins/{pid}/frontend/style.css").status_code == 200

    # Zero-state read checks across read/export/aggregation plugins (no persistent mutation)
    assert c.get("/api/v1/plugins/ocr-clipper/history", headers=hdr).status_code == 200
    assert c.get("/api/v1/plugins/doc-importer/batches", headers=hdr).status_code == 200
    assert c.get("/api/v1/plugins/slide-brief-exporter/sources", headers=hdr).status_code == 200
    assert c.get("/api/v1/plugins/daily-context-aggregator/timeline", headers=hdr).status_code == 200
    assert c.get("/api/v1/plugins/project-retro-aggregator/projects", headers=hdr).status_code == 200
    assert c.get("/api/v1/plugins/problem-pattern-miner/clusters", headers=hdr).status_code == 200
    assert c.get("/api/v1/plugins/semantic-linker/suggestions", headers=hdr).status_code == 200
    assert c.get("/api/v1/plugins/skill-radar-aggregator/overview?days=90", headers=hdr).status_code == 200

    # Slide HTML export generates valid escaped HTML document without touching disk
    html_resp = c.post(
        "/api/v1/plugins/slide-brief-exporter/export-html",
        headers=hdr,
        json={
            "deck_title": "线上回归测试 <script>alert(1)</script>",
            "presenter": "tester",
            "theme": "indigo-modern",
            "slides": [{"title": "总结", "bullets": ["系统运行稳定"]}],
        },
    )
    assert html_resp.status_code == 200
    assert "<script>alert(1)</script>" not in html_resp.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_resp.text

    integ = c.get("/api/v1/system/integrity-check", headers=hdr).json()["data"]
    assert integ["is_consistent"] is True


@pytest.mark.system
@pytest.mark.e2e
def test_system_phase2_plugins_live(
    live_ctx: tuple[httpx.Client, dict[str, str], dict[str, str]],
) -> None:
    """Verify all 17 plugins + Phase 1 scheduler monitor + Phase 2 live read/stateless ops."""
    c, hdr, _env = live_ctx
    phase2_ids = [
        "focus-timer",
        "snippet-vault",
        "rss-digest",
        "flashcard-review",
        "ical-agenda",
        "git-activity-sync",
        "vault-janitor",
    ]

    plugs = c.get("/api/v1/plugins", headers=hdr)
    assert plugs.status_code == 200
    plug_map = {p["id"]: p for p in plugs.json()["data"]["items"]}
    assert len(plug_map) >= 17
    for pid in phase2_ids:
        assert pid in plug_map
        assert plug_map[pid]["enabled"] is True
        assert plug_map[pid]["load_error"] is None
        assert c.get(f"/plugins/{pid}/frontend/index.js").status_code == 200
        assert c.get(f"/plugins/{pid}/frontend/style.css").status_code == 200

    # Scheduler monitor shows rss-digest registered job
    jobs = c.get("/api/v1/plugins/scheduler/jobs", headers=hdr)
    assert jobs.status_code == 200
    assert any(j["plugin_id"] == "rss-digest" for j in jobs.json()["data"]["items"])

    # Clean zero-state reads across all 7 Phase 2 plugins
    assert c.get("/api/v1/plugins/focus-timer/sessions", headers=hdr).status_code == 200
    assert c.get("/api/v1/plugins/snippet-vault/snippets", headers=hdr).status_code == 200
    assert c.get("/api/v1/plugins/rss-digest/items", headers=hdr).status_code == 200
    assert c.get("/api/v1/plugins/flashcard-review/due", headers=hdr).status_code == 200
    assert c.get("/api/v1/plugins/ical-agenda/status", headers=hdr).status_code == 200
    assert c.get("/api/v1/plugins/git-activity-sync/status", headers=hdr).status_code == 200
    scan = c.get("/api/v1/plugins/vault-janitor/scan", headers=hdr)
    assert scan.status_code == 200
    health_score = scan.json()["data"]["health_score"]
    assert isinstance(health_score, int) and 0 <= health_score <= 100

    # Stateless git log parse works live without touching disk
    parsed = c.post(
        "/api/v1/plugins/git-activity-sync/parse-log",
        headers=hdr,
        json={"raw_log": "a1b2c3d feat: launch phase2 plugins\n9e8f7a6 fix: validate url", "repo_name": "demo"},
    )
    assert parsed.status_code == 200
    assert parsed.json()["data"]["total"] == 2

    integ = c.get("/api/v1/system/integrity-check", headers=hdr).json()["data"]
    assert integ["is_consistent"] is True


@pytest.mark.system
@pytest.mark.e2e
def test_system_zip_hot_install_and_uninstall_live(
    live_ctx: tuple[httpx.Client, dict[str, str], dict[str, str]],
) -> None:
    """Verify runtime ZIP plugin hot-install into custom_plugins/, live execution, and hot-uninstall."""
    c, hdr, _env = live_ctx
    plugin_id = f"live-hot-{uuid.uuid4().hex[:6]}"
    spec_payload = {
        "plugin_id": plugin_id,
        "name": "热部署验证插件",
        "version": "1.0.0",
        "permissions": ["records:read"],
        "include_backend": True,
        "include_frontend": True,
        "include_route": True,
        "include_widget": False,
        "include_tests": False,
    }

    zresp = c.post("/api/v1/plugins/plugin-scaffold/download-zip", headers=hdr, json=spec_payload)
    assert zresp.status_code == 200 and zresp.content[:2] == b"PK"

    installed = False
    try:
        inst = c.post(
            "/api/v1/plugins/install-zip",
            headers=hdr,
            files={"file": (f"{plugin_id}.zip", zresp.content, "application/zip")},
        )
        assert inst.status_code == 201, inst.text
        installed = True
        assert inst.json()["data"]["id"] == plugin_id

        active = c.get("/api/v1/plugins/active", headers=hdr)
        assert active.status_code == 200
        assert any(p["id"] == plugin_id for p in active.json()["data"]["items"])

        info = c.get(f"/api/v1/plugins/{plugin_id}/info", headers=hdr)
        assert info.status_code == 200
        assert c.get(f"/plugins/{plugin_id}/frontend/index.js").status_code == 200
    finally:
        if installed:
            uninst = c.delete(f"/api/v1/plugins/{plugin_id}", headers=hdr)
            assert uninst.status_code == 200, uninst.text

    assert c.get(f"/plugins/{plugin_id}/frontend/index.js").status_code == 404
    plugs = c.get("/api/v1/plugins", headers=hdr).json()["data"]["items"]
    assert all(p["id"] != plugin_id for p in plugs)


@pytest.mark.system
@pytest.mark.e2e
def test_system_cross_plugin_closed_loop_live(
    live_ctx: tuple[httpx.Client, dict[str, str], dict[str, str]],
) -> None:
    """Verify full cross-plugin closed loop (focus/snippet -> records -> janitor/linker/timeline/quiz -> cleanup)."""
    c, hdr, _env = live_ctx
    tag = f"ClosedLoop_{uuid.uuid4().hex[:6]}"
    session_ids: list[str] = []
    snippet_ids: list[str] = []
    record_ids: list[str] = []
    knowledge_ids: list[str] = []

    try:
        # 1. Focus Timer writes a live Work Record
        ft = c.post(
            "/api/v1/plugins/focus-timer/sessions",
            headers=hdr,
            json={
                "duration_minutes": 25,
                "mode": "focus",
                "summary": f"深度专注验证闭环 {tag}",
                "tags": [tag],
                "save_as_record": True,
            },
        )
        assert ft.status_code == 201, ft.text
        ft_sess = ft.json()["data"]["session"]
        session_ids.append(ft_sess["session_id"])
        assert ft_sess["record_id"]
        record_ids.append(ft_sess["record_id"])

        # 2. Snippet Vault saves snippet -> exports to Work Record
        sn = c.post(
            "/api/v1/plugins/snippet-vault/snippets",
            headers=hdr,
            json={
                "title": f"LoopCmd_{tag}",
                "language": "bash",
                "code": f"echo {tag}",
                "description": "闭环测试命令",
                "tags": [tag],
            },
        )
        assert sn.status_code == 201, sn.text
        snip_id = sn.json()["data"]["snippet_id"]
        snippet_ids.append(snip_id)

        tr = c.post(
            f"/api/v1/plugins/snippet-vault/snippets/{snip_id}/to-record",
            headers=hdr,
            json={"variables": {}},
        )
        assert tr.status_code == 200, tr.text
        rec_id_2 = tr.json()["data"]["record_id"]
        record_ids.append(rec_id_2)

        # 3. Knowledge Article -> Flashcard quiz + Vault Janitor scan + Semantic Linker + Daily Timeline
        ka = c.post(
            "/api/v1/knowledge/articles",
            headers=hdr,
            json={
                "title": f"LoopKnowledge_{tag}",
                "type": "article",
                "content": f"核心闭环原则 {tag} 与 [[MissingTarget_{tag}]]",
                "tags": [tag],
            },
        )
        assert ka.status_code in (200, 201), ka.text
        ka_id = ka.json()["data"]["id"]
        knowledge_ids.append(ka_id)

        # FTS5 finds records & knowledge
        srch = c.get("/api/v1/search", params={"q": tag}, headers=hdr)
        assert srch.status_code == 200
        assert srch.json()["data"]["total"] >= 3

        # Vault Janitor detects dangling wikilink [[MissingTarget_...]]
        scan = c.get("/api/v1/plugins/vault-janitor/scan", headers=hdr)
        assert scan.status_code == 200
        assert scan.json()["data"]["summary"]["dangling_count"] >= 1

        # Daily Context Aggregator sees today's timeline events
        tl = c.get("/api/v1/plugins/daily-context-aggregator/timeline", headers=hdr)
        assert tl.status_code == 200
        assert len(tl.json()["data"]["events"]) >= 2

        # Flashcard Review generates a quiz for the knowledge article
        qz = c.post(
            "/api/v1/plugins/flashcard-review/quiz",
            headers=hdr,
            json={"article_id": ka_id, "use_ai": False},
        )
        assert qz.status_code == 200
        assert qz.json()["data"]["question"]

        # Semantic Linker suggestions runs without error
        sl = c.get("/api/v1/plugins/semantic-linker/suggestions", headers=hdr)
        assert sl.status_code == 200
    finally:
        for sid in session_ids:
            c.delete(f"/api/v1/plugins/focus-timer/sessions/{sid}", headers=hdr)
        for snid in snippet_ids:
            c.delete(f"/api/v1/plugins/snippet-vault/snippets/{snid}", headers=hdr)
        for rid in record_ids:
            c.delete(f"/api/v1/records/{rid}", headers=hdr)
            c.delete(f"/api/v1/trash/record/{rid}/permanent", headers=hdr)
        for kid in knowledge_ids:
            c.delete(f"/api/v1/knowledge/articles/{kid}", headers=hdr)
            c.delete(f"/api/v1/trash/knowledge/{kid}/permanent", headers=hdr)

    assert c.post("/api/v1/sync/trigger", headers=hdr).status_code == 200
    integ = c.get("/api/v1/system/integrity-check", headers=hdr).json()["data"]
    assert integ["is_consistent"] is True


@pytest.mark.system
@pytest.mark.e2e
def test_system_job_tracker_and_plugin_order_live(
    live_ctx: tuple[httpx.Client, dict[str, str], dict[str, str]],
) -> None:
    """Verify job-tracker plugin lifecycle and custom plugin ordering live in Docker."""
    c, hdr, _env = live_ctx

    # 1. Verify custom plugin order & reset live
    plugs = c.get("/api/v1/plugins", headers=hdr)
    assert plugs.status_code == 200
    ids = [p["id"] for p in plugs.json()["data"]["items"]]
    assert "job-tracker" in ids and len(ids) >= 18

    try:
        ord_res = c.put(
            "/api/v1/plugins/order",
            headers=hdr,
            json={"order": ["job-tracker", "web-clipper"]},
        )
        assert ord_res.status_code == 200
        assert ord_res.json()["data"]["order"][:2] == ["job-tracker", "web-clipper"]

        active = c.get("/api/v1/plugins/active", headers=hdr).json()["data"]["items"]
        assert [p["id"] for p in active[:2]] == ["job-tracker", "web-clipper"]
    finally:
        assert c.delete("/api/v1/plugins/order", headers=hdr).status_code == 200

    # 2. Verify job-tracker create -> stage transition -> event -> cleanup
    tag = f"LiveJob_{uuid.uuid4().hex[:6]}"
    job_id = ""
    rec_ids: list[str] = []
    task_ids: list[str] = []
    try:
        app_res = c.post(
            "/api/v1/plugins/job-tracker/applications",
            headers=hdr,
            json={
                "company": f"LiveCorp_{tag}",
                "role": "后端架构师",
                "stage": "applied",
                "priority": "high",
                "next_action": "准备一面",
                "next_date": "2026-12-10",
                "create_task": True,
            },
        )
        assert app_res.status_code == 201, app_res.text
        app_data = app_res.json()["data"]["application"]
        job_id = app_data["job_id"]
        if app_data.get("linked_task_id"):
            task_ids.append(app_data["linked_task_id"])

        mv = c.patch(
            f"/api/v1/plugins/job-tracker/applications/{job_id}/stage",
            headers=hdr,
            json={"stage": "interview_1"},
        )
        assert mv.status_code == 200 and mv.json()["data"]["application"]["stage"] == "interview_1"

        ev = c.post(
            f"/api/v1/plugins/job-tracker/applications/{job_id}/events",
            headers=hdr,
            json={
                "stage": "offer",
                "round_name": "HR谈薪",
                "result": "passed",
                "questions": f"薪资结构与入职安排 {tag}",
                "save_as_record": True,
            },
        )
        assert ev.status_code == 201
        if ev.json()["data"]["event"].get("record_id"):
            rec_ids.append(ev.json()["data"]["event"]["record_id"])
    finally:
        if job_id:
            c.delete(f"/api/v1/plugins/job-tracker/applications/{job_id}", headers=hdr)
        for tid in task_ids:
            c.delete(f"/api/v1/tasks/{tid}", headers=hdr)
            c.delete(f"/api/v1/trash/task/{tid}/permanent", headers=hdr)
        for rid in rec_ids:
            c.delete(f"/api/v1/records/{rid}", headers=hdr)
            c.delete(f"/api/v1/trash/record/{rid}/permanent", headers=hdr)

    assert c.post("/api/v1/sync/trigger", headers=hdr).status_code == 200
    integ = c.get("/api/v1/system/integrity-check", headers=hdr).json()["data"]
    assert integ["is_consistent"] is True


@pytest.mark.system
def test_system_live_milestones_links_shares_init_preview_and_slides(
    live_ctx: tuple[httpx.Client, dict[str, str], dict[str, str]],
) -> None:
    """Live Docker integration coverage for milestones, manual links, shares batch/filter, init preview, & slide history."""
    c, hdr, env = live_ctx
    tag = uuid.uuid4().hex[:6]
    pw = env["WORKLOG_ADMIN_PASSWORD"]

    # 1. Verify password endpoint & system initialize preview
    assert c.post("/api/v1/auth/verify-password", headers=hdr, json={"password": "wrong-pw"}).status_code == 400
    assert c.post("/api/v1/auth/verify-password", headers=hdr, json={"password": pw}).status_code == 200
    prev = c.get("/api/v1/system/initialize/preview", headers=hdr)
    assert prev.status_code == 200
    resources = prev.json()["data"]["resources"]
    assert len(resources) == 13
    catalog = next(r["plugins"] for r in resources if r["id"] == "plugins_data")
    assert {"automation-rules", "daily-hotspots", "rss-digest", "workflow-pipelines"} <= {
        p["id"] for p in catalog if p["definitions"] and not p["unavailable"] and len(p["revision"]) == 64
    }
    assert {row["id"] for row in resources if row["category"] == "plugins"} == {
        "plugins_data", "plugins_config", "custom_plugins",
    }

    pid = ""
    tid = ""
    rid = ""
    aid = ""
    share_id = ""
    deck_id = ""
    try:
        # 2. Milestone from task + project manual knowledge link + record manual link + share filter/batch
        pid = c.post("/api/v1/projects", headers=hdr, json={"name": f"LiveProj_{tag}"}).json()["data"]["id"]
        tid = c.post(
            "/api/v1/tasks",
            headers=hdr,
            json={"title": f"LiveTask_{tag}", "project_id": pid, "due_date": "2026-12-28"},
        ).json()["data"]["id"]
        aid = c.post(
            "/api/v1/knowledge/articles",
            headers=hdr,
            json={"type": "memory", "title": f"LiveKnow_{tag}", "content": "Live 知识测试"},
        ).json()["data"]["id"]
        rid = c.post(
            "/api/v1/records",
            headers=hdr,
            json={"title": f"LiveRec_{tag}", "content": "Live 记录测试", "project_id": pid},
        ).json()["data"]["id"]

        ms = c.post(
            f"/api/v1/projects/{pid}/milestones",
            headers=hdr,
            json={"source_type": "task", "source_id": tid},
        )
        assert ms.status_code == 201 and ms.json()["data"]["source_type"] == "task"
        assert (
            c.post(f"/api/v1/projects/{pid}/knowledge-links", headers=hdr, json={"article_id": aid}).status_code == 200
        )
        assert (
            c.delete(f"/api/v1/projects/{pid}/knowledge-links/{aid}", headers=hdr).status_code == 200
        )

        rlk = c.post(
            f"/api/v1/records/{rid}/links",
            headers=hdr,
            json={"target_type": "knowledge", "target_id": aid, "target_title": f"LiveKnow_{tag}"},
        )
        assert rlk.status_code == 200 and len(rlk.json()["data"]["record"]["outgoing_links"]) == 1
        assert (
            c.delete(
                f"/api/v1/records/{rid}/links",
                params={"target_id": aid, "target_title": f"LiveKnow_{tag}"},
                headers=hdr,
            ).status_code
            == 200
        )

        share_id = c.post(
            "/api/v1/shares",
            headers=hdr,
            json={"entity_type": "record", "entity_id": rid},
        ).json()["data"]["id"]
        assert c.get(f"/api/v1/shares?status=active&q=LiveRec_{tag}", headers=hdr).json()["data"]["total"] == 1
        assert c.post("/api/v1/shares/batch", headers=hdr, json={"ids": [share_id], "action": "revoke"}).status_code == 200
        assert c.post("/api/v1/shares/batch", headers=hdr, json={"ids": [share_id], "action": "delete"}).status_code == 200
        share_id = ""

        # 3. slide-brief-exporter build + single history entry delete
        built = c.post(
            "/api/v1/plugins/slide-brief-exporter/build",
            headers=hdr,
            json={
                "source_type": "custom",
                "raw_markdown": f"# LiveSlide_{tag}\n\n- 里程碑测试",
                "title": f"LiveSlide_{tag}",
                "use_ai": False,
            },
        )
        assert built.status_code == 200
        deck_id = built.json()["data"]["deck_id"]
        assert c.delete(f"/api/v1/plugins/slide-brief-exporter/history/{deck_id}", headers=hdr).status_code == 200
        deck_id = ""
    finally:
        if deck_id:
            c.delete(f"/api/v1/plugins/slide-brief-exporter/history/{deck_id}", headers=hdr)
        if share_id:
            c.delete(f"/api/v1/shares/{share_id}?permanent=true", headers=hdr)
        if rid:
            c.delete(f"/api/v1/records/{rid}", headers=hdr)
            c.delete(f"/api/v1/trash/record/{rid}/permanent", headers=hdr)
        if tid:
            c.delete(f"/api/v1/tasks/{tid}", headers=hdr)
            c.delete(f"/api/v1/trash/task/{tid}/permanent", headers=hdr)
        if aid:
            c.delete(f"/api/v1/knowledge/articles/{aid}", headers=hdr)
            c.delete(f"/api/v1/trash/knowledge/{aid}/permanent", headers=hdr)
        if pid:
            c.delete(f"/api/v1/projects/{pid}", headers=hdr)
            c.delete(f"/api/v1/trash/project/{pid}/permanent", headers=hdr)

    assert c.get("/api/v1/system/integrity-check", headers=hdr).json()["data"]["is_consistent"] is True
