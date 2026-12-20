"""iCalendar agenda & ICS subscription feed plugin."""

from __future__ import annotations

import ipaddress
import json
import re
import secrets
import socket
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from fastapi import APIRouter, File, Form, Query, Response, UploadFile
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.record import RecordCreate
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import get_tz, now_iso, parse_date, today_str

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ICS_UNESCAPE_RE = re.compile(r"\\([\\,;nN])")
MAX_ICS_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
FETCH_TIMEOUT = 15.0


class SaveAgendaNoteRequest(BaseModel):
    date: str | None = None
    title: str = ""
    include_external: bool = True
    include_internal: bool = True
    extra_notes: str = ""
    tags: list[str] = Field(default_factory=lambda: ["日程对齐", "会议纪要"])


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
    """Validate http/https URL and verify DNS resolves strictly to public IP addresses."""
    url = (raw_url or "").strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise AppError("E-3001", "请输入合法的 http/https 日历订阅链接", status_code=400)

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname or hostname == "localhost" or hostname.endswith((".local", ".internal")):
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
        raise AppError("E-5001", f"无法解析目标域名: {hostname}", status_code=400) from exc

    if not infos:
        raise AppError("E-5001", f"目标域名无可用解析地址: {hostname}", status_code=400)

    for info in infos:
        ip_str = info[4][0]
        if _is_forbidden_ip(ip_str):
            raise AppError("E-4003", "出于安全限制，目标域名解析为内网或保留 IP", status_code=400, detail=ip_str)

    return url


def fetch_ics_safely(ctx: PluginContext, raw_url: str) -> str:
    """Fetch remote .ics text with redirect-level SSRF checks and 2MB size cap."""
    current_url = validate_public_http_url(raw_url)
    headers = {
        "User-Agent": "WorklogICalAgenda/1.0",
        "Accept": "text/calendar, text/plain;q=0.9, */*;q=0.5",
    }

    with ctx.http.client(timeout=FETCH_TIMEOUT) as client:
        for _hop in range(MAX_REDIRECTS + 1):
            try:
                with client.stream("GET", current_url, headers=headers) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("location", "")
                        if not loc:
                            raise AppError("E-5001", "ICS 订阅重定向目标为空", status_code=502)
                        current_url = validate_public_http_url(urllib.parse.urljoin(current_url, loc))
                        continue

                    if resp.status_code in (401, 403):
                        raise AppError(
                            "E-4002",
                            f"外部日历源拒绝访问 (HTTP {resp.status_code})",
                            status_code=422,
                        )
                    if resp.status_code >= 400:
                        raise AppError(
                            "E-5001",
                            f"获取外部 ICS 日历失败 (HTTP {resp.status_code})",
                            status_code=502,
                        )

                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_bytes():
                        total += len(chunk)
                        if total > MAX_ICS_BYTES:
                            raise AppError("E-4001", "外部 ICS 文件体积超过 2MB 上限", status_code=413)
                        chunks.append(chunk)
                    raw_bytes = b"".join(chunks)
                    encoding = resp.encoding or "utf-8"
                    return raw_bytes.decode(encoding, errors="replace")
            except httpx.HTTPError as exc:
                raise AppError("E-5001", f"拉取外部 ICS 失败: {type(exc).__name__}", status_code=502) from exc

    raise AppError("E-5001", "外部 ICS 重定向次数过多", status_code=502)


def _resolve_date(raw_date: str | None, tz: str) -> str:
    if raw_date is None or not raw_date.strip():
        return today_str(tz)
    cleaned = raw_date.strip()
    if not DATE_RE.match(cleaned):
        raise AppError("E-3001", "日期格式无效，请使用 YYYY-MM-DD", status_code=400)
    try:
        parse_date(cleaned)
    except ValueError as exc:
        raise AppError("E-3001", "日期不存在，请检查年月日", status_code=400) from exc
    return cleaned


def _unfold_ics_lines(raw_text: str) -> list[str]:
    """Unfold RFC 5545 folded lines (\r\n<SP|TAB> or \n<SP|TAB>)."""
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    unfolded = re.sub(r"\n[ \t]", "", normalized)
    return [line for line in unfolded.split("\n") if line.strip()]


