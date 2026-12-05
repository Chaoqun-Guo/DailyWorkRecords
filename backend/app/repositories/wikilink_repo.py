"""Wikilink indexing repository for bidirectional links."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.utils.markdown_utils import extract_wikilinks


class WikilinkRepo:
    """Persist and resolve [[wikilink]] references in SQLite."""

    @staticmethod
    def resolve_target(conn: sqlite3.Connection, target: str) -> tuple[str | None, str | None]:
        # Try UUID match first across entities
        for table, etype in (
            ("records", "record"),
            ("knowledge_articles", "knowledge"),
            ("problems", "problem"),
            ("projects", "project"),
        ):
            row = conn.execute(
                f"SELECT id FROM {table} WHERE id = ? AND is_deleted = 0", (target,)
            ).fetchone()
            if row:
                return etype, row["id"]

        # Fallback to exact title/name match
        for table, col, etype in (
            ("knowledge_articles", "title", "knowledge"),
            ("records", "title", "record"),
            ("problems", "title", "problem"),
            ("projects", "name", "project"),
        ):
            row = conn.execute(
                f"SELECT id FROM {table} WHERE {col} = ? AND is_deleted = 0", (target,)
            ).fetchone()
            if row:
                return etype, row["id"]

        return None, None

    @staticmethod
    def sync_links(
        conn: sqlite3.Connection,
        source_type: str,
        source_id: str,
        body: str,
        created_at: str,
    ) -> list[dict[str, Any]]:
        conn.execute(
            "DELETE FROM wikilinks WHERE source_type = ? AND source_id = ?",
            (source_type, source_id),
        )
        targets = extract_wikilinks(body)
        links: list[dict[str, Any]] = []
        for target in targets:
            t_type, t_id = WikilinkRepo.resolve_target(conn, target)
            conn.execute(
                """
                INSERT INTO wikilinks (source_type, source_id, target_title, target_type, target_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (source_type, source_id, target, t_type, t_id, created_at),
            )
            links.append(
                {
                    "target_title": target,
                    "target_type": t_type,
                    "target_id": t_id,
                }
            )
        return links

    @staticmethod
    def get_backlinks(
        conn: sqlite3.Connection, target_type: str, target_id: str, target_title: str = ""
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT source_type, source_id, target_title, created_at
            FROM wikilinks
            WHERE (target_type = ? AND target_id = ?)
               OR (target_id IS NULL AND ? != '' AND target_title = ?)
            ORDER BY created_at DESC
            """,
            (target_type, target_id, target_title, target_title),
        ).fetchall()

        results: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for r in rows:
            key = (r["source_type"], r["source_id"])
            if key in seen:
                continue
            seen.add(key)
            title = ""
            if r["source_type"] == "record":
                s = conn.execute(
                    "SELECT title, record_date FROM records WHERE id = ? AND is_deleted = 0",
                    (r["source_id"],),
                ).fetchone()
                if not s:
                    continue
                title = s["title"] or f"工作记录 ({s['record_date']})"
            elif r["source_type"] == "knowledge":
                s = conn.execute(
                    "SELECT title FROM knowledge_articles WHERE id = ? AND is_deleted = 0",
                    (r["source_id"],),
                ).fetchone()
                if not s:
                    continue
                title = s["title"]
            elif r["source_type"] == "problem":
                s = conn.execute(
                    "SELECT title FROM problems WHERE id = ? AND is_deleted = 0",
                    (r["source_id"],),
                ).fetchone()
                if not s:
                    continue
                title = s["title"]
            elif r["source_type"] == "project":
                s = conn.execute(
                    "SELECT name FROM projects WHERE id = ? AND is_deleted = 0",
                    (r["source_id"],),
                ).fetchone()
                if not s:
                    continue
                title = s["name"]

            results.append(
                {
                    "source_type": r["source_type"],
                    "source_id": r["source_id"],
                    "title": title,
                    "created_at": r["created_at"],
                }
            )
        return results
