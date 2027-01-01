"""Cross-page, cross-entity and plugin integration contracts in a disposable application."""
import os
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from tests.browser import run_browser


def test_cross_page_project_report_and_search(client, auth_headers):
    from app.repositories.task_repo import TaskRepo
    from app.utils.time_utils import today_str

    client.headers.update(auth_headers)
    day = today_str(client.app.state.settings.tz)
    project = client.post("/api/v1/projects", json={"name": "Audit"}).json()["data"]
    pid = project["id"]
    task = client.post("/api/v1/tasks", json={
        "title": "needle-tail", "priority": "P3", "project_id": pid, "status": "done"
    }).json()["data"]
    with client.app.state.db.transaction() as conn:
        for i in range(500):
            key = f"needle-{i}"
            TaskRepo.insert(conn, {**task, "id": key, "title": key, "priority": "P1",
                                   "status": "todo", "completed_at": None, "file_path": f"tasks/{key}.md"})
            TaskRepo.sync_fts(conn, key, key, "", "")
    detail = client.get(f"/api/v1/projects/{pid}").json()["data"]
    assert (detail["total_tasks"], detail["done_tasks"]) == (501, 1)
    timeline = client.get(f"/api/v1/projects/{pid}/timeline").json()["data"]["items"]
    assert task["id"] in {item["id"] for item in timeline}
    daily = client.post("/api/v1/reports/daily/generate", json={"date": day}).json()["data"]
    assert "needle-tail" in daily["content"]
    found = set()
    for page in range(1, 7):
        result = client.get(f"/api/v1/search?q=needle&types=task&page_size=100&page={page}").json()["data"]
        assert result["total"] == 501
        found.update(item["id"] for item in result["items"])
    assert len(found) == 501


def test_weekly_rebuild_date_and_semantic_filters(client, auth_headers):
    client.headers.update(auth_headers)
    daily = "/api/v1/reports/daily"
    weekly = "/api/v1/reports/weekly/generate"
    assert client.post(daily + "/generate", json={"date": "2026-02-30"}).status_code == 422
    assert client.post(weekly, json={"start_date": "2026-12-09", "end_date": "2026-12-08"}).status_code == 400
    client.post(daily + "/generate", json={"date": "2026-12-08"}).raise_for_status()
    client.put(daily + "/2026-12-08", json={"content": "人工素材 loopalpha"}).raise_for_status()
    first, second = [client.post(weekly, json={"start_date": "2026-12-07", "end_date": end}).json()["data"]
                     for end in ("2026-12-10", "2026-12-13")]
    assert first["id"] == second["id"] and "人工素材" in second["content"]
    saved = client.get("/api/v1/reports/" + second["id"]).json()["data"]
    assert saved["report_date"] == saved["end_date"] == "2026-12-13"
    for endpoint in ("tasks", "problems", "knowledge/articles"):
        client.post("/api/v1/" + endpoint, json={"title": "loopalpha", "type": "article",
                                                  "content": "loopalpha"}).raise_for_status()
    for mode in ("fts", "semantic", "hybrid"):
        path = f"/api/v1/search?q=loopalpha&mode={mode}"
        assert client.get(path + "&end_date=2000-01-01").json()["data"]["total"] == 0
        results = client.get(path + "&start_date=2026-12-13&end_date=2026-12-13&types=report").json()["data"]
        assert [it["id"] for it in results["items"]] == [second["id"]], (mode, results)


def test_transition_once_and_mcp_task_update(client, auth_headers):
    from app.routers.mcp import execute_mcp_tool

    client.headers.update(auth_headers)
    state = client.app.state
    for kind, status, topic in [("problems", "resolved", "problem.resolved"), ("tasks", "done", "task.completed")]:
        path = "/api/v1/" + kind
        key = client.post(path, json={"title": kind}).json()["data"]["id"]
        path += "/" + key
        client.put(path, json={"status": status}).raise_for_status()
        client.patch(path + "/status", json={"status": status}).raise_for_status()
        client.put(path, json={"title": "edited"}).raise_for_status()
        assert sum(row["topic"] == topic for row in state.plugin_manager.list_recent_events()) == 1

    assert client.put(path, json={"due_date": "2026-02-30"}).status_code == 422
    args = ("update_task_status", {"task_id": key, "status": "doing"})
    with pytest.raises(PermissionError):
        execute_mcp_tool(*args, db=state.db, settings=state.settings, auth_scopes={"mcp:read"}, is_admin=False)
    assert client.get(path).json()["data"]["status"] == "done"
    execute_mcp_tool(*args, db=state.db, settings=state.settings, auth_scopes={"mcp:write"}, is_admin=False)
    assert client.get(path).json()["data"]["status"] == "doing"


