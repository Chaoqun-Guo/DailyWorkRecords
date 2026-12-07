"""Plugin microkernel: manifest discovery, lifecycle, permissions, encrypted settings, and SDK."""

from __future__ import annotations

import importlib.util
import io
import json
import logging
import mimetypes
import re
import shutil
import stat
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import FileResponse

from app.auth import require_auth
from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.services.attachment_service import AttachmentService
from app.services.knowledge_service import KnowledgeService
from app.services.llm_service import LLMService
from app.services.problem_service import ProblemService
from app.services.project_service import ProjectService
from app.services.record_service import RecordService
from app.services.report_service import ReportService
from app.services.task_service import TaskService
from app.utils.file_utils import safe_join
from app.utils.security_utils import decrypt_secret, encrypt_secret, mask_secret
from app.utils.time_utils import now_iso

logger = logging.getLogger("worklog.plugins")

PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")


class PluginConfigStore:
    """Scoped configuration store for a single plugin backed by app_config."""

    def __init__(self, db: Database, settings: Settings, plugin_id: str, schema: list[dict[str, Any]]) -> None:
        self.db = db
        self.settings = settings
        self.plugin_id = plugin_id
        self.schema = schema
        self._schema_map = {item["key"]: item for item in schema if isinstance(item, dict) and item.get("key")}

    @property
    def _cfg_key(self) -> str:
        return f"plugin:{self.plugin_id}:config"

    def _load_raw(self) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            row = conn.execute("SELECT value FROM app_config WHERE key = ?", (self._cfg_key,)).fetchone()
        if not row or not row["value"]:
            return {}
        try:
            parsed = json.loads(row["value"])
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    def get_all(self, include_secrets: bool = False) -> dict[str, Any]:
        """Return merged plugin configuration with defaults applied."""
        raw = self._load_raw()
        out: dict[str, Any] = {}
        for key, item in self._schema_map.items():
            ftype = item.get("type", "string")
            if ftype == "secret":
                cipher = raw.get(key) or ""
                if include_secrets:
                    if isinstance(cipher, str) and cipher.startswith("enc_v1$"):
                        try:
                            out[key] = decrypt_secret(cipher, self.settings.worklog_secret_key)
                        except AppError:
                            out[key] = ""
                    else:
                        out[key] = str(cipher) if cipher else ""
                else:
                    has_val = bool(cipher)
                    out[f"{key}_configured"] = has_val
                    out[f"{key}_masked"] = mask_secret("x" if has_val else "")
                continue

            if key in raw:
                out[key] = raw[key]
            elif "default" in item:
                out[key] = item["default"]
            else:
                out[key] = False if ftype == "boolean" else ""
        return out

    def get(self, key: str, default: Any = None) -> Any:
        item = self._schema_map.get(key, {})
        include_secret = item.get("type") == "secret"
        vals = self.get_all(include_secrets=include_secret)
        return vals.get(key, default)

    def update(self, incoming: dict[str, Any]) -> dict[str, Any]:
        """Validate and persist updated plugin settings, encrypting secret fields."""
        current = self._load_raw()
        for key, item in self._schema_map.items():
            if key not in incoming:
                continue
            ftype = item.get("type", "string")
            val = incoming[key]
            if ftype == "secret":
                text_val = "" if val is None else str(val).strip()
                if text_val:
                    current[key] = encrypt_secret(text_val, self.settings.worklog_secret_key)
                elif val == "":
                    # Explicit empty string clears the stored secret; omitting key keeps existing.
                    current.pop(key, None)
            elif ftype == "boolean":
                current[key] = bool(val)
            elif ftype == "number":
                try:
                    num = int(val)
                except (TypeError, ValueError) as exc:
                    raise AppError("E-3001", f"配置项 {key} 需要整数值", status_code=400) from exc
                min_v = item.get("min")
                max_v = item.get("max")
                if min_v is not None and num < int(min_v):
                    raise AppError("E-3001", f"配置项 {key} 不能小于 {min_v}", status_code=400)
                if max_v is not None and num > int(max_v):
                    raise AppError("E-3001", f"配置项 {key} 不能大于 {max_v}", status_code=400)
                current[key] = num
            elif ftype == "select":
                opts = item.get("options") or []
                sval = str(val)
                if opts and sval not in opts:
                    raise AppError("E-3001", f"配置项 {key} 取值不合法", status_code=400)
                current[key] = sval
            else:
                current[key] = "" if val is None else str(val)

        ts = now_iso(self.settings.tz)
        serialized = json.dumps(current, ensure_ascii=False)
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
                (self._cfg_key, serialized, ts),
            )
        return self.get_all(include_secrets=False)


