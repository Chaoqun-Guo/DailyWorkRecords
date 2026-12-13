"""Secret Redactor plugin: detect and redact secrets, internal IPs, and PII."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from fastapi import Query
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.repositories.markdown_repo import MarkdownRepo
from app.schemas.common import ok_response
from app.schemas.knowledge import KnowledgeUpdate
from app.schemas.record import RecordUpdate
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso

_DATA_LOCK = threading.RLock()
_SEVERITY_RANK = {"critical": 3, "high": 2, "medium": 1}
_SAFE_ENTITY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_ASSIGNMENT_SPLIT_RE = re.compile(
    r"^((?:api_key|apikey|secret_key|access_token|password|passwd|auth_token)\s*[:=]\s*['\"]?)(.+?)(['\"]?)$",
    re.IGNORECASE,
)
_BEARER_SPLIT_RE = re.compile(r"^(Bearer\s+)(.+)$", re.IGNORECASE)


@dataclass(frozen=True)
class DetectionRule:
    rule_id: str
    rule_name: str
    severity: str
    pattern: re.Pattern[str]
    placeholder: str
    validate_fn: str = ""


_BUILTIN_RULES: tuple[DetectionRule, ...] = (
    DetectionRule(
        rule_id="pem_private_key",
        rule_name="PEM Private Key",
        severity="critical",
        pattern=re.compile(
            r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"
            r"(?:[\s\S]{0,8192}?-----END (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----)?"
        ),
        placeholder="[REDACTED:PRIVATE_KEY]",
    ),
    DetectionRule(
        rule_id="openai_deepseek_key",
        rule_name="OpenAI/DeepSeek API Key",
        severity="critical",
        pattern=re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
        placeholder="[REDACTED:API_KEY]",
    ),
    DetectionRule(
        rule_id="aws_access_key",
        rule_name="AWS Access Key",
        severity="critical",
        pattern=re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        placeholder="[REDACTED:AWS_ACCESS_KEY]",
    ),
    DetectionRule(
        rule_id="github_token",
        rule_name="GitHub Token",
        severity="critical",
        pattern=re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}\b"),
        placeholder="[REDACTED:GITHUB_TOKEN]",
    ),
    DetectionRule(
        rule_id="db_uri_password",
        rule_name="Database URI with Password",
        severity="critical",
        pattern=re.compile(
            r"\b(?:postgres|postgresql|mysql|mongodb|redis)://[^:\s/]+:[^@\s]{3,}@[^\s/]+"
        ),
        placeholder="[REDACTED:DB_URI]",
    ),
    DetectionRule(
        rule_id="jwt_token",
        rule_name="JWT Token",
        severity="high",
        pattern=re.compile(
            r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
        ),
        placeholder="[REDACTED:JWT_TOKEN]",
    ),
    DetectionRule(
        rule_id="generic_secret_assignment",
        rule_name="Bearer / Generic Secret Assignment",
        severity="high",
        pattern=re.compile(
            r"(?:\b(?:api_key|apikey|secret_key|access_token|password|passwd|auth_token)"
            r"\s*[:=]\s*['\"]?[A-Za-z0-9_\-./+=]{8,}['\"]?|\bBearer\s+[A-Za-z0-9_\-./+=]{16,})",
            re.IGNORECASE,
        ),
        placeholder="[REDACTED:SECRET]",
    ),
)

_INTERNAL_NET_RULES: tuple[DetectionRule, ...] = (
    DetectionRule(
        rule_id="private_ipv4",
        rule_name="Private IPv4",
        severity="medium",
        pattern=re.compile(
            r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
            r"192\.168\.\d{1,3}\.\d{1,3}|"
            r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"
        ),
        placeholder="[REDACTED:PRIVATE_IP]",
        validate_fn="ipv4",
    ),
)

_PII_RULES: tuple[DetectionRule, ...] = (
    DetectionRule(
        rule_id="cn_id_card",
        rule_name="CN ID Card",
        severity="high",
        pattern=re.compile(
            r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
        ),
        placeholder="[REDACTED:CN_ID_CARD]",
    ),
    DetectionRule(
        rule_id="cn_mobile",
        rule_name="CN Mobile",
        severity="medium",
        pattern=re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
        placeholder="[REDACTED:CN_MOBILE]",
    ),
    DetectionRule(
        rule_id="email_address",
        rule_name="Email Address",
        severity="medium",
        pattern=re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        placeholder="[REDACTED:EMAIL]",
    ),
)


class TextCheckRequest(BaseModel):
    text: str = Field(..., min_length=1)
    mask_style: Literal["placeholder", "stars"] = "placeholder"
    scan_pii: bool | None = None
    scan_internal_net: bool | None = None
    custom_prefixes: str | None = None


class RedactEntityRequest(BaseModel):
    entity_type: Literal["record", "knowledge"]
    entity_id: str = Field(..., min_length=1, max_length=128)
    mask_style: Literal["placeholder", "stars"] = "placeholder"
    scan_pii: bool | None = None
    scan_internal_net: bool | None = None
    custom_prefixes: str | None = None


def _is_valid_ipv4(ip_str: str) -> bool:
    parts = ip_str.split(".")
    if len(parts) != 4:
        return False
    for p in parts:
        try:
            num = int(p)
        except ValueError:
            return False
        if num < 0 or num > 255:
            return False
    return True


def _parse_custom_prefixes(raw: str) -> list[str]:
    if not raw or not raw.strip():
        return []
    tokens = re.split(r"[,;\n\r\t ]+", raw.strip())
    seen: set[str] = set()
    prefixes: list[str] = []
    for tok in tokens:
        p = tok.strip()
        if not p or p in seen:
            continue
        seen.add(p)
        prefixes.append(p)
    return prefixes


def _build_rules(
    *,
    scan_pii: bool,
    scan_internal_net: bool,
    custom_prefixes: str,
) -> list[DetectionRule]:
    rules: list[DetectionRule] = list(_BUILTIN_RULES)
    if scan_internal_net:
        rules.extend(_INTERNAL_NET_RULES)
    if scan_pii:
        rules.extend(_PII_RULES)
    for idx, prefix in enumerate(_parse_custom_prefixes(custom_prefixes), start=1):
        rules.append(
            DetectionRule(
                rule_id=f"custom_prefix_{idx}",
                rule_name=f"Custom Prefix ({prefix})",
                severity="high",
                pattern=re.compile(re.escape(prefix) + r"[A-Za-z0-9_\-]{6,}"),
                placeholder="[REDACTED:CUSTOM_SECRET]",
            )
        )
    return rules


def mask_value(val: str, rule_id: str = "") -> str:
    """Mask secret material so raw secrets are never exposed in responses or logs."""
    raw = (val or "").strip()
    if not raw:
        return "[****]"
    if rule_id == "pem_private_key" or "PRIVATE KEY" in raw:
        return "[****]"

    if rule_id == "generic_secret_assignment":
        m_assign = _ASSIGNMENT_SPLIT_RE.match(raw)
        if m_assign:
            prefix, secret_part, suffix = m_assign.groups()
            return f"{prefix}{mask_value(secret_part)}{suffix}"
        m_bearer = _BEARER_SPLIT_RE.match(raw)
        if m_bearer:
            prefix, token_part = m_bearer.groups()
            return f"{prefix}{mask_value(token_part)}"

    if "://" in raw and "@" in raw:
        scheme, rest = raw.split("://", 1)
        host_part = rest.split("@", 1)[1]
        host_preview = f"{host_part[:4]}****" if len(host_part) > 4 else "****"
        return f"{scheme}://[****]@{host_preview}"

    if "@" in raw and rule_id in ("", "email_address"):
        local, domain = raw.split("@", 1)
        l_head = local[:2] if len(local) > 2 else local[:1]
        d_head = domain[:1] if domain else ""
        return f"{l_head}****@{d_head}****"

    if len(raw) <= 6:
        return "[****]"
    if len(raw) <= 10:
        return f"{raw[:2]}****{raw[-2:]}"
    return f"{raw[:4]}****{raw[-4:]}"


def _replacement_for_match(
    matched_text: str,
    rule: DetectionRule,
    mask_style: Literal["placeholder", "stars"],
) -> str:
    if mask_style == "stars":
        return mask_value(matched_text, rule.rule_id)

    if rule.rule_id == "generic_secret_assignment":
        m_assign = _ASSIGNMENT_SPLIT_RE.match(matched_text)
        if m_assign:
            prefix, _, suffix = m_assign.groups()
            return f"{prefix}{rule.placeholder}{suffix}"
        m_bearer = _BEARER_SPLIT_RE.match(matched_text)
        if m_bearer:
            prefix, _ = m_bearer.groups()
            return f"{prefix}{rule.placeholder}"

    return rule.placeholder


@dataclass
class _SpanMatch:
    start: int
    end: int
    rule: DetectionRule
    matched_text: str


def _detect_spans(text: str, rules: list[DetectionRule]) -> list[_SpanMatch]:
    if not text:
        return []
    candidates: list[_SpanMatch] = []
    for rule in rules:
        for m in rule.pattern.finditer(text):
            matched_text = m.group(0)
            if rule.validate_fn == "ipv4" and not _is_valid_ipv4(matched_text):
                continue
            candidates.append(
                _SpanMatch(
                    start=m.start(),
                    end=m.end(),
                    rule=rule,
                    matched_text=matched_text,
                )
            )

    if not candidates:
        return []

    # Resolve overlapping spans: prefer higher severity, then longer match, then earlier offset.
    candidates.sort(
        key=lambda c: (
            -_SEVERITY_RANK.get(c.rule.severity, 0),
            -(c.end - c.start),
            c.start,
        )
    )
    accepted: list[_SpanMatch] = []
    for cand in candidates:
        overlaps = any(
            not (cand.end <= ex.start or cand.start >= ex.end) for ex in accepted
        )
        if not overlaps:
            accepted.append(cand)

    accepted.sort(key=lambda c: c.start)
    return accepted


def _build_safe_snippet(
    text: str,
    target_match: _SpanMatch,
    all_matches: list[_SpanMatch],
) -> tuple[int, str]:
    """Return (1-based line number, masked line snippet) with ALL secrets on that line masked."""
    line_num = text.count("\n", 0, target_match.start) + 1
    line_start = text.rfind("\n", 0, target_match.start) + 1
    line_end = text.find("\n", target_match.start)
    if line_end == -1:
        line_end = len(text)

    # Mask every detected span intersecting this line so adjacent secrets never leak.
    line_parts: list[str] = []
    cursor = line_start
    target_masked_offset = 0
    for sp in all_matches:
        if sp.end <= line_start or sp.start >= line_end:
            continue
        seg_start = max(sp.start, line_start)
        seg_end = min(sp.end, line_end)
        if seg_start > cursor:
            line_parts.append(text[cursor:seg_start])
        if sp is target_match:
            target_masked_offset = sum(len(p) for p in line_parts)
        masked = mask_value(sp.matched_text, sp.rule.rule_id)
        line_parts.append(masked)
        cursor = seg_end
    if cursor < line_end:
        line_parts.append(text[cursor:line_end])

    safe_line = "".join(line_parts).strip("\r")
    if len(safe_line) > 160:
        win_start = max(0, target_masked_offset - 60)
        win_end = min(len(safe_line), win_start + 160)
        prefix = "…" if win_start > 0 else ""
        suffix = "…" if win_end < len(safe_line) else ""
        safe_line = f"{prefix}{safe_line[win_start:win_end]}{suffix}"
    return line_num, safe_line


def scan_and_redact_text(
    text: str,
    rules: list[DetectionRule],
    *,
    mask_style: Literal["placeholder", "stars"] = "placeholder",
    compute_redacted: bool = True,
) -> tuple[list[dict[str, Any]], str]:
    """Detect sensitive spans, build masked findings, and optionally produce redacted text."""
    spans = _detect_spans(text, rules)
    if not spans:
        return [], text

    findings: list[dict[str, Any]] = []
    out_parts: list[str] = []
    cursor = 0

    for idx, sp in enumerate(spans):
        line_num, snippet = _build_safe_snippet(text, sp, spans)
        masked_preview = mask_value(sp.matched_text, sp.rule.rule_id)
        findings.append(
            {
                "index": idx,
                "line": line_num,
                "rule_id": sp.rule.rule_id,
                "rule_name": sp.rule.rule_name,
                "severity": sp.rule.severity,
                "masked_value": masked_preview,
                "snippet": snippet,
            }
        )
        if compute_redacted:
            if sp.start > cursor:
                out_parts.append(text[cursor:sp.start])
            out_parts.append(_replacement_for_match(sp.matched_text, sp.rule, mask_style))
            cursor = sp.end

    if compute_redacted:
        if cursor < len(text):
            out_parts.append(text[cursor:])
        redacted_text = "".join(out_parts)
    else:
        redacted_text = text

    return findings, redacted_text


def _entity_href(entity_type: str, entity_id: str) -> str:
    if entity_type == "record":
        return f"#/notes/{entity_id}"
    if entity_type == "knowledge":
        return f"#/knowledge/{entity_id}"
    if entity_type == "problem":
        return f"#/problems/{entity_id}"
    return "#/"


def _resolve_scan_options(
    ctx: PluginContext,
    scan_pii: bool | None,
    scan_internal_net: bool | None,
    custom_prefixes: str | None,
) -> tuple[bool, bool, str]:
    cfg = ctx.config.get_all(include_secrets=False)
    eff_pii = bool(cfg.get("scan_pii", True)) if scan_pii is None else bool(scan_pii)
    eff_net = (
        bool(cfg.get("scan_internal_net", True))
        if scan_internal_net is None
        else bool(scan_internal_net)
    )
    eff_prefixes = (
        str(cfg.get("custom_prefixes") or "")
        if custom_prefixes is None
        else str(custom_prefixes or "")
    )
    return eff_pii, eff_net, eff_prefixes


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


def _append_history(ctx: PluginContext, entry: dict[str, Any]) -> None:
    with _DATA_LOCK:
        items = _load_history_unlocked(ctx)
        items.insert(0, entry)
        _save_history_unlocked(ctx, items)


def _get_active_history(ctx: PluginContext) -> list[dict[str, Any]]:
    with _DATA_LOCK:
        items = _load_history_unlocked(ctx)
        active_items, persist_kept = ctx.filter_active_history(
            items,
            id_key="entity_id",
            target_key="entity_type",
        )
        if len(persist_kept) != len(items):
            _save_history_unlocked(ctx, persist_kept)
        return active_items


def _validate_entity_id(entity_id: str) -> str:
    clean = (entity_id or "").strip()
    if not clean or not _SAFE_ENTITY_ID_RE.match(clean):
        raise AppError("E-3001", "非法的实体 ID 格式", status_code=400)
    return clean


def _paginate_list(items: list[Any], page: int, page_size: int) -> tuple[list[Any], int, int]:
    total = len(items)
    total_pages = max(1, (total + page_size - 1) // page_size)
    offset = (page - 1) * page_size
    return items[offset : offset + page_size], total, total_pages


def _run_vault_secret_scan(
    ctx: PluginContext,
    *,
    entity_type: str,
    rules: list[DetectionRule],
) -> tuple[int, list[dict[str, Any]]]:
    """Scan active records, knowledge articles, and problems without exposing raw secrets."""
    scanned_entities = 0
    all_findings: list[dict[str, Any]] = []
    md_repo = MarkdownRepo(ctx.settings.root_path)

    # Trigger permission checks via PluginContext service properties before DB access.
    if entity_type in ("all", "record"):
        _ = ctx.records
    if entity_type in ("all", "knowledge"):
        _ = ctx.knowledge
    if entity_type in ("all", "problem"):
        _ = ctx.problems

    def _collect_field_findings(
        *,
        etype: str,
        eid: str,
        etitle: str,
        esubtype: str,
        field_name: str,
        text: str,
        can_auto_redact: bool,
    ) -> None:
        if not text:
            return
        found, _ = scan_and_redact_text(text, rules, compute_redacted=False)
        for item in found:
            fid_seed = f"{etype}:{eid}:{field_name}:{item['line']}:{item['index']}:{item['rule_id']}"
            finding_id = hashlib.sha1(fid_seed.encode("utf-8")).hexdigest()[:16]
            all_findings.append(
                {
                    "finding_id": finding_id,
                    "entity_type": etype,
                    "entity_id": eid,
                    "entity_title": etitle,
                    "entity_subtype": esubtype,
                    "href": _entity_href(etype, eid),
                    "can_auto_redact": can_auto_redact,
                    "field": field_name,
                    "line": item["line"] if field_name != "title" else 0,
                    "rule_id": item["rule_id"],
                    "rule_name": item["rule_name"],
                    "severity": item["severity"],
                    "masked_value": item["masked_value"],
                    "snippet": item["snippet"],
                }
            )

    with ctx.db.read_conn() as conn:
        if entity_type in ("all", "record"):
            rec_rows = conn.execute(
                """
                SELECT id, title, type, record_date, file_path
                FROM records
                WHERE is_deleted = 0
                ORDER BY updated_at DESC
                """
            ).fetchall()
            for r in rec_rows:
                scanned_entities += 1
                title = (r["title"] or "").strip() or f"工作记录 ({r['record_date'] or ''})"
                try:
                    _, body = md_repo.read_entity(r["file_path"])
                except AppError:
                    body = ""
                _collect_field_findings(
                    etype="record",
                    eid=str(r["id"]),
                    etitle=title,
                    esubtype=str(r["type"] or "note"),
                    field_name="title",
                    text=r["title"] or "",
                    can_auto_redact=True,
                )
                _collect_field_findings(
                    etype="record",
                    eid=str(r["id"]),
                    etitle=title,
                    esubtype=str(r["type"] or "note"),
                    field_name="content",
                    text=body,
                    can_auto_redact=True,
                )

        if entity_type in ("all", "knowledge"):
            kn_rows = conn.execute(
                """
                SELECT id, title, type, file_path
                FROM knowledge_articles
                WHERE is_deleted = 0
                ORDER BY updated_at DESC
                """
            ).fetchall()
            for r in kn_rows:
                scanned_entities += 1
                title = (r["title"] or "").strip() or "未命名知识文档"
                try:
                    _, body = md_repo.read_entity(r["file_path"])
                except AppError:
                    body = ""
                _collect_field_findings(
                    etype="knowledge",
                    eid=str(r["id"]),
                    etitle=title,
                    esubtype=str(r["type"] or "article"),
                    field_name="title",
                    text=r["title"] or "",
                    can_auto_redact=True,
                )
                _collect_field_findings(
                    etype="knowledge",
                    eid=str(r["id"]),
                    etitle=title,
                    esubtype=str(r["type"] or "article"),
                    field_name="content",
                    text=body,
                    can_auto_redact=True,
                )

        if entity_type in ("all", "problem"):
            pb_rows = conn.execute(
                """
                SELECT id, title, phenomenon, root_cause, solution, severity
                FROM problems
                WHERE is_deleted = 0
                ORDER BY updated_at DESC
                """
            ).fetchall()
            for r in pb_rows:
                scanned_entities += 1
                title = (r["title"] or "").strip() or "未命名问题单"
                for fname in ("title", "phenomenon", "root_cause", "solution"):
                    _collect_field_findings(
                        etype="problem",
                        eid=str(r["id"]),
                        etitle=title,
                        esubtype=str(r["severity"] or "medium"),
                        field_name=fname,
                        text=r[fname] or "",
                        can_auto_redact=False,
                    )

    all_findings.sort(
        key=lambda f: (
            -_SEVERITY_RANK.get(f["severity"], 0),
            f["entity_type"],
            f["entity_id"],
            f["line"],
        )
    )
    return scanned_entities, all_findings


def register(ctx: PluginContext) -> None:
    """Register secret-redactor API endpoints."""
    router = ctx.create_router()

    @router.get("/scan")
    def scan_vault(
        severity: Literal["all", "critical", "high", "medium"] = Query("all"),
        entity_type: Literal["all", "record", "knowledge", "problem"] = Query("all"),
        q: str = Query(""),
        page: int = Query(1, ge=1),
        page_size: int = Query(15, ge=1, le=200),
        scan_pii: bool | None = Query(None),
        scan_internal_net: bool | None = Query(None),
        custom_prefixes: str | None = Query(None),
    ) -> dict[str, Any]:
        eff_pii, eff_net, eff_prefixes = _resolve_scan_options(
            ctx, scan_pii, scan_internal_net, custom_prefixes
        )
        rules = _build_rules(
            scan_pii=eff_pii,
            scan_internal_net=eff_net,
            custom_prefixes=eff_prefixes,
        )
        scanned_entities, all_findings = _run_vault_secret_scan(
            ctx,
            entity_type=entity_type,
            rules=rules,
        )

        critical_count = sum(1 for f in all_findings if f["severity"] == "critical")
        high_count = sum(1 for f in all_findings if f["severity"] == "high")
        medium_count = sum(1 for f in all_findings if f["severity"] == "medium")

        filtered = (
            all_findings
            if severity == "all"
            else [f for f in all_findings if f["severity"] == severity]
        )
        kw = q.strip().lower()
        if kw:
            filtered = [
                f for f in filtered
                if kw in str(f.get("entity_title") or "").lower()
                or kw in str(f.get("rule_name") or "").lower()
                or kw in str(f.get("masked_value") or "").lower()
                or kw in str(f.get("snippet") or "").lower()
            ]
        paged_items, total, total_pages = _paginate_list(filtered, page, page_size)

        return ok_response({
            "summary": {
                "scanned_entities": scanned_entities,
                "findings_count": len(all_findings),
                "critical_count": critical_count,
                "high_count": high_count,
                "medium_count": medium_count,
            },
            "items": paged_items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "config": {
                "scan_pii": eff_pii,
                "scan_internal_net": eff_net,
                "custom_prefixes": eff_prefixes,
            },
        })

    @router.post("/text-check")
    def check_text(body: TextCheckRequest) -> dict[str, Any]:
        eff_pii, eff_net, eff_prefixes = _resolve_scan_options(
            ctx, body.scan_pii, body.scan_internal_net, body.custom_prefixes
        )
        rules = _build_rules(
            scan_pii=eff_pii,
            scan_internal_net=eff_net,
            custom_prefixes=eff_prefixes,
        )
        findings, redacted_text = scan_and_redact_text(
            body.text,
            rules,
            mask_style=body.mask_style,
            compute_redacted=True,
        )
        return ok_response({
            "findings_count": len(findings),
            "findings": findings,
            "redacted_text": redacted_text,
        })

    @router.post("/redact-entity")
    def redact_entity(body: RedactEntityRequest) -> dict[str, Any]:
        entity_id = _validate_entity_id(body.entity_id)
        eff_pii, eff_net, eff_prefixes = _resolve_scan_options(
            ctx, body.scan_pii, body.scan_internal_net, body.custom_prefixes
        )
        rules = _build_rules(
            scan_pii=eff_pii,
            scan_internal_net=eff_net,
            custom_prefixes=eff_prefixes,
        )

        if body.entity_type == "record":
            entity = ctx.records.get_record(entity_id)
            orig_title = entity.get("title") or ""
            orig_content = entity.get("content") or ""
            title_findings, new_title = scan_and_redact_text(
                orig_title, rules, mask_style=body.mask_style, compute_redacted=True
            )
            content_findings, new_content = scan_and_redact_text(
                orig_content, rules, mask_style=body.mask_style, compute_redacted=True
            )
            all_findings = title_findings + content_findings
            if not all_findings:
                return ok_response({
                    "updated": False,
                    "redacted_count": 0,
                    "entity_type": body.entity_type,
                    "entity_id": entity_id,
                })
            upd = RecordUpdate(
                title=new_title if new_title != orig_title else None,
                content=new_content if new_content != orig_content else None,
            )
            ctx.records.update_record(entity_id, upd)
            display_title = (
                new_title.strip()
                or f"工作记录 ({entity.get('record_date') or ''})"
            )
        else:
            entity = ctx.knowledge.get_article(entity_id)
            orig_title = entity.get("title") or ""
            orig_content = entity.get("content") or ""
            title_findings, new_title = scan_and_redact_text(
                orig_title, rules, mask_style=body.mask_style, compute_redacted=True
            )
            content_findings, new_content = scan_and_redact_text(
                orig_content, rules, mask_style=body.mask_style, compute_redacted=True
            )
            all_findings = title_findings + content_findings
            if not all_findings:
                return ok_response({
                    "updated": False,
                    "redacted_count": 0,
                    "entity_type": body.entity_type,
                    "entity_id": entity_id,
                })
            safe_title = new_title.strip() if new_title != orig_title and new_title.strip() else None
            upd_kn = KnowledgeUpdate(
                title=safe_title,
                content=new_content if new_content != orig_content else None,
            )
            ctx.knowledge.update_article(entity_id, upd_kn)
            display_title = safe_title or orig_title or "未命名知识文档"

        rules_matched = sorted({f["rule_name"] for f in all_findings})
        max_rank = max(_SEVERITY_RANK.get(f["severity"], 1) for f in all_findings)
        max_severity = next(
            (k for k, v in _SEVERITY_RANK.items() if v == max_rank),
            "medium",
        )
        _append_history(
            ctx,
            {
                "id": str(uuid.uuid4()),
                "entity_type": body.entity_type,
                "entity_id": entity_id,
                "entity_title": display_title,
                "mask_style": body.mask_style,
                "redacted_count": len(all_findings),
                "rules_matched": rules_matched,
                "max_severity": max_severity,
                "href": _entity_href(body.entity_type, entity_id),
                "redacted_at": now_iso(ctx.settings.tz),
            },
        )
        return ok_response({
            "updated": True,
            "redacted_count": len(all_findings),
            "entity_type": body.entity_type,
            "entity_id": entity_id,
        })

    @router.get("/history")
    def list_history(
        q: str = Query(""),
        page: int = Query(1, ge=1),
        page_size: int = Query(15, ge=1, le=100),
    ) -> dict[str, Any]:
        active_items = _get_active_history(ctx)
        kw = q.strip().lower()
        if kw:
            active_items = [
                it for it in active_items
                if kw in str(it.get("entity_title") or "").lower()
                or any(kw in str(r).lower() for r in (it.get("rules_matched") or []))
            ]
        paged, total, total_pages = _paginate_list(active_items, page, page_size)
        return ok_response({
            "items": paged,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        })

    @router.delete("/history")
    def clear_history() -> dict[str, Any]:
        with _DATA_LOCK:
            items = _load_history_unlocked(ctx)
            count = len(items)
            _save_history_unlocked(ctx, [])
        return ok_response({"cleared": count})

    ctx.include_router(router)
