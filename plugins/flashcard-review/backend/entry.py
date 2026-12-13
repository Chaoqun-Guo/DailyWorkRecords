"""Flashcard Review plugin backend: SM-2 spaced repetition scheduler & AI/local quiz generator."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.plugins.sdk import parse_json_object
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso, parse_date, today_str

VALID_QUALITIES = (0, 3, 4, 5)


class QuizRequest(BaseModel):
    article_id: str = Field(..., min_length=1)
    use_ai: bool | None = None


class GradeRequest(BaseModel):
    article_id: str = Field(..., min_length=1)
    quality: int


class ProgressResetRequest(BaseModel):
    article_ids: list[str] = Field(default_factory=list)
    reset_all: bool = False


def _load_progress(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            return {}
        return {str(k): v for k, v in parsed.items() if isinstance(v, dict)}
    except Exception:
        return {}


def _save_progress(path: Path, data: dict[str, dict[str, Any]]) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))


def apply_sm2(prev: dict[str, Any] | None, quality: int, today: str, now_ts: str, article_id: str) -> dict[str, Any]:
    """Apply SuperMemo SM-2 algorithm for quality in {0, 3, 4, 5}."""
    if quality not in VALID_QUALITIES:
        raise AppError("E-3001", "评分 quality 必须为 0、3、4 或 5", status_code=400)

    state = prev or {}
    repetitions = int(state.get("repetitions", 0))
    ease_factor = float(state.get("ease_factor", 2.5))
    interval_days = int(state.get("interval_days", 0))
    review_count = int(state.get("review_count", 0))

    if quality < 3:
        repetitions = 0
        interval_days = 1
    else:
        if repetitions == 0:
            interval_days = 1
        elif repetitions == 1:
            interval_days = 6
        else:
            interval_days = max(1, round(interval_days * ease_factor))
        repetitions += 1

    new_ef = ease_factor + (0.1 - (5 - quality) * (0.08 + (5 - quality) * 0.02))
    ease_factor = max(1.3, round(new_ef, 2))
    due_date = (parse_date(today) + timedelta(days=interval_days)).isoformat()

    return {
        "article_id": article_id,
        "repetitions": repetitions,
        "ease_factor": ease_factor,
        "interval_days": interval_days,
        "due_date": due_date,
        "last_reviewed_at": now_ts,
        "last_reviewed_date": today,
        "last_quality": quality,
        "review_count": review_count + 1,
    }


def _strip_md_line(line: str) -> str:
    cleaned = re.sub(r"^\s{0,3}(?:#{1,6}\s*|[-*+]\s+|\d+\.\s+|>\s*)", "", line).strip()
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = cleaned.replace("**", "").replace("__", "").replace("`", "")
    return re.sub(r"\s+", " ", cleaned).strip()


def _extract_local_quiz(article: dict[str, Any]) -> dict[str, Any]:
    title = str(article.get("title") or "未命名知识")
    content = str(article.get("content") or "")
    tags = [str(t) for t in (article.get("tags") or []) if str(t).strip()]

    headings: list[str] = []
    bullets: list[str] = []
    paragraphs: list[str] = []
    in_code = False

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not line:
            continue
        if line.startswith("#"):
            h = _strip_md_line(line)
            if h and h != title:
                headings.append(h)
            continue
        if re.match(r"^(?:[-*+]|\d+\.)\s+", line):
            b = _strip_md_line(line)
            if len(b) >= 4:
                bullets.append(b[:160] + ("…" if len(b) > 160 else ""))
            continue
        if line.startswith(">"):
            p = _strip_md_line(line)
            if len(p) >= 8 and not p.startswith("来源："):
                paragraphs.append(p[:180] + ("…" if len(p) > 180 else ""))
            continue
        p = _strip_md_line(line)
        if len(p) >= 6:
            paragraphs.append(p[:180] + ("…" if len(p) > 180 else ""))

    key_points: list[str] = []
    for cand in bullets + paragraphs + headings:
        if cand and cand not in key_points:
            key_points.append(cand)
        if len(key_points) >= 5:
            break

    if not key_points:
        key_points = [f"复习主题：《{title}》", "当前正文暂无具体条目，请结合工作场景回忆核心要点。"]

    if headings:
        question = f"请结合你的理解，复述《{title}》中「{headings[0]}」的核心原理或关键做法是什么？"
    else:
        question = f"请回忆《{title}》的核心结论、关键步骤或适用场景是什么？"

    hint_parts: list[str] = []
    if tags:
        hint_parts.append("相关标签：" + "、".join(tags[:4]))
    if headings:
        hint_parts.append("章节线索：" + " / ".join(headings[:3]))
    elif key_points:
        first_words = key_points[0][:36]
        hint_parts.append(f"要点开头：{first_words}…")
    hint = "；".join(hint_parts) if hint_parts else "结合标题和相关项目场景进行主动回忆。"

    return {
        "question": question,
        "hint": hint,
        "key_points": key_points,
    }


def register(ctx: PluginContext) -> None:
    """Register Flashcard Review routes."""
    router = ctx.create_router()
    progress_path = ctx.data_dir / "progress.json"

    @router.get("/due")
    def get_due_cards(q: str = "", art_type: str = ""):
        today = today_str(ctx.settings.tz)
        raw_dl = ctx.config.get("daily_limit", 10)
        try:
            daily_limit = max(0, int(10 if raw_dl in (None, "") else raw_dl))
        except (TypeError, ValueError):
            daily_limit = 10
        progress = _load_progress(progress_path)

        with ctx.db.read_conn() as conn:
            rows = conn.execute(
                """
                SELECT k.id, k.type, k.title, k.project_id, k.reading_status, k.source_url,
                       k.created_at, k.updated_at, COALESCE(p.name, '') AS project_name
                FROM knowledge_articles k
                LEFT JOIN projects p ON p.id = k.project_id AND p.is_deleted = 0
                WHERE k.is_deleted = 0
                ORDER BY k.updated_at DESC
                """
            ).fetchall()

            tag_rows = conn.execute(
                """
                SELECT kt.article_id, t.name
                FROM knowledge_tags kt
                JOIN tags t ON t.id = kt.tag_id
                ORDER BY t.name ASC
                """
            ).fetchall()

        tags_by_article: dict[str, list[str]] = {}
        for tr in tag_rows:
            tags_by_article.setdefault(tr["article_id"], []).append(tr["name"])

        due_candidates: list[dict[str, Any]] = []
        due_count = 0
        reviewed_today = 0
        mastered_count = 0
        qk = q.strip().lower()
        tk = art_type.strip().lower()

        for r in rows:
            aid = r["id"]
            prog = progress.get(aid)
            is_new = prog is None

            if prog:
                if prog.get("last_reviewed_date") == today:
                    reviewed_today += 1
                if int(prog.get("repetitions", 0)) >= 2 and int(prog.get("interval_days", 0)) >= 6:
                    mastered_count += 1
                is_due = str(prog.get("due_date") or "") <= today
            else:
                is_due = True

            if is_due:
                due_count += 1
                tags = tags_by_article.get(aid, [])
                if tk and str(r["type"] or "").lower() != tk:
                    continue
                if qk:
                    hay = f"{r['title'] or ''} {r['project_name'] or ''} {' '.join(tags)}".lower()
                    if qk not in hay:
                        continue
                due_candidates.append(
                    {
                        "article_id": aid,
                        "title": r["title"],
                        "type": r["type"],
                        "project_id": r["project_id"],
                        "project_name": r["project_name"],
                        "reading_status": r["reading_status"],
                        "source_url": r["source_url"] or "",
                        "tags": tags,
                        "created_at": r["created_at"],
                        "updated_at": r["updated_at"],
                        "is_new": is_new,
                        "repetitions": int(prog.get("repetitions", 0)) if prog else 0,
                        "ease_factor": float(prog.get("ease_factor", 2.5)) if prog else 2.5,
                        "interval_days": int(prog.get("interval_days", 0)) if prog else 0,
                        "due_date": prog.get("due_date", today) if prog else today,
                        "last_reviewed_at": prog.get("last_reviewed_at") if prog else None,
                        "last_quality": prog.get("last_quality") if prog else None,
                    }
                )

        # Prioritize overdue/previously reviewed due cards, then new unreviewed cards
        due_candidates.sort(key=lambda c: (1 if c["is_new"] else 0, c["due_date"], c["updated_at"]))
        cards = due_candidates[:daily_limit] if daily_limit > 0 else due_candidates

        return {
            "code": 0,
            "message": "ok",
            "data": {
                "cards": cards,
                "stats": {
                    "total_articles": len(rows),
                    "due_count": due_count,
                    "reviewed_today": reviewed_today,
                    "mastered_count": mastered_count,
                },
                "today": today,
                "daily_limit": daily_limit,
            },
        }

    @router.post("/quiz")
    def generate_quiz(req: QuizRequest):
        article = ctx.knowledge.get_article(req.article_id)
        want_ai = bool(ctx.config.get("ai_quiz", True)) if req.use_ai is None else bool(req.use_ai)

        local_quiz = _extract_local_quiz(article)
        question = local_quiz["question"]
        hint = local_quiz["hint"]
        key_points = local_quiz["key_points"]
        used_ai = False
        note_msg = "已通过本地知识提炼生成自测题"

        if want_ai and ctx.llm.is_configured():
            body_excerpt = str(article.get("content") or "")[:4000]
            tags_str = ", ".join(article.get("tags") or []) or "无"
            messages = [
                {
                    "role": "system",
                    "content": (
                        "你是间隔重复学习教练。请严格基于给定知识文章内容，生成一道帮助主动回忆的自测问答题。"
                        "必须只输出合法 JSON 对象，格式严格为："
                        '{"question": "中文问题", "hint": "简短提示", "key_points": ["要点1", "要点2", "要点3"]}'
                        "。禁止编造原文之外的事实。"
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"标题：{article.get('title', '')}\n"
                        f"类型：{article.get('type', 'article')}\n"
                        f"标签：{tags_str}\n\n"
                        f"正文：\n{body_excerpt}"
                    ),
                },
            ]
            raw_quiz_tok = ctx.config.get("ai_max_tokens", 0)
            try:
                quiz_max_tokens = max(0, int(0 if raw_quiz_tok in (None, "") else raw_quiz_tok))
            except (TypeError, ValueError):
                quiz_max_tokens = 0
            res = ctx.llm.chat(
                messages,
                temperature=0.3,
                timeout=25.0,
                max_tokens=(quiz_max_tokens if quiz_max_tokens > 0 else None),
            )
            if res.get("available") and res.get("content"):
                parsed = parse_json_object(str(res["content"]))
                if parsed and isinstance(parsed.get("question"), str) and parsed["question"].strip():
                    question = parsed["question"].strip()
                    hint = str(parsed.get("hint") or hint).strip()
                    raw_pts = parsed.get("key_points")
                    if isinstance(raw_pts, list):
                        clean_pts = [str(p).strip() for p in raw_pts if str(p).strip()]
                        if clean_pts:
                            key_points = clean_pts[:6]
                    used_ai = True
                    note_msg = "DeepSeek 已生成自测问题"
            else:
                note_msg = str(res.get("message") or "AI 不可用，已自动降级为本地出题")

        raw_content = str(article.get("content") or "").strip()
        raw_prev = ctx.config.get("max_preview_chars", 0)
        try:
            max_prev = max(0, int(0 if raw_prev in (None, "") else raw_prev))
        except (TypeError, ValueError):
            max_prev = 0
        if max_prev > 0 and len(raw_content) > max_prev:
            answer_preview = raw_content[:max_prev] + "\n\n…（正文过长，点击标题可查看完整文档）"
        else:
            answer_preview = raw_content

        return {
            "code": 0,
            "message": note_msg,
            "data": {
                "article_id": article["id"],
                "title": article["title"],
                "question": question,
                "hint": hint,
                "key_points": key_points,
                "answer_preview": answer_preview,
                "used_ai": used_ai,
            },
        }

    @router.post("/grade")
    def grade_card(req: GradeRequest):
        if req.quality not in VALID_QUALITIES:
            raise AppError("E-3001", "评分 quality 必须为 0(忘记)、3(模糊)、4(熟悉) 或 5(掌握)", status_code=400)

        # Verify article exists and is not deleted
        ctx.knowledge.get_article(req.article_id)

        today = today_str(ctx.settings.tz)
        now_ts = now_iso(ctx.settings.tz)
        progress = _load_progress(progress_path)
        updated = apply_sm2(progress.get(req.article_id), req.quality, today, now_ts, req.article_id)
        progress[req.article_id] = updated
        _save_progress(progress_path, progress)

        return {"code": 0, "message": "复习进度已更新", "data": updated}

    @router.get("/progress")
    def list_progress():
        progress = _load_progress(progress_path)
        items = list(progress.values())
        items.sort(key=lambda x: str(x.get("due_date") or ""))
        return {"code": 0, "message": "ok", "data": {"items": items, "total": len(items)}}

    @router.post("/progress/reset")
    def reset_progress(req: ProgressResetRequest):
        progress = _load_progress(progress_path)
        if req.reset_all:
            cleared = len(progress)
            _save_progress(progress_path, {})
            return {"code": 0, "message": f"已重置全部 {cleared} 条复习进度", "data": {"reset_count": cleared}}
        id_set = {x.strip() for x in req.article_ids if str(x).strip()}
        if not id_set:
            raise AppError("E-3001", "请选择要重置的卡片或勾选全部重置", status_code=400)
        removed = 0
        for aid in id_set:
            if aid in progress:
                del progress[aid]
                removed += 1
        if removed > 0:
            _save_progress(progress_path, progress)
        return {"code": 0, "message": f"已重置 {removed} 张卡片的复习进度", "data": {"reset_count": removed}}

    ctx.include_router(router)
