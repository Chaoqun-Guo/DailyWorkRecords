"""PDF Toolkit plugin backend: BentoPDF-inspired privacy-first local PDF workbench."""

from __future__ import annotations

import base64
import html
import io
import json
import re
import threading
import uuid
import zipfile
from pathlib import Path
from typing import Any, Literal

import pymupdf
from fastapi import File, Form, Query, Response, UploadFile
from fastapi.responses import FileResponse
from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.common import ok_response
from app.schemas.knowledge import KnowledgeCreate
from app.schemas.record import RecordCreate
from app.utils.file_utils import atomic_write_bytes, atomic_write_text, safe_join
from app.utils.time_utils import now_iso

_LOCK = threading.RLock()


class TextToPdfRequest(BaseModel):
    title: str = Field(default="导出文档", max_length=150)
    content: str = Field(..., min_length=1)
    is_html: bool = False
    page_size: Literal["a4", "letter"] = "a4"


class SaveToVaultRequest(BaseModel):
    job_id: str | None = None
    target: Literal["knowledge", "record"] = "knowledge"
    title: str = Field(..., min_length=1, max_length=200)
    text_content: str = ""
    tags: list[str] = Field(default_factory=list)


class BatchHistoryRequest(BaseModel):
    action: Literal["delete"] = "delete"
    job_ids: list[str] = Field(default_factory=list)


def _cfg_int(ctx: PluginContext, key: str, default: int, min_val: int = 1, max_val: int = 500) -> int:
    try:
        val = int(ctx.config.get(key, default) or default)
    except (TypeError, ValueError):
        val = default
    return max(min_val, min(max_val, val))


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


