"""Diagram Studio plugin backend: deterministic Mermaid-subset SVG compiler, PNG rasterizer & Whiteboard persistence."""

from __future__ import annotations

import html
import io
import json
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Literal

import pymupdf
from fastapi import Query
from fastapi.responses import FileResponse
from PIL import Image
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.common import ok_response
from app.schemas.knowledge import KnowledgeCreate
from app.schemas.record import RecordCreate
from app.utils.file_utils import atomic_write_bytes, atomic_write_text, safe_join
from app.utils.time_utils import now_iso

_LOCK = threading.RLock()

THEMES: dict[str, dict[str, str]] = {
    "slate": {
        "bg": "#ffffff",
        "node_fill": "#f8fafc",
        "node_stroke": "#334155",
        "accent_fill": "#eff6ff",
        "accent_stroke": "#2563eb",
        "text": "#0f172a",
        "muted": "#475569",
        "edge": "#475569",
    },
    "blueprint": {
        "bg": "#0f172a",
        "node_fill": "#1e293b",
        "node_stroke": "#38bdf8",
        "accent_fill": "#0c4a6e",
        "accent_stroke": "#7dd3fc",
        "text": "#f8fafc",
        "muted": "#94a3b8",
        "edge": "#7dd3fc",
    },
    "warm": {
        "bg": "#fffdf7",
        "node_fill": "#fef3c7",
        "node_stroke": "#d97706",
        "accent_fill": "#ffedd5",
        "accent_stroke": "#ea580c",
        "text": "#451a03",
        "muted": "#92400e",
        "edge": "#b45309",
    },
}

TEMPLATES: list[dict[str, str]] = [
    {
        "id": "sys_flow",
        "type": "flowchart",
        "title": "系统请求处理流程图",
        "code": (
            "flowchart LR\n"
            "  U[客户端请求] --> G{JWT鉴权}\n"
            "  G -->|通过| S[业务服务层]\n"
            "  G -->|失败| E(401 未授权)\n"
            "  S --> DB[(SQLite + FTS5)]\n"
            "  S --> MD[(Markdown 库)]"
        ),
    },
    {
        "id": "auth_seq",
        "type": "sequence",
        "title": "登录与插件调用时序图",
        "code": (
            "sequenceDiagram\n"
            "  participant 用户\n"
            "  participant 前端ESM\n"
            "  participant 后端网关\n"
            "  participant 插件引擎\n"
            "  用户->>前端ESM: 触发插件操作\n"
            "  前端ESM->>后端网关: 携带Bearer Token请求\n"
            "  后端网关->>插件引擎: 校验启用状态与权限\n"
            "  插件引擎-->>用户: 返回结构化结果"
        ),
    },
    {
        "id": "domain_er",
        "type": "er",
        "title": "核心实体 ER 关系图",
        "code": (
            "erDiagram\n"
            "  PROJECT {\n"
            "    string id\n"
            "    string name\n"
            "    string status\n"
            "  }\n"
            "  RECORD {\n"
            "    string id\n"
            "    string project_id\n"
            "    string title\n"
            "  }\n"
            "  TASK {\n"
            "    string id\n"
            "    string project_id\n"
            "    string priority\n"
            "  }\n"
            "  PROJECT ||--o{ RECORD : owns\n"
            "  PROJECT ||--o{ TASK : tracks"
        ),
    },
    {
        "id": "kb_mindmap",
        "type": "mindmap",
        "title": "知识体系思维导图",
        "code": (
            "mindmap\n"
            "  root((DailyWorkRecords))\n"
            "    多模态输入\n"
            "      录音转写\n"
            "      截图OCR\n"
            "      网页剪藏\n"
            "    数据与图表\n"
            "      表格透视\n"
            "      架构白板\n"
            "    长期沉淀\n"
            "      知识图谱\n"
            "      间隔闪卡"
        ),
    },
]

_SAFE_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$|^(?:rgb|rgba)\(\s*\d+\s*,\s*\d+\s*,\s*\d+(?:\s*,\s*[\d.]+\s*)?\)$")


class RenderRequest(BaseModel):
    title: str = Field(default="架构图表", max_length=200)
    code: str = Field(..., min_length=1)
    theme: Literal["slate", "blueprint", "warm"] = "slate"


class AiGenerateRequest(BaseModel):
    prompt: str = Field(..., min_length=2, max_length=4000)
    diagram_type: Literal["flowchart", "sequence", "er", "mindmap"] = "flowchart"
    theme: Literal["slate", "blueprint", "warm"] = "slate"


class SaveWhiteboardRequest(BaseModel):
    title: str = Field(default="自由白板草图", max_length=200)
    whiteboard: dict[str, Any]


class SaveToVaultRequest(BaseModel):
    job_id: str
    target: Literal["knowledge", "record"] = "knowledge"
    title: str = Field(..., min_length=1, max_length=200)
    attach_format: Literal["png", "svg"] = "png"
    notes: str = ""
    tags: list[str] = Field(default_factory=list)


def _cfg_int(ctx: PluginContext, key: str, default: int, min_val: int = 5, max_val: int = 100) -> int:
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
    p = _history_path(ctx)
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:
        return []


def _save_history(ctx: PluginContext, items: list[dict[str, Any]]) -> None:
    atomic_write_text(_history_path(ctx), json.dumps(items, ensure_ascii=False, indent=2))


def _safe_color(val: Any, fallback: str) -> str:
    s = str(val or "").strip()
    return s if _SAFE_COLOR_RE.match(s) else fallback


