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

    # 2. No-due DONE -> belongs to both active and history (D11)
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
    assert active_done["id"] in hist_ids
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


def test_all_completed_history_order_and_pagination(client, auth_headers, monkeypatch):
    from app.services import task_service

    tasks = "/api/v1/tasks"
    assert client.get(tasks + "/history").status_code == 401
    client.headers.update(auth_headers)
    monkeypatch.setattr(task_service, "today_str", lambda tz: "2026-12-27")

    def create(title, due, priority, stamp, status="done"):
        monkeypatch.setattr(task_service, "now_iso", lambda tz: stamp)
        res = client.post(tasks, json=dict(title=title, due_date=due, priority=priority, status=status))
        assert res.status_code == 201
        return res.json()["data"]["id"]

    past = create("Past", "2026-12-26", "P0", "2026-12-27T09:30:00+08:00")
    early = create("Early", "2027-01-02", "P3", "2026-12-27T03:00:00+00:00")
    today = create("Today", "2026-12-27", "P1", "2026-12-27T10:00:00+08:00")
    no_due = create("None", None, "P2", "2026-12-27T10:00:00+08:00")
    create("Cancelled", None, "P1", "2026-12-27T12:00:00+08:00", "cancelled")
    removed = create("Deleted", None, "P1", "2026-12-27T12:00:00+08:00")
    assert client.delete(f"{tasks}/{removed}").status_code == 200

    def ids(response):
        assert response.status_code == 200
        return [t["id"] for t in response.json()["data"]["items"]]

    expected = [early, today, no_due, past]
    for route, params in [(tasks + "/history", {}), (tasks, {"scope": "history"})]:
        assert ids(client.get(route, params=params)) == expected
        pages = [client.get(route, params=dict(params, page=p, page_size=2)) for p in (1, 2)]
        assert [r.json()["data"]["total"] for r in pages] == [4, 4]
        assert ids(pages[0]) + ids(pages[1]) == expected
        assert ids(client.get(route, params=dict(params, sort="priority"))) == [past, today, no_due, early]
        assert ids(client.get(route, params=dict(params, due_after="2026-12-27"))) == [early, today]
    active = tasks + "?scope=active&status=done"
    assert set(ids(client.get(active))) == {early, today, no_due}
    assert client.patch(f"{tasks}/{early}/status", json={"status": "doing"}).status_code == 200
    assert ids(client.get(tasks + "/history")) == [today, no_due, past]
    assert client.patch(f"{tasks}/{early}/status", json={"status": "done"}).status_code == 200
    assert ids(client.get(tasks + "/history")) == expected


def test_history_legacy_missing_timestamp_and_equal_times(client, auth_headers, monkeypatch):
    from app.services import task_service

    client.headers.update(auth_headers)
    monkeypatch.setattr(task_service, "now_iso", lambda tz: "2026-12-26T15:00:00+08:00")
    tasks = "/api/v1/tasks"
    ids = [client.post(tasks, json={"title": title, "status": "done"}).json()["data"]["id"]
           for title in ("one", "two", "legacy")]
    # Simulate an older index without a completion time. Do not infer it from updated_at.
    with client.app.state.db.transaction() as conn:
        conn.execute("UPDATE tasks SET completed_at=NULL, updated_at=? WHERE id=?",
                     ("2026-12-27T09:00:00+08:00", ids[2]))
    items = [client.get(tasks + f"/history?page_size=1&page={p}").json()["data"]["items"][0]
             for p in (1, 2, 3)]
    assert [t["id"] for t in items] == sorted(ids[:2]) + [ids[2]]
    assert items[-1]["completed_at"] is None
