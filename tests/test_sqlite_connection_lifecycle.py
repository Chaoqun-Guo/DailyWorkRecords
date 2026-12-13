"""Step 1 tests: Unified SQLite connection/cursor registry, barrier, and owner-controlled drain."""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

import pytest

from app.config import Settings
from app.database import Database, DatabaseMaintenanceBarrierError, _ManagedConnectionProxy, _ManagedCursorProxy
from app.exceptions import AppError
from app.plugins.manager import _PluginDatabaseProxy
from app.services.system_backup_service import SystemBackupService


def _make_db(tmp_path: Path) -> tuple[Database, Settings]:
    wl = tmp_path / "wl"
    data = tmp_path / "data"
    wl.mkdir(parents=True, exist_ok=True)
    data.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        _env_file=None,
        WORKLOG_ROOT=str(wl),
        WORKLOG_DATA_DIR=str(data),
        WORKLOG_SECRET_KEY="test-secret-key-at-least-32-characters-long",
        WORKLOG_ADMIN_PASSWORD="test-pass-123",
    )
    db = Database(settings.db_path)
    db.init_schema()
    return db, settings


def test_connection_cursor_and_transaction_registration_lifecycle(tmp_path: Path):
    db, _ = _make_db(tmp_path)
    assert db.connection_stats()["active_connections"] == 0
    assert db.connection_stats()["open_cursors"] == 0
    assert db.connection_stats()["active_transactions"] == 0

    with db.read_conn() as conn:
        assert isinstance(conn, _ManagedConnectionProxy)
        stats = db.connection_stats()
        assert stats["active_connections"] == 1
        assert stats["active_transactions"] == 0

        cur = conn.cursor()
        assert isinstance(cur, _ManagedCursorProxy)
        assert cur.connection is conn
        assert db.connection_stats()["open_cursors"] == 1
        cur.execute("SELECT 1")
        assert cur.fetchone()[0] == 1
        cur.close()
        assert db.connection_stats()["open_cursors"] == 0

    assert db.connection_stats()["active_connections"] == 0
    assert db.connection_stats()["open_cursors"] == 0

    with db.transaction() as wconn:
        wstats = db.connection_stats()
        assert wstats["active_connections"] == 1
        assert wstats["active_transactions"] == 1
        wconn.execute(
            "INSERT INTO tags (name, color, created_at) VALUES (?, ?, ?)",
            ("t1", "#000000", "2026-12-13T00:00:00Z"),
        )
    assert db.connection_stats()["active_connections"] == 0
    assert db.connection_stats()["active_transactions"] == 0
    assert db.connection_stats()["open_cursors"] == 0


def test_barrier_blocks_new_connections_and_existing_connection_queries_and_cursors(tmp_path: Path):
    db, _ = _make_db(tmp_path)

    with db.read_conn() as open_conn:
        pre_cur = open_conn.cursor()
        assert pre_cur.execute("SELECT 42").fetchone()[0] == 42

        db.begin_maintenance_barrier("unit.test")

        # 1. Existing open connection cannot start a new query or cursor
        with pytest.raises(DatabaseMaintenanceBarrierError):
            open_conn.execute("SELECT 1")
        with pytest.raises(DatabaseMaintenanceBarrierError):
            open_conn.cursor()
        # 2. Existing open cursor cannot start a new query
        with pytest.raises(DatabaseMaintenanceBarrierError):
            pre_cur.execute("SELECT 2")

        # 3. New connections/transactions are blocked
        with pytest.raises(DatabaseMaintenanceBarrierError):
            with db.read_conn():
                pass
        with pytest.raises(DatabaseMaintenanceBarrierError):
            with db.transaction():
                pass
        with pytest.raises(DatabaseMaintenanceBarrierError):
            db.connect(purpose="blocked")

        pre_cur.close()

    # Wait drain succeeds once owner exited & closed
    drained = db.wait_and_drain_connections(grace_timeout=0.5, total_timeout=1.0)
    assert drained["drained"] is True
    assert drained["active_connections"] == 0
    db.end_maintenance_barrier()

    with db.read_conn() as c2:
        assert c2.execute("SELECT 7").fetchone()[0] == 7


def test_native_connection_and_plugin_proxy_escape_blocked(tmp_path: Path):
    db, _ = _make_db(tmp_path)

    with db.read_conn() as conn:
        cur = conn.cursor()
        assert isinstance(cur.connection, _ManagedConnectionProxy)
        with pytest.raises(AttributeError):
            _ = conn.backup  # raw sqlite3 attribute blocked
        with pytest.raises(AttributeError):
            _ = conn._raw  # private raw escape blocked
        with pytest.raises(AttributeError):
            _ = cur._raw

    proxy_ro = _PluginDatabaseProxy(db, "demo-ro", {"db:read"})
    with proxy_ro.read_conn() as pconn:
        assert pconn.execute("SELECT 1").fetchone()[0] == 1
        rcur = pconn.cursor()
        with pytest.raises(AppError) as exc_write:
            rcur.execute("DELETE FROM tags")
        assert exc_write.value.code == "E-1003"
        with pytest.raises(AttributeError):
            _ = pconn._conn
        rcur.close()

    assert db.connection_stats()["active_connections"] == 0


