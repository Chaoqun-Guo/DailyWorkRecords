"""Disposable workbench reliability, integration and query budgets."""
import time

import pytest

pytestmark = pytest.mark.integration
API = "/api/v1/"


def test_search_load(client, auth_headers):
    from app.repositories.task_repo import TaskRepo

    client.headers.update(auth_headers)
    task = client.post(API + "tasks", json={"title": "fixture"}).json()["data"]
    with client.app.state.db.transaction() as conn:
        for i in range(10000):
            key = f"sample-{i:05d}"
            TaskRepo.insert(conn, {**task, "id": key, "title": key, "file_path": f"tasks/{key}.md"})
            TaskRepo.sync_fts(conn, key, key, "", "stress-key" * 24)
    start = time.monotonic()
    for page in (1, 50, 100, 101):
        data = client.get(API + f"search?q=stress-key&page_size=100&page={page}").json()["data"]
        assert data["total"] == 10000
        assert [r["id"] for r in data["items"]] == [
            f"sample-{i:05d}" for i in range(10000-page*100+99, max(10000-page*100-1, -1), -1)]
    print(f"STRESS {time.monotonic()-start:.4f}s")
    assert client.get(API + "system/performance").json()["data"]["calls"] > 10000


def test_inspection(client, auth_headers, monkeypatch, isolated_env):
    from datetime import datetime
    from app.services import inspection

    url = API + "backup/inspection"
    assert client.post(url).status_code == 401
    client.headers.update(auth_headers)
    svc = inspection.Inspection(client.app.state.db, client.app.state.settings)
    assert not svc.status()["enabled"] and svc.run() is None
    missing = client.post(url).json()["data"]
    assert missing["alerts"] == [inspection.MESSAGES["missing"]]
    assert client.put(url, json={"enabled": "yes"}).status_code == 422
    assert client.put(url, json={"enabled": True}).json()["data"]["enabled"]
    archive = client.post(API + "backup/system-archives").json()["data"]
    monkeypatch.setattr(inspection, "now_dt", lambda tz: datetime(2099, 1, 1, 3))
    assert svc.run() is None
    monkeypatch.setattr(inspection, "now_dt", lambda tz: datetime(2099, 1, 1, 4))
    monkeypatch.setattr(inspection, "now_iso", lambda tz: "2099-01-01T04:00:00+08:00")
    assert not svc.run()["alerts"] and svc.run() is None
    (isolated_env["data"] / "backups/system" / archive["filename"]).write_bytes(b"bad")
    monkeypatch.setattr(inspection.IntegrityService, "check_strict", lambda self: {"is_consistent": False})
    assert len(client.post(url).json()["data"]["alerts"]) == 2
    assert client.get(API + "dashboard/today").json()["data"]["inspection"] == svc.status()
    assert not client.put(url, json={"enabled": False}).json()["data"]["enabled"]
    with client.app.state.db.transaction() as conn:
        conn.execute("UPDATE app_config SET value=? WHERE key=?",
                     ('{"time":"2099-01-01","issues":{}}', inspection.LAST))
    assert "异常" in svc.status()["alerts"][0]


def test_focus(client, auth_headers):
    client.headers.update(auth_headers)
    for title, due, state in [("doing", None, "doing"), ("due", "2026-02-02", "todo"),
                              ("late", "2026-02-01", "todo"), ("skip", "2026-01-01", "cancelled")]:
        client.post(API + "tasks", json={"title": title, "due_date": due, "status": state}).raise_for_status()
    d = client.get(API + "dashboard/today?date=2026-02-02").json()["data"]
    assert [t["focus"] for t in d["today_tasks"]] == ["overdue", "due", "doing"]
    assert d["summary"]["overdue_tasks"] == 1


def test_report_lineage(client, auth_headers, isolated_env):
    client.headers.update(auth_headers)
    day = "2026-02-03"
    item = client.post(API + "records", json={"record_date": day, "content": "before"}).json()["data"]
    url = API + "reports/daily/generate"
    report = client.post(url, json={"date": day}).json()["data"]
    path = API + "reports/" + report["id"]
    def sources():
        return client.get(path + "/sources").json()["data"]["items"]

    assert sources()[0]["id"] == item["id"]
    client.put(path, json={"content": "manual"}).raise_for_status()
    client.delete(API + "records/" + item["id"]).raise_for_status()
    assert sources()[0]["available"] is False
    client.post(url, json={"date": day, "force_new_version": True}).raise_for_status()
    assert sources() == []
    client.post(path + "/versions/1/rollback").raise_for_status()
    assert sources()[0]["id"] == item["id"]
    target = isolated_env["worklog"] / report["file_path"]
    original = target.read_text()
    target.write_text(original.replace("version: 4", "version: 44"))
    assert client.get(path + "/sources").status_code == 409
    target.write_text(original.split("generation_sources:")[0] + "---\nlegacy")
    assert not client.get(path + "/sources").json()["data"]["known"]


def test_dependency_order(client, auth_headers):
    import io
    import json
    import zipfile
    from tests.test_plugin_zip_tx import upload

    mgr = client.app.state.plugin_manager
    a, b = "aaa-consumer", "zzz-provider"

    def install(pid, deps):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(pid + "/plugin.json", json.dumps({
                "id": pid, "version": "1", "requires_plugins": deps,
                "backend": {"entry": "entry.py:register"}}))
            z.writestr(pid + "/entry.py", "def register(ctx):\n    return None\n")
        upload(client, archive.getvalue(), auth_headers).raise_for_status()

    install(a, {b: "1"})
    assert not mgr.get_plugin_info(a)["health"]["compatible"]
    install(b, {})
    order = [pid for pid, _ in mgr._assembly()]
    assert order.index(b) < order.index(a)
    info = {r["id"]: r for r in mgr.list_plugins()}
    assert info[a]["depends_on"] == [b] and info[b]["required_by"] == [a]
    assert info[a]["health"]["compatible"]
    mgr.set_enabled(b, False)
    assert not mgr.get_plugin_info(a)["health"]["compatible"]
    mgr.set_enabled(b, True)
    assert mgr.get_plugin_info(a)["health"]["compatible"]
    install(b, {a: "1"})
    order = [pid for pid, _ in mgr._assembly()]
    assert order.count(a) == order.count(b) == 1
    assert "循环依赖" in str(mgr.get_plugin_info(a)["health"])


def test_bounded_metrics(client, auth_headers, monkeypatch):
    db = client.app.state.db
    url = API + "system/performance"
    assert client.get(url).status_code == 401
    with db.read_conn() as conn:
        before = db.query_stats()["calls"]
        assert conn.execute("SELECT ?", ("private-value",)).fetchone()[0] == "private-value"
        assert db.query_stats()["calls"] >= before + 2
    from app import database
    from types import SimpleNamespace
    with db.read_conn() as conn, monkeypatch.context() as patch:
        stamps = iter((0.0, 0.25))
        patch.setattr(database, "time", SimpleNamespace(
            perf_counter=lambda: next(stamps), time=time.time, monotonic=time.monotonic))
        conn.execute("SELECT 'private-value'").close()
        assert db.query_stats()["samples"][0]["duration_ms"] == 250
    for i in range(23):
        db.observe_query("execute", 0.101 + i, "SELECT 'private-value'")
    data = client.get(url, headers=auth_headers).json()["data"]
    assert data["slow"] >= 23 and len(data["samples"]) == 20
    assert "private-value" not in str(data) and "connections" not in data
    assert data["samples"][0]["verb"] == "SELECT"
    assert data["cpu_seconds"] >= 0 and data["open_cursors"] >= 0
