"""Skill Radar Aggregator plugin backend: cross-entity analytics & Knowledge Base snapshot export."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi import Query
from pydantic import BaseModel, Field

from app.plugins.manager import PluginContext
from app.schemas.common import ok_response
from app.schemas.knowledge import KnowledgeCreate
from app.utils.time_utils import parse_date, today_str


class ExportSnapshotRequest(BaseModel):
    days: int | None = Field(default=None, ge=1, le=3650)
    title: str | None = Field(default=None, max_length=200)


def _iter_months(start_d: date, end_d: date) -> list[str]:
    """Return continuous YYYY-MM labels from start_d through end_d inclusive."""
    months: list[str] = []
    year, month = start_d.year, start_d.month
    while (year, month) <= (end_d.year, end_d.month):
        months.append(f"{year:04d}-{month:02d}")
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return months


def _compute_overview(ctx: PluginContext, days: int) -> dict[str, Any]:
    """Aggregate cross-entity statistics within the lookback window."""
    # Touch permission-checked SDK handles so declared permissions are enforced cleanly.
    _ = (ctx.records, ctx.knowledge, ctx.problems, ctx.tasks, ctx.projects)

    max_axes = max(3, min(10, int(ctx.config.get("max_axes", 6))))
    end_d = parse_date(today_str(ctx.settings.tz))
    start_d = end_d - timedelta(days=max(1, days) - 1)
    start_str = start_d.isoformat()
    end_str = end_d.isoformat()

    records_by_type = {k: 0 for k in ("note", "log", "snippet", "meeting", "idea", "inbox")}
    knowledge_by_reading_status = {k: 0 for k in ("unread", "reading", "read")}
    knowledge_by_type = {k: 0 for k in ("memory", "article")}
    problems_by_severity = {k: 0 for k in ("low", "medium", "high", "critical")}
    tasks_by_status = {k: 0 for k in ("todo", "doing", "done", "cancelled")}

    months = _iter_months(start_d, end_d)
    trend_map: dict[str, dict[str, Any]] = {
        m: {"month": m, "records": 0, "knowledge": 0, "problems": 0, "tasks_done": 0}
        for m in months
    }

    proj_stats: dict[str, dict[str, Any]] = {}
    tag_stats: dict[str, dict[str, Any]] = {}

    total_records = 0
    total_knowledge = 0
    total_problems = 0
    total_tasks = 0

    with ctx.db.read_conn() as conn:
        for p in conn.execute(
            "SELECT id, name FROM projects WHERE is_deleted = 0 ORDER BY name ASC"
        ).fetchall():
            proj_stats[p["id"]] = {
                "project_id": p["id"],
                "project_name": p["name"],
                "records": 0,
                "tasks": 0,
                "problems": 0,
                "knowledge": 0,
            }

        for r in conn.execute(
            """
            SELECT id, type, project_id, record_date
            FROM records
            WHERE is_deleted = 0 AND record_date >= ? AND record_date <= ?
            """,
            (start_str, end_str),
        ).fetchall():
            total_records += 1
            rtype = r["type"] or "note"
            records_by_type[rtype] = records_by_type.get(rtype, 0) + 1
            ym = (r["record_date"] or "")[:7]
            if ym in trend_map:
                trend_map[ym]["records"] += 1
            pid = r["project_id"]
            if pid and pid in proj_stats:
                proj_stats[pid]["records"] += 1

        for k in conn.execute(
            """
            SELECT id, type, reading_status, project_id, substr(created_at, 1, 10) AS cdate
            FROM knowledge_articles
            WHERE is_deleted = 0 AND substr(created_at, 1, 10) >= ? AND substr(created_at, 1, 10) <= ?
            """,
            (start_str, end_str),
        ).fetchall():
            total_knowledge += 1
            ktype = k["type"] or "article"
            knowledge_by_type[ktype] = knowledge_by_type.get(ktype, 0) + 1
            rstat = k["reading_status"] or "unread"
            knowledge_by_reading_status[rstat] = knowledge_by_reading_status.get(rstat, 0) + 1
            ym = (k["cdate"] or "")[:7]
            if ym in trend_map:
                trend_map[ym]["knowledge"] += 1
            pid = k["project_id"]
            if pid and pid in proj_stats:
                proj_stats[pid]["knowledge"] += 1

        for pb in conn.execute(
            """
            SELECT id, severity, project_id, substr(created_at, 1, 10) AS cdate
            FROM problems
            WHERE is_deleted = 0 AND substr(created_at, 1, 10) >= ? AND substr(created_at, 1, 10) <= ?
            """,
            (start_str, end_str),
        ).fetchall():
            total_problems += 1
            sev = pb["severity"] or "medium"
            problems_by_severity[sev] = problems_by_severity.get(sev, 0) + 1
            ym = (pb["cdate"] or "")[:7]
            if ym in trend_map:
                trend_map[ym]["problems"] += 1
            pid = pb["project_id"]
            if pid and pid in proj_stats:
                proj_stats[pid]["problems"] += 1

        for t in conn.execute(
            """
            SELECT id, status, project_id,
                   substr(created_at, 1, 10) AS cdate,
                   substr(COALESCE(NULLIF(completed_at, ''), updated_at), 1, 10) AS done_date
            FROM tasks
            WHERE is_deleted = 0
              AND (
                (substr(created_at, 1, 10) >= ? AND substr(created_at, 1, 10) <= ?)
                OR (
                  status = 'done'
                  AND substr(COALESCE(NULLIF(completed_at, ''), updated_at), 1, 10) >= ?
                  AND substr(COALESCE(NULLIF(completed_at, ''), updated_at), 1, 10) <= ?
                )
              )
            """,
            (start_str, end_str, start_str, end_str),
        ).fetchall():
            in_created_window = start_str <= (t["cdate"] or "") <= end_str
            if in_created_window:
                total_tasks += 1
                tstat = t["status"] or "todo"
                tasks_by_status[tstat] = tasks_by_status.get(tstat, 0) + 1
                pid = t["project_id"]
                if pid and pid in proj_stats:
                    proj_stats[pid]["tasks"] += 1
            if t["status"] == "done" and start_str <= (t["done_date"] or "") <= end_str:
                ym = (t["done_date"] or "")[:7]
                if ym in trend_map:
                    trend_map[ym]["tasks_done"] += 1

        for row in conn.execute(
            """
            SELECT t.name AS tag_name, COUNT(*) AS cnt
            FROM record_tags rt
            JOIN records r ON r.id = rt.record_id
            JOIN tags t ON t.id = rt.tag_id
            WHERE r.is_deleted = 0 AND r.record_date >= ? AND r.record_date <= ?
            GROUP BY t.name
            """,
            (start_str, end_str),
        ).fetchall():
            entry = tag_stats.setdefault(
                row["tag_name"],
                {"name": row["tag_name"], "record_count": 0, "knowledge_count": 0},
            )
            entry["record_count"] += int(row["cnt"])

        for row in conn.execute(
            """
            SELECT t.name AS tag_name, COUNT(*) AS cnt
            FROM knowledge_tags kt
            JOIN knowledge_articles k ON k.id = kt.article_id
            JOIN tags t ON t.id = kt.tag_id
            WHERE k.is_deleted = 0 AND substr(k.created_at, 1, 10) >= ? AND substr(k.created_at, 1, 10) <= ?
            GROUP BY t.name
            """,
            (start_str, end_str),
        ).fetchall():
            entry = tag_stats.setdefault(
                row["tag_name"],
                {"name": row["tag_name"], "record_count": 0, "knowledge_count": 0},
            )
            entry["knowledge_count"] += int(row["cnt"])

    ranked_tags = []
    for item in tag_stats.values():
        raw_count = item["record_count"] + item["knowledge_count"]
        weighted = item["record_count"] * 1.0 + item["knowledge_count"] * 1.5
        ranked_tags.append({**item, "raw_count": raw_count, "weighted": weighted})

    ranked_tags.sort(key=lambda x: (x["weighted"], x["raw_count"], x["name"]), reverse=True)
    top_tags = ranked_tags[:max_axes]
    max_w = max((x["weighted"] for x in top_tags), default=0.0)
    radar_axes = [
        {
            "name": x["name"],
            "score": int(round((x["weighted"] / max_w) * 100)) if max_w > 0 else 0,
            "raw_count": x["raw_count"],
            "record_count": x["record_count"],
            "knowledge_count": x["knowledge_count"],
        }
        for x in top_tags
    ]

    project_distribution = [
        p
        for p in proj_stats.values()
        if (p["records"] + p["tasks"] + p["problems"] + p["knowledge"]) > 0
    ]
    project_distribution.sort(
        key=lambda p: (p["records"] + p["tasks"] + p["problems"] + p["knowledge"], p["project_name"]),
        reverse=True,
    )

    return {
        "days": days,
        "max_axes": max_axes,
        "start_date": start_str,
        "end_date": end_str,
        "totals": {
            "records": total_records,
            "knowledge": total_knowledge,
            "problems": total_problems,
            "tasks": total_tasks,
            "tasks_done": sum(m["tasks_done"] for m in trend_map.values()),
            "projects": len(project_distribution),
        },
        "radar_axes": radar_axes,
        "composition": {
            "records_by_type": records_by_type,
            "knowledge_by_reading_status": knowledge_by_reading_status,
            "knowledge_by_type": knowledge_by_type,
            "problems_by_severity": problems_by_severity,
            "tasks_by_status": tasks_by_status,
        },
        "monthly_trend": [trend_map[m] for m in months],
        "project_distribution": project_distribution,
    }


def _render_snapshot_markdown(overview: dict[str, Any]) -> str:
    """Format overview analytics into a concise Markdown report."""
    totals = overview["totals"]
    comp = overview["composition"]
    lines = [
        f"# 个人能力分布快照（近 {overview['days']} 天）",
        "",
        f"- **统计周期**：`{overview['start_date']}` ~ `{overview['end_date']}`",
        (
            f"- **产出总览**：工作记录 **{totals['records']}** 篇 · "
            f"知识文档 **{totals['knowledge']}** 篇 · "
            f"问题排查 **{totals['problems']}** 项 · "
            f"完成任务 **{totals['tasks_done']}** 项"
        ),
        "",
        "## 能力雷达核心维度",
        "",
    ]

    axes = overview["radar_axes"]
    if axes:
        lines.append("| 技能 / 标签维度 | 相对指数 | 总提及 | 记录 | 知识 |")
        lines.append("| :--- | :---: | :---: | :---: | :---: |")
        for ax in axes:
            lines.append(
                f"| {ax['name']} | {ax['score']}% | {ax['raw_count']} | {ax['record_count']} | {ax['knowledge_count']} |"
            )
    else:
        lines.append("> 当前统计周期内暂无标签维度数据。")

    lines.extend(
        [
            "",
            "## 结构分布摘要",
            "",
            "- **记录类型**："
            + "，".join(f"{k}={v}" for k, v in comp["records_by_type"].items() if v > 0 or k == "note"),
            "- **知识阅读状态**："
            + "，".join(f"{k}={v}" for k, v in comp["knowledge_by_reading_status"].items()),
            "- **问题严重度**："
            + "，".join(f"{k}={v}" for k, v in comp["problems_by_severity"].items()),
            "- **任务状态**："
            + "，".join(f"{k}={v}" for k, v in comp["tasks_by_status"].items()),
            "",
            "## 月度趋势",
            "",
            "| 月份 | 工作记录 | 知识文档 | 问题记录 | 完成任务 |",
            "| :--- | :---: | :---: | :---: | :---: |",
        ]
    )

    for m in overview["monthly_trend"]:
        lines.append(
            f"| {m['month']} | {m['records']} | {m['knowledge']} | {m['problems']} | {m['tasks_done']} |"
        )

    projs = overview["project_distribution"]
    if projs:
        lines.extend(
            [
                "",
                "## 项目投入分布",
                "",
                "| 项目名称 | 记录 | 任务 | 问题 | 知识 |",
                "| :--- | :---: | :---: | :---: | :---: |",
            ]
        )
        for p in projs:
            lines.append(
                f"| {p['project_name']} | {p['records']} | {p['tasks']} | {p['problems']} | {p['knowledge']} |"
            )

    return "\n".join(lines)


def register(ctx: PluginContext) -> None:
    """Register Skill Radar Aggregator endpoints on the plugin router."""
    router = ctx.create_router()

    @router.get("/overview")
    def get_overview(days: int | None = Query(default=None, ge=1, le=3650)) -> dict[str, Any]:
        eff_days = int(ctx.config.get("default_days", "90") or 90) if days is None else int(days)
        return ok_response(_compute_overview(ctx, eff_days))

    @router.post("/export-snapshot")
    def export_snapshot(body: ExportSnapshotRequest) -> dict[str, Any]:
        eff_days = int(ctx.config.get("default_days", "90") or 90) if body.days is None else int(body.days)
        overview = _compute_overview(ctx, eff_days)
        custom_title = (body.title or "").strip()
        report_title = (
            custom_title
            or f"个人能力分布快照 ({overview['start_date']} ~ {overview['end_date']})"
        )
        md_content = _render_snapshot_markdown(overview)
        article = ctx.knowledge.create_article(
            KnowledgeCreate(
                type="memory",
                title=report_title,
                content=md_content,
                reading_status="read",
                tags=["能力雷达", "能力快照"],
            )
        )
        return ok_response(
            {"article": article, "overview": overview},
            message="已导出能力快照到知识库",
        )

    ctx.include_router(router)
