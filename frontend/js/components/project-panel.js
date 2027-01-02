import { api } from "../api.js";
import { getRegisteredRoutes } from "../plugin-loader.js";
import { escapeHtml as esc } from "../utils.js";
import { showToast } from "./toast.js";
import { confirmDialog, openModal } from "./modal.js";

const link = (page, id, label) => `<a href="#/${page}/${encodeURIComponent(id)}">${esc(label)}</a>`;
const rows = (items, empty) => items.length ? items.map(item => `<p style="overflow-wrap:anywhere">${item}</p>`).join("") : `<p>${empty}</p>`;

function form(title, bodyHtml, submit, reload) {
  openModal({ title, bodyHtml, footerHtml: '<button class="btn btn-primary" id="project-submit">保存</button>',
    onMount(box, close) {
      const button = box.querySelector("#project-submit");
      button.onclick = async () => {
        if (button.disabled) return;
        button.disabled = true;
        try {
          await submit(id => box.querySelector("#" + id).value.trim());
          close();
          showToast("保存成功", "success");
        } catch (error) {
          button.disabled = false;
          showToast(error.message, "error");
          return;
        }
        try { await reload(); } catch { showToast("已保存，请刷新列表", "warning"); }
      };
    },
  });
}

export function newProjectRecord(project, reload, tasks, problems) {
  const choices = items => '<option value="">不关联</option>' + items.map(item =>
    `<option value="${esc(item.id)}">${esc(item.title)} · ${esc(item.status)}</option>`).join("");
  form("新建项目记录", `<p>所属项目 · ${esc(project.name)}</p>
    <label>记录日期<input type="date" class="input" id="record-day" value="${esc(project.today)}"></label>
    <label>标题<input class="input" id="record-title"></label>
    <div class="grid-2">
      <label>关联项目任务<select class="select" id="record-task">${choices(tasks)}</select></label>
      <label>关联项目问题<select class="select" id="record-problem">${choices(problems)}</select></label>
    </div>
    <label>正文<textarea class="textarea" id="record-body" rows="6"></textarea></label>`,
    value => {
      const title = value("record-title"), content = value("record-body"), day = value("record-day");
      if (!day || (!title && !content)) throw new Error("请选择日期并填写标题或正文");
      return api.post("/records", {title, content, record_date: day, project_id: project.id,
        task_id: value("record-task") || null, problem_id: value("record-problem") || null,
        type: "log", source: day < project.today ? "backfill" : "manual"});
    }, reload);
}

function renderReview(el, project, tasks, issues) {
  const pending = tasks.filter(t => ["todo", "doing"].includes(t.status));
  const open = issues.filter(i => i.status !== "resolved");
  const milestones = project.milestones.filter(m => m.status !== "completed");
  const total = pending.length + open.length + milestones.length;
  const due = day => !day ? "未排期" : (day < project.today ? "已逾期 · " : "") + esc(day);
  el.innerHTML = `<h3>${total ? "还有 " + total + " 项待核对" : "当前无待结事项"}</h3>
    <p>仅检查当前未完成任务、里程碑与未解决问题。完成或归档项目仍需手动操作。</p>
    <div class="grid-2">
      <section class="card"><h4>任务 · ${pending.length}</h4>${rows(pending.map(t =>
        link("tasks",t.id,t.title) + " · " + due(t.due_date)), "无待办或进行中任务")}</section>
      <section class="card"><h4>问题 · ${open.length}</h4>${rows(open.map(i =>
        link("problems",i.id,i.title) + " · " + esc(i.severity)), "无未解决问题")}</section>
      <section class="card"><h4>里程碑 · ${milestones.length}</h4>${rows(milestones.map(m =>
        esc(m.title) + " · " + (m.status === "missed" ? "已标记延期" : due(m.target_date))), "无待完成里程碑")}
        <button class="btn btn-sm" data-open-tab="milestones">核对里程碑</button></section>
      <section class="card"><h4>交付资料</h4>
        <button class="btn btn-sm" data-open-tab="summary">撰写阶段总结</button>
        <button class="btn btn-sm" data-open-tab="resources">查看报告和附件</button></section>
    </div>`;
  for (const button of el.querySelectorAll("[data-open-tab]")) {
    button.onclick = () => el.parentElement.querySelector('[data-phtab="' + button.dataset.openTab + '"]').click();
  }
}

