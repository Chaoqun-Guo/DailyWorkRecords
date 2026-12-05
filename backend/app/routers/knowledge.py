"""Knowledge base, tags, backlinks, and optional LLM routes (A-110 ~ A-120)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from app.auth import require_auth
from app.database import Database, get_db
from app.repositories.tag_repo import TagRepo
from app.schemas.common import ok_response, paginated_data
from app.schemas.knowledge import (
    KnowledgeCreate,
    KnowledgeUpdate,
    LLMAssistRequest,
    RagAskRequest,
    TagCreate,
    TagUpdate,
)
from app.services.knowledge_service import KnowledgeService
from app.services.llm_service import LLMService
from app.services.rag_service import RagService
from app.utils.time_utils import now_iso

router = APIRouter(
    prefix="/api/v1/knowledge", tags=["Knowledge"], dependencies=[Depends(require_auth)]
)


def _svc(request: Request, db: Database) -> KnowledgeService:
    return KnowledgeService(db, request.app.state.settings)


@router.get("/tags")
def list_tags(db: Database = Depends(get_db)) -> dict[str, Any]:
    with db.read_conn() as conn:
        items = TagRepo.list_tags(conn)
    return ok_response({"items": items, "total": len(items)})


@router.post("/tags", status_code=201)
def create_tag(
    body: TagCreate, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    ts = now_iso(request.app.state.settings.tz)
    with db.transaction() as conn:
        tag = TagRepo.create_tag(conn, body.name, body.color, ts)
    return ok_response(tag)


@router.put("/tags/{tag_id}")
def update_tag(
    tag_id: int, body: TagUpdate, db: Database = Depends(get_db)
) -> dict[str, Any]:
    with db.transaction() as conn:
        tag = TagRepo.update_tag(conn, tag_id, body.name, body.color)
    return ok_response(tag)


@router.delete("/tags/{tag_id}")
def delete_tag(
    tag_id: int, merge_into_id: int | None = None, db: Database = Depends(get_db)
) -> dict[str, Any]:
    with db.transaction() as conn:
        TagRepo.delete_or_merge_tag(conn, tag_id, merge_into_id)
    return ok_response(None, message="标签已处理")


@router.get("/index")
def get_knowledge_index(
    request: Request,
    group_by: str = Query(default="project", pattern="^(project|tag)$"),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response({"group_by": group_by, "items": _svc(request, db).get_index(group_by)})


@router.get("/graph")
def get_knowledge_graph(
    request: Request,
    center_type: str | None = Query(default=None, pattern="^(record|knowledge|problem|project)$"),
    center_id: str | None = None,
    depth: int = Query(default=1, ge=1, le=2),
    project_id: str | None = None,
    entity_type: str | None = None,
    include_isolated: bool = True,
    include_project_edges: bool = True,
    limit: int = Query(default=200, ge=1, le=500),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(
        _svc(request, db).get_graph(
            center_type=center_type,
            center_id=center_id,
            depth=depth,
            project_id=project_id,
            entity_type=entity_type,
            include_isolated=include_isolated,
            include_project_edges=include_project_edges,
            limit=limit,
        )
    )


@router.get("/link-suggest")
def suggest_knowledge_links(
    request: Request,
    q: str = Query(default="", max_length=100),
    limit: int = Query(default=12, ge=1, le=30),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items = _svc(request, db).suggest_links(q=q, limit=limit)
    return ok_response({"items": items, "total": len(items)})


@router.get("/articles")
def list_articles(
    request: Request,
    type: str | None = None,
    reading_status: str | None = None,
    project_id: str | None = None,
    tag: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items, total = _svc(request, db).list_articles(type, reading_status, project_id, tag, page, page_size)
    return ok_response(paginated_data(items, total, page, page_size))


@router.post("/articles", status_code=201)
def create_article(
    body: KnowledgeCreate, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response(_svc(request, db).create_article(body))


@router.get("/articles/{article_id}")
def get_article(
    article_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response(_svc(request, db).get_article(article_id))


@router.put("/articles/{article_id}")
def update_article(
    article_id: str,
    body: KnowledgeUpdate,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).update_article(article_id, body))


@router.delete("/articles/{article_id}")
def delete_article(
    article_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    _svc(request, db).soft_delete_article(article_id)
    return ok_response(None, message="知识文档已移入回收站")


@router.get("/backlinks/{entity_type}/{entity_id}")
def get_backlinks(
    entity_type: str, entity_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    items = _svc(request, db).get_backlinks(entity_type, entity_id)
    return ok_response({"items": items, "total": len(items)})


@router.post("/llm/assist")
def llm_assist(body: LLMAssistRequest, request: Request) -> dict[str, Any]:
    return ok_response(LLMService(request.app.state.settings).assist(body.action, body.content))


@router.post("/rag-ask")
def rag_ask(
    body: RagAskRequest, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response(RagService(db, request.app.state.settings).ask(body))
