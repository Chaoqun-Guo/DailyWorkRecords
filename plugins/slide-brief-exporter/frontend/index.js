export function register(uiCtx) {
  async function renderSlideExporter(container, { query } = {}) {
    const initialReportId = query?.get("report_id") || "";
    let sourceType = "report";
    let sources = {
      reports: [],
      projects: [],
      defaults: { theme: "indigo-modern", presenter_name: "汇报人", use_ai_structuring: true },
    };
    let deck = null; // { title, subtitle, presenter, date, theme, slides: [...], ai_used, ai_message }
    let activeSlideIdx = 0; // 0 = cover, 1..N = slides[idx - 1]
    let activeHistoryId = null;
    let historyItems = [];

    container.innerHTML = `
      <div class="page-header">
        <h1 class="page-title">📽️ 汇报幻灯片导出</h1>
        <span class="badge badge-primary">输出插件</span>
      </div>

      <div class="sbe-layout">
        <div>
          <div class="card" style="margin-bottom:16px">
            <h3 class="card-title">1. 选择素材来源</h3>
            <div class="sbe-tabs">
              <button type="button" class="btn btn-sm btn-primary" id="sbe-tab-report">📑 已有工作报告</button>
              <button type="button" class="btn btn-sm" id="sbe-tab-custom">✍️ 自定义 Markdown</button>
            </div>

            <div id="sbe-report-panel">
              <div class="form-group">
                <label class="form-label">选择日报 / 周报 / 月报 / 项目报告</label>
                <select id="sbe-report-select" class="select">
                  <option value="">加载报告列表中…</option>
                </select>
              </div>
            </div>

            <div id="sbe-custom-panel" class="hidden">
              <div class="form-group">
                <label class="form-label">粘贴汇报 Markdown 正文</label>
                <textarea id="sbe-raw-md" class="textarea" rows="7" placeholder="# 本周核心进展&#10;&#10;## 重点交付&#10;- 完成核心模块联调&#10;- 修复线上稳定性问题&#10;> 下周计划推进性能压测"></textarea>
              </div>
            </div>

            <div class="form-group">
              <label class="form-label">演示文稿标题（可选，留空自动提取）</label>
              <input id="sbe-title-input" class="input" placeholder="例如：2026-W49 研发周报" />
            </div>

            <div class="grid-2">
              <div class="form-group">
                <label class="form-label">演示主题</label>
                <select id="sbe-theme-select" class="select">
                  <option value="indigo-modern">Indigo Modern（靛蓝现代）</option>
                  <option value="slate-minimal">Slate Minimal（极简商务）</option>
                  <option value="dark-tech">Dark Tech（暗夜科技）</option>
                </select>
              </div>
              <div class="form-group">
                <label class="form-label">汇报人署名</label>
                <input id="sbe-presenter-input" class="input" value="汇报人" />
              </div>
            </div>

            <label class="settings-check-label" style="margin-bottom:12px">
              <input type="checkbox" id="sbe-use-ai" checked />
              启用 DeepSeek 智能分页排版（未配置时自动降级本地拆分）
            </label>

            <button type="button" class="btn btn-primary" style="width:100%" id="sbe-build-btn">✨ 生成幻灯片结构</button>
          </div>

          <div class="card">
            <h3 class="card-title">
              <span>🗂 最近生成记录</span>
              <button type="button" class="btn btn-sm btn-danger" id="sbe-clear-history">清空</button>
            </h3>
            <div class="sbe-history-toolbar">
              <input id="sbe-hist-q" class="input" placeholder="筛选汇报标题或主题…" style="flex:1;min-width:140px" />
              <label style="font-size:12px;display:flex;align-items:center;gap:4px;cursor:pointer">
                <input type="checkbox" id="sbe-hist-select-all" /> 全选
              </label>
              <button type="button" class="btn btn-sm btn-danger hidden" id="sbe-hist-batch-del">🗑 批量删 (<span id="sbe-hist-sel-count">0</span>)</button>
            </div>
            <div id="sbe-history-list">
              <div style="color:var(--color-text-muted);font-size:13px">加载中…</div>
            </div>
          </div>
        </div>

        <div class="sbe-stage-wrap">
          <div class="card">
            <div class="card-title">
              <span>2. 幻灯片交互预览</span>
              <div style="display:flex;gap:8px;flex-wrap:wrap">
                <button type="button" class="btn btn-sm" id="sbe-print-btn" disabled>🖨 打开打印/PDF视图</button>
                <button type="button" class="btn btn-sm btn-primary" id="sbe-export-btn" disabled>⬇ 下载独立 HTML 演示稿</button>
              </div>
            </div>

            <div id="sbe-ai-banner" class="sbe-banner hidden"></div>

            <div id="sbe-empty-stage" style="padding:48px 16px;text-align:center;color:var(--color-text-muted);font-size:14px">
              请在左侧选择报告或输入 Markdown，点击「生成幻灯片结构」开始预览与微调。
            </div>

            <div id="sbe-stage-area" class="hidden">
              <div id="sbe-stage" class="sbe-stage theme-indigo-modern"></div>
              <div class="sbe-stage-nav" style="margin-top:12px">
                <button type="button" class="btn btn-sm" id="sbe-prev-btn">← 上一页</button>
                <div class="sbe-pills" id="sbe-pills"></div>
                <span id="sbe-counter" style="font-size:13px;font-weight:600;min-width:56px;text-align:center">1 / 1</span>
                <button type="button" class="btn btn-sm" id="sbe-next-btn">下一页 →</button>
              </div>
            </div>
          </div>

          <div class="card hidden" id="sbe-editor-card">
            <div class="card-title">
              <span id="sbe-editor-heading">3. 实时内容微调</span>
              <div style="display:flex;gap:8px;flex-wrap:wrap">
                <button type="button" class="btn btn-sm" id="sbe-add-slide">＋ 新增一页</button>
                <button type="button" class="btn btn-sm btn-danger" id="sbe-del-slide">删除当前页</button>
              </div>
            </div>

            <div id="sbe-cover-editor" class="hidden">
              <div class="grid-2">
                <div class="form-group">
                  <label class="form-label">主标题</label>
                  <input id="sbe-edit-deck-title" class="input" />
                </div>
                <div class="form-group">
                  <label class="form-label">副标题</label>
                  <input id="sbe-edit-deck-sub" class="input" />
                </div>
              </div>
              <div class="grid-2">
                <div class="form-group">
                  <label class="form-label">汇报人</label>
                  <input id="sbe-edit-presenter" class="input" />
                </div>
                <div class="form-group">
                  <label class="form-label">日期</label>
                  <input id="sbe-edit-date" class="input" />
                </div>
              </div>
            </div>

            <div id="sbe-slide-editor" class="hidden">
              <div class="grid-2">
                <div class="form-group">
                  <label class="form-label">当前页标题</label>
                  <input id="sbe-edit-slide-title" class="input" />
                </div>
                <div class="form-group">
                  <label class="form-label">当前页副标题（可选）</label>
                  <input id="sbe-edit-slide-sub" class="input" />
                </div>
              </div>
              <div class="form-group">
                <label class="form-label">要点列表（每行一条）</label>
                <textarea id="sbe-edit-bullets" class="textarea" rows="5"></textarea>
              </div>
              <div class="form-group">
                <label class="form-label">重点提示 / Callout（可选）</label>
                <input id="sbe-edit-callout" class="input" placeholder="例如：需在下周三前完成灰度发布" />
              </div>
            </div>
          </div>
        </div>
      </div>
    `;

    const tabReport = container.querySelector("#sbe-tab-report");
    const tabCustom = container.querySelector("#sbe-tab-custom");
    const reportPanel = container.querySelector("#sbe-report-panel");
    const customPanel = container.querySelector("#sbe-custom-panel");
    const reportSelect = container.querySelector("#sbe-report-select");
    const rawMdInput = container.querySelector("#sbe-raw-md");
    const titleInput = container.querySelector("#sbe-title-input");
    const themeSelect = container.querySelector("#sbe-theme-select");
    const presenterInput = container.querySelector("#sbe-presenter-input");
    const useAiCheck = container.querySelector("#sbe-use-ai");
    const buildBtn = container.querySelector("#sbe-build-btn");
    const exportBtn = container.querySelector("#sbe-export-btn");
    const printBtn = container.querySelector("#sbe-print-btn");
    const aiBanner = container.querySelector("#sbe-ai-banner");
    const emptyStage = container.querySelector("#sbe-empty-stage");
    const stageArea = container.querySelector("#sbe-stage-area");
    const stageEl = container.querySelector("#sbe-stage");
    const pillsEl = container.querySelector("#sbe-pills");
    const counterEl = container.querySelector("#sbe-counter");
    const prevBtn = container.querySelector("#sbe-prev-btn");
    const nextBtn = container.querySelector("#sbe-next-btn");
    const editorCard = container.querySelector("#sbe-editor-card");
    const editorHeading = container.querySelector("#sbe-editor-heading");
    const coverEditor = container.querySelector("#sbe-cover-editor");
    const slideEditor = container.querySelector("#sbe-slide-editor");
    const addSlideBtn = container.querySelector("#sbe-add-slide");
    const delSlideBtn = container.querySelector("#sbe-del-slide");
    const historyListEl = container.querySelector("#sbe-history-list");
    const clearHistoryBtn = container.querySelector("#sbe-clear-history");

    const editDeckTitle = container.querySelector("#sbe-edit-deck-title");
    const editDeckSub = container.querySelector("#sbe-edit-deck-sub");
    const editPresenter = container.querySelector("#sbe-edit-presenter");
    const editDate = container.querySelector("#sbe-edit-date");
    const editSlideTitle = container.querySelector("#sbe-edit-slide-title");
    const editSlideSub = container.querySelector("#sbe-edit-slide-sub");
    const editBullets = container.querySelector("#sbe-edit-bullets");
    const editCallout = container.querySelector("#sbe-edit-callout");

    function setSourceMode(mode) {
      sourceType = mode;
      tabReport.classList.toggle("btn-primary", mode === "report");
      tabCustom.classList.toggle("btn-primary", mode === "custom");
      reportPanel.classList.toggle("hidden", mode !== "report");
      customPanel.classList.toggle("hidden", mode !== "custom");
    }

    tabReport.addEventListener("click", () => setSourceMode("report"));
    tabCustom.addEventListener("click", () => setSourceMode("custom"));

    function clearActiveDeck() {
      deck = null;
      activeSlideIdx = 0;
      activeHistoryId = null;
      aiBanner.classList.add("hidden");
      aiBanner.textContent = "";
      aiBanner.classList.remove("is-warn");
      renderStageAndEditor();
    }

    function renderStageAndEditor() {
      if (!deck) {
        emptyStage.classList.remove("hidden");
        stageArea.classList.add("hidden");
        stageEl.innerHTML = "";
        pillsEl.innerHTML = "";
        editorCard.classList.add("hidden");
        exportBtn.disabled = true;
        printBtn.disabled = true;
        return;
      }

      emptyStage.classList.add("hidden");
      stageArea.classList.remove("hidden");
      editorCard.classList.remove("hidden");
      exportBtn.disabled = false;
      printBtn.disabled = false;

      const totalPages = deck.slides.length + 1;
      activeSlideIdx = Math.max(0, Math.min(activeSlideIdx, totalPages - 1));
      const themeClass = `theme-${deck.theme || "indigo-modern"}`;

      if (activeSlideIdx === 0) {
        stageEl.className = `sbe-stage ${themeClass} is-cover`;
        const metaParts = [
          deck.presenter ? `汇报人：${deck.presenter}` : "",
          deck.date ? `日期：${deck.date}` : "",
        ].filter(Boolean);
        stageEl.innerHTML = `
          <div class="sbe-cover-badge">BRIEFING DECK · ${totalPages} SLIDES</div>
          <div>
            <h2 class="sbe-cover-title">${uiCtx.escapeHtml(deck.title || "工作汇报")}</h2>
            ${deck.subtitle ? `<p class="sbe-cover-sub">${uiCtx.escapeHtml(deck.subtitle)}</p>` : ""}
          </div>
          <div class="sbe-cover-meta">${uiCtx.escapeHtml(metaParts.join(" · "))}</div>
        `;
      } else {
        const slide = deck.slides[activeSlideIdx - 1];
        stageEl.className = `sbe-stage ${themeClass}`;
        const bulletsHtml = (slide.bullets || [])
          .filter((b) => String(b).trim())
          .map((b) => `<li>${uiCtx.escapeHtml(b)}</li>`)
          .join("");
        stageEl.innerHTML = `
          <div class="sbe-slide-head">
            <div class="sbe-slide-kicker">SECTION ${String(activeSlideIdx).padStart(2, "0")}</div>
            <h3 class="sbe-slide-title">${uiCtx.escapeHtml(slide.title || `第 ${activeSlideIdx} 页`)}</h3>
            ${slide.subtitle ? `<p class="sbe-slide-sub">${uiCtx.escapeHtml(slide.subtitle)}</p>` : ""}
          </div>
          <ul class="sbe-slide-bullets">
            ${bulletsHtml || '<li style="opacity:0.6">（暂无要点，请在下方编辑区添加）</li>'}
          </ul>
          ${slide.callout ? `<div class="sbe-slide-callout"><strong>要点提示：</strong>${uiCtx.escapeHtml(slide.callout)}</div>` : ""}
          <div class="sbe-slide-foot">
            <span>${uiCtx.escapeHtml(deck.title || "工作汇报")}</span>
            <span>${activeSlideIdx + 1} / ${totalPages}</span>
          </div>
        `;
      }

      counterEl.textContent = `${activeSlideIdx + 1} / ${totalPages}`;
      prevBtn.disabled = activeSlideIdx === 0;
      nextBtn.disabled = activeSlideIdx >= totalPages - 1;

      pillsEl.innerHTML = Array.from({ length: totalPages }, (_, i) => {
        const label = i === 0 ? "封面" : String(i);
        return `<button type="button" class="sbe-pill ${i === activeSlideIdx ? "active" : ""}" data-idx="${i}">${label}</button>`;
      }).join("");

      pillsEl.querySelectorAll(".sbe-pill").forEach((btn) => {
        btn.addEventListener("click", () => {
          activeSlideIdx = Number(btn.dataset.idx) || 0;
          renderStageAndEditor();
        });
      });

      if (activeSlideIdx === 0) {
        editorHeading.textContent = "3. 编辑封面信息";
        coverEditor.classList.remove("hidden");
        slideEditor.classList.add("hidden");
        delSlideBtn.disabled = true;
        editDeckTitle.value = deck.title || "";
        editDeckSub.value = deck.subtitle || "";
        editPresenter.value = deck.presenter || "";
        editDate.value = deck.date || "";
      } else {
        const slide = deck.slides[activeSlideIdx - 1];
        editorHeading.textContent = `3. 编辑第 ${activeSlideIdx} 页内容`;
        coverEditor.classList.add("hidden");
        slideEditor.classList.remove("hidden");
        delSlideBtn.disabled = deck.slides.length <= 1;
        editSlideTitle.value = slide.title || "";
        editSlideSub.value = slide.subtitle || "";
        editBullets.value = (slide.bullets || []).join("\n");
        editCallout.value = slide.callout || "";
      }
    }

    function syncCoverEdits() {
      if (!deck) return;
      deck.title = editDeckTitle.value;
      deck.subtitle = editDeckSub.value;
      deck.presenter = editPresenter.value;
      deck.date = editDate.value;
      renderStageOnly();
    }

    function syncSlideEdits() {
      if (!deck || activeSlideIdx === 0) return;
      const slide = deck.slides[activeSlideIdx - 1];
      if (!slide) return;
      slide.title = editSlideTitle.value;
      slide.subtitle = editSlideSub.value;
      slide.bullets = editBullets.value
        .split("\n")
        .map((line) => line.trim())
        .filter(Boolean);
      slide.callout = editCallout.value;
      renderStageOnly();
    }

    function renderStageOnly() {
      // Re-render stage & pills without overwriting active input focus/selection.
      if (!deck) return;
      const totalPages = deck.slides.length + 1;
      const themeClass = `theme-${deck.theme || "indigo-modern"}`;
      if (activeSlideIdx === 0) {
        stageEl.className = `sbe-stage ${themeClass} is-cover`;
        const metaParts = [
          deck.presenter ? `汇报人：${deck.presenter}` : "",
          deck.date ? `日期：${deck.date}` : "",
        ].filter(Boolean);
        stageEl.innerHTML = `
          <div class="sbe-cover-badge">BRIEFING DECK · ${totalPages} SLIDES</div>
          <div>
            <h2 class="sbe-cover-title">${uiCtx.escapeHtml(deck.title || "工作汇报")}</h2>
            ${deck.subtitle ? `<p class="sbe-cover-sub">${uiCtx.escapeHtml(deck.subtitle)}</p>` : ""}
          </div>
          <div class="sbe-cover-meta">${uiCtx.escapeHtml(metaParts.join(" · "))}</div>
        `;
      } else {
        const slide = deck.slides[activeSlideIdx - 1];
        stageEl.className = `sbe-stage ${themeClass}`;
        const bulletsHtml = (slide.bullets || [])
          .filter((b) => String(b).trim())
          .map((b) => `<li>${uiCtx.escapeHtml(b)}</li>`)
          .join("");
        stageEl.innerHTML = `
          <div class="sbe-slide-head">
            <div class="sbe-slide-kicker">SECTION ${String(activeSlideIdx).padStart(2, "0")}</div>
            <h3 class="sbe-slide-title">${uiCtx.escapeHtml(slide.title || `第 ${activeSlideIdx} 页`)}</h3>
            ${slide.subtitle ? `<p class="sbe-slide-sub">${uiCtx.escapeHtml(slide.subtitle)}</p>` : ""}
          </div>
          <ul class="sbe-slide-bullets">
            ${bulletsHtml || '<li style="opacity:0.6">（暂无要点，请在下方编辑区添加）</li>'}
          </ul>
          ${slide.callout ? `<div class="sbe-slide-callout"><strong>要点提示：</strong>${uiCtx.escapeHtml(slide.callout)}</div>` : ""}
          <div class="sbe-slide-foot">
            <span>${uiCtx.escapeHtml(deck.title || "工作汇报")}</span>
            <span>${activeSlideIdx + 1} / ${totalPages}</span>
          </div>
        `;
      }
    }

    editDeckTitle.addEventListener("input", syncCoverEdits);
    editDeckSub.addEventListener("input", syncCoverEdits);
    editPresenter.addEventListener("input", syncCoverEdits);
    editDate.addEventListener("input", syncCoverEdits);
    editSlideTitle.addEventListener("input", syncSlideEdits);
    editSlideSub.addEventListener("input", syncSlideEdits);
    editBullets.addEventListener("input", syncSlideEdits);
    editCallout.addEventListener("input", syncSlideEdits);

    themeSelect.addEventListener("change", () => {
      if (deck) {
        deck.theme = themeSelect.value;
        renderStageOnly();
      }
    });

    prevBtn.addEventListener("click", () => {
      if (activeSlideIdx > 0) {
        activeSlideIdx -= 1;
        renderStageAndEditor();
      }
    });

    nextBtn.addEventListener("click", () => {
      if (deck && activeSlideIdx < deck.slides.length) {
        activeSlideIdx += 1;
        renderStageAndEditor();
      }
    });

    addSlideBtn.addEventListener("click", () => {
      if (!deck) return;
      const insertAt = activeSlideIdx === 0 ? deck.slides.length : activeSlideIdx;
      deck.slides.splice(insertAt, 0, {
        title: "新增幻灯片",
        subtitle: "",
        bullets: ["核心要点 1", "核心要点 2"],
        callout: "",
      });
      activeSlideIdx = insertAt + 1;
      renderStageAndEditor();
    });

    delSlideBtn.addEventListener("click", async () => {
      if (!deck || activeSlideIdx === 0 || deck.slides.length <= 1) return;
      const ok = await uiCtx.confirmDialog({
        title: "删除当前幻灯片",
        message: "确定从当前演示结构中删除这一页幻灯片吗？",
        confirmText: "删除",
        dangerLevel: "low",
      });
      if (!ok) return;
      deck.slides.splice(activeSlideIdx - 1, 1);
      activeSlideIdx = Math.min(activeSlideIdx, deck.slides.length);
      renderStageAndEditor();
    });

    function showDeck(data) {
      activeHistoryId = data.deck_id || null;
      deck = {
        title: data.title || "工作汇报",
        subtitle: data.subtitle || "",
        presenter: data.presenter || presenterInput.value || "汇报人",
        date: data.date || "",
        theme: data.theme || themeSelect.value || "indigo-modern",
        slides: Array.isArray(data.slides) ? data.slides.map((s) => ({ ...s, bullets: [...(s.bullets || [])] })) : [],
        ai_used: Boolean(data.ai_used),
        ai_message: data.ai_message || "",
      };
      themeSelect.value = deck.theme;
      activeSlideIdx = 0;
      if (deck.ai_message) {
        aiBanner.textContent = `${deck.ai_used ? "🤖 " : "ℹ️ "}${deck.ai_message}`;
        aiBanner.classList.toggle("is-warn", !deck.ai_used);
        aiBanner.classList.remove("hidden");
      } else {
        aiBanner.classList.add("hidden");
      }
      historyListEl.querySelectorAll(".sbe-history-item").forEach((el) => {
        el.classList.toggle("active", Boolean(activeHistoryId && el.dataset.deckId === activeHistoryId));
      });
      renderStageAndEditor();
    }

    const selectedDeckIds = new Set();
    const sbeHistQEl = container.querySelector("#sbe-hist-q");
    const sbeHistSelAllEl = container.querySelector("#sbe-hist-select-all");
    const sbeHistBatchDelBtn = container.querySelector("#sbe-hist-batch-del");
    const sbeHistSelCountEl = container.querySelector("#sbe-hist-sel-count");

    function updateSbeBatchBar() {
      const visibleIds = historyItems.map((it) => it.deck_id).filter(Boolean);
      for (const id of Array.from(selectedDeckIds)) {
        if (!visibleIds.includes(id)) selectedDeckIds.delete(id);
      }
      const n = selectedDeckIds.size;
      if (sbeHistSelCountEl) sbeHistSelCountEl.textContent = String(n);
      if (sbeHistBatchDelBtn) sbeHistBatchDelBtn.classList.toggle("hidden", n === 0);
      if (sbeHistSelAllEl) sbeHistSelAllEl.checked = visibleIds.length > 0 && visibleIds.every((id) => selectedDeckIds.has(id));
    }

    async function loadHistory() {
      try {
        const q = (sbeHistQEl?.value || "").trim();
        const res = await uiCtx.api.get(q ? `history?q=${encodeURIComponent(q)}` : "history");
        historyItems = res.items || [];
        updateSbeBatchBar();
        if (clearHistoryBtn) clearHistoryBtn.disabled = !historyItems.length;
        if (!historyItems.length) {
          historyListEl.innerHTML = `<div style="color:var(--color-text-muted);font-size:13px">暂无匹配的生成记录</div>`;
          return;
        }
        historyListEl.innerHTML = historyItems
          .map((item, idx) => {
            const did = item.deck_id || "";
            const isActive = Boolean(activeHistoryId && did === activeHistoryId);
            return `
            <div class="sbe-history-item ${isActive ? "active" : ""}" data-hidx="${idx}" data-deck-id="${uiCtx.escapeHtml(did)}">
              <div class="sbe-history-head">
                <div style="display:flex;align-items:flex-start;gap:6px;min-width:0;flex:1">
                  ${did ? `<input type="checkbox" class="sbe-hist-cb" data-id="${uiCtx.escapeHtml(did)}" ${selectedDeckIds.has(did) ? "checked" : ""} style="margin-top:3px" />` : ""}
                  <div class="sbe-history-title">${uiCtx.escapeHtml(item.title || "未命名汇报")}</div>
                </div>
                ${did ? `<button type="button" class="icon-btn" data-del-deck="${uiCtx.escapeHtml(did)}" title="删除此条记录" style="font-size:12px;line-height:1;padding:2px 4px">✕</button>` : ""}
              </div>
              <div class="sbe-history-meta">
                <span>${uiCtx.escapeHtml(item.theme || "indigo-modern")} · ${(item.slides || []).length} 页</span>
                <span>${uiCtx.escapeHtml(uiCtx.formatTimeShort(item.created_at || ""))}</span>
              </div>
            </div>`;
          })
          .join("");
        historyListEl.querySelectorAll(".sbe-hist-cb").forEach((cb) => {
          cb.addEventListener("click", (ev) => ev.stopPropagation());
          cb.addEventListener("change", () => {
            if (cb.checked) selectedDeckIds.add(cb.dataset.id);
            else selectedDeckIds.delete(cb.dataset.id);
            updateSbeBatchBar();
          });
        });
        historyListEl.querySelectorAll(".sbe-history-item").forEach((el) => {
          el.addEventListener("click", (ev) => {
            if (ev.target.closest(".sbe-hist-cb, [data-del-deck]")) return;
            const item = historyItems[Number(el.dataset.hidx)];
            if (item) showDeck(item);
          });
        });
        historyListEl.querySelectorAll("[data-del-deck]").forEach((btn) => {
          btn.addEventListener("click", async (ev) => {
            ev.stopPropagation();
            const did = btn.dataset.delDeck;
            if (!did) return;
            const ok = await uiCtx.confirmDialog({
              title: "删除生成记录",
              message: "确定移除该演示文稿历史快照？",
              confirmText: "删除",
              dangerLevel: "medium",
            });
            if (!ok) return;
            try {
              await uiCtx.api.del(`history/${encodeURIComponent(did)}`);
              selectedDeckIds.delete(did);
              if (activeHistoryId === did) {
                clearActiveDeck();
              }
              uiCtx.showToast("历史条目已移除", "info");
              await loadHistory();
            } catch (err) {
              uiCtx.showToast(`移除失败: ${err.message}`, "error");
            }
          });
        });
      } catch (err) {
        historyListEl.innerHTML = `<div style="color:var(--color-danger);font-size:12px">加载历史失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      }
    }

    if (sbeHistQEl) {
      let sbeTimer = null;
      sbeHistQEl.addEventListener("input", () => {
        clearTimeout(sbeTimer);
        sbeTimer = setTimeout(() => loadHistory(), 220);
      });
    }
    if (sbeHistSelAllEl) {
      sbeHistSelAllEl.addEventListener("change", () => {
        if (sbeHistSelAllEl.checked) historyItems.forEach((it) => it.deck_id && selectedDeckIds.add(it.deck_id));
        else selectedDeckIds.clear();
        loadHistory();
      });
    }
    if (sbeHistBatchDelBtn) {
      sbeHistBatchDelBtn.addEventListener("click", async () => {
        const ids = Array.from(selectedDeckIds);
        if (!ids.length) return;
        const ok = await uiCtx.confirmDialog({
          title: "批量删除历史记录",
          message: `确定移除选中的 ${ids.length} 条演示文稿历史快照？`,
          confirmText: "删除",
          dangerLevel: "medium",
        });
        if (!ok) return;
        try {
          await uiCtx.api.post("history/batch", { action: "delete", deck_ids: ids });
          if (activeHistoryId && selectedDeckIds.has(activeHistoryId)) clearActiveDeck();
          selectedDeckIds.clear();
          await loadHistory();
          uiCtx.showToast(`已移除 ${ids.length} 条历史记录`, "success");
        } catch (err) {
          uiCtx.showToast(`批量删除失败: ${err.message}`, "error");
        }
      });
    }

    async function loadSources() {
      try {
        const res = await uiCtx.api.get("sources");
        sources = res || sources;
        const defs = sources.defaults || {};
        if (defs.theme) themeSelect.value = defs.theme;
        if (defs.presenter_name) presenterInput.value = defs.presenter_name;
        if (typeof defs.use_ai_structuring === "boolean") useAiCheck.checked = defs.use_ai_structuring;

        const reports = sources.reports || [];
        if (!reports.length) {
          reportSelect.innerHTML = `<option value="">暂无已生成的工作报告（可切换右侧自定义 Markdown）</option>`;
        } else {
          reportSelect.innerHTML = reports
            .map((r) => `<option value="${uiCtx.escapeHtml(r.id)}">${uiCtx.escapeHtml(r.label || r.report_date || r.id)}</option>`)
            .join("");
        }
      } catch (err) {
        reportSelect.innerHTML = `<option value="">加载报告失败</option>`;
        uiCtx.showToast(`加载数据源失败: ${err.message}`, "error");
      }
    }

    buildBtn.addEventListener("click", async () => {
      const payload = {
        source_type: sourceType,
        report_id: sourceType === "report" ? reportSelect.value : null,
        raw_markdown: sourceType === "custom" ? rawMdInput.value : null,
        title: titleInput.value.trim() || null,
        theme: themeSelect.value,
        presenter: presenterInput.value.trim() || "汇报人",
        use_ai: useAiCheck.checked,
      };
      if (sourceType === "report" && !payload.report_id) {
        uiCtx.showToast("请先选择一份报告，或切换到自定义 Markdown", "warning");
        return;
      }
      if (sourceType === "custom" && !(payload.raw_markdown || "").trim()) {
        uiCtx.showToast("请输入 Markdown 正文", "warning");
        return;
      }

      buildBtn.disabled = true;
      const oldText = buildBtn.textContent;
      buildBtn.textContent = "⏳ 正在分页排版…";
      try {
        const built = await uiCtx.api.post("build", payload);
        showDeck(built);
        uiCtx.showToast("幻灯片结构已生成", "success");
        await loadHistory();
      } catch (err) {
        uiCtx.showToast(`生成失败: ${err.message}`, "error");
      } finally {
        buildBtn.disabled = false;
        buildBtn.textContent = oldText;
      }
    });

    function buildExportPayload() {
      return {
        deck_title: deck?.title || "工作汇报",
        subtitle: deck?.subtitle || "",
        presenter: deck?.presenter || "汇报人",
        date: deck?.date || "",
        theme: deck?.theme || themeSelect.value || "indigo-modern",
        slides: deck?.slides || [],
      };
    }

    exportBtn.addEventListener("click", async () => {
      if (!deck) return;
      exportBtn.disabled = true;
      try {
        const { blob, contentDisposition } = await uiCtx.api.post("export-html", buildExportPayload(), {
          rawBlob: true,
        });
        let filename = "slides-brief.html";
        const match = /filename="?([^";]+)"?/i.exec(contentDisposition || "");
        if (match && match[1]) filename = match[1];
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 5000);
        uiCtx.showToast("独立 HTML 演示稿已开始下载", "success");
      } catch (err) {
        uiCtx.showToast(`导出失败: ${err.message}`, "error");
      } finally {
        exportBtn.disabled = false;
      }
    });

    printBtn.addEventListener("click", async () => {
      if (!deck) return;
      printBtn.disabled = true;
      try {
        const { blob } = await uiCtx.api.post("export-html", buildExportPayload(), {
          rawBlob: true,
        });
        const url = URL.createObjectURL(blob);
        const win = window.open(url, "_blank");
        if (!win) {
          uiCtx.showToast("浏览器拦截了新窗口，请允许弹窗或使用下载按钮", "warning");
        } else {
          uiCtx.showToast("已打开演示视图，按 Ctrl/Cmd+P 或点击右下角「打印 / PDF」导出", "info");
        }
        setTimeout(() => URL.revokeObjectURL(url), 60000);
      } catch (err) {
        uiCtx.showToast(`打开打印视图失败: ${err.message}`, "error");
      } finally {
        printBtn.disabled = false;
      }
    });

    clearHistoryBtn.addEventListener("click", async () => {
      if (!historyItems.length) return;
      const ok = await uiCtx.confirmDialog({
        title: "清空生成历史",
        message: "确定清空所有本地生成历史快照吗？将同步清除右侧当前关联的预览与微调视图。",
        confirmText: "确认清空",
        dangerLevel: "high",
      });
      if (!ok) return;
      try {
        await uiCtx.api.del("history");
        clearActiveDeck();
        await loadHistory();
        uiCtx.showToast("历史已清空", "success");
      } catch (err) {
        uiCtx.showToast(`清空失败: ${err.message}`, "error");
      }
    });

    await Promise.all([loadSources(), loadHistory()]);
    if (initialReportId && Array.from(reportSelect.options).some((opt) => opt.value === initialReportId)) {
      reportSelect.value = initialReportId;
      buildBtn.click();
    }
  }

  uiCtx.registerRoute("slide-brief-exporter", {
    label: "汇报幻灯片",
    icon: "📽️",
    render: renderSlideExporter,
  });

  uiCtx.registerEntityAction("report", {
    id: "export-slide-brief",
    label: "📽️ 转幻灯片",
    title: "将当前工作报告直接排版为汇报幻灯片",
    onClick: (rep) => {
      window.location.hash = `#/slide-brief-exporter?report_id=${encodeURIComponent(rep.id)}`;
    },
  });

  uiCtx.registerDashboardWidget({
    id: "slide-brief-sources",
    title: "📽️ 汇报幻灯片导出",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">加载中…</div>`;
      try {
        const res = await uiCtx.api.get("sources");
        const repCnt = (res.reports || []).length;
        const projCnt = (res.projects || []).length;
        el.innerHTML = `
          <div style="display:flex;gap:12px;font-size:12px;margin-bottom:8px">
            <span>可选工作报告 <strong>${repCnt}</strong></span>
            <span>可选项目数据源 <strong>${projCnt}</strong></span>
          </div>
          <div style="font-size:12px;color:var(--color-text-muted);margin-bottom:10px">支持一键将报告或项目汇总排版为可放映 HTML 幻灯片。</div>
          <a href="#/slide-brief-exporter" class="btn btn-sm btn-primary">一键生成幻灯片 →</a>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      }
    },
  });
}
