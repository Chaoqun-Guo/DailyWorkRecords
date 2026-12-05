from pathlib import Path
from fastapi.testclient import TestClient


def test_integrity_check_detects_unindexed_and_missing(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "正常记录", "content": "正文"},
    ).json()["data"]

    ok = client.get("/api/v1/system/integrity-check", headers=auth_headers)
    assert ok.status_code == 200
    assert ok.json()["data"]["is_consistent"] is True

    # Create unindexed markdown file on disk
    unindexed = isolated_env["worklog"] / "records" / "2026-11-30" / "ghost.md"
    unindexed.parent.mkdir(parents=True, exist_ok=True)
    unindexed.write_text("---\nid: ghost\ntype: note\n---\n\nhi\n", encoding="utf-8")

    # Delete existing file on disk
    (isolated_env["worklog"] / rec["file_path"]).unlink()

    bad = client.get("/api/v1/system/integrity-check", headers=auth_headers)
    assert bad.status_code == 200
    d = bad.json()["data"]
    assert d["is_consistent"] is False
    assert len(d["missing_files_in_disk"]) == 1
    assert len(d["unindexed_files_in_disk"]) == 1


def test_sync_status_logs_and_conflict_resolution(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    st = client.get("/api/v1/sync/status", headers=auth_headers)
    assert st.status_code == 200
    assert st.json()["data"]["sync_enabled"] is False

    trig = client.post("/api/v1/sync/trigger", headers=auth_headers)
    assert trig.status_code == 200

    # Log masking check
    log_file = isolated_env["data"] / "logs" / "rclone.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.write_text("2026-11-30 INFO sync pass=supersecret123 ok\n", encoding="utf-8")
    logs = client.get("/api/v1/sync/logs", headers=auth_headers)
    assert logs.status_code == 200
    assert "supersecret123" not in "\n".join(logs.json()["data"]["lines"])

    # Conflict file detection and resolution
    orig = isolated_env["worklog"] / "records" / "2026-11-30" / "c1.md"
    orig.parent.mkdir(parents=True, exist_ok=True)
    orig.write_text("original", encoding="utf-8")
    conflict = isolated_env["worklog"] / "records" / "2026-11-30" / "c1.conflict-20261130120000.md"
    conflict.write_text("remote-conflict", encoding="utf-8")

    cf_list = client.get("/api/v1/sync/conflicts", headers=auth_headers)
    assert cf_list.status_code == 200
    assert len(cf_list.json()["data"]["items"]) == 1

    res = client.post(
        "/api/v1/sync/conflicts/resolve",
        headers=auth_headers,
        json={"conflict_path": "records/2026-11-30/c1.conflict-20261130120000.md", "keep": "conflict"},
    )
    assert res.status_code == 200
    assert orig.read_text(encoding="utf-8") == "remote-conflict"
    assert not conflict.exists()


def test_rebuild_index_ignores_conflict_backup_files(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "正常记录", "content": "正文"},
    ).json()["data"]
    src = isolated_env["worklog"] / rec["file_path"]
    conflict = src.with_name(f"{src.stem}.conflict-20261201070000.md")
    conflict.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")

    reb = client.post("/api/v1/backup/rebuild-index", headers=auth_headers)
    assert reb.status_code == 200

    chk = client.get("/api/v1/system/integrity-check", headers=auth_headers)
    assert chk.status_code == 200
    assert chk.json()["data"]["is_consistent"] is True


def test_integrity_check_accepts_manual_project_summaries(
    client: TestClient, auth_headers: dict[str, str]
):
    proj = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "SummaryIntegProj", "slug": "sum-integ"},
    ).json()["data"]
    sm = client.post(
        f"/api/v1/projects/{proj['id']}/summaries",
        headers=auth_headers,
        json={"title": "阶段手写总结", "content": "总结正文"},
    )
    assert sm.status_code == 201

    chk = client.get("/api/v1/system/integrity-check", headers=auth_headers)
    assert chk.status_code == 200
    assert chk.json()["data"]["is_consistent"] is True
