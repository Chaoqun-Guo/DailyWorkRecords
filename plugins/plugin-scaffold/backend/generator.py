"""Pure-stdlib plugin scaffold generator shared by the Web UI and host CLI."""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
SETTING_KEY_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,47}$")
RESERVED_PLUGIN_IDS = frozenset({"all", "core", "system", "admin", "plugins"})
RESERVED_ROUTES = frozenset(
    {
        "login",
        "dashboard",
        "notes",
        "tasks",
        "projects",
        "problems",
        "reports",
        "knowledge",
        "search",
        "settings",
        "share",
    }
)

ALLOWED_PERMISSIONS: tuple[dict[str, str], ...] = (
    {"id": "records:read", "label": "读取工作记录 (ctx.records)"},
    {"id": "records:write", "label": "创建/修改工作记录 (ctx.records)"},
    {"id": "knowledge:read", "label": "读取知识库文档 (ctx.knowledge)"},
    {"id": "knowledge:write", "label": "创建/修改知识库文档 (ctx.knowledge)"},
    {"id": "attachments:read", "label": "读取系统附件 (ctx.attachments)"},
    {"id": "attachments:write", "label": "上传/保存附件 (ctx.attachments)"},
    {"id": "tasks:read", "label": "读取待办任务 (ctx.tasks)"},
    {"id": "tasks:write", "label": "创建/更新待办任务 (ctx.tasks)"},
    {"id": "projects:read", "label": "读取项目与里程碑 (ctx.projects)"},
    {"id": "projects:write", "label": "创建/更新项目 (ctx.projects)"},
    {"id": "problems:read", "label": "读取问题追踪记录 (ctx.problems)"},
    {"id": "problems:write", "label": "创建/更新问题 (ctx.problems)"},
    {"id": "reports:read", "label": "读取日报/周报/月报 (ctx.reports)"},
    {"id": "reports:write", "label": "生成/修改报告 (ctx.reports)"},
    {"id": "llm:invoke", "label": "调用系统 LLM 模型 (ctx.llm)"},
    {"id": "scheduler:register", "label": "注册后台定时任务 (ctx.register_scheduler)"},
    {"id": "network:outbound", "label": "访问公网 HTTP 服务（需自行校验 SSRF）"},
)
ALLOWED_PERMISSION_IDS = frozenset(item["id"] for item in ALLOWED_PERMISSIONS)
ALLOWED_SETTING_TYPES = ("string", "secret", "boolean", "number", "select")

PRESETS: dict[str, dict[str, Any]] = {
    "full": {
        "label": "全栈功能插件（独立页面 + 仪表盘卡片 + 后端接口）",
        "include_backend": True,
        "include_frontend": True,
        "include_route": True,
        "include_widget": True,
        "include_style": True,
        "include_tests": True,
        "permissions": ["records:write", "knowledge:read"],
    },
    "dashboard-widget": {
        "label": "仪表盘微件（首页卡片 + 轻量状态接口）",
        "include_backend": True,
        "include_frontend": True,
        "include_route": False,
        "include_widget": True,
        "include_style": True,
        "include_tests": True,
        "permissions": [],
    },
    "scheduler-worker": {
        "label": "后台定时助手（周期任务 + 加密配置 + 状态页）",
        "include_backend": True,
        "include_frontend": True,
        "include_route": True,
        "include_widget": False,
        "include_style": True,
        "include_tests": True,
        "permissions": ["scheduler:register", "knowledge:write"],
    },
    "frontend-only": {
        "label": "纯前端扩展（原生 ESM 页面/微件，无后端）",
        "include_backend": False,
        "include_frontend": True,
        "include_route": True,
        "include_widget": True,
        "include_style": True,
        "include_tests": False,
        "permissions": [],
    },
}


class ScaffoldValidationError(ValueError):
    """Raised when user-supplied plugin scaffold options fail validation."""


@dataclass
class SettingFieldSpec:
    key: str
    label: str
    type: str = "string"
    default: Any = ""
    options: list[str] = field(default_factory=list)


