from pathlib import Path
from fastapi.testclient import TestClient


def test_project_milestones_timeline_and_archive(client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]):
    p = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={
            "name": "个人知识库平台",
            "slug": "personal-km",
            "description": "Markdown-first 工作记录系统",
            "content": "## 背景\n构建个人系统",
        },
    )
    assert p.status_code == 201
    pid = p.json()["data"]["id"]
    assert (isolated_env["worklog"] / "projects/personal-km/README.md").is_file()

    # Duplicate slug rejected
    dup = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "重复项目", "slug": "personal-km"},
    )
    assert dup.status_code == 409
    assert dup.json()["code"] == "E-2002"

    # Link record and task
    client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "项目启动", "content": "确定架构", "project_id": pid},
    )
    t = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "完成原型", "project_id": pid, "status": "done"},
    )
    assert t.status_code == 201

    # Milestone
    ms = client.post(
        f"/api/v1/projects/{pid}/milestones",
        headers=auth_headers,
        json={"title": "V1 上线", "target_date": "2026-12-31"},
    )
    assert ms.status_code == 201
    mid = ms.json()["data"]["id"]
    assert (isolated_env["worklog"] / "projects/personal-km/milestones.md").is_file()

    ms_upd = client.put(
        f"/api/v1/projects/{pid}/milestones/{mid}",
        headers=auth_headers,
        json={"status": "completed"},
    )
    assert ms_upd.status_code == 200
    assert ms_upd.json()["data"]["status"] == "completed"

    # Timeline & Summary
    tl = client.get(f"/api/v1/projects/{pid}/timeline", headers=auth_headers)
    assert tl.status_code == 200
    assert len(tl.json()["data"]["items"]) >= 3

    sm = client.post(
        f"/api/v1/projects/{pid}/summaries",
        headers=auth_headers,
        json={"title": "阶段一总结", "content": "顺利完成骨架搭建"},
    )
    assert sm.status_code == 201
    assert (isolated_env["worklog"] / sm.json()["data"]["file_path"]).is_file()

    # Archive
    ar = client.post(f"/api/v1/projects/{pid}/archive", headers=auth_headers)
    assert ar.status_code == 200
    assert ar.json()["data"]["status"] == "archived"
    assert ar.json()["data"]["archived_at"]


def test_milestone_manual_alignment(client, auth_headers, isolated_env, monkeypatch):
    from app.services.project_service import ProjectService

    projects = "/api/v1/projects"
    tasks = "/api/v1/tasks"
    pid = client.post(projects, headers=auth_headers, json={"name": "Sync", "slug": "align"}).json()["data"]["id"]
    project = f"{projects}/{pid}"
    path = project + "/milestones"
    file = isolated_env["worklog"] / "projects/align/milestones.md"
    assert client.get(path).status_code == 401
    client.headers.update(auth_headers)
    task = client.post(tasks, json={"title": "Alpha", "project_id": pid}).json()["data"]
    source = f"{tasks}/{task['id']}"
    ms = client.post(path, json={"source_type": "task", "source_id": task["id"]}).json()["data"]
    url = f"{path}/{ms['id']}/align-task"

    def read():
        current = client.get(path).json()["data"]["items"][0]
        assert current == client.get(project).json()["data"]["milestones"][0]
        return current

    def change(status):
        assert client.patch(source + "/status", json={"status": status}).status_code == 200

    def align(status, expected):
        return client.post(url, json={"task_status": status, "milestone_status": expected})

    before = file.read_bytes()
    assert read()["task_status"] == "todo" and read()["align_to"] is None
    change("done")
    assert read()["align_to"] == "completed" and read()["status"] == "pending"
    change("doing")
    assert align("done", "pending").status_code == 409
    assert file.read_bytes() == before
    change("done")
    snapshot = client.get(source).json()["data"]
    # Project-only service callers (including plugins) keep their existing read/write boundary.
    from app.schemas.project import MilestoneAlignment
    from app.exceptions import AppError
    import pytest

    service = ProjectService(client.app.state.db, client.app.state.settings)
    assert "task_status" not in service.get_project(pid)["milestones"][0]
    assert "align_to" not in service.list_milestones(pid)[0]
    with pytest.raises(AppError) as denied:
        service.update_milestone(pid, ms["id"], MilestoneAlignment(task_status="done", milestone_status="pending"))
    assert denied.value.status_code == 403
    assert file.read_bytes() == before
    with monkeypatch.context() as patch:
        def fail(*args):
            raise AppError("E-4007", "fixture", status_code=500)

        patch.setattr(ProjectService, "_write_milestones_file", fail)
        assert align("done", "pending").status_code == 500
    assert read()["status"] == "pending" and file.read_bytes() == before
    assert align("done", "missed").status_code == 409
    assert read()["status"] == "pending"
    assert align("done", "pending").status_code == 200
    assert read()["completed_at"] and read()["align_to"] is None
    assert "[x] Alpha" in file.read_text() and client.get(source).json()["data"] == snapshot
    completed = file.read_bytes()
    assert align("done", "pending").status_code == 409
    change("todo")
    assert read()["status"] == "completed" and read()["align_to"] == "pending"
    assert file.read_bytes() == completed
    assert align("todo", "completed").status_code == 200
    assert read()["completed_at"] is None and file.read_bytes() == before
    change("cancelled")
    assert read()["task_status"] == "cancelled" and read()["align_to"] is None
    assert align("cancelled", "pending").status_code == 409
    other = client.post(projects, json={"name": "Elsewhere"}).json()["data"]["id"]
    change("done")
    assert client.put(source, json={"project_id": other}).status_code == 200
    assert read()["task_status"] is None and align("done", "pending").status_code == 409
    assert client.put(source, json={"project_id": pid}).status_code == 200
    assert client.delete(source).is_success
    assert read()["task_status"] is None and align("done", "pending").status_code == 409
    assert file.read_bytes() == before
    custom = client.post(path, json={"title": "Manual"}).json()["data"]
    url = f"{path}/{custom['id']}/align-task"
    assert align("done", "pending").status_code == 409


def test_alignment_legacy_timeline_and_scope(client, auth_headers):
    projects = "/api/v1/projects"
    assert client.post(projects + "/x/milestones/y/align-task", json={}).status_code == 401
    client.headers.update(auth_headers)
    pid = client.post(projects, json={"name": "Legacy"}).json()["data"]["id"]
    task = client.post("/api/v1/tasks", json={"title": "External", "status": "done"}).json()["data"]
    path = f"{projects}/{pid}/milestones"
    ms = client.post(path, json={"source_type": "timeline", "source_id": task["id"]}).json()["data"]
    url = f"{path}/{ms['id']}/align-task"
    assert ms["status"] == "completed"
    assert client.patch(f"/api/v1/tasks/{task['id']}/status", json={"status": "doing"}).is_success
    item = client.get(path).json()["data"]["items"][0]
    assert item["task_status"] == "doing" and item["align_to"] == "pending"
    body = {"task_status": "doing", "milestone_status": "completed"}
    assert client.post(url, json={}).status_code == 422
    assert client.post(url.replace(pid, "absent"), json=body).status_code == 404
    assert client.post(url, json=body).json()["data"]["status"] == "pending"
    assert client.get(path).json()["data"]["items"][0]["align_to"] is None
