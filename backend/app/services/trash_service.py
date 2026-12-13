"""Unified Trash restore and permanent deletion across all five entity types."""

from __future__ import annotations

import logging
from typing import Any

from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.repositories.knowledge_repo import KnowledgeRepo
from app.repositories.markdown_repo import MarkdownRepo
from app.repositories.problem_repo import ProblemRepo
from app.repositories.project_repo import ProjectRepo
from app.repositories.record_repo import RecordRepo
from app.repositories.task_repo import TaskRepo
from app.services.record_service import RecordService
from app.utils.markdown_utils import extract_problem_sections
from app.utils.time_utils import now_iso

logger = logging.getLogger("worklog.services.trash")


class TrashService:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.md = MarkdownRepo(settings.root_path, db.maintenance_gate)

    def restore(self, entity_type: str, entity_id: str) -> dict[str, Any]:
        if entity_type == "record":
            return RecordService(self.db, self.settings).restore_record(entity_id)

        ts = now_iso(self.settings.tz)
        if entity_type == "task":
            with self.db.read_conn() as conn:
                row = TaskRepo.get_by_id(conn, entity_id, include_deleted=True)
            if not row:
                raise AppError("E-2001", "任务不存在", status_code=404)
            if not row["is_deleted"]:
                raise AppError("E-2003", "该任务未处于回收站中", status_code=400)
            target = f"tasks/{entity_id}.md"
            restored = self.md.restore_from_trash(row["file_path"], target)
            _, body = self.md.read_entity(restored)
            with self.db.transaction() as conn:
                conn.execute(
                    "UPDATE tasks SET is_deleted = 0, deleted_at = NULL, file_path = ?, updated_at = ? WHERE id = ?",
                    (restored, ts, entity_id),
                )
                TaskRepo.sync_fts(conn, entity_id, row["title"], row["description"], body)
            return {"entity_type": "task", "id": entity_id, "file_path": restored}

        if entity_type == "project":
            with self.db.read_conn() as conn:
                row = ProjectRepo.get_by_id(conn, entity_id, include_deleted=True)
            if not row:
                raise AppError("E-2001", "项目不存在", status_code=404)
            if not row["is_deleted"]:
                raise AppError("E-2003", "该项目未处于回收站中", status_code=400)
            target = f"projects/{row['slug']}/README.md"
            restored = self.md.restore_from_trash(row["file_path"], target)
            with self.db.transaction() as conn:
                conn.execute(
                    "UPDATE projects SET is_deleted = 0, deleted_at = NULL, file_path = ?, updated_at = ? WHERE id = ?",
                    (restored, ts, entity_id),
                )
            return {"entity_type": "project", "id": entity_id, "file_path": restored}

        if entity_type == "problem":
            with self.db.read_conn() as conn:
                row = ProblemRepo.get_by_id(conn, entity_id, include_deleted=True)
            if not row:
                raise AppError("E-2001", "问题不存在", status_code=404)
            if not row["is_deleted"]:
                raise AppError("E-2003", "该问题未处于回收站中", status_code=400)
            target = f"problems/{entity_id}.md"
            restored = self.md.restore_from_trash(row["file_path"], target)
            _, body = self.md.read_entity(restored)
            secs = extract_problem_sections(body)
            with self.db.transaction() as conn:
                conn.execute(
                    "UPDATE problems SET is_deleted = 0, deleted_at = NULL, file_path = ?, updated_at = ? WHERE id = ?",
                    (restored, ts, entity_id),
                )
                ProblemRepo.sync_fts(
                    conn, entity_id, row["title"], secs["phenomenon"], secs["root_cause"], secs["solution"]
                )
            return {"entity_type": "problem", "id": entity_id, "file_path": restored}

        if entity_type == "knowledge":
            with self.db.read_conn() as conn:
                row = KnowledgeRepo.get_by_id(conn, entity_id, include_deleted=True)
                tags = KnowledgeRepo.get_tag_names(conn, entity_id) if row else []
            if not row:
                raise AppError("E-2001", "知识文档不存在", status_code=404)
            if not row["is_deleted"]:
                raise AppError("E-2003", "该知识文档未处于回收站中", status_code=400)
            folder = "memory" if row["type"] == "memory" else "articles"
            target = f"knowledge/{folder}/{entity_id}.md"
            restored = self.md.restore_from_trash(row["file_path"], target)
            _, body = self.md.read_entity(restored)
            with self.db.transaction() as conn:
                conn.execute(
                    "UPDATE knowledge_articles SET is_deleted = 0, deleted_at = NULL, file_path = ?, updated_at = ? WHERE id = ?",
                    (restored, ts, entity_id),
                )
                KnowledgeRepo.sync_fts(conn, entity_id, row["title"], body, tags)
            return {"entity_type": "knowledge", "id": entity_id, "file_path": restored}

        raise AppError("E-3001", f"未知的实体类型: {entity_type}", status_code=422)

    def permanent_delete(self, entity_type: str, entity_id: str) -> None:
        if entity_type == "record":
            RecordService(self.db, self.settings).permanent_delete(entity_id)
            return

        if entity_type == "task":
            with self.db.read_conn() as conn:
                row = TaskRepo.get_by_id(conn, entity_id, include_deleted=True)
            if not row:
                raise AppError("E-2001", "任务不存在", status_code=404)
            if not row["is_deleted"]:
                raise AppError("E-2003", "仅支持彻底删除回收站内的任务", status_code=400)
            self.md.delete_permanently(row["file_path"])
            with self.db.transaction() as conn:
                conn.execute("DELETE FROM tasks WHERE id = ?", (entity_id,))
                conn.execute("DELETE FROM tasks_fts WHERE id = ?", (entity_id,))
            return

        if entity_type == "project":
            with self.db.read_conn() as conn:
                row = ProjectRepo.get_by_id(conn, entity_id, include_deleted=True)
            if not row:
                raise AppError("E-2001", "项目不存在", status_code=404)
            if not row["is_deleted"]:
                raise AppError("E-2003", "仅支持彻底删除回收站内的项目", status_code=400)
            proj_dir = self.md.resolve_rel(row["file_path"]).parent
            self.md.delete_permanently(proj_dir.relative_to(self.md.root).as_posix())
            with self.db.transaction() as conn:
                conn.execute("DELETE FROM projects WHERE id = ?", (entity_id,))
            return

        if entity_type == "problem":
            with self.db.read_conn() as conn:
                row = ProblemRepo.get_by_id(conn, entity_id, include_deleted=True)
            if not row:
                raise AppError("E-2001", "问题不存在", status_code=404)
            if not row["is_deleted"]:
                raise AppError("E-2003", "仅支持彻底删除回收站内的问题", status_code=400)
            self.md.delete_permanently(row["file_path"])
            with self.db.transaction() as conn:
                conn.execute("DELETE FROM problems WHERE id = ?", (entity_id,))
                conn.execute("DELETE FROM problems_fts WHERE id = ?", (entity_id,))
            return

        if entity_type == "knowledge":
            with self.db.read_conn() as conn:
                row = KnowledgeRepo.get_by_id(conn, entity_id, include_deleted=True)
            if not row:
                raise AppError("E-2001", "知识文档不存在", status_code=404)
            if not row["is_deleted"]:
                raise AppError("E-2003", "仅支持彻底删除回收站内的知识文档", status_code=400)
            self.md.delete_permanently(row["file_path"])
            with self.db.transaction() as conn:
                conn.execute("DELETE FROM knowledge_articles WHERE id = ?", (entity_id,))
                conn.execute("DELETE FROM knowledge_fts WHERE id = ?", (entity_id,))
            return

        raise AppError("E-3001", f"未知的实体类型: {entity_type}", status_code=422)
