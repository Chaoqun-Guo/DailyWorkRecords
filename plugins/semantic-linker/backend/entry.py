"""Semantic Linker plugin backend: pure-stdlib TF-IDF + tag overlap recommender & wikilink writer."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Literal

from fastapi import Query
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.repositories.markdown_repo import MarkdownRepo
from app.schemas.common import ok_response
from app.schemas.knowledge import KnowledgeUpdate
from app.schemas.record import RecordUpdate

_URL_RE = re.compile(r"https?://[^\s\)\]>\"']+")
_WIKILINK_PUNCT_RE = re.compile(r"\[\[|\]\]")
_ALNUM_RE = re.compile(r"[a-z0-9]{2,}")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

_STOPWORDS = frozenset(
    {
        # English functional words
        "the", "and", "for", "with", "this", "that", "from", "are", "was", "were",
        "have", "has", "had", "not", "but", "can", "will", "into", "onto", "than",
        "then", "also", "just", "only", "very", "more", "some", "such", "what",
        "when", "where", "which", "who", "how", "all", "any", "each", "been",
        "being", "does", "did", "doing", "about", "above", "after", "before",
        "between", "could", "should", "would", "there", "their", "these", "those",
        "they", "them", "your", "yours", "ours", "its", "use", "used", "using",
        "http", "https", "www", "com", "org", "net", "md",
        # Chinese functional bigrams
        "我们", "你们", "他们", "可以", "进行", "通过", "因为", "所以", "如果",
        "但是", "虽然", "而且", "以及", "或者", "这个", "那个", "这些", "那些",
        "已经", "正在", "没有", "不是", "就是", "也是", "都是", "一个", "一种",
        "一些", "自己", "时候", "方面", "目前", "其中", "主要", "关于", "需要",
        "相关", "关联",
    }
)


class ApplyLinkRequest(BaseModel):
    source_type: Literal["record", "knowledge"]
    source_id: str = Field(..., min_length=1)
    target_title: str = Field(..., min_length=1)


class ApplyLinksBatchRequest(BaseModel):
    items: list[ApplyLinkRequest] = Field(..., min_length=1)


def _tokenize(text: str) -> list[str]:
    """Extract CJK 2-char bigrams and alphanumeric tokens >= 2 chars, excluding stopwords."""
    cleaned = _URL_RE.sub(" ", text or "")
    cleaned = _WIKILINK_PUNCT_RE.sub(" ", cleaned)

    tokens: list[str] = []
    for tok in _ALNUM_RE.findall(cleaned.lower()):
        if not tok.isdigit() and tok not in _STOPWORDS:
            tokens.append(tok)

    for run in _CJK_RUN_RE.findall(cleaned):
        for i in range(len(run) - 1):
            bigram = run[i : i + 2]
            if bigram not in _STOPWORDS:
                tokens.append(bigram)

    return tokens


def _compute_tfidf_vectors(docs_tokens: list[list[str]]) -> list[dict[str, float]]:
    """Compute L2-normalized TF-IDF vectors with smoothed IDF for small & large corpora."""
    n_docs = len(docs_tokens)
    if n_docs == 0:
        return []

    df: Counter[str] = Counter()
    doc_counts: list[Counter[str]] = []
    for tokens in docs_tokens:
        counts = Counter(tokens)
        doc_counts.append(counts)
        for term in counts:
            df[term] += 1

    idf = {term: math.log((n_docs + 1) / (freq + 1)) + 1.0 for term, freq in df.items()}

    vectors: list[dict[str, float]] = []
    for counts in doc_counts:
        if not counts:
            vectors.append({})
            continue
        vec: dict[str, float] = {}
        norm_sq = 0.0
        for term, cnt in counts.items():
            weight = (1.0 + math.log(cnt)) * idf[term]
            vec[term] = weight
            norm_sq += weight * weight
        norm = math.sqrt(norm_sq)
        if norm > 0.0:
            for term in vec:
                vec[term] /= norm
        vectors.append(vec)
    return vectors


def _cosine_and_shared_terms(
    vec_a: dict[str, float], vec_b: dict[str, float], top_n: int = 6
) -> tuple[float, list[str]]:
    """Return cosine similarity and top contributing shared terms between two unit vectors."""
    if not vec_a or not vec_b:
        return 0.0, []
    if len(vec_a) > len(vec_b):
        vec_a, vec_b = vec_b, vec_a

    dot = 0.0
    contribs: list[tuple[float, str]] = []
    for term, w_a in vec_a.items():
        w_b = vec_b.get(term)
        if w_b is not None:
            c = w_a * w_b
            dot += c
            contribs.append((c, term))

    contribs.sort(key=lambda x: x[0], reverse=True)
    return dot, [term for _, term in contribs[:top_n]]


def _tag_jaccard(tags_a: list[str], tags_b: list[str]) -> tuple[float, list[str]]:
    """Compute case-insensitive Jaccard similarity and shared tag display names."""
    if not tags_a and not tags_b:
        return 0.0, []
    map_a = {t.strip().lower(): t.strip() for t in tags_a if t.strip()}
    map_b = {t.strip().lower(): t.strip() for t in tags_b if t.strip()}
    if not map_a and not map_b:
        return 0.0, []
    union = set(map_a) | set(map_b)
    inter = set(map_a) & set(map_b)
    if not union:
        return 0.0, []
    shared = sorted(map_a[k] for k in inter)
    return len(inter) / len(union), shared


def _safe_read_markdown_body(md: MarkdownRepo, file_path: str) -> str:
    """Safely read Markdown body via MarkdownRepo if the file exists."""
    if not file_path:
        return ""
    try:
        _, body = md.read_entity(file_path)
        return body or ""
    except AppError:
        return ""
    except Exception:
        return ""


def _load_corpus(ctx: PluginContext) -> tuple[list[dict[str, Any]], set[tuple[str, str]]]:
    """Load active records, knowledge articles, problems, tags, and bidirectional wikilink pairs."""
    md = MarkdownRepo(ctx.settings.root_path)
    docs: list[dict[str, Any]] = []
    title_to_keys: dict[str, list[str]] = {}
    linked_pairs: set[tuple[str, str]] = set()

    with ctx.db.read_conn() as conn:
        rec_tags_map: dict[str, list[str]] = {}
        for row in conn.execute(
            """
            SELECT rt.record_id, t.name
            FROM record_tags rt
            JOIN tags t ON t.id = rt.tag_id
            """
        ).fetchall():
            rec_tags_map.setdefault(row["record_id"], []).append(row["name"])

        know_tags_map: dict[str, list[str]] = {}
        for row in conn.execute(
            """
            SELECT kt.article_id, t.name
            FROM knowledge_tags kt
            JOIN tags t ON t.id = kt.tag_id
            """
        ).fetchall():
            know_tags_map.setdefault(row["article_id"], []).append(row["name"])

        for row in conn.execute(
            """
            SELECT id, type, title, record_date, file_path, updated_at
            FROM records
            WHERE is_deleted = 0
            ORDER BY updated_at DESC
            """
        ).fetchall():
            raw_title = (row["title"] or "").strip()
            display_title = raw_title or f"工作记录 ({row['record_date']})"
            body = _safe_read_markdown_body(md, row["file_path"])
            key = f"record:{row['id']}"
            if raw_title:
                title_to_keys.setdefault(raw_title, []).append(key)
            docs.append(
                {
                    "key": key,
                    "entity_type": "record",
                    "entity_id": row["id"],
                    "raw_title": raw_title,
                    "display_title": display_title,
                    "href": f"#/notes/{row['id']}",
                    "text": f"{raw_title}\n{body}",
                    "tags": rec_tags_map.get(row["id"], []),
                    "updated_at": row["updated_at"] or "",
                }
            )

        for row in conn.execute(
            """
            SELECT id, type, title, file_path, updated_at
            FROM knowledge_articles
            WHERE is_deleted = 0
            ORDER BY updated_at DESC
            """
        ).fetchall():
            raw_title = (row["title"] or "").strip()
            body = _safe_read_markdown_body(md, row["file_path"])
            key = f"knowledge:{row['id']}"
            if raw_title:
                title_to_keys.setdefault(raw_title, []).append(key)
            docs.append(
                {
                    "key": key,
                    "entity_type": "knowledge",
                    "entity_id": row["id"],
                    "raw_title": raw_title,
                    "display_title": raw_title or "(无标题知识文档)",
                    "href": f"#/knowledge/{row['id']}",
                    "text": f"{raw_title}\n{body}",
                    "tags": know_tags_map.get(row["id"], []),
                    "updated_at": row["updated_at"] or "",
                }
            )

        for row in conn.execute(
            """
            SELECT id, title, phenomenon, root_cause, solution, updated_at
            FROM problems
            WHERE is_deleted = 0
            ORDER BY updated_at DESC
            """
        ).fetchall():
            raw_title = (row["title"] or "").strip()
            text = "\n".join(
                part
                for part in (raw_title, row["phenomenon"], row["root_cause"], row["solution"])
                if part
            )
            key = f"problem:{row['id']}"
            if raw_title:
                title_to_keys.setdefault(raw_title, []).append(key)
            docs.append(
                {
                    "key": key,
                    "entity_type": "problem",
                    "entity_id": row["id"],
                    "raw_title": raw_title,
                    "display_title": raw_title or "(无标题问题)",
                    "href": f"#/problems/{row['id']}",
                    "text": text,
                    "tags": [],
                    "updated_at": row["updated_at"] or "",
                }
            )

        for wl in conn.execute(
            "SELECT source_type, source_id, target_title, target_type, target_id FROM wikilinks"
        ).fetchall():
            src_key = f"{wl['source_type']}:{wl['source_id']}"
            if wl["target_type"] and wl["target_id"]:
                tgt_key = f"{wl['target_type']}:{wl['target_id']}"
                linked_pairs.add((src_key, tgt_key))
                linked_pairs.add((tgt_key, src_key))
            t_title = (wl["target_title"] or "").strip()
            for tgt_key in title_to_keys.get(t_title, ()):
                linked_pairs.add((src_key, tgt_key))
                linked_pairs.add((tgt_key, src_key))

    return docs, linked_pairs


def _orientation_priority(src: dict[str, Any], tgt: dict[str, Any]) -> tuple[int, int, str]:
    """Rank (source, target) orientation so actionable record/knowledge -> titled target wins."""
    can_apply = 1 if (src["entity_type"] in ("record", "knowledge") and bool(tgt["raw_title"])) else 0
    type_rank = {"record": 2, "knowledge": 1, "problem": 0}.get(src["entity_type"], 0)
    return (can_apply, type_rank, src["updated_at"])


def _orient_pair(doc_a: dict[str, Any], doc_b: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    if _orientation_priority(doc_a, doc_b) >= _orientation_priority(doc_b, doc_a):
        return doc_a, doc_b
    return doc_b, doc_a


def register(ctx: PluginContext) -> None:
    """Register Semantic Linker endpoints on the plugin router."""
    router = ctx.create_router()

    @router.get("/suggestions")
    def get_suggestions(
        min_score: int | None = Query(default=None, ge=1, le=100),
        limit: int | None = Query(default=None, ge=0),
        q: str = Query(default=""),
    ) -> dict[str, Any]:
        eff_min_score = int(ctx.config.get("min_score", 18)) if min_score is None else int(min_score)
        raw_limit = ctx.config.get("max_results", 30)
        try:
            cfg_limit = max(0, int(30 if raw_limit in (None, "") else raw_limit))
        except (TypeError, ValueError):
            cfg_limit = 30
        eff_limit = cfg_limit if limit is None else max(0, int(limit))

        docs, linked_pairs = _load_corpus(ctx)
        total_docs = len(docs)
        if total_docs < 2:
            return ok_response(
                {
                    "total_docs": total_docs,
                    "candidate_count": 0,
                    "min_score": eff_min_score,
                    "limit": eff_limit,
                    "items": [],
                }
            )

        docs_tokens = [_tokenize(d["text"]) for d in docs]
        vectors = _compute_tfidf_vectors(docs_tokens)

        candidates: list[dict[str, Any]] = []
        for i in range(total_docs):
            doc_i = docs[i]
            vec_i = vectors[i]
            tags_i = doc_i["tags"]
            for j in range(i + 1, total_docs):
                doc_j = docs[j]
                if (doc_i["key"], doc_j["key"]) in linked_pairs:
                    continue

                cosine, shared_terms = _cosine_and_shared_terms(vec_i, vectors[j])
                tag_jaccard, shared_tags = _tag_jaccard(tags_i, doc_j["tags"])
                hybrid = 0.72 * cosine + 0.28 * tag_jaccard
                score_pct = int(round(min(1.0, max(0.0, hybrid)) * 100))

                if score_pct < eff_min_score:
                    continue

                src, tgt = _orient_pair(doc_i, doc_j)
                can_apply = src["entity_type"] in ("record", "knowledge") and bool(tgt["raw_title"])
                candidates.append(
                    {
                        "source_type": src["entity_type"],
                        "source_id": src["entity_id"],
                        "source_title": src["display_title"],
                        "source_href": src["href"],
                        "target_type": tgt["entity_type"],
                        "target_id": tgt["entity_id"],
                        "target_title": tgt["raw_title"],
                        "target_display_title": tgt["display_title"],
                        "target_href": tgt["href"],
                        "score_pct": score_pct,
                        "shared_terms": shared_terms,
                        "shared_tags": shared_tags,
                        "can_apply": can_apply,
                    }
                )

        candidates.sort(
            key=lambda it: (it["score_pct"], len(it["shared_tags"]), len(it["shared_terms"])),
            reverse=True,
        )
        kw = q.strip().lower()
        if kw:
            candidates = [
                it
                for it in candidates
                if kw in str(it.get("source_title") or "").lower()
                or kw in str(it.get("target_display_title") or it.get("target_title") or "").lower()
                or any(kw in str(t).lower() for t in (it.get("shared_terms") or []))
                or any(kw in str(t).lower() for t in (it.get("shared_tags") or []))
            ]
        return ok_response(
            {
                "total_docs": total_docs,
                "candidate_count": len(candidates),
                "min_score": eff_min_score,
                "limit": eff_limit,
                "items": candidates[:eff_limit] if eff_limit > 0 else candidates,
            }
        )

    @router.post("/apply-link")
    def apply_link(body: ApplyLinkRequest) -> dict[str, Any]:
        target_title = body.target_title.strip()
        if not target_title:
            raise AppError("E-3001", "目标标题不能为空", status_code=400)

        if body.source_type == "record":
            entity = ctx.records.get_record(body.source_id)
        else:
            entity = ctx.knowledge.get_article(body.source_id)

        content = entity.get("content") or ""
        link_pattern = re.compile(r"\[\[" + re.escape(target_title) + r"(?:\|[^\]]+)?\]\]")
        if f"[[{target_title}]]" in content or link_pattern.search(content):
            return ok_response(
                {
                    "source_type": body.source_type,
                    "source_id": body.source_id,
                    "target_title": target_title,
                    "already_linked": True,
                },
                message="该文档已包含此双向链接",
            )

        if content.strip():
            new_content = content.rstrip() + f"\n\n相关关联：[[{target_title}]]"
        else:
            new_content = f"相关关联：[[{target_title}]]"

        if body.source_type == "record":
            ctx.records.update_record(body.source_id, RecordUpdate(content=new_content))
        else:
            ctx.knowledge.update_article(body.source_id, KnowledgeUpdate(content=new_content))

        return ok_response(
            {
                "source_type": body.source_type,
                "source_id": body.source_id,
                "target_title": target_title,
                "already_linked": False,
            },
            message="已写入双向链接",
        )

    @router.post("/apply-links-batch")
    def apply_links_batch(body: ApplyLinksBatchRequest) -> dict[str, Any]:
        applied = 0
        already = 0
        errors: list[str] = []
        for item in body.items:
            t_title = item.target_title.strip()
            if not t_title:
                continue
            try:
                if item.source_type == "record":
                    entity = ctx.records.get_record(item.source_id)
                else:
                    entity = ctx.knowledge.get_article(item.source_id)
                content = entity.get("content") or ""
                link_pattern = re.compile(r"\[\[" + re.escape(t_title) + r"(?:\|[^\]]+)?\]\]")
                if f"[[{t_title}]]" in content or link_pattern.search(content):
                    already += 1
                    continue
                new_content = (content.rstrip() + f"\n\n相关关联：[[{t_title}]]") if content.strip() else f"相关关联：[[{t_title}]]"
                if item.source_type == "record":
                    ctx.records.update_record(item.source_id, RecordUpdate(content=new_content))
                else:
                    ctx.knowledge.update_article(item.source_id, KnowledgeUpdate(content=new_content))
                applied += 1
            except Exception as exc:
                errors.append(f"{item.source_id}: {exc}")
        return ok_response(
            {
                "applied_count": applied,
                "already_linked_count": already,
                "error_count": len(errors),
                "errors": errors,
            },
            message=f"已批量写入 {applied} 条双向链接",
        )

    ctx.include_router(router)
