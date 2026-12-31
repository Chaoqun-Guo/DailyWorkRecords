"""Project Retrospective Aggregator plugin backend."""

from __future__ import annotations

import hashlib
import json
import threading
from functools import wraps
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.sdk import PluginContext
from app.schemas.knowledge import KnowledgeCreate
from app.schemas.record import RecordCreate
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso


class RetroGenerateRequest(BaseModel):
    project_id: str = Field(..., min_length=1)
    use_ai: bool = True


class RetroSaveRequest(BaseModel):
    request_id: uuid.UUID | None = None
    project_id: str = Field(..., min_length=1)
    target: Literal["knowledge", "record"] = "knowledge"
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(..., min_length=1)
    tags: list[str] = Field(default_factory=list)


class RetroHistoryBatchReq(BaseModel):
    action: Literal["delete"]
    retro_ids: list[str] = Field(default_factory=list)


def _retros_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "retros.json"


def _load_retros(ctx: PluginContext) -> list[dict[str, Any]]:
    path = _retros_path(ctx)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
            raise ValueError("invalid retrospective history")
        return data
    except Exception as exc:
        raise AppError("E-4007", "复盘历史无法读取", status_code=409) from exc


def _save_retros(ctx: PluginContext, items: list[dict[str, Any]]) -> None:
    atomic_write_text(_retros_path(ctx), json.dumps(items[:100], ensure_ascii=False, indent=2))


def _pct(part: int, total: int) -> float:
    if total <= 0:
        return 0.0
    return round((part / total) * 100.0, 1)


def _extract_date_only(value: str | None) -> str | None:
    if not value:
        return None
    s = str(value).strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        candidate = s[:10]
        try:
            date.fromisoformat(candidate)
            return candidate
        except ValueError:
            return None
    return None


def _compute_date_span(
    project: dict[str, Any],
    milestones: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    records: list[dict[str, Any]],
    problems: list[dict[str, Any]],
    knowledge: list[dict[str, Any]],
) -> dict[str, Any]:
    dates: list[str] = []
    for raw in (project.get("created_at"), project.get("updated_at"), project.get("archived_at")):
        d = _extract_date_only(raw)
        if d:
            dates.append(d)
    for m in milestones:
        for raw in (m.get("created_at"), m.get("target_date"), m.get("completed_at")):
            d = _extract_date_only(raw)
            if d:
                dates.append(d)
    for t in tasks:
        for raw in (t.get("created_at"), t.get("completed_at"), t.get("due_date")):
            d = _extract_date_only(raw)
            if d:
                dates.append(d)
    for r in records:
        for raw in (r.get("record_date"), r.get("created_at")):
            d = _extract_date_only(raw)
            if d:
                dates.append(d)
    for p in problems:
        for raw in (p.get("created_at"), p.get("resolved_at")):
            d = _extract_date_only(raw)
            if d:
                dates.append(d)
    for k in knowledge:
        for raw in (k.get("created_at"), k.get("updated_at")):
            d = _extract_date_only(raw)
            if d:
                dates.append(d)

    if not dates:
        return {"start": "", "end": "", "days": 0, "label": "暂无时间记录"}

    start_d = min(dates)
    end_d = max(dates)
    span_days = max(1, (date.fromisoformat(end_d) - date.fromisoformat(start_d)).days + 1)
    label = f"{start_d} ~ {end_d}（共 {span_days} 天）"
    return {"start": start_d, "end": end_d, "days": span_days, "label": label}


def _excerpt(body: str, limit: int = 160) -> str:
    compact = " ".join(line.strip() for line in body.splitlines() if line.strip() and not line.strip().startswith("#"))
    if len(compact) > limit:
        return compact[:limit].rstrip() + "…"
    return compact


