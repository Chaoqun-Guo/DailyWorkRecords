"""Business logic for Projects, Milestones, Timeline, and Summaries."""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any

from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.services.file_batch import mutation
from app.services.project_activity import changed, check_dependencies, transitions
from app.repositories.knowledge_repo import KnowledgeRepo
from app.repositories.markdown_repo import MarkdownRepo
from app.repositories.problem_repo import ProblemRepo
from app.repositories.project_repo import ProjectRepo
from app.repositories.record_repo import RecordRepo
from app.repositories.task_repo import TaskRepo
from app.schemas.project import (
    MilestoneAlignment,
    MilestoneCreate,
    MilestoneUpdate,
    ProjectCreate,
    ProjectPlan,
    ProjectSummaryCreate,
    ProjectUpdate,
)
from app.utils.time_utils import now_iso, today_str

# Internal aggregate queries use SQLite LIMIT -1 to include every page.
logger = logging.getLogger("worklog.services.projects")


def _slugify(name: str) -> str:
    ascii_slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if ascii_slug:
        return ascii_slug[:48]
    return f"proj-{uuid.uuid4().hex[:8]}"


class ProjectService:
    def __init__(self, db: Database, settings: Settings, *, allow_task_alignment: bool = False) -> None:
        self._allow_task_alignment = allow_task_alignment
        self.db = db
        self.settings = settings
        self.md = MarkdownRepo(settings.root_path, db.maintenance_gate)

    def _frontmatter(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "type": "project",
            "name": row["name"],
            "title": row["name"],
            "slug": row["slug"],
            "description": row["description"],
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "archived_at": row.get("archived_at") or "",
        }

    def _write_milestones_file(self, batch, slug: str, milestones: list[dict[str, Any]]) -> None:
        lines = ["# 项目里程碑\n"]
        for m in milestones:
            mark = "x" if m["status"] == "completed" else " "
            src_type = m.get("source_type") or "custom"
            src_id = m.get("source_id") or ""
            src_part = f", src={src_type}:{src_id}" if src_type != "custom" and src_id else ""
            date_part = f" | 目标: {m['target_date']}" if m.get("target_date") else ""
            lines.append(
                f"- [{mark}] {m['title']} (id={m['id']}, status={m['status']}{src_part}{date_part})"
            )
            if m.get("description"):
                lines.append(f"  - {m['description']}")
        batch.put(f"projects/{slug}/milestones.md", ("\n".join(lines) + "\n").encode())

    def create_project(self, req: ProjectCreate, *, on_task=None) -> dict[str, Any]:
        staged_tasks = []
        with mutation(self, "project.create_project") as batch:
            if not req.name.strip():
                raise AppError("E-3001", "项目名称不能为空", status_code=422)
            proj_id = str(uuid.uuid4())
            slug = (req.slug or _slugify(req.name)).strip().lower()
            if not re.match(r"^[a-z0-9][a-z0-9\-_]*$", slug):
                slug = _slugify(slug)

            with self.db.read_conn() as conn:
                if ProjectRepo.get_by_slug(conn, slug):
                    raise AppError("E-2002", f"项目 slug '{slug}' 已存在", status_code=409)

            ts = now_iso(self.settings.tz)
            file_path = f"projects/{slug}/README.md"
            row = {
                "id": proj_id,
                "name": req.name.strip(),
                "slug": slug,
                "description": req.description,
                "status": req.status,
                "created_at": ts,
                "updated_at": ts,
                "archived_at": ts if req.status == "archived" else None,
                "file_path": file_path,
            }
            body = req.content or f"## 项目背景与目标\n\n{req.description}".strip()
            if batch.target(file_path).exists():
                raise AppError("E-4007", "项目文件已存在，请改用其他标识", status_code=409)
            batch.entity(file_path, self._frontmatter(row), body)
            with batch.transaction() as conn:
                ProjectRepo.insert(conn, row)
                if req.template != "blank":
                    from app.services.task_service import TaskService
                    from app.schemas.task import TaskCreate
                    stages = ("确认范围", "开发与验证", "交付复盘") if req.template == "delivery" else ("文献调研", "实验分析", "整理结论")
                    tasks = TaskService(self.db, self.settings)
                    for title in stages:
                        staged_tasks.append(tasks.stage_create(batch, conn, TaskCreate(title=title, project_id=proj_id)))
                    milestone = dict(id=str(uuid.uuid4()), project_id=proj_id, title=stages[-1],
                                     description="", status="pending", target_date=None,
                                     completed_at=None, created_at=ts, updated_at=ts,
                                     source_type="custom", source_id=None)
                    ProjectRepo.insert_milestone(conn, milestone)
                    self._write_milestones_file(batch, slug, [milestone])
            logger.info("Project created", extra={"data": {"project_id": proj_id, "slug": slug}})
            result = self.get_project(proj_id)
        if on_task:
            for task in staged_tasks:
                on_task(task)
        return result

    def list_projects(self, status: str | None = None, sort: str = "-updated_at",
                      *, include_follow_up: bool = False) -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            today = today_str(self.settings.tz) if include_follow_up else None
            if today:
                conn.execute("BEGIN")
            rows = ProjectRepo.list_projects(conn, status=status, sort=sort, follow_up_day=today)
            if today:
                self._dashboard(conn, rows, today)
            return rows

    @staticmethod
    def _dashboard(conn, rows, today):
        from collections import defaultdict
        from datetime import date, timedelta
        import json

        owners = defaultdict(set)
        for pid, key in conn.execute("SELECT project_id,id FROM tasks WHERE is_deleted=0 AND project_id IS NOT NULL"):
            owners[pid].add(key)
        logs = dict(conn.execute("SELECT key,value FROM app_config WHERE key LIKE 'project.activity:%'"))
        dates = [str(date.fromisoformat(today) - timedelta(days=i)) for i in reversed(range(14))]
        for row in rows:
            pid, counts = row["id"], row["follow_up"]
            health = ("overdue" if counts["overdue"] else "attention" if counts["issues"] or counts["upcoming"]
                      else "normal" if counts["tasks"] or counts["milestones"] else "clear")
            daily = {day: {"day":day, "done":0, "reopened":0} for day in dates}
            entries = json.loads(logs.get("project.activity:"+pid, "[]"))
            for event in entries:
                point = daily.get(event["timestamp"][:10])
                if not point or event["kind"] != "task" or event["id"] not in owners[pid]:
                    continue
                point["done"] += int(event["after"] == "done")
                point["reopened"] += int(event["before"] == "done")
            row["dashboard"] = dict(health=health, history=list(daily.values()), limited=len(entries) >= 500)

    @staticmethod
    def _alignment_target(milestone: dict[str, Any]) -> str | None:
        target = {"done": "completed", "todo": "pending", "doing": "pending"}.get(milestone["task_status"])
        return target if target != milestone["status"] else None

    def _milestones(self, conn, project_id: str) -> list[dict[str, Any]]:
        if not self._allow_task_alignment:
            return ProjectRepo.list_milestones(conn, project_id)
        items = ProjectRepo.list_milestones(conn, project_id, with_tasks=True)
        for item in items:
            item["align_to"] = self._alignment_target(item)
        return items

    @staticmethod
    def _read_plan(meta):
        try:
            return ProjectPlan.model_validate(meta.get("plan", {}))
        except ValueError as exc:
            raise AppError("E-4007", "项目计划格式异常，请核对原件", status_code=409) from exc

    def require_project(self, project_id):
        with self.db.read_conn() as conn:
            if not ProjectRepo.get_by_id(conn, project_id):
                raise AppError("E-2001", "项目不存在", status_code=404)

    def list_milestones(self, project_id: str) -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            if not ProjectRepo.get_by_id(conn, project_id):
                raise AppError("E-2001", "项目不存在", status_code=404)
            return self._milestones(conn, project_id)

    def get_project(self, project_id: str) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            row = ProjectRepo.get_by_id(conn, project_id)
            if not row:
                raise AppError("E-2001", "项目不存在", status_code=404, detail=project_id)
            milestones = self._milestones(conn, project_id)
            tasks, _ = TaskRepo.list_tasks(conn, project_id=project_id, page=1, page_size=-1)
        try:
            meta, body = self.md.read_entity(row["file_path"])
        except AppError:
            raise AppError("E-4007", "项目文档读取失败，请核对原件", status_code=409)
        plan = self._read_plan(meta)
        done_t = sum(1 for t in tasks if t["status"] == "done")
        total_t = len(tasks)
        return {
            **row,
            "is_deleted": bool(row.get("is_deleted", 0)),
            "content": body,
            "milestones": milestones,
            "plan": plan.model_dump(),
            "today": today_str(self.settings.tz),
            "total_tasks": total_t,
            "done_tasks": done_t,
            "progress_percent": round((done_t / total_t) * 100) if total_t > 0 else 0,
        }

    def review_plan(self, project_id, request):
        from datetime import date
        from app.services.project_activity import capture_baseline, plan_review, schedule, revision_of

        def load(conn):
            row = ProjectRepo.get_by_id(conn, project_id)
            if not row:
                raise AppError("E-2001", "项目不存在", 404)
            from app.utils.markdown_utils import parse_markdown
            raw = self.md.resolve_rel(row["file_path"]).read_bytes()
            meta, _ = parse_markdown(raw.decode("utf-8"))
            # Keep original line endings and blank lines in the document body.
            delimiter = re.search(rb"\r?\n---(?:\r?\n|$)", raw)
            if not delimiter:
                raise AppError("E-4007", "项目文件头不完整", 409)
            body = raw[delimiter.end():]
            plan = self._read_plan(meta)
            items, _ = TaskRepo.list_tasks(conn, project_id=project_id, page_size=-1)
            tasks = {t["id"]: t for t in items}
            day = date.fromisoformat(today_str(self.settings.tz))
            timing = schedule(plan, tasks, day)
            review = plan_review(plan, meta.get("baseline"), tasks, timing, day, project_id)
            if meta.get("id") != project_id or request.revision != review["revision"]:
                raise AppError("E-4007", "项目或任务已变化，请刷新后重新核对", 409)
            return row, meta, raw, body, plan, tasks, day, timing

        def simulate(plan, tasks, day):
            if not request.estimates or any(
                tasks.get(k, {}).get("status") not in ("todo", "doing") for k in request.estimates
            ):
                raise AppError("E-3001", "请选择当前项目待办或进行中的任务", 422)
            for key, value in request.estimates.items():
                if value is None:
                    plan.durations.pop(key, None)
                else:
                    plan.durations[key] = value
            if len(plan.durations) > 5000:
                raise AppError("E-3001", "估时数量超限", 422)
            return dict(schedule=schedule(plan, tasks, day),
                        confirmation=revision_of([request.revision, request.estimates]))

        if request.action == "simulate":
            with self.db.write_lock, self.db.read_conn() as conn:
                conn.execute("BEGIN")
                _, _, _, _, plan, tasks, day, _ = load(conn)
                return simulate(plan, tasks, day)
        with mutation(self, "project.planning") as batch, batch.transaction() as conn:
            row, meta, raw, body, plan, tasks, day, timing = load(conn)
            ts = now_iso(self.settings.tz)
            if request.action == "apply":
                preview = simulate(plan, tasks, day)
                if request.confirmation != preview["confirmation"]:
                    raise AppError("E-4007", "请重新模拟后再应用", 409)
                meta.setdefault("plan", {})["durations"] = plan.durations
            elif request.action == "repair" and request.confirmation == "REPAIR" and not request.estimates:
                from app.services.project_activity import stale_plan_items
                stale = stale_plan_items(plan, tasks)
                if not stale:
                    raise AppError("E-4007", "无待修复计划项", 409)
                # Preserve even unknown metadata. Only remove the previewed orphan keys.
                for item in stale:
                    del meta["plan"][item["field"]][item["key"]]
                self._read_plan(meta)
            elif request.action == "baseline" and request.confirmation == "BASELINE" and not request.estimates:
                meta["baseline"] = capture_baseline(plan, tasks, timing, ts)
            else:
                raise AppError("E-3001", "请先核对本次操作并明确确认", 422)
            updated = {**row, "updated_at": ts}
            meta["updated_at"] = ts
            from app.utils.markdown_utils import dump_markdown
            path = row["file_path"]
            batch.put(path, dump_markdown(meta, "").encode() + body)
            if path in batch.changes and batch.changes[path][0] != raw:
                raise AppError("E-4007", "项目文件已改变，请刷新后重试", 409)
            ProjectRepo.update(conn, project_id, updated)
        return {"saved": True}

    def update_project(self, project_id: str, req: ProjectUpdate) -> dict[str, Any]:
        with mutation(self, "project.update_project") as batch:
            with self.db.read_conn() as conn:
                existing = ProjectRepo.get_by_id(conn, project_id)
            if not existing:
                raise AppError("E-2001", "项目不存在", status_code=404, detail=project_id)
            meta, old_body = self.md.read_entity(existing["file_path"])
            old_plan = self._read_plan(meta)
            if ((req.expected_content is not None and req.expected_content != old_body)
                    or (req.expected_name is not None and req.expected_name != existing["name"])
                    or (req.expected_description is not None and req.expected_description != existing["description"])):
                raise AppError("E-4007", "项目已被修改，请先复制草稿，刷新后核对", status_code=409)
            if meta.get("id") != project_id:
                raise AppError("E-4007", "项目文件标识冲突", status_code=409)
            if req.name is not None and not req.name.strip():
                raise AppError("E-3001", "项目名称不能为空", status_code=422)
            ts = now_iso(self.settings.tz)

            new_status = req.status if req.status is not None else existing["status"]
            archived_at = existing.get("archived_at")
            if new_status == "archived" and existing["status"] != "archived":
                archived_at = ts
            elif new_status != "archived":
                archived_at = None

            updated = {
                **existing,
                "name": req.name.strip() if req.name is not None else existing["name"],
                "description": req.description if req.description is not None else existing["description"],
                "status": new_status,
                "updated_at": ts,
                "archived_at": archived_at,
            }
            new_body = req.content if req.content is not None else old_body
            with batch.transaction() as conn:
                if req.plan is not None:
                    if req.expected_plan and req.expected_plan != old_plan:
                        raise AppError("E-4007", "项目计划已变化，请刷新后重试", status_code=409)
                    if req.plan.predecessors != old_plan.predecessors:
                        tasks, _ = TaskRepo.list_tasks(conn, project_id=project_id, page_size=-1)
                        check_dependencies(req.plan.predecessors, tasks)
                    for field in ("parents", "durations"):
                        if field not in req.plan.model_fields_set:
                            setattr(req.plan, field, getattr(old_plan, field))
                    if req.plan.parents != old_plan.parents or req.plan.durations != old_plan.durations:
                        if not req.expected_plan:
                            raise AppError("E-4007", "请先读取项目计划", 409)
                        tasks, _ = TaskRepo.list_tasks(conn, project_id=project_id, page_size=-1)
                        check_dependencies(req.plan.parents, tasks, "上级任务")
                        if req.plan.durations.keys() - {t["id"] for t in tasks}:
                            raise AppError("E-3001", "估时任务必须来自本项目", 422)
                    meta["plan"] = req.plan.model_dump()
                batch.entity(existing["file_path"], {**meta, **self._frontmatter(updated)}, new_body)
                ProjectRepo.update(conn, project_id, updated)
                changed(conn, "project", existing, updated)
            return self.get_project(project_id)

    def archive_project(self, project_id: str) -> dict[str, Any]:
        return self.update_project(project_id, ProjectUpdate(status="archived"))

    def soft_delete(self, project_id: str) -> None:
        from app.services.trash_service import TrashService
        TrashService(self.db, self.settings).move_project(project_id, restore=False)

    def _resolve_milestone_source(
        self,
        conn: Any,
        project_id: str,
        proj: dict[str, Any],
        req: MilestoneCreate,
    ) -> dict[str, Any]:
        """Resolve and validate milestone fields from an optional source entity."""
        source_type = req.source_type or "custom"
        source_id = (req.source_id or "").strip() or None
        title = req.title.strip()
        description = req.description
        target_date = req.target_date
        status = req.status

        if source_type == "custom":
            if not title:
                raise AppError("E-3001", "里程碑标题不能为空", status_code=400)
            return {
                "title": title,
                "description": description,
                "target_date": target_date,
                "status": status,
                "source_type": "custom",
                "source_id": None,
            }

        if not source_id:
            raise AppError("E-3001", "标记来源里程碑时必须提供源条目 ID", status_code=400)
        if conn.execute("SELECT 1 FROM milestones WHERE project_id=? AND source_id=? AND source_type!='custom'",
                        (project_id, source_id)).fetchone():
            raise AppError("E-2002", "该条目已标记为本项目里程碑", status_code=409)

        if source_type == "task":
            t = TaskRepo.get_by_id(conn, source_id)
            if not t:
                raise AppError("E-2001", "来源任务不存在", status_code=404)
            if t.get("project_id") and t["project_id"] != project_id:
                raise AppError("E-3001", "该任务不属于当前项目", status_code=400)
            title = title or t["title"]
            target_date = target_date or t.get("due_date")
            description = description or f"来源任务：{t['title']}"
            if status == "pending" and t.get("status") == "done":
                status = "completed"
        elif source_type == "record":
            r = RecordRepo.get_by_id(conn, source_id, include_deleted=False)
            if not r:
                raise AppError("E-2001", "来源工作记录不存在", status_code=404)
            if r.get("project_id") and r["project_id"] != project_id:
                raise AppError("E-3001", "该工作记录不属于当前项目", status_code=400)
            fallback = r["title"] or f"工作记录 ({r['record_date']})"
            title = title or fallback
            target_date = target_date or r.get("record_date")
            description = description or f"来源记录：{fallback}"
        elif source_type == "problem":
            pr = ProblemRepo.get_by_id(conn, source_id)
            if not pr:
                raise AppError("E-2001", "来源问题不存在", status_code=404)
            if pr.get("project_id") and pr["project_id"] != project_id:
                raise AppError("E-3001", "该问题不属于当前项目", status_code=400)
            title = title or pr["title"]
            target_date = target_date or ((pr.get("resolved_at") or pr.get("created_at") or "")[:10] or None)
            description = description or f"来源问题：{pr['title']}"
            if status == "pending" and pr.get("status") == "resolved":
                status = "completed"
        elif source_type == "timeline":
            if source_id == project_id:
                title = title or f"创建项目：{proj['name']}"
                target_date = target_date or ((proj.get("created_at") or "")[:10] or None)
                description = description or f"来源时间线：{proj['name']}"
            else:
                r = RecordRepo.get_by_id(conn, source_id, include_deleted=False)
                t = None if r else TaskRepo.get_by_id(conn, source_id)
                pr = None if (r or t) else ProblemRepo.get_by_id(conn, source_id)
                origin = r or t or pr
                if not origin or origin.get("project_id") not in (None, "", project_id):
                    raise AppError("E-3001", "时间线来源不存在或属于其他项目", status_code=400)
                if r:
                    fallback = r["title"] or f"工作记录 ({r['record_date']})"
                    title = title or fallback
                    target_date = target_date or r.get("record_date")
                elif t:
                    title = title or t["title"]
                    target_date = target_date or t.get("due_date")
                    if status == "pending" and t.get("status") == "done":
                        status = "completed"
                elif pr:
                    title = title or pr["title"]
                    target_date = target_date or ((pr.get("resolved_at") or pr.get("created_at") or "")[:10] or None)
                elif not title:
                    raise AppError("E-3001", "来源时间线事件不存在或未提供标题", status_code=400)
                description = description or f"来源时间线：{title}"

        return {
            "title": title,
            "description": description,
            "target_date": target_date,
            "status": status,
            "source_type": source_type,
            "source_id": source_id,
        }

    def add_milestone(self, project_id: str, req: MilestoneCreate) -> dict[str, Any]:
        with mutation(self, "project.add_milestone") as batch:
            with self.db.read_conn() as conn:
                proj = ProjectRepo.get_by_id(conn, project_id)
                if not proj:
                    raise AppError("E-2001", "项目不存在", status_code=404)
                resolved = self._resolve_milestone_source(conn, project_id, proj, req)
            ts = now_iso(self.settings.tz)
            mid = str(uuid.uuid4())
            row = {
                "id": mid,
                "project_id": project_id,
                **resolved,
                "completed_at": ts if resolved["status"] == "completed" else None,
                "created_at": ts,
                "updated_at": ts,
            }
            with batch.transaction() as conn:
                ProjectRepo.insert_milestone(conn, row)
                all_ms = ProjectRepo.list_milestones(conn, project_id)
                self._write_milestones_file(batch, proj["slug"], all_ms)
            return row

    def update_milestone(
        self, project_id: str, milestone_id: str, req: MilestoneUpdate | MilestoneAlignment
    ) -> dict[str, Any]:
        with mutation(self, "project.update_milestone") as batch, batch.transaction() as conn:
            proj = ProjectRepo.get_by_id(conn, project_id)
            if not proj:
                raise AppError("E-2001", "项目不存在", status_code=404)
            align = isinstance(req, MilestoneAlignment)
            if align and not self._allow_task_alignment:
                raise AppError("E-1003", "仅允许从已认证的项目接口对齐任务", status_code=403)
            rows = ProjectRepo.list_milestones(conn, project_id, milestone_id=milestone_id, with_tasks=align)
            if not rows:
                raise AppError("E-2001", "里程碑不存在", status_code=404)
            existing = rows[0]
            if isinstance(req, MilestoneAlignment):
                target = self._alignment_target(existing)
                if (
                    not target or existing["task_status"] != req.task_status
                    or existing["status"] != req.milestone_status
                ):
                    raise AppError("E-2002", "状态已变化或任务无法对齐，请核对最新状态", status_code=409)
                req = MilestoneUpdate(status=target)
                existing.pop("task_status")
            ts = now_iso(self.settings.tz)
            new_status = req.status if req.status is not None else existing["status"]
            completed_at = existing["completed_at"]
            if new_status == "completed" and existing["status"] != "completed":
                completed_at = ts
            elif new_status != "completed":
                completed_at = None

            updated = {
                **existing,
                "title": req.title.strip() if req.title is not None else existing["title"],
                "description": req.description if req.description is not None else existing["description"],
                "target_date": req.target_date if "target_date" in req.model_fields_set else existing["target_date"],
                "status": new_status,
                "completed_at": completed_at,
                "updated_at": ts,
            }
            ProjectRepo.update_milestone(conn, milestone_id, updated)
            changed(conn, "milestone", existing, updated)
            all_ms = ProjectRepo.list_milestones(conn, project_id)
            self._write_milestones_file(batch, proj["slug"], all_ms)
            return updated

    def delete_milestone(self, project_id: str, milestone_id: str) -> dict[str, Any]:
        """Delete a milestone from SQLite and rewrite the project milestones.md file."""
        with mutation(self, "project.delete_milestone") as batch:
            with self.db.read_conn() as conn:
                proj = ProjectRepo.get_by_id(conn, project_id)
                if not proj:
                    raise AppError("E-2001", "项目不存在", status_code=404)
                ms_row = conn.execute(
                    "SELECT id FROM milestones WHERE id = ? AND project_id = ?",
                    (milestone_id, project_id),
                ).fetchone()
            if not ms_row:
                raise AppError("E-2001", "里程碑不存在", status_code=404)

            with batch.transaction() as conn:
                ProjectRepo.delete_milestone(conn, project_id, milestone_id)
                all_ms = ProjectRepo.list_milestones(conn, project_id)
                self._write_milestones_file(batch, proj["slug"], all_ms)
            return {"id": milestone_id, "deleted": True}

    def get_timeline(self, project_id: str) -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            proj = ProjectRepo.get_by_id(conn, project_id)
            if not proj:
                raise AppError("E-2001", "项目不存在", status_code=404)
            records, _ = RecordRepo.list_records(conn, project_id=project_id, page=1, page_size=-1)
            tasks, _ = TaskRepo.list_tasks(conn, project_id=project_id, page=1, page_size=-1)
            problems, _ = ProblemRepo.list_problems(conn, project_id=project_id, page=1, page_size=-1)
            milestones = ProjectRepo.list_milestones(conn, project_id)
            activity = transitions(conn, project_id)

        events: list[dict[str, Any]] = [
            {
                "event_type": "project_created",
                "id": proj["id"],
                "title": f"创建项目：{proj['name']}",
                "timestamp": proj["created_at"],
            }
        ]
        for r in records:
            events.append(
                {
                    "event_type": "record",
                    "id": r["id"],
                    "title": r["title"] or f"工作记录 ({r['record_date']})",
                    "timestamp": r["created_at"],
                }
            )
        for t in tasks:
            events.append(
                {
                    "event_type": "task_done" if t["status"] == "done" else "task",
                    "id": t["id"],
                    "title": f"任务[{t['status']}]：{t['title']}",
                    "timestamp": t["completed_at"] or t["created_at"],
                }
            )
        for pr in problems:
            events.append(
                {
                    "event_type": "problem",
                    "id": pr["id"],
                    "title": f"问题[{pr['status']}]：{pr['title']}",
                    "timestamp": pr["resolved_at"] or pr["created_at"],
                }
            )
        for m in milestones:
            events.append(
                {
                    "event_type": "milestone",
                    "id": m["id"],
                    "title": f"里程碑[{m['status']}]：{m['title']}",
                    "timestamp": m["completed_at"] or m["created_at"],
                }
            )
        titles = {("project", project_id): proj["name"]}
        for kind, rows in (("task", tasks), ("problem", problems), ("milestone", milestones)):
            titles.update({(kind, item["id"]): item["title"] for item in rows})
        for item in activity:
            title = titles.get((item["kind"], item["id"]))
            if title:
                events.append({**item, "event_type": "transition",
                               "title": f"{title} · {item['before']} → {item['after']}"})
        events.sort(key=lambda e: e["timestamp"], reverse=True)
        ms_by_source: dict[tuple[str, str], str] = {}
        ms_by_source_id: dict[str, str] = {}
        for m in milestones:
            s_type = m.get("source_type") or "custom"
            s_id = m.get("source_id")
            if s_type != "custom" and s_id:
                ms_by_source[(s_type, s_id)] = m["id"]
                ms_by_source_id[s_id] = m["id"]

        ev_source_map = {
            "record": "record",
            "task": "task",
            "task_done": "task",
            "problem": "problem",
            "project_created": "timeline",
        }
        for ev in events:
            mapped_type = ev_source_map.get(ev["event_type"])
            matched_ms_id = (
                ms_by_source.get((mapped_type, ev["id"])) or ms_by_source_id.get(ev["id"])
                if mapped_type
                else None
            )
            ev["source_type"] = mapped_type
            ev["is_milestone"] = bool(matched_ms_id)
            ev["milestone_id"] = matched_ms_id
        return events

    def link_knowledge(self, project_id: str, article_id: str):
        return self._knowledge_link(project_id, article_id, remove=False)

    def unlink_knowledge(self, project_id: str, article_id: str, *, expected_role=None):
        return self._knowledge_link(project_id, article_id, remove=True, expected_role=expected_role)

    def _knowledge_link(self, project_id, article_id, *, remove, expected_role=None):
        from app.services.knowledge_service import KnowledgeService

        with mutation(self, "project.knowledge") as batch, batch.transaction() as conn:
            article = KnowledgeRepo.get_by_id(conn, article_id)
            if not article or not ProjectRepo.get_by_id(conn, project_id):
                raise AppError("E-2001", "项目或知识文档不存在", status_code=404)
            clause = "source_type='project' AND source_id=? AND target_type='knowledge' AND target_id=?"
            ids = (project_id, article_id)
            reference = conn.execute("SELECT 1 FROM wikilinks WHERE " + clause, ids).fetchone()
            owner = article["project_id"]
            linked = owner == project_id or bool(reference)
            ts = now_iso(self.settings.tz)
            if remove and not linked:
                raise AppError("E-2001", "项目未关联此文档", status_code=404)
            if remove:
                role = "owner" if owner == project_id else "reference"
                if expected_role and role != expected_role:
                    raise AppError("E-4007", "知识归属已变化，请刷新后重新确认", status_code=409)
                conn.execute("DELETE FROM wikilinks WHERE " + clause, ids)
            if (remove and owner == project_id) or (not remove and not linked and not owner):
                # Retain first assignment for previously unowned articles.
                path = article["file_path"]
                meta, body = self.md.read_entity(path)
                if meta.get("id") != article_id:
                    raise AppError("E-4007", "知识文件标识冲突", status_code=409)
                new_owner = None if remove else project_id
                batch.entity(path, {**meta, "project_id": new_owner or "", "updated_at": ts}, body)
                conn.execute("UPDATE knowledge_articles SET project_id=?,updated_at=? WHERE id=?",
                             (new_owner, ts, article_id))
            elif not remove and not linked:
                conn.execute("""INSERT INTO wikilinks
                    (source_type,source_id,target_type,target_id,target_title,created_at)
                    VALUES('project',?,'knowledge',?,?,?)""", (*ids, article["title"], ts))
        return {"article": KnowledgeService(self.db, self.settings).get_article(article_id),
                **({"unlinked": True} if remove else {"already_linked": linked})}

    def list_summaries(self, project_id: str) -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            project = ProjectRepo.get_by_id(conn, project_id)
        if not project:
            raise AppError("E-2001", "项目不存在", status_code=404)
        directory = self.md.resolve_rel(f"projects/{project['slug']}/summaries")
        summaries = []
        for path in directory.glob("*.md"):
            if path.name == "latest-summary.md" or path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(self.md.root).as_posix()
            meta, body = self.md.read_entity(rel)
            if meta.get("type") == "summary" and meta.get("project_id") == project_id:
                summaries.append({**meta, "content": body, "file_path": rel})
        return sorted(summaries, key=lambda item: (str(item.get("created_at")), item["file_path"]), reverse=True)

    def create_summary(self, project_id: str, req: ProjectSummaryCreate) -> dict[str, Any]:
        with mutation(self, "project.summary") as batch, batch.transaction() as conn:
            proj = ProjectRepo.get_by_id(conn, project_id)
            if not proj:
                raise AppError("E-2001", "项目不存在", status_code=404)
            sid = str(uuid.uuid4())
            ts = now_iso(self.settings.tz)
            rel_path = f"projects/{proj['slug']}/summaries/{sid}.md"
            fm = {
                "id": sid,
                "type": "summary",
                "title": req.title.strip(),
                "project_id": project_id,
                "created_at": ts,
                "updated_at": ts,
            }
            batch.entity(rel_path, fm, req.content)
        return {**fm, "content": req.content, "file_path": rel_path}
