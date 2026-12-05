"""Backend entrypoint for the plugin-scaffold generator plugin."""

from __future__ import annotations

import importlib.util
import shlex
import sys
from pathlib import Path
from typing import Any

from fastapi import Response
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext


def _load_generator_module():
    gen_path = Path(__file__).with_name("generator.py")
    mod_name = "worklog_plugin_scaffold_generator"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, gen_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load scaffold generator module at {gen_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


_gen = _load_generator_module()


class ScaffoldPayload(BaseModel):
    plugin_id: str = Field(default="")
    name: str = Field(default="")
    version: str = Field(default="0.1.0")
    description: str = Field(default="")
    author: str = Field(default="local")
    default_enabled: bool = True
    permissions: list[str] = Field(default_factory=list)
    include_backend: bool = True
    include_frontend: bool = True
    include_route: bool = True
    include_widget: bool = True
    include_style: bool = True
    include_tests: bool = True
    route_path: str = Field(default="")
    nav_label: str = Field(default="")
    nav_icon: str = Field(default="🧩")
    settings_schema: list[dict[str, Any]] = Field(default_factory=list)
    overwrite: bool = False


def _validate_or_app_error(payload: ScaffoldPayload):
    try:
        return _gen.validate_scaffold_spec(payload.model_dump())
    except _gen.ScaffoldValidationError as exc:
        raise AppError("E-3001", str(exc), status_code=400) from exc


def _list_existing_plugin_ids(plugins_dir: Path) -> list[str]:
    if not plugins_dir.is_dir():
        return []
    return sorted(
        d.name for d in plugins_dir.iterdir() if d.is_dir() and not d.name.startswith(".") and (d / "plugin.json").is_file()
    )


def _format_cli_command(spec) -> str:
    parts = [
        "python3 scripts/new_plugin.py",
        f"--id {shlex.quote(spec.plugin_id)}",
        f"--name {shlex.quote(spec.name)}",
        f"--version {shlex.quote(spec.version)}",
        f"--author {shlex.quote(spec.author)}",
        f"--icon {shlex.quote(spec.nav_icon)}",
    ]
    if spec.description:
        parts.append(f"--description {shlex.quote(spec.description)}")
    if spec.route_path and spec.route_path != spec.plugin_id:
        parts.append(f"--route {shlex.quote(spec.route_path)}")
    for p in spec.permissions:
        parts.append(f"--perm {shlex.quote(p)}")
    if not spec.include_tests:
        parts.append("--no-tests")
    return " ".join(parts)


def register(ctx: PluginContext) -> None:
    """Register plugin-scaffold endpoints on /api/v1/plugins/plugin-scaffold."""
    router = ctx.create_router()

    @router.get("/meta")
    def get_meta() -> dict[str, Any]:
        plugins_dir = ctx.settings.plugins_path
        return {
            "code": 0,
            "message": "ok",
            "data": {
                "presets": _gen.PRESETS,
                "allowed_permissions": list(_gen.ALLOWED_PERMISSIONS),
                "allowed_setting_types": list(_gen.ALLOWED_SETTING_TYPES),
                "reserved_routes": sorted(_gen.RESERVED_ROUTES),
                "existing_plugins": _list_existing_plugin_ids(plugins_dir),
                "plugins_writable": _gen.is_plugins_dir_writable(plugins_dir),
                "defaults": {
                    "author": str(ctx.config.get("default_author", "local") or "local"),
                    "version": str(ctx.config.get("default_version", "0.1.0") or "0.1.0"),
                    "include_tests": bool(ctx.config.get("include_tests_by_default", True)),
                },
            },
        }

    @router.post("/preview")
    def preview_scaffold(body: ScaffoldPayload) -> dict[str, Any]:
        spec = _validate_or_app_error(body)
        existing = set(_list_existing_plugin_ids(ctx.settings.plugins_path))
        files = _gen.generate_plugin_files(spec)
        file_list = [
            {
                "path": rel_path,
                "content": content,
                "bytes": len(content.encode("utf-8")),
            }
            for rel_path, content in files.items()
        ]
        return {
            "code": 0,
            "message": "脚手架代码已生成",
            "data": {
                "plugin_id": spec.plugin_id,
                "conflict": spec.plugin_id in existing,
                "file_count": len(file_list),
                "files": file_list,
                "cli_command": _format_cli_command(spec),
            },
        }

    @router.post("/download-zip")
    def download_scaffold_zip(body: ScaffoldPayload) -> Response:
        spec = _validate_or_app_error(body)
        zip_bytes = _gen.build_plugin_zip_bytes(spec)
        filename = f"{spec.plugin_id}-plugin-scaffold.zip"
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @router.post("/write", status_code=201)
    def write_scaffold_to_disk(body: ScaffoldPayload) -> dict[str, Any]:
        spec = _validate_or_app_error(body)
        if spec.plugin_id in ("web-clipper", "plugin-scaffold"):
            raise AppError("E-4003", f"禁止通过生成器覆盖核心内置插件: {spec.plugin_id}", status_code=403)

        plugins_dir = ctx.settings.plugins_path
        if not _gen.is_plugins_dir_writable(plugins_dir):
            raise AppError(
                "E-4003",
                "当前插件目录为只读挂载（Docker 生产环境），请使用「下载 ZIP 安装包」并在宿主机 plugins/ 目录解压，或运行宿主机 CLI 脚本。",
                status_code=400,
            )

        try:
            written = _gen.write_plugin_scaffold_to_dir(spec, plugins_dir, overwrite=body.overwrite)
        except _gen.ScaffoldValidationError as exc:
            raise AppError("E-3001", str(exc), status_code=400) from exc

        return {
            "code": 0,
            "message": f"已在 plugins/{spec.plugin_id} 生成 {len(written)} 个文件，重启后端后即可生效",
            "data": {
                "plugin_id": spec.plugin_id,
                "written_count": len(written),
                "files": written,
            },
        }

    ctx.include_router(router)
