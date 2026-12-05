"""SQLite tag repository."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.exceptions import AppError

DEFAULT_TAG_COLOR = "#607D8B"


class TagRepo:
    """Manage tags and many-to-many record_tags / knowledge_tags associations."""

    @staticmethod
    def ensure_tags(conn: sqlite3.Connection, names: list[str], created_at: str) -> list[int]:
        tag_ids: list[int] = []
        seen: set[str] = set()
        for raw in names:
            name = raw.strip()
            if not name or name in seen:
                continue
            seen.add(name)
            row = conn.execute("SELECT id FROM tags WHERE name = ?", (name,)).fetchone()
            if row:
                tag_ids.append(int(row["id"]))
            else:
                cur = conn.execute(
                    "INSERT INTO tags (name, color, created_at) VALUES (?, ?, ?)",
                    (name, DEFAULT_TAG_COLOR, created_at),
                )
                tag_ids.append(int(cur.lastrowid))
        return tag_ids

    @staticmethod
    def sync_record_tags(
        conn: sqlite3.Connection, record_id: str, names: list[str], created_at: str
    ) -> list[str]:
        conn.execute("DELETE FROM record_tags WHERE record_id = ?", (record_id,))
        tag_ids = TagRepo.ensure_tags(conn, names, created_at)
        for tid in tag_ids:
            conn.execute(
                "INSERT OR IGNORE INTO record_tags (record_id, tag_id) VALUES (?, ?)",
                (record_id, tid),
            )
        return TagRepo.get_record_tag_names(conn, record_id)

    @staticmethod
    def get_record_tag_names(conn: sqlite3.Connection, record_id: str) -> list[str]:
        rows = conn.execute(
            """
            SELECT t.name FROM tags t
            JOIN record_tags rt ON rt.tag_id = t.id
            WHERE rt.record_id = ?
            ORDER BY t.name
            """,
            (record_id,),
        ).fetchall()
        return [r["name"] for r in rows]

    @staticmethod
    def sync_knowledge_tags(
        conn: sqlite3.Connection, article_id: str, names: list[str], created_at: str
    ) -> list[str]:
        conn.execute("DELETE FROM knowledge_tags WHERE article_id = ?", (article_id,))
        tag_ids = TagRepo.ensure_tags(conn, names, created_at)
        for tid in tag_ids:
            conn.execute(
                "INSERT OR IGNORE INTO knowledge_tags (article_id, tag_id) VALUES (?, ?)",
                (article_id, tid),
            )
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
    def list_tags(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT t.id, t.name, t.color, t.created_at,
                   (SELECT COUNT(*) FROM record_tags rt
                    JOIN records r ON r.id = rt.record_id
                    WHERE rt.tag_id = t.id AND r.is_deleted = 0) AS record_count,
                   (SELECT COUNT(*) FROM knowledge_tags kt
                    JOIN knowledge_articles ka ON ka.id = kt.article_id
                    WHERE kt.tag_id = t.id AND ka.is_deleted = 0) AS article_count
            FROM tags t
            ORDER BY (record_count + article_count) DESC, t.name ASC
            """
        ).fetchall()
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "color": r["color"],
                "created_at": r["created_at"],
                "record_count": r["record_count"],
                "article_count": r["article_count"],
                "total_count": r["record_count"] + r["article_count"],
            }
            for r in rows
        ]

    @staticmethod
    def create_tag(conn: sqlite3.Connection, name: str, color: str, created_at: str) -> dict[str, Any]:
        clean = name.strip()
        existing = conn.execute("SELECT id FROM tags WHERE name = ?", (clean,)).fetchone()
        if existing:
            raise AppError("E-2002", f"标签 '{clean}' 已存在", status_code=409)
        cur = conn.execute(
            "INSERT INTO tags (name, color, created_at) VALUES (?, ?, ?)",
            (clean, color or DEFAULT_TAG_COLOR, created_at),
        )
        row = conn.execute("SELECT * FROM tags WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    @staticmethod
    def update_tag(
        conn: sqlite3.Connection, tag_id: int, name: str | None, color: str | None
    ) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM tags WHERE id = ?", (tag_id,)).fetchone()
        if not row:
            raise AppError("E-2001", "标签不存在", status_code=404)
        new_name = name.strip() if name is not None else row["name"]
        new_color = color if color is not None else row["color"]
        if new_name != row["name"]:
            dup = conn.execute(
                "SELECT id FROM tags WHERE name = ? AND id != ?", (new_name, tag_id)
            ).fetchone()
            if dup:
                raise AppError("E-2002", f"标签 '{new_name}' 已存在", status_code=409)
        conn.execute(
            "UPDATE tags SET name = ?, color = ? WHERE id = ?",
            (new_name, new_color, tag_id),
        )
        updated = conn.execute("SELECT * FROM tags WHERE id = ?", (tag_id,)).fetchone()
        return dict(updated)

    @staticmethod
    def delete_or_merge_tag(
        conn: sqlite3.Connection, tag_id: int, merge_into_id: int | None = None
    ) -> None:
        row = conn.execute("SELECT id FROM tags WHERE id = ?", (tag_id,)).fetchone()
        if not row:
            raise AppError("E-2001", "标签不存在", status_code=404)
        if merge_into_id is not None and merge_into_id != tag_id:
            target = conn.execute("SELECT id FROM tags WHERE id = ?", (merge_into_id,)).fetchone()
            if not target:
                raise AppError("E-2001", "合并目标标签不存在", status_code=404)
            conn.execute(
                "INSERT OR IGNORE INTO record_tags (record_id, tag_id) "
                "SELECT record_id, ? FROM record_tags WHERE tag_id = ?",
                (merge_into_id, tag_id),
            )
            conn.execute(
                "INSERT OR IGNORE INTO knowledge_tags (article_id, tag_id) "
                "SELECT article_id, ? FROM knowledge_tags WHERE tag_id = ?",
                (merge_into_id, tag_id),
            )
        conn.execute("DELETE FROM tags WHERE id = ?", (tag_id,))
