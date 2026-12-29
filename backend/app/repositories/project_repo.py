"""SQLite repository for projects and milestones."""

from __future__ import annotations

import sqlite3
from typing import Any


class ProjectRepo:
    @staticmethod
    def insert(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        conn.execute(
            """
            INSERT INTO projects (
                id, name, slug, description, status, created_at, updated_at, archived_at, is_deleted, deleted_at, file_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?)
            """,
            (
                row["id"],
                row["name"],
                row["slug"],
                row["description"],
                row["status"],
                row["created_at"],
                row["updated_at"],
                row.get("archived_at"),
                row["file_path"],
            ),
        )

    @staticmethod
    def update(conn: sqlite3.Connection, project_id: str, row: dict[str, Any]) -> None:
        conn.execute(
            """
            UPDATE projects
            SET name = ?, description = ?, status = ?, updated_at = ?, archived_at = ?, file_path = ?
            WHERE id = ?
            """,
            (
                row["name"],
                row["description"],
                row["status"],
                row["updated_at"],
                row.get("archived_at"),
                row["file_path"],
                project_id,
            ),
        )

    @staticmethod
    def get_by_id(
        conn: sqlite3.Connection, project_id: str, include_deleted: bool = False
    ) -> dict[str, Any] | None:
        sql = "SELECT * FROM projects WHERE id = ?"
        if not include_deleted:
            sql += " AND is_deleted = 0"
        row = conn.execute(sql, (project_id,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def get_by_slug(conn: sqlite3.Connection, slug: str) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM projects WHERE slug = ?", (slug,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def list_projects(
        conn: sqlite3.Connection, status: str | None = None, sort: str = "-updated_at",
        *, follow_up_day: str | None = None
    ) -> list[dict[str, Any]]:
        where = ["p.is_deleted = 0"]
        params: list[Any] = []
        if status:
            where.append("p.status = ?")
            params.append(status)
        order = "p.updated_at DESC" if sort == "-updated_at" else "p.created_at DESC"
        # Aggregate once for the portfolio. Leave ordinary lookups and reports unchanged.
        prefix = fields = join = ""
        if follow_up_day:
            params[:0] = [follow_up_day, follow_up_day]
            prefix = """
                WITH scheduled(pid,kind,due,missed) AS (
                    SELECT project_id,'task',NULLIF(due_date,''),0 FROM tasks
                    WHERE is_deleted=0 AND project_id IS NOT NULL AND status IN ('todo','doing')
                    UNION ALL
                    SELECT project_id,'milestone',NULLIF(target_date,''),status='missed'
                    FROM milestones WHERE status IN ('pending','missed')
                ), counts AS (
                    SELECT pid, SUM(kind='task') AS pending_tasks, SUM(kind='milestone') AS pending_ms,
                           SUM(missed OR due < ?) AS overdue,
                           SUM(NOT missed AND julianday(due)-julianday(?) BETWEEN 0 AND 6) AS upcoming
                    FROM scheduled GROUP BY pid
                )
            """
            fields = "c.pending_tasks, c.pending_ms, c.overdue, c.upcoming,"
            join = "LEFT JOIN counts c ON p.id=c.pid"
        rows = conn.execute(
            f"""
            {prefix}
            SELECT p.*, {fields}
                   (SELECT COUNT(*) FROM tasks t WHERE t.project_id = p.id AND t.is_deleted = 0) AS total_tasks,
                   (SELECT COUNT(*) FROM tasks t WHERE t.project_id = p.id AND t.is_deleted = 0 AND t.status = 'done') AS done_tasks,
                   (SELECT COUNT(*) FROM records r WHERE r.project_id = p.id AND r.is_deleted = 0) AS total_records,
                   (SELECT COUNT(*) FROM problems pr WHERE pr.project_id = p.id AND pr.is_deleted = 0 AND pr.status != 'resolved') AS open_problems
            FROM projects p {join}
            WHERE {' AND '.join(where)}
            ORDER BY {order}
            """,
            params,
        ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            if follow_up_day:
                d["follow_up"] = dict(tasks=d.pop("pending_tasks") or 0, milestones=d.pop("pending_ms") or 0,
                                      issues=d["open_problems"], overdue=d.pop("overdue") or 0,
                                      upcoming=d.pop("upcoming") or 0)
            total_t = d["total_tasks"]
            done_t = d["done_tasks"]
            d["progress_percent"] = round((done_t / total_t) * 100) if total_t > 0 else 0
            results.append(d)
        return results

    @staticmethod
    def list_milestones(
        conn: sqlite3.Connection, project_id: str, *, milestone_id: str | None = None, with_tasks: bool = False
    ) -> list[dict[str, Any]]:
        sql = "SELECT m.* FROM milestones m"
        if with_tasks:
            sql = """
                SELECT m.*, t.status AS task_status
                FROM milestones m
                LEFT JOIN tasks t ON m.source_type IN ('task', 'timeline')
                    AND t.id = m.source_id AND t.is_deleted = 0
                    AND (t.project_id IS NULL OR t.project_id = m.project_id)
            """
        sql += " WHERE m.project_id = ?"
        params = [project_id]
        if milestone_id is not None:
            sql += " AND m.id = ?"
            params.append(milestone_id)
        sql += " ORDER BY COALESCE(m.target_date, '9999-99-99') ASC, m.created_at ASC"
        rows = conn.execute(sql, params).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["source_type"] = d.get("source_type") or "custom"
            results.append(d)
        return results

    @staticmethod
    def get_milestone_by_source(
        conn: sqlite3.Connection, project_id: str, source_type: str, source_id: str
    ) -> dict[str, Any] | None:
        """Return an existing milestone in the project matching a source entity."""
        row = conn.execute(
            """
            SELECT * FROM milestones
            WHERE project_id = ? AND source_type = ? AND source_id = ?
            LIMIT 1
            """,
            (project_id, source_type, source_id),
        ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def insert_milestone(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        conn.execute(
            """
            INSERT INTO milestones (
                id, project_id, title, description, target_date, status,
                source_type, source_id, completed_at, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["id"],
                row["project_id"],
                row["title"],
                row["description"],
                row["target_date"],
                row["status"],
                row.get("source_type") or "custom",
                row.get("source_id"),
                row["completed_at"],
                row["created_at"],
                row["updated_at"],
            ),
        )

    @staticmethod
    def update_milestone(conn: sqlite3.Connection, milestone_id: str, row: dict[str, Any]) -> None:
        conn.execute(
            """
            UPDATE milestones
            SET title = ?, description = ?, target_date = ?, status = ?, completed_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                row["title"],
                row["description"],
                row["target_date"],
                row["status"],
                row["completed_at"],
                row["updated_at"],
                milestone_id,
            ),
        )

    @staticmethod
    def delete_milestone(conn: sqlite3.Connection, project_id: str, milestone_id: str) -> int:
        """Delete a milestone by id within a project."""
        cur = conn.execute(
            "DELETE FROM milestones WHERE id = ? AND project_id = ?",
            (milestone_id, project_id),
        )
        return int(cur.rowcount)

    @staticmethod
    def mark_deleted(conn: sqlite3.Connection, project_id: str, deleted_at: str, trash_path: str) -> None:
        conn.execute(
            "UPDATE projects SET is_deleted = 1, deleted_at = ?, file_path = ? WHERE id = ?",
            (deleted_at, trash_path, project_id),
        )
