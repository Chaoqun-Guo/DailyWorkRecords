"""SQLite repository for knowledge_articles and knowledge_fts."""

from __future__ import annotations

import sqlite3
from typing import Any


def project_scope(alias: str) -> str:
    if alias not in {"e", "ka", "k"}:
        raise ValueError("unexpected alias")
    return (f"({alias}.project_id = ? OR {alias}.id IN (SELECT target_id FROM wikilinks "
            "WHERE source_type='project' AND source_id=? AND target_type='knowledge'))")


class KnowledgeRepo:
    @staticmethod
    def insert(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        conn.execute(
            """
            INSERT INTO knowledge_articles (
                id, type, title, project_id, reading_status, source_url,
                created_at, updated_at, is_deleted, deleted_at, file_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?)
            """,
            (
                row["id"],
                row["type"],
                row["title"],
                row.get("project_id") or None,
                row["reading_status"],
                row.get("source_url", ""),
                row["created_at"],
                row["updated_at"],
                row["file_path"],
            ),
        )

    @staticmethod
    def update(conn: sqlite3.Connection, article_id: str, row: dict[str, Any]) -> None:
        conn.execute(
            """
            UPDATE knowledge_articles
            SET title = ?, project_id = ?, reading_status = ?, source_url = ?, updated_at = ?, file_path = ?
            WHERE id = ?
            """,
            (
                row["title"],
                row.get("project_id") or None,
                row["reading_status"],
                row.get("source_url", ""),
                row["updated_at"],
                row["file_path"],
                article_id,
            ),
        )

    @staticmethod
    def get_by_id(
        conn: sqlite3.Connection, article_id: str, include_deleted: bool = False
    ) -> dict[str, Any] | None:
        sql = (
            "SELECT ka.*, p.name AS project_name FROM knowledge_articles ka "
            "LEFT JOIN projects p ON p.id = ka.project_id AND p.is_deleted = 0 "
            "WHERE ka.id = ?"
        )
        if not include_deleted:
            sql += " AND ka.is_deleted = 0"
        row = conn.execute(sql, (article_id,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def get_tag_names(conn: sqlite3.Connection, article_id: str) -> list[str]:
        rows = conn.execute(
            """
            SELECT t.name FROM tags t
            JOIN knowledge_tags kt ON kt.tag_id = t.id
            WHERE kt.article_id = ?
            ORDER BY t.name
            """,
            (article_id,),
        ).fetchall()
        return [r["name"] for r in rows]

    @staticmethod
    def sync_fts(
        conn: sqlite3.Connection, article_id: str, title: str, content: str, tags: list[str]
    ) -> None:
        conn.execute("DELETE FROM knowledge_fts WHERE id = ?", (article_id,))
        conn.execute(
            "INSERT INTO knowledge_fts (id, title, content, tags) VALUES (?, ?, ?, ?)",
            (article_id, title or "", content or "", " ".join(tags)),
        )

    @staticmethod
    def list_articles(
        conn: sqlite3.Connection,
        art_type: str | None = None,
        reading_status: str | None = None,
        project_id: str | None = None,
        tag: str | None = None,
        page: int = 1,
        page_size: int = 20,
        *,
        q: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        has_source: bool | None = None,
        sort: str = "-updated_at",
    ) -> tuple[list[dict[str, Any]], int]:
        where = ["ka.is_deleted = 0"]
        params: list[Any] = []
        if art_type:
            where.append("ka.type = ?")
            params.append(art_type)
        if reading_status:
            where.append("ka.reading_status = ?")
            params.append(reading_status)
        if project_id:
            where.append(project_scope("ka"))
            params.extend([project_id, project_id])
        if tag:
            where.append(
                "EXISTS (SELECT 1 FROM knowledge_tags kt JOIN tags t ON t.id = kt.tag_id "
                "WHERE kt.article_id = ka.id AND t.name = ?)"
            )
            params.append(tag)
        if start_date:
            where.append("substr(ka.created_at, 1, 10) >= ?")
            params.append(start_date)
        if end_date:
            where.append("substr(ka.created_at, 1, 10) <= ?")
            params.append(end_date)
        if has_source is True:
            where.append("ka.source_url IS NOT NULL AND TRIM(ka.source_url) != ''")
        elif has_source is False:
            where.append("(ka.source_url IS NULL OR TRIM(ka.source_url) = '')")
        if q and q.strip():
            like_q = f"%{q.strip()}%"
            where.append(
                "(ka.title LIKE ? OR COALESCE(ka.source_url, '') LIKE ? "
                "OR ka.id IN (SELECT id FROM knowledge_fts WHERE content LIKE ? OR tags LIKE ?))"
            )
            params.extend([like_q, like_q, like_q, like_q])

        sort_map = {
            "-updated_at": "ka.updated_at DESC, ka.created_at DESC",
            "updated_at": "ka.updated_at ASC, ka.created_at ASC",
            "-created_at": "ka.created_at DESC, ka.updated_at DESC",
            "created_at": "ka.created_at ASC, ka.updated_at ASC",
            "title": "ka.title COLLATE NOCASE ASC, ka.created_at DESC",
            "-title": "ka.title COLLATE NOCASE DESC, ka.created_at DESC",
        }
        order_by = sort_map.get(sort, "ka.updated_at DESC, ka.created_at DESC")

        where_sql = " AND ".join(where)
        total = conn.execute(
            f"SELECT COUNT(*) FROM knowledge_articles ka WHERE {where_sql}", params
        ).fetchone()[0]
        offset = (page - 1) * page_size
        rows = conn.execute(
            f"""
            SELECT ka.*, p.name AS project_name
            FROM knowledge_articles ka
            LEFT JOIN projects p ON p.id = ka.project_id AND p.is_deleted = 0
            WHERE {where_sql}
            ORDER BY {order_by}
            LIMIT ? OFFSET ?
            """,
            [*params, page_size, offset],
        ).fetchall()
        return [dict(r) for r in rows], int(total)

    @staticmethod
    def mark_deleted(conn: sqlite3.Connection, article_id: str, deleted_at: str, trash_path: str) -> None:
        conn.execute(
            "UPDATE knowledge_articles SET is_deleted = 1, deleted_at = ?, file_path = ? WHERE id = ?",
            (deleted_at, trash_path, article_id),
        )
        conn.execute("DELETE FROM knowledge_fts WHERE id = ?", (article_id,))
