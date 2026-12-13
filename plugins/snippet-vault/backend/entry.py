"""Snippet Vault plugin backend: private snippet CRUD, variable-ready presets, usage tracking, and Record export."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import Body, Query
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.record import RecordCreate
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso

SUPPORTED_LANGUAGES = ("bash", "docker", "sql", "python", "git", "nginx", "other")
_VAR_PATTERN = re.compile(r"\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}")

STARTER_PRESETS: list[dict[str, Any]] = [
    {
        "title": "Docker 容器日志排查",
        "language": "docker",
        "description": "实时跟踪指定容器最近 N 行日志并输出精确时间戳，适合线上故障定位。",
        "code": "docker logs --tail {{LINES}} -f --timestamps {{CONTAINER_NAME}}",
        "tags": ["docker", "运维", "日志"],
        "pinned": True,
    },
    {
        "title": "Git 撤销提交",
        "language": "git",
        "description": "保留工作区与暂存区改动，仅回退最近 N 次本地 commit 提交。",
        "code": "git reset --soft HEAD~{{COUNT}}",
        "tags": ["git", "版本控制"],
        "pinned": False,
    },
    {
        "title": "SQLite WAL 状态检查",
        "language": "sql",
        "description": "检查当前 SQLite 日志模式并手动触发 WAL 检查点合并（PASSIVE/FULL/TRUNCATE）。",
        "code": "PRAGMA journal_mode;\nPRAGMA wal_checkpoint({{CHECKPOINT_MODE}});",
        "tags": ["sqlite", "数据库", "wal"],
        "pinned": False,
    },
    {
        "title": "Nginx 反向代理片段",
        "language": "nginx",
        "description": "标准 HTTP 反向代理 location 配置，透传客户端真实 IP 与 Host 请求头。",
        "code": (
            "location {{LOCATION_PATH}} {\n"
            "    proxy_pass http://{{UPSTREAM_HOST}}:{{UPSTREAM_PORT}};\n"
            "    proxy_set_header Host $host;\n"
            "    proxy_set_header X-Real-IP $remote_addr;\n"
            "    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
            "}"
        ),
        "tags": ["nginx", "反向代理"],
        "pinned": False,
    },
]


class SnippetCreateRequest(BaseModel):
    title: str = ""
    language: str = ""
    code: str = ""
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    pinned: bool = False


class SnippetUpdateRequest(BaseModel):
    title: str | None = None
    language: str | None = None
    code: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    pinned: bool | None = None


class SnippetToRecordRequest(BaseModel):
    variables: dict[str, str] = Field(default_factory=dict)
    project_id: str | None = None


class SnippetBatchRequest(BaseModel):
    action: Literal["pin", "unpin", "delete", "export_record"]
    snippet_ids: list[str] = Field(..., min_length=1)


def _snippets_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "snippets.json"


def _load_snippets(ctx: PluginContext) -> list[dict[str, Any]]:
    path = _snippets_path(ctx)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []
    except Exception:
        return []


def _save_snippets(ctx: PluginContext, items: list[dict[str, Any]]) -> None:
    atomic_write_text(_snippets_path(ctx), json.dumps(items, ensure_ascii=False, indent=2))


def _normalize_language(lang: str | None, fallback: str) -> str:
    val = (lang or "").strip().lower() or fallback
    return val if val in SUPPORTED_LANGUAGES else "other"


def _clean_tags(raw_tags: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for tag in raw_tags:
        val = str(tag).strip().lstrip("#")
        if val and val not in seen:
            seen.add(val)
            cleaned.append(val)
    return cleaned


def _find_snippet(items: list[dict[str, Any]], snippet_id: str) -> tuple[int, dict[str, Any]]:
    for idx, item in enumerate(items):
        if item.get("snippet_id") == snippet_id:
            return idx, item
    raise AppError("E-2001", "代码片段不存在", status_code=404, detail=snippet_id)


def _sort_snippets(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        items,
        key=lambda x: (
            1 if x.get("pinned") else 0,
            int(x.get("use_count") or 0),
            str(x.get("updated_at") or ""),
        ),
        reverse=True,
    )


def _render_variables(code: str, variables: dict[str, str]) -> str:
    if not variables:
        return code

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1)
        val = variables.get(name)
        return val if val is not None and val != "" else match.group(0)

    return _VAR_PATTERN.sub(_replace, code)


def register(ctx: PluginContext) -> None:
    """Register snippet-vault plugin endpoints."""
    router = ctx.create_router()

    @router.get("/snippets")
    def list_snippets(
        q: str = Query(default=""),
        lang: str = Query(default=""),
        pinned_only: bool = Query(default=False),
    ) -> dict[str, Any]:
        all_items = _load_snippets(ctx)
        keyword = q.strip().lower()
        lang_filter = lang.strip().lower()

        filtered: list[dict[str, Any]] = []
        for item in all_items:
            if pinned_only and not bool(item.get("pinned")):
                continue
            if lang_filter and lang_filter != "all":
                if str(item.get("language") or "").lower() != lang_filter:
                    continue
            if keyword:
                haystack = "\n".join(
                    [
                        str(item.get("title") or ""),
                        str(item.get("description") or ""),
                        str(item.get("code") or ""),
                        " ".join(str(t) for t in (item.get("tags") or [])),
                    ]
                ).lower()
                if keyword not in haystack:
                    continue
            filtered.append(item)

        sorted_items = _sort_snippets(filtered)
        default_lang = str(ctx.config.get("default_language", "bash") or "bash")
        return {
            "code": 0,
            "message": "ok",
            "data": {
                "items": sorted_items,
                "total": len(sorted_items),
                "total_all": len(all_items),
                "default_language": default_lang,
                "languages": list(SUPPORTED_LANGUAGES),
            },
        }

    @router.post("/snippets", status_code=201)
    def create_snippet(body: SnippetCreateRequest) -> dict[str, Any]:
        title = body.title.strip()
        code = body.code.strip()
        if not title or not code:
            raise AppError("E-3001", "片段标题和代码内容不能为空", status_code=400)

        default_lang = str(ctx.config.get("default_language", "bash") or "bash")
        ts = now_iso(ctx.settings.tz)
        entry = {
            "snippet_id": str(uuid.uuid4()),
            "title": title,
            "language": _normalize_language(body.language, default_lang),
            "code": body.code.rstrip(),
            "description": body.description.strip(),
            "tags": _clean_tags(body.tags),
            "pinned": bool(body.pinned),
            "use_count": 0,
            "last_used_at": None,
            "created_at": ts,
            "updated_at": ts,
        }

        items = _load_snippets(ctx)
        items.insert(0, entry)
        _save_snippets(ctx, items)

        return {"code": 0, "message": "片段已创建", "data": entry}

    @router.post("/snippets/seed-presets")
    def seed_presets() -> dict[str, Any]:
        items = _load_snippets(ctx)
        existing_titles = {str(it.get("title") or "").strip().lower() for it in items}
        default_lang = str(ctx.config.get("default_language", "bash") or "bash")
        ts = now_iso(ctx.settings.tz)

        added_items: list[dict[str, Any]] = []
        for preset in STARTER_PRESETS:
            title_key = preset["title"].strip().lower()
            if title_key in existing_titles:
                continue
            entry = {
                "snippet_id": str(uuid.uuid4()),
                "title": preset["title"],
                "language": _normalize_language(preset["language"], default_lang),
                "code": preset["code"],
                "description": preset["description"],
                "tags": _clean_tags(preset["tags"]),
                "pinned": bool(preset.get("pinned", False)),
                "use_count": 0,
                "last_used_at": None,
                "created_at": ts,
                "updated_at": ts,
            }
            items.append(entry)
            added_items.append(entry)
            existing_titles.add(title_key)

        if added_items:
            _save_snippets(ctx, items)

        return {
            "code": 0,
            "message": f"已导入 {len(added_items)} 个实用示例" if added_items else "示例片段已全部存在",
            "data": {
                "added": len(added_items),
                "total": len(items),
                "items": added_items,
            },
        }

    @router.put("/snippets/{snippet_id}")
    def update_snippet(snippet_id: str, body: SnippetUpdateRequest) -> dict[str, Any]:
        items = _load_snippets(ctx)
        idx, existing = _find_snippet(items, snippet_id)

        new_title = body.title.strip() if body.title is not None else str(existing.get("title") or "")
        new_code = body.code.rstrip() if body.code is not None else str(existing.get("code") or "")
        if not new_title.strip() or not new_code.strip():
            raise AppError("E-3001", "片段标题和代码内容不能为空", status_code=400)

        default_lang = str(ctx.config.get("default_language", "bash") or "bash")
        updated = {
            **existing,
            "title": new_title,
            "language": (
                _normalize_language(body.language, default_lang)
                if body.language is not None
                else existing.get("language", default_lang)
            ),
            "code": new_code,
            "description": (
                body.description.strip()
                if body.description is not None
                else str(existing.get("description") or "")
            ),
            "tags": _clean_tags(body.tags) if body.tags is not None else list(existing.get("tags") or []),
            "pinned": bool(body.pinned) if body.pinned is not None else bool(existing.get("pinned", False)),
            "updated_at": now_iso(ctx.settings.tz),
        }
        items[idx] = updated
        _save_snippets(ctx, items)

        return {"code": 0, "message": "片段已更新", "data": updated}

    @router.delete("/snippets/{snippet_id}")
    def delete_snippet(snippet_id: str) -> dict[str, Any]:
        items = _load_snippets(ctx)
        idx, _ = _find_snippet(items, snippet_id)
        items.pop(idx)
        _save_snippets(ctx, items)
        return {
            "code": 0,
            "message": "片段已删除",
            "data": {"snippet_id": snippet_id, "deleted": True},
        }

    @router.post("/snippets/{snippet_id}/use")
    def record_snippet_use(snippet_id: str) -> dict[str, Any]:
        items = _load_snippets(ctx)
        idx, existing = _find_snippet(items, snippet_id)
        updated = {
            **existing,
            "use_count": int(existing.get("use_count") or 0) + 1,
            "last_used_at": now_iso(ctx.settings.tz),
        }
        items[idx] = updated
        _save_snippets(ctx, items)
        return {"code": 0, "message": "ok", "data": updated}

    @router.post("/snippets/{snippet_id}/to-record")
    def save_snippet_to_record(
        snippet_id: str,
        body: SnippetToRecordRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        items = _load_snippets(ctx)
        _, snippet = _find_snippet(items, snippet_id)
        req = body or SnippetToRecordRequest()

        lang = str(snippet.get("language") or "bash")
        title = str(snippet.get("title") or "代码片段")
        description = str(snippet.get("description") or "").strip()
        rendered_code = _render_variables(str(snippet.get("code") or ""), req.variables)

        sections: list[str] = []
        if description:
            sections.append(description)
        sections.append(f"```{lang}\n{rendered_code}\n```")

        tags = _clean_tags([*(snippet.get("tags") or []), lang])
        created = ctx.records.create_record(
            RecordCreate(
                title=f"[{lang}] {title}",
                content="\n\n".join(sections),
                type="snippet",
                project_id=req.project_id.strip() if req.project_id and req.project_id.strip() else None,
                tags=tags,
                source="manual",
            )
        )

        return {
            "code": 0,
            "message": "已存为工作记录",
            "data": {
                "snippet_id": snippet_id,
                "record_id": created["id"],
                "record_href": f"#/notes/{created['id']}",
            },
        }

    @router.post("/snippets/batch")
    def batch_snippets(body: SnippetBatchRequest) -> dict[str, Any]:
        id_set = {x.strip() for x in body.snippet_ids if str(x).strip()}
        if not id_set:
            raise AppError("E-3001", "请选择至少一个代码片段", status_code=400)
        items = _load_snippets(ctx)
        ts = now_iso(ctx.settings.tz)
        affected = 0
        if body.action in ("pin", "unpin"):
            val = body.action == "pin"
            for it in items:
                if it.get("snippet_id") in id_set:
                    it["pinned"] = val
                    it["updated_at"] = ts
                    affected += 1
            if affected > 0:
                _save_snippets(ctx, items)
        elif body.action == "delete":
            before = len(items)
            items = [it for it in items if it.get("snippet_id") not in id_set]
            affected = before - len(items)
            if affected > 0:
                _save_snippets(ctx, items)
        elif body.action == "export_record":
            for it in items:
                if it.get("snippet_id") not in id_set:
                    continue
                lang = str(it.get("language") or "bash")
                title = str(it.get("title") or "代码片段")
                desc = str(it.get("description") or "").strip()
                secs = ([desc] if desc else []) + [f"```{lang}\n{it.get('code') or ''}\n```"]
                ctx.records.create_record(
                    RecordCreate(
                        title=f"[{lang}] {title}",
                        content="\n\n".join(secs),
                        type="snippet",
                        tags=_clean_tags([*(it.get("tags") or []), lang]),
                        source="manual",
                    )
                )
                affected += 1
        return {"code": 0, "message": f"已批量处理 {affected} 个片段", "data": {"action": body.action, "affected": affected}}

    ctx.include_router(router)
