"""Search service supporting FTS5 exact match, local semantic vectors, and RRF hybrid ranking."""

from __future__ import annotations

from typing import Any, Literal

from app.database import Database
from app.exceptions import AppError
from app.repositories.search_repo import SearchRepo
from app.services.vector_search_service import VectorSearchService

SearchMode = Literal["fts", "semantic", "hybrid"]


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
        mode: SearchMode = "fts",
    ) -> tuple[list[dict[str, Any]], int]:
        if self.db.rebuilding:
            raise AppError("E-5003", "索引重建中，请稍后重试", status_code=503)

        type_set = {t.strip() for t in types.split(",") if t.strip()} if types else None
        tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else None

        if mode == "semantic":
            all_items = VectorSearchService(self.db).search_semantic(
                q,
                types=type_set,
                project_id=project_id,
                tags=tag_list,
                start_date=start_date,
                end_date=end_date,
                limit=100,
            )
        elif mode == "hybrid":
            with self.db.read_conn() as conn:
                fts_items = SearchRepo.search_all(
                    conn,
                    query=q,
                    types=type_set,
                    project_id=project_id,
                    tags=tag_list,
                    start_date=start_date,
                    end_date=end_date,
                )
            sem_items = VectorSearchService(self.db).search_semantic(
                q,
                types=type_set,
                project_id=project_id,
                tags=tag_list,
                start_date=start_date,
                end_date=end_date,
                limit=100,
            )
            fused: dict[tuple[str, str], dict[str, Any]] = {}
            for rank, it in enumerate(fts_items):
                key = (it["entity_type"], it["id"])
                fused[key] = {
                    **it,
                    "_rrf": 1.2 / (60.0 + rank),
                    "match_mode": "fts",
                }
            for rank, it in enumerate(sem_items):
                key = (it["entity_type"], it["id"])
                add = 1.0 / (60.0 + rank)
                if key in fused:
                    fused[key]["_rrf"] += add
                    fused[key]["match_mode"] = "hybrid"
                else:
                    fused[key] = {**it, "_rrf": add, "match_mode": "semantic"}
            all_items = sorted(fused.values(), key=lambda x: (x["_rrf"], x.get("updated_at") or ""), reverse=True)
            for it in all_items:
                it["score"] = round(float(it.pop("_rrf", 0.0)), 6)
        else:
            with self.db.read_conn() as conn:
                # Count and rows observe the same SQLite read snapshot.
                conn.execute("BEGIN")
                items, total = SearchRepo.search_page(
                    conn, q, types=type_set, project_id=project_id, tags=tag_list,
                    start_date=start_date, end_date=end_date,
                    offset=(page - 1) * page_size, limit=page_size,
                )
            for item in items:
                item["match_mode"] = "fts"
            return items, total

        total = len(all_items)
        start = (page - 1) * page_size
        return all_items[start : start + page_size], total


def trace(db, settings, kind, key, page):
    from app.repositories.search_repo import trace_links
    from app.services.knowledge_service import KnowledgeService
    from app.services.problem_service import ProblemService
    from app.services.record_service import RecordService
    from app.services.task_service import TaskService

    provenance = None
    if kind == "record":
        detail = RecordService(db, settings).get_record(key)
        if detail.get("conversion_available"):
            link = detail["conversion"]
            provenance = (link["type"], link["id"])
    elif kind != "report":
        getter = {"task": TaskService(db, settings).get_task, "problem": ProblemService(db, settings).get_problem,
                  "knowledge": KnowledgeService(db, settings).get_article}[kind]
        detail = getter(key)
        if detail.get("source_record_available"):
            provenance = ("record", detail["source_record_id"])
    with db.read_conn() as conn:
        conn.execute("BEGIN")
        return trace_links(conn, kind, key, provenance, page, 30)
