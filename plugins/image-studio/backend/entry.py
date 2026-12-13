"""Image Studio plugin backend: format conversion, compression, transforms, watermarks, filters, stitching & EXIF privacy."""

from __future__ import annotations

import base64
import io
import json
import re
import threading
import uuid
import zipfile
from pathlib import Path
from typing import Any, Literal

import pymupdf
from fastapi import File, Form, Query, UploadFile
from fastapi.responses import FileResponse
from PIL import ExifTags, Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageOps
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.common import ok_response
from app.schemas.knowledge import KnowledgeCreate
from app.schemas.record import RecordCreate
from app.utils.file_utils import atomic_write_bytes, atomic_write_text, safe_join
from app.utils.time_utils import now_iso

_LOCK = threading.RLock()

FORMAT_CONFIG: dict[str, tuple[str, str, str]] = {
    "png": ("PNG", ".png", "image/png"),
    "jpg": ("JPEG", ".jpg", "image/jpeg"),
    "jpeg": ("JPEG", ".jpg", "image/jpeg"),
    "webp": ("WEBP", ".webp", "image/webp"),
    "gif": ("GIF", ".gif", "image/gif"),
    "bmp": ("BMP", ".bmp", "image/bmp"),
    "tiff": ("TIFF", ".tiff", "image/tiff"),
    "ico": ("ICO", ".ico", "image/x-icon"),
}

VAULT_NATIVE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


class SaveImageToVaultRequest(BaseModel):
    job_id: str = Field(..., min_length=1)
    target: Literal["record", "knowledge"] = "record"
    title: str = Field(..., min_length=1, max_length=200)
    note: str = ""
    tags: list[str] = Field(default_factory=list)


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
    job_id = uuid.uuid4().hex[:12]
    safe_name = re.sub(r"[^a-zA-Z0-9._\-\u4e00-\u9fff]+", "_", Path(filename).name).strip("._") or f"{job_id}.png"
    stored_name = f"{job_id}_{safe_name}"
    out_dir = _outputs_dir(ctx)
    atomic_write_bytes(safe_join(out_dir, stored_name), data)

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
        raise AppError("E-3001", f"上传图片 {upload.filename or ''} 为空", status_code=400)
    if len(data) > max_bytes:
        raise AppError("E-4002", f"图片大小超过上限 ({max_bytes // (1024 * 1024)} MB)", status_code=413)
    return data


def _open_image_bytes(data: bytes, *, auto_orient: bool = True) -> Image.Image:
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
        if auto_orient:
            im = ImageOps.exif_transpose(im)
        return im
    except Exception as exc:
        raise AppError("E-4001", f"无法解析图片文件：{exc}", status_code=400) from exc


