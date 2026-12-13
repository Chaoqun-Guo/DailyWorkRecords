import { getToken } from "/js/auth.js";

const STAGES = [
  { id: "wishlist", label: "意向收藏" },
  { id: "applied", label: "已投递" },
  { id: "screening", label: "初筛/笔试" },
  { id: "interview_1", label: "一面" },
  { id: "interview_2", label: "复试/终面" },
  { id: "hr_interview", label: "HR面/谈薪" },
  { id: "offer", label: "已获 Offer" },
  { id: "rejected", label: "未通过" },
  { id: "withdrawn", label: "已放弃" },
];

const STAGE_LABEL = Object.fromEntries(STAGES.map((s) => [s.id, s.label]));

const PRIORITY_BADGE = {
  high: { label: "重点", cls: "badge-danger" },
  medium: { label: "常规", cls: "badge-primary" },
  low: { label: "备选", cls: "" },
};

const RESULT_BADGE = {
  pending: { label: "待定/推进中", cls: "badge-primary" },
  passed: { label: "通过", cls: "badge-success" },
  failed: { label: "未通过", cls: "badge-danger" },
};

function safeHttpUrl(raw) {
  const txt = String(raw || "").trim();
  if (!txt) return "";
  try {
    const parsed = new URL(txt);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.href;
    }
  } catch (_) {}
  return "";
}

