"""Regression coverage for planning, local matching, assembly and recovery."""
import pytest

from tests.test_project_integration import api

pytestmark = pytest.mark.integration


def test_parallel_forecast(api):
    path = "projects/" + api("projects", "POST", name="Plan")["id"]
    a, b, c, d = [api("tasks", "POST", project_id=path.split("/")[1], title=name)["id"]
                  for name in "abcd"]
    plan = dict(start="2090-01-01", durations={a: 3, b: 2, c: 1}, predecessors={c: b})
    api(path, "PUT", plan=plan, expected_plan=api(path)["plan"])
    timing = api(path + "/progress")["schedule"]
    assert timing["starts"][c] == "2090-01-03" and timing["incomplete"] == [d]
    assert timing["load"] == [
        dict(start="2090-01-01", end="2090-01-02", count=2),
        dict(start="2090-01-03", end="2090-01-03", count=2)]
    assert d not in timing["deadlines"]


def test_classify_and_recap(api, client):
    here, away = [api("projects", "POST", name=name)["id"] for name in ("Lab", "Other")]
    def note(pid, day):
        return api("records", "POST", title="Orbit", project_id=pid, content="Private", record_date=day)["id"]
    old = note(here, "2026-01-01")
    note(away, "2026-01-01")
    note(here, "2026-01-03")
    path = "records/" + api("records", "POST", project_id=here, content="Orbit 会议纪要",
                            record_date="2026-01-02")["id"]
    url = path + "/suggestions"
    result = api(url)
    assert [i["id"] for i in result["review"]] == [old] and "Private" not in str(result)
    assert result["classification"]["id"] == "meeting" and api(path)["type"] == "note"
    body = dict(revision=result["revision"], kind="classification", id="meeting", title="会议")
    api(url, "POST", **body)
    assert api(path)["type"] == "meeting" and api(path)["content"] == "Orbit 会议纪要"
    assert not api(url)["classification"]
    assert client.post("/api/v1/" + url, json=body).status_code == 409
    api(path, "PUT", content="灵感 工作日志")
    assert api(url)["classification"] is None
    key = api("records", "POST", content="灵感", source="inbox")["id"]
    assert api("records/" + key + "/suggestions")["classification"] is None


def test_plugin_failure_chain(client):
    import json

    mgr = client.app.state.plugin_manager
    root = mgr.settings.custom_plugins_path
    names = ["zz-provider", "bb-middle", "aa-consumer", "unrelated-test"]
    def create(name, deps, code):
        folder = root / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "plugin.json").write_text(json.dumps({
            "id": name, "version": "1", "requires_plugins": deps,
            "backend": {"entry": "entry.py:register"}}))
        (folder / "entry.py").write_text("def register(ctx):\n    " + code + "\n")

    for i, name in enumerate(names):
        create(name, {names[i-1]: "1"} if i in (1, 2) else {},
               'raise RuntimeError("hidden")' if i == 0 else "return None")
    mgr.mount_plugins(client.app)
    info = {p["id"]: p for p in mgr.list_plugins()}
    assert info[names[0]]["affected_plugins"] == sorted(names[1:3])
    assert info[names[0]]["load_error"] == "RuntimeError"
    assert info[names[3]]["mounted"]
    for name in names[1:3]:
        assert not info[name]["mounted"] and "隔离" in info[name]["load_error"]
    create(names[0], {}, "return None")
    mgr.mount_plugins(client.app)
    assert all(mgr.get_plugin_info(name)["mounted"] for name in names)


def test_event_copies(client):
    mgr = client.app.state.plugin_manager
    first, second = [p["id"] for p in mgr.list_plugins() if p["enabled"] and p["id"] != "workflow-pipelines"][:2]
    observed = []
    def bad(topic, event):
        event["rows"][0]["value"] = 2
        raise SystemExit(1)
    mgr.subscribe_event(first, "local.check", bad)
    mgr.subscribe_event(second, "local.check", lambda _, data: observed.append(data["rows"][0]["value"]))
    original = {"rows": [{"value": 1}]}
    outcomes = mgr.emit_event("local.check", original)
    assert observed == [1] and original["rows"][0]["value"] == 1
    assert not next(item for item in outcomes if item["plugin_id"] == first)["ok"]


