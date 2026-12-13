"""Obsidian / Notion / Bookmarks bridge plugin backend."""

from __future__ import annotations

import datetime as dt
import io
import json
import re
import stat
import threading
import uuid
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal

import yaml
from fastapi import File, Form, Query, Response, UploadFile
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.knowledge import KnowledgeCreate, ReadingStatus
from app.schemas.record import RecordCreate
from app.utils.file_utils import atomic_write_text
from app.utils.markdown_utils import dump_markdown
from app.utils.time_utils import now_iso

_LOCK = threading.RLock()

MAX_ZIP_FILES = 500
MAX_ZIP_UNCOMPRESSED_BYTES = 25 * 1024 * 1024
MAX_UPLOAD_BYTES = 25 * 1024 * 1024

VALID_SOURCE_FORMATS = ("auto", "obsidian_md", "obsidian_zip", "notion_zip", "bookmarks_html")
_MARKDOWN_EXTS = {".md", ".markdown", ".txt"}
_HTML_EXTS = {".html", ".htm"}

_NOTION_ID_RE = re.compile(
    r"\s+(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$"
)
_FENCED_CODE_RE = re.compile(
    r"(^[ \t]*```[\s\S]*?(?:^[ \t]*```[ \t]*$|\Z)|^[ \t]*~~~[\s\S]*?(?:^[ \t]*~~~[ \t]*$|\Z))",
    re.MULTILINE,
)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_WIKILINK_RE = re.compile(r"\[\[([^\[\]\n]+)\]\]")
_H1_RE = re.compile(r"^\s*#\s+(.+?)\s*$", re.MULTILINE)
_UNSAFE_URL_SCHEME_RE = re.compile(r"^\s*(javascript|vbscript|data):", re.IGNORECASE)
_FILENAME_SANITIZE_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class ImportCommitItem(BaseModel):
    """Single parsed item submitted for batch import."""

    temp_id: str = ""
    title: str = Field(..., min_length=1, max_length=300)
    content: str = ""
    tags: list[str] = Field(default_factory=list)
    source_url: str = ""
    wikilinks: list[str] = Field(default_factory=list)


class ImportCommitRequest(BaseModel):
    """Batch import commit payload."""

    items: list[ImportCommitItem] = Field(..., min_length=1)
    target: Literal["knowledge", "record"] = "knowledge"
    reading_status: ReadingStatus = "unread"
    link_wikilinks: bool = True
    extra_tags: list[str] = Field(default_factory=list)


def _decode_bytes(raw: bytes) -> str:
    """Decode bytes cleanly supporting UTF-8 BOM and common Chinese encodings."""
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _clean_notion_stem(name: str) -> str:
    """Strip Notion's trailing 32-hex or hyphenated UUID from file/folder names."""
    return _NOTION_ID_RE.sub("", (name or "").strip()).strip()


def _normalize_tags(raw_tags: Any) -> list[str]:
    """Normalize tags from YAML lists, comma/space strings, or folder lists."""
    candidates: list[str] = []
    if isinstance(raw_tags, list):
        for item in raw_tags:
            candidates.append(str(item))
    elif isinstance(raw_tags, str):
        # Support "a, b" or "#a #b"
        parts = re.split(r"[,，\s]+", raw_tags) if "#" in raw_tags or "," in raw_tags or "，" in raw_tags else [raw_tags]
        candidates.extend(parts)
    elif raw_tags is not None:
        candidates.append(str(raw_tags))

    seen: set[str] = set()
    out: list[str] = []
    for cand in candidates:
        clean = cand.strip().lstrip("#").strip()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean[:64])
    return out


def _sanitize_source_url(raw_url: str, *, strict: bool = False) -> str:
    """Validate and clean source_url, rejecting dangerous URI schemes."""
    clean = (raw_url or "").strip()
    if not clean:
        return ""
    if _UNSAFE_URL_SCHEME_RE.match(clean):
        if strict:
            raise AppError("E-3001", f"不支持危险的 URL 协议: {clean[:40]}", status_code=400)
        return ""
    return clean


