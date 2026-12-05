import { api } from "../api.js";
import { confirmDialog, openModal } from "../components/modal.js";
import { emptyState, skeletonLines } from "../components/skeleton.js";
import { showToast } from "../components/toast.js";
import { mountMarkdownEditor } from "../markdown-editor.js";
import { mountEntityActions } from "../plugin-loader.js";
import { refreshLookups } from "../state.js";
import { escapeHtml, formatTimeShort } from "../utils.js";

export async function renderProjects(container, { param }) {
  let selectedId = param || "";
  let filterStatus = "";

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

  container.querySelector("#proj-create-btn").onclick = () => {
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
          <label class="form-label">简要描述</label>
          <textarea id="pm-desc" class="textarea" rows="3"></textarea>
        </div>
      `,
      footerHtml: `<button class="btn btn-primary" id="pm-save">创建项目</button>`,
      onMount: (box, close) => {
        box.querySelector("#pm-save").onclick = async () => {
          const name = box.querySelector("#pm-name").value.trim();
          const slug = box.querySelector("#pm-slug").value.trim() || null;
          const description = box.querySelector("#pm-desc").value;
          if (!name) return showToast("请输入项目名称", "warning");
          try {
            const p = await api.post("/projects", { name, slug, description });
            close();
            await refreshLookups();
            selectedId = p.id;
            showToast("项目创建成功", "success");
            await loadProjects();
            await loadProjectHome(p.id);
          } catch (err) {
            showToast(err.message, "error");
          }
        };
      },
    });
  };

  async function loadProjects() {
    const area = container.querySelector("#proj-list-area");
    const qs = filterStatus ? `?status=${filterStatus}` : "";
    const res = await api.get(`/projects${qs}`);
    if (!res.items.length) {
      area.innerHTML = emptyState("📁", "暂无项目");
      return;
    }
    area.innerHTML = `
      <div class="grid-2">
        ${res.items
          .map(
            (p) => `
          <div class="card" style="cursor:pointer;border-color:${p.id === selectedId ? "var(--color-primary)" : "var(--color-border)"}" data-proj-card="${p.id}">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
              <strong>📁 ${escapeHtml(p.name)}</strong>
              <span class="badge badge-${p.status}">${p.status}</span>
            </div>
            <p style="margin:0 0 8px;color:var(--color-text-secondary);font-size:13px">${escapeHtml(p.description || "暂无简介")}</p>
            <div style="display:flex;justify-content:space-between;font-size:12px;color:var(--color-text-muted);margin-bottom:4px">
              <span>任务 ${p.done_tasks}/${p.total_tasks} · 记录 ${p.total_records}</span>
              <span>${p.progress_percent}%</span>
            </div>
            <div class="progress-bar"><div class="progress-fill" style="width:${p.progress_percent}%"></div></div>
          </div>`
          )
          .join("")}
      </div>
    `;
    area.querySelectorAll("[data-proj-card]").forEach((card) => {
      card.onclick = () => {
        selectedId = card.dataset.projCard;
        loadProjects();
        loadProjectHome(selectedId);
      };
    });
  }

  async function loadProjectHome(pid) {
    const home = container.querySelector("#proj-home-area");
    home.innerHTML = skeletonLines(4);
    try {
      const [proj, tasksRes, recsRes, timelineRes, knowRes] = await Promise.all([
        api.get(`/projects/${pid}`),
        api.get(`/projects/${pid}/tasks`),
        api.get(`/projects/${pid}/records`),
        api.get(`/projects/${pid}/timeline`),
        api.get(`/knowledge/articles?project_id=${pid}&page_size=50`),
      ]);
      let activeTab = "overview";

      const renderTabs = () => {
        home.innerHTML = `
          <div class="card">
            <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:12px">
              <div>
                <h2 style="margin:0">${escapeHtml(proj.name)} <span class="badge badge-${proj.status}">${proj.status}</span></h2>
                <span style="font-size:12px;color:var(--color-text-muted)">目录: <code>${escapeHtml(proj.file_path)}</code></span>
              </div>
              <div style="display:flex;gap:8px">
                <select id="ph-status" class="select" style="width:120px">
                  ${["active", "paused", "completed", "archived"].map((s) => `<option value="${s}" ${proj.status === s ? "selected" : ""}>${s}</option>`).join("")}
                </select>
                <button class="btn btn-sm" id="ph-archive">归档</button>
                <span id="ph-plugin-actions" style="display:contents"></span>
                <button class="btn btn-sm btn-danger" id="ph-delete">删除</button>
              </div>
            </div>
            <div class="tabs">
              ${[
                ["overview", "主页文档"],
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

        home.querySelector("#ph-status").onchange = async (e) => {
          await api.put(`/projects/${pid}`, { status: e.target.value });
          showToast("项目状态已更新", "success");
          loadProjects();
          loadProjectHome(pid);
        };
        mountEntityActions(home.querySelector("#ph-plugin-actions"), "project", proj);
        home.querySelector("#ph-archive").onclick = async () => {
          await api.post(`/projects/${pid}/archive`);
          showToast("项目已归档", "success");
          loadProjects();
          loadProjectHome(pid);
        };
        home.querySelector("#ph-delete").onclick = async () => {
          const ok = await confirmDialog({
            title: "删除项目",
            message: "项目目录将整体移入回收站，可在回收站中恢复。",
            confirmText: "移入回收站",
          });
          if (!ok) return;
          await api.del(`/projects/${pid}`);
          await refreshLookups();
          selectedId = "";
          home.innerHTML = "";
          showToast("项目已移入回收站", "success");
          loadProjects();
        };
        home.querySelectorAll("[data-phtab]").forEach((btn) => {
          btn.onclick = () => {
            activeTab = btn.dataset.phtab;
            renderTabs();
          };
        });

        const tabBody = home.querySelector("#ph-tab-body");
        if (activeTab === "overview") {
          mountMarkdownEditor(tabBody, {
            initialValue: proj.content,
            onSave: async (val) => {
              await api.put(`/projects/${pid}`, { content: val });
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
                      <a href="#/tasks" class="btn btn-sm">看板</a>
                    </div>
                  </div>`
                    )
                    .join("")
                : "<p>该项目暂无任务</p>"
            }
          `;
          tabBody.querySelector("#pt-add").onclick = async () => {
            const title = tabBody.querySelector("#pt-title").value.trim();
            if (!title) return showToast("请输入任务标题", "warning");
            await api.post("/tasks", {
              title,
              priority: tabBody.querySelector("#pt-prio").value,
              due_date: tabBody.querySelector("#pt-due").value || null,
              project_id: pid,
            });
            await refreshLookups();
            showToast("项目任务已创建", "success");
            loadProjectHome(pid);
          };
          tabBody.querySelectorAll("[data-pt-status]").forEach((sel) => {
            sel.onchange = async () => {
              await api.patch(`/tasks/${sel.dataset.ptStatus}/status`, { status: sel.value });
              await refreshLookups();
              showToast("任务状态已更新", "success");
              loadProjects();
              loadProjectHome(pid);
            };
          });
        } else if (activeTab === "records") {
          tabBody.innerHTML = recsRes.items.length
            ? recsRes.items
                .map((r) => `<a href="#/notes/${r.id}" style="display:block;padding:8px 0;border-bottom:1px solid var(--color-border)"><strong>${escapeHtml(r.title || r.excerpt)}</strong> · <span style="color:var(--color-text-muted)">${r.record_date}</span></a>`)
                .join("")
            : "<p>该项目暂无关联记录</p>";
        } else if (activeTab === "timeline") {
          tabBody.innerHTML = timelineRes.items
            .map((ev) => `<div style="padding:6px 0;border-bottom:1px solid var(--color-border)"><strong>${escapeHtml(ev.title)}</strong> <span style="font-size:12px;color:var(--color-text-muted)">${formatTimeShort(ev.timestamp)}</span></div>`)
            .join("");
        } else if (activeTab === "milestones") {
          tabBody.innerHTML = `
            <div style="display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap">
              <input id="ms-title" class="input" style="flex:1;min-width:160px" placeholder="新增里程碑标题" />
              <input id="ms-desc" class="input" style="flex:1;min-width:160px" placeholder="里程碑说明（可选）" />
              <input id="ms-date" type="date" class="input" style="width:150px" />
              <button class="btn btn-primary btn-sm" id="ms-add">添加</button>
            </div>
            ${proj.milestones
              .map(
                (m) => `
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:8px 0;border-bottom:1px solid var(--color-border)">
                <div>
                  <div>${m.status === "completed" ? "✅" : "⏳"} <strong>${escapeHtml(m.title)}</strong> (${m.target_date || "无日期"})</div>
                  ${m.description ? `<div style="font-size:12px;color:var(--color-text-secondary);margin-left:22px">${escapeHtml(m.description)}</div>` : ""}
                </div>
                <div style="display:flex;gap:6px;flex-shrink:0">
                  <button class="btn btn-sm" data-ms-toggle="${m.id}" data-cur="${m.status}">${m.status === "completed" ? "标为待完成" : "标为完成"}</button>
                  <button class="btn btn-sm" data-ms-edit="${m.id}">编辑</button>
                  <button class="btn btn-sm btn-danger" data-ms-del="${m.id}" data-ms-title="${escapeHtml(m.title)}">删除</button>
                </div>
              </div>`
              )
              .join("")}
          `;
          const msMap = new Map(proj.milestones.map((m) => [m.id, m]));
          tabBody.querySelector("#ms-add").onclick = async () => {
            const title = tabBody.querySelector("#ms-title").value.trim();
            const description = tabBody.querySelector("#ms-desc").value.trim();
            const target_date = tabBody.querySelector("#ms-date").value || null;
            if (!title) return;
            await api.post(`/projects/${pid}/milestones`, { title, description, target_date });
            showToast("里程碑已添加", "success");
            loadProjectHome(pid);
          };
          tabBody.querySelectorAll("[data-ms-toggle]").forEach((btn) => {
            btn.onclick = async () => {
              const next = btn.dataset.cur === "completed" ? "pending" : "completed";
              await api.put(`/projects/${pid}/milestones/${btn.dataset.msToggle}`, { status: next });
              loadProjectHome(pid);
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
                    loadProjectHome(pid);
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
              loadProjectHome(pid);
            };
          });
        } else if (activeTab === "knowledge") {
          tabBody.innerHTML = knowRes.items.length
            ? knowRes.items
                .map(
                  (a) =>
                    `<a href="#/knowledge/${a.id}" style="display:flex;justify-content:space-between;padding:8px 0;border-bottom:1px solid var(--color-border)"><strong>${a.type === "memory" ? "🧠" : "📖"} ${escapeHtml(a.title)}</strong><span class="badge">${escapeHtml(a.reading_status)}</span></a>`
                )
                .join("")
            : "<p>该项目暂无关联长期记忆或技术资料</p>";
        } else if (activeTab === "summary") {
          tabBody.innerHTML = `
            <div style="display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap">
              <button class="btn btn-primary btn-sm" id="gen-proj-sum">⚡ 自动汇总项目阶段总结</button>
              <button class="btn btn-sm" id="new-manual-sum">✍️ 手写并保存阶段总结</button>
            </div>
            <div id="proj-sum-out"></div>
          `;
          tabBody.querySelector("#gen-proj-sum").onclick = async () => {
            const rep = await api.post(`/reports/project/${pid}/generate`);
            tabBody.querySelector("#proj-sum-out").innerHTML = `<pre style="white-space:pre-wrap;background:var(--color-bg-secondary);padding:12px;border-radius:8px">${escapeHtml(rep.content)}</pre>`;
            showToast("项目总结已生成并保存到 reports", "success");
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
                  showToast("阶段总结已保存", "success");
                };
              },
            });
          };
        }
      };

      renderTabs();
    } catch (err) {
      home.innerHTML = `<div class="card">加载项目详情失败: ${escapeHtml(err.message)}</div>`;
    }
  }

  container.querySelector("#proj-status-filter").onchange = (e) => {
    filterStatus = e.target.value;
    loadProjects();
  };

  await loadProjects();
  if (selectedId) await loadProjectHome(selectedId);
}
