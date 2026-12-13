const STATUS_META = {
  want: { label: "想读", badgeClass: "badge-warning" },
  reading: { label: "在读", badgeClass: "badge-primary" },
  finished: { label: "已读完", badgeClass: "badge-success" },
  paused: { label: "已搁置", badgeClass: "" },
};

const CATEGORY_PRESETS = ["技术书籍", "论文", "长文专栏", "文档手册", "其它"];
const PAGE_SIZE = 10;

export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  function renderStatusBadge(status) {
    const meta = STATUS_META[status] || { label: status || "未知", badgeClass: "" };
    return `<span class="badge ${meta.badgeClass}">${esc(meta.label)}</span>`;
  }

  function renderStars(bookId, rating) {
    const cur = Number(rating || 0);
    let html = `<div class="rt-stars" title="点击评分">`;
    for (let i = 1; i <= 5; i += 1) {
      const filled = i <= cur;
      html += `<button type="button" class="rt-star-btn ${filled ? "filled" : ""}" data-rt-rate="${esc(bookId)}" data-score="${i}" aria-label="${i} 星">${filled ? "★" : "☆"}</button>`;
    }
    html += `</div>`;
    return html;
  }

  async function renderReadingTracker(container) {
    let currentStatus = "all";
    let searchQuery = "";
    let currentPage = 1;
    let totalItems = 0;
    let dailyGoalUnits = 20;
    let todayUnits = 0;
    let stats = {
      total: 0,
      want: 0,
      reading: 0,
      finished: 0,
      paused: 0,
      total_excerpts: 0,
      avg_progress_pct: 0,
    };
    let books = [];
    let knowledgeOptions = [];
    let searchTimer = null;
    const selectedBookIds = new Set();

    container.innerHTML = `
      <div class="page-header">
        <div class="rt-header-meta">
          <h1 class="page-title">📚 阅读书单与长文研读追踪</h1>
          <span class="rt-goal-pill" id="rt-goal-pill">今日进度 0 / 20</span>
        </div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <button type="button" class="btn btn-sm" id="rt-refresh-btn">🔄 刷新</button>
          <button type="button" class="btn btn-primary btn-sm" id="rt-add-btn">➕ 添加书目/长文</button>
        </div>
      </div>

      <div class="rt-stats-grid">
        <div class="card rt-stat-card">
          <div class="rt-stat-label">总书目</div>
          <div class="rt-stat-value" id="rt-stat-total">-</div>
        </div>
        <div class="card rt-stat-card">
          <div class="rt-stat-label">在读中</div>
          <div class="rt-stat-value" id="rt-stat-reading">-</div>
        </div>
        <div class="card rt-stat-card">
          <div class="rt-stat-label">已读完</div>
          <div class="rt-stat-value" id="rt-stat-finished">-</div>
        </div>
        <div class="card rt-stat-card">
          <div class="rt-stat-label">书摘总数</div>
          <div class="rt-stat-value" id="rt-stat-excerpts">-</div>
        </div>
        <div class="card rt-stat-card">
          <div class="rt-stat-label">平均进度</div>
          <div class="rt-stat-value" id="rt-stat-avg">-</div>
        </div>
      </div>

      <div class="card rt-toolbar">
        <div class="rt-filter-chips" id="rt-filter-chips"></div>
        <div class="rt-search-wrap">
          <input type="text" class="input" id="rt-search-input" placeholder="搜索书名、作者、标签或书摘…" />
          <button type="button" class="btn btn-sm" id="rt-search-clear" style="display:none">清除</button>
        </div>
      </div>

      <div class="rt-batch-bar" id="rt-batch-bar">
        <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
          <input type="checkbox" id="rt-batch-sel-all" /> 全选本页 (<span id="rt-batch-sel-cnt">0</span>)
        </label>
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
          <select id="rt-batch-status-sel" class="select select-sm" style="width:auto">
            <option value="reading">设为在读</option>
            <option value="finished">设为已读完</option>
            <option value="want">设为想读</option>
            <option value="paused">设为已搁置</option>
          </select>
          <button type="button" class="btn btn-sm" id="rt-batch-status-btn" disabled>批量改状态</button>
          <button type="button" class="btn btn-sm btn-danger" id="rt-batch-del-btn" disabled>🗑️ 批量删除</button>
        </div>
      </div>

      <div id="rt-list-host">
        <div class="card" style="color:var(--color-text-muted);font-size:13px">正在加载书单…</div>
      </div>
      <div id="rt-pagination-host"></div>
    `;

    const goalPillEl = container.querySelector("#rt-goal-pill");
    const statTotalEl = container.querySelector("#rt-stat-total");
    const statReadingEl = container.querySelector("#rt-stat-reading");
    const statFinishedEl = container.querySelector("#rt-stat-finished");
    const statExcerptsEl = container.querySelector("#rt-stat-excerpts");
    const statAvgEl = container.querySelector("#rt-stat-avg");
    const chipsEl = container.querySelector("#rt-filter-chips");
    const searchInput = container.querySelector("#rt-search-input");
    const searchClearBtn = container.querySelector("#rt-search-clear");
    const listHost = container.querySelector("#rt-list-host");
    const pagHost = container.querySelector("#rt-pagination-host");
    const batchSelAllEl = container.querySelector("#rt-batch-sel-all");
    const batchSelCntEl = container.querySelector("#rt-batch-sel-cnt");
    const batchStatusSel = container.querySelector("#rt-batch-status-sel");
    const batchStatusBtn = container.querySelector("#rt-batch-status-btn");
    const batchDelBtn = container.querySelector("#rt-batch-del-btn");

    function syncBatchUi() {
      const visibleIds = books.map((b) => b.id);
      const checkedVis = visibleIds.filter((id) => selectedBookIds.has(id)).length;
      if (batchSelCntEl) batchSelCntEl.textContent = String(selectedBookIds.size);
      if (batchStatusBtn) batchStatusBtn.disabled = selectedBookIds.size === 0;
      if (batchDelBtn) batchDelBtn.disabled = selectedBookIds.size === 0;
      if (batchSelAllEl) {
        batchSelAllEl.checked = visibleIds.length > 0 && checkedVis === visibleIds.length;
        batchSelAllEl.indeterminate = checkedVis > 0 && checkedVis < visibleIds.length;
      }
    }

    function renderStatsAndChips() {
      goalPillEl.textContent = `今日阅读 ${todayUnits} / ${dailyGoalUnits} 单位`;
      statTotalEl.textContent = String(stats.total ?? 0);
      statReadingEl.textContent = String(stats.reading ?? 0);
      statFinishedEl.textContent = String(stats.finished ?? 0);
      statExcerptsEl.textContent = String(stats.total_excerpts ?? 0);
      statAvgEl.textContent = `${stats.avg_progress_pct ?? 0}%`;

      const chipDefs = [
        { id: "all", label: `全部 (${stats.total ?? 0})` },
        { id: "reading", label: `在读 (${stats.reading ?? 0})` },
        { id: "want", label: `想读 (${stats.want ?? 0})` },
        { id: "finished", label: `已读完 (${stats.finished ?? 0})` },
        { id: "paused", label: `已搁置 (${stats.paused ?? 0})` },
      ];
      chipsEl.innerHTML = chipDefs
        .map(
          (c) =>
            `<button type="button" class="rt-chip ${currentStatus === c.id ? "active" : ""}" data-rt-filter="${esc(c.id)}">${esc(c.label)}</button>`
        )
        .join("");

      chipsEl.querySelectorAll("[data-rt-filter]").forEach((btn) => {
        btn.onclick = () => {
          currentStatus = btn.dataset.rtFilter || "all";
          currentPage = 1;
          loadBooks();
        };
      });
    }

    async function fetchKnowledgeOptions() {
      try {
        const res = await uiCtx.api.get("knowledge-options");
        knowledgeOptions = res.items || [];
      } catch (err) {
        knowledgeOptions = [];
        uiCtx.showToast(err.message || "加载关联知识文章列表失败", "warning");
      }
    }

    async function loadBooks() {
      try {
        const params = new URLSearchParams({
          status: currentStatus,
          q: searchQuery,
          page: String(currentPage),
          page_size: String(PAGE_SIZE),
        });
        const res = await uiCtx.api.get(`books?${params.toString()}`);
        stats = res.stats || stats;
        books = res.items || [];
        totalItems = res.total ?? books.length;
        currentPage = res.page ?? currentPage;
        dailyGoalUnits = res.daily_goal_units ?? dailyGoalUnits;
        todayUnits = res.today_units ?? 0;
        if (Array.isArray(res.linked_articles)) {
          knowledgeOptions = res.linked_articles;
        }
        renderStatsAndChips();
        renderBookList();
      } catch (err) {
        listHost.innerHTML = `<div class="card" style="color:var(--color-danger)">加载书单失败：${esc(err.message || "未知错误")}</div>`;
      }
    }

    function renderBookList() {
      if (!books.length) {
        const hasFilter = currentStatus !== "all" || Boolean(searchQuery.trim());
        listHost.innerHTML = `
          <div class="card rt-empty-state">
            <div style="font-size:34px;margin-bottom:8px">📖</div>
            <h3 style="margin:0 0 6px 0">${hasFilter ? "没有匹配的书目或长文" : "书架空空如也"}</h3>
            <p style="font-size:13px;color:var(--color-text-secondary);margin:0 0 14px 0">
              ${hasFilter ? "尝试切换状态筛选或调整搜索关键词。" : "添加正在研读的技术书籍、论文或长文专栏，记录章节书摘并生成 AI 研读总结。"}
            </p>
            <button type="button" class="btn btn-primary btn-sm" id="rt-empty-add">➕ 添加第一本书目/长文</button>
          </div>
        `;
        const emptyAdd = listHost.querySelector("#rt-empty-add");
        if (emptyAdd) emptyAdd.onclick = () => openBookModal(null);
        pagHost.innerHTML = "";
        return;
      }

      listHost.innerHTML = `
        <div class="rt-books-grid">
          ${books
            .map((b) => {
              const unitLabel = b.unit_label || "页";
              const totalU = Number(b.total_units || 0);
              const curU = Number(b.current_unit || 0);
              const pct = Number(b.progress_pct || 0);
              const progressText =
                totalU > 0 ? `${curU} / ${totalU} ${esc(unitLabel)} (${pct}%)` : `已读 ${curU} ${esc(unitLabel)}`;
              const excerptCount = b.excerpt_count ?? (b.excerpts ? b.excerpts.length : 0);
              const tagsHtml = (b.tags || [])
                .map((t) => `<span class="badge">${esc(t)}</span>`)
                .join("");

              const linkedHtml = b.linked_article_id
                ? b.linked_article_active
                  ? `<a class="rt-link-pill" href="#/knowledge/${esc(b.linked_article_id)}" title="查看关联知识文章">🔗 ${esc(b.linked_article_title || "知识库文章")}</a>`
                  : `<span class="badge" title="关联的知识库文章已删除">🔗 关联文章已移除</span>`
                : "";

              return `
                <div class="card rt-book-card" data-book-id="${esc(b.id)}">
                  <div class="rt-book-head">
                    <div style="min-width:0;flex:1">
                      <div class="rt-book-badges">
                        <input type="checkbox" class="rt-book-cb" data-rt-cb="${esc(b.id)}" ${selectedBookIds.has(b.id) ? "checked" : ""} aria-label="选择 ${esc(b.title)}" />
                        <span class="badge">${esc(b.category || "技术书籍")}</span>
                        ${renderStatusBadge(b.status)}
                        ${linkedHtml}
                      </div>
                      <h3 class="rt-book-title">${esc(b.title)}</h3>
                      <div class="rt-book-meta">
                        ${b.author ? `<span>✍️ ${esc(b.author)}</span>` : ""}
                        <span>更新于 ${esc(uiCtx.formatTimeShort(b.updated_at || b.created_at))}</span>
                      </div>
                    </div>
                    ${renderStars(b.id, b.rating)}
                  </div>

                  <div class="rt-progress-section">
                    <div class="rt-progress-top">
                      <span style="color:var(--color-text-secondary);font-weight:600">阅读进度</span>
                      <span><strong>${progressText}</strong></span>
                    </div>
                    <div class="rt-progress-track">
                      <div class="rt-progress-fill ${b.status === "finished" ? "finished" : ""}" style="width:${Math.min(100, Math.max(0, pct))}%"></div>
                    </div>
                    <div class="rt-progress-controls">
                      <div class="rt-quick-btns">
                        <button type="button" class="btn btn-sm" data-rt-step="${esc(b.id)}" data-delta="-10">-10</button>
                        <button type="button" class="btn btn-sm" data-rt-step="${esc(b.id)}" data-delta="10">+10</button>
                        <button type="button" class="btn btn-sm" data-rt-custom-progress="${esc(b.id)}">自定义进度</button>
                      </div>
                      <select class="select select-sm rt-select-auto" data-rt-status-select="${esc(b.id)}" aria-label="阅读状态">
                        <option value="want" ${b.status === "want" ? "selected" : ""}>想读</option>
                        <option value="reading" ${b.status === "reading" ? "selected" : ""}>在读</option>
                        <option value="finished" ${b.status === "finished" ? "selected" : ""}>已读完</option>
                        <option value="paused" ${b.status === "paused" ? "selected" : ""}>已搁置</option>
                      </select>
                    </div>
                  </div>

                  ${tagsHtml ? `<div class="rt-book-tags">${tagsHtml}</div>` : ""}

                  <div class="rt-book-actions">
                    <div class="rt-actions-left">
                      <button type="button" class="btn btn-sm" data-rt-excerpts="${esc(b.id)}">✍️ 摘录与笔记 (${excerptCount})</button>
                      <button type="button" class="btn btn-sm" data-rt-digest="${esc(b.id)}">🤖 生成研读总结</button>
                    </div>
                    <div class="rt-actions-right">
                      <button type="button" class="btn btn-sm" data-rt-edit="${esc(b.id)}">✏️ 编辑</button>
                      <button type="button" class="btn btn-sm btn-ghost" style="color:var(--color-danger)" data-rt-del="${esc(b.id)}">删除</button>
                    </div>
                  </div>
                </div>
              `;
            })
            .join("")}
        </div>
      `;

      bindCardEvents();
      syncBatchUi();
      uiCtx.renderPagination(pagHost, {
        page: currentPage,
        pageSize: PAGE_SIZE,
        total: totalItems,
        onPageChange: (nextPage) => {
          currentPage = nextPage;
          loadBooks();
        },
      });
    }

    function findBookLocal(bookId) {
      return books.find((item) => item.id === bookId) || null;
    }

    async function patchBook(bookId, payload, okMsg = "") {
      try {
        await uiCtx.api.patch(`books/${encodeURIComponent(bookId)}`, payload);
        if (okMsg) uiCtx.showToast(okMsg, "success");
        await loadBooks();
      } catch (err) {
        uiCtx.showToast(err.message || "更新失败", "error");
      }
    }

    function bindCardEvents() {
      listHost.querySelectorAll(".rt-book-cb").forEach((cb) => {
        cb.onchange = () => {
          if (cb.checked) selectedBookIds.add(cb.dataset.rtCb);
          else selectedBookIds.delete(cb.dataset.rtCb);
          syncBatchUi();
        };
      });

      listHost.querySelectorAll("[data-rt-rate]").forEach((btn) => {
        btn.onclick = () => {
          const id = btn.dataset.rtRate;
          const score = Number(btn.dataset.score || 0);
          const book = findBookLocal(id);
          const nextRating = book && Number(book.rating) === score ? 0 : score;
          patchBook(id, { rating: nextRating });
        };
      });

      listHost.querySelectorAll("[data-rt-step]").forEach((btn) => {
        btn.onclick = () => {
          const id = btn.dataset.rtStep;
          const delta = Number(btn.dataset.delta || 0);
          const book = findBookLocal(id);
          if (!book) return;
          let nextVal = Math.max(0, Number(book.current_unit || 0) + delta);
          const totalU = Number(book.total_units || 0);
          if (totalU > 0 && nextVal > totalU) nextVal = totalU;
          patchBook(id, { current_unit: nextVal }, delta > 0 ? `已推进至 ${nextVal} ${book.unit_label || "页"}` : "");
        };
      });

      listHost.querySelectorAll("[data-rt-custom-progress]").forEach((btn) => {
        btn.onclick = () => {
          const book = findBookLocal(btn.dataset.rtCustomProgress);
          if (book) openProgressModal(book);
        };
      });

      listHost.querySelectorAll("[data-rt-status-select]").forEach((sel) => {
        sel.onchange = () => {
          const id = sel.dataset.rtStatusSelect;
          patchBook(id, { status: sel.value }, "阅读状态已更新");
        };
      });

      listHost.querySelectorAll("[data-rt-excerpts]").forEach((btn) => {
        btn.onclick = () => {
          const book = findBookLocal(btn.dataset.rtExcerpts);
          if (book) openExcerptsModal(book);
        };
      });

      listHost.querySelectorAll("[data-rt-digest]").forEach((btn) => {
        btn.onclick = () => {
          const book = findBookLocal(btn.dataset.rtDigest);
          if (book) openDigestModal(book);
        };
      });

      listHost.querySelectorAll("[data-rt-edit]").forEach((btn) => {
        btn.onclick = () => {
          const book = findBookLocal(btn.dataset.rtEdit);
          if (book) openBookModal(book);
        };
      });

      listHost.querySelectorAll("[data-rt-del]").forEach((btn) => {
        btn.onclick = async () => {
          const book = findBookLocal(btn.dataset.rtDel);
          if (!book) return;
          const ok = await uiCtx.confirmDialog({
            title: "删除书目",
            message: `确定删除《${book.title}》及其全部书摘笔记吗？该操作不可撤销。`,
            confirmText: "删除",
            dangerLevel: "high",
          });
          if (!ok) return;
          try {
            await uiCtx.api.del(`books/${encodeURIComponent(book.id)}`);
            uiCtx.showToast("书目已删除", "success");
            await loadBooks();
          } catch (err) {
            uiCtx.showToast(err.message || "删除失败", "error");
          }
        };
      });
    }

    function openProgressModal(book) {
      uiCtx.openModal({
        title: `调整进度 · ${book.title}`,
        bodyHtml: `
          <div class="rt-form-row">
            <div class="form-group">
              <label class="form-label">当前已读（${esc(book.unit_label || "页")}）</label>
              <input id="rt-prog-cur" class="input" type="number" min="0" value="${Number(book.current_unit || 0)}" />
            </div>
            <div class="form-group">
              <label class="form-label">总量（0 表示不设上限）</label>
              <input id="rt-prog-total" class="input" type="number" min="0" value="${Number(book.total_units || 0)}" />
            </div>
          </div>
          <div class="form-group" style="margin-bottom:0">
            <label class="form-label">阅读状态</label>
            <select id="rt-prog-status" class="select">
              <option value="want" ${book.status === "want" ? "selected" : ""}>想读</option>
              <option value="reading" ${book.status === "reading" ? "selected" : ""}>在读</option>
              <option value="finished" ${book.status === "finished" ? "selected" : ""}>已读完</option>
              <option value="paused" ${book.status === "paused" ? "selected" : ""}>已搁置</option>
            </select>
          </div>
        `,
        footerHtml: `
          <button type="button" class="btn" id="rt-prog-cancel">取消</button>
          <button type="button" class="btn btn-primary" id="rt-prog-save">保存进度</button>
        `,
        onMount: (box, close) => {
          box.querySelector("#rt-prog-cancel").onclick = close;
          box.querySelector("#rt-prog-save").onclick = async () => {
            const cur = Math.max(0, parseInt(box.querySelector("#rt-prog-cur").value || "0", 10) || 0);
            const tot = Math.max(0, parseInt(box.querySelector("#rt-prog-total").value || "0", 10) || 0);
            const status = box.querySelector("#rt-prog-status").value;
            close();
            await patchBook(book.id, { current_unit: cur, total_units: tot, status }, "进度已更新");
          };
        },
      });
    }

    async function openBookModal(book) {
      if (!knowledgeOptions.length) {
        await fetchKnowledgeOptions();
      }
      const isEdit = Boolean(book);
      const b = book || {
        title: "",
        author: "",
        category: "技术书籍",
        total_units: 300,
        current_unit: 0,
        unit_label: "页",
        status: "reading",
        rating: 0,
        linked_article_id: "",
        tags: [],
      };

      const catOpts = Array.from(new Set([...CATEGORY_PRESETS, b.category].filter(Boolean)));
      const artOptsHtml = [
        `<option value="">-- 不关联知识库文章 --</option>`,
        ...knowledgeOptions.map(
          (a) =>
            `<option value="${esc(a.id)}" ${b.linked_article_id === a.id ? "selected" : ""}>${esc(a.title)}</option>`
        ),
      ].join("");

      uiCtx.openModal({
        title: isEdit ? `编辑书目 · ${b.title}` : "添加书目 / 长文研读",
        bodyHtml: `
          <div class="form-group">
            <label class="form-label">书名 / 长文标题 *</label>
            <input id="rt-f-title" class="input" maxlength="200" value="${esc(b.title)}" placeholder="例如：Designing Data-Intensive Applications" />
          </div>
          <div class="rt-form-row">
            <div class="form-group">
              <label class="form-label">作者 / 来源</label>
              <input id="rt-f-author" class="input" maxlength="120" value="${esc(b.author)}" placeholder="例如：Martin Kleppmann" />
            </div>
            <div class="form-group">
              <label class="form-label">分类</label>
              <select id="rt-f-category" class="select">
                ${catOpts.map((c) => `<option value="${esc(c)}" ${b.category === c ? "selected" : ""}>${esc(c)}</option>`).join("")}
              </select>
            </div>
          </div>
          <div class="rt-form-row-3">
            <div class="form-group">
              <label class="form-label">当前已读</label>
              <input id="rt-f-cur" class="input" type="number" min="0" value="${Number(b.current_unit || 0)}" />
            </div>
            <div class="form-group">
              <label class="form-label">总页数/章节</label>
              <input id="rt-f-total" class="input" type="number" min="0" value="${Number(b.total_units || 0)}" />
            </div>
            <div class="form-group">
              <label class="form-label">计量单位</label>
              <input id="rt-f-unit" class="input" maxlength="20" value="${esc(b.unit_label || "页")}" placeholder="页 / 章 / 篇" />
            </div>
          </div>
          <div class="rt-form-row">
            <div class="form-group">
              <label class="form-label">阅读状态</label>
              <select id="rt-f-status" class="select">
                <option value="want" ${b.status === "want" ? "selected" : ""}>想读</option>
                <option value="reading" ${b.status === "reading" ? "selected" : ""}>在读</option>
                <option value="finished" ${b.status === "finished" ? "selected" : ""}>已读完</option>
                <option value="paused" ${b.status === "paused" ? "selected" : ""}>已搁置</option>
              </select>
            </div>
            <div class="form-group">
              <label class="form-label">评分（0~5）</label>
              <select id="rt-f-rating" class="select">
                <option value="0" ${Number(b.rating) === 0 ? "selected" : ""}>暂不评分</option>
                <option value="5" ${Number(b.rating) === 5 ? "selected" : ""}>★★★★★ (5)</option>
                <option value="4" ${Number(b.rating) === 4 ? "selected" : ""}>★★★★☆ (4)</option>
                <option value="3" ${Number(b.rating) === 3 ? "selected" : ""}>★★★☆☆ (3)</option>
                <option value="2" ${Number(b.rating) === 2 ? "selected" : ""}>★★☆☆☆ (2)</option>
                <option value="1" ${Number(b.rating) === 1 ? "selected" : ""}>★☆☆☆☆ (1)</option>
              </select>
            </div>
          </div>
          <div class="form-group">
            <label class="form-label">关联知识库长文（可选，状态变更时自动同步阅读状态）</label>
            <select id="rt-f-linked" class="select">${artOptsHtml}</select>
          </div>
          <div class="form-group" style="margin-bottom:0">
            <label class="form-label">标签（逗号分隔）</label>
            <input id="rt-f-tags" class="input" value="${esc((b.tags || []).join(", "))}" placeholder="例如：分布式系统, 架构, 精读" />
          </div>
        `,
        footerHtml: `
          <button type="button" class="btn" id="rt-f-cancel">取消</button>
          <button type="button" class="btn btn-primary" id="rt-f-save">${isEdit ? "保存修改" : "创建书目"}</button>
        `,
        onMount: (box, close) => {
          box.querySelector("#rt-f-cancel").onclick = close;
          box.querySelector("#rt-f-save").onclick = async () => {
            const title = box.querySelector("#rt-f-title").value.trim();
            if (!title) {
              uiCtx.showToast("请填写书名或长文标题", "error");
              return;
            }
            const tags = box
              .querySelector("#rt-f-tags")
              .value.split(/[,，]/)
              .map((s) => s.trim())
              .filter(Boolean);
            const payload = {
              title,
              author: box.querySelector("#rt-f-author").value.trim(),
              category: box.querySelector("#rt-f-category").value,
              current_unit: Math.max(0, parseInt(box.querySelector("#rt-f-cur").value || "0", 10) || 0),
              total_units: Math.max(0, parseInt(box.querySelector("#rt-f-total").value || "0", 10) || 0),
              unit_label: box.querySelector("#rt-f-unit").value.trim() || "页",
              status: box.querySelector("#rt-f-status").value,
              rating: parseInt(box.querySelector("#rt-f-rating").value || "0", 10) || 0,
              linked_article_id: box.querySelector("#rt-f-linked").value,
              tags,
            };
            const saveBtn = box.querySelector("#rt-f-save");
            saveBtn.disabled = true;
            try {
              if (isEdit) {
                await uiCtx.api.patch(`books/${encodeURIComponent(book.id)}`, payload);
                uiCtx.showToast("书目已更新", "success");
              } else {
                await uiCtx.api.post("books", payload);
                uiCtx.showToast("已添加到书单", "success");
              }
              close();
              await loadBooks();
            } catch (err) {
              uiCtx.showToast(err.message || "保存失败", "error");
              saveBtn.disabled = false;
            }
          };
        },
      });
    }

    function openExcerptsModal(initialBook) {
      let currentBook = initialBook;
      let editingExcerptId = null;

      function renderExcerptsHtml(book) {
        const list = book.excerpts || [];
        if (!list.length) {
          return `<div style="font-size:13px;color:var(--color-text-muted);padding:12px 0">暂无书摘，在下方记录第一条章节金句或研读思考吧。</div>`;
        }
        return list
          .map((ex) => {
            const loc = [ex.chapter, ex.page_ref].filter(Boolean).join(" · ") || "未标注章节";
            const saveBadge =
              ex.save_to === "knowledge"
                ? `<span class="badge badge-primary">已存知识库</span>`
                : ex.save_to === "record"
                  ? `<span class="badge badge-success">已存工作记录</span>`
                  : "";
            return `
              <div class="rt-excerpt-item" data-eid="${esc(ex.id)}">
                <div class="rt-excerpt-head">
                  <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                    <strong>${esc(loc)}</strong>
                    ${saveBadge}
                    <span>${esc(uiCtx.formatTimeShort(ex.created_at))}</span>
                  </div>
                  <div style="display:flex;gap:4px;flex-wrap:wrap">
                    <button type="button" class="btn btn-sm" data-rt-edit-ex="${esc(ex.id)}">✏️ 编辑</button>
                    <button type="button" class="btn btn-sm btn-ghost" style="color:var(--color-danger)" data-rt-del-ex="${esc(ex.id)}">删除</button>
                  </div>
                </div>
                ${ex.quote ? `<blockquote class="rt-excerpt-quote">${esc(ex.quote)}</blockquote>` : ""}
                ${ex.thought ? `<div class="rt-excerpt-thought">${esc(ex.thought)}</div>` : ""}
              </div>
            `;
          })
          .join("");
      }

      uiCtx.openModal({
        title: `✍️ 摘录与笔记 · ${currentBook.title}`,
        bodyHtml: `
          <div class="rt-excerpt-list" id="rt-ex-list">${renderExcerptsHtml(currentBook)}</div>
          <div style="border-top:1px solid var(--color-border);padding-top:12px">
            <div class="rt-form-row">
              <div class="form-group">
                <label class="form-label">章节 / 小节</label>
                <input id="rt-ex-chapter" class="input" maxlength="120" placeholder="例如：第 5 章 复制与一致性" />
              </div>
              <div class="form-group">
                <label class="form-label">页码 / 段落定位</label>
                <input id="rt-ex-page" class="input" maxlength="60" placeholder="例如：P158" />
              </div>
            </div>
            <div class="form-group">
              <label class="form-label">原文摘录</label>
              <textarea id="rt-ex-quote" class="textarea" rows="3" placeholder="摘录核心原句或关键定义…"></textarea>
            </div>
            <div class="form-group">
              <label class="form-label">个人思考与启发</label>
              <textarea id="rt-ex-thought" class="textarea" rows="3" placeholder="结合自身项目或理解写下思考…"></textarea>
            </div>
            <div class="form-group" id="rt-ex-saveto-wrap" style="margin-bottom:0">
              <label class="form-label">同步归档方式</label>
              <select id="rt-ex-saveto" class="select">
                <option value="none">仅保存在本书书摘中</option>
                <option value="knowledge">同时写入「知识库」文章</option>
                <option value="record">同时写入今日「工作记录」</option>
              </select>
            </div>
          </div>
        `,
        footerHtml: `
          <button type="button" class="btn hidden" id="rt-ex-cancel-edit">取消编辑</button>
          <button type="button" class="btn" id="rt-ex-close">关闭</button>
          <button type="button" class="btn btn-primary" id="rt-ex-add">添加摘录</button>
        `,
        onMount: (box, close) => {
          const listEl = box.querySelector("#rt-ex-list");
          const addBtn = box.querySelector("#rt-ex-add");
          const cancelEditBtn = box.querySelector("#rt-ex-cancel-edit");
          const saveToWrap = box.querySelector("#rt-ex-saveto-wrap");

          const resetExcerptForm = () => {
            editingExcerptId = null;
            box.querySelector("#rt-ex-chapter").value = "";
            box.querySelector("#rt-ex-page").value = "";
            box.querySelector("#rt-ex-quote").value = "";
            box.querySelector("#rt-ex-thought").value = "";
            addBtn.textContent = "添加摘录";
            cancelEditBtn.classList.add("hidden");
            saveToWrap.classList.remove("hidden");
          };
          cancelEditBtn.onclick = resetExcerptForm;

          function bindExcerptButtons() {
            listEl.querySelectorAll("[data-rt-edit-ex]").forEach((btn) => {
              btn.onclick = () => {
                const ex = (currentBook.excerpts || []).find((x) => x.id === btn.dataset.rtEditEx);
                if (!ex) return;
                editingExcerptId = ex.id;
                box.querySelector("#rt-ex-chapter").value = ex.chapter || "";
                box.querySelector("#rt-ex-page").value = ex.page_ref || "";
                box.querySelector("#rt-ex-quote").value = ex.quote || "";
                box.querySelector("#rt-ex-thought").value = ex.thought || "";
                addBtn.textContent = "保存摘录修改";
                cancelEditBtn.classList.remove("hidden");
                saveToWrap.classList.add("hidden");
              };
            });

            listEl.querySelectorAll("[data-rt-del-ex]").forEach((btn) => {
              btn.onclick = async () => {
                const eid = btn.dataset.rtDelEx;
                const ok = await uiCtx.confirmDialog({
                  title: "删除书摘",
                  message: "确认删除这条书摘记录？",
                  confirmText: "确认删除",
                  dangerLevel: "medium",
                });
                if (!ok) return;
                try {
                  const res = await uiCtx.api.del(
                    `books/${encodeURIComponent(currentBook.id)}/excerpts/${encodeURIComponent(eid)}`
                  );
                  if (editingExcerptId === eid) resetExcerptForm();
                  currentBook = res.item || currentBook;
                  listEl.innerHTML = renderExcerptsHtml(currentBook);
                  bindExcerptButtons();
                  uiCtx.showToast("书摘已删除", "success");
                  await loadBooks();
                } catch (err) {
                  uiCtx.showToast(err.message || "删除书摘失败", "error");
                }
              };
            });
          }

          bindExcerptButtons();
          box.querySelector("#rt-ex-close").onclick = close;
          addBtn.onclick = async () => {
            const chapter = box.querySelector("#rt-ex-chapter").value.trim();
            const page_ref = box.querySelector("#rt-ex-page").value.trim();
            const quote = box.querySelector("#rt-ex-quote").value.trim();
            const thought = box.querySelector("#rt-ex-thought").value.trim();
            const save_to = box.querySelector("#rt-ex-saveto").value;
            if (!quote && !thought) {
              uiCtx.showToast("请至少填写原文摘录或个人思考", "error");
              return;
            }
            addBtn.disabled = true;
            try {
              let res;
              if (editingExcerptId) {
                res = await uiCtx.api.patch(
                  `books/${encodeURIComponent(currentBook.id)}/excerpts/${encodeURIComponent(editingExcerptId)}`,
                  { chapter, page_ref, quote, thought }
                );
                uiCtx.showToast("书摘已更新", "success");
              } else {
                res = await uiCtx.api.post(`books/${encodeURIComponent(currentBook.id)}/excerpts`, {
                  chapter,
                  page_ref,
                  quote,
                  thought,
                  save_to,
                });
                uiCtx.showToast("书摘已保存", "success");
              }
              currentBook = res.item || currentBook;
              listEl.innerHTML = renderExcerptsHtml(currentBook);
              bindExcerptButtons();
              resetExcerptForm();
              await loadBooks();
            } catch (err) {
              uiCtx.showToast(err.message || "保存书摘失败", "error");
            } finally {
              addBtn.disabled = false;
            }
          };
        },
      });
    }

    function openDigestModal(book) {
      let lastSummary = "";

      uiCtx.openModal({
        title: `🤖 研读总结 · ${book.title}`,
        bodyHtml: `
          <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
            <label style="display:inline-flex;align-items:center;gap:6px;font-size:13px;cursor:pointer">
              <input type="checkbox" id="rt-dig-ai" checked />
              优先使用 AI 深度总结（未配置或超时自动降级本地提炼）
            </label>
            <button type="button" class="btn btn-primary btn-sm" id="rt-dig-run">✨ 生成预览</button>
          </div>
          <div id="rt-dig-status" style="font-size:12px;color:var(--color-text-muted);margin-top:8px">
            将基于本书当前进度及 ${(book.excerpts || []).length} 条书摘笔记生成结构化研读总结。
          </div>
          <div class="rt-digest-preview markdown-body" id="rt-dig-preview" style="display:none"></div>
        `,
        footerHtml: `
          <button type="button" class="btn" id="rt-dig-close">关闭</button>
          <button type="button" class="btn btn-primary" id="rt-dig-save-kb" disabled>💾 生成并保存到知识库</button>
        `,
        onMount: (box, close) => {
          const runBtn = box.querySelector("#rt-dig-run");
          const saveKbBtn = box.querySelector("#rt-dig-save-kb");
          const statusEl = box.querySelector("#rt-dig-status");
          const previewEl = box.querySelector("#rt-dig-preview");
          const aiChk = box.querySelector("#rt-dig-ai");

          box.querySelector("#rt-dig-close").onclick = close;

          async function runDigest(saveToKnowledge) {
            runBtn.disabled = true;
            saveKbBtn.disabled = true;
            statusEl.textContent = saveToKnowledge ? "正在生成并写入知识库…" : "正在整理书摘与生成总结…";
            try {
              const res = await uiCtx.api.post(`books/${encodeURIComponent(book.id)}/digest`, {
                use_ai: aiChk.checked,
                save_to_knowledge: saveToKnowledge,
              });
              lastSummary = res.summary || "";
              previewEl.style.display = "block";
              previewEl.innerHTML = uiCtx.renderSafeMarkdown(lastSummary);
              const modeTag = res.used_ai ? "AI 生成" : "本地结构化提炼";
              statusEl.textContent = `${modeTag} · ${res.message || "完成"}`;
              saveKbBtn.disabled = false;
              if (saveToKnowledge && res.saved_article?.id) {
                uiCtx.showToast(`已保存到知识库：${res.saved_article.title}`, "success");
                statusEl.innerHTML = `${esc(modeTag)} · 已保存为知识库文章：<a href="#/knowledge/${esc(res.saved_article.id)}">${esc(res.saved_article.title)}</a>`;
              }
            } catch (err) {
              statusEl.textContent = `生成失败：${err.message || "未知错误"}`;
              uiCtx.showToast(err.message || "生成研读总结失败", "error");
              if (lastSummary) saveKbBtn.disabled = false;
            } finally {
              runBtn.disabled = false;
            }
          }

          runBtn.onclick = () => runDigest(false);
          saveKbBtn.onclick = () => runDigest(true);

          // Automatically generate initial preview on open
          runDigest(false);
        },
      });
    }

    container.querySelector("#rt-add-btn").onclick = () => openBookModal(null);
    container.querySelector("#rt-refresh-btn").onclick = loadBooks;

    batchSelAllEl.onchange = () => {
      books.forEach((b) => {
        if (batchSelAllEl.checked) selectedBookIds.add(b.id);
        else selectedBookIds.delete(b.id);
      });
      renderBookList();
    };
    batchStatusBtn.onclick = async () => {
      const ids = Array.from(selectedBookIds);
      if (!ids.length) return;
      try {
        const res = await uiCtx.api.post("books/batch", { action: "status", book_ids: ids, status: batchStatusSel.value });
        selectedBookIds.clear();
        uiCtx.showToast(res.message || "批量状态更新完成", "success");
        await loadBooks();
      } catch (err) {
        uiCtx.showToast(err.message || "批量改状态失败", "error");
      }
    };
    batchDelBtn.onclick = async () => {
      const ids = Array.from(selectedBookIds);
      if (!ids.length) return;
      const ok = await uiCtx.confirmDialog({
        title: "批量删除书目",
        message: `确认永久删除选中的 ${ids.length} 本书目及其摘录笔记？`,
        confirmText: `确认删除 (${ids.length})`,
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        const res = await uiCtx.api.post("books/batch", { action: "delete", book_ids: ids });
        selectedBookIds.clear();
        uiCtx.showToast(res.message || "批量删除完成", "success");
        await loadBooks();
      } catch (err) {
        uiCtx.showToast(err.message || "批量删除失败", "error");
      }
    };

    searchInput.oninput = () => {
      searchQuery = searchInput.value;
      searchClearBtn.style.display = searchQuery ? "inline-flex" : "none";
      if (searchTimer) clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        currentPage = 1;
        loadBooks();
      }, 250);
    };
    searchInput.onkeydown = (e) => {
      if (e.key === "Enter") {
        if (searchTimer) clearTimeout(searchTimer);
        currentPage = 1;
        loadBooks();
      }
    };
    searchClearBtn.onclick = () => {
      searchInput.value = "";
      searchQuery = "";
      searchClearBtn.style.display = "none";
      currentPage = 1;
      loadBooks();
    };

    await loadBooks();
  }

  uiCtx.registerRoute("reading-tracker", {
    label: "书单与研读",
    icon: "📚",
    render: renderReadingTracker,
  });

  uiCtx.registerDashboardWidget({
    id: "reading-widget",
    title: "📚 在读书单与进度",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">加载中…</div>`;
      try {
        const res = await uiCtx.api.get("books?status=reading&page=1&page_size=3");
        const st = res.stats || {};
        const items = res.items || [];
        const dailyGoal = res.daily_goal_units ?? 20;
        const todayU = res.today_units ?? 0;

        const listHtml = items
          .map((b) => {
            const pct = Number(b.progress_pct || 0);
            const curU = Number(b.current_unit || 0);
            const totU = Number(b.total_units || 0);
            const uLabel = b.unit_label || "页";
            return `
              <div class="rt-widget-item">
                <div style="display:flex;justify-content:space-between;gap:8px;font-size:12.5px">
                  <strong style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(b.title)}</strong>
                  <span style="color:var(--color-text-muted);flex-shrink:0">${totU > 0 ? `${curU}/${totU}${esc(uLabel)} (${pct}%)` : `${curU}${esc(uLabel)}`}</span>
                </div>
                <div class="rt-progress-track" style="height:5px;margin-top:4px">
                  <div class="rt-progress-fill" style="width:${Math.min(100, Math.max(0, pct))}%"></div>
                </div>
              </div>
            `;
          })
          .join("");

        el.innerHTML = `
          <div style="display:flex;gap:12px;font-size:12px;margin-bottom:8px;flex-wrap:wrap">
            <span>在读 <strong>${st.reading ?? 0}</strong></span>
            <span>今日 <strong>${todayU} / ${dailyGoal}</strong></span>
            <span>平均进度 <strong>${st.avg_progress_pct ?? 0}%</strong></span>
          </div>
          ${listHtml || `<div style="font-size:12px;color:var(--color-text-muted)">暂无在读书目，去书单添加一本吧 📖</div>`}
          <div style="margin-top:10px"><a href="#/reading-tracker" class="btn btn-sm btn-primary">打开书单与研读 →</a></div>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${esc(err.message || "未知错误")}</div>`;
      }
    },
  });
}
