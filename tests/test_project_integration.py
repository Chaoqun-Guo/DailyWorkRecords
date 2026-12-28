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
