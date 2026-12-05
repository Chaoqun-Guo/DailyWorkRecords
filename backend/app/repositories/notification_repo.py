"""SQLite repository for notification channels, logs, and schedule config."""

from __future__ import annotations

import sqlite3
from typing import Any


class NotificationRepo:
    """SQLite operations for notification_channels, notification_logs, and app_config."""

    @staticmethod
    def list_channels(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM notification_channels ORDER BY created_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def list_enabled_channels(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM notification_channels WHERE is_enabled = 1 ORDER BY created_at ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def get_channel(conn: sqlite3.Connection, channel_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM notification_channels WHERE id = ?",
            (channel_id,),
        ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def insert_channel(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        conn.execute(
            """
            INSERT INTO notification_channels (
                id, name, channel_type, config_json, is_enabled, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["id"],
                row["name"],
                row["channel_type"],
                row["config_json"],
                1 if row["is_enabled"] else 0,
                row["created_at"],
                row["updated_at"],
            ),
        )

    @staticmethod
    def update_channel(conn: sqlite3.Connection, channel_id: str, row: dict[str, Any]) -> None:
        conn.execute(
            """
            UPDATE notification_channels
            SET name = ?, config_json = ?, is_enabled = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                row["name"],
                row["config_json"],
                1 if row["is_enabled"] else 0,
                row["updated_at"],
                channel_id,
            ),
        )

    @staticmethod
    def delete_channel(conn: sqlite3.Connection, channel_id: str) -> None:
        conn.execute(
            "DELETE FROM notification_channels WHERE id = ?",
            (channel_id,),
        )

    @staticmethod
    def insert_log(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        conn.execute(
            """
            INSERT INTO notification_logs (
                id, channel_id, channel_name, event_type, status, summary, error_message, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["id"],
                row.get("channel_id"),
                row["channel_name"],
                row["event_type"],
                row["status"],
                row.get("summary", ""),
                row.get("error_message", ""),
                row["created_at"],
            ),
        )

    @staticmethod
    def list_logs(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM notification_logs ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def clear_logs(conn: sqlite3.Connection) -> int:
        """Delete all notification delivery logs and return removed count."""
        cur = conn.execute("DELETE FROM notification_logs")
        return int(cur.rowcount)

    @staticmethod
    def get_config_map(conn: sqlite3.Connection, keys: list[str]) -> dict[str, str]:
        if not keys:
            return {}
        placeholders = ",".join("?" for _ in keys)
        rows = conn.execute(
            f"SELECT key, value FROM app_config WHERE key IN ({placeholders})",
            keys,
        ).fetchall()
        return {r["key"]: r["value"] for r in rows}

    @staticmethod
    def set_config_values(conn: sqlite3.Connection, pairs: dict[str, str], ts: str) -> None:
        for key, value in pairs.items():
            conn.execute(
                "INSERT OR REPLACE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
                (key, str(value), ts),
            )
