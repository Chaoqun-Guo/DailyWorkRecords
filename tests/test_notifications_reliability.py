"""WM3. Real isolated SQLite/backup work, no remote delivery."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import smtplib
import sqlite3
import subprocess
import sys
import threading

import pytest
from fastapi.testclient import TestClient

from app.cli import migrate
from app.config import get_settings
from app.database import Database, SchemaMigrationRequiredError
from app.exceptions import AppError
from app.repositories.notification_repo import NotificationRepo
from app.schemas.notification import NotificationChannelCreate, NotificationScheduleUpdate
from app.services.notification_service import NotificationService
from app.services.system_backup_service import SystemBackupService, database_fingerprint

CLI = ["--action", "migrate-schema"]
BASE = "/api/v1/notifications"


@pytest.fixture
def legacy(isolated_env):
    db = Database(get_settings().db_path)
    db.init_schema()
    with db.transaction() as c:
        c.execute("DROP TABLE notification_logs")
        c.execute("""CREATE TABLE notification_logs (
            id TEXT PRIMARY KEY, channel_id TEXT, channel_name TEXT NOT NULL,
            event_type TEXT NOT NULL CHECK (event_type IN ('daily_summary', 'overdue_reminder', 'test')),
            status TEXT NOT NULL CHECK (status IN ('success', 'failed')),
            summary TEXT DEFAULT '', error_message TEXT DEFAULT '', created_at TEXT NOT NULL
        )""")
        c.execute("CREATE INDEX idx_notification_logs_created ON notification_logs(created_at DESC)")
        c.execute("CREATE INDEX custom_log ON notification_logs(status) WHERE status='failed'")
        c.execute("PRAGMA user_version=0")
        c.execute("""INSERT INTO notification_logs(rowid,id,channel_id,channel_name,event_type,
                     status,summary,error_message,created_at)
                     VALUES (2,'1',NULL,'邮箱','test','failed',NULL,'failed','2020'),
                            (5,'2','chan','webhook','daily_summary','success','summary',NULL,'2020')""")
        c.executemany("""INSERT INTO attachments VALUES (?,NULL,?,?,'sample','x',5,?)""",
                      [(str(i), f"旧名字{i}", str(i), str(2000+i)) for i in range(14)])
    return db


def _records(db):
    with db.read_conn() as c:
        return [[tuple(row) for row in c.execute(sql)] for sql in (
            "SELECT rowid,* FROM notification_logs ORDER BY rowid",
            "PRAGMA table_info(notification_logs)",
            "SELECT name,sql FROM sqlite_master WHERE type='index' AND tbl_name='notification_logs' ORDER BY name",
            "SELECT * FROM attachments ORDER BY rowid",
        )]


def _digest(db):
    with db.read_conn() as c:
        migrate._integrity(c)
        return database_fingerprint(c)


def test_startup_and_cli_readonly(legacy):
    from app.main import create_app
    before = legacy.db_path.read_bytes()
    with pytest.raises(SchemaMigrationRequiredError, match="app.cli.migrate"):
        with TestClient(create_app()):
            pytest.fail("legacy database was admitted")
    assert migrate.main(CLI + ["--verify-only"]) == 2
    assert legacy.db_path.read_bytes() == before
    assert not (legacy.db_path.parent / "backups").exists()


def test_full_migration_and_isolated_restore(legacy, tmp_path, monkeypatch):
    settings = get_settings()
    before = _records(legacy)
    digest = _digest(legacy)
    original = SystemBackupService.create_system_backup
    captured = []

    def capture(self, *, maintenance_lease):
        maintenance_lease.verify_active(self.db.maintenance_gate)
        captured.append(maintenance_lease)
        return original(self, maintenance_lease=maintenance_lease)

    original_upgrade = migrate._upgrade

    def upgrade(db, expected_digest):
        captured[0].verify_active(db.maintenance_gate)
        assert db.maintenance_gate.current_maintenance_lease() is captured[0]
        assert expected_digest == digest
        assert not migrate.SystemBackupService._exclusive_backup_lock.__name__ in migrate.migrate_schema.__code__.co_names
        return original_upgrade(db, expected_digest)

    with monkeypatch.context() as patch:
        patch.setattr(SystemBackupService, "create_system_backup", capture)
        patch.setattr(migrate, "_upgrade", upgrade)
        result = migrate.migrate_schema(settings)
    assert result["migrated"] and result["logs"] == 2 and result["attachments"] == 14
    assert _records(legacy) == before
    assert migrate.main(CLI + ["--verify-only"]) == 0
    after = _digest(legacy)
    assert migrate.main(CLI) == 0
    assert after == _digest(legacy)
    backup = SystemBackupService(legacy, settings)
    assert len(backup.list_system_backups()) == 1
    _, blob = backup.read_system_backup(result["snapshot"])
    assert backup.inspect_system_backup(blob)["db_user_version"] == 0
    target = tmp_path / "restore"
    backup.restore_system_backup(blob, None, target_worklog_dir=target / "worklog", target_data_dir=target / "data")
    restored = Database(target / "data" / "worklog.db")
    assert _digest(restored) == digest
    assert migrate.upgrade_restored_database_schema(restored.db_path)["migrated"]
    assert _digest(restored) == after
    with pytest.raises(SchemaMigrationRequiredError):
        migrate.upgrade_restored_database_schema(legacy.db_path)
    with legacy.transaction() as c:
        for event in ("plugin_event", "sync_alert", "backup_alert", "system_alert"):
            c.execute("INSERT INTO notification_logs VALUES (?,NULL,'c',?,'success','','','today')", (event, event))
    with pytest.raises(sqlite3.IntegrityError), legacy.transaction() as c:
        c.execute("INSERT INTO notification_logs VALUES ('bad',NULL,'c','test','bad','','','today')")


def test_inconsistent_version_and_ddl(legacy):
    for version, expected in [(1, "legacy"), (0, "version_mismatch")]:
        with legacy.transaction() as c:
            c.execute(f"PRAGMA user_version = {version}")
        assert legacy.schema_state() == expected
        with pytest.raises(SchemaMigrationRequiredError):
            legacy.init_schema()
        assert migrate.main(CLI) == 0
        assert legacy.schema_state() == "current"
    with legacy.transaction() as c:
        c.execute("PRAGMA user_version=2")
    assert migrate.main(CLI) == 1
    with legacy.transaction() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 2
        c.execute("PRAGMA user_version=1")
        c.execute("ALTER TABLE notification_logs ADD COLUMN custom TEXT")
    with pytest.raises(SchemaMigrationRequiredError):
        legacy.init_schema()
    assert migrate.main(CLI) == 1


def test_migration_requires_secret_and_no_nested_l3(legacy):
    settings = get_settings()
    before = _digest(legacy)
    with SystemBackupService(legacy, settings)._exclusive_backup_lock():
        with pytest.raises(AppError) as error:
            migrate.migrate_schema(settings)
        assert error.value.code == "E-4007"
    settings.backup_key_file_path.chmod(0o644)
    assert migrate.main(CLI) == 1
    settings.backup_key_file_path.unlink()
    assert migrate.main(CLI) == 1
    assert _digest(legacy) == before


@pytest.mark.parametrize("stage", ["verify", "ddl", "attachments"])
def test_migration_fault_rollback(legacy, monkeypatch, stage):
    before = _digest(legacy)

    def fail(c, *args):
        if stage == "attachments":
            c.execute("UPDATE attachments SET created_at='wrong'")
            return
        raise RuntimeError("injected")

    if stage == "verify":
        monkeypatch.setattr(SystemBackupService, "inspect_system_backup", fail)
    else:
        monkeypatch.setattr(migrate, "_probe_events", fail)
    assert migrate.main(CLI) == 1
    assert _digest(legacy) == before and legacy.schema_state() == "legacy"
    with legacy.transaction() as c:
        c.execute("INSERT INTO notification_logs VALUES ('ok',NULL,'c','test','success','','','today')")


@pytest.mark.parametrize("function", ["_upgrade", "_probe_events"])
def test_cli_process_exit_before_commit(legacy, function):
    before = _digest(legacy)
    script = f"""
