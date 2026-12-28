import { api } from "../api.js";
import { openModal } from "../components/modal.js";
import { emptyState, skeletonLines } from "../components/skeleton.js";
import { showToast } from "../components/toast.js";
import {
  enablePointerDragSort,
  getRegisteredWidgets,
  mountDashboardWidgets,
} from "../plugin-loader.js";
import { escapeHtml, formatTimeShort, todayISO } from "../utils.js";

const CORE_DASHBOARD_MODULES = [
  {
    moduleId: "core:kpi",
    label: "今日核心指标卡",
    desc: "今日记录、完成任务、进行中/待办与 Inbox/逾期统计",
    badge: "核心 · 全宽",
    fullWidth: true,
  },
  {
    moduleId: "core:today_tasks",
    label: "今日待办与进行中",
    desc: "查看并一键勾选完成今日待办任务",
    badge: "核心",
  },
  {
    moduleId: "core:projects",
    label: "活跃项目进展",
    desc: "进行中项目的任务完成率与进度条",
    badge: "核心",
  },
  {
    moduleId: "core:recent_records",
    label: "最近工作记录",
    desc: "展示最新 8 条笔记、代码片段与日志",
    badge: "核心",
  },
  {
    moduleId: "core:heatmap",
    label: "记录活跃度热力图",
    desc: "支持切换近 90 天 / 365 天活跃分布",
    badge: "核心",
  },
];

function resolveDashboardCatalog(layout) {
  const widgetModules = getRegisteredWidgets().map((w) => ({
    moduleId: w.moduleId,
    label: w.title || "扩展组件",
    desc: `来自插件 ${w.pluginId} 的首页概览挂件`,
    badge: "插件挂件",
    isPlugin: true,
    defaultHidden: Boolean(w.defaultHidden),
  }));

  const allModules = [...CORE_DASHBOARD_MODULES, ...widgetModules];
  const byId = new Map(allModules.map((m) => [m.moduleId, m]));
  const savedOrder = Array.isArray(layout?.order) ? layout.order : [];
  const savedHidden = Array.isArray(layout?.hidden) ? layout.hidden : [];
  const configuredIds = new Set([...savedOrder, ...savedHidden]);
  const explicitHiddenSet = new Set(savedHidden);
  const hiddenSet = new Set();

  for (const m of allModules) {
    if (configuredIds.has(m.moduleId)) {
      if (explicitHiddenSet.has(m.moduleId)) hiddenSet.add(m.moduleId);
    } else if (m.defaultHidden) {
      hiddenSet.add(m.moduleId);
    }
  }

  const ordered = [];
  const seen = new Set();
  for (const id of savedOrder) {
    const mod = byId.get(id);
    if (mod && !seen.has(id)) {
      seen.add(id);
      ordered.push(mod);
    }
  }
  for (const mod of allModules) {
    if (!seen.has(mod.moduleId)) {
      seen.add(mod.moduleId);
      ordered.push(mod);
    }
  }
  return { ordered, hiddenSet };
}