@dataclass
class ScaffoldSpec:
    plugin_id: str
    name: str
    version: str = "0.1.0"
    description: str = ""
    author: str = "local"
    default_enabled: bool = True
    permissions: list[str] = field(default_factory=list)
    include_backend: bool = True
    include_frontend: bool = True
    include_route: bool = True
    include_widget: bool = True
    include_style: bool = True
    include_tests: bool = True
    route_path: str = ""
    nav_label: str = ""
    nav_icon: str = "🧩"
    settings_schema: list[SettingFieldSpec] = field(default_factory=list)


def _coerce_setting_field(raw: dict[str, Any]) -> SettingFieldSpec:
    if not isinstance(raw, dict):
        raise ScaffoldValidationError("配置项格式必须为对象")
    key = str(raw.get("key") or "").strip()
    label = str(raw.get("label") or "").strip()
    ftype = str(raw.get("type") or "string").strip()
    if not SETTING_KEY_RE.match(key):
        raise ScaffoldValidationError(f"配置项 key '{key}' 不合法（需字母或下划线开头，仅含字母/数字/下划线）")
    if not label:
        raise ScaffoldValidationError(f"配置项 '{key}' 的显示名称不能为空")
    if ftype not in ALLOWED_SETTING_TYPES:
        raise ScaffoldValidationError(f"配置项 '{key}' 类型不支持: {ftype}")

    options: list[str] = []
    if ftype == "select":
        raw_opts = raw.get("options") or []
        if isinstance(raw_opts, str):
            options = [s.strip() for s in re.split(r"[,，\n]", raw_opts) if s.strip()]
        elif isinstance(raw_opts, list):
            options = [str(s).strip() for s in raw_opts if str(s).strip()]
        if not options:
            raise ScaffoldValidationError(f"下拉配置项 '{key}' 至少需要 1 个候选项")

    raw_def = raw.get("default")
    default: Any
    if ftype == "boolean":
        if isinstance(raw_def, bool):
            default = raw_def
        elif isinstance(raw_def, str):
            default = raw_def.strip().lower() in ("true", "1", "yes", "on")
        else:
            default = bool(raw_def)
    elif ftype == "number":
        try:
            default = int(raw_def) if raw_def not in ("", None) else 0
        except (TypeError, ValueError) as exc:
            raise ScaffoldValidationError(f"数字配置项 '{key}' 默认值必须为整数") from exc
    elif ftype == "secret":
        default = ""
    elif ftype == "select":
        cand = str(raw_def or "").strip()
        default = cand if cand in options else options[0]
    else:
        default = "" if raw_def is None else str(raw_def)

    return SettingFieldSpec(key=key, label=label, type=ftype, default=default, options=options)


