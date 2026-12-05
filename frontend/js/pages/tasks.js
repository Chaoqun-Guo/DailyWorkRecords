import { api } from "../api.js";
import { confirmDialog, openModal } from "../components/modal.js";
import { renderPagination } from "../components/pagination.js";
import { emptyState, skeletonLines } from "../components/skeleton.js";
import { showToast } from "../components/toast.js";
import { refreshLookups, store } from "../state.js";
import { debounce, escapeHtml } from "../utils.js";

const STATUS_LABELS = {
  todo: "待办",
  doing: "进行中",
  done: "已完成",
  cancelled: "已取消",
};

export async function renderTasks(container) {
  let currentView = "kanban"; // kanban | list | today | overdue
  let filterProject = "";
  let filterPriority = "";
  let filterQ = "";
  let page = 1;
  const pageSize = 50;

  container.innerHTML = `
    <div class="page-header">
      <h1 class="page-title">任务管理</h1>
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
        <input id="task-q-filter" class="input" style="width:150px" placeholder="搜索任务…" />
        <select id="task-prio-filter" class="select" style="width:110px">
          <option value="">全部优先级</option>
          <option value="P0">P0</option>
          <option value="P1">P1</option>
          <option value="P2">P2</option>
          <option value="P3">P3</option>
        </select>
        <select id="task-proj-filter" class="select" style="width:140px">
          <option value="">全部项目</option>
          ${store.projects.map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join("")}
        </select>
        <div class="tabs" style="margin:0;border:none">
          <button class="tab-btn active" data-tview="kanban">看板</button>
          <button class="tab-btn" data-tview="list">列表</button>
          <button class="tab-btn" data-tview="today">今日待办</button>
          <button class="tab-btn" data-tview="overdue">逾期任务</button>
        </div>
        <button class="btn btn-primary btn-sm" id="task-create-btn">+ 新建任务</button>
      </div>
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
            <select id="tm-proj" class="select">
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
                 <strong style="font-size:12px">关联工作记录</strong>
                 <div id="tm-rel-records" style="margin-top:6px;font-size:12px;color:var(--color-text-muted)">加载中…</div>
               </div>`
            : ""
        }
      `,
      footerHtml: `
        ${existing ? `<button class="btn btn-danger" id="tm-del">删除</button>` : ""}
        <button class="btn btn-primary" id="tm-save">保存</button>
      `,
      onMount: (box, close) => {
        if (existing) {
          api
            .get(`/tasks/${existing.id}`)
            .then((det) => {
              const relBox = box.querySelector("#tm-rel-records");
              if (!relBox) return;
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

  async function loadTasks() {
    const body = container.querySelector("#tasks-view-body");
    const pagEl = container.querySelector("#tasks-pagination");
    pagEl.innerHTML = "";
    try {
      let items = [];
      let total = 0;
      if (currentView === "today") {
        const res = await api.get("/tasks/today");
        items = res.items;
        total = res.total;
      } else if (currentView === "overdue") {
        const res = await api.get("/tasks/overdue");
        items = res.items;
        total = res.total;
      } else {
        const qs = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
        if (filterProject) qs.set("project_id", filterProject);
        if (filterPriority) qs.set("priority", filterPriority);
        if (filterQ) qs.set("q", filterQ);
        const res = await api.get(`/tasks?${qs.toString()}`);
        items = res.items;
        total = res.total;
        if (currentView === "list") {
          renderPagination(pagEl, {
            page,
            pageSize,
            total,
            onPageChange: (p) => { page = p; loadTasks(); },
          });
        }
      }

      if (!items.length) {
        body.innerHTML = emptyState("📋", currentView === "overdue" ? "太棒了，当前没有逾期任务！" : "暂无匹配任务");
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
        body.innerHTML = `
          <div class="card table-wrap">
            <table class="table">
              <thead>
                <tr><th>标题</th><th>状态</th><th>优先级</th><th>项目</th><th>截止日期</th><th>操作</th></tr>
              </thead>
              <tbody>
                ${items
                  .map(
                    (t) => `
                  <tr>
                    <td>
                      <strong>${escapeHtml(t.title)}</strong>
                      ${t.overdue_days > 0 ? `<span class="badge badge-danger">逾期 ${t.overdue_days}天</span>` : ""}
                    </td>
                    <td>
                      <select class="select" style="width:110px" data-status-sel="${t.id}">
                        ${Object.entries(STATUS_LABELS).map(([k, v]) => `<option value="${k}" ${t.status === k ? "selected" : ""}>${v}</option>`).join("")}
                      </select>
                    </td>
                    <td><span class="badge badge-${t.priority.toLowerCase()}">${t.priority}</span></td>
                    <td>${escapeHtml(t.project_name || "-")}</td>
                    <td>${escapeHtml(t.due_date || "-")}</td>
                    <td><button class="btn btn-sm" data-edit-task="${t.id}">编辑</button></td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        `;
        body.querySelectorAll("[data-status-sel]").forEach((sel) => {
          sel.onchange = async () => {
            await api.patch(`/tasks/${sel.dataset.statusSel}/status`, { status: sel.value });
            showToast("状态已更新", "success");
            loadTasks();
          };
        });
        body.querySelectorAll("[data-edit-task]").forEach((btn) => {
          btn.onclick = () => {
            const t = items.find((x) => x.id === btn.dataset.editTask);
            if (t) openTaskModal(t);
          };
        });
      }
    } catch (err) {
      body.innerHTML = `<div class="card">加载失败: ${escapeHtml(err.message)}</div>`;
    }
  }

  container.querySelector("#task-create-btn").onclick = () => openTaskModal();
  container.querySelector("#task-proj-filter").onchange = (e) => { filterProject = e.target.value; page = 1; loadTasks(); };
  container.querySelector("#task-prio-filter").onchange = (e) => { filterPriority = e.target.value; page = 1; loadTasks(); };
  container.querySelector("#task-q-filter").addEventListener("input", debounce((e) => {
    filterQ = e.target.value.trim();
    page = 1;
    loadTasks();
  }, 300));
  container.querySelectorAll("[data-tview]").forEach((btn) => {
    btn.onclick = () => {
      currentView = btn.dataset.tview;
      container.querySelectorAll("[data-tview]").forEach((b) => b.classList.toggle("active", b === btn));
      loadTasks();
    };
  });

  await loadTasks();
}
