"""Pure-Python lightweight semantic vector search & RRF hybrid ranking service (zero heavy ML deps)."""

from __future__ import annotations

import html
import math
import re
from collections import Counter
from typing import Any

from app.database import Database
from app.repositories.report_repo import visible_report

_ASCII_TOK_RE = re.compile(r"[a-z0-9_]{2,}")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


def tokenize_semantic(text: str) -> list[str]:
    """Extract ASCII tokens + overlapping CJK 2-gram/3-gram semantic subwords."""
    cleaned = (text or "").lower()
    tokens: list[str] = _ASCII_TOK_RE.findall(cleaned)
    for run in _CJK_RUN_RE.findall(cleaned):
        n = len(run)
        if n == 1:
            tokens.append(run)
        elif n == 2:
            tokens.append(run)
        else:
            for i in range(n - 1):
                tokens.append(run[i : i + 2])
            for i in range(n - 2):
                tokens.append(run[i : i + 3])
    return tokens


def _make_snippet(title: str, body: str, query_tokens: set[str], max_len: int = 160) -> str:
    clean = " ".join(f"{title} {body}".split())
    if not clean:
        return ""
    snippet = clean[:max_len] + ("..." if len(clean) > max_len else "")
    escaped = html.escape(snippet)
    # Highlight matching 2+ char query tokens conservatively
    for tok in sorted(query_tokens, key=len, reverse=True)[:5]:
        if len(tok) < 2:
            continue
        etok = html.escape(tok)
        if etok.lower() in escaped.lower():
            pat = re.compile(re.escape(etok), re.IGNORECASE)
            escaped = pat.sub(lambda m: f"<mark>{m.group(0)}</mark>", escaped, count=2)
    return escaped


