"""Regression cases from the cross-resource audit. Synthetic workspaces only."""
import os
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.exceptions import AppError
from app.main import create_app
from app.repositories.notification_repo import NotificationRepo
from app.services.backup_service import BackupService
from tests.test_system_init import _reset, _selection

pytestmark = pytest.mark.integration
API = "/api/v1/"


def login(client):
    token = client.post(API + "auth/login", json={"password": "test-pass-123"}).json()["data"]["access_token"]
    client.headers.update({"Authorization": "Bearer " + token})


def strict(client):
    return client.get(API + "system/integrity-check?strict=true").json()["data"]


@pytest.mark.parametrize("scheduled", [True, False])
def test_repetitive_content_survives_rotation(client, auth_headers, scheduled):
    client.headers.update(auth_headers)
    svc = BackupService(client.app.state.db, client.app.state.settings)
    svc.update_backup_schedule(scheduled, "00:00", 1)
    assert client.post(API + "records", json={"content": "before"}).is_success
    old = svc.create_local_backup()["filename"]
    body = "Cache update complete, no changes detected.\n" * 2000
    record = client.post(API + "records", json={"content": body}).json()["data"]
    if scheduled:
        name = svc.run_scheduled_backup(datetime(2026, 12, 27, 12))["backup"]["filename"]
    else:
        name = client.post(API + "backup/archives").json()["data"]["filename"]
    assert [r["filename"] for r in svc.list_local_backups()] == [name] and old != name
    url = API + "records/" + record["id"]
    for route in ("backup/archives/" + name + "/restore", "backup/import"):
        files = None
        if route == "backup/import":
            data = client.post(API + "backup/export").content
            files = {"file": ("worklog.zip", data, "application/zip")}
        assert client.put(url, json={"content": "after"}).is_success
        result = client.post(API + route + "?mode=merge", files=files)
        assert result.is_success, result.text
        assert client.get(url).json()["data"]["content"].strip() == body.strip()
        assert strict(client)["is_consistent"]
    # Multiple versions of the same record are valid distinct snapshots.
    assert client.post(API + "backup/export").status_code == 200


def test_manual_retention_stops_before_deletion(client, auth_headers, isolated_env, monkeypatch):
    client.headers.update(auth_headers)
    state = client.app.state
    svc = BackupService(state.db, state.settings)
    assert client.post(API + "records", json={"content": "retain"}).is_success
    originals = [svc.create_local_backup()["filename"] for _ in range(2)]
    with state.db.transaction() as conn:
        NotificationRepo.set_config_values(conn, {"auto_backup_keep": "0"}, "2026-12-27")
    assert client.post(API + "backup/archives").status_code == 409
    assert {i["filename"] for i in svc.list_local_backups()} == set(originals)
    svc.update_backup_schedule(False, "03:00", 1)
    path = isolated_env["data"] / "backups" / originals[0]
    future = time.time() + 7200
    os.utime(path, (future, future))
    assert client.post(API + "backup/archives").status_code == 409
    assert len(svc.list_local_backups()) == 3
    os.utime(path, (1, 1))
    with monkeypatch.context() as patch:
        patch.setattr(svc, "write_zip", lambda stream: stream.write(b"invalid"))
        with pytest.raises(AppError):
            svc.create_local_backup()
    assert set(originals) <= {i["filename"] for i in svc.list_local_backups()}
    assert len(svc.list_local_backups()) == 3