def _parse_node_token(tok: str) -> tuple[str, str, str]:
    """Parse Mermaid-like node token A[Label], A(Label), A{Label}, A[(Label)], A((Label))."""
    s = tok.strip()
    patterns = [
        (re.compile(r"^([A-Za-z0-9_\-\u4e00-\u9fa5]+)\[\((.+?)\)\]$"), "db"),
        (re.compile(r"^([A-Za-z0-9_\-\u4e00-\u9fa5]+)\(\((.+?)\)\)$"), "circle"),
        (re.compile(r"^([A-Za-z0-9_\-\u4e00-\u9fa5]+)\{(.+?)\}$"), "diamond"),
        (re.compile(r"^([A-Za-z0-9_\-\u4e00-\u9fa5]+)\((.+?)\)$"), "round"),
        (re.compile(r"^([A-Za-z0-9_\-\u4e00-\u9fa5]+)\[(.+?)\]$"), "rect"),
    ]
    for rx, shape in patterns:
        m = rx.match(s)
        if m:
            return m.group(1), m.group(2).strip().strip('"'), shape
    clean_id = re.sub(r"\s+", "_", s)[:32] or "N"
    return clean_id, s, "rect"


def _compile_flowchart(lines: list[str], theme: dict[str, str], title: str) -> str:
    header = lines[0].strip()
    is_lr = any(tok in header.upper() for tok in (" LR", " RL"))
    nodes: dict[str, dict[str, str]] = {}
    edges: list[dict[str, str]] = []

    def _ensure_node(raw_tok: str) -> str:
        nid, label, shape = _parse_node_token(raw_tok)
        if nid not in nodes:
            nodes[nid] = {"id": nid, "label": label, "shape": shape}
        elif label != nid:
            nodes[nid]["label"] = label
            nodes[nid]["shape"] = shape
        return nid

    edge_re = re.compile(r"^(.+?)\s*(-->|-.->|==>|--[^>]*-->)\s*(?:\|([^|]+)\|\s*)?(.+)$")
    for ln in lines[1:]:
        s = ln.strip()
        if not s or s.startswith("%%") or s.startswith("subgraph") or s == "end":
            continue
        m = edge_re.match(s)
        if m:
            src_id = _ensure_node(m.group(1))
            conn = m.group(2)
            elabel = (m.group(3) or "").strip()
            dst_id = _ensure_node(m.group(4))
            dashed = "-." in conn
            bold = "==" in conn
            edges.append({"src": src_id, "dst": dst_id, "label": elabel, "dashed": "1" if dashed else "0", "bold": "1" if bold else "0"})
        else:
            _ensure_node(s)

    if not nodes:
        nodes["N1"] = {"id": "N1", "label": title or "空流程图", "shape": "rect"}

    # Assign topological layers cleanly (handles cycles safely)
    in_deg: dict[str, int] = {k: 0 for k in nodes}
    adj: dict[str, list[str]] = {k: [] for k in nodes}
    for e in edges:
        if e["src"] != e["dst"]:
            adj[e["src"]].append(e["dst"])
            in_deg[e["dst"]] += 1

    layers: dict[str, int] = {}
    queue = [nid for nid, deg in in_deg.items() if deg == 0]
    if not queue:
        queue = [next(iter(nodes))]
    visited_order: list[str] = []
    for root in queue:
        layers.setdefault(root, 0)
    idx = 0
    while idx < len(queue):
        cur = queue[idx]
        idx += 1
        visited_order.append(cur)
        for nxt in adj.get(cur, []):
            candidate = layers[cur] + 1
            if candidate > layers.get(nxt, -1) and len(visited_order) < len(nodes) * 3:
                layers[nxt] = candidate
                if nxt not in queue:
                    queue.append(nxt)
    for nid in nodes:
        layers.setdefault(nid, 0)

    by_layer: dict[int, list[str]] = {}
    for nid in nodes:
        by_layer.setdefault(layers[nid], []).append(nid)
    max_layer = max(by_layer.keys(), default=0)
    max_per_layer = max((len(v) for v in by_layer.values()), default=1)

    box_w, box_h = 152, 54
    gap_x = 76 if is_lr else 52
    gap_y = 48 if is_lr else 68
    pad = 48

    coords: dict[str, tuple[float, float]] = {}
    for lyr in range(max_layer + 1):
        grp = by_layer.get(lyr, [])
        for pos, nid in enumerate(grp):
            if is_lr:
                cx = pad + lyr * (box_w + gap_x) + box_w / 2
                total_span = len(grp) * box_h + max(0, len(grp) - 1) * gap_y
                max_span = max_per_layer * box_h + max(0, max_per_layer - 1) * gap_y
                offset_y = (max_span - total_span) / 2
                cy = pad + 34 + offset_y + pos * (box_h + gap_y) + box_h / 2
            else:
                total_span = len(grp) * box_w + max(0, len(grp) - 1) * gap_x
                max_span = max_per_layer * box_w + max(0, max_per_layer - 1) * gap_x
                offset_x = (max_span - total_span) / 2
                cx = pad + offset_x + pos * (box_w + gap_x) + box_w / 2
                cy = pad + 34 + lyr * (box_h + gap_y) + box_h / 2
            coords[nid] = (cx, cy)

    if is_lr:
        svg_w = max(560, int(pad * 2 + (max_layer + 1) * box_w + max_layer * gap_x))
        svg_h = max(320, int(pad * 2 + 34 + max_per_layer * box_h + max(0, max_per_layer - 1) * gap_y))
    else:
        svg_w = max(560, int(pad * 2 + max_per_layer * box_w + max(0, max_per_layer - 1) * gap_x))
        svg_h = max(340, int(pad * 2 + 34 + (max_layer + 1) * box_h + max_layer * gap_y))

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{svg_w}" height="{svg_h}" viewBox="0 0 {svg_w} {svg_h}">',
        '<defs><marker id="ds-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        f'<path d="M 0 1 L 10 5 L 0 9 z" fill="{theme["edge"]}"/></marker></defs>',
        f'<rect width="100%" height="100%" fill="{theme["bg"]}" rx="12"/>',
        f'<text x="24" y="34" font-size="15" font-weight="700" fill="{theme["text"]}">{html.escape(title)}</text>',
    ]

    for e in edges:
        x1, y1 = coords[e["src"]]
        x2, y2 = coords[e["dst"]]
        if is_lr:
            sx, sy = (x1 + box_w / 2, y1) if x2 >= x1 else (x1 - box_w / 2, y1)
            ex, ey = (x2 - box_w / 2, y2) if x2 >= x1 else (x2 + box_w / 2, y2)
        else:
            sx, sy = (x1, y1 + box_h / 2) if y2 >= y1 else (x1, y1 - box_h / 2)
            ex, ey = (x2, y2 - box_h / 2) if y2 >= y1 else (x2, y2 + box_h / 2)
        mx, my = (sx + ex) / 2, (sy + ey) / 2
        dash = ' stroke-dasharray="5,4"' if e["dashed"] == "1" else ""
        sw = "2.6" if e["bold"] == "1" else "1.7"
        parts.append(
            f'<line x1="{sx:.1f}" y1="{sy:.1f}" x2="{ex:.1f}" y2="{ey:.1f}" stroke="{theme["edge"]}" stroke-width="{sw}"{dash} marker-end="url(#ds-arrow)"/>'
        )
        if e["label"]:
            lbl = html.escape(e["label"][:16])
            rw = max(34, len(lbl) * 11 + 12)
            parts.append(f'<rect x="{mx - rw / 2:.1f}" y="{my - 10:.1f}" width="{rw}" height="20" rx="5" fill="{theme["bg"]}" stroke="{theme["node_stroke"]}" stroke-width="0.8"/>')
            parts.append(f'<text x="{mx:.1f}" y="{my + 4:.1f}" text-anchor="middle" font-size="11" fill="{theme["muted"]}">{lbl}</text>')

    for nid, n in nodes.items():
        cx, cy = coords[nid]
        x0, y0 = cx - box_w / 2, cy - box_h / 2
        shape = n["shape"]
        lbl = html.escape(n["label"][:20])
        if shape == "diamond":
            pts = f"{cx:.1f},{y0:.1f} {x0 + box_w:.1f},{cy:.1f} {cx:.1f},{y0 + box_h:.1f} {x0:.1f},{cy:.1f}"
            parts.append(f'<polygon points="{pts}" fill="{theme["accent_fill"]}" stroke="{theme["accent_stroke"]}" stroke-width="1.8"/>')
        elif shape == "circle":
            parts.append(f'<ellipse cx="{cx:.1f}" cy="{cy:.1f}" rx="{box_w * 0.44:.1f}" ry="{box_h * 0.56:.1f}" fill="{theme["accent_fill"]}" stroke="{theme["accent_stroke"]}" stroke-width="1.8"/>')
        elif shape == "db":
            parts.append(f'<rect x="{x0:.1f}" y="{y0 + 7:.1f}" width="{box_w}" height="{box_h - 10}" rx="8" fill="{theme["node_fill"]}" stroke="{theme["node_stroke"]}" stroke-width="1.8"/>')
            parts.append(f'<ellipse cx="{cx:.1f}" cy="{y0 + 9:.1f}" rx="{box_w / 2:.1f}" ry="9" fill="{theme["accent_fill"]}" stroke="{theme["node_stroke"]}" stroke-width="1.5"/>')
        else:
            rx = "24" if shape == "round" else "8"
            parts.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{box_w}" height="{box_h}" rx="{rx}" fill="{theme["node_fill"]}" stroke="{theme["node_stroke"]}" stroke-width="1.8"/>')
        parts.append(f'<text x="{cx:.1f}" y="{cy + 4:.1f}" text-anchor="middle" font-size="13" font-weight="600" fill="{theme["text"]}">{lbl}</text>')

    parts.append("</svg>")
    return "".join(parts)


