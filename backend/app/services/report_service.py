"""Pure-function report rendering and report management service."""

from __future__ import annotations

import logging
import uuid
from datetime import date
from typing import Any

from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.services.file_batch import mutation
from app.services.project_activity import project_snapshot
from app.repositories.markdown_repo import MarkdownRepo
from app.repositories.problem_repo import ProblemRepo
from app.repositories.project_repo import ProjectRepo
from app.repositories.record_repo import RecordRepo
from app.repositories.report_repo import ReportRepo
from app.repositories.task_repo import TaskRepo
from app.services.llm_service import LLMService
from app.utils.time_utils import iso_week_id, month_bounds, now_iso, today_str, week_bounds

# Internal aggregate queries use SQLite LIMIT -1 to include every page.
logger = logging.getLogger("worklog.services.reports")

_POLISH_STYLE_PROMPTS: dict[str, str] = {
    "concise": "精简条理版：合并重复流水账，保留清晰的分组标题与要点列表，表达简洁准确。",
    "executive": "领导汇报摘要版：提炼关键成果、进展数字、卡点风险与下一步重点，突出管理视角结论。",
    "technical": "技术复盘细节版：突出架构决策、问题排查逻辑、技术方案细节与经验沉淀。",
}


def _sources(**groups):
    """Snapshot inputs, not current project membership or inferred titles."""
    return {kind: [row["id"] for row in rows] for kind, rows in groups.items() if rows}


def render_daily_report(
    report_date: str,
    records: list[dict[str, Any]],
    done_tasks: list[dict[str, Any]],
    doing_tasks: list[dict[str, Any]],
    todo_tasks: list[dict[str, Any]],
    resolved_problems: list[dict[str, Any]],
    open_problems: list[dict[str, Any]],
) -> str:
    """Pure function: render three-section daily report without mutating inputs."""
    done_lines: list[str] = []
    for t in done_tasks:
        proj = f" [{t['project_name']}]" if t.get("project_name") else ""
        done_lines.append(f"- [完成任务]{proj} {t['title']}")
    for pr in resolved_problems:
        done_lines.append(f"- [解决问题] {pr['title']}")
    for r in records:
        title = r.get("title") or (r["excerpt"].splitlines()[0] if r.get("excerpt") else "工作记录")
        proj = f" [{r['project_name']}]" if r.get("project_name") else ""
        done_lines.append(f"- [记录]{proj} {title}")
    if not done_lines:
        done_lines.append("- 今日暂无已完成任务或工作记录")

    wip_lines: list[str] = []
    for t in doing_tasks:
        proj = f" [{t['project_name']}]" if t.get("project_name") else ""
        wip_lines.append(f"- [进行中]{proj} [{t['priority']}] {t['title']}")
    for pr in open_problems:
        wip_lines.append(f"- [卡点/问题:{pr['status']}] {pr['title']}")
    if not wip_lines:
        wip_lines.append("- 暂无进行中事项或阻塞卡点")

    plan_lines: list[str] = []
    for t in todo_tasks[:8]:
        due = f" (截止: {t['due_date']})" if t.get("due_date") else ""
        plan_lines.append(f"- [{t['priority']}] {t['title']}{due}")
    if not plan_lines:
        plan_lines.append("- 待整理明日待办")

    return (
        f"## 今日完成\n\n" + "\n".join(done_lines) + "\n\n"
        f"## 进行中与卡点\n\n" + "\n".join(wip_lines) + "\n\n"
        f"## 明日预设\n\n" + "\n".join(plan_lines)
    )


def render_weekly_report(
    start_date: str,
    end_date: str,
    records: list[dict[str, Any]],
    done_tasks: list[dict[str, Any]],
    doing_tasks: list[dict[str, Any]],
    resolved_problems: list[dict[str, Any]],
    open_problems: list[dict[str, Any]],
) -> str:
    """Pure function: aggregate weekly report."""
    summary = f"统计周期：{start_date} ~ {end_date}。共沉淀工作记录 {len(records)} 条，完成任务 {len(done_tasks)} 项，解决问题 {len(resolved_problems)} 个。"
    done_lines = [f"- [{t.get('project_name') or '未归类'}] {t['title']}" for t in done_tasks]
    done_lines += [f"- [解决问题] {p['title']}" for p in resolved_problems]
    done_lines += [f"- [记录 {r['record_date']}] {r.get('title') or r['id'][:8]}" for r in records]
    if not done_lines:
        done_lines = ["- 本周暂无完成记录"]

    wip_lines = [f"- [{t['priority']}] {t['title']}" for t in doing_tasks] or ["- 暂无进行中任务"]
    risk_lines = [f"- [{pr['status']}] {pr['title']}" for pr in open_problems] or ["- 暂无未关闭问题"]

    return (
        f"## 本周概要\n\n{summary}\n\n"
        f"## 完成事项\n\n" + "\n".join(done_lines) + "\n\n"
        f"## 进行中事项\n\n" + "\n".join(wip_lines) + "\n\n"
        f"## 下周计划\n\n- 推进进行中任务并复盘本周记录\n\n"
        f"## 风险与卡点\n\n" + "\n".join(risk_lines)
    )


