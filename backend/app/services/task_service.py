"""Business logic for Task management."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.services.file_batch import mutation, validate_links
from app.services.inbox_links import source_detail
from app.repositories.markdown_repo import MarkdownRepo
from app.repositories.record_repo import RecordRepo
from app.repositories.task_repo import TaskRepo
from app.schemas.task import TaskCreate, TaskUpdate
from app.utils.time_utils import now_iso, parse_date, today_str

logger = logging.getLogger("worklog.services.tasks")


class TaskService:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.md = MarkdownRepo(settings.root_path, db.maintenance_gate)

    def _frontmatter(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "type": "task",
            "title": row["title"],
            "description": row["description"],
            "project_id": row.get("project_id") or "",
            "status": row["status"],
            "priority": row["priority"],
            "due_date": row.get("due_date") or "",
            "completed_at": row.get("completed_at") or "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _enrich(self, row: dict[str, Any], include_content: bool = False) -> dict[str, Any]:
        today = today_str(self.settings.tz)
        due = row.get("due_date")
        overdue_days = 0
        if due and row["status"] in ("todo", "doing") and due < today:
            overdue_days = (parse_date(today) - parse_date(due)).days

        data = {**row, "is_deleted": bool(row.get("is_deleted", 0)), "overdue_days": overdue_days}
        if include_content:
            try:
                meta, body = self.md.read_entity(row["file_path"])
                data.update(source_detail(self.db, meta))
            except AppError:
                body = ""
            data["content"] = body
            with self.db.read_conn() as conn:
                recs, _ = RecordRepo.list_records(conn, task_id=row["id"], page=1, page_size=-1)
            data["related_records"] = recs
        return data

    def create_task(self, req: TaskCreate) -> dict[str, Any]:
        with mutation(self, "task.create_task") as batch:
            with batch.transaction() as conn:
                created = self.stage_create(batch, conn, req)
            logger.info("Task created", extra={"data": {"task_id": created["id"]}})
            return self._enrich(created, include_content=True)

    def stage_create(self, batch, conn, req: TaskCreate, *, source_record_id=None):
        """Stage the file and indexes in the caller's transaction."""
        task_id = str(uuid.uuid4())
        ts = now_iso(self.settings.tz)
        completed_at = ts if req.status == "done" else None
        file_path = f"tasks/{task_id}.md"
        row = {
            "id": task_id,
            "title": req.title.strip(),
            "description": req.description,
            "project_id": req.project_id or None,
            "status": req.status,
            "priority": req.priority,
            "due_date": req.due_date,
            "completed_at": completed_at,
            "created_at": ts,
            "updated_at": ts,
            "file_path": file_path,
        }
        body = req.content or f"## 任务详情\n\n{req.description}".strip()
        meta = self._frontmatter(row)
        if source_record_id:
            meta["source_record_id"] = source_record_id
        batch.entity(file_path, meta, body)
        validate_links(conn, row)
        TaskRepo.insert(conn, row)
        TaskRepo.sync_fts(conn, task_id, row["title"], row["description"], body)
        saved = TaskRepo.get_by_id(conn, task_id)
        return saved or row

    def get_task(self, task_id: str) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            row = TaskRepo.get_by_id(conn, task_id)
        if not row:
            raise AppError("E-2001", "任务不存在", status_code=404, detail=task_id)
        return self._enrich(row, include_content=True)

    def list_tasks(
        self,
        status: str | None = None,
        priority: str | None = None,
        project_id: str | None = None,
        due_before: str | None = None,
        due_after: str | None = None,
        q: str | None = None,
        sort: str = "priority",
        page: int = 1,
        page_size: int = 50,
        *,
        scope: str = "all",
    ) -> tuple[list[dict[str, Any]], int]:
        today = today_str(self.settings.tz) if scope in ("active", "history") else ""
        with self.db.read_conn() as conn:
            rows, total = TaskRepo.list_tasks(
                conn,
                status,
                priority,
                project_id,
                due_before,
                due_after,
                q,
                sort,
                page,
                page_size,
                scope=scope,
                today=today,
            )
        return [self._enrich(r) for r in rows], total

    def list_history(
        self,
        priority: str | None = None,
        project_id: str | None = None,
        due_before: str | None = None,
        due_after: str | None = None,
        q: str | None = None,
        sort: str = "-completed_at",
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        today = today_str(self.settings.tz)
        with self.db.read_conn() as conn:
            rows, total = TaskRepo.list_tasks(
                conn,
                status=None,
                priority=priority,
                project_id=project_id,
                due_before=due_before,
                due_after=due_after,
                q=q,
                sort=sort,
                page=page,
                page_size=page_size,
                scope="history",
                today=today,
            )
        return [self._enrich(r) for r in rows], total

    def list_today(
        self,
        *,
        status: str | None = None,
        priority: str | None = None,
        project_id: str | None = None,
        due_before: str | None = None,
        due_after: str | None = None,
        q: str | None = None,
        sort: str = "",
    ) -> list[dict[str, Any]]:
        today = today_str(self.settings.tz)
        with self.db.read_conn() as conn:
            rows = TaskRepo.list_today(
                conn,
                today,
                status=status,
                priority=priority,
                project_id=project_id,
                due_before=due_before,
                due_after=due_after,
                q=q,
                sort=sort,
            )
        return [self._enrich(r) for r in rows]

    def list_overdue(
        self,
        *,
        status: str | None = None,
        priority: str | None = None,
        project_id: str | None = None,
        due_before: str | None = None,
        due_after: str | None = None,
        q: str | None = None,
        sort: str = "",
    ) -> list[dict[str, Any]]:
        today = today_str(self.settings.tz)
        with self.db.read_conn() as conn:
            rows = TaskRepo.list_overdue(
                conn,
                today,
                status=status,
                priority=priority,
                project_id=project_id,
                due_before=due_before,
                due_after=due_after,
                q=q,
                sort=sort,
            )
        return [self._enrich(r) for r in rows]

    def update_task(self, task_id: str, req: TaskUpdate) -> dict[str, Any]:
        return self.update_task_with_previous(task_id, req)[0]

    def update_task_with_previous(self, task_id: str, req: TaskUpdate) -> tuple[dict[str, Any], str]:
        with mutation(self, "task.update") as batch:
            return self._update_task(batch, task_id, req)

    def _update_task(self, batch, task_id, req):
        with self.db.read_conn() as conn:
            existing = TaskRepo.get_by_id(conn, task_id)
        if not existing:
            raise AppError("E-2001", "任务不存在", status_code=404, detail=task_id)
        old_meta, old_body = self.md.read_entity(existing["file_path"])
        ts = now_iso(self.settings.tz)

        new_status = req.status if req.status is not None else existing["status"]
        completed_at = existing["completed_at"]
        if new_status == "done" and existing["status"] != "done":
            completed_at = ts
        elif new_status != "done" and existing["status"] == "done":
            completed_at = None

        norm_proj_id = ((req.project_id or "").strip() or None) if "project_id" in req.model_fields_set else existing["project_id"]
        updated = {
            **existing,
            "title": req.title.strip() if req.title is not None else existing["title"],
            "description": req.description if req.description is not None else existing["description"],
            "project_id": norm_proj_id,
            "status": new_status,
            "priority": req.priority if req.priority is not None else existing["priority"],
            "due_date": req.due_date if "due_date" in req.model_fields_set else existing["due_date"],
            "completed_at": completed_at,
            "updated_at": ts,
        }
        new_body = req.content if req.content is not None else old_body
        batch.entity(existing["file_path"], {**old_meta, **self._frontmatter(updated)}, new_body)
        with batch.transaction() as conn:
            validate_links(conn, updated, existing)
            TaskRepo.update(conn, task_id, updated)
            TaskRepo.sync_fts(conn, task_id, updated["title"], updated["description"], new_body)
            saved = TaskRepo.get_by_id(conn, task_id)
        return self._enrich(saved or updated, include_content=True), existing["status"]

    def change_status(self, task_id: str, status: str) -> dict[str, Any]:
        return self.update_task(task_id, TaskUpdate(status=status))  # type: ignore[arg-type]

    def soft_delete(self, task_id: str) -> None:
        with mutation(self, "task.soft_delete") as batch:
            with self.db.read_conn() as conn:
                existing = TaskRepo.get_by_id(conn, task_id)
            if not existing:
                raise AppError("E-2001", "任务不存在", status_code=404, detail=task_id)
            ts = now_iso(self.settings.tz)
            trash_path = batch.move_to_trash(existing["file_path"], "tasks", task_id)
            with batch.transaction() as conn:
                TaskRepo.mark_deleted(conn, task_id, ts, trash_path)