def _compile_sequence(lines: list[str], theme: dict[str, str], title: str) -> str:
    participants: list[str] = []
    messages: list[dict[str, Any]] = []
    p_re = re.compile(r"^(?:participant|actor)\s+(.+)$", re.IGNORECASE)
    msg_re = re.compile(r"^(.+?)\s*(-->>|->>|-->|->)\s*(.+?)\s*:\s*(.*)$")

    def _add_p(name: str) -> str:
        clean = name.strip().split(" as ")[-1].strip()
        if clean and clean not in participants:
            participants.append(clean)
        return clean

    for ln in lines[1:]:
        s = ln.strip()
        if not s or s.startswith("%%"):
            continue
        pm = p_re.match(s)
        if pm:
            _add_p(pm.group(1))
            continue
        mm = msg_re.match(s)
        if mm:
            src = _add_p(mm.group(1))
            arrow = mm.group(2)
            dst = _add_p(mm.group(3))
            text = mm.group(4).strip()
            messages.append({"src": src, "dst": dst, "text": text, "dashed": arrow.startswith("--")})

    if not participants:
        participants = ["发起方", "接收方"]
    col_w = 170
    pad_x = 56
    svg_w = max(560, pad_x * 2 + max(1, len(participants) - 1) * col_w + 130)
    top_y = 66
    row_h = 52
    svg_h = max(320, top_y + 84 + max(1, len(messages)) * row_h + 60)
    bot_y = svg_h - 62

    x_map = {p: pad_x + 65 + i * col_w for i, p in enumerate(participants)}
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{svg_w}" height="{svg_h}" viewBox="0 0 {svg_w} {svg_h}">',
        '<defs><marker id="seq-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
        f'<path d="M 0 1 L 10 5 L 0 9 z" fill="{theme["edge"]}"/></marker></defs>',
        f'<rect width="100%" height="100%" fill="{theme["bg"]}" rx="12"/>',
        f'<text x="24" y="34" font-size="15" font-weight="700" fill="{theme["text"]}">{html.escape(title)}</text>',
    ]
    for p in participants:
        px = x_map[p]
        parts.append(f'<line x1="{px}" y1="{top_y + 38}" x2="{px}" y2="{bot_y}" stroke="{theme["muted"]}" stroke-dasharray="5,5" stroke-width="1.3"/>')
        for by in (top_y, bot_y):
            parts.append(f'<rect x="{px - 60}" y="{by}" width="120" height="36" rx="7" fill="{theme["accent_fill"]}" stroke="{theme["accent_stroke"]}" stroke-width="1.6"/>')
            parts.append(f'<text x="{px}" y="{by + 22}" text-anchor="middle" font-size="13" font-weight="600" fill="{theme["text"]}">{html.escape(p[:14])}</text>')

    for idx, m in enumerate(messages):
        my = top_y + 68 + idx * row_h
        x1, x2 = x_map[m["src"]], x_map[m["dst"]]
        dash = ' stroke-dasharray="5,4"' if m["dashed"] else ""
        if x1 == x2:
            parts.append(f'<path d="M {x1} {my} L {x1 + 42} {my} L {x1 + 42} {my + 20} L {x1 + 2} {my + 20}" fill="none" stroke="{theme["edge"]}" stroke-width="1.6"{dash} marker-end="url(#seq-arrow)"/>')
            parts.append(f'<text x="{x1 + 48}" y="{my + 12}" font-size="12" fill="{theme["text"]}">{html.escape(m["text"][:28])}</text>')
        else:
            parts.append(f'<line x1="{x1}" y1="{my}" x2="{x2}" y2="{my}" stroke="{theme["edge"]}" stroke-width="1.8"{dash} marker-end="url(#seq-arrow)"/>')
            tx = (x1 + x2) / 2
            parts.append(f'<text x="{tx:.1f}" y="{my - 7}" text-anchor="middle" font-size="12" fill="{theme["text"]}">{html.escape(m["text"][:32])}</text>')

    parts.append("</svg>")
    return "".join(parts)


