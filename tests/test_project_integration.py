"""Project lifecycle and plugin integration, disposable workspace only."""
import pytest

pytestmark = pytest.mark.integration


@pytest.fixture
def api(client, auth_headers):
    client.headers.update(auth_headers)

    def call(path, method="GET", **fields):
        response = client.request(method, "/api/v1/" + path, **({"json": fields} if fields else {}))
        assert response.is_success, (path, response.status_code, response.text[:180])
        return response.json()["data"]
    return call


def test_recycle_and_rehearse(api, client):
    pid = api("projects", "POST", name="Recovery")["id"]
    for path in ("tasks", "records", "knowledge/articles", "problems"):
        api(path, "POST", title="Ref", project_id=pid, **({"content": "Body"} if path in ("knowledge/articles", "records") else {}))
    api("projects/" + pid, "DELETE")
    for path in ("tasks", "records"):
        assert client.get(f"/api/v1/projects/{pid}/{path}").status_code == 404
    assert api("system/integrity-check?strict=true")["is_consistent"]
    archive = api("backup/system-archives", "POST")
    assert api("backup/system-archives/" + archive["filename"] + "/rehearse", "POST")["verified"]
    api(f"trash/project/{pid}/restore", "POST")
    assert api(f"projects/{pid}/tasks")["total"] == 1


def test_retro_replay(api, client):
    import uuid
    pid = api("projects", "POST", name="Retro")["id"]
    path = "plugins/project-retro-aggregator/save"
    for target in ("record", "knowledge"):
        payload = dict(project_id=pid, title="Draft", content="Body", target=target, request_id=str(uuid.uuid4()))
        entry = api(path, "POST", **payload)
        assert api(path, "POST", **payload)["entity_id"] == entry["entity_id"]
        assert client.post("/api/v1/" + path, json={**payload, "content": "different"}).status_code == 409
    assert api(f"projects/{pid}/records")["total"] == 1
    assert api("plugins/project-retro-aggregator/history")["total"] == 2


def test_project_links_and_dates(api, client):
    a, b = [api("projects", "POST", name=n)["id"] for n in ("Alpha", "Beta")]
    article = api("knowledge/articles", "POST", title="Shared", content="Shared", project_id=a)
    key = article["id"]
    links = f"projects/{b}/knowledge-links"
    api(links, "POST", article_id=key)
    assert api("knowledge/articles/" + key)["project_id"] == a
    for pid in (a, b):
        assert api("knowledge/articles?project_id=" + pid)["total"] == 1
    api("backup/rebuild-index", "POST")
    assert api(links, "POST", article_id=key)["already_linked"]
    for mode in ("fts", "semantic", "hybrid"):
        results = api(f"search?project_id={b}&types=knowledge&q=Shared&mode={mode}")
        assert [r["id"] for r in results["items"]] == [key]
    assert key in {n["entity_id"] for n in api("knowledge/graph?project_id=" + b)["nodes"]}
    api(links + "/" + key, "DELETE")
    assert api("knowledge/articles/" + key)["project_id"] == a
    assert api("knowledge/articles?project_id=" + b)["total"] == 0
    task = api("tasks", "POST", title="Task", project_id=a)
    path = f"projects/{a}/milestones"
    ms = api(path, "POST", source_type="task", source_id=task["id"], target_date="2027-01-01")
    for pid, status in ((a, 409), (b, 400)):
        res = client.post(f"/api/v1/projects/{pid}/milestones", json={"source_type":"timeline", "source_id":task["id"]})
        assert res.status_code == status
    url = path + "/" + ms["id"]
    assert api(url, "PUT", target_date=None)["target_date"] is None
    assert client.put("/api/v1/" + url, json={"target_date":"2027-02-31"}).status_code == 422


def test_pipeline_project(api):
    pid = api("projects", "POST", name="Pipeline")["id"]
    api("plugins/workflow-pipelines/pipelines", "POST", name="Test", trigger_topic="record.created",
        keyword_filter="AutoProbe", action_type="create_task", enabled=True)
    api("records", "POST", project_id=pid, title="AutoProbe", content="direct")
    api("plugins/project-retro-aggregator/save", "POST", target="record", project_id=pid, title="AutoProbe", content="via plugin")
    assert api(f"projects/{pid}/tasks")["total"] == 2