def _unescape_ics_text(val: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        ch = match.group(1)
        if ch in ("n", "N"):
            return "\n"
        return ch

    return ICS_UNESCAPE_RE.sub(_repl, val)


def _escape_ics_text(val: str) -> str:
    text = (val or "").replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    return text


def _fold_ics_line(line: str, max_octets: int = 75) -> str:
    """Fold an iCalendar content line so each line is <= 75 UTF-8 octets."""
    if len(line.encode("utf-8")) <= max_octets:
        return line
    parts: list[str] = []
    cur = ""
    cur_bytes = 0
    limit = max_octets
    for ch in line:
        ch_bytes = len(ch.encode("utf-8"))
        if cur and cur_bytes + ch_bytes > limit:
            parts.append(cur)
            cur = " " + ch
            cur_bytes = 1 + ch_bytes
            limit = max_octets
        else:
            cur += ch
            cur_bytes += ch_bytes
    if cur:
        parts.append(cur)
    return "\r\n".join(parts)


def _parse_ics_prop(line: str) -> tuple[str, dict[str, str], str] | None:
    if ":" not in line:
        return None
    left, value = line.split(":", 1)
    segs = left.split(";")
    name = segs[0].strip().upper()
    params: dict[str, str] = {}
    for p in segs[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return name, params, value


def _parse_ics_datetime(raw_val: str, params: dict[str, str], tz_name: str) -> tuple[str, str, bool]:
    val = raw_val.strip()
    target_tz = get_tz(tz_name)
    if re.fullmatch(r"\d{8}", val):
        d_str = f"{val[0:4]}-{val[4:6]}-{val[6:8]}"
        return d_str, "", True

    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(Z)?", val)
    if not m:
        m_date = re.search(r"(\d{4})-?(\d{2})-?(\d{2})", val)
        if m_date:
            return f"{m_date.group(1)}-{m_date.group(2)}-{m_date.group(3)}", "", True
        return "", "", False

    year, month, day, hour, minute, second = (int(x) for x in m.groups()[:6])
    is_utc = bool(m.group(7))
    try:
        naive = datetime(year, month, day, hour, minute, second)
    except ValueError:
        return "", "", False

    if is_utc:
        dt = naive.replace(tzinfo=timezone.utc).astimezone(target_tz)
    elif params.get("TZID"):
        try:
            src_tz = ZoneInfo(params["TZID"])
            dt = naive.replace(tzinfo=src_tz).astimezone(target_tz)
        except (ZoneInfoNotFoundError, KeyError, ValueError):
            dt = naive
    else:
        dt = naive

    return dt.date().isoformat(), dt.strftime("%H:%M"), False


def parse_ics_events(raw_ics: str, tz_name: str) -> list[dict[str, Any]]:
    """Pure stdlib RFC 5545 VEVENT parser."""
    lines = _unfold_ics_lines(raw_ics)
    events: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    in_alarm = False

    for line in lines:
        upper = line.strip().upper()
        if upper == "BEGIN:VEVENT":
            current = {}
            in_alarm = False
            continue
        if upper == "END:VEVENT":
            if current is not None:
                dtstart_raw = current.get("DTSTART")
                dtend_raw = current.get("DTEND")
                start_date, start_time, all_day = ("", "", False)
                end_date, end_time = ("", "")
                if dtstart_raw:
                    start_date, start_time, all_day = _parse_ics_datetime(
                        dtstart_raw[0], dtstart_raw[1], tz_name
                    )
                if dtend_raw:
                    end_date, end_time, end_all_day = _parse_ics_datetime(
                        dtend_raw[0], dtend_raw[1], tz_name
                    )
                    if end_all_day and end_date and start_date and end_date > start_date:
                        # RFC 5545 DTEND for all-day events is exclusive
                        try:
                            adj = parse_date(end_date) - timedelta(days=1)
                            end_date = adj.isoformat()
                        except ValueError:
                            pass

                summary = _unescape_ics_text(current.get("SUMMARY", "")).strip()
                if summary or start_date:
                    events.append(
                        {
                            "uid": current.get("UID", "") or f"ext-{len(events) + 1}",
                            "summary": summary or "(无标题日程)",
                            "date": start_date,
                            "start_time": start_time,
                            "end_date": end_date or start_date,
                            "end_time": end_time,
                            "all_day": all_day,
                            "location": _unescape_ics_text(current.get("LOCATION", "")).strip(),
                            "description": _unescape_ics_text(current.get("DESCRIPTION", "")).strip(),
                            "status": current.get("STATUS", "").strip().upper() or "CONFIRMED",
                        }
                    )
            current = None
            in_alarm = False
            continue

        if current is None:
            continue
        if upper == "BEGIN:VALARM":
            in_alarm = True
            continue
        if upper == "END:VALARM":
            in_alarm = False
            continue
        if in_alarm:
            continue

        parsed = _parse_ics_prop(line)
        if not parsed:
            continue
        prop, params, value = parsed
        if prop in ("DTSTART", "DTEND"):
            current[prop] = (value, params)
        elif prop in ("UID", "SUMMARY", "DESCRIPTION", "LOCATION", "STATUS"):
            current[prop] = value

    events.sort(key=lambda ev: (ev.get("date") or "9999-99-99", ev.get("start_time") or "", ev.get("summary") or ""))
    return events


def _load_external_store(ctx: PluginContext) -> dict[str, Any]:
    path: Path = ctx.data_dir / "external_events.json"
    if not path.is_file():
        return {"events": [], "imported_at": "", "source": ""}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                "events": data.get("events") if isinstance(data.get("events"), list) else [],
                "imported_at": str(data.get("imported_at") or ""),
                "source": str(data.get("source") or ""),
            }
    except Exception:
        pass
    return {"events": [], "imported_at": "", "source": ""}


def _save_external_store(ctx: PluginContext, events: list[dict[str, Any]], source: str) -> dict[str, Any]:
    payload = {
        "events": events[:500],
        "imported_at": now_iso(ctx.settings.tz),
        "source": source,
    }
    path = ctx.data_dir / "external_events.json"
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))
    return payload


