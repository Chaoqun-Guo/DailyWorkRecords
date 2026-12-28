"""Project transition evidence, committed with the owning write. No document content."""
import json

from app.exceptions import AppError


def transitions(conn, pid):
    row = conn.execute("SELECT value FROM app_config WHERE key=?", ("project.activity:" + pid,)).fetchone()
    return json.loads(row[0]) if row else []


def changed(conn, kind, old, new):
    pid = new["id"] if kind == "project" else new.get("project_id")
    if not pid or old["status"] == new["status"] or old.get("project_id") != new.get("project_id"):
        return
    items = transitions(conn, pid)
    items.insert(0, dict(kind=kind, id=new["id"], before=old["status"], after=new["status"],
                         timestamp=new["updated_at"]))
    conn.execute("INSERT OR REPLACE INTO app_config(key,value,updated_at) VALUES(?,?,?)",
                 ("project.activity:" + pid, json.dumps(items[:500]), new["updated_at"]))


def check_dependencies(edges, tasks):
    current = {t["id"] for t in tasks}
    visited = set()
    for key in edges:
        path = set()
        while key not in visited:
            if key not in current or key in path:
                raise AppError("E-3001", "前置任务必须来自本项目且不能形成环", status_code=422)
            path.add(key)
            if key not in edges:
                break
            key = edges[key]
        visited.update(path)
