import { mountProjectList } from "../components/project-list.js";
import { renderProjectPanel, editProject, newProjectRecord } from "../components/project-panel.js";
import { api } from "../api.js";
import { confirmDialog, openModal } from "../components/modal.js";
import { skeletonLines } from "../components/skeleton.js";
import { showToast } from "../components/toast.js";
import { mountMarkdownEditor, pendingMarkdownEditors } from "../markdown-editor.js";
import { mountEntityActions } from "../plugin-loader.js";
import { refreshLookups } from "../state.js";
import { entityHref, escapeHtml, formatTimeShort } from "../utils.js";

export async function renderProjects(container, { param, query }) {
  let selectedId = param || "";
  const pending = () => pendingMarkdownEditors(container.querySelector("#proj-home-area"));
  async function flushHome() {
    for (const guard of pending()) if (!await guard.flush()) return false;
    return true;
  }

  container.innerHTML = `
    <div class="page-header">
      <h1 class="page-title">项目管理</h1>
      <div style="display:flex;gap:8px">
        <select id="proj-status-filter" class="select" style="width:140px">
          <option value="">全部状态</option>
          <option value="active">进行中</option>
          <option value="paused">已暂停</option>
          <option value="completed">已完成</option>
          <option value="archived">已归档</option>
        </select>
        <button class="btn btn-primary btn-sm" id="proj-create-btn">+ 新建项目</button>
      </div>
    </div>
    <div id="proj-list-area">${skeletonLines(3)}</div>
    <div id="proj-home-area" style="margin-top:20px"></div>
  `;

  container.querySelector("#proj-create-btn").onclick = async () => {
    if (pending().length && !await flushHome()) return;
    openModal({
      title: "新建项目",
      bodyHtml: `
        <div class="form-group">
          <label class="form-label">项目名称 *</label>
          <input id="pm-name" class="input" placeholder="例如：个人知识库系统" />
        </div>
        <div class="form-group">
          <label class="form-label">目录标识 slug（可选，英文/数字/连字符）</label>
          <input id="pm-slug" class="input" placeholder="例如：personal-km" />
        </div>
        <div class="form-group">
          <label class="form-label" for="pm-template">项目模板</label>
          <select class="select" id="pm-template"><option value="blank">空白项目</option><option value="delivery">交付项目 · 3 项任务和交付复盘里程碑</option><option value="research">研究项目 · 3 项任务和整理结论里程碑</option></select>
          <label class="form-label">简要描述</label>
          <textarea id="pm-desc" class="textarea" rows="3"></textarea>
        </div>
      `,
      footerHtml: `<button class="btn btn-primary" id="pm-save">创建项目</button>`,
      onMount: (box, close) => {
        const create = box.querySelector("#pm-save");
        create.onclick = async () => {
          if (create.disabled) return;
          const name = box.querySelector("#pm-name").value.trim();
          const slug = box.querySelector("#pm-slug").value.trim() || null;
          const description = box.querySelector("#pm-desc").value;
          if (!name) return showToast("请输入项目名称", "warning");
          create.disabled = true;
          try {
            const p = await api.post("/projects", { name, slug, description, template: box.querySelector("#pm-template").value });
            close();
            await refreshLookups();
            selectedId = p.id;
            showToast("项目创建成功", "success");
            await loadProjects();
            await loadProjectHome(p.id);
          } catch (err) {
            create.disabled = false;
            showToast(err.message, "error");
          }
        };
      },
    });
  };

  const loadProjects = mountProjectList(container, () => selectedId, async (id, tab) => {
    if (!await flushHome()) return;
    selectedId = id;
    await loadProjectHome(id, tab);
    container.querySelector("#proj-home-area")?.scrollIntoView({block:"start"});
  });

  async function projectItems(path) {
    const items = [];
    const sep = path.includes("?") ? "&" : "?";
    for (let page = 1; ; page++) {
      const res = await api.get(`${path}${sep}page_size=100&page=${page}`);
      items.push(...res.items);
      if (page >= res.total_pages || !res.items.length) return { ...res, items };
    }
  }

  let detailGeneration = 0;
  async function loadProjectHome(pid, initialTab = "overview") {
    if (pid !== selectedId) return;
    if (pending().length && !await flushHome()) return;
    if (pid !== selectedId) return;
    const version = ++detailGeneration;
    const home = container.querySelector("#proj-home-area");
    home.innerHTML = skeletonLines(4);
    try {
      const [proj, tasksRes, recsRes, timelineRes, knowRes] = await Promise.all([
        api.get(`/projects/${pid}`),
        projectItems(`/projects/${pid}/tasks`),
        projectItems(`/projects/${pid}/records`),
        api.get(`/projects/${pid}/timeline`),
        projectItems(`/knowledge/articles?project_id=${pid}`),
      ]);
      if (version !== detailGeneration || selectedId !== pid || !home.isConnected) return;
      let activeTab = initialTab;
      const msBySource = new Set(
        (proj.milestones || [])
          .filter((m) => m.source_type && m.source_type !== "custom" && m.source_id)
          .map((m) => `${m.source_type}:${m.source_id}`)
      );
      const isMarkedMilestone = (srcType, srcId) =>
        Boolean(srcType && srcId && msBySource.has(`${srcType}:${srcId}`));
      const markSourceAsMilestone = async (sourceType, sourceId, title = "") => {
        await api.post(`/projects/${pid}/milestones`, {
          source_type: sourceType,
          source_id: sourceId,
          title,
        });
        showToast("已标记为项目里程碑", "success");
        await Promise.all([loadProjects(), loadProjectHome(pid, activeTab)]);
      };
      const MS_SOURCE_META = {
        task: { label: "来源任务", icon: "✅" },
        record: { label: "来源记录", icon: "📝" },
        problem: { label: "来源问题", icon: "🐛" },
        timeline: { label: "来源时间线", icon: "🕒" },
      };

      const reloadMilestones = () => Promise.all([loadProjects(), loadProjectHome(pid, "milestones")]);
      const renderTabs = () => {
        home.innerHTML = `
          <div class="card">
            <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:12px">
              <div>
                <h2 style="margin:0">${escapeHtml(proj.name)} <span class="badge badge-${proj.status}">${proj.status}</span></h2>
                <span style="font-size:12px;color:var(--color-text-muted)">目录: <code>${escapeHtml(proj.file_path)}</code></span>
              </div>
              <div style="display:flex;gap:8px;flex-wrap:wrap">
                <button class="btn btn-sm" id="ph-edit">编辑项目</button>
                <select id="ph-status" class="select" style="width:120px">
                  ${["active", "paused", "completed", "archived"].map((s) => `<option value="${s}" ${proj.status === s ? "selected" : ""}>${s}</option>`).join("")}
                </select>
                <a class="btn btn-sm" id="ph-search" href="#/search?project_id=${encodeURIComponent(pid)}">搜索本项目</a>
                <button class="btn btn-sm" id="ph-archive">归档</button>
                <span id="ph-plugin-actions" style="display:contents"></span>
                <button class="btn btn-sm btn-danger" id="ph-delete">删除</button>
              </div>
            </div>
            <div class="tabs">
              ${[
                ["overview", "主页文档"],
                ["plan", "计划与风险"],
                ["review", "结项检查"],
                ["problems", "项目问题"],
                ["resources", "报告与资源"],
                ["tasks", `任务 (${tasksRes.total})`],
                ["records", `记录 (${recsRes.total})`],
                ["timeline", `时间线 (${timelineRes.total})`],
                ["milestones", `里程碑 (${proj.milestones.length})`],
                ["knowledge", `关联知识 (${knowRes.total})`],
                ["summary", "阶段总结"],
              ]
                .map(([k, lbl]) => `<button class="tab-btn ${activeTab === k ? "active" : ""}" data-phtab="${k}">${lbl}</button>`)
                .join("")}
            </div>
            <div id="ph-tab-body"></div>
          </div>
        `;

        const reload = async (tab = activeTab) => {
          await Promise.all([refreshLookups(), loadProjects()]);
          await loadProjectHome(pid, tab);
        };
        home.querySelector("#ph-edit").onclick = async () => {
          if (pending().length && !await flushHome()) return;
          editProject(proj, reload);
        };
        async function changeStatus(select, save, label) {
          if (pending().length && !await flushHome()) {
            select.value = proj.status;
            return;
          }
          select.disabled = true;
          try {
            await save();
            showToast(label, "success");
          } catch (err) {
            showToast(err.message, "error");
          } finally {
            select.disabled = false;
            await reload();
          }
        }
        home.querySelector("#ph-status").onchange = e => changeStatus(e.target,
          () => api.put(`/projects/${pid}`, { status: e.target.value }), "项目状态已更新");
        mountEntityActions(home.querySelector("#ph-plugin-actions"), "project", proj);
        home.querySelector("#ph-archive").onclick = async () => {
          if (pending().length && !await flushHome()) return;
          try {
            await api.post(`/projects/${pid}/archive`);
            showToast("项目已归档", "success");
            await reload();
          } catch (err) {
            showToast(err.message, "error");
          }
        };
        home.querySelector("#ph-delete").onclick = async () => {
          if (pending().length && !await flushHome()) return;
          const ok = await confirmDialog({
            title: "删除项目",
            message: "项目目录将整体移入回收站，项目报告分享暂时不可用。还原后未吊销且未过期的链接会恢复访问。",
            confirmText: "移入回收站",
          });
          if (!ok) return;
          try {
            await api.del(`/projects/${pid}`);
          } catch (err) {
            return showToast(err.message, "error");
          }
          if (selectedId === pid) {
            selectedId = "";
            home.innerHTML = "";
          }
          await refreshLookups();
          showToast("项目已移入回收站", "success");
          loadProjects();
        };
        home.querySelectorAll("[data-phtab]").forEach((btn) => {
          btn.onclick = async () => {
            if (pending().length && !await flushHome()) return;
            if (!btn.isConnected) return;
            activeTab = btn.dataset.phtab;
            renderTabs();
          };
        });

        const tabBody = home.querySelector("#ph-tab-body");
        if (["plan", "problems", "resources", "review"].includes(activeTab)) {
          renderProjectPanel(tabBody, activeTab, proj, tasksRes.items, recsRes.items, timelineRes.items, projectItems, reload);
        } else if (activeTab === "overview") {
          mountMarkdownEditor(tabBody, {
            initialValue: proj.content,
            onSave: async (val) => {
              const saved = await api.put(`/projects/${pid}`, { content: val, expected_content: proj.content });
              proj.content = saved.content;
            },
          });
        } else if (activeTab === "tasks") {
          tabBody.innerHTML = `
            <div style="display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap">
              <input id="pt-title" class="input" style="flex:1;min-width:180px" placeholder="为该项目快速新建任务…" />
              <select id="pt-prio" class="select" style="width:90px">
                <option value="P0">P0</option>
                <option value="P1">P1</option>
                <option value="P2" selected>P2</option>
                <option value="P3">P3</option>
              </select>
              <input id="pt-due" type="date" class="input" style="width:145px" />
              <button class="btn btn-primary btn-sm" id="pt-add">+ 新建任务</button>
            </div>
            ${
              tasksRes.items.length
                ? tasksRes.items
                    .map(
                      (t) => `
                  <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:8px 0;border-bottom:1px solid var(--color-border)">
                    <div>
                      <span class="badge badge-${t.priority.toLowerCase()}">${t.priority}</span>
                      <strong>${escapeHtml(t.title)}</strong>
                      ${t.due_date ? `<span style="font-size:12px;color:var(--color-text-muted)"> · 截止 ${escapeHtml(t.due_date)}</span>` : ""}
                    </div>
                    <div style="display:flex;gap:6px;align-items:center">
                      <select class="select select-sm" style="width:110px" data-pt-status="${t.id}">
                        ${["todo", "doing", "done", "cancelled"]
                          .map((s) => `<option value="${s}" ${t.status === s ? "selected" : ""}>${s}</option>`)
                          .join("")}
                      </select>
                      ${
                        isMarkedMilestone("task", t.id)
                          ? `<span class="badge badge-done">🏁 已为里程碑</span>`
                          : `<button type="button" class="btn btn-sm" data-ms-mark="task" data-ms-id="${t.id}" data-ms-title="${escapeHtml(t.title)}">🏁 设为里程碑</button>`
                      }
                      <a href="#/tasks/${encodeURIComponent(t.id)}" class="btn btn-sm">详情与编辑</a>
                    </div>
                  </div>`
                    )
                    .join("")
                : "<p>该项目暂无任务</p>"
            }
          `;
          tabBody.querySelector("#pt-add").onclick = async function () {
            if (this.disabled) return;
            const title = tabBody.querySelector("#pt-title").value.trim();
            if (!title) return showToast("请输入任务标题", "warning");
            this.disabled = true;
            try {
              await api.post("/tasks", {
                title,
                priority: tabBody.querySelector("#pt-prio").value,
                due_date: tabBody.querySelector("#pt-due").value || null,
                project_id: pid,
              });
            } catch (err) {
              this.disabled = false;
              return showToast(err.message, "error");
            }
            showToast("项目任务已创建", "success");
            await reload("tasks");
          };
          tabBody.querySelectorAll("[data-pt-status]").forEach((sel) => {
            sel.onchange = () => changeStatus(sel,
              () => api.patch(`/tasks/${sel.dataset.ptStatus}/status`, { status: sel.value }), "任务状态已更新");
          });
          tabBody.querySelectorAll("[data-ms-mark]").forEach((btn) => {
            btn.onclick = () =>
              markSourceAsMilestone(btn.dataset.msMark, btn.dataset.msId, btn.dataset.msTitle || "");
          });
        } else if (activeTab === "records") {
          tabBody.innerHTML = '<button class="btn btn-sm btn-primary" id="project-record">新建项目记录</button>' + (recsRes.items.length
            ? recsRes.items
                .map(
                  (r) => `
                <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:8px 0;border-bottom:1px solid var(--color-border)">
                  <a href="#/notes/${r.id}"><strong>${escapeHtml(r.title || r.excerpt)}</strong> · <span style="color:var(--color-text-muted)">${r.record_date}</span></a>
                  <div style="flex-shrink:0">
                    ${
                      isMarkedMilestone("record", r.id)
                        ? `<span class="badge badge-done">🏁 已为里程碑</span>`
                        : `<button type="button" class="btn btn-sm" data-ms-mark="record" data-ms-id="${r.id}" data-ms-title="${escapeHtml(r.title || r.excerpt || "")}">🏁 设为里程碑</button>`
                    }
                  </div>
                </div>`
                )
                .join("")
            : "<p>该项目暂无关联记录</p>");
          tabBody.querySelector("#project-record").onclick = async function () {
            this.disabled = true;
            try {
              const data = await api.get(`/projects/${pid}/progress`);
              if (this.isConnected) newProjectRecord(proj, reload, data.tasks, data.problems);
            } catch (err) { showToast(err.message, "error"); }
            finally { this.disabled = false; }
          };
          tabBody.querySelectorAll("[data-ms-mark]").forEach((btn) => {
            btn.onclick = () =>
              markSourceAsMilestone(btn.dataset.msMark, btn.dataset.msId, btn.dataset.msTitle || "");
          });
        } else if (activeTab === "timeline") {
          tabBody.innerHTML = timelineRes.items
            .map((ev) => {
              const canMark = !["milestone","transition"].includes(ev.event_type);
              const srcType = ev.source_type || "timeline";
              return `
                <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid var(--color-border)">
                  <div>
                    <strong>${escapeHtml(ev.title)}</strong>
                    <span style="font-size:12px;color:var(--color-text-muted)">${formatTimeShort(ev.timestamp)}</span>
                  </div>
                  ${
                    canMark
                      ? ev.is_milestone
                        ? `<span class="badge badge-done">🏁 已为里程碑</span>`
                        : `<button type="button" class="btn btn-sm" data-ms-mark="${escapeHtml(srcType)}" data-ms-id="${escapeHtml(ev.id)}" data-ms-title="${escapeHtml(ev.title)}">🏁 设为里程碑</button>`
                      : ""
                  }
                </div>`;
            })
            .join("");
          tabBody.querySelectorAll("[data-ms-mark]").forEach((btn) => {
            btn.onclick = () =>
              markSourceAsMilestone(btn.dataset.msMark, btn.dataset.msId, btn.dataset.msTitle || "");
          });
        } else if (activeTab === "milestones") {
          tabBody.innerHTML = `
            <div style="display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap;align-items:center">
              <input id="ms-title" class="input" style="flex:1;min-width:150px" placeholder="新增自定义里程碑标题" />
              <input id="ms-desc" class="input" style="flex:1;min-width:140px" placeholder="里程碑说明（可选）" />
              <input id="ms-date" type="date" class="input" style="width:145px" />
              <button class="btn btn-primary btn-sm" id="ms-add">+ 自定义里程碑</button>
              <button class="btn btn-sm" id="ms-mark-btn">🏁 从任务/记录/时间线标记</button>
            </div>
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              <span id="ms-notice" role="status" style="color:var(--color-text-secondary);font-size:13px"></span>
              <button class="btn btn-sm" id="ms-refresh">刷新状态</button>
            </div>
            <div id="ms-rows"></div>
          `;
          const notice = tabBody.querySelector("#ms-notice");
          const list = tabBody.querySelector("#ms-rows");
          const refreshButton = tabBody.querySelector("#ms-refresh");
          const path = `/projects/${pid}/milestones`;
          let reading = false;
          let aligning = false;
          let revision = 0;

          async function refreshMilestones() {
            if (!list.isConnected || aligning || reading) return;
            const version = revision;
            reading = refreshButton.disabled = true;
            try {
              const { items } = await api.get(path, { signal: AbortSignal.timeout?.(10000) });
              if (!list.isConnected || version !== revision) return;
              if (JSON.stringify(items) !== JSON.stringify(proj.milestones) || !list.childElementCount) {
                proj.milestones = items;
                msBySource.clear();
                for (const m of items) {
                  if (m.source_id) msBySource.add(`${m.source_type}:${m.source_id}`);
                }
                home.querySelector('[data-phtab="milestones"]').textContent = `里程碑 (${items.length})`;
                renderRows();
              }
              notice.textContent = "任务状态每 5 秒刷新。对齐只更新里程碑。";
              list.querySelectorAll("[data-ms-align], [data-ms-toggle]").forEach(btn => btn.disabled = false);
            } catch (err) {
              if (!list.isConnected || version !== revision) return;
              notice.textContent = "刷新失败，状态可能已过期，请重试。";
              list.querySelectorAll("[data-ms-align], [data-ms-toggle]").forEach(btn => btn.disabled = true);
            } finally {
              if (version === revision) reading = refreshButton.disabled = false;
            }
          }

          const taskLabels = { todo: "待办", doing: "进行中", done: "已完成", cancelled: "已取消" };
          const milestoneLabels = { pending: "待完成", completed: "已完成", missed: "已错过" };

          function renderRows() {
            list.innerHTML = `
              ${
                proj.milestones.length
                  ? proj.milestones
                      .map((m) => {
                        const sType = m.source_type || "custom";
                        const sMeta = MS_SOURCE_META[sType];
                        let srcBadge = '<span class="badge">自定义</span>';
                        if (sType === "task" && !m.task_status) {
                          srcBadge = "";
                        } else if (sType === "timeline") {
                          srcBadge = `<span class="badge">${sMeta.icon} ${sMeta.label}</span>`;
                        } else if (sType !== "custom" && m.source_id && sMeta) {
                          srcBadge = `<a href="${escapeHtml(entityHref(sType, m.source_id))}" class="badge" style="text-decoration:none">${sMeta.icon} ${sMeta.label} →</a>`;
                        }
                        const taskLabel = taskLabels[m.task_status];
                        const showTask = sType === "task" || taskLabel;
                        return `
                  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;padding:8px 0;border-bottom:1px solid var(--color-border)">
                    <div>
                      <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                        <span>${m.status === "completed" ? "✅" : "⏳"} <strong>${escapeHtml(m.title)}</strong> (${escapeHtml(m.target_date || "无日期")})</span>
                        ${srcBadge}
                        ${showTask ? `<span class="badge" data-ms-task>${taskLabel ? "任务 · " + taskLabel : "来源任务不可用"}</span>
                          <span class="badge">里程碑 · ${milestoneLabels[m.status]}</span>` : ""}
                        ${m.align_to ? `<button type="button" class="btn btn-sm btn-primary" data-ms-align="${escapeHtml(m.id)}">对齐为${milestoneLabels[m.align_to]}</button>` : ""}
                      </div>
                      ${m.description ? `<div style="font-size:12px;color:var(--color-text-secondary);margin-left:22px">${escapeHtml(m.description)}</div>` : ""}
                    </div>
                    <div style="display:flex;gap:6px;flex-shrink:0">
                      ${m.align_to && m.align_to === (m.status === "completed" ? "pending" : "completed") ? "" :
                        `<button class="btn btn-sm" data-ms-toggle="${escapeHtml(m.id)}" data-cur="${escapeHtml(m.status)}">${m.status === "completed" ? "标为待完成" : "标为完成"}</button>`}
                      <button class="btn btn-sm" data-ms-edit="${escapeHtml(m.id)}">编辑</button>
                      <button class="btn btn-sm btn-danger" data-ms-del="${escapeHtml(m.id)}" data-ms-title="${escapeHtml(m.title)}">删除</button>
                    </div>
                  </div>`;
                      })
                      .join("")
                  : `<p style="color:var(--color-text-muted)">暂无里程碑，可填写上方表单创建自定义里程碑，或从任务 / 记录 / 时间线直接标记。</p>`
              }
            `;
            const msMap = new Map(proj.milestones.map((m) => [m.id, m]));
            list.querySelectorAll("[data-ms-align]").forEach((btn) => {
              btn.onclick = async () => {
                const ms = msMap.get(btn.dataset.msAlign);
                if (aligning || btn.disabled || !ms?.align_to || !btn.isConnected) return;
                revision++;
                reading = false;
                aligning = refreshButton.disabled = true;
                list.querySelectorAll("button").forEach(el => el.disabled = true);
                try {
                  await api.post(`${path}/${ms.id}/align-task`, {
                    task_status: ms.task_status,
                    milestone_status: ms.status,
                  });
                  showToast("已按任务状态更新里程碑", "success");
                  await loadProjects();
                } catch (err) {
                  showToast(err.message || "对齐失败，请核对当前状态", "error");
                } finally {
                  aligning = false;
                  list.querySelectorAll("button").forEach(el => el.disabled = el.hasAttribute("data-ms-align"));
                  await refreshMilestones();
                }
              };
            });
            tabBody.querySelectorAll("[data-ms-toggle]").forEach((btn) => {
              btn.onclick = async () => {
                const next = btn.dataset.cur === "completed" ? "pending" : "completed";
                await api.put(`/projects/${pid}/milestones/${btn.dataset.msToggle}`, { status: next });
                reloadMilestones();
              };
            });
            tabBody.querySelectorAll("[data-ms-edit]").forEach((btn) => {
              btn.onclick = () => {
                const ms = msMap.get(btn.dataset.msEdit);
                if (!ms) return;
                openModal({
                  title: "编辑里程碑",
                  bodyHtml: `
                    <div class="form-group"><label class="form-label">标题</label><input id="mse-title" class="input" value="${escapeHtml(ms.title)}" /></div>
                    <div class="form-group"><label class="form-label">说明（可选）</label><input id="mse-desc" class="input" value="${escapeHtml(ms.description || "")}" /></div>
                    <div class="form-group" style="margin-bottom:0"><label class="form-label">目标日期</label><input id="mse-date" type="date" class="input" value="${escapeHtml(ms.target_date || "")}" /></div>
                  `,
                  footerHtml: `<button class="btn" id="mse-cancel">取消</button><button class="btn btn-primary" id="mse-save">保存</button>`,
                  onMount: (box, close) => {
                    box.querySelector("#mse-cancel").onclick = close;
                    box.querySelector("#mse-save").onclick = async () => {
                      const title = box.querySelector("#mse-title").value.trim();
                      if (!title) return showToast("请输入里程碑标题", "warning");
                      await api.put(`/projects/${pid}/milestones/${ms.id}`, {
                        title,
                        description: box.querySelector("#mse-desc").value.trim(),
                        target_date: box.querySelector("#mse-date").value || null,
                      });
                      close();
                      showToast("里程碑已更新", "success");
                      reloadMilestones();
                    };
                  },
                });
              };
            });
            tabBody.querySelectorAll("[data-ms-del]").forEach((btn) => {
              btn.onclick = async () => {
                const ok = await confirmDialog({
                  title: "删除里程碑",
                  message: `确定删除里程碑「${btn.dataset.msTitle || ""}」吗？将同步更新项目 milestones.md。`,
                  confirmText: "确认删除",
                  dangerLevel: "high",
                });
                if (!ok) return;
                await api.del(`/projects/${pid}/milestones/${btn.dataset.msDel}`);
                showToast("里程碑已删除", "success");
                reloadMilestones();
              };
            });
          }
          refreshButton.onclick = refreshMilestones;
          notice.textContent = "正在读取里程碑与任务状态…";
          refreshMilestones();
          const timer = setInterval(() => {
            if (!list.isConnected) {
              clearInterval(timer);
              window.removeEventListener("focus", refreshMilestones);
            } else if (!document.hidden) {
              refreshMilestones();
            }
          }, 5000);
          window.addEventListener("focus", refreshMilestones);
          tabBody.querySelector("#ms-add").onclick = async () => {
            const title = tabBody.querySelector("#ms-title").value.trim();
            const description = tabBody.querySelector("#ms-desc").value.trim();
            const target_date = tabBody.querySelector("#ms-date").value || null;
            if (!title) return showToast("请输入里程碑标题", "warning");
            await api.post(`/projects/${pid}/milestones`, {
              title,
              description,
              target_date,
              source_type: "custom",
            });
            showToast("自定义里程碑已添加", "success");
            reloadMilestones();
          };
          tabBody.querySelector("#ms-mark-btn").onclick = () => {
            const candidates = [
              ...tasksRes.items.map((t) => ({
                source_type: "task",
                source_id: t.id,
                title: t.title,
                meta: `任务 · ${t.status}${t.due_date ? ` · 截止 ${t.due_date}` : ""}`,
                icon: "✅",
              })),
              ...recsRes.items.map((r) => ({
                source_type: "record",
                source_id: r.id,
                title: r.title || r.excerpt || `工作记录 (${r.record_date})`,
                meta: `工作记录 · ${r.record_date}`,
                icon: "📝",
              })),
              ...timelineRes.items
                .filter((ev) => ev.event_type === "problem" || ev.event_type === "project_created")
                .map((ev) => ({
                  source_type: ev.source_type || "timeline",
                  source_id: ev.id,
                  title: ev.title,
                  meta: `${ev.event_type === "problem" ? "问题" : "时间线"} · ${formatTimeShort(ev.timestamp)}`,
                  icon: ev.event_type === "problem" ? "🐛" : "🕒",
                })),
            ];
            openModal({
              title: "🏁 从任务 / 记录 / 时间线标记里程碑",
              bodyHtml: `
                <div style="display:flex;gap:8px;margin-bottom:10px;flex-wrap:wrap">
                  <input id="msm-q" class="input" style="flex:1;min-width:180px" placeholder="搜索任务、记录、问题或时间线…" />
                  <select id="msm-type" class="select" style="width:120px">
                    <option value="">全部来源</option>
                    <option value="task">✅ 任务</option>
                    <option value="record">📝 工作记录</option>
                    <option value="problem">🐛 问题</option>
                    <option value="timeline">🕒 时间线</option>
                  </select>
                </div>
                <div id="msm-list" style="max-height:340px;overflow:auto"></div>
              `,
              footerHtml: `<button type="button" class="btn" id="msm-close">完成</button>`,
              onMount: (box, close) => {
                box.querySelector("#msm-close").onclick = close;
                const qEl = box.querySelector("#msm-q");
                const typeEl = box.querySelector("#msm-type");
                const listEl = box.querySelector("#msm-list");

                const renderCandList = () => {
                  const kw = qEl.value.trim().toLowerCase();
                  const st = typeEl.value;
                  const filtered = candidates.filter((c) => {
                    if (st && c.source_type !== st) return false;
                    if (kw && !`${c.title} ${c.meta}`.toLowerCase().includes(kw)) return false;
                    return true;
                  });
                  if (!filtered.length) {
                    listEl.innerHTML = `<div style="padding:16px;text-align:center;color:var(--color-text-muted);font-size:13px">暂无匹配的项目条目</div>`;
                    return;
                  }
                  listEl.innerHTML = filtered
                    .map((c) => {
                      const already = isMarkedMilestone(c.source_type, c.source_id);
                      return `
                        <div class="settings-row">
                          <div class="settings-row-main">
                            <div class="settings-row-title">${c.icon} <strong>${escapeHtml(c.title)}</strong></div>
                            <div class="settings-row-meta">${escapeHtml(c.meta)}</div>
                          </div>
                          <div class="settings-row-actions">
                            <button type="button" class="btn btn-sm ${already ? "" : "btn-primary"}" data-msm-pick="${escapeHtml(c.source_type)}" data-msm-id="${escapeHtml(c.source_id)}" data-msm-title="${escapeHtml(c.title)}" ${already ? "disabled" : ""}>
                              ${already ? "已为里程碑" : "设为里程碑"}
                            </button>
                          </div>
                        </div>`;
                    })
                    .join("");
                  listEl.querySelectorAll("[data-msm-pick]").forEach((pbtn) => {
                    pbtn.onclick = async () => {
                      pbtn.disabled = true;
                      pbtn.textContent = "标记中…";
                      try {
                        await api.post(`/projects/${pid}/milestones`, {
                          source_type: pbtn.dataset.msmPick,
                          source_id: pbtn.dataset.msmId,
                          title: pbtn.dataset.msmTitle,
                        });
                        msBySource.add(`${pbtn.dataset.msmPick}:${pbtn.dataset.msmId}`);
                        pbtn.classList.remove("btn-primary");
                        pbtn.textContent = "已为里程碑";
                        showToast("已标记为项目里程碑", "success");
                        await reloadMilestones();
                      } catch (err) {
                        pbtn.disabled = false;
                        pbtn.textContent = "设为里程碑";
                        showToast(err.message || "标记失败", "error");
                      }
                    };
                  });
                };

                qEl.oninput = renderCandList;
                typeEl.onchange = renderCandList;
                renderCandList();
              },
            });
          };
        } else if (activeTab === "knowledge") {
          tabBody.innerHTML = `
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:12px;flex-wrap:wrap">
              <span style="font-size:13px;color:var(--color-text-muted)">共 ${knowRes.items.length} 篇关联知识文档</span>
              <button class="btn btn-primary btn-sm" id="pk-manual-link-btn">🔗 手动关联知识文档</button>
            </div>
            ${
              knowRes.items.length
                ? knowRes.items
                    .map(
                      (a) => `
                  <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:8px 0;border-bottom:1px solid var(--color-border)">
                    <a href="#/knowledge/${a.id}" style="flex:1"><strong>${a.type === "memory" ? "🧠" : "📖"} ${escapeHtml(a.title)}</strong></a>
                    <div style="display:flex;gap:6px;align-items:center;flex-shrink:0">
                      <span class="badge">${escapeHtml(a.reading_status)}</span>
                      <button type="button" class="btn btn-sm" data-pk-unlink="${escapeHtml(a.id)}" data-role="${a.project_id === pid ? "owner" : "reference"}" data-pk-title="${escapeHtml(a.title)}">${a.project_id === pid ? "解除归属" : "取消引用"}</button>
                    </div>
                  </div>`
                    )
                    .join("")
                : "<p>该项目暂无关联长期记忆或技术资料，点击右上角「🔗 手动关联知识文档」添加。</p>"
            }
          `;
          tabBody.querySelector("#pk-manual-link-btn").onclick = () => {
            const linkedIds = new Set(knowRes.items.map((a) => a.id));
            let searchTimer = null;
            openModal({
              title: `🔗 手动关联知识文档到「${proj.name}」`,
              bodyHtml: `
                <div style="margin-bottom:10px">
                  <input id="pk-link-q" class="input" placeholder="搜索知识库文档或长期记忆标题…" />
                </div>
                <div id="pk-link-results" style="max-height:340px;overflow:auto">${skeletonLines(3)}</div>
              `,
              footerHtml: `<button type="button" class="btn" id="pk-link-close">完成</button>`,
              onMount: (box, close) => {
                box.querySelector("#pk-link-close").onclick = close;
                const qEl = box.querySelector("#pk-link-q");
                const resBox = box.querySelector("#pk-link-results");

                const loadKnowledgeCandidates = async () => {
                  const qs = new URLSearchParams({ page_size: "30" });
                  if (qEl.value.trim()) qs.set("q", qEl.value.trim());
                  const data = await api.get(`/knowledge/articles?${qs.toString()}`);
                  const list = data.items || [];
                  if (!list.length) {
                    resBox.innerHTML = `<div style="padding:16px;text-align:center;color:var(--color-text-muted);font-size:13px">未找到知识文档</div>`;
                    return;
                  }
                  resBox.innerHTML = list
                    .map((a) => {
                      const already = linkedIds.has(a.id);
                      return `
                        <div class="settings-row">
                          <div class="settings-row-main">
                            <div class="settings-row-title">${a.type === "memory" ? "🧠" : "📖"} <strong>${escapeHtml(a.title)}</strong> <span class="badge">${escapeHtml(a.reading_status)}</span></div>
                            <div class="settings-row-meta">${escapeHtml(a.type)} · ${(a.tags || []).map((t) => `#${escapeHtml(t)}`).join(" ")}</div>
                          </div>
                          <div class="settings-row-actions">
                            <button type="button" class="btn btn-sm ${already ? "" : "btn-primary"}" data-pk-pick="${a.id}" ${already ? "disabled" : ""}>
                              ${already ? "已关联" : a.project_id ? "+ 引用（保留原归属）" : "+ 归入当前项目"}
                            </button>
                          </div>
                        </div>`;
                    })
                    .join("");
                  resBox.querySelectorAll("[data-pk-pick]").forEach((pbtn) => {
                    pbtn.onclick = async () => {
                      const aid = pbtn.dataset.pkPick;
                      pbtn.disabled = true;
                      pbtn.textContent = "关联中…";
                      try {
                        await api.post(`/projects/${pid}/knowledge-links`, { article_id: aid });
                        linkedIds.add(aid);
                        pbtn.classList.remove("btn-primary");
                        pbtn.textContent = "已关联";
                        showToast("知识文档已关联到当前项目", "success");
                        await loadProjectHome(pid, "knowledge");
                      } catch (err) {
                        pbtn.disabled = false;
                        pbtn.textContent = "+ 关联";
                        showToast(err.message || "关联失败", "error");
                      }
                    };
                  });
                };

                qEl.addEventListener("input", () => {
                  clearTimeout(searchTimer);
                  searchTimer = setTimeout(loadKnowledgeCandidates, 180);
                });
                qEl.focus();
                loadKnowledgeCandidates();
              },
            });
          };
          tabBody.querySelectorAll("[data-pk-unlink]").forEach((btn) => {
            btn.onclick = async () => {
              const ok = await confirmDialog({
                title: "取消关联知识文档",
                message: `确定对「${btn.dataset.pkTitle || ""}」执行「${btn.textContent.trim()}」吗？文档和其他项目的关联会保留。`,
                confirmText: "确认取消关联",
              });
              if (!ok) return;
              try {
                await api.del(`/projects/${pid}/knowledge-links/${encodeURIComponent(btn.dataset.pkUnlink)}?expected_role=${btn.dataset.role}`);
                showToast("已取消知识文档关联", "info");
              } catch (err) {
                showToast(err.message, "error");
              }
              await loadProjectHome(pid, "knowledge");
            };
          });
        } else if (activeTab === "summary") {
          tabBody.innerHTML = `
            <div style="display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap">
              <button class="btn btn-primary btn-sm" id="gen-proj-sum">⚡ 自动汇总项目阶段总结</button>
              <button class="btn btn-sm" id="new-manual-sum">✍️ 手写并保存阶段总结</button>
            </div>
            <div id="proj-sum-out"></div>
            <h3>手写总结历史</h3>
            <div id="proj-sum-history">正在加载…</div>
          `;
          const history = tabBody.querySelector("#proj-sum-history");
          async function readSummaries() {
            try {
              const { items } = await api.get(`/projects/${pid}/summaries`);
              history.innerHTML = items.map(item => `<details class="card">
                <summary>${escapeHtml(item.title)} · ${escapeHtml(formatTimeShort(item.created_at))}</summary>
                <pre style="white-space:pre-wrap">${escapeHtml(item.content)}</pre>
              </details>`).join("") || "暂无手写总结";
            } catch (err) {
              history.textContent = err.message || "读取总结失败";
            }
          }
          readSummaries();
          tabBody.querySelector("#gen-proj-sum").onclick = async function () {
            if (this.disabled) return;
            this.disabled = true;
            try {
              const path = `/reports/project/${pid}/generate`;
              let rep = await api.post(path);
              if (rep.confirm_required) {
                if (!await confirmDialog({ title: "保留人工修改确认", message: rep.message, confirmText: "生成新版本" })) return;
                rep = await api.post(path + "?force_new_version=true");
              }
              if (!history.isConnected) return;
              tabBody.querySelector("#proj-sum-out").innerHTML = `<a href="#/reports/${encodeURIComponent(rep.id)}">查看报告、来源与版本</a><pre style="white-space:pre-wrap;background:var(--color-bg-secondary);padding:12px;border-radius:8px">${escapeHtml(rep.content)}</pre>`;
              showToast("项目总结已生成并保存到 reports", "success");
            } catch (err) { showToast(err.message || "阶段总结生成失败", "error"); }
            finally { this.disabled = false; }
          };
          tabBody.querySelector("#new-manual-sum").onclick = () => {
            openModal({
              title: "撰写项目阶段总结",
              bodyHtml: `
                <div class="form-group"><label class="form-label">总结标题 *</label><input id="msum-title" class="input" placeholder="例如：阶段三验收总结" /></div>
                <div class="form-group"><label class="form-label">Markdown 正文</label><textarea id="msum-content" class="textarea" rows="6"></textarea></div>
              `,
              footerHtml: `<button class="btn btn-primary" id="msum-save">保存总结</button>`,
              onMount: (box, close) => {
                box.querySelector("#msum-save").onclick = async () => {
                  const title = box.querySelector("#msum-title").value.trim();
                  const content = box.querySelector("#msum-content").value;
                  if (!title) return showToast("请输入标题", "warning");
                  const saved = await api.post(`/projects/${pid}/summaries`, { title, content });
                  close();
                  tabBody.querySelector("#proj-sum-out").innerHTML = `<div class="card"><strong>${escapeHtml(saved.title)}</strong><div style="font-size:12px;color:var(--color-text-muted)">文件: ${escapeHtml(saved.file_path)}</div><pre style="white-space:pre-wrap;margin-top:8px">${escapeHtml(saved.content)}</pre></div>`;
                  await readSummaries();
                  showToast("阶段总结已保存", "success");
                };
              },
            });
          };
        }
      };

      renderTabs();
    } catch (err) {
      if (version !== detailGeneration || selectedId !== pid) return;
      home.innerHTML = `<div class="card">加载项目详情失败: ${escapeHtml(err.message)}</div>`;
    }
  }

  await loadProjects();
  if (selectedId) await loadProjectHome(selectedId, query?.get?.("tab")==="plan" ? "plan" : "overview");
}