def test_volume(api, client, isolated_env, capsys):
    import time
    import tracemalloc

    from app.repositories.record_repo import RecordRepo
    from app.repositories.task_repo import TaskRepo
    from app.repositories.markdown_repo import MarkdownRepo

    db = client.app.state.db
    md = MarkdownRepo(isolated_env["worklog"])
    pid = api("projects", "POST", name="Volume")["id"]
    record = api("records", "POST", title="Calibration", project_id=pid, content="Probe")
    task = api("tasks", "POST", title="Seed", project_id=pid)
    with db.transaction() as conn:
        for i in range(100):
            key = f"fixture-{i:04d}"
            path = f"records/fixture/{key}.md"
            RecordRepo.insert(conn, dict(record, id=key, title=key, file_path=path))
            md.write_entity(path, {"id": key}, key)
        for i in range(10000):
            key = f"benchmark-{i:05d}"
            TaskRepo.insert(conn, dict(task, id=key, title="Calibration " + key, file_path=f"tasks/{key}.md"))
            TaskRepo.sync_fts(conn, key, key, "", "calibration")
    before = db.query_stats()["calls"]
    start = time.perf_counter()
    page = api(f"records?project_id={pid}&page_size=100")
    listing = time.perf_counter() - start
    calls = db.query_stats()["calls"] - before
    assert len(page["items"]) == 100 and page["total"] == 101
    for row in page["items"]:
        assert row["excerpt"] == (row["id"] if row["id"].startswith("fixture-") else "Probe")
    tracemalloc.start()
    try:
        start = time.perf_counter()
        matches = api("records/" + record["id"] + "/suggestions")
        elapsed = time.perf_counter() - start
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    with capsys.disabled():
        print(f"VOLUME page={listing:.4f}s sql_calls={calls} suggestions={elapsed:.4f}s peak_bytes={peak}", flush=True)
    assert calls < 30, "metadata reads must not scale per row"
    assert peak < 4 * 1024 * 1024, "only retain the top three matches per kind"
    assert [item["id"] for item in matches["items"]] == [f"benchmark-{i:05d}" for i in range(3)]
    from concurrent.futures import ThreadPoolExecutor
    jobs = [f"tasks?project_id={pid}&page=101&page_size=100",
            f"records?project_id={pid}&page=2&page_size=100", f"projects/{pid}/progress",
            "dashboard/today", f"search?q=calibration&project_id={pid}&page_size=20",
            "plugins/active"]
    def read(route):
        data = api(route)
        if route.startswith("tasks?"):
            assert data["total"] == 10001 and len(data["items"]) == 1
        elif route.startswith("records?"):
            assert data["total"] == 101 and not ({r["id"] for r in page["items"]} & {r["id"] for r in data["items"]})
        elif route.endswith("/progress"):
            assert len(data["tasks"]) == len(data["schedule"]["incomplete"]) == 10001
        elif route.startswith("search?"):
            assert len(data["items"]) == 20
        elif route == "plugins/active":
            assert data["total"] > 0
        else:
            assert "inspection" in data
    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(read, jobs * 2))
    with capsys.disabled():
        print(f"MIXED 12 requests, 4 clients {time.perf_counter()-start:.4f}s", flush=True)
    for page_no in (1, 51, 100, 101):
        found = api(f"search?q=calibration&project_id={pid}&page={page_no}&page_size=100")
        assert found["total"] >= 10000 and len(found["items"]) == min(100, found["total"] - (page_no-1)*100)


def test_record_page_links(api, client):
    key = api("records", "POST", title="Batch", tags=["Zed", "Beta"], content="Same")["id"]
    other = api("records", "POST", title="Two", tags=["Alpha"], content="Other")["id"]
    attachment = client.post("/api/v1/attachments/upload", files={"file": ("file.txt", b"test", "text/plain")})
    assert attachment.is_success
    api("records/" + key, "PUT", attachments=[attachment.json()["data"]["id"]])
    page = {row["id"]: row for row in api("records")["items"]}
    for k in (key, other):
        detail = api("records/" + k)
        assert page[k]["attachments"] == detail["attachments"]
        assert page[k]["tags"] == detail["tags"]
    assert len(page[key]["attachments"]) == 1 and not page[other]["attachments"]


def test_inspection_exact_archive(api, client, isolated_env):
    from app.services.inspection import MESSAGES

    path = "backup/system-archives"
    inspect = "backup/inspection"
    old = api(path, "POST")
    latest = api(path, "POST")
    url = path + "/" + latest["filename"] + "/rehearse?expected_sha256="
    assert api(inspect, "POST")["archive"]["drill"] == "pending"
    assert api(url + latest["sha256"], "POST")["verified"]
    api(path + "/" + old["filename"] + "/rehearse", "POST")
    result = api(inspect, "POST")
    assert result["archive"]["drill"] == "matched"
    assert result["archive"]["filename"] == latest["filename"]
    folder = isolated_env["data"] / "backups/system"
    (folder / latest["filename"]).write_bytes((folder / old["filename"]).read_bytes())
    changed = api(inspect, "POST")
    assert changed["archive"]["drill"] == "changed"
    assert MESSAGES["drill_changed"] in api(inspect)["alerts"]
    assert client.post("/api/v1/" + url + latest["sha256"]).status_code == 409
    assert api(inspect, "POST")["archive"]["drill"] == "failed"
    assert api(url + old["sha256"], "POST")["verified"]
    assert api(inspect, "POST")["archive"]["drill"] == "matched"
