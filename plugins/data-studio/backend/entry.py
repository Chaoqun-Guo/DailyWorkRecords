"""Data Studio plugin backend: Excel/CSV/JSON/Markdown table parsing, profiling, pivot & SVG charts."""

from __future__ import annotations

import csv
import html
import io
import json
import math
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Literal

import openpyxl
import pymupdf
from fastapi import File, Form, Query, UploadFile
from fastapi.responses import FileResponse
from PIL import Image
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.common import ok_response
from app.schemas.knowledge import KnowledgeCreate
from app.schemas.record import RecordCreate
from app.utils.file_utils import atomic_write_bytes, atomic_write_text, safe_join
from app.utils.time_utils import now_iso

_LOCK = threading.RLock()
MAX_ROWS_PER_SHEET = 20000
_NUM_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_DATE_RE = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[T\s]\d{2}:\d{2}(?::\d{2})?)?$")
_MD_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")


class PivotRequest(BaseModel):
    job_id: str
    sheet_name: str = ""
    filter_text: str = ""
    filter_col: str = ""
    filter_op: Literal["contains", "eq", "gt", "lt", "not_empty"] = "contains"
    filter_val: str = ""
    sort_col: str = ""
    sort_desc: bool = False
    group_by: str = ""
    value_col: str = ""
    agg: Literal["count", "sum", "avg", "min", "max"] = "sum"
    chart_type: Literal["bar", "line", "pie"] = "bar"
    top_n: int = Field(default=20, ge=1, le=100)
    with_insight: bool = False


class ExportRequest(BaseModel):
    job_id: str
    sheet_name: str = ""
    format: Literal["xlsx", "csv", "md", "svg"] = "xlsx"
    use_pivot: bool = False
    filter_text: str = ""
    group_by: str = ""
    value_col: str = ""
    agg: Literal["count", "sum", "avg", "min", "max"] = "sum"
    chart_type: Literal["bar", "line", "pie"] = "bar"


class SaveToVaultRequest(BaseModel):
    job_id: str
    target: Literal["knowledge", "record"] = "knowledge"
    title: str = Field(..., min_length=1, max_length=200)
    sheet_name: str = ""
    group_by: str = ""
    value_col: str = ""
    agg: Literal["count", "sum", "avg", "min", "max"] = "sum"
    chart_type: Literal["bar", "line", "pie"] = "bar"
    summary_note: str = ""
    attach_svg: bool = True
    tags: list[str] = Field(default_factory=list)


def _cfg_int(ctx: PluginContext, key: str, default: int, min_val: int = 1, max_val: int = 1000) -> int:
    try:
        val = int(ctx.config.get(key, default) or default)
    except (TypeError, ValueError):
        val = default
    return max(min_val, min(max_val, val))


def _datasets_dir(ctx: PluginContext) -> Path:
    d = ctx.data_dir / "datasets"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _outputs_dir(ctx: PluginContext) -> Path:
    d = ctx.data_dir / "outputs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _history_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "history.json"


def _load_history(ctx: PluginContext) -> list[dict[str, Any]]:
    path = _history_path(ctx)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:
        return []


def _save_history(ctx: PluginContext, items: list[dict[str, Any]]) -> None:
    atomic_write_text(_history_path(ctx), json.dumps(items, ensure_ascii=False, indent=2))


