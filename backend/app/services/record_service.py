"""Business logic for work records, Inbox, backfill, batch ops, versions, and trash."""

from __future__ import annotations

import logging
import re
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
from app.schemas.knowledge import KnowledgeCreate
from app.schemas.problem import ProblemCreate
from app.schemas.record import (
    RecordBatchRequest,
    RecordClassifyRequest,
    RecordConvertRequest,
    RecordCreate,
    RecordUpdate,
)
from app.schemas.task import TaskCreate
from app.services.file_batch import check_project_links, mutation, validate_links
from app.services.inbox_links import conversion_detail
from app.services.knowledge_service import KnowledgeService
from app.services.problem_service import ProblemService
from app.services.task_service import TaskService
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
            backlinks = WikilinkRepo.get_backlinks(conn, "record", row["id"], row.get("title", "")) if include_content else []
            outgoing = WikilinkRepo.get_outgoing_links(conn, "record", row["id"]) if include_content else []
            if row.get("project_name") is None and row.get("project_id"):
                project = conn.execute(
                    "SELECT name FROM projects WHERE id = ? AND is_deleted = 0",
                    (row["project_id"],),
                ).fetchone()
                row = {**row, "project_name": project["name"] if project else None}
        return self._present_record(row, tags, attachments, include_content, backlinks, outgoing)

    def _present_record(self, row, tags, attachments, include_content=False, backlinks=None, outgoing_links=None):
        project_name = row.get("project_name")
        try:
            meta, body = self.md.read_entity(row["file_path"])
        except AppError:
            meta, body = {}, ""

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
            from app.services.record_matches import classification
            data.update(conversion_detail(self.db, meta))
            data["suggested_type"] = classification(row, (row["title"] or "") + " " + body[:20000])
            data["content"] = body
            data["urls"] = extract_urls(body)
            data["backlinks"] = backlinks
            data["outgoing_links"] = outgoing_links
        return data

    def create_record(self, req: RecordCreate) -> dict[str, Any]:
        with mutation(self, "record.create_record") as batch:
            return self._create_record(batch, req)

    @staticmethod
    def _attachment_ids(explicit, body):
        inline = re.findall(r"/api/v1/attachments/([0-9a-fA-F-]{36})(?![\w-])", body)
        return list(dict.fromkeys([*explicit, *inline]))

    def _create_record(self, batch, req):
        with batch.transaction() as conn:
            row = self.stage_create(batch, conn, req)
        logger.info("Record created", extra={"data": {"record_id": row["id"], "status": row["status"]}})
        return self._enrich_record(row, include_content=True)

    def stage_create(self, batch, conn, req):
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
        attachments = self._attachment_ids(req.attachments, req.content)
        batch.entity(file_path, self._build_frontmatter(row, tags, attachments), req.content)
        validate_links(conn, row)
        check_project_links(conn, row, None, req.confirm_cross_project)
        RecordRepo.insert(conn, row)
        synced_tags = TagRepo.sync_record_tags(conn, rec_id, tags, ts)
        AttachmentRepo.bind_to_record(conn, attachments, rec_id)
        WikilinkRepo.sync_links(conn, "record", rec_id, req.content, ts)
        RecordRepo.sync_fts(conn, rec_id, row["title"], req.content, synced_tags)
        return row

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
            conn.execute("BEGIN")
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
            tags, attachments = RecordRepo.page_relations(conn, [r["id"] for r in rows])
        items = [self._present_record(r, tags[r["id"]], attachments[r["id"]]) for r in rows]
        return items, total

    def update_record(self, record_id: str, req: RecordUpdate) -> dict[str, Any]:
        with mutation(self, "record.update_record") as batch:
            return self._update_record(batch, record_id, req)

    def _update_record(self, batch, record_id, req):
        with batch.transaction() as conn:
            updated_row = self._stage_update(batch, conn, record_id, req)
        logger.info("Record updated", extra={"data": {"record_id": record_id}})
        return self._enrich_record(updated_row, include_content=True)

    def _stage_update(self, batch, conn, record_id, req):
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
        new_atts = self._attachment_ids(req.attachments if req.attachments is not None else old_att_ids, new_body)

        # Save version snapshot if title or body changed
        content_changed = (new_body != old_body) or (new_title != existing["title"])

        new_file_path = _compute_record_path(new_status, new_date, record_id)
        if new_file_path != existing["file_path"]:
            batch.put(existing["file_path"], None)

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
        batch.entity(new_file_path, {**old_fm, **new_fm}, new_body)

        if content_changed:
            ver_num = RecordRepo.next_version_number(conn, "record", record_id)
            snap_path = f"versions/{record_id}/v{ver_num}.md"
            batch.entity(snap_path, old_fm, old_body)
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
        validate_links(conn, updated_row, existing)
        check_project_links(conn, updated_row, existing, req.confirm_cross_project)
        RecordRepo.update(conn, record_id, updated_row)
        synced_tags = TagRepo.sync_record_tags(conn, record_id, new_tags, ts)
        for removed in set(old_att_ids) - set(new_atts):
            conn.execute("UPDATE attachments SET record_id=NULL WHERE id=? AND record_id=?",
                         (removed, record_id))
        AttachmentRepo.bind_to_record(conn, new_atts, record_id)
        WikilinkRepo.sync_links(conn, "record", record_id, new_body, ts)
        RecordRepo.sync_fts(conn, record_id, new_title, new_body, synced_tags)

        return updated_row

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

    def convert_inbox(self, record_id: str, req: RecordConvertRequest) -> dict[str, Any]:
        """Create exactly one target and move the original without rewriting its body or bindings."""
        with mutation(self, "record.convert_inbox") as batch:
            with batch.transaction() as conn:
                row = RecordRepo.get_by_id(conn, record_id)
                if not row:
                    raise AppError("E-2001", "工作记录不存在", status_code=404)
                if row["status"] != "inbox":
                    raise AppError("E-3001", "记录已整理或转化，请刷新查看", status_code=409)
                meta, body = self.md.read_entity(row["file_path"])
                if meta.get("id") != record_id or "conversion" in meta:
                    raise AppError("E-3001", "原记录标识不符或已转化，请刷新核对", status_code=409)
                dest = _compute_record_path("organized", row["record_date"], record_id)
                if batch.target(dest).exists():
                    raise AppError("E-4007", "归档路径已存在，已停止转化", status_code=409)

                title = req.title or row["title"].strip() or body.strip().partition("\n")[0][:80].strip()
                if not title:
                    raise AppError("E-3001", "请填写目标标题", status_code=422)
                fields = dict(title=title, project_id=row["project_id"])
                if req.target == "task":
                    service = TaskService(self.db, self.settings)
                    create = TaskCreate(**fields, description=body)
                elif req.target == "problem":
                    service = ProblemService(self.db, self.settings)
                    # Reserved section headings in a note must not split the new problem.
                    text = re.sub(r"(?m)^[ \t]*## (问题现象|原因分析|解决方案)[ \t]*$", r"### \1", body)
                    create = ProblemCreate(**fields, phenomenon=text)
                else:
                    service = KnowledgeService(self.db, self.settings)
                    tags = TagRepo.get_record_tag_names(conn, record_id)
                    create = KnowledgeCreate(**fields, content=body, tags=tags)
                target = service.stage_create(batch, conn, create, source_record_id=record_id)
                target["source_record_id"] = record_id

                # Provenance survives reassignment of the editable task/problem fields.
                link = {"type": req.target, "id": target["id"]}
                changes = dict(status="organized", updated_at=now_iso(self.settings.tz))
                if row["type"] == "inbox":
                    changes["type"] = "note"
                if req.target in ("task", "problem") and not row[req.target + "_id"]:
                    changes[req.target + "_id"] = target["id"]
                batch.put(row["file_path"], None)
                batch.entity(dest, {**meta, **changes, "conversion": link}, body)
                row.update(changes, file_path=dest)
                RecordRepo.update(conn, record_id, row)
            return {"record": self._enrich_record(row), "target": target}

    def classify_inbox(self, record_id: str, req: RecordClassifyRequest) -> dict[str, Any]:
        with mutation(self, "record.classify_inbox") as batch:
            with self.db.read_conn() as conn:
                existing = RecordRepo.get_by_id(conn, record_id, include_deleted=False)
            if not existing:
                raise AppError("E-2001", "工作记录不存在", status_code=404)
            if existing["status"] != "inbox":
                raise AppError("E-3001", "该记录已不在收件箱，请刷新", status_code=409)
            fields = req.model_dump(exclude_unset=True)
            for name in ("project_id", "task_id", "problem_id"):
                if name in fields and fields[name] is None:
                    fields[name] = ""
            fields["type"] = "note" if req.type == "inbox" else req.type
            return self._update_record(batch, record_id, RecordUpdate(**fields, status="organized"))

    def soft_delete(self, record_id: str) -> None:
        with mutation(self, "record.soft_delete") as batch, batch.transaction() as conn:
            self._stage_delete(batch, conn, record_id)
        logger.info("Record moved to trash", extra={"data": {"record_id": record_id}})

    def _stage_delete(self, batch, conn, record_id):
        existing = RecordRepo.get_by_id(conn, record_id, include_deleted=False)
        if not existing:
            raise AppError("E-2001", "工作记录不存在", status_code=404, detail=record_id)

        ts = now_iso(self.settings.tz)
        trash_path = batch.move_to_trash(existing["file_path"], "records", record_id)
        RecordRepo.mark_deleted(conn, record_id, ts, trash_path)

    def restore_record(self, record_id: str) -> dict[str, Any]:
        from app.services.trash_service import TrashService
        return TrashService(self.db, self.settings).restore("record", record_id)

    def permanent_delete(self, record_id: str) -> None:
        from app.services.trash_service import TrashService
        TrashService(self.db, self.settings).permanent_delete("record", record_id)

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
        from app.services.trash_service import TrashService

        if len(set(req.ids)) != len(req.ids):
            raise AppError("E-3001", "批量记录不能重复", 422)
        project = req.payload.get("project_id")
        tags = req.payload.get("tags", [])
        if ((project is not None and not isinstance(project, str))
                or not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags)):
            raise AppError("E-3001", "请核对批量操作的项目和标签", 422)
        trash = TrashService(self.db, self.settings)
        with mutation(self, "record.batch") as batch, batch.transaction() as conn:
            for rid in req.ids:
                if req.action == "delete":
                    self._stage_delete(batch, conn, rid)
                elif req.action == "restore":
                    trash.stage_restore(batch, conn, "record", rid)
                else:
                    update = RecordUpdate(confirm_cross_project=req.confirm_cross_project)
                    if req.action in ("assign_project", "organize"):
                        update.project_id = project
                    if req.action == "organize":
                        update.status = "organized"
                    if tags and req.action in ("add_tags", "organize"):
                        current = TagRepo.get_record_tag_names(conn, rid)
                        update.tags = list(dict.fromkeys([*current, *tags]))
                    self._stage_update(batch, conn, rid, update)
        return {"affected": len(req.ids)}
