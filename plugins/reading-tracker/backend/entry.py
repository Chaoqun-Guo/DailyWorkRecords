"""Reading Tracker plugin backend: bookshelf management, reading progress, excerpts, and AI/local digest."""

from __future__ import annotations

import json
import math
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import Query
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.common import ok_response
from app.schemas.knowledge import KnowledgeCreate, KnowledgeUpdate
from app.schemas.record import RecordCreate
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso, today_str

_LOCK = threading.RLock()

BookStatus = Literal["want", "reading", "finished", "paused"]
ExcerptSaveTarget = Literal["none", "knowledge", "record"]

VALID_STATUS_FILTERS = {"all", "want", "reading", "finished", "paused"}
STATUS_TO_ARTICLE_READING_STATUS: dict[str, Literal["unread", "reading", "read"]] = {
    "want": "unread",
    "reading": "reading",
    "finished": "read",
}
STATUS_LABELS: dict[str, str] = {
    "want": "想读",
    "reading": "在读",
    "finished": "已读完",
    "paused": "已搁置",
}
_BAD_ID_RE = re.compile(r"[\\/\x00]|\.\.")


class BookCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    author: str = Field(default="", max_length=120)
    category: str = Field(default="技术书籍", max_length=60)
    total_units: int = Field(default=0, ge=0, le=100000)
    current_unit: int = Field(default=0, ge=0, le=100000)
    unit_label: str = Field(default="页", max_length=20)
    status: BookStatus = "want"
    rating: int = Field(default=0, ge=0, le=5)
    linked_article_id: str = Field(default="", max_length=100)
    tags: list[str] = Field(default_factory=list)


class BookUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    author: str | None = Field(default=None, max_length=120)
    category: str | None = Field(default=None, max_length=60)
    total_units: int | None = Field(default=None, ge=0, le=100000)
    current_unit: int | None = Field(default=None, ge=0, le=100000)
    unit_label: str | None = Field(default=None, max_length=20)
    status: BookStatus | None = None
    rating: int | None = Field(default=None, ge=0, le=5)
    linked_article_id: str | None = Field(default=None, max_length=100)
    tags: list[str] | None = None


class ExcerptCreateRequest(BaseModel):
    chapter: str = Field(default="", max_length=120)
    page_ref: str = Field(default="", max_length=60)
    quote: str = Field(default="", max_length=4000)
    thought: str = Field(default="", max_length=4000)
    save_to: ExcerptSaveTarget = "none"


class ExcerptUpdateRequest(BaseModel):
    chapter: str | None = Field(default=None, max_length=120)
    page_ref: str | None = Field(default=None, max_length=60)
    quote: str | None = Field(default=None, max_length=4000)
    thought: str | None = Field(default=None, max_length=4000)


class BookBatchRequest(BaseModel):
    action: Literal["status", "delete"]
    book_ids: list[str] = Field(..., min_length=1)
    status: BookStatus | None = None


class DigestRequest(BaseModel):
    use_ai: bool = True
    save_to_knowledge: bool = False


def _store_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "books.json"