export function editProject(project, reload) {
  const plan = project.plan;
  form("编辑项目", `
    <label class="form-group">名称<input class="input" id="project-name" value="${esc(project.name)}"></label>
    <label class="form-group">简介<textarea class="textarea" id="project-description">${esc(project.description)}</textarea></label>
    <label class="form-group">交付目标<textarea class="textarea" id="project-goal" maxlength="2000">${esc(plan.goal)}</textarea></label>
    <div class="grid-2">
      <label>开始日期<input type="date" class="input" id="project-start" value="${esc(plan.start)}"></label>
      <label>目标日期<input type="date" class="input" id="project-end" value="${esc(plan.end)}"></label>
    </div>`, value => {
      const name = value("project-name");
      const start = value("project-start"), end = value("project-end");
      if (!name || (end && start > end)) throw new Error("请检查项目名称和起止日期");
      return api.put("/projects/" + project.id, { name, description: value("project-description"),
        expected_name: project.name, expected_description: project.description,
        expected_plan: plan, plan: { ...plan, goal: value("project-goal"), start, end } });
    }, reload);
}

function calendar(el, days, today) {
  const month = el.querySelector("#plan-month");
  const output = el.querySelector("#plan-dates");
  const current = today.slice(0, 7);
  month.value = days.some(([d]) => d.startsWith(current)) ? current : days[0][0].slice(0, 7);
  month.onchange = () => {
    const filtered = days.filter(([d]) => d.startsWith(month.value));
    output.innerHTML = rows(filtered.map(([day,item]) => esc(day)+" · "+item), "本月暂无已排期事项");
  };
  month.onchange();
}

const entity = item => {
  const page = {record:"notes",task:"tasks",problem:"problems",knowledge:"knowledge",project:"projects"}[item.kind];
  return page ? link(page, item.id, item.title || "无标题") : esc(item.title);
};

function evidence(data) {
  const group = (items, page) => rows(items.map(item => {
    const heading = link(page, item.id, item.title) + " · " + esc(item.status);
    if (!item.records.length && !item.changes.length) return heading + " · 暂无关联记录";
    const last = item.records[0]?.date;
    return `<details><summary>${heading} · ${item.records.length} 条${last ? " · 最近 " + esc(last) : ""}</summary>
      ${rows(item.changes.map(c => esc(c.timestamp.slice(0,10) + " · " + c.before + " → " + c.after)), "暂无状态变更")}
      ${rows(item.records.map(r => link("notes", r.id, r.date + " · " + (r.title || "无标题"))), "")}</details>`;
  }), "暂无");
  return `<section class="card" id="progress-evidence">
    <h3>工作记录与进展</h3><p>近 7 天 ${data.recent_records} 条 · 全部 ${data.record_count} 条，按记录日期统计。双重关联只计一次。</p>
    <div class="grid-2"><div><h4>任务进展</h4>${group(data.tasks,"tasks")}</div>
    <div><h4>问题处理</h4>${group(data.problems,"problems")}</div></div></section>`;
}

// Use existing page excerpts for untitled records. Never copy bodies to events or reports.
function supplyExcerpts(data, records) {
  const titles = new Map(records.map(r => [r.id, (r.excerpt || "").slice(0, 80)]));
  const fill = r => { if (!r.title) r.title = titles.get(r.id) || ""; };
  for (const item of [...data.tasks, ...data.problems]) item.records.forEach(fill);
  for (const e of data.events) {
    if (e.origin.kind === "record") fill(e.origin);
    for (const t of e.targets) if (t.kind === "record") fill(t);
  }
}

function eventList(events) {
  return rows(events.map(e => {
    const targets = e.targets.map(entity);
    const error = e.failed.length ? `<span style="color:var(--color-danger)">订阅失败 · ${esc(e.failed.join("、"))}</span>` : "";
    return `${entity(e.origin)} ${targets.length ? " → " + targets.join("、") : ""} ${error}
      <br><small>${esc(e.time)} · ${esc(e.source)} · ${esc(e.topic)}</small>`;
  }), "近期未找到本项目事件");
}

