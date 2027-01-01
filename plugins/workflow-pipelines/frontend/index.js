export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  const confirmTrigger = (topic) => uiCtx.confirmDialog({
    title: "确认广播事件",
    message: `将真实触发 ${topic} 的所有匹配流水线和订阅者，可能新增任务、记录、知识或发送通知。是否继续？`,
    confirmText: "确认执行",
  });

  const TOPIC_OPTIONS = [
    { value: "record.created", label: "record.created（创建工作记录）" },
    { value: "record.updated", label: "record.updated（更新工作记录）" },
    { value: "task.created", label: "task.created（新建待办任务）" },
    { value: "task.completed", label: "task.completed（完成待办任务）" },
    { value: "problem.created", label: "problem.created（新增问题故障）" },
    { value: "problem.resolved", label: "problem.resolved（解决故障问题）" },
    { value: "knowledge.created", label: "knowledge.created（沉淀知识文档）" },
    { value: "clip.saved", label: "clip.saved（网页剪藏保存）" },
    { value: "*", label: "*（监听全部系统事件）" },
  ];

  const ACTION_META = {
    create_task: { label: "自动创建跟进待办任务", short: "创建任务" },
    create_record: { label: "自动追加工作记录日志", short: "追加记录" },
    create_knowledge: { label: "自动沉淀长期记忆卡片", short: "沉淀知识" },
    send_notification: { label: "发送通知到已启用推送渠道", short: "发送通知" },
  };

  function formatActionConfigFields(actionType, cfg = {}) {
    const prefix = cfg.title_prefix ?? "[流水线] ";
    if (actionType === "create_task") {
      const prio = cfg.priority || "P2";
      return `
        <div class="wp-form-grid-2">
          <div class="form-group">
            <label class="form-label" for="wp-f-prefix">任务标题前缀</label>
            <input id="wp-f-prefix" class="input" maxlength="60" value="${esc(prefix)}" placeholder="例如：[流水线] " />
          </div>
          <div class="form-group">
            <label class="form-label" for="wp-f-priority">任务优先级</label>
            <select id="wp-f-priority" class="select">
              <option value="P0" ${prio === "P0" ? "selected" : ""}>P0（紧急）</option>
              <option value="P1" ${prio === "P1" ? "selected" : ""}>P1（高）</option>
              <option value="P2" ${prio === "P2" ? "selected" : ""}>P2（普通）</option>
              <option value="P3" ${prio === "P3" ? "selected" : ""}>P3（低）</option>
            </select>
          </div>
        </div>
      `;
    }
    if (actionType === "create_record") {
      const rtype = cfg.type || "log";
      return `
        <div class="wp-form-grid-2">
          <div class="form-group">
            <label class="form-label" for="wp-f-prefix">记录标题前缀</label>
            <input id="wp-f-prefix" class="input" maxlength="60" value="${esc(prefix)}" placeholder="例如：✅ 任务达成：" />
          </div>
          <div class="form-group">
            <label class="form-label" for="wp-f-rec-type">记录类型</label>
            <select id="wp-f-rec-type" class="select">
              <option value="log" ${rtype === "log" ? "selected" : ""}>工作日志 (log)</option>
              <option value="note" ${rtype === "note" ? "selected" : ""}>笔记 (note)</option>
              <option value="idea" ${rtype === "idea" ? "selected" : ""}>想法 (idea)</option>
              <option value="inbox" ${rtype === "inbox" ? "selected" : ""}>收件箱 (inbox)</option>
            </select>
          </div>
        </div>
      `;
    }
    if (actionType === "create_knowledge") {
      const ktype = cfg.type || "memory";
      return `
        <div class="wp-form-grid-2">
          <div class="form-group">
            <label class="form-label" for="wp-f-prefix">知识标题前缀</label>
            <input id="wp-f-prefix" class="input" maxlength="60" value="${esc(prefix)}" placeholder="例如：[剪藏要点] " />
          </div>
          <div class="form-group">
            <label class="form-label" for="wp-f-know-type">知识文档类型</label>
            <select id="wp-f-know-type" class="select">
              <option value="memory" ${ktype === "memory" ? "selected" : ""}>长期记忆 (memory)</option>
              <option value="article" ${ktype === "article" ? "selected" : ""}>技术文章 (article)</option>
            </select>
          </div>
        </div>
      `;
    }
    return `
      <div class="form-group">
        <label class="form-label" for="wp-f-prefix">通知标题前缀</label>
        <input id="wp-f-prefix" class="input" maxlength="60" value="${esc(prefix)}" placeholder="例如：[事件通知] " />
      </div>
    `;
  }

  function describeActionConfig(pipe) {
    const cfg = pipe.action_config || {};
    const parts = [];
    if (cfg.title_prefix) parts.push(`前缀「${cfg.title_prefix}」`);
    if (pipe.action_type === "create_task" && cfg.priority) parts.push(`优先级 ${cfg.priority}`);
    if ((pipe.action_type === "create_record" || pipe.action_type === "create_knowledge") && cfg.type) {
      parts.push(`类型 ${cfg.type}`);
    }
    return parts.length ? parts.join(" · ") : "默认参数";
  }

  function fmtTime(iso) {
    if (!iso) return "尚未触发";
    if (typeof uiCtx.formatTimeShort === "function") {
      try {
        return uiCtx.formatTimeShort(iso);
      } catch (_) {}
    }
    return String(iso).replace("T", " ").slice(0, 16);
  }

  function openPipelineModal(existing, onSaved) {
    const isEdit = Boolean(existing);
    const initial = existing || {
      name: "",
      trigger_topic: "record.created",
      keyword_filter: "",
      action_type: "create_task",
      action_config: { title_prefix: "[流水线] ", priority: "P2" },
      enabled: true,
    };

    uiCtx.openModal({
      title: isEdit ? `✏️ 编辑流水线：${initial.name}` : "⛓️ 新建跨插件流水线",
      bodyHtml: `
        <div class="form-group">
          <label class="form-label" for="wp-f-name">流水线名称 *</label>
          <input id="wp-f-name" class="input" maxlength="120" value="${esc(initial.name)}" placeholder="例如：故障解决后自动创建复盘任务" />
        </div>
        <div class="wp-form-grid-2">
          <div class="form-group">
            <label class="form-label" for="wp-f-topic">监听事件主题</label>
            <select id="wp-f-topic" class="select">
              ${TOPIC_OPTIONS.map(
                (t) => `<option value="${esc(t.value)}" ${initial.trigger_topic === t.value ? "selected" : ""}>${esc(t.label)}</option>`
              ).join("")}
            </select>
          </div>
          <div class="form-group">
            <label class="form-label" for="wp-f-kw">关键词过滤（留空全匹配）</label>
            <input id="wp-f-kw" class="input" maxlength="80" value="${esc(initial.keyword_filter || "")}" placeholder="例如：紧急、SOP、架构" />
          </div>
        </div>
        <div class="form-group">
          <label class="form-label" for="wp-f-act">串联目标动作</label>
          <select id="wp-f-act" class="select">
            ${Object.entries(ACTION_META)
              .map(([k, m]) => `<option value="${esc(k)}" ${initial.action_type === k ? "selected" : ""}>${esc(m.label)}</option>`)
              .join("")}
          </select>
        </div>
        <div id="wp-f-act-params">
          ${formatActionConfigFields(initial.action_type, initial.action_config || {})}
        </div>
        <label class="wp-check-inline" style="margin-top:4px">
          <input type="checkbox" id="wp-f-enabled" ${initial.enabled ? "checked" : ""} />
          <span>保存后立即启用该流水线</span>
        </label>
      `,
      footerHtml: `<button type="button" class="btn" id="wp-f-cancel">取消</button><button type="button" class="btn btn-primary" id="wp-f-save">${isEdit ? "保存修改" : "创建"}</button>`,
      onMount: (box, close) => {
        const actSel = box.querySelector("#wp-f-act");
        const paramsWrap = box.querySelector("#wp-f-act-params");
        const saveBtn = box.querySelector("#wp-f-save");

        actSel.onchange = () => {
          const curAct = actSel.value;
          const seedCfg = curAct === initial.action_type ? initial.action_config || {} : { title_prefix: "[流水线] " };
          paramsWrap.innerHTML = formatActionConfigFields(curAct, seedCfg);
        };

        box.querySelector("#wp-f-cancel").onclick = close;
        saveBtn.onclick = async () => {
          const name = box.querySelector("#wp-f-name").value.trim();
          if (!name) {
            uiCtx.showToast("请填写流水线名称", "warning");
            return;
          }
          const action_type = actSel.value;
          const action_config = {
            title_prefix: box.querySelector("#wp-f-prefix")?.value ?? "",
          };
          if (action_type === "create_task") {
            action_config.priority = box.querySelector("#wp-f-priority")?.value || "P2";
          } else if (action_type === "create_record") {
            action_config.type = box.querySelector("#wp-f-rec-type")?.value || "log";
          } else if (action_type === "create_knowledge") {
            action_config.type = box.querySelector("#wp-f-know-type")?.value || "memory";
          }

          const payload = {
            name,
            trigger_topic: box.querySelector("#wp-f-topic").value,
            keyword_filter: box.querySelector("#wp-f-kw").value.trim(),
            action_type,
            action_config,
            enabled: box.querySelector("#wp-f-enabled").checked,
          };

          saveBtn.disabled = true;
          try {
            if (isEdit) {
              await uiCtx.api.patch(`pipelines/${encodeURIComponent(existing.id)}`, payload);
              uiCtx.showToast("流水线配置已更新", "success");
            } else {
              await uiCtx.api.post("pipelines", payload);
              uiCtx.showToast("流水线已创建", "success");
            }
            close();
            await onSaved?.();
          } catch (err) {
            uiCtx.showToast(err.message || "保存流水线失败", "error");
          } finally {
            saveBtn.disabled = false;
          }
        };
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

  async function renderPage(container) {
    let pipelines = [];
    let events = [];
    let monitoredTopic = "", monitoredResult = "";
    let stats = { total_pipelines: 0, enabled_pipelines: 0, disabled_pipelines: 0, total_runs: 0 };
    let filterQ = "";
    let filterStatus = "";
    let filterKind = "";
    let filterTopic = "";
    let filterAction = "";
    let sortBy = "default";
    let loadSeq = 0;
    const expandedIds = new Set();
    const selectedIds = new Set();

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">⛓️ 跨插件流水线编排</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">插件事件总线（Event Bus）驱动的自动化串联工作流 · 监听记录/任务/剪藏/故障事件自动联动执行</div>
        </div>
        <div class="wp-header-actions">
          <button type="button" class="btn btn-primary btn-sm" id="wp-add-btn">+ 新建流水线</button>
          <button type="button" class="btn btn-sm" id="wp-settings-btn">⚙️ 参数</button>
        </div>
      </div>

      <div class="wp-kpi-strip">
        <div class="wp-kpi-box">
          <div class="wp-kpi-label">流水线总数</div>
          <div class="wp-kpi-value" id="wp-stat-total">0</div>
        </div>
        <div class="wp-kpi-box">
          <div class="wp-kpi-label">已启用</div>
          <div class="wp-kpi-value" style="color:var(--color-primary)" id="wp-stat-enabled">0</div>
        </div>
        <div class="wp-kpi-box">
          <div class="wp-kpi-label">已停用</div>
          <div class="wp-kpi-value" id="wp-stat-disabled">0</div>
        </div>
        <div class="wp-kpi-box">
          <div class="wp-kpi-label">累计触发次数</div>
          <div class="wp-kpi-value" style="color:var(--color-success)" id="wp-stat-runs">0</div>
        </div>
      </div>

      <div class="wp-grid">
        <div class="card">
          <div class="wp-card-head">
            <div>
              <h3 class="card-title" style="margin:0">1. 已配置流水线 (<span id="wp-count">0</span>)</h3>
              <div class="wp-card-hint">支持按关键词/主题/动作过滤、行内展开编辑参数及多选批量操作</div>
            </div>
            <div class="wp-card-head-actions">
              <button type="button" class="btn btn-sm" id="wp-expand-all">全部展开</button>
              <button type="button" class="btn btn-sm" id="wp-collapse-all">全部折叠</button>
              <button type="button" class="btn btn-sm" id="wp-refresh-btn">↻ 刷新</button>
            </div>
          </div>

          <div class="wp-filter-bar" id="wp-filter-bar" role="search" aria-label="流水线过滤与排序">
            <div class="wp-filter-row">
              <input id="wp-filter-q" type="search" class="input wp-filter-search" placeholder="搜索流水线名称、关键词、事件主题…" aria-label="搜索流水线" />
              <select id="wp-filter-status" class="select select-sm wp-filter-select" aria-label="按启用状态筛选">
                <option value="">全部状态</option>
                <option value="enabled">已启用</option>
                <option value="disabled">已停用</option>
              </select>
              <select id="wp-filter-kind" class="select select-sm wp-filter-select" aria-label="按来源筛选">
                <option value="">全部来源</option>
                <option value="preset">预置模板</option>
                <option value="custom">自定义</option>
              </select>
            </div>
            <div class="wp-filter-row">
              <select id="wp-filter-topic" class="select select-sm wp-filter-select" aria-label="按监听事件筛选">
                <option value="">全部事件主题</option>
                ${TOPIC_OPTIONS.map((t) => `<option value="${esc(t.value)}">${esc(t.value)}</option>`).join("")}
              </select>
              <select id="wp-filter-action" class="select select-sm wp-filter-select" aria-label="按目标动作筛选">
                <option value="">全部目标动作</option>
                ${Object.entries(ACTION_META)
                  .map(([k, m]) => `<option value="${esc(k)}">${esc(m.short)}</option>`)
                  .join("")}
              </select>
              <select id="wp-filter-sort" class="select select-sm wp-filter-select" aria-label="排序方式">
                <option value="default">默认顺序</option>
                <option value="-run_count">运行次数最多</option>
                <option value="-last_run_at">最近触发优先</option>
                <option value="name">名称排序</option>
              </select>
              <button type="button" class="btn btn-sm" id="wp-filter-reset">重置筛选</button>
            </div>
          </div>

          <div class="wp-batch-bar" id="wp-batch-bar">
            <div class="wp-batch-left">
              <label class="wp-check-inline">
                <input type="checkbox" id="wp-select-all" />
                <span>全选当前</span>
              </label>
              <span class="badge" id="wp-sel-count">已选 0 条</span>
              <button type="button" class="btn btn-sm hidden" id="wp-clear-sel">取消选择</button>
            </div>
            <div class="wp-batch-actions">
              <button type="button" class="btn btn-sm" id="wp-batch-enable" disabled>✅ 批量启用</button>
              <button type="button" class="btn btn-sm" id="wp-batch-disable" disabled>⏸️ 批量停用</button>
              <button type="button" class="btn btn-sm btn-danger" id="wp-batch-delete" disabled>🗑️ 批量删除</button>
            </div>
          </div>

          <div id="wp-list"></div>
        </div>

        <div class="card">
          <h3 class="card-title">2. 手动执行与事件追踪</h3>
          <div class="wp-trig-bar">
            <select id="wp-trig-topic" class="select" aria-label="广播事件事件主题">
              ${TOPIC_OPTIONS.filter((t) => t.value !== "*")
                .map((t) => `<option value="${esc(t.value)}">${esc(t.value)}</option>`)
                .join("")}
            </select>
            <input id="wp-trig-title" class="input" placeholder="测试事件标题…" value="测试事件联动触发" />
            <button type="button" class="btn btn-primary btn-sm" id="wp-trig-btn">▶ 广播事件</button>
          </div>
          <h3>执行历史</h3>
          <p>仅在写入前发生锁冲突且来源和规则仍匹配时，可单独重试。结果未确认时先检查目标，勿重复广播。</p>
          <div id="wp-history"></div>
          <h3>进程内事件</h3><div id="wp-events-list"></div>
        </div>
      </div>
    `;

    const listEl = container.querySelector("#wp-list");
    const evEl = container.querySelector("#wp-events-list");
    const selectAllCb = container.querySelector("#wp-select-all");
    const selCountEl = container.querySelector("#wp-sel-count");
    const clearSelBtn = container.querySelector("#wp-clear-sel");
    const batchEnableBtn = container.querySelector("#wp-batch-enable");
    const batchDisableBtn = container.querySelector("#wp-batch-disable");
    const batchDeleteBtn = container.querySelector("#wp-batch-delete");

    container.querySelector("#wp-settings-btn").onclick = () => {
      window.location.hash = "#/settings?plugin=workflow-pipelines";
    };

    function syncBatchUi() {
      const visibleIds = pipelines.map((p) => p.id).filter(Boolean);
      const checkedVisible = visibleIds.filter((id) => selectedIds.has(id)).length;
      const cnt = selectedIds.size;
      if (selCountEl) selCountEl.textContent = `已选 ${cnt} 条`;
      if (selectAllCb) {
        selectAllCb.checked = visibleIds.length > 0 && checkedVisible === visibleIds.length;
        selectAllCb.indeterminate = checkedVisible > 0 && checkedVisible < visibleIds.length;
      }
      if (clearSelBtn) clearSelBtn.classList.toggle("hidden", cnt === 0);
      [batchEnableBtn, batchDisableBtn, batchDeleteBtn].forEach((b) => {
        if (b) b.disabled = cnt === 0;
      });
      listEl.querySelectorAll("details.wp-pipeline-card").forEach((card) => {
        const pid = card.dataset.pipeId;
        const isSel = selectedIds.has(pid);
        card.classList.toggle("is-selected", isSel);
        const cb = card.querySelector(".wp-pipe-cb");
        if (cb) cb.checked = isSel;
      });
    }

    function renderAll() {
      container.querySelector("#wp-count").textContent = String(pipelines.length);
      container.querySelector("#wp-stat-total").textContent = String(stats.total_pipelines ?? pipelines.length);
      container.querySelector("#wp-stat-enabled").textContent = String(stats.enabled_pipelines ?? 0);
      container.querySelector("#wp-stat-disabled").textContent = String(stats.disabled_pipelines ?? 0);
      container.querySelector("#wp-stat-runs").textContent = String(stats.total_runs ?? 0);

      const allPaused = (stats.total_pipelines || 0) > 0 && (stats.enabled_pipelines || 0) === 0;
      const optinHtml = allPaused
        ? `<div id="wp-optin-tip" class="wp-optin-tip">💡 为防止静默写库，预置流水线默认处于暂停保护状态；展开流水线或勾选后点击「批量启用」即可实时响应系统事件。</div>`
        : "";

      const cardsHtml = pipelines.length
        ? pipelines
            .map((p) => {
              const isOpen = expandedIds.has(p.id);
              const isSel = selectedIds.has(p.id);
              const actLabel = ACTION_META[p.action_type]?.short || p.action_type;
              return `
                <details class="wp-card wp-pipeline-card ${p.enabled ? "" : "is-disabled"} ${isSel ? "is-selected" : ""}" data-pipe-id="${esc(p.id)}" ${isOpen ? "open" : ""}>
                  <summary class="wp-pipe-summary">
                    <div class="wp-pipe-summary-left">
                      <input type="checkbox" class="wp-pipe-cb" data-id="${esc(p.id)}" ${isSel ? "checked" : ""} aria-label="选择流水线 ${esc(p.name)}" />
                      <span class="wp-pipe-chevron">▸</span>
                      <span class="wp-pipe-name">${esc(p.name)}</span>
                      <span class="badge ${p.enabled ? "badge-primary" : ""}">${p.enabled ? "已启用" : "已停用"}</span>
                      ${p.is_preset ? `<span class="badge">预置</span>` : `<span class="badge">自定义</span>`}
                    </div>
                    <div class="wp-pipe-summary-right">
                      <span class="wp-flow-pill"><code>${esc(p.trigger_topic)}</code> → ${esc(actLabel)}</span>
                      <span class="wp-run-pill">运行 ${esc(String(p.run_count || 0))} 次</span>
                    </div>
                  </summary>
                  <div class="wp-pipe-body">
                    <div class="wp-pipe-meta-grid">
                      <div class="wp-meta-cell"><span class="wp-meta-label">监听事件:</span><code>${esc(p.trigger_topic)}</code></div>
                      <div class="wp-meta-cell"><span class="wp-meta-label">关键词过滤:</span>${p.keyword_filter ? `<b>${esc(p.keyword_filter)}</b>` : "全部匹配"}</div>
                      <div class="wp-meta-cell"><span class="wp-meta-label">目标动作:</span>${esc(ACTION_META[p.action_type]?.label || p.action_type)}</div>
                      <div class="wp-meta-cell"><span class="wp-meta-label">动作参数:</span>${esc(describeActionConfig(p))}</div>
                      <div class="wp-meta-cell"><span class="wp-meta-label">上次触发:</span>${esc(fmtTime(p.last_run_at))}</div>
                      <div class="wp-meta-cell"><span class="wp-meta-label">累计运行:</span>${esc(String(p.run_count || 0))} 次</div>
                    </div>
                    <div class="wp-pipe-actions">
                      <button type="button" class="btn btn-sm wp-toggle-btn" data-id="${esc(p.id)}" data-en="${p.enabled ? "1" : "0"}">${p.enabled ? "⏸️ 停用" : "▶️ 启用"}</button>
                      <button type="button" class="btn btn-sm wp-edit-btn" data-id="${esc(p.id)}">✏️ 编辑</button>
                      <button type="button" class="btn btn-sm wp-quick-trig-btn" data-id="${esc(p.id)}">▶ 广播事件</button>
                      <button type="button" class="btn btn-sm btn-danger wp-del-btn" data-id="${esc(p.id)}">🗑️ 删除</button>
                    </div>
                  </div>
                </details>
              `;
            })
            .join("")
        : `<div class="wp-empty-box">没有符合筛选条件的流水线，可点击「重置筛选」或「+ 新建流水线」</div>`;

      listEl.innerHTML = optinHtml + cardsHtml;

      listEl.querySelectorAll("details.wp-pipeline-card").forEach((det) => {
        det.addEventListener("toggle", () => {
          const pid = det.dataset.pipeId;
          if (!pid) return;
          if (det.open) expandedIds.add(pid);
          else expandedIds.delete(pid);
        });
      });

      listEl.querySelectorAll(".wp-pipe-cb").forEach((cb) => {
        cb.addEventListener("click", (e) => {
          e.stopPropagation();
        });
        cb.addEventListener("change", () => {
          const pid = cb.dataset.id;
          if (!pid) return;
          if (cb.checked) selectedIds.add(pid);
          else selectedIds.delete(pid);
          syncBatchUi();
        });
      });

      listEl.querySelectorAll(".wp-toggle-btn").forEach((b) => {
        b.onclick = async () => {
          const curEn = b.dataset.en === "1";
          b.disabled = true;
          try {
            await uiCtx.api.patch(`pipelines/${encodeURIComponent(b.dataset.id)}`, { enabled: !curEn });
            uiCtx.showToast(curEn ? "已停用流水线" : "已启用流水线", "success");
            await loadData();
          } catch (err) {
            uiCtx.showToast(err.message || "更新状态失败", "error");
            b.disabled = false;
          }
        };
      });

      listEl.querySelectorAll(".wp-edit-btn").forEach((b) => {
        b.onclick = () => {
          const target = pipelines.find((x) => x.id === b.dataset.id);
          if (target) openPipelineModal(target, loadData);
        };
      });

      listEl.querySelectorAll(".wp-quick-trig-btn").forEach((b) => {
        b.onclick = async () => {
          const target = pipelines.find((x) => x.id === b.dataset.id);
          if (!target) return;
          if (!target.enabled) {
            uiCtx.showToast("该流水线当前处于停用状态，请先启用后再执行", "warning");
            return;
          }
          const topic = target.trigger_topic === "*" ? "record.created" : target.trigger_topic;
          const kw = (target.keyword_filter || "").trim();
          const title = kw ? `${target.name}（${kw} 测试）` : `${target.name} 试触发`;
          if (!await confirmTrigger(topic) || !b.isConnected) return;
          b.disabled = true;
          try {
            const res = await uiCtx.api.post("trigger", { topic, payload: { title, content: title } });
            uiCtx.showToast(`触发 ${topic}：命中 ${res.matched_count || 0} 条流水线`, "success");
            await loadData();
            await uiCtx.refreshLookups?.();
          } catch (err) {
            uiCtx.showToast(err.message || "触发失败", "error");
            b.disabled = false;
          }
        };
      });

      listEl.querySelectorAll(".wp-del-btn").forEach((b) => {
        b.onclick = async () => {
          const target = pipelines.find((x) => x.id === b.dataset.id);
          const ok = await uiCtx.confirmDialog({
            title: "删除流水线",
            message: `确认删除流水线「${target?.name || b.dataset.id}」？此操作不可撤销。`,
            confirmText: "确认删除",
            danger: true,
          });
          if (!ok) return;
          try {
            await uiCtx.api.del(`pipelines/${encodeURIComponent(b.dataset.id)}`);
            selectedIds.delete(b.dataset.id);
            expandedIds.delete(b.dataset.id);
            uiCtx.showToast("流水线已删除", "success");
            await loadData();
          } catch (err) {
            uiCtx.showToast(err.message || "删除失败", "error");
          }
        };
      });

      syncBatchUi();

      const topics = [...new Set(events.map(e=>e.topic))];
      if (!topics.includes(monitoredTopic)) monitoredTopic = "";
      evEl.innerHTML = `<p>本进程最近 40 条，刷新可更新。订阅成功不等于外部送达。</p>
        <select class="select" id="wp-monitor-topic" aria-label="事件主题">
          <option value="">全部主题</option>${topics.map(t=>`<option value="${esc(t)}">${esc(t)}</option>`).join("")}</select>
        <select class="select" id="wp-monitor-result" aria-label="订阅结果">
          <option value="">全部结果</option><option value="failed">订阅失败</option>
          <option value="success">订阅成功</option><option value="empty">无响应订阅器</option>
        </select><p id="wp-monitor-count"></p><div id="wp-monitor-items"></div>`;
      const topic = evEl.querySelector("#wp-monitor-topic"), result = evEl.querySelector("#wp-monitor-result");
      topic.value = monitoredTopic;
      result.value = monitoredResult;
      const status = e => !Array.isArray(e.failed) ? "unknown" :
        e.failed.length ? "failed" : e.subscriber_count ? "success" : "empty";
      topic.onchange = result.onchange = () => {
        monitoredTopic = topic.value;
        monitoredResult = result.value;
        const selected = events.filter(e=>!topic.value || e.topic===topic.value);
        const count = code => selected.filter(e=>status(e)===code).length;
        const visible = selected.filter(e=>!result.value || status(e)===result.value);
        evEl.querySelector("#wp-monitor-count").textContent =
          `主题内 ${selected.length} 条 · 订阅失败 ${count("failed")} · 无响应 ${count("empty")} · 当前显示 ${visible.length} 条`;
        evEl.querySelector("#wp-monitor-items").innerHTML = visible.map(ev => {
          const issue = status(ev)==="failed";
          const advice = issue ? "部分动作可能已生效。核对下方插件配置、执行历史和目标数据，勿重复广播。" :
            status(ev)==="empty" ? "检查插件启用状态及订阅主题。" :
            status(ev)==="unknown" ? "结果未知，请核对插件版本。" : "订阅回调成功";
          return `<div class="wp-card"><b>${esc(ev.topic)} · ${esc(ev.source)}</b>
            <p>${esc(fmtTime(ev.emitted_at))} · ${Number(ev.subscriber_count)} 个响应 · ${advice}</p>
            ${(ev.outcomes || []).map(o=>esc(o.plugin_id)+(o.ok?" ✓":" 失败")).join("、")}</div>`;
        }).join("") || '<div class="wp-empty-box">暂无匹配事件</div>';
      };
      topic.onchange();
    }

    async function history(seq) {
      const panel = container.querySelector("#wp-history");
      const labels = {unknown:"中断或结果不明", unconfirmed:"执行未确认", success:"成功", blocked:"不可重放",
                      retryable:"写入前锁冲突", retried:"已转入重试"};
      function ref(kind,id) {
        const route = {knowledge:"knowledge",record:"notes",problem:"problems",task:"tasks"}[kind];
        return route && id ? `<a href="#/${route}/${encodeURIComponent(id)}">${esc(id.slice(0,8))}</a>` : "—";
      }
      try {
        const {items} = await uiCtx.api.get("executions");
        if (seq !== loadSeq) return;
        const hints = {unknown:"先查目标是否生成，不能直接重试。", unconfirmed:"请核对目标和通知送达记录，勿重复广播。",
          blocked:"检查同步锁及来源是否可重建，勿直接重放。", retried:"按原执行编号查找后续结果。",
          retryable:"等待同步空闲后核对来源和规则，仅可单次重试。"};
        panel.innerHTML = items.map(row => `<div class="wp-card">
          <strong>${esc(labels[row.state] || "待核查")}</strong> · ${esc(fmtTime(row.time))} · #${esc(row.id.slice(0,8))}
          ${row.retry_of ? "重试自 #"+esc(row.retry_of.slice(0,8)) : ""}
          <div>规则 ${esc(row.pipeline_id)} · ${esc(row.topic)} ${ref(row.topic.split(".")[0], row.source_id)}
           → ${esc(row.action)} ${ref(row.target_type,row.target_id)}</div>
          ${esc(hints[row.state] || "")}
          ${row.state === "retryable" ? `<button class="btn btn-sm" data-wp-retry="${esc(row.id)}">重试此动作</button>` : ""}
          </div>`).join("") || "暂无执行历史";
        for (const btn of panel.querySelectorAll("[data-wp-retry]")) btn.onclick = async () => {
          btn.disabled = true;
          try {
            if (!await uiCtx.confirmDialog({title:"重试此动作",message:"将重新核对来源和规则，并实际创建目标。继续？",confirmText:"重试"})) return;
            await uiCtx.api.post("executions/"+encodeURIComponent(btn.dataset.wpRetry)+"/retry", {});
            uiCtx.showToast("重试成功", "success");
          } catch (err) { uiCtx.showToast(err.message || "请核对执行历史", "error"); }
          finally { btn.disabled = false; await loadData(); }
        };
      } catch { if (seq === loadSeq) panel.textContent = "执行历史读取失败，请刷新核查"; }
    }

    async function loadData() {
      const seq = ++loadSeq;
      history(seq);
      const params = new URLSearchParams();
      if (filterQ) params.set("q", filterQ);
      if (filterStatus) params.set("enabled", filterStatus);
      if (filterKind) params.set("kind", filterKind);
      if (filterTopic) params.set("trigger_topic", filterTopic);
      if (filterAction) params.set("action_type", filterAction);
      if (sortBy && sortBy !== "default") params.set("sort_by", sortBy);
      const qs = params.toString();

      try {
        const [pRes, eRes] = await Promise.all([
          uiCtx.api.get(qs ? `pipelines?${qs}` : "pipelines"),
          uiCtx.api.get("events"),
        ]);
        if (seq !== loadSeq) return;
        pipelines = pRes?.items || [];
        stats = pRes?.stats || {
          total_pipelines: pipelines.length,
          enabled_pipelines: pipelines.filter((x) => x.enabled).length,
          disabled_pipelines: pipelines.filter((x) => !x.enabled).length,
          total_runs: pipelines.reduce((s, x) => s + Number(x.run_count || 0), 0),
        };
        events = eRes?.items || [];
        renderAll();
      } catch (err) {
        if (seq !== loadSeq) return;
        uiCtx.showToast(err.message || "加载流水线数据失败", "error");
        evEl.textContent = "事件读取失败，请刷新核对";
        listEl.innerHTML = `<div class="wp-empty-box" style="color:var(--color-danger)">加载失败：${esc(err.message || "未知错误")}</div>`;
      }
    }

    container.querySelector("#wp-add-btn").onclick = () => openPipelineModal(null, loadData);
    container.querySelector("#wp-refresh-btn").onclick = () => loadData();

    container.querySelector("#wp-expand-all").onclick = () => {
      pipelines.forEach((p) => expandedIds.add(p.id));
      listEl.querySelectorAll("details.wp-pipeline-card").forEach((d) => {
        d.open = true;
      });
    };
    container.querySelector("#wp-collapse-all").onclick = () => {
      expandedIds.clear();
      listEl.querySelectorAll("details.wp-pipeline-card").forEach((d) => {
        d.open = false;
      });
    };

    const qEl = container.querySelector("#wp-filter-q");
    const statusEl = container.querySelector("#wp-filter-status");
    const kindEl = container.querySelector("#wp-filter-kind");
    const topicEl = container.querySelector("#wp-filter-topic");
    const actionEl = container.querySelector("#wp-filter-action");
    const sortEl = container.querySelector("#wp-filter-sort");

    qEl.oninput = debounceLocal(() => {
      filterQ = qEl.value.trim();
      loadData();
    }, 220);
    statusEl.onchange = () => {
      filterStatus = statusEl.value;
      loadData();
    };
    kindEl.onchange = () => {
      filterKind = kindEl.value;
      loadData();
    };
    topicEl.onchange = () => {
      filterTopic = topicEl.value;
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
    container.querySelector("#wp-filter-reset").onclick = () => {
      filterQ = "";
      filterStatus = "";
      filterKind = "";
      filterTopic = "";
      filterAction = "";
      sortBy = "default";
      qEl.value = "";
      statusEl.value = "";
      kindEl.value = "";
      topicEl.value = "";
      actionEl.value = "";
      sortEl.value = "default";
      loadData();
    };

    selectAllCb.onchange = () => {
      const checked = selectAllCb.checked;
      pipelines.forEach((p) => {
        if (checked) selectedIds.add(p.id);
        else selectedIds.delete(p.id);
      });
      syncBatchUi();
    };
    clearSelBtn.onclick = () => {
      selectedIds.clear();
      syncBatchUi();
    };

    async function runBatch(action) {
      const ids = Array.from(selectedIds);
      if (!ids.length) return;
      if (action === "delete") {
        const ok = await uiCtx.confirmDialog({
          title: "批量删除流水线",
          message: `确认永久删除选中的 ${ids.length} 条流水线？此操作不可撤销。`,
          confirmText: `确认删除 (${ids.length})`,
          danger: true,
        });
        if (!ok) return;
      }
      [batchEnableBtn, batchDisableBtn, batchDeleteBtn].forEach((b) => {
        b.disabled = true;
      });
      try {
        const res = await uiCtx.api.post("pipelines/batch", { action, pipeline_ids: ids });
        if (action === "delete") {
          ids.forEach((id) => {
            selectedIds.delete(id);
            expandedIds.delete(id);
          });
        }
        const label = action === "enable" ? "启用" : action === "disable" ? "停用" : "删除";
        uiCtx.showToast(`批量${label}成功，共处理 ${res.affected_count || 0} 条流水线`, "success");
        await loadData();
      } catch (err) {
        uiCtx.showToast(err.message || "批量操作失败", "error");
        syncBatchUi();
      }
    }

    batchEnableBtn.onclick = () => runBatch("enable");
    batchDisableBtn.onclick = () => runBatch("disable");
    batchDeleteBtn.onclick = () => runBatch("delete");

    container.querySelector("#wp-trig-btn").onclick = async () => {
      const topic = container.querySelector("#wp-trig-topic").value;
      const title = container.querySelector("#wp-trig-title").value.trim() || "测试事件";
      const button = container.querySelector("#wp-trig-btn");
      if (button.disabled || !await confirmTrigger(topic) || !button.isConnected) return;
      button.disabled = true;
      try {
        const res = await uiCtx.api.post("trigger", { topic, payload: { title, content: title } });
        uiCtx.showToast(`触发 ${topic}：命中 ${res.matched_count || 0} 条流水线`, "success");
        await loadData();
        await uiCtx.refreshLookups?.();
      } catch (err) {
        uiCtx.showToast(err.message || "广播事件失败", "error");
        await loadData();
      } finally {
        button.disabled = false;
      }
    };

    await loadData();
  }

  async function renderWidget(bodyEl) {
    try {
      const res = await uiCtx.api.get("pipelines");
      const items = res?.items || [];
      bodyEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <span class="badge">启用流水线 ${items.filter((x) => x.enabled).length} / ${items.length}</span>
          <a href="#/workflow-pipelines" class="btn btn-sm btn-primary">打开编排中心</a>
        </div>
      `;
    } catch (err) {
      bodyEl.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
    }
  }

  uiCtx.registerRoute("workflow-pipelines", { label: "流水线编排", icon: "⛓️", render: renderPage });
  uiCtx.registerDashboardWidget({ id: "workflow-pipelines-widget", title: "⛓️ 跨插件流水线编排", defaultHidden: true, render: renderWidget });

  const triggerEntityPipeline = async (topic, entity) => {
    if (!await confirmTrigger(topic)) return;
    const title = entity?.title || entity?.name || topic;
    const content = entity?.content || entity?.description || entity?.solution || entity?.phenomenon || title;
    try {
      const res = await uiCtx.api.post("trigger", {
        topic,
        payload: { id: entity?.id || "", title, content, project_id: entity?.project_id || null },
      });
      await uiCtx.refreshLookups?.();
      uiCtx.showToast(`事件 ${topic} 已触发：命中 ${res.matched_count || 0} 条流水线`, "success");
    } catch (err) {
      uiCtx.showToast(err.message || "触发流水线失败", "error");
    }
  };

  uiCtx.registerEntityAction("record", {
    id: "trigger-pipeline",
    label: "⛓️ 触发流水线",
    title: "向插件事件总线发射 record.created 触发自动化流水线",
    onClick: (rec) => triggerEntityPipeline("record.created", rec),
  });
  uiCtx.registerEntityAction("task", {
    id: "trigger-pipeline",
    label: "⛓️ 触发流水线",
    title: "向插件事件总线发射 task.completed 触发自动化流水线",
    onClick: (task) => triggerEntityPipeline("task.completed", task),
  });
  uiCtx.registerEntityAction("problem", {
    id: "trigger-pipeline",
    label: "⛓️ 触发流水线",
    title: "向插件事件总线发射 problem.resolved 触发自动化流水线",
    onClick: (prob) => triggerEntityPipeline("problem.resolved", prob),
  });
  uiCtx.registerEntityAction("knowledge", {
    id: "trigger-pipeline",
    label: "⛓️ 触发流水线",
    title: "向插件事件总线发射 knowledge.created 触发自动化流水线",
    onClick: (art) => triggerEntityPipeline("knowledge.created", art),
  });
}
