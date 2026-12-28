"""Dashboard aggregation service (A-001 ~ A-004)."""

from __future__ import annotations

from datetime import timedelta
import json
from typing import Any

from app.config import Settings
from app.database import Database
from app.repositories.project_repo import ProjectRepo
from app.repositories.task_repo import TaskRepo
from app.services.record_service import RecordService
from app.utils.time_utils import now_iso, parse_date, today_str


def _clean_id_list(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for raw in values[:100]:
        val = str(raw or "").strip()[:128]
        if val and val not in seen:
            seen.add(val)
            out.append(val)
    return out


class DashboardService:
    LAYOUT_CONFIG_KEY = "dashboard:modules"
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    def get_today(self, date_override: str | None = None) -> dict[str, Any]:
        today = date_override or today_str(self.settings.tz)
        with self.db.read_conn() as conn:
            today_records = conn.execute(
                "SELECT COUNT(*) FROM records WHERE is_deleted = 0 AND record_date = ?",
                (today,),
            ).fetchone()[0]
            completed_today = conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE is_deleted = 0 AND status = 'done' AND substr(completed_at, 1, 10) = ?",
                (today,),
            ).fetchone()[0]
            todo_tasks = conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE is_deleted = 0 AND status = 'todo'"
            ).fetchone()[0]
            doing_tasks = conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE is_deleted = 0 AND status = 'doing'"
            ).fetchone()[0]
            overdue_tasks = conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE is_deleted = 0 AND status IN ('todo', 'doing') AND due_date IS NOT NULL AND due_date < ?",
                (today,),
            ).fetchone()[0]
            inbox_count = conn.execute(
                "SELECT COUNT(*) FROM records WHERE is_deleted = 0 AND status = 'inbox'"
            ).fetchone()[0]
            open_problems_count = conn.execute(
                "SELECT COUNT(*) FROM problems WHERE is_deleted = 0 AND status != 'resolved'"
            ).fetchone()[0]
            today_task_rows = TaskRepo.list_today(conn, today)

        # Stable within each group, preserving the repository priority order.
        for task in today_task_rows:
            due = task.get("due_date")
            task["focus"] = ("done" if task["status"] == "done" else
                             "overdue" if due and due < today else "due" if due == today else "doing")
        order = {"overdue": 0, "due": 1, "doing": 2, "done": 3}
        today_task_rows.sort(key=lambda row: order[row["focus"]])
        from app.services.inspection import Inspection
        inspection = Inspection(self.db, self.settings).status()

        return {
            "date": today,
            "summary": {
                "today_records": today_records,
                "completed_tasks_today": completed_today,
                "todo_tasks": todo_tasks,
                "doing_tasks": doing_tasks,
                "overdue_tasks": overdue_tasks,
                "inbox_count": inbox_count,
            },
            "inspection": inspection,
            "today_tasks": today_task_rows,
            "open_problems_count": open_problems_count,
        }

    def get_stats(self, days: int = 30) -> dict[str, Any]:
        today = today_str(self.settings.tz)
        end_d = parse_date(today)
        start_d = end_d - timedelta(days=days - 1)
        start_str = start_d.isoformat()
        week_start = (end_d - timedelta(days=end_d.weekday())).isoformat()

        with self.db.read_conn() as conn:
            rows = conn.execute(
                """
                SELECT record_date, COUNT(*) AS cnt
                FROM records
                WHERE is_deleted = 0 AND record_date >= ? AND record_date <= ?
                GROUP BY record_date
                """,
                (start_str, today),
            ).fetchall()
            week_records = conn.execute(
                "SELECT COUNT(*) FROM records WHERE is_deleted = 0 AND record_date >= ?",
                (week_start,),
            ).fetchone()[0]
            active_projects = conn.execute(
                "SELECT COUNT(*) FROM projects WHERE is_deleted = 0 AND status = 'active'"
            ).fetchone()[0]
            open_problems = conn.execute(
                "SELECT COUNT(*) FROM problems WHERE is_deleted = 0 AND status != 'resolved'"
            ).fetchone()[0]

        counts_map = {r["record_date"]: int(r["cnt"]) for r in rows}
        heatmap = []
        cur = start_d
        while cur <= end_d:
            ds = cur.isoformat()
            heatmap.append({"date": ds, "count": counts_map.get(ds, 0)})
            cur += timedelta(days=1)

        return {
            "week_records": week_records,
            "active_projects": active_projects,
            "open_problems": open_problems,
            "heatmap": heatmap,
        }

    def get_recent(self, limit: int = 10) -> list[dict[str, Any]]:
        items, _ = RecordService(self.db, self.settings).list_records(
            page=1, page_size=limit, sort="-created_at"
        )
        return items

    def get_projects(self) -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            return ProjectRepo.list_projects(conn, status="active")

    def get_layout(self) -> dict[str, list[str]]:
        """Return persisted dashboard module order & hidden module IDs."""
        try:
            with self.db.read_conn() as conn:
                row = conn.execute(
                    "SELECT value FROM app_config WHERE key = ?",
                    (self.LAYOUT_CONFIG_KEY,),
                ).fetchone()
        except Exception:
            return {"order": [], "hidden": []}
        if not row or not row["value"]:
            return {"order": [], "hidden": []}
        try:
            parsed = json.loads(row["value"])
            if not isinstance(parsed, dict):
                return {"order": [], "hidden": []}
            return {
                "order": _clean_id_list(parsed.get("order")),
                "hidden": _clean_id_list(parsed.get("hidden")),
            }
        except Exception:
            return {"order": [], "hidden": []}

    def update_layout(self, order: list[str], hidden: list[str]) -> dict[str, list[str]]:
        """Persist custom dashboard module display order and hidden list."""
        payload = {
            "order": _clean_id_list(order),
            "hidden": _clean_id_list(hidden),
        }
        ts = now_iso(self.settings.tz)
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
                (self.LAYOUT_CONFIG_KEY, json.dumps(payload, ensure_ascii=False), ts),
            )
        return payload

    def reset_layout(self) -> dict[str, list[str]]:
        """Clear custom dashboard module layout and restore system defaults."""
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM app_config WHERE key = ?", (self.LAYOUT_CONFIG_KEY,))
        return {"order": [], "hidden": []}
