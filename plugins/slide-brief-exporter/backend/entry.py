"""Slide Brief Exporter plugin: converts reports or Markdown into interactive HTML5 slide decks."""

from __future__ import annotations

import html
import json
import re
import uuid
import threading
from pathlib import Path
from typing import Any, Literal

from fastapi import Response
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.plugins.sdk import parse_json_object
from app.utils.time_utils import now_iso, today_str
from app.utils.file_utils import atomic_write_json

_HISTORY_LOCK = threading.Lock()

VALID_THEMES = ("indigo-modern", "slate-minimal", "dark-tech")
MAX_HISTORY = 30


class SlideItem(BaseModel):
    title: str = ""
    subtitle: str = ""
    bullets: list[str] = Field(default_factory=list)
    callout: str = ""


class BuildDeckRequest(BaseModel):
    source_type: Literal["report", "custom"] = "report"
    report_id: str | None = None
    title: str | None = None
    raw_markdown: str | None = None
    theme: str | None = None
    presenter: str | None = None
    use_ai: bool | None = None


class ExportHtmlRequest(BaseModel):
    deck_title: str = "工作汇报"
    subtitle: str = ""
    presenter: str = "汇报人"
    date: str = ""
    theme: str = "indigo-modern"
    slides: list[SlideItem] = Field(default_factory=list)


def _history_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "decks.json"


def _load_history(ctx: PluginContext) -> list[dict[str, Any]]:
    path = _history_path(ctx)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
            raise ValueError("invalid slide history")
        return data
    except (OSError, ValueError) as exc:
        raise AppError("E-5003", "演示稿历史读取失败，已保留原文件，请核验备份", status_code=503) from exc


def _save_history(ctx: PluginContext, items: list[dict[str, Any]]) -> None:
    path = _history_path(ctx)
    atomic_write_json(path, items[:MAX_HISTORY])


def _safe_slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (slug[:40] or "brief")


def _clean_inline_md(text: str) -> str:
    cleaned = text.strip()
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned)
    cleaned = re.sub(r"__([^_]+)__", r"\1", cleaned)
    return cleaned.strip()


def _strip_frontmatter(md_text: str) -> str:
    text = (md_text or "").replace("\r\n", "\n").strip()
    if text.startswith("---\n"):
        end_idx = text.find("\n---\n", 4)
        if end_idx != -1:
            return text[end_idx + 5 :].strip()
    return text


def _normalize_slides(raw_slides: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_slides):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip() or f"第 {idx + 1} 页"
        subtitle = str(item.get("subtitle") or "").strip()
        callout = str(item.get("callout") or "").strip()
        raw_bullets = item.get("bullets") or []
        bullets: list[str] = []
        if isinstance(raw_bullets, list):
            for b in raw_bullets:
                text = str(b).strip()
                if text:
                    bullets.append(text[:160])
        if not bullets and not callout and not subtitle:
            continue
        normalized.append(
            {
                "title": title[:80],
                "subtitle": subtitle[:120],
                "bullets": bullets[:8],
                "callout": callout[:240],
            }
        )
    return normalized


def _chunk_slide(title: str, subtitle: str, bullets: list[str], callout: str) -> list[dict[str, Any]]:
    if not bullets:
        return [{"title": title, "subtitle": subtitle, "bullets": [], "callout": callout}] if (callout or subtitle) else []
    chunks: list[dict[str, Any]] = []
    step = 5
    for idx in range(0, len(bullets), step):
        part_bullets = bullets[idx : idx + step]
        part_num = idx // step + 1
        part_title = title if part_num == 1 else f"{title}（续 {part_num}）"
        chunks.append(
            {
                "title": part_title,
                "subtitle": subtitle if part_num == 1 else "",
                "bullets": part_bullets,
                "callout": callout if idx + step >= len(bullets) else "",
            }
        )
    return chunks


