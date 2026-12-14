"""Admin routes for listing, toggling, and configuring installed plugins."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from pydantic import BaseModel, Field

from starlette.concurrency import run_in_threadpool

from app.auth import require_auth
from app.utils.safe_archive import ZipPolicy, read_upload_bounded
from app.plugins.manager import PluginManager, get_plugin_manager
from app.schemas.common import ok_response

router = APIRouter(
    prefix="/api/v1/plugins",
    tags=["Plugins"],
    dependencies=[Depends(require_auth)],
)


class PluginSettingsUpdate(BaseModel):
    config: dict[str, Any] = Field(default_factory=dict)


class PluginOrderUpdate(BaseModel):
    order: list[str] = Field(default_factory=list)


class PluginPreferencesUpdate(BaseModel):
    pinned: list[str] | None = None
    hidden: list[str] | None = None
    collapsed_groups: list[str] | None = None
    recent: list[str] | None = None
    record_recent: str | None = None


@router.get("")
def list_plugins(mgr: PluginManager = Depends(get_plugin_manager)) -> dict[str, Any]:
    """List all discovered plugins, their enabled state, schema, and masked config."""
    items = mgr.list_plugins()
    return ok_response({"items": items, "total": len(items)})


@router.get("/active")
def list_active_plugins(mgr: PluginManager = Depends(get_plugin_manager)) -> dict[str, Any]:
    """List enabled frontend plugin entrypoints for dynamic ESM loading."""
    items = mgr.list_active_frontend_manifests()
    return ok_response({"items": items, "total": len(items)})


@router.get("/uninstalled")
def list_uninstalled_plugins(mgr: PluginManager = Depends(get_plugin_manager)) -> dict[str, Any]:
    """List uninstalled built-in plugins available for restoration."""
    items = mgr.list_uninstalled_builtin_plugins()
    return ok_response({"items": items, "total": len(items)})


@router.get("/order")
def get_plugin_order(mgr: PluginManager = Depends(get_plugin_manager)) -> dict[str, Any]:
    """Return effective plugin display order (custom order or default sorted)."""
    mgr.scan_plugins()
    return ok_response({"order": mgr._sorted_plugin_ids()})


@router.put("/order")
def update_plugin_order(
    body: PluginOrderUpdate,
    mgr: PluginManager = Depends(get_plugin_manager),
) -> dict[str, Any]:
    """Persist custom plugin display order."""
    updated = mgr.set_plugin_order(body.order)
    return ok_response({"order": updated}, message="插件显示顺序已保存")


@router.delete("/order")
def reset_plugin_order(mgr: PluginManager = Depends(get_plugin_manager)) -> dict[str, Any]:
    """Reset plugin display order back to default alphabetical order."""
    reset_list = mgr.reset_plugin_order()
    return ok_response({"order": reset_list}, message="已恢复默认插件顺序")


@router.get("/preferences")
def get_plugin_preferences(mgr: PluginManager = Depends(get_plugin_manager)) -> dict[str, Any]:
    """Return plugin sidebar organization preferences and category metadata."""
    return ok_response(mgr.get_plugin_preferences())


@router.put("/preferences")
def update_plugin_preferences(
    body: PluginPreferencesUpdate,
    mgr: PluginManager = Depends(get_plugin_manager),
) -> dict[str, Any]:
    """Persist sidebar plugin pin/hide/collapse/recent preferences."""
    data = mgr.update_plugin_preferences(body.model_dump(exclude_none=True))
    return ok_response(data, message="插件侧边栏偏好已保存")


@router.delete("/preferences")
def reset_plugin_preferences(mgr: PluginManager = Depends(get_plugin_manager)) -> dict[str, Any]:
    """Reset sidebar plugin preferences back to system defaults."""
    return ok_response(mgr.reset_plugin_preferences(), message="已恢复默认插件侧边栏配置")


@router.get("/scheduler/jobs")
def list_scheduler_jobs(mgr: PluginManager = Depends(get_plugin_manager)) -> dict[str, Any]:
    """List registered background scheduled jobs across plugins."""
    items = mgr.list_scheduled_jobs()
    return ok_response({"items": items, "total": len(items)})


@router.post("/scheduler/jobs/{plugin_id}/run")
def run_scheduler_job_now(
    plugin_id: str,
    mgr: PluginManager = Depends(get_plugin_manager),
) -> dict[str, Any]:
    """Trigger a registered plugin scheduled job immediately."""
    return ok_response(mgr.run_job_now(plugin_id), message="定时任务已手动触发执行")


@router.get("/scheduler/logs")
def list_scheduler_logs(mgr: PluginManager = Depends(get_plugin_manager)) -> dict[str, Any]:
    """Return recent plugin scheduler execution records."""
    items = mgr.list_scheduler_logs()
    return ok_response({"items": items, "total": len(items)})


@router.post("/install-zip", status_code=201)
async def install_plugin_zip(
    file: UploadFile = File(...),
    overwrite: bool = Form(default=False),
    mgr: PluginManager = Depends(get_plugin_manager),
) -> dict[str, Any]:
    """Validate, unpack, and hot-mount a custom plugin ZIP archive into custom_plugins."""
    raw_bytes = await read_upload_bounded(file, ZipPolicy.for_plugin().max_archive_bytes)
    info = await run_in_threadpool(mgr.install_zip, raw_bytes, overwrite=overwrite)
    return ok_response(info, message=f"插件「{info['name']}」已安装并热加载")


@router.post("/{plugin_id}/enable")
def enable_plugin(
    plugin_id: str,
    mgr: PluginManager = Depends(get_plugin_manager),
) -> dict[str, Any]:
    """Enable a discovered plugin."""
    return ok_response(mgr.set_enabled(plugin_id, True), message="插件已启用")


@router.post("/{plugin_id}/disable")
def disable_plugin(
    plugin_id: str,
    mgr: PluginManager = Depends(get_plugin_manager),
) -> dict[str, Any]:
    """Disable an active plugin."""
    return ok_response(mgr.set_enabled(plugin_id, False), message="插件已停用")


@router.put("/{plugin_id}/settings")
def update_plugin_settings(
    plugin_id: str,
    body: PluginSettingsUpdate,
    mgr: PluginManager = Depends(get_plugin_manager),
) -> dict[str, Any]:
    """Persist validated settings (encrypting secret fields) for a plugin."""
    return ok_response(mgr.update_settings(plugin_id, body.config), message="插件配置已保存")


@router.post("/{plugin_id}/restore")
def restore_plugin(
    plugin_id: str,
    mgr: PluginManager = Depends(get_plugin_manager),
) -> dict[str, Any]:
    """Restore an uninstalled built-in plugin and hot-mount it."""
    info = mgr.restore_builtin_plugin(plugin_id)
    return ok_response(info, message=f"插件「{info['name']}」已恢复安装")


@router.delete("/{plugin_id}")
def uninstall_plugin(
    plugin_id: str,
    purge_data: bool = Query(default=False),
    mgr: PluginManager = Depends(get_plugin_manager),
) -> dict[str, Any]:
    """Uninstall any plugin (custom files deleted; built-in hidden cleanly and restorable)."""
    return ok_response(mgr.uninstall_plugin(plugin_id, purge_data=purge_data), message="插件已卸载")