def render_monthly_report(
    month: str,
    start_date: str,
    end_date: str,
    records: list[dict[str, Any]],
    done_tasks: list[dict[str, Any]],
    resolved_problems: list[dict[str, Any]],
    projects: list[dict[str, Any]],
) -> str:
    """Pure function: aggregate monthly report."""
    proj_lines = [
        f"### {p['name']}\n- 状态：{p['status']} | 进度：{p['progress_percent']}% ({p['done_tasks']}/{p['total_tasks']})"
        for p in projects
    ] or ["- 暂无活跃项目"]
    achievement_lines = [f"- {t['title']}" for t in done_tasks] or ["- 暂无完成任务"]
    problem_lines = [f"- {pr['title']}（已解决）" for pr in resolved_problems] or ["- 暂无已解决问题"]

    return (
        f"## 月度概要\n\n{month}（{start_date} ~ {end_date}）工作月报汇总。\n\n"
        f"## 项目进展\n\n" + "\n\n".join(proj_lines) + "\n\n"
        f"## 关键成果\n\n" + "\n".join(achievement_lines) + "\n\n"
        f"## 问题与解决\n\n" + "\n".join(problem_lines) + "\n\n"
        f"## 下月规划\n\n- 持续推进重点项目里程碑\n\n"
        f"## 数据统计\n\n"
        f"- 工作记录数：{len(records)}\n"
        f"- 完成任务数：{len(done_tasks)}\n"
        f"- 解决问题数：{len(resolved_problems)}"
    )


def render_project_report(
    project: dict[str, Any],
    records: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    problems: list[dict[str, Any]],
) -> str:
    """Pure function: render project stage summary."""
    done = [t for t in tasks if t["status"] == "done"]
    open_t = [t for t in tasks if t["status"] in ("todo", "doing")]
    return (
        f"## 项目概览\n\n- 项目名称：{project['name']}\n- 当前状态：{project['status']}\n- 总体描述：{project.get('description', '')}\n\n"
        f"## 已完成任务（{len(done)}）\n\n" + ("\n".join(f"- {t['title']}" for t in done) or "- 暂无") + "\n\n"
        f"## 待办与进行中任务（{len(open_t)}）\n\n" + ("\n".join(f"- [{t['priority']}] {t['title']}" for t in open_t) or "- 暂无") + "\n\n"
        f"## 关键工作记录（{len(records)}）\n\n" + ("\n".join(f"- [{r['record_date']}] {r.get('title') or r['id'][:8]}" for r in records) or "- 暂无") + "\n\n"
        f"## 关联问题（{len(problems)}）\n\n" + ("\n".join(f"- [{p['status']}] {p['title']}" for p in problems) or "- 暂无")
    )


