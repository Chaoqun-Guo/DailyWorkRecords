"""Agent Companion plugin backend: Chrome MV3 clipper ZIP builder, MCP stdio bridge & probe."""

from __future__ import annotations

import copy
import io
import json
import threading
import zipfile
from pathlib import Path
from typing import Any

from fastapi import Response
from pydantic import BaseModel, Field

from app.plugins.manager import PluginContext
from app.exceptions import AppError
from app.routers.mcp import MCP_TOOLS, execute_entity_tool
from app.schemas.common import ok_response
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso

_LOCK = threading.RLock()

_BRIDGE_PY = '''#!/usr/bin/env python3
"""Zero-dependency Stdio-to-HTTP MCP bridge for DailyWorkRecords (/api/v1/mcp)."""
import json
import os
import sys
import urllib.request

SERVER_URL = os.environ.get("WORKLOG_URL", "http://localhost:8080").rstrip("/")
TOKEN = os.environ.get("WORKLOG_TOKEN", "")

def main():
    endpoint = f"{SERVER_URL}/api/v1/mcp"
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except Exception:
            continue
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Worklog-Token": TOKEN,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode("utf-8")
                sys.stdout.write(body + "\\n")
                sys.stdout.flush()
        except Exception as exc:
            err = {"jsonrpc": "2.0", "id": payload.get("id"), "error": {"code": -32000, "message": str(exc)}}
            sys.stdout.write(json.dumps(err) + "\\n")
            sys.stdout.flush()

if __name__ == "__main__":
    main()
'''


class ExtensionExportRequest(BaseModel):
    server_url: str = Field(default="http://localhost:8080", min_length=4, max_length=300)
    default_target: str = Field(default="knowledge")


class ProbeMcpRequest(BaseModel):
    confirm_write: bool = Field(default=False, strict=True)
    tool_name: str = Field(..., min_length=1, max_length=80)
    arguments: dict[str, Any] = Field(default_factory=dict)


def _logs_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "probe_logs.json"


def _load_logs(ctx: PluginContext) -> list[dict[str, Any]]:
    p = _logs_path(ctx)
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:
        return []


def _append_log(ctx: PluginContext, entry: dict[str, Any]) -> None:
    with _LOCK:
        items = _load_logs(ctx)
        items.insert(0, entry)
        atomic_write_text(_logs_path(ctx), json.dumps(items[:30], ensure_ascii=False, indent=2))


