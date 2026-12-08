export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  async function renderPage(container) {
    let state = { habits: [], okrs: [], heatmap_svg: "", today: "", default_cycle: "2026-Q4", default_review_target: "record" };

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🎯 习惯打卡与 OKR 追踪</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">每日/每周习惯连胜统计 · 12周热力图 · 季度 OKR 关键结果权重推进 · KR 一键转任务</div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="button" class="btn btn-sm" id="ho-export-btn">📝 生成复盘入库</button>
          <button type="button" class="btn btn-sm" id="ho-settings-btn">⚙️ 参数</button>
        </div>
      </div>

      <div class="ho-heatmap-wrap" id="ho-heatmap-box">加载热力图中…</div>

      <div class="ho-grid">
        <div class="card">
          <h3 class="card-title">
            <span>🔥 每日 / 每周习惯打卡</span>
            <button type="button" class="btn btn-primary btn-sm" id="ho-add-habit-btn">+ 新建习惯</button>
          </h3>
          <div id="ho-habits-list"><div style="font-size:13px;color:var(--color-text-muted)">加载中…</div></div>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>🏆 季度 OKR 目标树</span>
            <button type="button" class="btn btn-primary btn-sm" id="ho-add-okr-btn">+ 新建 OKR</button>
          </h3>
          <div id="ho-okrs-list"><div style="font-size:13px;color:var(--color-text-muted)">加载中…</div></div>
        </div>
      </div>
    `;

    container.querySelector("#ho-settings-btn").onclick = () => {
      window.location.hash = "#/settings";
    };

    function renderAll() {
      container.querySelector("#ho-heatmap-box").innerHTML = state.heatmap_svg || "";

      const habitsEl = container.querySelector("#ho-habits-list");
      if (!state.habits.length) {
        habitsEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">暂无习惯，点击右上角「+ 新建习惯」开始追踪</div>`;
      } else {
        habitsEl.innerHTML = state.habits
          .map(
            (h) => `
              <div class="ho-habit-card">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
                  <div>
                    <div style="font-weight:600;font-size:14px">${esc(h.title)}</div>
                    <div style="font-size:12px;color:var(--color-text-muted)">${esc(h.category)} · 连胜 <b>${h.current_streak}</b> 天 · 本周 ${h.week_days_done}/${h.target_per_week}</div>
                  </div>
                  <div style="display:flex;gap:6px">
                    <button type="button" class="btn btn-sm ${h.done_today ? "" : "btn-primary"} ho-checkin-btn" data-id="${esc(h.id)}" data-delta="${h.done_today ? -1 : 1}">
                      ${h.done_today ? "✅ 今日已打卡" : "☑️ 打卡 +1"}
                    </button>
                    <button type="button" class="btn btn-sm ho-del-habit-btn" data-id="${esc(h.id)}">删</button>
                  </div>
                </div>
              </div>
            `
          )
          .join("");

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
        habitsEl.querySelectorAll(".ho-del-habit-btn").forEach((b) => {
          b.onclick = async () => {
            try {
              await uiCtx.api.del(`habits/${encodeURIComponent(b.dataset.id)}`);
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
        okrsEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">暂无 OKR，点击右上角「+ 新建 OKR」拆解目标</div>`;
      } else {
        okrsEl.innerHTML = state.okrs
          .map(
            (o) => `
              <div class="ho-okr-card">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
                  <div>
                    <span class="badge">${esc(o.cycle)}</span>
                    <b style="margin-left:6px;font-size:14px">${esc(o.title)}</b>
                  </div>
                  <div style="display:flex;gap:6px;align-items:center">
                    <span style="font-weight:700;color:var(--color-primary)">${o.progress_pct}%</span>
                    <button type="button" class="btn btn-sm ho-del-okr-btn" data-id="${esc(o.id)}">删</button>
                  </div>
                </div>
                <div class="ho-progress-bar"><div class="ho-progress-fill" style="width:${Math.min(100, o.progress_pct)}%"></div></div>
                ${(o.key_results || [])
                  .map(
                    (kr) => `
                      <div class="ho-kr-row">
                        <div style="flex:1;min-width:140px">
                          <div><b>${esc(kr.title)}</b></div>
                          <div style="color:var(--color-text-muted)">${kr.current_value} / ${kr.target_value} ${esc(kr.unit)} (${kr.progress_pct}%)</div>
                        </div>
                        <div style="display:flex;gap:6px;align-items:center">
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

        okrsEl.querySelectorAll(".ho-del-okr-btn").forEach((b) => {
          b.onclick = async () => {
            try {
              await uiCtx.api.del(`okrs/${encodeURIComponent(b.dataset.id)}`);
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
            const val = Number(inp?.value || 0);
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
    }

    async function loadState() {
      const res = await uiCtx.api.get("state");
      state = res || state;
      renderAll();
    }

    container.querySelector("#ho-add-habit-btn").onclick = () => {
      uiCtx.openModal({
        title: "🎯 新建习惯",
        bodyHtml: `
          <div class="form-group">
            <label class="form-label">习惯名称 *</label>
            <input id="ho-h-title" class="input" placeholder="例如：每日阅读 30 分钟" />
          </div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
            <div class="form-group">
              <label class="form-label">频次规则</label>
              <select id="ho-h-freq" class="select">
                <option value="daily">每日打卡</option>
                <option value="workday">工作日 (周一至五)</option>
                <option value="weekly">按周目标</option>
              </select>
            </div>
            <div class="form-group">
              <label class="form-label">分类标签</label>
              <input id="ho-h-cat" class="input" value="个人提升" />
            </div>
          </div>
        `,
        footerHtml: `<button class="btn" id="ho-h-cancel">取消</button><button class="btn btn-primary" id="ho-h-save">保存</button>`,
        onMount: (box, close) => {
          box.querySelector("#ho-h-cancel").onclick = close;
          box.querySelector("#ho-h-save").onclick = async () => {
            const title = box.querySelector("#ho-h-title").value.trim();
            if (!title) return;
            await uiCtx.api.post("habits", {
              title,
              frequency: box.querySelector("#ho-h-freq").value,
              category: box.querySelector("#ho-h-cat").value.trim() || "个人提升",
            });
            close();
            await loadState();
          };
        },
      });
    };

    container.querySelector("#ho-add-okr-btn").onclick = () => {
      uiCtx.openModal({
        title: "🏆 新建 OKR 目标",
        bodyHtml: `
          <div style="display:grid;grid-template-columns:120px 1fr;gap:10px">
            <div class="form-group">
              <label class="form-label">周期</label>
              <input id="ho-o-cycle" class="input" value="${esc(state.default_cycle || "2026-Q4")}" />
            </div>
            <div class="form-group">
              <label class="form-label">Objective 目标 *</label>
              <input id="ho-o-title" class="input" placeholder="例如：构建高可靠自动化工作台" />
            </div>
          </div>
          <div class="form-group">
            <label class="form-label">Key Result 1 标题 *</label>
            <input id="ho-kr1-title" class="input" placeholder="例如：完成核心模块测试覆盖率达 95%" />
          </div>
          <div style="display:grid;grid-template-columns:1fr 1fr 90px;gap:8px">
            <div class="form-group">
              <label class="form-label">目标值</label>
              <input id="ho-kr1-target" type="number" class="input" value="100" />
            </div>
            <div class="form-group">
              <label class="form-label">当前值</label>
              <input id="ho-kr1-cur" type="number" class="input" value="0" />
            </div>
            <div class="form-group">
              <label class="form-label">单位</label>
              <input id="ho-kr1-unit" class="input" value="%" />
            </div>
          </div>
        `,
        footerHtml: `<button class="btn" id="ho-o-cancel">取消</button><button class="btn btn-primary" id="ho-o-save">创建</button>`,
        onMount: (box, close) => {
          box.querySelector("#ho-o-cancel").onclick = close;
          box.querySelector("#ho-o-save").onclick = async () => {
            const title = box.querySelector("#ho-o-title").value.trim();
            const krTitle = box.querySelector("#ho-kr1-title").value.trim();
            if (!title || !krTitle) return;
            await uiCtx.api.post("okrs", {
              cycle: box.querySelector("#ho-o-cycle").value.trim() || "2026-Q4",
              title,
              key_results: [
                {
                  title: krTitle,
                  start_value: 0,
                  target_value: Number(box.querySelector("#ho-kr1-target").value || 100),
                  current_value: Number(box.querySelector("#ho-kr1-cur").value || 0),
                  unit: box.querySelector("#ho-kr1-unit").value.trim() || "%",
                  weight: 1,
                },
              ],
            });
            close();
            await loadState();
          };
        },
      });
    };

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
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
          <span class="badge">习惯 ${habits.length} · OKR ${okrs.length}</span>
          <a href="#/habit-okr" class="btn btn-sm btn-primary">打开面板</a>
        </div>
        ${habits
          .map(
            (h) => `
              <div style="display:flex;justify-content:space-between;align-items:center;font-size:12px;padding:4px 0;border-bottom:1px dashed var(--color-border)">
                <span>${h.done_today ? "✅" : "⬜"} ${esc(h.title)} (🔥${h.current_streak})</span>
                <button type="button" class="btn btn-sm ho-w-chk" data-id="${esc(h.id)}" data-delta="${h.done_today ? -1 : 1}">${h.done_today ? "撤" : "+1"}</button>
              </div>
            `
          )
          .join("")}
      `;
      bodyEl.querySelectorAll(".ho-w-chk").forEach((b) => {
        b.onclick = async () => {
          await uiCtx.api.post(`habits/${encodeURIComponent(b.dataset.id)}/checkin`, {
            date: res.today || "",
            delta: Number(b.dataset.delta || 1),
          });
          await renderWidget(bodyEl);
        };
      });
    } catch (err) {
      bodyEl.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
    }
  }

  uiCtx.registerRoute("habit-okr", { label: "习惯与OKR", icon: "🎯", render: renderPage });
  uiCtx.registerDashboardWidget({ id: "habit-okr-widget", title: "🎯 习惯打卡与 OKR", defaultHidden: true, render: renderWidget });
}
