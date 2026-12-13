"""Meeting Action Extractor plugin backend: AI/rule extraction, commit to records/tasks/problems, and history."""

from __future__ import annotations

import json
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import Query
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.common import ok_response, paginated_data
from app.schemas.problem import ProblemCreate
from app.schemas.record import RecordCreate
from app.schemas.task import TaskCreate
from app.plugins.sdk import parse_json_object
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso, parse_date, today_str

_LOCK = threading.RLock()

_VALID_PRIORITIES = {"P0", "P1", "P2", "P3"}
_VALID_SEVERITIES = {"low", "medium", "high", "critical"}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_BULLET_PREFIX_RE = re.compile(r"^(?:[-*•]+|\d+[.)、])\s*")
_CHECKBOX_PREFIX_RE = re.compile(r"^(?:[-*•]\s*)?\[\s*[xX ]?\s*\]\s*")
_HEADING_PREFIX_RE = re.compile(r"^#{1,6}\s*")
_ACTION_PREFIX_RE = re.compile(
    r"^(?:TODO|todo|Action(?:\s*Item)?|行动项|待办事项|待办|跟进事项|跟进)\s*[:：\-]?\s*",
    re.IGNORECASE,
)
_DECISION_PREFIX_RE = re.compile(
    r"^(?:结论|决定|决议|达成一致|拍板)\s*[:：\-]?\s*",
)
_RISK_PREFIX_RE = re.compile(
    r"^(?:风险点?|阻塞项?|阻塞|问题|卡点|Bug|bug|隐患)\s*[:：\-]?\s*",
    re.IGNORECASE,
)

_MENTION_RE = re.compile(r"@([A-Za-z0-9_\u4e00-\u9fff·-]{1,24})")
_OWNER_LABEL_RE = re.compile(r"(?:负责人|责任人|Owner|owner)\s*[:：]\s*([A-Za-z0-9_\u4e00-\u9fff·-]{1,24})")
_INLINE_DATE_RE = re.compile(r"(?:(?:截止(?:日期|时间)?|DDL|ddl|due)\s*[:：]?\s*)?(\d{4}[-/]\d{1,2}[-/]\d{1,2})")
_PRIORITY_RE = re.compile(r"\b(P[0-3])\b", re.IGNORECASE)

_DECISION_KEYWORDS = ("结论", "决定", "达成一致", "决议", "拍板", "一致同意", "确定采用")
_ACTION_KEYWORDS = ("todo", "[ ]", "行动项", "待办", "跟进", "需要")
_RISK_KEYWORDS = ("风险", "阻塞", "问题", "卡点", "bug", "隐患", "故障", "延期")


class ActionItemInput(BaseModel):
    title: str = ""
    owner: str = ""
    due_date: str | None = ""
    priority: str = "P1"


class RiskItemInput(BaseModel):
    title: str = ""
    severity: str = "medium"
    detail: str = ""


class ExtractRequest(BaseModel):
    title: str = ""
    meeting_date: str | None = None
    attendees: str = ""
    project_id: str | None = None
    raw_text: str = Field(..., min_length=1)
    use_ai: bool | None = None


class CommitRequest(BaseModel):
    title: str = Field(default="", max_length=200)
    meeting_date: str | None = None
    attendees: str = ""
    project_id: str | None = None
    summary: str = ""
    decisions: list[str] = Field(default_factory=list)
    action_items: list[ActionItemInput] = Field(default_factory=list)
    risks: list[RiskItemInput] = Field(default_factory=list)
    save_record: bool = True
    create_tasks: bool = True
    create_problems: bool = True


class HistoryPatchRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    meeting_date: str | None = None
    attendees: str | None = None
    summary_preview: str | None = None


class HistoryBatchRequest(BaseModel):
    entry_ids: list[str] = Field(..., min_length=1)
    action: Literal["delete"] = "delete"