def test_project_plan(api, client):
    project = api("projects", "POST", name="Flow", template="delivery")
    path = "projects/" + project["id"]
    assert project["total_tasks"] == 3 and len(project["milestones"]) == 1
    assert sum(e["topic"] == "task.created" for e in client.app.state.plugin_manager.list_recent_events()) == 3
    a, b, c = [task["id"] for task in api(path + "/tasks")["items"]]
    plan = dict(start="2027-01-01", end="2027-02-01", goal="Finish", predecessors={a: b, b: c})
    assert api(path, "PUT", plan=plan, name="Updated")["plan"] == plan
    url = "/api/v1/" + path
    assert client.put(url, json={"expected_plan": project["plan"], "plan": {}}).status_code == 409
    for invalid in ({"predecessors": {a: b, b: c, c: a}}, {"predecessors": {a: "missing"}},
                    {"end": "2026-01-01"}, {"end": "2027-02-29"}):
        assert client.put(url, json={"plan": {**plan, **invalid}}).status_code == 422
    for state in ("done", "todo"):
        api(f"tasks/{a}/status", "PATCH", status=state)
    assert api(path, "PUT", status="paused")["plan"] == plan
    events = api(path + "/timeline")["items"]
    assert {(e["kind"], e["after"]) for e in events if e["event_type"] == "transition"} == {
        ("project", "paused"), ("task", "done"), ("task", "todo")}


def test_retro_history_fault(api, client, monkeypatch):
    from app.services import file_batch
    original = file_batch.persist

    def fail(path, data):
        if path.name == "retros.json":
            raise OSError("injected history fault")
        return original(path, data)

    pid = api("projects", "POST", name="Atomic")["id"]
    route = "plugins/project-retro-aggregator/save"
    data = dict(project_id=pid, title="Failure", content="Body", target="record", request_id="eed78125-081a-4de7-81dd-b9b2de433ee6")
    with monkeypatch.context() as patch:
        patch.setattr(file_batch, "persist", fail)
        patch.setattr(client._transport, "raise_server_exceptions", False)
        assert client.post("/api/v1/" + route, json=data).status_code == 500
    assert api(f"projects/{pid}/records")["total"] == 0
    assert api("system/integrity-check?strict=true")["is_consistent"]
    api(route, "POST", **data)
    assert api(f"projects/{pid}/records")["total"] == 1


def test_sdk_events(api, client):
    from app.schemas.task import TaskCreate
    manager = client.app.state.plugin_manager
    ctx = manager._contexts["meeting-action-extractor"]
    ctx.subscribe_event("task.created", lambda *_: ctx.tasks.create_task(TaskCreate(title="child")))
    item = ctx.tasks.create_task(TaskCreate(title="parent"))
    ctx.tasks.change_status(task_id=item["id"], status="done")
    ctx.tasks.change_status(item["id"], "done")
    events = [e["topic"] for e in manager.list_recent_events()]
    assert events.count("task.created") == events.count("task.completed") == 1
    assert api("tasks")["total"] == 2


def test_project_follow_up(api, client):
    from datetime import date, timedelta
    from app.utils.time_utils import today_str

    today = date.fromisoformat(today_str(client.app.state.settings.tz))
    def day(delta):
        return (today + timedelta(days=delta)).isoformat()

    a, b = [api("projects", "POST", name=n)["id"] for n in ("One", "Two")]
    for status, delta in (("done", -1), ("cancelled", -2), ("doing", -1), ("todo", 0), ("todo", 7)):
        api("tasks", "POST", project_id=a, title=status, due_date=day(delta), status=status)
    removed = api("tasks", "POST", project_id=a, title="removed", due_date=day(-3))
    api("tasks/" + removed["id"], "DELETE")
    api("problems", "POST", project_id=a, title="One issue")
    for status, delta in (("missed", 1), ("pending", 6), ("completed", -5)):
        api(f"projects/{a}/milestones", "POST", title=status, target_date=day(delta), status=status)
    def rows():
        return {p["id"]: p for p in api("projects?include_follow_up=true")["items"]}
    assert all("follow_up" not in p for p in api("projects")["items"])
    assert rows()[a]["follow_up"] == dict(tasks=3, milestones=2, issues=1, overdue=2, upcoming=2)
    assert sum(rows()[b]["follow_up"].values()) == 0
    api("projects/" + a, "DELETE")
    assert a not in rows()
    api(f"trash/project/{a}/restore", "POST")
    assert rows()[a]["follow_up"]["overdue"] == 2