def _gather_internal_events(ctx: PluginContext, include_milestones: bool) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    with ctx.db.read_conn() as conn:
        task_rows = conn.execute(
            """
            SELECT t.id, t.title, t.description, t.status, t.priority, t.due_date, t.project_id,
                   p.name AS project_name
            FROM tasks t
            LEFT JOIN projects p ON p.id = t.project_id AND p.is_deleted = 0
            WHERE t.is_deleted = 0
              AND t.due_date IS NOT NULL
              AND t.due_date != ''
              AND t.status NOT IN ('done', 'cancelled')
            ORDER BY t.due_date ASC, t.priority ASC
            """
        ).fetchall()

        for r in task_rows:
            items.append(
                {
                    "id": r["id"],
                    "kind": "task",
                    "title": r["title"],
                    "date": r["due_date"],
                    "priority": r["priority"],
                    "status": r["status"],
                    "project_id": r["project_id"],
                    "project_name": r["project_name"] or "",
                    "description": (r["description"] or "").strip(),
                    "href": "#/tasks",
                }
            )

        if include_milestones:
            ms_rows = conn.execute(
                """
                SELECT m.id, m.title, m.description, m.target_date, m.status, m.project_id,
                       p.name AS project_name
                FROM milestones m
                JOIN projects p ON p.id = m.project_id AND p.is_deleted = 0
                WHERE m.target_date IS NOT NULL
                  AND m.target_date != ''
                  AND m.status = 'pending'
                ORDER BY m.target_date ASC
                """
            ).fetchall()
            for m in ms_rows:
                items.append(
                    {
                        "id": m["id"],
                        "kind": "milestone",
                        "title": m["title"],
                        "date": m["target_date"],
                        "priority": "里程碑",
                        "status": m["status"],
                        "project_id": m["project_id"],
                        "project_name": m["project_name"] or "",
                        "description": (m["description"] or "").strip(),
                        "href": f"#/projects/{m['project_id']}",
                    }
                )

    items.sort(key=lambda x: (x["date"], 0 if x["kind"] == "milestone" else 1, x["title"]))
    return items


