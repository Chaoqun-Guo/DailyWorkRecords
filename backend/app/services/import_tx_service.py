"""Crash-safe 11-state ZIP import and restore transaction service (Module 1)."""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterator

from app.config import Settings, assert_safe_workspace_target
from app.database import Database
from app.exceptions import AppError
from app.services.backup_service import BackupService
from app.services.integrity_service import IntegrityService
from app.services.sync_service import SyncService
from app.services.system_backup_service import (
    SystemBackupService,
    database_fingerprint,
    _TrustedRollbackCapability,
    _resolve_backup_key,
)
from app.utils.file_utils import atomic_write_bytes, atomic_write_json, ensure_worklog_dirs, fsync_dir, safe_join
from app.utils.maintenance_gate import MaintenanceLease
from app.utils.markdown_utils import parse_markdown
from app.utils.safe_archive import ZipPolicy, archive_digest, archive_size, validate_and_extract_zip
from app.utils.time_utils import now_iso

logger = logging.getLogger("worklog.services.import_tx")

TX_STATES = (
    "PRECHECK",
    "SNAPSHOT_CREATING",
    "SNAPSHOT_VERIFIED",
    "STAGING",
    "STAGING_VALIDATED",
    "COMMITTING",
    "POST_VALIDATING",
    "COMMITTED",
    "ROLLING_BACK",
    "ROLLED_BACK",
    "FAILED_NEEDS_MANUAL_RECOVERY",
)

EMPTY_SNAPSHOT = "DWR-EMPTY.json"
EMPTY_CONTENT = b'{"format":"DailyWorkRecords","files":0}'
_IN_PROC_IMPORT_TX_LOCK = threading.Lock()
_DEFAULT_MIN_FREE_BYTES = 64 * 1024 * 1024


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _entity_group(parts, entity_id):
    # Historical revisions carry the same ID as their parent. Only canonical
    # version paths qualify, and the original duplicate checks still apply.
    if (len(parts) == 3 and parts[:2] == ["versions", entity_id]
            and re.fullmatch(r"v[0-9]+[.]md", parts[2])):
        return "versions:" + parts[2]
    return f"trash:{parts[1]}" if parts[0] == "trash" and len(parts) >= 3 else parts[0]


