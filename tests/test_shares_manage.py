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
