import { defaultProject, syncProjectOptions } from "../project-filters.js";
import { api } from "../api.js";
import { renderKnowledgeGraph } from "../components/graph-view.js";
import { openManualLinkPicker, renderOutgoingLinksHtml } from "../components/manual-link-modal.js";
import { confirmDialog, openModal } from "../components/modal.js";
import { renderPagination } from "../components/pagination.js";
import { emptyState, skeletonLines } from "../components/skeleton.js";
import { showToast } from "../components/toast.js";
import { leaveProject, mountMarkdownEditor, pendingMarkdownEditors } from "../markdown-editor.js";
import { mountEntityActions } from "../plugin-loader.js";
import { refreshLookups, store } from "../state.js";
import { authMediaUrl, entityHref, escapeHtml, isSpeechSupported, startVoiceDictation, todayISO } from "../utils.js";
import { openCreateShareModal } from "./share.js";

const conversionNames = { task: "任务", problem: "问题", knowledge: "知识文章" };
const BUILTIN_TEMPLATES = {
  meeting: { name: "会议纪要", content: "## 会议主题\n\n## 参与人与结论\n\n- \n\n## 待办跟进\n\n- [ ] " },
  debug: { name: "排查记录", content: "## 现象描述\n\n## 排查过程\n\n## 结论\n\n" },
  daily_thought: { name: "每日思考", content: "## 今日思考\n\n## 收获与改进\n\n" },
};

const CUSTOM_TPL_KEY = "worklog_custom_templates";
const NOTES_GROUP_PREF_KEY = "worklog_notes_group_mode";
const AUTO_GROUP_THRESHOLD = 8;

function getIsoWeekGroup(dateStr) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(dateStr || ""));
  if (!m) return { key: "unknown", label: "未标注日期" };
  const y = Number(m[1]);
  const mo = Number(m[2]) - 1;
  const d = Number(m[3]);
  const dt = new Date(Date.UTC(y, mo, d));
  const dayNum = dt.getUTCDay() || 7;
  const monday = new Date(dt);
  monday.setUTCDate(dt.getUTCDate() - dayNum + 1);
  const sunday = new Date(monday);
  sunday.setUTCDate(monday.getUTCDate() + 6);

  const thurs = new Date(dt);
  thurs.setUTCDate(dt.getUTCDate() + 4 - dayNum);
  const yearStart = new Date(Date.UTC(thurs.getUTCFullYear(), 0, 1));
  const weekNo = Math.ceil(((thurs - yearStart) / 86400000 + 1) / 7);
  const pad = (n) => String(n).padStart(2, "0");
  const monLbl = `${pad(monday.getUTCMonth() + 1)}-${pad(monday.getUTCDate())}`;
  const sunLbl = `${pad(sunday.getUTCMonth() + 1)}-${pad(sunday.getUTCDate())}`;
  const isoYear = thurs.getUTCFullYear();
  return {
    key: `${isoYear}-W${pad(weekNo)}`,
    label: `${isoYear} 年 第 ${weekNo} 周 (${monLbl} ~ ${sunLbl})`,
  };
}