def _extract_wikilinks(body: str) -> list[str]:
    """Extract unique [[wikilink]] targets while ignoring fenced and inline code blocks."""
    without_fences = _FENCED_CODE_RE.sub("", body or "")
    cleaned = _INLINE_CODE_RE.sub("", without_fences)
    seen: set[str] = set()
    targets: list[str] = []
    for match in _WIKILINK_RE.finditer(cleaned):
        raw_target = match.group(1).split("|", 1)[0].split("#", 1)[0].strip()
        if raw_target and raw_target not in seen:
            seen.add(raw_target)
            targets.append(raw_target)
    return targets


def _fallback_parse_yaml_lines(yaml_block: str) -> dict[str, Any]:
    """Tolerant fallback parser for malformed external YAML frontmatter."""
    meta: dict[str, Any] = {}
    current_key: str | None = None
    for line in yaml_block.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_key:
            val = stripped[2:].strip().strip('"').strip("'")
            existing = meta.get(current_key)
            if not isinstance(existing, list):
                existing = []
                meta[current_key] = existing
            if val:
                existing.append(val)
            continue
        if ":" in line:
            key, _, val = line.partition(":")
            k = key.strip()
            v = val.strip()
            if not k:
                continue
            current_key = k
            if v.startswith("[") and v.endswith("]"):
                inner = [p.strip().strip('"').strip("'") for p in v[1:-1].split(",")]
                meta[k] = [p for p in inner if p]
            elif v:
                meta[k] = v.strip('"').strip("'")
            else:
                meta[k] = []
    return meta


def _parse_frontmatter_tolerant(raw: str) -> tuple[dict[str, Any], str]:
    """Parse optional YAML frontmatter without failing on messy external Markdown."""
    normalized = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.startswith("---\n"):
        return {}, normalized.strip()

    end_idx = normalized.find("\n---\n", 4)
    if end_idx == -1:
        if normalized.endswith("\n---"):
            yaml_block = normalized[4:-4]
            body = ""
        else:
            return {}, normalized.strip()
    else:
        yaml_block = normalized[4:end_idx]
        body = normalized[end_idx + 5 :]

    meta: dict[str, Any] = {}
    try:
        loaded = yaml.safe_load(yaml_block)
        if isinstance(loaded, dict):
            meta = loaded
    except yaml.YAMLError:
        meta = _fallback_parse_yaml_lines(yaml_block)

    return meta, body.strip()


def _parse_markdown_document(raw_text: str, filename: str = "") -> dict[str, Any]:
    """Parse a single Markdown/text file into an import preview item."""
    meta, body = _parse_frontmatter_tolerant(raw_text)
    tags = _normalize_tags(meta.get("tags") or meta.get("tag"))

    raw_url = meta.get("source_url") or meta.get("url") or meta.get("source") or ""
    source_url = _sanitize_source_url(str(raw_url) if raw_url is not None else "")

    fm_title = str(meta.get("title") or "").strip()
    stem_title = _clean_notion_stem(Path(filename).stem) if filename else ""
    h1_match = _H1_RE.search(_FENCED_CODE_RE.sub("", body))
    h1_title = h1_match.group(1).strip() if h1_match else ""

    title = fm_title or stem_title or h1_title or "未命名文档"
    wikilinks = _extract_wikilinks(body)

    return {
        "temp_id": str(uuid.uuid4())[:12],
        "title": title[:300],
        "content": body,
        "tags": tags,
        "source_url": source_url,
        "wikilinks": wikilinks,
    }