def _fetch_project_bundle(ctx: PluginContext, project_id: str) -> dict[str, Any]:
    with ctx.db.read_conn() as conn:
        proj_row = conn.execute(
            """
            SELECT id, name, slug, description, status, created_at, updated_at, archived_at, file_path
            FROM projects
            WHERE id = ? AND is_deleted = 0
            """,
            (project_id,),
        ).fetchone()
        if not proj_row:
            raise AppError("E-2001", "项目不存在或已删除", status_code=404, detail=project_id)
        project = dict(proj_row)

        milestones = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, project_id, title, description, target_date, status, completed_at, created_at, updated_at
                FROM milestones
                WHERE project_id = ?
                ORDER BY COALESCE(target_date, '9999-12-31') ASC, created_at ASC
                """,
                (project_id,),
            ).fetchall()
        ]

        tasks = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, title, description, status, priority, due_date, completed_at, created_at, updated_at
                FROM tasks
                WHERE project_id = ? AND is_deleted = 0
                ORDER BY
                    CASE status WHEN 'done' THEN 1 WHEN 'doing' THEN 2 WHEN 'todo' THEN 3 ELSE 4 END,
                    priority ASC,
                    updated_at DESC
                """,
                (project_id,),
            ).fetchall()
        ]

        records = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, type, title, status, source, record_date, created_at, updated_at, file_path
                FROM records
                WHERE project_id = ? AND is_deleted = 0
                ORDER BY record_date DESC, created_at DESC
                """,
                (project_id,),
            ).fetchall()
        ]

        problems = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, title, phenomenon, root_cause, solution, status, severity, created_at, updated_at, resolved_at
                FROM problems
                WHERE project_id = ? AND is_deleted = 0
                ORDER BY
                    CASE severity WHEN 'critical' THEN 1 WHEN 'high' THEN 2 WHEN 'medium' THEN 3 ELSE 4 END,
                    updated_at DESC
                """,
                (project_id,),
            ).fetchall()
        ]

    knowledge = ctx.project_knowledge(project_id)

    try:
        max_sec_items = max(0, int(0 if ctx.config.get("max_items_per_section", 0) in (None, "") else ctx.config.get("max_items_per_section", 0)))
    except (TypeError, ValueError):
        max_sec_items = 0

    rec_for_excerpt = records[:max_sec_items] if max_sec_items > 0 else records
    by_id = {rec["id"]: rec for rec in rec_for_excerpt}
    for row in ctx.iter_markdown("records", list(by_id)):
        by_id[row["id"]]["excerpt"] = _excerpt(row["content"], limit=300)
    if max_sec_items > 0:
        for rec in records[max_sec_items:]:
            rec["excerpt"] = ""

    ms_total = len(milestones)
    ms_completed = sum(1 for m in milestones if m["status"] == "completed")
    ms_missed = sum(1 for m in milestones if m["status"] == "missed")

    tasks_total = len(tasks)
    tasks_done = sum(1 for t in tasks if t["status"] == "done")
    tasks_open = sum(1 for t in tasks if t["status"] in ("todo", "doing"))
    tasks_cancelled = sum(1 for t in tasks if t["status"] == "cancelled")

    problems_total = len(problems)
    problems_resolved = sum(1 for p in problems if p["status"] == "resolved")
    problems_open = sum(1 for p in problems if p["status"] in ("open", "investigating"))

    date_span = _compute_date_span(project, milestones, tasks, records, problems, knowledge)

    metrics = {
        "milestones_total": ms_total,
        "milestones_completed": ms_completed,
        "milestones_missed": ms_missed,
        "milestone_completion_rate": _pct(ms_completed, ms_total),
        "tasks_total": tasks_total,
        "tasks_done": tasks_done,
        "tasks_open": tasks_open,
        "tasks_cancelled": tasks_cancelled,
        "task_completion_rate": _pct(tasks_done, tasks_total),
        "problems_total": problems_total,
        "problems_resolved": problems_resolved,
        "problems_open": problems_open,
        "problem_resolution_rate": _pct(problems_resolved, problems_total),
        "records_total": len(records),
        "knowledge_total": len(knowledge),
        "date_span": date_span,
    }

    include_open_tasks = bool(ctx.config.get("include_open_tasks", True))
    default_save_target = str(ctx.config.get("default_save_target", "knowledge"))

    markdown = _build_deterministic_whitepaper(
        project=project,
        metrics=metrics,
        milestones=milestones,
        tasks=tasks,
        records=records,
        problems=problems,
        knowledge=knowledge,
        include_open_tasks=include_open_tasks,
        max_items_per_section=max_sec_items,
        generated_at=now_iso(ctx.settings.tz),
    )

    return {
        "project": project,
        "metrics": metrics,
        "milestones": milestones,
        "tasks": tasks,
        "records": records,
        "problems": problems,
        "knowledge": knowledge,
        "title": f"《{project['name']}》项目复盘白皮书",
        "markdown": markdown,
        "default_save_target": default_save_target,
        "include_open_tasks": include_open_tasks,
        "max_items_per_section": max_sec_items,
    }


