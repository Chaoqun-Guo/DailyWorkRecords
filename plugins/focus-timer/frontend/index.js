export function register(uiCtx) {
  const RING_RADIUS = 88;
  const RING_CIRCUMFERENCE = 2 * Math.PI * RING_RADIUS;

  const state = {
    mode: "focus", // focus | short_break | long_break
    focusMinutes: 25,
    breakMinutes: 5,
    autoSaveRecord: true,
    presetMinutes: 25,
    totalSeconds: 25 * 60,
    remainingSeconds: 25 * 60,
    running: false,
    hasStarted: false,
    intervalId: null,
    submitting: false,
    projects: [],
    tasks: [],
    sessions: [],
    stats: {
      total_sessions: 0,
      today_minutes: 0,
      week_minutes: 0,
      total_minutes: 0,
    },
    form: {
      projectId: "",
      taskId: "",
      summary: "",
      tagsText: "",
      saveAsRecord: true,
    },
    settingsLoaded: false,
    listeners: new Set(),
    onAutoComplete: null,
  };

  function formatMMSS(sec) {
    const safe = Math.max(0, Math.floor(sec));
    const m = Math.floor(safe / 60);
    const s = safe % 60;
    return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }

  function modeLabel(mode) {
    if (mode === "short_break") return "☕ 短时休息";
    if (mode === "long_break") return "🌿 长时休息";
    return "🍅 深度专注";
  }

  function playBeep() {
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      const ac = new AudioCtx();
      const osc = ac.createOscillator();
      const gain = ac.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(660, ac.currentTime);
      gain.gain.setValueAtTime(0.08, ac.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, ac.currentTime + 0.45);
      osc.connect(gain);
      gain.connect(ac.destination);
      osc.start();
      osc.stop(ac.currentTime + 0.45);
    } catch (_) {}
  }

  function notifyListeners() {
    for (const fn of state.listeners) {
      try {
        fn();
      } catch (_) {}
    }
  }

  function stopTicker() {
    if (state.intervalId !== null) {
      clearInterval(state.intervalId);
      state.intervalId = null;
    }
    state.running = false;
  }

  function resetTimer(minutes = state.presetMinutes) {
    stopTicker();
    const mins = Math.max(1, Math.min(240, Number(minutes) || 25));
    state.presetMinutes = mins;
    state.totalSeconds = mins * 60;
    state.remainingSeconds = mins * 60;
    state.hasStarted = false;
    notifyListeners();
  }

  function setMode(mode) {
    state.mode = mode;
    if (mode === "focus") {
      resetTimer(state.focusMinutes || 25);
    } else if (mode === "short_break") {
      resetTimer(state.breakMinutes || 5);
    } else {
      resetTimer(15);
    }
  }

  async function submitSession({ durationMinutes, isEarly = false }) {
    if (state.submitting) return;
    state.submitting = true;
    notifyListeners();
    try {
      const tags = (state.form.tagsText || "")
        .split(/[,，]/)
        .map((t) => t.trim())
        .filter(Boolean);
      const res = await uiCtx.api.post("sessions", {
        duration_minutes: Math.max(1, Math.min(240, Math.round(durationMinutes))),
        mode: state.mode,
        project_id: state.form.projectId || null,
        task_id: state.form.taskId || null,
        summary: state.form.summary || "",
        tags,
        save_as_record: state.mode === "focus" ? Boolean(state.form.saveAsRecord) : false,
      });

      if (res?.session) {
        state.sessions = [res.session, ...state.sessions];
      }
      if (res?.stats) {
        state.stats = res.stats;
      }
      if (res?.session?.record_id) {
        await uiCtx.refreshLookups();
      }

      const prefix = isEarly ? "已提前完成" : "计时结束";
      const msg = res?.session?.record_id
        ? `${prefix}：已记录 ${durationMinutes} 分钟并同步写入工作记录`
        : `${prefix}：已记录 ${durationMinutes} 分钟`;
      uiCtx.showToast(msg, "success");

      if (state.mode === "focus") {
        state.form.summary = "";
      }
      resetTimer(state.presetMinutes);
      if (typeof state.onAutoComplete === "function") {
        state.onAutoComplete();
      }
    } catch (err) {
      uiCtx.showToast(err.message || "保存专注会话失败", "error");
    } finally {
      state.submitting = false;
      notifyListeners();
    }
  }

  function startTimer() {
    if (state.running) return;
    if (state.remainingSeconds <= 0) {
      state.remainingSeconds = state.totalSeconds;
    }
    state.running = true;
    state.hasStarted = true;
    state.intervalId = setInterval(() => {
      if (state.remainingSeconds > 1) {
        state.remainingSeconds -= 1;
        notifyListeners();
      } else {
        state.remainingSeconds = 0;
        stopTicker();
        playBeep();
        notifyListeners();
        submitSession({ durationMinutes: state.presetMinutes, isEarly: false });
      }
    }, 1000);
    notifyListeners();
  }

  function pauseTimer() {
    stopTicker();
    notifyListeners();
  }

  function finishEarly() {
    const elapsedSeconds = Math.max(60, state.totalSeconds - state.remainingSeconds);
    const elapsedMinutes = Math.max(1, Math.round(elapsedSeconds / 60));
    stopTicker();
    submitSession({ durationMinutes: elapsedMinutes, isEarly: true });
  }

  async function loadBackendData() {
    const data = await uiCtx.api.get("sessions");
    state.sessions = data.sessions || [];
    state.stats = data.stats || state.stats;
    state.projects = data.projects || [];
    state.tasks = data.tasks || [];

    const cfg = data.settings || {};
    if (typeof cfg.focus_minutes === "number") {
      state.focusMinutes = cfg.focus_minutes;
    }
    if (typeof cfg.break_minutes === "number") {
      state.breakMinutes = cfg.break_minutes;
    }
    if (typeof cfg.auto_save_record === "boolean") {
      state.autoSaveRecord = cfg.auto_save_record;
      if (!state.settingsLoaded) {
        state.form.saveAsRecord = cfg.auto_save_record;
      }
    }

    if (!state.settingsLoaded && !state.running && !state.hasStarted) {
      state.settingsLoaded = true;
      const initMins = state.mode === "focus" ? state.focusMinutes : state.breakMinutes;
      state.presetMinutes = initMins;
      state.totalSeconds = initMins * 60;
      state.remainingSeconds = initMins * 60;
    } else {
      state.settingsLoaded = true;
    }
    notifyListeners();
  }

  async function renderFocusPage(container, { query } = {}) {
    const originProject = query?.get("project_id");
    container.innerHTML = `
      <div class="page-header">
        <h1 class="page-title">🍅 专注番茄钟与工时</h1>
        <span class="badge badge-primary">效率工具</span>
      </div>

      <div class="focus-kpi-grid" id="ft-kpi-bar">
        <div class="card focus-kpi-card">
          <div class="focus-kpi-label">今日专注分钟</div>
          <div class="focus-kpi-value" id="ft-kpi-today">--</div>
        </div>
        <div class="card focus-kpi-card">
          <div class="focus-kpi-label">本周专注</div>
          <div class="focus-kpi-value" id="ft-kpi-week">--</div>
        </div>
        <div class="card focus-kpi-card">
          <div class="focus-kpi-label">累计番茄数</div>
          <div class="focus-kpi-value" id="ft-kpi-count">--</div>
        </div>
      </div>

      <div class="focus-layout">
        <div class="card focus-timer-card">
          <div class="focus-mode-tabs" id="ft-mode-tabs">
            <button type="button" class="btn btn-sm" data-mode="focus">🍅 专注</button>
            <button type="button" class="btn btn-sm" data-mode="short_break">☕ 短休</button>
            <button type="button" class="btn btn-sm" data-mode="long_break">🌿 长休</button>
          </div>

          <div class="focus-preset-row" id="ft-presets">
            <button type="button" class="btn btn-sm" data-preset="25">25:00</button>
            <button type="button" class="btn btn-sm" data-preset="45">45:00</button>
            <button type="button" class="btn btn-sm" data-preset="15">15:00</button>
            <button type="button" class="btn btn-sm" id="ft-preset-setting">默认设置</button>
          </div>

          <div class="focus-ring-wrap">
            <svg class="focus-ring-svg" viewBox="0 0 200 200" aria-hidden="true">
              <circle class="focus-ring-track" cx="100" cy="100" r="${RING_RADIUS}" />
              <circle
                class="focus-ring-progress"
                id="ft-ring-progress"
                cx="100"
                cy="100"
                r="${RING_RADIUS}"
                stroke-dasharray="${RING_CIRCUMFERENCE}"
                stroke-dashoffset="0"
              />
            </svg>
            <div class="focus-ring-center">
              <div class="focus-clock-text" id="ft-clock-display">25:00</div>
              <div class="focus-clock-status" id="ft-clock-status">准备就绪</div>
            </div>
          </div>

          <div class="focus-controls">
            <button type="button" class="btn btn-primary" id="ft-start-pause-btn">▶ 开始专注</button>
            <button type="button" class="btn" id="ft-reset-btn">↺ 重置</button>
            <button type="button" class="btn" id="ft-finish-btn">✓ 提前完成</button>
          </div>

          <div class="focus-form-divider"></div>

          <div class="grid-2">
            <div class="form-group">
              <label class="form-label">关联项目</label>
              <select id="ft-project-select" class="select">
                <option value="">不关联项目</option>
              </select>
            </div>
            <div class="form-group">
              <label class="form-label">关联任务</label>
              <select id="ft-task-select" class="select">
                <option value="">不关联任务</option>
              </select>
            </div>
          </div>

          <div class="form-group">
            <label class="form-label">专注目标 / 完成总结</label>
            <textarea id="ft-summary-input" class="textarea" rows="2" placeholder="例如：完成插件 API 联调与单元测试…"></textarea>
          </div>

          <div class="form-group">
            <label class="form-label">标签（逗号分隔）</label>
            <input id="ft-tags-input" class="input" placeholder="例如：专注, 开发, 复盘" />
          </div>

          <label class="settings-check-label" id="ft-save-record-wrap">
            <input type="checkbox" id="ft-save-record-check" />
            同步写入工作记录（生成日志条目）
          </label>
        </div>

        <div class="card">
          <div class="focus-history-header">
            <h3 class="card-title" style="margin:0">📜 最近专注记录</h3>
            <button type="button" class="btn btn-sm btn-danger" id="ft-clear-btn">清空历史</button>
          </div>
          <div class="focus-filter-bar">
            <input id="ft-filter-q" type="search" class="input" placeholder="搜索专注总结、项目、任务或标签…" />
            <select id="ft-filter-mode" class="select select-sm">
              <option value="">全部模式</option>
              <option value="focus">深度专注</option>
              <option value="short_break">短时休息</option>
              <option value="long_break">长时休息</option>
            </select>
          </div>
          <div class="focus-batch-bar">
            <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
              <input type="checkbox" id="ft-batch-sel-all" /> 全选 (<span id="ft-batch-sel-cnt">0</span>)
            </label>
            <button type="button" class="btn btn-sm btn-danger" id="ft-batch-del-btn" disabled>🗑️ 批量删除</button>
          </div>
          <div id="ft-history-wrap" class="focus-history-wrap">
            <div class="focus-empty">加载中…</div>
          </div>
        </div>
      </div>
    `;

    const kpiToday = container.querySelector("#ft-kpi-today");
    const kpiWeek = container.querySelector("#ft-kpi-week");
    const kpiCount = container.querySelector("#ft-kpi-count");
    const clockDisplay = container.querySelector("#ft-clock-display");
    const clockStatus = container.querySelector("#ft-clock-status");
    const ringEl = container.querySelector("#ft-ring-progress");
    const startPauseBtn = container.querySelector("#ft-start-pause-btn");
    const resetBtn = container.querySelector("#ft-reset-btn");
    const finishBtn = container.querySelector("#ft-finish-btn");
    const projSel = container.querySelector("#ft-project-select");
    const taskSel = container.querySelector("#ft-task-select");
    const summaryInput = container.querySelector("#ft-summary-input");
    const tagsInput = container.querySelector("#ft-tags-input");
    const saveCheck = container.querySelector("#ft-save-record-check");
    const saveWrap = container.querySelector("#ft-save-record-wrap");
    const historyWrap = container.querySelector("#ft-history-wrap");
    const filterQEl = container.querySelector("#ft-filter-q");
    const filterModeEl = container.querySelector("#ft-filter-mode");
    const batchSelAllEl = container.querySelector("#ft-batch-sel-all");
    const batchSelCntEl = container.querySelector("#ft-batch-sel-cnt");
    const batchDelBtn = container.querySelector("#ft-batch-del-btn");
    const selectedSessionIds = new Set();

    function syncFtBatchUi(visibleItems) {
      const ids = visibleItems.map((s) => s.session_id);
      const chkVis = ids.filter((id) => selectedSessionIds.has(id)).length;
      if (batchSelCntEl) batchSelCntEl.textContent = String(selectedSessionIds.size);
      if (batchDelBtn) batchDelBtn.disabled = selectedSessionIds.size === 0;
      if (batchSelAllEl) {
        batchSelAllEl.checked = ids.length > 0 && chkVis === ids.length;
        batchSelAllEl.indeterminate = chkVis > 0 && chkVis < ids.length;
      }
    }

    function renderDropdowns() {
      const curProj = state.form.projectId;
      const curTask = state.form.taskId;

      const projOptions = ['<option value="">不关联项目</option>']
        .concat(
          (state.projects || []).map(
            (p) => `<option value="${uiCtx.escapeHtml(p.id)}">${uiCtx.escapeHtml(p.name)}</option>`
          )
        )
        .join("");
      projSel.innerHTML = projOptions;
      projSel.value = curProj;

      const filteredTasks = curProj
        ? (state.tasks || []).filter((t) => !t.project_id || t.project_id === curProj)
        : state.tasks || [];
      const taskOptions = ['<option value="">不关联任务</option>']
        .concat(
          filteredTasks.map(
            (t) =>
              `<option value="${uiCtx.escapeHtml(t.id)}">[${uiCtx.escapeHtml(t.priority || "P2")}] ${uiCtx.escapeHtml(t.title)}</option>`
          )
        )
        .join("");
      taskSel.innerHTML = taskOptions;
      taskSel.value = curTask;
    }

    function renderHistory() {
      const qNorm = (filterQEl?.value || "").trim().toLowerCase();
      const mNorm = filterModeEl?.value || "";
      const items = (state.sessions || []).filter((s) => {
        if (mNorm && s.mode !== mNorm) return false;
        if (qNorm) {
          const hay = `${s.summary || ""}\n${s.project_name || ""}\n${s.task_title || ""}\n${(s.tags || []).join(" ")}`.toLowerCase();
          if (!hay.includes(qNorm)) return false;
        }
        return true;
      });
      if (!items.length) {
        historyWrap.innerHTML = `<div class="focus-empty">${(state.sessions || []).length ? "无匹配专注记录" : "暂无专注会话，点击「▶ 开始专注」开启第一颗番茄吧。"}</div>`;
        syncFtBatchUi([]);
        return;
      }

      historyWrap.innerHTML = `
        <table class="focus-history-table">
          <thead>
            <tr>
              <th style="width:28px">选</th>
              <th>模式 / 时长</th>
              <th>总结与关联</th>
              <th>时间</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            ${items
              .map((s) => {
                const modeBadgeClass =
                  s.mode === "focus" ? "badge-primary" : "badge";
                const linkMeta = [s.project_name, s.task_title]
                  .filter(Boolean)
                  .map((v) => uiCtx.escapeHtml(v))
                  .join(" · ");
                const tagsHtml = (s.tags || [])
                  .map((t) => `<span class="badge">#${uiCtx.escapeHtml(t)}</span>`)
                  .join(" ");
                const recordLink = s.record_href
                  ? `<a class="focus-record-link" href="${uiCtx.escapeHtml(s.record_href)}">查看记录 ↗</a>`
                  : "";
                return `
                  <tr>
                    <td>
                      <input type="checkbox" class="ft-sess-cb" data-sid="${uiCtx.escapeHtml(s.session_id)}" ${selectedSessionIds.has(s.session_id) ? "checked" : ""} aria-label="选择会话" />
                    </td>
                    <td>
                      <span class="badge ${modeBadgeClass}">${uiCtx.escapeHtml(modeLabel(s.mode))}</span>
                      <div class="focus-duration-cell">${uiCtx.escapeHtml(String(s.duration_minutes))} 分钟</div>
                    </td>
                    <td>
                      <div class="focus-summary-cell">${uiCtx.escapeHtml(s.summary || "（未填写总结）")}</div>
                      ${linkMeta ? `<div class="focus-meta-cell">${linkMeta}</div>` : ""}
                      ${tagsHtml || recordLink ? `<div class="focus-tags-row">${tagsHtml} ${recordLink}</div>` : ""}
                    </td>
                    <td class="focus-time-cell">${uiCtx.escapeHtml(uiCtx.formatTimeShort(s.completed_at))}</td>
                    <td>
                      <div style="display:flex;gap:4px;flex-wrap:wrap">
                        <button type="button" class="btn btn-sm" data-edit-session="${uiCtx.escapeHtml(s.session_id)}">✏️</button>
                        <button type="button" class="btn btn-sm btn-danger" data-del-session="${uiCtx.escapeHtml(s.session_id)}">删除</button>
                      </div>
                    </td>
                  </tr>
                `;
              })
              .join("")}
          </tbody>
        </table>
      `;

      historyWrap.querySelectorAll(".ft-sess-cb").forEach((cb) => {
        cb.onchange = () => {
          if (cb.checked) selectedSessionIds.add(cb.dataset.sid);
          else selectedSessionIds.delete(cb.dataset.sid);
          syncFtBatchUi(items);
        };
      });

      historyWrap.querySelectorAll("[data-edit-session]").forEach((btn) => {
        btn.onclick = () => {
          const sid = btn.dataset.editSession;
          const sess = (state.sessions || []).find((x) => x.session_id === sid);
          if (!sess) return;
          uiCtx.openModal({
            title: "✏️ 编辑专注记录",
            bodyHtml: `
              <div class="form-group">
                <label class="form-label">专注完成总结</label>
                <textarea id="ft-ed-sum" class="textarea" rows="3">${uiCtx.escapeHtml(sess.summary || "")}</textarea>
              </div>
              <div class="form-group">
                <label class="form-label">标签（逗号分隔）</label>
                <input id="ft-ed-tags" class="input" value="${uiCtx.escapeHtml((sess.tags || []).join(", "))}" />
              </div>
            `,
            footerHtml: `<button type="button" class="btn" id="ft-ed-cancel">取消</button><button type="button" class="btn btn-primary" id="ft-ed-save">保存</button>`,
            onMount: (box, close) => {
              box.querySelector("#ft-ed-cancel").onclick = close;
              box.querySelector("#ft-ed-save").onclick = async () => {
                const summary = box.querySelector("#ft-ed-sum").value.trim();
                const tags = box.querySelector("#ft-ed-tags").value.split(/[,，]/).map((s) => s.trim()).filter(Boolean);
                try {
                  const res = await uiCtx.api.patch(`sessions/${encodeURIComponent(sid)}`, { summary, tags });
                  if (res?.session) Object.assign(sess, res.session);
                  close();
                  uiCtx.showToast("已更新专注记录", "success");
                  syncUi();
                } catch (err) {
                  uiCtx.showToast(err.message || "更新失败", "error");
                }
              };
            },
          });
        };
      });

      historyWrap.querySelectorAll("[data-del-session]").forEach((btn) => {
        btn.onclick = async () => {
          const sid = btn.dataset.delSession;
          const ok = await uiCtx.confirmDialog({
            title: "删除专注会话",
            message: "确认删除该条专注计时记录？",
            confirmText: "确认删除",
            dangerLevel: "medium",
          });
          if (!ok) return;
          try {
            const res = await uiCtx.api.del(`sessions/${encodeURIComponent(sid)}`);
            selectedSessionIds.delete(sid);
            state.sessions = state.sessions.filter((it) => it.session_id !== sid);
            if (res?.stats) state.stats = res.stats;
            uiCtx.showToast("已删除该专注记录", "info");
            syncUi();
          } catch (err) {
            uiCtx.showToast(err.message || "删除失败", "error");
          }
        };
      });
      syncFtBatchUi(items);
    }

    function syncUi() {
      if (!container.isConnected) return;

      kpiToday.textContent = `${state.stats.today_minutes ?? 0} 分钟`;
      kpiWeek.textContent = `${state.stats.week_minutes ?? 0} 分钟`;
      kpiCount.textContent = `${state.stats.total_sessions ?? 0} 个`;

      clockDisplay.textContent = formatMMSS(state.remainingSeconds);
      if (state.submitting) {
        clockStatus.textContent = "正在保存记录…";
      } else if (state.running) {
        clockStatus.textContent = state.mode === "focus" ? "专注进行中…" : "休息倒计时…";
      } else if (state.hasStarted) {
        clockStatus.textContent = "已暂停";
      } else {
        clockStatus.textContent = "准备就绪";
      }

      const ratio = state.totalSeconds > 0 ? state.remainingSeconds / state.totalSeconds : 1;
      const offset = RING_CIRCUMFERENCE * (1 - Math.max(0, Math.min(1, ratio)));
      ringEl.style.strokeDashoffset = String(offset);
      ringEl.classList.toggle("is-break", state.mode !== "focus");

      startPauseBtn.textContent = state.running ? "⏸ 暂停" : state.hasStarted ? "▶ 继续" : "▶ 开始";
      startPauseBtn.disabled = state.submitting;
      finishBtn.disabled = state.submitting;

      container.querySelectorAll("#ft-mode-tabs [data-mode]").forEach((btn) => {
        btn.classList.toggle("btn-primary", btn.dataset.mode === state.mode);
      });
      container.querySelectorAll("#ft-presets [data-preset]").forEach((btn) => {
        btn.classList.toggle("btn-primary", Number(btn.dataset.preset) === state.presetMinutes);
      });

      saveWrap.classList.toggle("hidden", state.mode !== "focus");
      if (summaryInput.value !== state.form.summary) summaryInput.value = state.form.summary;
      if (tagsInput.value !== state.form.tagsText) tagsInput.value = state.form.tagsText;
      saveCheck.checked = Boolean(state.form.saveAsRecord);

      renderHistory();
    }

    container.querySelectorAll("#ft-mode-tabs [data-mode]").forEach((btn) => {
      btn.onclick = () => {
        if (state.running) {
          uiCtx.showToast("请先暂停或重置当前计时再切换模式", "warning");
          return;
        }
        setMode(btn.dataset.mode);
      };
    });

    container.querySelectorAll("#ft-presets [data-preset]").forEach((btn) => {
      btn.onclick = () => {
        if (state.running) {
          uiCtx.showToast("计时进行中，请先暂停再调整时长", "warning");
          return;
        }
        resetTimer(Number(btn.dataset.preset));
      };
    });

    container.querySelector("#ft-preset-setting").onclick = () => {
      if (state.running) {
        uiCtx.showToast("计时进行中，请先暂停再调整时长", "warning");
        return;
      }
      resetTimer(state.mode === "focus" ? state.focusMinutes : state.breakMinutes);
    };

    startPauseBtn.onclick = () => {
      if (state.running) {
        pauseTimer();
      } else {
        startTimer();
      }
    };

    resetBtn.onclick = () => resetTimer(state.presetMinutes);
    finishBtn.onclick = () => finishEarly();

    projSel.onchange = () => {
      state.form.projectId = projSel.value;
      renderDropdowns();
    };
    taskSel.onchange = () => {
      state.form.taskId = taskSel.value;
    };
    summaryInput.oninput = () => {
      state.form.summary = summaryInput.value;
    };
    tagsInput.oninput = () => {
      state.form.tagsText = tagsInput.value;
    };
    saveCheck.onchange = () => {
      state.form.saveAsRecord = saveCheck.checked;
    };

    filterQEl.oninput = () => renderHistory();
    filterModeEl.onchange = () => renderHistory();
    batchSelAllEl.onchange = () => {
      const qNorm = (filterQEl?.value || "").trim().toLowerCase();
      const mNorm = filterModeEl?.value || "";
      const visible = (state.sessions || []).filter((s) => {
        if (mNorm && s.mode !== mNorm) return false;
        if (qNorm) {
          const hay = `${s.summary || ""}\n${s.project_name || ""}\n${s.task_title || ""}\n${(s.tags || []).join(" ")}`.toLowerCase();
          if (!hay.includes(qNorm)) return false;
        }
        return true;
      });
      visible.forEach((s) => {
        if (batchSelAllEl.checked) selectedSessionIds.add(s.session_id);
        else selectedSessionIds.delete(s.session_id);
      });
      renderHistory();
    };
    batchDelBtn.onclick = async () => {
      const ids = Array.from(selectedSessionIds);
      if (!ids.length) return;
      const ok = await uiCtx.confirmDialog({
        title: "批量删除专注记录",
        message: `确认永久删除选中的 ${ids.length} 条专注会话记录？`,
        confirmText: `确认删除 (${ids.length})`,
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        const res = await uiCtx.api.post("sessions/batch", { action: "delete", session_ids: ids });
        state.sessions = (state.sessions || []).filter((s) => !selectedSessionIds.has(s.session_id));
        selectedSessionIds.clear();
        if (res?.stats) state.stats = res.stats;
        uiCtx.showToast(res.message || "批量删除完成", "info");
        syncUi();
      } catch (err) {
        uiCtx.showToast(err.message || "批量删除失败", "error");
      }
    };

    container.querySelector("#ft-clear-btn").onclick = async () => {
      if (!state.sessions.length) return;
      const ok = await uiCtx.confirmDialog({
        title: "清空专注历史",
        message: "将清空所有番茄钟历史记录与工时统计（已写入工作记录的正文不会被删除）。",
        confirmText: "确认清空",
        dangerLevel: "high",
      });
      if (!ok) return;
      try {
        const res = await uiCtx.api.del("sessions");
        state.sessions = [];
        if (res?.stats) state.stats = res.stats;
        uiCtx.showToast("专注历史已清空", "info");
        syncUi();
      } catch (err) {
        uiCtx.showToast(err.message || "清空失败", "error");
      }
    };

    const listener = () => {
      if (!container.isConnected) {
        state.listeners.delete(listener);
        return;
      }
      syncUi();
    };
    state.listeners.add(listener);

    try {
      await loadBackendData();
      if (!state.running && !state.hasStarted && state.projects.some(p => p.id === originProject)) {
        state.form.projectId = originProject;
        state.form.taskId = "";
      }
      renderDropdowns();
    } catch (err) {
      uiCtx.showToast(err.message || "加载专注数据失败", "error");
    }
    syncUi();
  }

  uiCtx.registerRoute("focus-timer", {
    label: "专注番茄钟",
    icon: "🍅",
    render: renderFocusPage,
  });

  uiCtx.registerDashboardWidget({
    id: "focus-timer-mini",
    title: "🍅 快捷专注计时",
    render: (el) => {
      el.innerHTML = `
        <div class="focus-widget-box">
          <div class="focus-widget-top">
            <div>
              <div class="focus-widget-mode" id="ft-w-mode">🍅 深度专注</div>
              <div class="focus-widget-clock" id="ft-w-clock">25:00</div>
            </div>
            <div class="focus-widget-stats">
              <span>今日 <strong id="ft-w-today">0</strong> 分钟</span>
              <span>累计 <strong id="ft-w-count">0</strong> 番茄</span>
            </div>
          </div>
          <div class="focus-widget-actions">
            <button type="button" class="btn btn-primary btn-sm" id="ft-w-toggle">▶ 开始</button>
            <button type="button" class="btn btn-sm" id="ft-w-reset">↺ 重置</button>
            <button type="button" class="btn btn-sm" id="ft-w-open">进入完整工作台</button>
          </div>
        </div>
      `;

      const modeEl = el.querySelector("#ft-w-mode");
      const clockEl = el.querySelector("#ft-w-clock");
      const todayEl = el.querySelector("#ft-w-today");
      const countEl = el.querySelector("#ft-w-count");
      const toggleBtn = el.querySelector("#ft-w-toggle");
      const resetBtn = el.querySelector("#ft-w-reset");
      const openBtn = el.querySelector("#ft-w-open");

      function syncWidget() {
        if (!el.isConnected) return;
        modeEl.textContent = modeLabel(state.mode);
        clockEl.textContent = formatMMSS(state.remainingSeconds);
        todayEl.textContent = String(state.stats.today_minutes ?? 0);
        countEl.textContent = String(state.stats.total_sessions ?? 0);
        toggleBtn.textContent = state.running ? "⏸ 暂停" : state.hasStarted ? "▶ 继续" : "▶ 开始";
      }

      toggleBtn.onclick = () => {
        if (state.running) pauseTimer();
        else startTimer();
      };
      resetBtn.onclick = () => resetTimer(state.presetMinutes);
      openBtn.onclick = () => {
        window.location.hash = "#/focus-timer";
      };

      const widgetListener = () => {
        if (!el.isConnected) {
          state.listeners.delete(widgetListener);
          return;
        }
        syncWidget();
      };
      state.listeners.add(widgetListener);

      syncWidget();
      loadBackendData().catch((err) => {
        if (el.isConnected) {
          modeEl.textContent = `加载异常: ${err?.message || "请重试"}`;
        }
      });
    },
  });

  return () => {
    stopTicker();
    state.listeners.clear();
  };
}
