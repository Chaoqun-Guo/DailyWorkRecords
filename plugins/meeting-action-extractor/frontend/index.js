export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  const SAMPLE_MEETING = {
    title: "Q4 核心版本发布评审与研发周会",
    attendees: "张伟, 李敏, 王磊, 陈晨",
    raw_text: `## 会议背景
本周聚焦 v2.4 版本上线前联调进度、性能压测结果与灰度发布节奏对齐。

## 关键决策
- 决定：本周四 18:00 冻结主干代码分支，仅允许 P0/P1 修复合入。
- 达成一致：网关限流策略先在预发环境灰度 24 小时后再全量切换。
- 结论：客户端弱网重连超时阈值统一调整为 5 秒。

## 行动项
- [ ] TODO: 完成订单导出接口分页压测并输出报告 @张伟 2026-12-10 P0
- 行动项：补充数据库索引变更回滚脚本与演练文档 @李敏 2026-12-09 P1
- 待办：更新前端登录态过期提示文案并回归测试 @王磊 2026-12-11 P2
- 跟进：协调运维准备灰度机器监控大盘与告警规则 @陈晨 2026-12-08 P1

## 风险与阻塞
- 高风险：第三方支付回调沙箱环境间歇性超时，可能阻塞端到端自动化验证。
- 阻塞：iOS 测试证书即将到期，需要尽快完成续签审批，否则影响内测包分发。
- Bug：历史导入工具在空 CSV 首行场景下会触发解析异常，需补充边界校验。`,
  };

  const SEVERITY_LABELS = {
    low: "低 (low)",
    medium: "中 (medium)",
    high: "高 (high)",
    critical: "致命 (critical)",
  };

  function localTodayStr() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function formatCommitResultHtml(res) {
    const parts = [];
    if (res.record_id) {
      parts.push(`<a class="mae-result-link" href="#/notes/${esc(res.record_id)}">📝 查看已生成会议记录</a>`);
    }
    if (Array.isArray(res.tasks) && res.tasks.length) {
      parts.push(`<a class="mae-result-link" href="#/tasks">✅ 已生成 ${res.tasks.length} 个待办任务</a>`);
    }
    if (Array.isArray(res.problems) && res.problems.length) {
      parts.push(`<a class="mae-result-link" href="#/problems">⚠️ 已录入 ${res.problems.length} 条风险问题</a>`);
    }
    return parts.join("");
  }

  async function renderExtractorPage(container, { query } = {}) {
    const originProject = query?.get("project_id");
    let defaultPriority = "P1";
    let aiConfigured = false;
    let defaultAiExtract = true;
    let projects = [];

    let previewState = {
      visible: false,
      used_ai: false,
      summary: "",
      decisions: [],
      action_items: [],
      risks: [],
    };
    let historyPage = 1;
    let historyPageSize = 6;
    let historyQuery = "";
    let selectedHistoryIds = new Set();
    let historyFilterTimer = null;

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🎙️ 会议纪要与行动项提取器</h1>
          <div class="mae-subtitle">从原始纪要自动提炼摘要、决策、行动项与风险阻塞，校对后一键落库</div>
        </div>
        <div class="mae-toolbar">
          <span id="mae-ai-status-badge" class="badge">检测模型状态中…</span>
          <button type="button" class="btn btn-sm" id="mae-sample-btn">📋 填入示例纪要</button>
          <button type="button" class="btn btn-sm" id="mae-manual-btn">✍️ 手动编辑模式</button>
          <button type="button" class="btn btn-sm" id="mae-clear-btn">清空</button>
        </div>
      </div>

      <div class="card mae-section">
        <h3 class="card-title">
          <span>1. 会议信息与纪要原文</span>
          <span class="mae-hint-text">支持 Markdown、TODO / [ ] / @负责人 / YYYY-MM-DD / P0-P3 / 结论 / 风险 标记</span>
        </h3>
        <div class="mae-meta-grid">
          <div class="form-group">
            <label class="form-label" for="mae-title">会议标题</label>
            <input id="mae-title" class="input" placeholder="例如：Q4 版本发布评审会（留空将自动按日期命名）" />
          </div>
          <div class="form-group">
            <label class="form-label" for="mae-date">会议日期</label>
            <input id="mae-date" type="date" class="input" value="${esc(localTodayStr())}" />
          </div>
          <div class="form-group">
            <label class="form-label" for="mae-attendees">参会人</label>
            <input id="mae-attendees" class="input" placeholder="例如：张三, 李四, 王五" />
          </div>
          <div class="form-group">
            <label class="form-label" for="mae-project">关联项目（可选）</label>
            <select id="mae-project" class="select mae-select-project">
              <option value="">不关联项目</option>
            </select>
          </div>
        </div>

        <div class="form-group" style="margin-bottom:12px">
          <label class="form-label" for="mae-raw-text">原始会议纪要 / 讨论记录 *</label>
          <textarea id="mae-raw-text" class="textarea mae-raw-textarea" rows="8" placeholder="在此粘贴会议速记、语音转写文本或讨论要点…"></textarea>
        </div>

        <div class="mae-extract-bar">
          <label class="mae-check-label">
            <input type="checkbox" id="mae-use-ai" checked />
            <span>优先使用 AI 智能提取（未配置或调用异常时自动降级本地规则）</span>
          </label>
          <button type="button" class="btn btn-primary" id="mae-extract-btn">🤖 智能提取</button>
        </div>
      </div>

      <div id="mae-preview-card" class="card mae-section hidden">
        <h3 class="card-title">
          <span>2. 提取结果预览与校对</span>
          <span id="mae-extract-mode-badge" class="badge">本地规则提取</span>
        </h3>

        <div class="form-group">
          <label class="form-label" for="mae-summary-input">会议摘要</label>
          <textarea id="mae-summary-input" class="textarea" rows="3" placeholder="会议核心摘要与结论概览…"></textarea>
        </div>

        <div class="mae-subblock">
          <div class="mae-subblock-head">
            <span class="mae-subblock-title">🎯 关键决策 (<span id="mae-decisions-count">0</span>)</span>
            <button type="button" class="btn btn-sm" id="mae-add-decision-btn">+ 添加决策</button>
          </div>
          <div id="mae-decisions-list" class="mae-item-list"></div>
        </div>

        <div class="mae-subblock">
          <div class="mae-subblock-head">
            <span class="mae-subblock-title">✅ 行动项清单 (<span id="mae-actions-count">0</span>)</span>
            <button type="button" class="btn btn-sm" id="mae-add-action-btn">+ 添加行动项</button>
          </div>
          <div id="mae-actions-list" class="mae-item-list"></div>
        </div>

        <div class="mae-subblock">
          <div class="mae-subblock-head">
            <span class="mae-subblock-title">⚠️ 风险与阻塞 (<span id="mae-risks-count">0</span>)</span>
            <button type="button" class="btn btn-sm" id="mae-add-risk-btn">+ 添加风险</button>
          </div>
          <div id="mae-risks-list" class="mae-item-list"></div>
        </div>

        <div class="mae-commit-bar">
          <div class="mae-commit-options">
            <label class="mae-check-label">
              <input type="checkbox" id="mae-opt-record" checked />
              <span>存为会议记录</span>
            </label>
            <label class="mae-check-label">
              <input type="checkbox" id="mae-opt-tasks" checked />
              <span>批量生成任务</span>
            </label>
            <label class="mae-check-label">
              <input type="checkbox" id="mae-opt-problems" checked />
              <span>录入风险问题</span>
            </label>
          </div>
          <button type="button" class="btn btn-primary" id="mae-commit-btn">🚀 一键落库执行</button>
        </div>

        <div id="mae-commit-result" class="mae-commit-result hidden"></div>
      </div>

      <div class="card mae-section">
        <h3 class="card-title">
          <span>3. 提取与落库历史</span>
          <div class="mae-history-controls">
            <input id="mae-history-q" class="input input-sm mae-history-filter" placeholder="搜索标题/参会人/摘要…" />
            <button type="button" class="btn btn-sm" id="mae-history-sel-all">全选</button>
            <button type="button" class="btn btn-sm btn-danger" id="mae-history-batch-del">删除选中 (0)</button>
            <select id="mae-history-page-size" class="select select-sm mae-page-size" title="每页显示条数">
              <option value="6" selected>6 条/页</option>
              <option value="12">12 条/页</option>
              <option value="20">20 条/页</option>
            </select>
            <span id="mae-history-total" class="badge">0 条</span>
          </div>
        </h3>
        <div id="mae-history-list" class="mae-history-list">
          <div class="mae-empty">加载中…</div>
        </div>
        <div id="mae-history-pagination"></div>
      </div>
    `;

    const titleEl = container.querySelector("#mae-title");
    const dateEl = container.querySelector("#mae-date");
    const attendeesEl = container.querySelector("#mae-attendees");
    const projectEl = container.querySelector("#mae-project");
    const rawTextEl = container.querySelector("#mae-raw-text");
    const useAiEl = container.querySelector("#mae-use-ai");
    const extractBtn = container.querySelector("#mae-extract-btn");
    const previewCard = container.querySelector("#mae-preview-card");
    const modeBadge = container.querySelector("#mae-extract-mode-badge");
    const summaryEl = container.querySelector("#mae-summary-input");
    const decisionsListEl = container.querySelector("#mae-decisions-list");
    const actionsListEl = container.querySelector("#mae-actions-list");
    const risksListEl = container.querySelector("#mae-risks-list");
    const commitBtn = container.querySelector("#mae-commit-btn");
    const commitResultEl = container.querySelector("#mae-commit-result");
    const historyListEl = container.querySelector("#mae-history-list");
    const historyPaginationEl = container.querySelector("#mae-history-pagination");
    const historyTotalEl = container.querySelector("#mae-history-total");
    const pageSizeEl = container.querySelector("#mae-history-page-size");
    const historyQEl = container.querySelector("#mae-history-q");
    const historySelAllBtn = container.querySelector("#mae-history-sel-all");
    const historyBatchDelBtn = container.querySelector("#mae-history-batch-del");

    function syncPreviewFromDom() {
      previewState.summary = summaryEl.value;
      previewState.decisions = Array.from(decisionsListEl.querySelectorAll(".mae-dec-input")).map((el) => el.value);
      previewState.action_items = Array.from(actionsListEl.querySelectorAll(".mae-act-row")).map((row) => ({
        title: row.querySelector(".mae-act-title")?.value || "",
        owner: row.querySelector(".mae-act-owner")?.value || "",
        due_date: row.querySelector(".mae-act-date")?.value || "",
        priority: row.querySelector(".mae-act-prio")?.value || defaultPriority,
      }));
      previewState.risks = Array.from(risksListEl.querySelectorAll(".mae-risk-row")).map((row) => ({
        title: row.querySelector(".mae-risk-title")?.value || "",
        severity: row.querySelector(".mae-risk-sev")?.value || "medium",
        detail: row.querySelector(".mae-risk-detail")?.value || "",
      }));
    }

    function renderPreviewPanel() {
      if (!previewState.visible) {
        previewCard.classList.add("hidden");
        return;
      }
      previewCard.classList.remove("hidden");
      modeBadge.textContent = previewState.used_ai ? "🤖 AI 智能提取" : "⚙️ 本地规则提取";
      modeBadge.className = previewState.used_ai ? "badge badge-primary" : "badge";

      summaryEl.value = previewState.summary || "";

      // Decisions
      container.querySelector("#mae-decisions-count").textContent = String(previewState.decisions.length);
      if (!previewState.decisions.length) {
        decisionsListEl.innerHTML = `<div class="mae-empty-inline">暂无关键决策，可点击右上角「+ 添加决策」补充</div>`;
      } else {
        decisionsListEl.innerHTML = previewState.decisions
          .map(
            (_, idx) => `
              <div class="mae-dec-row" data-idx="${idx}">
                <input class="input mae-dec-input" placeholder="输入关键决策内容…" />
                <button type="button" class="btn btn-sm mae-remove-dec-btn" data-idx="${idx}">删除</button>
              </div>
            `
          )
          .join("");
        decisionsListEl.querySelectorAll(".mae-dec-input").forEach((input, idx) => {
          input.value = previewState.decisions[idx] || "";
        });
        decisionsListEl.querySelectorAll(".mae-remove-dec-btn").forEach((btn) => {
          btn.onclick = () => {
            syncPreviewFromDom();
            previewState.decisions.splice(Number(btn.dataset.idx), 1);
            renderPreviewPanel();
          };
        });
      }

      // Action items
      container.querySelector("#mae-actions-count").textContent = String(previewState.action_items.length);
      if (!previewState.action_items.length) {
        actionsListEl.innerHTML = `<div class="mae-empty-inline">暂无行动项，可点击右上角「+ 添加行动项」补充</div>`;
      } else {
        actionsListEl.innerHTML = previewState.action_items
          .map(
            (_, idx) => `
              <div class="mae-act-row" data-idx="${idx}">
                <input class="input mae-act-title" placeholder="行动项任务标题 *" />
                <input class="input mae-act-owner" placeholder="负责人" />
                <input type="date" class="input mae-act-date" title="截止日期" />
                <select class="select mae-act-prio" title="优先级">
                  <option value="P0">P0</option>
                  <option value="P1">P1</option>
                  <option value="P2">P2</option>
                  <option value="P3">P3</option>
                </select>
                <button type="button" class="btn btn-sm mae-remove-act-btn" data-idx="${idx}">删除</button>
              </div>
            `
          )
          .join("");
        actionsListEl.querySelectorAll(".mae-act-row").forEach((row, idx) => {
          const item = previewState.action_items[idx] || {};
          row.querySelector(".mae-act-title").value = item.title || "";
          row.querySelector(".mae-act-owner").value = item.owner || "";
          row.querySelector(".mae-act-date").value = item.due_date || "";
          row.querySelector(".mae-act-prio").value = item.priority || defaultPriority;
        });
        actionsListEl.querySelectorAll(".mae-remove-act-btn").forEach((btn) => {
          btn.onclick = () => {
            syncPreviewFromDom();
            previewState.action_items.splice(Number(btn.dataset.idx), 1);
            renderPreviewPanel();
          };
        });
      }

      // Risks
      container.querySelector("#mae-risks-count").textContent = String(previewState.risks.length);
      if (!previewState.risks.length) {
        risksListEl.innerHTML = `<div class="mae-empty-inline">暂无风险与阻塞，可点击右上角「+ 添加风险」补充</div>`;
      } else {
        risksListEl.innerHTML = previewState.risks
          .map(
            (_, idx) => `
              <div class="mae-risk-row" data-idx="${idx}">
                <input class="input mae-risk-title" placeholder="风险/阻塞标题 *" />
                <select class="select mae-risk-sev" title="严重程度">
                  <option value="low">低 (low)</option>
                  <option value="medium">中 (medium)</option>
                  <option value="high">高 (high)</option>
                  <option value="critical">致命 (critical)</option>
                </select>
                <input class="input mae-risk-detail" placeholder="现象描述与影响说明" />
                <button type="button" class="btn btn-sm mae-remove-risk-btn" data-idx="${idx}">删除</button>
              </div>
            `
          )
          .join("");
        risksListEl.querySelectorAll(".mae-risk-row").forEach((row, idx) => {
          const rk = previewState.risks[idx] || {};
          row.querySelector(".mae-risk-title").value = rk.title || "";
          row.querySelector(".mae-risk-sev").value = rk.severity || "medium";
          row.querySelector(".mae-risk-detail").value = rk.detail || "";
        });
        risksListEl.querySelectorAll(".mae-remove-risk-btn").forEach((btn) => {
          btn.onclick = () => {
            syncPreviewFromDom();
            previewState.risks.splice(Number(btn.dataset.idx), 1);
            renderPreviewPanel();
          };
        });
      }
    }

    async function loadMeta() {
      try {
        let metaErr = null;
        const [statusRes, projRes] = await Promise.all([
          uiCtx.api.get("status").catch((err) => {
            metaErr = metaErr || err;
            return null;
          }),
          uiCtx.api.get("/projects").catch((err) => {
            metaErr = metaErr || err;
            return null;
          }),
        ]);
        if (statusRes) {
          aiConfigured = Boolean(statusRes.ai_configured);
          defaultAiExtract = statusRes.ai_extract !== undefined ? Boolean(statusRes.ai_extract) : true;
          defaultPriority = statusRes.default_priority || "P1";
          useAiEl.checked = defaultAiExtract;
        }
        const badgeEl = container.querySelector("#mae-ai-status-badge");
        if (aiConfigured) {
          badgeEl.textContent = "🤖 AI 模型已就绪";
          badgeEl.className = "badge badge-success";
        } else {
          badgeEl.textContent = "⚙️ 本地规则引擎（未配置 LLM Key）";
          badgeEl.className = "badge";
        }

        const list = Array.isArray(projRes?.items) ? projRes.items : Array.isArray(projRes) ? projRes : [];
        projects = list;
        projectEl.innerHTML =
          `<option value="">不关联项目</option>` +
          projects
            .map((p) => `<option value="${esc(p.id)}">${esc(p.name || p.title || p.id)}</option>`)
            .join("");
        if (projects.some(p => p.id === originProject)) projectEl.value = originProject;
        if (metaErr) {
          uiCtx.showToast(metaErr.message || "加载基础配置或项目列表失败", "error");
        }
      } catch (err) {
        uiCtx.showToast(err.message || "初始化配置加载失败", "error");
      }
    }

    function updateBatchDeleteBtn() {
      if (historyBatchDelBtn) {
        historyBatchDelBtn.textContent = `删除选中 (${selectedHistoryIds.size})`;
      }
    }

    async function loadHistory(targetPage = historyPage) {
      historyPage = Math.max(1, targetPage);
      try {
        const params = new URLSearchParams({
          page: String(historyPage),
          page_size: String(historyPageSize),
        });
        if (historyQuery.trim()) {
          params.set("q", historyQuery.trim());
        }
        const res = await uiCtx.api.get(`history?${params.toString()}`);
        const items = res?.items || [];
        const total = Number(res?.total || 0);
        if (historyPage > 1 && !items.length && total > 0) {
          return loadHistory(historyPage - 1);
        }
        historyTotalEl.textContent = `${total} 条`;
        updateBatchDeleteBtn();

        if (!items.length) {
          historyListEl.innerHTML = `<div class="mae-empty">${
            historyQuery.trim() ? "未找到匹配的提取历史记录" : "暂无历史提取与落库记录"
          }</div>`;
        } else {
          historyListEl.innerHTML = items
            .map((it) => {
              const titleHtml = it.record_id
                ? `<a class="mae-hist-title-link" href="#/notes/${esc(it.record_id)}">${esc(it.title)}</a>`
                : `<span class="mae-hist-title">${esc(it.title)}</span>`;
              const checked = selectedHistoryIds.has(it.entry_id) ? "checked" : "";
              return `
                <div class="mae-hist-item" data-entry-id="${esc(it.entry_id)}">
                  <div class="mae-hist-main">
                    <div class="mae-hist-top">
                      <input type="checkbox" class="mae-hist-cb" data-entry-id="${esc(it.entry_id)}" ${checked} />
                      ${titleHtml}
                      <span class="badge">${esc(it.meeting_date || "")}</span>
                      ${it.attendees ? `<span class="mae-hist-attendees">👥 ${esc(it.attendees)}</span>` : ""}
                    </div>
                    ${it.summary_preview ? `<div class="mae-hist-summary">${esc(it.summary_preview)}</div>` : ""}
                    <div class="mae-hist-meta">
                      <span class="badge">决策 ${Number(it.decisions_count || 0)}</span>
                      <span class="badge badge-primary">任务 ${Number(it.tasks_created || 0)}</span>
                      <span class="badge ${Number(it.problems_created || 0) > 0 ? "badge-warning" : ""}">风险 ${Number(it.problems_created || 0)}</span>
                      <span class="mae-hist-time">落库于 ${esc(uiCtx.formatTimeShort(it.created_at || ""))}</span>
                    </div>
                  </div>
                  <div class="mae-hist-actions">
                    <button type="button" class="btn btn-sm mae-hist-view-btn" data-entry-id="${esc(it.entry_id)}">预览纪要</button>
                    <button type="button" class="btn btn-sm mae-hist-edit-btn" data-entry-id="${esc(it.entry_id)}">编辑</button>
                    <button type="button" class="btn btn-sm mae-hist-del-btn" data-entry-id="${esc(it.entry_id)}">删除</button>
                  </div>
                </div>
              `;
            })
            .join("");

          const itemMap = new Map(items.map((it) => [it.entry_id, it]));
          historyListEl.querySelectorAll(".mae-hist-cb").forEach((cb) => {
            cb.onchange = () => {
              const eid = cb.dataset.entryId;
              if (cb.checked) selectedHistoryIds.add(eid);
              else selectedHistoryIds.delete(eid);
              updateBatchDeleteBtn();
            };
          });

          historyListEl.querySelectorAll(".mae-hist-view-btn").forEach((btn) => {
            btn.onclick = () => {
              const entry = itemMap.get(btn.dataset.entryId);
              if (!entry) return;
              const md = entry.markdown_preview || entry.summary_preview || "暂无详细内容";
              uiCtx.openModal({
                title: `🎙️ ${entry.title || "会议纪要详情"}`,
                bodyHtml: `<div class="markdown-body">${uiCtx.renderSafeMarkdown(md)}</div>`,
              });
            };
          });

          historyListEl.querySelectorAll(".mae-hist-edit-btn").forEach((btn) => {
            btn.onclick = () => {
              const entry = itemMap.get(btn.dataset.entryId);
              if (!entry) return;
              uiCtx.openModal({
                title: "✏️ 编辑提取历史记录",
                bodyHtml: `
                  <div class="form-group">
                    <label class="form-label" for="mae-edit-title">会议标题 *</label>
                    <input id="mae-edit-title" class="input" value="${esc(entry.title || "")}" />
                  </div>
                  <div class="form-group">
                    <label class="form-label" for="mae-edit-date">会议日期</label>
                    <input id="mae-edit-date" type="date" class="input" value="${esc(entry.meeting_date || "")}" />
                  </div>
                  <div class="form-group">
                    <label class="form-label" for="mae-edit-attendees">参会人</label>
                    <input id="mae-edit-attendees" class="input" value="${esc(entry.attendees || "")}" />
                  </div>
                  <div class="form-group" style="margin-bottom:0">
                    <label class="form-label" for="mae-edit-summary">摘要预览</label>
                    <textarea id="mae-edit-summary" class="textarea" rows="3">${esc(entry.summary_preview || "")}</textarea>
                  </div>
                `,
                footerHtml: `
                  <button type="button" class="btn" id="mae-edit-cancel">取消</button>
                  <button type="button" class="btn btn-primary" id="mae-edit-save">保存修改</button>
                `,
                onMount: (box, close) => {
                  box.querySelector("#mae-edit-cancel").onclick = close;
                  const saveEditBtn = box.querySelector("#mae-edit-save");
                  saveEditBtn.onclick = async () => {
                    const newTitle = box.querySelector("#mae-edit-title").value.trim();
                    if (!newTitle) {
                      uiCtx.showToast("会议标题不能为空", "warning");
                      return;
                    }
                    saveEditBtn.disabled = true;
                    try {
                      await uiCtx.api.patch(`history/${encodeURIComponent(entry.entry_id)}`, {
                        title: newTitle,
                        meeting_date: box.querySelector("#mae-edit-date").value || null,
                        attendees: box.querySelector("#mae-edit-attendees").value.trim(),
                        summary_preview: box.querySelector("#mae-edit-summary").value.trim(),
                      });
                      uiCtx.showToast("已更新历史记录", "success");
                      close();
                      await loadHistory(historyPage);
                    } catch (err) {
                      uiCtx.showToast(err.message || "更新失败", "error");
                    } finally {
                      if (saveEditBtn.isConnected) saveEditBtn.disabled = false;
                    }
                  };
                },
              });
            };
          });

          historyListEl.querySelectorAll(".mae-hist-del-btn").forEach((btn) => {
            btn.onclick = async () => {
              const eid = btn.dataset.entryId;
              const ok = await uiCtx.confirmDialog({
                title: "删除历史记录",
                message: "仅移除本插件中的提取历史记录，已落库的会议记录、任务和问题不会受影响。确认删除？",
                confirmText: "确认删除",
                dangerLevel: "medium",
              });
              if (!ok) return;
              try {
                await uiCtx.api.del(`history/${encodeURIComponent(eid)}`);
                selectedHistoryIds.delete(eid);
                uiCtx.showToast("已删除提取历史记录", "success");
                await loadHistory(historyPage);
              } catch (err) {
                uiCtx.showToast(err.message || "删除失败", "error");
              }
            };
          });
        }

        uiCtx.renderPagination(historyPaginationEl, {
          page: historyPage,
          pageSize: historyPageSize,
          total,
          onPageChange: (nextPage) => loadHistory(nextPage),
        });
      } catch (err) {
        historyListEl.innerHTML = `<div class="mae-empty" style="color:var(--color-danger)">加载历史记录失败：${esc(err.message)}</div>`;
        uiCtx.showToast(err.message || "加载历史记录失败", "error");
      }
    }

    // Event bindings
    container.querySelector("#mae-sample-btn").onclick = () => {
      titleEl.value = SAMPLE_MEETING.title;
      if (!dateEl.value) dateEl.value = localTodayStr();
      attendeesEl.value = SAMPLE_MEETING.attendees;
      rawTextEl.value = SAMPLE_MEETING.raw_text;
      uiCtx.showToast("已填入示例会议纪要，可点击「智能提取」体验", "info");
    };

    container.querySelector("#mae-manual-btn").onclick = () => {
      previewState.visible = true;
      commitResultEl.classList.add("hidden");
      renderPreviewPanel();
      previewCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
    };

    container.querySelector("#mae-clear-btn").onclick = () => {
      titleEl.value = "";
      dateEl.value = localTodayStr();
      attendeesEl.value = "";
      projectEl.value = "";
      rawTextEl.value = "";
      previewState = {
        visible: false,
        used_ai: false,
        summary: "",
        decisions: [],
        action_items: [],
        risks: [],
      };
      commitResultEl.classList.add("hidden");
      renderPreviewPanel();
    };

    extractBtn.onclick = async () => {
      const rawText = rawTextEl.value.trim();
      if (!rawText) {
        uiCtx.showToast("请先输入或粘贴会议纪要原文", "warning");
        rawTextEl.focus();
        return;
      }
      extractBtn.disabled = true;
      const oldText = extractBtn.textContent;
      extractBtn.textContent = "⏳ 正在提取…";
      commitResultEl.classList.add("hidden");
      try {
        const res = await uiCtx.api.post("extract", {
          title: titleEl.value.trim(),
          meeting_date: dateEl.value || localTodayStr(),
          attendees: attendeesEl.value.trim(),
          project_id: projectEl.value || null,
          raw_text: rawText,
          use_ai: useAiEl.checked,
        });
        previewState = {
          visible: true,
          used_ai: Boolean(res?.used_ai),
          summary: res?.summary || "",
          decisions: Array.isArray(res?.decisions) ? res.decisions : [],
          action_items: Array.isArray(res?.action_items) ? res.action_items : [],
          risks: Array.isArray(res?.risks) ? res.risks : [],
        };
        renderPreviewPanel();
        previewCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
        uiCtx.showToast(
          previewState.used_ai ? "已完成 AI 智能提取，请校对后落库" : "已完成本地规则提取，请校对后落库",
          "success"
        );
      } catch (err) {
        uiCtx.showToast(err.message || "提取失败", "error");
      } finally {
        extractBtn.disabled = false;
        extractBtn.textContent = oldText;
      }
    };

    container.querySelector("#mae-add-decision-btn").onclick = () => {
      syncPreviewFromDom();
      previewState.decisions.push("");
      renderPreviewPanel();
    };

    container.querySelector("#mae-add-action-btn").onclick = () => {
      syncPreviewFromDom();
      previewState.action_items.push({
        title: "",
        owner: "",
        due_date: "",
        priority: defaultPriority,
      });
      renderPreviewPanel();
    };

    container.querySelector("#mae-add-risk-btn").onclick = () => {
      syncPreviewFromDom();
      previewState.risks.push({
        title: "",
        severity: "medium",
        detail: "",
      });
      renderPreviewPanel();
    };

    commitBtn.onclick = async () => {
      syncPreviewFromDom();
      const saveRecord = container.querySelector("#mae-opt-record").checked;
      const createTasks = container.querySelector("#mae-opt-tasks").checked;
      const createProblems = container.querySelector("#mae-opt-problems").checked;

      if (!saveRecord && !createTasks && !createProblems) {
        uiCtx.showToast("请至少勾选一项落库目标", "warning");
        return;
      }

      commitBtn.disabled = true;
      const oldText = commitBtn.textContent;
      commitBtn.textContent = "⏳ 正在落库…";
      try {
        const res = await uiCtx.api.post("commit", {
          title: titleEl.value.trim(),
          meeting_date: dateEl.value || localTodayStr(),
          attendees: attendeesEl.value.trim(),
          project_id: projectEl.value || null,
          summary: previewState.summary,
          decisions: previewState.decisions.map((d) => d.trim()).filter(Boolean),
          action_items: previewState.action_items
            .filter((it) => (it.title || "").trim())
            .map((it) => ({
              title: it.title.trim(),
              owner: (it.owner || "").trim(),
              due_date: (it.due_date || "").trim(),
              priority: it.priority || defaultPriority,
            })),
          risks: previewState.risks
            .filter((rk) => (rk.title || "").trim())
            .map((rk) => ({
              title: rk.title.trim(),
              severity: rk.severity || "medium",
              detail: (rk.detail || "").trim(),
            })),
          save_record: saveRecord,
          create_tasks: createTasks,
          create_problems: createProblems,
        });

        commitResultEl.classList.remove("hidden");
        commitResultEl.innerHTML = `
          <div class="mae-commit-result-title">✅ 落库执行完成</div>
          <div class="mae-commit-result-links">${formatCommitResultHtml(res || {})}</div>
        `;
        uiCtx.showToast("会议纪要与行动项已成功落库", "success");
        await uiCtx.refreshLookups?.();
        await loadHistory(1);
      } catch (err) {
        uiCtx.showToast(err.message || "落库执行失败", "error");
      } finally {
        commitBtn.disabled = false;
        commitBtn.textContent = oldText;
      }
    };

    pageSizeEl.onchange = () => {
      historyPageSize = Number(pageSizeEl.value) || 6;
      loadHistory(1);
    };

    historyQEl.oninput = () => {
      historyQuery = historyQEl.value;
      if (historyFilterTimer) clearTimeout(historyFilterTimer);
      historyFilterTimer = setTimeout(() => {
        loadHistory(1);
      }, 220);
    };

    historySelAllBtn.onclick = () => {
      const cbs = Array.from(historyListEl.querySelectorAll(".mae-hist-cb"));
      if (!cbs.length) return;
      const allChecked = cbs.every((cb) => cb.checked);
      cbs.forEach((cb) => {
        cb.checked = !allChecked;
        const eid = cb.dataset.entryId;
        if (!allChecked) selectedHistoryIds.add(eid);
        else selectedHistoryIds.delete(eid);
      });
      updateBatchDeleteBtn();
    };

    historyBatchDelBtn.onclick = async () => {
      const ids = Array.from(selectedHistoryIds);
      if (!ids.length) {
        uiCtx.showToast("请先勾选要删除的历史记录", "warning");
        return;
      }
      const ok = await uiCtx.confirmDialog({
        title: "批量删除历史记录",
        message: `确认批量移除选中的 ${ids.length} 条提取历史记录？已落库的会议记录、任务和问题不会受影响。`,
        confirmText: "确认删除",
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        const res = await uiCtx.api.post("history/batch", { entry_ids: ids });
        ids.forEach((id) => selectedHistoryIds.delete(id));
        updateBatchDeleteBtn();
        uiCtx.showToast(`已批量删除 ${res?.deleted_count ?? ids.length} 条历史记录`, "success");
        await loadHistory(historyPage);
      } catch (err) {
        uiCtx.showToast(err.message || "批量删除失败", "error");
      }
    };

    await Promise.all([loadMeta(), loadHistory(1)]);

    const handoffRaw = localStorage.getItem("worklog_audio_to_meeting_text");
    if (handoffRaw) {
      localStorage.removeItem("worklog_audio_to_meeting_text");
      try {
        const payload = JSON.parse(handoffRaw);
        if (payload?.title && !titleEl.value.trim()) titleEl.value = payload.title;
        if (payload?.raw_text) rawTextEl.value = payload.raw_text;
        uiCtx.showToast("已导入音频转写逐字稿，可点击「智能提取」", "info");
      } catch (_) {}
    }
  }

  async function renderDashboardWidget(bodyEl) {
    bodyEl.innerHTML = `<div class="mae-widget-loading">加载最近会议提取记录…</div>`;
    try {
      const res = await uiCtx.api.get("history?page=1&page_size=4");
      const items = res?.items || [];
      const total = Number(res?.total || 0);
      const listHtml = items.length
        ? items
            .map(
              (it) => `
                <div class="mae-widget-row">
                  <div class="mae-widget-title">
                    ${it.record_id ? `<a href="#/notes/${esc(it.record_id)}">${esc(it.title)}</a>` : esc(it.title)}
                  </div>
                  <div class="mae-widget-meta">
                    <span>${esc(it.meeting_date || "")}</span>
                    <span>任务 ${Number(it.tasks_created || 0)} · 风险 ${Number(it.problems_created || 0)}</span>
                  </div>
                </div>
              `
            )
            .join("")
        : `<div class="mae-empty-inline">暂无已提取会议纪要</div>`;

      bodyEl.innerHTML = `
        <div class="mae-widget-wrap">
          <div class="mae-widget-head">
            <span class="badge">累计提取 ${total} 场</span>
            <a href="#/meeting-extractor" class="btn btn-sm btn-primary">打开提取器</a>
          </div>
          <div class="mae-widget-list">${listHtml}</div>
        </div>
      `;
    } catch (err) {
      bodyEl.innerHTML = `<div class="mae-empty-inline" style="color:var(--color-danger)">加载失败：${esc(err.message)}</div>`;
    }
  }

  uiCtx.registerRoute("meeting-extractor", {
    label: "会议纪要提取",
    icon: "🎙️",
    render: renderExtractorPage,
  });

  uiCtx.registerDashboardWidget({
    id: "meeting-widget",
    title: "🎙️ 会议行动项提取",
    defaultHidden: true,
    render: renderDashboardWidget,
  });
}