def validate_scaffold_spec(raw: dict[str, Any]) -> ScaffoldSpec:
    """Normalize and strictly validate a scaffold specification dictionary."""
    if not isinstance(raw, dict):
        raise ScaffoldValidationError("请求体必须为 JSON 对象")

    plugin_id = str(raw.get("plugin_id") or "").strip()
    if not PLUGIN_ID_RE.match(plugin_id):
        raise ScaffoldValidationError("插件 ID 必须为小写字母、数字或连字符组成（1~48 字符，如 my-plugin）")
    if plugin_id in RESERVED_PLUGIN_IDS:
        raise ScaffoldValidationError(f"插件 ID '{plugin_id}' 为系统保留名称")

    name = str(raw.get("name") or "").strip()
    if not name:
        raise ScaffoldValidationError("插件显示名称不能为空")

    version = str(raw.get("version") or "0.1.0").strip() or "0.1.0"
    if not re.match(r"^[0-9A-Za-z._-]{1,24}$", version):
        raise ScaffoldValidationError("版本号格式不合法（例如 0.1.0）")

    description = str(raw.get("description") or "").strip() or f"{name} 扩展插件"
    author = str(raw.get("author") or "local").strip() or "local"
    default_enabled = bool(raw.get("default_enabled", True))

    include_backend = bool(raw.get("include_backend", True))
    include_frontend = bool(raw.get("include_frontend", True))
    if not include_backend and not include_frontend:
        raise ScaffoldValidationError("插件至少需要启用「后端接口」或「前端扩展」中的一项")

    include_route = bool(raw.get("include_route", include_frontend)) if include_frontend else False
    include_widget = bool(raw.get("include_widget", False)) if include_frontend else False
    if include_frontend and not include_route and not include_widget:
        raise ScaffoldValidationError("启用前端扩展时，请至少勾选「独立页面路由」或「仪表盘卡片」中的一项")

    include_style = bool(raw.get("include_style", True)) if include_frontend else False
    include_tests = bool(raw.get("include_tests", True))

    route_path = str(raw.get("route_path") or plugin_id).strip()
    if include_route:
        if not PLUGIN_ID_RE.match(route_path):
            raise ScaffoldValidationError("前端路由路径必须符合 [a-z0-9-] 格式")
        if route_path in RESERVED_ROUTES:
            raise ScaffoldValidationError(f"前端路由 '{route_path}' 与系统内置页面冲突")

    nav_label = str(raw.get("nav_label") or name).strip() or name
    nav_icon = (str(raw.get("nav_icon") or "🧩").strip() or "🧩")[:8]

    raw_perms = raw.get("permissions") or []
    if not isinstance(raw_perms, list):
        raise ScaffoldValidationError("permissions 必须为字符串数组")
    permissions: list[str] = []
    for p in raw_perms:
        sp = str(p).strip()
        if not sp:
            continue
        if sp not in ALLOWED_PERMISSION_IDS:
            raise ScaffoldValidationError(f"未知插件权限声明: {sp}")
        if sp not in permissions:
            permissions.append(sp)

    if not include_backend:
        permissions = []

    raw_schema = raw.get("settings_schema") or []
    if not isinstance(raw_schema, list):
        raise ScaffoldValidationError("settings_schema 必须为数组")
    seen_keys: set[str] = set()
    settings_schema: list[SettingFieldSpec] = []
    for item in raw_schema:
        field_spec = _coerce_setting_field(item)
        if field_spec.key in seen_keys:
            raise ScaffoldValidationError(f"存在重复的配置项 key: {field_spec.key}")
        seen_keys.add(field_spec.key)
        settings_schema.append(field_spec)

    return ScaffoldSpec(
        plugin_id=plugin_id,
        name=name,
        version=version,
        description=description,
        author=author,
        default_enabled=default_enabled,
        permissions=permissions,
        include_backend=include_backend,
        include_frontend=include_frontend,
        include_route=include_route,
        include_widget=include_widget,
        include_style=include_style,
        include_tests=include_tests,
        route_path=route_path,
        nav_label=nav_label,
        nav_icon=nav_icon,
        settings_schema=settings_schema,
    )


def _render_manifest(spec: ScaffoldSpec) -> str:
    schema_out: list[dict[str, Any]] = []
    for f in spec.settings_schema:
        row: dict[str, Any] = {"key": f.key, "label": f.label, "type": f.type}
        if f.type != "secret":
            row["default"] = f.default
        if f.type == "select":
            row["options"] = f.options
        schema_out.append(row)

    manifest: dict[str, Any] = {
        "id": spec.plugin_id,
        "name": spec.name,
        "version": spec.version,
        "min_app_version": "1.0.0",
        "description": spec.description,
        "author": spec.author,
        "default_enabled": spec.default_enabled,
        "permissions": spec.permissions,
    }
    if spec.include_backend:
        manifest["backend"] = {"entry": "backend/entry.py:register"}
    if spec.include_frontend:
        fe: dict[str, str] = {"entry": "frontend/index.js"}
        if spec.include_style:
            fe["style"] = "frontend/style.css"
        manifest["frontend"] = fe
    manifest["settings_schema"] = schema_out
    return json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"


