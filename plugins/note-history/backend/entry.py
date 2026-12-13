"""Note History & Line-Diff plugin backend: unified snapshots, difflib diff, and safe restore."""

from __future__ import annotations

import difflib
import json
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import Query
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.common import ok_response
from app.schemas.knowledge import KnowledgeUpdate
from app.schemas.record import RecordUpdate
from app.utils.file_utils import atomic_write_text, safe_join
from app.utils.time_utils import now_iso

_LOCK = threading.RLock()
_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9_-]+")


class SnapshotCreateRequest(BaseModel):
    note: str = Field(default="手工快照", max_length=160)


class DiffRequest(BaseModel):
    entity_type: Literal["record", "knowledge"]
    entity_id: str = Field(..., min_length=1)
    left_version: str = Field(..., min_length=1)
    right_version: str = Field(default="current", min_length=1)


class RestoreRequest(BaseModel):
    entity_type: Literal["record", "knowledge"]
    entity_id: str = Field(..., min_length=1)
    version_id: str = Field(..., min_length=1)


class SnapshotBatchRequest(BaseModel):
    ids: list[str] = Field(default_factory=list)
    action: Literal["delete"] = "delete"
    entity_type: Literal["record", "knowledge"] | None = None
    entity_id: str | None = None


def _snapshots_dir(ctx: PluginContext) -> Path:
    d = ctx.data_dir / "snapshots"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _snap_file(ctx: PluginContext, entity_type: str, entity_id: str) -> Path:
    clean_id = _SAFE_ID_RE.sub("_", entity_id)[:80] or "doc"
    return safe_join(_snapshots_dir(ctx), f"{entity_type}_{clean_id}.json")


def _load_plugin_snaps(ctx: PluginContext, entity_type: str, entity_id: str) -> list[dict[str, Any]]:
    p = _snap_file(ctx, entity_type, entity_id)
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:
        return []


def _save_plugin_snaps(ctx: PluginContext, entity_type: str, entity_id: str, items: list[dict[str, Any]]) -> None:
    try:
        limit = max(5, min(100, int(ctx.config.get("max_snapshots_per_doc", 30) or 30)))
    except (TypeError, ValueError):
        limit = 30
    atomic_write_text(_snap_file(ctx, entity_type, entity_id), json.dumps(items[:limit], ensure_ascii=False, indent=2))


def _get_current_entity(ctx: PluginContext, entity_type: str, entity_id: str) -> dict[str, Any]:
    if entity_type == "record":
        doc = ctx.records.get_record(entity_id)
        return {"title": doc.get("title") or "(无标题记录)", "content": doc.get("content") or "", "updated_at": doc.get("updated_at") or ""}
    doc = ctx.knowledge.get_article(entity_id)
    return {"title": doc.get("title") or "(无标题文章)", "content": doc.get("content") or "", "updated_at": doc.get("updated_at") or ""}


