"""SQLite database management, 17-item DDL initialization, and write locking."""

from __future__ import annotations

import asyncio
import fcntl
import os
import re
import sqlite3
import threading
import time
import weakref
from collections import deque
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterator

from fastapi import Request

from app.exceptions import AppError

CURRENT_SCHEMA_VERSION = 1
_ADDED_EVENTS = ", 'plugin_event', 'sync_alert', 'backup_alert', 'system_alert'"
NOTIFICATION_LOGS_DDL = f"""CREATE TABLE notification_logs (
    id              TEXT PRIMARY KEY,
    channel_id      TEXT,
    channel_name    TEXT NOT NULL,
    event_type      TEXT NOT NULL CHECK (event_type IN ('daily_summary', 'overdue_reminder', 'test'{_ADDED_EVENTS})),
    status          TEXT NOT NULL CHECK (status IN ('success', 'failed')),
    summary         TEXT DEFAULT '',
    error_message   TEXT DEFAULT '',
    created_at      TEXT NOT NULL
)"""


class SchemaMigrationRequiredError(RuntimeError):
    """Never run a migration as a side effect of starting the server."""

    def __init__(self, reason: str):
        super().__init__(f"{reason}。请先运行 python -m app.cli.migrate --action migrate-schema --verify-only，"
                         "确认版本并获授权后再去掉 --verify-only 执行迁移")


def _ddl_tokens(sql):
    # Preserve SQL literals exactly. Never infer compatibility from keywords in a comment.
    return [s if s.startswith("'") else s.lower()
            for s in re.findall(r"'(?:''|[^'])*'|\w+|[^\s]", sql.replace('"notification_logs"', 'notification_logs'))]


