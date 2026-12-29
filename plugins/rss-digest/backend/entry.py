"""RSS / Atom Digest plugin backend: SSRF-safe fetcher, stdlib XML parser, scheduler, and AI digest."""

from __future__ import annotations

import html
import ipaddress
import json
import re
import socket
import threading
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import httpx
from fastapi import Body, Query
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.sdk import PluginContext
from app.schemas.knowledge import KnowledgeCreate, ReadingStatus
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso, today_str

MAX_FETCH_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 3
FETCH_TIMEOUT = 20.0
MAX_SUMMARY_CHARS = 0
_DATA_LOCK = threading.RLock()
# Each source belongs to its last started refresh. Never hold the lock during HTTP.
_PENDING: dict[str, object] = {}


def _cfg_int(ctx: PluginContext, key: str, default: int, *, min_val: int = 0) -> int:
    raw = ctx.config.get(key, default)
    try:
        val = int(default if raw in (None, "") else raw)
    except (TypeError, ValueError):
        val = default
    return max(min_val, val)


class FeedCreateRequest(BaseModel):
    name: str = ""
    url: str = Field(..., min_length=1)
    tags: list[str] = Field(default_factory=list)


class FeedUpdateRequest(BaseModel):
    name: str | None = None
    url: str | None = Field(default=None, min_length=1)
    tags: list[str] | None = None


class FeedBatchRequest(BaseModel):
    ids: list[str] = Field(..., min_length=1)
    action: str = Field(default="delete")


class ItemsBatchRequest(BaseModel):
    ids: list[str] = Field(..., min_length=1)
    action: str = Field(default="save_knowledge")


class FetchRequest(BaseModel):
    feed_id: str | None = None


class DigestRequest(BaseModel):
    feed_id: str | None = None
    limit: int | None = Field(default=None, ge=0)
    use_ai: bool | None = None


class SaveItemRequest(BaseModel):
    title: str = Field(..., min_length=1)
    link: str = ""
    summary: str = ""
    tags: list[str] = Field(default_factory=list)
    reading_status: ReadingStatus = "unread"
    feed_name: str = ""
    published: str = ""


def _is_forbidden_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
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
        raise AppError("E-3001", "请输入合法的 http/https 订阅源链接", status_code=400)

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if (
        not hostname
        or hostname == "localhost"
        or hostname.endswith((".localhost", ".local", ".internal"))
    ):
        raise AppError("E-4003", "出于安全限制，禁止访问内网或本机地址", status_code=400, detail=hostname)

    try:
        if _is_forbidden_ip(hostname):
            raise AppError("E-4003", "出于安全限制，禁止访问内网或保留 IP 地址", status_code=400, detail=hostname)
    except ValueError:
        pass

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise AppError("E-5001", f"无法解析订阅源域名: {hostname}", status_code=400) from exc

    if not infos:
        raise AppError("E-5001", f"订阅源域名无可用解析地址: {hostname}", status_code=400)

    for info in infos:
        ip_str = info[4][0]
        # Strip IPv6 scope id if present
        ip_clean = ip_str.split("%", 1)[0]
        if _is_forbidden_ip(ip_clean):
            raise AppError("E-4003", "出于安全限制，目标域名解析为内网或保留 IP", status_code=400, detail=ip_clean)

    return url


