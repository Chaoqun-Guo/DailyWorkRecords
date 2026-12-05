"""Vault Janitor plugin: knowledge vault health diagnostics and one-click fixes."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from fastapi import Query
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.knowledge import KnowledgeUpdate
from app.utils.time_utils import now_dt, parse_date

NORM_RE = re.compile(r"[-_\s]+")


class MarkReadRequest(BaseModel):
    article_ids: list[str] = Field(default_factory=list)


class MergeTagsRequest(BaseModel):
    source_tag_id: int
    target_tag_id: int


def _entity_href(entity_type: str, entity_id: str) -> str:
    if entity_type == "record":
        return f"#/notes/{entity_id}"
    if entity_type == "knowledge":
        return f"#/knowledge/{entity_id}"
    if entity_type == "problem":
        return f"#/problems/{entity_id}"
    if entity_type == "project":
        return f"#/projects/{entity_id}"
    return "#/"


def _normalize_tag_key(name: str) -> str:
    return NORM_RE.sub("", (name or "").strip().lower())


def _match_similar_tags(key_a: str, key_b: str) -> str | None:
    if not key_a or not key_b:
        return None
    if key_a == key_b:
        return "大小写或分隔符差异"
    shorter, longer = (key_a, key_b) if len(key_a) <= len(key_b) else (key_b, key_a)
    if len(shorter) >= 2 and (shorter + "s" == longer or shorter + "es" == longer):
        return "单复数/词尾相近"
    return None


def _run_vault_scan(ctx: PluginContext, stale_days: int) -> dict[str, Any]:
    today = now_dt(ctx.settings.tz).date()
    cutoff_date = (today - timedelta(days=stale_days)).isoformat()

    dangling_links: list[dict[str, Any]] = []
    orphan_articles: list[dict[str, Any]] = []
    stale_unread: list[dict[str, Any]] = []
    similar_tags: list[dict[str, Any]] = []

    with ctx.db.read_conn() as conn:
        # 1. Dangling wikilinks (active sources only)
        raw_dangling = conn.execute(
            """
            SELECT w.id, w.source_type, w.source_id, w.target_title, w.created_at,
                   r.title AS rec_title, r.record_date AS rec_date, r.is_deleted AS rec_del,
                   ka.title AS ka_title, ka.is_deleted AS ka_del,
                   pb.title AS pb_title, pb.is_deleted AS pb_del,
                   pj.name AS pj_name, pj.is_deleted AS pj_del
            FROM wikilinks w
            LEFT JOIN records r ON w.source_type = 'record' AND w.source_id = r.id
            LEFT JOIN knowledge_articles ka ON w.source_type = 'knowledge' AND w.source_id = ka.id
            LEFT JOIN problems pb ON w.source_type = 'problem' AND w.source_id = pb.id
            LEFT JOIN projects pj ON w.source_type = 'project' AND w.source_id = pj.id
            WHERE w.target_id IS NULL
            ORDER BY w.created_at DESC
            """
        ).fetchall()

        for row in raw_dangling:
            stype = row["source_type"]
            if stype == "record":
                if row["rec_del"] is None or row["rec_del"] != 0:
                    continue
                stitle = (row["rec_title"] or "").strip() or f"工作记录 ({row['rec_date'] or ''})"
            elif stype == "knowledge":
                if row["ka_del"] is None or row["ka_del"] != 0:
                    continue
                stitle = row["ka_title"] or "未命名知识文档"
            elif stype == "problem":
                if row["pb_del"] is None or row["pb_del"] != 0:
                    continue
                stitle = row["pb_title"] or "未命名问题"
            elif stype == "project":
                if row["pj_del"] is None or row["pj_del"] != 0:
                    continue
                stitle = row["pj_name"] or "未命名项目"
            else:
                continue

            dangling_links.append(
                {
                    "id": row["id"],
                    "source_type": stype,
                    "source_id": row["source_id"],
                    "source_title": stitle,
                    "target_title": row["target_title"],
                    "created_at": row["created_at"],
                    "href": _entity_href(stype, row["source_id"]),
                }
            )

        # 2. Orphan knowledge articles: 0 outgoing wikilinks, 0 incoming resolved wikilinks, and project_id IS NULL
        orphan_rows = conn.execute(
            """
            SELECT ka.id, ka.type, ka.title, ka.reading_status, ka.created_at, ka.updated_at
            FROM knowledge_articles ka
            WHERE ka.is_deleted = 0
              AND (ka.project_id IS NULL OR ka.project_id = '')
              AND NOT EXISTS (
                  SELECT 1 FROM wikilinks w
                  WHERE w.source_type = 'knowledge' AND w.source_id = ka.id
              )
              AND NOT EXISTS (
                  SELECT 1 FROM wikilinks w
                  WHERE w.target_type = 'knowledge' AND w.target_id = ka.id
              )
            ORDER BY ka.updated_at DESC
            """
        ).fetchall()

        for r in orphan_rows:
            orphan_articles.append(
                {
                    "id": r["id"],
                    "type": r["type"],
                    "title": r["title"],
                    "reading_status": r["reading_status"],
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                    "href": _entity_href("knowledge", r["id"]),
                }
            )

        # 3. Stale unread clipped articles
        stale_rows = conn.execute(
            """
            SELECT id, title, source_url, reading_status, created_at, updated_at
            FROM knowledge_articles
            WHERE is_deleted = 0
              AND type = 'article'
              AND reading_status = 'unread'
              AND substr(created_at, 1, 10) <= ?
            ORDER BY created_at ASC
            """,
            (cutoff_date,),
        ).fetchall()

        for r in stale_rows:
            cdate = (r["created_at"] or "")[:10]
            try:
                days_old = max(0, (today - parse_date(cdate)).days)
            except ValueError:
                days_old = stale_days
            stale_unread.append(
                {
                    "id": r["id"],
                    "title": r["title"],
                    "source_url": r["source_url"] or "",
                    "reading_status": r["reading_status"],
                    "created_at": r["created_at"],
                    "days_old": days_old,
                    "href": _entity_href("knowledge", r["id"]),
                }
            )

        # 4. Similar tags across active records & knowledge articles
        tag_rows = conn.execute(
            """
            SELECT t.id, t.name, t.color,
                   (SELECT COUNT(*) FROM record_tags rt
                    JOIN records r ON r.id = rt.record_id
                    WHERE rt.tag_id = t.id AND r.is_deleted = 0) AS record_count,
                   (SELECT COUNT(*) FROM knowledge_tags kt
                    JOIN knowledge_articles ka ON ka.id = kt.article_id
                    WHERE kt.tag_id = t.id AND ka.is_deleted = 0) AS article_count
            FROM tags t
            ORDER BY t.id ASC
            """
        ).fetchall()

        tags_list = [
            {
                "id": int(t["id"]),
                "name": t["name"],
                "color": t["color"] or "#607D8B",
                "record_count": int(t["record_count"]),
                "article_count": int(t["article_count"]),
                "total_count": int(t["record_count"]) + int(t["article_count"]),
                "norm_key": _normalize_tag_key(t["name"]),
            }
            for t in tag_rows
        ]

        for i in range(len(tags_list)):
            for j in range(i + 1, len(tags_list)):
                a = tags_list[i]
                b = tags_list[j]
                reason = _match_similar_tags(a["norm_key"], b["norm_key"])
                if not reason:
                    continue
                # Recommend keeping the tag with higher active usage (tie-break by lower ID)
                if (b["total_count"], -b["id"]) > (a["total_count"], -a["id"]):
                    src_tag, tgt_tag = a, b
                else:
                    src_tag, tgt_tag = b, a
                similar_tags.append(
                    {
                        "source_tag": {
                            "id": src_tag["id"],
                            "name": src_tag["name"],
                            "color": src_tag["color"],
                            "record_count": src_tag["record_count"],
                            "article_count": src_tag["article_count"],
                            "total_count": src_tag["total_count"],
                        },
                        "target_tag": {
                            "id": tgt_tag["id"],
                            "name": tgt_tag["name"],
                            "color": tgt_tag["color"],
                            "record_count": tgt_tag["record_count"],
                            "article_count": tgt_tag["article_count"],
                            "total_count": tgt_tag["total_count"],
                        },
                        "reason": reason,
                    }
                )

    penalty = (
        min(30, len(dangling_links) * 5)
        + min(25, len(orphan_articles) * 4)
        + min(25, len(stale_unread) * 3)
        + min(20, len(similar_tags) * 5)
    )
    health_score = max(0, min(100, 100 - penalty))

    return {
        "health_score": health_score,
        "stale_days": stale_days,
        "cutoff_date": cutoff_date,
        "summary": {
            "dangling_count": len(dangling_links),
            "orphan_count": len(orphan_articles),
            "stale_count": len(stale_unread),
            "similar_tag_count": len(similar_tags),
            "total_issues": (
                len(dangling_links) + len(orphan_articles) + len(stale_unread) + len(similar_tags)
            ),
        },
        "dangling_links": dangling_links,
        "orphan_articles": orphan_articles,
        "stale_unread": stale_unread,
        "similar_tags": similar_tags,
    }


def register(ctx: PluginContext) -> None:
    """Mount vault-janitor endpoints under /api/v1/plugins/vault-janitor."""
    router = ctx.create_router()

    @router.get("/scan")
    def scan_vault(stale_days: int | None = Query(default=None, ge=0, le=365)) -> dict[str, Any]:
        configured_days = int(ctx.config.get("stale_unread_days", 30) or 30)
        effective_days = stale_days if stale_days is not None else max(0, min(365, configured_days))
        data = _run_vault_scan(ctx, effective_days)
        return {"code": 0, "message": "ok", "data": data}

    @router.post("/fix/mark-read")
    def fix_mark_read(body: MarkReadRequest) -> dict[str, Any]:
        ids = [aid.strip() for aid in body.article_ids if aid and aid.strip()]
        if not ids:
            raise AppError("E-3001", "请至少选择一篇待标记已读的知识文档", status_code=400)

        updated: list[str] = []
        for aid in ids:
            ctx.knowledge.update_article(aid, KnowledgeUpdate(reading_status="read"))
            updated.append(aid)

        return {
            "code": 0,
            "message": f"已将 {len(updated)} 篇文档标记为已读",
            "data": {"updated_ids": updated, "count": len(updated)},
        }

    @router.post("/fix/merge-tags")
    def fix_merge_tags(body: MergeTagsRequest) -> dict[str, Any]:
        src_id = int(body.source_tag_id)
        tgt_id = int(body.target_tag_id)
        if src_id == tgt_id:
            raise AppError("E-3001", "源标签与目标标签不能相同", status_code=400)

        with ctx.db.transaction() as conn:
            src_row = conn.execute("SELECT id, name FROM tags WHERE id = ?", (src_id,)).fetchone()
            if not src_row:
                raise AppError("E-2001", f"源标签不存在: {src_id}", status_code=404)
            tgt_row = conn.execute("SELECT id, name FROM tags WHERE id = ?", (tgt_id,)).fetchone()
            if not tgt_row:
                raise AppError("E-2001", f"目标标签不存在: {tgt_id}", status_code=404)

            conn.execute(
                """
                INSERT OR IGNORE INTO record_tags (record_id, tag_id)
                SELECT record_id, ? FROM record_tags WHERE tag_id = ?
                """,
                (tgt_id, src_id),
            )
            conn.execute("DELETE FROM record_tags WHERE tag_id = ?", (src_id,))

            conn.execute(
                """
                INSERT OR IGNORE INTO knowledge_tags (article_id, tag_id)
                SELECT article_id, ? FROM knowledge_tags WHERE tag_id = ?
                """,
                (tgt_id, src_id),
            )
            conn.execute("DELETE FROM knowledge_tags WHERE tag_id = ?", (src_id,))
            conn.execute("DELETE FROM tags WHERE id = ?", (src_id,))

            src_name = src_row["name"]
            tgt_name = tgt_row["name"]

        return {
            "code": 0,
            "message": f"已将标签「{src_name}」合并至「{tgt_name}」",
            "data": {
                "source_tag_id": src_id,
                "target_tag_id": tgt_id,
                "source_name": src_name,
                "target_name": tgt_name,
            },
        }

    ctx.include_router(router)
