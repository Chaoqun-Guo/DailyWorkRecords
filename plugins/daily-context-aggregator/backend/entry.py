"""Daily Context Aggregator plugin: aggregates daily timeline across records, tasks, problems, and knowledge."""

from __future__ import annotations

import re
from typing import Any

from fastapi import Query
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.record import RecordCreate
from app.utils.time_utils import parse_date, today_str

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class SynthesizeRequest(BaseModel):
    date: str | None = None
    use_ai: bool | None = None


class SaveDraftRequest(BaseModel):
    date: str | None = None
    title: str = ""
    content: str = ""
    tags: list[str] = Field(default_factory=list)


def _resolve_date(raw_date: str | None, tz: str) -> str:
    if raw_date is None or not raw_date.strip():
        return today_str(tz)
    cleaned = raw_date.strip()
    if not DATE_RE.match(cleaned):
        raise AppError("E-3001", "日期格式无效，请使用 YYYY-MM-DD", status_code=400)
    try:
        parse_date(cleaned)
    except ValueError as exc:
        raise AppError("E-3001", "日期不存在，请检查年月日", status_code=400) from exc
    return cleaned


def _time_short(ts: str, fallback_date: str) -> str:
    if not ts:
        return fallback_date
    if "T" in ts and len(ts) >= 16:
        return ts[11:16]
    return ts[:10]


def _build_draft_markdown(target_date: str, stats: dict[str, int], events: list[dict[str, Any]]) -> str:
    if not events:
        return (
            f"# {target_date} 每日工作事实流\n\n"
            "今日暂未检索到工作记录、任务动态、问题排查或知识沉淀。\n\n"
            "## 今日补充记录\n- \n"
        )

    lines: list[str] = [
        f"# {target_date} 每日工作事实流小结",
        "",
        f"> 事实统计：工作记录 {stats['records']} 条 · 任务动态 {stats['tasks']} 项 · 问题排查 {stats['problems']} 项 · 知识沉淀 {stats['knowledge']} 篇",
        "",
    ]

    groups = [
        ("record", "## 📝 工作记录"),
        ("task", "## ✅ 任务进展与待办"),
        ("problem", "## 🛠️ 问题排查与解决"),
        ("knowledge", "## 📚 知识库沉淀"),
    ]
    for etype, heading in groups:
        matched = [ev for ev in events if ev["entity_type"] == etype]
        if not matched:
            continue
        lines.append(heading)
        for ev in matched:
            proj = f" [{ev['project_name']}]" if ev.get("project_name") else ""
            meta = f"（{ev['action_label']} · {ev['time_short']}）"
            detail = f" — {ev['summary']}" if ev.get("summary") else ""
            lines.append(f"- **{ev['title']}**{proj} {meta}{detail}")
        lines.append("")

    lines.extend(["## 🔭 明日关注与思考", "- 待跟进事项：", ""])
    return "\n".join(lines).strip() + "\n"


