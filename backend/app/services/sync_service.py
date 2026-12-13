"""Sync status, sync-state.json bridge, WebDAV test, log viewer, and conflict resolution."""

from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
import difflib
import fcntl
import hashlib
import json
import logging
from pathlib import Path
import re
import threading
from typing import Any, Iterator
import urllib.parse
import xml.etree.ElementTree as ET

import httpx

from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.repositories.sync_repo import SyncRepo
from app.services.backup_service import BackupService
from app.utils.file_utils import atomic_move, atomic_write_bytes, atomic_write_text, safe_join
from app.utils.time_utils import now_dt, now_iso

logger = logging.getLogger("worklog.services.sync")

_CRED_MASK_RE = re.compile(r"(pass|password|token|secret|user)=([^\s&]+)", re.IGNORECASE)
_CONFLICT_RE = re.compile(r"\.conflict-\d+")
_IN_PROC_SYNC_LOCK = threading.Lock()


def _redact_line(line: str, settings: Settings) -> str:
    redacted = _CRED_MASK_RE.sub(r"\1=***", line)
    if settings.webdav_pass:
        redacted = redacted.replace(settings.webdav_pass, "***")
    if settings.webdav_user:
        redacted = redacted.replace(settings.webdav_user, "***")
    if settings.llm_api_key:
        redacted = redacted.replace(settings.llm_api_key, "***")
    return redacted


def _parse_ts(ts: str | None) -> float:
    if not ts:
        return 0.0
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def _sha256_bytes(data: bytes) -> str:
    """Compute hex SHA-256 digest for raw bytes."""
    return hashlib.sha256(data).hexdigest()


def _xml_localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _is_excluded_name(name: str) -> bool:
    return (
        name == ".DS_Store"
        or name.endswith(".tmp")
        or ".tmp." in name
        or bool(_CONFLICT_RE.search(name))
    )


def _remote_matches_manifest(remote_info: dict[str, Any], manifest_entry: dict[str, Any]) -> bool:
    r_etag = remote_info.get("etag") or ""
    m_etag = manifest_entry.get("remote_etag") or ""
    r_size = remote_info.get("size")
    m_size = manifest_entry.get("remote_size")
    if r_etag and m_etag:
        return r_etag == m_etag and r_size == m_size
    return r_size == m_size