def _render_backend_entry(spec: ScaffoldSpec) -> str:
    has_records = any(p.startswith("records:") for p in spec.permissions)
    has_knowledge = any(p.startswith("knowledge:") for p in spec.permissions)
    has_llm = "llm:invoke" in spec.permissions
    has_sched = "scheduler:register" in spec.permissions

    lines: list[str] = [
        f'"""Backend entrypoint for plugin {spec.plugin_id}."""',
        "",
        "from __future__ import annotations",
        "",
        "import json",
        "from pathlib import Path",
        "from typing import Any",
        "",
        "from pydantic import BaseModel, Field",
        "",
        "from app.plugins.manager import PluginContext",
        "from app.utils.file_utils import atomic_write_text",
        "from app.utils.time_utils import now_iso",
        "",
        "",
        "class ActionRequest(BaseModel):",
        '    note: str = Field(default="", max_length=2000)',
        "",
        "",
        "def _state_file(ctx: PluginContext) -> Path:",
        '    return ctx.data_dir / "state.json"',
        "",
        "",
        "def _load_state(ctx: PluginContext) -> dict[str, Any]:",
        "    path = _state_file(ctx)",
        "    if not path.is_file():",
        '        return {"runs": 0, "last_note": "", "updated_at": ""}',
        "    try:",
        '        data = json.loads(path.read_text(encoding="utf-8"))',
        '        return data if isinstance(data, dict) else {"runs": 0}',
        "    except Exception:",
        '        return {"runs": 0}',
        "",
        "",
        "def _save_state(ctx: PluginContext, state: dict[str, Any]) -> None:",
        "    atomic_write_text(_state_file(ctx), json.dumps(state, ensure_ascii=False, indent=2))",
        "",
        "",
        "def register(ctx: PluginContext) -> None:",
        f'    """Register API routes for {spec.plugin_id}."""',
        "    router = ctx.create_router()",
        "",
        '    @router.get("/info")',
        "    def get_info() -> dict[str, Any]:",
        "        state = _load_state(ctx)",
        "        return {",
        '            "code": 0,',
        '            "message": "ok",',
        '            "data": {',
        '                "plugin_id": ctx.plugin_id,',
        '                "config": ctx.config.get_all(include_secrets=False),',
        '                "state": state,',
        "            },",
        "        }",
        "",
        '    @router.post("/action")',
        "    def run_action(body: ActionRequest) -> dict[str, Any]:",
        "        state = _load_state(ctx)",
        '        state["runs"] = int(state.get("runs") or 0) + 1',
        '        state["last_note"] = body.note.strip()',
        '        state["updated_at"] = now_iso(ctx.settings.tz)',
        "        _save_state(ctx, state)",
        '        extra: dict[str, Any] = {}',
    ]

    if has_records:
        lines.extend(
            [
                "        # ctx.records 已授权（需在生产逻辑中显式传参写入或检索工作记录）",
                '        extra["records_sdk_ready"] = ctx.records is not None',
            ]
        )
    if has_knowledge:
        lines.extend(
            [
                "        # ctx.knowledge 已授权（可用于读取或写入知识库文档）",
                '        extra["knowledge_sdk_ready"] = ctx.knowledge is not None',
            ]
        )
    if has_llm:
        lines.extend(
            [
                "        # ctx.llm 已授权（可调用 LLMService；未配置 API Key 时应安全降级）",
                '        extra["llm_configured"] = ctx.llm.is_configured()',
            ]
        )

    lines.extend(
        [
            '        return {"code": 0, "message": "执行成功", "data": {"state": state, **extra}}',
        ]
    )

    if has_sched:
        lines.extend(
            [
                "",
                "    def _periodic_job() -> None:",
                f'        ctx.logger.info("Running scheduled task for {spec.plugin_id}")',
                "",
                "    ctx.register_scheduler(3600, _periodic_job)",
            ]
        )

    lines.extend(["", "    ctx.include_router(router)", ""])
    return "\n".join(lines)


