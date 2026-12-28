"""Unified Trash restore and permanent deletion across all five entity types."""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path
from app.services.file_batch import mutation
from app.utils.time_utils import now_dt
from app.repositories.tag_repo import TagRepo
from typing import Any

from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.repositories.knowledge_repo import KnowledgeRepo
from app.repositories.markdown_repo import MarkdownRepo
from app.repositories.problem_repo import ProblemRepo
from app.repositories.project_repo import ProjectRepo
from app.repositories.record_repo import RecordRepo
from app.repositories.wikilink_repo import WikilinkRepo
from app.repositories.task_repo import TaskRepo
from app.services.record_service import RecordService, _compute_record_path
from app.utils.markdown_utils import extract_problem_sections
from app.utils.time_utils import now_iso

logger = logging.getLogger("worklog.services.trash")


class TrashService:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.md = MarkdownRepo(settings.root_path, db.maintenance_gate)

    def move_project(self, entity_id, *, restore):
        with mutation(self, "trash.move_project") as batch:
            with batch.transaction() as conn:
                row = ProjectRepo.get_by_id(conn, entity_id, include_deleted=True)
                if not row or (row["is_deleted"] and not restore):
                    raise AppError("E-2001", "项目不存在", status_code=404)
                if restore and not row["is_deleted"]:
                    raise AppError("E-2003", "项目未处于回收站中", status_code=400)
                active = f"projects/{row['slug']}"
                trash = "trash/" + active
                src, dst = (trash, active) if restore else (active, trash)
                conflict = conn.execute("SELECT 1 FROM projects WHERE slug=? AND id<>? AND is_deleted=0",
                                        (row["slug"], entity_id)).fetchone()
                if conflict or batch.target(dst).exists():
                    raise AppError("E-4007", "同名项目目录已存在", status_code=409)
                base = batch.target(src)
                if not (base / "README.md").is_file() or row["file_path"] != src + "/README.md":
                    raise AppError("E-4007", "项目文件与索引不一致", status_code=409)
                for item in base.rglob("*"):
                    if item.is_symlink():
                        raise AppError("E-4003", "项目包含链接", status_code=403)
                    if item.is_file():
                        batch.put(f"{dst}/{item.relative_to(base).as_posix()}", item.read_bytes())
                        batch.put(item.relative_to(self.md.root).as_posix(), None)
                for report in conn.execute("SELECT id,file_path FROM report_metadata WHERE project_id=?",
                                           (entity_id,)).fetchall():
                    path = report["file_path"]
                    if path.startswith(src + "/"):
                        conn.execute("UPDATE report_metadata SET file_path=? WHERE id=?",
                                     (dst + path[len(src):], report["id"]))
                new = dst + "/README.md"
                ts = now_iso(self.settings.tz)
                if restore:
                    conn.execute("UPDATE projects SET is_deleted=0, deleted_at=NULL, file_path=?, updated_at=? "
                                 "WHERE id=?", (new, ts, entity_id))
                else:
                    ProjectRepo.mark_deleted(conn, entity_id, ts, new)
            for folder in [*sorted(base.rglob("*"), reverse=True), base]:
                if folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()
        return {"entity_type": "project", "id": entity_id, "file_path": new}

    def restore(self, entity_type: str, entity_id: str) -> dict[str, Any]:
        if entity_type == "project":
            return self.move_project(entity_id, restore=True)
        if entity_type not in self.TABLES:
            raise AppError("E-3001", "未知实体类型", status_code=422)
        with mutation(self, "trash.restore") as batch, batch.transaction() as conn:
            target = self.stage_restore(batch, conn, entity_type, entity_id)
        if entity_type == "record":
            return RecordService(self.db, self.settings).get_record(entity_id)
        return {"entity_type": entity_type, "id": entity_id, "file_path": target}

    def stage_restore(self, batch, conn, entity_type, entity_id):
        table, _ = self.TABLES[entity_type]
        row = conn.execute(f"SELECT * FROM {table} WHERE id=?", (entity_id,)).fetchone()
        if not row:
            raise AppError("E-2001", "回收站对象不存在", status_code=404)
        if not row["is_deleted"]:
            raise AppError("E-2003", "对象未处于回收站中", status_code=400)
        target = f"{table}/{entity_id}.md"
        if entity_type == "record":
            target = _compute_record_path(row["status"], row["record_date"], entity_id)
        if entity_type == "knowledge":
            folder = "memory" if row["type"] == "memory" else "articles"
            target = f"knowledge/{folder}/{entity_id}.md"
        meta, body = self.md.read_entity(row["file_path"])
        if batch.target(target).exists() or meta.get("id") != entity_id:
            raise AppError("E-4007", "恢复目标冲突或文件标识不符", status_code=409)
        batch.put(target, batch.target(row["file_path"]).read_bytes())
        batch.put(row["file_path"], None)
        conn.execute(f"UPDATE {table} SET is_deleted=0,deleted_at=NULL,file_path=?,updated_at=? WHERE id=?",
                     (target, now_iso(self.settings.tz), entity_id))
        if entity_type in ("record", "knowledge", "problem"):
            WikilinkRepo.sync_links(conn, entity_type, entity_id, body, now_iso(self.settings.tz))
        if entity_type == "record":
            RecordRepo.sync_fts(conn, entity_id, row["title"], body, TagRepo.get_record_tag_names(conn, entity_id))
        elif entity_type == "knowledge":
            KnowledgeRepo.sync_fts(conn, entity_id, row["title"], body, KnowledgeRepo.get_tag_names(conn, entity_id))
        elif entity_type == "task":
            TaskRepo.sync_fts(conn, entity_id, row["title"], row["description"], body)
        else:
            secs = extract_problem_sections(body)
            ProblemRepo.sync_fts(conn, entity_id, row["title"], secs["phenomenon"], secs["root_cause"], secs["solution"])
        return target

    TABLES = {"record": ("records", "records_fts"), "task": ("tasks", "tasks_fts"),
              "problem": ("problems", "problems_fts"), "project": ("projects", None),
              "knowledge": ("knowledge_articles", "knowledge_fts")}

    def cleanup(self, days):
        if days < 0:
            raise AppError("E-3001", "清理期限不能为负", status_code=400)
        cutoff = (now_dt(self.settings.tz) - timedelta(days=days)).isoformat()
        with self.db.read_conn() as conn:
            targets = [(kind, r["id"]) for kind, (table, _) in self.TABLES.items()
                       for r in conn.execute(f"SELECT id FROM {table} WHERE is_deleted=1 "
                                             "AND (?=0 OR deleted_at<=?)", (days, cutoff))]
        for kind, rid in targets:
            self.permanent_delete(kind, rid)
        return {"removed": len(targets), "older_than_days": days}

    def permanent_delete(self, entity_type: str, entity_id: str) -> None:
        if entity_type not in self.TABLES or Path(entity_id).name != entity_id or entity_id in ("", ".", ".."):
            raise AppError("E-3001", "非法实体", status_code=422)
        table, fts = self.TABLES[entity_type]
        folders = []

        def remove_tree(batch, folder):
            if folder.is_symlink():
                raise AppError("E-4003", "拒绝删除链接", status_code=403)
            for child in folder.rglob("*"):
                if child.is_symlink():
                    raise AppError("E-4003", "拒绝删除链接", status_code=403)
                if child.is_file():
                    batch.put(child.relative_to(self.md.root).as_posix(), None)
                else:
                    folders.append(child)
            folders.append(folder)

        def clear_links(conn, kind, rid):
            conn.execute("DELETE FROM wikilinks WHERE (source_type=? AND source_id=?) "
                         "OR (target_type=? AND target_id=?)", (kind, rid, kind, rid))
            conn.execute("DELETE FROM share_links WHERE entity_type=? AND entity_id=?", (kind, rid))
            conn.execute("DELETE FROM record_versions WHERE entity_type=? AND record_id=?", (kind, rid))

        with mutation(self, "trash.permanent") as batch:
            with batch.transaction() as conn:
                row = conn.execute(f"SELECT * FROM {table} WHERE id=?", (entity_id,)).fetchone()
                if not row:
                    raise AppError("E-2001", "回收站对象不存在", status_code=404)
                if not row["is_deleted"]:
                    raise AppError("E-2003", "只能彻底删除回收站对象", status_code=400)
                rel = row["file_path"]
                expected = "knowledge" if entity_type == "knowledge" else table
                if Path(rel).parts[:2] != ("trash", expected):
                    raise AppError("E-4003", "回收站路径异常", status_code=403)
                if entity_type == "project":
                    if len(Path(rel).parts) != 4 or Path(rel).name != "README.md":
                        raise AppError("E-4003", "项目路径异常", status_code=403)
                    conn.execute("DELETE FROM app_config WHERE key=?", ("project.activity:" + entity_id,))
                    remove_tree(batch, batch.target(rel).parent)
                    for report in conn.execute("SELECT id, file_path FROM report_metadata WHERE project_id=?",
                                               (entity_id,)).fetchall():
                        if not report["file_path"].startswith((f"projects/{row['slug']}/", f"trash/projects/{row['slug']}/")):
                            continue
                        rid = report["id"]
                        clear_links(conn, "report", rid)
                        conn.execute("DELETE FROM reports_fts WHERE id=?", (rid,))
                        conn.execute("DELETE FROM report_metadata WHERE id=?", (rid,))
                        if rid and Path(rid).name == rid:
                            remove_tree(batch, batch.target(f"versions/{rid}"))
                else:
                    batch.put(rel, None)
                remove_tree(batch, batch.target(f"versions/{entity_id}"))
                if entity_type in ("project", "task", "problem"):
                    field = entity_type + "_id"
                    children = ["records"]
                    if entity_type == "project":
                        children += ["tasks", "problems", "knowledge_articles", "report_metadata"]
                    for child in children:
                        for dep in conn.execute(f"SELECT id,file_path FROM {child} WHERE {field}=?", (entity_id,)):
                            meta, body = self.md.read_entity(dep["file_path"])
                            if meta.get("id") != dep["id"]:
                                raise AppError("E-4007", "依赖文件标识冲突", status_code=409)
                            if meta.get(field) == entity_id:
                                meta.pop(field)
                                batch.entity(dep["file_path"], meta, body)
                    ts = now_iso(self.settings.tz)
                    conn.execute("INSERT OR REPLACE INTO app_config(key,value,updated_at) VALUES(?,?,?)",
                                 (f"deleted:{entity_type}:{entity_id}", ts, ts))
                clear_links(conn, entity_type, entity_id)
                conn.execute("DELETE FROM record_relations WHERE target_type=? AND target_id=?",
                             (entity_type, entity_id))
                if fts:
                    conn.execute(f"DELETE FROM {fts} WHERE id=?", (entity_id,))
                conn.execute(f"DELETE FROM {table} WHERE id=?", (entity_id,))
            for folder in sorted(set(folders), key=lambda d: -len(d.parts)):
                if folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()
        logger.info("Trash entry removed", extra={"data": {"entity_type": entity_type, "id": entity_id}})
