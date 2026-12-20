"""Web Clipper plugin backend: SSRF-safe fetcher, HTML->Markdown parser, AI summarizer, and history."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import urllib.parse
import uuid
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.knowledge import KnowledgeCreate, ReadingStatus
from app.schemas.record import RecordCreate
from app.plugins.sdk import parse_json_object
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso

MAX_FETCH_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 3
FETCH_TIMEOUT = 20.0

_CAPTCHA_SIGNATURES = (
    "cf-turnstile",
    "g-recaptcha",
    "hcaptcha",
    "challenge-platform",
    "verify you are human",
    "just a moment...",
)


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
        raise AppError("E-3001", "请输入合法的 http/https 网页链接", status_code=400)

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname or hostname == "localhost" or hostname.endswith((".local", ".internal")):
        raise AppError("E-4003", "出于安全限制，禁止抓取内网或本机地址", status_code=400, detail=hostname)

    # Reject literal forbidden IPs before DNS lookup
    try:
        if _is_forbidden_ip(hostname):
            raise AppError("E-4003", "出于安全限制，禁止抓取内网或保留 IP 地址", status_code=400, detail=hostname)
    except ValueError:
        pass

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise AppError("E-5001", f"无法解析目标域名: {hostname}", status_code=400) from exc

    if not infos:
        raise AppError("E-5001", f"目标域名无可用解析地址: {hostname}", status_code=400)

    for info in infos:
        ip_str = info[4][0]
        if _is_forbidden_ip(ip_str):
            raise AppError("E-4003", "出于安全限制，目标域名解析为内网或保留 IP", status_code=400, detail=ip_str)

    return url


def fetch_html_safely(
    ctx: PluginContext,
    raw_url: str,
    user_agent: str,
    *,
    timeout: float = FETCH_TIMEOUT,
    max_bytes: int = MAX_FETCH_BYTES,
) -> tuple[str, str]:
    """Fetch remote HTML with SSRF protection on every redirect and bounded size."""
    current_url = validate_public_http_url(raw_url)
    headers = {
        "User-Agent": (user_agent or "WorklogWebClipper/1.0").strip(),
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }

    with ctx.http.client(timeout=max(5.0, float(timeout))) as client:
        for _hop in range(MAX_REDIRECTS + 1):
            try:
                with client.stream("GET", current_url, headers=headers) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("location", "")
                        if not loc:
                            raise AppError("E-5001", "网页重定向目标为空", status_code=502)
                        current_url = validate_public_http_url(urllib.parse.urljoin(current_url, loc))
                        continue

                    if resp.status_code in (401, 403, 429):
                        raise AppError(
                            "E-4002",
                            f"目标网站拒绝抓取 (HTTP {resp.status_code})，请改用「粘贴 HTML / 正文」模式剪藏。",
                            status_code=422,
                        )
                    if resp.status_code >= 400:
                        raise AppError(
                            "E-5001",
                            f"抓取网页失败 (HTTP {resp.status_code})",
                            status_code=502,
                        )

                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            raise AppError(
                                "E-4001",
                                f"目标网页体积超过 {max(1, max_bytes // (1024 * 1024))}MB 上限",
                                status_code=413,
                            )
                        chunks.append(chunk)
                    raw_bytes = b"".join(chunks)
                    encoding = resp.encoding or "utf-8"
                    text = raw_bytes.decode(encoding, errors="replace")
                    lower_head = text[:8192].lower()
                    if any(sig in lower_head for sig in _CAPTCHA_SIGNATURES):
                        raise AppError(
                            "E-4002",
                            "目标页面触发人机验证/防爬拦截，系统不绕过验证，请改用「粘贴 HTML / 正文」模式。",
                            status_code=422,
                        )
                    return text, current_url
            except AppError:
                raise
            except httpx.HTTPError as exc:
                raise AppError("E-5001", f"抓取网页网络异常: {type(exc).__name__}", status_code=502) from exc

    raise AppError("E-5001", "网页重定向次数过多", status_code=502)


class _ReadableMarkdownParser(HTMLParser):
    """Lightweight stdlib HTML -> Markdown extractor focusing on article/main content."""

    _IGNORE_TAGS = {"script", "style", "noscript", "svg", "iframe", "nav", "footer", "aside", "form", "button"}
    _BLOCK_TAGS = {"p", "div", "section", "article", "main", "header", "tr", "hr"}

    def __init__(self, base_url: str = "") -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.title = ""
        self.og_title = ""
        self.description = ""
        self._in_title = False
        self._ignore_depth = 0
        self._in_pre = False
        self._in_code = False
        self._link_href: str | None = None
        self._link_text: list[str] = []
        self._list_depth = 0
        self._in_blockquote = False
        self._buf: list[str] = []
        self._article_buf: list[str] | None = None
        self._article_depth = 0

    def _emit(self, text: str) -> None:
        self._buf.append(text)
        if self._article_depth > 0 and self._article_buf is not None:
            self._article_buf.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if tag == "meta":
            name = (attr_map.get("name") or attr_map.get("property") or "").lower()
            content = (attr_map.get("content") or "").strip()
            if name in ("description", "og:description") and content and not self.description:
                self.description = content
            elif name == "og:title" and content and not self.og_title:
                self.og_title = content
            return

        if tag in self._IGNORE_TAGS:
            self._ignore_depth += 1
            return
        if self._ignore_depth > 0:
            return

        if tag in ("article", "main") and self._article_depth == 0:
            self._article_buf = []
            self._article_depth = 1
        elif self._article_depth > 0:
            self._article_depth += 1

        if tag == "title":
            self._in_title = True
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            level = int(tag[1])
            self._emit(f"\n\n{'#' * level} ")
        elif tag == "p":
            self._emit("\n\n")
        elif tag == "br":
            self._emit("\n")
        elif tag == "hr":
            self._emit("\n\n---\n\n")
        elif tag in ("ul", "ol"):
            self._list_depth += 1
            self._emit("\n")
        elif tag == "li":
            indent = "  " * max(0, self._list_depth - 1)
            self._emit(f"\n{indent}- ")
        elif tag == "blockquote":
            self._in_blockquote = True
            self._emit("\n\n> ")
        elif tag == "pre":
            self._in_pre = True
            self._emit("\n\n```\n")
        elif tag == "code" and not self._in_pre:
            self._in_code = True
            self._emit("`")
        elif tag == "a":
            href = (attr_map.get("href") or "").strip()
            if href and not href.startswith(("javascript:", "#")):
                self._link_href = urllib.parse.urljoin(self.base_url, href) if self.base_url else href
                self._link_text = []
        elif tag == "img":
            src = (attr_map.get("src") or "").strip()
            alt = (attr_map.get("alt") or "image").strip()
            if src and not src.startswith("data:"):
                abs_src = urllib.parse.urljoin(self.base_url, src) if self.base_url else src
                self._emit(f"\n\n![{alt}]({abs_src})\n\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._IGNORE_TAGS:
            self._ignore_depth = max(0, self._ignore_depth - 1)
            return
        if self._ignore_depth > 0:
            return

        if tag == "title":
            self._in_title = False
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6", "p", "div", "section"):
            self._emit("\n\n")
        elif tag in ("ul", "ol"):
            self._list_depth = max(0, self._list_depth - 1)
            self._emit("\n\n")
        elif tag == "blockquote":
            self._in_blockquote = False
            self._emit("\n\n")
        elif tag == "pre":
            self._in_pre = False
            self._emit("\n```\n\n")
        elif tag == "code" and self._in_code:
            self._in_code = False
            self._emit("`")
        elif tag == "a" and self._link_href is not None:
            text = " ".join("".join(self._link_text).split()) or self._link_href
            href = self._link_href
            self._link_href = None
            self._link_text = []
            self._emit(f"[{text}]({href})")

        if self._article_depth > 0:
            self._article_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._ignore_depth > 0:
            return
        if self._in_title:
            self.title += data.strip()
            return
        if self._link_href is not None:
            self._link_text.append(data)
            return
        if self._in_pre:
            self._emit(data)
            return
        collapsed = re.sub(r"[ \t\r\f\v]+", " ", data)
        if collapsed == " ":
            return
        self._emit(collapsed)

    def result(self) -> dict[str, str]:
        full_md = _normalize_markdown("".join(self._buf))
        art_md = _normalize_markdown("".join(self._article_buf or []))
        chosen = art_md if len(art_md) >= 120 else full_md
        best_title = (self.og_title or self.title or "").strip()
        return {
            "title": best_title,
            "description": self.description.strip(),
            "markdown": chosen,
        }


def _normalize_markdown(raw: str) -> str:
    lines = [ln.rstrip() for ln in raw.replace("\r\n", "\n").splitlines()]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_markdown_from_html(raw_html: str, base_url: str = "") -> dict[str, str]:
    """Convert raw HTML into title, meta description, and clean Markdown."""
    parser = _ReadableMarkdownParser(base_url=base_url)
    parser.feed(raw_html)
    parser.close()
    return parser.result()


class ClipPreviewRequest(BaseModel):
    url: str = ""
    raw_html: str = ""
    raw_text: str = ""
    title: str = ""
    use_ai: bool | None = None


class ClipSaveRequest(BaseModel):
    target: Literal["knowledge", "record"] = "knowledge"
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(default="")
    summary: str = Field(default="")
    source_url: str = Field(default="")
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


def _sync_and_filter_active_history(ctx: PluginContext) -> list[dict[str, Any]]:
    """Return only active clip history entries, pruning permanently deleted ones."""
    items = _load_history(ctx)
    active_items, persist_kept = ctx.filter_active_history(items)
    if len(persist_kept) != len(items):
        _save_history(ctx, persist_kept)
    return active_items


class ClipHistoryBatchReq(BaseModel):
    action: Literal["delete"]
    clip_ids: list[str] = Field(default_factory=list)


def register(ctx: PluginContext) -> None:
    """Register web-clipper routes on the plugin router."""
    router = ctx.create_router()

    @router.post("/preview")
    def preview_clip(body: ClipPreviewRequest) -> dict[str, Any]:
        clean_url = body.url.strip()
        clean_html = body.raw_html.strip()
        clean_text = body.raw_text.strip()
        if not clean_url and not clean_html and not clean_text:
            raise AppError("E-3001", "请提供网页 URL、HTML 源码或文本正文中的至少一项", status_code=400)

        resolved_url = clean_url
        extracted_title = body.title.strip()
        meta_desc = ""
        markdown_body = ""

        if clean_html:
            parsed = extract_markdown_from_html(clean_html, base_url=clean_url)
            extracted_title = extracted_title or parsed["title"]
            meta_desc = parsed["description"]
            markdown_body = parsed["markdown"]
        elif clean_text:
            markdown_body = _normalize_markdown(clean_text)
        else:
            ua = str(ctx.config.get("custom_user_agent", "WorklogWebClipper/1.0"))
            try:
                t_sec = float(max(5, int(ctx.config.get("fetch_timeout_seconds", 20) or 20)))
            except (TypeError, ValueError):
                t_sec = FETCH_TIMEOUT
            try:
                m_bytes = max(1, int(ctx.config.get("max_fetch_mb", 5) or 5)) * 1024 * 1024
            except (TypeError, ValueError):
                m_bytes = MAX_FETCH_BYTES
            html_text, resolved_url = fetch_html_safely(ctx, clean_url, ua, timeout=t_sec, max_bytes=m_bytes)
            parsed = extract_markdown_from_html(html_text, base_url=resolved_url)
            extracted_title = extracted_title or parsed["title"]
            meta_desc = parsed["description"]
            markdown_body = parsed["markdown"]

        if not extracted_title:
            if resolved_url:
                extracted_title = urllib.parse.urlparse(resolved_url).netloc or "网页剪藏"
            else:
                first_line = next((ln.lstrip("# ").strip() for ln in markdown_body.splitlines() if ln.strip()), "")
                extracted_title = first_line[:60] or "网页剪藏笔记"

        raw_limit = ctx.config.get("max_content_chars", 0)
        try:
            max_chars = int(0 if raw_limit in (None, "") else raw_limit)
        except (TypeError, ValueError):
            max_chars = 0
        was_truncated = False
        if max_chars > 0 and len(markdown_body) > max_chars:
            markdown_body = markdown_body[:max_chars].rstrip() + "\n\n*(正文已按插件上限截断)*"
            was_truncated = True

        want_ai = bool(ctx.config.get("ai_summarize", True)) if body.use_ai is None else body.use_ai
        ai_used = False
        ai_message = ""
        summary = meta_desc
        suggested_tags: list[str] = ["web-clip"]

        if want_ai and markdown_body.strip():
            llm = ctx.llm
            if llm.is_configured():
                try:
                    wc_max_tok = max(0, int(0 if ctx.config.get("ai_max_tokens", 0) in (None, "") else ctx.config.get("ai_max_tokens", 0)))
                except (TypeError, ValueError):
                    wc_max_tok = 0
                res = llm.chat(
                    [
                        {
                            "role": "system",
                            "content": (
                                "你是网页知识剪藏助手。请严格根据给定网页正文，输出严格 JSON 对象：\n"
                                '{"title": "提炼后的简明标题", "summary": "2-3句忠实原文的核心摘要", "tags": ["标签1", "标签2"]}\n'
                                "严禁编造原文未出现的结论，tags 最多 4 个短词。"
                            ),
                        },
                        {
                            "role": "user",
                            "content": f"原标题：{extracted_title}\nURL：{resolved_url}\n\n正文片段：\n{markdown_body[:4500]}",
                        },
                    ],
                    temperature=0.2,
                    max_tokens=(wc_max_tok if wc_max_tok > 0 else None),
                    timeout=30.0,
                )
                if res["available"] and res["content"]:
                    parsed_ai = parse_json_object(res["content"])
                    if parsed_ai:
                        ai_used = True
                        ai_message = "已由 LLM 提炼摘要与标签"
                        if isinstance(parsed_ai.get("summary"), str) and parsed_ai["summary"].strip():
                            summary = parsed_ai["summary"].strip()
                        if isinstance(parsed_ai.get("title"), str) and parsed_ai["title"].strip() and not body.title.strip():
                            extracted_title = parsed_ai["title"].strip()
                        raw_tags = parsed_ai.get("tags")
                        if isinstance(raw_tags, list):
                            cleaned = [str(t).strip().lstrip("#") for t in raw_tags if str(t).strip()]
                            if cleaned:
                                suggested_tags = list(dict.fromkeys(cleaned[:4]))
                    else:
                        ai_message = "LLM 输出非标准 JSON，已降级使用原文元数据"
                else:
                    ai_message = res["message"]
            else:
                ai_message = "未配置 LLM_API_KEY，已使用本地正文解析降级预览"

        return {
            "code": 0,
            "message": "ok",
            "data": {
                "title": extracted_title,
                "summary": summary,
                "markdown": markdown_body,
                "source_url": resolved_url,
                "tags": suggested_tags,
                "word_count": len(markdown_body),
                "truncated": was_truncated,
                "max_content_chars": max_chars,
                "ai_used": ai_used,
                "ai_message": ai_message,
                "default_target": str(ctx.config.get("default_target", "knowledge")),
            },
        }

    @router.post("/save", status_code=201)
    def save_clip(body: ClipSaveRequest) -> dict[str, Any]:
        sections: list[str] = []
        if body.source_url.strip():
            sections.append(f"> 来源链接：{body.source_url.strip()}")
        if body.summary.strip():
            sections.append(f"## 核心摘要\n\n{body.summary.strip()}")
        if body.content.strip():
            sections.append(f"## 正文内容\n\n{body.content.strip()}")
        final_md = "\n\n".join(sections).strip()

        clean_tags = [str(t).strip().lstrip("#") for t in body.tags if str(t).strip()]

        if body.target == "knowledge":
            created = ctx.knowledge.create_article(
                KnowledgeCreate(
                    type="article",
                    title=body.title.strip(),
                    content=final_md,
                    source_url=body.source_url.strip(),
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
                    source="manual",
                )
            )
            entity_type = "record"
            href = f"#/notes/{created['id']}"

        clip_id = str(uuid.uuid4())
        entry = {
            "clip_id": clip_id,
            "title": body.title.strip(),
            "source_url": body.source_url.strip(),
            "target": entity_type,
            "entity_id": created["id"],
            "href": href,
            "created_at": now_iso(ctx.settings.tz),
        }
        history = _load_history(ctx)
        history.insert(0, entry)
        _save_history(ctx, history)

        outcomes = ctx.emit_event("clip.saved", {
            "id": created["id"], "entity_type": entity_type, "title": created["title"],
            "content": final_md, "source_url": entry["source_url"], "project_id": body.project_id,
        })
        entry["event_failed"] = any(not result.get("ok") for result in outcomes)
        return {"code": 0, "message": "剪藏已保存", "data": entry}

    @router.get("/history")
    def list_history(q: str = "", target: str = "") -> dict[str, Any]:
        items = _sync_and_filter_active_history(ctx)
        kw = q.strip().lower()
        t = target.strip().lower()
        if kw:
            items = [
                it for it in items
                if kw in str(it.get("title") or "").lower() or kw in str(it.get("source_url") or "").lower()
            ]
        if t:
            items = [it for it in items if str(it.get("target") or "").lower() == t]
        return {"code": 0, "message": "ok", "data": {"items": items, "total": len(items)}}

    @router.post("/history/batch")
    def batch_history(payload: ClipHistoryBatchReq) -> dict[str, Any]:
        ids = {str(x).strip() for x in payload.clip_ids if str(x).strip()}
        if not ids:
            raise AppError("E-1001", "请选择至少一条剪藏记录", status_code=400)
        items = _load_history(ctx)
        filtered = [it for it in items if str(it.get("clip_id") or "") not in ids]
        removed = len(items) - len(filtered)
        _save_history(ctx, filtered)
        return {"code": 0, "message": "批量移除成功", "data": {"deleted": removed}}

    @router.delete("/history")
    def clear_history() -> dict[str, Any]:
        items = _load_history(ctx)
        count = len(items)
        _save_history(ctx, [])
        return {"code": 0, "message": "剪藏历史已清空", "data": {"removed": count}}

    @router.delete("/history/{clip_id}")
    def delete_history_item(clip_id: str) -> dict[str, Any]:
        items = _load_history(ctx)
        filtered = [it for it in items if it.get("clip_id") != clip_id]
        if len(filtered) == len(items):
            raise AppError("E-2001", "剪藏历史条目不存在", status_code=404)
        _save_history(ctx, filtered)
        return {"code": 0, "message": "已移除记录", "data": {"clip_id": clip_id, "deleted": True}}

    ctx.include_router(router)
