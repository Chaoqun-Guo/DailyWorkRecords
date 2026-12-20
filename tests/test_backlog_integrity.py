"""Regression contracts for cross-resource writes in the disposable application."""
import pytest


@pytest.mark.parametrize("path", ["records", "knowledge/articles", "tasks", "problems"])
def test_invalid_relation_never_changes_disk(client, auth_headers, isolated_env, path):
    client.headers.update(auth_headers)
    root = isolated_env["worklog"]

    def snapshot():
        return {p.relative_to(root): p.read_bytes() for p in root.rglob("*.md")}

    url = "/api/v1/" + path
    payload = {"title": "Draft", "content": "Before"}
    if path.startswith("knowledge"):
        payload["type"] = "article"
    before = snapshot()
    assert client.post(url, json={**payload, "project_id": "missing"}).status_code == 422
    assert snapshot() == before
    valid = client.post(url, json=payload).json()["data"]
    before = snapshot()
    assert client.put(url + "/" + valid["id"], json={
        "project_id": "missing", "title": "After"
    }).status_code == 422
    assert snapshot() == before
    assert client.get(url + "/" + valid["id"]).json()["data"]["title"] == "Draft"


def test_failed_milestone_never_commits(client, auth_headers, monkeypatch):
    monkeypatch.setattr(client._transport, "raise_server_exceptions", False)
    from app.services import file_batch
    client.headers.update(auth_headers)
    project = client.post("/api/v1/projects", json={"name": "atomic"}).json()["data"]
    path = "/api/v1/projects/" + project["id"]
    original = file_batch.persist

    def fail(target, data):
        if target.name == "milestones.md" and data:
            raise OSError("fault")
        original(target, data)

    monkeypatch.setattr(file_batch, "persist", fail)
    assert client.post(path + "/milestones", json={"title": "Atomic"}).status_code == 500
    assert not client.get(path).json()["data"]["milestones"]


def test_failed_report_edit_preserves_version(client, auth_headers, monkeypatch, isolated_env):
    monkeypatch.setattr(client._transport, "raise_server_exceptions", False)
    from app.repositories.report_repo import ReportRepo
    client.headers.update(auth_headers)
    original = client.post("/api/v1/reports/daily/generate", json={"date": "2026-12-15"}).json()["data"]
    path = isolated_env["worklog"] / original["file_path"]
    before = path.read_bytes()

    def fail(*args, **kwargs):
        raise OSError("fault")

    monkeypatch.setattr(ReportRepo, "update", fail)
    result = client.put("/api/v1/reports/daily/2026-12-15", json={"content": "not committed"})
    assert result.status_code == 500
    assert path.read_bytes() == before
    assert not list((isolated_env["worklog"] / "versions" / original["id"]).glob("*"))


def test_knowledge_history_and_rebuilt_links(client, auth_headers):
    client.headers.update(auth_headers)
    base = "/api/v1/knowledge/articles"
    original = client.post(base, json={"type": "article", "title": "Old", "content": "First"}).json()["data"]
    path = base + "/" + original["id"]
    client.put(path, json={"title": "New", "content": "[[Reference]]"}).raise_for_status()
    client.put(path, json={"reading_status": "read"}).raise_for_status()
    assert len(client.get(path + "/versions").json()["data"]["items"]) == 1
    old = client.get(path + "/versions?number=1").json()["data"]
    assert old["title"] == "Old" and old["content"].strip() == "First"
    assert client.get(path + "/versions?number=2").status_code == 404
    client.delete(path).raise_for_status()
    assert client.get(path + "/versions").status_code == 404
    with client.app.state.db.transaction() as conn:
        conn.execute("DELETE FROM wikilinks WHERE source_id=?", (original["id"],))
    client.post("/api/v1/trash/knowledge/" + original["id"] + "/restore").raise_for_status()
    assert client.get(path).json()["data"]["outgoing_links"][0]["target_title"] == "Reference"
    assert client.get(path + "/versions?number=1").json()["data"] == old