def render_progress(summary):
    """No model calls, write-backs, plugin logs or off-project content."""
    tasks = {item["id"]: item for item in summary["tasks"]}
    lines = ["", "", "## 阶段进展", "",
             f"- 截至 {summary['as_of']}，近 7 个自然日新增或补记到该时段的记录 {summary['recent_records']} 条",
             f"- 已完成里程碑 {summary['milestones_done']}/{summary['milestones_total']}，等待前置任务 {len(summary['waiting'])} 项"]
    if summary["plan"]["goal"]:
        lines.append("- 目标：" + " ".join(summary["plan"]["goal"].splitlines()))
    for label, items in (("任务", summary["tasks"]), ("问题", summary["problems"])):
        for item in items:
            if item["status"] == "cancelled" or not (item["records"] or item["changes"]):
                continue
            text = f"- {label}「{item['title']}」· {item['status']} · {len(item['records'])} 条记录"
            if item["records"]:
                last = item["records"][0]
                text += f" · 最近 {last['date']} {last['title'] or last['id'][:8]}"
            if item["changes"]:
                change = item["changes"][0]
                text += f" · {change['timestamp'][:10]} {change['before']} → {change['after']}"
            lines.append(text)
    lines.extend(["", "## 风险与阻塞", ""])
    lines.extend([f"- {a['reason']} · {a['title']}" for a in summary["alerts"]] or ["- 未发现当前规则覆盖的风险"])
    lines.extend(["", "## 下一阶段建议", ""])
    for key in summary["ready"]:
        t = tasks[key]
        lines.append(f"- [{t['priority']}] {t['title']} · {t['due'] or '未排期'}")
    if not summary["ready"]:
        lines.append("- 先核对阻塞与未解决问题" if summary["alerts"] else "- 暂无可推进任务，核对结项条件")
    return "\n".join(lines)