function todayStr() {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

export function register(uiCtx) {
  const { escapeHtml } = uiCtx;

  const state = {
    items: [],
    stats: {
      total: 0,
      active_count: 0,
      in_interview_count: 0,
      interview_reached_count: 0,
      offer_count: 0,
      interview_rate: 0,
      stage_counts: {},
    },
    config: {
      target_role: "",
      default_view: "board",
      auto_create_task: true,
    },
    viewMode: "board",
    viewInitialized: false,
    filterStage: "",
    searchQuery: "",
    selectedJobId: "",
    batchSelectedIds: new Set(),
  };

  async function fetchData() {
    const params = new URLSearchParams();
    if (state.filterStage) params.set("stage", state.filterStage);
    if (state.searchQuery.trim()) params.set("q", state.searchQuery.trim());
    const qs = params.toString();
    const res = await uiCtx.api.get(qs ? `applications?${qs}` : "applications");
    state.items = res.items || [];
    state.stats = res.stats || state.stats;
    state.config = res.config || state.config;
    if (!state.viewInitialized) {
      state.viewMode = state.config.default_view === "list" ? "list" : "board";
      state.viewInitialized = true;
    }
    if (state.selectedJobId && !state.items.some((it) => it.job_id === state.selectedJobId)) {
      state.selectedJobId = state.items[0]?.job_id || "";
    }
  }

  function openApplicationModal(existing = null, onSaved) {
    const isEdit = Boolean(existing);
    const stageOpts = STAGES.map(
      (s) =>
        `<option value="${s.id}" ${(existing?.stage || "applied") === s.id ? "selected" : ""}>${escapeHtml(s.label)}</option>`
    ).join("");
    const prioVal = existing?.priority || "medium";
    const defaultRole = existing?.role || state.config.target_role || "";
    const autoTask = existing ? false : Boolean(state.config.auto_create_task);

    uiCtx.openModal({
      title: isEdit ? `编辑投递：${existing.company}` : "💼 新增求职投递",
      bodyHtml: `
        <div class="grid-2">
          <div class="form-group">
            <label class="form-label">公司名称 *</label>
            <input id="jt-f-company" class="input" placeholder="例如：某科技公司" value="${escapeHtml(existing?.company || "")}" />
          </div>
          <div class="form-group">
            <label class="form-label">应聘岗位 *</label>
            <input id="jt-f-role" class="input" placeholder="例如：后端架构 / AI Agent" value="${escapeHtml(defaultRole)}" />
          </div>
        </div>
        <div class="grid-2">
          <div class="form-group">
            <label class="form-label">当前阶段</label>
            <select id="jt-f-stage" class="select">${stageOpts}</select>
          </div>
          <div class="form-group">
            <label class="form-label">优先级</label>
            <select id="jt-f-prio" class="select">
              <option value="high" ${prioVal === "high" ? "selected" : ""}>重点冲刺 (high)</option>
              <option value="medium" ${prioVal === "medium" ? "selected" : ""}>常规投递 (medium)</option>
              <option value="low" ${prioVal === "low" ? "selected" : ""}>保底备选 (low)</option>
            </select>
          </div>
        </div>
        <div class="grid-2">
          <div class="form-group">
            <label class="form-label">投递渠道</label>
            <input id="jt-f-channel" class="input" placeholder="BOSS直聘 / 内推 / 官网" value="${escapeHtml(existing?.channel || "")}" />
          </div>
          <div class="form-group">
            <label class="form-label">城市与薪资</label>
            <div style="display:flex;gap:6px">
              <input id="jt-f-city" class="input" placeholder="城市" value="${escapeHtml(existing?.city || "")}" />
              <input id="jt-f-salary" class="input" placeholder="如 30k-45k" value="${escapeHtml(existing?.salary_range || "")}" />
            </div>
          </div>
        </div>
        <div class="grid-2">
          <div class="form-group">
            <label class="form-label">投递日期</label>
            <input id="jt-f-date" type="date" class="input" value="${escapeHtml(existing?.applied_date || todayStr())}" />
          </div>
          <div class="form-group">
            <label class="form-label">职位 JD 链接</label>
            <input id="jt-f-url" class="input" placeholder="https://..." value="${escapeHtml(existing?.job_url || "")}" />
          </div>
        </div>
        <div class="grid-2">
          <div class="form-group">
            <label class="form-label">下步跟进事项</label>
            <input id="jt-f-next-action" class="input" placeholder="如：技术一面准备 / 催进度" value="${escapeHtml(existing?.next_action || "")}" />
          </div>
          <div class="form-group">
            <label class="form-label">跟进/面试日期</label>
            <input id="jt-f-next-date" type="date" class="input" value="${escapeHtml(existing?.next_date || "")}" />
          </div>
        </div>
        ${
          isEdit
            ? ""
            : `<div class="form-group">
                <label class="settings-check-label">
                  <input type="checkbox" id="jt-f-create-task" ${autoTask ? "checked" : ""} />
                  填写跟进事项或日期时，自动同步创建系统待办任务
                </label>
              </div>`
        }
        <div class="form-group" style="margin-bottom:0">
          <label class="form-label">岗位 JD 要点 / 投递备注</label>
          <textarea id="jt-f-notes" class="textarea" rows="3" placeholder="记录岗位核心技术栈、内推人、匹配度或 JD 摘要…">${escapeHtml(existing?.notes || "")}</textarea>
        </div>
      `,
      footerHtml: `<button class="btn" id="jt-f-cancel">取消</button><button class="btn btn-primary" id="jt-f-save">${isEdit ? "保存修改" : "创建投递"}</button>`,
      onMount: (box, close) => {
        box.querySelector("#jt-f-company").focus();
        box.querySelector("#jt-f-cancel").onclick = close;
        box.querySelector("#jt-f-save").onclick = async () => {
          const payload = {
            company: box.querySelector("#jt-f-company").value.trim(),
            role: box.querySelector("#jt-f-role").value.trim(),
            stage: box.querySelector("#jt-f-stage").value,
            priority: box.querySelector("#jt-f-prio").value,
            channel: box.querySelector("#jt-f-channel").value.trim(),
            city: box.querySelector("#jt-f-city").value.trim(),
            salary_range: box.querySelector("#jt-f-salary").value.trim(),
            applied_date: box.querySelector("#jt-f-date").value,
            job_url: box.querySelector("#jt-f-url").value.trim(),
            next_action: box.querySelector("#jt-f-next-action").value.trim(),
            next_date: box.querySelector("#jt-f-next-date").value,
            notes: box.querySelector("#jt-f-notes").value,
          };
          if (!isEdit) {
            payload.create_task = Boolean(box.querySelector("#jt-f-create-task")?.checked);
          }
          if (!payload.company || !payload.role) {
            uiCtx.showToast("请填写公司名称和应聘岗位", "warning");
            return;
          }
          const btn = box.querySelector("#jt-f-save");
          btn.disabled = true;
          try {
            const res = isEdit
              ? await uiCtx.api.put(`applications/${encodeURIComponent(existing.job_id)}`, payload)
              : await uiCtx.api.post("applications", payload);
            if (!isEdit && payload.create_task) {
              await uiCtx.refreshLookups();
            }
            close();
            uiCtx.showToast(isEdit ? "投递信息已更新" : "求职投递已添加", "success");
            onSaved?.(res?.application);
          } catch (err) {
            uiCtx.showToast(err.message || "保存失败", "error");
            btn.disabled = false;
          }
        };
      },
    });
  }

  async function renderJobTracker(container) {
    container.innerHTML = `<div class="card">正在加载求职进程数据…</div>`;
    try {
      await fetchData();
    } catch (err) {
      container.innerHTML = `<div class="card" style="color:var(--color-danger)">加载求职插件失败: ${escapeHtml(err.message)}</div>`;
      return;
    }

    const paint = () => {
      const s = state.stats;
      const selected = state.items.find((it) => it.job_id === state.selectedJobId) || null;
      const stageOptsFilter = STAGES.map(
        (st) =>
          `<option value="${st.id}" ${state.filterStage === st.id ? "selected" : ""}>${escapeHtml(st.label)} (${s.stage_counts?.[st.id] || 0})</option>`
      ).join("");

      const boardOrListHtml = (() => {
        if (!state.items.length) {
          return `<div class="card" style="text-align:center;padding:32px;color:var(--color-text-muted)">
            暂无求职投递记录，点击右上角 <strong>+ 新增投递</strong> 开始跟踪投递与面试进程。
          </div>`;
        }
        if (state.viewMode === "list") {
          const rows = state.items
            .map((it) => {
              const pInfo = PRIORITY_BADGE[it.priority] || PRIORITY_BADGE.medium;
              const isSel = selected?.job_id === it.job_id;
              const isChecked = state.batchSelectedIds.has(it.job_id);
              return `
              <div class="list-item jt-list-row ${isSel ? "selected" : ""}" data-select-job="${escapeHtml(it.job_id)}">
                <div class="jt-list-row-main">
                  <input type="checkbox" class="jt-batch-cb" data-batch-job="${escapeHtml(it.job_id)}" ${isChecked ? "checked" : ""} aria-label="选择 ${escapeHtml(it.company)}" />
                  <div class="jt-list-row-text">
                    <div style="font-weight:600">
                      ${escapeHtml(it.company)} · ${escapeHtml(it.role)}
                      <span class="badge badge-primary">${escapeHtml(STAGE_LABEL[it.stage] || it.stage)}</span>
                      <span class="badge ${pInfo.cls}">${escapeHtml(pInfo.label)}</span>
                    </div>
                    <div style="font-size:12px;color:var(--color-text-muted);margin-top:4px">
                      投递: ${escapeHtml(it.applied_date || "-")}
                      ${it.city ? ` · ${escapeHtml(it.city)}` : ""}
                      ${it.salary_range ? ` · ${escapeHtml(it.salary_range)}` : ""}
                      ${it.channel ? ` · ${escapeHtml(it.channel)}` : ""}
                      ${it.next_date || it.next_action ? ` · 下步: ${escapeHtml(it.next_date || "")} ${escapeHtml(it.next_action || "")}` : ""}
                    </div>
                  </div>
                </div>
                <span class="badge" style="flex-shrink:0">${(it.timeline || []).length} 条进程</span>
              </div>`;
            })
            .join("");
          return `<div class="card">${rows}</div>`;
        }

        const visibleStages = state.filterStage ? STAGES.filter((st) => st.id === state.filterStage) : STAGES;
        const colsHtml = visibleStages
          .map((st) => {
            const colItems = state.items.filter((it) => it.stage === st.id);
            const cardsHtml = colItems
              .map((it) => {
                const pInfo = PRIORITY_BADGE[it.priority] || PRIORITY_BADGE.medium;
                const isSel = selected?.job_id === it.job_id;
                const isChecked = state.batchSelectedIds.has(it.job_id);
                return `
                <div class="jt-card ${isSel ? "jt-selected" : ""}" draggable="true" data-job-id="${escapeHtml(it.job_id)}" data-select-job="${escapeHtml(it.job_id)}">
                  <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:6px">
                    <div style="display:flex;align-items:center;gap:6px;min-width:0;flex:1">
                      <input type="checkbox" class="jt-batch-cb" data-batch-job="${escapeHtml(it.job_id)}" ${isChecked ? "checked" : ""} aria-label="选择 ${escapeHtml(it.company)}" />
                      <strong style="font-size:13px;word-break:break-word">${escapeHtml(it.company)}</strong>
                    </div>
                    <span class="badge ${pInfo.cls}" style="flex-shrink:0">${escapeHtml(pInfo.label)}</span>
                  </div>
                  <div style="font-size:12px;color:var(--color-text-secondary);margin-top:3px">${escapeHtml(it.role)}</div>
                  <div style="font-size:11px;color:var(--color-text-muted);margin-top:6px;display:flex;justify-content:space-between;gap:4px;flex-wrap:wrap">
                    <span>${escapeHtml(it.salary_range || it.city || it.channel || it.applied_date || "")}</span>
                    <span>${(it.timeline || []).length} 进程</span>
                  </div>
                  ${
                    it.next_action || it.next_date
                      ? `<div style="font-size:11px;color:var(--color-primary);margin-top:4px">⏰ ${escapeHtml(it.next_date || "")} ${escapeHtml(it.next_action || "")}</div>`
                      : ""
                  }
                </div>`;
              })
              .join("");
            return `
            <div class="jt-col" data-stage-col="${st.id}">
              <div class="jt-col-header">
                <span>${escapeHtml(st.label)}</span>
                <span class="badge">${colItems.length}</span>
              </div>
              <div class="jt-col-cards">${cardsHtml || `<div style="font-size:12px;color:var(--color-text-muted);text-align:center;padding:12px 0">拖拽卡片至此</div>`}</div>
            </div>`;
          })
          .join("");
        return `<div class="jt-board" id="jt-board">${colsHtml}</div>`;
      })();

      const detailHtml = selected
        ? (() => {
            const safeUrl = safeHttpUrl(selected.job_url);
            const stageSel = STAGES.map(
              (st) => `<option value="${st.id}" ${selected.stage === st.id ? "selected" : ""}>${escapeHtml(st.label)}</option>`
            ).join("");
            const evStageOpts = STAGES.map(
              (st) => `<option value="${st.id}" ${selected.stage === st.id ? "selected" : ""}>${escapeHtml(st.label)}</option>`
            ).join("");
            const timelineHtml = (selected.timeline || []).length
              ? (selected.timeline || [])
                  .map((ev) => {
                    const rb = RESULT_BADGE[ev.result] || RESULT_BADGE.pending;
                    return `
                    <div class="jt-event-item ${escapeHtml(ev.result || "pending")}">
                      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
                        <div>
                          <strong>${escapeHtml(ev.round_name || STAGE_LABEL[ev.stage] || ev.stage)}</strong>
                          <span class="badge">${escapeHtml(STAGE_LABEL[ev.stage] || ev.stage)}</span>
                          <span class="badge ${rb.cls}">${escapeHtml(rb.label)}</span>
                          <span style="font-size:12px;color:var(--color-text-muted)">${escapeHtml(ev.event_date || "")}</span>
                        </div>
                        <div style="display:flex;gap:6px">
                          ${
                            ev.record_id
                              ? `<a href="#/notes/${encodeURIComponent(ev.record_id)}" class="btn btn-sm btn-ghost">📄 查看面经记录</a>`
                              : `<button class="btn btn-sm" data-ev-to-record="${escapeHtml(ev.event_id)}">📝 存为记录</button>`
                          }
                          <button class="btn btn-sm btn-ghost" data-del-ev="${escapeHtml(ev.event_id)}" title="删除该进程">✕</button>
                        </div>
                      </div>
                      ${ev.questions ? `<div style="margin-top:6px;font-size:13px;white-space:pre-wrap"><strong>考察内容：</strong>${escapeHtml(ev.questions)}</div>` : ""}
                      ${ev.reflection ? `<div style="margin-top:4px;font-size:13px;color:var(--color-text-secondary);white-space:pre-wrap"><strong>复盘/备注：</strong>${escapeHtml(ev.reflection)}</div>` : ""}
                    </div>`;
                  })
                  .join("")
              : `<div style="font-size:13px;color:var(--color-text-muted)">暂无进程记录</div>`;

            return `
            <div class="card" style="margin-top:16px" id="jt-detail-card">
              <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap">
                <div>
                  <h3 style="margin:0">${escapeHtml(selected.company)} · ${escapeHtml(selected.role)}</h3>
                  <div style="font-size:13px;color:var(--color-text-muted);margin-top:4px">
                    投递: ${escapeHtml(selected.applied_date || "-")}
                    ${selected.city ? ` · 城市: ${escapeHtml(selected.city)}` : ""}
                    ${selected.salary_range ? ` · 薪资: ${escapeHtml(selected.salary_range)}` : ""}
                    ${selected.channel ? ` · 渠道: ${escapeHtml(selected.channel)}` : ""}
                    ${safeUrl ? ` · <a href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer">查看原 JD ↗</a>` : ""}
                  </div>
                </div>
                <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
                  <select id="jt-det-stage" class="select" style="width:auto">${stageSel}</select>
                  <button class="btn btn-sm" id="jt-ai-review-btn">🤖 AI 面试备战</button>
                  <button class="btn btn-sm" id="jt-edit-btn">✏️ 编辑</button>
                  <button class="btn btn-sm btn-danger" id="jt-del-btn">删除</button>
                </div>
              </div>
              ${selected.notes ? `<div style="margin-top:10px;padding:10px;background:var(--color-bg-secondary,var(--color-bg-muted));border-radius:var(--radius-sm);font-size:13px;white-space:pre-wrap">${escapeHtml(selected.notes)}</div>` : ""}
              <div id="jt-ai-review-box"></div>

              <div class="grid-2" style="margin-top:16px;align-items:start">
                <div>
                  <h4 style="margin:0 0 8px">📜 进程时间轴 (${(selected.timeline || []).length})</h4>
                  <div class="jt-timeline">${timelineHtml}</div>
                </div>
                <div class="card" style="background:var(--color-bg-secondary,var(--color-bg-muted))">
                  <h4 style="margin:0 0 10px">+ 记录新进程 / 面试复盘</h4>
                  <div class="grid-2">
                    <div class="form-group">
                      <label class="form-label">对应阶段</label>
                      <select id="jt-ev-stage" class="select">${evStageOpts}</select>
                    </div>
                    <div class="form-group">
                      <label class="form-label">轮次名称</label>
                      <input id="jt-ev-round" class="input" placeholder="如：技术一面 / 线上笔试" />
                    </div>
                  </div>
                  <div class="grid-2">
                    <div class="form-group">
                      <label class="form-label">发生日期</label>
                      <input id="jt-ev-date" type="date" class="input" value="${todayStr()}" />
                    </div>
                    <div class="form-group">
                      <label class="form-label">节点结果</label>
                      <select id="jt-ev-result" class="select">
                        <option value="pending">推进中 / 待定</option>
                        <option value="passed">已通过</option>
                        <option value="failed">未通过</option>
                      </select>
                    </div>
                  </div>
                  <div class="form-group">
                    <label class="form-label">面试真题 / 考察重点</label>
                    <textarea id="jt-ev-q" class="textarea" rows="3" placeholder="记录被问到的技术/业务题目…"></textarea>
                  </div>
                  <div class="form-group">
                    <label class="form-label">复盘总结 / 改进点</label>
                    <textarea id="jt-ev-ref" class="textarea" rows="2" placeholder="回答得好的地方与待补全知识点…"></textarea>
                  </div>
                  <div class="grid-2">
                    <div class="form-group">
                      <label class="form-label">下步行动（可选）</label>
                      <input id="jt-ev-next-act" class="input" placeholder="如：准备二面架构题" />
                    </div>
                    <div class="form-group">
                      <label class="form-label">下步日期（可选）</label>
                      <input id="jt-ev-next-date" type="date" class="input" />
                    </div>
                  </div>
                  <div style="display:flex;gap:14px;flex-wrap:wrap;margin-bottom:10px">
                    <label class="settings-check-label">
                      <input type="checkbox" id="jt-ev-save-rec" checked />
                      同时沉淀为工作记录（面经）
                    </label>
                    <label class="settings-check-label">
                      <input type="checkbox" id="jt-ev-make-task" />
                      同步创建下步待办任务
                    </label>
                  </div>
                  <button class="btn btn-primary btn-block" id="jt-ev-submit">提交进程记录</button>
                </div>
              </div>
            </div>`;
          })()
        : "";

      container.innerHTML = `
        <div class="page-header">
          <h2 class="page-title">💼 求职进程管理</h2>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button class="btn btn-sm ${state.viewMode === "board" ? "btn-primary" : ""}" id="jt-view-board">看板视图</button>
            <button class="btn btn-sm ${state.viewMode === "list" ? "btn-primary" : ""}" id="jt-view-list">列表视图</button>
            <button class="btn btn-sm" id="jt-export-md">⬇ 导出汇总 (.md)</button>
            <button class="btn btn-sm btn-primary" id="jt-add-btn">+ 新增投递</button>
          </div>
        </div>

        <div class="jt-kpi-grid">
          <div class="stat-card"><div class="stat-label">累计投递</div><div class="stat-value">${s.total || 0}</div></div>
          <div class="stat-card"><div class="stat-label">推进中</div><div class="stat-value">${s.active_count || 0}</div></div>
          <div class="stat-card"><div class="stat-label">面试中</div><div class="stat-value">${s.in_interview_count || 0}</div></div>
          <div class="stat-card"><div class="stat-label">已获 Offer</div><div class="stat-value" style="color:var(--color-success)">${s.offer_count || 0}</div></div>
          <div class="stat-card"><div class="stat-label">进面转化率</div><div class="stat-value">${s.interview_rate || 0}%</div></div>
        </div>

        <div class="jt-toolbar">
          <div style="display:flex;gap:8px;flex:1;min-width:240px;flex-wrap:wrap">
            <input id="jt-search-inp" class="input" style="max-width:280px" placeholder="搜索公司、岗位、城市或备注…" value="${escapeHtml(state.searchQuery)}" />
            <select id="jt-stage-filter" class="select" style="width:auto">
              <option value="">全部阶段 (${s.total || 0})</option>
              ${stageOptsFilter}
            </select>
          </div>
        </div>

        <div class="jt-batch-bar" id="jt-batch-bar">
          <div class="jt-batch-group">
            <label style="font-size:12.5px;display:inline-flex;align-items:center;gap:5px;cursor:pointer">
              <input type="checkbox" id="jt-batch-sel-all" /> 全选当前
            </label>
            <span class="badge" id="jt-batch-count">已选 ${state.batchSelectedIds.size} 项</span>
          </div>
          <div class="jt-batch-group">
            <select id="jt-batch-stage" class="select select-sm" style="width:auto" aria-label="批量流转目标阶段">
              ${STAGES.map((st) => `<option value="${st.id}">${escapeHtml(st.label)}</option>`).join("")}
            </select>
            <button type="button" class="btn btn-sm" id="jt-batch-move-btn" ${state.batchSelectedIds.size === 0 ? "disabled" : ""}>批量流转阶段</button>
            <button type="button" class="btn btn-sm btn-danger" id="jt-batch-del-btn" ${state.batchSelectedIds.size === 0 ? "disabled" : ""}>🗑️ 批量删除</button>
          </div>
        </div>

        ${boardOrListHtml}
        ${detailHtml}
      `;

      // Toolbar handlers
      container.querySelector("#jt-view-board").onclick = () => {
        state.viewMode = "board";
        paint();
      };
      container.querySelector("#jt-view-list").onclick = () => {
        state.viewMode = "list";
        paint();
      };
      container.querySelector("#jt-add-btn").onclick = () => {
        openApplicationModal(null, async (created) => {
          if (created?.job_id) state.selectedJobId = created.job_id;
          await fetchData();
          paint();
        });
      };
      container.querySelector("#jt-export-md").onclick = async () => {
        try {
          const resp = await fetch(`/api/v1/plugins/job-tracker/export-markdown`, {
            headers: { Authorization: `Bearer ${getToken()}` },
          });
          if (!resp.ok) throw new Error(`导出失败 (${resp.status})`);
          const blob = await resp.blob();
          const url = URL.createObjectURL(blob);
          const a = document.createElement("a");
          a.href = url;
          a.download = `job-tracker-${todayStr()}.md`;
          a.click();
          URL.revokeObjectURL(url);
        } catch (err) {
          uiCtx.showToast(err.message || "导出失败", "error");
        }
      };

      const searchInp = container.querySelector("#jt-search-inp");
      searchInp?.addEventListener("keydown", async (e) => {
        if (e.key === "Enter") {
          state.searchQuery = searchInp.value;
          try {
            await fetchData();
            paint();
          } catch (err) {
            uiCtx.showToast(err.message || "筛选查询失败", "error");
          }
        }
      });
      container.querySelector("#jt-stage-filter").onchange = async (e) => {
        state.filterStage = e.target.value;
        try {
          await fetchData();
          paint();
        } catch (err) {
          uiCtx.showToast(err.message || "切换筛选阶段失败", "error");
        }
      };

      const syncJtBatchUi = () => {
        const visibleIds = state.items.map((it) => it.job_id);
        const checkedVisible = visibleIds.filter((id) => state.batchSelectedIds.has(id)).length;
        const cntEl = container.querySelector("#jt-batch-count");
        const selAllEl = container.querySelector("#jt-batch-sel-all");
        const moveBtn = container.querySelector("#jt-batch-move-btn");
        const delBtn = container.querySelector("#jt-batch-del-btn");
        if (cntEl) cntEl.textContent = `已选 ${state.batchSelectedIds.size} 项`;
        if (moveBtn) moveBtn.disabled = state.batchSelectedIds.size === 0;
        if (delBtn) delBtn.disabled = state.batchSelectedIds.size === 0;
        if (selAllEl) {
          selAllEl.checked = visibleIds.length > 0 && checkedVisible === visibleIds.length;
          selAllEl.indeterminate = checkedVisible > 0 && checkedVisible < visibleIds.length;
        }
      };
      syncJtBatchUi();

      container.querySelectorAll(".jt-batch-cb").forEach((cb) => {
        cb.onclick = (e) => e.stopPropagation();
        cb.onchange = () => {
          const jid = cb.dataset.batchJob;
          if (cb.checked) state.batchSelectedIds.add(jid);
          else state.batchSelectedIds.delete(jid);
          syncJtBatchUi();
        };
      });
      container.querySelector("#jt-batch-sel-all")?.addEventListener("change", (e) => {
        const checked = e.target.checked;
        state.items.forEach((it) => {
          if (checked) state.batchSelectedIds.add(it.job_id);
          else state.batchSelectedIds.delete(it.job_id);
        });
        paint();
      });
      container.querySelector("#jt-batch-move-btn")?.addEventListener("click", async () => {
        const ids = Array.from(state.batchSelectedIds);
        const targetStage = container.querySelector("#jt-batch-stage")?.value;
        if (!ids.length || !targetStage) return;
        try {
          const res = await uiCtx.api.post("applications/batch", { action: "stage", stage: targetStage, job_ids: ids });
          state.batchSelectedIds.clear();
          await fetchData();
          paint();
          uiCtx.showToast(res.message || "批量流转阶段完成", "success");
        } catch (err) {
          uiCtx.showToast(err.message || "批量流转失败", "error");
        }
      });
      container.querySelector("#jt-batch-del-btn")?.addEventListener("click", async () => {
        const ids = Array.from(state.batchSelectedIds);
        if (!ids.length) return;
        const ok = await uiCtx.confirmDialog({
          title: "批量删除求职记录",
          message: `确认永久删除选中的 ${ids.length} 条求职投递记录？此操作不可撤销。`,
          confirmText: `确认删除 (${ids.length})`,
          dangerLevel: "medium",
        });
        if (!ok) return;
        try {
          const res = await uiCtx.api.post("applications/batch", { action: "delete", job_ids: ids });
          if (ids.includes(state.selectedJobId)) state.selectedJobId = "";
          state.batchSelectedIds.clear();
          await fetchData();
          paint();
          uiCtx.showToast(res.message || "批量删除完成", "success");
        } catch (err) {
          uiCtx.showToast(err.message || "批量删除失败", "error");
        }
      });

      // Selection
      container.querySelectorAll("[data-select-job]").forEach((el) => {
        el.onclick = () => {
          state.selectedJobId = el.dataset.selectJob;
          paint();
        };
      });

      // Kanban Drag-and-Drop
      const boardEl = container.querySelector("#jt-board");
      if (boardEl) {
        let draggedJobId = "";
        boardEl.querySelectorAll(".jt-card[draggable='true']").forEach((card) => {
          card.addEventListener("dragstart", (e) => {
            draggedJobId = card.dataset.jobId || "";
            card.classList.add("jt-dragging");
            if (e.dataTransfer) {
              e.dataTransfer.effectAllowed = "move";
              e.dataTransfer.setData("text/plain", draggedJobId);
            }
          });
          card.addEventListener("dragend", () => {
            card.classList.remove("jt-dragging");
            boardEl.querySelectorAll(".jt-col-over").forEach((c) => c.classList.remove("jt-col-over"));
            draggedJobId = "";
          });
        });

        boardEl.querySelectorAll(".jt-col").forEach((col) => {
          col.addEventListener("dragover", (e) => {
            if (!draggedJobId) return;
            e.preventDefault();
            col.classList.add("jt-col-over");
          });
          col.addEventListener("dragleave", () => {
            col.classList.remove("jt-col-over");
          });
          col.addEventListener("drop", async (e) => {
            e.preventDefault();
            col.classList.remove("jt-col-over");
            const jid = draggedJobId || e.dataTransfer?.getData("text/plain") || "";
            const newStage = col.dataset.stageCol;
            if (!jid || !newStage) return;
            const current = state.items.find((it) => it.job_id === jid);
            if (!current || current.stage === newStage) return;
            try {
              await uiCtx.api.patch(`applications/${encodeURIComponent(jid)}/stage`, { stage: newStage });
              state.selectedJobId = jid;
              await fetchData();
              paint();
              uiCtx.showToast(`已移至「${STAGE_LABEL[newStage] || newStage}」`, "success");
            } catch (err) {
              uiCtx.showToast(err.message || "阶段流转失败", "error");
            }
          });
        });
      }

      // Detail Panel handlers
      if (selected) {
        container.querySelector("#jt-det-stage").onchange = async (e) => {
          try {
            await uiCtx.api.patch(`applications/${encodeURIComponent(selected.job_id)}/stage`, {
              stage: e.target.value,
            });
            await fetchData();
            paint();
            uiCtx.showToast("求职阶段已更新", "success");
          } catch (err) {
            uiCtx.showToast(err.message || "更新失败", "error");
          }
        };

        container.querySelector("#jt-edit-btn").onclick = () => {
          openApplicationModal(selected, async () => {
            await fetchData();
            paint();
          });
        };

        container.querySelector("#jt-del-btn").onclick = async () => {
          const ok = await uiCtx.confirmDialog({
            title: "删除求职记录",
            message: `确定删除「${selected.company} · ${selected.role}」及其全部进程记录吗？`,
            confirmText: "删除",
            dangerLevel: "high",
          });
          if (!ok) return;
          try {
            await uiCtx.api.del(`applications/${encodeURIComponent(selected.job_id)}`);
            state.batchSelectedIds.delete(selected.job_id);
            state.selectedJobId = "";
            await fetchData();
            paint();
            uiCtx.showToast("已删除求职记录", "success");
          } catch (err) {
            uiCtx.showToast(err.message || "删除求职记录失败", "error");
          }
        };

        container.querySelector("#jt-ai-review-btn").onclick = async () => {
          const btn = container.querySelector("#jt-ai-review-btn");
          const outBox = container.querySelector("#jt-ai-review-box");
          btn.disabled = true;
          btn.textContent = "分析中…";
          try {
            const res = await uiCtx.api.post(`applications/${encodeURIComponent(selected.job_id)}/ai-review`, {});
            const listHtml = (arr) =>
              `<ul style="margin:4px 0 0 18px">${(arr || []).map((x) => `<li>${escapeHtml(x)}</li>`).join("")}</ul>`;
            outBox.innerHTML = `
              <div class="card" style="margin-top:12px;border-color:var(--color-primary)">
                <div style="display:flex;justify-content:space-between;align-items:center">
                  <strong>🤖 面试备战建议</strong>
                  <span class="badge ${res.ai_used ? "badge-success" : ""}">${res.ai_used ? "DeepSeek" : "离线清单"}</span>
                </div>
                <div style="margin-top:8px;font-size:13px"><strong>重点方向</strong>${listHtml(res.focus_areas)}</div>
                <div style="margin-top:8px;font-size:13px"><strong>行动清单</strong>${listHtml(res.checklist)}</div>
                <div style="margin-top:8px;font-size:13px"><strong>推荐反问</strong>${listHtml(res.suggested_questions)}</div>
              </div>`;
          } catch (err) {
            uiCtx.showToast(err.message || "生成建议失败", "error");
          } finally {
            btn.disabled = false;
            btn.textContent = "🤖 AI 面试备战";
          }
        };

        container.querySelector("#jt-ev-submit").onclick = async () => {
          const btn = container.querySelector("#jt-ev-submit");
          btn.disabled = true;
          try {
            const saveRec = Boolean(container.querySelector("#jt-ev-save-rec").checked);
            const makeTask = Boolean(container.querySelector("#jt-ev-make-task").checked);
            await uiCtx.api.post(`applications/${encodeURIComponent(selected.job_id)}/events`, {
              stage: container.querySelector("#jt-ev-stage").value,
              round_name: container.querySelector("#jt-ev-round").value.trim(),
              event_date: container.querySelector("#jt-ev-date").value,
              result: container.querySelector("#jt-ev-result").value,
              questions: container.querySelector("#jt-ev-q").value,
              reflection: container.querySelector("#jt-ev-ref").value,
              update_stage: true,
              save_as_record: saveRec,
              create_next_task: makeTask,
              next_action: container.querySelector("#jt-ev-next-act").value.trim(),
              next_date: container.querySelector("#jt-ev-next-date").value,
            });
            if (saveRec || makeTask) await uiCtx.refreshLookups();
            await fetchData();
            paint();
            uiCtx.showToast("进程动态已保存", "success");
          } catch (err) {
            uiCtx.showToast(err.message || "保存进程失败", "error");
            btn.disabled = false;
          }
        };

        container.querySelectorAll("[data-ev-to-record]").forEach((btn) => {
          btn.onclick = async () => {
            try {
              await uiCtx.api.post(
                `applications/${encodeURIComponent(selected.job_id)}/events/${encodeURIComponent(btn.dataset.evToRecord)}/to-record`,
                {}
              );
              await uiCtx.refreshLookups();
              await fetchData();
              paint();
              uiCtx.showToast("已沉淀为工作记录", "success");
            } catch (err) {
              uiCtx.showToast(err.message || "沉淀失败", "error");
            }
          };
        });

        container.querySelectorAll("[data-del-ev]").forEach((btn) => {
          btn.onclick = async () => {
            const ok = await uiCtx.confirmDialog({
              title: "删除进程节点",
              message: "确认删除该条求职进程记录？",
              confirmText: "确认删除",
              dangerLevel: "medium",
            });
            if (!ok) return;
            try {
              await uiCtx.api.del(
                `applications/${encodeURIComponent(selected.job_id)}/events/${encodeURIComponent(btn.dataset.delEv)}`
              );
              await fetchData();
              paint();
              uiCtx.showToast("进程节点已删除", "success");
            } catch (err) {
              uiCtx.showToast(err.message || "删除进程节点失败", "error");
            }
          };
        });
      }
    };

    paint();
  }

  uiCtx.registerRoute("job-tracker", {
    label: "求职进程",
    icon: "💼",
    render: renderJobTracker,
  });

  uiCtx.registerDashboardWidget({
    id: "job-tracker-summary",
    title: "💼 求职进程概览",
    render: async (el) => {
      try {
        const res = await uiCtx.api.get("applications");
        const st = res.stats || {};
        const upcoming = (res.items || []).filter((it) => it.next_date || it.next_action).slice(0, 3);
        const upHtml = upcoming.length
          ? upcoming
              .map(
                (it) => `<div style="font-size:12px;padding:4px 0;border-bottom:1px solid var(--color-border)">
                  <strong>${escapeHtml(it.company)}</strong> · ${escapeHtml(it.role)}
                  <span class="badge">${escapeHtml(STAGE_LABEL[it.stage] || it.stage)}</span>
                  <div style="color:var(--color-text-muted)">${escapeHtml(it.next_date || "")} ${escapeHtml(it.next_action || "")}</div>
                </div>`
              )
              .join("")
          : `<div style="font-size:12px;color:var(--color-text-muted)">暂无待跟进面试提醒</div>`;
        el.innerHTML = `
          <div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:10px;font-size:13px">
            <span>投递 <strong>${st.total || 0}</strong></span>
            <span>推进中 <strong>${st.active_count || 0}</strong></span>
            <span>面试中 <strong>${st.in_interview_count || 0}</strong></span>
            <span>Offer <strong style="color:var(--color-success)">${st.offer_count || 0}</strong></span>
          </div>
          ${upHtml}
          <div style="margin-top:10px"><a href="#/job-tracker" class="btn btn-sm btn-primary">打开求职看板 →</a></div>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${escapeHtml(err.message)}</div>`;
      }
    },
  });
}
