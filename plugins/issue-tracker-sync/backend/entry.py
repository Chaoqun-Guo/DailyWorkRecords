"""Issue Tracker Sync plugin backend: SSRF-safe GitHub/Gitea/GitLab Issues bidirectional sync."""

from __future__ import annotations

import ipaddress
import json
import threading
import urllib.parse
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.common import ok_response
from app.schemas.problem import ProblemCreate
from app.schemas.task import TaskCreate, TaskPriority, TaskUpdate
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso

_LOCK = threading.RLock()


class FetchIssuesRequest(BaseModel):
    provider: Literal["github", "gitea", "gitlab"] = "github"
    repo: str = Field(..., min_length=2, max_length=160)
    api_base_url: str = Field(default="", max_length=300)
    state: Literal["open", "closed", "all"] = "open"
    project_id: str | None = None


class ImportJsonIssuesRequest(BaseModel):
    repo: str = Field(default="local/demo", max_length=160)
    raw_json: str = Field(..., min_length=2)


class ImportToLocalRequest(BaseModel):
    keys: list[str] = Field(..., min_length=1)
    target: Literal["task", "problem"] = "task"
    project_id: str | None = None


class PushStatusRequest(BaseModel):
    key: str = Field(..., min_length=3)
    target_state: Literal["open", "closed"] = "closed"
    api_base_url: str = Field(default="", max_length=300)


class BatchItemsRequest(BaseModel):
    keys: list[str] = Field(..., min_length=1)
    action: Literal["delete"] = "delete"


def _store_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "issues.json"


def _load_items(ctx: PluginContext) -> list[dict[str, Any]]:
    p = _store_path(ctx)
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:
        return []


def _save_items(ctx: PluginContext, items: list[dict[str, Any]]) -> None:
    atomic_write_text(_store_path(ctx), json.dumps(items, ensure_ascii=False, indent=2))


def _is_forbidden_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified


def _validate_base_url(provider: str, raw_url: str) -> str:
    defaults = {
        "github": "https://api.github.com",
        "gitea": "https://gitea.com",
        "gitlab": "https://gitlab.com",
    }
    url = (raw_url or "").strip() or defaults.get(provider, "https://api.github.com")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise AppError("E-3001", "平台 API 地址必须为合法 http/https URL", status_code=400)
    host = (parsed.hostname or "").strip().lower()
    if not host or host == "localhost" or host.endswith((".local", ".internal")):
        raise AppError("E-4003", "出于安全限制，禁止连接本机或内网仓库地址", status_code=400, detail=host)
    try:
        if _is_forbidden_ip(host):
            raise AppError("E-4003", "出于安全限制，禁止连接内网或保留 IP 地址", status_code=400, detail=host)
    except ValueError:
        pass
    return url.rstrip("/")


def _infer_priority(labels: list[str]) -> TaskPriority:
    joined = " ".join(labels).upper()
    for p in ("P0", "P1", "P2", "P3"):
        if p in joined:
            return p  # type: ignore[return-value]
    if "CRITICAL" in joined or "URGENT" in joined:
        return "P0"
    if "BUG" in joined or "HIGH" in joined:
        return "P1"
    return "P2"


