"""Encrypted full-system backup, verification, and isolated restore service (Phase 2.0.1)."""

from __future__ import annotations

import fcntl
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import struct
import subprocess
import sys
import unicodedata
import tarfile
import tempfile
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from app import __version__
from app.config import Settings, assert_safe_workspace_target
from app.database import Database
from app.exceptions import AppError
from app.utils.file_utils import ensure_worklog_dirs, fsync_dir, safe_join
from app.utils.maintenance_gate import MaintenanceLease
from app.utils.time_utils import get_tz, now_dt, now_iso

logger = logging.getLogger("worklog.services.system_backup")

_REHEARSAL_LOCK = threading.Lock()
SYSTEM_BACKUP_FORMAT_VERSION = "dailyworkrecords-system-backup-v1"
HEADER_MAGIC = b"DWRSBKP\x00"
ENVELOPE_VERSION = 1
KDF_PBKDF2_SHA256 = 1
CIPHER_AES_256_GCM = 1
KDF_ITERATIONS = 600_000
HEADER_STRUCT = struct.Struct(">8sHBB16sI12s")  # 44 bytes

MIN_BACKUP_KEY_LEN = 12
MAX_BACKUP_KEY_FILE_BYTES = 4096
DEFAULT_BACKUP_KEY_SECRET_PATH = "/run/secrets/system_backup_key"
MAX_BACKUP_FILES = 50_000
MAX_SINGLE_FILE_BYTES = 512 * 1024 * 1024
MAX_TOTAL_BYTES = 4 * 1024 * 1024 * 1024

SYSTEM_ARCHIVE_NAME_RE = re.compile(r"\Adwr-system-backup-[A-Za-z0-9_-]+\.dwrbackup\Z")
_GLOBAL_SYSTEM_BACKUP_LOCK = threading.Lock()


class _TrustedRollbackCapability:
    """Internal unforgeable capability issued solely by ImportTxService rollback path."""

    def __init__(self, tx_id: str, snapshot_filename: str) -> None:
        self.tx_id = tx_id
        self.snapshot_filename = snapshot_filename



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


def validate_backup_key_text(raw: str, *, source_label: str = "backup_key") -> str:
    """Validate UTF-8 backup key format strictly (single-line, no null/control chars, >= 12 chars)."""
    if not isinstance(raw, str):
        raise AppError("E-4006", f"{source_label} 类型非法", status_code=400)
    if "\x00" in raw:
        raise AppError("E-4006", f"{source_label} 包含非法空字节字符", status_code=400)

    body = raw.removesuffix("\n").removesuffix("\r") if raw.endswith("\n") else raw
    if any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in body):
        raise AppError("E-4006", "密钥包含非法控制符或换行", status_code=400)
    lines = raw.splitlines()
    if len(lines) > 1:
        raise AppError("E-4006", f"{source_label} 禁止包含多行内容", status_code=400)

    body = lines[0] if lines else ""
    if "\r" in body or "\n" in body:
        raise AppError("E-4006", f"{source_label} 包含非法换行符", status_code=400)

    key = body.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
        raise AppError("E-4006", f"{source_label} 包含非法控制字符", status_code=400)

    if len(key) < MIN_BACKUP_KEY_LEN:
        raise AppError(
            "E-4006",
            f"未提供有效的系统备份加密密钥（至少 {MIN_BACKUP_KEY_LEN} 位非空字符）",
            status_code=400,
        )
    return key