def _list_all_versions(ctx: PluginContext, entity_type: str, entity_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    cur = _get_current_entity(ctx, entity_type, entity_id)
    out: list[dict[str, Any]] = []

    if entity_type == "record":
        try:
            native_vers = ctx.records.get_versions(entity_id)
            for v in native_vers:
                vnum = v.get("version_number")
                out.append(
                    {
                        "version_id": f"native:{vnum}",
                        "source": "native",
                        "version_number": vnum,
                        "label": f"原生版本 v{vnum}",
                        "note": v.get("change_summary") or "更新前快照",
                        "title": v.get("title") or cur["title"],
                        "content": v.get("content") or "",
                        "created_at": v.get("created_at") or "",
                    }
                )
        except Exception:
            pass

    for s in _load_plugin_snaps(ctx, entity_type, entity_id):
        out.append(
            {
                "version_id": f"snap:{s['id']}",
                "source": "snapshot",
                "version_number": None,
                "label": f"快照 · {s.get('note') or '手工快照'}",
                "note": s.get("note") or "",
                "title": s.get("title") or cur["title"],
                "content": s.get("content") or "",
                "created_at": s.get("created_at") or "",
            }
        )

    out.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    return cur, out


def _resolve_version_content(
    cur: dict[str, Any], versions: list[dict[str, Any]], version_id: str
) -> dict[str, Any]:
    if version_id == "current":
        return {"version_id": "current", "label": "当前最新版本", "title": cur["title"], "content": cur["content"]}
    found = next((v for v in versions if v["version_id"] == version_id), None)
    if not found:
        raise AppError("E-2001", f"未找到历史版本: {version_id}", status_code=404)
    return found


def _compute_line_diff(left_text: str, right_text: str) -> dict[str, Any]:
    left_lines = (left_text or "").splitlines()
    right_lines = (right_text or "").splitlines()
    sm = difflib.SequenceMatcher(None, left_lines, right_lines)
    lines: list[dict[str, Any]] = []
    added = 0
    deleted = 0
    unchanged = 0

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                unchanged += 1
                lines.append(
                    {
                        "kind": "equal",
                        "left_line": i1 + k + 1,
                        "right_line": j1 + k + 1,
                        "left_text": left_lines[i1 + k],
                        "right_text": right_lines[j1 + k],
                    }
                )
        elif tag == "delete":
            for i in range(i1, i2):
                deleted += 1
                lines.append(
                    {
                        "kind": "delete",
                        "left_line": i + 1,
                        "right_line": None,
                        "left_text": left_lines[i],
                        "right_text": "",
                    }
                )
        elif tag == "insert":
            for j in range(j1, j2):
                added += 1
                lines.append(
                    {
                        "kind": "insert",
                        "left_line": None,
                        "right_line": j + 1,
                        "left_text": "",
                        "right_text": right_lines[j],
                    }
                )
        else:  # replace
            for i in range(i1, i2):
                deleted += 1
                lines.append(
                    {
                        "kind": "delete",
                        "left_line": i + 1,
                        "right_line": None,
                        "left_text": left_lines[i],
                        "right_text": "",
                    }
                )
            for j in range(j1, j2):
                added += 1
                lines.append(
                    {
                        "kind": "insert",
                        "left_line": None,
                        "right_line": j + 1,
                        "left_text": "",
                        "right_text": right_lines[j],
                    }
                )

    return {"lines": lines, "stats": {"added": added, "deleted": deleted, "unchanged": unchanged}}


def register(ctx: PluginContext) -> None:
    router = ctx.create_router()

    @router.get("/entities")
    def list_entities(q: str = Query(default=""), entity_type: str = Query(default="")):
        items: list[dict[str, Any]] = []
        kw = q.strip().lower()
        if entity_type in {"", "record"}:
            recs, _ = ctx.records.list_records(q=kw or None, page=1, page_size=25)
            for r in recs:
                items.append(
                    {
                        "entity_type": "record",
                        "id": r["id"],
                        "title": r.get("title") or "(无标题记录)",
                        "updated_at": r.get("updated_at") or "",
                    }
                )
        if entity_type in {"", "knowledge"}:
            kbs, _ = ctx.knowledge.list_articles(q=kw or None, page=1, page_size=25)
            for k in kbs:
                items.append(
                    {
                        "entity_type": "knowledge",
                        "id": k["id"],
                        "title": k.get("title") or "(无标题文章)",
                        "updated_at": k.get("updated_at") or "",
                    }
                )
        items.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
        return ok_response({"items": items[:40]})

    @router.post("/snapshots/batch")
    def batch_delete_snapshots(body: SnapshotBatchRequest):
        raw_ids = [str(i).strip() for i in body.ids if str(i).strip()]
        target_ids = {i[5:] if i.startswith("snap:") else i for i in raw_ids}
        if not target_ids:
            return ok_response({"deleted": 0, "ids": []})

        deleted_ids: list[str] = []
        with _LOCK:
            if body.entity_type and body.entity_id:
                files = [_snap_file(ctx, body.entity_type, body.entity_id)]
            else:
                files = sorted(_snapshots_dir(ctx).glob("*.json"))

            for p in files:
                if not p.is_file():
                    continue
                try:
                    raw = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(raw, list):
                    continue
                kept: list[dict[str, Any]] = []
                changed = False
                for item in raw:
                    sid = str(item.get("id") or "")
                    if sid and sid in target_ids:
                        deleted_ids.append(sid)
                        changed = True
                    else:
                        kept.append(item)
                if changed:
                    atomic_write_text(p, json.dumps(kept, ensure_ascii=False, indent=2))

        return ok_response({"deleted": len(deleted_ids), "ids": deleted_ids})

    @router.delete("/snapshots/{sid}")
    def delete_snapshot(sid: str):
        if sid.startswith("native:"):
            raise AppError("E-3001", "原生工作记录版本不可删除，仅支持删除手工/自动快照", status_code=400)
        clean_sid = sid[5:] if sid.startswith("snap:") else sid
        if not clean_sid:
            raise AppError("E-3001", "快照 ID 不能为空", status_code=400)

        with _LOCK:
            for p in sorted(_snapshots_dir(ctx).glob("*.json")):
                try:
                    raw = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(raw, list):
                    continue
                kept = [item for item in raw if str(item.get("id") or "") != clean_sid]
                if len(kept) != len(raw):
                    atomic_write_text(p, json.dumps(kept, ensure_ascii=False, indent=2))
                    return ok_response({"deleted": True, "id": clean_sid})

        raise AppError("E-2001", f"未找到指定快照: {sid}", status_code=404)

    @router.get("/snapshots/{entity_type}/{entity_id}")
    def list_snapshots(
        entity_type: Literal["record", "knowledge"],
        entity_id: str,
        q: str = Query(default=""),
    ):
        cur, vers = _list_all_versions(ctx, entity_type, entity_id)
        kw = q.strip().lower()
        if kw:
            vers = [
                v
                for v in vers
                if kw in str(v.get("label") or "").lower()
                or kw in str(v.get("note") or "").lower()
                or kw in str(v.get("title") or "").lower()
                or kw in str(v.get("version_id") or "").lower()
            ]
        return ok_response({"current": cur, "items": vers, "total": len(vers)})

    @router.post("/snapshots/{entity_type}/{entity_id}")
    def create_snapshot(entity_type: Literal["record", "knowledge"], entity_id: str, body: SnapshotCreateRequest):
        cur = _get_current_entity(ctx, entity_type, entity_id)
        ts = now_iso(ctx.settings.tz)
        snap = {
            "id": str(uuid.uuid4())[:10],
            "note": body.note.strip() or "手工快照",
            "title": cur["title"],
            "content": cur["content"],
            "created_at": ts,
        }
        with _LOCK:
            snaps = _load_plugin_snaps(ctx, entity_type, entity_id)
            snaps.insert(0, snap)
            _save_plugin_snaps(ctx, entity_type, entity_id, snaps)
        return ok_response({"version_id": f"snap:{snap['id']}", **snap})

    @router.post("/diff")
    def diff_versions(body: DiffRequest):
        cur, vers = _list_all_versions(ctx, body.entity_type, body.entity_id)
        left = _resolve_version_content(cur, vers, body.left_version)
        right = _resolve_version_content(cur, vers, body.right_version)
        diff = _compute_line_diff(left.get("content") or "", right.get("content") or "")
        return ok_response(
            {
                "left": {"version_id": left["version_id"], "label": left["label"], "title": left["title"]},
                "right": {"version_id": right["version_id"], "label": right["label"], "title": right["title"]},
                **diff,
            }
        )

    @router.post("/rollback")
    def rollback_version(body: RestoreRequest):
        cur, vers = _list_all_versions(ctx, body.entity_type, body.entity_id)
        target = _resolve_version_content(cur, vers, body.version_id)

        # Save safety backup snapshot before restoring plugin snapshot on knowledge/record
        ts = now_iso(ctx.settings.tz)
        with _LOCK:
            snaps = _load_plugin_snaps(ctx, body.entity_type, body.entity_id)
            snaps.insert(
                0,
                {
                    "id": str(uuid.uuid4())[:10],
                    "note": f"回滚至 {target['label']} 前自动备份",
                    "title": cur["title"],
                    "content": cur["content"],
                    "created_at": ts,
                },
            )
            _save_plugin_snaps(ctx, body.entity_type, body.entity_id, snaps)

        if body.entity_type == "record":
            if target.get("source") == "native" and target.get("version_number") is not None:
                updated = ctx.records.rollback_version(body.entity_id, int(target["version_number"]))
            else:
                updated = ctx.records.update_record(
                    body.entity_id,
                    RecordUpdate(title=target["title"], content=target["content"]),
                )
            return ok_response({"restored": body.version_id, "entity_type": "record", "entity_id": updated["id"]})

        updated = ctx.knowledge.update_article(
            body.entity_id,
            KnowledgeUpdate(title=target["title"], content=target["content"]),
        )
        return ok_response({"restored": body.version_id, "entity_type": "knowledge", "entity_id": updated["id"]})

    ctx.include_router(router)
