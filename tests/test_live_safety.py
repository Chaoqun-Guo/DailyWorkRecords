"""Exercise live-test safeguards without a socket, real settings or a live service."""
import runpy
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest


@pytest.fixture
def live():
    return runpy.run_path(str(Path(__file__).with_name("test_system_e2e_live.py")))


def test_no_implicit_live_config(live, monkeypatch):
    def denied(*args, **kwargs):
        pytest.fail("Unexpected file read or network access")

    monkeypatch.setattr(live["os"], "open", denied)
    monkeypatch.setattr(httpx, "Client", denied)
    with pytest.raises(pytest.UsageError, match="--dwr-live-config"):
        live["_live_settings"](None, writes=False)


def test_write_gate_before_credentials(live):
    request = SimpleNamespace(node=SimpleNamespace(name="test_system_webdav_bidirectional_pull_merge_and_search_live"),
                              config=SimpleNamespace(getoption=lambda _: False))
    with pytest.raises(pytest.UsageError, match="--dwr-live-writes"):
        live["live_ctx"].__wrapped__(request)


def test_explicit_target_validation(live, tmp_path, monkeypatch):
    config = tmp_path / "live.cfg"
    config.write_text("WORKLOG_ADMIN_PASSWORD=test-only\nWORKLOG_PORT=19080\n")
    config.chmod(0o600)
    settings = live["_live_settings"]
    monkeypatch.setitem(settings.__globals__, "ROOT_DIR", tmp_path)
    with pytest.raises(pytest.UsageError, match="outside"):
        settings(str(config), writes=False)
    monkeypatch.setitem(settings.__globals__, "ROOT_DIR", tmp_path / "repo")
    assert settings(str(config), writes=False)["WORKLOG_PORT"] == "19080"
    with pytest.raises(pytest.UsageError, match="WEBDAV_PORT"):
        settings(str(config), writes=True)
    for port in ("19080", "019080", "0", "65536", "19081/other"):
        config.write_text(f"WORKLOG_ADMIN_PASSWORD=test-only\nWORKLOG_PORT=19080\nWEBDAV_PORT={port}\nWEBDAV_PASS=test-only\n")
        with pytest.raises(pytest.UsageError):
            settings(str(config), writes=True)
    config.chmod(0o644)
    with pytest.raises(pytest.UsageError, match="owner-only"):
        settings(str(config), writes=False)
    config.chmod(0o600)
    config.write_text("WORKLOG_ADMIN_PASSWORD=test-only\nWORKLOG_PORT=19080\nWEBDAV_PORT=19081\nWEBDAV_PASS=test-only\n")
    assert settings(str(config), writes=True)["WEBDAV_PORT"] == "19081"
    link = tmp_path / "linked.cfg"
    link.symlink_to(config)
    with pytest.raises(pytest.UsageError):
        settings(str(link), writes=True)