def _compile_er_or_class(lines: list[str], theme: dict[str, str], title: str) -> str:
    entities: dict[str, list[str]] = {}
    rels: list[tuple[str, str, str]] = []
    cur_ent: str | None = None
    rel_re = re.compile(r"^([A-Za-z0-9_\-\u4e00-\u9fa5]+)\s+[|o}{<>\-*=.]+(?:--|\.\.)[|o}{<>\-*=.]+\s+([A-Za-z0-9_\-\u4e00-\u9fa5]+)(?:\s*:\s*(.+))?$")

    for ln in lines[1:]:
        s = ln.strip()
        if not s or s.startswith("%%"):
            continue
        if s.endswith("{"):
            name = re.sub(r"^(?:class|entity)\s+", "", s[:-1].strip()).strip()
            cur_ent = name
            entities.setdefault(cur_ent, [])
            continue
        if s == "}":
            cur_ent = None
            continue
        if cur_ent is not None:
            entities[cur_ent].append(s)
            continue
        rm = rel_re.match(s)
        if rm:
            a, b, lbl = rm.group(1), rm.group(2), (rm.group(3) or "").strip()
            entities.setdefault(a, [])
            entities.setdefault(b, [])
            rels.append((a, b, lbl))

    if not entities:
        entities["EntityA"] = ["id", "name"]
    names = list(entities.keys())
    cols = min(3, max(1, len(names)))
    card_w = 200
    gap_x, gap_y = 60, 56
    pad_x, pad_y = 40, 62

    card_heights = {k: max(76, 42 + len(v[:8]) * 18) for k, v in entities.items()}
    row_y: list[int] = [pad_y]
    for r in range(0, len(names), cols):
        row_items = names[r : r + cols]
        max_h = max(card_heights[k] for k in row_items)
        row_y.append(row_y[-1] + max_h + gap_y)

    svg_w = max(580, pad_x * 2 + cols * card_w + max(0, cols - 1) * gap_x)
    svg_h = max(320, row_y[-1] + 20)
    pos: dict[str, tuple[float, float, float, float]] = {}
    for idx, k in enumerate(names):
        r, c = divmod(idx, cols)
        x = pad_x + c * (card_w + gap_x)
        y = row_y[r]
        h = card_heights[k]
        pos[k] = (x, y, card_w, h)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{svg_w}" height="{svg_h}" viewBox="0 0 {svg_w} {svg_h}">',
        f'<rect width="100%" height="100%" fill="{theme["bg"]}" rx="12"/>',
        f'<text x="24" y="34" font-size="15" font-weight="700" fill="{theme["text"]}">{html.escape(title)}</text>',
    ]
    for a, b, lbl in rels:
        ax, ay, aw, ah = pos[a]
        bx, by, bw, bh = pos[b]
        x1, y1 = ax + aw / 2, ay + ah / 2
        x2, y2 = bx + bw / 2, by + bh / 2
        parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{theme["edge"]}" stroke-width="1.7"/>')
        if lbl:
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            parts.append(f'<rect x="{mx - 36:.1f}" y="{my - 10:.1f}" width="72" height="18" rx="4" fill="{theme["bg"]}" stroke="{theme["node_stroke"]}" stroke-width="0.8"/>')
            parts.append(f'<text x="{mx:.1f}" y="{my + 3:.1f}" text-anchor="middle" font-size="11" fill="{theme["muted"]}">{html.escape(lbl[:12])}</text>')

    for k in names:
        x, y, w, h = pos[k]
        parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{theme["node_fill"]}" stroke="{theme["node_stroke"]}" stroke-width="1.8"/>')
        parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="30" rx="8" fill="{theme["accent_fill"]}" stroke="{theme["node_stroke"]}" stroke-width="1.5"/>')
        parts.append(f'<text x="{x + w / 2:.1f}" y="{y + 20}" text-anchor="middle" font-size="13" font-weight="700" fill="{theme["text"]}">{html.escape(k[:22])}</text>')
        for fi, fld in enumerate(entities[k][:8]):
            parts.append(f'<text x="{x + 12}" y="{y + 48 + fi * 18}" font-size="12" fill="{theme["muted"]}">• {html.escape(fld[:26])}</text>')

    parts.append("</svg>")
    return "".join(parts)


