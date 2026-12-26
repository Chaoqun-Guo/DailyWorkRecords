"""Offline integration tests for canonical Markdown, SQLite and workspace recovery."""
import signal
import subprocess
import sys
import httpx
import pytest

from app.exceptions import AppError
from app.services.attachment_service import AttachmentService
from app.services.backup_service import BackupService
from app.services.integrity_service import IntegrityService
from app.services.system_backup_service import SystemBackupService
from app.services.sync_service import SyncService
from app.services import file_batch
from app.utils.markdown_utils import parse_markdown, dump_markdown
from tests.test_attachment_tx import PNG

INIT = "/api/v1/system/initialize"
PROOF = {"confirm_text": "INIT", "admin_password": "test-pass-123"}
RECORDS = "/api/v1/records"


def test_preflight_and_recovery_archive(client, auth_headers, monkeypatch):
    def initialize(**proof):
        return client.post(INIT, headers=auth_headers, json={"resources": ["records", "backups", "system_prefs"], **proof})
    for params in ({}, {"admin_password": "test-pass-123"}, {"confirm_text": "INIT"}):
        denied = initialize(**params)
        assert denied.status_code == 422 and "test-pass-123" not in denied.text
    assert initialize(**PROOF).json()["data"]["recovery_point"] is None
    state = client.app.state
    keys = ["system:llm_config", "dashboard:modules", "plugins:nav_prefs"]
    with state.db.transaction() as c:
        c.executemany("INSERT OR REPLACE INTO app_config VALUES (?, '[]', 'now')", [(k,) for k in keys])
    r = client.post(RECORDS, headers=auth_headers, json={"content": "keep"}).json()["data"]
    path = state.settings.root_path / r["file_path"]
    with monkeypatch.context() as patch:
        def bad(*a, **kw):
            raise AppError("E-5003", "unverified", status_code=503)
        patch.setattr(SystemBackupService, "inspect_system_backup", bad)
        assert initialize(**PROOF).status_code == 503
        assert path.exists() and client.get(RECORDS + "/" + r["id"], headers=auth_headers).status_code == 200
    name = initialize(**PROOF).json()["data"]["recovery_point"]
    assert not path.exists()
    backups = SystemBackupService(state.db, state.settings)
    assert backups.inspect_system_backup(backups.read_system_backup(name)[1])["db_user_version"] == 1
    with state.db.read_conn() as c:
        assert not c.execute("SELECT key FROM app_config WHERE key IN (?,?,?)", keys).fetchall()


def test_rebuild_quarantine_and_explicit_proof(client, auth_headers):
    state = client.app.state
    project = client.post("/api/v1/projects", headers=auth_headers,
                          json={"name": "Gone", "slug": "gone"}).json()["data"]
    pid = project["id"]
    r = client.post(RECORDS, headers=auth_headers, json={"content": "keep", "project_id": pid}).json()["data"]
    path = state.settings.root_path / r["file_path"]
    original = path.read_bytes()
    assert client.delete("/api/v1/projects/" + pid, headers=auth_headers).status_code == 200
    other = state.settings.root_path / "projects/gone"
    other.mkdir()
    assert client.post(f"/api/v1/trash/project/{pid}/restore", headers=auth_headers).status_code == 409
    assert client.delete(f"/api/v1/trash/project/{pid}/permanent", headers=auth_headers).status_code == 200
    assert not parse_markdown(path.read_text())[0].get("project_id")
    other.rmdir()
    path.write_bytes(original)
    svc = BackupService(state.db, state.settings)
    res = client.post("/api/v1/backup/rebuild-index", headers=auth_headers)
    assert res.status_code == 409
    assert res.json()["data"]["dangling_relations"] == [dict(entity_type="record", entity_id=r["id"],
        file_path=r["file_path"], fk_field="project_id", missing_ref_id=pid)]
    assert not IntegrityService(state.db, state.settings).check_strict()["is_consistent"]
    assert path.read_bytes() == original
    res = svc.rebuild_index(repair_proven_dangling_fks=True)
    assert res["rebuilt"] and res["repaired"] and res["recovery_point"]
    assert not parse_markdown(path.read_text())[0].get("project_id")
    unproven = original.replace(pid.encode(), b"unknown")
    path.write_bytes(unproven)
    assert not svc.rebuild_index(repair_proven_dangling_fks=True)["repaired"]
    assert path.read_bytes() == unproven