function renderCoreModuleHtml(moduleId, { today, stats, recent, projects, heatmapDays }) {
  const s = today.summary;
  const maxCount = Math.max(1, ...stats.heatmap.map((h) => h.count));

  if (moduleId === "core:kpi") {
    return `
      <div class="grid-4 dash-module-full" data-dash-module="core:kpi">
        <div class="stat-card">
          <div class="stat-label">今日记录</div>
          <div class="stat-value">${s.today_records}</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">今日完成任务</div>
          <div class="stat-value" style="color:var(--color-success)">${s.completed_tasks_today}</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">进行中 / 待办</div>
          <div class="stat-value">${s.doing_tasks} / ${s.todo_tasks}</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">未整理 Inbox / 逾期</div>
          <div class="stat-value" style="color:${s.overdue_tasks > 0 ? "var(--color-danger)" : "inherit"}">
            ${s.inbox_count} / ${s.overdue_tasks}
          </div>
        </div>
      </div>`;
  }

  if (moduleId === "core:today_tasks") {
    const done = today.today_tasks.filter(t => t.status === "done").length;
    const total = today.today_tasks.length;
    return `
      <div class="card" data-dash-module="core:today_tasks">
        <h3 class="card-title">今日待办与进行中 <a href="#/tasks" style="font-size:12px;color:var(--color-primary)">全部任务 →</a></h3>
        <div data-focus-progress>今日清单已完成 ${done} / ${total} · 剩余 ${total - done} · 逾期 ${s.overdue_tasks}</div>
        <progress style="width:100%" aria-label="今日清单完成进度" max="${total || 1}" value="${done}"></progress>
        ${
          today.today_tasks.length
            ? today.today_tasks
                .map(
                  (t) => `
                <div style="display:flex;align-items:center;justify-content:space-between;padding:8px 0;border-bottom:1px solid var(--color-border)">
                  <label style="display:flex;align-items:center;gap:8px;cursor:pointer">
                    <input type="checkbox" data-task-done="${t.id}" ${t.status === "done" ? "checked" : ""} />
                    <span class="badge badge-${t.priority.toLowerCase()}">${t.priority}</span>
                    <span style="${t.status === "done" ? "text-decoration:line-through;color:var(--color-text-muted)" : ""}">${escapeHtml(t.title)}</span>
                  </label>
                  <a href="#/tasks/${encodeURIComponent(t.id)}" style="flex-shrink:0;color:var(--color-${t.focus === 'overdue' ? 'danger' : 'primary'})">
                    ${({overdue:"已逾期",due:"今日到期",doing:"进行中",done:"已完成"})[t.focus]} ${escapeHtml(t.due_date || "")} →</a>
                  <span style="font-size:12px;color:var(--color-text-muted)">${escapeHtml(t.project_name || "")}</span>
                </div>`
                )
                .join("")
            : `<div style="color:var(--color-text-muted);padding:16px 0">暂无今日待办任务</div>`
        }
      </div>`;
  }

  if (moduleId === "core:projects") {
    return `
      <div class="card" data-dash-module="core:projects">
        <h3 class="card-title">活跃项目进展 <a href="#/projects" style="font-size:12px;color:var(--color-primary)">项目管理 →</a></h3>
        ${
          projects.items.length
            ? projects.items
                .map(
                  (p) => `
                <a href="#/projects/${p.id}" style="display:block;padding:8px 0;border-bottom:1px solid var(--color-border)">
                  <div style="display:flex;justify-content:space-between;margin-bottom:4px">
                    <strong>${escapeHtml(p.name)}</strong>
                    <small>项目更新 ${escapeHtml(formatTimeShort(p.updated_at))}</small>
                    <span style="font-size:12px;color:var(--color-text-secondary)">${p.done_tasks}/${p.total_tasks} (${p.progress_percent}%)</span>
                  </div>
                  <div class="progress-bar"><div class="progress-fill" style="width:${p.progress_percent}%"></div></div>
                </a>`
                )
                .join("")
            : `<div style="color:var(--color-text-muted);padding:16px 0">暂无活跃项目</div>`
        }
      </div>`;
  }

  if (moduleId === "core:recent_records") {
    return `
      <div class="card" data-dash-module="core:recent_records">
        <h3 class="card-title">最近工作记录 <a href="#/notes" style="font-size:12px;color:var(--color-primary)">进入记录 →</a></h3>
        ${
          recent.items.length
            ? recent.items
                .map(
                  (r) => `
                <a href="#/notes/${r.id}" style="display:block;padding:8px 0;border-bottom:1px solid var(--color-border)">
                  <div style="display:flex;justify-content:space-between">
                    <strong>${escapeHtml(r.title || r.excerpt || "无标题记录")}</strong>
                    <span style="font-size:12px;color:var(--color-text-muted)">${escapeHtml(formatTimeShort(r.created_at))}</span>
                  </div>
                  <div style="font-size:12px;color:var(--color-text-secondary);margin-top:2px">
                    ${r.project_name ? `[${escapeHtml(r.project_name)}] ` : ""}
                    ${(r.tags || []).map((tg) => `#${escapeHtml(tg)}`).join(" ")}
                  </div>
                </a>`
                )
                .join("")
            : emptyState("📝", "还没有工作记录，点击上方「+ 新建记录」开始吧")
        }
      </div>`;
  }

  if (moduleId === "core:heatmap") {
    return `
      <div class="card" data-dash-module="core:heatmap">
        <h3 class="card-title">
          <span>近 ${heatmapDays} 天记录热力图</span>
          <div style="display:flex;gap:4px">
            <button class="btn btn-sm ${heatmapDays === 90 ? "btn-primary" : ""}" id="hm-90">90天</button>
            <button class="btn btn-sm ${heatmapDays === 365 ? "btn-primary" : ""}" id="hm-365">365天</button>
          </div>
        </h3>
        <div class="heatmap-grid">
          ${stats.heatmap
            .map((h) => {
              let lvl = "";
              if (h.count > 0) {
                const ratio = h.count / maxCount;
                lvl = ratio > 0.75 ? "l4" : ratio > 0.5 ? "l3" : ratio > 0.25 ? "l2" : "l1";
              }
              return `<div class="heatmap-cell ${lvl}" title="${h.date}: ${h.count} 条"></div>`;
            })
            .join("")}
        </div>
      </div>`;
  }

  return "";
}