def notification_schema_state(conn) -> str:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0, CURRENT_SCHEMA_VERSION):
        raise SchemaMigrationRequiredError(f"不支持的 user_version={version}，禁止降级")
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='notification_logs'").fetchone()
    if not row:
        if not version and not conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
            return "empty"
        raise SchemaMigrationRequiredError("非空库缺少 notification_logs，请核验恢复点")
    ddl = _ddl_tokens(row[0])
    if ddl == _ddl_tokens(NOTIFICATION_LOGS_DDL):
        return "current" if version == CURRENT_SCHEMA_VERSION else "version_mismatch"
    if ddl == _ddl_tokens(NOTIFICATION_LOGS_DDL.replace(_ADDED_EVENTS, "")):
        return "legacy"
    raise SchemaMigrationRequiredError("未知 notification_logs 表结构，拒绝自动重建")


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS projects (
    id              TEXT PRIMARY KEY,
    name            TEXT    NOT NULL,
    slug            TEXT    NOT NULL UNIQUE,
    description     TEXT    DEFAULT '',
    status          TEXT    NOT NULL DEFAULT 'active'
                        CHECK (status IN ('active', 'paused', 'completed', 'archived')),
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    archived_at     TEXT,
    is_deleted      INTEGER NOT NULL DEFAULT 0,
    deleted_at      TEXT,
    file_path       TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_projects_status     ON projects(status)     WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_projects_slug       ON projects(slug)       WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_projects_deleted    ON projects(is_deleted);

CREATE TABLE IF NOT EXISTS tasks (
    id              TEXT PRIMARY KEY,
    title           TEXT    NOT NULL,
    description     TEXT    DEFAULT '',
    project_id      TEXT,
    status          TEXT    NOT NULL DEFAULT 'todo'
                        CHECK (status IN ('todo', 'doing', 'done', 'cancelled')),
    priority        TEXT    NOT NULL DEFAULT 'P2'
                        CHECK (priority IN ('P0', 'P1', 'P2', 'P3')),
    due_date        TEXT,
    completed_at    TEXT,
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    is_deleted      INTEGER NOT NULL DEFAULT 0,
    deleted_at      TEXT,
    file_path       TEXT    NOT NULL,
    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_status       ON tasks(status)      WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_tasks_project      ON tasks(project_id)  WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_tasks_priority     ON tasks(priority)    WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_tasks_due_date     ON tasks(due_date)    WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_tasks_deleted      ON tasks(is_deleted);

CREATE TABLE IF NOT EXISTS problems (
    id              TEXT PRIMARY KEY,
    title           TEXT    NOT NULL,
    phenomenon      TEXT    DEFAULT '',
    root_cause      TEXT    DEFAULT '',
    solution        TEXT    DEFAULT '',
    status          TEXT    NOT NULL DEFAULT 'open'
                        CHECK (status IN ('open', 'investigating', 'resolved')),
    project_id      TEXT,
    severity        TEXT    NOT NULL DEFAULT 'medium'
                        CHECK (severity IN ('low', 'medium', 'high', 'critical')),
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    resolved_at     TEXT,
    is_deleted      INTEGER NOT NULL DEFAULT 0,
    deleted_at      TEXT,
    file_path       TEXT    NOT NULL,
    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_problems_status    ON problems(status)     WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_problems_project   ON problems(project_id) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_problems_severity  ON problems(severity)   WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_problems_deleted   ON problems(is_deleted);

CREATE TABLE IF NOT EXISTS records (
    id              TEXT PRIMARY KEY,
    type            TEXT    NOT NULL DEFAULT 'note'
                        CHECK (type IN ('note', 'log', 'snippet', 'meeting', 'idea', 'inbox')),
    title           TEXT    NOT NULL DEFAULT '',
    project_id      TEXT,
    task_id         TEXT,
    problem_id      TEXT,
    status          TEXT    NOT NULL DEFAULT 'active'
                        CHECK (status IN ('active', 'inbox', 'organized', 'archived')),
    source          TEXT    NOT NULL DEFAULT 'manual'
                        CHECK (source IN ('inbox', 'manual', 'backfill')),
    record_date     TEXT    NOT NULL,
    is_deleted      INTEGER NOT NULL DEFAULT 0,
    deleted_at      TEXT,
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    file_path       TEXT    NOT NULL,
    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE SET NULL,
    FOREIGN KEY (task_id)    REFERENCES tasks(id)    ON DELETE SET NULL,
    FOREIGN KEY (problem_id) REFERENCES problems(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_records_date       ON records(record_date) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_records_type       ON records(type)        WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_records_project    ON records(project_id)  WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_records_task       ON records(task_id)     WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_records_problem    ON records(problem_id)  WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_records_source     ON records(source)      WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_records_status     ON records(status)      WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_records_deleted    ON records(is_deleted);

CREATE TABLE IF NOT EXISTS attachments (
    id              TEXT PRIMARY KEY,
    record_id       TEXT,
    original_name   TEXT    NOT NULL,
    stored_name     TEXT    NOT NULL,
    file_path       TEXT    NOT NULL,
    mime_type       TEXT    NOT NULL,
    size_bytes      INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT    NOT NULL,
    FOREIGN KEY (record_id) REFERENCES records(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_attachments_record ON attachments(record_id);

CREATE TABLE IF NOT EXISTS tags (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL UNIQUE,
    color           TEXT    DEFAULT '#607D8B',
    created_at      TEXT    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_tags_name ON tags(name);

CREATE TABLE IF NOT EXISTS record_tags (
    record_id       TEXT    NOT NULL,
    tag_id          INTEGER NOT NULL,
    PRIMARY KEY (record_id, tag_id),
    FOREIGN KEY (record_id) REFERENCES records(id) ON DELETE CASCADE,
    FOREIGN KEY (tag_id)    REFERENCES tags(id)    ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_record_tags_tag ON record_tags(tag_id);

CREATE TABLE IF NOT EXISTS record_relations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id       TEXT    NOT NULL,
    target_type     TEXT    NOT NULL
                        CHECK (target_type IN ('task', 'project', 'problem')),
    target_id       TEXT    NOT NULL,
    created_at      TEXT    NOT NULL,
    UNIQUE (record_id, target_type, target_id),
    FOREIGN KEY (record_id) REFERENCES records(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_record_relations_record ON record_relations(record_id);
CREATE INDEX IF NOT EXISTS idx_record_relations_target ON record_relations(target_type, target_id);

CREATE TABLE IF NOT EXISTS milestones (
    id              TEXT PRIMARY KEY,
    project_id      TEXT    NOT NULL,
    title           TEXT    NOT NULL,
    description     TEXT    DEFAULT '',
    target_date     TEXT,
    status          TEXT    NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'completed', 'missed')),
    source_type     TEXT    NOT NULL DEFAULT 'custom'
                        CHECK (source_type IN ('custom', 'task', 'record', 'problem', 'timeline')),
    source_id       TEXT,
    completed_at    TEXT,
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_milestones_project ON milestones(project_id);

CREATE TABLE IF NOT EXISTS report_metadata (
    id              TEXT PRIMARY KEY,
    type            TEXT    NOT NULL
                        CHECK (type IN ('daily', 'weekly', 'monthly', 'project')),
    report_date     TEXT    NOT NULL,
    start_date      TEXT,
    end_date        TEXT,
    project_id      TEXT,
    version         INTEGER NOT NULL DEFAULT 1,
    status          TEXT    NOT NULL DEFAULT 'draft'
                        CHECK (status IN ('draft', 'final', 'edited')),
    file_path       TEXT    NOT NULL,
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_report_type_date ON report_metadata(type, report_date);
CREATE INDEX IF NOT EXISTS idx_report_project   ON report_metadata(project_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_report_unique_daily
    ON report_metadata(type, report_date) WHERE type = 'daily';

CREATE TABLE IF NOT EXISTS record_versions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type     TEXT    NOT NULL DEFAULT 'record'
                        CHECK (entity_type IN ('record', 'report', 'knowledge')),
    record_id       TEXT    NOT NULL,
    version_number  INTEGER NOT NULL,
    file_path       TEXT    NOT NULL,
    change_summary  TEXT    DEFAULT '',
    source          TEXT    DEFAULT 'manual-edited',
    created_at      TEXT    NOT NULL,
    UNIQUE (entity_type, record_id, version_number)
);

CREATE INDEX IF NOT EXISTS idx_record_versions_record ON record_versions(entity_type, record_id);

CREATE TABLE IF NOT EXISTS sync_status (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    last_sync_at    TEXT,
    status          TEXT    NOT NULL DEFAULT 'idle'
                        CHECK (status IN ('idle', 'running', 'success', 'failed')),
    error_message   TEXT    DEFAULT '',
    files_synced    INTEGER NOT NULL DEFAULT 0,
    files_failed    INTEGER NOT NULL DEFAULT 0,
    duration_ms     INTEGER DEFAULT 0,
    created_at      TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sync_status_time ON sync_status(last_sync_at);

CREATE TABLE IF NOT EXISTS knowledge_articles (
    id              TEXT PRIMARY KEY,
    type            TEXT    NOT NULL DEFAULT 'article'
                        CHECK (type IN ('memory', 'article')),
    title           TEXT    NOT NULL,
    project_id      TEXT,
    reading_status  TEXT    NOT NULL DEFAULT 'unread'
                        CHECK (reading_status IN ('unread', 'reading', 'read')),
    source_url      TEXT    DEFAULT '',
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    is_deleted      INTEGER NOT NULL DEFAULT 0,
    deleted_at      TEXT,
    file_path       TEXT    NOT NULL,
    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_knowledge_type    ON knowledge_articles(type)       WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_knowledge_project ON knowledge_articles(project_id) WHERE is_deleted = 0;

CREATE TABLE IF NOT EXISTS knowledge_tags (
    article_id      TEXT    NOT NULL,
    tag_id          INTEGER NOT NULL,
    PRIMARY KEY (article_id, tag_id),
    FOREIGN KEY (article_id) REFERENCES knowledge_articles(id) ON DELETE CASCADE,
    FOREIGN KEY (tag_id)     REFERENCES tags(id)               ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS wikilinks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_type     TEXT    NOT NULL CHECK (source_type IN ('record', 'knowledge', 'problem', 'project')),
    source_id       TEXT    NOT NULL,
    target_title    TEXT    NOT NULL,
    target_type     TEXT,
    target_id       TEXT,
    created_at      TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_wikilinks_source ON wikilinks(source_type, source_id);
CREATE INDEX IF NOT EXISTS idx_wikilinks_target ON wikilinks(target_type, target_id);

CREATE VIRTUAL TABLE IF NOT EXISTS records_fts USING fts5(
    id UNINDEXED,
    title,
    content,
    tags,
    tokenize = 'unicode61'
);

CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
    id UNINDEXED,
    title,
    content,
    tags,
    tokenize = 'unicode61'
);

CREATE VIRTUAL TABLE IF NOT EXISTS problems_fts USING fts5(
    id UNINDEXED,
    title,
    phenomenon,
    root_cause,
    solution,
    tokenize = 'unicode61'
);

CREATE VIRTUAL TABLE IF NOT EXISTS tasks_fts USING fts5(
    id UNINDEXED,
    title,
    description,
    content,
    tokenize = 'unicode61'
);

CREATE VIRTUAL TABLE IF NOT EXISTS reports_fts USING fts5(
    id UNINDEXED,
    title,
    content,
    tokenize = 'unicode61'
);

CREATE TABLE IF NOT EXISTS app_config (
    key             TEXT PRIMARY KEY,
    value           TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS api_tokens (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    token_prefix    TEXT NOT NULL,
    token_hash      TEXT NOT NULL UNIQUE,
    scope           TEXT NOT NULL DEFAULT 'ingest:write',
    expires_at      TEXT,
    last_used_at    TEXT,
    revoked_at      TEXT,
    created_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_api_tokens_hash ON api_tokens(token_hash);

CREATE TABLE IF NOT EXISTS notification_channels (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    channel_type    TEXT NOT NULL CHECK (channel_type IN ('feishu', 'dingtalk', 'webhook', 'email')),
    config_json     TEXT NOT NULL,
    is_enabled      INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

""" + NOTIFICATION_LOGS_DDL + """;

CREATE INDEX IF NOT EXISTS idx_notification_logs_created ON notification_logs(created_at DESC);

CREATE TABLE IF NOT EXISTS share_links (
    id              TEXT PRIMARY KEY,
    share_code      TEXT NOT NULL UNIQUE,
    entity_type     TEXT NOT NULL CHECK (entity_type IN ('record', 'knowledge', 'report')),
    entity_id       TEXT NOT NULL,
    title_snapshot  TEXT NOT NULL DEFAULT '',
    password_hash   TEXT NOT NULL DEFAULT '',
    expires_at      TEXT,
    view_count      INTEGER NOT NULL DEFAULT 0,
    revoked_at      TEXT,
    created_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_share_links_code   ON share_links(share_code);
CREATE INDEX IF NOT EXISTS idx_share_links_entity ON share_links(entity_type, entity_id);
""" + f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}; COMMIT;"


_RAW_HANDLES: weakref.WeakKeyDictionary[Any, Any] = weakref.WeakKeyDictionary()
_CURSOR_OWNERS: weakref.WeakKeyDictionary[Any, Any] = weakref.WeakKeyDictionary()


def _get_raw_handle(proxy: Any) -> Any:
    raw = _RAW_HANDLES.get(proxy)
    if raw is None:
        raise sqlite3.ProgrammingError("Cannot operate on a closed or unregistered SQLite handle.")
    return raw


class DatabaseMaintenanceBarrierError(AppError):
    """Raised when DB operations are blocked by active maintenance/recovery barrier."""

    def __init__(self, message: str = "数据库处于维护恢复屏障状态，暂停访问", detail: str = "") -> None:
        super().__init__("E-5003", message, status_code=503, detail=detail)


def _read_authorizer(action, arg1, arg2, _database, _source):
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA and arg1.lower() == "query_only" and arg2 is not None:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _owner():
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    return os.getpid(), threading.current_thread(), task


class _ManagedCursorProxy:
    """Tracked SQLite cursor proxy enforcing maintenance barrier and cursor lifecycle."""

    def __init__(self, parent_conn: _ManagedConnectionProxy, raw_cursor: sqlite3.Cursor, cursor_id: int) -> None:
        _RAW_HANDLES[self] = raw_cursor
        _CURSOR_OWNERS[self] = parent_conn
        object.__setattr__(self, "_cursor_id", cursor_id)
        object.__setattr__(self, "_closed", False)

    @property
    def connection(self) -> _ManagedConnectionProxy:
        return _CURSOR_OWNERS[self]

    @property
    def lastrowid(self) -> int | None:
        return _get_raw_handle(self).lastrowid

    @property
    def rowcount(self) -> int:
        return _get_raw_handle(self).rowcount

    @property
    def description(self) -> Any:
        return _get_raw_handle(self).description

    @property
    def arraysize(self) -> int:
        return _get_raw_handle(self).arraysize

    @arraysize.setter
    def arraysize(self, value: int) -> None:
        _get_raw_handle(self).arraysize = value

    def _run_guarded(self, fn_name: str, *args: Any) -> Any:
        parent = _CURSOR_OWNERS[self]
        db = _RAW_HANDLES_DB[parent]
        if fn_name not in {"execute", "executemany", "executescript", "fetchone", "fetchmany", "fetchall", "__next__"}:
            raise AttributeError(fn_name)
        raw_cur = _get_raw_handle(self)
        db._begin_query(parent, self)
        started = time.perf_counter()
        try:
            res = getattr(raw_cur, fn_name)(*args)
            db._sync_conn_tx_state(parent)
            return self if res is raw_cur else res
        finally:
            db._end_query(parent)
            if fn_name != "__next__":
                db.observe_query(fn_name, time.perf_counter() - started, args[0] if args else None)

    def execute(self, sql: str, parameters: Any = ()) -> _ManagedCursorProxy:
        self._run_guarded("execute", sql, parameters)
        return self

    def executemany(self, sql: str, seq_of_parameters: Any) -> _ManagedCursorProxy:
        self._run_guarded("executemany", sql, seq_of_parameters)
        return self

    def executescript(self, sql_script: str) -> _ManagedCursorProxy:
        self._run_guarded("executescript", sql_script)
        return self

    def fetchone(self) -> Any:
        return self._run_guarded("fetchone")

    def fetchmany(self, size: int | None = None) -> list[Any]:
        return self._run_guarded("fetchmany", *(() if size is None else (size,)))

    def fetchall(self) -> list[Any]:
        return self._run_guarded("fetchall")

    def __iter__(self) -> Iterator[Any]:
        parent = self.connection
        db = _RAW_HANDLES_DB[parent]
        db._begin_query(parent, self)
        db._end_query(parent)
        return self

    def __next__(self) -> Any:
        return self._run_guarded("__next__")

    def close(self) -> None:
        if self._closed:
            return
        self.connection._check_owner()
        _get_raw_handle(self).close()
        object.__setattr__(self, "_closed", True)
        parent = _CURSOR_OWNERS.get(self)
        if parent is not None:
            parent._unregister_cursor(self._cursor_id)

    def __del__(self) -> None:
        try:
            if not getattr(self, "_closed", True):
                self.close()
        except Exception:
            pass

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(f"_ManagedCursorProxy 禁止直接透传未授权属性: {name}")


_RAW_HANDLES_DB: weakref.WeakKeyDictionary[Any, Any] = weakref.WeakKeyDictionary()


class _ManagedConnectionProxy:
    """Tracked SQLite connection proxy blocking unguarded raw queries and cross-thread closes."""

    def __init__(
        self,
        db: Database,
        raw_conn: sqlite3.Connection,
        conn_id: int,
        owner_thread_id: int,
        owner_thread_name: str,
        purpose: str,
    ) -> None:
        self._owner = _owner()
        _RAW_HANDLES[self] = raw_conn
        _RAW_HANDLES_DB[self] = db
        object.__setattr__(self, "_conn_id", conn_id)
        object.__setattr__(self, "_owner_thread_id", owner_thread_id)
        object.__setattr__(self, "_owner_thread_name", owner_thread_name)
        object.__setattr__(self, "_purpose", purpose)
        object.__setattr__(self, "_closed", False)
        object.__setattr__(self, "_cursor_refs", {})

    @property
    def row_factory(self) -> Any:
        return _get_raw_handle(self).row_factory

    @row_factory.setter
    def row_factory(self, factory: Any) -> None:
        if factory is not None and factory is not sqlite3.Row:
            raise TypeError("Only built-in row factories are supported")
        self._check_owner()
        _get_raw_handle(self).row_factory = factory

    @property
    def in_transaction(self) -> bool:
        return bool(_get_raw_handle(self).in_transaction)

    @property
    def total_changes(self) -> int:
        return int(_get_raw_handle(self).total_changes)

    @property
    def isolation_level(self) -> Any:
        return _get_raw_handle(self).isolation_level

    @isolation_level.setter
    def isolation_level(self, level: Any) -> None:
        with self._operation():
            _get_raw_handle(self).isolation_level = level

    @property
    def closed(self) -> bool:
        return bool(self._closed)

    def _check_owner(self) -> None:
        if self._owner != _owner():
            raise sqlite3.ProgrammingError("SQLite handle belongs to a different execution context")

    @contextmanager
    def _operation(self, *, cleanup: bool = False):
        db = _RAW_HANDLES_DB[self]
        db._begin_query(self, None, cleanup=cleanup)
        try:
            yield
        finally:
            db._end_query(self)

    def _register_cursor(self, cur: _ManagedCursorProxy) -> None:
        self._cursor_refs[cur._cursor_id] = weakref.ref(cur)

    def _unregister_cursor(self, cursor_id: int) -> None:
        self._cursor_refs.pop(cursor_id, None)
        _RAW_HANDLES_DB[self]._unregister_cursor_record(cursor_id)

    def cursor(self, factory: Any = None) -> _ManagedCursorProxy:
        return _RAW_HANDLES_DB[self]._create_managed_cursor(self, factory=factory)

    def execute(self, sql: str, parameters: Any = ()) -> _ManagedCursorProxy:
        cur = self.cursor()
        try:
            cur.execute(sql, parameters)
            return cur
        except Exception:
            try:
                cur.close()
            except Exception:
                pass
            raise

    def executemany(self, sql: str, seq_of_parameters: Any) -> _ManagedCursorProxy:
        cur = self.cursor()
        try:
            cur.executemany(sql, seq_of_parameters)
            return cur
        except Exception:
            try:
                cur.close()
            except Exception:
                pass
            raise

    def executescript(self, sql_script: str) -> _ManagedCursorProxy:
        cur = self.cursor()
        try:
            cur.executescript(sql_script)
            return cur
        except Exception:
            try:
                cur.close()
            except Exception:
                pass
            raise

    def commit(self) -> None:
        if self._closed:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        with self._operation():
            _get_raw_handle(self).commit()

    def rollback(self) -> None:
        # Owners may still unwind existing transactions while admission is closed.
        with self._operation(cleanup=True):
            _get_raw_handle(self).rollback()

    def interrupt(self) -> None:
        with _RAW_HANDLES_DB[self]._registry_cond:
            if not self._closed:
                _get_raw_handle(self).interrupt()

    def close(self) -> None:
        if self._closed:
            return
        self._check_owner()
        db = _RAW_HANDLES_DB[self]
        with db._registry_cond:
            if db._conn_records[self._conn_id]["in_flight_queries"]:
                raise sqlite3.ProgrammingError("SQLite operation still active")
            for ref in list(self._cursor_refs.values()):
                cur = ref()
                if cur is not None:
                    cur.close()
            _get_raw_handle(self).close()
            self._closed = True
            db._unregister_connection(self._conn_id)

    def __enter__(self) -> _ManagedConnectionProxy:
        if self._closed:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        return self

    def __exit__(self, exc_type: Any, _exc_val: Any, _exc_tb: Any) -> None:
        if self._closed:
            return
        if exc_type is None:
            self.commit()
        else:
            self.rollback()

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(f"_ManagedConnectionProxy 禁止直接访问未受控原生连接属性: {name}")


class _DatabaseRegistry(type):
    """One lifecycle per canonical live path within the supported worker."""
    _lock = threading.Lock()
    _instances = weakref.WeakValueDictionary()

    def __call__(cls, db_path: Path):
        path = Path(db_path).resolve()
        key = (cls, os.getpid(), path)
        with cls._lock:
            db = cls._instances.get(key)
            if db is None:
                db = super().__call__(path)
                cls._instances[key] = db
            return db


class Database(metaclass=_DatabaseRegistry):
    """Thread-safe SQLite connection manager, lifecycle registry, and schema initializer."""

    def __init__(self, db_path: Path) -> None:
        from app.utils.maintenance_gate import get_maintenance_gate

        self.db_path = db_path
        self.write_lock = threading.RLock()
        self.rebuilding = False
        self.maintenance_gate = get_maintenance_gate(self.db_path.resolve().parent)

        self._metric_lock = threading.Lock()
        self._sql_count = self._slow_count = 0
        self._slow_samples = deque(maxlen=20)
        self._registry_cond = threading.Condition()
        self._maintenance_barrier = False
        self._barrier_holder = ""
        self._barrier_owner = None
        self._verifying = False
        self._exclusive = None
        self._next_conn_id = 1
        self._next_cursor_id = 1
        self._conn_records: dict[int, dict[str, Any]] = {}
        self._cursor_records: dict[int, int] = {}

    def _barrier_allows_current_thread(self) -> bool:
        if not self._maintenance_barrier:
            return True
        if self._verifying and self._barrier_owner == _owner():
            return True
        return False

    def _assert_barrier_locked(self, action: str) -> None:
        if not self._barrier_allows_current_thread():
            raise DatabaseMaintenanceBarrierError(
                f"数据库维护屏障已激活（holder={self._barrier_holder}），拒绝 {action}",
                detail=action,
            )

    def _begin_query(self, conn_proxy: _ManagedConnectionProxy, cur_proxy: _ManagedCursorProxy | None, *, cleanup=False) -> None:
        with self._registry_cond:
            conn_proxy._check_owner()
            if conn_proxy._closed or (cur_proxy is not None and cur_proxy._closed):
                raise sqlite3.ProgrammingError("Cannot operate on a closed database or cursor.")
            if not cleanup:
                self._assert_barrier_locked("执行查询/事务")
            rec = self._conn_records.get(conn_proxy._conn_id)
            if rec is not None:
                rec["in_flight_queries"] += 1

    def _end_query(self, conn_proxy: _ManagedConnectionProxy) -> None:
        with self._registry_cond:
            rec = self._conn_records.get(conn_proxy._conn_id)
            if rec is not None:
                rec["in_flight_queries"] = max(0, rec["in_flight_queries"] - 1)
                if not conn_proxy._closed:
                    try:
                        rec["in_transaction"] = bool(_get_raw_handle(conn_proxy).in_transaction)
                    except sqlite3.Error:
                        pass
            self._registry_cond.notify_all()

    def _sync_conn_tx_state(self, conn_proxy: _ManagedConnectionProxy) -> None:
        with self._registry_cond:
            rec = self._conn_records.get(conn_proxy._conn_id)
            if rec is not None and not conn_proxy._closed:
                try:
                    rec["in_transaction"] = bool(_get_raw_handle(conn_proxy).in_transaction)
                except sqlite3.Error:
                    pass
            self._registry_cond.notify_all()

    def _create_managed_cursor(
        self,
        conn_proxy: _ManagedConnectionProxy,
        *,
        factory: Any = None,
    ) -> _ManagedCursorProxy:
        with self._registry_cond:
            if conn_proxy._closed:
                raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
            conn_proxy._check_owner()
            if factory is not None:
                raise TypeError("Custom cursor factories are not supported")
            self._assert_barrier_locked("创建游标")
            raw_conn = _get_raw_handle(conn_proxy)
            raw_cur = raw_conn.cursor()
            cid = self._next_cursor_id
            self._next_cursor_id += 1
            cur_proxy = _ManagedCursorProxy(conn_proxy, raw_cur, cid)
            self._cursor_records[cid] = conn_proxy._conn_id
            conn_proxy._register_cursor(cur_proxy)
            return cur_proxy

    def _unregister_cursor_record(self, cursor_id: int) -> None:
        with self._registry_cond:
            self._cursor_records.pop(cursor_id, None)
            self._registry_cond.notify_all()

    def _unregister_connection(self, conn_id: int) -> None:
        with self._registry_cond:
            stale_cids = [cid for cid, owner_cid in self._cursor_records.items() if owner_cid == conn_id]
            for cid in stale_cids:
                self._cursor_records.pop(cid, None)
            lock = self._conn_records[conn_id]["lock"]
            if lock is not None:
                lock.close()
            self._conn_records.pop(conn_id)
            self._registry_cond.notify_all()

    def observe_query(self, action, seconds, sql=None):
        # No SQL strings, bound values, paths, request data or stack traces retained.
        with self._metric_lock:
            self._sql_count += 1
            if seconds >= 0.100:
                self._slow_count += 1
                word = str.split(sql[:24].lstrip().upper(), maxsplit=1) if type(sql) is str else []
                verb = word[0] if word and word[0] in {"WITH", "SELECT", "INSERT", "UPDATE",
                                                       "DELETE", "PRAGMA", "REPLACE"} else "OTHER"
                self._slow_samples.append({"operation": action, "verb": verb,
                                           "duration_ms": round(seconds * 1000, 1), "at": int(time.time())})

    def query_stats(self):
        with self._metric_lock:
            return {"calls": self._sql_count, "slow": self._slow_count, "threshold_ms": 100,
                    "samples": list(reversed(self._slow_samples))}

    def connection_stats(self) -> dict[str, Any]:
        with self._registry_cond:
            conns = []
            active_tx = 0
            in_flight = 0
            for cid, rec in sorted(self._conn_records.items()):
                proxy: _ManagedConnectionProxy = rec["proxy"]
                is_tx = bool(rec["in_transaction"])
                if is_tx:
                    active_tx += 1
                in_flight += int(rec["in_flight_queries"])
                conns.append(
                    {
                        "conn_id": cid,
                        "owner_thread_id": rec["owner_thread_id"],
                        "owner_thread_name": rec["owner_thread_name"],
                        "purpose": rec["purpose"],
                        "opened_at": rec["opened_at"],
                        "in_transaction": is_tx,
                        "in_flight_queries": rec["in_flight_queries"],
                        "open_cursors": sum(1 for v in self._cursor_records.values() if v == cid),
                    }
                )
            return {
                "maintenance_barrier": self._maintenance_barrier,
                "barrier_holder": self._barrier_holder,
                "active_connections": len(self._conn_records),
                "active_transactions": active_tx,
                "open_cursors": len(self._cursor_records),
                "in_flight_queries": in_flight,
                "connections": conns,
            }

    def begin_maintenance_barrier(self, holder: str = "maintenance") -> None:
        with self._registry_cond:
            if self._maintenance_barrier:
                raise DatabaseMaintenanceBarrierError("已有维护屏障")
            self._barrier_owner = _owner()
            self._maintenance_barrier = True
            self._barrier_holder = holder
            self._registry_cond.notify_all()

    def _check_barrier_owner(self):
        if not self._maintenance_barrier or self._barrier_owner != _owner():
            raise DatabaseMaintenanceBarrierError("未持有数据库维护屏障")

    def assert_drained(self) -> None:
        with self._registry_cond:
            self._check_barrier_owner()
            if self._conn_records or self._cursor_records or not self._exclusive or self._verifying:
                raise DatabaseMaintenanceBarrierError("数据库未安全排空")

    def set_barrier_verification_owner(self, enabled: bool) -> None:
        with self._registry_cond:
            self._check_barrier_owner()
            if enabled:
                self.assert_drained()
            self._verifying = enabled

    def end_maintenance_barrier(self) -> None:
        with self._registry_cond:
            self._check_barrier_owner()
            if self._exclusive is not None:
                self._exclusive.close()
                self._exclusive = None
            self._verifying = self._maintenance_barrier = False
            self._barrier_owner = None
            self._barrier_holder = ""
            self._registry_cond.notify_all()

    def _access_lock(self, mode):
        # Separate from the writer gate: readers also pin the live DB inode.
        fh = self.db_path.with_name("." + self.db_path.name + ".access.lock").open("a+b")
        try:
            fcntl.flock(fh, mode | fcntl.LOCK_NB)
            return fh
        except BaseException:
            fh.close()
            raise

    def wait_and_drain_connections(
        self,
        *,
        grace_timeout: float = 1.5,
        total_timeout: float = 5.0,
    ) -> dict[str, Any]:
        """Wait for connection owners to finish and close connections; interrupt on grace timeout."""
        def _is_fully_drained_locked() -> bool:
            if self._conn_records or self._cursor_records:
                return False
            return True

        with self._registry_cond:
            if not self._maintenance_barrier:
                raise DatabaseMaintenanceBarrierError("调用排空前必须先启用数据库维护屏障")
            grace_deadline = time.monotonic() + max(0.0, float(grace_timeout))
            while not _is_fully_drained_locked():
                rem = grace_deadline - time.monotonic()
                if rem <= 0:
                    break
                self._registry_cond.wait(timeout=rem)

            if not _is_fully_drained_locked():
                proxies_to_interrupt = [rec["proxy"] for rec in self._conn_records.values()]
            else:
                proxies_to_interrupt = []

        # Request SQLite interrupt ONLY; owners must exit and close connections themselves.
        for proxy in proxies_to_interrupt:
            try:
                proxy.interrupt()
            except Exception:
                pass

        with self._registry_cond:
            final_deadline = time.monotonic() + max(0.0, float(total_timeout) - max(0.0, float(grace_timeout)))
            while not _is_fully_drained_locked():
                rem = final_deadline - time.monotonic()
                if rem <= 0:
                    break
                self._registry_cond.wait(timeout=rem)

        with self._registry_cond:
            self._check_barrier_owner()
            if _is_fully_drained_locked() and self._exclusive is None:
                while True:
                    try:
                        self._exclusive = self._access_lock(fcntl.LOCK_EX)
                        break
                    except BlockingIOError as exc:
                        if time.monotonic() >= final_deadline:
                            raise DatabaseMaintenanceBarrierError("其他进程数据库连接排空超时") from exc
                        self._registry_cond.wait(0.01)
        stats = self.connection_stats()
        if (
            stats["active_connections"] != 0
            or stats["active_transactions"] != 0
            or stats["open_cursors"] != 0
            or stats["in_flight_queries"] != 0
        ):
            raise DatabaseMaintenanceBarrierError(
                "数据库连接排空超时，仍有未关闭连接、事务或游标，已中止操作",
                detail=(
                    f"active_connections={stats['active_connections']}, "
                    f"active_transactions={stats['active_transactions']}, "
                    f"open_cursors={stats['open_cursors']}"
                ),
            )
        self.assert_drained()
        return {"drained": True, **stats}

    def connect(self, *, purpose: str = "general", plugin_tables: frozenset[str] | None = None) -> _ManagedConnectionProxy:
        with self._registry_cond:
            self._assert_barrier_locked(f"新建数据库连接 ({purpose})")
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                lock = None if self._verifying else self._access_lock(fcntl.LOCK_SH)
            except BlockingIOError as exc:
                raise DatabaseMaintenanceBarrierError() from exc
            try:
                frozen = self.maintenance_gate.is_recovery_locked()
                read_only = purpose in ("read_conn", "system_backup_snapshot", "schema_check") or frozen
                if read_only:
                    # Ordinary readers let SQLite clean up its WAL on last close.
                    # Frozen diagnostics must never open a writable handle.
                    mode = "ro" if frozen or purpose == "schema_check" else "rw"
                    raw_conn = sqlite3.connect(self.db_path.as_uri() + "?mode=" + mode, uri=True)
                else:
                    raw_conn = sqlite3.connect(str(self.db_path))
            except BaseException:
                if lock:
                    lock.close()
                raise
            try:
                if read_only:
                    raw_conn.execute("PRAGMA query_only = ON")
                    raw_conn.set_authorizer(_read_authorizer)
                raw_conn.row_factory = sqlite3.Row
                raw_conn.execute("PRAGMA foreign_keys = ON;")
                raw_conn.execute("PRAGMA busy_timeout = 5000;")
                if plugin_tables is not None:
                    # Install before exposing the handle, including cursors and nested queries.
                    def authorize(action, table, column, schema, source):
                        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE):
                            return sqlite3.SQLITE_OK
                        if action == sqlite3.SQLITE_TRANSACTION and not read_only:
                            return sqlite3.SQLITE_OK
                        if action == sqlite3.SQLITE_READ or (not read_only and action in (
                            sqlite3.SQLITE_INSERT, sqlite3.SQLITE_DELETE, sqlite3.SQLITE_UPDATE
                        )):
                            if table in plugin_tables and schema in (None, "main"):
                                return sqlite3.SQLITE_OK
                        return sqlite3.SQLITE_DENY

                    raw_conn.set_authorizer(authorize)
            except Exception:
                raw_conn.close()
                if lock:
                    lock.close()
                raise
            conn_id = self._next_conn_id
            self._next_conn_id += 1
            tid = threading.get_ident()
            tname = threading.current_thread().name
            proxy = _ManagedConnectionProxy(self, raw_conn, conn_id, tid, tname, purpose)
            self._conn_records[conn_id] = {
                "proxy": proxy,
                "lock": lock,
                "owner_thread_id": tid,
                "owner_thread_name": tname,
                "purpose": purpose,
                "opened_at": time.time(),
                "in_transaction": bool(raw_conn.in_transaction),
                "in_flight_queries": 0,
            }
            return proxy

    def managed_backup_to(self, staging_db_path: Path) -> None:
        """Execute online SQLite backup from managed source connection to isolated staging file."""
        if staging_db_path.resolve() == self.db_path or staging_db_path.is_symlink():
            raise AppError("E-4003", "快照目标必须独立", status_code=403)
        from contextlib import closing
        with closing(self.connect(purpose="system_backup_snapshot")) as src:
            # Claim a fresh file, never overwrite an existing database or hard link.
            with staging_db_path.open("xb"):
                pass
            with closing(sqlite3.connect(str(staging_db_path), timeout=30.0)) as dst:
                with src._operation():
                    _get_raw_handle(src).backup(dst)

    def schema_state(self) -> str:
        if not os.path.lexists(self.db_path):
            return "empty"
        if self.db_path.is_symlink() or not self.db_path.is_file() or self.db_path.stat().st_nlink != 1:
            raise SchemaMigrationRequiredError("数据库必须为独立普通文件")
        with closing(self.connect(purpose="schema_check")) as conn:
            conn.execute("BEGIN")
            return notification_schema_state(conn)

    def check_schema_compatibility(self) -> str:
        state = self.schema_state()
        if state not in ("empty", "current"):
            raise SchemaMigrationRequiredError(f"notification_logs 需要升级 ({state})")
        return state

    def init_schema(self) -> None:
        from app.config import (
            get_protected_production_paths,
            is_test_runtime,
            paths_overlap,
            validate_safe_directory_path,
        )

        data_dir = self.db_path.resolve().parent
        validate_safe_directory_path(str(data_dir), "DB_DATA_DIR")
        in_test, signals = is_test_runtime()
        if in_test:
            for prot in get_protected_production_paths():
                if paths_overlap(data_dir, prot):
                    raise AppError(
                        "E-4003",
                        f"安全护栏拦截：测试环境 ({', '.join(signals)}) 禁止初始化受保护生产数据库: {self.db_path}",
                        status_code=403,
                    )

        with self.maintenance_gate.writer_guard("init_schema"), self.write_lock:
            if self.check_schema_compatibility() == "current":
                return
            with closing(self.connect(purpose="init_schema")) as conn:
                conn.executescript(SCHEMA_SQL)

    @contextmanager
    def read_conn(self, *, plugin_tables: frozenset[str] | None = None) -> Iterator[_ManagedConnectionProxy]:
        conn = self.connect(purpose="read_conn", plugin_tables=plugin_tables)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self, *, plugin_tables: frozenset[str] | None = None) -> Iterator[_ManagedConnectionProxy]:
        with self.maintenance_gate.writer_guard("db.transaction"):
            with self.write_lock:
                conn = self.connect(purpose="transaction", plugin_tables=plugin_tables)
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    yield conn
                    conn.commit()
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    raise
                finally:
                    conn.close()


def get_db(request: Request) -> Database:
    return request.app.state.db
