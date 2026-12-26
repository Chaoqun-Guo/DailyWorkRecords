import sqlite3
from pathlib import Path
from fastapi.testclient import TestClient


def test_create_inbox_and_classify_record(client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]):
    # Create inbox record (no title, source=inbox)
    res = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={
            "content": "临时想法：使用 #SQLite FTS5 做全文检索 [[架构约束]]",
            "source": "inbox",
            "status": "inbox",
        },
    )
    assert res.status_code == 201
    rec = res.json()["data"]
    rec_id = rec["id"]
    assert rec["status"] == "inbox"
    assert rec["file_path"] == f"inbox/{rec_id}.md"
    assert "SQLite" in rec["tags"]
    assert (isolated_env["worklog"] / rec["file_path"]).is_file()

    # Verify SQLite records table does NOT store content (Constraint B-1/B-4)
    conn = sqlite3.connect(str(isolated_env["data"] / "worklog.db"))
    cols = [row[1] for row in conn.execute("PRAGMA table_info(records)").fetchall()]
    conn.close()
    assert "content" not in cols

    # Inbox list contains it
    inbox_list = client.get("/api/v1/records/inbox", headers=auth_headers)
    assert inbox_list.status_code == 200
    assert inbox_list.json()["data"]["total"] == 1

    # Classify moves file from inbox/ to records/{date}/
    cls_res = client.post(
        f"/api/v1/records/{rec_id}/classify",
        headers=auth_headers,
        json={"title": "FTS5 检索调研", "type": "idea", "tags": ["SQLite", "检索"]},
    )
    assert cls_res.status_code == 200
    cls_data = cls_res.json()["data"]
    assert cls_data["status"] == "organized"
    assert cls_data["file_path"].startswith("records/")
    assert not (isolated_env["worklog"] / f"inbox/{rec_id}.md").exists()
    assert (isolated_env["worklog"] / cls_data["file_path"]).is_file()


def test_backfill_versions_rollback_and_trash(client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]):
    res = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={
            "title": "补记记录",
            "content": "第一版正文",
            "type": "log",
            "record_date": "2026-10-15",
            "source": "backfill",
        },
    )
    assert res.status_code == 201
    rec_id = res.json()["data"]["id"]
    assert res.json()["data"]["file_path"] == f"records/2026-10-15/{rec_id}.md"

    # Update creates v1 snapshot
    upd = client.put(
        f"/api/v1/records/{rec_id}",
        headers=auth_headers,
        json={"title": "补记记录 v2", "content": "第二版正文"},
    )
    assert upd.status_code == 200
    assert upd.json()["data"]["content"] == "第二版正文"

    vers = client.get(f"/api/v1/records/{rec_id}/versions", headers=auth_headers)
    assert vers.status_code == 200
    assert len(vers.json()["data"]["items"]) == 1
    assert vers.json()["data"]["items"][0]["version_number"] == 1

    # Rollback to v1
    rb = client.post(f"/api/v1/records/{rec_id}/versions/1/rollback", headers=auth_headers)
    assert rb.status_code == 200
    assert rb.json()["data"]["content"] == "第一版正文"

    # Soft delete -> trash -> restore -> soft delete -> permanent delete
    d = client.delete(f"/api/v1/records/{rec_id}", headers=auth_headers)
    assert d.status_code == 200
    assert (isolated_env["worklog"] / "trash" / "records" / f"{rec_id}.md").is_file()

    trash = client.get("/api/v1/records/trash", headers=auth_headers)
    assert trash.json()["data"]["total"] == 1

    rest = client.post(f"/api/v1/records/{rec_id}/restore", headers=auth_headers)
    assert rest.status_code == 200
    assert (isolated_env["worklog"] / "records" / "2026-10-15" / f"{rec_id}.md").is_file()

    client.delete(f"/api/v1/records/{rec_id}", headers=auth_headers)
    perm = client.delete(f"/api/v1/records/{rec_id}/permanent", headers=auth_headers)
    assert perm.status_code == 200
    assert not (isolated_env["worklog"] / "trash" / "records" / f"{rec_id}.md").exists()


