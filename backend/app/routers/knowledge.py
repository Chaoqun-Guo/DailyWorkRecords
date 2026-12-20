"""Knowledge base, tags, backlinks, and optional LLM routes (A-110 ~ A-120)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from app.auth import require_auth
from app.database import Database, get_db
from app.plugins.sdk import emit_app_event
from app.repositories.tag_repo import TagRepo
from app.schemas.common import ok_response, paginated_data
from app.schemas.knowledge import (
    EntityNodeType,
    KnowledgeCreate,
    KnowledgeUpdate,
    LLMAssistRequest,
    ManualLinkCreate,
    RagAskRequest,
    TagCreate,
    TagUpdate,
)
from app.services.knowledge_service import KnowledgeService
from app.services.llm_service import LLMService
from app.services.rag_service import RagService
from app.utils.time_utils import now_iso
from app.services.tag_service import TagService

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
    tag_id: int, body: TagUpdate, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    tag = TagService(db, request.app.state.settings).change(tag_id, name=body.name, color=body.color)
    return ok_response(tag)


@router.delete("/tags/{tag_id}")
def delete_tag(
    tag_id: int, request: Request, merge_into_id: int | None = None, db: Database = Depends(get_db)
) -> dict[str, Any]:
    TagService(db, request.app.state.settings).change(tag_id, delete=True, merge_into=merge_into_id)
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
    entity_type: EntityNodeType | None = None,
    limit: int = Query(default=20, ge=1, le=50),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items = _svc(request, db).suggest_links(q=q, limit=limit, entity_type=entity_type)
    return ok_response({"items": items, "total": len(items)})


@router.post("/articles/{article_id}/links")
def add_article_manual_link(
    article_id: str,
    body: ManualLinkCreate,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    res = _svc(request, db).add_manual_link(
        article_id,
        target_type=body.target_type,
        target_id=body.target_id,
        target_title=body.target_title,
    )
    msg = "该文档已存在此关联" if res["already_linked"] else f"已手动关联「{res['target_title']}」"
    return ok_response(res, message=msg)


@router.delete("/articles/{article_id}/links")
def remove_article_manual_link(
    article_id: str,
    request: Request,
    target_title: str = Query(default=""),
    target_id: str | None = Query(default=None),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    res = _svc(request, db).remove_manual_link(
        article_id, target_title=target_title, target_id=target_id
    )
    return ok_response(res, message="已移除手动关联")


@router.get("/articles")
def list_articles(
    request: Request,
    type: str | None = None,
    reading_status: str | None = None,
    project_id: str | None = None,
    tag: str | None = None,
    q: str | None = None,
    start_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    has_source: bool | None = None,
    sort: str = Query(default="-updated_at"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items, total = _svc(request, db).list_articles(
        type,
        reading_status,
        project_id,
        tag,
        page,
        page_size,
        q=q,
        start_date=start_date,
        end_date=end_date,
        has_source=has_source,
        sort=sort,
    )
    return ok_response(paginated_data(items, total, page, page_size))


@router.post("/articles", status_code=201)
def create_article(
    body: KnowledgeCreate, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    created = _svc(request, db).create_article(body)
    emit_app_event(request, "knowledge.created", {
        "id": created["id"],
        "type": created.get("type"),
        "title": created.get("title") or "",
        "content": created.get("content") or "",
        "tags": created.get("tags") or [],
        "project_id": created.get("project_id"),
    })
    return ok_response(created)


@router.get("/articles/{article_id}")
def get_article(
    article_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response(_svc(request, db).get_article(article_id))


@router.get("/articles/{article_id}/versions")
def article_versions(
    article_id: str, request: Request, number: int | None = Query(default=None, ge=1),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).article_versions(article_id, number))


@router.put("/articles/{article_id}")
def update_article(
    article_id: str,
    body: KnowledgeUpdate,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    updated = _svc(request, db).update_article(article_id, body)
    emit_app_event(request, "knowledge.updated", {
        "id": updated["id"],
        "type": updated.get("type"),
        "title": updated.get("title") or "",
        "content": updated.get("content") or "",
        "tags": updated.get("tags") or [],
        "project_id": updated.get("project_id"),
    })
    return ok_response(updated)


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