def _gather_timeline(ctx: PluginContext, target_date: str) -> dict[str, Any]:
    events: list[dict[str, Any]] = []

    with ctx.db.read_conn() as conn:
        proj_rows = conn.execute("SELECT id, name FROM projects WHERE is_deleted = 0").fetchall()
        proj_map = {r["id"]: r["name"] for r in proj_rows}

        rec_rows = conn.execute(
            """
            SELECT id, type, title, status, project_id, record_date, created_at, updated_at
            FROM records
            WHERE is_deleted = 0 AND record_date = ?
            ORDER BY created_at ASC
            """,
            (target_date,),
        ).fetchall()

        task_rows = conn.execute(
            """
            SELECT id, title, description, project_id, status, priority, due_date, completed_at, created_at, updated_at
            FROM tasks
            WHERE is_deleted = 0
              AND (
                substr(COALESCE(completed_at, ''), 1, 10) = ?
                OR due_date = ?
                OR status = 'doing'
              )
            ORDER BY COALESCE(completed_at, updated_at, created_at) ASC
            """,
            (target_date, target_date),
        ).fetchall()

        prob_rows = conn.execute(
            """
            SELECT id, title, phenomenon, solution, status, severity, project_id, created_at, resolved_at, updated_at
            FROM problems
            WHERE is_deleted = 0
              AND (
                substr(created_at, 1, 10) = ?
                OR substr(COALESCE(resolved_at, ''), 1, 10) = ?
              )
            ORDER BY COALESCE(resolved_at, created_at) ASC
            """,
            (target_date, target_date),
        ).fetchall()

        know_rows = conn.execute(
            """
            SELECT id, type, title, reading_status, source_url, project_id, created_at, updated_at
            FROM knowledge_articles
            WHERE is_deleted = 0
              AND (
                substr(created_at, 1, 10) = ?
                OR substr(updated_at, 1, 10) = ?
              )
            ORDER BY updated_at ASC
            """,
            (target_date, target_date),
        ).fetchall()

    rec_type_labels = {
        "note": "笔记",
        "log": "工作日志",
        "snippet": "代码片段",
        "meeting": "会议纪要",
        "idea": "灵感想法",
        "inbox": "收集箱",
    }
    for r in rec_rows:
        ts = r["created_at"] or r["updated_at"] or target_date
        tlabel = rec_type_labels.get(r["type"], r["type"])
        events.append(
            {
                "id": r["id"],
                "entity_type": "record",
                "action_label": f"新增{tlabel}",
                "title": r["title"] or f"无标题{tlabel}",
                "summary": f"状态：{r['status']}",
                "status": r["status"],
                "project_name": proj_map.get(r["project_id"] or "", ""),
                "timestamp": ts,
                "time_short": _time_short(ts, target_date),
                "href": f"#/notes/{r['id']}",
            }
        )

    for t in task_rows:
        completed_on_date = (t["completed_at"] or "")[:10] == target_date
        due_on_date = (t["due_date"] or "") == target_date
        if completed_on_date:
            action = "已完成"
            ts = t["completed_at"] or t["updated_at"] or t["created_at"]
        elif due_on_date:
            action = f"今日到期 ({t['status']})"
            ts = t["updated_at"] or t["created_at"]
        else:
            action = "推进中 (doing)"
            ts = t["updated_at"] or t["created_at"]
        desc = (t["description"] or "").strip().replace("\n", " ")
        events.append(
            {
                "id": t["id"],
                "entity_type": "task",
                "action_label": action,
                "title": t["title"],
                "summary": f"[{t['priority']}] {desc}".strip(),
                "status": t["status"],
                "project_name": proj_map.get(t["project_id"] or "", ""),
                "timestamp": ts or target_date,
                "time_short": _time_short(ts or "", target_date),
                "href": "#/tasks",
            }
        )

    for p in prob_rows:
        resolved_on_date = (p["resolved_at"] or "")[:10] == target_date
        created_on_date = (p["created_at"] or "")[:10] == target_date
        if resolved_on_date:
            action = "已解决"
            ts = p["resolved_at"] or p["updated_at"] or p["created_at"]
            snippet = (p["solution"] or p["phenomenon"] or "").strip().replace("\n", " ")
        elif created_on_date:
            action = "新增排查"
            ts = p["created_at"]
            snippet = (p["phenomenon"] or "").strip().replace("\n", " ")
        else:
            action = f"问题更新 ({p['status']})"
            ts = p["updated_at"] or p["created_at"]
            snippet = (p["phenomenon"] or "").strip().replace("\n", " ")
        events.append(
            {
                "id": p["id"],
                "entity_type": "problem",
                "action_label": f"{action} · {p['severity']}",
                "title": p["title"],
                "summary": snippet,
                "status": p["status"],
                "project_name": proj_map.get(p["project_id"] or "", ""),
                "timestamp": ts or target_date,
                "time_short": _time_short(ts or "", target_date),
                "href": f"#/problems/{p['id']}",
            }
        )

    for k in know_rows:
        created_on_date = (k["created_at"] or "")[:10] == target_date
        action = "新增知识" if created_on_date else "更新知识"
        ts = k["created_at"] if created_on_date else (k["updated_at"] or k["created_at"])
        k_type = "记忆卡片" if k["type"] == "memory" else "技术文章"
        events.append(
            {
                "id": k["id"],
                "entity_type": "knowledge",
                "action_label": f"{action} · {k_type}",
                "title": k["title"],
                "summary": f"阅读状态：{k['reading_status']}",
                "status": k["reading_status"],
                "project_name": proj_map.get(k["project_id"] or "", ""),
                "timestamp": ts or target_date,
                "time_short": _time_short(ts or "", target_date),
                "href": f"#/knowledge/{k['id']}",
            }
        )

    events.sort(key=lambda item: (str(item.get("timestamp") or ""), item["entity_type"], item["id"]))

    stats = {
        "records": len(rec_rows),
        "tasks": len(task_rows),
        "problems": len(prob_rows),
        "knowledge": len(know_rows),
        "total": len(events),
    }
    draft_markdown = _build_draft_markdown(target_date, stats, events)
    return {
        "date": target_date,
        "stats": stats,
        "events": events,
        "draft_markdown": draft_markdown,
    }


