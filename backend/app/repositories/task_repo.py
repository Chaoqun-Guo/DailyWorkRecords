"""SQLite repository for tasks and tasks_fts."""

from __future__ import annotations

import sqlite3
from typing import Any


class TaskRepo:
    @staticmethod
    def insert(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        conn.execute(
            """
            INSERT INTO tasks (
                id, title, description, project_id, status, priority,
                due_date, completed_at, created_at, updated_at, is_deleted, deleted_at, file_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?)
            """,
            (
                row["id"],
                row["title"],
                row["description"],
                row["project_id"] or None,
                row["status"],
                row["priority"],
                row["due_date"],
                row["completed_at"],
                row["created_at"],
                row["updated_at"],
                row["file_path"],
            ),
        )

    @staticmethod
    def update(conn: sqlite3.Connection, task_id: str, row: dict[str, Any]) -> None:
        conn.execute(
            """
            UPDATE tasks
            SET title = ?, description = ?, project_id = ?, status = ?, priority = ?,
                due_date = ?, completed_at = ?, updated_at = ?, file_path = ?
            WHERE id = ?
            """,
            (
                row["title"],
                row["description"],
                row["project_id"] or None,
                row["status"],
                row["priority"],
                row["due_date"],
                row["completed_at"],
                row["updated_at"],
                row["file_path"],
                task_id,
            ),
        )

    @staticmethod
    def get_by_id(
        conn: sqlite3.Connection, task_id: str, include_deleted: bool = False
    ) -> dict[str, Any] | None:
        sql = (
            "SELECT t.*, p.name AS project_name FROM tasks t "
            "LEFT JOIN projects p ON p.id = t.project_id AND p.is_deleted = 0 "
            "WHERE t.id = ?"
        )
        if not include_deleted:
            sql += " AND t.is_deleted = 0"
        row = conn.execute(sql, (task_id,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def sync_fts(
        conn: sqlite3.Connection, task_id: str, title: str, description: str, content: str
    ) -> None:
        conn.execute("DELETE FROM tasks_fts WHERE id = ?", (task_id,))
        conn.execute(
            "INSERT INTO tasks_fts (id, title, description, content) VALUES (?, ?, ?, ?)",
            (task_id, title or "", description or "", content or ""),
        )

    @staticmethod
    def _build_filter_clauses(
        *,
        status: str | None = None,
        priority: str | None = None,
        project_id: str | None = None,
        due_before: str | None = None,
        due_after: str | None = None,
        q: str | None = None,
        scope: str = "all",
        today: str = "",
    ) -> tuple[list[str], list[Any]]:
        where = ["t.is_deleted = 0"]
        params: list[Any] = []
        if status:
            where.append("t.status = ?")
            params.append(status)
        if priority:
            where.append("t.priority = ?")
            params.append(priority)
        if project_id:
            where.append("t.project_id = ?")
            params.append(project_id)
        if due_before:
            where.append("t.due_date IS NOT NULL AND t.due_date <= ?")
            params.append(due_before)
        if due_after:
            where.append("t.due_date IS NOT NULL AND t.due_date >= ?")
            params.append(due_after)
        if q and q.strip():
            where.append("(t.title LIKE ? OR t.description LIKE ?)")
            like_q = f"%{q.strip()}%"
            params.extend([like_q, like_q])
        if scope == "history":
            # Completed tasks can also be active. A deadline is not a completion date.
            where.append("t.status = 'done'")
        elif scope == "active" and today:
            where.append("NOT (t.status = 'done' AND t.due_date IS NOT NULL AND t.due_date < ?)")
            params.append(today)
        return where, params

    @staticmethod
    def _resolve_order_by(sort: str, *, history: bool = False) -> str:
        sort_map = {
            "priority": "t.priority ASC, COALESCE(t.due_date, '9999-99-99') ASC, t.created_at DESC",
            "-created_at": "t.created_at DESC",
            "created_at": "t.created_at ASC",
            "-updated_at": "t.updated_at DESC",
            "-completed_at": "COALESCE(t.completed_at, t.updated_at) DESC, t.due_date DESC",
            "due_date": "COALESCE(t.due_date, '9999-99-99') ASC, t.priority ASC",
            "-due_date": "COALESCE(t.due_date, '') DESC, t.priority ASC, t.created_at DESC",
        }
        if history:
            # History compares absolute times across offsets. Unknown completion dates sort last.
            sort_map["-completed_at"] = "julianday(t.completed_at) DESC, t.due_date DESC"
            return sort_map.get(sort, sort_map["-completed_at"]) + ", t.id ASC"
        return sort_map.get(sort, sort_map["priority"])

    @staticmethod
    def list_tasks(
        conn: sqlite3.Connection,
        status: str | None = None,
        priority: str | None = None,
        project_id: str | None = None,
        due_before: str | None = None,
        due_after: str | None = None,
        q: str | None = None,
        sort: str = "",
        page: int = 1,
        page_size: int = 50,
        *,
        scope: str = "all",
        today: str = "",
    ) -> tuple[list[dict[str, Any]], int]:
        where, params = TaskRepo._build_filter_clauses(
            status=status,
            priority=priority,
            project_id=project_id,
            due_before=due_before,
            due_after=due_after,
            q=q,
            scope=scope,
            today=today,
        )
        order_by = TaskRepo._resolve_order_by(sort, history=scope == "history")
        where_sql = " AND ".join(where)

        total = conn.execute(f"SELECT COUNT(*) FROM tasks t WHERE {where_sql}", params).fetchone()[0]
        offset = (page - 1) * page_size
        rows = conn.execute(
            f"""
            SELECT t.*, p.name AS project_name
            FROM tasks t
            LEFT JOIN projects p ON p.id = t.project_id AND p.is_deleted = 0
            WHERE {where_sql}
            ORDER BY {order_by}
            LIMIT ? OFFSET ?
            """,
            [*params, page_size, offset],
        ).fetchall()
        return [dict(r) for r in rows], int(total)

    @staticmethod
    def list_today(
        conn: sqlite3.Connection,
        today: str,
        *,
        status: str | None = None,
        priority: str | None = None,
        project_id: str | None = None,
        due_before: str | None = None,
        due_after: str | None = None,
        q: str | None = None,
        sort: str = "",
    ) -> list[dict[str, Any]]:
        where, params = TaskRepo._build_filter_clauses(
            status=status,
            priority=priority,
            project_id=project_id,
            due_before=due_before,
            due_after=due_after,
            q=q,
        )
        where.append(
            "("
            "t.status = 'doing' "
            "OR (t.status = 'todo' AND t.due_date IS NOT NULL AND t.due_date <= ?) "
            "OR (t.status = 'done' AND substr(t.completed_at, 1, 10) = ?)"
            ")"
        )
        params.extend([today, today])
        order_by = (
            TaskRepo._resolve_order_by(sort)
            if sort
            else (
                "CASE t.status WHEN 'doing' THEN 0 WHEN 'todo' THEN 1 ELSE 2 END, "
                "t.priority ASC, COALESCE(t.due_date, '9999-99-99') ASC"
            )
        )
        rows = conn.execute(
            f"""
            SELECT t.*, p.name AS project_name
            FROM tasks t
            LEFT JOIN projects p ON p.id = t.project_id AND p.is_deleted = 0
            WHERE {' AND '.join(where)}
            ORDER BY {order_by}
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def list_overdue(
        conn: sqlite3.Connection,
        today: str,
        *,
        status: str | None = None,
        priority: str | None = None,
        project_id: str | None = None,
        due_before: str | None = None,
        due_after: str | None = None,
        q: str | None = None,
        sort: str = "",
    ) -> list[dict[str, Any]]:
        where, params = TaskRepo._build_filter_clauses(
            status=status,
            priority=priority,
            project_id=project_id,
            due_before=due_before,
            due_after=due_after,
            q=q,
        )
        where.extend(["t.status IN ('todo', 'doing')", "t.due_date IS NOT NULL", "t.due_date < ?"])
        params.append(today)
        order_by = TaskRepo._resolve_order_by(sort) if sort else "t.due_date ASC, t.priority ASC"
        rows = conn.execute(
            f"""
            SELECT t.*, p.name AS project_name
            FROM tasks t
            LEFT JOIN projects p ON p.id = t.project_id AND p.is_deleted = 0
            WHERE {' AND '.join(where)}
            ORDER BY {order_by}
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def mark_deleted(conn: sqlite3.Connection, task_id: str, deleted_at: str, trash_path: str) -> None:
        conn.execute(
            "UPDATE tasks SET is_deleted = 1, deleted_at = ?, file_path = ? WHERE id = ?",
            (deleted_at, trash_path, task_id),
        )
        conn.execute("DELETE FROM tasks_fts WHERE id = ?", (task_id,))