def _compile_mindmap(lines: list[str], theme: dict[str, str], title: str) -> str:
    raw_items: list[tuple[int, str]] = []
    for ln in lines[1:]:
        if not ln.strip() or ln.strip().startswith("%%"):
            continue
        indent = len(ln) - len(ln.lstrip(" "))
        txt = ln.strip()
        m = re.match(r"^(?:root)?\(\((.+?)\)\)$|^\[(.+?)\]$|^\((.+?)\)$", txt)
        if m:
            txt = (m.group(1) or m.group(2) or m.group(3) or txt).strip()
        raw_items.append((indent, txt))

    if not raw_items:
        raw_items = [(0, title or "思维导图")]

    base_indent = raw_items[0][0]
    nodes: list[dict[str, Any]] = []
    stack: list[tuple[int, int]] = []
    for idx, (ind, label) in enumerate(raw_items):
        parent = -1
        while stack and stack[-1][0] >= ind:
            stack.pop()
        if stack:
            parent = stack[-1][1]
        level = max(0, (ind - base_indent) // 2) if parent >= 0 else 0
        nodes.append({"idx": idx, "label": label, "parent": parent, "level": level, "children": []})
        if parent >= 0:
            nodes[parent]["children"].append(idx)
        stack.append((ind, idx))

    # Tree leaf-counting vertical layout
    def _count_leaves(nid: int) -> int:
        ch = nodes[nid]["children"]
        return 1 if not ch else sum(_count_leaves(c) for c in ch)

    total_leaves = _count_leaves(0)
    row_h = 44
    col_step = 180
    pad_x, pad_y = 48, 66
    max_lvl = max((n["level"] for n in nodes), default=1)
    svg_w = max(640, pad_x * 2 + (max_lvl + 1) * col_step)
    svg_h = max(320, pad_y + total_leaves * row_h + 40)

    coords: dict[int, tuple[float, float]] = {}

    def _layout(nid: int, y_start: float) -> float:
        ch = nodes[nid]["children"]
        x = pad_x + 70 + nodes[nid]["level"] * col_step
        if not ch:
            cy = y_start + row_h / 2
            coords[nid] = (x, cy)
            return y_start + row_h
        cur_y = y_start
        child_ys: list[float] = []
        for c in ch:
            cur_y = _layout(c, cur_y)
            child_ys.append(coords[c][1])
        coords[nid] = (x, sum(child_ys) / len(child_ys))
        return cur_y

    _layout(0, pad_y)
    branch_palette = ["#2563eb", "#0ea5e9", "#10b981", "#f59e0b", "#8b5cf6", "#ec4899"]

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{svg_w}" height="{svg_h}" viewBox="0 0 {svg_w} {svg_h}">',
        f'<rect width="100%" height="100%" fill="{theme["bg"]}" rx="12"/>',
        f'<text x="24" y="34" font-size="15" font-weight="700" fill="{theme["text"]}">{html.escape(title)}</text>',
    ]
    for n in nodes:
        p = n["parent"]
        if p < 0:
            continue
        x1, y1 = coords[p]
        x2, y2 = coords[n["idx"]]
        mx = (x1 + x2) / 2
        col = branch_palette[n["idx"] % len(branch_palette)]
        parts.append(f'<path d="M {x1 + 58:.1f} {y1:.1f} C {mx:.1f} {y1:.1f}, {mx:.1f} {y2:.1f}, {x2 - 58:.1f} {y2:.1f}" fill="none" stroke="{col}" stroke-width="2.2"/>')

    for n in nodes:
        cx, cy = coords[n["idx"]]
        bw = 126 if n["level"] == 0 else 118
        bh = 36 if n["level"] == 0 else 30
        fill = theme["accent_fill"] if n["level"] == 0 else theme["node_fill"]
        stroke = theme["accent_stroke"] if n["level"] == 0 else theme["node_stroke"]
        parts.append(f'<rect x="{cx - bw / 2:.1f}" y="{cy - bh / 2:.1f}" width="{bw}" height="{bh}" rx="16" fill="{fill}" stroke="{stroke}" stroke-width="1.8"/>')
        parts.append(f'<text x="{cx:.1f}" y="{cy + 4:.1f}" text-anchor="middle" font-size="12" font-weight="600" fill="{theme["text"]}">{html.escape(n["label"][:14])}</text>')

    parts.append("</svg>")
    return "".join(parts)