def test_smoke_uses_explicit_loopback_and_hides_credentials(live, monkeypatch):
    env = {"WORKLOG_ADMIN_PASSWORD": "mock-admin", "WORKLOG_PORT": "19080", "WEBDAV_PASS": "mock-secret"}
    cfg = {"webdav_pass_masked": "***", "llm_configured": False}
    calls = []

    def respond(req):
        assert req.url.host == "127.0.0.1" and req.url.port == 19080
        calls.append(req.url.path)
        if req.url.path.endswith("/health"):
            data = dict(status="healthy", sqlite="ok", fts5="ok", worklog_writable=True)
        elif req.url.path.endswith("/login"):
            assert req.method == "POST"
            data = {"access_token": "mock-token"}
        elif req.url.path.endswith("/config"):
            assert req.headers["Authorization"] == "Bearer mock-token"
            data = cfg
        else:
            assert req.method == "GET"
            data = {}
        return httpx.Response(200, json={"data": data})

    client = httpx.Client

    def connect(**kwargs):
        assert kwargs["trust_env"] is False
        return client(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(httpx, "Client", connect)
    connection = live["_live_connection"].__wrapped__
    monkeypatch.setitem(connection.__globals__, "_live_settings", lambda *a, **kw: env)
    request = SimpleNamespace(config=SimpleNamespace(getoption=lambda _: False))
    session = connection(request)
    ctx = next(session)
    try:
        smoke = live["test_system_docker_health_config_and_assets_live"]
        smoke(ctx)
        assert "/js/app.js" in calls
        cfg["webdav_pass_masked"] = env["WEBDAV_PASS"]
        with pytest.raises(pytest.fail.Exception, match="Config disclosed WEBDAV_PASS"):
            smoke(ctx)
    finally:
        session.close()
    assert ctx[0].is_closed


@pytest.mark.parametrize("scenario", ["normal", "extra", "changed", "collision", "preexisting", "no_etag", "edited",
                                      "occupied", "unsupported", "expired", "retagged", "unlock_error"])
def test_webdav_probe_owns_only_one_file(live, monkeypatch, scenario):
    calls = []
    files = {"/records/2026-11-18/other.md": b"preserve"}
    probe = None

    def respond(req):
        nonlocal probe
        path = req.url.path
        calls.append((req.method, path))
        if req.method == "MKCOL":
            return httpx.Response(405)
        if req.method == "LOCK":
            assert req.headers["Depth"] == "0" and b"exclusive" in req.content
            assert req.url.port == 19081
            probe = path
            if scenario == "unsupported":
                return httpx.Response(405)
            files[path] = b"existing" if scenario == "occupied" else b""
            return httpx.Response(200 if scenario == "occupied" else 201,
                                  headers={"Lock-Token": "<opaquelocktoken:probe>"})
        if req.method == "UNLOCK":
            assert req.headers["Lock-Token"] == "<opaquelocktoken:probe>"
            return httpx.Response(409 if scenario == "unlock_error" else 204)
        if req.method == "PUT":
            assert req.headers["If"] == "(<opaquelocktoken:probe>)"
            assert req.headers["If-Match"] == '"empty"'
            assert path == probe
            if scenario == "collision":
                files[path] = b"already exists"
                return httpx.Response(412)
            files[path] = req.content
            return httpx.Response(201, headers={"ETag": '"first"'} if scenario != "no_etag" else {})
        if req.method == "GET" and path == probe:
            tag = '"first"' if files[probe] else '"empty"'
            if scenario == "retagged" and ("POST", "/api/v1/sync/pull-merge") in calls:
                tag = '"second"'
            headers = {} if scenario == "no_etag" and files[probe] else {"ETag": tag}
            return httpx.Response(200, content=files[probe], headers=headers)
        if path.endswith("remote-preview"):
            remote = [{"rel_path": probe.lstrip("/")}] if probe in files else []
            if (probe and scenario == "extra") or scenario == "preexisting":
                remote.append({"rel_path": "unrelated.md"})
            return httpx.Response(200, json={"data": dict(remote_only=remote, remote_newer=[],
                                                        local_only=[], conflicts_potential=[])})
        if path.endswith("pull-merge"):
            if scenario == "changed":
                files[probe] = b"changed by another writer"
            return httpx.Response(200, json={"data": {"pulled": 1}})
        if req.method == "GET" and path.startswith("/api/v1/records/"):
            rid = path.split("/")[-1]
            content = "edited" if scenario == "edited" else f"系统测试穿透验证关键字 SysProbeToken_{rid[:8]}"
            return httpx.Response(200, json={"data": {"id": rid, "content": content}})
        if req.method == "DELETE" and path.startswith("/records/"):
            if path.endswith("/"):
                pytest.fail("Attempted to delete a shared collection")
            assert req.headers["If"] == "(<opaquelocktoken:probe>)"
            if scenario == "expired":
                return httpx.Response(412)
            assert req.headers["If-Match"] == '"first"'
            del files[path]
            return httpx.Response(204)
        return httpx.Response(200, json={"data": {"total": 1, "is_consistent": True}})

    client = httpx.Client
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=transport, **kw))
    with client(base_url="http://mock", transport=transport) as backend:
        fn = live["test_system_webdav_bidirectional_pull_merge_and_search_live"]
        ctx = (backend, {}, {"WEBDAV_PORT": "19081", "WEBDAV_PASS": "test-only"})
        if scenario == "normal":
            fn(ctx)
            assert ("POST", "/api/v1/sync/pull-merge") in calls
            assert ("POST", "/api/v1/sync/trigger") in calls
            assert len([p for verb, p in calls if verb == "DELETE"]) == 3
            assert probe not in files
        else:
            reason = {"extra": "Unexpected workspace", "preexisting": "Unexpected workspace",
                      "changed": "Remote probe changed", "retagged": "Remote probe changed",
                      "expired": "cleanup not confirmed: 412", "occupied": "already exists",
                      "unsupported": "exclusive lock", "unlock_error": "unlock failed", "collision": "creation not confirmed: 412",
                      "no_etag": "No strong probe ETag", "edited": "Local probe changed"}
            with pytest.raises(AssertionError, match=reason[scenario]):
                fn(ctx)
            assert ("POST", "/api/v1/sync/trigger") not in calls
            if scenario in {"extra", "collision", "preexisting", "no_etag"}:
                assert not any(method == "POST" or path.startswith("/api/v1/records/") for method, path in calls)
            if scenario == "preexisting":
                assert calls == [("GET", "/api/v1/sync/remote-preview")]
            if scenario == "no_etag":
                assert probe in files
                assert not any(method == "DELETE" for method, _ in calls)
            if scenario == "extra":
                assert probe not in files
            if scenario in {"changed", "retagged", "occupied", "unsupported"}:
                assert not any(verb == "DELETE" for verb, _ in calls)
            if scenario in {"occupied", "unsupported"}:
                assert not any(verb in ("PUT", "POST") for verb, _ in calls)
            if scenario == "occupied":
                assert files[probe] == b"existing"
            if scenario == "expired":
                assert probe in files
            if scenario == "changed":
                assert files[probe] == b"changed by another writer"
            if scenario == "edited":
                assert not any(method == "DELETE" and path.startswith("/api/") for method, path in calls)
            if scenario == "collision":
                assert files[probe] == b"already exists"
                assert not any(method == "DELETE" for method, _ in calls)
        if scenario not in {"preexisting", "unsupported"}:
            assert calls.count(("UNLOCK", probe)) == 1
        assert files["/records/2026-11-18/other.md"] == b"preserve"
