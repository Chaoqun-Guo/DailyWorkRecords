"""Full-text FTS5 cross-entity search repository."""

from __future__ import annotations

import html
import json
import re
import sqlite3
from typing import Any

from app.repositories.report_repo import visible_report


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
        details = {}
        params: list[Any] = []
        for kind, (table, title, date, display_date, tag_values, text, fields) in _SOURCES.items():
            if types and kind not in types:
                continue
            if tags and kind not in ("knowledge", "record"):
                continue
            where = [visible_report("e")] if kind == "report" else ["e.is_deleted = 0"]
            if project_id:
                from app.repositories.knowledge_repo import project_scope
                where.append(project_scope("e") if kind == "knowledge" else "e.project_id = ?")
                params.extend([project_id] * (2 if kind == "knowledge" else 1))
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
            projection = f"""SELECT '{kind}' AS entity_type, e.id AS id, e.project_id AS project_id,
                        e.updated_at AS updated_at, {title} AS title, {display_date} AS date,
                        {tag_values} AS tags, {text} AS body"""
            join = f" FROM {table} e JOIN {index}_fts f ON f.id=e.id "
            if limit is not None:
                details[kind] = projection + ", f.rowid AS rid" + join
                projection = f"SELECT '{kind}' AS entity_type, e.id, e.updated_at, f.rowid AS rid"
            queries.append(projection + join + " WHERE " + " AND ".join(where))
        if not queries:
            return [], 0
        union = " UNION ALL ".join(queries)
        order = "ORDER BY updated_at DESC, entity_type DESC, id DESC"
        if limit is None:
            rows = conn.execute(f"SELECT * FROM ({union}) {order}", params)
            total = None
        else:
            # Materialize narrow keys once. Even a page beyond the end returns its total.
            keys = conn.execute(f"""WITH matches AS MATERIALIZED ({union}),
                page AS (SELECT * FROM matches {order} LIMIT ? OFFSET ?)
                SELECT * FROM (SELECT count(*) AS n FROM matches) LEFT JOIN page ON 1 {order}""",
                [*params, limit, offset]).fetchall()
            total = keys[0]["n"]
            if keys[0]["rid"] is None:
                return [], total
            values = {}
            for kind, projection in details.items():
                ids = [k["rid"] for k in keys if k["entity_type"] == kind]
                if ids:
                    sql = projection + "WHERE f.rowid IN (" + ",".join("?" for _ in ids) + ")"
                    for row in conn.execute(sql, ids):
                        values[kind, row["rid"]] = dict(row)
            rows = [values[k["entity_type"], k["rid"]] for k in keys]
        results = []
        for row in rows:
            item = dict(row)
            item.pop("rid", None)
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

# Link discovery is read-only. Use the same live entity catalog as keyword search.
_PERIOD = {
    "record": "e.record_date",
    "task": "CASE WHEN e.status='done' THEN substr(e.completed_at,1,10) END",
    "problem": "CASE WHEN e.status='resolved' THEN substr(e.resolved_at,1,10) END",
}
_REFERENCE = re.compile(r"@\{(record|task|problem|knowledge|report):([A-Za-z0-9_-]+)\}")


def _marker_fields(kind):
    return [field for field in _SOURCES[kind][-1] if field.startswith("f.") and field != "f.tags"]


def trace_links(conn, kind, key, provenance, page, size):
    from app.exceptions import AppError

    table, _, _, _, _, body, _ = _SOURCES[kind]
    index = "knowledge" if kind == "knowledge" else "reports" if kind == "report" else table
    active = "" if kind == "report" else " AND e.is_deleted=0"
    day = _PERIOD.get(kind, "NULL")
    body = " || ' ' || ".join(f"coalesce({field},'')" for field in _marker_fields(kind))
    source = conn.execute(f"""SELECT e.*, {day} AS event_day, {body} AS body
        FROM {table} e LEFT JOIN {index}_fts f ON f.id=e.id WHERE e.id=?{active}""", (key,)).fetchone()
    if not source:
        raise AppError("E-2001", "追溯对象不存在或已删除", 404)
    source = dict(source)
    refs = set(_REFERENCE.findall(source["body"] or ""))
    if provenance:
        refs.add(provenance)
    direct = conn.execute("""
        SELECT target_type,target_id FROM wikilinks WHERE source_type=? AND source_id=?
        UNION SELECT source_type,source_id FROM wikilinks WHERE target_type=? AND target_id=?
        UNION SELECT target_type,target_id FROM record_relations WHERE ?='record' AND record_id=?
        UNION SELECT 'record',record_id FROM record_relations WHERE target_type=? AND target_id=?
    """, (kind, key) * 4)
    refs.update((row[0], row[1]) for row in direct)
    if kind == "record":
        refs.update((k, source[k + "_id"]) for k in ("task", "problem"))

    params = {"refs": json.dumps(list(refs)), "marker": f"@{{{kind}:{key}}}", "id": key,
              "project": source["project_id"], "day": source["event_day"],
              "start": source.get("start_date") or source.get("report_date"),
              "end": source.get("end_date") or source.get("report_date"),
              "limit": size + 1, "offset": (page - 1) * size}
    parts = []
    for target, (table, title, _, _, _, body, _) in _SOURCES.items():
        index = "knowledge" if target == "knowledge" else "reports" if target == "report" else table
        conditions = [] if target == "report" else ["e.is_deleted=0"]
        if target == kind:
            conditions.append("e.id<>:id")
        marker_fields = _marker_fields(target)
        contains = " OR ".join(f"instr({field},:marker)>0" for field in marker_fields)
        reasons = [f"""WHEN e.id IN (SELECT json_extract(value,'$[1]') FROM json_each(:refs)
                       WHERE json_extract(value,'$[0]')='{target}') THEN '直接关联'""",
                   f"WHEN e.id IN (SELECT id FROM {index}_fts f WHERE {contains}) THEN '正文引用本条'"]
        if target == "record" and kind in ("task", "problem"):
            reasons.append(f"WHEN e.{kind}_id=:id THEN '直接关联'")
        if target == "report":
            reasons.append("""WHEN e.type IN ('daily','weekly','monthly') AND :day BETWEEN
                coalesce(e.start_date,e.report_date) AND coalesce(e.end_date,e.report_date)
                THEN '当前统计周期'""")
        elif kind == "report" and source["type"] != "project" and target in _PERIOD:
            reasons.append(f"WHEN {_PERIOD[target]} BETWEEN :start AND :end THEN '当前统计周期'")
        reasons.append("WHEN e.project_id=:project THEN '同项目'")
        parts.append(f"""SELECT '{target}' AS entity_type,e.id,{title} AS title,e.updated_at,
            CASE {' '.join(reasons)} END AS reason
            FROM {table} e
            WHERE {' AND '.join(conditions) or '1'}""")
    rows = conn.execute(f"""WITH links AS MATERIALIZED ({" UNION ALL ".join(parts)})
        SELECT * FROM links WHERE reason IS NOT NULL
        ORDER BY CASE reason WHEN '同项目' THEN 2 WHEN '当前统计周期' THEN 1 ELSE 0 END,
        updated_at DESC,entity_type,id LIMIT :limit OFFSET :offset""", params)
    items = [dict(row) for row in rows]
    return {"items": items[:size], "more": len(items) > size, "marker": params["marker"]}
