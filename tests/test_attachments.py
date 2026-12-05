from pathlib import Path
from fastapi.testclient import TestClient


def test_attachment_upload_download_and_delete(client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]):
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 16
    up = client.post(
        "/api/v1/attachments/upload",
        headers=auth_headers,
        files={"file": ("shot.png", png_bytes, "image/png")},
    )
    assert up.status_code == 201
    att = up.json()["data"]
    att_id = att["id"]
    assert att["mime_type"] == "image/png"
    assert (isolated_env["worklog"] / att["file_path"]).is_file()

    # Unauthenticated download blocked
    no_auth = client.get(f"/api/v1/attachments/{att_id}")
    assert no_auth.status_code == 401

    # Authenticated download via header or query token works
    dl = client.get(f"/api/v1/attachments/{att_id}", headers=auth_headers)
    assert dl.status_code == 200
    assert dl.content == png_bytes

    token = auth_headers["Authorization"].split(" ", 1)[1]
    dl_q = client.get(f"/api/v1/attachments/{att_id}?token={token}")
    assert dl_q.status_code == 200

    # Delete removes file
    rm = client.delete(f"/api/v1/attachments/{att_id}", headers=auth_headers)
    assert rm.status_code == 200
    assert not (isolated_env["worklog"] / att["file_path"]).exists()


def test_attachment_security_rejections(client: TestClient, auth_headers: dict[str, str], monkeypatch):
    # Reject disallowed extension
    bad_ext = client.post(
        "/api/v1/attachments/upload",
        headers=auth_headers,
        files={"file": ("run.sh", b"#!/bin/sh\necho hi", "text/plain")},
    )
    assert bad_ext.status_code == 400
    assert bad_ext.json()["code"] == "E-4001"

    # Reject spoofed magic bytes
    spoof = client.post(
        "/api/v1/attachments/upload",
        headers=auth_headers,
        files={"file": ("evil.png", b"<html><script>alert(1)</script></html>", "image/png")},
    )
    assert spoof.status_code == 400
    assert spoof.json()["code"] == "E-4001"
