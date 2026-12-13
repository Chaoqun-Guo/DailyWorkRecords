"""OCR Clipper plugin backend: image upload, SSRF-safe Vision OCR, AI structuring, and history."""

from __future__ import annotations

import base64
import ipaddress
import json
import shutil
import socket
import subprocess
import tempfile
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import File, Form, UploadFile
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.knowledge import KnowledgeCreate, ReadingStatus
from app.schemas.record import RecordCreate
from app.plugins.sdk import parse_json_object
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso

VISION_TIMEOUT = 30.0


def _is_forbidden_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_public_http_url(raw_url: str) -> str:
    """Validate URL scheme and ensure DNS resolution only points to public IP addresses."""
    url = (raw_url or "").strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise AppError("E-3001", "视觉模型 API 地址必须为合法的 http/https URL", status_code=400)

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname or hostname == "localhost" or hostname.endswith((".local", ".internal")):
        raise AppError("E-4003", "出于安全限制，视觉模型 API 禁止指向内网或本机地址", status_code=400, detail=hostname)

    try:
        if _is_forbidden_ip(hostname):
            raise AppError("E-4003", "出于安全限制，视觉模型 API 禁止指向内网或保留 IP", status_code=400, detail=hostname)
    except ValueError:
        pass

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise AppError("E-5001", f"无法解析视觉模型域名: {hostname}", status_code=400) from exc

    if not infos:
        raise AppError("E-5001", f"视觉模型域名无可用解析地址: {hostname}", status_code=400)

    for info in infos:
        ip_str = info[4][0]
        if _is_forbidden_ip(ip_str):
            raise AppError("E-4003", "出于安全限制，视觉模型域名解析为内网或保留 IP", status_code=400, detail=ip_str)

    return url


def _build_chat_completions_url(base_url: str) -> str:
    clean = base_url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(clean)
    path = (parsed.path or "").rstrip("/")
    if clean.endswith("/completions"):
        return clean
    if not path:
        return f"{clean}/v1/chat/completions"
    return f"{clean}/chat/completions"


