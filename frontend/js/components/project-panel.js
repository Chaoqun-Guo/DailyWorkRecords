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
  const spans = dated.map(t => {
    const end = Date.parse(t.due);
    return { t, start: Math.min(Date.parse(t.created), end), end };
  }).filter(x => Number.isFinite(x.start) && Number.isFinite(x.end));
  const first = spans.reduce((a,b) => Math.min(a,b.start), Infinity);
  const last = spans.reduce((a,b) => Math.max(a,b.end), -Infinity);
  const width = last - first + 86400000;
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
    <section class="card" id="project-wbs"></section>
    <h3>前置任务</h3><p>仅作计划提醒，不自动修改任务状态。</p>
    ${tasks.length ? `<div class="grid-2">
      <label>任务<select class="select" id="plan-next">${options}</select></label>
      <label>等待完成<select class="select" id="plan-before"><option value="">无前置任务</option>${options}</select></label>
      </div><button class="btn btn-sm" id="plan-save">保存依赖</button>` : "请先创建任务"}
    <h3>甘特图 · 创建日至截止日</h3>
    <div id="project-gantt">
    ${spans.length ? `<div class="gantt-axis"><span>${new Date(first).toISOString().slice(0,10)}</span><span>${new Date(last).toISOString().slice(0,10)}</span></div>` : ""}
    ${rows(spans.sort((a,b) => a.end-b.end).map(({t,start,end}) => {
      const state = waiting.has(t.id) ? "waiting" : t.status;
      const names = {waiting:"等待前置",todo:"待办",doing:"进行中",done:"已完成",cancelled:"已取消"};
      const parent = byId.get(t.predecessor);
      const after = t.blocks.map(id => link("tasks",id,byId.get(id).title));
      const marker = (Date.parse(today)-first)/width;
      return `${link("tasks",t.id,t.title)} · ${esc(names[state] || state)} · ${esc(t.due)}
        ${parent ? " · 前置 " + link("tasks",parent.id,parent.title) : ""}
        ${after.length ? " · 影响 " + after.join("、") : ""}
        <span class="gantt-track"><span class="gantt-span" data-state="${esc(state)}"
          style="left:${100*(start-first)/width}%;width:${100*(end-start+86400000)/width}%"></span>
          ${marker >= 0 && marker < 1 ? `<i title="今天" style="left:${100*marker}%"></i>` : ""}</span>`;
    }),"暂无带截止日的任务")}
    </div>
    ${evidence(data)}
    <h3>日程 · 按目标日</h3>
    ${days.length ? '<label>月份（清空查看全部）<input type="month" class="input" id="plan-month"></label><div id="plan-dates"></div>' : "暂无已排期事项"}`;
  if (days.length) calendar(el, days, today);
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
      const events = el.querySelector("#project-events");
      try {
        const data = await api.get(`/projects/${pid}/progress`);
        supplyExcerpts(data, records);
        events.innerHTML = eventList(data.events);
      } catch { events.textContent = "事件读取失败，请重新进入查看"; }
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
