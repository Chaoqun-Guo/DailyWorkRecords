"""Attachment upload, validation, and authenticated retrieval service."""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import Any

from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.repositories.attachment_repo import AttachmentRepo
from app.utils.file_utils import atomic_write_bytes, safe_join
from app.utils.security_utils import validate_attachment
from app.utils.time_utils import now_iso, today_str

logger = logging.getLogger("worklog.services.attachments")


class AttachmentService:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    def upload(
        self, filename: str, content_type: str | None, data: bytes, record_id: str | None = None
    ) -> dict[str, Any]:
        with self.db.maintenance_gate.writer_guard("attachment.upload"):
            ext, mime = validate_attachment(
                filename=filename,
                content_type=content_type,
                data=data,
                max_size=self.settings.max_upload_size,
            )
            att_id = str(uuid.uuid4())
            stored_name = f"{att_id}{ext}"
            day = today_str(self.settings.tz)
            rel_path = f"attachments/{day}/{stored_name}"

            attachments_root = safe_join(self.settings.root_path, "attachments")
            target = safe_join(attachments_root, day, stored_name)
            atomic_write_bytes(target, data)

            ts = now_iso(self.settings.tz)
            row = {
                "id": att_id,
                "record_id": record_id or None,
                "original_name": Path(filename).name,
                "stored_name": stored_name,
                "file_path": rel_path,
                "mime_type": mime,
                "size_bytes": len(data),
                "created_at": ts,
            }
            with self.db.transaction() as conn:
                AttachmentRepo.insert(conn, row)

            logger.info("Attachment uploaded", extra={"data": {"attachment_id": att_id, "size": len(data)}})
            return {**row, "url": f"/api/v1/attachments/{att_id}"}

    def get_download_info(self, att_id: str) -> tuple[Path, str, str]:
        with self.db.read_conn() as conn:
            row = AttachmentRepo.get_by_id(conn, att_id)
        if not row:
            raise AppError("E-2001", "附件不存在", status_code=404, detail=att_id)

        attachments_root = safe_join(self.settings.root_path, "attachments")
        rel_inside = row["file_path"]
        if rel_inside.startswith("attachments/"):
            rel_inside = rel_inside[len("attachments/") :]
        file_path = safe_join(attachments_root, rel_inside)
        if not file_path.is_file():
            raise AppError("E-2001", "附件文件在磁盘上不存在", status_code=404, detail=att_id)
        return file_path, row["mime_type"], row["original_name"]

    def delete_attachment(self, att_id: str) -> None:
        with self.db.maintenance_gate.writer_guard("attachment.delete"):
            with self.db.read_conn() as conn:
                row = AttachmentRepo.get_by_id(conn, att_id)
            if not row:
                raise AppError("E-2001", "附件不存在", status_code=404, detail=att_id)

            target = safe_join(self.settings.root_path, row["file_path"])
            if target.is_file():
                target.unlink()
            with self.db.transaction() as conn:
                AttachmentRepo.delete(conn, att_id)
            logger.info("Attachment deleted", extra={"data": {"attachment_id": att_id}})
