"""ZIP export/import, 16-step SQLite rebuild from Markdown, and trash cleanup service."""

from __future__ import annotations

import io
import logging
import mimetypes
import re
import shutil
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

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
from app.utils.file_utils import atomic_write_bytes, ensure_worklog_dirs, safe_join
from app.utils.markdown_utils import extract_problem_sections, parse_markdown
from app.utils.security_utils import DEFAULT_MIME_BY_EXT
from app.utils.time_utils import get_tz, now_dt, now_iso

logger = logging.getLogger("worklog.services.backup")

_MILESTONE_LINE_RE = re.compile(
    r"^- \[(?P<mark>[ xX])\] (?P<title>.+?) \(id=(?P<id>[^,]+), status=(?P<status>[^,\)]+)(?:, src=(?P<src>[^,\)]+))?(?:, target=(?P<target>[^\)]+))?\)$"
)
_ARCHIVE_NAME_RE = re.compile(r"\Aworklog-backup-[A-Za-z0-9_-]+\.zip\Z")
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
        with self.db.maintenance_gate.writer_guard("backup.export_zip"):
            root = self.settings.root_path
            ensure_worklog_dirs(root)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for p in sorted(root.rglob("*")):
                    if not p.is_file():
                        continue
                    if ".tmp" in p.name or ".sync" in p.parts:
                        continue
                    rel = p.relative_to(root).as_posix()
                    zf.write(p, arcname=rel)
            ts_name = now_dt(self.settings.tz).strftime("%Y%m%d-%H%M%S")
            filename = f"worklog-backup-{ts_name}.zip"
            logger.info("Backup ZIP exported", extra={"data": {"filename": filename}})
            return filename, buf.getvalue()

    def import_zip(
        self,
        data: bytes,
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

    def rebuild_index(self) -> dict[str, Any]:
        """16-step full SQLite + FTS5 rebuild from canonical Markdown files."""
        start_t = time.monotonic()
        root, _ = assert_safe_workspace_target(
            self.settings,
            operation="rebuild_index",
            require_explicit_target=False,
            require_same_workspace=True,
        )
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
            self.db.init_schema()
            ensure_auth_initialized(self.db, self.settings)

            ts_now = now_iso(self.settings.tz)

            with self.db.transaction() as conn:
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
                        return parse_markdown(p.read_text(encoding="utf-8"))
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
                    RecordRepo.sync_relations(conn, rid, proj_id, task_id, prob_id, ts_now)
                    for att_id in (fm.get("attachments") or []):
                        attachment_record_map[str(att_id)] = rid
                    if not is_del:
                        RecordRepo.sync_fts(conn, rid, fm.get("title", ""), body, synced_tags)
                        record_bodies.append((rid, body))
                    counts["records"] += 1

                # Step 7: Reports
                rep_files = list((root / "reports").rglob("*.md")) + list(
                    (root / "projects").glob("*/summaries/*.md")
                )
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
                    if not af.is_file() or ".tmp" in af.name:
                        continue
                    att_id = af.stem
                    ext = af.suffix.lower()
                    mime = DEFAULT_MIME_BY_EXT.get(ext) or mimetypes.guess_type(af.name)[0] or "application/octet-stream"
                    rel = af.relative_to(root).as_posix()
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO attachments
                        (id, record_id, original_name, stored_name, file_path, mime_type, size_bytes, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            att_id,
                            attachment_record_map.get(att_id),
                            af.name,
                            af.name,
                            rel,
                            mime,
                            af.stat().st_size,
                            ts_now,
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

            elapsed_ms = int((time.monotonic() - start_t) * 1000)
            logger.info("SQLite index rebuilt", extra={"data": {**counts, "duration_ms": elapsed_ms}})
            return {**counts, "errors": errors, "duration_ms": elapsed_ms}
        finally:
            self.db.rebuilding = False

    def cleanup_trash(self, older_than_days: int = 30) -> dict[str, Any]:
        with self.db.maintenance_gate.writer_guard("backup.cleanup_trash"):
            cutoff = (now_dt(self.settings.tz) - timedelta(days=older_than_days)).isoformat()
        removed = 0
        tbl_meta = {
            "records": ("record", "records_fts"),
            "tasks": ("task", "tasks_fts"),
            "projects": ("project", None),
            "problems": ("problem", "problems_fts"),
            "knowledge_articles": ("knowledge", "knowledge_fts"),
        }
        with self.db.transaction() as conn:
            for tbl, (etype, fts_tbl) in tbl_meta.items():
                if older_than_days == 0:
                    rows = conn.execute(
                        f"SELECT id, file_path FROM {tbl} WHERE is_deleted = 1"
                    ).fetchall()
                else:
                    rows = conn.execute(
                        f"SELECT id, file_path FROM {tbl} WHERE is_deleted = 1 AND (deleted_at IS NULL OR deleted_at <= ?)",
                        (cutoff,),
                    ).fetchall()
                for r in rows:
                    rid = r["id"]
                    target = safe_join(self.settings.root_path, r["file_path"])
                    if tbl == "projects":
                        pdir = target.parent
                        if pdir.is_dir():
                            shutil.rmtree(pdir)
                    elif target.is_file():
                        target.unlink()
                    ver_dir = self.settings.root_path / "versions" / rid
                    if ver_dir.is_dir():
                        shutil.rmtree(ver_dir)
                    if fts_tbl:
                        conn.execute(f"DELETE FROM {fts_tbl} WHERE id = ?", (rid,))
                    if etype in ("record", "knowledge", "report"):
                        conn.execute(
                            "DELETE FROM share_links WHERE entity_type = ? AND entity_id = ?",
                            (etype, rid),
                        )
                    conn.execute(
                        "DELETE FROM record_versions WHERE entity_type = ? AND record_id = ?",
                        (etype, rid),
                    )
                    conn.execute(
                        "DELETE FROM wikilinks WHERE source_type = ? AND source_id = ?",
                        (etype, rid),
                    )
                    conn.execute(f"DELETE FROM {tbl} WHERE id = ?", (rid,))
                    removed += 1
        return {"removed": removed, "older_than_days": older_than_days}

    def _backups_dir(self) -> Path:
        """Return and ensure the local backup archives directory under data_path."""
        backups_dir = self.settings.data_path / "backups"
        backups_dir.mkdir(parents=True, exist_ok=True)
        return backups_dir

    def _validate_archive_name(self, filename: str) -> Path:
        """Validate archive filename format and resolve safely under backups_dir."""
        if not isinstance(filename, str) or not _ARCHIVE_NAME_RE.match(filename):
            raise AppError("E-4003", "非法备份文件名", status_code=400, detail=str(filename))
        return safe_join(self._backups_dir(), filename)

    def _next_archive_path(self) -> Path:
        """Generate a unique, lexicographically monotonic archive path."""
        stamp = now_dt(self.settings.tz).strftime("%Y%m%d-%H%M%S")
        counter = 1
        while True:
            candidate = self._validate_archive_name(f"worklog-backup-{stamp}-{counter:03d}.zip")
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

    def prune_local_backups(self, max_keep: int) -> list[str]:
        """Keep the newest max_keep archives and delete older ones."""
        keep_count = max(0, int(max_keep))
        archives = self.list_local_backups()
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
        with self.db.maintenance_gate.writer_guard("backup.create_local_backup"):
            _, zip_bytes = self.export_zip()
            target = self._next_archive_path()
            atomic_write_bytes(target, zip_bytes)
            effective_keep = (
                max_keep if max_keep is not None else self.get_backup_schedule()["auto_backup_keep"]
            )
            pruned = self.prune_local_backups(effective_keep)
            st = target.stat()
            created_at = datetime.fromtimestamp(st.st_mtime, get_tz(self.settings.tz)).isoformat(
                timespec="seconds"
            )
            logger.info(
                "Local backup archive created",
                extra={"data": {"filename": target.name, "size_bytes": len(zip_bytes), "pruned": pruned}},
            )
            return {
                "filename": target.name,
                "size_bytes": len(zip_bytes),
                "created_at": created_at,
                "pruned": pruned,
            }

    def read_local_backup(self, filename: str) -> tuple[str, bytes]:
        """Read bytes of an existing local backup archive."""
        target = self._validate_archive_name(filename)
        if not target.is_file():
            raise AppError("E-2001", "备份文件不存在", status_code=404, detail=filename)
        return target.name, target.read_bytes()

    def delete_local_backup(self, filename: str) -> None:
        """Delete an existing local backup archive."""
        with self.db.maintenance_gate.writer_guard("backup.delete_local_backup"):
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
        _, data = self.read_local_backup(filename)
        return ImportTxService(self.db, self.settings).run_zip_import(
            data,
            mode=mode,
            confirm_replace=confirm_replace,
            tx_id=tx_id,
            target_worklog_dir=eff_wl,
            allow_production_overwrite=allow_production_overwrite,
            operation="restore_local_backup",
        )

    def get_backup_schedule(self) -> dict[str, Any]:
        """Return persisted automatic backup schedule configuration."""
        with self.db.read_conn() as conn:
            cfg = NotificationRepo.get_config_map(conn, _BACKUP_SCHEDULE_KEYS)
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
        with self.db.transaction() as conn:
            NotificationRepo.set_config_values(conn, pairs, ts)
        return self.get_backup_schedule()

    def run_scheduled_backup(self, now_override: datetime | None = None) -> dict[str, Any]:
        """Execute scheduled daily local backup if enabled, at target HH:MM, and not yet run today."""
        with self.db.maintenance_gate.writer_guard("backup.run_scheduled_backup"):
            sched = self.get_backup_schedule()
            dt = now_override or now_dt(self.settings.tz)
            today = dt.date().isoformat()
            hhmm = dt.strftime("%H:%M")

            if (
                sched["auto_backup_enabled"]
                and hhmm == sched["auto_backup_time"]
                and sched["last_auto_backup_date"] != today
            ):
                backup_info = self.create_local_backup(max_keep=sched["auto_backup_keep"])
                with self.db.transaction() as conn:
                    NotificationRepo.set_config_values(
                        conn, {"last_auto_backup_date": today}, now_iso(self.settings.tz)
                    )
                return {"triggered": True, "backup": backup_info}
            return {"triggered": False}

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
        return {k: v for k, v in report.items() if k not in ("worklog_manifest", "logical_sha256")}
