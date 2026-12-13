export function register(uiCtx) {
  const esc = uiCtx.escapeHtml;

  async function renderVaultJanitor(container) {
    let scanData = null;
    let activeTab = "dangling"; // dangling | orphans | stale | tags
    let filterKw = "";
    let selectedStaleIds = new Set();
    let selectedTagPairKeys = new Set();

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🧹 知识库健康体检与标签治理</h1>
          <div class="vj-subtitle">扫描悬空断链、孤岛文档、超期未读剪藏与重复相似标签，保持知识网络整洁可追溯</div>
        </div>
        <div class="vj-header-actions">
          <label class="vj-days-label">
            超期天数
            <input id="vj-stale-days" type="number" min="1" max="365" class="input vj-days-input" value="30" />
          </label>
          <button type="button" class="btn btn-primary btn-sm" id="vj-scan-btn">🔍 重新体检</button>
        </div>
      </div>

      <div class="card vj-hero-card">
        <div class="vj-ring-wrap">
          <svg class="vj-ring" viewBox="0 0 120 120" width="112" height="112">
            <circle class="vj-ring-bg" cx="60" cy="60" r="50" />
            <circle class="vj-ring-fg" id="vj-ring-fg" cx="60" cy="60" r="50" />
          </svg>
          <div class="vj-ring-score">
            <div class="vj-score-num" id="vj-score-num">--</div>
            <div class="vj-score-label">健康度</div>
          </div>
        </div>

        <div class="vj-metrics-grid">
          <div class="vj-metric-card active" data-vj-tab="dangling">
            <span class="vj-metric-label">🔗 断链检测</span>
            <span class="vj-metric-val" id="vj-cnt-dangling">0</span>
          </div>
          <div class="vj-metric-card" data-vj-tab="orphans">
            <span class="vj-metric-label">🏝️ 孤岛文档</span>
            <span class="vj-metric-val" id="vj-cnt-orphans">0</span>
          </div>
          <div class="vj-metric-card" data-vj-tab="stale">
            <span class="vj-metric-label">📚 超期未读</span>
            <span class="vj-metric-val" id="vj-cnt-stale">0</span>
          </div>
          <div class="vj-metric-card" data-vj-tab="tags">
            <span class="vj-metric-label">🏷️ 重复相似标签</span>
            <span class="vj-metric-val" id="vj-cnt-tags">0</span>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="vj-tab-bar">
          <div class="vj-tabs">
            <button type="button" class="btn btn-sm btn-primary" data-vj-tab="dangling">🔗 断链检测</button>
            <button type="button" class="btn btn-sm" data-vj-tab="orphans">🏝️ 孤岛文档</button>
            <button type="button" class="btn btn-sm" data-vj-tab="stale">📚 超期未读</button>
            <button type="button" class="btn btn-sm" data-vj-tab="tags">🏷️ 重复相似标签</button>
            <input id="vj-filter-q" type="search" class="input" placeholder="按标题或标签过滤…" style="width:180px;max-width:100%" />
          </div>
          <div id="vj-batch-actions" class="vj-batch-actions"></div>
        </div>

        <div id="vj-panel-body" class="vj-panel-body">
          <div class="vj-empty">正在扫描知识库…</div>
        </div>
      </div>
    `;

    const staleDaysInput = container.querySelector("#vj-stale-days");
    const scanBtn = container.querySelector("#vj-scan-btn");
    const scoreNumEl = container.querySelector("#vj-score-num");
    const ringFgEl = container.querySelector("#vj-ring-fg");
    const batchActionsEl = container.querySelector("#vj-batch-actions");
    const panelBodyEl = container.querySelector("#vj-panel-body");

    const sourceTypeLabel = {
      record: "工作记录",
      knowledge: "知识文档",
      problem: "问题排查",
      project: "项目主页",
    };

    function updateRing(score) {
      const circumference = 2 * Math.PI * 50;
      const pct = Math.max(0, Math.min(100, Number(score) || 0));
      const offset = circumference * (1 - pct / 100);
      ringFgEl.style.strokeDasharray = `${circumference}`;
      ringFgEl.style.strokeDashoffset = `${offset}`;
      ringFgEl.classList.remove("is-good", "is-warn", "is-bad");
      if (pct >= 85) ringFgEl.classList.add("is-good");
      else if (pct >= 60) ringFgEl.classList.add("is-warn");
      else ringFgEl.classList.add("is-bad");
      scoreNumEl.textContent = String(pct);
    }

    function syncTabButtons() {
      container.querySelectorAll("[data-vj-tab]").forEach((el) => {
        const match = el.dataset.vjTab === activeTab;
        if (el.classList.contains("btn")) {
          el.classList.toggle("btn-primary", match);
        } else {
          el.classList.toggle("active", match);
        }
      });
    }

    function renderPanel() {
      syncTabButtons();
      batchActionsEl.innerHTML = "";
      if (!scanData) {
        panelBodyEl.innerHTML = `<div class="vj-empty">暂无扫描数据</div>`;
        return;
      }

      const kw = filterKw.trim().toLowerCase();

      if (activeTab === "dangling") {
        const items = (scanData.dangling_links || []).filter(
          (item) =>
            !kw ||
            (item.source_title || "").toLowerCase().includes(kw) ||
            (item.target_title || "").toLowerCase().includes(kw)
        );
        if (!items.length) {
          panelBodyEl.innerHTML = `<div class="vj-clean">${kw ? "当前关键词下无匹配断链条目" : "✨ 未检测到悬空双向链接，所有 [[wikilink]] 引用均已正确解析！"}</div>`;
          return;
        }
        panelBodyEl.innerHTML = items
          .map(
            (item) => `
            <div class="vj-item-row">
              <div class="vj-item-main">
                <div class="vj-item-badges">
                  <span class="badge">${esc(sourceTypeLabel[item.source_type] || item.source_type)}</span>
                  <span class="vj-dangling-target">悬空目标：[[${esc(item.target_title)}]]</span>
                </div>
                <div class="vj-item-title">所在文档：${esc(item.source_title)}</div>
              </div>
              <a class="btn btn-sm" href="${esc(item.href)}">前往修复 →</a>
            </div>
          `
          )
          .join("");
        return;
      }

      if (activeTab === "orphans") {
        const items = (scanData.orphan_articles || []).filter(
          (item) => !kw || (item.title || "").toLowerCase().includes(kw)
        );
        if (!items.length) {
          panelBodyEl.innerHTML = `<div class="vj-clean">${kw ? "当前关键词下无匹配孤岛文档" : "✨ 没有孤岛文档，所有知识均已接入项目或双向链接网络！"}</div>`;
          return;
        }
        panelBodyEl.innerHTML = items
          .map(
            (item) => `
            <div class="vj-item-row">
              <div class="vj-item-main">
                <div class="vj-item-badges">
                  <span class="badge">${esc(item.type === "memory" ? "长期记忆" : "技术文章")}</span>
                  <span class="badge">${esc(item.reading_status)}</span>
                  <span class="vj-meta">${esc(uiCtx.formatTimeShort(item.updated_at || item.created_at))}</span>
                </div>
                <div class="vj-item-title">${esc(item.title)}</div>
              </div>
              <a class="btn btn-sm" href="${esc(item.href)}">关联项目/建链 →</a>
            </div>
          `
          )
          .join("");
        return;
      }

      if (activeTab === "stale") {
        const items = (scanData.stale_unread || []).filter(
          (item) =>
            !kw ||
            (item.title || "").toLowerCase().includes(kw) ||
            (item.source_url || "").toLowerCase().includes(kw)
        );
        if (!items.length) {
          panelBodyEl.innerHTML = `<div class="vj-clean">${kw ? "当前关键词下无匹配超期未读文章" : `✨ 暂无超过 ${esc(String(scanData.stale_days))} 天的未读剪藏文章！`}</div>`;
          return;
        }
        batchActionsEl.innerHTML = `
          <button type="button" class="btn btn-sm" id="vj-stale-sel-all">全选</button>
          <button type="button" class="btn btn-sm btn-primary" id="vj-mark-read-btn">✅ 一键标记已读 (${selectedStaleIds.size})</button>
        `;
        panelBodyEl.innerHTML = items
          .map((item) => {
            const checked = selectedStaleIds.has(item.id) ? "checked" : "";
            return `
              <div class="vj-item-row">
                <label class="vj-stale-check">
                  <input type="checkbox" class="vj-stale-cb" data-aid="${esc(item.id)}" ${checked} />
                  <div class="vj-item-main">
                    <div class="vj-item-badges">
                      <span class="badge badge-warning">已积压 ${esc(String(item.days_old))} 天</span>
                      <span class="vj-meta">剪藏于 ${esc((item.created_at || "").slice(0, 10))}</span>
                    </div>
                    <div class="vj-item-title">${esc(item.title)}</div>
                    ${item.source_url ? `<div class="vj-url">${esc(item.source_url)}</div>` : ""}
                  </div>
                </label>
                <a class="btn btn-sm" href="${esc(item.href)}">查看文章 →</a>
              </div>
            `;
          })
          .join("");

        panelBodyEl.querySelectorAll(".vj-stale-cb").forEach((cb) => {
          cb.addEventListener("change", () => {
            if (cb.checked) selectedStaleIds.add(cb.dataset.aid);
            else selectedStaleIds.delete(cb.dataset.aid);
            const btn = batchActionsEl.querySelector("#vj-mark-read-btn");
            if (btn) btn.textContent = `✅ 一键标记已读 (${selectedStaleIds.size})`;
          });
        });

        batchActionsEl.querySelector("#vj-stale-sel-all")?.addEventListener("click", () => {
          if (selectedStaleIds.size === items.length) {
            selectedStaleIds.clear();
          } else {
            items.forEach((it) => selectedStaleIds.add(it.id));
          }
          renderPanel();
        });

        batchActionsEl.querySelector("#vj-mark-read-btn")?.addEventListener("click", async () => {
          const ids = Array.from(selectedStaleIds);
          if (!ids.length) {
            uiCtx.showToast("请先勾选要标记为已读的文章", "warning");
            return;
          }
          try {
            const res = await uiCtx.api.post("fix/mark-read", { article_ids: ids });
            uiCtx.showToast(`已将 ${res.count} 篇文章标记为已读`, "success");
            selectedStaleIds.clear();
            await runScan();
          } catch (err) {
            uiCtx.showToast(`标记失败: ${err.message}`, "error");
          }
        });
        return;
      }

      // activeTab === "tags"
      const pairs = (scanData.similar_tags || []).filter((p) => {
        if (!kw) return true;
        return (
          (p.source_tag?.name || "").toLowerCase().includes(kw) ||
          (p.target_tag?.name || "").toLowerCase().includes(kw)
        );
      });
      if (!pairs.length) {
        panelBodyEl.innerHTML = `<div class="vj-clean">${kw ? "当前关键词下无匹配重复标签" : "✨ 标签体系干净规范，未发现拼写/单复数近似的重复标签！"}</div>`;
        return;
      }
      const pairKey = (p) => `${p.source_tag.id}:${p.target_tag.id}`;
      const visiblePairKeys = new Set(pairs.map(pairKey));
      for (const k of Array.from(selectedTagPairKeys)) {
        if (!visiblePairKeys.has(k)) selectedTagPairKeys.delete(k);
      }
      batchActionsEl.innerHTML = `
        <button type="button" class="btn btn-sm" id="vj-tags-sel-all">全选</button>
        <button type="button" class="btn btn-sm btn-primary" id="vj-batch-merge-btn">🔀 批量合并 (${selectedTagPairKeys.size})</button>
      `;
      panelBodyEl.innerHTML = pairs
        .map((p) => {
          const s = p.source_tag;
          const t = p.target_tag;
          const pk = pairKey(p);
          return `
            <div class="vj-item-row">
              <div style="display:flex;align-items:flex-start;gap:10px;flex:1;min-width:0">
                <input type="checkbox" class="vj-tag-cb" data-pk="${esc(pk)}" ${selectedTagPairKeys.has(pk) ? "checked" : ""} style="margin-top:4px" />
                <div class="vj-item-main">
                  <div class="vj-item-badges">
                    <span class="badge badge-primary">${esc(p.reason)}</span>
                  </div>
                  <div class="vj-tag-pair">
                    <span class="vj-tag-chip">#${esc(s.name)} <small>(${s.total_count})</small></span>
                    <span class="vj-arrow">→ 建议合并入 →</span>
                    <span class="vj-tag-chip is-target">#${esc(t.name)} <small>(${t.total_count})</small></span>
                  </div>
                </div>
              </div>
              <div class="vj-tag-actions">
                <button type="button" class="btn btn-sm btn-primary"
                  data-merge-src="${esc(String(s.id))}"
                  data-merge-tgt="${esc(String(t.id))}"
                  data-merge-label="${esc(s.name)} → ${esc(t.name)}">一键合并标签</button>
              </div>
            </div>
          `;
        })
        .join("");

      panelBodyEl.querySelectorAll(".vj-tag-cb").forEach((cb) => {
        cb.addEventListener("change", () => {
          if (cb.checked) selectedTagPairKeys.add(cb.dataset.pk);
          else selectedTagPairKeys.delete(cb.dataset.pk);
          const btn = batchActionsEl.querySelector("#vj-batch-merge-btn");
          if (btn) btn.textContent = `🔀 批量合并 (${selectedTagPairKeys.size})`;
        });
      });

      batchActionsEl.querySelector("#vj-tags-sel-all")?.addEventListener("click", () => {
        if (selectedTagPairKeys.size === pairs.length) {
          selectedTagPairKeys.clear();
        } else {
          pairs.forEach((p) => selectedTagPairKeys.add(pairKey(p)));
        }
        renderPanel();
      });

      batchActionsEl.querySelector("#vj-batch-merge-btn")?.addEventListener("click", async () => {
        const chosen = pairs.filter((p) => selectedTagPairKeys.has(pairKey(p)));
        if (!chosen.length) {
          uiCtx.showToast("请先勾选要合并的相似标签组", "warning");
          return;
        }
        const ok = await uiCtx.confirmDialog({
          title: "批量合并相似标签",
          message: `确认批量合并选中的 ${chosen.length} 组重复标签？源标签关联内容将迁移至目标标签并删除源标签。`,
          confirmText: "批量合并",
          dangerLevel: "high",
        });
        if (!ok) return;
        let okCount = 0;
        for (const p of chosen) {
          try {
            await uiCtx.api.post("fix/merge-tags", {
              source_tag_id: p.source_tag.id,
              target_tag_id: p.target_tag.id,
            });
            okCount += 1;
          } catch (_) {}
        }
        selectedTagPairKeys.clear();
        uiCtx.showToast(`已完成 ${okCount}/${chosen.length} 组标签合并`, okCount ? "success" : "error");
        await uiCtx.refreshLookups();
        await runScan();
      });

      panelBodyEl.querySelectorAll("[data-merge-src]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const srcId = Number(btn.dataset.mergeSrc);
          const tgtId = Number(btn.dataset.mergeTgt);
          const label = btn.dataset.mergeLabel;
          const ok = await uiCtx.confirmDialog({
            title: "合并相似标签",
            message: `确认合并标签「${label}」？源标签关联的工作记录与知识文档将全部迁移至目标标签，源标签将被移除。`,
            confirmText: "确认合并",
            dangerLevel: "high",
          });
          if (!ok) return;
          try {
            const res = await uiCtx.api.post("fix/merge-tags", {
              source_tag_id: srcId,
              target_tag_id: tgtId,
            });
            uiCtx.showToast(`已将「${res.source_name}」合并至「${res.target_name}」`, "success");
            await uiCtx.refreshLookups();
            await runScan();
          } catch (err) {
            uiCtx.showToast(`合并失败: ${err.message}`, "error");
          }
        });
      });
    }

    async function runScan() {
      const days = Math.max(1, Math.min(365, Number(staleDaysInput.value) || 30));
      staleDaysInput.value = String(days);
      scanBtn.disabled = true;
      scanBtn.textContent = "⏳ 扫描中…";
      try {
        scanData = await uiCtx.api.get(`scan?stale_days=${days}`);
        const sum = scanData.summary || {};
        container.querySelector("#vj-cnt-dangling").textContent = String(sum.dangling_count ?? 0);
        container.querySelector("#vj-cnt-orphans").textContent = String(sum.orphan_count ?? 0);
        container.querySelector("#vj-cnt-stale").textContent = String(sum.stale_count ?? 0);
        container.querySelector("#vj-cnt-tags").textContent = String(sum.similar_tag_count ?? 0);
        updateRing(scanData.health_score ?? 100);
        // Pre-select all stale items by default for fast one-click cleanup
        selectedStaleIds = new Set((scanData.stale_unread || []).map((x) => x.id));
        renderPanel();
      } catch (err) {
        panelBodyEl.innerHTML = `<div class="vj-empty" style="color:var(--color-danger)">扫描失败: ${esc(err.message)}</div>`;
        uiCtx.showToast(`知识库体检失败: ${err.message}`, "error");
      } finally {
        scanBtn.disabled = false;
        scanBtn.textContent = "🔍 重新体检";
      }
    }

    container.querySelectorAll("[data-vj-tab]").forEach((el) => {
      el.addEventListener("click", () => {
        activeTab = el.dataset.vjTab;
        renderPanel();
      });
    });

    scanBtn.addEventListener("click", runScan);

    await runScan();
  }

  uiCtx.registerRoute("vault-janitor", {
    label: "知识库体检",
    icon: "🧹",
    render: renderVaultJanitor,
  });

  uiCtx.registerDashboardWidget({
    id: "vault-janitor-health",
    title: "🧹 知识库健康体检",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">加载中…</div>`;
      try {
        const res = await uiCtx.api.get("scan");
        const sm = res.summary || {};
        el.innerHTML = `
          <div style="display:flex;gap:12px;align-items:baseline;margin-bottom:8px;font-size:13px">
            <span>健康评分 <strong style="color:${(res.health_score || 0) >= 85 ? "var(--color-success)" : "var(--color-warning)"}">${res.health_score ?? 100}</strong> 分</span>
            <span>待处理问题 <strong>${sm.total_issues || 0}</strong></span>
          </div>
          <div style="font-size:12px;color:var(--color-text-muted);margin-bottom:10px">
            悬空双链 ${sm.dangling_count || 0} · 孤立文章 ${sm.orphan_count || 0} · 陈旧未读 ${sm.stale_count || 0}
          </div>
          <a href="#/vault-janitor" class="btn btn-sm btn-primary">进入体检与清理 →</a>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      }
    },
  });
}
