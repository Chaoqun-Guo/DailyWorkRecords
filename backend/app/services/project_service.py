"""Business logic for Projects, Milestones, Timeline, and Summaries."""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any

from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.repositories.markdown_repo import MarkdownRepo
from app.repositories.problem_repo import ProblemRepo
from app.repositories.project_repo import ProjectRepo
from app.repositories.record_repo import RecordRepo
from app.repositories.task_repo import TaskRepo
from app.schemas.project import (
    MilestoneCreate,
    MilestoneUpdate,
    ProjectCreate,
    ProjectSummaryCreate,
    ProjectUpdate,
)
from app.utils.file_utils import atomic_write_text, safe_join
from app.utils.time_utils import now_iso

logger = logging.getLogger("worklog.services.projects")


def _slugify(name: str) -> str:
    ascii_slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if ascii_slug:
        return ascii_slug[:48]
    return f"proj-{uuid.uuid4().hex[:8]}"


class ProjectService:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.md = MarkdownRepo(settings.root_path)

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

    def _write_milestones_file(self, slug: str, milestones: list[dict[str, Any]]) -> None:
        lines = ["# 项目里程碑\n"]
        for m in milestones:
            mark = "x" if m["status"] == "completed" else " "
            date_part = f" | 目标: {m['target_date']}" if m.get("target_date") else ""
            lines.append(f"- [{mark}] {m['title']} (id={m['id']}, status={m['status']}{date_part})")
            if m.get("description"):
                lines.append(f"  - {m['description']}")
        target = safe_join(self.settings.root_path, "projects", slug, "milestones.md")
        atomic_write_text(target, "\n".join(lines) + "\n")

    def create_project(self, req: ProjectCreate) -> dict[str, Any]:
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
        self.md.write_entity(file_path, self._frontmatter(row), body)
        with self.db.transaction() as conn:
            ProjectRepo.insert(conn, row)
        logger.info("Project created", extra={"data": {"project_id": proj_id, "slug": slug}})
        return self.get_project(proj_id)

    def list_projects(self, status: str | None = None, sort: str = "-updated_at") -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            return ProjectRepo.list_projects(conn, status=status, sort=sort)

    def get_project(self, project_id: str) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            row = ProjectRepo.get_by_id(conn, project_id)
            if not row:
                raise AppError("E-2001", "项目不存在", status_code=404, detail=project_id)
            milestones = ProjectRepo.list_milestones(conn, project_id)
            tasks, _ = TaskRepo.list_tasks(conn, project_id=project_id, page=1, page_size=200)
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
        self.md.write_entity(existing["file_path"], self._frontmatter(updated), new_body)
        with self.db.transaction() as conn:
            ProjectRepo.update(conn, project_id, updated)
        return self.get_project(project_id)

    def archive_project(self, project_id: str) -> dict[str, Any]:
        return self.update_project(project_id, ProjectUpdate(status="archived"))

    def soft_delete(self, project_id: str) -> None:
        with self.db.read_conn() as conn:
            existing = ProjectRepo.get_by_id(conn, project_id)
        if not existing:
            raise AppError("E-2001", "项目不存在", status_code=404)
        ts = now_iso(self.settings.tz)
        trash_path = self.md.move_to_trash(existing["file_path"], "projects", existing["slug"])
        with self.db.transaction() as conn:
            ProjectRepo.mark_deleted(conn, project_id, ts, trash_path)

    def add_milestone(self, project_id: str, req: MilestoneCreate) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            proj = ProjectRepo.get_by_id(conn, project_id)
        if not proj:
            raise AppError("E-2001", "项目不存在", status_code=404)
        ts = now_iso(self.settings.tz)
        mid = str(uuid.uuid4())
        row = {
            "id": mid,
            "project_id": project_id,
            "title": req.title.strip(),
            "description": req.description,
            "target_date": req.target_date,
            "status": req.status,
            "completed_at": ts if req.status == "completed" else None,
            "created_at": ts,
            "updated_at": ts,
        }
        with self.db.transaction() as conn:
            ProjectRepo.insert_milestone(conn, row)
            all_ms = ProjectRepo.list_milestones(conn, project_id)
        self._write_milestones_file(proj["slug"], all_ms)
        return row

    def update_milestone(self, project_id: str, milestone_id: str, req: MilestoneUpdate) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            proj = ProjectRepo.get_by_id(conn, project_id)
            if not proj:
                raise AppError("E-2001", "项目不存在", status_code=404)
            ms_row = conn.execute(
                "SELECT * FROM milestones WHERE id = ? AND project_id = ?",
                (milestone_id, project_id),
            ).fetchone()
        if not ms_row:
            raise AppError("E-2001", "里程碑不存在", status_code=404)

        existing = dict(ms_row)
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
        with self.db.transaction() as conn:
            ProjectRepo.update_milestone(conn, milestone_id, updated)
            all_ms = ProjectRepo.list_milestones(conn, project_id)
        self._write_milestones_file(proj["slug"], all_ms)
        return updated

    def delete_milestone(self, project_id: str, milestone_id: str) -> dict[str, Any]:
        """Delete a milestone from SQLite and rewrite the project milestones.md file."""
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

        with self.db.transaction() as conn:
            ProjectRepo.delete_milestone(conn, project_id, milestone_id)
            all_ms = ProjectRepo.list_milestones(conn, project_id)
        self._write_milestones_file(proj["slug"], all_ms)
        return {"id": milestone_id, "deleted": True}

    def get_timeline(self, project_id: str) -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            proj = ProjectRepo.get_by_id(conn, project_id)
            if not proj:
                raise AppError("E-2001", "项目不存在", status_code=404)
            records, _ = RecordRepo.list_records(conn, project_id=project_id, page=1, page_size=100)
            tasks, _ = TaskRepo.list_tasks(conn, project_id=project_id, page=1, page_size=100)
            problems, _ = ProblemRepo.list_problems(conn, project_id=project_id, page=1, page_size=100)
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
        return events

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
