"""Common Pydantic schemas and response helpers."""

from __future__ import annotations

from typing import Any

from app.config import request_id_ctx


def ok_response(data: Any = None, message: str = "ok") -> dict[str, Any]:
    """Build standard API success envelope."""
    return {
        "code": 0,
        "message": message,
        "data": data,
        "request_id": request_id_ctx.get(),
    }


def paginated_data(items: list[Any], total: int, page: int, page_size: int) -> dict[str, Any]:
    """Build standard paginated payload."""
    total_pages = max(1, (total + page_size - 1) // page_size) if total > 0 else 0
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
    }