class VectorSearchService:
    """Computes TF-IDF sparse semantic vectors across active SQLite/FTS5 corpus."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def _collect_candidates(
        self,
        *,
        types: set[str] | None = None,
        project_id: str | None = None,
        tags: list[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[dict[str, Any]]:
        wanted = types or {"record", "task", "problem", "knowledge", "report"}
        docs: list[dict[str, Any]] = []

        with self.db.read_conn() as conn:
            if "record" in wanted:
                where = ["r.is_deleted = 0"]
                params: list[Any] = []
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
                    ORDER BY r.updated_at DESC, r.id DESC LIMIT 400
                    """,
                    params,
                ).fetchall()
                for r in rows:
                    docs.append(
                        {
                            "entity_type": "record",
                            "id": r["id"],
                            "title": r["title"] or f"工作记录 ({r['date']})",
                            "body": f"{r['fts_tags'] or ''} {r['fts_content'] or ''}",
                            "project_id": r["project_id"],
                            "tags": [t for t in (r["fts_tags"] or "").split(" ") if t],
                            "date": r["date"],
                            "updated_at": r["updated_at"],
                        }
                    )

            if "knowledge" in wanted:
                where = ["k.is_deleted = 0"]
                params = []
                if project_id:
                    from app.repositories.knowledge_repo import project_scope
                    where.append(project_scope("k"))
                    params.extend([project_id, project_id])
                if start_date:
                    where.append("substr(k.created_at, 1, 10) >= ?")
                    params.append(start_date)
                if end_date:
                    where.append("substr(k.created_at, 1, 10) <= ?")
                    params.append(end_date)
                if tags:
                    for t in tags:
                        where.append(
                            "EXISTS (SELECT 1 FROM knowledge_tags kt JOIN tags tg ON tg.id = kt.tag_id "
                            "WHERE kt.article_id = k.id AND tg.name = ?)"
                        )
                        params.append(t)
                rows = conn.execute(
                    f"""
                    SELECT k.id, k.title, k.project_id, k.updated_at,
                           fts.content AS fts_content, fts.tags AS fts_tags
                    FROM knowledge_articles k
                    JOIN knowledge_fts fts ON fts.id = k.id
                    WHERE {' AND '.join(where)}
                    ORDER BY k.updated_at DESC, k.id DESC LIMIT 400
                    """,
                    params,
                ).fetchall()
                for r in rows:
                    docs.append(
                        {
                            "entity_type": "knowledge",
                            "id": r["id"],
                            "title": r["title"],
                            "body": f"{r['fts_tags'] or ''} {r['fts_content'] or ''}",
                            "project_id": r["project_id"],
                            "tags": [t for t in (r["fts_tags"] or "").split(" ") if t],
                            "date": r["updated_at"][:10],
                            "updated_at": r["updated_at"],
                        }
                    )

            if "task" in wanted and not tags:
                where = ["t.is_deleted = 0"]
                params = []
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
                    ORDER BY t.updated_at DESC, t.id DESC LIMIT 300
                    """,
                    params,
                ).fetchall()
                for r in rows:
                    docs.append(
                        {
                            "entity_type": "task",
                            "id": r["id"],
                            "title": r["title"],
                            "body": f"{r['fts_desc'] or ''} {r['fts_content'] or ''}",
                            "project_id": r["project_id"],
                            "tags": [r["priority"], r["status"]],
                            "date": r["due_date"] or str(r["updated_at"] or "")[:10],
                            "updated_at": r["updated_at"],
                        }
                    )

            if "problem" in wanted and not tags:
                where = ["pr.is_deleted = 0"]
                params = []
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
                    ORDER BY pr.updated_at DESC, pr.id DESC LIMIT 300
                    """,
                    params,
                ).fetchall()
                for r in rows:
                    docs.append(
                        {
                            "entity_type": "problem",
                            "id": r["id"],
                            "title": r["title"],
                            "body": f"{r['phenomenon'] or ''} {r['root_cause'] or ''} {r['solution'] or ''}",
                            "project_id": r["project_id"],
                            "tags": [r["status"]],
                            "date": str(r["updated_at"] or "")[:10],
                            "updated_at": r["updated_at"],
                        }
                    )

            if "report" in wanted and not tags:
                where = [visible_report("rm")]
                params = []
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
                    ORDER BY rm.report_date DESC, rm.id DESC LIMIT 200
                    """,
                    params,
                ).fetchall()
                for r in rows:
                    docs.append(
                        {
                            "entity_type": "report",
                            "id": r["id"],
                            "title": f"{r['type'].upper()} · {r['report_date']}",
                            "body": f"{r['fts_title'] or ''} {r['fts_content'] or ''}",
                            "project_id": r["project_id"],
                            "tags": [r["type"]],
                            "date": r["report_date"],
                            "updated_at": r["updated_at"],
                        }
                    )

        return docs

    def search_semantic(
        self,
        q: str,
        *,
        types: set[str] | None = None,
        project_id: str | None = None,
        tags: list[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        min_similarity: float = 0.08,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        q_tokens = tokenize_semantic(q)
        if not q_tokens:
            return []
        docs = self._collect_candidates(
            types=types,
            project_id=project_id,
            tags=tags,
            start_date=start_date,
            end_date=end_date,
        )
        if not docs:
            return []

        doc_tfs: list[Counter[str]] = []
        df: Counter[str] = Counter()
        for d in docs:
            toks = tokenize_semantic(f"{d['title']} {d['title']} {d['body']}")
            tf = Counter(toks)
            doc_tfs.append(tf)
            for k in tf.keys():
                df[k] += 1

        n_docs = len(docs)
        q_tf = Counter(q_tokens)
        q_vec: dict[str, float] = {}
        for tok, cnt in q_tf.items():
            idf = math.log((n_docs + 1.0) / (df.get(tok, 0) + 1.0)) + 1.0
            q_vec[tok] = (1.0 + math.log(cnt)) * idf
        q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0

        q_tok_set = set(q_tokens)
        def similarity(tf: Counter[str]) -> float:
            dot = d_norm_sq = 0.0
            for tok, cnt in tf.items():
                idf = math.log((n_docs + 1.0) / (df.get(tok, 1) + 1.0)) + 1.0
                weight = (1.0 + math.log(cnt)) * idf
                d_norm_sq += weight * weight
                dot += weight * q_vec.get(tok, 0.0)
            return dot / (q_norm * (math.sqrt(d_norm_sq) or 1.0))

        scored: list[dict[str, Any]] = []
        for d, tf in zip(docs, doc_tfs):
            if q_tok_set.isdisjoint(tf):
                continue
            sim = similarity(tf)
            # A long report can dilute an entire matching paragraph below the
            # threshold. Score matching paragraphs using the same corpus IDF.
            if sim < min_similarity and q_tok_set.issubset(tf):
                for paragraph in d["body"].split("\n\n"):
                    passage = Counter(tokenize_semantic(paragraph))
                    if q_tok_set.issubset(passage):
                        sim = max(sim, similarity(passage))
            if sim < min_similarity:
                continue
            scored.append(
                {
                    "entity_type": d["entity_type"],
                    "id": d["id"],
                    "title": d["title"],
                    "snippet": _make_snippet(d["title"], d["body"], q_tok_set),
                    "project_id": d["project_id"],
                    "tags": d["tags"],
                    "date": d["date"],
                    "updated_at": d["updated_at"],
                    "score": round(sim, 4),
                    "match_mode": "semantic",
                }
            )

        scored.sort(key=lambda x: (x["score"], x["updated_at"]), reverse=True)
        return scored[:limit]