@pytest.mark.parametrize("case", ["disk", "plugins", "interrupted"])
def test_initialization_freezes_across_restart(case, isolated_env, monkeypatch):
    import app.plugins.reset as reset
    import app.services.system_init_service as init
    from app.services.file_batch import FileBatch
    from app.utils.file_utils import atomic_write_json

    with TestClient(create_app()) as client:
        login(client)
        state = client.app.state
        record = client.post(API + "records", json={"content": "before"}).json()["data"]
        marker = FileBatch(state.db, state.settings).marker
        if case == "interrupted":
            # A process died after persisting intent, without entering exception handling.
            atomic_write_json(marker, {"operation": "system.initialize", "snapshot_filename": None})
        else:
            selection = ["records"]

            def fail(*args, **kwargs):
                raise OSError("fixture failure")

            if case == "disk":
                monkeypatch.setattr(init, "_clear_dir_contents", fail)
            else:
                scope = _selection(client, {}, "pdf-toolkit", "rss-digest")
                selection.append(scope)
                apply = reset.Plan.apply

                def fail_second(plan):
                    if plan.root.name == scope["targets"][-1]["id"]:
                        fail()
                    return apply(plan)

                monkeypatch.setattr(reset.Plan, "apply", fail_second)
            assert _reset(client, {}, *selection).status_code == 503
            assert marker.exists()
            with state.db.read_conn() as conn:
                assert conn.execute("SELECT id FROM records WHERE id=?", (record["id"],)).fetchone()
            assert client.post(API + "tasks", json={"title": "blocked"}).status_code == 503
    with TestClient(create_app()) as restarted:
        login(restarted)
        status = restarted.get(API + "system/recovery/status").json()["data"]
        assert status["recovery_locked"] and marker.exists()
        if case != "interrupted":
            assert status["lock_info"]["snapshot_filename"].endswith(".dwrbackup")
        assert restarted.post(API + "tasks", json={"title": "blocked"}).status_code == 503
        assert restarted.post(API + "system/recovery/unlock").status_code >= 400
        assert marker.exists()


def upload(client):
    return client.post(API + "attachments/upload", files={"file": ("audit.txt", b"synthetic", "text/plain")}).json()["data"]


@pytest.mark.parametrize("kind,route", [("task", "tasks"), ("problem", "problems"), ("knowledge", "knowledge/articles")])
def test_unselected_attachment_consumers(client, auth_headers, kind, route):
    client.headers.update(auth_headers)
    uploaded = upload(client)
    url = uploaded["url"]
    record = client.post(API + "records", json={
        "title": "source", "source": "inbox", "content": f"[note]({url})", "attachments": [uploaded["id"]],
    }).json()["data"]
    result = client.post(API + "records/" + record["id"] + "/convert", json={"target": kind})
    target = result.json()["data"]["target"]["id"]
    assert strict(client)["is_consistent"]
    response = _reset(client, {}, "records")
    assert response.status_code == 200, response.text
    assert response.json()["data"]["integrity"]["error_categories"] == []
    assert url in client.get(API + route + "/" + target).text
    assert client.get(url).content == b"synthetic"
    assert strict(client)["is_consistent"]


@pytest.mark.parametrize("resources", [("records",), ("records", "trash")])
def test_unbound_upload_without_active_record(client, auth_headers, isolated_env, resources):
    client.headers.update(auth_headers)
    item = upload(client)
    preview = client.get(API + "system/initialize/preview").json()["data"]["resources"]
    records = next(item for item in preview if item["id"] == "records")
    assert records["count"] == 0 and "1 个未绑定上传" in records["description"]
    assert _reset(client, {}, *resources).is_success
    assert not (isolated_env["worklog"] / item["file_path"]).exists()
    assert client.get(item["url"]).status_code == 404
    with client.app.state.db.read_conn() as conn:
        assert not conn.execute("SELECT id FROM attachments").fetchall()
    assert strict(client)["is_consistent"]


def test_cleanup_trash_removes_only_deleted_shares(client, auth_headers):
    client.headers.update(auth_headers)
    records = [client.post(API + "records", json={"content": name}).json()["data"]["id"]
               for name in ("remove", "keep")]
    shares = [client.post(API + "shares", json={"entity_type": "record", "entity_id": item}).json()["data"]
              for item in records]
    assert client.delete(API + "records/" + records[0]).is_success
    assert _reset(client, {}, "trash").is_success
    items = client.get(API + "shares?status=active").json()["data"]["items"]
    assert [item["id"] for item in items] == [shares[1]["id"]]
    assert client.get(API + "public/shares/" + shares[0]["share_code"]).status_code == 404


