"""Standard MCP (Model Context Protocol) JSON-RPC 2.0 HTTP gateway (/api/v1/mcp)."""

from __future__ import annotations

import json
from typing import Any, Callable

from fastapi import APIRouter, Body, Depends, Request

from app import __version__
from app.auth import require_scoped_auth
from app.config import Settings
from app.database import Database, get_db
from app.schemas.knowledge import KnowledgeCreate, RagAskRequest
from app.schemas.problem import ProblemCreate
from app.schemas.record import RecordCreate
from app.schemas.task import TaskCreate, TaskStatus
from app.services.knowledge_service import KnowledgeService
from app.services.problem_service import ProblemService
from app.services.project_service import ProjectService
from app.services.rag_service import RagService
from app.services.record_service import RecordService
from app.services.search_service import SearchService
from app.services.task_service import TaskService

router = APIRouter(
    prefix="/api/v1/mcp",
    tags=["MCP"],
)

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "search_vault",
        "description": "在索引中检索工作记录、任务、报告、问题与知识文章。",
        "scope": "read",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词"},
                "types": {"type": "string", "description": "可选实体过滤，逗号分隔：record,task,problem,knowledge,report"},
                "limit": {"type": "integer", "default": 10},
            },
            "required": ["query"],
        },
    },
    {
        "name": "ask_rag",
        "description": "基于个人本地工作库 Markdown 内容执行 RAG 检索问答并返回引用出处。",
        "scope": "read",
        "inputSchema": {
            "type": "object",
            "properties": {"question": {"type": "string", "description": "自然语言问题"}},
            "required": ["question"],
        },
    },
    {
        "name": "list_records",
        "description": "按页查看近期工作记录列表。",
        "scope": "read",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string"},
                "q": {"type": "string"},
                "limit": {"type": "integer", "default": 15},
            },
        },
    },
    {
        "name": "list_tasks",
        "description": "查看待办任务看板列表。",
        "scope": "read",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string"},
                "priority": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "list_projects",
        "description": "查看所有活跃项目列表。",
        "scope": "read",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_entity",
        "description": "按实体类型和 ID 读取完整工作记录、知识文章或任务正文。",
        "scope": "read",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entity_type": {"type": "string", "enum": ["record", "knowledge", "task", "problem"]},
                "entity_id": {"type": "string"},
            },
            "required": ["entity_type", "entity_id"],
        },
    },
    {
        "name": "create_record",
        "description": "新建一条工作记录（note/log/meeting/snippet/idea/inbox）。",
        "scope": "write",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "content": {"type": "string"},
                "type": {"type": "string", "default": "note"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "project_id": {"type": "string"},
            },
            "required": ["content"],
        },
    },
    {
        "name": "create_task",
        "description": "创建一条待办任务（支持优先级与截止日期）。",
        "scope": "write",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "description": {"type": "string"},
                "priority": {"type": "string", "enum": ["P0", "P1", "P2", "P3"], "default": "P2"},
                "due_date": {"type": "string"},
                "project_id": {"type": "string"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "update_task_status",
        "description": "更新指定任务状态（todo/doing/done/cancelled）。",
        "scope": "write",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "status": {"type": "string", "enum": ["todo", "doing", "done", "cancelled"]},
            },
            "required": ["task_id", "status"],
        },
    },
    {
        "name": "create_problem",
        "description": "登记一条问题排查单。",
        "scope": "write",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "phenomenon": {"type": "string"},
                "severity": {"type": "string", "enum": ["low", "medium", "high", "critical"], "default": "medium"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "create_knowledge",
        "description": "沉淀一条知识文章或长期记忆到知识库。",
        "scope": "write",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "content": {"type": "string"},
                "type": {"type": "string", "enum": ["article", "memory"], "default": "article"},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["title", "content"],
        },
    },
]

_WRITE_TOOL_NAMES = {t["name"] for t in MCP_TOOLS if t["scope"] == "write"}


def execute_mcp_tool(
    name: str,
    args: dict[str, Any],
    *,
    db: Database,
    settings: Settings,
    auth_scopes: set[str],
    is_admin: bool,
) -> dict[str, Any]:
    """Execute one MCP tool safely with read/write scope check."""
    if name in _WRITE_TOOL_NAMES and not (is_admin or "*" in auth_scopes or "mcp:write" in auth_scopes):
        raise PermissionError("Token 缺少 mcp:write 写入权限")

    if name == "search_vault":
        items, total = SearchService(db).search(
            q=str(args.get("query") or ""),
            types=args.get("types"),
            page=1,
            page_size=max(1, min(50, int(args.get("limit") or 10))),
        )
        return {"total": total, "items": items}

    if name == "ask_rag":
        return RagService(db, settings).ask(RagAskRequest(question=str(args.get("question") or "")))

    providers = {
        "records": RecordService, "tasks": TaskService, "knowledge": KnowledgeService,
        "projects": ProjectService, "problems": ProblemService,
    }
    return execute_entity_tool(name, args, lambda domain: providers[domain](db, settings))


