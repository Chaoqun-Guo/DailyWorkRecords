"""SQLite database management, 17-item DDL initialization, and write locking."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from fastapi import Request

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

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

CREATE TABLE IF NOT EXISTS notification_logs (
    id              TEXT PRIMARY KEY,
    channel_id      TEXT,
    channel_name    TEXT NOT NULL,
    event_type      TEXT NOT NULL CHECK (event_type IN ('daily_summary', 'overdue_reminder', 'test')),
    status          TEXT NOT NULL CHECK (status IN ('success', 'failed')),
    summary         TEXT DEFAULT '',
    error_message   TEXT DEFAULT '',
    created_at      TEXT NOT NULL
);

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
"""


class Database:
    """Thread-safe SQLite connection manager and schema initializer."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.write_lock = threading.RLock()
        self.rebuilding = False

    def connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        return conn

    def init_schema(self) -> None:
        with self.write_lock:
            conn = self.connect()
            try:
                conn.executescript(SCHEMA_SQL)
                ms_cols = {
                    row["name"]
                    for row in conn.execute("PRAGMA table_info(milestones)").fetchall()
                }
                if "source_type" not in ms_cols:
                    conn.execute(
                        "ALTER TABLE milestones ADD COLUMN source_type TEXT NOT NULL DEFAULT 'custom'"
                    )
                if "source_id" not in ms_cols:
                    conn.execute("ALTER TABLE milestones ADD COLUMN source_id TEXT")
                conn.commit()
            finally:
                conn.close()

    @contextmanager
    def read_conn(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.write_lock:
            conn = self.connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()


def get_db(request: Request) -> Database:
    return request.app.state.db