def _stringify_cell(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return ""
        return str(int(val)) if val.is_integer() else f"{val:.6g}"
    return str(val).strip()


def _try_float(val: Any) -> float | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
            return None
        return float(val)
    s = str(val or "").strip().replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _normalize_headers(raw_headers: list[Any]) -> list[str]:
    seen: dict[str, int] = {}
    out: list[str] = []
    for i, h in enumerate(raw_headers):
        base = _stringify_cell(h) or f"列{i + 1}"
        if base in seen:
            seen[base] += 1
            name = f"{base}_{seen[base]}"
        else:
            seen[base] = 1
            name = base
        out.append(name)
    return out


def _profile_table(headers: list[str], rows: list[list[str]]) -> list[dict[str, Any]]:
    profiles: list[dict[str, Any]] = []
    for idx, name in enumerate(headers):
        col_vals = [r[idx] if idx < len(r) else "" for r in rows]
        non_empty = [v for v in col_vals if v != ""]
        missing = len(col_vals) - len(non_empty)
        nums = [n for n in (_try_float(v) for v in non_empty) if n is not None]
        if non_empty and len(nums) == len(non_empty):
            inferred = "number"
        elif non_empty and all(v.lower() in {"true", "false", "是", "否"} for v in non_empty):
            inferred = "boolean"
        elif non_empty and all(_DATE_RE.match(v) for v in non_empty):
            inferred = "date"
        else:
            inferred = "text"

        info: dict[str, Any] = {
            "name": name,
            "inferred_type": inferred,
            "non_empty": len(non_empty),
            "missing": missing,
            "unique_count": len(set(non_empty)),
        }
        if nums:
            info["min"] = round(min(nums), 4)
            info["max"] = round(max(nums), 4)
            info["sum"] = round(sum(nums), 4)
            info["avg"] = round(sum(nums) / len(nums), 4)
        profiles.append(info)
    return profiles


def _parse_csv_text(text: str, delimiter: str | None = None) -> dict[str, Any]:
    cleaned = (text or "").lstrip("\ufeff").strip()
    if not cleaned:
        raise AppError("E-3001", "表格文本不能为空", status_code=400)
    if delimiter is None:
        first_line = cleaned.splitlines()[0]
        if "\t" in first_line and first_line.count("\t") >= first_line.count(","):
            delimiter = "\t"
        else:
            delimiter = ","
    reader = csv.reader(io.StringIO(cleaned), delimiter=delimiter)
    raw_rows = [r for r in reader if any(str(c).strip() for c in r)]
    if not raw_rows:
        raise AppError("E-3001", "未识别出有效数据行", status_code=400)
    headers = _normalize_headers(raw_rows[0])
    width = len(headers)
    rows: list[list[str]] = []
    for r in raw_rows[1 : MAX_ROWS_PER_SHEET + 1]:
        norm = [_stringify_cell(r[i]) if i < len(r) else "" for i in range(width)]
        rows.append(norm)
    return {"Sheet1": {"headers": headers, "rows": rows}}


def _extract_markdown_tables(text: str) -> list[dict[str, Any]]:
    lines = (text or "").replace("\r\n", "\n").splitlines()
    tables: list[dict[str, Any]] = []
    i = 0
    while i < len(lines) - 1:
        ln = lines[i].strip()
        nxt = lines[i + 1].strip()
        if "|" in ln and _MD_SEP_RE.match(nxt):
            def _split_md_row(row_str: str) -> list[str]:
                s = row_str.strip()
                if s.startswith("|"):
                    s = s[1:]
                if s.endswith("|"):
                    s = s[:-1]
                return [c.strip() for c in s.split("|")]

            headers = _normalize_headers(_split_md_row(ln))
            width = len(headers)
            rows: list[list[str]] = []
            j = i + 2
            while j < len(lines) and "|" in lines[j] and lines[j].strip():
                cells = _split_md_row(lines[j])
                rows.append([cells[k] if k < len(cells) else "" for k in range(width)])
                j += 1
            tables.append({"headers": headers, "rows": rows})
            i = j
            continue
        i += 1
    return tables


def _parse_json_table(text: str) -> dict[str, Any]:
    try:
        parsed = json.loads(text)
    except Exception as exc:
        raise AppError("E-3001", f"JSON 解析失败: {exc}", status_code=400) from exc

    records: list[dict[str, Any]] = []
    if isinstance(parsed, list):
        records = [x for x in parsed if isinstance(x, dict)]
    elif isinstance(parsed, dict):
        for key in ("rows", "items", "data", "records"):
            val = parsed.get(key)
            if isinstance(val, list):
                records = [x for x in val if isinstance(x, dict)]
                break
        if not records and parsed:
            records = [parsed]
    if not records:
        raise AppError("E-3001", "JSON 中未找到对象数组表格数据", status_code=400)

    keys: list[str] = []
    seen: set[str] = set()
    for rec in records[:MAX_ROWS_PER_SHEET]:
        for k in rec.keys():
            ks = str(k)
            if ks not in seen:
                seen.add(ks)
                keys.append(ks)
    headers = _normalize_headers(keys)
    rows = [[_stringify_cell(rec.get(k)) for k in keys] for rec in records[:MAX_ROWS_PER_SHEET]]
    return {"Sheet1": {"headers": headers, "rows": rows}}


def _parse_xlsx_bytes(data: bytes) -> dict[str, Any]:
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise AppError("E-4001", f"XLSX 文件解析失败: {exc}", status_code=400) from exc

    sheets: dict[str, Any] = {}
    try:
        for sname in wb.sheetnames:
            ws = wb[sname]
            raw_rows: list[list[Any]] = []
            for idx, r in enumerate(ws.iter_rows(values_only=True)):
                if idx > MAX_ROWS_PER_SHEET:
                    break
                if any(v is not None and str(v).strip() != "" for v in r):
                    raw_rows.append(list(r))
            if not raw_rows:
                continue
            headers = _normalize_headers(raw_rows[0])
            width = len(headers)
            rows = [[_stringify_cell(r[i]) if i < len(r) else "" for i in range(width)] for r in raw_rows[1:]]
            sheets[sname] = {"headers": headers, "rows": rows}
    finally:
        wb.close()
    if not sheets:
        raise AppError("E-3001", "工作簿内没有有效数据工作表", status_code=400)
    return sheets


def _filter_and_sort_rows(
    headers: list[str],
    rows: list[list[str]],
    *,
    filter_text: str = "",
    filter_col: str = "",
    filter_op: str = "contains",
    filter_val: str = "",
    sort_col: str = "",
    sort_desc: bool = False,
) -> list[list[str]]:
    out = rows
    kw = (filter_text or "").strip().lower()
    if kw:
        out = [r for r in out if any(kw in str(c).lower() for c in r)]

    if filter_col and filter_col in headers:
        cidx = headers.index(filter_col)
        fval = (filter_val or "").strip()
        if filter_op == "not_empty":
            out = [r for r in out if cidx < len(r) and r[cidx] != ""]
        elif filter_op == "eq" and fval:
            out = [r for r in out if cidx < len(r) and r[cidx] == fval]
        elif filter_op in {"gt", "lt"} and fval:
            target_num = _try_float(fval)
            if target_num is not None:
                filtered = []
                for r in out:
                    num = _try_float(r[cidx] if cidx < len(r) else "")
                    if num is None:
                        continue
                    if (filter_op == "gt" and num > target_num) or (filter_op == "lt" and num < target_num):
                        filtered.append(r)
                out = filtered
        elif fval:
            fl = fval.lower()
            out = [r for r in out if cidx < len(r) and fl in r[cidx].lower()]

    if sort_col and sort_col in headers:
        sidx = headers.index(sort_col)

        def _sort_key(r: list[str]):
            cell = r[sidx] if sidx < len(r) else ""
            num = _try_float(cell)
            return (0, num, "") if num is not None else (1, 0.0, cell.lower())

        out = sorted(out, key=_sort_key, reverse=sort_desc)
    return out


def _compute_pivot(
    headers: list[str],
    rows: list[list[str]],
    *,
    group_by: str,
    value_col: str,
    agg: str,
    top_n: int,
) -> list[dict[str, Any]]:
    if not headers:
        return []
    g_col = group_by if group_by in headers else headers[0]
    g_idx = headers.index(g_col)
    v_idx = headers.index(value_col) if value_col and value_col in headers else -1

    buckets: dict[str, list[float]] = {}
    counts: dict[str, int] = {}
    for r in rows:
        g_val = (r[g_idx] if g_idx < len(r) else "").strip() or "(空)"
        counts[g_val] = counts.get(g_val, 0) + 1
        if v_idx >= 0:
            num = _try_float(r[v_idx] if v_idx < len(r) else "")
            if num is not None:
                buckets.setdefault(g_val, []).append(num)
            else:
                buckets.setdefault(g_val, [])
        else:
            buckets.setdefault(g_val, [])

    result: list[dict[str, Any]] = []
    for grp, cnt in counts.items():
        vals = buckets.get(grp, [])
        if agg == "count" or v_idx < 0:
            metric = float(cnt)
        elif not vals:
            metric = 0.0
        elif agg == "sum":
            metric = sum(vals)
        elif agg == "avg":
            metric = sum(vals) / len(vals)
        elif agg == "min":
            metric = min(vals)
        elif agg == "max":
            metric = max(vals)
        else:
            metric = sum(vals)
        result.append({"group": grp, "count": cnt, "value": round(metric, 4)})

    result.sort(key=lambda x: x["value"], reverse=True)
    return result[:top_n]


def _render_chart_svg(rows: list[dict[str, Any]], *, chart_type: str, title: str) -> str:
    w, h = 760, 360
    safe_title = html.escape(title or "数据透视图表")
    if not rows:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
            f'<rect width="100%" height="100%" fill="#ffffff" rx="10"/>'
            f'<text x="{w // 2}" y="{h // 2}" text-anchor="middle" fill="#64748b" font-size="16">{safe_title}（暂无聚合数据）</text></svg>'
        )

    palette = ["#2563eb", "#0ea5e9", "#10b981", "#f59e0b", "#ef4444", "#8b5cf6", "#ec4899", "#14b8a6"]
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<rect width="100%" height="100%" fill="#ffffff" rx="10"/>',
        f'<text x="24" y="34" font-size="16" font-weight="700" fill="#0f172a">{safe_title}</text>',
    ]

    if chart_type == "pie":
        cx, cy, r_outer, r_inner = 230, 195, 118, 56
        total = sum(max(0.0, float(r["value"])) for r in rows) or 1.0
        angle = -math.pi / 2
        for idx, item in enumerate(rows[:10]):
            val = max(0.0, float(item["value"]))
            span = (val / total) * 2 * math.pi
            if span <= 0.001:
                continue
            color = palette[idx % len(palette)]
            if span >= 2 * math.pi - 0.001:
                parts.append(f'<circle cx="{cx}" cy="{cy}" r="{r_outer}" fill="{color}"/>')
                parts.append(f'<circle cx="{cx}" cy="{cy}" r="{r_inner}" fill="#ffffff"/>')
            else:
                x1, y1 = cx + r_outer * math.cos(angle), cy + r_outer * math.sin(angle)
                x2, y2 = cx + r_outer * math.cos(angle + span), cy + r_outer * math.sin(angle + span)
                ix1, iy1 = cx + r_inner * math.cos(angle + span), cy + r_inner * math.sin(angle + span)
                ix2, iy2 = cx + r_inner * math.cos(angle), cy + r_inner * math.sin(angle)
                large = 1 if span > math.pi else 0
                d = (
                    f"M {x1:.1f} {y1:.1f} A {r_outer} {r_outer} 0 {large} 1 {x2:.1f} {y2:.1f} "
                    f"L {ix1:.1f} {iy1:.1f} A {r_inner} {r_inner} 0 {large} 0 {ix2:.1f} {iy2:.1f} Z"
                )
                parts.append(f'<path d="{d}" fill="{color}" stroke="#ffffff" stroke-width="2"/>')
            angle += span

        # Legend
        for idx, item in enumerate(rows[:10]):
            ly = 84 + idx * 24
            color = palette[idx % len(palette)]
            lbl = html.escape(str(item["group"])[:18])
            pct = (max(0.0, float(item["value"])) / total) * 100
            parts.append(f'<rect x="405" y="{ly - 11}" width="12" height="12" rx="3" fill="{color}"/>')
            parts.append(
                f'<text x="424" y="{ly}" font-size="12" fill="#334155">{lbl}: {item["value"]} ({pct:.1f}%)</text>'
            )
    else:
        pad_l, pad_r, pad_t, pad_b = 64, 28, 60, 68
        plot_w = w - pad_l - pad_r
        plot_h = h - pad_t - pad_b
        max_v = max((abs(float(r["value"])) for r in rows), default=1.0) or 1.0
        parts.append(f'<line x1="{pad_l}" y1="{pad_t + plot_h}" x2="{w - pad_r}" y2="{pad_t + plot_h}" stroke="#cbd5e1" stroke-width="1.5"/>')
        parts.append(f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + plot_h}" stroke="#cbd5e1" stroke-width="1.5"/>')

        n = len(rows)
        slot_w = plot_w / max(1, n)
        if chart_type == "line":
            pts: list[str] = []
            for idx, item in enumerate(rows):
                val = max(0.0, float(item["value"]))
                px = pad_l + (idx + 0.5) * slot_w
                py = pad_t + plot_h - (val / max_v) * (plot_h - 14)
                pts.append(f"{px:.1f},{py:.1f}")
            parts.append(f'<polyline fill="none" stroke="#2563eb" stroke-width="2.5" points="{" ".join(pts)}"/>')
            for idx, item in enumerate(rows):
                val = max(0.0, float(item["value"]))
                px = pad_l + (idx + 0.5) * slot_w
                py = pad_t + plot_h - (val / max_v) * (plot_h - 14)
                parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="4.5" fill="#2563eb" stroke="#ffffff" stroke-width="1.5"/>')
                parts.append(f'<text x="{px:.1f}" y="{py - 9:.1f}" text-anchor="middle" font-size="11" fill="#0f172a">{item["value"]}</text>')
                lbl = html.escape(str(item["group"])[:10])
                parts.append(f'<text x="{px:.1f}" y="{pad_t + plot_h + 18}" text-anchor="middle" font-size="11" fill="#475569">{lbl}</text>')
        else:
            bar_w = max(12.0, min(52.0, slot_w * 0.6))
            for idx, item in enumerate(rows):
                val = max(0.0, float(item["value"]))
                bh = (val / max_v) * (plot_h - 16)
                bx = pad_l + idx * slot_w + (slot_w - bar_w) / 2
                by = pad_t + plot_h - bh
                color = palette[idx % len(palette)]
                parts.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" rx="4" fill="{color}"/>')
                parts.append(f'<text x="{bx + bar_w / 2:.1f}" y="{by - 6:.1f}" text-anchor="middle" font-size="11" fill="#0f172a">{item["value"]}</text>')
                lbl = html.escape(str(item["group"])[:10])
                parts.append(f'<text x="{bx + bar_w / 2:.1f}" y="{pad_t + plot_h + 18}" text-anchor="middle" font-size="11" fill="#475569">{lbl}</text>')

    parts.append("</svg>")
    return "".join(parts)


