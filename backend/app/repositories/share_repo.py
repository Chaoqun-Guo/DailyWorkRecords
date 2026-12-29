"""SQLite repository for read-only share_links."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.repositories.report_repo import visible_report

_SAFE_COLUMNS = (
    "id, share_code, entity_type, entity_id, title_snapshot, "
    "(password_hash != '') AS has_password, expires_at, view_count, revoked_at, created_at"
)


class ShareRepo:
    """SQLite operations for share_links."""

    @staticmethod
    def insert_share(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        """Insert a new share_links record."""
        conn.execute(
            """
            INSERT INTO share_links (
                id, share_code, entity_type, entity_id, title_snapshot,
                password_hash, expires_at, view_count, revoked_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["id"],
                row["share_code"],
                row["entity_type"],
                row["entity_id"],
                row.get("title_snapshot", ""),
                row.get("password_hash", ""),
                row.get("expires_at"),
                int(row.get("view_count", 0)),
                row.get("revoked_at"),
                row["created_at"],
            ),
        )

    @staticmethod
    def list_shares(
        conn: sqlite3.Connection,
        entity_type: str | None = None,
        entity_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """List share metadata (excluding password_hash) ordered newest first."""
        where = ["1 = 1"]
        params: list[Any] = []
        if entity_type:
            where.append("entity_type = ?")
            params.append(entity_type)
        if entity_id:
            where.append("entity_id = ?")
            params.append(entity_id)
        where_sql = " AND ".join(where)
        rows = conn.execute(
            f"""SELECT {_SAFE_COLUMNS},
                CASE entity_type
                    WHEN 'report' THEN EXISTS(SELECT 1 FROM report_metadata r
                        WHERE r.id=share_links.entity_id AND {visible_report("r")})
                    WHEN 'record' THEN EXISTS(SELECT 1 FROM records WHERE id=share_links.entity_id AND is_deleted=0)
                    WHEN 'knowledge' THEN EXISTS(SELECT 1 FROM knowledge_articles WHERE id=share_links.entity_id AND is_deleted=0)
                    ELSE 0
                END AS target_available
                FROM share_links WHERE {where_sql} ORDER BY created_at DESC""",
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def get_by_id(conn: sqlite3.Connection, share_id: str) -> dict[str, Any] | None:
        """Fetch safe share metadata by id (excluding password_hash)."""
        row = conn.execute(
            f"SELECT {_SAFE_COLUMNS} FROM share_links WHERE id = ?",
            (share_id,),
        ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def get_by_code(conn: sqlite3.Connection, share_code: str) -> dict[str, Any] | None:
        """Fetch full share row (including password_hash) by share_code for public access."""
        row = conn.execute(
            "SELECT * FROM share_links WHERE share_code = ?",
            (share_code,),
        ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def increment_view_count(conn: sqlite3.Connection, share_id: str) -> int:
        """Atomically increment view_count and return the updated count."""
        conn.execute(
            "UPDATE share_links SET view_count = view_count + 1 WHERE id = ?",
            (share_id,),
        )
        row = conn.execute(
            "SELECT view_count FROM share_links WHERE id = ?",
            (share_id,),
        ).fetchone()
        return int(row["view_count"]) if row else 0

    @staticmethod
    def revoke_share(conn: sqlite3.Connection, share_id: str, ts: str) -> None:
        """Mark a share link as revoked, preserving an existing revoked_at timestamp."""
        conn.execute(
            "UPDATE share_links SET revoked_at = COALESCE(revoked_at, ?) WHERE id = ?",
            (ts, share_id),
        )

    @staticmethod
    def delete_share(conn: sqlite3.Connection, share_id: str) -> int:
        """Permanently delete a share_links record by id."""
        cur = conn.execute("DELETE FROM share_links WHERE id = ?", (share_id,))
        return int(cur.rowcount)

    @staticmethod
    def revoke_shares_by_ids(conn: sqlite3.Connection, share_ids: list[str], ts: str) -> int:
        """Bulk revoke share_links records by id list."""
        if not share_ids:
            return 0
        placeholders = ",".join("?" for _ in share_ids)
        cur = conn.execute(
            f"UPDATE share_links SET revoked_at = COALESCE(revoked_at, ?) WHERE id IN ({placeholders})",
            [ts, *share_ids],
        )
        return int(cur.rowcount)

    @staticmethod
    def delete_shares_by_ids(conn: sqlite3.Connection, share_ids: list[str]) -> int:
        """Bulk delete share_links records by id list."""
        if not share_ids:
            return 0
        placeholders = ",".join("?" for _ in share_ids)
        cur = conn.execute(f"DELETE FROM share_links WHERE id IN ({placeholders})", share_ids)
        return int(cur.rowcount)