def _validate_date_or_default(raw_date: str | None, default_date: str) -> str:
    val = (raw_date or "").strip()
    if not val:
        return default_date
    if not _DATE_RE.fullmatch(val):
        raise AppError("E-3001", "会议日期格式必须为 YYYY-MM-DD", status_code=400, detail=val)
    try:
        parse_date(val)
    except ValueError as exc:
        raise AppError("E-3001", "无效的会议日期", status_code=400, detail=val) from exc
    return val


def _validate_optional_due_date(raw_date: str | None) -> str | None:
    val = (raw_date or "").strip()
    if not val:
        return None
    if not _DATE_RE.fullmatch(val):
        raise AppError("E-3001", f"截止日期格式必须为 YYYY-MM-DD: {val}", status_code=400)
    try:
        parse_date(val)
    except ValueError as exc:
        raise AppError("E-3001", f"无效的截止日期: {val}", status_code=400) from exc
    return val


def _normalize_priority(raw_priority: str | None, fallback: str = "P1") -> str:
    fb = fallback if fallback in _VALID_PRIORITIES else "P1"
    val = (raw_priority or "").strip().upper()
    return val if val in _VALID_PRIORITIES else fb


def _normalize_due_date_soft(raw_date: str | None) -> str:
    val = (raw_date or "").strip().replace("/", "-")
    if not val:
        return ""
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", val)
    if not m:
        return ""
    norm = f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    try:
        parse_date(norm)
        return norm
    except ValueError:
        return ""


def _normalize_severity(raw_severity: str | None, fallback: str = "medium") -> str:
    val = (raw_severity or "").strip().lower()
    if val in _VALID_SEVERITIES:
        return val
    alias_map = {
        "致命": "critical",
        "严重": "critical",
        "高": "high",
        "高风险": "high",
        "中": "medium",
        "中等": "medium",
        "低": "low",
        "低风险": "low",
    }
    if val in alias_map:
        return alias_map[val]
    for k, target in alias_map.items():
        if k in val:
            return target
    return fallback if fallback in _VALID_SEVERITIES else "medium"


def _infer_risk_severity(text: str) -> str:
    lower = text.lower()
    if any(k in lower for k in ("critical", "p0", "致命", "严重阻塞", "线上故障", "宕机")):
        return "critical"
    if any(k in lower for k in ("high", "p1", "高风险", "严重", "阻塞", "紧急", "卡点")):
        return "high"
    if any(k in lower for k in ("low", "p3", "低风险", "轻微", "观察")):
        return "low"
    return "medium"


def _detect_section_header(line: str) -> str | None:
    """Detect whether a line is purely a section header indicating decisions/actions/risks/summary."""
    stripped = _HEADING_PREFIX_RE.sub("", line).strip()
    is_heading_style = line.lstrip().startswith("#") or stripped.endswith((":", "："))
    if not is_heading_style and len(stripped) > 20:
        return None
    clean = stripped.rstrip(":：").strip()
    if len(clean) > 24:
        return None
    lower = clean.lower()
    if any(k in lower for k in ("决策", "结论", "决议", "decision")):
        return "decisions"
    if any(k in lower for k in ("行动项", "待办", "任务", "todo", "action", "跟进")):
        return "actions"
    if any(k in lower for k in ("风险", "阻塞", "问题", "卡点", "risk", "blocker", "issue")):
        return "risks"
    if any(k in lower for k in ("摘要", "背景", "总结", "议题", "概述", "summary", "参会")):
        return "summary"
    return None


