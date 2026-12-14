"""Real SQLite and Markdown, isolated child termination at each write-ahead gap."""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys

import pytest

from app.config import get_settings
from app.database import Database
from app.exceptions import AppError
from app.repositories.attachment_repo import AttachmentRepo
from app.schemas.record import RecordCreate
from app.services.attachment_service import AttachmentService
from app.services.attachment_tx_service import AttachmentTxService
from app.services.record_service import RecordService
from app.services.sync_service import SyncService
from app.utils.markdown_utils import parse_markdown

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 16
HISTORY = [(f"legacy-{i}", f"原始-{i}.jpg", f"unknown-{i}") for i in range(14)]


@pytest.fixture
def sample(isolated_env):
    settings = get_settings()
    db = Database(settings.db_path)
    db.init_schema()
    service = AttachmentService(db, settings)
    att = service.upload("原始.png", "image/png", PNG)
    rec = RecordService(db, settings).create_record(RecordCreate(
        title="测试", content="原正文", attachments=[att["id"]]))
    md = settings.root_path / rec["file_path"]
    before = md.read_bytes().replace(b"\n", b"\r\n")
    md.write_bytes(before)
    with db.transaction() as conn:
        for key, name, stamp in HISTORY:
            AttachmentRepo.insert(conn, dict(id=key, original_name=name, created_at=stamp,
                                             file_path=f"attachments/{key}.jpg", stored_name=f"{key}.jpg",
                                             mime_type="image/jpeg", size_bytes=0))
        row = AttachmentRepo.get_by_id(conn, att["id"])
    orig = settings.root_path / att["file_path"]
    temp = orig.with_name(f".deleting-{att['id']}.tmp")
    return AttachmentTxService(db, settings), row, md, before, orig, temp


def _verify(sample, deleted):
    svc, row, md, before, orig, temp = sample
    assert not temp.exists()
    if deleted:
        assert not orig.exists()
        after = md.read_bytes()
        assert parse_markdown(after.decode())[0]["attachments"] == []
        assert after.endswith("原正文\r\n".encode())
    else:
        assert orig.read_bytes() == PNG
        assert md.read_bytes() == before
    with svc.db.read_conn() as conn:
        assert AttachmentRepo.get_by_id(conn, row["id"]) == (None if deleted else row)
        history = conn.execute("SELECT id, original_name, created_at FROM attachments WHERE id LIKE 'legacy-%'")
        assert sorted(map(tuple, history)) == sorted(HISTORY)
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    assert not list(svc.directory.glob("*.json"))
    assert not svc.gate.is_recovery_locked()


CHILD = """
import os, signal, sys
from pathlib import Path
from app.config import get_settings
from app.database import Database
from app.services.attachment_service import AttachmentService
from app.services.attachment_tx_service import AttachmentTxService
from app.repositories.attachment_repo import AttachmentRepo
settings = get_settings()
db_path, root, att_id, window = sys.argv[1:]
assert settings.db_path == Path(db_path) and settings.root_path == Path(root)
assert settings.db_path.is_file() and not settings.sync_enabled
def die():
    os.kill(os.getpid(), signal.SIGKILL)
persist = AttachmentTxService._persist
def stop(self, tx, state):
    if state == window:
        die()
    persist(self, tx, state)
AttachmentTxService._persist = stop
if window == 'SQL_UNCOMMITTED':
    delete = AttachmentRepo.delete
    def pending(conn, key):
        delete(conn, key)
        assert AttachmentRepo.get_by_id(conn, key) is None
        die()
    AttachmentRepo.delete = staticmethod(pending)
AttachmentService(Database(settings.db_path), settings).delete_attachment(att_id)
"""


def _kill(sample, window):
    svc, row, md, before, orig, temp = sample
    result = subprocess.run([sys.executable, "-B", "-c", CHILD, str(svc.db.db_path),
                             str(svc.root), row["id"], window], timeout=20)
    assert result.returncode == -signal.SIGKILL
    path, = svc.directory.glob("*.json")
    tx = json.loads(path.read_bytes())
    assert tx["row"] == row and tx["md_original_content"].encode() == before
    assert not orig.exists()
    if window == "COMPLETED":
        assert not temp.exists()
    else:
        assert temp.read_bytes() == PNG
    assert (md.read_bytes() == before) == (window == "FILE_STAGED")
    return tx


@pytest.mark.parametrize("window,state,deleted", [
    ("FILE_STAGED", "FILE_STAGE_INTENT", False),
    ("MARKDOWN_UPDATED", "MARKDOWN_UPDATE_INTENT", False),
    ("SQL_UNCOMMITTED", "DB_COMMIT_INTENT", False),
    ("DB_COMMITTED", "DB_COMMIT_INTENT", True),
    ("COMPLETED", "DB_COMMITTED", True),
])
def test_sigkill(sample, window, state, deleted):
    svc, row, *_ = sample
    tx = _kill(sample, window)
    assert tx["state"] == state
    with svc.db.read_conn() as conn:
        assert AttachmentRepo.get_by_id(conn, row["id"]) == (None if deleted else row)
    result = svc.recover_on_startup()
    assert result["status"] == ("completed" if deleted else "rolled_back")
    assert result["recovered_tx_id"] == tx["tx_id"]
    assert svc.recover_on_startup()["status"] == "clean"
    _verify(sample, deleted)


