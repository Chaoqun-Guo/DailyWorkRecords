"""Explainable project-local candidates. Do not send record text outside the process."""
import hashlib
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


def suggestions(service, key):
    with service.db.write_lock, service.db.read_conn() as conn:
        record = service.get_record(key)
        pid = record["project_id"]
        data = {k: record.get(k) for k in ("id", "title", "content", "task_id", "problem_id", "project_id", "updated_at")}
        revision = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        result = {"revision": revision, "items": []}
        if not pid or not conn.execute("SELECT 1 FROM projects WHERE id=? AND is_deleted=0", (pid,)).fetchone():
            return result
        text = (record["title"] or "") + " " + (record["content"] or "")[:20000]
        tokens = terms(text)
        linked = {item["target_id"] for item in record["outgoing_links"]}
        for kind, table in (("task", "tasks"), ("problem", "problems"), ("knowledge", "knowledge_articles")):
            if kind != "knowledge" and record[kind + "_id"]:
                continue
            choices = []
            for row in conn.execute(f"SELECT id,title FROM {table} WHERE project_id=? AND is_deleted=0", (pid,)):
                if row["id"] in linked:
                    continue
                words = terms(row["title"] or "")
                overlap = tokens & words
                if not overlap:
                    continue
                choices.append(dict(kind=kind, id=row["id"], title=row["title"],
                                    matches=sorted(overlap)[:4], score=len(overlap)/len(words)))
            choices.sort(key=lambda x: (-x["score"], -len(x["matches"]), x["id"]))
            result["items"].extend(choices[:3])
        return result


def adopt(service, key, body):
    with mutation(service, "record.suggestion") as batch:
        current = suggestions(service, key)
        match = next((i for i in current["items"] if i["kind"] == body.kind and i["id"] == body.id), None)
        if not match or body.revision != current["revision"] or match["title"] != body.title:
            raise AppError("E-4007", "记录或建议已变化，请刷新后核对", 409)
        if body.kind == "knowledge":
            content = service.get_record(key)["content"]
            title = re.sub(r"[\[\]|\r\n]", " ", match["title"])
            content = content.rstrip() + "\n\n相关关联：[[" + body.id + "|" + title + "]]"
            if body.id not in extract_wikilinks(content):
                raise AppError("E-4007", "链接未能解析，请检查代码块是否闭合", 409)
            update = RecordUpdate(content=content)
        else:
            update = RecordUpdate(**{body.kind + "_id": body.id})
        return service._update_record(batch, key, update)