def test_recycled_project_report_boundary(api, client):
    project = api("projects", "POST", name="RoundTwoProbe")
    pid = project["id"]
    api("records", "POST", project_id=pid, title="audit log", content="body")
    api("problems", "POST", project_id=pid, title="audit issue")
    api("tasks", "POST", project_id=pid, title="audit task")
    report = api(f"reports/project/{pid}/generate", "POST")
    assert all(title in report["content"] for title in ("audit log", "audit issue", "audit task"))
    rid = report["id"]
    share = api("shares", "POST", entity_type="report", entity_id=rid)
    public = "/api/v1/public/shares/" + share["share_code"]
    base = "/api/v1/reports/" + rid
    assert client.get(public).is_success
    api("projects/" + pid, "DELETE")
    assert client.get(public).status_code == 404
    assert not api("shares?status=active")["items"]
    assert api("shares")["items"][0]["suspended"]
    assert api("shares/inactive", "DELETE")["removed"] == 0
    for suffix in ("", "/export", "/versions", "/sources"):
        assert client.get(base + suffix).status_code == 404
    assert client.put(base, json={"content":"do not write here"}).status_code == 404
    assert client.delete(base).status_code == 404
    assert api("reports?project_id=" + pid)["total"] == 0
    for mode in ("fts", "semantic", "hybrid"):
        assert api("search?q=RoundTwoProbe&types=report&mode=" + mode)["total"] == 0
    assert api("system/integrity-check?strict=true")["is_consistent"]
    api(f"trash/project/{pid}/restore", "POST")
    assert client.get(public).is_success and api("reports/" + rid)["content"] == report["content"]
    assert api("search?q=RoundTwoProbe&types=report")["total"] == 1
    api("projects/" + pid, "DELETE")
    api("shares/" + share["id"], "DELETE")
    api(f"trash/project/{pid}/restore", "POST")
    assert client.get(public).status_code == 404
    assert api("reports/" + rid)["id"] == rid


def test_stale_knowledge_unlink(api, client):
    a, b = [api("projects", "POST", name=n)["id"] for n in ("Owner", "Reference")]
    article = api("knowledge/articles", "POST", project_id=a, title="Shared", content="article")
    path = "knowledge/articles/" + article["id"]
    links = f"projects/{b}/knowledge-links"
    api(links, "POST", article_id=article["id"])
    api(path, "PUT", project_id=b)
    url = "/api/v1/" + links + "/" + article["id"]
    assert client.delete(url + "?expected_role=reference").status_code == 409
    assert api(path)["project_id"] == b
    assert client.delete(url + "?expected_role=owner").is_success
    assert api(path)["project_id"] is None


def test_calendar_record_dates(api, client):
    pid = api("projects", "POST", name="Calendar")["id"]
    item = dict(title="backfill", project_id=pid, record_date="2027-02-29")
    assert client.post("/api/v1/records", json=item).status_code == 422
    item["record_date"] = "2028-02-29"
    record = api("records", "POST", **item)
    url = "/api/v1/records/" + record["id"]
    assert client.put(url, json={"record_date": "2027-02-29"}).status_code == 422
    assert client.get(url).json()["data"]["record_date"] == "2028-02-29"


def test_stale_project_edit(api, client):
    p = api("projects", "POST", name="Editor")
    path = "projects/" + p["id"]
    api(path, "PUT", content="Latest")
    assert client.put("/api/v1/" + path, json={"expected_content":p["content"], "content":"Old"}).status_code == 409
    assert api(path)["content"] == "Latest"
    api(path, "PUT", name="Renamed", description="New")
    for field in ("name", "description"):
        stale = {"expected_" + field: p[field], field: "Older"}
        assert client.put("/api/v1/" + path, json=stale).status_code == 409
    assert api(path)["name"] == "Renamed" and api(path)["description"] == "New"


def test_project_report_delayed_commit(api, client, monkeypatch):
    """A project can move between rendering and taking the file writer lock."""
    from app.services.report_service import ReportService
    from app.services.project_service import ProjectService

    p = api("projects", "POST", name="Delayed")
    original = ReportService._save_report

    def after_recycle(service, *args, **kwargs):
        ProjectService(service.db, service.settings).soft_delete(p["id"])
        return original(service, *args, **kwargs)

    monkeypatch.setattr(ReportService, "_save_report", after_recycle)
    result = client.post("/api/v1/reports/project/" + p["id"] + "/generate")
    assert result.status_code == 409
    api("trash/project/" + p["id"] + "/restore", "POST")
    assert api("system/integrity-check?strict=true")["is_consistent"]
    assert api("reports?project_id=" + p["id"])["total"] == 0


