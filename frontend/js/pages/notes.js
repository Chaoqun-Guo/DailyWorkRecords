import { api } from "../api.js";
import { renderKnowledgeGraph } from "../components/graph-view.js";
import { confirmDialog, openModal } from "../components/modal.js";
import { renderPagination } from "../components/pagination.js";
import { emptyState, skeletonLines } from "../components/skeleton.js";
import { showToast } from "../components/toast.js";
import { mountMarkdownEditor } from "../markdown-editor.js";
import { mountEntityActions } from "../plugin-loader.js";
import { refreshLookups, store } from "../state.js";
import { authMediaUrl, entityHref, escapeHtml, isSpeechSupported, startVoiceDictation, todayISO } from "../utils.js";
import { openCreateShareModal } from "./share.js";

const BUILTIN_TEMPLATES = {
  meeting: { name: "会议纪要", content: "## 会议主题\n\n## 参与人与结论\n\n- \n\n## 待办跟进\n\n- [ ] " },
  debug: { name: "排查记录", content: "## 现象描述\n\n## 排查过程\n\n## 结论\n\n" },
  daily_thought: { name: "每日思考", content: "## 今日思考\n\n## 收获与改进\n\n" },
};

const CUSTOM_TPL_KEY = "worklog_custom_templates";

function getAllTemplates() {
  let custom = {};
  try {
    custom = JSON.parse(localStorage.getItem(CUSTOM_TPL_KEY) || "{}");
  } catch (_) {}
  return { ...BUILTIN_TEMPLATES, ...custom };
}

function saveCustomTemplate(name, content) {
  let custom = {};
  try {
    custom = JSON.parse(localStorage.getItem(CUSTOM_TPL_KEY) || "{}");
  } catch (_) {}
  const key = `custom_${Date.now()}`;
  custom[key] = { name, content, custom: true };
  localStorage.setItem(CUSTOM_TPL_KEY, JSON.stringify(custom));
}

function deleteCustomTemplate(key) {
  try {
    const custom = JSON.parse(localStorage.getItem(CUSTOM_TPL_KEY) || "{}");
    delete custom[key];
    localStorage.setItem(CUSTOM_TPL_KEY, JSON.stringify(custom));
  } catch (_) {}
}

