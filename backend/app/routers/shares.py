"""Admin and anonymous public routes for read-only share links."""

from __future__ import annotations

from collections import OrderedDict
from threading import Lock
from time import monotonic
from typing import Any

from app.exceptions import AppError

from fastapi import APIRouter, Depends, Header, Query, Request

from app.auth import require_auth
from app.database import Database, get_db
from app.schemas.common import ok_response
from app.schemas.share import (
    ShareBatchRequest,
    ShareCreateRequest,
    ShareEntityType,
    ShareStatusFilter,
    ShareVerifyRequest,
)
from app.services.share_service import ShareService

admin_router = APIRouter(
    prefix="/api/v1/shares",
    tags=["Shares"],
    dependencies=[Depends(require_auth)],
)

public_router = APIRouter(
    prefix="/api/v1/public/shares",
    tags=["PublicShares"],
)


class ShareVerificationWindow:
    """Bound concurrent verification work per share and direct client in the single worker."""

    def __init__(self):
        self._lock = Lock()
        self._attempts = OrderedDict()

    def reserve(self, key):
        now = monotonic()
        with self._lock:
            since, count = self._attempts.get(key, (now, 0))
            if now - since >= 60:
                since, count = now, 0
            if count >= 5:
                raise AppError("E-1003", "验证次数过多，请稍后重试", status_code=429)
            self._attempts[key] = (since, count + 1)
            self._attempts.move_to_end(key)
            if len(self._attempts) > 2048:
                self._attempts.popitem(last=False)

    def clear(self, key):
        with self._lock:
            self._attempts.pop(key, None)


def _svc(request: Request, db: Database) -> ShareService:
    return ShareService(db, request.app.state.settings)


@admin_router.get("")
def list_shares(
    request: Request,
    entity_type: ShareEntityType | None = None,
    entity_id: str | None = None,
    status: ShareStatusFilter | None = None,
    has_password: bool | None = None,
    q: str | None = None,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """List created share links with optional entity, status, password, and keyword filters."""
    items = _svc(request, db).list_shares(
        entity_type=entity_type,
        entity_id=entity_id,
        status=status,
        has_password=has_password,
        q=q,
    )
    return ok_response({"items": items, "total": len(items)})


@admin_router.post("/batch")
def batch_shares(
    body: ShareBatchRequest,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Batch revoke or permanently delete selected share links."""
    res = _svc(request, db).batch_action(body.ids, body.action)
    verb = "吊销" if body.action == "revoke" else "永久删除"
    return ok_response(res, message=f"已批量{verb} {res['affected']} 条分享链接")


@admin_router.post("", status_code=201)
def create_share(
    body: ShareCreateRequest,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Create a read-only share link for a record, knowledge article, or report."""
    return ok_response(_svc(request, db).create_share(body))


@admin_router.delete("/inactive")
def cleanup_inactive_shares(
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Permanently delete all revoked or expired share links."""
    return ok_response(_svc(request, db).cleanup_inactive_shares())


@admin_router.delete("/{share_id}")
def revoke_or_delete_share(
    share_id: str,
    request: Request,
    permanent: bool = Query(default=False),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Revoke an active share link by default, or delete it permanently when permanent=true."""
    return ok_response(_svc(request, db).revoke_share(share_id, permanent=permanent))


@public_router.get("/{share_code}")
def get_public_share(
    share_code: str,
    request: Request,
    x_share_token: str | None = Header(default=None, alias="X-Share-Token"),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Anonymous reader endpoint returning locked metadata or unlocked sanitized content."""
    return ok_response(_svc(request, db).get_public_share(share_code, share_token=x_share_token))


@public_router.post("/{share_code}/verify")
def verify_public_share(
    share_code: str,
    body: ShareVerifyRequest,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Verify share password and return a 12h scoped share JWT."""
    window = request.app.state.share_verifications
    key = (share_code, request.client.host if request.client else "")
    window.reserve(key)
    result = _svc(request, db).verify_public_share(share_code, body.password)
    window.clear(key)
    return ok_response(result)