class ImportTxService:
    """Coordinate encrypted pre-snapshot, safe ZIP staging, atomic commit, strict verify, and DB rollback."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    @property
    def tx_root(self) -> Path:
        return self.settings.data_path / "import_tx"

    @property
    def active_tx_path(self) -> Path:
        return self.tx_root / "active_tx.json"

    @property
    def recovery_lock_path(self) -> Path:
        return self.tx_root / "RECOVERY_REQUIRED.lock"

    def _state_path(self, tx_id: str) -> Path:
        return safe_join(self.tx_root, tx_id, "state.json")

    def _staging_dir(self, tx_id: str) -> Path:
        return safe_join(self.tx_root, tx_id, "staging")

    def _undo_dir(self, tx_id: str) -> Path:
        return safe_join(self.tx_root, tx_id, "undo")

    @contextmanager
    def _import_tx_lock(self, holder: str = "import_tx") -> Iterator[None]:
        """Acquire L1 exclusive transaction lock (in-process + cross-process flock)."""
        self.tx_root.mkdir(parents=True, exist_ok=True)
        fsync_dir(self.tx_root.parent)
        lock_file = self.tx_root / ".import_tx.lock"
        if not _IN_PROC_IMPORT_TX_LOCK.acquire(blocking=False):
            raise AppError("E-4007", "已有导入或恢复事务正在执行，请勿并发发起", status_code=409, detail=holder)
        fh = None
        locked = False
        try:
            fh = lock_file.open("a+", encoding="utf-8")
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except BlockingIOError as exc:
                raise AppError("E-4007", "跨进程导入事务锁已被占用，请稍后重试", status_code=409, detail=holder) from exc
            yield
        finally:
            if fh is not None:
                try:
                    if locked:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                finally:
                    fh.close()
            _IN_PROC_IMPORT_TX_LOCK.release()

    def _persist_state(self, state: dict[str, Any], *, keep_active: bool = True) -> None:
        state["updated_at"] = now_iso(self.settings.tz)
        tx_id = state["tx_id"]
        st_path = self._state_path(tx_id)
        st_path.parent.mkdir(parents=True, exist_ok=True)
        fsync_dir(self.tx_root)
        state["record_sha256"] = self._record_digest(state)
        atomic_write_json(st_path, state)
        if keep_active:
            atomic_write_json(
                self.active_tx_path,
                {"tx_id": tx_id, "state": state["state"], "updated_at": state["updated_at"]},
            )
        else:
            if self.active_tx_path.exists():
                self.active_tx_path.unlink(missing_ok=True)
                fsync_dir(self.tx_root)

    def _write_recovery_lock(self, state: dict[str, Any], reason: str) -> None:
        self.db.maintenance_gate.freeze()
        self.tx_root.mkdir(parents=True, exist_ok=True)
        payload = {
            "tx_id": state.get("tx_id"),
            "state": "FAILED_NEEDS_MANUAL_RECOVERY",
            "snapshot_filename": state.get("snapshot_filename"),
            "snapshot_sha256": state.get("snapshot_sha256"),
            "reason": str(reason)[:500],
            "created_at": now_iso(self.settings.tz),
        }
        atomic_write_json(self.recovery_lock_path, payload)
        logger.critical(
            "RECOVERY_REQUIRED.lock written; all workspace writes frozen",
            extra={
                "data": {
                    "tx_id": state.get("tx_id"),
                    "snapshot_filename": state.get("snapshot_filename"),
                    "reason": str(reason)[:300],
                }
            },
        )

    def _capture_attachments_fingerprint(self) -> list[list[str]]:
        if not self.settings.db_path.is_file():
            return []
        with self.db.read_conn() as conn:
            tbl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='attachments'"
            ).fetchone()
            if not tbl:
                return []
            rows = conn.execute(
                "SELECT id, original_name, created_at FROM attachments ORDER BY id"
            ).fetchall()
        return [[str(r["id"]), str(r["original_name"]), str(r["created_at"])] for r in rows]

    def _capture_attachments_full_map(self) -> dict[str, dict[str, Any]]:
        if not self.settings.db_path.is_file():
            return {}
        with self.db.read_conn() as conn:
            tbl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='attachments'"
            ).fetchone()
            if not tbl:
                return {}
            rows = conn.execute(
                "SELECT id, record_id, original_name, stored_name, file_path, mime_type, size_bytes, created_at "
                "FROM attachments"
            ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        root = self.settings.root_path
        for r in rows:
            rel_fp = str(r["file_path"])
            full = (root / rel_fp).resolve()
            fhash = _sha256_file(full) if full.is_file() else None
            out[str(r["id"])] = {
                "id": str(r["id"]),
                "record_id": r["record_id"],
                "original_name": str(r["original_name"]),
                "stored_name": str(r["stored_name"]),
                "file_path": rel_fp,
                "sha256": fhash,
                "created_at": str(r["created_at"]),
            }
        return out

    def _verify_attachments_fingerprint(self, expected: list[list[str]]) -> None:
        actual = self._capture_attachments_fingerprint()
        if actual != expected:
            raise AppError(
                "E-4004",
                "历史附件元数据指纹校验失败，拒绝提交/解锁",
                status_code=500,
                detail=f"expected_count={len(expected)}, actual_count={len(actual)}",
            )

    def _verify_preserved_attachments_metadata(self, orig_map: dict[str, dict[str, Any]]) -> None:
        if not orig_map or not self.settings.db_path.is_file():
            return
        root = self.settings.root_path
        expected_unchanged: dict[str, dict[str, Any]] = {}
        for att_id, meta in orig_map.items():
            full = (root / meta["file_path"]).resolve()
            if not full.is_file() or meta.get("sha256") is None:
                continue
            if _sha256_file(full) == meta["sha256"]:
                expected_unchanged[att_id] = meta
        if not expected_unchanged:
            return
        with self.db.read_conn() as conn:
            rows = conn.execute("SELECT id, original_name, created_at FROM attachments").fetchall()
        actual_map = {str(r["id"]): (str(r["original_name"]), str(r["created_at"])) for r in rows}
        for att_id, meta in expected_unchanged.items():
            actual = actual_map.get(att_id)
            if actual != (str(meta["original_name"]), str(meta["created_at"])):
                raise AppError(
                    "E-4004",
                    "未变更历史附件元数据发生非预期改动，拒绝提交",
                    status_code=500,
                    detail=f"attachment={att_id}",
                )

    def _check_disk_space(self, zip_size: int) -> None:
        required = max(_DEFAULT_MIN_FREE_BYTES, int(zip_size) * 4)
        for p in (self.settings.root_path, self.settings.data_path):
            p.mkdir(parents=True, exist_ok=True)
            usage = shutil.disk_usage(p)
            if usage.free < required:
                raise AppError(
                    "E-4008",
                    f"磁盘可用空间不足（路径 {p} 剩余 {usage.free} bytes < 所需安全阈值 {required} bytes）",
                    status_code=507,
                )

    def _list_live_worklog_files(self, root: Path) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        if not root.is_dir():
            return out
        for p in sorted(root.rglob("*")):
            if p.is_symlink():
                raise AppError("E-4004", "工作区存在符号链接，无法确认文件清单", status_code=400)
            if not p.is_file():
                continue
            if ".sync" in p.parts or ".tmp" in p.name or p.name == ".DS_Store":
                continue
            rel = p.relative_to(root).as_posix()
            out[rel] = {
                "rel_path": rel,
                "size": p.stat().st_size,
                "sha256": _sha256_file(p),
            }
        return out

    @staticmethod
    def stage_content(zip_data: bytes | BinaryIO, raw_stage: Path, norm_stage: Path):
        """Shared by import and publication. Callers supply private scratch directories."""
        if raw_stage.exists():
            shutil.rmtree(raw_stage)
        raw_stage.mkdir(parents=True, exist_ok=True)

        extracted = validate_and_extract_zip(zip_data, raw_stage, ZipPolicy.for_worklog())

        # A generated empty snapshot carries metadata only. Never restore it as user content.
        if extracted.file_count == 1 and extracted.entries[0].rel_path == EMPTY_SNAPSHOT:
            if (raw_stage / EMPTY_SNAPSHOT).read_bytes() == EMPTY_CONTENT:
                return {}, {}

        # Normalize optional top-level worklog/ prefix consistently and reject intra-zip collisions
        if norm_stage.exists():
            shutil.rmtree(norm_stage)
        norm_stage.mkdir(parents=True, exist_ok=True)

        staged_entries: dict[str, dict[str, Any]] = {}
        staged_cf: set[str] = set()
        for entry in extracted.entries:
            rel = entry.rel_path
            if rel.startswith("worklog/"):
                rel = rel[len("worklog/") :]
            if not rel:
                continue
            cf = rel.casefold()
            if rel in staged_entries or cf in staged_cf:
                raise AppError(
                    "E-4004",
                    f"规范化 worklog/ 前缀后存在重复路径冲突: {rel}",
                    status_code=400,
                )
            staged_entries[rel] = {
                "rel_path": rel,
                "size": entry.size_bytes,
                "sha256": entry.sha256,
            }
            staged_cf.add(cf)
            src_f = safe_join(raw_stage, entry.rel_path)
            dst_f = safe_join(norm_stage, rel)
            dst_f.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_f, dst_f)

        # Validate Markdown frontmatter & detect duplicate/same-ID multi-path collisions
        staged_ids: dict[tuple[str, str], str] = {}
        for rel in sorted(staged_entries):
            if not rel.endswith(".md") or ".conflict-" in Path(rel).name:
                continue
            parts = rel.split("/")
            sub = parts[0]
            if sub == "projects" and (Path(rel).name == "milestones.md" or (len(parts) >= 3 and parts[-2] == "summaries")):
                continue
            p = safe_join(norm_stage, rel)
            try:
                fm, _ = parse_markdown(p.read_text(encoding="utf-8"))
            except Exception as exc:
                raise AppError("E-4004", f"待导入 Markdown 解析失败 ({rel}): {exc}", status_code=400) from exc
            ent_id = str(fm.get("id") or "").strip()
            if not ent_id:
                continue
            group = _entity_group(parts, ent_id)
            if (group, ent_id) in staged_ids:
                raise AppError(
                    "E-4004",
                    f"ZIP 包内同一实体 ID 存在多路径冲突 ({group}:{ent_id})",
                    status_code=400,
                    detail=f"{staged_ids[(group, ent_id)]} vs {rel}",
                )
            staged_ids[(group, ent_id)] = rel

        return staged_entries, staged_ids

    def _stage_and_plan(
        self,
        tx_id: str,
        zip_data: bytes | BinaryIO,
        mode: str,
        root: Path,
    ) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
        staged_entries, staged_ids = self.stage_content(
            zip_data, self._staging_dir(tx_id), safe_join(self.tx_root, tx_id, "normalized_staging")
        )
        live_files = self._list_live_worklog_files(root)

        if not staged_entries and live_files and mode == "replace":
            raise AppError("E-4009", "空内容快照不能替换已有工作区", status_code=409)
        if mode == "merge":
            # Detect same entity ID residing at a different path in live workspace
            for rel, meta in live_files.items():
                if not rel.endswith(".md") or ".conflict-" in Path(rel).name:
                    continue
                parts = rel.split("/")
                sub = parts[0]
                if sub == "projects" and (Path(rel).name == "milestones.md" or (len(parts) >= 3 and parts[-2] == "summaries")):
                    continue
                try:
                    fm, _ = parse_markdown((root / rel).read_text(encoding="utf-8"))
                except Exception:
                    continue
                ent_id = str(fm.get("id") or "").strip()
                if not ent_id:
                    continue
                group = _entity_group(parts, ent_id)
                if (group, ent_id) in staged_ids and staged_ids[(group, ent_id)] != rel:
                    raise AppError(
                        "E-4009",
                        f"merge 模式拦截到同 ID 多路径冲突 ({group}:{ent_id}): 现有 {rel} vs 包内 {staged_ids[(group, ent_id)]}",
                        status_code=409,
                    )

        created_files: list[dict[str, Any]] = []
        overwritten_files: list[dict[str, Any]] = []
        removed_files: list[dict[str, Any]] = []

        for rel, meta in sorted(staged_entries.items()):
            if rel in live_files:
                overwritten_files.append(
                    {
                        "rel_path": rel,
                        "orig_sha256": live_files[rel]["sha256"],
                        "orig_size": live_files[rel]["size"],
                        "new_sha256": meta["sha256"],
                    }
                )
            else:
                created_files.append(
                    {
                        "rel_path": rel,
                        "new_sha256": meta["sha256"],
                    }
                )

        if mode == "replace":
            for rel, lmeta in sorted(live_files.items()):
                if rel not in staged_entries:
                    removed_files.append(
                        {
                            "rel_path": rel,
                            "orig_sha256": lmeta["sha256"],
                            "orig_size": lmeta["size"],
                        }
                    )

        plan = {
            "created_files": created_files,
            "overwritten_files": overwritten_files,
            "removed_files": removed_files,
        }
        return staged_entries, plan

    def run_zip_import(
        self,
        zip_data: bytes | BinaryIO,
        *,
        mode: str = "merge",
        confirm_replace: bool = False,
        tx_id: str | None = None,
        target_worklog_dir: Path | None = None,
        allow_production_overwrite: bool = False,
        operation: str = "import_zip",
        _fault_hook: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Execute full crash-safe transaction for ZIP import or local archive restore."""
        if allow_production_overwrite or self.db.db_path != self.settings.db_path.resolve():
            raise AppError("E-4003", "禁止越权覆盖工作区", status_code=403)
        if mode not in ("merge", "replace"):
            raise AppError("E-3001", f"不支持的导入模式: {mode!r}，仅支持 merge 或 replace", status_code=400)
        if mode == "replace" and not confirm_replace:
            raise AppError(
                "E-3001",
                "replace 模式会移除导入包外的文件，必须显式提供 confirm_replace=true 二次确认",
                status_code=400,
            )

        root, data_dir = assert_safe_workspace_target(
            self.settings,
            operation=operation,
            target_worklog_dir=target_worklog_dir,
            require_explicit_target=False,
            require_same_workspace=True,
            allow_production_overwrite=allow_production_overwrite,
        )

        sync_svc = SyncService(self.db, self.settings)
        with self.db.maintenance_gate.maintenance_guard(f"import_tx.{operation}") as lease:
            with self._import_tx_lock(operation):
                with sync_svc._sync_lock(f"import_tx:{operation}"):
                    return self._run_locked(
                        zip_data=zip_data,
                        tx_id=tx_id,
                        mode=mode,
                        confirm_replace=confirm_replace,
                        root=root,
                        data_dir=data_dir,
                        operation=operation,
                        lease=lease,
                        _fault_hook=_fault_hook,
                    )

    def _run_locked(
        self,
        *,
        zip_data: bytes | BinaryIO,
        tx_id: str | None,
        mode: str,
        confirm_replace: bool,
        root: Path,
        data_dir: Path,
        operation: str,
        lease: MaintenanceLease,
        _fault_hook: Callable[[str, dict[str, Any]], None] | None,
    ) -> dict[str, Any]:
        if self.recovery_lock_path.is_file():
            raise AppError("E-5003", "存在未解除的 RECOVERY_REQUIRED.lock，请先完成人工恢复核验", status_code=503)
        if self.active_tx_path.is_file():
            raise AppError("E-4007", "存在未完成的导入事务 active_tx.json，请先重启恢复", status_code=409)

        try:
            self._scan_transactions()
        except Exception as exc:
            self._write_recovery_lock({}, "事务目录异常，请核对事务日志")
            raise AppError("E-5003", "事务记录不完整", status_code=503) from exc

        # Precheck: validate key & disk space & ZIP non-empty before modifying any file or DB
        if tx_id is not None and not re.fullmatch("tx-[0-9a-f]{32}", tx_id):
            raise AppError("E-3001", "无效事务编号", status_code=400)
        tx_id = tx_id or f"tx-{uuid.uuid4().hex}"
        if os.path.lexists(self.tx_root / tx_id):
            raise AppError("E-4007", "该事务已登记，请刷新恢复状态", status_code=409)
        SystemBackupService(self.db, self.settings).verify_key_compatibility()
        size = archive_size(zip_data, ZipPolicy.for_worklog())
        self._check_disk_space(size)

        ensure_worklog_dirs(root)
        ts = now_iso(self.settings.tz)
        hist_fp = self._capture_attachments_fingerprint()
        orig_att_map = self._capture_attachments_full_map()

        state: dict[str, Any] = {
            "tx_id": tx_id,
            "operation": operation,
            "mode": mode,
            "confirm_replace": bool(confirm_replace),
            "state": "PRECHECK",
            "prev_state": None,
            "created_at": ts,
            "updated_at": ts,
            "archive_sha256": archive_digest(zip_data, size),
            "archive_bytes": size,
            "snapshot_filename": None,
            "snapshot_sha256": None,
            "snapshot_verified": False,
            "snapshot_db_sha256": None,
            "historical_attachments_fingerprint": hist_fp,
            "commit_plan": None,
            "staged_entries_count": 0,
            "files_committed": False,
            "db_rebuild_started": False,
            "db_committed": False,
            "files_restored": False,
            "db_restored": False,
            "error": "",
        }
        self._persist_state(state, keep_active=True)
        if _fault_hook:
            _fault_hook("PRECHECK", state)

        # 1. SNAPSHOT_CREATING -> SNAPSHOT_VERIFIED
        try:
            state["prev_state"] = state["state"]
            state["state"] = "SNAPSHOT_CREATING"
            self._persist_state(state, keep_active=True)
            if _fault_hook:
                _fault_hook("SNAPSHOT_CREATING", state)

            sys_bak_svc = SystemBackupService(self.db, self.settings)
            bak_res = sys_bak_svc.create_system_backup(maintenance_lease=lease)
            snap_fname = str(bak_res["filename"])
            _, snap_blob = sys_bak_svc.read_system_backup(snap_fname)
            inspect_res = sys_bak_svc.inspect_system_backup(snap_blob, None)
            if not inspect_res.get("valid") or _sha256_bytes(snap_blob) != bak_res["sha256"]:
                raise AppError("E-5001", "导前系统备份自检失败，已中止导入", status_code=500)

            state["prev_state"] = state["state"]
            state["state"] = "SNAPSHOT_VERIFIED"
            state["snapshot_filename"] = snap_fname
            state["snapshot_sha256"] = bak_res["sha256"]
            state["snapshot_verified"] = True
            state["logical_sha256"] = inspect_res["logical_sha256"]
            state["original_files"] = inspect_res["worklog_manifest"]
            self._verify_files(state)
            state["snapshot_db_sha256"] = _sha256_file(self.settings.db_path) if self.settings.db_path.is_file() else None
            self._persist_state(state, keep_active=True)
            if _fault_hook:
                _fault_hook("SNAPSHOT_VERIFIED", state)
        except Exception as exc:
            state["error"] = str(exc)
            state["prev_state"] = state["state"]
            state["state"] = "ROLLED_BACK"
            state["files_restored"] = True
            state["db_restored"] = True
            self._persist_state(state, keep_active=False)
            self._cleanup_tx_temp_dirs(tx_id)
            raise

        # 2. STAGING -> STAGING_VALIDATED
        try:
            state["prev_state"] = state["state"]
            state["state"] = "STAGING"
            self._persist_state(state, keep_active=True)
            if _fault_hook:
                _fault_hook("STAGING", state)

            staged_entries, commit_plan = self._stage_and_plan(tx_id, zip_data, mode, root)
            if not isinstance(zip_data, bytes) and archive_digest(zip_data, size) != state["archive_sha256"]:
                raise AppError("E-4009", "暂存过程中压缩包发生变化", status_code=409)

            state["prev_state"] = state["state"]
            state["state"] = "STAGING_VALIDATED"
            state["staged_entries_count"] = len(staged_entries)
            state["staged_manifest"] = staged_entries
            state["commit_plan"] = commit_plan
            state["plan_sha256"] = self._plan_digest(state)
            self._persist_state(state, keep_active=True)
            if _fault_hook:
                _fault_hook("STAGING_VALIDATED", state)
        except Exception as exc:
            state["error"] = str(exc)
            state["prev_state"] = state["state"]
            state["state"] = "ROLLED_BACK"
            self._persist_state(state, keep_active=False)
            self._cleanup_tx_temp_dirs(tx_id)
            raise

        # 3. COMMITTING -> POST_VALIDATING -> COMMITTED (rollback on ANY failure)
        try:
            state["prev_state"] = state["state"]
            state["state"] = "COMMITTING"
            self._persist_state(state, keep_active=True)
            if _fault_hook:
                _fault_hook("COMMITTING_START", state)

            self._apply_commit_files(tx_id, root, commit_plan)
            state["files_committed"] = True
            self._persist_state(state, keep_active=True)
            if _fault_hook:
                _fault_hook("AFTER_FILES_COMMITTED", state)

            state["db_rebuild_started"] = True
            self._persist_state(state, keep_active=True)
            if _fault_hook:
                _fault_hook("BEFORE_DB_REBUILD", state)

            rebuild_stats = BackupService(self.db, self.settings).rebuild_index()
            if rebuild_stats.get("rebuilt") is False:
                raise AppError("E-4004", "导入含不可核验的关联，已中止", status_code=409)
            self._restore_unchanged_attachment_metadata(orig_att_map)
            state["db_committed"] = True
            self._persist_state(state, keep_active=True)
            if _fault_hook:
                _fault_hook("AFTER_DB_COMMITTED", state)

            state["prev_state"] = state["state"]
            state["state"] = "POST_VALIDATING"
            self._persist_state(state, keep_active=True)
            if _fault_hook:
                _fault_hook("POST_VALIDATING", state)

            expected_manifest = staged_entries if mode == "replace" else None
            strict_res = IntegrityService(self.db, self.settings).check_strict(expected_manifest=expected_manifest)
            if not strict_res.get("is_consistent"):
                raise AppError(
                    "E-4004",
                    "导入后严格完整性校验未通过",
                    status_code=400,
                    detail=",".join(strict_res.get("error_categories") or []),
                )
            if mode == "merge":
                # Also verify newly staged files match expected SHA-256 on disk
                partial = IntegrityService(self.db, self.settings).check_strict(expected_manifest=staged_entries)
                if "manifest_mismatch" in (partial.get("error_categories") or []):
                    raise AppError("E-4004", "导入后文件 SHA-256 清单校验未通过", status_code=400)

            self._verify_preserved_attachments_metadata(orig_att_map)

            state["prev_state"] = state["state"]
            state["state"] = "COMMITTED"
            self._persist_state(state, keep_active=False)
            self._cleanup_tx_temp_dirs(tx_id)
            if _fault_hook:
                _fault_hook("COMMITTED", state)

            return {
                "tx_id": tx_id,
                "mode": mode,
                "status": "COMMITTED",
                "extracted_files": len(staged_entries),
                "diff_summary": {k: len(commit_plan[k]) for k in ("created_files", "removed_files", "overwritten_files")},
                "snapshot_filename": snap_fname,
                "snapshot_sha256": bak_res["sha256"],
                "rebuild": rebuild_stats,
                "integrity": {"is_consistent": True, "error_categories": []},
            }
        except Exception as exc:
            logger.error(
                "Import commit/validation failed, initiating automatic rollback",
                extra={"data": {"tx_id": tx_id, "error": str(exc)}},
            )
            state["error"] = str(exc)
            if state["state"] == "COMMITTED":
                self._write_recovery_lock(state, "提交结果待核验")
                raise AppError("E-5003", "提交结果待核验", status_code=503) from exc
            self._rollback_tx(state, lease=lease, root=root, _fault_hook=_fault_hook)
            if isinstance(exc, AppError):
                raise
            raise AppError("E-5001", f"ZIP 导入失败并已自动回滚: {exc}", status_code=500) from exc

    def _apply_commit_files(self, tx_id: str, root: Path, plan: dict[str, Any]) -> None:
        norm_stage = safe_join(self.tx_root, tx_id, "normalized_staging")
        undo_backup = safe_join(self.tx_root, tx_id, "undo", "backup")
        undo_removed = safe_join(self.tx_root, tx_id, "undo", "removed")
        undo_backup.mkdir(parents=True, exist_ok=True)
        undo_removed.mkdir(parents=True, exist_ok=True)

        # 1. Copy overwritten files to undo/backup BEFORE writing root_path
        for item in plan.get("overwritten_files") or []:
            rel = item["rel_path"]
            src = safe_join(root, rel)
            if os.path.islink(src) or not src.is_file():
                raise AppError("E-4003", f"待覆盖目标文件异常或为符号链接: {rel}", status_code=403)
            if _sha256_file(src) != item["orig_sha256"]:
                raise AppError("E-4009", f"提交前检测到文件并发修改 ({rel})，已中止", status_code=409)
            dst_undo = safe_join(undo_backup, rel)
            atomic_write_bytes(dst_undo, src.read_bytes(), sync_dir=True)

        # 2. Move removed orphan files (replace mode) into undo/removed cleanly across mounts
        for item in plan.get("removed_files") or []:
            rel = item["rel_path"]
            src = safe_join(root, rel)
            if os.path.islink(src):
                raise AppError("E-4003", f"待清理孤儿文件为符号链接: {rel}", status_code=403)
            if src.is_file():
                dst_undo = safe_join(undo_removed, rel)
                raw_bytes = src.read_bytes()
                if _sha256_bytes(raw_bytes) != item["orig_sha256"]:
                    raise AppError("E-4009", f"replace 清理前检测到文件并发修改 ({rel})", status_code=409)
                atomic_write_bytes(dst_undo, raw_bytes, sync_dir=True)
                src.unlink()
                fsync_dir(src.parent)

        # 3. Atomically write staged files into root_path (same-mount .tmp + fsync + os.replace + dir fsync)
        for item in (plan.get("overwritten_files") or []) + (plan.get("created_files") or []):
            rel = item["rel_path"]
            staged_src = safe_join(norm_stage, rel)
            target = safe_join(root, rel)
            if os.path.lexists(target) and os.path.islink(target):
                raise AppError("E-4003", f"目标路径为符号链接，禁止覆写: {rel}", status_code=403)
            data = staged_src.read_bytes()
            atomic_write_bytes(target, data, sync_dir=True)
            if _sha256_file(target) != item["new_sha256"]:
                raise AppError("E-5001", f"写入后 SHA-256 校验不一致: {rel}", status_code=500)

    def _restore_unchanged_attachment_metadata(self, orig_map: dict[str, dict[str, Any]]) -> None:
        if not orig_map or not self.settings.db_path.is_file():
            return
        root = self.settings.root_path
        to_preserve: list[tuple[str, str, str]] = []
        for att_id, meta in orig_map.items():
            full = (root / meta["file_path"]).resolve()
            if not full.is_file() or meta.get("sha256") is None:
                continue
            if _sha256_file(full) == meta["sha256"]:
                to_preserve.append((meta["original_name"], meta["created_at"], att_id))
        if not to_preserve:
            return
        with self.db.transaction() as conn:
            for orig_name, orig_ts, att_id in to_preserve:
                conn.execute(
                    "UPDATE attachments SET original_name = ?, created_at = ? WHERE id = ?",
                    (orig_name, orig_ts, att_id),
                )

    def _rollback_tx(
        self,
        state: dict[str, Any],
        *,
        lease: MaintenanceLease,
        root: Path,
        _fault_hook: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        tx_id = state["tx_id"]
        try:
            state["prev_state"] = state["state"]
            state["state"] = "ROLLING_BACK"
            self._persist_state(state, keep_active=True)
            if _fault_hook:
                _fault_hook("ROLLING_BACK_START", state)

            self._verify_snapshot(state)
            # A. Restore worklog files idempotently from undo/ (or fallback to verified snapshot)
            if not state.get("files_restored"):
                self._rollback_files_idempotent(tx_id, root, state)
                self._verify_files(state)
                if _fault_hook:
                    _fault_hook("FILES_RESTORED_BEFORE_MARKER", state)
                state["files_restored"] = True
                self._persist_state(state, keep_active=True)
                if _fault_hook:
                    _fault_hook("AFTER_FILES_RESTORED", state)

            self._verify_files(state)
            # B. Restore SQLite DB cleanly from verified pre-import .dwrbackup (NEVER rebuild_index)
            needs_restore = not state.get("db_restored") and (
                state.get("db_rebuild_started") or state.get("db_committed") or self._db_hash_changed(state)
            )
            with self._verified_database(state, lease, replace=needs_restore, hook=_fault_hook):
                self._verify_files(state)
                state["db_restored"] = True
                self._persist_state(state, keep_active=True)
                if _fault_hook:
                    _fault_hook("AFTER_DB_RESTORED", state)
                    _fault_hook("BEFORE_ROLLED_BACK", state)

            state["prev_state"] = state["state"]
            state["state"] = "ROLLED_BACK"
            self._persist_state(state, keep_active=False)
            self._cleanup_tx_temp_dirs(tx_id)
            if _fault_hook:
                _fault_hook("ROLLED_BACK", state)
        except Exception as rollback_exc:
            self.db.maintenance_gate.freeze()
            state["error"] = f"{state.get('error') or ''}; rollback_failed: {rollback_exc}".strip("; ")
            state["prev_state"] = state["state"]
            state["state"] = "FAILED_NEEDS_MANUAL_RECOVERY"
            try:
                self._persist_state(state, keep_active=True)
            finally:
                self._write_recovery_lock(state, "自动回滚失败，请核验原始快照、文件和数据库")
            raise AppError(
                "E-5003",
                f"自动回滚失败，系统已进入写冻结待人工恢复状态 (snapshot={state.get('snapshot_filename')}): {rollback_exc}",
                status_code=503,
            ) from rollback_exc

    def _db_hash_changed(self, state: dict[str, Any]) -> bool:
        expected = state.get("snapshot_db_sha256")
        if expected is None or not self.settings.db_path.is_file():
            return False
        return _sha256_file(self.settings.db_path) != expected

    def _rollback_files_idempotent(self, tx_id: str, root: Path, state: dict[str, Any]) -> None:
        plan = state.get("commit_plan") or {}
        undo_backup = safe_join(self.tx_root, tx_id, "undo", "backup")
        undo_removed = safe_join(self.tx_root, tx_id, "undo", "removed")

        fallback_needed = False
        # 1. Restore overwritten files from undo/backup
        for item in plan.get("overwritten_files") or []:
            rel = item["rel_path"]
            u_file = safe_join(undo_backup, rel)
            dst = safe_join(root, rel)
            if dst.is_file() and _sha256_file(dst) == item["orig_sha256"]:
                continue
            if u_file.is_file() and _sha256_file(u_file) == item["orig_sha256"]:
                atomic_write_bytes(dst, u_file.read_bytes(), sync_dir=True)
            else:
                fallback_needed = True
                break

        # 2. Restore removed files (replace mode) from undo/removed
        if not fallback_needed:
            for item in plan.get("removed_files") or []:
                rel = item["rel_path"]
                u_file = safe_join(undo_removed, rel)
                dst = safe_join(root, rel)
                if dst.is_file() and _sha256_file(dst) == item["orig_sha256"]:
                    continue
                if u_file.is_file() and _sha256_file(u_file) == item["orig_sha256"]:
                    atomic_write_bytes(dst, u_file.read_bytes(), sync_dir=True)
                else:
                    fallback_needed = True
                    break

        # 3. Remove newly created files (including partial mid-write files) if present
        if not fallback_needed:
            for item in plan.get("created_files") or []:
                rel = item["rel_path"]
                dst = safe_join(root, rel)
                if os.path.islink(dst):
                    fallback_needed = True
                    break
                if dst.is_file():
                    dst.unlink()
                    fsync_dir(dst.parent)

        if fallback_needed:
            # Restore worklog files cleanly from verified pre-import .dwrbackup
            snap_fname = state.get("snapshot_filename")
            if not snap_fname:
                raise AppError("E-5003", "undo 损坏且缺少前置快照文件，无法恢复工作区文件", status_code=503)
            sys_bak = SystemBackupService(self.db, self.settings)
            key = _resolve_backup_key(None, key_file_path=self.settings.backup_key_file_path)
            _, blob = sys_bak.read_system_backup(snap_fname)
            if _sha256_bytes(blob) != state["snapshot_sha256"]:
                raise AppError("E-5003", "快照内容已改变", status_code=503)
            manifest, extracted, _ = sys_bak._extract_and_verify_payload(blob, key)
            # Replace worklog directory files cleanly matching snapshot
            expected_wl = {
                rel_p[len("worklog/") :]: blob_data
                for rel_p, blob_data in extracted.items()
                if rel_p.startswith("worklog/")
            }
            live = self._list_live_worklog_files(root)
            for rel in list(live.keys()):
                if rel not in expected_wl:
                    p = safe_join(root, rel)
                    p.unlink()
                    fsync_dir(p.parent)
            for rel, blob_data in expected_wl.items():
                atomic_write_bytes(safe_join(root, rel), blob_data, sync_dir=True)
            _ = manifest

    @staticmethod
    def _plan_digest(state):
        fields = ("tx_id", "mode", "archive_sha256", "snapshot_filename", "snapshot_sha256",
                  "commit_plan", "staged_manifest", "historical_attachments_fingerprint")
        return _sha256_bytes(json.dumps({k: state[k] for k in fields}, sort_keys=True).encode())

    def _verify_files(self, state):
        actual = self._list_live_worklog_files(self.settings.root_path)
        if (not self.settings.root_path.is_dir()
                or {k: v["sha256"] for k, v in actual.items()} != state["original_files"]):
            raise AppError("E-5003", "工作区文件与原始快照不符", status_code=503)

    def _verify_snapshot(self, state, *, before_plan=False):
        if state["snapshot_verified"] is not True or (not before_plan and state["plan_sha256"] != self._plan_digest(state)):
            raise ValueError("导入清单或快照记录不一致")
        service = SystemBackupService(self.db, self.settings)
        _, blob = service.read_system_backup(state["snapshot_filename"])
        if _sha256_bytes(blob) != state["snapshot_sha256"]:
            raise ValueError("快照哈希不匹配")
        result = service.inspect_system_backup(blob)
        if (not result["valid"] or result["logical_sha256"] != state["logical_sha256"]
                or result["worklog_manifest"] != state["original_files"]):
            raise ValueError("快照内容不匹配")

    @contextmanager
    def _verified_database(self, state, lease, *, replace, hook=None):
        lease.verify_active(self.db.maintenance_gate)
        self.db.begin_maintenance_barrier("import_tx.db_rollback")
        try:
            self.db.wait_and_drain_connections(grace_timeout=1.5, total_timeout=5.0)
            self.db.assert_drained()
            if replace:
                if hook:
                    hook("AFTER_DB_DRAINED", state)
                name = state["snapshot_filename"]
                SystemBackupService(self.db, self.settings).restore_database_from_archive(
                    name, target_db_path=self.settings.db_path, maintenance_lease=lease,
                    verify_db_drained_cb=self.db.assert_drained,
                    _trusted_tx_capability=_TrustedRollbackCapability(state["tx_id"], name),
                    fault_hook=hook,
                )
                if hook:
                    hook("AFTER_DB_REPLACED", state)
            if not self.settings.db_path.is_file():
                raise ValueError("数据库不存在")
            self.db.set_barrier_verification_owner(True)
            try:
                with self.db.read_conn() as conn:
                    if (conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
                            or conn.execute("PRAGMA foreign_key_check").fetchone()
                            or database_fingerprint(conn) != state["logical_sha256"]):
                        raise AppError("E-5003", "数据库完整性或逻辑指纹不匹配", status_code=503)
                strict = IntegrityService(self.db, self.settings).check_strict()
                if not strict["is_consistent"]:
                    raise AppError("E-5003", "严格完整性校验未通过", status_code=503)
                self._verify_attachments_fingerprint(state["historical_attachments_fingerprint"])
            finally:
                self.db.set_barrier_verification_owner(False)
            self.db.assert_drained()
            yield strict
        finally:
            self.db.end_maintenance_barrier()

    def _cleanup_tx_temp_dirs(self, tx_id: str) -> None:
        for sub in ("staging", "normalized_staging", "undo"):
            p = safe_join(self.tx_root, tx_id, sub)
            if p.exists():
                shutil.rmtree(p, ignore_errors=True)

    @staticmethod
    def _record_digest(state):
        payload = {k: v for k, v in state.items() if k != "record_sha256"}
        return _sha256_bytes(json.dumps(payload, sort_keys=True).encode())

    @staticmethod
    def _read_record(path):
        if path.is_symlink() or not path.is_file():
            raise ValueError("事务记录缺失")
        record = json.loads(path.read_text(encoding="utf-8"))
        if (not re.fullmatch(r"tx-[0-9a-f]{12,32}", record["tx_id"])
                or record["state"] not in TX_STATES):
            raise ValueError("未知事务标识或状态")
        if path.name == "state.json" and ("record_sha256" in record or len(record["tx_id"]) == 35):
            if record["record_sha256"] != ImportTxService._record_digest(record):
                raise ValueError("事务记录校验失败")
        return record

    def _scan_transactions(self):
        active = self._read_record(self.active_tx_path) if os.path.lexists(self.active_tx_path) else None
        selected = None
        for directory in self.tx_root.iterdir():
            if not directory.name.startswith("tx-"):
                continue
            if directory.is_symlink() or not directory.is_dir():
                raise ValueError("无效事务目录")
            state = self._read_record(directory / "state.json")
            if directory.name != state["tx_id"]:
                raise ValueError("事务标识冲突")
            if active and active["tx_id"] == directory.name:
                # state.json is durable first. A crash may leave the preceding pointer.
                if active["state"] not in (state["state"], state["prev_state"]):
                    raise ValueError("事务状态冲突")
                selected = state
            elif state["state"] not in ("COMMITTED", "ROLLED_BACK"):
                raise ValueError("存在其他未完成事务或活动指针丢失")
        if active and selected is None:
            raise ValueError("活动事务目录缺失")
        return selected

    def recover_on_startup(self, *, _fault_hook=None) -> dict[str, Any]:
        gate = self.db.maintenance_gate
        clean = {"status": "clean", "recovered_tx_id": None, "recovery_locked": False}
        frozen = {"status": "recovery_locked", "recovered_tx_id": None, "recovery_locked": True}
        if not os.path.lexists(self.tx_root) and not gate.is_recovery_locked():
            return clean
        with (gate.maintenance_guard("import_tx.startup_recovery", allow_when_recovery_locked=True) as lease,
              self._import_tx_lock("startup_recovery"),
              SyncService(self.db, self.settings)._sync_lock("startup_recovery")):
            if gate.is_recovery_locked() or os.path.lexists(self.recovery_lock_path):
                gate.freeze()
                return frozen
            state = None
            try:
                state = self._scan_transactions()
                if state is None:
                    return clean
                tx_id, cur = state["tx_id"], state["state"]
                if cur in ("COMMITTED", "ROLLED_BACK"):
                    if cur == "ROLLED_BACK" and state["prev_state"] == "ROLLING_BACK":
                        if not (state["files_restored"] and state["db_restored"]):
                            raise ValueError("恢复标记缺失")
                        self._verify_snapshot(state)
                        with self._verified_database(state, lease, replace=False):
                            self._verify_files(state)
                    self._persist_state(state, keep_active=False)
                    self._cleanup_tx_temp_dirs(tx_id)
                    status = "cleaned_" + cur.lower()
                elif cur in TX_STATES[:5]:
                    if any(state[k] for k in ("files_committed", "db_rebuild_started", "db_committed",
                                              "files_restored", "db_restored")):
                        raise ValueError("提交前状态与进度冲突")
                    if cur == "SNAPSHOT_CREATING":
                        SystemBackupService(self.db, self.settings).cleanup_interrupted_snapshot(lease)
                    if cur in TX_STATES[2:5]:
                        self._verify_snapshot(state, before_plan=cur != "STAGING_VALIDATED")
                        self._verify_files(state)
                    state.update(prev_state=cur, state="ROLLED_BACK")
                    self._persist_state(state, keep_active=False)
                    self._cleanup_tx_temp_dirs(tx_id)
                    status = "aborted_pre_commit"
                elif cur in ("COMMITTING", "POST_VALIDATING", "ROLLING_BACK"):
                    if (state["db_restored"] and not state["files_restored"]
                            or cur != "ROLLING_BACK" and state["files_restored"]):
                        raise ValueError("恢复阶段与标记冲突")
                    self._rollback_tx(state, lease=lease, root=self.settings.root_path, _fault_hook=_fault_hook)
                    status = "rolled_back_on_startup"
                else:
                    raise ValueError("需要人工恢复")
                return dict(clean, status=status, recovered_tx_id=tx_id)
            except Exception:
                gate.freeze()
                if not os.path.lexists(self.recovery_lock_path):
                    self._write_recovery_lock(state or {}, "启动核验失败，请检查活动指针、状态记录和原始快照")
                return frozen

    def unlock_recovery(self) -> dict[str, Any]:
        assert_safe_workspace_target(self.settings, operation="unlock_recovery",
                                     require_explicit_target=False, require_same_workspace=True)
        gate = self.db.maintenance_gate
        with (gate.maintenance_guard("import_tx.unlock_recovery", allow_when_recovery_locked=True) as lease,
              self._import_tx_lock("unlock_recovery"),
              SyncService(self.db, self.settings)._sync_lock("unlock_recovery")):
            try:
                lock = self._read_record(self.recovery_lock_path)
                state = self._scan_transactions()
                if (not state or state["state"] != "FAILED_NEEDS_MANUAL_RECOVERY"
                        or any(lock[k] != state[k] for k in ("tx_id", "state", "snapshot_filename", "snapshot_sha256"))):
                    raise ValueError("恢复标记与事务不匹配")
                self._verify_snapshot(state)
                self._verify_files(state)
                with self._verified_database(state, lease, replace=False) as strict:
                    self._verify_files(state)
                    state.update(prev_state=state["state"], state="ROLLED_BACK",
                                 files_restored=True, db_restored=True)
                    self._persist_state(state, keep_active=False)
                    self._cleanup_tx_temp_dirs(state["tx_id"])
                    self.recovery_lock_path.unlink()
                    fsync_dir(self.tx_root)
                    gate.clear_freeze(lease)
                return {"unlocked": True, "recovery_locked": False, "integrity": strict}
            except Exception as exc:
                raise AppError("E-5003", "拒绝解锁，请检查事务记录、原始快照、文件清单、数据库指纹及占用连接",
                               status_code=409) from exc