def test_cross_project_consent_and_history(api, client):
    a, b = [api("projects", "POST", name=n)["id"] for n in ("One", "Two")]
    t = api("tasks", "POST", title="Task", project_id=a)["id"]
    p = api("problems", "POST", title="Problem", project_id=a)["id"]
    payload = dict(title="record", content="test", project_id=b, task_id=t, problem_id=p)

    def conflict(path, method="POST", **kw):
        response = client.request(method, "/api/v1/" + path, json=kw)
        assert response.status_code == 409 and response.json()["code"] == "E-CROSS-PROJECT"

    conflict("records", **payload)
    assert client.post("/api/v1/records", json={**payload, "confirm_cross_project": "true"}).status_code == 422
    assert api("records")["total"] == 0
    r = api("records", "POST", **payload, confirm_cross_project=True)["id"]
    check = api("system/integrity-check?strict=true")
    assert check["is_consistent"]
    assert {(row["record_id"], row["target_id"]) for row in check["cross_project_links"]} == {(r, t), (r, p)}
    path = "records/" + r
    assert api(path, "PUT", content="edit")["task_id"] == t
    api(path, "PUT", project_id=a)
    conflict(path, "PUT", project_id=b)
    for url in ("tasks/" + t, "problems/" + p):
        conflict(url, "PUT", project_id=b)
        assert api(url)["project_id"] == a
        api(url, "PUT", project_id=b, confirm_cross_project=True)
        api(url, "PUT", project_id=a)
    first = api("records", "POST", title="other", project_id=a)["id"]
    change = dict(action="assign_project", ids=[first, r], payload={"project_id": b})
    conflict("records/batch", **change)
    assert api("records/" + first)["project_id"] == a
    assert api(path)["project_id"] == a
    api("records/batch", "POST", **change, confirm_cross_project=True)
    assert api(path)["project_id"] == b
    assert client.put("/api/v1/" + path, json={"task_id": "gone", "confirm_cross_project": True}).status_code == 422
    assert api("system/integrity-check?strict=true")["is_consistent"]


def test_retro_membership(api, client):
    from app.exceptions import AppError
    from app.plugins.sdk import PluginContext
    from pathlib import Path

    for permission in ("knowledge:read", "projects:read"):
        ctx = PluginContext("mock", Path("plugins/mock"), {"permissions": [permission]}, client.app.state.plugin_manager)
        with pytest.raises(AppError):
            ctx.project_knowledge()
    a, b = [api("projects", "POST", name=n)["id"] for n in ("Owner", "Ref")]
    key = api("knowledge/articles", "POST", title="RefMarker", content="sample", project_id=a)["id"]
    endpoint = f"projects/{b}/knowledge-links"
    base = "plugins/project-retro-aggregator/"
    for _ in range(2):
        api(endpoint, "POST", article_id=key)
    def counts():
        return {row["id"]: row["counts"]["knowledge"] for row in api(base + "projects")["items"]}
    assert counts() == {a: 1, b: 1}
    assert [i["id"] for i in api(base + "preview/" + b)["knowledge"]] == [key]
    assert "RefMarker" in api(base + "generate", "POST", project_id=b, use_ai=False)["markdown"]
    api(endpoint + "/" + key + "?expected_role=reference", "DELETE")
    assert counts() == {a: 1, b: 0}
    assert not api(base + "preview/" + b)["knowledge"]
    assert api("knowledge/articles/" + key)["project_id"] == a


def test_progress_and_stage_report(api, client):
    from datetime import date, timedelta

    pid, other = [api("projects", "POST", name=n)["id"] for n in ("Progress", "Outside")]
    path = "projects/" + pid
    today = date.fromisoformat(api(path)["today"])
    def day(n):
        return (today + timedelta(days=n)).isoformat()
    def task(title, days):
        return api("tasks", "POST", title=title, due_date=day(days), project_id=pid)["id"]

    root = task("Measure", 6)
    child = task("Calibrate", 3)
    late = task("Urgent", -1)
    api(path, "PUT", plan=dict(goal="Deliver", end=day(4), predecessors={child: root}))
    api(path + "/milestones", "POST", source_type="task", source_id=root, title="Checkpoint", target_date=day(-1))
    issue = api("problems", "POST", project_id=pid, title="Drift")["id"]
    api("records", "POST", project_id=pid, task_id=root, problem_id=issue, record_date=day(-6), title="Start")
    api("records", "POST", project_id=pid, task_id=root, record_date=day(-7), title="Earlier")
    api("records", "POST", project_id=other, task_id=root, title="OffProject", confirm_cross_project=True)
    for n in range(21):
        api("records", "POST", project_id=pid, record_date=day(-8), title="Journal-" + str(n))
    api("problems/" + issue, "PUT", status="investigating", root_cause="NotInReport")
    data = api(path + "/progress")
    assert data["problems"][0]["changes"][0]["after"] == "investigating"
    assert data["recent_records"] == 1 and data["record_count"] == 23
    assert data["ready"] == [late, root] and data["waiting"] == [child]
    assert {a["reason"] for a in data["alerts"]} >= {
        "任务已逾期", "未来六天到期", "里程碑延期", "超过项目目标日", "截止日早于前置任务", "未解决问题"}
    origin = next(t for t in data["tasks"] if t["id"] == root)
    assert origin["blocks"] == [child] and [r["title"] for r in origin["records"]] == ["Start", "Earlier"]
    assert "OffProject" not in str(data)
    report = api(f"reports/project/{pid}/generate", "POST")
    body = report["content"]
    assert "open → investigating" in body and "NotInReport" not in body
    assert "OffProject" not in body and all(a["reason"] in body for a in data["alerts"])
    assert all(s in body for s in ["Deliver", "Journal-20", "Journal-0", "Earlier", "Start", "Drift"])
    assert body.count("Journal-") == 21 and "Calibrate" not in body.split("## 下一阶段建议")[-1]
    assert api("reports/" + report["id"])["content"] == body
    assert api("reports/" + report["id"] + "/sources")["total"] == 28
    api(f"tasks/{root}/status", "PATCH", status="done")
    assert child in api(path + "/progress")["ready"]
    api(f"tasks/{root}/status", "PATCH", status="todo")
    api("tasks/" + root, "PUT", project_id=other, confirm_cross_project=True)
    moved = api(path + "/progress")
    assert "Measure" not in str(moved) and child in moved["waiting"]
    assert root not in str(moved) and "Checkpoint" in str(moved)
    assert any("失效" in a["reason"] for a in moved["alerts"])
    api(path, "DELETE")
    assert client.get("/api/v1/" + path + "/progress").status_code == 404