def compile_diagram_svg(code: str, theme_name: str = "slate", title: str = "架构图表") -> tuple[str, str]:
    theme = THEMES.get(theme_name, THEMES["slate"])
    lines = [ln for ln in (code or "").replace("\r\n", "\n").splitlines() if ln.strip()]
    if not lines:
        raise AppError("E-3001", "图表源码不能为空", status_code=400)
    first = lines[0].strip().lower()
    if first.startswith(("flowchart", "graph")):
        return "flowchart", _compile_flowchart(lines, theme, title)
    if first.startswith("sequencediagram"):
        return "sequence", _compile_sequence(lines, theme, title)
    if first.startswith(("erdiagram", "classdiagram")):
        return "er", _compile_er_or_class(lines, theme, title)
    if first.startswith("mindmap"):
        return "mindmap", _compile_mindmap(lines, theme, title)
    # Fallback: treat lines as flowchart steps
    synthesized = ["flowchart TD", *lines]
    return "flowchart", _compile_flowchart(synthesized, theme, title)


def compile_whiteboard_svg(wb: dict[str, Any], title: str) -> str:
    w = max(320, min(2400, int(wb.get("width") or 900)))
    h = max(240, min(1800, int(wb.get("height") or 540)))
    bg = _safe_color(wb.get("background"), "#ffffff")
    elements = wb.get("elements") if isinstance(wb.get("elements"), list) else []

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<defs><marker id="wb-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#334155"/></marker></defs>',
        f'<rect width="100%" height="100%" fill="{bg}" rx="8"/>',
        f'<text x="16" y="26" font-size="14" font-weight="700" fill="#0f172a">{html.escape(title)}</text>',
    ]
    for el in elements[:300]:
        if not isinstance(el, dict):
            continue
        etype = str(el.get("type") or "rect")
        stroke = _safe_color(el.get("stroke"), "#334155")
        fill = _safe_color(el.get("fill"), "#f8fafc")
        txt = html.escape(str(el.get("text") or "")[:40])

        if etype in {"rect", "round", "note"}:
            x, y = float(el.get("x") or 40), float(el.get("y") or 40)
            ew, eh = max(20.0, float(el.get("w") or 140)), max(20.0, float(el.get("h") or 60))
            rx = "14" if etype == "round" else "6"
            if etype == "note" and fill == "#f8fafc":
                fill = "#fef3c7"
            parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{ew:.1f}" height="{eh:.1f}" rx="{rx}" fill="{fill}" stroke="{stroke}" stroke-width="2"/>')
            if txt:
                parts.append(f'<text x="{x + ew / 2:.1f}" y="{y + eh / 2 + 4:.1f}" text-anchor="middle" font-size="13" font-weight="600" fill="#0f172a">{txt}</text>')
        elif etype == "diamond":
            x, y = float(el.get("x") or 40), float(el.get("y") or 40)
            ew, eh = max(20.0, float(el.get("w") or 140)), max(20.0, float(el.get("h") or 70))
            cx, cy = x + ew / 2, y + eh / 2
            pts = f"{cx:.1f},{y:.1f} {x + ew:.1f},{cy:.1f} {cx:.1f},{y + eh:.1f} {x:.1f},{cy:.1f}"
            parts.append(f'<polygon points="{pts}" fill="{fill}" stroke="{stroke}" stroke-width="2"/>')
            if txt:
                parts.append(f'<text x="{cx:.1f}" y="{cy + 4:.1f}" text-anchor="middle" font-size="13" font-weight="600" fill="#0f172a">{txt}</text>')
        elif etype == "circle":
            x, y = float(el.get("x") or 40), float(el.get("y") or 40)
            ew, eh = max(20.0, float(el.get("w") or 90)), max(20.0, float(el.get("h") or 90))
            parts.append(f'<ellipse cx="{x + ew / 2:.1f}" cy="{y + eh / 2:.1f}" rx="{ew / 2:.1f}" ry="{eh / 2:.1f}" fill="{fill}" stroke="{stroke}" stroke-width="2"/>')
            if txt:
                parts.append(f'<text x="{x + ew / 2:.1f}" y="{y + eh / 2 + 4:.1f}" text-anchor="middle" font-size="13" font-weight="600" fill="#0f172a">{txt}</text>')
        elif etype == "arrow":
            x1, y1 = float(el.get("x1") or 40), float(el.get("y1") or 40)
            x2, y2 = float(el.get("x2") or 160), float(el.get("y2") or 40)
            parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{stroke}" stroke-width="2.2" marker-end="url(#wb-arrow)"/>')
        elif etype == "pen":
            raw_pts = el.get("points") if isinstance(el.get("points"), list) else []
            pts_str = " ".join(f"{float(p[0]):.1f},{float(p[1]):.1f}" for p in raw_pts if isinstance(p, (list, tuple)) and len(p) >= 2)
            if pts_str:
                parts.append(f'<polyline fill="none" stroke="{stroke}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" points="{pts_str}"/>')

    parts.append("</svg>")
    return "".join(parts)


def _svg_to_png_bytes(svg_str: str) -> bytes:
    try:
        doc = pymupdf.open(stream=svg_str.encode("utf-8"), filetype="svg")
        page = doc[0]
        pix = page.get_pixmap(dpi=180, alpha=False)
        out = pix.tobytes("png")
        doc.close()
        return out
    except Exception:
        im = Image.new("RGB", (720, 400), color=(248, 250, 252))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()


def _append_history(ctx: PluginContext, item: dict[str, Any]) -> None:
    max_hist = _cfg_int(ctx, "max_history", 30, 5, 100)
    with _LOCK:
        items = [x for x in _load_history(ctx) if x.get("job_id") != item["job_id"]]
        items.insert(0, item)
        removed = items[max_hist:]
        items = items[:max_hist]
        for old in removed:
            ojid = old.get("job_id")
            if ojid:
                for p in _outputs_dir(ctx).glob(f"{ojid}.*"):
                    try:
                        if p.is_file():
                            p.unlink()
                    except Exception:
                        pass
        _save_history(ctx, items)


class DiagramHistoryPatchReq(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)


class DiagramHistoryBatchReq(BaseModel):
    action: Literal["delete"]
    job_ids: list[str] = Field(default_factory=list)


def register(ctx: PluginContext) -> None:
    router = ctx.create_router()

    @router.get("/history")
    def get_history(q: str = Query(default=""), mode: str = Query(default="")):
        items = _load_history(ctx)
        kw = q.strip().lower()
        mode_val = mode.strip().lower()
        if kw:
            items = [
                x for x in items
                if kw in str(x.get("title", "")).lower() or kw in str(x.get("diagram_type", "")).lower()
            ]
        if mode_val:
            items = [x for x in items if str(x.get("mode", "")).lower() == mode_val]
        return ok_response(
            {
                "items": items,
                "total": len(items),
                "default_theme": ctx.config.get("default_theme", "slate"),
                "default_target": ctx.config.get("default_target", "knowledge"),
            }
        )

    @router.patch("/history/{job_id}")
    def patch_history(job_id: str, payload: DiagramHistoryPatchReq):
        title = payload.title.strip()
        if not title:
            raise AppError("E-1001", "图稿名称不能为空", status_code=400)
        with _LOCK:
            items = _load_history(ctx)
            target_item = next((x for x in items if x.get("job_id") == job_id), None)
            if not target_item:
                raise AppError("E-2001", "图稿历史记录不存在", status_code=404)
            target_item["title"] = title
            _save_history(ctx, items)
        return ok_response(target_item)

    @router.post("/history/batch")
    def batch_history(payload: DiagramHistoryBatchReq):
        ids = {str(x).strip() for x in payload.job_ids if str(x).strip()}
        if not ids:
            raise AppError("E-1001", "请选择至少一条图稿记录", status_code=400)
        with _LOCK:
            items = _load_history(ctx)
            removed = [x.get("job_id") for x in items if x.get("job_id") in ids]
            _save_history(ctx, [x for x in items if x.get("job_id") not in ids])
            for jid in removed:
                for p in _outputs_dir(ctx).glob(f"{jid}.*"):
                    if p.is_file():
                        p.unlink()
        return ok_response({"deleted": len(removed), "job_ids": removed})

    @router.delete("/history/{job_id}")
    def delete_history(job_id: str):
        with _LOCK:
            items = _load_history(ctx)
            if not any(x.get("job_id") == job_id for x in items):
                raise AppError("E-2001", "图稿历史记录不存在", status_code=404)
            _save_history(ctx, [x for x in items if x.get("job_id") != job_id])
            for p in _outputs_dir(ctx).glob(f"{job_id}.*"):
                if p.is_file():
                    p.unlink()
        return ok_response({"deleted": job_id})

    @router.delete("/history")
    def clear_history():
        with _LOCK:
            items = _load_history(ctx)
            for p in _outputs_dir(ctx).glob("*"):
                if p.is_file():
                    p.unlink()
            _save_history(ctx, [])
        return ok_response({"cleared": len(items)})

    @router.get("/files/{job_id}")
    def download_file(job_id: str, format: Literal["svg", "png", "json", "mmd"] = Query(default="svg")):
        target = safe_join(_outputs_dir(ctx), f"{job_id}.{format}")
        if not target.is_file():
            raise AppError("E-2001", "图表产物文件不存在", status_code=404)
        mimes = {
            "svg": "image/svg+xml; charset=utf-8",
            "png": "image/png",
            "json": "application/json; charset=utf-8",
            "mmd": "text/plain; charset=utf-8",
        }
        return FileResponse(path=str(target), media_type=mimes[format], filename=f"diagram_{job_id}.{format}")

    @router.get("/templates")
    def list_templates():
        return ok_response({"items": TEMPLATES})

    @router.get("/vault-sources")
    def list_vault_sources():
        recs, _ = ctx.records.list_records(page=1, page_size=15)
        kbs, _ = ctx.knowledge.list_articles(page=1, page_size=15)
        return ok_response(
            {
                "records": [{"id": r["id"], "title": r.get("title") or "(无标题记录)"} for r in recs],
                "knowledge": [{"id": k["id"], "title": k["title"]} for k in kbs],
            }
        )

    @router.get("/vault-source/{entity_type}/{entity_id}")
    def read_vault_source(entity_type: Literal["record", "knowledge"], entity_id: str):
        if entity_type == "record":
            r = ctx.records.get_record(entity_id)
            return ok_response({"title": r.get("title") or "", "content": r.get("content") or ""})
        k = ctx.knowledge.get_article(entity_id)
        return ok_response({"title": k.get("title") or "", "content": k.get("content") or ""})

    @router.post("/ai-generate")
    def ai_generate(body: AiGenerateRequest):
        fallback_tpl = next((t for t in TEMPLATES if t["type"] == body.diagram_type), TEMPLATES[0])
        code = fallback_tpl["code"]
        used_ai = False
        if ctx.llm.is_configured():
            try:
                sys_hint = {
                    "flowchart": "请仅输出合法的 Mermaid flowchart TD/LR 语法源码（不要解释文字和markdown代码块外壳）。",
                    "sequence": "请仅输出合法的 Mermaid sequenceDiagram 语法源码（不要解释文字和markdown代码块外壳）。",
                    "er": "请仅输出合法的 Mermaid erDiagram 语法源码（不要解释文字和markdown代码块外壳）。",
                    "mindmap": "请仅输出合法的 Mermaid mindmap 缩进树源码（不要解释文字和markdown代码块外壳）。",
                }[body.diagram_type]
                resp = ctx.llm.chat(
                    [{"role": "user", "content": f"{sys_hint}\n\n需求描述：{body.prompt}"}],
                    temperature=0.2,
                )
                if resp.get("ok") and resp.get("content"):
                    raw = re.sub(r"^```[a-zA-Z]*\s*", "", resp["content"].strip())
                    raw = re.sub(r"\s*```$", "", raw).strip()
                    if raw:
                        code = raw
                        used_ai = True
            except Exception:
                pass
        dtype, svg = compile_diagram_svg(code, theme_name=body.theme, title=body.prompt[:28])
        return ok_response({"used_ai": used_ai, "diagram_type": dtype, "code": code, "svg": svg})

    @router.post("/render")
    def render_diagram(body: RenderRequest):
        title = body.title.strip() or "架构图表"
        dtype, svg = compile_diagram_svg(body.code, theme_name=body.theme, title=title)
        png_bytes = _svg_to_png_bytes(svg)

        job_id = str(uuid.uuid4())[:12]
        out_dir = _outputs_dir(ctx)
        atomic_write_text(safe_join(out_dir, f"{job_id}.svg"), svg)
        atomic_write_bytes(safe_join(out_dir, f"{job_id}.png"), png_bytes)
        atomic_write_text(safe_join(out_dir, f"{job_id}.mmd"), body.code)

        item = {
            "job_id": job_id,
            "mode": "code",
            "diagram_type": dtype,
            "theme": body.theme,
            "title": title,
            "code": body.code,
            "svg": svg,
            "svg_url": f"/api/v1/plugins/diagram-studio/files/{job_id}?format=svg",
            "png_url": f"/api/v1/plugins/diagram-studio/files/{job_id}?format=png",
            "created_at": now_iso(ctx.settings.tz),
        }
        _append_history(ctx, {k: v for k, v in item.items() if k != "svg"})
        return ok_response(item)

    @router.post("/save-whiteboard")
    def save_whiteboard(body: SaveWhiteboardRequest):
        title = body.title.strip() or "自由白板草图"
        svg = compile_whiteboard_svg(body.whiteboard, title)
        png_bytes = _svg_to_png_bytes(svg)

        job_id = str(uuid.uuid4())[:12]
        out_dir = _outputs_dir(ctx)
        atomic_write_text(safe_join(out_dir, f"{job_id}.svg"), svg)
        atomic_write_bytes(safe_join(out_dir, f"{job_id}.png"), png_bytes)
        atomic_write_text(safe_join(out_dir, f"{job_id}.json"), json.dumps(body.whiteboard, ensure_ascii=False, indent=2))

        item = {
            "job_id": job_id,
            "mode": "whiteboard",
            "diagram_type": "whiteboard",
            "title": title,
            "svg": svg,
            "svg_url": f"/api/v1/plugins/diagram-studio/files/{job_id}?format=svg",
            "png_url": f"/api/v1/plugins/diagram-studio/files/{job_id}?format=png",
            "json_url": f"/api/v1/plugins/diagram-studio/files/{job_id}?format=json",
            "created_at": now_iso(ctx.settings.tz),
        }
        _append_history(ctx, {k: v for k, v in item.items() if k != "svg"})
        return ok_response(item)

    @router.post("/save-to-vault")
    def save_to_vault(body: SaveToVaultRequest):
        items = _load_history(ctx)
        item = next((x for x in items if x.get("job_id") == body.job_id), None)
        if not item:
            raise AppError("E-2001", "未找到对应图表产物，请先渲染或保存白板", status_code=404)

        png_path = safe_join(_outputs_dir(ctx), f"{body.job_id}.png")
        if not png_path.is_file():
            raise AppError("E-2001", "图表图片文件不存在", status_code=404)

        uploaded = ctx.attachments.upload(
            filename=f"diagram_{body.job_id}.png",
            content_type="image/png",
            data=png_path.read_bytes(),
        )
        attachment_id = uploaded["id"]
        attachment_url = uploaded["url"]

        md_parts = [f"## 🧩 {body.title}", ""]
        if body.notes.strip():
            md_parts.extend([body.notes.strip(), ""])
        md_parts.extend([f"![{body.title}]({attachment_url})", ""])
        if item.get("code"):
            md_parts.extend(["### 图表源码", "```mermaid", str(item["code"]).strip(), "```"])

        content = "\n".join(md_parts)
        tags = [t.strip() for t in body.tags if str(t).strip()] or ["架构图表"]

        if body.target == "record":
            created = ctx.records.create_record(
                RecordCreate(
                    type="note",
                    title=body.title.strip(),
                    content=content,
                    tags=tags,
                    status="active",
                    source="manual",
                    attachments=[attachment_id],
                )
            )
            return ok_response(
                {
                    "entity_type": "record",
                    "entity_id": created["id"],
                    "title": created["title"],
                    "attachment_id": attachment_id,
                    "attachment_url": attachment_url,
                }
            )

        created = ctx.knowledge.create_article(
            KnowledgeCreate(
                type="article",
                title=body.title.strip(),
                content=content,
                tags=tags,
            )
        )
        return ok_response(
            {
                "entity_type": "knowledge",
                "entity_id": created["id"],
                "title": created["title"],
                "attachment_id": attachment_id,
                "attachment_url": attachment_url,
            }
        )

    ctx.include_router(router)
