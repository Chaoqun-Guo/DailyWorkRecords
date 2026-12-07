"""SQLite repository for problems and problems_fts."""

from __future__ import annotations

import sqlite3
from typing import Any


class ProblemRepo:
    @staticmethod
    def insert(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        conn.execute(
            """
            INSERT INTO problems (
                id, title, phenomenon, root_cause, solution, status,
                project_id, severity, created_at, updated_at, resolved_at,
                is_deleted, deleted_at, file_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?)
            """,
            (
                row["id"],
                row["title"],
                row["phenomenon"],
                row["root_cause"],
                row["solution"],
                row["status"],
                row["project_id"] or None,
                row["severity"],
                row["created_at"],
                row["updated_at"],
                row.get("resolved_at"),
                row["file_path"],
            ),
        )

    @staticmethod
    def update(conn: sqlite3.Connection, problem_id: str, row: dict[str, Any]) -> None:
        conn.execute(
            """
            UPDATE problems
            SET title = ?, phenomenon = ?, root_cause = ?, solution = ?, status = ?,
                project_id = ?, severity = ?, updated_at = ?, resolved_at = ?, file_path = ?
            WHERE id = ?
            """,
            (
                row["title"],
                row["phenomenon"],
                row["root_cause"],
                row["solution"],
                row["status"],
                row["project_id"] or None,
                row["severity"],
                row["updated_at"],
                row.get("resolved_at"),
                row["file_path"],
                problem_id,
            ),
        )

    @staticmethod
    def get_by_id(
        conn: sqlite3.Connection, problem_id: str, include_deleted: bool = False
    ) -> dict[str, Any] | None:
        sql = (
            "SELECT pr.*, p.name AS project_name FROM problems pr "
            "LEFT JOIN projects p ON p.id = pr.project_id AND p.is_deleted = 0 "
            "WHERE pr.id = ?"
        )
        if not include_deleted:
            sql += " AND pr.is_deleted = 0"
        row = conn.execute(sql, (problem_id,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def sync_fts(
        conn: sqlite3.Connection,
        problem_id: str,
        title: str,
        phenomenon: str,
        root_cause: str,
        solution: str,
    ) -> None:
        conn.execute("DELETE FROM problems_fts WHERE id = ?", (problem_id,))
        conn.execute(
            "INSERT INTO problems_fts (id, title, phenomenon, root_cause, solution) VALUES (?, ?, ?, ?, ?)",
            (problem_id, title or "", phenomenon or "", root_cause or "", solution or ""),
        )

    @staticmethod
    def list_problems(
        conn: sqlite3.Connection,
        status: str | None = None,
        severity: str | None = None,
        project_id: str | None = None,
        q: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        sort: str = "-updated_at",
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        where = ["pr.is_deleted = 0"]
        params: list[Any] = []
        if status:
            where.append("pr.status = ?")
            params.append(status)
        if severity:
            where.append("pr.severity = ?")
            params.append(severity)
        if project_id:
            if project_id == "__none__":
                where.append("(pr.project_id IS NULL OR pr.project_id = '')")
            else:
                where.append("pr.project_id = ?")
                params.append(project_id)
        if q and q.strip():
            where.append("(pr.title LIKE ? OR pr.phenomenon LIKE ? OR pr.root_cause LIKE ? OR pr.solution LIKE ?)")
            like_q = f"%{q.strip()}%"
            params.extend([like_q, like_q, like_q, like_q])
        if start_date:
            where.append("substr(pr.created_at, 1, 10) >= ?")
            params.append(start_date)
        if end_date:
            where.append("substr(pr.created_at, 1, 10) <= ?")
            params.append(end_date)

        sev_rank = "(CASE pr.severity WHEN 'critical' THEN 4 WHEN 'high' THEN 3 WHEN 'medium' THEN 2 ELSE 1 END)"
        order_map = {
            "-updated_at": "pr.updated_at DESC",
            "-created_at": "pr.created_at DESC",
            "created_at": "pr.created_at ASC",
            "-severity": f"{sev_rank} DESC, pr.updated_at DESC",
            "severity": f"{sev_rank} ASC, pr.updated_at DESC",
        }
        order_sql = order_map.get(sort, "pr.updated_at DESC")

        where_sql = " AND ".join(where)
        total = conn.execute(f"SELECT COUNT(*) FROM problems pr WHERE {where_sql}", params).fetchone()[0]
        offset = (page - 1) * page_size
        rows = conn.execute(
            f"""
            SELECT pr.*, p.name AS project_name
            FROM problems pr
            LEFT JOIN projects p ON p.id = pr.project_id AND p.is_deleted = 0
            WHERE {where_sql}
            ORDER BY {order_sql}
            LIMIT ? OFFSET ?
            """,
            [*params, page_size, offset],
        ).fetchall()
        return [dict(r) for r in rows], int(total)

    @staticmethod
    def mark_deleted(conn: sqlite3.Connection, problem_id: str, deleted_at: str, trash_path: str) -> None:
        conn.execute(
            "UPDATE problems SET is_deleted = 1, deleted_at = ?, file_path = ? WHERE id = ?",
            (deleted_at, trash_path, problem_id),
        )
        conn.execute("DELETE FROM problems_fts WHERE id = ?", (problem_id,))
