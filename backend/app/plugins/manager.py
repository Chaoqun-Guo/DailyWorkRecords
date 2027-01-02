"""Plugin microkernel: manifest discovery, lifecycle, permissions, encrypted settings, and SDK."""

from __future__ import annotations

from copy import deepcopy
import importlib.util
import inspect
import ipaddress
import json
import logging
import mimetypes
import re
import shutil
import socket
import sys
import time
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial, wraps
from pathlib import Path
from typing import Any, Callable, Iterator

import httpx
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import FileResponse

from app.auth import require_auth
from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.plugins import install_tx
from app.plugins.install_tx import PLUGIN_ID_RE
from app.repositories.markdown_repo import MarkdownRepo
from app.repositories.tag_repo import TagRepo
from app.services.attachment_service import AttachmentService
from app.services.knowledge_service import KnowledgeService
from app.services.llm_service import LLMService, parse_json_object
from app.services.notification_service import NotificationService
from app.services.problem_service import ProblemService
from app.services.project_service import ProjectService
from app.services.rag_service import RagService
from app.services.record_service import RecordService
from app.services.report_service import ReportService
from app.services.search_service import SearchService
from app.services.task_service import TaskService
from app.utils.file_utils import safe_join
from app.utils.security_utils import decrypt_secret, encrypt_secret, mask_secret
from app.utils.time_utils import now_iso

logger = logging.getLogger("worklog.plugins")



_READ_ONLY_ALLOWED_METHODS: dict[str, frozenset[str]] = {
    "records": frozenset({"get_record", "get_versions", "list_records", "list_trash"}),
    "knowledge": frozenset({"get_article", "get_backlinks", "get_graph", "get_index", "list_articles", "suggest_links"}),
    "tasks": frozenset({"get_task", "list_history", "list_overdue", "list_tasks", "list_today"}),
    "projects": frozenset({"get_project", "get_timeline", "list_projects"}),
    "problems": frozenset({"get_problem", "get_related_records", "list_problems"}),
    "reports": frozenset({"export_markdown", "get_daily", "get_report", "get_versions", "list_reports"}),
    "attachments": frozenset({"get_download_info"}),
}


class _PublishingService:
    """Forward SDK writes, then publish just the committed entity fields."""
    def __init__(self, service, ctx, kind):
        self.service, self.ctx, self.kind = service, ctx, kind

    def __getattr__(self, name):
        fn = getattr(self.service, name)
        entity = "article" if self.kind == "knowledge" else self.kind
        if name not in ("create_" + entity, "update_" + entity, "change_status"):
            return fn

        @wraps(fn)
        def commit(*args, **kwargs):
            previous = None
            action = "created" if name.startswith("create_") else "updated"
            if name == "change_status" and self.kind in ("task", "problem"):
                from inspect import signature
                from app.schemas.problem import ProblemUpdate
                from app.schemas.task import TaskUpdate
                bound = signature(fn).bind(*args, **kwargs).arguments
                schema = TaskUpdate if self.kind == "task" else ProblemUpdate
                update = getattr(self.service, "update_" + entity + "_with_previous")
                result, previous = update(bound[entity + "_id"], schema(status=bound["status"]))
            elif action == "updated" and self.kind in ("task", "problem"):
                result, previous = getattr(self.service, name + "_with_previous")(*args, **kwargs)
            else:
                result = fn(*args, **kwargs)
            if previous and previous != result.get("status"):
                action = {"done": "completed", "resolved": "resolved"}.get(result["status"], action)
            # A subscriber's own writes must not feed back into the broadcast.
            if not self.ctx._manager._event_depth.get():
                fields = ("id", "title", "type", "project_id", "priority", "severity", "status", "tags")
                payload = {k: result[k] for k in fields if k in result}
                payload["content"] = result.get("content") or result.get("description") or result.get("phenomenon") or ""
                try:
                    self.ctx.emit_event(self.kind + "." + action, payload)
                except Exception:
                    self.ctx.logger.warning("Committed plugin write, event dispatch unavailable")
            return result
        return commit


class _ReadOnlyServiceProxy:
    """Enforces `<domain>:read` boundary by permitting only allowlisted read methods."""

    def __init__(self, target: Any, domain: str, plugin_id: str) -> None:
        self._target = target
        self._domain = domain
        self._plugin_id = plugin_id
        self._allowed = _READ_ONLY_ALLOWED_METHODS.get(domain, frozenset())

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_") or name not in self._allowed:
            def _deny(*_args: Any, **_kwargs: Any) -> Any:
                raise AppError(
                    "E-1003",
                    f"插件 {self._plugin_id} 仅拥有 {self._domain}:read 只读权限，缺少 {self._domain}:write 权限以调用 {name}",
                    status_code=403,
                )

            return _deny
        return getattr(self._target, name)


