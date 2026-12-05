from pathlib import Path
from fastapi.testclient import TestClient


def test_task_lifecycle_today_and_overdue(client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]):
    # Create overdue task + today doing task
    t1 = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={
            "title": "修复认证超时",
            "description": "检查 JWT exp",
            "content": "详细执行步骤",
            "priority": "P0",
            "due_date": "2020-01-01",
            "status": "todo",
        },
    )
    assert t1.status_code == 201
    t1_id = t1.json()["data"]["id"]
    assert (isolated_env["worklog"] / f"tasks/{t1_id}.md").is_file()

    t2 = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "编写接口文档", "priority": "P1", "status": "doing"},
    )
    assert t2.status_code == 201
    t2_id = t2.json()["data"]["id"]

    # Overdue check
    ov = client.get("/api/v1/tasks/overdue", headers=auth_headers)
    assert ov.status_code == 200
    assert ov.json()["data"]["total"] == 1
    assert ov.json()["data"]["items"][0]["overdue_days"] > 0

    # Today check includes overdue todo + doing
    td = client.get("/api/v1/tasks/today", headers=auth_headers)
    assert td.status_code == 200
    assert len(td.json()["data"]["items"]) == 2

    # Transition t1 to done -> completed_at set; back to todo -> cleared
    s1 = client.patch(f"/api/v1/tasks/{t1_id}/status", headers=auth_headers, json={"status": "done"})
    assert s1.status_code == 200
    assert s1.json()["data"]["completed_at"]

    s2 = client.patch(f"/api/v1/tasks/{t1_id}/status", headers=auth_headers, json={"status": "todo"})
    assert s2.status_code == 200
    assert not s2.json()["data"]["completed_at"]

    # Soft delete
    d = client.delete(f"/api/v1/tasks/{t2_id}", headers=auth_headers)
    assert d.status_code == 200
    assert (isolated_env["worklog"] / "trash" / "tasks" / f"{t2_id}.md").is_file()
