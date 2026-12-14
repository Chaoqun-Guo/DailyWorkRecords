"""Upgrade only the known pre-v1 schema, under one continuous maintenance lease."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import uuid

from app.config import Settings, assert_safe_workspace_target, get_protected_production_paths, get_settings, paths_overlap
from app.database import (
    CURRENT_SCHEMA_VERSION,
    NOTIFICATION_LOGS_DDL,
    Database,
    SchemaMigrationRequiredError,
    notification_schema_state,
)
from app.exceptions import AppError
from app.services.import_tx_service import ImportTxService
from app.services.sync_service import SyncService
from app.services.system_backup_service import SystemBackupService, database_fingerprint


def _integrity(conn):
    if ([row[0] for row in conn.execute("PRAGMA integrity_check")] != ["ok"]
            or conn.execute("PRAGMA foreign_key_check").fetchone()):
        raise SchemaMigrationRequiredError("完整性或外键检查失败")


def _table_signature(conn, table):
    # These internal names are constants. Hash typed tuples (including rowid gaps
    # used to order same-second deliveries) without loading every log into RAM.
    digest = hashlib.sha256()
    count = 0
    for row in conn.execute(f"SELECT rowid, * FROM {table} ORDER BY rowid"):
        digest.update(hashlib.sha256(repr(tuple(row)).encode()).digest())
        count += 1
    return count, digest.digest()


def _indexes(conn):
    return [row[0] for row in conn.execute(
        "SELECT sql FROM sqlite_master WHERE tbl_name='notification_logs' "
        "AND type='index' AND sql IS NOT NULL ORDER BY name")]


def _rebuild(conn, logs, indexes):
    # DROP TABLE can cascade to other tables. Refuse non-standard dependencies.
    if conn.execute("""
        SELECT 1 FROM sqlite_master AS m, pragma_foreign_key_list(m.name) AS f
        WHERE m.type='table' AND f."table"='notification_logs' COLLATE NOCASE
    """).fetchone():
        raise SchemaMigrationRequiredError("发现引用通知日志的外键")
    conn.execute(NOTIFICATION_LOGS_DDL.replace("notification_logs", "notification_logs_new"))
    conn.execute("""
        INSERT INTO notification_logs_new(rowid,id,channel_id,channel_name,event_type,
                                          status,summary,error_message,created_at)
        SELECT rowid,* FROM notification_logs
    """)
    if logs != _table_signature(conn, "notification_logs_new"):
        raise SchemaMigrationRequiredError("复制的通知记录不一致")
    conn.execute("DROP TABLE notification_logs")
    conn.execute("ALTER TABLE notification_logs_new RENAME TO notification_logs")
    for sql in indexes:
        conn.execute(sql)


def _probe_events(conn):
    conn.execute("SAVEPOINT notification_probe")
    for event in ("plugin_event", "sync_alert", "backup_alert", "system_alert"):
        token = uuid.uuid4().hex
        conn.execute("""
            INSERT INTO notification_logs(id,channel_id,channel_name,event_type,status,created_at)
            VALUES (?,?,?,?,'success',?)
        """, (token, token, token, event, token))
    conn.execute("ROLLBACK TO notification_probe")
    conn.execute("RELEASE notification_probe")


def _upgrade(db, expected_digest=None):
    # L4 and BEGIN IMMEDIATE. No executescript (implicit commit) and no network or
    # filesystem side effects during DDL. SQLite's journal is the atomic undo.
    with db.transaction() as conn:
        state = notification_schema_state(conn)
        if state not in ("legacy", "version_mismatch"):
            raise SchemaMigrationRequiredError("迁移源版本不匹配")
        if expected_digest and database_fingerprint(conn) != expected_digest:
            raise SchemaMigrationRequiredError("备份与当前数据库不一致")
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' "
                        "AND tbl_name='notification_logs'").fetchone():
            raise SchemaMigrationRequiredError("发现自定义通知日志触发器")
        logs = _table_signature(conn, "notification_logs")
        attachments = _table_signature(conn, "attachments")
        indexes = _indexes(conn)
        if state == "legacy":
            _rebuild(conn, logs, indexes)
        # Preserve the two historical milestone upgrades, now inside the backup gate.
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(milestones)")}
        if "source_type" not in columns:
            conn.execute("ALTER TABLE milestones ADD COLUMN source_type TEXT NOT NULL DEFAULT 'custom'")
        if "source_id" not in columns:
            conn.execute("ALTER TABLE milestones ADD COLUMN source_id TEXT")
        conn.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")
        _probe_events(conn)
        _integrity(conn)
        if (notification_schema_state(conn) != "current"
                or _indexes(conn) != indexes
                or logs != _table_signature(conn, "notification_logs")
                or attachments != _table_signature(conn, "attachments")):
            raise SchemaMigrationRequiredError("迁移结果校验失败")
        committed = database_fingerprint(conn)
    with db.read_conn() as conn:
        _integrity(conn)
        if database_fingerprint(conn) != committed:
            raise SchemaMigrationRequiredError("重开库校验失败")
    return {"state": "current", "migrated": True, "logs": logs[0], "attachments": attachments[0]}


def upgrade_restored_database_schema(db_path: Path):
    """Upgrade a separate, offline restore. Its verified archive remains the recovery point."""
    settings = get_settings()
    db_path = Path(db_path)
    protected = get_protected_production_paths() | {settings.data_path, settings.root_path, settings.plugins_path}
    if (db_path.is_symlink() or db_path.name != "worklog.db" or not db_path.is_file()
            or any(paths_overlap(db_path, path) for path in protected)):
        raise SchemaMigrationRequiredError("必须指定与当前工作区隔离的恢复副本")
    db = Database(db_path.resolve())
    with db.maintenance_gate.maintenance_guard("restored_schema"):
        if db.schema_state() == "current":
            return {"state": "current", "migrated": False}
        return _upgrade(db)


def migrate_schema(settings: Settings, *, verify_only=False):
    assert_safe_workspace_target(settings, operation="migrate_schema")
    db = Database(settings.db_path)
    state = db.schema_state()
    if state == "empty":
        raise SchemaMigrationRequiredError("未找到待核验的现有数据库")
    if verify_only:
        return {"state": state, "migrated": False}
    backup = SystemBackupService(db, settings)
    backup._key(None)  # validate file and permissions before taking the maintenance locks
    imports = ImportTxService(db, settings)
    with (db.maintenance_gate.maintenance_guard("migrate_schema") as lease,
          imports._import_tx_lock("migrate_schema"),
          SyncService(db, settings)._sync_lock("migrate_schema")):
        state = db.schema_state()
        if state == "current":
            return {"state": state, "migrated": False}
        if state not in ("legacy", "version_mismatch"):
            raise SchemaMigrationRequiredError("维护窗口内未找到可升级数据库")
        snapshot = backup.create_system_backup(maintenance_lease=lease)
        name, blob = backup.read_system_backup(snapshot["filename"])
        if hashlib.sha256(blob).hexdigest() != snapshot["sha256"]:
            raise SchemaMigrationRequiredError("迁移前备份文件哈希不匹配")
        verified = backup.inspect_system_backup(blob)
        if not verified["valid"] or not verified.get("logical_sha256"):
            raise SchemaMigrationRequiredError("迁移前备份未通过验真")
        lease.verify_active(db.maintenance_gate)
        try:
            return {**_upgrade(db, verified["logical_sha256"]), "snapshot": name}
        except Exception:
            # A failed COMMIT or reopen can leave the outcome uncertain. Never
            # treat a database different from the verified source as rolled back.
            intact = False
            try:
                with db.read_conn() as conn:
                    _integrity(conn)
                    intact = database_fingerprint(conn) == verified["logical_sha256"]
            finally:
                if not intact:
                    imports._write_recovery_lock(
                        {"snapshot_filename": name, "snapshot_sha256": snapshot["sha256"]},
                        "迁移结果待核验，请使用已验证的迁前备份进行隔离恢复核验",
                    )
            raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--action", choices=("migrate-schema",), required=True)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = migrate_schema(get_settings(), verify_only=args.verify_only)
    except Exception as exc:
        # Do not render raw validation errors, SQL, secrets or settings.
        reason = str(exc) if isinstance(exc, SchemaMigrationRequiredError) else (
            exc.code if isinstance(exc, AppError) else type(exc).__name__)
        print(f"迁移中止 ({reason})。请核查版本、密钥文件权限、维护门控和迁前备份。", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0 if result["state"] == "current" else 2


if __name__ == "__main__":
    sys.exit(main())
