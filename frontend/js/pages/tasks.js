import { defaultProject, syncProjectOptions } from "../project-filters.js";
import { api } from "../api.js";
import { bindRelated } from "../components/related.js";
import { confirmDialog, openModal } from "../components/modal.js";
import { renderPagination } from "../components/pagination.js";
import { emptyState, skeletonLines } from "../components/skeleton.js";
import { showToast } from "../components/toast.js";
import { mountEntityActions } from "../plugin-loader.js";
import { refreshLookups, store } from "../state.js";
import { debounce, escapeHtml, formatTimeShort, sourceRecordLink } from "../utils.js";

const STATUS_LABELS = {
  todo: "待办",
  doing: "进行中",
  done: "已完成",
  cancelled: "已取消",
};

export async function renderTasks(container, { param, query } = {}) {
  const view = query?.get("view");
  let currentView = ["today","overdue"].includes(view) ? view : "kanban"; // kanban | list | today | overdue | history
  let filterProject = query?.get("project_id") || "";
  let filterPriority = "";
  let filterStatus = "";
  let filterDueAfter = "";
  let filterDueBefore = "";
  let filterQ = "";
  let sortBy = "priority";
  let nonHistorySort = sortBy;
  let page = 1;
  const pageSize = 50;

  container.innerHTML = `
    <div class="page-header">
      <h1 class="page-title">任务管理</h1>
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
        <div class="tabs" style="margin:0;border:none">
          <button class="tab-btn active" data-tview="kanban">看板</button>
          <button class="tab-btn" data-tview="list">列表</button>
          <button class="tab-btn" data-tview="today">今日待办</button>
          <button class="tab-btn" data-tview="overdue">逾期任务</button>
          <button class="tab-btn" data-tview="history">🏁 历史任务</button>
        </div>
        <button class="btn btn-primary btn-sm" id="task-create-btn">+ 新建任务</button>
      </div>
    </div>
    <div class="task-filter-bar" id="task-filter-bar" role="search" aria-label="任务筛选与排序">
      <input id="task-q-filter" type="search" class="input task-filter-search" placeholder="搜索任务标题或描述…" aria-label="搜索任务" />
      <select id="task-status-filter" class="select select-sm task-filter-select" aria-label="按任务状态筛选">
        <option value="">全部状态</option>
        <option value="todo">待办</option>
        <option value="doing">进行中</option>
        <option value="done">已完成</option>
        <option value="cancelled">已取消</option>
      </select>
      <select id="task-prio-filter" class="select select-sm task-filter-select" aria-label="按优先级筛选">
        <option value="">全部优先级</option>
        <option value="P0">P0</option>
        <option value="P1">P1</option>
        <option value="P2">P2</option>
        <option value="P3">P3</option>
      </select>
      <select data-project-filter id="task-proj-filter" class="select select-sm task-filter-select" aria-label="按项目筛选">
        <option value="">全部项目</option>
        ${store.projects.map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join("")}
      </select>
      <span style="display:inline-flex;align-items:center;gap:6px;font-size:12px;color:var(--color-text-secondary)">
        <span>截止</span>
        <input id="task-due-after" type="date" class="input task-filter-date" aria-label="截止日期起" />
        <span>至</span>
        <input id="task-due-before" type="date" class="input task-filter-date" aria-label="截止日期止" />
      </span>
      <select id="task-sort-filter" class="select select-sm task-filter-select" aria-label="任务排序方式">
        <option value="priority">排序：优先级优先</option>
        <option value="due_date">排序：截止时间 ↑</option>
        <option value="-due_date">排序：截止时间 ↓</option>
        <option value="-created_at">排序：最新创建</option>
        <option value="created_at">排序：最早创建</option>
        <option value="-completed_at">排序：最近完成</option>
      </select>
      <span style="margin-left:auto;display:inline-flex;align-items:center;gap:8px">
        <span id="task-filter-count" style="font-size:12px;color:var(--color-text-muted);white-space:nowrap">加载中…</span>
        <button type="button" id="task-filter-reset" class="btn btn-sm" disabled>↺ 清空筛选</button>
      </span>
    </div>
    <div id="task-history-banner" class="card hidden" style="margin-bottom:10px;padding:8px 12px;font-size:12px;color:var(--color-text-secondary)">
      <strong>全部已完成任务</strong> · 默认按完成时间倒序，包含提前完成和无截止日期的任务。
      设置截止日期范围后，只显示范围内有截止日期的任务。
    </div>
    <div id="tasks-view-body">${skeletonLines(4)}</div>
    <div id="tasks-pagination"></div>
  `;

  function openTaskModal(existing = null) {
    openModal({
      title: existing ? "编辑任务" : "新建任务",
      bodyHtml: `
        <div class="form-group">
          <label class="form-label">任务标题 *</label>
          <input id="tm-title" class="input" value="${escapeHtml(existing?.title || "")}" placeholder="要完成什么任务？" />
        </div>
        <div class="form-group">
          <label class="form-label">简要描述</label>
          <textarea id="tm-desc" class="textarea" rows="3">${escapeHtml(existing?.description || "")}</textarea>
        </div>
        <div class="grid-2">
          <div class="form-group">
            <label class="form-label">优先级</label>
            <select id="tm-prio" class="select">
              ${["P0", "P1", "P2", "P3"].map((p) => `<option value="${p}" ${(existing?.priority || "P2") === p ? "selected" : ""}>${p}</option>`).join("")}
            </select>
          </div>
          <div class="form-group">
            <label class="form-label">截止日期</label>
            <input id="tm-due" type="date" class="input" value="${escapeHtml(existing?.due_date || "")}" />
          </div>
        </div>
        <div class="grid-2">
          <div class="form-group">
            <label class="form-label">所属项目</label>
            <select data-project-filter id="tm-proj" class="select">
              <option value="">无</option>
              ${store.projects.map((p) => `<option value="${p.id}" ${existing?.project_id === p.id ? "selected" : ""}>${escapeHtml(p.name)}</option>`).join("")}
            </select>
          </div>
          <div class="form-group">
            <label class="form-label">状态</label>
            <select id="tm-status" class="select">
              ${Object.entries(STATUS_LABELS).map(([k, v]) => `<option value="${k}" ${(existing?.status || "todo") === k ? "selected" : ""}>${v}</option>`).join("")}
            </select>
          </div>
        </div>
        ${
          existing
            ? `<div style="margin-top:8px;padding-top:10px;border-top:1px solid var(--color-border)">
                 <span id="tm-origin"></span>
                 <strong style="font-size:12px">关联工作记录</strong>
                 <div id="tm-rel-records" style="margin-top:6px;font-size:12px;color:var(--color-text-muted)">加载中…</div>
               </div>
               <div id="tm-related"></div>
               <div id="tm-plugin-actions" style="display:flex;gap:6px;flex-wrap:wrap;margin-top:10px"></div>`
            : ""
        }
      `,
      footerHtml: `
        ${existing ? `<button class="btn btn-danger" id="tm-del">删除</button>` : ""}
        <button class="btn btn-primary" id="tm-save">保存</button>
      `,
      onMount: (box, close) => {
        if (!existing) defaultProject(box.querySelector("#tm-proj"), filterProject);
        if (existing) {
          const project = box.querySelector("#tm-proj");
          if (existing.project_id && !project.value) {
            project.add(new Option(existing.project_name || existing.project_id, existing.project_id, true, true));
          }
          bindRelated(box.querySelector("#tm-related"), "task", existing.id);
          mountEntityActions(box.querySelector("#tm-plugin-actions"), "task", existing);
          api
            .get(`/tasks/${existing.id}`)
            .then((det) => {
              mountEntityActions(box.querySelector("#tm-plugin-actions"), "task", det || existing);
              const relBox = box.querySelector("#tm-rel-records");
              if (!relBox) return;
              const origin = box.querySelector("#tm-origin");
              origin.innerHTML = sourceRecordLink(det);
              origin.onclick = close;
              const recs = det.related_records || [];
              relBox.innerHTML = recs.length
                ? recs
                    .map(
                      (r) =>
                        `<a href="#/notes/${r.id}" class="tag-pill" style="margin:2px 4px 2px 0;color:var(--color-primary)" data-close-modal="1">${escapeHtml(r.title || r.record_date)} (${r.record_date})</a>`
                    )
                    .join("")
                : "暂无关联工作记录";
              relBox.querySelectorAll("[data-close-modal]").forEach((a) => {
                a.onclick = () => close();
              });
            })
            .catch(() => {});
        }
        box.querySelector("#tm-save").onclick = async () => {
          const payload = {
            title: box.querySelector("#tm-title").value.trim(),
            description: box.querySelector("#tm-desc").value,
            priority: box.querySelector("#tm-prio").value,
            due_date: box.querySelector("#tm-due").value || null,
            project_id: box.querySelector("#tm-proj").value || null,
            status: box.querySelector("#tm-status").value,
          };
          if (!payload.title) {
            showToast("请填写任务标题", "warning");
            return;
          }
          try {
            if (existing) await api.put(`/tasks/${existing.id}`, payload);
            else await api.post("/tasks", payload);
            close();
            await refreshLookups();
            showToast("任务已保存", "success");
            loadTasks();
          } catch (err) {
            showToast(err.message, "error");
          }
        };
        box.querySelector("#tm-del")?.addEventListener("click", async () => {
          const ok = await confirmDialog({
            title: "删除任务",
            message: "任务将移入回收站。",
            confirmText: "移入回收站",
          });
          if (!ok) return;
          await api.del(`/tasks/${existing.id}`);
          close();
          await refreshLookups();
          showToast("任务已移入回收站", "success");
          loadTasks();
        });
      },
    });
  }

  syncProjectOptions(container.querySelector("#task-proj-filter"), store.projects, filterProject);
  const statusFilterEl = container.querySelector("#task-status-filter");
  const countEl = container.querySelector("#task-filter-count");
  const resetBtnEl = container.querySelector("#task-filter-reset");
  const historyBannerEl = container.querySelector("#task-history-banner");

  function hasActiveTaskFilters() {
    const defaultSort = currentView === "history" ? "-completed_at" : "priority";
    return Boolean(
      filterProject ||
        filterPriority ||
        (currentView !== "history" && filterStatus) ||
        filterDueAfter ||
        filterDueBefore ||
        filterQ ||
        sortBy !== defaultSort
    );
  }

  function syncTaskFilterControls() {
    if (statusFilterEl) {
      const fixedStatusView = currentView === "history" || currentView === "overdue";
      statusFilterEl.disabled = fixedStatusView;
      statusFilterEl.value = currentView === "history" ? "done" : filterStatus;
      statusFilterEl.title = fixedStatusView
        ? currentView === "history"
          ? "历史任务视图固定仅显示已完成任务"
          : "逾期视图仅统计待办/进行中任务"
        : "";
    }
    if (historyBannerEl) {
      historyBannerEl.classList.toggle("hidden", currentView !== "history");
    }
    if (resetBtnEl) {
      resetBtnEl.disabled = !hasActiveTaskFilters();
    }
  }

  let loadSeq = 0;

  async function loadTasks() {
    const mySeq = ++loadSeq;
    const body = container.querySelector("#tasks-view-body");
    const pagEl = container.querySelector("#tasks-pagination");
    pagEl.innerHTML = "";
    syncTaskFilterControls();
    try {
      let items = [];
      let total = 0;
      const commonQs = new URLSearchParams();
      if (filterProject) commonQs.set("project_id", filterProject);
      if (filterPriority) commonQs.set("priority", filterPriority);
      if (filterStatus && currentView !== "history" && currentView !== "overdue") {
        commonQs.set("status", filterStatus);
      }
      if (filterDueAfter) commonQs.set("due_after", filterDueAfter);
      if (filterDueBefore) commonQs.set("due_before", filterDueBefore);
      if (filterQ) commonQs.set("q", filterQ);

      if (currentView === "today") {
        if (sortBy && sortBy !== "priority") commonQs.set("sort", sortBy);
        const res = await api.get(`/tasks/today?${commonQs.toString()}`);
        items = res.items;
        total = res.total;
      } else if (currentView === "overdue") {
        if (sortBy && sortBy !== "priority") commonQs.set("sort", sortBy);
        const res = await api.get(`/tasks/overdue?${commonQs.toString()}`);
        items = res.items;
        total = res.total;
      } else if (currentView === "history") {
        commonQs.set("page", String(page));
        commonQs.set("page_size", String(pageSize));
        commonQs.set("sort", sortBy || "-completed_at");
        const res = await api.get(`/tasks/history?${commonQs.toString()}`);
        items = res.items;
        total = res.total;
      } else {
        commonQs.set("scope", "active");
        commonQs.set("page", String(page));
        commonQs.set("page_size", String(pageSize));
        commonQs.set("sort", sortBy || "priority");
        const res = await api.get(`/tasks?${commonQs.toString()}`);
        items = res.items;
        total = res.total;
      }

      if (mySeq !== loadSeq || !body.isConnected) return;
      if (["kanban", "list", "history"].includes(currentView)) {
        const lastPage = Math.max(1, Math.ceil(total / pageSize));
        if (page > lastPage) {
          page = lastPage;
          return loadTasks();
        }
        renderPagination(pagEl, {
          page, pageSize, total,
          onPageChange: (p) => { page = p; loadTasks(); },
        });
      }
      if (countEl) countEl.textContent = `共 ${total} 项`;

      if (!items.length) {
        const emptyText =
          currentView === "overdue"
            ? "太棒了，当前没有逾期任务！"
            : currentView === "history"
              ? "暂无符合条件的已完成任务"
              : "暂无匹配任务";
        body.innerHTML = emptyState("📋", emptyText);
        return;
      }

      if (currentView === "kanban") {
        const cols = ["todo", "doing", "done", "cancelled"];
        body.innerHTML = `
          <div class="kanban-board">
            ${cols
              .map((st) => {
                const colItems = items.filter((t) => t.status === st);
                return `
                  <div class="kanban-col" data-col-status="${st}">
                    <div class="kanban-col-header">
                      <span>${STATUS_LABELS[st]}</span>
                      <span class="badge">${colItems.length}</span>
                    </div>
                    ${colItems
                      .map(
                        (t) => `
                      <div class="task-card" draggable="true" data-task-id="${t.id}">
                        <div style="display:flex;justify-content:space-between;margin-bottom:4px">
                          <span class="badge badge-${t.priority.toLowerCase()}">${t.priority}</span>
                          ${t.overdue_days > 0 ? `<span class="badge badge-danger">逾期 ${t.overdue_days}天</span>` : ""}
                        </div>
                        <div style="font-weight:600;margin-bottom:4px">${escapeHtml(t.title)}</div>
                        <div style="font-size:12px;color:var(--color-text-secondary)">
                          ${escapeHtml(t.project_name || "")} ${t.due_date ? `· 截止 ${t.due_date}` : ""}
                        </div>
                      </div>`
                      )
                      .join("")}
                  </div>`;
              })
              .join("")}
          </div>
        `;

        let dragId = "";
        body.querySelectorAll(".task-card").forEach((card) => {
          card.addEventListener("dragstart", () => {
            dragId = card.dataset.taskId;
          });
          card.addEventListener("click", () => {
            const t = items.find((x) => x.id === card.dataset.taskId);
            if (t) openTaskModal(t);
          });
        });

        body.querySelectorAll(".kanban-col").forEach((col) => {
          col.addEventListener("dragover", (e) => e.preventDefault());
          col.addEventListener("drop", async () => {
            const newStatus = col.dataset.colStatus;
            if (!dragId || !newStatus) return;
            await api.patch(`/tasks/${dragId}/status`, { status: newStatus });
            showToast(`任务状态已更新为 ${STATUS_LABELS[newStatus]}`, "success");
            loadTasks();
          });
        });
      } else {
        const isHistory = currentView === "history";
        body.innerHTML = `
          <div class="card table-wrap">
            <table class="table">
              <thead>
                <tr>
                  <th>标题</th>
                  <th>状态</th>
                  <th>优先级</th>
                  <th>项目</th>
                  <th>截止日期</th>
                  ${isHistory ? "<th>完成时间</th>" : ""}
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                ${items
                  .map(
                    (t) => `
                  <tr data-task-row-id="${t.id}">
                    <td>
                      <strong>${escapeHtml(t.title)}</strong>
                      ${!isHistory && t.overdue_days > 0 ? `<span class="badge badge-danger">逾期 ${t.overdue_days}天</span>` : ""}
                    </td>
                    <td>
                      <select class="select select-sm" style="width:110px" data-status-sel="${t.id}">
                        ${Object.entries(STATUS_LABELS).map(([k, v]) => `<option value="${k}" ${t.status === k ? "selected" : ""}>${v}</option>`).join("")}
                      </select>
                    </td>
                    <td><span class="badge badge-${t.priority.toLowerCase()}">${t.priority}</span></td>
                    <td>${escapeHtml(t.project_name || "-")}</td>
                    <td>${escapeHtml(t.due_date || "-")}</td>
                    ${isHistory ? `<td style="font-size:12px;color:var(--color-text-secondary)">${escapeHtml(t.completed_at ? formatTimeShort(t.completed_at) : "-")}</td>` : ""}
                    <td style="white-space:nowrap">
                      ${isHistory ? `<button class="btn btn-sm" data-reopen-task="${t.id}" title="改为待办并移出历史任务">↺ 重新打开</button> ` : ""}
                      <button class="btn btn-sm" data-edit-task="${t.id}">编辑</button>
                    </td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        `;
        async function changeStatus(control, id, status) {
          const row = control.closest("tr");
          if (row.inert) return;
          row.inert = true;
          try {
            await api.patch(`/tasks/${id}/status`, { status });
            showToast(isHistory && status === "todo" ? "任务已重新打开" : "状态已更新", "success");
          } catch (err) {
            showToast(err.message || "更新状态失败，请核对任务", "error");
          } finally {
            row.inert = false;
            if (body.isConnected) await loadTasks();
          }
        }
        body.querySelectorAll("[data-status-sel]").forEach((sel) => {
          sel.onchange = () => changeStatus(sel, sel.dataset.statusSel, sel.value);
        });
        body.querySelectorAll("[data-reopen-task]").forEach((btn) => {
          btn.onclick = () => changeStatus(btn, btn.dataset.reopenTask, "todo");
        });
        body.querySelectorAll("[data-edit-task]").forEach((btn) => {
          btn.onclick = () => {
            const t = items.find((x) => x.id === btn.dataset.editTask);
            if (t) openTaskModal(t);
          };
        });
      }
    } catch (err) {
      if (mySeq !== loadSeq || !body.isConnected) return;
      body.innerHTML = `<div class="card">加载失败: ${escapeHtml(err.message)}</div>`;
    }
  }

  container.querySelector("#task-create-btn").onclick = () => openTaskModal();
  container.querySelector("#task-proj-filter").onchange = (e) => { filterProject = e.target.value; page = 1; loadTasks(); };
  container.querySelector("#task-prio-filter").onchange = (e) => { filterPriority = e.target.value; page = 1; loadTasks(); };
  container.querySelector("#task-status-filter").onchange = (e) => { filterStatus = e.target.value; page = 1; loadTasks(); };
  container.querySelector("#task-due-after").onchange = (e) => { filterDueAfter = e.target.value; page = 1; loadTasks(); };
  container.querySelector("#task-due-before").onchange = (e) => { filterDueBefore = e.target.value; page = 1; loadTasks(); };
  container.querySelector("#task-sort-filter").onchange = (e) => { sortBy = e.target.value || "priority"; page = 1; loadTasks(); };
  container.querySelector("#task-q-filter").addEventListener("input", debounce((e) => {
    filterQ = e.target.value.trim();
    page = 1;
    loadTasks();
  }, 300));
  container.querySelector("#task-q-filter").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      filterQ = e.target.value.trim();
      page = 1;
      loadTasks();
    }
  });
  container.querySelector("#task-filter-reset").onclick = () => {
    filterProject = "";
    filterPriority = "";
    filterStatus = "";
    filterDueAfter = "";
    filterDueBefore = "";
    filterQ = "";
    sortBy = currentView === "history" ? "-completed_at" : "priority";
    container.querySelector("#task-q-filter").value = "";
    container.querySelector("#task-proj-filter").value = "";
    container.querySelector("#task-prio-filter").value = "";
    container.querySelector("#task-status-filter").value = "";
    container.querySelector("#task-due-after").value = "";
    container.querySelector("#task-due-before").value = "";
    container.querySelector("#task-sort-filter").value = sortBy;
    page = 1;
    loadTasks();
  };
  container.querySelectorAll("[data-tview]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tview === currentView);
    btn.onclick = () => {
      const prevView = currentView;
      currentView = btn.dataset.tview;
      if (currentView === "history" && prevView !== "history") {
        nonHistorySort = sortBy;
        sortBy = "-completed_at";
      } else if (prevView === "history" && currentView !== "history") {
        sortBy = nonHistorySort;
      }
      container.querySelector("#task-sort-filter").value = sortBy;
      page = 1;
      container.querySelectorAll("[data-tview]").forEach((b) => b.classList.toggle("active", b === btn));
      loadTasks();
    };
  });

  await loadTasks();
  if (param) {
    try {
      const task = await api.get(`/tasks/${encodeURIComponent(param)}`);
      if (container.querySelector("#task-create-btn")) openTaskModal(task);
    } catch (err) {
      showToast(err.message || "任务不存在", "error");
    }
  }
}
