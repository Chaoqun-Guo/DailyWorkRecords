export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  async function renderPage(container) {
    let pipelines = [];
    let events = [];

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">⛓️ 跨插件流水线编排</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">插件事件总线（Event Bus）驱动的自动化串联工作流 · 监听记录/任务/剪藏/故障事件自动联动执行</div>
        </div>
        <div style="display:flex;gap:8px">
          <button type="button" class="btn btn-primary btn-sm" id="wp-add-btn">+ 新建流水线</button>
          <button type="button" class="btn btn-sm" id="wp-settings-btn">⚙️ 参数</button>
        </div>
      </div>

      <div class="wp-grid">
        <div class="card">
          <h3 class="card-title">1. 已配置流水线 (<span id="wp-count">0</span>)</h3>
          <div id="wp-list"></div>
        </div>

        <div class="card">
          <h3 class="card-title">2. 模拟事件触发与事件总线追踪</h3>
          <div style="display:grid;grid-template-columns:160px 1fr auto;gap:8px;margin-bottom:12px">
            <select id="wp-trig-topic" class="select">
              <option value="record.created">record.created</option>
              <option value="record.updated">record.updated</option>
              <option value="task.created">task.created</option>
              <option value="task.completed">task.completed</option>
              <option value="problem.created">problem.created</option>
              <option value="problem.resolved">problem.resolved</option>
              <option value="knowledge.created">knowledge.created</option>
              <option value="clip.saved">clip.saved</option>
            </select>
            <input id="wp-trig-title" class="input" placeholder="测试事件标题…" value="测试事件联动触发" />
            <button type="button" class="btn btn-primary btn-sm" id="wp-trig-btn">▶ 触发</button>
          </div>
          <div id="wp-events-list"></div>
        </div>
      </div>
    `;

    container.querySelector("#wp-settings-btn").onclick = () => {
      window.location.hash = "#/settings?plugin=workflow-pipelines";
    };

    function renderAll() {
      container.querySelector("#wp-count").textContent = String(pipelines.length);
      const listEl = container.querySelector("#wp-list");
      const allPaused = pipelines.length > 0 && pipelines.every((p) => !p.enabled);
      const optinHtml = allPaused
        ? `<div id="wp-optin-tip" style="font-size:12px;padding:8px 10px;margin-bottom:8px;border-radius:8px;background:var(--color-bg-muted);color:var(--color-text-secondary)">💡 为防止静默写库，预置流水线默认处于暂停保护状态；点击右侧「已停用」切换为「已启用」即可实时响应系统事件。</div>`
        : "";
      listEl.innerHTML =
        optinHtml +
        pipelines
        .map(
          (p) => `
            <div class="wp-card">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
                <div>
                  <b>${esc(p.name)}</b>
                  <div style="font-size:12px;color:var(--color-text-muted)">
                    触发：<code>${esc(p.trigger_topic)}</code> ${p.keyword_filter ? `· 关键词：<b>${esc(p.keyword_filter)}</b>` : ""} → 动作：<code>${esc(p.action_type)}</code> · 已运行 ${p.run_count || 0} 次
                  </div>
                </div>
                <div style="display:flex;gap:6px;align-items:center">
                  <button type="button" class="btn btn-sm wp-toggle-btn" data-id="${esc(p.id)}" data-en="${p.enabled ? "1" : "0"}">${p.enabled ? "已启用" : "已停用"}</button>
                  <button type="button" class="btn btn-sm wp-del-btn" data-id="${esc(p.id)}">删</button>
                </div>
              </div>
            </div>
          `
        )
        .join("");

      listEl.querySelectorAll(".wp-toggle-btn").forEach((b) => {
        b.onclick = async () => {
          const curEn = b.dataset.en === "1";
          await uiCtx.api.patch(`pipelines/${encodeURIComponent(b.dataset.id)}`, { enabled: !curEn });
          await loadData();
        };
      });
      listEl.querySelectorAll(".wp-del-btn").forEach((b) => {
        b.onclick = async () => {
          await uiCtx.api.del(`pipelines/${encodeURIComponent(b.dataset.id)}`);
          await loadData();
        };
      });

      const evEl = container.querySelector("#wp-events-list");
      evEl.innerHTML = events.length
        ? events
            .slice(0, 12)
            .map(
              (ev) => `
                <div class="wp-card" style="font-size:12px">
                  <div style="display:flex;justify-content:space-between">
                    <b>📡 ${esc(ev.topic)} (${esc(ev.source)})</b>
                    <span style="color:var(--color-text-muted)">${esc(ev.emitted_at)}</span>
                  </div>
                  <div style="color:var(--color-text-muted);margin-top:4px">响应订阅器数：${ev.subscriber_count}</div>
                </div>
              `
            )
            .join("")
        : `<div style="font-size:13px;color:var(--color-text-muted)">暂无事件总线记录，可点击上方「▶ 触发」试用</div>`;
    }

    async function loadData() {
      const [pRes, eRes] = await Promise.all([uiCtx.api.get("pipelines"), uiCtx.api.get("events")]);
      pipelines = pRes?.items || [];
      events = eRes?.items || [];
      renderAll();
    }

    container.querySelector("#wp-add-btn").onclick = () => {
      uiCtx.openModal({
        title: "⛓️ 新建跨插件流水线",
        bodyHtml: `
          <div class="form-group"><label class="form-label">流水线名称 *</label><input id="wp-f-name" class="input" placeholder="例如：故障解决后自动创建复盘任务" /></div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
            <div class="form-group">
              <label class="form-label">监听事件主题</label>
              <select id="wp-f-topic" class="select">
                <option value="record.created">record.created</option>
                <option value="record.updated">record.updated</option>
                <option value="task.created">task.created</option>
                <option value="task.completed">task.completed</option>
                <option value="problem.created">problem.created</option>
                <option value="problem.resolved">problem.resolved</option>
                <option value="knowledge.created">knowledge.created</option>
                <option value="clip.saved">clip.saved</option>
              </select>
            </div>
            <div class="form-group"><label class="form-label">关键词过滤（留空全匹配）</label><input id="wp-f-kw" class="input" /></div>
          </div>
          <div class="form-group">
            <label class="form-label">串联目标动作</label>
            <select id="wp-f-act" class="select">
              <option value="create_task">自动创建跟进待办任务</option>
              <option value="create_record">自动追加工作记录日志</option>
              <option value="create_knowledge">自动沉淀长期记忆卡片</option>
              <option value="send_notification">发送通知到已启用推送渠道</option>
            </select>
          </div>
        `,
        footerHtml: `<button class="btn" id="wp-f-cancel">取消</button><button class="btn btn-primary" id="wp-f-save">创建</button>`,
        onMount: (box, close) => {
          box.querySelector("#wp-f-cancel").onclick = close;
          box.querySelector("#wp-f-save").onclick = async () => {
            const name = box.querySelector("#wp-f-name").value.trim();
            if (!name) return;
            await uiCtx.api.post("pipelines", {
              name,
              trigger_topic: box.querySelector("#wp-f-topic").value,
              keyword_filter: box.querySelector("#wp-f-kw").value.trim(),
              action_type: box.querySelector("#wp-f-act").value,
              action_config: { title_prefix: "[流水线] " },
              enabled: true,
            });
            close();
            await loadData();
          };
        },
      });
    };

    container.querySelector("#wp-trig-btn").onclick = async () => {
      const topic = container.querySelector("#wp-trig-topic").value;
      const title = container.querySelector("#wp-trig-title").value.trim() || "测试事件";
      const res = await uiCtx.api.post("trigger", { topic, payload: { title, content: title } });
      uiCtx.showToast(`触发 ${topic}：命中 ${res.matched_count || 0} 条流水线`, "success");
      await loadData();
      await uiCtx.refreshLookups?.();
    };

    await loadData();
  }

  async function renderWidget(bodyEl) {
    try {
      const res = await uiCtx.api.get("pipelines");
      const items = res?.items || [];
      bodyEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center">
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
    const title = entity?.title || entity?.name || topic;
    const content = entity?.content || entity?.description || entity?.solution || entity?.phenomenon || title;
    try {
      const res = await uiCtx.api.post("trigger", {
        topic,
        payload: { id: entity?.id || "", title, content },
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