def fetch_feed_xml_safely(
    ctx: PluginContext,
    raw_url: str,
    *,
    timeout: float = FETCH_TIMEOUT,
    max_bytes: int = MAX_FETCH_BYTES,
    user_agent: str = "WorklogRSSDigest/1.0 (+https://localhost)",
) -> tuple[str, str]:
    """Fetch remote RSS/Atom XML with strict SSRF protection on every redirect and bounded size."""
    current_url = validate_public_http_url(raw_url)
    headers = {
        "User-Agent": (user_agent or "WorklogRSSDigest/1.0 (+https://localhost)").strip(),
        "Accept": "application/rss+xml,application/atom+xml,application/xml,text/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }

    with ctx.http.client(timeout=max(5.0, float(timeout))) as client:
        for _hop in range(MAX_REDIRECTS + 1):
            try:
                with client.stream("GET", current_url, headers=headers) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("location", "")
                        if not loc:
                            raise AppError("E-5001", "订阅源重定向目标为空", status_code=502)
                        current_url = validate_public_http_url(urllib.parse.urljoin(current_url, loc))
                        continue

                    if resp.status_code >= 400:
                        raise AppError(
                            "E-5001",
                            f"抓取订阅源失败 (HTTP {resp.status_code})",
                            status_code=502,
                        )

                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            raise AppError(
                                "E-4001",
                                f"订阅源体积超过 {max(1, max_bytes // (1024 * 1024))}MB 上限",
                                status_code=413,
                            )
                        chunks.append(chunk)
                    raw_bytes = b"".join(chunks)
                    encoding = resp.encoding or _sniff_xml_encoding(raw_bytes) or "utf-8"
                    text = raw_bytes.decode(encoding, errors="replace")
                    return text, current_url
            except AppError:
                raise
            except httpx.HTTPError as exc:
                raise AppError("E-5001", f"抓取订阅源网络异常: {type(exc).__name__}", status_code=502) from exc

    raise AppError("E-5001", "订阅源重定向次数过多", status_code=502)


def _sniff_xml_encoding(raw_bytes: bytes) -> str | None:
    head = raw_bytes[:256].decode("ascii", errors="ignore")
    m = re.search(r'encoding=["\']([A-Za-z0-9._-]+)["\']', head)
    return m.group(1) if m else None


class _HTMLStripper(HTMLParser):
    """Strip HTML tags cleanly using Python stdlib HTMLParser."""

    _IGNORE_TAGS = {"script", "style", "noscript"}
    _SPACE_TAGS = {"p", "br", "li", "div", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._ignore_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._IGNORE_TAGS:
            self._ignore_depth += 1
        elif t in self._SPACE_TAGS:
            self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._IGNORE_TAGS and self._ignore_depth > 0:
            self._ignore_depth -= 1
        elif t in self._SPACE_TAGS:
            self._parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._ignore_depth == 0:
            self._parts.append(data)

    def get_text(self) -> str:
        joined = "".join(self._parts)
        return re.sub(r"\s+", " ", joined).strip()


def strip_html(raw_text: str, *, max_len: int = MAX_SUMMARY_CHARS) -> str:
    """Convert HTML-encoded feed summary into clean plain text."""
    text = (raw_text or "").strip()
    if not text:
        return ""
    parser = _HTMLStripper()
    parser.feed(text)
    parser.close()
    cleaned = html.unescape(parser.get_text())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if max_len > 0 and len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1].rstrip() + "…"
    return cleaned


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[-1].lower()
    return tag.lower()


def _child_text(parent: ET.Element, *names: str) -> str:
    wanted = {n.lower() for n in names}
    for child in parent:
        if _local_name(child.tag) in wanted:
            text = "".join(child.itertext()).strip()
            if text:
                return text
    return ""


def _sanitize_http_link(raw_link: str, base_url: str = "") -> str:
    link = (raw_link or "").strip()
    if not link:
        return ""
    if base_url:
        link = urllib.parse.urljoin(base_url, link)
    parsed = urllib.parse.urlparse(link)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return link
    return ""


def _extract_atom_link(entry: ET.Element, base_url: str = "") -> str:
    fallback = ""
    for child in entry:
        if _local_name(child.tag) != "link":
            continue
        href = (child.attrib.get("href") or "".join(child.itertext())).strip()
        if not href:
            continue
        rel = (child.attrib.get("rel") or "alternate").strip().lower()
        safe = _sanitize_http_link(href, base_url)
        if not safe:
            continue
        if rel == "alternate":
            return safe
        if not fallback:
            fallback = safe
    return fallback


def parse_feed_xml(
    raw_xml: str | bytes,
    base_url: str = "",
    *,
    max_summary_chars: int = MAX_SUMMARY_CHARS,
) -> list[dict[str, str]]:
    """Parse RSS 2.0 or Atom 1.0 XML into normalized article dictionaries."""
    if isinstance(raw_xml, bytes):
        text = raw_xml.decode(_sniff_xml_encoding(raw_xml) or "utf-8", errors="replace")
    else:
        text = str(raw_xml or "")

    stripped = text.lstrip("\ufeff \t\r\n")
    if not stripped:
        raise AppError("E-4001", "订阅源返回的 XML 内容为空", status_code=400)
    if "<!DOCTYPE" in stripped[:2048].upper() or "<!ENTITY" in stripped[:2048].upper():
        raise AppError("E-4001", "出于安全限制，拒绝包含 DOCTYPE/ENTITY 声明的 XML", status_code=400)

    try:
        root = ET.fromstring(stripped)
    except ET.ParseError as exc:
        raise AppError("E-4001", f"RSS/Atom XML 解析失败: {exc}", status_code=400) from exc

    root_name = _local_name(root.tag)
    items: list[dict[str, str]] = []

    if root_name in ("rss", "rdf"):
        channel = next((c for c in root if _local_name(c.tag) == "channel"), None)
        rss_items: list[ET.Element] = []
        if channel is not None:
            rss_items.extend(c for c in channel if _local_name(c.tag) == "item")
        # RSS 1.0 (RDF) places <item> directly under <rdf:RDF>
        if not rss_items:
            rss_items.extend(c for c in root if _local_name(c.tag) == "item")

        for item_el in rss_items:
            title = strip_html(_child_text(item_el, "title")) or "无标题文章"
            raw_link = _child_text(item_el, "link")
            if not raw_link:
                for child in item_el:
                    if _local_name(child.tag) == "link" and child.attrib.get("href"):
                        raw_link = child.attrib["href"]
                        break
            link = _sanitize_http_link(raw_link, base_url)
            guid = _child_text(item_el, "guid") or link or title
            published = _child_text(item_el, "pubDate", "date", "published", "updated")
            raw_summary = _child_text(item_el, "description", "encoded", "summary", "content")
            summary = strip_html(raw_summary, max_len=max_summary_chars)
            items.append(
                {
                    "title": title,
                    "link": link,
                    "guid": guid,
                    "published": published,
                    "summary": summary,
                }
            )
        return items

    if root_name == "feed":
        for entry_el in root:
            if _local_name(entry_el.tag) != "entry":
                continue
            title = strip_html(_child_text(entry_el, "title")) or "无标题文章"
            link = _extract_atom_link(entry_el, base_url)
            guid = _child_text(entry_el, "id") or link or title
            published = _child_text(entry_el, "published", "updated")
            raw_summary = _child_text(entry_el, "summary", "content")
            summary = strip_html(raw_summary, max_len=max_summary_chars)
            items.append(
                {
                    "title": title,
                    "link": link,
                    "guid": guid,
                    "published": published,
                    "summary": summary,
                }
            )
        return items

    raise AppError("E-4001", f"不支持的订阅源根节点 <{root_name}>，仅支持 RSS 2.0 或 Atom 1.0", status_code=400)


def _normalize_tags(tags: list[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in tags or []:
        t = str(raw).strip()
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def _read_json_list(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AppError("E-5001", "无法读取 RSS 数据，请检查文件后重试", status_code=500) from exc
    if not isinstance(parsed, list) or not all(isinstance(row, dict) for row in parsed):
        raise AppError("E-5001", "RSS 数据格式异常，已停止写入", status_code=500)
    return parsed


def _write_json_list(path: Path, data: list[dict[str, Any]]) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))


def _dedupe_key_candidates(feed_id: str, item: dict[str, Any]) -> list[tuple[str, str]]:
    keys: list[tuple[str, str]] = []
    link = (item.get("link") or "").strip()
    guid = (item.get("guid") or "").strip()
    title = (item.get("title") or "").strip()
    if link:
        keys.append(("link", link))
    if guid:
        keys.append(("guid", f"{feed_id}::{guid}"))
    if title:
        keys.append(("title", f"{feed_id}::{title}"))
    return keys


def _refresh_counts(feeds: list[dict[str, Any]], items: list[dict[str, Any]]) -> None:
    counts: dict[str, int] = {}
    for item in items:
        fid = item["feed_id"]
        counts[fid] = counts.get(fid, 0) + 1
    for feed in feeds:
        feed["item_count"] = counts.get(feed["id"], 0)


def _run_fetch_batch(ctx: PluginContext, target_feed_id: str | None = None) -> dict[str, Any]:
    feeds_path = ctx.data_dir / "feeds.json"
    items_path = ctx.data_dir / "items.json"
    max_per_feed = _cfg_int(ctx, "max_items_per_feed", 10, min_val=0)
    max_summary_chars = _cfg_int(ctx, "max_summary_chars", 0, min_val=0)
    timeout_sec = float(_cfg_int(ctx, "fetch_timeout_seconds", 20, min_val=5))
    max_fetch_bytes = _cfg_int(ctx, "max_fetch_mb", 5, min_val=1) * 1024 * 1024
    user_agent = str(ctx.config.get("custom_user_agent") or "WorklogRSSDigest/1.0 (+https://localhost)")
    batch = object()
    with _DATA_LOCK:
        selected = {f["id"]: f["url"] for f in _read_json_list(feeds_path)
                    if not target_feed_id or f["id"] == target_feed_id}
        if target_feed_id and not selected:
            raise AppError("E-2001", f"订阅源不存在: {target_feed_id}", status_code=404)
        # A deletion during this request must also suppress the same incoming item.
        seen = {key for it in _read_json_list(items_path)
                for key in _dedupe_key_candidates(it["feed_id"], it)}
        _PENDING.update(dict.fromkeys(selected, batch))

    ts = now_iso(ctx.settings.tz)
    results = {}
    failures = {}
    for fid, url in selected.items():
        with _DATA_LOCK:
            if _PENDING.get(fid) is not batch:
                continue
        try:
            xml_text, final_url = fetch_feed_xml_safely(
                ctx, url, timeout=timeout_sec, max_bytes=max_fetch_bytes, user_agent=user_agent,
            )
            parsed = parse_feed_xml(xml_text, base_url=final_url, max_summary_chars=max_summary_chars)
            results[fid] = parsed[:max_per_feed] if max_per_feed else parsed
        except AppError as exc:
            failures[fid] = exc.message
        except Exception as exc:
            failures[fid] = f"拉取异常: {type(exc).__name__}"

    errors = []
    fetched = added = 0
    with _DATA_LOCK:
        feeds = _read_json_list(feeds_path)
        items = _read_json_list(items_path)
        current = {feed["id"]: feed for feed in feeds}
        for it in items:
            seen.update(_dedupe_key_candidates(it["feed_id"], it))
        for fid, url in selected.items():
            if _PENDING.get(fid) is not batch:
                continue
            del _PENDING[fid]
            feed = current.get(fid)
            if not feed or feed["url"] != url:
                continue
            feed["last_fetched_at"] = ts
            feed["last_error"] = failures.get(fid, "")
            if fid in failures:
                errors.append({"feed_id": fid, "name": feed.get("name") or fid, "error": failures[fid]})
                continue
            fetched += 1
            fresh = []
            for row in results[fid]:
                keys = _dedupe_key_candidates(fid, row)
                if any(key in seen for key in keys):
                    continue
                seen.update(keys)
                fresh.append({
                    **row, "id": str(uuid.uuid4())[:12], "feed_id": fid,
                    "feed_name": feed.get("name") or url, "tags": list(feed.get("tags") or []),
                    "fetched_at": ts,
                })
            added += len(fresh)
            combined = fresh + [it for it in items if it["feed_id"] == fid]
            kept = combined[:max_per_feed] if max_per_feed else combined
            items = kept + [it for it in items if it["feed_id"] != fid]

        if fetched or errors:
            _refresh_counts(feeds, items)
            if fetched:
                _write_json_list(items_path, items)
            _write_json_list(feeds_path, feeds)

    return {
        "fetched_feeds": fetched,
        "failed_feeds": len(errors),
        "discarded_feeds": len(selected) - fetched - len(errors),
        "new_items": added,
        "total_items": len(items),
        "feeds": feeds,
        "errors": errors,
    }


def _build_offline_digest(
    target_date: str,
    items: list[dict[str, Any]],
    *,
    max_summary_chars: int = 0,
) -> str:
    if not items:
        return f"## 📰 {target_date} 技术订阅精选简报\n\n暂无缓存订阅文章，请先添加订阅源并点击拉取。\n"

    lines = [
        f"## 📰 {target_date} 技术订阅精选简报",
        "",
        f"> 本次共汇总 **{len(items)}** 篇近期技术文章（本地规则提炼）：",
        "",
    ]
    by_feed: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        fname = str(it.get("feed_name") or "未知来源")
        by_feed.setdefault(fname, []).append(it)

    for fname, group in by_feed.items():
        lines.append(f"### 📌 {fname}")
        for it in group:
            title = str(it.get("title") or "无标题")
            link = str(it.get("link") or "")
            pub = str(it.get("published") or it.get("fetched_at") or "")[:16]
            title_md = f"[{title}]({link})" if link else f"**{title}**"
            meta = f" *({pub})*" if pub else ""
            lines.append(f"- {title_md}{meta}")
            summary = str(it.get("summary") or "").strip()
            if summary:
                short = (
                    summary[:max_summary_chars] + ("…" if len(summary) > max_summary_chars else "")
                    if max_summary_chars > 0
                    else summary
                )
                lines.append(f"  > {short}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def register(ctx: PluginContext) -> None:
    """Register RSS Digest routes and background fetch job."""
    router = ctx.create_router()
    feeds_path = ctx.data_dir / "feeds.json"
    items_path = ctx.data_dir / "items.json"

    @router.get("/feeds")
    def list_feeds():
        feeds = _read_json_list(feeds_path)
        return {"code": 0, "message": "ok", "data": {"items": feeds}}

    @router.post("/feeds", status_code=201)
    def add_feed(req: FeedCreateRequest):
        raw_url = req.url.strip()
        try:
            validated_url = validate_public_http_url(raw_url)
        except AppError as exc:
            # Allow adding syntactically valid public URLs in offline environments where DNS is unreachable,
            # while still strictly blocking invalid schemes, localhost, .local/.internal, and private/reserved IPs.
            if exc.code != "E-5001":
                raise
            validated_url = raw_url

        with _DATA_LOCK:
            feeds = _read_json_list(feeds_path)
            if any(str(f.get("url") or "").strip() == validated_url for f in feeds):
                raise AppError("E-3001", "该订阅源 URL 已存在", status_code=400)

            parsed = urllib.parse.urlparse(validated_url)
            name = req.name.strip() or (parsed.hostname or validated_url)
            feed_entry = {
                "id": str(uuid.uuid4())[:12],
                "name": name,
                "url": validated_url,
                "tags": _normalize_tags(req.tags),
                "created_at": now_iso(ctx.settings.tz),
                "last_fetched_at": None,
                "last_error": "",
                "item_count": 0,
            }
            feeds.insert(0, feed_entry)
            _write_json_list(feeds_path, feeds)
        return {"code": 0, "message": "订阅源已添加", "data": feed_entry}

    @router.patch("/feeds/{feed_id}")
    def update_feed(feed_id: str, req: FeedUpdateRequest):
        if req.url is not None:
            raw_url = req.url.strip()
            try:
                validated_url = validate_public_http_url(raw_url)
            except AppError as exc:
                if exc.code != "E-5001":
                    raise
                validated_url = raw_url
        with _DATA_LOCK:
            feeds = _read_json_list(feeds_path)
            target = next((f for f in feeds if f.get("id") == feed_id), None)
            if not target:
                raise AppError("E-2001", f"订阅源不存在: {feed_id}", status_code=404)
            if req.url is not None:
                if any(f.get("id") != feed_id and str(f.get("url") or "").strip() == validated_url for f in feeds):
                    raise AppError("E-3001", "该订阅源 URL 已存在", status_code=400)
                if target["url"] != validated_url:
                    _PENDING.pop(feed_id, None)
                    target.update(url=validated_url, last_error="", last_fetched_at=None)
            old_name = target.get("name")
            if req.name is not None:
                parsed = urllib.parse.urlparse(target["url"])
                target["name"] = req.name.strip() or (parsed.hostname or target["url"])
            if req.tags is not None:
                target["tags"] = _normalize_tags(req.tags)
            if target.get("name") != old_name:
                items = _read_json_list(items_path)
                changed_items = False
                for it in items:
                    if it.get("feed_id") == feed_id:
                        it["feed_name"] = target["name"]
                        changed_items = True
                if changed_items:
                    _write_json_list(items_path, items)
            _write_json_list(feeds_path, feeds)
        return {"code": 0, "message": "订阅源已更新", "data": target}

    def remove_feeds(ids: set[str]) -> int:
        with _DATA_LOCK:
            feeds = _read_json_list(feeds_path)
            kept = [f for f in feeds if f["id"] not in ids]
            if len(kept) == len(feeds):
                return 0
            items = _read_json_list(items_path)
            for fid in ids:
                _PENDING.pop(fid, None)
            _write_json_list(feeds_path, kept)
            remaining = [it for it in items if it["feed_id"] not in ids]
            if len(remaining) != len(items):
                _write_json_list(items_path, remaining)
            return len(feeds) - len(kept)

    @router.post("/feeds/batch")
    def batch_feeds(req: FeedBatchRequest):
        ids = {x.strip() for x in req.ids if x.strip()}
        if not ids or req.action != "delete":
            raise AppError("E-3001", "请选择要删除的订阅源并指定删除操作", status_code=400)
        return {"code": 0, "message": "批量操作完成", "data": {"deleted": remove_feeds(ids)}}

    @router.delete("/feeds/{feed_id}")
    def delete_feed(feed_id: str):
        if not remove_feeds({feed_id}):
            raise AppError("E-2001", f"订阅源不存在: {feed_id}", status_code=404)
        return {"code": 0, "message": "订阅源已删除", "data": {"deleted_id": feed_id}}

    @router.post("/fetch")
    def fetch_feeds(req: FetchRequest | None = Body(default=None)):
        target_id = req.feed_id.strip() if (req and req.feed_id) else None
        result = _run_fetch_batch(ctx, target_feed_id=target_id)
        return {"code": 0, "message": "订阅拉取完成", "data": result}

    @router.get("/items")
    def list_items(
        feed_id: str = Query(default=""),
        q: str = Query(default=""),
        limit: int = Query(default=0, ge=0),
    ):
        items = _read_json_list(items_path)
        fid = feed_id.strip()
        if fid:
            items = [it for it in items if it.get("feed_id") == fid]
        qk = q.strip().lower()
        if qk:
            items = [
                it
                for it in items
                if qk in str(it.get("title") or "").lower()
                or qk in str(it.get("summary") or "").lower()
                or qk in str(it.get("feed_name") or "").lower()
                or any(qk in str(t).lower() for t in (it.get("tags") or []))
            ]
        total = len(items)
        shown = items[:limit] if limit > 0 else items
        return {"code": 0, "message": "ok", "data": {"items": shown, "total": total}}

    @router.post("/items/batch")
    def batch_items(req: ItemsBatchRequest):
        id_set = {x.strip() for x in req.ids if str(x).strip()}
        if not id_set:
            raise AppError("E-3001", "请选择至少一篇文章", status_code=400)
        with _DATA_LOCK:
            items = _read_json_list(items_path)
            if req.action == "delete":
                kept = [it for it in items if it.get("id") not in id_set]
                deleted = len(items) - len(kept)
                if deleted > 0:
                    feeds = _read_json_list(feeds_path)
                    _refresh_counts(feeds, kept)
                    _write_json_list(items_path, kept)
                    _write_json_list(feeds_path, feeds)
                return {"code": 0, "message": f"已移除 {deleted} 篇文章", "data": {"affected": deleted}}

        if req.action != "save_knowledge":
            raise AppError("E-3001", "不支持的文章操作", status_code=400)
        saved_count = 0
        for it in items:
            if it.get("id") not in id_set:
                continue
            safe_link = _sanitize_http_link(str(it.get("link") or ""))
            parts: list[str] = []
            if safe_link:
                parts.append(f"> 来源：[{safe_link}]({safe_link})")
            if it.get("feed_name"):
                parts.append(f"> 订阅源：{it.get('feed_name')}")
            if it.get("published"):
                parts.append(f"> 发布时间：{it.get('published')}")
            if parts:
                parts.append("")
            if it.get("summary"):
                parts.append("## 摘要\n\n" + str(it.get("summary")).strip())
            ctx.knowledge.create_article(
                KnowledgeCreate(
                    type="article",
                    title=str(it.get("title") or "RSS 订阅文章").strip(),
                    content="\n".join(parts).strip(),
                    source_url=safe_link,
                    reading_status="unread",
                    tags=_normalize_tags(it.get("tags") or []),
                )
            )
            saved_count += 1
        return {"code": 0, "message": f"已存入 {saved_count} 篇到知识库", "data": {"affected": saved_count}}

    @router.post("/summarize-digest")
    def summarize_digest(req: DigestRequest | None = Body(default=None)):
        body = req or DigestRequest()
        items = _read_json_list(items_path)
        if body.feed_id:
            fid = body.feed_id.strip()
            items = [it for it in items if it.get("feed_id") == fid]
        cfg_limit = _cfg_int(ctx, "digest_max_items", 0, min_val=0)
        eff_limit = cfg_limit if body.limit is None else int(body.limit)
        recent = items[:eff_limit] if eff_limit > 0 else items
        max_summary_chars = _cfg_int(ctx, "max_summary_chars", 0, min_val=0)
        max_tokens_cfg = _cfg_int(ctx, "digest_max_tokens", 0, min_val=0)
        today = today_str(ctx.settings.tz)

        if not recent:
            return {
                "code": 0,
                "message": "暂无缓存条目",
                "data": {
                    "digest_markdown": _build_offline_digest(today, [], max_summary_chars=max_summary_chars),
                    "used_ai": False,
                    "item_count": 0,
                },
            }

        want_ai = bool(ctx.config.get("ai_digest", True)) if body.use_ai is None else bool(body.use_ai)
        used_ai = False
        note_msg = "已生成本地订阅简报"
        digest_md = ""

        if want_ai and ctx.llm.is_configured():
            compact_lines: list[str] = []
            for idx, it in enumerate(recent, 1):
                raw_summ = str(it.get("summary") or "").strip()
                summ = (
                    raw_summ[:max_summary_chars] + ("…" if len(raw_summ) > max_summary_chars else "")
                    if max_summary_chars > 0
                    else raw_summ
                )
                compact_lines.append(
                    f"{idx}. [{it.get('feed_name') or ''}] {it.get('title') or ''}\n"
                    f"   URL: {it.get('link') or ''}\n"
                    f"   摘要: {summ}"
                )
            messages = [
                {
                    "role": "system",
                    "content": (
                        "你是资深技术情报编辑。请根据用户提供的 RSS 文章列表，用清晰完整的中文 Markdown "
                        "撰写今日技术精选简报：包含「今日核心趋势」「重点文章推荐（附原文链接与完整推荐理由）」「延伸思考」。"
                        "严格依据给定列表内容，不要编造未出现的文章或链接。"
                    ),
                },
                {
                    "role": "user",
                    "content": f"日期：{today}（共 {len(recent)} 篇）\n\n文章列表：\n" + "\n".join(compact_lines),
                },
            ]
            res = ctx.llm.chat(
                messages,
                temperature=0.3,
                timeout=45.0,
                max_tokens=(max_tokens_cfg if max_tokens_cfg > 0 else None),
            )
            if res.get("available") and res.get("content"):
                digest_md = str(res["content"]).strip()
                used_ai = True
                note_msg = "AI 已生成精选简报"
            else:
                note_msg = str(res.get("message") or "AI 不可用，已降级本地简报")

        if not digest_md:
            digest_md = _build_offline_digest(today, recent, max_summary_chars=max_summary_chars)

        return {
            "code": 0,
            "message": note_msg,
            "data": {
                "digest_markdown": digest_md,
                "used_ai": used_ai,
                "item_count": len(recent),
            },
        }

    @router.post("/save-item", status_code=201)
    def save_item_to_knowledge(req: SaveItemRequest):
        safe_link = _sanitize_http_link(req.link)
        parts: list[str] = []
        if safe_link:
            parts.append(f"> 来源：[{safe_link}]({safe_link})")
        if req.feed_name.strip():
            parts.append(f"> 订阅源：{req.feed_name.strip()}")
        if req.published.strip():
            parts.append(f"> 发布时间：{req.published.strip()}")
        if parts:
            parts.append("")
        if req.summary.strip():
            parts.append("## 摘要")
            parts.append("")
            parts.append(req.summary.strip())
            parts.append("")

        article = ctx.knowledge.create_article(
            KnowledgeCreate(
                type="article",
                title=req.title.strip(),
                content="\n".join(parts).strip(),
                source_url=safe_link,
                reading_status=req.reading_status,
                tags=_normalize_tags(req.tags),
            )
        )
        return {"code": 0, "message": "已存入知识库", "data": article}

    def _scheduled_fetch() -> None:
        if not ctx.is_enabled():
            return
        feeds = _read_json_list(feeds_path)
        if not feeds:
            return
        _run_fetch_batch(ctx)

    try:
        interval_minutes = int(ctx.config.get("refresh_interval_minutes", 360))
    except Exception:
        interval_minutes = 360
    ctx.register_scheduler(
        interval_seconds=max(300, interval_minutes * 60),
        fn=_scheduled_fetch,
        name="RSS 订阅定时拉取",
    )
    ctx.include_router(router)