def _parse_action_line(line: str, default_priority: str) -> dict[str, str]:
    text = _CHECKBOX_PREFIX_RE.sub("", line)
    text = _BULLET_PREFIX_RE.sub("", text).strip()
    text = _ACTION_PREFIX_RE.sub("", text).strip()

    owner = ""
    m_mention = _MENTION_RE.search(text)
    if m_mention:
        owner = m_mention.group(1).strip()
        text = (text[: m_mention.start()] + text[m_mention.end() :]).strip()
    else:
        m_owner = _OWNER_LABEL_RE.search(text)
        if m_owner:
            owner = m_owner.group(1).strip()
            text = (text[: m_owner.start()] + text[m_owner.end() :]).strip()

    due_date = ""
    for m_date in _INLINE_DATE_RE.finditer(text):
        candidate = _normalize_due_date_soft(m_date.group(1))
        if candidate:
            due_date = candidate
            text = (text[: m_date.start()] + text[m_date.end() :]).strip()
            break

    priority = default_priority
    m_prio = _PRIORITY_RE.search(text)
    if m_prio:
        priority = _normalize_priority(m_prio.group(1), default_priority)
        text = (text[: m_prio.start()] + text[m_prio.end() :]).strip()

    # Clean leftover separators/brackets from extracted metadata tokens
    cleaned_title = re.sub(r"[\[\(（]\s*[\]\)）]", "", text)
    cleaned_title = re.sub(r"\s{2,}", " ", cleaned_title).strip(" ,，;；|-—:：")
    if not cleaned_title:
        cleaned_title = _BULLET_PREFIX_RE.sub("", line).strip()

    return {
        "title": cleaned_title[:200],
        "owner": owner,
        "due_date": due_date,
        "priority": priority,
    }


def _parse_risk_line(line: str) -> dict[str, str]:
    text = _CHECKBOX_PREFIX_RE.sub("", line)
    text = _BULLET_PREFIX_RE.sub("", text).strip()
    text = _RISK_PREFIX_RE.sub("", text).strip()
    severity = _infer_risk_severity(line)

    title = text
    detail = ""
    for sep in ("：", ":", " - ", " — "):
        if sep in text:
            head, tail = text.split(sep, 1)
            if 2 <= len(head.strip()) <= 48 and tail.strip():
                title = head.strip()
                detail = tail.strip()
                break
    if not detail:
        detail = text
    return {
        "title": (title or text)[:160],
        "severity": severity,
        "detail": detail,
    }


def _extract_offline(
    raw_text: str,
    *,
    default_priority: str,
    title: str = "",
    meeting_date: str = "",
    attendees: str = "",
) -> dict[str, Any]:
    """Deterministic rule-based extractor for meeting notes (zero external dependencies)."""
    decisions: list[str] = []
    action_items: list[dict[str, str]] = []
    risks: list[dict[str, str]] = []
    summary_bullets: list[str] = []

    current_section: str | None = None
    seen_decisions: set[str] = set()
    seen_actions: set[str] = set()
    seen_risks: set[str] = set()

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or re.fullmatch(r"[-*_]{3,}", line):
            continue

        sec = _detect_section_header(line)
        if sec is not None:
            current_section = sec
            continue

        clean_line = _HEADING_PREFIX_RE.sub("", line)
        clean_line = _CHECKBOX_PREFIX_RE.sub("", clean_line)
        clean_line = _BULLET_PREFIX_RE.sub("", clean_line).strip()
        if not clean_line:
            continue

        lower = line.lower()
        has_checkbox = bool(re.match(r"^(?:[-*•]\s*)?\[\s*\]", line))
        has_mention = bool(_MENTION_RE.search(line))
        has_action_kw = has_checkbox or any(kw in lower for kw in _ACTION_KEYWORDS)
        has_decision_kw = any(kw in clean_line for kw in _DECISION_KEYWORDS)
        has_risk_kw = any(kw in lower for kw in _RISK_KEYWORDS)

        if has_risk_kw and not has_checkbox:
            risk = _parse_risk_line(line)
            key = risk["title"].lower()
            if risk["title"] and key not in seen_risks:
                seen_risks.add(key)
                risks.append(risk)
            continue

        if has_action_kw or (has_mention and current_section != "summary"):
            act = _parse_action_line(line, default_priority)
            key = f"{act['title'].lower()}|{act['owner'].lower()}"
            if act["title"] and key not in seen_actions:
                seen_actions.add(key)
                action_items.append(act)
            continue

        if has_decision_kw:
            dec = _DECISION_PREFIX_RE.sub("", clean_line).strip()
            if dec and dec not in seen_decisions:
                seen_decisions.add(dec)
                decisions.append(dec)
            continue

        if current_section == "decisions":
            dec = _DECISION_PREFIX_RE.sub("", clean_line).strip()
            if dec and dec not in seen_decisions:
                seen_decisions.add(dec)
                decisions.append(dec)
        elif current_section == "actions":
            act = _parse_action_line(line, default_priority)
            key = f"{act['title'].lower()}|{act['owner'].lower()}"
            if act["title"] and key not in seen_actions:
                seen_actions.add(key)
                action_items.append(act)
        elif current_section == "risks":
            risk = _parse_risk_line(line)
            key = risk["title"].lower()
            if risk["title"] and key not in seen_risks:
                seen_risks.add(key)
                risks.append(risk)
        else:
            if clean_line not in summary_bullets:
                summary_bullets.append(clean_line)

    if not summary_bullets:
        if decisions:
            summary_bullets.append(f"本次会议共形成 {len(decisions)} 项关键决策。")
        if action_items:
            summary_bullets.append(f"拆解待跟进任务 {len(action_items)} 项。")
        if risks:
            summary_bullets.append(f"识别风险与阻塞问题 {len(risks)} 项。")
        if not summary_bullets and title:
            summary_bullets.append(f"围绕「{title}」完成沟通同步。")

    meta_parts: list[str] = []
    if meeting_date:
        meta_parts.append(f"日期 {meeting_date}")
    if attendees.strip():
        meta_parts.append(f"参会：{attendees.strip()}")
    header_line = f"（{' · '.join(meta_parts)}）" if meta_parts else ""

    bullet_lines = [f"- {item}" for item in summary_bullets[:6]]
    if header_line and bullet_lines:
        summary_text = f"{header_line}\n" + "\n".join(bullet_lines)
    else:
        summary_text = "\n".join(bullet_lines)

    return {
        "used_ai": False,
        "summary": summary_text.strip(),
        "decisions": decisions,
        "action_items": action_items,
        "risks": risks,
    }