def _parse_hex_rgba(hex_color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    val = (hex_color or "").strip().lstrip("#")
    if len(val) == 3:
        val = "".join(c * 2 for c in val)
    if len(val) != 6:
        return (255, 255, 255, alpha)
    try:
        return (int(val[0:2], 16), int(val[2:4], 16), int(val[4:6], 16), alpha)
    except ValueError:
        return (255, 255, 255, alpha)


def _encode_image(
    im: Image.Image,
    fmt_key: str,
    *,
    quality: int = 85,
    bg_hex: str = "#ffffff",
) -> tuple[bytes, str, str]:
    key = (fmt_key or "png").strip().lower()
    if key not in FORMAT_CONFIG:
        raise AppError("E-3001", f"不支持的目标图片格式: {fmt_key}", status_code=400)
    pil_fmt, ext, mime = FORMAT_CONFIG[key]
    q = max(10, min(100, int(quality or 85)))
    bg_rgb = _parse_hex_rgba(bg_hex)[:3]

    work = im
    if pil_fmt in ("JPEG", "BMP"):
        if work.mode in ("RGBA", "LA") or (work.mode == "P" and "transparency" in work.info):
            rgba = work.convert("RGBA")
            canvas = Image.new("RGB", rgba.size, bg_rgb)
            canvas.paste(rgba, mask=rgba.split()[-1])
            work = canvas
        elif work.mode != "RGB":
            work = work.convert("RGB")
    elif pil_fmt == "GIF":
        work = work.convert("RGBA")
    elif pil_fmt == "ICO":
        work = work.convert("RGBA")
        if max(work.size) > 256:
            work = work.copy()
            work.thumbnail((256, 256), Image.Resampling.LANCZOS)
    elif pil_fmt in ("PNG", "WEBP", "TIFF") and work.mode not in ("RGB", "RGBA", "L"):
        work = work.convert("RGBA" if "A" in work.getbands() else "RGB")

    buf = io.BytesIO()
    save_kwargs: dict[str, Any] = {}
    if pil_fmt == "JPEG":
        save_kwargs = {"quality": q, "optimize": True}
    elif pil_fmt == "WEBP":
        save_kwargs = {"quality": q, "method": 4}
    elif pil_fmt == "PNG":
        save_kwargs = {"optimize": True}
    elif pil_fmt == "ICO":
        side = min(256, max(16, min(work.size)))
        save_kwargs = {"sizes": [(min(side, 64), min(side, 64)), (side, side)]}
    work.save(buf, format=pil_fmt, **save_kwargs)
    return buf.getvalue(), ext, mime


def _preview_b64(im: Image.Image, *, max_side: int = 720) -> str:
    thumb = im.copy()
    if max(thumb.size) > max_side:
        thumb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    if thumb.mode not in ("RGB", "RGBA"):
        thumb = thumb.convert("RGBA" if "A" in thumb.getbands() else "RGB")
    buf = io.BytesIO()
    thumb.save(buf, format="PNG")
    return f"data:image/png;base64,{base64.b64encode(buf.getvalue()).decode('ascii')}"


def _render_cjk_stamp(text: str, *, font_size: int, color_hex: str, opacity: float, angle: float) -> Image.Image:
    """Render arbitrary Unicode/CJK watermark text to a trimmed transparent RGBA Pillow image via PyMuPDF."""
    fsize = max(12, min(140, int(font_size or 28)))
    op = max(0.05, min(0.95, float(opacity or 0.35)))
    r, g, b, _ = _parse_hex_rgba(color_hex)
    page_w = max(200, len(text) * fsize * 2 + 80)
    page_h = max(120, fsize * 4 + 40)

    tdoc = pymupdf.open()
    try:
        tp = tdoc.new_page(width=page_w, height=page_h)
        try:
            tp.insert_text((30, page_h * 0.65), text, fontname="china-ss", fontsize=fsize, color=(r / 255.0, g / 255.0, b / 255.0))
        except Exception:
            tp.insert_text((30, page_h * 0.65), text, fontname="helv", fontsize=fsize, color=(r / 255.0, g / 255.0, b / 255.0))
        pix = tp.get_pixmap(alpha=True, dpi=96)
        stamp = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGBA")
    finally:
        tdoc.close()

    bbox = stamp.getbbox()
    if bbox:
        stamp = stamp.crop(bbox)
    if angle:
        stamp = stamp.rotate(float(angle), expand=True, resample=Image.Resampling.BICUBIC)
    if op < 0.99:
        alpha_band = stamp.getchannel("A").point(lambda v: int(v * op))
        stamp.putalpha(alpha_band)
    return stamp


def _extract_exif_summary(data: bytes) -> dict[str, Any]:
    raw_im = Image.open(io.BytesIO(data))
    exif_dict: dict[str, Any] = {}
    has_gps = False
    try:
        exif_obj = raw_im.getexif()
        for tag_id, val in exif_obj.items():
            tag_name = str(ExifTags.TAGS.get(tag_id, tag_id))
            if tag_name == "GPSInfo" or "GPS" in tag_name:
                has_gps = True
            if isinstance(val, bytes):
                sval = f"<bytes {len(val)}>"
            else:
                sval = str(val)[:200]
            exif_dict[tag_name] = sval
    except Exception:
        pass
    return {
        "format": raw_im.format or "",
        "mode": raw_im.mode,
        "width": raw_im.width,
        "height": raw_im.height,
        "size_bytes": len(data),
        "has_exif": len(exif_dict) > 0,
        "has_gps": has_gps,
        "exif": exif_dict,
    }


class HistoryBatchRequest(BaseModel):
    action: Literal["delete"] = "delete"
    job_ids: list[str] = Field(..., min_length=1)


def register(ctx: PluginContext) -> None:
    """Register Image Studio API endpoints."""
    router = ctx.create_router()

    def _max_bytes() -> int:
        return _cfg_int(ctx, "max_file_mb", 30, min_val=1, max_val=100) * 1024 * 1024

    @router.get("/history")
    def get_history(q: str = Query(default=""), tool: str = Query(default="")) -> dict[str, Any]:
        with _LOCK:
            hist = _load_history(ctx)
        qk = q.strip().lower()
        tk = tool.strip().lower()
        if tk:
            hist = [h for h in hist if str(h.get("tool") or "").lower() == tk]
        if qk:
            hist = [
                h
                for h in hist
                if qk in str(h.get("title") or "").lower()
                or qk in str(h.get("filename") or "").lower()
                or qk in str(h.get("tool") or "").lower()
            ]
        return ok_response({"items": hist, "total": len(hist)})

    @router.post("/history/batch")
    def batch_history(body: HistoryBatchRequest) -> dict[str, Any]:
        ids = {str(x).strip() for x in body.job_ids if str(x).strip()}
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
                raise AppError("E-2001", "处理记录不存在", status_code=404)
            _save_history(ctx, [h for h in hist if h.get("job_id") != job_id])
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
            raise AppError("E-2001", "输出文件不存在或已被清理", status_code=404)
        fpath = safe_join(_outputs_dir(ctx), target["stored_name"])
        if not fpath.is_file():
            raise AppError("E-2001", "文件在磁盘上不存在", status_code=404)
        disp = "inline" if inline else "attachment"
        return FileResponse(
            path=fpath,
            media_type=target.get("mime_type") or "application/octet-stream",
            filename=target.get("filename") or fpath.name,
            headers={"Content-Disposition": f'{disp}; filename="{target.get("filename") or fpath.name}"'},
        )

    @router.post("/inspect")
    def inspect_image(file: UploadFile = File(...)) -> dict[str, Any]:
        raw = _read_upload_bytes(file, _max_bytes())
        meta = _extract_exif_summary(raw)
        im = _open_image_bytes(raw)
        return ok_response({
            "filename": Path(file.filename or "image.png").name,
            **meta,
            "oriented_width": im.width,
            "oriented_height": im.height,
            "preview_b64": _preview_b64(im, max_side=640),
        })

    @router.post("/convert")
    def convert_compress(
        file: UploadFile = File(...),
        target_format: str = Form(default="webp"),
        quality: int = Form(default=85),
        max_side: int = Form(default=0),
        bg_hex: str = Form(default="#ffffff"),
    ) -> dict[str, Any]:
        raw = _read_upload_bytes(file, _max_bytes())
        im = _open_image_bytes(raw)
        stem = Path(file.filename or "image").stem
        if max_side and int(max_side) >= 32:
            ms = int(max_side)
            if max(im.size) > ms:
                im.thumbnail((ms, ms), Image.Resampling.LANCZOS)
        out_bytes, ext, mime = _encode_image(im, target_format, quality=quality, bg_hex=bg_hex)
        saved_pct = round(max(0.0, (len(raw) - len(out_bytes)) / max(1, len(raw)) * 100.0), 1)
        job = _record_job(
            ctx,
            tool="convert",
            title=f"转换压缩 {stem}{ext} ({im.width}×{im.height}, -{saved_pct}%)",
            filename=f"{stem}{ext}",
            mime_type=mime,
            data=out_bytes,
            extra={
                "width": im.width,
                "height": im.height,
                "original_bytes": len(raw),
                "saved_pct": saved_pct,
                "preview_b64": _preview_b64(im),
            },
        )
        return ok_response(job, message="图片转换与压缩完成")

    @router.post("/transform")
    def transform_image(
        file: UploadFile = File(...),
        target_format: str = Form(default="png"),
        quality: int = Form(default=90),
        width: int = Form(default=0),
        height: int = Form(default=0),
        scale_pct: float = Form(default=100.0),
        keep_aspect: bool = Form(default=True),
        crop_aspect: str = Form(default=""),
        crop_left_pct: float = Form(default=0.0),
        crop_top_pct: float = Form(default=0.0),
        crop_right_pct: float = Form(default=0.0),
        crop_bottom_pct: float = Form(default=0.0),
        rotate_deg: float = Form(default=0.0),
        flip_h: bool = Form(default=False),
        flip_v: bool = Form(default=False),
    ) -> dict[str, Any]:
        raw = _read_upload_bytes(file, _max_bytes())
        im = _open_image_bytes(raw)
        stem = Path(file.filename or "image").stem

        # 1. Rotate & Flip
        if flip_h:
            im = ImageOps.mirror(im)
        if flip_v:
            im = ImageOps.flip(im)
        deg = float(rotate_deg or 0.0) % 360.0
        if deg:
            im = im.rotate(-deg, expand=True, resample=Image.Resampling.BICUBIC)

        # 2. Crop (edge percentages or aspect-ratio center crop)
        if crop_aspect.strip() and ":" in crop_aspect:
            try:
                rw, rh = [float(x) for x in crop_aspect.split(":", 1)]
                target_ratio = rw / rh
            except Exception as exc:
                raise AppError("E-3001", f"裁剪比例格式无效: {crop_aspect}", status_code=400) from exc
            cur_w, cur_h = im.size
            cur_ratio = cur_w / max(1, cur_h)
            if cur_ratio > target_ratio:
                new_w = max(1, int(cur_h * target_ratio))
                left = (cur_w - new_w) // 2
                im = im.crop((left, 0, left + new_w, cur_h))
            else:
                new_h = max(1, int(cur_w / target_ratio))
                top = (cur_h - new_h) // 2
                im = im.crop((0, top, cur_w, top + new_h))
        elif any(float(v or 0) > 0 for v in (crop_left_pct, crop_top_pct, crop_right_pct, crop_bottom_pct)):
            lp = max(0.0, min(45.0, float(crop_left_pct or 0.0))) / 100.0
            tp = max(0.0, min(45.0, float(crop_top_pct or 0.0))) / 100.0
            rp = max(0.0, min(45.0, float(crop_right_pct or 0.0))) / 100.0
            bp = max(0.0, min(45.0, float(crop_bottom_pct or 0.0))) / 100.0
            if lp + rp >= 0.95 or tp + bp >= 0.95:
                raise AppError("E-3001", "裁剪比例过大，剩余画面过小", status_code=400)
            w0, h0 = im.size
            im = im.crop((int(w0 * lp), int(h0 * tp), max(1, int(w0 * (1.0 - rp))), max(1, int(h0 * (1.0 - bp)))))

        # 3. Resize
        tw = int(width or 0)
        th = int(height or 0)
        sp = float(scale_pct or 100.0)
        if tw > 0 or th > 0:
            ow, oh = im.size
            if keep_aspect:
                if tw > 0 and th <= 0:
                    th = max(1, int(oh * (tw / ow)))
                elif th > 0 and tw <= 0:
                    tw = max(1, int(ow * (th / oh)))
                else:
                    ratio = min(tw / ow, th / oh)
                    tw = max(1, int(ow * ratio))
                    th = max(1, int(oh * ratio))
            else:
                tw = tw or ow
                th = th or oh
            tw = min(8000, max(1, tw))
            th = min(8000, max(1, th))
            im = im.resize((tw, th), Image.Resampling.LANCZOS)
        elif abs(sp - 100.0) > 0.1:
            factor = max(5.0, min(400.0, sp)) / 100.0
            nw = max(1, min(8000, int(im.width * factor)))
            nh = max(1, min(8000, int(im.height * factor)))
            im = im.resize((nw, nh), Image.Resampling.LANCZOS)

        out_bytes, ext, mime = _encode_image(im, target_format, quality=quality)
        job = _record_job(
            ctx,
            tool="transform",
            title=f"几何变换 {stem}{ext} ({im.width}×{im.height})",
            filename=f"{stem}_edited{ext}",
            mime_type=mime,
            data=out_bytes,
            extra={"width": im.width, "height": im.height, "preview_b64": _preview_b64(im)},
        )
        return ok_response(job, message="图片裁剪缩放旋转完成")

    @router.post("/beautify")
    def beautify_image(
        file: UploadFile = File(...),
        target_format: str = Form(default="png"),
        quality: int = Form(default=90),
        filter_preset: Literal[
            "none",
            "grayscale",
            "invert",
            "sepia",
            "blur",
            "sharpen",
            "emboss",
            "autocontrast",
        ] = Form(default="none"),
        brightness: float = Form(default=1.0),
        contrast: float = Form(default=1.0),
        saturation: float = Form(default=1.0),
        watermark_text: str = Form(default=""),
        wm_position: Literal["bottom-right", "center", "tiled"] = Form(default="tiled"),
        wm_font_size: int = Form(default=28),
        wm_opacity: float = Form(default=0.35),
        wm_color_hex: str = Form(default="#334155"),
        wm_angle: float = Form(default=-25.0),
        corner_radius: int = Form(default=0),
        frame_padding: int = Form(default=0),
        frame_bg_hex: str = Form(default="#f1f5f9"),
    ) -> dict[str, Any]:
        raw = _read_upload_bytes(file, _max_bytes())
        im = _open_image_bytes(raw)
        stem = Path(file.filename or "image").stem
        alpha_orig = im.getchannel("A") if im.mode in ("RGBA", "LA") else None
        rgb = im.convert("RGB")

        # 1. Preset filters
        if filter_preset == "grayscale":
            rgb = ImageOps.grayscale(rgb).convert("RGB")
        elif filter_preset == "invert":
            rgb = ImageOps.invert(rgb)
        elif filter_preset == "sepia":
            gray = ImageOps.grayscale(rgb)
            rgb = ImageOps.colorize(gray, black="#2b1b0e", white="#f5e6c8")
        elif filter_preset == "blur":
            rgb = rgb.filter(ImageFilter.GaussianBlur(radius=2.5))
        elif filter_preset == "sharpen":
            rgb = rgb.filter(ImageFilter.SHARPEN)
        elif filter_preset == "emboss":
            rgb = rgb.filter(ImageFilter.EMBOSS)
        elif filter_preset == "autocontrast":
            rgb = ImageOps.autocontrast(rgb)

        # 2. Tone adjustments
        br = max(0.2, min(2.0, float(brightness or 1.0)))
        co = max(0.2, min(2.0, float(contrast or 1.0)))
        sa = max(0.0, min(2.5, float(saturation or 1.0)))
        if abs(br - 1.0) > 0.02:
            rgb = ImageEnhance.Brightness(rgb).enhance(br)
        if abs(co - 1.0) > 0.02:
            rgb = ImageEnhance.Contrast(rgb).enhance(co)
        if abs(sa - 1.0) > 0.02:
            rgb = ImageEnhance.Color(rgb).enhance(sa)

        work = rgb.convert("RGBA")
        if alpha_orig is not None:
            work.putalpha(alpha_orig)

        # 3. Watermark
        wm_clean = (watermark_text or "").strip()
        if wm_clean:
            stamp = _render_cjk_stamp(
                wm_clean,
                font_size=wm_font_size,
                color_hex=wm_color_hex,
                opacity=wm_opacity,
                angle=(wm_angle if wm_position == "tiled" else 0.0),
            )
            overlay = Image.new("RGBA", work.size, (0, 0, 0, 0))
            sw, sh = stamp.size
            if wm_position == "tiled":
                gap_x = max(80, sw + 48)
                gap_y = max(70, sh + 48)
                for y in range(-sh // 2, work.height + sh, gap_y):
                    for x in range(-sw // 2, work.width + sw, gap_x):
                        overlay.alpha_composite(stamp, (x, y))
            elif wm_position == "center":
                cx = max(0, (work.width - sw) // 2)
                cy = max(0, (work.height - sh) // 2)
                overlay.alpha_composite(stamp, (cx, cy))
            else:
                pad = max(12, min(40, work.width // 40))
                bx = max(0, work.width - sw - pad)
                by = max(0, work.height - sh - pad)
                overlay.alpha_composite(stamp, (bx, by))
            work = Image.alpha_composite(work, overlay)

        # 4. Rounded corners & Frame padding
        cr = max(0, min(min(work.size) // 2, int(corner_radius or 0)))
        if cr > 0:
            mask = Image.new("L", work.size, 0)
            draw = ImageDraw.Draw(mask)
            draw.rounded_rectangle([(0, 0), (work.width - 1, work.height - 1)], radius=cr, fill=255)
            existing_a = work.getchannel("A")
            work.putalpha(ImageChops.darker(existing_a, mask) if existing_a else mask)

        fp = max(0, min(120, int(frame_padding or 0)))
        if fp > 0:
            frame_color = _parse_hex_rgba(frame_bg_hex, alpha=255)
            framed = Image.new("RGBA", (work.width + fp * 2, work.height + fp * 2), frame_color)
            framed.alpha_composite(work, (fp, fp))
            work = framed

        out_bytes, ext, mime = _encode_image(work, target_format, quality=quality, bg_hex=frame_bg_hex)
        job = _record_job(
            ctx,
            tool="beautify",
            title=f"滤镜水印美化 {stem}{ext} ({work.width}×{work.height})",
            filename=f"{stem}_beautified{ext}",
            mime_type=mime,
            data=out_bytes,
            extra={"width": work.width, "height": work.height, "preview_b64": _preview_b64(work)},
        )
        return ok_response(job, message="图片水印与滤镜处理完成")

    @router.post("/compose")
    def compose_images(
        action: Literal["stitch", "split_grid", "strip_exif", "to_pdf"] = Form(...),
        files: list[UploadFile] = File(...),
        direction: Literal["vertical", "horizontal", "grid2", "grid3"] = Form(default="vertical"),
        gap: int = Form(default=8),
        bg_hex: str = Form(default="#ffffff"),
        grid_dim: Literal["2", "3"] = Form(default="3"),
        target_format: str = Form(default="png"),
        quality: int = Form(default=90),
    ) -> dict[str, Any]:
        max_b = _max_bytes()
        if not files:
            raise AppError("E-3001", "请至少上传 1 张图片", status_code=400)

        if action == "strip_exif":
            raw = _read_upload_bytes(files[0], max_b)
            im = _open_image_bytes(raw)
            stem = Path(files[0].filename or "clean").stem
            fmt = (target_format or Path(files[0].filename or ".png").suffix.lstrip(".") or "png").lower()
            if fmt not in FORMAT_CONFIG:
                fmt = "png"
            clean_im = im.copy()
            clean_im.info.clear()
            out_bytes, ext, mime = _encode_image(clean_im, fmt, quality=quality, bg_hex=bg_hex)
            job = _record_job(
                ctx,
                tool="strip_exif",
                title=f"EXIF 隐私脱敏 {stem}{ext}",
                filename=f"{stem}_clean{ext}",
                mime_type=mime,
                data=out_bytes,
                extra={"width": clean_im.width, "height": clean_im.height, "preview_b64": _preview_b64(clean_im)},
            )
            return ok_response(job, message="已剥离全部 EXIF / GPS 隐私元数据")

        if action == "split_grid":
            raw = _read_upload_bytes(files[0], max_b)
            im = _open_image_bytes(raw)
            stem = Path(files[0].filename or "grid").stem
            n = int(grid_dim)
            cw = max(1, im.width // n)
            ch = max(1, im.height // n)
            zbuf = io.BytesIO()
            previews: list[str] = []
            with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                idx = 0
                for row in range(n):
                    for col in range(n):
                        idx += 1
                        x0 = col * cw
                        y0 = row * ch
                        x1 = im.width if col == n - 1 else (col + 1) * cw
                        y1 = im.height if row == n - 1 else (row + 1) * ch
                        tile = im.crop((x0, y0, x1, y1))
                        tbytes, ext, _ = _encode_image(tile, target_format, quality=quality)
                        zf.writestr(f"{stem}_{n}x{n}_{idx}{ext}", tbytes)
                        previews.append(_preview_b64(tile, max_side=240))
            job = _record_job(
                ctx,
                tool="split_grid",
                title=f"{n}×{n} 宫格切图 {stem} ({n*n} 张)",
                filename=f"{stem}_{n}x{n}_tiles.zip",
                mime_type="application/zip",
                data=zbuf.getvalue(),
                extra={"tile_count": n * n, "thumbs": previews},
            )
            return ok_response(job, message=f"已切分为 {n*n} 格并打包 ZIP")

        imgs = [_open_image_bytes(_read_upload_bytes(f, max_b)) for f in files]
        if action == "to_pdf":
            doc = pymupdf.open()
            try:
                for im in imgs:
                    rgb = im.convert("RGB")
                    ib = io.BytesIO()
                    rgb.save(ib, format="PNG")
                    pw = max(120.0, rgb.width * 0.75 + 24.0)
                    ph = max(120.0, rgb.height * 0.75 + 24.0)
                    page = doc.new_page(width=pw, height=ph)
                    page.insert_image(pymupdf.Rect(12, 12, pw - 12, ph - 12), stream=ib.getvalue(), keep_proportion=True)
                pdf_bytes = doc.tobytes(garbage=3, deflate=True)
            finally:
                doc.close()
            job = _record_job(
                ctx,
                tool="to_pdf",
                title=f"{len(imgs)} 张图片合成 PDF",
                filename="images_export.pdf",
                mime_type="application/pdf",
                data=pdf_bytes,
                extra={"page_count": len(imgs)},
            )
            return ok_response(job, message="图片已合成为 PDF")

        # stitch
        if len(imgs) < 2:
            raise AppError("E-3001", "多图拼接至少需要上传 2 张图片", status_code=400)
        g = max(0, min(60, int(gap or 0)))
        bg = _parse_hex_rgba(bg_hex, alpha=255)
        rgba_imgs = [im.convert("RGBA") for im in imgs]

        if direction == "vertical":
            target_w = max(im.width for im in rgba_imgs)
            resized = [im.resize((target_w, max(1, int(im.height * (target_w / im.width)))), Image.Resampling.LANCZOS) for im in rgba_imgs]
            total_h = sum(im.height for im in resized) + g * (len(resized) - 1)
            canvas = Image.new("RGBA", (target_w, total_h), bg)
            y = 0
            for im in resized:
                canvas.alpha_composite(im, (0, y))
                y += im.height + g
        elif direction == "horizontal":
            target_h = max(im.height for im in rgba_imgs)
            resized = [im.resize((max(1, int(im.width * (target_h / im.height))), target_h), Image.Resampling.LANCZOS) for im in rgba_imgs]
            total_w = sum(im.width for im in resized) + g * (len(resized) - 1)
            canvas = Image.new("RGBA", (total_w, target_h), bg)
            x = 0
            for im in resized:
                canvas.alpha_composite(im, (x, 0))
                x += im.width + g
        else:
            cols = 2 if direction == "grid2" else 3
            rows = (len(rgba_imgs) + cols - 1) // cols
            cell_w = max(im.width for im in rgba_imgs)
            cell_h = max(im.height for im in rgba_imgs)
            canvas = Image.new("RGBA", (cols * cell_w + g * (cols + 1), rows * cell_h + g * (rows + 1)), bg)
            for idx, im in enumerate(rgba_imgs):
                r_idx = idx // cols
                c_idx = idx % cols
                fitted = ImageOps.contain(im, (cell_w, cell_h), Image.Resampling.LANCZOS)
                ox = g + c_idx * (cell_w + g) + (cell_w - fitted.width) // 2
                oy = g + r_idx * (cell_h + g) + (cell_h - fitted.height) // 2
                canvas.alpha_composite(fitted, (ox, oy))

        out_bytes, ext, mime = _encode_image(canvas, target_format, quality=quality, bg_hex=bg_hex)
        job = _record_job(
            ctx,
            tool="stitch",
            title=f"拼接 {len(imgs)} 张图片 ({canvas.width}×{canvas.height})",
            filename=f"stitched_{direction}{ext}",
            mime_type=mime,
            data=out_bytes,
            extra={"width": canvas.width, "height": canvas.height, "preview_b64": _preview_b64(canvas)},
        )
        return ok_response(job, message=f"已拼接 {len(imgs)} 张图片")

    @router.post("/save-to-vault", status_code=201)
    def save_to_vault(req: SaveImageToVaultRequest) -> dict[str, Any]:
        with _LOCK:
            hist = _load_history(ctx)
        job = next((h for h in hist if h.get("job_id") == req.job_id), None)
        if not job:
            raise AppError("E-2001", "对应图片处理产物不存在", status_code=404)
        fpath = safe_join(_outputs_dir(ctx), job["stored_name"])
        if not fpath.is_file():
            raise AppError("E-2001", "图片文件已丢失", status_code=404)

        raw = fpath.read_bytes()
        orig_name = job["filename"]
        ext = Path(orig_name).suffix.lower()
        mime = str(job.get("mime_type") or "image/png")

        if ext not in VAULT_NATIVE_EXTS:
            if mime == "application/pdf" or ext == ".pdf":
                up_name, up_mime, up_bytes = orig_name, "application/pdf", raw
                md_embed = f"> PDF 附件：[{orig_name}](/api/v1/attachments/{{att_id}})"
            else:
                im = _open_image_bytes(raw)
                up_bytes, _, up_mime = _encode_image(im, "png")
                up_name = f"{Path(orig_name).stem}.png"
                md_embed = f"![{req.title.strip()}](/api/v1/attachments/{{att_id}})"
        else:
            up_name, up_mime, up_bytes = orig_name, mime, raw
            md_embed = f"![{req.title.strip()}](/api/v1/attachments/{{att_id}})"

        up = ctx.attachments.upload(filename=up_name, content_type=up_mime, data=up_bytes)
        body_parts = [md_embed.replace("{att_id}", up["id"])]
        if req.note.strip():
            body_parts.extend(["", req.note.strip()])
        body = "\n".join(body_parts)
        tags = ["图片工坊", *[t.strip().lstrip("#") for t in req.tags if t.strip()]][:10]

        if req.target == "knowledge":
            art = ctx.knowledge.create_article(
                KnowledgeCreate(type="article", title=req.title.strip(), content=body, reading_status="unread", tags=tags)
            )
            return ok_response({"target": "knowledge", "id": art["id"], "attachment_id": up["id"], "href": f"#/knowledge/{art['id']}"}, message="已存入知识库")

        rec = ctx.records.create_record(
            RecordCreate(title=req.title.strip(), content=body, type="note", tags=tags, source="manual")
        )
        return ok_response({"target": "record", "id": rec["id"], "attachment_id": up["id"], "href": f"#/notes/{rec['id']}"}, message="已存入工作记录")

    ctx.include_router(router)