@pytest.mark.parametrize("fault", ["missing", "both", "content", "row", "markdown", "query", "journal", "restore"])
def test_unconfirmed_freezes_and_never_reconstructs(sample, fault, monkeypatch):
    svc, row, md, before, orig, temp = sample
    _kill(sample, "SQL_UNCOMMITTED")

    def denied(*args):
        raise OSError("simulated I/O fault")

    if fault == "missing":
        temp.unlink()
    elif fault == "both":
        orig.write_bytes(PNG)
    elif fault == "content":
        temp.write_bytes(b"unexpected")
    elif fault == "markdown":
        md.write_text("independent edit")
    elif fault == "row":
        with svc.db.transaction() as conn:
            conn.execute("UPDATE attachments SET created_at='changed' WHERE id=?", (row["id"],))
    elif fault == "query":
        monkeypatch.setattr(AttachmentRepo, "get_by_id", denied)
    elif fault == "journal":
        next(svc.directory.glob("*.json")).write_text("{")
    elif fault == "restore":
        monkeypatch.setattr("app.services.attachment_tx_service.atomic_write_text", denied)
    disk = {p: p.read_bytes() if p.exists() else None for p in (orig, temp, md)}
    assert svc.recover_on_startup()["recovery_locked"]
    assert (svc.settings.data_path / "import_tx/RECOVERY_REQUIRED.lock").is_file()
    assert list(svc.directory.glob("*.json"))
    assert svc.recover_on_startup()["recovery_locked"]
    assert disk == {p: p.read_bytes() if p.exists() else None for p in (orig, temp, md)}
    with pytest.raises(AppError) as error, svc.db.transaction():
        pytest.fail("unexpected admission")
    assert error.value.status_code == 503 and error.value.code == "E-5003"


@pytest.mark.parametrize("window", ["FILE_STAGE_INTENT", "FILE_STAGED", "MARKDOWN_UPDATE_INTENT",
                                    "MARKDOWN_UPDATED", "DB_COMMIT_INTENT", "DB_COMMITTED"])
def test_exception_and_durable_order(sample, window, monkeypatch):
    svc, row, *_ = sample
    trace, states = [], []
    replace, fsync, persist = os.replace, os.fsync, svc._persist

    def record_replace(src, dst):
        if dst.parent == svc.directory:
            assert src.parent == dst.parent and ".tmp." in src.name
            trace.append("replace")
        replace(src, dst)

    def record_sync(fd):
        fsync(fd)
        trace.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")

    def inject(tx, state):
        if state == window and not getattr(inject, "raised", False):
            inject.raised = True
            raise OSError("injected")
        persist(tx, state)
        assert trace[-3:] == ["file", "replace", "dir"]
        states.append(state)

    monkeypatch.setattr(os, "replace", record_replace)
    monkeypatch.setattr(os, "fsync", record_sync)
    monkeypatch.setattr(svc, "_persist", inject)
    if window == "DB_COMMITTED":
        svc.delete(row["id"])
        assert states == ["PREPARED", "FILE_STAGE_INTENT", "FILE_STAGED", "MARKDOWN_UPDATE_INTENT",
                          "MARKDOWN_UPDATED", "DB_COMMIT_INTENT", "DB_COMMITTED", "COMPLETED"]
    else:
        with pytest.raises(AppError) as error:
            svc.delete(row["id"])
        assert error.value.status_code == 500 and states[-1] == "ROLLBACK_REQUIRED"
    _verify(sample, window == "DB_COMMITTED")


def test_l2_exclusion_and_body_reference(sample):
    svc, row, md, before, *_ = sample
    with SyncService(svc.db, svc.settings)._sync_lock("other"), pytest.raises(AppError) as busy:
        svc.delete(row["id"])
    assert busy.value.status_code == 409
    md.write_bytes(before + f"![图](/api/v1/attachments/{row['id']})".encode())
    with pytest.raises(AppError) as linked:
        svc.delete(row["id"])
    assert linked.value.status_code == 409
    assert md.read_bytes().startswith(before)
    md.write_bytes(before)
    _verify(sample, False)


def test_missing_journal_blocks_http_startup_writes(sample):
    from fastapi.testclient import TestClient
    from app.main import create_app

    svc, row, *_ = sample
    _kill(sample, "FILE_STAGED")
    next(svc.directory.glob("*.json")).unlink()
    with TestClient(create_app(svc.settings)) as client:
        assert client.app.state.startup_recovery["recovery_locked"]
        response = client.delete(f"/api/v1/attachments/{row['id']}")
        assert response.status_code == 503 and response.json()["code"] == "E-5003"


def test_bound_http_delete_preserves_other_binding(client, auth_headers, isolated_env):
    ids = []
    for filename in ("one.png", "two.png"):
        response = client.post("/api/v1/attachments/upload", headers=auth_headers,
                               files={"file": (filename, PNG, "image/png")})
        assert response.status_code == 201
        ids.append(response.json()["data"]["id"])
    response = client.post("/api/v1/records", headers=auth_headers, json={"attachments": ids, "content": "正文"})
    assert response.status_code == 201
    record = response.json()["data"]
    assert client.delete(f"/api/v1/attachments/{ids[0]}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/attachments/{ids[0]}", headers=auth_headers).status_code == 404
    live = client.get(f"/api/v1/records/{record['id']}", headers=auth_headers).json()["data"]
    assert [a["id"] for a in live["attachments"]] == ids[1:]
    meta, body = parse_markdown((isolated_env["worklog"] / record["file_path"]).read_text())
    assert meta["attachments"] == ids[1:] and body == "正文"
