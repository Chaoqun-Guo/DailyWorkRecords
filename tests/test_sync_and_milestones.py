import json
from pathlib import Path
from fastapi.testclient import TestClient


def test_sync_state_file_integration_and_connection_test(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    state_file = isolated_env["data"] / "logs" / "sync-state.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps(
            {
                "last_sync_at": "2026-11-30T14:00:00+08:00",
                "status": "success",
                "files_synced": 42,
                "files_failed": 0,
                "duration_ms": 320,
                "error_message": "",
            }
        ),
        encoding="utf-8",
    )

    st = client.get("/api/v1/sync/status", headers=auth_headers)
    assert st.status_code == 200
    d = st.json()["data"]
    assert d["status"] == "success"
    assert d["files_synced"] == 42
    assert d["last_sync_at"] == "2026-11-30T14:00:00+08:00"

    tc = client.post("/api/v1/sync/test-connection", headers=auth_headers)
    assert tc.status_code == 200
    assert tc.json()["data"]["ok"] is False


def test_sync_status_handles_busybox_offset_same_second(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    from app.database import Database
    from app.repositories.sync_repo import SyncRepo
    from app.config import get_settings

    settings = get_settings()
    db = Database(settings.db_path)
    with db.transaction() as conn:
        SyncRepo.insert(
            conn,
            {
                "last_sync_at": "2026-11-30T14:50:00+08:00",
                "status": "running",
                "error_message": "pending",
                "files_synced": 0,
                "files_failed": 0,
                "duration_ms": 0,
                "created_at": "2026-11-30T14:50:00+08:00",
            },
        )

    state_file = isolated_env["data"] / "logs" / "sync-state.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps(
            {
                "last_sync_at": "2026-11-30T14:50:00+0800",
                "status": "success",
                "files_synced": 9,
                "files_failed": 0,
                "duration_ms": 120,
                "error_message": "",
            }
        ),
        encoding="utf-8",
    )

    st = client.get("/api/v1/sync/status", headers=auth_headers)
    assert st.status_code == 200
    d = st.json()["data"]
    assert d["status"] == "success"
    assert d["files_synced"] == 9


def test_milestone_description_survives_16_step_rebuild(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    proj = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "MilestoneDescProj", "slug": "ms-desc-proj"},
    ).json()["data"]
    client.post(
        f"/api/v1/projects/{proj['id']}/milestones",
        headers=auth_headers,
        json={
            "title": "Beta Release",
            "description": "完成全量回归与容器部署",
            "target_date": "2026-12-15",
        },
    )

    rb = client.post("/api/v1/backup/rebuild-index", headers=auth_headers)
    assert rb.status_code == 200
    assert rb.json()["data"]["milestones"] == 1

    proj_after = client.get(f"/api/v1/projects/{proj['id']}", headers=auth_headers).json()["data"]
    assert len(proj_after["milestones"]) == 1
    assert proj_after["milestones"][0]["description"] == "完成全量回归与容器部署"


def test_milestone_delete_removes_from_db_and_markdown(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    proj = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "MilestoneDelProj", "slug": "ms-del-proj"},
    ).json()["data"]
    m1 = client.post(
        f"/api/v1/projects/{proj['id']}/milestones",
        headers=auth_headers,
        json={"title": "Keep M1", "target_date": "2026-12-10"},
    ).json()["data"]
    m2 = client.post(
        f"/api/v1/projects/{proj['id']}/milestones",
        headers=auth_headers,
        json={"title": "Delete M2", "target_date": "2026-12-20"},
    ).json()["data"]

    d = client.delete(f"/api/v1/projects/{proj['id']}/milestones/{m2['id']}", headers=auth_headers)
    assert d.status_code == 200
    assert d.json()["data"]["deleted"] is True
    assert client.delete(
        f"/api/v1/projects/{proj['id']}/milestones/{m2['id']}", headers=auth_headers
    ).status_code == 404

    ms_md = (isolated_env["worklog"] / "projects" / "ms-del-proj" / "milestones.md").read_text(encoding="utf-8")
    assert "Keep M1" in ms_md
    assert "Delete M2" not in ms_md

    rb = client.post("/api/v1/backup/rebuild-index", headers=auth_headers)
    assert rb.status_code == 200
    assert rb.json()["data"]["milestones"] == 1
    proj_after = client.get(f"/api/v1/projects/{proj['id']}", headers=auth_headers).json()["data"]
    assert [m["id"] for m in proj_after["milestones"]] == [m1["id"]]