function gantt(box, {tasks, as_of:today, schedule}, byId, waiting) {
  const critical = new Set(schedule.critical);
  const active = tasks.filter(t => ["todo", "doing"].includes(t.status));
  const planned = active.filter(t => schedule.starts[t.id]);
  const peak = schedule.load.reduce((max, slot) => Math.max(max, slot.count), 0);
  box.innerHTML = `<p>已排期 ${planned.length}/${active.length} · 峰值并行 ${peak} 项 · 未计入 ${active.length-planned.length} 项</p>
    <p>按本项目未完成任务的剩余工期与前置关系估算，含周末。缺估时、前置未排定或日期超界的任务不计入负载。仅供安排，不修改计划。</p>
    <label>并行上限 <input class="input" type="number" min="1" step="1" value="1" style="width:6em" id="gantt-limit"></label>
    <label>时间轴 <select id="gantt-mode" class="select" style="width:auto"><option value="due">创建至截止</option>
    <option value="forecast">预计工期</option><option value="critical">关键任务</option></select></label>
    <div id="gantt-over" role="status"></div><div id="gantt-bars"></div>`;
  const mode = box.querySelector("#gantt-mode");
  const limit = box.querySelector("#gantt-limit");
  const over = box.querySelector("#gantt-over");
  const bars = box.querySelector("#gantt-bars");
  function update() {
    const n = limit.valueAsNumber;
    if (!Number.isSafeInteger(n) || n < 1) {
      over.textContent = "请输入正整数";
      return draw();
    }
    const busy = schedule.load.filter(slot => slot.count > n);
    over.innerHTML = busy.length ? `<label>超载时段 <select class="select" id="gantt-slot">
      <option value="">查看全部任务</option>${busy.map((slot,i) =>
        `<option value="${i}">${slot.start} 至 ${slot.end} · ${slot.count} 项</option>`).join("")}</select></label>` :
      (peak ? "已排期范围内没有超载" : "尚无可分析的排期");
    const select = over.querySelector("select");
    if (select) select.onchange = () => {
      if (select.value) mode.value = "forecast";
      draw(busy[select.value]);
    };
    draw();
  }
  function draw(slot) {
    const forecast = mode.value !== "due";
    const spans = (forecast ? planned : tasks).map(t => {
      const end = Date.parse(forecast ? schedule.deadlines[t.id] : t.due);
      const start = Date.parse(forecast ? schedule.starts[t.id] : t.created);
      return {t, start:Math.min(start,end), end};
    }).filter(({t,start,end}) => Number.isFinite(start) && Number.isFinite(end) &&
      (forecast || new Date(end).toISOString().slice(0,10) === t.due) &&
      (mode.value !== "critical" || critical.has(t.id)) &&
      (!slot || (schedule.starts[t.id] <= slot.end && schedule.deadlines[t.id] >= slot.start)));
    const first = spans.reduce((a,b) => Math.min(a,b.start), Infinity);
    const last = spans.reduce((a,b) => Math.max(a,b.end), -Infinity);
    const width = last - first + 86400000;
    bars.innerHTML = `    ${spans.length ? `<div class="gantt-axis"><span>${new Date(first).toISOString().slice(0,10)}</span><span>${new Date(last).toISOString().slice(0,10)}</span></div>` : ""}
    ${rows(spans.sort((a,b) => a.end-b.end).map(({t,start,end}) => {
      const state = waiting.has(t.id) ? "waiting" : t.status;
      const names = {waiting:"等待前置",todo:"待办",doing:"进行中",done:"已完成",cancelled:"已取消"};
      const parent = byId.get(t.predecessor);
      const after = t.blocks.map(id => link("tasks",id,byId.get(id).title));
      const marker = (Date.parse(today)-first)/width;
      return `${link("tasks",t.id,t.title)} · ${esc(names[state] || state)} · ${forecast ? schedule.starts[t.id]+" 至 "+schedule.deadlines[t.id] : esc(t.due)}
        ${parent ? " · 前置 " + link("tasks",parent.id,parent.title) : ""}
        ${after.length ? " · 影响 " + after.join("、") : ""}
        <span class="gantt-track"><span class="gantt-span" data-state="${esc(state)}"
          style="left:${100*(start-first)/width}%;width:${100*(end-start+86400000)/width}%"></span>
          ${marker >= 0 && marker < 1 ? `<i title="今天" style="left:${100*marker}%"></i>` : ""}</span>`;
    }),"当前范围暂无任务，请核对截止日、估时和前置关系")}
`;
  }
  mode.onchange = limit.oninput = update;
  update();
}

