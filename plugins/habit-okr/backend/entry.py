"""Habit Tracker & OKR plugin backend: streaks, 12-week SVG heatmap, weighted OKRs, KR->Task."""

from __future__ import annotations

import html
import json
import threading
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.common import ok_response
from app.schemas.knowledge import KnowledgeCreate
from app.schemas.record import RecordCreate
from app.schemas.task import TaskCreate, TaskPriority
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_dt, now_iso, today_str

_LOCK = threading.RLock()


class HabitCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    frequency: Literal["daily", "weekly", "workday"] = "daily"
    target_per_week: int = Field(default=7, ge=1, le=7)
    category: str = Field(default="个人提升", max_length=40)
    project_id: str | None = None


class HabitUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    frequency: Literal["daily", "weekly", "workday"] | None = None
    target_per_week: int | None = Field(default=None, ge=1, le=7)
    category: str | None = Field(default=None, max_length=40)
    archived: bool | None = None


class CheckinRequest(BaseModel):
    date: str = Field(default="", pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    delta: int = Field(default=1, ge=-10, le=10)


class KeyResultInput(BaseModel):
    id: str = ""
    title: str = Field(..., min_length=1, max_length=160)
    start_value: float = 0.0
    target_value: float = 100.0
    current_value: float = 0.0
    unit: str = Field(default="%", max_length=16)
    weight: float = Field(default=1.0, gt=0.0, le=100.0)
    status: Literal["on_track", "at_risk", "behind"] = "on_track"


class OkrCreate(BaseModel):
    cycle: str = Field(default="2026-Q4", min_length=2, max_length=30)
    timeframe: str | None = Field(default=None, min_length=2, max_length=30)
    title: str = Field(..., min_length=1, max_length=160)
    project_id: str | None = None
    owner: str = Field(default="我", max_length=60)
    key_results: list[KeyResultInput] = Field(default_factory=list)


class OkrUpdate(BaseModel):
    cycle: str | None = Field(default=None, min_length=2, max_length=30)
    timeframe: str | None = Field(default=None, min_length=2, max_length=30)
    title: str | None = Field(default=None, min_length=1, max_length=160)
    project_id: str | None = None
    owner: str | None = Field(default=None, max_length=60)
    key_results: list[KeyResultInput] | None = None


class HabitBatchRequest(BaseModel):
    ids: list[str] = Field(..., min_length=1)
    action: Literal["checkin", "delete"]
    date: str = Field(default="", pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    delta: int = Field(default=1, ge=-10, le=10)


class OkrBatchRequest(BaseModel):
    ids: list[str] = Field(..., min_length=1)
    action: Literal["delete"]


class KrToTaskRequest(BaseModel):
    kr_id: str
    due_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    priority: TaskPriority = "P2"


class ExportReviewRequest(BaseModel):
    target: Literal["record", "knowledge"] = "record"
    cycle: str = ""


def _data_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "data.json"


def _load_state(ctx: PluginContext) -> dict[str, Any]:
    p = _data_path(ctx)
    if not p.is_file():
        return {"habits": [], "okrs": []}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return {
            "habits": raw.get("habits", []) if isinstance(raw, dict) else [],
            "okrs": raw.get("okrs", []) if isinstance(raw, dict) else [],
        }
    except Exception:
        return {"habits": [], "okrs": []}


def _save_state(ctx: PluginContext, state: dict[str, Any]) -> None:
    atomic_write_text(_data_path(ctx), json.dumps(state, ensure_ascii=False, indent=2))


def _compute_habit_stats(habit: dict[str, Any], today_d: date) -> dict[str, Any]:
    checkins: dict[str, int] = habit.get("checkins") or {}
    freq = habit.get("frequency", "daily")
    today_iso = today_d.isoformat()
    done_today = int(checkins.get(today_iso, 0)) > 0

    # Streak backwards from today (or yesterday if today not checked yet)
    cursor = today_d if done_today else (today_d - timedelta(days=1))
    current_streak = 0
    for _ in range(365):
        if freq == "workday" and cursor.weekday() >= 5:
            cursor -= timedelta(days=1)
            continue
        if int(checkins.get(cursor.isoformat(), 0)) > 0:
            current_streak += 1
            cursor -= timedelta(days=1)
        else:
            break

    # Week progress (Mon..Sun containing today_d)
    week_start = today_d - timedelta(days=today_d.weekday())
    week_days_done = 0
    for offset in range(7):
        d = (week_start + timedelta(days=offset)).isoformat()
        if int(checkins.get(d, 0)) > 0:
            week_days_done += 1

    total_days = sum(1 for v in checkins.values() if int(v) > 0)
    return {
        **habit,
        "done_today": done_today,
        "today_count": int(checkins.get(today_iso, 0)),
        "current_streak": current_streak,
        "week_days_done": week_days_done,
        "total_days": total_days,
    }


def _enrich_okr(okr: dict[str, Any]) -> dict[str, Any]:
    krs = okr.get("key_results") or []
    total_w = 0.0
    weighted_sum = 0.0
    enriched_krs: list[dict[str, Any]] = []
    for kr in krs:
        sv = float(kr.get("start_value") or 0.0)
        tv = float(kr.get("target_value") or 100.0)
        cv = float(kr.get("current_value") or 0.0)
        w = max(0.01, float(kr.get("weight") or 1.0))
        denom = tv - sv
        if abs(denom) < 1e-9:
            pct = 100.0 if cv >= tv else 0.0
        else:
            pct = max(0.0, min(100.0, ((cv - sv) / denom) * 100.0))
        total_w += w
        weighted_sum += pct * w
        enriched_krs.append({**kr, "progress_pct": round(pct, 1)})
    overall = round(weighted_sum / total_w, 1) if total_w > 0 else 0.0
    return {**okr, "key_results": enriched_krs, "progress_pct": overall}


def _render_heatmap_svg(habits: list[dict[str, Any]], today_d: date) -> str:
    # 12 weeks (84 days ending this week's Sunday or today)
    totals: dict[str, int] = {}
    for h in habits:
        if h.get("archived"):
            continue
        for ds, cnt in (h.get("checkins") or {}).items():
            if int(cnt) > 0:
                totals[ds] = totals.get(ds, 0) + int(cnt)

    weeks = 12
    end_sunday = today_d + timedelta(days=(6 - today_d.weekday()))
    start_day = end_sunday - timedelta(days=weeks * 7 - 1)
    cell, gap = 16, 4
    pad_l, pad_t = 32, 30
    svg_w = pad_l + weeks * (cell + gap) + 24
    svg_h = pad_t + 7 * (cell + gap) + 22
    colors = ["var(--color-bg-muted)", "#bbf7d0", "#4ade80", "#16a34a", "#15803d"]
    weekdays = ["一", "二", "三", "四", "五", "六", "日"]

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{svg_w}" height="{svg_h}" viewBox="0 0 {svg_w} {svg_h}">',
        '<rect width="100%" height="100%" fill="var(--color-bg)" rx="8"/>',
        f'<text x="12" y="20" font-size="12" font-weight="700" fill="var(--color-text)">近 12 周习惯打卡热力图</text>',
    ]
    for wd in range(7):
        parts.append(f'<text x="12" y="{pad_t + wd * (cell + gap) + 12}" font-size="10" fill="var(--color-text-muted)">{weekdays[wd]}</text>')

    cur = start_day
    for w in range(weeks):
        for r in range(7):
            ds = cur.isoformat()
            cnt = totals.get(ds, 0)
            cidx = 0 if cnt <= 0 else (1 if cnt == 1 else (2 if cnt == 2 else (3 if cnt <= 4 else 4)))
            x = pad_l + w * (cell + gap)
            y = pad_t + r * (cell + gap)
            stroke = "var(--color-primary)" if cur == today_d else "var(--color-border)"
            sw = "1.6" if cur == today_d else "0.8"
            parts.append(
                f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" rx="3" fill="{colors[cidx]}" stroke="{stroke}" stroke-width="{sw}">'
                f'<title>{html.escape(ds)}: {cnt} 次打卡</title></rect>'
            )
            cur += timedelta(days=1)

    parts.append("</svg>")
    return "".join(parts)


def register(ctx: PluginContext) -> None:
    router = ctx.create_router()

    @router.get("/state")
    def get_state(q: str = "", frequency: str = ""):
        today_d = now_dt(ctx.settings.tz).date()
        state = _load_state(ctx)
        all_habits = state["habits"]
        habits = [_compute_habit_stats(h, today_d) for h in all_habits]
        okrs = [_enrich_okr(o) for o in state["okrs"]]
        kw = q.strip().lower()
        freq = frequency.strip()
        if freq:
            habits = [h for h in habits if h.get("frequency") == freq]
        if kw:
            habits = [
                h
                for h in habits
                if kw in (h.get("title") or "").lower() or kw in (h.get("category") or "").lower()
            ]
            okrs = [
                o
                for o in okrs
                if kw in (o.get("title") or "").lower()
                or kw in (o.get("cycle") or "").lower()
                or any(kw in (kr.get("title") or "").lower() for kr in (o.get("key_results") or []))
            ]
        return ok_response(
            {
                "today": today_d.isoformat(),
                "default_cycle": ctx.config.get("default_cycle", "2026-Q4"),
                "default_review_target": ctx.config.get("default_review_target", "record"),
                "habits": habits,
                "okrs": okrs,
                "heatmap_svg": _render_heatmap_svg(all_habits, today_d),
            }
        )

    @router.get("/heatmap")
    def get_heatmap():
        today_d = now_dt(ctx.settings.tz).date()
        state = _load_state(ctx)
        return ok_response({"svg": _render_heatmap_svg(state["habits"], today_d)})

    @router.post("/habits")
    def create_habit(body: HabitCreate):
        today_d = now_dt(ctx.settings.tz).date()
        ts = now_iso(ctx.settings.tz)
        item = {
            "id": str(uuid.uuid4())[:10],
            "title": body.title.strip(),
            "frequency": body.frequency,
            "target_per_week": body.target_per_week,
            "category": body.category.strip() or "个人提升",
            "project_id": body.project_id,
            "archived": False,
            "checkins": {},
            "created_at": ts,
            "updated_at": ts,
        }
        with _LOCK:
            state = _load_state(ctx)
            state["habits"].insert(0, item)
            _save_state(ctx, state)
        return ok_response(_compute_habit_stats(item, today_d))

    @router.patch("/habits/{habit_id}")
    def update_habit(habit_id: str, body: HabitUpdate):
        today_d = now_dt(ctx.settings.tz).date()
        with _LOCK:
            state = _load_state(ctx)
            h = next((x for x in state["habits"] if x["id"] == habit_id), None)
            if not h:
                raise AppError("E-2001", "习惯条目不存在", status_code=404)
            for k, v in body.model_dump(exclude_none=True).items():
                h[k] = v.strip() if isinstance(v, str) else v
            h["updated_at"] = now_iso(ctx.settings.tz)
            _save_state(ctx, state)
            return ok_response(_compute_habit_stats(h, today_d))

    @router.delete("/habits/{habit_id}")
    def delete_habit(habit_id: str):
        with _LOCK:
            state = _load_state(ctx)
            before = len(state["habits"])
            state["habits"] = [x for x in state["habits"] if x["id"] != habit_id]
            if len(state["habits"]) == before:
                raise AppError("E-2001", "习惯条目不存在", status_code=404)
            _save_state(ctx, state)
        return ok_response({"deleted": habit_id})

    @router.post("/habits/batch")
    def batch_habits(body: HabitBatchRequest):
        today_d = now_dt(ctx.settings.tz).date()
        target_date = body.date.strip() or today_d.isoformat()
        target_ids = {x.strip() for x in body.ids if str(x).strip()}
        if not target_ids:
            raise AppError("E-3001", "请选择至少一个习惯条目", status_code=400)
        ts = now_iso(ctx.settings.tz)
        affected_ids: list[str] = []
        with _LOCK:
            state = _load_state(ctx)
            if body.action == "delete":
                kept = []
                for h in state["habits"]:
                    if h["id"] in target_ids:
                        affected_ids.append(h["id"])
                    else:
                        kept.append(h)
                state["habits"] = kept
            else:
                for h in state["habits"]:
                    if h["id"] not in target_ids:
                        continue
                    checkins = h.setdefault("checkins", {})
                    next_val = max(0, int(checkins.get(target_date, 0)) + body.delta)
                    if next_val == 0:
                        checkins.pop(target_date, None)
                    else:
                        checkins[target_date] = next_val
                    h["updated_at"] = ts
                    affected_ids.append(h["id"])
            if affected_ids:
                _save_state(ctx, state)
        return ok_response({"action": body.action, "affected": len(affected_ids), "ids": affected_ids})

    @router.post("/habits/{habit_id}/checkin")
    def checkin_habit(habit_id: str, body: CheckinRequest):
        today_d = now_dt(ctx.settings.tz).date()
        target_date = body.date.strip() or today_d.isoformat()
        with _LOCK:
            state = _load_state(ctx)
            h = next((x for x in state["habits"] if x["id"] == habit_id), None)
            if not h:
                raise AppError("E-2001", "习惯条目不存在", status_code=404)
            checkins = h.setdefault("checkins", {})
            next_val = max(0, int(checkins.get(target_date, 0)) + body.delta)
            if next_val == 0:
                checkins.pop(target_date, None)
            else:
                checkins[target_date] = next_val
            h["updated_at"] = now_iso(ctx.settings.tz)
            _save_state(ctx, state)
            return ok_response(_compute_habit_stats(h, today_d))

    @router.post("/okrs")
    def create_okr(body: OkrCreate):
        ts = now_iso(ctx.settings.tz)
        krs = []
        for kr in body.key_results:
            d = kr.model_dump()
            d["id"] = d.get("id") or str(uuid.uuid4())[:8]
            d["title"] = str(d.get("title") or "").strip()
            d["unit"] = str(d.get("unit") or "%").strip() or "%"
            krs.append(d)
        cycle_val = (body.timeframe or body.cycle).strip()
        item = {
            "id": str(uuid.uuid4())[:10],
            "cycle": cycle_val,
            "timeframe": cycle_val,
            "title": body.title.strip(),
            "project_id": body.project_id,
            "owner": body.owner.strip() or "我",
            "key_results": krs,
            "created_at": ts,
            "updated_at": ts,
        }
        with _LOCK:
            state = _load_state(ctx)
            state["okrs"].insert(0, item)
            _save_state(ctx, state)
        return ok_response(_enrich_okr(item))

    @router.patch("/okrs/{okr_id}")
    def update_okr(okr_id: str, body: OkrUpdate):
        with _LOCK:
            state = _load_state(ctx)
            o = next((x for x in state["okrs"] if x["id"] == okr_id), None)
            if not o:
                raise AppError("E-2001", "OKR 目标不存在", status_code=404)
            data = body.model_dump(exclude_none=True)
            if "key_results" in data:
                prev_map = {str(k.get("id") or ""): k for k in (o.get("key_results") or [])}
                krs = []
                for kr in data["key_results"]:
                    kr_id = str(kr.get("id") or "").strip() or str(uuid.uuid4())[:8]
                    prev_kr = prev_map.get(kr_id, {})
                    merged_kr = {
                        **prev_kr,
                        **kr,
                        "id": kr_id,
                        "title": str(kr.get("title") or prev_kr.get("title") or "").strip(),
                        "unit": str(kr.get("unit") if kr.get("unit") is not None else (prev_kr.get("unit") or "%")).strip() or "%",
                    }
                    krs.append(merged_kr)
                o["key_results"] = krs
                del data["key_results"]
            if "timeframe" in data:
                tf = str(data.pop("timeframe")).strip()
                if tf:
                    o["cycle"] = tf
                    o["timeframe"] = tf
            if "cycle" in data:
                cy = str(data.pop("cycle")).strip()
                if cy:
                    o["cycle"] = cy
                    o["timeframe"] = cy
            for k, v in data.items():
                o[k] = v.strip() if isinstance(v, str) else v
            o["updated_at"] = now_iso(ctx.settings.tz)
            _save_state(ctx, state)
            return ok_response(_enrich_okr(o))

    @router.post("/okrs/batch")
    def batch_okrs(body: OkrBatchRequest):
        target_ids = {x.strip() for x in body.ids if str(x).strip()}
        if not target_ids:
            raise AppError("E-3001", "请选择至少一个 OKR 目标", status_code=400)
        affected_ids: list[str] = []
        with _LOCK:
            state = _load_state(ctx)
            kept = []
            for o in state["okrs"]:
                if o["id"] in target_ids:
                    affected_ids.append(o["id"])
                else:
                    kept.append(o)
            state["okrs"] = kept
            if affected_ids:
                _save_state(ctx, state)
        return ok_response({"action": body.action, "affected": len(affected_ids), "ids": affected_ids})

    @router.delete("/okrs/{okr_id}")
    def delete_okr(okr_id: str):
        with _LOCK:
            state = _load_state(ctx)
            before = len(state["okrs"])
            state["okrs"] = [x for x in state["okrs"] if x["id"] != okr_id]
            if len(state["okrs"]) == before:
                raise AppError("E-2001", "OKR 目标不存在", status_code=404)
            _save_state(ctx, state)
        return ok_response({"deleted": okr_id})

    @router.post("/okrs/{okr_id}/to-task")
    def kr_to_task(okr_id: str, body: KrToTaskRequest):
        state = _load_state(ctx)
        o = next((x for x in state["okrs"] if x["id"] == okr_id), None)
        if not o:
            raise AppError("E-2001", "OKR 目标不存在", status_code=404)
        kr = next((k for k in o.get("key_results", []) if k.get("id") == body.kr_id), None)
        if not kr:
            raise AppError("E-2001", "关键结果 KR 不存在", status_code=404)
        created = ctx.tasks.create_task(
            TaskCreate(
                title=f"[OKR·{o['cycle']}] {kr['title']}",
                description=f"关联目标：{o['title']}\n当前进度：{kr['current_value']}/{kr['target_value']} {kr.get('unit', '')}",
                project_id=o.get("project_id") or None,
                priority=body.priority,
                due_date=body.due_date,
            )
        )
        return ok_response({"task": created})

    @router.post("/export-review")
    def export_review(body: ExportReviewRequest):
        today_d = now_dt(ctx.settings.tz).date()
        state = _load_state(ctx)
        habits = [_compute_habit_stats(h, today_d) for h in state["habits"] if not h.get("archived")]
        okrs = [_enrich_okr(o) for o in state["okrs"] if not body.cycle or o.get("cycle") == body.cycle]
        cycle_label = body.cycle or today_str(ctx.settings.tz)

        lines = [f"## 🎯 习惯打卡与 OKR 复盘（{cycle_label}）", "", "### 一、核心习惯表现"]
        if not habits:
            lines.append("- 暂无在用习惯条目")
        for h in habits:
            lines.append(
                f"- **{h['title']}**（{h['category']}）：当前连续 {h['current_streak']} 天 · 本周完成 {h['week_days_done']}/{h['target_per_week']} 天 · 累计 {h['total_days']} 天"
            )
        lines.extend(["", "### 二、OKR 目标推进"])
        if not okrs:
            lines.append("- 暂无周期 OKR 记录")
        for o in okrs:
            lines.append(f"- **[{o['cycle']}] {o['title']}** — 综合达成率 **{o['progress_pct']}%**")
            for kr in o.get("key_results", []):
                lines.append(
                    f"  - KR: {kr['title']} ({kr['current_value']}/{kr['target_value']} {kr.get('unit', '')} · {kr['progress_pct']}% · {kr.get('status', 'on_track')})"
                )

        content = "\n".join(lines)
        title = f"习惯与OKR复盘 - {cycle_label}"
        if body.target == "knowledge":
            created = ctx.knowledge.create_article(
                KnowledgeCreate(type="article", title=title, content=content, tags=["OKR复盘", "习惯追踪"])
            )
            return ok_response({"entity_type": "knowledge", "entity_id": created["id"], "title": created["title"]})

        created = ctx.records.create_record(
            RecordCreate(type="note", title=title, content=content, tags=["OKR复盘", "习惯追踪"], status="active", source="manual")
        )
        return ok_response({"entity_type": "record", "entity_id": created["id"], "title": created["title"]})

    ctx.include_router(router)