def test_tags_attachment_delta_and_cleanup(client, auth_headers, monkeypatch):
    state = client.app.state
    uploader = AttachmentService(state.db, state.settings)
    att = uploader.upload("original.png", "image/png", PNG)
    r = client.post(RECORDS, headers=auth_headers, json={"content": "v1", "tags": ["one", "two"],
                    "attachments": [att["id"]]}).json()["data"]
    rid = r["id"]
    art = client.post("/api/v1/knowledge/articles", headers=auth_headers,
                      json={"type": "memory", "title": "memo", "content": "body", "tags": ["one"]}).json()["data"]
    files = [state.settings.root_path / obj["file_path"] for obj in (r, art)]
    tags = "/api/v1/knowledge/tags"
    ids = {row["name"]: row["id"] for row in client.get(tags, headers=auth_headers).json()["data"]["items"]}
    url = f"{tags}/{ids['one']}"
    before = [p.read_bytes() for p in files]
    with monkeypatch.context() as patch:
        persist = file_batch.persist
        def fail(path, data):
            if path == files[1]:
                raise AppError("E-5001", "failure", status_code=500)
            persist(path, data)
        patch.setattr(file_batch, "persist", fail)
        assert client.put(url, headers=auth_headers, json={"name": "three"}).status_code == 500
    assert [p.read_bytes() for p in files] == before
    assert client.put(url, headers=auth_headers, json={"name": "three"}).status_code == 200
    assert all("three" in parse_markdown(p.read_text())[0]["tags"] for p in files)
    assert client.delete(url + "?merge_into_id=" + str(ids["two"]), headers=auth_headers).status_code == 200
    assert all(parse_markdown(p.read_text())[0]["tags"] == ["two"] for p in files)
    changed = client.put(RECORDS + "/" + rid, headers=auth_headers, json={"content": "v2", "attachments": []})
    assert changed.status_code == 200 and changed.json()["data"]["attachments"] == []
    meta, _ = parse_markdown(files[0].read_text())
    files[0].write_text(dump_markdown(meta, "inline " + att["url"]))
    svc = BackupService(state.db, state.settings)
    assert svc.rebuild_index()["rebuilt"]
    with state.db.read_conn() as c:
        row = c.execute("SELECT record_id, original_name, created_at FROM attachments").fetchone()
        assert tuple(row) == (rid, "original.png", att["created_at"])
        assert not c.execute("SELECT * FROM record_relations").fetchall()
    assert client.post("/api/v1/shares", headers=auth_headers,
                       json={"entity_type": "record", "entity_id": rid}).is_success
    assert client.delete(RECORDS + "/" + rid, headers=auth_headers).status_code == 200
    versions = state.settings.root_path / "versions" / rid
    assert versions.exists() and svc.cleanup_trash(0)["removed"] == 1
    assert not versions.exists()
    with state.db.read_conn() as c:
        assert not c.execute("SELECT * FROM share_links WHERE entity_id=?", (rid,)).fetchall()


