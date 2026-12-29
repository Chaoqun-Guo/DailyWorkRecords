export function register(uiCtx) {
  const esc = uiCtx.escapeHtml;

  function statusBadgeClass(status) {
    if (status === "completed" || status === "resolved" || status === "done") return "badge-success";
    if (status === "missed" || status === "critical") return "badge-danger";
    if (status === "high" || status === "investigating" || status === "doing") return "badge-warning";
    if (status === "open") return "badge-danger";
    return "badge-primary";
  }

  async function renderRetroPage(container, { query }) {
    const initialProjectId = query?.get("project_id") || "";
    let projects = [];
    let currentBundle = null;

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">📘 项目全景复盘</h1>
          <div class="pra-subtitle">聚合里程碑、任务交付、工作记录、故障复盘与知识沉淀，一键生成《项目复盘白皮书》</div>
        </div>
        <span class="badge badge-primary">插件扩展</span>
      </div>

      <div class="card pra-toolbar-card">
        <div class="pra-toolbar">
          <div class="pra-toolbar-select">
            <label class="form-label" for="pra-project-select">选择复盘项目</label>
            <select id="pra-project-select" class="select">
              <option value="">加载项目中…</option>
            </select>
          </div>
          <div class="pra-toolbar-actions">
            <button class="btn btn-sm" id="pra-reload-btn">🔄 重新聚合数据</button>
          </div>
        </div>
      </div>

      <div id="pra-empty" class="card empty-state hidden">
        <div style="font-size:28px;margin-bottom:8px">📂</div>
        <div style="font-weight:600;margin-bottom:4px">暂无可复盘的项目</div>
        <div style="font-size:13px;color:var(--color-text-secondary)">请先在「项目管理」中创建项目并关联任务、记录或问题单。</div>
      </div>

      <div id="pra-workspace" class="hidden">
        <div class="pra-kpi-grid" id="pra-kpi-grid"></div>

        <div class="grid-2 pra-preview-grid">
          <div class="card">
            <h3 class="card-title">
              <span>🏁 里程碑达成轨迹</span>
              <span class="badge" id="pra-ms-badge">0/0</span>
            </h3>
            <div id="pra-ms-list" class="pra-scroll-list"></div>
          </div>

          <div class="card">
            <h3 class="card-title">
              <span>🛠️ 关键故障与解决预览</span>
              <span class="badge" id="pra-prob-badge">0/0</span>
            </h3>
            <div id="pra-prob-list" class="pra-scroll-list"></div>
          </div>
        </div>

        <div class="card pra-editor-card">
          <div class="pra-editor-header">
            <h3 class="card-title" style="margin:0">📝 《项目复盘白皮书》编辑与沉淀</h3>
            <div class="pra-editor-actions">
              <button class="btn btn-sm" id="pra-reset-draft-btn">↺ 恢复本地聚合草稿</button>
              <button class="btn btn-sm btn-primary" id="pra-ai-btn">✨ AI 提炼复盘结论</button>
            </div>
          </div>

          <div id="pra-ai-banner" class="pra-banner hidden"></div>

          <div class="pra-save-meta">
            <div class="form-group" style="margin:0">
              <label class="form-label" for="pra-title-input">白皮书标题 *</label>
              <input id="pra-title-input" class="input" placeholder="《项目》项目复盘白皮书" />
            </div>
            <div class="form-group" style="margin:0">
              <label class="form-label" for="pra-target-select">保存目标</label>
              <select id="pra-target-select" class="select">
                <option value="knowledge">🧠 知识库（长期记忆）</option>
                <option value="record">📝 工作记录（笔记）</option>
              </select>
            </div>
            <div class="form-group" style="margin:0">
              <label class="form-label" for="pra-tags-input">标签（逗号分隔）</label>
              <input id="pra-tags-input" class="input" placeholder="项目复盘, 里程碑总结" />
            </div>
          </div>

          <div class="pra-mode-tabs">
            <button class="btn btn-sm btn-primary" id="pra-tab-edit">✏️ Markdown 编辑</button>
            <button class="btn btn-sm" id="pra-tab-preview">👁️ 渲染预览</button>
          </div>

          <div id="pra-edit-pane">
            <textarea id="pra-editor" class="textarea pra-textarea" rows="18" placeholder="复盘白皮书 Markdown 正文…"></textarea>
          </div>
          <div id="pra-preview-pane" class="pra-md-preview markdown-body hidden"></div>

          <div class="pra-footer-bar">
            <span id="pra-span-hint" class="pra-hint"></span>
            <button class="btn btn-primary" id="pra-save-btn">💾 保存复盘白皮书</button>
          </div>
        </div>
      </div>

      <div class="card pra-history-card">
        <h3 class="card-title">
          <span>🗂 已保存复盘白皮书历史</span>
          <span class="badge" id="pra-history-count">0</span>
        </h3>
        <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:10px">
          <input id="pra-hist-q" class="input" placeholder="按白皮书标题或项目筛选…" style="flex:1;min-width:160px" />
          <label style="font-size:12px;display:flex;align-items:center;gap:4px;cursor:pointer">
            <input type="checkbox" id="pra-hist-sel-all" /> 全选
          </label>
          <button type="button" class="btn btn-sm btn-danger hidden" id="pra-hist-batch-del">🗑 批量移除 (<span id="pra-hist-sel-count">0</span>)</button>
        </div>
        <div id="pra-history-list"><div class="pra-hint">加载中…</div></div>
      </div>
    `;

    const selectEl = container.querySelector("#pra-project-select");
    const emptyEl = container.querySelector("#pra-empty");
    const workspaceEl = container.querySelector("#pra-workspace");
    const kpiGridEl = container.querySelector("#pra-kpi-grid");
    const msListEl = container.querySelector("#pra-ms-list");
    const probListEl = container.querySelector("#pra-prob-list");
    const msBadgeEl = container.querySelector("#pra-ms-badge");
    const probBadgeEl = container.querySelector("#pra-prob-badge");
    const bannerEl = container.querySelector("#pra-ai-banner");
    const titleInput = container.querySelector("#pra-title-input");
    const targetSelect = container.querySelector("#pra-target-select");
    const tagsInput = container.querySelector("#pra-tags-input");
    const editorEl = container.querySelector("#pra-editor");
    const previewEl = container.querySelector("#pra-preview-pane");
    const editPaneEl = container.querySelector("#pra-edit-pane");
    const tabEditBtn = container.querySelector("#pra-tab-edit");
    const tabPreviewBtn = container.querySelector("#pra-tab-preview");
    const spanHintEl = container.querySelector("#pra-span-hint");

    function setEditorMode(mode) {
      const isEdit = mode === "edit";
      tabEditBtn.classList.toggle("btn-primary", isEdit);
      tabPreviewBtn.classList.toggle("btn-primary", !isEdit);
      editPaneEl.classList.toggle("hidden", !isEdit);
      previewEl.classList.toggle("hidden", isEdit);
      if (!isEdit) {
        previewEl.innerHTML = uiCtx.renderSafeMarkdown(editorEl.value || "");
      }
    }

    tabEditBtn.onclick = () => setEditorMode("edit");
    tabPreviewBtn.onclick = () => setEditorMode("preview");

    function renderKpis(m) {
      const cards = [
        {
          label: "里程碑进度",
          value: `${m.milestone_completion_rate}%`,
          sub: `${m.milestones_completed} / ${m.milestones_total} 已完成`,
          pct: m.milestone_completion_rate,
        },
        {
          label: "完成任务",
          value: `${m.task_completion_rate}%`,
          sub: `${m.tasks_done} / ${m.tasks_total} 已完成（遗留 ${m.tasks_open}）`,
          pct: m.task_completion_rate,
        },
        {
          label: "已解问题",
          value: `${m.problem_resolution_rate}%`,
          sub: `${m.problems_resolved} / ${m.problems_total} 已解决`,
          pct: m.problem_resolution_rate,
        },
        {
          label: "工作记录",
          value: String(m.records_total),
          sub: m.date_span?.label || "暂无时间跨度",
          pct: null,
        },
        {
          label: "知识文档",
          value: String(m.knowledge_total),
          sub: "项目关联文章与记忆",
          pct: null,
        },
      ];

      kpiGridEl.innerHTML = cards
        .map(
          (c) => `
          <div class="stat-card pra-kpi-card">
            <div class="stat-label">${esc(c.label)}</div>
            <div class="stat-value">${esc(c.value)}</div>
            <div class="pra-kpi-sub">${esc(c.sub)}</div>
            ${
              c.pct !== null
                ? `<div class="progress-bar" style="margin-top:8px"><div class="progress-fill" style="width:${Math.min(100, Math.max(0, Number(c.pct) || 0))}%"></div></div>`
                : ""
            }
          </div>`
        )
        .join("");
    }

    function renderMilestones(items, metrics) {
      msBadgeEl.textContent = `${metrics.milestones_completed}/${metrics.milestones_total}`;
      if (!items.length) {
        msListEl.innerHTML = `<div class="pra-empty-mini">暂无里程碑记录</div>`;
        return;
      }
      msListEl.innerHTML = items
        .map(
          (ms) => `
          <div class="pra-preview-item">
            <div class="pra-preview-top">
              <span class="badge ${statusBadgeClass(ms.status)}">${esc(ms.status)}</span>
              <strong class="pra-item-title">${esc(ms.title)}</strong>
            </div>
            <div class="pra-item-meta">
              目标日期: ${esc(ms.target_date || "未设定")}
              ${ms.completed_at ? ` · 完成于: ${esc(uiCtx.formatTimeShort(ms.completed_at))}` : ""}
            </div>
            ${ms.description ? `<div class="pra-item-desc">${esc(ms.description)}</div>` : ""}
          </div>`
        )
        .join("");
    }

    function renderProblems(items, metrics) {
      probBadgeEl.textContent = `${metrics.problems_resolved}/${metrics.problems_total}`;
      if (!items.length) {
        probListEl.innerHTML = `<div class="pra-empty-mini">暂无关联问题与故障记录</div>`;
        return;
      }
      probListEl.innerHTML = items
        .map(
          (p) => `
          <div class="pra-preview-item">
            <div class="pra-preview-top">
              <span class="badge ${statusBadgeClass(p.severity)}">${esc(p.severity)}</span>
              <span class="badge ${statusBadgeClass(p.status)}">${esc(p.status)}</span>
              <a href="#/problems/${esc(p.id)}" class="pra-item-title">${esc(p.title)}</a>
            </div>
            ${p.phenomenon ? `<div class="pra-item-desc">现象：${esc(p.phenomenon)}</div>` : ""}
            ${p.solution ? `<div class="pra-item-solution">方案：${esc(p.solution)}</div>` : ""}
          </div>`
        )
        .join("");
    }

    let revision = 0;
    let pending = null;
    const saveButton = container.querySelector("#pra-save-btn");
    const aiButton = container.querySelector("#pra-ai-btn");
    const valid = (id, version) => version === revision && selectEl.isConnected && selectEl.value === id;
    async function loadPreview(projectId) {
      const version = ++revision;
      currentBundle = null;
      saveButton.disabled = aiButton.disabled = true;
      workspaceEl.classList.add("hidden");
      if (!projectId) return;
      bannerEl.classList.add("hidden");
      try {
        const data = await uiCtx.api.get(`preview/${encodeURIComponent(projectId)}`);
        if (!valid(projectId, version)) return;
        if (data.project?.id !== projectId) throw new Error("项目已变化，请重新加载");
        currentBundle = data;
        workspaceEl.classList.remove("hidden");
        saveButton.disabled = aiButton.disabled = false;
        saveButton.textContent = "💾 保存复盘白皮书";
        aiButton.textContent = "✨ AI 提炼复盘结论";
        renderKpis(data.metrics);
        renderMilestones(data.milestones || [], data.metrics);
        renderProblems(data.problems || [], data.metrics);
        titleInput.value = data.title || `《${data.project?.name || "项目"}》项目复盘白皮书`;
        targetSelect.value = data.default_save_target || "knowledge";
        tagsInput.value = ["项目复盘", data.project?.slug].filter(Boolean).join(", ");
        editorEl.value = data.markdown || "";
        spanHintEl.textContent = `周期跨度：${data.metrics?.date_span?.label || "暂无"} · 关联记录 ${data.metrics?.records_total ?? 0} 条`;
        setEditorMode("edit");
      } catch (err) {
        if (!valid(projectId, version)) return;
        currentBundle = null;
        saveButton.disabled = aiButton.disabled = true;
        workspaceEl.classList.add("hidden");
        uiCtx.showToast(err.message || "加载项目复盘预览失败", "error");
      }
    }

    const selectedRetroIds = new Set();
    let historyItems = [];
    const praHistQ = container.querySelector("#pra-hist-q");
    const praSelAll = container.querySelector("#pra-hist-sel-all");
    const praBatchDel = container.querySelector("#pra-hist-batch-del");
    const praSelCount = container.querySelector("#pra-hist-sel-count");

    function updatePraBatchBar() {
      const visibleIds = historyItems.map((it) => it.retro_id).filter(Boolean);
      for (const id of Array.from(selectedRetroIds)) {
        if (!visibleIds.includes(id)) selectedRetroIds.delete(id);
      }
      const n = selectedRetroIds.size;
      if (praSelCount) praSelCount.textContent = String(n);
      if (praBatchDel) praBatchDel.classList.toggle("hidden", n === 0);
      if (praSelAll) praSelAll.checked = visibleIds.length > 0 && visibleIds.every((id) => selectedRetroIds.has(id));
    }

    async function loadHistory() {
      const listEl = container.querySelector("#pra-history-list");
      const countEl = container.querySelector("#pra-history-count");
      try {
        const q = (praHistQ?.value || "").trim();
        const res = await uiCtx.api.get(q ? `history?q=${encodeURIComponent(q)}` : "history");
        const items = res.items || [];
        historyItems = items;
        updatePraBatchBar();
        countEl.textContent = String(items.length);
        if (!items.length) {
          listEl.innerHTML = `<div class="pra-empty-mini">暂无匹配的复盘白皮书</div>`;
          return;
        }
        listEl.innerHTML = items
          .map(
            (it) => `
            <div class="pra-history-item">
              <div style="display:flex;align-items:flex-start;gap:8px;min-width:0;flex:1">
                ${it.retro_id ? `<input type="checkbox" class="pra-hist-cb" data-id="${esc(it.retro_id)}" ${selectedRetroIds.has(it.retro_id) ? "checked" : ""} style="margin-top:3px" />` : ""}
                <div style="min-width:0;flex:1">
                  <a href="${esc(it.href || "#/knowledge")}" style="font-weight:600;word-break:break-word">${esc(it.title)}</a>
                  <div class="pra-item-meta">
                    <span class="badge">${it.target === "knowledge" ? "知识库·长期记忆" : "工作记录·笔记"}</span>
                    <span>项目：${esc(it.project_name || "")}</span> ·
                    <span>${esc(uiCtx.formatTimeShort(it.created_at))}</span>
                  </div>
                </div>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                <a class="btn btn-sm" href="${esc(it.href || "#/knowledge")}">查看文档</a>
                ${it.retro_id ? `<button type="button" class="btn btn-sm btn-danger" data-del-retro="${esc(it.retro_id)}">移除</button>` : ""}
              </div>
            </div>`
          )
          .join("");
        listEl.querySelectorAll(".pra-hist-cb").forEach((cb) => {
          cb.onchange = () => {
            if (cb.checked) selectedRetroIds.add(cb.dataset.id);
            else selectedRetroIds.delete(cb.dataset.id);
            updatePraBatchBar();
          };
        });
        listEl.querySelectorAll("[data-del-retro]").forEach((btn) => {
          btn.onclick = async () => {
            const ok = await uiCtx.confirmDialog({
              title: "移除复盘历史",
              message: "确定从复盘历史列表中移除此记录？（不会删除已保存到知识库或工作记录的正文）",
              confirmText: "移除",
              dangerLevel: "medium",
            });
            if (!ok) return;
            try {
              await uiCtx.api.del(`history/${encodeURIComponent(btn.dataset.delRetro)}`);
              selectedRetroIds.delete(btn.dataset.delRetro);
              uiCtx.showToast("已移除复盘历史记录", "info");
              await loadHistory();
            } catch (err) {
              uiCtx.showToast(err.message || "移除失败", "error");
            }
          };
        });
      } catch (err) {
        listEl.innerHTML = `<div style="color:var(--color-danger);font-size:12px">${esc(err.message)}</div>`;
      }
    }

    if (praHistQ) {
      let praTimer = null;
      praHistQ.oninput = () => {
        clearTimeout(praTimer);
        praTimer = setTimeout(() => loadHistory(), 220);
      };
    }
    if (praSelAll) {
      praSelAll.onchange = () => {
        if (praSelAll.checked) historyItems.forEach((it) => it.retro_id && selectedRetroIds.add(it.retro_id));
        else selectedRetroIds.clear();
        loadHistory();
      };
    }
    if (praBatchDel) {
      praBatchDel.onclick = async () => {
        const ids = Array.from(selectedRetroIds);
        if (!ids.length) return;
        const ok = await uiCtx.confirmDialog({
          title: "批量移除复盘历史",
          message: `确定移除选中的 ${ids.length} 条复盘历史记录？`,
          confirmText: "移除",
          dangerLevel: "medium",
        });
        if (!ok) return;
        try {
          await uiCtx.api.post("history/batch", { action: "delete", retro_ids: ids });
          selectedRetroIds.clear();
          uiCtx.showToast(`已移除 ${ids.length} 条记录`, "success");
          await loadHistory();
        } catch (err) {
          uiCtx.showToast(err.message || "批量移除失败", "error");
        }
      };
    }

    async function loadProjects() {
      try {
        const res = await uiCtx.api.get("projects");
        projects = res.items || [];
        if (!projects.length) {
          selectEl.innerHTML = `<option value="">暂无项目</option>`;
          emptyEl.classList.remove("hidden");
          workspaceEl.classList.add("hidden");
          return;
        }
        emptyEl.classList.add("hidden");
        selectEl.innerHTML = projects
          .map((p) => {
            const c = p.counts || {};
            const label = `${p.name} [${p.status}] (里程碑${c.milestones ?? 0} · 任务${c.tasks ?? 0} · 问题${c.problems ?? 0} · 记录${c.records ?? 0})`;
            return `<option value="${esc(p.id)}">${esc(label)}</option>`;
          })
          .join("");

        if (initialProjectId && !projects.some(p => p.id === initialProjectId)) {
          selectEl.add(new Option("原项目不可用，请重新选择", ""), 0);
          selectEl.value = "";
          await loadPreview("");
          return;
        }
        const chosen = initialProjectId || projects[0].id;
        selectEl.value = chosen;
        await loadPreview(chosen);
      } catch (err) {
        uiCtx.showToast(err.message || "获取项目列表失败", "error");
      }
    }

    selectEl.onchange = () => loadPreview(selectEl.value);
    container.querySelector("#pra-reload-btn").onclick = () => loadPreview(selectEl.value);

    container.querySelector("#pra-reset-draft-btn").onclick = () => {
      if (!currentBundle) return;
      editorEl.value = currentBundle.markdown || "";
      bannerEl.classList.add("hidden");
      setEditorMode("edit");
      uiCtx.showToast("已恢复本地确定性聚合草稿", "info");
    };

    container.querySelector("#pra-ai-btn").onclick = async () => {
      const pid = selectEl.value;
      if (!pid) return uiCtx.showToast("请先选择一个项目", "warning");
      const version = revision;
      if (currentBundle?.project?.id !== pid || aiButton.disabled) return;
      const btn = aiButton;
      btn.disabled = true;
      btn.textContent = "⏳ AI 提炼中…";
      try {
        const res = await uiCtx.api.post("generate", { project_id: pid, use_ai: true });
        if (!valid(pid, version)) return;
        editorEl.value = res.markdown || editorEl.value;
        bannerEl.classList.remove("hidden");
        bannerEl.textContent = res.ai_message || (res.ai_used ? "AI 复盘结论已融入白皮书" : "已降级为本地规则生成");
        setEditorMode("edit");
        uiCtx.showToast(res.ai_used ? "AI 复盘结论已生成" : "已完成本地降级生成", res.ai_used ? "success" : "info");
      } catch (err) {
        uiCtx.showToast(err.message || "生成复盘结论失败", "error");
      } finally {
        if (valid(pid, version)) {
          btn.disabled = false;
          btn.textContent = "✨ AI 提炼复盘结论";
        }
      }
    };

    container.querySelector("#pra-save-btn").onclick = async () => {
      const pid = selectEl.value;
      const title = titleInput.value.trim();
      const content = editorEl.value.trim();
      if (!pid) return uiCtx.showToast("请先选择项目", "warning");
      if (!title || !content) return uiCtx.showToast("标题和正文内容不能为空", "warning");

      const tags = tagsInput.value
        .split(/[,，]/)
        .map((t) => t.trim())
        .filter(Boolean);

      const version = revision;
      const btn = saveButton;
      if (btn.disabled || currentBundle?.project?.id !== pid) return;
      const payload = { project_id: pid, target: targetSelect.value, title, content, tags };
      const key = JSON.stringify(payload);
      if (pending?.key !== key) {
        const bytes = crypto.getRandomValues(new Uint8Array(16));
        pending = { key, id: Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("") };
      }
      btn.disabled = true;
      btn.textContent = "保存中…";
      try {
        const saved = await uiCtx.api.post("save", { ...payload, request_id: pending.id });
        if (!valid(pid, version)) return;
        await uiCtx.refreshLookups().catch(() => uiCtx.showToast("已保存，列表刷新失败", "warning"));
        uiCtx.showToast("《项目复盘白皮书》已保存并建立索引", "success");
        await loadHistory();
        if (valid(pid, version) && saved.href) {
          window.location.hash = saved.href;
        }
      } catch (err) {
        uiCtx.showToast(err.message || "保存复盘白皮书失败", "error");
      } finally {
        if (valid(pid, version)) {
          btn.disabled = false;
          btn.textContent = "💾 保存复盘白皮书";
        }
      }
    };

    await Promise.all([loadProjects(), loadHistory()]);
  }

  uiCtx.registerRoute("project-retro-aggregator", {
    label: "项目复盘",
    icon: "📘",
    render: renderRetroPage,
  });

  uiCtx.registerEntityAction("project", {
    id: "open-project-retro",
    label: "📘 复盘白皮书",
    title: "聚合该项目全周期进展生成复盘白皮书",
    onClick: (proj) => {
      window.location.hash = `#/project-retro-aggregator?project_id=${encodeURIComponent(proj.id)}`;
    },
  });

  uiCtx.registerDashboardWidget({
    id: "project-retro-list",
    title: "📘 项目复盘白皮书",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">加载中…</div>`;
      try {
        const res = await uiCtx.api.get("projects");
        const items = (res.items || []).slice(0, 2);
        const listHtml = items.length
          ? items
              .map(
                (p) => `<div style="font-size:12px;padding:3px 0;border-bottom:1px solid var(--color-border)">
                  <a href="#/project-retro-aggregator?project_id=${encodeURIComponent(p.id)}"><strong>${uiCtx.escapeHtml(p.name || "")}</strong></a>
                  <span class="badge">${uiCtx.escapeHtml(p.status || "")}</span>
                </div>`
              )
              .join("")
          : `<div style="font-size:12px;color:var(--color-text-muted)">暂无可复盘项目</div>`;
        el.innerHTML = `
          <div style="font-size:13px;margin-bottom:8px">可生成白皮书项目：<strong>${res.total || 0}</strong></div>
          ${listHtml}
          <div style="margin-top:10px"><a href="#/project-retro-aggregator" class="btn btn-sm btn-primary">进入项目复盘 →</a></div>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      }
    },
  });
}