def test_long_read_interrupt_and_owner_self_close(tmp_path: Path):
    db, _ = _make_db(tmp_path)

    entered = threading.Event()
    interrupted_seen = threading.Event()
    owner_exited = threading.Event()
    errors: list[BaseException] = []

    def _long_reader() -> None:
        try:
            with db.read_conn() as conn:
                entered.set()
                try:
                    # Pure SQL recursive computation inside SQLite C engine until interrupted
                    conn.execute(
                        "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r WHERE x < 50000000) "
                        "SELECT count(*) FROM r"
                    ).fetchall()
                except sqlite3.OperationalError:
                    interrupted_seen.set()
        except BaseException as exc:
            errors.append(exc)
        finally:
            owner_exited.set()

    t = threading.Thread(target=_long_reader, daemon=True)
    t.start()
    assert entered.wait(timeout=2.0)

    db.begin_maintenance_barrier("drain.interrupt")
    drained = db.wait_and_drain_connections(grace_timeout=0.15, total_timeout=3.0)
    assert drained["drained"] is True
    assert interrupted_seen.is_set()
    assert owner_exited.wait(timeout=1.0)
    assert not errors
    assert db.connection_stats()["active_connections"] == 0
    db.end_maintenance_barrier()


def test_unreleased_connection_or_cursor_fails_drain_closed_and_close_failure_keeps_nonzero(tmp_path: Path):
    db, _ = _make_db(tmp_path)

    # 1. Background thread holds open connection & cursor without closing -> timeout aborts drain
    hold_release = threading.Event()
    ready = threading.Event()

    def _leaker() -> None:
        with db.read_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT 1").fetchone()
            ready.set()
            hold_release.wait(timeout=5.0)
            cur.close()

    t = threading.Thread(target=_leaker, daemon=True)
    t.start()
    assert ready.wait(timeout=2.0)

    db.begin_maintenance_barrier("drain.timeout")
    with pytest.raises(DatabaseMaintenanceBarrierError) as exc_timeout:
        db.wait_and_drain_connections(grace_timeout=0.05, total_timeout=0.2)
    assert exc_timeout.value.code == "E-5003"
    stats = db.connection_stats()
    assert stats["active_connections"] == 1
    assert stats["open_cursors"] == 1
    db.end_maintenance_barrier()

    hold_release.set()
    t.join(timeout=2.0)
    assert db.connection_stats()["active_connections"] == 0

    # 2. Connection close failure must keep nonzero count (cannot mask leaked raw handle)
    import app.database as db_mod

    conn = db.connect(purpose="close_fail_test")
    real_raw = db_mod._RAW_HANDLES[conn]

    class _BoomRaw:
        def __init__(self, real: sqlite3.Connection) -> None:
            self._real = real

        def __getattr__(self, item):
            return getattr(self._real, item)

        def close(self) -> None:
            raise OSError("simulated close error")

    db_mod._RAW_HANDLES[conn] = _BoomRaw(real_raw)
    with pytest.raises(OSError, match="simulated close error"):
        conn.close()
    assert db.connection_stats()["active_connections"] == 1

    # Restore real close to clean up
    db_mod._RAW_HANDLES[conn] = real_raw
    conn.close()
    assert db.connection_stats()["active_connections"] == 0


def test_race_between_barrier_activation_and_concurrent_readers(tmp_path: Path):
    db, _ = _make_db(tmp_path)
    stop = threading.Event()
    unexpected_errors: list[BaseException] = []

    def _hammer_reader() -> None:
        while not stop.is_set():
            try:
                with db.read_conn() as conn:
                    conn.execute("SELECT count(*) FROM projects").fetchone()
            except DatabaseMaintenanceBarrierError:
                time.sleep(0.005)
            except BaseException as exc:
                unexpected_errors.append(exc)
                break

    workers = [threading.Thread(target=_hammer_reader, daemon=True) for _ in range(4)]
    for w in workers:
        w.start()

    try:
        for i in range(10):
            db.begin_maintenance_barrier(f"race-{i}")
            res = db.wait_and_drain_connections(grace_timeout=0.5, total_timeout=2.0)
            assert res["active_connections"] == 0
            assert res["open_cursors"] == 0
            assert res["active_transactions"] == 0
            # Verify verification-owner scoping blocks others while allowing recovery owner
            db.set_barrier_verification_owner(True)
            with db.read_conn() as vconn:
                assert vconn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            db.set_barrier_verification_owner(False)
            assert db.connection_stats()["active_connections"] == 0
            db.end_maintenance_barrier()
            time.sleep(0.01)
    finally:
        stop.set()
        for w in workers:
            w.join(timeout=2.0)

    assert not unexpected_errors


