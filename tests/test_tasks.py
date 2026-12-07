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


def test_task_history_scope_and_filters(client: TestClient, auth_headers: dict[str, str]):
    proj = client.post("/api/v1/projects", headers=auth_headers, json={"name": "历史任务测试项目"}).json()["data"]
    pid = proj["id"]

    # 1. Past-due DONE -> belongs to history, excluded from scope=active
    hist_t = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={
            "title": "已过期完成归档任务",
            "priority": "P0",
            "status": "done",
            "due_date": "2020-05-01",
            "project_id": pid,
        },
    ).json()["data"]

    # 2. Future/No-due DONE -> stays in scope=active, NOT in history
    active_done = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={
            "title": "今日无截止已完成任务",
            "priority": "P2",
            "status": "done",
            "due_date": None,
            "project_id": pid,
        },
    ).json()["data"]

    # 3. Past-due TODO -> stays in scope=active & /overdue, NOT in history
    overdue_todo = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={
            "title": "未完成逾期任务",
            "priority": "P1",
            "status": "todo",
            "due_date": "2020-06-01",
        },
    ).json()["data"]

    hist_res = client.get("/api/v1/tasks/history", headers=auth_headers).json()["data"]
    hist_ids = {t["id"] for t in hist_res["items"]}
    assert hist_t["id"] in hist_ids
    assert active_done["id"] not in hist_ids
    assert overdue_todo["id"] not in hist_ids

    active_res = client.get("/api/v1/tasks?scope=active", headers=auth_headers).json()["data"]
    active_ids = {t["id"] for t in active_res["items"]}
    assert hist_t["id"] not in active_ids
    assert active_done["id"] in active_ids
    assert overdue_todo["id"] in active_ids

    # Filters across /tasks/history, /tasks, and /tasks/overdue
    h_filt = client.get(f"/api/v1/tasks/history?project_id={pid}&priority=P0&q=归档", headers=auth_headers).json()["data"]
    assert [t["id"] for t in h_filt["items"]] == [hist_t["id"]]

    a_filt = client.get(
        "/api/v1/tasks?scope=active&due_after=2020-01-01&due_before=2020-12-31&priority=P1",
        headers=auth_headers,
    ).json()["data"]
    assert [t["id"] for t in a_filt["items"]] == [overdue_todo["id"]]

    ov_filt = client.get("/api/v1/tasks/overdue?priority=P1&q=逾期", headers=auth_headers).json()["data"]
    assert [t["id"] for t in ov_filt["items"]] == [overdue_todo["id"]]

    # Reopening history task restores it to active scope and removes it from history
    reopened = client.patch(f"/api/v1/tasks/{hist_t['id']}/status", headers=auth_headers, json={"status": "todo"})
    assert reopened.status_code == 200
    assert not any(t["id"] == hist_t["id"] for t in client.get("/api/v1/tasks/history", headers=auth_headers).json()["data"]["items"])
    assert any(t["id"] == hist_t["id"] for t in client.get("/api/v1/tasks?scope=active", headers=auth_headers).json()["data"]["items"])
