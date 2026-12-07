from __future__ import annotations

import importlib.util
import json
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings, reset_settings_cache
from app.database import Database
from app.exceptions import AppError
from app.plugins.manager import PluginContext, PluginManager

REPO_ROOT = Path(__file__).resolve().parent.parent
CLIPPER_ENTRY_PATH = REPO_ROOT / "plugins" / "web-clipper" / "backend" / "entry.py"


def _load_clipper_module():
    spec = importlib.util.spec_from_file_location("test_web_clipper_entry", CLIPPER_ENTRY_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------- Unit tests: SSRF, HTML->Markdown, Manifest Discovery & Permissions ----------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "ftp://example.com/a.html",
        "http://localhost:8080/api/v1/health",
        "http://127.0.0.1:8081/dav",
        "http://169.254.169.254/latest/meta-data",
        "http://192.168.1.10/admin",
        "http://10.0.0.1/",
        "http://service.internal/secret",
        "not-a-url",
    ],
)
def test_ssrf_blocks_forbidden_schemes_and_private_hosts(bad_url: str):
    clipper = _load_clipper_module()
    with pytest.raises(AppError):
        clipper.validate_public_http_url(bad_url)


def test_ssrf_blocks_domain_resolving_to_private_ip(monkeypatch: pytest.MonkeyPatch):
    clipper = _load_clipper_module()

    def fake_getaddrinfo(host: str, port: int, type: int = 0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.2", port))]

    monkeypatch.setattr(clipper.socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(AppError) as exc_info:
        clipper.validate_public_http_url("https://rebind.example.com/article")
    assert exc_info.value.code == "E-4003"


def test_ssrf_allows_public_ip_resolution(monkeypatch: pytest.MonkeyPatch):
    clipper = _load_clipper_module()

    def fake_getaddrinfo(host: str, port: int, type: int = 0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(clipper.socket, "getaddrinfo", fake_getaddrinfo)
    assert clipper.validate_public_http_url("https://example.com/post") == "https://example.com/post"


def test_extract_markdown_from_html_prefers_article_and_strips_chrome():
    clipper = _load_clipper_module()
    html = """
    <html>
      <head>
        <title>Test Site - Ignore Suffix</title>
        <meta property="og:title" content="深入理解插件微内核" />
        <meta name="description" content="插件系统的核心边界设计总结" />
        <style>.hidden { display: none; }</style>
      </head>
      <body>
        <nav><a href="/home">首页导航</a> | <a href="/login">登录</a></nav>
        <article>
          <h1>微内核设计要点</h1>
          <p>第一段说明如何做<a href="/docs/sdk">权限隔离</a>与 <code>ctx.data_dir</code> 存储。</p>
          <ul><li>清单 1</li><li>清单 2</li></ul>
          <pre><code>def register(ctx): pass</code></pre>
        </article>
        <script>alert("xss")</script>
      </body>
    </html>
    """
    parsed = clipper.extract_markdown_from_html(html, base_url="https://docs.example.com/blog/1")
    assert parsed["title"] == "深入理解插件微内核"
    assert parsed["description"] == "插件系统的核心边界设计总结"
    md = parsed["markdown"]
    assert "# 微内核设计要点" in md
    assert "[权限隔离](https://docs.example.com/docs/sdk)" in md
    assert "- 清单 1" in md
    assert "```" in md and "def register(ctx): pass" in md
    assert "首页导航" not in md
    assert 'alert("xss")' not in md


def test_plugin_manager_tolerates_malformed_and_mismatched_manifests(
    isolated_env: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    plugins_dir = tmp_path / "custom_plugins"
    (plugins_dir / "bad-json").mkdir(parents=True)
    (plugins_dir / "bad-json" / "plugin.json").write_text("{invalid json", encoding="utf-8")

    (plugins_dir / "mismatch").mkdir(parents=True)
    (plugins_dir / "mismatch" / "plugin.json").write_text(
        json.dumps({"id": "other-id", "name": "Mismatch", "version": "1.0.0"}),
        encoding="utf-8",
    )

    (plugins_dir / "valid-minimal").mkdir(parents=True)
    (plugins_dir / "valid-minimal" / "plugin.json").write_text(
        json.dumps({"id": "valid-minimal", "name": "Minimal", "version": "0.1.0", "permissions": []}),
        encoding="utf-8",
    )

    monkeypatch.setenv("WORKLOG_PLUGINS_DIR", str(plugins_dir))
    reset_settings_cache()
    settings = get_settings()
    db = Database(settings.db_path)
    db.init_schema()
    mgr = PluginManager(db, settings)
    discovered = mgr.scan_plugins()

    assert discovered["bad-json"]["load_error"]
    assert discovered["mismatch"]["load_error"]
    assert not discovered["valid-minimal"]["load_error"]

    # Permission checks on PluginContext
    ctx = PluginContext("valid-minimal", plugins_dir / "valid-minimal", discovered["valid-minimal"]["manifest"], mgr)
    with pytest.raises(AppError) as k_err:
        _ = ctx.knowledge
    assert k_err.value.code == "E-1003"
    with pytest.raises(AppError) as r_err:
        _ = ctx.records
    assert r_err.value.code == "E-1003"
    with pytest.raises(AppError) as l_err:
        _ = ctx.llm
    assert l_err.value.code == "E-1003"
    with pytest.raises(AppError) as s_err:
        ctx.register_scheduler(60, lambda: None)
    assert s_err.value.code == "E-1003"


# ---------------- API & Integration tests: Plugin Lifecycle, Settings, Web Clipper Flow ----------------


def test_plugin_lifecycle_and_encrypted_settings(client: TestClient, auth_headers: dict[str, str]):
    # Unauthenticated access is blocked
    assert client.get("/api/v1/plugins").status_code == 401
    assert client.get("/api/v1/plugins/active").status_code == 401
    assert client.post("/api/v1/plugins/web-clipper/preview", json={"raw_text": "hello"}).status_code == 401

    # List plugins & active manifests
    res = client.get("/api/v1/plugins", headers=auth_headers)
    assert res.status_code == 200
    items = res.json()["data"]["items"]
    clipper_item = next(p for p in items if p["id"] == "web-clipper")
    assert clipper_item["enabled"] is True
    assert clipper_item["load_error"] is None

    active = client.get("/api/v1/plugins/active", headers=auth_headers)
    assert active.status_code == 200
    assert any(p["id"] == "web-clipper" for p in active.json()["data"]["items"])

    # Disable takes effect immediately without restart -> plugin route returns 403 E-4004
    dis = client.post("/api/v1/plugins/web-clipper/disable", headers=auth_headers)
    assert dis.status_code == 200
    assert dis.json()["data"]["enabled"] is False

    blocked = client.post(
        "/api/v1/plugins/web-clipper/preview",
        headers=auth_headers,
        json={"raw_text": "Should fail while disabled"},
    )
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "E-4004"

    active_after_dis = client.get("/api/v1/plugins/active", headers=auth_headers)
    assert not any(p["id"] == "web-clipper" for p in active_after_dis.json()["data"]["items"])

    # Re-enable takes effect immediately
    ena = client.post("/api/v1/plugins/web-clipper/enable", headers=auth_headers)
    assert ena.status_code == 200
    assert ena.json()["data"]["enabled"] is True

    # Secret field encryption, masking, preservation when omitted, and clearing when ""
    upd1 = client.put(
        "/api/v1/plugins/web-clipper/settings",
        headers=auth_headers,
        json={"config": {"default_target": "record", "max_content_chars": 8000, "extractor_api_token": "secret-tok-999"}},
    )
    assert upd1.status_code == 200
    cfg1 = upd1.json()["data"]["config"]
    assert cfg1["default_target"] == "record"
    assert cfg1["max_content_chars"] == 8000
    assert cfg1["extractor_api_token_configured"] is True
    assert "secret-tok-999" not in json.dumps(cfg1)

    # Omitting secret keeps it configured
    upd2 = client.put(
        "/api/v1/plugins/web-clipper/settings",
        headers=auth_headers,
        json={"config": {"ai_summarize": False}},
    )
    assert upd2.status_code == 200
    assert upd2.json()["data"]["config"]["extractor_api_token_configured"] is True

    # Empty string clears secret
    upd3 = client.put(
        "/api/v1/plugins/web-clipper/settings",
        headers=auth_headers,
        json={"config": {"extractor_api_token": ""}},
    )
    assert upd3.status_code == 200
    assert upd3.json()["data"]["config"]["extractor_api_token_configured"] is False


def test_web_clipper_url_fetch_mocked_and_redirect_ssrf_and_captcha(
    client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    # Find loaded plugin module so we patch its live functions
    import sys

    plugin_mod = sys.modules["worklog_plugin_web_clipper"]
    orig_httpx_client = httpx.Client

    def fake_getaddrinfo(host: str, port: int, type: int = 0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(plugin_mod.socket, "getaddrinfo", fake_getaddrinfo)

    # 1. Redirect to localhost must be rejected on hop
    def fake_redirect_client(*args, **kwargs):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"location": "http://127.0.0.1:8080/internal"})

        return orig_httpx_client(transport=httpx.MockTransport(handler), follow_redirects=False)

    monkeypatch.setattr(plugin_mod.httpx, "Client", fake_redirect_client)
    res_redir = client.post(
        "/api/v1/plugins/web-clipper/preview",
        headers=auth_headers,
        json={"url": "https://example.com/start"},
    )
    assert res_redir.status_code == 400
    assert res_redir.json()["code"] == "E-4003"

    # 2. HTTP 403 / CAPTCHA transparently returns 422 asking user to paste instead of bypassing
    def fake_403_client(*args, **kwargs):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, text="Forbidden")

        return orig_httpx_client(transport=httpx.MockTransport(handler), follow_redirects=False)

    monkeypatch.setattr(plugin_mod.httpx, "Client", fake_403_client)
    res_403 = client.post(
        "/api/v1/plugins/web-clipper/preview",
        headers=auth_headers,
        json={"url": "https://example.com/protected"},
    )
    assert res_403.status_code == 422
    assert "粘贴" in res_403.json()["message"]

    def fake_captcha_client(*args, **kwargs):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html><title>Just a moment...</title><div class='cf-turnstile'></div></html>")

        return orig_httpx_client(transport=httpx.MockTransport(handler), follow_redirects=False)

    monkeypatch.setattr(plugin_mod.httpx, "Client", fake_captcha_client)
    res_cap = client.post(
        "/api/v1/plugins/web-clipper/preview",
        headers=auth_headers,
        json={"url": "https://example.com/turnstile"},
    )
    assert res_cap.status_code == 422
    assert "不绕过" in res_cap.json()["message"]

    # 3. Normal HTML response + mocked LLM summarization
    def fake_ok_client(*args, **kwargs):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                text="<html><head><title>FastAPI Tips</title></head><body><article><h1>FastAPI</h1><p>Async routers scale well.</p></article></body></html>",
            )

        return orig_httpx_client(transport=httpx.MockTransport(handler), follow_redirects=False)

    monkeypatch.setattr(plugin_mod.httpx, "Client", fake_ok_client)
    monkeypatch.setattr("app.services.llm_service.LLMService.is_configured", lambda self: True)
    monkeypatch.setattr(
        "app.services.llm_service.LLMService.chat",
        lambda self, messages, **kw: {
            "available": True,
            "content": '{"title": "FastAPI 异步路由要点", "summary": "FastAPI 支持高效异步路由与插件化扩展。", "tags": ["FastAPI", "Python"]}',
            "message": "ok",
        },
    )

    res_ok = client.post(
        "/api/v1/plugins/web-clipper/preview",
        headers=auth_headers,
        json={"url": "https://example.com/fastapi", "use_ai": True},
    )
    assert res_ok.status_code == 200
    data = res_ok.json()["data"]
    assert data["ai_used"] is True
    assert data["title"] == "FastAPI 异步路由要点"
    assert "FastAPI 支持高效异步路由" in data["summary"]
    assert "Async routers scale well." in data["markdown"]
    assert data["tags"] == ["FastAPI", "Python"]


def test_web_clipper_save_knowledge_record_history_and_integrity(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    # Preview from pasted HTML (offline fallback without LLM key)
    prev = client.post(
        "/api/v1/plugins/web-clipper/preview",
        headers=auth_headers,
        json={
            "url": "https://notes.example.org/microkernel",
            "raw_html": "<html><head><meta name='description' content='微内核架构笔记'></head><body><main><h2>核心结构</h2><p>插件数据存储在 data/plugins 中。</p></main></body></html>",
            "use_ai": True,
        },
    )
    assert prev.status_code == 200
    pdata = prev.json()["data"]
    assert pdata["ai_used"] is False
    assert "核心结构" in pdata["markdown"]

    # Save to Knowledge Base
    save_k = client.post(
        "/api/v1/plugins/web-clipper/save",
        headers=auth_headers,
        json={
            "target": "knowledge",
            "title": "微内核架构学习笔记",
            "summary": pdata["summary"],
            "content": pdata["markdown"],
            "source_url": "https://notes.example.org/microkernel",
            "tags": ["architecture", "plugin"],
            "reading_status": "unread",
        },
    )
    assert save_k.status_code == 201
    sk = save_k.json()["data"]
    assert sk["target"] == "knowledge"

    # Save to Record (note)
    save_r = client.post(
        "/api/v1/plugins/web-clipper/save",
        headers=auth_headers,
        json={
            "target": "record",
            "title": "日常剪藏片段",
            "summary": "简短摘要",
            "content": "需要进一步整理的工程要点。",
            "source_url": "",
            "tags": ["clip"],
        },
    )
    assert save_r.status_code == 201
    sr = save_r.json()["data"]
    assert sr["target"] == "record"

    # Both searchable via FTS5
    s1 = client.get("/api/v1/search?q=微内核架构学习笔记", headers=auth_headers)
    assert s1.status_code == 200
    assert s1.json()["data"]["total"] >= 1

    # History stored in data/plugins/web-clipper/history.json (NOT in worklog/)
    history_file = isolated_env["data"] / "plugins" / "web-clipper" / "history.json"
    assert history_file.is_file()
    assert not (isolated_env["worklog"] / "plugins").exists()

    hist = client.get("/api/v1/plugins/web-clipper/history", headers=auth_headers)
    assert hist.status_code == 200
    assert hist.json()["data"]["total"] == 2

    # Integrity check must pass even with plugin history file present
    integ = client.get("/api/v1/system/integrity-check", headers=auth_headers)
    assert integ.status_code == 200
    assert integ.json()["data"]["is_consistent"] is True

    # Rebuild index must preserve plugin config and enabled state
    client.put(
        "/api/v1/plugins/web-clipper/settings",
        headers=auth_headers,
        json={"config": {"default_target": "record", "extractor_api_token": "persist-secret"}},
    )
    reb = client.post("/api/v1/backup/rebuild-index", headers=auth_headers)
    assert reb.status_code == 200
    plug_after = client.get("/api/v1/plugins", headers=auth_headers).json()["data"]["items"]
    clipper_after = next(p for p in plug_after if p["id"] == "web-clipper")
    assert clipper_after["enabled"] is True
    assert clipper_after["config"]["default_target"] == "record"
    assert clipper_after["config"]["extractor_api_token_configured"] is True

    # Delete single history entry & clear history
    del_one = client.delete(f"/api/v1/plugins/web-clipper/history/{sk['clip_id']}", headers=auth_headers)
    assert del_one.status_code == 200
    assert client.get("/api/v1/plugins/web-clipper/history", headers=auth_headers).json()["data"]["total"] == 1

    del_all = client.delete("/api/v1/plugins/web-clipper/history", headers=auth_headers)
    assert del_all.status_code == 200
    assert del_all.json()["data"]["removed"] == 1
    assert client.get("/api/v1/plugins/web-clipper/history", headers=auth_headers).json()["data"]["total"] == 0


def test_web_clipper_unlimited_and_custom_max_content_chars(
    client: TestClient, auth_headers: dict[str, str]
):
    long_body = ("A" * 12000) + "\n\n段落分界线\n\n" + ("B" * 45000)
    assert len(long_body) > 55000

    # 1. Default (0 = unlimited) must NOT truncate long article
    p_default = client.post(
        "/api/v1/plugins/web-clipper/preview",
        headers=auth_headers,
        json={"title": "长文章无限制测试", "raw_text": long_body, "use_ai": False},
    )
    assert p_default.status_code == 200
    d1 = p_default.json()["data"]
    assert d1["max_content_chars"] == 0
    assert d1["truncated"] is False
    assert d1["markdown"] == long_body
    assert "截断" not in d1["markdown"]

    # 2. Values > 50000 are accepted (no artificial 50000 ceiling) and negative values rejected
    bad = client.put(
        "/api/v1/plugins/web-clipper/settings",
        headers=auth_headers,
        json={"config": {"max_content_chars": -1}},
    )
    assert bad.status_code == 400

    high = client.put(
        "/api/v1/plugins/web-clipper/settings",
        headers=auth_headers,
        json={"config": {"max_content_chars": 200000}},
    )
    assert high.status_code == 200
    assert high.json()["data"]["config"]["max_content_chars"] == 200000

    # 3. Explicit positive cap truncates and reports truncated=True
    cap = client.put(
        "/api/v1/plugins/web-clipper/settings",
        headers=auth_headers,
        json={"config": {"max_content_chars": 500}},
    )
    assert cap.status_code == 200
    p_cap = client.post(
        "/api/v1/plugins/web-clipper/preview",
        headers=auth_headers,
        json={"title": "截断测试", "raw_text": long_body, "use_ai": False},
    )
    assert p_cap.status_code == 200
    d_cap = p_cap.json()["data"]
    assert d_cap["truncated"] is True
    assert d_cap["max_content_chars"] == 500
    assert "正文已按插件上限截断" in d_cap["markdown"]

    # 4. Setting back to 0 disables truncation again
    unlim = client.put(
        "/api/v1/plugins/web-clipper/settings",
        headers=auth_headers,
        json={"config": {"max_content_chars": 0}},
    )
    assert unlim.status_code == 200
    assert unlim.json()["data"]["config"]["max_content_chars"] == 0
    p_unlim = client.post(
        "/api/v1/plugins/web-clipper/preview",
        headers=auth_headers,
        json={"title": "恢复无限测试", "raw_text": long_body, "use_ai": False},
    )
    assert p_unlim.status_code == 200
    d_unlim = p_unlim.json()["data"]
    assert d_unlim["truncated"] is False
    assert d_unlim["markdown"] == long_body


def test_web_clipper_history_excludes_deleted_and_purges_permanent(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    """Deleting a clipped record/article hides it from clip history; permanent delete prunes history.json."""
    sk = client.post(
        "/api/v1/plugins/web-clipper/save",
        headers=auth_headers,
        json={"target": "knowledge", "title": "将被删除的知识剪藏", "content": "内容A"},
    ).json()["data"]
    sr = client.post(
        "/api/v1/plugins/web-clipper/save",
        headers=auth_headers,
        json={"target": "record", "title": "将被删除的记录剪藏", "content": "内容B"},
    ).json()["data"]

    h0 = client.get("/api/v1/plugins/web-clipper/history", headers=auth_headers).json()["data"]
    assert h0["total"] == 2

    # Soft-delete record -> hidden from web-clipper history immediately
    del_r = client.delete(f"/api/v1/records/{sr['entity_id']}", headers=auth_headers)
    assert del_r.status_code == 200
    h1 = client.get("/api/v1/plugins/web-clipper/history", headers=auth_headers).json()["data"]
    assert h1["total"] == 1
    assert h1["items"][0]["entity_id"] == sk["entity_id"]

    # Soft-delete knowledge -> hidden as well
    del_k = client.delete(f"/api/v1/knowledge/articles/{sk['entity_id']}", headers=auth_headers)
    assert del_k.status_code == 200
    h2 = client.get("/api/v1/plugins/web-clipper/history", headers=auth_headers).json()["data"]
    assert h2["total"] == 0

    # Restore record from Trash -> reappears cleanly in history
    rest_r = client.post(f"/api/v1/trash/record/{sr['entity_id']}/restore", headers=auth_headers)
    assert rest_r.status_code == 200
    h3 = client.get("/api/v1/plugins/web-clipper/history", headers=auth_headers).json()["data"]
    assert h3["total"] == 1
    assert h3["items"][0]["entity_id"] == sr["entity_id"]

    # Permanent delete both -> pruned from history.json cleanly
    assert client.delete(f"/api/v1/records/{sr['entity_id']}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/trash/record/{sr['entity_id']}/permanent", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/trash/knowledge/{sk['entity_id']}/permanent", headers=auth_headers).status_code == 200

    h4 = client.get("/api/v1/plugins/web-clipper/history", headers=auth_headers).json()["data"]
    assert h4["total"] == 0
    raw_history = (isolated_env["data"] / "plugins" / "web-clipper" / "history.json").read_text(encoding="utf-8")
    assert sr["clip_id"] not in raw_history
    assert sk["clip_id"] not in raw_history


def test_builtin_plugin_uninstall_and_restore_lifecycle(
    isolated_env: dict[str, Path],
):
    """Any built-in plugin can be uninstalled cleanly (with persistence across restart) and restored."""
    from app.main import create_app
    from tests.conftest import reset_settings_cache

    reset_settings_cache()
    app1 = create_app()
    with TestClient(app1) as tc1:
        tok = tc1.post("/api/v1/auth/login", json={"password": "test-pass-123"}).json()["data"]["access_token"]
        hdrs = {"Authorization": f"Bearer {tok}"}

        items0 = tc1.get("/api/v1/plugins", headers=hdrs).json()["data"]["items"]
        ft = next(p for p in items0 if p["id"] == "focus-timer")
        assert ft["removable"] is True
        assert tc1.get("/plugins/focus-timer/frontend/index.js").status_code == 200

        # Seed plugin private dir to test purge_data=True cleanup
        pdata_dir = isolated_env["data"] / "plugins" / "focus-timer"
        pdata_dir.mkdir(parents=True, exist_ok=True)
        (pdata_dir / "state.json").write_text('{"test": 1}', encoding="utf-8")

        un = tc1.delete("/api/v1/plugins/focus-timer?purge_data=true", headers=hdrs)
        assert un.status_code == 200
        assert un.json()["data"]["uninstalled"] is True
        assert un.json()["data"]["data_purged"] is True
        assert not pdata_dir.exists()

        # Removed from active/all listings and 404 on routes & frontend assets
        ids_after = {p["id"] for p in tc1.get("/api/v1/plugins", headers=hdrs).json()["data"]["items"]}
        assert "focus-timer" not in ids_after
        assert "focus-timer" not in {p["id"] for p in tc1.get("/api/v1/plugins/active", headers=hdrs).json()["data"]["items"]}
        assert tc1.get("/plugins/focus-timer/frontend/index.js").status_code == 404
        assert tc1.get("/api/v1/plugins/focus-timer/sessions", headers=hdrs).status_code == 404

        un_list = tc1.get("/api/v1/plugins/uninstalled", headers=hdrs).json()["data"]["items"]
        assert any(u["id"] == "focus-timer" for u in un_list)

    # Restart persistence check
    reset_settings_cache()
    app2 = create_app()
    with TestClient(app2) as tc2:
        tok2 = tc2.post("/api/v1/auth/login", json={"password": "test-pass-123"}).json()["data"]["access_token"]
        hdrs2 = {"Authorization": f"Bearer {tok2}"}

        ids_restart = {p["id"] for p in tc2.get("/api/v1/plugins", headers=hdrs2).json()["data"]["items"]}
        assert "focus-timer" not in ids_restart
        assert tc2.get("/plugins/focus-timer/frontend/index.js").status_code == 404

        rest = tc2.post("/api/v1/plugins/focus-timer/restore", headers=hdrs2)
        assert rest.status_code == 200
        assert rest.json()["data"]["id"] == "focus-timer"
        assert tc2.get("/plugins/focus-timer/frontend/index.js").status_code == 200
        assert tc2.get("/api/v1/plugins/focus-timer/sessions", headers=hdrs2).status_code == 200
        assert tc2.get("/api/v1/plugins/uninstalled", headers=hdrs2).json()["data"]["items"] == []