def _render_frontend_index(spec: ScaffoldSpec) -> str:
    cls_prefix = f"plg-{spec.plugin_id}"
    lines: list[str] = [
        f"const PLUGIN_NAME = {json.dumps(spec.name, ensure_ascii=False)};",
        f"const PLUGIN_ICON = {json.dumps(spec.nav_icon, ensure_ascii=False)};",
        f"const PLUGIN_DESC = {json.dumps(spec.description, ensure_ascii=False)};",
        "",
        "export function register(uiCtx) {",
    ]

    if spec.include_route:
        if spec.include_backend:
            lines.extend(
                [
                    "  async function renderPage(container) {",
                    "    container.innerHTML = `",
                    '      <div class="page-header">',
                    '        <h1 class="page-title">${uiCtx.escapeHtml(PLUGIN_ICON)} ${uiCtx.escapeHtml(PLUGIN_NAME)}</h1>',
                    '        <span class="badge badge-primary">插件扩展</span>',
                    "      </div>",
                    f'      <div class="card {cls_prefix}-card">',
                    f'        <p class="{cls_prefix}-desc">${{uiCtx.escapeHtml(PLUGIN_DESC)}}</p>',
                    '        <div class="form-group">',
                    '          <label class="form-label">示例输入参数</label>',
                    '          <div style="display:flex;gap:8px;flex-wrap:wrap">',
                    '            <input id="plg-note-input" class="input" style="flex:1;min-width:220px" placeholder="输入测试内容…" />',
                    '            <button class="btn btn-primary btn-sm" id="plg-run-btn">执行示例动作</button>',
                    "          </div>",
                    "        </div>",
                    '        <pre id="plg-status-box" class="plg-output-box">加载中…</pre>',
                    "      </div>",
                    "    `;",
                    "",
                    '    const statusBox = container.querySelector("#plg-status-box");',
                    "    async function refresh() {",
                    "      try {",
                    '        const info = await uiCtx.api.get("info");',
                    "        statusBox.textContent = JSON.stringify(info, null, 2);",
                    "      } catch (err) {",
                    "        statusBox.textContent = `加载失败: ${err.message}`;",
                    "      }",
                    "    }",
                    "",
                    '    container.querySelector("#plg-run-btn").onclick = async () => {',
                    '      const note = container.querySelector("#plg-note-input").value;',
                    "      try {",
                    '        const res = await uiCtx.api.post("action", { note });',
                    '        uiCtx.showToast("插件动作执行成功", "success");',
                    "        statusBox.textContent = JSON.stringify(res, null, 2);",
                    "      } catch (err) {",
                    '        uiCtx.showToast(err.message || "执行失败", "error");',
                    "      }",
                    "    };",
                    "",
                    "    await refresh();",
                    "  }",
                ]
            )
        else:
            lines.extend(
                [
                    "  async function renderPage(container) {",
                    "    container.innerHTML = `",
                    '      <div class="page-header">',
                    '        <h1 class="page-title">${uiCtx.escapeHtml(PLUGIN_ICON)} ${uiCtx.escapeHtml(PLUGIN_NAME)}</h1>',
                    '        <span class="badge badge-primary">纯前端插件</span>',
                    "      </div>",
                    f'      <div class="card {cls_prefix}-card">',
                    f'        <p class="{cls_prefix}-desc">${{uiCtx.escapeHtml(PLUGIN_DESC)}}</p>',
                    '        <button class="btn btn-primary btn-sm" id="plg-ping-btn">测试交互提示</button>',
                    "      </div>",
                    "    `;",
                    '    container.querySelector("#plg-ping-btn").onclick = () => {',
                    '      uiCtx.showToast(`${PLUGIN_NAME} 已就绪`, "success");',
                    "    };",
                    "  }",
                ]
            )

        lines.extend(
            [
                "",
                f'  uiCtx.registerRoute({json.dumps(spec.route_path)}, {{',
                f"    label: {json.dumps(spec.nav_label, ensure_ascii=False)},",
                "    icon: PLUGIN_ICON,",
                "    render: renderPage,",
                "  });",
            ]
        )

    if spec.include_widget:
        target_hash = f"#/{spec.route_path}" if spec.include_route else "#/settings"
        btn_label = "打开插件页" if spec.include_route else "前往插件设置"
        lines.extend(
            [
                "",
                "  uiCtx.registerDashboardWidget({",
                f"    id: {json.dumps(spec.plugin_id + '-widget')},",
                "    title: `${PLUGIN_ICON} ${PLUGIN_NAME}`,",
                "    render: (el) => {",
                "      el.innerHTML = `",
                '        <p style="font-size:12px;color:var(--color-text-secondary);margin:0 0 10px 0">${uiCtx.escapeHtml(PLUGIN_DESC)}</p>',
                f'        <button class="btn btn-sm btn-primary" data-plg-nav>{btn_label}</button>',
                "      `;",
                '      el.querySelector("[data-plg-nav]").onclick = () => {',
                f"        window.location.hash = {json.dumps(target_hash)};",
                "      };",
                "    },",
                "  });",
            ]
        )

    lines.extend(["}", ""])
    return "\n".join(lines)