def execute_entity_tool(name: str, args: dict[str, Any], service_for: Callable[[str], Any]) -> dict[str, Any]:
    """Share entity argument mapping. Callers supply their own authorized service boundary."""
    if name == "list_records":
        items, total = service_for("records").list_records(
            status=args.get("status"),
            q=args.get("q"),
            page=1,
            page_size=max(1, min(50, int(args.get("limit") or 15))),
        )
        return {"total": total, "items": items}

    if name == "list_tasks":
        items, total = service_for("tasks").list_tasks(
            status=args.get("status"),
            priority=args.get("priority"),
            page=1,
            page_size=max(1, min(50, int(args.get("limit") or 20))),
        )
        return {"total": total, "items": items}

    if name == "list_projects":
        items = service_for("projects").list_projects()
        return {"total": len(items), "items": items}

    if name == "get_entity":
        etype = str(args.get("entity_type") or "")
        eid = str(args.get("entity_id") or "")
        if etype == "record":
            return service_for("records").get_record(eid)
        if etype == "knowledge":
            return service_for("knowledge").get_article(eid)
        if etype == "task":
            return service_for("tasks").get_task(eid)
        if etype == "problem":
            return service_for("problems").get_problem(eid)
        raise ValueError(f"Unsupported entity_type: {etype}")

    if name == "create_record":
        return service_for("records").create_record(
            RecordCreate(
                title=str(args.get("title") or "").strip(),
                content=str(args.get("content") or ""),
                type=str(args.get("type") or "note"),  # type: ignore[arg-type]
                tags=list(args.get("tags") or []),
                project_id=args.get("project_id") or None,
                status="active",
                source="inbox",
            )
        )

    if name == "create_task":
        return service_for("tasks").create_task(
            TaskCreate(
                title=str(args.get("title") or "").strip(),
                description=str(args.get("description") or ""),
                priority=str(args.get("priority") or "P2"),  # type: ignore[arg-type]
                due_date=args.get("due_date") or None,
                project_id=args.get("project_id") or None,
            )
        )

    if name == "update_task_status":
        status_val: TaskStatus = str(args.get("status") or "done")  # type: ignore[assignment]
        return service_for("tasks").change_status(str(args.get("task_id") or ""), status_val)

    if name == "create_problem":
        return service_for("problems").create_problem(
            ProblemCreate(
                title=str(args.get("title") or "").strip(),
                phenomenon=str(args.get("phenomenon") or ""),
                severity=str(args.get("severity") or "medium"),  # type: ignore[arg-type]
            )
        )

    if name == "create_knowledge":
        return service_for("knowledge").create_article(
            KnowledgeCreate(
                title=str(args.get("title") or "").strip(),
                content=str(args.get("content") or ""),
                type=str(args.get("type") or "article"),  # type: ignore[arg-type]
                tags=list(args.get("tags") or []),
            )
        )

    raise KeyError(f"Unknown MCP tool: {name}")


def _rpc_ok(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_err(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


@router.post("")
def mcp_jsonrpc_endpoint(
    request: Request,
    payload: dict[str, Any] = Body(...),
    auth: dict[str, Any] = Depends(require_scoped_auth("mcp:read", "mcp:write")),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Handle standard MCP JSON-RPC 2.0 requests."""
    req_id = payload.get("id")
    method = str(payload.get("method") or "")
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    settings: Settings = request.app.state.settings
    auth_scopes = set(auth.get("scopes") or [])
    is_admin = bool(auth.get("is_admin"))

    if method == "initialize":
        return _rpc_ok(
            req_id,
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": "dailyworkrecords-mcp", "version": __version__},
            },
        )
    if method == "notifications/initialized":
        return _rpc_ok(req_id, {"acknowledged": True})
    if method == "ping":
        return _rpc_ok(req_id, {})

    if method == "tools/list":
        tools_pub = [
            {"name": t["name"], "description": t["description"], "inputSchema": t["inputSchema"]}
            for t in MCP_TOOLS
        ]
        return _rpc_ok(req_id, {"tools": tools_pub})

    if method == "tools/call":
        tname = str(params.get("name") or "")
        targs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            res = execute_mcp_tool(
                tname,
                targs,
                db=db,
                settings=settings,
                auth_scopes=auth_scopes,
                is_admin=is_admin,
            )
            return _rpc_ok(
                req_id,
                {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}], "isError": False},
            )
        except PermissionError as exc:
            return _rpc_err(req_id, -32003, str(exc))
        except KeyError as exc:
            return _rpc_err(req_id, -32601, str(exc))
        except Exception as exc:
            return _rpc_ok(
                req_id,
                {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True},
            )

    if method == "resources/list":
        recs, _ = RecordService(db, settings).list_records(page=1, page_size=15)
        kbs, _ = KnowledgeService(db, settings).list_articles(page=1, page_size=15)
        resources = [
            {
                "uri": f"worklog://record/{r['id']}",
                "name": r.get("title") or f"记录 {r['id'][:8]}",
                "mimeType": "text/markdown",
            }
            for r in recs
        ] + [
            {
                "uri": f"worklog://knowledge/{k['id']}",
                "name": k.get("title") or f"知识 {k['id'][:8]}",
                "mimeType": "text/markdown",
            }
            for k in kbs
        ]
        return _rpc_ok(req_id, {"resources": resources})

    if method == "resources/read":
        uri = str(params.get("uri") or "")
        if uri.startswith("worklog://record/"):
            rid = uri[len("worklog://record/") :]
            doc = RecordService(db, settings).get_record(rid)
            return _rpc_ok(
                req_id,
                {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": doc.get("content") or ""}]},
            )
        if uri.startswith("worklog://knowledge/"):
            kid = uri[len("worklog://knowledge/") :]
            doc = KnowledgeService(db, settings).get_article(kid)
            return _rpc_ok(
                req_id,
                {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": doc.get("content") or ""}]},
            )
        return _rpc_err(req_id, -32602, f"Unsupported resource URI: {uri}")

    return _rpc_err(req_id, -32601, f"Method not found: {method}")