def _generate_ics_feed(ctx: PluginContext) -> str:
    include_milestones = bool(ctx.config.get("include_milestones", True))
    events = _gather_internal_events(ctx, include_milestones)
    dtstamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//DailyWorkRecords//ical-agenda//CN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        _fold_ics_line("X-WR-CALNAME:DailyWorkRecords 工作日程"),
        _fold_ics_line(f"X-WR-TIMEZONE:{ctx.settings.tz}"),
    ]

    for ev in events:
        try:
            d_obj = parse_date(ev["date"])
        except ValueError:
            continue
        dtstart = d_obj.strftime("%Y%m%d")
        dtend = (d_obj + timedelta(days=1)).strftime("%Y%m%d")
        prefix = "[里程碑]" if ev["kind"] == "milestone" else f"[{ev['priority']}]"
        proj_tag = f" ({ev['project_name']})" if ev.get("project_name") else ""
        summary = f"{prefix} {ev['title']}{proj_tag}"
        desc_parts = []
        if ev.get("project_name"):
            desc_parts.append(f"所属项目: {ev['project_name']}")
        desc_parts.append(f"状态: {ev['status']}")
        if ev.get("description"):
            desc_parts.append(ev["description"])
        desc = "\n".join(desc_parts)
        uid_prefix = "milestone" if ev["kind"] == "milestone" else "task"

        lines.extend(
            [
                "BEGIN:VEVENT",
                _fold_ics_line(f"UID:{uid_prefix}-{ev['id']}@worklog.local"),
                f"DTSTAMP:{dtstamp}",
                f"DTSTART;VALUE=DATE:{dtstart}",
                f"DTEND;VALUE=DATE:{dtend}",
                _fold_ics_line(f"SUMMARY:{_escape_ics_text(summary)}"),
                _fold_ics_line(f"DESCRIPTION:{_escape_ics_text(desc)}"),
                f"CATEGORIES:{'MILESTONE' if ev['kind'] == 'milestone' else 'TASK'}",
                "STATUS:CONFIRMED",
                "END:VEVENT",
            ]
        )

    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def register(ctx: PluginContext) -> None:
    """Mount admin endpoints and token-protected public .ics subscription feed."""
    router = ctx.create_router()
    feed_router = APIRouter(
        prefix=f"/api/v1/plugins/{ctx.plugin_id}",
        tags=[f"Plugin:{ctx.plugin_id}-feed"],
    )

    @feed_router.get("/feed.ics")
    def get_ics_feed(token: str = Query(default="")) -> Response:
        if not ctx.is_enabled():
            raise AppError("E-4004", f"插件 {ctx.plugin_id} 当前已停用", status_code=403)
        stored_token = str(ctx.config.get("feed_token", "") or "").strip()
        if not stored_token or not token or not secrets.compare_digest(token, stored_token):
            raise AppError("E-1001", "ICS 订阅令牌无效或未配置", status_code=401)

        ics_text = _generate_ics_feed(ctx)
        return Response(
            content=ics_text,
            media_type="text/calendar; charset=utf-8",
            headers={"Content-Disposition": 'inline; filename="worklog-agenda.ics"'},
        )

    @router.get("/status")
    def get_status() -> dict[str, Any]:
        stored_token = str(ctx.config.get("feed_token", "") or "").strip()
        include_milestones = bool(ctx.config.get("include_milestones", True))
        external_ics_url = str(ctx.config.get("external_ics_url", "") or "").strip()
        upcoming_events = _gather_internal_events(ctx, include_milestones)
        ext_store = _load_external_store(ctx)
        return {
            "code": 0,
            "message": "ok",
            "data": {
                "token_configured": bool(stored_token),
                "feed_path": f"/api/v1/plugins/{ctx.plugin_id}/feed.ics",
                "external_ics_url": external_ics_url,
                "include_milestones": include_milestones,
                "upcoming_events": upcoming_events,
                "imported_events": ext_store["events"],
                "last_imported_at": ext_store["imported_at"],
                "import_source": ext_store["source"],
            },
        }

    @router.post("/token/rotate")
    def rotate_token() -> dict[str, Any]:
        new_tok = secrets.token_urlsafe(24)
        ctx.config.update({"feed_token": new_tok})
        return {
            "code": 0,
            "message": "订阅令牌已生成并更新",
            "data": {
                "feed_token": new_tok,
                "feed_path": f"/api/v1/plugins/{ctx.plugin_id}/feed.ics?token={new_tok}",
            },
        }

    @router.post("/import-ics")
    async def import_ics(
        file: UploadFile | None = File(default=None),
        raw_ics: str | None = Form(default=None),
        url: str | None = Form(default=None),
    ) -> dict[str, Any]:
        ics_content = ""
        source_label = ""

        if file is not None and file.filename:
            raw_bytes = await file.read()
            if len(raw_bytes) > MAX_ICS_BYTES:
                raise AppError("E-4001", "上传的 .ics 文件超过 2MB 上限", status_code=413)
            ics_content = raw_bytes.decode("utf-8", errors="replace")
            source_label = f"文件: {file.filename}"
        elif raw_ics is not None and raw_ics.strip():
            if len(raw_ics.encode("utf-8")) > MAX_ICS_BYTES:
                raise AppError("E-4001", "粘贴的 ICS 内容超过 2MB 上限", status_code=413)
            ics_content = raw_ics
            source_label = "手动粘贴 ICS"
        elif url is not None and url.strip():
            target_url = url.strip()
            ics_content = fetch_ics_safely(ctx, target_url)
            source_label = target_url
        else:
            raise AppError("E-3001", "请上传 .ics 文件、粘贴 ICS 内容或填写外部 ICS 地址", status_code=400)

        events = parse_ics_events(ics_content, ctx.settings.tz)
        if not events:
            raise AppError("E-3001", "未从 ICS 内容中解析到任何有效的 VEVENT 日程事件", status_code=400)

        saved = _save_external_store(ctx, events, source_label)
        return {
            "code": 0,
            "message": f"成功导入 {len(saved['events'])} 条外部日程",
            "data": {
                "count": len(saved["events"]),
                "imported_events": saved["events"],
                "imported_at": saved["imported_at"],
                "source": saved["source"],
            },
        }

    @router.delete("/events/imported")
    def clear_imported_events() -> dict[str, Any]:
        ext_file = ctx.data_dir / "external_events.json"
        if ext_file.is_file():
            ext_file.unlink()
        return {"code": 0, "message": "已清空外部导入日程", "data": {"cleared": True}}

    @router.post("/save-agenda-note")
    def save_agenda_note(body: SaveAgendaNoteRequest) -> dict[str, Any]:
        target_date = _resolve_date(body.date, ctx.settings.tz)
        include_milestones = bool(ctx.config.get("include_milestones", True))

        internal_all = _gather_internal_events(ctx, include_milestones) if body.include_internal else []
        internal_day = [ev for ev in internal_all if ev["date"] == target_date]

        ext_store = _load_external_store(ctx)
        ext_day = (
            [ev for ev in ext_store["events"] if ev.get("date") == target_date]
            if body.include_external
            else []
        )

        lines: list[str] = [f"# {target_date} 日程与会议对齐记录", ""]

        if ext_day:
            lines.append("## 📅 外部日历会议与日程")
            for ev in ext_day:
                t_range = (
                    "全天"
                    if ev.get("all_day")
                    else (
                        f"{ev['start_time']} - {ev['end_time']}"
                        if ev.get("start_time") and ev.get("end_time")
                        else (ev.get("start_time") or "时间待定")
                    )
                )
                loc = f" @ {ev['location']}" if ev.get("location") else ""
                lines.append(f"- **[{t_range}] {ev['summary']}**{loc}")
                if ev.get("description"):
                    snippet = ev["description"].replace("\n", " ").strip()[:180]
                    lines.append(f"  - 备注：{snippet}")
            lines.append("")

        if internal_day:
            lines.append("## ✅ 当日到期任务与项目里程碑")
            for ev in internal_day:
                kind_tag = "里程碑" if ev["kind"] == "milestone" else ev["priority"]
                proj = f" [{ev['project_name']}]" if ev.get("project_name") else ""
                lines.append(f"- **[{kind_tag}] {ev['title']}**{proj}（状态：{ev['status']}）")
                if ev.get("description"):
                    lines.append(f"  - {ev['description'][:150]}")
            lines.append("")

        if not ext_day and not internal_day:
            lines.append("> 该日期暂无匹配的外部日历日程或到期任务。")
            lines.append("")

        if body.extra_notes.strip():
            lines.extend(["## 📝 会议纪要与补充要点", body.extra_notes.strip(), ""])
        else:
            lines.extend(["## 📝 会议纪要与行动项", "- [ ] ", ""])

        final_title = body.title.strip() or f"{target_date} 日程与会议对齐"
        clean_tags = [t.strip().lstrip("#") for t in body.tags if t.strip()]
        if not clean_tags:
            clean_tags = ["日程对齐", "会议纪要"]

        created = ctx.records.create_record(
            RecordCreate(
                type="meeting",
                title=final_title,
                content="\n".join(lines).strip() + "\n",
                record_date=target_date,
                tags=clean_tags,
                source="manual",
            )
        )
        return {
            "code": 0,
            "message": "日程会议记录已保存",
            "data": {**created, "href": f"#/notes/{created['id']}"},
        }

    ctx.include_router(router)
    ctx.include_router(feed_router)