class _PluginSearchSDK:
    """Read-only search SDK wrapper (FTS5 + Semantic + Hybrid)."""

    def __init__(self, db: Database, allowed: set[str]) -> None:
        self._allowed = allowed
        self._svc = SearchService(db)

    def search(
        self,
        q: str,
        *,
        types: str | list[str] | None = None,
        project_id: str | None = None,
        tags: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        mode: str = "hybrid",
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        norm_types = ",".join(str(t).strip() for t in types if str(t).strip()) if isinstance(types, list) else types
        requested = {t.strip() for t in (norm_types or "").split(",") if t.strip()} or self._allowed
        if not requested or not requested <= self._allowed:
            raise AppError("E-1003", "插件缺少所选检索域的权限", status_code=403)
        items, total = self._svc.search(
            q=q,
            types=",".join(sorted(requested)),
            project_id=project_id,
            tags=tags,
            start_date=start_date,
            end_date=end_date,
            mode=mode,  # type: ignore[arg-type]
            page=page,
            page_size=page_size,
        )
        return {"items": items, "total": total, "page": page, "page_size": page_size, "mode": mode}


class _PluginRagSDK:
    """Read-only Knowledge Base RAG SDK wrapper."""

    def __init__(self, db: Database, settings: Settings, allowed: set[str]) -> None:
        self._types = ",".join(sorted(allowed))
        self._svc = RagService(db, settings)

    def ask(self, question: str, *, top_k: int = 6) -> dict[str, Any]:
        from app.schemas.knowledge import RagAskRequest

        return self._svc.ask(RagAskRequest(question=question, top_k=top_k, types=self._types))


class _PluginNotifySDK:
    """Notification channel dispatch SDK wrapper."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self._svc = NotificationService(db, settings)

    def list_channels(self) -> list[dict[str, Any]]:
        return self._svc.list_channels()

    def send(self, title: str, content: str, *, event_type: str = "plugin_event") -> dict[str, Any]:
        return self._svc.send_custom(title=title, markdown_text=content, event_type=event_type)


_SQL_COMMENT_RE = re.compile(r"(^\s*(?:--[^\n]*\n|/\*[\s\S]*?\*/|\s)+)", re.MULTILINE)
_READ_ONLY_SQL_HEADS = frozenset({"SELECT", "WITH", "EXPLAIN"})
_FORBIDDEN_DDL_RE = re.compile(r"\b(?:DROP|ALTER|ATTACH|DETACH|VACUUM|PRAGMA)\b", re.IGNORECASE)


def _leading_sql_verb(sql: str) -> str:
    cleaned = str(sql or "").strip()
    while True:
        nxt = _SQL_COMMENT_RE.sub("", cleaned, count=1).strip()
        if nxt == cleaned:
            break
        cleaned = nxt
    first = re.match(r"^([A-Za-z_]+)", cleaned)
    return first.group(1).upper() if first else ""


import weakref as _weakref

_PLUGIN_PROXY_CONNS: _weakref.WeakKeyDictionary[Any, Any] = _weakref.WeakKeyDictionary()


class _ReadOnlyCursorProxy:
    """SQLite cursor wrapper blocking writes while preserving managed cursor barrier checks."""

    def __init__(self, parent_conn: _ReadOnlyConnectionProxy, raw_cur: Any) -> None:
        _PLUGIN_PROXY_CONNS[self] = raw_cur
        object.__setattr__(self, "_parent_conn", parent_conn)

    @property
    def connection(self) -> _ReadOnlyConnectionProxy:
        return self._parent_conn

    @property
    def description(self) -> Any:
        return _PLUGIN_PROXY_CONNS[self].description

    @property
    def rowcount(self) -> int:
        return _PLUGIN_PROXY_CONNS[self].rowcount

    @property
    def lastrowid(self) -> int | None:
        return _PLUGIN_PROXY_CONNS[self].lastrowid

    def execute(self, sql: str, parameters: Any = ()) -> _ReadOnlyCursorProxy:
        self._parent_conn._assert_read_only(sql)
        _PLUGIN_PROXY_CONNS[self].execute(sql, parameters)
        return self

    def executemany(self, sql: str, seq_of_parameters: Any) -> _ReadOnlyCursorProxy:
        self._parent_conn._assert_read_only(sql)
        _PLUGIN_PROXY_CONNS[self].executemany(sql, seq_of_parameters)
        return self

    def executescript(self, _sql_script: str) -> Any:
        raise AppError("E-1003", f"插件 {self._parent_conn._plugin_id} 禁止调用 executescript", status_code=403)

    def fetchone(self) -> Any:
        return _PLUGIN_PROXY_CONNS[self].fetchone()

    def fetchmany(self, size: int | None = None) -> list[Any]:
        cur = _PLUGIN_PROXY_CONNS[self]
        return cur.fetchmany() if size is None else cur.fetchmany(size)

    def fetchall(self) -> list[Any]:
        return _PLUGIN_PROXY_CONNS[self].fetchall()

    def close(self) -> None:
        _PLUGIN_PROXY_CONNS[self].close()

    def __iter__(self) -> Iterator[Any]:
        iter(_PLUGIN_PROXY_CONNS[self])  # enforce the underlying barrier
        return self

    def __next__(self) -> Any:
        return next(_PLUGIN_PROXY_CONNS[self])

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(f"_ReadOnlyCursorProxy 禁止访问未授权属性: {name}")


class _ReadOnlyConnectionProxy:
    """SQLite connection wrapper permitting only read-only queries without raw escapes."""

    def __init__(self, conn: Any, plugin_id: str) -> None:
        _PLUGIN_PROXY_CONNS[self] = conn
        self._plugin_id = plugin_id

    def _assert_read_only(self, sql: str) -> None:
        verb = _leading_sql_verb(sql)
        if verb not in _READ_ONLY_SQL_HEADS:
            raise AppError(
                "E-1003",
                f"插件 {self._plugin_id} 在 read_conn 中禁止执行非只读 SQL 语句 ({verb or 'UNKNOWN'})",
                status_code=403,
            )
        # Disallow multi-statement injection like `SELECT 1; DELETE FROM ...`
        parts = [p.strip() for p in str(sql).split(";") if p.strip()]
        if len(parts) > 1:
            for part in parts[1:]:
                if _leading_sql_verb(part) not in _READ_ONLY_SQL_HEADS:
                    raise AppError(
                        "E-1003",
                        f"插件 {self._plugin_id} 在 read_conn 中禁止多语句写操作",
                        status_code=403,
                    )

    @property
    def row_factory(self) -> Any:
        return _PLUGIN_PROXY_CONNS[self].row_factory

    @property
    def in_transaction(self) -> bool:
        return bool(_PLUGIN_PROXY_CONNS[self].in_transaction)

    def cursor(self) -> _ReadOnlyCursorProxy:
        return _ReadOnlyCursorProxy(self, _PLUGIN_PROXY_CONNS[self].cursor())

    def execute(self, sql: str, parameters: Any = ()) -> Any:
        self._assert_read_only(sql)
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql: str, seq_of_parameters: Any) -> Any:
        self._assert_read_only(sql)
        return self.cursor().executemany(sql, seq_of_parameters)

    def executescript(self, _sql_script: str) -> Any:
        raise AppError("E-1003", f"插件 {self._plugin_id} 禁止调用 executescript", status_code=403)

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(f"_ReadOnlyConnectionProxy 禁止访问未授权属性: {name}")


class _SafeWriteCursorProxy:
    """SQLite write cursor wrapper enforcing safe DML/DDL and barrier checks."""

    def __init__(self, parent_conn: _SafeWriteConnectionProxy, raw_cur: Any) -> None:
        _PLUGIN_PROXY_CONNS[self] = raw_cur
        object.__setattr__(self, "_parent_conn", parent_conn)

    @property
    def connection(self) -> _SafeWriteConnectionProxy:
        return self._parent_conn

    @property
    def description(self) -> Any:
        return _PLUGIN_PROXY_CONNS[self].description

    @property
    def rowcount(self) -> int:
        return _PLUGIN_PROXY_CONNS[self].rowcount

    @property
    def lastrowid(self) -> int | None:
        return _PLUGIN_PROXY_CONNS[self].lastrowid

    def execute(self, sql: str, parameters: Any = ()) -> _SafeWriteCursorProxy:
        self._parent_conn._assert_safe_dml(sql)
        _PLUGIN_PROXY_CONNS[self].execute(sql, parameters)
        return self

    def executemany(self, sql: str, seq_of_parameters: Any) -> _SafeWriteCursorProxy:
        self._parent_conn._assert_safe_dml(sql)
        _PLUGIN_PROXY_CONNS[self].executemany(sql, seq_of_parameters)
        return self

    def executescript(self, _sql_script: str) -> Any:
        raise AppError("E-1003", f"插件 {self._parent_conn._plugin_id} 禁止调用 executescript", status_code=403)

    def fetchone(self) -> Any:
        return _PLUGIN_PROXY_CONNS[self].fetchone()

    def fetchmany(self, size: int | None = None) -> list[Any]:
        cur = _PLUGIN_PROXY_CONNS[self]
        return cur.fetchmany() if size is None else cur.fetchmany(size)

    def fetchall(self) -> list[Any]:
        return _PLUGIN_PROXY_CONNS[self].fetchall()

    def close(self) -> None:
        _PLUGIN_PROXY_CONNS[self].close()

    def __iter__(self) -> Iterator[Any]:
        iter(_PLUGIN_PROXY_CONNS[self])  # enforce the underlying barrier
        return self

    def __next__(self) -> Any:
        return next(_PLUGIN_PROXY_CONNS[self])

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(f"_SafeWriteCursorProxy 禁止访问未授权属性: {name}")


class _SafeWriteConnectionProxy:
    """SQLite write connection wrapper still blocking destructive DDL/PRAGMA escapes."""

    def __init__(self, conn: Any, plugin_id: str) -> None:
        _PLUGIN_PROXY_CONNS[self] = conn
        self._plugin_id = plugin_id

    def _assert_safe_dml(self, sql: str) -> None:
        if _FORBIDDEN_DDL_RE.search(str(sql or "")):
            raise AppError(
                "E-1003",
                f"插件 {self._plugin_id} 禁止执行高危 DDL/PRAGMA 语句",
                status_code=403,
            )

    @property
    def row_factory(self) -> Any:
        return _PLUGIN_PROXY_CONNS[self].row_factory

    @property
    def in_transaction(self) -> bool:
        return bool(_PLUGIN_PROXY_CONNS[self].in_transaction)

    def cursor(self) -> _SafeWriteCursorProxy:
        return _SafeWriteCursorProxy(self, _PLUGIN_PROXY_CONNS[self].cursor())

    def execute(self, sql: str, parameters: Any = ()) -> Any:
        self._assert_safe_dml(sql)
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql: str, seq_of_parameters: Any) -> Any:
        self._assert_safe_dml(sql)
        return self.cursor().executemany(sql, seq_of_parameters)

    def executescript(self, _sql_script: str) -> Any:
        raise AppError("E-1003", f"插件 {self._plugin_id} 禁止调用 executescript", status_code=403)

    def commit(self) -> None:
        _PLUGIN_PROXY_CONNS[self].commit()

    def rollback(self) -> None:
        _PLUGIN_PROXY_CONNS[self].rollback()

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(f"_SafeWriteConnectionProxy 禁止访问未授权属性: {name}")


_PLUGIN_TABLES = {
    "records": {"records", "record_tags", "tags"},
    "tasks": {"tasks"}, "problems": {"problems"}, "projects": {"projects", "milestones"},
    "reports": {"report_metadata"}, "attachments": {"attachments"},
    "knowledge": {"knowledge_articles", "knowledge_tags", "tags"},
    "tags": {"tags"}, "wikilinks": {"wikilinks"},
}
_SEARCH_DOMAINS = {"records": "record", "tasks": "task", "knowledge": "knowledge",
                   "problems": "problem", "reports": "report"}


def _readable(permissions: frozenset[str], domain: str) -> bool:
    return bool(permissions & {domain + ":read", domain + ":write"})


class _PluginDatabaseProxy:
    """Permission-scoped database proxy preventing unprivileged raw writes."""

    def __init__(self, db: Database, plugin_id: str, permissions: set[str] | frozenset[str]) -> None:
        self._db = db
        self._plugin_id = plugin_id
        self._permissions = frozenset(permissions)
        self._tables = frozenset(table for domain, tables in _PLUGIN_TABLES.items()
                                 if _readable(self._permissions, domain) or _readable(self._permissions, "db")
                                 for table in tables)

    @property
    def maintenance_gate(self) -> Any:
        """Expose write-entry guard without letting plugins enter maintenance mode."""
        gate = getattr(self._db, "maintenance_gate", None)
        if gate is None:
            return None

        class _WriterGateProxy:
            def writer_guard(self, operation: str = "plugin.write") -> Any:
                return gate.writer_guard(operation)

            def is_recovery_locked(self) -> bool:
                return gate.is_recovery_locked()

        return _WriterGateProxy()

    @contextmanager
    def read_conn(self) -> Iterator[_ReadOnlyConnectionProxy]:
        has_read = "db:read" in self._permissions or "db:write" in self._permissions or any(
            p.endswith((":read", ":write")) for p in self._permissions
        )
        if not has_read:
            raise AppError("E-1003", f"插件 {self._plugin_id} 未声明数据库读取权限", status_code=403)
        with self._db.read_conn(plugin_tables=self._tables) as conn:
            yield _ReadOnlyConnectionProxy(conn, self._plugin_id)

    @contextmanager
    def transaction(self) -> Iterator[_SafeWriteConnectionProxy]:
        if "db:write" not in self._permissions:
            raise AppError(
                "E-1003",
                f"插件 {self._plugin_id} 缺少 db:write 权限，禁止直接开启数据库写事务",
                status_code=403,
            )
        with self._db.transaction(plugin_tables=self._tables) as conn:
            yield _SafeWriteConnectionProxy(conn, self._plugin_id)


class _PluginTagSDK:
    """Safe tag listing and merging SDK wrapper."""

    def __init__(self, db: Database, settings: Settings, writable: bool) -> None:
        self._db = db
        self._settings = settings
        self._writable = writable

    def list_tags(self) -> list[dict[str, Any]]:
        with self._db.read_conn() as conn:
            return TagRepo.list_tags(conn)

    def merge_tags(self, source_tag_id: int, target_tag_id: int) -> dict[str, Any]:
        if not self._writable:
            raise AppError("E-1003", "合并标签需要 tags:write 或 knowledge:write", status_code=403)
        from app.services.tag_service import TagService
        return TagService(self._db, self._settings).change(
            int(source_tag_id), delete=True, merge_into=int(target_tag_id))


class _PublicTransport(httpx.HTTPTransport):
    """Check the final URL on each hop. Never resolve a checked name again."""

    def __init__(self) -> None:
        # An IP can serve multiple TLS origins. Do not pool across host names.
        super().__init__(trust_env=False, limits=httpx.Limits(max_keepalive_connections=0))

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        _PluginHttpSDK.check_origin(url)
        try:
            addresses = [info[4][0] for info in socket.getaddrinfo(
                url.host, url.port or (443 if url.scheme == "https" else 80), type=socket.SOCK_STREAM
            )]
        except OSError as exc:
            raise AppError("E-5002", "插件请求无法解析主机", status_code=502) from exc
        if not addresses or any(_PluginHttpSDK._is_forbidden_ip(ip) for ip in addresses):
            raise AppError("E-4003", "插件请求需要可验证的公网地址", status_code=403)
        headers = request.headers.copy()
        headers["Host"] = url.netloc.decode("ascii")
        pinned = httpx.Request(
            request.method, url.copy_with(host=addresses[0]), headers=headers, stream=request.stream,
            extensions={**request.extensions, "sni_hostname": url.raw_host.decode("ascii")},
        )
        return super().handle_request(pinned)


class _PluginHttpSDK:
    """SSRF-guarded outbound HTTP client requiring `network:outbound` permission."""

    _BLOCKED_HOSTS = frozenset({"localhost", "localhost.localdomain", "metadata.google.internal"})

    def __init__(self, plugin_id: str) -> None:
        self._plugin_id = plugin_id

    @classmethod
    def _is_forbidden_ip(cls, raw_ip: str) -> bool:
        try:
            addr = ipaddress.ip_address(raw_ip.split("%")[0])
        except ValueError:
            return True
        return not addr.is_global or addr.is_multicast or addr.is_reserved or "%" in raw_ip

    @classmethod
    def check_origin(cls, url: httpx.URL) -> None:
        host = url.host.lower().rstrip(".")
        if url.scheme not in {"http", "https"} or not host or url.userinfo:
            raise AppError("E-3001", "仅支持无内嵌凭据的 HTTP(S) 地址", status_code=400)
        if host in cls._BLOCKED_HOSTS or host.endswith((".local", ".internal", ".localhost")):
            raise AppError("E-4003", "出网安全策略禁止访问受限主机", status_code=403)
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return
        if cls._is_forbidden_ip(host):
            raise AppError("E-4003", "出网安全策略禁止访问非公网地址", status_code=403)

    def validate_url(self, url: str) -> str:
        clean = str(url or "").strip()
        try:
            self.check_origin(httpx.URL(clean))
        except httpx.InvalidURL as exc:
            raise AppError("E-3001", "无效请求地址", status_code=400) from exc
        return clean

    def client(self, *, timeout: float = 15.0) -> httpx.Client:
        return httpx.Client(timeout=timeout, transport=_PublicTransport(), trust_env=False, follow_redirects=False)

    def request(self, method: str, url: str, *, timeout: float = 15.0, **kwargs: Any) -> httpx.Response:
        safe_url = self.validate_url(url)
        with self.client(timeout=timeout) as client:
            return client.request(method.upper(), safe_url, **kwargs)

    def get(self, url: str, *, timeout: float = 15.0, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, timeout=timeout, **kwargs)

    def post(self, url: str, *, timeout: float = 15.0, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, timeout=timeout, **kwargs)

PLUGIN_CATEGORIES: list[dict[str, str]] = [
    {"id": "capture", "label": "采集与同步", "icon": "📥"},
    {"id": "media", "label": "文档与多媒体", "icon": "🎨"},
    {"id": "knowledge", "label": "知识与 AI", "icon": "🧠"},
    {"id": "personal", "label": "个人与隐私", "icon": "👤"},
    {"id": "automation", "label": "自动化与工程", "icon": "⚙️"},
]
OTHER_PLUGIN_CATEGORY: dict[str, str] = {"id": "other", "label": "其他扩展", "icon": "🧩"}
_CATEGORY_META_MAP: dict[str, dict[str, str]] = {
    item["id"]: item for item in [*PLUGIN_CATEGORIES, OTHER_PLUGIN_CATEGORY]
}

BUILTIN_PLUGIN_CATEGORIES: dict[str, str] = {
    # capture
    "web-clipper": "capture",
    "ocr-clipper": "capture",
    "doc-importer": "capture",
    "ical-agenda": "capture",
    "git-activity-sync": "capture",
    "rss-digest": "capture",
    "obsidian-notion-bridge": "capture",
    "im-bot-gateway": "capture",
    "issue-tracker-sync": "capture",
    # media
    "pdf-toolkit": "media",
    "image-studio": "media",
    "audio-transcriber": "media",
    "data-studio": "media",
    "diagram-studio": "media",
    "slide-brief-exporter": "media",
    # knowledge
    "daily-hotspots": "knowledge",
    "daily-context-aggregator": "knowledge",
    "meeting-action-extractor": "knowledge",
    "problem-pattern-miner": "knowledge",
    "project-retro-aggregator": "knowledge",
    "semantic-linker": "knowledge",
    "skill-radar-aggregator": "knowledge",
    "flashcard-review": "knowledge",
    "snippet-vault": "knowledge",
    "reading-tracker": "knowledge",
    "agent-companion": "knowledge",
    # personal
    "focus-timer": "personal",
    "job-tracker": "personal",
    "habit-okr": "personal",
    "people-crm": "personal",
    "expense-ledger": "personal",
    "private-vault": "personal",
    "note-history": "personal",
    # automation
    "automation-rules": "automation",
    "workflow-pipelines": "automation",
    "secret-redactor": "automation",
    "vault-janitor": "automation",
    "plugin-scaffold": "automation",
}

DEFAULT_PINNED_PLUGINS: list[str] = [
    "daily-hotspots",
    "web-clipper",
    "focus-timer",
    "pdf-toolkit",
    "image-studio",
    "habit-okr",
    "workflow-pipelines",
]


class PluginConfigStore:
    """Scoped configuration store for a single plugin backed by app_config."""

    def __init__(self, db: Database, settings: Settings, plugin_id: str, schema: list[dict[str, Any]]) -> None:
        self.db = db
        self.settings = settings
        self.plugin_id = plugin_id
        self.schema = schema
        self._schema_map = {item["key"]: item for item in schema if isinstance(item, dict) and item.get("key")}

    @property
    def _cfg_key(self) -> str:
        return f"plugin:{self.plugin_id}:config"

    def _load_raw(self) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            row = conn.execute("SELECT value FROM app_config WHERE key = ?", (self._cfg_key,)).fetchone()
        if not row or not row["value"]:
            return {}
        try:
            parsed = json.loads(row["value"])
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    def get_all(self, include_secrets: bool = False) -> dict[str, Any]:
        """Return merged plugin configuration with defaults applied."""
        raw = self._load_raw()
        out: dict[str, Any] = {}
        for key, item in self._schema_map.items():
            ftype = item.get("type", "string")
            if ftype == "secret":
                cipher = raw.get(key) or ""
                if include_secrets:
                    if isinstance(cipher, str) and cipher.startswith("enc_v1$"):
                        try:
                            out[key] = decrypt_secret(cipher, self.settings.worklog_secret_key)
                        except AppError:
                            out[key] = ""
                    else:
                        out[key] = str(cipher) if cipher else ""
                else:
                    has_val = bool(cipher)
                    out[f"{key}_configured"] = has_val
                    out[f"{key}_masked"] = mask_secret("x" if has_val else "")
                continue

            if key in raw:
                out[key] = raw[key]
            elif "default" in item:
                out[key] = item["default"]
            else:
                out[key] = False if ftype == "boolean" else ""
        return out

    def get(self, key: str, default: Any = None) -> Any:
        item = self._schema_map.get(key, {})
        include_secret = item.get("type") == "secret"
        vals = self.get_all(include_secrets=include_secret)
        return vals.get(key, default)

    def update(self, incoming: dict[str, Any]) -> dict[str, Any]:
        """Validate and persist updated plugin settings, encrypting secret fields."""
        current = self._load_raw()
        for key, item in self._schema_map.items():
            if key not in incoming:
                continue
            ftype = item.get("type", "string")
            val = incoming[key]
            if ftype == "secret":
                text_val = "" if val is None else str(val).strip()
                if text_val:
                    current[key] = encrypt_secret(text_val, self.settings.worklog_secret_key)
                elif val == "":
                    # Explicit empty string clears the stored secret; omitting key keeps existing.
                    current.pop(key, None)
            elif ftype == "boolean":
                current[key] = bool(val)
            elif ftype == "number":
                try:
                    num = int(val)
                except (TypeError, ValueError) as exc:
                    raise AppError("E-3001", f"配置项 {key} 需要整数值", status_code=400) from exc
                min_v = item.get("min")
                max_v = item.get("max")
                if min_v is not None and num < int(min_v):
                    raise AppError("E-3001", f"配置项 {key} 不能小于 {min_v}", status_code=400)
                if max_v is not None and num > int(max_v):
                    raise AppError("E-3001", f"配置项 {key} 不能大于 {max_v}", status_code=400)
                current[key] = num
            elif ftype == "select":
                opts = item.get("options") or []
                sval = str(val)
                if opts and sval not in opts:
                    raise AppError("E-3001", f"配置项 {key} 取值不合法", status_code=400)
                current[key] = sval
            else:
                current[key] = "" if val is None else str(val)

        ts = now_iso(self.settings.tz)
        serialized = json.dumps(current, ensure_ascii=False)
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
                (self._cfg_key, serialized, ts),
            )
        return self.get_all(include_secrets=False)


class PluginContext:
    """Controlled SDK object exposed to each backend plugin entrypoint."""

    def __init__(
        self,
        plugin_id: str,
        plugin_dir: Path,
        manifest: dict[str, Any],
        manager: "PluginManager",
    ) -> None:
        self.plugin_id = plugin_id
        self.plugin_dir = plugin_dir
        self.manifest = manifest
        self._manager = manager
        self._raw_db = manager.db
        self.settings = manager.settings
        self._permissions = frozenset(str(p) for p in manifest.get("permissions") or [])
        self.config = PluginConfigStore(
            manager.db,
            manager.settings,
            plugin_id,
            manifest.get("settings_schema") or [],
        )
        self.logger = logging.getLogger(f"worklog.plugin.{plugin_id}")

    @property
    def data_dir(self) -> Path:
        """Isolated private storage directory outside worklog/ so integrity checks stay clean."""
        target = self.settings.data_path / "plugins" / self.plugin_id
        target.mkdir(parents=True, exist_ok=True)
        return target

    @property
    def permissions(self) -> frozenset[str]:
        return self._permissions

    def _search_types(self) -> set[str]:
        return {kind for domain, kind in _SEARCH_DOMAINS.items()
                if "search:read" in self.permissions or _readable(self.permissions, domain)}

    def _require_any_perm(self, allowed: set[str], domain: str) -> None:
        if not (allowed & self.permissions):
            raise AppError("E-1003", f"插件 {self.plugin_id} 未声明 {domain} 权限", status_code=403)

    @property
    def db(self) -> _PluginDatabaseProxy:
        return _PluginDatabaseProxy(self._raw_db, self.plugin_id, self.permissions)

    def iter_markdown(self, domain: str, ids: list[str] | None = None) -> Iterator[dict[str, Any]]:
        """Stream active records/articles in a permitted domain. Never accept filesystem paths."""
        if domain not in ("records", "knowledge"):
            raise AppError("E-3001", "不支持的正文域", status_code=400)
        self._require_any_perm({f"{domain}:read", f"{domain}:write"}, domain)
        records = domain == "records"
        table = "records" if records else "knowledge_articles"
        fields = "id, title, type, updated_at, file_path" + (", record_date" if records else "")
        folders = {"records", "inbox"} if records else {"knowledge"}
        repo = MarkdownRepo(self.settings.root_path)
        selected = list(dict.fromkeys(ids)) if ids is not None else None
        with self.db.read_conn() as conn:
            for start in range(0, len(selected) if selected is not None else 1, 400):
                batch = selected[start:start + 400] if selected is not None else []
                where = " AND id IN (" + ",".join("?" for _ in batch) + ")" if batch else ""
                rows = conn.execute(
                    f"SELECT {fields} FROM {table} WHERE is_deleted=0{where} ORDER BY updated_at DESC, id",
                    tuple(batch),
                )
                for row in rows:
                    item = dict(row)
                    rel = item.pop("file_path")
                    try:
                        path = repo.resolve_rel(rel)
                        if (path.suffix.lower() != ".md" or path != self.settings.root_path / rel
                                or path.relative_to(self.settings.root_path).parts[0] not in folders):
                            raise AppError("E-4003", "正文路径与权限域不一致", status_code=403)
                        meta, body = repo.read_entity(rel)
                        if str(meta.get("id")) != item["id"]:
                            raise AppError("E-4003", "正文与实体标识不一致", status_code=403)
                        item["content"] = body
                    except (OSError, UnicodeError, AppError) as exc:
                        if isinstance(exc, AppError) and exc.status_code == 403:
                            raise
                        self.logger.warning("Markdown unavailable for plugin scan")
                        item["content"] = ""
                    yield item

    def _scoped_service(self, domain: str, service_cls: type[Any]) -> Any:
        read_perm = f"{domain}:read"
        write_perm = f"{domain}:write"
        self._require_any_perm({read_perm, write_perm}, domain)
        svc = service_cls(self._raw_db, self.settings)
        if write_perm in self.permissions:
            kind = {"records":"record", "knowledge":"knowledge", "tasks":"task", "problems":"problem"}.get(domain)
            if kind and self.plugin_id not in ("workflow-pipelines", "automation-rules"):
                return _PublishingService(svc, self, kind)
            return svc
        return _ReadOnlyServiceProxy(svc, domain, self.plugin_id)

    @property
    def knowledge(self) -> KnowledgeService:
        return self._scoped_service("knowledge", KnowledgeService)

    @property
    def records(self) -> RecordService:
        return self._scoped_service("records", RecordService)

    @property
    def attachments(self) -> AttachmentService:
        return self._scoped_service("attachments", AttachmentService)

    @property
    def tasks(self) -> TaskService:
        return self._scoped_service("tasks", TaskService)

    @property
    def projects(self) -> ProjectService:
        return self._scoped_service("projects", ProjectService)

    @property
    def problems(self) -> ProblemService:
        return self._scoped_service("problems", ProblemService)

    @property
    def reports(self) -> ReportService:
        return self._scoped_service("reports", ReportService)

    @property
    def llm(self) -> LLMService:
        self._require_any_perm({"llm:invoke"}, "llm:invoke")
        return LLMService(self.settings)

    @property
    def search(self) -> _PluginSearchSDK:
        self._require_any_perm(
            {"search:read", "records:read", "knowledge:read", "tasks:read", "problems:read", "reports:read"},
            "search/read",
        )
        return _PluginSearchSDK(self._raw_db, self._search_types())

    @property
    def rag(self) -> _PluginRagSDK:
        self._require_any_perm({"llm:invoke"}, "llm:invoke")
        self._require_any_perm({"knowledge:read", "records:read", "knowledge:write", "records:write"}, "knowledge/records:read")
        return _PluginRagSDK(self._raw_db, self.settings, self._search_types())

    @property
    def notify(self) -> _PluginNotifySDK:
        self._require_any_perm({"notifications:send"}, "notifications:send")
        return _PluginNotifySDK(self._raw_db, self.settings)

    @property
    def tags(self) -> _PluginTagSDK:
        self._require_any_perm(
            {"knowledge:read", "knowledge:write", "records:read", "records:write", "tags:read", "tags:write"},
            "tags",
        )
        return _PluginTagSDK(self._raw_db, self.settings, bool(self.permissions & {"tags:write", "knowledge:write"}))

    @property
    def http(self) -> _PluginHttpSDK:
        self._require_any_perm({"network:outbound"}, "network:outbound")
        return _PluginHttpSDK(self.plugin_id)

    @staticmethod
    def parse_json_object(text: str) -> dict[str, Any] | None:
        """Safely parse LLM JSON output through public SDK."""
        return parse_json_object(text)

    def is_enabled(self) -> bool:
        """Return whether this plugin is currently enabled."""
        return self._manager.is_enabled(self.plugin_id)

    def register_im_bot_handler(self, fn: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        """Register the active IM bot webhook dispatcher for this plugin."""
        self._manager.register_im_bot_handler(fn, self.plugin_id)

    def create_router(self) -> APIRouter:
        """Create an authenticated plugin router enforcing live enabled state."""
        mgr = self._manager
        pid = self.plugin_id

        def _ensure_enabled() -> None:
            if not mgr.is_enabled(pid):
                raise AppError("E-4004", f"插件 {pid} 当前已停用", status_code=403)

        return APIRouter(
            prefix=f"/api/v1/plugins/{pid}",
            tags=[f"Plugin:{pid}"],
            dependencies=[Depends(require_auth), Depends(_ensure_enabled)],
        )

    def include_router(self, router: APIRouter) -> None:
        self._manager.register_plugin_router(self.plugin_id, router)

    def register_scheduler(self, interval_seconds: int, fn: Callable[[], Any], name: str = "") -> None:
        self._require_any_perm({"scheduler:register"}, "scheduler:register")
        self._manager.register_scheduled_job(self.plugin_id, max(30, int(interval_seconds)), fn, name=name)

    def project_knowledge(self, project_id: str | None = None):
        """Active knowledge by ownership or explicit reference, without raw link access."""
        from app.repositories.knowledge_repo import project_scope

        self._require_any_perm({"projects:read", "projects:write"}, "projects")
        self._require_any_perm({"knowledge:read", "knowledge:write"}, "knowledge")
        with self._raw_db.read_conn() as conn:
            if project_id is not None:
                rows = conn.execute(
                    f"""SELECT id, type, title, reading_status, source_url, created_at, updated_at
                        FROM knowledge_articles k WHERE k.is_deleted=0 AND {project_scope("k")}
                        AND EXISTS (SELECT 1 FROM projects WHERE id=? AND is_deleted=0)
                        ORDER BY updated_at DESC, id""",
                    (project_id, project_id, project_id),
                )
                return [dict(row) for row in rows]
            rows = conn.execute("""
                WITH membership(pid, aid) AS (
                    SELECT project_id, id FROM knowledge_articles WHERE project_id IS NOT NULL
                    UNION
                    SELECT source_id, target_id FROM wikilinks
                    WHERE source_type='project' AND target_type='knowledge'
                )
                SELECT pid, COUNT(*) FROM membership
                JOIN projects p ON p.id=pid AND p.is_deleted=0
                JOIN knowledge_articles k ON k.id=aid AND k.is_deleted=0 GROUP BY pid
            """)
            return {row[0]: row[1] for row in rows}

    def commit_retrospective(self, request, entry):
        """Commit one scoped entity and its bounded, plugin-private receipt together."""
        from app.schemas.knowledge import KnowledgeCreate
        from app.schemas.record import RecordCreate
        from app.services.file_batch import mutation, read

        if self.plugin_id != "project-retro-aggregator" or type(request) not in (KnowledgeCreate, RecordCreate):
            raise AppError("E-1003", "不支持的复盘操作", status_code=403)
        article = isinstance(request, KnowledgeCreate)
        domain = "knowledge" if article else "records"
        self._require_any_perm({domain + ":write"}, domain)
        service = KnowledgeService if article else RecordService
        with mutation(service(self._raw_db, self.settings), "plugin.retro") as batch:
            key = ":retro-history:"
            try:
                blob = read(batch.target(key))
                history = json.loads(blob) if blob is not None else []
                if not isinstance(history, list) or any(not isinstance(h, dict) for h in history):
                    raise ValueError()
            except (ValueError, OSError) as exc:
                raise AppError("E-4007", "复盘历史异常，未保存，请核查", status_code=409) from exc
            for existing in history:
                if existing.get("retro_id") == entry["retro_id"]:
                    if existing.get("fingerprint") != entry["fingerprint"]:
                        raise AppError("E-4007", "重复请求内容不一致", status_code=409)
                    active, _ = self.filter_active_history([existing])
                    if not active:
                        raise AppError("E-4007", "复盘目标已失效，请先检查回收站", status_code=409)
                    return existing, False
            with batch.transaction() as conn:
                created = service(self._raw_db, self.settings).stage_create(batch, conn, request)
                dest = "knowledge" if article else "notes"
                entry = {**entry, "entity_id": created["id"], "href": f"#/{dest}/{created['id']}"}
                batch.put(key, json.dumps([entry, *history[:99]], ensure_ascii=False, indent=2).encode())
        return entry, True

    def subscribe_event(self, topic: str, fn: Callable[[str, dict[str, Any]], Any]) -> None:
        """Subscribe a plugin callback to an internal Event Bus topic."""
        self._manager.subscribe_event(self.plugin_id, topic, fn)

    def emit_event(self, topic: str, payload: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Emit an event onto the cross-plugin Event Bus."""
        return self._manager.emit_event(topic, payload or {}, source=self.plugin_id)

    def list_recent_events(self, limit: int = 40) -> list[dict[str, Any]]:
        """List recent cross-plugin Event Bus dispatch records."""
        return self._manager.list_recent_events(limit=limit)

    def filter_active_history(
        self,
        items: list[dict[str, Any]],
        *,
        id_key: str = "entity_id",
        target_key: str = "target",
        default_target: str = "",
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Filter plugin history items against active DB records/knowledge articles."""
        return filter_active_entity_entries(
            self._raw_db,
            items,
            id_key=id_key,
            target_key=target_key,
            default_target=default_target,
        )


def _pin_runtime(fn):
    @wraps(fn)
    def pinned(self, *args, **kwargs):
        with self.runtime_guard():
            return fn(self, *args, **kwargs)
    return pinned


class PluginManager:
    """Discovers, mounts, configures, orders, hot-installs, and schedules plugins."""

    MAX_PLUGIN_ZIP_BYTES = 5 * 1024 * 1024
    ORDER_CONFIG_KEY = "plugins:order"
    PREFS_CONFIG_KEY = "plugins:nav_prefs"
    UNINSTALLED_PLUGINS_KEY = "plugins:uninstalled"

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self._app: FastAPI | None = None
        self._discovered: dict[str, dict[str, Any]] = {}
        self._contexts: dict[str, PluginContext] = {}
        self._routers: dict[str, list[APIRouter]] = {}
        self._scheduled_jobs: list[dict[str, Any]] = []
        self._scheduler_logs: list[dict[str, Any]] = []
        self._job_lock = threading.Lock()
        self._running_jobs: set[str] = set()
        self._event_subscribers: dict[str, dict[str, Callable[[str, dict[str, Any]], Any]]] = {}
        self._event_logs: list[dict[str, Any]] = []
        self._event_depth = ContextVar("dwr_event_depth", default=0)
        self._mounted_plugin_ids: set[str] = set()
        self._mount_errors: dict[str, str] = {}
        self._frontend_route_registered = False
        self._im_bot_handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None

        self._handlers: dict[str, Callable] = {}
        self._failed_plugins: set[str] = set()
        self._install_lock = threading.Lock()
        self._route_objects: dict[str, list[Any]] = {}

    @contextmanager
    def runtime_guard(self):
        with self.db.maintenance_gate.writer_guard("plugins.runtime"):
            with install_tx.plugin_lock(self.settings, shared=True):
                yield

    def check_available(self, pid: str) -> None:
        if pid in self._failed_plugins:
            raise AppError("E-5003", install_tx._FAILED, 503)

    def register_im_bot_handler(self, fn: Callable, plugin_id: str = "") -> None:
        self._handlers.pop(plugin_id, None)
        self._handlers[plugin_id] = fn
        self._im_bot_handler = fn

    def runtime_snapshot(self, pid: str) -> dict:
        return {
            "handlers": dict(self._handlers),
            "job": next((dict(job) for job in self._scheduled_jobs if job["plugin_id"] == pid), None),
            "topics": [topic for topic, subs in self._event_subscribers.items() if pid in subs],
            "routers": len(self._routers.get(pid, [])),
        }

    def restore_runtime(self, pid: str, snapshot: dict) -> None:
        # Keep fresh closures from the remounted version, but restore prior priority and counts.
        self._handlers = {
            key: self._handlers[key] if key == pid else handler
            for key, handler in snapshot["handlers"].items()
            if key != pid or key in self._handlers
        }
        self._im_bot_handler = next(reversed(self._handlers.values()), None)
        for job in self._scheduled_jobs:
            if job["plugin_id"] == pid and snapshot["job"]:
                job.update({k: v for k, v in snapshot["job"].items() if k != "fn"})

    @_pin_runtime
    def dispatch_im_bot(self, payload: dict[str, Any]) -> dict[str, Any]:
        handler = self._im_bot_handler
        if handler is None:
            raise AppError("E-5001", "IM 机器人处理器未挂载", status_code=503)
        return handler(payload)

    def subscribe_event(self, plugin_id: str, topic: str, fn: Callable[[str, dict[str, Any]], Any]) -> None:
        clean_topic = str(topic or "").strip()
        if not clean_topic:
            return
        self._event_subscribers.setdefault(clean_topic, {})[plugin_id] = fn

    @_pin_runtime
    def emit_event(
        self, topic: str, payload: dict[str, Any] | None = None, *, source: str = "core"
    ) -> list[dict[str, Any]]:
        clean_topic = str(topic or "").strip()
        depth = self._event_depth.get()
        if not clean_topic or depth >= 3:
            return []
        outcomes: list[dict[str, Any]] = []
        ts = now_iso(self.settings.tz)
        token = self._event_depth.set(depth + 1)
        try:
            subs = dict(self._event_subscribers.get(clean_topic, {}))
            subs.update(self._event_subscribers.get("*", {}))
            for pid, fn in subs.items():
                if not self.is_enabled(pid):
                    continue
                try:
                    res = fn(clean_topic, deepcopy(dict(payload or {})))
                    outcomes.append({"plugin_id": pid, "ok": True, "result": res})
                except (Exception, SystemExit) as exc:
                    logger.warning(
                        "Event subscriber error",
                        extra={"data": {"plugin": pid, "topic": clean_topic, "error": str(exc)}},
                    )
                    outcomes.append({"plugin_id": pid, "ok": False, "error": str(exc)})
            self._event_logs.insert(
                0,
                {
                    "topic": clean_topic,
                    "source": source,
                    "_scope": ((payload or {}).get("project_id"), (payload or {}).get("id")),
                    "payload_keys": sorted(list((payload or {}).keys())),
                    "subscriber_count": len(outcomes),
                    "outcomes": outcomes,
                    "emitted_at": ts,
                },
            )
            self._event_logs = self._event_logs[:60]
        finally:
            self._event_depth.reset(token)
        return outcomes

    def list_recent_events(self, limit: int = 40) -> list[dict[str, Any]]:
        return [{k: v for k, v in event.items() if k != "_scope"}
                for event in self._event_logs[: max(1, min(100, int(limit)))]]

    def project_events(self, project_id, members):
        """Only expose validated active entity pointers. Subscriber data stays private."""
        def ref(kind, key):
            if isinstance(kind, str) and isinstance(key, str) and key in members.get(kind, {}):
                return {"kind": kind, "id": key, "title": members[kind][key]}
            return None

        result = []
        for event in self._event_logs[:60]:
            pid, key = event.get("_scope", (None, None))
            kind, _, action = event["topic"].partition(".")
            if pid != project_id or action not in {"created", "updated", "resolved", "completed"}:
                continue
            origin = ref(kind, key)
            if not origin:
                continue
            targets, failed = [], []
            for out in event["outcomes"]:
                if not out["ok"]:
                    failed.append(out["plugin_id"])
                elif out["plugin_id"] == "workflow-pipelines" and isinstance(out.get("result"), dict):
                    for job in out["result"].get("executions", []):
                        target = ref(job.get("created_entity_type"), job.get("created_entity_id"))
                        if target:
                            targets.append(target)
            result.append(dict(origin=origin, source=event["source"], topic=event["topic"],
                               time=event["emitted_at"], targets=targets, failed=failed))
        return result

    def _enabled_key(self, plugin_id: str) -> str:
        return f"plugin:{plugin_id}:enabled"

    def is_enabled(self, plugin_id: str) -> bool:
        entry = self._discovered.get(plugin_id)
        if not entry or entry.get("load_error") or plugin_id in self._mount_errors:
            return False
        default_en = bool(entry["manifest"].get("default_enabled", True))
        try:
            with self.db.read_conn() as conn:
                row = conn.execute(
                    "SELECT value FROM app_config WHERE key = ?",
                    (self._enabled_key(plugin_id),),
                ).fetchone()
        except Exception:
            return default_en
        if row is None:
            return default_en
        return str(row["value"]).lower() == "true"

    @_pin_runtime
    def set_enabled(self, plugin_id: str, enabled: bool) -> dict[str, Any]:
        with self.db.maintenance_gate.writer_guard("plugins.set_enabled"):
            self._require_valid_plugin(plugin_id)
            ts = now_iso(self.settings.tz)
            with self.db.transaction() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
                    (self._enabled_key(plugin_id), "true" if enabled else "false", ts),
                )
            return self.get_plugin_info(plugin_id)

    def _require_valid_plugin(self, plugin_id: str) -> dict[str, Any]:
        self.check_available(plugin_id)
        self.scan_plugins()
        entry = self._discovered.get(plugin_id)
        if not entry:
            raise AppError("E-2001", f"插件不存在: {plugin_id}", status_code=404)
        if entry.get("load_error"):
            raise AppError("E-4001", f"插件清单无效: {entry['load_error']}", status_code=400)
        if self._app is not None and plugin_id not in self._mounted_plugin_ids:
            raise AppError("E-4007", "插件尚未成功挂载", 409)
        return entry

    def _get_uninstalled_map(self) -> dict[str, dict[str, Any]]:
        """Load persisted map of uninstalled built-in plugins from app_config."""
        try:
            with self.db.read_conn() as conn:
                row = conn.execute(
                    "SELECT value FROM app_config WHERE key = ?",
                    (self.UNINSTALLED_PLUGINS_KEY,),
                ).fetchone()
        except Exception:
            return {}
        if not row or not row["value"]:
            return {}
        try:
            parsed = json.loads(row["value"])
            if isinstance(parsed, dict):
                return {str(k): (v if isinstance(v, dict) else {"id": str(k)}) for k, v in parsed.items() if str(k)}
            if isinstance(parsed, list):
                return {str(k): {"id": str(k)} for k in parsed if str(k)}
            return {}
        except Exception:
            return {}

    def _save_uninstalled_map(self, data: dict[str, dict[str, Any]]) -> None:
        ts = now_iso(self.settings.tz)
        with self.db.transaction() as conn:
            if not data:
                conn.execute("DELETE FROM app_config WHERE key = ?", (self.UNINSTALLED_PLUGINS_KEY,))
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
                    (self.UNINSTALLED_PLUGINS_KEY, json.dumps(data, ensure_ascii=False), ts),
                )

    def _scan_root(
        self,
        root: Path,
        source: str,
        found: dict[str, dict[str, Any]],
        *,
        skip_ids: set[str] | None = None,
    ) -> None:
        if not root.is_dir():
            return
        for pdir in sorted(root.iterdir()):
            if not pdir.is_dir() or pdir.name.startswith("."):
                continue
            pid = pdir.name
            if skip_ids and pid in skip_ids:
                continue
            manifest_path = pdir / "plugin.json"
            if not manifest_path.is_file():
                continue
            if pid in found:
                logger.warning("Skipping duplicate plugin id", extra={"data": {"plugin": pid, "source": source}})
                continue
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if not isinstance(manifest, dict):
                    raise ValueError("plugin.json must be a JSON object")
                mid = str(manifest.get("id") or "")
                if not PLUGIN_ID_RE.match(mid) or mid != pid:
                    raise ValueError(f"plugin id '{mid}' must match folder '{pid}' and [a-z0-9-]")
                found[pid] = {
                    "id": pid,
                    "dir": pdir,
                    "manifest": manifest,
                    "load_error": None,
                    "source": source,
                }
            except Exception as exc:
                logger.warning("Failed parsing plugin manifest", extra={"data": {"plugin": pid, "error": str(exc)}})
                found[pid] = {
                    "id": pid,
                    "dir": pdir,
                    "manifest": {"id": pid, "name": pid, "version": "0.0.0"},
                    "load_error": str(exc),
                    "source": source,
                }

    def scan_plugins(self) -> dict[str, dict[str, Any]]:
        """Scan built-in plugins_path (excluding uninstalled built-ins) and custom_plugins_path."""
        found: dict[str, dict[str, Any]] = {}
        uninstalled_ids = set(self._get_uninstalled_map().keys())
        self._scan_root(self.settings.plugins_path, "builtin", found, skip_ids=uninstalled_ids)
        self._scan_root(self.settings.custom_plugins_path, "custom", found)
        for pid in self._failed_plugins:
            found[pid] = {
                "id": pid, "dir": self.settings.custom_plugins_path / pid,
                "source": "custom", "manifest": {"id": pid, "name": pid},
                "load_error": "recovery_failed",
            }
        self._mount_errors = {pid: msg for pid, msg in self._mount_errors.items() if pid in found}
        self._discovered = found
        return found

    def register_plugin_router(self, plugin_id: str, router: APIRouter) -> None:
        self._routers.setdefault(plugin_id, []).append(router)

    def register_scheduled_job(
        self, plugin_id: str, interval_seconds: int, fn: Callable[[], Any], name: str = ""
    ) -> None:
        # Replace any prior registration from the same plugin (e.g. during hot reload)
        self._scheduled_jobs = [j for j in self._scheduled_jobs if j["plugin_id"] != plugin_id]
        self._scheduled_jobs.append(
            {
                "plugin_id": plugin_id,
                "name": (name or getattr(fn, "__name__", "") or plugin_id).strip(),
                "interval": interval_seconds,
                "fn": fn,
                "last_run": 0.0,
                "last_run_at": None,
                "last_status": "never",
                "last_error": "",
                "last_duration_ms": 0,
                "run_count": 0,
            }
        )

    def _load_backend_entry(self, entry: dict[str, Any]) -> None:
        pid = entry["id"]
        if pid in self._mounted_plugin_ids or entry.get("load_error"):
            return
        manifest = entry["manifest"]
        ctx = PluginContext(pid, entry["dir"], manifest, self)
        self._contexts[pid] = ctx

        backend_cfg = manifest.get("backend") or {}
        subscriptions = backend_cfg.get("subscriptions", {})
        entry_spec = backend_cfg.get("entry")
        if not isinstance(subscriptions, dict) or (subscriptions and not entry_spec):
            raise ValueError("backend.subscriptions requires a topic mapping and backend.entry")
        if not entry_spec:
            self._mounted_plugin_ids.add(pid)
            return

        if ":" not in str(entry_spec):
            raise ValueError("backend.entry must follow '<rel_path>.py:<func_name>'")
        rel_file, func_name = str(entry_spec).split(":", 1)
        module_path = safe_join(entry["dir"], rel_file)
        if not module_path.is_file():
            raise FileNotFoundError(f"Plugin backend entrypoint missing: {rel_file}")

        mod_name = f"worklog_plugin_{pid.replace('-', '_')}"
        spec = importlib.util.spec_from_file_location(mod_name, str(module_path))
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load module spec for {module_path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        if entry.get("source") == "custom" and module_path.suffix == ".py":
            # Never reuse bytecode across same-size hot replacements in one second.
            exec(compile(module_path.read_bytes(), str(module_path), "exec"), module.__dict__)
        else:
            spec.loader.exec_module(module)
        callbacks = {}
        for topic, name in subscriptions.items():
            if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,119}", topic)
                    or not isinstance(name, str) or not name.isidentifier() or name.startswith("_")):
                raise ValueError("Invalid event subscription")
            callback = vars(module).get(name)
            if (not inspect.isfunction(callback) or callback.__module__ != mod_name
                    or inspect.iscoroutinefunction(callback) or inspect.isgeneratorfunction(callback)
                    or inspect.isasyncgenfunction(callback)):
                raise ValueError("Expected a synchronous event function in the entry module")
            inspect.signature(callback).bind(ctx, topic, {})
            callbacks[topic] = partial(callback, ctx)
        reg_fn = getattr(module, func_name)
        reg_fn(ctx)
        for topic, handler in callbacks.items():
            if any(pid in self._event_subscribers.get(key, {}) for key in (topic, "*")):
                raise ValueError("Conflicting event subscriptions")
            ctx.subscribe_event(topic, handler)
        self._mounted_plugin_ids.add(pid)

    def _register_frontend_asset_route(self, app: FastAPI) -> None:
        if self._frontend_route_registered:
            return
        self._frontend_route_registered = True
        mgr = self

        @app.get("/plugins/{plugin_id}/frontend/{asset_path:path}", include_in_schema=False)
        def serve_plugin_frontend_asset(plugin_id: str, asset_path: str):
            entry = mgr._discovered.get(plugin_id)
            if not entry:
                mgr.scan_plugins()
                entry = mgr._discovered.get(plugin_id)
            if not entry or entry.get("load_error"):
                raise AppError("E-2001", f"插件不存在: {plugin_id}", status_code=404)
            fe_root = (entry["dir"] / "frontend").resolve()
            if not fe_root.is_dir():
                raise AppError("E-2001", "插件前端目录不存在", status_code=404)
            target = safe_join(fe_root, asset_path)
            if not target.is_file():
                raise AppError("E-2001", "插件前端资源不存在", status_code=404)
            ext = target.suffix.lower()
            if ext in (".js", ".mjs"):
                mtype = "application/javascript; charset=utf-8"
            elif ext == ".css":
                mtype = "text/css; charset=utf-8"
            else:
                mtype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            return FileResponse(str(target), media_type=mtype)

    def _remove_plugin_routes(self, app: FastAPI, plugin_id: str) -> None:
        owned = {id(route) for route in self._route_objects.pop(plugin_id, [])}
        if owned:
            app.router.routes[:] = [route for route in app.router.routes if id(route) not in owned]
            app.openapi_schema = None

    def unload(self, plugin_id: str) -> None:
        if self._app is not None:
            self._remove_plugin_routes(self._app, plugin_id)
        self._routers.pop(plugin_id, None)
        self._mounted_plugin_ids.discard(plugin_id)
        self._mount_errors.pop(plugin_id, None)
        self._scheduled_jobs = [job for job in self._scheduled_jobs if job["plugin_id"] != plugin_id]
        for topic, subscribers in list(self._event_subscribers.items()):
            subscribers.pop(plugin_id, None)
            if not subscribers:
                self._event_subscribers.pop(topic)
        self._handlers.pop(plugin_id, None)
        self._im_bot_handler = next(reversed(self._handlers.values()), None)
        self._contexts.pop(plugin_id, None)
        self._discovered.pop(plugin_id, None)
        name = "worklog_plugin_" + plugin_id.replace("-", "_")
        for key in list(sys.modules):
            if key == name or key.startswith(name + "."):
                sys.modules.pop(key, None)

    @staticmethod
    def _dependencies(entry):
        deps = entry["manifest"].get("requires_plugins", {})
        if not isinstance(deps, dict) or len(deps) > 64:
            return ()
        return tuple(k for k in deps if isinstance(k, str) and PLUGIN_ID_RE.fullmatch(k))

    def _assembly(self):
        """Stable dependency-first mounting. Retain legacy best effort for cycles."""
        from graphlib import TopologicalSorter, CycleError

        found = self.scan_plugins()
        graph = TopologicalSorter()
        for pid in found:
            graph.add(pid)
        for pid, entry in found.items():
            graph.add(pid, *(dep for dep in self._dependencies(entry) if dep in found))
        try:
            graph.prepare()
        except CycleError:
            logger.warning("Plugin dependency cycle; see plugin diagnostics")
        order = []
        while graph.is_active():
            ready = graph.get_ready()
            order.extend(ready)
            graph.done(*ready)
        completed = set(order)
        order.extend(pid for pid in found if pid not in completed)
        return [(pid, found[pid]) for pid in order]

    def mount_single_plugin(self, plugin_id: str) -> None:
        self.check_available(plugin_id)
        entry = self._discovered.get(plugin_id)
        if not entry or entry.get("load_error"):
            return
        if plugin_id in self._mounted_plugin_ids:
            self.unload(plugin_id)
            self._discovered[plugin_id] = entry
        self._load_backend_entry(entry)
        if self._app is not None:
            routes = self._app.router.routes
            before = {id(route) for route in routes}
            try:
                for router in self._routers.get(plugin_id, []):
                    self._app.include_router(router)
            finally:
                self._route_objects[plugin_id] = [r for r in routes if id(r) not in before]
                self._app.openapi_schema = None

    def _assemble_one(self, pid, entry):
        # Keep legacy missing/version diagnostics. A known failed provider is unsafe to call.
        blocked = [dep for dep in self._dependencies(entry)
                   if dep in self._mount_errors or self._discovered.get(dep, {}).get("load_error")]
        if blocked:
            self._mount_errors[pid] = "依赖装载失败，已隔离 " + "、".join(blocked)
            return False
        self._mount_errors.pop(pid, None)
        try:
            self.mount_single_plugin(pid)
            return pid in self._mounted_plugin_ids
        except (Exception, SystemExit) as exc:
            self.unload(pid)
            self._mount_errors[pid] = type(exc).__name__
            self._discovered[pid] = entry
            logger.error("Plugin assembly failed: %s %s", pid, type(exc).__name__)
            return False

    def reset_runtime(self, *, data_ids: set[str], reload_all: bool) -> None:
        """Reload only selected callbacks unless global settings also changed."""
        previous = self._mounted_plugin_ids.copy()
        if data_ids:
            self._scheduler_logs[:] = [j for j in self._scheduler_logs if j["plugin_id"] not in data_ids]
            kept = []
            for event in self._event_logs:
                if event["source"] in data_ids or (previous and previous <= data_ids):
                    continue
                outcomes = [o for o in event["outcomes"] if o["plugin_id"] not in data_ids]
                if outcomes or not event["outcomes"]:
                    kept.append({**event, "outcomes": outcomes, "subscriber_count": len(outcomes)})
            self._event_logs[:] = kept
        fields = ("last_run_at", "last_status", "last_error", "last_duration_ms", "run_count")
        job_history = {job["plugin_id"]: {k: job[k] for k in fields}
                       for job in self._scheduled_jobs if job["plugin_id"] not in data_ids}
        reload_ids = previous if reload_all else previous & data_ids
        for pid in reload_ids:
            self.unload(pid)
        failed = []
        for pid, entry in self._assembly():
            if pid not in reload_ids and not (reload_all and entry["source"] == "builtin"):
                continue
            if not self._assemble_one(pid, entry):
                failed.append(pid)
        for job in self._scheduled_jobs:
            if not reload_all and job["plugin_id"] not in data_ids:
                continue
            job.update(job_history.get(job["plugin_id"], {}))
            job["last_run"] = time.monotonic()
        if failed:
            raise AppError("E-5003", "插件初始化已修改所选资源，部分插件加载失败，请检查插件管理", status_code=503)

    def mount_plugins(self, app: FastAPI) -> None:
        with install_tx.exclusive(self, "plugins.startup"):
            self._app = app
            self._register_frontend_asset_route(app)
            pending = install_tx.recover(self)
            for pid, entry in self._assembly():
                if pid in pending:
                    pending.pop(pid).rollback(startup=True)
                    continue
                if entry.get("load_error") or pid in self._mounted_plugin_ids:
                    continue
                self._assemble_one(pid, entry)

            for transaction in pending.values():
                transaction.freeze()
            if self._failed_plugins:
                self.scan_plugins()

    def install_zip(self, zip_bytes: bytes, overwrite: bool = False) -> dict[str, Any]:
        """Bounded plugin ZIP installation with a durable local undo journal."""
        return install_tx.install(self, zip_bytes, overwrite)

    def uninstall_plugin(self, plugin_id: str, *, purge_data: bool = False) -> dict[str, Any]:
        """Uninstall any custom or built-in plugin under L0 maintenance coordination."""
        with install_tx.exclusive(self, "plugins.uninstall_plugin"):
            return self._uninstall_plugin_locked(plugin_id, purge_data=purge_data)

    def _uninstall_plugin_locked(self, plugin_id: str, *, purge_data: bool = False) -> dict[str, Any]:
        self.check_available(plugin_id)
        self.scan_plugins()
        entry = self._discovered.get(plugin_id)
        if not entry:
            raise AppError("E-2001", f"插件不存在: {plugin_id}", status_code=404)

        source = entry.get("source", "builtin")
        manifest = entry.get("manifest") or {}

        if source == "custom":
            target_dir = entry["dir"].resolve()
            custom_root = self.settings.custom_plugins_path.resolve()
            target_dir.relative_to(custom_root)

        if entry["dir"].is_symlink():
            raise AppError("E-4003", "插件目录不能为符号链接", 403)
        self.unload(plugin_id)

        ts = now_iso(self.settings.tz)
        if source == "custom":
            target_dir = entry["dir"].resolve()
            if target_dir.exists():
                shutil.rmtree(target_dir)
        else:
            uninstalled = self._get_uninstalled_map()
            uninstalled[plugin_id] = {
                "id": plugin_id,
                "name": str(manifest.get("name") or plugin_id),
                "version": str(manifest.get("version") or "0.0.0"),
                "description": str(manifest.get("description") or ""),
                "uninstalled_at": ts,
            }
            self._save_uninstalled_map(uninstalled)

        if purge_data:
            pdata_root = self.settings.data_path / "plugins"
            if pdata_root.is_symlink() or (pdata_root / plugin_id).is_symlink():
                raise AppError("E-4003", "插件数据目录不能为符号链接", 403)
            pdata_dir = safe_join(pdata_root, plugin_id)
            if pdata_dir.exists() and pdata_dir.is_dir():
                shutil.rmtree(pdata_dir)

        with self.db.transaction() as conn:
            conn.execute("DELETE FROM app_config WHERE key = ?", (self._enabled_key(plugin_id),))
            conn.execute("DELETE FROM app_config WHERE key = ?", (f"plugin:{plugin_id}:config",))
        current_order = self.get_plugin_order()
        if plugin_id in current_order:
            self._save_order_raw([pid for pid in current_order if pid != plugin_id])
        self.scan_plugins()
        logger.info("Uninstalled plugin", extra={"data": {"plugin_id": plugin_id, "source": source, "purge_data": purge_data, "ts": ts}})
        return {"plugin_id": plugin_id, "source": source, "uninstalled": True, "data_purged": purge_data}

    def uninstall_custom_plugin(self, plugin_id: str, *, purge_data: bool = False) -> dict[str, Any]:
        """Backward-compatible alias delegating to uninstall_plugin."""
        return self.uninstall_plugin(plugin_id, purge_data=purge_data)

    def list_uninstalled_builtin_plugins(self) -> list[dict[str, Any]]:
        """List built-in plugins currently marked as uninstalled that remain available on disk to restore."""
        uninstalled = self._get_uninstalled_map()
        if not uninstalled:
            return []
        on_disk: dict[str, dict[str, Any]] = {}
        self._scan_root(self.settings.plugins_path, "builtin", on_disk)
        out: list[dict[str, Any]] = []
        for pid, meta in uninstalled.items():
            entry = on_disk.get(pid)
            if not entry:
                continue
            manifest = entry["manifest"]
            out.append(
                {
                    "id": pid,
                    "name": str(manifest.get("name") or meta.get("name") or pid),
                    "version": str(manifest.get("version") or meta.get("version") or "0.0.0"),
                    "description": str(manifest.get("description") or meta.get("description") or ""),
                    "uninstalled_at": str(meta.get("uninstalled_at") or ""),
                }
            )
        out.sort(key=lambda item: item["id"])
        return out

    def restore_builtin_plugin(self, plugin_id: str) -> dict[str, Any]:
        with install_tx.exclusive(self, "plugins.restore"):
            self.check_available(plugin_id)
            return self._restore_builtin_locked(plugin_id)

    def _restore_builtin_locked(self, plugin_id: str) -> dict[str, Any]:
        uninstalled = self._get_uninstalled_map()
        if plugin_id not in uninstalled:
            raise AppError("E-2001", f"未找到已卸载的内置插件: {plugin_id}", status_code=404)
        pdir = self.settings.plugins_path / plugin_id
        if not (pdir / "plugin.json").is_file():
            raise AppError("E-2001", f"内置插件源文件不存在: {plugin_id}", status_code=404)

        old = uninstalled.pop(plugin_id)
        self._save_uninstalled_map(uninstalled)
        self.scan_plugins()
        try:
            self.mount_single_plugin(plugin_id)
            if plugin_id not in self._mounted_plugin_ids:
                raise ValueError("plugin did not mount")
        except (Exception, SystemExit) as exc:
            self.unload(plugin_id)
            self._save_uninstalled_map({**uninstalled, plugin_id: old})
            raise AppError("E-5001", "内置插件恢复失败", 500) from exc
        return self.get_plugin_info(plugin_id)

    def get_plugin_order(self) -> list[str]:
        """Return persisted plugin id order from app_config, or empty list if unset."""
        try:
            with self.db.read_conn() as conn:
                row = conn.execute(
                    "SELECT value FROM app_config WHERE key = ?",
                    (self.ORDER_CONFIG_KEY,),
                ).fetchone()
        except Exception:
            return []
        if not row or not row["value"]:
            return []
        try:
            parsed = json.loads(row["value"])
            if not isinstance(parsed, list):
                return []
            seen: set[str] = set()
            out: list[str] = []
            for item in parsed:
                pid = str(item or "").strip()
                if pid and pid not in seen:
                    seen.add(pid)
                    out.append(pid)
            return out
        except Exception:
            return []

    def _save_order_raw(self, order: list[str]) -> None:
        ts = now_iso(self.settings.tz)
        serialized = json.dumps(order, ensure_ascii=False)
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
                (self.ORDER_CONFIG_KEY, serialized, ts),
            )

    def _sorted_plugin_ids(self) -> list[str]:
        if not self._discovered:
            return []
        custom = self.get_plugin_order()
        ordered: list[str] = []
        seen: set[str] = set()
        for pid in custom:
            if pid in self._discovered and pid not in seen:
                seen.add(pid)
                ordered.append(pid)
        for pid in sorted(self._discovered):
            if pid not in seen:
                seen.add(pid)
                ordered.append(pid)
        return ordered

    def set_plugin_order(self, order: list[str]) -> list[str]:
        """Validate, normalize, and persist custom plugin display order."""
        self.scan_plugins()
        normalized: list[str] = []
        seen: set[str] = set()
        for item in order or []:
            pid = str(item or "").strip()
            if pid in self._discovered and pid not in seen:
                seen.add(pid)
                normalized.append(pid)
        for pid in sorted(self._discovered):
            if pid not in seen:
                seen.add(pid)
                normalized.append(pid)
        self._save_order_raw(normalized)
        return normalized

    def reset_plugin_order(self) -> list[str]:
        """Clear persisted custom plugin order and fall back to alphabetical order."""
        self.scan_plugins()
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM app_config WHERE key = ?", (self.ORDER_CONFIG_KEY,))
        return sorted(self._discovered)

    def _resolve_category_meta(self, plugin_id: str, manifest: dict[str, Any]) -> dict[str, str]:
        raw_cat = str(manifest.get("category") or "").strip().lower()
        if raw_cat in _CATEGORY_META_MAP:
            return _CATEGORY_META_MAP[raw_cat]
        mapped = BUILTIN_PLUGIN_CATEGORIES.get(plugin_id, "other")
        return _CATEGORY_META_MAP.get(mapped, OTHER_PLUGIN_CATEGORY)

    def _normalize_id_list(self, items: Any, allowed: set[str], *, limit: int | None = None) -> list[str]:
        if not isinstance(items, list):
            return []
        seen: set[str] = set()
        out: list[str] = []
        for raw in items:
            pid = str(raw or "").strip()
            if pid in allowed and pid not in seen:
                seen.add(pid)
                out.append(pid)
                if limit is not None and len(out) >= limit:
                    break
        return out

    def get_plugin_preferences(self) -> dict[str, Any]:
        """Return plugin sidebar navigation preferences (pinned, hidden, collapsed groups, recent)."""
        self.scan_plugins()
        valid_ids = set(self._discovered.keys())
        has_other = any(
            self._resolve_category_meta(pid, entry["manifest"])["id"] == "other"
            for pid, entry in self._discovered.items()
        )
        categories = list(PLUGIN_CATEGORIES)
        if has_other:
            categories.append(OTHER_PLUGIN_CATEGORY)
        valid_cats = {c["id"] for c in categories}
        valid_collapse_groups = valid_cats | {"pinned"}

        default_pinned = [pid for pid in DEFAULT_PINNED_PLUGINS if pid in valid_ids]
        default_collapsed = [c["id"] for c in categories]

        row_val: str | None = None
        try:
            with self.db.read_conn() as conn:
                row = conn.execute(
                    "SELECT value FROM app_config WHERE key = ?",
                    (self.PREFS_CONFIG_KEY,),
                ).fetchone()
                if row:
                    row_val = row["value"]
        except Exception:
            row_val = None

        parsed: dict[str, Any] | None = None
        if row_val:
            try:
                loaded = json.loads(row_val)
                if isinstance(loaded, dict):
                    parsed = loaded
            except Exception:
                parsed = None

        if parsed is None:
            return {
                "customized": False,
                "pinned": default_pinned,
                "hidden": [],
                "collapsed_groups": default_collapsed,
                "recent": [],
                "categories": categories,
                "defaults": {
                    "pinned": default_pinned,
                    "collapsed_groups": default_collapsed,
                },
            }

        pinned = self._normalize_id_list(parsed.get("pinned", []), valid_ids)
        pinned_set = set(pinned)
        hidden = [pid for pid in self._normalize_id_list(parsed.get("hidden", []), valid_ids) if pid not in pinned_set]
        collapsed_groups = self._normalize_id_list(parsed.get("collapsed_groups", []), valid_collapse_groups)
        recent = self._normalize_id_list(parsed.get("recent", []), valid_ids, limit=5)

        return {
            "customized": True,
            "pinned": pinned,
            "hidden": hidden,
            "collapsed_groups": collapsed_groups,
            "recent": recent,
            "categories": categories,
            "defaults": {
                "pinned": default_pinned,
                "collapsed_groups": default_collapsed,
            },
        }

    def update_plugin_preferences(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Validate, normalize, and persist sidebar plugin navigation preferences."""
        current = self.get_plugin_preferences()
        valid_ids = set(self._discovered.keys())
        valid_collapse_groups = {c["id"] for c in current["categories"]} | {"pinned"}

        pinned = list(current["pinned"])
        hidden = list(current["hidden"])
        collapsed_groups = list(current["collapsed_groups"])
        recent = list(current["recent"])

        if "hidden" in payload and payload["hidden"] is not None:
            hidden = self._normalize_id_list(payload["hidden"], valid_ids)
            hidden_set = set(hidden)
            pinned = [pid for pid in pinned if pid not in hidden_set]

        if "pinned" in payload and payload["pinned"] is not None:
            pinned = self._normalize_id_list(payload["pinned"], valid_ids)
            pinned_set = set(pinned)
            hidden = [pid for pid in hidden if pid not in pinned_set]

        if "collapsed_groups" in payload and payload["collapsed_groups"] is not None:
            collapsed_groups = self._normalize_id_list(payload["collapsed_groups"], valid_collapse_groups)

        if "recent" in payload and payload["recent"] is not None:
            recent = self._normalize_id_list(payload["recent"], valid_ids, limit=5)

        rec_id = str(payload.get("record_recent") or "").strip()
        if rec_id and rec_id in valid_ids:
            recent = [rec_id, *[pid for pid in recent if pid != rec_id]][:5]

        stored = {
            "pinned": pinned,
            "hidden": hidden,
            "collapsed_groups": collapsed_groups,
            "recent": recent,
        }
        ts = now_iso(self.settings.tz)
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
                (self.PREFS_CONFIG_KEY, json.dumps(stored, ensure_ascii=False), ts),
            )
        return self.get_plugin_preferences()

    def reset_plugin_preferences(self) -> dict[str, Any]:
        """Reset sidebar navigation preferences back to system defaults."""
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM app_config WHERE key = ?", (self.PREFS_CONFIG_KEY,))
        return self.get_plugin_preferences()

    def _diagnose(self, plugin_id, enabled, error):
        """Read-only snapshot. Never install, enable or invoke dependencies."""
        issues = []
        visited = set()
        host = getattr(self._app, "version", None)

        def check_version(label, installed, required):
            def parse(value):
                if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9}){0,2}", value):
                    return tuple(int(n) for n in value.split(".")) + (0,) * (2 - value.count("."))
                return None

            actual, minimum = parse(installed), parse(required)
            if actual is None or minimum is None:
                issues.append(f"{label} 版本格式无效或未知")
            elif actual < minimum:
                issues.append(f"{label} 需要 ≥ {required}，当前 {installed}")

        def visit(pid, path):
            if pid in path:
                issues.append("循环依赖 " + " → ".join((*path, pid)))
                return
            if pid in visited:
                return
            if len(path) >= 32:
                issues.append("依赖链超过 32 层，未完全检查")
                return
            visited.add(pid)
            manifest = self._discovered[pid]["manifest"]
            if "min_app_version" in manifest:
                check_version(pid + " 的主程序", host, manifest["min_app_version"])
            deps = manifest.get("requires_plugins", {})
            if not isinstance(deps, dict) or len(deps) > 64:
                issues.append(pid + " 依赖声明无效")
                return
            for dep, minimum in deps.items():
                if not isinstance(dep, str) or not PLUGIN_ID_RE.fullmatch(dep):
                    issues.append(pid + " 依赖标识无效")
                    continue
                entry = self._discovered.get(dep)
                if not entry:
                    issues.append("缺少 " + dep)
                    continue
                check_version(dep, entry["manifest"].get("version"), minimum)
                if entry.get("load_error") or dep not in self._mounted_plugin_ids:
                    issues.append(dep + " 未挂载")
                elif not self.is_enabled(dep):
                    issues.append(dep + " 未启用")
                visit(dep, (*path, pid))

        visit(plugin_id, ())
        compatible = not issues
        job = next((j for j in self._scheduled_jobs if j["plugin_id"] == plugin_id), {})
        event = next((out["ok"] for row in self._event_logs for out in row["outcomes"]
                      if out["plugin_id"] == plugin_id), None)
        if job.get("last_status") == "error":
            issues.append("最近一次作业失败")
        if event is False:
            issues.append("最近一次事件处理失败")
        state = "error" if error else "warning" if issues else "disabled" if not enabled else "ready"
        return {"state": state, "issues": issues, "compatible": compatible, "host": host,
                "job": job.get("last_status"), "last_run": job.get("last_run_at"), "event_ok": event}

    def get_plugin_info(self, plugin_id: str) -> dict[str, Any]:
        entry = self._discovered.get(plugin_id)
        if not entry:
            raise AppError("E-2001", f"插件不存在: {plugin_id}", status_code=404)
        manifest = entry["manifest"]
        fe = manifest.get("frontend") or {}
        mounted = plugin_id in self._mounted_plugin_ids
        error = entry.get("load_error") or self._mount_errors.get(plugin_id)
        if self._app is not None and not mounted and not error:
            error = "插件未挂载，请检查装载结果"
        has_error = bool(error)
        ctx = self._contexts.get(plugin_id)
        if ctx is None and not has_error:
            ctx = PluginContext(plugin_id, entry["dir"], manifest, self)
            self._contexts[plugin_id] = ctx

        config_values = ctx.config.get_all(include_secrets=False) if ctx else {}
        source = entry.get("source", "builtin")
        cat_meta = self._resolve_category_meta(plugin_id, manifest)
        enabled = False if has_error else self.is_enabled(plugin_id)
        return {
            "id": plugin_id,
            "name": manifest.get("name", plugin_id),
            "version": manifest.get("version", "0.0.0"),
            "min_app_version": manifest.get("min_app_version", ""),
            "description": manifest.get("description", ""),
            "author": manifest.get("author", ""),
            "source": source,
            "category": cat_meta["id"],
            "category_label": cat_meta["label"],
            "category_icon": cat_meta["icon"],
            "recovery_failed": plugin_id in self._failed_plugins,
            "removable": plugin_id not in self._failed_plugins,
            "permissions": manifest.get("permissions") or [],
            "enabled": enabled,
            "health": self._diagnose(plugin_id, enabled, error),
            "load_error": error,
            "mounted": mounted,
            "event_topics": sorted(topic for topic, handlers in self._event_subscribers.items()
                                   if plugin_id in handlers) if mounted else [],
            "has_backend": bool((manifest.get("backend") or {}).get("entry")),
            "has_frontend": bool(fe.get("entry")),
            "frontend_entry": f"/plugins/{plugin_id}/{fe['entry']}" if fe.get("entry") else None,
            "frontend_style": f"/plugins/{plugin_id}/{fe['style']}" if fe.get("style") else None,
            "settings_schema": manifest.get("settings_schema") or [],
            "config": config_values,
        }

    def list_plugins(self) -> list[dict[str, Any]]:
        self.scan_plugins()
        ordered_ids = self._sorted_plugin_ids()
        consumers = {}
        for pid, entry in self._discovered.items():
            for dep in self._dependencies(entry):
                consumers.setdefault(dep, []).append(pid)
        out: list[dict[str, Any]] = []
        for idx, pid in enumerate(ordered_ids):
            info = self.get_plugin_info(pid)
            info["order_index"] = idx
            info["depends_on"] = list(self._dependencies(self._discovered[pid]))
            info["required_by"] = consumers.get(pid, [])
            pending = list(info["required_by"])
            seen = {pid}
            while pending:
                target = pending.pop()
                if target not in seen:
                    seen.add(target)
                    pending.extend(consumers.get(target, ()))
            info["affected_plugins"] = sorted(seen - {pid})
            out.append(info)
        return out

    def list_active_frontend_manifests(self) -> list[dict[str, Any]]:
        return [
            p
            for p in self.list_plugins()
            if p["enabled"] and not p["load_error"] and p["has_frontend"]
        ]

    @_pin_runtime
    def update_settings(self, plugin_id: str, values: dict[str, Any]) -> dict[str, Any]:
        self._require_valid_plugin(plugin_id)
        ctx = self._contexts.get(plugin_id)
        if ctx is None:
            entry = self._discovered[plugin_id]
            ctx = PluginContext(plugin_id, entry["dir"], entry["manifest"], self)
            self._contexts[plugin_id] = ctx
        ctx.config.update(values)
        return self.get_plugin_info(plugin_id)

    def _execute_job(self, job: dict[str, Any], now_mono: float, trigger: str = "auto") -> dict[str, Any] | None:
        pid = job["plugin_id"]
        with self._job_lock:
            if pid in self._running_jobs:
                if trigger == "manual":
                    raise AppError("E-4007", "该插件任务正在执行，请稍后刷新", 409)
                return None
            if trigger == "auto" and now_mono - job["last_run"] < job["interval"]:
                return None
            self._running_jobs.add(pid)
            job["last_run"] = now_mono
        try:
            return self._invoke_job(job, trigger)
        finally:
            with self._job_lock:
                self._running_jobs.remove(pid)

    def _invoke_job(self, job: dict[str, Any], trigger: str) -> dict[str, Any]:
        pid = job["plugin_id"]
        started = time.monotonic()
        ts = now_iso(self.settings.tz)
        status = "ok"
        err_msg = ""
        try:
            job["fn"]()
        except Exception as exc:
            status = "error"
            err_msg = type(exc).__name__
            logger.warning(
                "Plugin scheduled job failed",
                extra={"data": {"plugin": pid, "error": err_msg}},
            )
        duration_ms = int((time.monotonic() - started) * 1000)
        job["last_run_at"] = ts
        job["last_status"] = status
        job["last_error"] = err_msg
        job["last_duration_ms"] = duration_ms
        job["run_count"] = int(job.get("run_count") or 0) + 1
        log_row = {
            "plugin_id": pid,
            "job_name": job["name"],
            "trigger": trigger,
            "status": status,
            "error": err_msg,
            "duration_ms": duration_ms,
            "ran_at": ts,
        }
        self._scheduler_logs.insert(0, log_row)
        del self._scheduler_logs[50:]
        return log_row

    @_pin_runtime
    def run_scheduled_tasks(self, now_monotonic: float) -> None:
        with self.db.maintenance_gate.writer_guard("plugins.run_scheduled_tasks"):
            for job in list(self._scheduled_jobs):
                pid = job["plugin_id"]
                if self.is_enabled(pid):
                    self._execute_job(job, now_monotonic, trigger="auto")

    def list_scheduled_jobs(self) -> list[dict[str, Any]]:
        with self._job_lock:
            running = self._running_jobs.copy()
        out: list[dict[str, Any]] = []
        for job in self._scheduled_jobs:
            pid = job["plugin_id"]
            entry = self._discovered.get(pid) or {}
            manifest = entry.get("manifest") or {}
            out.append(
                {
                    "plugin_id": pid,
                    "plugin_name": manifest.get("name", pid),
                    "job_name": job["name"],
                    "interval_seconds": job["interval"],
                    "running": pid in running,
                    "enabled": self.is_enabled(pid),
                    "last_run_at": job["last_run_at"],
                    "last_status": job["last_status"],
                    "last_error": job["last_error"],
                    "last_duration_ms": job["last_duration_ms"],
                    "run_count": job["run_count"],
                }
            )
        return out

    @_pin_runtime
    def run_job_now(self, plugin_id: str) -> dict[str, Any]:
        self.check_available(plugin_id)
        job = next((j for j in self._scheduled_jobs if j["plugin_id"] == plugin_id), None)
        if not job:
            raise AppError("E-2001", f"插件 {plugin_id} 未注册定时任务", status_code=404)
        if not self.is_enabled(plugin_id):
            raise AppError("E-4004", f"插件 {plugin_id} 当前已停用", status_code=403)
        result = self._execute_job(job, time.monotonic(), trigger="manual")
        if result is None:
            raise AppError("E-4007", "任务未启动", 409)
        return result

    def list_scheduler_logs(self) -> list[dict[str, Any]]:
        return list(self._scheduler_logs)


