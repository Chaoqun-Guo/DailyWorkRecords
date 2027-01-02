"""Explainable project-local candidates. Do not send record text outside the process."""
import hashlib
from heapq import nsmallest
import json
import re
import unicodedata

from app.exceptions import AppError
from app.schemas.record import RecordUpdate
from app.services.file_batch import mutation
from app.utils.markdown_utils import extract_wikilinks


def terms(text):
    words = re.findall(r"[\u3400-\u9fff]+|[a-z0-9]{2,}", unicodedata.normalize("NFKC", text).casefold())
    return {token for word in words for token in (
        [word[i:i+2] for i in range(len(word)-1)] if word[0] >= "\u3400" else [word]
    )}


def classification(record, text):
    """Suggest a type without silently organizing the inbox or overriding ambiguity."""
    if record["status"] in ("inbox", "archived"):
        return None
    signals = [
        ("meeting", "会议", ("会议纪要", "参会人", "议程", "会议记录", "例会")),
        ("snippet", "片段", ("```", "~~~", "代码片段")),
        ("idea", "想法", ("灵感", "新想法", "设想", "创意")),
        ("log", "日志", ("今日完成", "今日进展", "工作日志", "今日工作", "明日计划")),
    ]
    hits = [(kind, label, [s for s in markers if s in text]) for kind, label, markers in signals]
    score = max(len(found) for _, _, found in hits)
    best = [dict(kind="classification", id=k, title=label, matches=found)
            for k, label, found in hits if score and len(found) == score]
    if len(best) == 1 and best[0]["id"] != record["type"]:
        return best[0]
    return None


def _top_matches(kind, rows, linked, tokens):
    def candidates():
        for row in rows:
            if row["id"] in linked:
                continue
            words = terms(row["title"] or "")
            overlap = tokens & words
            if overlap:
                yield dict(kind=kind, id=row["id"], title=row["title"],
                           matches=sorted(overlap)[:4], score=len(overlap)/len(words))

    return nsmallest(3, candidates(), key=lambda x: (-x["score"], -len(x["matches"]), x["id"]))


def suggestions(service, key):
    with service.db.write_lock, service.db.read_conn() as conn:
        record = service.get_record(key)
        pid = record["project_id"]
        data = {k: record.get(k) for k in ("id", "type", "status", "record_date", "title", "content", "task_id", "problem_id", "project_id", "updated_at")}
        revision = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        text = (record["title"] or "") + " " + (record["content"] or "")[:20000]
        result = {"revision": revision, "items": [], "review": [],
                  "classification": classification(record, text)}
        if not pid or not conn.execute("SELECT 1 FROM projects WHERE id=? AND is_deleted=0", (pid,)).fetchone():
            return result
        tokens = terms(text)
        # Recap matching titles and explicit shared work, never read other record bodies.
        for row in conn.execute(
            "SELECT id,title,record_date,task_id,problem_id FROM records WHERE project_id=? "
            "AND is_deleted=0 AND id<>? AND record_date<=? ORDER BY record_date DESC,created_at DESC,id",
            (pid, key, record["record_date"])
        ):
            reasons = [label for field, label in (("task_id", "同任务"), ("problem_id", "同问题"))
                       if record[field] and record[field] == row[field]]
            overlap = sorted(terms(row["title"] or "") & tokens)
            if reasons or overlap:
                result["review"].append(dict(id=row["id"], title=row["title"], date=row["record_date"],
                                             reasons=reasons + overlap[:3]))
                if len(result["review"]) == 5:
                    break
        linked = {item["target_id"] for item in record["outgoing_links"]}
        for kind, table in (("task", "tasks"), ("problem", "problems"), ("knowledge", "knowledge_articles")):
            if kind != "knowledge" and record[kind + "_id"]:
                continue
            rows = conn.execute(f"SELECT id,title FROM {table} WHERE project_id=? AND is_deleted=0", (pid,))
            result["items"].extend(_top_matches(kind, rows, linked, tokens))
        return result


def adopt(service, key, body):
    with mutation(service, "record.suggestion") as batch:
        current = suggestions(service, key)
        candidates = current["items"] + ([current["classification"]] if current["classification"] else [])
        match = next((i for i in candidates if i["kind"] == body.kind and i["id"] == body.id), None)
        if not match or body.revision != current["revision"] or match["title"] != body.title:
            raise AppError("E-4007", "记录或建议已变化，请刷新后核对", 409)
        if body.kind == "classification":
            update = RecordUpdate(type=match["id"])
        elif body.kind == "knowledge":
            content = service.get_record(key)["content"]
            title = re.sub(r"[\[\]|\r\n]", " ", match["title"])
            content = content.rstrip() + "\n\n相关关联：[[" + body.id + "|" + title + "]]"
            if body.id not in extract_wikilinks(content):
                raise AppError("E-4007", "链接未能解析，请检查代码块是否闭合", 409)
            update = RecordUpdate(content=content)
        else:
            update = RecordUpdate(**{body.kind + "_id": body.id})
        return service._update_record(batch, key, update)
