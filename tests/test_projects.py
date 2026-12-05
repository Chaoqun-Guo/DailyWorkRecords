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