def _markdown_to_slides(md_text: str, fallback_title: str) -> tuple[str, str, list[dict[str, Any]]]:
    """Deterministically split Markdown headings, lists, and blockquotes into slides."""
    body = _strip_frontmatter(md_text)
    lines = body.splitlines()
    deck_title = fallback_title.strip()
    deck_subtitle = ""

    sections: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def flush_current() -> None:
        if current and (current["bullets"] or current["callouts"] or current["subtitle"]):
            sections.append(current)

    for raw_line in lines:
        line = raw_line.strip()
        if not line or re.match(r"^[-*_]{3,}$", line) or line.startswith("```"):
            continue

        h1 = re.match(r"^#\s+(.+)$", line)
        if h1:
            heading_text = _clean_inline_md(h1.group(1))
            if not deck_title or deck_title == fallback_title.strip():
                deck_title = heading_text
            else:
                flush_current()
                current = {"title": heading_text, "subtitle": "", "bullets": [], "callouts": []}
            continue

        h23 = re.match(r"^#{2,3}\s+(.+)$", line)
        if h23:
            flush_current()
            current = {
                "title": _clean_inline_md(h23.group(1)),
                "subtitle": "",
                "bullets": [],
                "callouts": [],
            }
            continue

        if current is None:
            current = {
                "title": "核心内容概览",
                "subtitle": "",
                "bullets": [],
                "callouts": [],
            }

        bq = re.match(r"^>\s*(.+)$", line)
        if bq:
            quote_text = _clean_inline_md(bq.group(1))
            if quote_text:
                current["callouts"].append(quote_text)
            continue

        bullet = re.match(r"^(?:[-*+]|\d+[.)])\s+(.+)$", line)
        if bullet:
            item_text = _clean_inline_md(bullet.group(1))
            if item_text:
                current["bullets"].append(item_text)
            continue

        plain = _clean_inline_md(line)
        if plain:
            if not current["subtitle"] and not current["bullets"] and len(plain) <= 72:
                current["subtitle"] = plain
            else:
                current["bullets"].append(plain)

    flush_current()

    slides: list[dict[str, Any]] = []
    for sec in sections:
        callout = "；".join(sec["callouts"])[:220]
        slides.extend(_chunk_slide(sec["title"], sec["subtitle"], sec["bullets"], callout))

    if not slides:
        slides = [
            {
                "title": "汇报要点",
                "subtitle": "内容摘要",
                "bullets": ["暂无可拆分的结构化要点，请在右侧编辑器补充幻灯片内容。"],
                "callout": "",
            }
        ]

    final_title = deck_title or "工作汇报"
    if not deck_subtitle and len(slides) > 0:
        deck_subtitle = f"共 {len(slides)} 页核心内容"
    return final_title, deck_subtitle, slides


def _ai_structure_slides(ctx: PluginContext, md_text: str, title_hint: str) -> tuple[str, str, list[dict[str, Any]], bool, str]:
    if not ctx.llm.is_configured():
        t, sub, slides = _markdown_to_slides(md_text, title_hint)
        return t, sub, slides, False, "未配置 LLM_API_KEY，已使用本地规则智能分页"

    prompt = (
        "请将以下工作汇报 Markdown 提炼为适合管理层或团队演示的 4~10 页幻灯片结构。\n"
        "严格仅输出 JSON 对象，格式如下：\n"
        "{\n"
        '  "deck_title": "演示主标题",\n'
        '  "subtitle": "一句话副标题",\n'
        '  "slides": [\n'
        "    {\n"
        '      "title": "单页标题（简练有力）",\n'
        '      "subtitle": "可选副标题",\n'
        '      "bullets": ["要点1（不超过28字）", "要点2"],\n'
        '      "callout": "可选重点结论或风险提示"\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "要求：\n"
        "1. 每页 bullets 控制在 2~5 条，禁止虚构原文没有的数据或事实。\n"
        "2. 如某部分内容较多可自动拆分为多页，保持信息密度均衡。\n"
        f"参考标题：{title_hint or '工作汇报'}\n\n"
        f"正文如下：\n{md_text[:8000]}"
    )

    try:
        sb_max_tok = max(0, int(0 if ctx.config.get("ai_max_tokens", 0) in (None, "") else ctx.config.get("ai_max_tokens", 0)))
    except (TypeError, ValueError):
        sb_max_tok = 0
    res = ctx.llm.chat(
        [
            {"role": "system", "content": "你是严谨的企业汇报架构师，擅长提炼结构化 PPT 幻灯片。仅输出有效 JSON。"},
            {"role": "user", "content": prompt},
        ],
        temperature=0.25,
        timeout=30.0,
        max_tokens=(sb_max_tok if sb_max_tok > 0 else None),
    )
    if res["available"] and res["content"]:
        parsed = parse_json_object(res["content"])
        if parsed and isinstance(parsed.get("slides"), list):
            slides = _normalize_slides(parsed["slides"])
            if slides:
                deck_title = str(parsed.get("deck_title") or title_hint or "工作汇报").strip()
                subtitle = str(parsed.get("subtitle") or "").strip()
                return deck_title, subtitle, slides, True, "已通过 DeepSeek 智能提炼分页结构"

    t, sub, slides = _markdown_to_slides(md_text, title_hint)
    fallback_msg = res["message"] if not res["available"] else "LLM 输出非标准 JSON，已降级为本地分页"
    return t, sub, slides, False, fallback_msg


