"""Data integrity check service (F-80)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from app.config import Settings
from app.services.relation_audit import ATT_PATH_REF, ATT_URL, scan
from app.database import Database
from app.utils.markdown_utils import parse_markdown



def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# References survive a reversible project move. Missing files are checked separately.
PROJECT_TARGETS = """SELECT id FROM projects WHERE is_deleted = 0 OR
    (is_deleted = 1 AND deleted_at IS NOT NULL AND file_path = 'trash/projects/' || slug || '/README.md')"""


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
                f"AND project_id NOT IN ({PROJECT_TARGETS})"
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
                if p.name == "milestones.md" and (sub == "projects" or p.is_relative_to(root / "trash/projects")):
                    continue
                rel = p.relative_to(root).as_posix()
                try:
                    fm, _ = parse_markdown(p.read_text(encoding="utf-8"))
                except Exception as exc:
                    disk_md_files.append(rel)
                    corrupted_frontmatter.append({"file_path": rel, "error": str(exc)})
                    continue
                if (sub == "projects" or p.is_relative_to(root / "trash/projects")) and p.parent.name == "summaries" and fm.get("type") == "summary":
                    continue
                disk_md_files.append(rel)

        dangling, _ = scan(root)
        broken_relations.extend(dangling)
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
            "dangling_relations": dangling,
            "corrupted_frontmatter": corrupted_frontmatter,
        }

    def check_strict(
        self,
        *,
        expected_manifest: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Strict multi-layer integrity verification without mutating or inferring historical data."""
        root = self.settings.root_path
        sqlite_integrity = "unknown"
        foreign_key_violations: list[dict[str, Any]] = []
        missing_files: list[dict[str, str]] = []
        indexed_paths: set[str] = set()
        broken_relations: list[dict[str, str]] = []
        corrupted_frontmatter: list[dict[str, str]] = []
        duplicate_ids: list[dict[str, Any]] = []
        missing_attachment_files: list[dict[str, Any]] = []
        unindexed_attachment_files: list[str] = []
        broken_attachment_refs: list[dict[str, str]] = []
        fts5_mismatches: list[dict[str, Any]] = []
        manifest_mismatches: list[dict[str, Any]] = []

        att_id_to_path: dict[str, str] = {}
        att_indexed_paths: set[str] = set()

        with self.db.read_conn() as conn:
            # Historical and explicitly confirmed links are advisory, not corruption.
            cross_project_links = []
            for kind, table in (("task", "tasks"), ("problem", "problems")):
                rows = conn.execute(
                    f"SELECT r.id, t.id FROM records r JOIN {table} t ON t.id=r.{kind}_id "
                    "WHERE r.is_deleted=0 AND t.is_deleted=0 AND r.project_id<>'' "
                    "AND t.project_id<>'' AND r.project_id<>t.project_id"
                )
                cross_project_links.extend({"record_id": r[0], "kind": kind, "target_id": r[1]} for r in rows)
            ic_rows = [row[0] for row in conn.execute("PRAGMA integrity_check").fetchall()]
            sqlite_integrity = "ok" if ic_rows == ["ok"] else "; ".join(str(x) for x in ic_rows)

            for fk_row in conn.execute("PRAGMA foreign_key_check").fetchall():
                foreign_key_violations.append(
                    {
                        "table": fk_row[0],
                        "rowid": fk_row[1],
                        "parent": fk_row[2],
                        "fkid": fk_row[3],
                    }
                )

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
                    full = (root / fp).resolve()
                    if not full.is_relative_to(root) or not full.is_file() or os.path.islink(root / fp):
                        missing_files.append({"entity_type": etype, "id": r["id"], "file_path": fp})

            # Semantic nullable-FK consistency
            for tbl, fk_col, ref_tbl, reason in (
                ("records", "project_id", "projects", "missing_project"),
                ("records", "task_id", "tasks", "missing_task"),
                ("records", "problem_id", "problems", "missing_problem"),
                ("tasks", "project_id", "projects", "task_missing_project"),
                ("problems", "project_id", "projects", "problem_missing_project"),
                ("knowledge_articles", "project_id", "projects", "knowledge_missing_project"),
            ):
                targets = PROJECT_TARGETS if ref_tbl == "projects" else f"SELECT id FROM {ref_tbl} WHERE is_deleted = 0"
                bad_rows = conn.execute(
                    f"SELECT id, {fk_col} AS ref_id FROM {tbl} "
                    f"WHERE is_deleted = 0 AND {fk_col} IS NOT NULL "
                    f"AND {fk_col} NOT IN ({targets})"
                ).fetchall()
                for r in bad_rows:
                    broken_relations.append({"entity_table": tbl, "id": r["id"], "ref_id": r["ref_id"], "reason": reason})

            # Attachment DB rows <-> physical files (never touch/repair original_name or created_at)
            att_rows = conn.execute(
                "SELECT id, record_id, file_path, size_bytes FROM attachments"
            ).fetchall()
            for r in att_rows:
                att_id = str(r["id"])
                rel_fp = str(r["file_path"])
                att_id_to_path[att_id] = rel_fp
                att_indexed_paths.add(rel_fp)
                full_att = (root / rel_fp).resolve()
                if (
                    not full_att.is_relative_to(root)
                    or os.path.islink(root / rel_fp)
                    or not full_att.is_file()
                    or full_att.stat().st_size <= 0
                ):
                    missing_attachment_files.append(
                        {"id": att_id, "record_id": r["record_id"], "file_path": rel_fp}
                    )

            # FTS5 active-record consistency
            fts_specs = (
                ("records", "records_fts", "WHERE is_deleted = 0"),
                ("knowledge_articles", "knowledge_fts", "WHERE is_deleted = 0"),
                ("problems", "problems_fts", "WHERE is_deleted = 0"),
                ("tasks", "tasks_fts", "WHERE is_deleted = 0"),
                ("report_metadata", "reports_fts", ""),
            )
            for base_tbl, fts_tbl, where_sql in fts_specs:
                base_ids = {
                    str(r[0]) for r in conn.execute(f"SELECT id FROM {base_tbl} {where_sql}").fetchall()
                }
                fts_ids = {
                    str(r[0]) for r in conn.execute(f"SELECT id FROM {fts_tbl}").fetchall()
                }
                missing_fts = sorted(base_ids - fts_ids)
                orphan_fts = sorted(fts_ids - base_ids)
                if missing_fts or orphan_fts:
                    fts5_mismatches.append(
                        {
                            "table": base_tbl,
                            "fts_table": fts_tbl,
                            "base_count": len(base_ids),
                            "fts_count": len(fts_ids),
                            "missing_in_fts": missing_fts[:20],
                            "orphan_in_fts": orphan_fts[:20],
                        }
                    )

        # Scan attachment files on disk
        att_dir = root / "attachments"
        disk_attachment_paths: set[str] = set()
        if att_dir.is_dir():
            for af in sorted(att_dir.rglob("*")):
                if not af.is_file() or os.path.islink(af):
                    continue
                if ".tmp" in af.name or af.name == ".DS_Store":
                    continue
                rel = af.relative_to(root).as_posix()
                disk_attachment_paths.add(rel)
        unindexed_attachment_files = sorted(disk_attachment_paths - att_indexed_paths)

        # Scan Markdown files: parse frontmatter, required metadata, duplicate IDs, and attachment refs
        disk_md_files: list[str] = []
        seen_ids: dict[tuple[str, str], str] = {}
        for sub in ("records", "inbox", "tasks", "projects", "problems", "reports", "knowledge", "trash"):
            sub_dir = root / sub
            if not sub_dir.is_dir():
                continue
            for p in sorted(sub_dir.rglob("*.md")):
                if ".tmp" in p.name or ".conflict-" in p.name or os.path.islink(p):
                    continue
                if p.name == "milestones.md" and (sub == "projects" or p.is_relative_to(root / "trash/projects")):
                    continue
                rel = p.relative_to(root).as_posix()
                try:
                    fm, body = parse_markdown(p.read_text(encoding="utf-8"))
                except Exception as exc:
                    disk_md_files.append(rel)
                    corrupted_frontmatter.append({"file_path": rel, "error": str(exc)})
                    continue

                if (sub == "projects" or p.is_relative_to(root / "trash/projects")) and p.parent.name == "summaries" and fm.get("type") == "summary":
                    continue

                disk_md_files.append(rel)
                ent_id = str(fm.get("id") or "").strip()
                if not ent_id:
                    corrupted_frontmatter.append({"file_path": rel, "error": "frontmatter 缺少有效 id 字段"})
                else:
                    if sub == "projects" and p.name == "README.md":
                        group = "project"
                    elif sub in ("records", "inbox"):
                        group = "record"
                    elif sub == "trash" and len(p.relative_to(sub_dir).parts) >= 2:
                        group = f"trash:{p.relative_to(sub_dir).parts[0]}"
                    else:
                        group = sub
                    if (group, ent_id) in seen_ids:
                        duplicate_ids.append(
                            {
                                "group": group,
                                "id": ent_id,
                                "first_file": seen_ids[(group, ent_id)],
                                "duplicate_file": rel,
                            }
                        )
                    else:
                        seen_ids[(group, ent_id)] = rel

                if not str(fm.get("created_at") or "").strip() and not str(fm.get("updated_at") or "").strip():
                    corrupted_frontmatter.append(
                        {"file_path": rel, "error": "frontmatter 缺少 created_at/updated_at 时间字段"}
                    )

                # Attachment ID refs in frontmatter + attachments/... URL refs in Markdown body
                fm_atts = fm.get("attachments") or []
                if isinstance(fm_atts, list):
                    for aid in fm_atts:
                        aid_s = str(aid).strip()
                        if not aid_s:
                            continue
                        mapped_rel = att_id_to_path.get(aid_s)
                        if not mapped_rel or not (root / mapped_rel).is_file():
                            broken_attachment_refs.append(
                                {"file_path": rel, "ref": aid_s, "reason": "missing_attachment_id"}
                            )

                for aid in ATT_URL.findall(body):
                    if aid not in att_id_to_path:
                        broken_attachment_refs.append(
                            {"file_path": rel, "ref": aid, "reason": "missing_attachment_id"})
                for match in ATT_PATH_REF.findall(body):
                    ref_full = (root / match).resolve()
                    if not ref_full.is_relative_to(root) or not ref_full.is_file():
                        broken_attachment_refs.append(
                            {"file_path": rel, "ref": match, "reason": "missing_attachment_file"}
                        )

        dangling, _ = scan(root)
        broken_relations.extend(dangling)
        unindexed = sorted(set(disk_md_files) - indexed_paths)

        if expected_manifest:
            for rel_p, meta in expected_manifest.items():
                full_p = (root / rel_p).resolve()
                if not full_p.is_relative_to(root) or not full_p.is_file():
                    manifest_mismatches.append({"file_path": rel_p, "reason": "missing_on_disk"})
                    continue
                actual_size = full_p.stat().st_size
                exp_size = meta.get("size") or meta.get("size_bytes")
                if exp_size is not None and actual_size != int(exp_size):
                    manifest_mismatches.append(
                        {"file_path": rel_p, "reason": "size_mismatch", "expected": exp_size, "actual": actual_size}
                    )
                    continue
                exp_sha = meta.get("sha256")
                if exp_sha:
                    actual_sha = _sha256_file(full_p)
                    if actual_sha != exp_sha:
                        manifest_mismatches.append(
                            {"file_path": rel_p, "reason": "sha256_mismatch", "expected": exp_sha, "actual": actual_sha}
                        )

        error_categories: list[str] = []
        if sqlite_integrity != "ok":
            error_categories.append("sqlite_integrity_error")
        if foreign_key_violations:
            error_categories.append("foreign_key_violation")
        if missing_files:
            error_categories.append("missing_files_in_disk")
        if unindexed:
            error_categories.append("unindexed_files_in_disk")
        if broken_relations:
            error_categories.append("broken_relations")
        if corrupted_frontmatter:
            error_categories.append("frontmatter_invalid")
        if duplicate_ids:
            error_categories.append("duplicate_entity_id")
        if missing_attachment_files:
            error_categories.append("attachment_missing")
        if unindexed_attachment_files:
            error_categories.append("attachment_unindexed")
        if broken_attachment_refs:
            error_categories.append("broken_attachment_ref")
        if fts5_mismatches:
            error_categories.append("fts5_mismatch")
        if manifest_mismatches:
            error_categories.append("manifest_mismatch")

        return {
            "cross_project_links": cross_project_links,
            "is_consistent": len(error_categories) == 0,
            "error_categories": error_categories,
            "sqlite_integrity": sqlite_integrity,
            "foreign_key_violations": foreign_key_violations,
            "total_md_files": len(disk_md_files),
            "missing_files_in_disk": missing_files,
            "unindexed_files_in_disk": unindexed,
            "broken_relations": broken_relations,
            "dangling_relations": dangling,
            "corrupted_frontmatter": corrupted_frontmatter,
            "duplicate_ids": duplicate_ids,
            "missing_attachment_files": missing_attachment_files,
            "unindexed_attachment_files": unindexed_attachment_files,
            "broken_attachment_refs": broken_attachment_refs,
            "fts5_mismatches": fts5_mismatches,
            "manifest_mismatches": manifest_mismatches,
        }

    def governance_preview(self):
        """Plan only. Unowned, reversible and historical relationships need human review."""
        audit = self.check_strict()
        groups = []

        def add(label, entries, action, severity="异常"):
            if not entries:
                return
            def pointer(row):
                if isinstance(row, str):
                    return row
                fields = ("entity_table", "entity_type", "id", "entity_id", "record_id", "file_path",
                          "reason", "ref_id", "missing_ref_id", "target_id", "table", "rowid", "fts_table")
                return " · ".join(str(row[k]) for k in fields if row.get(k) is not None) or "见严格检查"
            groups.append(dict(label=label, severity=severity, count=len(entries), action=action,
                               samples=[pointer(r) for r in entries[:50]]))

        if audit["sqlite_integrity"] != "ok":
            add("数据库完整性", ["SQLite"], "暂停写入，先验真历史加密备份，在隔离环境恢复原库。")
        for label, field, action in (
            ("外键失效", "foreign_key_violations", "核对原库及历史目标，保留未解析的关系。"),
            ("正文缺失", "missing_files_in_disk", "从验真备份找回同 ID 原件，核对版本和摘要。"),
            ("未索引正文", "unindexed_files_in_disk", "逐份比对文件头、原库和回收区，禁止直接覆盖。"),
            ("关系断开", "broken_relations", "核对主记录的目标与原件，优先找回来源，再确认是否解除关联。"),
            ("文件头损坏", "corrupted_frontmatter", "保留原件，隔离比较历史版本。"),
            ("标识重复", "duplicate_ids", "比较两个来源及所有引用，勿自动合并。"),
            ("附件缺失", "missing_attachment_files", "从原库及验真包找回附件，不猜测名称和时间。"),
            ("未登记附件", "unindexed_attachment_files", "比对原始清单、文件摘要与正文引用，保留文件。"),
            ("附件引用异常", "broken_attachment_refs", "按原始标识核对附件与正文，检查回收区。"),
            ("全文索引差异", "fts5_mismatches", "先验证原库与正文一致，再在隔离副本核对索引。"),
        ):
            add(label, audit[field], action)
        add("跨项目关联", audit["cross_project_links"], "核对是否为已确认的跨项目协作，保留合法关系。", "提示")
        with self.db.read_conn() as conn:
            conn.execute("BEGIN")
            unowned = conn.execute(
                "SELECT id FROM attachments WHERE record_id IS NULL OR record_id='' ORDER BY id"
            ).fetchall()
            add("无直接归属的附件", [r[0] for r in unowned],
                "可能为待插入附件或其他正文共用，核对所有引用，禁止据此删除。", "提示")
            for kind, table in (("task", "tasks"), ("problem", "problems"), ("record", "records")):
                rows = conn.execute(
                    f"SELECT m.id,m.source_id AS target_id FROM milestones m JOIN projects p ON p.id=m.project_id "
                    f"LEFT JOIN {table} t ON t.id=m.source_id AND t.is_deleted=0 AND t.project_id=m.project_id "
                    "WHERE m.source_type=? AND p.is_deleted=0 AND t.id IS NULL ORDER BY m.id", (kind,)
                ).fetchall()
                add("里程碑来源待核对 · "+kind, [dict(row) for row in rows],
                    "核对来源是否已移出或回收，保留独立里程碑及历史状态。", "提示")
            for kind, table in (("knowledge", "knowledge_articles"), ("problem", "problems"),
                                ("record", "records"), ("project", "projects")):
                rows = conn.execute(
                    f"SELECT w.source_id AS id,w.target_id FROM wikilinks w LEFT JOIN {table} t ON t.id=w.target_id "
                    "WHERE w.target_type=? AND w.target_id IS NOT NULL AND t.id IS NULL ORDER BY w.id", (kind,)
                ).fetchall()
                add("双链缺失目标 · "+kind, [dict(row) for row in rows],
                    "核对双链目标标识及历史版本，不按相同标题自动替换。", "提示")
            plans = self._plan_issues(conn)
        return {"read_only": True, "consistent": audit["is_consistent"], "groups": groups, "plans": plans}

    def _plan_issues(self, conn):
        from collections import defaultdict
        from app.exceptions import AppError
        from app.repositories.markdown_repo import MarkdownRepo
        from app.schemas.project import ProjectBaseline, ProjectPlan
        from app.services.project_activity import stale_plan_items

        members = defaultdict(set)
        for pid, key in conn.execute("SELECT project_id,id FROM tasks WHERE is_deleted=0 AND project_id IS NOT NULL"):
            members[pid].add(key)
        md = MarkdownRepo(self.settings.root_path)
        results = []
        for pid, name, path in conn.execute("SELECT id,name,file_path FROM projects WHERE is_deleted=0 ORDER BY id"):
            try:
                meta, _ = md.read_entity(path)
                if meta.get("id") != pid:
                    raise ValueError("id")
                plan = ProjectPlan.model_validate(meta.get("plan", {}))
                stale = stale_plan_items(plan, members[pid])
                issue = dict(id=pid, name=name, count=len(stale))
                if meta.get("baseline") is not None:
                    try:
                        ProjectBaseline.model_validate(meta["baseline"])
                    except ValueError:
                        issue["baseline_error"] = True
                if stale or issue.get("baseline_error"):
                    results.append(issue)
            except (AppError, OSError, ValueError):
                results.append(dict(id=pid, name=name, count=None))
        return results
