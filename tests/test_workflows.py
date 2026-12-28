"""Synthetic cross-module workflows. Run via scripts/quality.py only."""
import time

import pytest

pytestmark = pytest.mark.integration
API = "/api/v1/"


def test_keyword_cost(client, auth_headers):
    from app.repositories.search_repo import SearchRepo
    from app.repositories.task_repo import TaskRepo

    task = client.post(API + "tasks", headers=auth_headers, json={"title": "sample"}).json()["data"]
    with client.app.state.db.transaction() as conn:
        for n in range(1500):
            key = f"cost-{n:04d}"
            TaskRepo.insert(conn, {**task, "id": key, "title": key, "file_path": f"tasks/{key}.md"})
            TaskRepo.sync_fts(conn, key, key, "", "needle 测量 " * 100)
        expected = SearchRepo.search_all(conn, "needle")
        class Meter:
            scans = 0

            def execute(self, sql, params):
                self.scans += sql.count("f.content LIKE")
                return conn.execute(sql, params)

        meter = Meter()
        start = time.perf_counter()
        page, total = SearchRepo.search_page(meter, "needle", limit=20, offset=1000)
        print(f"PAGE {meter.scans} body predicates {time.perf_counter()-start:.4f}s")
        assert meter.scans == 4
        assert total == 1500 and page == expected[1000:1020]
        assert SearchRepo.search_page(conn, "needle", limit=20, offset=1500) == ([], 1500)


def test_trace(client, auth_headers):
    url = API + "search/trace"
    assert client.get(url, params={"kind": "record", "key": "abc"}).status_code == 401
    client.headers.update(auth_headers)

    def create(path, **kw):
        response = client.post(API + path, json=kw)
        response.raise_for_status()
        return response.json()["data"]["id"]

    def links(kind, key):
        result = client.get(url, params={"kind": kind, "key": key})
        result.raise_for_status()
        return {x["id"]: x["reason"] for x in result.json()["data"]["items"]}

    task = create("tasks", title="Task")
    problem = create("problems", title="Problem")
    report = create("reports/daily/generate", date="2026-08-15")
    knowledge = create("knowledge/articles", title="Doc", content=f"@{{report:{report}}}")
    record = create("records", title="Note", content=f"@{{knowledge:{knowledge}}}",
                    task_id=task, problem_id=problem, record_date="2026-08-15")
    assert set(links("record", record)) == {knowledge, task, problem, report}
    for kind, key in [("knowledge", knowledge), ("task", task), ("problem", problem), ("report", report)]:
        assert record in links(kind, key)
    assert knowledge in links("report", report) and report in links("knowledge", knowledge)
    client.delete(API + "records/" + record).raise_for_status()
    assert record not in links("task", task)
    assert client.get(url, params={"kind": "record", "key": record}).status_code == 404


def test_drill_log(client, auth_headers, isolated_env):
    client.headers.update(auth_headers)
    url = API + "backup/system-archives"
    assert client.get(url).json()["data"]["warnings"]
    item = client.post(url).json()["data"]
    name = item["filename"]
    target = url + "/" + name + "/rehearse"
    client.post(target).raise_for_status()
    ok = client.get(url).json()["data"]
    assert not ok["warnings"] and ok["drills"][0]["sha256"] == item["sha256"]
    (isolated_env["data"] / "backups/system" / name).write_bytes(b"")
    assert client.post(target).is_error
    failed = client.get(url).json()["data"]
    assert [x["verified"] for x in failed["drills"]] == [False, True]
    assert len(failed["warnings"]) >= 2 and not failed["drills"][0]["sha256"]
    from tests.test_system_init import _reset
    _reset(client, auth_headers, "backups").raise_for_status()
    remaining = client.get(url).json()["data"]
    assert not remaining["drills"] and name in {item["filename"] for item in remaining["items"]}


def test_plugin_diagnostics(client, auth_headers, monkeypatch):
    mgr = client.app.state.plugin_manager
    first, second = "automation-rules", "workflow-pipelines"
    root, dep = [mgr._discovered[k]["manifest"] for k in (first, second)]
    assert mgr.get_plugin_info(first)["health"]["compatible"]
    monkeypatch.setitem(root, "requires_plugins", {second: "999.0", "absent-plugin": "1.0"})
    monkeypatch.setitem(dep, "requires_plugins", {first: "0"})
    monkeypatch.setitem(root, "min_app_version", "999.1")
    monkeypatch.setattr(mgr, "_scheduled_jobs", [{"plugin_id": first, "last_status": "error"}])
    monkeypatch.setattr(mgr, "_event_logs", [{"outcomes": [{"plugin_id": first, "ok": False, "error": "private"}]}])
    health = mgr.get_plugin_info(first)["health"]
    assert health["state"] == "warning" and not health["compatible"]
    assert all(word in str(health) for word in ("缺少", "999.0", "999.1", "循环依赖", "作业失败", "事件处理失败"))
    assert "private" not in str(health)
    monkeypatch.setitem(root, "requires_plugins", ["bad"])
    assert "依赖声明无效" in str(mgr.get_plugin_info(first)["health"])