def test_project_event_scope_and_pipeline(api, client):
    pid, other = [api("projects", "POST", name=n)["id"] for n in ("Scope", "Away")]
    api("plugins/workflow-pipelines/pipelines", "POST", name="Flow", trigger_topic="record.created",
        keyword_filter="EventProbe", action_type="create_task", enabled=True)
    rec = api("records", "POST", project_id=pid, title="EventProbe", content="SecretBody")
    events = lambda: api(f"projects/{pid}/progress")["events"]
    row, = events()
    assert row["origin"]["id"] == rec["id"] and "SecretBody" not in str(row)
    target, = row["targets"]
    assert api("tasks/" + target["id"])["project_id"] == pid
    assert "_scope" not in client.app.state.plugin_manager.list_recent_events()[0]
    assert api(f"projects/{other}/progress")["events"] == []
    api("tasks/" + target["id"], "PUT", project_id=other)
    assert not events()[0]["targets"]
    api("records/" + rec["id"], "DELETE")
    assert events() == []


def test_retro_outputs_follow_live_ownership(api, client):
    a, b = [api("projects", "POST", name=n)["id"] for n in ("Here", "There")]
    base = "plugins/project-retro-aggregator/"
    url = base + "projects/" + a + "/outputs"
    for target in ("record", "knowledge"):
        api(base + "save", "POST", project_id=a, target=target, title="Retro", content="Private")
    result = api(url)
    assert result["total"] == 2 and "Private" not in str(result)
    ids = {item["kind"]: item["id"] for item in result["items"]}
    api("records/" + ids["record"], "PUT", project_id=b)
    api("knowledge/articles/" + ids["knowledge"], "PUT", title="Revised")
    assert [x["title"] for x in api(url)["items"]] == ["Revised"]
    assert api(base + "projects/" + b + "/outputs")["total"] == 0
    api("knowledge/articles/" + ids["knowledge"], "DELETE")
    assert not api(url)["items"]
    api("projects/" + a, "DELETE")
    assert client.get("/api/v1/" + url).status_code == 404


def test_breakdown(api, client):
    pid = api("projects", "POST", name="WBS")["id"]
    path = "projects/" + pid
    a, b, c = [api("tasks", "POST", title=t, project_id=pid)["id"] for t in "ABC"]
    old = api(path)["plan"]
    plan = dict(start="2099-02-01", end="2099-02-03", predecessors={b: a}, parents={b: c},
                durations={a: 2, b: 3, c: 4})
    current = api(path, "PUT", expected_plan=old, plan=plan)["plan"]
    schedule = api(path + "/progress")["schedule"]
    assert schedule["critical"] == [a, b] and schedule["variance"] == 2
    assert schedule["end"] == "2099-02-05" and schedule["tree"][-1]["depth"] == 1
    for change in [dict(parents={a: b, b: a}), dict(parents={b:"missing"}),
                   dict(durations={a:True}), dict(durations={c:0}), dict(durations={"away":1})]:
        assert client.put("/api/v1/"+path, json=dict(expected_plan=current, plan={**plan, **change})).status_code == 422
    assert api(path)["plan"] == current
    assert client.put("/api/v1/"+path, json=dict(expected_plan=old, plan=plan)).status_code == 409
    api(path, "PUT", plan=dict(predecessors={b:a}))
    assert api(path)["plan"]["durations"] == plan["durations"]
    api("tasks/"+a+"/status", "PATCH", status="done")
    assert api(path+"/progress")["schedule"]["critical"] == [c]
    api("tasks/"+a, "PUT", project_id=None)
    data = api(path+"/progress")["schedule"]
    assert data["incomplete"] == [b] and data["days"] is None and a not in str(data)