class _NetscapeBookmarksParser(HTMLParser):
    """Stdlib HTMLParser for Chrome/Edge/Firefox Netscape Bookmark HTML exports."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.folder_stack: list[str] = []
        self._pending_folder: str | None = None
        self._in_h3 = False
        self._h3_buf: list[str] = []
        self._in_a = False
        self._a_href = ""
        self._a_tags: list[str] = []
        self._a_add_date = ""
        self._a_buf: list[str] = []
        self._in_dd = False
        self._dd_buf: list[str] = []
        self.bookmarks: list[dict[str, Any]] = []

    def _flush_dd(self) -> None:
        if not self._in_dd:
            return
        self._in_dd = False
        desc = " ".join("".join(self._dd_buf).split()).strip()
        self._dd_buf = []
        if desc and self.bookmarks:
            self.bookmarks[-1]["description"] = desc

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if tag in ("dt", "dl", "hr", "h3", "a", "dd"):
            self._flush_dd()

        if tag == "h3":
            self._in_h3 = True
            self._h3_buf = []
        elif tag == "dl":
            self.folder_stack.append(self._pending_folder or "")
            self._pending_folder = None
        elif tag == "a":
            self._in_a = True
            self._a_href = attr_map.get("href", "").strip()
            self._a_tags = _normalize_tags(attr_map.get("tags", ""))
            self._a_add_date = attr_map.get("add_date", "").strip()
            self._a_buf = []
        elif tag == "dd":
            self._in_dd = True
            self._dd_buf = []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "h3" and self._in_h3:
            self._in_h3 = False
            folder = " ".join("".join(self._h3_buf).split()).strip()
            self._pending_folder = folder or None
            self._h3_buf = []
        elif tag == "dl":
            self._flush_dd()
            if self.folder_stack:
                self.folder_stack.pop()
            self._pending_folder = None
        elif tag == "a" and self._in_a:
            self._in_a = False
            title = " ".join("".join(self._a_buf).split()).strip()
            href = _sanitize_source_url(self._a_href)
            folders = [f for f in self.folder_stack if f]
            attr_tags = list(self._a_tags)
            add_date = self._a_add_date
            self._a_href = ""
            self._a_tags = []
            self._a_add_date = ""
            self._a_buf = []

            if not href or not href.lower().startswith(("http://", "https://")):
                return
            self.bookmarks.append(
                {
                    "title": title or href,
                    "href": href,
                    "folders": folders,
                    "attr_tags": attr_tags,
                    "add_date": add_date,
                    "description": "",
                }
            )

    def handle_data(self, data: str) -> None:
        if self._in_h3:
            self._h3_buf.append(data)
        elif self._in_a:
            self._a_buf.append(data)
        elif self._in_dd:
            self._dd_buf.append(data)

    def close(self) -> None:
        super().close()
        self._flush_dd()


def _format_add_date(raw_ts: str) -> str:
    """Convert Unix timestamp seconds/ms from Netscape bookmarks into ISO date."""
    if not raw_ts or not raw_ts.isdigit():
        return ""
    try:
        val = int(raw_ts)
        if val > 10_000_000_000:
            val //= 1000
        return dt.datetime.fromtimestamp(val, tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (ValueError, OverflowError, OSError):
        return ""


def _parse_bookmarks_html(html_text: str) -> list[dict[str, Any]]:
    """Parse Chrome/Edge/Firefox Netscape Bookmarks HTML into preview items."""
    parser = _NetscapeBookmarksParser()
    parser.feed(html_text or "")
    parser.close()

    items: list[dict[str, Any]] = []
    for bm in parser.bookmarks:
        folders = bm["folders"]
        tags = _normalize_tags([*folders, *bm["attr_tags"]])
        lines = [f"- 链接：[{bm['title']}]({bm['href']})"]
        if folders:
            lines.append(f"- 书签目录：{' / '.join(folders)}")
        formatted_date = _format_add_date(bm["add_date"])
        if formatted_date:
            lines.append(f"- 收藏时间：{formatted_date}")
        if bm["description"]:
            lines.append(f"\n{bm['description']}")
        content = "\n".join(lines).strip()
        items.append(
            {
                "temp_id": str(uuid.uuid4())[:12],
                "title": bm["title"][:300],
                "content": content,
                "tags": tags,
                "source_url": bm["href"],
                "wikilinks": _extract_wikilinks(content),
            }
        )
    return items


def _is_safe_zip_member(info: zipfile.ZipInfo) -> tuple[bool, list[str]]:
    """Validate zip entry against traversal, symlinks, __MACOSX, and hidden dotpaths."""
    if info.is_dir():
        return False, []
    raw_name = info.filename.replace("\\", "/")
    if raw_name.startswith("/"):
        return False, []
    parts = [p for p in raw_name.split("/") if p]
    if not parts:
        return False, []
    if ".." in parts or ":" in parts[0]:
        return False, []
    mode = (info.external_attr >> 16) & 0o170000
    if stat.S_ISLNK(mode):
        return False, []
    if any(p == "__MACOSX" or p.startswith(".") for p in parts):
        return False, []
    return True, parts


def _parse_zip_archive(raw_bytes: bytes, requested_format: str) -> tuple[str, list[dict[str, Any]]]:
    """Parse Obsidian Vault or Notion Markdown export ZIP safely."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile as exc:
        raise AppError("E-4001", "无效的 ZIP 压缩包", status_code=400) from exc

    with zf:
        valid_entries: list[tuple[zipfile.ZipInfo, list[str]]] = []
        declared_total = 0
        for info in zf.infolist():
            ok, parts = _is_safe_zip_member(info)
            if not ok:
                continue
            valid_entries.append((info, parts))
            if len(valid_entries) > MAX_ZIP_FILES:
                raise AppError(
                    "E-4001",
                    f"ZIP 包内文件数量超过上限（最多 {MAX_ZIP_FILES} 个文件）",
                    status_code=413,
                )
            declared_total += max(0, int(info.file_size))
            if declared_total > MAX_ZIP_UNCOMPRESSED_BYTES:
                raise AppError("E-4001", "ZIP 解压后总大小超过 25MB 上限", status_code=413)

        md_entries = [(info, parts) for info, parts in valid_entries if Path(parts[-1]).suffix.lower() in _MARKDOWN_EXTS]
        if not md_entries:
            raise AppError("E-3001", "ZIP 包中未找到可导入的 Markdown (.md/.txt) 文档", status_code=400)

        has_notion_ids = any(_NOTION_ID_RE.search(Path(parts[-1]).stem) for _, parts in md_entries)
        detected_format = (
            requested_format
            if requested_format in ("obsidian_zip", "notion_zip")
            else ("notion_zip" if has_notion_ids else "obsidian_zip")
        )

        items: list[dict[str, Any]] = []
        actual_uncompressed = 0
        for info, parts in md_entries:
            buf = bytearray()
            with zf.open(info, "r") as stream:
                while True:
                    chunk = stream.read(65536)
                    if not chunk:
                        break
                    actual_uncompressed += len(chunk)
                    if actual_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
                        raise AppError("E-4001", "ZIP 实际解压体积超过 25MB 上限", status_code=413)
                    buf.extend(chunk)
            text = _decode_bytes(bytes(buf))
            items.append(_parse_markdown_document(text, filename=parts[-1]))

    return detected_format, items


