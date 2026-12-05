export function register(uiCtx) {
  const RECORD_TYPE_LABELS = {
    note: "笔记",
    log: "日志",
    snippet: "片段",
    meeting: "会议",
    idea: "想法",
    inbox: "Inbox",
  };
  const READING_LABELS = { unread: "未读", reading: "在读", read: "已读" };
  const KNOW_TYPE_LABELS = { memory: "长期记忆", article: "技术资料" };
  const SEV_LABELS = { low: "低", medium: "中", high: "高", critical: "严重" };
  const TASK_LABELS = { todo: "待办", doing: "进行中", done: "已完成", cancelled: "已取消" };

  function renderRadarSvg(axes) {
    if (!axes || !axes.length) {
      return `
        <div class="sr-empty">
          <div style="font-size:28px;margin-bottom:6px">🧭</div>
          <div style="font-weight:600;margin-bottom:4px">暂无技能标签维度</div>
          <div style="font-size:12px;color:var(--color-text-secondary)">为工作记录或知识文档添加 #标签 后，这里会自动绘制能力雷达图</div>
        </div>
      `;
    }

    const cx = 210;
    const cy = 165;
    const maxR = 104;
    const n = axes.length;
    const rings = [20, 40, 60, 80, 100];

    if (n < 3) {
      // Graceful fallback for 1-2 dimensions using concentric rings + radial spokes
      const angles = n === 1 ? [-Math.PI / 2] : [-Math.PI, 0];
      const circles = rings
        .map((pct) => `<circle cx="${cx}" cy="${cy}" r="${((maxR * pct) / 100).toFixed(1)}" class="sr-grid-ring" />`)
        .join("");
      const spokes = axes
        .map((ax, i) => {
          const ang = angles[i];
          const x2 = cx + maxR * Math.cos(ang);
          const y2 = cy + maxR * Math.sin(ang);
          const vr = (maxR * Math.max(8, ax.score)) / 100;
          const vx = cx + vr * Math.cos(ang);
          const vy = cy + vr * Math.sin(ang);
          const lx = cx + (maxR + 22) * Math.cos(ang);
          const ly = cy + (maxR + 22) * Math.sin(ang);
          return `
            <line x1="${cx}" y1="${cy}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" class="sr-spoke" />
            <line x1="${cx}" y1="${cy}" x2="${vx.toFixed(1)}" y2="${vy.toFixed(1)}" class="sr-poly-stroke" stroke-width="4" />
            <circle cx="${vx.toFixed(1)}" cy="${vy.toFixed(1)}" r="4.5" class="sr-vertex" />
            <text x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="middle" dominant-baseline="middle" class="sr-axis-label">
              ${uiCtx.escapeHtml(ax.name)} (${Number(ax.score)}%)
            </text>
          `;
        })
        .join("");
      return `<svg viewBox="0 0 420 330" class="sr-radar-svg" role="img" aria-label="能力分布雷达图">${circles}${spokes}</svg>`;
    }

    const angleAt = (idx) => -Math.PI / 2 + (idx * 2 * Math.PI) / n;

    const ringPolygons = rings
      .map((pct) => {
        const r = (maxR * pct) / 100;
        const pts = axes
          .map((_, i) => {
            const a = angleAt(i);
            return `${(cx + r * Math.cos(a)).toFixed(1)},${(cy + r * Math.sin(a)).toFixed(1)}`;
          })
          .join(" ");
        return `<polygon points="${pts}" class="sr-grid-ring" />`;
      })
      .join("");

    const ringTicks = [40, 80, 100]
      .map((pct) => {
        const y = cy - (maxR * pct) / 100;
        return `<text x="${cx + 4}" y="${(y - 2).toFixed(1)}" class="sr-ring-tick">${pct}%</text>`;
      })
      .join("");

    const spokes = axes
      .map((_, i) => {
        const a = angleAt(i);
        const x = cx + maxR * Math.cos(a);
        const y = cy + maxR * Math.sin(a);
        return `<line x1="${cx}" y1="${cy}" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}" class="sr-spoke" />`;
      })
      .join("");

    const valuePts = axes
      .map((ax, i) => {
        const a = angleAt(i);
        const r = (maxR * Math.max(6, Math.min(100, Number(ax.score) || 0))) / 100;
        return `${(cx + r * Math.cos(a)).toFixed(1)},${(cy + r * Math.sin(a)).toFixed(1)}`;
      })
      .join(" ");

    const vertices = axes
      .map((ax, i) => {
        const a = angleAt(i);
        const r = (maxR * Math.max(6, Math.min(100, Number(ax.score) || 0))) / 100;
        const vx = cx + r * Math.cos(a);
        const vy = cy + r * Math.sin(a);
        return `
          <circle cx="${vx.toFixed(1)}" cy="${vy.toFixed(1)}" r="4" class="sr-vertex">
            <title>${uiCtx.escapeHtml(ax.name)}: ${Number(ax.score)}% (提及 ${Number(ax.raw_count)} 次)</title>
          </circle>
        `;
      })
      .join("");

    const labels = axes
      .map((ax, i) => {
        const a = angleAt(i);
        const cosA = Math.cos(a);
        const sinA = Math.sin(a);
        const lx = cx + (maxR + 20) * cosA;
        const ly = cy + (maxR + 20) * sinA;
        let anchor = "middle";
        if (cosA > 0.25) anchor = "start";
        else if (cosA < -0.25) anchor = "end";
        const dy = sinA > 0.5 ? "0.7em" : sinA < -0.5 ? "-0.2em" : "0.35em";
        return `
          <text x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" dy="${dy}" text-anchor="${anchor}" class="sr-axis-label">
            ${uiCtx.escapeHtml(ax.name)}
            <tspan class="sr-axis-score"> ${Number(ax.score)}%</tspan>
          </text>
        `;
      })
      .join("");

    return `
      <svg viewBox="0 0 420 330" class="sr-radar-svg" role="img" aria-label="个人能力分布雷达图">
        ${ringPolygons}
        ${spokes}
        ${ringTicks}
        <polygon points="${valuePts}" class="sr-radar-area" />
        ${vertices}
        ${labels}
      </svg>
    `;
  }

  function renderMonthlyBars(trend) {
    if (!trend || !trend.length) {
      return `<div class="sr-empty"><div style="font-size:13px;color:var(--color-text-secondary)">暂无月度趋势数据</div></div>`;
    }
    const totals = trend.map(
      (m) => (m.records || 0) + (m.knowledge || 0) + (m.problems || 0) + (m.tasks_done || 0)
    );
    const maxTotal = Math.max(1, ...totals);

    return `
      <div class="sr-legend">
        <span><i class="sr-dot sr-c-rec"></i>工作记录</span>
        <span><i class="sr-dot sr-c-know"></i>知识文档</span>
        <span><i class="sr-dot sr-c-prob"></i>问题排查</span>
        <span><i class="sr-dot sr-c-task"></i>完成任务</span>
      </div>
      <div class="sr-bars-wrap">
        ${trend
          .map((m, i) => {
            const tot = totals[i];
            const barH = tot > 0 ? Math.max(8, Math.round((tot / maxTotal) * 140)) : 0;
            const seg = (val) => (tot > 0 && val > 0 ? ((val / tot) * 100).toFixed(2) : "0");
            return `
              <div class="sr-bar-col" title="${uiCtx.escapeHtml(m.month)}：记录 ${m.records} / 知识 ${m.knowledge} / 问题 ${m.problems} / 完成任务 ${m.tasks_done}">
                <div class="sr-bar-total">${tot}</div>
                <div class="sr-bar-track">
                  <div class="sr-bar-stack" style="height:${barH}px">
                    ${m.tasks_done ? `<div class="sr-seg sr-c-task" style="height:${seg(m.tasks_done)}%"></div>` : ""}
                    ${m.problems ? `<div class="sr-seg sr-c-prob" style="height:${seg(m.problems)}%"></div>` : ""}
                    ${m.knowledge ? `<div class="sr-seg sr-c-know" style="height:${seg(m.knowledge)}%"></div>` : ""}
                    ${m.records ? `<div class="sr-seg sr-c-rec" style="height:${seg(m.records)}%"></div>` : ""}
                  </div>
                </div>
                <div class="sr-bar-label">${uiCtx.escapeHtml(m.month.slice(2))}</div>
              </div>
            `;
          })
          .join("")}
      </div>
    `;
  }

  function renderDistBars(entries, labelMap, toneClass = "sr-c-rec") {
    const items = Object.entries(entries || {});
    const maxVal = Math.max(1, ...items.map(([, v]) => Number(v) || 0));
    return `
      <div class="sr-dist-list">
        ${items
          .map(([k, v]) => {
            const count = Number(v) || 0;
            const pct = count > 0 ? Math.max(4, Math.round((count / maxVal) * 100)) : 0;
            return `
              <div class="sr-dist-row">
                <span class="sr-dist-name">${uiCtx.escapeHtml(labelMap[k] || k)}</span>
                <div class="sr-dist-track"><div class="sr-dist-fill ${toneClass}" style="width:${pct}%"></div></div>
                <span class="sr-dist-val">${count}</span>
              </div>
            `;
          })
          .join("")}
      </div>
    `;
  }

  async function renderSkillRadar(container) {
    const cfg = uiCtx.plugin?.config || {};
    let days = String(cfg.default_days || "90");
    if (!["30", "90", "180", "365"].includes(days)) days = "90";

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">📈 个人能力分布雷达</h1>
          <div class="sr-subtitle">跨工作记录、知识文档、问题排查与任务项目聚合个人技能维度与产出趋势</div>
        </div>
        <div class="sr-header-actions">
          <select id="sr-days-select" class="select" style="width:130px">
            <option value="30" ${days === "30" ? "selected" : ""}>最近 30 天</option>
            <option value="90" ${days === "90" ? "selected" : ""}>最近 90 天</option>
            <option value="180" ${days === "180" ? "selected" : ""}>最近 180 天</option>
            <option value="365" ${days === "365" ? "selected" : ""}>最近 365 天</option>
          </select>
          <button class="btn btn-sm" id="sr-refresh-btn">🔄 刷新</button>
          <button class="btn btn-primary btn-sm" id="sr-export-btn">💾 导出能力快照到知识库</button>
        </div>
      </div>

      <div id="sr-body">
        <div class="card sr-empty">正在聚合跨模块能力数据…</div>
      </div>
    `;

    const daysSel = container.querySelector("#sr-days-select");
    const refreshBtn = container.querySelector("#sr-refresh-btn");
    const exportBtn = container.querySelector("#sr-export-btn");
    const bodyEl = container.querySelector("#sr-body");

    async function loadOverview() {
      days = daysSel.value || "90";
      refreshBtn.disabled = true;
      try {
        const data = await uiCtx.api.get(`overview?days=${encodeURIComponent(days)}`);
        const totals = data.totals || {};
        const comp = data.composition || {};
        const axes = data.radar_axes || [];
        const projs = data.project_distribution || [];

        bodyEl.innerHTML = `
          <div class="sr-period-note">
            统计区间：<strong>${uiCtx.escapeHtml(data.start_date)}</strong> ~ <strong>${uiCtx.escapeHtml(data.end_date)}</strong>（共 ${Number(data.days)} 天）
          </div>

          <div class="grid-4" style="margin-bottom:16px">
            <div class="stat-card">
              <div class="stat-label">工作记录</div>
              <div class="stat-value">${Number(totals.records || 0)}</div>
            </div>
            <div class="stat-card">
              <div class="stat-label">知识沉淀</div>
              <div class="stat-value">${Number(totals.knowledge || 0)}</div>
            </div>
            <div class="stat-card">
              <div class="stat-label">问题排查</div>
              <div class="stat-value">${Number(totals.problems || 0)}</div>
            </div>
            <div class="stat-card">
              <div class="stat-label">已完成任务</div>
              <div class="stat-value">${Number(totals.tasks_done || 0)}</div>
            </div>
          </div>

          <div class="grid-2 sr-main-grid">
            <div class="card">
              <h3 class="card-title">
                <span>🎯 技能标签能力雷达</span>
                <span class="badge">${axes.length} 个维度</span>
              </h3>
              ${renderRadarSvg(axes)}
              ${
                axes.length
                  ? `<div class="sr-axes-list">
                      ${axes
                        .map(
                          (ax) => `
                        <div class="sr-axis-chip">
                          <span class="sr-axis-chip-name">#${uiCtx.escapeHtml(ax.name)}</span>
                          <span class="sr-axis-chip-meta">记录 ${Number(ax.record_count)} · 知识 ${Number(ax.knowledge_count)}</span>
                        </div>
                      `
                        )
                        .join("")}
                    </div>`
                  : ""
              }
            </div>

            <div class="card">
              <h3 class="card-title">
                <span>📊 月度产出趋势</span>
                <span class="badge">${(data.monthly_trend || []).length} 个月</span>
              </h3>
              ${renderMonthlyBars(data.monthly_trend || [])}
            </div>
          </div>

          <div class="grid-2" style="margin-top:16px">
            <div class="card">
              <h3 class="card-title">📝 记录与知识结构</h3>
              <div class="sr-sub-section">
                <div class="sr-sub-label">记录类型分布</div>
                ${renderDistBars(comp.records_by_type, RECORD_TYPE_LABELS, "sr-c-rec")}
              </div>
              <div class="sr-sub-section">
                <div class="sr-sub-label">知识文档阅读状态</div>
                ${renderDistBars(comp.knowledge_by_reading_status, READING_LABELS, "sr-c-know")}
              </div>
              <div class="sr-sub-section">
                <div class="sr-sub-label">知识文档类型</div>
                ${renderDistBars(comp.knowledge_by_type, KNOW_TYPE_LABELS, "sr-c-know")}
              </div>
            </div>

            <div class="card">
              <h3 class="card-title">🛠 任务、问题与项目分布</h3>
              <div class="sr-sub-section">
                <div class="sr-sub-label">任务状态分布</div>
                ${renderDistBars(comp.tasks_by_status, TASK_LABELS, "sr-c-task")}
              </div>
              <div class="sr-sub-section">
                <div class="sr-sub-label">问题严重程度</div>
                ${renderDistBars(comp.problems_by_severity, SEV_LABELS, "sr-c-prob")}
              </div>
              <div class="sr-sub-section">
                <div class="sr-sub-label">项目投入分布</div>
                ${
                  projs.length
                    ? `<div class="sr-proj-list">
                        ${projs
                          .map(
                            (p) => `
                          <a class="sr-proj-row" href="#/projects/${uiCtx.escapeHtml(p.project_id)}">
                            <span class="sr-proj-name">${uiCtx.escapeHtml(p.project_name)}</span>
                            <span class="sr-proj-nums">
                              记录 ${Number(p.records)} · 任务 ${Number(p.tasks)} · 问题 ${Number(p.problems)} · 知识 ${Number(p.knowledge)}
                            </span>
                          </a>
                        `
                          )
                          .join("")}
                      </div>`
                    : `<div style="font-size:12px;color:var(--color-text-muted)">当前窗口内暂无关联项目数据</div>`
                }
              </div>
            </div>
          </div>
        `;
      } catch (err) {
        bodyEl.innerHTML = `<div class="card sr-empty"><div style="color:var(--color-danger)">${uiCtx.escapeHtml(err.message || "加载失败")}</div></div>`;
        uiCtx.showToast(err.message || "加载能力雷达失败", "error");
      } finally {
        if (refreshBtn.isConnected) refreshBtn.disabled = false;
      }
    }

    daysSel.onchange = loadOverview;
    refreshBtn.onclick = loadOverview;

    exportBtn.onclick = async () => {
      exportBtn.disabled = true;
      exportBtn.textContent = "导出中…";
      try {
        const res = await uiCtx.api.post("export-snapshot", { days: Number(daysSel.value) || 90 });
        uiCtx.showToast("能力快照已保存到知识库（长期记忆）", "success");
        if (typeof uiCtx.refreshLookups === "function") {
          await uiCtx.refreshLookups();
        }
        if (res?.article?.id) {
          const noteEl = bodyEl.querySelector(".sr-period-note");
          if (noteEl) {
            noteEl.innerHTML += ` · <a href="#/knowledge/${uiCtx.escapeHtml(res.article.id)}">查看刚导出的知识快照 →</a>`;
          }
        }
      } catch (err) {
        uiCtx.showToast(err.message || "导出能力快照失败", "error");
      } finally {
        if (exportBtn.isConnected) {
          exportBtn.disabled = false;
          exportBtn.textContent = "💾 导出能力快照到知识库";
        }
      }
    };

    await loadOverview();
  }

  uiCtx.registerRoute("skill-radar-aggregator", {
    label: "能力雷达",
    icon: "📈",
    render: renderSkillRadar,
  });

  uiCtx.registerDashboardWidget({
    id: "skill-radar-summary",
    title: "📈 个人能力雷达",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">加载中…</div>`;
      try {
        const res = await uiCtx.api.get("overview?days=90");
        const axes = (res.radar_axes || []).slice(0, 4);
        const axesHtml = axes.length
          ? axes
              .map(
                (a) => `<span class="badge badge-primary">${uiCtx.escapeHtml(a.label || a.name || "")} ${Math.round(a.score || 0)}</span>`
              )
              .join(" ")
          : `<span style="font-size:12px;color:var(--color-text-muted)">暂无足够数据生成维度分值</span>`;
        el.innerHTML = `
          <div style="font-size:12px;color:var(--color-text-muted);margin-bottom:8px">近 ${res.days || 90} 天热点技能维度：</div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px">${axesHtml}</div>
          <a href="#/skill-radar-aggregator" class="btn btn-sm btn-primary">查看成长画像 →</a>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      }
    },
  });
}
