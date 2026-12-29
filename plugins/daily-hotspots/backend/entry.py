"""Daily Hotspots plugin backend: focus topics, customizable multi-format news sources, AI briefing & archive."""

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
from typing import Any, Literal

import httpx
from fastapi import Body, Query
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.sdk import PluginContext
from app.schemas.knowledge import KnowledgeCreate, ReadingStatus
from app.schemas.record import RecordCreate
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso, today_str

MAX_FETCH_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 3
DEFAULT_FETCH_TIMEOUT = 20.0
_DATA_LOCK = threading.RLock()
# A later refresh or a source change invalidates the earlier request, even for a restored preset.
_PENDING: dict[str, object] = {}
DEFAULT_USER_AGENT = "WorklogDailyHotspots/1.0"


def _cfg_int(ctx: PluginContext, key: str, default: int, min_val: int = 0) -> int:
    raw = ctx.config.get(key, default)
    try:
        val = int(default if raw in (None, "") else raw)
    except (TypeError, ValueError):
        val = default
    return max(min_val, val)

SourceType = Literal["rss", "json_feed", "html_links", "manual_stream"]

DEFAULT_TOPICS: list[dict[str, Any]] = [
    {
        "id": "tech",
        "name": "科技与 AI",
        "icon": "💻",
        "enabled": True,
        "builtin": True,
        "keywords": ["AI", "大模型", "开源", "芯片", "算力", "科技", "Python", "Rust", "GitHub", "Agent", "LLM", "OpenAI", "DeepSeek"],
    },
    {
        "id": "finance",
        "name": "股票与财经",
        "icon": "📈",
        "enabled": True,
        "builtin": True,
        "keywords": ["A股", "港股", "美股", "股市", "股票", "基金", "ETF", "涨停", "降息", "美联储", "财报", "券商", "宏观", "股指"],
    },
    {
        "id": "military",
        "name": "军事与防务",
        "icon": "🎖️",
        "enabled": True,
        "builtin": True,
        "keywords": ["军事", "国防", "航母", "战机", "导弹", "演习", "舰艇", "军工", "防务", "无人机", "雷达", "海军", "空军"],
    },
    {
        "id": "world",
        "name": "国际时政",
        "icon": "🌍",
        "enabled": False,
        "builtin": True,
        "keywords": ["外交", "国际", "峰会", "贸易", "关税", "欧盟", "联合国", "条约", "全球"],
    },
    {
        "id": "business",
        "name": "商业创投",
        "icon": "🚀",
        "enabled": False,
        "builtin": True,
        "keywords": ["融资", "IPO", "收购", "并购", "创业", "独角兽", "新能源", "出海", "商业"],
    },
]

KR36_FEED_URL = "https://www.36kr.com/feed"

DEFAULT_SOURCES: list[dict[str, Any]] = [
    {
        "id": "preset-hn-rss",
        "name": "Hacker News 热门",
        "url": "https://hnrss.org/frontpage",
        "source_type": "rss",
        "topic_id": "tech",
        "enabled": True,
        "builtin": True,
        "description": "全球开发者与技术社区热议榜单",
    },
    {
        "id": "preset-36kr",
        "name": "36氪科技快讯",
        "url": KR36_FEED_URL,
        "source_type": "rss",
        "topic_id": "tech",
        "enabled": True,
        "builtin": True,
        "description": "国内互联网、AI 与商业创投要闻",
    },
    {
        "id": "preset-ithome",
        "name": "IT之家资讯",
        "url": "https://www.ithome.com/rss/",
        "source_type": "rss",
        "topic_id": "tech",
        "enabled": False,
        "builtin": True,
        "description": "数码、硬件、芯片与科技动态",
    },
    {
        "id": "preset-bbc-business",
        "name": "BBC Business 财经",
        "url": "https://feeds.bbci.co.uk/news/business/rss.xml",
        "source_type": "rss",
        "topic_id": "finance",
        "enabled": True,
        "builtin": True,
        "description": "全球金融市场、股指与宏观经济报道",
    },
    {
        "id": "preset-cnbc-top",
        "name": "CNBC 市场头条",
        "url": "https://www.cnbc.com/id/100003114/device/rss/rss.html",
        "source_type": "rss",
        "topic_id": "finance",
        "enabled": False,
        "builtin": True,
        "description": "美股、财报季与华尔街股市新闻",
    },
    {
        "id": "preset-defensenews",
        "name": "Defense News 防务新闻",
        "url": "https://www.defensenews.com/arc/outboundfeeds/rss/",
        "source_type": "rss",
        "topic_id": "military",
        "enabled": True,
        "builtin": True,
        "description": "国际防务、装备与军事动态",
    },
    {
        "id": "preset-bbc-world",
        "name": "BBC World 国际新闻",
        "url": "https://feeds.bbci.co.uk/news/world/rss.xml",
        "source_type": "rss",
        "topic_id": "world",
        "enabled": False,
        "builtin": True,
        "description": "全球重大地缘政治与国际突发新闻",
    },
]


class FocusTopicItem(BaseModel):
    id: str = Field(..., min_length=1, max_length=48)
    name: str = Field(..., min_length=1, max_length=40)
    icon: str = Field(default="🔥", max_length=8)
    enabled: bool = True
    builtin: bool = False
    keywords: list[str] = Field(default_factory=list)


class FocusUpdateRequest(BaseModel):
    topics: list[FocusTopicItem] = Field(default_factory=list)
    boost_keywords: list[str] = Field(default_factory=list)
    mute_keywords: list[str] = Field(default_factory=list)


class SourceCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    source_type: SourceType = "rss"
    url: str = ""
    topic_id: str = "tech"
    enabled: bool = True
    description: str = ""
    json_items_path: str = ""
    title_field: str = ""
    url_field: str = ""
    summary_field: str = ""


class SourcePatchRequest(BaseModel):
    name: str | None = None
    url: str | None = None
    source_type: SourceType | None = None
    topic_id: str | None = None
    enabled: bool | None = None
    description: str | None = None
    json_items_path: str | None = None
    title_field: str | None = None
    url_field: str | None = None
    summary_field: str | None = None


class ManualItemCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    link: str = ""
    summary: str = ""
    topic_id: str = ""


class FetchRequest(BaseModel):
    source_id: str | None = None


class BriefingRequest(BaseModel):
    topic: str | None = None
    limit: int | None = Field(default=None, ge=0)
    use_ai: bool | None = None
    item_ids: list[str] | None = None


class SourceBatchRequest(BaseModel):
    ids: list[str] = Field(..., min_length=1)
    action: Literal["enable", "disable", "delete"]


class ItemBatchRequest(BaseModel):
    ids: list[str] = Field(..., min_length=1)
    action: Literal["save_knowledge", "save_record", "delete"]


class SaveHotspotRequest(BaseModel):
    target: Literal["knowledge", "record"] = "knowledge"
    title: str = Field(..., min_length=1, max_length=200)
    content: str = ""
    link: str = ""
    tags: list[str] = Field(default_factory=list)
    reading_status: ReadingStatus = "unread"
    source_name: str = ""


