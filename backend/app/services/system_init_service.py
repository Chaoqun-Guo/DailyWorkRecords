"""Selective system initialization (resource-by-resource reset) service."""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any, Literal

from app.config import Settings, assert_safe_workspace_target
from app.database import Database
from app.exceptions import AppError
from app.plugins.reset import PluginDataSelection, prepare_plugins, preview_plugins
from app.repositories.markdown_repo import MarkdownRepo
from app.services.file_batch import FileBatch
from app.services.integrity_service import IntegrityService
from app.services.relation_audit import ATT_URL, ATT_PATH_REF

logger = logging.getLogger("worklog.services.system_init")

InitResourceId = Literal[
    "records",
    "tasks",
    "projects",
    "problems",
    "knowledge",
    "reports",
    "trash",
    "plugins_config",
    "custom_plugins",
    "backups",
    "integrations",
    "system_prefs",
]

RESOURCE_DEFINITIONS: tuple[dict[str, str], ...] = (
    {
        "id": "records",
        "label": "工作记录与附件",
        "description": "清空活跃工作记录、收件箱、未被保留内容引用的上传附件（含未绑定）与记录历史版本",
        "category": "business",
        "danger_level": "high",
        "unit": "条记录",
    },
    {
        "id": "tasks",
        "label": "任务与待办看板",
        "description": "清空所有活跃与历史已完成任务并解除与记录的任务关联",
        "category": "business",
        "danger_level": "high",
        "unit": "个任务",
    },
    {
        "id": "projects",
        "label": "项目与里程碑",
        "description": "清空项目目录、里程碑与阶段总结，并解除关联归属",
        "category": "business",
        "danger_level": "high",
        "unit": "个项目",
    },
    {
        "id": "problems",
        "label": "问题追踪记录",
        "description": "清空问题现象/根因/方案档案及问题关联索引",
        "category": "business",
        "danger_level": "high",
        "unit": "个问题",
    },
    {
        "id": "knowledge",
        "label": "知识库与标签",
        "description": "清空长期记忆、技术文档、双向链接与孤立标签",
        "category": "business",
        "danger_level": "high",
        "unit": "篇文档",
    },
    {
        "id": "reports",
        "label": "工作报告",
        "description": "清空所有日报、周报、月报及项目报告生成文档",
        "category": "business",
        "danger_level": "medium",
        "unit": "份报告",
    },
    {
        "id": "trash",
        "label": "回收站",
        "description": "彻底清空已软删除的文件及对应分享、索引，保留仍被引用的附件",
        "category": "business",
        "danger_level": "medium",
        "unit": "条待清",
    },
    {
        "id": "plugins_data",
        "label": "插件运行数据",
        "description": "只清理所选插件的私有数据和使用历史，默认保留已声明的规则和订阅。未声明保留项的插件会清空私有文件，包括保险库和产出",
        "category": "plugins",
        "danger_level": "high",
        "unit": "项数据",
    },
    {
        "id": "plugins_config",
        "label": "插件配置",
        "description": "重置插件设置和密钥、启停、排序及当前页热点侧栏开关，恢复已卸载的内置插件。默认启用的自动任务可能恢复运行。单选保留插件私有文件和历史",
        "category": "plugins",
        "danger_level": "high",
        "unit": "项配置",
    },
    {
        "id": "custom_plugins",
        "label": "自定义上传插件",
        "description": "卸载 ZIP 安装的自定义插件，删除对应插件包、设置、启停和排序记录",
        "category": "plugins",
        "danger_level": "high",
        "unit": "个自定义插件",
    },
    {
        "id": "backups",
        "label": "本地快照与备份计划",
        "description": "清空本地快照 ZIP、演练履历与巡检设置和记录，重置自动备份计划，保留加密系统包",
        "category": "system",
        "danger_level": "medium",
        "unit": "项快照及配置",
    },
    {
        "id": "integrations",
        "label": "API Token / 分享 / 推送配置",
        "description": "清空采集 Token、外部分享链接、推送渠道及推送日志",
        "category": "system",
        "danger_level": "medium",
        "unit": "项配置",
    },
    {
        "id": "system_prefs",
        "label": "AI 运行配置 / 布局 / 同步日志",
        "description": "重置 AI 接口运行时配置、首页布局、插件导航偏好和最近使用、WebDAV 同步状态与同步日志",
        "category": "system",
        "danger_level": "low",
        "unit": "项状态",
    },
)