function renderPlan(el, project, data, timeline, reload) {
  const { milestones } = data;
  // Preserve the original optimistic-lock token, including broken links pending confirmation.
  const plan = project.plan;
  const today = data.as_of;
  const tasks = data.tasks;
  const byId = new Map(tasks.map(t => [t.id, t]));
  const days = [], risks = data.alerts.map(a => esc(a.reason) + " · " + entity(a));
  const done = tasks.filter(t => t.status === "done").length;
  const waiting = new Set(data.waiting);
  const ready = data.ready.map(id => {
    const t = byId.get(id);
    return esc(t.priority) + " · " + link("tasks", id, t.title) + " · " + esc(t.due || "未排期");
  });
  for (const m of milestones) {
    if (m.target_date) days.push([m.target_date, "里程碑 · " + esc(m.title)]);
  }
  const dated = tasks.filter(t => t.due);
  for (const t of dated) days.push([t.due, link("tasks",t.id,t.title) + " · " + esc(t.status)]);
  days.sort(([a],[b]) => a.localeCompare(b));
  const trend = new Map();
  for (const e of timeline.filter(e => e.event_type === "transition" && e.kind === "task")) {
    const day = e.timestamp.slice(0,10);
    const count = trend.get(day) || [0,0];
    if (e.after === "done") count[0]++;
    if (e.before === "done") count[1]++;
    if (count[0] || count[1]) trend.set(day, count);
  }
  const options = tasks.map(t => `<option value="${esc(t.id)}">${esc(t.title)}</option>`).join("");
  el.innerHTML = `<div class="grid-2">
      <section class="card"><h3>目标与进度</h3><p>${esc(data.plan.goal || "尚未填写目标")}</p>
        <p>${esc(data.plan.start || "未定")} 至 ${esc(data.plan.end || "未定")}</p>
        <p>任务 ${done}/${tasks.length} · 里程碑 ${data.milestones_done}/${data.milestones_total}</p>
        <progress style="width:100%" max="100" value="${tasks.length ? 100*done/tasks.length : 0}"></progress>
        <h4>近期变化</h4>${rows([...trend].slice(0,7).map(([d,[a,b]]) => esc(d)+" · 完成 "+a+" 次，离开完成状态 "+b+" 次"), "尚无已记录的完成变化")}</section>
      <section class="card"><h3>风险与阻塞 · ${risks.length}</h3>${rows(risks,"暂无逾期、阻塞或未解决问题")}</section>
    </div>
    <section class="card" id="plan-ready"><h3>可推进 · ${ready.length}　等待前置 · ${waiting.size}</h3>
      <p>按优先级、截止日排序，仅供安排。今天及未来六天到期的任务会提示。</p>
      ${rows(ready, "暂无可推进任务，请核对阻塞或结项条件")}</section>
    <section class="card" id="plan-review"></section>
    <section class="card" id="project-wbs"></section>
    <h3>前置任务</h3><p>仅作计划提醒，不自动修改任务状态。</p>
    ${tasks.length ? `<div class="grid-2">
      <label>任务<select class="select" id="plan-next">${options}</select></label>
      <label>等待完成<select class="select" id="plan-before"><option value="">无前置任务</option>${options}</select></label>
      </div><button class="btn btn-sm" id="plan-save">保存依赖</button>` : "请先创建任务"}
    <section class="card"><h3>甘特图与个人负载</h3><div id="project-gantt"></div></section>
    ${evidence(data)}
    <h3>日程 · 按目标日</h3>
    ${days.length ? '<label>月份（清空查看全部）<input type="month" class="input" id="plan-month"></label><div id="plan-dates"></div>' : "暂无已排期事项"}`;
  gantt(el.querySelector("#project-gantt"), data, byId, waiting);
  if (days.length) calendar(el, days, today);
  renderPlanReview(el.querySelector("#plan-review"), project.id, data, byId, reload);
  if (!tasks.length) return;
  renderBreakdown(el.querySelector("#project-wbs"), project, data.schedule, byId, options, reload);
  const next = el.querySelector("#plan-next"), before = el.querySelector("#plan-before");
  next.onchange = () => {
    before.value = plan.predecessors[next.value] || "";
    for (const option of before.options) option.disabled = option.value === next.value;
  };
  next.onchange();
  el.querySelector("#plan-save").onclick = async function () {
    const edges = Object.entries(plan.predecessors);
    const valid = edges.filter(([id, prev]) => byId.has(id) && byId.has(prev));
    if (edges.length !== valid.length && !await confirmDialog({
      title: "检查任务依赖", message: `有 ${edges.length - valid.length} 条依赖涉及已移出或删除的任务。保存时一并移除这些依赖？`,
      confirmText: "移除失效依赖并保存",
    })) return;
    const predecessors = Object.fromEntries(valid);
    if (before.value) predecessors[next.value] = before.value;
    else delete predecessors[next.value];
    this.disabled = true;
    try {
      await api.put("/projects/" + project.id, {expected_plan: plan, plan: {...plan, predecessors}});
      await reload();
    } catch (err) { showToast(err.message, "error"); }
    finally { this.disabled = false; }
  };
}

