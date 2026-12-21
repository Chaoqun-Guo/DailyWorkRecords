"""Business logic for read-only share links (admin CRUD & anonymous reader)."""

from __future__ import annotations

import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt

from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.repositories.knowledge_repo import KnowledgeRepo
from app.repositories.markdown_repo import MarkdownRepo
from app.repositories.record_repo import RecordRepo
from app.repositories.report_repo import ReportRepo
from app.repositories.share_repo import ShareRepo
from app.repositories.tag_repo import TagRepo
from app.schemas.share import ShareCreateRequest
from app.utils.security_utils import hash_password, verify_password
from app.utils.time_utils import now_dt, now_iso

SHARE_TOKEN_EXPIRE_SECONDS = 12 * 3600


def _is_expired(expires_at: str | None) -> bool:
    """Return True if expires_at is set and current UTC time has reached it."""
    if not expires_at:
        return False
    exp_dt = datetime.fromisoformat(expires_at)
    if exp_dt.tzinfo is None:
        exp_dt = exp_dt.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) >= exp_dt


def _to_admin_dict(row: dict[str, Any]) -> dict[str, Any]:
    """Convert share_links DB row into a safe admin representation without password_hash."""
    has_password = bool(row["has_password"]) if "has_password" in row else bool(row.get("password_hash"))
    is_active = row.get("revoked_at") is None and not _is_expired(row.get("expires_at"))
    share_code = row["share_code"]
    return {
        "id": row["id"],
        "share_code": share_code,
        "entity_type": row["entity_type"],
        "entity_id": row["entity_id"],
        "title_snapshot": row["title_snapshot"],
        "has_password": has_password,
        "expires_at": row.get("expires_at"),
        "view_count": int(row.get("view_count", 0)),
        "revoked_at": row.get("revoked_at"),
        "created_at": row["created_at"],
        "is_active": is_active,
        "share_path": f"#/share/{share_code}",
    }


def _resolve_entity(
    conn: sqlite3.Connection, entity_type: str, entity_id: str
) -> tuple[str, str, list[str], str] | None:
    """Resolve an active entity to (title, file_path, tags, updated_at), or None if absent/deleted."""
    if entity_type == "record":
        row = RecordRepo.get_by_id(conn, entity_id)
        if row is None:
            return None
        title = row["title"] or f"工作记录 ({row['record_date']})"
        tags = TagRepo.get_record_tag_names(conn, entity_id)
        return title, row["file_path"], tags, row["updated_at"]

    if entity_type == "knowledge":
        row = KnowledgeRepo.get_by_id(conn, entity_id)
        if row is None:
            return None
        tags = KnowledgeRepo.get_tag_names(conn, entity_id)
        return row["title"], row["file_path"], tags, row["updated_at"]

    if entity_type == "report":
        row = ReportRepo.get_by_id(conn, entity_id)
        if row is None:
            return None
        title = f"{row['type'].upper()} · {row['report_date']}"
        return title, row["file_path"], [], row["updated_at"]

    return None


