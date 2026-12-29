export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");
  const SOURCE_TYPE_LABELS = {
    rss: "RSS/Atom",
    json_feed: "JSON API",
    html_links: "网页榜单",
    manual_stream: "手工快讯",
  };

  function safeHttpUrl(url) {
    const val = String(url || "").trim();
    return /^https?:\/\//i.test(val) ? val : "";
  }

  function parseCsvList(raw) {
    return String(raw || "")
      .split(/[,，\n]/)
      .map((s) => s.trim())
      .filter(Boolean);
  }

  const SIDEBAR_OPEN_KEY = "worklog_hs_sidebar_open";

  function debounceLocal(fn, delay = 220) {
    let timer = null;
    return (...args) => {
      clearTimeout(timer);
      timer = setTimeout(() => fn(...args), delay);
    };
  }

  function localTodayStr() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }

  async function renderHotspots(container) {
    let selectedTopic = "";
    let selectedSourceId = "";
    let filterSourceType = "";
    let filterMatchStatus = "";
    let searchQ = "";
    let filterStartDate = "";
    let filterEndDate = "";
    let sortBy = "relevance";
    let currentPage = 1;
    let pageSize = 10;
    let overviewSeq = 0;
    const selectedSourceIds = new Set();
    const selectedItemIds = new Set();
    let sidebarOpen = false;
    try {
      sidebarOpen = sessionStorage.getItem(SIDEBAR_OPEN_KEY) === "1";
    } catch (_) {
      sidebarOpen = false;
    }
    let state = {
      focus: { topics: [], boost_keywords: [], mute_keywords: [] },
      sources: [],
      items: [],
      page: 1,
      page_size: 10,
      total_pages: 1,
      total_filtered: 0,
      stats: {},
    };
    let lastBriefing = "";

    container.innerHTML = `
      <div class="page-header hs-page-header">
        <div>
          <h1 class="page-title">🔥 今日热点聚合</h1>
          <div id="hs-subtitle" style="font-size:12px;color:var(--color-text-muted)">按关注点自动筛选与排序热点资讯</div>
        </div>
        <div class="hs-toolbar">
          <button type="button" class="btn btn-sm hs-sidebar-toggle ${sidebarOpen ? "is-open" : ""}" id="hs-toggle-sidebar-btn" aria-expanded="${sidebarOpen ? "true" : "false"}" title="展开或收起新闻源与消息来源配置侧边栏">
            <span>📡 消息源配置</span>
            <span class="badge" id="hs-sidebar-count">0/0</span>
          </button>
          <button type="button" class="btn btn-sm" id="hs-focus-btn">🎯 关注点设置</button>
          <button type="button" class="btn btn-sm" id="hs-settings-btn" title="自定义抓取数量、摘要/早报截断上限与请求超时">⚙️ 参数配置</button>
          <button type="button" class="btn btn-sm" id="hs-fetch-btn">🔄 抓取全部已选源</button>
          <button type="button" class="btn btn-sm btn-primary" id="hs-briefing-btn">✨ 生成今日热点早报</button>
        </div>
      </div>

      <div id="hs-topic-bar" class="hs-topic-bar"></div>

      <div class="hs-layout ${sidebarOpen ? "" : "hs-layout--collapsed"}" id="hs-layout">
        <aside class="hs-left-col" id="hs-sidebar" aria-label="新闻源与消息来源配置">
          <div class="card" style="margin-bottom:16px">
            <div class="hs-sidebar-head">
              <h3 class="hs-sidebar-title">📡 新闻源与消息来源</h3>
              <div class="hs-sidebar-head-actions">
                <button type="button" class="btn btn-sm" id="hs-restore-presets-btn" title="补齐系统内置精选源">恢复预设</button>
                <button type="button" class="btn btn-sm" id="hs-collapse-sidebar-btn" title="收起侧边配置面板">« 收起</button>
              </div>
            </div>
            <div class="hs-sidebar-batch-bar" id="hs-src-batch-bar">
              <div class="hs-btn-group">
                <label class="hs-check-inline">
                  <input type="checkbox" id="hs-src-select-all" />
                  <span>全选</span>
                </label>
                <span class="hs-sel-meta" id="hs-src-sel-count">已选 0</span>
                <button type="button" class="btn btn-sm" id="hs-src-all-btn" title="查看全部新闻源热点">全部</button>
              </div>
              <div class="hs-btn-group">
                <button type="button" class="btn btn-sm" id="hs-src-batch-enable" disabled>启用</button>
                <button type="button" class="btn btn-sm" id="hs-src-batch-disable" disabled>停用</button>
                <button type="button" class="btn btn-sm btn-danger" id="hs-src-batch-delete" disabled>移除</button>
              </div>
            </div>
            <div id="hs-sources-list" class="hs-source-list">
              <div style="color:var(--color-text-muted);font-size:13px">加载中…</div>
            </div>
          </div>

          <details class="card settings-module-card" id="hs-add-source-details" open>
            <summary class="settings-module-summary">
              <span class="settings-module-title">
                <span class="settings-module-chevron">▸</span>
                <span>➕ 添加自定义消息来源</span>
              </span>
            </summary>
            <div class="settings-module-body">
              <form id="hs-add-source-form">
              <div class="form-group">
                <label class="form-label">来源名称 *</label>
                <input id="hs-src-name" class="input" required placeholder="例如：机器之心 / 自建财经 API / 私人情报群" />
              </div>
              <div class="grid-2">
                <div class="form-group">
                  <label class="form-label">来源类型</label>
                  <select id="hs-src-type" class="select">
                    <option value="rss">RSS / Atom 订阅</option>
                    <option value="json_feed">JSON Feed / 热榜 API</option>
                    <option value="html_links">网页新闻榜单抓取</option>
                    <option value="manual_stream">手工快讯 / 自定义消息流</option>
                  </select>
                </div>
                <div class="form-group">
                  <label class="form-label">所属关注领域</label>
                  <select id="hs-src-topic" class="select"></select>
                </div>
              </div>
              <div class="form-group" id="hs-src-url-group">
                <label class="form-label">来源 URL *</label>
                <input id="hs-src-url" class="input" placeholder="https://example.com/feed.xml" />
              </div>
              <div class="hs-json-adv hidden" id="hs-json-fields">
                <div style="font-size:11px;color:var(--color-text-muted);margin-bottom:6px">JSON 字段映射（留空将自动识别 items/data/title/url）</div>
                <div class="grid-2">
                  <div class="form-group">
                    <label class="form-label">数组路径</label>
                    <input id="hs-json-path" class="input" placeholder="如 data.list" />
                  </div>
                  <div class="form-group">
                    <label class="form-label">标题字段</label>
                    <input id="hs-json-title" class="input" placeholder="如 title" />
                  </div>
                  <div class="form-group">
                    <label class="form-label">链接字段</label>
                    <input id="hs-json-url" class="input" placeholder="如 url" />
                  </div>
                  <div class="form-group">
                    <label class="form-label">摘要字段</label>
                    <input id="hs-json-summary" class="input" placeholder="如 desc" />
                  </div>
                </div>
              </div>
              <div class="form-group">
                <label class="form-label">备注说明（可选）</label>
                <input id="hs-src-desc" class="input" placeholder="记录该消息源覆盖的主题方向" />
              </div>
              <button type="submit" class="btn btn-primary btn-sm" id="hs-add-source-btn">添加并启用来源</button>
              </form>
            </div>
          </details>
        </aside>

        <div class="hs-right-col">
          <div class="card hidden" id="hs-briefing-card" style="margin-bottom:16px">
            <h3 class="card-title">
              <span>✨ 今日热点情报早报</span>
              <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
                <span class="badge" id="hs-briefing-mode">本地汇总</span>
                <button type="button" class="btn btn-sm" id="hs-save-brief-know">存入知识库</button>
                <button type="button" class="btn btn-sm" id="hs-save-brief-rec">存入工作记录</button>
              </div>
            </h3>
            <div class="hs-briefing-body markdown-body" id="hs-briefing-body"></div>
          </div>

          <div class="card" id="hs-items-card">
            <h3 class="card-title">
              <span id="hs-items-heading">🔥 今日热点资讯</span>
              <span style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
                <select id="hs-page-size" class="select select-sm" style="width:auto;min-width:104px" title="每页展示条数">
                  <option value="10" selected>10 条/页</option>
                  <option value="20">20 条/页</option>
                  <option value="30">30 条/页</option>
                </select>
                <span class="badge" id="hs-items-count">0 条</span>
              </span>
            </h3>
            <div class="hs-filter-bar" id="hs-filter-bar" role="search" aria-label="热点筛选与排序">
              <div class="hs-filter-row">
                <input id="hs-search-q" type="search" class="input task-filter-search" placeholder="搜索热点标题、摘要、来源或关键词…" aria-label="搜索热点" />
                <select id="hs-filter-source" class="select select-sm task-filter-select" aria-label="按新闻源筛选">
                  <option value="">全部来源</option>
                </select>
                <select id="hs-filter-type" class="select select-sm task-filter-select" aria-label="按来源类型筛选">
                  <option value="">全部类型</option>
                  <option value="rss">RSS/Atom</option>
                  <option value="json_feed">JSON API</option>
                  <option value="html_links">网页榜单</option>
                  <option value="manual_stream">手工快讯</option>
                </select>
                <select id="hs-filter-match" class="select select-sm task-filter-select" aria-label="按关注点匹配筛选">
                  <option value="">全部关注度</option>
                  <option value="matched">已命中关注点</option>
                  <option value="high">高相关 (≥10分)</option>
                  <option value="unmatched">未命中关注点</option>
                </select>
              </div>
              <div class="hs-filter-row">
                <input id="hs-filter-start" type="date" class="input input-sm task-filter-date" title="抓取开始日期" aria-label="抓取开始日期" />
                <span class="task-filter-sep">～</span>
                <input id="hs-filter-end" type="date" class="input input-sm task-filter-date" title="抓取结束日期" aria-label="抓取结束日期" />
                <select id="hs-filter-sort" class="select select-sm task-filter-select" aria-label="热点排序方式">
                  <option value="relevance">综合热度优先</option>
                  <option value="-fetched_at">最新抓取优先</option>
                  <option value="fetched_at">最早抓取优先</option>
                  <option value="title">标题名称排序</option>
                </select>
                <button type="button" class="btn btn-sm hs-filter-reset-btn" id="hs-filter-reset">重置筛选</button>
              </div>
            </div>
            <div class="hs-batch-bar" id="hs-items-batch-bar">
              <div class="hs-btn-group">
                <label class="hs-check-inline">
                  <input type="checkbox" id="hs-item-select-all" />
                  <span>全选本页</span>
                </label>
                <span class="badge" id="hs-item-sel-count">已选 0 项</span>
                <button type="button" class="btn btn-sm hidden" id="hs-item-clear-sel">取消选择</button>
              </div>
              <div class="hs-batch-actions">
                <button type="button" class="btn btn-sm" id="hs-batch-save-know" disabled>📥 批量存知识库</button>
                <button type="button" class="btn btn-sm" id="hs-batch-save-rec" disabled>📝 批量存工作记录</button>
                <button type="button" class="btn btn-sm" id="hs-batch-briefing" disabled>✨ 所选生成早报</button>
                <button type="button" class="btn btn-sm btn-danger" id="hs-batch-delete" disabled>🗑️ 批量删除</button>
              </div>
            </div>
            <div id="hs-items-list" class="hs-items-list">
              <div style="color:var(--color-text-muted);font-size:13px">加载中…</div>
            </div>
            <div id="hs-pagination"></div>
          </div>
        </div>
      </div>
    `;

    const subtitleEl = container.querySelector("#hs-subtitle");
    const layoutEl = container.querySelector("#hs-layout");
    const toggleSidebarBtn = container.querySelector("#hs-toggle-sidebar-btn");
    const sidebarCountEl = container.querySelector("#hs-sidebar-count");
    const topicBarEl = container.querySelector("#hs-topic-bar");
    const sourcesListEl = container.querySelector("#hs-sources-list");
    const itemsCardEl = container.querySelector("#hs-items-card");
    const itemsListEl = container.querySelector("#hs-items-list");
    const itemsHeadingEl = container.querySelector("#hs-items-heading");
    const itemsCountEl = container.querySelector("#hs-items-count");
    const pageSizeSelect = container.querySelector("#hs-page-size");
    const paginationEl = container.querySelector("#hs-pagination");
    const searchInputEl = container.querySelector("#hs-search-q");
    const sourceFilterEl = container.querySelector("#hs-filter-source");
    const typeFilterEl = container.querySelector("#hs-filter-type");
    const matchFilterEl = container.querySelector("#hs-filter-match");
    const startFilterEl = container.querySelector("#hs-filter-start");
    const endFilterEl = container.querySelector("#hs-filter-end");
    const sortFilterEl = container.querySelector("#hs-filter-sort");
    const resetFilterBtn = container.querySelector("#hs-filter-reset");
    const srcSelectAllCb = container.querySelector("#hs-src-select-all");
    const srcSelCountEl = container.querySelector("#hs-src-sel-count");
    const srcBatchEnableBtn = container.querySelector("#hs-src-batch-enable");
    const srcBatchDisableBtn = container.querySelector("#hs-src-batch-disable");
    const srcBatchDeleteBtn = container.querySelector("#hs-src-batch-delete");
    const itemSelectAllCb = container.querySelector("#hs-item-select-all");
    const itemSelCountEl = container.querySelector("#hs-item-sel-count");
    const itemClearSelBtn = container.querySelector("#hs-item-clear-sel");
    const batchSaveKnowBtn = container.querySelector("#hs-batch-save-know");
    const batchSaveRecBtn = container.querySelector("#hs-batch-save-rec");
    const batchBriefingBtn = container.querySelector("#hs-batch-briefing");
    const batchDeleteBtn = container.querySelector("#hs-batch-delete");
    const srcTopicSelect = container.querySelector("#hs-src-topic");
    const srcTypeSelect = container.querySelector("#hs-src-type");
    const srcUrlGroup = container.querySelector("#hs-src-url-group");
    const jsonAdvEl = container.querySelector("#hs-json-fields");
    const briefingCard = container.querySelector("#hs-briefing-card");
    const briefingBody = container.querySelector("#hs-briefing-body");
    const briefingMode = container.querySelector("#hs-briefing-mode");

    function syncSidebarUi() {
      layoutEl?.classList.toggle("hs-layout--collapsed", !sidebarOpen);
      if (toggleSidebarBtn) {
        toggleSidebarBtn.classList.toggle("is-open", sidebarOpen);
        toggleSidebarBtn.setAttribute("aria-expanded", sidebarOpen ? "true" : "false");
      }
      try {
        sessionStorage.setItem(SIDEBAR_OPEN_KEY, sidebarOpen ? "1" : "0");
      } catch (_) {}
    }

    function syncSourceBatchUi() {
      const validIds = new Set((state.sources || []).map((s) => s.id));
      for (const id of [...selectedSourceIds]) {
        if (!validIds.has(id)) selectedSourceIds.delete(id);
      }
      const total = validIds.size;
      const cnt = selectedSourceIds.size;
      if (srcSelCountEl) srcSelCountEl.textContent = `已选 ${cnt}`;
      if (srcSelectAllCb) {
        srcSelectAllCb.checked = total > 0 && cnt === total;
        srcSelectAllCb.indeterminate = cnt > 0 && cnt < total;
      }
      if (srcBatchEnableBtn) srcBatchEnableBtn.disabled = cnt === 0;
      if (srcBatchDisableBtn) srcBatchDisableBtn.disabled = cnt === 0;
      if (srcBatchDeleteBtn) srcBatchDeleteBtn.disabled = cnt === 0;
    }

    function syncItemBatchUi() {
      const pageItems = state.items || [];
      const pageIds = pageItems.map((it) => it.id).filter(Boolean);
      const checkedOnPage = pageIds.filter((id) => selectedItemIds.has(id)).length;
      const cnt = selectedItemIds.size;
      if (itemSelCountEl) itemSelCountEl.textContent = `已选 ${cnt} 项`;
      if (itemSelectAllCb) {
        itemSelectAllCb.checked = pageIds.length > 0 && checkedOnPage === pageIds.length;
        itemSelectAllCb.indeterminate = checkedOnPage > 0 && checkedOnPage < pageIds.length;
      }
      if (itemClearSelBtn) itemClearSelBtn.classList.toggle("hidden", cnt === 0);
      if (batchSaveKnowBtn) batchSaveKnowBtn.disabled = cnt === 0;
      if (batchSaveRecBtn) batchSaveRecBtn.disabled = cnt === 0;
      if (batchBriefingBtn) batchBriefingBtn.disabled = cnt === 0;
      if (batchDeleteBtn) batchDeleteBtn.disabled = cnt === 0;
    }

    function topicMeta(tid) {
      return (state.focus.topics || []).find((t) => t.id === tid);
    }

    function paintTopicSelectors() {
      const topics = state.focus.topics || [];
      srcTopicSelect.innerHTML = topics
        .map((t) => `<option value="${esc(t.id)}">${esc(t.icon || "🔥")} ${esc(t.name)}</option>`)
        .join("");

      const tc = state.stats?.topic_counts || {};
      const enabledTopics = topics.filter((t) => t.enabled);
      const chips = [
        `<button type="button" class="hs-topic-chip ${selectedTopic === "" ? "active" : ""}" data-hs-topic="">🌐 全部热点 <span class="badge">${Number(state.stats?.total_cached || 0)}</span></button>`,
        ...enabledTopics.map(
          (t) =>
            `<button type="button" class="hs-topic-chip ${selectedTopic === t.id ? "active" : ""}" data-hs-topic="${esc(t.id)}">${esc(t.icon || "🔥")} ${esc(t.name)} <span class="badge">${Number(tc[t.id] || 0)}</span></button>`
        ),
      ];
      topicBarEl.innerHTML = chips.join("");
      topicBarEl.querySelectorAll("[data-hs-topic]").forEach((btn) => {
        btn.onclick = () => {
          selectedTopic = btn.dataset.hsTopic || "";
          currentPage = 1;
          refreshOverview();
        };
      });
    }

    function paintSourceFilterOptions() {
      const sources = state.sources || [];
      sourceFilterEl.innerHTML = [
        `<option value="">全部来源</option>`,
        ...sources.map(
          (s) => `<option value="${esc(s.id)}">${esc(s.name)} (${Number(s.item_count || 0)})</option>`
        ),
      ].join("");
      sourceFilterEl.value = sources.some((s) => s.id === selectedSourceId) ? selectedSourceId : "";
    }

    function paintSources() {
      paintSourceFilterOptions();
      const sources = state.sources || [];
      if (!sources.length) {
        sourcesListEl.innerHTML = `<div style="color:var(--color-text-muted);font-size:13px">暂无新闻源，可点击「恢复预设」或下方添加自定义消息来源。</div>`;
        syncSourceBatchUi();
        return;
      }
      sourcesListEl.innerHTML = sources
        .map((s) => {
          const tm = topicMeta(s.topic_id);
          const topicBadge = tm ? `${esc(tm.icon || "🔥")} ${esc(tm.name)}` : esc(s.topic_id || "综合");
          const isActive = selectedSourceId === s.id;
          const isManual = s.source_type === "manual_stream";
          const isSel = selectedSourceIds.has(s.id);
          const fetchMeta = s.last_fetched_at ? `更新：${esc(uiCtx.formatTimeShort(s.last_fetched_at))}` : "尚未拉取";
          return `
            <div class="hs-source-item ${isActive ? "active" : ""}">
              <div class="hs-source-top">
                <div class="hs-source-check">
                  <input type="checkbox" class="hs-src-cb" data-select-src="${esc(s.id)}" ${isSel ? "checked" : ""} aria-label="选择新闻源：${esc(s.name)}" title="勾选参与批量操作" />
                  <button type="button" class="hs-source-name" data-filter-src="${esc(s.id)}" title="点击筛选该来源新闻">${esc(s.name)}</button>
                </div>
                <label class="hs-src-enable-pill ${s.enabled ? "is-enabled" : ""}" title="勾选启用或停用该新闻源">
                  <input type="checkbox" data-toggle-src="${esc(s.id)}" ${s.enabled ? "checked" : ""} />
                  <span>${s.enabled ? "启用" : "停用"}</span>
                </label>
              </div>
              ${s.url ? `<div class="hs-source-url">${esc(s.url)}</div>` : ""}
              ${s.description ? `<div style="font-size:11px;color:var(--color-text-secondary);margin-top:3px">${esc(s.description)}</div>` : ""}
              <div class="hs-source-meta">
                <span class="badge">${esc(SOURCE_TYPE_LABELS[s.source_type] || s.source_type)}</span>
                <span class="badge">${topicBadge}</span>
                <span>${Number(s.item_count || 0)} 条</span>
                <span>${fetchMeta}</span>
              </div>
              ${s.last_error ? `<div class="hs-source-error">⚠️ ${esc(s.last_error)}</div>` : ""}
              <div class="hs-source-actions">
                ${
                  isManual
                    ? `<button type="button" class="btn btn-sm btn-primary" data-add-manual="${esc(s.id)}">+ 录入快讯</button>`
                    : `<button type="button" class="btn btn-sm" data-fetch-src="${esc(s.id)}">↻ 抓取</button>`
                }
                <button type="button" class="btn btn-sm" data-edit-src="${esc(s.id)}">✏️ 编辑</button>
                <button type="button" class="btn btn-sm btn-danger" data-del-src="${esc(s.id)}">移除</button>
              </div>
            </div>
          `;
        })
        .join("");

      sourcesListEl.querySelectorAll("[data-select-src]").forEach((cb) => {
        cb.onchange = () => {
          if (cb.checked) selectedSourceIds.add(cb.dataset.selectSrc);
          else selectedSourceIds.delete(cb.dataset.selectSrc);
          syncSourceBatchUi();
        };
      });

      sourcesListEl.querySelectorAll("[data-toggle-src]").forEach((cb) => {
        cb.onchange = async () => {
          try {
            await uiCtx.api.patch(`sources/${encodeURIComponent(cb.dataset.toggleSrc)}`, { enabled: cb.checked });
            uiCtx.showToast(cb.checked ? "已启用新闻源" : "已停用新闻源", "success");
            refreshOverview();
          } catch (err) {
            uiCtx.showToast(err.message || "更新失败", "error");
            cb.checked = !cb.checked;
          }
        };
      });

      sourcesListEl.querySelectorAll("[data-filter-src]").forEach((btn) => {
        btn.onclick = () => {
          selectedSourceId = selectedSourceId === btn.dataset.filterSrc ? "" : btn.dataset.filterSrc;
          currentPage = 1;
          refreshOverview();
        };
      });

      sourcesListEl.querySelectorAll("[data-fetch-src]").forEach((btn) => {
        btn.onclick = async () => {
          btn.disabled = true;
          btn.textContent = "抓取中…";
          try {
            const res = await uiCtx.api.post("fetch", { source_id: btn.dataset.fetchSrc });
            if (res.discarded_sources) uiCtx.showToast("新闻源已变更或有更新的抓取请求，本次结果已忽略", "warning");
            else uiCtx.showToast(`抓取完成：新增 ${res.new_items || 0} 条`, res.failed_sources ? "warning" : "success");
            await refreshOverview();
          } catch (err) {
            uiCtx.showToast(err.message || "抓取失败", "error");
          } finally {
            if (btn.isConnected) {
              btn.disabled = false;
              btn.textContent = "↻ 抓取";
            }
          }
        };
      });

      sourcesListEl.querySelectorAll("[data-add-manual]").forEach((btn) => {
        btn.onclick = () => openManualItemModal(btn.dataset.addManual);
      });

      sourcesListEl.querySelectorAll("[data-edit-src]").forEach((btn) => {
        btn.onclick = () => {
          const found = (state.sources || []).find((it) => it.id === btn.dataset.editSrc);
          if (found) openEditSourceModal(found);
        };
      });

      sourcesListEl.querySelectorAll("[data-del-src]").forEach((btn) => {
        btn.onclick = async () => {
          const ok = await uiCtx.confirmDialog({
            title: "移除新闻源",
            message: "确认移除该新闻源及其缓存热点条目吗？（内置源可随时通过「恢复预设」找回）",
            confirmText: "确认移除",
          });
          if (!ok) return;
          try {
            await uiCtx.api.del(`sources/${encodeURIComponent(btn.dataset.delSrc)}`);
            if (selectedSourceId === btn.dataset.delSrc) selectedSourceId = "";
            uiCtx.showToast("新闻源已移除", "info");
            refreshOverview();
          } catch (err) {
            uiCtx.showToast(err.message || "移除失败", "error");
          }
        };
      });
      syncSourceBatchUi();
    }

    function paintItems() {
      const items = state.items || [];
      const totalFiltered = Number(state.total_filtered ?? items.length);
      const curPage = Number(state.page || currentPage || 1);
      const curSize = Number(state.page_size || pageSize || 10);
      const totalPages = Number(state.total_pages || Math.max(1, Math.ceil(totalFiltered / curSize)));
      itemsCountEl.textContent = totalFiltered > curSize ? `第 ${curPage}/${totalPages} 页 · 共 ${totalFiltered} 条` : `${totalFiltered} 条`;
      const activeSrc = (state.sources || []).find((s) => s.id === selectedSourceId);
      const activeTopic = topicMeta(selectedTopic);
      if (activeSrc) {
        itemsHeadingEl.textContent = `📡 ${activeSrc.name}`;
      } else if (activeTopic) {
        itemsHeadingEl.textContent = `${activeTopic.icon || "🔥"} ${activeTopic.name} 热点`;
      } else {
        itemsHeadingEl.textContent = "🔥 今日热点资讯";
      }

      if (!items.length) {
        const hasActiveFilter = Boolean(
          selectedTopic ||
            selectedSourceId ||
            filterSourceType ||
            filterMatchStatus ||
            searchQ.trim() ||
            filterStartDate ||
            filterEndDate
        );
        itemsListEl.innerHTML = `<div style="color:var(--color-text-muted);font-size:13px">${
          hasActiveFilter
            ? "暂无匹配当前筛选条件的热点条目，可点击「重置筛选」或调整过滤条件查看全部热点。"
            : "暂无匹配热点条目，可展开「📡 消息源配置」启用/添加来源并点击「🔄 抓取全部已选源」。"
        }</div>`;
        uiCtx.renderPagination(paginationEl, { page: 1, pageSize: curSize, total: 0, onPageChange: () => {} });
        syncItemBatchUi();
        return;
      }

      itemsListEl.innerHTML = items
        .map((it, idx) => {
          const href = safeHttpUrl(it.link);
          const titleHtml = href
            ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer" class="hs-item-title">${esc(it.title)}</a>`
            : `<span class="hs-item-title">${esc(it.title)}</span>`;
          const score = Number(it.relevance_score || 0);
          const isChecked = selectedItemIds.has(it.id);
          const mtopicBadges = (it.matched_topics || [])
            .map((tid) => {
              const tm = topicMeta(tid);
              return `<span class="badge badge-primary">${esc(tm ? `${tm.icon || ""} ${tm.name}` : tid)}</span>`;
            })
            .join(" ");
          const kwsHtml = (it.matched_keywords || [])
            .map((kw) => `<span class="badge">#${esc(kw)}</span>`)
            .join(" ");
          const timeText = it.published || (it.fetched_at ? uiCtx.formatTimeShort(it.fetched_at) : "");

          return `
            <div class="hs-item-card ${score > 0 ? "is-matched" : ""} ${isChecked ? "is-selected" : ""}">
              <div class="hs-item-head">
                <div class="hs-item-title-wrap">
                  <input type="checkbox" class="hs-item-cb" data-item-cb="${esc(it.id)}" ${isChecked ? "checked" : ""} aria-label="选择热点：${esc(it.title)}" />
                  <div>${titleHtml}</div>
                </div>
                ${score > 0 ? `<span class="badge badge-primary" title="匹配关注点得分">🔥 ${score}</span>` : ""}
              </div>
              <div class="hs-item-meta">
                <span class="badge">${esc(it.source_name || "未知来源")}</span>
                ${mtopicBadges}
                ${kwsHtml}
                ${timeText ? `<span>${esc(timeText)}</span>` : ""}
              </div>
              ${it.summary ? `<div class="hs-item-summary">${esc(it.summary)}</div>` : ""}
              <div class="hs-item-actions">
                <button type="button" class="btn btn-sm" data-save-item="${idx}" data-target="knowledge">📥 存知识库</button>
                <button type="button" class="btn btn-sm" data-save-item="${idx}" data-target="record">📝 存工作记录</button>
                ${href ? `<a href="#/clipper?url=${encodeURIComponent(href)}" class="btn btn-sm">✂️ 剪藏深读</a>` : ""}
              </div>
            </div>
          `;
        })
        .join("");

      itemsListEl.querySelectorAll("[data-item-cb]").forEach((cb) => {
        cb.onchange = () => {
          const iid = cb.dataset.itemCb;
          if (cb.checked) selectedItemIds.add(iid);
          else selectedItemIds.delete(iid);
          cb.closest(".hs-item-card")?.classList.toggle("is-selected", cb.checked);
          syncItemBatchUi();
        };
      });

      itemsListEl.querySelectorAll("[data-save-item]").forEach((btn) => {
        btn.onclick = async () => {
          const it = items[Number(btn.dataset.saveItem)];
          const target = btn.dataset.target || "knowledge";
          if (!it) return;
          btn.disabled = true;
          try {
            const tags = [
              ...(it.matched_topics || []).map((tid) => topicMeta(tid)?.name || tid),
              ...(it.matched_keywords || []),
            ];
            const res = await uiCtx.api.post("save", {
              target,
              title: it.title,
              content: it.summary || "",
              link: it.link || "",
              tags,
              reading_status: "unread",
              source_name: it.source_name || "",
            });
            await uiCtx.refreshLookups();
            uiCtx.showToast(target === "record" ? "已存入工作记录" : "已存入知识库", "success");
            if (res.href) btn.textContent = "✓ 已存档";
          } catch (err) {
            uiCtx.showToast(err.message || "保存失败", "error");
            btn.disabled = false;
          }
        };
      });

      uiCtx.renderPagination(paginationEl, {
        page: curPage,
        pageSize: curSize,
        total: totalFiltered,
        onPageChange: (nextPage) => {
          currentPage = nextPage;
          refreshOverview().then(() => {
            itemsCardEl?.scrollIntoView?.({ behavior: "smooth", block: "start" });
          });
        },
      });
      syncItemBatchUi();
    }

    function openEditSourceModal(src) {
      const topics = state.focus.topics || [];
      const topicOpts = topics
        .map(
          (t) =>
            `<option value="${esc(t.id)}" ${src.topic_id === t.id ? "selected" : ""}>${esc(t.icon || "🔥")} ${esc(t.name)}</option>`
        )
        .join("");
      const typeOpts = Object.entries(SOURCE_TYPE_LABELS)
        .map(
          ([k, lbl]) =>
            `<option value="${esc(k)}" ${(src.source_type || "rss") === k ? "selected" : ""}>${esc(lbl)}</option>`
        )
        .join("");

      uiCtx.openModal({
        title: `✏️ 编辑消息来源：${src.name || ""}`,
        bodyHtml: `
          <div class="form-group">
            <label class="form-label">来源名称 *</label>
            <input id="hs-es-name" class="input" value="${esc(src.name || "")}" />
          </div>
          <div class="grid-2">
            <div class="form-group">
              <label class="form-label">来源类型</label>
              <select id="hs-es-type" class="select">${typeOpts}</select>
            </div>
            <div class="form-group">
              <label class="form-label">所属关注领域</label>
              <select id="hs-es-topic" class="select">${topicOpts}</select>
            </div>
          </div>
          <div class="form-group ${(src.source_type || "rss") === "manual_stream" ? "hidden" : ""}" id="hs-es-url-group">
            <label class="form-label">来源 URL *</label>
            <input id="hs-es-url" class="input" value="${esc(src.url || "")}" placeholder="https://..." />
          </div>
          <div class="hs-json-adv ${(src.source_type || "rss") === "json_feed" ? "" : "hidden"}" id="hs-es-json-fields">
            <div style="font-size:11px;color:var(--color-text-muted);margin-bottom:6px">JSON 字段映射（留空自动识别）</div>
            <div class="grid-2">
              <div class="form-group">
                <label class="form-label">数组路径</label>
                <input id="hs-es-jpath" class="input" value="${esc(src.json_items_path || "")}" placeholder="如 data.list" />
              </div>
              <div class="form-group">
                <label class="form-label">标题字段</label>
                <input id="hs-es-jtitle" class="input" value="${esc(src.title_field || "")}" placeholder="如 title" />
              </div>
              <div class="form-group">
                <label class="form-label">链接字段</label>
                <input id="hs-es-jurl" class="input" value="${esc(src.url_field || "")}" placeholder="如 url" />
              </div>
              <div class="form-group">
                <label class="form-label">摘要字段</label>
                <input id="hs-es-jsum" class="input" value="${esc(src.summary_field || "")}" placeholder="如 desc" />
              </div>
            </div>
          </div>
          <div class="form-group">
            <label class="form-label">备注说明（可选）</label>
            <input id="hs-es-desc" class="input" value="${esc(src.description || "")}" />
          </div>
          <label class="settings-check-label" style="margin-bottom:0">
            <input type="checkbox" id="hs-es-enabled" ${src.enabled ? "checked" : ""} />
            启用该新闻源参与热点聚合
          </label>
        `,
        footerHtml: `
          <button type="button" class="btn" id="hs-es-cancel">取消</button>
          <button type="button" class="btn" id="hs-es-save">保存修改</button>
          <button type="button" class="btn btn-primary ${(src.source_type || "rss") === "manual_stream" ? "hidden" : ""}" id="hs-es-save-fetch">保存并立即抓取</button>
        `,
        onMount: (box, close) => {
          const typeSel = box.querySelector("#hs-es-type");
          const urlWrap = box.querySelector("#hs-es-url-group");
          const jsonWrap = box.querySelector("#hs-es-json-fields");
          const saveFetchBtn = box.querySelector("#hs-es-save-fetch");
          const saveBtn = box.querySelector("#hs-es-save");

          typeSel.onchange = () => {
            const tp = typeSel.value;
            urlWrap.classList.toggle("hidden", tp === "manual_stream");
            jsonWrap.classList.toggle("hidden", tp !== "json_feed");
            saveFetchBtn.classList.toggle("hidden", tp === "manual_stream");
          };

          const submitUpdate = async (andFetch) => {
            const name = box.querySelector("#hs-es-name").value.trim();
            const source_type = typeSel.value;
            const url = box.querySelector("#hs-es-url").value.trim();
            if (!name) return uiCtx.showToast("来源名称不能为空", "warning");
            if (source_type !== "manual_stream" && !url) {
              return uiCtx.showToast("请填写有效的来源 URL", "warning");
            }
            saveBtn.disabled = true;
            saveFetchBtn.disabled = true;
            try {
              await uiCtx.api.patch(`sources/${encodeURIComponent(src.id)}`, {
                name,
                source_type,
                topic_id: box.querySelector("#hs-es-topic").value,
                url: source_type === "manual_stream" ? "" : url,
                description: box.querySelector("#hs-es-desc").value.trim(),
                enabled: box.querySelector("#hs-es-enabled").checked,
                json_items_path: box.querySelector("#hs-es-jpath").value.trim(),
                title_field: box.querySelector("#hs-es-jtitle").value.trim(),
                url_field: box.querySelector("#hs-es-jurl").value.trim(),
                summary_field: box.querySelector("#hs-es-jsum").value.trim(),
              });
              if (andFetch && source_type !== "manual_stream") {
                const fres = await uiCtx.api.post("fetch", { source_id: src.id });
                if (fres.discarded_sources) uiCtx.showToast("配置已保存，本次抓取结果已过期，请查看最新状态", "warning");
                else uiCtx.showToast(`已保存并抓取：新增 ${fres.new_items || 0} 条`, fres.failed_sources ? "warning" : "success");
              } else {
                uiCtx.showToast("新闻源配置已更新", "success");
              }
              close();
              await refreshOverview();
            } catch (err) {
              uiCtx.showToast(err.message || "保存修改失败", "error");
              saveBtn.disabled = false;
              saveFetchBtn.disabled = false;
            }
          };

          box.querySelector("#hs-es-cancel").onclick = close;
          saveBtn.onclick = () => submitUpdate(false);
          saveFetchBtn.onclick = () => submitUpdate(true);
        },
      });
    }

    function openManualItemModal(sourceId) {
      const topics = state.focus.topics || [];
      const src = (state.sources || []).find((s) => s.id === sourceId);
      const topicOpts = topics
        .map(
          (t) =>
            `<option value="${esc(t.id)}" ${src?.topic_id === t.id ? "selected" : ""}>${esc(t.icon || "🔥")} ${esc(t.name)}</option>`
        )
        .join("");

      uiCtx.openModal({
        title: `📝 录入自定义热点：${src?.name || ""}`,
        bodyHtml: `
          <div class="form-group">
            <label class="form-label">热点标题 *</label>
            <input id="hs-m-title" class="input" placeholder="输入热点事件标题或快讯正文…" />
          </div>
          <div class="grid-2">
            <div class="form-group">
              <label class="form-label">所属关注领域</label>
              <select id="hs-m-topic" class="select">${topicOpts}</select>
            </div>
            <div class="form-group">
              <label class="form-label">原文链接（可选）</label>
              <input id="hs-m-link" class="input" placeholder="https://..." />
            </div>
          </div>
          <div class="form-group">
            <label class="form-label">内容摘要 / 备注（可选）</label>
            <textarea id="hs-m-summary" class="textarea" rows="4" placeholder="补充事件要点、来源群聊摘录或分析…"></textarea>
          </div>
        `,
        footerHtml: `<button type="button" class="btn" id="hs-m-cancel">取消</button><button type="button" class="btn btn-primary" id="hs-m-submit">立即录入</button>`,
        onMount: (box, close) => {
          box.querySelector("#hs-m-title").focus();
          box.querySelector("#hs-m-cancel").onclick = close;
          box.querySelector("#hs-m-submit").onclick = async () => {
            const title = box.querySelector("#hs-m-title").value.trim();
            if (!title) return uiCtx.showToast("请输入热点标题", "warning");
            try {
              await uiCtx.api.post(`sources/${encodeURIComponent(sourceId)}/manual-item`, {
                title,
                topic_id: box.querySelector("#hs-m-topic").value,
                link: box.querySelector("#hs-m-link").value.trim(),
                summary: box.querySelector("#hs-m-summary").value.trim(),
              });
              close();
              uiCtx.showToast("自定义热点已录入并参与热度排序", "success");
              refreshOverview();
            } catch (err) {
              uiCtx.showToast(err.message || "录入失败", "error");
            }
          };
        },
      });
    }

    function openFocusModal() {
      const focus = JSON.parse(JSON.stringify(state.focus || { topics: [], boost_keywords: [], mute_keywords: [] }));

      const renderRowsHtml = (topics) =>
        topics
          .map(
            (t, idx) => `
          <div class="hs-focus-row" data-focus-idx="${idx}">
            <div class="hs-focus-row-head">
              <label class="settings-check-label" style="margin:0;font-weight:600">
                <input type="checkbox" class="hs-f-enabled" ${t.enabled ? "checked" : ""} />
                <span>${esc(t.icon || "🔥")} ${esc(t.name)}</span>
                <span class="badge">${esc(t.id)}</span>
              </label>
              ${
                t.builtin
                  ? `<span style="font-size:11px;color:var(--color-text-muted)">内置领域</span>`
                  : `<button type="button" class="btn btn-sm btn-danger hs-f-del" data-del-topic="${idx}">删除</button>`
              }
            </div>
            <div class="form-group" style="margin-bottom:0">
              <label class="form-label" style="font-size:11px">关注关键词（逗号分隔，命中将自动高优排序与打标）</label>
              <input class="input hs-f-kws" value="${esc((t.keywords || []).join(", "))}" placeholder="关键词1, 关键词2…" />
            </div>
          </div>`
          )
          .join("");

      uiCtx.openModal({
        title: "🎯 定制个人热点关注点与过滤词",
        bodyHtml: `
          <div style="font-size:12px;color:var(--color-text-muted);margin-bottom:10px">
            勾选你关心的领域（科技、股票、军事、国际等），或自定义新领域与加权/屏蔽关键词：
          </div>
          <div id="hs-focus-rows">${renderRowsHtml(focus.topics)}</div>
          <div class="card" style="padding:10px;margin-bottom:12px;background:var(--color-bg)">
            <div style="font-size:12px;font-weight:600;margin-bottom:6px">+ 新增自定义关注领域</div>
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              <input id="hs-new-topic-icon" class="input" style="width:60px" value="📌" placeholder="图标" />
              <input id="hs-new-topic-name" class="input" style="flex:1;min-width:120px" placeholder="名称，如：新能源 / 半导体" />
              <input id="hs-new-topic-kws" class="input" style="flex:2;min-width:160px" placeholder="触发关键词（逗号分隔）" />
              <button type="button" class="btn btn-sm" id="hs-add-topic-btn">加入列表</button>
            </div>
          </div>
          <div class="grid-2">
            <div class="form-group" style="margin-bottom:0">
              <label class="form-label">全局高关注词（额外加权，逗号分隔）</label>
              <input id="hs-boost-kws" class="input" value="${esc((focus.boost_keywords || []).join(", "))}" placeholder="如：DeepSeek, 降息, 英伟达" />
            </div>
            <div class="form-group" style="margin-bottom:0">
              <label class="form-label">全局屏蔽词（自动过滤，逗号分隔）</label>
              <input id="hs-mute-kws" class="input" value="${esc((focus.mute_keywords || []).join(", "))}" placeholder="如：广告, 抽奖" />
            </div>
          </div>
        `,
        footerHtml: `<button type="button" class="btn" id="hs-f-cancel">取消</button><button type="button" class="btn btn-primary" id="hs-f-save">保存关注设置</button>`,
        onMount: (box, close) => {
          const rowsEl = box.querySelector("#hs-focus-rows");

          const syncDomBackToFocus = () => {
            rowsEl.querySelectorAll(".hs-focus-row").forEach((row) => {
              const idx = Number(row.dataset.focusIdx);
              if (!focus.topics[idx]) return;
              focus.topics[idx].enabled = Boolean(row.querySelector(".hs-f-enabled")?.checked);
              focus.topics[idx].keywords = parseCsvList(row.querySelector(".hs-f-kws")?.value || "");
            });
          };

          const bindDel = () => {
            rowsEl.querySelectorAll("[data-del-topic]").forEach((btn) => {
              btn.onclick = () => {
                syncDomBackToFocus();
                focus.topics.splice(Number(btn.dataset.delTopic), 1);
                rowsEl.innerHTML = renderRowsHtml(focus.topics);
                bindDel();
              };
            });
          };
          bindDel();

          box.querySelector("#hs-add-topic-btn").onclick = () => {
            syncDomBackToFocus();
            const name = box.querySelector("#hs-new-topic-name").value.trim();
            const icon = box.querySelector("#hs-new-topic-icon").value.trim() || "📌";
            const kws = parseCsvList(box.querySelector("#hs-new-topic-kws").value);
            if (!name) return uiCtx.showToast("请输入新关注领域名称", "warning");
            const slug =
              name
                .toLowerCase()
                .replace(/[^a-z0-9]+/g, "-")
                .replace(/^-|-$/g, "") || `topic-${Date.now().toString(36)}`;
            focus.topics.push({
              id: focus.topics.some((t) => t.id === slug) ? `${slug}-${Date.now().toString(36).slice(-4)}` : slug,
              name,
              icon,
              enabled: true,
              builtin: false,
              keywords: kws.length ? kws : [name],
            });
            box.querySelector("#hs-new-topic-name").value = "";
            box.querySelector("#hs-new-topic-kws").value = "";
            rowsEl.innerHTML = renderRowsHtml(focus.topics);
            bindDel();
          };

          box.querySelector("#hs-f-cancel").onclick = close;
          box.querySelector("#hs-f-save").onclick = async () => {
            syncDomBackToFocus();
            try {
              await uiCtx.api.put("focus", {
                topics: focus.topics,
                boost_keywords: parseCsvList(box.querySelector("#hs-boost-kws").value),
                mute_keywords: parseCsvList(box.querySelector("#hs-mute-kws").value),
              });
              close();
              uiCtx.showToast("关注点配置已生效并重新排序热点", "success");
              refreshOverview();
            } catch (err) {
              uiCtx.showToast(err.message || "保存失败", "error");
            }
          };
        },
      });
    }

    async function refreshOverview() {
      const seq = ++overviewSeq;
      const qs = new URLSearchParams();
      qs.set("page", String(currentPage));
      qs.set("page_size", String(pageSize));
      qs.set("sort", sortBy);
      if (selectedTopic) qs.set("topic", selectedTopic);
      if (selectedSourceId) qs.set("source_id", selectedSourceId);
      if (filterSourceType) qs.set("source_type", filterSourceType);
      if (filterMatchStatus) qs.set("match_status", filterMatchStatus);
      if (searchQ.trim()) qs.set("q", searchQ.trim());
      if (filterStartDate) qs.set("start_date", filterStartDate);
      if (filterEndDate) qs.set("end_date", filterEndDate);
      try {
        const res = await uiCtx.api.get(`overview?${qs.toString()}`);
        if (seq !== overviewSeq || !container.isConnected) return;
        state = res;
        currentPage = Number(res.page || currentPage || 1);
        const st = res.stats || {};
        if (sidebarCountEl) {
          sidebarCountEl.textContent = `${st.enabled_sources || 0}/${st.total_sources || 0}`;
        }
        subtitleEl.textContent = `日期 ${res.date || localTodayStr()} · 已启用 ${st.enabled_topics || 0} 个关注领域 · ${st.enabled_sources || 0}/${st.total_sources || 0} 个新闻源 · 命中关注点 ${st.matched_count || 0}/${st.total_cached || 0} 条`;
        paintTopicSelectors();
        paintSources();
        paintItems();
      } catch (err) {
        if (seq === overviewSeq) {
          uiCtx.showToast(err.message || "加载今日热点失败", "error");
        }
      }
    }

    srcTypeSelect.onchange = () => {
      const val = srcTypeSelect.value;
      srcUrlGroup.classList.toggle("hidden", val === "manual_stream");
      jsonAdvEl.classList.toggle("hidden", val !== "json_feed");
      const urlInp = container.querySelector("#hs-src-url");
      if (val === "json_feed") urlInp.placeholder = "https://example.com/api/hotlist.json";
      else if (val === "html_links") urlInp.placeholder = "https://example.com/news";
      else urlInp.placeholder = "https://example.com/feed.xml";
    };

    container.querySelector("#hs-add-source-form").onsubmit = async (e) => {
      e.preventDefault();
      const name = container.querySelector("#hs-src-name").value.trim();
      const source_type = srcTypeSelect.value;
      const url = container.querySelector("#hs-src-url").value.trim();
      if (!name) return uiCtx.showToast("请输入来源名称", "warning");
      if (source_type !== "manual_stream" && !url) {
        return uiCtx.showToast("请填写该消息源的 URL 地址", "warning");
      }
      try {
        await uiCtx.api.post("sources", {
          name,
          source_type,
          url,
          topic_id: srcTopicSelect.value || "tech",
          description: container.querySelector("#hs-src-desc").value.trim(),
          json_items_path: container.querySelector("#hs-json-path").value.trim(),
          title_field: container.querySelector("#hs-json-title").value.trim(),
          url_field: container.querySelector("#hs-json-url").value.trim(),
          summary_field: container.querySelector("#hs-json-summary").value.trim(),
        });
        container.querySelector("#hs-add-source-form").reset();
        srcTypeSelect.onchange();
        uiCtx.showToast("自定义消息来源已添加", "success");
        await refreshOverview();
      } catch (err) {
        uiCtx.showToast(err.message || "添加来源失败", "error");
      }
    };

    pageSizeSelect.onchange = () => {
      pageSize = Number(pageSizeSelect.value) || 10;
      currentPage = 1;
      refreshOverview();
    };

    const applyFilterChange = () => {
      currentPage = 1;
      refreshOverview();
    };

    const debouncedSearch = debounceLocal(() => {
      searchQ = searchInputEl.value;
      applyFilterChange();
    }, 220);

    searchInputEl.oninput = debouncedSearch;
    searchInputEl.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        searchQ = searchInputEl.value;
        applyFilterChange();
      }
    });
    sourceFilterEl.onchange = () => {
      selectedSourceId = sourceFilterEl.value;
      applyFilterChange();
    };
    typeFilterEl.onchange = () => {
      filterSourceType = typeFilterEl.value;
      applyFilterChange();
    };
    matchFilterEl.onchange = () => {
      filterMatchStatus = matchFilterEl.value;
      applyFilterChange();
    };
    startFilterEl.onchange = () => {
      filterStartDate = startFilterEl.value;
      applyFilterChange();
    };
    endFilterEl.onchange = () => {
      filterEndDate = endFilterEl.value;
      applyFilterChange();
    };
    sortFilterEl.onchange = () => {
      sortBy = sortFilterEl.value;
      applyFilterChange();
    };
    resetFilterBtn.onclick = () => {
      selectedTopic = "";
      selectedSourceId = "";
      filterSourceType = "";
      filterMatchStatus = "";
      searchQ = "";
      filterStartDate = "";
      filterEndDate = "";
      sortBy = "relevance";
      searchInputEl.value = "";
      sourceFilterEl.value = "";
      typeFilterEl.value = "";
      matchFilterEl.value = "";
      startFilterEl.value = "";
      endFilterEl.value = "";
      sortFilterEl.value = "relevance";
      applyFilterChange();
    };

    toggleSidebarBtn.onclick = () => {
      sidebarOpen = !sidebarOpen;
      syncSidebarUi();
    };
    container.querySelector("#hs-collapse-sidebar-btn").onclick = () => {
      sidebarOpen = false;
      syncSidebarUi();
    };

    container.querySelector("#hs-src-all-btn").onclick = () => {
      selectedSourceId = "";
      currentPage = 1;
      refreshOverview();
    };

    srcSelectAllCb.onchange = () => {
      const checked = srcSelectAllCb.checked;
      (state.sources || []).forEach((s) => {
        if (checked) selectedSourceIds.add(s.id);
        else selectedSourceIds.delete(s.id);
      });
      paintSources();
    };

    const runSourceBatch = async (action, btnEl, busyLabel) => {
      const ids = [...selectedSourceIds];
      if (!ids.length) return;
      if (action === "delete") {
        const ok = await uiCtx.confirmDialog({
          title: "批量移除新闻源",
          message: `确定移除选中的 ${ids.length} 个新闻源及其缓存热点条目吗？（内置源可随时通过「恢复预设」找回）`,
          confirmText: "确认批量移除",
        });
        if (!ok) return;
      }
      const origText = btnEl.textContent;
      btnEl.disabled = true;
      btnEl.textContent = busyLabel;
      try {
        const res = await uiCtx.api.post("sources/batch", { ids, action });
        if (action === "delete") {
          if (ids.includes(selectedSourceId)) selectedSourceId = "";
          selectedSourceIds.clear();
        }
        uiCtx.showToast(`已批量处理 ${res.affected || 0} 个新闻源`, "success");
        await refreshOverview();
      } catch (err) {
        uiCtx.showToast(err.message || "批量操作失败", "error");
      } finally {
        if (btnEl.isConnected) {
          btnEl.textContent = origText;
          syncSourceBatchUi();
        }
      }
    };

    srcBatchEnableBtn.onclick = () => runSourceBatch("enable", srcBatchEnableBtn, "启用中…");
    srcBatchDisableBtn.onclick = () => runSourceBatch("disable", srcBatchDisableBtn, "停用中…");
    srcBatchDeleteBtn.onclick = () => runSourceBatch("delete", srcBatchDeleteBtn, "移除中…");

    itemSelectAllCb.onchange = () => {
      const checked = itemSelectAllCb.checked;
      (state.items || []).forEach((it) => {
        if (it.id) {
          if (checked) selectedItemIds.add(it.id);
          else selectedItemIds.delete(it.id);
        }
      });
      paintItems();
    };

    itemClearSelBtn.onclick = () => {
      selectedItemIds.clear();
      paintItems();
    };

    const runItemBatch = async (action, btnEl, busyLabel) => {
      const ids = [...selectedItemIds];
      if (!ids.length) return;
      if (action === "delete") {
        const ok = await uiCtx.confirmDialog({
          title: "批量删除热点条目",
          message: `确定删除已选中的 ${ids.length} 条缓存热点条目吗？`,
          confirmText: "确认删除",
        });
        if (!ok) return;
      }
      const origText = btnEl.textContent;
      btnEl.disabled = true;
      btnEl.textContent = busyLabel;
      try {
        const res = await uiCtx.api.post("items/batch", { ids, action });
        if (action === "delete") {
          selectedItemIds.clear();
          uiCtx.showToast(`已批量删除 ${res.affected || 0} 条热点`, "success");
          await refreshOverview();
        } else {
          selectedItemIds.clear();
          await uiCtx.refreshLookups();
          uiCtx.showToast(
            action === "save_record"
              ? `已批量存入 ${res.affected || 0} 条至工作记录`
              : `已批量存入 ${res.affected || 0} 条至知识库`,
            "success"
          );
          paintItems();
        }
      } catch (err) {
        uiCtx.showToast(err.message || "热点批量操作失败", "error");
      } finally {
        if (btnEl.isConnected) {
          btnEl.textContent = origText;
          syncItemBatchUi();
        }
      }
    };

    batchSaveKnowBtn.onclick = () => runItemBatch("save_knowledge", batchSaveKnowBtn, "存入中…");
    batchSaveRecBtn.onclick = () => runItemBatch("save_record", batchSaveRecBtn, "存入中…");
    batchDeleteBtn.onclick = () => runItemBatch("delete", batchDeleteBtn, "删除中…");

    const runBriefing = async (btnEl, itemIds = null) => {
      const origText = btnEl.textContent;
      btnEl.disabled = true;
      btnEl.textContent = "提炼中…";
      try {
        const payload = itemIds ? { item_ids: itemIds } : { topic: selectedTopic || null };
        const res = await uiCtx.api.post("briefing", payload);
        lastBriefing = res.briefing_markdown || "";
        briefingCard.classList.remove("hidden");
        const countLabel = res.item_count !== undefined ? ` · 已纳入 ${res.item_count} 条` : "";
        briefingMode.textContent = `${res.used_ai ? "DeepSeek AI 提炼" : "本地关注点汇总"}${countLabel}`;
        briefingBody.innerHTML = uiCtx.renderSafeMarkdown(lastBriefing);
        uiCtx.showToast(res.used_ai ? "AI 今日热点早报已生成" : "本地今日热点早报已生成", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "生成早报失败", "error");
      } finally {
        if (btnEl.isConnected) {
          btnEl.textContent = origText;
          if (btnEl === batchBriefingBtn) syncItemBatchUi();
          else btnEl.disabled = false;
        }
      }
    };

    batchBriefingBtn.onclick = () => {
      const ids = [...selectedItemIds];
      if (!ids.length) return;
      runBriefing(batchBriefingBtn, ids);
    };

    container.querySelector("#hs-restore-presets-btn").onclick = async () => {
      try {
        const res = await uiCtx.api.post("sources/restore-presets", {});
        uiCtx.showToast(`已补齐 ${res.added || 0} 个内置新闻源`, "success");
        refreshOverview();
      } catch (err) {
        uiCtx.showToast(err.message || "恢复失败", "error");
      }
    };

    container.querySelector("#hs-focus-btn").onclick = openFocusModal;
    container.querySelector("#hs-settings-btn").onclick = () => {
      window.location.hash = "#/settings?plugin=daily-hotspots";
    };

    container.querySelector("#hs-fetch-btn").onclick = async () => {
      const btn = container.querySelector("#hs-fetch-btn");
      btn.disabled = true;
      btn.textContent = "抓取中…";
      try {
        const res = await uiCtx.api.post("fetch", {});
        currentPage = 1;
        uiCtx.showToast(
          `拉取完成：成功 ${res.fetched_sources} 源，失败 ${res.failed_sources} 源${res.discarded_sources ? `，忽略过期结果 ${res.discarded_sources} 源` : ""}，新增 ${res.new_items} 条`,
          res.failed_sources || res.discarded_sources ? "warning" : "success"
        );
        await refreshOverview();
      } catch (err) {
        uiCtx.showToast(err.message || "抓取失败", "error");
      } finally {
        if (btn.isConnected) {
          btn.disabled = false;
          btn.textContent = "🔄 抓取全部已选源";
        }
      }
    };

    container.querySelector("#hs-briefing-btn").onclick = () => {
      runBriefing(container.querySelector("#hs-briefing-btn"), null);
    };

    const saveBriefing = async (target) => {
      if (!lastBriefing) return;
      try {
        const res = await uiCtx.api.post("save", {
          target,
          title: `${localTodayStr()} 今日热点情报早报`,
          content: lastBriefing,
          tags: (state.focus.topics || []).filter((t) => t.enabled).map((t) => t.name),
          reading_status: "read",
          source_name: "今日热点聚合",
        });
        await uiCtx.refreshLookups();
        uiCtx.showToast(target === "record" ? "早报已存入工作记录" : "早报已存入知识库", "success");
        if (res.href) window.location.hash = res.href;
      } catch (err) {
        uiCtx.showToast(err.message || "存档失败", "error");
      }
    };
    container.querySelector("#hs-save-brief-know").onclick = () => saveBriefing("knowledge");
    container.querySelector("#hs-save-brief-rec").onclick = () => saveBriefing("record");

    await refreshOverview();
  }

  uiCtx.registerRoute("daily-hotspots", {
    label: "今日热点",
    icon: "🔥",
    render: renderHotspots,
  });

  uiCtx.registerDashboardWidget({
    id: "daily-hotspots-top",
    title: "🔥 今日热点速览",
    defaultHidden: true,
    render: async (el) => {
      try {
        const res = await uiCtx.api.get("overview?limit=4");
        const items = res.items || [];
        const st = res.stats || {};
        const head = `<div style="font-size:12px;color:var(--color-text-secondary);margin-bottom:8px">已选 ${st.enabled_topics || 0} 个关注领域 · ${st.enabled_sources || 0} 个新闻源 · <a href="#/daily-hotspots">进入热点中心 →</a></div>`;
        if (!items.length) {
          el.innerHTML = `${head}<div style="font-size:12px;color:var(--color-text-muted)">暂无缓存热点，进入「今日热点」抓取或录入自定义快讯。</div>`;
          return;
        }
        el.innerHTML = `${head}${items
          .map(
            (it) => `<div style="font-size:12px;padding:4px 0;border-bottom:1px solid var(--color-border);display:flex;justify-content:space-between;gap:6px">
              <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${it.relevance_score > 0 ? "🔥 " : ""}${esc(it.title)}</span>
              <span class="badge">${esc(it.source_name || "")}</span>
            </div>`
          )
          .join("")}`;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
      }
    },
  });
}
