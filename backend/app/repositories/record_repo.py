"""SQLite metadata and FTS5 repository for records."""

from __future__ import annotations

import sqlite3
from typing import Any


class RecordRepo:
    """SQLite operations for records, relations, versions, and records_fts."""

    @staticmethod
    def insert(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        conn.execute(
            """
            INSERT INTO records (
                id, type, title, project_id, task_id, problem_id,
                status, source, record_date, is_deleted, deleted_at,
                created_at, updated_at, file_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?, ?)
            """,
            (
                row["id"],
                row["type"],
                row["title"],
                row["project_id"] or None,
                row["task_id"] or None,
                row["problem_id"] or None,
                row["status"],
                row["source"],
                row["record_date"],
                row["created_at"],
                row["updated_at"],
                row["file_path"],
            ),
        )

    @staticmethod
    def update(conn: sqlite3.Connection, record_id: str, row: dict[str, Any]) -> None:
        conn.execute(
            """
            UPDATE records
            SET type = ?, title = ?, project_id = ?, task_id = ?, problem_id = ?,
                status = ?, source = ?, record_date = ?, updated_at = ?, file_path = ?
            WHERE id = ?
            """,
            (
                row["type"],
                row["title"],
                row["project_id"] or None,
                row["task_id"] or None,
                row["problem_id"] or None,
                row["status"],
                row["source"],
                row["record_date"],
                row["updated_at"],
                row["file_path"],
                record_id,
            ),
        )

    @staticmethod
    def get_by_id(
        conn: sqlite3.Connection, record_id: str, include_deleted: bool = False
    ) -> dict[str, Any] | None:
        sql = "SELECT * FROM records WHERE id = ?"
        if not include_deleted:
            sql += " AND is_deleted = 0"
        row = conn.execute(sql, (record_id,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def sync_fts(
        conn: sqlite3.Connection, record_id: str, title: str, content: str, tags: list[str]
    ) -> None:
        conn.execute("DELETE FROM records_fts WHERE id = ?", (record_id,))
        conn.execute(
            "INSERT INTO records_fts (id, title, content, tags) VALUES (?, ?, ?, ?)",
            (record_id, title or "", content or "", " ".join(tags)),
        )

    @staticmethod
    def remove_fts(conn: sqlite3.Connection, record_id: str) -> None:
        conn.execute("DELETE FROM records_fts WHERE id = ?", (record_id,))

    @staticmethod
    def page_relations(conn, ids):
        """Batch metadata without multiplying tag rows by attachment rows."""
        from collections import defaultdict

        tags, attachments = defaultdict(list), defaultdict(list)
        for start in range(0, len(ids), 400):
            keys = ids[start:start + 400]
            markers = ",".join("?" for _ in keys)
            for key, name in conn.execute(
                "SELECT rt.record_id, t.name FROM record_tags rt JOIN tags t ON t.id=rt.tag_id "
                f"WHERE rt.record_id IN ({markers}) ORDER BY rt.record_id, t.name", keys
            ):
                tags[key].append(name)
            for item in conn.execute(
                f"SELECT * FROM attachments WHERE record_id IN ({markers}) ORDER BY record_id, created_at", keys
            ):
                attachments[item["record_id"]].append(dict(item))
        return tags, attachments

    @staticmethod
    def list_records(
        conn: sqlite3.Connection,
        status: str | None = None,
        rec_type: str | None = None,
        project_id: str | None = None,
        task_id: str | None = None,
        problem_id: str | None = None,
        tag: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        q: str | None = None,
        sort: str = "-created_at",
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        where = ["r.is_deleted = 0"]
        params: list[Any] = []

        if status:
            where.append("r.status = ?")
            params.append(status)
        if rec_type:
            where.append("r.type = ?")
            params.append(rec_type)
        if project_id:
            where.append("r.project_id = ?")
            params.append(project_id)
        if task_id:
            where.append("r.task_id = ?")
            params.append(task_id)
        if problem_id:
            where.append("r.problem_id = ?")
            params.append(problem_id)
        if start_date:
            where.append("r.record_date >= ?")
            params.append(start_date)
        if end_date:
            where.append("r.record_date <= ?")
            params.append(end_date)
        if tag:
            where.append(
                "EXISTS (SELECT 1 FROM record_tags rt JOIN tags t ON t.id = rt.tag_id "
                "WHERE rt.record_id = r.id AND t.name = ?)"
            )
            params.append(tag)
        if q and q.strip():
            where.append(
                "(r.title LIKE ? OR r.id IN (SELECT id FROM records_fts WHERE records_fts MATCH ?))"
            )
            like_q = f"%{q.strip()}%"
            fts_q = '"' + q.strip().replace('"', '""') + '"'
            params.extend([like_q, fts_q])

        sort_map = {
            "-created_at": "r.record_date DESC, r.created_at DESC",
            "created_at": "r.record_date ASC, r.created_at ASC",
            "-updated_at": "r.updated_at DESC",
            "-record_date": "r.record_date DESC, r.created_at DESC",
        }
        order_by = sort_map.get(sort, "r.record_date DESC, r.created_at DESC")
        where_sql = " AND ".join(where)

        total = conn.execute(
            f"SELECT COUNT(*) FROM records r WHERE {where_sql}", params
        ).fetchone()[0]

        offset = (page - 1) * page_size
        rows = conn.execute(
            f"""
            SELECT r.*, p.name AS project_name
            FROM records r
            LEFT JOIN projects p ON p.id = r.project_id AND p.is_deleted = 0
            WHERE {where_sql}
            ORDER BY {order_by}, r.id DESC
            LIMIT ? OFFSET ?
            """,
            [*params, page_size, offset],
        ).fetchall()
        return [dict(r) for r in rows], int(total)

    @staticmethod
    def add_version(
        conn: sqlite3.Connection,
        entity_type: str,
        record_id: str,
        version_number: int,
        file_path: str,
        change_summary: str,
        source: str,
        created_at: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO record_versions (
                entity_type, record_id, version_number, file_path, change_summary, source, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (entity_type, record_id, version_number, file_path, change_summary, source, created_at),
        )

    @staticmethod
    def next_version_number(conn: sqlite3.Connection, entity_type: str, record_id: str) -> int:
        row = conn.execute(
            "SELECT COALESCE(MAX(version_number), 0) AS max_ver FROM record_versions "
            "WHERE entity_type = ? AND record_id = ?",
            (entity_type, record_id),
        ).fetchone()
        return int(row["max_ver"]) + 1

    @staticmethod
    def list_versions(
        conn: sqlite3.Connection, entity_type: str, record_id: str
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT * FROM record_versions
            WHERE entity_type = ? AND record_id = ?
            ORDER BY version_number DESC
            """,
            (entity_type, record_id),
        ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def mark_deleted(
        conn: sqlite3.Connection, record_id: str, deleted_at: str, trash_path: str
    ) -> None:
        conn.execute(
            "UPDATE records SET is_deleted = 1, deleted_at = ?, file_path = ? WHERE id = ?",
            (deleted_at, trash_path, record_id),
        )
        conn.execute("DELETE FROM records_fts WHERE id = ?", (record_id,))

    @staticmethod
    def mark_restored(
        conn: sqlite3.Connection, record_id: str, target_path: str, updated_at: str
    ) -> None:
        conn.execute(
            "UPDATE records SET is_deleted = 0, deleted_at = NULL, file_path = ?, updated_at = ? WHERE id = ?",
            (target_path, updated_at, record_id),
        )

    @staticmethod
    def delete_permanent(conn: sqlite3.Connection, record_id: str) -> None:
        conn.execute("DELETE FROM records WHERE id = ?", (record_id,))
        conn.execute("DELETE FROM records_fts WHERE id = ?", (record_id,))
        conn.execute(
            "DELETE FROM record_versions WHERE entity_type = 'record' AND record_id = ?",
            (record_id,),
        )
        conn.execute(
            "DELETE FROM wikilinks WHERE source_type = 'record' AND source_id = ?",
            (record_id,),
        )