def test_batch_organize_and_delete(client: TestClient, auth_headers: dict[str, str]):
    ids = []
    for i in range(2):
        r = client.post(
            "/api/v1/records",
            headers=auth_headers,
            json={"content": f"Inbox item {i}", "source": "inbox", "status": "inbox"},
        )
        ids.append(r.json()["data"]["id"])

    b = client.post(
        "/api/v1/records/batch",
        headers=auth_headers,
        json={"ids": ids, "action": "add_tags", "payload": {"tags": ["批量标签"]}},
    )
    assert b.status_code == 200
    assert b.json()["data"]["affected"] == 2

    b2 = client.post(
        "/api/v1/records/batch",
        headers=auth_headers,
        json={"ids": ids, "action": "delete", "payload": {}},
    )
    assert b2.status_code == 200
    assert client.get("/api/v1/records/inbox", headers=auth_headers).json()["data"]["total"] == 0


def test_record_manual_link_and_unlink(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    art = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"type": "memory", "title": "记录关联目标知识", "content": "知识内容"},
    ).json()["data"]
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "联调记录A", "content": "初步联调结论", "record_date": "2026-12-06"},
    ).json()["data"]
    rec_id = rec["id"]

    # Reject self-link
    self_resp = client.post(
        f"/api/v1/records/{rec_id}/links",
        headers=auth_headers,
        json={"target_type": "record", "target_id": rec_id, "target_title": "联调记录A"},
    )
    assert self_resp.status_code == 400

    # Add manual link to knowledge article
    add_resp = client.post(
        f"/api/v1/records/{rec_id}/links",
        headers=auth_headers,
        json={"target_type": "knowledge", "target_id": art["id"], "target_title": art["title"]},
    )
    assert add_resp.status_code == 200
    d = add_resp.json()["data"]
    assert d["already_linked"] is False
    assert "[[记录关联目标知识]]" in d["record"]["content"]
    assert len(d["record"]["outgoing_links"]) == 1
    assert d["record"]["outgoing_links"][0]["target_id"] == art["id"]

    # Duplicate manual link is idempotent
    dup_resp = client.post(
        f"/api/v1/records/{rec_id}/links",
        headers=auth_headers,
        json={"target_type": "knowledge", "target_id": art["id"]},
    )
    assert dup_resp.status_code == 200
    assert dup_resp.json()["data"]["already_linked"] is True

    # Target knowledge article exposes backlink from record
    art_detail = client.get(f"/api/v1/knowledge/articles/{art['id']}", headers=auth_headers).json()["data"]
    assert any(b["source_type"] == "record" and b["source_id"] == rec_id for b in art_detail["backlinks"])

    # Remove manual link
    del_resp = client.delete(
        f"/api/v1/records/{rec_id}/links",
        params={"target_id": art["id"], "target_title": art["title"]},
        headers=auth_headers,
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["data"]["removed"] is True
    rec_after = client.get(f"/api/v1/records/{rec_id}", headers=auth_headers).json()["data"]
    assert rec_after["outgoing_links"] == []
    assert "[[记录关联目标知识]]" not in rec_after["content"]


def test_inbox_classification_preserves_omissions_and_rejects_replay(client, auth_headers):
    client.headers.update(auth_headers)
    project = client.post("/api/v1/projects", json={"name": "Inbox project"}).json()["data"]
    row = client.post("/api/v1/records", json={
        "title": "Draft", "status": "inbox", "tags": ["retained"], "project_id": project["id"]
    }).json()["data"]
    url = "/api/v1/records/" + row["id"]
    client.post("/api/v1/records/batch", json={
        "action": "add_tags", "ids": [row["id"]], "payload": {"tags": ["extra"]}
    }).raise_for_status()
    assert client.get(url).json()["data"]["status"] == "inbox"
    client.post(url + "/classify", json={"project_id": None, "type": "meeting"}).raise_for_status()
    saved = client.get(url).json()["data"]
    assert not saved["project_id"] and set(saved["tags"]) == {"retained", "extra"}
    assert saved["type"] == "meeting" and saved["status"] == "organized"
    assert client.post(url + "/classify", json={"title": "late"}).status_code == 409
    assert client.get(url).json()["data"]["title"] == "Draft"


def test_convert_inbox_targets(client, auth_headers, isolated_env, monkeypatch):
    from app.routers import entity_events

    events = []
    monkeypatch.setattr(entity_events, "emit_app_event",
                        lambda request, name, payload: events.append((name, payload)))
    base = "/api/v1/"
    client.headers.update(auth_headers)
    project = client.post(base + "projects", json={"name": "Inbox"}).json()["data"]["id"]
    for kind, route, field in [("task", "tasks", "description"), ("problem", "problems", "phenomenon"),
                               ("knowledge", "knowledge/articles", "content")]:
        attachment = client.post(base + "attachments/upload",
                                 files={"file": ("source.txt", b"keep", "text/plain")}).json()["data"]
        source = client.post(base + "records", json={
            "content": "Example #inbox", "source": "inbox", "project_id": project,
            "title": "Original", "attachments": [attachment["id"]],
        }).json()["data"]
        path = base + "records/" + source["id"]
        events.clear()
        response = client.post(path + "/convert", json={"target": kind, "title": " Converted "})
        assert response.status_code == 201, response.text
        result = response.json()["data"]
        target_id = result["target"]["id"]
        item_path = base + route + "/" + target_id
        target = client.get(item_path).json()["data"]
        record = client.get(path).json()["data"]
        assert record["conversion"] == {"type": kind, "id": target_id}
        assert record["status"] == "organized" and record["source"] == "inbox"
        assert record["title"] == "Original" and record["content"] == "Example #inbox"
        assert record["attachments"][0]["id"] == attachment["id"]
        assert record["tags"] == ["inbox"] and target["source_record_id"] == source["id"]
        assert target["project_id"] == record["project_id"] == project
        assert target["title"] == "Converted" and target[field] == record["content"]
        if kind == "knowledge":
            assert target["tags"] == ["inbox"] and target["type"] == "article"
        else:
            assert record[kind + "_id"] == target_id
            assert target["related_records"][0]["id"] == source["id"]
        root = isolated_env["worklog"]
        assert not (root / source["file_path"]).exists()
        assert target_id in (root / record["file_path"]).read_text()
        assert source["id"] in (root / target["file_path"]).read_text()
        assert client.post(path + "/convert", json={"target": "problem"}).status_code == 409
        assert [name for name, _ in events] == [kind + ".created", "record.updated"]
        assert events[0][1]["content"] == record["content"]
        assert client.put(item_path, json={"title": "Renamed"}).status_code == 200
        assert client.get(item_path).json()["data"]["source_record_id"] == source["id"]
        assert client.put(path, json={"content": "Edited", "status": "inbox"}).status_code == 200
        assert client.post(path + "/convert", json={"target": "task"}).status_code == 409
        assert client.get(path).json()["data"]["conversion"] == record["conversion"]


def test_convert_inbox_bounds_and_race(client, auth_headers):
    from concurrent.futures import ThreadPoolExecutor

    base = "/api/v1/records"
    data = {"target": "task"}
    assert client.post(base + "/missing/convert", json=data).status_code == 401
    client.headers.update(auth_headers)
    assert client.post(base + "/missing/convert", json=data).status_code == 404
    old = client.post("/api/v1/tasks", json={"title": "Existing"}).json()["data"]
    record = client.post(base, json={"source": "inbox", "content": "First line\nNext",
                                     "task_id": old["id"]}).json()["data"]
    path = base + "/" + record["id"]
    for bad in [{"target": "project"}, {**data, "title": "  "}, {**data, "status": "done"}]:
        assert client.post(path + "/convert", json=bad).status_code == 422
    with ThreadPoolExecutor(2) as pool:
        attempts = list(pool.map(lambda _: client.post(path + "/convert", json=data), range(2)))
    assert sorted(r.status_code for r in attempts) == [201, 409]
    created = next(r.json()["data"]["target"] for r in attempts if r.status_code == 201)
    assert created["title"] == "First line"
    assert client.get(path).json()["data"]["task_id"] == old["id"]
    assert client.get("/api/v1/tasks").json()["data"]["total"] == 2


def test_convert_inbox_file_rollback(client, auth_headers, monkeypatch, isolated_env):
    from app.services import file_batch

    client.headers.update(auth_headers)
    record = client.post("/api/v1/records", json={"content": "Retry", "source": "inbox"}).json()["data"]
    path = "/api/v1/records/" + record["id"] + "/convert"
    root = isolated_env["worklog"]
    before = (root / record["file_path"]).read_bytes()
    original = file_batch.persist
    failures = []

    def fail_move(target, data):
        if target.name == record["id"] + ".md" and "records" in target.parts and data:
            failures.append(target)
            raise OSError("injected move failure")
        original(target, data)

    with monkeypatch.context() as m:
        m.setattr(client._transport, "raise_server_exceptions", False)
        m.setattr(file_batch, "persist", fail_move)
        assert client.post(path, json={"target": "task"}).status_code == 500
    assert failures and not failures[0].exists()
    assert (root / record["file_path"]).read_bytes() == before
    assert not list((root / "tasks").glob("*.md"))
    with sqlite3.connect(isolated_env["data"] / "worklog.db") as conn:
        assert conn.execute("SELECT status FROM records WHERE id=?", (record["id"],)).fetchone() == ("inbox",)
        for table in ("tasks", "tasks_fts"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
    assert client.post(path, json={"target": "task"}).status_code == 201


def test_conversion_rebuild_and_trash(client, auth_headers):
    client.headers.update(auth_headers)
    base = "/api/v1/"
    content = "PreserveInboxToken\n## 原因分析\nUnconfirmed\n## 解决方案\nTBD"
    paths = []
    for kind, route in [("problem", "problems"), ("knowledge", "knowledge/articles"), ("task", "tasks")]:
        source = client.post(base + "records", json={"source": "inbox", "content": content}).json()["data"]
        path = base + "records/" + source["id"]
        target = client.post(path + "/convert", json={"target": kind}).json()["data"]["target"]
        paths.append((kind, path, base + route + "/" + target["id"], target["id"]))

    assert client.post(base + "backup/rebuild-index").status_code == 200
    assert client.get(base + "search?q=PreserveInboxToken").json()["data"]["total"] >= 3
    for kind, path, item, target_id in paths:
        record = client.get(path).json()["data"]
        target = client.get(item).json()["data"]
        assert record["content"] == content and record["conversion"]["id"] == target_id
        assert record["conversion_available"] and target["source_record_id"] == record["id"]
        if kind == "problem":
            assert "TBD" in target["phenomenon"] and not target["root_cause"] and not target["solution"]
        assert client.delete(item).status_code == 200
        assert client.get(path).json()["data"]["conversion_available"] is False
        assert client.post(path + "/convert", json={"target": kind}).status_code == 409
        assert client.post(base + f"trash/{kind}/{target_id}/restore").status_code == 200
        assert client.get(path).json()["data"]["conversion_available"] is True
        assert client.delete(path).status_code == 200
        assert client.get(item).json()["data"]["source_record_available"] is False
        assert client.post(path + "/restore").status_code == 200
        assert client.get(item).json()["data"]["source_record_available"] is True
        assert client.post(path + "/convert", json={"target": "task"}).status_code == 409