class ShareService:
    """Manages read-only share links and scoped public access."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.md = MarkdownRepo(settings.root_path)

    def create_share(self, req: ShareCreateRequest) -> dict[str, Any]:
        """Validate target entity & Markdown file on disk, then persist a share link."""
        with self.db.read_conn() as conn:
            resolved = _resolve_entity(conn, req.entity_type, req.entity_id)
        if resolved is None:
            raise AppError("E-2001", "分享目标不存在或已删除", status_code=404, detail=req.entity_id)

        title, file_path, _tags, _updated_at = resolved
        # Ensure the canonical Markdown file exists on disk
        self.md.read_entity(file_path)

        share_id = str(uuid.uuid4())
        share_code = secrets.token_urlsafe(12)
        password = req.password or ""
        # Mirror the browser's whitespace set, including the byte order mark.
        if password and all(ch.isspace() or ch == "\ufeff" for ch in password):
            raise AppError("E-3001", "分享密码不能全为空白", status_code=422)
        password_hash = hash_password(password) if password else ""

        created_dt = now_dt(self.settings.tz)
        created_at = created_dt.isoformat(timespec="seconds")
        expires_at = (
            (created_dt + timedelta(days=req.expires_days)).isoformat(timespec="seconds")
            if req.expires_days is not None
            else None
        )

        row = {
            "id": share_id,
            "share_code": share_code,
            "entity_type": req.entity_type,
            "entity_id": req.entity_id,
            "title_snapshot": title,
            "password_hash": password_hash,
            "expires_at": expires_at,
            "view_count": 0,
            "revoked_at": None,
            "created_at": created_at,
        }
        with self.db.transaction() as conn:
            ShareRepo.insert_share(conn, row)
        return _to_admin_dict(row)

    def list_shares(
        self,
        entity_type: str | None = None,
        entity_id: str | None = None,
        status: str | None = None,
        has_password: bool | None = None,
        q: str | None = None,
    ) -> list[dict[str, Any]]:
        """List share links with optional entity, status, protection, and keyword filters."""
        with self.db.read_conn() as conn:
            rows = ShareRepo.list_shares(conn, entity_type=entity_type, entity_id=entity_id)
        items = [_to_admin_dict(r) for r in rows]
        if status == "active":
            items = [it for it in items if it["is_active"]]
        elif status == "revoked":
            items = [it for it in items if it["revoked_at"] is not None]
        elif status == "expired":
            items = [
                it for it in items if it["revoked_at"] is None and _is_expired(it.get("expires_at"))
            ]
        elif status == "inactive":
            items = [it for it in items if not it["is_active"]]

        if has_password is not None:
            items = [it for it in items if bool(it["has_password"]) is has_password]

        kw = (q or "").strip().lower()
        if kw:
            items = [
                it
                for it in items
                if kw in (it.get("title_snapshot") or "").lower()
                or kw in (it.get("share_code") or "").lower()
            ]
        return items

    def batch_action(self, share_ids: list[str], action: str) -> dict[str, Any]:
        """Batch revoke or permanently delete share links by id list."""
        unique_ids = list(dict.fromkeys(sid.strip() for sid in share_ids if sid and sid.strip()))
        if not unique_ids:
            raise AppError("E-3001", "请至少选择一条分享链接", status_code=400)
        ts = now_iso(self.settings.tz)
        with self.db.transaction() as conn:
            if action == "revoke":
                affected = ShareRepo.revoke_shares_by_ids(conn, unique_ids, ts)
            elif action == "delete":
                affected = ShareRepo.delete_shares_by_ids(conn, unique_ids)
            else:
                raise AppError("E-3001", f"不支持的批量操作: {action}", status_code=400)
        return {"action": action, "affected": affected}

    def revoke_share(self, share_id: str, permanent: bool = False) -> dict[str, Any]:
        """Revoke an existing share link by id, or delete it permanently."""
        with self.db.read_conn() as conn:
            existing = ShareRepo.get_by_id(conn, share_id)
        if existing is None:
            raise AppError("E-2001", "分享链接不存在", status_code=404, detail=share_id)

        if permanent:
            with self.db.transaction() as conn:
                ShareRepo.delete_share(conn, share_id)
            return {"id": share_id, "deleted": True}

        ts = now_iso(self.settings.tz)
        with self.db.transaction() as conn:
            ShareRepo.revoke_share(conn, share_id, ts)
            updated = ShareRepo.get_by_id(conn, share_id)
        assert updated is not None
        return _to_admin_dict(updated)

    def cleanup_inactive_shares(self) -> dict[str, int]:
        """Delete all revoked or expired share links from SQLite."""
        with self.db.read_conn() as conn:
            rows = ShareRepo.list_shares(conn)
        victim_ids = [
            r["id"]
            for r in rows
            if r.get("revoked_at") is not None or _is_expired(r.get("expires_at"))
        ]
        if not victim_ids:
            return {"removed": 0}
        with self.db.transaction() as conn:
            removed = ShareRepo.delete_shares_by_ids(conn, victim_ids)
        return {"removed": removed}

    def _load_valid_public_share(
        self, share_code: str
    ) -> tuple[dict[str, Any], str, str, list[str], str]:
        """Verify share existence, active state, target entity, and Markdown file on disk."""
        with self.db.read_conn() as conn:
            share = ShareRepo.get_by_code(conn, share_code)
            if (
                share is None
                or share.get("revoked_at") is not None
                or _is_expired(share.get("expires_at"))
            ):
                raise AppError("E-2001", "分享链接不存在或已失效", status_code=404)

            resolved = _resolve_entity(conn, share["entity_type"], share["entity_id"])
            if resolved is None:
                raise AppError("E-2001", "分享链接不存在或已失效", status_code=404)

        title, file_path, tags, updated_at = resolved
        try:
            _, content = self.md.read_entity(file_path)
        except AppError as exc:
            raise AppError("E-2001", "分享链接不存在或已失效", status_code=404) from exc

        return share, title, content, tags, updated_at

    def _is_share_token_valid(self, share_code: str, share_token: str | None) -> bool:
        """Verify scoped share JWT matches audience and exact share_code."""
        raw = (share_token or "").strip()
        if not raw:
            return False
        try:
            payload = jwt.decode(
                raw,
                self.settings.worklog_secret_key,
                algorithms=["HS256"],
                audience="share",
            )
        except jwt.PyJWTError:
            return False
        return payload.get("sub") == "share" and payload.get("share_code") == share_code

    def get_public_share(
        self, share_code: str, share_token: str | None = None
    ) -> dict[str, Any]:
        """Return locked metadata or unlocked sanitized public content for anonymous readers."""
        share, title, content, tags, updated_at = self._load_valid_public_share(share_code)
        requires_password = bool(share["password_hash"])

        if requires_password and not self._is_share_token_valid(share_code, share_token):
            return {
                "share_code": share_code,
                "requires_password": True,
                "unlocked": False,
                "entity_type": share["entity_type"],
                "title": title,
                "expires_at": share["expires_at"],
            }

        with self.db.transaction() as conn:
            new_view_count = ShareRepo.increment_view_count(conn, share["id"])

        return {
            "share_code": share_code,
            "requires_password": requires_password,
            "unlocked": True,
            "entity_type": share["entity_type"],
            "title": title,
            "content": content,
            "tags": tags,
            "updated_at": updated_at,
            "expires_at": share["expires_at"],
            "view_count": new_view_count,
        }

    def verify_public_share(self, share_code: str, password: str) -> dict[str, Any]:
        """Verify share password (if set) and issue a 12h scoped share JWT."""
        share, _title, _content, _tags, _updated_at = self._load_valid_public_share(share_code)
        if share["password_hash"] and not verify_password(password, share["password_hash"]):
            raise AppError("E-1003", "访问密码错误", status_code=401)

        now_utc = datetime.now(timezone.utc)
        exp = now_utc + timedelta(seconds=SHARE_TOKEN_EXPIRE_SECONDS)
        payload = {
            "sub": "share",
            "aud": "share",
            "share_code": share_code,
            "iat": int(now_utc.timestamp()),
            "exp": int(exp.timestamp()),
        }
        token = jwt.encode(payload, self.settings.worklog_secret_key, algorithm="HS256")
        return {"share_token": token, "expires_in": SHARE_TOKEN_EXPIRE_SECONDS}
