"""Resolve Inbox provenance only on detail views. Deletion never unlocks a conversion."""
from app.repositories.knowledge_repo import KnowledgeRepo
from app.repositories.problem_repo import ProblemRepo
from app.repositories.record_repo import RecordRepo
from app.repositories.task_repo import TaskRepo

_TARGETS = {"task": TaskRepo, "problem": ProblemRepo, "knowledge": KnowledgeRepo}


def conversion_detail(db, meta):
    if "conversion" not in meta:
        return {}
    link = meta["conversion"]
    if isinstance(link, dict):
        kind, target = link.get("type"), link.get("id")
        if isinstance(kind, str) and kind in _TARGETS and isinstance(target, str) and target:
            with db.read_conn() as conn:
                available = _TARGETS[kind].get_by_id(conn, target) is not None
            return {"conversion": {"type": kind, "id": target}, "conversion_available": available}
    return {"conversion_available": False}


def source_detail(db, meta):
    source = meta.get("source_record_id")
    if not isinstance(source, str) or not source:
        return {}
    with db.read_conn() as conn:
        available = RecordRepo.get_by_id(conn, source) is not None
    return {"source_record_id": source, "source_record_available": available}
