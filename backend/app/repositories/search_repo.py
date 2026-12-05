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
    def search_all(
        conn: sqlite3.Connection,
        query: str,
        types: set[str] | None = None,
        project_id: str | None = None,
        tags: list[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[dict[str, Any]]:
        q = query.strip()
        if not q:
            return []
        like_q = f"%{q}%"
        wanted = types or {"record", "task", "problem", "knowledge", "report"}
        results: list[dict[str, Any]] = []

        if "record" in wanted:
            where = [
                "r.is_deleted = 0",
                "(r.title LIKE ? OR fts.content LIKE ? OR fts.tags LIKE ?)",
            ]
            params: list[Any] = [like_q, like_q, like_q]
            if project_id:
                where.append("r.project_id = ?")
                params.append(project_id)
            if start_date:
                where.append("r.record_date >= ?")
                params.append(start_date)
            if end_date:
                where.append("r.record_date <= ?")
                params.append(end_date)
            if tags:
                for t in tags:
                    where.append(
                        "EXISTS (SELECT 1 FROM record_tags rt JOIN tags tg ON tg.id = rt.tag_id "
                        "WHERE rt.record_id = r.id AND tg.name = ?)"
                    )
                    params.append(t)

            rows = conn.execute(
                f"""
                SELECT r.id, r.title, r.project_id, r.record_date AS date, r.updated_at,
                       fts.content AS fts_content, fts.tags AS fts_tags
                FROM records r
                JOIN records_fts fts ON fts.id = r.id
                WHERE {' AND '.join(where)}
                ORDER BY r.record_date DESC, r.updated_at DESC
                LIMIT 100
                """,
                params,
            ).fetchall()
            for r in rows:
                results.append(
                    {
                        "entity_type": "record",
                        "id": r["id"],
                        "title": r["title"] or f"工作记录 ({r['date']})",
                        "snippet": _make_highlight_snippet(
                            f"{r['title']} {r['fts_content']}", q
                        ),
                        "project_id": r["project_id"],
                        "tags": [t for t in (r["fts_tags"] or "").split(" ") if t],
                        "date": r["date"],
                        "updated_at": r["updated_at"],
                    }
                )

        if "task" in wanted and not tags:
            where = [
                "t.is_deleted = 0",
                "(t.title LIKE ? OR t.description LIKE ? OR fts.content LIKE ?)",
            ]
            params = [like_q, like_q, like_q]
            if project_id:
                where.append("t.project_id = ?")
                params.append(project_id)
            if start_date:
                where.append("substr(t.created_at, 1, 10) >= ?")
                params.append(start_date)
            if end_date:
                where.append("substr(t.created_at, 1, 10) <= ?")
                params.append(end_date)

            rows = conn.execute(
                f"""
                SELECT t.id, t.title, t.project_id, t.status, t.priority, t.due_date, t.updated_at,
                       fts.description AS fts_desc, fts.content AS fts_content
                FROM tasks t
                JOIN tasks_fts fts ON fts.id = t.id
                WHERE {' AND '.join(where)}
                ORDER BY t.updated_at DESC
                LIMIT 100
                """,
                params,
            ).fetchall()
            for r in rows:
                results.append(
                    {
                        "entity_type": "task",
                        "id": r["id"],
                        "title": r["title"],
                        "snippet": _make_highlight_snippet(
                            f"{r['title']} {r['fts_desc']} {r['fts_content']}", q
                        ),
                        "project_id": r["project_id"],
                        "tags": [r["priority"], r["status"]],
                        "date": r["due_date"] or r["updated_at"][:10],
                        "updated_at": r["updated_at"],
                    }
                )

        if "problem" in wanted and not tags:
            where = [
                "pr.is_deleted = 0",
                "(pr.title LIKE ? OR fts.phenomenon LIKE ? OR fts.root_cause LIKE ? OR fts.solution LIKE ?)",
            ]
            params = [like_q, like_q, like_q, like_q]
            if project_id:
                where.append("pr.project_id = ?")
                params.append(project_id)
            if start_date:
                where.append("substr(pr.created_at, 1, 10) >= ?")
                params.append(start_date)
            if end_date:
                where.append("substr(pr.created_at, 1, 10) <= ?")
                params.append(end_date)

            rows = conn.execute(
                f"""
                SELECT pr.id, pr.title, pr.project_id, pr.status, pr.updated_at,
                       fts.phenomenon, fts.root_cause, fts.solution
                FROM problems pr
                JOIN problems_fts fts ON fts.id = pr.id
                WHERE {' AND '.join(where)}
                ORDER BY pr.updated_at DESC
                LIMIT 100
                """,
                params,
            ).fetchall()
            for r in rows:
                results.append(
                    {
                        "entity_type": "problem",
                        "id": r["id"],
                        "title": r["title"],
                        "snippet": _make_highlight_snippet(
                            f"{r['phenomenon']} {r['root_cause']} {r['solution']}", q
                        ),
                        "project_id": r["project_id"],
                        "tags": [r["status"]],
                        "date": r["updated_at"][:10],
                        "updated_at": r["updated_at"],
                    }
                )

        if "knowledge" in wanted:
            where = [
                "ka.is_deleted = 0",
                "(ka.title LIKE ? OR fts.content LIKE ? OR fts.tags LIKE ?)",
            ]
            params = [like_q, like_q, like_q]
            if project_id:
                where.append("ka.project_id = ?")
                params.append(project_id)
            if start_date:
                where.append("substr(ka.created_at, 1, 10) >= ?")
                params.append(start_date)
            if end_date:
                where.append("substr(ka.created_at, 1, 10) <= ?")
                params.append(end_date)
            if tags:
                for t in tags:
                    where.append(
                        "EXISTS (SELECT 1 FROM knowledge_tags kt JOIN tags tg ON tg.id = kt.tag_id "
                        "WHERE kt.article_id = ka.id AND tg.name = ?)"
                    )
                    params.append(t)

            rows = conn.execute(
                f"""
                SELECT ka.id, ka.title, ka.type, ka.project_id, ka.updated_at,
                       fts.content AS fts_content, fts.tags AS fts_tags
                FROM knowledge_articles ka
                JOIN knowledge_fts fts ON fts.id = ka.id
                WHERE {' AND '.join(where)}
                ORDER BY ka.updated_at DESC
                LIMIT 100
                """,
                params,
            ).fetchall()
            for r in rows:
                results.append(
                    {
                        "entity_type": "knowledge",
                        "id": r["id"],
                        "title": r["title"],
                        "snippet": _make_highlight_snippet(
                            f"{r['title']} {r['fts_content']}", q
                        ),
                        "project_id": r["project_id"],
                        "tags": [t for t in (r["fts_tags"] or "").split(" ") if t],
                        "date": r["updated_at"][:10],
                        "updated_at": r["updated_at"],
                    }
                )

        if "report" in wanted and not tags:
            where = ["(fts.title LIKE ? OR fts.content LIKE ?)"]
            params = [like_q, like_q]
            if project_id:
                where.append("rm.project_id = ?")
                params.append(project_id)
            if start_date:
                where.append("rm.report_date >= ?")
                params.append(start_date)
            if end_date:
                where.append("rm.report_date <= ?")
                params.append(end_date)

            rows = conn.execute(
                f"""
                SELECT rm.id, rm.type, rm.report_date, rm.project_id, rm.updated_at,
                       fts.title AS fts_title, fts.content AS fts_content
                FROM report_metadata rm
                JOIN reports_fts fts ON fts.id = rm.id
                WHERE {' AND '.join(where)}
                ORDER BY rm.report_date DESC
                LIMIT 100
                """,
                params,
            ).fetchall()
            for r in rows:
                results.append(
                    {
                        "entity_type": "report",
                        "id": r["id"],
                        "title": f"{r['type'].upper()} · {r['report_date']}",
                        "snippet": _make_highlight_snippet(
                            f"{r['fts_title']} {r['fts_content']}", q
                        ),
                        "project_id": r["project_id"],
                        "tags": [r["type"]],
                        "date": r["report_date"],
                        "updated_at": r["updated_at"],
                    }
                )

        results.sort(key=lambda x: x["updated_at"], reverse=True)
        return results