class SyncService:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    def _lock_path(self) -> Path:
        self.settings.logs_path.mkdir(parents=True, exist_ok=True)
        return self.settings.logs_path / "sync.lock"

    def _is_sync_lock_held(self) -> bool:
        if _IN_PROC_SYNC_LOCK.locked():
            return True
        lock_file = self._lock_path()
        try:
            with lock_file.open("a+", encoding="utf-8") as fh:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    return False
                except BlockingIOError:
                    return True
        except OSError:
            return False

    @contextmanager
    def _sync_lock(self, holder: str = "backend-sync") -> Iterator[None]:
        """Acquire both in-process and cross-process flock mutex shared with sync.sh."""
        lock_file = self._lock_path()
        meta_file = Path(f"{lock_file}.meta")
        if not _IN_PROC_SYNC_LOCK.acquire(blocking=False):
            raise AppError(
                "E-4007",
                "同步锁已被占用，当前存在并发同步或合并任务正在运行",
                status_code=409,
            )
        fh = None
        locked = False
        try:
            fh = lock_file.open("a+", encoding="utf-8")
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except BlockingIOError as exc:
                raise AppError(
                    "E-4007",
                    "跨进程同步锁已被占用，已有同步任务正在运行",
                    status_code=409,
                ) from exc
            try:
                meta_file.write_text(
                    json.dumps(
                        {"holder": holder, "acquired_at": now_iso(self.settings.tz)},
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
            except OSError:
                pass
            yield
        finally:
            try:
                if meta_file.exists():
                    meta_file.unlink(missing_ok=True)
            except OSError:
                pass
            if fh is not None:
                try:
                    if locked:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError as exc:
                    logger.warning(
                        "Failed to unlock sync.lock cleanly",
                        extra={"data": {"error": str(exc)}},
                    )
                finally:
                    fh.close()
            _IN_PROC_SYNC_LOCK.release()

    def _read_sync_state_file(self) -> dict[str, Any] | None:
        state_file = self.settings.logs_path / "sync-state.json"
        if not state_file.is_file():
            return None
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def get_status(self) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            latest = SyncRepo.get_latest(conn)
        file_state = self._read_sync_state_file()

        chosen = latest
        if file_state:
            f_dt = _parse_ts(file_state.get("last_sync_at"))
            db_dt = _parse_ts(latest.get("last_sync_at")) if latest else 0.0
            if not chosen or f_dt > db_dt:
                chosen = file_state
            elif f_dt == db_dt and (
                latest.get("status") == "running"
                or file_state.get("status") in ("success", "failed")
            ):
                chosen = file_state

        return {
            "sync_enabled": self.settings.sync_enabled,
            "sync_interval": self.settings.sync_interval,
            "webdav_configured": bool(self.settings.webdav_url),
            "last_sync_at": chosen.get("last_sync_at") if chosen else None,
            "status": chosen.get("status", "idle") if chosen else "idle",
            "error_message": chosen.get("error_message", "") if chosen else "",
            "error_code": chosen.get("error_code", "") if chosen else "",
            "files_synced": chosen.get("files_synced", 0) if chosen else 0,
            "files_failed": chosen.get("files_failed", 0) if chosen else 0,
            "files_skipped": chosen.get("files_skipped", 0) if chosen else 0,
            "duration_ms": chosen.get("duration_ms", 0) if chosen else 0,
            "started_at": chosen.get("started_at") if chosen else None,
            "finished_at": chosen.get("finished_at") if chosen else None,
            "exit_code": chosen.get("exit_code") if chosen else None,
            "command_summary": chosen.get("command_summary", "") if chosen else "",
            "source_files_before": chosen.get("source_files_before") if chosen else None,
            "remote_files_before": chosen.get("remote_files_before") if chosen else None,
            "remote_files_after": chosen.get("remote_files_after") if chosen else None,
            "lock_acquired": chosen.get("lock_acquired") if chosen else None,
            "checks_passed": chosen.get("checks_passed") if chosen else None,
            "lock_active": self._is_sync_lock_held(),
        }

    def trigger_sync(self) -> dict[str, Any]:
        with self.db.maintenance_gate.writer_guard("sync.trigger_sync"):
            ts = now_iso(self.settings.tz)
            if not self.settings.sync_enabled or not self.settings.webdav_url:
                row = {
                    "last_sync_at": ts,
                    "status": "idle",
                    "error_message": "SYNC_ENABLED 为 false 或未配置 WEBDAV_URL，已跳过远端同步",
                    "files_synced": 0,
                    "files_failed": 0,
                    "duration_ms": 0,
                    "created_at": ts,
                }
                with self.db.transaction() as conn:
                    SyncRepo.insert(conn, row)
                return row

            if self._is_sync_lock_held():
                raise AppError(
                    "E-4007",
                    "当前已有同步或拉取合并任务正在执行，请勿并发触发",
                    status_code=409,
                )

            # Signal sync container via shared logs/sync.trigger
            trigger_file = self.settings.logs_path / "sync.trigger"
            atomic_write_text(trigger_file, ts)
            row = {
                "last_sync_at": ts,
                "status": "running",
                "error_message": "已通知 sync 容器执行同步，请稍后刷新状态",
                "files_synced": 0,
                "files_failed": 0,
                "duration_ms": 0,
                "created_at": ts,
            }
            with self.db.transaction() as conn:
                SyncRepo.insert(conn, row)
            logger.info("Sync trigger written", extra={"data": {"trigger_file": str(trigger_file)}})
            return row

    def test_connection(self) -> dict[str, Any]:
        if not self.settings.webdav_url:
            return {"ok": False, "message": "未配置 WEBDAV_URL 环境变量"}
        try:
            auth = (
                (self.settings.webdav_user, self.settings.webdav_pass)
                if self.settings.webdav_user
                else None
            )
            resp = httpx.request(
                "PROPFIND",
                self.settings.webdav_url,
                auth=auth,
                headers={"Depth": "0"},
                timeout=6.0,
            )
            ok = resp.status_code in (200, 204, 207, 301, 302)
            return {
                "ok": ok,
                "status_code": resp.status_code,
                "message": "WebDAV 连接测试成功" if ok else f"WebDAV 返回状态码 {resp.status_code}",
            }
        except Exception as exc:
            return {"ok": False, "message": f"连接失败: {exc}"}

    def get_logs(self, lines: int = 100) -> list[str]:
        candidates = [
            self.settings.logs_path / "rclone.log",
            self.settings.logs_path / "sync.log",
        ]
        collected: list[str] = []
        for log_file in candidates:
            if log_file.is_file():
                with log_file.open("r", encoding="utf-8", errors="replace") as fh:
                    tail = deque(fh, maxlen=lines)
                for line in tail:
                    collected.append(_redact_line(line.rstrip("\r\n"), self.settings))
        return collected[-lines:]

    def list_conflicts(self) -> list[dict[str, Any]]:
        root = self.settings.root_path
        items: list[dict[str, Any]] = []
        if not root.is_dir():
            return items
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            if _CONFLICT_RE.search(p.name):
                rel = p.relative_to(root).as_posix()
                orig_name = _CONFLICT_RE.sub("", p.name)
                orig_path = p.with_name(orig_name)
                items.append(
                    {
                        "conflict_path": rel,
                        "original_path": orig_path.relative_to(root).as_posix(),
                        "original_exists": orig_path.is_file(),
                        "size_bytes": p.stat().st_size,
                        "conflict_preview": p.read_text(encoding="utf-8", errors="replace")[:300],
                        "original_preview": (
                            orig_path.read_text(encoding="utf-8", errors="replace")[:300]
                            if orig_path.is_file()
                            else ""
                        ),
                    }
                )
        return items

    def resolve_conflict(self, conflict_rel: str, keep: str) -> dict[str, Any]:
        root = self.settings.root_path
        with self.db.maintenance_gate.writer_guard("sync.resolve_conflict"):
            with self._sync_lock("resolve-conflict"):
                conflict_path = safe_join(root, conflict_rel)
                if not conflict_path.is_file() or not _CONFLICT_RE.search(conflict_path.name):
                    raise AppError("E-2001", "冲突文件不存在", status_code=404, detail=conflict_rel)

                orig_name = _CONFLICT_RE.sub("", conflict_path.name)
                orig_path = conflict_path.with_name(orig_name)
                rebuilt = False
                if keep == "conflict":
                    atomic_move(conflict_path, orig_path)
                    BackupService(self.db, self.settings).rebuild_index()
                    rebuilt = True
                else:
                    conflict_path.unlink()
                return {"resolved": conflict_rel, "kept": keep, "rebuilt": rebuilt}

    def _require_webdav_enabled(self) -> str:
        if not self.settings.sync_enabled or not self.settings.webdav_url.strip():
            raise AppError("E-3001", "未启用或未配置 WebDAV 服务", status_code=400)
        return self.settings.webdav_url.rstrip("/") + "/"

    def _webdav_auth(self) -> tuple[str, str] | None:
        return (
            (self.settings.webdav_user, self.settings.webdav_pass)
            if self.settings.webdav_user
            else None
        )

    def _webdav_error(self, action: str, detail: Any) -> AppError:
        safe_detail = _redact_line(str(detail), self.settings)
        return AppError("E-5002", f"{action}: {safe_detail}", status_code=502)

    def _manifest_path(self) -> Path:
        return self.settings.logs_path / "sync-manifest.json"

    def _read_manifest(self) -> dict[str, Any]:
        manifest_file = self._manifest_path()
        if not manifest_file.is_file():
            return {"files": {}, "updated_at": None}
        try:
            data = json.loads(manifest_file.read_text(encoding="utf-8"))
        except Exception:
            return {"files": {}, "updated_at": None}
        if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
            return {"files": {}, "updated_at": None}
        return data

    def _write_manifest(self, manifest: dict[str, Any]) -> None:
        manifest["updated_at"] = now_iso(self.settings.tz)
        atomic_write_text(
            self._manifest_path(),
            json.dumps(manifest, ensure_ascii=False, indent=2),
        )

    def _parse_propfind_xml(
        self, xml_bytes: bytes, base_url_path: str, current_dir: str
    ) -> tuple[list[str], dict[str, dict[str, Any]]]:
        """Parse WebDAV multistatus XML into (child_dirs, file_entries)."""
        try:
            root_el = ET.fromstring(xml_bytes)
        except ET.ParseError as exc:
            m_end = re.search(rb"</(?:[A-Za-z0-9_-]+:)?multistatus>", xml_bytes)
            if m_end:
                try:
                    root_el = ET.fromstring(xml_bytes[: m_end.end()])
                except ET.ParseError:
                    raise self._webdav_error("解析 WebDAV 响应失败", exc) from exc
            else:
                raise self._webdav_error("解析 WebDAV 响应失败", exc) from exc

        base_path = urllib.parse.unquote(base_url_path).rstrip("/") + "/"
        base_no_slash = base_path.rstrip("/")
        child_dirs: list[str] = []
        files: dict[str, dict[str, Any]] = {}

        for resp_el in root_el.iter():
            if _xml_localname(resp_el.tag) != "response":
                continue

            href_text = ""
            is_dir = False
            size = 0
            etag = ""
            last_modified = ""

            for child in resp_el:
                cname = _xml_localname(child.tag)
                if cname == "href" and child.text:
                    href_text = child.text.strip()
                elif cname == "propstat":
                    status_el = next(
                        (c for c in child if _xml_localname(c.tag) == "status"), None
                    )
                    if status_el is not None and status_el.text and " 404 " in status_el.text:
                        continue
                    prop_el = next(
                        (c for c in child if _xml_localname(c.tag) == "prop"), None
                    )
                    if prop_el is None:
                        continue
                    for prop in prop_el:
                        pname = _xml_localname(prop.tag)
                        if pname == "resourcetype":
                            if any(_xml_localname(rt.tag) == "collection" for rt in prop):
                                is_dir = True
                        elif pname == "getcontentlength" and prop.text:
                            raw_len = prop.text.strip()
                            if raw_len.isdigit():
                                size = int(raw_len)
                        elif pname == "getetag" and prop.text:
                            etag = prop.text.strip()
                        elif pname == "getlastmodified" and prop.text:
                            last_modified = prop.text.strip()

            if not href_text:
                continue

            raw_path = urllib.parse.unquote(urllib.parse.urlparse(href_text).path)
            if raw_path.rstrip("/") == base_no_slash:
                rel = ""
            elif raw_path.startswith(base_path):
                rel = raw_path[len(base_path) :]
            elif not raw_path.startswith("/"):
                rel = raw_path
            else:
                continue

            if rel.startswith("/") or rel.strip("/") == current_dir:
                continue

            stripped = rel.rstrip("/")
            if not stripped:
                continue

            parts = stripped.split("/")
            if any(seg in ("", ".", "..", ".sync") for seg in parts):
                continue

            name = parts[-1]
            if _is_excluded_name(name):
                continue

            try:
                safe_join(self.settings.root_path, stripped)
            except AppError:
                continue

            if is_dir or href_text.endswith("/"):
                child_dirs.append(stripped)
            else:
                files[stripped] = {
                    "rel_path": stripped,
                    "size": size,
                    "etag": etag,
                    "last_modified": last_modified,
                }

        return child_dirs, files

    def _list_remote_files(self) -> dict[str, dict[str, Any]]:
        """Recursively enumerate safe remote files via WebDAV PROPFIND (Depth: 1)."""
        base_url = self._require_webdav_enabled()
        base_url_path = urllib.parse.urlparse(self.settings.webdav_url).path
        auth = self._webdav_auth()

        queue: deque[str] = deque([""])
        visited_dirs: set[str] = set()
        remote_files: dict[str, dict[str, Any]] = {}

        try:
            with httpx.Client(auth=auth, follow_redirects=True, timeout=15.0) as client:
                while queue:
                    current_dir = queue.popleft().strip("/")
                    if current_dir in visited_dirs:
                        continue
                    visited_dirs.add(current_dir)

                    target_url = (
                        base_url
                        if not current_dir
                        else base_url + urllib.parse.quote(current_dir + "/", safe="/")
                    )
                    resp = client.request("PROPFIND", target_url, headers={"Depth": "1"})
                    if resp.status_code >= 400:
                        raise self._webdav_error("访问 WebDAV 失败", f"HTTP {resp.status_code}")

                    child_dirs, found_files = self._parse_propfind_xml(
                        resp.content, base_url_path, current_dir
                    )
                    remote_files.update(found_files)
                    for sub_dir in child_dirs:
                        if sub_dir not in visited_dirs:
                            queue.append(sub_dir)
        except AppError:
            raise
        except httpx.HTTPError as exc:
            raise self._webdav_error("访问 WebDAV 失败", exc) from exc

        return remote_files

    def _list_local_files(self) -> dict[str, dict[str, Any]]:
        """Enumerate non-temporary, non-conflict business files under worklog root."""
        root = self.settings.root_path
        local_files: dict[str, dict[str, Any]] = {}
        if not root.is_dir():
            return local_files

        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(root).as_posix()
            parts = rel.split("/")
            if ".sync" in parts or _is_excluded_name(p.name):
                continue
            data = p.read_bytes()
            local_files[rel] = {
                "size": len(data),
                "sha256": _sha256_bytes(data),
                "path": p,
            }
        return local_files

    def remote_preview(self) -> dict[str, Any]:
        """Read-only comparison of remote WebDAV tree, local files, and manifest baseline."""
        remote_files = self._list_remote_files()
        local_files = self._list_local_files()
        manifest_files = self._read_manifest().get("files", {})

        remote_only: list[dict[str, Any]] = []
        remote_newer: list[dict[str, Any]] = []
        local_only: list[dict[str, Any]] = []
        conflicts_potential: list[dict[str, Any]] = []

        for rel in sorted(remote_files):
            r_info = remote_files[rel]
            l_info = local_files.get(rel)
            if l_info is None:
                remote_only.append(
                    {
                        "rel_path": rel,
                        "size": r_info["size"],
                        "etag": r_info["etag"],
                        "last_modified": r_info["last_modified"],
                    }
                )
                continue

            m_entry = manifest_files.get(rel)
            if isinstance(m_entry, dict) and l_info["sha256"] == m_entry.get("local_sha256"):
                if not _remote_matches_manifest(r_info, m_entry):
                    remote_newer.append(
                        {
                            "rel_path": rel,
                            "remote_size": r_info["size"],
                            "local_size": l_info["size"],
                            "etag": r_info["etag"],
                            "last_modified": r_info["last_modified"],
                        }
                    )
            elif isinstance(m_entry, dict) or l_info["size"] != r_info["size"]:
                conflicts_potential.append(
                    {
                        "rel_path": rel,
                        "remote_size": r_info["size"],
                        "local_size": l_info["size"],
                        "etag": r_info["etag"],
                        "last_modified": r_info["last_modified"],
                    }
                )

        for rel in sorted(local_files):
            if rel not in remote_files:
                local_only.append({"rel_path": rel, "size": local_files[rel]["size"]})

        return {
            "remote_only": remote_only,
            "remote_newer": remote_newer,
            "local_only": local_only,
            "conflicts_potential": conflicts_potential,
            "summary": {
                "remote_only": len(remote_only),
                "remote_newer": len(remote_newer),
                "local_only": len(local_only),
                "conflicts_potential": len(conflicts_potential),
            },
        }

    def _next_conflict_path(self, target: Path) -> Path:
        root = self.settings.root_path
        ts = now_dt(self.settings.tz).strftime("%Y%m%d%H%M%S")
        candidate = target.with_name(f"{target.stem}.conflict-{ts}{target.suffix}")
        counter = 1
        while candidate.exists():
            candidate = target.with_name(
                f"{target.stem}.conflict-{ts}{counter:02d}{target.suffix}"
            )
            counter += 1
        return safe_join(root, candidate.relative_to(root).as_posix())

    def pull_merge(self) -> dict[str, Any]:
        """Download remote WebDAV files and merge into local worklog under exclusive lock with TOCTOU checks."""
        base_url = self._require_webdav_enabled()
        with self.db.maintenance_gate.writer_guard("sync.pull_merge"):
            with self._sync_lock("pull-merge"):
                remote_files = self._list_remote_files()
                local_files = self._list_local_files()
                manifest = self._read_manifest()
                manifest_files: dict[str, Any] = manifest.setdefault("files", {})

                root = self.settings.root_path
                auth = self._webdav_auth()

                pulled = 0
                updated = 0
                conflicted = 0
                unchanged = 0
                conflict_files: list[str] = []
                completed = False
                rebuilt = False

                try:
                    try:
                        with httpx.Client(auth=auth, follow_redirects=True, timeout=30.0) as client:
                            for rel in sorted(remote_files):
                                r_info = remote_files[rel]
                                target = safe_join(root, rel)
                                dl_url = base_url + urllib.parse.quote(rel, safe="/")
                                resp = client.get(dl_url)
                                if resp.status_code >= 400:
                                    raise self._webdav_error(
                                        "下载 WebDAV 文件失败", f"{rel} HTTP {resp.status_code}"
                                    )
                                remote_bytes = resp.content
                                remote_sha = _sha256_bytes(remote_bytes)

                                l_info = local_files.get(rel)
                                if l_info is None:
                                    if target.is_file():
                                        # Newly created locally during pull -> avoid silent overwrite
                                        conflict_target = self._next_conflict_path(target)
                                        atomic_write_bytes(conflict_target, remote_bytes)
                                        conflict_files.append(conflict_target.relative_to(root).as_posix())
                                        conflicted += 1
                                    else:
                                        atomic_write_bytes(target, remote_bytes)
                                        manifest_files[rel] = {
                                            "remote_etag": r_info["etag"],
                                            "remote_size": len(remote_bytes),
                                            "local_sha256": remote_sha,
                                        }
                                        pulled += 1
                                    continue

                                local_sha = l_info["sha256"]
                                if remote_sha == local_sha:
                                    manifest_files[rel] = {
                                        "remote_etag": r_info["etag"],
                                        "remote_size": len(remote_bytes),
                                        "local_sha256": local_sha,
                                    }
                                    unchanged += 1
                                    continue

                                m_entry = manifest_files.get(rel)
                                live_sha = _sha256_bytes(target.read_bytes()) if target.is_file() else ""
                                if (
                                    isinstance(m_entry, dict)
                                    and local_sha == m_entry.get("local_sha256")
                                    and live_sha == local_sha
                                ):
                                    atomic_write_bytes(target, remote_bytes)
                                    manifest_files[rel] = {
                                        "remote_etag": r_info["etag"],
                                        "remote_size": len(remote_bytes),
                                        "local_sha256": remote_sha,
                                    }
                                    updated += 1
                                else:
                                    conflict_target = self._next_conflict_path(target)
                                    atomic_write_bytes(conflict_target, remote_bytes)
                                    conflict_files.append(conflict_target.relative_to(root).as_posix())
                                    conflicted += 1
                        completed = True
                    except AppError:
                        raise
                    except httpx.HTTPError as exc:
                        raise self._webdav_error("下载 WebDAV 文件失败", exc) from exc
                finally:
                    if completed or pulled > 0 or updated > 0 or unchanged > 0:
                        self._write_manifest(manifest)
                    if pulled > 0 or updated > 0:
                        BackupService(self.db, self.settings).rebuild_index()
                        rebuilt = True

                return {
                    "pulled": pulled,
                    "updated": updated,
                    "conflicted": conflicted,
                    "unchanged": unchanged,
                    "rebuilt": rebuilt,
                    "conflict_files": conflict_files,
                }

    def get_conflict_diff(self, conflict_rel: str) -> dict[str, Any]:
        """Compute line-by-line diff between original file and conflict copy."""
        root = self.settings.root_path
        conflict_path = safe_join(root, conflict_rel)
        if not conflict_path.is_file() or not _CONFLICT_RE.search(conflict_path.name):
            raise AppError("E-2001", "冲突文件不存在", status_code=404, detail=conflict_rel)

        orig_name = _CONFLICT_RE.sub("", conflict_path.name)
        orig_path = conflict_path.with_name(orig_name)
        orig_rel = orig_path.relative_to(root).as_posix()
        original_exists = orig_path.is_file()

        conf_bytes = conflict_path.read_bytes()
        orig_bytes = orig_path.read_bytes() if original_exists else b""

        orig_text = ""
        conf_text = ""
        is_binary = b"\x00" in conf_bytes or b"\x00" in orig_bytes
        if not is_binary:
            try:
                orig_text = orig_bytes.decode("utf-8")
                conf_text = conf_bytes.decode("utf-8")
            except UnicodeDecodeError:
                is_binary = True

        if is_binary:
            return {
                "conflict_path": conflict_rel,
                "original_path": orig_rel,
                "original_exists": original_exists,
                "is_binary": True,
                "orig_size": len(orig_bytes),
                "conflict_size": len(conf_bytes),
                "lines": [],
                "stats": {"equal": 0, "added": 0, "deleted": 0},
            }

        orig_lines = orig_text.splitlines()
        conf_lines = conf_text.splitlines()
        lines: list[dict[str, Any]] = []
        equal_cnt = 0
        added_cnt = 0
        deleted_cnt = 0

        matcher = difflib.SequenceMatcher(None, orig_lines, conf_lines)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                for offset in range(i2 - i1):
                    lines.append(
                        {
                            "kind": "equal",
                            "orig_line": i1 + offset + 1,
                            "conf_line": j1 + offset + 1,
                            "text": orig_lines[i1 + offset],
                        }
                    )
                    equal_cnt += 1
            elif tag == "delete":
                for idx in range(i1, i2):
                    lines.append(
                        {
                            "kind": "del",
                            "orig_line": idx + 1,
                            "conf_line": None,
                            "text": orig_lines[idx],
                        }
                    )
                    deleted_cnt += 1
            elif tag == "insert":
                for idx in range(j1, j2):
                    lines.append(
                        {
                            "kind": "add",
                            "orig_line": None,
                            "conf_line": idx + 1,
                            "text": conf_lines[idx],
                        }
                    )
                    added_cnt += 1
            elif tag == "replace":
                for idx in range(i1, i2):
                    lines.append(
                        {
                            "kind": "del",
                            "orig_line": idx + 1,
                            "conf_line": None,
                            "text": orig_lines[idx],
                        }
                    )
                    deleted_cnt += 1
                for idx in range(j1, j2):
                    lines.append(
                        {
                            "kind": "add",
                            "orig_line": None,
                            "conf_line": idx + 1,
                            "text": conf_lines[idx],
                        }
                    )
                    added_cnt += 1

        return {
            "conflict_path": conflict_rel,
            "original_path": orig_rel,
            "original_exists": original_exists,
            "is_binary": False,
            "orig_size": len(orig_bytes),
            "conflict_size": len(conf_bytes),
            "lines": lines,
            "stats": {"equal": equal_cnt, "added": added_cnt, "deleted": deleted_cnt},
        }
