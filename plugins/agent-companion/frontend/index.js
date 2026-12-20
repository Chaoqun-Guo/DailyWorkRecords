export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  async function downloadBlobPost(url, payload, filename) {
    const token = localStorage.getItem("worklog_access_token") || "";
    const resp = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify(payload),
    });
    if (!resp.ok) throw new Error(`导出失败 (${resp.status})`);
    const blob = await resp.blob();
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objUrl), 5000);
  }

  async function downloadWithAuth(url, filename) {
    const token = localStorage.getItem("worklog_access_token") || "";
    const resp = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
    if (!resp.ok) throw new Error(`下载失败 (${resp.status})`);
    const blob = await resp.blob();
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objUrl), 5000);
  }

  async function renderPage(container) {
    let preview = { tools: [], mcp_client_config: {}, default_server_url: window.location.origin, logs: [] };

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🔌 MCP 与浏览器扩展工坊</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">标准 MCP JSON-RPC 2.0 服务端配置 · Stdio 桥接脚本导出 · Chrome Manifest V3 剪藏扩展打包 · 在线调试</div>
        </div>
        <button type="button" class="btn btn-sm" id="ac-settings-btn">⚙️ 参数</button>
      </div>

      <div class="ac-grid">
        <div class="card">
          <h3 class="card-title">1. Chrome 一键剪藏扩展生成器 (MV3)</h3>
          <div class="form-group">
            <label class="form-label">Worklog 服务访问地址</label>
            <input id="ac-srv-url" class="input" value="${esc(window.location.origin)}" />
          </div>
          <div class="form-group">
            扩展 ZIP 不携带凭据。安装后核对服务地址，在扩展弹窗输入仅有 clipper:write 权限的令牌。
          </div>
          <div class="form-group">
            <label class="form-label">默认剪藏入库目标</label>
            <select id="ac-ext-target" class="select">
              <option value="knowledge">知识库</option>
              <option value="record">工作记录</option>
            </select>
          </div>
          <button type="button" class="btn btn-primary" id="ac-export-ext-btn">📦 生成并下载 Chrome 扩展 ZIP</button>
          <div style="font-size:12px;color:var(--color-text-muted);margin-top:8px">安装方法：解压后在 Chrome 打开 <code>chrome://extensions</code> → 开启开发者模式 → 加载已解压扩展程序。</div>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>2. AI IDE / Agent MCP 接入配置</span>
            <button type="button" class="btn btn-sm" id="ac-dl-bridge-btn">⬇️ 下载 Stdio 桥接脚本</button>
          </h3>
          <div style="font-size:12px;color:var(--color-text-muted);margin-bottom:6px">HTTP JSON-RPC 2.0 端点：<code>/api/v1/mcp</code>（需 <code>mcp:read</code> / <code>mcp:write</code> Scope）</div>
          <pre id="ac-mcp-json" class="ac-code-box">加载中…</pre>
          <div style="display:flex;justify-content:flex-end;margin-top:8px">
            <button type="button" class="btn btn-sm" id="ac-copy-mcp-btn">📋 复制配置 JSON</button>
          </div>
        </div>
      </div>

      <div class="card" style="margin-top:16px">
        <h3 class="card-title">3. 在线 MCP Tool 调试台</h3>
        <div class="ac-probe-row">
          <div class="form-group" style="margin:0">
            <label class="form-label">选择 MCP 工具</label>
            <select id="ac-tool-sel" class="select"></select>
          </div>
          <div class="form-group" style="margin:0">
            <label class="form-label">参数 JSON</label>
            <input id="ac-tool-args" class="input" value="{}" style="font-family:monospace" />
          </div>
          <button type="button" class="btn btn-primary" id="ac-probe-btn">▶ 执行调用</button>
        </div>
        <pre id="ac-probe-out" class="ac-code-box">等待执行…（仅列出插件已获授权的工具，写操作会修改真实数据）</pre>
      </div>
    `;

    container.querySelector("#ac-settings-btn").onclick = () => {
      window.location.hash = "#/settings";
    };

    try {
      preview = await uiCtx.api.get("config-preview");
      container.querySelector("#ac-srv-url").value = preview.default_server_url || window.location.origin;
      container.querySelector("#ac-mcp-json").textContent = JSON.stringify(preview.mcp_client_config || {}, null, 2);
      const sel = container.querySelector("#ac-tool-sel");
      sel.innerHTML = (preview.tools || [])
        .map((t) => `<option value="${esc(t.name)}">${esc(t.name)} (${esc(t.scope)})</option>`)
        .join("");
      sel.onchange = () => {
        const defaults = {
          search_vault: '{"query": "测试"}',
          ask_rag: '{"question": "总结近期工作重点"}',
          list_projects: "{}",
          list_records: '{"limit": 5}',
          list_tasks: '{"limit": 5}',
        };
        container.querySelector("#ac-tool-args").value = defaults[sel.value] || "{}";
      };
    } catch (err) {
      container.querySelector("#ac-mcp-json").textContent = err.message || "加载失败";
    }

    container.querySelector("#ac-export-ext-btn").onclick = async () => {
      try {
        await downloadBlobPost(
          "/api/v1/plugins/agent-companion/export-extension-zip",
          {
            server_url: container.querySelector("#ac-srv-url").value.trim() || window.location.origin,
            default_target: container.querySelector("#ac-ext-target").value,
          },
          "worklog_chrome_clipper_mv3.zip"
        );
        uiCtx.showToast("已生成并下载 Chrome 扩展压缩包", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "生成失败", "error");
      }
    };

    container.querySelector("#ac-dl-bridge-btn").onclick = async () => {
      try {
        await downloadWithAuth("/api/v1/plugins/agent-companion/download-bridge", "worklog_mcp_bridge.py");
      } catch (err) {
        uiCtx.showToast(err.message || "下载桥接脚本失败", "error");
      }
    };

    container.querySelector("#ac-copy-mcp-btn").onclick = async () => {
      try {
        await navigator.clipboard.writeText(container.querySelector("#ac-mcp-json").textContent || "");
        uiCtx.showToast("已复制 MCP 客户端配置", "success");
      } catch (err) {
        uiCtx.showToast(err?.message || "复制失败，请手动复制", "error");
      }
    };

    container.querySelector("#ac-probe-btn").onclick = async () => {
      const button = container.querySelector("#ac-probe-btn");
      if (button.disabled) return;
      button.disabled = true;
      const tname = container.querySelector("#ac-tool-sel").value;
      const outEl = container.querySelector("#ac-probe-out");
      try {
        const args = JSON.parse(container.querySelector("#ac-tool-args").value || "{}");
        const write = preview.tools.find(tool => tool.name === tname)?.scope === "write";
        if (write && !await uiCtx.confirmDialog({
          title: "确认执行写入工具",
          message: `执行 ${tname} 会修改真实业务数据。是否继续？`,
          confirmText: "确认写入",
        })) return;
        if (!outEl.isConnected) return;
        const res = await uiCtx.api.post("probe-mcp", { tool_name: tname, arguments: args, confirm_write: write });
        if (write) await uiCtx.refreshLookups();
        outEl.textContent = JSON.stringify(res.result, null, 2);
        uiCtx.showToast(`已调用 MCP 工具 ${tname}`, "success");
      } catch (err) {
        outEl.textContent = `错误：${err.message}`;
      } finally {
        button.disabled = false;
      }
    };
  }

  async function renderWidget(bodyEl) {
    try {
      const p = await uiCtx.api.get("config-preview");
      bodyEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
          <span class="badge">MCP 工具 ${(p.tools || []).length} 个 · MV3 扩展就绪</span>
          <a href="#/agent-companion" class="btn btn-sm btn-primary">打开伴侣工坊</a>
        </div>
      `;
    } catch (err) {
      bodyEl.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
    }
  }

  uiCtx.registerRoute("agent-companion", { label: "MCP与扩展", icon: "🔌", render: renderPage });
  uiCtx.registerDashboardWidget({ id: "agent-companion-widget", title: "🔌 MCP 与浏览器扩展", defaultHidden: true, render: renderWidget });
}
