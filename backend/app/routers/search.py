"""Full-text search API route (A-130)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from app.auth import require_auth
from app.database import Database, get_db
from app.schemas.common import ok_response, paginated_data
from app.services.search_service import SearchService

router = APIRouter(
    prefix="/api/v1/search", tags=["Search"], dependencies=[Depends(require_auth)]
)


@router.get("")
def search(
    q: str = Query(..., min_length=1),
    types: str | None = None,
    project_id: str | None = None,
    tags: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items, total = SearchService(db).search(
        q=q,
        types=types,
        project_id=project_id,
        tags=tags,
        start_date=start_date,
        end_date=end_date,
        page=page,
        page_size=page_size,
    )
    return ok_response(paginated_data(items, total, page, page_size))
