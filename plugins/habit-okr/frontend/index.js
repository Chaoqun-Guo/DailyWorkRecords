export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  async function renderPage(container) {
    let state = {
      habits: [],
      okrs: [],
      heatmap_svg: "",
      today: "",
      default_cycle: "2026-Q4",
      default_review_target: "record",
    };
    const selectedHabits = new Set();
    const selectedOkrs = new Set();

    container.innerHTML = `
      <div class="page-header" style="flex-wrap:wrap;gap:10px">
        <div style="min-width:0">
          <h1 class="page-title">🎯 习惯打卡与 OKR 追踪</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">每日/每周习惯连胜统计 · 12周热力图 · 季度 OKR 关键结果权重推进 · KR 一键转任务</div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="button" class="btn btn-sm" id="ho-export-btn">📝 生成复盘入库</button>
          <button type="button" class="btn btn-sm" id="ho-settings-btn">⚙️ 参数</button>
        </div>
      </div>

      <div class="ho-heatmap-wrap" id="ho-heatmap-box">加载热力图中…</div>

      <div class="ho-filter-bar" id="ho-filter-bar">
        <input id="ho-filter-q" class="input ho-filter-input" placeholder="🔍 搜索习惯名称 / 分类 / OKR 目标或 KR…" />
        <select id="ho-filter-freq" class="select ho-filter-select">
          <option value="">全部频次</option>
          <option value="daily">每日打卡</option>
          <option value="workday">工作日</option>
          <option value="weekly">按周目标</option>
        </select>
        <button type="button" class="btn btn-sm" id="ho-filter-reset">重置筛选</button>
      </div>

      <div class="ho-grid">
        <div class="card">
          <h3 class="card-title" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
            <span>🔥 每日 / 每周习惯打卡</span>
            <button type="button" class="btn btn-primary btn-sm" id="ho-add-habit-btn">+ 新建习惯</button>
          </h3>
          <div class="ho-batch-bar" id="ho-habit-batch-bar">
            <div class="ho-batch-left">
              <label class="ho-check-label">
                <input type="checkbox" id="ho-habit-select-all" /> 全选
              </label>
              <span style="font-size:12px;color:var(--color-text-muted)" id="ho-habit-sel-count">已选 0 项</span>
            </div>
            <div class="ho-batch-actions">
              <button type="button" class="btn btn-sm" id="ho-habit-batch-checkin">☑️ 批量打卡</button>
              <button type="button" class="btn btn-sm" id="ho-habit-batch-delete">🗑️ 批量删除</button>
            </div>
          </div>
          <div id="ho-habits-list"><div style="font-size:13px;color:var(--color-text-muted)">加载中…</div></div>
        </div>

        <div class="card">
          <h3 class="card-title" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
            <span>🏆 季度 OKR 目标树</span>
            <button type="button" class="btn btn-primary btn-sm" id="ho-add-okr-btn">+ 新建 OKR</button>
          </h3>
          <div class="ho-batch-bar" id="ho-okr-batch-bar">
            <div class="ho-batch-left">
              <label class="ho-check-label">
                <input type="checkbox" id="ho-okr-select-all" /> 全选
              </label>
              <span style="font-size:12px;color:var(--color-text-muted)" id="ho-okr-sel-count">已选 0 项</span>
            </div>
            <div class="ho-batch-actions">
              <button type="button" class="btn btn-sm" id="ho-okr-batch-delete">🗑️ 批量删除</button>
            </div>
          </div>
          <div id="ho-okrs-list"><div style="font-size:13px;color:var(--color-text-muted)">加载中…</div></div>
        </div>
      </div>
    `;

    const filterQEl = container.querySelector("#ho-filter-q");
    const filterFreqEl = container.querySelector("#ho-filter-freq");

    container.querySelector("#ho-settings-btn").onclick = () => {
      window.location.hash = "#/settings";
    };

    function syncBatchCounts() {
      const hVisibleIds = new Set(state.habits.map((h) => h.id));
      for (const id of [...selectedHabits]) {
        if (!hVisibleIds.has(id)) selectedHabits.delete(id);
      }
      const oVisibleIds = new Set(state.okrs.map((o) => o.id));
      for (const id of [...selectedOkrs]) {
        if (!oVisibleIds.has(id)) selectedOkrs.delete(id);
      }
      const hAllCb = container.querySelector("#ho-habit-select-all");
      if (hAllCb) {
        hAllCb.checked = state.habits.length > 0 && state.habits.every((h) => selectedHabits.has(h.id));
      }
      const oAllCb = container.querySelector("#ho-okr-select-all");
      if (oAllCb) {
        oAllCb.checked = state.okrs.length > 0 && state.okrs.every((o) => selectedOkrs.has(o.id));
      }
      const hCount = container.querySelector("#ho-habit-sel-count");
      if (hCount) hCount.textContent = `已选 ${selectedHabits.size} 项`;
      const oCount = container.querySelector("#ho-okr-sel-count");
      if (oCount) oCount.textContent = `已选 ${selectedOkrs.size} 项`;
    }

    function openHabitModal(existing = null) {
      const isEdit = Boolean(existing);
      uiCtx.openModal({
        title: isEdit ? "✏️ 编辑习惯" : "🎯 新建习惯",
        bodyHtml: `
          <div class="form-group">
            <label class="form-label">习惯名称 *</label>
            <input id="ho-h-title" class="input" value="${esc(existing?.title || "")}" placeholder="例如：每日阅读 30 分钟" />
          </div>
          <div class="ho-modal-grid-2">
            <div class="form-group">
              <label class="form-label">频次规则</label>
              <select id="ho-h-freq" class="select">
                <option value="daily" ${(existing?.frequency || "daily") === "daily" ? "selected" : ""}>每日打卡</option>
                <option value="workday" ${existing?.frequency === "workday" ? "selected" : ""}>工作日 (周一至五)</option>
                <option value="weekly" ${existing?.frequency === "weekly" ? "selected" : ""}>按周目标</option>
              </select>
            </div>
            <div class="form-group">
              <label class="form-label">每周目标天数 (1-7)</label>
              <input id="ho-h-target" type="number" min="1" max="7" class="input" value="${Number(existing?.target_per_week || 7)}" />
            </div>
          </div>
          <div class="form-group">
            <label class="form-label">分类标签</label>
            <input id="ho-h-cat" class="input" value="${esc(existing?.category || "个人提升")}" />
          </div>
        `,
        footerHtml: `<button class="btn" id="ho-h-cancel">取消</button><button class="btn btn-primary" id="ho-h-save">${isEdit ? "保存修改" : "保存"}</button>`,
        onMount: (box, close) => {
          box.querySelector("#ho-h-cancel").onclick = close;
          box.querySelector("#ho-h-save").onclick = async () => {
            const title = box.querySelector("#ho-h-title").value.trim();
            if (!title) {
              uiCtx.showToast("请输入习惯名称", "error");
              return;
            }
            const targetVal = Math.min(7, Math.max(1, Math.round(Number(box.querySelector("#ho-h-target").value || 7))));
            const payload = {
              title,
              frequency: box.querySelector("#ho-h-freq").value,
              target_per_week: targetVal,
              category: box.querySelector("#ho-h-cat").value.trim() || "个人提升",
            };
            try {
              if (isEdit) {
                await uiCtx.api.patch(`habits/${encodeURIComponent(existing.id)}`, payload);
                uiCtx.showToast("习惯已更新", "success");
              } else {
                await uiCtx.api.post("habits", payload);
                uiCtx.showToast("已新建习惯", "success");
              }
              close();
              await loadState();
            } catch (err) {
              uiCtx.showToast(err.message || "保存习惯失败", "error");
            }
          };
        },
      });
    }

    function openOkrModal(existing = null) {
      const isEdit = Boolean(existing);
      const initialKrs = isEdit
        ? (existing.key_results || []).map((kr) => ({
            id: kr.id || "",
            title: kr.title || "",
            start_value: Number(kr.start_value ?? 0),
            target_value: Number(kr.target_value ?? 100),
            current_value: Number(kr.current_value ?? 0),
            unit: kr.unit || "%",
            weight: Number(kr.weight ?? 1),
          }))
        : [
            {
              id: "",
              title: "",
              start_value: 0,
              target_value: 100,
              current_value: 0,
              unit: "%",
              weight: 1,
            },
          ];

      function buildKrRowHtml(kr, idx) {
        return `
          <div class="ho-kr-edit-box" data-kr-idx="${idx}" data-kr-id="${esc(kr.id || "")}">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:6px">
              <span style="font-size:12px;font-weight:600">Key Result ${idx + 1}</span>
              <button type="button" class="btn btn-sm ho-kr-remove-row" ${initialKrs.length <= 1 && !isEdit ? "hidden" : ""}>移除</button>
            </div>
            <div class="form-group">
              <label class="form-label">KR 标题 *</label>
              <input class="input ho-m-kr-title" value="${esc(kr.title)}" placeholder="例如：完成核心模块测试覆盖率达 95%" />
            </div>
            <div class="ho-modal-grid-3">
              <div class="form-group">
                <label class="form-label">目标值</label>
                <input type="number" step="any" class="input ho-m-kr-target" value="${kr.target_value}" />
              </div>
              <div class="form-group">
                <label class="form-label">当前值</label>
                <input type="number" step="any" class="input ho-m-kr-cur" value="${kr.current_value}" />
              </div>
              <div class="form-group">
                <label class="form-label">单位</label>
                <input class="input ho-m-kr-unit" value="${esc(kr.unit || "%")}" />
              </div>
            </div>
            <input type="hidden" class="ho-m-kr-start" value="${kr.start_value}" />
            <input type="hidden" class="ho-m-kr-weight" value="${kr.weight}" />
          </div>
        `;
      }

      uiCtx.openModal({
        title: isEdit ? "✏️ 编辑 OKR 目标" : "🏆 新建 OKR 目标",
        bodyHtml: `
          <div class="ho-modal-grid-cycle">
            <div class="form-group">
              <label class="form-label">周期</label>
              <input id="ho-o-cycle" class="input" value="${esc(existing?.cycle || existing?.timeframe || state.default_cycle || "2026-Q4")}" />
            </div>
            <div class="form-group">
              <label class="form-label">Objective 目标 *</label>
              <input id="ho-o-title" class="input" value="${esc(existing?.title || "")}" placeholder="例如：构建高可靠自动化工作台" />
            </div>
          </div>
          <div id="ho-kr-edit-container">
            ${initialKrs.map((kr, idx) => buildKrRowHtml(kr, idx)).join("")}
          </div>
          <div style="display:flex;justify-content:flex-start;margin-top:4px">
            <button type="button" class="btn btn-sm" id="ho-kr-add-row">+ 添加 Key Result</button>
          </div>
        `,
        footerHtml: `<button class="btn" id="ho-o-cancel">取消</button><button class="btn btn-primary" id="ho-o-save">${isEdit ? "保存修改" : "创建"}</button>`,
        onMount: (box, close) => {
          const krWrap = box.querySelector("#ho-kr-edit-container");
          function wireRemoveButtons() {
            const rows = krWrap.querySelectorAll(".ho-kr-edit-box");
            rows.forEach((row) => {
              const btn = row.querySelector(".ho-kr-remove-row");
              if (!btn) return;
              btn.hidden = rows.length <= 1;
              btn.onclick = () => {
                if (krWrap.querySelectorAll(".ho-kr-edit-box").length <= 1) {
                  uiCtx.showToast("至少保留一个 Key Result", "error");
                  return;
                }
                row.remove();
                wireRemoveButtons();
              };
            });
          }
          wireRemoveButtons();

          box.querySelector("#ho-kr-add-row").onclick = () => {
            const count = krWrap.querySelectorAll(".ho-kr-edit-box").length;
            krWrap.insertAdjacentHTML(
              "beforeend",
              buildKrRowHtml({ id: "", title: "", start_value: 0, target_value: 100, current_value: 0, unit: "%", weight: 1 }, count)
            );
            wireRemoveButtons();
          };

          box.querySelector("#ho-o-cancel").onclick = close;
          box.querySelector("#ho-o-save").onclick = async () => {
            const title = box.querySelector("#ho-o-title").value.trim();
            const cycle = box.querySelector("#ho-o-cycle").value.trim() || state.default_cycle || "2026-Q4";
            if (!title) {
              uiCtx.showToast("请输入 Objective 目标标题", "error");
              return;
            }
            if (cycle.length < 2) {
              uiCtx.showToast("周期长度至少 2 个字符", "error");
              return;
            }
            const krList = [];
            for (const row of krWrap.querySelectorAll(".ho-kr-edit-box")) {
              const krTitle = row.querySelector(".ho-m-kr-title").value.trim();
              if (!krTitle) {
                uiCtx.showToast("请填写所有 Key Result 的标题", "error");
                return;
              }
              krList.push({
                id: row.dataset.krId || "",
                title: krTitle,
                start_value: Number(row.querySelector(".ho-m-kr-start").value || 0),
                target_value: Number(row.querySelector(".ho-m-kr-target").value || 100),
                current_value: Number(row.querySelector(".ho-m-kr-cur").value || 0),
                unit: row.querySelector(".ho-m-kr-unit").value.trim() || "%",
                weight: Math.max(0.01, Number(row.querySelector(".ho-m-kr-weight").value || 1)),
              });
            }
            if (!krList.length) {
              uiCtx.showToast("请至少添加一个 Key Result", "error");
              return;
            }
            try {
              if (isEdit) {
                await uiCtx.api.patch(`okrs/${encodeURIComponent(existing.id)}`, {
                  cycle,
                  timeframe: cycle,
                  title,
                  key_results: krList,
                });
                uiCtx.showToast("OKR 已更新", "success");
              } else {
                await uiCtx.api.post("okrs", {
                  cycle,
                  timeframe: cycle,
                  title,
                  key_results: krList,
                });
                uiCtx.showToast("已创建 OKR 目标", "success");
              }
              close();
              await loadState();
            } catch (err) {
              uiCtx.showToast(err.message || "保存 OKR 失败", "error");
            }
          };
        },
      });
    }

    function renderAll() {
      container.querySelector("#ho-heatmap-box").innerHTML = state.heatmap_svg || "";

      const habitsEl = container.querySelector("#ho-habits-list");
      if (!state.habits.length) {
        habitsEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">暂无匹配习惯，点击右上角「+ 新建习惯」开始追踪</div>`;
      } else {
        habitsEl.innerHTML = state.habits
          .map(
            (h) => `
              <div class="ho-habit-card">
                <div class="ho-card-top">
                  <div class="ho-card-title-wrap">
                    <input type="checkbox" class="ho-habit-cb" data-id="${esc(h.id)}" ${selectedHabits.has(h.id) ? "checked" : ""} />
                    <div class="ho-card-text">
                      <div style="font-weight:600;font-size:14px">${esc(h.title)}</div>
                      <div style="font-size:12px;color:var(--color-text-muted)">${esc(h.category)} · 连胜 <b>${h.current_streak}</b> 天 · 本周 ${h.week_days_done}/${h.target_per_week}</div>
                    </div>
                  </div>
                  <div class="ho-card-actions">
                    <button type="button" class="btn btn-sm ${h.done_today ? "" : "btn-primary"} ho-checkin-btn" data-id="${esc(h.id)}" data-delta="${h.done_today ? -1 : 1}">
                      ${h.done_today ? "✅ 今日已打卡" : "☑️ 打卡 +1"}
                    </button>
                    <button type="button" class="btn btn-sm ho-edit-habit-btn" data-id="${esc(h.id)}">编辑</button>
                    <button type="button" class="btn btn-sm ho-del-habit-btn" data-id="${esc(h.id)}">删</button>
                  </div>
                </div>
              </div>
            `
          )
          .join("");

        habitsEl.querySelectorAll(".ho-habit-cb").forEach((cb) => {
          cb.onchange = () => {
            if (cb.checked) selectedHabits.add(cb.dataset.id);
            else selectedHabits.delete(cb.dataset.id);
            syncBatchCounts();
          };
        });

        habitsEl.querySelectorAll(".ho-checkin-btn").forEach((b) => {
          b.onclick = async () => {
            try {
              await uiCtx.api.post(`habits/${encodeURIComponent(b.dataset.id)}/checkin`, {
                date: state.today || "",
                delta: Number(b.dataset.delta || 1),
              });
              await loadState();
            } catch (err) {
              uiCtx.showToast(err.message || "打卡失败", "error");
            }
          };
        });

        habitsEl.querySelectorAll(".ho-edit-habit-btn").forEach((b) => {
          b.onclick = () => {
            const habit = state.habits.find((x) => x.id === b.dataset.id);
            if (habit) openHabitModal(habit);
          };
        });

        habitsEl.querySelectorAll(".ho-del-habit-btn").forEach((b) => {
          b.onclick = async () => {
            const habit = state.habits.find((x) => x.id === b.dataset.id);
            const ok = await uiCtx.confirmDialog({
              title: "删除习惯",
              message: `确定删除习惯「${habit?.title || ""}」及全部打卡记录吗？`,
              confirmText: "确认删除",
              dangerLevel: "medium",
            });
            if (!ok) return;
            try {
              await uiCtx.api.del(`habits/${encodeURIComponent(b.dataset.id)}`);
              selectedHabits.delete(b.dataset.id);
              await loadState();
              uiCtx.showToast("已删除习惯", "success");
            } catch (err) {
              uiCtx.showToast(err.message || "删除失败", "error");
            }
          };
        });
      }

      const okrsEl = container.querySelector("#ho-okrs-list");
      if (!state.okrs.length) {
        okrsEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">暂无匹配 OKR，点击右上角「+ 新建 OKR」拆解目标</div>`;
      } else {
        okrsEl.innerHTML = state.okrs
          .map(
            (o) => `
              <div class="ho-okr-card">
                <div class="ho-card-top">
                  <div class="ho-card-title-wrap">
                    <input type="checkbox" class="ho-okr-cb" data-id="${esc(o.id)}" ${selectedOkrs.has(o.id) ? "checked" : ""} />
                    <div class="ho-card-text">
                      <span class="badge">${esc(o.cycle)}</span>
                      <b style="margin-left:6px;font-size:14px">${esc(o.title)}</b>
                    </div>
                  </div>
                  <div class="ho-card-actions">
                    <span style="font-weight:700;color:var(--color-primary)">${o.progress_pct}%</span>
                    <button type="button" class="btn btn-sm ho-edit-okr-btn" data-id="${esc(o.id)}">编辑</button>
                    <button type="button" class="btn btn-sm ho-del-okr-btn" data-id="${esc(o.id)}">删</button>
                  </div>
                </div>
                <div class="ho-progress-bar"><div class="ho-progress-fill" style="width:${Math.min(100, o.progress_pct)}%"></div></div>
                ${(o.key_results || [])
                  .map(
                    (kr) => `
                      <div class="ho-kr-row">
                        <div class="ho-kr-info">
                          <div><b>${esc(kr.title)}</b></div>
                          <div style="color:var(--color-text-muted)">${kr.current_value} / ${kr.target_value} ${esc(kr.unit)} (${kr.progress_pct}%)</div>
                        </div>
                        <div class="ho-kr-actions">
                          <input type="number" step="any" class="input ho-kr-val" data-okr="${esc(o.id)}" data-kr="${esc(kr.id)}" value="${kr.current_value}" style="width:78px;height:28px;font-size:12px" />
                          <button type="button" class="btn btn-sm ho-kr-save" data-okr="${esc(o.id)}" data-kr="${esc(kr.id)}">更新</button>
                          <button type="button" class="btn btn-sm ho-kr-task" data-okr="${esc(o.id)}" data-kr="${esc(kr.id)}" title="转为待办任务">+任务</button>
                        </div>
                      </div>
                    `
                  )
                  .join("")}
              </div>
            `
          )
          .join("");

        okrsEl.querySelectorAll(".ho-okr-cb").forEach((cb) => {
          cb.onchange = () => {
            if (cb.checked) selectedOkrs.add(cb.dataset.id);
            else selectedOkrs.delete(cb.dataset.id);
            syncBatchCounts();
          };
        });

        okrsEl.querySelectorAll(".ho-edit-okr-btn").forEach((b) => {
          b.onclick = () => {
            const okr = state.okrs.find((x) => x.id === b.dataset.id);
            if (okr) openOkrModal(okr);
          };
        });

        okrsEl.querySelectorAll(".ho-del-okr-btn").forEach((b) => {
          b.onclick = async () => {
            const okr = state.okrs.find((x) => x.id === b.dataset.id);
            const ok = await uiCtx.confirmDialog({
              title: "删除 OKR",
              message: `确定删除 OKR「${okr?.title || ""}」吗？`,
              confirmText: "确认删除",
              dangerLevel: "medium",
            });
            if (!ok) return;
            try {
              await uiCtx.api.del(`okrs/${encodeURIComponent(b.dataset.id)}`);
              selectedOkrs.delete(b.dataset.id);
              await loadState();
              uiCtx.showToast("已删除 OKR", "success");
            } catch (err) {
              uiCtx.showToast(err.message || "删除失败", "error");
            }
          };
        });

        okrsEl.querySelectorAll(".ho-kr-save").forEach((b) => {
          b.onclick = async () => {
            const okr = state.okrs.find((x) => x.id === b.dataset.okr);
            if (!okr) return;
            const inp = okrsEl.querySelector(`.ho-kr-val[data-okr="${b.dataset.okr}"][data-kr="${b.dataset.kr}"]`);
            const val = Number(inp?.value);
            if (Number.isNaN(val)) {
              uiCtx.showToast("请输入有效数值", "error");
              return;
            }
            const nextKrs = okr.key_results.map((k) => (k.id === b.dataset.kr ? { ...k, current_value: val } : k));
            try {
              await uiCtx.api.patch(`okrs/${encodeURIComponent(okr.id)}`, { key_results: nextKrs });
              await loadState();
              uiCtx.showToast("KR 进度已更新", "success");
            } catch (err) {
              uiCtx.showToast(err.message || "更新失败", "error");
            }
          };
        });

        okrsEl.querySelectorAll(".ho-kr-task").forEach((b) => {
          b.onclick = async () => {
            try {
              await uiCtx.api.post(`okrs/${encodeURIComponent(b.dataset.okr)}/to-task`, { kr_id: b.dataset.kr, priority: "P2" });
              uiCtx.showToast("已创建对应待办任务", "success");
              await uiCtx.refreshLookups?.();
            } catch (err) {
              uiCtx.showToast(err.message || "创建任务失败", "error");
            }
          };
        });
      }

      syncBatchCounts();
    }

    async function loadState() {
      try {
        const qs = new URLSearchParams();
        const qVal = filterQEl.value.trim();
        const freqVal = filterFreqEl.value;
        if (qVal) qs.set("q", qVal);
        if (freqVal) qs.set("frequency", freqVal);
        const query = qs.toString() ? `?${qs.toString()}` : "";
        const res = await uiCtx.api.get(`state${query}`);
        state = res || state;
        renderAll();
      } catch (err) {
        uiCtx.showToast(err.message || "加载习惯与 OKR 失败", "error");
      }
    }

    container.querySelector("#ho-habit-select-all").onchange = (e) => {
      if (e.target.checked) state.habits.forEach((h) => selectedHabits.add(h.id));
      else selectedHabits.clear();
      renderAll();
    };

    container.querySelector("#ho-okr-select-all").onchange = (e) => {
      if (e.target.checked) state.okrs.forEach((o) => selectedOkrs.add(o.id));
      else selectedOkrs.clear();
      renderAll();
    };

    container.querySelector("#ho-habit-batch-checkin").onclick = async () => {
      if (!selectedHabits.size) {
        uiCtx.showToast("请先勾选要打卡的习惯", "error");
        return;
      }
      try {
        const res = await uiCtx.api.post("habits/batch", {
          ids: [...selectedHabits],
          action: "checkin",
          date: state.today || "",
          delta: 1,
        });
        uiCtx.showToast(`已完成 ${res.affected || 0} 项习惯打卡`, "success");
        await loadState();
      } catch (err) {
        uiCtx.showToast(err.message || "批量打卡失败", "error");
      }
    };

    container.querySelector("#ho-habit-batch-delete").onclick = async () => {
      if (!selectedHabits.size) {
        uiCtx.showToast("请先勾选要删除的习惯", "error");
        return;
      }
      const ok = await uiCtx.confirmDialog({
        title: "批量删除习惯",
        message: `确定删除选中的 ${selectedHabits.size} 个习惯及打卡记录吗？`,
        confirmText: "确认删除",
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        const res = await uiCtx.api.post("habits/batch", {
          ids: [...selectedHabits],
          action: "delete",
        });
        selectedHabits.clear();
        uiCtx.showToast(`已删除 ${res.affected || 0} 项习惯`, "success");
        await loadState();
      } catch (err) {
        uiCtx.showToast(err.message || "批量删除失败", "error");
      }
    };

    container.querySelector("#ho-okr-batch-delete").onclick = async () => {
      if (!selectedOkrs.size) {
        uiCtx.showToast("请先勾选要删除的 OKR", "error");
        return;
      }
      const ok = await uiCtx.confirmDialog({
        title: "批量删除 OKR",
        message: `确定删除选中的 ${selectedOkrs.size} 个 OKR 目标吗？`,
        confirmText: "确认删除",
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        const res = await uiCtx.api.post("okrs/batch", {
          ids: [...selectedOkrs],
          action: "delete",
        });
        selectedOkrs.clear();
        uiCtx.showToast(`已删除 ${res.affected || 0} 项 OKR`, "success");
        await loadState();
      } catch (err) {
        uiCtx.showToast(err.message || "批量删除失败", "error");
      }
    };

    filterQEl.oninput = () => loadState();
    filterFreqEl.onchange = () => loadState();
    container.querySelector("#ho-filter-reset").onclick = () => {
      filterQEl.value = "";
      filterFreqEl.value = "";
      loadState();
    };

    container.querySelector("#ho-add-habit-btn").onclick = () => openHabitModal(null);
    container.querySelector("#ho-add-okr-btn").onclick = () => openOkrModal(null);

    container.querySelector("#ho-export-btn").onclick = async () => {
      try {
        const res = await uiCtx.api.post("export-review", {
          target: state.default_review_target || "record",
          cycle: "",
        });
        uiCtx.showToast(`已生成《${res.title}》`, "success");
        await uiCtx.refreshLookups?.();
      } catch (err) {
        uiCtx.showToast(err.message || "导出失败", "error");
      }
    };

    await loadState();
  }

  async function renderWidget(bodyEl) {
    bodyEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">加载中…</div>`;
    try {
      const res = await uiCtx.api.get("state");
      const habits = (res?.habits || []).slice(0, 4);
      const okrs = (res?.okrs || []).slice(0, 2);
      bodyEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;margin-bottom:8px">
          <span class="badge">习惯 ${habits.length} · OKR ${okrs.length}</span>
          <a href="#/habit-okr" class="btn btn-sm btn-primary">打开面板</a>
        </div>
        ${habits
          .map(
            (h) => `
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:12px;padding:4px 0;border-bottom:1px dashed var(--color-border)">
                <span style="min-width:0;word-break:break-word">${h.done_today ? "✅" : "⬜"} ${esc(h.title)} (🔥${h.current_streak})</span>
                <button type="button" class="btn btn-sm ho-w-chk" data-id="${esc(h.id)}" data-delta="${h.done_today ? -1 : 1}">${h.done_today ? "撤" : "+1"}</button>
              </div>
            `
          )
          .join("")}
      `;
      bodyEl.querySelectorAll(".ho-w-chk").forEach((b) => {
        b.onclick = async () => {
          try {
            await uiCtx.api.post(`habits/${encodeURIComponent(b.dataset.id)}/checkin`, {
              date: res.today || "",
              delta: Number(b.dataset.delta || 1),
            });
            await renderWidget(bodyEl);
          } catch (err) {
            uiCtx.showToast(err.message || "打卡失败", "error");
          }
        };
      });
    } catch (err) {
      bodyEl.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
    }
  }

  uiCtx.registerRoute("habit-okr", { label: "习惯与OKR", icon: "🎯", render: renderPage });
  uiCtx.registerDashboardWidget({ id: "habit-okr-widget", title: "🎯 习惯打卡与 OKR", defaultHidden: true, render: renderWidget });
}
