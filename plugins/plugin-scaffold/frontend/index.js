import { loadActivePlugins } from "/js/plugin-loader.js";

async function copyPlainText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.left = "-9999px";
  document.body.appendChild(ta);
  ta.select();
  const ok = document.execCommand("copy");
  document.body.removeChild(ta);
  if (!ok) {
    throw new Error("剪贴板写入失败");
  }
}

function triggerBlobDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function register(uiCtx) {
  async function renderScaffoldStudio(container) {
    let meta;
    try {
      meta = await uiCtx.api.get("meta");
    } catch (err) {
      container.innerHTML = `<div class="card">加载脚手架元数据失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      return;
    }

    const presets = meta.presets || {};
    const permsList = meta.allowed_permissions || [];
    const settingTypes = meta.allowed_setting_types || ["string", "secret", "boolean", "number", "select"];
    const existingSet = new Set(meta.existing_plugins || []);
    const defaults = meta.defaults || {};

    let schemaRows = [
      { key: "enabled_notice", label: "开启运行提示", type: "boolean", default: "true", options: "" },
    ];
    let previewFiles = [];
    let activeFileIndex = 0;
    let lastCliCmd = "";

    container.innerHTML = `
      <div class="page-header">
        <h1 class="page-title">🧱 插件脚手架生成器</h1>
        <span class="badge badge-primary">开发者工具</span>
      </div>

      <div class="scaffold-layout">
        <div class="card">
          <h3 class="card-title">1. 快速预设与基础元数据</h3>
          <div class="scaffold-preset-bar" id="sc-presets">
            ${Object.entries(presets)
              .map(
                ([key, p]) =>
                  `<button class="btn btn-sm" type="button" data-preset="${uiCtx.escapeHtml(key)}" title="${uiCtx.escapeHtml(p.label)}">${uiCtx.escapeHtml(key)}</button>`
              )
              .join("")}
          </div>

          <div class="grid-2">
            <div class="form-group">
              <label class="form-label">插件 ID *（kebab-case，如 focus-timer）</label>
              <input id="sc-id" class="input" value="demo-helper" placeholder="my-awesome-plugin" />
              <div id="sc-id-hint" style="font-size:11px;margin-top:4px;color:var(--color-text-muted)"></div>
            </div>
            <div class="form-group">
              <label class="form-label">显示名称 *</label>
              <input id="sc-name" class="input" value="示例效率助手" placeholder="插件显示名称" />
            </div>
          </div>

          <div class="grid-3">
            <div class="form-group">
              <label class="form-label">版本号</label>
              <input id="sc-version" class="input" value="${uiCtx.escapeHtml(defaults.version || "0.1.0")}" />
            </div>
            <div class="form-group">
              <label class="form-label">作者</label>
              <input id="sc-author" class="input" value="${uiCtx.escapeHtml(defaults.author || "local")}" />
            </div>
            <div class="form-group">
              <label class="form-label">导航图标</label>
              <input id="sc-icon" class="input" value="⚡" />
            </div>
          </div>

          <div class="form-group">
            <label class="form-label">功能简介</label>
            <input id="sc-desc" class="input" value="基于 DailyWorkRecords 微内核构建的扩展插件。" />
          </div>

          <h3 class="card-title" style="margin-top:16px">2. 结构模块与权限</h3>
          <div class="scaffold-check-grid">
            <label class="scaffold-check-item"><input type="checkbox" id="sc-inc-be" checked /> 包含后端接口 (backend/entry.py)</label>
            <label class="scaffold-check-item"><input type="checkbox" id="sc-inc-fe" checked /> 包含前端扩展 (frontend/index.js)</label>
            <label class="scaffold-check-item"><input type="checkbox" id="sc-inc-route" checked /> 注册左侧导航与独立页面</label>
            <label class="scaffold-check-item"><input type="checkbox" id="sc-inc-widget" checked /> 注册仪表盘快捷卡片</label>
            <label class="scaffold-check-item"><input type="checkbox" id="sc-inc-style" checked /> 生成独立样式 (style.css)</label>
            <label class="scaffold-check-item"><input type="checkbox" id="sc-inc-tests" ${defaults.include_tests !== false ? "checked" : ""} /> 生成 pytest 测试模板</label>
            <label class="scaffold-check-item"><input type="checkbox" id="sc-def-en" checked /> 安装后默认启用</label>
          </div>

          <div class="grid-2" style="margin-top:10px" id="sc-route-fields">
            <div class="form-group">
              <label class="form-label">前端路由 Hash (#/...)</label>
              <input id="sc-route" class="input" value="demo-helper" />
            </div>
            <div class="form-group">
              <label class="form-label">侧边栏导航文字</label>
              <input id="sc-nav-label" class="input" value="示例助手" />
            </div>
          </div>

          <div class="form-group">
            <label class="form-label">后端 SDK 权限声明</label>
            <div class="scaffold-check-grid" id="sc-perms">
              ${permsList
                .map(
                  (p) =>
                    `<label class="scaffold-check-item"><input type="checkbox" class="sc-perm-cb" value="${uiCtx.escapeHtml(p.id)}" ${p.id === "records:write" || p.id === "knowledge:read" ? "checked" : ""} /> ${uiCtx.escapeHtml(p.label)}</label>`
                )
                .join("")}
            </div>
          </div>

          <div style="display:flex;justify-content:space-between;align-items:center;margin:14px 0 8px 0">
            <h3 class="card-title" style="margin:0">3. 配置项 (settings_schema)</h3>
            <button class="btn btn-sm" type="button" id="sc-add-field">+ 添加配置项</button>
          </div>
          <div id="sc-schema-list"></div>

          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:16px">
            <button class="btn btn-primary" type="button" id="sc-preview-btn">✨ 生成代码预览</button>
            <button class="btn" type="button" id="sc-zip-btn">📦 下载 ZIP 安装包</button>
            <button class="btn" type="button" id="sc-install-btn">🚀 一键热安装到系统</button>
            ${
              meta.plugins_writable
                ? `<button class="btn" type="button" id="sc-write-btn">💾 写入本地 plugins/</button>`
                : `<span class="badge" title="docker-compose.yml 以只读挂载 ./plugins">内置目录只读 · 支持热安装到数据盘</span>`
            }
          </div>
        </div>

        <div class="card">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px">
            <h3 class="card-title" style="margin:0" id="sc-preview-title">📄 生成文件预览</h3>
            <button class="btn btn-sm hidden" type="button" id="sc-copy-file">📋 复制当前文件</button>
          </div>
          <div class="scaffold-tabs" id="sc-file-tabs"></div>
          <pre class="scaffold-code-pre" id="sc-code-view">正在生成初始预览…</pre>
          <div class="scaffold-cli-box hidden" id="sc-cli-box">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
              <strong>💻 宿主机 CLI 一键生成命令</strong>
              <button class="btn btn-sm" type="button" id="sc-copy-cli">复制命令</button>
            </div>
            <code class="scaffold-cli-code" id="sc-cli-code"></code>
          </div>
        </div>
      </div>
    `;

    const idEl = container.querySelector("#sc-id");
    const routeEl = container.querySelector("#sc-route");
    const idHintEl = container.querySelector("#sc-id-hint");
    let routeTouched = false;

    function updateIdHint() {
      const val = idEl.value.trim();
      if (!/^[a-z0-9][a-z0-9-]{0,47}$/.test(val)) {
        idHintEl.textContent = "格式需为小写字母/数字/连字符（1~48位）";
        idHintEl.style.color = "var(--color-danger)";
      } else if (existingSet.has(val)) {
        idHintEl.textContent = `注意：当前目录下已存在同名插件 "${val}"`;
        idHintEl.style.color = "var(--color-warning)";
      } else {
        idHintEl.textContent = `目标路径：plugins/${val}/`;
        idHintEl.style.color = "var(--color-text-muted)";
      }
      if (!routeTouched) {
        routeEl.value = val;
      }
    }

    idEl.oninput = updateIdHint;
    routeEl.oninput = () => {
      routeTouched = true;
    };

    const incBeEl = container.querySelector("#sc-inc-be");
    const incFeEl = container.querySelector("#sc-inc-fe");
    const incRouteEl = container.querySelector("#sc-inc-route");
    const incWidgetEl = container.querySelector("#sc-inc-widget");
    const incStyleEl = container.querySelector("#sc-inc-style");

    function syncToggles() {
      const beOn = incBeEl.checked;
      container.querySelectorAll(".sc-perm-cb").forEach((cb) => {
        cb.disabled = !beOn;
      });
      const feOn = incFeEl.checked;
      incRouteEl.disabled = !feOn;
      incWidgetEl.disabled = !feOn;
      incStyleEl.disabled = !feOn;
      container.querySelector("#sc-route-fields").style.display = feOn && incRouteEl.checked ? "" : "none";
    }

    [incBeEl, incFeEl, incRouteEl].forEach((el) => {
      el.onchange = syncToggles;
    });

    function renderSchemaList() {
      const box = container.querySelector("#sc-schema-list");
      if (!schemaRows.length) {
        box.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">暂无自定义配置项</div>`;
        return;
      }
      box.innerHTML = schemaRows
        .map(
          (row, idx) => `
        <div class="scaffold-schema-row" data-idx="${idx}">
          <input class="input sc-f-key" placeholder="key (如 api_key)" value="${uiCtx.escapeHtml(row.key)}" />
          <input class="input sc-f-label" placeholder="显示名称" value="${uiCtx.escapeHtml(row.label)}" />
          <select class="select sc-f-type">
            ${settingTypes
              .map(
                (t) => `<option value="${uiCtx.escapeHtml(t)}" ${row.type === t ? "selected" : ""}>${uiCtx.escapeHtml(t)}</option>`
              )
              .join("")}
          </select>
          <input class="input sc-f-def" placeholder="${row.type === "select" ? "选项逗号分隔" : "默认值"}" value="${uiCtx.escapeHtml(row.type === "select" ? row.options || "" : row.default ?? "")}" />
          <button class="btn btn-sm btn-danger sc-f-del" type="button">删</button>
        </div>`
        )
        .join("");

      box.querySelectorAll(".scaffold-schema-row").forEach((rowEl) => {
        const idx = Number(rowEl.dataset.idx);
        rowEl.querySelector(".sc-f-key").oninput = (e) => {
          schemaRows[idx].key = e.target.value;
        };
        rowEl.querySelector(".sc-f-label").oninput = (e) => {
          schemaRows[idx].label = e.target.value;
        };
        rowEl.querySelector(".sc-f-type").onchange = (e) => {
          schemaRows[idx].type = e.target.value;
          renderSchemaList();
        };
        rowEl.querySelector(".sc-f-def").oninput = (e) => {
          if (schemaRows[idx].type === "select") {
            schemaRows[idx].options = e.target.value;
          } else {
            schemaRows[idx].default = e.target.value;
          }
        };
        rowEl.querySelector(".sc-f-del").onclick = () => {
          schemaRows.splice(idx, 1);
          renderSchemaList();
        };
      });
    }

    container.querySelector("#sc-add-field").onclick = () => {
      schemaRows.push({
        key: `option_${schemaRows.length + 1}`,
        label: `配置项 ${schemaRows.length + 1}`,
        type: "string",
        default: "",
        options: "",
      });
      renderSchemaList();
    };

    function collectPayload() {
      const perms = Array.from(container.querySelectorAll(".sc-perm-cb"))
        .filter((cb) => !cb.disabled && cb.checked)
        .map((cb) => cb.value);

      const cleanSchema = schemaRows
        .filter((r) => r.key.trim() || r.label.trim())
        .map((r) => ({
          key: r.key.trim(),
          label: r.label.trim(),
          type: r.type,
          default: r.type === "secret" ? "" : r.default,
          options: r.type === "select" ? r.options : [],
        }));

      return {
        plugin_id: idEl.value.trim(),
        name: container.querySelector("#sc-name").value.trim(),
        version: container.querySelector("#sc-version").value.trim(),
        author: container.querySelector("#sc-author").value.trim(),
        nav_icon: container.querySelector("#sc-icon").value.trim() || "🧩",
        description: container.querySelector("#sc-desc").value.trim(),
        default_enabled: container.querySelector("#sc-def-en").checked,
        include_backend: incBeEl.checked,
        include_frontend: incFeEl.checked,
        include_route: incRouteEl.checked,
        include_widget: incWidgetEl.checked,
        include_style: incStyleEl.checked,
        include_tests: container.querySelector("#sc-inc-tests").checked,
        route_path: routeEl.value.trim() || idEl.value.trim(),
        nav_label: container.querySelector("#sc-nav-label").value.trim() || container.querySelector("#sc-name").value.trim(),
        permissions: perms,
        settings_schema: cleanSchema,
      };
    }

    function renderFilePreview() {
      const tabsEl = container.querySelector("#sc-file-tabs");
      const codeEl = container.querySelector("#sc-code-view");
      const copyBtn = container.querySelector("#sc-copy-file");

      if (!previewFiles.length) {
        tabsEl.innerHTML = "";
        codeEl.textContent = "暂无预览文件";
        copyBtn.classList.add("hidden");
        return;
      }

      if (activeFileIndex >= previewFiles.length) {
        activeFileIndex = 0;
      }

      tabsEl.innerHTML = previewFiles
        .map((f, idx) => {
          const shortName = f.path.split("/").slice(1).join("/");
          return `<button type="button" class="btn btn-sm ${idx === activeFileIndex ? "btn-primary" : ""}" data-file-idx="${idx}">${uiCtx.escapeHtml(shortName)}</button>`;
        })
        .join("");

      const active = previewFiles[activeFileIndex];
      codeEl.textContent = active.content;
      copyBtn.classList.remove("hidden");
      container.querySelector("#sc-preview-title").textContent = `📄 ${active.path} (${active.bytes} B)`;

      tabsEl.querySelectorAll("[data-file-idx]").forEach((btn) => {
        btn.onclick = () => {
          activeFileIndex = Number(btn.dataset.fileIdx);
          renderFilePreview();
        };
      });
    }

    async function runPreview(showSuccessToast = true) {
      try {
        const res = await uiCtx.api.post("preview", collectPayload());
        previewFiles = res.files || [];
        lastCliCmd = res.cli_command || "";
        activeFileIndex = 0;
        renderFilePreview();

        const cliBox = container.querySelector("#sc-cli-box");
        if (lastCliCmd) {
          cliBox.classList.remove("hidden");
          container.querySelector("#sc-cli-code").textContent = lastCliCmd;
        }
        if (showSuccessToast) {
          uiCtx.showToast(res.conflict ? "已生成预览（注意：插件 ID 已存在）" : "脚手架代码预览已更新", res.conflict ? "warning" : "success");
        }
      } catch (err) {
        uiCtx.showToast(err.message || "生成预览失败", "error");
      }
    }

    container.querySelectorAll("[data-preset]").forEach((btn) => {
      btn.onclick = () => {
        const p = presets[btn.dataset.preset];
        if (!p) return;
        incBeEl.checked = !!p.include_backend;
        incFeEl.checked = !!p.include_frontend;
        incRouteEl.checked = !!p.include_route;
        incWidgetEl.checked = !!p.include_widget;
        incStyleEl.checked = !!p.include_style;
        container.querySelector("#sc-inc-tests").checked = !!p.include_tests;
        const pSet = new Set(p.permissions || []);
        container.querySelectorAll(".sc-perm-cb").forEach((cb) => {
          cb.checked = pSet.has(cb.value);
        });
        syncToggles();
        runPreview(false);
        uiCtx.showToast(`已应用预设: ${btn.dataset.preset}`, "info");
      };
    });

    container.querySelector("#sc-preview-btn").onclick = () => runPreview(true);

    container.querySelector("#sc-zip-btn").onclick = async () => {
      try {
        const payload = collectPayload();
        const { blob } = await uiCtx.api.post("download-zip", payload, { rawBlob: true });
        triggerBlobDownload(blob, `${payload.plugin_id}-plugin-scaffold.zip`);
        uiCtx.showToast("ZIP 脚手架安装包已开始下载", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "下载安装包失败", "error");
      }
    };

    container.querySelector("#sc-install-btn").onclick = async () => {
      try {
        const payload = collectPayload();
        if (existingSet.has(payload.plugin_id)) {
          const ok = await uiCtx.confirmDialog({
            title: "覆盖热安装插件",
            message: `插件 ID「${payload.plugin_id}」已存在，确定覆盖安装吗？`,
            confirmText: "覆盖安装",
            dangerLevel: "medium",
          });
          if (!ok) return;
        }
        const { blob } = await uiCtx.api.post("download-zip", payload, { rawBlob: true });
        const fd = new FormData();
        fd.append("file", blob, `${payload.plugin_id}-plugin-scaffold.zip`);
        fd.append("overwrite", "true");
        const installed = await uiCtx.api.upload("/plugins/install-zip", fd);
        existingSet.add(installed.id);
        updateIdHint();
        await loadActivePlugins();
        uiCtx.showToast(`插件「${installed.name || installed.id}」已热安装并生效`, "success");
      } catch (err) {
        uiCtx.showToast(err.message || "热安装插件失败", "error");
      }
    };

    container.querySelector("#sc-write-btn")?.addEventListener("click", async () => {
      try {
        const payload = collectPayload();
        const res = await uiCtx.api.post("write", payload);
        existingSet.add(res.plugin_id);
        updateIdHint();
        uiCtx.showToast(`已写入 plugins/${res.plugin_id}（${res.written_count} 个文件）`, "success");
      } catch (err) {
        uiCtx.showToast(err.message || "写入插件目录失败", "error");
      }
    });

    container.querySelector("#sc-copy-file").onclick = async () => {
      const active = previewFiles[activeFileIndex];
      if (!active) return;
      try {
        await copyPlainText(active.content);
        uiCtx.showToast(`已复制 ${active.path}`, "success");
      } catch (err) {
        uiCtx.showToast(err.message, "error");
      }
    };

    container.querySelector("#sc-copy-cli").onclick = async () => {
      if (!lastCliCmd) return;
      try {
        await copyPlainText(lastCliCmd);
        uiCtx.showToast("CLI 生成命令已复制", "success");
      } catch (err) {
        uiCtx.showToast(err.message, "error");
      }
    };

    updateIdHint();
    syncToggles();
    renderSchemaList();
    await runPreview(false);
  }

  uiCtx.registerRoute("plugin-scaffold", {
    label: "插件脚手架",
    icon: "🧱",
    render: renderScaffoldStudio,
  });

  uiCtx.registerDashboardWidget({
    id: "plugin-scaffold-meta",
    title: "🧱 插件脚手架工坊",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">加载中…</div>`;
      try {
        const meta = await uiCtx.api.get("meta");
        const existingCount = (meta.existing_plugins || []).length;
        const presetCount = Object.keys(meta.presets || {}).length;
        el.innerHTML = `
          <div style="display:flex;gap:12px;font-size:12px;margin-bottom:8px">
            <span>已安装插件 <strong>${existingCount}</strong></span>
            <span>脚手架模板 <strong>${presetCount}</strong></span>
          </div>
          <div style="font-size:12px;color:var(--color-text-muted);margin-bottom:10px">可视化生成完整前后端插件 ZIP 并一键热安装到系统。</div>
          <a href="#/plugin-scaffold" class="btn btn-sm btn-primary">创建新插件 →</a>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      }
    },
  });
}
