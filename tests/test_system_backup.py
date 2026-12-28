"""Automated tests for encrypted full-system backup, verification, and isolated restore (Phase 2.0.1)."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import tarfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, reset_settings_cache
from app.database import Database
from app.exceptions import AppError
from app.services import system_backup_service as sbs_mod
from app.services.system_backup_service import (
    HEADER_STRUCT,
    SYSTEM_BACKUP_FORMAT_VERSION,
    SystemBackupService,
    decrypt_system_payload,
    encrypt_system_payload,
)

TEST_BACKUP_KEY = "Strong-Test-Backup-Passphrase-2026!"


def _make_settings(worklog_dir: Path, data_dir: Path) -> Settings:
    return Settings(
        _env_file=None,
        WORKLOG_ROOT=str(worklog_dir),
        WORKLOG_DATA_DIR=str(data_dir),
        TZ="Asia/Shanghai",
        WORKLOG_SECRET_KEY="test-secret-key-at-least-32-characters-long",
        WORKLOG_ADMIN_PASSWORD="test-pass-123",
    )


def _seed_rich_state(client: TestClient, auth_headers: dict[str, str], data_dir: Path) -> dict[str, Any]:
    # 1. Create record & knowledge article & tag
    rec_resp = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={
            "title": "System Backup Verification Record",
            "content": "Backup target [[Backup Knowledge]]",
            "type": "note",
            "tags": ["灾备测试"],
        },
    )
    assert rec_resp.status_code == 201
    rec = rec_resp.json()["data"]

    know_resp = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={
            "title": "Backup Knowledge",
            "content": "Critical knowledge body",
            "category": "tech",
            "tags": ["灾备测试"],
        },
    )
    assert know_resp.status_code == 201
    know = know_resp.json()["data"]

    # 2. Upload an attachment with distinct original_name
    att_resp = client.post(
        "/api/v1/attachments/upload",
        headers=auth_headers,
        files={"file": ("quarterly-audit-report.txt", b"attachment binary payload", "text/plain")},
    )
    assert att_resp.status_code == 201
    att = att_resp.json()["data"]

    # 3. Create API token, share link, notification channel & plugin data file
    tok_resp = client.post(
        "/api/v1/tokens",
        headers=auth_headers,
        json={"name": "backup-ci-token", "scopes": ["ingest:write"]},
    )
    assert tok_resp.status_code == 201

    share_resp = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "knowledge", "entity_id": know["id"], "title": "Shared Guide"},
    )
    assert share_resp.status_code == 201

    ch_resp = client.post(
        "/api/v1/notifications/channels",
        headers=auth_headers,
        json={
            "name": "Ops Webhook",
            "channel_type": "webhook",
            "config": {"webhook_url": "https://example.com/hook"},
            "is_enabled": True,
        },
    )
    assert ch_resp.status_code == 201

    # 4. Seed plugin data and custom plugin artifact
    pdata = data_dir / "plugins" / "focus-timer"
    pdata.mkdir(parents=True, exist_ok=True)
    (pdata / "sessions.json").write_text('{"sessions": [1, 2, 3]}', encoding="utf-8")

    cdata = data_dir / "custom_plugins" / "demo-custom"
    cdata.mkdir(parents=True, exist_ok=True)
    (cdata / "plugin.json").write_text('{"id": "demo-custom", "name": "Demo"}', encoding="utf-8")

    return {"record": rec, "knowledge": know, "attachment": att}


def _repack_tampered_backup(
    blob: bytes,
    key: str,
    mutate_fn: Any,
) -> bytes:
    tar_gz, _ = decrypt_system_payload(blob, key)
    extracted: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(tar_gz), mode="r:gz") as tf:
        for m in tf.getmembers():
            if m.isfile():
                extracted[m.name] = tf.extractfile(m).read()
    mutate_fn(extracted)
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tf:
        for name, data in extracted.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            ti.mode = 0o644
            tf.addfile(ti, io.BytesIO(data))
    enc_blob, _ = encrypt_system_payload(out.getvalue(), key)
    return enc_blob


def test_missing_or_short_backup_key_fails_explicitly(isolated_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WORKLOG_BACKUP_KEY", raising=False)
    monkeypatch.delenv("WORKLOG_BACKUP_KEY_FILE", raising=False)
    settings = _make_settings(isolated_env["worklog"], isolated_env["data"])
    db = Database(settings.db_path)
    db.init_schema()
    svc = SystemBackupService(db, settings)

    with pytest.raises(AppError) as exc_none:
        svc.create_system_backup(None)
    assert exc_none.value.code == "E-4006"

    with pytest.raises(AppError) as exc_short:
        svc.create_system_backup("short-key")
    assert exc_short.value.code == "E-4006"


def test_sqlite_wal_online_backup_and_full_isolated_restore(
    client: TestClient,
    auth_headers: dict[str, str],
    isolated_env: dict[str, Path],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    seeded = _seed_rich_state(client, auth_headers, isolated_env["data"])
    settings = _make_settings(isolated_env["worklog"], isolated_env["data"])
    db = Database(settings.db_path)

    # Keep an active WAL writer transaction open WITHOUT full checkpoint to test live WAL consistency
    wal_conn = sqlite3.connect(str(settings.db_path), timeout=10.0)
    assert wal_conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    wal_conn.execute("PRAGMA wal_autocheckpoint = 0")
    wal_conn.execute(
        "INSERT OR REPLACE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
        ("wal_consistency_marker", "committed_in_wal", "2026-12-13T12:00:00+08:00"),
    )
    wal_conn.commit()
    try:
        wal_file = Path(f"{settings.db_path}-wal")
        assert wal_file.is_file() and wal_file.stat().st_size > 0

        svc = SystemBackupService(db, settings)
        with caplog.at_level("INFO"):
            created = svc.create_system_backup(TEST_BACKUP_KEY)

        assert TEST_BACKUP_KEY not in caplog.text
        archive_path = Path(created["path"])
        assert archive_path.is_file()
        assert created["db_schema"]["integrity_check"] == "ok"
        assert created["manifest_stats"]["worklog_files"] >= 3
        assert created["manifest_stats"]["plugin_data_files"] >= 1
        assert created["manifest_stats"]["custom_plugin_files"] >= 1

        # Wrong key cannot decrypt
        blob = archive_path.read_bytes()
        with pytest.raises(AppError) as wrong_exc:
            svc.inspect_system_backup(blob, "Wrong-Key-Should-Fail-Immediately")
        assert wrong_exc.value.code == "E-4005"

        # Verify manifest contains required metadata & zero secrets
        tar_gz, _ = decrypt_system_payload(blob, TEST_BACKUP_KEY)
        with tarfile.open(fileobj=io.BytesIO(tar_gz), mode="r:gz") as tf:
            names = tf.getnames()
            assert "manifest.json" in names
            assert "db/worklog.db" in names
            assert "config/system_metadata.json" in names
            manifest = json.loads(tf.extractfile("manifest.json").read().decode("utf-8"))
            metadata = json.loads(tf.extractfile("config/system_metadata.json").read())
            assert manifest["app_version"] == metadata["app_version"] == client.app.version
            assert manifest["format_version"] == SYSTEM_BACKUP_FORMAT_VERSION
            assert manifest["db_schema"]["snapshot_method"] == "sqlite3.Connection.backup"
            assert manifest["integrity_status"] == "verified"
            assert TEST_BACKUP_KEY not in json.dumps(manifest)

        # Restore into strictly isolated destination
        restore_root = tmp_path / "isolated_restore"
        dst_wl = restore_root / "worklog"
        dst_data = restore_root / "data"

        # Guard blocks restoring into production path
        with pytest.raises(AppError) as guard_exc:
            svc.restore_system_backup(
                blob,
                TEST_BACKUP_KEY,
                target_worklog_dir=isolated_env["worklog"],
                target_data_dir=dst_data,
            )
        assert guard_exc.value.status_code == 403

        restore_res = svc.restore_system_backup(
            blob,
            TEST_BACKUP_KEY,
            target_worklog_dir=dst_wl,
            target_data_dir=dst_data,
        )
        assert restore_res["restore_status"] == "verified_full_data_external_env_required"

        # Check restored SQLite integrity, WAL marker, attachment original_name, config, channels, tokens, shares
        r_conn = sqlite3.connect(f"file:{dst_data / 'worklog.db'}?mode=ro", uri=True)
        assert r_conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert (
            r_conn.execute(
                "SELECT value FROM app_config WHERE key='wal_consistency_marker'"
            ).fetchone()[0]
            == "committed_in_wal"
        )
        att_row = r_conn.execute(
            "SELECT original_name FROM attachments WHERE id=?",
            (seeded["attachment"]["id"],),
        ).fetchone()
        assert att_row is not None and att_row[0] == "quarterly-audit-report.txt"
        assert r_conn.execute("SELECT count(*) FROM api_tokens").fetchone()[0] == 1
        assert r_conn.execute("SELECT count(*) FROM share_links").fetchone()[0] == 1
        assert r_conn.execute("SELECT count(*) FROM notification_channels").fetchone()[0] == 1
        assert r_conn.execute("SELECT count(*) FROM records_fts").fetchone()[0] == 1
        assert r_conn.execute("SELECT count(*) FROM knowledge_fts").fetchone()[0] == 1
        r_conn.close()

        # Check plugin data & custom plugin files restored identically
        assert (dst_data / "plugins" / "focus-timer" / "sessions.json").read_text(encoding="utf-8") == '{"sessions": [1, 2, 3]}'
        assert (dst_data / "custom_plugins" / "demo-custom" / "plugin.json").is_file()

        # Compare worklog SHA-256 file by file
        src_hashes = {
            p.relative_to(isolated_env["worklog"]).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in isolated_env["worklog"].rglob("*")
            if p.is_file()
        }
        dst_hashes = {
            p.relative_to(dst_wl).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in dst_wl.rglob("*")
            if p.is_file()
        }
        assert src_hashes == dst_hashes

        # Boot real FastAPI app against restored isolated dirs & query read-only endpoints
        from app.main import create_app

        iso_settings = _make_settings(dst_wl, dst_data)
        reset_settings_cache()
        iso_app = create_app(iso_settings)
        with TestClient(iso_app) as iso_client:
            h = iso_client.get("/api/v1/system/health")
            assert h.status_code == 200 and h.json()["data"]["sqlite"] == "ok"
            login = iso_client.post("/api/v1/auth/login", json={"password": "test-pass-123"})
            assert login.status_code == 200
            iso_hdr = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
            recs = iso_client.get("/api/v1/records", headers=iso_hdr)
            assert recs.status_code == 200 and recs.json()["data"]["total"] == 1
            ic = iso_client.get("/api/v1/system/integrity-check", headers=iso_hdr)
            assert ic.status_code == 200 and ic.json()["data"]["is_consistent"] is True
    finally:
        wal_conn.close()


def test_sha256_mismatch_and_path_traversal_rejected_on_restore(
    client: TestClient,
    auth_headers: dict[str, str],
    isolated_env: dict[str, Path],
    tmp_path: Path,
) -> None:
    _seed_rich_state(client, auth_headers, isolated_env["data"])
    settings = _make_settings(isolated_env["worklog"], isolated_env["data"])
    svc = SystemBackupService(Database(settings.db_path), settings)
    created = svc.create_system_backup(TEST_BACKUP_KEY)
    orig_blob = Path(created["path"]).read_bytes()

    # 1. Tamper single file content without updating manifest -> SHA mismatch rejected
    def _corrupt_config(files: dict[str, bytes]) -> None:
        files["config/system_metadata.json"] = b'{"tampered": true}'

    bad_sha_blob = _repack_tampered_backup(orig_blob, TEST_BACKUP_KEY, _corrupt_config)
    with pytest.raises(AppError) as sha_exc:
        svc.restore_system_backup(
            bad_sha_blob,
            TEST_BACKUP_KEY,
            target_worklog_dir=tmp_path / "r1_wl",
            target_data_dir=tmp_path / "r1_data",
        )
    assert sha_exc.value.code == "E-4004"
    assert not (tmp_path / "r1_data" / "worklog.db").exists()

    # 2. Tamper raw ciphertext bytes -> AES-GCM InvalidTag rejected
    flipped = bytearray(orig_blob)
    flipped[HEADER_STRUCT.size + 5] ^= 0xFF
    with pytest.raises(AppError) as gcm_exc:
        svc.inspect_system_backup(bytes(flipped), TEST_BACKUP_KEY)
    assert gcm_exc.value.code == "E-4005"

    # 3. Path traversal tar entry rejected before touching disk
    def _add_traversal(files: dict[str, bytes]) -> None:
        files["../evil.txt"] = b"pwned"

    trav_blob = _repack_tampered_backup(orig_blob, TEST_BACKUP_KEY, _add_traversal)
    with pytest.raises(AppError) as trav_exc:
        svc.inspect_system_backup(trav_blob, TEST_BACKUP_KEY)
    assert trav_exc.value.code == "E-4004"


def test_backup_failure_preserves_existing_backups_and_rejects_oversized_or_concurrent(
    client: TestClient,
    auth_headers: dict[str, str],
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_rich_state(client, auth_headers, isolated_env["data"])
    settings = _make_settings(isolated_env["worklog"], isolated_env["data"])
    svc = SystemBackupService(Database(settings.db_path), settings)

    # First good backup
    first = svc.create_system_backup(TEST_BACKUP_KEY)
    first_path = Path(first["path"])
    first_sha = hashlib.sha256(first_path.read_bytes()).hexdigest()

    # Simulate failure mid-backup (file limit exceeded)
    monkeypatch.setattr(sbs_mod, "MAX_BACKUP_FILES", 1)
    with pytest.raises(AppError) as limit_exc:
        svc.create_system_backup(TEST_BACKUP_KEY)
    assert limit_exc.value.code == "E-4004"
    monkeypatch.undo()

    # Simulate oversized single file limit
    monkeypatch.setattr(sbs_mod, "MAX_SINGLE_FILE_BYTES", 5)
    with pytest.raises(AppError) as size_exc:
        svc.create_system_backup(TEST_BACKUP_KEY)
    assert size_exc.value.code == "E-4004"
    monkeypatch.undo()

    # Existing backup untouched & no .tmp files left
    assert first_path.is_file()
    assert hashlib.sha256(first_path.read_bytes()).hexdigest() == first_sha
    assert not list(first_path.parent.glob(".tmp-*"))

    # Concurrency guard blocks overlapping backup call
    assert sbs_mod._GLOBAL_SYSTEM_BACKUP_LOCK.acquire(blocking=False)
    try:
        with pytest.raises(AppError) as lock_exc:
            svc.create_system_backup(TEST_BACKUP_KEY)
        assert lock_exc.value.status_code == 409
        assert lock_exc.value.code == "E-4007"
    finally:
        sbs_mod._GLOBAL_SYSTEM_BACKUP_LOCK.release()


def test_system_backup_api_and_existing_content_zip_non_regression(
    client: TestClient,
    auth_headers: dict[str, str],
    isolated_env: dict[str, Path],
) -> None:
    _seed_rich_state(client, auth_headers, isolated_env["data"])

    # Existing content ZIP export still works cleanly
    zip_resp = client.post("/api/v1/backup/export", headers=auth_headers)
    assert zip_resp.status_code == 200
    assert zip_resp.headers["content-type"] == "application/zip"

    # HTTP X-Backup-Key header must be explicitly rejected (key comes only from read-only secret file)
    rejected_hdr = client.post(
        "/api/v1/backup/system-archives",
        headers={**auth_headers, "X-Backup-Key": TEST_BACKUP_KEY},
    )
    assert rejected_hdr.status_code == 400
    assert rejected_hdr.json()["code"] == "E-4006"

    # System backup REST API via configured read-only WORKLOG_BACKUP_KEY_FILE
    create_resp = client.post(
        "/api/v1/backup/system-archives",
        headers=auth_headers,
    )
    assert create_resp.status_code == 201
    created = create_resp.json()["data"]
    filename = created["filename"]

    list_resp = client.get("/api/v1/backup/system-archives", headers=auth_headers)
    assert list_resp.status_code == 200
    assert list_resp.json()["data"]["total"] == 1

    verify_hdr_reject = client.post(
        f"/api/v1/backup/system-archives/{filename}/verify",
        headers={**auth_headers, "X-Backup-Key": TEST_BACKUP_KEY},
    )
    assert verify_hdr_reject.status_code == 400
    assert verify_hdr_reject.json()["code"] == "E-4006"

    verify_resp = client.post(
        f"/api/v1/backup/system-archives/{filename}/verify",
        headers=auth_headers,
    )
    assert verify_resp.status_code == 200
    assert verify_resp.json()["data"]["valid"] is True

    dl_resp = client.get(
        f"/api/v1/backup/system-archives/{filename}/download",
        headers=auth_headers,
    )
    assert dl_resp.status_code == 200
    assert len(dl_resp.content) == created["size_bytes"]
    assert verify_resp.json()["data"]["sha256"] == created["sha256"] == hashlib.sha256(dl_resp.content).hexdigest()
