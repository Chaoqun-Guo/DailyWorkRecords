"""SQLite repository for attachments metadata."""

from __future__ import annotations

import sqlite3
from typing import Any


class AttachmentRepo:
    @staticmethod
    def insert(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        conn.execute(
            """
            INSERT INTO attachments (
                id, record_id, original_name, stored_name, file_path, mime_type, size_bytes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["id"],
                row.get("record_id"),
                row["original_name"],
                row["stored_name"],
                row["file_path"],
                row["mime_type"],
                row["size_bytes"],
                row["created_at"],
            ),
        )

    @staticmethod
    def get_by_id(conn: sqlite3.Connection, att_id: str) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM attachments WHERE id = ?", (att_id,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def list_by_record(conn: sqlite3.Connection, record_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM attachments WHERE record_id = ? ORDER BY created_at ASC",
            (record_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def bind_to_record(conn: sqlite3.Connection, att_ids: list[str], record_id: str) -> None:
        for att_id in att_ids:
            changed = conn.execute(
                "UPDATE attachments SET record_id = ? WHERE id = ? AND (record_id IS NULL OR record_id = ?)",
                (record_id, att_id, record_id),
            )
            if changed.rowcount != 1:
                from app.exceptions import AppError
                raise AppError("E-4007", "附件不存在或已绑定其他记录", status_code=409)

    @staticmethod
    def delete(conn: sqlite3.Connection, att_id: str) -> None:
        conn.execute("DELETE FROM attachments WHERE id = ?", (att_id,))