class PluginContext:
    """Controlled SDK object exposed to each backend plugin entrypoint."""

    def __init__(
        self,
        plugin_id: str,
        plugin_dir: Path,
        manifest: dict[str, Any],
        manager: "PluginManager",
    ) -> None:
        self.plugin_id = plugin_id
        self.plugin_dir = plugin_dir
        self.manifest = manifest
        self._manager = manager
        self.db = manager.db
        self.settings = manager.settings
        self.permissions: set[str] = {str(p) for p in (manifest.get("permissions") or [])}
        self.config = PluginConfigStore(
            manager.db,
            manager.settings,
            plugin_id,
            manifest.get("settings_schema") or [],
        )
        self.logger = logging.getLogger(f"worklog.plugin.{plugin_id}")

    @property
    def data_dir(self) -> Path:
        """Isolated private storage directory outside worklog/ so integrity checks stay clean."""
        target = self.settings.data_path / "plugins" / self.plugin_id
        target.mkdir(parents=True, exist_ok=True)
        return target

    def _require_any_perm(self, allowed: set[str], domain: str) -> None:
        if not (allowed & self.permissions):
            raise AppError("E-1003", f"插件 {self.plugin_id} 未声明 {domain} 权限", status_code=403)

    @property
    def knowledge(self) -> KnowledgeService:
        self._require_any_perm({"knowledge:read", "knowledge:write"}, "knowledge")
        return KnowledgeService(self.db, self.settings)

    @property
    def records(self) -> RecordService:
        self._require_any_perm({"records:read", "records:write"}, "records")
        return RecordService(self.db, self.settings)

    @property
    def attachments(self) -> AttachmentService:
        self._require_any_perm({"attachments:read", "attachments:write"}, "attachments")
        return AttachmentService(self.db, self.settings)

    @property
    def tasks(self) -> TaskService:
        self._require_any_perm({"tasks:read", "tasks:write"}, "tasks")
        return TaskService(self.db, self.settings)

    @property
    def projects(self) -> ProjectService:
        self._require_any_perm({"projects:read", "projects:write"}, "projects")
        return ProjectService(self.db, self.settings)

    @property
    def problems(self) -> ProblemService:
        self._require_any_perm({"problems:read", "problems:write"}, "problems")
        return ProblemService(self.db, self.settings)

    @property
    def reports(self) -> ReportService:
        self._require_any_perm({"reports:read", "reports:write"}, "reports")
        return ReportService(self.db, self.settings)

    @property
    def llm(self) -> LLMService:
        self._require_any_perm({"llm:invoke"}, "llm:invoke")
        return LLMService(self.settings)

    def create_router(self) -> APIRouter:
        """Create an authenticated plugin router enforcing live enabled state."""
        mgr = self._manager
        pid = self.plugin_id

        def _ensure_enabled() -> None:
            if not mgr.is_enabled(pid):
                raise AppError("E-4004", f"插件 {pid} 当前已停用", status_code=403)

        return APIRouter(
            prefix=f"/api/v1/plugins/{pid}",
            tags=[f"Plugin:{pid}"],
            dependencies=[Depends(require_auth), Depends(_ensure_enabled)],
        )

    def include_router(self, router: APIRouter) -> None:
        self._manager.register_plugin_router(self.plugin_id, router)

    def register_scheduler(self, interval_seconds: int, fn: Callable[[], Any], name: str = "") -> None:
        self._require_any_perm({"scheduler:register"}, "scheduler:register")
        self._manager.register_scheduled_job(self.plugin_id, max(30, int(interval_seconds)), fn, name=name)

    def filter_active_history(
        self,
        items: list[dict[str, Any]],
        *,
        id_key: str = "entity_id",
        target_key: str = "target",
        default_target: str = "",
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Filter plugin history items against active DB records/knowledge articles."""
        return filter_active_entity_entries(
            self.db,
            items,
            id_key=id_key,
            target_key=target_key,
            default_target=default_target,
        )


class PluginManager:
    """Discovers, mounts, configures, orders, hot-installs, and schedules plugins."""

    MAX_PLUGIN_ZIP_BYTES = 5 * 1024 * 1024
    ORDER_CONFIG_KEY = "plugins:order"
    UNINSTALLED_PLUGINS_KEY = "plugins:uninstalled"

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self._app: FastAPI | None = None
        self._discovered: dict[str, dict[str, Any]] = {}
        self._contexts: dict[str, PluginContext] = {}
        self._routers: dict[str, list[APIRouter]] = {}
        self._scheduled_jobs: list[dict[str, Any]] = []
        self._scheduler_logs: list[dict[str, Any]] = []
        self._mounted_plugin_ids: set[str] = set()
        self._frontend_route_registered = False

    def _enabled_key(self, plugin_id: str) -> str:
        return f"plugin:{plugin_id}:enabled"

    def is_enabled(self, plugin_id: str) -> bool:
        entry = self._discovered.get(plugin_id)
        if not entry or entry.get("load_error"):
            return False
        default_en = bool(entry["manifest"].get("default_enabled", True))
        try:
            with self.db.read_conn() as conn:
                row = conn.execute(
                    "SELECT value FROM app_config WHERE key = ?",
                    (self._enabled_key(plugin_id),),
                ).fetchone()
        except Exception:
            return default_en
        if row is None:
            return default_en
        return str(row["value"]).lower() == "true"

    def set_enabled(self, plugin_id: str, enabled: bool) -> dict[str, Any]:
        self._require_valid_plugin(plugin_id)
        ts = now_iso(self.settings.tz)
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
                (self._enabled_key(plugin_id), "true" if enabled else "false", ts),
            )
        return self.get_plugin_info(plugin_id)

    def _require_valid_plugin(self, plugin_id: str) -> dict[str, Any]:
        self.scan_plugins()
        entry = self._discovered.get(plugin_id)
        if not entry:
            raise AppError("E-2001", f"插件不存在: {plugin_id}", status_code=404)
        if entry.get("load_error"):
            raise AppError("E-4001", f"插件清单无效: {entry['load_error']}", status_code=400)
        return entry

    def _get_uninstalled_map(self) -> dict[str, dict[str, Any]]:
        """Load persisted map of uninstalled built-in plugins from app_config."""
        try:
            with self.db.read_conn() as conn:
                row = conn.execute(
                    "SELECT value FROM app_config WHERE key = ?",
                    (self.UNINSTALLED_PLUGINS_KEY,),
                ).fetchone()
        except Exception:
            return {}
        if not row or not row["value"]:
            return {}
        try:
            parsed = json.loads(row["value"])
            if isinstance(parsed, dict):
                return {str(k): (v if isinstance(v, dict) else {"id": str(k)}) for k, v in parsed.items() if str(k)}
            if isinstance(parsed, list):
                return {str(k): {"id": str(k)} for k in parsed if str(k)}
            return {}
        except Exception:
            return {}

    def _save_uninstalled_map(self, data: dict[str, dict[str, Any]]) -> None:
        ts = now_iso(self.settings.tz)
        with self.db.transaction() as conn:
            if not data:
                conn.execute("DELETE FROM app_config WHERE key = ?", (self.UNINSTALLED_PLUGINS_KEY,))
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
                    (self.UNINSTALLED_PLUGINS_KEY, json.dumps(data, ensure_ascii=False), ts),
                )

    def _scan_root(
        self,
        root: Path,
        source: str,
        found: dict[str, dict[str, Any]],
        *,
        skip_ids: set[str] | None = None,
    ) -> None:
        if not root.is_dir():
            return
        for pdir in sorted(root.iterdir()):
            if not pdir.is_dir() or pdir.name.startswith("."):
                continue
            pid = pdir.name
            if skip_ids and pid in skip_ids:
                continue
            manifest_path = pdir / "plugin.json"
            if not manifest_path.is_file():
                continue
            if pid in found:
                logger.warning("Skipping duplicate plugin id", extra={"data": {"plugin": pid, "source": source}})
                continue
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if not isinstance(manifest, dict):
                    raise ValueError("plugin.json must be a JSON object")
                mid = str(manifest.get("id") or "")
                if not PLUGIN_ID_RE.match(mid) or mid != pid:
                    raise ValueError(f"plugin id '{mid}' must match folder '{pid}' and [a-z0-9-]")
                found[pid] = {
                    "id": pid,
                    "dir": pdir,
                    "manifest": manifest,
                    "load_error": None,
                    "source": source,
                }
            except Exception as exc:
                logger.warning("Failed parsing plugin manifest", extra={"data": {"plugin": pid, "error": str(exc)}})
                found[pid] = {
                    "id": pid,
                    "dir": pdir,
                    "manifest": {"id": pid, "name": pid, "version": "0.0.0"},
                    "load_error": str(exc),
                    "source": source,
                }

    def scan_plugins(self) -> dict[str, dict[str, Any]]:
        """Scan built-in plugins_path (excluding uninstalled built-ins) and custom_plugins_path."""
        found: dict[str, dict[str, Any]] = {}
        uninstalled_ids = set(self._get_uninstalled_map().keys())
        self._scan_root(self.settings.plugins_path, "builtin", found, skip_ids=uninstalled_ids)
        self._scan_root(self.settings.custom_plugins_path, "custom", found)
        self._discovered = found
        return found

    def register_plugin_router(self, plugin_id: str, router: APIRouter) -> None:
        self._routers.setdefault(plugin_id, []).append(router)

    def register_scheduled_job(
        self, plugin_id: str, interval_seconds: int, fn: Callable[[], Any], name: str = ""
    ) -> None:
        # Replace any prior registration from the same plugin (e.g. during hot reload)
        self._scheduled_jobs = [j for j in self._scheduled_jobs if j["plugin_id"] != plugin_id]
        self._scheduled_jobs.append(
            {
                "plugin_id": plugin_id,
                "name": (name or getattr(fn, "__name__", "") or plugin_id).strip(),
                "interval": interval_seconds,
                "fn": fn,
                "last_run": 0.0,
                "last_run_at": None,
                "last_status": "never",
                "last_error": "",
                "last_duration_ms": 0,
                "run_count": 0,
            }
        )

    def _load_backend_entry(self, entry: dict[str, Any]) -> None:
        pid = entry["id"]
        if pid in self._mounted_plugin_ids or entry.get("load_error"):
            return
        manifest = entry["manifest"]
        ctx = PluginContext(pid, entry["dir"], manifest, self)
        self._contexts[pid] = ctx

        backend_cfg = manifest.get("backend") or {}
        entry_spec = backend_cfg.get("entry")
        if not entry_spec:
            self._mounted_plugin_ids.add(pid)
            return

        if ":" not in str(entry_spec):
            raise ValueError("backend.entry must follow '<rel_path>.py:<func_name>'")
        rel_file, func_name = str(entry_spec).split(":", 1)
        module_path = safe_join(entry["dir"], rel_file)
        if not module_path.is_file():
            raise FileNotFoundError(f"Plugin backend entrypoint missing: {rel_file}")

        mod_name = f"worklog_plugin_{pid.replace('-', '_')}"
        spec = importlib.util.spec_from_file_location(mod_name, str(module_path))
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load module spec for {module_path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
        reg_fn = getattr(module, func_name)
        reg_fn(ctx)
        self._mounted_plugin_ids.add(pid)

    def _register_frontend_asset_route(self, app: FastAPI) -> None:
        if self._frontend_route_registered:
            return
        self._frontend_route_registered = True
        mgr = self

        @app.get("/plugins/{plugin_id}/frontend/{asset_path:path}", include_in_schema=False)
        def serve_plugin_frontend_asset(plugin_id: str, asset_path: str):
            entry = mgr._discovered.get(plugin_id)
            if not entry:
                mgr.scan_plugins()
                entry = mgr._discovered.get(plugin_id)
            if not entry or entry.get("load_error"):
                raise AppError("E-2001", f"插件不存在: {plugin_id}", status_code=404)
            fe_root = (entry["dir"] / "frontend").resolve()
            if not fe_root.is_dir():
                raise AppError("E-2001", "插件前端目录不存在", status_code=404)
            target = safe_join(fe_root, asset_path)
            if not target.is_file():
                raise AppError("E-2001", "插件前端资源不存在", status_code=404)
            ext = target.suffix.lower()
            if ext in (".js", ".mjs"):
                mtype = "application/javascript; charset=utf-8"
            elif ext == ".css":
                mtype = "text/css; charset=utf-8"
            else:
                mtype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            return FileResponse(str(target), media_type=mtype)

    def _remove_plugin_routes(self, app: FastAPI, plugin_id: str) -> None:
        prefix = f"/api/v1/plugins/{plugin_id}"
        owned_router_ids = {id(r) for r in self._routers.get(plugin_id, [])}
        kept = []
        for r in app.router.routes:
            orig = getattr(r, "original_router", None)
            rpath = getattr(r, "path", "") or ""
            if (orig is not None and id(orig) in owned_router_ids) or rpath == prefix or rpath.startswith(prefix + "/"):
                continue
            kept.append(r)
        app.router.routes[:] = kept
        self._routers.pop(plugin_id, None)
        self._mounted_plugin_ids.discard(plugin_id)

    def mount_single_plugin(self, plugin_id: str) -> None:
        entry = self._discovered.get(plugin_id)
        if not entry or entry.get("load_error"):
            return
        if self._app is not None and plugin_id in self._mounted_plugin_ids:
            self._remove_plugin_routes(self._app, plugin_id)
        self._load_backend_entry(entry)
        if self._app is not None:
            for router in self._routers.get(plugin_id, []):
                self._app.include_router(router)

    def mount_plugins(self, app: FastAPI) -> None:
        """Scan all plugins, execute backend entrypoints, and mount routers + frontend static assets."""
        self._app = app
        self._register_frontend_asset_route(app)
        self.scan_plugins()
        for pid, entry in self._discovered.items():
            if entry.get("load_error"):
                continue
            try:
                self.mount_single_plugin(pid)
            except Exception as exc:
                logger.exception("Failed mounting plugin", extra={"data": {"plugin": pid, "error": str(exc)}})
                entry["load_error"] = str(exc)

    def install_zip(self, zip_bytes: bytes, overwrite: bool = False) -> dict[str, Any]:
        """Validate, extract, and hot-mount a plugin package into writable custom_plugins_path."""
        if not zip_bytes:
            raise AppError("E-3001", "上传的插件安装包为空", status_code=400)
        if len(zip_bytes) > self.MAX_PLUGIN_ZIP_BYTES:
            raise AppError("E-4001", "插件安装包超过 5MB 上限", status_code=413)

        try:
            zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
        except zipfile.BadZipFile as exc:
            raise AppError("E-4001", "无效的 ZIP 安装包", status_code=400) from exc

        with zf:
            infos = zf.infolist()
            file_infos = [info for info in infos if not info.is_dir()]
            if not file_infos:
                raise AppError("E-4001", "压缩包中不包含任何文件", status_code=400)

            top_dirs: set[str] = set()
            for info in file_infos:
                raw_name = info.filename.replace("\\", "/")
                if raw_name.startswith("/") or ".." in raw_name.split("/"):
                    raise AppError("E-4003", f"压缩包包含非法路径: {info.filename}", status_code=400)
                mode = (info.external_attr >> 16) & 0o170000
                if stat.S_ISLNK(mode):
                    raise AppError("E-4003", f"安全限制：插件包禁止包含符号链接 {info.filename}", status_code=400)
                parts = [p for p in raw_name.split("/") if p]
                if len(parts) < 2:
                    raise AppError("E-4001", "插件包内文件必须统一放在 <plugin-id>/ 目录下", status_code=400)
                top_dirs.add(parts[0])

            if len(top_dirs) != 1:
                raise AppError("E-4001", "插件压缩包只能包含一个顶层插件目录", status_code=400)

            plugin_id = next(iter(top_dirs))
            if not PLUGIN_ID_RE.match(plugin_id):
                raise AppError("E-3001", f"插件目录名 '{plugin_id}' 必须为小写字母/数字/连字符", status_code=400)

            manifest_member = f"{plugin_id}/plugin.json"
            if manifest_member not in zf.namelist():
                raise AppError("E-4001", f"缺少插件清单文件: {manifest_member}", status_code=400)

            try:
                manifest = json.loads(zf.read(manifest_member).decode("utf-8"))
            except Exception as exc:
                raise AppError("E-4001", f"plugin.json 解析失败: {exc}", status_code=400) from exc
            if not isinstance(manifest, dict) or str(manifest.get("id") or "") != plugin_id:
                raise AppError("E-4001", "plugin.json 中的 id 必须与压缩包顶层目录名完全一致", status_code=400)

            self.scan_plugins()
            existing = self._discovered.get(plugin_id)
            if existing and existing.get("source") == "builtin":
                raise AppError("E-4003", f"禁止覆盖内置只读插件: {plugin_id}", status_code=403)

            target_dir = (self.settings.custom_plugins_path / plugin_id).resolve()
            custom_root = self.settings.custom_plugins_path.resolve()
            target_dir.relative_to(custom_root)
            if target_dir.exists() and not overwrite:
                raise AppError("E-3001", f"自定义插件 '{plugin_id}' 已存在，如需升级请勾选覆盖", status_code=409)

            staging_dir = custom_root / f".staging-{plugin_id}"
            if staging_dir.exists():
                shutil.rmtree(staging_dir)
            staging_dir.mkdir(parents=True, exist_ok=True)
            try:
                for info in file_infos:
                    rel_parts = [p for p in info.filename.replace("\\", "/").split("/") if p][1:]
                    dest = safe_join(staging_dir, *rel_parts)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(zf.read(info.filename))

                if target_dir.exists():
                    shutil.rmtree(target_dir)
                staging_dir.rename(target_dir)
            finally:
                if staging_dir.exists():
                    shutil.rmtree(staging_dir, ignore_errors=True)

        uninstalled = self._get_uninstalled_map()
        if plugin_id in uninstalled:
            uninstalled.pop(plugin_id, None)
            self._save_uninstalled_map(uninstalled)

        self.scan_plugins()
        self._mounted_plugin_ids.discard(plugin_id)
        try:
            self.mount_single_plugin(plugin_id)
        except Exception as exc:
            logger.exception("Hot-mounting custom plugin failed", extra={"data": {"plugin": plugin_id, "error": str(exc)}})
            self._discovered[plugin_id]["load_error"] = str(exc)
        return self.get_plugin_info(plugin_id)

    def uninstall_plugin(self, plugin_id: str, *, purge_data: bool = False) -> dict[str, Any]:
        """Uninstall any custom or built-in plugin: unmount routes/jobs, clean config, optionally purge data."""
        self.scan_plugins()
        entry = self._discovered.get(plugin_id)
        if not entry:
            raise AppError("E-2001", f"插件不存在: {plugin_id}", status_code=404)

        source = entry.get("source", "builtin")
        manifest = entry.get("manifest") or {}

        if source == "custom":
            target_dir = entry["dir"].resolve()
            custom_root = self.settings.custom_plugins_path.resolve()
            target_dir.relative_to(custom_root)

        if self._app is not None:
            self._remove_plugin_routes(self._app, plugin_id)
        self._scheduled_jobs = [j for j in self._scheduled_jobs if j["plugin_id"] != plugin_id]
        self._contexts.pop(plugin_id, None)
        sys.modules.pop(f"worklog_plugin_{plugin_id.replace('-', '_')}", None)

        ts = now_iso(self.settings.tz)
        if source == "custom":
            target_dir = entry["dir"].resolve()
            if target_dir.exists():
                shutil.rmtree(target_dir)
        else:
            uninstalled = self._get_uninstalled_map()
            uninstalled[plugin_id] = {
                "id": plugin_id,
                "name": str(manifest.get("name") or plugin_id),
                "version": str(manifest.get("version") or "0.0.0"),
                "description": str(manifest.get("description") or ""),
                "uninstalled_at": ts,
            }
            self._save_uninstalled_map(uninstalled)

        if purge_data:
            pdata_root = (self.settings.data_path / "plugins").resolve()
            pdata_dir = safe_join(pdata_root, plugin_id)
            if pdata_dir.exists() and pdata_dir.is_dir():
                shutil.rmtree(pdata_dir, ignore_errors=True)

        with self.db.transaction() as conn:
            conn.execute("DELETE FROM app_config WHERE key = ?", (self._enabled_key(plugin_id),))
            conn.execute("DELETE FROM app_config WHERE key = ?", (f"plugin:{plugin_id}:config",))
        current_order = self.get_plugin_order()
        if plugin_id in current_order:
            self._save_order_raw([pid for pid in current_order if pid != plugin_id])
        self.scan_plugins()
        logger.info("Uninstalled plugin", extra={"data": {"plugin_id": plugin_id, "source": source, "purge_data": purge_data, "ts": ts}})
        return {"plugin_id": plugin_id, "source": source, "uninstalled": True, "data_purged": purge_data}

    def uninstall_custom_plugin(self, plugin_id: str, *, purge_data: bool = False) -> dict[str, Any]:
        """Backward-compatible alias delegating to uninstall_plugin."""
        return self.uninstall_plugin(plugin_id, purge_data=purge_data)

    def list_uninstalled_builtin_plugins(self) -> list[dict[str, Any]]:
        """List built-in plugins currently marked as uninstalled that remain available on disk to restore."""
        uninstalled = self._get_uninstalled_map()
        if not uninstalled:
            return []
        on_disk: dict[str, dict[str, Any]] = {}
        self._scan_root(self.settings.plugins_path, "builtin", on_disk)
        out: list[dict[str, Any]] = []
        for pid, meta in uninstalled.items():
            entry = on_disk.get(pid)
            if not entry:
                continue
            manifest = entry["manifest"]
            out.append(
                {
                    "id": pid,
                    "name": str(manifest.get("name") or meta.get("name") or pid),
                    "version": str(manifest.get("version") or meta.get("version") or "0.0.0"),
                    "description": str(manifest.get("description") or meta.get("description") or ""),
                    "uninstalled_at": str(meta.get("uninstalled_at") or ""),
                }
            )
        out.sort(key=lambda item: item["id"])
        return out

    def restore_builtin_plugin(self, plugin_id: str) -> dict[str, Any]:
        """Restore a previously uninstalled built-in plugin and hot-mount it immediately."""
        uninstalled = self._get_uninstalled_map()
        if plugin_id not in uninstalled:
            raise AppError("E-2001", f"未找到已卸载的内置插件: {plugin_id}", status_code=404)
        pdir = self.settings.plugins_path / plugin_id
        if not (pdir / "plugin.json").is_file():
            raise AppError("E-2001", f"内置插件源文件不存在: {plugin_id}", status_code=404)

        uninstalled.pop(plugin_id, None)
        self._save_uninstalled_map(uninstalled)
        self.scan_plugins()
        self._mounted_plugin_ids.discard(plugin_id)
        try:
            self.mount_single_plugin(plugin_id)
        except Exception as exc:
            logger.exception("Hot-mounting restored plugin failed", extra={"data": {"plugin": plugin_id, "error": str(exc)}})
            if plugin_id in self._discovered:
                self._discovered[plugin_id]["load_error"] = str(exc)
        return self.get_plugin_info(plugin_id)

    def get_plugin_order(self) -> list[str]:
        """Return persisted plugin id order from app_config, or empty list if unset."""
        try:
            with self.db.read_conn() as conn:
                row = conn.execute(
                    "SELECT value FROM app_config WHERE key = ?",
                    (self.ORDER_CONFIG_KEY,),
                ).fetchone()
        except Exception:
            return []
        if not row or not row["value"]:
            return []
        try:
            parsed = json.loads(row["value"])
            if not isinstance(parsed, list):
                return []
            seen: set[str] = set()
            out: list[str] = []
            for item in parsed:
                pid = str(item or "").strip()
                if pid and pid not in seen:
                    seen.add(pid)
                    out.append(pid)
            return out
        except Exception:
            return []

    def _save_order_raw(self, order: list[str]) -> None:
        ts = now_iso(self.settings.tz)
        serialized = json.dumps(order, ensure_ascii=False)
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
                (self.ORDER_CONFIG_KEY, serialized, ts),
            )

    def _sorted_plugin_ids(self) -> list[str]:
        if not self._discovered:
            return []
        custom = self.get_plugin_order()
        ordered: list[str] = []
        seen: set[str] = set()
        for pid in custom:
            if pid in self._discovered and pid not in seen:
                seen.add(pid)
                ordered.append(pid)
        for pid in sorted(self._discovered):
            if pid not in seen:
                seen.add(pid)
                ordered.append(pid)
        return ordered

    def set_plugin_order(self, order: list[str]) -> list[str]:
        """Validate, normalize, and persist custom plugin display order."""
        self.scan_plugins()
        normalized: list[str] = []
        seen: set[str] = set()
        for item in order or []:
            pid = str(item or "").strip()
            if pid in self._discovered and pid not in seen:
                seen.add(pid)
                normalized.append(pid)
        for pid in sorted(self._discovered):
            if pid not in seen:
                seen.add(pid)
                normalized.append(pid)
        self._save_order_raw(normalized)
        return normalized

    def reset_plugin_order(self) -> list[str]:
        """Clear persisted custom plugin order and fall back to alphabetical order."""
        self.scan_plugins()
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM app_config WHERE key = ?", (self.ORDER_CONFIG_KEY,))
        return sorted(self._discovered)

    def get_plugin_info(self, plugin_id: str) -> dict[str, Any]:
        entry = self._discovered.get(plugin_id)
        if not entry:
            raise AppError("E-2001", f"插件不存在: {plugin_id}", status_code=404)
        manifest = entry["manifest"]
        fe = manifest.get("frontend") or {}
        has_error = bool(entry.get("load_error"))
        ctx = self._contexts.get(plugin_id)
        if ctx is None and not has_error:
            ctx = PluginContext(plugin_id, entry["dir"], manifest, self)
            self._contexts[plugin_id] = ctx

        config_values = ctx.config.get_all(include_secrets=False) if ctx else {}
        source = entry.get("source", "builtin")
        return {
            "id": plugin_id,
            "name": manifest.get("name", plugin_id),
            "version": manifest.get("version", "0.0.0"),
            "min_app_version": manifest.get("min_app_version", ""),
            "description": manifest.get("description", ""),
            "author": manifest.get("author", ""),
            "source": source,
            "removable": True,
            "permissions": manifest.get("permissions") or [],
            "enabled": False if has_error else self.is_enabled(plugin_id),
            "load_error": entry.get("load_error"),
            "has_backend": bool((manifest.get("backend") or {}).get("entry")),
            "has_frontend": bool(fe.get("entry")),
            "frontend_entry": f"/plugins/{plugin_id}/{fe['entry']}" if fe.get("entry") else None,
            "frontend_style": f"/plugins/{plugin_id}/{fe['style']}" if fe.get("style") else None,
            "settings_schema": manifest.get("settings_schema") or [],
            "config": config_values,
        }

    def list_plugins(self) -> list[dict[str, Any]]:
        self.scan_plugins()
        ordered_ids = self._sorted_plugin_ids()
        out: list[dict[str, Any]] = []
        for idx, pid in enumerate(ordered_ids):
            info = self.get_plugin_info(pid)
            info["order_index"] = idx
            out.append(info)
        return out

    def list_active_frontend_manifests(self) -> list[dict[str, Any]]:
        return [
            p
            for p in self.list_plugins()
            if p["enabled"] and not p["load_error"] and p["has_frontend"]
        ]

    def update_settings(self, plugin_id: str, values: dict[str, Any]) -> dict[str, Any]:
        self._require_valid_plugin(plugin_id)
        ctx = self._contexts.get(plugin_id)
        if ctx is None:
            entry = self._discovered[plugin_id]
            ctx = PluginContext(plugin_id, entry["dir"], entry["manifest"], self)
            self._contexts[plugin_id] = ctx
        ctx.config.update(values)
        return self.get_plugin_info(plugin_id)

    def _execute_job(self, job: dict[str, Any], now_mono: float, trigger: str = "auto") -> dict[str, Any]:
        pid = job["plugin_id"]
        job["last_run"] = now_mono
        started = time.monotonic()
        ts = now_iso(self.settings.tz)
        status = "ok"
        err_msg = ""
        try:
            job["fn"]()
        except Exception as exc:
            status = "error"
            err_msg = str(exc)[:300]
            logger.warning(
                "Plugin scheduled job failed",
                extra={"data": {"plugin": pid, "error": err_msg}},
            )
        duration_ms = int((time.monotonic() - started) * 1000)
        job["last_run_at"] = ts
        job["last_status"] = status
        job["last_error"] = err_msg
        job["last_duration_ms"] = duration_ms
        job["run_count"] = int(job.get("run_count") or 0) + 1
        log_row = {
            "plugin_id": pid,
            "job_name": job["name"],
            "trigger": trigger,
            "status": status,
            "error": err_msg,
            "duration_ms": duration_ms,
            "ran_at": ts,
        }
        self._scheduler_logs.insert(0, log_row)
        del self._scheduler_logs[50:]
        return log_row

    def run_scheduled_tasks(self, now_monotonic: float) -> None:
        for job in list(self._scheduled_jobs):
            pid = job["plugin_id"]
            if not self.is_enabled(pid):
                continue
            if now_monotonic - job["last_run"] >= job["interval"]:
                self._execute_job(job, now_monotonic, trigger="auto")

    def list_scheduled_jobs(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for job in self._scheduled_jobs:
            pid = job["plugin_id"]
            entry = self._discovered.get(pid) or {}
            manifest = entry.get("manifest") or {}
            out.append(
                {
                    "plugin_id": pid,
                    "plugin_name": manifest.get("name", pid),
                    "job_name": job["name"],
                    "interval_seconds": job["interval"],
                    "enabled": self.is_enabled(pid),
                    "last_run_at": job["last_run_at"],
                    "last_status": job["last_status"],
                    "last_error": job["last_error"],
                    "last_duration_ms": job["last_duration_ms"],
                    "run_count": job["run_count"],
                }
            )
        return out

    def run_job_now(self, plugin_id: str) -> dict[str, Any]:
        job = next((j for j in self._scheduled_jobs if j["plugin_id"] == plugin_id), None)
        if not job:
            raise AppError("E-2001", f"插件 {plugin_id} 未注册定时任务", status_code=404)
        if not self.is_enabled(plugin_id):
            raise AppError("E-4004", f"插件 {plugin_id} 当前已停用", status_code=403)
        return self._execute_job(job, time.monotonic(), trigger="manual")

    def list_scheduler_logs(self) -> list[dict[str, Any]]:
        return list(self._scheduler_logs)


def filter_active_entity_entries(
    db: Database,
    items: list[dict[str, Any]],
    *,
    id_key: str = "entity_id",
    target_key: str = "target",
    default_target: str = "",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Separate active (non-deleted) and still-existing history entries against SQLite.

    Returns `(active_items, persist_kept)` where:
    - `active_items` contains only items whose target record/knowledge row exists and `is_deleted == 0`
    - `persist_kept` retains trashed rows (in case restored later) while pruning permanently deleted ones.
    """
    if not items:
        return [], []

    rec_ids: list[str] = []
    kn_ids: list[str] = []
    for it in items:
        eid = str(it.get(id_key) or "").strip()
        tgt = str(it.get(target_key) or default_target).strip()
        if not eid:
            continue
        if tgt == "record":
            rec_ids.append(eid)
        elif tgt == "knowledge":
            kn_ids.append(eid)

    rec_status: dict[str, int] = {}
    kn_status: dict[str, int] = {}
    with db.read_conn() as conn:
        if rec_ids:
            ph = ",".join("?" for _ in rec_ids)
            for r in conn.execute(f"SELECT id, is_deleted FROM records WHERE id IN ({ph})", rec_ids).fetchall():
                rec_status[str(r["id"])] = int(r["is_deleted"])
        if kn_ids:
            ph = ",".join("?" for _ in kn_ids)
            for r in conn.execute(f"SELECT id, is_deleted FROM knowledge_articles WHERE id IN ({ph})", kn_ids).fetchall():
                kn_status[str(r["id"])] = int(r["is_deleted"])

    persist_kept: list[dict[str, Any]] = []
    active_items: list[dict[str, Any]] = []
    for it in items:
        eid = str(it.get(id_key) or "").strip()
        tgt = str(it.get(target_key) or default_target).strip()
        if not eid:
            continue
        if tgt == "record":
            if eid not in rec_status:
                continue
            persist_kept.append(it)
            if rec_status[eid] == 0:
                active_items.append(it)
        elif tgt == "knowledge":
            if eid not in kn_status:
                continue
            persist_kept.append(it)
            if kn_status[eid] == 0:
                active_items.append(it)
        else:
            persist_kept.append(it)
            active_items.append(it)

    return active_items, persist_kept


def get_plugin_manager(request: Request) -> PluginManager:
    return request.app.state.plugin_manager
