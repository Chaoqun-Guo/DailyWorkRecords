"""Business logic for work records, Inbox, backfill, batch ops, versions, and trash."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.repositories.attachment_repo import AttachmentRepo
from app.repositories.markdown_repo import MarkdownRepo
from app.repositories.record_repo import RecordRepo
from app.repositories.tag_repo import TagRepo
from app.repositories.wikilink_repo import (
    WikilinkRepo,
    append_manual_wikilink,
    remove_manual_wikilink,
    resolve_manual_link_target,
)
from app.schemas.record import (
    RecordBatchRequest,
    RecordClassifyRequest,
    RecordCreate,
    RecordUpdate,
)
from app.utils.markdown_utils import extract_inline_tags, extract_urls
from app.utils.time_utils import now_iso, today_str

logger = logging.getLogger("worklog.services.records")


def _compute_record_path(status: str, record_date: str, record_id: str) -> str:
    if status == "inbox":
        return f"inbox/{record_id}.md"
    return f"records/{record_date}/{record_id}.md"


def _merge_tags(explicit: list[str], body: str) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for t in [*explicit, *extract_inline_tags(body)]:
        clean = t.strip()
        if clean and clean not in seen:
            seen.add(clean)
            merged.append(clean)
    return merged


class RecordService:
    """Orchestrates Markdown-first persistence and SQLite index updates for records."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.md = MarkdownRepo(settings.root_path, db.maintenance_gate)

    def _build_frontmatter(self, row: dict[str, Any], tags: list[str], attachments: list[str]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "type": row["type"],
            "title": row["title"],
            "record_date": row["record_date"],
            "project_id": row.get("project_id") or "",
            "task_id": row.get("task_id") or "",
            "problem_id": row.get("problem_id") or "",
            "attachments": attachments,
            "tags": tags,
            "source": row["source"],
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _enrich_record(self, row: dict[str, Any], include_content: bool = True) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            tags = TagRepo.get_record_tag_names(conn, row["id"])
            attachments = AttachmentRepo.list_by_record(conn, row["id"])
            backlinks = (
                WikilinkRepo.get_backlinks(conn, "record", row["id"], row.get("title", ""))
                if include_content
                else []
            )
            outgoing_links = (
                WikilinkRepo.get_outgoing_links(conn, "record", row["id"])
                if include_content
                else []
            )
            project_name = row.get("project_name")
            if project_name is None and row.get("project_id"):
                p = conn.execute(
                    "SELECT name FROM projects WHERE id = ? AND is_deleted = 0",
                    (row["project_id"],),
                ).fetchone()
                project_name = p["name"] if p else None

        body = ""
        try:
            _, body = self.md.read_entity(row["file_path"])
        except AppError:
            body = ""

        data: dict[str, Any] = {
            "id": row["id"],
            "type": row["type"],
            "title": row["title"],
            "record_date": row["record_date"],
            "project_id": row.get("project_id"),
            "project_name": project_name,
            "task_id": row.get("task_id"),
            "problem_id": row.get("problem_id"),
            "status": row["status"],
            "source": row["source"],
            "is_deleted": bool(row.get("is_deleted", 0)),
            "deleted_at": row.get("deleted_at"),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "file_path": row["file_path"],
            "tags": tags,
            "attachments": [
                {**a, "url": f"/api/v1/attachments/{a['id']}"} for a in attachments
            ],
            "excerpt": body[:200],
        }
        if include_content:
            data["content"] = body
            data["urls"] = extract_urls(body)
            data["backlinks"] = backlinks
            data["outgoing_links"] = outgoing_links
        return data

    def create_record(self, req: RecordCreate) -> dict[str, Any]:
        rec_id = str(uuid.uuid4())
        ts = now_iso(self.settings.tz)
        rec_date = req.record_date or today_str(self.settings.tz)

        if req.status is not None:
            status = req.status
        elif req.source == "inbox" or req.type == "inbox":
            status = "inbox"
        else:
            status = "active"

        rec_type = "inbox" if status == "inbox" and req.type == "note" and req.source == "inbox" else req.type
        tags = _merge_tags(req.tags, req.content)
        file_path = _compute_record_path(status, rec_date, rec_id)

        row = {
            "id": rec_id,
            "type": rec_type,
            "title": req.title.strip(),
            "project_id": req.project_id or None,
            "task_id": req.task_id or None,
            "problem_id": req.problem_id or None,
            "status": status,
            "source": req.source,
            "record_date": rec_date,
            "created_at": ts,
            "updated_at": ts,
            "file_path": file_path,
        }
        fm = self._build_frontmatter(row, tags, req.attachments)
        # 1. Markdown atomic write first (Constraint B-1)
        self.md.write_entity(file_path, fm, req.content)

        # 2. SQLite metadata & FTS5 update
        with self.db.transaction() as conn:
            RecordRepo.insert(conn, row)
            synced_tags = TagRepo.sync_record_tags(conn, rec_id, tags, ts)
            RecordRepo.sync_relations(
                conn, rec_id, row["project_id"], row["task_id"], row["problem_id"], ts
            )
            if req.attachments:
                AttachmentRepo.bind_to_record(conn, req.attachments, rec_id)
            WikilinkRepo.sync_links(conn, "record", rec_id, req.content, ts)
            RecordRepo.sync_fts(conn, rec_id, row["title"], req.content, synced_tags)

        logger.info("Record created", extra={"data": {"record_id": rec_id, "status": status}})
        return self._enrich_record(row, include_content=True)

    def get_record(self, record_id: str) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            row = RecordRepo.get_by_id(conn, record_id, include_deleted=False)
        if not row:
            raise AppError("E-2001", "工作记录不存在", status_code=404, detail=record_id)
        return self._enrich_record(row, include_content=True)

    def list_records(
        self,
        status: str | None = None,
        rec_type: str | None = None,
        project_id: str | None = None,
        task_id: str | None = None,
        problem_id: str | None = None,
        tag: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        q: str | None = None,
        sort: str = "-created_at",
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        with self.db.read_conn() as conn:
            rows, total = RecordRepo.list_records(
                conn,
                status=status,
                rec_type=rec_type,
                project_id=project_id,
                task_id=task_id,
                problem_id=problem_id,
                tag=tag,
                start_date=start_date,
                end_date=end_date,
                q=q,
                sort=sort,
                page=page,
                page_size=page_size,
            )
        items = [self._enrich_record(r, include_content=False) for r in rows]
        return items, total

    def update_record(self, record_id: str, req: RecordUpdate) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            existing = RecordRepo.get_by_id(conn, record_id, include_deleted=False)
            if not existing:
                raise AppError("E-2001", "工作记录不存在", status_code=404, detail=record_id)
            old_tags = TagRepo.get_record_tag_names(conn, record_id)
            old_att_ids = [a["id"] for a in AttachmentRepo.list_by_record(conn, record_id)]

        old_fm, old_body = self.md.read_entity(existing["file_path"])
        ts = now_iso(self.settings.tz)

        new_title = req.title.strip() if req.title is not None else existing["title"]
        new_body = req.content if req.content is not None else old_body
        new_type = req.type if req.type is not None else existing["type"]
        new_date = req.record_date if req.record_date is not None else existing["record_date"]
        new_status = req.status if req.status is not None else existing["status"]
        new_proj = req.project_id if req.project_id is not None else existing["project_id"]
        new_task = req.task_id if req.task_id is not None else existing["task_id"]
        new_prob = req.problem_id if req.problem_id is not None else existing["problem_id"]
        base_tags = req.tags if req.tags is not None else old_tags
        new_tags = _merge_tags(base_tags, new_body)
        new_atts = req.attachments if req.attachments is not None else old_att_ids

        # Save version snapshot if title or body changed
        content_changed = (new_body != old_body) or (new_title != existing["title"])

        new_file_path = _compute_record_path(new_status, new_date, record_id)
        if new_file_path != existing["file_path"]:
            self.md.move_entity(existing["file_path"], new_file_path)

        updated_row = {
            **existing,
            "type": new_type,
            "title": new_title,
            "project_id": new_proj or None,
            "task_id": new_task or None,
            "problem_id": new_prob or None,
            "status": new_status,
            "record_date": new_date,
            "updated_at": ts,
            "file_path": new_file_path,
        }
        new_fm = self._build_frontmatter(updated_row, new_tags, new_atts)
        self.md.write_entity(new_file_path, new_fm, new_body)

        with self.db.transaction() as conn:
            if content_changed:
                ver_num = RecordRepo.next_version_number(conn, "record", record_id)
                snap_path = self.md.save_version_snapshot(record_id, ver_num, old_fm, old_body)
                RecordRepo.add_version(
                    conn,
                    "record",
                    record_id,
                    ver_num,
                    snap_path,
                    "更新前快照",
                    "manual-edited",
                    ts,
                )
            RecordRepo.update(conn, record_id, updated_row)
            synced_tags = TagRepo.sync_record_tags(conn, record_id, new_tags, ts)
            RecordRepo.sync_relations(
                conn,
                record_id,
                updated_row["project_id"],
                updated_row["task_id"],
                updated_row["problem_id"],
                ts,
            )
            if req.attachments is not None:
                AttachmentRepo.bind_to_record(conn, req.attachments, record_id)
            WikilinkRepo.sync_links(conn, "record", record_id, new_body, ts)
            RecordRepo.sync_fts(conn, record_id, new_title, new_body, synced_tags)

        logger.info("Record updated", extra={"data": {"record_id": record_id}})
        return self._enrich_record(updated_row, include_content=True)

    def add_manual_link(
        self,
        record_id: str,
        *,
        target_type: str | None = None,
        target_id: str | None = None,
        target_title: str = "",
    ) -> dict[str, Any]:
        """Manually associate a work record with another entity via [[wikilink]]."""
        rec = self.get_record(record_id)
        resolved_type, resolved_id, resolved_title = resolve_manual_link_target(
            self.db,
            source_type="record",
            source_id=record_id,
            target_type=target_type,
            target_id=target_id,
            target_title=target_title,
        )
        new_content, already = append_manual_wikilink(
            rec.get("content") or "", resolved_title, resolved_id
        )
        if already:
            return {
                "record": rec,
                "target_title": resolved_title,
                "target_type": resolved_type,
                "target_id": resolved_id,
                "already_linked": True,
            }

        updated = self.update_record(record_id, RecordUpdate(content=new_content))
        return {
            "record": updated,
            "target_title": resolved_title,
            "target_type": resolved_type,
            "target_id": resolved_id,
            "already_linked": False,
        }

    def remove_manual_link(
        self,
        record_id: str,
        *,
        target_title: str = "",
        target_id: str | None = None,
    ) -> dict[str, Any]:
        """Remove a manual [[wikilink]] association from a work record's Markdown content."""
        rec = self.get_record(record_id)
        cleaned_text = remove_manual_wikilink(
            self.db, rec.get("content") or "", target_title=target_title, target_id=target_id
        )
        updated = self.update_record(record_id, RecordUpdate(content=cleaned_text))
        return {"record": updated, "removed": True}

    def classify_inbox(self, record_id: str, req: RecordClassifyRequest) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            existing = RecordRepo.get_by_id(conn, record_id, include_deleted=False)
        if not existing:
            raise AppError("E-2001", "工作记录不存在", status_code=404, detail=record_id)

        update_req = RecordUpdate(
            title=req.title if req.title is not None else existing["title"],
            type=req.type,
            project_id=req.project_id,
            task_id=req.task_id,
            problem_id=req.problem_id,
            tags=req.tags,
            status="organized",
        )
        return self.update_record(record_id, update_req)

    def soft_delete(self, record_id: str) -> None:
        with self.db.read_conn() as conn:
            existing = RecordRepo.get_by_id(conn, record_id, include_deleted=False)
        if not existing:
            raise AppError("E-2001", "工作记录不存在", status_code=404, detail=record_id)

        ts = now_iso(self.settings.tz)
        trash_path = self.md.move_to_trash(existing["file_path"], "records", record_id)
        with self.db.transaction() as conn:
            RecordRepo.mark_deleted(conn, record_id, ts, trash_path)
        logger.info("Record moved to trash", extra={"data": {"record_id": record_id}})

    def restore_record(self, record_id: str) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            existing = RecordRepo.get_by_id(conn, record_id, include_deleted=True)
        if not existing:
            raise AppError("E-2001", "工作记录不存在", status_code=404, detail=record_id)
        if not existing["is_deleted"]:
            raise AppError("E-2003", "该记录未处于回收站中", status_code=400)

        target_path = _compute_record_path(
            existing["status"], existing["record_date"], record_id
        )
        restored_path = self.md.restore_from_trash(existing["file_path"], target_path)
        _, body = self.md.read_entity(restored_path)
        ts = now_iso(self.settings.tz)

        with self.db.transaction() as conn:
            RecordRepo.mark_restored(conn, record_id, restored_path, ts)
            tags = TagRepo.get_record_tag_names(conn, record_id)
            RecordRepo.sync_fts(conn, record_id, existing["title"], body, tags)
            restored_row = RecordRepo.get_by_id(conn, record_id, include_deleted=False)

        assert restored_row is not None
        return self._enrich_record(restored_row, include_content=True)

    def permanent_delete(self, record_id: str) -> None:
        with self.db.read_conn() as conn:
            existing = RecordRepo.get_by_id(conn, record_id, include_deleted=True)
        if not existing:
            raise AppError("E-2001", "工作记录不存在", status_code=404, detail=record_id)
        if not existing["is_deleted"]:
            raise AppError("E-2003", "仅支持彻底删除回收站内的记录", status_code=400)

        self.md.delete_permanently(existing["file_path"], entity_id=record_id)
        with self.db.transaction() as conn:
            RecordRepo.delete_permanent(conn, record_id)
        logger.info("Record permanently deleted", extra={"data": {"record_id": record_id}})

    def list_trash(self, page: int = 1, page_size: int = 20) -> tuple[list[dict[str, Any]], int]:
        with self.db.read_conn() as conn:
            rows = conn.execute(
                """
                SELECT 'record' AS entity_type, id, title, deleted_at, file_path, status
                FROM records WHERE is_deleted = 1
                UNION ALL
                SELECT 'task' AS entity_type, id, title, deleted_at, file_path, status
                FROM tasks WHERE is_deleted = 1
                UNION ALL
                SELECT 'project' AS entity_type, id, name AS title, deleted_at, file_path, status
                FROM projects WHERE is_deleted = 1
                UNION ALL
                SELECT 'problem' AS entity_type, id, title, deleted_at, file_path, status
                FROM problems WHERE is_deleted = 1
                UNION ALL
                SELECT 'knowledge' AS entity_type, id, title, deleted_at, file_path, reading_status AS status
                FROM knowledge_articles WHERE is_deleted = 1
                ORDER BY deleted_at DESC
                """
            ).fetchall()
        all_items = [dict(r) for r in rows]
        total = len(all_items)
        start = (page - 1) * page_size
        return all_items[start : start + page_size], total

    def get_versions(self, record_id: str) -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            rec = RecordRepo.get_by_id(conn, record_id, include_deleted=True)
            if not rec:
                raise AppError("E-2001", "工作记录不存在", status_code=404)
            versions = RecordRepo.list_versions(conn, "record", record_id)
        for v in versions:
            try:
                fm, body = self.md.read_entity(v["file_path"])
                v["title"] = fm.get("title", "")
                v["content"] = body
            except AppError:
                v["title"] = ""
                v["content"] = ""
        return versions

    def rollback_version(self, record_id: str, version_number: int) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            versions = RecordRepo.list_versions(conn, "record", record_id)
        target = next((v for v in versions if v["version_number"] == version_number), None)
        if not target:
            raise AppError("E-2001", "历史版本不存在", status_code=404)
        fm, body = self.md.read_entity(target["file_path"])
        return self.update_record(
            record_id,
            RecordUpdate(
                title=fm.get("title", ""),
                content=body,
                tags=fm.get("tags", []),
            ),
        )

    def batch_action(self, req: RecordBatchRequest) -> dict[str, Any]:
        affected = 0
        for rec_id in req.ids:
            if req.action == "assign_project":
                self.update_record(
                    rec_id, RecordUpdate(project_id=req.payload.get("project_id"))
                )
                affected += 1
            elif req.action == "add_tags":
                add_tags = req.payload.get("tags") or []
                with self.db.read_conn() as conn:
                    existing_tags = TagRepo.get_record_tag_names(conn, rec_id)
                merged = list(dict.fromkeys([*existing_tags, *add_tags]))
                self.update_record(rec_id, RecordUpdate(tags=merged))
                affected += 1
            elif req.action == "organize":
                self.update_record(
                    rec_id,
                    RecordUpdate(
                        project_id=req.payload.get("project_id"),
                        status="organized",
                    ),
                )
                affected += 1
            elif req.action == "delete":
                self.soft_delete(rec_id)
                affected += 1
            elif req.action == "restore":
                self.restore_record(rec_id)
                affected += 1
        return {"affected": affected}