def _status_icon_ms(status: str) -> str:
    return {"completed": "✅", "missed": "⚠️", "pending": "⏳"}.get(status, "•")


def _build_deterministic_whitepaper(
    *,
    project: dict[str, Any],
    metrics: dict[str, Any],
    milestones: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    records: list[dict[str, Any]],
    problems: list[dict[str, Any]],
    knowledge: list[dict[str, Any]],
    include_open_tasks: bool,
    max_items_per_section: int = 0,
    generated_at: str,
    ai_executive_section: str | None = None,
) -> str:
    lines: list[str] = [
        f"# 《{project['name']}》项目复盘白皮书",
        "",
        f"> 生成时间：{generated_at[:19].replace('T', ' ')} ｜ 项目状态：`{project['status']}` ｜ 周期跨度：{metrics['date_span']['label']}",
        "",
    ]

    if ai_executive_section:
        lines.extend([
            "## 执行摘要与复盘洞察（AI 提炼）",
            "",
            ai_executive_section.strip(),
            "",
        ])

    # 1. 项目概览与指标
    lines.extend([
        "## 1. 项目概览与指标",
        "",
    ])
    if project.get("description"):
        lines.extend([project["description"].strip(), ""])
    lines.extend([
        "| 核心指标 | 统计结果 | 说明 |",
        "| --- | --- | --- |",
        f"| 里程碑达成率 | **{metrics['milestone_completion_rate']}%** ({metrics['milestones_completed']}/{metrics['milestones_total']}) | 延期/未达成 {metrics['milestones_missed']} 个 |",
        f"| 任务完成率 | **{metrics['task_completion_rate']}%** ({metrics['tasks_done']}/{metrics['tasks_total']}) | 待办/进行中 {metrics['tasks_open']} 项 |",
        f"| 问题解决率 | **{metrics['problem_resolution_rate']}%** ({metrics['problems_resolved']}/{metrics['problems_total']}) | 待跟进 {metrics['problems_open']} 项 |",
        f"| 工作记录总数 | **{metrics['records_total']}** 条 | 覆盖 {metrics['date_span']['label']} |",
        f"| 关联知识文档 | **{metrics['knowledge_total']}** 篇 | 长期记忆与技术资料沉淀 |",
        "",
    ])

    # 2. 里程碑达成轨迹
    lines.extend(["## 2. 里程碑达成轨迹", ""])
    if not milestones:
        lines.append("- 暂无项目里程碑记录。")
    else:
        for ms in milestones:
            icon = _status_icon_ms(ms["status"])
            target_info = f"目标日期：{ms['target_date']}" if ms.get("target_date") else "未设定目标日期"
            done_info = f" ｜ 完成于：{ms['completed_at'][:10]}" if ms.get("completed_at") else ""
            lines.append(f"- {icon} **{ms['title']}**（`{ms['status']}` · {target_info}{done_info}）")
            if ms.get("description"):
                lines.append(f"  - {ms['description'].strip()}")
    lines.append("")

    # 3. 核心交付与记录摘要
    lines.extend(["## 3. 核心交付与记录摘要", ""])
    done_tasks = [t for t in tasks if t["status"] == "done"]
    open_tasks = [t for t in tasks if t["status"] in ("todo", "doing")]

    lines.append("### 3.1 已完成关键任务")
    lines.append("")
    if not done_tasks:
        lines.append("- 暂无已完成任务。")
    else:
        shown_done = done_tasks[:max_items_per_section] if max_items_per_section > 0 else done_tasks
        for t in shown_done:
            comp = f"（完成于 {t['completed_at'][:10]}）" if t.get("completed_at") else ""
            lines.append(f"- [x] `[{t['priority']}]` {t['title']}{comp}")
        if max_items_per_section > 0 and len(done_tasks) > max_items_per_section:
            lines.append(f"- *（其余 {len(done_tasks) - max_items_per_section} 项已完成任务略）*")
    lines.append("")

    if include_open_tasks:
        lines.append("### 3.2 未完成遗留任务")
        lines.append("")
        if not open_tasks:
            lines.append("- 当前无未完成遗留任务。")
        else:
            shown_open = open_tasks[:max_items_per_section] if max_items_per_section > 0 else open_tasks
            for t in shown_open:
                due = f" · 截止 {t['due_date']}" if t.get("due_date") else ""
                lines.append(f"- [ ] `[{t['priority']}/{t['status']}]` {t['title']}{due}")
            if max_items_per_section > 0 and len(open_tasks) > max_items_per_section:
                lines.append(f"- *（其余 {len(open_tasks) - max_items_per_section} 项遗留任务略）*")
        lines.append("")

    lines.extend(["### 3.3 工作记录轨迹摘要", ""])
    if not records:
        lines.append("- 暂无关联工作记录。")
    else:
        type_counts: dict[str, int] = {}
        for r in records:
            type_counts[r["type"]] = type_counts.get(r["type"], 0) + 1
        dist_str = "、".join(f"{k}: {v}" for k, v in sorted(type_counts.items()))
        lines.append(f"- 记录分布：{dist_str}")
        shown_recs = records[:max_items_per_section] if max_items_per_section > 0 else records
        for r in shown_recs:
            title_txt = r["title"].strip() or f"{r['type']} 记录"
            excerpt_txt = f" —— {r['excerpt']}" if r.get("excerpt") else ""
            lines.append(f"- `{r['record_date']}` [{r['type']}] **{title_txt}**{excerpt_txt}")
        if max_items_per_section > 0 and len(records) > max_items_per_section:
            lines.append(f"- *（共 {len(records)} 条记录，以上展示最近 {max_items_per_section} 条）*")
    lines.append("")

    # 4. 关键故障与解决方案
    lines.extend(["## 4. 关键故障与解决方案", ""])
    if not problems:
        lines.append("- 项目周期内未登记问题或故障单。")
    else:
        resolved_probs = [p for p in problems if p["status"] == "resolved"]
        open_probs = [p for p in problems if p["status"] != "resolved"]
        if resolved_probs:
            lines.append("### 4.1 已解决问题与根因沉淀")
            lines.append("")
            shown_rprobs = resolved_probs[:max_items_per_section] if max_items_per_section > 0 else resolved_probs
            for p in shown_rprobs:
                lines.append(f"- **[{p['severity'].upper()}] [[{p['title']}]]**（已解决）")
                if p.get("phenomenon"):
                    lines.append(f"  - 现象：{p['phenomenon'].strip()}")
                if p.get("root_cause"):
                    lines.append(f"  - 根因：{p['root_cause'].strip()}")
                if p.get("solution"):
                    lines.append(f"  - 方案：{p['solution'].strip()}")
            lines.append("")
        if open_probs:
            lines.append("### 4.2 遗留待跟进故障")
            lines.append("")
            shown_oprobs = open_probs[:max_items_per_section] if max_items_per_section > 0 else open_probs
            for p in shown_oprobs:
                lines.append(f"- **[{p['severity'].upper()}/{p['status']}] [[{p['title']}]]**")
                if p.get("phenomenon"):
                    lines.append(f"  - 现象：{p['phenomenon'].strip()}")
            lines.append("")

    # 5. 知识沉淀与后续建议
    lines.extend(["## 5. 知识沉淀与后续建议", ""])
    lines.append("### 5.1 关联知识文档")
    lines.append("")
    if not knowledge:
        lines.append("- 暂未关联知识库文档，建议将本次复盘白皮书沉淀为项目长期记忆。")
    else:
        shown_k = knowledge[:max_items_per_section] if max_items_per_section > 0 else knowledge
        for k in shown_k:
            k_type = "长期记忆" if k["type"] == "memory" else "技术文章"
            lines.append(f"- [{k_type}] [[{k['title']}]]（阅读状态：`{k['reading_status']}`）")
    lines.append("")

    lines.append("### 5.2 复盘建议与后续行动")
    lines.append("")
    suggestions: list[str] = []
    if metrics["milestones_missed"] > 0:
        suggestions.append(f"项目存在 {metrics['milestones_missed']} 个未按期达成的里程碑，建议复盘工期评估偏差与前置依赖阻塞。")
    if metrics["tasks_open"] > 0:
        suggestions.append(f"仍有 {metrics['tasks_open']} 项未完成任务，建议明确收尾责任人、排期或作废关闭决策。")
    if metrics["problems_open"] > 0:
        suggestions.append(f"存在 {metrics['problems_open']} 项未闭环问题单，建议在下次迭代优先安排根因定位与修复。")
    if metrics["problems_resolved"] > 0 and metrics["knowledge_total"] == 0:
        suggestions.append("已解决多项问题但尚无关联知识文档，建议将高频排障方案沉淀为团队 SOP。")
    if not suggestions:
        suggestions.append("项目关键交付与问题闭环整体健康，建议归档阶段性经验与最佳实践以供后续项目复用。")
    for item in suggestions:
        lines.append(f"- {item}")

    return "\n".join(lines).strip()


