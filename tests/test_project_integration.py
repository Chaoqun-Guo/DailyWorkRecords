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
