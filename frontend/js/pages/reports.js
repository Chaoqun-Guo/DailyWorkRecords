import { api } from "../api.js";
import { bindRelated } from "../components/related.js";
import { confirmDialog, openModal } from "../components/modal.js";
import { renderPagination } from "../components/pagination.js";
import { emptyState, skeletonLines } from "../components/skeleton.js";
import { showToast } from "../components/toast.js";
import { leaveProject, mountMarkdownEditor, pendingMarkdownEditors } from "../markdown-editor.js";
import { mountEntityActions } from "../plugin-loader.js";
import { syncProjectOptions } from "../project-filters.js";
import { store } from "../state.js";
import { copyToClipboard, currentWeekBounds, debounce, escapeHtml, renderSafeMarkdown, todayISO } from "../utils.js";
import { openCreateShareModal } from "./share.js";

export async function renderReports(container, { param } = {}) {
  let activeType = "daily"; // daily | weekly | monthly | project
  let currentReport = null;
  let selection = 0;
  let editMode = false;
  let editorInstance = null;
  let filterStatus = "";
  let filterProject = "";
  let filterQ = "";
  let filterStartDate = "";
  let filterEndDate = "";
  let sortBy = "-report_date";
  let page = 1;
  const pageSize = 20;
  let listSeq = 0;

  if (param) {
    try {
      const pre = await api.get(`/reports/${param}`);
      currentReport = pre;
      activeType = pre.type;
    } catch (_) {}
  }

  container.innerHTML = `
    <div class="page-header">
      <h1 class="page-title">报告管理</h1>
      <div class="tabs" style="margin:0;border:none">
        <button class="tab-btn active" data-rtype="daily">日报</button>
        <button class="tab-btn" data-rtype="weekly">周报</button>
        <button class="tab-btn" data-rtype="monthly">月报</button>
        <button class="tab-btn" data-rtype="project">项目总结</button>
      </div>
    </div>

    <div class="card" style="margin-bottom:12px;display:flex;gap:10px;align-items:center;flex-wrap:wrap">
      <div id="rep-controls" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap"></div>
      <button class="btn btn-primary btn-sm" id="rep-gen-btn">⚡ 生成报告</button>
    </div>

    <div class="task-filter-bar" id="rep-filter-bar" role="search" aria-label="报告筛选与排序">
      <input id="rep-q-filter" type="search" class="input task-filter-search" placeholder="搜索报告日期、路径、项目或正文内容…" aria-label="搜索报告" />
      <select id="rep-status-filter" class="select select-sm task-filter-select" aria-label="按报告状态筛选">
        <option value="">全部状态</option>
        <option value="draft">draft</option>
        <option value="edited">edited</option>
      </select>
      <select data-project-filter id="rep-proj-filter" class="select select-sm task-filter-select" aria-label="按项目筛选">
        <option value="">全部项目</option>
        ${store.projects.map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join("")}
      </select>
      <span style="display:inline-flex;align-items:center;gap:6px;font-size:12px;color:var(--color-text-secondary)">
        <span>日期</span>
        <input id="rep-start-date" type="date" class="input task-filter-date" aria-label="报告日期起" />
        <span>至</span>
        <input id="rep-end-date" type="date" class="input task-filter-date" aria-label="报告日期止" />
      </span>
      <select id="rep-sort-filter" class="select select-sm task-filter-select" aria-label="报告排序方式">
        <option value="-report_date">排序：报告日期 ↓</option>
        <option value="report_date">排序：报告日期 ↑</option>
        <option value="-updated_at">排序：最近更新</option>
        <option value="-created_at">排序：最新创建</option>
      </select>
      <button type="button" class="btn btn-sm" id="rep-filter-reset">重置</button>
    </div>

    <div class="split-2">
      <div>
        <div id="rep-list-panel" class="list-panel">${skeletonLines(4)}</div>
        <div id="rep-pagination"></div>
      </div>
      <div id="rep-detail-panel" class="card">${emptyState("📊", "选择左侧历史报告或点击上方「生成报告」")}</div>
    </div>
  `;

  function renderControls() {
    const projectFilter = container.querySelector("#rep-proj-filter");
    projectFilter.disabled = activeType !== "project";
    syncProjectOptions(projectFilter, store.projects, projectFilter.disabled ? "" : filterProject);
    projectFilter.title = projectFilter.disabled ? "切换到项目总结后可按项目筛选" : "";
    const ctrl = container.querySelector("#rep-controls");
    const today = todayISO();
    if (activeType === "daily") {
      ctrl.innerHTML = `<label>日期:</label><input id="rc-date" type="date" class="input" style="width:160px" value="${today}" />`;
    } else if (activeType === "weekly") {
      const wk = currentWeekBounds();
      ctrl.innerHTML = `<label>起止:</label><input id="rc-start" type="date" class="input" style="width:150px" value="${wk.start}" /> ~ <input id="rc-end" type="date" class="input" style="width:150px" value="${wk.end}" />
        <select id="rc-format" class="select" aria-label="报告模板" style="width:170px">
          <option value="">普通周报</option><option value="brief">跨项目阶段简报</option><option value="detail">跨项目阶段明细</option>
        </select>
        <details id="rc-portfolio" hidden><summary>选择项目（与前一等长时段对比）</summary>
          <div style="max-height:200px;overflow:auto">${store.projects.map(p => `<label style="display:block"><input type="checkbox" value="${escapeHtml(p.id)}"> ${escapeHtml(p.name)}</label>`).join("")}</div>
        </details>`;
      ctrl.querySelector("#rc-format").onchange = e => { ctrl.querySelector("#rc-portfolio").hidden = !e.target.value; };
    } else if (activeType === "monthly") {
      ctrl.innerHTML = `<label>月份:</label><input id="rc-month" type="month" class="input" style="width:160px" value="${today.slice(0, 7)}" />`;
    } else {
      ctrl.innerHTML = `<label>项目:</label><select data-project-filter id="rc-proj" class="select" style="width:200px">${store.projects.map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)}</option>`).join("")}</select>`;
    }
  }

  async function withSavedReport(action) {
    if (container.inert || !container.isConnected) return;
    container.inert = true;
    try {
      for (const guard of pendingMarkdownEditors(container)) {
        if (!await guard.flush()) return;
      }
      if (container.isConnected) return await action();
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      container.inert = false;
    }
  }

  async function generateReport(forceNew = false, overrides = null, expectedVersion = null) {
    const options = { force_new_version: forceNew, expected_version: expectedVersion };
    const request = ++selection;
    try {
      let rep;
      if (activeType === "daily") {
        const d = overrides?.date || container.querySelector("#rc-date").value || todayISO();
        overrides = { date: d };
        rep = await api.post("/reports/daily/generate", { ...overrides, ...options });
      } else if (activeType === "weekly") {
        const s = overrides?.start_date || container.querySelector("#rc-start").value;
        const e = overrides?.end_date || container.querySelector("#rc-end").value;
        const template = overrides ? overrides.template : container.querySelector("#rc-format").value;
        const ids = overrides?.project_ids || [...container.querySelectorAll("#rc-portfolio input:checked")].map(box => box.value);
        if (template && !ids.length) return showToast("请先选择至少一个有效项目", "warning");
        overrides = {start_date:s, end_date:e, ...(template ? {template, project_ids:ids} : {})};
        rep = await api.post(template ? "/reports/portfolio/generate" : "/reports/weekly/generate", {...overrides, ...options});
        if (template && !rep.confirm_required) rep.portfolio = {template, project_ids:ids};
      } else if (activeType === "monthly") {
        const m = overrides?.month || container.querySelector("#rc-month").value;
        overrides = { month: m };
        rep = await api.post("/reports/monthly/generate", { ...overrides, ...options });
      } else {
        const pid = overrides?.project_id || container.querySelector("#rc-proj")?.value;
        if (!pid) return showToast("请先创建项目", "warning");
        overrides = { project_id: pid };
        const query = new URLSearchParams({force_new_version:forceNew});
        if (expectedVersion != null) query.set("expected_version", expectedVersion);
        rep = await api.post(`/reports/project/${pid}/generate?${query}`);
      }

      if (request !== selection) return;
      if (rep.confirm_required) {
        const ok = await confirmDialog({
          title: "保留人工修改确认",
          message: rep.message || "该报告已有人工编辑版本，重新生成将创建新版本，不会覆盖现有编辑。",
          confirmText: "生成新版本",
          dangerLevel: "medium",
        });
        if (ok) return generateReport(true, overrides, rep.version);
        return;
      }

      if (activeType === "project" && filterProject && rep.project_id !== filterProject) {
        showToast("报告已生成，请切换历史项目筛选查看", "success");
        await loadList();
        return;
      }
      currentReport = rep;
      editMode = false;
      showToast("报告生成成功", "success");
      await loadList();
      if (request === selection) renderDetail(rep);
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function loadList() {
    const seq = ++listSeq;
    const panel = container.querySelector("#rep-list-panel");
    const pagEl = container.querySelector("#rep-pagination");
    const qs = new URLSearchParams({
      type: activeType,
      page: String(page),
      page_size: String(pageSize),
      sort: sortBy,
    });
    if (filterStatus) qs.set("status", filterStatus);
    if (activeType === "project" && filterProject) qs.set("project_id", filterProject);
    if (filterQ.trim()) qs.set("q", filterQ.trim());
    if (filterStartDate) qs.set("start_date", filterStartDate);
    if (filterEndDate) qs.set("end_date", filterEndDate);
    const res = await api.get(`/reports?${qs.toString()}`);
    if (seq !== listSeq || !panel?.isConnected) return;
    renderPagination(pagEl, {
      page,
      pageSize,
      total: res.total,
      onPageChange: (p) => { page = p; loadList(); },
    });
    if (!res.items.length) {
      panel.innerHTML = emptyState("📊", "暂无该类型历史报告");
      return;
    }
    panel.innerHTML = res.items
      .map(
        (r) => `
      <div class="list-item ${currentReport?.id === r.id ? "selected" : ""}" data-rep-id="${r.id}">
        <div style="display:flex;justify-content:space-between">
          <strong>${escapeHtml(r.report_date)}</strong>
          <span class="badge ${r.status === "edited" ? "badge-primary" : ""}">v${r.version} · ${r.status}</span>
        </div>
        <div style="font-size:11px;color:var(--color-text-muted);margin-top:2px">${r.file_path.startsWith("reports/weekly/portfolio-") ? "跨项目 · " : ""}${escapeHtml(r.file_path)}${r.project_name ? ` · ${escapeHtml(r.project_name)}` : ""}</div>
      </div>`
      )
      .join("");
    panel.querySelectorAll("[data-rep-id]").forEach((el) => {
      el.onclick = () => withSavedReport(async () => {
        const request = ++selection;
        const rep = await api.get(`/reports/${el.dataset.repId}`);
        if (request !== selection || !container.isConnected) return;
        currentReport = rep;
        editMode = false;
        loadList();
        renderDetail(rep);
      });
    });
  }

  function renderDetail(rep) {
    const detail = container.querySelector("#rep-detail-panel");
    detail.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:12px">
        <div>
          <h2 style="margin:0">${rep.type.toUpperCase()} · ${escapeHtml(rep.report_date)}</h2>
          <span style="font-size:12px;color:var(--color-text-muted)"><span id="rd-revision">版本 v${rep.version} (${rep.status})</span> · ${escapeHtml(rep.file_path)}</span>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
          <select id="rd-polish-style" class="select select-sm" style="width:auto" title="AI 润色风格">
            <option value="concise">精简条理</option>
            <option value="executive">汇报摘要</option>
            <option value="technical">技术复盘</option>
          </select>
          <button class="btn btn-sm" id="rd-polish">✨ AI 润色</button>
          <button class="btn btn-sm" id="rd-share" title="创建只读分享链接">🔗 分享</button>
          <button class="btn btn-sm" id="rd-toggle-edit">${editMode ? "退出编辑" : "编辑"}</button>
          <button class="btn btn-sm" id="rd-regen">🔄 重新生成</button>
          <button class="btn btn-sm" id="rd-copy">复制 MD</button>
          <button class="btn btn-sm" id="rd-export">导出 .md</button>
          <button class="btn btn-sm" id="rd-versions">版本历史</button>
          <span id="rd-plugin-actions" style="display:contents"></span>
          <button class="btn btn-sm btn-danger" id="rd-delete">删除</button>
        </div>
      </div>
      <div id="rd-sources"></div>
      <div id="rd-content-area"></div>
    `;

    bindRelated(detail.querySelector("#rd-sources"), "report", rep.id, rep.version);
    const area = detail.querySelector("#rd-content-area");
    mountEntityActions(detail.querySelector("#rd-plugin-actions"), "report", rep);
    if (editMode) {
      let baseVersion = rep.version;
      editorInstance = mountMarkdownEditor(area, {
        initialValue: rep.content,
        onSave: async (val) => {
          const updated = await api.put(`/reports/${rep.id}`, { content: val, expected_version: baseVersion });
          baseVersion = updated.version;
          if (area.isConnected && currentReport?.id === rep.id) {
            currentReport = updated;
            detail.querySelector("#rd-revision").textContent = `版本 v${updated.version} (${updated.status})`;
            const sources = detail.querySelector("#rd-sources");
            sources.replaceChildren();
            bindRelated(sources, "report", updated.id, updated.version);
          }
          loadList();
        },
      });
    } else {
      editorInstance = null;
      area.innerHTML = `<div class="markdown-body">${renderSafeMarkdown(rep.content)}</div>`;
    }

    function openPolishModal(targetRep, res) {
      let showRaw = false;
      const offlineBanner = !res.available
        ? `<div class="ai-offline-banner">${escapeHtml(res.message || "当前处于离线/降级模式（未启用 LLM），以下为原稿预览。")}</div>`
        : "";
      openModal({
        title: "✨ AI 报告润色预览",
        bodyHtml: `
          ${offlineBanner}
          <div class="polish-compare">
            <div class="polish-col">
              <div class="polish-col-head"><strong>原稿</strong></div>
              <div class="markdown-body">${renderSafeMarkdown(res.original_content)}</div>
            </div>
            <div class="polish-col">
              <div class="polish-col-head">
                <strong>AI 润色预览</strong>
                <button type="button" class="btn btn-sm" id="polish-toggle-raw">查看源码</button>
              </div>
              <div class="markdown-body" id="polish-preview-rendered">${renderSafeMarkdown(res.polished_content)}</div>
              <pre class="polish-raw-pre hidden" id="polish-preview-raw">${escapeHtml(res.polished_content)}</pre>
            </div>
          </div>
        `,
        footerHtml: `
          <button type="button" class="btn" id="polish-cancel">取消</button>
          <button type="button" class="btn" id="polish-copy">复制润色稿</button>
          <button type="button" class="btn" id="polish-to-editor">填入编辑器微调</button>
          <button type="button" class="btn btn-primary" id="polish-save-version">直接存为新版本</button>
        `,
        onMount: (box, close) => {
          box.style.maxWidth = "900px";
          const toggleBtn = box.querySelector("#polish-toggle-raw");
          const renderedEl = box.querySelector("#polish-preview-rendered");
          const rawEl = box.querySelector("#polish-preview-raw");
          toggleBtn.onclick = () => {
            showRaw = !showRaw;
            renderedEl.classList.toggle("hidden", showRaw);
            rawEl.classList.toggle("hidden", !showRaw);
            toggleBtn.textContent = showRaw ? "渲染预览" : "查看源码";
          };
          box.querySelector("#polish-cancel").onclick = close;
          box.querySelector("#polish-copy").onclick = async () => {
            await copyToClipboard(res.polished_content || "");
            showToast("已复制润色稿到剪贴板", "success");
          };
          box.querySelector("#polish-to-editor").onclick = () => {
            close();
            if (!currentReport || currentReport.id !== targetRep.id) {
              currentReport = targetRep;
            }
            editMode = true;
            renderDetail(currentReport);
            editorInstance?.setValue(res.polished_content || "", { requireConfirmation: true });
            showToast("已填入编辑器，请确认后保存", "success");
          };
          box.querySelector("#polish-save-version").onclick = async () => {
            const saveBtn = box.querySelector("#polish-save-version");
            const content = res.polished_content || "";
            if (!content.trim()) {
              showToast("润色内容为空，无法保存", "warning");
              return;
            }
            saveBtn.disabled = true;
            saveBtn.textContent = "保存中…";
            try {
              const updated = await api.put(`/reports/${targetRep.id}`, { content, expected_version: targetRep.version });
              if (!saveBtn.isConnected) return;
              close();
              if (!container.isConnected) return;
              if (currentReport?.id === targetRep.id) {
                currentReport = updated;
                editMode = false;
                await loadList();
                if (!container.isConnected) return;
                renderDetail(updated);
              } else {
                await loadList();
              }
              showToast("已保存为新版本（原历史快照已保留）", "success");
            } catch (err) {
              if (!saveBtn.isConnected) return;
              showToast(err.message || "保存新版本失败", "error");
              saveBtn.disabled = false;
              saveBtn.textContent = "直接存为新版本";
            }
          };
        },
      });
    }

    detail.querySelector("#rd-polish").onclick = async () => {
      const styleSel = detail.querySelector("#rd-polish-style");
      const polishBtn = detail.querySelector("#rd-polish");
      const style = styleSel.value || "concise";
      polishBtn.disabled = true;
      styleSel.disabled = true;
      polishBtn.textContent = "润色中…";
      try {
        const res = await api.post(`/reports/${rep.id}/ai-polish`, { style });
        if (!polishBtn.isConnected) return;
        openPolishModal(currentReport, res);
      } catch (err) {
        if (!polishBtn.isConnected) return;
        showToast(err.message || "AI 润色失败", "error");
      } finally {
        if (!polishBtn.isConnected) return;
        polishBtn.disabled = false;
        if (styleSel.isConnected) styleSel.disabled = false;
        polishBtn.textContent = "✨ AI 润色";
      }
    };

    detail.querySelector("#rd-toggle-edit").onclick = async event => {
      const button = event.currentTarget;
      if (editMode && editorInstance && pendingMarkdownEditors(detail).length) {
        button.disabled = true;
        const ok = await editorInstance.saveNow();
        button.disabled = false;
        if (!ok || !button.isConnected) return;
      }
      editMode = !editMode;
      renderDetail(currentReport);
    };
    detail.querySelector("#rd-share").onclick = () => {
      openCreateShareModal({
        entityType: "report",
        entityId: rep.id,
        title: `${rep.type.toUpperCase()} · ${rep.report_date}`,
      });
    };
    detail.querySelector("#rd-regen").onclick = async function () {
      if (rep.file_path.startsWith("reports/weekly/portfolio-")) {
        try {
          const fresh = await api.get("/reports/" + rep.id);
          if (!this.isConnected || currentReport?.id !== rep.id) return;
          if (!fresh.portfolio?.project_ids?.length) throw new Error("缺少项目来源，请在上方重新选择");
          return generateReport(false, {start_date:fresh.start_date,end_date:fresh.end_date,...fresh.portfolio}, currentReport.version);
        } catch (err) { showToast(err.message, "error"); return; }
      }
      const overrides =
        rep.type === "daily"
          ? { date: rep.report_date }
          : rep.type === "weekly"
            ? { start_date: rep.start_date, end_date: rep.end_date, ...rep.portfolio }
            : rep.type === "monthly"
              ? { month: rep.report_date.slice(0, 7) }
              : { project_id: rep.project_id };
      return generateReport(false, overrides, currentReport.version);
    };
    detail.querySelector("#rd-copy").onclick = async () => {
      await copyToClipboard(currentReport.content);
      showToast("Markdown 内容已复制到剪贴板", "success");
    };
    detail.querySelector("#rd-export").onclick = async () => {
      const { blob } = await api.download(`/reports/${rep.id}/export`);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${rep.type}-${rep.report_date}.md`;
      a.click();
      URL.revokeObjectURL(url);
    };
    detail.querySelector("#rd-versions").onclick = async () => {
      const baseVersion = currentReport.version;
      const vers = await api.get(`/reports/${rep.id}/versions`);
      openModal({
        title: "报告版本历史",
        bodyHtml: vers.items.length
          ? vers.items
              .map(
                (v) => `
              <div class="card" style="margin-bottom:8px">
                <div style="display:flex;justify-content:space-between;align-items:center">
                  <strong>v${v.version_number} (${escapeHtml(v.source)})</strong>
                  <button class="btn btn-sm btn-primary" data-rep-rb="${v.version_number}">回滚此版本</button>
                </div>
                <div style="font-size:12px;color:var(--color-text-muted)">${escapeHtml(v.created_at)}</div>
                <pre style="margin-top:6px;white-space:pre-wrap;word-break:break-word;max-height:320px;overflow:auto;font-size:12px;background:var(--color-bg-secondary);padding:8px;border-radius:4px">${escapeHtml(v.content || "")}</pre>
              </div>`
              )
              .join("")
          : "<p>暂无旧版本快照</p>",
        onMount: (box, close) => {
          box.querySelectorAll("[data-rep-rb]").forEach((btn) => {
            btn.onclick = () => withSavedReport(async () => {
              const updated = await api.post(`/reports/${rep.id}/versions/${btn.dataset.repRb}/rollback?expected_version=${baseVersion}`);
              currentReport = updated;
              editMode = false;
              close();
              showToast(`已回滚至 v${btn.dataset.repRb}`, "success");
              await loadList();
              renderDetail(updated);
            });
          });
        },
      });
    };
    detail.querySelector("#rd-delete").onclick = async () => {
      const ok = await confirmDialog({
        title: "删除报告",
        message: `确定永久删除「${rep.type.toUpperCase()} · ${rep.report_date}」吗？将同步删除对应 Markdown 文件、历史版本快照与关联的只读分享链接，且不可恢复。`,
        confirmText: "确认删除",
        dangerLevel: "high",
      });
      if (!ok) return;
      await api.del(`/reports/${rep.id}`);
      currentReport = null;
      editMode = false;
      showToast("报告已删除", "success");
      detail.innerHTML = emptyState("📊", "选择左侧报告或点击「生成报告」");
      await loadList();
    };
    for (const id of ["rd-polish", "rd-versions", "rd-regen", "rd-delete"]) {
      const button = detail.querySelector("#" + id);
      const handle = button.onclick;
      button.onclick = event => withSavedReport(() => handle.call(button, event));
    }
  }

  const applyReportFilterChange = () => {
    page = 1;
    loadList();
  };
  const rqEl = container.querySelector("#rep-q-filter");
  const rStatEl = container.querySelector("#rep-status-filter");
  const rProjEl = container.querySelector("#rep-proj-filter");
  const rStartEl = container.querySelector("#rep-start-date");
  const rEndEl = container.querySelector("#rep-end-date");
  const rSortEl = container.querySelector("#rep-sort-filter");

  const debouncedRepSearch = debounce(() => {
    filterQ = rqEl.value;
    applyReportFilterChange();
  }, 220);
  rqEl.oninput = debouncedRepSearch;
  rqEl.onkeydown = (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      filterQ = rqEl.value;
      applyReportFilterChange();
    }
  };
  rStatEl.onchange = (e) => {
    filterStatus = e.target.value;
    applyReportFilterChange();
  };
  async function clearSelection() {
    if (container.inert || !await leaveProject(container, rProjEl, filterProject)) return false;
    selection++;
    currentReport = editorInstance = null;
    editMode = false;
    container.querySelector("#rep-detail-panel").innerHTML = emptyState("📊", "选择当前项目的报告");
    container.querySelector("#rep-list-panel").replaceChildren();
    return true;
  }
  rProjEl.onchange = async () => {
    const next = rProjEl.value;
    if (!await clearSelection()) return;
    filterProject = rProjEl.value = next;
    applyReportFilterChange();
  };
  rStartEl.onchange = (e) => {
    filterStartDate = e.target.value;
    applyReportFilterChange();
  };
  rEndEl.onchange = (e) => {
    filterEndDate = e.target.value;
    applyReportFilterChange();
  };
  rSortEl.onchange = (e) => {
    sortBy = e.target.value;
    applyReportFilterChange();
  };
  container.querySelector("#rep-filter-reset").onclick = async () => {
    if (!await clearSelection()) return;
    filterStatus = "";
    filterProject = "";
    filterQ = "";
    filterStartDate = "";
    filterEndDate = "";
    sortBy = "-report_date";
    rqEl.value = "";
    rStatEl.value = "";
    rProjEl.value = "";
    rStartEl.value = "";
    rEndEl.value = "";
    rSortEl.value = "-report_date";
    applyReportFilterChange();
  };

  container.querySelector("#rep-gen-btn").onclick = () => withSavedReport(() => generateReport(false));
  container.querySelectorAll("[data-rtype]").forEach((btn) => {
    btn.onclick = async () => {
      if (!await clearSelection()) return;
      activeType = btn.dataset.rtype;
      currentReport = null;
      page = 1;
      container.querySelectorAll("[data-rtype]").forEach((b) => b.classList.toggle("active", b === btn));
      renderControls();
      loadList();
      container.querySelector("#rep-detail-panel").innerHTML = emptyState("📊", "选择左侧报告或点击「生成报告」");
    };
  });

  renderControls();
  container.querySelectorAll("[data-rtype]").forEach((b) =>
    b.classList.toggle("active", b.dataset.rtype === activeType)
  );
  await loadList();
  if (currentReport) {
    renderDetail(currentReport);
  }
}