def _build_llm_grounding_prompt(bundle: dict[str, Any]) -> str:
    proj = bundle["project"]
    m = bundle["metrics"]
    ms_lines = [
        f"- [{ms['status']}] {ms['title']} (target={ms.get('target_date') or 'N/A'})"
        for ms in bundle["milestones"][:12]
    ]
    done_t = [f"- [{t['priority']}] {t['title']}" for t in bundle["tasks"] if t["status"] == "done"][:12]
    open_t = [f"- [{t['priority']}/{t['status']}] {t['title']}" for t in bundle["tasks"] if t["status"] != "done"][:8]
    prob_lines = [
        f"- [{p['severity']}/{p['status']}] {p['title']} | 根因: {(p.get('root_cause') or '')[:80]} | 方案: {(p.get('solution') or '')[:80]}"
        for p in bundle["problems"][:10]
    ]
    rec_lines = [
        f"- {r['record_date']} [{r['type']}] {r['title'] or '无标题'} {r.get('excerpt', '')[:80]}"
        for r in bundle["records"][:10]
    ]
    return (
        f"项目名称：{proj['name']}（状态：{proj['status']}，跨度：{m['date_span']['label']}）\n"
        f"项目描述：{proj.get('description') or '无'}\n"
        f"指标数据：里程碑 {m['milestones_completed']}/{m['milestones_total']} ({m['milestone_completion_rate']}%)，"
        f"任务 {m['tasks_done']}/{m['tasks_total']} ({m['task_completion_rate']}%)，"
        f"问题解决 {m['problems_resolved']}/{m['problems_total']} ({m['problem_resolution_rate']}%)，"
        f"工作记录 {m['records_total']} 条，知识文档 {m['knowledge_total']} 篇。\n\n"
        f"里程碑：\n" + ("\n".join(ms_lines) or "无") + "\n\n"
        f"已完成任务：\n" + ("\n".join(done_t) or "无") + "\n\n"
        f"遗留任务：\n" + ("\n".join(open_t) or "无") + "\n\n"
        f"关键问题：\n" + ("\n".join(prob_lines) or "无") + "\n\n"
        f"近期工作记录：\n" + ("\n".join(rec_lines) or "无")
    )


