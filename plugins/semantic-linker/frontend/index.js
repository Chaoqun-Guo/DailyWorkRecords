export function register(uiCtx) {
  const TYPE_LABELS = {
    record: "工作记录",
    knowledge: "知识库",
    problem: "问题追踪",
  };

  function scoreClass(score) {
    if (score >= 60) return "sl-score-high";
    if (score >= 35) return "sl-score-mid";
    return "sl-score-low";
  }

  async function renderSemanticLinker(container, { query } = {}) {
    const focusId = query?.get("focus_id") || "";
    const cfg = uiCtx.plugin?.config || {};
    let minScore = Math.max(5, Math.min(95, Number(cfg.min_score ?? 18) || 18));
    const maxResultsRaw = cfg.max_results === undefined || cfg.max_results === null ? 30 : Number(cfg.max_results);
    const maxResults = Number.isFinite(maxResultsRaw) && maxResultsRaw >= 0 ? Math.floor(maxResultsRaw) : 30;
    let lastData = null;

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🔗 隐含语义关联推荐</h1>
          <div class="sl-subtitle">扫描工作记录、知识文档与问题排查之间的语义相似度与共享标签，发现尚未建立 [[双链]] 的潜在关联</div>
        </div>
        <span class="badge badge-primary">聚合分析插件</span>
      </div>

      <div class="card sl-toolbar-card">
        <div class="sl-controls">
          <div class="sl-slider-wrap">
            <label class="form-label" for="sl-min-score" style="margin-bottom:4px">
              最低相似度阈值：<strong id="sl-score-val">${minScore}%</strong>
            </label>
            <input id="sl-min-score" type="range" min="5" max="95" step="1" value="${minScore}" class="sl-range" />
          </div>
          <div class="sl-actions">
            <input id="sl-filter-q" type="search" class="input" placeholder="按标题、标签或关键词筛选…" style="width:200px;max-width:100%" />
            <label style="font-size:12px;display:flex;align-items:center;gap:4px;cursor:pointer">
              <input type="checkbox" id="sl-sel-all" /> 全选可建链
            </label>
            <button type="button" class="btn btn-sm btn-primary hidden" id="sl-batch-apply-btn">🔗 批量写入 (<span id="sl-sel-count">0</span>)</button>
            <button class="btn btn-primary" id="sl-scan-btn">🔍 扫描隐含关联</button>
          </div>
        </div>
        <div id="sl-summary" class="sl-summary hidden"></div>
      </div>

      <div id="sl-results"></div>
    `;

    const rangeEl = container.querySelector("#sl-min-score");
    const scoreValEl = container.querySelector("#sl-score-val");
    const filterQEl = container.querySelector("#sl-filter-q");
    const selAllEl = container.querySelector("#sl-sel-all");
    const batchApplyBtn = container.querySelector("#sl-batch-apply-btn");
    const selCountEl = container.querySelector("#sl-sel-count");
    const scanBtn = container.querySelector("#sl-scan-btn");
    const summaryEl = container.querySelector("#sl-summary");
    const resultsEl = container.querySelector("#sl-results");
    const selectedPairKeys = new Set();

    function pairKey(item) {
      return `${item.source_type}:${item.source_id}::${item.target_title}`;
    }

    function updateBatchBar() {
      const actionable = (lastData?.items || []).filter((it) => it.can_apply);
      const validKeys = new Set(actionable.map(pairKey));
      for (const k of Array.from(selectedPairKeys)) {
        if (!validKeys.has(k)) selectedPairKeys.delete(k);
      }
      const n = selectedPairKeys.size;
      if (selCountEl) selCountEl.textContent = String(n);
      if (batchApplyBtn) batchApplyBtn.classList.toggle("hidden", n === 0);
      if (selAllEl) selAllEl.checked = actionable.length > 0 && actionable.every((it) => selectedPairKeys.has(pairKey(it)));
    }

    rangeEl.oninput = () => {
      minScore = Number(rangeEl.value) || 18;
      scoreValEl.textContent = `${minScore}%`;
    };

    function renderList(data) {
      lastData = data;
      updateBatchBar();
      const items = data?.items || [];
      summaryEl.classList.remove("hidden");
      summaryEl.innerHTML = `
        <span>已分析文档：<strong>${Number(data.total_docs || 0)}</strong> 篇</span>
        <span>·</span>
        <span>命中候选关联：<strong>${Number(data.candidate_count || 0)}</strong> 条${
          data.candidate_count > items.length ? `（展示前 ${items.length} 条）` : ""
        }</span>
      `;

      if (!data.total_docs || data.total_docs < 2) {
        resultsEl.innerHTML = `
          <div class="card sl-empty">
            <div class="sl-empty-icon">📭</div>
            <div class="sl-empty-title">文档数量不足，暂无法计算关联</div>
            <div class="sl-empty-desc">系统内至少需要 2 篇有效的工作记录、知识文档或问题记录。</div>
          </div>
        `;
        return;
      }

      if (!items.length) {
        resultsEl.innerHTML = `
          <div class="card sl-empty">
            <div class="sl-empty-icon">✨</div>
            <div class="sl-empty-title">当前阈值（${minScore}%）下未发现未关联的隐含语义对</div>
            <div class="sl-empty-desc">可以尝试调低相似度阈值后重新扫描，或说明已有文档均已建立充分的双链！</div>
          </div>
        `;
        return;
      }

      resultsEl.innerHTML = `
        <div class="sl-grid">
          ${items
            .map((item, idx) => {
              const targetDisplay = item.target_title || item.target_display_title || "(无标题)";
              const termsHtml = (item.shared_terms || [])
                .map((t) => `<span class="sl-chip">${uiCtx.escapeHtml(t)}</span>`)
                .join("");
              const tagsHtml = (item.shared_tags || [])
                .map((t) => `<span class="badge badge-primary">#${uiCtx.escapeHtml(t)}</span>`)
                .join("");

              return `
                <div class="card sl-card" data-sl-idx="${idx}">
                  <div class="sl-card-top">
                    <div style="display:flex;align-items:center;gap:6px">
                      ${
                        item.can_apply
                          ? `<input type="checkbox" class="sl-cand-cb" data-key="${uiCtx.escapeHtml(pairKey(item))}" ${selectedPairKeys.has(pairKey(item)) ? "checked" : ""} />`
                          : ""
                      }
                      <span class="sl-score-badge ${scoreClass(item.score_pct)}">相似度 ${Number(item.score_pct)}%</span>
                    </div>
                    <div class="sl-card-action">
                      ${
                        item.can_apply
                          ? `<button class="btn btn-sm btn-primary" data-apply-idx="${idx}">🔗 一键写入 [[双链]]</button>`
                          : `<span class="badge" title="仅支持向有标题的目标写入到记录或知识文档">仅浏览</span>`
                      }
                    </div>
                  </div>

                  <div class="sl-pair">
                    <div class="sl-node">
                      <span class="badge">${uiCtx.escapeHtml(TYPE_LABELS[item.source_type] || item.source_type)}</span>
                      <a class="sl-node-link" href="${uiCtx.escapeHtml(item.source_href || "#/dashboard")}">${uiCtx.escapeHtml(item.source_title)}</a>
                    </div>
                    <div class="sl-arrow" aria-hidden="true">→</div>
                    <div class="sl-node">
                      <span class="badge">${uiCtx.escapeHtml(TYPE_LABELS[item.target_type] || item.target_type)}</span>
                      <a class="sl-node-link" href="${uiCtx.escapeHtml(item.target_href || "#/dashboard")}">${uiCtx.escapeHtml(targetDisplay)}</a>
                    </div>
                  </div>

                  <div class="sl-meta">
                    ${
                      tagsHtml
                        ? `<div class="sl-meta-row"><span class="sl-meta-label">共享标签</span><div class="sl-chips">${tagsHtml}</div></div>`
                        : ""
                    }
                    ${
                      termsHtml
                        ? `<div class="sl-meta-row"><span class="sl-meta-label">语义关键词</span><div class="sl-chips">${termsHtml}</div></div>`
                        : ""
                    }
                  </div>
                </div>
              `;
            })
            .join("")}
        </div>
      `;

      resultsEl.querySelectorAll(".sl-cand-cb").forEach((cb) => {
        cb.onchange = () => {
          if (cb.checked) selectedPairKeys.add(cb.dataset.key);
          else selectedPairKeys.delete(cb.dataset.key);
          updateBatchBar();
        };
      });

      resultsEl.querySelectorAll("[data-apply-idx]").forEach((btn) => {
        btn.onclick = async () => {
          const idx = Number(btn.dataset.applyIdx);
          const item = lastData?.items?.[idx];
          if (!item || !item.can_apply) return;

          btn.disabled = true;
          btn.textContent = "写入中…";
          try {
            const res = await uiCtx.api.post("apply-link", {
              source_type: item.source_type,
              source_id: item.source_id,
              target_title: item.target_title,
            });
            uiCtx.showToast(
              res.already_linked ? "该文档已存在此双向链接" : `已将 [[${item.target_title}]] 写入关联文档`,
              "success"
            );
            if (typeof uiCtx.refreshLookups === "function") {
              await uiCtx.refreshLookups();
            }
            const cardEl = resultsEl.querySelector(`[data-sl-idx="${idx}"]`);
            if (cardEl) {
              cardEl.classList.add("sl-card-applied");
              const actBox = cardEl.querySelector(".sl-card-action");
              if (actBox) {
                actBox.innerHTML = `<span class="badge badge-success">✓ 已写入双链</span>`;
              }
            }
          } catch (err) {
            uiCtx.showToast(err.message || "写入双链失败", "error");
            if (btn.isConnected) {
              btn.disabled = false;
              btn.textContent = "🔗 一键写入 [[双链]]";
            }
          }
        };
      });
    }

    async function runScan() {
      scanBtn.disabled = true;
      scanBtn.textContent = "扫描中…";
      resultsEl.innerHTML = `<div class="card sl-empty"><div class="sl-empty-desc">正在计算文档语义向量与标签交集…</div></div>`;
      try {
        const q = (filterQEl?.value || "").trim();
        const data = await uiCtx.api.get(
          `suggestions?min_score=${encodeURIComponent(minScore)}&limit=${encodeURIComponent(maxResults)}${q ? `&q=${encodeURIComponent(q)}` : ""}`
        );
        if (focusId && Array.isArray(data.items)) {
          data.items.sort((a, b) => {
            const am = a.source_id === focusId || a.target_id === focusId ? 1 : 0;
            const bm = b.source_id === focusId || b.target_id === focusId ? 1 : 0;
            return bm - am || (b.score_pct || 0) - (a.score_pct || 0);
          });
        }
        renderList(data);
      } catch (err) {
        resultsEl.innerHTML = `<div class="card sl-empty"><div style="color:var(--color-danger)">${uiCtx.escapeHtml(err.message || "扫描失败")}</div></div>`;
        uiCtx.showToast(err.message || "扫描隐含关联失败", "error");
      } finally {
        if (scanBtn.isConnected) {
          scanBtn.disabled = false;
          scanBtn.textContent = "🔍 扫描隐含关联";
        }
      }
    }

    if (filterQEl) {
      let slTimer = null;
      filterQEl.oninput = () => {
        clearTimeout(slTimer);
        slTimer = setTimeout(() => runScan(), 250);
      };
    }
    if (selAllEl) {
      selAllEl.onchange = () => {
        const actionable = (lastData?.items || []).filter((it) => it.can_apply);
        if (selAllEl.checked) actionable.forEach((it) => selectedPairKeys.add(pairKey(it)));
        else selectedPairKeys.clear();
        if (lastData) renderList(lastData);
      };
    }
    if (batchApplyBtn) {
      batchApplyBtn.onclick = async () => {
        const actionable = (lastData?.items || []).filter((it) => it.can_apply && selectedPairKeys.has(pairKey(it)));
        if (!actionable.length) return;
        batchApplyBtn.disabled = true;
        try {
          const res = await uiCtx.api.post("apply-links-batch", {
            items: actionable.map((it) => ({
              source_type: it.source_type,
              source_id: it.source_id,
              target_title: it.target_title,
            })),
          });
          selectedPairKeys.clear();
          uiCtx.showToast(`已批量写入 ${Number(res.applied_count || 0)} 条双链`, "success");
          if (typeof uiCtx.refreshLookups === "function") {
            await uiCtx.refreshLookups();
          }
          await runScan();
        } catch (err) {
          uiCtx.showToast(err.message || "批量写入双链失败", "error");
        } finally {
          if (batchApplyBtn.isConnected) batchApplyBtn.disabled = false;
        }
      };
    }

    scanBtn.onclick = runScan;
    await runScan();
  }

  uiCtx.registerRoute("semantic-linker", {
    label: "隐含关联",
    icon: "🔗",
    render: renderSemanticLinker,
  });

  uiCtx.registerEntityAction("record", {
    id: "find-semantic-links",
    label: "🔗 找关联",
    title: "分析与当前工作记录相似但尚未双链的文档",
    onClick: (rec) => {
      window.location.hash = `#/semantic-linker?focus_id=${encodeURIComponent(rec.id)}`;
    },
  });

  uiCtx.registerEntityAction("knowledge", {
    id: "find-semantic-links",
    label: "🔗 找关联",
    title: "分析与当前知识文档相似但尚未双链的文档",
    onClick: (art) => {
      window.location.hash = `#/semantic-linker?focus_id=${encodeURIComponent(art.id)}`;
    },
  });

  uiCtx.registerDashboardWidget({
    id: "semantic-linker-candidates",
    title: "🔗 隐含知识关联",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">加载中…</div>`;
      try {
        const res = await uiCtx.api.get("suggestions");
        const items = (res.items || []).slice(0, 2);
        const listHtml = items.length
          ? items
              .map(
                (it) => `<div style="font-size:12px;padding:3px 0;border-bottom:1px solid var(--color-border)">
                  <strong>${uiCtx.escapeHtml(it.source_title || "")}</strong> ↔ <strong>${uiCtx.escapeHtml(it.target_title || "")}</strong>
                </div>`
              )
              .join("")
          : `<div style="font-size:12px;color:var(--color-text-muted)">暂未发现高相似度未双链条目</div>`;
        el.innerHTML = `
          <div style="display:flex;gap:12px;font-size:12px;margin-bottom:8px">
            <span>纳入扫描文档 <strong>${res.total_docs || 0}</strong></span>
            <span>待连接建议 <strong>${res.candidate_count || 0}</strong></span>
          </div>
          ${listHtml}
          <div style="margin-top:10px"><a href="#/semantic-linker" class="btn btn-sm btn-primary">发现隐含双链 →</a></div>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      }
    },
  });
}
