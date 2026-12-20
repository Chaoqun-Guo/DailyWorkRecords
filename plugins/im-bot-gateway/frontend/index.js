export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  async function renderPage(container) {
    let logs = [];

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🤖 IM 双向交互机器人网关</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">飞书 / 企微 / Telegram / Webhook 统一回调 <code>/api/v1/ingest/bot-webhook</code> · 支持 /note /inbox /todo /ask /today</div>
        </div>
        <button type="button" class="btn btn-sm" id="bot-settings-btn">⚙️ 验证密钥与配置</button>
      </div>

      <div class="bot-grid">
        <div class="card">
          <h3 class="card-title">1. 本机指令执行（真实写入）</h3>
          <div class="form-group">
            <label class="form-label">平台负载格式</label>
            <select id="bot-sim-plat" class="select">
              <option value="generic">通用 Webhook JSON ({text})</option>
              <option value="feishu">飞书事件格式 (event.message.content)</option>
              <option value="telegram">Telegram Bot 格式 (message.text)</option>
            </select>
          </div>
          <div class="form-group">
            <label class="form-label">输入指令或消息</label>
            <input id="bot-sim-text" class="input" value="/today" placeholder="/note 内容 | /todo 任务 P1 | /ask 问题" />
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px">
            <button type="button" class="btn btn-sm bot-quick-cmd" data-cmd="/help">/help</button>
            <button type="button" class="btn btn-sm bot-quick-cmd" data-cmd="/today">/today</button>
            <button type="button" class="btn btn-sm bot-quick-cmd" data-cmd="/note 测试IM随手记 #灵感">/note</button>
            <button type="button" class="btn btn-sm bot-quick-cmd" data-cmd="/ask 总结最近工作重点">/ask</button>
            <button type="button" class="btn btn-primary btn-sm" id="bot-sim-send" style="margin-left:auto">▶ 执行指令</button>
          </div>
          <pre id="bot-sim-reply" style="padding:10px;border:1px solid var(--color-border);border-radius:var(--radius-md);background:var(--color-bg-secondary);font-size:12px;white-space:pre-wrap;min-height:90px">点击「▶ 执行指令」查看机器人响应…</pre>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>2. 入站指令审计日志</span>
            <button type="button" class="btn btn-sm btn-danger" id="bot-clear-logs">🗑️ 清空日志</button>
          </h3>
          <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:10px">
            <input id="bot-log-q" class="input" placeholder="筛选指令、输入或响应…" style="flex:1;min-width:140px" />
            <select id="bot-log-plat" class="select" style="width:110px">
              <option value="">全部平台</option>
              <option value="webhook">webhook</option>
              <option value="feishu">feishu</option>
              <option value="telegram">telegram</option>
            </select>
            <label style="font-size:12px;display:flex;align-items:center;gap:4px;cursor:pointer">
              <input type="checkbox" id="bot-log-sel-all" /> 全选
            </label>
            <button type="button" class="btn btn-sm btn-danger hidden" id="bot-log-batch-del">🗑 批量删 (<span id="bot-log-sel-count">0</span>)</button>
          </div>
          <div id="bot-logs-list"><div style="font-size:13px;color:var(--color-text-muted)">加载中…</div></div>
        </div>
      </div>
    `;

    container.querySelector("#bot-settings-btn").onclick = () => {
      window.location.hash = "#/settings";
    };

    const selectedLogIds = new Set();
    const botLogQ = container.querySelector("#bot-log-q");
    const botLogPlat = container.querySelector("#bot-log-plat");
    const botSelAll = container.querySelector("#bot-log-sel-all");
    const botBatchDel = container.querySelector("#bot-log-batch-del");
    const botSelCount = container.querySelector("#bot-log-sel-count");

    function updateBotBatchBar() {
      const visibleIds = logs.map((l) => l.id).filter(Boolean);
      for (const id of Array.from(selectedLogIds)) {
        if (!visibleIds.includes(id)) selectedLogIds.delete(id);
      }
      const n = selectedLogIds.size;
      if (botSelCount) botSelCount.textContent = String(n);
      if (botBatchDel) botBatchDel.classList.toggle("hidden", n === 0);
      if (botSelAll) botSelAll.checked = visibleIds.length > 0 && visibleIds.every((id) => selectedLogIds.has(id));
    }

    function renderLogs() {
      updateBotBatchBar();
      const el = container.querySelector("#bot-logs-list");
      el.innerHTML = logs.length
        ? logs
            .map(
              (l) => `
                <div class="bot-log-item">
                  <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:6px">
                    <label style="display:flex;align-items:center;gap:6px;cursor:pointer">
                      ${l.id ? `<input type="checkbox" class="bot-log-cb" data-id="${esc(l.id)}" ${selectedLogIds.has(l.id) ? "checked" : ""} />` : ""}
                      <b>[${esc(l.platform)}] ${esc(l.command)}</b>
                    </label>
                    <span style="color:var(--color-text-muted)">${esc(l.created_at)}</span>
                  </div>
                  <div style="margin:4px 0;word-break:break-word">输入：<code>${esc(l.input)}</code></div>
                  <div style="color:var(--color-primary);white-space:pre-wrap;word-break:break-word">${esc(l.reply)}</div>
                </div>
              `
            )
            .join("")
        : `<div style="font-size:13px;color:var(--color-text-muted)">暂无匹配的机器人调用日志</div>`;
      el.querySelectorAll(".bot-log-cb").forEach((cb) => {
        cb.onchange = () => {
          if (cb.checked) selectedLogIds.add(cb.dataset.id);
          else selectedLogIds.delete(cb.dataset.id);
          updateBotBatchBar();
        };
      });
    }

    async function loadLogs() {
      const el = container.querySelector("#bot-logs-list");
      try {
        const params = new URLSearchParams();
        const q = (botLogQ?.value || "").trim();
        const plat = (botLogPlat?.value || "").trim();
        if (q) params.set("q", q);
        if (plat) params.set("platform", plat);
        const qs = params.toString();
        const res = await uiCtx.api.get(qs ? `logs?${qs}` : "logs");
        logs = res?.items || [];
        renderLogs();
      } catch (err) {
        if (el) el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败：${esc(err.message)}</div>`;
      }
    }

    if (botLogQ) {
      let botTimer = null;
      botLogQ.oninput = () => {
        clearTimeout(botTimer);
        botTimer = setTimeout(() => loadLogs(), 220);
      };
    }
    if (botLogPlat) botLogPlat.onchange = () => loadLogs();
    if (botSelAll) {
      botSelAll.onchange = () => {
        if (botSelAll.checked) logs.forEach((l) => l.id && selectedLogIds.add(l.id));
        else selectedLogIds.clear();
        renderLogs();
      };
    }
    if (botBatchDel) {
      botBatchDel.onclick = async () => {
        const ids = Array.from(selectedLogIds);
        if (!ids.length) return;
        const ok = await uiCtx.confirmDialog({
          title: "批量删除日志",
          message: `确定删除选中的 ${ids.length} 条机器人审计日志？`,
          confirmText: "删除",
          dangerLevel: "medium",
        });
        if (!ok) return;
        try {
          await uiCtx.api.post("logs/batch", { action: "delete", log_ids: ids });
          selectedLogIds.clear();
          await loadLogs();
          uiCtx.showToast(`已删除 ${ids.length} 条日志`, "success");
        } catch (err) {
          uiCtx.showToast(err.message || "批量删除失败", "error");
        }
      };
    }

    container.querySelectorAll(".bot-quick-cmd").forEach((b) => {
      b.onclick = () => {
        container.querySelector("#bot-sim-text").value = b.dataset.cmd;
      };
    });

    container.querySelector("#bot-sim-send").onclick = async () => {
      const plat = container.querySelector("#bot-sim-plat").value;
      const txt = container.querySelector("#bot-sim-text").value.trim();
      if (!txt) return;
      const button = container.querySelector("#bot-sim-send");
      if (button.disabled || !await uiCtx.confirmDialog({
        title: "确认执行机器人指令",
        message: "本次会写入日志，指令可能创建真实记录、任务或调用配置的模型。是否继续？",
        confirmText: "确认执行",
      }) || !button.isConnected) return;
      button.disabled = true;
      let payload = { text: txt };
      if (plat === "feishu") {
        payload = { event: { message: { content: JSON.stringify({ text: txt }) } } };
      } else if (plat === "telegram") {
        payload = { message: { text: txt, chat: { id: 1001 } } };
      }
      try {
        const res = await uiCtx.api.post("simulate", { payload });
        container.querySelector("#bot-sim-reply").textContent = res.reply || JSON.stringify(res, null, 2);
        await loadLogs();
        await uiCtx.refreshLookups?.();
      } catch (err) {
        uiCtx.showToast(err.message || "执行指令失败", "error");
      } finally {
        button.disabled = false;
      }
    };

    container.querySelector("#bot-clear-logs").onclick = async () => {
      const ok = await uiCtx.confirmDialog({
        title: "清空审计日志",
        message: "确定清空全部机器人入站审计日志？",
        confirmText: "清空",
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        await uiCtx.api.del("logs");
        selectedLogIds.clear();
        await loadLogs();
        uiCtx.showToast("已清空机器人审计日志", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "清空失败", "error");
      }
    };

    await loadLogs();
  }

  async function renderWidget(bodyEl) {
    try {
      const res = await uiCtx.api.get("logs");
      bodyEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center">
          <span class="badge">累计指令 ${Number(res?.total || 0)} 次</span>
          <a href="#/im-bot-gateway" class="btn btn-sm btn-primary">打开指令执行页</a>
        </div>
      `;
    } catch (err) {
      bodyEl.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
    }
  }

  uiCtx.registerRoute("im-bot-gateway", { label: "IM机器人", icon: "🤖", render: renderPage });
  uiCtx.registerDashboardWidget({ id: "im-bot-gateway-widget", title: "🤖 IM 双向机器人", defaultHidden: true, render: renderWidget });
}