def _render_frontend_style(spec: ScaffoldSpec) -> str:
    cls_prefix = f"plg-{spec.plugin_id}"
    return (
        f".{cls_prefix}-card {{\n"
        f"  max-width: 820px;\n"
        f"}}\n\n"
        f".{cls_prefix}-desc {{\n"
        f"  font-size: 13px;\n"
        f"  color: var(--color-text-secondary);\n"
        f"  margin-top: 0;\n"
        f"}}\n\n"
        f".plg-output-box {{\n"
        f"  margin: 12px 0 0 0;\n"
        f"  padding: 12px;\n"
        f"  border-radius: 6px;\n"
        f"  border: 1px solid var(--color-border);\n"
        f"  background: var(--color-bg-secondary);\n"
        f"  font-size: 12px;\n"
        f"  overflow-x: auto;\n"
        f"}}\n"
    )


def _render_pytest_template(spec: ScaffoldSpec) -> str:
    py_ident = spec.plugin_id.replace("-", "_")
    lines: list[str] = [
        f'"""Automated smoke/integration tests for plugin {spec.plugin_id}."""',
        "",
        "from __future__ import annotations",
        "",
        "from fastapi.testclient import TestClient",
        "",
        "",
        f"def test_{py_ident}_manifest_discovered(client: TestClient, auth_headers: dict[str, str]):",
        '    res = client.get("/api/v1/plugins", headers=auth_headers)',
        "    assert res.status_code == 200",
        '    items = res.json()["data"]["items"]',
        f'    plg = next((it for it in items if it["id"] == "{spec.plugin_id}"), None)',
        "    assert plg is not None",
        '    assert plg["load_error"] is None',
        "",
    ]

    if spec.include_backend:
        lines.extend(
            [
                f"def test_{py_ident}_routes_and_disable_guard(client: TestClient, auth_headers: dict[str, str]):",
                f'    assert client.post("/api/v1/plugins/{spec.plugin_id}/enable", headers=auth_headers).status_code == 200',
                f'    info = client.get("/api/v1/plugins/{spec.plugin_id}/info", headers=auth_headers)',
                "    assert info.status_code == 200",
                f'    act = client.post("/api/v1/plugins/{spec.plugin_id}/action", headers=auth_headers, json={{"note": "smoke"}})',
                "    assert act.status_code == 200",
                '    assert act.json()["data"]["state"]["runs"] >= 1',
                "",
                f'    assert client.post("/api/v1/plugins/{spec.plugin_id}/disable", headers=auth_headers).status_code == 200',
                f'    blocked = client.get("/api/v1/plugins/{spec.plugin_id}/info", headers=auth_headers)',
                "    assert blocked.status_code == 403",
                '    assert blocked.json()["code"] == "E-4004"',
                "",
            ]
        )

    if spec.include_frontend:
        lines.extend(
            [
                f"def test_{py_ident}_frontend_assets_served(client: TestClient):",
                f'    assert client.get("/plugins/{spec.plugin_id}/frontend/index.js").status_code == 200',
            ]
        )
        if spec.include_style:
            lines.append(
                f'    assert client.get("/plugins/{spec.plugin_id}/frontend/style.css").status_code == 200'
            )
        lines.append("")

    return "\n".join(lines)