def _normalize_ai_payload(parsed: dict[str, Any], default_priority: str) -> dict[str, Any]:
    raw_summary = parsed.get("summary")
    if isinstance(raw_summary, list):
        summary = "\n".join(f"- {str(s).strip()}" for s in raw_summary if str(s).strip())
    elif isinstance(raw_summary, str):
        summary = raw_summary.strip()
    else:
        summary = ""

    decisions: list[str] = []
    raw_decisions = parsed.get("decisions")
    if isinstance(raw_decisions, list):
        for item in raw_decisions:
            text = str(item or "").strip()
            if text and text not in decisions:
                decisions.append(text)

    action_items: list[dict[str, str]] = []
    raw_actions = parsed.get("action_items")
    if isinstance(raw_actions, list):
        for item in raw_actions:
            if isinstance(item, str):
                title = item.strip()
                if title:
                    action_items.append(
                        {
                            "title": title[:200],
                            "owner": "",
                            "due_date": "",
                            "priority": default_priority,
                        }
                    )
            elif isinstance(item, dict):
                title = str(item.get("title") or "").strip()
                if not title:
                    continue
                owner = str(item.get("owner") or "").strip()
                due_date = _normalize_due_date_soft(str(item.get("due_date") or ""))
                priority = _normalize_priority(str(item.get("priority") or ""), default_priority)
                action_items.append(
                    {
                        "title": title[:200],
                        "owner": owner,
                        "due_date": due_date,
                        "priority": priority,
                    }
                )

    risks: list[dict[str, str]] = []
    raw_risks = parsed.get("risks")
    if isinstance(raw_risks, list):
        for item in raw_risks:
            if isinstance(item, str):
                title = item.strip()
                if title:
                    risks.append(
                        {
                            "title": title[:160],
                            "severity": _infer_risk_severity(title),
                            "detail": title,
                        }
                    )
            elif isinstance(item, dict):
                title = str(item.get("title") or "").strip()
                detail = str(item.get("detail") or "").strip()
                if not title and detail:
                    title = detail[:160]
                if not title:
                    continue
                severity = _normalize_severity(str(item.get("severity") or ""), _infer_risk_severity(f"{title} {detail}"))
                risks.append(
                    {
                        "title": title[:160],
                        "severity": severity,
                        "detail": detail or title,
                    }
                )

    return {
        "used_ai": True,
        "summary": summary,
        "decisions": decisions,
        "action_items": action_items,
        "risks": risks,
    }


