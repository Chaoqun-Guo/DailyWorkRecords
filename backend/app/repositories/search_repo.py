"""Full-text FTS5 cross-entity search repository."""

from __future__ import annotations

import html
import re
import sqlite3
from typing import Any


def _make_highlight_snippet(text: str, query: str, max_len: int = 160) -> str:
    clean = " ".join((text or "").split())
    if not clean:
        return ""
    idx = clean.lower().find(query.lower())
    if idx == -1:
        return html.escape(clean[:max_len]) + ("..." if len(clean) > max_len else "")
    start = max(0, idx - 40)
    end = min(len(clean), idx + len(query) + 80)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(clean) else ""
    chunk = html.escape(clean[start:end])
    pattern = re.compile(re.escape(html.escape(query)), re.IGNORECASE)
    highlighted = pattern.sub(lambda m: f"<mark>{m.group(0)}</mark>", chunk)
    return f"{prefix}{highlighted}{suffix}"


class SearchRepo:
    @staticmethod
    def search_all(conn: sqlite3.Connection, query: str, **filters: Any) -> list[dict[str, Any]]:
        # Hybrid ranking and RAG need the full matched set before fusion.
        return SearchRepo.search_page(conn, query, **filters)[0]

    @staticmethod
    def search_page(
        conn: sqlite3.Connection,
        query: str,
        types: set[str] | None = None,
        project_id: str | None = None,
        tags: list[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        q = query.strip()
        if not q:
            return [], 0
        literal = q.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        queries = []
        params: list[Any] = []
        for kind, (table, title, date, display_date, tag_values, text, fields) in _SOURCES.items():
            if types and kind not in types:
                continue
            if tags and kind not in ("knowledge", "record"):
                continue
            where = [] if kind == "report" else ["e.is_deleted = 0"]
            if project_id:
                where.append("e.project_id = ?")
                params.append(project_id)
            if start_date:
                where.append(f"{date} >= ?")
                params.append(start_date)
            if end_date:
                where.append(f"{date} <= ?")
                params.append(end_date)
            for tag in tags or []:
                key = "record_id" if kind == "record" else "article_id"
                where.append(f"EXISTS (SELECT 1 FROM {kind}_tags link JOIN tags tg ON tg.id = link.tag_id "
                             f"WHERE link.{key} = e.id AND tg.name = ?)")
                params.append(tag)
            where.append("(" + " OR ".join(f"{field} LIKE ? ESCAPE '!'" for field in fields) + ")")
            params.extend([f"%{literal}%"] * len(fields))
            # Identifiers and projections come exclusively from the static catalog.
            index = "reports" if kind == "report" else table
            if kind == "knowledge":
                index = "knowledge"
            queries.append(f"""
                SELECT '{kind}' AS entity_type, e.id AS id, e.project_id AS project_id,
                       e.updated_at AS updated_at, {title} AS title, {display_date} AS date,
                       {tag_values} AS tags, {text} AS body
                FROM {table} e JOIN {index}_fts f ON f.id = e.id
                WHERE {' AND '.join(where)}
            """)
        if not queries:
            return [], 0
        union = " UNION ALL ".join(queries)
        sql = f"SELECT * FROM ({union}) ORDER BY updated_at DESC, entity_type DESC, id DESC"
        total = None
        if limit is not None:
            total = conn.execute(f"SELECT count(*) FROM ({union})", params).fetchone()[0]
            if offset >= total:
                return [], total
            sql += " LIMIT ? OFFSET ?"
            params.extend((limit, offset))
        results = []
        for row in conn.execute(sql, params):
            item = dict(row)
            item["snippet"] = _make_highlight_snippet(item.pop("body"), q)
            item["tags"] = (item["tags"] or "").split()
            results.append(item)
        return results, len(results) if total is None else total


# Table, display title, filter date, display date, tags, snippet source, literal match fields.
_UPDATED = "substr(e.updated_at, 1, 10)"
_CREATED = "substr(e.created_at, 1, 10)"
_SOURCES = {
    "record": ("records", "coalesce(nullif(e.title, ''), '工作记录 (' || e.record_date || ')')",
               "e.record_date", "e.record_date", "f.tags", "e.title || ' ' || coalesce(f.content,'')",
               ("e.title", "f.content", "f.tags")),
    "task": ("tasks", "e.title", _CREATED, f"coalesce(nullif(e.due_date, ''), {_UPDATED})",
             "e.priority || ' ' || e.status",
             "e.title || ' ' || coalesce(f.description,'') || ' ' || coalesce(f.content,'')",
             ("e.title", "e.description", "f.content")),
    "problem": ("problems", "e.title", _CREATED, _UPDATED, "e.status",
                "coalesce(f.phenomenon,'') || ' ' || coalesce(f.root_cause,'') || ' ' || coalesce(f.solution,'')",
                ("e.title", "f.phenomenon", "f.root_cause", "f.solution")),
    "knowledge": ("knowledge_articles", "e.title", _CREATED, _UPDATED, "f.tags",
                  "e.title || ' ' || coalesce(f.content,'')", ("e.title", "f.content", "f.tags")),
    "report": ("report_metadata", "upper(e.type) || ' · ' || e.report_date", "e.report_date", "e.report_date",
               "e.type", "coalesce(f.title,'') || ' ' || coalesce(f.content,'')", ("f.title", "f.content")),
}
