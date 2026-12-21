"""Tests for read-only share link filtering and batch revoke/delete APIs."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_share_filters_and_batch_operations(client: TestClient, auth_headers: dict[str, str]):
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "ShareTargetRec", "content": "公开分享测试", "record_date": "2026-12-06"},
    ).json()["data"]
    art = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"type": "memory", "title": "ShareTargetKnow", "content": "加密知识测试"},
    ).json()["data"]

    s_pub = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "record", "entity_id": rec["id"]},
    ).json()["data"]
    s_pw = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "knowledge", "entity_id": art["id"], "password": "secret-share-pw"},
    ).json()["data"]
    s_rev = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "record", "entity_id": rec["id"]},
    ).json()["data"]
    client.delete(f"/api/v1/shares/{s_rev['id']}", headers=auth_headers)

    # Filter by entity_type
    know_only = client.get("/api/v1/shares?entity_type=knowledge", headers=auth_headers).json()["data"]["items"]
    assert [s["id"] for s in know_only] == [s_pw["id"]]

    # Filter by status
    active_ids = {
        s["id"] for s in client.get("/api/v1/shares?status=active", headers=auth_headers).json()["data"]["items"]
    }
    assert active_ids == {s_pub["id"], s_pw["id"]}

    revoked_ids = {
        s["id"] for s in client.get("/api/v1/shares?status=revoked", headers=auth_headers).json()["data"]["items"]
    }
    assert revoked_ids == {s_rev["id"]}

    # Filter by has_password
    pw_only = client.get("/api/v1/shares?has_password=true", headers=auth_headers).json()["data"]["items"]
    assert [s["id"] for s in pw_only] == [s_pw["id"]]

    # Filter by keyword q (title or share_code)
    q_title = client.get("/api/v1/shares?q=ShareTargetKnow", headers=auth_headers).json()["data"]["items"]
    assert [s["id"] for s in q_title] == [s_pw["id"]]
    q_code = client.get(f"/api/v1/shares?q={s_pub['share_code']}", headers=auth_headers).json()["data"]["items"]
    assert [s["id"] for s in q_code] == [s_pub["id"]]

    # Batch empty check
    assert client.post(
        "/api/v1/shares/batch",
        headers=auth_headers,
        json={"ids": [], "action": "revoke"},
    ).status_code == 422

    # Batch revoke active shares
    b_rev = client.post(
        "/api/v1/shares/batch",
        headers=auth_headers,
        json={"ids": [s_pub["id"], s_pw["id"]], "action": "revoke"},
    )
    assert b_rev.status_code == 200
    assert b_rev.json()["data"]["affected"] == 2
    assert client.get("/api/v1/shares?status=active", headers=auth_headers).json()["data"]["total"] == 0
    assert client.get(f"/api/v1/public/shares/{s_pub['share_code']}").status_code == 404

    # Batch permanent delete all 3 shares
    b_del = client.post(
        "/api/v1/shares/batch",
        headers=auth_headers,
        json={"ids": [s_pub["id"], s_pw["id"], s_rev["id"]], "action": "delete"},
    )
    assert b_del.status_code == 200
    assert b_del.json()["data"]["affected"] == 3
    assert client.get("/api/v1/shares", headers=auth_headers).json()["data"]["total"] == 0


def test_share_verification_window_and_token_scope_boundaries(client, auth_headers, monkeypatch):
    from app.routers import shares
    from app.exceptions import AppError
    import pytest

    clock = [42]
    monkeypatch.setattr(shares, "monotonic", lambda: clock[0])
    window = client.app.state.share_verifications
    for _ in range(5):
        window.reserve(("fixture", "visitor"))
    with pytest.raises(AppError) as denied:
        window.reserve(("fixture", "visitor"))
    assert denied.value.status_code == 429
    window.reserve(("other", "visitor"))
    clock[0] += 60
    window.reserve(("fixture", "visitor"))
    window.clear(("fixture", "visitor"))
    for scope in ("tasks:write", "search:read"):
        resp = client.post("/api/v1/tokens", headers=auth_headers, json={"name": "fixture", "scopes": [scope]})
        assert resp.status_code == 400


def test_share_password_api_compatibility(client, auth_headers):
    client.headers.update(auth_headers)
    record = client.post("/api/v1/records", json={"title": "protected"}).json()["data"]
    target = {"entity_type": "record", "entity_id": record["id"]}
    assert client.get("/api/v1/shares").json()["data"]["total"] == 0
    legacy = client.post("/api/v1/shares", json={**target, "password": "sample"}).json()["data"]
    with client.app.state.db.read_conn() as conn:
        old_hash = conn.execute("SELECT password_hash FROM share_links WHERE id=?", (legacy["id"],)).fetchone()[0]
    for blank in ("   ", "\t\n", "\u3000\xa0", "\ufeff"):
        assert client.post("/api/v1/shares", json={**target, "password": blank}).status_code == 422
    assert client.get("/api/v1/shares").json()["data"]["total"] == 1
    created = client.post("/api/v1/shares", json={**target, "password": " sample "}).json()["data"]
    verify = "/api/v1/public/shares/" + created["share_code"] + "/verify"
    assert created["has_password"] is True
    assert client.post(verify, json={"password": "wrong"}).status_code == 401
    assert client.post(verify, json={"password": "sample"}).status_code == 401
    assert client.post(verify, json={"password": " sample "}).status_code == 200
    old = "/api/v1/public/shares/" + legacy["share_code"] + "/verify"
    assert client.post(old, json={"password": "sample"}).status_code == 200
    with client.app.state.db.read_conn() as conn:
        assert conn.execute("SELECT password_hash FROM share_links WHERE id=?", (legacy["id"],)).fetchone()[0] == old_hash
