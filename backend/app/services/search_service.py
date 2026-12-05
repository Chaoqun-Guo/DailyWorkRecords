"""Search service wrapping SearchRepo and checking index rebuild status."""

from __future__ import annotations

from typing import Any

from app.database import Database
from app.exceptions import AppError
from app.repositories.search_repo import SearchRepo


class SearchService:
    def __init__(self, db: Database) -> None:
        self.db = db

    def search(
        self,
        q: str,
        types: str | None = None,
        project_id: str | None = None,
        tags: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        if self.db.rebuilding:
            raise AppError("E-5003", "索引重建中，请稍后重试", status_code=503)

        type_set = {t.strip() for t in types.split(",") if t.strip()} if types else None
        tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else None

        with self.db.read_conn() as conn:
            all_items = SearchRepo.search_all(
                conn,
                query=q,
                types=type_set,
                project_id=project_id,
                tags=tag_list,
                start_date=start_date,
                end_date=end_date,
            )
        total = len(all_items)
        start = (page - 1) * page_size
        return all_items[start : start + page_size], total