def _format_report_label(rep: dict[str, Any]) -> str:
    type_labels = {"daily": "日报", "weekly": "周报", "monthly": "月报", "project": "项目报告"}
    tname = type_labels.get(str(rep.get("type") or ""), str(rep.get("type") or "报告"))
    rdate = rep.get("report_date") or ""
    if rep.get("start_date") and rep.get("end_date"):
        return f"[{tname}] {rdate} ({rep['start_date']} ~ {rep['end_date']})"
    return f"[{tname}] {rdate}"


def _theme_css(theme: str) -> str:
    palettes = {
        "indigo-modern": {
            "page_bg": "#eef2ff",
            "slide_bg": "#ffffff",
            "slide_fg": "#0f172a",
            "muted": "#475569",
            "accent": "#4f46e5",
            "accent_soft": "#eef2ff",
            "border": "#e0e7ff",
            "cover_bg": "linear-gradient(135deg, #312e81 0%, #4f46e5 55%, #6366f1 100%)",
            "cover_fg": "#ffffff",
            "callout_bg": "#eef2ff",
            "callout_fg": "#312e81",
        },
        "slate-minimal": {
            "page_bg": "#f1f5f9",
            "slide_bg": "#ffffff",
            "slide_fg": "#0f172a",
            "muted": "#64748b",
            "accent": "#0f172a",
            "accent_soft": "#f8fafc",
            "border": "#cbd5e1",
            "cover_bg": "linear-gradient(135deg, #0f172a 0%, #334155 100%)",
            "cover_fg": "#f8fafc",
            "callout_bg": "#f8fafc",
            "callout_fg": "#1e293b",
        },
        "dark-tech": {
            "page_bg": "#020617",
            "slide_bg": "#0f172a",
            "slide_fg": "#f1f5f9",
            "muted": "#94a3b8",
            "accent": "#38bdf8",
            "accent_soft": "rgba(56, 189, 248, 0.12)",
            "border": "#1e293b",
            "cover_bg": "linear-gradient(135deg, #020617 0%, #0f172a 55%, #1e1b4b 100%)",
            "cover_fg": "#f8fafc",
            "callout_bg": "rgba(56, 189, 248, 0.12)",
            "callout_fg": "#e0f2fe",
        },
    }
    p = palettes.get(theme, palettes["indigo-modern"])
    return f"""
      :root {{
        --page-bg: {p["page_bg"]};
        --slide-bg: {p["slide_bg"]};
        --slide-fg: {p["slide_fg"]};
        --muted: {p["muted"]};
        --accent: {p["accent"]};
        --accent-soft: {p["accent_soft"]};
        --border: {p["border"]};
        --cover-bg: {p["cover_bg"]};
        --cover-fg: {p["cover_fg"]};
        --callout-bg: {p["callout_bg"]};
        --callout-fg: {p["callout_fg"]};
      }}
    """