def filter_active_entity_entries(
    db: Database,
    items: list[dict[str, Any]],
    *,
    id_key: str = "entity_id",
    target_key: str = "target",
    default_target: str = "",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Separate active (non-deleted) and still-existing history entries against SQLite.

    Returns `(active_items, persist_kept)` where:
    - `active_items` contains only items whose target record/knowledge row exists and `is_deleted == 0`
    - `persist_kept` retains trashed rows (in case restored later) while pruning permanently deleted ones.
    """
    if not items:
        return [], []

    rec_ids: list[str] = []
    kn_ids: list[str] = []
    for it in items:
        eid = str(it.get(id_key) or "").strip()
        tgt = str(it.get(target_key) or default_target).strip()
        if not eid:
            continue
        if tgt == "record":
            rec_ids.append(eid)
        elif tgt == "knowledge":
            kn_ids.append(eid)

    rec_status: dict[str, int] = {}
    kn_status: dict[str, int] = {}
    with db.read_conn() as conn:
        if rec_ids:
            ph = ",".join("?" for _ in rec_ids)
            for r in conn.execute(f"SELECT id, is_deleted FROM records WHERE id IN ({ph})", rec_ids).fetchall():
                rec_status[str(r["id"])] = int(r["is_deleted"])
        if kn_ids:
            ph = ",".join("?" for _ in kn_ids)
            for r in conn.execute(f"SELECT id, is_deleted FROM knowledge_articles WHERE id IN ({ph})", kn_ids).fetchall():
                kn_status[str(r["id"])] = int(r["is_deleted"])

    persist_kept: list[dict[str, Any]] = []
    active_items: list[dict[str, Any]] = []
    for it in items:
        eid = str(it.get(id_key) or "").strip()
        tgt = str(it.get(target_key) or default_target).strip()
        if not eid:
            continue
        if tgt == "record":
            if eid not in rec_status:
                continue
            persist_kept.append(it)
            if rec_status[eid] == 0:
                active_items.append(it)
        elif tgt == "knowledge":
            if eid not in kn_status:
                continue
            persist_kept.append(it)
            if kn_status[eid] == 0:
                active_items.append(it)
        else:
            persist_kept.append(it)
            active_items.append(it)

    return active_items, persist_kept


def get_plugin_manager(request: Request) -> PluginManager:
    return request.app.state.plugin_manager


def emit_app_event(
    request_or_manager: Any,
    topic: str,
    payload: dict[str, Any] | None = None,
    *,
    source: str = "core",
) -> list[dict[str, Any]]:
    """Safely emit an internal Event Bus topic from a FastAPI Request or PluginManager."""
    try:
        mgr = (
            request_or_manager
            if isinstance(request_or_manager, PluginManager)
            else getattr(getattr(getattr(request_or_manager, "app", None), "state", None), "plugin_manager", None)
        )
        if mgr is None:
            return []
        return mgr.emit_event(topic, payload or {}, source=source)
    except Exception as exc:
        logger.warning("Core event emission skipped due to error", extra={"data": {"topic": topic, "error": str(exc)}})
        return []
