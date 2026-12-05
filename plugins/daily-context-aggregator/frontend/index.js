export function register(uiCtx) {
  function localDateOffset(daysOffset) {
    const d = new Date(Date.now() + daysOffset * 86400000);
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  async function renderAggregator(container, { query }) {
    let selectedDate = query?.get("date") || localDateOffset(0);
    let timelineData = null;
    let activeFilter = "all"; // all | record | task | problem | knowledge

    container.innerHTML = `
      <div class="page-header">
        <h1 class="page-title">🧩 每日事实流聚合</h1>
        <span class="badge badge-primary">聚合插件</span>
      </div>

      <div class="card dca-toolbar">
        <div class="dca-date-controls">
          <label class="form-label" style="margin:0">目标日期：</label>
          <input type="date" id="dca-date" class="input" style="width:165px" value="${uiCtx.escapeHtml(selectedDate)}" />
          <button type="button" class="btn btn-sm" id="dca-today-btn">今天</button>
          <button type="button" class="btn btn-sm" id="dca-yesterday-btn">昨天</button>
          <button type="button" class="btn btn-sm btn-primary" id="dca-load-btn">🔄 聚合当日动态</button>
        </div>
        <div style="font-size:12.5px;color:var(--color-text-muted)">
          自动汇总工作记录、任务状态、问题排查与知识库更新
        </div>
      </div>

      <div class="dca-stats-row" id="dca-stats-row">
        <div class="dca-stat-chip active" data-filter="all">
          <span class="dca-stat-label">全部动态</span>
          <span class="dca-stat-value" id="dca-stat-total">0</span>
        </div>
        <div class="dca-stat-chip" data-filter="record">
          <span class="dca-stat-label">📝 工作记录</span>
          <span class="dca-stat-value" id="dca-stat-records">0</span>
        </div>
        <div class="dca-stat-chip" data-filter="task">
          <span class="dca-stat-label">✅ 任务动态</span>
          <span class="dca-stat-value" id="dca-stat-tasks">0</span>
        </div>
        <div class="dca-stat-chip" data-filter="problem">
          <span class="dca-stat-label">🛠️ 问题排查</span>
          <span class="dca-stat-value" id="dca-stat-problems">0</span>
        </div>
        <div class="dca-stat-chip" data-filter="knowledge">
          <span class="dca-stat-label">📚 知识沉淀</span>
          <span class="dca-stat-value" id="dca-stat-knowledge">0</span>
        </div>
      </div>

      <div class="dca-layout">
        <div class="card">
          <h3 class="card-title">
            <span>🕒 当日时间线事实流</span>
            <span id="dca-timeline-count" style="font-size:12px;color:var(--color-text-muted);font-weight:400">加载中…</span>
          </h3>
          <div id="dca-timeline" class="dca-timeline">
            <div style="color:var(--color-text-muted);font-size:13px">正在聚合事实流…</div>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>✍️ 日终小结与归档</span>
            <div style="display:flex;gap:8px;flex-wrap:wrap">
              <button type="button" class="btn btn-sm" id="dca-reset-draft-btn">还原事实草稿</button>
              <button type="button" class="btn btn-sm btn-primary" id="dca-synth-btn">🤖 AI 提炼草稿</button>
            </div>
          </h3>

          <div id="dca-ai-banner" class="dca-ai-banner hidden"></div>

          <div class="form-group">
            <label class="form-label">记录标题</label>
            <input id="dca-draft-title" class="input" placeholder="YYYY-MM-DD 每日工作事实流小结" />
          </div>

          <div class="form-group">
            <label class="form-label">标签（逗号分隔）</label>
            <input id="dca-draft-tags" class="input" value="每日复盘, 事实流" />
          </div>

          <div class="form-group">
            <label class="form-label">Markdown 内容（可自由编辑润色）</label>
            <textarea id="dca-draft-content" class="textarea" rows="13" placeholder="聚合后将自动生成当日事实草稿…"></textarea>
          </div>

          <label class="settings-check-label" style="margin-bottom:12px">
            <input type="checkbox" id="dca-use-ai" checked />
            提炼草稿时启用 DeepSeek 润色（未配置时自动降级本地事实聚合）
          </label>

          <div style="display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap">
            <button type="button" class="btn btn-primary" id="dca-save-btn">💾 存为工作记录</button>
          </div>

          <div id="dca-saved-banner" class="dca-saved-banner hidden"></div>
        </div>
      </div>
    `;

    const dateInput = container.querySelector("#dca-date");
    const loadBtn = container.querySelector("#dca-load-btn");
    const todayBtn = container.querySelector("#dca-today-btn");
    const yesterdayBtn = container.querySelector("#dca-yesterday-btn");
    const statsRow = container.querySelector("#dca-stats-row");
    const timelineEl = container.querySelector("#dca-timeline");
    const timelineCountEl = container.querySelector("#dca-timeline-count");
    const synthBtn = container.querySelector("#dca-synth-btn");
    const resetDraftBtn = container.querySelector("#dca-reset-draft-btn");
    const aiBanner = container.querySelector("#dca-ai-banner");
    const draftTitleInput = container.querySelector("#dca-draft-title");
    const draftTagsInput = container.querySelector("#dca-draft-tags");
    const draftContentInput = container.querySelector("#dca-draft-content");
    const useAiCheck = container.querySelector("#dca-use-ai");
    const saveBtn = container.querySelector("#dca-save-btn");
    const savedBanner = container.querySelector("#dca-saved-banner");

    const typeLabels = {
      record: "记录",
      task: "任务",
      problem: "问题",
      knowledge: "知识",
    };

    function renderEvents() {
      const events = timelineData?.events || [];
      const filtered = activeFilter === "all" ? events : events.filter((e) => e.entity_type === activeFilter);
      timelineCountEl.textContent = `显示 ${filtered.length} / ${events.length} 条`;

      if (!filtered.length) {
        timelineEl.innerHTML = `<div style="padding:28px 12px;text-align:center;color:var(--color-text-muted);font-size:13px">${
          events.length ? "当前筛选分类下暂无事件" : "该日期暂无记录、任务、问题或知识更新"
        }</div>`;
        return;
      }

      timelineEl.innerHTML = filtered
        .map((ev) => {
          const typeLabel = typeLabels[ev.entity_type] || ev.entity_type;
          const projBadge = ev.project_name
            ? `<span class="dca-type-tag">${uiCtx.escapeHtml(ev.project_name)}</span>`
            : "";
          return `
            <a class="dca-event-card type-${uiCtx.escapeHtml(ev.entity_type)}" href="${uiCtx.escapeHtml(ev.href || "#/")}">
              <div class="dca-event-top">
                <div class="dca-event-badges">
                  <span class="dca-type-tag">${uiCtx.escapeHtml(typeLabel)}</span>
                  <span>${uiCtx.escapeHtml(ev.action_label || "")}</span>
                  ${projBadge}
                </div>
                <span>${uiCtx.escapeHtml(ev.time_short || "")}</span>
              </div>
              <div class="dca-event-title">${uiCtx.escapeHtml(ev.title || "未命名")}</div>
              ${ev.summary ? `<div class="dca-event-summary">${uiCtx.escapeHtml(ev.summary)}</div>` : ""}
            </a>
          `;
        })
        .join("");
    }

    function updateStats() {
      const s = timelineData?.stats || { total: 0, records: 0, tasks: 0, problems: 0, knowledge: 0 };
      container.querySelector("#dca-stat-total").textContent = String(s.total ?? 0);
      container.querySelector("#dca-stat-records").textContent = String(s.records ?? 0);
      container.querySelector("#dca-stat-tasks").textContent = String(s.tasks ?? 0);
      container.querySelector("#dca-stat-problems").textContent = String(s.problems ?? 0);
      container.querySelector("#dca-stat-knowledge").textContent = String(s.knowledge ?? 0);
    }

    async function loadTimeline(targetDate) {
      selectedDate = targetDate || dateInput.value || localDateOffset(0);
      dateInput.value = selectedDate;
      savedBanner.classList.add("hidden");
      aiBanner.classList.add("hidden");
      loadBtn.disabled = true;
      timelineEl.innerHTML = `<div style="color:var(--color-text-muted);font-size:13px">正在聚合 ${uiCtx.escapeHtml(selectedDate)} 的动态…</div>`;

      try {
        const res = await uiCtx.api.get(`timeline?date=${encodeURIComponent(selectedDate)}`);
        timelineData = res;
        if (typeof res?.config?.ai_draft === "boolean") {
          useAiCheck.checked = res.config.ai_draft;
        }
        draftTitleInput.value = `${res.date} 每日工作事实流小结`;
        draftContentInput.value = res.draft_markdown || "";
        updateStats();
        renderEvents();
      } catch (err) {
        timelineEl.innerHTML = `<div style="color:var(--color-danger);font-size:13px">聚合失败: ${uiCtx.escapeHtml(err.message)}</div>`;
        uiCtx.showToast(`聚合失败: ${err.message}`, "error");
      } finally {
        loadBtn.disabled = false;
      }
    }

    statsRow.querySelectorAll(".dca-stat-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        activeFilter = chip.dataset.filter || "all";
        statsRow.querySelectorAll(".dca-stat-chip").forEach((c) => c.classList.toggle("active", c === chip));
        renderEvents();
      });
    });

    loadBtn.addEventListener("click", () => loadTimeline(dateInput.value));
    todayBtn.addEventListener("click", () => loadTimeline(localDateOffset(0)));
    yesterdayBtn.addEventListener("click", () => loadTimeline(localDateOffset(-1)));
    dateInput.addEventListener("change", () => loadTimeline(dateInput.value));

    resetDraftBtn.addEventListener("click", () => {
      if (!timelineData) return;
      draftContentInput.value = timelineData.draft_markdown || "";
      aiBanner.classList.add("hidden");
      uiCtx.showToast("已恢复为本地事实聚合草稿", "info");
    });

    synthBtn.addEventListener("click", async () => {
      const targetDate = dateInput.value || selectedDate;
      synthBtn.disabled = true;
      const oldLabel = synthBtn.textContent;
      synthBtn.textContent = "⏳ 提炼中…";
      try {
        const res = await uiCtx.api.post("synthesize", {
          date: targetDate,
          use_ai: useAiCheck.checked,
        });
        draftContentInput.value = res.markdown || "";
        aiBanner.textContent = `${res.ai_used ? "🤖 " : "ℹ️ "}${res.ai_message || "草稿已更新"}`;
        aiBanner.classList.toggle("is-warn", !res.ai_used);
        aiBanner.classList.remove("hidden");
        uiCtx.showToast(res.ai_used ? "AI 日终小结已生成" : "已生成本地事实草稿", "success");
      } catch (err) {
        uiCtx.showToast(`提炼失败: ${err.message}`, "error");
      } finally {
        synthBtn.disabled = false;
        synthBtn.textContent = oldLabel;
      }
    });

    saveBtn.addEventListener("click", async () => {
      const content = draftContentInput.value.trim();
      if (!content) {
        uiCtx.showToast("请先输入或生成工作记录正文", "warning");
        return;
      }
      const tags = draftTagsInput.value
        .replace(/，/g, ",")
        .split(",")
        .map((t) => t.trim().replace(/^#/, ""))
        .filter(Boolean);

      saveBtn.disabled = true;
      const oldLabel = saveBtn.textContent;
      saveBtn.textContent = "⏳ 保存中…";
      try {
        const saved = await uiCtx.api.post("save-draft", {
          date: dateInput.value || selectedDate,
          title: draftTitleInput.value.trim(),
          content,
          tags,
        });
        uiCtx.showToast("已保存为工作记录", "success");
        await uiCtx.refreshLookups();
        savedBanner.innerHTML = `
          <span>✅ 已存为工作记录（类型：${uiCtx.escapeHtml(saved.type)} · 日期：${uiCtx.escapeHtml(saved.record_date)}）</span>
          <a class="btn btn-sm btn-primary" href="${uiCtx.escapeHtml(saved.href)}">查看记录 →</a>
        `;
        savedBanner.classList.remove("hidden");
      } catch (err) {
        uiCtx.showToast(`保存失败: ${err.message}`, "error");
      } finally {
        saveBtn.disabled = false;
        saveBtn.textContent = oldLabel;
      }
    });

    await loadTimeline(selectedDate);
  }

  uiCtx.registerRoute("daily-context-aggregator", {
    label: "每日事实流",
    icon: "🧩",
    render: renderAggregator,
  });

  uiCtx.registerDashboardWidget({
    id: "daily-context-summary",
    title: "🧩 今日工作事实流",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">加载中…</div>`;
      try {
        const res = await uiCtx.api.get("timeline");
        const st = res.stats || {};
        const events = (res.events || []).slice(0, 2);
        const listHtml = events.length
          ? events
              .map(
                (ev) => `<div style="font-size:12px;padding:3px 0;border-bottom:1px solid var(--color-border)">
                  <span class="badge">${uiCtx.escapeHtml(ev.time_short || "")}</span>
                  <strong>${uiCtx.escapeHtml(ev.title || ev.action_label || "")}</strong>
                </div>`
              )
              .join("")
          : `<div style="font-size:12px;color:var(--color-text-muted)">今日暂无动态事件</div>`;
        el.innerHTML = `
          <div style="display:flex;gap:10px;flex-wrap:wrap;font-size:12px;margin-bottom:8px">
            <span>记录 <strong>${st.records || 0}</strong></span>
            <span>任务 <strong>${st.tasks || 0}</strong></span>
            <span>问题 <strong>${st.problems || 0}</strong></span>
            <span>知识 <strong>${st.knowledge || 0}</strong></span>
          </div>
          ${listHtml}
          <div style="margin-top:10px"><a href="#/daily-context-aggregator" class="btn btn-sm btn-primary">汇总今日事实流 →</a></div>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      }
    },
  });
}
