export function register(uiCtx) {
  const esc = uiCtx.escapeHtml;

  const TRIGGER_META = {
    record_with_tag: {
      label: "工作记录包含标签/关键词",
      short: "工作记录匹配",
      badge: "记录触发",
    },
    knowledge_with_tag: {
      label: "知识文档包含标签/关键词",
      short: "知识文档匹配",
      badge: "知识触发",
    },
    task_overdue: {
      label: "存在逾期未完成任务",
      short: "逾期任务巡检",
      badge: "任务触发",
    },
    problem_open_stale: {
      label: "问题长期未关闭/滞留",
      short: "问题滞留巡检",
      badge: "问题触发",
    },
  };

  const ACTION_META = {
    create_task: {
      label: "自动创建待办任务",
      short: "创建任务",
    },
    create_record: {
      label: "自动生成工作记录",
      short: "生成记录",
    },
    create_knowledge: {
      label: "自动沉淀至知识库",
      short: "沉淀知识",
    },
    mark_knowledge_status: {
      label: "更新知识文档阅读状态",
      short: "更新阅读状态",
    },
  };

  const RECORD_TYPE_LABELS = {
    log: "日志 (log)",
    note: "笔记 (note)",
    inbox: "收集箱 (inbox)",
    idea: "想法 (idea)",
    snippet: "片段 (snippet)",
    meeting: "会议 (meeting)",
  };

  const READING_STATUS_LABELS = {
    unread: "未读 (unread)",
    reading: "在读 (reading)",
    read: "已读 (read)",
  };

  function describeTrigger(rule) {
    const t = rule.trigger_type;
    const p = rule.trigger_param || {};
    if (t === "record_with_tag") {
      return `记录包含「${p.tag_or_keyword || ""}」`;
    }
    if (t === "knowledge_with_tag") {
      return `知识包含「${p.tag_or_keyword || ""}」`;
    }
    if (t === "task_overdue") {
      const cap = Number(p.max_items || 0);
      return cap > 0 ? `逾期任务（最多 ${cap} 条/日）` : "逾期任务（全部汇总/日）";
    }
    if (t === "problem_open_stale") {
      return `问题滞留 ≥ ${p.stale_days || 3} 天`;
    }
    return TRIGGER_META[t]?.label || t;
  }

  function describeAction(rule) {
    const a = rule.action_type;
    const p = rule.action_param || {};
    if (a === "create_task") {
      const prio = p.priority || "P1";
      const due = p.due_offset_days !== null && p.due_offset_days !== undefined ? `+${p.due_offset_days}天截止` : "无截止日";
      return `创建 ${prio} 任务（${due}）`;
    }
    if (a === "create_record") {
      const rtype = p.record_type || "log";
      const tags = (p.tags || []).slice(0, 2).join(", ");
      return `生成 ${rtype} 记录${tags ? ` · #${tags}` : ""}`;
    }
    if (a === "create_knowledge") {
      const st = p.reading_status || "unread";
      return `沉淀知识文档（${READING_STATUS_LABELS[st] || st}）`;
    }
    if (a === "mark_knowledge_status") {
      const st = p.reading_status || "read";
      return `标记为「${READING_STATUS_LABELS[st] || st}」`;
    }
    return ACTION_META[a]?.label || a;
  }

  function fmtTime(iso) {
    if (!iso) return "尚未执行";
    if (typeof uiCtx.formatTimeShort === "function") {
      try {
        return uiCtx.formatTimeShort(iso);
      } catch (_) {}
    }
    return String(iso).replace("T", " ").slice(0, 16);
  }

  function renderTriggerFieldsHtml(triggerType, param = {}) {
    if (triggerType === "record_with_tag" || triggerType === "knowledge_with_tag") {
      const hint = triggerType === "record_with_tag"
        ? "匹配工作记录的标签或标题（无需输入 # 号，支持模糊包含）"
        : "匹配知识文档的标签或标题（无需输入 # 号，支持模糊包含）";
      return `
        <div class="form-group">
          <label class="form-label" for="ar-tp-keyword">标签或关键词 *</label>
          <input id="ar-tp-keyword" class="input" maxlength="100" value="${esc(param.tag_or_keyword || "")}" placeholder="例如：待办、归档、周报" />
          <div class="ar-field-hint">${esc(hint)}</div>
        </div>
      `;
    }
    if (triggerType === "task_overdue") {
      const maxItems = param.max_items !== undefined ? param.max_items : 10;
      return `
        <div class="form-group">
          <label class="form-label" for="ar-tp-max-items">单次汇总逾期任务条数上限（0 表示不限制）</label>
          <input id="ar-tp-max-items" type="number" min="0" max="500" class="input" value="${esc(String(maxItems))}" />
          <div class="ar-field-hint">逾期任务规则每日最多触发一次，避免定时巡检重复生成提醒</div>
        </div>
      `;
    }
    if (triggerType === "problem_open_stale") {
      const staleDays = param.stale_days !== undefined ? param.stale_days : 3;
      return `
        <div class="form-group">
          <label class="form-label" for="ar-tp-stale-days">滞留判定天数（天）*</label>
          <input id="ar-tp-stale-days" type="number" min="1" max="3650" class="input" value="${esc(String(staleDays))}" />
          <div class="ar-field-hint">扫描处于 open 或 investigating 状态且创建时间超过该天数的问题</div>
        </div>
      `;
    }
    return "";
  }

  function renderActionFieldsHtml(actionType, param = {}) {
    if (actionType === "create_task") {
      const prio = param.priority || "P1";
      const offset = param.due_offset_days !== undefined && param.due_offset_days !== null ? param.due_offset_days : 1;
      const prefix = param.title_prefix || "";
      return `
        <div class="ar-form-grid-2">
          <div class="form-group">
            <label class="form-label" for="ar-ap-priority">任务优先级</label>
            <select id="ar-ap-priority" class="select ar-select">
              <option value="P0" ${prio === "P0" ? "selected" : ""}>P0（紧急）</option>
              <option value="P1" ${prio === "P1" ? "selected" : ""}>P1（高优先级）</option>
              <option value="P2" ${prio === "P2" ? "selected" : ""}>P2（普通）</option>
              <option value="P3" ${prio === "P3" ? "selected" : ""}>P3（低优先级）</option>
            </select>
          </div>
          <div class="form-group">
            <label class="form-label" for="ar-ap-due-offset">截止时间偏移（天，0=当天）</label>
            <input id="ar-ap-due-offset" type="number" min="0" max="3650" class="input" value="${esc(String(offset))}" />
          </div>
        </div>
        <div class="form-group">
          <label class="form-label" for="ar-ap-prefix">任务标题前缀（可选）</label>
          <input id="ar-ap-prefix" class="input" maxlength="60" value="${esc(prefix)}" placeholder="例如：[自动跟进]" />
        </div>
      `;
    }
    if (actionType === "create_record") {
      const rtype = param.record_type || "log";
      const tagsStr = Array.isArray(param.tags) ? param.tags.join(", ") : "自动化提醒";
      const tpl = param.title_template || "";
      return `
        <div class="ar-form-grid-2">
          <div class="form-group">
            <label class="form-label" for="ar-ap-record-type">工作记录类型</label>
            <select id="ar-ap-record-type" class="select ar-select">
              ${Object.entries(RECORD_TYPE_LABELS)
                .map(([k, lbl]) => `<option value="${k}" ${rtype === k ? "selected" : ""}>${esc(lbl)}</option>`)
                .join("")}
            </select>
          </div>
          <div class="form-group">
            <label class="form-label" for="ar-ap-tags">附加标签（逗号分隔）</label>
            <input id="ar-ap-tags" class="input" value="${esc(tagsStr)}" placeholder="自动化提醒, 巡检" />
          </div>
        </div>
        <div class="form-group">
          <label class="form-label" for="ar-ap-title-tpl">标题模板（可选，支持 {date} 与 {title}）</label>
          <input id="ar-ap-title-tpl" class="input" maxlength="120" value="${esc(tpl)}" placeholder="例如：逾期任务提醒 ({date})" />
        </div>
      `;
    }
    if (actionType === "create_knowledge") {
      const status = param.reading_status || "unread";
      const tagsStr = Array.isArray(param.tags) ? param.tags.join(", ") : "";
      return `
        <div class="ar-form-grid-2">
          <div class="form-group">
            <label class="form-label" for="ar-ap-reading-status">初始阅读状态</label>
            <select id="ar-ap-reading-status" class="select ar-select">
              ${Object.entries(READING_STATUS_LABELS)
                .map(([k, lbl]) => `<option value="${k}" ${status === k ? "selected" : ""}>${esc(lbl)}</option>`)
                .join("")}
            </select>
          </div>
          <div class="form-group">
            <label class="form-label" for="ar-ap-ktags">附加标签（逗号分隔，可选）</label>
            <input id="ar-ap-ktags" class="input" value="${esc(tagsStr)}" placeholder="自动化归档" />
          </div>
        </div>
      `;
    }
    if (actionType === "mark_knowledge_status") {
      const status = param.reading_status || "read";
      return `
        <div class="form-group">
          <label class="form-label" for="ar-ap-mark-status">目标阅读状态</label>
          <select id="ar-ap-mark-status" class="select ar-select">
            ${Object.entries(READING_STATUS_LABELS)
              .map(([k, lbl]) => `<option value="${k}" ${status === k ? "selected" : ""}>${esc(lbl)}</option>`)
              .join("")}
          </select>
          <div class="ar-field-hint">仅支持配合「知识文档包含标签/关键词」触发条件使用</div>
        </div>
      `;
    }
    return "";
  }

  function openRuleEditorModal(existingRule, onSaved) {
    const isEdit = Boolean(existingRule);
    const initial = existingRule || {
      name: "",
      description: "",
      enabled: true,
      trigger_type: "record_with_tag",
      trigger_param: { tag_or_keyword: "" },
      action_type: "create_task",
      action_param: { priority: "P1", due_offset_days: 1, title_prefix: "" },
    };

    let currentTrigger = initial.trigger_type;
    let currentAction = initial.action_type;

    const buildActionOptions = (trigType, selectedAction) => {
      return Object.entries(ACTION_META)
        .filter(([k]) => k !== "mark_knowledge_status" || trigType === "knowledge_with_tag")
        .map(([k, m]) => `<option value="${k}" ${selectedAction === k ? "selected" : ""}>${esc(m.label)}</option>`)
        .join("");
    };

    uiCtx.openModal({
      title: isEdit ? `编辑规则：${existingRule.name}` : "新建自动化规则",
      bodyHtml: `
        <div class="ar-modal-form">
          <div class="form-group">
            <label class="form-label" for="ar-rule-name">规则名称 *</label>
            <input id="ar-rule-name" class="input" maxlength="120" value="${esc(initial.name)}" placeholder="例如：包含 #紧急 标签的记录自动创建 P0 任务" />
          </div>
          <div class="form-group">
            <label class="form-label" for="ar-rule-desc">规则说明（可选）</label>
            <input id="ar-rule-desc" class="input" maxlength="400" value="${esc(initial.description || "")}" placeholder="简要描述此规则的自动化用途" />
          </div>

          <div class="ar-section-box">
            <div class="ar-section-title">IF · 触发条件</div>
            <div class="form-group">
              <label class="form-label" for="ar-trigger-type">触发器类型</label>
              <select id="ar-trigger-type" class="select ar-select">
                ${Object.entries(TRIGGER_META)
                  .map(([k, m]) => `<option value="${k}" ${currentTrigger === k ? "selected" : ""}>${esc(m.label)}</option>`)
                  .join("")}
              </select>
            </div>
            <div id="ar-trigger-params-wrap">
              ${renderTriggerFieldsHtml(currentTrigger, initial.trigger_param)}
            </div>
          </div>

          <div class="ar-section-box">
            <div class="ar-section-title">THEN · 执行动作</div>
            <div class="form-group">
              <label class="form-label" for="ar-action-type">执行动作类型</label>
              <select id="ar-action-type" class="select ar-select">
                ${buildActionOptions(currentTrigger, currentAction)}
              </select>
            </div>
            <div id="ar-action-params-wrap">
              ${renderActionFieldsHtml(currentAction, initial.action_param)}
            </div>
          </div>

          <label class="ar-checkbox-row">
            <input type="checkbox" id="ar-rule-enabled" ${initial.enabled ? "checked" : ""} />
            <span>保存后立即启用该规则</span>
          </label>
        </div>
      `,
      footerHtml: `
        <button type="button" class="btn" id="ar-modal-cancel">取消</button>
        <button type="button" class="btn btn-primary" id="ar-modal-save">${isEdit ? "保存修改" : "创建规则"}</button>
      `,
      onMount: (box, close) => {
        const triggerSel = box.querySelector("#ar-trigger-type");
        const actionSel = box.querySelector("#ar-action-type");
        const triggerWrap = box.querySelector("#ar-trigger-params-wrap");
        const actionWrap = box.querySelector("#ar-action-params-wrap");
        const saveBtn = box.querySelector("#ar-modal-save");
        const cancelBtn = box.querySelector("#ar-modal-cancel");

        triggerSel.onchange = () => {
          currentTrigger = triggerSel.value;
          triggerWrap.innerHTML = renderTriggerFieldsHtml(
            currentTrigger,
            currentTrigger === initial.trigger_type ? initial.trigger_param : {}
          );
          if (currentAction === "mark_knowledge_status" && currentTrigger !== "knowledge_with_tag") {
            currentAction = "create_task";
          }
          actionSel.innerHTML = buildActionOptions(currentTrigger, currentAction);
          actionSel.value = currentAction;
          actionWrap.innerHTML = renderActionFieldsHtml(
            currentAction,
            currentAction === initial.action_type ? initial.action_param : {}
          );
        };

        actionSel.onchange = () => {
          currentAction = actionSel.value;
          actionWrap.innerHTML = renderActionFieldsHtml(
            currentAction,
            currentAction === initial.action_type ? initial.action_param : {}
          );
        };

        cancelBtn.onclick = close;

        saveBtn.onclick = async () => {
          const name = box.querySelector("#ar-rule-name").value.trim();
          const description = box.querySelector("#ar-rule-desc").value.trim();
          const enabled = box.querySelector("#ar-rule-enabled").checked;

          if (!name) {
            uiCtx.showToast("请填写规则名称", "warning");
            return;
          }

          const trigger_param = {};
          if (currentTrigger === "record_with_tag" || currentTrigger === "knowledge_with_tag") {
            const kw = box.querySelector("#ar-tp-keyword")?.value.trim() || "";
            if (!kw) {
              uiCtx.showToast("请填写触发标签或关键词", "warning");
              return;
            }
            trigger_param.tag_or_keyword = kw;
          } else if (currentTrigger === "task_overdue") {
            const val = Number(box.querySelector("#ar-tp-max-items")?.value ?? 10);
            trigger_param.max_items = Number.isFinite(val) && val >= 0 ? Math.floor(val) : 10;
          } else if (currentTrigger === "problem_open_stale") {
            const val = Number(box.querySelector("#ar-tp-stale-days")?.value ?? 3);
            trigger_param.stale_days = Number.isFinite(val) && val >= 1 ? Math.floor(val) : 3;
          }

          const action_param = {};
          if (currentAction === "create_task") {
            action_param.priority = box.querySelector("#ar-ap-priority")?.value || "P1";
            const rawDue = box.querySelector("#ar-ap-due-offset")?.value;
            action_param.due_offset_days = rawDue === "" || rawDue === undefined ? 1 : Math.max(0, Math.floor(Number(rawDue) || 0));
            action_param.title_prefix = box.querySelector("#ar-ap-prefix")?.value || "";
          } else if (currentAction === "create_record") {
            action_param.record_type = box.querySelector("#ar-ap-record-type")?.value || "log";
            const rawTags = box.querySelector("#ar-ap-tags")?.value || "";
            action_param.tags = rawTags.split(/[,，]/).map((s) => s.trim().replace(/^#/, "")).filter(Boolean);
            const tpl = box.querySelector("#ar-ap-title-tpl")?.value.trim() || "";
            if (tpl) action_param.title_template = tpl;
          } else if (currentAction === "create_knowledge") {
            action_param.reading_status = box.querySelector("#ar-ap-reading-status")?.value || "unread";
            const rawTags = box.querySelector("#ar-ap-ktags")?.value || "";
            action_param.tags = rawTags.split(/[,，]/).map((s) => s.trim().replace(/^#/, "")).filter(Boolean);
            action_param.art_type = "article";
          } else if (currentAction === "mark_knowledge_status") {
            action_param.reading_status = box.querySelector("#ar-ap-mark-status")?.value || "read";
          }

          saveBtn.disabled = true;
          try {
            const payload = {
              name,
              description,
              enabled,
              trigger_type: currentTrigger,
              trigger_param,
              action_type: currentAction,
              action_param,
            };
            if (isEdit) {
              await uiCtx.api.patch(`rules/${encodeURIComponent(existingRule.id)}`, payload);
              uiCtx.showToast("规则已更新", "success");
            } else {
              await uiCtx.api.post("rules", payload);
              uiCtx.showToast("新规则已创建", "success");
            }
            close();
            await onSaved?.();
          } catch (err) {
            uiCtx.showToast(err.message || "保存规则失败", "error");
          } finally {
            saveBtn.disabled = false;
          }
        };
      },
    });
  }

  function openDryRunModal(rule, preview, onConfirmRun) {
    const matches = preview.matches || [];
    const listHtml = matches.length
      ? matches
          .map(
            (m) => `
          <div class="ar-preview-item">
            <div class="ar-preview-head">
              <span class="badge">${esc(m.entity_type)}</span>
              <a class="ar-preview-title" href="${esc(m.href)}">${esc(m.title)}</a>
            </div>
            <div class="ar-preview-sub">${esc(m.subtitle || "")}</div>
            <div class="ar-preview-plan">→ 计划执行：${esc(m.planned_action)}</div>
          </div>
        `
          )
          .join("")
      : `<div class="ar-empty-box">未命中新的待处理对象（已去重跳过 ${esc(String(preview.already_fired_count || 0))} 项）。</div>`;

    uiCtx.openModal({
      title: `🧪 试运行预览：${rule.name}`,
      bodyHtml: `
        <div class="ar-preview-summary">${esc(preview.summary || "")}</div>
        <div class="ar-preview-list">${listHtml}</div>
      `,
      footerHtml: `
        <button type="button" class="btn" id="ar-dry-close">关闭</button>
        ${matches.length ? `<button type="button" class="btn btn-primary" id="ar-dry-exec">▶ 确认立即执行 (${matches.length})</button>` : ""}
      `,
      onMount: (box, close) => {
        box.querySelector("#ar-dry-close").onclick = close;
        const execBtn = box.querySelector("#ar-dry-exec");
        if (execBtn) {
          execBtn.onclick = async () => {
            execBtn.disabled = true;
            close();
            await onConfirmRun?.();
          };
        }
      },
    });
  }

  function debounceLocal(fn, delay = 220) {
    let timer = null;
    return (...args) => {
      clearTimeout(timer);
      timer = setTimeout(() => fn(...args), delay);
    };
  }

  function openBatchDryRunModal(batchPreview, onConfirmRunAll) {
    const results = batchPreview.results || [];
    const totalMatched = Number(batchPreview.total_matched || 0);
    const sectionsHtml = results
      .map((res) => {
        const matches = res.matches || [];
        const itemsHtml = matches.length
          ? matches
              .slice(0, 5)
              .map(
                (m) => `
              <div class="ar-preview-item">
                <div class="ar-preview-head">
                  <span class="badge">${esc(m.entity_type)}</span>
                  <a class="ar-preview-title" href="${esc(m.href)}">${esc(m.title)}</a>
                </div>
                <div class="ar-preview-plan">→ ${esc(m.planned_action)}</div>
              </div>
            `
              )
              .join("")
          : `<div class="ar-field-hint">未命中新对象（已去重 ${esc(String(res.already_fired_count || 0))} 项）</div>`;
        return `
          <div class="ar-section-box" style="margin-bottom:10px">
            <div class="ar-section-title" style="margin-bottom:6px">${esc(res.rule_name || res.rule_id)} · 命中 ${esc(String(matches.length))} 项</div>
            ${itemsHtml}
          </div>
        `;
      })
      .join("");

    uiCtx.openModal({
      title: `🧪 批量试运行预览 (${results.length} 条规则)`,
      bodyHtml: `
        <div class="ar-preview-summary">共评估 <strong>${esc(String(results.length))}</strong> 条规则，合计待触发 <strong>${esc(String(totalMatched))}</strong> 项动作。</div>
        <div class="ar-preview-list">${sectionsHtml}</div>
      `,
      footerHtml: `
        <button type="button" class="btn" id="ar-bdry-close">关闭</button>
        ${totalMatched ? `<button type="button" class="btn btn-primary" id="ar-bdry-exec">▶ 确认批量执行 (${totalMatched})</button>` : ""}
      `,
      onMount: (box, close) => {
        box.querySelector("#ar-bdry-close").onclick = close;
        const execBtn = box.querySelector("#ar-bdry-exec");
        if (execBtn) {
          execBtn.onclick = async () => {
            execBtn.disabled = true;
            close();
            await onConfirmRunAll?.();
          };
        }
      },
    });
  }

  async function renderPage(container) {
    let filterQ = "";
    let filterEnabled = "";
    let filterKind = "";
    let filterTrigger = "";
    let filterAction = "";
    let sortBy = "default";
    let loadSeq = 0;
    const expandedRuleIds = new Set();
    const selectedRuleIds = new Set();
    let state = {
      rules: [],
      total_filtered: 0,
      stats: { total_rules: 0, enabled_rules: 0, total_runs: 0, total_fired_keys: 0 },
      engine_config: { poll_interval_minutes: 15, enabled_engine: true },
      logs: { items: [], total: 0, page: 1, page_size: 10 },
    };

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">⚡ 轻量化自动化规则引擎</h1>
          <div class="ar-subtitle" id="ar-engine-subtitle">声明式 If-Then 规则引擎 · 支持幂等去重、试运行预览与定时自动巡检</div>
        </div>
        <div class="ar-header-actions">
          <a href="#/settings?plugin=automation-rules" class="btn btn-sm" id="ar-settings-link">⚙️ 引擎参数</a>
          <button type="button" class="btn btn-sm" id="ar-new-rule-btn">+ 新建规则</button>
          <button type="button" class="btn btn-sm btn-primary" id="ar-run-all-btn">⚡ 立即巡检全部启用规则</button>
        </div>
      </div>

      <div class="ar-kpi-grid">
        <div class="card ar-kpi-card">
          <div class="ar-kpi-label">规则总数</div>
          <div class="ar-kpi-value" id="ar-stat-total">0</div>
        </div>
        <div class="card ar-kpi-card">
          <div class="ar-kpi-label">已启用规则</div>
          <div class="ar-kpi-value ar-kpi-primary" id="ar-stat-enabled">0</div>
        </div>
        <div class="card ar-kpi-card">
          <div class="ar-kpi-label">累计触发巡检</div>
          <div class="ar-kpi-value" id="ar-stat-runs">0</div>
        </div>
        <div class="card ar-kpi-card">
          <div class="ar-kpi-label">幂等去重记录</div>
          <div class="ar-kpi-value ar-kpi-success" id="ar-stat-fired">0</div>
        </div>
      </div>

      <div class="card ar-section-card">
        <div class="ar-card-head">
          <div>
            <h2 class="card-title" style="margin:0">自动化规则列表 <span class="badge" id="ar-filtered-count">0 条</span></h2>
            <div class="ar-card-hint">默认折叠展示摘要，点击规则行可展开查看触发条件、执行动作与操作按钮</div>
          </div>
          <div class="ar-card-head-actions">
            <button type="button" class="btn btn-sm" id="ar-expand-all-btn">全部展开</button>
            <button type="button" class="btn btn-sm" id="ar-collapse-all-btn">全部折叠</button>
            <button type="button" class="btn btn-sm" id="ar-refresh-btn">↻ 刷新</button>
          </div>
        </div>

        <div class="ar-filter-bar" id="ar-filter-bar" role="search" aria-label="自动化规则筛选与排序">
          <div class="ar-filter-row">
            <input id="ar-filter-q" type="search" class="input task-filter-search" placeholder="搜索规则名称、说明、标签或参数关键词…" aria-label="搜索规则" />
            <select id="ar-filter-status" class="select select-sm task-filter-select" aria-label="按启用状态筛选">
              <option value="">全部状态</option>
              <option value="enabled">已启用</option>
              <option value="disabled">已停用</option>
            </select>
            <select id="ar-filter-kind" class="select select-sm task-filter-select" aria-label="按规则来源筛选">
              <option value="">全部来源</option>
              <option value="preset">预设模板</option>
              <option value="custom">自定义规则</option>
            </select>
          </div>
          <div class="ar-filter-row">
            <select id="ar-filter-trigger" class="select select-sm task-filter-select" aria-label="按触发条件筛选">
              <option value="">全部触发条件</option>
              ${Object.entries(TRIGGER_META)
                .map(([k, m]) => `<option value="${esc(k)}">${esc(m.label)}</option>`)
                .join("")}
            </select>
            <select id="ar-filter-action" class="select select-sm task-filter-select" aria-label="按执行动作筛选">
              <option value="">全部执行动作</option>
              ${Object.entries(ACTION_META)
                .map(([k, m]) => `<option value="${esc(k)}">${esc(m.label)}</option>`)
                .join("")}
            </select>
            <select id="ar-filter-sort" class="select select-sm task-filter-select" aria-label="规则排序方式">
              <option value="default">默认顺序</option>
              <option value="-updated_at">最近更新优先</option>
              <option value="-run_count">执行次数最多</option>
              <option value="-last_run_at">最近执行优先</option>
              <option value="name">名称排序</option>
            </select>
            <button type="button" class="btn btn-sm ar-filter-reset-btn" id="ar-filter-reset">重置筛选</button>
          </div>
        </div>

        <div class="ar-batch-bar" id="ar-batch-bar">
          <div class="ar-batch-left">
            <label class="ar-check-inline">
              <input type="checkbox" id="ar-select-all" />
              <span>全选当前列表</span>
            </label>
            <span class="badge" id="ar-sel-count">已选 0 条</span>
            <button type="button" class="btn btn-sm hidden" id="ar-clear-sel">取消选择</button>
          </div>
          <div class="ar-batch-actions">
            <button type="button" class="btn btn-sm" id="ar-batch-enable" disabled>✅ 批量启用</button>
            <button type="button" class="btn btn-sm" id="ar-batch-disable" disabled>⏸️ 批量停用</button>
            <button type="button" class="btn btn-sm" id="ar-batch-dry" disabled>🧪 批量试运行</button>
            <button type="button" class="btn btn-sm btn-primary" id="ar-batch-run" disabled>▶ 批量执行</button>
            <button type="button" class="btn btn-sm btn-danger" id="ar-batch-delete" disabled>🗑️ 批量删除</button>
          </div>
        </div>

        <div id="ar-rules-list" class="ar-rules-list">
          <div class="ar-empty-box">正在加载自动化规则…</div>
        </div>
      </div>

      <div class="card ar-section-card">
        <div class="ar-card-head">
          <div>
            <h2 class="card-title" style="margin:0">执行日志</h2>
            <div class="ar-card-hint">记录每次手动或定时巡检的命中统计与产出摘要</div>
          </div>
        </div>
        <div id="ar-logs-list" class="ar-logs-list">
          <div class="ar-empty-box">暂无执行日志</div>
        </div>
        <div id="ar-logs-pagination"></div>
      </div>
    `;

    const rulesListEl = container.querySelector("#ar-rules-list");
    const logsListEl = container.querySelector("#ar-logs-list");
    const logsPagEl = container.querySelector("#ar-logs-pagination");
    const subtitleEl = container.querySelector("#ar-engine-subtitle");
    const filteredCountEl = container.querySelector("#ar-filtered-count");
    const runAllBtn = container.querySelector("#ar-run-all-btn");
    const newRuleBtn = container.querySelector("#ar-new-rule-btn");
    const refreshBtn = container.querySelector("#ar-refresh-btn");
    const expandAllBtn = container.querySelector("#ar-expand-all-btn");
    const collapseAllBtn = container.querySelector("#ar-collapse-all-btn");
    const qEl = container.querySelector("#ar-filter-q");
    const statusEl = container.querySelector("#ar-filter-status");
    const kindEl = container.querySelector("#ar-filter-kind");
    const triggerEl = container.querySelector("#ar-filter-trigger");
    const actionEl = container.querySelector("#ar-filter-action");
    const sortEl = container.querySelector("#ar-filter-sort");
    const resetFilterBtn = container.querySelector("#ar-filter-reset");
    const selectAllCb = container.querySelector("#ar-select-all");
    const selCountEl = container.querySelector("#ar-sel-count");
    const clearSelBtn = container.querySelector("#ar-clear-sel");
    const batchEnableBtn = container.querySelector("#ar-batch-enable");
    const batchDisableBtn = container.querySelector("#ar-batch-disable");
    const batchDryBtn = container.querySelector("#ar-batch-dry");
    const batchRunBtn = container.querySelector("#ar-batch-run");
    const batchDeleteBtn = container.querySelector("#ar-batch-delete");

    function syncBatchUi() {
      const visibleIds = (state.rules || []).map((r) => r.id).filter(Boolean);
      const checkedVisible = visibleIds.filter((id) => selectedRuleIds.has(id)).length;
      const cnt = selectedRuleIds.size;
      if (selCountEl) selCountEl.textContent = `已选 ${cnt} 条`;
      if (selectAllCb) {
        selectAllCb.checked = visibleIds.length > 0 && checkedVisible === visibleIds.length;
        selectAllCb.indeterminate = checkedVisible > 0 && checkedVisible < visibleIds.length;
      }
      if (clearSelBtn) clearSelBtn.classList.toggle("hidden", cnt === 0);
      if (batchEnableBtn) batchEnableBtn.disabled = cnt === 0;
      if (batchDisableBtn) batchDisableBtn.disabled = cnt === 0;
      if (batchDryBtn) batchDryBtn.disabled = cnt === 0;
      if (batchRunBtn) batchRunBtn.disabled = cnt === 0;
      if (batchDeleteBtn) batchDeleteBtn.disabled = cnt === 0;
    }

    async function loadData(logsPage = state.logs.page) {
      const seq = ++loadSeq;
      const qs = new URLSearchParams({
        page: String(logsPage),
        page_size: String(state.logs.page_size),
        sort: sortBy,
      });
      if (filterQ.trim()) qs.set("q", filterQ.trim());
      if (filterEnabled) qs.set("enabled", filterEnabled);
      if (filterKind) qs.set("source_kind", filterKind);
      if (filterTrigger) qs.set("trigger_type", filterTrigger);
      if (filterAction) qs.set("action_type", filterAction);
      try {
        const res = await uiCtx.api.get(`rules?${qs.toString()}`);
        if (seq !== loadSeq || !container.isConnected) return;
        state.rules = res.rules || [];
        state.total_filtered = Number(res.total_filtered ?? state.rules.length);
        state.stats = res.stats || state.stats;
        state.engine_config = res.engine_config || state.engine_config;
        state.logs = res.logs_page || state.logs;
        renderAll();
      } catch (err) {
        if (seq === loadSeq) {
          rulesListEl.innerHTML = `<div class="ar-empty-box ar-error">加载失败：${esc(err.message || "未知错误")}</div>`;
        }
      }
    }

    async function loadLogsPage(page) {
      try {
        const res = await uiCtx.api.get(`logs?page=${page}&page_size=${state.logs.page_size}`);
        state.logs = res;
        renderLogs();
      } catch (err) {
        uiCtx.showToast(err.message || "加载日志失败", "error");
      }
    }

    async function executeRule(rule, dryRun) {
      try {
        const res = await uiCtx.api.post(`rules/${encodeURIComponent(rule.id)}/run`, { dry_run: dryRun });
        if (dryRun) {
          openDryRunModal(rule, res, () => executeRule(rule, false));
          return;
        }
        uiCtx.showToast(res.summary || "执行完成", res.errors?.length ? "warning" : "success");
        await loadData(1);
      } catch (err) {
        uiCtx.showToast(err.message || "规则执行失败", "error");
      }
    }

    function renderStats() {
      container.querySelector("#ar-stat-total").textContent = String(state.stats.total_rules ?? 0);
      container.querySelector("#ar-stat-enabled").textContent = String(state.stats.enabled_rules ?? 0);
      container.querySelector("#ar-stat-runs").textContent = String(state.stats.total_runs ?? 0);
      container.querySelector("#ar-stat-fired").textContent = String(state.stats.total_fired_keys ?? 0);
      const ec = state.engine_config || {};
      const statusText = ec.enabled_engine
        ? `定时巡检已开启（每 ${ec.poll_interval_minutes || 15} 分钟）`
        : "定时巡检已暂停（可在插件设置中开启）";
      const busText = ec.realtime_event_bus
        ? "事件总线实时触发：已开启"
        : "事件总线实时触发：未开启（可在引擎参数中启用）";
      container.querySelector("#ar-engine-subtitle").textContent = `声明式 If-Then 规则引擎 · ${statusText} · ${busText}`;
      subtitleEl.textContent = `声明式 If-Then 规则引擎 · ${statusText}`;
    }

    function renderRules() {
      if (filteredCountEl) {
        filteredCountEl.textContent = `${state.rules.length} 条`;
      }
      if (!state.rules.length) {
        const hasFilter = Boolean(filterQ.trim() || filterEnabled || filterKind || filterTrigger || filterAction);
        rulesListEl.innerHTML = `<div class="ar-empty-box">${
          hasFilter
            ? "暂无符合当前筛选条件的规则，可点击「重置筛选」查看全部规则"
            : "暂无自动化规则，点击右上角「+ 新建规则」开始配置"
        }</div>`;
        syncBatchUi();
        return;
      }
      rulesListEl.innerHTML = state.rules
        .map((rule) => {
          const isEnabled = Boolean(rule.enabled);
          const isOpen = expandedRuleIds.has(rule.id);
          const isSelected = selectedRuleIds.has(rule.id);
          const tShort = TRIGGER_META[rule.trigger_type]?.short || rule.trigger_type;
          const aShort = ACTION_META[rule.action_type]?.short || rule.action_type;
          return `
            <details class="ar-rule-card ${isEnabled ? "" : "is-disabled"} ${isSelected ? "is-selected" : ""}" data-rule-id="${esc(rule.id)}" ${isOpen ? "open" : ""}>
              <summary class="ar-rule-summary">
                <div class="ar-rule-summary-left">
                  <input type="checkbox" class="ar-rule-cb" data-rule-cb="${esc(rule.id)}" ${isSelected ? "checked" : ""} aria-label="选择规则：${esc(rule.name)}" />
                  <span class="ar-rule-chevron">▸</span>
                  <span class="ar-rule-name">${esc(rule.name)}</span>
                  ${rule.is_preset ? `<span class="badge">预设模板</span>` : `<span class="badge badge-primary">自定义</span>`}
                  <span class="badge ${isEnabled ? "badge-success" : ""}">${isEnabled ? "已启用" : "已停用"}</span>
                  <span class="ar-rule-mini-flow">${esc(tShort)} → ${esc(aShort)}</span>
                </div>
                <div class="ar-rule-summary-right">
                  <span class="ar-rule-run-pill">${esc(String(rule.run_count || 0))} 次运行</span>
                  <label class="ar-switch" title="${isEnabled ? "点击停用规则" : "点击启用规则"}">
                    <input type="checkbox" class="ar-toggle-input" data-rule-id="${esc(rule.id)}" ${isEnabled ? "checked" : ""} />
                    <span class="ar-switch-slider"></span>
                  </label>
                </div>
              </summary>

              <div class="ar-rule-body">
                ${rule.description ? `<div class="ar-rule-desc">${esc(rule.description)}</div>` : ""}
                <div class="ar-flow-row">
                  <div class="ar-flow-pill ar-flow-if">
                    <span class="ar-flow-tag">IF</span>
                    <span>${esc(describeTrigger(rule))}</span>
                  </div>
                  <span class="ar-flow-arrow">→</span>
                  <div class="ar-flow-pill ar-flow-then">
                    <span class="ar-flow-tag">THEN</span>
                    <span>${esc(describeAction(rule))}</span>
                  </div>
                </div>

                <div class="ar-rule-bottom">
                  <div class="ar-rule-meta">
                    <span>最近运行：${esc(fmtTime(rule.last_run_at))}</span>
                    <span>·</span>
                    <span>累计运行 ${esc(String(rule.run_count || 0))} 次</span>
                    ${rule.last_run_at ? `<span>· 上次命中 ${esc(String(rule.last_matched_count || 0))} 项</span>` : ""}
                  </div>
                  <div class="ar-rule-actions">
                    <button type="button" class="btn btn-sm" data-act="dry" data-rule-id="${esc(rule.id)}">🧪 试运行 (Dry-Run)</button>
                    <button type="button" class="btn btn-sm btn-primary" data-act="run" data-rule-id="${esc(rule.id)}">▶ 立即执行</button>
                    <button type="button" class="btn btn-sm" data-act="edit" data-rule-id="${esc(rule.id)}">编辑</button>
                    <button type="button" class="btn btn-sm btn-danger" data-act="delete" data-rule-id="${esc(rule.id)}">删除</button>
                  </div>
                </div>
              </div>
            </details>
          `;
        })
        .join("");

      rulesListEl.querySelectorAll("details.ar-rule-card").forEach((det) => {
        det.addEventListener("toggle", () => {
          const rid = det.dataset.ruleId;
          if (det.open) expandedRuleIds.add(rid);
          else expandedRuleIds.delete(rid);
        });
      });

      rulesListEl.querySelectorAll("[data-rule-cb]").forEach((cb) => {
        cb.addEventListener("click", (e) => e.stopPropagation());
        cb.onchange = () => {
          const rid = cb.dataset.ruleCb;
          if (cb.checked) selectedRuleIds.add(rid);
          else selectedRuleIds.delete(rid);
          cb.closest("details.ar-rule-card")?.classList.toggle("is-selected", cb.checked);
          syncBatchUi();
        };
      });

      rulesListEl.querySelectorAll(".ar-switch").forEach((sw) => {
        sw.addEventListener("click", (e) => e.stopPropagation());
      });

      rulesListEl.querySelectorAll(".ar-toggle-input").forEach((chk) => {
        chk.onchange = async () => {
          const rid = chk.dataset.ruleId;
          const nextVal = chk.checked;
          chk.disabled = true;
          try {
            await uiCtx.api.patch(`rules/${encodeURIComponent(rid)}`, { enabled: nextVal });
            uiCtx.showToast(nextVal ? "规则已启用" : "规则已停用", "success");
            await loadData();
          } catch (err) {
            chk.checked = !nextVal;
            uiCtx.showToast(err.message || "更新状态失败", "error");
          } finally {
            chk.disabled = false;
          }
        };
      });

      rulesListEl.querySelectorAll("button[data-act]").forEach((btn) => {
        btn.onclick = async () => {
          const rid = btn.dataset.ruleId;
          const act = btn.dataset.act;
          const rule = state.rules.find((r) => r.id === rid);
          if (!rule) return;

          if (act === "dry") {
            btn.disabled = true;
            await executeRule(rule, true);
            btn.disabled = false;
          } else if (act === "run") {
            btn.disabled = true;
            await executeRule(rule, false);
            btn.disabled = false;
          } else if (act === "edit") {
            openRuleEditorModal(rule, () => loadData());
          } else if (act === "delete") {
            const ok = await uiCtx.confirmDialog({
              title: "删除自动化规则",
              message: `确认删除规则「${rule.name}」吗？该操作将同时清理该规则的去重记录。`,
              confirmText: "确认删除",
              dangerLevel: "high",
            });
            if (!ok) return;
            try {
              await uiCtx.api.del(`rules/${encodeURIComponent(rid)}`);
              selectedRuleIds.delete(rid);
              expandedRuleIds.delete(rid);
              uiCtx.showToast("规则已删除", "success");
              await loadData();
            } catch (err) {
              uiCtx.showToast(err.message || "删除失败", "error");
            }
          }
        };
      });
      syncBatchUi();
    }

    function renderLogs() {
      const items = state.logs.items || [];
      if (!items.length) {
        logsListEl.innerHTML = `<div class="ar-empty-box">暂无执行日志，启用规则或点击「立即执行」后将在此展示</div>`;
        logsPagEl.innerHTML = "";
        return;
      }
      logsListEl.innerHTML = items
        .map((log) => {
          const sourceBadge = log.source === "scheduler" ? "定时巡检" : "手动触发";
          const detailsHtml = (log.details || [])
            .slice(0, 5)
            .map((d) => `<a class="ar-log-link" href="${esc(d.href || "#/")}">${esc(d.title || d.id)}</a>`)
            .join("");
          return `
            <div class="ar-log-row">
              <div class="ar-log-main">
                <div class="ar-log-head">
                  <span class="badge">${esc(sourceBadge)}</span>
                  <span class="ar-log-rule">${esc(log.rule_name || log.rule_id)}</span>
                  <span class="ar-log-time">${esc(fmtTime(log.timestamp))}</span>
                </div>
                <div class="ar-log-summary">${esc(log.summary || "")}</div>
                ${detailsHtml ? `<div class="ar-log-links">产出：${detailsHtml}</div>` : ""}
              </div>
              <div class="ar-log-counts">
                <span>命中 ${esc(String(log.matched_count ?? 0))}</span>
                <span>执行 ${esc(String(log.actions_executed ?? 0))}</span>
              </div>
            </div>
          `;
        })
        .join("");

      uiCtx.renderPagination(logsPagEl, {
        page: state.logs.page || 1,
        pageSize: state.logs.page_size || 10,
        total: state.logs.total || 0,
        onPageChange: (nextPage) => loadLogsPage(nextPage),
      });
    }

    function renderAll() {
      renderStats();
      renderRules();
      renderLogs();
    }

    newRuleBtn.onclick = () => openRuleEditorModal(null, () => loadData(1));
    refreshBtn.onclick = () => loadData();
    expandAllBtn.onclick = () => {
      (state.rules || []).forEach((r) => expandedRuleIds.add(r.id));
      renderRules();
    };
    collapseAllBtn.onclick = () => {
      expandedRuleIds.clear();
      renderRules();
    };

    const debouncedSearch = debounceLocal(() => {
      filterQ = qEl.value;
      loadData();
    }, 220);
    qEl.oninput = debouncedSearch;
    qEl.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        filterQ = qEl.value;
        loadData();
      }
    });
    statusEl.onchange = () => {
      filterEnabled = statusEl.value;
      loadData();
    };
    kindEl.onchange = () => {
      filterKind = kindEl.value;
      loadData();
    };
    triggerEl.onchange = () => {
      filterTrigger = triggerEl.value;
      loadData();
    };
    actionEl.onchange = () => {
      filterAction = actionEl.value;
      loadData();
    };
    sortEl.onchange = () => {
      sortBy = sortEl.value;
      loadData();
    };
    resetFilterBtn.onclick = () => {
      filterQ = "";
      filterEnabled = "";
      filterKind = "";
      filterTrigger = "";
      filterAction = "";
      sortBy = "default";
      qEl.value = "";
      statusEl.value = "";
      kindEl.value = "";
      triggerEl.value = "";
      actionEl.value = "";
      sortEl.value = "default";
      loadData();
    };

    selectAllCb.onchange = () => {
      const checked = selectAllCb.checked;
      (state.rules || []).forEach((r) => {
        if (checked) selectedRuleIds.add(r.id);
        else selectedRuleIds.delete(r.id);
      });
      renderRules();
    };
    clearSelBtn.onclick = () => {
      selectedRuleIds.clear();
      renderRules();
    };

    const runRuleBatch = async (action, btnEl, busyLabel) => {
      const ids = [...selectedRuleIds];
      if (!ids.length) return;
      if (action === "delete") {
        const ok = await uiCtx.confirmDialog({
          title: "批量删除自动化规则",
          message: `确定永久删除选中的 ${ids.length} 条自动化规则吗？对应规则的幂等去重记录将同步清理且不可恢复。`,
          confirmText: "确认批量删除",
          dangerLevel: "high",
        });
        if (!ok) return;
      }
      const origText = btnEl.textContent;
      btnEl.disabled = true;
      btnEl.textContent = busyLabel;
      try {
        const res = await uiCtx.api.post("rules/batch", { ids, action });
        if (action === "dry_run") {
          const results = res.results || [];
          if (results.length === 1) {
            const rule = state.rules.find((r) => r.id === results[0].rule_id) || { id: results[0].rule_id, name: results[0].rule_name };
            openDryRunModal(rule, results[0], () => executeRule(rule, false));
          } else {
            openBatchDryRunModal(res, () => runRuleBatch("run", batchRunBtn, "执行中…"));
          }
          return;
        }
        if (action === "delete") {
          ids.forEach((rid) => {
            selectedRuleIds.delete(rid);
            expandedRuleIds.delete(rid);
          });
        }
        if (action === "run") {
          uiCtx.showToast(
            `已批量执行 ${res.rules_evaluated || 0} 条规则，命中 ${res.total_matched || 0} 项，执行 ${res.total_actions || 0} 次动作`,
            "success"
          );
        } else {
          const verb = action === "enable" ? "启用" : action === "disable" ? "停用" : "删除";
          uiCtx.showToast(`已批量${verb} ${res.affected || 0} 条规则`, "success");
        }
        await loadData(1);
      } catch (err) {
        uiCtx.showToast(err.message || "批量操作失败", "error");
      } finally {
        if (btnEl.isConnected) {
          btnEl.textContent = origText;
          syncBatchUi();
        }
      }
    };

    batchEnableBtn.onclick = () => runRuleBatch("enable", batchEnableBtn, "启用中…");
    batchDisableBtn.onclick = () => runRuleBatch("disable", batchDisableBtn, "停用中…");
    batchDryBtn.onclick = () => runRuleBatch("dry_run", batchDryBtn, "预览中…");
    batchRunBtn.onclick = () => runRuleBatch("run", batchRunBtn, "执行中…");
    batchDeleteBtn.onclick = () => runRuleBatch("delete", batchDeleteBtn, "删除中…");
    runAllBtn.onclick = async () => {
      runAllBtn.disabled = true;
      const origText = runAllBtn.textContent;
      runAllBtn.textContent = "巡检中…";
      try {
        const res = await uiCtx.api.post("run-all", { dry_run: false });
        if ((res.rules_evaluated || 0) === 0) {
          uiCtx.showToast("当前没有已启用的规则，请先开启至少一条规则", "warning");
        } else {
          uiCtx.showToast(
            `已巡检 ${res.rules_evaluated} 条启用规则，命中 ${res.total_matched} 项，执行 ${res.total_actions} 次动作`,
            "success"
          );
        }
        await loadData(1);
      } catch (err) {
        uiCtx.showToast(err.message || "巡检执行失败", "error");
      } finally {
        runAllBtn.disabled = false;
        runAllBtn.textContent = origText;
      }
    };

    await loadData(1);
  }

  async function renderWidget(container) {
    container.innerHTML = `<div class="ar-empty-box">正在加载自动化规则摘要…</div>`;
    try {
      const res = await uiCtx.api.get("rules?page=1&page_size=3");
      const stats = res.stats || {};
      const recentLogs = (res.logs_page && res.logs_page.items) || [];
      const latestHtml = recentLogs.length
        ? `<div class="ar-widget-log">最近执行：${esc(recentLogs[0].rule_name)} · ${esc(recentLogs[0].summary)}</div>`
        : `<div class="ar-widget-log">尚无执行记录</div>`;
      container.innerHTML = `
        <div class="ar-widget-wrap">
          <div class="ar-widget-stats">
            <div><strong>${esc(String(stats.enabled_rules ?? 0))}</strong> / ${esc(String(stats.total_rules ?? 0))} 规则启用</div>
            <div>累计执行 <strong>${esc(String(stats.total_runs ?? 0))}</strong> 次</div>
          </div>
          ${latestHtml}
          <div class="ar-widget-actions">
            <button type="button" class="btn btn-sm btn-primary" id="ar-w-run">⚡ 立即巡检</button>
            <a class="btn btn-sm" href="#/automation-rules">管理规则 →</a>
          </div>
        </div>
      `;
      const btn = container.querySelector("#ar-w-run");
      if (btn) {
        btn.onclick = async () => {
          btn.disabled = true;
          try {
            const r = await uiCtx.api.post("run-all", { dry_run: false });
            uiCtx.showToast(
              `巡检完成：${r.rules_evaluated} 条规则，执行 ${r.total_actions} 次动作`,
              "success"
            );
            await renderWidget(container);
          } catch (err) {
            uiCtx.showToast(err.message || "巡检失败", "error");
          } finally {
            btn.disabled = false;
          }
        };
      }
    } catch (err) {
      container.innerHTML = `<div class="ar-empty-box ar-error">${esc(err.message || "加载失败")}</div>`;
    }
  }

  uiCtx.registerRoute("automation-rules", {
    label: "自动化规则引擎",
    icon: "⚡",
    render: renderPage,
  });

  uiCtx.registerDashboardWidget({
    id: "automation-widget",
    title: "⚡ 自动化规则引擎",
    defaultHidden: true,
    render: renderWidget,
  });
}
