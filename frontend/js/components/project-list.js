import { api } from "../api.js";
import { escapeHtml as esc, formatTimeShort } from "../utils.js";
import { emptyState } from "./skeleton.js";

const labels = {active:"进行中", paused:"已暂停", completed:"已完成", archived:"已归档"};
const remaining = f => f.tasks + f.milestones + f.issues;

function card(p, selected) {
  const f = p.follow_up;
  return `<article class="card" data-proj-card="${esc(p.id)}" style="cursor:pointer;min-width:0;overflow-wrap:anywhere;${selected ? "border-color:var(--color-primary)" : ""}">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
      <button type="button" class="btn btn-sm" style="white-space:normal;text-align:left">${esc(p.name)}</button>
      <span class="badge badge-${esc(p.status)}">${esc(labels[p.status] || p.status)}</span>
    </div>
    <p style="font-size:13px;color:var(--color-text-secondary)">${esc(p.description || "暂无简介")}</p>
    <div style="display:flex;justify-content:space-between;font-size:13px;margin-bottom:5px">
      <span>任务 ${p.done_tasks}/${p.total_tasks} · 记录 ${p.total_records}</span><strong>${p.progress_percent}%</strong>
    </div>
    <div class="progress-bar"><div class="progress-fill" style="width:${p.progress_percent}%"></div></div>
    <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:12px;font-size:13px">
      ${f.overdue ? `<strong style="color:var(--color-danger)">逾期 ${f.overdue}</strong>` : ""}
      <span>七日内 ${f.upcoming}</span><span>待解决问题 ${f.issues}</span>
      <button type="button" class="btn btn-sm" style="margin-left:auto" data-review>结项检查 · ${remaining(f)}</button>
    </div>
    <small>项目更新 ${esc(formatTimeShort(p.updated_at))}</small>
  </article>`;
}

export function mountProjectList(root, selected, open) {
  const area = root.querySelector("#proj-list-area");
  const controls = document.createElement("div");
  controls.style.cssText = "display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px";
  controls.innerHTML = `
    <input class="input" type="search" style="flex:2 1 210px" aria-label="搜索项目" placeholder="搜索项目名称、目录标识或简介">
    <select class="select" id="proj-focus" aria-label="跟进范围" style="flex:1 1 140px">
      <option value="">全部跟进范围</option><option value="overdue">有逾期</option>
      <option value="upcoming">七日内到期</option><option value="issues">有未解决问题</option>
      <option value="clear">无待结事项</option>
    </select>
    <select class="select" id="proj-order" aria-label="排序" style="flex:1 1 130px">
      <option value="">最近更新</option><option value="urgent">逾期优先</option><option value="name">项目名称</option>
    </select>
    <button class="btn btn-sm" type="button">刷新列表</button>`;
  area.before(controls);
  const search = controls.querySelector("input"), focus = controls.querySelector("#proj-focus");
  const order = controls.querySelector("#proj-order"), status = root.querySelector("#proj-status-filter");
  let projects = null, generation = 0, level = "";
  const levels = {overdue:"有逾期",attention:"需关注",normal:"推进中",clear:"无待结"};
  const dashboard = document.createElement("section");
  dashboard.className = "card";
  dashboard.id = "project-dashboard";
  controls.before(dashboard);

  function summary(items) {
    const points = (items[0]?.dashboard?.history || []).map(({day},i) => {
      const total = key => items.reduce((n,p) => n + p.dashboard.history[i][key], 0);
      return {day,done:total("done"), reopened:total("reopened")};
    });
    const max = Math.max(1,...points.flatMap(p => [p.done,p.reopened]));
    dashboard.innerHTML = `<h3>项目驾驶舱 · ${items.length} 个项目</h3>
      <p>按下方筛选统计。优先标记逾期，其次是七日内到期或有未解决问题。点击健康度查看对应项目。</p>
      <div style="display:flex;flex-wrap:wrap;gap:8px">${Object.entries({"":"全部",...levels}).map(([key,label]) =>
        `<button class="btn btn-sm ${key === level ? "btn-primary" : ""}" aria-pressed="${key === level}" data-health="${key}">${label} · ${items.filter(p=>!key || p.dashboard.health === key).length}</button>`).join("")}</div>
      <p>近 14 天任务 · 完成 / 离开完成（次数）${items.some(p=>p.dashboard.limited) ? " · 部分项目仅含最近 500 次变化" : ""}</p>
      <div style="display:flex;gap:6px;overflow:auto">${points.map(p => `<div style="flex:1;min-width:50px;text-align:center;font-size:12px">
        <div>${p.done} / ${p.reopened}</div>
        <div style="height:50px;display:flex;align-items:end;justify-content:center;gap:2px">
          <span style="background:var(--color-success);width:12px;height:${100*p.done/max}%"></span>
          <span style="background:var(--color-warning);width:12px;height:${100*p.reopened/max}%"></span></div>
        ${esc(p.day.slice(5))}</div>`).join("")}</div>`;
    for (const btn of dashboard.querySelectorAll("[data-health]")) btn.onclick = () => {
      level = btn.dataset.health;
      render();
    };
  }

  function render() {
    if (!projects) return;
    const q = search.value.trim().toLowerCase();
    const visible = projects.filter(p =>
      (!status.value || p.status === status.value) &&
      (!q || [p.name,p.slug,p.description].some(s => s?.toLowerCase().includes(q))) &&
      (focus.value === "clear" ? !remaining(p.follow_up) : !focus.value || p.follow_up[focus.value]));
    summary(visible);
    const filtered = visible.filter(p => !level || p.dashboard.health === level);
    if (order.value === "urgent") filtered.sort((a,b) => b.follow_up.overdue - a.follow_up.overdue ||
      b.follow_up.upcoming - a.follow_up.upcoming);
    if (order.value === "name") filtered.sort((a,b) => a.name.localeCompare(b.name,"zh-CN"));
    const sum = field => filtered.reduce((n,p) => n + p.follow_up[field], 0);
    area.innerHTML = `<p role="status">当前 ${filtered.length} 个项目 · 逾期 ${sum("overdue")} 项 · 七日内到期 ${sum("upcoming")} 项 · 待解决问题 ${sum("issues")} 个</p>
      ${filtered.length ? `<div class="grid-2">${filtered.map(p => card(p,p.id === selected())).join("")}</div>`
        : emptyState("📁",projects.length ? "没有匹配的项目，请调整筛选" : "暂无项目")}`;
    for (const item of area.querySelectorAll("[data-proj-card]")) {
      item.onclick = async e => {
        await open(item.dataset.projCard, e.target.closest("[data-review]") ? "review" : "overview");
        render();
      };
    }
  }

  async function refresh() {
    const current = ++generation;
    try {
      const res = await api.get("/projects?include_follow_up=true");
      if (current !== generation) return;
      projects = res.items;
      render();
    } catch {
      if (current !== generation) return;
      projects = null;
      dashboard.replaceChildren();
      area.textContent = "无法加载项目跟进情况，请刷新列表重试。";
    }
  }
  search.oninput = render;
  focus.onchange = order.onchange = status.onchange = render;
  controls.querySelector("button").onclick = refresh;
  return refresh;
}
