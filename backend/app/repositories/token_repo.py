"""SQLite repository for scoped API tokens."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

_SAFE_COLUMNS = (
    "id, name, token_prefix, scope, expires_at, last_used_at, revoked_at, created_at"
)


def is_token_expired(expires_at: str | None) -> bool:
    """Return True if expires_at is set and current UTC time has reached it."""
    if not expires_at:
        return False
    exp_dt = datetime.fromisoformat(expires_at)
    if exp_dt.tzinfo is None:
        exp_dt = exp_dt.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) >= exp_dt


def is_token_active(row: dict[str, Any]) -> bool:
    """Return True if token is neither revoked nor expired."""
    return not row.get("revoked_at") and not is_token_expired(row.get("expires_at"))


class TokenRepo:
    """SQLite operations for api_tokens."""

    @staticmethod
    def create_token(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        """Insert a new API token record."""
        conn.execute(
            """
            INSERT INTO api_tokens (
                id, name, token_prefix, token_hash, scope,
                expires_at, last_used_at, revoked_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["id"],
                row["name"],
                row["token_prefix"],
                row["token_hash"],
                row.get("scope", "ingest:write"),
                row.get("expires_at"),
                row.get("last_used_at"),
                row.get("revoked_at"),
                row["created_at"],
            ),
        )

    @staticmethod
    def list_tokens(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        """List token metadata (excluding token_hash) ordered newest first."""
        rows = conn.execute(
            f"SELECT {_SAFE_COLUMNS} FROM api_tokens ORDER BY created_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def get_by_id(conn: sqlite3.Connection, token_id: str) -> dict[str, Any] | None:
        """Fetch safe token metadata by id (excluding token_hash)."""
        row = conn.execute(
            f"SELECT {_SAFE_COLUMNS} FROM api_tokens WHERE id = ?",
            (token_id,),
        ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def get_by_hash(conn: sqlite3.Connection, token_hash: str) -> dict[str, Any] | None:
        """Fetch full token record including token_hash for authentication."""
        row = conn.execute(
            """
            SELECT id, name, token_prefix, token_hash, scope,
                   expires_at, last_used_at, revoked_at, created_at
            FROM api_tokens
            WHERE token_hash = ?
            """,
            (token_hash,),
        ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def touch_last_used(conn: sqlite3.Connection, token_id: str, ts: str) -> None:
        """Update last_used_at timestamp for a token."""
        conn.execute(
            "UPDATE api_tokens SET last_used_at = ? WHERE id = ?",
            (ts, token_id),
        )

    @staticmethod
    def revoke_token(conn: sqlite3.Connection, token_id: str, ts: str) -> None:
        """Mark a token as revoked with timestamp ts, preserving an existing revoked_at."""
        conn.execute(
            "UPDATE api_tokens SET revoked_at = COALESCE(revoked_at, ?) WHERE id = ?",
            (ts, token_id),
        )

    @staticmethod
    def delete_token(conn: sqlite3.Connection, token_id: str) -> int:
        """Permanently remove an API token record from SQLite."""
        cur = conn.execute("DELETE FROM api_tokens WHERE id = ?", (token_id,))
        return int(cur.rowcount)

    @staticmethod
    def delete_inactive_tokens(conn: sqlite3.Connection) -> int:
        """Delete all revoked or expired API tokens and return removed count."""
        rows = conn.execute("SELECT id, expires_at, revoked_at FROM api_tokens").fetchall()
        victim_ids = [
            r["id"]
            for r in rows
            if r["revoked_at"] is not None or is_token_expired(r["expires_at"])
        ]
        if not victim_ids:
            return 0
        # Keep the caller's transaction, independent of SQLite's per-statement parameter limit.
        cur = conn.executemany("DELETE FROM api_tokens WHERE id = ?", ((key,) for key in victim_ids))
        return int(cur.rowcount)
