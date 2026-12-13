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
    const selExpIds = new Set();
    const selBillIds = new Set();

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
          <div class="el-filter-bar">
            <input id="el-exp-q" type="search" class="input" placeholder="搜索报销事由/备注…" />
            <select id="el-exp-cat-filter" class="select select-sm">
              <option value="">全部分类</option>
              <option value="交通">交通</option>
              <option value="住宿">住宿</option>
              <option value="餐饮">餐饮</option>
              <option value="软件订阅">软件订阅</option>
              <option value="办公耗材">办公耗材</option>
            </select>
            <select id="el-exp-st-filter" class="select select-sm">
              <option value="">全部状态</option>
              <option value="pending">待提交</option>
              <option value="submitted">审核中</option>
              <option value="reimbursed">已报销</option>
            </select>
          </div>
          <div class="el-batch-bar">
            <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
              <input type="checkbox" id="el-exp-sel-all" /> 全选 (<span id="el-exp-sel-cnt">0</span>)
            </label>
            <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
              <button type="button" class="btn btn-sm" id="el-exp-batch-reimb" disabled>标记已报销</button>
              <button type="button" class="btn btn-sm btn-danger" id="el-exp-batch-del" disabled>🗑️ 批量删除</button>
            </div>
          </div>
          <div id="el-exp-list"></div>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>⏱️ 可计费工时</span>
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              <button type="button" class="btn btn-sm" id="el-import-focus-btn">🍅 导入番茄钟</button>
              <button type="button" class="btn btn-primary btn-sm" id="el-add-bill-btn">+ 记一笔工时</button>
            </div>
          </h3>
          <div class="el-filter-bar">
            <input id="el-bill-q" type="search" class="input" placeholder="搜索工时内容/客户项目…" />
            <select id="el-bill-st-filter" class="select select-sm">
              <option value="">全部状态</option>
              <option value="unbilled">未开票</option>
              <option value="billed">已对账</option>
              <option value="paid">已结清</option>
            </select>
          </div>
          <div class="el-batch-bar">
            <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
              <input type="checkbox" id="el-bill-sel-all" /> 全选 (<span id="el-bill-sel-cnt">0</span>)
            </label>
            <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
              <button type="button" class="btn btn-sm" id="el-bill-batch-paid" disabled>标记已结清</button>
              <button type="button" class="btn btn-sm btn-danger" id="el-bill-batch-del" disabled>🗑️ 批量删除</button>
            </div>
          </div>
          <div id="el-bill-list"></div>
        </div>
      </div>
    `;

    const expQEl = container.querySelector("#el-exp-q");
    const expCatEl = container.querySelector("#el-exp-cat-filter");
    const expStEl = container.querySelector("#el-exp-st-filter");
    const expSelAllEl = container.querySelector("#el-exp-sel-all");
    const expSelCntEl = container.querySelector("#el-exp-sel-cnt");
    const expBatchReimbBtn = container.querySelector("#el-exp-batch-reimb");
    const expBatchDelBtn = container.querySelector("#el-exp-batch-del");

    const billQEl = container.querySelector("#el-bill-q");
    const billStEl = container.querySelector("#el-bill-st-filter");
    const billSelAllEl = container.querySelector("#el-bill-sel-all");
    const billSelCntEl = container.querySelector("#el-bill-sel-cnt");
    const billBatchPaidBtn = container.querySelector("#el-bill-batch-paid");
    const billBatchDelBtn = container.querySelector("#el-bill-batch-del");

    container.querySelector("#el-settings-btn").onclick = () => {
      window.location.hash = "#/settings?plugin=expense-ledger";
    };

    function syncBatchBars() {
      const expIds = (summary.expenses || []).map((x) => x.id);
      const expCheckedVis = expIds.filter((id) => selExpIds.has(id)).length;
      expSelCntEl.textContent = String(selExpIds.size);
      expBatchReimbBtn.disabled = selExpIds.size === 0;
      expBatchDelBtn.disabled = selExpIds.size === 0;
      expSelAllEl.checked = expIds.length > 0 && expCheckedVis === expIds.length;
      expSelAllEl.indeterminate = expCheckedVis > 0 && expCheckedVis < expIds.length;

      const billIds = (summary.billables || []).map((b) => b.id);
      const billCheckedVis = billIds.filter((id) => selBillIds.has(id)).length;
      billSelCntEl.textContent = String(selBillIds.size);
      billBatchPaidBtn.disabled = selBillIds.size === 0;
      billBatchDelBtn.disabled = selBillIds.size === 0;
      billSelAllEl.checked = billIds.length > 0 && billCheckedVis === billIds.length;
      billSelAllEl.indeterminate = billCheckedVis > 0 && billCheckedVis < billIds.length;
    }

    function openExpenseModal(existing) {
      const isEdit = Boolean(existing);
      const init = existing || { title: "", amount: "", category: "交通", expense_date: "", note: "", status: "pending" };
      uiCtx.openModal({
        title: isEdit ? `✏️ 编辑报销：${init.title}` : "🧾 新增报销费用",
        bodyHtml: `
          <div class="form-group"><label class="form-label">费用事由 *</label><input id="el-f-title" class="input" value="${esc(init.title)}" placeholder="例如：上海出差高铁票" /></div>
          <div class="el-form-grid-2">
            <div class="form-group"><label class="form-label">金额 *</label><input id="el-f-amt" type="number" step="0.01" class="input" value="${esc(String(init.amount || ""))}" /></div>
            <div class="form-group">
              <label class="form-label">分类</label>
              <select id="el-f-cat" class="select">
                ${["交通", "住宿", "餐饮", "软件订阅", "办公耗材", "其他"]
                  .map((c) => `<option value="${esc(c)}" ${init.category === c ? "selected" : ""}>${esc(c)}</option>`)
                  .join("")}
              </select>
            </div>
          </div>
          <div class="el-form-grid-2">
            <div class="form-group"><label class="form-label">日期</label><input id="el-f-date" type="date" class="input" value="${esc(init.expense_date || "")}" /></div>
            <div class="form-group"><label class="form-label">备注</label><input id="el-f-note" class="input" value="${esc(init.note || "")}" /></div>
          </div>
        `,
        footerHtml: `<button type="button" class="btn" id="el-f-cancel">取消</button><button type="button" class="btn btn-primary" id="el-f-save">${isEdit ? "保存修改" : "保存"}</button>`,
        onMount: (box, close) => {
          box.querySelector("#el-f-cancel").onclick = close;
          const saveBtn = box.querySelector("#el-f-save");
          saveBtn.onclick = async () => {
            const title = box.querySelector("#el-f-title").value.trim();
            const amount = Number(box.querySelector("#el-f-amt").value || 0);
            if (!title || amount <= 0) {
              uiCtx.showToast("请填写费用事由与大于 0 的金额", "warning");
              return;
            }
            const payload = {
              title,
              amount,
              category: box.querySelector("#el-f-cat").value,
              expense_date: box.querySelector("#el-f-date").value || "",
              note: box.querySelector("#el-f-note").value.trim(),
            };
            saveBtn.disabled = true;
            try {
              if (isEdit) {
                await uiCtx.api.patch(`expenses/${encodeURIComponent(existing.id)}`, payload);
                uiCtx.showToast("报销明细已更新", "success");
              } else {
                await uiCtx.api.post("expenses", payload);
                uiCtx.showToast("已记录报销费用", "success");
              }
              close();
              await loadSummary();
            } catch (err) {
              uiCtx.showToast(err.message || "保存报销费用失败", "error");
            } finally {
              saveBtn.disabled = false;
            }
          };
        },
      });
    }

    function openBillableModal(existing) {
      const isEdit = Boolean(existing);
      const init = existing || { title: "", hours: 2, hourly_rate: summary.default_hourly_rate || 300, work_date: "", client_or_project: "外部咨询" };
      uiCtx.openModal({
        title: isEdit ? `✏️ 编辑工时：${init.title}` : "⏱️ 登记计费工时",
        bodyHtml: `
          <div class="form-group"><label class="form-label">工作内容 *</label><input id="el-b-title" class="input" value="${esc(init.title)}" placeholder="例如：核心网关性能优化咨询" /></div>
          <div class="el-form-grid-2">
            <div class="form-group"><label class="form-label">工时 (小时) *</label><input id="el-b-hrs" type="number" step="0.25" class="input" value="${esc(String(init.hours || 2))}" /></div>
            <div class="form-group"><label class="form-label">费率 (小时)</label><input id="el-b-rate" type="number" step="1" class="input" value="${esc(String(init.hourly_rate ?? 300))}" /></div>
          </div>
          <div class="el-form-grid-2">
            <div class="form-group"><label class="form-label">日期</label><input id="el-b-date" type="date" class="input" value="${esc(init.work_date || "")}" /></div>
            <div class="form-group"><label class="form-label">客户 / 项目</label><input id="el-b-client" class="input" value="${esc(init.client_or_project || "")}" /></div>
          </div>
        `,
        footerHtml: `<button type="button" class="btn" id="el-b-cancel">取消</button><button type="button" class="btn btn-primary" id="el-b-save">${isEdit ? "保存修改" : "保存"}</button>`,
        onMount: (box, close) => {
          box.querySelector("#el-b-cancel").onclick = close;
          const saveBtn = box.querySelector("#el-b-save");
          saveBtn.onclick = async () => {
            const title = box.querySelector("#el-b-title").value.trim();
            const hours = Number(box.querySelector("#el-b-hrs").value || 0);
            if (!title || hours <= 0) {
              uiCtx.showToast("请填写工作内容与大于 0 的工时", "warning");
              return;
            }
            const payload = {
              title,
              hours,
              hourly_rate: Number(box.querySelector("#el-b-rate").value || 300),
              work_date: box.querySelector("#el-b-date").value || "",
              client_or_project: box.querySelector("#el-b-client").value.trim(),
            };
            saveBtn.disabled = true;
            try {
              if (isEdit) {
                await uiCtx.api.patch(`billables/${encodeURIComponent(existing.id)}`, payload);
                uiCtx.showToast("计费工时已更新", "success");
              } else {
                await uiCtx.api.post("billables", payload);
                uiCtx.showToast("已登记计费工时", "success");
              }
              close();
              await loadSummary();
            } catch (err) {
              uiCtx.showToast(err.message || "保存工时失败", "error");
            } finally {
              saveBtn.disabled = false;
            }
          };
        },
      });
    }

    function renderAll() {
      container.querySelector("#el-stats").innerHTML = `
        <div class="el-stat-card"><div style="font-size:12px;color:var(--color-text-muted)">报销总额</div><div class="el-stat-val">${Number(summary.expense_total || 0).toFixed(2)} ${esc(summary.currency)}</div></div>
        <div class="el-stat-card"><div style="font-size:12px;color:var(--color-text-muted)">计费工时合计</div><div class="el-stat-val">${summary.hours_total} h</div></div>
        <div class="el-stat-card"><div style="font-size:12px;color:var(--color-text-muted)">工时应收总额</div><div class="el-stat-val">${Number(summary.billable_total || 0).toFixed(2)} ${esc(summary.currency)}</div></div>
      `;
      container.querySelector("#el-chart-box").innerHTML = summary.chart_svg || "";

      const expEl = container.querySelector("#el-exp-list");
      expEl.innerHTML = summary.expenses.length
        ? summary.expenses
            .map(
              (x) => `
                <div class="el-row-card">
                  <div class="el-row-main">
                    <input type="checkbox" class="el-exp-cb" data-id="${esc(x.id)}" ${selExpIds.has(x.id) ? "checked" : ""} aria-label="选择 ${esc(x.title)}" />
                    <div style="min-width:0;flex:1">
                      <div style="font-weight:600;font-size:13px">${esc(x.title)} · <b>${x.amount} ${esc(x.currency)}</b></div>
                      <div style="font-size:12px;color:var(--color-text-muted)">${esc(x.expense_date)} · ${esc(x.category)} · ${esc(x.status)}</div>
                    </div>
                  </div>
                  <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
                    <select class="select el-exp-st" data-id="${esc(x.id)}" style="width:92px;height:28px;font-size:12px">
                      <option value="pending" ${x.status === "pending" ? "selected" : ""}>待提交</option>
                      <option value="submitted" ${x.status === "submitted" ? "selected" : ""}>审核中</option>
                      <option value="reimbursed" ${x.status === "reimbursed" ? "selected" : ""}>已报销</option>
                    </select>
                    <button type="button" class="btn btn-sm el-edit-exp" data-id="${esc(x.id)}">✏️</button>
                    <button type="button" class="btn btn-sm el-del-exp" data-id="${esc(x.id)}">删</button>
                  </div>
                </div>
              `
            )
            .join("")
        : `<div style="font-size:13px;color:var(--color-text-muted)">暂无匹配报销费用</div>`;

      expEl.querySelectorAll(".el-exp-cb").forEach((cb) => {
        cb.onchange = () => {
          if (cb.checked) selExpIds.add(cb.dataset.id);
          else selExpIds.delete(cb.dataset.id);
          syncBatchBars();
        };
      });
      expEl.querySelectorAll(".el-exp-st").forEach((sel) => {
        sel.onchange = async () => {
          try {
            await uiCtx.api.patch(`expenses/${encodeURIComponent(sel.dataset.id)}`, { status: sel.value });
            await loadSummary();
          } catch (err) {
            uiCtx.showToast(err.message || "更新状态失败", "error");
          }
        };
      });
      expEl.querySelectorAll(".el-edit-exp").forEach((b) => {
        b.onclick = () => {
          const item = (summary.expenses || []).find((x) => x.id === b.dataset.id);
          if (item) openExpenseModal(item);
        };
      });
      expEl.querySelectorAll(".el-del-exp").forEach((b) => {
        b.onclick = async () => {
          const ok = await uiCtx.confirmDialog({
            title: "删除报销条目",
            message: "确认删除该条报销记录？",
            confirmText: "确认删除",
            dangerLevel: "medium",
          });
          if (!ok) return;
          try {
            await uiCtx.api.del(`expenses/${encodeURIComponent(b.dataset.id)}`);
            selExpIds.delete(b.dataset.id);
            await loadSummary();
            uiCtx.showToast("已删除报销条目", "success");
          } catch (err) {
            uiCtx.showToast(err.message || "删除失败", "error");
          }
        };
      });

      const billEl = container.querySelector("#el-bill-list");
      billEl.innerHTML = summary.billables.length
        ? summary.billables
            .map(
              (b) => `
                <div class="el-row-card">
                  <div class="el-row-main">
                    <input type="checkbox" class="el-bill-cb" data-id="${esc(b.id)}" ${selBillIds.has(b.id) ? "checked" : ""} aria-label="选择 ${esc(b.title)}" />
                    <div style="min-width:0;flex:1">
                      <div style="font-weight:600;font-size:13px">${esc(b.title)} · <b>${b.amount} ${esc(b.currency)}</b></div>
                      <div style="font-size:12px;color:var(--color-text-muted)">${esc(b.work_date)} · ${b.hours}h × ${b.hourly_rate} · ${esc(b.client_or_project)}</div>
                    </div>
                  </div>
                  <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
                    <select class="select el-bill-st" data-id="${esc(b.id)}" style="width:92px;height:28px;font-size:12px">
                      <option value="unbilled" ${b.status === "unbilled" ? "selected" : ""}>未开票</option>
                      <option value="billed" ${b.status === "billed" ? "selected" : ""}>已对账</option>
                      <option value="paid" ${b.status === "paid" ? "selected" : ""}>已结清</option>
                    </select>
                    <button type="button" class="btn btn-sm el-edit-bill" data-id="${esc(b.id)}">✏️</button>
                    <button type="button" class="btn btn-sm el-del-bill" data-id="${esc(b.id)}">删</button>
                  </div>
                </div>
              `
            )
            .join("")
        : `<div style="font-size:13px;color:var(--color-text-muted)">暂无匹配计费工时，可手动添加或点击「🍅 导入番茄钟」</div>`;

      billEl.querySelectorAll(".el-bill-cb").forEach((cb) => {
        cb.onchange = () => {
          if (cb.checked) selBillIds.add(cb.dataset.id);
          else selBillIds.delete(cb.dataset.id);
          syncBatchBars();
        };
      });
      billEl.querySelectorAll(".el-bill-st").forEach((sel) => {
        sel.onchange = async () => {
          try {
            await uiCtx.api.patch(`billables/${encodeURIComponent(sel.dataset.id)}`, { status: sel.value });
            await loadSummary();
          } catch (err) {
            uiCtx.showToast(err.message || "更新状态失败", "error");
          }
        };
      });
      billEl.querySelectorAll(".el-edit-bill").forEach((b) => {
        b.onclick = () => {
          const item = (summary.billables || []).find((x) => x.id === b.dataset.id);
          if (item) openBillableModal(item);
        };
      });
      billEl.querySelectorAll(".el-del-bill").forEach((b) => {
        b.onclick = async () => {
          const ok = await uiCtx.confirmDialog({
            title: "删除计费工时",
            message: "确认删除该条计费工时记录？",
            confirmText: "确认删除",
            dangerLevel: "medium",
          });
          if (!ok) return;
          try {
            await uiCtx.api.del(`billables/${encodeURIComponent(b.dataset.id)}`);
            selBillIds.delete(b.dataset.id);
            await loadSummary();
            uiCtx.showToast("已删除计费工时", "success");
          } catch (err) {
            uiCtx.showToast(err.message || "删除失败", "error");
          }
        };
      });
      syncBatchBars();
    }

    async function loadSummary() {
      const qs = new URLSearchParams();
      if (expQEl.value.trim()) qs.set("exp_q", expQEl.value.trim());
      if (expStEl.value) qs.set("exp_status", expStEl.value);
      if (expCatEl.value) qs.set("exp_category", expCatEl.value);
      if (billQEl.value.trim()) qs.set("bill_q", billQEl.value.trim());
      if (billStEl.value) qs.set("bill_status", billStEl.value);
      const qStr = qs.toString();
      try {
        summary = (await uiCtx.api.get(qStr ? `summary?${qStr}` : "summary")) || summary;
        renderAll();
      } catch (err) {
        uiCtx.showToast(err.message || "加载财务台账失败", "error");
      }
    }

    expQEl.oninput = () => loadSummary();
    expCatEl.onchange = () => loadSummary();
    expStEl.onchange = () => loadSummary();
    billQEl.oninput = () => loadSummary();
    billStEl.onchange = () => loadSummary();

    expSelAllEl.onchange = () => {
      (summary.expenses || []).forEach((x) => {
        if (expSelAllEl.checked) selExpIds.add(x.id);
        else selExpIds.delete(x.id);
      });
      renderAll();
    };
    billSelAllEl.onchange = () => {
      (summary.billables || []).forEach((b) => {
        if (billSelAllEl.checked) selBillIds.add(b.id);
        else selBillIds.delete(b.id);
      });
      renderAll();
    };

    expBatchReimbBtn.onclick = async () => {
      const ids = Array.from(selExpIds);
      if (!ids.length) return;
      try {
        const res = await uiCtx.api.post("expenses/batch", { ids, action: "status", status: "reimbursed" });
        uiCtx.showToast(`已将 ${res.affected || 0} 条标记为已报销`, "success");
        await loadSummary();
      } catch (err) {
        uiCtx.showToast(err.message || "批量标记失败", "error");
      }
    };
    expBatchDelBtn.onclick = async () => {
      const ids = Array.from(selExpIds);
      if (!ids.length) return;
      const ok = await uiCtx.confirmDialog({
        title: "批量删除报销明细",
        message: `确认永久删除选中的 ${ids.length} 条报销记录？`,
        confirmText: `确认删除 (${ids.length})`,
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        const res = await uiCtx.api.post("expenses/batch", { ids, action: "delete" });
        ids.forEach((id) => selExpIds.delete(id));
        uiCtx.showToast(`已批量删除 ${res.affected || 0} 条报销`, "success");
        await loadSummary();
      } catch (err) {
        uiCtx.showToast(err.message || "批量删除失败", "error");
      }
    };

    billBatchPaidBtn.onclick = async () => {
      const ids = Array.from(selBillIds);
      if (!ids.length) return;
      try {
        const res = await uiCtx.api.post("billables/batch", { ids, action: "status", status: "paid" });
        uiCtx.showToast(`已将 ${res.affected || 0} 条工时标记为已结清`, "success");
        await loadSummary();
      } catch (err) {
        uiCtx.showToast(err.message || "批量更新失败", "error");
      }
    };
    billBatchDelBtn.onclick = async () => {
      const ids = Array.from(selBillIds);
      if (!ids.length) return;
      const ok = await uiCtx.confirmDialog({
        title: "批量删除计费工时",
        message: `确认永久删除选中的 ${ids.length} 条计费工时？`,
        confirmText: `确认删除 (${ids.length})`,
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        const res = await uiCtx.api.post("billables/batch", { ids, action: "delete" });
        ids.forEach((id) => selBillIds.delete(id));
        uiCtx.showToast(`已批量删除 ${res.affected || 0} 条工时`, "success");
        await loadSummary();
      } catch (err) {
        uiCtx.showToast(err.message || "批量删除失败", "error");
      }
    };

    container.querySelector("#el-add-exp-btn").onclick = () => openExpenseModal(null);
    container.querySelector("#el-add-bill-btn").onclick = () => openBillableModal(null);

    container.querySelector("#el-import-focus-btn").onclick = async () => {
      try {
        const res = await uiCtx.api.post("billables/import-focus", {});
        uiCtx.showToast(`已导入 ${res.imported || 0} 条专注工时`, "success");
        await loadSummary();
      } catch (err) {
        uiCtx.showToast(err.message || "导入专注工时失败", "error");
      }
    };

    container.querySelector("#el-exp-xlsx").onclick = async () => {
      try {
        const res = await uiCtx.api.post("export", { format: "xlsx" });
        await downloadWithAuth(res.download_url, res.filename || "ledger.xlsx");
      } catch (err) {
        uiCtx.showToast(err.message || "导出 XLSX 失败", "error");
      }
    };

    container.querySelector("#el-save-vault").onclick = async () => {
      try {
        const res = await uiCtx.api.post("save-to-vault", { target: "record" });
        uiCtx.showToast(`已归档《${res.title}》`, "success");
        await uiCtx.refreshLookups?.();
      } catch (err) {
        uiCtx.showToast(err.message || "汇总入库失败", "error");
      }
    };

    await loadSummary();
  }

  async function renderWidget(bodyEl) {
    bodyEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">加载中…</div>`;
    try {
      const s = await uiCtx.api.get("summary");
      bodyEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px">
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