def test_sync_batch_undo_and_hash(client, monkeypatch):
    state = client.app.state
    sync = SyncService(state.db, state.settings)
    monkeypatch.setattr(sync, "_require_webdav_enabled", lambda: "https://fixture.invalid/")
    data = b"---\nid: example\ntitle: Example\n---\n\nhello"
    remote = {"records/2026-12-01/example.md": {"etag": "a", "size": len(data), "sha256": "wrong"}}
    monkeypatch.setattr(sync, "_list_remote_files", lambda: remote)
    monkeypatch.setattr(httpx.Client, "get", lambda *a: httpx.Response(200, content=data))
    path = state.settings.root_path / next(iter(remote))
    with pytest.raises(AppError):
        sync.pull_merge()
    assert not path.exists()
    remote[next(iter(remote))]["sha256"] = file_batch.sha(data)
    with monkeypatch.context() as patch:
        patch.setattr(BackupService, "rebuild_index", lambda *a, **kw: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            sync.pull_merge()
    assert not sync._manifest_path().exists() and not path.exists()
    assert sync.pull_merge()["pulled"] == 1
    remote[next(iter(remote))]["etag"] = "changed"
    assert sync.pull_merge()["unchanged"] == 1
    assert not list(path.parent.glob("*.conflict-*"))


@pytest.mark.parametrize("committed", [False, True])
def test_file_journal_process_restart(client, committed):
    from fastapi.testclient import TestClient
    from app.main import create_app
    script = """
import os, signal, sys
from app.config import get_settings
from app.database import Database
from app.services.file_batch import FileBatch, mutation
s=get_settings()
assert str(s.data_path)==sys.argv[1]
db=Database(s.db_path)
def crash(*a):
    os.kill(os.getpid(), signal.SIGKILL)
with mutation(FileBatch(db, s), "test") as batch:
    committed = sys.argv[2]=="True"
    if committed:
        batch.recover=crash
    with batch.transaction(after_apply=None if committed else crash):
        batch.put("inbox/example.md", b"after")
"""
    settings = client.app.state.settings
    path = settings.root_path / "inbox/example.md"
    path.write_bytes(b"before")
    child = subprocess.run([sys.executable, "-B", "-c", script, str(settings.data_path), str(committed)],
                           timeout=15)
    assert child.returncode == -signal.SIGKILL
    with TestClient(create_app(settings)) as restarted:
        assert not restarted.app.state.maintenance_gate.is_recovery_locked()
        assert path.read_bytes() == (b"after" if committed else b"before")
        assert not (settings.logs_path / "files-pending.json").exists()


def test_project_reports_move_rebuild_restore_and_purge(client, auth_headers):
    state = client.app.state
    pid = client.post("/api/v1/projects", headers=auth_headers,
                      json={"name": "Move", "slug": "move"}).json()["data"]["id"]
    assert client.post(f"/api/v1/reports/project/{pid}/generate", headers=auth_headers).is_success
    path = state.settings.root_path / "projects/move/summaries/latest-summary.md"
    content = path.read_bytes()
    for restore in (True, False):
        assert client.delete(f"/api/v1/projects/{pid}", headers=auth_headers).is_success
        assert not path.exists()
        for rebuild in (False, True):
            if rebuild:
                assert BackupService(state.db, state.settings).rebuild_index()["reports"] == 1
            with state.db.read_conn() as c:
                rel = c.execute("SELECT file_path FROM report_metadata WHERE project_id=?", (pid,)).fetchone()[0]
            assert rel.startswith("trash/") and (state.settings.root_path / rel).read_bytes() == content
            assert IntegrityService(state.db, state.settings).check_strict()["is_consistent"]
        if restore:
            assert client.post(f"/api/v1/trash/project/{pid}/restore", headers=auth_headers).is_success
            assert path.read_bytes() == content
        else:
            assert client.delete(f"/api/v1/trash/project/{pid}/permanent", headers=auth_headers).is_success
            with state.db.read_conn() as c:
                assert not c.execute("SELECT * FROM report_metadata").fetchall()
                assert not c.execute("SELECT * FROM reports_fts").fetchall()


def test_corrupt_file_journal_freezes_restart(client, auth_headers):
    from fastapi.testclient import TestClient
    from app.main import create_app
    settings = client.app.state.settings
    marker = settings.logs_path / "files-pending.json"
    marker.write_text('{"tx":')
    with TestClient(create_app(settings)) as restarted:
        assert restarted.app.state.maintenance_gate.is_recovery_locked()
        response = restarted.post(RECORDS, headers=auth_headers, json={"content": "blocked"})
        assert response.status_code == 503 and response.json()["code"] == "E-5003"
        assert marker.read_text() == '{"tx":'


def test_legacy_relations_survive_rebuild(client, auth_headers):
    state = client.app.state
    rid = client.post(RECORDS, headers=auth_headers, json={"content": "source"}).json()["data"]["id"]
    tid = client.post("/api/v1/tasks", headers=auth_headers, json={"title": "target"}).json()["data"]["id"]
    original = (904, rid, "task", tid, "2025-03-01")
    with state.db.transaction() as db:
        db.execute("INSERT INTO record_relations VALUES (?,?,?,?,?)", original)
    service = BackupService(state.db, state.settings)
    for _ in range(2):
        assert service.rebuild_index()["rebuilt"]
        with state.db.read_conn() as db:
            assert [tuple(x) for x in db.execute("SELECT * FROM record_relations")] == [original]
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
