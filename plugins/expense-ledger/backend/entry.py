"""Expense Ledger & Billable Hours plugin backend: expenses, focus-timer import, SVG chart & XLSX export."""

from __future__ import annotations

import csv
import html
import io
import json
import threading
import uuid
from pathlib import Path
from typing import Any, Literal

import openpyxl
from fastapi import File, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.common import ok_response
from app.schemas.knowledge import KnowledgeCreate
from app.schemas.record import RecordCreate
from app.utils.file_utils import atomic_write_bytes, atomic_write_text, safe_join
from app.utils.time_utils import now_iso, today_str

_LOCK = threading.RLock()


class ExpenseCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=160)
    amount: float = Field(..., gt=0.0, le=10_000_000.0)
    currency: str = Field(default="CNY", max_length=12)
    category: str = Field(default="交通", max_length=40)
    expense_date: str = Field(default="", pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    project_id: str | None = None
    status: Literal["pending", "submitted", "reimbursed"] = "pending"
    receipt_attachment_id: str | None = None
    note: str = ""


class ExpenseStatusUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    amount: float | None = Field(default=None, gt=0.0, le=10_000_000.0)
    currency: str | None = Field(default=None, max_length=12)
    category: str | None = Field(default=None, max_length=40)
    expense_date: str | None = Field(default=None, pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    status: Literal["pending", "submitted", "reimbursed"] | None = None
    note: str | None = None


class BillableCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=160)
    hours: float = Field(..., gt=0.0, le=1000.0)
    hourly_rate: float = Field(default=300.0, ge=0.0, le=100_000.0)
    currency: str = Field(default="CNY", max_length=12)
    work_date: str = Field(default="", pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    client_or_project: str = Field(default="", max_length=120)
    status: Literal["unbilled", "billed", "paid"] = "unbilled"


class BillableStatusUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    hours: float | None = Field(default=None, gt=0.0, le=1000.0)
    hourly_rate: float | None = Field(default=None, ge=0.0, le=100_000.0)
    work_date: str | None = Field(default=None, pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    client_or_project: str | None = Field(default=None, max_length=120)
    status: Literal["unbilled", "billed", "paid"] | None = None


class ExpenseBatchRequest(BaseModel):
    ids: list[str] = Field(..., min_length=1)
    action: Literal["status", "delete"]
    status: Literal["pending", "submitted", "reimbursed"] | None = None


class BillableBatchRequest(BaseModel):
    ids: list[str] = Field(..., min_length=1)
    action: Literal["status", "delete"]
    status: Literal["unbilled", "billed", "paid"] | None = None


class ImportFocusRequest(BaseModel):
    hourly_rate: float | None = Field(default=None, ge=0.0, le=100_000.0)
    client_or_project: str = Field(default="专注工时", max_length=120)


class ExportRequest(BaseModel):
    format: Literal["xlsx", "csv", "md"] = "xlsx"


class SaveToVaultRequest(BaseModel):
    target: Literal["record", "knowledge"] = "record"
    title: str = Field(default="", max_length=200)


def _ledger_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "ledger.json"


def _outputs_dir(ctx: PluginContext) -> Path:
    d = ctx.data_dir / "outputs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load_ledger(ctx: PluginContext) -> dict[str, Any]:
    p = _ledger_path(ctx)
    if not p.is_file():
        return {"expenses": [], "billables": []}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return {
            "expenses": raw.get("expenses", []) if isinstance(raw, dict) else [],
            "billables": raw.get("billables", []) if isinstance(raw, dict) else [],
        }
    except Exception:
        return {"expenses": [], "billables": []}


def _save_ledger(ctx: PluginContext, data: dict[str, Any]) -> None:
    atomic_write_text(_ledger_path(ctx), json.dumps(data, ensure_ascii=False, indent=2))


def _render_category_svg(by_cat: dict[str, float]) -> str:
    w, h = 680, 250
    if not by_cat:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
            '<rect width="100%" height="100%" fill="#ffffff" rx="8"/>'
            '<text x="340" y="130" text-anchor="middle" fill="#64748b" font-size="14">暂无报销消费数据</text></svg>'
        )
    items = sorted(by_cat.items(), key=lambda kv: kv[1], reverse=True)[:8]
    max_v = max((v for _, v in items), default=1.0) or 1.0
    palette = ["#2563eb", "#0ea5e9", "#10b981", "#f59e0b", "#ef4444", "#8b5cf6", "#ec4899", "#14b8a6"]
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<rect width="100%" height="100%" fill="#ffffff" rx="8"/>',
        '<text x="20" y="28" font-size="14" font-weight="700" fill="#0f172a">报销消费分类统计</text>',
    ]
    bar_area_w = 380
    for idx, (cat, val) in enumerate(items):
        y = 48 + idx * 24
        bw = max(6.0, (val / max_v) * bar_area_w)
        col = palette[idx % len(palette)]
        parts.append(f'<text x="20" y="{y + 13}" font-size="12" fill="#334155">{html.escape(cat[:10])}</text>')
        parts.append(f'<rect x="115" y="{y}" width="{bw:.1f}" height="16" rx="4" fill="{col}"/>')
        parts.append(f'<text x="{122 + bw:.1f}" y="{y + 13}" font-size="12" fill="#0f172a">{val:.2f}</text>')
    parts.append("</svg>")
    return "".join(parts)


def _build_summary(ctx: PluginContext, data: dict[str, Any]) -> dict[str, Any]:
    expenses = data["expenses"]
    billables = data["billables"]
    exp_total = round(sum(float(x.get("amount") or 0.0) for x in expenses), 2)
    bill_total = round(sum(float(x.get("amount") or 0.0) for x in billables), 2)
    hours_total = round(sum(float(x.get("hours") or 0.0) for x in billables), 2)
    by_cat: dict[str, float] = {}
    by_exp_status: dict[str, float] = {"pending": 0.0, "submitted": 0.0, "reimbursed": 0.0}
    for x in expenses:
        c = str(x.get("category") or "其他")
        amt = float(x.get("amount") or 0.0)
        by_cat[c] = round(by_cat.get(c, 0.0) + amt, 2)
        st = str(x.get("status") or "pending")
        by_exp_status[st] = round(by_exp_status.get(st, 0.0) + amt, 2)

    return {
        "currency": ctx.config.get("default_currency", "CNY"),
        "default_hourly_rate": float(ctx.config.get("default_hourly_rate", 300) or 300),
        "expense_total": exp_total,
        "billable_total": bill_total,
        "hours_total": hours_total,
        "by_category": by_cat,
        "by_expense_status": by_exp_status,
        "chart_svg": _render_category_svg(by_cat),
        "expenses": expenses,
        "billables": billables,
    }


def register(ctx: PluginContext) -> None:
    router = ctx.create_router()

    @router.get("/summary")
    def get_summary(
        exp_q: str = "",
        exp_status: str = "",
        exp_category: str = "",
        bill_q: str = "",
        bill_status: str = "",
    ):
        data = _load_ledger(ctx)
        summary = _build_summary(ctx, data)
        eq = exp_q.strip().lower()
        est = exp_status.strip().lower()
        ecat = exp_category.strip()
        if eq or est or ecat:
            exps = summary["expenses"]
            if eq:
                exps = [
                    x
                    for x in exps
                    if eq in str(x.get("title") or "").lower()
                    or eq in str(x.get("category") or "").lower()
                    or eq in str(x.get("note") or "").lower()
                ]
            if est:
                exps = [x for x in exps if str(x.get("status") or "").lower() == est]
            if ecat:
                exps = [x for x in exps if str(x.get("category") or "") == ecat]
            summary["expenses"] = exps

        bq = bill_q.strip().lower()
        bst = bill_status.strip().lower()
        if bq or bst:
            bills = summary["billables"]
            if bq:
                bills = [
                    b
                    for b in bills
                    if bq in str(b.get("title") or "").lower()
                    or bq in str(b.get("client_or_project") or "").lower()
                ]
            if bst:
                bills = [b for b in bills if str(b.get("status") or "").lower() == bst]
            summary["billables"] = bills
        return ok_response(summary)

    @router.post("/expenses/upload-receipt")
    async def upload_receipt(file: UploadFile = File(...)):
        data = await file.read()
        if not data:
            raise AppError("E-3001", "上传凭据不能为空", status_code=400)
        uploaded = ctx.attachments.upload(
            filename=Path(file.filename or "receipt.png").name,
            content_type=file.content_type,
            data=data,
        )
        return ok_response(uploaded)

    @router.post("/expenses")
    def create_expense(body: ExpenseCreate):
        ts = now_iso(ctx.settings.tz)
        item = {
            "id": str(uuid.uuid4())[:10],
            "title": body.title.strip(),
            "amount": round(body.amount, 2),
            "currency": body.currency.strip() or "CNY",
            "category": body.category.strip() or "其他",
            "expense_date": body.expense_date.strip() or today_str(ctx.settings.tz),
            "project_id": body.project_id,
            "status": body.status,
            "receipt_attachment_id": body.receipt_attachment_id,
            "note": body.note.strip(),
            "created_at": ts,
        }
        with _LOCK:
            data = _load_ledger(ctx)
            data["expenses"].insert(0, item)
            _save_ledger(ctx, data)
        return ok_response(item)

    @router.post("/expenses/batch")
    def batch_expenses(body: ExpenseBatchRequest):
        id_set = {x.strip() for x in body.ids if str(x).strip()}
        if not id_set:
            raise AppError("E-3001", "请选择至少一条报销明细", status_code=400)
        affected = 0
        with _LOCK:
            data = _load_ledger(ctx)
            if body.action == "status":
                if not body.status:
                    raise AppError("E-3001", "批量更新需指定状态", status_code=400)
                for ex in data["expenses"]:
                    if ex["id"] in id_set:
                        ex["status"] = body.status
                        affected += 1
            else:
                before = len(data["expenses"])
                data["expenses"] = [x for x in data["expenses"] if x["id"] not in id_set]
                affected = before - len(data["expenses"])
            if affected > 0:
                _save_ledger(ctx, data)
        return ok_response({"action": body.action, "affected": affected})

    @router.patch("/expenses/{eid}")
    def update_expense_status(eid: str, body: ExpenseStatusUpdate):
        with _LOCK:
            data = _load_ledger(ctx)
            ex = next((x for x in data["expenses"] if x["id"] == eid), None)
            if not ex:
                raise AppError("E-2001", "报销条目不存在", status_code=404)
            if body.title is not None:
                clean = body.title.strip()
                if not clean:
                    raise AppError("E-3001", "事由不能为空", status_code=400)
                ex["title"] = clean
            if body.amount is not None:
                ex["amount"] = round(body.amount, 2)
            if body.currency is not None:
                ex["currency"] = body.currency.strip() or "CNY"
            if body.category is not None:
                ex["category"] = body.category.strip() or "其他"
            if body.expense_date is not None and body.expense_date.strip():
                ex["expense_date"] = body.expense_date.strip()
            if body.status is not None:
                ex["status"] = body.status
            if body.note is not None:
                ex["note"] = body.note.strip()
            _save_ledger(ctx, data)
            return ok_response(ex)

    @router.delete("/expenses/{eid}")
    def delete_expense(eid: str):
        with _LOCK:
            data = _load_ledger(ctx)
            before = len(data["expenses"])
            data["expenses"] = [x for x in data["expenses"] if x["id"] != eid]
            if len(data["expenses"]) == before:
                raise AppError("E-2001", "报销条目不存在", status_code=404)
            _save_ledger(ctx, data)
        return ok_response({"deleted": eid})

    @router.post("/billables")
    def create_billable(body: BillableCreate):
        ts = now_iso(ctx.settings.tz)
        item = {
            "id": str(uuid.uuid4())[:10],
            "title": body.title.strip(),
            "hours": round(body.hours, 2),
            "hourly_rate": round(body.hourly_rate, 2),
            "amount": round(body.hours * body.hourly_rate, 2),
            "currency": body.currency.strip() or "CNY",
            "work_date": body.work_date.strip() or today_str(ctx.settings.tz),
            "client_or_project": body.client_or_project.strip() or "个人服务",
            "status": body.status,
            "source_session_id": None,
            "created_at": ts,
        }
        with _LOCK:
            data = _load_ledger(ctx)
            data["billables"].insert(0, item)
            _save_ledger(ctx, data)
        return ok_response(item)

    @router.post("/billables/batch")
    def batch_billables(body: BillableBatchRequest):
        id_set = {x.strip() for x in body.ids if str(x).strip()}
        if not id_set:
            raise AppError("E-3001", "请选择至少一条计费工时", status_code=400)
        affected = 0
        with _LOCK:
            data = _load_ledger(ctx)
            if body.action == "status":
                if not body.status:
                    raise AppError("E-3001", "批量更新需指定状态", status_code=400)
                for b in data["billables"]:
                    if b["id"] in id_set:
                        b["status"] = body.status
                        affected += 1
            else:
                before = len(data["billables"])
                data["billables"] = [x for x in data["billables"] if x["id"] not in id_set]
                affected = before - len(data["billables"])
            if affected > 0:
                _save_ledger(ctx, data)
        return ok_response({"action": body.action, "affected": affected})

    @router.patch("/billables/{bid}")
    def update_billable_status(bid: str, body: BillableStatusUpdate):
        with _LOCK:
            data = _load_ledger(ctx)
            b = next((x for x in data["billables"] if x["id"] == bid), None)
            if not b:
                raise AppError("E-2001", "工时账单条目不存在", status_code=404)
            if body.title is not None:
                clean = body.title.strip()
                if not clean:
                    raise AppError("E-3001", "工作内容不能为空", status_code=400)
                b["title"] = clean
            if body.hours is not None:
                b["hours"] = round(body.hours, 2)
            if body.hourly_rate is not None:
                b["hourly_rate"] = round(body.hourly_rate, 2)
            if body.work_date is not None and body.work_date.strip():
                b["work_date"] = body.work_date.strip()
            if body.client_or_project is not None:
                b["client_or_project"] = body.client_or_project.strip() or "个人服务"
            if body.status is not None:
                b["status"] = body.status
            b["amount"] = round(float(b.get("hours") or 0.0) * float(b.get("hourly_rate") or 0.0), 2)
            _save_ledger(ctx, data)
            return ok_response(b)

    @router.delete("/billables/{bid}")
    def delete_billable(bid: str):
        with _LOCK:
            data = _load_ledger(ctx)
            before = len(data["billables"])
            data["billables"] = [x for x in data["billables"] if x["id"] != bid]
            if len(data["billables"]) == before:
                raise AppError("E-2001", "工时账单条目不存在", status_code=404)
            _save_ledger(ctx, data)
        return ok_response({"deleted": bid})

    @router.post("/billables/import-focus")
    def import_focus_sessions(body: ImportFocusRequest):
        sessions_file = ctx.settings.data_path / "plugins" / "focus-timer" / "sessions.json"
        if not sessions_file.is_file():
            return ok_response({"imported": 0, "items": []})
        try:
            sessions = json.loads(sessions_file.read_text(encoding="utf-8"))
        except Exception:
            sessions = []
        if not isinstance(sessions, list):
            sessions = []

        rate = float(body.hourly_rate if body.hourly_rate is not None else (ctx.config.get("default_hourly_rate") or 300))
        currency = str(ctx.config.get("default_currency") or "CNY")
        ts = now_iso(ctx.settings.tz)
        imported_items: list[dict[str, Any]] = []

        with _LOCK:
            data = _load_ledger(ctx)
            existing_sids = {b.get("source_session_id") for b in data["billables"] if b.get("source_session_id")}
            for s in sessions:
                if not isinstance(s, dict) or s.get("mode") != "focus":
                    continue
                sid = str(s.get("session_id") or s.get("id") or "")
                if not sid or sid in existing_sids:
                    continue
                mins = float(s.get("duration_minutes") or 0.0)
                if mins <= 0:
                    continue
                hrs = round(mins / 60.0, 2)
                wdate = str(s.get("completed_at") or ts)[:10]
                item = {
                    "id": str(uuid.uuid4())[:10],
                    "title": str(s.get("summary") or f"专注工时 ({int(mins)}分钟)").strip(),
                    "hours": hrs,
                    "hourly_rate": rate,
                    "amount": round(hrs * rate, 2),
                    "currency": currency,
                    "work_date": wdate,
                    "client_or_project": body.client_or_project.strip() or "专注工时",
                    "status": "unbilled",
                    "source_session_id": sid,
                    "created_at": ts,
                }
                data["billables"].insert(0, item)
                existing_sids.add(sid)
                imported_items.append(item)
            if imported_items:
                _save_ledger(ctx, data)

        return ok_response({"imported": len(imported_items), "items": imported_items})

    @router.post("/export")
    def export_ledger(body: ExportRequest):
        summary = _build_summary(ctx, _load_ledger(ctx))
        fid = str(uuid.uuid4())[:10]
        fname = f"ledger_{fid}.{body.format}"
        out_path = safe_join(_outputs_dir(ctx), fname)

        if body.format == "xlsx":
            wb = openpyxl.Workbook()
            ws1 = wb.active
            ws1.title = "报销明细"
            ws1.append(["日期", "项目/事由", "分类", "金额", "币种", "状态", "备注"])
            for x in summary["expenses"]:
                ws1.append([x["expense_date"], x["title"], x["category"], x["amount"], x["currency"], x["status"], x.get("note", "")])
            ws2 = wb.create_sheet("工时账单")
            ws2.append(["日期", "服务内容", "客户/项目", "工时(h)", "费率", "金额", "币种", "状态"])
            for b in summary["billables"]:
                ws2.append([b["work_date"], b["title"], b["client_or_project"], b["hours"], b["hourly_rate"], b["amount"], b["currency"], b["status"]])
            bio = io.BytesIO()
            wb.save(bio)
            wb.close()
            atomic_write_bytes(out_path, bio.getvalue())
        elif body.format == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(["类型", "日期", "名称", "分类/客户", "工时", "金额", "币种", "状态"])
            for x in summary["expenses"]:
                writer.writerow(["报销", x["expense_date"], x["title"], x["category"], "", x["amount"], x["currency"], x["status"]])
            for b in summary["billables"]:
                writer.writerow(["工时", b["work_date"], b["title"], b["client_or_project"], b["hours"], b["amount"], b["currency"], b["status"]])
            atomic_write_bytes(out_path, buf.getvalue().encode("utf-8-sig"))
        else:
            lines = [
                f"## 💰 报销与工时台账汇总（报销 {summary['expense_total']} / 工时 {summary['billable_total']}）",
                "",
                "### 报销明细",
                "| 日期 | 事由 | 分类 | 金额 | 状态 |",
                "| --- | --- | --- | --- | --- |",
            ]
            for x in summary["expenses"]:
                lines.append(f"| {x['expense_date']} | {x['title']} | {x['category']} | {x['amount']} {x['currency']} | {x['status']} |")
            lines.extend(["", "### 可计费工时", "| 日期 | 内容 | 客户/项目 | 工时 | 金额 | 状态 |", "| --- | --- | --- | --- | --- | --- |"])
            for b in summary["billables"]:
                lines.append(f"| {b['work_date']} | {b['title']} | {b['client_or_project']} | {b['hours']}h | {b['amount']} {b['currency']} | {b['status']} |")
            atomic_write_text(out_path, "\n".join(lines))

        return ok_response({"filename": fname, "download_url": f"/api/v1/plugins/expense-ledger/files/{fname}"})

    @router.get("/files/{filename}")
    def download_file(filename: str):
        p = safe_join(_outputs_dir(ctx), Path(filename).name)
        if not p.is_file():
            raise AppError("E-2001", "导出文件不存在", status_code=404)
        return FileResponse(path=str(p), filename=p.name)

    @router.post("/save-to-vault")
    def save_to_vault(body: SaveToVaultRequest):
        summary = _build_summary(ctx, _load_ledger(ctx))
        title = body.title.strip() or f"财务台账汇总 - {today_str(ctx.settings.tz)}"
        lines = [
            f"## 💰 {title}",
            f"- 累计报销：**{summary['expense_total']} {summary['currency']}**（共 {len(summary['expenses'])} 笔）",
            f"- 累计工时：**{summary['hours_total']} h** · 应收：**{summary['billable_total']} {summary['currency']}**",
            "",
            "| 日期 | 事由 | 分类 | 金额 | 状态 |",
            "| --- | --- | --- | --- | --- |",
        ]
        for x in summary["expenses"][:30]:
            lines.append(f"| {x['expense_date']} | {x['title']} | {x['category']} | {x['amount']} {x['currency']} | {x['status']} |")
        content = "\n".join(lines)
        if body.target == "knowledge":
            created = ctx.knowledge.create_article(KnowledgeCreate(type="article", title=title, content=content, tags=["报销账单"]))
            return ok_response({"entity_type": "knowledge", "entity_id": created["id"], "title": created["title"]})
        created = ctx.records.create_record(
            RecordCreate(type="note", title=title, content=content, tags=["报销账单"], status="active", source="manual")
        )
        return ok_response({"entity_type": "record", "entity_id": created["id"], "title": created["title"]})

    ctx.include_router(router)
