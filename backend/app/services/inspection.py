"""Opt-in daily local inspection. No repairs, network calls or retention changes."""
import json
from datetime import datetime

from app.repositories.notification_repo import NotificationRepo
from app.services.backup_service import BackupService
from app.services.integrity_service import IntegrityService
from app.utils.time_utils import now_dt, now_iso

ENABLED = "auto_backup_inspect"
LAST = "auto_backup_inspection_result"
MESSAGES = {
    "integrity": "数据一致性异常，请执行严格检查",
    "incomplete": "数据巡检未完成，请检查本机资源与权限",
    "missing": "缺少加密系统包",
    "invalid": "最新系统包未通过验真，请保留原包并核查密钥与空间",
}


class Inspection:
    def __init__(self, db, settings):
        self.db, self.settings = db, settings

    def status(self):
        with self.db.read_conn() as conn:
            cfg = NotificationRepo.get_config_map(conn, [ENABLED, LAST])
        state = {"enabled": cfg.get(ENABLED) == "true", "time": None, "alerts": []}
        if LAST in cfg:
            try:
                last = json.loads(cfg[LAST])
                if not isinstance(last["issues"], list):
                    raise ValueError("invalid inspection result")
                stamp = datetime.fromisoformat(last["time"])
                state["alerts"] = [MESSAGES[code] for code in last["issues"]]
                state["time"] = stamp.isoformat()
            except (ValueError, TypeError, KeyError):
                state["alerts"] = ["巡检记录异常，请重新巡检"]
        return state

    def configure(self, enabled):
        with self.db.transaction() as conn:
            NotificationRepo.set_config_values(conn, {ENABLED: "true" if enabled else "false"},
                                               now_iso(self.settings.tz))
        return self.status()

    def run(self, *, manual=False):
        if self.db.maintenance_gate.is_recovery_locked() and not manual:
            return

        def due():
            now = now_dt(self.settings.tz)
            last = self.status()
            return (last["enabled"] and now.hour >= 4 and
                    (last["time"] or "")[:10] != now.date().isoformat())

        if not manual and not due():
            return
        with self.db.maintenance_gate.maintenance_guard("system.inspection", drain_timeout=1):
            if not manual and not due():
                return
            issues = []
            try:
                if not IntegrityService(self.db, self.settings).check_strict()["is_consistent"]:
                    issues.append("integrity")
            except Exception:
                issues.append("incomplete")
            try:
                svc = BackupService(self.db, self.settings)
                items = svc.list_system_backups()
                if not items:
                    issues.append("missing")
                else:
                    check = svc.verify_system_backup(items[0]["filename"])
                    if not check["valid"] or check["db_integrity"] != "ok":
                        issues.append("invalid")
            except Exception:
                issues.append("invalid")
            ts = now_iso(self.settings.tz)
            with self.db.transaction() as conn:
                value = json.dumps({"time": ts, "issues": issues})
                NotificationRepo.set_config_values(conn, {LAST: value}, ts)
            return self.status()