export async function renderProjectPanel(el, tab, project, tasks, records, timeline, list, reload) {
  const pid = project.id;
  el.textContent = "正在读取项目数据…";
  try {
    if (tab === "resources") {
      const reports = await list("/reports?project_id=" + pid);
      const attachments = records.flatMap(r => (r.attachments || []).map(a =>
        link("notes", r.id, a.original_name || a.id) + " · " + esc(r.title)));
      const tools = new Set(["project-retro-aggregator","meeting-action-extractor","git-activity-sync",
        "focus-timer","doc-importer","issue-tracker-sync"]);
      const actions = getRegisteredRoutes().filter(r => tools.has(r.pluginId)).map(r =>
        `<a class="btn btn-sm" href="#/${encodeURIComponent(r.route)}?project_id=${encodeURIComponent(pid)}">${esc(r.label)}</a>`);
      el.innerHTML = `<h3>项目工具</h3><div style="display:flex;gap:8px;flex-wrap:wrap">${actions.join("") || "暂无启用工具"}</div>
        <h3>报告与版本</h3>${rows(reports.items.map(r => link("reports",r.id, (r.report_date || "")+" · "+(r.title || project.name))),"暂无报告，请在阶段总结生成")}
        <h3>附件 · 打开来源记录</h3>${rows(attachments,"暂无记录附件")}
        <section id="project-workload" class="card">正在汇总工作量…</section>
        <section id="project-links" class="card">正在核对关联…</section>
        <div id="project-outputs"></div>
        <h3>近期联动</h3><p>从本次运行最近 60 条事件中筛选。箭头指向流水线生成项，仅展示仍属于本项目的内容。</p>
        <div id="project-events">读取事件中…</div>`;
      const outputs = el.querySelector("#project-outputs");
      if (getRegisteredRoutes().some(r => r.pluginId === "project-retro-aggregator")) {
        api.get(`/plugins/project-retro-aggregator/projects/${pid}/outputs`).then(result => {
          outputs.innerHTML = "<h3>已保存的复盘成果</h3>" + rows(result.items.map(item =>
            entity(item) + " · " + esc(item.time)), "本项目暂无可用的复盘成果");
        }).catch(() => { outputs.textContent = "复盘成果读取失败，请检查插件状态"; });
      }
      const workload = el.querySelector("#project-workload");
      const links = el.querySelector("#project-links");
      const events = el.querySelector("#project-events");
      try {
        const data = await api.get(`/projects/${pid}/progress`);
        supplyExcerpts(data, records);
        workload.innerHTML = workloadReview(data.workload);
        renderLinks(links, data.links, records);
        events.innerHTML = eventList(data.events);
      } catch {
        workload.textContent = "工作量读取失败，请刷新核对";
        links.textContent = "关联读取失败，请刷新核对";
        events.textContent = "事件读取失败，请重新进入查看";
      }
      return;
    }
    if (tab === "plan") {
      const data = await api.get(`/projects/${pid}/progress`);
      supplyExcerpts(data, records);
      if (el.isConnected) renderPlan(el, project, data, timeline, reload);
      return;
    }
    const issues = await list("/problems?project_id=" + pid);
    if (tab === "review") return renderReview(el, project, tasks, issues.items);
    el.innerHTML = `<button class="btn btn-primary btn-sm" id="project-issue">新建项目问题</button>
      ${rows(issues.items.map(i => link("problems", i.id, i.title) + " · " + esc(i.status) + " · " + esc(i.severity)), "暂无项目问题")}`;
    el.querySelector("#project-issue").onclick = () => form("新建项目问题",
      '<label>标题<input class="input" id="issue-name"></label><label>现象<textarea class="textarea" id="issue-body"></textarea></label>',
      value => {
        const title = value("issue-name");
        if (!title) throw new Error("请填写问题标题");
        return api.post("/problems", {title, project_id: pid, phenomenon: value("issue-body")});
      },reload);
  } catch (error) {
    el.textContent = error.message || "读取项目数据失败，请重试";
  }
}