VALID_RESOURCE_IDS: set[str] = {d["id"] for d in RESOURCE_DEFINITIONS}

_BACKUP_CONFIG_KEYS = (
    "auto_backup_enabled",
    "auto_backup_time",
    "auto_backup_keep",
    "last_auto_backup_date",
    "auto_backup_pending_zip",
    "auto_backup_drills",
    "auto_backup_inspect",
    "auto_backup_inspection_result",
)
_NOTIFICATION_CONFIG_KEYS = (
    "daily_summary_enabled",
    "daily_summary_time",
    "overdue_reminder_enabled",
    "overdue_reminder_time",
    "last_daily_push_date",
    "last_overdue_push_date",
    "notification_state_daily_summary",
    "notification_state_overdue_reminder",
    "notification_state_sync_alert",
    "notification_state_backup_alert",
)
_PLUGIN_CONFIG_WHERE = """
    key GLOB 'plugin:*:config' OR key GLOB 'plugin:*:enabled'
    OR key IN ('plugins:order', 'plugins:uninstalled')
"""
_PLUGIN_RECENT_WHERE = """
    key='plugins:nav_prefs' AND CASE WHEN json_valid(value)
        THEN json_array_length(value, '$.recent') > 0 ELSE 0 END
"""
_SYSTEM_PREF_KEYS = ("system:llm_config", "dashboard:modules", "plugins:nav_prefs")


def _clear_dir_contents(directory: Path, recreate: bool = True) -> None:
    """Delete all children inside a directory without failing on missing dirs."""
    if directory.is_symlink():
        raise AppError("E-5003", "初始化目标不能是符号链接", status_code=409)
    if directory.exists():
        for child in list(directory.iterdir()):
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink(missing_ok=True)
    if recreate:
        directory.mkdir(parents=True, exist_ok=True)


def _chunked_exec(
    conn: sqlite3.Connection, sql_with_placeholder: str, ids: list[str]
) -> None:
    """Execute a statement parameterized with `{placeholders}` in 500-item chunks."""
    if not ids:
        return
    for i in range(0, len(ids), 500):
        chunk = ids[i : i + 500]
        ph = ",".join("?" for _ in chunk)
        conn.execute(sql_with_placeholder.format(ph=ph), chunk)


def _remove_version_dirs(versions_root: Path, entity_ids: list[str]) -> None:
    if not versions_root.is_dir():
        return
    for eid in entity_ids:
        vdir = versions_root / eid
        if vdir.is_dir():
            shutil.rmtree(vdir)


def _strip_frontmatter_keys(md: MarkdownRepo, rel_paths: list[str], keys: dict[str, set[str]]) -> None:
    """Clear deleted foreign-key references from remaining Markdown frontmatter."""
    for rel in rel_paths:
        target = md.root / rel
        if not target.is_file():
            continue
        try:
            fm, body = md.read_entity(rel)
        except Exception:
            continue
        changed = False
        for k in keys:
            if fm.get(k) and fm[k] in keys[k]:
                fm.pop(k, None)
                changed = True
        if changed:
            md.write_entity(rel, fm, body)


def plugin_fingerprints(root: Path) -> dict:
    """Capture only the initial files created while mounting a pristine workspace."""
    return {p.relative_to(root): hashlib.sha256(p.read_bytes()).digest()
            for p in root.rglob("*") if p.is_file() and p.resolve() == p}