def _archive_hotspot_item(
    ctx: PluginContext,
    *,
    target: Literal["knowledge", "record"],
    title: str,
    content: str = "",
    link: str = "",
    tags: list[str] | None = None,
    reading_status: ReadingStatus = "unread",
    source_name: str = "",
) -> dict[str, Any]:
    """Archive one hotspot entry into Knowledge or Work Records cleanly."""
    safe_link = _sanitize_http_link(link)
    parts: list[str] = []
    if safe_link:
        parts.append(f"> 原文链接：[{safe_link}]({safe_link})")
    if source_name.strip():
        parts.append(f"> 消息来源：{source_name.strip()}")
    if parts:
        parts.append("")
    if content.strip():
        parts.append(content.strip())

    clean_tags = _normalize_keywords(["今日热点", *(tags or [])])[:10]
    final_body = "\n".join(parts).strip()
    clean_title = title.strip()[:200] or "未命名热点"

    if target == "record":
        created = ctx.records.create_record(
            RecordCreate(
                title=clean_title,
                content=final_body,
                type="note",
                tags=clean_tags,
                source="manual",
            )
        )
        return {"target": "record", "id": created["id"], "href": f"#/notes/{created['id']}"}

    article = ctx.knowledge.create_article(
        KnowledgeCreate(
            type="article",
            title=clean_title,
            content=final_body,
            source_url=safe_link,
            reading_status=reading_status,
            tags=clean_tags,
        )
    )
    return {"target": "knowledge", "id": article["id"], "href": f"#/knowledge/{article['id']}"}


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
    """Validate URL scheme and ensure DNS resolution only points to public IPs."""
    url = (raw_url or "").strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise AppError("E-3001", "请输入合法的 http/https 消息源链接", status_code=400)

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
        raise AppError("E-5001", f"无法解析新闻源域名: {hostname}", status_code=400) from exc

    if not infos:
        raise AppError("E-5001", f"新闻源域名无可用解析地址: {hostname}", status_code=400)

    for info in infos:
        ip_clean = info[4][0].split("%", 1)[0]
        if _is_forbidden_ip(ip_clean):
            raise AppError("E-4003", "出于安全限制，目标域名解析为内网或保留 IP", status_code=400, detail=ip_clean)

    return url