def _history_file(ctx: PluginContext) -> Path:
    return ctx.data_dir / "history.json"


def _load_history(ctx: PluginContext) -> list[dict[str, Any]]:
    path = _history_file(ctx)
    with _LOCK:
        if not path.exists():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
        except Exception:
            return []


def _save_history(ctx: PluginContext, items: list[dict[str, Any]]) -> None:
    path = _history_file(ctx)
    with _LOCK:
        atomic_write_text(path, json.dumps(items, ensure_ascii=False, indent=2))


def _format_meeting_markdown(
    *,
    title: str,
    meeting_date: str,
    attendees: str,
    summary: str,
    decisions: list[str],
    action_items: list[dict[str, Any]],
    risks: list[dict[str, Any]],
) -> str:
    attendees_line = attendees.strip() or "未填写"
    summary_body = summary.strip() or "暂无摘要"

    if decisions:
        decision_lines = "\n".join(f"- {d}" for d in decisions)
    else:
        decision_lines = "- 暂无明确决议"

    if action_items:
        action_lines = "\n".join(
            f"- [ ] **[{it['priority']}] {it['title']}**"
            + (f" · 负责人：{it['owner']}" if it["owner"] else "")
            + (f" · 截止：{it['due_date']}" if it["due_date"] else "")
            for it in action_items
        )
    else:
        action_lines = "- 暂无行动项"

    if risks:
        risk_lines = "\n".join(
            f"- **[{rk['severity'].upper()}] {rk['title']}**"
            + (f"：{rk['detail']}" if rk["detail"] and rk["detail"] != rk["title"] else "")
            for rk in risks
        )
    else:
        risk_lines = "- 暂无风险与阻塞"

    return (
        f"# {title}\n\n"
        f"## 参会人\n\n"
        f"- **会议日期**：{meeting_date}\n"
        f"- **参会人**：{attendees_line}\n\n"
        f"## 会议摘要\n\n"
        f"{summary_body}\n\n"
        f"## 关键决策\n\n"
        f"{decision_lines}\n\n"
        f"## 行动项清单\n\n"
        f"{action_lines}\n\n"
        f"## 风险与阻塞\n\n"
        f"{risk_lines}\n"
    )


