"""SQLite repository for report_metadata."""

from __future__ import annotations

import sqlite3
from typing import Any


def visible_report(alias: str) -> str:
    """Ordinary reads exclude reports moved into the project recycle bin."""
    if alias not in {"r", "e", "rm"}:
        raise ValueError("unexpected report alias")
    return (f"({alias}.file_path NOT LIKE 'trash/%' AND ({alias}.type <> 'project' "
            f"OR EXISTS (SELECT 1 FROM projects rp WHERE rp.id={alias}.project_id AND rp.is_deleted=0)))")


class ReportRepo:
    @staticmethod
    def insert(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        conn.execute(
            """
            INSERT INTO report_metadata (
                id, type, report_date, start_date, end_date, project_id,
                version, status, file_path, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["id"],
                row["type"],
                row["report_date"],
                row.get("start_date"),
                row.get("end_date"),
                row.get("project_id"),
                row["version"],
                row["status"],
                row["file_path"],
                row["created_at"],
                row["updated_at"],
            ),
        )

    @staticmethod
    def update(conn: sqlite3.Connection, report_id: str, row: dict[str, Any]) -> None:
        conn.execute(
            """
            UPDATE report_metadata
            SET version = ?, status = ?, file_path = ?, updated_at = ?,
                report_date = ?, start_date = ?, end_date = ?
            WHERE id = ?
            """,
            (row["version"], row["status"], row["file_path"], row["updated_at"],
             row["report_date"], row.get("start_date"), row.get("end_date"), report_id),
        )

    @staticmethod
    def get_by_id(conn: sqlite3.Connection, report_id: str) -> dict[str, Any] | None:
        row = conn.execute("SELECT r.* FROM report_metadata r WHERE id = ? AND " + visible_report("r"), (report_id,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def get_daily(conn: sqlite3.Connection, report_date: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM report_metadata WHERE type = 'daily' AND report_date = ?",
            (report_date,),
        ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def get_by_path(conn: sqlite3.Connection, file_path: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM report_metadata WHERE file_path = ?", (file_path,)
        ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def list_reports(
        conn: sqlite3.Connection,
        report_type: str | None = None,
        project_id: str | None = None,
        status: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        q: str | None = None,
        sort: str = "-report_date",
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        where = [visible_report("r")]
        params: list[Any] = []
        if report_type:
            where.append("r.type = ?")
            params.append(report_type)
        if project_id:
            where.append("r.project_id = ?")
            params.append(project_id)
        if status:
            where.append("r.status = ?")
            params.append(status)
        if start_date:
            where.append("r.report_date >= ?")
            params.append(start_date)
        if end_date:
            where.append("r.report_date <= ?")
            params.append(end_date)
        if q and q.strip():
            like_q = f"%{q.strip()}%"
            where.append(
                "(r.report_date LIKE ? OR r.file_path LIKE ? OR COALESCE(p.name, '') LIKE ? "
                "OR EXISTS (SELECT 1 FROM reports_fts f WHERE f.id = r.id AND (f.title LIKE ? OR f.content LIKE ?)))"
            )
            params.extend([like_q, like_q, like_q, like_q, like_q])

        order_map = {
            "-report_date": "r.report_date DESC, r.updated_at DESC",
            "report_date": "r.report_date ASC, r.updated_at DESC",
            "-updated_at": "r.updated_at DESC",
            "-created_at": "r.created_at DESC",
        }
        order_sql = order_map.get(sort, "r.report_date DESC, r.updated_at DESC")

        where_sql = " AND ".join(where)
        base_from = (
            "FROM report_metadata r "
            "LEFT JOIN projects p ON p.id = r.project_id AND p.is_deleted = 0"
        )

        total = conn.execute(
            f"SELECT COUNT(*) {base_from} WHERE {where_sql}", params
        ).fetchone()[0]
        offset = (page - 1) * page_size
        rows = conn.execute(
            f"""
            SELECT r.*, p.name AS project_name
            {base_from}
            WHERE {where_sql}
            ORDER BY {order_sql}
            LIMIT ? OFFSET ?
            """,
            [*params, page_size, offset],
        ).fetchall()
        return [dict(r) for r in rows], int(total)

    @staticmethod
    def sync_fts(conn: sqlite3.Connection, report_id: str, title: str, content: str) -> None:
        conn.execute("DELETE FROM reports_fts WHERE id = ?", (report_id,))
        conn.execute(
            "INSERT INTO reports_fts (id, title, content) VALUES (?, ?, ?)",
            (report_id, title or "", content or ""),
        )

    @staticmethod
    def delete_report(conn: sqlite3.Connection, report_id: str) -> int:
        """Delete report metadata, FTS row, version history, and associated shares."""
        conn.execute("DELETE FROM reports_fts WHERE id = ?", (report_id,))
        conn.execute(
            "DELETE FROM record_versions WHERE entity_type = 'report' AND record_id = ?",
            (report_id,),
        )
        conn.execute(
            "DELETE FROM share_links WHERE entity_type = 'report' AND entity_id = ?",
            (report_id,),
        )
        cur = conn.execute("DELETE FROM report_metadata WHERE id = ?", (report_id,))
        return int(cur.rowcount)