@pytest.mark.parametrize("action", ["organize", "assign_project", "add_tags", "delete", "restore"])
def test_batch_all_or_nothing(action, client, auth_headers, isolated_env):
    client.headers.update(auth_headers)
    project = client.post(API + "projects", json={"name": "Batch"}).json()["data"]["id"]
    ids = [client.post(API + "records", json={"source": "inbox", "content": name, "tags": ["keep"]})
           .json()["data"]["id"] for name in ("first", "stale", "last")]
    stale = ids[1]
    for rid in ids:
        if (rid == stale) != (action == "restore"):
            assert client.delete(API + "records/" + rid).is_success
    root = isolated_env["worklog"]

    def snapshot():
        return {p: p.read_bytes() for p in root.rglob("*.md")}

    before = snapshot()
    payload = {"action": action, "ids": ids, "payload": {"project_id": project, "tags": ["new"]}}
    response = client.post(API + "records/batch", json=payload)
    assert response.status_code in (400, 404)
    assert snapshot() == before
    first = API + "records/" + ids[0]
    if action == "restore":
        assert client.get(first).status_code == 404
    else:
        row = client.get(first).json()["data"]
        assert row["status"] == "inbox" and row["tags"] == ["keep"] and not row["project_id"]
    assert strict(client)["is_consistent"]
    payload["ids"] = ids[::2]
    assert client.post(API + "records/batch", json=payload).json()["data"]["affected"] == 2
    if action == "organize":
        row = client.get(first).json()["data"]
        assert row["status"] == "organized" and set(row["tags"]) == {"keep", "new"}
        assert row["project_id"] == project
    assert strict(client)["is_consistent"]


def test_empty_snapshot_cannot_prune_or_replace_content(client, auth_headers):
    client.headers.update(auth_headers)
    svc = BackupService(client.app.state.db, client.app.state.settings)
    svc.update_backup_schedule(False, "00:00", 1)
    empty = client.post(API + "backup/export")
    assert empty.is_success
    record = client.post(API + "records", json={"content": "retain"}).json()["data"]
    old = svc.create_local_backup()["filename"]
    response = client.post(API + "backup/import?mode=replace&confirm_replace=true",
                           files={"file": ("empty.zip", empty.content, "application/zip")})
    assert response.status_code == 409
    assert client.get(API + "records/" + record["id"]).is_success
    assert _reset(client, {}, "records").is_success
    with pytest.raises(AppError, match="空快照"):
        svc.create_local_backup()
    assert old in {item["filename"] for item in svc.list_local_backups()}


def test_batch_disk_failure_undo(client, auth_headers, monkeypatch, isolated_env):
    from app.services import file_batch

    client.headers.update(auth_headers)
    ids = [client.post(API + "records", json={"source": "inbox", "content": title}).json()["data"]["id"]
           for title in ("one", "two")]
    persist = file_batch.persist

    def fail(path, data):
        if path.name == ids[1] + ".md" and data is None:
            raise AppError("E-5003", "fixture disk error", 503)
        persist(path, data)

    monkeypatch.setattr(file_batch, "persist", fail)
    response = client.post(API + "records/batch", json={"action": "organize", "ids": ids, "payload": {"tags": ["tag"]}})
    assert response.status_code == 503
    for rid in ids:
        record = client.get(API + "records/" + rid).json()["data"]
        assert record["status"] == "inbox" and record["tags"] == []
        assert (isolated_env["worklog"] / record["file_path"]).is_file()
    assert strict(client)["is_consistent"]
    assert not (isolated_env["data"] / "logs/files-pending.json").exists()