def _svg_to_png_bytes(svg_str: str) -> bytes:
    try:
        doc = pymupdf.open(stream=svg_str.encode("utf-8"), filetype="svg")
        page = doc[0]
        pix = page.get_pixmap(dpi=160, alpha=False)
        out = pix.tobytes("png")
        doc.close()
        return out
    except Exception:
        im = Image.new("RGB", (640, 240), color=(248, 250, 252))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()


def _rows_to_markdown(headers: list[str], rows: list[list[Any]]) -> str:
    if not headers:
        return ""
    esc_cell = lambda x: str(x or "").replace("|", "\\|").replace("\n", " ")
    lines = [
        "| " + " | ".join(esc_cell(h) for h in headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for r in rows[:50]:
        lines.append("| " + " | ".join(esc_cell(r[i] if i < len(r) else "") for i in range(len(headers))) + " |")
    return "\n".join(lines)


def _safe_csv_cell(val: Any) -> str:
    s = str(val or "")
    if s and s[0] in ("=", "+", "@") and _try_float(s) is None:
        return "'" + s
    return s


def _dataset_path(ctx: PluginContext, job_id: str) -> Path:
    return safe_join(_datasets_dir(ctx), f"{job_id}.json")


def _load_dataset(ctx: PluginContext, job_id: str) -> dict[str, Any]:
    path = _dataset_path(ctx, job_id)
    if not path.is_file():
        raise AppError("E-2001", "数据集不存在或已清理", status_code=404)
    return json.loads(path.read_text(encoding="utf-8"))


def _append_history(ctx: PluginContext, item: dict[str, Any]) -> None:
    max_hist = _cfg_int(ctx, "max_history", 30, 5, 100)
    with _LOCK:
        items = [x for x in _load_history(ctx) if x.get("job_id") != item["job_id"]]
        items.insert(0, item)
        removed = items[max_hist:]
        items = items[:max_hist]
        for old in removed:
            ojid = old.get("job_id")
            if ojid:
                for p in [_dataset_path(ctx, ojid), *_outputs_dir(ctx).glob(f"{ojid}.*")]:
                    try:
                        if p.is_file():
                            p.unlink()
                    except Exception:
                        pass
        _save_history(ctx, items)


class DataHistoryPatchReq(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)


class DataHistoryBatchReq(BaseModel):
    action: Literal["delete"]
    job_ids: list[str] = Field(default_factory=list)


def register(ctx: PluginContext) -> None:
    router = ctx.create_router()

    @router.get("/history")
    def get_history(q: str = Query(default="")):
        items = _load_history(ctx)
        kw = q.strip().lower()
        if kw:
            items = [
                x for x in items
                if kw in str(x.get("title", "")).lower() or kw in str(x.get("filename", "")).lower()
            ]
        return ok_response(
            {"items": items, "total": len(items), "default_target": ctx.config.get("default_target", "knowledge")}
        )

    @router.patch("/history/{job_id}")
    def patch_history(job_id: str, payload: DataHistoryPatchReq):
        title = payload.title.strip()
        if not title:
            raise AppError("E-1001", "数据集名称不能为空", status_code=400)
        with _LOCK:
            items = _load_history(ctx)
            target_item = next((x for x in items if x.get("job_id") == job_id), None)
            if not target_item:
                raise AppError("E-2001", "数据集记录不存在", status_code=404)
            target_item["title"] = title
            _save_history(ctx, items)
            ds = _dataset_path(ctx, job_id)
            if ds.is_file():
                try:
                    data = json.loads(ds.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        data["title"] = title
                        atomic_write_text(ds, json.dumps(data, ensure_ascii=False))
                except Exception:
                    pass
        return ok_response(target_item)

    @router.post("/history/batch")
    def batch_history(payload: DataHistoryBatchReq):
        ids = {str(x).strip() for x in payload.job_ids if str(x).strip()}
        if not ids:
            raise AppError("E-1001", "请选择至少一条数据集记录", status_code=400)
        with _LOCK:
            items = _load_history(ctx)
            removed = [x.get("job_id") for x in items if x.get("job_id") in ids]
            _save_history(ctx, [x for x in items if x.get("job_id") not in ids])
            for jid in removed:
                ds = _dataset_path(ctx, jid)
                if ds.is_file():
                    ds.unlink()
                for f in _outputs_dir(ctx).glob(f"{jid}.*"):
                    if f.is_file():
                        f.unlink()
        return ok_response({"deleted": len(removed), "job_ids": removed})

    @router.delete("/history/{job_id}")
    def delete_history(job_id: str):
        with _LOCK:
            items = _load_history(ctx)
            if not any(x.get("job_id") == job_id for x in items):
                raise AppError("E-2001", "数据集记录不存在", status_code=404)
            _save_history(ctx, [x for x in items if x.get("job_id") != job_id])
            ds = _dataset_path(ctx, job_id)
            if ds.is_file():
                ds.unlink()
            for f in _outputs_dir(ctx).glob(f"{job_id}.*"):
                if f.is_file():
                    f.unlink()
        return ok_response({"deleted": job_id})

    @router.delete("/history")
    def clear_history():
        with _LOCK:
            items = _load_history(ctx)
            for p in _datasets_dir(ctx).glob("*.json"):
                if p.is_file():
                    p.unlink()
            for p in _outputs_dir(ctx).glob("*"):
                if p.is_file():
                    p.unlink()
            _save_history(ctx, [])
        return ok_response({"cleared": len(items)})

    @router.get("/files/{job_id}")
    def download_output(job_id: str, format: Literal["xlsx", "csv", "md", "svg"] = Query(default="xlsx")):
        target = safe_join(_outputs_dir(ctx), f"{job_id}.{format}")
        if not target.is_file():
            raise AppError("E-2001", "导出文件尚不存在，请先点击导出", status_code=404)
        mimes = {
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "csv": "text/csv; charset=utf-8",
            "md": "text/markdown; charset=utf-8",
            "svg": "image/svg+xml; charset=utf-8",
        }
        return FileResponse(path=str(target), media_type=mimes[format], filename=f"data_{job_id}.{format}")

    @router.get("/vault-sources")
    def list_vault_sources():
        sources: list[dict[str, Any]] = []
        kn_items, _ = ctx.knowledge.list_articles(page=1, page_size=25)
        for art in kn_items:
            full = ctx.knowledge.get_article(art["id"])
            tables = _extract_markdown_tables(full.get("content") or "")
            if tables:
                sources.append(
                    {
                        "entity_type": "knowledge",
                        "id": art["id"],
                        "title": art["title"],
                        "table_count": len(tables),
                    }
                )
        rec_items, _ = ctx.records.list_records(page=1, page_size=25)
        for rec in rec_items:
            content = rec.get("content") or ""
            if not content:
                content = ctx.records.get_record(rec["id"]).get("content") or ""
            tables = _extract_markdown_tables(content)
            if tables:
                sources.append(
                    {
                        "entity_type": "record",
                        "id": rec["id"],
                        "title": rec.get("title") or "(无标题记录)",
                        "table_count": len(tables),
                    }
                )
        return ok_response({"items": sources[:30]})

    @router.get("/vault-source/{entity_type}/{entity_id}")
    def get_vault_source_tables(entity_type: Literal["knowledge", "record"], entity_id: str):
        if entity_type == "knowledge":
            doc = ctx.knowledge.get_article(entity_id)
        else:
            doc = ctx.records.get_record(entity_id)
        tables = _extract_markdown_tables(doc.get("content") or "")
        if not tables:
            raise AppError("E-3001", "该文档中未检测到 Markdown 表格", status_code=400)
        return ok_response({"title": doc.get("title") or "站内表格", "tables": tables})

    @router.post("/import")
    async def import_data(
        file: UploadFile | None = File(default=None),
        raw_text: str = Form(default=""),
        title: str = Form(default=""),
        source_format: str = Form(default="auto"),
    ):
        sheets: dict[str, Any] = {}
        src_name = "pasted_table"
        if file is not None:
            src_name = Path(file.filename or "table.csv").name
            ext = Path(src_name).suffix.lower()
            data = await file.read()
            max_bytes = _cfg_int(ctx, "max_file_mb", 20, 1, 50) * 1024 * 1024
            if not data:
                raise AppError("E-3001", "上传表格文件不能为空", status_code=400)
            if len(data) > max_bytes:
                raise AppError("E-4002", "表格文件超过大小上限", status_code=413)
            if ext == ".xlsx":
                sheets = _parse_xlsx_bytes(data)
            else:
                try:
                    txt = data.decode("utf-8-sig")
                except UnicodeDecodeError:
                    txt = data.decode("gb18030", errors="replace")
                if ext == ".json":
                    sheets = _parse_json_table(txt)
                elif ext in {".md", ".markdown"}:
                    md_tables = _extract_markdown_tables(txt)
                    if not md_tables:
                        raise AppError("E-3001", "Markdown 文件中未找到表格", status_code=400)
                    sheets = {f"表{idx + 1}": t for idx, t in enumerate(md_tables)}
                elif ext == ".tsv":
                    sheets = _parse_csv_text(txt, delimiter="\t")
                elif ext == ".csv":
                    sheets = _parse_csv_text(txt, delimiter=",")
                else:
                    raise AppError("E-4001", f"不支持的表格文件格式: {ext}", status_code=400)
        elif raw_text.strip():
            txt = raw_text.strip()
            fmt = source_format.lower()
            if fmt == "json" or (fmt == "auto" and txt.startswith(("[", "{"))):
                sheets = _parse_json_table(txt)
            elif fmt == "md" or (fmt == "auto" and "|" in txt.splitlines()[0] and len(txt.splitlines()) >= 2 and _MD_SEP_RE.match(txt.splitlines()[1])):
                md_tables = _extract_markdown_tables(txt)
                if not md_tables:
                    raise AppError("E-3001", "未识别到合法 Markdown 表格", status_code=400)
                sheets = {f"表{idx + 1}": t for idx, t in enumerate(md_tables)}
            else:
                sheets = _parse_csv_text(txt)
        else:
            raise AppError("E-3001", "请上传表格文件或粘贴表格文本", status_code=400)

        sheet_names = list(sheets.keys())
        first_name = sheet_names[0]
        first_sheet = sheets[first_name]
        columns = _profile_table(first_sheet["headers"], first_sheet["rows"])
        max_preview = _cfg_int(ctx, "max_preview_rows", 200, 20, 1000)

        job_id = str(uuid.uuid4())[:12]
        clean_title = title.strip() or Path(src_name).stem or "数据透视集"
        dataset_blob = {
            "job_id": job_id,
            "title": clean_title,
            "filename": src_name,
            "sheets": sheets,
            "created_at": now_iso(ctx.settings.tz),
        }
        atomic_write_text(_dataset_path(ctx, job_id), json.dumps(dataset_blob, ensure_ascii=False))

        hist_item = {
            "job_id": job_id,
            "title": clean_title,
            "filename": src_name,
            "sheets": sheet_names,
            "row_count": len(first_sheet["rows"]),
            "col_count": len(first_sheet["headers"]),
            "created_at": dataset_blob["created_at"],
        }
        _append_history(ctx, hist_item)

        return ok_response(
            {
                **hist_item,
                "active_sheet": first_name,
                "headers": first_sheet["headers"],
                "columns": columns,
                "preview_rows": first_sheet["rows"][:max_preview],
            }
        )

    @router.post("/pivot")
    def run_pivot(body: PivotRequest):
        ds = _load_dataset(ctx, body.job_id)
        sheets = ds["sheets"]
        sname = body.sheet_name if body.sheet_name in sheets else list(sheets.keys())[0]
        sheet = sheets[sname]
        headers = sheet["headers"]
        filtered_rows = _filter_and_sort_rows(
            headers,
            sheet["rows"],
            filter_text=body.filter_text,
            filter_col=body.filter_col,
            filter_op=body.filter_op,
            filter_val=body.filter_val,
            sort_col=body.sort_col,
            sort_desc=body.sort_desc,
        )
        columns = _profile_table(headers, filtered_rows)
        pivot_rows = _compute_pivot(
            headers,
            filtered_rows,
            group_by=body.group_by,
            value_col=body.value_col,
            agg=body.agg,
            top_n=body.top_n,
        )
        chart_title = f"{ds['title']} - {sname} ({body.agg})"
        chart_svg = _render_chart_svg(pivot_rows, chart_type=body.chart_type, title=chart_title)

        insight = ""
        if pivot_rows:
            top_item = pivot_rows[0]
            insight = f"共筛选 {len(filtered_rows)} 行数据；当前透视排名首位为「{top_item['group']}」（{body.agg}={top_item['value']}，样本数 {top_item['count']}）。"
            if body.with_insight and ctx.llm.is_configured():
                try:
                    prompt = (
                        f"请用2~3句中文总结以下数据透视结果的关键发现与建议：\n"
                        f"数据集：{ds['title']} / 工作表：{sname}\n指标：{body.agg}({body.value_col or '计数'}) 按 {body.group_by}\n"
                        f"结果：{json.dumps(pivot_rows[:12], ensure_ascii=False)}"
                    )
                    resp = ctx.llm.chat([{"role": "user", "content": prompt}], temperature=0.2)
                    if resp.get("ok") and resp.get("content"):
                        insight = str(resp["content"]).strip()
                except Exception:
                    pass

        max_preview = _cfg_int(ctx, "max_preview_rows", 200, 20, 1000)
        return ok_response(
            {
                "job_id": body.job_id,
                "sheet_name": sname,
                "headers": headers,
                "columns": columns,
                "filtered_count": len(filtered_rows),
                "preview_rows": filtered_rows[:max_preview],
                "rows": pivot_rows,
                "chart_svg": chart_svg,
                "insight": insight,
            }
        )

    @router.post("/export")
    def export_data(body: ExportRequest):
        ds = _load_dataset(ctx, body.job_id)
        sheets = ds["sheets"]
        sname = body.sheet_name if body.sheet_name in sheets else list(sheets.keys())[0]
        sheet = sheets[sname]
        filtered_rows = _filter_and_sort_rows(sheet["headers"], sheet["rows"], filter_text=body.filter_text)

        if body.use_pivot or body.format == "svg":
            pivot_rows = _compute_pivot(
                sheet["headers"],
                filtered_rows,
                group_by=body.group_by,
                value_col=body.value_col,
                agg=body.agg,
                top_n=50,
            )
            export_headers = [body.group_by or sheet["headers"][0], "记录数", f"{body.agg}({body.value_col or 'count'})"]
            export_rows = [[r["group"], r["count"], r["value"]] for r in pivot_rows]
        else:
            pivot_rows = []
            export_headers = sheet["headers"]
            export_rows = filtered_rows

        out_path = safe_join(_outputs_dir(ctx), f"{body.job_id}.{body.format}")
        if body.format == "svg":
            svg = _render_chart_svg(pivot_rows, chart_type=body.chart_type, title=f"{ds['title']} - {sname}")
            atomic_write_text(out_path, svg)
        elif body.format == "md":
            md = _rows_to_markdown(export_headers, export_rows)
            atomic_write_text(out_path, md)
        elif body.format == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow([_safe_csv_cell(h) for h in export_headers])
            for r in export_rows:
                writer.writerow([_safe_csv_cell(c) for c in r])
            atomic_write_bytes(out_path, buf.getvalue().encode("utf-8-sig"))
        else:
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = sname[:31] or "Sheet1"
            ws.append(export_headers)
            for r in export_rows:
                typed = []
                for c in r:
                    num = _try_float(c)
                    typed.append(num if num is not None and _NUM_RE.match(str(c).strip()) else _safe_csv_cell(c))
                ws.append(typed)
            bio = io.BytesIO()
            wb.save(bio)
            wb.close()
            atomic_write_bytes(out_path, bio.getvalue())

        return ok_response(
            {
                "job_id": body.job_id,
                "format": body.format,
                "download_url": f"/api/v1/plugins/data-studio/files/{body.job_id}?format={body.format}",
            }
        )

    @router.post("/save-to-vault")
    def save_to_vault(body: SaveToVaultRequest):
        ds = _load_dataset(ctx, body.job_id)
        sheets = ds["sheets"]
        sname = body.sheet_name if body.sheet_name in sheets else list(sheets.keys())[0]
        sheet = sheets[sname]
        pivot_rows = _compute_pivot(
            sheet["headers"],
            sheet["rows"],
            group_by=body.group_by,
            value_col=body.value_col,
            agg=body.agg,
            top_n=25,
        )
        piv_headers = [body.group_by or sheet["headers"][0], "记录数", f"{body.agg}({body.value_col or 'count'})"]
        piv_md = _rows_to_markdown(piv_headers, [[r["group"], r["count"], r["value"]] for r in pivot_rows])

        attachment_id: str | None = None
        attachment_url: str | None = None
        if body.attach_svg:
            svg = _render_chart_svg(pivot_rows, chart_type=body.chart_type, title=body.title)
            png_bytes = _svg_to_png_bytes(svg)
            uploaded = ctx.attachments.upload(
                filename=f"chart_{body.job_id}.png",
                content_type="image/png",
                data=png_bytes,
            )
            attachment_id = uploaded["id"]
            attachment_url = uploaded["url"]

        md_parts = [f"## 📊 {body.title}", ""]
        if body.summary_note.strip():
            md_parts.extend(["### 分析洞察", body.summary_note.strip(), ""])
        if attachment_url:
            md_parts.extend(["### 可视化图表", f"![{body.title}]({attachment_url})", ""])
        md_parts.extend([f"### 透视结果表（来源：{ds['filename']} / {sname}）", piv_md])
        content = "\n".join(md_parts)
        tags = [t.strip() for t in body.tags if str(t).strip()] or ["数据分析"]

        if body.target == "record":
            created = ctx.records.create_record(
                RecordCreate(
                    type="note",
                    title=body.title.strip(),
                    content=content,
                    tags=tags,
                    status="active",
                    source="manual",
                    attachments=[attachment_id] if attachment_id else [],
                )
            )
            return ok_response(
                {
                    "entity_type": "record",
                    "entity_id": created["id"],
                    "title": created["title"],
                    "attachment_id": attachment_id,
                    "attachment_url": attachment_url,
                }
            )

        created = ctx.knowledge.create_article(
            KnowledgeCreate(
                type="article",
                title=body.title.strip(),
                content=content,
                tags=tags,
            )
        )
        return ok_response(
            {
                "entity_type": "knowledge",
                "entity_id": created["id"],
                "title": created["title"],
                "attachment_id": attachment_id,
                "attachment_url": attachment_url,
            }
        )

    ctx.include_router(router)
