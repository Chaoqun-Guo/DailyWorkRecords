"""Attachment schemas."""

from pydantic import BaseModel


class AttachmentInfo(BaseModel):
    id: str
    record_id: str | None
    original_name: str
    stored_name: str
    file_path: str
    mime_type: str
    size_bytes: int
    created_at: str
    url: str
