export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  async function downloadWithAuth(url, filename) {
    const token = localStorage.getItem("worklog_access_token") || "";
    const resp = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
    if (!resp.ok) throw new Error(`下载失败 (${resp.status})`);
    const blob = await resp.blob();
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objUrl;
    a.download = filename || "ledger.xlsx";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objUrl), 5000);
  }

  async function renderPage(container) {
    let summary = { currency: "CNY", default_hourly_rate: 300, expense_total: 0, billable_total: 0, hours_total: 0, expenses: [], billables: [], chart_svg: "" };

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">💰 工时账单与报销台账</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">差旅发票台账 · 番茄钟专注工时导入 · 分类统计 SVG · 双 Sheet XLSX/CSV 账单导出</div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="button" class="btn btn-sm" id="el-exp-xlsx">⬇️ 导出 XLSX</button>
          <button type="button" class="btn btn-sm" id="el-save-vault">💾 汇总入库</button>
          <button type="button" class="btn btn-sm" id="el-settings-btn">⚙️ 参数</button>
        </div>
      </div>

      <div class="el-stats" id="el-stats"></div>
      <div class="el-chart-box" id="el-chart-box"></div>

      <div class="el-grid">
        <div class="card">
          <h3 class="card-title">
            <span>🧾 费用报销明细</span>
            <button type="button" class="btn btn-primary btn-sm" id="el-add-exp-btn">+ 记一笔费用</button>
          </h3>
          <div id="el-exp-list"></div>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>⏱️ 可计费工时</span>
            <div style="display:flex;gap:6px">
              <button type="button" class="btn btn-sm" id="el-import-focus-btn">🍅 导入番茄钟</button>
              <button type="button" class="btn btn-primary btn-sm" id="el-add-bill-btn">+ 记一笔工时</button>
            </div>
          </h3>
          <div id="el-bill-list"></div>
        </div>
      </div>
    `;

    container.querySelector("#el-settings-btn").onclick = () => {
      window.location.hash = "#/settings";
    };

    function renderAll() {
      container.querySelector("#el-stats").innerHTML = `
        <div class="el-stat-card"><div style="font-size:12px;color:var(--color-text-muted)">报销总额</div><div class="el-stat-val">${summary.expense_total.toFixed(2)} ${esc(summary.currency)}</div></div>
        <div class="el-stat-card"><div style="font-size:12px;color:var(--color-text-muted)">计费工时合计</div><div class="el-stat-val">${summary.hours_total} h</div></div>
        <div class="el-stat-card"><div style="font-size:12px;color:var(--color-text-muted)">工时应收总额</div><div class="el-stat-val">${summary.billable_total.toFixed(2)} ${esc(summary.currency)}</div></div>
      `;
      container.querySelector("#el-chart-box").innerHTML = summary.chart_svg || "";

      const expEl = container.querySelector("#el-exp-list");
      expEl.innerHTML = summary.expenses.length
        ? summary.expenses
            .map(
              (x) => `
                <div class="el-row-card">
                  <div>
                    <div style="font-weight:600;font-size:13px">${esc(x.title)} · <b>${x.amount} ${esc(x.currency)}</b></div>
                    <div style="font-size:12px;color:var(--color-text-muted)">${esc(x.expense_date)} · ${esc(x.category)} · ${esc(x.status)}</div>
                  </div>
                  <div style="display:flex;gap:6px">
                    <select class="select el-exp-st" data-id="${esc(x.id)}" style="width:92px;height:28px;font-size:12px">
                      <option value="pending" ${x.status === "pending" ? "selected" : ""}>待提交</option>
                      <option value="submitted" ${x.status === "submitted" ? "selected" : ""}>审核中</option>
                      <option value="reimbursed" ${x.status === "reimbursed" ? "selected" : ""}>已报销</option>
                    </select>
                    <button type="button" class="btn btn-sm el-del-exp" data-id="${esc(x.id)}">删</button>
                  </div>
                </div>
              `
            )
            .join("")
        : `<div style="font-size:13px;color:var(--color-text-muted)">暂无报销费用</div>`;

      expEl.querySelectorAll(".el-exp-st").forEach((sel) => {
        sel.onchange = async () => {
          await uiCtx.api.patch(`expenses/${encodeURIComponent(sel.dataset.id)}`, { status: sel.value });
          await loadSummary();
        };
      });
      expEl.querySelectorAll(".el-del-exp").forEach((b) => {
        b.onclick = async () => {
          await uiCtx.api.del(`expenses/${encodeURIComponent(b.dataset.id)}`);
          await loadSummary();
        };
      });

      const billEl = container.querySelector("#el-bill-list");
      billEl.innerHTML = summary.billables.length
        ? summary.billables
            .map(
              (b) => `
                <div class="el-row-card">
                  <div>
                    <div style="font-weight:600;font-size:13px">${esc(b.title)} · <b>${b.amount} ${esc(b.currency)}</b></div>
                    <div style="font-size:12px;color:var(--color-text-muted)">${esc(b.work_date)} · ${b.hours}h × ${b.hourly_rate} · ${esc(b.client_or_project)}</div>
                  </div>
                  <div style="display:flex;gap:6px">
                    <select class="select el-bill-st" data-id="${esc(b.id)}" style="width:92px;height:28px;font-size:12px">
                      <option value="unbilled" ${b.status === "unbilled" ? "selected" : ""}>未开票</option>
                      <option value="billed" ${b.status === "billed" ? "selected" : ""}>已对账</option>
                      <option value="paid" ${b.status === "paid" ? "selected" : ""}>已结清</option>
                    </select>
                    <button type="button" class="btn btn-sm el-del-bill" data-id="${esc(b.id)}">删</button>
                  </div>
                </div>
              `
            )
            .join("")
        : `<div style="font-size:13px;color:var(--color-text-muted)">暂无计费工时，可手动添加或点击「🍅 导入番茄钟」</div>`;

      billEl.querySelectorAll(".el-bill-st").forEach((sel) => {
        sel.onchange = async () => {
          await uiCtx.api.patch(`billables/${encodeURIComponent(sel.dataset.id)}`, { status: sel.value });
          await loadSummary();
        };
      });
      billEl.querySelectorAll(".el-del-bill").forEach((b) => {
        b.onclick = async () => {
          await uiCtx.api.del(`billables/${encodeURIComponent(b.dataset.id)}`);
          await loadSummary();
        };
      });
    }

    async function loadSummary() {
      summary = (await uiCtx.api.get("summary")) || summary;
      renderAll();
    }

    container.querySelector("#el-add-exp-btn").onclick = () => {
      uiCtx.openModal({
        title: "🧾 新增报销费用",
        bodyHtml: `
          <div class="form-group"><label class="form-label">费用事由 *</label><input id="el-f-title" class="input" placeholder="例如：上海出差高铁票" /></div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
            <div class="form-group"><label class="form-label">金额 *</label><input id="el-f-amt" type="number" step="0.01" class="input" /></div>
            <div class="form-group">
              <label class="form-label">分类</label>
              <select id="el-f-cat" class="select">
                <option value="交通">交通</option>
                <option value="住宿">住宿</option>
                <option value="餐饮">餐饮</option>
                <option value="软件订阅">软件订阅</option>
                <option value="办公耗材">办公耗材</option>
              </select>
            </div>
          </div>
          <div class="form-group"><label class="form-label">备注</label><input id="el-f-note" class="input" /></div>
        `,
        footerHtml: `<button class="btn" id="el-f-cancel">取消</button><button class="btn btn-primary" id="el-f-save">保存</button>`,
        onMount: (box, close) => {
          box.querySelector("#el-f-cancel").onclick = close;
          box.querySelector("#el-f-save").onclick = async () => {
            const title = box.querySelector("#el-f-title").value.trim();
            const amount = Number(box.querySelector("#el-f-amt").value || 0);
            if (!title || amount <= 0) return;
            await uiCtx.api.post("expenses", {
              title,
              amount,
              category: box.querySelector("#el-f-cat").value,
              note: box.querySelector("#el-f-note").value.trim(),
            });
            close();
            await loadSummary();
          };
        },
      });
    };

    container.querySelector("#el-add-bill-btn").onclick = () => {
      uiCtx.openModal({
        title: "⏱️ 登记计费工时",
        bodyHtml: `
          <div class="form-group"><label class="form-label">工作内容 *</label><input id="el-b-title" class="input" placeholder="例如：核心网关性能优化咨询" /></div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
            <div class="form-group"><label class="form-label">工时 (小时) *</label><input id="el-b-hrs" type="number" step="0.25" class="input" value="2" /></div>
            <div class="form-group"><label class="form-label">费率 (小时)</label><input id="el-b-rate" type="number" step="1" class="input" value="${summary.default_hourly_rate || 300}" /></div>
          </div>
          <div class="form-group"><label class="form-label">客户 / 项目</label><input id="el-b-client" class="input" value="外部咨询" /></div>
        `,
        footerHtml: `<button class="btn" id="el-b-cancel">取消</button><button class="btn btn-primary" id="el-b-save">保存</button>`,
        onMount: (box, close) => {
          box.querySelector("#el-b-cancel").onclick = close;
          box.querySelector("#el-b-save").onclick = async () => {
            const title = box.querySelector("#el-b-title").value.trim();
            const hours = Number(box.querySelector("#el-b-hrs").value || 0);
            if (!title || hours <= 0) return;
            await uiCtx.api.post("billables", {
              title,
              hours,
              hourly_rate: Number(box.querySelector("#el-b-rate").value || 300),
              client_or_project: box.querySelector("#el-b-client").value.trim(),
            });
            close();
            await loadSummary();
          };
        },
      });
    };

    container.querySelector("#el-import-focus-btn").onclick = async () => {
      const res = await uiCtx.api.post("billables/import-focus", {});
      uiCtx.showToast(`已导入 ${res.imported || 0} 条专注工时`, "success");
      await loadSummary();
    };

    container.querySelector("#el-exp-xlsx").onclick = async () => {
      const res = await uiCtx.api.post("export", { format: "xlsx" });
      await downloadWithAuth(res.download_url, res.filename || "ledger.xlsx");
    };

    container.querySelector("#el-save-vault").onclick = async () => {
      const res = await uiCtx.api.post("save-to-vault", { target: "record" });
      uiCtx.showToast(`已归档《${res.title}》`, "success");
      await uiCtx.refreshLookups?.();
    };

    await loadSummary();
  }

  async function renderWidget(bodyEl) {
    bodyEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">加载中…</div>`;
    try {
      const s = await uiCtx.api.get("summary");
      bodyEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
          <span class="badge">报销 ${Number(s.expense_total || 0).toFixed(0)} · 工时 ${Number(s.hours_total || 0)}h</span>
          <a href="#/expense-ledger" class="btn btn-sm btn-primary">打开台账</a>
        </div>
        <div style="font-size:12px;color:var(--color-text-muted)">应收工时金额：<b>${Number(s.billable_total || 0).toFixed(2)} ${esc(s.currency)}</b></div>
      `;
    } catch (err) {
      bodyEl.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
    }
  }

  uiCtx.registerRoute("expense-ledger", { label: "报销工时", icon: "💰", render: renderPage });
  uiCtx.registerDashboardWidget({ id: "expense-ledger-widget", title: "💰 工时账单与报销", defaultHidden: true, render: renderWidget });
}
