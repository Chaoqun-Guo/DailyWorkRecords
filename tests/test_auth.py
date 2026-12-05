from fastapi.testclient import TestClient


def test_login_success_and_wrong_password(client: TestClient):
    bad = client.post("/api/v1/auth/login", json={"password": "wrong-password"})
    assert bad.status_code == 401
    assert bad.json()["code"] == "E-1003"

    good = client.post("/api/v1/auth/login", json={"password": "test-pass-123"})
    assert good.status_code == 200
    data = good.json()["data"]
    assert data["token_type"] == "bearer"
    assert isinstance(data["access_token"], str) and len(data["access_token"]) > 20


def test_protected_route_requires_auth_and_logout_invalidates(client: TestClient):
    unauth = client.get("/api/v1/system/config")
    assert unauth.status_code == 401
    assert unauth.json()["code"] == "E-1001"

    login = client.post("/api/v1/auth/login", json={"password": "test-pass-123"})
    token = login.json()["data"]["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    cfg = client.get("/api/v1/system/config", headers=headers)
    assert cfg.status_code == 200
    assert cfg.json()["data"]["tz"] == "Asia/Shanghai"

    logout = client.post("/api/v1/auth/logout", headers=headers)
    assert logout.status_code == 200

    # Old token must now fail
    after_logout = client.get("/api/v1/system/config", headers=headers)
    assert after_logout.status_code == 401
    assert after_logout.json()["code"] == "E-1002"


def test_change_password_flow(client: TestClient, auth_headers: dict[str, str]):
    bad_old = client.post(
        "/api/v1/auth/change-password",
        headers=auth_headers,
        json={"old_password": "wrong", "new_password": "new-password-456"},
    )
    assert bad_old.status_code == 400
    assert bad_old.json()["code"] == "E-1004"

    ok = client.post(
        "/api/v1/auth/change-password",
        headers=auth_headers,
        json={"old_password": "test-pass-123", "new_password": "new-password-456"},
    )
    assert ok.status_code == 200

    # Old token invalidated
    assert client.get("/api/v1/system/config", headers=auth_headers).status_code == 401

    # Old password fails, new password works
    assert client.post("/api/v1/auth/login", json={"password": "test-pass-123"}).status_code == 401
    new_login = client.post("/api/v1/auth/login", json={"password": "new-password-456"})
    assert new_login.status_code == 200
