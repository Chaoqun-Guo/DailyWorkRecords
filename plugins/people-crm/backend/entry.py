"""People & 1v1 CRM plugin backend: contacts, overdue follow-ups, interactions, commitment->task & prep brief."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Literal

from fastapi import Query
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.common import ok_response
from app.schemas.record import RecordCreate
from app.schemas.task import TaskCreate, TaskPriority
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_dt, now_iso

_LOCK = threading.RLock()


class ContactCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    role: str = Field(default="", max_length=100)
    relation: Literal["manager", "peer", "report", "client", "mentor", "other"] = "peer"
    contact_info: str = Field(default="", max_length=160)
    project_id: str | None = None
    followup_days: int = Field(default=14, ge=1, le=365)
    last_contact_date: str = Field(default="", pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    tags: list[str] = Field(default_factory=list)
    notes: str = ""


class ContactUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    role: str | None = Field(default=None, max_length=100)
    relation: Literal["manager", "peer", "report", "client", "mentor", "other"] | None = None
    contact_info: str | None = Field(default=None, max_length=160)
    project_id: str | None = None
    followup_days: int | None = Field(default=None, ge=1, le=365)
    last_contact_date: str | None = Field(default=None, pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    tags: list[str] | None = None
    notes: str | None = None


class InteractionCreate(BaseModel):
    date: str = Field(default="", pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    topic: str = Field(..., min_length=1, max_length=160)
    summary: str = Field(..., min_length=1)
    commitments: list[str] = Field(default_factory=list)
    sync_to_record: bool = False


class CommitmentToTaskRequest(BaseModel):
    commitment: str = Field(..., min_length=1, max_length=200)
    due_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    priority: TaskPriority = "P2"


class ContactBatchRequest(BaseModel):
    ids: list[str] = Field(..., min_length=1)
    action: Literal["delete"]


def _contacts_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "contacts.json"


def _load_contacts(ctx: PluginContext) -> list[dict[str, Any]]:
    p = _contacts_path(ctx)
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:
        return []


def _save_contacts(ctx: PluginContext, items: list[dict[str, Any]]) -> None:
    atomic_write_text(_contacts_path(ctx), json.dumps(items, ensure_ascii=False, indent=2))


def _enrich_contact(c: dict[str, Any], today_d: date) -> dict[str, Any]:
    last_str = str(c.get("last_contact_date") or "").strip()
    days_since: int | None = None
    is_overdue = False
    followup_days = int(c.get("followup_days") or 14)
    if last_str:
        try:
            d = date.fromisoformat(last_str)
            days_since = (today_d - d).days
            is_overdue = days_since > followup_days
        except ValueError:
            days_since = None
    else:
        is_overdue = True
    return {
        **c,
        "days_since_contact": days_since,
        "is_overdue": is_overdue,
        "interaction_count": len(c.get("interactions") or []),
    }


def register(ctx: PluginContext) -> None:
    router = ctx.create_router()

    @router.get("/contacts")
    def list_contacts(
        q: str = Query(default=""),
        relation: str = Query(default=""),
        overdue_only: bool = Query(default=False),
    ):
        today_d = now_dt(ctx.settings.tz).date()
        items = [_enrich_contact(c, today_d) for c in _load_contacts(ctx)]
        kw = q.strip().lower()
        if kw:
            items = [
                x
                for x in items
                if kw in x["name"].lower() or kw in (x.get("role") or "").lower() or kw in (x.get("notes") or "").lower()
            ]
        if relation:
            items = [x for x in items if x.get("relation") == relation]
        if overdue_only:
            items = [x for x in items if x["is_overdue"]]
        return ok_response(
            {
                "items": items,
                "total": len(items),
                "overdue_count": sum(1 for x in items if x["is_overdue"]),
            }
        )

    @router.post("/contacts")
    def create_contact(body: ContactCreate):
        today_d = now_dt(ctx.settings.tz).date()
        ts = now_iso(ctx.settings.tz)
        item = {
            "id": str(uuid.uuid4())[:10],
            "name": body.name.strip(),
            "role": body.role.strip(),
            "relation": body.relation,
            "contact_info": body.contact_info.strip(),
            "project_id": body.project_id,
            "followup_days": body.followup_days,
            "last_contact_date": body.last_contact_date.strip() or today_d.isoformat(),
            "tags": [t.strip() for t in body.tags if str(t).strip()],
            "notes": body.notes.strip(),
            "interactions": [],
            "created_at": ts,
            "updated_at": ts,
        }
        with _LOCK:
            items = _load_contacts(ctx)
            items.insert(0, item)
            _save_contacts(ctx, items)
        return ok_response(_enrich_contact(item, today_d))

    @router.patch("/contacts/{cid}")
    def update_contact(cid: str, body: ContactUpdate):
        today_d = now_dt(ctx.settings.tz).date()
        with _LOCK:
            items = _load_contacts(ctx)
            c = next((x for x in items if x["id"] == cid), None)
            if not c:
                raise AppError("E-2001", "联系人不存在", status_code=404)
            for k, v in body.model_dump(exclude_none=True).items():
                if k == "tags":
                    c[k] = [str(t).strip() for t in v if str(t).strip()]
                elif isinstance(v, str):
                    c[k] = v.strip()
                else:
                    c[k] = v
            c["updated_at"] = now_iso(ctx.settings.tz)
            _save_contacts(ctx, items)
            return ok_response(_enrich_contact(c, today_d))

    @router.post("/contacts/batch")
    def batch_contacts(body: ContactBatchRequest):
        target_ids = {x.strip() for x in body.ids if str(x).strip()}
        if not target_ids:
            raise AppError("E-3001", "请选择至少一个联系人", status_code=400)
        deleted_ids: list[str] = []
        with _LOCK:
            items = _load_contacts(ctx)
            kept = []
            for x in items:
                if x["id"] in target_ids:
                    deleted_ids.append(x["id"])
                else:
                    kept.append(x)
            if deleted_ids:
                _save_contacts(ctx, kept)
        return ok_response({"action": body.action, "affected": len(deleted_ids), "ids": deleted_ids})

    @router.delete("/contacts/{cid}")
    def delete_contact(cid: str):
        with _LOCK:
            items = _load_contacts(ctx)
            before = len(items)
            items = [x for x in items if x["id"] != cid]
            if len(items) == before:
                raise AppError("E-2001", "联系人不存在", status_code=404)
            _save_contacts(ctx, items)
        return ok_response({"deleted": cid})

    @router.post("/contacts/{cid}/interactions")
    def add_interaction(cid: str, body: InteractionCreate):
        today_d = now_dt(ctx.settings.tz).date()
        idate = body.date.strip() or today_d.isoformat()
        ts = now_iso(ctx.settings.tz)
        commitments = [x.strip() for x in body.commitments if str(x).strip()]

        with _LOCK:
            items = _load_contacts(ctx)
            c = next((x for x in items if x["id"] == cid), None)
            if not c:
                raise AppError("E-2001", "联系人不存在", status_code=404)

            sync_rec_id: str | None = None
            if body.sync_to_record:
                rec_lines = [
                    f"## 🤝 与「{c['name']}」1v1 沟通：{body.topic.strip()}",
                    "",
                    f"- **时间**：{idate}",
                    f"- **角色/关系**：{c.get('role') or c.get('relation')}",
                    "",
                    "### 沟通纪要",
                    body.summary.strip(),
                ]
                if commitments:
                    rec_lines.extend(["", "### 承诺与待跟进"])
                    rec_lines.extend(f"- [ ] {cm}" for cm in commitments)
                created_rec = ctx.records.create_record(
                    RecordCreate(
                        type="meeting",
                        title=f"1v1 - {c['name']}: {body.topic.strip()}",
                        content="\n".join(rec_lines),
                        project_id=c.get("project_id") or None,
                        tags=["1v1沟通", c["name"]],
                        record_date=idate,
                        status="active",
                        source="manual",
                    )
                )
                sync_rec_id = created_rec["id"]

            inter = {
                "id": str(uuid.uuid4())[:10],
                "date": idate,
                "topic": body.topic.strip(),
                "summary": body.summary.strip(),
                "commitments": commitments,
                "sync_record_id": sync_rec_id,
                "created_at": ts,
            }
            c.setdefault("interactions", []).insert(0, inter)
            if not c.get("last_contact_date") or idate >= str(c["last_contact_date"]):
                c["last_contact_date"] = idate
            c["updated_at"] = ts
            _save_contacts(ctx, items)
        return ok_response(inter)

    @router.delete("/contacts/{cid}/interactions/{iid}")
    def delete_interaction(cid: str, iid: str):
        with _LOCK:
            items = _load_contacts(ctx)
            c = next((x for x in items if x["id"] == cid), None)
            if not c:
                raise AppError("E-2001", "联系人不存在", status_code=404)
            before = len(c.get("interactions", []))
            c["interactions"] = [x for x in c.get("interactions", []) if x["id"] != iid]
            if len(c["interactions"]) == before:
                raise AppError("E-2001", "互动记录不存在", status_code=404)
            _save_contacts(ctx, items)
        return ok_response({"deleted": iid})

    @router.post("/contacts/{cid}/commitment-to-task")
    def commitment_to_task(cid: str, body: CommitmentToTaskRequest):
        items = _load_contacts(ctx)
        c = next((x for x in items if x["id"] == cid), None)
        if not c:
            raise AppError("E-2001", "联系人不存在", status_code=404)
        created = ctx.tasks.create_task(
            TaskCreate(
                title=f"[{c['name']}] {body.commitment.strip()}",
                description=f"来源于与 {c['name']}（{c.get('role') or c.get('relation')}）的沟通承诺。",
                project_id=c.get("project_id") or None,
                priority=body.priority,
                due_date=body.due_date,
            )
        )
        return ok_response({"task": created})

    @router.post("/contacts/{cid}/prep-brief")
    def prep_brief(cid: str):
        items = _load_contacts(ctx)
        c = next((x for x in items if x["id"] == cid), None)
        if not c:
            raise AppError("E-2001", "联系人不存在", status_code=404)

        recent = (c.get("interactions") or [])[:5]
        open_commits = [cm for it in recent for cm in (it.get("commitments") or [])]
        lines = [
            f"### 📋 与 {c['name']} 会前准备简报",
            f"- **角色/关系**：{c.get('role') or '未备注'} ({c.get('relation')})",
            f"- **上次联系**：{c.get('last_contact_date') or '暂无'}",
        ]
        if c.get("notes"):
            lines.append(f"- **个人背景备忘**：{c['notes']}")
        if recent:
            lines.append("\n**最近沟通脉络：**")
            for it in recent:
                lines.append(f"- [{it['date']}] **{it['topic']}**：{it['summary'][:120]}")
        if open_commits:
            lines.append("\n**历史待跟进承诺：**")
            for cm in open_commits[:8]:
                lines.append(f"- [ ] {cm}")
        fallback_brief = "\n".join(lines)

        used_ai = False
        brief = fallback_brief
        if ctx.llm.is_configured() and recent:
            try:
                prompt = (
                    f"请根据以下与「{c['name']}」({c.get('role') or c.get('relation')}) 的历史 1v1 记录，"
                    "提炼一份简洁的会前 1v1 准备议程（包括上次同步结论、建议本次跟进问题与待确认事项）：\n\n"
                    f"{fallback_brief}"
                )
                resp = ctx.llm.chat([{"role": "user", "content": prompt}], temperature=0.2)
                if resp.get("ok") and resp.get("content"):
                    brief = str(resp["content"]).strip()
                    used_ai = True
            except Exception:
                pass
        return ok_response({"used_ai": used_ai, "brief": brief})

    ctx.include_router(router)
