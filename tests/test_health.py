from fastapi.testclient import TestClient


def test_health_endpoint_ok(client: TestClient):
    resp = client.get("/api/v1/system/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["status"] == "healthy"
    assert data["sqlite"] == "ok"
    assert data["fts5"] == "ok"
    assert data["worklog_writable"] is True
    assert data["timezone"] == "Asia/Shanghai"