function openCustomizeModulesModal(layout, onSaved) {
  const { ordered, hiddenSet } = resolveDashboardCatalog(layout);
  const rowsHtml = ordered
    .map(
      (mod, idx) => `
      <div class="dash-customize-row" data-mod-id="${escapeHtml(mod.moduleId)}">
        <div style="display:flex;align-items:center;gap:10px;min-width:0;flex:1">
          <span class="plugin-drag-handle" title="按住鼠标上下拖拽排序" aria-label="拖拽排序">⋮⋮</span>
          <input type="checkbox" class="dc-mod-visible" data-mod-check="${escapeHtml(mod.moduleId)}" ${!hiddenSet.has(mod.moduleId) ? "checked" : ""} />
          <div style="min-width:0;flex:1">
            <div style="font-weight:600;font-size:13px;display:flex;align-items:center;gap:6px;flex-wrap:wrap">
              <span>${escapeHtml(mod.label)}</span>
              <span class="badge ${mod.isPlugin ? "badge-primary" : ""}">${escapeHtml(mod.badge)}</span>
            </div>
            <div style="font-size:12px;color:var(--color-text-muted)">${escapeHtml(mod.desc || "")}</div>
          </div>
        </div>
        <div style="display:flex;gap:4px;flex-shrink:0">
          <button type="button" class="btn btn-sm btn-ghost" data-dc-move="up" title="上移"${idx === 0 ? " disabled" : ""}>↑</button>
          <button type="button" class="btn btn-sm btn-ghost" data-dc-move="down" title="下移"${idx === ordered.length - 1 ? " disabled" : ""}>↓</button>
        </div>
      </div>`
    )
    .join("");

  const visibleCount = ordered.filter((m) => !hiddenSet.has(m.moduleId)).length;
  openModal({
    title: "🧩 自定义首页概览模块",
    bodyHtml: `
      <div id="dash-customize-modal">
        <p style="margin:0 0 10px;font-size:12px;color:var(--color-text-secondary)">
          已选择展示 <strong>${visibleCount}</strong> / ${ordered.length} 个模块（涵盖全部核心模块与已启用插件挂件）。勾选控制显示，按住 <code>⋮⋮</code> 鼠标上下拖拽或使用 <code>↑ / ↓</code> 调整顺序。
        </p>
        <div id="dash-customize-list" class="dash-customize-list">${rowsHtml}</div>
      </div>
    `,
    footerHtml: `
      <button class="btn" id="dc-reset">↺ 恢复默认</button>
      <div style="flex:1"></div>
      <button class="btn" id="dc-cancel">取消</button>
      <button class="btn btn-primary" id="dc-save">保存并应用</button>
    `,
    onMount: (box, close) => {
      const listEl = box.querySelector("#dash-customize-list");
      const syncArrows = () => {
        const rows = Array.from(listEl.querySelectorAll(".dash-customize-row"));
        rows.forEach((r, idx) => {
          const u = r.querySelector('[data-dc-move="up"]');
          const d = r.querySelector('[data-dc-move="down"]');
          if (u) u.disabled = idx === 0;
          if (d) d.disabled = idx === rows.length - 1;
        });
      };

      enablePointerDragSort({
        container: listEl,
        itemSelector: ".dash-customize-row",
        idAttr: "modId",
        handleSelector: ".plugin-drag-handle",
        ignoreSelector: "button, input, label, code",
        draggingClass: "is-dragging",
        scrollContainer: box.querySelector(".modal-body"),
        onOrderChange: syncArrows,
      });

      listEl.querySelectorAll("[data-dc-move]").forEach((btn) => {
        btn.onclick = () => {
          const row = btn.closest(".dash-customize-row");
          if (!row) return;
          if (btn.dataset.dcMove === "up" && row.previousElementSibling) {
            listEl.insertBefore(row, row.previousElementSibling);
          } else if (btn.dataset.dcMove === "down" && row.nextElementSibling) {
            listEl.insertBefore(row.nextElementSibling, row);
          }
          syncArrows();
        };
      });

      box.querySelector("#dc-cancel").onclick = close;
      box.querySelector("#dc-reset").onclick = async () => {
        try {
          await api.del("/dashboard/layout");
          close();
          showToast("已恢复默认概览模块", "success");
          onSaved?.();
        } catch (err) {
          showToast(err.message || "重置失败", "error");
        }
      };

      box.querySelector("#dc-save").onclick = async () => {
        const rows = Array.from(listEl.querySelectorAll(".dash-customize-row"));
        const order = rows.map((r) => r.dataset.modId).filter(Boolean);
        const hidden = rows
          .filter((r) => !r.querySelector(".dc-mod-visible")?.checked)
          .map((r) => r.dataset.modId)
          .filter(Boolean);
        try {
          await api.put("/dashboard/layout", { order, hidden });
          close();
          showToast("首页概览模块配置已保存", "success");
          onSaved?.();
        } catch (err) {
          showToast(err.message || "保存失败", "error");
        }
      };
    },
  });
}

