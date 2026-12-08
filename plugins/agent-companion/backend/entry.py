"""Agent Companion plugin backend: Chrome MV3 clipper ZIP builder, MCP stdio bridge & probe."""

from __future__ import annotations

import io
import json
import threading
import zipfile
from pathlib import Path
from typing import Any

from fastapi import Response
from pydantic import BaseModel, Field

from app.plugins.manager import PluginContext
from app.routers.mcp import MCP_TOOLS, execute_mcp_tool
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
    api_token: str = Field(default="", max_length=256)
    default_target: str = Field(default="knowledge")


class ProbeMcpRequest(BaseModel):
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
                "tools": MCP_TOOLS,
                "mcp_client_config": mcp_config,
                "logs": _load_logs(ctx),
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
        popup_js = f"""const DEFAULT_CFG = {json.dumps({"server": base, "token": body.api_token.strip(), "target": target}, ensure_ascii=False)};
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
        res = execute_mcp_tool(
            body.tool_name,
            body.arguments,
            db=ctx.db,
            settings=ctx.settings,
            auth_scopes={"*"},
            is_admin=True,
        )
        _append_log(
            ctx,
            {
                "tool": body.tool_name,
                "arguments": body.arguments,
                "ok": True,
                "called_at": now_iso(ctx.settings.tz),
            },
        )
        return ok_response({"ok": True, "tool": body.tool_name, "result": res})

    ctx.include_router(router)
