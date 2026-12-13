export function register(uiCtx) {
  const LANGUAGES = ["bash", "docker", "sql", "python", "git", "nginx", "other"];
  const VAR_REGEX = /\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}/g;

  function extractVariables(code) {
    const vars = [];
    const seen = new Set();
    const text = String(code || "");
    let match;
    VAR_REGEX.lastIndex = 0;
    while ((match = VAR_REGEX.exec(text)) !== null) {
      const name = match[1];
      if (name && !seen.has(name)) {
        seen.add(name);
        vars.push(name);
      }
    }
    return vars;
  }

  function applyVariables(code, varMap) {
    return String(code || "").replace(VAR_REGEX, (full, name) => {
      const val = varMap?.[name];
      return val !== undefined && val !== "" ? val : full;
    });
  }

  async function copyToClipboard(text) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (_) {}
    }
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.top = "-9999px";
      ta.style.left = "-9999px";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return Boolean(ok);
    } catch (_) {
      return false;
    }
  }

  async function renderSnippetVault(container) {
    let currentLang = "all";
    let searchKeyword = "";
    let pinnedOnly = false;
    let defaultLanguage = "bash";
    let snippets = [];
    let totalAll = 0;
    let searchTimer = null;
    const selectedIds = new Set();
    const cardVarValues = new Map(); // snippet_id -> { VAR_NAME: value }

    container.innerHTML = `
      <div class="page-header">
        <h1 class="page-title">💻 命令与片段速查箱</h1>
        <div class="sv-header-actions">
          <button type="button" class="btn btn-sm" id="sv-seed-btn">📦 导入实用示例</button>
          <button type="button" class="btn btn-primary btn-sm" id="sv-new-btn">➕ 新建片段</button>
        </div>
      </div>

      <div class="card sv-toolbar-card">
        <div class="sv-search-row">
          <input
            id="sv-search-input"
            class="input sv-search-input"
            placeholder="搜索标题、命令、描述或标签…"
          />
          <label style="font-size:12.5px;display:inline-flex;align-items:center;gap:5px;cursor:pointer;white-space:nowrap">
            <input type="checkbox" id="sv-pinned-only" /> 📌 仅看置顶
          </label>
          <span class="sv-count-badge" id="sv-total-badge">共 0 条</span>
        </div>
        <div class="sv-lang-pills" id="sv-lang-pills">
          <button type="button" class="btn btn-sm btn-primary" data-lang="all">全部</button>
          ${LANGUAGES.map(
            (lang) => `<button type="button" class="btn btn-sm" data-lang="${uiCtx.escapeHtml(lang)}">${uiCtx.escapeHtml(lang)}</button>`
          ).join("")}
        </div>
      </div>

      <div class="sv-batch-bar" id="sv-batch-bar">
        <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
          <input type="checkbox" id="sv-batch-sel-all" /> 全选 (<span id="sv-batch-sel-cnt">0</span>)
        </label>
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          <button type="button" class="btn btn-sm" id="sv-batch-pin" disabled>📌 批量置顶</button>
          <button type="button" class="btn btn-sm" id="sv-batch-unpin" disabled>取消置顶</button>
          <button type="button" class="btn btn-sm" id="sv-batch-export" disabled>📝 批量存记录</button>
          <button type="button" class="btn btn-sm btn-danger" id="sv-batch-del" disabled>🗑️ 批量删除</button>
        </div>
      </div>

      <div id="sv-list-wrap" class="sv-grid">
        <div class="card sv-empty">加载中…</div>
      </div>
    `;

    const searchInput = container.querySelector("#sv-search-input");
    const pinnedOnlyCb = container.querySelector("#sv-pinned-only");
    const totalBadge = container.querySelector("#sv-total-badge");
    const listWrap = container.querySelector("#sv-list-wrap");
    const seedBtn = container.querySelector("#sv-seed-btn");
    const batchSelAllEl = container.querySelector("#sv-batch-sel-all");
    const batchSelCntEl = container.querySelector("#sv-batch-sel-cnt");
    const batchPinBtn = container.querySelector("#sv-batch-pin");
    const batchUnpinBtn = container.querySelector("#sv-batch-unpin");
    const batchExportBtn = container.querySelector("#sv-batch-export");
    const batchDelBtn = container.querySelector("#sv-batch-del");

    function syncSvBatchUi() {
      const visibleIds = snippets.map((s) => s.snippet_id);
      const checkedVis = visibleIds.filter((id) => selectedIds.has(id)).length;
      if (batchSelCntEl) batchSelCntEl.textContent = String(selectedIds.size);
      [batchPinBtn, batchUnpinBtn, batchExportBtn, batchDelBtn].forEach((b) => {
        if (b) b.disabled = selectedIds.size === 0;
      });
      if (batchSelAllEl) {
        batchSelAllEl.checked = visibleIds.length > 0 && checkedVis === visibleIds.length;
        batchSelAllEl.indeterminate = checkedVis > 0 && checkedVis < visibleIds.length;
      }
    }
    const newBtn = container.querySelector("#sv-new-btn");

    function openSnippetModal(existing = null) {
      const isEdit = Boolean(existing);
      const langValue = existing?.language || defaultLanguage || "bash";
      const tagsValue = (existing?.tags || []).join(", ");

      uiCtx.openModal({
        title: isEdit ? "✏️ 编辑代码片段" : "➕ 新建代码片段",
        bodyHtml: `
          <div class="grid-2">
            <div class="form-group">
              <label class="form-label">片段标题 *</label>
              <input id="sv-m-title" class="input" value="${uiCtx.escapeHtml(existing?.title || "")}" placeholder="例如：Docker 容器日志排查" />
            </div>
            <div class="form-group">
              <label class="form-label">语言 / 分类</label>
              <select id="sv-m-lang" class="select">
                ${LANGUAGES.map(
                  (l) =>
                    `<option value="${uiCtx.escapeHtml(l)}" ${l === langValue ? "selected" : ""}>${uiCtx.escapeHtml(l)}</option>`
                ).join("")}
              </select>
            </div>
          </div>

          <div class="form-group">
            <label class="form-label">片段说明（可选）</label>
            <input id="sv-m-desc" class="input" value="${uiCtx.escapeHtml(existing?.description || "")}" placeholder="简述用途或注意事项…" />
          </div>

          <div class="form-group">
            <label class="form-label">命令 / 代码正文 *（支持 <code>{{VAR_NAME}}</code> 动态变量占位符）</label>
            <textarea id="sv-m-code" class="textarea sv-mono-textarea" rows="7" placeholder="例如：docker logs --tail {{LINES}} -f {{CONTAINER}}">${uiCtx.escapeHtml(existing?.code || "")}</textarea>
          </div>

          <div class="grid-2">
            <div class="form-group">
              <label class="form-label">标签（逗号分隔）</label>
              <input id="sv-m-tags" class="input" value="${uiCtx.escapeHtml(tagsValue)}" placeholder="docker, 运维, 排查" />
            </div>
            <div class="form-group sv-modal-pin-wrap">
              <label class="settings-check-label">
                <input type="checkbox" id="sv-m-pinned" ${existing?.pinned ? "checked" : ""} />
                📌 置顶此片段
              </label>
            </div>
          </div>
        `,
        footerHtml: `
          <button type="button" class="btn" id="sv-m-cancel">取消</button>
          <button type="button" class="btn btn-primary" id="sv-m-save">${isEdit ? "保存修改" : "创建片段"}</button>
        `,
        onMount: (box, close) => {
          box.querySelector("#sv-m-cancel").onclick = close;
          const saveBtn = box.querySelector("#sv-m-save");
          saveBtn.onclick = async () => {
            const title = box.querySelector("#sv-m-title").value.trim();
            const code = box.querySelector("#sv-m-code").value;
            if (!title || !code.trim()) {
              uiCtx.showToast("片段标题和代码内容不能为空", "warning");
              return;
            }
            const payload = {
              title,
              language: box.querySelector("#sv-m-lang").value,
              description: box.querySelector("#sv-m-desc").value.trim(),
              code,
              tags: box
                .querySelector("#sv-m-tags")
                .value.split(/[,，]/)
                .map((s) => s.trim())
                .filter(Boolean),
              pinned: box.querySelector("#sv-m-pinned").checked,
            };
            saveBtn.disabled = true;
            try {
              if (isEdit) {
                await uiCtx.api.put(`snippets/${encodeURIComponent(existing.snippet_id)}`, payload);
                uiCtx.showToast("片段已更新", "success");
              } else {
                await uiCtx.api.post("snippets", payload);
                uiCtx.showToast("片段已创建", "success");
              }
              close();
              await fetchAndRender();
            } catch (err) {
              uiCtx.showToast(err.message || "保存失败", "error");
            } finally {
              if (saveBtn.isConnected) saveBtn.disabled = false;
            }
          };
        },
      });
    }

    function renderCards() {
      totalBadge.textContent =
        snippets.length === totalAll
          ? `共 ${snippets.length} 条`
          : `筛选 ${snippets.length} / ${totalAll} 条`;

      if (!snippets.length) {
        const emptyHint =
          totalAll === 0
            ? "速查箱还是空的，创建你的常用命令或导入 4 个实用示例模板。"
            : "没有匹配当前搜索条件的代码片段，试试调整关键词或语言筛选。";
        listWrap.innerHTML = `
          <div class="card sv-empty">
            <div style="margin-bottom:12px">${uiCtx.escapeHtml(emptyHint)}</div>
            ${
              totalAll === 0
                ? `<div class="sv-empty-actions">
                     <button type="button" class="btn btn-primary btn-sm" id="sv-empty-new">➕ 新建片段</button>
                     <button type="button" class="btn btn-sm" id="sv-empty-seed">📦 导入实用示例</button>
                   </div>`
                : ""
            }
          </div>
        `;
        listWrap.querySelector("#sv-empty-new")?.addEventListener("click", () => openSnippetModal(null));
        listWrap.querySelector("#sv-empty-seed")?.addEventListener("click", () => seedBtn.click());
        return;
      }

      listWrap.innerHTML = snippets
        .map((item) => {
          const sid = item.snippet_id;
          const vars = extractVariables(item.code);
          const varValues = cardVarValues.get(sid) || {};
          const resolvedCode = applyVariables(item.code, varValues);
          const tagsHtml = (item.tags || [])
            .map((t) => `<span class="badge">#${uiCtx.escapeHtml(t)}</span>`)
            .join("");

          const varInputsHtml = vars.length
            ? `
              <div class="sv-vars-panel">
                <div class="sv-vars-title">⚡ 变量实时替换</div>
                <div class="sv-vars-grid">
                  ${vars
                    .map(
                      (vName) => `
                        <label class="sv-var-field">
                          <span class="sv-var-label">${uiCtx.escapeHtml(vName)}</span>
                          <input
                            type="text"
                            class="input sv-var-input"
                            data-snippet-id="${uiCtx.escapeHtml(sid)}"
                            data-var-name="${uiCtx.escapeHtml(vName)}"
                            value="${uiCtx.escapeHtml(varValues[vName] || "")}"
                            placeholder="${uiCtx.escapeHtml(vName)}"
                          />
                        </label>
                      `
                    )
                    .join("")}
                </div>
              </div>
            `
            : "";

          return `
            <article class="card sv-card ${item.pinned ? "sv-card-pinned" : ""}" data-card-id="${uiCtx.escapeHtml(sid)}">
              <div class="sv-card-header">
                <div class="sv-card-title-row">
                  <input type="checkbox" class="sv-card-cb" data-sv-cb="${uiCtx.escapeHtml(sid)}" ${selectedIds.has(sid) ? "checked" : ""} aria-label="选择 ${uiCtx.escapeHtml(item.title)}" />
                  <button
                    type="button"
                    class="sv-pin-btn ${item.pinned ? "is-pinned" : ""}"
                    data-pin-id="${uiCtx.escapeHtml(sid)}"
                    title="${item.pinned ? "取消置顶" : "置顶片段"}"
                  >📌</button>
                  <h3 class="sv-card-title">${uiCtx.escapeHtml(item.title)}</h3>
                  <span class="badge badge-primary">${uiCtx.escapeHtml(item.language || "other")}</span>
                </div>
                <div class="sv-card-meta">
                  <span class="sv-use-counter" data-use-badge="${uiCtx.escapeHtml(sid)}">已用 ${uiCtx.escapeHtml(String(item.use_count || 0))} 次</span>
                </div>
              </div>

              ${item.description ? `<p class="sv-card-desc">${uiCtx.escapeHtml(item.description)}</p>` : ""}

              ${varInputsHtml}

              <pre class="sv-code-preview"><code data-code-preview="${uiCtx.escapeHtml(sid)}">${uiCtx.escapeHtml(resolvedCode)}</code></pre>

              ${tagsHtml ? `<div class="sv-tags-row">${tagsHtml}</div>` : ""}

              <div class="sv-card-footer">
                <div class="sv-footer-left">
                  <button type="button" class="btn btn-primary btn-sm" data-copy-id="${uiCtx.escapeHtml(sid)}">📋 复制</button>
                  <button type="button" class="btn btn-sm" data-record-id="${uiCtx.escapeHtml(sid)}">📝 存为工作记录</button>
                </div>
                <div class="sv-footer-right">
                  <button type="button" class="btn btn-sm" data-edit-id="${uiCtx.escapeHtml(sid)}">✏️ 编辑</button>
                  <button type="button" class="btn btn-sm btn-danger" data-del-id="${uiCtx.escapeHtml(sid)}">🗑️ 删除</button>
                </div>
              </div>
            </article>
          `;
        })
        .join("");

      listWrap.querySelectorAll(".sv-card-cb").forEach((cb) => {
        cb.onchange = () => {
          if (cb.checked) selectedIds.add(cb.dataset.svCb);
          else selectedIds.delete(cb.dataset.svCb);
          syncSvBatchUi();
        };
      });

      // Live variable substitution
      listWrap.querySelectorAll(".sv-var-input").forEach((inp) => {
        inp.oninput = () => {
          const sid = inp.dataset.snippetId;
          const varName = inp.dataset.varName;
          const map = cardVarValues.get(sid) || {};
          map[varName] = inp.value;
          cardVarValues.set(sid, map);
          const snippet = snippets.find((s) => s.snippet_id === sid);
          const codeEl = listWrap.querySelector(`[data-code-preview="${CSS.escape(sid)}"]`);
          if (snippet && codeEl) {
            codeEl.textContent = applyVariables(snippet.code, map);
          }
        };
      });

      // Pin toggle
      listWrap.querySelectorAll("[data-pin-id]").forEach((btn) => {
        btn.onclick = async () => {
          const sid = btn.dataset.pinId;
          const item = snippets.find((s) => s.snippet_id === sid);
          if (!item) return;
          try {
            await uiCtx.api.put(`snippets/${encodeURIComponent(sid)}`, { pinned: !item.pinned });
            await fetchAndRender();
          } catch (err) {
            uiCtx.showToast(err.message || "更新置顶状态失败", "error");
          }
        };
      });

      // Copy + track usage
      listWrap.querySelectorAll("[data-copy-id]").forEach((btn) => {
        btn.onclick = async () => {
          const sid = btn.dataset.copyId;
          const item = snippets.find((s) => s.snippet_id === sid);
          if (!item) return;
          const resolved = applyVariables(item.code, cardVarValues.get(sid) || {});
          const copied = await copyToClipboard(resolved);
          if (!copied) {
            uiCtx.showToast("复制失败，请手动选中代码复制", "warning");
            return;
          }
          try {
            const updated = await uiCtx.api.post(`snippets/${encodeURIComponent(sid)}/use`, {});
            item.use_count = updated.use_count;
            item.last_used_at = updated.last_used_at;
            const badge = listWrap.querySelector(`[data-use-badge="${CSS.escape(sid)}"]`);
            if (badge) badge.textContent = `已用 ${item.use_count} 次`;
          } catch (err) {
            uiCtx.showToast(err.message || "记录使用次数失败", "warning");
          }
          uiCtx.showToast("已复制到剪贴板", "success");
        };
      });

      // Save to Work Record
      listWrap.querySelectorAll("[data-record-id]").forEach((btn) => {
        btn.onclick = async () => {
          const sid = btn.dataset.recordId;
          btn.disabled = true;
          try {
            const res = await uiCtx.api.post(`snippets/${encodeURIComponent(sid)}/to-record`, {
              variables: cardVarValues.get(sid) || {},
            });
            await uiCtx.refreshLookups();
            uiCtx.showToast(res.record_id ? "已存为工作记录（类型：snippet）" : "已保存", "success");
          } catch (err) {
            uiCtx.showToast(err.message || "存为工作记录失败", "error");
          } finally {
            if (btn.isConnected) btn.disabled = false;
          }
        };
      });

      // Edit
      listWrap.querySelectorAll("[data-edit-id]").forEach((btn) => {
        btn.onclick = () => {
          const item = snippets.find((s) => s.snippet_id === btn.dataset.editId);
          if (item) openSnippetModal(item);
        };
      });

      // Delete
      listWrap.querySelectorAll("[data-del-id]").forEach((btn) => {
        btn.onclick = async () => {
          const sid = btn.dataset.delId;
          const item = snippets.find((s) => s.snippet_id === sid);
          const ok = await uiCtx.confirmDialog({
            title: "删除代码片段",
            message: `确认删除「${item?.title || "该片段"}」？删除后不可恢复。`,
            confirmText: "确认删除",
            dangerLevel: "high",
          });
          if (!ok) return;
          try {
            await uiCtx.api.del(`snippets/${encodeURIComponent(sid)}`);
            cardVarValues.delete(sid);
            uiCtx.showToast("片段已删除", "info");
            await fetchAndRender();
          } catch (err) {
            uiCtx.showToast(err.message || "删除失败", "error");
          }
        };
      });
    }

    async function fetchAndRender() {
      const params = new URLSearchParams();
      if (searchKeyword.trim()) params.set("q", searchKeyword.trim());
      if (currentLang && currentLang !== "all") params.set("lang", currentLang);
      if (pinnedOnly) params.set("pinned_only", "true");
      const qs = params.toString();
      try {
        const res = await uiCtx.api.get(qs ? `snippets?${qs}` : "snippets");
        snippets = res.items || [];
        totalAll = Number(res.total_all ?? snippets.length);
        defaultLanguage = res.default_language || "bash";
        renderCards();
        syncSvBatchUi();
      } catch (err) {
        listWrap.innerHTML = `<div class="card" style="color:var(--color-danger)">${uiCtx.escapeHtml(err.message || "加载失败")}</div>`;
      }
    }

    pinnedOnlyCb.onchange = () => {
      pinnedOnly = pinnedOnlyCb.checked;
      fetchAndRender();
    };
    batchSelAllEl.onchange = () => {
      snippets.forEach((s) => {
        if (batchSelAllEl.checked) selectedIds.add(s.snippet_id);
        else selectedIds.delete(s.snippet_id);
      });
      renderCards();
      syncSvBatchUi();
    };
    const runSvBatch = async (action) => {
      const ids = Array.from(selectedIds);
      if (!ids.length) return;
      if (action === "delete") {
        const ok = await uiCtx.confirmDialog({
          title: "批量删除代码片段",
          message: `确认永久删除选中的 ${ids.length} 个代码片段？`,
          confirmText: `确认删除 (${ids.length})`,
          dangerLevel: "medium",
        });
        if (!ok) return;
      }
      try {
        const res = await uiCtx.api.post("snippets/batch", { action, snippet_ids: ids });
        if (action === "delete") ids.forEach((id) => selectedIds.delete(id));
        if (action === "export_record") await uiCtx.refreshLookups?.();
        uiCtx.showToast(res.message || "批量操作完成", "success");
        await fetchAndRender();
      } catch (err) {
        uiCtx.showToast(err.message || "批量操作失败", "error");
      }
    };
    batchPinBtn.onclick = () => runSvBatch("pin");
    batchUnpinBtn.onclick = () => runSvBatch("unpin");
    batchExportBtn.onclick = () => runSvBatch("export_record");
    batchDelBtn.onclick = () => runSvBatch("delete");

    container.querySelectorAll("#sv-lang-pills [data-lang]").forEach((btn) => {
      btn.onclick = () => {
        currentLang = btn.dataset.lang || "all";
        container.querySelectorAll("#sv-lang-pills [data-lang]").forEach((b) => {
          b.classList.toggle("btn-primary", b.dataset.lang === currentLang);
        });
        fetchAndRender();
      };
    });

    searchInput.oninput = () => {
      searchKeyword = searchInput.value;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        fetchAndRender();
      }, 180);
    };

    newBtn.onclick = () => openSnippetModal(null);

    seedBtn.onclick = async () => {
      seedBtn.disabled = true;
      try {
        const res = await uiCtx.api.post("snippets/seed-presets", {});
        uiCtx.showToast(
          res.added > 0 ? `已导入 ${res.added} 个实用示例片段` : "示例片段已全部存在，无需重复导入",
          res.added > 0 ? "success" : "info"
        );
        await fetchAndRender();
      } catch (err) {
        uiCtx.showToast(err.message || "导入示例失败", "error");
      } finally {
        if (seedBtn.isConnected) seedBtn.disabled = false;
      }
    };

    await fetchAndRender();
  }

  uiCtx.registerRoute("snippet-vault", {
    label: "代码速查箱",
    icon: "💻",
    render: renderSnippetVault,
  });

  uiCtx.registerDashboardWidget({
    id: "snippet-vault-pinned",
    title: "💻 代码与命令速查",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">加载中…</div>`;
      try {
        const res = await uiCtx.api.get("snippets");
        const items = (res.items || []).slice(0, 2);
        const listHtml = items.length
          ? items
              .map(
                (s) => `<div style="font-size:12px;padding:3px 0;border-bottom:1px solid var(--color-border)">
                  <span class="badge">${uiCtx.escapeHtml(s.language || "bash")}</span>
                  <strong>${uiCtx.escapeHtml(s.title || "")}</strong>
                </div>`
              )
              .join("")
          : `<div style="font-size:12px;color:var(--color-text-muted)">暂无代码片段</div>`;
        el.innerHTML = `
          <div style="font-size:13px;margin-bottom:8px">速查条目总数：<strong>${res.total_all ?? res.total ?? 0}</strong></div>
          ${listHtml}
          <div style="margin-top:10px"><a href="#/snippet-vault" class="btn btn-sm btn-primary">打开速查库 →</a></div>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      }
    },
  });
}
