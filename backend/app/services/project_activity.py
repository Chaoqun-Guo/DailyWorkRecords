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


def check_dependencies(edges, tasks, label="前置任务"):
    current = {t["id"] for t in tasks}
    visited = set()
    for key in edges:
        path = set()
        while key not in visited:
            if key not in current or key in path:
                raise AppError("E-3001", f"{label}必须来自本项目且不能形成环", status_code=422)
            path.add(key)
            if key not in edges:
                break
            key = edges[key]
        visited.update(path)


def project_snapshot(conn, project_id, md, today):
    """Call inside one read transaction; keep owner-only evidence separate from shared knowledge."""
    from app.repositories.project_repo import ProjectRepo
    from app.repositories.record_repo import RecordRepo
    from app.repositories.task_repo import TaskRepo
    from app.repositories.problem_repo import ProblemRepo

    project = ProjectRepo.get_by_id(conn, project_id)
    if not project:
        raise AppError("E-2001", "项目不存在", 404)
    scope = dict(project_id=project_id, page=1, page_size=-1)
    records, _ = RecordRepo.list_records(conn, **scope)
    tasks, _ = TaskRepo.list_tasks(conn, **scope)
    problems, _ = ProblemRepo.list_problems(conn, **scope)
    summary = progress(conn, project, md, today, tasks, records, problems)
    return project, records, tasks, problems, summary


def progress(conn, project, md, today, tasks, records, problems):
    """Summarize a single project's live rows. Do not follow links into other projects."""
    from collections import defaultdict
    from datetime import date
    from app.repositories.project_repo import ProjectRepo
    from app.schemas.project import ProjectPlan

    meta, _ = md.read_entity(project["file_path"])
    if meta.get("id") != project["id"]:
        raise AppError("E-4007", "项目文件与项目不一致，请核对原件", 409)
    try:
        plan = ProjectPlan.model_validate(meta.get("plan", {}))
    except ValueError as exc:
        raise AppError("E-4007", "项目计划格式异常，请核对原件", 409) from exc
    milestones = ProjectRepo.list_milestones(conn, project["id"], with_tasks=True)
    by_id = {t["id"]: t for t in tasks}
    issues = {p["id"]: p for p in problems}
    links = defaultdict(list)
    recent = 0
    day = date.fromisoformat(today)

    def age(value):
        try:
            return (day - date.fromisoformat(value)).days
        except (ValueError, TypeError):
            return None

    for r in sorted(records, key=lambda x: (x["record_date"], x["created_at"], x["id"]), reverse=True):
        days = age(r["record_date"])
        if days is not None and 0 <= days < 7:
            recent += 1
        for kind, scope in (("task", by_id), ("problem", issues)):
            key = r.get(kind + "_id")
            if key in scope:
                links[kind, key].append({"id": r["id"], "title": r["title"], "date": r["record_date"]})

    alerts, ready, waiting = [], [], []
    dependents = defaultdict(list)

    def alert(reason, kind, item, label=None):
        alerts.append(dict(reason=reason, kind=kind, id=item["id"], title=label or item["title"]))

    if plan.end and plan.end < today and project["status"] in ("active", "paused"):
        alert("项目已过目标日期", "project", project, project["name"])
    active = [t for t in tasks if t["status"] in ("todo", "doing")]
    active.sort(key=lambda t: (t["priority"], t["due_date"] or "9999-12-31", t["id"]))
    for t in active:
        due = t["due_date"]
        delta = age(due)
        if delta is not None:
            if delta > 0:
                alert("任务已逾期", "task", t)
            elif delta >= -6:
                alert("今天到期" if not delta else "未来六天到期", "task", t)
            if plan.end and due > plan.end:
                alert("超过项目目标日", "task", t)
        elif due:
            alert("截止日期无效", "task", t)
        prev = plan.predecessors.get(t["id"])
        parent = by_id.get(prev)
        if prev and (not parent or parent["status"] != "done"):
            waiting.append(t["id"])
            reason = "等待 " + parent["title"] if parent else "等待 已失效的前置任务"
            if parent:
                dependents[prev].append(t["id"])
                if parent["status"] == "cancelled":
                    reason = "前置任务已取消，请检查依赖"
                elif due and parent["due_date"] and due < parent["due_date"]:
                    alert("截止日早于前置任务", "task", t)
            alert(reason, "task", t)
        else:
            ready.append(t["id"])
    for m in milestones:
        if m["status"] == "missed" or (m["status"] == "pending" and m["target_date"] and m["target_date"] < today):
            alert("里程碑延期", "milestone", m)
        if m["source_type"] == "task":
            state = m.get("task_status")
            if state in (None, "cancelled"):
                alert("里程碑来源任务已失效或取消", "milestone", m)
            elif (state == "done") != (m["status"] == "completed"):
                alert("里程碑与任务状态待核对", "milestone", m)
    for p in problems:
        if p["status"] != "resolved":
            alert("未解决问题", "problem", p)

    history = defaultdict(list)
    for change in transitions(conn, project["id"]):
        history[change["kind"], change["id"]].append(
            {key: change[key] for key in ("before", "after", "timestamp")}
        )

    def entry(kind, item):
        return dict(id=item["id"], title=item["title"], status=item["status"],
                    changes=history[kind, item["id"]], records=links[kind, item["id"]])

    timing = schedule(plan, by_id, day)
    review = plan_review(plan, meta.get("baseline"), by_id, timing, day, project["id"])
    for key in review["late"]:
        alert("落后于基线", "task", by_id[key])
    if (review["delay"] or 0) > 0:
        alert("预计晚于基线", "project", project, project["name"])
    return dict(as_of=today, plan=plan.model_dump(include={"goal", "start", "end"}),
                workload=workload(day, records, tasks, problems, history),
                schedule=timing, review=review, recent_records=recent, record_count=len(records),
                milestones=[{key: m[key] for key in ("id", "title", "target_date")} for m in milestones],
                alerts=alerts, ready=ready, waiting=waiting,
                tasks=[dict(**entry("task", t), priority=t["priority"], due=t["due_date"],
                            created=t["created_at"][:10], blocks=dependents[t["id"]],
                            predecessor=plan.predecessors.get(t["id"]) if plan.predecessors.get(t["id"]) in by_id else None)
                       for t in tasks],
                problems=[dict(**entry("problem", p), severity=p["severity"]) for p in problems],
                milestones_done=sum(m["status"] == "completed" for m in milestones),
                milestones_total=len(milestones))


