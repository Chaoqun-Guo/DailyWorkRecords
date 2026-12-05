"""Data integrity check service (F-80)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.config import Settings
from app.database import Database
from app.utils.markdown_utils import parse_markdown


class IntegrityService:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    def check(self) -> dict[str, Any]:
        root = self.settings.root_path
        missing_files: list[dict[str, str]] = []
        indexed_paths: set[str] = set()
        broken_relations: list[dict[str, str]] = []
        corrupted_frontmatter: list[dict[str, str]] = []

        with self.db.read_conn() as conn:
            for tbl, etype in (
                ("records", "record"),
                ("tasks", "task"),
                ("projects", "project"),
                ("problems", "problem"),
                ("knowledge_articles", "knowledge"),
                ("report_metadata", "report"),
            ):
                rows = conn.execute(f"SELECT id, file_path FROM {tbl}").fetchall()
                for r in rows:
                    fp = r["file_path"]
                    indexed_paths.add(fp)
                    full = root / fp
                    if not full.is_file():
                        missing_files.append({"entity_type": etype, "id": r["id"], "file_path": fp})

            # Broken relations
            bad_proj = conn.execute(
                "SELECT id FROM records WHERE is_deleted = 0 AND project_id IS NOT NULL "
                "AND project_id NOT IN (SELECT id FROM projects WHERE is_deleted = 0)"
            ).fetchall()
            for r in bad_proj:
                broken_relations.append({"record_id": r["id"], "reason": "missing_project"})

        # Scan disk markdown files (excluding versions and conflict backups)
        disk_md_files: list[str] = []
        for sub in ("records", "inbox", "tasks", "projects", "problems", "reports", "knowledge", "trash"):
            sub_dir = root / sub
            if not sub_dir.is_dir():
                continue
            for p in sub_dir.rglob("*.md"):
                if ".tmp" in p.name or ".conflict-" in p.name:
                    continue
                if p.name == "milestones.md" and sub == "projects":
                    continue
                rel = p.relative_to(root).as_posix()
                try:
                    fm, _ = parse_markdown(p.read_text(encoding="utf-8"))
                except Exception as exc:
                    disk_md_files.append(rel)
                    corrupted_frontmatter.append({"file_path": rel, "error": str(exc)})
                    continue
                if sub == "projects" and p.parent.name == "summaries" and fm.get("type") == "summary":
                    continue
                disk_md_files.append(rel)

        unindexed = sorted(set(disk_md_files) - indexed_paths)
        is_consistent = (
            not missing_files
            and not unindexed
            and not broken_relations
            and not corrupted_frontmatter
        )
        return {
            "is_consistent": is_consistent,
            "total_md_files": len(disk_md_files),
            "missing_files_in_disk": missing_files,
            "unindexed_files_in_disk": unindexed,
            "broken_relations": broken_relations,
            "corrupted_frontmatter": corrupted_frontmatter,
        }
