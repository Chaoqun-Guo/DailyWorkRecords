"""SQLite repository for sync_status."""

from __future__ import annotations

import sqlite3
from typing import Any


class SyncRepo:
    @staticmethod
    def insert(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        conn.execute(
            """
            INSERT INTO sync_status (
                last_sync_at, status, error_message, files_synced, files_failed, duration_ms, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row.get("last_sync_at"),
                row["status"],
                row.get("error_message", ""),
                row.get("files_synced", 0),
                row.get("files_failed", 0),
                row.get("duration_ms", 0),
                row["created_at"],
            ),
        )

    @staticmethod
    def get_latest(conn: sqlite3.Connection) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM sync_status ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row else None