let activeDashboardRefreshHandler = null;

export async function renderDashboard(container, state = { heatmapDays: 90 }) {
  let heatmapDays = state.heatmapDays || 90;
  container.innerHTML = skeletonLines(6);
  try {
    const [today, stats, recent, projects, layoutRes] = await Promise.all([
      api.get("/dashboard/today"),
      api.get(`/dashboard/stats?days=${heatmapDays}`),
      api.get("/dashboard/recent?limit=8"),
      api.get("/dashboard/projects"),
      api.get("/dashboard/layout").catch(() => ({ order: [], hidden: [] })),
    ]);

    const { ordered, hiddenSet } = resolveDashboardCatalog(layoutRes);
    const visibleModules = ordered.filter((m) => !hiddenSet.has(m.moduleId));

    const modulesHtml = visibleModules.length
      ? visibleModules
          .map((mod) => {
            if (mod.isPlugin) {
              return `
                <div class="card dash-plugin-card" data-dash-module="${escapeHtml(mod.moduleId)}" data-plugin-slot="${escapeHtml(mod.moduleId)}">
                  <h3 class="card-title">${escapeHtml(mod.label)}</h3>
                  <div class="plugin-widget-body"></div>
                </div>`;
            }
            return renderCoreModuleHtml(mod.moduleId, {
              today,
              stats,
              recent,
              projects,
              heatmapDays,
            });
          })
          .join("")
      : `<div class="card dash-module-full" style="text-align:center;padding:32px;color:var(--color-text-muted)">
          <p style="margin:0 0 12px">当前未选择展示任何概览模块。</p>
          <button class="btn btn-primary btn-sm" id="dash-empty-customize">🧩 选择要概览的模块</button>
        </div>`;

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">今日概览 · ${escapeHtml(today.date)}</h1>
          <span style="color:var(--color-text-secondary);font-size:13px">
            本周记录 ${stats.week_records} 条 · 活跃项目 ${stats.active_projects} 个 · 未关闭问题 ${today.open_problems_count} 个
          </span>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button class="btn btn-primary btn-sm" id="dash-new-rec">+ 新建记录</button>
          <button class="btn btn-sm" id="dash-new-task">✅ 新建任务</button>
          <button class="btn btn-sm" id="dash-new-prob">🎯 新建问题</button>
          <button class="btn btn-sm" id="dash-gen-daily">📊 生成今日日报</button>
          <button class="btn btn-sm" id="dash-focus-search">🔍 搜索</button>
          <button class="btn btn-sm" id="dash-customize-btn" title="自定义首页显示模块与排列顺序">🧩 自定义模块</button>
        </div>
      </div>

      ${today.inspection?.alerts?.length ? `<p role="alert" class="card" style="color:var(--color-danger)">
        最近巡检 · ${escapeHtml(today.inspection.time || "")} · ${escapeHtml(today.inspection.alerts.join(" · "))}
        <a href="#/settings?module=backup">查看系统配置</a></p>` : ""}
      <div id="dash-modules-grid" class="dash-modules-grid">
        ${modulesHtml}
      </div>
      <div id="dash-plugin-widgets" class="hidden"></div>
    `;

    mountDashboardWidgets(container.querySelector("#dash-modules-grid"), { slotMode: true });

    const openCustom = () =>
      openCustomizeModulesModal(layoutRes, () => renderDashboard(container, { heatmapDays }));
    container.querySelector("#dash-customize-btn").onclick = openCustom;
    container.querySelector("#dash-empty-customize")?.addEventListener("click", openCustom);

    container.querySelector("#dash-new-rec").onclick = async () =>
      (await import("../app.js")).openQuickRecordModal(() => renderDashboard(container, { heatmapDays }));
    container.querySelector("#dash-new-task").onclick = async () =>
      (await import("../app.js")).openQuickTaskModal(() => renderDashboard(container, { heatmapDays }));
    container.querySelector("#dash-new-prob").onclick = async () =>
      (await import("../app.js")).openQuickProblemModal(() => renderDashboard(container, { heatmapDays }));
    container.querySelector("#dash-focus-search").onclick = () =>
      document.getElementById("global-search-input")?.focus();

    container.querySelector("#hm-90")?.addEventListener("click", () =>
      renderDashboard(container, { heatmapDays: 90 })
    );
    container.querySelector("#hm-365")?.addEventListener("click", () =>
      renderDashboard(container, { heatmapDays: 365 })
    );

    container.querySelector("#dash-gen-daily").onclick = async () => {
      try {
        await api.post("/reports/daily/generate", { date: todayISO(), force_new_version: false });
        showToast("今日日报已生成", "success");
        window.location.hash = "#/reports";
      } catch (err) {
        showToast(err.message, "error");
      }
    };

    container.querySelectorAll("[data-task-done]").forEach((cb) => {
      cb.onchange = async () => {
        const tid = cb.dataset.taskDone;
        if (cb.disabled) return;
        cb.disabled = true;
        const newStatus = cb.checked ? "done" : "todo";
        try {
          await api.patch(`/tasks/${tid}/status`, { status: newStatus });
          showToast(newStatus === "done" ? "任务已完成，已纳入日报素材" : "任务恢复待办", "success");
          if (cb.isConnected) renderDashboard(container, { heatmapDays });
        } catch (err) {
          cb.checked = newStatus !== "done";
          cb.disabled = false;
          showToast(err.message, "error");
        }
      };
    });

    if (activeDashboardRefreshHandler) {
      window.removeEventListener("worklog:dashboard-refresh", activeDashboardRefreshHandler);
      activeDashboardRefreshHandler = null;
    }
    activeDashboardRefreshHandler = () => {
      const grid = container.querySelector("#dash-modules-grid");
      if (!grid || !grid.isConnected) {
        window.removeEventListener("worklog:dashboard-refresh", activeDashboardRefreshHandler);
        activeDashboardRefreshHandler = null;
        return;
      }
      renderDashboard(container, { heatmapDays });
    };
    window.addEventListener("worklog:dashboard-refresh", activeDashboardRefreshHandler);
  } catch (err) {
    container.innerHTML = `<div class="card">加载失败: ${escapeHtml(err.message)}</div>`;
  }
}
