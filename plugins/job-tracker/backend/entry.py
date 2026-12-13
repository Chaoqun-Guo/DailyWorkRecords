"""Job search & interview pipeline tracker plugin."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.record import RecordCreate
from app.schemas.task import TaskCreate
from app.plugins.sdk import parse_json_object
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso, today_str

STAGES: tuple[dict[str, str], ...] = (
    {"id": "wishlist", "label": "意向收藏", "group": "active"},
    {"id": "applied", "label": "已投递", "group": "active"},
    {"id": "screening", "label": "初筛/笔试", "group": "active"},
    {"id": "interview_1", "label": "一面", "group": "interview"},
    {"id": "interview_2", "label": "复试/终面", "group": "interview"},
    {"id": "hr_interview", "label": "HR面/谈薪", "group": "interview"},
    {"id": "offer", "label": "已获 Offer", "group": "offer"},
    {"id": "rejected", "label": "未通过", "group": "closed"},
    {"id": "withdrawn", "label": "已放弃", "group": "closed"},
)
STAGE_MAP = {s["id"]: s["label"] for s in STAGES}
ACTIVE_STAGE_IDS = {"wishlist", "applied", "screening", "interview_1", "interview_2", "hr_interview"}
INTERVIEW_STAGE_IDS = {"interview_1", "interview_2", "hr_interview", "offer"}

StageId = Literal[
    "wishlist",
    "applied",
    "screening",
    "interview_1",
    "interview_2",
    "hr_interview",
    "offer",
    "rejected",
    "withdrawn",
]
PriorityLevel = Literal["high", "medium", "low"]
EventResult = Literal["pending", "passed", "failed"]

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ApplicationCreateRequest(BaseModel):
    company: str = Field(..., min_length=1, max_length=120)
    role: str = Field(..., min_length=1, max_length=120)
    stage: StageId = "applied"
    priority: PriorityLevel = "medium"
    channel: str = Field(default="", max_length=60)
    city: str = Field(default="", max_length=60)
    salary_range: str = Field(default="", max_length=60)
    job_url: str = Field(default="", max_length=500)
    applied_date: str | None = None
    next_action: str = Field(default="", max_length=160)
    next_date: str | None = None
    notes: str = Field(default="", max_length=4000)
    create_task: bool = False


class ApplicationUpdateRequest(BaseModel):
    company: str | None = Field(default=None, min_length=1, max_length=120)
    role: str | None = Field(default=None, min_length=1, max_length=120)
    stage: StageId | None = None
    priority: PriorityLevel | None = None
    channel: str | None = Field(default=None, max_length=60)
    city: str | None = Field(default=None, max_length=60)
    salary_range: str | None = Field(default=None, max_length=60)
    job_url: str | None = Field(default=None, max_length=500)
    applied_date: str | None = None
    next_action: str | None = Field(default=None, max_length=160)
    next_date: str | None = None
    notes: str | None = Field(default=None, max_length=4000)


class StageTransitionRequest(BaseModel):
    stage: StageId
    note: str = Field(default="", max_length=500)


class ApplicationBatchRequest(BaseModel):
    action: Literal["stage", "delete"]
    job_ids: list[str] = Field(default_factory=list)
    stage: StageId | None = None


class ProcessEventCreateRequest(BaseModel):
    stage: StageId | None = None
    round_name: str = Field(default="", max_length=100)
    event_date: str | None = None
    result: EventResult = "pending"
    questions: str = Field(default="", max_length=4000)
    reflection: str = Field(default="", max_length=4000)
    update_stage: bool = True
    save_as_record: bool = False
    create_next_task: bool = False
    next_action: str = Field(default="", max_length=160)
    next_date: str | None = None


def _store_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "applications.json"


def _load_apps(ctx: PluginContext) -> list[dict[str, Any]]:
    path = _store_path(ctx)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
    except Exception:
        return []


def _save_apps(ctx: PluginContext, items: list[dict[str, Any]]) -> None:
    atomic_write_text(
        _store_path(ctx),
        json.dumps(items, ensure_ascii=False, indent=2),
    )


def _find_app(items: list[dict[str, Any]], job_id: str) -> tuple[int, dict[str, Any]]:
    for idx, item in enumerate(items):
        if item.get("job_id") == job_id:
            return idx, item
    raise AppError("E-2001", "求职投递记录不存在", status_code=404, detail=job_id)


def _validate_url(url: str) -> str:
    clean = (url or "").strip()
    if not clean:
        return ""
    parsed = urlparse(clean)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise AppError("E-3001", "职位链接必须以 http:// 或 https:// 开头", status_code=400)
    return clean


def _validate_date(val: str | None, field_name: str) -> str:
    clean = (val or "").strip()
    if not clean:
        return ""
    if not _DATE_RE.match(clean):
        raise AppError("E-3001", f"{field_name} 必须为 YYYY-MM-DD 格式", status_code=400)
    return clean


def _compute_stats(items: list[dict[str, Any]]) -> dict[str, Any]:
    stage_counts = {s["id"]: 0 for s in STAGES}
    active_count = 0
    interview_reached = 0
    offer_count = 0

    for item in items:
        st = str(item.get("stage") or "applied")
        if st in stage_counts:
            stage_counts[st] += 1
        if st in ACTIVE_STAGE_IDS:
            active_count += 1
        if st == "offer":
            offer_count += 1
        reached = st in INTERVIEW_STAGE_IDS or any(
            ev.get("stage") in INTERVIEW_STAGE_IDS for ev in (item.get("timeline") or [])
        )
        if reached:
            interview_reached += 1

    total = len(items)
    interview_rate = round((interview_reached / total) * 100, 1) if total else 0.0
    in_interview_now = (
        stage_counts["interview_1"]
        + stage_counts["interview_2"]
        + stage_counts["hr_interview"]
    )
    return {
        "total": total,
        "active_count": active_count,
        "in_interview_count": in_interview_now,
        "interview_reached_count": interview_reached,
        "offer_count": offer_count,
        "interview_rate": interview_rate,
        "stage_counts": stage_counts,
    }


def _create_follow_up_task(
    ctx: PluginContext,
    company: str,
    role: str,
    next_action: str,
    next_date: str,
    priority: str,
) -> dict[str, Any]:
    task_prio = "P1" if priority == "high" else ("P3" if priority == "low" else "P2")
    action_label = next_action.strip() or "跟进面试/投递进展"
    return ctx.tasks.create_task(
        TaskCreate(
            title=f"[求职] {company} · {role} - {action_label}",
            description=f"公司：{company}\n岗位：{role}\n待办：{action_label}",
            priority=task_prio,
            due_date=next_date or None,
        )
    )


def _export_event_to_record(
    ctx: PluginContext,
    app_item: dict[str, Any],
    ev: dict[str, Any],
) -> dict[str, Any]:
    company = app_item.get("company", "")
    role = app_item.get("role", "")
    stage_label = STAGE_MAP.get(str(ev.get("stage") or ""), str(ev.get("stage") or ""))
    round_title = ev.get("round_name") or stage_label
    ev_date = ev.get("event_date") or today_str(ctx.settings.tz)

    lines = [
        f"- **公司**: {company}",
        f"- **岗位**: {role}",
        f"- **进程阶段**: {stage_label} ({round_title})",
        f"- **进程日期**: {ev_date}",
        f"- **当前结果**: {ev.get('result', 'pending')}",
    ]
    if app_item.get("salary_range"):
        lines.append(f"- **薪资范围**: {app_item['salary_range']}")

    parts = ["## 求职进程概览\n\n" + "\n".join(lines)]
    if ev.get("questions"):
        parts.append(f"## 考察题目与交流内容\n\n{ev['questions']}")
    if ev.get("reflection"):
        parts.append(f"## 复盘总结与改进\n\n{ev['reflection']}")

    return ctx.records.create_record(
        RecordCreate(
            title=f"[面经] {company} - {role} ({round_title})",
            content="\n\n".join(parts),
            type="meeting",
            record_date=ev_date if _DATE_RE.match(ev_date) else today_str(ctx.settings.tz),
            tags=["求职", company, str(ev.get("stage") or "interview")],
            source="manual",
        )
    )


def _offline_ai_review(app_item: dict[str, Any], knowledge_titles: list[str]) -> dict[str, Any]:
    stage_label = STAGE_MAP.get(str(app_item.get("stage") or ""), "推进中")
    company = app_item.get("company", "")
    role = app_item.get("role", "")
    checklist = [
        f"围绕「{role}」岗位核心要求整理 2 个代表性项目 STAR 案例（背景、难点、量化结果）",
        f"针对「{company}」业务场景提前准备 2-3 个反问问题，体现岗位匹配度",
        "复盘最近一轮面经中的薄弱知识点，在知识库补充标准答案卡片",
    ]
    if knowledge_titles:
        checklist.append(f"优先复习系统知识库关联笔记：{', '.join(knowledge_titles[:3])}")
    return {
        "focus_areas": [
            f"当前阶段（{stage_label}）核心考察点梳理",
            "过往项目架构决策与线上故障排查案例复述",
            "期望薪资区间与到岗时间沟通口径对齐",
        ],
        "checklist": checklist,
        "suggested_questions": [
            f"「{role}」团队目前最核心的技术挑战与半年业务规划是什么？",
            "入职前三个月对这个岗位的核心交付期待有哪些？",
        ],
        "ai_used": False,
        "message": "AI 未配置或不可用，已生成本地结构化面试备战清单",
    }


def register(ctx: PluginContext) -> None:
    """Mount job-tracker endpoints under /api/v1/plugins/job-tracker."""
    router = ctx.create_router()

    @router.get("/applications")
    def list_applications(
        stage: str = Query(default=""),
        q: str = Query(default=""),
    ) -> dict[str, Any]:
        all_items = _load_apps(ctx)
        stats = _compute_stats(all_items)
        st_filter = stage.strip()
        kw = q.strip().lower()

        filtered: list[dict[str, Any]] = []
        for item in all_items:
            if st_filter and item.get("stage") != st_filter:
                continue
            if kw:
                hay = " ".join(
                    [
                        str(item.get("company") or ""),
                        str(item.get("role") or ""),
                        str(item.get("city") or ""),
                        str(item.get("channel") or ""),
                        str(item.get("notes") or ""),
                    ]
                ).lower()
                if kw not in hay:
                    continue
            filtered.append(item)

        return {
            "code": 0,
            "message": "ok",
            "data": {
                "items": filtered,
                "total": len(filtered),
                "stages": list(STAGES),
                "stats": stats,
                "config": {
                    "target_role": str(ctx.config.get("target_role", "") or ""),
                    "default_view": str(ctx.config.get("default_view", "board") or "board"),
                    "auto_create_task": bool(ctx.config.get("auto_create_task", True)),
                },
            },
        }

    @router.post("/applications/batch")
    def batch_applications(body: ApplicationBatchRequest) -> dict[str, Any]:
        clean_ids: list[str] = []
        seen: set[str] = set()
        for raw_id in body.job_ids:
            jid = str(raw_id or "").strip()
            if jid and jid not in seen:
                seen.add(jid)
                clean_ids.append(jid)
        if not clean_ids:
            raise AppError("E-3001", "请选择至少一条求职投递记录", status_code=400)

        target_set = set(clean_ids)
        items = _load_apps(ctx)
        ts = now_iso(ctx.settings.tz)
        today = today_str(ctx.settings.tz)
        affected = 0

        if body.action == "stage":
            if body.stage is None:
                raise AppError("E-3001", "批量变更阶段必须指定目标阶段 stage", status_code=400)
            target_stage = body.stage
            for idx, existing in enumerate(items):
                if existing.get("job_id") not in target_set:
                    continue
                affected += 1
                old_stage = existing.get("stage")
                timeline = list(existing.get("timeline") or [])
                if target_stage != old_stage:
                    timeline.insert(
                        0,
                        {
                            "event_id": str(uuid.uuid4()),
                            "stage": target_stage,
                            "round_name": f"阶段批量变更 → {STAGE_MAP.get(target_stage, target_stage)}",
                            "event_date": today,
                            "result": "passed" if target_stage == "offer" else ("failed" if target_stage == "rejected" else "pending"),
                            "questions": "",
                            "reflection": "",
                            "record_id": "",
                            "created_at": ts,
                        },
                    )
                items[idx] = {
                    **existing,
                    "stage": target_stage,
                    "timeline": timeline,
                    "updated_at": ts,
                }
            if affected > 0:
                _save_apps(ctx, items)
            return {
                "code": 0,
                "message": f"已批量更新 {affected} 条投递阶段为「{STAGE_MAP.get(target_stage, target_stage)}」",
                "data": {"action": body.action, "affected": affected, "stats": _compute_stats(items)},
            }

        remaining = [item for item in items if item.get("job_id") not in target_set]
        affected = len(items) - len(remaining)
        if affected > 0:
            _save_apps(ctx, remaining)
        return {
            "code": 0,
            "message": f"已批量删除 {affected} 条求职记录",
            "data": {"action": body.action, "affected": affected, "stats": _compute_stats(remaining)},
        }

    @router.get("/applications/{job_id}")
    def get_application(job_id: str) -> dict[str, Any]:
        items = _load_apps(ctx)
        _, item = _find_app(items, job_id)
        return {"code": 0, "message": "ok", "data": item}

    @router.post("/applications", status_code=201)
    def create_application(body: ApplicationCreateRequest) -> dict[str, Any]:
        company = body.company.strip()
        role = body.role.strip()
        if not company or not role:
            raise AppError("E-3001", "公司名称和应聘岗位不能为空", status_code=400)

        job_url = _validate_url(body.job_url)
        applied_date = _validate_date(body.applied_date, "投递日期") or today_str(ctx.settings.tz)
        next_date = _validate_date(body.next_date, "下轮跟进日期")
        ts = now_iso(ctx.settings.tz)

        linked_task_id = ""
        if body.create_task and (next_date or body.next_action.strip()):
            task = _create_follow_up_task(
                ctx, company, role, body.next_action, next_date, body.priority
            )
            linked_task_id = task["id"]

        init_event = {
            "event_id": str(uuid.uuid4()),
            "stage": body.stage,
            "round_name": STAGE_MAP.get(body.stage, body.stage),
            "event_date": applied_date,
            "result": "passed" if body.stage == "offer" else ("failed" if body.stage == "rejected" else "pending"),
            "questions": "",
            "reflection": body.notes.strip(),
            "record_id": "",
            "created_at": ts,
        }

        entry = {
            "job_id": str(uuid.uuid4()),
            "company": company,
            "role": role,
            "stage": body.stage,
            "priority": body.priority,
            "channel": body.channel.strip(),
            "city": body.city.strip(),
            "salary_range": body.salary_range.strip(),
            "job_url": job_url,
            "applied_date": applied_date,
            "next_action": body.next_action.strip(),
            "next_date": next_date,
            "linked_task_id": linked_task_id,
            "notes": body.notes.strip(),
            "timeline": [init_event],
            "created_at": ts,
            "updated_at": ts,
        }

        items = _load_apps(ctx)
        items.insert(0, entry)
        _save_apps(ctx, items)

        return {
            "code": 0,
            "message": "求职投递已创建",
            "data": {"application": entry, "stats": _compute_stats(items)},
        }

    @router.put("/applications/{job_id}")
    def update_application(job_id: str, body: ApplicationUpdateRequest) -> dict[str, Any]:
        items = _load_apps(ctx)
        idx, existing = _find_app(items, job_id)
        ts = now_iso(ctx.settings.tz)

        company = body.company.strip() if body.company is not None else existing["company"]
        role = body.role.strip() if body.role is not None else existing["role"]
        if not company or not role:
            raise AppError("E-3001", "公司名称和应聘岗位不能为空", status_code=400)

        new_stage = body.stage if body.stage is not None else existing["stage"]
        timeline = list(existing.get("timeline") or [])
        if new_stage != existing["stage"]:
            timeline.insert(
                0,
                {
                    "event_id": str(uuid.uuid4()),
                    "stage": new_stage,
                    "round_name": f"阶段推进 → {STAGE_MAP.get(new_stage, new_stage)}",
                    "event_date": today_str(ctx.settings.tz),
                    "result": "passed" if new_stage == "offer" else ("failed" if new_stage == "rejected" else "pending"),
                    "questions": "",
                    "reflection": "",
                    "record_id": "",
                    "created_at": ts,
                },
            )

        updated = {
            **existing,
            "company": company,
            "role": role,
            "stage": new_stage,
            "priority": body.priority if body.priority is not None else existing["priority"],
            "channel": body.channel.strip() if body.channel is not None else existing.get("channel", ""),
            "city": body.city.strip() if body.city is not None else existing.get("city", ""),
            "salary_range": body.salary_range.strip() if body.salary_range is not None else existing.get("salary_range", ""),
            "job_url": _validate_url(body.job_url) if body.job_url is not None else existing.get("job_url", ""),
            "applied_date": _validate_date(body.applied_date, "投递日期") if body.applied_date is not None else existing.get("applied_date", ""),
            "next_action": body.next_action.strip() if body.next_action is not None else existing.get("next_action", ""),
            "next_date": _validate_date(body.next_date, "下轮跟进日期") if body.next_date is not None else existing.get("next_date", ""),
            "notes": body.notes.strip() if body.notes is not None else existing.get("notes", ""),
            "timeline": timeline,
            "updated_at": ts,
        }
        items[idx] = updated
        _save_apps(ctx, items)

        return {
            "code": 0,
            "message": "求职信息已更新",
            "data": {"application": updated, "stats": _compute_stats(items)},
        }

    @router.patch("/applications/{job_id}/stage")
    def transition_stage(job_id: str, body: StageTransitionRequest) -> dict[str, Any]:
        items = _load_apps(ctx)
        idx, existing = _find_app(items, job_id)
        ts = now_iso(ctx.settings.tz)

        old_stage = existing.get("stage")
        timeline = list(existing.get("timeline") or [])
        if body.stage != old_stage or body.note.strip():
            timeline.insert(
                0,
                {
                    "event_id": str(uuid.uuid4()),
                    "stage": body.stage,
                    "round_name": f"阶段变更 → {STAGE_MAP.get(body.stage, body.stage)}",
                    "event_date": today_str(ctx.settings.tz),
                    "result": "passed" if body.stage == "offer" else ("failed" if body.stage == "rejected" else "pending"),
                    "questions": "",
                    "reflection": body.note.strip(),
                    "record_id": "",
                    "created_at": ts,
                },
            )

        updated = {
            **existing,
            "stage": body.stage,
            "timeline": timeline,
            "updated_at": ts,
        }
        items[idx] = updated
        _save_apps(ctx, items)
        return {
            "code": 0,
            "message": f"状态已更新为「{STAGE_MAP.get(body.stage, body.stage)}」",
            "data": {"application": updated, "stats": _compute_stats(items)},
        }

    @router.post("/applications/{job_id}/events", status_code=201)
    def add_process_event(job_id: str, body: ProcessEventCreateRequest) -> dict[str, Any]:
        items = _load_apps(ctx)
        idx, existing = _find_app(items, job_id)
        ts = now_iso(ctx.settings.tz)

        ev_stage = body.stage or existing["stage"]
        ev_date = _validate_date(body.event_date, "进程日期") or today_str(ctx.settings.tz)
        round_name = body.round_name.strip() or STAGE_MAP.get(ev_stage, ev_stage)

        ev: dict[str, Any] = {
            "event_id": str(uuid.uuid4()),
            "stage": ev_stage,
            "round_name": round_name,
            "event_date": ev_date,
            "result": body.result,
            "questions": body.questions.strip(),
            "reflection": body.reflection.strip(),
            "record_id": "",
            "created_at": ts,
        }

        if body.save_as_record:
            rec = _export_event_to_record(ctx, existing, ev)
            ev["record_id"] = rec["id"]

        next_action = body.next_action.strip() if body.next_action else existing.get("next_action", "")
        next_date = _validate_date(body.next_date, "下轮跟进日期") if body.next_date else existing.get("next_date", "")
        linked_task_id = existing.get("linked_task_id", "")
        if body.create_next_task and (next_date or next_action):
            task = _create_follow_up_task(
                ctx,
                existing["company"],
                existing["role"],
                next_action,
                next_date,
                existing.get("priority", "medium"),
            )
            linked_task_id = task["id"]

        timeline = [ev, *list(existing.get("timeline") or [])]
        new_stage = ev_stage if body.update_stage else existing["stage"]
        updated = {
            **existing,
            "stage": new_stage,
            "next_action": next_action,
            "next_date": next_date,
            "linked_task_id": linked_task_id,
            "timeline": timeline,
            "updated_at": ts,
        }
        items[idx] = updated
        _save_apps(ctx, items)

        return {
            "code": 0,
            "message": "进程动态已记录" + ("并沉淀为工作记录" if ev["record_id"] else ""),
            "data": {"application": updated, "event": ev, "stats": _compute_stats(items)},
        }

    @router.post("/applications/{job_id}/events/{event_id}/to-record")
    def convert_event_to_record(job_id: str, event_id: str) -> dict[str, Any]:
        items = _load_apps(ctx)
        idx, existing = _find_app(items, job_id)
        timeline = list(existing.get("timeline") or [])
        target_idx = next((i for i, e in enumerate(timeline) if e.get("event_id") == event_id), None)
        if target_idx is None:
            raise AppError("E-2001", "进程节点不存在", status_code=404, detail=event_id)

        ev = dict(timeline[target_idx])
        rec = _export_event_to_record(ctx, existing, ev)
        ev["record_id"] = rec["id"]
        timeline[target_idx] = ev
        existing = {**existing, "timeline": timeline, "updated_at": now_iso(ctx.settings.tz)}
        items[idx] = existing
        _save_apps(ctx, items)
        return {
            "code": 0,
            "message": "已转存为工作记录",
            "data": {"record_id": rec["id"], "record_href": f"#/notes/{rec['id']}", "application": existing},
        }

    @router.delete("/applications/{job_id}/events/{event_id}")
    def delete_process_event(job_id: str, event_id: str) -> dict[str, Any]:
        items = _load_apps(ctx)
        idx, existing = _find_app(items, job_id)
        timeline = [e for e in (existing.get("timeline") or []) if e.get("event_id") != event_id]
        if len(timeline) == len(existing.get("timeline") or []):
            raise AppError("E-2001", "进程节点不存在", status_code=404, detail=event_id)
        updated = {**existing, "timeline": timeline, "updated_at": now_iso(ctx.settings.tz)}
        items[idx] = updated
        _save_apps(ctx, items)
        return {"code": 0, "message": "进程节点已删除", "data": {"application": updated}}

    @router.delete("/applications/{job_id}")
    def delete_application(job_id: str) -> dict[str, Any]:
        items = _load_apps(ctx)
        idx, _ = _find_app(items, job_id)
        items.pop(idx)
        _save_apps(ctx, items)
        return {
            "code": 0,
            "message": "求职记录已删除",
            "data": {"deleted": job_id, "stats": _compute_stats(items)},
        }

    @router.post("/applications/{job_id}/ai-review")
    def ai_interview_review(job_id: str) -> dict[str, Any]:
        items = _load_apps(ctx)
        _, existing = _find_app(items, job_id)

        try:
            k_rows, _ = ctx.knowledge.list_articles(page=1, page_size=12)
        except Exception:
            k_rows = []
        k_titles = [str(r.get("title") or "").strip() for r in k_rows if r.get("title")]

        fallback = _offline_ai_review(existing, k_titles)
        history_summary = "\n".join(
            f"- {e.get('event_date')} [{STAGE_MAP.get(str(e.get('stage')), '')}] {e.get('round_name')}: "
            f"问题={str(e.get('questions') or '')[:120]} 复盘={str(e.get('reflection') or '')[:120]}"
            for e in (existing.get("timeline") or [])[:6]
        )

        messages = [
            {
                "role": "system",
                "content": (
                    "你是资深技术求职教练。请根据求职者当前岗位进度与历史面经，返回严格 JSON："
                    '{"focus_areas":["要点1",...],"checklist":["行动1",...],"suggested_questions":["反问1",...]}。'
                    "要求简洁务实，中文输出。"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"公司：{existing['company']}\n岗位：{existing['role']}\n"
                    f"当前阶段：{STAGE_MAP.get(existing['stage'], existing['stage'])}\n"
                    f"岗位备注：{existing.get('notes', '')[:600]}\n"
                    f"过往进程：\n{history_summary or '暂无'}\n"
                    f"知识库已有主题：{', '.join(k_titles[:8]) or '暂无'}"
                ),
            },
        ]
        try:
            jt_max_tok = max(0, int(0 if ctx.config.get("ai_max_tokens", 0) in (None, "") else ctx.config.get("ai_max_tokens", 0)))
        except (TypeError, ValueError):
            jt_max_tok = 0
        res = ctx.llm.chat(
            messages,
            temperature=0.35,
            timeout=25.0,
            max_tokens=(jt_max_tok if jt_max_tok > 0 else None),
        )
        if res.get("available") and res.get("content"):
            parsed = parse_json_object(str(res["content"]))
            if parsed:
                return {
                    "code": 0,
                    "message": "DeepSeek 已生成面试备战建议",
                    "data": {
                        "focus_areas": [str(x) for x in (parsed.get("focus_areas") or fallback["focus_areas"])[:5]],
                        "checklist": [str(x) for x in (parsed.get("checklist") or fallback["checklist"])[:6]],
                        "suggested_questions": [str(x) for x in (parsed.get("suggested_questions") or fallback["suggested_questions"])[:4]],
                        "ai_used": True,
                        "message": "DeepSeek 已结合岗位进程与知识库给出建议",
                    },
                }

        return {"code": 0, "message": fallback["message"], "data": fallback}

    @router.get("/export-markdown")
    def export_markdown() -> Response:
        items = _load_apps(ctx)
        stats = _compute_stats(items)
        lines = [
            f"# 求职进程汇总报告 ({today_str(ctx.settings.tz)})",
            "",
            f"- 总投递数：{stats['total']} | 推进中：{stats['active_count']} | 面试阶段：{stats['in_interview_count']} | Offer：{stats['offer_count']} | 进面率：{stats['interview_rate']}%",
            "",
        ]
        for app in items:
            st_label = STAGE_MAP.get(app["stage"], app["stage"])
            lines.append(f"## {app['company']} · {app['role']} [{st_label}]")
            lines.append(
                f"- 投递日期：{app.get('applied_date') or '-'} | 渠道：{app.get('channel') or '-'} | 城市：{app.get('city') or '-'} | 薪资：{app.get('salary_range') or '-'}"
            )
            if app.get("next_action") or app.get("next_date"):
                lines.append(f"- 下步跟进：{app.get('next_date') or ''} {app.get('next_action') or ''}")
            for ev in app.get("timeline") or []:
                ev_st = STAGE_MAP.get(str(ev.get("stage")), str(ev.get("stage")))
                lines.append(f"  - [{ev.get('event_date')}] **{ev.get('round_name')}** ({ev_st}, {ev.get('result')})")
                if ev.get("questions"):
                    lines.append(f"    - 问题：{ev['questions']}")
                if ev.get("reflection"):
                    lines.append(f"    - 复盘：{ev['reflection']}")
            lines.append("")

        md_text = "\n".join(lines)
        return Response(
            content=md_text,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="job-tracker-summary.md"'},
        )

    ctx.include_router(router)