def _load_store(ctx: PluginContext) -> dict[str, Any]:
    path = _store_path(ctx)
    if not path.is_file():
        return {"books": [], "daily_progress": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return {"books": [b for b in raw if isinstance(b, dict)], "daily_progress": {}}
        if isinstance(raw, dict):
            books = raw.get("books")
            daily = raw.get("daily_progress")
            return {
                "books": [b for b in books if isinstance(b, dict)] if isinstance(books, list) else [],
                "daily_progress": {str(k): int(v) for k, v in daily.items()} if isinstance(daily, dict) else {},
            }
    except Exception:
        pass
    return {"books": [], "daily_progress": {}}


def _save_store(ctx: PluginContext, store: dict[str, Any]) -> None:
    # Keep only the most recent 60 daily_progress entries to avoid unbounded growth
    daily = store.get("daily_progress") or {}
    if len(daily) > 60:
        recent_keys = sorted(daily.keys())[-60:]
        store["daily_progress"] = {k: daily[k] for k in recent_keys}
    atomic_write_text(
        _store_path(ctx),
        json.dumps(store, ensure_ascii=False, indent=2),
    )


def _find_book(books: list[dict[str, Any]], book_id: str) -> tuple[int, dict[str, Any]]:
    clean_id = _validate_id(book_id, "book_id")
    for idx, item in enumerate(books):
        if item.get("id") == clean_id:
            return idx, item
    raise AppError("E-2001", "书目不存在", status_code=404, detail=clean_id)


def _validate_id(value: str, field_name: str) -> str:
    clean = (value or "").strip()
    if not clean:
        return ""
    if _BAD_ID_RE.search(clean) or len(clean) > 100:
        raise AppError("E-3001", f"参数 {field_name} 格式不合法", status_code=400)
    return clean


def _sanitize_tags(tags: list[str] | None) -> list[str]:
    if not tags:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        clean = str(raw or "").strip()[:40]
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out[:20]


def _progress_pct(book: dict[str, Any]) -> float:
    total = int(book.get("total_units") or 0)
    current = int(book.get("current_unit") or 0)
    if total > 0:
        return round(min(100.0, max(0.0, (current / total) * 100.0)), 1)
    return 100.0 if book.get("status") == "finished" else 0.0


def _compute_stats(books: list[dict[str, Any]]) -> dict[str, Any]:
    want = 0
    reading = 0
    finished = 0
    paused = 0
    total_excerpts = 0
    pct_sum = 0.0

    for b in books:
        st = b.get("status")
        if st == "want":
            want += 1
        elif st == "reading":
            reading += 1
        elif st == "finished":
            finished += 1
        elif st == "paused":
            paused += 1
        excerpts = b.get("excerpts")
        if isinstance(excerpts, list):
            total_excerpts += len(excerpts)
        pct_sum += _progress_pct(b)

    total = len(books)
    avg_progress_pct = round(pct_sum / total, 1) if total > 0 else 0.0
    return {
        "total": total,
        "want": want,
        "reading": reading,
        "finished": finished,
        "paused": paused,
        "total_excerpts": total_excerpts,
        "avg_progress_pct": avg_progress_pct,
    }


def _sync_linked_article_status(ctx: PluginContext, linked_article_id: str, status: str) -> None:
    lid = (linked_article_id or "").strip()
    mapped = STATUS_TO_ARTICLE_READING_STATUS.get(status)
    if not lid or not mapped:
        return
    try:
        ctx.knowledge.update_article(lid, KnowledgeUpdate(reading_status=mapped))
    except Exception:
        # Linked article may have been deleted or trashed; never fail book updates.
        pass


def _load_article_lookup(ctx: PluginContext) -> dict[str, dict[str, Any]]:
    lookup: dict[str, dict[str, Any]] = {}
    try:
        items, _ = ctx.knowledge.list_articles(art_type="article", page=1, page_size=100)
        for art in items:
            aid = str(art.get("id") or "")
            if aid:
                lookup[aid] = {
                    "id": aid,
                    "title": str(art.get("title") or "未命名文章"),
                    "reading_status": str(art.get("reading_status") or "unread"),
                }
    except Exception:
        pass
    return lookup


def _enrich_book(ctx: PluginContext, book: dict[str, Any], article_lookup: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    out = dict(book)
    out["progress_pct"] = _progress_pct(book)
    excerpts = out.get("excerpts") if isinstance(out.get("excerpts"), list) else []
    out["excerpts"] = excerpts
    out["excerpt_count"] = len(excerpts)

    lid = str(book.get("linked_article_id") or "").strip()
    out["linked_article_title"] = ""
    out["linked_article_active"] = False
    if lid:
        info = article_lookup.get(lid) if article_lookup is not None else None
        if info is None:
            try:
                art = ctx.knowledge.get_article(lid)
                if not art.get("is_deleted"):
                    info = {"id": lid, "title": str(art.get("title") or "未命名文章")}
            except Exception:
                info = None
        if info:
            out["linked_article_title"] = info["title"]
            out["linked_article_active"] = True
    return out


def _build_offline_digest(book: dict[str, Any]) -> str:
    title = str(book.get("title") or "未命名书目")
    author = str(book.get("author") or "未知作者").strip() or "未知作者"
    category = str(book.get("category") or "技术书籍")
    status_label = STATUS_LABELS.get(str(book.get("status") or ""), "在读")
    current_unit = int(book.get("current_unit") or 0)
    total_units = int(book.get("total_units") or 0)
    unit_label = str(book.get("unit_label") or "页")
    pct = _progress_pct(book)
    rating = int(book.get("rating") or 0)
    tags = [str(t) for t in (book.get("tags") or []) if str(t).strip()]
    excerpts = book.get("excerpts") if isinstance(book.get("excerpts"), list) else []

    progress_str = f"{current_unit}/{total_units} {unit_label} ({pct}%)" if total_units > 0 else f"已读 {current_unit} {unit_label}"
    rating_str = ("★" * rating + "☆" * (5 - rating)) if rating > 0 else "未评分"

    lines: list[str] = [
        f"# 《{title}》研读总结",
        "",
        "## 基本信息",
        f"- **作者 / 来源**：{author}",
        f"- **分类**：{category}",
        f"- **阅读状态**：{status_label}（进度：{progress_str}）",
        f"- **个人评分**：{rating_str}",
    ]
    if tags:
        lines.append(f"- **主题标签**：{', '.join(tags)}")

    lines.extend(["", "## 核心书摘与思考脉络"])
    if not excerpts:
        lines.append("当前尚未录入具体书摘。建议在后续阅读中按章节记录关键论点与个人反思，再生成更深入的知识总结。")
    else:
        for idx, ex in enumerate(excerpts, start=1):
            chap = str(ex.get("chapter") or "").strip()
            page_ref = str(ex.get("page_ref") or "").strip()
            loc_parts = [p for p in [chap, page_ref] if p]
            loc_str = " · ".join(loc_parts) if loc_parts else f"摘录 #{idx}"
            lines.append(f"### {idx}. {loc_str}")
            quote = str(ex.get("quote") or "").strip()
            thought = str(ex.get("thought") or "").strip()
            if quote:
                quoted_lines = "\n".join(f"> {line}" for line in quote.splitlines())
                lines.append(quoted_lines)
            if thought:
                lines.append(f"**个人思考**：{thought}")
            lines.append("")

    thoughts = [str(ex.get("thought") or "").strip() for ex in excerpts if str(ex.get("thought") or "").strip()]
    lines.extend(["## 关键收获与行动建议"])
    if thoughts:
        for t in thoughts[:5]:
            first_line = t.splitlines()[0][:120]
            lines.append(f"- {first_line}")
    else:
        lines.append(f"- 结合当前《{title}》阅读进度（{progress_str}），提炼 1~3 条可直接应用于工程实践的启发。")
    if book.get("status") != "finished" and total_units > 0:
        remaining = max(0, total_units - current_unit)
        lines.append(f"- 剩余 {remaining} {unit_label}，建议按每日阅读计划稳步推进并补充章节笔记。")

    return "\n".join(lines).strip()


def _build_ai_digest(ctx: PluginContext, book: dict[str, Any]) -> tuple[str, bool, str]:
    excerpts = book.get("excerpts") if isinstance(book.get("excerpts"), list) else []
    if not ctx.llm.is_configured():
        return _build_offline_digest(book), False, "未配置 LLM，已生成本地结构化研读总结"

    title = str(book.get("title") or "")
    author = str(book.get("author") or "未知")
    category = str(book.get("category") or "")
    pct = _progress_pct(book)
    tags = ", ".join(str(t) for t in (book.get("tags") or []))

    excerpt_blocks: list[str] = []
    for idx, ex in enumerate(excerpts, start=1):
        chap = str(ex.get("chapter") or "").strip()
        page_ref = str(ex.get("page_ref") or "").strip()
        quote = str(ex.get("quote") or "").strip()
        thought = str(ex.get("thought") or "").strip()
        block = [f"[摘录 {idx}] 章节: {chap or '未填'} | 页码/位置: {page_ref or '未填'}"]
        if quote:
            block.append(f"原文: {quote}")
        if thought:
            block.append(f"思考: {thought}")
        excerpt_blocks.append("\n".join(block))

    excerpts_text = "\n\n".join(excerpt_blocks) if excerpt_blocks else "（暂无书摘，请结合书名、分类和标签给出研读框架与阅读重点建议）"
    prompt = (
        f"请根据以下阅读记录与书摘，为《{title}》撰写一份结构化中文 Markdown 研读总结。\n"
        f"要求：包含「核心主旨概览」「关键知识点与书摘梳理」「个人思考提炼」「实践行动建议」四个部分，逻辑清晰、忠实于已有摘录。\n\n"
        f"书名：《{title}》\n"
        f"作者：{author}\n"
        f"分类：{category}\n"
        f"当前进度：{pct}%（{book.get('current_unit', 0)}/{book.get('total_units', 0)} {book.get('unit_label', '页')}）\n"
        f"标签：{tags or '无'}\n\n"
        f"书摘与思考：\n{excerpts_text}"
    )

    try:
        max_tok_cfg = int(ctx.config.get("ai_max_tokens", 0) or 0)
    except (TypeError, ValueError):
        max_tok_cfg = 0

    res = ctx.llm.chat(
        [
            {"role": "system", "content": "你是一位严谨的技术阅读与知识管理助手，擅长把零散书摘提炼为结构化、可复用的研读笔记。"},
            {"role": "user", "content": prompt},
        ],
        temperature=0.35,
        max_tokens=(None if max_tok_cfg <= 0 else max_tok_cfg),
    )
    if res.get("available") and res.get("content"):
        return str(res["content"]).strip(), True, "已由 AI 生成研读总结"
    return _build_offline_digest(book), False, str(res.get("message") or "AI 暂不可用，已生成本地研读总结")


def register(ctx: PluginContext) -> None:
    """Mount reading-tracker endpoints under /api/v1/plugins/reading-tracker."""
    router = ctx.create_router()

    @router.get("/knowledge-options")
    def get_knowledge_options() -> dict[str, Any]:
        try:
            items, total = ctx.knowledge.list_articles(art_type="article", page=1, page_size=100)
        except Exception:
            items, total = [], 0
        options = [
            {
                "id": str(art.get("id") or ""),
                "title": str(art.get("title") or "未命名文章"),
                "reading_status": str(art.get("reading_status") or "unread"),
            }
            for art in items
            if art.get("id")
        ]
        return ok_response({"items": options, "total": total})

    @router.get("/books")
    def list_books(
        status: str = Query(default="all"),
        q: str = Query(default=""),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=10, ge=1, le=100),
    ) -> dict[str, Any]:
        st = (status or "all").strip().lower()
        if st not in VALID_STATUS_FILTERS:
            raise AppError("E-3001", "status 参数不合法，需为 all|want|reading|finished|paused", status_code=400)

        with _LOCK:
            store = _load_store(ctx)
            books = list(store["books"])
            today = today_str(ctx.settings.tz)
            today_units = int((store.get("daily_progress") or {}).get(today, 0))

        stats = _compute_stats(books)
        kw = q.strip().lower()
        filtered: list[dict[str, Any]] = []
        for b in books:
            if st != "all" and b.get("status") != st:
                continue
            if kw:
                excerpt_text = " ".join(
                    f"{ex.get('chapter', '')} {ex.get('quote', '')} {ex.get('thought', '')}"
                    for ex in (b.get("excerpts") or [])
                    if isinstance(ex, dict)
                )
                hay = " ".join(
                    [
                        str(b.get("title") or ""),
                        str(b.get("author") or ""),
                        str(b.get("category") or ""),
                        " ".join(str(t) for t in (b.get("tags") or [])),
                        excerpt_text,
                    ]
                ).lower()
                if kw not in hay:
                    continue
            filtered.append(b)

        filtered.sort(key=lambda x: str(x.get("updated_at") or x.get("created_at") or ""), reverse=True)
        total = len(filtered)
        total_pages = max(1, math.ceil(total / page_size))
        safe_page = min(page, total_pages)
        start = (safe_page - 1) * page_size
        page_slice = filtered[start : start + page_size]

        article_lookup = _load_article_lookup(ctx)
        enriched = [_enrich_book(ctx, b, article_lookup) for b in page_slice]

        try:
            daily_goal = max(1, int(ctx.config.get("daily_goal_units", 20) or 20))
        except (TypeError, ValueError):
            daily_goal = 20

        return ok_response({
            "stats": stats,
            "items": enriched,
            "total": total,
            "page": safe_page,
            "page_size": page_size,
            "total_pages": total_pages,
            "daily_goal_units": daily_goal,
            "today_units": today_units,
            "linked_articles": list(article_lookup.values()),
        })

    @router.post("/books")
    def create_book(req: BookCreateRequest) -> dict[str, Any]:
        title = req.title.strip()
        if not title:
            raise AppError("E-3001", "书名或长文标题不能为空", status_code=400)

        linked_id = _validate_id(req.linked_article_id, "linked_article_id")
        total_units = int(req.total_units)
        current_unit = int(req.current_unit)
        if total_units > 0 and current_unit > total_units:
            current_unit = total_units

        status = req.status
        if total_units > 0 and current_unit >= total_units and status != "paused":
            status = "finished"

        ts = now_iso(ctx.settings.tz)
        today = today_str(ctx.settings.tz)
        book: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "title": title,
            "author": req.author.strip(),
            "category": req.category.strip() or "技术书籍",
            "total_units": total_units,
            "current_unit": current_unit,
            "unit_label": req.unit_label.strip() or "页",
            "status": status,
            "rating": int(req.rating),
            "linked_article_id": linked_id,
            "tags": _sanitize_tags(req.tags),
            "excerpts": [],
            "created_at": ts,
            "updated_at": ts,
        }

        with _LOCK:
            store = _load_store(ctx)
            store["books"].append(book)
            if current_unit > 0:
                daily = store.setdefault("daily_progress", {})
                daily[today] = int(daily.get(today, 0)) + current_unit
            _save_store(ctx, store)

        if linked_id:
            _sync_linked_article_status(ctx, linked_id, status)

        return ok_response({"item": _enrich_book(ctx, book)}, message="书目已创建")

    @router.patch("/books/{book_id}")
    def update_book(book_id: str, req: BookUpdateRequest) -> dict[str, Any]:
        ts = now_iso(ctx.settings.tz)
        today = today_str(ctx.settings.tz)

        with _LOCK:
            store = _load_store(ctx)
            books = store["books"]
            idx, existing = _find_book(books, book_id)
            updated = dict(existing)

            if req.title is not None:
                clean_title = req.title.strip()
                if not clean_title:
                    raise AppError("E-3001", "书名或长文标题不能为空", status_code=400)
                updated["title"] = clean_title
            if req.author is not None:
                updated["author"] = req.author.strip()
            if req.category is not None:
                updated["category"] = req.category.strip() or "技术书籍"
            if req.unit_label is not None:
                updated["unit_label"] = req.unit_label.strip() or "页"
            if req.rating is not None:
                updated["rating"] = int(req.rating)
            if req.tags is not None:
                updated["tags"] = _sanitize_tags(req.tags)
            if req.linked_article_id is not None:
                updated["linked_article_id"] = _validate_id(req.linked_article_id, "linked_article_id")

            old_unit = int(existing.get("current_unit") or 0)
            new_total = int(req.total_units) if req.total_units is not None else int(existing.get("total_units") or 0)
            new_current = int(req.current_unit) if req.current_unit is not None else old_unit
            if new_total > 0 and new_current > new_total:
                new_current = new_total
            updated["total_units"] = new_total
            updated["current_unit"] = new_current

            target_status = req.status if req.status is not None else str(existing.get("status") or "want")
            if new_total > 0 and new_current >= new_total:
                if req.status != "paused" and target_status != "paused":
                    target_status = "finished"
            elif req.status is None and target_status == "want" and new_current > 0:
                target_status = "reading"
            elif req.status is None and target_status == "finished" and new_total > 0 and new_current < new_total:
                target_status = "reading"

            updated["status"] = target_status
            updated["updated_at"] = ts

            delta = new_current - old_unit
            if delta > 0:
                daily = store.setdefault("daily_progress", {})
                daily[today] = int(daily.get(today, 0)) + delta

            books[idx] = updated
            _save_store(ctx, store)

        if updated.get("linked_article_id"):
            _sync_linked_article_status(ctx, str(updated["linked_article_id"]), str(updated["status"]))

        return ok_response({"item": _enrich_book(ctx, updated)}, message="书目已更新")

    @router.post("/books/batch")
    def batch_books(req: BookBatchRequest) -> dict[str, Any]:
        id_set = {x.strip() for x in req.book_ids if str(x).strip()}
        if not id_set:
            raise AppError("E-3001", "请选择至少一本书目", status_code=400)
        ts = now_iso(ctx.settings.tz)
        affected = 0
        with _LOCK:
            store = _load_store(ctx)
            books = store["books"]
            if req.action == "status":
                if not req.status:
                    raise AppError("E-3001", "批量更新需指定阅读状态", status_code=400)
                for b in books:
                    if b.get("id") in id_set:
                        b["status"] = req.status
                        b["updated_at"] = ts
                        affected += 1
            else:
                before = len(books)
                store["books"] = [b for b in books if b.get("id") not in id_set]
                affected = before - len(store["books"])
            if affected > 0:
                _save_store(ctx, store)
        return ok_response({"action": req.action, "affected": affected}, message=f"已批量处理 {affected} 本书目")

    @router.delete("/books/{book_id}")
    def delete_book(book_id: str) -> dict[str, Any]:
        with _LOCK:
            store = _load_store(ctx)
            books = store["books"]
            idx, removed = _find_book(books, book_id)
            books.pop(idx)
            _save_store(ctx, store)
        return ok_response({"deleted": True, "id": removed.get("id")}, message="书目已删除")

    @router.post("/books/{book_id}/excerpts")
    def add_excerpt(book_id: str, req: ExcerptCreateRequest) -> dict[str, Any]:
        quote = req.quote.strip()
        thought = req.thought.strip()
        if not quote and not thought:
            raise AppError("E-3001", "摘录原文或个人思考不能同时为空", status_code=400)

        chapter = req.chapter.strip()
        page_ref = req.page_ref.strip()
        ts = now_iso(ctx.settings.tz)

        with _LOCK:
            store = _load_store(ctx)
            _, existing = _find_book(store["books"], book_id)
            book_title = str(existing.get("title") or "未命名书目")
            book_tags = [str(t) for t in (existing.get("tags") or []) if str(t).strip()]

        excerpt: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "chapter": chapter,
            "page_ref": page_ref,
            "quote": quote,
            "thought": thought,
            "save_to": req.save_to,
            "saved_entity_id": "",
            "created_at": ts,
        }

        if req.save_to in ("knowledge", "record"):
            loc_parts = [p for p in [chapter, page_ref] if p]
            loc_label = " · ".join(loc_parts)
            md_parts: list[str] = [f"**来源书目**：《{book_title}》"]
            if loc_label:
                md_parts.append(f"**章节位置**：{loc_label}")
            if quote:
                quoted = "\n".join(f"> {line}" for line in quote.splitlines())
                md_parts.append(f"## 书摘原文\n\n{quoted}")
            if thought:
                md_parts.append(f"## 研读思考\n\n{thought}")
            content_md = "\n\n".join(md_parts)
            note_title = f"书摘：《{book_title}》" + (f" - {loc_label}" if loc_label else "")
            merged_tags = _sanitize_tags(["书摘", book_title[:30], *book_tags])

            if req.save_to == "knowledge":
                art = ctx.knowledge.create_article(
                    KnowledgeCreate(
                        type="article",
                        title=note_title,
                        content=content_md,
                        reading_status="reading",
                        tags=merged_tags,
                    )
                )
                excerpt["saved_entity_id"] = str(art.get("id") or "")
            elif req.save_to == "record":
                rec = ctx.records.create_record(
                    RecordCreate(
                        title=note_title,
                        content=content_md,
                        type="note",
                        record_date=today_str(ctx.settings.tz),
                        tags=merged_tags,
                        source="manual",
                    )
                )
                excerpt["saved_entity_id"] = str(rec.get("id") or "")

        with _LOCK:
            store = _load_store(ctx)
            books = store["books"]
            idx, existing = _find_book(books, book_id)
            updated = dict(existing)
            excerpts = list(existing.get("excerpts") or [])
            excerpts.insert(0, excerpt)
            updated["excerpts"] = excerpts
            updated["updated_at"] = ts
            books[idx] = updated
            _save_store(ctx, store)

        return ok_response({"excerpt": excerpt, "item": _enrich_book(ctx, updated)}, message="摘录已保存")

    @router.patch("/books/{book_id}/excerpts/{excerpt_id}")
    def update_excerpt(book_id: str, excerpt_id: str, req: ExcerptUpdateRequest) -> dict[str, Any]:
        clean_eid = _validate_id(excerpt_id, "excerpt_id")
        if not clean_eid:
            raise AppError("E-3001", "excerpt_id 不能为空", status_code=400)
        with _LOCK:
            store = _load_store(ctx)
            books = store["books"]
            idx, existing = _find_book(books, book_id)
            excerpts = list(existing.get("excerpts") or [])
            target = next((ex for ex in excerpts if ex.get("id") == clean_eid), None)
            if not target:
                raise AppError("E-2001", "书摘记录不存在", status_code=404, detail=clean_eid)
            new_quote = req.quote.strip() if req.quote is not None else str(target.get("quote") or "")
            new_thought = req.thought.strip() if req.thought is not None else str(target.get("thought") or "")
            if not new_quote and not new_thought:
                raise AppError("E-3001", "摘录原文或个人思考不能同时为空", status_code=400)
            if req.chapter is not None:
                target["chapter"] = req.chapter.strip()
            if req.page_ref is not None:
                target["page_ref"] = req.page_ref.strip()
            target["quote"] = new_quote
            target["thought"] = new_thought
            target["updated_at"] = now_iso(ctx.settings.tz)
            updated = dict(existing)
            updated["excerpts"] = excerpts
            updated["updated_at"] = target["updated_at"]
            books[idx] = updated
            _save_store(ctx, store)
        return ok_response({"excerpt": target, "item": _enrich_book(ctx, updated)}, message="摘录已更新")

    @router.delete("/books/{book_id}/excerpts/{excerpt_id}")
    def delete_excerpt(book_id: str, excerpt_id: str) -> dict[str, Any]:
        clean_eid = _validate_id(excerpt_id, "excerpt_id")
        if not clean_eid:
            raise AppError("E-3001", "excerpt_id 不能为空", status_code=400)

        with _LOCK:
            store = _load_store(ctx)
            books = store["books"]
            idx, existing = _find_book(books, book_id)
            excerpts = list(existing.get("excerpts") or [])
            new_excerpts = [ex for ex in excerpts if ex.get("id") != clean_eid]
            if len(new_excerpts) == len(excerpts):
                raise AppError("E-2001", "书摘记录不存在", status_code=404, detail=clean_eid)

            updated = dict(existing)
            updated["excerpts"] = new_excerpts
            updated["updated_at"] = now_iso(ctx.settings.tz)
            books[idx] = updated
            _save_store(ctx, store)

        return ok_response({"deleted": True, "item": _enrich_book(ctx, updated)}, message="摘录已删除")

    @router.post("/books/{book_id}/digest")
    def generate_digest(book_id: str, req: DigestRequest) -> dict[str, Any]:
        with _LOCK:
            store = _load_store(ctx)
            _, book = _find_book(store["books"], book_id)
            book_snapshot = dict(book)

        if req.use_ai:
            summary, used_ai, message = _build_ai_digest(ctx, book_snapshot)
        else:
            summary = _build_offline_digest(book_snapshot)
            used_ai = False
            message = "已生成本地结构化研读总结"

        saved_article: dict[str, Any] | None = None
        if req.save_to_knowledge:
            title = f"研读总结：《{book_snapshot.get('title', '未命名书目')}》"
            tags = _sanitize_tags(["研读总结", *(book_snapshot.get("tags") or [])])
            art = ctx.knowledge.create_article(
                KnowledgeCreate(
                    type="article",
                    title=title,
                    content=summary,
                    reading_status="read",
                    tags=tags,
                )
            )
            saved_article = {
                "id": str(art.get("id") or ""),
                "title": str(art.get("title") or title),
            }

        return ok_response({
            "book_id": book_snapshot.get("id"),
            "title": book_snapshot.get("title"),
            "summary": summary,
            "used_ai": used_ai,
            "message": message,
            "saved_article": saved_article,
        })

    ctx.include_router(router)
