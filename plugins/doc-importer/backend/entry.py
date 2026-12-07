"""Doc Importer plugin backend: pure-stdlib multi-format parsers, heading splitter, batch import, and history."""

from __future__ import annotations

import csv
import io
import json
import posixpath
import re
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
import zipfile
import zlib
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal

from fastapi import File, Form, UploadFile
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.knowledge import KnowledgeCreate, ReadingStatus
from app.schemas.record import RecordCreate
from app.services.llm_service import parse_json_object
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso

MAX_UPLOAD_BYTES = 20 * 1024 * 1024

_SUPPORTED_FORMATS = {
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
    ".html": "html",
    ".htm": "html",
    ".csv": "csv",
    ".docx": "docx",
    ".epub": "epub",
    ".pdf": "pdf",
}

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = f"{{{_W_NS}}}"


def _decode_text_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _normalize_markdown(raw: str) -> str:
    lines = [ln.rstrip() for ln in raw.replace("\r\n", "\n").replace("\r", "\n").splitlines()]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


class _DocHtmlParser(HTMLParser):
    """Lightweight stdlib HTML -> Markdown converter supporting headings, lists, code, and tables."""

    _IGNORE_TAGS = {"script", "style", "noscript", "svg", "iframe"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._in_title = False
        self._ignore_depth = 0
        self._in_pre = False
        self._in_code = False
        self._link_href: str | None = None
        self._link_text: list[str] = []
        self._list_depth = 0
        self._buf: list[str] = []
        self._in_table = False
        self._table_rows: list[list[str]] = []
        self._current_row: list[str] | None = None
        self._current_cell: list[str] | None = None

    def _emit(self, text: str) -> None:
        if self._current_cell is not None:
            self._current_cell.append(text)
        else:
            self._buf.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if tag in self._IGNORE_TAGS:
            self._ignore_depth += 1
            return
        if self._ignore_depth > 0:
            return

        if tag == "title":
            self._in_title = True
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            level = int(tag[1])
            self._emit(f"\n\n{'#' * level} ")
        elif tag == "p":
            self._emit("\n\n")
        elif tag == "br":
            self._emit(" " if self._current_cell is not None else "\n")
        elif tag == "hr":
            self._emit("\n\n---\n\n")
        elif tag in ("ul", "ol"):
            self._list_depth += 1
            self._emit("\n")
        elif tag == "li":
            indent = "  " * max(0, self._list_depth - 1)
            self._emit(f"\n{indent}- ")
        elif tag == "blockquote":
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
                self._link_href = href
                self._link_text = []
        elif tag == "img":
            src = (attr_map.get("src") or "").strip()
            alt = (attr_map.get("alt") or "image").strip()
            if src and not src.startswith("data:"):
                self._emit(f"\n\n![{alt}]({src})\n\n")
        elif tag == "table":
            self._in_table = True
            self._table_rows = []
        elif tag == "tr" and self._in_table:
            self._current_row = []
        elif tag in ("th", "td") and self._current_row is not None:
            self._current_cell = []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._IGNORE_TAGS:
            self._ignore_depth = max(0, self._ignore_depth - 1)
            return
        if self._ignore_depth > 0:
            return

        if tag == "title":
            self._in_title = False
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6", "p", "div", "section", "article"):
            self._emit("\n\n")
        elif tag in ("ul", "ol"):
            self._list_depth = max(0, self._list_depth - 1)
            self._emit("\n\n")
        elif tag == "blockquote":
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
        elif tag in ("th", "td") and self._current_cell is not None and self._current_row is not None:
            cell_text = " ".join("".join(self._current_cell).split()).replace("|", "\\|")
            self._current_row.append(cell_text)
            self._current_cell = None
        elif tag == "tr" and self._current_row is not None:
            if any(c for c in self._current_row):
                self._table_rows.append(self._current_row)
            self._current_row = None
        elif tag == "table" and self._in_table:
            self._in_table = False
            if self._table_rows:
                md_table = _rows_to_markdown_table(self._table_rows)
                self._buf.append(f"\n\n{md_table}\n\n")
            self._table_rows = []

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
        if collapsed == " " and (not self._buf or self._buf[-1].endswith((" ", "\n"))):
            return
        self._emit(collapsed)

    def markdown(self) -> str:
        return _normalize_markdown("".join(self._buf))


def _rows_to_markdown_table(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    if width == 0:
        return ""
    norm = [r + [""] * (width - len(r)) for r in rows]
    clean_norm = [[c.replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip() for c in r] for r in norm]
    header = "| " + " | ".join(clean_norm[0]) + " |"
    sep = "| " + " | ".join(["---"] * width) + " |"
    body = ["| " + " | ".join(r) + " |" for r in clean_norm[1:]]
    return "\n".join([header, sep, *body])


def parse_html_to_markdown(raw_html: str) -> str:
    parser = _DocHtmlParser()
    parser.feed(raw_html)
    parser.close()
    return parser.markdown()


def parse_csv_to_markdown(raw_bytes: bytes) -> str:
    text = _decode_text_bytes(raw_bytes)
    reader = csv.reader(io.StringIO(text))
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    return _rows_to_markdown_table(rows)


def _docx_heading_level(style_val: str, style_names: dict[str, str]) -> int | None:
    if not style_val:
        return None
    candidates = [style_val, style_names.get(style_val, "")]
    for cand in candidates:
        low = cand.strip().lower()
        if not low:
            continue
        if low == "title":
            return 1
        if low == "subtitle":
            return 2
        m = re.match(r"^(?:heading|标题)\s*([1-6])$", low)
        if m:
            return int(m.group(1))
        if low.isdigit() and 1 <= int(low) <= 6:
            return int(low)
    return None


def _extract_docx_paragraph_text(p_elem: ET.Element) -> str:
    parts: list[str] = []
    for node in p_elem.iter():
        if node.tag == f"{_W}t" and node.text:
            parts.append(node.text)
        elif node.tag == f"{_W}tab":
            parts.append("\t")
        elif node.tag in (f"{_W}br", f"{_W}cr"):
            parts.append("\n")
    return "".join(parts).strip()


def parse_docx_to_markdown(raw_bytes: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            if "word/document.xml" not in zf.namelist():
                raise AppError("E-4001", "DOCX 文件缺少 word/document.xml", status_code=400)
            doc_xml = zf.read("word/document.xml")
            style_names: dict[str, str] = {}
            if "word/styles.xml" in zf.namelist():
                try:
                    styles_root = ET.fromstring(zf.read("word/styles.xml"))
                    for st in styles_root.findall(f".//{_W}style"):
                        sid = st.attrib.get(f"{_W}styleId", "")
                        nm_el = st.find(f"{_W}name")
                        if sid and nm_el is not None:
                            style_names[sid] = nm_el.attrib.get(f"{_W}val", "")
                except ET.ParseError:
                    pass
    except zipfile.BadZipFile as exc:
        raise AppError("E-4001", "无效的 DOCX 文件（ZIP 解压失败）", status_code=400) from exc

    try:
        root = ET.fromstring(doc_xml)
    except ET.ParseError as exc:
        raise AppError("E-4001", "无效的 DOCX XML 结构", status_code=400) from exc

    body = root.find(f"{_W}body")
    container = body if body is not None else root
    blocks: list[str] = []

    for child in container:
        if child.tag == f"{_W}p":
            text = _extract_docx_paragraph_text(child)
            if not text:
                continue
            ppr = child.find(f"{_W}pPr")
            style_val = ""
            is_list = False
            if ppr is not None:
                pstyle = ppr.find(f"{_W}pStyle")
                if pstyle is not None:
                    style_val = pstyle.attrib.get(f"{_W}val", "")
                is_list = ppr.find(f"{_W}numPr") is not None
            lvl = _docx_heading_level(style_val, style_names)
            if lvl is not None:
                blocks.append(f"{'#' * lvl} {text}")
            elif is_list:
                blocks.append(f"- {text}")
            else:
                blocks.append(text)
        elif child.tag == f"{_W}tbl":
            tbl_rows: list[list[str]] = []
            for tr in child.findall(f"{_W}tr"):
                row_cells: list[str] = []
                for tc in tr.findall(f"{_W}tc"):
                    cell_parts = [_extract_docx_paragraph_text(p) for p in tc.findall(f"{_W}p")]
                    row_cells.append(" ".join(p for p in cell_parts if p))
                if any(row_cells):
                    tbl_rows.append(row_cells)
            if tbl_rows:
                blocks.append(_rows_to_markdown_table(tbl_rows))

    return _normalize_markdown("\n\n".join(blocks))


def parse_epub_to_markdown(raw_bytes: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            names = zf.namelist()
            name_set = set(names)
            spine_files: list[str] = []

            opf_path = ""
            if "META-INF/container.xml" in name_set:
                try:
                    c_root = ET.fromstring(zf.read("META-INF/container.xml"))
                    for elem in c_root.iter():
                        if elem.tag.endswith("rootfile") and elem.attrib.get("full-path"):
                            opf_path = elem.attrib["full-path"]
                            break
                except ET.ParseError:
                    opf_path = ""

            if not opf_path:
                opf_path = next((n for n in names if n.lower().endswith(".opf")), "")

            if opf_path and opf_path in name_set:
                try:
                    opf_root = ET.fromstring(zf.read(opf_path))
                    opf_dir = posixpath.dirname(opf_path)
                    manifest_map: dict[str, tuple[str, str]] = {}
                    for item in opf_root.iter():
                        if item.tag.endswith("item"):
                            iid = item.attrib.get("id", "")
                            href = urllib.parse.unquote(item.attrib.get("href", ""))
                            mtype = item.attrib.get("media-type", "")
                            if iid and href:
                                full = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else posixpath.normpath(href)
                                manifest_map[iid] = (full, mtype)
                    for itemref in opf_root.iter():
                        if itemref.tag.endswith("itemref"):
                            idref = itemref.attrib.get("idref", "")
                            if idref in manifest_map:
                                full, mtype = manifest_map[idref]
                                if full in name_set and (
                                    "html" in mtype.lower()
                                    or full.lower().endswith((".xhtml", ".html", ".htm"))
                                ):
                                    spine_files.append(full)
                except ET.ParseError:
                    spine_files = []

            if not spine_files:
                spine_files = sorted(
                    n for n in names if n.lower().endswith((".xhtml", ".html", ".htm"))
                )

            chapters: list[str] = []
            for path in spine_files:
                html_text = _decode_text_bytes(zf.read(path))
                md = parse_html_to_markdown(html_text)
                if md:
                    chapters.append(md)

            return _normalize_markdown("\n\n".join(chapters))
    except zipfile.BadZipFile as exc:
        raise AppError("E-4001", "无效的 EPUB 文件（ZIP 解压失败）", status_code=400) from exc


def _decode_pdf_literal_bytes(raw: bytes) -> str:
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="replace")
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="replace")


def _read_pdf_literal(stream: bytes, start: int) -> tuple[bytes, int]:
    """Read a PDF literal string starting right after '(' and return (decoded_bytes, next_index)."""
    out = bytearray()
    depth = 1
    i = start
    n = len(stream)
    escape_map = {
        ord("n"): b"\n",
        ord("r"): b"\r",
        ord("t"): b"\t",
        ord("b"): b"\b",
        ord("f"): b"\f",
        ord("("): b"(",
        ord(")"): b")",
        ord("\\"): b"\\",
    }
    while i < n and depth > 0:
        ch = stream[i]
        if ch == ord("\\"):
            i += 1
            if i >= n:
                break
            esc = stream[i]
            if esc in escape_map:
                out.extend(escape_map[esc])
                i += 1
            elif esc in (ord("\r"), ord("\n")):
                if esc == ord("\r") and i + 1 < n and stream[i + 1] == ord("\n"):
                    i += 2
                else:
                    i += 1
            elif ord("0") <= esc <= ord("7"):
                oct_digits = bytes([esc])
                i += 1
                for _ in range(2):
                    if i < n and ord("0") <= stream[i] <= ord("7"):
                        oct_digits += bytes([stream[i]])
                        i += 1
                    else:
                        break
                out.append(int(oct_digits, 8) & 0xFF)
            else:
                out.append(esc)
                i += 1
        elif ch == ord("("):
            depth += 1
            out.append(ch)
            i += 1
        elif ch == ord(")"):
            depth -= 1
            if depth > 0:
                out.append(ch)
            i += 1
        else:
            out.append(ch)
            i += 1
    return bytes(out), i


def _read_pdf_hex(stream: bytes, start: int) -> tuple[bytes, int]:
    end = stream.find(b">", start)
    if end == -1:
        return b"", len(stream)
    hex_chars = re.sub(rb"\s+", b"", stream[start:end])
    if len(hex_chars) % 2 == 1:
        hex_chars += b"0"
    try:
        return bytes.fromhex(hex_chars.decode("ascii")), end + 1
    except ValueError:
        return b"", end + 1


def _parse_pdf_tounicode_cmaps(streams: list[bytes]) -> dict[int, str]:
    """Extract PDF ToUnicode CMap mappings (beginbfchar / beginbfrange) using pure stdlib."""
    cmap: dict[int, str] = {}

    def _hex_to_str(hex_bytes: bytes) -> str:
        raw = bytes.fromhex(re.sub(rb"\s+", b"", hex_bytes).decode("ascii"))
        if len(raw) % 2 == 0 and len(raw) >= 2:
            return raw.decode("utf-16-be", errors="replace")
        return raw.decode("latin-1", errors="replace")

    for data in streams:
        if b"begincmap" not in data and b"beginbfchar" not in data and b"beginbfrange" not in data:
            continue
        for block in re.findall(rb"beginbfchar(.*?)endbfchar", data, flags=re.DOTALL):
            for src_h, dst_h in re.findall(rb"<([0-9A-Fa-f\s]+)>\s*<([0-9A-Fa-f\s]+)>", block):
                try:
                    code = int(re.sub(rb"\s+", b"", src_h), 16)
                    cmap[code] = _hex_to_str(dst_h)
                except ValueError:
                    continue
        for block in re.findall(rb"beginbfrange(.*?)endbfrange", data, flags=re.DOTALL):
            for s_h, e_h, dst_h in re.findall(
                rb"<([0-9A-Fa-f\s]+)>\s*<([0-9A-Fa-f\s]+)>\s*<([0-9A-Fa-f\s]+)>", block
            ):
                try:
                    start_c = int(re.sub(rb"\s+", b"", s_h), 16)
                    end_c = int(re.sub(rb"\s+", b"", e_h), 16)
                    base_val = int(re.sub(rb"\s+", b"", dst_h), 16)
                    for offset, code in enumerate(range(start_c, min(end_c + 1, start_c + 2048))):
                        cmap[code] = chr(base_val + offset)
                except ValueError:
                    continue
    return cmap


def _decode_pdf_bytes_with_cmap(raw: bytes, cmap: dict[int, str] | None = None) -> str:
    if cmap and len(raw) >= 2 and len(raw) % 2 == 0:
        mapped: list[str] = []
        hits = 0
        for i in range(0, len(raw), 2):
            code = int.from_bytes(raw[i : i + 2], "big")
            if code in cmap:
                mapped.append(cmap[code])
                hits += 1
            elif 32 <= code <= 126:
                mapped.append(chr(code))
        if hits > 0:
            return "".join(mapped)
    if cmap and len(raw) >= 1:
        hits_1b = sum(1 for b in raw if b in cmap)
        if hits_1b > 0 and hits_1b >= max(1, len(raw) // 2):
            return "".join(cmap.get(b, chr(b) if 32 <= b <= 126 else "") for b in raw)
    return _decode_pdf_literal_bytes(raw)


def _extract_pdf_text_from_content(content: bytes, cmap: dict[int, str] | None = None) -> str:
    """Extract text tokens from BT..ET blocks (or Tj/TJ operators) in a PDF content stream."""
    bt_blocks = re.findall(rb"\bBT\b(.*?)\bET\b", content, flags=re.DOTALL)
    targets = bt_blocks if bt_blocks else ([content] if (b"Tj" in content or b"TJ" in content) else [])
    lines: list[str] = []

    for block in targets:
        cur_line: list[str] = []
        tokens: list[tuple[str, Any]] = []
        i = 0
        n = len(block)
        while i < n:
            ch = block[i]
            if ch in b" \t\r\n\x00\x0c":
                i += 1
            elif ch == ord("%"):
                nl = block.find(b"\n", i)
                i = n if nl == -1 else nl + 1
            elif ch == ord("("):
                lit_bytes, i = _read_pdf_literal(block, i + 1)
                tokens.append(("str", _decode_pdf_bytes_with_cmap(lit_bytes, cmap)))
            elif ch == ord("<"):
                if i + 1 < n and block[i + 1] == ord("<"):
                    i += 2
                    continue
                hex_bytes, i = _read_pdf_hex(block, i + 1)
                tokens.append(("str", _decode_pdf_bytes_with_cmap(hex_bytes, cmap)))
            elif ch == ord("["):
                # Parse TJ array
                i += 1
                arr_parts: list[str] = []
                while i < n and block[i] != ord("]"):
                    c2 = block[i]
                    if c2 == ord("("):
                        lit_b, i = _read_pdf_literal(block, i + 1)
                        arr_parts.append(_decode_pdf_bytes_with_cmap(lit_b, cmap))
                    elif c2 == ord("<"):
                        hex_b, i = _read_pdf_hex(block, i + 1)
                        arr_parts.append(_decode_pdf_bytes_with_cmap(hex_b, cmap))
                    elif c2 in b"-0123456789.":
                        j = i
                        while j < n and block[j] in b"-0123456789.":
                            j += 1
                        try:
                            kern = float(block[i:j])
                            if kern < -180:
                                arr_parts.append(" ")
                        except ValueError:
                            pass
                        i = j
                    else:
                        i += 1
                if i < n and block[i] == ord("]"):
                    i += 1
                tokens.append(("arr", "".join(arr_parts)))
            else:
                j = i
                while j < n and block[j] not in b" \t\r\n\x00\x0c()<>[]/%":
                    j += 1
                op = block[i:j].decode("latin-1", errors="ignore")
                i = j if j > i else i + 1
                if op in ("Tj", "'", '"'):
                    for kind, val in reversed(tokens):
                        if kind == "str":
                            if op in ("'", '"') and cur_line:
                                lines.append("".join(cur_line))
                                cur_line = []
                            cur_line.append(val)
                            break
                    tokens.clear()
                elif op == "TJ":
                    for kind, val in reversed(tokens):
                        if kind in ("arr", "str"):
                            cur_line.append(val)
                            break
                    tokens.clear()
                elif op in ("Td", "TD", "T*", "Tm"):
                    if cur_line:
                        lines.append("".join(cur_line))
                        cur_line = []
                    tokens.clear()
        if cur_line:
            lines.append("".join(cur_line))

    return _normalize_markdown("\n".join(ln.strip() for ln in lines if ln.strip()))


def parse_pdf_to_markdown(raw_bytes: bytes) -> tuple[str, str]:
    """Pure-stdlib PDF text extractor supporting plain, FlateDecode, and ToUnicode CMap streams."""
    if not raw_bytes.lstrip().startswith(b"%PDF-"):
        raise AppError("E-4001", "无效的 PDF 文件头", status_code=400)

    decoded_streams: list[bytes] = []
    stream_pattern = re.compile(rb"(<<.*?>>)?\s*stream\r?\n(.*?)\r?\n?endstream", re.DOTALL)
    for match in stream_pattern.finditer(raw_bytes):
        header_dict = match.group(1) or b""
        stream_data = match.group(2)
        if b"/Subtype /Image" in header_dict or b"/Subtype/Image" in header_dict:
            continue

        candidate: bytes | None = None
        if b"/FlateDecode" in header_dict or b"/Fl" in header_dict:
            for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
                try:
                    candidate = zlib.decompress(stream_data, wbits)
                    break
                except zlib.error:
                    continue
        else:
            candidate = stream_data

        if candidate:
            decoded_streams.append(candidate)

    cmap = _parse_pdf_tounicode_cmaps(decoded_streams)
    extracted_parts: list[str] = []
    for candidate in decoded_streams:
        txt = _extract_pdf_text_from_content(candidate, cmap=cmap)
        if txt:
            extracted_parts.append(txt)

    if not extracted_parts:
        direct_txt = _extract_pdf_text_from_content(raw_bytes, cmap=cmap)
        if direct_txt:
            extracted_parts.append(direct_txt)

    full_text = _normalize_markdown("\n\n".join(extracted_parts))
    warning = ""
    if len(full_text.strip()) < 20:
        warning = (
            "未能从该 PDF 中提取到足够的有效文本（可能是扫描件、图片型 PDF 或使用了自定义字体编码），"
            "建议改用「OCR 截图」插件或复制正文后以粘贴模式导入。"
        )
    return full_text, warning


def _split_markdown_sections(
    markdown_text: str,
    split_mode: str,
    heading_level: int,
    source_name: str,
    max_sections: int,
) -> tuple[list[dict[str, Any]], str]:
    clean_md = _normalize_markdown(markdown_text)
    fallback_title = Path(source_name).stem.strip() if source_name else ""
    if not fallback_title:
        fallback_title = "导入文档"

    if not clean_md:
        return [], ""

    if split_mode == "whole":
        return (
            [
                {
                    "index": 0,
                    "title": fallback_title[:120],
                    "content": clean_md,
                    "char_count": len(clean_md),
                }
            ],
            "",
        )

    sections_raw: list[tuple[str, list[str]]] = []
    cur_title = ""
    cur_lines: list[str] = []
    fence_char = ""
    fence_len = 0

    for line in clean_md.splitlines():
        stripped = line.lstrip()
        fence_m = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence_m:
            marker = fence_m.group(1)
            if not fence_char:
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len and stripped[len(marker) :].strip() == "":
                fence_char = ""
                fence_len = 0
            cur_lines.append(line)
            continue

        if not fence_char:
            h_m = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
            if h_m and len(h_m.group(1)) <= heading_level:
                body_str = "\n".join(cur_lines).strip()
                if cur_title or body_str:
                    sections_raw.append((cur_title or f"{fallback_title} - 前言", cur_lines))
                cur_title = h_m.group(2).strip()[:120]
                cur_lines = []
                continue

        cur_lines.append(line)

    tail_str = "\n".join(cur_lines).strip()
    if cur_title or tail_str:
        sections_raw.append((cur_title or fallback_title, cur_lines))

    # Filter out empty sections with no content and no title
    built: list[dict[str, Any]] = []
    for title, lines in sections_raw:
        content = _normalize_markdown("\n".join(lines))
        if not content:
            content = title
        built.append(
            {
                "index": len(built),
                "title": (title or fallback_title)[:120],
                "content": content,
                "char_count": len(content),
            }
        )

    if not built:
        built.append(
            {
                "index": 0,
                "title": fallback_title[:120],
                "content": clean_md,
                "char_count": len(clean_md),
            }
        )

    trunc_warning = ""
    if max_sections > 0 and len(built) > max_sections:
        total_found = len(built)
        built = built[:max_sections]
        trunc_warning = f"文档共拆解出 {total_found} 个章节，已按插件上限截断为前 {max_sections} 个章节。"

    return built, trunc_warning


class ImportSectionItem(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(default="")


class DocImportRequest(BaseModel):
    target: Literal["knowledge", "record"] = "knowledge"
    source_name: str = Field(default="导入文档", max_length=200)
    project_id: str | None = None
    reading_status: ReadingStatus = "unread"
    tags: list[str] = Field(default_factory=list)
    use_ai: bool = False
    sections: list[ImportSectionItem] = Field(..., min_length=1)


def _batches_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "batches.json"


def _load_batches(ctx: PluginContext) -> list[dict[str, Any]]:
    bp = _batches_path(ctx)
    if not bp.is_file():
        return []
    try:
        data = json.loads(bp.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_batches(ctx: PluginContext, items: list[dict[str, Any]]) -> None:
    atomic_write_text(_batches_path(ctx), json.dumps(items[:100], ensure_ascii=False, indent=2))


def register(ctx: PluginContext) -> None:
    """Register doc-importer routes on the plugin router."""
    router = ctx.create_router()

    @router.post("/parse")
    async def parse_document(
        file: UploadFile | None = File(default=None),
        raw_text: str = Form(default=""),
        filename: str = Form(default=""),
        split_mode: str = Form(default="heading"),
        heading_level: int = Form(default=2),
    ) -> dict[str, Any]:
        if split_mode not in ("heading", "whole"):
            raise AppError("E-3001", "split_mode 必须为 heading 或 whole", status_code=400)
        level = max(1, min(6, int(heading_level or 2)))

        clean_raw = (raw_text or "").strip()
        has_file = file is not None and bool(file.filename or file.content_type)
        raw_bytes = b""
        if file is not None:
            raw_bytes = await file.read()
            if len(raw_bytes) > MAX_UPLOAD_BYTES:
                raise AppError("E-4001", "上传文档体积超过 20MB 上限", status_code=413)
            if not raw_bytes:
                has_file = False

        if not has_file and not clean_raw:
            raise AppError("E-3001", "请上传文档文件或粘贴文本内容", status_code=400)

        source_name = (file.filename if has_file and file and file.filename else filename).strip() or "pasted-document.md"
        ext = Path(source_name).suffix.lower()
        fmt = _SUPPORTED_FORMATS.get(ext, "markdown" if not has_file else "")
        if has_file and not fmt:
            raise AppError(
                "E-4001",
                f"不支持的文档格式: {ext or '未知'}（支持 .md/.txt/.html/.csv/.docx/.epub/.pdf）",
                status_code=400,
            )

        warning = ""
        markdown_text = ""

        if has_file:
            if fmt in ("markdown", "text"):
                markdown_text = _normalize_markdown(_decode_text_bytes(raw_bytes))
            elif fmt == "html":
                markdown_text = parse_html_to_markdown(_decode_text_bytes(raw_bytes))
            elif fmt == "csv":
                markdown_text = parse_csv_to_markdown(raw_bytes)
            elif fmt == "docx":
                markdown_text = parse_docx_to_markdown(raw_bytes)
            elif fmt == "epub":
                markdown_text = parse_epub_to_markdown(raw_bytes)
            elif fmt == "pdf":
                markdown_text, warning = parse_pdf_to_markdown(raw_bytes)
        else:
            if fmt == "html":
                markdown_text = parse_html_to_markdown(clean_raw)
            elif fmt == "csv":
                markdown_text = parse_csv_to_markdown(clean_raw.encode("utf-8"))
            else:
                markdown_text = _normalize_markdown(clean_raw)

        raw_max_sec = ctx.config.get("max_sections", 0)
        try:
            max_sections = max(0, int(0 if raw_max_sec in (None, "") else raw_max_sec))
        except (TypeError, ValueError):
            max_sections = 0
        sections, trunc_warn = _split_markdown_sections(
            markdown_text,
            split_mode=split_mode,
            heading_level=level,
            source_name=source_name,
            max_sections=max_sections,
        )
        if trunc_warn:
            warning = f"{warning} {trunc_warn}".strip() if warning else trunc_warn

        return {
            "code": 0,
            "message": "ok",
            "data": {
                "source_name": source_name,
                "format": fmt,
                "warning": warning,
                "sections": sections,
                "total_sections": len(sections),
                "default_target": str(ctx.config.get("default_target", "knowledge")),
                "ai_summarize": bool(ctx.config.get("ai_summarize", False)),
            },
        }

    @router.post("/import", status_code=201)
    def import_sections(body: DocImportRequest) -> dict[str, Any]:
        raw_max_sec = ctx.config.get("max_sections", 0)
        try:
            max_sections = max(0, int(0 if raw_max_sec in (None, "") else raw_max_sec))
        except (TypeError, ValueError):
            max_sections = 0
        if max_sections > 0 and len(body.sections) > max_sections:
            raise AppError("E-3001", f"单次最多导入 {max_sections} 个章节", status_code=400)

        raw_ai_tokens = ctx.config.get("ai_max_tokens", 0)
        try:
            ai_max_tokens = max(0, int(0 if raw_ai_tokens in (None, "") else raw_ai_tokens))
        except (TypeError, ValueError):
            ai_max_tokens = 0

        base_tags = [str(t).strip().lstrip("#") for t in body.tags if str(t).strip()]
        llm = ctx.llm if body.use_ai else None
        llm_ready = bool(llm and llm.is_configured())

        imported_items: list[dict[str, Any]] = []
        ai_used_count = 0

        for sec in body.sections:
            sec_title = sec.title.strip()
            sec_content = sec.content.strip()
            sec_tags = list(base_tags)

            if llm_ready and llm is not None and sec_content:
                res = llm.chat(
                    [
                        {
                            "role": "system",
                            "content": (
                                "你是技术文档归档助手。请根据给定章节内容生成严格 JSON 对象：\n"
                                '{"summary": "1-2句忠实原文的简明摘要", "tags": ["标签1", "标签2"]}\n'
                                "tags 最多 3 个短词，严禁编造原文不存在的信息。"
                            ),
                        },
                        {
                            "role": "user",
                            "content": f"章节标题：{sec_title}\n\n章节正文：\n{sec_content[:3500]}",
                        },
                    ],
                    temperature=0.2,
                    max_tokens=(ai_max_tokens if ai_max_tokens > 0 else None),
                    timeout=20.0,
                )
                if res["available"] and res["content"]:
                    parsed = parse_json_object(res["content"])
                    if parsed:
                        ai_used_count += 1
                        ai_sum = parsed.get("summary")
                        if isinstance(ai_sum, str) and ai_sum.strip():
                            sec_content = f"> 核心摘要：{ai_sum.strip()}\n\n{sec_content}"
                        raw_tags = parsed.get("tags")
                        if isinstance(raw_tags, list):
                            for rt in raw_tags[:3]:
                                clean_rt = str(rt).strip().lstrip("#")
                                if clean_rt and clean_rt not in sec_tags:
                                    sec_tags.append(clean_rt)

            if body.target == "knowledge":
                created = ctx.knowledge.create_article(
                    KnowledgeCreate(
                        type="article",
                        title=sec_title,
                        content=sec_content,
                        source_url="",
                        project_id=body.project_id or None,
                        reading_status=body.reading_status,
                        tags=sec_tags,
                    )
                )
                href = f"#/knowledge/{created['id']}"
            else:
                created = ctx.records.create_record(
                    RecordCreate(
                        title=sec_title,
                        content=sec_content,
                        type="note",
                        project_id=body.project_id or None,
                        tags=sec_tags,
                        source="manual",
                    )
                )
                href = f"#/notes/{created['id']}"

            imported_items.append(
                {
                    "id": created["id"],
                    "title": sec_title,
                    "href": href,
                }
            )

        batch_id = str(uuid.uuid4())
        batch_entry = {
            "batch_id": batch_id,
            "source_name": body.source_name.strip() or "导入文档",
            "target": body.target,
            "count": len(imported_items),
            "ai_used": ai_used_count,
            "created_at": now_iso(ctx.settings.tz),
            "items": imported_items,
        }
        batches = _load_batches(ctx)
        batches.insert(0, batch_entry)
        _save_batches(ctx, batches)

        return {
            "code": 0,
            "message": f"已成功导入 {len(imported_items)} 个章节",
            "data": batch_entry,
        }

    @router.get("/batches")
    def list_batches() -> dict[str, Any]:
        raw_batches = _load_batches(ctx)
        active_batches: list[dict[str, Any]] = []
        persist_batches: list[dict[str, Any]] = []
        dirty = False

        for b in raw_batches:
            b_items = b.get("items") or []
            b_target = str(b.get("target") or "knowledge")
            active_sub, kept_sub = ctx.filter_active_history(
                b_items, id_key="id", default_target=b_target
            )
            if len(kept_sub) != len(b_items):
                dirty = True
            if kept_sub:
                persist_batches.append({**b, "items": kept_sub, "count": len(kept_sub)})
            if active_sub:
                active_batches.append({**b, "items": active_sub, "count": len(active_sub)})

        if dirty:
            _save_batches(ctx, persist_batches)
        return {"code": 0, "message": "ok", "data": {"items": active_batches, "total": len(active_batches)}}

    @router.delete("/batches")
    def clear_batches() -> dict[str, Any]:
        items = _load_batches(ctx)
        count = len(items)
        _save_batches(ctx, [])
        return {"code": 0, "message": "导入批次历史已清空", "data": {"removed": count}}

    ctx.include_router(router)
