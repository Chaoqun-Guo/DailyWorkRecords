const FORMAT_LABELS = {
  obsidian_md: "Obsidian Markdown",
  obsidian_zip: "Obsidian Vault ZIP",
  notion_zip: "Notion Markdown ZIP",
  bookmarks_html: "浏览器书签 HTML",
};

function isSafeHttpUrl(url) {
  return typeof url === "string" && /^https?:\/\//i.test(url.trim());
}

export function register(uiCtx) {
  const pid = uiCtx.pluginId || "obsidian-notion-bridge";
  const cfg = uiCtx.plugin?.config || {};

  async function downloadExportZip(scope, btnEl) {
    const cleanScope = ["all", "knowledge", "records"].includes(scope) ? scope : "all";
    const token = localStorage.getItem("worklog_access_token") || "";
    const headers = {};
    if (token) {
      headers["Authorization"] = `Bearer ${token}`;
    }

    const prevText = btnEl ? btnEl.textContent : "";
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = "⏳ 正在打包导出…";
    }

    try {
      const resp = await fetch(
        `/api/v1/plugins/${encodeURIComponent(pid)}/export/bundle?scope=${encodeURIComponent(cleanScope)}`,
        { method: "GET", headers }
      );
      if (resp.status === 401) {
        uiCtx.showToast("登录状态已失效，请重新登录后导出", "error");
        if (window.location.hash !== "#/login") {
          window.location.hash = "#/login";
        }
        return;
      }
      if (!resp.ok) {
        const errPayload = await resp.json().catch(() => ({}));
        throw new Error(errPayload.message || `导出失败 (${resp.status})`);
      }

      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = "worklog-obsidian-export.zip";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      uiCtx.showToast("Obsidian Markdown 压缩包已导出", "success");
    } catch (err) {
      uiCtx.showToast(err.message || "导出失败", "error");
    } finally {
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = prevText || "📦 一键导出 Obsidian Markdown 包 (.zip)";
      }
    }
  }

  function openItemPreviewModal(item) {
    const safeTitle = uiCtx.escapeHtml(item.title || "未命名文档");
    const tagsHtml = (item.tags || [])
      .map((t) => `<span class="onb-tag-pill">#${uiCtx.escapeHtml(t)}</span>`)
      .join("");
    const wlHtml = (item.wikilinks || [])
      .map((w) => `<span class="onb-wl-pill">[[${uiCtx.escapeHtml(w)}]]</span>`)
      .join("");
    const urlHtml = isSafeHttpUrl(item.source_url)
      ? `<a class="badge" href="${uiCtx.escapeHtml(item.source_url)}" target="_blank" rel="noopener noreferrer">🔗 原文链接</a>`
      : item.source_url
      ? `<span class="badge">🔗 ${uiCtx.escapeHtml(item.source_url)}</span>`
      : "";

    const renderedMd = uiCtx.renderSafeMarkdown(item.content || "*（空内容）*");

    uiCtx.openModal({
      title: `📄 全文预览：${item.title || "未命名文档"}`,
      bodyHtml: `
        <div class="onb-modal-meta">
          <span class="badge">${safeTitle}</span>
          ${urlHtml}
          ${tagsHtml}
          ${wlHtml}
        </div>
        <div class="onb-modal-md markdown-body">${renderedMd}</div>
      `,
      footerHtml: `<button type="button" class="btn btn-primary" id="onb-modal-ok">关闭预览</button>`,
      onMount: (box, close) => {
        const okBtn = box.querySelector("#onb-modal-ok");
        if (okBtn) okBtn.onclick = close;
      },
    });
  }

  async function renderBridgePage(container) {
    let inputMode = "file"; // file | paste
    let previewItems = [];
    let detectedFormat = "";
    let historyPage = 1;
    const historyPageSize = 10;

    const defaultTarget = cfg.default_target === "record" ? "record" : "knowledge";
    const defaultReadingStatus = ["unread", "reading", "read"].includes(cfg.default_reading_status)
      ? cfg.default_reading_status
      : "unread";
    const defaultPreserveWikilinks = cfg.preserve_wikilinks !== false;

    container.innerHTML = `
      <div class="page-header">
        <h1 class="page-title">🌉 跨工具导入导出桥接器</h1>
        <div style="display:flex;gap:8px;align-items:center">
          <button type="button" class="btn btn-sm" id="onb-settings-btn">⚙️ 默认参数设置</button>
          <span class="badge badge-primary">Obsidian / Notion / 书签</span>
        </div>
      </div>

      <div class="onb-layout">
        <div>
          <div class="card" style="margin-bottom:16px">
            <h3 class="card-title"><span>📥 导入工作区</span></h3>

            <div class="onb-tabs">
              <button type="button" class="btn btn-sm btn-primary" id="onb-tab-file">📁 上传文件 (.zip / .md / .html)</button>
              <button type="button" class="btn btn-sm" id="onb-tab-paste">📋 粘贴 Markdown / 书签 HTML</button>
            </div>

            <div id="onb-file-panel">
              <div class="form-group">
                <label class="form-label">选择 Obsidian Vault ZIP、Notion 导出 ZIP、Markdown 文件或浏览器书签 HTML（最大 25MB）</label>
                <input type="file" id="onb-file-input" class="input" accept=".zip,.md,.markdown,.txt,.html,.htm" />
              </div>
            </div>

            <div id="onb-paste-panel" class="hidden">
              <div class="form-group">
                <label class="form-label">粘贴 Obsidian Markdown（支持 YAML Frontmatter）或 Netscape 书签 HTML 源码</label>
                <textarea id="onb-paste-text" class="textarea" rows="7" placeholder="---&#10;title: 项目架构笔记&#10;tags: [architecture, obsidian]&#10;---&#10;&#10;正文内容，支持 [[双向链接]]…"></textarea>
              </div>
            </div>

            <div class="onb-row">
              <div class="form-group onb-select-wrap" style="margin-bottom:0">
                <label class="form-label">来源格式</label>
                <select id="onb-source-format" class="select onb-select">
                  <option value="auto">自动识别 (Auto)</option>
                  <option value="obsidian_zip">Obsidian Vault (.zip)</option>
                  <option value="notion_zip">Notion 导出 (.zip)</option>
                  <option value="obsidian_md">Obsidian / Markdown (.md)</option>
                  <option value="bookmarks_html">浏览器书签 (.html)</option>
                </select>
              </div>
              <button type="button" class="btn btn-primary" id="onb-preview-btn">🔍 解析预览</button>
            </div>
          </div>

          <div class="card hidden" id="onb-preview-card">
            <div class="onb-preview-header">
              <div class="onb-preview-meta">
                <h3 style="margin:0;font-size:15px">📑 解析预览清单</h3>
                <span class="badge badge-primary" id="onb-detected-badge"></span>
                <span class="badge" id="onb-count-badge"></span>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                <button type="button" class="btn btn-sm" id="onb-select-all">全选</button>
                <button type="button" class="btn btn-sm" id="onb-select-none">全不选</button>
              </div>
            </div>

            <div id="onb-preview-list" class="onb-preview-list"></div>

            <div class="onb-commit-bar">
              <div class="onb-row">
                <div class="form-group onb-select-wrap" style="margin-bottom:0">
                  <label class="form-label">导入目标</label>
                  <select id="onb-commit-target" class="select onb-select">
                    <option value="knowledge" ${defaultTarget === "knowledge" ? "selected" : ""}>🧠 知识库（技术文章）</option>
                    <option value="record" ${defaultTarget === "record" ? "selected" : ""}>📝 工作记录（笔记）</option>
                  </select>
                </div>
                <div class="form-group onb-select-wrap ${defaultTarget === "knowledge" ? "" : "hidden"}" id="onb-rstat-wrap" style="margin-bottom:0">
                  <label class="form-label">阅读状态</label>
                  <select id="onb-commit-rstat" class="select onb-select">
                    <option value="unread" ${defaultReadingStatus === "unread" ? "selected" : ""}>未读 (unread)</option>
                    <option value="reading" ${defaultReadingStatus === "reading" ? "selected" : ""}>在读 (reading)</option>
                    <option value="read" ${defaultReadingStatus === "read" ? "selected" : ""}>已读 (read)</option>
                  </select>
                </div>
                <div class="form-group" style="flex:1.2;min-width:170px;margin-bottom:0">
                  <label class="form-label">附加统一标签（逗号分隔）</label>
                  <input type="text" id="onb-extra-tags" class="input" placeholder="例如：imported, obsidian" />
                </div>
              </div>

              <div class="onb-commit-actions">
                <label class="onb-check-label" id="onb-link-wl-wrap">
                  <input type="checkbox" id="onb-link-wikilinks" ${defaultPreserveWikilinks ? "checked" : ""} />
                  自动解析并绑定 [[双向链接]]（导入知识库时生效）
                </label>
                <button type="button" class="btn btn-primary" id="onb-commit-btn">📥 确认批量导入</button>
              </div>
            </div>
          </div>
        </div>

        <div class="onb-side-col">
          <div class="card">
            <h3 class="card-title"><span>📤 导出工作区</span></h3>
            <div class="onb-export-desc">
              将工作记录或知识库文章导出为标准 UTF-8 Markdown 文件（保留 YAML Frontmatter 与 <code>[[双向链接]]</code>），可直接放入 Obsidian Vault 或迁移至 Notion。
            </div>
            <div class="form-group">
              <label class="form-label">导出范围</label>
              <select id="onb-export-scope" class="select onb-select">
                <option value="all">全部内容（知识库 + 工作记录）</option>
                <option value="knowledge">仅知识库文档</option>
                <option value="records">仅工作记录</option>
              </select>
            </div>
            <button type="button" class="btn btn-primary" id="onb-export-btn" style="width:100%">
              📦 一键导出 Obsidian Markdown 包 (.zip)
            </button>
          </div>

          <div class="card">
            <h3 class="card-title">
              <span>🗂 最近桥接历史</span>
              <button type="button" class="btn btn-sm btn-danger" id="onb-clear-history">清空</button>
            </h3>
            <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:10px">
              <input id="onb-hist-q" class="input" placeholder="筛选标题或标签…" style="flex:1;min-width:130px" />
              <label style="font-size:12px;display:flex;align-items:center;gap:4px;cursor:pointer">
                <input type="checkbox" id="onb-hist-sel-all" /> 全选
              </label>
              <button type="button" class="btn btn-sm btn-danger hidden" id="onb-hist-batch-del">🗑 批量删 (<span id="onb-hist-sel-count">0</span>)</button>
            </div>
            <div id="onb-history-list" class="onb-history-list">
              <div style="color:var(--color-text-muted);font-size:13px">加载中…</div>
            </div>
            <div id="onb-history-pagination"></div>
          </div>
        </div>
      </div>
    `;

    const tabFileBtn = container.querySelector("#onb-tab-file");
    const tabPasteBtn = container.querySelector("#onb-tab-paste");
    const filePanel = container.querySelector("#onb-file-panel");
    const pastePanel = container.querySelector("#onb-paste-panel");
    const fileInput = container.querySelector("#onb-file-input");
    const pasteInput = container.querySelector("#onb-paste-text");
    const formatSel = container.querySelector("#onb-source-format");
    const previewBtn = container.querySelector("#onb-preview-btn");
    const previewCard = container.querySelector("#onb-preview-card");
    const previewListEl = container.querySelector("#onb-preview-list");
    const detectedBadge = container.querySelector("#onb-detected-badge");
    const countBadge = container.querySelector("#onb-count-badge");
    const targetSel = container.querySelector("#onb-commit-target");
    const rstatWrap = container.querySelector("#onb-rstat-wrap");
    const rstatSel = container.querySelector("#onb-commit-rstat");
    const linkWlWrap = container.querySelector("#onb-link-wl-wrap");
    const linkWlCheck = container.querySelector("#onb-link-wikilinks");
    const extraTagsInput = container.querySelector("#onb-extra-tags");
    const commitBtn = container.querySelector("#onb-commit-btn");
    const exportScopeSel = container.querySelector("#onb-export-scope");
    const exportBtn = container.querySelector("#onb-export-btn");

    container.querySelector("#onb-settings-btn").onclick = () => {
      window.location.hash = `#/settings?plugin=${encodeURIComponent(pid)}`;
    };

    function switchMode(mode) {
      inputMode = mode;
      tabFileBtn.classList.toggle("btn-primary", mode === "file");
      tabPasteBtn.classList.toggle("btn-primary", mode === "paste");
      filePanel.classList.toggle("hidden", mode !== "file");
      pastePanel.classList.toggle("hidden", mode !== "paste");
    }

    tabFileBtn.onclick = () => switchMode("file");
    tabPasteBtn.onclick = () => switchMode("paste");

    targetSel.onchange = () => {
      const isKn = targetSel.value === "knowledge";
      rstatWrap.classList.toggle("hidden", !isKn);
      linkWlWrap.style.opacity = isKn ? "1" : "0.55";
      linkWlCheck.disabled = !isKn;
    };

    function updateSelectedCount() {
      const selectedCount = previewItems.filter((it) => it.selected).length;
      countBadge.textContent = `已选 ${selectedCount} / 共 ${previewItems.length} 条`;
    }

    function renderPreviewList() {
      if (!previewItems.length) {
        previewListEl.innerHTML = `<div style="color:var(--color-text-muted);font-size:13px">暂无解析条目</div>`;
        updateSelectedCount();
        return;
      }

      previewListEl.innerHTML = previewItems
        .map((item, idx) => {
          const snippetRaw = (item.content || "").trim();
          const snippet = snippetRaw.length > 140 ? `${snippetRaw.slice(0, 140)}…` : snippetRaw;
          const tagPills = (item.tags || [])
            .map((t) => `<span class="onb-tag-pill">#${uiCtx.escapeHtml(t)}</span>`)
            .join("");
          const wlBadge = (item.wikilinks || []).length
            ? `<span class="onb-wl-pill">🔗 ${item.wikilinks.length} 个双链</span>`
            : "";
          const urlBadge = item.source_url
            ? `<span class="badge" title="${uiCtx.escapeHtml(item.source_url)}">🌐 含来源链接</span>`
            : "";

          return `
            <div class="onb-preview-item" data-idx="${idx}">
              <div class="onb-preview-item-head">
                <input type="checkbox" class="onb-item-check" data-idx="${idx}" ${item.selected ? "checked" : ""} />
                <input type="text" class="input onb-preview-title-input" data-idx="${idx}" value="${uiCtx.escapeHtml(item.title)}" />
                <span class="badge">${(item.content || "").length} 字</span>
                <button type="button" class="btn btn-sm" data-preview-idx="${idx}">👁️ 全文预览</button>
              </div>
              ${
                tagPills || wlBadge || urlBadge
                  ? `<div class="onb-preview-badges">${urlBadge}${wlBadge}${tagPills}</div>`
                  : ""
              }
              ${snippet ? `<div class="onb-preview-snippet">${uiCtx.escapeHtml(snippet)}</div>` : ""}
            </div>
          `;
        })
        .join("");

      updateSelectedCount();

      previewListEl.querySelectorAll(".onb-item-check").forEach((chk) => {
        chk.onchange = () => {
          const i = Number(chk.dataset.idx);
          if (previewItems[i]) {
            previewItems[i].selected = chk.checked;
            updateSelectedCount();
          }
        };
      });

      previewListEl.querySelectorAll(".onb-preview-title-input").forEach((inp) => {
        inp.oninput = () => {
          const i = Number(inp.dataset.idx);
          if (previewItems[i]) {
            previewItems[i].title = inp.value;
          }
        };
      });

      previewListEl.querySelectorAll("[data-preview-idx]").forEach((btn) => {
        btn.onclick = () => {
          const i = Number(btn.dataset.previewIdx);
          if (previewItems[i]) {
            openItemPreviewModal(previewItems[i]);
          }
        };
      });
    }

    container.querySelector("#onb-select-all").onclick = () => {
      previewItems.forEach((it) => {
        it.selected = true;
      });
      renderPreviewList();
    };

    container.querySelector("#onb-select-none").onclick = () => {
      previewItems.forEach((it) => {
        it.selected = false;
      });
      renderPreviewList();
    };

    previewBtn.onclick = async () => {
      const fd = new FormData();
      fd.append("source_format", formatSel.value || "auto");

      if (inputMode === "file") {
        const f = fileInput.files?.[0];
        if (!f) {
          uiCtx.showToast("请先选择要导入的文件", "warning");
          return;
        }
        fd.append("file", f);
      } else {
        const txt = (pasteInput.value || "").trim();
        if (!txt) {
          uiCtx.showToast("请先粘贴 Markdown 或书签 HTML 内容", "warning");
          return;
        }
        fd.append("pasted_text", txt);
      }

      previewBtn.disabled = true;
      previewBtn.textContent = "⏳ 正在解析…";
      try {
        const res = await uiCtx.api.upload("import/preview", fd);
        detectedFormat = res.source_format_detected || "obsidian_md";
        previewItems = (res.items || []).map((it) => ({ ...it, selected: true }));
        detectedBadge.textContent = FORMAT_LABELS[detectedFormat] || detectedFormat;
        previewCard.classList.remove("hidden");
        renderPreviewList();
        uiCtx.showToast(`解析成功，共识别 ${previewItems.length} 条内容`, "success");
      } catch (err) {
        uiCtx.showToast(err.message || "解析失败", "error");
      } finally {
        previewBtn.disabled = false;
        previewBtn.textContent = "🔍 解析预览";
      }
    };

    commitBtn.onclick = async () => {
      const chosen = previewItems.filter((it) => it.selected);
      if (!chosen.length) {
        uiCtx.showToast("请至少勾选 1 条待导入内容", "warning");
        return;
      }

      const invalid = chosen.find((it) => !(it.title || "").trim());
      if (invalid) {
        uiCtx.showToast("所选条目中存在空标题，请补充后再导入", "warning");
        return;
      }

      const extraTags = (extraTagsInput.value || "")
        .split(/[,，]/)
        .map((s) => s.trim().replace(/^#/, ""))
        .filter(Boolean);

      commitBtn.disabled = true;
      commitBtn.textContent = "⏳ 正在导入…";
      try {
        const payload = {
          items: chosen.map((it) => ({
            temp_id: it.temp_id || "",
            title: it.title.trim(),
            content: it.content || "",
            tags: it.tags || [],
            source_url: it.source_url || "",
            wikilinks: it.wikilinks || [],
          })),
          target: targetSel.value,
          reading_status: rstatSel.value,
          link_wikilinks: Boolean(linkWlCheck.checked),
          extra_tags: extraTags,
        };
        const res = await uiCtx.api.post("import/commit", payload);
        const linkMsg = res.wikilinks_linked > 0 ? `，自动绑定 ${res.wikilinks_linked} 条双向链接` : "";
        uiCtx.showToast(`已成功导入 ${res.imported_count || chosen.length} 条内容${linkMsg}`, "success");
        await uiCtx.refreshLookups();
        historyPage = 1;
        await loadHistory(1);
      } catch (err) {
        uiCtx.showToast(err.message || "批量导入失败", "error");
      } finally {
        commitBtn.disabled = false;
        commitBtn.textContent = "📥 确认批量导入";
      }
    };

    exportBtn.onclick = () => downloadExportZip(exportScopeSel.value, exportBtn);

    const selectedOnbIds = new Set();
    let lastOnbItems = [];
    const onbHistQ = container.querySelector("#onb-hist-q");
    const onbSelAll = container.querySelector("#onb-hist-sel-all");
    const onbBatchDel = container.querySelector("#onb-hist-batch-del");
    const onbSelCount = container.querySelector("#onb-hist-sel-count");

    function updateOnbBatchBar() {
      const visibleIds = lastOnbItems.map((it) => it.entry_id).filter(Boolean);
      for (const id of Array.from(selectedOnbIds)) {
        if (!visibleIds.includes(id)) selectedOnbIds.delete(id);
      }
      const n = selectedOnbIds.size;
      if (onbSelCount) onbSelCount.textContent = String(n);
      if (onbBatchDel) onbBatchDel.classList.toggle("hidden", n === 0);
      if (onbSelAll) onbSelAll.checked = visibleIds.length > 0 && visibleIds.every((id) => selectedOnbIds.has(id));
    }

    async function loadHistory(page = 1) {
      historyPage = page;
      const listEl = container.querySelector("#onb-history-list");
      const pagEl = container.querySelector("#onb-history-pagination");
      if (!listEl) return;

      try {
        const q = (onbHistQ?.value || "").trim();
        const qParam = q ? `&q=${encodeURIComponent(q)}` : "";
        const res = await uiCtx.api.get(`history?page=${page}&page_size=${historyPageSize}${qParam}`);
        const items = res.items || [];
        lastOnbItems = items;
        const total = res.total || 0;
        updateOnbBatchBar();

        if (!items.length) {
          listEl.innerHTML = `<div style="color:var(--color-text-muted);font-size:13px;padding:8px 0">暂无匹配的导入历史</div>`;
          if (pagEl) pagEl.innerHTML = "";
          return;
        }

        listEl.innerHTML = items
          .map((it) => {
            const targetLabel = it.target === "record" ? "工作记录" : "知识库";
            const wlInfo =
              it.wikilinks_linked > 0 ? `<span>· 🔗 ${it.wikilinks_linked} 双链</span>` : "";
            const tagsHtml = (it.tags || [])
              .slice(0, 4)
              .map((t) => `<span class="onb-tag-pill">#${uiCtx.escapeHtml(t)}</span>`)
              .join("");

            return `
              <div class="onb-history-item">
                <div class="onb-history-top">
                  <div style="display:flex;align-items:center;gap:6px;min-width:0;flex:1">
                    ${it.entry_id ? `<input type="checkbox" class="onb-hist-cb" data-id="${uiCtx.escapeHtml(it.entry_id)}" ${selectedOnbIds.has(it.entry_id) ? "checked" : ""} />` : ""}
                    <a class="onb-history-link" href="${uiCtx.escapeHtml(it.href || "#/knowledge")}">${uiCtx.escapeHtml(it.title || "未命名")}</a>
                  </div>
                  <div style="display:flex;align-items:center;gap:6px">
                    <span class="badge">${uiCtx.escapeHtml(targetLabel)}</span>
                    ${it.entry_id ? `<button type="button" class="btn btn-sm btn-danger" data-onb-del="${uiCtx.escapeHtml(it.entry_id)}">移除</button>` : ""}
                  </div>
                </div>
                <div class="onb-history-meta">
                  <span>${uiCtx.escapeHtml(uiCtx.formatTimeShort(it.created_at || ""))}</span>
                  ${wlInfo}
                  ${tagsHtml}
                </div>
              </div>
            `;
          })
          .join("");

        listEl.querySelectorAll(".onb-hist-cb").forEach((cb) => {
          cb.onchange = () => {
            if (cb.checked) selectedOnbIds.add(cb.dataset.id);
            else selectedOnbIds.delete(cb.dataset.id);
            updateOnbBatchBar();
          };
        });

        listEl.querySelectorAll("[data-onb-del]").forEach((btn) => {
          btn.onclick = async () => {
            const ok = await uiCtx.confirmDialog({
              title: "移除历史条目",
              message: "确定从桥接历史中移除此条记录？（不会删除已导入的正文文档）",
              confirmText: "移除",
              dangerLevel: "medium",
            });
            if (!ok) return;
            try {
              await uiCtx.api.del(`history/${encodeURIComponent(btn.dataset.onbDel)}`);
              selectedOnbIds.delete(btn.dataset.onbDel);
              uiCtx.showToast("已移除记录", "info");
              await loadHistory(historyPage);
            } catch (err) {
              uiCtx.showToast(err.message || "移除失败", "error");
            }
          };
        });

        uiCtx.renderPagination(pagEl, {
          page: historyPage,
          pageSize: historyPageSize,
          total,
          onPageChange: (nextPage) => loadHistory(nextPage),
        });
      } catch (err) {
        listEl.innerHTML = `<div style="color:var(--color-danger);font-size:13px">历史加载失败：${uiCtx.escapeHtml(err.message || "")}</div>`;
      }
    }

    if (onbHistQ) {
      let onbTimer = null;
      onbHistQ.oninput = () => {
        clearTimeout(onbTimer);
        onbTimer = setTimeout(() => loadHistory(1), 220);
      };
    }
    if (onbSelAll) {
      onbSelAll.onchange = () => {
        if (onbSelAll.checked) lastOnbItems.forEach((it) => it.entry_id && selectedOnbIds.add(it.entry_id));
        else selectedOnbIds.clear();
        loadHistory(historyPage);
      };
    }
    if (onbBatchDel) {
      onbBatchDel.onclick = async () => {
        const ids = Array.from(selectedOnbIds);
        if (!ids.length) return;
        const ok = await uiCtx.confirmDialog({
          title: "批量移除桥接历史",
          message: `确定从桥接历史中移除选中的 ${ids.length} 条记录？`,
          confirmText: "移除",
          dangerLevel: "medium",
        });
        if (!ok) return;
        try {
          await uiCtx.api.post("history/batch", { action: "delete", entry_ids: ids });
          selectedOnbIds.clear();
          uiCtx.showToast(`已移除 ${ids.length} 条历史`, "success");
          await loadHistory(1);
        } catch (err) {
          uiCtx.showToast(err.message || "批量移除失败", "error");
        }
      };
    }

    container.querySelector("#onb-clear-history").onclick = async () => {
      const ok = await uiCtx.confirmDialog({
        title: "清空桥接历史",
        message: "确认清空插件记录的最近导入历史吗？（不会删除已导入的知识库或工作记录正文）",
        confirmText: "确认清空",
        dangerLevel: "high",
      });
      if (!ok) return;
      try {
        await uiCtx.api.del("history");
        uiCtx.showToast("桥接历史已清空", "success");
        await loadHistory(1);
      } catch (err) {
        uiCtx.showToast(err.message || "清空失败", "error");
      }
    };

    await loadHistory(1);
  }

  async function renderBridgeWidget(body) {
    body.innerHTML = `
      <div class="onb-widget-box">
        <div id="onb-widget-status" style="font-size:12px;color:var(--color-text-secondary)">正在加载桥接状态…</div>
        <div class="onb-widget-actions">
          <button type="button" class="btn btn-sm btn-primary" id="onb-widget-open">🌉 打开导入工作台</button>
          <button type="button" class="btn btn-sm" id="onb-widget-export">📦 快捷导出全部 (.zip)</button>
        </div>
      </div>
    `;

    body.querySelector("#onb-widget-open").onclick = () => {
      window.location.hash = "#/bridge-sync";
    };
    const exportBtn = body.querySelector("#onb-widget-export");
    exportBtn.onclick = () => downloadExportZip("all", exportBtn);

    try {
      const res = await uiCtx.api.get("history?page=1&page_size=5");
      const total = res.total || 0;
      const latest = (res.items || [])[0];
      const statusEl = body.querySelector("#onb-widget-status");
      if (statusEl) {
        statusEl.innerHTML = latest
          ? `累计保留 <strong>${total}</strong> 条有效桥接记录，最近导入：<a href="${uiCtx.escapeHtml(latest.href || "#/bridge-sync")}">${uiCtx.escapeHtml(latest.title || "")}</a>`
          : "支持 Obsidian Vault / Notion ZIP / 浏览器书签批量导入，以及一键导出标准 Markdown 包。";
      }
    } catch (_) {
      const statusEl = body.querySelector("#onb-widget-status");
      if (statusEl) {
        statusEl.textContent = "跨工具导入导出桥接器已就绪。";
      }
    }
  }

  uiCtx.registerRoute("bridge-sync", {
    label: "导入导出桥接",
    icon: "🌉",
    render: renderBridgePage,
  });

  uiCtx.registerDashboardWidget({
    id: "bridge-widget",
    title: "🌉 跨工具导入导出",
    defaultHidden: true,
    render: renderBridgeWidget,
  });
}