def register(ctx: PluginContext) -> None:
    """Register meeting-action-extractor FastAPI routes."""
    router = ctx.create_router()

    @router.get("/status")
    def get_status() -> dict[str, Any]:
        default_prio = _normalize_priority(str(ctx.config.get("default_priority", "P1")), "P1")
        return ok_response(
            {
                "ai_configured": ctx.llm.is_configured(),
                "ai_extract": bool(ctx.config.get("ai_extract", True)),
                "default_priority": default_prio,
            }
        )

    @router.post("/extract")
    def extract_meeting(body: ExtractRequest) -> dict[str, Any]:
        raw_text = body.raw_text.strip()
        if not raw_text:
            raise AppError("E-3001", "会议纪要原文不能为空", status_code=400)

        meeting_date = _validate_date_or_default(body.meeting_date, today_str(ctx.settings.tz))
        default_prio = _normalize_priority(str(ctx.config.get("default_priority", "P1")), "P1")
        want_ai = bool(ctx.config.get("ai_extract", True)) if body.use_ai is None else bool(body.use_ai)

        try:
            max_tok = max(0, int(ctx.config.get("ai_max_tokens", 0) or 0))
        except (TypeError, ValueError):
            max_tok = 0

        if want_ai and ctx.llm.is_configured():
            system_prompt = (
                "你是专业的会议纪要与行动项提取助手。请严格提取给定会议记录中的核心内容，"
                "不要遗漏或编造事实，并只返回合法的 JSON 对象（不要附加额外解释）：\n"
                "{\n"
                '  "summary": "简明扼要的会议摘要（支持 2-5 条 Markdown 要点）",\n'
                '  "decisions": ["关键决策1", "关键决策2"],\n'
                '  "action_items": [{"title": "行动项标题", "owner": "负责人（无则空串）", "due_date": "YYYY-MM-DD（无则空串）", "priority": "P0|P1|P2|P3"}],\n'
                '  "risks": [{"title": "风险或阻塞标题", "severity": "low|medium|high|critical", "detail": "具体现象与影响"}]\n'
                "}\n"
                f"如果未明确指定优先级，默认使用 {default_prio}；如果某类别没有内容，返回空数组 []。"
            )
            user_prompt = (
                f"会议标题：{body.title.strip() or '未命名会议'}\n"
                f"会议日期：{meeting_date}\n"
                f"参会人：{body.attendees.strip() or '未注明'}\n\n"
                f"原始会议纪要：\n{raw_text}"
            )
            llm_res = ctx.llm.chat(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.2,
                max_tokens=(None if max_tok <= 0 else max_tok),
                timeout=60.0,
            )
            if llm_res.get("available") and llm_res.get("content"):
                parsed = parse_json_object(str(llm_res["content"]))
                if parsed is not None:
                    normalized = _normalize_ai_payload(parsed, default_prio)
                    if (
                        normalized["summary"]
                        or normalized["decisions"]
                        or normalized["action_items"]
                        or normalized["risks"]
                    ):
                        return ok_response(normalized, message="已完成 AI 智能提取")

        offline = _extract_offline(
            raw_text,
            default_priority=default_prio,
            title=body.title.strip(),
            meeting_date=meeting_date,
            attendees=body.attendees.strip(),
        )
        return ok_response(offline, message="已完成本地规则提取")

    @router.post("/commit", status_code=201)
    def commit_meeting(body: CommitRequest) -> dict[str, Any]:
        meeting_date = _validate_date_or_default(body.meeting_date, today_str(ctx.settings.tz))
        clean_title = body.title.strip() or f"会议纪要 {meeting_date}"
        clean_project_id = (body.project_id or "").strip() or None
        if clean_project_id:
            ctx.projects.get_project(clean_project_id)

        clean_decisions = [str(d).strip() for d in body.decisions if str(d).strip()]

        validated_actions: list[dict[str, Any]] = []
        for idx, item in enumerate(body.action_items, start=1):
            item_title = (item.title or "").strip()
            prio_raw = (item.priority or "").strip().upper()
            if prio_raw not in _VALID_PRIORITIES:
                raise AppError(
                    "E-3001",
                    f"第 {idx} 条行动项优先级不合法（仅支持 P0/P1/P2/P3）",
                    status_code=400,
                    detail=item.priority,
                )
            due_date = _validate_optional_due_date(item.due_date)
            if not item_title:
                continue
            validated_actions.append(
                {
                    "title": item_title[:200],
                    "owner": (item.owner or "").strip(),
                    "due_date": due_date,
                    "priority": prio_raw,
                }
            )

        validated_risks: list[dict[str, str]] = []
        for idx, item in enumerate(body.risks, start=1):
            risk_title = (item.title or "").strip()
            sev_raw = (item.severity or "").strip().lower()
            if sev_raw not in _VALID_SEVERITIES:
                raise AppError(
                    "E-3001",
                    f"第 {idx} 条风险严重程度不合法（仅支持 low/medium/high/critical）",
                    status_code=400,
                    detail=item.severity,
                )
            if not risk_title:
                continue
            validated_risks.append(
                {
                    "title": risk_title[:200],
                    "severity": sev_raw,
                    "detail": (item.detail or "").strip() or risk_title,
                }
            )

        if not (body.save_record or body.create_tasks or body.create_problems):
            raise AppError("E-3001", "请至少选择一项落库目标（会议记录 / 任务 / 风险问题）", status_code=400)

        markdown_note = _format_meeting_markdown(
            title=clean_title,
            meeting_date=meeting_date,
            attendees=body.attendees.strip(),
            summary=body.summary,
            decisions=clean_decisions,
            action_items=validated_actions,
            risks=validated_risks,
        )

        created_record: dict[str, Any] | None = None
        if body.save_record:
            created_record = ctx.records.create_record(
                RecordCreate(
                    title=clean_title,
                    content=markdown_note,
                    type="meeting",
                    record_date=meeting_date,
                    project_id=clean_project_id,
                    tags=["meeting", "action-items"],
                )
            )

        created_tasks: list[dict[str, Any]] = []
        if body.create_tasks:
            for act in validated_actions:
                desc_parts = [f"来源会议：{clean_title}（{meeting_date}）"]
                if act["owner"]:
                    desc_parts.append(f"负责人：{act['owner']}")
                if body.attendees.strip():
                    desc_parts.append(f"参会人：{body.attendees.strip()}")
                task = ctx.tasks.create_task(
                    TaskCreate(
                        title=act["title"],
                        description=" | ".join(desc_parts),
                        project_id=clean_project_id,
                        priority=act["priority"],
                        due_date=act["due_date"],
                    )
                )
                created_tasks.append(
                    {
                        "id": task["id"],
                        "title": task["title"],
                        "priority": task["priority"],
                        "due_date": task.get("due_date"),
                    }
                )

        created_problems: list[dict[str, Any]] = []
        if body.create_problems:
            for rk in validated_risks:
                phenomenon = f"{rk['detail']}\n\n来源会议：{clean_title}（{meeting_date}）"
                prob = ctx.problems.create_problem(
                    ProblemCreate(
                        title=rk["title"],
                        phenomenon=phenomenon,
                        severity=rk["severity"],
                        project_id=clean_project_id,
                    )
                )
                created_problems.append(
                    {
                        "id": prob["id"],
                        "title": prob["title"],
                        "severity": prob["severity"],
                    }
                )

        entry_id = str(uuid.uuid4())
        history_entry = {
            "entry_id": entry_id,
            "title": clean_title,
            "meeting_date": meeting_date,
            "attendees": body.attendees.strip(),
            "project_id": clean_project_id,
            "record_id": created_record["id"] if created_record else None,
            "decisions_count": len(clean_decisions),
            "tasks_created": len(created_tasks),
            "problems_created": len(created_problems),
            "task_ids": [t["id"] for t in created_tasks],
            "problem_ids": [p["id"] for p in created_problems],
            "summary_preview": body.summary.strip()[:240],
            "markdown_preview": markdown_note,
            "created_at": now_iso(ctx.settings.tz),
        }

        with _LOCK:
            items = _load_history(ctx)
            items.insert(0, history_entry)
            _save_history(ctx, items)

        return ok_response(
            {
                "entry_id": entry_id,
                "record": created_record,
                "record_id": created_record["id"] if created_record else None,
                "tasks": created_tasks,
                "problems": created_problems,
                "markdown": markdown_note,
                "history_entry": history_entry,
            },
            message="会议纪要与行动项已成功落库",
        )

    @router.get("/history")
    def list_history(
        page: int = Query(1, ge=1),
        page_size: int = Query(10, ge=1, le=100),
        q: str = Query(default=""),
    ) -> dict[str, Any]:
        with _LOCK:
            raw_items = _load_history(ctx)
            with_record = [it for it in raw_items if str(it.get("record_id") or "").strip()]
            active_rec_items, kept_rec_items = ctx.filter_active_history(
                with_record,
                id_key="record_id",
                default_target="record",
            )
            active_rec_ids = {it.get("entry_id") for it in active_rec_items}
            kept_rec_ids = {it.get("entry_id") for it in kept_rec_items}

            if len(kept_rec_items) != len(with_record):
                pruned = [
                    it
                    for it in raw_items
                    if not str(it.get("record_id") or "").strip() or it.get("entry_id") in kept_rec_ids
                ]
                _save_history(ctx, pruned)

            active_items = [
                it
                for it in raw_items
                if not str(it.get("record_id") or "").strip() or it.get("entry_id") in active_rec_ids
            ]

        kw = q.strip().lower()
        if kw:
            active_items = [
                it
                for it in active_items
                if kw in str(it.get("title") or "").lower()
                or kw in str(it.get("attendees") or "").lower()
                or kw in str(it.get("meeting_date") or "").lower()
                or kw in str(it.get("summary_preview") or "").lower()
            ]

        total = len(active_items)
        start = (page - 1) * page_size
        page_items = active_items[start : start + page_size]
        return ok_response(paginated_data(page_items, total, page, page_size))

    @router.patch("/history/{entry_id}")
    def update_history(entry_id: str, body: HistoryPatchRequest) -> dict[str, Any]:
        clean_id = (entry_id or "").strip()
        if not clean_id or "/" in clean_id or "\\" in clean_id or ".." in clean_id:
            raise AppError("E-3001", "非法的历史记录 ID", status_code=400)

        with _LOCK:
            items = _load_history(ctx)
            target = next((it for it in items if it.get("entry_id") == clean_id), None)
            if target is None:
                raise AppError("E-2001", "提取历史记录不存在", status_code=404, detail=clean_id)

            if body.title is not None:
                new_title = body.title.strip()
                if not new_title:
                    raise AppError("E-3001", "会议标题不能为空", status_code=400)
                target["title"] = new_title[:200]
            if body.meeting_date is not None:
                md = body.meeting_date.strip()
                if md:
                    target["meeting_date"] = _validate_date_or_default(md, target.get("meeting_date") or today_str(ctx.settings.tz))
            if body.attendees is not None:
                target["attendees"] = body.attendees.strip()
            if body.summary_preview is not None:
                target["summary_preview"] = body.summary_preview.strip()[:240]

            _save_history(ctx, items)

        return ok_response(target, message="已更新历史记录")

    @router.post("/history/batch")
    def batch_history(body: HistoryBatchRequest) -> dict[str, Any]:
        req_ids = [eid.strip() for eid in body.entry_ids if eid and eid.strip()]
        if not req_ids:
            raise AppError("E-3001", "请至少选择一条历史记录", status_code=400)
        for eid in req_ids:
            if "/" in eid or "\\" in eid or ".." in eid:
                raise AppError("E-3001", "包含非法的历史记录 ID", status_code=400)

        target_set = set(req_ids)
        with _LOCK:
            items = _load_history(ctx)
            removed_ids = [it.get("entry_id") for it in items if it.get("entry_id") in target_set]
            kept = [it for it in items if it.get("entry_id") not in target_set]
            _save_history(ctx, kept)

        return ok_response(
            {"deleted_count": len(removed_ids), "entry_ids": removed_ids},
            message=f"已批量删除 {len(removed_ids)} 条历史记录",
        )

    @router.delete("/history/{entry_id}")
    def delete_history(entry_id: str) -> dict[str, Any]:
        clean_id = (entry_id or "").strip()
        if not clean_id or "/" in clean_id or "\\" in clean_id or ".." in clean_id:
            raise AppError("E-3001", "非法的历史记录 ID", status_code=400)

        with _LOCK:
            items = _load_history(ctx)
            filtered = [it for it in items if it.get("entry_id") != clean_id]
            if len(filtered) == len(items):
                raise AppError("E-2001", "提取历史记录不存在", status_code=404, detail=clean_id)
            _save_history(ctx, filtered)

        return ok_response({"entry_id": clean_id, "deleted": True}, message="已删除历史记录")

    ctx.include_router(router)
