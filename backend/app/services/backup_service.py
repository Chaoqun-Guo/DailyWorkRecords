"""ZIP export/import, 16-step SQLite rebuild from Markdown, and trash cleanup service."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import mimetypes
import os
import tempfile
import re
import shutil
import threading
import time
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

from app.auth import ensure_auth_initialized
from app.config import Settings, assert_safe_workspace_target
from app.database import Database
from app.exceptions import AppError
from app.repositories.knowledge_repo import KnowledgeRepo
from app.repositories.notification_repo import NotificationRepo
from app.repositories.problem_repo import ProblemRepo
from app.repositories.project_repo import ProjectRepo
from app.repositories.record_repo import RecordRepo
from app.repositories.report_repo import ReportRepo
from app.repositories.tag_repo import TagRepo
from app.repositories.task_repo import TaskRepo
from app.repositories.wikilink_repo import WikilinkRepo
from app.utils.file_utils import ensure_worklog_dirs, fsync_dir, safe_join
from app.utils.markdown_utils import extract_problem_sections, parse_markdown
from app.utils.security_utils import DEFAULT_MIME_BY_EXT
from app.utils.time_utils import get_tz, now_dt, now_iso

logger = logging.getLogger("worklog.services.backup")

_MILESTONE_LINE_RE = re.compile(
    r"^- \[(?P<mark>[ xX])\] (?P<title>.+?) \(id=(?P<id>[^,]+), status=(?P<status>[^,\)]+)(?:, src=(?P<src>[^,\)]+))?(?:, target=(?P<target>[^\)]+))?\)$"
)
_ARCHIVE_NAME_RE = re.compile(r"\Aworklog-backup-[A-Za-z0-9_-]+\.zip\Z")
# One backend worker. Serialize schedule edits, local publication and rotation across requests.
_LOCAL_BACKUP_LOCK = threading.RLock()
_PENDING_ZIP = "auto_backup_pending_zip"
_BACKUP_SCHEDULE_KEYS = [
    "auto_backup_enabled",
    "auto_backup_time",
    "auto_backup_keep",
    "last_auto_backup_date",
]


class BackupService:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    def export_zip(self) -> tuple[str, bytes]:
        """Compatibility API for callers that explicitly need a bytes object."""
        buf = io.BytesIO()
        filename = self.write_verified_zip(buf)
        return filename, buf.getvalue()

    def write_verified_zip(self, buf: BinaryIO) -> str:
        name = self.write_zip(buf)
        buf.flush()
        self._check_content(buf)
        return name

    def write_zip(self, buf: BinaryIO) -> str:
        with self.db.maintenance_gate.writer_guard("backup.export_zip"):
            root = self.settings.root_path
            ensure_worklog_dirs(root)
            from app.services.import_tx_service import EMPTY_CONTENT, EMPTY_SNAPSHOT
            from app.utils.safe_archive import ZipPolicy

            policy = ZipPolicy.for_worklog()
            members = {}
            for path in sorted(root.rglob("*")):
                if path.is_symlink():
                    raise AppError("E-4003", "内容快照不支持符号链接", 409)
                if not path.is_file() or ".tmp" in path.name or ".sync" in path.parts or path.name == ".DS_Store":
                    continue
                rel = path.relative_to(root).as_posix()
                if rel == EMPTY_SNAPSHOT or rel.startswith("worklog/"):
                    raise AppError("E-4009", "内容路径与归档保留名称冲突", 409)
                members[rel] = path
            # Only re-encode when needed. Bounding every member also bounds the global ratio.
            store = set()
            for _ in range(2):
                buf.seek(0)
                buf.truncate()
                with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    if not members:
                        zf.writestr(EMPTY_SNAPSHOT, EMPTY_CONTENT)
                    for rel, path in members.items():
                        zf.write(path, rel, compress_type=zipfile.ZIP_STORED if rel in store else None)
                    store = {i.filename for i in zf.infolist()
                             if i.file_size > policy.max_compression_ratio * max(i.compress_size, 1)}
                if not store:
                    break
            ts_name = now_dt(self.settings.tz).strftime("%Y%m%d-%H%M%S")
            filename = f"worklog-backup-{ts_name}.zip"
            logger.info("Backup ZIP exported", extra={"data": {"filename": filename}})
            return filename

    @staticmethod
    def _check_content(stream):
        from app.services.import_tx_service import ImportTxService

        with tempfile.TemporaryDirectory(prefix="dwr-content-") as scratch:
            root = Path(scratch)
            entries, _ = ImportTxService.stage_content(stream, root / "raw", root / "normalized")
        stream.seek(0)
        return bool(entries)

    def import_zip(
        self,
        data: bytes | BinaryIO,
        *,
        mode: str = "merge",
        confirm_replace: bool = False,
        tx_id: str | None = None,
        target_worklog_dir: Path | None = None,
        allow_production_overwrite: bool = False,
    ) -> dict[str, Any]:
        from app.services.import_tx_service import ImportTxService

        return ImportTxService(self.db, self.settings).run_zip_import(
            data,
            mode=mode,
            confirm_replace=confirm_replace,
            tx_id=tx_id,
            target_worklog_dir=target_worklog_dir,
            allow_production_overwrite=allow_production_overwrite,
            operation="import_zip",
        )

    def rebuild_index(self, *, transaction_conn=None, repair_proven_dangling_fks=False) -> dict[str, Any]:
        """16-step full SQLite + FTS5 rebuild from canonical Markdown files."""
        start_t = time.monotonic()
        root, _ = assert_safe_workspace_target(
            self.settings,
            operation="rebuild_index",
            require_explicit_target=False,
            require_same_workspace=True,
        )
        from app.services.relation_audit import ATT_URL, repair, scan
        if repair_proven_dangling_fks:
            if transaction_conn is not None or repair_proven_dangling_fks is not True:
                raise AppError("E-3001", "修复需要独立维护窗口", status_code=400)
            return repair(self)
        dangling, errors = scan(root)
        if dangling or errors:
            logger.warning("Index rebuild blocked", extra={"data": {"relations": len(dangling)}})
            return {"rebuilt": False, "dangling_relations": dangling, "errors": errors,
                    "duration_ms": int((time.monotonic() - start_t) * 1000)}
        ensure_worklog_dirs(root)
        self.db.rebuilding = True
        errors: list[dict[str, str]] = []
        counts = {
            "projects": 0,
            "milestones": 0,
            "tasks": 0,
            "problems": 0,
            "records": 0,
            "reports": 0,
            "knowledge_articles": 0,
            "attachments": 0,
            "versions": 0,
        }

        try:
            # Step 1: Ensure schema & auth config exist (handles wiped worklog.db)
            from contextlib import nullcontext
            if transaction_conn is None:
                self.db.init_schema()
                ensure_auth_initialized(self.db, self.settings)

            ts_now = now_iso(self.settings.tz)

            with (self.db.transaction() if transaction_conn is None else nullcontext(transaction_conn)) as conn:
                previous = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM attachments")}
                # Legacy links have no Markdown representation. Stage inside the same transaction.
                conn.execute("""CREATE TEMP TABLE rebuild_legacy_links AS
                                SELECT id, record_id, target_type, target_id, created_at FROM record_relations""")
                conn.execute("""CREATE TEMP TABLE rebuild_project_links AS SELECT source_id,target_id,created_at
                                FROM wikilinks WHERE source_type='project' AND target_type='knowledge'""")
                # Clear rebuildable tables while preserving app_config and sync_status
                for tbl in (
                    "wikilinks",
                    "knowledge_tags",
                    "record_relations",
                    "record_tags",
                    "record_versions",
                    "attachments",
                    "report_metadata",
                    "milestones",
                    "knowledge_articles",
                    "records",
                    "problems",
                    "tasks",
                    "projects",
                    "tags",
                    "records_fts",
                    "knowledge_fts",
                    "problems_fts",
                    "tasks_fts",
                    "reports_fts",
                ):
                    conn.execute(f"DELETE FROM {tbl}")

                def _safe_read(p: Path) -> tuple[dict[str, Any], str] | None:
                    if ".tmp" in p.name or ".conflict-" in p.name:
                        return None
                    try:
                        meta, body = parse_markdown(p.read_text(encoding="utf-8"))
                        # Match sqlite3's historical date/datetime encoding without implicit adapters.
                        for key, value in meta.items():
                            if isinstance(value, datetime):
                                meta[key] = value.isoformat(" ")
                            elif isinstance(value, date):
                                meta[key] = value.isoformat()
                        return meta, body
                    except Exception as exc:
                        errors.append({"file": p.relative_to(root).as_posix(), "error": str(exc)})
                        return None

                # Step 2: Projects + Milestones
                proj_dirs = list((root / "projects").glob("*"))
                trash_proj_dirs = list((root / "trash" / "projects").glob("*"))
                for pdir, is_del in [(d, 0) for d in proj_dirs] + [(d, 1) for d in trash_proj_dirs]:
                    if not pdir.is_dir():
                        continue
                    readme = pdir / "README.md"
                    if not readme.is_file():
                        continue
                    parsed = _safe_read(readme)
                    if not parsed:
                        continue
                    fm, _ = parsed
                    pid = fm.get("id")
                    if not pid:
                        continue
                    rel = readme.relative_to(root).as_posix()
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO projects
                        (id, name, slug, description, status, created_at, updated_at, archived_at, is_deleted, deleted_at, file_path)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            pid,
                            fm.get("name") or fm.get("title") or pdir.name,
                            fm.get("slug") or pdir.name,
                            fm.get("description", ""),
                            fm.get("status", "active"),
                            fm.get("created_at", ts_now),
                            fm.get("updated_at", ts_now),
                            fm.get("archived_at") or None,
                            is_del,
                            ts_now if is_del else None,
                            rel,
                        ),
                    )
                    counts["projects"] += 1

                    ms_file = pdir / "milestones.md"
                    if ms_file.is_file():
                        ms_lines = ms_file.read_text(encoding="utf-8").splitlines()
                        last_ms_id: str | None = None
                        for raw_line in ms_lines:
                            clean_line = raw_line.strip().replace(" | 目标: ", ", target=")
                            m = _MILESTONE_LINE_RE.match(clean_line)
                            if m:
                                last_ms_id = m.group("id").strip()
                                src_raw = m.group("src").strip() if m.group("src") else ""
                                src_type, src_id = ("custom", None)
                                if ":" in src_raw:
                                    s_t, s_i = src_raw.split(":", 1)
                                    if s_t in ("task", "record", "problem", "timeline") and s_i.strip():
                                        src_type, src_id = s_t, s_i.strip()
                                conn.execute(
                                    """
                                    INSERT OR REPLACE INTO milestones
                                    (id, project_id, title, description, target_date, status, source_type, source_id, completed_at, created_at, updated_at)
                                    VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?)
                                    """,
                                    (
                                        last_ms_id,
                                        pid,
                                        m.group("title").strip(),
                                        m.group("target").strip() if m.group("target") else None,
                                        m.group("status").strip(),
                                        src_type,
                                        src_id,
                                        ts_now if m.group("status").strip() == "completed" else None,
                                        ts_now,
                                        ts_now,
                                    ),
                                )
                                counts["milestones"] += 1
                            elif last_ms_id and raw_line.startswith("  - "):
                                desc = raw_line[4:].strip()
                                conn.execute(
                                    "UPDATE milestones SET description = ? WHERE id = ?",
                                    (desc, last_ms_id),
                                )

                # Step 3: Tasks
                task_files = list((root / "tasks").glob("*.md"))
                trash_task_files = list((root / "trash" / "tasks").glob("*.md"))
                for tf, is_del in [(f, 0) for f in task_files] + [(f, 1) for f in trash_task_files]:
                    parsed = _safe_read(tf)
                    if not parsed:
                        continue
                    fm, body = parsed
                    tid = fm.get("id")
                    if not tid:
                        continue
                    rel = tf.relative_to(root).as_posix()
                    row = {
                        "id": tid,
                        "title": fm.get("title", tf.stem),
                        "description": fm.get("description", ""),
                        "project_id": fm.get("project_id") or None,
                        "status": fm.get("status", "todo"),
                        "priority": fm.get("priority", "P2"),
                        "due_date": fm.get("due_date") or None,
                        "completed_at": fm.get("completed_at") or None,
                        "created_at": fm.get("created_at", ts_now),
                        "updated_at": fm.get("updated_at", ts_now),
                        "file_path": rel,
                    }
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO tasks
                        (id, title, description, project_id, status, priority, due_date, completed_at, created_at, updated_at, is_deleted, deleted_at, file_path)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            row["id"], row["title"], row["description"], row["project_id"],
                            row["status"], row["priority"], row["due_date"], row["completed_at"],
                            row["created_at"], row["updated_at"], is_del, ts_now if is_del else None, rel,
                        ),
                    )
                    if not is_del:
                        TaskRepo.sync_fts(conn, tid, row["title"], row["description"], body)
                    counts["tasks"] += 1

                # Step 4: Problems
                prob_files = list((root / "problems").glob("*.md"))
                trash_prob_files = list((root / "trash" / "problems").glob("*.md"))
                problems_bodies: list[tuple[str, str]] = []
                for pf, is_del in [(f, 0) for f in prob_files] + [(f, 1) for f in trash_prob_files]:
                    parsed = _safe_read(pf)
                    if not parsed:
                        continue
                    fm, body = parsed
                    prid = fm.get("id")
                    if not prid:
                        continue
                    secs = extract_problem_sections(body)
                    rel = pf.relative_to(root).as_posix()
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO problems
                        (id, title, phenomenon, root_cause, solution, status, project_id, severity, created_at, updated_at, resolved_at, is_deleted, deleted_at, file_path)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            prid,
                            fm.get("title", pf.stem),
                            secs["phenomenon"],
                            secs["root_cause"],
                            secs["solution"],
                            fm.get("status", "open"),
                            fm.get("project_id") or None,
                            fm.get("severity", "medium"),
                            fm.get("created_at", ts_now),
                            fm.get("updated_at", ts_now),
                            fm.get("resolved_at") or None,
                            is_del,
                            ts_now if is_del else None,
                            rel,
                        ),
                    )
                    if not is_del:
                        ProblemRepo.sync_fts(
                            conn, prid, fm.get("title", ""), secs["phenomenon"], secs["root_cause"], secs["solution"]
                        )
                        problems_bodies.append((prid, body))
                    counts["problems"] += 1

                # Step 5 & 6 & 9: Records, Inbox & Trash records
                rec_sources: list[tuple[Path, int, bool]] = (
                    [(f, 0, False) for f in (root / "records").rglob("*.md")]
                    + [(f, 0, True) for f in (root / "inbox").glob("*.md")]
                    + [(f, 1, False) for f in (root / "trash" / "records").glob("*.md")]
                )
                record_bodies: list[tuple[str, str]] = []
                attachment_record_map: dict[str, str] = {}

                for rf, is_del, is_inbox in rec_sources:
                    parsed = _safe_read(rf)
                    if not parsed:
                        continue
                    fm, body = parsed
                    rid = fm.get("id")
                    if not rid:
                        continue
                    rel = rf.relative_to(root).as_posix()
                    status = fm.get("status") or ("inbox" if is_inbox else "active")
                    rec_date = fm.get("record_date") or (
                        rf.parent.name if re.match(r"^\d{4}-\d{2}-\d{2}$", rf.parent.name) else ts_now[:10]
                    )
                    proj_id = fm.get("project_id") or None
                    task_id = fm.get("task_id") or None
                    prob_id = fm.get("problem_id") or None

                    conn.execute(
                        """
                        INSERT OR REPLACE INTO records
                        (id, type, title, project_id, task_id, problem_id, status, source, record_date, is_deleted, deleted_at, created_at, updated_at, file_path)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            rid,
                            fm.get("type", "inbox" if is_inbox else "note"),
                            fm.get("title", ""),
                            proj_id,
                            task_id,
                            prob_id,
                            status,
                            fm.get("source", "inbox" if is_inbox else "manual"),
                            rec_date,
                            is_del,
                            ts_now if is_del else None,
                            fm.get("created_at", ts_now),
                            fm.get("updated_at", ts_now),
                            rel,
                        ),
                    )
                    tags = [str(t) for t in (fm.get("tags") or [])]
                    synced_tags = TagRepo.sync_record_tags(conn, rid, tags, ts_now)
                    for att_id in [*(fm.get("attachments") or []), *ATT_URL.findall(body)]:
                        if attachment_record_map.setdefault(str(att_id), rid) != rid:
                            raise AppError("E-4007", "附件关联多个记录，索引保持原样", status_code=409)
                    if not is_del:
                        RecordRepo.sync_fts(conn, rid, fm.get("title", ""), body, synced_tags)
                        record_bodies.append((rid, body))
                    counts["records"] += 1

                # Step 7: Reports
                rep_files = list((root / "reports").rglob("*.md")) + list(
                    (root / "projects").glob("*/summaries/*.md")
                )
                rep_files.extend((root / "trash/projects").glob("*/summaries/*.md"))
                for rep_f in rep_files:
                    parsed = _safe_read(rep_f)
                    if not parsed:
                        continue
                    fm, body = parsed
                    if fm.get("type") != "report":
                        continue
                    rep_id = fm.get("id")
                    if not rep_id:
                        continue
                    rel = rep_f.relative_to(root).as_posix()
                    rep_type = fm.get("report_type", "daily")
                    rep_date = fm.get("report_date", ts_now[:10])
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO report_metadata
                        (id, type, report_date, start_date, end_date, project_id, version, status, file_path, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            rep_id,
                            rep_type,
                            rep_date,
                            fm.get("start_date") or None,
                            fm.get("end_date") or None,
                            fm.get("project_id") or None,
                            int(fm.get("version", 1)),
                            fm.get("status", "draft"),
                            rel,
                            fm.get("created_at", ts_now),
                            fm.get("updated_at", ts_now),
                        ),
                    )
                    ReportRepo.sync_fts(conn, rep_id, f"{rep_type} {rep_date}", body)
                    counts["reports"] += 1

                # Step 8: Knowledge Articles
                ka_files = (
                    [(f, 0) for f in (root / "knowledge").rglob("*.md")]
                    + [(f, 1) for f in (root / "trash" / "knowledge").glob("*.md")]
                )
                ka_bodies: list[tuple[str, str]] = []
                for kf, is_del in ka_files:
                    parsed = _safe_read(kf)
                    if not parsed:
                        continue
                    fm, body = parsed
                    kid = fm.get("id")
                    if not kid:
                        continue
                    rel = kf.relative_to(root).as_posix()
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO knowledge_articles
                        (id, type, title, project_id, reading_status, source_url, created_at, updated_at, is_deleted, deleted_at, file_path)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            kid,
                            fm.get("type", "article"),
                            fm.get("title", kf.stem),
                            fm.get("project_id") or None,
                            fm.get("reading_status", "unread"),
                            fm.get("source_url", ""),
                            fm.get("created_at", ts_now),
                            fm.get("updated_at", ts_now),
                            is_del,
                            ts_now if is_del else None,
                            rel,
                        ),
                    )
                    tags = [str(t) for t in (fm.get("tags") or [])]
                    synced_tags = TagRepo.sync_knowledge_tags(conn, kid, tags, ts_now)
                    if not is_del:
                        KnowledgeRepo.sync_fts(conn, kid, fm.get("title", ""), body, synced_tags)
                        ka_bodies.append((kid, body))
                    counts["knowledge_articles"] += 1

                # Step 11: Rebuild wikilinks after all entities exist in SQLite
                for rid, body in record_bodies:
                    WikilinkRepo.sync_links(conn, "record", rid, body, ts_now)
                for kid, body in ka_bodies:
                    WikilinkRepo.sync_links(conn, "knowledge", kid, body, ts_now)
                for prid, body in problems_bodies:
                    WikilinkRepo.sync_links(conn, "problem", prid, body, ts_now)

                # Step 12: Rebuild attachments
                for af in (root / "attachments").rglob("*"):
                    if not af.is_file() or ".tmp" in af.name or ".conflict-" in af.name:
                        continue
                    att_id = af.stem
                    ext = af.suffix.lower()
                    mime = DEFAULT_MIME_BY_EXT.get(ext) or mimetypes.guess_type(af.name)[0] or "application/octet-stream"
                    rel = af.relative_to(root).as_posix()
                    old = previous.get(att_id, {})
                    if old.get("file_path") != rel:
                        old = {}
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO attachments
                        (id, record_id, original_name, stored_name, file_path, mime_type, size_bytes, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            att_id,
                            attachment_record_map.get(att_id),
                            old.get("original_name", af.name),
                            af.name,
                            rel,
                            old.get("mime_type", mime),
                            af.stat().st_size,
                            old.get("created_at", ts_now),
                        ),
                    )
                    counts["attachments"] += 1

                # Step 13: Rebuild record_versions
                for vf in (root / "versions").rglob("v*.md"):
                    if not vf.is_file():
                        continue
                    m_ver = re.match(r"^v(\d+)$", vf.stem)
                    if not m_ver:
                        continue
                    ver_num = int(m_ver.group(1))
                    ent_id = vf.parent.name
                    parsed = _safe_read(vf)
                    etype = "record"
                    created_at = ts_now
                    if parsed:
                        fm, _ = parsed
                        if fm.get("type") == "report":
                            etype = "report"
                        elif fm.get("type") in ("memory", "article"):
                            etype = "knowledge"
                        created_at = fm.get("updated_at") or ts_now
                    rel = vf.relative_to(root).as_posix()
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO record_versions
                        (entity_type, record_id, version_number, file_path, change_summary, source, created_at)
                        VALUES (?, ?, ?, ?, '从快照恢复', 'manual-edited', ?)
                        """,
                        (etype, ent_id, ver_num, rel, created_at),
                    )
                    counts["versions"] += 1

                # Preserve original identities only for surviving endpoints, never infer new links.
                conn.execute("""
                    INSERT INTO record_relations (id, record_id, target_type, target_id, created_at)
                    SELECT l.id, l.record_id, l.target_type, l.target_id, l.created_at
                    FROM temp.rebuild_legacy_links l JOIN records r ON r.id = l.record_id
                    WHERE (l.target_type='task' AND EXISTS (SELECT 1 FROM tasks WHERE id=l.target_id))
                       OR (l.target_type='project' AND EXISTS (SELECT 1 FROM projects WHERE id=l.target_id))
                       OR (l.target_type='problem' AND EXISTS (SELECT 1 FROM problems WHERE id=l.target_id))
                """)
                conn.execute("DROP TABLE temp.rebuild_legacy_links")
                conn.execute("""INSERT INTO wikilinks(source_type,source_id,target_type,target_id,target_title,created_at)
                    SELECT 'project',p.id,'knowledge',k.id,k.title,l.created_at
                    FROM temp.rebuild_project_links l JOIN projects p ON p.id=l.source_id
                    JOIN knowledge_articles k ON k.id=l.target_id WHERE k.project_id IS NOT p.id""")
                conn.execute("DROP TABLE temp.rebuild_project_links")

            elapsed_ms = int((time.monotonic() - start_t) * 1000)
            logger.info("SQLite index rebuilt", extra={"data": {**counts, "duration_ms": elapsed_ms}})
            return {**counts, "errors": errors, "duration_ms": elapsed_ms,
                    "rebuilt": True, "dangling_relations": []}
        finally:
            self.db.rebuilding = False

    def cleanup_trash(self, older_than_days: int = 30) -> dict[str, Any]:
        from app.services.trash_service import TrashService
        return TrashService(self.db, self.settings).cleanup(older_than_days)

    def _backups_dir(self) -> Path:
        """Return and ensure the local backup archives directory under data_path."""
        backups_dir = self.settings.data_path / "backups"
        backups_dir.mkdir(parents=True, exist_ok=True)
        return backups_dir

    def _validate_archive_name(self, filename: str) -> Path:
        """Validate archive filename format and resolve safely under backups_dir."""
        if not isinstance(filename, str) or not _ARCHIVE_NAME_RE.match(filename):
            raise AppError("E-4003", "非法备份文件名", status_code=400, detail=str(filename))
        root = self._backups_dir()
        if root.is_symlink() or (root / filename).is_symlink():
            raise AppError("E-4003", "备份路径不能包含符号链接", status_code=403)
        return safe_join(root, filename)

    def _next_archive_path(self, *, scheduled: bool = False) -> Path:
        """Generate a unique, lexicographically monotonic archive path."""
        stamp = now_dt(self.settings.tz).strftime("%Y%m%d-%H%M%S")
        suffix = "-auto" if scheduled else ""
        counter = 1
        while True:
            candidate = self._validate_archive_name(f"worklog-backup-{stamp}-{counter:03d}{suffix}.zip")
            if not candidate.exists():
                return candidate
            counter += 1

    def list_local_backups(self) -> list[dict[str, Any]]:
        """List local backup ZIP archives sorted newest first."""
        backups_dir = self._backups_dir()
        tz = get_tz(self.settings.tz)
        entries: list[tuple[float, str, int]] = []
        for path in backups_dir.iterdir():
            if not path.is_file() or not _ARCHIVE_NAME_RE.match(path.name):
                continue
            st = path.stat()
            entries.append((st.st_mtime, path.name, st.st_size))
        entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [
            {
                "filename": name,
                "size_bytes": size_bytes,
                "created_at": datetime.fromtimestamp(mtime, tz).isoformat(timespec="seconds"),
            }
            for mtime, name, size_bytes in entries
        ]

    def prune_local_backups(self, max_keep: int, *, protect: str | None = None) -> list[str]:
        """Keep the newest max_keep archives and delete older ones."""
        keep_count = max(0, int(max_keep))
        archives = self.list_local_backups()
        if protect is not None and not any(row["filename"] == protect for row in archives[:keep_count]):
            raise AppError("E-4009", "新快照不在留存范围，请核对系统时间和备份目录", status_code=409)
        if protect is not None:
            with self.open_local_backup(protect) as stream:
                has_content = self._check_content(stream)
            if not has_content:
                for item in archives[keep_count:]:
                    with self.open_local_backup(item["filename"]) as old:
                        if self._check_content(old):
                            raise AppError("E-4009", "空快照不能轮换有内容的旧包", 409)
        removed: list[str] = []
        for item in archives[keep_count:]:
            target = self._validate_archive_name(item["filename"])
            if target.is_file():
                target.unlink()
                removed.append(item["filename"])
        if removed:
            logger.info("Pruned local backup archives", extra={"data": {"removed": removed}})
        return removed

    def create_local_backup(self, max_keep: int | None = None) -> dict[str, Any]:
        """Export current worklog to a local ZIP archive and apply retention pruning."""
        from app.services.sync_service import SyncService

        with _LOCAL_BACKUP_LOCK, SyncService(self.db, self.settings)._sync_lock("backup.manual"):
            return self._create_archive(max_keep)

    def _create_archive(self, max_keep: int | None, scheduled_day: str | None = None) -> dict[str, Any]:
        with self.db.maintenance_gate.writer_guard("backup.create_local_backup"), _LOCAL_BACKUP_LOCK:
            effective_keep = max_keep if max_keep is not None else self.get_backup_schedule(
                for_execution=True
            )["auto_backup_keep"]
            if type(effective_keep) is not int or not 1 <= effective_keep <= 90:
                raise AppError("E-4009", "备份保留份数无效，已停止轮换", 409)
            # Publish only a complete, synced ZIP. A competing writer cannot replace it.
            folder = self._backups_dir()
            if folder.is_symlink():
                raise AppError("E-4003", "备份目录不能是符号链接", status_code=403)
            temp = tempfile.NamedTemporaryFile(dir=folder, suffix=".tmp", delete=False)
            try:
                with temp:
                    self.write_verified_zip(temp)
                    os.fsync(temp.fileno())
                if scheduled_day:
                    with open(temp.name, "rb") as stream:
                        digest = hashlib.file_digest(stream, "sha256").hexdigest()
                for _ in range(10):
                    target = self._next_archive_path(scheduled=bool(scheduled_day))
                    if scheduled_day:
                        # Persist intent before publishing. A crash after link must not rotate a second ZIP.
                        with self.db.transaction() as conn:
                            NotificationRepo.set_config_values(
                                conn, {_PENDING_ZIP: f"{scheduled_day}:{target.name}:{digest}"},
                                now_iso(self.settings.tz),
                            )
                    try:
                        os.link(temp.name, target)
                        break
                    except FileExistsError:
                        continue
                else:
                    raise AppError("E-4007", "备份目录写入冲突，请稍后重试", status_code=409)
            finally:
                Path(temp.name).unlink(missing_ok=True)
            fsync_dir(target.parent)
            pruned = self.prune_local_backups(effective_keep, protect=target.name)
            st = target.stat()
            created_at = datetime.fromtimestamp(st.st_mtime, get_tz(self.settings.tz)).isoformat(
                timespec="seconds"
            )
            logger.info(
                "Local backup archive created",
                extra={"data": {"filename": target.name, "size_bytes": st.st_size, "pruned": pruned}},
            )
            return {
                "filename": target.name,
                "size_bytes": st.st_size,
                "created_at": created_at,
                "pruned": pruned,
            }

    def read_local_backup(self, filename: str) -> tuple[str, bytes]:
        with self.open_local_backup(filename) as stream:
            return filename, stream.read()

    def open_local_backup(self, filename: str) -> BinaryIO:
        target = self._validate_archive_name(filename)
        if not target.is_file():
            raise AppError("E-2001", "备份文件不存在", status_code=404, detail=filename)
        return target.open("rb")

    def delete_local_backup(self, filename: str) -> None:
        """Delete an existing local backup archive."""
        with self.db.maintenance_gate.writer_guard("backup.delete_local_backup"), _LOCAL_BACKUP_LOCK:
            target = self._validate_archive_name(filename)
            if not target.is_file():
                raise AppError("E-2001", "备份文件不存在", status_code=404, detail=filename)
            target.unlink()
            logger.info("Local backup archive deleted", extra={"data": {"filename": target.name}})

    def restore_local_backup(
        self,
        filename: str,
        *,
        mode: str = "merge",
        confirm_replace: bool = False,
        tx_id: str | None = None,
        target_worklog_dir: Path | None = None,
        allow_production_overwrite: bool = False,
    ) -> dict[str, Any]:
        """Restore worklog files and rebuild SQLite index from a local backup archive."""
        from app.services.import_tx_service import ImportTxService

        eff_wl, _ = assert_safe_workspace_target(
            self.settings,
            operation="restore_local_backup",
            target_worklog_dir=target_worklog_dir,
            require_explicit_target=True,
            require_same_workspace=True,
            allow_production_overwrite=allow_production_overwrite,
        )
        with self.open_local_backup(filename) as data:
            return ImportTxService(self.db, self.settings).run_zip_import(
                data,
                mode=mode,
                confirm_replace=confirm_replace,
                tx_id=tx_id,
                target_worklog_dir=eff_wl,
                allow_production_overwrite=allow_production_overwrite,
                operation="restore_local_backup",
            )

    def get_backup_schedule(self, *, for_execution: bool = False) -> dict[str, Any]:
        """Return persisted automatic backup schedule configuration."""
        with self.db.read_conn() as conn:
            cfg = NotificationRepo.get_config_map(conn, _BACKUP_SCHEDULE_KEYS)
        if for_execution:
            if not re.fullmatch(r"[1-9]|[1-8][0-9]|90", cfg.get("auto_backup_keep", "7")):
                raise AppError("E-4009", "自动备份保留份数无效，已暂停轮换", status_code=409)
        try:
            keep_val = max(1, min(90, int(cfg.get("auto_backup_keep", "7"))))
        except ValueError:
            keep_val = 7
        return {
            "auto_backup_enabled": cfg.get("auto_backup_enabled", "false").lower() == "true",
            "auto_backup_time": cfg.get("auto_backup_time", "03:00"),
            "auto_backup_keep": keep_val,
            "last_auto_backup_date": cfg.get("last_auto_backup_date", ""),
        }

    def update_backup_schedule(
        self, enabled: bool, backup_time: str, keep: int
    ) -> dict[str, Any]:
        """Persist automatic backup schedule settings in app_config."""
        ts = now_iso(self.settings.tz)
        pairs = {
            "auto_backup_enabled": "true" if enabled else "false",
            "auto_backup_time": backup_time,
            "auto_backup_keep": str(keep),
        }
        with _LOCAL_BACKUP_LOCK, self.db.transaction() as conn:
            NotificationRepo.set_config_values(conn, pairs, ts)
        return self.get_backup_schedule()

    def _recover_scheduled_zip(self, today: str, keep: int) -> bool:
        with self.db.read_conn() as conn:
            pending = NotificationRepo.get_config_map(conn, [_PENDING_ZIP]).get(_PENDING_ZIP)
        if not pending:
            return False
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}:worklog-backup-[0-9]{8}-[0-9]{6}-[0-9]{3,}-auto\.zip:[a-f0-9]{64}", pending):
            raise AppError("E-4009", "自动备份发布记录无效，请核对备份目录", status_code=409)
        day, name, digest = pending.split(":")
        if day != today:
            return False
        target = self._validate_archive_name(name)
        if not target.exists():
            return False  # The intent was committed but the hard link was not published.
        with self.open_local_backup(name) as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise AppError("E-4009", "待确认的自动备份摘要不符，已停止轮换", status_code=409)
        fsync_dir(target.parent)
        self.prune_local_backups(keep, protect=name)
        return True

    def run_scheduled_backup(self, now_override: datetime | None = None) -> dict[str, Any]:
        """Run once on or after the configured minute, never backfilling prior days."""
        from app.plugins.install_tx import plugin_lock
        from app.services.sync_service import SyncService

        with (
            self.db.maintenance_gate.writer_guard("backup.run_scheduled_backup"),
            plugin_lock(self.settings, shared=True),
            _LOCAL_BACKUP_LOCK,
        ):
            sched = self.get_backup_schedule(for_execution=True)
            dt = now_override or now_dt(self.settings.tz)
            if dt.tzinfo is not None:
                dt = dt.astimezone(get_tz(self.settings.tz))
            today = dt.date().isoformat()
            at = sched["auto_backup_time"]
            if (
                not sched["auto_backup_enabled"]
                or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", at)
                or dt.strftime("%H:%M") < at
                or sched["last_auto_backup_date"] >= today
            ):
                return {"triggered": False}

            keep = sched["auto_backup_keep"]
            with SyncService(self.db, self.settings)._sync_lock("backup.scheduled"):
                if self._recover_scheduled_zip(today, keep):
                    result = {"triggered": False, "recovered": True}
                else:
                    result = {"triggered": True, "backup": self._create_archive(keep, today)}
                with self.db.transaction() as conn:
                    NotificationRepo.set_config_values(
                        conn, {"last_auto_backup_date": today}, now_iso(self.settings.tz)
                    )
                    conn.execute("DELETE FROM app_config WHERE key = ?", (_PENDING_ZIP,))
                return result

    def _drills(self, conn):
        raw = NotificationRepo.get_config_map(conn, ["auto_backup_drills"])
        try:
            rows = json.loads(raw.get("auto_backup_drills", "[]"))
            if isinstance(rows, list) and all(isinstance(row, dict) and
                    isinstance(row.get("verified"), bool) and
                    all(isinstance(row.get(k), str) for k in ("time", "filename", "sha256"))
                    for row in rows):
                return rows[:20]
        except ValueError:
            pass
        raise AppError("E-4009", "演练记录异常，请先核查", 409)

    def drill_history(self):
        with self.db.read_conn() as conn:
            return self._drills(conn)

    def run_drill(self, filename, expected_sha256=None):
        from app.services.system_backup_service import SYSTEM_ARCHIVE_NAME_RE, SystemBackupService

        if not SYSTEM_ARCHIVE_NAME_RE.fullmatch(filename):
            raise AppError("E-2001", "找不到对应的加密恢复点", 404)
        result = None
        try:
            result = SystemBackupService(self.db, self.settings).rehearse(filename, expected_sha256)
            return result
        finally:
            ts = now_iso(self.settings.tz)
            row = {"time": ts, "filename": filename, "verified": bool(result and result["verified"]),
                   "sha256": result["sha256"] if result else ""}
            with self.db.transaction() as conn:
                history = [row, *self._drills(conn)[:19]]
                NotificationRepo.set_config_values(conn, {"auto_backup_drills": json.dumps(history)}, ts)

    def list_system_backups(self) -> list[dict[str, Any]]:
        """List encrypted full-system backup archives ordered newest first."""
        from app.services.system_backup_service import SystemBackupService

        return SystemBackupService(self.db, self.settings).list_system_backups()

    def create_system_backup(
        self,
        backup_key: str | None = None,
        *,
        retention_keep: int | None = None,
    ) -> dict[str, Any]:
        """Create an encrypted, verified full-system backup archive."""
        from app.services.system_backup_service import SystemBackupService

        return SystemBackupService(self.db, self.settings).create_system_backup(
            backup_key,
            retention_keep=retention_keep,
        )

    def read_system_backup(self, filename: str) -> tuple[str, bytes]:
        """Read encrypted bytes of an existing system backup archive."""
        from app.services.system_backup_service import SystemBackupService

        return SystemBackupService(self.db, self.settings).read_system_backup(filename)

    def verify_system_backup(
        self,
        filename: str,
        backup_key: str | None = None,
    ) -> dict[str, Any]:
        """Decrypt and verify integrity of a stored full-system backup archive."""
        from app.services.system_backup_service import SystemBackupService

        svc = SystemBackupService(self.db, self.settings)
        _, blob = svc.read_system_backup(filename)
        report = svc.inspect_system_backup(blob, backup_key)
        report["sha256"] = hashlib.sha256(blob).hexdigest()
        return {k: v for k, v in report.items() if k not in ("worklog_manifest", "logical_sha256")}