def test_system_backup_uses_managed_connection_and_respects_barrier(tmp_path: Path):
    db, settings = _make_db(tmp_path)
    secrets_dir = tmp_path / "sec"
    secrets_dir.mkdir(mode=0o700)
    key_p = secrets_dir / "bak.key"
    key_p.write_text("Step1-Managed-Backup-Key-123456", encoding="utf-8")
    import os
    os.chmod(key_p, 0o600)
    settings_with_key = Settings(
        _env_file=None,
        WORKLOG_ROOT=settings.worklog_root,
        WORKLOG_DATA_DIR=settings.worklog_data_dir,
        WORKLOG_SECRET_KEY=settings.worklog_secret_key,
        WORKLOG_ADMIN_PASSWORD=settings.worklog_admin_password,
        WORKLOG_BACKUP_KEY_FILE=str(key_p),
    )
    svc = SystemBackupService(db, settings_with_key)
    out = svc.create_system_backup()
    assert out["db_schema"]["integrity_check"] == "ok"
    assert db.connection_stats()["active_connections"] == 0

    db.begin_maintenance_barrier("block.backup")
    try:
        with pytest.raises(DatabaseMaintenanceBarrierError):
            svc.create_system_backup()
    finally:
        db.end_maintenance_barrier()


def test_same_path_barrier_and_proxy_protocol(tmp_path):
    db, _ = _make_db(tmp_path)
    peer = Database(db.db_path)
    with db.read_conn() as conn:
        cur = conn.execute("SELECT 1 UNION ALL SELECT 2")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM tags")
        assert iter(cur) is cur
        with pytest.raises(TypeError):
            conn.cursor(factory=lambda raw: raw.cursor())
        with pytest.raises(TypeError):
            conn.row_factory = lambda raw, row: row
        peer.begin_maintenance_barrier()
        try:
            assert peer.connection_stats()["active_connections"] == 1
            for op in [cur.fetchone, cur.fetchmany, cur.fetchall, lambda: next(cur),
                       lambda: iter(cur), conn.commit, db.connect]:
                with pytest.raises(DatabaseMaintenanceBarrierError):
                    op()
        finally:
            peer.end_maintenance_barrier()
        assert next(cur)[0] == 1
    plugin = _PluginDatabaseProxy(db, "demo", {"db:read"})
    with plugin.read_conn() as pc:
        rows = pc.execute("SELECT 1")
        assert rows.connection is pc and iter(rows) is rows
        assert next(rows)[0] == 1
    assert not db.connection_stats()["open_cursors"]


def test_owner_close_transaction_leak_and_snapshot_failure(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    db, _ = _make_db(tmp_path)
    conn = db.connect()
    conn.execute("BEGIN IMMEDIATE")
    with ThreadPoolExecutor(1) as ex:
        with pytest.raises(sqlite3.ProgrammingError):
            ex.submit(conn.close).result()
    db.begin_maintenance_barrier()
    try:
        with pytest.raises(DatabaseMaintenanceBarrierError):
            db.wait_and_drain_connections(grace_timeout=0, total_timeout=0.01)
        assert db.connection_stats()["active_transactions"] == 1
        conn.rollback()
        conn.close()
        db.wait_and_drain_connections()
        db.assert_drained()
    finally:
        db.end_maintenance_barrier()
    with pytest.raises((OSError, AppError)):
        db.managed_backup_to(db.db_path)
    assert not db.connection_stats()["active_connections"]


def test_cross_process_reader_blocks_swap(tmp_path):
    import subprocess
    import sys
    db, _ = _make_db(tmp_path)
    code = ("from app.database import Database; from pathlib import Path; import sys;"
            "c=Database(Path(sys.argv[1])).connect(); print(1,flush=True); input(); c.close()")
    with subprocess.Popen([sys.executable, "-c", code, str(db.db_path)], text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        assert child.stdout.readline().strip() == "1"
        db.begin_maintenance_barrier()
        try:
            with pytest.raises(DatabaseMaintenanceBarrierError):
                db.wait_and_drain_connections(grace_timeout=0, total_timeout=0.05)
        finally:
            child.communicate("\n", timeout=4)
            db.end_maintenance_barrier()