def register(ctx: PluginContext) -> None:
    router = ctx.create_router()

    @router.get("/items")
    def list_items(q: str = "", state: str = "", provider: str = ""):
        items = _load_items(ctx)
        qk = q.strip().lower()
        st = state.strip().lower()
        pv = provider.strip().lower()
        if qk:
            items = [
                it
                for it in items
                if qk in str(it.get("title") or "").lower()
                or qk in str(it.get("ext_key") or "").lower()
                or qk in str(it.get("body") or "").lower()
            ]
        if st:
            items = [it for it in items if str(it.get("remote_state") or "").lower() == st]
        if pv:
            items = [it for it in items if str(it.get("provider") or "").lower() == pv]
        return ok_response({"items": items, "total": len(items), "default_repo": ctx.config.get("default_repo", "")})

    @router.post("/items/batch")
    def batch_items(body: BatchItemsRequest):
        key_set = {k.strip() for k in body.keys if str(k).strip()}
        if not key_set:
            raise AppError("E-3001", "请选择至少一条 Issue", status_code=400)
        with _LOCK:
            items = _load_items(ctx)
            before = len(items)
            items = [it for it in items if it.get("ext_key") not in key_set]
            deleted = before - len(items)
            if deleted > 0:
                _save_items(ctx, items)
        return ok_response({"deleted": deleted})

    @router.delete("/items")
    def clear_items():
        with _LOCK:
            _save_items(ctx, [])
        return ok_response({"cleared": True})

    @router.post("/fetch")
    def fetch_issues(body: FetchIssuesRequest):
        base = _validate_base_url(body.provider, body.api_base_url)
        repo = body.repo.strip().strip("/")
        token = str(ctx.config.get("github_token") or "").strip()
        headers = {"Accept": "application/json", "User-Agent": "DailyWorkRecords-IssueSync"}
        if token:
            headers["Authorization"] = f"Bearer {token}" if body.provider == "github" else f"token {token}"

        if body.provider == "github":
            url = f"{base}/repos/{repo}/issues"
            params: dict[str, Any] = {"state": body.state, "per_page": 30}
        elif body.provider == "gitea":
            url = f"{base}/api/v1/repos/{repo}/issues"
            params = {"state": body.state, "type": "issues", "limit": 30}
        else:
            encoded = urllib.parse.quote(repo, safe="")
            url = f"{base}/api/v4/projects/{encoded}/issues"
            params = {"state": "opened" if body.state == "open" else body.state, "per_page": 30}

        resp = ctx.http.get(url, headers=headers, params=params, timeout=20.0)
        if not 200 <= resp.status_code < 300:
            raise AppError("E-5002", f"远端平台返回错误 ({resp.status_code})", status_code=502, detail=resp.text[:250])
        raw_list = resp.json()
        if not isinstance(raw_list, list):
            raw_list = []

        ts = now_iso(ctx.settings.tz)
        with _LOCK:
            existing_map = {it["ext_key"]: it for it in _load_items(ctx) if it.get("ext_key")}
            for raw in raw_list:
                if not isinstance(raw, dict) or raw.get("pull_request"):
                    continue
                num = raw.get("number") or raw.get("iid")
                if num is None:
                    continue
                ext_key = f"{body.provider}:{repo}#{num}"
                raw_labels = raw.get("labels") or []
                labels = [
                    str(lb.get("name") if isinstance(lb, dict) else lb).strip()
                    for lb in raw_labels
                    if (lb.get("name") if isinstance(lb, dict) else lb)
                ]
                prev = existing_map.get(ext_key, {})
                existing_map[ext_key] = {
                    "ext_key": ext_key,
                    "provider": body.provider,
                    "repo": repo,
                    "number": int(num),
                    "api_base_url": base,
                    "title": str(raw.get("title") or "").strip(),
                    "body": str(raw.get("body") or raw.get("description") or "").strip(),
                    "remote_state": str(raw.get("state") or "open"),
                    "html_url": str(raw.get("html_url") or raw.get("web_url") or ""),
                    "labels": labels,
                    "entity_type": prev.get("entity_type"),
                    "entity_id": prev.get("entity_id"),
                    "synced_at": ts,
                }
            merged = list(existing_map.values())
            merged.sort(key=lambda x: str(x.get("synced_at") or ""), reverse=True)
            _save_items(ctx, merged)

        return ok_response({"items": merged, "fetched": len(raw_list)})

    @router.post("/import-json")
    def import_json_issues(body: ImportJsonIssuesRequest):
        try:
            raw_list = json.loads(body.raw_json)
        except Exception as exc:
            raise AppError("E-3001", f"JSON 格式错误: {exc}", status_code=400) from exc
        if isinstance(raw_list, dict):
            raw_list = raw_list.get("items") or [raw_list]
        if not isinstance(raw_list, list):
            raise AppError("E-3001", "需要 JSON Issue 数组", status_code=400)

        repo = body.repo.strip() or "local/demo"
        ts = now_iso(ctx.settings.tz)
        with _LOCK:
            existing_map = {it["ext_key"]: it for it in _load_items(ctx) if it.get("ext_key")}
            for idx, raw in enumerate(raw_list):
                if not isinstance(raw, dict):
                    continue
                num = int(raw.get("number") or (idx + 1))
                ext_key = f"github:{repo}#{num}"
                prev = existing_map.get(ext_key, {})
                existing_map[ext_key] = {
                    "ext_key": ext_key,
                    "provider": "github",
                    "repo": repo,
                    "number": num,
                    "api_base_url": "https://api.github.com",
                    "title": str(raw.get("title") or f"Issue #{num}"),
                    "body": str(raw.get("body") or ""),
                    "remote_state": str(raw.get("state") or "open"),
                    "html_url": str(raw.get("html_url") or ""),
                    "labels": [str(x) for x in (raw.get("labels") or [])],
                    "entity_type": prev.get("entity_type"),
                    "entity_id": prev.get("entity_id"),
                    "synced_at": ts,
                }
            merged = list(existing_map.values())
            _save_items(ctx, merged)
        return ok_response({"items": merged, "total": len(merged)})

    @router.post("/import-issues")
    def import_to_local(body: ImportToLocalRequest):
        created_cnt = 0
        updated_cnt = 0
        entity_ids: list[str] = []

        with _LOCK:
            items = _load_items(ctx)
            by_key = {it["ext_key"]: it for it in items}
            for k in body.keys:
                it = by_key.get(k)
                if not it:
                    continue
                desc = f"来源 Issue：{it['ext_key']} {it.get('html_url') or ''}\n\n{it.get('body') or ''}".strip()
                prio = _infer_priority(it.get("labels") or [])

                if body.target == "problem":
                    if it.get("entity_type") == "problem" and it.get("entity_id"):
                        updated_cnt += 1
                        entity_ids.append(it["entity_id"])
                    else:
                        prob = ctx.problems.create_problem(
                            ProblemCreate(
                                title=f"[{it['ext_key']}] {it['title']}",
                                phenomenon=desc,
                                severity="high" if prio in ("P0", "P1") else "medium",
                                project_id=body.project_id or None,
                            )
                        )
                        it["entity_type"] = "problem"
                        it["entity_id"] = prob["id"]
                        created_cnt += 1
                        entity_ids.append(prob["id"])
                else:
                    task_status = "done" if it.get("remote_state") in {"closed"} else "todo"
                    if it.get("entity_type") == "task" and it.get("entity_id"):
                        try:
                            ctx.tasks.update_task(
                                it["entity_id"],
                                TaskUpdate(title=f"[{it['ext_key']}] {it['title']}", description=desc, status=task_status),  # type: ignore[arg-type]
                            )
                            updated_cnt += 1
                            entity_ids.append(it["entity_id"])
                            continue
                        except Exception:
                            pass
                    task = ctx.tasks.create_task(
                        TaskCreate(
                            title=f"[{it['ext_key']}] {it['title']}",
                            description=desc,
                            priority=prio,
                            status=task_status,  # type: ignore[arg-type]
                            project_id=body.project_id or None,
                        )
                    )
                    it["entity_type"] = "task"
                    it["entity_id"] = task["id"]
                    created_cnt += 1
                    entity_ids.append(task["id"])
            _save_items(ctx, items)

        return ok_response({"created": created_cnt, "updated": updated_cnt, "entity_ids": entity_ids})

    @router.post("/push-status")
    def push_status(body: PushStatusRequest):
        with _LOCK:
            items = _load_items(ctx)
            it = next((x for x in items if x.get("ext_key") == body.key), None)
            if not it:
                raise AppError("E-2001", "未找到对应外部 Issue 记录", status_code=404)

            base = _validate_base_url(it["provider"], body.api_base_url or it.get("api_base_url") or "")
            token = str(ctx.config.get("github_token") or "").strip()
            headers = {"Accept": "application/json", "User-Agent": "DailyWorkRecords-IssueSync"}
            if token:
                headers["Authorization"] = f"Bearer {token}"

            if it["provider"] == "github":
                url = f"{base}/repos/{it['repo']}/issues/{it['number']}"
                resp = ctx.http.request("PATCH", url, headers=headers, json={"state": body.target_state}, timeout=20.0)
            elif it["provider"] == "gitea":
                url = f"{base}/api/v1/repos/{it['repo']}/issues/{it['number']}"
                resp = ctx.http.request("PATCH", url, headers=headers, json={"state": body.target_state}, timeout=20.0)
            else:
                encoded = urllib.parse.quote(it["repo"], safe="")
                url = f"{base}/api/v4/projects/{encoded}/issues/{it['number']}"
                ev = "close" if body.target_state == "closed" else "reopen"
                resp = ctx.http.request("PUT", url, headers=headers, json={"state_event": ev}, timeout=20.0)

            if not 200 <= resp.status_code < 300:
                raise AppError("E-5002", f"回写远端状态失败 ({resp.status_code})", status_code=502, detail=resp.text[:250])

            it["remote_state"] = body.target_state
            it["synced_at"] = now_iso(ctx.settings.tz)
            _save_items(ctx, items)
            return ok_response(it)

    ctx.include_router(router)
