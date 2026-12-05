"""Tests for job-tracker plugin and custom drag-and-drop plugin ordering."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_plugin_custom_order_lifecycle(client: TestClient, auth_headers: dict[str, str]):
    """PUT/GET/DELETE /api/v1/plugins/order controls list_plugins & active manifests order."""
    # Default order is alphabetical
    initial = client.get("/api/v1/plugins", headers=auth_headers)
    assert initial.status_code == 200
    initial_ids = [p["id"] for p in initial.json()["data"]["items"]]
    assert len(initial_ids) >= 18
    assert "job-tracker" in initial_ids
    assert initial_ids == sorted(initial_ids)

    # Set custom priority order (put job-tracker first, web-clipper second, include unknown id cleanly ignored)
    desired_head = ["job-tracker", "web-clipper", "focus-timer", "nonexistent-plugin-xyz"]
    upd = client.put("/api/v1/plugins/order", headers=auth_headers, json={"order": desired_head})
    assert upd.status_code == 200, upd.text
    saved_order = upd.json()["data"]["order"]
    assert saved_order[:3] == ["job-tracker", "web-clipper", "focus-timer"]
    assert "nonexistent-plugin-xyz" not in saved_order
    assert len(saved_order) == len(initial_ids)

    # /plugins and /plugins/active reflect custom order
    listed = client.get("/api/v1/plugins", headers=auth_headers).json()["data"]["items"]
    assert [p["id"] for p in listed[:3]] == ["job-tracker", "web-clipper", "focus-timer"]
    assert [p["order_index"] for p in listed[:3]] == [0, 1, 2]

    active = client.get("/api/v1/plugins/active", headers=auth_headers).json()["data"]["items"]
    assert [p["id"] for p in active[:3]] == ["job-tracker", "web-clipper", "focus-timer"]

    # Disabling a plugin keeps custom order for the rest
    assert client.post("/api/v1/plugins/web-clipper/disable", headers=auth_headers).status_code == 200
    active_after_disable = client.get("/api/v1/plugins/active", headers=auth_headers).json()["data"]["items"]
    assert [p["id"] for p in active_after_disable[:2]] == ["job-tracker", "focus-timer"]
    assert client.post("/api/v1/plugins/web-clipper/enable", headers=auth_headers).status_code == 200

    # Reset restores alphabetical order
    rst = client.delete("/api/v1/plugins/order", headers=auth_headers)
    assert rst.status_code == 200
    assert rst.json()["data"]["order"] == sorted(initial_ids)

    listed_reset = client.get("/api/v1/plugins", headers=auth_headers).json()["data"]["items"]
    assert [p["id"] for p in listed_reset] == sorted(initial_ids)


def test_job_tracker_full_lifecycle_and_integrity(
    client: TestClient, auth_headers: dict[str, str], isolated_env
):
    """Test job-tracker CRUD, Kanban stage move, events->record/task sync, AI review, Markdown export, cleanup."""
    # 1. Disable guard
    assert client.post("/api/v1/plugins/job-tracker/disable", headers=auth_headers).status_code == 200
    assert client.get("/api/v1/plugins/job-tracker/applications", headers=auth_headers).status_code == 403
    assert client.post("/api/v1/plugins/job-tracker/enable", headers=auth_headers).status_code == 200

    # 2. Validation guards (bad URL scheme, bad date format)
    bad_url = client.post(
        "/api/v1/plugins/job-tracker/applications",
        headers=auth_headers,
        json={"company": "Acme", "role": "Dev", "job_url": "javascript:alert(1)"},
    )
    assert bad_url.status_code == 400
    assert bad_url.json()["code"] == "E-3001"

    bad_date = client.post(
        "/api/v1/plugins/job-tracker/applications",
        headers=auth_headers,
        json={"company": "Acme", "role": "Dev", "applied_date": "2026/12/01"},
    )
    assert bad_date.status_code == 400

    # 3. Create application with follow-up task
    created = client.post(
        "/api/v1/plugins/job-tracker/applications",
        headers=auth_headers,
        json={
            "company": "星辰AI",
            "role": "Agent系统工程师",
            "stage": "applied",
            "priority": "high",
            "channel": "内推",
            "city": "上海",
            "salary_range": "35k-50k",
            "job_url": "https://jobs.example.com/agent",
            "applied_date": "2026-12-01",
            "next_action": "完成线上编程笔试",
            "next_date": "2026-12-05",
            "notes": "重点考察分布式Agent与RAG检索优化",
            "create_task": True,
        },
    )
    assert created.status_code == 201, created.text
    app_data = created.json()["data"]["application"]
    job_id = app_data["job_id"]
    first_task_id = app_data["linked_task_id"]
    assert first_task_id
    assert (isolated_env["data"] / "plugins" / "job-tracker" / "applications.json").is_file()

    # Verify follow-up task persisted
    t_res = client.get(f"/api/v1/tasks/{first_task_id}", headers=auth_headers)
    assert t_res.status_code == 200
    assert "星辰AI" in t_res.json()["data"]["title"]

    # 4. Kanban drag transition stage
    moved = client.patch(
        f"/api/v1/plugins/job-tracker/applications/{job_id}/stage",
        headers=auth_headers,
        json={"stage": "interview_1", "note": "笔试AC，约到一面"},
    )
    assert moved.status_code == 200
    assert moved.json()["data"]["application"]["stage"] == "interview_1"
    assert moved.json()["data"]["stats"]["in_interview_count"] == 1

    # 5. Add interview event + auto save Work Record + create next round task
    ev_res = client.post(
        f"/api/v1/plugins/job-tracker/applications/{job_id}/events",
        headers=auth_headers,
        json={
            "stage": "interview_2",
            "round_name": "技术二面（系统架构）",
            "event_date": "2026-12-03",
            "result": "passed",
            "questions": "1. 如何设计多Agent任务编排重试与幂等?\n2. FTS5 中文检索调优。",
            "reflection": "回答较为清晰，需补充压测数字支撑。",
            "update_stage": True,
            "save_as_record": True,
            "create_next_task": True,
            "next_action": "准备HR面与薪资期望",
            "next_date": "2026-12-08",
        },
    )
    assert ev_res.status_code == 201, ev_res.text
    ev_data = ev_res.json()["data"]
    assert ev_data["application"]["stage"] == "interview_2"
    rec_id = ev_data["event"]["record_id"]
    second_task_id = ev_data["application"]["linked_task_id"]
    assert rec_id and second_task_id and second_task_id != first_task_id

    # Record searchable via core FTS5 search
    sr = client.get("/api/v1/search", params={"q": "星辰AI"}, headers=auth_headers)
    assert sr.status_code == 200 and sr.json()["data"]["total"] >= 1

    # 6. Offline AI review reads knowledge & produces checklist
    ka = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"title": "多Agent重试机制梳理", "type": "article", "content": "幂等键与死信队列设计"},
    ).json()["data"]
    rev = client.post(f"/api/v1/plugins/job-tracker/applications/{job_id}/ai-review", headers=auth_headers)
    assert rev.status_code == 200
    rdata = rev.json()["data"]
    assert len(rdata["focus_areas"]) >= 1 and len(rdata["checklist"]) >= 1 and len(rdata["suggested_questions"]) >= 1

    # 7. Filter & Markdown export
    listed = client.get("/api/v1/plugins/job-tracker/applications?stage=interview_2&q=星辰AI", headers=auth_headers)
    assert listed.status_code == 200 and listed.json()["data"]["total"] == 1

    exp = client.get("/api/v1/plugins/job-tracker/export-markdown", headers=auth_headers)
    assert exp.status_code == 200
    assert "星辰AI" in exp.text and "Agent系统工程师" in exp.text

    # 8. Delete event & application & cleanup core entities -> integrity-check clean
    ev_id = ev_data["event"]["event_id"]
    assert client.delete(f"/api/v1/plugins/job-tracker/applications/{job_id}/events/{ev_id}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/plugins/job-tracker/applications/{job_id}", headers=auth_headers).status_code == 200

    for tid in (first_task_id, second_task_id):
        client.delete(f"/api/v1/tasks/{tid}", headers=auth_headers)
        client.delete(f"/api/v1/trash/task/{tid}/permanent", headers=auth_headers)
    client.delete(f"/api/v1/records/{rec_id}", headers=auth_headers)
    client.delete(f"/api/v1/trash/record/{rec_id}/permanent", headers=auth_headers)
    client.delete(f"/api/v1/knowledge/articles/{ka['id']}", headers=auth_headers)
    client.delete(f"/api/v1/trash/knowledge/{ka['id']}/permanent", headers=auth_headers)

    integ = client.get("/api/v1/system/integrity-check", headers=auth_headers).json()["data"]
    assert integ["is_consistent"] is True


def test_dashboard_custom_modules_layout_lifecycle(
    client: TestClient, auth_headers: dict[str, str]
):
    """Test GET/PUT/DELETE /api/v1/dashboard/layout auth, validation, persistence, and reset."""
    assert client.get("/api/v1/dashboard/layout").status_code == 401

    initial = client.get("/api/v1/dashboard/layout", headers=auth_headers)
    assert initial.status_code == 200
    assert initial.json()["data"] == {"order": [], "hidden": []}

    saved = client.put(
        "/api/v1/dashboard/layout",
        headers=auth_headers,
        json={
            "order": [
                "plugin:job-tracker:job-tracker-summary",
                "core:kpi",
                "core:today_tasks",
                "core:kpi",  # duplicate skipped cleanly
            ],
            "hidden": ["core:heatmap", "core:heatmap"],
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"] == {
        "order": [
            "plugin:job-tracker:job-tracker-summary",
            "core:kpi",
            "core:today_tasks",
        ],
        "hidden": ["core:heatmap"],
    }

    fetched = client.get("/api/v1/dashboard/layout", headers=auth_headers).json()["data"]
    assert fetched["order"][0] == "plugin:job-tracker:job-tracker-summary"
    assert fetched["hidden"] == ["core:heatmap"]

    reset = client.delete("/api/v1/dashboard/layout", headers=auth_headers)
    assert reset.status_code == 200
    assert reset.json()["data"] == {"order": [], "hidden": []}
    assert client.get("/api/v1/dashboard/layout", headers=auth_headers).json()["data"] == {
        "order": [],
        "hidden": [],
    }