function renderBreakdown(box, project, schedule, tasks, options, reload) {
  const { tree, start, end, variance, incomplete, days } = schedule;
  const critical = new Set(schedule.critical), unknown = new Set(incomplete);
  const plan = project.plan;
  const names = id => link("tasks", id, tasks.get(id).title);
  const lines = tree.map(item => {
    const parent = item.parent ? " · 上级 " + names(item.parent) : "";
    const mark = critical.has(item.id) ? " · 关键" : unknown.has(item.id) ? " · 待核对" : "";
    return `<div style="margin-left:${Math.min(item.depth,10)*16}px">${item.depth ? "↳ " : ""}${names(item.id)}${parent}
      · ${item.days ? item.days+" 天" : "未估时"}${mark}
      <button class="btn btn-sm" data-estimate="${esc(item.id)}">调整</button></div>`;
  });
  const paths = schedule.critical.map(id => {
    const prev = tasks.get(id).predecessor;
    return (critical.has(prev) ? names(prev) + " → " : "") + names(id);
  });
  box.innerHTML = `<h3>工作分解与关键路径</h3>
    <p>每个任务只估自身剩余自然日。上级表示分组，排期按前置关系计算，可并行。</p>
    ${incomplete.length ? `<p>有 ${incomplete.length} 项缺少估时或依赖不可用，暂不预测。</p>` :
      days ? `<strong>${esc(start)} 起 · 预计 ${days} 天 · ${esc(end || "日期超出范围")}</strong>
        ${variance == null ? "" : variance === 0 ? "与目标日一致" : (variance > 0 ? "晚 " : "早 ")+Math.abs(variance)+" 天"}
        <p>关键路径（含并列） · ${paths.join("　")}</p>` : "<p>暂无待排任务</p>"}
    ${lines.join("") || "请先创建任务"}`;
  for (const button of box.querySelectorAll("[data-estimate]")) button.onclick = () => {
    const id = button.dataset.estimate;
    const stale = Object.keys(plan.parents || {}).length !== tree.filter(r => r.parent).length ||
      Object.keys(plan.durations || {}).length !== tree.filter(r => r.days).length;
    form("调整工作分解 · " + tasks.get(id).title,
      `<label>上级任务<select id="wbs-parent" class="select"><option value="">顶层</option>${options}</select></label>
      <label>预计剩余自然日<input class="input" type="number" min="1" max="3650" id="wbs-days" placeholder="留空清除估时"></label>
      ${stale ? '<label><input type="checkbox" id="wbs-clear"> 同时清除已移出或删除任务的层次与估时</label>' : ""}`,
      async value => {
        const parents = {}, durations = {};
        for (const row of tree) {
          if (row.parent) parents[row.id] = row.parent;
          if (row.days) durations[row.id] = row.days;
        }
        if (stale && !document.querySelector("#wbs-clear").checked) throw new Error("请先确认清理失效项");
        if (document.querySelector("#wbs-days").validity.badInput) throw new Error("请输入有效的自然日数");
        const parent = value("wbs-parent"), estimate = value("wbs-days");
        if (parent) parents[id] = parent; else delete parents[id];
        if (estimate) durations[id] = Number(estimate); else delete durations[id];
        await api.put("/projects/"+project.id, {expected_plan:plan, plan:{...plan, parents, durations}});
      }, reload);
    const select = document.querySelector("#wbs-parent");
    select.value = plan.parents?.[id] || "";
    for (const item of select.options) item.disabled = item.value === id;
    document.querySelector("#wbs-days").value = plan.durations?.[id] || "";
  };
}