def _record_job(
    ctx: PluginContext,
    *,
    tool: str,
    title: str,
    filename: str,
    mime_type: str,
    data: bytes,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist output artifact under plugin data_dir and append bounded history entry."""
    job_id = uuid.uuid4().hex[:12]
    safe_name = re.sub(r"[^a-zA-Z0-9._\-\u4e00-\u9fff]+", "_", Path(filename).name).strip("._") or f"{job_id}.bin"
    # Leave space for the job prefix and the atomic writer's temporary suffix.
    if len(safe_name.encode("utf-8")) > 200:
        stem, suffix = Path(safe_name).stem, Path(safe_name).suffix
        safe_name = stem.encode("utf-8")[:200 - len(suffix.encode("utf-8"))].decode("utf-8", "ignore") + suffix
    stored_name = f"{job_id}_{safe_name}"
    out_dir = _outputs_dir(ctx)
    target_path = safe_join(out_dir, stored_name)
    atomic_write_bytes(target_path, data)

    entry: dict[str, Any] = {
        "job_id": job_id,
        "tool": tool,
        "title": title,
        "filename": safe_name,
        "stored_name": stored_name,
        "mime_type": mime_type,
        "size_bytes": len(data),
        "created_at": now_iso(ctx.settings.tz),
        "download_url": f"/api/v1/plugins/{ctx.plugin_id}/files/{job_id}",
        **(extra or {}),
    }

    max_hist = _cfg_int(ctx, "max_history", 30, min_val=5, max_val=100)
    with _LOCK:
        hist = _load_history(ctx)
        hist.insert(0, entry)
        kept = hist[:max_hist]
        evicted = hist[max_hist:]
        _save_history(ctx, kept)
        for old in evicted:
            old_name = old.get("stored_name")
            if old_name:
                try:
                    p = safe_join(out_dir, old_name)
                    if p.is_file():
                        p.unlink()
                except Exception:
                    pass
    return entry


def _read_upload_bytes(upload: UploadFile, max_bytes: int) -> bytes:
    data = upload.file.read(max_bytes + 1)
    if not data:
        raise AppError("E-3001", f"上传文件 {upload.filename or ''} 为空", status_code=400)
    if len(data) > max_bytes:
        mb = max_bytes // (1024 * 1024)
        raise AppError("E-4002", f"文件超过大小限制 ({mb} MB)", status_code=413)
    return data


def _parse_pdf(data: bytes) -> pymupdf.Document:
    if not data.startswith(b"%PDF-"):
        raise AppError("E-4001", "上传文件不是合法的 PDF 文档", status_code=400)
    try:
        return pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise AppError("E-4001", "无法解析 PDF 文档，请检查文件是否完整", status_code=400) from exc


def _open_pdf_bytes(data: bytes, password: str = "") -> pymupdf.Document:
    doc = _parse_pdf(data)
    if doc.needs_pass:
        if not password or doc.authenticate(password) <= 0:
            doc.close()
            raise AppError("E-4003", "该 PDF 已加密，请提供正确的打开密码", status_code=403)
    return doc


def _parse_page_spec(spec: str, total_pages: int, *, default_all: bool = True) -> list[int]:
    """Parse 1-based page specification like '1-3, 5, 8-10' into sorted unique 0-based indices."""
    raw = (spec or "").strip()
    if not raw:
        if not default_all:
            raise AppError("E-3001", "请填写目标页码范围", status_code=400)
        return list(range(total_pages))
    indices: list[int] = []
    seen: set[int] = set()
    for part in raw.replace("，", ",").split(","):
        tok = part.strip()
        if not tok:
            continue
        if "-" in tok:
            bounds = tok.split("-", 1)
            try:
                start = int(bounds[0].strip())
                end = int(bounds[1].strip())
            except ValueError as exc:
                raise AppError("E-3001", f"页码范围格式无效: {tok}", status_code=400) from exc
            if start < 1 or end < 1 or start > total_pages or end > total_pages or start > end:
                raise AppError("E-3001", f"页码范围越界 (总页数 {total_pages}): {tok}", status_code=400)
            for pno in range(start - 1, end):
                if pno not in seen:
                    seen.add(pno)
                    indices.append(pno)
        else:
            try:
                pno = int(tok) - 1
            except ValueError as exc:
                raise AppError("E-3001", f"页码格式无效: {tok}", status_code=400) from exc
            if pno < 0 or pno >= total_pages:
                raise AppError("E-3001", f"页码 {pno + 1} 越界 (总页数 {total_pages})", status_code=400)
            if pno not in seen:
                seen.add(pno)
                indices.append(pno)
    if not indices:
        raise AppError("E-3001", "未解析到有效页码", status_code=400)
    return indices


def _parse_hex_rgb(hex_color: str, default: tuple[float, float, float] = (0.35, 0.35, 0.35)) -> tuple[float, float, float]:
    val = (hex_color or "").strip().lstrip("#")
    if len(val) == 3:
        val = "".join(c * 2 for c in val)
    if len(val) != 6:
        return default
    try:
        return (int(val[0:2], 16) / 255.0, int(val[2:4], 16) / 255.0, int(val[4:6], 16) / 255.0)
    except ValueError:
        return default


def _render_thumbs(doc: pymupdf.Document, max_pages: int = 12, dpi: int = 72) -> list[dict[str, Any]]:
    thumbs: list[dict[str, Any]] = []
    limit = min(len(doc), max_pages)
    for idx in range(limit):
        page = doc[idx]
        pix = page.get_pixmap(dpi=dpi)
        b64 = base64.b64encode(pix.tobytes("png")).decode("ascii")
        thumbs.append({
            "page_num": idx + 1,
            "width": round(page.rect.width, 1),
            "height": round(page.rect.height, 1),
            "rotation": int(page.rotation or 0),
            "thumb_b64": f"data:image/png;base64,{b64}",
        })
    return thumbs


def _simple_md_to_html(md_text: str, title: str) -> str:
    """Convert Markdown text safely into printable HTML for PyMuPDF Story."""
    lines = (md_text or "").replace("\r\n", "\n").split("\n")
    out: list[str] = [f"<h1>{html.escape(title)}</h1>"]
    in_ul = False
    for raw in lines:
        s = raw.strip()
        if not s:
            if in_ul:
                out.append("</ul>")
                in_ul = False
            continue
        if s.startswith("### "):
            if in_ul:
                out.append("</ul>")
                in_ul = False
            out.append(f"<h3>{html.escape(s[4:])}</h3>")
        elif s.startswith("## "):
            if in_ul:
                out.append("</ul>")
                in_ul = False
            out.append(f"<h2>{html.escape(s[3:])}</h2>")
        elif s.startswith("# "):
            if in_ul:
                out.append("</ul>")
                in_ul = False
            out.append(f"<h1>{html.escape(s[2:])}</h1>")
        elif s.startswith(("- ", "* ")):
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append(f"<li>{html.escape(s[2:])}</li>")
        elif s.startswith("> "):
            if in_ul:
                out.append("</ul>")
                in_ul = False
            out.append(f"<blockquote>{html.escape(s[2:])}</blockquote>")
        else:
            if in_ul:
                out.append("</ul>")
                in_ul = False
            out.append(f"<p>{html.escape(s)}</p>")
    if in_ul:
        out.append("</ul>")
    return "\n".join(out)


def _insert_cjk_text(
    page: pymupdf.Page,
    pos: tuple[float, float] | pymupdf.Point,
    text: str,
    *,
    fontsize: float = 12,
    color: tuple[float, float, float] = (0.2, 0.2, 0.2),
    fill_opacity: float = 1.0,
    morph: tuple[pymupdf.Point, pymupdf.Matrix] | None = None,
) -> None:
    kwargs: dict[str, Any] = {
        "fontname": "china-ss",
        "fontsize": fontsize,
        "color": color,
        "fill_opacity": fill_opacity,
    }
    if morph is not None:
        kwargs["morph"] = morph
    try:
        page.insert_text(pos, text, **kwargs)
    except Exception:
        kwargs["fontname"] = "helv"
        page.insert_text(pos, text, **kwargs)


def register(ctx: PluginContext) -> None:
    """Register BentoPDF-style PDF Toolkit endpoints."""
    router = ctx.create_router()

    def _max_bytes() -> int:
        return _cfg_int(ctx, "max_file_mb", 50, min_val=1, max_val=200) * 1024 * 1024

    @router.get("/history")
    def get_history(q: str = Query(default=""), tool: str = Query(default=""), compact: bool = False) -> dict[str, Any]:
        with _LOCK:
            hist = _load_history(ctx)
        items = hist
        t_kw = tool.strip().lower()
        if t_kw:
            items = [h for h in items if str(h.get("tool") or "").lower() == t_kw]
        q_kw = q.strip().lower()
        if q_kw:
            items = [
                h
                for h in items
                if q_kw in str(h.get("title") or "").lower()
                or q_kw in str(h.get("filename") or "").lower()
                or q_kw in str(h.get("tool") or "").lower()
            ]
        if compact:
            # The list only needs metadata. Preserve full responses for existing clients.
            items = [{k: v for k, v in h.items() if k not in ("thumbs", "text_content")} for h in items]
        return ok_response({"items": items, "total": len(items)})

    @router.post("/history/batch")
    def batch_history(req: BatchHistoryRequest) -> dict[str, Any]:
        ids = {str(x).strip() for x in req.job_ids if str(x).strip()}
        if not ids:
            raise AppError("E-3001", "请选择至少一条历史记录", status_code=400)
        out_dir = _outputs_dir(ctx)
        deleted: list[str] = []
        with _LOCK:
            hist = _load_history(ctx)
            remaining: list[dict[str, Any]] = []
            for item in hist:
                jid = str(item.get("job_id") or "")
                if jid in ids:
                    deleted.append(jid)
                    sname = item.get("stored_name")
                    if sname:
                        try:
                            p = safe_join(out_dir, sname)
                            if p.is_file():
                                p.unlink()
                        except Exception:
                            pass
                else:
                    remaining.append(item)
            _save_history(ctx, remaining)
        return ok_response({"deleted": deleted, "count": len(deleted)})

    @router.delete("/history/{job_id}")
    def delete_history_item(job_id: str) -> dict[str, Any]:
        out_dir = _outputs_dir(ctx)
        with _LOCK:
            hist = _load_history(ctx)
            target = next((h for h in hist if h.get("job_id") == job_id), None)
            if not target:
                raise AppError("E-2001", "历史产出记录不存在", status_code=404)
            next_hist = [h for h in hist if h.get("job_id") != job_id]
            _save_history(ctx, next_hist)
            if target.get("stored_name"):
                p = safe_join(out_dir, target["stored_name"])
                if p.is_file():
                    p.unlink()
        return ok_response({"deleted": job_id})

    @router.delete("/history")
    def clear_history() -> dict[str, Any]:
        out_dir = _outputs_dir(ctx)
        with _LOCK:
            hist = _load_history(ctx)
            for item in hist:
                sname = item.get("stored_name")
                if sname:
                    try:
                        p = safe_join(out_dir, sname)
                        if p.is_file():
                            p.unlink()
                    except Exception:
                        pass
            _save_history(ctx, [])
        return ok_response({"cleared": len(hist)})

    @router.get("/files/{job_id}")
    def download_job_file(job_id: str, inline: bool = Query(default=False)) -> FileResponse:
        with _LOCK:
            hist = _load_history(ctx)
        target = next((h for h in hist if h.get("job_id") == job_id), None)
        if not target:
            raise AppError("E-2001", "文件不存在或已过期", status_code=404)
        fpath = safe_join(_outputs_dir(ctx), target["stored_name"])
        if not fpath.is_file():
            raise AppError("E-2001", "文件在磁盘上不存在", status_code=404)
        disp = "inline" if inline else "attachment"
        return FileResponse(
            path=fpath,
            media_type=target.get("mime_type") or "application/octet-stream",
            filename=target.get("filename") or fpath.name,
            content_disposition_type=disp,
        )

    @router.get("/vault-sources")
    def list_vault_sources() -> dict[str, Any]:
        recs = ctx.records.list_records(limit=15, offset=0).get("items", [])
        kbs = ctx.knowledge.list_articles(page=1, page_size=15).get("items", [])
        return ok_response({
            "records": [{"id": r["id"], "title": r["title"], "updated_at": r.get("updated_at")} for r in recs],
            "knowledge": [{"id": k["id"], "title": k["title"], "updated_at": k.get("updated_at")} for k in kbs],
        })

    @router.get("/vault-source/{entity_type}/{entity_id}")
    def read_vault_source(entity_type: Literal["record", "knowledge"], entity_id: str) -> dict[str, Any]:
        if entity_type == "record":
            r = ctx.records.get_record(entity_id)
            return ok_response({"title": r["title"], "content": r.get("content") or ""})
        k = ctx.knowledge.get_article(entity_id)
        return ok_response({"title": k["title"], "content": k.get("content") or ""})

    @router.post("/inspect")
    def inspect_pdf(
        file: UploadFile = File(...),
        password: str = Form(default=""),
        max_thumbs: int = Form(default=12),
    ) -> dict[str, Any]:
        raw = _read_upload_bytes(file, _max_bytes())
        probe = _parse_pdf(raw)
        was_encrypted = bool(probe.is_encrypted)
        if probe.needs_pass:
            if not password or probe.authenticate(password) <= 0:
                probe.close()
                return ok_response({
                    "filename": Path(file.filename or "document.pdf").name,
                    "size_bytes": len(raw),
                    "is_encrypted": True,
                    "locked": True,
                    "page_count": 0,
                    "metadata": {},
                    "toc": [],
                    "pages": [],
                    "form_fields": [],
                })
        try:
            thumbs = _render_thumbs(probe, max_pages=max(1, min(30, max_thumbs)), dpi=72)
            form_fields: list[dict[str, Any]] = []
            for p_idx in range(len(probe)):
                page = probe[p_idx]
                for w in page.widgets():
                    form_fields.append({
                        "page_num": p_idx + 1,
                        "name": w.field_name or f"field_{p_idx}_{len(form_fields)}",
                        "type": w.field_type_string or "Text",
                        "value": str(w.field_value or ""),
                    })
            toc = [{"level": lvl, "title": t, "page": pg} for lvl, t, pg in (probe.get_toc() or [])[:50]]
            return ok_response({
                "filename": Path(file.filename or "document.pdf").name,
                "size_bytes": len(raw),
                "is_encrypted": was_encrypted,
                "locked": False,
                "page_count": len(probe),
                "metadata": probe.metadata or {},
                "toc": toc,
                "pages": thumbs,
                "form_fields": form_fields,
            })
        finally:
            probe.close()

    @router.post("/render-page")
    def render_single_page(
        file: UploadFile = File(...),
        page: int = Form(default=1),
        dpi: int = Form(default=150),
        password: str = Form(default=""),
    ) -> dict[str, Any]:
        raw = _read_upload_bytes(file, _max_bytes())
        doc = _open_pdf_bytes(raw, password=password)
        try:
            total = len(doc)
            if page < 1 or page > total:
                raise AppError("E-3001", f"页码越界 (1-{total})", status_code=400)
            p_obj = doc[page - 1]
            eff_dpi = max(72, min(300, int(dpi)))
            pix = p_obj.get_pixmap(dpi=eff_dpi)
            b64 = base64.b64encode(pix.tobytes("png")).decode("ascii")
            return ok_response({
                "page_num": page,
                "page_count": total,
                "width": round(p_obj.rect.width, 1),
                "height": round(p_obj.rect.height, 1),
                "image_b64": f"data:image/png;base64,{b64}",
            })
        finally:
            doc.close()

    @router.post("/organize")
    def organize_pdf(
        action: Literal["merge", "split", "extract", "delete_pages", "reorder_rotate", "nup"] = Form(...),
        files: list[UploadFile] = File(...),
        page_spec: str = Form(default=""),
        split_chunk: int = Form(default=1),
        order_spec: str = Form(default=""),
        rotations_json: str = Form(default="{}"),
        nup_layout: Literal["2", "4", "6", "9"] = Form(default="4"),
        landscape: bool = Form(default=False),
        draw_border: bool = Form(default=True),
        keep_bookmarks: bool = Form(default=True),
        password: str = Form(default=""),
    ) -> dict[str, Any]:
        max_b = _max_bytes()
        if action == "merge":
            if len(files) < 2:
                raise AppError("E-3001", "合并 PDF 至少需要上传 2 个文件", status_code=400)
            merged = pymupdf.open()
            merged_toc: list[list[Any]] = []
            try:
                for up in files:
                    raw = _read_upload_bytes(up, max_b)
                    src = _open_pdf_bytes(raw, password=password)
                    page_offset = len(merged)
                    merged.insert_pdf(src)
                    if keep_bookmarks:
                        for lvl, title, pg in src.get_toc() or []:
                            merged_toc.append([lvl, title, pg + page_offset])
                    src.close()
                if keep_bookmarks and merged_toc:
                    merged.set_toc(merged_toc)
                out_bytes = merged.tobytes(garbage=3, deflate=True)
                thumbs = _render_thumbs(merged, max_pages=8)
                pcount = len(merged)
            finally:
                merged.close()
            job = _record_job(
                ctx,
                tool="merge",
                title=f"合并 {len(files)} 个 PDF ({pcount} 页)",
                filename="merged.pdf",
                mime_type="application/pdf",
                data=out_bytes,
                extra={"page_count": pcount, "thumbs": thumbs},
            )
            return ok_response(job, message="PDF 合并完成")

        raw = _read_upload_bytes(files[0], max_b)
        src = _open_pdf_bytes(raw, password=password)
        base_stem = Path(files[0].filename or "document.pdf").stem
        try:
            total = len(src)
            if action == "split":
                chunk = max(1, min(total, int(split_chunk or 1)))
                zbuf = io.BytesIO()
                parts = 0
                with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    if page_spec.strip():
                        for idx, seg in enumerate(page_spec.replace("，", ",").split(","), 1):
                            seg_clean = seg.strip()
                            if not seg_clean:
                                continue
                            pages = _parse_page_spec(seg_clean, total, default_all=False)
                            sub = pymupdf.open()
                            for pno in pages:
                                sub.insert_pdf(src, from_page=pno, to_page=pno)
                            zf.writestr(f"{base_stem}_part{idx}.pdf", sub.tobytes())
                            sub.close()
                            parts += 1
                    else:
                        for idx, start in enumerate(range(0, total, chunk), 1):
                            end = min(total - 1, start + chunk - 1)
                            sub = pymupdf.open()
                            sub.insert_pdf(src, from_page=start, to_page=end)
                            zf.writestr(f"{base_stem}_p{start + 1}-{end + 1}.pdf", sub.tobytes())
                            sub.close()
                            parts += 1
                if parts == 0:
                    raise AppError("E-3001", "未产生拆分文件，请检查页码参数", status_code=400)
                job = _record_job(
                    ctx,
                    tool="split",
                    title=f"拆分 {base_stem}.pdf → {parts} 份",
                    filename=f"{base_stem}_split.zip",
                    mime_type="application/zip",
                    data=zbuf.getvalue(),
                    extra={"parts": parts, "page_count": total},
                )
                return ok_response(job, message=f"已拆分为 {parts} 份 PDF 打包")

            if action == "extract":
                pages = _parse_page_spec(page_spec, total, default_all=False)
                out = pymupdf.open()
                try:
                    for pno in pages:
                        out.insert_pdf(src, from_page=pno, to_page=pno)
                    out_bytes = out.tobytes(garbage=3, deflate=True)
                    thumbs = _render_thumbs(out, max_pages=8)
                finally:
                    out.close()
                job = _record_job(
                    ctx,
                    tool="extract",
                    title=f"提取 {len(pages)} 页 ← {base_stem}.pdf",
                    filename=f"{base_stem}_extracted.pdf",
                    mime_type="application/pdf",
                    data=out_bytes,
                    extra={"page_count": len(pages), "thumbs": thumbs},
                )
                return ok_response(job, message=f"已提取 {len(pages)} 页")

            if action == "delete_pages":
                to_del = set(_parse_page_spec(page_spec, total, default_all=False))
                kept = [i for i in range(total) if i not in to_del]
                if not kept:
                    raise AppError("E-3001", "不能删除全部页面，至少保留 1 页", status_code=400)
                out = pymupdf.open()
                try:
                    for pno in kept:
                        out.insert_pdf(src, from_page=pno, to_page=pno)
                    out_bytes = out.tobytes(garbage=3, deflate=True)
                    thumbs = _render_thumbs(out, max_pages=8)
                finally:
                    out.close()
                job = _record_job(
                    ctx,
                    tool="delete_pages",
                    title=f"删除 {len(to_del)} 页（剩余 {len(kept)} 页）",
                    filename=f"{base_stem}_trimmed.pdf",
                    mime_type="application/pdf",
                    data=out_bytes,
                    extra={"page_count": len(kept), "thumbs": thumbs},
                )
                return ok_response(job, message=f"已删除 {len(to_del)} 页")

            if action == "reorder_rotate":
                try:
                    rot_map = json.loads(rotations_json or "{}")
                    if not isinstance(rot_map, dict):
                        rot_map = {}
                except Exception:
                    rot_map = {}
                all_rot = int(rot_map.get("all", 0) or 0)

                if order_spec.strip():
                    new_order: list[int] = []
                    for tok in order_spec.replace("，", ",").split(","):
                        if not tok.strip():
                            continue
                        try:
                            idx = int(tok.strip()) - 1
                        except ValueError as exc:
                            raise AppError("E-3001", f"重排页码无效: {tok}", status_code=400) from exc
                        if idx < 0 or idx >= total:
                            raise AppError("E-3001", f"重排页码越界: {idx + 1}", status_code=400)
                        new_order.append(idx)
                else:
                    new_order = list(range(total))
                if not new_order:
                    raise AppError("E-3001", "新页面顺序不能为空", status_code=400)

                out = pymupdf.open()
                try:
                    for pos, orig_idx in enumerate(new_order):
                        out.insert_pdf(src, from_page=orig_idx, to_page=orig_idx)
                        p = out[pos]
                        delta = int(rot_map.get(str(orig_idx + 1), all_rot) or 0)
                        if delta:
                            p.set_rotation((int(p.rotation or 0) + delta) % 360)
                    out_bytes = out.tobytes(garbage=3, deflate=True)
                    thumbs = _render_thumbs(out, max_pages=8)
                finally:
                    out.close()
                job = _record_job(
                    ctx,
                    tool="reorder_rotate",
                    title=f"重排与旋转 {base_stem}.pdf ({len(new_order)} 页)",
                    filename=f"{base_stem}_reordered.pdf",
                    mime_type="application/pdf",
                    data=out_bytes,
                    extra={"page_count": len(new_order), "thumbs": thumbs},
                )
                return ok_response(job, message="页面重排与旋转完成")

            # nup
            grid_map = {"2": (2, 1), "4": (2, 2), "6": (3, 2), "9": (3, 3)}
            cols, rows = grid_map[nup_layout]
            if landscape and cols < rows:
                cols, rows = rows, cols
            pw, ph = (842.0, 595.0) if landscape else (595.0, 842.0)
            per_sheet = cols * rows
            margin = 16.0
            cell_w = (pw - margin * (cols + 1)) / cols
            cell_h = (ph - margin * (rows + 1)) / rows
            out = pymupdf.open()
            try:
                for start in range(0, total, per_sheet):
                    sheet = out.new_page(width=pw, height=ph)
                    for offset in range(per_sheet):
                        src_idx = start + offset
                        if src_idx >= total:
                            break
                        c_idx = offset % cols
                        r_idx = offset // cols
                        x0 = margin + c_idx * (cell_w + margin)
                        y0 = margin + r_idx * (cell_h + margin)
                        rect = pymupdf.Rect(x0, y0, x0 + cell_w, y0 + cell_h)
                        sheet.show_pdf_page(rect, src, src_idx)
                        if draw_border:
                            sheet.draw_rect(rect, color=(0.75, 0.78, 0.85), width=0.6)
                out_bytes = out.tobytes(garbage=3, deflate=True)
                thumbs = _render_thumbs(out, max_pages=6)
                pcount = len(out)
            finally:
                out.close()
            job = _record_job(
                ctx,
                tool="nup",
                title=f"{nup_layout}合1 拼版 {base_stem}.pdf ({pcount} 张)",
                filename=f"{base_stem}_{nup_layout}up.pdf",
                mime_type="application/pdf",
                data=out_bytes,
                extra={"page_count": pcount, "thumbs": thumbs},
            )
            return ok_response(job, message="多页合一拼版完成")
        finally:
            src.close()

    @router.post("/edit")
    def edit_pdf(
        action: Literal[
            "page_numbers",
            "watermark",
            "header_footer",
            "crop",
            "color_transform",
            "fill_flatten",
            "sign",
        ] = Form(...),
        file: UploadFile = File(...),
        password: str = Form(default=""),
        page_spec: str = Form(default=""),
        # page_numbers
        position: str = Form(default="bottom-center"),
        format_tpl: str = Form(default="第 {n} / {total} 页"),
        start_num: int = Form(default=1),
        font_size: float = Form(default=11.0),
        color_hex: str = Form(default="#334155"),
        # watermark
        watermark_text: str = Form(default="内部资料 请勿外传"),
        opacity: float = Form(default=0.25),
        angle: float = Form(default=-35.0),
        tiled: bool = Form(default=True),
        # header_footer
        header_text: str = Form(default=""),
        footer_text: str = Form(default=""),
        divider: bool = Form(default=True),
        # crop
        top_pct: float = Form(default=5.0),
        right_pct: float = Form(default=5.0),
        bottom_pct: float = Form(default=5.0),
        left_pct: float = Form(default=5.0),
        # color_transform
        color_mode: Literal["invert", "grayscale", "tint"] = Form(default="invert"),
        bg_hex: str = Form(default="#FFFBEB"),
        # fill_flatten
        fields_json: str = Form(default="{}"),
        flatten: bool = Form(default=True),
        # sign
        signature_b64: str = Form(default=""),
        stamp_text: str = Form(default=""),
        sign_page: int = Form(default=1),
        x_pct: float = Form(default=68.0),
        y_pct: float = Form(default=78.0),
        width_pct: float = Form(default=22.0),
    ) -> dict[str, Any]:
        raw = _read_upload_bytes(file, _max_bytes())
        doc = _open_pdf_bytes(raw, password=password)
        base_stem = Path(file.filename or "document.pdf").stem
        try:
            total = len(doc)
            target_pages = _parse_page_spec(page_spec, total, default_all=True)
            rgb = _parse_hex_rgb(color_hex)

            if action == "page_numbers":
                fsize = max(7.0, min(36.0, float(font_size or 11.0)))
                for idx in target_pages:
                    p = doc[idx]
                    r = p.rect
                    num = int(start_num) + idx
                    label = format_tpl.replace("{n}", str(num)).replace("{total}", str(total))
                    est_w = len(label) * fsize * 0.6
                    margin_x = 34.0
                    margin_y = 24.0
                    if "left" in position:
                        x = margin_x
                    elif "right" in position:
                        x = max(margin_x, r.width - margin_x - est_w)
                    else:
                        x = max(margin_x, (r.width - est_w) / 2.0)
                    y = margin_y + fsize if position.startswith("top") else max(margin_y, r.height - margin_y)
                    _insert_cjk_text(p, (x, y), label, fontsize=fsize, color=rgb)
                title = f"添加页码 {base_stem}.pdf"
                out_name = f"{base_stem}_numbered.pdf"

            elif action == "watermark":
                wm = (watermark_text or "").strip()
                if not wm:
                    raise AppError("E-3001", "水印文字不能为空", status_code=400)
                fsize = max(10.0, min(96.0, float(font_size or 28.0)))
                op = max(0.05, min(0.9, float(opacity or 0.25)))
                mat = pymupdf.Matrix(float(angle or -35.0))
                for idx in target_pages:
                    p = doc[idx]
                    r = p.rect
                    if tiled:
                        step_x = max(160.0, len(wm) * fsize * 0.85 + 40.0)
                        step_y = max(130.0, fsize * 4.0)
                        y = 70.0
                        while y < r.height - 20.0:
                            x = 30.0
                            while x < r.width - 20.0:
                                _insert_cjk_text(
                                    p,
                                    (x, y),
                                    wm,
                                    fontsize=fsize,
                                    color=rgb,
                                    fill_opacity=op,
                                    morph=(pymupdf.Point(x, y), mat),
                                )
                                x += step_x
                            y += step_y
                    else:
                        cx = max(40.0, r.width / 2.0 - len(wm) * fsize * 0.35)
                        cy = r.height / 2.0
                        _insert_cjk_text(
                            p,
                            (cx, cy),
                            wm,
                            fontsize=fsize,
                            color=rgb,
                            fill_opacity=op,
                            morph=(pymupdf.Point(r.width / 2.0, r.height / 2.0), mat),
                        )
                title = f"添加水印「{wm[:16]}」{base_stem}.pdf"
                out_name = f"{base_stem}_watermarked.pdf"

            elif action == "header_footer":
                htxt = (header_text or "").strip()
                ftxt = (footer_text or "").strip()
                if not htxt and not ftxt:
                    raise AppError("E-3001", "页眉和页脚文字不能同时为空", status_code=400)
                fsize = max(7.0, min(24.0, float(font_size or 10.0)))
                for idx in target_pages:
                    p = doc[idx]
                    r = p.rect
                    if htxt:
                        _insert_cjk_text(p, (36.0, 26.0 + fsize), htxt.replace("{n}", str(idx + 1)).replace("{total}", str(total)), fontsize=fsize, color=rgb)
                        if divider:
                            p.draw_line((36.0, 32.0 + fsize), (r.width - 36.0, 32.0 + fsize), color=(0.8, 0.82, 0.86), width=0.6)
                    if ftxt:
                        fy = r.height - 22.0
                        if divider:
                            p.draw_line((36.0, fy - fsize - 6.0), (r.width - 36.0, fy - fsize - 6.0), color=(0.8, 0.82, 0.86), width=0.6)
                        _insert_cjk_text(p, (36.0, fy), ftxt.replace("{n}", str(idx + 1)).replace("{total}", str(total)), fontsize=fsize, color=rgb)
                title = f"页眉页脚 {base_stem}.pdf"
                out_name = f"{base_stem}_hf.pdf"

            elif action == "crop":
                tp = max(0.0, min(40.0, float(top_pct or 0.0))) / 100.0
                rp = max(0.0, min(40.0, float(right_pct or 0.0))) / 100.0
                bp = max(0.0, min(40.0, float(bottom_pct or 0.0))) / 100.0
                lp = max(0.0, min(40.0, float(left_pct or 0.0))) / 100.0
                if lp + rp >= 0.9 or tp + bp >= 0.9:
                    raise AppError("E-3001", "裁剪比例过大，剩余画面过小", status_code=400)
                for idx in target_pages:
                    p = doc[idx]
                    r = p.rect
                    new_box = pymupdf.Rect(
                        r.x0 + r.width * lp,
                        r.y0 + r.height * tp,
                        r.x1 - r.width * rp,
                        r.y1 - r.height * bp,
                    )
                    p.set_cropbox(new_box)
                title = f"裁剪页面 {base_stem}.pdf"
                out_name = f"{base_stem}_cropped.pdf"

            elif action == "color_transform":
                if color_mode == "tint":
                    bg_rgb = _parse_hex_rgb(bg_hex, default=(1.0, 0.98, 0.92))
                    for idx in target_pages:
                        p = doc[idx]
                        p.draw_rect(p.rect, fill=bg_rgb, color=None, overlay=False)
                else:
                    out = pymupdf.open()
                    try:
                        for idx in range(total):
                            p = doc[idx]
                            r = p.rect
                            if idx not in target_pages:
                                out.insert_pdf(doc, from_page=idx, to_page=idx)
                                continue
                            pix = p.get_pixmap(dpi=150)
                            im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
                            if color_mode == "invert":
                                im = ImageOps.invert(im)
                            elif color_mode == "grayscale":
                                im = ImageOps.grayscale(im).convert("RGB")
                            buf = io.BytesIO()
                            im.save(buf, format="PNG")
                            np = out.new_page(width=r.width, height=r.height)
                            np.insert_image(np.rect, stream=buf.getvalue())
                        doc.close()
                        doc = out
                    except Exception:
                        out.close()
                        raise
                title = f"色彩变换({color_mode}) {base_stem}.pdf"
                out_name = f"{base_stem}_{color_mode}.pdf"

            elif action == "fill_flatten":
                try:
                    fvals = json.loads(fields_json or "{}")
                    if not isinstance(fvals, dict):
                        fvals = {}
                except Exception:
                    fvals = {}
                if fvals:
                    for idx in range(total):
                        p = doc[idx]
                        for w in p.widgets():
                            if w.field_name in fvals:
                                w.field_value = str(fvals[w.field_name])
                                w.update()
                if flatten:
                    doc.bake()
                title = f"表单{'填充与' if fvals else ''}扁平化 {base_stem}.pdf"
                out_name = f"{base_stem}_flattened.pdf"

            else:  # sign
                sp = max(1, min(total, int(sign_page or 1)))
                p = doc[sp - 1]
                r = p.rect
                xp = max(2.0, min(90.0, float(x_pct or 68.0))) / 100.0
                yp = max(2.0, min(90.0, float(y_pct or 78.0))) / 100.0
                wp = max(8.0, min(60.0, float(width_pct or 22.0))) / 100.0
                box_w = r.width * wp
                box_h = box_w * 0.42
                x0 = min(r.width - box_w - 8.0, r.width * xp)
                y0 = min(r.height - box_h - 8.0, r.height * yp)
                sig_rect = pymupdf.Rect(x0, y0, x0 + box_w, y0 + box_h)

                sig_clean = (signature_b64 or "").strip()
                if sig_clean:
                    if "," in sig_clean and sig_clean.startswith("data:"):
                        sig_clean = sig_clean.split(",", 1)[1]
                    try:
                        sig_bytes = base64.b64decode(sig_clean)
                    except Exception as exc:
                        raise AppError("E-3001", "签名图像 Base64 编码无效", status_code=400) from exc
                    p.insert_image(sig_rect, stream=sig_bytes, keep_proportion=True)
                elif (stamp_text or "").strip():
                    st = stamp_text.strip()
                    p.draw_rect(sig_rect, color=rgb, width=1.6)
                    _insert_cjk_text(p, (x0 + 10.0, y0 + box_h * 0.62), st, fontsize=max(11.0, min(20.0, box_h * 0.45)), color=rgb)
                else:
                    raise AppError("E-3001", "请手写签名或输入印章签字文字", status_code=400)
                title = f"电子签章(第{sp}页) {base_stem}.pdf"
                out_name = f"{base_stem}_signed.pdf"

            out_bytes = doc.tobytes(garbage=3, deflate=True)
            thumbs = _render_thumbs(doc, max_pages=8)
            pcount = len(doc)
            job = _record_job(
                ctx,
                tool=action,
                title=title,
                filename=out_name,
                mime_type="application/pdf",
                data=out_bytes,
                extra={"page_count": pcount, "thumbs": thumbs},
            )
            return ok_response(job, message="PDF 编辑处理完成")
        finally:
            doc.close()

    @router.post("/convert/images-to-pdf")
    def images_to_pdf(
        files: list[UploadFile] = File(...),
        page_size: Literal["a4", "fit"] = Form(default="a4"),
        margin_pt: float = Form(default=18.0),
    ) -> dict[str, Any]:
        if not files:
            raise AppError("E-3001", "请至少上传 1 张图片", status_code=400)
        max_b = _max_bytes()
        doc = pymupdf.open()
        margin = max(0.0, min(72.0, float(margin_pt or 0.0)))
        try:
            for up in files:
                raw = _read_upload_bytes(up, max_b)
                try:
                    im = Image.open(io.BytesIO(raw))
                    im = ImageOps.exif_transpose(im)
                    if im.mode in ("RGBA", "LA", "P"):
                        bg = Image.new("RGB", im.size, (255, 255, 255))
                        if im.mode == "P":
                            im = im.convert("RGBA")
                        if "A" in im.getbands():
                            bg.paste(im, mask=im.split()[-1])
                        else:
                            bg.paste(im)
                        im = bg
                    elif im.mode != "RGB":
                        im = im.convert("RGB")
                except Exception as exc:
                    raise AppError("E-4001", f"无法解析图片 {up.filename or ''}: {exc}", status_code=400) from exc

                ibuf = io.BytesIO()
                im.save(ibuf, format="PNG")
                w_px, h_px = im.size
                if page_size == "fit":
                    pw = max(100.0, float(w_px) * 0.75 + margin * 2)
                    ph = max(100.0, float(h_px) * 0.75 + margin * 2)
                else:
                    pw, ph = (842.0, 595.0) if w_px > h_px else (595.0, 842.0)
                page = doc.new_page(width=pw, height=ph)
                rect = pymupdf.Rect(margin, margin, pw - margin, ph - margin)
                page.insert_image(rect, stream=ibuf.getvalue(), keep_proportion=True)

            out_bytes = doc.tobytes(garbage=3, deflate=True)
            thumbs = _render_thumbs(doc, max_pages=8)
            pcount = len(doc)
        finally:
            doc.close()

        job = _record_job(
            ctx,
            tool="images_to_pdf",
            title=f"{len(files)} 张图片合成 PDF ({pcount} 页)",
            filename="images_merged.pdf",
            mime_type="application/pdf",
            data=out_bytes,
            extra={"page_count": pcount, "thumbs": thumbs},
        )
        return ok_response(job, message="图片转 PDF 完成")

    @router.post("/convert/text-to-pdf")
    def text_to_pdf(req: TextToPdfRequest) -> dict[str, Any]:
        html_body = req.content if req.is_html else _simple_md_to_html(req.content, req.title)
        styled_html = (
            '<style>'
            'body { font-family: "china-ss", sans-serif; font-size: 11.5pt; line-height: 1.65; color: #1e293b; }'
            'h1 { font-size: 18pt; margin: 0 0 10pt 0; border-bottom: 1pt solid #cbd5e1; padding-bottom: 4pt; }'
            'h2 { font-size: 14pt; margin: 12pt 0 6pt 0; color: #0f172a; }'
            'h3 { font-size: 12pt; margin: 10pt 0 4pt 0; }'
            'p { margin: 0 0 7pt 0; }'
            'blockquote { border-left: 3pt solid #3b82f6; padding-left: 8pt; color: #475569; margin: 6pt 0; }'
            'ul { margin: 4pt 0 8pt 16pt; }'
            '</style>'
            f"{html_body}"
        )
        rect = pymupdf.paper_rect("letter" if req.page_size == "letter" else "a4")
        where = rect + (42, 42, -42, -42)
        story = pymupdf.Story(html=styled_html)
        out_buf = io.BytesIO()
        writer = pymupdf.DocumentWriter(out_buf)
        more = 1
        while more:
            dev = writer.begin_page(rect)
            more, _ = story.place(where)
            story.draw(dev, None)
            writer.end_page()
        writer.close()

        pdf_bytes = out_buf.getvalue()
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        try:
            thumbs = _render_thumbs(doc, max_pages=8)
            pcount = len(doc)
        finally:
            doc.close()

        safe_slug = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+", "_", req.title.strip())[:40] or "document"
        job = _record_job(
            ctx,
            tool="text_to_pdf",
            title=f"文档排版 PDF：{req.title.strip()[:30]}",
            filename=f"{safe_slug}.pdf",
            mime_type="application/pdf",
            data=pdf_bytes,
            extra={"page_count": pcount, "thumbs": thumbs},
        )
        return ok_response(job, message="Markdown/HTML 转 PDF 完成")

    @router.post("/convert/from-pdf")
    def convert_from_pdf(
        mode: Literal["images", "text", "markdown", "extract_images"] = Form(...),
        file: UploadFile = File(...),
        page_spec: str = Form(default=""),
        img_format: Literal["png", "jpg"] = Form(default="png"),
        dpi: int = Form(default=150),
        password: str = Form(default=""),
    ) -> dict[str, Any]:
        raw = _read_upload_bytes(file, _max_bytes())
        doc = _open_pdf_bytes(raw, password=password)
        base_stem = Path(file.filename or "document.pdf").stem
        try:
            total = len(doc)
            pages = _parse_page_spec(page_spec, total, default_all=True)

            if mode == "images":
                eff_dpi = max(72, min(300, int(dpi or 150)))
                previews: list[dict[str, Any]] = []
                if len(pages) == 1:
                    pix = doc[pages[0]].get_pixmap(dpi=eff_dpi)
                    if img_format == "jpg":
                        im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
                        buf = io.BytesIO()
                        im.save(buf, format="JPEG", quality=90)
                        data_bytes = buf.getvalue()
                        mime = "image/jpeg"
                        ext = "jpg"
                    else:
                        data_bytes = pix.tobytes("png")
                        mime = "image/png"
                        ext = "png"
                    previews.append({
                        "page_num": pages[0] + 1,
                        "thumb_b64": f"data:{mime};base64,{base64.b64encode(data_bytes).decode('ascii')}",
                    })
                    job = _record_job(
                        ctx,
                        tool="pdf_to_images",
                        title=f"PDF 转图片 (第{pages[0]+1}页)",
                        filename=f"{base_stem}_p{pages[0]+1}.{ext}",
                        mime_type=mime,
                        data=data_bytes,
                        extra={"page_count": 1, "thumbs": previews},
                    )
                    return ok_response(job, message="PDF 页面导出图片完成")

                zbuf = io.BytesIO()
                with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for idx, pno in enumerate(pages):
                        pix = doc[pno].get_pixmap(dpi=eff_dpi)
                        if img_format == "jpg":
                            im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
                            ib = io.BytesIO()
                            im.save(ib, format="JPEG", quality=90)
                            img_bytes = ib.getvalue()
                        else:
                            img_bytes = pix.tobytes("png")
                        zf.writestr(f"{base_stem}_p{pno+1}.{img_format}", img_bytes)
                        if idx < 6:
                            tpix = doc[pno].get_pixmap(dpi=72)
                            previews.append({
                                "page_num": pno + 1,
                                "thumb_b64": f"data:image/png;base64,{base64.b64encode(tpix.tobytes('png')).decode('ascii')}",
                            })
                job = _record_job(
                    ctx,
                    tool="pdf_to_images",
                    title=f"PDF 转图片 ({len(pages)} 页 ZIP)",
                    filename=f"{base_stem}_images.zip",
                    mime_type="application/zip",
                    data=zbuf.getvalue(),
                    extra={"page_count": len(pages), "thumbs": previews},
                )
                return ok_response(job, message=f"已导出 {len(pages)} 页图片压缩包")

            if mode in ("text", "markdown"):
                chunks: list[str] = []
                if mode == "markdown":
                    chunks.append(f"# {base_stem}\n")
                for pno in pages:
                    txt = (doc[pno].get_text("text") or "").strip()
                    if mode == "markdown":
                        chunks.append(f"## 第 {pno + 1} 页\n\n{txt}\n")
                    else:
                        chunks.append(f"=== Page {pno + 1} ===\n{txt}\n")
                combined = "\n".join(chunks).strip()
                ext = "md" if mode == "markdown" else "txt"
                mime = "text/markdown; charset=utf-8" if mode == "markdown" else "text/plain; charset=utf-8"
                job = _record_job(
                    ctx,
                    tool=f"pdf_to_{ext}",
                    title=f"提取{ 'Markdown' if mode == 'markdown' else '纯文本' } ← {base_stem}.pdf",
                    filename=f"{base_stem}.{ext}",
                    mime_type=mime,
                    data=combined.encode("utf-8"),
                    extra={"page_count": len(pages), "text_content": combined},
                )
                return ok_response(job, message="文本提取完成")

            # extract_images
            zbuf = io.BytesIO()
            img_count = 0
            seen_xrefs: set[int] = set()
            thumbs: list[dict[str, Any]] = []
            with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for pno in pages:
                    for info in doc[pno].get_images(full=True):
                        xref = info[0]
                        if xref in seen_xrefs:
                            continue
                        seen_xrefs.add(xref)
                        extracted = doc.extract_image(xref)
                        if not extracted or not extracted.get("image"):
                            continue
                        img_count += 1
                        iext = extracted.get("ext", "png")
                        ibytes = extracted["image"]
                        zf.writestr(f"{base_stem}_p{pno+1}_img{img_count}.{iext}", ibytes)
                        if len(thumbs) < 8:
                            try:
                                im = Image.open(io.BytesIO(ibytes))
                                im.thumbnail((220, 220))
                                tb = io.BytesIO()
                                im.convert("RGB").save(tb, format="PNG")
                                thumbs.append({
                                    "page_num": pno + 1,
                                    "thumb_b64": f"data:image/png;base64,{base64.b64encode(tb.getvalue()).decode('ascii')}",
                                })
                            except Exception:
                                pass
            if img_count == 0:
                raise AppError("E-2001", "选定页面中未发现内嵌栅格图片", status_code=404)
            job = _record_job(
                ctx,
                tool="extract_images",
                title=f"提取内嵌图片 {img_count} 张 ← {base_stem}.pdf",
                filename=f"{base_stem}_embedded_images.zip",
                mime_type="application/zip",
                data=zbuf.getvalue(),
                extra={"image_count": img_count, "thumbs": thumbs},
            )
            return ok_response(job, message=f"已提取 {img_count} 张内嵌图片")
        finally:
            doc.close()

    @router.post("/security")
    def pdf_security_optimize(
        action: Literal["compress", "encrypt", "decrypt", "metadata"] = Form(...),
        file: UploadFile = File(...),
        password: str = Form(default=""),
        level: Literal["low", "medium", "high"] = Form(default="medium"),
        user_password: str = Form(default=""),
        owner_password: str = Form(default=""),
        allow_print: bool = Form(default=True),
        allow_copy: bool = Form(default=True),
        meta_title: str = Form(default=""),
        meta_author: str = Form(default=""),
        meta_subject: str = Form(default=""),
        meta_keywords: str = Form(default=""),
        clear_all: bool = Form(default=False),
    ) -> dict[str, Any]:
        raw = _read_upload_bytes(file, _max_bytes())
        doc = _open_pdf_bytes(raw, password=password)
        base_stem = Path(file.filename or "document.pdf").stem
        orig_len = len(raw)
        try:
            if action == "compress":
                if level in ("medium", "high"):
                    doc.scrub(
                        metadata=False,
                        xml_metadata=True,
                        attached_files=False,
                        clean_pages=True,
                        redact_images=0,
                    )
                    max_side = 1400 if level == "medium" else 900
                    jpg_q = 75 if level == "medium" else 50
                    replaced: set[int] = set()
                    for pno in range(len(doc)):
                        for info in doc[pno].get_images(full=True):
                            xref = info[0]
                            if xref in replaced:
                                continue
                            replaced.add(xref)
                            try:
                                info_img = doc.extract_image(xref)
                                ibytes = info_img.get("image")
                                if not ibytes:
                                    continue
                                im = Image.open(io.BytesIO(ibytes))
                                if im.mode in ("RGBA", "LA", "P"):
                                    im = im.convert("RGB")
                                elif im.mode != "RGB":
                                    im = im.convert("RGB")
                                im.thumbnail((max_side, max_side))
                                jbuf = io.BytesIO()
                                im.save(jbuf, format="JPEG", quality=jpg_q, optimize=True)
                                if len(jbuf.getvalue()) < len(ibytes):
                                    doc[pno].replace_image(xref, stream=jbuf.getvalue())
                            except Exception:
                                continue
                out_bytes = doc.tobytes(garbage=4, deflate=True, clean=True)
                saved_pct = round(max(0.0, (orig_len - len(out_bytes)) / max(1, orig_len) * 100.0), 1)
                thumbs = _render_thumbs(doc, max_pages=6)
                job = _record_job(
                    ctx,
                    tool="compress",
                    title=f"压缩优化 {base_stem}.pdf (节省 {saved_pct}%)",
                    filename=f"{base_stem}_compressed.pdf",
                    mime_type="application/pdf",
                    data=out_bytes,
                    extra={
                        "page_count": len(doc),
                        "original_bytes": orig_len,
                        "saved_pct": saved_pct,
                        "thumbs": thumbs,
                    },
                )
                return ok_response(job, message=f"PDF 压缩完成，体积减少 {saved_pct}%")

            if action == "encrypt":
                upw = user_password.strip()
                opw = owner_password.strip() or upw
                if not upw and not owner_password.strip():
                    raise AppError("E-3001", "请至少设置打开密码或权限密码", status_code=400)
                perms = pymupdf.PDF_PERM_ACCESSIBILITY
                if allow_print:
                    perms |= pymupdf.PDF_PERM_PRINT
                if allow_copy:
                    perms |= pymupdf.PDF_PERM_COPY
                out_bytes = doc.tobytes(
                    encryption=pymupdf.PDF_ENCRYPT_AES_256,
                    user_pw=upw,
                    owner_pw=opw,
                    permissions=perms,
                    garbage=3,
                    deflate=True,
                )
                job = _record_job(
                    ctx,
                    tool="encrypt",
                    title=f"AES-256 加密 {base_stem}.pdf",
                    filename=f"{base_stem}_encrypted.pdf",
                    mime_type="application/pdf",
                    data=out_bytes,
                    extra={"page_count": len(doc), "is_encrypted": True},
                )
                return ok_response(job, message="PDF AES-256 加密完成")

            if action == "decrypt":
                out_bytes = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_NONE, garbage=3, deflate=True)
                thumbs = _render_thumbs(doc, max_pages=6)
                job = _record_job(
                    ctx,
                    tool="decrypt",
                    title=f"解密解锁 {base_stem}.pdf",
                    filename=f"{base_stem}_decrypted.pdf",
                    mime_type="application/pdf",
                    data=out_bytes,
                    extra={"page_count": len(doc), "is_encrypted": False, "thumbs": thumbs},
                )
                return ok_response(job, message="PDF 已解除密码保护")

            # metadata
            if clear_all:
                doc.set_metadata({})
                doc.scrub(metadata=True, xml_metadata=True)
            else:
                doc.set_metadata({
                    "title": meta_title.strip(),
                    "author": meta_author.strip(),
                    "subject": meta_subject.strip(),
                    "keywords": meta_keywords.strip(),
                    "creator": "DailyWorkRecords PDF Toolkit",
                })
            out_bytes = doc.tobytes(garbage=3, deflate=True)
            thumbs = _render_thumbs(doc, max_pages=6)
            job = _record_job(
                ctx,
                tool="metadata",
                title=f"{'清空隐私元数据' if clear_all else '修改元数据'} {base_stem}.pdf",
                filename=f"{base_stem}_meta.pdf",
                mime_type="application/pdf",
                data=out_bytes,
                extra={"page_count": len(doc), "metadata": doc.metadata or {}, "thumbs": thumbs},
            )
            return ok_response(job, message="PDF 元数据已更新")
        finally:
            doc.close()

    @router.post("/save-to-vault", status_code=201)
    def save_to_vault(req: SaveToVaultRequest) -> dict[str, Any]:
        clean_tags = ["PDF工具箱", *[t.strip().lstrip("#") for t in req.tags if t.strip()]][:10]
        parts: list[str] = []
        att_id: str | None = None

        if req.job_id:
            with _LOCK:
                hist = _load_history(ctx)
            job = next((h for h in hist if h.get("job_id") == req.job_id), None)
            if not job:
                raise AppError("E-2001", "对应 PDF 处理产物不存在", status_code=404)
            fpath = safe_join(_outputs_dir(ctx), job["stored_name"])
            if not fpath.is_file():
                raise AppError("E-2001", "产物文件已丢失", status_code=404)
            if job.get("mime_type") == "application/pdf":
                up = ctx.attachments.upload(
                    filename=job["filename"],
                    content_type="application/pdf",
                    data=fpath.read_bytes(),
                )
                att_id = up["id"]
                parts.append(f"> PDF 附件：[{job['filename']}]({up['url']})")
            elif str(job.get("mime_type") or "").startswith("text/") and not req.text_content.strip():
                req.text_content = fpath.read_text(encoding="utf-8", errors="ignore")

        if req.text_content.strip():
            if parts:
                parts.append("")
            parts.append(req.text_content.strip())
        elif not parts:
            raise AppError("E-3001", "没有可归档的 PDF 附件或文本内容", status_code=400)

        body = "\n".join(parts)
        if req.target == "record":
            rec = ctx.records.create_record(
                RecordCreate(
                    title=req.title.strip(),
                    content=body,
                    type="note",
                    tags=clean_tags,
                    source="manual",
                )
            )
            return ok_response({"target": "record", "id": rec["id"], "attachment_id": att_id, "href": f"#/notes/{rec['id']}"}, message="已归档至工作记录")

        art = ctx.knowledge.create_article(
            KnowledgeCreate(
                type="article",
                title=req.title.strip(),
                content=body,
                reading_status="unread",
                tags=clean_tags,
            )
        )
        return ok_response({"target": "knowledge", "id": art["id"], "attachment_id": att_id, "href": f"#/knowledge/{art['id']}"}, message="已归档至知识库")

    ctx.include_router(router)