def _render_html_deck(req: ExportHtmlRequest) -> str:
    theme = req.theme if req.theme in VALID_THEMES else "indigo-modern"
    deck_title = html.escape((req.deck_title or "工作汇报").strip(), quote=True)
    subtitle = html.escape((req.subtitle or "").strip(), quote=True)
    presenter = html.escape((req.presenter or "汇报人").strip(), quote=True)
    deck_date = html.escape((req.date or "").strip(), quote=True)
    slides = req.slides or [SlideItem(title="汇报内容", bullets=["暂无幻灯片内容"])]

    total_slides = len(slides) + 1  # Cover + content slides
    slide_blocks: list[str] = []

    cover_meta_parts = [p for p in [f"汇报人：{presenter}" if presenter else "", f"日期：{deck_date}" if deck_date else ""] if p]
    cover_meta = " · ".join(cover_meta_parts)
    slide_blocks.append(
        f"""
        <section class="slide slide-cover active" data-index="0" data-label="封面：{deck_title}">
          <div class="cover-badge">BRIEFING DECK · {total_slides} SLIDES</div>
          <h1 class="cover-title">{deck_title}</h1>
          {f'<p class="cover-subtitle">{subtitle}</p>' if subtitle else ''}
          <div class="cover-footer">
            <span>{cover_meta}</span>
          </div>
        </section>
        """
    )

    for idx, slide in enumerate(slides, start=1):
        s_title = html.escape((slide.title or f"第 {idx} 页").strip(), quote=True)
        s_sub = html.escape((slide.subtitle or "").strip(), quote=True)
        s_callout = html.escape((slide.callout or "").strip(), quote=True)
        bullets_html = "".join(
            f"<li>{html.escape(str(b).strip(), quote=True)}</li>"
            for b in (slide.bullets or [])
            if str(b).strip()
        )
        slide_blocks.append(
            f"""
            <section class="slide" data-index="{idx}" data-label="{idx}. {s_title}">
              <header class="slide-header">
                <div class="slide-kicker">SECTION {idx:02d}</div>
                <h2 class="slide-title">{s_title}</h2>
                {f'<p class="slide-subtitle">{s_sub}</p>' if s_sub else ''}
              </header>
              <div class="slide-body">
                {f'<ul class="slide-bullets">{bullets_html}</ul>' if bullets_html else '<div class="slide-empty-note">重点说明</div>'}
              </div>
              {f'<aside class="slide-callout"><strong>要点提示：</strong>{s_callout}</aside>' if s_callout else ''}
              <footer class="slide-footer">
                <span>{deck_title}</span>
                <span>{idx + 1} / {total_slides}</span>
              </footer>
            </section>
            """
        )

    options_html = "".join(
        f'<option value="{i}">{i + 1}. {html.escape((s.title or f"第 {i} 页")[:28], quote=True)}</option>'
        for i, s in enumerate([SlideItem(title=req.deck_title or "封面"), *slides])
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{deck_title}</title>
  <style>
    {_theme_css(theme)}
    * {{ box-sizing: border-box; }}
    html, body {{
      margin: 0;
      padding: 0;
      width: 100%;
      height: 100%;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
      background: var(--page-bg);
      color: var(--slide-fg);
    }}
    .progress-wrap {{
      position: fixed;
      top: 0;
      left: 0;
      right: 0;
      height: 4px;
      background: rgba(148, 163, 184, 0.25);
      z-index: 30;
    }}
    .progress-bar {{
      height: 100%;
      width: 0%;
      background: var(--accent);
      transition: width 0.25s ease;
    }}
    .deck-stage {{
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 24px 24px 80px;
    }}
    .slide {{
      display: none;
      width: min(1160px, 96vw);
      aspect-ratio: 16 / 9;
      background: var(--slide-bg);
      border: 1px solid var(--border);
      border-radius: 18px;
      box-shadow: 0 24px 60px rgba(15, 23, 42, 0.16);
      padding: 48px 56px 36px;
      flex-direction: column;
      justify-content: space-between;
      position: relative;
      overflow: hidden;
    }}
    .slide.active {{
      display: flex;
    }}
    .slide-cover {{
      background: var(--cover-bg);
      color: var(--cover-fg);
      border: none;
      justify-content: center;
      gap: 20px;
    }}
    .cover-badge {{
      display: inline-block;
      align-self: flex-start;
      padding: 6px 14px;
      border-radius: 999px;
      font-size: 12px;
      letter-spacing: 0.08em;
      font-weight: 700;
      background: rgba(255, 255, 255, 0.16);
    }}
    .cover-title {{
      margin: 0;
      font-size: clamp(30px, 4.2vw, 52px);
      line-height: 1.2;
      font-weight: 800;
    }}
    .cover-subtitle {{
      margin: 0;
      font-size: clamp(16px, 1.8vw, 22px);
      opacity: 0.88;
      max-width: 82%;
      line-height: 1.5;
    }}
    .cover-footer {{
      margin-top: 24px;
      font-size: 15px;
      opacity: 0.85;
      border-top: 1px solid rgba(255, 255, 255, 0.22);
      padding-top: 16px;
    }}
    .slide-header {{
      border-bottom: 2px solid var(--border);
      padding-bottom: 14px;
    }}
    .slide-kicker {{
      font-size: 12px;
      font-weight: 700;
      letter-spacing: 0.1em;
      color: var(--accent);
      margin-bottom: 6px;
    }}
    .slide-title {{
      margin: 0;
      font-size: clamp(24px, 2.8vw, 34px);
      line-height: 1.25;
      font-weight: 700;
    }}
    .slide-subtitle {{
      margin: 8px 0 0;
      font-size: 16px;
      color: var(--muted);
    }}
    .slide-body {{
      flex: 1;
      display: flex;
      flex-direction: column;
      justify-content: center;
      padding: 16px 0;
    }}
    .slide-bullets {{
      margin: 0;
      padding-left: 26px;
      display: flex;
      flex-direction: column;
      gap: 14px;
    }}
    .slide-bullets li {{
      font-size: clamp(17px, 1.8vw, 22px);
      line-height: 1.5;
    }}
    .slide-bullets li::marker {{
      color: var(--accent);
      font-weight: 700;
    }}
    .slide-empty-note {{
      color: var(--muted);
      font-size: 18px;
    }}
    .slide-callout {{
      background: var(--callout-bg);
      color: var(--callout-fg);
      border-left: 4px solid var(--accent);
      border-radius: 8px;
      padding: 12px 16px;
      font-size: 15px;
      line-height: 1.5;
      margin-bottom: 12px;
    }}
    .slide-footer {{
      display: flex;
      justify-content: space-between;
      font-size: 12px;
      color: var(--muted);
      padding-top: 8px;
    }}
    .controls {{
      position: fixed;
      bottom: 16px;
      left: 50%;
      transform: translateX(-50%);
      display: flex;
      align-items: center;
      gap: 8px;
      background: rgba(15, 23, 42, 0.86);
      color: #f8fafc;
      padding: 8px 14px;
      border-radius: 999px;
      backdrop-filter: blur(8px);
      box-shadow: 0 10px 24px rgba(0, 0, 0, 0.25);
      z-index: 40;
      font-size: 13px;
    }}
    .controls button, .controls select {{
      background: rgba(255, 255, 255, 0.14);
      color: #ffffff;
      border: 1px solid rgba(255, 255, 255, 0.2);
      border-radius: 999px;
      padding: 5px 12px;
      font-size: 13px;
      cursor: pointer;
    }}
    .controls select option {{
      color: #0f172a;
      background: #ffffff;
    }}
    .controls button:hover {{
      background: rgba(255, 255, 255, 0.26);
    }}
    .counter {{
      min-width: 58px;
      text-align: center;
      font-variant-numeric: tabular-nums;
      font-weight: 600;
    }}
    @media print {{
      @page {{
        size: 1280px 720px;
        margin: 0;
      }}
      html, body {{
        background: var(--page-bg) !important;
        -webkit-print-color-adjust: exact;
        print-color-adjust: exact;
      }}
      .progress-wrap, .controls {{
        display: none !important;
      }}
      .deck-stage {{
        display: block;
        padding: 0;
        min-height: auto;
      }}
      .slide {{
        display: flex !important;
        width: 1280px !important;
        height: 720px !important;
        border-radius: 0 !important;
        box-shadow: none !important;
        page-break-after: always;
        break-after: page;
        -webkit-print-color-adjust: exact;
        print-color-adjust: exact;
      }}
      .slide:last-child {{
        page-break-after: auto;
        break-after: auto;
      }}
    }}
  </style>
</head>
<body>
  <div class="progress-wrap"><div class="progress-bar" id="progress-bar"></div></div>
  <main class="deck-stage" id="deck-stage">
    {''.join(slide_blocks)}
  </main>
  <nav class="controls" aria-label="幻灯片控制栏">
    <button type="button" id="btn-prev" title="上一页 (←)">← 上一页</button>
    <span class="counter" id="slide-counter">1 / {total_slides}</span>
    <button type="button" id="btn-next" title="下一页 (→ / Space)">下一页 →</button>
    <select id="slide-jump" title="跳转到指定页">{options_html}</select>
    <button type="button" id="btn-fs" title="全屏切换 (F)">全屏</button>
    <button type="button" id="btn-print" title="打印 / 导出 PDF">打印 / PDF</button>
  </nav>
  <script>
    (function () {{
      const slides = Array.from(document.querySelectorAll('.slide'));
      const counter = document.getElementById('slide-counter');
      const bar = document.getElementById('progress-bar');
      const jump = document.getElementById('slide-jump');
      let current = 0;

      function goTo(index) {{
        if (!slides.length) return;
        current = Math.max(0, Math.min(index, slides.length - 1));
        slides.forEach((el, idx) => el.classList.toggle('active', idx === current));
        counter.textContent = (current + 1) + ' / ' + slides.length;
        bar.style.width = (((current + 1) / slides.length) * 100) + '%';
        jump.value = String(current);
      }}

      document.getElementById('btn-prev').addEventListener('click', () => goTo(current - 1));
      document.getElementById('btn-next').addEventListener('click', () => goTo(current + 1));
      jump.addEventListener('change', (e) => goTo(Number(e.target.value) || 0));
      document.getElementById('btn-print').addEventListener('click', () => window.print());
      document.getElementById('btn-fs').addEventListener('click', () => {{
        if (!document.fullscreenElement) {{
          document.documentElement.requestFullscreen?.().catch(() => {{}});
        }} else {{
          document.exitFullscreen?.().catch(() => {{}});
        }}
      }});

      document.addEventListener('keydown', (e) => {{
        if (['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) return;
        if (e.key === 'ArrowRight' || e.key === 'ArrowDown' || e.key === 'PageDown' || e.key === ' ') {{
          e.preventDefault();
          goTo(current + 1);
        }} else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp' || e.key === 'PageUp') {{
          e.preventDefault();
          goTo(current - 1);
        }} else if (e.key === 'Home') {{
          goTo(0);
        }} else if (e.key === 'End') {{
          goTo(slides.length - 1);
        }} else if (e.key === 'f' || e.key === 'F') {{
          document.getElementById('btn-fs').click();
        }}
      }});

      goTo(0);
    }})();
  </script>
</body>
</html>"""


class SlideHistoryBatchReq(BaseModel):
    action: Literal["delete"]
    deck_ids: list[str] = Field(default_factory=list)


def register(ctx: PluginContext) -> None:
    """Mount slide-brief-exporter endpoints under /api/v1/plugins/slide-brief-exporter."""
    router = ctx.create_router()

    @router.get("/sources")
    def list_sources() -> dict[str, Any]:
        reports, _ = ctx.reports.list_reports(page=1, page_size=30)
        projects = ctx.projects.list_projects()
        proj_map = {p["id"]: p.get("name", "") for p in projects}

        light_reports = [
            {
                "id": r["id"],
                "type": r.get("type"),
                "report_date": r.get("report_date"),
                "start_date": r.get("start_date"),
                "end_date": r.get("end_date"),
                "project_id": r.get("project_id"),
                "project_name": proj_map.get(r.get("project_id") or "", ""),
                "status": r.get("status"),
                "version": r.get("version"),
                "updated_at": r.get("updated_at"),
                "label": _format_report_label(r),
            }
            for r in reports
        ]
        light_projects = [
            {
                "id": p["id"],
                "name": p.get("name", ""),
                "status": p.get("status", ""),
                "color": p.get("color", ""),
                "updated_at": p.get("updated_at", ""),
            }
            for p in projects
        ]
        return {
            "code": 0,
            "message": "ok",
            "data": {
                "reports": light_reports,
                "projects": light_projects,
                "defaults": {
                    "theme": str(ctx.config.get("theme", "indigo-modern")),
                    "presenter_name": str(ctx.config.get("presenter_name", "汇报人")),
                    "use_ai_structuring": bool(ctx.config.get("use_ai_structuring", True)),
                },
            },
        }

    @router.post("/build")
    def build_deck(body: BuildDeckRequest) -> dict[str, Any]:
        source_date = today_str(ctx.settings.tz)
        fallback_title = (body.title or "").strip()

        if body.source_type == "report":
            if not (body.report_id or "").strip():
                raise AppError("E-3001", "请选择一份报告", status_code=400)
            rep = ctx.reports.get_report(body.report_id.strip())
            raw_md = str(rep.get("content") or "")
            source_date = str(rep.get("report_date") or source_date)
            if not fallback_title:
                fallback_title = _format_report_label(rep)
        else:
            raw_md = str(body.raw_markdown or "").strip()
            if not raw_md:
                raise AppError("E-3001", "请输入 Markdown 内容", status_code=400)
            if not fallback_title:
                fallback_title = "工作汇报"

        theme = (body.theme or str(ctx.config.get("theme", "indigo-modern"))).strip()
        if theme not in VALID_THEMES:
            theme = "indigo-modern"

        presenter_raw = body.presenter if body.presenter is not None else str(ctx.config.get("presenter_name", "汇报人"))
        presenter = presenter_raw.strip() or "汇报人"
        use_ai = body.use_ai if body.use_ai is not None else bool(ctx.config.get("use_ai_structuring", True))

        if use_ai:
            deck_title, subtitle, slides, ai_used, ai_message = _ai_structure_slides(ctx, raw_md, fallback_title)
        else:
            deck_title, subtitle, slides = _markdown_to_slides(raw_md, fallback_title)
            ai_used = False
            ai_message = "已按本地规则拆分幻灯片结构"

        if body.title and body.title.strip():
            deck_title = body.title.strip()

        deck_id = str(uuid.uuid4())
        snapshot = {
            "deck_id": deck_id,
            "title": deck_title,
            "subtitle": subtitle,
            "presenter": presenter,
            "date": source_date,
            "theme": theme,
            "slides": slides,
            "ai_used": ai_used,
            "ai_message": ai_message,
            "source_type": body.source_type,
            "report_id": body.report_id,
            "created_at": now_iso(ctx.settings.tz),
        }

        with _HISTORY_LOCK:
            history = _load_history(ctx)
            history.insert(0, snapshot)
            _save_history(ctx, history)

        return {"code": 0, "message": "幻灯片结构已生成", "data": snapshot}

    @router.post("/export-html")
    def export_html(body: ExportHtmlRequest) -> Response:
        html_doc = _render_html_deck(body)
        safe_slug = _safe_slug(body.deck_title)
        return Response(
            content=html_doc,
            media_type="text/html; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="slides-{safe_slug}.html"'},
        )

    @router.get("/history")
    def get_history(q: str = "") -> dict[str, Any]:
        items = _load_history(ctx)
        kw = q.strip().lower()
        if kw:
            items = [
                it for it in items
                if kw in str(it.get("title") or "").lower() or kw in str(it.get("theme") or "").lower()
            ]
        return {"code": 0, "message": "ok", "data": {"items": items, "total": len(items)}}

    @router.post("/history/batch")
    def batch_history(payload: SlideHistoryBatchReq) -> dict[str, Any]:
        ids = {str(x).strip() for x in payload.deck_ids if str(x).strip()}
        if not ids:
            raise AppError("E-1001", "请选择至少一条历史记录", status_code=400)
        with _HISTORY_LOCK:
            items = _load_history(ctx)
            remaining = [it for it in items if str(it.get("deck_id") or "") not in ids]
            removed = len(items) - len(remaining)
            _save_history(ctx, remaining)
        return {"code": 0, "message": "批量删除成功", "data": {"deleted": removed}}

    @router.delete("/history/{deck_id}")
    def delete_history_item(deck_id: str) -> dict[str, Any]:
        with _HISTORY_LOCK:
            items = _load_history(ctx)
            remaining = [it for it in items if str(it.get("deck_id") or "") != deck_id]
            if len(remaining) == len(items):
                raise AppError("E-2001", "未找到对应的演示稿历史记录", status_code=404)
            _save_history(ctx, remaining)
        return {"code": 0, "message": "历史条目已删除", "data": {"deck_id": deck_id, "deleted": True}}

    @router.delete("/history")
    def clear_history() -> dict[str, Any]:
        with _HISTORY_LOCK:
            items = _load_history(ctx)
            count = len(items)
            _save_history(ctx, [])
        return {"code": 0, "message": "演示稿历史已清空", "data": {"removed": count}}

    ctx.include_router(router)
