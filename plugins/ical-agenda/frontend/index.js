export function register(uiCtx) {
  const esc = uiCtx.escapeHtml;

  function localDateISO() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  async function renderIcalAgenda(container) {
    let statusData = null;
    let freshFeedUrl = "";
    let selectedDate = localDateISO();
    let showMode = "selected"; // selected | all
    let filterKw = "";
    let importTab = "url"; // url | file | paste

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">📅 日历日程与 ICS 订阅</h1>
          <div class="ica-subtitle">将系统待办与里程碑发布为只读 ICS 日历源，并导入外部会议日程实现同屏对齐</div>
        </div>
        <span class="badge badge-primary">日程插件</span>
      </div>

      <div class="ica-top-grid">
        <div class="card">
          <h3 class="card-title">
            <span>🔗 ICS 只读订阅源</span>
            <span class="badge" id="ica-token-badge">检测中…</span>
          </h3>
          <p class="ica-hint">
            可在 Apple 日历、Outlook、Google Calendar 或飞书日历中添加以下只读订阅地址，自动同步未完成任务与项目里程碑。
          </p>
          <div class="ica-feed-box">
            <input id="ica-feed-url" class="input ica-mono-input" readonly value="正在加载…" />
            <button type="button" class="btn btn-sm" id="ica-copy-url-btn">📋 复制链接</button>
            <button type="button" class="btn btn-sm" id="ica-preview-ics-btn">👁️ 预览 .ics</button>
          </div>
          <div class="ica-feed-actions">
            <button type="button" class="btn btn-sm btn-primary" id="ica-rotate-btn">🔑 生成 / 轮换订阅令牌</button>
            <span class="ica-sec-note" id="ica-sec-note"></span>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>📥 导入外部日历 (.ics)</span>
            <span id="ica-import-meta" class="ica-meta-text"></span>
          </h3>
          <div class="ica-tabs">
            <button type="button" class="btn btn-sm btn-primary" data-imp-tab="url">🌐 订阅链接</button>
            <button type="button" class="btn btn-sm" data-imp-tab="file">📄 上传文件</button>
            <button type="button" class="btn btn-sm" data-imp-tab="paste">📋 粘贴 ICS</button>
          </div>

          <div id="ica-imp-url-pane">
            <div class="form-group" style="margin-bottom:8px">
              <input id="ica-ext-url" class="input" placeholder="https://example.com/calendar.ics" />
            </div>
            <button type="button" class="btn btn-sm btn-primary" id="ica-sync-url-btn">🔄 抓取并解析外部 ICS</button>
          </div>

          <div id="ica-imp-file-pane" class="hidden">
            <div class="form-group" style="margin-bottom:8px">
              <input id="ica-ext-file" type="file" accept=".ics,text/calendar" class="input" />
            </div>
            <button type="button" class="btn btn-sm btn-primary" id="ica-upload-file-btn">⬆️ 上传并导入</button>
          </div>

          <div id="ica-imp-paste-pane" class="hidden">
            <div class="form-group" style="margin-bottom:8px">
              <textarea id="ica-ext-raw" class="textarea ica-mono-input" rows="4" placeholder="粘贴 BEGIN:VCALENDAR ... END:VCALENDAR 内容"></textarea>
            </div>
            <button type="button" class="btn btn-sm btn-primary" id="ica-parse-raw-btn">✨ 解析粘贴内容</button>
          </div>
        </div>
      </div>

      <div class="card ica-toolbar">
        <div class="ica-date-bar">
          <label class="form-label" style="margin:0">对齐日期：</label>
          <input type="date" id="ica-date" class="input" style="width:165px" value="${esc(selectedDate)}" />
          <button type="button" class="btn btn-sm" id="ica-today-btn">今天</button>
          <div class="ica-mode-switch">
            <button type="button" class="btn btn-sm btn-primary" data-view-mode="selected">仅看所选日期</button>
            <button type="button" class="btn btn-sm" data-view-mode="all">查看全部近期日程</button>
          </div>
          <input id="ica-filter-q" type="search" class="input" placeholder="按标题、地点或项目过滤…" style="width:190px;max-width:100%" />
        </div>
        <button type="button" class="btn btn-sm" id="ica-refresh-btn">🔄 刷新视图</button>
      </div>

      <div class="ica-agenda-grid">
        <div class="card">
          <h3 class="card-title">
            <span>🤝 外部会议 / 日历事件</span>
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
              <span class="badge" id="ica-ext-count">0 条</span>
              <button type="button" class="btn btn-sm btn-danger hidden" id="ica-clear-ext-btn">🗑️ 清空</button>
            </div>
          </h3>
          <div id="ica-ext-list" class="ica-event-list"></div>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>✅ 内部到期任务 & 项目里程碑</span>
            <span class="badge" id="ica-int-count">0 项</span>
          </h3>
          <div id="ica-int-list" class="ica-event-list"></div>
        </div>
      </div>

      <div class="card ica-save-card">
        <h3 class="card-title">
          <span>📝 一键存为会议 / 日程记录</span>
          <span class="ica-meta-text">将所选日期的外部会议与内部待办汇总存入工作记录 (type=meeting)</span>
        </h3>
        <div class="ica-save-row">
          <div class="form-group" style="margin:0;flex:1;min-width:220px">
            <label class="form-label">记录标题</label>
            <input id="ica-note-title" class="input" value="${esc(selectedDate)} 日程与会议对齐" />
          </div>
          <div class="form-group" style="margin:0;flex:1;min-width:180px;max-width:100%">
            <label class="form-label">标签（逗号分隔）</label>
            <input id="ica-note-tags" class="input" value="日程对齐, 会议纪要" />
          </div>
        </div>
        <div class="form-group" style="margin-top:10px">
          <label class="form-label">补充会议纪要 / 行动项（可选）</label>
          <textarea id="ica-note-extra" class="textarea" rows="3" placeholder="记录会议结论、阻塞项或下一步行动…"></textarea>
        </div>
        <div class="ica-save-footer">
          <div id="ica-saved-link" class="ica-saved-banner hidden"></div>
          <button type="button" class="btn btn-primary" id="ica-save-note-btn">💾 一键存为会议/日程记录</button>
        </div>
      </div>
    `;

    const tokenBadge = container.querySelector("#ica-token-badge");
    const feedUrlInput = container.querySelector("#ica-feed-url");
    const secNote = container.querySelector("#ica-sec-note");
    const copyUrlBtn = container.querySelector("#ica-copy-url-btn");
    const previewIcsBtn = container.querySelector("#ica-preview-ics-btn");
    const rotateBtn = container.querySelector("#ica-rotate-btn");
    const extUrlInput = container.querySelector("#ica-ext-url");
    const importMeta = container.querySelector("#ica-import-meta");
    const dateInput = container.querySelector("#ica-date");
    const filterQInput = container.querySelector("#ica-filter-q");
    const clearExtBtn = container.querySelector("#ica-clear-ext-btn");
    const extListEl = container.querySelector("#ica-ext-list");
    const intListEl = container.querySelector("#ica-int-list");
    const extCountEl = container.querySelector("#ica-ext-count");
    const intCountEl = container.querySelector("#ica-int-count");
    const noteTitleInput = container.querySelector("#ica-note-title");
    const noteTagsInput = container.querySelector("#ica-note-tags");
    const noteExtraInput = container.querySelector("#ica-note-extra");
    const saveNoteBtn = container.querySelector("#ica-save-note-btn");
    const savedLinkEl = container.querySelector("#ica-saved-link");

    function updateSubscriptionUI() {
      const configured = Boolean(statusData?.token_configured);
      tokenBadge.textContent = configured ? "已配置令牌" : "未生成令牌";
      tokenBadge.className = `badge ${configured ? "badge-success" : "badge-warning"}`;

      if (freshFeedUrl) {
        feedUrlInput.value = freshFeedUrl;
        secNote.textContent = "请及时复制保存当前完整订阅链接。";
      } else if (configured) {
        const basePath = `${window.location.origin}${statusData.feed_path}`;
        feedUrlInput.value = `${basePath}?token=***`;
        secNote.textContent = "已有令牌已加密隐藏；如需查看明文链接可点击「生成 / 轮换订阅令牌」。";
      } else {
        feedUrlInput.value = "请先点击下方按钮生成订阅令牌";
        secNote.textContent = "未生成令牌前，外部订阅请求将被拒绝 (401)。";
      }
    }

    function renderLists() {
      const extAll = statusData?.imported_events || [];
      const intAll = statusData?.upcoming_events || [];

      if (clearExtBtn) {
        clearExtBtn.classList.toggle("hidden", extAll.length === 0);
      }

      const kw = filterKw.trim().toLowerCase();
      const extItems = (showMode === "all" ? extAll : extAll.filter((e) => e.date === selectedDate)).filter(
        (e) =>
          !kw ||
          String(e.summary || "").toLowerCase().includes(kw) ||
          String(e.location || "").toLowerCase().includes(kw) ||
          String(e.description || "").toLowerCase().includes(kw)
      );
      const intItems = (showMode === "all" ? intAll : intAll.filter((e) => e.date === selectedDate)).filter(
        (e) =>
          !kw ||
          String(e.title || "").toLowerCase().includes(kw) ||
          String(e.project_name || "").toLowerCase().includes(kw) ||
          String(e.description || "").toLowerCase().includes(kw)
      );

      extCountEl.textContent = `${extItems.length} 条`;
      intCountEl.textContent = `${intItems.length} 项`;

      if (!extItems.length) {
        extListEl.innerHTML = `<div class="ica-empty">${
          extAll.length ? "所选日期暂无外部日程事件" : "暂未导入外部 .ics 日程，请在上方导入"
        }</div>`;
      } else {
        extListEl.innerHTML = extItems
          .map((ev) => {
            const timeStr = ev.all_day
              ? "全天"
              : ev.start_time
                ? `${ev.start_time}${ev.end_time ? " - " + ev.end_time : ""}`
                : "时间待定";
            return `
              <div class="ica-event-item is-external">
                <div class="ica-event-head">
                  <span class="ica-time-pill">${esc(ev.date || "未知日期")} · ${esc(timeStr)}</span>
                  ${ev.location ? `<span class="ica-loc-tag">📍 ${esc(ev.location)}</span>` : ""}
                </div>
                <div class="ica-event-title">${esc(ev.summary)}</div>
                ${ev.description ? `<div class="ica-event-desc">${esc(ev.description)}</div>` : ""}
              </div>
            `;
          })
          .join("");
      }

      if (!intItems.length) {
        intListEl.innerHTML = `<div class="ica-empty">${
          intAll.length ? "所选日期暂无到期任务或里程碑" : "当前暂无未完成到期任务或待完成里程碑"
        }</div>`;
      } else {
        intListEl.innerHTML = intItems
          .map((ev) => {
            const badgeCls = ev.kind === "milestone" ? "badge-primary" : "badge-warning";
            return `
              <a class="ica-event-item is-internal" href="${esc(ev.href || "#/tasks")}">
                <div class="ica-event-head">
                  <span class="ica-time-pill">${esc(ev.date)}</span>
                  <span class="badge ${badgeCls}">${esc(ev.priority)}</span>
                  ${ev.project_name ? `<span class="ica-loc-tag">${esc(ev.project_name)}</span>` : ""}
                </div>
                <div class="ica-event-title">${esc(ev.title)}</div>
                ${ev.description ? `<div class="ica-event-desc">${esc(ev.description)}</div>` : ""}
              </a>
            `;
          })
          .join("");
      }
    }

    async function loadStatus() {
      try {
        statusData = await uiCtx.api.get("status");
        if (statusData.external_ics_url && !extUrlInput.value) {
          extUrlInput.value = statusData.external_ics_url;
        }
        importMeta.textContent = statusData.last_imported_at
          ? `上次导入：${uiCtx.formatTimeShort(statusData.last_imported_at)}`
          : "";
        updateSubscriptionUI();
        renderLists();
      } catch (err) {
        uiCtx.showToast(`加载日程状态失败: ${err.message}`, "error");
      }
    }

    rotateBtn.addEventListener("click", async () => {
      if (statusData?.token_configured) {
        const ok = await uiCtx.confirmDialog({
          title: "轮换 ICS 订阅令牌",
          message: "确定轮换订阅令牌吗？旧链接将立即失效，已订阅该链接的外部日历需要更新地址。",
          confirmText: "轮换令牌",
          dangerLevel: "medium",
        });
        if (!ok) return;
      }
      rotateBtn.disabled = true;
      try {
        const res = await uiCtx.api.post("token/rotate", {});
        freshFeedUrl = `${window.location.origin}${res.feed_path}`;
        statusData = { ...(statusData || {}), token_configured: true };
        updateSubscriptionUI();
        uiCtx.showToast("已生成新的 ICS 订阅链接", "success");
      } catch (err) {
        uiCtx.showToast(`轮换令牌失败: ${err.message}`, "error");
      } finally {
        rotateBtn.disabled = false;
      }
    });

    if (filterQInput) {
      filterQInput.addEventListener("input", () => {
        filterKw = filterQInput.value || "";
        renderLists();
      });
    }

    if (clearExtBtn) {
      clearExtBtn.addEventListener("click", async () => {
        const ok = await uiCtx.confirmDialog({
          title: "清空外部导入日程",
          message: "确定清空已导入的外部 .ics 日程缓存吗？",
          confirmText: "清空",
          dangerLevel: "medium",
        });
        if (!ok) return;
        try {
          await uiCtx.api.del("events/imported");
          uiCtx.showToast("外部日程已清空", "success");
          await loadStatus();
        } catch (err) {
          uiCtx.showToast(`清空失败: ${err.message}`, "error");
        }
      });
    }

    copyUrlBtn.addEventListener("click", async () => {
      const val = feedUrlInput.value;
      if (!freshFeedUrl) {
        uiCtx.showToast("请先点击「生成 / 轮换订阅令牌」获取明文链接后再复制", "warning");
        return;
      }
      try {
        await navigator.clipboard.writeText(val);
        uiCtx.showToast("ICS 订阅链接已复制到剪贴板", "success");
      } catch (_) {
        feedUrlInput.select();
        uiCtx.showToast("请手动复制输入框中的订阅链接", "info");
      }
    });

    previewIcsBtn.addEventListener("click", async () => {
      if (!freshFeedUrl) {
        uiCtx.showToast("请先点击「生成 / 轮换订阅令牌」以验证并预览实时 .ics 输出", "warning");
        return;
      }
      try {
        const resp = await fetch(freshFeedUrl);
        const text = await resp.text();
        if (!resp.ok) {
          throw new Error(`HTTP ${resp.status}`);
        }
        uiCtx.openModal({
          title: "📄 实时 ICS 输出预览",
          bodyHtml: `<pre class="ica-ics-preview">${esc(text)}</pre>`,
          footerHtml: `<button type="button" class="btn btn-primary" id="ica-modal-ok">关闭</button>`,
          onMount: (box, close) => {
            box.querySelector("#ica-modal-ok").onclick = close;
          },
        });
      } catch (err) {
        uiCtx.showToast(`预览 ICS 失败: ${err.message}`, "error");
      }
    });

    container.querySelectorAll("[data-imp-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        importTab = btn.dataset.impTab;
        container.querySelectorAll("[data-imp-tab]").forEach((b) => {
          b.classList.toggle("btn-primary", b === btn);
        });
        container.querySelector("#ica-imp-url-pane").classList.toggle("hidden", importTab !== "url");
        container.querySelector("#ica-imp-file-pane").classList.toggle("hidden", importTab !== "file");
        container.querySelector("#ica-imp-paste-pane").classList.toggle("hidden", importTab !== "paste");
      });
    });

    container.querySelector("#ica-sync-url-btn").addEventListener("click", async () => {
      const url = extUrlInput.value.trim();
      if (!url) return uiCtx.showToast("请输入外部 ICS 地址", "warning");
      const fd = new FormData();
      fd.append("url", url);
      try {
        const res = await uiCtx.api.upload("import-ics", fd);
        uiCtx.showToast(`成功同步 ${res.count} 条外部日程`, "success");
        await loadStatus();
      } catch (err) {
        uiCtx.showToast(`同步失败: ${err.message}`, "error");
      }
    });

    container.querySelector("#ica-upload-file-btn").addEventListener("click", async () => {
      const fileEl = container.querySelector("#ica-ext-file");
      const file = fileEl.files?.[0];
      if (!file) return uiCtx.showToast("请先选择本地 .ics 文件", "warning");
      const fd = new FormData();
      fd.append("file", file);
      try {
        const res = await uiCtx.api.upload("import-ics", fd);
        uiCtx.showToast(`成功导入 ${res.count} 条日程`, "success");
        await loadStatus();
      } catch (err) {
        uiCtx.showToast(`导入失败: ${err.message}`, "error");
      }
    });

    container.querySelector("#ica-parse-raw-btn").addEventListener("click", async () => {
      const raw = container.querySelector("#ica-ext-raw").value.trim();
      if (!raw) return uiCtx.showToast("请先粘贴 ICS 文本内容", "warning");
      const fd = new FormData();
      fd.append("raw_ics", raw);
      try {
        const res = await uiCtx.api.upload("import-ics", fd);
        uiCtx.showToast(`成功解析 ${res.count} 条日程`, "success");
        await loadStatus();
      } catch (err) {
        uiCtx.showToast(`解析失败: ${err.message}`, "error");
      }
    });

    dateInput.addEventListener("change", () => {
      selectedDate = dateInput.value || localDateISO();
      noteTitleInput.value = `${selectedDate} 日程与会议对齐`;
      renderLists();
    });

    container.querySelector("#ica-today-btn").addEventListener("click", () => {
      selectedDate = localDateISO();
      dateInput.value = selectedDate;
      noteTitleInput.value = `${selectedDate} 日程与会议对齐`;
      renderLists();
    });

    container.querySelectorAll("[data-view-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        showMode = btn.dataset.viewMode;
        container.querySelectorAll("[data-view-mode]").forEach((b) => {
          b.classList.toggle("btn-primary", b === btn);
        });
        renderLists();
      });
    });

    container.querySelector("#ica-refresh-btn").addEventListener("click", loadStatus);

    saveNoteBtn.addEventListener("click", async () => {
      const tags = noteTagsInput.value
        .replace(/，/g, ",")
        .split(",")
        .map((t) => t.trim().replace(/^#/, ""))
        .filter(Boolean);
      saveNoteBtn.disabled = true;
      try {
        const saved = await uiCtx.api.post("save-agenda-note", {
          date: selectedDate,
          title: noteTitleInput.value.trim(),
          extra_notes: noteExtraInput.value,
          tags,
        });
        await uiCtx.refreshLookups();
        savedLinkEl.innerHTML = `
          <span>✅ 已存为会议记录（${esc(saved.record_date)}）</span>
          <a class="btn btn-sm btn-primary" href="${esc(saved.href)}">查看记录 →</a>
        `;
        savedLinkEl.classList.remove("hidden");
        uiCtx.showToast("已存为会议/日程记录", "success");
      } catch (err) {
        uiCtx.showToast(`保存失败: ${err.message}`, "error");
      } finally {
        saveNoteBtn.disabled = false;
      }
    });

    await loadStatus();
  }

  uiCtx.registerRoute("ical-agenda", {
    label: "日历日程",
    icon: "📅",
    render: renderIcalAgenda,
  });

  uiCtx.registerDashboardWidget({
    id: "ical-agenda-upcoming",
    title: "📅 日历日程概览",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">加载中…</div>`;
      try {
        const st = await uiCtx.api.get("status");
        const up = st.upcoming_events || [];
        const ext = st.imported_events || [];
        const listHtml = up.slice(0, 2)
          .map(
            (ev) => `<div style="font-size:12px;padding:3px 0;border-bottom:1px solid var(--color-border)">
              <span class="badge">${uiCtx.escapeHtml(ev.date || ev.start || "")}</span>
              <strong>${uiCtx.escapeHtml(ev.summary || ev.title || "")}</strong>
            </div>`
          )
          .join("");
        el.innerHTML = `
          <div style="display:flex;gap:12px;font-size:12px;margin-bottom:8px">
            <span>系统待办日程 <strong>${up.length}</strong></span>
            <span>导入外部日程 <strong>${ext.length}</strong></span>
          </div>
          ${listHtml || `<div style="font-size:12px;color:var(--color-text-muted)">近期无即将到期日程</div>`}
          <div style="margin-top:10px"><a href="#/ical-agenda" class="btn btn-sm btn-primary">管理日程与订阅 →</a></div>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      }
    },
  });
}
