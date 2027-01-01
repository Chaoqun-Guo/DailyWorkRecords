"""Compare adjacent calendar windows using the currently visible project memberships."""
from datetime import date, timedelta
import hashlib
import json

from app.exceptions import AppError
from app.repositories.project_repo import ProjectRepo
from app.repositories.report_repo import ReportRepo


def _snapshot(conn, req):
    start, end = map(date.fromisoformat, (req.start_date, req.end_date))
    length = (end - start).days + 1
    if not 1 <= length <= 366 or start.toordinal() <= length:
        raise AppError("E-3001", "请选择 1 至 366 天且可向前比较的日期范围", 422)
    prior = str(start - timedelta(days=length))
    digest = hashlib.sha256(json.dumps(req.project_ids).encode()).hexdigest()[:24]
    path = f"reports/weekly/portfolio-{req.template}-{start}-{end}-{digest}.md"
    lines = [f"# 跨项目阶段对比 · {'简报' if req.template == 'brief' else '明细'}",
             f"本期 {start} 至 {end} · 上期 {prior} 至 {start - timedelta(days=1)}",
             "按当前归属、记录日期及仍为完成或解决状态的时间统计。重新打开的任务或问题不计入。"]
    stages = [("record","工作记录","records","record_date",""),
              ("task","完成任务","tasks","completed_at","AND status='done'"),
              ("problem","解决问题","problems","resolved_at","AND status='resolved'")]
    sources = {"project":req.project_ids}
    totals = {label:[0,0] for _,label,*_ in stages}

    def compare(label, now, before):
        return f"- {label} {now}（上期 {before}，变化 {now-before:+d}）"

    for pid in req.project_ids:
        project = ProjectRepo.get_by_id(conn, pid)
        if not project:
            raise AppError("E-2001", "项目不存在或已回收，请重新选择", 404)
        lines.extend(["", "## " + " ".join(project["name"].splitlines())])
        for kind,label,table,field,condition in stages:
            rows = conn.execute(
                f"SELECT id,title,substr({field},1,10) AS day FROM {table} WHERE is_deleted=0 "
                f"AND project_id=? {condition} AND substr({field},1,10) BETWEEN ? AND ? ORDER BY day DESC,id",
                (pid, prior, req.end_date)).fetchall()
            now = sum(row["day"] >= req.start_date for row in rows)
            before = len(rows)-now
            totals[label][0] += now
            totals[label][1] += before
            lines.append(compare(label,now,before))
            sources.setdefault(kind, []).extend(row["id"] for row in rows)
            if req.template == "detail":
                for row in rows:
                    name = " ".join((row["title"] or row["id"][:8]).splitlines())
                    lines.append(f"  - {row['day']} · {name}")
    lines[3:3] = ["", "## 合计", *(compare(label,*counts) for label,counts in totals.items())]
    return path, lines, sources


def generate(service, req):
    with service.db.write_lock, service.db.read_conn() as conn:
        conn.execute("BEGIN")
        path, lines, sources = _snapshot(conn, req)
        existing = ReportRepo.get_by_path(conn, path)

    def verify_sources(conn):
        if _snapshot(conn, req) != (path, lines, sources):
            raise AppError("E-4007", "跨项目来源已变化，请重新生成", 409)

    return service._save_report(verify_sources=verify_sources, existing=existing, report_type="weekly", report_date=req.end_date,
                                file_path=path, content="\n\n".join(lines), status="draft",
                                source_label="auto-generated", sources=sources, start_date=req.start_date,
                                end_date=req.end_date, expected_version=req.expected_version, force_new_version=req.force_new_version)