def _looks_like_bookmarks_html(text: str) -> bool:
    sample = (text or "")[:4096].lower()
    if "netscape-bookmark-file" in sample:
        return True
    return "<dl" in sample and "<a " in sample and "href=" in sample


def _history_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "history.json"


def _load_history_unlocked(ctx: PluginContext) -> list[dict[str, Any]]:
    hp = _history_path(ctx)
    if not hp.is_file():
        return []
    try:
        data = json.loads(hp.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_history_unlocked(ctx: PluginContext, items: list[dict[str, Any]]) -> None:
    atomic_write_text(_history_path(ctx), json.dumps(items, ensure_ascii=False, indent=2))


def _load_active_history(ctx: PluginContext) -> list[dict[str, Any]]:
    with _LOCK:
        raw_items = _load_history_unlocked(ctx)
        active_items, persist_kept = ctx.filter_active_history(raw_items)
        if len(persist_kept) != len(raw_items):
            _save_history_unlocked(ctx, persist_kept)
        return active_items


def _list_all_knowledge_articles(ctx: PluginContext) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    page = 1
    while True:
        batch, total = ctx.knowledge.list_articles(page=page, page_size=500)
        items.extend(batch)
        if len(items) >= total or not batch:
            break
        page += 1
    return items


def _list_all_records(ctx: PluginContext) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    page = 1
    while True:
        batch, total = ctx.records.list_records(page=page, page_size=500)
        items.extend(batch)
        if len(items) >= total or not batch:
            break
        page += 1
    return items


def _safe_export_filename(title: str, fallback_id: str) -> str:
    """Create a filesystem-safe Markdown filename stem."""
    cleaned = _FILENAME_SANITIZE_RE.sub("_", (title or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = f"untitled-{fallback_id[:8]}"
    return cleaned[:120]


def _unique_zip_path(folder: str, stem: str, used_lower: set[str]) -> str:
    """Deduplicate ZIP entry paths case-insensitively."""
    candidate = f"{folder}/{stem}.md"
    if candidate.lower() not in used_lower:
        used_lower.add(candidate.lower())
        return candidate
    idx = 2
    while True:
        candidate = f"{folder}/{stem}-{idx}.md"
        if candidate.lower() not in used_lower:
            used_lower.add(candidate.lower())
            return candidate
        idx += 1


class OnbHistoryBatchReq(BaseModel):
    action: Literal["delete"]
    entry_ids: list[str] = Field(default_factory=list)


def register(ctx: PluginContext) -> None:
    """Register obsidian-notion-bridge API routes."""
    router = ctx.create_router()

    @router.post("/import/preview")
    async def import_preview(
        file: UploadFile | None = File(default=None),
        pasted_text: str = Form(default=""),
        source_format: str = Form(default="auto"),
    ) -> dict[str, Any]:
        fmt = (source_format or "auto").strip()
        if fmt not in VALID_SOURCE_FORMATS:
            raise AppError("E-3001", f"不支持的 source_format: {fmt}", status_code=400)

        clean_pasted = (pasted_text or "").strip()
        raw_bytes = b""
        filename = ""
        has_file = False
        if file is not None:
            raw_bytes = await file.read()
            if len(raw_bytes) > MAX_UPLOAD_BYTES:
                raise AppError("E-4001", "上传文件超过 25MB 上限", status_code=413)
            if raw_bytes:
                has_file = True
                filename = (file.filename or "").strip()

        if not has_file and not clean_pasted:
            raise AppError("E-3001", "请上传文件或粘贴待导入内容", status_code=400)

        detected = fmt
        items: list[dict[str, Any]] = []

        if has_file:
            ext = Path(filename).suffix.lower()
            is_zip = ext == ".zip" or raw_bytes[:4] == b"PK\x03\x04" or fmt in ("obsidian_zip", "notion_zip")
            if is_zip:
                detected, items = _parse_zip_archive(raw_bytes, fmt)
            else:
                text = _decode_bytes(raw_bytes)
                if fmt == "bookmarks_html" or (fmt == "auto" and (ext in _HTML_EXTS or _looks_like_bookmarks_html(text))):
                    detected = "bookmarks_html"
                    items = _parse_bookmarks_html(text)
                elif fmt in ("auto", "obsidian_md") and (ext in _MARKDOWN_EXTS or not ext):
                    detected = "obsidian_md"
                    items = [_parse_markdown_document(text, filename=filename)]
                else:
                    raise AppError(
                        "E-4001",
                        f"不支持的文件类型: {ext or '未知'}（支持 .zip / .md / .txt / .html）",
                        status_code=400,
                    )
        else:
            if fmt in ("obsidian_zip", "notion_zip"):
                raise AppError("E-3001", "ZIP 格式需要通过文件上传提供", status_code=400)
            if fmt == "bookmarks_html" or (fmt == "auto" and _looks_like_bookmarks_html(clean_pasted)):
                detected = "bookmarks_html"
                items = _parse_bookmarks_html(clean_pasted)
            else:
                detected = "obsidian_md"
                items = [_parse_markdown_document(clean_pasted, filename="pasted.md")]

        if not items:
            raise AppError("E-3001", "未能解析出任何可导入条目", status_code=400)

        return {
            "code": 0,
            "message": "ok",
            "data": {
                "source_format_detected": detected,
                "total_parsed": len(items),
                "items": items,
            },
        }

    @router.post("/import/commit", status_code=201)
    def import_commit(body: ImportCommitRequest) -> dict[str, Any]:
        extra_tags = _normalize_tags(body.extra_tags)
        created_records: list[dict[str, Any]] = []

        for item in body.items:
            title = item.title.strip()
            if not title:
                raise AppError("E-3001", "导入条目标题不能为空", status_code=400)
            source_url = _sanitize_source_url(item.source_url, strict=True)
            merged_tags = _normalize_tags([*item.tags, *extra_tags])

            if body.target == "knowledge":
                created = ctx.knowledge.create_article(
                    KnowledgeCreate(
                        type="article",
                        title=title,
                        content=item.content,
                        source_url=source_url,
                        reading_status=body.reading_status,
                        tags=merged_tags,
                    )
                )
                href = f"#/knowledge/{created['id']}"
            else:
                rec_content = item.content
                if source_url and source_url not in rec_content:
                    rec_content = f"来源：{source_url}\n\n{rec_content}".strip()
                created = ctx.records.create_record(
                    RecordCreate(
                        title=title,
                        content=rec_content,
                        type="note",
                        tags=merged_tags,
                        source="manual",
                    )
                )
                href = f"#/notes/{created['id']}"

            created_records.append(
                {
                    "entity_id": created["id"],
                    "target": body.target,
                    "title": title,
                    "href": href,
                    "tags": merged_tags,
                    "source_url": source_url,
                    "content": item.content,
                    "wikilinks": item.wikilinks,
                }
            )

        linked_per_entity: dict[str, int] = {}
        total_linked = 0
        if body.target == "knowledge" and body.link_wikilinks:
            existing_articles = _list_all_knowledge_articles(ctx)
            title_to_id: dict[str, str] = {}
            lower_to_id: dict[str, str] = {}
            for art in existing_articles:
                atitle = str(art.get("title") or "").strip()
                aid = str(art.get("id") or "")
                if atitle and aid:
                    title_to_id[atitle] = aid
                    lower_to_id[atitle.lower()] = aid
            for rec in created_records:
                title_to_id[rec["title"]] = rec["entity_id"]
                lower_to_id[rec["title"].lower()] = rec["entity_id"]

            for rec in created_records:
                art_id = rec["entity_id"]
                candidates = list(dict.fromkeys([*rec["wikilinks"], *_extract_wikilinks(rec["content"])]))
                seen_targets: set[str] = set()
                linked_here = 0
                for wl in candidates:
                    wl_clean = wl.strip()
                    if not wl_clean:
                        continue
                    tgt_id = title_to_id.get(wl_clean) or lower_to_id.get(wl_clean.lower())
                    if not tgt_id and "/" in wl_clean:
                        tail = wl_clean.rsplit("/", 1)[-1].strip()
                        tgt_id = title_to_id.get(tail) or lower_to_id.get(tail.lower())
                    if not tgt_id or tgt_id == art_id or tgt_id in seen_targets:
                        continue
                    seen_targets.add(tgt_id)
                    try:
                        ctx.knowledge.add_manual_link(art_id, target_type="knowledge", target_id=tgt_id)
                        linked_here += 1
                        total_linked += 1
                    except Exception:
                        continue
                linked_per_entity[art_id] = linked_here

        ts = now_iso(ctx.settings.tz)
        history_entries: list[dict[str, Any]] = []
        for rec in created_records:
            history_entries.append(
                {
                    "entry_id": str(uuid.uuid4())[:12],
                    "entity_id": rec["entity_id"],
                    "target": rec["target"],
                    "title": rec["title"],
                    "href": rec["href"],
                    "tags": rec["tags"],
                    "source_url": rec["source_url"],
                    "wikilinks_linked": linked_per_entity.get(rec["entity_id"], 0),
                    "created_at": ts,
                }
            )

        with _LOCK:
            current = _load_history_unlocked(ctx)
            _save_history_unlocked(ctx, [*reversed(history_entries), *current])

        return {
            "code": 0,
            "message": f"成功导入 {len(history_entries)} 条内容",
            "data": {
                "imported_count": len(history_entries),
                "wikilinks_linked": total_linked,
                "items": history_entries,
            },
        }

    @router.get("/export/bundle")
    def export_bundle(scope: str = Query(default="all")) -> Response:
        if scope not in ("all", "knowledge", "records"):
            raise AppError("E-3001", "scope 必须为 all、knowledge 或 records", status_code=400)

        buf = io.BytesIO()
        used_lower: set[str] = set()
        exported_count = 0

        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if scope in ("all", "knowledge"):
                for summary in _list_all_knowledge_articles(ctx):
                    try:
                        art = ctx.knowledge.get_article(summary["id"])
                    except AppError:
                        continue
                    fm = {
                        "title": art.get("title") or "",
                        "tags": art.get("tags") or [],
                        "source_url": art.get("source_url") or "",
                        "created_at": art.get("created_at") or "",
                        "type": art.get("type") or "article",
                        "reading_status": art.get("reading_status") or "unread",
                    }
                    md_text = dump_markdown(fm, art.get("content") or "")
                    stem = _safe_export_filename(art.get("title") or "", art["id"])
                    arcname = _unique_zip_path("knowledge", stem, used_lower)
                    zf.writestr(arcname, md_text.encode("utf-8"))
                    exported_count += 1

            if scope in ("all", "records"):
                for summary in _list_all_records(ctx):
                    try:
                        rec = ctx.records.get_record(summary["id"])
                    except AppError:
                        continue
                    urls = rec.get("urls") or []
                    fm = {
                        "title": rec.get("title") or f"工作记录 ({rec.get('record_date') or ''})",
                        "tags": rec.get("tags") or [],
                        "source_url": urls[0] if urls else "",
                        "created_at": rec.get("created_at") or "",
                        "type": rec.get("type") or "note",
                        "record_date": rec.get("record_date") or "",
                    }
                    md_text = dump_markdown(fm, rec.get("content") or "")
                    stem = _safe_export_filename(fm["title"], rec["id"])
                    arcname = _unique_zip_path("records", stem, used_lower)
                    zf.writestr(arcname, md_text.encode("utf-8"))
                    exported_count += 1

            manifest_note = (
                f"# DailyWorkRecords Obsidian Export\n\n"
                f"- Exported at: {now_iso(ctx.settings.tz)}\n"
                f"- Scope: {scope}\n"
                f"- Total Markdown files: {exported_count}\n"
            )
            zf.writestr("README.md", manifest_note.encode("utf-8"))

        return Response(
            content=buf.getvalue(),
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="worklog-obsidian-export.zip"'},
        )

    @router.get("/history")
    def get_history(
        q: str = Query(default=""),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=20, ge=1, le=200),
    ) -> dict[str, Any]:
        active = _load_active_history(ctx)
        kw = q.strip().lower()
        if kw:
            active = [
                it for it in active
                if kw in str(it.get("title") or "").lower()
                or any(kw in str(t).lower() for t in (it.get("tags") or []))
            ]
        total = len(active)
        start = (page - 1) * page_size
        paged = active[start : start + page_size]
        return {
            "code": 0,
            "message": "ok",
            "data": {
                "items": paged,
                "total": total,
                "page": page,
                "page_size": page_size,
            },
        }

    @router.post("/history/batch")
    def batch_history(payload: OnbHistoryBatchReq) -> dict[str, Any]:
        ids = {str(x).strip() for x in payload.entry_ids if str(x).strip()}
        if not ids:
            raise AppError("E-1001", "请选择至少一条历史记录", status_code=400)
        with _LOCK:
            current = _load_history_unlocked(ctx)
            kept = [it for it in current if str(it.get("entry_id") or "") not in ids]
            removed = len(current) - len(kept)
            _save_history_unlocked(ctx, kept)
        return {"code": 0, "message": "批量移除成功", "data": {"deleted": removed}}

    @router.delete("/history/{entry_id}")
    def delete_history_item(entry_id: str) -> dict[str, Any]:
        with _LOCK:
            current = _load_history_unlocked(ctx)
            kept = [it for it in current if str(it.get("entry_id") or "") != entry_id]
            if len(kept) == len(current):
                raise AppError("E-2001", "历史记录不存在", status_code=404)
            _save_history_unlocked(ctx, kept)
        return {"code": 0, "message": "已移除记录", "data": {"deleted": entry_id}}

    @router.delete("/history")
    def clear_history() -> dict[str, Any]:
        with _LOCK:
            current = _load_history_unlocked(ctx)
            count = len(current)
            _save_history_unlocked(ctx, [])
        return {
            "code": 0,
            "message": "桥接导入历史已清空",
            "data": {"removed": count},
        }

    ctx.include_router(router)