function resolveRecordGroup(record, mode, today) {
  const dateStr = String(record.record_date || record.created_at || "").slice(0, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(dateStr)) {
    return { key: "unknown", label: "未标注日期" };
  }
  if (mode === "month") {
    const [y, m] = dateStr.split("-");
    return { key: `${y}-${m}`, label: `${y} 年 ${Number(m)} 月` };
  }
  if (mode === "day") {
    return {
      key: dateStr,
      label: dateStr === today ? `${dateStr}（今天）` : dateStr,
    };
  }
  const wk = getIsoWeekGroup(dateStr);
  const curWk = getIsoWeekGroup(today);
  return {
    key: wk.key,
    label: wk.key === curWk.key ? `${wk.label} · 本周` : wk.label,
  };
}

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
  let pageSize = 20;
  let groupMode = localStorage.getItem(NOTES_GROUP_PREF_KEY) || "auto";
  if (!["auto", "week", "month", "day", "none"].includes(groupMode)) groupMode = "auto";
  const collapsedGroups = new Set();
  const expandedOverrides = new Set();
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
          <select data-project-filter id="note-quick-proj" class="select" style="width:145px">
            <option value="">关联项目</option>
            ${store.projects.map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join("")}
          </select>
          <select id="note-quick-task" class="select" style="width:145px">
            <option value="">关联任务</option>
          </select>
          <select id="note-quick-prob" class="select" style="width:145px">
            <option value="">关联问题</option>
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
          <select data-project-filter id="nf-proj" class="select">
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
        <div id="notes-group-bar" class="notes-group-bar">
          <select id="notes-group-mode" class="select select-sm notes-group-select" aria-label="记录分组折叠方式" title="记录较多时可按周/月/日折叠收纳">
            <option value="auto" ${groupMode === "auto" ? "selected" : ""}>智能折叠 (≥${AUTO_GROUP_THRESHOLD}条按周)</option>
            <option value="week" ${groupMode === "week" ? "selected" : ""}>按周折叠</option>
            <option value="month" ${groupMode === "month" ? "selected" : ""}>按月折叠</option>
            <option value="day" ${groupMode === "day" ? "selected" : ""}>按日折叠</option>
            <option value="none" ${groupMode === "none" ? "selected" : ""}>平铺列表不折叠</option>
          </select>
          <select id="notes-page-size" class="select select-sm notes-group-select" aria-label="每页记录条数">
            <option value="20" ${pageSize === 20 ? "selected" : ""}>20 条/页</option>
            <option value="50" ${pageSize === 50 ? "selected" : ""}>50 条/页</option>
            <option value="100" ${pageSize === 100 ? "selected" : ""}>100 条/页</option>
          </select>
          <span style="margin-left:auto;display:inline-flex;gap:6px;align-items:center">
            <button type="button" id="notes-expand-all" class="btn btn-sm">展开全部</button>
            <button type="button" id="notes-collapse-all" class="btn btn-sm">折叠全部</button>
          </span>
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

  const quickSend = container.querySelector("#note-quick-send");
  quickSend.onclick = async () => {
    if (quickSend.disabled) return;
    const title = container.querySelector("#note-quick-title").value.trim();
    const content = container.querySelector("#note-quick-body").value;
    const project_id = container.querySelector("#note-quick-proj").value || null;
    const task_id = container.querySelector("#note-quick-task").value || null;
    const problem_id = container.querySelector("#note-quick-prob").value || null;
    const type = container.querySelector("#note-quick-type").value;
    const record_date = container.querySelector("#note-quick-date").value || todayISO();
    const tagInput = container.querySelector("#note-quick-tags").value;
    const tags = tagInput
      .split(/[,，]/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (!title && !content.trim()) {
      showToast("请输入标题或正文", "warning");
      return;
    }
    const isInbox = !title && !project_id && !task_id && !problem_id;
    quickSend.disabled = true;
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
      if (!quickSend.isConnected) return;
      const titleField = container.querySelector("#note-quick-title");
      const bodyField = container.querySelector("#note-quick-body");
      const tagField = container.querySelector("#note-quick-tags");
      if (titleField.value.trim() === title && bodyField.value === content && tagField.value === tagInput) {
        titleField.value = bodyField.value = tagField.value = "";
      }
      selectedId = !filterProject || filterProject === created.project_id ? created.id : "";
      await refreshLookups();
      showToast(isInbox ? "已捕获到 Inbox" : "记录已保存", "success");
      page = 1;
      await loadList();
      await loadDetail(created.id);
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      quickSend.disabled = false;
    }
  };

  let notesLoadSeq = 0;

  async function loadList() {
    const mySeq = ++notesLoadSeq;
    const listPanel = container.querySelector("#notes-list-panel");
    const pagEl = container.querySelector("#notes-pagination");
    selectedIds.clear();
    updateBatchBar();
    const groupBarEl = container.querySelector("#notes-group-bar");
    const expandAllBtn = container.querySelector("#notes-expand-all");
    const collapseAllBtn = container.querySelector("#notes-collapse-all");
    try {
      if (groupBarEl) {
        groupBarEl.classList.toggle("hidden", activeTab === "trash");
      }
      container.querySelector("#nf-proj").disabled = activeTab === "trash";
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
      if (mySeq !== notesLoadSeq || !listPanel.isConnected) return;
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

      const renderRecordRowHtml = (r) => `
        <div class="list-item ${r.id === selectedId ? "selected" : ""}" data-rec-id="${r.id}">
          <div style="display:flex;align-items:flex-start;gap:8px">
            <input type="checkbox" data-check-id="${r.id}" ${selectedIds.has(r.id) ? "checked" : ""} style="margin-top:4px" />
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
        </div>`;

      const effectiveGroupMode =
        groupMode === "auto"
          ? items.length >= AUTO_GROUP_THRESHOLD
            ? "week"
            : "none"
          : groupMode;

      if (expandAllBtn) expandAllBtn.classList.toggle("hidden", effectiveGroupMode === "none");
      if (collapseAllBtn) collapseAllBtn.classList.toggle("hidden", effectiveGroupMode === "none");

      if (effectiveGroupMode === "none") {
        listPanel.innerHTML = items.map(renderRecordRowHtml).join("");
      } else {
        const today = todayISO();
        const groups = [];
        const groupMap = new Map();
        for (const r of items) {
          const g = resolveRecordGroup(r, effectiveGroupMode, today);
          let entry = groupMap.get(g.key);
          if (!entry) {
            entry = { key: g.key, label: g.label, items: [] };
            groupMap.set(g.key, entry);
            groups.push(entry);
          }
          entry.items.push(r);
        }

        listPanel.innerHTML = groups
          .map((g, idx) => {
            const containsSelected = selectedId && g.items.some((it) => it.id === selectedId);
            const isCollapsed =
              !containsSelected &&
              (collapsedGroups.has(g.key) || (idx > 0 && !expandedOverrides.has(g.key)));
            return `
              <div class="notes-group" data-group-key="${escapeHtml(g.key)}">
                <button type="button" class="notes-group-header" data-toggle-group="${escapeHtml(g.key)}" aria-expanded="${isCollapsed ? "false" : "true"}">
                  <span class="notes-group-title">
                    <span class="notes-group-chevron">${isCollapsed ? "▸" : "▾"}</span>
                    <span>${escapeHtml(g.label)}</span>
                  </span>
                  <span class="badge">${g.items.length} 条</span>
                </button>
                <div class="notes-group-body ${isCollapsed ? "hidden" : ""}" data-group-body="${escapeHtml(g.key)}">
                  ${g.items.map(renderRecordRowHtml).join("")}
                </div>
              </div>`;
          })
          .join("");

        listPanel.querySelectorAll("[data-toggle-group]").forEach((hdrBtn) => {
          hdrBtn.onclick = () => {
            const gKey = hdrBtn.dataset.toggleGroup;
            const bodyEl = listPanel.querySelector(`[data-group-body="${CSS.escape(gKey)}"]`);
            const chevEl = hdrBtn.querySelector(".notes-group-chevron");
            if (!bodyEl) return;
            const nextCollapsed = !bodyEl.classList.contains("hidden");
            bodyEl.classList.toggle("hidden", nextCollapsed);
            hdrBtn.setAttribute("aria-expanded", nextCollapsed ? "false" : "true");
            if (chevEl) chevEl.textContent = nextCollapsed ? "▸" : "▾";
            if (nextCollapsed) {
              collapsedGroups.add(gKey);
              expandedOverrides.delete(gKey);
            } else {
              collapsedGroups.delete(gKey);
              expandedOverrides.add(gKey);
            }
          };
        });
      }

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

  async function runBatch(button, ids, action, payload, close) {
    if (!button?.isConnected || button.disabled) return;
    const panel = container.querySelector("#notes-detail-panel");
    const current = selectedId;
    const refreshDetail = panel && ids.includes(current);
    button.disabled = true;
    if (refreshDetail) panel.inert = true;
    try {
      if (refreshDetail) {
        for (const editor of pendingMarkdownEditors(panel)) {
          if (!(await editor.flush())) {
            showToast("当前草稿保存失败，未提交批量操作", "error");
            return;
          }
        }
      }
      if (!button.isConnected) return;
      await api.post("/records/batch", { ids, action, payload });
      showToast(action === "delete" ? "已批量移入回收站" : "批量整理完成", "success");
      if (refreshDetail && panel.isConnected && selectedId === current) {
        if (action === "delete") {
          selectedId = null;
          panel.innerHTML = emptyState("📝", "请选择工作记录");
        } else {
          await loadDetail(current);
        }
      }
    } catch (err) {
      showToast(`批量操作未确认，请核对刷新结果：${err.message}`, "error");
    } finally {
      if (refreshDetail) panel.inert = false;
      button.disabled = false;
      if (button.isConnected) close?.();
      if (panel?.isConnected) await loadList();
    }
  }

  container.querySelector("#batch-del-btn").onclick = async (event) => {
    const button = event.currentTarget;
    const ids = [...selectedIds];
    const ok = await confirmDialog({
      title: "批量删除",
      message: `确认将选中的 ${ids.length} 条记录移入回收站？`,
      confirmText: "移入回收站",
    });
    if (ok) await runBatch(button, ids, "delete", {});
  };

  container.querySelector("#batch-organize-btn").onclick = () => {
    const ids = [...selectedIds];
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
          const pid = box.querySelector("#bo-proj").value || null;
          const tags = box.querySelector("#bo-tags").value.split(/[,，]/).map((s) => s.trim()).filter(Boolean);
          await runBatch(box.querySelector("#bo-ok"), ids, "organize", { project_id: pid, tags }, close);
        };
      },
    });
  };

  async function loadDetail(id) {
    // Pending autosaves must keep the fields of their own record after navigation.
    const panel = container.querySelector("#notes-detail-panel");
    if (!panel || selectedId !== id) return;
    const detail = document.createElement("div");
    panel.replaceChildren(detail);
    detail.innerHTML = skeletonLines(5);
    try {
      let rec = await api.get(`/records/${id}`);
      if (!detail.isConnected) return;
      const renderRecOutgoingHtml = (links) =>
        renderOutgoingLinksHtml(links, {
          unlinkPrefix: "data-rec-unlink",
          emptyText: "暂无手动/双向关联，点击上方「🔗 手动关联」选择目标内容",
        });

      detail.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:10px;flex-wrap:wrap">
          <input id="det-title" class="input" style="flex:1;font-weight:700" value="${escapeHtml(rec.title)}" placeholder="记录标题" />
          <div style="display:flex;gap:6px">
            ${rec.status === "inbox" ? `<button class="btn btn-primary btn-sm" id="det-classify">整理归档</button>` : ""}
            ${rec.conversion_available === false ? '<span class="badge">已转化，目标不可用</span>'
              : rec.conversion ? `<a class="btn btn-sm" id="det-target" href="${entityHref(rec.conversion.type, encodeURIComponent(rec.conversion.id))}">查看转化的${escapeHtml(conversionNames[rec.conversion.type] || "条目")} →</a>`
              : rec.status === "inbox" ? `<button class="btn btn-sm" id="det-convert">转为…</button>` : ""}
            <button class="btn btn-sm btn-primary" id="det-manual-link-btn" title="手动关联知识文档、工作记录、问题或项目">🔗 手动关联</button>
            <button class="btn btn-sm" id="det-ai-tags" title="LLM 辅助建议标签">🤖 AI 标签</button>
            <button class="btn btn-sm" id="det-share" title="创建只读分享链接">🔗 分享</button>
            <button class="btn btn-sm" id="det-versions">版本历史</button>
            <span id="det-plugin-actions" style="display:contents"></span>
            <button class="btn btn-sm btn-danger" id="det-del">删除</button>
          </div>
        </div>
        <div style="display:flex;gap:8px;margin-bottom:10px;flex-wrap:wrap">
          <select id="det-type" class="select" aria-label="记录分类" style="width:110px">
            ${Object.entries({ note:"笔记", log:"日志", snippet:"片段", meeting:"会议", idea:"想法" })
              .map(([val, label]) => `<option value="${val}" ${rec.type === val ? "selected" : ""}>${label}</option>`).join("")}
          </select>
          <select data-project-filter id="det-proj" class="select" style="width:140px">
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
          </select>
          <select id="det-prob" class="select" style="width:140px">
            <option value="">无关联问题</option>
          </select>
          <input id="det-date" type="date" class="input" style="width:145px" value="${escapeHtml(rec.record_date)}" />
          <input id="det-tags" class="input" style="flex:1;min-width:120px" value="${escapeHtml((rec.tags || []).join(", "))}" placeholder="标签，逗号分隔" />
        </div>
        <div id="det-editor-mount"></div>
        <button id="det-suggest" class="btn btn-sm">分类、关联与复盘</button>
        <div id="det-matches" role="status"></div>
        <div style="margin-top:12px">
          <div style="font-size:12px;color:var(--color-text-muted);margin-bottom:4px">文件: <code>${escapeHtml(rec.file_path)}</code></div>
          <div id="det-attachments"></div>
          <div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--color-border)">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
              <strong style="font-size:12px">已关联内容 (<span id="det-out-count">${rec.outgoing_links?.length || 0}</span>)</strong>
              <button type="button" class="btn btn-sm btn-ghost" id="det-add-link-inline">+ 添加手动关联</button>
            </div>
            <div id="det-outgoing-list" style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">
              ${renderRecOutgoingHtml(rec.outgoing_links)}
            </div>
          </div>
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

      for (const [selector, value] of [
        ["#det-proj", rec.project_id], ["#det-task", rec.task_id], ["#det-prob", rec.problem_id],
      ]) {
        const input = detail.querySelector(selector);
        if (value && !input.value) input.add(new Option(`当前关联 · ${value}`, value, true, true));
      }
      groupLinks(detail, "#det");
      const saveAll = async (newContent) => {
        const tags = detail.querySelector("#det-tags").value.split(/[,，]/).map((s) => s.trim()).filter(Boolean);
        rec = await api.put(`/records/${id}`, {
          title: detail.querySelector("#det-title").value.trim(),
          content: newContent,
          type: rec.status === "inbox" ? rec.type : detail.querySelector("#det-type").value,
          project_id: detail.querySelector("#det-proj").value || "",
          task_id: detail.querySelector("#det-task").value || "",
          problem_id: detail.querySelector("#det-prob").value || "",
          record_date: detail.querySelector("#det-date").value,
          tags,
        });
        if (detail.isConnected) {
          refreshRecLinksUI(rec);
          renderAttachments();
          updateHint();
          matches.replaceChildren();
        }
        await refreshLookups();
        loadList();
      };
      mountEntityActions(detail.querySelector("#det-plugin-actions"), "record", rec);

      const ed = mountMarkdownEditor(detail.querySelector("#det-editor-mount"), {
        initialValue: rec.content,
        onSave: saveAll,
        // The server derives attachment IDs from the saved Markdown in the same mutation.
        onAttachmentUploaded: () => ed.saveNow(),
      });

      const suggest = detail.querySelector("#det-suggest");
      const matches = detail.querySelector("#det-matches");
      function updateHint() {
        suggest.textContent = rec.suggested_type ? "建议分类为" + rec.suggested_type.title + " · 查看分类、关联与复盘" : "分类、关联与复盘";
      }
      updateHint();
      const matchPath = "/records/" + id + "/suggestions";
      suggest.onclick = async () => {
        if (pendingMarkdownEditors(detail).length) return showToast("请先保存，再获取推荐", "warning");
        suggest.disabled = true;
        matches.textContent = "正在查找同项目标题…";
        try {
          const {revision, items, classification, review = []} = await api.get(matchPath);
          if (classification) items.unshift(classification);
          if (!detail.isConnected) return;
          matches.textContent = items.length ? "仅点击采纳才会保存。知识链接将追加到正文。" :
            "暂无匹配项，请检查项目和已保存的内容。已有任务或问题不会被替换。";
          for (const {kind, id:target, title, matches:words} of items) {
            const line = document.createElement("p");
            line.textContent = (kind === "classification" ? "建议分类" : conversionNames[kind]) + " · " + title + "（匹配 " + words.join("、") + "） ";
            const adopt = document.createElement("button");
            adopt.textContent = "采纳";
            adopt.className = "btn btn-sm";
            adopt.dataset.adopt = kind;
            adopt.onclick = async () => {
              if (detail.inert || pendingMarkdownEditors(detail).length) return showToast("请先保存，再刷新推荐", "warning");
              detail.inert = true;
              try {
                await api.post(matchPath, {revision, kind, title, id:target});
                if (detail.isConnected) {
                  await loadDetail(id);
                  if (container.isConnected) loadList();
                }
                showToast(kind === "classification" ? "已更新分类" : "已关联", "success");
              } catch (err) { matches.textContent = err.message || "未能确认关联，请刷新核对"; }
              finally { detail.inert = false; }
            };
            line.append(adopt);
            matches.append(line);
          }
          if (review.length) {
            const heading = document.createElement("strong");
            heading.textContent = "同项目回顾 · 截至记录日，最近五条相关记录";
            matches.append(heading);
            for (const item of review) {
              const line = document.createElement("p");
              const link = document.createElement("a");
              link.href = "#/notes/" + encodeURIComponent(item.id);
              link.textContent = item.date + " · " + (item.title || "无标题");
              line.append(link, " · " + item.reasons.join("、"));
              matches.append(line);
            }
          }
        } catch (err) { matches.textContent = err.message || "推荐读取失败，请重试"; }
        finally { suggest.disabled = false; }
      };

      function renderAttachments() {
        detail.querySelector("#det-attachments").innerHTML = `${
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
          }`;
      }
      renderAttachments();

      function refreshRecLinksUI(updatedRec) {
        const outEl = detail.querySelector("#det-outgoing-list");
        const cntEl = detail.querySelector("#det-out-count");
        if (cntEl) cntEl.textContent = String((updatedRec.outgoing_links || []).length);
        if (outEl) {
          outEl.innerHTML = renderRecOutgoingHtml(updatedRec.outgoing_links);
          bindRecUnlinkButtons();
        }
        renderKnowledgeGraph(detail.querySelector("#det-local-graph"), {
          centerType: "record",
          centerId: id,
          depth: 1,
          compact: true,
          height: 230,
        });
      }

      function bindRecUnlinkButtons() {
        detail.querySelectorAll("[data-rec-unlink-title]").forEach((ubtn) => {
          ubtn.onclick = async (ev) => {
            ev.preventDefault();
            ev.stopPropagation();
            const tTitle = ubtn.dataset.recUnlinkTitle || "";
            const tId = ubtn.dataset.recUnlinkId || "";
            try {
              await ed.saveNow?.();
              const qs = new URLSearchParams();
              if (tTitle) qs.set("target_title", tTitle);
              if (tId) qs.set("target_id", tId);
              const res = await api.del(`/records/${id}/links?${qs.toString()}`);
              rec = res.record;
              ed.setValue(rec.content || "");
              refreshRecLinksUI(rec);
              showToast(`已移除关联「${tTitle}」`, "info");
            } catch (err) {
              showToast(err.message || "移除关联失败", "error");
            }
          };
        });
      }
      bindRecUnlinkButtons();

      const openRecManualLinkModal = async () => {
        await ed.saveNow?.();
        const displayTitle =
          detail.querySelector("#det-title")?.value.trim() || rec.title || `工作记录 (${rec.record_date})`;
        openManualLinkPicker({
          title: `🔗 手动关联到「${displayTitle}」`,
          currentEntityType: "record",
          currentEntityId: id,
          getExistingLinks: () => rec.outgoing_links || [],
          linkEndpoint: `/records/${id}/links`,
          onLinked: (r) => {
            rec = r.record;
            ed.setValue(rec.content || "");
            refreshRecLinksUI(rec);
          },
        });
      };
      detail.querySelector("#det-manual-link-btn").onclick = openRecManualLinkModal;
      detail.querySelector("#det-add-link-inline").onclick = openRecManualLinkModal;

      if (rec.status !== "inbox") detail.querySelector("#det-type").onchange = () => ed.saveNow();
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

      detail.querySelector("#det-attachments").onclick = async event => {
        const btn = event.target.closest("[data-del-att]");
        if (!btn || btn.disabled) return;
        btn.disabled = true;
        try {
          const ok = await confirmDialog({
            title: "删除附件",
            message: "确认从磁盘永久删除此附件？",
            confirmText: "删除附件",
            dangerLevel: "medium",
          });
          if (!ok || !detail.isConnected || !(await ed.saveNow())) return;
          await api.del(`/attachments/${btn.dataset.delAtt}`);
          rec.attachments = rec.attachments.filter(a => a.id !== btn.dataset.delAtt);
          renderAttachments();
          showToast("附件已删除", "success");
        } catch (err) {
          showToast(err.message || "删除附件失败", "error");
        } finally {
          btn.disabled = false;
        }
      };

      const convert = detail.querySelector("#det-convert");
      if (convert) convert.onclick = () => {
        const initial = detail.querySelector("#det-title").value.trim() || ed.getValue().trim().split("\n")[0];
        openModal({
          title: "转化收件箱记录",
          bodyHtml: `
            <div class="form-group">
              <label class="form-label" for="convert-kind">转为</label>
              <select id="convert-kind" class="select">
                <option value="task">任务 · 待办</option>
                <option value="problem">问题 · 待排查</option>
                <option value="knowledge">知识 · 技术文章</option>
              </select>
            </div>
            <div class="form-group">
              <label class="form-label" for="convert-title">新标题</label>
              <input id="convert-title" class="input" maxlength="300" value="${escapeHtml(initial.slice(0, 80))}" />
            </div>
            <p>复制正文和项目归属，原记录移至已整理，附件仍归原记录。每条记录只能转化一次。</p>
            <div id="convert-error" role="alert" style="color:var(--color-danger)"></div>`,
          footerHtml: `<button class="btn" id="convert-cancel">取消</button>
            <button class="btn btn-primary" id="convert-submit">确认转化</button>`,
          onMount: (box, close) => {
            const input = box.querySelector("#convert-title");
            const submit = box.querySelector("#convert-submit");
            const error = box.querySelector("#convert-error");
            box.querySelector("#convert-cancel").onclick = close;
            const backdrop = box.parentElement;
            const closeOnBackdrop = backdrop.onclick;
            input.select();
            submit.onclick = async () => {
              if (submit.disabled || !detail.isConnected) return;
              const target = box.querySelector("#convert-kind").value;
              const title = input.value.trim();
              if (!title) {
                error.textContent = "请填写目标标题";
                input.focus();
                return;
              }
              submit.disabled = true;
              submit.textContent = "转化中…";
              box.inert = true;
              backdrop.onclick = null;
              detail.inert = true;
              error.textContent = "";
              try {
                for (const editor of pendingMarkdownEditors(detail)) {
                  if (!(await editor.flush())) {
                    error.textContent = "原记录未保存，请检查后重试";
                    return;
                  }
                }
                if (!box.isConnected || !detail.isConnected) return;
                await api.post(`/records/${id}/convert`, { target, title });
                if (box.isConnected) close();
                showToast(`已转为${conversionNames[target]}，可从原记录打开`, "success");
                await refreshLookups();
                if (container.isConnected) loadList();
                if (detail.isConnected) await loadDetail(id);
              } catch (err) {
                error.textContent = err.message || "转化失败，请刷新核对原记录";
                if (!box.isConnected) showToast(error.textContent, "error");
              } finally {
                detail.inert = false;
                backdrop.onclick = closeOnBackdrop;
                box.inert = false;
                submit.textContent = "确认转化";
                submit.disabled = false;
              }
            };
          },
        });
      };

      const classify = detail.querySelector("#det-classify");
      if (classify) classify.onclick = async () => {
        if (classify.disabled) return;
        classify.disabled = true;
        try {
          if (!(await ed.saveNow()) || !detail.isConnected) return;
          await api.post(`/records/${id}/classify`, { type: detail.querySelector("#det-type").value });
          showToast("Inbox 记录已整理归档", "success");
          loadList();
          if (detail.isConnected) loadDetail(id);
        } catch (err) {
          showToast(err.message || "整理失败", "error");
        } finally {
          classify.disabled = false;
        }
      };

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
                  <pre style="margin-top:6px;white-space:pre-wrap;word-break:break-word;max-height:320px;overflow:auto;font-size:12px;background:var(--color-bg-secondary);padding:8px;border-radius:4px">${escapeHtml(v.content || "")}</pre>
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
  function initialFilter(selector, value) {
    const select = container.querySelector(selector);
    select.value = value || "";
    if (!select.value) select.value = "";
    return select.value;
  }
  // Keep saved references selectable even when another project is active.
  function groupLinks(root, prefix) {
    const project = root.querySelector(prefix + "-proj");
    function update() {
      const names = new Map(store.projects.map(p => [p.id, p.name]));
      for (const [suffix, items] of [["task", store.tasks], ["prob", store.problems]]) {
        const select = root.querySelector(prefix + "-" + suffix);
        const current = select.value;
        const label = select.selectedOptions[0]?.text;
        const groups = ["本项目", "未归属", "其他项目"].map(text => {
          const group = document.createElement("optgroup");
          group.label = text;
          return group;
        });
        for (const item of items) {
          const id = item.project_id;
          const group = !id ? 1 : id === project.value ? 0 : 2;
          const title = group === 2 ? (names.get(id) || "其他项目") + " · " + item.title : item.title;
          groups[group].append(new Option(title, item.id));
        }
        select.replaceChildren(select.options[0], ...groups.filter(g => g.childElementCount));
        if (current && !items.some(i => i.id === current)) select.add(new Option(label || current, current));
        select.value = current;
      }
    }
    project.addEventListener("change", update);
    update();
    return update;
  }
  const quickProject = container.querySelector("#note-quick-proj");
  filterProject = query?.get("project_id") || "";
  defaultProject(quickProject, filterProject);
  const updateQuickLinks = groupLinks(container, "#note-quick");
  syncProjectOptions(container.querySelector("#nf-proj"), store.projects, filterProject);
  filterTag = initialFilter("#nf-tag", query?.get("tag"));
  filterType = initialFilter("#nf-type", query?.get("type"));
  container.querySelector("#nf-proj").onchange = async ({ target }) => {
    const next = target.value;
    if (!await leaveProject(container, target, filterProject)) return;
    const drafted = ["title", "body", "tags", "task", "prob"].some(
      field => container.querySelector("#note-quick-" + field).value
    );
    if (!drafted) defaultProject(quickProject, next);
    else if (quickProject.value !== next) showToast("快速记录草稿保留原项目，请在保存前核对", "warning");
    updateQuickLinks();
    target.value = filterProject = next;
    selectedId = "";
    container.querySelector("#notes-detail-panel").innerHTML = emptyState("📝", "选择当前项目的记录查看详情");
    container.querySelector("#notes-list-panel").replaceChildren();
    page = 1;
    loadList();
  };
  container.querySelector("#nf-tag").onchange = (e) => { filterTag = e.target.value; page = 1; loadList(); };
  container.querySelector("#nf-type").onchange = (e) => { filterType = e.target.value; page = 1; loadList(); };
  container.querySelector("#notes-group-mode").onchange = (e) => {
    groupMode = e.target.value || "auto";
    localStorage.setItem(NOTES_GROUP_PREF_KEY, groupMode);
    collapsedGroups.clear();
    expandedOverrides.clear();
    loadList();
  };
  container.querySelector("#notes-page-size").onchange = (e) => {
    pageSize = Number(e.target.value || 20) || 20;
    page = 1;
    loadList();
  };
  container.querySelector("#notes-expand-all").onclick = () => {
    container.querySelectorAll("#notes-list-panel .notes-group").forEach((grp) => {
      const k = grp.dataset.groupKey;
      collapsedGroups.delete(k);
      expandedOverrides.add(k);
      grp.querySelector(".notes-group-body")?.classList.remove("hidden");
      const btn = grp.querySelector("[data-toggle-group]");
      if (btn) btn.setAttribute("aria-expanded", "true");
      const chev = grp.querySelector(".notes-group-chevron");
      if (chev) chev.textContent = "▾";
    });
  };
  container.querySelector("#notes-collapse-all").onclick = () => {
    container.querySelectorAll("#notes-list-panel .notes-group").forEach((grp) => {
      const k = grp.dataset.groupKey;
      collapsedGroups.add(k);
      expandedOverrides.delete(k);
      grp.querySelector(".notes-group-body")?.classList.add("hidden");
      const btn = grp.querySelector("[data-toggle-group]");
      if (btn) btn.setAttribute("aria-expanded", "false");
      const chev = grp.querySelector(".notes-group-chevron");
      if (chev) chev.textContent = "▸";
    });
  };

  await loadList();
  if (selectedId) {
    await loadDetail(selectedId);
  }
}
