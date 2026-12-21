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
    assert client.get("/api/v1/sync/overview").status_code == 401
    overview = client.get("/api/v1/sync/overview", headers=auth_headers)
    assert overview.status_code == 200
    assert overview.json()["data"] == {key: d[key] for key in (
        "sync_enabled", "status", "last_sync_at", "error_code",
        "error_message", "files_synced", "files_failed",
    )}
    assert not (state_file.parent / "sync.trigger").exists()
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


def test_milestone_from_sources_and_rebuild(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    proj = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "SourceMsProj", "slug": "source-ms-proj"},
    ).json()["data"]
    pid = proj["id"]

    task = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "关键发布任务", "project_id": pid, "due_date": "2026-12-22"},
    ).json()["data"]
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "关键评审记录", "content": "记录正文", "project_id": pid, "record_date": "2026-12-10"},
    ).json()["data"]
    prob = client.post(
        "/api/v1/problems",
        headers=auth_headers,
        json={"title": "核心性能瓶颈", "phenomenon": "P99 延迟偏高", "project_id": pid},
    ).json()["data"]

    m_task = client.post(
        f"/api/v1/projects/{pid}/milestones",
        headers=auth_headers,
        json={"source_type": "task", "source_id": task["id"]},
    )
    assert m_task.status_code == 201
    assert m_task.json()["data"]["title"] == "关键发布任务"
    assert m_task.json()["data"]["target_date"] == "2026-12-22"
    assert m_task.json()["data"]["source_type"] == "task"
    assert m_task.json()["data"]["source_id"] == task["id"]

    dup = client.post(
        f"/api/v1/projects/{pid}/milestones",
        headers=auth_headers,
        json={"source_type": "task", "source_id": task["id"]},
    )
    assert dup.status_code == 409

    m_rec = client.post(
        f"/api/v1/projects/{pid}/milestones",
        headers=auth_headers,
        json={"source_type": "record", "source_id": rec["id"]},
    )
    assert m_rec.status_code == 201
    assert m_rec.json()["data"]["source_type"] == "record"

    m_prob = client.post(
        f"/api/v1/projects/{pid}/milestones",
        headers=auth_headers,
        json={"source_type": "problem", "source_id": prob["id"]},
    )
    assert m_prob.status_code == 201
    assert m_prob.json()["data"]["source_type"] == "problem"

    m_tl = client.post(
        f"/api/v1/projects/{pid}/milestones",
        headers=auth_headers,
        json={"source_type": "timeline", "source_id": pid},
    )
    assert m_tl.status_code == 201
    assert m_tl.json()["data"]["source_type"] == "timeline"

    m_custom = client.post(
        f"/api/v1/projects/{pid}/milestones",
        headers=auth_headers,
        json={"title": "自定义上线节点", "target_date": "2026-12-30"},
    )
    assert m_custom.status_code == 201
    assert m_custom.json()["data"]["source_type"] == "custom"
    assert m_custom.json()["data"]["source_id"] is None

    tl = client.get(f"/api/v1/projects/{pid}/timeline", headers=auth_headers).json()["data"]["items"]
    marked_events = [ev for ev in tl if ev.get("is_milestone")]
    assert len(marked_events) == 4
    assert all(ev.get("milestone_id") for ev in marked_events)

    rb = client.post("/api/v1/backup/rebuild-index", headers=auth_headers)
    assert rb.status_code == 200
    assert rb.json()["data"]["milestones"] == 5

    proj_after = client.get(f"/api/v1/projects/{pid}", headers=auth_headers).json()["data"]
    src_pairs = {(m["source_type"], m["source_id"]) for m in proj_after["milestones"]}
    assert ("task", task["id"]) in src_pairs
    assert ("record", rec["id"]) in src_pairs
    assert ("problem", prob["id"]) in src_pairs
    assert ("timeline", pid) in src_pairs
    assert ("custom", None) in src_pairs


def test_project_manual_knowledge_link_and_unlink(client: TestClient, auth_headers: dict[str, str]):
    pid = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "KnowLinkProj", "slug": "know-link-proj"},
    ).json()["data"]["id"]
    art = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"type": "article", "title": "项目架构参考文档", "content": "架构细节"},
    ).json()["data"]

    lk1 = client.post(
        f"/api/v1/projects/{pid}/knowledge-links",
        headers=auth_headers,
        json={"article_id": art["id"]},
    )
    assert lk1.status_code == 200
    assert lk1.json()["data"]["already_linked"] is False
    assert lk1.json()["data"]["article"]["project_id"] == pid

    lk2 = client.post(
        f"/api/v1/projects/{pid}/knowledge-links",
        headers=auth_headers,
        json={"article_id": art["id"]},
    )
    assert lk2.status_code == 200
    assert lk2.json()["data"]["already_linked"] is True

    proj_know = client.get(
        f"/api/v1/knowledge/articles?project_id={pid}", headers=auth_headers
    ).json()["data"]["items"]
    assert [a["id"] for a in proj_know] == [art["id"]]

    ulk = client.delete(
        f"/api/v1/projects/{pid}/knowledge-links/{art['id']}", headers=auth_headers
    )
    assert ulk.status_code == 200
    assert ulk.json()["data"]["unlinked"] is True

    still_exists = client.get(
        f"/api/v1/knowledge/articles/{art['id']}", headers=auth_headers
    )
    assert still_exists.status_code == 200
    assert still_exists.json()["data"]["project_id"] is None