def register(ctx: PluginContext) -> None:
    """Register project-retro-aggregator routes on the plugin router."""
    router = ctx.create_router()
    lock = threading.RLock()

    def serialized(fn):
        @wraps(fn)
        def execute(*args, **kwargs):
            with lock:
                return fn(*args, **kwargs)
        return execute

    @router.get("/projects")
    def list_projects() -> dict[str, Any]:
        with ctx.db.read_conn() as conn:
            rows = conn.execute(
                """
                SELECT
                    p.id,
                    p.name,
                    p.slug,
                    p.description,
                    p.status,
                    p.created_at,
                    p.updated_at,
                    (SELECT COUNT(*) FROM tasks t WHERE t.project_id = p.id AND t.is_deleted = 0) AS tasks_count,
                    (SELECT COUNT(*) FROM tasks t WHERE t.project_id = p.id AND t.is_deleted = 0 AND t.status = 'done') AS tasks_done_count,
                    (SELECT COUNT(*) FROM records r WHERE r.project_id = p.id AND r.is_deleted = 0) AS records_count,
                    (SELECT COUNT(*) FROM problems pb WHERE pb.project_id = p.id AND pb.is_deleted = 0) AS problems_count,
                    (SELECT COUNT(*) FROM problems pb WHERE pb.project_id = p.id AND pb.is_deleted = 0 AND pb.status = 'resolved') AS problems_resolved_count,
                    (SELECT COUNT(*) FROM milestones m WHERE m.project_id = p.id) AS milestones_count,
                    (SELECT COUNT(*) FROM milestones m WHERE m.project_id = p.id AND m.status = 'completed') AS milestones_completed_count
                FROM projects p
                WHERE p.is_deleted = 0
                ORDER BY p.updated_at DESC
                """
            ).fetchall()

        counts = ctx.project_knowledge()
        items = []
        for row in rows:
            d = dict(row)
            d["knowledge_count"] = counts.get(d["id"], 0)
            d["counts"] = {
                "tasks": d["tasks_count"],
                "tasks_done": d["tasks_done_count"],
                "records": d["records_count"],
                "problems": d["problems_count"],
                "problems_resolved": d["problems_resolved_count"],
                "knowledge": d["knowledge_count"],
                "milestones": d["milestones_count"],
                "milestones_completed": d["milestones_completed_count"],
            }
            items.append(d)

        return {"code": 0, "message": "ok", "data": {"items": items, "total": len(items)}}

    @router.get("/preview/{project_id}")
    def preview_project_retro(project_id: str) -> dict[str, Any]:
        bundle = _fetch_project_bundle(ctx, project_id)
        return {"code": 0, "message": "ok", "data": bundle}

    @router.post("/generate")
    def generate_project_retro(body: RetroGenerateRequest) -> dict[str, Any]:
        bundle = _fetch_project_bundle(ctx, body.project_id)
        ai_used = False
        ai_message = "已使用本地规则生成确定性复盘白皮书"
        markdown = bundle["markdown"]

        if body.use_ai:
            llm = ctx.llm
            if llm.is_configured():
                grounding = _build_llm_grounding_prompt(bundle)
                try:
                    pr_max_tok = max(0, int(0 if ctx.config.get("ai_max_tokens", 0) in (None, "") else ctx.config.get("ai_max_tokens", 0)))
                except (TypeError, ValueError):
                    pr_max_tok = 0
                res = llm.chat(
                    [
                        {
                            "role": "system",
                            "content": (
                                "你是资深工程复盘专家。请严格基于用户提供的项目指标、里程碑、任务、故障和记录事实，"
                                "撰写一段精炼的《执行复盘结论与经验教训》（Markdown 格式，包含：1. 阶段成效评估；"
                                "2. 关键经验与亮点；3. 主要风险与改进抓手）。"
                                "严禁编造任何原文未出现的数字、人名、日期或故障结论。"
                            ),
                        },
                        {"role": "user", "content": grounding},
                    ],
                    temperature=0.25,
                    max_tokens=(pr_max_tok if pr_max_tok > 0 else None),
                    timeout=30.0,
                )
                if res["available"] and res["content"]:
                    ai_used = True
                    ai_message = "已调用 LLM 基于项目事实提炼复盘结论"
                    markdown = _build_deterministic_whitepaper(
                        project=bundle["project"],
                        metrics=bundle["metrics"],
                        milestones=bundle["milestones"],
                        tasks=bundle["tasks"],
                        records=bundle["records"],
                        problems=bundle["problems"],
                        knowledge=bundle["knowledge"],
                        include_open_tasks=bundle["include_open_tasks"],
                        max_items_per_section=bundle.get("max_items_per_section", 0),
                        generated_at=now_iso(ctx.settings.tz),
                        ai_executive_section=res["content"],
                    )
                else:
                    ai_message = res["message"]
            else:
                ai_message = "未配置 LLM_API_KEY，已自动降级为确定性复盘白皮书"

        return {
            "code": 0,
            "message": "ok",
            "data": {
                "project_id": body.project_id,
                "title": bundle["title"],
                "markdown": markdown,
                "metrics": bundle["metrics"],
                "ai_used": ai_used,
                "ai_message": ai_message,
            },
        }

    @router.post("/save", status_code=201)
    def save_project_retro(body: RetroSaveRequest) -> dict[str, Any]:
        title = body.title.strip()
        content = body.content.strip()
        if not title or not content:
            raise AppError("E-3001", "复盘标题和正文内容不能为空", status_code=400)

        with ctx.db.read_conn() as conn:
            proj = conn.execute(
                "SELECT id, name, slug FROM projects WHERE id = ? AND is_deleted = 0",
                (body.project_id,),
            ).fetchone()
        if not proj:
            raise AppError("E-2001", "项目不存在或已删除", status_code=404, detail=body.project_id)

        clean_tags = [str(t).strip().lstrip("#") for t in body.tags if str(t).strip()]
        if not clean_tags:
            clean_tags = ["项目复盘", proj["slug"]]

        common = dict(title=title, content=content, project_id=body.project_id, tags=clean_tags)
        request = (KnowledgeCreate(type="memory", reading_status="read", **common)
                   if body.target == "knowledge" else RecordCreate(type="note", source="manual", **common))
        fingerprint = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
        with lock:
            entry, fresh = ctx.commit_retrospective(request, {
                "retro_id": str(body.request_id or uuid.uuid4()), "fingerprint": fingerprint,
                "project_id": body.project_id, "project_name": proj["name"],
                "target": body.target, "title": title, "tags": clean_tags,
                "created_at": now_iso(ctx.settings.tz),
            })
        if fresh:
            try:
                ctx.emit_event(body.target + ".created", {**common, "id": entry["entity_id"], "type": request.type})
            except Exception:
                ctx.logger.warning("Retrospective saved, event dispatch unavailable")
        return {"code": 0, "message": "复盘白皮书已保存", "data": entry}

    @router.get("/projects/{project_id}/outputs")
    @serialized
    def project_outputs(project_id: str) -> dict[str, Any]:
        """Read only, even when history contains removed or reassigned entities."""
        history = [r for r in _load_retros(ctx) if r.get("project_id") == project_id]
        live = {}
        with ctx.db.read_conn() as conn:
            if not conn.execute("SELECT 1 FROM projects WHERE id=? AND is_deleted=0", (project_id,)).fetchone():
                raise AppError("E-2001", "项目不存在或已删除", status_code=404)
            for target, table in (("knowledge", "knowledge_articles"), ("record", "records")):
                ids = [r["entity_id"] for r in history if r.get("target") == target and isinstance(r.get("entity_id"), str)]
                for start in range(0, len(ids), 300):
                    batch = ids[start:start + 300]
                    marks = ",".join("?" for _ in batch)
                    rows = conn.execute(
                        f"SELECT id, title FROM {table} WHERE project_id=? AND is_deleted=0 AND id IN ({marks})",
                        (project_id, *batch),
                    )
                    live.update({(target, row[0]): row[1] for row in rows})
        items = []
        for r in history:
            target, key = r.get("target"), r.get("entity_id")
            if isinstance(target, str) and isinstance(key, str) and (target, key) in live:
                items.append(dict(kind=target, id=key, title=live[target, key], time=r.get("created_at") or ""))
        return {"code": 0, "message": "ok", "data": {"items": items, "total": len(items)}}

    @router.get("/history")
    @serialized
    def list_retro_history(q: str = "") -> dict[str, Any]:
        raw_items = _load_retros(ctx)
        active_items, persist_kept = ctx.filter_active_history(raw_items)
        if len(persist_kept) != len(raw_items):
            _save_retros(ctx, persist_kept)
        kw = q.strip().lower()
        if kw:
            active_items = [
                it for it in active_items
                if kw in str(it.get("title") or "").lower() or kw in str(it.get("project_name") or "").lower()
            ]
        return {"code": 0, "message": "ok", "data": {"items": active_items, "total": len(active_items)}}

    @router.post("/history/batch")
    @serialized
    def batch_retro_history(payload: RetroHistoryBatchReq) -> dict[str, Any]:
        ids = {str(x).strip() for x in payload.retro_ids if str(x).strip()}
        if not ids:
            raise AppError("E-1001", "请选择至少一条复盘记录", status_code=400)
        items = _load_retros(ctx)
        kept = [it for it in items if str(it.get("retro_id") or "") not in ids]
        removed = len(items) - len(kept)
        _save_retros(ctx, kept)
        return {"code": 0, "message": "批量移除成功", "data": {"deleted": removed}}

    @router.delete("/history/{retro_id}")
    @serialized
    def delete_retro_history_item(retro_id: str) -> dict[str, Any]:
        items = _load_retros(ctx)
        kept = [it for it in items if str(it.get("retro_id") or "") != retro_id]
        if len(kept) == len(items):
            raise AppError("E-2001", "复盘历史记录不存在", status_code=404)
        _save_retros(ctx, kept)
        return {"code": 0, "message": "已移除复盘历史", "data": {"deleted": retro_id}}

    ctx.include_router(router)