def register(ctx: PluginContext) -> None:
    """Mount daily-context-aggregator endpoints under /api/v1/plugins/daily-context-aggregator."""
    router = ctx.create_router()

    @router.get("/timeline")
    def get_timeline(date: str | None = Query(default=None)) -> dict[str, Any]:
        target_date = _resolve_date(date, ctx.settings.tz)
        data = _gather_timeline(ctx, target_date)
        data["config"] = {
            "default_record_type": str(ctx.config.get("default_record_type", "log")),
            "ai_draft": bool(ctx.config.get("ai_draft", True)),
        }
        return {"code": 0, "message": "ok", "data": data}

    @router.post("/synthesize")
    def synthesize_daily(body: SynthesizeRequest) -> dict[str, Any]:
        target_date = _resolve_date(body.date, ctx.settings.tz)
        timeline = _gather_timeline(ctx, target_date)
        events = timeline["events"]
        stats = timeline["stats"]
        fallback_md = timeline["draft_markdown"]

        use_ai = body.use_ai if body.use_ai is not None else bool(ctx.config.get("ai_draft", True))
        if not use_ai:
            return {
                "code": 0,
                "message": "ok",
                "data": {
                    "date": target_date,
                    "markdown": fallback_md,
                    "ai_used": False,
                    "ai_message": "已按本地规则聚合生成事实草稿",
                    "stats": stats,
                },
            }

        if not events:
            return {
                "code": 0,
                "message": "ok",
                "data": {
                    "date": target_date,
                    "markdown": fallback_md,
                    "ai_used": False,
                    "ai_message": "当日暂无事件记录，已返回空白模板",
                    "stats": stats,
                },
            }

        if not ctx.llm.is_configured():
            return {
                "code": 0,
                "message": "ok",
                "data": {
                    "date": target_date,
                    "markdown": fallback_md,
                    "ai_used": False,
                    "ai_message": "未配置 LLM_API_KEY，已自动降级为本地事实聚合草稿",
                    "stats": stats,
                },
            }

        try:
            max_events = max(0, int(0 if ctx.config.get("max_events_for_ai", 0) in (None, "") else ctx.config.get("max_events_for_ai", 0)))
        except (TypeError, ValueError):
            max_events = 0
        chosen_events = events[:max_events] if max_events > 0 else events
        fact_lines = []
        for ev in chosen_events:
            proj = f"[{ev['project_name']}] " if ev.get("project_name") else ""
            summary = f" | {ev['summary']}" if ev.get("summary") else ""
            fact_lines.append(
                f"- ({ev['entity_type']}/{ev['action_label']} @ {ev['time_short']}) {proj}{ev['title']}{summary}"
            )
        facts_text = "\n".join(fact_lines)

        prompt = (
            f"请严格基于以下 {target_date} 的真实工作事实流，提炼一份简洁、结构化的日终小结（Markdown 格式）。\n"
            "要求：\n"
            "1. 严格忠于给定事实，绝不编造未出现的任务、数据、结论或时间。\n"
            "2. 分节建议：今日核心产出、推进中与待跟进、问题排查与知识沉淀、明日关注。\n"
            "3. 语言简明扼要，条理清晰，可直接作为个人工作日志保存。\n\n"
            f"事实清单：\n{facts_text}"
        )

        try:
            dca_max_tok = max(0, int(0 if ctx.config.get("ai_max_tokens", 0) in (None, "") else ctx.config.get("ai_max_tokens", 0)))
        except (TypeError, ValueError):
            dca_max_tok = 0
        res = ctx.llm.chat(
            [
                {"role": "system", "content": "你是严谨的个人工作复盘助手，只能基于给定事实进行归纳，严禁虚构。"},
                {"role": "user", "content": prompt},
            ],
            temperature=0.25,
            timeout=30.0,
            max_tokens=(dca_max_tok if dca_max_tok > 0 else None),
        )
        if res["available"] and res["content"]:
            return {
                "code": 0,
                "message": "ok",
                "data": {
                    "date": target_date,
                    "markdown": res["content"].strip() + "\n",
                    "ai_used": True,
                    "ai_message": "已由 DeepSeek 基于当日事实流润色日终小结",
                    "stats": stats,
                },
            }

        return {
            "code": 0,
            "message": "ok",
            "data": {
                "date": target_date,
                "markdown": fallback_md,
                "ai_used": False,
                "ai_message": res["message"],
                "stats": stats,
            },
        }

    @router.post("/save-draft", status_code=201)
    def save_draft(body: SaveDraftRequest) -> dict[str, Any]:
        target_date = _resolve_date(body.date, ctx.settings.tz)
        content = (body.content or "").strip()
        if not content:
            raise AppError("E-3001", "工作记录正文不能为空", status_code=400)

        title = (body.title or "").strip() or f"{target_date} 每日工作事实流小结"
        clean_tags = [str(t).strip().lstrip("#") for t in (body.tags or []) if str(t).strip()]

        rec_type = str(ctx.config.get("default_record_type", "log"))
        if rec_type not in ("log", "note"):
            rec_type = "log"

        created = ctx.records.create_record(
            RecordCreate(
                title=title,
                content=content,
                type=rec_type,
                record_date=target_date,
                tags=clean_tags,
                source="manual",
            )
        )
        href = f"#/notes/{created['id']}"
        return {
            "code": 0,
            "message": "已存为工作记录",
            "data": {
                "record_id": created["id"],
                "href": href,
                "type": rec_type,
                "record_date": target_date,
            },
        }

    ctx.include_router(router)
