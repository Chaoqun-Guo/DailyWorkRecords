export function register(uiCtx) {
  const cfg = uiCtx.plugin?.config || {};

  async function renderDocImporter(container, { query } = {}) {
    const originProject = query?.get("project_id");
    let inputMode = "file"; // file | paste
    let parsedData = null;
    let sectionsState = [];
    let compactPreview = false;

    const defaultTarget = cfg.default_target || "knowledge";
    const defaultAi = Boolean(cfg.ai_summarize);

    container.innerHTML = `
      <div class="page-header">
        <h1 class="page-title">📄 文档批量拆解</h1>
        <div style="display:flex;gap:8px;align-items:center">
          <button type="button" class="btn btn-sm" id="di-settings-btn" title="配置最大拆解章节数与 AI 参数">⚙️ 参数配置</button>
          <span class="badge badge-primary">插件扩展</span>
        </div>
      </div>

      <div class="docimp-layout">
        <div>
          <div class="card" style="margin-bottom:16px">
            <div class="docimp-mode-tabs">
              <button class="btn btn-sm btn-primary" id="di-tab-file">📁 上传文档文件</button>
              <button class="btn btn-sm" id="di-tab-paste">📋 粘贴 Markdown / 文本</button>
            </div>

            <div id="di-file-panel">
              <div class="form-group">
                <label class="form-label">选择文档（支持 .md / .txt / .html / .csv / .docx / .epub / .pdf，最大 20MB）</label>
                <input type="file" id="di-file-input" class="input" accept=".md,.markdown,.txt,.html,.htm,.csv,.docx,.epub,.pdf" />
              </div>
            </div>

            <div id="di-paste-panel" class="hidden">
              <div class="form-group">
                <label class="form-label">文档名称（可选）</label>
                <input id="di-paste-name" class="input" placeholder="例如：架构设计文档.md" />
              </div>
              <div class="form-group">
                <label class="form-label">粘贴 Markdown 或纯文本内容</label>
                <textarea id="di-paste-text" class="textarea" rows="7" placeholder="# 第一章 概览&#10;正文内容…"></textarea>
              </div>
            </div>

            <div class="grid-2" style="margin-top:8px">
              <div class="form-group">
                <label class="form-label">拆解方式</label>
                <select id="di-split-mode" class="select">
                  <option value="heading">按标题层级自动拆解</option>
                  <option value="whole">整篇作为一个章节导入</option>
                </select>
              </div>
              <div class="form-group" id="di-level-wrap">
                <label class="form-label">拆解标题深度</label>
                <select id="di-heading-level" class="select">
                  <option value="1">仅 H1 (#)</option>
                  <option value="2" selected>H1 ~ H2 (##)</option>
                  <option value="3">H1 ~ H3 (###)</option>
                  <option value="4">H1 ~ H4 (####)</option>
                </select>
              </div>
            </div>

            <div style="display:flex;justify-content:flex-end">
              <button class="btn btn-primary" id="di-parse-btn">解析并拆解章节</button>
            </div>
          </div>

          <div class="card hidden" id="di-sections-card">
            <h3 class="card-title">
              <span id="di-sections-summary">📑 拆解章节清单</span>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                <button type="button" class="btn btn-sm" id="di-toggle-preview">📐 折叠为摘要</button>
                <button type="button" class="btn btn-sm" id="di-select-all">全选</button>
                <button type="button" class="btn btn-sm" id="di-select-none">全不选</button>
              </div>
            </h3>

            <div class="docimp-warning hidden" id="di-warning-banner"></div>
            <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:10px">
              <input id="di-sec-filter" class="input" placeholder="按章节标题或正文关键词过滤…" style="flex:1;min-width:180px" />
              <span id="di-sec-filter-stat" style="font-size:12px;color:var(--color-text-muted)"></span>
            </div>
            <div id="di-sections-list" class="docimp-sections-list"></div>

            <hr style="border:none;border-top:1px solid var(--color-border);margin:16px 0" />

            <h4 style="margin:0 0 12px 0;font-size:14px">批量导入设置</h4>
            <div class="grid-2">
              <div class="form-group">
                <label class="form-label">导入目标</label>
                <select id="di-imp-target" class="select">
                  <option value="knowledge" ${defaultTarget === "knowledge" ? "selected" : ""}>🧠 知识库（技术文章）</option>
                  <option value="record" ${defaultTarget === "record" ? "selected" : ""}>📝 工作记录（笔记）</option>
                </select>
              </div>
              <div class="form-group">
                <label class="form-label">关联项目</label>
                <select id="di-imp-proj" class="select">
                  <option value="">不关联项目</option>
                  ${(uiCtx.store.projects || [])
                    .map((p) => `<option value="${uiCtx.escapeHtml(p.id)}" ${p.id === originProject ? "selected" : ""}>${uiCtx.escapeHtml(p.name)}</option>`)
                    .join("")}
                </select>
              </div>
            </div>

            <div class="grid-2">
              <div class="form-group">
                <label class="form-label">统一标签（逗号分隔）</label>
                <input id="di-imp-tags" class="input" placeholder="doc-import, 归档" />
              </div>
              <div class="form-group ${defaultTarget === "knowledge" ? "" : "hidden"}" id="di-rstat-wrap">
                <label class="form-label">阅读状态</label>
                <select id="di-imp-rstat" class="select">
                  <option value="unread">未读 unread</option>
                  <option value="reading">在读 reading</option>
                  <option value="read">已读 read</option>
                </select>
              </div>
            </div>

            <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-top:8px">
              <label class="settings-check-label" style="margin:0">
                <input type="checkbox" id="di-imp-ai" ${defaultAi ? "checked" : ""} />
                导入时用 DeepSeek 为各章节生成摘要与标签
              </label>
              <button class="btn btn-primary" id="di-import-btn">确认批量导入</button>
            </div>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>🗂 导入批次历史</span>
            <button class="btn btn-sm btn-danger" id="di-clear-batches">清空历史</button>
          </h3>
          <div id="di-batches-list"><div style="color:var(--color-text-muted);font-size:13px">加载中…</div></div>
        </div>
      </div>
    `;

    const tabFileBtn = container.querySelector("#di-tab-file");
    const tabPasteBtn = container.querySelector("#di-tab-paste");
    const filePanel = container.querySelector("#di-file-panel");
    const pastePanel = container.querySelector("#di-paste-panel");
    const splitModeSel = container.querySelector("#di-split-mode");
    const levelWrap = container.querySelector("#di-level-wrap");
    const targetSel = container.querySelector("#di-imp-target");
    const rstatWrap = container.querySelector("#di-rstat-wrap");

    function switchMode(mode) {
      inputMode = mode;
      tabFileBtn.classList.toggle("btn-primary", mode === "file");
      tabPasteBtn.classList.toggle("btn-primary", mode === "paste");
      filePanel.classList.toggle("hidden", mode !== "file");
      pastePanel.classList.toggle("hidden", mode !== "paste");
    }
    tabFileBtn.onclick = () => switchMode("file");
    tabPasteBtn.onclick = () => switchMode("paste");
    splitModeSel.onchange = () => {
      levelWrap.classList.toggle("hidden", splitModeSel.value !== "heading");
    };
    targetSel.onchange = () => {
      rstatWrap.classList.toggle("hidden", targetSel.value !== "knowledge");
    };

    container.querySelector("#di-settings-btn").onclick = () => {
      window.location.hash = "#/settings?plugin=doc-importer";
    };

    function renderSectionsChecklist() {
      const box = container.querySelector("#di-sections-list");
      const toggleBtn = container.querySelector("#di-toggle-preview");
      const filterEl = container.querySelector("#di-sec-filter");
      const statEl = container.querySelector("#di-sec-filter-stat");
      if (toggleBtn) {
        toggleBtn.textContent = compactPreview ? "📖 展开全部正文" : "📐 折叠为摘要";
      }
      const kw = (filterEl?.value || "").trim().toLowerCase();
      const visiblePairs = sectionsState
        .map((sec, idx) => ({ sec, idx }))
        .filter(({ sec }) => !kw || (sec.title || "").toLowerCase().includes(kw) || (sec.content || "").toLowerCase().includes(kw));
      if (statEl) {
        statEl.textContent = kw ? `匹配 ${visiblePairs.length}/${sectionsState.length} 章` : `共 ${sectionsState.length} 章`;
      }
      if (!sectionsState.length) {
        box.innerHTML = `<div style="color:var(--color-text-muted);font-size:13px">未能解析出可导入章节。</div>`;
        return;
      }
      if (!visiblePairs.length) {
        box.innerHTML = `<div style="color:var(--color-text-muted);font-size:13px">没有匹配筛选关键词的章节。</div>`;
        return;
      }
      box.innerHTML = visiblePairs
        .map(({ sec, idx }) => {
          const fullText = sec.content || "";
          const isLong = fullText.length > 180;
          const isCollapsed = compactPreview && !sec._expanded && !sec._editing;
          const previewHtml = sec._editing
            ? `<textarea class="textarea di-sec-content" rows="8" data-idx="${idx}">${uiCtx.escapeHtml(fullText)}</textarea>`
            : `<div class="docimp-section-preview">${uiCtx.escapeHtml(
                isCollapsed && isLong ? `${fullText.slice(0, 180)}…` : fullText
              )}</div>`;

          return `
        <div class="docimp-section-item" data-sec-idx="${idx}">
          <div class="docimp-section-head">
            <input type="checkbox" class="di-sec-check" data-idx="${idx}" ${sec.selected ? "checked" : ""} />
            <input type="text" class="input di-sec-title" data-idx="${idx}" value="${uiCtx.escapeHtml(sec.title)}" style="flex:1;min-width:160px" />
            <span class="badge" data-sec-chars="${idx}">${sec.char_count} 字</span>
            ${
              compactPreview && isLong && !sec._editing
                ? `<button type="button" class="btn btn-sm btn-ghost" data-expand-sec="${idx}">${sec._expanded ? "收起" : "展开全文"}</button>`
                : ""
            }
            <button type="button" class="btn btn-sm btn-ghost" data-edit-sec="${idx}">${sec._editing ? "完成编辑" : "✏️ 编辑正文"}</button>
          </div>
          ${previewHtml}
        </div>`;
        })
        .join("");

      box.querySelectorAll(".di-sec-check").forEach((chk) => {
        chk.onchange = () => {
          const i = Number(chk.dataset.idx);
          if (sectionsState[i]) sectionsState[i].selected = chk.checked;
        };
      });
      box.querySelectorAll(".di-sec-title").forEach((inp) => {
        inp.oninput = () => {
          const i = Number(inp.dataset.idx);
          if (sectionsState[i]) sectionsState[i].title = inp.value;
        };
      });
      box.querySelectorAll(".di-sec-content").forEach((ta) => {
        ta.oninput = () => {
          const i = Number(ta.dataset.idx);
          if (sectionsState[i]) {
            sectionsState[i].content = ta.value;
            sectionsState[i].char_count = ta.value.length;
            const badge = box.querySelector(`[data-sec-chars="${i}"]`);
            if (badge) badge.textContent = `${ta.value.length} 字`;
          }
        };
      });
      box.querySelectorAll("[data-expand-sec]").forEach((btn) => {
        btn.onclick = () => {
          const i = Number(btn.dataset.expandSec);
          if (sectionsState[i]) {
            sectionsState[i]._expanded = !sectionsState[i]._expanded;
            renderSectionsChecklist();
          }
        };
      });
      box.querySelectorAll("[data-edit-sec]").forEach((btn) => {
        btn.onclick = () => {
          const i = Number(btn.dataset.editSec);
          if (sectionsState[i]) {
            sectionsState[i]._editing = !sectionsState[i]._editing;
            renderSectionsChecklist();
          }
        };
      });
    }

    async function loadBatches() {
      const box = container.querySelector("#di-batches-list");
      try {
        const res = await uiCtx.api.get("batches");
        const items = res.items || [];
        if (!items.length) {
          box.innerHTML = `<div style="color:var(--color-text-muted);font-size:13px">暂无导入批次记录</div>`;
          return;
        }
        box.innerHTML = items
          .map(
            (b) => `
          <div class="docimp-batch-item">
            <div style="font-weight:600;word-break:break-word">${uiCtx.escapeHtml(b.source_name)}</div>
            <div style="font-size:11px;color:var(--color-text-muted);margin:4px 0">
              <span class="badge">${b.target === "knowledge" ? "知识库" : "工作记录"}</span>
              共 ${Number(b.count || 0)} 章 · ${uiCtx.escapeHtml(uiCtx.formatTimeShort(b.created_at))}
            </div>
            <div class="docimp-batch-links">
              ${(b.items || [])
                .map(
                  (it) =>
                    `<a href="${uiCtx.escapeHtml(it.href || "#/knowledge")}" class="docimp-batch-link">${uiCtx.escapeHtml(it.title)}</a>`
                )
                .join("")}
            </div>
          </div>`
          )
          .join("");
      } catch (err) {
        box.innerHTML = `<div style="color:var(--color-danger);font-size:12px">${uiCtx.escapeHtml(err.message)}</div>`;
      }
    }

    container.querySelector("#di-parse-btn").onclick = async () => {
      const fileInput = container.querySelector("#di-file-input");
      const pasteText = container.querySelector("#di-paste-text").value;
      const pasteName = container.querySelector("#di-paste-name").value.trim();

      if (inputMode === "file" && (!fileInput.files || !fileInput.files[0])) {
        return uiCtx.showToast("请先选择要拆解的文档文件", "warning");
      }
      if (inputMode === "paste" && !pasteText.trim()) {
        return uiCtx.showToast("请先粘贴 Markdown 或文本内容", "warning");
      }

      const btn = container.querySelector("#di-parse-btn");
      btn.disabled = true;
      btn.textContent = "解析中…";
      try {
        const fd = new FormData();
        if (inputMode === "file") {
          fd.append("file", fileInput.files[0]);
        } else {
          fd.append("raw_text", pasteText);
          fd.append("filename", pasteName || "pasted-document.md");
        }
        fd.append("split_mode", splitModeSel.value);
        fd.append("heading_level", container.querySelector("#di-heading-level").value);

        const data = await uiCtx.api.upload("parse", fd);
        parsedData = data;
        sectionsState = (data.sections || []).map((s) => ({
          ...s,
          selected: true,
        }));

        container.querySelector("#di-sections-card").classList.remove("hidden");
        container.querySelector("#di-sections-summary").textContent =
          `📑 拆解章节清单（${data.source_name || ""} · ${sectionsState.length} 章）`;

        const warnEl = container.querySelector("#di-warning-banner");
        if (data.warning) {
          warnEl.textContent = data.warning;
          warnEl.classList.remove("hidden");
        } else {
          warnEl.classList.add("hidden");
        }

        if (data.default_target) {
          targetSel.value = data.default_target;
          targetSel.onchange();
        }
        if (data.ai_summarize !== undefined) {
          container.querySelector("#di-imp-ai").checked = Boolean(data.ai_summarize);
        }

        renderSectionsChecklist();
        uiCtx.showToast(`已拆解为 ${sectionsState.length} 个章节`, "success");
      } catch (err) {
        uiCtx.showToast(err.message || "文档解析失败", "error");
      } finally {
        if (btn.isConnected) {
          btn.disabled = false;
          btn.textContent = "解析并拆解章节";
        }
      }
    };

    container.querySelector("#di-toggle-preview").onclick = () => {
      compactPreview = !compactPreview;
      sectionsState.forEach((s) => {
        s._expanded = !compactPreview;
      });
      renderSectionsChecklist();
    };
    container.querySelector("#di-select-all").onclick = () => {
      sectionsState.forEach((s) => {
        s.selected = true;
      });
      renderSectionsChecklist();
    };
    container.querySelector("#di-select-none").onclick = () => {
      sectionsState.forEach((s) => {
        s.selected = false;
      });
      renderSectionsChecklist();
    };

    container.querySelector("#di-import-btn").onclick = async () => {
      const chosen = sectionsState
        .filter((s) => s.selected)
        .map((s) => ({
          title: (s.title || "").trim() || "未命名章节",
          content: s.content || "",
        }));
      if (!chosen.length) {
        return uiCtx.showToast("请至少勾选一个要导入的章节", "warning");
      }

      const btn = container.querySelector("#di-import-btn");
      btn.disabled = true;
      btn.textContent = "导入中…";
      try {
        const tags = container
          .querySelector("#di-imp-tags")
          .value.split(/[,，]/)
          .map((s) => s.trim())
          .filter(Boolean);

        const batch = await uiCtx.api.post("import", {
          target: targetSel.value,
          source_name: parsedData?.source_name || "导入文档",
          project_id: container.querySelector("#di-imp-proj").value || null,
          reading_status: container.querySelector("#di-imp-rstat").value,
          tags,
          use_ai: container.querySelector("#di-imp-ai").checked,
          sections: chosen,
        });
        await uiCtx.refreshLookups();
        uiCtx.showToast(`成功批量导入 ${batch.count || chosen.length} 个章节`, "success");
        await loadBatches();
      } catch (err) {
        uiCtx.showToast(err.message || "批量导入失败", "error");
      } finally {
        if (btn.isConnected) {
          btn.disabled = false;
          btn.textContent = "确认批量导入";
        }
      }
    };

    container.querySelector("#di-sec-filter")?.addEventListener("input", () => {
      renderSectionsChecklist();
    });

    container.querySelector("#di-clear-batches").onclick = async () => {
      const ok = await uiCtx.confirmDialog({
        title: "清空导入批次历史",
        message: "仅清空导入批次列表，不会删除已存入知识库或工作记录的章节文档。",
        confirmText: "确认清空",
      });
      if (!ok) return;
      try {
        await uiCtx.api.del("batches");
        uiCtx.showToast("批次历史已清空", "info");
        await loadBatches();
      } catch (err) {
        uiCtx.showToast(err.message || "清空批次历史失败", "error");
      }
    };

    await loadBatches();
  }

  uiCtx.registerRoute("doc-importer", {
    label: "文档拆解",
    icon: "📄",
    render: renderDocImporter,
  });

  uiCtx.registerDashboardWidget({
    id: "doc-importer-summary",
    title: "📄 文档拆解导入",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">加载中…</div>`;
      try {
        const res = await uiCtx.api.get("batches");
        const items = (res.items || []).slice(0, 2);
        const listHtml = items.length
          ? items
              .map(
                (b) => `<div style="font-size:12px;padding:3px 0;border-bottom:1px solid var(--color-border)">
                  <strong>${uiCtx.escapeHtml(b.source_name || b.filename || b.title || "导入批次")}</strong>
                  <span style="color:var(--color-text-muted)">(${Number(b.count ?? b.chunk_count ?? b.imported_count ?? 0)} 篇)</span>
                </div>`
              )
              .join("")
          : `<div style="font-size:12px;color:var(--color-text-muted)">暂未导入长文档</div>`;
        el.innerHTML = `
          <div style="font-size:13px;margin-bottom:8px">累计拆解批次：<strong>${res.total || 0}</strong></div>
          ${listHtml}
          <div style="margin-top:10px"><a href="#/doc-importer" class="btn btn-sm btn-primary">导入拆解文档 →</a></div>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      }
    },
  });
}
