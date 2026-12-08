"""Scoped API token management routes (/api/v1/tokens)."""

from __future__ import annotations

import secrets
import uuid
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from app.auth import parse_token_scopes, require_auth
from app.config import Settings
from app.database import Database, get_db
from app.exceptions import AppError
from app.repositories.token_repo import TokenRepo, is_token_active
from app.schemas.common import ok_response
from app.schemas.ingest import VALID_TOKEN_SCOPES, TokenCreateRequest
from app.utils.security_utils import hash_api_token
from app.utils.time_utils import now_dt, now_iso

router = APIRouter(
    prefix="/api/v1/tokens",
    tags=["Tokens"],
    dependencies=[Depends(require_auth)],
)


def _with_active_flag(row: dict[str, Any]) -> dict[str, Any]:
    scopes = sorted(parse_token_scopes(row.get("scope")))
    return {**row, "scopes": scopes, "is_active": is_token_active(row)}


@router.get("")
def list_tokens(db: Database = Depends(get_db)) -> dict[str, Any]:
    """List scoped API token metadata without secrets or hashes."""
    with db.read_conn() as conn:
        rows = TokenRepo.list_tokens(conn)
    items = [_with_active_flag(r) for r in rows]
    return ok_response({"items": items, "total": len(items)})


@router.post("", status_code=201)
def create_token(
    body: TokenCreateRequest,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Create a scoped ingest API token and return the plaintext secret once."""
    settings: Settings = request.app.state.settings
    name = body.name.strip()
    if not name:
        raise AppError("E-3001", "Token 名称不能为空", status_code=400)

    raw_token = "wl_" + secrets.token_urlsafe(24)
    token_prefix = raw_token[:12]
    token_hash = hash_api_token(raw_token)
    created_dt = now_dt(settings.tz)
    created_at = created_dt.isoformat(timespec="seconds")
    expires_at = (
        (created_dt + timedelta(days=body.expires_days)).isoformat(timespec="seconds")
        if body.expires_days is not None
        else None
    )

    raw_scopes = body.scopes or ["ingest:write"]
    valid_set = set(VALID_TOKEN_SCOPES)
    clean_scopes: list[str] = []
    for s in raw_scopes:
        tok = str(s).strip()
        if not tok:
            continue
        if tok not in valid_set:
            raise AppError("E-3001", f"不支持的 Token Scope: {tok}", status_code=400)
        if tok not in clean_scopes:
            clean_scopes.append(tok)
    if not clean_scopes:
        clean_scopes = ["ingest:write"]
    scope_str = ",".join(clean_scopes)

    token_id = str(uuid.uuid4())
    row = {
        "id": token_id,
        "name": name,
        "token_prefix": token_prefix,
        "token_hash": token_hash,
        "scope": scope_str,
        "expires_at": expires_at,
        "last_used_at": None,
        "revoked_at": None,
        "created_at": created_at,
    }
    with db.transaction() as conn:
        TokenRepo.create_token(conn, row)

    return ok_response(
        {
            "id": token_id,
            "name": name,
            "token_prefix": token_prefix,
            "scope": scope_str,
            "scopes": clean_scopes,
            "expires_at": expires_at,
            "last_used_at": None,
            "revoked_at": None,
            "created_at": created_at,
            "is_active": True,
            "token": raw_token,
        }
    )


@router.delete("/inactive")
def cleanup_inactive_tokens(db: Database = Depends(get_db)) -> dict[str, Any]:
    """Permanently delete all revoked or expired API tokens."""
    with db.transaction() as conn:
        removed = TokenRepo.delete_inactive_tokens(conn)
    return ok_response({"removed": removed})


@router.delete("/{token_id}")
def revoke_or_delete_token(
    token_id: str,
    request: Request,
    permanent: bool = Query(default=False),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Revoke an API token by default, or permanently delete it when permanent=true."""
    settings: Settings = request.app.state.settings
    with db.read_conn() as conn:
        existing = TokenRepo.get_by_id(conn, token_id)
    if not existing:
        raise AppError("E-2001", "API Token 不存在", status_code=404, detail=token_id)

    if permanent:
        with db.transaction() as conn:
            TokenRepo.delete_token(conn, token_id)
        return ok_response({"id": token_id, "deleted": True})

    ts = now_iso(settings.tz)
    with db.transaction() as conn:
        TokenRepo.revoke_token(conn, token_id, ts)
        updated = TokenRepo.get_by_id(conn, token_id)

    assert updated is not None
    return ok_response(_with_active_flag(updated))
