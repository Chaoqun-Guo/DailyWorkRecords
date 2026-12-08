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
          <h3 class="card-title">1. 指令沙箱模拟器</h3>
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
            <button type="button" class="btn btn-primary btn-sm" id="bot-sim-send" style="margin-left:auto">▶ 发送测试</button>
          </div>
          <pre id="bot-sim-reply" style="padding:10px;border:1px solid var(--color-border);border-radius:var(--radius-md);background:var(--color-bg-subtle);font-size:12px;white-space:pre-wrap;min-height:90px">点击「▶ 发送测试」查看机器人响应…</pre>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>2. 入站指令审计日志</span>
            <button type="button" class="btn btn-sm" id="bot-clear-logs">🗑️ 清空日志</button>
          </h3>
          <div id="bot-logs-list"><div style="font-size:13px;color:var(--color-text-muted)">加载中…</div></div>
        </div>
      </div>
    `;

    container.querySelector("#bot-settings-btn").onclick = () => {
      window.location.hash = "#/settings";
    };

    function renderLogs() {
      const el = container.querySelector("#bot-logs-list");
      el.innerHTML = logs.length
        ? logs
            .map(
              (l) => `
                <div class="bot-log-item">
                  <div style="display:flex;justify-content:space-between">
                    <b>[${esc(l.platform)}] ${esc(l.command)}</b>
                    <span style="color:var(--color-text-muted)">${esc(l.created_at)}</span>
                  </div>
                  <div style="margin:4px 0">输入：<code>${esc(l.input)}</code></div>
                  <div style="color:var(--color-primary);white-space:pre-wrap">${esc(l.reply)}</div>
                </div>
              `
            )
            .join("")
        : `<div style="font-size:13px;color:var(--color-text-muted)">暂无机器人调用日志</div>`;
    }

    async function loadLogs() {
      const res = await uiCtx.api.get("logs");
      logs = res?.items || [];
      renderLogs();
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
      let payload = { text: txt };
      if (plat === "feishu") {
        payload = { event: { message: { content: JSON.stringify({ text: txt }) } } };
      } else if (plat === "telegram") {
        payload = { message: { text: txt, chat: { id: 1001 } } };
      }
      const res = await uiCtx.api.post("simulate", { payload });
      container.querySelector("#bot-sim-reply").textContent = res.reply || JSON.stringify(res, null, 2);
      await loadLogs();
      await uiCtx.refreshLookups?.();
    };

    container.querySelector("#bot-clear-logs").onclick = async () => {
      await uiCtx.api.del("logs");
      await loadLogs();
      uiCtx.showToast("已清空机器人审计日志", "success");
    };

    await loadLogs();
  }

  async function renderWidget(bodyEl) {
    try {
      const res = await uiCtx.api.get("logs");
      bodyEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center">
          <span class="badge">累计指令 ${Number(res?.total || 0)} 次</span>
          <a href="#/im-bot-gateway" class="btn btn-sm btn-primary">打开沙箱</a>
        </div>
      `;
    } catch (err) {
      bodyEl.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
    }
  }

  uiCtx.registerRoute("im-bot-gateway", { label: "IM机器人", icon: "🤖", render: renderPage });
  uiCtx.registerDashboardWidget({ id: "im-bot-gateway-widget", title: "🤖 IM 双向机器人", defaultHidden: true, render: renderWidget });
}