def _sanitize_http_link(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    parsed = urllib.parse.urlparse(val)
    if parsed.scheme.lower() in ("http", "https") and parsed.netloc:
        return val
    return ""


def _sniff_xml_encoding(raw_bytes: bytes) -> str | None:
    head = raw_bytes[:256].decode("ascii", errors="ignore")
    m = re.search(r'encoding=["\']([A-Za-z0-9._-]+)["\']', head)
    return m.group(1) if m else None


def fetch_url_text_safely(
    ctx: PluginContext,
    raw_url: str,
    accept: str,
    *,
    timeout_seconds: float = DEFAULT_FETCH_TIMEOUT,
    user_agent: str = DEFAULT_USER_AGENT,
) -> tuple[str, str]:
    """Fetch remote URL safely with per-redirect SSRF check and bounded size cap."""
    current_url = validate_public_http_url(raw_url)
    ua = (user_agent or DEFAULT_USER_AGENT).strip() or DEFAULT_USER_AGENT
    headers = {
        "User-Agent": ua,
        "Accept": accept,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }

    with ctx.http.client(timeout=max(5.0, float(timeout_seconds))) as client:
        for _hop in range(MAX_REDIRECTS + 1):
            try:
                with client.stream("GET", current_url, headers=headers) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("location", "")
                        if not loc:
                            raise AppError("E-5001", "新闻源重定向目标为空", status_code=502)
                        current_url = validate_public_http_url(urllib.parse.urljoin(current_url, loc))
                        continue
                    if resp.status_code >= 400:
                        raise AppError("E-5001", f"抓取新闻源失败 (HTTP {resp.status_code})", status_code=502)

                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_bytes():
                        total += len(chunk)
                        if total > MAX_FETCH_BYTES:
                            raise AppError("E-4001", "新闻源响应体积超过 2MB 上限", status_code=413)
                        chunks.append(chunk)
                    raw_bytes = b"".join(chunks)
                    encoding = resp.encoding or _sniff_xml_encoding(raw_bytes) or "utf-8"
                    return raw_bytes.decode(encoding, errors="replace"), current_url
            except AppError:
                raise
            except httpx.HTTPError as exc:
                raise AppError("E-5001", f"抓取新闻源网络异常: {type(exc).__name__}", status_code=502) from exc

    raise AppError("E-5001", "新闻源重定向次数过多", status_code=502)


class _TextStripper(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self._parts.append(data)

    def get_text(self) -> str:
        return re.sub(r"\s+", " ", html.unescape("".join(self._parts))).strip()


def _strip_html(raw: str, max_len: int = 0) -> str:
    if not raw:
        return ""
    stripper = _TextStripper()
    try:
        stripper.feed(raw)
        stripper.close()
        txt = stripper.get_text()
    except Exception:
        txt = re.sub(r"<[^>]+>", " ", html.unescape(raw))
        txt = re.sub(r"\s+", " ", txt).strip()
    if max_len > 0 and len(txt) > max_len:
        return txt[:max_len].rstrip() + "…"
    return txt


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if tag else ""


def _child_text(node: ET.Element, *names: str) -> str:
    want = {n.lower() for n in names}
    for child in node:
        if _local_tag(child.tag) in want:
            text = "".join(child.itertext()).strip()
            if text:
                return text
    return ""


def parse_rss_or_atom(xml_text: str, max_items: int = 15, max_summary_chars: int = 0) -> list[dict[str, str]]:
    """Parse RSS 2.0 or Atom 1.0 XML into normalized hotspot records."""
    cleaned = (xml_text or "").lstrip("\ufeff \t\r\n")
    if re.match(r"<(?:!doctype\s+html|html)\b", cleaned, re.IGNORECASE):
        raise AppError("E-4001", "订阅地址返回了 HTML 网页，请检查 RSS/Atom 地址或稍后重试。", status_code=422)
    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError as exc:
        raise AppError("E-4001", f"RSS/Atom XML 解析失败: {exc}", status_code=422) from exc

    items: list[dict[str, str]] = []
    root_tag = _local_tag(root.tag)

    if root_tag == "rss" or root_tag == "rdf":
        channel = next((c for c in root if _local_tag(c.tag) == "channel"), root)
        for node in channel:
            if _local_tag(node.tag) != "item":
                continue
            title = _strip_html(_child_text(node, "title"), 240)
            link = _sanitize_http_link(_child_text(node, "link"))
            raw_desc = _child_text(node, "description", "encoded", "content")
            pub = _child_text(node, "pubDate", "date", "published")
            if title:
                items.append(
                    {
                        "title": title,
                        "link": link,
                        "summary": _strip_html(raw_desc, max_summary_chars),
                        "published": pub[:64],
                    }
                )
            if max_items > 0 and len(items) >= max_items:
                break
        return items

    if root_tag == "feed":
        for node in root:
            if _local_tag(node.tag) != "entry":
                continue
            title = _strip_html(_child_text(node, "title"), 240)
            link = ""
            for child in node:
                if _local_tag(child.tag) == "link":
                    rel = (child.attrib.get("rel") or "alternate").lower()
                    href = _sanitize_http_link(child.attrib.get("href") or "")
                    if href and (rel == "alternate" or not link):
                        link = href
            if not link:
                link = _sanitize_http_link(_child_text(node, "id"))
            raw_desc = _child_text(node, "summary", "content")
            pub = _child_text(node, "published", "updated")
            if title:
                items.append(
                    {
                        "title": title,
                        "link": link,
                        "summary": _strip_html(raw_desc, max_summary_chars),
                        "published": pub[:64],
                    }
                )
            if max_items > 0 and len(items) >= max_items:
                break
        return items

    raise AppError("E-4001", f"不支持的 XML 根节点: {root.tag}", status_code=422)


def _walk_dot_path(obj: Any, dot_path: str) -> Any:
    if not dot_path:
        return obj
    cur = obj
    for part in dot_path.split("."):
        p = part.strip()
        if not p:
            continue
        if isinstance(cur, dict) and p in cur:
            cur = cur[p]
        else:
            return None
    return cur


def _pick_field(item: dict[str, Any], preferred: str, fallbacks: tuple[str, ...]) -> str:
    if preferred and preferred in item and item[preferred] is not None:
        return str(item[preferred])
    for key in fallbacks:
        if key in item and item[key] is not None:
            return str(item[key])
    return ""


def parse_json_feed(
    json_text: str,
    *,
    max_items: int = 15,
    max_summary_chars: int = 0,
    items_path: str = "",
    title_field: str = "",
    url_field: str = "",
    summary_field: str = "",
) -> list[dict[str, str]]:
    """Parse JSON Feed 1.x or generic JSON list/object payloads."""
    try:
        payload = json.loads(json_text)
    except json.JSONDecodeError as exc:
        raise AppError("E-4001", f"JSON 数据解析失败: {exc}", status_code=422) from exc

    candidates = _walk_dot_path(payload, items_path.strip()) if items_path.strip() else payload
    if isinstance(candidates, dict):
        for key in ("items", "data", "list", "articles", "news", "results", "entries"):
            val = candidates.get(key)
            if isinstance(val, list):
                candidates = val
                break
            if isinstance(val, dict) and isinstance(val.get("items"), list):
                candidates = val["items"]
                break

    if not isinstance(candidates, list):
        raise AppError("E-4001", "未能从 JSON 响应中找到条目数组（可配置 json_items_path）", status_code=422)

    out: list[dict[str, str]] = []
    for row in candidates:
        if not isinstance(row, dict):
            continue
        title = _strip_html(_pick_field(row, title_field, ("title", "name", "headline", "text")), 240)
        raw_link = _pick_field(row, url_field, ("url", "link", "href", "mobileUrl", "external_url"))
        link = _sanitize_http_link(raw_link)
        raw_sum = _pick_field(
            row,
            summary_field,
            ("summary", "desc", "description", "content_text", "content_html", "excerpt", "hotValue"),
        )
        pub = _pick_field(row, "", ("date_published", "published_at", "pubDate", "created_at", "time"))
        if title:
            out.append(
                {
                    "title": title,
                    "link": link,
                    "summary": _strip_html(raw_sum, max_summary_chars),
                    "published": pub[:64],
                }
            )
        if max_items > 0 and len(out) >= max_items:
            break
    return out


class _HeadlineHTMLParser(HTMLParser):
    """Extract clean article/topic anchor headlines from an HTML news board page."""

    _IGNORE_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "header"}

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self._ignore_depth = 0
        self._cur_href: str | None = None
        self._cur_text: list[str] = []
        self.links: list[dict[str, str]] = []
        self._seen_urls: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._IGNORE_TAGS:
            self._ignore_depth += 1
            return
        if self._ignore_depth > 0:
            return
        if t == "a":
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            href = (attr_map.get("href") or "").strip()
            if href and not href.startswith(("javascript:", "#", "mailto:")):
                abs_url = urllib.parse.urljoin(self.base_url, href) if self.base_url else href
                safe = _sanitize_http_link(abs_url)
                if safe:
                    self._cur_href = safe
                    self._cur_text = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._IGNORE_TAGS:
            self._ignore_depth = max(0, self._ignore_depth - 1)
            return
        if self._ignore_depth > 0:
            return
        if t == "a" and self._cur_href is not None:
            title = re.sub(r"\s+", " ", "".join(self._cur_text)).strip()
            url = self._cur_href
            self._cur_href = None
            self._cur_text = []
            if len(title) >= 6 and url not in self._seen_urls:
                self._seen_urls.add(url)
                self.links.append({"title": title[:240], "link": url, "summary": "", "published": ""})

    def handle_data(self, data: str) -> None:
        if self._ignore_depth > 0:
            return
        if self._cur_href is not None:
            self._cur_text.append(data)


def parse_html_headlines(html_text: str, base_url: str, max_items: int = 15) -> list[dict[str, str]]:
    """Extract top headline links cleanly from raw HTML."""
    parser = _HeadlineHTMLParser(base_url=base_url)
    parser.feed(html_text)
    parser.close()
    return parser.links[:max_items] if max_items > 0 else parser.links


def _normalize_keywords(raw: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        kw = str(item or "").strip()
        if not kw:
            continue
        low = kw.lower()
        if low not in seen:
            seen.add(low)
            out.append(kw)
    return out


def _read_json_file(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(default, list) and (not isinstance(data, list) or not all(isinstance(row, dict) for row in data)):
            raise ValueError("Invalid hotspot list")
        return data
    except (OSError, ValueError) as exc:
        raise AppError("E-5001", "无法读取热点数据，请检查文件后重试", status_code=500) from exc


def _write_json_file(path: Path, payload: Any) -> None:
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))


def _ensure_focus_config(focus_path: Path) -> dict[str, Any]:
    raw = _read_json_file(focus_path, None)
    if isinstance(raw, dict) and isinstance(raw.get("topics"), list) and raw["topics"]:
        return {
            "topics": raw["topics"],
            "boost_keywords": list(raw.get("boost_keywords") or []),
            "mute_keywords": list(raw.get("mute_keywords") or []),
            "updated_at": raw.get("updated_at") or "",
        }
    init = {
        "topics": [dict(t) for t in DEFAULT_TOPICS],
        "boost_keywords": [],
        "mute_keywords": [],
        "updated_at": "",
    }
    _write_json_file(focus_path, init)
    return init


def _ensure_sources(sources_path: Path) -> list[dict[str, Any]]:
    with _DATA_LOCK:
        raw = _read_json_file(sources_path, None)
        if sources_path.exists():
            if not isinstance(raw, list) or not all(isinstance(src, dict) for src in raw):
                raise AppError("E-5001", "热点源列表格式异常，已停止写入", status_code=500)
            # Upgrade only the shipped RSS address. Reads never persist this change.
            for src in raw:
                if (src.get("id") == "preset-36kr"
                        and src.get("builtin") is True and src.get("source_type") == "rss"
                        and src.get("url") == "https://36kr.com/feed"):
                    src["url"] = KR36_FEED_URL
            return raw
        init = [{**src, "last_fetched_at": "", "last_error": "", "item_count": 0} for src in DEFAULT_SOURCES]
        _write_json_file(sources_path, init)
        return init


def _score_item_against_focus(
    item: dict[str, Any],
    focus_cfg: dict[str, Any],
    source_topic_id: str,
) -> tuple[bool, int, list[str], list[str]]:
    """Return (is_muted, relevance_score, matched_topic_ids, matched_keywords)."""
    haystack = f"{item.get('title') or ''}\n{item.get('summary') or ''}\n{item.get('source_name') or ''}".lower()
    for mkw in focus_cfg.get("mute_keywords") or []:
        mk = str(mkw or "").strip().lower()
        if mk and mk in haystack:
            return True, -1, [], []

    matched_topics: list[str] = []
    matched_kws: list[str] = []
    score = 0

    enabled_topics = [t for t in (focus_cfg.get("topics") or []) if t.get("enabled")]
    for topic in enabled_topics:
        tid = str(topic.get("id") or "")
        topic_hits = 0
        if source_topic_id and source_topic_id == tid:
            topic_hits += 1
            score += 3
        for kw in topic.get("keywords") or []:
            kclean = str(kw or "").strip()
            if kclean and kclean.lower() in haystack:
                topic_hits += 1
                score += 4
                if kclean not in matched_kws:
                    matched_kws.append(kclean)
        if topic_hits > 0 and tid not in matched_topics:
            matched_topics.append(tid)

    for bkw in focus_cfg.get("boost_keywords") or []:
        bclean = str(bkw or "").strip()
        if bclean and bclean.lower() in haystack:
            score += 5
            if bclean not in matched_kws:
                matched_kws.append(bclean)

    return False, score, matched_topics, matched_kws[:8]


def _rescore_and_sort_items(
    raw_items: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    focus_cfg: dict[str, Any],
    max_cached: int = 500,
) -> list[dict[str, Any]]:
    src_topic_map = {str(s.get("id") or ""): str(s.get("topic_id") or "") for s in sources}
    scored: list[dict[str, Any]] = []
    for it in raw_items:
        sid = str(it.get("source_id") or "")
        stopic = str(it.get("source_topic_id") or src_topic_map.get(sid, ""))
        muted, score, mtopics, mkws = _score_item_against_focus(it, focus_cfg, stopic)
        if muted:
            continue
        copy_item = dict(it)
        copy_item["source_topic_id"] = stopic
        copy_item["relevance_score"] = score
        copy_item["matched_topics"] = mtopics
        copy_item["matched_keywords"] = mkws
        scored.append(copy_item)

    scored.sort(
        key=lambda x: (
            int(x.get("relevance_score") or 0),
            str(x.get("fetched_at") or ""),
        ),
        reverse=True,
    )
    return scored[:max_cached] if max_cached > 0 else scored


def _build_offline_briefing(
    today: str,
    items: list[dict[str, Any]],
    topics: list[dict[str, Any]],
    max_summary_chars: int = 0,
) -> str:
    topic_name_map = {t["id"]: f"{t.get('icon', '🔥')} {t['name']}" for t in topics}
    if not items:
        return f"# {today} 今日热点早报\n\n暂无符合当前关注点的热点条目，请先点击「立即抓取热点」或调整关注点配置。"

    lines = [f"# {today} 今日热点情报早报", "", f"> 共汇聚筛选 **{len(items)}** 条热点资讯。", ""]
    buckets: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        mtopics = it.get("matched_topics") or []
        key = mtopics[0] if mtopics else (it.get("source_topic_id") or "general")
        buckets.setdefault(key, []).append(it)

    for tid, group in buckets.items():
        heading = topic_name_map.get(tid, "📌 其他动态")
        lines.append(f"## {heading} ({len(group)})")
        lines.append("")
        for idx, it in enumerate(group, 1):
            title = it.get("title") or "无标题"
            link = it.get("link") or ""
            sname = it.get("source_name") or ""
            kws = " / ".join(it.get("matched_keywords") or [])
            title_part = f"[{title}]({link})" if link else title
            meta_bits = [bit for bit in [sname, f"命中: {kws}" if kws else ""] if bit]
            meta_str = f"（{' · '.join(meta_bits)}）" if meta_bits else ""
            lines.append(f"{idx}. **{title_part}**{meta_str}")
            summ = str(it.get("summary") or "").strip()
            if summ:
                if max_summary_chars > 0 and len(summ) > max_summary_chars:
                    summ = summ[:max_summary_chars].rstrip() + "…"
                lines.append(f"   - {summ}")
        lines.append("")

    return "\n".join(lines).strip()


def _run_fetch_batch(
    ctx: PluginContext,
    target_source_id: str | None = None,
) -> dict[str, Any]:
    focus_path = ctx.data_dir / "focus.json"
    sources_path = ctx.data_dir / "sources.json"
    items_path = ctx.data_dir / "items.json"

    batch = object()
    with _DATA_LOCK:
        sources_snapshot = _ensure_sources(sources_path)
        existing_snapshot = _read_json_file(items_path, [])
        targets = [
            dict(s)
            for s in sources_snapshot
            if (target_source_id and s.get("id") == target_source_id)
            or (not target_source_id and s.get("enabled"))
        ]
        if target_source_id and not targets:
            raise AppError("E-2001", f"新闻源不存在: {target_source_id}", status_code=404)
        dedup_keys: set[str] = {
            str(it.get("dedup_key") or f"{it.get('source_id')}::{it.get('link') or it.get('title')}")
            for it in existing_snapshot
        }

        for src in targets:
            _PENDING[src["id"]] = batch

    max_per_source = _cfg_int(ctx, "max_items_per_source", 20)
    max_cached = _cfg_int(ctx, "max_cached_items", 500)
    max_summary_chars = _cfg_int(ctx, "max_summary_chars", 0)
    fetch_timeout = float(_cfg_int(ctx, "fetch_timeout_seconds", 20, min_val=5))
    user_agent = str(ctx.config.get("custom_user_agent", DEFAULT_USER_AGENT) or DEFAULT_USER_AGENT)

    now_ts = now_iso(ctx.settings.tz)
    collected_fresh: list[dict[str, Any]] = []
    source_updates: dict[str, dict[str, Any]] = {}

    for src in targets:
        with _DATA_LOCK:
            if _PENDING.get(src["id"]) is not batch:
                continue
        stype = src.get("source_type", "rss")
        if stype == "manual_stream":
            source_updates[src["id"]] = {"last_fetched_at": now_ts, "last_error": ""}
            continue

        raw_url = str(src.get("url") or "").strip()
        if not raw_url:
            source_updates[src["id"]] = {"last_error": "缺少抓取 URL"}
            continue

        try:
            if stype == "rss":
                txt, _ = fetch_url_text_safely(ctx,
                    raw_url,
                    "application/rss+xml,application/atom+xml,application/xml,text/xml;q=0.9,*/*;q=0.8",
                    timeout_seconds=fetch_timeout,
                    user_agent=user_agent,
                )
                parsed_rows = parse_rss_or_atom(txt, max_items=max_per_source, max_summary_chars=max_summary_chars)
            elif stype == "json_feed":
                txt, _ = fetch_url_text_safely(ctx,
                    raw_url,
                    "application/json,application/feed+json,*/*;q=0.8",
                    timeout_seconds=fetch_timeout,
                    user_agent=user_agent,
                )
                parsed_rows = parse_json_feed(
                    txt,
                    max_items=max_per_source,
                    max_summary_chars=max_summary_chars,
                    items_path=str(src.get("json_items_path") or ""),
                    title_field=str(src.get("title_field") or ""),
                    url_field=str(src.get("url_field") or ""),
                    summary_field=str(src.get("summary_field") or ""),
                )
            elif stype == "html_links":
                txt, resolved = fetch_url_text_safely(ctx,
                    raw_url,
                    "text/html,application/xhtml+xml,*/*;q=0.8",
                    timeout_seconds=fetch_timeout,
                    user_agent=user_agent,
                )
                parsed_rows = parse_html_headlines(txt, base_url=resolved, max_items=max_per_source)
            else:
                raise AppError("E-3001", f"不支持的消息源类型: {stype}", status_code=400)

            source_updates[src["id"]] = {
                "last_fetched_at": now_ts,
                "last_error": "",
                "item_count": len(parsed_rows),
            }

            for row in parsed_rows:
                dkey = f"{src['id']}::{row.get('link') or row.get('title')}"
                if dkey in dedup_keys:
                    continue
                dedup_keys.add(dkey)
                collected_fresh.append(
                    {
                        "id": str(uuid.uuid4()),
                        "dedup_key": dkey,
                        "source_id": src["id"],
                        "source_name": src["name"],
                        "source_type": stype,
                        "source_topic_id": src.get("topic_id") or "",
                        "title": row["title"],
                        "link": row.get("link") or "",
                        "summary": row.get("summary") or "",
                        "published": row.get("published") or "",
                        "fetched_at": now_ts,
                    }
                )
        except Exception as exc:
            source_updates[src["id"]] = {
                "last_fetched_at": now_ts,
                "last_error": (exc.message if isinstance(exc, AppError) and exc.message else f"抓取异常: {type(exc).__name__}")[:180],
            }

    with _DATA_LOCK:
        # Re-read latest on-disk state so concurrent API edits/adds during slow network fetches are never clobbered.
        focus_cfg = _ensure_focus_config(focus_path)
        latest_sources = _ensure_sources(sources_path)
        latest_src_map = {str(s.get("id") or ""): s for s in latest_sources}
        applied = set()
        failed_sources = 0
        for sid, upd in source_updates.items():
            if _PENDING.get(sid) is not batch:
                continue
            del _PENDING[sid]
            if sid in latest_src_map:
                latest_src_map[sid].update(upd)
                applied.add(sid)
                if upd["last_error"]:
                    failed_sources += 1

        latest_items = _read_json_file(items_path, [])
        latest_dkeys = {
            str(it.get("dedup_key") or f"{it.get('source_id')}::{it.get('link') or it.get('title')}")
            for it in latest_items
        }
        deduped_fresh: list[dict[str, Any]] = []
        for it in collected_fresh:
            src_now = latest_src_map.get(str(it.get("source_id") or ""))
            if src_now is None or it["source_id"] not in applied:
                continue
            dkey = str(it.get("dedup_key") or "")
            if dkey in latest_dkeys:
                continue
            latest_dkeys.add(dkey)
            it["source_name"] = src_now.get("name") or it.get("source_name") or ""
            it["source_topic_id"] = src_now.get("topic_id") or ""
            deduped_fresh.append(it)

        merged = deduped_fresh + latest_items
        final_items = _rescore_and_sort_items(merged, latest_sources, focus_cfg, max_cached=max_cached)
        if applied:
            _write_json_file(sources_path, latest_sources)
            _write_json_file(items_path, final_items)

    return {
        "fetched_sources": len(applied) - failed_sources,
        "discarded_sources": len(targets) - len(applied),
        "failed_sources": failed_sources,
        "new_items": len(deduped_fresh),
        "total_cached": len(final_items),
        "fetched_at": now_ts,
    }


def register(ctx: PluginContext) -> None:
    """Register daily-hotspots routes and scheduled fetcher."""
    router = ctx.create_router()
    focus_path = ctx.data_dir / "focus.json"
    sources_path = ctx.data_dir / "sources.json"
    items_path = ctx.data_dir / "items.json"

    @router.get("/overview")
    def get_overview(
        topic: str = Query(default=""),
        source_id: str = Query(default=""),
        source_type: str = Query(default=""),
        q: str = Query(default=""),
        matched_only: bool | None = Query(default=None),
        match_status: str = Query(default=""),
        start_date: str = Query(default=""),
        end_date: str = Query(default=""),
        sort: str = Query(default="relevance"),
        page: int | None = Query(default=None, ge=1),
        page_size: int = Query(default=10, ge=5, le=100),
        limit: int | None = Query(default=None, ge=1, le=200),
    ) -> dict[str, Any]:
        focus_cfg = _ensure_focus_config(focus_path)
        sources = _ensure_sources(sources_path)
        raw_items = _read_json_file(items_path, [])
        items = _rescore_and_sort_items(
            raw_items,
            sources,
            focus_cfg,
            max_cached=_cfg_int(ctx, "max_cached_items", 500),
        )

        src_type_map = {str(s.get("id") or ""): str(s.get("source_type") or "") for s in sources}
        strict_default = bool(ctx.config.get("strict_focus_filter", False))
        ms_clean = match_status.strip().lower()
        only_matched = strict_default if matched_only is None else bool(matched_only)

        filtered = list(items)
        if topic.strip():
            t_want = topic.strip()
            filtered = [
                it
                for it in filtered
                if t_want in (it.get("matched_topics") or []) or it.get("source_topic_id") == t_want
            ]
        if source_id.strip():
            s_want = source_id.strip()
            filtered = [it for it in filtered if it.get("source_id") == s_want]
        if source_type.strip():
            st_want = source_type.strip()
            filtered = [
                it
                for it in filtered
                if (it.get("source_type") or src_type_map.get(str(it.get("source_id") or ""), "")) == st_want
            ]

        if ms_clean == "high":
            filtered = [it for it in filtered if int(it.get("relevance_score") or 0) >= 10]
        elif ms_clean == "unmatched":
            filtered = [it for it in filtered if int(it.get("relevance_score") or 0) <= 0]
        elif ms_clean == "matched" or (ms_clean == "" and only_matched):
            filtered = [it for it in filtered if int(it.get("relevance_score") or 0) > 0]

        sd_want = start_date.strip()
        if sd_want:
            filtered = [it for it in filtered if str(it.get("fetched_at") or "")[:10] >= sd_want]
        ed_want = end_date.strip()
        if ed_want:
            filtered = [
                it
                for it in filtered
                if (str(it.get("fetched_at") or "")[:10] != "") and str(it.get("fetched_at") or "")[:10] <= ed_want
            ]

        if q.strip():
            ql = q.strip().lower()
            filtered = [
                it
                for it in filtered
                if ql in (it.get("title") or "").lower()
                or ql in (it.get("summary") or "").lower()
                or ql in (it.get("source_name") or "").lower()
                or any(ql in str(kw).lower() for kw in (it.get("matched_keywords") or []))
            ]

        sort_key = sort.strip().lower()
        if sort_key == "-fetched_at":
            filtered.sort(
                key=lambda x: (str(x.get("fetched_at") or ""), int(x.get("relevance_score") or 0)),
                reverse=True,
            )
        elif sort_key == "fetched_at":
            filtered.sort(
                key=lambda x: (str(x.get("fetched_at") or ""), -int(x.get("relevance_score") or 0)),
            )
        elif sort_key == "title":
            filtered.sort(key=lambda x: str(x.get("title") or "").lower())

        topic_counts: dict[str, int] = {}
        for it in items:
            for tid in (it.get("matched_topics") or []):
                topic_counts[tid] = topic_counts.get(tid, 0) + 1

        total_filtered = len(filtered)
        if limit is not None and page is None:
            eff_size = limit
            total_pages = max(1, (total_filtered + eff_size - 1) // eff_size)
            cur_page = 1
            paged_items = filtered[:eff_size]
        else:
            eff_size = page_size
            total_pages = max(1, (total_filtered + eff_size - 1) // eff_size)
            cur_page = min(page or 1, total_pages)
            start_idx = (cur_page - 1) * eff_size
            paged_items = filtered[start_idx : start_idx + eff_size]

        return {
            "code": 0,
            "message": "ok",
            "data": {
                "date": today_str(ctx.settings.tz),
                "focus": focus_cfg,
                "sources": sources,
                "items": paged_items,
                "page": cur_page,
                "page_size": eff_size,
                "total_pages": total_pages,
                "total_filtered": total_filtered,
                "stats": {
                    "total_cached": len(items),
                    "matched_count": sum(1 for it in items if int(it.get("relevance_score") or 0) > 0),
                    "enabled_sources": sum(1 for s in sources if s.get("enabled")),
                    "total_sources": len(sources),
                    "enabled_topics": sum(1 for t in (focus_cfg.get("topics") or []) if t.get("enabled")),
                    "topic_counts": topic_counts,
                },
            },
        }

    @router.put("/focus")
    def update_focus(body: FocusUpdateRequest) -> dict[str, Any]:
        cleaned_topics: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for t in body.topics:
            tid = re.sub(r"[^a-z0-9_-]", "-", t.id.strip().lower()).strip("-")
            if not tid or tid in seen_ids:
                continue
            seen_ids.add(tid)
            cleaned_topics.append(
                {
                    "id": tid,
                    "name": t.name.strip(),
                    "icon": (t.icon or "🔥").strip() or "🔥",
                    "enabled": bool(t.enabled),
                    "builtin": bool(t.builtin),
                    "keywords": _normalize_keywords(t.keywords),
                }
            )
        if not cleaned_topics:
            raise AppError("E-3001", "至少保留一个关注领域", status_code=400)

        new_cfg = {
            "topics": cleaned_topics,
            "boost_keywords": _normalize_keywords(body.boost_keywords),
            "mute_keywords": _normalize_keywords(body.mute_keywords),
            "updated_at": now_iso(ctx.settings.tz),
        }
        with _DATA_LOCK:
            _write_json_file(focus_path, new_cfg)

            sources = _ensure_sources(sources_path)
            raw_items = _read_json_file(items_path, [])
            if raw_items:
                _write_json_file(
                    items_path,
                    _rescore_and_sort_items(
                        raw_items,
                        sources,
                        new_cfg,
                        max_cached=_cfg_int(ctx, "max_cached_items", 500),
                    ),
                )

        return {"code": 0, "message": "关注点设置已保存", "data": new_cfg}

    @router.post("/sources", status_code=201)
    def create_source(body: SourceCreateRequest) -> dict[str, Any]:
        clean_url = body.url.strip()
        if body.source_type != "manual_stream":
            clean_url = validate_public_http_url(clean_url)

        new_src = {
            "id": f"custom-{uuid.uuid4().hex[:10]}",
            "name": body.name.strip(),
            "url": clean_url,
            "source_type": body.source_type,
            "topic_id": body.topic_id.strip() or "tech",
            "enabled": bool(body.enabled),
            "builtin": False,
            "description": body.description.strip(),
            "json_items_path": body.json_items_path.strip(),
            "title_field": body.title_field.strip(),
            "url_field": body.url_field.strip(),
            "summary_field": body.summary_field.strip(),
            "last_fetched_at": "",
            "last_error": "",
            "item_count": 0,
        }
        with _DATA_LOCK:
            sources = _ensure_sources(sources_path)
            sources.insert(0, new_src)
            _write_json_file(sources_path, sources)
        return {"code": 0, "message": "自定义新闻源已添加", "data": new_src}

    @router.patch("/sources/{source_id}")
    def patch_source(source_id: str, body: SourcePatchRequest) -> dict[str, Any]:
        updates = body.model_dump(exclude_none=True)
        if "name" in updates:
            clean_name = str(updates["name"]).strip()
            if not clean_name:
                raise AppError("E-3001", "新闻源名称不能为空", status_code=400)
            updates["name"] = clean_name

        with _DATA_LOCK:
            sources = _ensure_sources(sources_path)
            target = next((s for s in sources if s.get("id") == source_id), None)
            if not target:
                raise AppError("E-2001", f"新闻源不存在: {source_id}", status_code=404)

            next_type = updates.get("source_type", target.get("source_type", "rss"))
            if next_type == "manual_stream":
                if "url" in updates or "source_type" in updates:
                    updates["url"] = ""
            elif "url" in updates or "source_type" in updates:
                candidate_url = str(updates.get("url", target.get("url", ""))).strip()
                updates["url"] = validate_public_http_url(candidate_url)

            fetch_fields = ("url", "source_type", "json_items_path", "title_field", "url_field", "summary_field")
            if any(k in updates and updates[k] != target.get(k, "") for k in fetch_fields):
                _PENDING.pop(source_id, None)
                target.update(last_error="", last_fetched_at=None, item_count=0)
            if updates.get("enabled") is False and target.get("enabled"):
                _PENDING.pop(source_id, None)

            for key, val in updates.items():
                target[key] = val.strip() if isinstance(val, str) else val

            focus_cfg = _ensure_focus_config(focus_path)
            raw_items = _read_json_file(items_path, [])
            _write_json_file(sources_path, sources)
            if raw_items:
                if "name" in updates or "topic_id" in updates:
                    for it in raw_items:
                        if it.get("source_id") == source_id:
                            it["source_name"] = target["name"]
                            it["source_topic_id"] = target.get("topic_id") or ""
                _write_json_file(
                    items_path,
                    _rescore_and_sort_items(
                        raw_items,
                        sources,
                        focus_cfg,
                        max_cached=_cfg_int(ctx, "max_cached_items", 500),
                    ),
                )
        return {"code": 0, "message": "新闻源配置已更新", "data": target}

    @router.delete("/sources/{source_id}")
    def delete_source(source_id: str) -> dict[str, Any]:
        with _DATA_LOCK:
            sources = _ensure_sources(sources_path)
            kept = [s for s in sources if s.get("id") != source_id]
            if len(kept) == len(sources):
                raise AppError("E-2001", f"新闻源不存在: {source_id}", status_code=404)
            _PENDING.pop(source_id, None)
            raw_items = _read_json_file(items_path, [])
            _write_json_file(sources_path, kept)
            _write_json_file(items_path, [it for it in raw_items if it.get("source_id") != source_id])
        return {"code": 0, "message": "新闻源已移除", "data": {"deleted_id": source_id}}

    @router.post("/sources/batch")
    def batch_sources(body: SourceBatchRequest) -> dict[str, Any]:
        want_ids = {str(sid).strip() for sid in body.ids if str(sid).strip()}
        if not want_ids:
            raise AppError("E-3001", "请至少选择一个新闻源", status_code=400)

        with _DATA_LOCK:
            sources = _ensure_sources(sources_path)
            affected = 0
            if body.action in ("delete", "disable"):
                for sid in want_ids:
                    _PENDING.pop(sid, None)
            if body.action == "delete":
                kept = [s for s in sources if s.get("id") not in want_ids]
                affected = len(sources) - len(kept)
                raw_items = _read_json_file(items_path, [])
                _write_json_file(sources_path, kept)
                _write_json_file(items_path, [it for it in raw_items if it.get("source_id") not in want_ids])
            else:
                enable_flag = body.action == "enable"
                for src in sources:
                    if src.get("id") in want_ids:
                        src["enabled"] = enable_flag
                        affected += 1
                _write_json_file(sources_path, sources)

        action_label = {"enable": "启用", "disable": "停用", "delete": "移除"}[body.action]
        return {
            "code": 0,
            "message": f"已批量{action_label} {affected} 个新闻源",
            "data": {"affected": affected, "action": body.action},
        }

    @router.post("/sources/restore-presets")
    def restore_preset_sources() -> dict[str, Any]:
        with _DATA_LOCK:
            sources = _ensure_sources(sources_path)
            existing_ids = {s.get("id") for s in sources}
            added = 0
            for preset in DEFAULT_SOURCES:
                if preset["id"] not in existing_ids:
                    sources.append({**preset, "last_fetched_at": "", "last_error": "", "item_count": 0})
                    added += 1
            _write_json_file(sources_path, sources)
        return {"code": 0, "message": f"已补齐 {added} 个内置预设新闻源", "data": {"added": added, "total": len(sources)}}

    @router.post("/sources/{source_id}/manual-item", status_code=201)
    def add_manual_item(source_id: str, body: ManualItemCreateRequest) -> dict[str, Any]:
        safe_link = _sanitize_http_link(body.link)
        with _DATA_LOCK:
            sources = _ensure_sources(sources_path)
            target = next((s for s in sources if s.get("id") == source_id), None)
            if not target:
                raise AppError("E-2001", f"消息源不存在: {source_id}", status_code=404)

            focus_cfg = _ensure_focus_config(focus_path)
            now_ts = now_iso(ctx.settings.tz)
            raw_items = _read_json_file(items_path, [])

            new_item = {
                "id": str(uuid.uuid4()),
                "dedup_key": f"{source_id}::{safe_link or body.title.strip()}::{uuid.uuid4().hex[:6]}",
                "source_id": source_id,
                "source_name": target["name"],
                "source_type": target.get("source_type", "manual_stream"),
                "source_topic_id": body.topic_id.strip() or target.get("topic_id") or "",
                "title": body.title.strip(),
                "link": safe_link,
                "summary": body.summary.strip(),
                "published": now_ts[:16],
                "fetched_at": now_ts,
            }
            target["item_count"] = int(target.get("item_count") or 0) + 1
            target["last_fetched_at"] = now_ts
            final_items = _rescore_and_sort_items(
                [new_item, *raw_items],
                sources,
                focus_cfg,
                max_cached=_cfg_int(ctx, "max_cached_items", 500),
            )
            _write_json_file(sources_path, sources)
            _write_json_file(items_path, final_items)

            enriched = next((it for it in final_items if it["id"] == new_item["id"]), new_item)
        return {"code": 0, "message": "自定义热点已录入", "data": enriched}

    @router.post("/fetch")
    def fetch_hotspots(req: FetchRequest | None = Body(default=None)) -> dict[str, Any]:
        sid = req.source_id.strip() if (req and req.source_id) else None
        result = _run_fetch_batch(ctx, target_source_id=sid)
        return {"code": 0, "message": "今日热点拉取完成", "data": result}

    @router.post("/briefing")
    def generate_briefing(req: BriefingRequest | None = Body(default=None)) -> dict[str, Any]:
        body = req or BriefingRequest()
        focus_cfg = _ensure_focus_config(focus_path)
        sources = _ensure_sources(sources_path)
        raw_items = _read_json_file(items_path, [])
        max_cached = _cfg_int(ctx, "max_cached_items", 500)
        items = _rescore_and_sort_items(
            raw_items,
            sources,
            focus_cfg,
            max_cached=max_cached,
        )
        if body.topic:
            tw = body.topic.strip()
            items = [it for it in items if tw in (it.get("matched_topics") or []) or it.get("source_topic_id") == tw]
        if body.item_ids:
            want_item_ids = {str(iid).strip() for iid in body.item_ids if str(iid).strip()}
            items = [it for it in items if str(it.get("id") or "") in want_item_ids]

        total_candidates = len(items)
        effective_limit = _cfg_int(ctx, "briefing_max_items", 0) if body.limit is None else int(body.limit)
        recent = items[:effective_limit] if effective_limit > 0 else items
        today = today_str(ctx.settings.tz)
        topics = focus_cfg.get("topics") or []
        max_summary_chars = _cfg_int(ctx, "max_summary_chars", 0)
        max_tokens_cfg = _cfg_int(ctx, "briefing_max_tokens", 0)
        llm_timeout_sec = float(_cfg_int(ctx, "llm_timeout_seconds", 90, min_val=15))

        if not recent:
            return {
                "code": 0,
                "message": "暂无热点条目",
                "data": {
                    "briefing_markdown": _build_offline_briefing(today, [], topics, max_summary_chars=max_summary_chars),
                    "used_ai": False,
                    "item_count": 0,
                    "total_candidates": 0,
                    "truncated": False,
                },
            }

        want_ai = bool(ctx.config.get("ai_briefing", True)) if body.use_ai is None else bool(body.use_ai)
        used_ai = False
        msg = "已按关注领域生成本地今日热点早报"
        briefing_md = ""

        if want_ai and ctx.llm.is_configured():
            enabled_names = [t["name"] for t in topics if t.get("enabled")]
            compact_lines: list[str] = []
            for idx, it in enumerate(recent, 1):
                summ = str(it.get("summary") or "").strip()
                if max_summary_chars > 0 and len(summ) > max_summary_chars:
                    summ = summ[:max_summary_chars].rstrip() + "…"
                compact_lines.append(
                    f"{idx}. [{it.get('source_name') or ''}] {it.get('title') or ''}\n"
                    f"   领域: {','.join(it.get('matched_topics') or []) or it.get('source_topic_id') or '综合'} | 链接: {it.get('link') or ''}\n"
                    f"   摘要: {summ}"
                )
            res = ctx.llm.chat(
                [
                    {
                        "role": "system",
                        "content": (
                            "你是私人情报分析师。请依据用户关注领域与给定热点条目列表，撰写结构清晰、内容完整的中文 Markdown《今日热点早报》，"
                            "按领域分节提炼核心看点与潜在影响并附原链接；请确保覆盖所有重要条目且不要在中途省略或截断。严禁捏造列表外新闻。"
                        ),
                    },
                    {
                        "role": "user",
                        "content": f"日期：{today}\n用户关注领域：{', '.join(enabled_names) or '综合'}\n\n热点列表（共 {len(recent)} 条）：\n" + "\n".join(compact_lines),
                    },
                ],
                temperature=0.3,
                timeout=llm_timeout_sec,
                max_tokens=(max_tokens_cfg if max_tokens_cfg > 0 else None),
            )
            if res.get("available") and res.get("content"):
                briefing_md = str(res["content"]).strip()
                used_ai = True
                msg = "AI 已生成完整今日热点早报"
            else:
                msg = str(res.get("message") or "AI 不可用，已降级本地热点早报")

        if not briefing_md:
            briefing_md = _build_offline_briefing(today, recent, topics, max_summary_chars=max_summary_chars)

        return {
            "code": 0,
            "message": msg,
            "data": {
                "briefing_markdown": briefing_md,
                "used_ai": used_ai,
                "item_count": len(recent),
                "total_candidates": total_candidates,
                "truncated": len(recent) < total_candidates,
                "max_tokens_limit": max_tokens_cfg,
            },
        }

    @router.post("/items/batch")
    def batch_items(body: ItemBatchRequest) -> dict[str, Any]:
        want_ids = {str(iid).strip() for iid in body.ids if str(iid).strip()}
        if not want_ids:
            raise AppError("E-3001", "请至少选择一条热点条目", status_code=400)

        with _DATA_LOCK:
            focus_cfg = _ensure_focus_config(focus_path)
            sources = _ensure_sources(sources_path)
            raw_items = _read_json_file(items_path, [])

            if body.action == "delete":
                kept = [it for it in raw_items if str(it.get("id") or "") not in want_ids]
                affected = len(raw_items) - len(kept)
                src_counts: dict[str, int] = {}
                for it in kept:
                    sid = str(it.get("source_id") or "")
                    if sid:
                        src_counts[sid] = src_counts.get(sid, 0) + 1
                for src in sources:
                    sid = str(src.get("id") or "")
                    if any(it.get("source_id") == sid for it in raw_items):
                        src["item_count"] = src_counts.get(sid, 0)
                _write_json_file(sources_path, sources)
                _write_json_file(items_path, kept)
                return {
                    "code": 0,
                    "message": f"已批量删除 {affected} 条热点条目",
                    "data": {"affected": affected, "action": "delete"},
                }

            rescored = _rescore_and_sort_items(
                raw_items,
                sources,
                focus_cfg,
                max_cached=_cfg_int(ctx, "max_cached_items", 500),
            )
            selected_items = [it for it in rescored if str(it.get("id") or "") in want_ids]

        topic_names = {t.get("id"): t.get("name") or t.get("id") for t in (focus_cfg.get("topics") or [])}
        archive_target: Literal["knowledge", "record"] = "record" if body.action == "save_record" else "knowledge"
        created_ids: list[str] = []
        for it in selected_items:
            tags = [
                *(str(topic_names.get(tid) or tid) for tid in (it.get("matched_topics") or [])),
                *(str(kw) for kw in (it.get("matched_keywords") or [])),
            ]
            res = _archive_hotspot_item(
                ctx,
                target=archive_target,
                title=str(it.get("title") or ""),
                content=str(it.get("summary") or ""),
                link=str(it.get("link") or ""),
                tags=tags,
                reading_status="unread",
                source_name=str(it.get("source_name") or ""),
            )
            created_ids.append(res["id"])

        msg_target = "工作记录" if archive_target == "record" else "知识库"
        return {
            "code": 0,
            "message": f"已批量存入 {len(created_ids)} 条热点至{msg_target}",
            "data": {"affected": len(created_ids), "created_ids": created_ids, "action": body.action},
        }

    @router.post("/save", status_code=201)
    def save_hotspot(req: SaveHotspotRequest) -> dict[str, Any]:
        saved = _archive_hotspot_item(
            ctx,
            target=req.target,
            title=req.title,
            content=req.content,
            link=req.link,
            tags=req.tags,
            reading_status=req.reading_status,
            source_name=req.source_name,
        )
        return {
            "code": 0,
            "message": "已存入工作记录" if req.target == "record" else "已存入知识库",
            "data": saved,
        }

    def _scheduled_fetch() -> None:
        if not ctx.is_enabled():
            return
        sources = _ensure_sources(sources_path)
        if not any(s.get("enabled") and s.get("source_type") != "manual_stream" for s in sources):
            return
        _run_fetch_batch(ctx)

    try:
        interval_minutes = int(ctx.config.get("refresh_interval_minutes", 120))
    except Exception:
        interval_minutes = 120
    ctx.register_scheduler(
        interval_seconds=max(900, interval_minutes * 60),
        fn=_scheduled_fetch,
        name="今日热点定时刷新",
    )
    ctx.include_router(router)
