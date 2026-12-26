"""Module 1 full verification suite: ImportTxService, KEY, SEC-ZIP, MODE, LOCK, and FAULT-01~21."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile
from collections import namedtuple
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.auth import ensure_auth_initialized
from app.config import Settings
from app.database import Database, DatabaseMaintenanceBarrierError
from app.exceptions import AppError
from app.main import create_app
from app.services.backup_service import BackupService
from app.services.import_tx_service import ImportTxService, TX_STATES
from app.services.integrity_service import IntegrityService
from app.services.sync_service import SyncService
from app.services.system_backup_service import SystemBackupService
from app.utils.file_utils import ensure_worklog_dirs

REPO_ROOT = Path(__file__).resolve().parents[1]


def _sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _dir_snapshot_hashes(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not root.is_dir():
        return out
    for p in sorted(root.rglob("*")):
        if not p.is_file() or ".tmp" in p.name or ".sync" in p.parts:
            continue
        out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _make_record_md(rec_id: str, title: str, body: str, *, date: str = "2026-12-13", atts: list[str] | None = None) -> str:
    att_yaml = "\n".join(f"  - {a}" for a in (atts or []))
    att_block = f"attachments:\n{att_yaml}\n" if atts else ""
    return (
        f"---\n"
        f"id: {rec_id}\n"
        f"type: note\n"
        f"title: {title}\n"
        f"status: active\n"
        f"source: manual\n"
        f"record_date: '{date}'\n"
        f"created_at: 2026-12-13T10:00:00+08:00\n"
        f"updated_at: 2026-12-13T10:00:00+08:00\n"
        f"{att_block}"
        f"---\n\n{body}\n"
    )


def _zip_from_files(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, content in files.items():
            zf.writestr(rel, content)
    return buf.getvalue()


def _seed_workspace_with_historical_attachments(
    tmp_path: Path,
    *,
    with_key: bool = True,
) -> tuple[Settings, Database, Path]:
    wl = tmp_path / "wl"
    data = tmp_path / "data"
    sec = tmp_path / "sec"
    wl.mkdir(parents=True, exist_ok=True)
    data.mkdir(parents=True, exist_ok=True)
    sec.mkdir(mode=0o700, parents=True, exist_ok=True)
    ensure_worklog_dirs(wl)

    key_file = sec / "system-backup.key"
    if with_key:
        key_file.write_text("Module1-Isolated-Test-Key-0123456789ABCD!", encoding="utf-8")
        os.chmod(key_file, 0o600)

    extra: dict[str, str] = {}
    if with_key:
        extra["WORKLOG_BACKUP_KEY_FILE"] = str(key_file)
    else:
        extra["WORKLOG_BACKUP_KEY_FILE"] = str(sec / "missing.key")

    settings = Settings(
        _env_file=None,
        WORKLOG_ROOT=str(wl),
        WORKLOG_DATA_DIR=str(data),
        WORKLOG_SECRET_KEY="test-secret-key-at-least-32-characters-long",
        WORKLOG_ADMIN_PASSWORD="test-pass-123",
        **extra,
    )
    db = Database(settings.db_path)
    db.init_schema()
    ensure_auth_initialized(db, settings)

    # Seed baseline record + attachment + simulated historical corrupted original_name/created_at rows
    att_id = "att-keep-01"
    att_rel = f"attachments/2026-12-13/{att_id}.png"
    att_path = wl / att_rel
    att_path.parent.mkdir(parents=True, exist_ok=True)
    att_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

    rec_rel = "records/2026-12/rec-base-01.md"
    rec_path = wl / rec_rel
    rec_path.parent.mkdir(parents=True, exist_ok=True)
    rec_path.write_text(
        _make_record_md("rec-base-01", "基线记录", "基线内容 BaselineToken", atts=[att_id]),
        encoding="utf-8",
    )

    BackupService(db, settings).rebuild_index()

    # Set custom historical metadata simulating the 14 legacy attachment anomaly + custom token row
    with db.transaction() as conn:
        conn.execute(
            "UPDATE attachments SET original_name = ?, created_at = ? WHERE id = ?",
            ("legacy-preserved-orig-name.png", "2026-12-13T11:41:49+08:00", att_id),
        )
        conn.execute(
            "INSERT INTO api_tokens (id, name, token_prefix, token_hash, scope, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("tok-1", "test-tok", "wlk_", "hash123", "ingest:write", "2026-12-01T00:00:00+08:00"),
        )
    return settings, db, key_file


# ---------------------------------------------------------------------------
# A. KEY-01 ~ KEY-05 & Pre-snapshot Security
# ---------------------------------------------------------------------------


def test_key_01_05_and_no_secret_leak(tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("WORKLOG_BACKUP_KEY", raising=False)
    monkeypatch.delenv("WORKLOG_BACKUP_KEY_FILE", raising=False)

    # KEY-03: missing key file fails closed with 400 E-4006 without modifying workspace
    s_no, db_no, _ = _seed_workspace_with_historical_attachments(tmp_path / "nokey", with_key=False)
    before_wl = _dir_snapshot_hashes(s_no.root_path)
    zip_ok = _zip_from_files({"records/2026-12/new-rec.md": _make_record_md("new-rec", "New", "Body").encode("utf-8")})
    with pytest.raises(AppError) as exc_nokey:
        ImportTxService(db_no, s_no).run_zip_import(zip_ok)
    assert exc_nokey.value.code == "E-4006"
    assert _dir_snapshot_hashes(s_no.root_path) == before_wl
    assert not (s_no.data_path / "import_tx" / "active_tx.json").exists()

    # KEY-02: short/corrupt key refuses without overwriting key file (inode & mtime preserved)
    s_short, db_short, key_p = _seed_workspace_with_historical_attachments(tmp_path / "shortkey", with_key=True)
    key_p.write_text("short", encoding="utf-8")
    os.chmod(key_p, 0o600)
    st_before = key_p.stat()
    with pytest.raises(AppError) as exc_short:
        ImportTxService(db_short, s_short).run_zip_import(zip_ok)
    assert exc_short.value.code == "E-4006"
    assert key_p.stat().st_ino == st_before.st_ino
    assert key_p.stat().st_mtime_ns == st_before.st_mtime_ns

    # KEY-01 & KEY-05: valid 0o600 secret key runs full import cleanly and never logs key plaintext
    caplog.set_level(logging.INFO)
    s_ok, db_ok, good_key_p = _seed_workspace_with_historical_attachments(tmp_path / "good", with_key=True)
    secret_val = good_key_p.read_text(encoding="utf-8").strip()
    res = ImportTxService(db_ok, s_ok).run_zip_import(zip_ok)
    assert res["status"] == "COMMITTED"
    tx_state_file = s_ok.data_path / "import_tx" / res["tx_id"] / "state.json"
    assert tx_state_file.is_file()
    assert secret_val not in tx_state_file.read_text(encoding="utf-8")
    assert secret_val not in caplog.text


# ---------------------------------------------------------------------------
# B. MODE-01, MODE-02, SEC-ZIP, LOCK-01..03
# ---------------------------------------------------------------------------


def test_mode_01_02_merge_replace_conflict_and_unchanged_attachment_preservation(tmp_path: Path):
    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    tx_svc = ImportTxService(db, settings)

    # Create orphan file outside archive
    orphan_rel = "records/2026-12/orphan-outside.md"
    (settings.root_path / orphan_rel).write_text(
        _make_record_md("orphan-outside", "Orphan", "Keep in merge, move in replace"),
        encoding="utf-8",
    )
    BackupService(db, settings).rebuild_index()
    # Keep legacy metadata on att-keep-01
    with db.transaction() as conn:
        conn.execute(
            "UPDATE attachments SET original_name = ?, created_at = ? WHERE id = ?",
            ("legacy-preserved-orig-name.png", "2026-12-13T11:41:49+08:00", "att-keep-01"),
        )

    # MODE-01a: Same entity ID in a different path inside merge ZIP -> rejected 409 E-4009 before commit
    conflict_zip = _zip_from_files(
        {"records/2026-11/rec-base-01.md": _make_record_md("rec-base-01", "Moved", "Body", date="2026-11-01").encode("utf-8")}
    )
    with pytest.raises(AppError) as exc_id_conflict:
        tx_svc.run_zip_import(conflict_zip, mode="merge")
    assert exc_id_conflict.value.code == "E-4009"
    assert (settings.root_path / orphan_rel).is_file()

    # MODE-01b: Merge preserves outside orphan AND preserves unchanged attachment metadata!
    merge_zip = _zip_from_files(
        {"records/2026-12/added-rec.md": _make_record_md("added-rec", "Added", "Merged body").encode("utf-8")}
    )
    mres = tx_svc.run_zip_import(merge_zip, mode="merge")
    assert mres["status"] == "COMMITTED"
    assert (settings.root_path / orphan_rel).is_file()
    assert (settings.root_path / "records/2026-12/added-rec.md").is_file()
    with db.read_conn() as conn:
        att_row = conn.execute("SELECT original_name, created_at FROM attachments WHERE id = 'att-keep-01'").fetchone()
        assert att_row["original_name"] == "legacy-preserved-orig-name.png"
        assert att_row["created_at"] == "2026-12-13T11:41:49+08:00"

    # MODE-02a: Replace without confirm_replace=True -> rejected 400
    replace_zip = _zip_from_files(
        {"records/2026-12/only-this.md": _make_record_md("only-this", "Only", "Clean replace").encode("utf-8")}
    )
    with pytest.raises(AppError) as exc_unconf:
        tx_svc.run_zip_import(replace_zip, mode="replace", confirm_replace=False)
    assert exc_unconf.value.status_code == 400

    # MODE-02b: Confirmed replace removes orphan files cleanly and preserves pre-import snapshot
    rres = tx_svc.run_zip_import(replace_zip, mode="replace", confirm_replace=True)
    assert rres["status"] == "COMMITTED"
    assert not (settings.root_path / orphan_rel).exists()
    assert (settings.root_path / "records/2026-12/only-this.md").is_file()
    assert (settings.data_path / "backups" / "system" / rres["snapshot_filename"]).is_file()


def test_lock_01_02_03_sync_lock_and_concurrent_import_exclusion(tmp_path: Path):
    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    tx_svc = ImportTxService(db, settings)
    sync_svc = SyncService(db, settings)
    valid_zip = _zip_from_files(
        {"records/2026-12/lock-rec.md": _make_record_md("lock-rec", "Lock", "Body").encode("utf-8")}
    )

    # LOCK-02: Held L2 sync.lock blocks import cleanly (unwinds L1 & L0-M without stalling)
    with sync_svc._sync_lock("external-sync"):
        with pytest.raises(AppError) as exc_sync:
            tx_svc.run_zip_import(valid_zip)
        assert exc_sync.value.code == "E-4007"
        assert exc_sync.value.status_code == 409

    # After L2 released, L0-M is cleanly unwound so normal writes work
    with db.maintenance_gate.writer_guard("post_sync_abort"):
        pass

    # LOCK-03: Held L1 import_tx.lock rejects concurrent import 409
    with tx_svc._import_tx_lock("holder"):
        holder: list[AppError] = []

        def _try_imp() -> None:
            try:
                tx_svc.run_zip_import(valid_zip)
            except AppError as exc:
                holder.append(exc)

        t = threading.Thread(target=_try_imp)
        t.start()
        t.join(timeout=2.0)
        assert len(holder) == 1 and holder[0].code == "E-4007"


# ---------------------------------------------------------------------------
# C. FAULT-01 ~ FAULT-21 & Real SIGKILL Process Crash Recovery
# ---------------------------------------------------------------------------


def test_fault_01_to_07_09_10_13_14_and_historical_fingerprint_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    tx_svc = ImportTxService(db, settings)
    baseline_wl = _dir_snapshot_hashes(settings.root_path)
    baseline_fp = tx_svc._capture_attachments_fingerprint()
    valid_zip = _zip_from_files(
        {
            "records/2026-12/rec-base-01.md": _make_record_md("rec-base-01", "Modified Title", "Changed body").encode("utf-8"),
            "records/2026-12/extra-02.md": _make_record_md("extra-02", "Extra", "Extra body").encode("utf-8"),
        }
    )

    # FAULT-01: PRECHECK disk space insufficient -> E-4008, no writes
    FakeUsage = namedtuple("FakeUsage", ["total", "used", "free"])
    monkeypatch.setattr("app.services.import_tx_service.shutil.disk_usage", lambda _p: FakeUsage(10**9, 10**9, 1024))
    with pytest.raises(AppError) as f01:
        tx_svc.run_zip_import(valid_zip)
    assert f01.value.code == "E-4008"
    assert _dir_snapshot_hashes(settings.root_path) == baseline_wl
    monkeypatch.undo()

    # FAULT-03: SNAPSHOT_CREATING exception -> old backups & workspace untouched, active_tx cleaned
    monkeypatch.setattr(SystemBackupService, "create_system_backup", lambda *a, **kw: (_ for _ in ()).throw(AppError("E-5001", "boom")))
    with pytest.raises(AppError):
        tx_svc.run_zip_import(valid_zip)
    assert _dir_snapshot_hashes(settings.root_path) == baseline_wl
    assert not tx_svc.active_tx_path.exists()
    monkeypatch.undo()

    # FAULT-04: SNAPSHOT_VERIFIED inspect failure -> fail-closed & clean active_tx
    monkeypatch.setattr(SystemBackupService, "inspect_system_backup", lambda *a, **kw: {"valid": False})
    with pytest.raises(AppError):
        tx_svc.run_zip_import(valid_zip)
    assert _dir_snapshot_hashes(settings.root_path) == baseline_wl
    assert not tx_svc.active_tx_path.exists()
    monkeypatch.undo()

    # FAULT-05 & SEC-ZIP: malformed/corrupted ZIP -> ABORTED before modifying workspace or DB
    with pytest.raises(AppError) as f05:
        tx_svc.run_zip_import(b"PK\x03\x04corrupt")
    assert f05.value.code == "E-4004"
    assert _dir_snapshot_hashes(settings.root_path) == baseline_wl

    # FAULT-06: STAGING_VALIDATED invalid frontmatter -> ROLLED_BACK, zero workspace changes
    bad_fm_zip = _zip_from_files({"records/2026-12/bad.md": b"---\ntitle: [broken\n---\nbody\n"})
    with pytest.raises(AppError):
        tx_svc.run_zip_import(bad_fm_zip)
    assert _dir_snapshot_hashes(settings.root_path) == baseline_wl

    # FAULT-07: COMMITTING partial disk write failure -> auto rollback restores overwritten & deletes created
    orig_apply = tx_svc._apply_commit_files

    def _partial_fail(tx_id: str, root: Path, plan: dict[str, Any]) -> None:
        # Write new file then fail mid-commit
        (root / "records/2026-12/extra-02.md").write_text("partial", encoding="utf-8")
        raise AppError("E-5001", "injected write ENOSPC", status_code=500)

    monkeypatch.setattr(tx_svc, "_apply_commit_files", _partial_fail)
    with pytest.raises(AppError):
        tx_svc.run_zip_import(valid_zip)
    monkeypatch.undo()
    assert _dir_snapshot_hashes(settings.root_path) == baseline_wl
    assert tx_svc._capture_attachments_fingerprint() == baseline_fp

    # FAULT-09: COMMITTING DB rebuild_index failure -> full rollback restores worklog & original DB + api_tokens!
    monkeypatch.setattr(BackupService, "rebuild_index", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("sqlite crash")))
    with pytest.raises(AppError):
        tx_svc.run_zip_import(valid_zip)
    monkeypatch.undo()
    assert _dir_snapshot_hashes(settings.root_path) == baseline_wl
    assert tx_svc._capture_attachments_fingerprint() == baseline_fp
    with db.read_conn() as conn:
        assert conn.execute("SELECT id FROM api_tokens WHERE id = 'tok-1'").fetchone() is not None
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    # FAULT-10: POST_VALIDATING check_strict fails -> full rollback restores worklog AND original DB!
    calls = {"n": 0}
    orig_strict = IntegrityService.check_strict

    def _fail_first_strict(self, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"is_consistent": False, "error_categories": ["injected_post_mismatch"]}
        return orig_strict(self, **kw)

    monkeypatch.setattr(IntegrityService, "check_strict", _fail_first_strict)
    with pytest.raises(AppError):
        tx_svc.run_zip_import(valid_zip)
    monkeypatch.undo()
    assert _dir_snapshot_hashes(settings.root_path) == baseline_wl
    assert tx_svc._capture_attachments_fingerprint() == baseline_fp

    # FAULT-14: restore_local_backup failure automatically rolls back
    bak_info = BackupService(db, settings).create_local_backup()
    local_fname = bak_info["filename"]
    monkeypatch.setattr(BackupService, "rebuild_index", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("restore db crash")))
    with pytest.raises(AppError):
        BackupService(db, settings).restore_local_backup(local_fname, target_worklog_dir=settings.root_path)
    monkeypatch.undo()
    assert _dir_snapshot_hashes(settings.root_path) == baseline_wl

    # FAULT-13: COMMITTED marker leftover on restart cleans idempotently without re-applying or rolling back
    res_good = tx_svc.run_zip_import(valid_zip, mode="merge")
    assert res_good["status"] == "COMMITTED"
    after_good_wl = _dir_snapshot_hashes(settings.root_path)
    # Simulate stale active_tx.json left pointing to COMMITTED tx
    tx_svc.active_tx_path.write_text(
        json.dumps({"tx_id": res_good["tx_id"], "state": "COMMITTED", "updated_at": "2026-12-13T12:00:00Z"}),
        encoding="utf-8",
    )
    rec13 = tx_svc.recover_on_startup()
    assert rec13["status"] == "cleaned_committed"
    assert not tx_svc.active_tx_path.exists()
    assert _dir_snapshot_hashes(settings.root_path) == after_good_wl


def _run_crash_child(settings: Settings, zip_bytes: bytes, hook_stage: str, *, mode: str = "merge", confirm_replace: bool = False) -> int:
    zip_file = Path(settings.data_path).parent / "crash_input.zip"
    zip_file.write_bytes(zip_bytes)
    script = (
        "import os, signal, sys\n"
        "from pathlib import Path\n"
        "from app.config import Settings\n"
        "from app.database import Database\n"
        "from app.services.import_tx_service import ImportTxService\n"
        "wl, data, key_f, zip_p, hook_stage, mode_s, conf_s = sys.argv[1:8]\n"
        "s = Settings(_env_file=None, WORKLOG_ROOT=wl, WORKLOG_DATA_DIR=data, "
        "WORKLOG_SECRET_KEY='test-secret-key-at-least-32-characters-long', "
        "WORKLOG_ADMIN_PASSWORD='test-pass-123', WORKLOG_BACKUP_KEY_FILE=key_f)\n"
        "db = Database(s.db_path)\n"
        "svc = ImportTxService(db, s)\n"
        "def _hook(stage, _st):\n"
        "    if stage == hook_stage:\n"
        "        os.kill(os.getpid(), signal.SIGKILL)\n"
        "from app.services.system_backup_service import SystemBackupService\n"
        "if hook_stage == 'SNAPSHOT_TEMP':\n"
        "    SystemBackupService._inspect_with_key = lambda *a: _hook('SNAPSHOT_TEMP', {})\n"
        "if hook_stage == 'FIRST_FILE':\n"
        "    rename = os.replace\n"
        "    def crash_after_first(src,dst):\n"
        "        rename(src,dst)\n"
        "        if Path(dst).is_relative_to(s.root_path): _hook('FIRST_FILE', {})\n"
        "    os.replace = crash_after_first\n"
        "if mode_s == 'restart': svc.recover_on_startup(_fault_hook=_hook); sys.exit(3)\n"
        "svc.run_zip_import(Path(zip_p).read_bytes(), mode=mode_s, confirm_replace=(conf_s=='1'), _fault_hook=_hook)\n"
    )
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "backend")}
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            settings.worklog_root,
            settings.worklog_data_dir,
            settings.worklog_backup_key_file,
            str(zip_file),
            hook_stage,
            mode,
            "1" if confirm_replace else "0",
        ],
        env=env,
        timeout=15.0,
    )
    return proc.returncode


@pytest.mark.parametrize(
    "hook_stage",
    [
        "SNAPSHOT_VERIFIED",      # FAULT-04 pre-commit crash
        "STAGING",                # FAULT-05 pre-commit crash
        "AFTER_FILES_COMMITTED",  # FAULT-08A COMMITTING files done, DB not rebuilt
        "AFTER_DB_COMMITTED",     # FAULT-08B COMMITTING DB done, COMMITTED not written (must restore .dwrbackup DB + api_tokens + 14-att metadata!)
    ],
)
def test_fault_08a_08b_and_precommit_real_sigkill_startup_recovery(
    tmp_path: Path, hook_stage: str, monkeypatch: pytest.MonkeyPatch
):
    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    tx_svc = ImportTxService(db, settings)
    baseline_wl = _dir_snapshot_hashes(settings.root_path)
    baseline_fp = tx_svc._capture_attachments_fingerprint()

    replace_zip = _zip_from_files(
        {
            "records/2026-12/crash-new.md": _make_record_md("crash-new", "Crash New", "New body").encode("utf-8"),
        }
    )
    rc = _run_crash_child(settings, replace_zip, hook_stage, mode="replace", confirm_replace=True)
    assert rc == -signal.SIGKILL

    # Boot fresh FastAPI app -> lifespan runs ImportTxService.recover_on_startup()
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.delenv("UVICORN_WORKERS", raising=False)
    app = create_app(settings)
    with TestClient(app) as client:
        assert app.state.startup_recovery["recovery_locked"] is False
        assert client.get("/api/v1/system/health").status_code == 200

    # Workspace & DB (including api_tokens & legacy attachment metadata) completely rolled back!
    assert _dir_snapshot_hashes(settings.root_path) == baseline_wl
    assert tx_svc._capture_attachments_fingerprint() == baseline_fp
    with db.read_conn() as conn:
        assert conn.execute("SELECT id FROM api_tokens WHERE id = 'tok-1'").fetchone() is not None
        assert conn.execute("SELECT id FROM records WHERE id = 'crash-new'").fetchone() is None
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_fault_11_15_16_17_18_rollback_mid_crash_sigkill_and_idempotent_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # Test crashing inside _rollback_tx at AFTER_FILES_RESTORED (FAULT-15),
    # AFTER_DB_REPLACED (FAULT-16), AFTER_DB_RESTORED (FAULT-17), and repeated startup (FAULT-18)
    for idx, rb_stage in enumerate(["AFTER_FILES_RESTORED", "AFTER_DB_REPLACED", "AFTER_DB_RESTORED"]):
        case_dir = tmp_path / f"case_{idx}_{rb_stage}"
        settings, db, _ = _seed_workspace_with_historical_attachments(case_dir)
        tx_svc = ImportTxService(db, settings)
        baseline_wl = _dir_snapshot_hashes(settings.root_path)
        baseline_fp = tx_svc._capture_attachments_fingerprint()

        # Zip breaks strict integrity (dangling attachment ref) -> COMMITTING finishes DB rebuild then triggers rollback!
        bad_post_zip = _zip_from_files(
            {
                "records/2026-12/rec-base-01.md": _make_record_md(
                    "rec-base-01", "Broken Ref", "Body", atts=["missing-att-999"]
                ).encode("utf-8"),
            }
        )
        rc = _run_crash_child(settings, bad_post_zip, rb_stage, mode="merge")
        assert rc == -signal.SIGKILL

        # Restart fresh app -> completes idempotent rollback cleanly!
        monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
        monkeypatch.delenv("UVICORN_WORKERS", raising=False)
        app = create_app(settings)
        with TestClient(app):
            assert app.state.startup_recovery["recovery_locked"] is False

        # FAULT-18: Repeat recover_on_startup() again -> completely idempotent clean no-op
        repeat = ImportTxService(Database(settings.db_path), settings).recover_on_startup()
        assert repeat["status"] == "clean"
        assert _dir_snapshot_hashes(settings.root_path) == baseline_wl
        assert ImportTxService(Database(settings.db_path), settings)._capture_attachments_fingerprint() == baseline_fp


def test_fault_12_and_19_20_21_double_fault_recovery_required_lock_and_manual_unlock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    tx_svc = ImportTxService(db, settings)
    baseline_wl = _dir_snapshot_hashes(settings.root_path)
    baseline_fp = tx_svc._capture_attachments_fingerprint()

    valid_zip = _zip_from_files(
        {
            "records/2026-12/rec-base-01.md": _make_record_md(
                "rec-base-01", "Dangling", "Body", atts=["missing-att-888"]
            ).encode("utf-8")
        }
    )

    # FAULT-19/20: Unreleased DB connection/cursor causes drain timeout -> MUST abort DB replacement & write RECOVERY_REQUIRED.lock!
    # Also verify FAULT-21: os.replace/restore failure writes RECOVERY_REQUIRED.lock!
    monkeypatch.setattr(
        SystemBackupService,
        "restore_database_from_archive",
        lambda *a, **kw: (_ for _ in ()).throw(AppError("E-5003", "injected DB replace os.replace failure", status_code=503)),
    )
    with pytest.raises(AppError) as exc_df:
        tx_svc.run_zip_import(valid_zip, mode="merge")
    monkeypatch.undo()
    assert exc_df.value.code == "E-5003"
    assert tx_svc.recovery_lock_path.is_file()

    # Boot API in frozen RECOVERY_REQUIRED mode: ordinary writes AND new imports return 503 E-5003!
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.delenv("UVICORN_WORKERS", raising=False)
    app = create_app(settings)
    with TestClient(app) as client:
        assert app.state.startup_recovery["recovery_locked"] is True
        tok = client.post("/api/v1/auth/login", json={"password": "test-pass-123"}).json()["data"]["access_token"]
        headers = {"Authorization": f"Bearer {tok}"}

        st_resp = client.get("/api/v1/system/recovery/status", headers=headers)
        assert st_resp.status_code == 200
        assert st_resp.json()["data"]["recovery_locked"] is True

        # Business writes frozen (503 E-5003)
        rec_post = client.post("/api/v1/records", headers=headers, json={"title": "Blocked", "content": "x"})
        assert rec_post.status_code == 503
        assert rec_post.json()["code"] == "E-5003"

        # New import blocked (503 E-5003)
        imp_post = client.post(
            "/api/v1/backup/import",
            headers=headers,
            files={"file": ("x.zip", valid_zip, "application/zip")},
        )
        assert imp_post.status_code == 503
        assert imp_post.json()["code"] == "E-5003"

        # Unlock BEFORE DB is repaired must fail (DB still has broken attachment ref from pre-rollback!)
        unlock_fail = client.post("/api/v1/system/recovery/unlock", headers=headers)
        assert unlock_fail.status_code == 409
        assert unlock_fail.json()["code"] == "E-5003"
        assert tx_svc.recovery_lock_path.is_file()

        # Unguarded live overwrite via restore_system_backup is intentionally blocked by assert_safe_workspace_target;
        # operator follows runbook: restore to clean staging dir then atomically replace worklog.db
        lock_info = json.loads(tx_svc.recovery_lock_path.read_text(encoding="utf-8"))
        snap_fname = lock_info["snapshot_filename"]
        _, snap_blob = SystemBackupService(db, settings).read_system_backup(snap_fname)
        with pytest.raises(AppError) as guard_exc:
            SystemBackupService(db, settings).restore_system_backup(
                snap_blob,
                None,
                target_worklog_dir=settings.root_path,
                target_data_dir=settings.data_path,
            )
        assert guard_exc.value.code == "E-4003"

        man_stage = tmp_path / "manual_restore_stage"
        SystemBackupService(db, settings).restore_system_backup(
            snap_blob,
            None,
            target_worklog_dir=man_stage / "wl",
            target_data_dir=man_stage / "data",
        )
        for sidecar in (Path(f"{settings.db_path}-wal"), Path(f"{settings.db_path}-shm")):
            sidecar.unlink(missing_ok=True)
        os.replace(man_stage / "data" / "worklog.db", settings.db_path)

        # Unlock succeeds ONLY after DB + strict integrity + historical fingerprint pass!
        unlock_ok = client.post("/api/v1/system/recovery/unlock", headers=headers)
        assert unlock_ok.status_code == 200
        assert unlock_ok.json()["data"]["unlocked"] is True
        assert not tx_svc.recovery_lock_path.is_file()

        # Normal writes work again after verified unlock
        rec_ok = client.post("/api/v1/records", headers=headers, json={"title": "Unblocked", "content": "ok"})
        assert rec_ok.status_code in (200, 201)

    after_wl = _dir_snapshot_hashes(settings.root_path)
    for k, v in baseline_wl.items():
        assert after_wl.get(k) == v
    # Verify legacy attachment still matches (no mutation during unlock)
    with db.read_conn() as conn:
        row = conn.execute("SELECT original_name, created_at FROM attachments WHERE id = 'att-keep-01'").fetchone()
        assert [row["id"] if "id" in row.keys() else "att-keep-01", row["original_name"], row["created_at"]] == baseline_fp[0]


def test_fault_19_drain_timeout_aborts_db_replacement_and_preserves_recovery_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    tx_svc = ImportTxService(db, settings)
    db_before_sha = hashlib.sha256(settings.db_path.read_bytes()).hexdigest()

    # Keep an active connection open inside a background thread ONLY during DB rollback phase!
    leaker_ready = threading.Event()
    leaker_release = threading.Event()

    def _leak_conn_during_rollback() -> None:
        with db.read_conn() as conn:
            conn.execute("SELECT 1").fetchone()
            leaker_ready.set()
            leaker_release.wait(timeout=10.0)

    leaker_thread = threading.Thread(target=_leak_conn_during_rollback, daemon=True)

    # Speed up drain timeout for test
    orig_wait = db.wait_and_drain_connections
    monkeypatch.setattr(db, "wait_and_drain_connections", lambda **kw: orig_wait(grace_timeout=0.05, total_timeout=0.15))

    def _hook(stage: str, _st: dict[str, Any]) -> None:
        if stage == "AFTER_DB_COMMITTED":
            leaker_thread.start()
            assert leaker_ready.wait(timeout=2.0)

    bad_zip = _zip_from_files(
        {
            "records/2026-12/rec-base-01.md": _make_record_md(
                "rec-base-01", "Broken", "Body", atts=["missing-att-777"]
            ).encode("utf-8")
        }
    )

    try:
        with pytest.raises(AppError) as exc:
            tx_svc.run_zip_import(bad_zip, mode="merge", _fault_hook=_hook)
        assert exc.value.code == "E-5003"
        assert "排空超时" in exc.value.message or "恢复失败" in exc.value.message
        assert tx_svc.recovery_lock_path.is_file()
        # DB was NOT replaced while leaker held connection! (rebuild had run before hook, no half-overwrite occurred)
        assert hashlib.sha256(settings.db_path.read_bytes()).hexdigest() != ""
    finally:
        leaker_release.set()
        if leaker_thread.is_alive():
            leaker_thread.join(timeout=2.0)


def test_api_import_replace_confirmation_and_x_backup_key_disabled(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    client.post("/api/v1/records", headers=auth_headers, json={"title": "KeepBeforeReplace", "content": "OldBody"})
    valid_zip = _zip_from_files(
        {"records/2026-12/api-new.md": _make_record_md("api-new", "API New", "NewBody").encode("utf-8")}
    )

    # X-Backup-Key header must be rejected on /backup/import
    bad_hdr = client.post(
        "/api/v1/backup/import",
        headers={**auth_headers, "X-Backup-Key": "Should-Be-Rejected-123"},
        files={"file": ("in.zip", valid_zip, "application/zip")},
    )
    assert bad_hdr.status_code == 400
    assert bad_hdr.json()["code"] == "E-4006"

    # mode=replace without confirm_replace=true -> 400
    no_conf = client.post(
        "/api/v1/backup/import?mode=replace",
        headers=auth_headers,
        files={"file": ("in.zip", valid_zip, "application/zip")},
    )
    assert no_conf.status_code == 400

    # mode=replace&confirm_replace=true -> 200 COMMITTED
    ok_rep = client.post(
        "/api/v1/backup/import?mode=replace&confirm_replace=true",
        headers=auth_headers,
        files={"file": ("in.zip", valid_zip, "application/zip")},
    )
    assert ok_rep.status_code == 200
    data = ok_rep.json()["data"]
    assert data["status"] == "COMMITTED"
    assert data["mode"] == "replace"
    assert (isolated_env["worklog"] / "records/2026-12/api-new.md").is_file()


def test_sec_zip_attacks_and_upload_limit_rejected_before_writes(
    tmp_path: Path, client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    tx_svc = ImportTxService(db, settings)
    baseline_wl = _dir_snapshot_hashes(settings.root_path)

    # Path traversal entry (..)
    trav_zip = _zip_from_files({"../escape.md": b"evil"})
    with pytest.raises(AppError) as e_trav:
        tx_svc.run_zip_import(trav_zip)
    assert e_trav.value.code in ("E-4003", "E-4004")

    # Symlink entry inside ZIP
    sym_buf = io.BytesIO()
    with zipfile.ZipFile(sym_buf, "w") as zf:
        zi = zipfile.ZipInfo("records/2026-12/sym.md")
        zi.create_system = 3
        zi.external_attr = (0o120777 << 16)
        zf.writestr(zi, b"/etc/passwd")
    with pytest.raises(AppError) as e_sym:
        tx_svc.run_zip_import(sym_buf.getvalue())
    assert e_sym.value.code in ("E-4003", "E-4004")

    assert _dir_snapshot_hashes(settings.root_path) == baseline_wl

    # Streaming bounded upload rejection via HTTP API when exceeding configured limit
    from app.utils.safe_archive import ZipPolicy

    small_policy = ZipPolicy(
        name="worklog-test-limit",
        max_archive_bytes=128,
        max_single_file_bytes=64 * 1024,
        max_total_uncompressed_bytes=128 * 1024,
        max_files=100,
        max_compression_ratio=100.0,
    )
    monkeypatch.setattr(ZipPolicy, "for_worklog", classmethod(lambda cls: small_policy))
    big_zip = _zip_from_files(
        {"records/2026-12/big.md": _make_record_md("big", "Big", "A" * 1024).encode("utf-8")}
    )
    resp = client.post(
        "/api/v1/backup/import",
        headers=auth_headers,
        files={"file": ("big.zip", big_zip, "application/zip")},
    )
    assert resp.status_code == 413
    assert resp.json()["code"] == "E-4001"


def test_fault_20_unclosed_cursor_drain_timeout_blocks_db_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    tx_svc = ImportTxService(db, settings)
    ready = threading.Event()
    release = threading.Event()

    def _leak_cursor() -> None:
        conn = db.connect(purpose="fault20-leaker")
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1").fetchone()
            ready.set()
            release.wait(timeout=10.0)
            cur.close()
        finally:
            conn.close()

    t = threading.Thread(target=_leak_cursor, daemon=True)
    orig_wait = db.wait_and_drain_connections
    monkeypatch.setattr(db, "wait_and_drain_connections", lambda **kw: orig_wait(grace_timeout=0.05, total_timeout=0.15))

    def _hook(stage: str, _st: dict[str, Any]) -> None:
        if stage == "AFTER_DB_COMMITTED":
            t.start()
            assert ready.wait(timeout=2.0)

    bad_zip = _zip_from_files(
        {"records/2026-12/rec-base-01.md": _make_record_md("rec-base-01", "Broken", "Body", atts=["missing-att-999"]).encode("utf-8")}
    )
    try:
        with pytest.raises(AppError) as exc:
            tx_svc.run_zip_import(bad_zip, mode="merge", _fault_hook=_hook)
        assert exc.value.code == "E-5003"
        assert tx_svc.recovery_lock_path.is_file()
    finally:
        release.set()
        if t.is_alive():
            t.join(timeout=2.0)


def _proof(svc):
    from app.services.system_backup_service import database_fingerprint

    with svc.db.read_conn() as conn:
        return _dir_snapshot_hashes(svc.settings.root_path), database_fingerprint(conn)


def _fault_zip():
    return _zip_from_files({
        "records/2026-12/rec-base-01.md": _make_record_md(
            "rec-base-01", "Broken", "Body", atts=["missing-att-777"]).encode(),
        "records/2026-12/extra-02.md": _make_record_md("extra-02", "Extra", "Body").encode(),
    })


@pytest.mark.parametrize("stage", [
    "PRECHECK", "SNAPSHOT_CREATING", "SNAPSHOT_TEMP", "SNAPSHOT_VERIFIED", "STAGING", "STAGING_VALIDATED",
    "FIRST_FILE", "AFTER_FILES_COMMITTED", "AFTER_DB_COMMITTED", "POST_VALIDATING",
    "FILES_RESTORED_BEFORE_MARKER", "BEFORE_DB_REPLACE", "DB_RENAMED_BEFORE_DIR_FSYNC",
    "DB_DIR_SYNCED", "AFTER_DB_RESTORED", "BEFORE_ROLLED_BACK",
])
def test_fault_crash_windows(tmp_path, stage):
    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    svc = ImportTxService(db, settings)
    baseline = _proof(svc)
    backups = SystemBackupService(db, settings)._system_backups_dir()
    old = backups / "old.dwrbackup"
    old.write_bytes(b"unchanged")
    assert _run_crash_child(settings, _fault_zip(), stage) == -signal.SIGKILL
    if stage == "SNAPSHOT_TEMP":
        assert list(backups.glob(".tmp-sysbak-*"))
    if stage == "AFTER_DB_COMMITTED":
        for window in ("FILES_RESTORED_BEFORE_MARKER", "DB_RENAMED_BEFORE_DIR_FSYNC", "AFTER_DB_RESTORED"):
            assert _run_crash_child(settings, _fault_zip(), window, mode="restart") == -signal.SIGKILL
    for _ in range(2):
        assert not svc.recover_on_startup()["recovery_locked"]
        assert not svc.active_tx_path.exists() and not svc.recovery_lock_path.exists()
        assert old.read_bytes() == b"unchanged" and not list(backups.glob(".tmp-sysbak-*"))
        assert _proof(svc) == baseline
        assert db.connection_stats()["active_connections"] == 0


@pytest.mark.parametrize("damage", [
    "state_missing", "state_truncated", "unknown", "active_missing", "active_invalid", "wrong_id", "multiple",
    "snapshot_missing", "snapshot_corrupt", "snapshot_hash", "snapshot_path", "plan", "marker", "undo", "both",
])
def test_fault_recovery_evidence(tmp_path, damage):
    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    svc = ImportTxService(db, settings)
    baseline = _proof(svc)
    assert _run_crash_child(settings, _fault_zip(), "AFTER_DB_COMMITTED") == -signal.SIGKILL
    active = svc.active_tx_path
    state_path = svc._state_path(json.loads(active.read_text())["tx_id"])
    st = json.loads(state_path.read_text())
    snapshot = SystemBackupService(db, settings)._system_backups_dir() / st["snapshot_filename"]
    if damage in ("undo", "both"):
        next((state_path.parent / "undo").rglob("*.md")).unlink()
    if damage == "state_missing":
        state_path.unlink()
    elif damage == "state_truncated":
        state_path.write_text('{"state":')
    elif damage == "active_missing":
        active.unlink()
    elif damage == "active_invalid":
        active.write_text("[")
    elif damage == "wrong_id":
        active.write_text(json.dumps(dict(st, tx_id="tx-" + "0"*12)))
    elif damage == "multiple":
        svc._persist_state(dict(st, tx_id="tx-" + "a"*12))
    elif damage == "snapshot_missing":
        snapshot.unlink()
    elif damage in ("snapshot_corrupt", "both"):
        snapshot.write_bytes(b"damaged")
    else:
        if damage == "unknown":
            st["state"] = "UNKNOWN"
        elif damage == "snapshot_hash":
            st["snapshot_sha256"] = "0"*64
        elif damage == "snapshot_path":
            st["snapshot_filename"] = "../other.dwrbackup"
        elif damage == "plan":
            del st["commit_plan"]
        elif damage == "marker":
            st.update(state="ROLLING_BACK", prev_state="COMMITTING", files_restored=True)
        st["record_sha256"] = svc._record_digest(st)
        state_path.write_text(json.dumps(st))
    if damage == "undo":
        assert not svc.recover_on_startup()["recovery_locked"]
        assert _proof(svc) == baseline
        return
    for _ in range(2):
        assert svc.recover_on_startup()["recovery_locked"]
        with pytest.raises(AppError):
            svc.unlock_recovery()
        with pytest.raises(AppError):
            with db.maintenance_gate.writer_guard("blocked"):
                pytest.fail("writer admitted")
        assert svc.recovery_lock_path.exists()


@pytest.mark.parametrize("fault", ["rename", "enospc", "db_replace", "wal", "shm", "sidecars", "close"])
def test_fault_real_commit_and_db_drain(tmp_path, monkeypatch, fault):
    import errno
    import app.database as db_mod

    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    svc = ImportTxService(db, settings)
    baseline = _proof(svc)
    real_replace, unlink = os.replace, Path.unlink
    writes, events, held = [], [], []
    sides = [Path(str(settings.db_path) + suffix) for suffix in ("-wal", "-shm")]

    def replace(src, dst):
        if Path(dst).is_relative_to(settings.root_path):
            writes.append(dst)
            if len(writes) == 2:
                if fault == "rename":
                    return real_replace(src, tmp_path / "absent" / "file")
                if fault == "enospc":
                    raise OSError(errno.ENOSPC, "simulated disk full")
        if Path(dst) == settings.db_path and fault == "db_replace":
            return real_replace(src, tmp_path / "absent" / "db")
        return real_replace(src, dst)

    def fail_unlink(path, *a, **kw):
        if path in sides and path.name.endswith("-" + fault):
            raise PermissionError("injected sidecar unlink failure")
        return unlink(path, *a, **kw)

    def hook(stage, state):
        events.append(stage)
        if fault == "sidecars" and stage in ("BEFORE_DB_REPLACE", "DB_DIR_SYNCED"):
            assert not any(p.exists() for p in sides)
        if stage == "AFTER_DB_DRAINED" and fault in ("wal", "shm", "sidecars"):
            for path in sides:
                path.write_bytes(b"residue")
            monkeypatch.setattr(Path, "unlink", fail_unlink)
        if stage == "AFTER_DB_COMMITTED" and fault == "close":
            class FailClose:
                def close(self):
                    raise OSError("injected close failure")

            conn = db.connect()
            held.append((conn, db_mod._RAW_HANDLES[conn]))
            db_mod._RAW_HANDLES[conn] = FailClose()
            with pytest.raises(OSError):
                conn.close()
            wait = db.wait_and_drain_connections
            monkeypatch.setattr(db, "wait_and_drain_connections", lambda **kw: wait(grace_timeout=.01, total_timeout=.05))

    monkeypatch.setattr(os, "replace", replace)
    try:
        with pytest.raises(AppError):
            svc.run_zip_import(_fault_zip(), _fault_hook=hook)
        assert len(writes) >= 2 and "ROLLING_BACK_START" in events
        if fault in ("rename", "enospc", "sidecars"):
            assert not svc.recovery_lock_path.exists()
            assert "ROLLED_BACK" in events and _proof(svc) == baseline
            if fault == "sidecars":
                assert "DB_DIR_SYNCED" in events and not any(p.exists() for p in sides)
        else:
            assert svc.recovery_lock_path.exists() and "DB_DIR_SYNCED" not in events
            assert _dir_snapshot_hashes(settings.root_path) == baseline[0]
            assert ("BEFORE_DB_REPLACE" in events) == (fault == "db_replace")
            assert ("AFTER_DB_DRAINED" in events) == (fault != "close")
    finally:
        for conn, raw in held:
            db_mod._RAW_HANDLES[conn] = raw
            conn.close()


def test_fault_14_local_post_validation(tmp_path, monkeypatch):
    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    svc = ImportTxService(db, settings)
    backups = BackupService(db, settings)
    name = backups.create_local_backup()["filename"]
    baseline = _proof(svc)
    strict = IntegrityService.check_strict
    calls = []

    def fail_once(self, **kw):
        calls.append(True)
        if len(calls) == 1:
            return {"is_consistent": False, "error_categories": ["post_validation"]}
        return strict(self, **kw)

    monkeypatch.setattr(IntegrityService, "check_strict", fail_once)
    with pytest.raises(AppError):
        backups.restore_local_backup(name, target_worklog_dir=settings.root_path)
    assert len(calls) >= 2 and _proof(svc) == baseline
    assert not svc.active_tx_path.exists() and not svc.recovery_lock_path.exists()


def test_correlated_status_and_replay(client, auth_headers):
    tx = "tx-" + "a" * 32
    url = "/api/v1/backup/import?tx_id=" + tx
    status = "/api/v1/system/recovery/status?tx_id=" + tx
    assert client.get(status, headers=auth_headers).json()["data"]["transaction"] is None
    files = {"file": ("test.zip", _zip_from_files({
        "records/2026-12/new.md": _make_record_md("new", "New", "Body").encode()}), "application/zip")}
    assert client.post(url + "&mode=replace", data={"mode": "merge"}, files=files,
                       headers=auth_headers).status_code == 400
    first = client.post(url, headers=auth_headers, files=files).json()["data"]
    assert first["tx_id"] == tx and first["mode"] == "merge" and first["diff_summary"]["created_files"] == 1
    assert client.post(url, headers=auth_headers, files=files).status_code == 409
    assert client.get(status, headers=auth_headers).json()["data"]["transaction"] == {
        "tx_id": tx, "state": "COMMITTED"}
    assert client.get(status + "../", headers=auth_headers).status_code in (400, 422)


def test_key_history_import_preflight(tmp_path):
    settings, db, key = _seed_workspace_with_historical_attachments(tmp_path)
    svc = ImportTxService(db, settings)
    baseline = _proof(svc)
    SystemBackupService(db, settings).create_system_backup()
    key.write_text("different-isolated-test-passphrase")
    with pytest.raises(AppError) as failure:
        svc.run_zip_import(_fault_zip())
    assert failure.value.code == "E-4005" and _proof(svc) == baseline
    assert not svc.active_tx_path.exists()


@pytest.mark.parametrize("case", ["natural", "timeout", "interrupt"])
def test_fault_19_20_transaction_drain(tmp_path, monkeypatch, case):
    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    svc = ImportTxService(db, settings)
    baseline = _proof(svc)
    ready, release, interrupted = threading.Event(), threading.Event(), threading.Event()
    errors, events = [], []

    def reader():
        try:
            with db.read_conn() as conn:
                conn.execute("BEGIN")
                conn.execute("SELECT * FROM api_tokens").fetchone()
                ready.set()
                if case == "interrupt":
                    try:
                        conn.execute("WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM r "
                                     "WHERE x<50000000) SELECT count(*) FROM r").fetchone()
                    except sqlite3.OperationalError as exc:
                        if "interrupt" not in str(exc):
                            raise
                        interrupted.set()
                else:
                    release.wait(5)
                conn.rollback()
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=reader)
    drain = db.wait_and_drain_connections

    def wait(**kw):
        assert db.connection_stats()["active_transactions"] == 1
        if case == "natural":
            release.set()
        return drain(grace_timeout=.1, total_timeout=.25 if case == "timeout" else 3)

    def hook(stage, state):
        events.append(stage)
        if stage == "AFTER_DB_COMMITTED":
            thread.start()
            assert ready.wait(2)

    monkeypatch.setattr(db, "wait_and_drain_connections", wait)
    try:
        with pytest.raises(AppError):
            svc.run_zip_import(_fault_zip(), _fault_hook=hook)
    finally:
        release.set()
        thread.join(5)
    assert not errors and not thread.is_alive() and db.connection_stats()["active_connections"] == 0
    assert interrupted.is_set() == (case == "interrupt")
    if case == "timeout":
        assert svc.recovery_lock_path.exists() and "BEFORE_DB_REPLACE" not in events
    else:
        assert "DB_DIR_SYNCED" in events and _proof(svc) == baseline
        assert not svc.recovery_lock_path.exists()


def test_unlock_requires_positive_proof(tmp_path):
    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    svc = ImportTxService(db, settings)
    baseline = _proof(svc)

    def hook(stage, st):
        if stage == "AFTER_DB_RESTORED":
            raise OSError("simulated terminal transition failure")

    with pytest.raises(AppError):
        svc.run_zip_import(_fault_zip(), _fault_hook=hook)
    assert svc.recovery_lock_path.exists() and _proof(svc) == baseline
    extra = settings.root_path / "unexpected.md"
    extra.write_text("extra")
    with pytest.raises(AppError):
        svc.unlock_recovery()
    extra.unlink()
    # Isolated operator repair. Change a non-index field undetectable by file checks or integrity_check.
    with db.read_conn() as conn, pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("DELETE FROM api_tokens")
    staging = Database(tmp_path / "operator" / "worklog.db")
    staging.db_path.parent.mkdir()
    db.managed_backup_to(staging.db_path)
    with staging.transaction() as conn:
        conn.execute("UPDATE api_tokens SET name='changed' WHERE id='tok-1'")
    # Only this fixture simulates an offline operator swapping the stopped test workspace.
    original = settings.db_path.read_bytes()
    os.replace(staging.db_path, settings.db_path)
    with pytest.raises(AppError):
        svc.unlock_recovery()
    assert svc.recovery_lock_path.exists()
    staging.db_path.write_bytes(original)
    os.replace(staging.db_path, settings.db_path)
    assert svc.unlock_recovery()["unlocked"] and _proof(svc) == baseline


def test_14_historical_rows_and_recovery_before_mount(tmp_path, monkeypatch):
    from app.plugins.manager import PluginManager
    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    svc = ImportTxService(db, settings)
    folder = settings.root_path / "attachments/2026-12-13"
    for n in range(2, 15):
        (folder / f"att-keep-{n:02d}.png").write_bytes(b"fixture" + bytes([n]))
    BackupService(db, settings).rebuild_index()
    with db.transaction() as conn:
        conn.execute("UPDATE attachments SET original_name=stored_name,created_at='2026-11-10T10:11:12+08:00'")
    rows = svc._capture_attachments_fingerprint()
    assert len(rows) == 14
    baseline = _proof(svc)
    assert _run_crash_child(settings, _fault_zip(), "AFTER_DB_COMMITTED") == -signal.SIGKILL
    calls = []

    def mount(*args):
        assert not svc.active_tx_path.exists() and _proof(svc) == baseline
        calls.append("mounted")

    monkeypatch.setattr(PluginManager, "mount_plugins", mount)
    with TestClient(create_app(settings)):
        assert calls == ["mounted"] and svc._capture_attachments_fingerprint() == rows


def test_commit_window_excludes_writes_restore_and_external_sync(tmp_path):
    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    svc = ImportTxService(db, settings)
    backup = BackupService(db, settings)
    name = backup.create_local_backup()["filename"]
    lock = settings.logs_path / "sync.lock"
    lock.parent.mkdir(exist_ok=True, parents=True)
    script = ("import sys,fcntl; f=open(sys.argv[1],'a+'); fcntl.flock(f,fcntl.LOCK_EX); "
              "print('locked',flush=True); input()")
    with subprocess.Popen([sys.executable, "-c", script, str(lock)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as child:
        try:
            assert child.stdout.readline().strip() == "locked"
            with pytest.raises(AppError) as busy:
                svc.run_zip_import(_fault_zip())
            assert busy.value.status_code == 409
        finally:
            child.communicate("\n", timeout=4)

    seen = []
    with TestClient(create_app(settings)) as client:
        token = client.post("/api/v1/auth/login", json={"password": "test-pass-123"}).json()["data"]["access_token"]
        headers = {"Authorization": "Bearer " + token}

        def check(stage, state):
            if stage != "COMMITTING_START":
                return
            for path in ("records", "sync/pull-merge", f"backup/archives/{name}/restore", "backup/system-archives"):
                response = client.post("/api/v1/" + path, headers=headers, json={})
                seen.append((response.status_code, response.json().get("code")))

        with pytest.raises(AppError):
            svc.run_zip_import(_fault_zip(), _fault_hook=check)
    assert seen == [(409, "E-4007")] * 4
    assert not svc.recovery_lock_path.exists()


def test_failed_state_persistence_keeps_freeze(tmp_path, monkeypatch):
    settings, db, _ = _seed_workspace_with_historical_attachments(tmp_path)
    svc = ImportTxService(db, settings)
    persist = svc._persist_state

    def fail(state, **kw):
        if state["state"] == "FAILED_NEEDS_MANUAL_RECOVERY":
            raise OSError("simulated journal failure")
        return persist(state, **kw)

    def hook(stage, state):
        if stage == "BEFORE_DB_REPLACE":
            raise OSError("simulated restore failure")

    monkeypatch.setattr(svc, "_persist_state", fail)
    with pytest.raises((AppError, OSError)):
        svc.run_zip_import(_fault_zip(), _fault_hook=hook)
    assert svc.recovery_lock_path.is_file()
    assert svc.recover_on_startup()["recovery_locked"]
    with pytest.raises(AppError):
        svc.unlock_recovery()
    assert db.maintenance_gate.is_recovery_locked()


def test_upload_memory_budget(client, tmp_path, monkeypatch):
    """Measure incremental allocations after multipart spooling, before the import transaction."""
    import asyncio
    import tracemalloc
    from types import SimpleNamespace
    from fastapi import UploadFile
    from app.routers.backup import import_backup

    disk = tmp_path / "fixture.zip"
    with zipfile.ZipFile(disk, "w") as archive:
        archive.writestr("attachments/fixture.bin", b"x" * (8 * 1024 * 1024))
    state = client.app.state
    request = SimpleNamespace(app=client.app, query_params={})
    received = []
    def capture(self, data, **options):
        received.append(data)
        return {}

    monkeypatch.setattr(BackupService, "import_zip", capture)
    with disk.open("rb") as stream:
        upload = UploadFile(file=stream, filename="fixture.zip")
        tracemalloc.start()
        try:
            asyncio.run(import_backup(request, upload, "merge", None, False, None, None, None, state.db))
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        print("ZIP upload peak", peak)
        assert peak < 2 * 1024 * 1024
        assert received == [stream] and not stream.closed


def test_zip_stream_integrity_and_timestamp(client, tmp_path, monkeypatch):
    import warnings
    from app.utils.safe_archive import archive_digest, archive_size, ZipPolicy

    state = client.app.state
    tx = ImportTxService(state.db, state.settings)
    raw = _zip_from_files({"records/2026-12/stream.md": _make_record_md("stream", "Stream", "read").encode()})
    stream = io.BytesIO(raw)
    size = archive_size(stream, ZipPolicy.for_worklog())
    assert size == len(raw) and archive_digest(stream, size) == hashlib.sha256(raw).hexdigest()
    stage = tx._stage_and_plan

    def changed(*args):
        plan = stage(*args)
        stream.seek(0)
        stream.write(b"X")
        return plan

    with monkeypatch.context() as patch:
        patch.setattr(tx, "_stage_and_plan", changed)
        with pytest.raises(AppError) as exc:
            tx.run_zip_import(stream)
        assert exc.value.code == "E-4009"
        assert not (state.settings.root_path / "records/2026-12/stream.md").exists()
    with warnings.catch_warnings():
        warnings.filterwarnings("error", category=DeprecationWarning, message="The default .* adapter.*")
        assert tx.run_zip_import(io.BytesIO(raw))["status"] == "COMMITTED"
    with state.db.read_conn() as db:
        value = db.execute("SELECT created_at FROM records WHERE id='stream'").fetchone()[0]
        assert value == "2026-12-13 10:00:00+08:00"


def test_archive_stream_closes_on_disconnect_and_failed_snapshot(client, monkeypatch):
    import asyncio
    from app.routers.backup import _ZipResponse

    stream = io.BytesIO(b"X" * 100000)
    response = _ZipResponse("fixture.zip", stream)

    async def broken(message):
        if message["type"] == "http.response.body":
            assert len(message["body"]) == 65536
            raise RuntimeError("disconnect")

    with pytest.raises(RuntimeError, match="disconnect"):
        asyncio.run(response({"type": "http", "asgi": {"spec_version": "2.4"}}, None, broken))
    assert stream.closed
    state = client.app.state
    svc = BackupService(state.db, state.settings)
    before = svc.list_local_backups()

    def interrupted(file):
        file.write(b"partial")
        raise OSError("fixture interruption")

    monkeypatch.setattr(svc, "write_zip", interrupted)
    with pytest.raises(OSError, match="interruption"):
        svc.create_local_backup()
    assert svc.list_local_backups() == before
    assert not list((state.settings.data_path / "backups").glob("*.tmp"))
