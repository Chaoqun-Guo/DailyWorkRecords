"""Wikilink indexing repository for bidirectional links."""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from app.exceptions import AppError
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

    @staticmethod
    def _lookup_active_title(
        conn: sqlite3.Connection, entity_type: str | None, entity_id: str | None
    ) -> str | None:
        if not entity_type or not entity_id:
            return None
        table_col = {
            "record": ("records", "title"),
            "knowledge": ("knowledge_articles", "title"),
            "problem": ("problems", "title"),
            "project": ("projects", "name"),
        }.get(entity_type)
        if not table_col:
            return None
        table, col = table_col
        row = conn.execute(
            f"SELECT {col} AS title FROM {table} WHERE id = ? AND is_deleted = 0",
            (entity_id,),
        ).fetchone()
        return (str(row["title"]).strip() or str(entity_id)) if row else None

    @staticmethod
    def get_outgoing_links(
        conn: sqlite3.Connection, source_type: str, source_id: str
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT target_title, target_type, target_id, created_at
            FROM wikilinks
            WHERE source_type = ? AND source_id = ?
            ORDER BY id ASC
            """,
            (source_type, source_id),
        ).fetchall()

        results: list[dict[str, Any]] = []
        seen: set[tuple[str | None, str | None, str]] = set()
        for r in rows:
            t_type = r["target_type"]
            t_id = r["target_id"]
            raw_title = str(r["target_title"] or "").strip()
            resolved_title = WikilinkRepo._lookup_active_title(conn, t_type, t_id)
            if t_type and t_id and resolved_title is None:
                # Target was soft-deleted or removed
                t_type = None
                t_id = None
            key = (t_type, t_id, raw_title)
            if key in seen or not raw_title:
                continue
            seen.add(key)
            results.append(
                {
                    "target_title": raw_title,
                    "display_title": resolved_title or raw_title,
                    "target_type": t_type,
                    "target_id": t_id,
                    "resolved": bool(t_type and t_id),
                    "created_at": r["created_at"],
                }
            )
        return results


def resolve_manual_link_target(
    db: Any,
    *,
    source_type: str,
    source_id: str,
    target_type: str | None = None,
    target_id: str | None = None,
    target_title: str = "",
) -> tuple[str | None, str | None, str]:
    """Resolve and validate the target entity for a manual [[wikilink]]."""
    resolved_title = target_title.strip()
    resolved_type = target_type
    resolved_id = (target_id or "").strip() or None

    if resolved_id is not None:
        with db.read_conn() as conn:
            types_to_check = (
                [resolved_type] if resolved_type else ["knowledge", "record", "problem", "project"]
            )
            found_title: str | None = None
            found_type: str | None = None
            for etype in types_to_check:
                t_title = WikilinkRepo._lookup_active_title(conn, etype, resolved_id)
                if t_title is not None:
                    found_title = t_title
                    found_type = etype
                    break
        if found_title is None or found_type is None:
            raise AppError("E-2001", "待关联的目标内容不存在或已删除", status_code=404)
        resolved_title = found_title
        resolved_type = found_type

    if not resolved_title:
        raise AppError("E-3001", "请指定要关联的目标文档或标题", status_code=400)

    if resolved_type == source_type and resolved_id == source_id:
        raise AppError("E-3001", "不能将条目关联到其自身", status_code=400)

    return resolved_type, resolved_id, resolved_title


def append_manual_wikilink(
    content: str, resolved_title: str, resolved_id: str | None = None
) -> tuple[str, bool]:
    """Append [[resolved_title]] into the 相关关联 line unless already linked."""
    title_pat = re.compile(r"\[\[" + re.escape(resolved_title) + r"(?:\|[^\]]+)?\]\]")
    id_pat = re.compile(r"\[\[" + re.escape(resolved_id) + r"(?:\|[^\]]+)?\]\]") if resolved_id else None
    if title_pat.search(content) or (id_pat and id_pat.search(content)):
        return content, True

    token = f"[[{resolved_title}]]"
    stripped = content.rstrip()
    if not stripped:
        return f"相关关联：{token}", False
    lines = stripped.splitlines()
    if lines and lines[-1].startswith("相关关联："):
        lines[-1] = f"{lines[-1]} {token}"
        return "\n".join(lines), False
    return f"{stripped}\n\n相关关联：{token}", False


def remove_manual_wikilink(
    db: Any,
    content: str,
    *,
    target_title: str = "",
    target_id: str | None = None,
) -> str:
    """Remove a manual [[wikilink]] association from Markdown content."""
    tokens: list[str] = []
    if target_title.strip():
        tokens.append(target_title.strip())
    if target_id and target_id.strip():
        tokens.append(target_id.strip())
        with db.read_conn() as conn:
            for etype in ("knowledge", "record", "problem", "project"):
                found = WikilinkRepo._lookup_active_title(conn, etype, target_id.strip())
                if found and found not in tokens:
                    tokens.append(found)

    if not tokens:
        raise AppError("E-3001", "请指定要移除的关联目标", status_code=400)

    new_content = content
    removed = False
    for tok in tokens:
        pat = re.compile(r"[ \t]*\[\[" + re.escape(tok) + r"(?:\|[^\]]+)?\]\][ \t]*")
        replaced = pat.sub(" ", new_content)
        if replaced != new_content:
            removed = True
            new_content = replaced

    if not removed:
        raise AppError("E-2001", "未在正文中找到对应的手动关联", status_code=404)

    cleaned_lines: list[str] = []
    for ln in new_content.splitlines():
        compact = re.sub(r" {2,}", " ", ln).strip()
        if compact in ("相关关联：", "相关关联:", "相关关联"):
            continue
        cleaned_lines.append(ln.rstrip())
    return "\n".join(cleaned_lines).strip()
