"""Phase 2.1-B Batch 2-A tests: backup key validation, safe_archive, check_strict, and WorkspaceMaintenanceGate."""

from __future__ import annotations

import hashlib
import io
import os
import signal
import sqlite3
import stat
import struct
import subprocess
import sys
import threading
import time
import unicodedata
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, reset_settings_cache
from app.database import Database
from app.exceptions import AppError
from app.plugins.manager import PluginManager
from app.schemas.record import RecordCreate
from app.services.attachment_service import AttachmentService
from app.services.backup_service import BackupService
from app.services.integrity_service import IntegrityService
from app.services.notification_service import NotificationService
from app.services.record_service import RecordService
from app.services.sync_service import SyncService
from app.services.system_backup_service import (
    SystemBackupService,
    _resolve_backup_key,
)
from app.utils.maintenance_gate import WorkspaceMaintenanceGate, get_maintenance_gate
from app.utils.safe_archive import (
    ZipPolicy,
    read_upload_bounded,
    validate_and_extract_zip,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_settings(wl: Path, data: Path, **extra: str) -> Settings:
    return Settings(
        _env_file=None,
        WORKLOG_ROOT=str(wl),
        WORKLOG_DATA_DIR=str(data),
        WORKLOG_SECRET_KEY="test-secret-key-at-least-32-characters-long",
        WORKLOG_ADMIN_PASSWORD="test-pass-123",
        **extra,
    )


def _build_zip(members: list[tuple[str, bytes, dict]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content, opts in members:
            zi = zipfile.ZipInfo(name, date_time=(2026, 12, 13, 12, 0, 0))
            zi.compress_type = opts.get("compress_type", zipfile.ZIP_DEFLATED)
            if "external_attr" in opts:
                zi.external_attr = opts["external_attr"]
            if "flag_bits" in opts:
                zi.flag_bits = opts["flag_bits"]
            zf.writestr(zi, content)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1. Backup key reading, format, permission, and compatibility tests
# ---------------------------------------------------------------------------


def test_backup_key_file_reading_and_permissions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("WORKLOG_BACKUP_KEY", raising=False)
    monkeypatch.delenv("WORKLOG_BACKUP_KEY_FILE", raising=False)

    # Reject key file stored inside worklog or data directories
    with pytest.raises(ValueError):
        _make_settings(
            tmp_path / "wl",
            tmp_path / "data",
            WORKLOG_BACKUP_KEY_FILE=str(tmp_path / "data" / "secret.key"),
        )

    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir(mode=0o700)
    key_file = secrets_dir / "system-backup.key"
    key_file.write_text("Valid-Key-43-Chars-Token-0123456789ABCDEF!", encoding="utf-8")
    os.chmod(key_file, 0o600)
    before_inode = key_file.stat().st_ino
    before_sha = hashlib.sha256(key_file.read_bytes()).hexdigest()

    resolved = _resolve_backup_key(None, key_file_path=key_file)
    assert resolved == "Valid-Key-43-Chars-Token-0123456789ABCDEF!"
    # Must never overwrite or replace existing key file
    assert key_file.stat().st_ino == before_inode
    assert hashlib.sha256(key_file.read_bytes()).hexdigest() == before_sha

    # Missing key fails closed
    with pytest.raises(AppError) as exc_missing:
        _resolve_backup_key(None, key_file_path=secrets_dir / "nonexistent.key")
    assert exc_missing.value.code == "E-4006"

    # Permission too broad (0o644) fails closed
    os.chmod(key_file, 0o644)
    with pytest.raises(AppError) as exc_perm:
        _resolve_backup_key(None, key_file_path=key_file)
    assert exc_perm.value.code == "E-4006"

    # Unreadable key file (0o000 for non-root)
    if os.geteuid() != 0:
        os.chmod(key_file, 0o000)
        with pytest.raises(AppError) as exc_unreadable:
            _resolve_backup_key(None, key_file_path=key_file)
        assert exc_unreadable.value.code == "E-4006"
        os.chmod(key_file, 0o600)

    # Directory & symlink key paths rejected
    with pytest.raises(AppError) as exc_dir:
        _resolve_backup_key(None, key_file_path=secrets_dir)
    assert exc_dir.value.code == "E-4006"

    sym = secrets_dir / "link.key"
    sym.symlink_to(key_file)
    with pytest.raises(AppError) as exc_sym:
        _resolve_backup_key(None, key_file_path=sym)
    assert exc_sym.value.code == "E-4006"

    # Invalid UTF-8, null byte, control char, multi-line, short key rejected
    bad_bytes = secrets_dir / "bad.key"
    bad_bytes.write_bytes(b"\xff\xfe\xfd" * 6)
    os.chmod(bad_bytes, 0o600)
    with pytest.raises(AppError):
        _resolve_backup_key(None, key_file_path=bad_bytes)

    for bad_text in (
        "short123",
        "key-line-1\nkey-line-2-extra",
        "key-with\x00nullbyte-12345",
        "key-with\x07bell-123456",
    ):
        bad_bytes.write_text(bad_text, encoding="utf-8")
        with pytest.raises(AppError) as exc_fmt:
            _resolve_backup_key(None, key_file_path=bad_bytes)
        assert exc_fmt.value.code == "E-4006"


def test_backup_key_compatibility_check_with_mounted_file(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    wl = tmp_path / "wl"
    data = tmp_path / "data"
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir(mode=0o700)
    key_file = secrets_dir / "system_backup_key"
    key_text = "Exact-43-Char-Secret-Key-Material-20261213!"
    assert len(key_text) == 43
    key_file.write_text(key_text, encoding="utf-8")
    os.chmod(key_file, 0o400)

    s = _make_settings(wl, data, WORKLOG_BACKUP_KEY_FILE=str(key_file))
    db = Database(s.db_path)
    db.init_schema()
    wl.mkdir(parents=True, exist_ok=True)
    (wl / "records" / "2026-12-13").mkdir(parents=True, exist_ok=True)

    svc = SystemBackupService(db, s)
    created = svc.create_system_backup()
    assert Path(created["path"]).is_file()

    with caplog.at_level("INFO"):
        compat = svc.verify_key_compatibility()
    assert compat["compatible"] is True
    assert compat["checked_archives"] == 1
    assert key_text not in caplog.text

    # Mismatched explicit key fails compatibility check cleanly without touching archive
    with pytest.raises(AppError) as exc_bad:
        svc.verify_key_compatibility("Different-Wrong-Passphrase-9999!")
    assert exc_bad.value.code == "E-4005"


# ---------------------------------------------------------------------------
# 2. safe_archive ZIP security & resource boundary tests
# ---------------------------------------------------------------------------


def test_safe_archive_path_traversal_and_structural_rejections(tmp_path: Path):
    policy = ZipPolicy.for_worklog()
    bad_vectors = [
        ("../evil.md", b"x", {}),
        ("records/../../evil.md", b"x", {}),
        ("/etc/passwd", b"x", {}),
        ("C:\\Windows\\system32.md", b"x", {}),
        ("records\\..\\evil.md", b"x", {}),
        ("\\\\server\\share\\x.md", b"x", {}),
        ("records/%2e%2e/escape.md", b"x", {}),
        ("records/\x00bad.md", b"x", {}),
        ("./records/a.md", b"x", {}),
        (".sync/config.txt", b"x", {}),
        ("records/note.tmp.md", b"x", {}),
        ("records/note.conflict-123.md", b"x", {}),
        ("records/nested.zip", b"PK\x05\x06" + b"\x00" * 18, {}),
        ("records/sym.md", b"/etc/passwd", {"external_attr": (stat.S_IFLNK | 0o777) << 16}),
        ("records/fifo", b"", {"external_attr": (stat.S_IFIFO | 0o600) << 16}),
    ]
    for name, content, opts in bad_vectors:
        zbytes = _build_zip([(name, content, opts)])
        stage = tmp_path / f"stage_{abs(hash(name))}"
        with pytest.raises(AppError) as exc:
            validate_and_extract_zip(zbytes, stage, policy)
        assert exc.value.status_code in (400, 403), f"Expected rejection for {name}"
        assert not (stage.exists() and any(stage.rglob("*")))

    # Casefold + Unicode NFC/NFD collisions rejected
    z_case = _build_zip([
        ("records/Note.md", b"a", {}),
        ("records/note.md", b"b", {}),
    ])
    with pytest.raises(AppError) as exc_cf:
        validate_and_extract_zip(z_case, tmp_path / "s_cf", policy)
    assert exc_cf.value.code == "E-4004"

    nfd_name = unicodedata.normalize("NFD", "records/笔记.md")
    nfc_name = unicodedata.normalize("NFC", "records/笔记.md")
    z_uni = _build_zip([(nfd_name, b"a", {}), (nfc_name, b"b", {})])
    with pytest.raises(AppError) as exc_uni:
        validate_and_extract_zip(z_uni, tmp_path / "s_uni", policy)
    assert exc_uni.value.code == "E-4004"

    # File vs directory name collision
    z_fdir = _build_zip([
        ("records/item", b"file-content", {}),
        ("records/item/child.md", b"child", {}),
    ])
    with pytest.raises(AppError) as exc_fd:
        validate_and_extract_zip(z_fdir, tmp_path / "s_fd", policy)
    assert exc_fd.value.code == "E-4004"

    # Pre-existing symlink ancestor directory TOCTOU guard
    sym_stage = tmp_path / "sym_stage"
    sym_stage.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (sym_stage / "records").symlink_to(outside)
    z_ok = _build_zip([("records/pwn.md", b"data", {})])
    with pytest.raises(AppError) as exc_sym_dir:
        validate_and_extract_zip(z_ok, sym_stage, policy)
    assert exc_sym_dir.value.code == "E-4003"
    assert not (outside / "pwn.md").exists()


def test_safe_archive_zip_bomb_limits_crc_and_encryption(tmp_path: Path):
    # High compression ratio ZIP bomb blocked during streaming read
    bomb_payload = b"\x00" * (2 * 1024 * 1024)
    z_bomb = _build_zip([("records/bomb.md", bomb_payload, {})])
    tight_policy = ZipPolicy(
        name="tight",
        max_archive_bytes=5 * 1024 * 1024,
        max_single_file_bytes=4 * 1024 * 1024,
        max_total_uncompressed_bytes=4 * 1024 * 1024,
        max_files=100,
        max_compression_ratio=20.0,
    )
    with pytest.raises(AppError) as exc_bomb:
        validate_and_extract_zip(z_bomb, tmp_path / "s_bomb", tight_policy)
    assert exc_bomb.value.code == "E-4004"

    # Single-file & total size limits enforced by real streamed byte count
    small_limit_policy = ZipPolicy(
        name="small",
        max_archive_bytes=5 * 1024 * 1024,
        max_single_file_bytes=1024,
        max_total_uncompressed_bytes=1500,
        max_files=2,
        max_compression_ratio=1000.0,
    )
    z_single = _build_zip([("records/big.md", b"A" * 1025, {})])
    with pytest.raises(AppError):
        validate_and_extract_zip(z_single, tmp_path / "s_single", small_limit_policy)

    z_total = _build_zip([("records/a.md", b"A" * 900, {}), ("records/b.md", b"B" * 900, {})])
    with pytest.raises(AppError):
        validate_and_extract_zip(z_total, tmp_path / "s_total", small_limit_policy)

    z_count = _build_zip([
        ("records/1.md", b"1", {}),
        ("records/2.md", b"2", {}),
        ("records/3.md", b"3", {}),
    ])
    with pytest.raises(AppError):
        validate_and_extract_zip(z_count, tmp_path / "s_cnt", small_limit_policy)

    # Empty ZIP (directory-only or zero bytes) rejected
    with pytest.raises(AppError):
        validate_and_extract_zip(b"PK\x05\x06" + b"\x00" * 18, tmp_path / "s_empty", tight_policy)

    # Encrypted flag_bits rejected cleanly as 400 E-4004
    z_enc = bytearray(_build_zip([("records/a.md", b"secret", {})]))
    # Flip bit 0 of general purpose flag in both local header (offset 6) & central dir
    z_enc[6] |= 0x1
    cd_idx = bytes(z_enc).rfind(b"PK\x01\x02")
    assert cd_idx != -1
    z_enc[cd_idx + 8] |= 0x1
    with pytest.raises(AppError) as exc_enc:
        validate_and_extract_zip(bytes(z_enc), tmp_path / "s_enc", tight_policy)
    assert exc_enc.value.status_code == 400
    assert exc_enc.value.code == "E-4004"

    # Unsupported compression method (e.g. 99) rejected cleanly as 400 E-4004
    z_comp = bytearray(_build_zip([("records/a.md", b"data", {})]))
    z_comp[8] = 99
    z_comp[9] = 0
    cd_idx2 = bytes(z_comp).rfind(b"PK\x01\x02")
    z_comp[cd_idx2 + 10] = 99
    z_comp[cd_idx2 + 11] = 0
    with pytest.raises(AppError) as exc_alg:
        validate_and_extract_zip(bytes(z_comp), tmp_path / "s_alg", tight_policy)
    assert exc_alg.value.status_code == 400
    assert exc_alg.value.code == "E-4004"

    # Valid extraction + attachments nested .zip permitted only under worklog attachments/
    z_valid = _build_zip([
        ("records/2026-12-13/ok.md", b"# ok", {}),
        ("attachments/2026-12-13/bundle.zip", b"PK\x05\x06" + b"\x00" * 18, {}),
    ])
    res = validate_and_extract_zip(z_valid, tmp_path / "s_ok", ZipPolicy.for_worklog())
    assert res.file_count == 2
    assert (tmp_path / "s_ok" / "records" / "2026-12-13" / "ok.md").is_file()

    # Plugin policy forbids nested zip everywhere
    with pytest.raises(AppError):
        validate_and_extract_zip(
            _build_zip([("my-plugin/plugin.json", b"{}", {}), ("my-plugin/sub.zip", b"PK\x05\x06" + b"\x00" * 18, {})]),
            tmp_path / "s_plg",
            ZipPolicy.for_plugin(),
        )


@pytest.mark.asyncio
async def test_read_upload_bounded_rejects_oversized():
    class FakeUpload:
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = iter(chunks)

        async def read(self, _n: int = -1) -> bytes:
            return next(self._chunks, b"")

    ok = await read_upload_bounded(FakeUpload([b"abc", b"def"]), max_bytes=10, chunk_size=3)
    assert ok == b"abcdef"

    with pytest.raises(AppError) as exc:
        await read_upload_bounded(FakeUpload([b"1234", b"5678", b"9"]), max_bytes=8, chunk_size=4)
    assert exc.value.status_code == 413


# ---------------------------------------------------------------------------
# 3. IntegrityService.check_strict tests (and historical attachment guard)
# ---------------------------------------------------------------------------


def test_check_strict_all_layers_and_preserves_historical_attachments(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    up = client.post(
        "/api/v1/attachments/upload",
        headers=auth_headers,
        files={"file": ("notes.txt", b"hello attachment body", "text/plain")},
    )
    assert up.status_code in (200, 201)
    att_id = up.json()["data"]["id"]

    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={
            "title": "Strict Check Seed",
            "content": f"Body referencing attachments/non-issue and ok",
            "attachments": [att_id],
        },
    )
    assert rec.status_code in (200, 201)
    rec_data = rec.json()["data"]
    rec_path = isolated_env["worklog"] / rec_data["file_path"]
    rec_sha = hashlib.sha256(rec_path.read_bytes()).hexdigest()

    settings = Settings()
    db = Database(settings.db_path)
    integrity = IntegrityService(db, settings)

    # Simulate legacy historical anomaly on attachment (must NEVER be mutated by check_strict)
    with db.transaction() as conn:
        conn.execute(
            "UPDATE attachments SET original_name = stored_name, created_at = ? WHERE id = ?",
            ("2026-12-13T11:41:49+08:00", att_id),
        )
    client.put(
        f"/api/v1/records/{rec_data['id']}",
        headers=auth_headers,
        json={"content": "Clean body without broken ref"},
    )
    rec_sha_clean = hashlib.sha256(rec_path.read_bytes()).hexdigest()

    strict_ok = integrity.check_strict(
        expected_manifest={
            rec_data["file_path"]: {"size": rec_path.stat().st_size, "sha256": rec_sha_clean}
        }
    )
    assert strict_ok["is_consistent"] is True
    assert strict_ok["error_categories"] == []

    # Verify historical attachment row remained untouched
    with db.read_conn() as conn:
        row = conn.execute("SELECT original_name, stored_name, created_at FROM attachments WHERE id = ?", (att_id,)).fetchone()
        assert row["original_name"] == row["stored_name"]
        assert row["created_at"] == "2026-12-13T11:41:49+08:00"

    # Inject multiple anomalies and verify categorized detection
    # (a) Extra unindexed attachment file + manifest mismatch
    extra_att = isolated_env["worklog"] / "attachments" / "2026-12-13" / "orphan.txt"
    extra_att.parent.mkdir(parents=True, exist_ok=True)
    extra_att.write_text("orphan", encoding="utf-8")
    # (b) FTS5 missing entry + broken frontmatter
    with db.transaction() as conn:
        conn.execute("DELETE FROM records_fts WHERE id = ?", (rec_data["id"],))

    strict_bad = integrity.check_strict(
        expected_manifest={rec_data["file_path"]: {"size": 99999, "sha256": rec_sha}}
    )
    assert strict_bad["is_consistent"] is False
    cats = set(strict_bad["error_categories"])
    assert "attachment_unindexed" in cats
    assert "fts5_mismatch" in cats
    assert "manifest_mismatch" in cats


# ---------------------------------------------------------------------------
# 4. WorkspaceMaintenanceGate & lock ordering / crash recovery tests
# ---------------------------------------------------------------------------


def test_maintenance_gate_drain_http_exclusion_and_pull_merge_race(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    settings = Settings()
    db = Database(settings.db_path)
    gate = db.maintenance_gate

    entered = threading.Event()
    release_writer = threading.Event()
    maint_started = threading.Event()
    maint_acquired = threading.Event()

    def _slow_direct_writer():
        with gate.writer_guard("test.slow_writer"):
            entered.set()
            release_writer.wait(timeout=5.0)

    t_w = threading.Thread(target=_slow_direct_writer)
    t_w.start()
    assert entered.wait(timeout=2.0)

    def _maint_runner():
        maint_started.set()
        with gate.maintenance_guard("test.maintenance", drain_timeout=5.0):
            maint_acquired.set()
            time.sleep(0.05)

    t_m = threading.Thread(target=_maint_runner)
    t_m.start()
    assert maint_started.wait(timeout=2.0)
    time.sleep(0.05)

    # While first writer is draining, new maintenance is active -> new writers rejected immediately (409 E-4007)
    assert not maint_acquired.is_set()
    r_conflict = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "Should Reject", "content": "Blocked during drain/maintenance"},
    )
    assert r_conflict.status_code == 409
    assert r_conflict.json()["code"] == "E-4007"

    # Direct AttachmentService, SyncService.pull_merge, RecordService, BackupService, NotificationService blocked
    with pytest.raises(AppError) as e_att:
        AttachmentService(db, settings).upload("a.txt", "text/plain", b"hello")
    assert e_att.value.code == "E-4007"

    with pytest.raises(AppError) as e_rec:
        RecordService(db, settings).create_record(RecordCreate(title="T", content="C"))
    assert e_rec.value.code == "E-4007"

    sync_settings = _make_settings(
        isolated_env["worklog"],
        isolated_env["data"],
        SYNC_ENABLED="true",
        WEBDAV_URL="https://dav.example.com/dav",
    )
    with pytest.raises(AppError) as e_pm:
        SyncService(db, sync_settings).pull_merge()
    assert e_pm.value.code == "E-4007"

    with pytest.raises(AppError) as e_rc:
        SyncService(db, sync_settings).resolve_conflict("missing.md", "conflict")
    assert e_rc.value.code == "E-4007"

    with pytest.raises(AppError) as e_bak:
        BackupService(db, settings).create_local_backup()
    assert e_bak.value.code == "E-4007"

    with pytest.raises(AppError) as e_not:
        NotificationService(db, settings).run_pending_schedules()
    assert e_not.value.code == "E-4007"

    with pytest.raises(AppError) as e_plg:
        PluginManager(db, settings).run_scheduled_tasks(time.monotonic())
    assert e_plg.value.code == "E-4007"

    # Release slow writer -> maintenance drains active_writers to 0 and completes cleanly
    release_writer.set()
    assert maint_acquired.wait(timeout=3.0)
    t_w.join(timeout=3.0)
    t_m.join(timeout=3.0)

    # Concurrent pull_merge vs maintenance_guard race: must never ABBA deadlock
    pm_errors: list[str] = []
    m_errors: list[str] = []

    def _pm_worker():
        svc = SyncService(db, sync_settings)
        # Monkeypatch remote listing locally on instance to isolate lock ordering without network
        svc._list_remote_files = lambda: {}  # type: ignore[method-assign]
        for _ in range(15):
            try:
                svc.pull_merge()
            except AppError as exc:
                if exc.code != "E-4007":
                    pm_errors.append(f"unexpected:{exc.code}")
            except Exception as exc:
                pm_errors.append(repr(exc))

    def _maint_worker():
        for _ in range(15):
            try:
                with gate.maintenance_guard("hammer", drain_timeout=2.0):
                    with SyncService(db, sync_settings)._sync_lock("maint-sync"):
                        with db.transaction() as _conn:
                            pass
            except AppError as exc:
                if exc.code != "E-4007":
                    m_errors.append(f"unexpected:{exc.code}")
            except Exception as exc:
                m_errors.append(repr(exc))

    t1 = threading.Thread(target=_pm_worker)
    t2 = threading.Thread(target=_maint_worker)
    t1.start()
    t2.start()
    t1.join(timeout=10.0)
    t2.join(timeout=10.0)
    assert not t1.is_alive() and not t2.is_alive(), "Deadlock detected in pull_merge vs maintenance_guard!"
    assert not pm_errors and not m_errors

    # Gate reopens for normal writes
    r_ok = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "After Maintenance", "content": "Succeeds cleanly"},
    )
    assert r_ok.status_code in (200, 201)


def test_maintenance_gate_crash_does_not_deadlock_and_recovery_lock_blocks_writes(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    data_dir = isolated_env["data"]
    # Simulate child process acquiring maintenance_guard and getting SIGKILL'd mid-hold
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import sys, time; from pathlib import Path; "
                "from app.utils.maintenance_gate import get_maintenance_gate; "
                f"g = get_maintenance_gate(Path({str(data_dir)!r})); "
                "cm = g.maintenance_guard('crash-child'); cm.__enter__(); "
                "print('LOCKED', flush=True); time.sleep(30)"
            ),
        ],
        cwd=str(REPO_ROOT),
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "backend")},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = child.stdout.readline().strip()
        assert line == "LOCKED"
        os.kill(child.pid, signal.SIGKILL)
        child.wait(timeout=5)
    finally:
        if child.poll() is None:
            child.kill()

    # Fresh gate must NOT be permanently locked after child crash
    fresh_gate = WorkspaceMaintenanceGate(data_dir)
    with fresh_gate.maintenance_guard("post-crash-recovery"):
        assert fresh_gate.status()["maintenance_active"] is True

    # RECOVERY_REQUIRED.lock blocks HTTP writes and direct writes with 503 E-5003
    lock_file = data_dir / "import_tx" / "RECOVERY_REQUIRED.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file.write_text('{"state": "FAILED_NEEDS_MANUAL_RECOVERY"}', encoding="utf-8")

    r_frozen = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "Blocked", "content": "Should be 503"},
    )
    assert r_frozen.status_code == 503
    assert r_frozen.json()["code"] == "E-5003"
    lock_file.unlink()


