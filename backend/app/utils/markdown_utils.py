"""Markdown YAML frontmatter parsing, serialization, and metadata extraction."""

from __future__ import annotations

import re
from typing import Any

import yaml

from app.exceptions import AppError

_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_TAG_RE = re.compile(r"(?:^|(?<=\s))#([\w\u4e00-\u9fff\-/]+)")
_WIKILINK_RE = re.compile(r"\[\[([^\[\]]+)\]\]")
_URL_RE = re.compile(r"https?://[^\s<>\)\]\"]+")


def parse_markdown(raw: str) -> tuple[dict[str, Any], str]:
    """Parse YAML frontmatter and markdown body."""
    normalized = raw.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        return {}, normalized.strip("\n")

    end_idx = normalized.find("\n---\n", 4)
    if end_idx == -1:
        if normalized.endswith("\n---"):
            yaml_block = normalized[4:-4]
            body = ""
        else:
            return {}, normalized.strip("\n")
    else:
        yaml_block = normalized[4:end_idx]
        body = normalized[end_idx + 5 :]

    try:
        meta = yaml.safe_load(yaml_block) or {}
    except yaml.YAMLError as exc:
        raise AppError("E-5001", "Markdown Frontmatter 解析失败", status_code=500, detail=str(exc)) from exc

    if not isinstance(meta, dict):
        raise AppError("E-5001", "Markdown Frontmatter 必须为字典结构", status_code=500)

    return meta, body.lstrip("\n").rstrip("\n")


def dump_markdown(frontmatter: dict[str, Any], body: str) -> str:
    """Serialize frontmatter dict and markdown body into canonical UTF-8 text."""
    yaml_text = yaml.safe_dump(
        frontmatter,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    ).strip()
    clean_body = (body or "").strip("\n")
    if clean_body:
        return f"---\n{yaml_text}\n---\n\n{clean_body}\n"
    return f"---\n{yaml_text}\n---\n"


def _strip_code(text: str) -> str:
    lines = []
    fence = None
    for line in text.splitlines(keepends=True):
        match = _FENCE.match(line)
        if fence:
            if (match and match[1][0] == fence[0] and len(match[1]) >= len(fence)
                    and not match[2].strip()):
                fence = None
        elif match and (match[1][0] == "~" or "`" not in match[2]):
            fence = match[1]
            lines.append("\n")
        else:
            lines.append(line)
    return _INLINE_CODE_RE.sub("", "".join(lines))


def extract_inline_tags(body: str) -> list[str]:
    """Extract unique #tags outside code blocks, preserving order."""
    cleaned = _strip_code(body or "")
    seen: set[str] = set()
    result: list[str] = []
    for match in _TAG_RE.finditer(cleaned):
        tag = match.group(1).strip()
        if tag and not tag.isdigit() and tag not in seen:
            seen.add(tag)
            result.append(tag)
    return result


def extract_wikilinks(body: str) -> list[str]:
    """Extract unique [[target]] or [[target|label]] targets outside code blocks."""
    cleaned = _strip_code(body or "")
    seen: set[str] = set()
    result: list[str] = []
    for match in _WIKILINK_RE.finditer(cleaned):
        raw_target = match.group(1).split("|", 1)[0].strip()
        if raw_target and raw_target not in seen:
            seen.add(raw_target)
            result.append(raw_target)
    return result


def extract_urls(body: str) -> list[str]:
    """Extract unique HTTP(S) URLs outside code blocks."""
    cleaned = _strip_code(body or "")
    seen: set[str] = set()
    result: list[str] = []
    for match in _URL_RE.finditer(cleaned):
        url = match.group(0).rstrip(".,;。，；")
        if url not in seen:
            seen.add(url)
            result.append(url)
    return result


def build_problem_body(phenomenon: str, root_cause: str, solution: str) -> str:
    """Build standard three-section markdown body for Problem entities."""
    return (
        f"## 问题现象\n\n{(phenomenon or '').strip()}\n\n"
        f"## 原因分析\n\n{(root_cause or '').strip()}\n\n"
        f"## 解决方案\n\n{(solution or '').strip()}"
    ).strip()


def extract_problem_sections(body: str) -> dict[str, str]:
    """Parse ## 问题现象 / ## 原因分析 / ## 解决方案 sections from problem markdown body."""
    sections = {"phenomenon": "", "root_cause": "", "solution": ""}
    current_key: str | None = None
    buf: list[str] = []

    heading_map = {
        "## 问题现象": "phenomenon",
        "## 原因分析": "root_cause",
        "## 解决方案": "solution",
    }

    for line in (body or "").splitlines():
        stripped = line.strip()
        if stripped in heading_map:
            if current_key is not None:
                sections[current_key] = "\n".join(buf).strip()
            current_key = heading_map[stripped]
            buf = []
        elif current_key is not None:
            buf.append(line)

    if current_key is not None:
        sections[current_key] = "\n".join(buf).strip()
    return sections