def schedule(plan, tasks, today):
    """WBS is independent of precedence. Each active task carries only its own remaining effort."""
    from collections import defaultdict, deque
    from datetime import date, timedelta

    children = defaultdict(list)
    parents = {k: v for k, v in plan.parents.items() if k in tasks and v in tasks}
    for key in sorted(tasks, key=lambda k: (tasks[k]["title"], k)):
        children[parents.get(key)].append(key)
    tree = []
    queue = [(k, 0) for k in reversed(children[None])]
    while queue:
        key, depth = queue.pop()
        tree.append(dict(id=key, depth=depth, parent=parents.get(key), days=plan.durations.get(key)))
        queue.extend((k, depth + 1) for k in reversed(children[key]))
    if len(tree) != len(tasks):
        raise AppError("E-4007", "工作分解存在循环，请核对项目计划", 409)

    active = {k for k, t in tasks.items() if t["status"] in ("todo", "doing")}
    start = max(today, date.fromisoformat(plan.start)) if plan.start else today
    successors = defaultdict(list)
    roots = deque()
    for key in sorted(active):
        prev = plan.predecessors.get(key)
        if prev in active:
            successors[prev].append(key)
        elif not prev or tasks.get(prev, {}).get("status") == "done":
            roots.append(key)
    finish = {}
    while roots:
        key = roots.popleft()
        prev = plan.predecessors.get(key)
        if key not in plan.durations:
            continue
        finish[key] = finish.get(prev, 0) + plan.durations[key]
        roots.extend(successors[key])
    incomplete = sorted(active - finish.keys())
    span = max(finish.values(), default=0)
    critical = set()
    if not incomplete:
        for key in finish:
            if finish[key] == span:
                while key in active and key not in critical:
                    critical.add(key)
                    key = plan.predecessors.get(key)
    end = None
    if not incomplete and span and span - 1 <= (date.max - start).days:
        end = start + timedelta(days=span - 1)
    deadlines = {k: str(start + timedelta(days=n-1)) for k, n in finish.items()
                 if n - 1 <= (date.max - start).days}
    # Inclusive calendar-day estimates. Never expand long ranges into daily arrays.
    starts = {k: str(start + timedelta(days=finish[k] - plan.durations[k])) for k in deadlines}
    changes = defaultdict(int)
    for k, end_day in deadlines.items():
        changes[date.fromisoformat(starts[k]).toordinal()] += 1
        changes[date.fromisoformat(end_day).toordinal() + 1] -= 1
    load = []
    count = 0
    previous = None
    for point, delta in sorted(changes.items()):
        if count:
            load.append(dict(start=str(date.fromordinal(previous)), end=str(date.fromordinal(point - 1)),
                             count=count))
        count += delta
        previous = point
    return dict(starts=starts, load=load, deadlines=deadlines, tree=tree, start=str(start), incomplete=incomplete, critical=[k for k in finish if k in critical],
                days=None if incomplete else span, end=str(end) if end else None,
                variance=(end - date.fromisoformat(plan.end)).days if end and plan.end else None)