def _call_vision_ocr(
    ctx: PluginContext,
    raw_bytes: bytes,
    mime_type: str,
) -> tuple[bool, str, str]:
    """Invoke configured OpenAI-compatible Vision API with SSRF check and safe error handling."""
    vision_url = str(ctx.config.get("vision_api_url", "") or "").strip()
    vision_key = str(ctx.config.get("vision_api_key", "") or "").strip()
    vision_model = str(ctx.config.get("vision_model", "gpt-4o-mini") or "gpt-4o-mini").strip()

    if not vision_url or not vision_key:
        return False, "", ""

    validated_url = validate_public_http_url(vision_url)
    endpoint = _build_chat_completions_url(validated_url)
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    data_url = f"data:{mime_type};base64,{b64}"

    payload = {
        "model": vision_model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是高精度 OCR 截图识别助手。请完整提取截图中的所有文字、代码、表格与关键信息，"
                    "整理为干净、排版清晰的 Markdown 文本。严禁编造截图中不存在的内容。"
                ),
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "请识别这张截图中的全部文字内容，直接输出干净的 Markdown："},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            },
        ],
        "temperature": 0.1,
    }
    try:
        ocr_vis_tok = max(0, int(0 if ctx.config.get("ai_max_tokens", 0) in (None, "") else ctx.config.get("ai_max_tokens", 0)))
    except (TypeError, ValueError):
        ocr_vis_tok = 0
    if ocr_vis_tok > 0:
        payload["max_tokens"] = ocr_vis_tok

    try:
        with httpx.Client(follow_redirects=False, timeout=VISION_TIMEOUT) as client:
            resp = client.post(
                endpoint,
                headers={
                    "Authorization": f"Bearer {vision_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
        if resp.status_code >= 400:
            ctx.logger.warning("Vision OCR HTTP failure: status=%s", resp.status_code)
            return False, "", f"视觉模型识别失败 (HTTP {resp.status_code})，已保留原图，可手动补充文字。"
        data = resp.json()
        text = str(data["choices"][0]["message"]["content"] or "").strip()
        if not text:
            return False, "", "视觉模型返回内容为空，请手动补充截图文字。"
        return True, text, "已通过视觉模型完成截图 OCR 识别"
    except httpx.TimeoutException:
        ctx.logger.warning("Vision OCR request timed out")
        return False, "", "视觉模型请求超时，已保留截图附件，可手动输入或补充文字。"
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        ctx.logger.warning("Vision OCR fallback triggered: %s", type(exc).__name__)
        return False, "", f"视觉模型调用异常 ({type(exc).__name__})，已降级为手动文本模式。"


def _run_local_tesseract_ocr(raw_bytes: bytes, filename: str) -> tuple[bool, str, str]:
    """Optional offline OCR using system tesseract binary if installed on host."""
    exe = shutil.which("tesseract")
    if not exe:
        return False, "", ""
    suffix = Path(filename or "img.png").suffix or ".png"
    try:
        with tempfile.TemporaryDirectory(prefix="worklog_ocr_") as tmpdir:
            img_path = Path(tmpdir) / f"input{suffix}"
            img_path.write_bytes(raw_bytes)
            proc = subprocess.run(
                [exe, str(img_path), "stdout", "-l", "chi_sim+eng"],
                capture_output=True,
                text=True,
                timeout=25,
            )
            if proc.returncode != 0:
                proc = subprocess.run(
                    [exe, str(img_path), "stdout"],
                    capture_output=True,
                    text=True,
                    timeout=25,
                )
            text = (proc.stdout or "").strip()
            if proc.returncode == 0 and text:
                return True, text, "已通过本地 Tesseract 引擎完成离线 OCR 识别"
            return False, "", "本地 Tesseract 未能识别出清晰文字，可手动补充正文。"
    except Exception as exc:
        return False, "", f"本地 Tesseract 执行异常 ({type(exc).__name__})，已降级为手动模式。"


def _derive_fallback_title(raw_text: str, attachment_name: str) -> str:
    for line in raw_text.splitlines():
        clean = line.strip().lstrip("#>-* ").strip()
        if clean:
            return clean[:60]
    if attachment_name:
        stem = Path(attachment_name).stem.strip()
        if stem:
            return f"截图笔记 - {stem}"[:60]
    return "截图 OCR 笔记"


def _parse_bool_flag(raw: str, default: bool = True) -> bool:
    val = (raw or "").strip().lower()
    if not val:
        return default
    return val in ("1", "true", "yes", "on")


class OcrSaveRequest(BaseModel):
    target: Literal["record", "knowledge"] = "record"
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(default="")
    summary: str = Field(default="")
    attachment_id: str | None = None
    tags: list[str] = Field(default_factory=list)
    project_id: str | None = None
    reading_status: ReadingStatus = "unread"


def _history_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "history.json"


def _load_history(ctx: PluginContext) -> list[dict[str, Any]]:
    hp = _history_path(ctx)
    if not hp.is_file():
        return []
    try:
        data = json.loads(hp.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_history(ctx: PluginContext, items: list[dict[str, Any]]) -> None:
    atomic_write_text(_history_path(ctx), json.dumps(items[:100], ensure_ascii=False, indent=2))


class OcrHistoryBatchReq(BaseModel):
    action: Literal["delete"]
    item_ids: list[str] = Field(default_factory=list)


def register(ctx: PluginContext) -> None:
    """Register ocr-clipper routes on the plugin router."""
    router = ctx.create_router()

    @router.post("/extract")
    async def extract_ocr(
        file: UploadFile | None = File(default=None),
        manual_text: str = Form(default=""),
        use_ai: str = Form(default="true"),
    ) -> dict[str, Any]:
        clean_manual = (manual_text or "").strip()
        has_file = file is not None and bool(file.filename or file.content_type)
        raw_bytes = b""
        if file is not None:
            raw_bytes = await file.read()
            if not raw_bytes:
                has_file = False

        if not has_file and not clean_manual:
            raise AppError("E-3001", "请上传截图文件或输入手动识别文本", status_code=400)

        attachment_id: str | None = None
        attachment_url = ""
        attachment_name = ""
        mime_type = "image/png"

        if has_file and file is not None:
            uploaded = ctx.attachments.upload(
                file.filename or "screenshot.png",
                file.content_type,
                raw_bytes,
            )
            attachment_id = uploaded["id"]
            attachment_url = uploaded["url"]
            attachment_name = uploaded["original_name"]
            mime_type = uploaded["mime_type"]

        ocr_used = False
        vision_text = ""
        ocr_message = ""
        if has_file:
            ocr_used, vision_text, ocr_message = _call_vision_ocr(ctx, raw_bytes, mime_type)
            if not ocr_used and not ocr_message:
                ocr_used, vision_text, ocr_message = _run_local_tesseract_ocr(raw_bytes, attachment_name)
            if not ocr_used and not ocr_message:
                if clean_manual:
                    ocr_message = "未配置视觉模型 API，已使用手动输入文本进行整理。"
                else:
                    ocr_message = (
                        "已保存截图附件，但尚未配置视觉模型 API。"
                        "请在下方手动粘贴/输入截图文字，或在「插件管理」中配置视觉模型。"
                    )
        else:
            ocr_message = "未上传图片，已直接对输入文本进行结构化整理。"

        text_parts = [p for p in (vision_text.strip(), clean_manual) if p]
        raw_ocr_text = "\n\n".join(text_parts).strip()

        title = _derive_fallback_title(raw_ocr_text, attachment_name)
        summary = ""
        markdown_body = raw_ocr_text
        suggested_tags: list[str] = ["ocr", "screenshot"]

        default_ai = bool(ctx.config.get("ai_refine", True))
        want_ai = _parse_bool_flag(use_ai, default=default_ai)
        ai_used = False
        ai_message = ""

        if want_ai and raw_ocr_text:
            llm = ctx.llm
            if llm.is_configured():
                try:
                    ocr_ref_tok = max(0, int(0 if ctx.config.get("ai_max_tokens", 0) in (None, "") else ctx.config.get("ai_max_tokens", 0)))
                except (TypeError, ValueError):
                    ocr_ref_tok = 0
                res = llm.chat(
                    [
                        {
                            "role": "system",
                            "content": (
                                "你是 OCR 截图笔记结构化整理助手。请根据给定的截图识别文本，修正明显的换行错位或识别错字，"
                                "输出严格 JSON 对象：\n"
                                '{"title": "简明标题", "summary": "1-2句核心摘要", "markdown": "结构化润色后的 Markdown 正文", "tags": ["标签1", "标签2"]}\n'
                                "严禁编造原文不存在的信息，tags 最多 4 个短词。"
                            ),
                        },
                        {
                            "role": "user",
                            "content": f"文件名：{attachment_name or '无'}\n\n原始文本：\n{raw_ocr_text[:6000]}",
                        },
                    ],
                    temperature=0.2,
                    max_tokens=(ocr_ref_tok if ocr_ref_tok > 0 else None),
                    timeout=30.0,
                )
                if res["available"] and res["content"]:
                    parsed_ai = parse_json_object(res["content"])
                    if parsed_ai:
                        ai_used = True
                        ai_message = "已由 DeepSeek AI 完成结构化润色"
                        if isinstance(parsed_ai.get("title"), str) and parsed_ai["title"].strip():
                            title = parsed_ai["title"].strip()[:200]
                        if isinstance(parsed_ai.get("summary"), str) and parsed_ai["summary"].strip():
                            summary = parsed_ai["summary"].strip()
                        if isinstance(parsed_ai.get("markdown"), str) and parsed_ai["markdown"].strip():
                            markdown_body = parsed_ai["markdown"].strip()
                        raw_tags = parsed_ai.get("tags")
                        if isinstance(raw_tags, list):
                            cleaned = [str(t).strip().lstrip("#") for t in raw_tags if str(t).strip()]
                            if cleaned:
                                suggested_tags = list(dict.fromkeys(cleaned[:4]))
                    else:
                        ai_message = "LLM 返回非标准 JSON，已降级保留原始识别内容"
                else:
                    ai_message = res["message"]
            else:
                ai_message = "未配置 LLM_API_KEY，已保留原始识别内容"

        return {
            "code": 0,
            "message": "ok",
            "data": {
                "attachment_id": attachment_id,
                "attachment_url": attachment_url,
                "attachment_name": attachment_name,
                "raw_text": raw_ocr_text,
                "title": title,
                "summary": summary,
                "markdown": markdown_body,
                "tags": suggested_tags,
                "ocr_used": ocr_used,
                "ocr_message": ocr_message,
                "ai_used": ai_used,
                "ai_message": ai_message,
                "default_target": str(ctx.config.get("default_target", "record")),
            },
        }

    @router.post("/save", status_code=201)
    def save_ocr_note(body: OcrSaveRequest) -> dict[str, Any]:
        att_id = (body.attachment_id or "").strip() or None
        valid_attachments: list[str] = []
        if att_id:
            with ctx.db.read_conn() as conn:
                att_row = conn.execute("SELECT id FROM attachments WHERE id = ?", (att_id,)).fetchone()
            if att_row:
                valid_attachments.append(att_id)

        sections: list[str] = []
        if body.summary.strip():
            sections.append(f"## 核心摘要\n\n{body.summary.strip()}")
        if body.content.strip():
            sections.append(f"## 识别正文\n\n{body.content.strip()}")
        if att_id:
            sections.append(f"## 截图原图\n\n![截图原图](/api/v1/attachments/{att_id})")
        final_md = "\n\n".join(sections).strip()

        clean_tags = [str(t).strip().lstrip("#") for t in body.tags if str(t).strip()]

        if body.target == "knowledge":
            created = ctx.knowledge.create_article(
                KnowledgeCreate(
                    type="article",
                    title=body.title.strip(),
                    content=final_md,
                    source_url="",
                    project_id=body.project_id or None,
                    reading_status=body.reading_status,
                    tags=clean_tags,
                )
            )
            entity_type = "knowledge"
            href = f"#/knowledge/{created['id']}"
        else:
            created = ctx.records.create_record(
                RecordCreate(
                    title=body.title.strip(),
                    content=final_md,
                    type="note",
                    project_id=body.project_id or None,
                    tags=clean_tags,
                    attachments=valid_attachments,
                    source="manual",
                )
            )
            entity_type = "record"
            href = f"#/notes/{created['id']}"

        item_id = str(uuid.uuid4())
        entry = {
            "item_id": item_id,
            "title": body.title.strip(),
            "target": entity_type,
            "entity_id": created["id"],
            "attachment_id": att_id,
            "href": href,
            "created_at": now_iso(ctx.settings.tz),
        }
        history = _load_history(ctx)
        history.insert(0, entry)
        _save_history(ctx, history)

        return {"code": 0, "message": "OCR 笔记已保存", "data": entry}

    @router.get("/history")
    def list_history(q: str = "", target: str = "") -> dict[str, Any]:
        raw_items = _load_history(ctx)
        active_items, persist_kept = ctx.filter_active_history(raw_items)
        if len(persist_kept) != len(raw_items):
            _save_history(ctx, persist_kept)
        kw = q.strip().lower()
        t = target.strip().lower()
        if kw:
            active_items = [it for it in active_items if kw in str(it.get("title") or "").lower()]
        if t:
            active_items = [it for it in active_items if str(it.get("target") or "").lower() == t]
        return {"code": 0, "message": "ok", "data": {"items": active_items, "total": len(active_items)}}

    @router.post("/history/batch")
    def batch_history(payload: OcrHistoryBatchReq) -> dict[str, Any]:
        ids = {str(x).strip() for x in payload.item_ids if str(x).strip()}
        if not ids:
            raise AppError("E-1001", "请选择至少一条 OCR 记录", status_code=400)
        items = _load_history(ctx)
        filtered = [it for it in items if str(it.get("item_id") or "") not in ids]
        removed = len(items) - len(filtered)
        _save_history(ctx, filtered)
        return {"code": 0, "message": "批量移除成功", "data": {"deleted": removed}}

    @router.delete("/history")
    def clear_history() -> dict[str, Any]:
        items = _load_history(ctx)
        count = len(items)
        _save_history(ctx, [])
        return {"code": 0, "message": "OCR 历史记录已清空", "data": {"removed": count}}

    @router.delete("/history/{item_id}")
    def delete_history_item(item_id: str) -> dict[str, Any]:
        items = _load_history(ctx)
        filtered = [it for it in items if it.get("item_id") != item_id]
        if len(filtered) == len(items):
            raise AppError("E-2001", "OCR 历史条目不存在", status_code=404)
        _save_history(ctx, filtered)
        return {"code": 0, "message": "已移除历史条目", "data": {"item_id": item_id, "deleted": True}}

    ctx.include_router(router)