def test_builtin_lifecycle(client, auth_headers):
    base = "/api/v1/plugins"
    ids = {p.parent.name for p in client.app.state.settings.plugins_path.glob("*/plugin.json")}
    manager = client.app.state.plugin_manager
    assert len(ids) >= 38 and ids == manager._mounted_plugin_ids
    assert {p["id"] for p in client.get(base + "/active", headers=auth_headers).json()["data"]["items"]} == ids
    for pid in sorted(ids):
        assert manager._routers[pid] and manager._contexts[pid]
        assert client.post(f"{base}/{pid}/disable", headers=auth_headers).json()["data"]["enabled"] is False
        assert not manager.is_enabled(pid)
        assert client.post(f"{base}/{pid}/enable", headers=auth_headers).json()["data"]["enabled"] is True
        assert manager.is_enabled(pid)


def test_business_browser(tmp_path, isolated_env, client, auth_headers, monkeypatch):
    assert os.environ["WORKLOG_ENV"] == "test" and isolated_env["data"].is_relative_to(tmp_path)
    pulls = []
    monkeypatch.setattr("app.services.sync_service.SyncService.remote_preview", lambda self: {
        "summary": {"remote_only": 28, "remote_newer": 1, "conflicts_potential": 2}})
    monkeypatch.setattr("app.services.sync_service.SyncService.pull_merge",
                        lambda self: pulls.append("confirmed") or {"unchanged": 1})
    errors = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/":
                return self.reply(200, "text/html; charset=utf-8", Path(__file__).with_name("business.html").read_bytes())
            if self.path.startswith(("/api/v1/", "/js/", "/css/", "/plugins/", "/vendor/")):
                return self.forward()
            self.send_error(404)

        def forward(self):
            schedule_put = self.command == "PUT" and self.path in ("/api/v1/backup/schedule", "/api/v1/backup/inspection")
            if self.command != "GET" and not schedule_put and not self.path.startswith((
                "/api/v1/projects", "/api/v1/records", "/api/v1/tasks", "/api/v1/problems", "/api/v1/reports",
                "/api/v1/knowledge/articles", "/api/v1/auth/verify-password", "/api/v1/system/initialize",
                "/api/v1/sync/pull-merge", "/api/v1/plugins/preferences",
                "/api/v1/plugins/flashcard-review/quiz", "/api/v1/plugins/note-history/diff",
                "/api/v1/plugins/plugin-scaffold/preview", "/api/v1/backup/system-archives", "/api/v1/backup/inspection",
                "/api/v1/attachments/upload", "/api/v1/shares", "/api/v1/public/shares/",
            )):
                errors.append(self.path)
                return self.send_error(403)
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            headers = {"content-type": self.headers.get("Content-Type", "application/json")}
            if self.path.startswith("/api/v1/public/shares/"):
                if self.headers.get("X-Share-Token"):
                    headers["X-Share-Token"] = self.headers["X-Share-Token"]
            else:
                headers.update(auth_headers)
            if self.command == "POST" and (self.path == "/api/v1/shares" or self.path.startswith("/api/v1/public/shares/")):
                import json
                assert json.loads(body)["password"] == " example "
            response = client.request(self.command, self.path, content=body, headers=headers)
            if response.status_code >= 400:
                errors.append((self.path, response.status_code))
            self.reply(response.status_code, response.headers.get("content-type", "text/plain"), response.content)

        do_POST = do_PUT = forward

        def do_PATCH(self):
            if self.path.startswith("/api/v1/tasks/") and self.path.endswith("/status"):
                return self.forward()
            errors.append(self.path)
            self.send_error(403)

        def reply(self, status, mime, data):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    # Extra project navigation, debounced simulations and confirmation dialogs.
    run_browser(tmp_path, Handler, virtual_ms=24000)
    assert pulls == ["confirmed"]
    assert not errors


def test_keyword_page_budget(client, auth_headers, monkeypatch):
    import time
    from app.repositories import search_repo
    from app.repositories.task_repo import TaskRepo
    from app.services.search_service import SearchService
    task = client.post("/api/v1/tasks", headers=auth_headers, json={"title": "needle"}).json()["data"]
    db = client.app.state.db
    with db.transaction() as conn:
        for n in range(1500):
            key = f"seed-{n:04d}"
            TaskRepo.insert(conn, {**task, "id": key, "title": key, "file_path": f"tasks/{key}.md"})
            TaskRepo.sync_fts(conn, key, key, "", "needle 测量 " * 50)
    calls = 0
    real = search_repo._make_highlight_snippet

    def count(*args):
        nonlocal calls
        calls += 1
        return real(*args)

    monkeypatch.setattr(search_repo, "_make_highlight_snippet", count)
    start = time.perf_counter()
    items, total = SearchService(db).search("needle", page=3, page_size=20)
    elapsed = time.perf_counter() - start
    print(f"BENCH {elapsed:.4f} s {calls} snippets")
    assert total == 1501 and len(items) == 20
    assert calls == 20
    assert SearchService(db).search("needle", page=200, page_size=20) == ([], 1501)
    assert SearchService(db).search("%_")[1] == 0
    from app.services.vector_search_service import VectorSearchService
    window = VectorSearchService(db)._collect_candidates(types={"task"})
    assert len(window) == 300 and "seed-0000" not in {item["id"] for item in window}