function renderPlanReview(box, pid, data, tasks, reload) {
  const r = data.review, plan = data.schedule;
  const active = plan.tree.filter(t => ["todo","doing"].includes(tasks.get(t.id).status));
  const request = (action, extra) => api.post("/projects/"+pid+"/planning", {action, revision:r.revision, ...extra});
  const signed = n => n > 0 ? "+"+n : String(n);
  const dates = r.delay == null ? "暂无可比日期" : "预计偏差 "+signed(r.delay)+" 天";
  box.innerHTML = `<h3>计划基线与偏差</h3>
    ${r.baseline_error ? '<p role="alert">'+esc(r.baseline_error)+'</p>' : ""}
    ${r.saved ? `<p>保存于 ${esc(r.saved)} · 原目标 ${esc(r.target || "未定")} · 原预测 ${esc(r.forecast || "未定")} · ${dates}</p>
      <p>基线时完成 ${Number(r.initial)}/${r.total} · 当前原范围已完成 ${r.done} · 新增 ${r.added} · 移出 ${r.removed}</p>
      <p>截至昨日仍在项目内且应完成 ${r.expected} 项，实际完成 ${r.on_scope_done} 项 · 差额 ${signed(-r.late.length)}</p>
      ${r.late.length ? "延期核对 · "+r.late.map(k=>entity({...tasks.get(k),kind:"task"})).join("、") : ""}` :
      "<p>保存当前任务范围和计划日期，后续可与实际进度比较。</p>"}
    <p>任务以截止日为准，未指定则取基线时的预计完成日。未排期不计入到期数，取消项仍需核对。</p>
    <button class="btn btn-sm" id="save-baseline">${r.baseline_error?"重设异常基线":r.saved?"更新基线":"保存基线"}</button>
    ${active.length ? '<button class="btn btn-sm" id="batch-estimate">批量估时与模拟</button>' : ""}`;
  box.querySelector("#save-baseline").onclick = () => form("确认保存计划基线",
    "<p>仅保留一份，保存将替换原基线。不会改动任务或目标日。</p>",
    () => request("baseline",{confirmation:"BASELINE"}), reload);
  if (r.stale.length) {
    const labels = {durations:"估时", parents:"上级", predecessors:"前置"};
    const list = r.stale.map(item => esc(labels[item.field])+" · "+esc(item.key)+" → "+esc(String(item.value)));
    box.insertAdjacentHTML("afterbegin", `<details open><summary>待核对的计划引用 · ${list.length} 项</summary>
      ${rows(list,"")}<p>来源已移出或回收。若要恢复任务请先恢复再刷新。修复会移除以上计划项，可能解除依赖阻塞。</p>
      <button class="btn btn-sm" id="review-repair">核对修复</button></details>`);
    box.querySelector("#review-repair").onclick = () => form("仅移除本项目列出的失效计划项",
      rows(list,"")+'<p>不会删除任务、正文或历史基线。请确认已验真备份。</p><label>输入 REPAIR 确认<input id="repair-word" class="input" autocomplete="off"></label>',
      value => {
        if (value("repair-word")!=="REPAIR") throw new Error("请输入 REPAIR");
        return request("repair",{confirmation:"REPAIR"});
      }, reload);
  }
  if (!active.length) return;
  box.querySelector("#batch-estimate").onclick = () => {
    const fields = active.map(t => `<label class="form-group">${esc(tasks.get(t.id).title)}
      <input type="number" class="input" min="1" max="3650" step="1" data-days="${esc(t.id)}" value="${t.days || ""}"></label>`).join("");
    openModal({title:"批量估时与模拟", bodyHtml:`
      <p>填剩余自然日，清空可撤销该项估时。修改后自动模拟，应用前不保存。</p>
      ${fields}<p id="simulation" aria-live="polite">请调整估时</p>`,
      footerHtml:'<button class="btn btn-primary" id="apply-days" disabled>应用本次估时</button>',
      onMount(modal, close) {
        const apply = modal.querySelector("#apply-days"), output = modal.querySelector("#simulation");
        const inputs = Array.from(modal.querySelectorAll("[data-days]"));
        let seq = 0, timer, draft;
        modal.oninput = () => {
          clearTimeout(timer);
          const id = ++seq;
          draft = null;
          apply.disabled = true;
          if (inputs.some(i => !i.validity.valid)) {
            output.textContent = "请填写 1 至 3650 的整数或留空";
            return;
          }
          const estimates = Object.fromEntries(inputs.filter(i=>i.value !== i.defaultValue)
            .map(i=>[i.dataset.days,i.value ? Number(i.value) : null]));
          const count = Object.keys(estimates).length;
          if (!count) { output.textContent = "请调整估时"; return; }
          output.textContent = "模拟中…";
          timer = setTimeout(async () => {
            if (!modal.isConnected) return;
            try {
              const result = await request("simulate", {estimates});
              if (seq !== id || !modal.isConnected) return;
              const s = result.schedule;
              const delta = s.days != null && plan.days != null ? " · 较当前 "+signed(s.days-plan.days)+" 天" : "";
              output.textContent = "变更 "+count+" 项 · "+(s.incomplete.length ?
                s.incomplete.length+" 项估时或依赖待核对，暂不预测" :
                s.days+" 天"+delta+" · "+(s.end || "日期超出范围")+" · 关键任务（含并列） "+
                s.critical.map(k=>tasks.get(k).title).join("、"));
              draft = {estimates, confirmation:result.confirmation};
              apply.disabled = false;
            } catch (err) { if (seq===id) output.textContent = err.message; }
          }, 220);
        };
        apply.onclick = async () => {
          if (!draft || apply.disabled) return;
          apply.disabled = true;
          inputs.forEach(i=>i.disabled=true);
          try { await request("apply",draft); }
          catch (err) {
            output.textContent = err.message;
            inputs.forEach(i=>i.disabled=false);
            return;
          }
          if (modal.isConnected) close();
          if (box.isConnected) {
            try { await reload(); }
            catch { showToast("估时已保存，请刷新查看", "warning"); }
          }
        };
      }
    });
  };
}