def _read_backup_key_file(key_file: Path) -> str:
    """Read and validate a backup key from a mounted secret or restricted key file."""
    try:
        before = key_file.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise ValueError
        fd = os.open(key_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            st = os.fstat(stream.fileno())
            if not os.path.samestat(before, st) or not stat.S_ISREG(st.st_mode):
                raise ValueError
            mode = stat.S_IMODE(st.st_mode)
            docker = (key_file == Path(DEFAULT_BACKUP_KEY_SECRET_PATH)
                      and st.st_uid == 0 and mode in (0o440, 0o444))
            if not docker and mode not in (0o400, 0o600):
                raise ValueError
            if not 0 < st.st_size <= MAX_BACKUP_KEY_FILE_BYTES:
                raise ValueError
            data = stream.read(MAX_BACKUP_KEY_FILE_BYTES + 1)
            after = os.fstat(stream.fileno())
            if (len(data) != st.st_size or after.st_ctime_ns != st.st_ctime_ns
                    or not os.path.samestat(st, key_file.lstat())):
                raise ValueError
        decoded = data.decode("utf-8")
    except (ValueError, OSError):
        raise AppError("E-4006", "请检查备份密钥文件、权限及编码", status_code=400) from None
    return validate_backup_key_text(decoded, source_label="备份密钥文件")


def _resolve_backup_key(explicit_key=None, *, key_file_path=None) -> str:
    if explicit_key is not None:
        raise AppError("E-4006", "禁止传入备份主密钥", status_code=400)
    return _read_backup_key_file(Path(key_file_path or DEFAULT_BACKUP_KEY_SECRET_PATH))


def _derive_aes_key(passphrase: str, salt: bytes, iterations: int) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(passphrase.encode("utf-8"))


def encrypt_system_payload(plaintext: bytes, backup_key: str) -> tuple[bytes, dict[str, Any]]:
    """Encrypt tar.gz bytes with PBKDF2-HMAC-SHA256 + AES-256-GCM bound to full 44-byte header AAD."""
    salt = os.urandom(16)
    nonce = os.urandom(12)
    header = HEADER_STRUCT.pack(
        HEADER_MAGIC,
        ENVELOPE_VERSION,
        KDF_PBKDF2_SHA256,
        CIPHER_AES_256_GCM,
        salt,
        KDF_ITERATIONS,
        nonce,
    )
    aes_key = _derive_aes_key(backup_key, salt, KDF_ITERATIONS)
    ciphertext = AESGCM(aes_key).encrypt(nonce, plaintext, header)
    meta = {
        "envelope_version": ENVELOPE_VERSION,
        "kdf": "PBKDF2-HMAC-SHA256",
        "iterations": KDF_ITERATIONS,
        "cipher": "AES-256-GCM",
        "aad_bound": True,
    }
    return header + ciphertext, meta


def decrypt_system_payload(blob: bytes, backup_key: str) -> tuple[bytes, dict[str, Any]]:
    """Verify envelope header & GCM tag and decrypt inner tar.gz bytes."""
    if len(blob) < HEADER_STRUCT.size + 16:
        raise AppError("E-4004", "系统备份文件格式无效或内容被截断", status_code=400)

    header = blob[: HEADER_STRUCT.size]
    ciphertext = blob[HEADER_STRUCT.size :]
    magic, version, kdf_id, cipher_id, salt, iterations, nonce = HEADER_STRUCT.unpack(header)
    if magic != HEADER_MAGIC or version != ENVELOPE_VERSION:
        raise AppError("E-4004", "不支持的系统备份格式或版本", status_code=400)
    if kdf_id != KDF_PBKDF2_SHA256 or cipher_id != CIPHER_AES_256_GCM or iterations < 100_000:
        raise AppError("E-4004", "不支持的加密算法参数", status_code=400)

    aes_key = _derive_aes_key(backup_key, salt, iterations)
    try:
        plaintext = AESGCM(aes_key).decrypt(nonce, ciphertext, header)
    except InvalidTag as exc:
        raise AppError(
            "E-4005",
            "系统备份解密失败：密钥错误或文件已损坏/被篡改",
            status_code=400,
        ) from exc

    meta = {
        "envelope_version": version,
        "kdf": "PBKDF2-HMAC-SHA256",
        "iterations": iterations,
        "cipher": "AES-256-GCM",
        "aad_bound": True,
    }
    return plaintext, meta


def _git_short_commit(workspace_root: Path) -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(workspace_root),
            capture_output=True,
            text=True,
            timeout=3,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass
    return "unknown"


def database_fingerprint(conn) -> str:
    """Hash schema and the multiset of typed rows per table, including FTS and private metadata."""
    digest = hashlib.sha256()
    def feed(value):
        digest.update(hashlib.sha256(repr(value).encode("utf-8")).digest())

    feed(conn.execute("PRAGMA user_version").fetchone()[0])
    schema = conn.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name").fetchall()
    for item in schema:
        feed(tuple(item))
        if item[0] == "table":
            name = item[1].replace('"', '""')
            rows = conn.execute(f'SELECT * FROM "{name}"')
            for row_digest in sorted(hashlib.sha256(repr(tuple(row)).encode()).digest() for row in rows):
                digest.update(row_digest)
    return digest.hexdigest()


class SystemBackupService:
    """Create, inspect, verify, and safely restore encrypted full-system backups."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    def _key(self, explicit: str | None) -> str:
        # Explicit fixture keys cannot be enabled by a production Settings flag alone.
        if (explicit is not None and "pytest" in sys.modules
                and self.settings.worklog_env == "test"
                and os.environ.get("WORKLOG_ENV") == "test"
                and all(path.is_relative_to(Path(tempfile.gettempdir()).resolve())
                        for path in (self.settings.root_path, self.settings.data_path))):
            return validate_backup_key_text(explicit)
        return _resolve_backup_key(explicit, key_file_path=self.settings.backup_key_file_path)

    def _system_backups_dir(self) -> Path:
        target = self.settings.data_path / "backups" / "system"
        target.mkdir(parents=True, exist_ok=True)
        return target

    def _validate_archive_name(self, filename: str) -> Path:
        if not isinstance(filename, str) or not SYSTEM_ARCHIVE_NAME_RE.match(filename):
            raise AppError("E-4003", "非法系统备份文件名", status_code=400, detail=str(filename))
        return safe_join(self._system_backups_dir(), filename)

    def _next_archive_path(self) -> Path:
        stamp = now_dt(self.settings.tz).strftime("%Y%m%d-%H%M%S")
        counter = 1
        while True:
            candidate = self._validate_archive_name(
                f"dwr-system-backup-{stamp}-{counter:03d}.dwrbackup"
            )
            if not candidate.exists():
                return candidate
            counter += 1

    @contextmanager
    def _exclusive_backup_lock(self) -> Iterator[None]:
        self.settings.data_path.mkdir(parents=True, exist_ok=True)
        lock_file = self.settings.data_path / ".system_backup.lock"
        acquired_thread = _GLOBAL_SYSTEM_BACKUP_LOCK.acquire(blocking=False)
        if not acquired_thread:
            raise AppError("E-4007", "已有系统备份任务正在运行，请勿并发执行", status_code=409)
        fh = None
        try:
            fh = lock_file.open("a+", encoding="utf-8")
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise AppError(
                    "E-4007",
                    "已有系统备份进程正在持有锁，请稍后重试",
                    status_code=409,
                ) from exc
            yield
        finally:
            if fh is not None:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                finally:
                    fh.close()
            _GLOBAL_SYSTEM_BACKUP_LOCK.release()

    def _record_backup_state(self, status: str, detail: str = "") -> None:
        """Persist non-sensitive backup execution status under backups/system without mutating worklog.db."""
        try:
            sys_dir = self._system_backups_dir()
            status_file = sys_dir / ".last_backup_status.json"
            payload = {
                "status": status,
                "updated_at": now_iso(self.settings.tz),
                "detail": detail[:500] if detail else "",
            }
            tmp_file = sys_dir / f".tmp-status-{uuid.uuid4().hex}.json"
            tmp_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_file, status_file)
        except Exception as exc:
            logger.warning(
                "Failed to persist system backup status",
                extra={"data": {"error": str(exc)}},
            )

    def _create_sqlite_snapshot(self, staging_db: Path) -> dict[str, Any]:
        src_path = self.settings.db_path
        if not src_path.is_file():
            raise AppError("E-4004", "源 SQLite 数据库不存在，无法创建系统备份", status_code=400)

        self.db.managed_backup_to(staging_db)

        # Verify snapshot integrity independently
        chk_conn = sqlite3.connect(staging_db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True, timeout=15.0)
        try:
            integrity = chk_conn.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise AppError(
                    "E-4004",
                    f"SQLite 快照一致性校验失败: {integrity}",
                    status_code=500,
                )
            user_version = chk_conn.execute("PRAGMA user_version").fetchone()[0]
            journal_mode = chk_conn.execute("PRAGMA journal_mode").fetchone()[0]
            tables = [
                row[0]
                for row in chk_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                ).fetchall()
                if not row[0].startswith("sqlite_")
                and not any(
                    row[0].endswith(suffix)
                    for suffix in ("_data", "_idx", "_content", "_docsize", "_config")
                )
            ]
            row_counts: dict[str, int] = {}
            for tbl in (
                "records",
                "knowledge_articles",
                "tasks",
                "projects",
                "problems",
                "report_metadata",
                "attachments",
                "tags",
                "app_config",
                "api_tokens",
                "notification_channels",
                "share_links",
            ):
                if tbl in tables:
                    row_counts[tbl] = int(
                        chk_conn.execute(f"SELECT count(*) FROM {tbl}").fetchone()[0]
                    )
        finally:
            chk_conn.close()

        return {
            "user_version": user_version,
            "journal_mode": journal_mode,
            "integrity_check": "ok",
            "snapshot_method": "sqlite3.Connection.backup",
            "tables": tables,
            "row_counts": row_counts,
        }

    def _collect_dir_files(
        self,
        base_dir: Path,
        archive_prefix: str,
        category: str,
        *,
        exclude_dirs: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        if not base_dir.is_dir():
            return []
        excluded = exclude_dirs or set()
        entries: list[dict[str, Any]] = []
        for path in sorted(base_dir.rglob("*")):
            if path.is_symlink():
                continue
            rel_parts = path.relative_to(base_dir).parts
            if any(part in excluded for part in rel_parts):
                continue
            if not path.is_file():
                continue
            if ".tmp" in path.name or path.name == ".DS_Store":
                continue
            st = path.stat()
            if st.st_size > MAX_SINGLE_FILE_BYTES:
                raise AppError(
                    "E-4004",
                    f"单文件体积超出系统备份限制 ({MAX_SINGLE_FILE_BYTES} bytes)",
                    status_code=400,
                    detail=path.name,
                )
            rel_arc = f"{archive_prefix}/{path.relative_to(base_dir).as_posix()}"
            entries.append(
                {
                    "archive_path": rel_arc,
                    "source_path": path,
                    "category": category,
                    "size": st.st_size,
                    "mtime_ns": st.st_mtime_ns,
                    "sha256": _sha256_file(path),
                }
            )
        return entries

    def _collect_nonsecret_system_metadata(self, db_schema: dict[str, Any]) -> bytes:
        enabled_plugins: list[str] = []
        if self.settings.db_path.is_file():
            with self.db.read_conn() as conn:
                rows = conn.execute(
                    "SELECT key, value FROM app_config WHERE key LIKE 'plugin:%:enabled' ORDER BY key"
                ).fetchall()
                for row in rows:
                    if str(row["value"]).lower() == "true":
                        enabled_plugins.append(str(row["key"]))

        workspace_root = Path(__file__).resolve().parents[3]
        payload = {
            "app_version": __version__,
            "git_commit": _git_short_commit(workspace_root),
            "tz": self.settings.tz,
            "db_tables_count": len(db_schema["tables"]),
            "db_row_counts": db_schema["row_counts"],
            "enabled_plugins_flags": enabled_plugins,
            "has_env_example": (workspace_root / ".env.example").is_file(),
            "has_docker_compose": (workspace_root / "docker-compose.yml").is_file(),
            "secrets_excluded": True,
        }
        return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")

    def create_system_backup(
        self,
        backup_key: str | None = None,
        *,
        retention_keep: int | None = None,
        maintenance_lease: MaintenanceLease | None = None,
    ) -> dict[str, Any]:
        """Create an encrypted, verified full-system backup atomically under L0-M -> L3."""
        key = self._key(backup_key)
        if self.db.db_path != self.settings.db_path.resolve():
            raise AppError("E-4003", "维护工作区不一致", status_code=403)

        @contextmanager
        def _maint_window() -> Iterator[MaintenanceLease]:
            if maintenance_lease is not None:
                maintenance_lease.verify_active(self.db.maintenance_gate)
                yield maintenance_lease
            else:
                with self.db.maintenance_gate.maintenance_guard("system_backup.create") as lease:
                    yield lease

        with _maint_window():
            ensure_worklog_dirs(self.settings.root_path)
            temp_archive = self._system_backups_dir() / f".tmp-sysbak-{uuid.uuid4().hex}.dwrbackup"
            with self._exclusive_backup_lock():
                return self._run_system_backup_locked(key, temp_archive, retention_keep)

    def cleanup_interrupted_snapshot(self, lease: MaintenanceLease):
        lease.verify_active(self.db.maintenance_gate)
        with self._exclusive_backup_lock():
            directory = self._system_backups_dir()
            for path in directory.glob(".tmp-sysbak-*.dwrbackup"):
                if re.fullmatch(r"\.tmp-sysbak-[0-9a-f]{32}\.dwrbackup", path.name):
                    path.unlink()
            fsync_dir(directory)

    def _run_system_backup_locked(
        self,
        key: str,
        temp_archive: Path,
        retention_keep: int | None,
    ) -> dict[str, Any]:
            with tempfile.TemporaryDirectory(prefix="dwr_sysbak_stage_") as tmp_dir_str:
                stage_dir = Path(tmp_dir_str)
                try:
                    # 1. Consistent SQLite online backup snapshot
                    staging_db = stage_dir / "worklog.db"
                    db_schema = self._create_sqlite_snapshot(staging_db)

                    # 2. Collect content, plugin state, and custom plugins
                    worklog_entries = self._collect_dir_files(
                        self.settings.root_path,
                        "worklog",
                        "worklog",
                        exclude_dirs={".sync"},
                    )
                    plugin_data_entries = self._collect_dir_files(
                        self.settings.data_path / "plugins",
                        "plugins_data",
                        "plugins_data",
                    )
                    custom_plugin_entries = self._collect_dir_files(
                        self.settings.data_path / "custom_plugins",
                        "custom_plugins",
                        "custom_plugins",
                    )

                    all_disk_entries = worklog_entries + plugin_data_entries + custom_plugin_entries
                    db_size = staging_db.stat().st_size
                    db_sha = _sha256_file(staging_db)

                    sys_meta_bytes = self._collect_nonsecret_system_metadata(db_schema)
                    sys_meta_sha = _sha256_bytes(sys_meta_bytes)

                    workspace_root = Path(__file__).resolve().parents[3]
                    extra_config_blobs: list[tuple[str, bytes]] = [
                        ("config/system_metadata.json", sys_meta_bytes),
                    ]
                    for cfg_name in (".env.example", "docker-compose.yml"):
                        cfg_path = workspace_root / cfg_name
                        if cfg_path.is_file():
                            extra_config_blobs.append(
                                (f"config/{cfg_name.lstrip('.')}", cfg_path.read_bytes())
                            )

                    total_files = len(all_disk_entries) + 1 + len(extra_config_blobs)
                    total_bytes = (
                        sum(item["size"] for item in all_disk_entries)
                        + db_size
                        + sum(len(blob) for _, blob in extra_config_blobs)
                    )
                    if total_files > MAX_BACKUP_FILES or total_bytes > MAX_TOTAL_BYTES:
                        raise AppError(
                            "E-4004",
                            "系统备份文件数量或总大小超出安全上限",
                            status_code=400,
                            detail=f"files={total_files}, bytes={total_bytes}",
                        )

                    # 3. Build manifest
                    manifest_files: list[dict[str, Any]] = [
                        {
                            "path": item["archive_path"],
                            "category": item["category"],
                            "size": item["size"],
                            "sha256": item["sha256"],
                        }
                        for item in all_disk_entries
                    ]
                    manifest_files.append(
                        {
                            "path": "db/worklog.db",
                            "category": "db",
                            "size": db_size,
                            "sha256": db_sha,
                        }
                    )
                    for cfg_arc, cfg_blob in extra_config_blobs:
                        manifest_files.append(
                            {
                                "path": cfg_arc,
                                "category": "config",
                                "size": len(cfg_blob),
                                "sha256": _sha256_bytes(cfg_blob),
                            }
                        )

                    created_at = now_iso(self.settings.tz)
                    manifest: dict[str, Any] = {
                        "format_version": SYSTEM_BACKUP_FORMAT_VERSION,
                        "app_version": __version__,
                        "git_commit": _git_short_commit(workspace_root),
                        "created_at": created_at,
                        "db_schema": db_schema,
                        "encryption": {
                            "kdf": "PBKDF2-HMAC-SHA256",
                            "iterations": KDF_ITERATIONS,
                            "cipher": "AES-256-GCM",
                            "aad_bound": True,
                        },
                        "requirements": {
                            "python": ">=3.11",
                            "cryptography": ">=44.0.0",
                            "sqlite": "WAL + FTS5",
                        },
                        "scope": [
                            "worklog",
                            "db/worklog.db",
                            "plugins_data",
                            "custom_plugins",
                            "config",
                        ],
                        "excluded": [
                            ".env (plaintext secrets)",
                            "backup encryption key",
                            "data/backups/",
                            "data/webdav/",
                            "data/logs/",
                            "*.tmp",
                        ],
                        "integrity_status": "verified",
                        "stats": {
                            "file_count": len(manifest_files),
                            "total_bytes": total_bytes,
                            "worklog_files": len(worklog_entries),
                            "plugin_data_files": len(plugin_data_entries),
                            "custom_plugin_files": len(custom_plugin_entries),
                        },
                        "files": manifest_files,
                    }
                    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

                    # 4. Pack tar.gz in memory buffer
                    tar_buf = io.BytesIO()
                    with tarfile.open(fileobj=tar_buf, mode="w:gz", compresslevel=6) as tf:
                        m_info = tarfile.TarInfo("manifest.json")
                        m_info.size = len(manifest_bytes)
                        m_info.mode = 0o644
                        tf.addfile(m_info, io.BytesIO(manifest_bytes))

                        tf.add(staging_db, arcname="db/worklog.db")

                        for cfg_arc, cfg_blob in extra_config_blobs:
                            c_info = tarfile.TarInfo(cfg_arc)
                            c_info.size = len(cfg_blob)
                            c_info.mode = 0o644
                            tf.addfile(c_info, io.BytesIO(cfg_blob))

                        for item in all_disk_entries:
                            tf.add(item["source_path"], arcname=item["archive_path"])

                    # 5. Secondary consistency check: ensure source files did not change mid-backup
                    for item in all_disk_entries:
                        src_p: Path = item["source_path"]
                        if not src_p.is_file():
                            raise AppError(
                                "E-4008",
                                f"备份过程中源文件发生变化，已中止发布: {item['archive_path']}",
                                status_code=409,
                            )
                        cur_st = src_p.stat()
                        if cur_st.st_size != item["size"] or cur_st.st_mtime_ns != item["mtime_ns"]:
                            raise AppError(
                                "E-4008",
                                f"备份过程中源文件被修改，已中止发布: {item['archive_path']}",
                                status_code=409,
                            )

                    # 6. Encrypt & write temp file, then self-verify before atomic publish
                    encrypted_blob, _ = encrypt_system_payload(tar_buf.getvalue(), key)
                    with temp_archive.open("wb") as fh:
                        fh.write(encrypted_blob)
                        fh.flush()
                        os.fsync(fh.fileno())

                    inspect_res = self._inspect_with_key(temp_archive.read_bytes(), key)
                    if not inspect_res["valid"]:
                        raise AppError("E-4004", "新生成的系统备份自检未通过", status_code=500)

                    final_target = self._next_archive_path()
                    os.replace(temp_archive, final_target)
                    fsync_dir(final_target.parent)

                    pruned: list[str] = []
                    if retention_keep is not None and retention_keep > 0:
                        pruned = self.prune_system_backups(retention_keep)

                    archive_sha = _sha256_bytes(encrypted_blob)
                    self._record_backup_state("success", final_target.name)
                    logger.info(
                        "System backup created and verified",
                        extra={
                            "data": {
                                "filename": final_target.name,
                                "size_bytes": len(encrypted_blob),
                                "file_count": len(manifest_files),
                            }
                        },
                    )
                    return {
                        "filename": final_target.name,
                        "path": str(final_target),
                        "size_bytes": len(encrypted_blob),
                        "sha256": archive_sha,
                        "created_at": created_at,
                        "manifest_stats": manifest["stats"],
                        "db_schema": {
                            "user_version": db_schema["user_version"],
                            "integrity_check": db_schema["integrity_check"],
                            "tables_count": len(db_schema["tables"]),
                            "row_counts": db_schema["row_counts"],
                        },
                        "encryption": manifest["encryption"],
                        "pruned": pruned,
                    }
                except Exception as exc:
                    if temp_archive.exists():
                        temp_archive.unlink(missing_ok=True)
                    self._record_backup_state("error", str(exc))
                    logger.error(
                        "System backup creation failed",
                        extra={"data": {"error": str(exc)}},
                    )
                    raise

    def list_system_backups(self) -> list[dict[str, Any]]:
        sys_dir = self._system_backups_dir()
        tz = get_tz(self.settings.tz)
        items: list[tuple[float, str, int]] = []
        for path in sys_dir.iterdir():
            if not path.is_file() or not SYSTEM_ARCHIVE_NAME_RE.match(path.name):
                continue
            st = path.stat()
            items.append((st.st_mtime, path.name, st.st_size))
        items.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [
            {
                "filename": name,
                "size_bytes": size_bytes,
                "created_at": datetime.fromtimestamp(mtime, tz).isoformat(timespec="seconds"),
            }
            for mtime, name, size_bytes in items
        ]

    def prune_system_backups(self, max_keep: int) -> list[str]:
        keep = max(1, int(max_keep))
        removed: list[str] = []
        for item in self.list_system_backups()[keep:]:
            target = self._validate_archive_name(item["filename"])
            if target.is_file():
                target.unlink()
                removed.append(item["filename"])
        return removed

    def read_system_backup(self, filename: str) -> tuple[str, bytes]:
        target = self._validate_archive_name(filename)
        if not target.is_file():
            raise AppError("E-2001", "系统备份文件不存在", status_code=404, detail=filename)
        return target.name, target.read_bytes()

    def _extract_and_verify_payload(
        self,
        archive_bytes: bytes,
        backup_key: str,
    ) -> tuple[dict[str, Any], dict[str, bytes], dict[str, Any]]:
        tar_gz_bytes, enc_meta = decrypt_system_payload(archive_bytes, backup_key)
        extracted: dict[str, bytes] = {}
        total_uncompressed = 0

        try:
            with tarfile.open(fileobj=io.BytesIO(tar_gz_bytes), mode="r:gz") as tf:
                members = tf.getmembers()
                if len(members) > MAX_BACKUP_FILES + 5:
                    raise AppError("E-4004", "系统备份条目数量超出安全上限", status_code=400)
                for member in members:
                    raw_name = member.name
                    if raw_name.startswith("/") or raw_name.startswith("\\"):
                        raise AppError("E-4004", "系统备份包含非法绝对路径", status_code=400, detail=raw_name)
                    parts = Path(raw_name).parts
                    if ".." in parts:
                        raise AppError("E-4004", "系统备份包含路径穿越条目", status_code=400, detail=raw_name)
                    if member.issym() or member.islnk() or member.ischr() or member.isblk() or member.isfifo():
                        raise AppError("E-4004", "系统备份包含禁止的链接或设备条目", status_code=400, detail=raw_name)
                    if member.isdir():
                        continue
                    if not member.isfile():
                        raise AppError("E-4004", "系统备份包含未知非文件条目", status_code=400, detail=raw_name)
                    if member.size > MAX_SINGLE_FILE_BYTES:
                        raise AppError("E-4004", "系统备份内含超限单文件", status_code=400, detail=raw_name)
                    total_uncompressed += member.size
                    if total_uncompressed > MAX_TOTAL_BYTES:
                        raise AppError("E-4004", "系统备份解压总量超出安全上限", status_code=400)
                    fobj = tf.extractfile(member)
                    if fobj is None:
                        raise AppError("E-4004", "无法读取系统备份成员内容", status_code=400, detail=raw_name)
                    norm_name = Path(raw_name).as_posix()
                    if norm_name in extracted:
                        raise AppError("E-4004", "系统备份存在重复路径条目", status_code=400, detail=norm_name)
                    extracted[norm_name] = fobj.read()
        except (tarfile.TarError, EOFError, OSError) as exc:
            raise AppError("E-4004", "系统备份归档损坏或无法解压", status_code=400, detail=str(exc)) from exc

        manifest_raw = extracted.get("manifest.json")
        if manifest_raw is None:
            raise AppError("E-4004", "系统备份缺少 manifest.json", status_code=400)
        try:
            manifest = json.loads(manifest_raw.decode("utf-8"))
        except Exception as exc:
            raise AppError("E-4004", "manifest.json 解析失败", status_code=400, detail=str(exc)) from exc

        if manifest.get("format_version") != SYSTEM_BACKUP_FORMAT_VERSION:
            raise AppError("E-4004", "系统备份 manifest 版本不匹配", status_code=400)

        manifest_files = manifest.get("files")
        if not isinstance(manifest_files, list) or not manifest_files:
            raise AppError("E-4004", "系统备份 manifest 文件清单为空", status_code=400)

        expected_paths: set[str] = set()
        for entry in manifest_files:
            rel_p = str(entry.get("path") or "")
            exp_sha = str(entry.get("sha256") or "")
            exp_size = entry.get("size")
            if rel_p not in extracted:
                raise AppError("E-4004", f"系统备份缺少清单文件: {rel_p}", status_code=400)
            blob = extracted[rel_p]
            if len(blob) != exp_size:
                raise AppError("E-4004", f"文件大小与 manifest 不一致: {rel_p}", status_code=400)
            if _sha256_bytes(blob) != exp_sha:
                raise AppError("E-4004", f"文件 SHA-256 校验失败: {rel_p}", status_code=400)
            expected_paths.add(rel_p)

        extra_files = sorted(set(extracted.keys()) - expected_paths - {"manifest.json"})
        if extra_files:
            raise AppError("E-4004", "系统备份包含未登记的多余文件", status_code=400, detail=str(extra_files[:5]))

        if "db/worklog.db" not in extracted:
            raise AppError("E-4004", "系统备份缺少 SQLite 快照 db/worklog.db", status_code=400)

        return manifest, extracted, enc_meta

    def inspect_system_backup(
        self,
        archive_bytes: bytes,
        backup_key: str | None = None,
    ) -> dict[str, Any]:
        """Decrypt and validate a full system backup without touching disk destinations."""
        key = self._key(backup_key)
        return self._inspect_with_key(archive_bytes, key)

    def _inspect_with_key(self, archive_bytes: bytes, key: str):
        manifest, extracted, enc_meta = self._extract_and_verify_payload(archive_bytes, key)

        with tempfile.TemporaryDirectory(prefix="dwr_sysbak_inspect_") as tmp_dir_str:
            tmp_db = Path(tmp_dir_str) / "inspect.db"
            tmp_db.write_bytes(extracted["db/worklog.db"])
            conn = sqlite3.connect(tmp_db.resolve().as_uri()+"?mode=ro&immutable=1", uri=True, timeout=15.0)
            try:
                integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
                if integrity != "ok":
                    raise AppError("E-4004", f"备份内 SQLite 校验失败: {integrity}", status_code=400)
                user_version = conn.execute("PRAGMA user_version").fetchone()[0]
                logical_sha = database_fingerprint(conn)
            finally:
                conn.close()

        return {
            "valid": True,
            "format_version": manifest["format_version"],
            "created_at": manifest.get("created_at"),
            "app_version": manifest.get("app_version"),
            "git_commit": manifest.get("git_commit"),
            "encryption": enc_meta,
            "stats": manifest.get("stats"),
            "db_integrity": "ok",
            "db_user_version": user_version,
            "logical_sha256": logical_sha,
            "worklog_manifest": {name[8:]: _sha256_bytes(value) for name, value in extracted.items()
                                 if name.startswith("worklog/")},
            "db_schema": manifest.get("db_schema"),
        }

    def verify_key_compatibility(
        self,
        backup_key: str | None = None,
    ) -> dict[str, Any]:
        """Read-only compatibility verification of resolved key against all existing .dwrbackup archives."""
        key = self._key(backup_key)
        archives = self.list_system_backups()
        verified: list[str] = []
        for entry in archives:
            fname = entry["filename"]
            _, blob = self.read_system_backup(fname)
            res = self._inspect_with_key(blob, key)
            if not res.get("valid"):
                raise AppError("E-4005", f"系统备份兼容性校验失败: {fname}", status_code=400)
            verified.append(fname)
        return {"compatible": True, "checked_archives": len(verified), "archives": verified}

    def rehearse(self, filename: str, expected_digest: str | None = None) -> dict[str, Any]:
        """Only a new, private target. Do not boot the restored application or plugins."""
        from app.services.integrity_service import IntegrityService

        if not _REHEARSAL_LOCK.acquire(blocking=False):
            raise AppError("E-4007", "另一个恢复演练正在进行", 409)
        try:
            target = self.settings.data_path / "backups" / "system" / filename
            if not SYSTEM_ARCHIVE_NAME_RE.fullmatch(filename) or target.resolve() != target or not target.is_file():
                raise AppError("E-2001", "找不到对应的加密恢复点", 404)
            blob = target.read_bytes()
            digest = _sha256_bytes(blob)
            if expected_digest is not None and digest != expected_digest:
                raise AppError("E-4009", "恢复点摘要与预期不符，请核对来源后重新验真", 409)
            temp_root = Path(tempfile.gettempdir()).resolve()
            if any(temp_root.is_relative_to(path) for path in (
                self.settings.root_path, self.settings.data_path, self.settings.plugins_path
            )):
                raise AppError("E-4009", "临时目录与现用目录重叠，已停止演练", 409)
            with tempfile.TemporaryDirectory(prefix="dwr-rehearse-", dir=temp_root) as tmp:
                base = Path(tmp).resolve()
                worklog, data = base / "worklog", base / "data"
                result = self.restore_system_backup(
                    blob, None, target_worklog_dir=worklog, target_data_dir=data,
                    forbidden_paths=(self.settings.plugins_path,), _rehearsal=True,
                )
                isolated = self.settings.model_copy(update={
                    "worklog_root": str(worklog), "worklog_data_dir": str(data)
                })
                restored_db = Database(isolated.db_path)
                if restored_db.schema_state() != "current":
                    raise AppError("E-4009", "演练副本数据库版本不兼容，请单独核查迁移", 409)
                report = IntegrityService(restored_db, isolated).check_strict()
                if not report["is_consistent"]:
                    raise AppError("E-4009", "演练副本未通过严格一致性检查", 409,
                                   detail=",".join(report["error_categories"]))
                return {"verified": True, "isolated": True, "sha256": digest,
                        "restored_counts": result["restored_counts"]}
        except AppError as exc:
            if exc.code in {"E-4009", "E-2001"}:
                raise
            raise AppError("E-4004", "演练失败，请核对备份、密钥和隔离路径", 400) from exc
        except Exception as exc:
            raise AppError("E-5003", "演练未通过，请核对可用空间和备份版本", 503) from exc
        finally:
            _REHEARSAL_LOCK.release()

    def restore_system_backup(
        self,
        archive_bytes: bytes,
        backup_key: str | None,
        *,
        target_worklog_dir: Path,
        target_data_dir: Path,
        allow_overwrite_production: bool = False,
        forbidden_paths: tuple[Path, ...] = (),
        _trusted_tx_capability: _TrustedRollbackCapability | None = None,
        _rehearsal: bool = False,
    ) -> dict[str, Any]:
        """Decrypt, verify, and restore full system state into explicit target directories."""
        if allow_overwrite_production:
            raise AppError(
                "E-4003",
                "allow_overwrite_production 仅允许 ImportTxService 可信内部回滚通路使用",
                status_code=403,
            )
        if target_worklog_dir is None or target_data_dir is None:
            raise AppError(
                "E-4003",
                "系统恢复必须同时明确指定 target_worklog_dir 与 target_data_dir",
                status_code=400,
            )
        dst_wl, dst_data = assert_safe_workspace_target(
            self.settings,
            operation="restore_system_backup",
            target_worklog_dir=target_worklog_dir,
            target_data_dir=target_data_dir,
            require_explicit_target=True,
            require_same_workspace=False,
            allow_production_overwrite=allow_overwrite_production,
            forbidden_paths=forbidden_paths,
        )
        key = self._key(backup_key)

        manifest, extracted, enc_meta = self._extract_and_verify_payload(archive_bytes, key)

        with tempfile.TemporaryDirectory(prefix="dwr_sysbak_restore_stage_") as stage_str:
            stage = Path(stage_str)
            if _rehearsal:
                required = sum(map(len, extracted.values())) + len(extracted["db/worklog.db"])
                if shutil.disk_usage(stage).free < required + 64 * 1024 * 1024:
                    raise AppError("E-4009", "临时空间不足，已停止演练", 409)
            stage_db = stage / "worklog.db"
            stage_db.write_bytes(extracted["db/worklog.db"])
            chk = sqlite3.connect(stage_db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True, timeout=15.0)
            try:
                if chk.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise AppError("E-4004", "待恢复 SQLite 数据库校验失败", status_code=400)
            finally:
                chk.close()

            dst_wl.mkdir(parents=True, exist_ok=True)
            dst_data.mkdir(parents=True, exist_ok=True)
            ensure_worklog_dirs(dst_wl)

            restored_counts = {"worklog": 0, "plugins_data": 0, "custom_plugins": 0, "db": 0}
            for rel_path, blob in extracted.items():
                if rel_path in {"manifest.json"} or rel_path.startswith("config/"):
                    continue
                if rel_path == "db/worklog.db":
                    continue
                if rel_path.startswith("worklog/"):
                    sub_rel = rel_path[len("worklog/") :]
                    out_p = safe_join(dst_wl, sub_rel)
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    out_p.write_bytes(blob)
                    restored_counts["worklog"] += 1
                elif rel_path.startswith("plugins_data/"):
                    sub_rel = rel_path[len("plugins_data/") :]
                    out_p = safe_join(dst_data / "plugins", sub_rel)
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    out_p.write_bytes(blob)
                    restored_counts["plugins_data"] += 1
                elif rel_path.startswith("custom_plugins/"):
                    sub_rel = rel_path[len("custom_plugins/") :]
                    out_p = safe_join(dst_data / "custom_plugins", sub_rel)
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    out_p.write_bytes(blob)
                    restored_counts["custom_plugins"] += 1

            # Publish SQLite DB cleanly and clear stale -wal/-shm sidecars first
            dst_db = dst_data / "worklog.db"
            for sidecar in (Path(f"{dst_db}-wal"), Path(f"{dst_db}-shm")):
                if sidecar.exists():
                    sidecar.unlink()
            tmp_db = dst_data / f".tmp-restore-{uuid.uuid4().hex}.db"
            shutil.copyfile(stage_db, tmp_db)
            with tmp_db.open("r+b") as fh:
                os.fsync(fh.fileno())
            os.replace(tmp_db, dst_db)
            fsync_dir(dst_db.parent)
            restored_counts["db"] = 1
            if _rehearsal:
                roots = {"worklog": dst_wl, "plugins_data": dst_data / "plugins",
                         "custom_plugins": dst_data / "custom_plugins", "db": dst_data}
                for name, content in extracted.items():
                    if name == "manifest.json" or name.startswith("config/"):
                        continue
                    group, rel = name.split("/", 1)
                    restored = safe_join(roots[group], rel)
                    if _sha256_file(restored) != _sha256_bytes(content):
                        raise AppError("E-4009", "演练副本文件回读失败", 409)

        return {
            "restore_status": "verified_full_data_external_env_required",
            "target_worklog_dir": str(dst_wl),
            "target_data_dir": str(dst_data),
            "restored_counts": restored_counts,
            "manifest_stats": manifest["stats"],
            "encryption": enc_meta,
            "external_dependencies": [
                ".env secrets (WORKLOG_SECRET_KEY, WORKLOG_ADMIN_PASSWORD, WEBDAV_PASS, LLM_API_KEY) are intentionally excluded from backups and must be supplied from secure vault"
            ],
        }

    def restore_database_from_archive(
        self,
        filename: str,
        *,
        target_db_path: Path,
        maintenance_lease: MaintenanceLease,
        verify_db_drained_cb: Callable[[], None],
        _trusted_tx_capability: _TrustedRollbackCapability,
        fault_hook=None,
    ) -> dict[str, Any]:
        """Extract & validate db/worklog.db from trusted .dwrbackup and atomically replace DB."""
        if not isinstance(_trusted_tx_capability, _TrustedRollbackCapability):
            raise AppError("E-4003", "禁止未授权调用底层数据库还原方法", status_code=403)
        maintenance_lease.verify_active(self.db.maintenance_gate)

        key = _resolve_backup_key(None, key_file_path=self.settings.backup_key_file_path)
        cap = _trusted_tx_capability
        tx_root = self.settings.data_path / "import_tx"
        active = json.loads((tx_root / "active_tx.json").read_text())
        if (not re.fullmatch("tx-[0-9a-f]{12,32}", cap.tx_id) or cap.tx_id != active["tx_id"]
                or filename != cap.snapshot_filename or self.settings.db_path.resolve() != self.db.db_path):
            raise AppError("E-4003", "恢复授权与活动事务不匹配", status_code=403)
        state = json.loads((tx_root / cap.tx_id / "state.json").read_text())
        _, blob = self.read_system_backup(filename)
        if (state["tx_id"] != cap.tx_id or state["state"] != "ROLLING_BACK"
                or state["snapshot_filename"] != filename or not state["snapshot_verified"]
                or _sha256_bytes(blob) != state["snapshot_sha256"]):
            raise AppError("E-5003", "恢复点与事务记录不匹配", status_code=503)
        manifest, extracted, _ = self._extract_and_verify_payload(blob, key)

        target_db = Path(target_db_path).resolve()
        target_db.parent.mkdir(parents=True, exist_ok=True)
        # Only remove the unpublished file belonging to this verified, interrupted transaction.
        tmp_db = target_db.parent / f".tmp-restore-db-{cap.tx_id}.db"
        self.db.assert_drained()
        tmp_db.unlink(missing_ok=True)
        try:
            with tmp_db.open("xb") as fh:
                os.fchmod(fh.fileno(), 0o600)
                fh.write(extracted["db/worklog.db"])
                fh.flush()
                os.fsync(fh.fileno())

            # Validate isolated staging DB BEFORE touching target DB or WAL/SHM
            chk = sqlite3.connect(tmp_db.resolve().as_uri()+"?mode=ro&immutable=1", uri=True, timeout=15.0)
            try:
                ic = chk.execute("PRAGMA integrity_check").fetchone()[0]
                if ic != "ok":
                    raise AppError("E-4004", f"备份内数据库一致性校验失败: {ic}", status_code=500)
                fk_rows = chk.execute("PRAGMA foreign_key_check").fetchall()
                if fk_rows:
                    raise AppError("E-4004", "备份内数据库存在外键异常", status_code=500)
            finally:
                chk.close()

            # Hard gate: confirm zero active connections/transactions/cursors under barrier
            verify_db_drained_cb()
            if target_db != self.db.db_path:
                raise AppError("E-4003", "恢复目标与维护库不一致", status_code=403)
            self.db.assert_drained()

            for sidecar in (Path(f"{target_db}-wal"), Path(f"{target_db}-shm")):
                if sidecar.exists():
                    sidecar.unlink()
            self.db.assert_drained()
            if fault_hook:
                fault_hook("BEFORE_DB_REPLACE", state)
            os.replace(tmp_db, target_db)
            if fault_hook:
                fault_hook("DB_RENAMED_BEFORE_DIR_FSYNC", state)
            fsync_dir(target_db.parent)
            if fault_hook:
                fault_hook("DB_DIR_SYNCED", state)
        except Exception:
            if tmp_db.exists():
                tmp_db.unlink(missing_ok=True)
            raise

        return {
            "snapshot_filename": filename,
            "target_db": str(target_db),
            "db_sha256": _sha256_bytes(extracted["db/worklog.db"]),
            "manifest_stats": manifest.get("stats"),
        }