def test_production_key_policy_and_open_race(tmp_path, monkeypatch):
    from app.services import system_backup_service as mod
    key = tmp_path / "fixture.key"
    key.write_bytes(os.urandom(32).hex().encode())
    key.chmod(0o400)
    s = _make_settings(tmp_path / "wl", tmp_path / "data", WORKLOG_BACKUP_KEY_FILE=str(key),
                       WORKLOG_ENV="production")
    svc = SystemBackupService(Database(s.db_path), s)
    monkeypatch.setenv("WORKLOG_BACKUP_KEY", "ignored-fixture-value")
    assert svc._key(None) == key.read_text()
    with pytest.raises(AppError):
        svc.create_system_backup("cannot-override-fixture")
    original = os.open
    def switched(path, flags):
        replacement = tmp_path / "other"
        replacement.write_bytes(b"other-test-material")
        replacement.chmod(0o400)
        os.replace(replacement, key)
        return original(path, flags)
    with monkeypatch.context() as m:
        m.setattr(mod.os, "open", switched)
        with pytest.raises(AppError):
            svc._key(None)
    with monkeypatch.context() as m:
        m.setattr(mod.os, "open", lambda *a: (_ for _ in ()).throw(PermissionError("ignored-fixture-value")))
        with pytest.raises(AppError) as err:
            svc._key(None)
        assert "ignored-fixture-value" not in str(err.value)
    key.chmod(0o600)
    for raw in (b"", b"valid-length-but-tab\t", b"valid-length-but-cr\r", b"x"*4097):
        key.write_bytes(raw)
        with pytest.raises(AppError):
            svc._key(None)
    key.unlink()
    with pytest.raises(AppError):
        svc._key(None)


