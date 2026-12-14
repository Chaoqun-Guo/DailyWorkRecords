"""Crash-safe deletion of one attachment, its binding and its SQLite metadata."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
import uuid
from pathlib import Path
from typing import Any

import yaml

from app.config import Settings, assert_safe_workspace_target
from app.database import Database
from app.exceptions import AppError
from app.repositories.attachment_repo import AttachmentRepo
from app.services.sync_service import SyncService
from app.utils.file_utils import atomic_write_json, atomic_write_text, fsync_dir, safe_join
from app.utils.markdown_utils import parse_markdown

logger = logging.getLogger("worklog.services.attachment_tx")
Journal = dict[str, Any]


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("附件事务证据不一致")


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _exists(path: Path) -> bool:
    # Only ENOENT proves absence. Never follow links or treat permission errors as deletion.
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    return True


def _file_hash(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _unbind(raw: str, row: dict) -> str:
    """Change just the YAML sequence. Preserve the body, comments elsewhere and CRLF."""
    if row["record_id"] is None:
        _require(raw == "")
        return raw
    meta, body = parse_markdown(raw)
    _require(meta.get("id") == row["record_id"])
    att_id = row["id"]
    if f"/api/v1/attachments/{att_id}" in body:
        raise AppError("E-4007", "请先移除笔记正文中的附件引用", status_code=409)
    ids = meta.get("attachments") or []
    _require(isinstance(ids, list) and all(isinstance(i, str) for i in ids))
    if att_id not in ids:
        return raw  # upload(record_id=...) can precede a frontmatter update

    remaining = [i for i in ids if i != att_id]
    header = re.split(r"(?m)^---\r?$", raw, maxsplit=2)[1]
    doc = yaml.compose(header, Loader=yaml.SafeLoader)
    (sequence,) = [v for k, v in doc.value if k.value == "attachments"]
    start, end = 3 + sequence.start_mark.index, 3 + sequence.end_mark.index
    replacement = json.dumps(remaining, ensure_ascii=False)
    if not sequence.flow_style:
        replacement = "  " + replacement + ("\r\n" if raw.startswith("---\r\n") else "\n")
    updated = raw[:start] + replacement + raw[end:]
    _require(parse_markdown(updated) == ({**meta, "attachments": remaining}, body))
    return updated


class AttachmentTxService:
    """L0 → L2 (also serializes record mutations) → L4. Recovery runs before writers."""

    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings
        self.root = settings.root_path
        self.directory = settings.data_path / "attachment_tx"
        self.gate = db.maintenance_gate

    def _freeze(self) -> None:
        self.gate.freeze()
        logger.critical("Attachment deletion requires manual recovery")
        directory = self.settings.data_path / "import_tx"
        path = directory / "RECOVERY_REQUIRED.lock"
        _require(not directory.is_symlink())
        directory.mkdir(mode=0o700, exist_ok=True)
        fsync_dir(directory.parent)
        if not os.path.lexists(path):
            atomic_write_json(path, {"operation": "attachment.delete",
                                     "state": "FAILED_NEEDS_MANUAL_RECOVERY",
                                     "reason": "附件事务证据不足，请人工核验文件、笔记及原数据库"})

    def _pending(self) -> Path | None:
        _require(not self.directory.is_symlink())
        files = []
        if not os.path.lexists(self.directory):
            return None
        for path in self.directory.iterdir():
            # Temporary JSON files are never authoritative, even on a first-write crash.
            if re.fullmatch(r"\.[0-9a-f]{32}\.json\.tmp\.\d+\.[0-9a-f]{8}", path.name):
                continue
            _require(bool(re.fullmatch(r"[0-9a-f]{32}\.json", path.name)) and _exists(path))
            files.append(path)
        _require(len(files) <= 1)
        return files[0] if files else None

    def _persist(self, tx: Journal, state: str) -> None:
        record = {**tx, "state": state}
        digest = _hash(json.dumps(record, sort_keys=True))
        atomic_write_json(self.directory / (tx["tx_id"] + ".json"), {**record, "digest": digest})
        tx["state"] = state

    def _file(self, rel: str) -> Path:
        path = safe_join(self.root, rel)
        _require(path == self.root / rel and path.relative_to(self.root).as_posix() == rel)
        return path

    def _paths(self, row: dict, conn) -> tuple[Path, Path, Path | None]:
        orig = self._file(row["file_path"])
        _require(orig.is_relative_to(self.root / "attachments") and orig.name == row["stored_name"]
                 and orig.stem == row["id"] and not orig.name.startswith("."))
        temp = orig.with_name(f".deleting-{row['id']}.tmp")
        _require(conn.execute("SELECT 1 FROM attachments WHERE id != ? AND file_path IN (?, ?)",
                              (row["id"], row["file_path"], temp.relative_to(self.root).as_posix())).fetchone() is None)
        md = None
        if row["record_id"] is not None:
            record = conn.execute("SELECT file_path FROM records WHERE id=?", (row["record_id"],)).fetchone()
            _require(record is not None)
            md = self._file(record["file_path"])
            _require(md.suffix == ".md" and _exists(md) and any(
                md.is_relative_to(self.root / folder) for folder in ("inbox", "records", "trash/records")))
        return orig, temp, md

    def _prepare(self, att_id: str) -> Journal:
        with self.db.read_conn() as conn:
            row = AttachmentRepo.get_by_id(conn, att_id)
            if not row:
                raise AppError("E-2001", "附件不存在", status_code=404, detail=att_id)
            orig, temp, md = self._paths(row, conn)
        _require(_exists(orig) and not _exists(temp) and orig.stat().st_size == row["size_bytes"])
        before = md.read_bytes().decode() if md else ""
        after = _unbind(before, row)
        return dict(tx_id=uuid.uuid4().hex, row=row, orig_path=row["file_path"],
                    temp_path=temp.relative_to(self.root).as_posix(), sha256=_file_hash(orig),
                    md_path=md.relative_to(self.root).as_posix() if md else None,
                    md_original_content=before, md_original_sha256=_hash(before),
                    md_updated_content=after, md_updated_sha256=_hash(after))

    def _evidence(self, tx: Journal, conn):
        row = tx["row"]
        actual = AttachmentRepo.get_by_id(conn, row["id"])
        _require(actual is None or actual == row)
        orig, temp, md = self._paths(row, conn)
        _require(orig == self._file(tx["orig_path"]) and temp == self._file(tx["temp_path"])
                 and md == (self._file(tx["md_path"]) if tx["md_path"] is not None else None))
        original, staged = _exists(orig), _exists(temp)
        _require(not (original and staged))
        if original or staged:
            _require(_file_hash(orig if original else temp) == tx["sha256"])
        before, after = tx["md_original_content"], tx["md_updated_content"]
        _require(_hash(before) == tx["md_original_sha256"] and _hash(after) == tx["md_updated_sha256"]
                 and after == _unbind(before, row))
        current = md.read_bytes().decode() if md else ""
        _require(current in (before, after))
        return actual is not None, original, staged, current == before, current == after

    def _reconcile(self, path: Path) -> bool:
        """Read durable state again, including when commit or fsync raised after taking effect."""
        _require(_exists(path))
        tx = json.loads(path.read_bytes())
        digest = tx.pop("digest")
        _require(path.stem == tx["tx_id"] and digest == _hash(json.dumps(tx, sort_keys=True)))
        state = tx["state"]
        with self.db.read_conn() as conn:
            present, original, staged, old, new = self._evidence(tx, conn)
        orig, temp = self._file(tx["orig_path"]), self._file(tx["temp_path"])
        if present:
            # Rollback may itself have been interrupted between the two restorations.
            _require(original or staged)
            if state in ("PREPARED", "FILE_STAGE_INTENT"):
                _require(old)
            elif state in ("FILE_STAGED", "MARKDOWN_UPDATE_INTENT"):
                _require(staged)
            elif state in ("MARKDOWN_UPDATED", "DB_COMMIT_INTENT"):
                _require(staged and new)
            else:
                _require(state == "ROLLBACK_REQUIRED" and (staged or old))
            self._persist(tx, "ROLLBACK_REQUIRED")
            if not old:
                atomic_write_text(self._file(tx["md_path"]), tx["md_original_content"])
            if staged:
                os.replace(temp, orig)
        else:
            _require(state in ("DB_COMMIT_INTENT", "DB_COMMITTED", "COMPLETED") and new and not original)
            if state == "DB_COMMIT_INTENT":
                _require(staged)
                self._persist(tx, "DB_COMMITTED")
            if staged:
                _require(state != "COMPLETED")
                temp.unlink()
        fsync_dir(orig.parent)
        if tx["md_path"]:
            fsync_dir(self._file(tx["md_path"]).parent)
        with self.db.read_conn() as conn:
            exists, original, staged, old, new = self._evidence(tx, conn)
        _require(exists == present and original == present and not staged and (old if present else new))
        if not present:
            self._persist(tx, "COMPLETED")
        path.unlink()
        fsync_dir(self.directory)
        logger.info("Attachment transaction closed", extra={"data": {"tx_id": path.stem, "deleted": not present}})
        return not present

    def delete(self, att_id: str) -> None:
        assert_safe_workspace_target(self.settings, operation="attachment.delete")
        with (self.gate.writer_guard("attachment.delete"),
              SyncService(self.db, self.settings)._sync_lock("attachment.delete")):
            try:
                self.directory.mkdir(mode=0o700, exist_ok=True)
                fsync_dir(self.directory.parent)
                _require(self._pending() is None)
            except Exception as exc:
                self._freeze()
                raise AppError("E-5003", "附件删除日志待核验", status_code=503) from exc
            try:
                tx = self._prepare(att_id)
            except (ValueError, OSError) as exc:
                raise AppError("E-4007", "附件或笔记与索引不符，已取消删除", status_code=409) from exc
            path = self.directory / (tx["tx_id"] + ".json")
            try:
                self._persist(tx, "PREPARED")
                self._persist(tx, "FILE_STAGE_INTENT")
                orig, temp = self._file(tx["orig_path"]), self._file(tx["temp_path"])
                os.replace(orig, temp)
                fsync_dir(orig.parent)
                self._persist(tx, "FILE_STAGED")
                self._persist(tx, "MARKDOWN_UPDATE_INTENT")
                if tx["md_path"] and tx["md_updated_content"] != tx["md_original_content"]:
                    md = self._file(tx["md_path"])
                    _require(md.read_bytes().decode() == tx["md_original_content"])
                    atomic_write_text(md, tx["md_updated_content"])
                self._persist(tx, "MARKDOWN_UPDATED")
                self._persist(tx, "DB_COMMIT_INTENT")
                with self.db.transaction() as conn:
                    present, _, staged, _, new = self._evidence(tx, conn)
                    _require(present and staged and new)
                    AttachmentRepo.delete(conn, att_id)
                    _require(AttachmentRepo.get_by_id(conn, att_id) is None)
                self._persist(tx, "DB_COMMITTED")
            except Exception as exc:
                try:
                    if (_exists(path) or "state" in tx) and self._reconcile(path):
                        return
                except Exception as recovery_error:
                    self._freeze()
                    raise AppError("E-5003", "附件删除结果待核验", status_code=503) from recovery_error
                logger.warning("Attachment deletion aborted")
                raise AppError("E-5001", "附件删除失败，已取消", status_code=500) from exc
            try:
                self._reconcile(path)
            except Exception as exc:
                self._freeze()
                raise AppError("E-5003", "附件提交后清理待核验", status_code=503) from exc

    def recover_on_startup(self) -> dict:
        clean = dict(status="clean", recovery_locked=False, recovered_tx_id=None)
        frozen = dict(status="recovery_locked", recovery_locked=True, recovered_tx_id=None)
        if self.gate.is_recovery_locked():
            return frozen
        if not os.path.lexists(self.directory) and not os.path.lexists(self.root / "attachments"):
            return clean
        assert_safe_workspace_target(self.settings, operation="attachment.recover")
        with (self.gate.maintenance_guard("attachment.recover"),
              SyncService(self.db, self.settings)._sync_lock("attachment.recover")):
            try:
                path = self._pending()
                # A lost journal must never turn a stranded staged attachment into a clean startup.
                attachment_root = self._file("attachments")
                pending = list(attachment_root.rglob(".deleting-*.tmp"))
                if pending:
                    _require(path is not None and pending == [self._file(json.loads(path.read_bytes())["temp_path"])])
                if path is None:
                    return clean
                deleted = self._reconcile(path)
                return dict(status="completed" if deleted else "rolled_back",
                            recovery_locked=False, recovered_tx_id=path.stem)
            except Exception:
                self._freeze()
                return frozen
