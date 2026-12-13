"""Private Vault plugin backend: zero-knowledge opaque ciphertext storage (no plaintext, no FTS5/RAG indexing)."""

from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from typing import Any

from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.common import ok_response
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso

_LOCK = threading.RLock()


class KdfParams(BaseModel):
    alg: str = Field(default="PBKDF2-SHA256", min_length=3, max_length=40)
    iterations: int = Field(default=200000, ge=10000, le=2_000_000)
    salt_b64: str = Field(..., min_length=8, max_length=256)


class CipherBlob(BaseModel):
    iv_b64: str = Field(..., min_length=8, max_length=256)
    ciphertext_b64: str = Field(..., min_length=8, max_length=5_000_000)


class VaultInitRequest(BaseModel):
    kdf: KdfParams
    verifier: CipherBlob


class EncryptedNotePayload(BaseModel):
    iv_b64: str = Field(..., min_length=8, max_length=256)
    ciphertext_b64: str = Field(..., min_length=8, max_length=5_000_000)


class RekeyNoteEntry(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    iv_b64: str = Field(..., min_length=8, max_length=256)
    ciphertext_b64: str = Field(..., min_length=8, max_length=5_000_000)


class VaultRekeyRequest(BaseModel):
    kdf: KdfParams
    verifier: CipherBlob
    notes: list[RekeyNoteEntry] = Field(default_factory=list)


class NoteBatchRequest(BaseModel):
    ids: list[str] = Field(..., min_length=1)
    action: str = Field(default="delete")


def _vault_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "vault.json"


def _empty_vault() -> dict[str, Any]:
    return {"initialized": False, "kdf": None, "verifier": None, "notes": []}


def _load_vault(ctx: PluginContext) -> dict[str, Any]:
    p = _vault_path(ctx)
    if not p.is_file():
        return _empty_vault()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _empty_vault()
        return {
            "initialized": bool(raw.get("initialized")),
            "kdf": raw.get("kdf"),
            "verifier": raw.get("verifier"),
            "notes": raw.get("notes") if isinstance(raw.get("notes"), list) else [],
        }
    except Exception:
        return _empty_vault()


def _save_vault(ctx: PluginContext, data: dict[str, Any]) -> None:
    atomic_write_text(_vault_path(ctx), json.dumps(data, ensure_ascii=False, indent=2))


def register(ctx: PluginContext) -> None:
    router = ctx.create_router()

    @router.get("/vault/status")
    def vault_status():
        v = _load_vault(ctx)
        return ok_response(
            {
                "initialized": v["initialized"],
                "kdf": v["kdf"],
                "verifier": v["verifier"],
                "note_count": len(v["notes"]),
                "auto_lock_minutes": int(ctx.config.get("auto_lock_minutes", 15) or 0),
            }
        )

    @router.post("/vault/init")
    def vault_init(body: VaultInitRequest):
        with _LOCK:
            v = _load_vault(ctx)
            if v["initialized"]:
                raise AppError("E-2002", "私密保险箱已初始化，如需更换主密码请使用换密功能", status_code=409)
            data = {
                "initialized": True,
                "kdf": body.kdf.model_dump(),
                "verifier": body.verifier.model_dump(),
                "notes": [],
            }
            _save_vault(ctx, data)
        return ok_response({"initialized": True, "note_count": 0})

    @router.get("/vault/notes")
    def list_notes():
        v = _load_vault(ctx)
        if not v["initialized"]:
            return ok_response({"items": [], "total": 0})
        return ok_response({"items": v["notes"], "total": len(v["notes"])})

    @router.post("/vault/notes")
    def create_note(body: EncryptedNotePayload):
        ts = now_iso(ctx.settings.tz)
        with _LOCK:
            v = _load_vault(ctx)
            if not v["initialized"]:
                raise AppError("E-3001", "请先初始化保险箱主密码", status_code=400)
            note = {
                "id": str(uuid.uuid4())[:12],
                "iv_b64": body.iv_b64,
                "ciphertext_b64": body.ciphertext_b64,
                "created_at": ts,
                "updated_at": ts,
            }
            v["notes"].insert(0, note)
            _save_vault(ctx, v)
        return ok_response(note)

    @router.put("/vault/notes/{nid}")
    def update_note(nid: str, body: EncryptedNotePayload):
        ts = now_iso(ctx.settings.tz)
        with _LOCK:
            v = _load_vault(ctx)
            note = next((n for n in v["notes"] if n["id"] == nid), None)
            if not note:
                raise AppError("E-2001", "密文条目不存在", status_code=404)
            note["iv_b64"] = body.iv_b64
            note["ciphertext_b64"] = body.ciphertext_b64
            note["updated_at"] = ts
            _save_vault(ctx, v)
            return ok_response(note)

    @router.post("/vault/notes/batch")
    def batch_notes(body: NoteBatchRequest):
        id_set = {x.strip() for x in body.ids if str(x).strip()}
        if not id_set:
            raise AppError("E-3001", "请选择至少一条密文条目", status_code=400)
        with _LOCK:
            v = _load_vault(ctx)
            before = len(v["notes"])
            v["notes"] = [n for n in v["notes"] if n["id"] not in id_set]
            deleted = before - len(v["notes"])
            if deleted > 0:
                _save_vault(ctx, v)
        return ok_response({"deleted": deleted})

    @router.delete("/vault/notes/{nid}")
    def delete_note(nid: str):
        with _LOCK:
            v = _load_vault(ctx)
            before = len(v["notes"])
            v["notes"] = [n for n in v["notes"] if n["id"] != nid]
            if len(v["notes"]) == before:
                raise AppError("E-2001", "密文条目不存在", status_code=404)
            _save_vault(ctx, v)
        return ok_response({"deleted": nid})

    @router.post("/vault/rekey")
    def rekey_vault(body: VaultRekeyRequest):
        ts = now_iso(ctx.settings.tz)
        with _LOCK:
            v = _load_vault(ctx)
            if not v["initialized"]:
                raise AppError("E-3001", "保险箱尚未初始化", status_code=400)
            existing_map = {n["id"]: n for n in v["notes"]}
            rekey_map = {n.id: n for n in body.notes}
            if set(existing_map.keys()) != set(rekey_map.keys()):
                raise AppError("E-3001", "换密提交条目集合与当前保险箱不一致", status_code=400)
            updated_notes = []
            for n in v["notes"]:
                rk = rekey_map[n["id"]]
                updated_notes.append(
                    {
                        "id": n["id"],
                        "iv_b64": rk.iv_b64,
                        "ciphertext_b64": rk.ciphertext_b64,
                        "created_at": n["created_at"],
                        "updated_at": ts,
                    }
                )
            v["kdf"] = body.kdf.model_dump()
            v["verifier"] = body.verifier.model_dump()
            v["notes"] = updated_notes
            _save_vault(ctx, v)
        return ok_response({"rekeyed": len(updated_notes)})

    @router.get("/vault/export")
    def export_encrypted_backup():
        v = _load_vault(ctx)
        return JSONResponse(
            content=v,
            headers={"Content-Disposition": 'attachment; filename="private_vault_encrypted.json"'},
        )

    @router.delete("/vault/reset")
    def reset_vault():
        with _LOCK:
            p = _vault_path(ctx)
            if p.is_file():
                p.unlink()
        return ok_response({"reset": True})

    ctx.include_router(router)
