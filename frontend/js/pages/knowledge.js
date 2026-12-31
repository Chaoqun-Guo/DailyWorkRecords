import { defaultProject, syncProjectOptions } from "../project-filters.js";
import { api } from "../api.js";
import { bindRelated } from "../components/related.js";
import { renderKnowledgeGraph } from "../components/graph-view.js";
import { openManualLinkPicker, renderOutgoingLinksHtml } from "../components/manual-link-modal.js";
import { confirmDialog, openModal } from "../components/modal.js";
import { renderPagination } from "../components/pagination.js";
import { emptyState, skeletonLines } from "../components/skeleton.js";
import { showToast } from "../components/toast.js";
import { leaveProject, mountMarkdownEditor } from "../markdown-editor.js";
import { mountEntityActions } from "../plugin-loader.js";
import { refreshLookups, store } from "../state.js";
import { entityHref, escapeHtml, formatTimeShort, sourceRecordLink } from "../utils.js";
import { openCreateShareModal } from "./share.js";

export async function renderKnowledge(container, { param, query }) {
  let tab = "memory"; // memory | articles | projects | tags | resolved | graph
  let filterReading = "";
  let filterProject = "";
  let filterTag = "";
  let filterQ = "";
  let filterStartDate = "";
  let filterEndDate = "";
  let filterHasSource = "";
  let sortBy = "-updated_at";
  let selectedArticleId = param && param !== "graph" ? param : "";
  let centerType = "";
  let centerId = "";
  let page = 1;
  const pageSize = 20;

  if (param === "graph") {
    tab = "graph";
    const centerRaw = query?.get("center") || "";
    const colonIdx = centerRaw.indexOf(":");
    if (colonIdx > 0) {
      centerType = centerRaw.slice(0, colonIdx);
      centerId = centerRaw.slice(colonIdx + 1);
    }
  } else if (selectedArticleId) {
    try {
      const pre = await api.get(`/knowledge/articles/${selectedArticleId}`);
      tab = pre.type === "memory" ? "memory" : "articles";
    } catch (_) {}
  }

  container.innerHTML = `
    <div class="page-header">
      <h1 class="page-title">个人知识库</h1>
      <button class="btn btn-primary btn-sm" id="km-new-btn">+ 新建知识文档</button>
    </div>
    <div class="tabs">
      <button class="tab-btn ${tab === "memory" ? "active" : ""}" data-ktab="memory">长期记忆</button>
      <button class="tab-btn ${tab === "articles" ? "active" : ""}" data-ktab="articles">技术资料</button>
      <button class="tab-btn ${tab === "projects" ? "active" : ""}" data-ktab="projects">项目索引</button>
      <button class="tab-btn ${tab === "tags" ? "active" : ""}" data-ktab="tags">标签管理</button>
      <button class="tab-btn ${tab === "resolved" ? "active" : ""}" data-ktab="resolved">已解决问题库</button>
      <button class="tab-btn ${tab === "graph" ? "active" : ""}" data-ktab="graph">关系图谱</button>
    </div>
    <div id="km-body">${skeletonLines(4)}</div>
  `;

  container.querySelector("#km-new-btn").onclick = () => {
    openModal({
      title: "新建知识文档",
      bodyHtml: `
        <div class="grid-2">
          <div class="form-group">
            <label class="form-label">文档类型</label>
            <select id="km-type" class="select">
              <option value="memory">长期记忆 memory</option>
              <option value="article">技术资料 article</option>
            </select>
          </div>
          <div class="form-group">
            <label class="form-label">阅读状态</label>
            <select id="km-rstat" class="select">
              <option value="unread">未读 unread</option>
              <option value="reading">在读 reading</option>
              <option value="read">已读 read</option>
            </select>
          </div>
        </div>
        <div class="form-group">
          <label class="form-label">标题 *</label>
          <input id="km-title" class="input" />
        </div>
        <div class="form-group">
          <label class="form-label">来源 URL（可选）</label>
          <input id="km-url" class="input" placeholder="https://..." />
        </div>
        <div class="form-group">
          <label class="form-label">关联项目</label>
          <select data-project-filter id="km-proj" class="select">
            <option value="">无</option>
            ${store.projects.map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join("")}
          </select>
        </div>
        <div class="form-group">
          <label class="form-label">标签（逗号分隔）</label>
          <input id="km-tags" class="input" />
        </div>
        <div class="form-group">
          <label class="form-label">正文</label>
          <textarea id="km-content" class="textarea" rows="5"></textarea>
        </div>
      `,
      footerHtml: `<button class="btn btn-primary" id="km-save">创建</button>`,
      onMount: (box, close) => {
        defaultProject(box.querySelector("#km-proj"), filterProject);
        box.querySelector("#km-save").onclick = async () => {
          const title = box.querySelector("#km-title").value.trim();
          if (!title) return showToast("请填写标题", "warning");
          const created = await api.post("/knowledge/articles", {
            type: box.querySelector("#km-type").value,
            reading_status: box.querySelector("#km-rstat").value,
            title,
            source_url: box.querySelector("#km-url").value.trim(),
            project_id: box.querySelector("#km-proj").value || null,
            tags: box.querySelector("#km-tags").value.split(/[,，]/).map((s) => s.trim()).filter(Boolean),
            content: box.querySelector("#km-content").value,
          });
          close();
          selectedArticleId = created.id;
          tab = created.type === "memory" ? "memory" : "articles";
          await refreshLookups();
          showToast("知识文档已创建", "success");
          loadTab();
        };
      },
    });
  };

  async function openArticleDetail(id, detContainer) {
    let art = await api.get(`/knowledge/articles/${id}`);
    if (selectedArticleId !== id || !detContainer.isConnected) return;
    const renderOutgoingHtml = (links) =>
      renderOutgoingLinksHtml(links, {
        unlinkPrefix: "data-ka-unlink",
        emptyText: "暂无手动/双向关联，点击右侧「+ 手动关联」选择目标文件",
      });

    detContainer.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:12px;flex-wrap:wrap">
        ${sourceRecordLink(art)}
        <h3 style="margin:0;flex:1">${escapeHtml(art.title)}</h3>
        <select id="ka-rstat" class="select" style="width:110px" title="阅读状态">
          <option value="unread" ${art.reading_status === "unread" ? "selected" : ""}>unread</option>
          <option value="reading" ${art.reading_status === "reading" ? "selected" : ""}>reading</option>
          <option value="read" ${art.reading_status === "read" ? "selected" : ""}>read</option>
        </select>
        <select id="ka-proj" class="select" style="width:150px" title="关联所属项目">
          <option value="">未关联项目</option>
          ${store.projects.map((p) => `<option value="${p.id}" ${art.project_id === p.id ? "selected" : ""}>📁 ${escapeHtml(p.name)}</option>`).join("")}
        </select>
        <button class="btn btn-sm btn-primary" id="ka-manual-link-btn" title="手动关联其他知识文档、工作记录、问题或项目">🔗 手动关联</button>
        <button class="btn btn-sm" id="ka-ai-sum" title="LLM 自动摘要">🤖 AI 摘要</button>
        <button class="btn btn-sm" id="ka-versions">版本历史</button>
        <button class="btn btn-sm" id="ka-share" title="创建只读分享链接">🔗 分享</button>
        <span id="ka-plugin-actions" style="display:contents"></span>
        <button class="btn btn-sm btn-danger" id="ka-del">删除</button>
      </div>
      ${art.source_url ? `<p style="font-size:12px">来源: <a href="${escapeHtml(art.source_url)}" target="_blank" style="color:var(--color-primary)">${escapeHtml(art.source_url)}</a></p>` : ""}
      <div id="ka-ed-mount"></div>
      <div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--color-border)">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <strong style="font-size:12px">已关联内容 (<span id="ka-out-count">${art.outgoing_links?.length || 0}</span>)</strong>
          <button type="button" class="btn btn-sm btn-ghost" id="ka-add-link-inline">+ 添加手动关联</button>
        </div>
        <div id="ka-outgoing-list" style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">
          ${renderOutgoingHtml(art.outgoing_links)}
        </div>
      </div>
      <div style="margin-top:10px;padding-top:10px;border-top:1px solid var(--color-border)">
        <strong style="font-size:12px">反向链接 (${art.backlinks?.length || 0})</strong>
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:4px">
          ${(art.backlinks || []).map((b) => `<a href="${entityHref(b.source_type, b.source_id)}" class="tag-pill" style="color:var(--color-primary)">← ${escapeHtml(b.title)}</a>`).join("") || "<span style='font-size:12px;color:var(--color-text-muted)'>暂无引用</span>"}
        </div>
      </div>
      <details open class="local-graph-card">
        <summary class="local-graph-header">
          <strong>🕸️ 关系预览（1 跳图谱）</strong>
          <a href="#/knowledge/graph?center=${encodeURIComponent(`knowledge:${id}`)}" class="btn btn-sm btn-ghost">在全局图谱中查看 →</a>
        </summary>
        <div id="ka-local-graph"></div>
      </details>
    `;
    detContainer.querySelector("#ka-rstat").onchange = async (e) => {
      await api.put(`/knowledge/articles/${art.id}`, { reading_status: e.target.value });
      showToast("阅读状态已更新", "success");
    };
    detContainer.querySelector("#ka-proj").onchange = async (e) => {
      const nextProj = e.target.value;
      art = await api.put(`/knowledge/articles/${art.id}`, { project_id: nextProj });
      showToast(nextProj ? "已关联到所选项目" : "已取消项目关联", "success");
      renderKnowledgeGraph(detContainer.querySelector("#ka-local-graph"), {
        centerType: "knowledge",
        centerId: id,
        depth: 1,
        compact: true,
        height: 240,
      });
    };
    detContainer.querySelector("#ka-share").onclick = () => {
      openCreateShareModal({
        entityType: "knowledge",
        entityId: art.id,
        title: art.title,
      });
    };
    const related = document.createElement("div");
    detContainer.querySelector("#ka-plugin-actions").parentElement.after(related);
    bindRelated(related, "knowledge", art.id);
    mountEntityActions(detContainer.querySelector("#ka-plugin-actions"), "knowledge", art);
    detContainer.querySelector("#ka-del").onclick = async () => {
      const ok = await confirmDialog({
        title: "删除知识文档",
        message: "文档将移入回收站，可在回收站中恢复。",
        confirmText: "移入回收站",
      });
      if (!ok) return;
      await api.del(`/knowledge/articles/${art.id}`);
      selectedArticleId = "";
      showToast("文档已移入回收站", "success");
      loadTab();
    };
    const kaEd = mountMarkdownEditor(detContainer.querySelector("#ka-ed-mount"), {
      initialValue: art.content,
      onSave: async (val) => {
        const saved = await api.put(`/knowledge/articles/${art.id}`, { content: val });
        art = saved;
        refreshLinksUI(saved);
      },
    });

    detContainer.querySelector("#ka-versions").onclick = async event => {
      const btn = event.currentTarget;
      btn.disabled = true;
      const path = `/knowledge/articles/${id}/versions`;
      try {
        const { items } = await api.get(path);
        if (!btn.isConnected) return;
        openModal({
          title: "知识版本历史",
          bodyHtml: items.length ? `
            <select class="select" aria-label="编辑前快照">
              ${items.map(v => `<option value="${Number(v.version)}">v${Number(v.version)} · ${escapeHtml(v.created_at)}</option>`).join("")}
            </select>
            <pre role="status" style="white-space:pre-wrap;overflow-wrap:anywhere"></pre>`
            : "<p>尚无编辑前快照。修改标题或正文并保存后，旧版会出现在这里。</p>",
          onMount(box) {
            const select = box.querySelector("select");
            if (!select) return;
            const preview = box.querySelector("pre");
            select.onchange = async () => {
              const number = select.value;
              preview.textContent = "读取中…";
              try {
                const snapshot = await api.get(`${path}?number=${number}`);
                if (select.value === number) preview.textContent = snapshot.title + "\n\n" + snapshot.content;
              } catch (err) {
                if (select.value === number) preview.textContent = err.message || "读取失败";
              }
            };
            select.onchange();
          },
        });
      } catch (err) {
        showToast(err.message || "读取版本失败", "error");
      } finally {
        btn.disabled = false;
      }
    };

    function refreshLinksUI(updatedArt) {
      const outEl = detContainer.querySelector("#ka-outgoing-list");
      const cntEl = detContainer.querySelector("#ka-out-count");
      if (cntEl) cntEl.textContent = String((updatedArt.outgoing_links || []).length);
      if (outEl) {
        outEl.innerHTML = renderOutgoingHtml(updatedArt.outgoing_links);
        bindUnlinkButtons();
      }
      renderKnowledgeGraph(detContainer.querySelector("#ka-local-graph"), {
        centerType: "knowledge",
        centerId: id,
        depth: 1,
        compact: true,
        height: 240,
      });
    }

    function bindUnlinkButtons() {
      detContainer.querySelectorAll("[data-ka-unlink-title]").forEach((ubtn) => {
        ubtn.onclick = async (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          const tTitle = ubtn.dataset.kaUnlinkTitle || "";
          const tId = ubtn.dataset.kaUnlinkId || "";
          try {
            await kaEd.saveNow?.();
            const qs = new URLSearchParams();
            if (tTitle) qs.set("target_title", tTitle);
            if (tId) qs.set("target_id", tId);
            const res = await api.del(`/knowledge/articles/${art.id}/links?${qs.toString()}`);
            art = res.article;
            kaEd.setValue(art.content || "");
            refreshLinksUI(art);
            showToast(`已移除关联「${tTitle}」`, "info");
          } catch (err) {
            showToast(err.message || "移除关联失败", "error");
          }
        };
      });
    }
    bindUnlinkButtons();

    const openManualLinkModal = async () => {
      await kaEd.saveNow?.();
      openManualLinkPicker({
        title: `🔗 手动关联文件到「${art.title}」`,
        currentEntityType: "knowledge",
        currentEntityId: art.id,
        getExistingLinks: () => art.outgoing_links || [],
        linkEndpoint: `/knowledge/articles/${art.id}/links`,
        onLinked: (r) => {
          art = r.article;
          kaEd.setValue(art.content || "");
          refreshLinksUI(art);
        },
      });
    };

    detContainer.querySelector("#ka-manual-link-btn").onclick = openManualLinkModal;
    detContainer.querySelector("#ka-add-link-inline").onclick = openManualLinkModal;
    detContainer.querySelector("#ka-ai-sum").onclick = async () => {
      const res = await api.post("/knowledge/llm/assist", {
        action: "summarize",
        content: kaEd.getValue() || art.title,
      });
      if (!res.available || !res.result) {
        showToast(res.message || "LLM 服务未配置", "info");
        return;
      }
      openModal({
        title: "🤖 AI 知识要点摘要",
        bodyHtml: `<pre style="white-space:pre-wrap;font-size:13px">${escapeHtml(res.result)}</pre>`,
        footerHtml: `<button class="btn btn-primary" id="ka-sum-ins">插入到正文顶部</button>`,
        onMount: (box, close) => {
          box.querySelector("#ka-sum-ins").onclick = async () => {
            const nextVal = `## AI 摘要\n\n${res.result}\n\n---\n\n${kaEd.getValue()}`;
            kaEd.setValue(nextVal);
            await kaEd.saveNow();
            close();
            showToast("摘要已插入并保存", "success");
          };
        },
      });
    };

    renderKnowledgeGraph(detContainer.querySelector("#ka-local-graph"), {
      centerType: "knowledge",
      centerId: id,
      depth: 1,
      compact: true,
      height: 240,
    });
  }

  async function loadTab() {
    const body = container.querySelector("#km-body");
    body.innerHTML = skeletonLines(4);

    if (tab === "memory" || tab === "articles") {
      const tagOptions = Array.isArray(store.tags) ? store.tags : [];
      const hasActiveFilters = () =>
        Boolean(
          (tab === "articles" && filterReading) ||
            filterProject ||
            filterTag ||
            filterQ.trim() ||
            filterStartDate ||
            filterEndDate ||
            filterHasSource ||
            sortBy !== "-updated_at"
        );

      body.innerHTML = `
        <div class="ka-filter-bar" id="ka-filter-bar" role="search" aria-label="知识库筛选与排序">
          <div class="ka-filter-row">
            <input
              type="search"
              id="ka-filter-q"
              class="input ka-filter-search"
              value="${escapeHtml(filterQ)}"
              placeholder="搜索标题、正文、标签或来源 URL..."
              aria-label="搜索知识文档"
            />
            ${
              tab === "articles"
                ? `<select id="ka-filter-read" class="select select-sm ka-filter-select" aria-label="按阅读状态筛选">
                    <option value="">全部阅读状态</option>
                    <option value="unread" ${filterReading === "unread" ? "selected" : ""}>未读 unread</option>
                    <option value="reading" ${filterReading === "reading" ? "selected" : ""}>在读 reading</option>
                    <option value="read" ${filterReading === "read" ? "selected" : ""}>已读 read</option>
                  </select>`
                : ""
            }
            <select data-project-filter id="ka-filter-proj" class="select select-sm ka-filter-select" aria-label="按项目筛选">
              <option value="">全部项目</option>
              ${store.projects.map((p) => `<option value="${escapeHtml(p.id)}" ${filterProject === p.id ? "selected" : ""}>${escapeHtml(p.name)}</option>`).join("")}
            </select>
            <select id="ka-filter-tag" class="select select-sm ka-filter-select" aria-label="按标签筛选">
              <option value="">全部标签</option>
              ${tagOptions.map((t) => `<option value="${escapeHtml(t.name)}" ${filterTag === t.name ? "selected" : ""}>#${escapeHtml(t.name)}</option>`).join("")}
            </select>
            <select id="ka-filter-source" class="select select-sm ka-filter-select" aria-label="按来源筛选">
              <option value="">全部来源</option>
              <option value="true" ${filterHasSource === "true" ? "selected" : ""}>含外部链接/剪藏</option>
              <option value="false" ${filterHasSource === "false" ? "selected" : ""}>无外部链接 (原创)</option>
            </select>
          </div>
          <div class="ka-filter-row">
            <span class="ka-filter-date-group">
              <span>创建时间</span>
              <input type="date" id="ka-filter-start" class="input ka-filter-date" value="${escapeHtml(filterStartDate)}" aria-label="创建开始日期" />
              <span>至</span>
              <input type="date" id="ka-filter-end" class="input ka-filter-date" value="${escapeHtml(filterEndDate)}" aria-label="创建结束日期" />
            </span>
            <select id="ka-sort" class="select select-sm ka-filter-select" aria-label="排序方式">
              <option value="-updated_at" ${sortBy === "-updated_at" ? "selected" : ""}>排序：更新时间 ↓ (最近更新)</option>
              <option value="-created_at" ${sortBy === "-created_at" ? "selected" : ""}>排序：创建时间 ↓ (最新创建)</option>
              <option value="created_at" ${sortBy === "created_at" ? "selected" : ""}>排序：创建时间 ↑ (最早创建)</option>
              <option value="updated_at" ${sortBy === "updated_at" ? "selected" : ""}>排序：更新时间 ↑ (最早更新)</option>
              <option value="title" ${sortBy === "title" ? "selected" : ""}>排序：标题 A → Z</option>
              <option value="-title" ${sortBy === "-title" ? "selected" : ""}>排序：标题 Z → A</option>
            </select>
            <span class="ka-filter-meta-right">
              <span id="ka-filter-count" class="ka-filter-count">加载中…</span>
              <button type="button" id="ka-filter-reset" class="btn btn-sm" ${hasActiveFilters() ? "" : "disabled"}>↺ 清空筛选</button>
            </span>
          </div>
        </div>
        <div id="ka-results-host">${skeletonLines(4)}</div>
      `;

      const resultsHost = body.querySelector("#ka-results-host");
      const countEl = body.querySelector("#ka-filter-count");
      const resetBtn = body.querySelector("#ka-filter-reset");
      const qEl = body.querySelector("#ka-filter-q");
      const readEl = body.querySelector("#ka-filter-read");
      const projEl = body.querySelector("#ka-filter-proj");
      syncProjectOptions(projEl, store.projects, filterProject);
      const tagEl = body.querySelector("#ka-filter-tag");
      const sourceEl = body.querySelector("#ka-filter-source");
      const startEl = body.querySelector("#ka-filter-start");
      const endEl = body.querySelector("#ka-filter-end");
      const sortEl = body.querySelector("#ka-sort");

      let searchTimer = null;
      let kaLoadSeq = 0;

      async function loadArticlesList() {
        const mySeq = ++kaLoadSeq;
        const currentTab = tab;
        const qs = new URLSearchParams({
          type: currentTab === "memory" ? "memory" : "article",
          page: String(page),
          page_size: String(pageSize),
          sort: sortBy || "-updated_at",
        });
        if (currentTab === "articles" && filterReading) qs.set("reading_status", filterReading);
        if (filterProject) qs.set("project_id", filterProject);
        if (filterTag) qs.set("tag", filterTag);
        if (filterQ.trim()) qs.set("q", filterQ.trim());
        if (filterStartDate) qs.set("start_date", filterStartDate);
        if (filterEndDate) qs.set("end_date", filterEndDate);
        if (filterHasSource === "true" || filterHasSource === "false") {
          qs.set("has_source", filterHasSource);
        }

        if (resetBtn) resetBtn.disabled = !hasActiveFilters();
        resultsHost.innerHTML = skeletonLines(4);

        const res = await api.get(`/knowledge/articles?${qs.toString()}`);
        if (mySeq !== kaLoadSeq || !resultsHost.isConnected || tab !== currentTab) return;

        if (countEl) {
          countEl.textContent = `共 ${res.total} 条`;
        }

        if (!res.items.length) {
          resultsHost.innerHTML = `
            ${emptyState("🧠", hasActiveFilters() ? "没有符合当前筛选条件的知识文档" : `暂无${currentTab === "memory" ? "长期记忆" : "技术资料"}文档`)}
            ${
              hasActiveFilters()
                ? `<div style="text-align:center;margin-top:8px"><button type="button" class="btn btn-sm" data-ka-clear-filters>清空筛选条件</button></div>`
                : ""
            }
          `;
          resultsHost.querySelector("[data-ka-clear-filters]")?.addEventListener("click", resetAllFilters);
          return;
        }

        resultsHost.innerHTML = `
          <div class="split-2">
            <div>
              <div class="list-panel" id="ka-list">
                ${res.items
                  .map(
                    (a) => `
                  <div class="list-item ${a.id === selectedArticleId ? "selected" : ""}" data-ka-id="${a.id}">
                    <div style="display:flex;justify-content:space-between;gap:8px;align-items:flex-start">
                      <strong>${escapeHtml(a.title)}</strong>
                      <span class="badge">${escapeHtml(a.reading_status)}</span>
                    </div>
                    <div style="font-size:12px;color:var(--color-text-secondary);margin-top:4px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">
                      <span>创建 ${escapeHtml(formatTimeShort(a.created_at))}</span>
                      <span>更新 ${escapeHtml(formatTimeShort(a.updated_at))}</span>
                      ${a.project_name ? `<span class="badge">${escapeHtml(a.project_name)}</span>` : ""}
                      ${a.source_url ? `<span>🔗</span>` : ""}
                    </div>
                    ${
                      (a.tags || []).length
                        ? `<div style="font-size:12px;color:var(--color-text-secondary);margin-top:3px">
                            ${(a.tags || []).map((t) => `#${escapeHtml(t)}`).join(" ")}
                          </div>`
                        : ""
                    }
                  </div>`
                  )
                  .join("")}
              </div>
              <div id="ka-pagination"></div>
            </div>
            <div id="ka-detail" class="card">${emptyState("👈", "选择左侧知识文档编辑与查看反向链接")}</div>
          </div>
        `;
        renderPagination(resultsHost.querySelector("#ka-pagination"), {
          page,
          pageSize,
          total: res.total,
          onPageChange: (p) => {
            page = p;
            loadArticlesList();
          },
        });
        resultsHost.querySelectorAll("[data-ka-id]").forEach((el) => {
          el.onclick = () => {
            selectedArticleId = el.dataset.kaId;
            resultsHost.querySelectorAll("[data-ka-id]").forEach((x) => x.classList.toggle("selected", x === el));
            openArticleDetail(selectedArticleId, resultsHost.querySelector("#ka-detail"));
          };
        });
        if (selectedArticleId && ((!filterProject && selectedArticleId === param) || res.items.some((x) => x.id === selectedArticleId))) {
          await openArticleDetail(selectedArticleId, resultsHost.querySelector("#ka-detail"));
        }
      }

      async function resetAllFilters() {
        if (!await leaveProject(container, projEl, filterProject)) return;
        selectedArticleId = "";
        filterReading = "";
        filterProject = "";
        filterTag = "";
        filterQ = "";
        filterStartDate = "";
        filterEndDate = "";
        filterHasSource = "";
        sortBy = "-updated_at";
        if (qEl) qEl.value = "";
        if (readEl) readEl.value = "";
        if (projEl) projEl.value = "";
        if (tagEl) tagEl.value = "";
        if (sourceEl) sourceEl.value = "";
        if (startEl) startEl.value = "";
        if (endEl) endEl.value = "";
        if (sortEl) sortEl.value = "-updated_at";
        page = 1;
        loadArticlesList();
      }

      qEl?.addEventListener("input", () => {
        filterQ = qEl.value;
        page = 1;
        if (searchTimer) clearTimeout(searchTimer);
        searchTimer = setTimeout(() => {
          loadArticlesList();
        }, 250);
      });
      qEl?.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          if (searchTimer) clearTimeout(searchTimer);
          filterQ = qEl.value;
          page = 1;
          loadArticlesList();
        }
      });
      readEl?.addEventListener("change", () => {
        filterReading = readEl.value;
        page = 1;
        loadArticlesList();
      });
      projEl?.addEventListener("change", async () => {
        const next = projEl.value;
        if (!await leaveProject(container, projEl, filterProject)) return;
        selectedArticleId = "";
        projEl.value = filterProject = next;
        page = 1;
        loadArticlesList();
      });
      tagEl?.addEventListener("change", () => {
        filterTag = tagEl.value;
        page = 1;
        loadArticlesList();
      });
      sourceEl?.addEventListener("change", () => {
        filterHasSource = sourceEl.value;
        page = 1;
        loadArticlesList();
      });
      startEl?.addEventListener("change", () => {
        filterStartDate = startEl.value;
        page = 1;
        loadArticlesList();
      });
      endEl?.addEventListener("change", () => {
        filterEndDate = endEl.value;
        page = 1;
        loadArticlesList();
      });
      sortEl?.addEventListener("change", () => {
        sortBy = sortEl.value || "-updated_at";
        page = 1;
        loadArticlesList();
      });
      resetBtn?.addEventListener("click", resetAllFilters);

      await loadArticlesList();
    } else if (tab === "projects") {
      const res = await api.get("/knowledge/index?group_by=project");
      body.innerHTML = res.items.length
        ? res.items
            .map(
              (g) => `
            <div class="card" style="margin-bottom:12px">
              <h3 class="card-title"><a href="#/projects/${g.project.id}">📁 ${escapeHtml(g.project.name)}</a></h3>
              <div style="font-size:13px;color:var(--color-text-secondary);margin-bottom:8px">
                关联记录 ${g.records.length} 条 · 知识文档 ${g.articles.length} 篇 · 已解决问题 ${g.resolved_problems.length} 个
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                ${g.articles.map((a) => `<a href="#/knowledge/${a.id}" class="tag-pill" style="color:var(--color-primary)">🧠 ${escapeHtml(a.title)}</a>`).join("")}
                ${g.resolved_problems.map((p) => `<a href="#/problems/${p.id}" class="tag-pill">🟢 ${escapeHtml(p.title)}</a>`).join("")}
              </div>
            </div>`
            )
            .join("")
        : emptyState("📁", "暂无项目索引");
    } else if (tab === "tags") {
      const [res, idxRes] = await Promise.all([
        api.get("/knowledge/tags"),
        api.get("/knowledge/index?group_by=tag"),
      ]);
      const tagGroups = new Map(
        (idxRes.items || []).map((g) => [g.tag.name, g])
      );
      body.innerHTML = `
        <div class="card">
          <div style="display:flex;gap:8px;margin-bottom:16px;flex-wrap:wrap">
            <input id="new-tag-name" class="input" style="max-width:220px" placeholder="新标签名称" />
            <input id="new-tag-color" type="color" value="#2563eb" style="width:44px;height:36px;border:none;background:transparent" />
            <button class="btn btn-primary btn-sm" id="add-tag-btn">新增标签</button>
          </div>
          <div style="display:flex;gap:10px;flex-wrap:wrap">
            ${res.items
              .map(
                (t) => `
              <div class="tag-pill" style="padding:6px 10px">
                <span style="display:inline-block;width:10px;height:10px;border-radius:50%;background:${escapeHtml(t.color)}"></span>
                <button class="icon-btn" style="padding:0 4px;font-weight:700" data-view-tag="${escapeHtml(t.name)}" title="查看该标签关联文档">${escapeHtml(t.name)} (${t.total_count})</button>
                <button class="icon-btn" data-edit-tag="${t.id}" data-cur="${escapeHtml(t.name)}" data-color="${escapeHtml(t.color)}" title="编辑名称与颜色">✏️</button>
                <button class="icon-btn" data-merge-tag="${t.id}" data-cur="${escapeHtml(t.name)}" title="合并到其他标签">🔀</button>
                <button class="icon-btn" data-del-tag="${t.id}" title="删除">✕</button>
              </div>`
              )
              .join("")}
          </div>
          <div id="tag-index-detail" style="margin-top:16px"></div>
        </div>
      `;
      body.querySelectorAll("[data-view-tag]").forEach((btn) => {
        btn.onclick = () => {
          const tName = btn.dataset.viewTag;
          const g = tagGroups.get(tName);
          const out = body.querySelector("#tag-index-detail");
          if (!g) {
            out.innerHTML = `<p style="font-size:13px;color:var(--color-text-muted)">标签「${escapeHtml(tName)}」暂无关联内容</p>`;
            return;
          }
          out.innerHTML = `
            <div style="padding-top:12px;border-top:1px solid var(--color-border)">
              <h4 style="margin:0 0 8px">🏷 标签索引：${escapeHtml(tName)}</h4>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                ${g.records.map((r) => `<a href="#/notes/${r.id}" class="tag-pill" style="color:var(--color-primary)">📝 ${escapeHtml(r.title || r.record_date)}</a>`).join("")}
                ${g.articles.map((a) => `<a href="#/knowledge/${a.id}" class="tag-pill" style="color:var(--color-primary)">🧠 ${escapeHtml(a.title)}</a>`).join("")}
              </div>
            </div>
          `;
        };
      });
      body.querySelector("#add-tag-btn").onclick = async () => {
        const name = body.querySelector("#new-tag-name").value.trim();
        const color = body.querySelector("#new-tag-color").value;
        if (!name) return;
        await api.post("/knowledge/tags", { name, color });
        await refreshLookups();
        loadTab();
      };
      body.querySelectorAll("[data-edit-tag]").forEach((btn) => {
        btn.onclick = () => {
          openModal({
            title: "编辑标签",
            bodyHtml: `
              <div class="form-group"><label class="form-label">标签名称</label><input id="et-name" class="input" value="${escapeHtml(btn.dataset.cur)}" /></div>
              <div class="form-group"><label class="form-label">标签颜色</label><input id="et-color" type="color" value="${escapeHtml(btn.dataset.color)}" /></div>
            `,
            footerHtml: `<button class="btn btn-primary" id="et-save">保存</button>`,
            onMount: (box, close) => {
              box.querySelector("#et-save").onclick = async () => {
                const name = box.querySelector("#et-name").value.trim();
                const color = box.querySelector("#et-color").value;
                if (!name) return;
                await api.put(`/knowledge/tags/${btn.dataset.editTag}`, { name, color });
                close();
                await refreshLookups();
                showToast("标签已更新", "success");
                loadTab();
              };
            },
          });
        };
      });
      body.querySelectorAll("[data-merge-tag]").forEach((btn) => {
        btn.onclick = () => {
          const sourceId = Number(btn.dataset.mergeTag);
          const candidates = res.items.filter((x) => x.id !== sourceId);
          if (!candidates.length) return showToast("没有可合并的目标标签", "warning");
          openModal({
            title: `合并标签「${btn.dataset.cur}」`,
            bodyHtml: `
              <div class="form-group">
                <label class="form-label">将所有引用迁移并合并到目标标签：</label>
                <select id="mt-target" class="select">
                  ${candidates.map((c) => `<option value="${c.id}">${escapeHtml(c.name)} (${c.total_count})</option>`).join("")}
                </select>
              </div>
            `,
            footerHtml: `<button class="btn btn-primary" id="mt-ok">确认合并</button>`,
            onMount: (box, close) => {
              box.querySelector("#mt-ok").onclick = async () => {
                const targetId = box.querySelector("#mt-target").value;
                await api.del(`/knowledge/tags/${sourceId}?merge_into_id=${targetId}`);
                close();
                await refreshLookups();
                showToast("标签已合并", "success");
                loadTab();
              };
            },
          });
        };
      });
      body.querySelectorAll("[data-del-tag]").forEach((btn) => {
        btn.onclick = async () => {
          if (!await confirmDialog({
            title: "删除标签", message: "将移除记录和知识文档中的该标签，确认删除？", confirmText: "删除",
          })) return;
          try {
            await api.del(`/knowledge/tags/${btn.dataset.delTag}`);
            await refreshLookups();
            await loadTab();
          } catch (err) {
            showToast(err.message, "error");
          }
        };
      });
    } else if (tab === "resolved") {
      const res = await api.get(`/problems?status=resolved&page_size=50&page=${page}`);
      if (tab !== "resolved") return;
      body.innerHTML = res.items.length
        ? res.items
            .map(
              (p) => `
            <div class="card" style="margin-bottom:10px">
              <h4 style="margin:0 0 6px"><a href="#/problems/${p.id}">🟢 ${escapeHtml(p.title)}</a></h4>
              <p style="margin:4px 0;font-size:13px"><strong>现象：</strong>${escapeHtml(p.phenomenon)}</p>
              <p style="margin:4px 0;font-size:13px"><strong>根因：</strong>${escapeHtml(p.root_cause)}</p>
              <p style="margin:4px 0;font-size:13px"><strong>方案：</strong>${escapeHtml(p.solution)}</p>
            </div>`
            )
            .join("")
        : emptyState("🟢", "暂无已解决的问题");
      const pager = document.createElement("div");
      body.append(pager);
      renderPagination(pager, {
        page, pageSize: 50, total: res.total,
        onPageChange: next => { page = next; loadTab(); },
      });
    } else if (tab === "graph") {
      await renderKnowledgeGraph(body, {
        centerType,
        centerId,
        depth: 1,
        onFocusCenter: (nextType, nextId) => {
          const nextHash =
            nextType && nextId
              ? `#/knowledge/graph?center=${encodeURIComponent(`${nextType}:${nextId}`)}`
              : "#/knowledge/graph";
          if (window.location.hash !== nextHash) {
            window.location.hash = nextHash;
          } else {
            centerType = nextType || "";
            centerId = nextId || "";
            loadTab();
          }
        },
      });
    }
  }

  container.querySelectorAll("[data-ktab]").forEach((btn) => {
    btn.onclick = () => {
      tab = btn.dataset.ktab;
      if (tab !== "graph") {
        centerType = "";
        centerId = "";
      }
      page = 1;
      container.querySelectorAll("[data-ktab]").forEach((b) => b.classList.toggle("active", b === btn));
      loadTab();
    };
  });

  await loadTab();
}
