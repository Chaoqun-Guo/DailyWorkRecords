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
from app.repositories.knowledge_repo import KnowledgeRepo
from app.repositories.markdown_repo import MarkdownRepo
from app.repositories.problem_repo import ProblemRepo
from app.repositories.project_repo import ProjectRepo
from app.repositories.record_repo import RecordRepo
from app.repositories.task_repo import TaskRepo
from app.schemas.knowledge import KnowledgeUpdate
from app.schemas.project import (
    MilestoneAlignment,
    MilestoneCreate,
    MilestoneUpdate,
    ProjectCreate,
    ProjectSummaryCreate,
    ProjectUpdate,
)
from app.utils.time_utils import now_iso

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

    def create_project(self, req: ProjectCreate) -> dict[str, Any]:
        with mutation(self, "project.create_project") as batch:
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
            logger.info("Project created", extra={"data": {"project_id": proj_id, "slug": slug}})
            return self.get_project(proj_id)

    def list_projects(self, status: str | None = None, sort: str = "-updated_at") -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            return ProjectRepo.list_projects(conn, status=status, sort=sort)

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
            _, body = self.md.read_entity(row["file_path"])
        except AppError:
            body = ""
        done_t = sum(1 for t in tasks if t["status"] == "done")
        total_t = len(tasks)
        return {
            **row,
            "is_deleted": bool(row.get("is_deleted", 0)),
            "content": body,
            "milestones": milestones,
            "total_tasks": total_t,
            "done_tasks": done_t,
            "progress_percent": round((done_t / total_t) * 100) if total_t > 0 else 0,
        }

    def update_project(self, project_id: str, req: ProjectUpdate) -> dict[str, Any]:
        with mutation(self, "project.update_project") as batch:
            with self.db.read_conn() as conn:
                existing = ProjectRepo.get_by_id(conn, project_id)
            if not existing:
                raise AppError("E-2001", "项目不存在", status_code=404, detail=project_id)
            _, old_body = self.md.read_entity(existing["file_path"])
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
            batch.entity(existing["file_path"], self._frontmatter(updated), new_body)
            with batch.transaction() as conn:
                ProjectRepo.update(conn, project_id, updated)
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
        if ProjectRepo.get_milestone_by_source(conn, project_id, source_type, source_id):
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
                "target_date": req.target_date if req.target_date is not None else existing["target_date"],
                "status": new_status,
                "completed_at": completed_at,
                "updated_at": ts,
            }
            ProjectRepo.update_milestone(conn, milestone_id, updated)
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

    def link_knowledge(self, project_id: str, article_id: str) -> dict[str, Any]:
        """Manually associate an existing knowledge article with a project."""
        with self.db.read_conn() as conn:
            proj = ProjectRepo.get_by_id(conn, project_id)
            if not proj:
                raise AppError("E-2001", "项目不存在", status_code=404)
            art = KnowledgeRepo.get_by_id(conn, article_id)
            if not art:
                raise AppError("E-2001", "知识文档不存在", status_code=404)

        from app.services.knowledge_service import KnowledgeService

        svc = KnowledgeService(self.db, self.settings)
        if art.get("project_id") == project_id:
            return {"article": svc.get_article(article_id), "already_linked": True}
        updated = svc.update_article(article_id, KnowledgeUpdate(project_id=project_id))
        return {"article": updated, "already_linked": False}

    def unlink_knowledge(self, project_id: str, article_id: str) -> dict[str, Any]:
        """Disassociate a knowledge article from a project without deleting it."""
        with self.db.read_conn() as conn:
            proj = ProjectRepo.get_by_id(conn, project_id)
            if not proj:
                raise AppError("E-2001", "项目不存在", status_code=404)
            art = KnowledgeRepo.get_by_id(conn, article_id)
            if not art:
                raise AppError("E-2001", "知识文档不存在", status_code=404)
        if art.get("project_id") != project_id:
            raise AppError("E-2001", "该知识文档未关联到当前项目", status_code=404)

        from app.services.knowledge_service import KnowledgeService

        updated = KnowledgeService(self.db, self.settings).update_article(
            article_id, KnowledgeUpdate(project_id="")
        )
        return {"article": updated, "unlinked": True}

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
        with self.db.read_conn() as conn:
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
        self.md.write_entity(rel_path, fm, req.content)
        return {**fm, "content": req.content, "file_path": rel_path}