def test_record_matches(api, client):
    a, b = [api("projects","POST", name=n)["id"] for n in ("Here","Away")]
    def item(path, project):
        return api(path, "POST", title="校准 Orbit", project_id=project,
                   **({"content":"Private"} if path.startswith("knowledge") else {}))["id"]
    for path in ("tasks","problems","knowledge/articles"):
        item(path,b)
    keys = {kind:item(path,a) for kind,path in (("knowledge","knowledge/articles"),("task","tasks"),("problem","problems"))}
    rid = api("records","POST",project_id=a,content="Orbit 校准设备")["id"]
    url = "records/"+rid
    path = url+"/suggestions"
    original = api(path)
    assert {i["kind"]:i["id"] for i in original["items"]} == keys and "Private" not in str(original)
    for kind, key in keys.items():
        current = api(path)
        body = dict(kind=kind,id=key,title="校准 Orbit",revision=current["revision"])
        api(path,"POST",**body)
        assert client.post("/api/v1/"+path,json=body).status_code == 409
    result = api(url)
    assert result["task_id"] == keys["task"] and result["problem_id"] == keys["problem"]
    assert result["outgoing_links"][0]["target_id"] == keys["knowledge"]
    assert api(path)["items"] == []
    second = api("records","POST",project_id=a,content="Orbit")["id"]
    path = "records/"+second+"/suggestions"
    stale = api(path)
    api("tasks/"+keys["task"],"PUT",project_id=b,confirm_cross_project=True)
    assert client.post("/api/v1/"+path,json=dict(kind="task",id=keys["task"],title="校准 Orbit",revision=stale["revision"])).status_code == 409
    assert not api("records/"+second)["task_id"]


def test_pipeline_ledger(api, client):
    from app.services.sync_service import _IN_PROC_SYNC_LOCK
    base = "plugins/workflow-pipelines/"
    pipe = api(base+"pipelines", "POST", name="Only", trigger_topic="record.created",
               keyword_filter="RetryCase", action_type="create_task", enabled=True)
    def history():
        return api(base+"executions")["items"]
    def fail():
        with _IN_PROC_SYNC_LOCK:
            client.app.state.plugin_manager.emit_event("record.created", rec)
        row = history()[0]
        assert row["state"] == "retryable" and "Private" not in str(history())
        event = api(base+"events")["items"][0]
        assert "workflow-pipelines" in event["failed"]
        assert all(set(o)=={"plugin_id", "ok"} for o in event["outcomes"])
        assert "Private" not in str(event) and "payload_keys" not in event
        return "/api/v1/"+base+"executions/"+row["id"]+"/retry"
    rec = api("records", "POST", title="Origin", content="Private")
    rec = api("records/"+rec["id"], "PUT", title="RetryCase")
    path = fail()
    assert client.post(path).status_code == 200
    assert client.post(path).status_code == 409
    first, second = history()[:2]
    assert first["retry_of"] == second["id"] and second["state"] == "retried"
    assert api("tasks/"+first["target_id"])["title"] == "RetryCase"
    path = fail()
    api(base+"pipelines/"+pipe["id"], "PATCH", name="Changed")
    assert client.post(path).status_code == 409
    assert api("tasks?q=RetryCase")["total"] == 1


def test_dashboard_scope(api):
    pid = api("projects","POST",name="Trend")["id"]
    def dashboard():
        return next(p["dashboard"] for p in api("projects?include_follow_up=true")["items"] if p["id"] == pid)
    assert dashboard()["health"] == "clear"
    key = api("tasks","POST",project_id=pid,title="Task")["id"]
    assert dashboard()["health"] == "normal"
    for status in ("done","doing"):
        api("tasks/"+key+"/status","PATCH",status=status)
    points = dashboard()["history"]
    assert len(points) == 14 and points[-1]["done"] == points[-1]["reopened"] == 1
    api("tasks/"+key,"PUT",project_id=None)
    assert not sum(p["done"] for p in dashboard()["history"])
    api("problems","POST",project_id=pid,title="Issue")
    assert dashboard()["health"] == "attention"


def test_portfolio(api,client):
    a,b,c = [api("projects","POST",name=x)["id"] for x in ["One","Two","Hidden"]]
    for pid,day in ((a,1),(b,3),(a,4),(c,4)):
        api("records","POST",title="Sample",content="NotInSummary",project_id=pid,record_date=f"2026-10-0{day}")
    path = "reports/portfolio/generate"
    period = dict(start_date="2026-10-03",end_date="2026-10-04")
    args = dict(**period,project_ids=[b,a],template="detail")
    normal = api("reports/weekly/generate","POST",**period)
    report = api(path,"POST",**args)
    assert "工作记录 2（上期 1，变化 +1）" in report["content"]
    assert report["content"].count("Sample")==3 and "Hidden" not in report["content"] and "NotInSummary" not in report["content"]
    url = "reports/"+report["id"]
    assert api(url+"/sources")["total"]==5 and api(url)["portfolio"]["project_ids"]==sorted([a,b])
    assert api(path,"POST",**{**args,"project_ids":[a,b]})["version"]==2
    brief = api(path,"POST",**{**args,"template":"brief"})
    assert len({report["id"],brief["id"],normal["id"]})==3 and "Sample" not in brief["content"]
    for ids in ([],[a,a],["missing"]):
        assert client.post("/api/v1/"+path,json={**args,"project_ids":ids}).status_code in (404,422)


