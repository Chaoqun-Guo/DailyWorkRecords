export function register(uiCtx) {
  const esc = uiCtx.escapeHtml;

  function severityBadgeClass(sev) {
    if (sev === "critical") return "badge-critical";
    if (sev === "high") return "badge-high";
    if (sev === "medium") return "badge-warning";
    return "badge";
  }

  function statusBadgeClass(status) {
    if (status === "resolved") return "badge-success";
    if (status === "investigating") return "badge-warning";
    return "badge-danger";
  }

  async function renderMinerPage(container) {
    let clusters = [];
    let filterKw = "";
    const selectedClusterKeys = new Set();

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🧠 高频问题模式挖掘</h1>
          <div class="ppm-subtitle">自动扫描历史故障记录中的技术关键词与共性模式，生成可复用《排查 SOP 与防呆清单》并沉淀为长期记忆</div>
        </div>
        <span class="badge badge-primary">插件扩展</span>
      </div>

      <div class="card ppm-control-card">
        <div class="ppm-controls">
          <div class="ppm-control-group">
            <label class="form-label" for="ppm-min-size">最小聚类问题数阈值</label>
            <select id="ppm-min-size" class="select ppm-min-select">
              <option value="1">≥ 1 条（全部高频词）</option>
              <option value="2" selected>≥ 2 条（默认推荐）</option>
              <option value="3">≥ 3 条</option>
              <option value="4">≥ 4 条</option>
              <option value="5">≥ 5 条</option>
            </select>
          </div>

          <label class="ppm-check-label">
            <input type="checkbox" id="ppm-group-proj" />
            同时按关联项目聚合
          </label>

          <label class="ppm-check-label">
            <input type="checkbox" id="ppm-use-ai" checked />
            生成 SOP 时启用 LLM 归纳（未配置时自动降级本地聚合）
          </label>

          <input id="ppm-filter-q" type="search" class="input" placeholder="按关键词、问题标题或项目筛选…" style="flex:1;min-width:170px" />

          <button class="btn btn-sm hidden" id="ppm-batch-sop-btn">📋 合并生成 SOP (<span id="ppm-sel-count">0</span>)</button>
          <button class="btn btn-primary btn-sm" id="ppm-scan-btn">🔍 开始扫描聚类</button>
        </div>

        <div class="ppm-summary-bar" id="ppm-summary-bar">准备扫描问题库…</div>
      </div>

      <div id="ppm-clusters-empty" class="card empty-state hidden">
        <div style="font-size:28px;margin-bottom:8px">🔎</div>
        <div style="font-weight:600;margin-bottom:4px" id="ppm-empty-title">暂未发现满足阈值的高频问题模式</div>
        <div style="font-size:13px;color:var(--color-text-secondary)">可以尝试将最小聚类阈值调低为 1，或在「问题记录」中沉淀更多故障现场数据后重新扫描。</div>
      </div>

      <div class="ppm-clusters-grid" id="ppm-clusters-grid"></div>

      <div class="card ppm-sop-card hidden" id="ppm-sop-card">
        <div class="ppm-sop-header">
          <h3 class="card-title" style="margin:0">📋 《排查 SOP 与防呆清单》编辑与沉淀</h3>
          <span class="badge badge-primary" id="ppm-sop-source-badge">长期记忆</span>
        </div>

        <div class="ppm-banner hidden" id="ppm-ai-banner"></div>

        <div class="ppm-sop-meta">
          <div class="form-group" style="margin:0">
            <label class="form-label" for="ppm-sop-title">SOP 标题 *</label>
            <input id="ppm-sop-title" class="input" placeholder="《关键词》排查 SOP 与防呆清单" />
          </div>
          <div class="form-group" style="margin:0">
            <label class="form-label" for="ppm-sop-project">关联项目（可选）</label>
            <select id="ppm-sop-project" class="select">
              <option value="">不关联特定项目</option>
              ${(uiCtx.store.projects || [])
                .map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`)
                .join("")}
            </select>
          </div>
          <div class="form-group" style="margin:0">
            <label class="form-label" for="ppm-sop-tags">标签（逗号分隔）</label>
            <input id="ppm-sop-tags" class="input" placeholder="SOP, 防呆清单" />
          </div>
        </div>

        <div class="ppm-mode-tabs">
          <button class="btn btn-sm btn-primary" id="ppm-tab-edit">✏️ Markdown 编辑</button>
          <button class="btn btn-sm" id="ppm-tab-preview">👁️ 渲染预览</button>
        </div>

        <div id="ppm-edit-pane">
          <textarea id="ppm-sop-content" class="textarea ppm-textarea" rows="16" placeholder="SOP Markdown 内容…"></textarea>
        </div>
        <div id="ppm-preview-pane" class="ppm-md-preview markdown-body hidden"></div>

        <div class="ppm-sop-footer">
          <button class="btn" id="ppm-close-sop">收起编辑器</button>
          <button class="btn btn-primary" id="ppm-save-sop-btn">💾 沉淀到知识库（长期记忆）</button>
        </div>
      </div>
    `;

    const minSizeSel = container.querySelector("#ppm-min-size");
    const groupProjChk = container.querySelector("#ppm-group-proj");
    const useAiChk = container.querySelector("#ppm-use-ai");
    const filterQEl = container.querySelector("#ppm-filter-q");
    const batchSopBtn = container.querySelector("#ppm-batch-sop-btn");
    const selCountEl = container.querySelector("#ppm-sel-count");
    const scanBtn = container.querySelector("#ppm-scan-btn");
    const summaryBar = container.querySelector("#ppm-summary-bar");
    const emptyEl = container.querySelector("#ppm-clusters-empty");
    const emptyTitleEl = container.querySelector("#ppm-empty-title");
    const gridEl = container.querySelector("#ppm-clusters-grid");
    const sopCard = container.querySelector("#ppm-sop-card");
    const aiBanner = container.querySelector("#ppm-ai-banner");
    const sopTitleInput = container.querySelector("#ppm-sop-title");
    const sopProjectSel = container.querySelector("#ppm-sop-project");
    const sopTagsInput = container.querySelector("#ppm-sop-tags");
    const sopContentInput = container.querySelector("#ppm-sop-content");
    const sopSourceBadge = container.querySelector("#ppm-sop-source-badge");
    const editPane = container.querySelector("#ppm-edit-pane");
    const previewPane = container.querySelector("#ppm-preview-pane");
    const tabEditBtn = container.querySelector("#ppm-tab-edit");
    const tabPreviewBtn = container.querySelector("#ppm-tab-preview");

    function setEditorMode(mode) {
      const isEdit = mode === "edit";
      tabEditBtn.classList.toggle("btn-primary", isEdit);
      tabPreviewBtn.classList.toggle("btn-primary", !isEdit);
      editPane.classList.toggle("hidden", !isEdit);
      previewPane.classList.toggle("hidden", isEdit);
      if (!isEdit) {
        previewPane.innerHTML = uiCtx.renderSafeMarkdown(sopContentInput.value || "");
      }
    }

    tabEditBtn.onclick = () => setEditorMode("edit");
    tabPreviewBtn.onclick = () => setEditorMode("preview");

    function updateBatchBar(visibleClusters) {
      const visibleKeys = new Set(visibleClusters.map((c) => c.cluster_key));
      for (const k of Array.from(selectedClusterKeys)) {
        if (!visibleKeys.has(k)) selectedClusterKeys.delete(k);
      }
      const n = selectedClusterKeys.size;
      if (selCountEl) selCountEl.textContent = String(n);
      if (batchSopBtn) batchSopBtn.classList.toggle("hidden", n === 0);
    }

    function renderClustersList() {
      const kw = filterKw.trim().toLowerCase();
      const visibleClusters = kw
        ? clusters.filter(
            (c) =>
              (c.keyword || "").toLowerCase().includes(kw) ||
              (c.project_names || []).some((pn) => String(pn).toLowerCase().includes(kw)) ||
              (c.problems || []).some((p) => String(p.title || "").toLowerCase().includes(kw))
          )
        : clusters;
      updateBatchBar(visibleClusters);

      if (!visibleClusters.length) {
        gridEl.innerHTML = "";
        emptyEl.classList.remove("hidden");
        emptyTitleEl.textContent = kw
          ? "当前关键词筛选下暂无匹配模式"
          : clusters.length
            ? "暂未发现高频重复问题模式"
            : emptyTitleEl.textContent;
        return;
      }

      emptyEl.classList.add("hidden");
      gridEl.innerHTML = visibleClusters
        .map(
          (c, idx) => `
          <div class="card ppm-cluster-card">
            <div class="ppm-cluster-head">
              <div class="ppm-cluster-title-wrap">
                <input type="checkbox" class="ppm-cluster-cb" data-ckey="${esc(c.cluster_key)}" ${selectedClusterKeys.has(c.cluster_key) ? "checked" : ""} />
                <span class="ppm-keyword-chip"># ${esc(c.keyword)}</span>
                <span class="badge ${severityBadgeClass(c.max_severity)}">最高 ${esc(c.max_severity)}</span>
              </div>
              <span class="badge badge-primary">出现 ${esc(c.count)} 次</span>
            </div>

            <div class="ppm-metrics-row">
              <span>已解决 ${esc(c.resolved_count)} / ${esc(c.count)}</span>
              <span>解决率 <strong>${esc(c.resolution_rate)}%</strong></span>
            </div>
            <div class="progress-bar" style="margin:6px 0 10px">
              <div class="progress-fill" style="width:${Math.min(100, Math.max(0, Number(c.resolution_rate) || 0))}%"></div>
            </div>

            ${
              (c.project_names || []).length
                ? `<div class="ppm-proj-line">涉及项目：${c.project_names.map((pn) => esc(pn)).join("、")}</div>`
                : ""
            }

            <div class="ppm-pills-wrap">
              ${(c.problems || [])
                .map(
                  (p) => `
                  <a href="#/problems/${esc(p.id)}" class="ppm-problem-pill" title="${esc(p.title)}">
                    <span class="badge ${statusBadgeClass(p.status)}">${esc(p.status)}</span>
                    <span class="ppm-pill-text">${esc(p.title)}</span>
                  </a>`
                )
                .join("")}
            </div>

            <div class="ppm-card-footer">
              <button class="btn btn-sm btn-primary" data-draft-ckey="${esc(c.cluster_key)}">📋 生成排查 SOP</button>
            </div>
          </div>`
        )
        .join("");

      gridEl.querySelectorAll(".ppm-cluster-cb").forEach((cb) => {
        cb.onchange = () => {
          if (cb.checked) selectedClusterKeys.add(cb.dataset.ckey);
          else selectedClusterKeys.delete(cb.dataset.ckey);
          updateBatchBar(visibleClusters);
        };
      });

      gridEl.querySelectorAll("[data-draft-ckey]").forEach((btn) => {
        btn.onclick = async () => {
          const cluster = clusters.find((x) => x.cluster_key === btn.dataset.draftCkey);
          if (!cluster) return;
          const origText = btn.textContent;
          btn.disabled = true;
          btn.textContent = "⏳ 归纳 SOP 中…";
          try {
            const problemIds = (cluster.problems || []).map((p) => p.id);
            const res = await uiCtx.api.post("draft-sop", {
              cluster_key: cluster.cluster_key,
              keyword: cluster.keyword,
              problem_ids: problemIds,
              use_ai: useAiChk.checked,
            });
            sopCard.classList.remove("hidden");
            sopSourceBadge.textContent = `基于 ${res.problem_count || problemIds.length} 条问题`;
            sopTitleInput.value = res.title || "";
            sopProjectSel.value = res.project_id || "";
            sopTagsInput.value = (res.tags || []).join(", ");
            sopContentInput.value = res.markdown || "";
            aiBanner.classList.remove("hidden");
            aiBanner.textContent = res.ai_message || (res.ai_used ? "AI 已生成 SOP" : "本地聚合 SOP 已生成");
            setEditorMode("edit");
            sopCard.scrollIntoView({ behavior: "smooth", block: "start" });
            uiCtx.showToast("排查 SOP 草稿已生成，请审阅后沉淀", "success");
          } catch (err) {
            uiCtx.showToast(err.message || "生成排查 SOP 失败", "error");
          } finally {
            if (btn.isConnected) {
              btn.disabled = false;
              btn.textContent = origText;
            }
          }
        };
      });
    }

    function renderClusters(data) {
      clusters = data.clusters || [];
      const totalProblems = Number(data.total_problems || 0);
      const minSize = Number(data.min_size || 2);
      summaryBar.textContent = `已扫描 ${totalProblems} 条非删除问题记录 · 阈值 ≥ ${minSize} · 命中 ${clusters.length} 个高频模式`;

      if (minSizeSel.querySelector(`option[value="${minSize}"]`)) {
        minSizeSel.value = String(minSize);
      }

      if (!clusters.length) {
        gridEl.innerHTML = "";
        emptyEl.classList.remove("hidden");
        emptyTitleEl.textContent =
          totalProblems <= 1
            ? `当前共有 ${totalProblems} 条问题记录，暂不足以形成高频模式`
            : `在阈值 ≥ ${minSize} 下暂未发现高频重复问题模式`;
        return;
      }
      renderClustersList();
    }

    if (filterQEl) {
      filterQEl.oninput = () => {
        filterKw = filterQEl.value || "";
        if (clusters.length) renderClustersList();
      };
    }

    if (batchSopBtn) {
      batchSopBtn.onclick = async () => {
        const chosen = clusters.filter((c) => selectedClusterKeys.has(c.cluster_key));
        if (!chosen.length) return;
        const problemIds = Array.from(
          new Set(chosen.flatMap((c) => (c.problems || []).map((p) => p.id)).filter(Boolean))
        );
        const keywords = chosen.map((c) => c.keyword).filter(Boolean).slice(0, 4).join(" / ");
        batchSopBtn.disabled = true;
        try {
          const res = await uiCtx.api.post("draft-sop", {
            cluster_key: `batch:${chosen.length}`,
            keyword: keywords || "多模式聚合",
            problem_ids: problemIds,
            use_ai: useAiChk.checked,
          });
          sopCard.classList.remove("hidden");
          sopSourceBadge.textContent = `合并 ${chosen.length} 组 / ${res.problem_count || problemIds.length} 条问题`;
          sopTitleInput.value = res.title || "";
          sopProjectSel.value = res.project_id || "";
          sopTagsInput.value = (res.tags || []).join(", ");
          sopContentInput.value = res.markdown || "";
          aiBanner.classList.remove("hidden");
          aiBanner.textContent = res.ai_message || (res.ai_used ? "AI 已合并生成 SOP" : "本地聚合 SOP 已生成");
          setEditorMode("edit");
          sopCard.scrollIntoView({ behavior: "smooth", block: "start" });
          uiCtx.showToast(`已合并 ${chosen.length} 组高频模式生成 SOP 草稿`, "success");
        } catch (err) {
          uiCtx.showToast(err.message || "合并生成 SOP 失败", "error");
        } finally {
          if (batchSopBtn.isConnected) batchSopBtn.disabled = false;
        }
      };
    }

    async function runScan(useExplicitMinSize = true) {
      scanBtn.disabled = true;
      scanBtn.textContent = "⏳ 扫描聚类中…";
      try {
        const params = new URLSearchParams();
        if (useExplicitMinSize) {
          params.set("min_size", minSizeSel.value);
        }
        if (groupProjChk.checked) {
          params.set("group_by_project", "true");
        }
        const qs = params.toString();
        const data = await uiCtx.api.get(qs ? `clusters?${qs}` : "clusters");
        renderClusters(data);
      } catch (err) {
        summaryBar.textContent = `扫描失败: ${err.message || "未知错误"}`;
        uiCtx.showToast(err.message || "扫描聚类失败", "error");
      } finally {
        if (scanBtn.isConnected) {
          scanBtn.disabled = false;
          scanBtn.textContent = "🔍 开始扫描聚类";
        }
      }
    }

    scanBtn.onclick = () => runScan(true);
    minSizeSel.onchange = () => runScan(true);
    groupProjChk.onchange = () => runScan(true);

    container.querySelector("#ppm-close-sop").onclick = () => {
      sopCard.classList.add("hidden");
    };

    container.querySelector("#ppm-save-sop-btn").onclick = async () => {
      const title = sopTitleInput.value.trim();
      const content = sopContentInput.value.trim();
      if (!title || !content) {
        return uiCtx.showToast("SOP 标题和正文不能为空", "warning");
      }
      const tags = sopTagsInput.value
        .split(/[,，]/)
        .map((t) => t.trim())
        .filter(Boolean);

      const saveBtn = container.querySelector("#ppm-save-sop-btn");
      saveBtn.disabled = true;
      saveBtn.textContent = "沉淀中…";
      try {
        const saved = await uiCtx.api.post("save-sop", {
          title,
          content,
          tags,
          project_id: sopProjectSel.value || null,
        });
        await uiCtx.refreshLookups();
        uiCtx.showToast("排查 SOP 已沉淀至知识库（长期记忆）", "success");
        if (saved.href) {
          window.location.hash = saved.href;
        }
      } catch (err) {
        uiCtx.showToast(err.message || "保存 SOP 失败", "error");
      } finally {
        if (saveBtn.isConnected) {
          saveBtn.disabled = false;
          saveBtn.textContent = "💾 沉淀到知识库（长期记忆）";
        }
      }
    };

    await runScan(false);
  }

  uiCtx.registerRoute("problem-pattern-miner", {
    label: "问题模式挖掘",
    icon: "🧠",
    render: renderMinerPage,
  });

  uiCtx.registerEntityAction("problem", {
    id: "mine-problem-sop",
    label: "🧠 挖 SOP",
    title: "扫描历史同类故障聚类并生成排查 SOP",
    onClick: () => {
      window.location.hash = "#/problem-pattern-miner";
    },
  });

  uiCtx.registerDashboardWidget({
    id: "problem-pattern-clusters",
    title: "🧠 问题模式挖掘",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">加载中…</div>`;
      try {
        const res = await uiCtx.api.get("clusters");
        const clusters = res.clusters || [];
        const topHtml = clusters.slice(0, 2)
          .map(
            (c) => `<div style="font-size:12px;padding:3px 0;border-bottom:1px solid var(--color-border)">
              <strong>${uiCtx.escapeHtml(c.label || c.keyword || "故障簇")}</strong>
              <span class="badge">${c.count || (c.problems || []).length} 个问题</span>
            </div>`
          )
          .join("");
        el.innerHTML = `
          <div style="display:flex;gap:12px;font-size:12px;margin-bottom:8px">
            <span>纳入分析问题 <strong>${res.total_problems || 0}</strong></span>
            <span>高频模式簇 <strong>${clusters.length}</strong></span>
          </div>
          ${topHtml || `<div style="font-size:12px;color:var(--color-text-muted)">暂无明显重复故障聚类</div>`}
          <div style="margin-top:10px"><a href="#/problem-pattern-miner" class="btn btn-sm btn-primary">沉淀排查 SOP →</a></div>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      }
    },
  });
}