import os
from app.cli import migrate
migrate.{function} = lambda *args: os._exit(87)
migrate.main({CLI!r})
"""
    env = dict(os.environ, PYTHONPATH=str(Path(migrate.__file__).parents[2]))
    proc = subprocess.run([sys.executable, "-B", "-c", script], env=env, timeout=30)
    assert proc.returncode == 87
    assert _digest(legacy) == before
    assert legacy.schema_state() == "legacy"
    assert len(SystemBackupService(legacy, get_settings()).list_system_backups()) == 1


@pytest.fixture
def notifier(client):
    return NotificationService(client.app.state.db, client.app.state.settings)


def test_late_retry_and_claim(notifier, monkeypatch):
    notifier.update_schedule(NotificationScheduleUpdate(
        daily_summary_enabled=True, daily_summary_time="09:00",
        overdue_reminder_enabled=False, overdue_reminder_time="09:00"))
    when = datetime(2026, 11, 1, 10)
    started, release = threading.Event(), threading.Event()
    calls = []

    def deliver(event, title, body):
        calls.append(event)
        started.set()
        assert release.wait(5)
        return dict(sent_count=int(len(calls) > 1), total_channels=1)

    monkeypatch.setattr(notifier, "_dispatch_to_enabled_channels", deliver)
    run = notifier.run_pending_schedules
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(run, when)
        try:
            assert started.wait(5)
            assert run(when)["daily_summary"] == "skipped"
        finally:
            release.set()
        assert pending.result()["daily_summary"]["sent_count"] == 0
    assert run(when + timedelta(seconds=20))["daily_summary"] == "deferred"
    assert run(when + timedelta(minutes=1))["daily_summary"]["sent_count"] == 1
    assert run(when + timedelta(hours=1))["daily_summary"] == "skipped"
    assert calls == ["daily_summary"] * 2


def test_alert_cooldown_and_recovery(notifier, monkeypatch):
    files = [notifier.settings.logs_path / "sync-state.json",
             notifier.settings.data_path / "backups/system/.last_backup_status.json"]
    sent = []

    def deliver(event, title, body):
        assert "private-example" not in body
        sent.append(event)
        return dict(sent_count=1, total_channels=1)

    monkeypatch.setattr(notifier, "_dispatch_to_enabled_channels", deliver)
    for i, status in enumerate(("failed", "failed", "success", "failed")):
        for f in files:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(dict(status=status, error_message="private-example")))
        notifier.run_pending_schedules(datetime(2026, 11, 1, 10, i))
    assert sent == ["sync_alert", "backup_alert"] * 2


def test_plain_smtp_log_failure_and_trigger_contract(client, auth_headers, notifier, monkeypatch):
    def post():
        return client.post(BASE + "/trigger", headers=auth_headers, json={"event_type": "daily_summary"})

    assert post().status_code == 409
    calls = []

    class SMTP:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def login(self, *a): pass
        def send_message(self, msg): calls.append(msg)

    monkeypatch.setattr(smtplib, "SMTP", SMTP)
    monkeypatch.setattr(NotificationRepo, "insert_log", lambda *a: 1 / 0)
    notifier.create_channel(NotificationChannelCreate(name="test", channel_type="email",
        config=dict(smtp_host="mail.invalid", smtp_port=25, smtp_user="from@example.org",
                    smtp_pass="synthetic", to_email="to@example.org", use_ssl=False, use_starttls=False)))
    assert post().json()["data"]["sent_count"] == 1 and len(calls) == 1
    monkeypatch.setattr(SMTP, "login", lambda *a: 1 / 0)
    response = post()
    assert response.status_code == 502 and response.json()["data"]["failed_count"] == 1


def test_summary_over_a_hundred(notifier):
    with notifier.db.transaction() as c:
        c.executemany("""INSERT INTO records(id,type,title,status,source,record_date,created_at,updated_at,file_path)
            VALUES (?, 'note', ?, 'active', 'manual', '2026-11-01', '2026', '2026', ?)""",
            [(str(i), f"sample-{i:03}", f"{i}.md") for i in range(105)])
    body = notifier.build_daily_summary("2026-11-01")[1]
    assert body.count("sample-") == 105


def test_legacy_record_links_survive_schema_upgrade(legacy):
    row = (301, "legacy-source", "task", "legacy-target", "2025-01-01")
    with legacy.transaction() as db:
        db.execute("""INSERT INTO records(id,record_date,created_at,updated_at,file_path)
                      VALUES ('legacy-source','2025-01-01','a','b','records/legacy.md')""")
        db.execute("""INSERT INTO tasks(id,title,created_at,updated_at,file_path)
                      VALUES ('legacy-target','old','a','b','tasks/legacy.md')""")
        db.execute("INSERT INTO record_relations VALUES (?,?,?,?,?)", row)
    assert migrate.main(CLI) == 0
    assert migrate.main(CLI + ["--verify-only"]) == 0
    with legacy.read_conn() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        assert [tuple(r) for r in db.execute("SELECT * FROM record_relations")] == [row]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