def _render_readme(spec: ScaffoldSpec) -> str:
    py_ident = spec.plugin_id.replace("-", "_")
    perms = ", ".join(f"`{p}`" for p in spec.permissions) or "无特权要求"
    lines = [
        f"# {spec.name} (`{spec.plugin_id}`)",
        "",
        f"> 版本：`v{spec.version}` · 作者：`{spec.author}` · 权限：{perms}",
        "",
        spec.description,
        "",
        "## 安装与激活步骤",
        "",
        f"1. 将本目录解压或放置到项目根目录 `plugins/{spec.plugin_id}/`。",
        "2. 重启后端容器使后端路由与静态目录生效：",
        "   ```bash",
        "   docker compose up -d --build backend",
        "   ```",
        "3. 登录 Web 控制台后，可在 **「系统设置 → 🧩 插件扩展管理」** 中启停与配置本插件。",
        "",
    ]
    if spec.include_tests:
        lines.extend(
            [
                "## 运行插件测试",
                "",
                "```bash",
                f".venv/bin/pytest plugins/{spec.plugin_id}/tests/test_{py_ident}.py -v",
                "```",
                "",
            ]
        )
    return "\n".join(lines)


def generate_plugin_files(spec: ScaffoldSpec) -> dict[str, str]:
    """Generate a mapping of relative path (under <plugin_id>/) -> UTF-8 source text."""
    root = spec.plugin_id
    files: dict[str, str] = {
        f"{root}/plugin.json": _render_manifest(spec),
        f"{root}/README.md": _render_readme(spec),
    }
    if spec.include_backend:
        files[f"{root}/backend/entry.py"] = _render_backend_entry(spec)
    if spec.include_frontend:
        files[f"{root}/frontend/index.js"] = _render_frontend_index(spec)
        if spec.include_style:
            files[f"{root}/frontend/style.css"] = _render_frontend_style(spec)
    if spec.include_tests:
        py_ident = spec.plugin_id.replace("-", "_")
        files[f"{root}/tests/test_{py_ident}.py"] = _render_pytest_template(spec)
    return files


def build_plugin_zip_bytes(spec: ScaffoldSpec) -> bytes:
    """Package generated plugin scaffold files into an in-memory deterministic ZIP archive."""
    files = generate_plugin_files(spec)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel_path, content in files.items():
            zf.writestr(rel_path, content.encode("utf-8"))
    return buf.getvalue()


def is_plugins_dir_writable(plugins_dir: Path) -> bool:
    """Check whether plugins_dir can safely accept new plugin directories (false under Docker :ro)."""
    try:
        if not plugins_dir.exists():
            return False
        probe = plugins_dir / ".scaffold_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def write_plugin_scaffold_to_dir(
    spec: ScaffoldSpec, plugins_dir: Path, overwrite: bool = False
) -> list[str]:
    """Write generated scaffold files under plugins_dir/<plugin_id>/ safely."""
    base = plugins_dir.resolve()
    target_root = (base / spec.plugin_id).resolve()
    if target_root.parent != base:
        raise ScaffoldValidationError("非法的目标插件路径")

    if target_root.exists() and not overwrite:
        raise ScaffoldValidationError(f"目标插件目录已存在: {spec.plugin_id}")

    files = generate_plugin_files(spec)
    written: list[str] = []
    try:
        for rel_path, content in files.items():
            # Strip leading '<plugin_id>/' to anchor cleanly on target_root
            inner = rel_path.split("/", 1)[1]
            dest = (target_root / inner).resolve()
            dest.relative_to(target_root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            written.append(str(dest))
    except OSError as exc:
        raise ScaffoldValidationError(f"写入插件目录失败（可能是只读挂载）: {exc}") from exc

    return written