class ReportService:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.md = MarkdownRepo(settings.root_path, db.maintenance_gate)

    def _build_fm(self, row: dict[str, Any]) -> dict[str, Any]:
        fm: dict[str, Any] = {
            "id": row["id"],
            "type": "report",
            "report_type": row["type"],
            "report_date": row["report_date"],
            "version": row["version"],
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        if row.get("start_date"):
            fm["start_date"] = row["start_date"]
        if row.get("end_date"):
            fm["end_date"] = row["end_date"]
        if row.get("project_id"):
            fm["project_id"] = row["project_id"]
        return fm

    def _save_report(
        self,
        existing: dict[str, Any] | None,
        report_type: str,
        report_date: str,
        file_path: str,
        content: str,
        status: str,
        source_label: str,
        sources: dict | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        project_id: str | None = None,
        force_new_version: bool = False,
        expected_version: int | None = None,
        verify_sources=None,
    ) -> dict[str, Any]:
        with mutation(self, "report.save_report") as batch:
            with self.db.read_conn() as conn:
                current = ReportRepo.get_by_path(conn, file_path)
                if report_type == "project":
                    pid = project_id or (existing or {}).get("project_id")
                    project = ProjectRepo.get_by_id(conn, pid) if pid else None
                    if not project or not file_path.startswith(f"projects/{project['slug']}/summaries/"):
                        raise AppError("E-4007", "项目已变更，报告未保存，请刷新", status_code=409)
            # A legacy editor can make the first edit only. Later writes must identify their base.
            if source_label == "manual-edited" and existing and expected_version is None:
                expected_version = 1
            if expected_version is not None and (not current or current["version"] != expected_version):
                raise AppError("E-4007", "报告版本已变化，请复制草稿，刷新后核对最新版本", 409)
            if current != existing:
                raise AppError("E-4007", "报告已变更，请刷新后重试", status_code=409)
            if not existing and batch.target(file_path).exists():
                raise AppError("E-4007", "未登记的报告文件已存在", status_code=409)
            if existing and existing["status"] == "edited" and not force_new_version and status != "edited":
                _, old_content = self.md.read_entity(existing["file_path"])
                return {
                    **existing,
                    "content": old_content,
                    "confirm_required": True,
                    "message": "当前报告已有人工编辑版本，确认重新生成将创建新版本而不覆盖历史修改。",
                }

            ts = now_iso(self.settings.tz)
            if existing:
                old_fm, old_body = self.md.read_entity(existing["file_path"])
                new_ver = existing["version"] + 1
                row = {
                    **existing,
                    "version": new_ver,
                    "report_date": report_date,
                    "start_date": start_date if start_date is not None else existing["start_date"],
                    "end_date": end_date if end_date is not None else existing["end_date"],
                    "status": status,
                    "file_path": file_path,
                    "updated_at": ts,
                }
                if source_label == "manual-edited":
                    sources = old_fm.get("generation_sources")
                fm = self._build_fm(row)
                if sources is not None:
                    fm["generation_sources"] = sources
                batch.entity(file_path, fm, content)
                with batch.transaction() as conn:
                    if verify_sources:
                        verify_sources(conn)
                    snap_path = f"versions/{existing['id']}/v{existing['version']}.md"
                    if batch.target(snap_path).exists():
                        raise AppError("E-4007", "历史版本文件冲突", status_code=409)
                    batch.entity(snap_path, old_fm, old_body)
                    RecordRepo.add_version(
                        conn,
                        "report",
                        existing["id"],
                        existing["version"],
                        snap_path,
                        f"第 {existing['version']} 版留存",
                        "manual-edited" if existing["status"] == "edited" else "auto-generated",
                        ts,
                    )
                    ReportRepo.update(conn, existing["id"], row)
                    ReportRepo.sync_fts(conn, existing["id"], f"{report_type} {report_date}", content)
            else:
                rep_id = str(uuid.uuid4())
                row = {
                    "id": rep_id,
                    "type": report_type,
                    "report_date": report_date,
                    "start_date": start_date,
                    "end_date": end_date,
                    "project_id": project_id,
                    "version": 1,
                    "status": status,
                    "file_path": file_path,
                    "created_at": ts,
                    "updated_at": ts,
                }
                fm = self._build_fm(row)
                if sources is not None:
                    fm["generation_sources"] = sources
                batch.entity(file_path, fm, content)
                with batch.transaction() as conn:
                    if verify_sources:
                        verify_sources(conn)
                    ReportRepo.insert(conn, row)
                    ReportRepo.sync_fts(conn, rep_id, f"{report_type} {report_date}", content)

            return {**row, "content": content, "confirm_required": False}

    def generate_daily(self, date_str: str | None = None, force_new_version: bool = False, expected_version: int | None = None) -> dict[str, Any]:
        target_date = date_str or today_str(self.settings.tz)
        with self.db.read_conn() as conn:
            existing = ReportRepo.get_daily(conn, target_date)
            records, _ = RecordRepo.list_records(
                conn, start_date=target_date, end_date=target_date, page=1, page_size=-1
            )
            for r in records:
                try:
                    _, body = self.md.read_entity(r["file_path"])
                    r["excerpt"] = body[:120]
                except AppError:
                    r["excerpt"] = ""

            all_tasks, _ = TaskRepo.list_tasks(conn, page=1, page_size=-1)
            done_tasks = [
                t for t in all_tasks
                if t["status"] == "done" and (t.get("completed_at") or "").startswith(target_date)
            ]
            doing_tasks = [t for t in all_tasks if t["status"] == "doing"]
            todo_tasks = [t for t in all_tasks if t["status"] == "todo"]

            all_probs, _ = ProblemRepo.list_problems(conn, page=1, page_size=-1)
            resolved_probs = [
                p for p in all_probs
                if p["status"] == "resolved" and (p.get("resolved_at") or "").startswith(target_date)
            ]
            open_probs = [p for p in all_probs if p["status"] in ("open", "investigating")]

        content = render_daily_report(
            target_date, records, done_tasks, doing_tasks, todo_tasks, resolved_probs, open_probs
        )
        return self._save_report(
            existing=existing,
            report_type="daily",
            report_date=target_date,
            file_path=f"reports/daily/{target_date}.md",
            content=content,
            status="draft",
            sources=_sources(record=records, task=done_tasks + doing_tasks + todo_tasks[:8],
                             problem=resolved_probs + open_probs),
            source_label="auto-generated",
            expected_version=expected_version,
            force_new_version=force_new_version,
        )

    def get_daily(self, target_date: str) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            row = ReportRepo.get_daily(conn, target_date)
            if not row:
                raise AppError("E-2001", f"{target_date} 日报尚未生成", status_code=404)
            versions = RecordRepo.list_versions(conn, "report", row["id"])
        _, content = self.md.read_entity(row["file_path"])
        return {**row, "content": content, "versions": versions}

    def edit_daily(self, target_date: str, content: str, expected_version: int | None = None) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            existing = ReportRepo.get_daily(conn, target_date)
        return self._save_report(
            existing=existing,
            report_type="daily",
            report_date=target_date,
            file_path=f"reports/daily/{target_date}.md",
            content=content,
            status="edited",
            source_label="manual-edited",
            expected_version=expected_version,
            force_new_version=True,
        )

    def generate_weekly(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        force_new_version: bool = False,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        if not start_date or not end_date:
            s, e = week_bounds(None, self.settings.tz)
            start_date = start_date or s
            end_date = end_date or e
        if start_date > end_date:
            raise AppError("E-3001", "周报开始日期不能晚于结束日期", status_code=400)
        week_label = iso_week_id(start_date)
        file_path = f"reports/weekly/{week_label}.md"

        with self.db.read_conn() as conn:
            existing = ReportRepo.get_by_path(conn, file_path)
            records, _ = RecordRepo.list_records(
                conn, start_date=start_date, end_date=end_date, page=1, page_size=-1
            )
            all_tasks, _ = TaskRepo.list_tasks(conn, page=1, page_size=-1)
            done_tasks = [
                t for t in all_tasks
                if t["status"] == "done" and start_date <= (t.get("completed_at") or "")[:10] <= end_date
            ]
            doing_tasks = [t for t in all_tasks if t["status"] == "doing"]
            all_probs, _ = ProblemRepo.list_problems(conn, page=1, page_size=-1)
            resolved_probs = [
                p for p in all_probs
                if p["status"] == "resolved" and start_date <= (p.get("resolved_at") or "")[:10] <= end_date
            ]
            open_probs = [p for p in all_probs if p["status"] != "resolved"]

            daily, _ = ReportRepo.list_reports(
                conn, report_type="daily", start_date=start_date, end_date=end_date, sort="report_date", page_size=-1
            )

        content = render_weekly_report(
            start_date, end_date, records, done_tasks, doing_tasks, resolved_probs, open_probs
        )
        if daily:
            content += "\n\n## 日报素材"
            for item in daily:
                _, body = self.md.read_entity(item["file_path"])
                content += f"\n\n### {item['report_date']}\n\n" + "\n".join("> " + line for line in body.splitlines())
        return self._save_report(
            existing=existing,
            report_type="weekly",
            report_date=end_date,
            file_path=file_path,
            content=content,
            status="draft",
            sources=_sources(record=records, task=done_tasks + doing_tasks,
                             problem=resolved_probs + open_probs, report=daily),
            source_label="auto-generated",
            start_date=start_date,
            end_date=end_date,
            expected_version=expected_version,
            force_new_version=force_new_version,
        )

    def generate_monthly(self, month: str | None = None, force_new_version: bool = False, expected_version: int | None = None) -> dict[str, Any]:
        m = month or today_str(self.settings.tz)[:7]
        start_date, end_date = month_bounds(m)
        file_path = f"reports/monthly/{m}.md"

        with self.db.read_conn() as conn:
            existing = ReportRepo.get_by_path(conn, file_path)
            records, _ = RecordRepo.list_records(
                conn, start_date=start_date, end_date=end_date, page=1, page_size=-1
            )
            all_tasks, _ = TaskRepo.list_tasks(conn, page=1, page_size=-1)
            done_tasks = [
                t for t in all_tasks
                if t["status"] == "done" and start_date <= (t.get("completed_at") or "")[:10] <= end_date
            ]
            all_probs, _ = ProblemRepo.list_problems(conn, page=1, page_size=-1)
            resolved_probs = [
                p for p in all_probs
                if p["status"] == "resolved" and start_date <= (p.get("resolved_at") or "")[:10] <= end_date
            ]
            projects = ProjectRepo.list_projects(conn)

        content = render_monthly_report(
            m, start_date, end_date, records, done_tasks, resolved_probs, projects
        )
        return self._save_report(
            existing=existing,
            report_type="monthly",
            report_date=end_date,
            file_path=file_path,
            content=content,
            status="draft",
            sources=_sources(record=records, task=done_tasks, problem=resolved_probs, project=projects),
            source_label="auto-generated",
            start_date=start_date,
            end_date=end_date,
            expected_version=expected_version,
            force_new_version=force_new_version,
        )

    def generate_project_report(self, project_id: str, force_new_version: bool = False, expected_version: int | None = None) -> dict[str, Any]:
        today = today_str(self.settings.tz)
        with self.db.write_lock, self.db.read_conn() as conn:
            conn.execute("BEGIN")
            proj, records, tasks, problems, summary = project_snapshot(conn, project_id, self.md, today)
            file_path = f"projects/{proj['slug']}/summaries/latest-summary.md"
            existing = ReportRepo.get_by_path(conn, file_path)

        content = render_project_report(proj, records, tasks, problems) + render_progress(summary)
        return self._save_report(
            existing=existing,
            report_type="project",
            report_date=today,
            file_path=file_path,
            content=content,
            status="draft",
            sources=_sources(record=records, task=[t for t in tasks if t['status'] != 'cancelled'],
                             problem=problems, project=[proj]),
            source_label="auto-generated",
            project_id=project_id,
            expected_version=expected_version,
            force_new_version=force_new_version,
        )

    def list_reports(
        self,
        report_type: str | None = None,
        project_id: str | None = None,
        status: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        q: str | None = None,
        sort: str = "-report_date",
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        with self.db.read_conn() as conn:
            return ReportRepo.list_reports(
                conn,
                report_type=report_type,
                project_id=project_id,
                status=status,
                start_date=start_date,
                end_date=end_date,
                q=q,
                sort=sort,
                page=page,
                page_size=page_size,
            )

    def get_report(self, report_id: str) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            row = ReportRepo.get_by_id(conn, report_id)
            if not row:
                raise AppError("E-2001", "报告不存在", status_code=404)
            versions = RecordRepo.list_versions(conn, "report", report_id)
        meta, content = self.md.read_entity(row["file_path"])
        if row["file_path"].startswith("reports/weekly/portfolio-"):
            row["portfolio"] = dict(template=row["file_path"].split("/")[-1].split("-")[1],
                                    project_ids=(meta.get("generation_sources") or {}).get("project", []))
        return {**row, "content": content, "versions": versions}

    def edit_report(self, report_id: str, content: str, expected_version: int | None = None) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            existing = ReportRepo.get_by_id(conn, report_id)
        if not existing:
            raise AppError("E-2001", "报告不存在", status_code=404)
        return self._save_report(
            existing=existing,
            report_type=existing["type"],
            report_date=existing["report_date"],
            file_path=existing["file_path"],
            content=content,
            status="edited",
            source_label="manual-edited",
            expected_version=expected_version,
            force_new_version=True,
        )

    def get_versions(self, report_id: str) -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            if not ReportRepo.get_by_id(conn, report_id):
                raise AppError("E-2001", "报告不存在", status_code=404)
            versions = RecordRepo.list_versions(conn, "report", report_id)
        for v in versions:
            try:
                _, body = self.md.read_entity(v["file_path"])
                v["content"] = body
            except AppError:
                v["content"] = ""
        return versions

    def rollback_version(self, report_id: str, version_number: int, expected_version: int | None = None) -> dict[str, Any]:
        """Restore a report's content to a historical snapshot as a new version."""
        with self.db.read_conn() as conn:
            existing = ReportRepo.get_by_id(conn, report_id)
            if not existing:
                raise AppError("E-2001", "报告不存在", status_code=404, detail=report_id)
            versions = RecordRepo.list_versions(conn, "report", report_id)
        target = next((v for v in versions if v["version_number"] == version_number), None)
        if not target:
            raise AppError("E-2001", "历史版本不存在", status_code=404)
        target_meta, content = self.md.read_entity(target["file_path"])
        if (target_meta.get("id") != report_id or target_meta.get("report_type") != existing["type"]
                or target_meta.get("version") != version_number or not target_meta.get("report_date")):
            raise AppError("E-4007", "报告快照身份或日期不完整，请核对原件", 409)
        try:
            day = date.fromisoformat(target_meta["report_date"])
            if existing["type"] in ("weekly", "monthly"):
                start = date.fromisoformat(target_meta["start_date"])
                end = date.fromisoformat(target_meta["end_date"])
                if start > end or end != day:
                    raise ValueError("period")
        except (KeyError, TypeError, ValueError) as exc:
            raise AppError("E-4007", "历史报告日期或周期异常，无法安全回滚", 409) from exc
        return self._save_report(
            existing=existing,
            report_type=existing["type"],
            report_date=target_meta["report_date"],
            file_path=existing["file_path"],
            content=content,
            status="edited",
            source_label=f"rollback-v{version_number}",
            sources=target_meta.get("generation_sources"),
            start_date=target_meta.get("start_date"),
            end_date=target_meta.get("end_date"),
            project_id=existing.get("project_id"),
            expected_version=expected_version,
            force_new_version=True,
        )

    def export_markdown(self, report_id: str) -> tuple[str, str]:
        with self.db.read_conn() as conn:
            row = ReportRepo.get_by_id(conn, report_id)
        if not row:
            raise AppError("E-2001", "报告不存在", status_code=404)
        raw = self.md.read_raw(row["file_path"])
        filename = f"{row['type']}-{row['report_date']}.md"
        return filename, raw

    def delete_report(self, report_id: str) -> dict[str, Any]:
        """Permanently delete a report, its Markdown file, versions, and share links."""
        with mutation(self, "report.delete_report") as batch:
            with self.db.read_conn() as conn:
                row = ReportRepo.get_by_id(conn, report_id)
            if not row:
                raise AppError("E-2001", "报告不存在", status_code=404, detail=report_id)

            folder = batch.target(f"versions/{report_id}")
            batch.put(row["file_path"], None)
            with batch.transaction() as conn:
                for version in RecordRepo.list_versions(conn, "report", report_id):
                    path = version["file_path"]
                    if batch.target(path).parent != folder:
                        raise AppError("E-4007", "版本路径不符", status_code=409)
                    batch.put(path, None)
                ReportRepo.delete_report(conn, report_id)
            try:
                if folder.is_dir():
                    folder.rmdir()
            except OSError:
                logger.warning("报告已删除，保留无法移除的目录")
            return {"id": report_id, "deleted": True}

    def ai_polish(
        self, report_id: str, style: str = "concise", instructions: str = ""
    ) -> dict[str, Any]:
        """Generate a read-only AI-polished preview of a report without altering DB or disk."""
        with self.db.read_conn() as conn:
            row = ReportRepo.get_by_id(conn, report_id)
        if not row:
            raise AppError("E-2001", "报告不存在", status_code=404)

        _, original_content = self.md.read_entity(row["file_path"])
        style_desc = _POLISH_STYLE_PROMPTS.get(style, _POLISH_STYLE_PROMPTS["concise"])
        system_prompt = (
            "你是个人工作复盘与报告润色助手。请根据指定风格润色用户的工作报告，输出 Markdown 格式。\n"
            f"目标风格：{style_desc}\n"
            "严格约束：严禁虚构项目名称、量化数字或原文未记录的工作成果；仅基于原始报告内容重组和精炼表达。"
        )
        user_parts = [
            f"报告类型：{row['type']} | 报告日期：{row['report_date']} | 目标风格：{style}",
        ]
        clean_instructions = (instructions or "").strip()
        if clean_instructions:
            user_parts.append(f"额外润色要求：{clean_instructions}")
        user_parts.append(f"原始报告正文：\n\n{original_content[:6000]}")

        chat_res = LLMService(self.settings).chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": "\n\n".join(user_parts)},
            ],
            temperature=0.3,
            timeout=30.0,
        )
        if not chat_res["available"] or chat_res["content"] is None:
            return {
                "available": False,
                "report_id": report_id,
                "style": style,
                "original_content": original_content,
                "polished_content": original_content,
                "message": chat_res["message"],
            }
        return {
            "available": True,
            "report_id": report_id,
            "style": style,
            "original_content": original_content,
            "polished_content": chat_res["content"],
            "message": "ok",
        }

    def generation_sources(self, report_id, page):
        from app.repositories.search_repo import _SOURCES

        with self.db.read_conn() as conn:
            conn.execute("BEGIN")
            row = ReportRepo.get_by_id(conn, report_id)
            if not row:
                raise AppError("E-2001", "报告不存在", 404)
            meta, _ = self.md.read_entity(row["file_path"])
            if meta.get("id") != report_id or str(meta.get("version")) != str(row["version"]):
                raise AppError("E-4007", "报告文件与版本不一致，请刷新核对", 409)
            sources = meta.get("generation_sources")
            if sources is None:
                return {"known": False, "items": [], "total": 0}
            catalog = {k: v[:2] for k, v in _SOURCES.items()}
            catalog["project"] = ("projects", "e.name")
            if (not isinstance(sources, dict) or any(
                    k not in catalog or not isinstance(ids, list) or
                    any(not isinstance(key, str) or not key for key in ids)
                    for k, ids in sources.items())):
                raise AppError("E-4009", "报告来源格式异常", 409)
            pairs = [(k, key) for k, ids in sources.items() for key in ids]
            section = pairs[(page - 1) * 30:page * 30]
            labels = {}
            for kind, (table, title) in catalog.items():
                keys = [key for k, key in section if k == kind]
                if not keys:
                    continue
                sql = f"SELECT e.id, {title} FROM {table} e WHERE e.id IN ({','.join('?' for _ in keys)})"
                if kind != "report":
                    sql += " AND e.is_deleted=0"
                labels.update({(kind, r[0]): r[1] for r in conn.execute(sql, keys)})
            items = [{"kind": k, "id": key, "title": labels.get((k, key)), "available": (k, key) in labels}
                     for k, key in section]
            return {"known": True, "items": items, "total": len(pairs), "version": row["version"]}