def test_zip_corruption_and_staging_safety(tmp_path):
    from dataclasses import replace
    import struct

    policy = ZipPolicy.for_worklog()
    data = _build_zip([("records/file.md", b"body", {})])
    stage = tmp_path / "stage"
    alias = tmp_path / "alias"
    stage.mkdir()
    alias.symlink_to(stage)
    with pytest.raises(AppError):
        validate_and_extract_zip(data, alias, policy)
    preserved = stage / "user"
    preserved.write_text("kept")
    with pytest.raises(AppError):
        validate_and_extract_zip(data, stage, policy)
    assert preserved.read_text() == "kept"
    preserved.unlink()

    def damaged(offset, number):
        modified = bytearray(data)
        struct.pack_into("<I", modified, data.rindex(b"PK\x01\x02") + offset, number)
        return bytes(modified)

    for blob in (
        damaged(16, 123), damaged(24, 65535), data[:-12],
        data.replace(b"file.md", b"fi\x00e.md"),
        _build_zip([("records/dev", b"x", {"external_attr": stat.S_IFCHR << 16})]),
        _build_zip([("records/" + "a/" * 260 + "file.md", b"x", {})]),
        _build_zip([("records/caf\u00e9.md", b"A", {}), ("records/cafe\u0301.md", b"B", {})]),
    ):
        with pytest.raises(AppError):
            validate_and_extract_zip(blob, stage, policy)
        assert not any(stage.iterdir())
    with pytest.raises(AppError) as expired:
        validate_and_extract_zip(data, stage, replace(policy, max_seconds=-1))
    assert expired.value.status_code == 408 and not any(stage.iterdir())
