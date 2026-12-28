from fastapi.testclient import TestClient


def test_health_endpoint_ok(client: TestClient):
    resp = client.get("/api/v1/system/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["status"] == "healthy"
    assert data["version"] == client.app.version
    assert data["sqlite"] == "ok"
    assert data["fts5"] == "ok"
    assert data["worklog_writable"] is True
    assert data["timezone"] == "Asia/Shanghai"


def test_version_matches_openapi_and_settings(client: TestClient, auth_headers):
    config = client.get("/api/v1/system/config", headers=auth_headers)
    assert config.status_code == 200
    assert config.json()["data"]["version"] == client.app.openapi()["info"]["version"] == client.app.version


def test_probe_does_not_recreate_workspace_children(isolated_env):
    from app.main import create_app

    root = isolated_env["worklog"]
    assert not any(root.iterdir())
    with TestClient(create_app()) as current:
        tasks = root / "tasks"
        assert tasks.is_dir()
        tasks.rmdir()
        initial = set(root.rglob("*"))
        assert current.get("/api/v1/system/health").status_code == 200
        assert set(root.rglob("*")) == initial
        assert not tasks.exists()
    with TestClient(create_app()) as restarted:
        assert tasks.is_dir()
        assert restarted.get("/api/v1/system/health").is_success
        assert not list(root.glob(".health.tmp.*"))
