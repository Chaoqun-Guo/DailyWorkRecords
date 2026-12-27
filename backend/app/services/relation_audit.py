"""Audit canonical associations before touching a rebuildable index."""
from collections import defaultdict
import hashlib
import logging
import json
import re

from app.exceptions import AppError
from app.services.file_batch import mutation
from app.utils.markdown_utils import parse_markdown
from app.utils.time_utils import now_iso

logger = logging.getLogger("worklog.services.relations")
ATT_PATH_REF = re.compile(r"(?<![A-Za-z0-9_])(attachments/[A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,16})")
ATT_URL = re.compile(r"/api/v1/attachments/([A-Za-z0-9_-]+)")
TYPES = {"tasks": "task", "problems": "problem", "projects": "project",
         "inbox": "record", "records": "record", "knowledge": "knowledge", "reports": "report"}


def scan(root):
    ids = defaultdict(set)
    refs, errors = [], []
    for directory in (*TYPES, "trash"):
        for path in (root / directory).rglob("*.md"):
            rel = path.relative_to(root)
            parts = rel.parts[1:] if directory == "trash" else rel.parts
            if ".tmp" in path.name or ".conflict-" in path.name or not parts:
                continue
            kind = TYPES.get(parts[0])
            if kind == "project" and path.name != "README.md":
                if path.parent.name != "summaries":
                    continue
                kind = "report"
            if not kind:
                continue
            try:
                if path.resolve() != path:
                    raise ValueError("unsafe link")
                meta, _ = parse_markdown(path.read_text(encoding="utf-8"))
                rid = meta.get("id")
                if not rid:
                    continue
                ids[kind].add(str(rid))
                for target in ("project", "task", "problem"):
                    field = target + "_id"
                    value = meta.get(field)
                    if value and (kind == "record" or target == "project"):
                        refs.append((target, dict(entity_type=kind, entity_id=str(rid), file_path=rel.as_posix(),
                                                  fk_field=field, missing_ref_id=str(value))))
            except Exception:
                errors.append({"file": rel.as_posix(), "error": "无法核验关联"})
    return [ref for kind, ref in refs if ref["missing_ref_id"] not in ids[kind]], errors


def repair(service):
    """Internal, explicit administrator operation. Never invoked by import/sync."""
    from app.services.import_tx_service import ImportTxService
    from app.services.system_backup_service import SystemBackupService
    db, settings = service.db, service.settings
    with (db.maintenance_gate.maintenance_guard("relations.repair") as lease,
          ImportTxService(db, settings)._import_tx_lock("relations.repair"),
          mutation(service, "relations.repair") as batch):
        issues, errors = scan(settings.root_path)
        grouped = defaultdict(list)
        if not errors:
            with db.read_conn() as conn:
                for issue in issues:
                    target = issue["fk_field"][:-3]
                    rid = issue["missing_ref_id"]
                    proof = conn.execute("SELECT value FROM app_config WHERE key=?",
                                         (f"deleted:{target}:{rid}",)).fetchone()
                    if not proof or conn.execute(f"SELECT 1 FROM {target}s WHERE id=?", (rid,)).fetchone():
                        continue
                    grouped[issue["file_path"]].append(issue)
        if not grouped:
            return dict(repaired=[], dangling_relations=issues, errors=errors, rebuilt=False)
        backup = SystemBackupService(db, settings)
        snapshot = backup.create_system_backup(maintenance_lease=lease)
        name, blob = backup.read_system_backup(snapshot["filename"])
        if hashlib.sha256(blob).hexdigest() != snapshot["sha256"]:
            raise AppError("E-5003", "修复前恢复点无效", status_code=503)
        verified = backup.inspect_system_backup(blob)
        if not verified.get("valid") or not verified.get("logical_sha256"):
            raise AppError("E-5003", "恢复点无法通过完整性核验", status_code=503)
        repaired = []
        with batch.transaction() as conn:
            for rel, rows in grouped.items():
                meta, body = parse_markdown(batch.target(rel).read_text(encoding="utf-8"))
                for row in rows:
                    field = row["fk_field"]
                    if meta.get("id") != row["entity_id"] or meta.get(field) != row["missing_ref_id"]:
                        raise AppError("E-4007", "关联已变化，停止修复", status_code=409)
                    meta.pop(field)
                    repaired.append(row)
                    key = f"repair:{batch.tx}:{len(repaired)}"
                    conn.execute("INSERT INTO app_config(key,value,updated_at) VALUES (?,?,?)",
                                 (key, json.dumps(dict(row, backup=name)), now_iso(settings.tz)))
                batch.entity(rel, meta, body)
        logger.info("Audited relation repair", extra={"data": {"count": len(repaired), "backup": name}})
        return dict(service.rebuild_index(), repaired=repaired, recovery_point=name)