export async function renderNotes(container, { param, query }) {
  const reqTab = query?.get("view") || query?.get("tab") || "";
  let activeTab = ["all", "inbox", "today", "trash"].includes(reqTab) ? reqTab : "all"; // all | inbox | today | trash
  let filterProject = "";
  let filterTag = "";
  let filterType = "";
  let page = 1;
  const pageSize = 20;
  let selectedId = param || "";
  let selectedIds = new Set();
  let items = [];
  let speechHandle = null;

  container.innerHTML = `
    <div class="card" style="margin-bottom:16px">
      <div style="display:flex;gap:8px;margin-bottom:8px;flex-wrap:wrap">
        <input id="note-quick-title" class="input" style="flex:1;min-width:180px" placeholder="记录标题（留空则进入 Inbox）" />
        <select id="note-template-sel" class="select" style="width:140px">
          <option value="">套用模板…</option>
        </select>
        <button id="note-template-mgr" class="btn btn-sm" title="保存或管理自定义模板">模板管理</button>
        <input id="note-quick-date" type="date" class="input" style="width:150px" value="${todayISO()}" title="记录日期（支持补记）" />
        <button id="note-voice-btn" class="btn btn-sm" ${isSpeechSupported() ? "" : "disabled title='浏览器不支持语音转文字'"}>🎤 语音</button>
      </div>
      <textarea id="note-quick-body" class="textarea" rows="3" placeholder="快速记录工作进展、代码片段、想法… 支持 #标签 和 [[双向链接]]"></textarea>
      <div style="display:flex;gap:8px;margin-top:8px;align-items:center;flex-wrap:wrap;justify-content:space-between">
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <select id="note-quick-proj" class="select" style="width:145px">
            <option value="">关联项目</option>
            ${store.projects.map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join("")}
          </select>
          <select id="note-quick-task" class="select" style="width:145px">
            <option value="">关联任务</option>
            ${store.tasks.map((t) => `<option value="${t.id}">${escapeHtml(t.title)}</option>`).join("")}
          </select>
          <select id="note-quick-prob" class="select" style="width:145px">
            <option value="">关联问题</option>
            ${store.problems.map((pr) => `<option value="${pr.id}">${escapeHtml(pr.title)}</option>`).join("")}
          </select>
          <select id="note-quick-type" class="select" style="width:115px">
            <option value="note">笔记 note</option>
            <option value="log">日志 log</option>
            <option value="snippet">片段 snippet</option>
            <option value="meeting">会议 meeting</option>
            <option value="idea">想法 idea</option>
          </select>
          <input id="note-quick-tags" class="input" style="width:150px" placeholder="标签，逗号分隔" />
        </div>
        <button id="note-quick-send" class="btn btn-primary btn-sm">保存记录</button>
      </div>
    </div>

    <div class="split-3">
      <div class="card">
        <div class="nav-list" id="notes-tab-list" style="margin-bottom:12px">
          <button class="nav-item ${activeTab === "all" ? "active" : ""}" data-ntab="all">📝 全部记录</button>
          <button class="nav-item ${activeTab === "inbox" ? "active" : ""}" data-ntab="inbox">📥 Inbox 收件箱</button>
          <button class="nav-item ${activeTab === "today" ? "active" : ""}" data-ntab="today">📅 今日记录</button>
          <button class="nav-item ${activeTab === "trash" ? "active" : ""}" data-ntab="trash">🗑 回收站</button>
        </div>
        <div class="form-group">
          <label class="form-label">项目筛选</label>
          <select id="nf-proj" class="select">
            <option value="">全部项目</option>
            ${store.projects.map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join("")}
          </select>
        </div>
        <div class="form-group">
          <label class="form-label">标签筛选</label>
          <select id="nf-tag" class="select">
            <option value="">全部标签</option>
            ${store.tags.map((t) => `<option value="${escapeHtml(t.name)}">${escapeHtml(t.name)}</option>`).join("")}
          </select>
        </div>
        <div class="form-group" style="margin-bottom:0">
          <label class="form-label">类型筛选</label>
          <select id="nf-type" class="select">
            <option value="">全部类型</option>
            <option value="note">note</option>
            <option value="log">log</option>
            <option value="snippet">snippet</option>
            <option value="meeting">meeting</option>
            <option value="idea">idea</option>
            <option value="inbox">inbox</option>
          </select>
        </div>
      </div>

      <div>
        <div id="batch-bar" class="card hidden" style="margin-bottom:8px;padding:8px 12px;display:flex;gap:6px;flex-wrap:wrap;align-items:center">
          <span id="batch-count" style="font-size:12px;font-weight:600">已选 0 项</span>
          <button class="btn btn-sm" id="batch-organize-btn">批量整理</button>
          <button class="btn btn-sm btn-danger" id="batch-del-btn">批量删除</button>
        </div>
        <div id="notes-list-panel" class="list-panel">${skeletonLines(4)}</div>
        <div id="notes-pagination"></div>
      </div>

      <div id="notes-detail-panel" class="card">
        ${emptyState("👈", "选择左侧工作记录查看或编辑详情")}
      </div>
    </div>
  `;

  function refreshTemplateSelect() {
    const sel = container.querySelector("#note-template-sel");
    const all = getAllTemplates();
    sel.innerHTML = `<option value="">套用模板…</option>` + Object.entries(all)
      .map(([k, v]) => `<option value="${escapeHtml(k)}">${escapeHtml(v.name)}</option>`)
      .join("");
  }
  refreshTemplateSelect();

  container.querySelector("#note-template-sel").onchange = (e) => {
    const key = e.target.value;
    const all = getAllTemplates();
    if (key && all[key]) {
      container.querySelector("#note-quick-body").value = all[key].content;
    }
  };

  container.querySelector("#note-template-mgr").onclick = () => {
    const renderTplModal = () => {
      const all = getAllTemplates();
      const customEntries = Object.entries(all).filter(([, v]) => v.custom);
      openModal({
        title: "记录模板管理",
        bodyHtml: `
          <div class="form-group">
            <label class="form-label">将当前输入框内容另存为模板</label>
            <div style="display:flex;gap:8px">
              <input id="tpl-name" class="input" placeholder="输入模板名称…" />
              <button class="btn btn-primary btn-sm" id="tpl-save-btn">保存模板</button>
            </div>
          </div>
          <div style="margin-top:14px">
            <strong style="font-size:12px">自定义模板 (${customEntries.length})</strong>
            ${
              customEntries.length
                ? customEntries
                    .map(
                      ([k, v]) => `
                    <div style="display:flex;justify-content:space-between;align-items:center;padding:6px 0;border-bottom:1px solid var(--color-border)">
                      <span>${escapeHtml(v.name)}</span>
                      <button class="btn btn-sm btn-danger" data-del-tpl="${escapeHtml(k)}">删除</button>
                    </div>`
                    )
                    .join("")
                : `<p style="font-size:12px;color:var(--color-text-muted)">暂无自定义模板</p>`
            }
          </div>
        `,
        onMount: (box) => {
          box.querySelector("#tpl-save-btn").onclick = () => {
            const name = box.querySelector("#tpl-name").value.trim();
            const content = container.querySelector("#note-quick-body").value;
            if (!name || !content.trim()) {
              return showToast("请先填写模板名称及上方输入框正文", "warning");
            }
            saveCustomTemplate(name, content);
            refreshTemplateSelect();
            showToast("模板已保存", "success");
            renderTplModal();
          };
          box.querySelectorAll("[data-del-tpl]").forEach((btn) => {
            btn.onclick = () => {
              deleteCustomTemplate(btn.dataset.delTpl);
              refreshTemplateSelect();
              renderTplModal();
            };
          });
        },
      });
    };
    renderTplModal();
  };

  container.querySelector("#note-voice-btn").onclick = () => {
    const btn = container.querySelector("#note-voice-btn");
    const ta = container.querySelector("#note-quick-body");
    if (speechHandle) {
      speechHandle.stop();
      speechHandle = null;
      btn.textContent = "🎤 语音";
      return;
    }
    const baseText = ta.value;
    btn.textContent = "⏹ 停止";
    speechHandle = startVoiceDictation({
      onResult: (txt) => {
        ta.value = baseText ? `${baseText}\n${txt}` : txt;
      },
      onEnd: () => {
        speechHandle = null;
        btn.textContent = "🎤 语音";
      },
      onError: (msg) => {
        speechHandle = null;
        btn.textContent = "🎤 语音";
        showToast(msg, "warning");
      },
    });
  };

  container.querySelector("#note-quick-send").onclick = async () => {
    const title = container.querySelector("#note-quick-title").value.trim();
    const content = container.querySelector("#note-quick-body").value;
    const project_id = container.querySelector("#note-quick-proj").value || null;
    const task_id = container.querySelector("#note-quick-task").value || null;
    const problem_id = container.querySelector("#note-quick-prob").value || null;
    const type = container.querySelector("#note-quick-type").value;
    const record_date = container.querySelector("#note-quick-date").value || todayISO();
    const tags = container.querySelector("#note-quick-tags").value
      .split(/[,，]/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (!title && !content.trim()) {
      showToast("请输入标题或正文", "warning");
      return;
    }
    const isInbox = !title && !project_id && !task_id && !problem_id;
    try {
      const created = await api.post("/records", {
        title,
        content,
        type: isInbox ? "inbox" : type,
        project_id,
        task_id,
        problem_id,
        record_date,
        tags,
        source: isInbox ? "inbox" : record_date !== todayISO() ? "backfill" : "manual",
        status: isInbox ? "inbox" : "active",
      });
      container.querySelector("#note-quick-title").value = "";
      container.querySelector("#note-quick-body").value = "";
      container.querySelector("#note-quick-tags").value = "";
      selectedId = created.id;
      await refreshLookups();
      showToast(isInbox ? "已捕获到 Inbox" : "记录已保存", "success");
      page = 1;
      await loadList();
      await loadDetail(created.id);
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  async function loadList() {
    const listPanel = container.querySelector("#notes-list-panel");
    const pagEl = container.querySelector("#notes-pagination");
    selectedIds.clear();
    updateBatchBar();
    try {
      if (activeTab === "trash") {
        const res = await api.get(`/records/trash?page=${page}&page_size=${pageSize}`);
        items = res.items;
        renderPagination(pagEl, {
          page,
          pageSize,
          total: res.total,
          onPageChange: (p) => { page = p; loadList(); },
        });
        if (!items.length) {
          listPanel.innerHTML = emptyState("🗑", "回收站为空");
          return;
        }
        const entityTypeLabels = {
          record: "工作记录",
          task: "任务",
          project: "项目",
          problem: "问题",
          knowledge: "知识文档",
        };
        listPanel.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;padding:8px 10px;border-bottom:1px solid var(--color-border)">
            <span style="font-size:12px;color:var(--color-text-secondary)">回收站共 ${res.total} 项（含记录、任务、项目、问题与知识文档）</span>
            <button class="btn btn-sm btn-danger" id="trash-empty-all">🧹 清空回收站</button>
          </div>` + items
          .map(
            (it) => `
          <div class="list-item" data-trash-id="${it.id}" data-etype="${it.entity_type}">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
              <strong><span class="badge">${escapeHtml(entityTypeLabels[it.entity_type] || it.entity_type)}</span> ${escapeHtml(it.title || it.id.slice(0, 8))}</strong>
              <div style="display:flex;gap:4px">
                <button class="btn btn-sm" data-restore-type="${it.entity_type}" data-restore-id="${it.id}">恢复</button>
                <button class="btn btn-sm btn-danger" data-perm-type="${it.entity_type}" data-perm-id="${it.id}">彻底删除</button>
              </div>
            </div>
            <div style="font-size:11px;color:var(--color-text-muted)">删除于: ${escapeHtml((it.deleted_at || "").slice(0, 16))}</div>
          </div>`
          )
          .join("");

        listPanel.querySelector("#trash-empty-all").onclick = async () => {
          const ok = await confirmDialog({
            title: "清空全部回收站",
            message: "将永久删除回收站内所有工作记录、任务、项目、问题及知识文档与版本快照，不可恢复。",
            confirmText: "清空全部",
            dangerLevel: "high",
            requireWord: "DELETE",
          });
          if (!ok) return;
          const clr = await api.del("/backup/trash/cleanup?older_than_days=0");
          await refreshLookups();
          showToast(`已彻底清理 ${clr.removed} 项回收站条目`, "info");
          page = 1;
          loadList();
        };

        listPanel.querySelectorAll("[data-restore-id]").forEach((btn) => {
          btn.onclick = async (e) => {
            e.stopPropagation();
            await api.post(`/trash/${btn.dataset.restoreType}/${btn.dataset.restoreId}/restore`);
            await refreshLookups();
            showToast("已恢复", "success");
            loadList();
          };
        });
        listPanel.querySelectorAll("[data-perm-id]").forEach((btn) => {
          btn.onclick = async (e) => {
            e.stopPropagation();
            const ok = await confirmDialog({
              title: "永久删除确认",
              message: "此操作将彻底从磁盘删除 Markdown 文件与版本历史，不可恢复。",
              confirmText: "永久删除",
              dangerLevel: "high",
              requireWord: "DELETE",
            });
            if (!ok) return;
            await api.del(`/trash/${btn.dataset.permType}/${btn.dataset.permId}/permanent`);
            showToast("已彻底删除", "info");
            loadList();
          };
        });
        return;
      }

      const qs = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
      if (activeTab === "inbox") qs.set("status", "inbox");
      if (activeTab === "today") {
        qs.set("start_date", todayISO());
        qs.set("end_date", todayISO());
      }
      if (filterProject) qs.set("project_id", filterProject);
      if (filterTag) qs.set("tag", filterTag);
      if (filterType) qs.set("type", filterType);

      const res = await api.get(`/records?${qs.toString()}`);
      items = res.items;
      renderPagination(pagEl, {
        page,
        pageSize,
        total: res.total,
        onPageChange: (p) => { page = p; loadList(); },
      });
      if (!items.length) {
        listPanel.innerHTML = emptyState(
          activeTab === "inbox" ? "✅" : "📝",
          activeTab === "inbox" ? "Inbox 已清空，所有记录均已整理" : "暂无工作记录"
        );
        return;
      }

      listPanel.innerHTML = items
        .map(
          (r) => `
        <div class="list-item ${r.id === selectedId ? "selected" : ""}" data-rec-id="${r.id}">
          <div style="display:flex;align-items:flex-start;gap:8px">
            <input type="checkbox" data-check-id="${r.id}" style="margin-top:4px" />
            <div style="flex:1;min-width:0">
              <div style="display:flex;justify-content:space-between;gap:6px">
                <strong style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeHtml(r.title || r.excerpt || "Inbox 碎片")}</strong>
                ${r.status === "inbox" ? `<span class="badge badge-warning">Inbox</span>` : `<span class="badge">${escapeHtml(r.type)}</span>`}
              </div>
              <div style="font-size:12px;color:var(--color-text-secondary);margin-top:4px">
                ${escapeHtml(r.record_date)} ${r.project_name ? `· ${escapeHtml(r.project_name)}` : ""}
              </div>
            </div>
          </div>
        </div>`
        )
        .join("");

      listPanel.querySelectorAll("[data-check-id]").forEach((cb) => {
        cb.onclick = (e) => e.stopPropagation();
        cb.onchange = () => {
          if (cb.checked) selectedIds.add(cb.dataset.checkId);
          else selectedIds.delete(cb.dataset.checkId);
          updateBatchBar();
        };
      });

      listPanel.querySelectorAll("[data-rec-id]").forEach((el) => {
        el.onclick = () => {
          selectedId = el.dataset.recId;
          listPanel.querySelectorAll(".list-item").forEach((x) =>
            x.classList.toggle("selected", x.dataset.recId === selectedId)
          );
          loadDetail(selectedId);
        };
      });
    } catch (err) {
      listPanel.innerHTML = `<div class="card">加载失败: ${escapeHtml(err.message)}</div>`;
    }
  }

  function updateBatchBar() {
    const bar = container.querySelector("#batch-bar");
    const cnt = container.querySelector("#batch-count");
    bar.classList.toggle("hidden", selectedIds.size === 0);
    cnt.textContent = `已选 ${selectedIds.size} 项`;
  }

  container.querySelector("#batch-del-btn").onclick = async () => {
    const ok = await confirmDialog({
      title: "批量删除",
      message: `确认将选中的 ${selectedIds.size} 条记录移入回收站？`,
      confirmText: "移入回收站",
    });
    if (!ok) return;
    await api.post("/records/batch", { ids: Array.from(selectedIds), action: "delete", payload: {} });
    showToast("已批量移入回收站", "success");
    loadList();
  };

  container.querySelector("#batch-organize-btn").onclick = () => {
    openModal({
      title: `批量整理 (${selectedIds.size} 条)`,
      bodyHtml: `
        <div class="form-group">
          <label class="form-label">归属项目</label>
          <select id="bo-proj" class="select">
            <option value="">不修改</option>
            ${store.projects.map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join("")}
          </select>
        </div>
        <div class="form-group">
          <label class="form-label">追加标签（逗号分隔）</label>
          <input id="bo-tags" class="input" placeholder="标签A, 标签B" />
        </div>
      `,
      footerHtml: `<button class="btn btn-primary" id="bo-ok">应用批量整理</button>`,
      onMount: (box, close) => {
        box.querySelector("#bo-ok").onclick = async () => {
          const ids = Array.from(selectedIds);
          const pid = box.querySelector("#bo-proj").value || null;
          const tags = box.querySelector("#bo-tags").value.split(/[,，]/).map((s) => s.trim()).filter(Boolean);
          await api.post("/records/batch", { ids, action: "organize", payload: { project_id: pid } });
          if (tags.length) {
            await api.post("/records/batch", { ids, action: "add_tags", payload: { tags } });
          }
          close();
          showToast("批量整理完成", "success");
          loadList();
        };
      },
    });
  };

  async function loadDetail(id) {
    const detail = container.querySelector("#notes-detail-panel");
    detail.innerHTML = skeletonLines(5);
    try {
      const rec = await api.get(`/records/${id}`);
      detail.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:10px;flex-wrap:wrap">
          <input id="det-title" class="input" style="flex:1;font-weight:700" value="${escapeHtml(rec.title)}" placeholder="记录标题" />
          <div style="display:flex;gap:6px">
            ${rec.status === "inbox" ? `<button class="btn btn-primary btn-sm" id="det-classify">整理归档</button>` : ""}
            <button class="btn btn-sm" id="det-ai-tags" title="LLM 辅助建议标签">🤖 AI 标签</button>
            <button class="btn btn-sm" id="det-share" title="创建只读分享链接">🔗 分享</button>
            <button class="btn btn-sm" id="det-versions">版本历史</button>
            <span id="det-plugin-actions" style="display:contents"></span>
            <button class="btn btn-sm btn-danger" id="det-del">删除</button>
          </div>
        </div>
        <div style="display:flex;gap:8px;margin-bottom:10px;flex-wrap:wrap">
          <select id="det-proj" class="select" style="width:140px">
            <option value="">无关联项目</option>
            ${store.projects
              .map(
                (p) =>
                  `<option value="${p.id}" ${rec.project_id === p.id ? "selected" : ""}>${escapeHtml(p.name)}</option>`
              )
              .join("")}
          </select>
          <select id="det-task" class="select" style="width:140px">
            <option value="">无关联任务</option>
            ${store.tasks
              .map(
                (t) =>
                  `<option value="${t.id}" ${rec.task_id === t.id ? "selected" : ""}>${escapeHtml(t.title)}</option>`
              )
              .join("")}
          </select>
          <select id="det-prob" class="select" style="width:140px">
            <option value="">无关联问题</option>
            ${store.problems
              .map(
                (pr) =>
                  `<option value="${pr.id}" ${rec.problem_id === pr.id ? "selected" : ""}>${escapeHtml(pr.title)}</option>`
              )
              .join("")}
          </select>
          <input id="det-date" type="date" class="input" style="width:145px" value="${escapeHtml(rec.record_date)}" />
          <input id="det-tags" class="input" style="flex:1;min-width:120px" value="${escapeHtml((rec.tags || []).join(", "))}" placeholder="标签，逗号分隔" />
        </div>
        <div id="det-editor-mount"></div>
        <div style="margin-top:12px">
          <div style="font-size:12px;color:var(--color-text-muted);margin-bottom:4px">文件: <code>${escapeHtml(rec.file_path)}</code></div>
          ${
            rec.attachments?.length
              ? `<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px">
                  ${rec.attachments
                    .map(
                      (a) => `
                    <div class="tag-pill" style="gap:6px;padding:4px 8px">
                      ${
                        a.mime_type.startsWith("image/")
                          ? `<a href="${authMediaUrl(a.url)}" target="_blank"><img src="${authMediaUrl(a.url)}" style="height:44px;border-radius:4px" /></a>`
                          : `<a href="${authMediaUrl(a.url)}" target="_blank">📎 ${escapeHtml(a.original_name)}</a>`
                      }
                      <button class="icon-btn" data-del-att="${a.id}" title="删除附件">✕</button>
                    </div>`
                    )
                    .join("")}
                </div>`
              : ""
          }
          ${
            rec.backlinks?.length
              ? `<div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--color-border)">
                  <strong style="font-size:12px">反向链接 (${rec.backlinks.length})</strong>
                  <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:4px">
                    ${rec.backlinks
                      .map(
                        (b) => `<a href="${entityHref(b.source_type, b.source_id)}" class="tag-pill" style="color:var(--color-primary)">← ${escapeHtml(b.title)}</a>`
                      )
                      .join("")}
                  </div>
                </div>`
              : ""
          }
          <details open class="local-graph-card">
            <summary class="local-graph-header">
              <strong>🕸️ 关系预览（1 跳图谱）</strong>
              <a href="#/knowledge/graph?center=${encodeURIComponent(`record:${id}`)}" class="btn btn-sm btn-ghost">在全局图谱中查看 →</a>
            </summary>
            <div id="det-local-graph"></div>
          </details>
        </div>
      `;

      const saveAll = async (newContent) => {
        const tags = detail.querySelector("#det-tags").value.split(/[,，]/).map((s) => s.trim()).filter(Boolean);
        await api.put(`/records/${id}`, {
          title: detail.querySelector("#det-title").value.trim(),
          content: newContent,
          project_id: detail.querySelector("#det-proj").value || "",
          task_id: detail.querySelector("#det-task").value || "",
          problem_id: detail.querySelector("#det-prob").value || "",
          record_date: detail.querySelector("#det-date").value,
          tags,
        });
        await refreshLookups();
        loadList();
      };
      mountEntityActions(detail.querySelector("#det-plugin-actions"), "record", rec);

      const ed = mountMarkdownEditor(detail.querySelector("#det-editor-mount"), {
        initialValue: rec.content,
        onSave: saveAll,
        onAttachmentUploaded: async (att) => {
          const attIds = [...(rec.attachments || []).map((a) => a.id), att.id];
          await api.put(`/records/${id}`, { attachments: attIds });
          loadDetail(id);
        },
      });

      detail.querySelector("#det-title").onchange = () => ed.saveNow();
      detail.querySelector("#det-proj").onchange = () => ed.saveNow();
      detail.querySelector("#det-task").onchange = () => ed.saveNow();
      detail.querySelector("#det-prob").onchange = () => ed.saveNow();
      detail.querySelector("#det-date").onchange = () => ed.saveNow();
      detail.querySelector("#det-tags").onchange = () => ed.saveNow();

      detail.querySelector("#det-ai-tags").onclick = async () => {
        const res = await api.post("/knowledge/llm/assist", {
          action: "suggest_tags",
          content: `${detail.querySelector("#det-title").value}\n${ed.getValue()}`,
        });
        if (!res.available || !Array.isArray(res.result)) {
          showToast(res.message || "LLM 服务未配置", "info");
          return;
        }
        const cur = detail.querySelector("#det-tags").value.split(/[,，]/).map((s) => s.trim()).filter(Boolean);
        const merged = Array.from(new Set([...cur, ...res.result]));
        detail.querySelector("#det-tags").value = merged.join(", ");
        await ed.saveNow();
        showToast(`AI 已建议标签: ${res.result.join(", ")}`, "success");
      };

      detail.querySelector("#det-share").onclick = () => {
        openCreateShareModal({
          entityType: "record",
          entityId: id,
          title: detail.querySelector("#det-title")?.value.trim() || rec.title || `工作记录 (${rec.record_date})`,
        });
      };

      detail.querySelectorAll("[data-del-att]").forEach((btn) => {
        btn.onclick = async () => {
          const ok = await confirmDialog({
            title: "删除附件",
            message: "确认从磁盘永久删除此附件？",
            confirmText: "删除附件",
            dangerLevel: "medium",
          });
          if (!ok) return;
          await api.del(`/attachments/${btn.dataset.delAtt}`);
          showToast("附件已删除", "success");
          loadDetail(id);
        };
      });

      detail.querySelector("#det-classify")?.addEventListener("click", async () => {
        const tags = detail.querySelector("#det-tags").value.split(/[,，]/).map((s) => s.trim()).filter(Boolean);
        await api.post(`/records/${id}/classify`, {
          title: detail.querySelector("#det-title").value.trim(),
          type: rec.type === "inbox" ? "note" : rec.type,
          project_id: detail.querySelector("#det-proj").value || null,
          task_id: detail.querySelector("#det-task").value || null,
          problem_id: detail.querySelector("#det-prob").value || null,
          tags,
        });
        showToast("Inbox 记录已整理归档", "success");
        loadList();
        loadDetail(id);
      });

      detail.querySelector("#det-del").onclick = async () => {
        const ok = await confirmDialog({
          title: "确认删除",
          message: "记录将移入回收站，可在回收站中随时恢复。",
          confirmText: "移入回收站",
        });
        if (!ok) return;
        await api.del(`/records/${id}`);
        showToast("已移入回收站", "success");
        selectedId = "";
        detail.innerHTML = emptyState("📝", "记录已移入回收站");
        loadList();
      };

      detail.querySelector("#det-versions").onclick = async () => {
        const vRes = await api.get(`/records/${id}/versions`);
        openModal({
          title: "记录版本历史",
          bodyHtml: vRes.items.length
            ? vRes.items
                .map(
                  (v) => `
                <div class="card" style="margin-bottom:8px">
                  <div style="display:flex;justify-content:space-between;align-items:center">
                    <strong>v${v.version_number} · ${escapeHtml(v.title || "")}</strong>
                    <button class="btn btn-sm btn-primary" data-rb="${v.version_number}">回滚此版本</button>
                  </div>
                  <div style="font-size:12px;color:var(--color-text-muted)">${escapeHtml(v.created_at)}</div>
                  <pre style="margin-top:6px;white-space:pre-wrap;font-size:12px;background:var(--color-bg-secondary);padding:8px;border-radius:4px">${escapeHtml((v.content || "").slice(0, 300))}</pre>
                </div>`
                )
                .join("")
            : "<p>暂无历史版本快照（修改标题或正文后自动生成）</p>",
          onMount: (box, close) => {
            box.querySelectorAll("[data-rb]").forEach((btn) => {
              btn.onclick = async () => {
                await api.post(`/records/${id}/versions/${btn.dataset.rb}/rollback`);
                close();
                showToast(`已回滚至 v${btn.dataset.rb}`, "success");
                loadDetail(id);
              };
            });
          },
        });
      };

      renderKnowledgeGraph(detail.querySelector("#det-local-graph"), {
        centerType: "record",
        centerId: id,
        depth: 1,
        compact: true,
        height: 230,
      });
    } catch (err) {
      detail.innerHTML = `<div class="empty-state">加载详情失败: ${escapeHtml(err.message)}</div>`;
    }
  }

  container.querySelectorAll("[data-ntab]").forEach((btn) => {
    btn.onclick = () => {
      activeTab = btn.dataset.ntab;
      page = 1;
      container.querySelectorAll("[data-ntab]").forEach((b) => b.classList.toggle("active", b === btn));
      loadList();
    };
  });
  container.querySelector("#nf-proj").onchange = (e) => { filterProject = e.target.value; page = 1; loadList(); };
  container.querySelector("#nf-tag").onchange = (e) => { filterTag = e.target.value; page = 1; loadList(); };
  container.querySelector("#nf-type").onchange = (e) => { filterType = e.target.value; page = 1; loadList(); };

  await loadList();
  if (selectedId) {
    await loadDetail(selectedId);
  }
}