def test_governance_preview(api, client, isolated_env):
    root = isolated_env["worklog"]
    pid = api("projects","POST",name="Audit")["id"]
    task = api("tasks","POST",project_id=pid,title="Source")["id"]
    api(f"projects/{pid}/milestones","POST",source_type="task",source_id=task,title="Checkpoint")
    api("tasks/"+task,"PUT",project_id=None)
    db = client.app.state.db
    with db.transaction() as conn:
        conn.execute("INSERT INTO wikilinks(source_type,source_id,target_title,target_type,target_id,created_at) "
                     "VALUES('project',?,'Confidential','knowledge','lost','2026-12-31')", (pid,))
    extra = root / "records" / "stray.md"
    extra.write_text("---\nid: stray\ntype: log\n---\nConfidential")
    preview = api("system/governance-preview")
    assert preview["read_only"] and not preview["consistent"] and "Confidential" not in str(preview)
    groups = {g["label"]: g for g in preview["groups"]}
    assert groups["未索引正文"]["severity"] == "异常"
    assert groups["双链缺失目标 · knowledge"]["severity"] == "提示"
    assert task in str(groups["里程碑来源待核对 · task"])
    assert api("system/governance-preview")==preview and extra.read_text().endswith("Confidential")
    with db.read_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM wikilinks WHERE target_id='lost'").fetchone()[0]==1


def test_baseline_drift(api, client):
    pid = api("projects", "POST", name="Baseline")["id"]
    path = "projects/"+pid
    a = api("tasks", "POST", project_id=pid, title="A", due_date="2020-01-01")["id"]
    api(path, "PUT", plan={"end": "2020-02-02", "durations": {a: 3}}, expected_plan=api(path)["plan"])
    payload = dict(action="baseline", revision=api(path+"/progress")["review"]["revision"])
    assert client.post("/api/v1/"+path+"/planning", json=payload).status_code == 422
    payload["confirmation"] = "BASELINE"
    api(path+"/planning", "POST", **payload)
    assert client.post("/api/v1/"+path+"/planning", json=payload).status_code == 409
    saved = api(path+"/progress")["review"]
    assert saved["late"] == [a] and saved["expected"] == 1 and saved["delay"] > 0
    api(path, "PUT", content="Still here")
    api("tasks/"+a+"/status", "PATCH", status="done")
    assert api(path+"/progress")["review"]["on_scope_done"] == 1
    api("tasks/"+a, "PUT", project_id=None)
    api("tasks", "POST", project_id=pid, title="Another")
    result = api(path+"/progress")["review"]
    assert result["late"] == [] and result["added"] == result["removed"] == 1 and a not in str(result)


def test_schedule_scenario(api, client):
    pid = api("projects", "POST", name="Scenario")["id"]
    path = "projects/"+pid
    url = path+"/planning"
    a,b,c = [api("tasks","POST",project_id=pid,title=t)["id"] for t in "ABC"]
    original = api(path, "PUT", plan=dict(predecessors={b:a}))["plan"]
    data = dict(revision=api(path+"/progress")["review"]["revision"], estimates={a:2,b:3,c:5})
    preview = api(url,"POST",action="simulate",**data)
    assert set(preview["schedule"]["critical"]) == {a,b,c} and api(path)["plan"] == original
    for estimates in ({a:True}, {a:0}, {b:3651}, {"lost":2}):
        assert client.post("/api/v1/"+url, json={**data, "action":"simulate","estimates":estimates}).status_code == 422
    save = dict(**data, action="apply", confirmation=preview["confirmation"])
    assert client.post("/api/v1/"+url,json={**save,"estimates":{a:1}}).status_code == 409
    api(url, "POST", **save)
    assert api(path+"/progress")["schedule"] == preview["schedule"]
    clear = dict(revision=api(path+"/progress")["review"]["revision"], estimates={a:None})
    result = api(url,"POST",action="simulate",**clear)
    assert result["schedule"]["days"] is None
    api("tasks/"+c+"/status","PATCH", status="done")
    assert client.post("/api/v1/"+url,json=dict(**clear,action="apply",confirmation=result["confirmation"])).status_code == 409
    assert api(path)["plan"]["durations"][a] == 2


