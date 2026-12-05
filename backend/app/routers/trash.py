"""Unified Trash routes across all entity types."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.auth import require_auth
from app.database import Database, get_db
from app.schemas.common import ok_response
from app.services.trash_service import TrashService

router = APIRouter(prefix="/api/v1/trash", tags=["Trash"], dependencies=[Depends(require_auth)])


@router.post("/{entity_type}/{entity_id}/restore")
def restore_any(
    entity_type: str, entity_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response(TrashService(db, request.app.state.settings).restore(entity_type, entity_id))


@router.delete("/{entity_type}/{entity_id}/permanent")
def permanent_delete_any(
    entity_type: str, entity_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    TrashService(db, request.app.state.settings).permanent_delete(entity_type, entity_id)
    return ok_response(None, message="已彻底删除")