def revision_of(value):
    import hashlib
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def plan_review(plan, baseline, tasks, timing, day, pid):
    from datetime import date
    revision = revision_of([pid, str(day), plan.model_dump(), baseline, {
        k: [t["title"], t["status"], t["due_date"]] for k, t in tasks.items()
    }])
    def describe(key):
        if key in tasks:
            return tasks[key]["title"] + " · " + key[:8]
        return "已移出或回收 · " + revision_of([pid, key])[:8]

    stale = [dict(field=item["field"], key=describe(item["key"]),
                  value=item["value"] if item["field"] == "durations" else describe(item["value"]))
             for item in stale_plan_items(plan, tasks)]
    result = dict(revision=revision, saved=None, late=[], delay=None, stale=stale)
    if baseline is None:
        return result
    try:
        from app.schemas.project import ProjectBaseline
        baseline = ProjectBaseline.model_validate(baseline).model_dump()
        original = baseline["tasks"]
        common = original.keys() & tasks.keys()
        due = {k for k in common if original[k] and date.fromisoformat(original[k]) < day}
        complete = {k for k in common if tasks[k]["status"] == "done"}
        target = baseline["target"]
        if target and timing["end"]:
            result["delay"] = (date.fromisoformat(timing["end"]) - date.fromisoformat(target)).days
        result.update(saved=baseline["saved"], target=target, forecast=baseline["forecast"],
                      total=len(original), initial=baseline["done"], done=len(complete),
                      expected=len(due), on_scope_done=len(due & complete),
                      late=sorted(due - complete), added=len(tasks)-len(common),
                      removed=len(original)-len(common))
    except ValueError:
        result["baseline_error"] = "历史基线格式或日期异常，已暂停偏差比较。请核对原件和备份后再重设基线。"
    return result


def capture_baseline(plan, tasks, timing, timestamp):
    deadlines = {k: t["due_date"] or timing["deadlines"].get(k) for k, t in tasks.items()}
    from app.schemas.project import ProjectBaseline
    try:
        return ProjectBaseline(saved=timestamp, tasks=deadlines,
                               done=sum(t["status"] == "done" for t in tasks.values()),
                               target=plan.end or timing["end"], forecast=timing["end"]).model_dump()
    except ValueError as exc:
        raise AppError("E-3001", "请先修正无效的任务截止日期或计划日期，再保存基线", 422) from exc


def project_links(conn, project_id, records, members):
    """One edge per unordered pair, retaining all explicit directions and sources."""
    edges = {}

    def connect(source, target, reason):
        if source == target or any(i not in members.get(k, {}) for k, i in (source, target)):
            return
        pair = tuple(sorted((source, target)))
        direction = "forward" if pair[0] == source else "reverse"
        edges.setdefault(pair, {"forward": set(), "reverse": set()})[direction].add(reason)

    for row in records:
        for kind in ("task", "problem"):
            connect(("record", row["id"]), (kind, row.get(kind+"_id")), "记录关联")
    for kind, table in (("record", "records"), ("problem", "problems"), ("knowledge", "knowledge_articles")):
        for key, target_kind, target_id in conn.execute(
            f"SELECT w.source_id,w.target_type,w.target_id FROM wikilinks w JOIN {table} s ON s.id=w.source_id "
            "WHERE w.source_type=? AND s.project_id=? AND s.is_deleted=0 AND w.target_id IS NOT NULL",
            (kind, project_id)
        ):
            connect((kind, key), (target_kind, target_id), "正文双链")

    def endpoint(kind, key):
        return dict(kind=kind, id=key, title=members[kind][key])

    return [dict(left=endpoint(*a), right=endpoint(*b), forward=sorted(m["forward"]),
                 reverse=sorted(m["reverse"])) for (a, b), m in sorted(edges.items())]


def workload(day, records, tasks, problems, history):
    """Daily volume on current members. Reopening counts events, not a historic inventory."""
    from datetime import timedelta
    series = {str(day - timedelta(days=i)): dict(records=0, completed=0, resolved=0, reopened=0)
              for i in reversed(range(14))}

    def add(field, stamp):
        key = (stamp or "")[:10]
        if key in series:
            series[key][field] += 1

    for row in records:
        add("records", row["record_date"])
    for row in tasks:
        if row["status"] == "done":
            add("completed", row["completed_at"])
        for change in history["task", row["id"]]:
            if change["before"] == "done" and change["after"] in ("doing", "todo"):
                add("reopened", change["timestamp"])
    for row in problems:
        if row["status"] == "resolved":
            add("resolved", row["resolved_at"])
    return [dict(day=k, **values) for k, values in series.items()]


def stale_plan_items(plan, members):
    obsolete = []
    for field in ("parents", "predecessors", "durations"):
        for key, value in getattr(plan, field).items():
            if key not in members or (field != "durations" and value not in members):
                obsolete.append(dict(field=field, key=key, value=value))
    return obsolete