class SystemInitService:
    """Inspect current resource counts and selectively reset chosen system resources."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.md = MarkdownRepo(settings.root_path)

    def preview(self, plugin_manager=None) -> dict[str, Any]:
        """Return resource definitions enriched with current live item counts."""
        with self.db.read_conn() as conn:
            unbound = conn.execute("SELECT COUNT(*) FROM attachments WHERE record_id IS NULL").fetchone()[0]
            counts: dict[str, int] = {
                "records": conn.execute("SELECT COUNT(*) FROM records WHERE is_deleted = 0").fetchone()[0],
                "tasks": conn.execute("SELECT COUNT(*) FROM tasks WHERE is_deleted = 0").fetchone()[0],
                "projects": conn.execute("SELECT COUNT(*) FROM projects WHERE is_deleted = 0").fetchone()[0],
                "problems": conn.execute("SELECT COUNT(*) FROM problems WHERE is_deleted = 0").fetchone()[0],
                "knowledge": conn.execute(
                    "SELECT COUNT(*) FROM knowledge_articles WHERE is_deleted = 0"
                ).fetchone()[0],
                "reports": conn.execute("SELECT COUNT(*) FROM report_metadata").fetchone()[0],
                "trash": sum(
                    conn.execute(f"SELECT COUNT(*) FROM {tbl} WHERE is_deleted = 1").fetchone()[0]
                    for tbl in ("records", "tasks", "projects", "problems", "knowledge_articles")
                ),
                "integrations": (
                    conn.execute("SELECT COUNT(*) FROM api_tokens").fetchone()[0]
                    + conn.execute("SELECT COUNT(*) FROM share_links").fetchone()[0]
                    + conn.execute("SELECT COUNT(*) FROM notification_channels").fetchone()[0]
                ),
                "system_prefs": (
                    conn.execute("SELECT COUNT(*) FROM sync_status").fetchone()[0]
                    + conn.execute(
                        "SELECT COUNT(*) FROM app_config WHERE key IN (?, ?, ?)",
                        _SYSTEM_PREF_KEYS,
                    ).fetchone()[0]
                ),
            }

        pdata_dir = self.settings.data_path / "plugins"
        if pdata_dir.is_symlink():
            raise AppError("E-5003", "插件数据目录不能是符号链接", status_code=409)
        counts["plugins_data"] = (
            sum(1 for p in pdata_dir.iterdir() if p.is_dir() and any(p.rglob("*")))
            if pdata_dir.is_dir()
            else 0
        )
        with self.db.read_conn() as conn:
            counts["plugins_data"] += conn.execute(
                f"SELECT COUNT(*) FROM app_config WHERE {_PLUGIN_RECENT_WHERE}"
            ).fetchone()[0]
            ph = ",".join("?" for _ in _BACKUP_CONFIG_KEYS)
            counts["backups"] = conn.execute(
                f"SELECT COUNT(*) FROM app_config WHERE key IN ({ph})", _BACKUP_CONFIG_KEYS
            ).fetchone()[0]
            counts["plugins_config"] = conn.execute(
                f"SELECT COUNT(*) FROM app_config WHERE {_PLUGIN_CONFIG_WHERE}"
            ).fetchone()[0]
        cplug_dir = self.settings.custom_plugins_path
        counts["custom_plugins"] = (
            sum(1 for p in cplug_dir.iterdir() if p.is_dir() and (p / "plugin.json").is_file())
            if cplug_dir.is_dir()
            else 0
        )
        bdir = self.settings.data_path / "backups"
        counts["backups"] += (
            sum(1 for p in bdir.iterdir() if p.is_file() and p.suffix.lower() == ".zip")
            if bdir.is_dir()
            else 0
        )

        items = [{**defn, "count": int(counts.get(defn["id"], 0))} for defn in RESOURCE_DEFINITIONS]
        if unbound:
            records = next(item for item in items if item["id"] == "records")
            records["description"] += f"。另有 {unbound} 个未绑定上传，记录为零时仍清理其中没有引用的附件"
        if plugin_manager is not None:
            row = next(item for item in items if item["id"] == "plugins_data")
            row["plugins"] = preview_plugins(plugin_manager)
        return {"resources": items}

    def initialize(
        self,
        resources: list[InitResourceId | PluginDataSelection],
        plugin_manager: Any | None = None,
        *,
        target_worklog_dir: Path | None = None,
    ) -> dict[str, Any]:
        """Selectively initialize chosen resource categories across SQLite and disk."""
        selected: list[str] = []
        seen: set[str] = set()
        targets = []
        for item in resources:
            if isinstance(item, PluginDataSelection):
                if targets:
                    raise AppError("E-3001", "插件运行数据只能选择一次", 400)
                targets = item.targets
                r = item.id
            else:
                r = item
                if r == "plugins_data":
                    raise AppError("E-3001", "请明确选择要清理的插件", 400)
            if r not in VALID_RESOURCE_IDS:
                raise AppError("E-3001", f"未知的初始化资源类型: {r}", status_code=400)
            if r not in seen:
                seen.add(r)
                selected.append(r)
        if not selected:
            raise AppError("E-3001", "请至少选择一项要初始化的资源", status_code=400)

        t0 = time.monotonic()
        root, _ = assert_safe_workspace_target(
            self.settings,
            operation="system_initialize",
            target_worklog_dir=target_worklog_dir,
            require_explicit_target=False,
            require_same_workspace=True,
        )
        from app.services.system_backup_service import SystemBackupService
        from app.services.sync_service import SyncService

        from app.services.import_tx_service import ImportTxService
        with (self.db.maintenance_gate.maintenance_guard("system.initialize") as lease,
              ImportTxService(self.db, self.settings)._import_tx_lock("system.initialize")):
            with SyncService(self.db, self.settings)._sync_lock("system-initialize"):
                plans = prepare_plugins(plugin_manager, targets, self.settings.data_path / "plugins") if targets else {}
                recovery_point = None
                if self._needs_backup(root, plugin_manager):
                    backup = SystemBackupService(self.db, self.settings)
                    created = backup.create_system_backup(maintenance_lease=lease)
                    recovery_point, blob = backup.read_system_backup(created["filename"])
                    if hashlib.sha256(blob).hexdigest() != created["sha256"]:
                        raise AppError("E-5003", "初始化恢复点校验失败", status_code=503)
                    verified = backup.inspect_system_backup(blob)
                    if not verified.get("valid") or not verified.get("logical_sha256"):
                        raise AppError("E-5003", "恢复点无法通过完整性核验", status_code=503)
                with FileBatch(self.db, self.settings).initialization(
                    recovery_point, created["sha256"] if recovery_point else None
                ):
                    result = self._reset(selected, root, plugin_manager, t0, plans)
                if plans:
                    result["plugin_data_ids"] = list(plans)
                result["recovery_point"] = recovery_point
                return result

    def _needs_backup(self, root: Path, plugin_manager) -> bool:
        for row in self.preview()["resources"]:
            if not row["count"]:
                continue
            if row["id"] == "plugins_data":
                initial = getattr(plugin_manager, "initial_presets", None)
                if initial and initial == plugin_fingerprints(self.settings.data_path / "plugins"):
                    continue
            return True
        with self.db.read_conn() as conn:
            for table in ("attachments", "notification_logs", "tags", "record_versions"):
                if conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                    return True
            if conn.execute("SELECT 1 FROM app_config WHERE key LIKE 'plugin:%' "
                            "OR key LIKE 'plugins:%' OR key LIKE 'auto_backup_%' "
                            "OR key LIKE 'notification_state_%' OR key LIKE 'daily_summary_%' "
                            "OR key LIKE 'overdue_reminder_%' LIMIT 1").fetchone():
                return True
        return any(p.is_file() for p in root.rglob("*") if p.name != ".gitkeep")

    def _remove_unreferenced(self, conn, candidates):
        """Preserve attachments used by surviving Markdown, including versions and trash."""
        ids, paths = set(), set()
        for table in ("records", "tasks", "problems", "projects", "knowledge_articles",
                      "report_metadata", "record_versions"):
            for row in conn.execute(f"SELECT file_path FROM {table}"):
                meta, body = self.md.read_entity(row[0])
                ids.update(ATT_URL.findall(body))
                paths.update(ATT_PATH_REF.findall(body))
                if isinstance(meta.get("attachments"), list):
                    ids.update(str(a).strip() for a in meta["attachments"])
        for aid, rel in candidates:
            if aid in ids or rel in paths:
                continue
            target = self.md.resolve_rel(rel)
            if target != self.md.root / rel or not target.is_relative_to(self.md.root / "attachments"):
                raise AppError("E-4003", "附件清理路径异常", 409)
            target.unlink(missing_ok=True)
            conn.execute("DELETE FROM attachments WHERE id=?", (aid,))

    def _reset(self, selected, root, plugin_manager, t0, plans):
        sel_set = set(selected)
        versions_root = root / "versions"
        removed_counts: dict[str, int] = {r: 0 for r in selected}

        # 1. Custom plugins need live unmount before touching SQLite/disk
        if "custom_plugins" in sel_set:
            if plugin_manager is not None:
                plugin_manager.scan_plugins()
                custom_ids = [
                    pid
                    for pid, entry in list(plugin_manager._discovered.items())
                    if entry.get("source") == "custom"
                ]
                for pid in custom_ids:
                    plugin_manager.uninstall_plugin(pid, purge_data=False)
                    removed_counts["custom_plugins"] += 1
            else:
                croot = self.settings.custom_plugins_path
                if croot.is_dir():
                    removed_counts["custom_plugins"] = sum(
                        1 for p in croot.iterdir() if p.is_dir()
                    )
                _clear_dir_contents(croot, recreate=True)

        rec_ids_to_clean: list[str] = []
        know_ids_to_clean: list[str] = []
        rep_ids_to_clean: list[str] = []
        deleted = {}
        report_files = []
        with self.db.transaction() as conn:
            candidates = []
            if sel_set & {"records", "trash"}:
                # Capture ownership before ON DELETE SET NULL. Include unbound uploads
                # even if there are no active records to remove.
                candidates = conn.execute(
                    "SELECT a.id, a.file_path FROM attachments a LEFT JOIN records r ON r.id=a.record_id "
                    "WHERE (? AND (a.record_id IS NULL OR r.is_deleted=0)) OR (? AND r.is_deleted=1)",
                    ("records" in sel_set, "trash" in sel_set),
                ).fetchall()
            for kind in ("task", "problem", "project"):
                table = kind + "s"
                deleted[kind + "_id"] = {r["id"] for r in conn.execute(f"SELECT id, is_deleted FROM {table}")
                                          if ("trash" if r["is_deleted"] else table) in sel_set}
            for pid in deleted["project_id"]:
                conn.execute("DELETE FROM app_config WHERE key=?", ("project.activity:" + pid,))
            for report in conn.execute("SELECT id, file_path, project_id FROM report_metadata").fetchall():
                rel = report["file_path"]
                if not rel.startswith(("projects/", "trash/projects/")):
                    continue
                if "reports" in sel_set:
                    report_files.append(self.md.resolve_rel(rel))
                elif report["project_id"] in deleted["project_id"]:
                    rid = report["id"]
                    rep_ids_to_clean.append(rid)
                    conn.execute("DELETE FROM reports_fts WHERE id=?", (rid,))
                    conn.execute("DELETE FROM record_versions WHERE entity_type='report' AND record_id=?", (rid,))
                    conn.execute("DELETE FROM share_links WHERE entity_type='report' AND entity_id=?", (rid,))
                    conn.execute("DELETE FROM report_metadata WHERE id=?", (rid,))

            if "records" in sel_set:
                rec_ids_to_clean = [
                    r["id"]
                    for r in conn.execute("SELECT id FROM records WHERE is_deleted = 0").fetchall()
                ]
                removed_counts["records"] = len(rec_ids_to_clean)
                if rec_ids_to_clean:
                    _chunked_exec(conn, "DELETE FROM record_tags WHERE record_id IN ({ph})", rec_ids_to_clean)
                    _chunked_exec(conn, "DELETE FROM record_relations WHERE record_id IN ({ph})", rec_ids_to_clean)
                    _chunked_exec(conn, "DELETE FROM records_fts WHERE id IN ({ph})", rec_ids_to_clean)
                    _chunked_exec(
                        conn,
                        "DELETE FROM record_versions WHERE entity_type = 'record' AND record_id IN ({ph})",
                        rec_ids_to_clean,
                    )
                    _chunked_exec(
                        conn,
                        "DELETE FROM wikilinks WHERE (source_type = 'record' AND source_id IN ({ph}))",
                        rec_ids_to_clean,
                    )
                    _chunked_exec(
                        conn,
                        "DELETE FROM wikilinks WHERE (target_type = 'record' AND target_id IN ({ph}))",
                        rec_ids_to_clean,
                    )
                    _chunked_exec(
                        conn,
                        "DELETE FROM share_links WHERE entity_type = 'record' AND entity_id IN ({ph})",
                        rec_ids_to_clean,
                    )
                    conn.execute("DELETE FROM records WHERE is_deleted = 0")

            if "tasks" in sel_set:
                task_ids = [
                    r["id"]
                    for r in conn.execute("SELECT id FROM tasks WHERE is_deleted = 0").fetchall()
                ]
                removed_counts["tasks"] = len(task_ids)
                if task_ids:
                    _chunked_exec(conn, "UPDATE records SET task_id = NULL WHERE task_id IN ({ph})", task_ids)
                    _chunked_exec(
                        conn,
                        "DELETE FROM record_relations WHERE target_type = 'task' AND target_id IN ({ph})",
                        task_ids,
                    )
                    _chunked_exec(conn, "DELETE FROM tasks_fts WHERE id IN ({ph})", task_ids)
                    conn.execute("DELETE FROM tasks WHERE is_deleted = 0")

            if "projects" in sel_set:
                proj_ids = [
                    r["id"]
                    for r in conn.execute("SELECT id FROM projects WHERE is_deleted = 0").fetchall()
                ]
                removed_counts["projects"] = len(proj_ids)
                if proj_ids:
                    for tbl in ("records", "tasks", "problems", "knowledge_articles", "report_metadata"):
                        _chunked_exec(
                            conn, f"UPDATE {tbl} SET project_id = NULL WHERE project_id IN ({{ph}})", proj_ids
                        )
                    _chunked_exec(conn, "DELETE FROM milestones WHERE project_id IN ({ph})", proj_ids)
                    _chunked_exec(
                        conn,
                        "DELETE FROM record_relations WHERE target_type = 'project' AND target_id IN ({ph})",
                        proj_ids,
                    )
                    _chunked_exec(
                        conn,
                        "DELETE FROM wikilinks WHERE source_type = 'project' AND source_id IN ({ph})",
                        proj_ids,
                    )
                    _chunked_exec(
                        conn,
                        "DELETE FROM wikilinks WHERE target_type = 'project' AND target_id IN ({ph})",
                        proj_ids,
                    )
                    conn.execute("DELETE FROM projects WHERE is_deleted = 0")

            if "problems" in sel_set:
                prob_ids = [
                    r["id"]
                    for r in conn.execute("SELECT id FROM problems WHERE is_deleted = 0").fetchall()
                ]
                removed_counts["problems"] = len(prob_ids)
                if prob_ids:
                    _chunked_exec(
                        conn, "UPDATE records SET problem_id = NULL WHERE problem_id IN ({ph})", prob_ids
                    )
                    _chunked_exec(
                        conn,
                        "DELETE FROM record_relations WHERE target_type = 'problem' AND target_id IN ({ph})",
                        prob_ids,
                    )
                    _chunked_exec(
                        conn,
                        "DELETE FROM wikilinks WHERE source_type = 'problem' AND source_id IN ({ph})",
                        prob_ids,
                    )
                    _chunked_exec(
                        conn,
                        "DELETE FROM wikilinks WHERE target_type = 'problem' AND target_id IN ({ph})",
                        prob_ids,
                    )
                    _chunked_exec(conn, "DELETE FROM problems_fts WHERE id IN ({ph})", prob_ids)
                    conn.execute("DELETE FROM problems WHERE is_deleted = 0")

            if "knowledge" in sel_set:
                know_ids_to_clean = [
                    r["id"]
                    for r in conn.execute(
                        "SELECT id FROM knowledge_articles WHERE is_deleted = 0"
                    ).fetchall()
                ]
                removed_counts["knowledge"] = len(know_ids_to_clean)
                if know_ids_to_clean:
                    _chunked_exec(
                        conn, "DELETE FROM knowledge_tags WHERE article_id IN ({ph})", know_ids_to_clean
                    )
                    _chunked_exec(conn, "DELETE FROM knowledge_fts WHERE id IN ({ph})", know_ids_to_clean)
                    _chunked_exec(
                        conn,
                        "DELETE FROM record_versions WHERE entity_type = 'knowledge' AND record_id IN ({ph})",
                        know_ids_to_clean,
                    )
                    _chunked_exec(
                        conn,
                        "DELETE FROM wikilinks WHERE source_type = 'knowledge' AND source_id IN ({ph})",
                        know_ids_to_clean,
                    )
                    _chunked_exec(
                        conn,
                        "DELETE FROM wikilinks WHERE target_type = 'knowledge' AND target_id IN ({ph})",
                        know_ids_to_clean,
                    )
                    _chunked_exec(
                        conn,
                        "DELETE FROM share_links WHERE entity_type = 'knowledge' AND entity_id IN ({ph})",
                        know_ids_to_clean,
                    )
                    conn.execute("DELETE FROM knowledge_articles WHERE is_deleted = 0")

            if "reports" in sel_set:
                rep_ids_to_clean = [
                    r["id"] for r in conn.execute("SELECT id FROM report_metadata").fetchall()
                ]
                removed_counts["reports"] = len(rep_ids_to_clean)
                conn.execute("DELETE FROM reports_fts")
                conn.execute("DELETE FROM record_versions WHERE entity_type = 'report'")
                conn.execute("DELETE FROM share_links WHERE entity_type = 'report'")
                conn.execute("DELETE FROM report_metadata")

            if "trash" in sel_set:
                trash_rec_ids = [
                    r["id"]
                    for r in conn.execute("SELECT id FROM records WHERE is_deleted = 1").fetchall()
                ]
                trash_task_ids = [
                    r["id"]
                    for r in conn.execute("SELECT id FROM tasks WHERE is_deleted = 1").fetchall()
                ]
                trash_proj_ids = [
                    r["id"]
                    for r in conn.execute("SELECT id FROM projects WHERE is_deleted = 1").fetchall()
                ]
                trash_prob_ids = [
                    r["id"]
                    for r in conn.execute("SELECT id FROM problems WHERE is_deleted = 1").fetchall()
                ]
                trash_know_ids = [
                    r["id"]
                    for r in conn.execute(
                        "SELECT id FROM knowledge_articles WHERE is_deleted = 1"
                    ).fetchall()
                ]
                removed_counts["trash"] = (
                    len(trash_rec_ids)
                    + len(trash_task_ids)
                    + len(trash_proj_ids)
                    + len(trash_prob_ids)
                    + len(trash_know_ids)
                )
                for kind, ids in (("record", trash_rec_ids), ("task", trash_task_ids),
                                  ("project", trash_proj_ids), ("problem", trash_prob_ids),
                                  ("knowledge", trash_know_ids)):
                    _chunked_exec(conn, f"DELETE FROM share_links WHERE entity_type='{kind}' AND entity_id IN ({{ph}})", ids)
                    for side in ("source", "target"):
                        _chunked_exec(conn, f"DELETE FROM wikilinks WHERE {side}_type='{kind}' AND {side}_id IN ({{ph}})", ids)
                    _chunked_exec(conn, f"DELETE FROM record_relations WHERE target_type='{kind}' AND target_id IN ({{ph}})", ids)
                if trash_rec_ids:
                    _chunked_exec(conn, "DELETE FROM record_tags WHERE record_id IN ({ph})", trash_rec_ids)
                    _chunked_exec(conn, "DELETE FROM record_relations WHERE record_id IN ({ph})", trash_rec_ids)
                    _chunked_exec(conn, "DELETE FROM records_fts WHERE id IN ({ph})", trash_rec_ids)
                    _chunked_exec(
                        conn,
                        "DELETE FROM record_versions WHERE entity_type = 'record' AND record_id IN ({ph})",
                        trash_rec_ids,
                    )
                    rec_ids_to_clean.extend(trash_rec_ids)
                _chunked_exec(conn, "DELETE FROM tasks_fts WHERE id IN ({ph})", trash_task_ids)
                _chunked_exec(conn, "DELETE FROM milestones WHERE project_id IN ({ph})", trash_proj_ids)
                _chunked_exec(conn, "DELETE FROM problems_fts WHERE id IN ({ph})", trash_prob_ids)
                _chunked_exec(conn, "DELETE FROM knowledge_tags WHERE article_id IN ({ph})", trash_know_ids)
                _chunked_exec(conn, "DELETE FROM knowledge_fts WHERE id IN ({ph})", trash_know_ids)
                _chunked_exec(
                    conn,
                    "DELETE FROM record_versions WHERE entity_type = 'knowledge' AND record_id IN ({ph})",
                    trash_know_ids,
                )
                know_ids_to_clean.extend(trash_know_ids)
                for tbl in ("records", "tasks", "projects", "problems", "knowledge_articles"):
                    conn.execute(f"DELETE FROM {tbl} WHERE is_deleted = 1")

            if sel_set & {"records", "knowledge", "trash"}:
                conn.execute(
                    """
                    DELETE FROM tags
                    WHERE id NOT IN (SELECT tag_id FROM record_tags)
                      AND id NOT IN (SELECT tag_id FROM knowledge_tags)
                    """
                )

            if "plugins_config" in sel_set:
                removed_counts["plugins_config"] = conn.execute(
                    f"DELETE FROM app_config WHERE {_PLUGIN_CONFIG_WHERE}"
                ).rowcount

            if "plugins_data" in sel_set and "system_prefs" not in sel_set:
                prefs = conn.execute(f"SELECT value FROM app_config WHERE {_PLUGIN_RECENT_WHERE}").fetchone()
                if prefs:
                    recent = json.loads(prefs[0])["recent"]
                    remaining = [pid for pid in recent if pid not in plans]
                    if remaining != recent:
                        conn.execute("UPDATE app_config SET value=json_set(value, '$.recent', json(?)) "
                                     "WHERE key='plugins:nav_prefs'", (json.dumps(remaining),))
                        removed_counts["plugins_data"] += 1

            if "backups" in sel_set:
                ph = ",".join("?" for _ in _BACKUP_CONFIG_KEYS)
                removed_counts["backups"] += conn.execute(
                    f"DELETE FROM app_config WHERE key IN ({ph})", _BACKUP_CONFIG_KEYS
                ).rowcount

            if "integrations" in sel_set:
                removed_counts["integrations"] = (
                    conn.execute("DELETE FROM api_tokens").rowcount
                    + conn.execute("DELETE FROM share_links").rowcount
                    + conn.execute("DELETE FROM notification_channels").rowcount
                    + conn.execute("DELETE FROM notification_logs").rowcount
                )
                ph = ",".join("?" for _ in _NOTIFICATION_CONFIG_KEYS)
                conn.execute(f"DELETE FROM app_config WHERE key IN ({ph})", _NOTIFICATION_CONFIG_KEYS)

            if "system_prefs" in sel_set:
                removed_counts["system_prefs"] = (
                    conn.execute("DELETE FROM sync_status").rowcount
                    + conn.execute(
                        "DELETE FROM app_config WHERE key IN (?, ?, ?)", _SYSTEM_PREF_KEYS
                    ).rowcount
                )

            # Files and plugin plans run before the SQLite commit. Any failure rolls
            # back this transaction and keeps the journal for offline reconciliation.
            if candidates:
                self._remove_unreferenced(conn, candidates)
            if "records" in sel_set:
                _clear_dir_contents(root / "records", recreate=True)
                _clear_dir_contents(root / "inbox", recreate=True)
            _remove_version_dirs(versions_root, rec_ids_to_clean)

            if "tasks" in sel_set:
                _clear_dir_contents(root / "tasks", recreate=True)
            if "projects" in sel_set:
                _clear_dir_contents(root / "projects", recreate=True)
            if "problems" in sel_set:
                _clear_dir_contents(root / "problems", recreate=True)
            if "knowledge" in sel_set:
                _clear_dir_contents(root / "knowledge", recreate=True)
                (root / "knowledge" / "memory").mkdir(parents=True, exist_ok=True)
                (root / "knowledge" / "articles").mkdir(parents=True, exist_ok=True)
                _remove_version_dirs(versions_root, know_ids_to_clean)
            if "reports" in sel_set:
                _clear_dir_contents(root / "reports", recreate=True)
            if "trash" in sel_set:
                _clear_dir_contents(root / "trash", recreate=True)
                _remove_version_dirs(versions_root, know_ids_to_clean)

            for path in report_files:
                path.unlink(missing_ok=True)
            if rep_ids_to_clean:
                _remove_version_dirs(versions_root, rep_ids_to_clean)
            if any(deleted.values()):
                paths = [row[0] for table in ("records", "tasks", "problems", "knowledge_articles", "report_metadata")
                         for row in conn.execute(f"SELECT file_path FROM {table}")]
                _strip_frontmatter_keys(self.md, paths, deleted)

            if plans:
                removed_counts["plugins_data"] += sum(plan.apply() for plan in plans.values())

        if plugin_manager is not None and (plans or "plugins_config" in sel_set):
            plugin_manager.reset_runtime(data_ids=set(plans), reload_all="plugins_config" in sel_set)

        if "backups" in sel_set:
            bdir = self.settings.data_path / "backups"
            if bdir.is_dir():
                zips = sum(1 for p in bdir.iterdir() if p.is_file() and p.suffix.lower() == ".zip")
                removed_counts["backups"] += zips
                # The encrypted preflight archive and prior system backups must survive.
                for path in bdir.iterdir():
                    if path.is_file() and path.suffix.lower() == ".zip":
                        path.unlink()

        if "system_prefs" in sel_set:
            self.settings.llm_api_key = ""
            self.settings.llm_api_url = ""
            self.settings.llm_model = ""
            for fname in ("sync-state.json", "sync-manifest.json", "sync.log", "rclone.log"):
                fpath = self.settings.logs_path / fname
                if fpath.is_file():
                    fpath.unlink(missing_ok=True)

        integrity = IntegrityService(self.db, self.settings).check_strict()
        if not integrity["is_consistent"]:
            raise AppError("E-5003", "初始化后的严格完整性核验失败", 503)
        duration_ms = int((time.monotonic() - t0) * 1000)
        logger.info(
            "Selective system initialization completed",
            extra={"data": {"resources": selected, "removed_counts": removed_counts, "duration_ms": duration_ms}},
        )
        return {
            "initialized": selected,
            "removed_counts": removed_counts,
            "integrity": integrity,
            "duration_ms": duration_ms,
        }