function renderLinks(box, links, records) {
  const labels = {task:"任务", record:"记录", problem:"问题", knowledge:"知识"};
  const excerpts = new Map(records.map(r=>[r.id, (r.excerpt || "").slice(0, 60)]));
  const nodes = new Map();
  const key = item => item.kind + ":" + item.id;
  const label = item => labels[item.kind]+" · "+(item.title || (item.kind==="record" && excerpts.get(item.id)) || "无标题");
  for (const {left,right} of links) for (const node of [left,right]) nodes.set(key(node),node);
  box.innerHTML = `<h3>双向关联 · ${links.length} 组</h3>
    <p>仅显示当前归属本项目的有效关系。箭头从引用方指向目标，点「追踪」可切换到另一端。</p>
    <select class="select" aria-label="关联起点" id="relation-origin">
    <option value="">全部关联</option>${Array.from(nodes, ([k,n])=>`<option value="${esc(k)}">${esc(label(n))} · ${esc(n.id.slice(0,8))}</option>`).join("")}</select>
    <div id="relation-results"></div>`;
  const select = box.querySelector("select"), result = box.querySelector("#relation-results");
  const endpoint = n => entity({...n,title:label(n)})+
    ` <button class="btn btn-sm" data-follow="${esc(key(n))}">追踪</button>`;
  select.onchange = () => {
    const visible = links.filter(e=>!select.value || [key(e.left),key(e.right)].includes(select.value));
    result.innerHTML = rows(visible.map(({left,right,forward,reverse}) => {
      const arrow = forward.length ? (reverse.length ? "↔" : "→") : "←";
      return endpoint(left)+" "+arrow+" "+endpoint(right)+" · "+esc([...new Set([...forward,...reverse])].join("、"));
    }),"暂无项目内关联，可在记录详情关联任务、问题或插入知识双链。");
  };
  result.onclick = event => {
    const button = event.target.closest("[data-follow]");
    if (button) { select.value = button.dataset.follow; select.onchange(); }
  };
  select.onchange();
}

function workloadReview(points) {
  const fields = {records:"工作记录", completed:"完成任务", resolved:"解决问题", reopened:"任务重开"};
  const summary = Object.entries(fields).map(([field,label])=>{
    const total = rows=>rows.reduce((v,row)=>v+row[field],0);
    const current = total(points.slice(7)), previous = total(points.slice(0,7));
    const delta = current-previous;
    return `<p><strong>${label} ${current}</strong> · 上期 ${previous} · 变化 ${delta>0?"+":""}${delta}</p>`;
  });
  const peak = Math.max(1,...points.map(p=>p.records));
  return `<h3>工作量复盘 · 近 7 天对比前 7 天</h3>
    <p>按当前归属和记录日期、最新完成及解决日期统计，含今天。重开按保留的状态变更计次。数量不代表工时。</p>
    <div class="grid-2">${summary.join("")}</div>
    <details><summary>逐日趋势 · ${esc(points[0].day)} 至 ${esc(points.at(-1).day)}</summary>
      <div style="overflow:auto"><table class="table"><thead><tr><th>日期</th>
      ${Object.values(fields).map(name=>"<th>"+name+"</th>").join("")}</tr></thead>
      <tbody>${points.map(p=>`<tr><td>${esc(p.day)}</td>
        <td><progress style="width:5em" value="${p.records}" max="${peak}"></progress> ${p.records}</td>
        <td>${p.completed}</td><td>${p.resolved}</td><td>${p.reopened}</td></tr>`).join("")}</tbody></table></div></details>`;
}
