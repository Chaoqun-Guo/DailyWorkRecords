import { defaultProject } from "../project-filters.js";
import { api } from "../api.js";
import { bindRelated } from "../components/related.js";
import { renderKnowledgeGraph } from "../components/graph-view.js";
import { confirmDialog, openModal } from "../components/modal.js";
import { renderPagination } from "../components/pagination.js";
import { emptyState, skeletonLines } from "../components/skeleton.js";
import { showToast } from "../components/toast.js";
import { mountEntityActions } from "../plugin-loader.js";
import { refreshLookups, store } from "../state.js";
import { debounce, entityHref, escapeHtml, sourceRecordLink } from "../utils.js";

const STATUS_ICON = { open: "🔴", investigating: "🟡", resolved: "🟢" };

export async function renderProblems(container, { param }) {
  let selectedId = param || "";
  let canLeave = () => true;
  let filterStatus = "";
  let filterSeverity = "";
  let filterProject = "";
  let filterQ = "";
  let filterStartDate = "";
  let filterEndDate = "";
  let sortBy = "-updated_at";
  let page = 1;
  const pageSize = 20;
  let listSeq = 0;

  container.innerHTML = `
    <div class="page-header">
      <h1 class="page-title">问题追踪</h1>
      <button class="btn btn-primary btn-sm" id="prob-create-btn">+ 新建问题</button>
    </div>
    <div class="task-filter-bar" id="prob-filter-bar" role="search" aria-label="问题筛选与排序">
      <input id="prob-q-filter" type="search" class="input task-filter-search" placeholder="搜索问题标题、现象、根因或解决方案…" aria-label="搜索问题" />
      <select id="prob-status-filter" class="select select-sm task-filter-select" aria-label="按问题状态筛选">
        <option value="">全部状态</option>
        <option value="open">待排查 open</option>
        <option value="investigating">排查中 investigating</option>
        <option value="resolved">已解决 resolved</option>
      </select>
      <select id="prob-sev-filter" class="select select-sm task-filter-select" aria-label="按严重程度筛选">
        <option value="">全部严重程度</option>
        <option value="critical">critical</option>
        <option value="high">high</option>
        <option value="medium">medium</option>
        <option value="low">low</option>
      </select>
      <select data-project-filter id="prob-proj-filter" class="select select-sm task-filter-select" aria-label="按所属项目筛选">
        <option value="">全部项目</option>
        <option value="__none__">未关联项目</option>
        ${store.projects.map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join("")}
      </select>
      <span style="display:inline-flex;align-items:center;gap:6px;font-size:12px;color:var(--color-text-secondary)">
        <span>创建</span>
        <input id="prob-start-date" type="date" class="input task-filter-date" aria-label="创建日期起" />
        <span>至</span>
        <input id="prob-end-date" type="date" class="input task-filter-date" aria-label="创建日期止" />
      </span>
      <select id="prob-sort-filter" class="select select-sm task-filter-select" aria-label="问题排序方式">
        <option value="-updated_at">排序：最近更新</option>
        <option value="-created_at">排序：最新创建</option>
        <option value="created_at">排序：最早创建</option>
        <option value="-severity">排序：严重程度 ↓</option>
        <option value="severity">排序：严重程度 ↑</option>
      </select>
      <button type="button" class="btn btn-sm" id="prob-filter-reset">重置</button>
    </div>
    <div class="split-2">
      <div>
        <div id="prob-list-panel" class="list-panel">${skeletonLines(4)}</div>
        <div id="prob-pagination"></div>
      </div>
      <div id="prob-detail-panel" class="card">${emptyState("🎯", "选择左侧问题查看详情与三段式排查记录")}</div>
    </div>
  `;

  container.querySelector("#prob-create-btn").onclick = () => {
    openModal({
      title: "新建问题记录",
      bodyHtml: `
        <div class="form-group">
          <label class="form-label">问题标题 *</label>
          <input id="pm-title" class="input" placeholder="简述遇到的问题…" />
        </div>
        <div class="grid-2">
          <div class="form-group">
            <label class="form-label">严重程度</label>
            <select id="pm-sev" class="select">
              <option value="low">low</option>
              <option value="medium" selected>medium</option>
              <option value="high">high</option>
              <option value="critical">critical</option>
            </select>
          </div>
          <div class="form-group">
            <label class="form-label">所属项目</label>
            <select data-project-filter id="pm-proj" class="select">
              <option value="">无</option>
              ${store.projects.map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join("")}
            </select>
          </div>
        </div>
        <div class="form-group">
          <label class="form-label">问题现象</label>
          <textarea id="pm-phenom" class="textarea" rows="3"></textarea>
        </div>
      `,
      footerHtml: `<button class="btn btn-primary" id="pm-save">保存</button>`,
      onMount: (box, close) => {
        defaultProject(box.querySelector("#pm-proj"), filterProject);
        box.querySelector("#pm-save").onclick = async () => {
          const title = box.querySelector("#pm-title").value.trim();
          if (!title) return showToast("请填写问题标题", "warning");
          const created = await api.post("/problems", {
            title,
            severity: box.querySelector("#pm-sev").value,
            project_id: box.querySelector("#pm-proj").value || null,
            phenomenon: box.querySelector("#pm-phenom").value,
          });
          close();
          await refreshLookups();
          selectedId = !filterProject || filterProject === (created.project_id || "__none__") ? created.id : "";
          showToast("问题已记录", "success");
          await loadList();
          if (selectedId) await loadDetail(created.id);
        };
      },
    });
  };

  async function loadList() {
    const seq = ++listSeq;
    const panel = container.querySelector("#prob-list-panel");
    const pagEl = container.querySelector("#prob-pagination");
    const qs = new URLSearchParams({
      page: String(page),
      page_size: String(pageSize),
      sort: sortBy,
    });
    if (filterStatus) qs.set("status", filterStatus);
    if (filterSeverity) qs.set("severity", filterSeverity);
    if (filterProject) qs.set("project_id", filterProject);
    if (filterQ.trim()) qs.set("q", filterQ.trim());
    if (filterStartDate) qs.set("start_date", filterStartDate);
    if (filterEndDate) qs.set("end_date", filterEndDate);
    const res = await api.get(`/problems?${qs.toString()}`);
    if (seq !== listSeq || !panel?.isConnected) return;
    renderPagination(pagEl, {
      page,
      pageSize,
      total: res.total,
      onPageChange: (p) => { page = p; loadList(); },
    });
    if (!res.items.length) {
      panel.innerHTML = emptyState("🎯", "暂无问题记录");
      return;
    }
    panel.innerHTML = res.items
      .map(
        (p) => `
      <div class="list-item ${p.id === selectedId ? "selected" : ""}" data-prob-id="${p.id}">
        <div style="display:flex;justify-content:space-between">
          <strong>${STATUS_ICON[p.status] || ""} ${escapeHtml(p.title)}</strong>
          <span class="badge badge-${p.severity}">${p.severity}</span>
        </div>
        <div style="font-size:12px;color:var(--color-text-secondary);margin-top:4px">
          ${escapeHtml(p.project_name || "未关联项目")} · ${p.status}
        </div>
      </div>`
      )
      .join("");
    panel.querySelectorAll("[data-prob-id]").forEach((el) => {
      el.onclick = () => {
        selectedId = el.dataset.probId;
        loadList();
        loadDetail(selectedId);
      };
    });
  }

  async function loadDetail(id) {
    const detail = container.querySelector("#prob-detail-panel");
    const p = await api.get(`/problems/${id}`);

    if (!detail.isConnected || selectedId !== id) return;
    detail.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:12px;flex-wrap:wrap">
        ${sourceRecordLink(p)}
        <input id="pd-title" class="input" style="flex:1;font-weight:700" value="${escapeHtml(p.title)}" />
        <select id="pd-status" class="select" style="width:150px">
          <option value="open" ${p.status === "open" ? "selected" : ""}>🔴 open</option>
          <option value="investigating" ${p.status === "investigating" ? "selected" : ""}>🟡 investigating</option>
          <option value="resolved" ${p.status === "resolved" ? "selected" : ""}>🟢 resolved</option>
        </select>
        <button class="btn btn-sm" id="pd-ai-suggest">🤖 AI 分析建议</button>
        <button class="btn btn-sm" id="pd-task">创建跟进任务</button>
        <button class="btn btn-sm" id="pd-article">整理为知识</button>
        <span id="pd-plugin-actions" style="display:contents"></span>
        <button class="btn btn-primary btn-sm" id="pd-save">保存全部</button>
        <button class="btn btn-sm btn-danger" id="pd-del">删除</button>
      </div>
      <div id="pd-related"></div>
      <div class="form-group">
        <label class="form-label">1. 问题现象</label>
        <textarea id="pd-phenom" class="textarea" rows="4">${escapeHtml(p.phenomenon)}</textarea>
      </div>
      <div class="form-group">
        <label class="form-label">2. 原因分析</label>
        <textarea id="pd-cause" class="textarea" rows="4">${escapeHtml(p.root_cause)}</textarea>
      </div>
      <div class="form-group">
        <label class="form-label">3. 解决方案</label>
        <textarea id="pd-sol" class="textarea" rows="4">${escapeHtml(p.solution)}</textarea>
      </div>
      <div style="padding-top:10px;border-top:1px solid var(--color-border)">
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px">
          <strong style="font-size:12px">关联工作记录 (${p.related_records?.length || 0})</strong>
          <select data-project-filter id="pd-record-project" class="select" aria-label="可关联记录的项目"><option value="">全部项目</option></select>
          <input id="pd-record-search" class="input" type="search" placeholder="搜索工作记录" aria-label="搜索工作记录">
          <select id="pd-link-rec" class="select" aria-label="选择工作记录"></select>
          <button class="btn btn-sm" id="pd-link-btn" disabled>关联</button>
        </div>
        <div id="pd-record-pages"></div>
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          ${(p.related_records || []).map((r) => `<a href="#/notes/${r.id}" class="tag-pill" style="color:var(--color-primary)">${escapeHtml(r.title || r.record_date)}</a>`).join("")}
        </div>
        ${
          p.backlinks?.length
            ? `<div style="margin-top:8px;display:flex;gap:6px;flex-wrap:wrap">
                <strong style="font-size:12px">反向链接：</strong>
                ${p.backlinks.map((b) => `<a href="${entityHref(b.source_type, b.source_id)}" class="tag-pill" style="color:var(--color-primary)">← ${escapeHtml(b.title)}</a>`).join("")}
              </div>`
            : ""
        }
        <details open class="local-graph-card">
          <summary class="local-graph-header">
            <strong>🕸️ 关系预览（1 跳图谱）</strong>
            <a href="#/knowledge/graph?center=${encodeURIComponent(`problem:${id}`)}" class="btn btn-sm btn-ghost">在全局图谱中查看 →</a>
          </summary>
          <div id="pd-local-graph"></div>
        </details>
      </div>
    `;

    mountEntityActions(detail.querySelector("#pd-plugin-actions"), "problem", p);

    bindRelated(detail.querySelector("#pd-related"), "problem", id);
    canLeave = () => {
      if (!detail.querySelector("#pd-save")) return true;
      const fields = {title:"title", phenom:"phenomenon", cause:"root_cause", sol:"solution"};
      if (detail.querySelector("#pd-save").disabled || Object.entries(fields).some(
        ([key, field]) => detail.querySelector("#pd-" + key).value !== (p[field] || "")
      )) {
        showToast("请先保存当前问题，再切换项目", "warning");
        return false;
      }
      return true;
    };
    function derive(article) {
      const fields = ["pd-phenom", "pd-cause", "pd-sol"].map(key => detail.querySelector("#" + key).value);
      if (detail.querySelector("#pd-save").disabled || detail.querySelector("#pd-title").value.trim() !== p.title ||
          fields.some((v, i) => v.trim() !== ([p.phenomenon,p.root_cause,p.solution][i] || "").trim())) {
        return showToast("请先保存问题，再创建关联内容", "warning");
      }
      const kind = article ? "knowledge" : "task";
      const title = article ? p.title : "跟进 · " + p.title;
      const draft = fields.map((v,i) => v.trim() ? "## " + ["问题现象","原因分析","解决方案"][i] + "\n" + v : "").filter(Boolean).join("\n\n");
      openModal({
        title: article ? "整理为知识" : "创建跟进任务",
        bodyHtml: `<p>将继承问题项目并附加来源标记。每次确认都会新建一条。</p>
          <input id="derived-title" class="input" aria-label="标题" value="${escapeHtml(title)}">
          <textarea id="derived-body" aria-label="正文" class="textarea" rows="8">${escapeHtml(draft)}</textarea>`,
        footerHtml: '<button class="btn btn-primary" id="derive-save">确认创建</button>',
        onMount(box, close) {
          const submit = box.querySelector("#derive-save");
          submit.onclick = async () => {
            if (submit.disabled) return;
            const name = box.querySelector("#derived-title").value.trim();
            if (!name) return showToast("请填写标题", "warning");
            submit.disabled = true;
            try {
              const created = await api.post(article ? "/knowledge/articles" : "/tasks", {
                title:name, content:box.querySelector("#derived-body").value + "\n\n@{problem:" + id + "}",
                project_id:p.project_id || null,
              });
              if (box.isConnected) close();
              if (detail.isConnected) {
                const panel = detail.querySelector("#pd-related");
                panel.replaceChildren();
                bindRelated(panel, "problem", id);
                const link = document.createElement("a");
                link.href = entityHref(kind, created.id);
                link.textContent = " 打开新建的" + (article ? "知识文章" : "任务");
                panel.prepend(link);
              }
              showToast("已创建并关联", "success");
              refreshLookups().catch(() => showToast("请刷新列表核对", "warning"));
            } catch (err) {
              showToast("未确认创建结果，请先查关联再重试。" + err.message, "error");
              submit.disabled = false;
            }
          };
        },
      });
    }
    detail.querySelector("#pd-task").onclick = () => derive(false);
    detail.querySelector("#pd-article").onclick = () => derive(true);

    async function saveProblem(changeStatus) {
      const select = detail.querySelector("#pd-status");
      const save = detail.querySelector("#pd-save");
      if (save.disabled) return;
      select.disabled = save.disabled = true;
      try {
        const updated = await api.put(`/problems/${id}`, {
          title: detail.querySelector("#pd-title").value.trim(),
          phenomenon: detail.querySelector("#pd-phenom").value,
          root_cause: detail.querySelector("#pd-cause").value,
          solution: detail.querySelector("#pd-sol").value,
          ...(changeStatus ? { status: select.value } : {}),
        });
        Object.assign(p, updated);
        await refreshLookups();
        showToast(changeStatus && updated.status === "resolved"
          ? "问题已解决，可在知识库的已解决问题中查看" : "问题分析已保存", "success");
        if (save.isConnected) loadList();
      } catch (err) {
        select.value = p.status;
        showToast(err.message || "保存失败，已保留草稿", "error");
      } finally {
        select.disabled = save.disabled = false;
      }
    }
    detail.querySelector("#pd-status").onchange = () => saveProblem(true);
    detail.querySelector("#pd-save").onclick = () => saveProblem(false);

    function appendFieldText(textareaEl, heading, items) {
      if (!textareaEl || !items.length) return false;
      const appended = `${heading}\n${items.map((item) => `- ${item}`).join("\n")}`;
      const existing = textareaEl.value;
      textareaEl.value = existing.trim()
        ? `${existing.replace(/\s+$/, "")}\n\n${appended}`
        : appended;
      return true;
    }

    function openAiSuggestModal(res) {
      const causes = Array.isArray(res.root_cause_suggestions) ? res.root_cause_suggestions : [];
      const actions = Array.isArray(res.action_items) ? res.action_items : [];
      const offlineBanner = !res.available
        ? `<div class="ai-offline-banner">${escapeHtml(res.message || "当前处于离线/降级模式（未启用 LLM），以下为基于本地上下文生成的排查建议：")}</div>`
        : "";
      openModal({
        title: "🤖 AI 问题分析建议",
        bodyHtml: `
          ${offlineBanner}
          <div class="ai-suggest-box">
            <div class="ai-suggest-head">
              <strong>可能根因假设</strong>
              <button type="button" class="btn btn-sm btn-primary" id="ai-append-cause" ${causes.length ? "" : "disabled"}>追加到原因分析</button>
            </div>
            <ul class="ai-suggest-list">
              ${causes.length ? causes.map((c) => `<li>${escapeHtml(c)}</li>`).join("") : "<li>暂无根因假设建议</li>"}
            </ul>
          </div>
          <div class="ai-suggest-box">
            <div class="ai-suggest-head">
              <strong>推荐行动项</strong>
              <button type="button" class="btn btn-sm btn-primary" id="ai-append-sol" ${actions.length ? "" : "disabled"}>追加到解决方案</button>
            </div>
            <ul class="ai-suggest-list">
              ${actions.length ? actions.map((a) => `<li>${escapeHtml(a)}</li>`).join("") : "<li>暂无行动建议</li>"}
            </ul>
          </div>
        `,
        footerHtml: `<button type="button" class="btn" id="ai-suggest-close">关闭</button>`,
        onMount: (box, close) => {
          box.style.maxWidth = "680px";
          box.querySelector("#ai-suggest-close").onclick = close;
          const appendCauseBtn = box.querySelector("#ai-append-cause");
          appendCauseBtn.onclick = () => {
            const causeEl = detail.querySelector("#pd-cause");
            if (!appendFieldText(causeEl, "【AI 根因假设】", causes)) return;
            appendCauseBtn.disabled = true;
            appendCauseBtn.textContent = "✓ 已追加";
            showToast("已追加到输入区，请确认后点击保存分析", "success");
          };
          const appendSolBtn = box.querySelector("#ai-append-sol");
          appendSolBtn.onclick = () => {
            const solEl = detail.querySelector("#pd-sol");
            if (!appendFieldText(solEl, "【AI 推荐行动项】", actions)) return;
            appendSolBtn.disabled = true;
            appendSolBtn.textContent = "✓ 已追加";
            showToast("已追加到输入区，请确认后点击保存分析", "success");
          };
        },
      });
    }

    detail.querySelector("#pd-ai-suggest").onclick = async () => {
      const aiBtn = detail.querySelector("#pd-ai-suggest");
      aiBtn.disabled = true;
      aiBtn.textContent = "分析中…";
      try {
        const res = await api.post(`/problems/${id}/ai-suggest`);
        if (!aiBtn.isConnected) return;
        openAiSuggestModal(res);
      } catch (err) {
        if (!aiBtn.isConnected) return;
        showToast(err.message || "AI 分析建议获取失败", "error");
      } finally {
        if (!aiBtn.isConnected) return;
        aiBtn.disabled = false;
        aiBtn.textContent = "🤖 AI 分析建议";
      }
    };

    const scope = detail.querySelector("#pd-record-project");
    const search = detail.querySelector("#pd-record-search");
    const choices = detail.querySelector("#pd-link-rec");
    const pages = detail.querySelector("#pd-record-pages");
    const link = detail.querySelector("#pd-link-btn");
    defaultProject(scope, p.project_id);
    let generation = 0;
    async function lookup(page = 1) {
      const ticket = ++generation;
      const qs = new URLSearchParams({page, page_size: 20, q: search.value.trim()});
      if (scope.value) qs.set("project_id", scope.value);
      choices.replaceChildren(new Option("读取中…", ""));
      pages.replaceChildren();
      link.disabled = true;
      try {
        const result = await api.get("/records?" + qs);
        if (ticket !== generation || !choices.isConnected) return;
        choices.replaceChildren(new Option(result.total ? "选择工作记录" : "暂无匹配记录", ""));
        for (const r of result.items) {
          const label = [r.project_name || "未关联项目", r.record_date, r.title || r.excerpt].join(" · ");
          choices.add(new Option(label, r.id));
        }
        renderPagination(pages, { page, pageSize: 20, total: result.total, onPageChange: lookup });
      } catch (err) {
        if (ticket !== generation || !choices.isConnected) return;
        choices.replaceChildren(new Option("加载失败，更改条件重试", ""));
        showToast(err.message, "error");
      }
    }
    scope.onchange = () => lookup();
    search.oninput = () => lookup();
    choices.onchange = () => { link.disabled = !choices.value; };
    lookup();
    link.onclick = async () => {
      const rid = choices.value;
      if (!rid || !canLeave()) return;
      link.disabled = true;
      try {
        await api.put(`/records/${rid}`, { problem_id: id });
        showToast("记录已关联到当前问题", "success");
        if (link.isConnected && canLeave()) await loadDetail(id);
      } catch (err) {
        showToast(err.message, "error");
      } finally {
        link.disabled = !choices.value;
      }
    };

    detail.querySelector("#pd-del").onclick = async () => {
      const ok = await confirmDialog({
        title: "删除问题",
        message: "问题记录将移入回收站，可在回收站恢复。",
        confirmText: "移入回收站",
      });
      if (!ok) return;
      await api.del(`/problems/${id}`);
      await refreshLookups();
      selectedId = "";
      detail.innerHTML = emptyState("🎯", "问题已移入回收站");
      showToast("问题已移入回收站", "success");
      loadList();
    };

    renderKnowledgeGraph(detail.querySelector("#pd-local-graph"), {
      centerType: "problem",
      centerId: id,
      depth: 1,
      compact: true,
      height: 230,
    });
  }

  const applyProblemFilterChange = () => {
    page = 1;
    loadList();
  };
  const qEl = container.querySelector("#prob-q-filter");
  const sevEl = container.querySelector("#prob-sev-filter");
  const projEl = container.querySelector("#prob-proj-filter");
  const statusEl = container.querySelector("#prob-status-filter");
  const startEl = container.querySelector("#prob-start-date");
  const endEl = container.querySelector("#prob-end-date");
  const sortEl = container.querySelector("#prob-sort-filter");

  const debouncedProbSearch = debounce(() => {
    filterQ = qEl.value;
    applyProblemFilterChange();
  }, 220);
  qEl.oninput = debouncedProbSearch;
  qEl.onkeydown = (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      filterQ = qEl.value;
      applyProblemFilterChange();
    }
  };
  statusEl.onchange = (e) => {
    filterStatus = e.target.value;
    applyProblemFilterChange();
  };
  sevEl.onchange = (e) => {
    filterSeverity = e.target.value;
    applyProblemFilterChange();
  };
  function clearSelection() {
    if (!canLeave()) {
      projEl.value = filterProject;
      return false;
    }
    selectedId = "";
    canLeave = () => true;
    container.querySelector("#prob-detail-panel").innerHTML = emptyState("🎯", "选择当前项目的问题");
    container.querySelector("#prob-list-panel").replaceChildren();
    return true;
  }
  projEl.onchange = (e) => {
    if (!clearSelection()) return;
    filterProject = e.target.value;
    applyProblemFilterChange();
  };
  startEl.onchange = (e) => {
    filterStartDate = e.target.value;
    applyProblemFilterChange();
  };
  endEl.onchange = (e) => {
    filterEndDate = e.target.value;
    applyProblemFilterChange();
  };
  sortEl.onchange = (e) => {
    sortBy = e.target.value;
    applyProblemFilterChange();
  };
  container.querySelector("#prob-filter-reset").onclick = () => {
    if (!clearSelection()) return;
    filterStatus = "";
    filterSeverity = "";
    filterProject = "";
    filterQ = "";
    filterStartDate = "";
    filterEndDate = "";
    sortBy = "-updated_at";
    qEl.value = "";
    statusEl.value = "";
    sevEl.value = "";
    projEl.value = "";
    startEl.value = "";
    endEl.value = "";
    sortEl.value = "-updated_at";
    applyProblemFilterChange();
  };

  await loadList();
  if (selectedId) await loadDetail(selectedId);
}