def register(ctx: PluginContext) -> None:
    router = ctx.create_router()
    # The local probe is limited to this manifest. It cannot impersonate an MCP administrator.
    permissions = {
        "list_projects": "projects:read", "list_records": "records:read", "list_tasks": "tasks:read",
        "create_task": "tasks:write", "update_task_status": "tasks:write",
        "create_record": "records:write", "create_knowledge": "knowledge:write",
    }
    readable = {kind for kind in ("record", "task", "knowledge")
                if ("knowledge" if kind == "knowledge" else kind + "s") + ":read" in ctx.permissions}
    allowed = {name for name, perm in permissions.items() if perm in ctx.permissions}
    if readable:
        allowed.update(("get_entity", "search_vault"))
    tools = {tool["name"]: copy.deepcopy(tool) for tool in MCP_TOOLS if tool["name"] in allowed}
    if readable:
        tools["get_entity"]["inputSchema"]["properties"]["entity_type"]["enum"] = sorted(readable)
        tools["search_vault"]["inputSchema"]["properties"]["types"]["description"] = "可检索 " + ",".join(sorted(readable))
        tools["search_vault"]["description"] = "在插件获准读取的类型中执行全文检索"

    @router.get("/config-preview")
    def config_preview():
        base = str(ctx.config.get("default_server_url") or "http://localhost:8080").rstrip("/")
        mcp_config = {
            "mcpServers": {
                "dailyworkrecords": {
                    "command": "python3",
                    "args": ["/path/to/worklog_mcp_bridge.py"],
                    "env": {
                        "WORKLOG_URL": base,
                        "WORKLOG_TOKEN": "wl_your_mcp_scoped_token_here",
                    },
                }
            }
        }
        return ok_response(
            {
                "default_server_url": base,
                "mcp_endpoint": f"{base}/api/v1/mcp",
                "clip_endpoint": f"{base}/api/v1/ingest/clip",
                "tools": list(tools.values()),
                "mcp_client_config": mcp_config,
                "logs": [
                    {key: item.get(key) for key in ("tool", "ok", "called_at", "argument_count")}
                    for item in _load_logs(ctx) if isinstance(item, dict)
                ],
            }
        )

    @router.post("/export-extension-zip")
    def export_extension_zip(body: ExtensionExportRequest):
        base = body.server_url.strip().rstrip("/")
        target = "record" if body.default_target == "record" else "knowledge"
        manifest = {
            "manifest_version": 3,
            "name": "DailyWorkRecords 一键剪藏伴侣",
            "version": "1.0.0",
            "description": "一键将网页正文与选中文本剪藏至个人 DailyWorkRecords 知识库或工作记录",
            "permissions": ["activeTab", "scripting", "storage"],
            "host_permissions": [f"{base}/*"],
            "action": {"default_popup": "popup.html", "default_title": "剪藏到 Worklog"},
        }
        popup_html = """<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="UTF-8" /><style>
body{font-family:system-ui,sans-serif;width:330px;padding:12px;margin:0;color:#0f172a}
label{display:block;font-size:12px;font-weight:600;margin:8px 0 4px}
input,select,textarea,button{width:100%;box-sizing:border-box;padding:7px 9px;border:1px solid #cbd5e1;border-radius:6px;font-size:12px}
button{margin-top:10px;background:#2563eb;color:#fff;border:none;font-weight:600;cursor:pointer}
#msg{margin-top:8px;font-size:12px}
</style></head>
<body>
  <div style="font-weight:700;font-size:14px">📎 剪藏到 DailyWorkRecords</div>
  <label>服务地址</label><input id="srv" />
  <label>Clipper Token (wl_...)</label><input id="tok" type="password" />
  <label>文章标题</label><input id="ttl" />
  <label>归档目标</label><select id="tgt"><option value="knowledge">知识库</option><option value="record">工作记录</option></select>
  <label>标签 (逗号分隔)</label><input id="tags" value="网页剪藏" />
  <label>正文 / 选区摘要</label><textarea id="txt" rows="5"></textarea>
  <button id="go">立即剪藏入库</button>
  <div id="msg"></div>
  <script src="popup.js"></script>
</body></html>
"""
        popup_js = f"""const DEFAULT_CFG = {json.dumps({"server": base, "token": "", "target": target}, ensure_ascii=False)};
document.addEventListener("DOMContentLoaded", async () => {{
  const srv = document.getElementById("srv");
  const tok = document.getElementById("tok");
  const tgt = document.getElementById("tgt");
  const ttl = document.getElementById("ttl");
  const txt = document.getElementById("txt");
  const msg = document.getElementById("msg");
  const saved = await chrome.storage.local.get(["server", "token", "target"]);
  srv.value = saved.server || DEFAULT_CFG.server;
  tok.value = saved.token || DEFAULT_CFG.token;
  tgt.value = saved.target || DEFAULT_CFG.target;

  const [tab] = await chrome.tabs.query({{ active: true, currentWindow: true }});
  let pageUrl = tab?.url || "";
  ttl.value = tab?.title || "";
  if (tab?.id) {{
    try {{
      const [res] = await chrome.scripting.executeScript({{
        target: {{ tabId: tab.id }},
        func: () => {{
          const sel = window.getSelection()?.toString()?.trim() || "";
          const body = (document.body?.innerText || "").trim().slice(0, 6000);
          return {{ sel, body }};
        }},
      }});
      txt.value = res?.result?.sel || res?.result?.body || "";
    }} catch (_) {{}}
  }}

  document.getElementById("go").onclick = async () => {{
    await chrome.storage.local.set({{ server: srv.value.trim(), token: tok.value.trim(), target: tgt.value }});
    msg.textContent = "⏳ 发送中…";
    try {{
      const r = await fetch(srv.value.trim().replace(/\\/$/, "") + "/api/v1/ingest/clip", {{
        method: "POST",
        headers: {{ "Content-Type": "application/json", "X-Worklog-Token": tok.value.trim() }},
        body: JSON.stringify({{
          url: pageUrl,
          title: ttl.value.trim() || "网页剪藏",
          content_markdown: txt.value,
          target: tgt.value,
          tags: document.getElementById("tags").value.split(/[,，]/).map(x => x.trim()).filter(Boolean),
        }}),
      }});
      const data = await r.json();
      msg.textContent = r.ok ? "✅ 剪藏成功！" : ("❌ " + (data.message || r.status));
    }} catch (e) {{
      msg.textContent = "❌ 网络异常: " + e.message;
    }}
  }};
}});
"""
        content_js = """// DailyWorkRecords Clipper helper loaded"""

        bio = io.BytesIO()
        with zipfile.ZipFile(bio, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            zf.writestr("popup.html", popup_html)
            zf.writestr("popup.js", popup_js)
            zf.writestr("content.js", content_js)
        return Response(
            content=bio.getvalue(),
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="worklog_chrome_clipper_mv3.zip"'},
        )

    @router.get("/download-bridge")
    def download_bridge():
        return Response(
            content=_BRIDGE_PY.encode("utf-8"),
            media_type="text/x-python; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="worklog_mcp_bridge.py"'},
        )

    @router.post("/probe-mcp")
    def probe_mcp(body: ProbeMcpRequest):
        name, args = body.tool_name, body.arguments
        if name not in tools or (name == "get_entity" and str(args.get("entity_type")) not in readable):
            raise AppError("E-1003", "调试工具超出当前插件权限", status_code=403)
        if tools[name]["scope"] == "write" and not body.confirm_write:
            raise AppError("E-1003", "请先确认实际写入", status_code=403)
        required = tools[name].get("inputSchema", {}).get("required", [])
        if any(not str(args.get(key) or "").strip() for key in required):
            raise AppError("E-3001", "缺少必填调试参数", status_code=400)
        try:
            if name == "search_vault":
                types = {kind.strip() for kind in str(args.get("types") or "").split(",") if kind.strip()} or readable
                if not types <= readable:
                    raise AppError("E-1003", "检索类型超出插件权限", status_code=403)
                res = ctx.search.search(str(args.get("query") or ""), types=sorted(types), mode="fts",
                                        page_size=max(1, min(50, int(args.get("limit") or 10))))
            else:
                res = execute_entity_tool(name, args, lambda domain: getattr(ctx, domain))
        except (ValueError, TypeError, KeyError) as exc:
            raise AppError("E-3001", "请检查调试参数", status_code=400) from exc
        _append_log(
            ctx,
            {
                "tool": body.tool_name,
                "argument_count": len(args),
                "ok": True,
                "called_at": now_iso(ctx.settings.tz),
            },
        )
        return ok_response({"ok": True, "tool": body.tool_name, "result": res})

    ctx.include_router(router)