def test_project_link_explorer(api):
    pid = api("projects","POST",name="Graph")["id"]
    url = "projects/"+pid+"/progress"
    task = api("tasks","POST",title="T",project_id=pid)["id"]
    issue = api("problems","POST",title="P",project_id=pid)["id"]
    doc = api("knowledge/articles","POST",title="D",content="private",project_id=pid)["id"]
    rec = api("records","POST",title="R",content=f"[[{doc}]] [[{doc}]]",project_id=pid,
              task_id=task, problem_id=issue)["id"]
    api("knowledge/articles/"+doc,"PUT",content=f"[[{rec}]]")
    links = api(url)["links"]
    assert len(links) == 3 and "private" not in str(links)
    assert sum(bool(e["forward"] and e["reverse"]) for e in links) == 1
    assert {n["id"] for e in links for n in (e["left"],e["right"])} == {doc,task,issue,rec}
    api("tasks/"+task,"PUT",project_id=None)
    api("knowledge/articles/"+doc,"DELETE")
    after = api(url)["links"]
    assert len(after) == 1 and issue in str(after) and doc not in str(after) and task not in str(after)


def test_project_workload(api):
    from datetime import date, timedelta
    pid = api("projects","POST",name="Volume")["id"]
    path = "projects/"+pid+"/progress"
    today = date.fromisoformat(api(path)["as_of"])
    task = api("tasks","POST",title="Task",project_id=pid)["id"]
    issue = api("problems","POST",title="Issue",project_id=pid)["id"]
    for age in (0, 6, 7, 13, 14, -1):
        api("records","POST",project_id=pid,task_id=task,problem_id=issue,content="Memo",
            record_date=str(today-timedelta(days=age)))
    api("tasks/"+task+"/status","PATCH",status="done")
    series = api(path)["workload"]
    assert len(series) == 14 and series[-1]["completed"] == 1
    assert [r["records"] for r in series] == [1,0,0,0,0,0,1]*2
    api("tasks/"+task+"/status","PATCH",status="doing")
    last = api(path)["workload"][-1]
    assert last["reopened"] == 1 and last["completed"] == 0
    api("tasks/"+task,"PUT",project_id=None)
    assert api(path)["workload"][-1]["reopened"] == 0


def test_repair_review(api, client, isolated_env):
    pid = api("projects","POST",name="Repair",content="Retain")["id"]
    path = "projects/"+pid
    a,b,c = [api("tasks","POST",title=t,project_id=pid)["id"] for t in "ABC"]
    plan = api(path,"PUT",expected_plan=api(path)["plan"],
               plan=dict(parents={a:b},predecessors={c:a},durations={a:2,c:4}))["plan"]
    def review():
        return api(path+"/progress")["review"]
    api(path+"/planning","POST",revision=review()["revision"], action="baseline", confirmation="BASELINE")
    api("tasks/"+a,"PUT",project_id=None)
    original = isolated_env["worklog"]/api(path)["file_path"]
    original.write_bytes(original.read_bytes().replace(b"\nRetain\n", b"\r\nRetain\r\n\r\n"))
    before = review()
    assert len(before["stale"]) == 3 and a not in str(before)
    data = api("system/governance-preview")
    assert any(p["id"] == pid and p["count"] == 3 for p in data["plans"])
    assert api(path)["plan"] == plan
    url = "/api/v1/"+path+"/planning"
    body = dict(revision=before["revision"],action="repair")
    assert client.post(url,json=body).status_code == 422
    api("tasks/"+a,"PUT",project_id=pid)
    body["confirmation"] = "REPAIR"
    assert client.post(url,json=body).status_code == 409
    assert api(path)["plan"] == plan
    api("tasks/"+a,"PUT",project_id=None)
    body["revision"] = review()["revision"]
    api(path+"/planning","POST",**body)
    assert client.post(url,json=body).status_code == 409
    current = api(path)
    assert current["plan"]["durations"] == {c:4} and current["plan"]["predecessors"] == {}
    assert current["content"].strip() == "Retain" and api("tasks/"+a)["title"] == "A"
    assert original.read_bytes().endswith(b"\r\nRetain\r\n\r\n")
    assert not review()["stale"] and review()["saved"] == before["saved"]
    assert not any(p["id"] == pid for p in api("system/governance-preview")["plans"])


def test_planning_external_edit(api, client, monkeypatch, isolated_env):
    from app.services.file_batch import FileBatch
    pid = api("projects","POST", name="Concurrent", content="Before")["id"]
    path = "projects/"+pid
    revision = api(path+"/progress")["review"]["revision"]
    original = isolated_env["worklog"]/api(path)["file_path"]
    put = FileBatch.put

    def mutate(self, rel, data):
        original.write_bytes(original.read_bytes().replace(b"Before",b"External"))
        put(self, rel, data)

    monkeypatch.setattr(FileBatch, "put", mutate)
    r = client.post("/api/v1/"+path+"/planning",
                    json=dict(action="baseline",revision=revision,confirmation="BASELINE"))
    assert r.status_code == 409 and "External" in original.read_text()
    assert api(path+"/progress")["review"]["saved"] is None
