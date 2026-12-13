export function register(uiCtx) {
  const esc = uiCtx.escapeHtml;

  const ENTITY_LABELS = {
    record: "工作记录",
    knowledge: "知识文档",
    problem: "问题排查",
  };

  const SEVERITY_LABELS = {
    critical: "CRITICAL 危急",
    high: "HIGH 高危",
    medium: "MEDIUM 中危",
  };

  const FIELD_LABELS = {
    title: "标题",
    content: "正文",
    phenomenon: "问题现象",
    root_cause: "根因分析",
    solution: "解决方案",
  };

  async function copyToClipboard(text) {
    if (!text) return false;
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (_) {
        // Fallback below
      }
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (_) {
      ok = false;
    }
    document.body.removeChild(ta);
    return ok;
  }

  async function renderSecretRedactor(container) {
    const state = {
      severity: "all",
      entityType: "all",
      maskStyle: "placeholder",
      scanPii: null,
      scanInternalNet: null,
      activeTab: "findings", // findings | history
      page: 1,
      pageSize: 15,
      historyPage: 1,
      historyPageSize: 15,
      scanData: null,
      historyData: null,
      textCheckData: null,
      searchQuery: "",
      scanning: false,
      checkingText: false,
    };

    container.innerHTML = `
      <div class="page-header sr-page-header">
        <div>
          <h1 class="page-title">🛡️ 代码文档敏感信息体检与脱敏</h1>
          <div class="sr-subtitle">扫描工作记录、知识文档与问题单中的密钥、Token、数据库连接串、内网 IP 与隐私信息，支持掩码预览与一键脱敏</div>
        </div>
        <div class="sr-header-actions">
          <label class="sr-inline-label">
            脱敏风格
            <select id="sr-mask-style" class="select sr-select">
              <option value="placeholder">占位符 [REDACTED:...]</option>
              <option value="stars">星号掩码 sk-****abcd</option>
            </select>
          </label>
          <button type="button" class="btn btn-primary btn-sm" id="sr-scan-btn">🔍 全库安全扫描</button>
        </div>
      </div>

      <div class="sr-summary-grid" id="sr-summary-grid">
        <div class="card sr-stat-card" data-sr-sev="all">
          <div class="sr-stat-label">已扫描实体</div>
          <div class="sr-stat-value" id="sr-stat-entities">--</div>
        </div>
        <div class="card sr-stat-card is-clickable active" data-sr-sev="all">
          <div class="sr-stat-label">总隐患数</div>
          <div class="sr-stat-value" id="sr-stat-total">--</div>
        </div>
        <div class="card sr-stat-card is-clickable sr-stat-critical" data-sr-sev="critical">
          <div class="sr-stat-label">Critical 危急</div>
          <div class="sr-stat-value" id="sr-stat-critical">--</div>
        </div>
        <div class="card sr-stat-card is-clickable sr-stat-high" data-sr-sev="high">
          <div class="sr-stat-label">High 高危</div>
          <div class="sr-stat-value" id="sr-stat-high">--</div>
        </div>
        <div class="card sr-stat-card is-clickable sr-stat-medium" data-sr-sev="medium">
          <div class="sr-stat-label">Medium 中危</div>
          <div class="sr-stat-value" id="sr-stat-medium">--</div>
        </div>
      </div>

      <div class="card sr-main-card">
        <div class="sr-toolbar">
          <div class="sr-tabs">
            <button type="button" class="btn btn-sm btn-primary" data-sr-tab="findings">🚨 隐患清单</button>
            <button type="button" class="btn btn-sm" data-sr-tab="history">📜 脱敏审计日志</button>
            <input id="sr-search-q" type="search" class="input" placeholder="筛选文档标题、规则或片段…" style="width:200px;max-width:100%" />
            <button type="button" class="btn btn-sm btn-danger hidden" id="sr-clear-history-btn">🗑️ 清空审计日志</button>
          </div>
          <div class="sr-filters" id="sr-filters-bar">
            <select id="sr-severity-filter" class="select sr-select" aria-label="严重等级筛选">
              <option value="all">全部等级</option>
              <option value="critical">Critical 危急</option>
              <option value="high">High 高危</option>
              <option value="medium">Medium 中危</option>
            </select>
            <select id="sr-entity-filter" class="select sr-select" aria-label="来源类型筛选">
              <option value="all">全部来源</option>
              <option value="record">工作记录</option>
              <option value="knowledge">知识文档</option>
              <option value="problem">问题排查</option>
            </select>
            <label class="sr-toggle-chip">
              <input type="checkbox" id="sr-opt-pii" checked />
              <span>PII 隐私</span>
            </label>
            <label class="sr-toggle-chip">
              <input type="checkbox" id="sr-opt-net" checked />
              <span>内网 IP</span>
            </label>
          </div>
        </div>

        <div id="sr-panel-body" class="sr-panel-body">
          <div class="sr-empty">正在扫描工作库敏感信息…</div>
        </div>
        <div id="sr-pagination"></div>
      </div>

      <div class="card sr-checker-card">
        <div class="sr-checker-header">
          <div>
            <h3 class="card-title" style="margin-bottom:4px">🧪 文本/代码粘贴检测与脱敏器</h3>
            <div class="sr-subtitle">粘贴任意代码、日志、配置文件或文档片段，离线实时检测敏感信息并生成安全可分享的脱敏文本</div>
          </div>
          <div class="sr-checker-actions">
            <button type="button" class="btn btn-sm" id="sr-fill-sample-btn">✨ 填入示例</button>
            <button type="button" class="btn btn-sm" id="sr-clear-text-btn">🧹 清空</button>
            <button type="button" class="btn btn-primary btn-sm" id="sr-check-text-btn">🔎 检测并脱敏</button>
          </div>
        </div>

        <div class="sr-checker-grid">
          <div class="sr-checker-col">
            <label class="sr-field-label" for="sr-text-input">待检测文本 / 代码</label>
            <textarea
              id="sr-text-input"
              class="textarea sr-textarea"
              rows="8"
              placeholder="在此粘贴包含 API Key、数据库连接串、Token、内网 IP 或手机号的文本或代码…"
            ></textarea>
          </div>
          <div class="sr-checker-col">
            <div class="sr-output-head">
              <label class="sr-field-label" for="sr-text-output">脱敏后输出</label>
              <button type="button" class="btn btn-sm" id="sr-copy-output-btn" disabled>📋 复制脱敏后文本</button>
            </div>
            <textarea
              id="sr-text-output"
              class="textarea sr-textarea sr-textarea-readonly"
              rows="8"
              readonly
              placeholder="点击「检测并脱敏」后将在此生成脱敏结果…"
            ></textarea>
          </div>
        </div>

        <div id="sr-text-findings" class="sr-text-findings"></div>
      </div>
    `;

    const scanBtn = container.querySelector("#sr-scan-btn");
    const maskStyleSelect = container.querySelector("#sr-mask-style");
    const severityFilter = container.querySelector("#sr-severity-filter");
    const entityFilter = container.querySelector("#sr-entity-filter");
    const optPii = container.querySelector("#sr-opt-pii");
    const optNet = container.querySelector("#sr-opt-net");
    const filtersBar = container.querySelector("#sr-filters-bar");
    const searchInput = container.querySelector("#sr-search-q");
    const clearHistoryBtn = container.querySelector("#sr-clear-history-btn");
    const panelBody = container.querySelector("#sr-panel-body");
    const paginationEl = container.querySelector("#sr-pagination");

    const textInput = container.querySelector("#sr-text-input");
    const textOutput = container.querySelector("#sr-text-output");
    const checkTextBtn = container.querySelector("#sr-check-text-btn");
    const fillSampleBtn = container.querySelector("#sr-fill-sample-btn");
    const clearTextBtn = container.querySelector("#sr-clear-text-btn");
    const copyOutputBtn = container.querySelector("#sr-copy-output-btn");
    const textFindingsEl = container.querySelector("#sr-text-findings");

    function updateSummaryCards() {
      const sum = state.scanData?.summary || {};
      container.querySelector("#sr-stat-entities").textContent = String(sum.scanned_entities ?? 0);
      container.querySelector("#sr-stat-total").textContent = String(sum.findings_count ?? 0);
      container.querySelector("#sr-stat-critical").textContent = String(sum.critical_count ?? 0);
      container.querySelector("#sr-stat-high").textContent = String(sum.high_count ?? 0);
      container.querySelector("#sr-stat-medium").textContent = String(sum.medium_count ?? 0);

      container.querySelectorAll(".sr-stat-card.is-clickable").forEach((card) => {
        card.classList.toggle("active", card.dataset.srSev === state.severity);
      });
    }

    function syncTabs() {
      container.querySelectorAll("[data-sr-tab]").forEach((btn) => {
        btn.classList.toggle("btn-primary", btn.dataset.srTab === state.activeTab);
      });
      filtersBar.classList.toggle("sr-hidden", state.activeTab !== "findings");
      if (clearHistoryBtn) {
        clearHistoryBtn.classList.toggle("hidden", state.activeTab !== "history");
      }
    }

    function renderFindingsPanel() {
      syncTabs();
      const data = state.scanData;
      if (!data) {
        panelBody.innerHTML = `<div class="sr-empty">暂无扫描数据</div>`;
        paginationEl.innerHTML = "";
        return;
      }

      const items = data.items || [];
      if (!items.length) {
        const msg =
          (data.summary?.findings_count || 0) === 0
            ? "✨ 未检测到明文密钥、Token、内网 IP 或个人隐私信息，当前工作库安全状态良好！"
            : "当前筛选条件下无匹配的安全隐患。";
        panelBody.innerHTML = `<div class="sr-clean">${esc(msg)}</div>`;
        paginationEl.innerHTML = "";
        return;
      }

      panelBody.innerHTML = items
        .map((item) => {
          const sevCls = `sr-sev-${esc(item.severity)}`;
          const sevLabel = SEVERITY_LABELS[item.severity] || item.severity;
          const etypeLabel = ENTITY_LABELS[item.entity_type] || item.entity_type;
          const fieldLabel = FIELD_LABELS[item.field] || item.field;
          const lineInfo = item.line > 0 ? `第 ${item.line} 行` : fieldLabel;
          const actionHtml = item.can_auto_redact
            ? `<button type="button" class="btn btn-sm btn-primary sr-redact-btn" data-etype="${esc(item.entity_type)}" data-eid="${esc(item.entity_id)}" data-etitle="${esc(item.entity_title)}">🧹 一键脱敏修复</button>`
            : `<span class="badge sr-readonly-badge" title="问题单当前为只读权限，请前往问题单手动处理">只读</span>
               <a class="btn btn-sm" href="${esc(item.href)}">前往问题单 →</a>`;

          return `
            <div class="sr-finding-row">
              <div class="sr-finding-main">
                <div class="sr-finding-meta">
                  <span class="sr-sev-badge ${sevCls}">${esc(sevLabel)}</span>
                  <span class="sr-rule-name">${esc(item.rule_name)}</span>
                  <span class="badge">${esc(etypeLabel)}</span>
                  <span class="sr-loc-tag">${esc(fieldLabel)} · ${esc(lineInfo)}</span>
                </div>
                <div class="sr-finding-title">
                  <a href="${esc(item.href)}" class="sr-entity-link">${esc(item.entity_title)}</a>
                  <span class="sr-masked-inline">掩码预览：<code>${esc(item.masked_value)}</code></span>
                </div>
                <pre class="sr-snippet"><code>${esc(item.snippet)}</code></pre>
              </div>
              <div class="sr-finding-actions">
                ${actionHtml}
              </div>
            </div>
          `;
        })
        .join("");

      panelBody.querySelectorAll(".sr-redact-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const etype = btn.dataset.etype;
          const eid = btn.dataset.eid;
          const etitle = btn.dataset.etitle || eid;
          const styleDesc =
            state.maskStyle === "stars" ? "星号掩码 (如 sk-****abcd)" : "安全占位符 (如 [REDACTED:...])";
          const confirmed = await uiCtx.confirmDialog({
            title: "确认执行一键脱敏修复",
            message: `将对「${etitle}」中的所有命中敏感信息使用「${styleDesc}」进行不可逆替换（系统会自动保留旧版本快照）。确认继续吗？`,
            confirmText: "立即脱敏修复",
            dangerLevel: "high",
          });
          if (!confirmed) return;

          btn.disabled = true;
          btn.textContent = "⏳ 脱敏中…";
          try {
            const res = await uiCtx.api.post("redact-entity", {
              entity_type: etype,
              entity_id: eid,
              mask_style: state.maskStyle,
              scan_pii: state.scanPii,
              scan_internal_net: state.scanInternalNet,
            });
            if (res.updated) {
              uiCtx.showToast(`已完成脱敏：共替换 ${res.redacted_count} 处敏感信息`, "success");
            } else {
              uiCtx.showToast("未发现需要脱敏的敏感信息", "info");
            }
            await runScan(state.page);
            if (state.historyData) {
              await loadHistory(1);
            }
          } catch (err) {
            uiCtx.showToast(`脱敏修复失败: ${err.message}`, "error");
            btn.disabled = false;
            btn.textContent = "🧹 一键脱敏修复";
          }
        });
      });

      uiCtx.renderPagination(paginationEl, {
        page: data.page || 1,
        pageSize: data.page_size || state.pageSize,
        total: data.total || 0,
        onPageChange: (nextPage) => runScan(nextPage),
      });
    }

    function renderHistoryPanel() {
      syncTabs();
      const data = state.historyData;
      if (!data) {
        panelBody.innerHTML = `<div class="sr-empty">正在加载审计日志…</div>`;
        paginationEl.innerHTML = "";
        return;
      }

      const items = data.items || [];
      if (!items.length) {
        panelBody.innerHTML = `<div class="sr-empty">暂无脱敏审计记录，执行「一键脱敏修复」后将自动留痕。</div>`;
        paginationEl.innerHTML = "";
        return;
      }

      panelBody.innerHTML = items
        .map((it) => {
          const etypeLabel = ENTITY_LABELS[it.entity_type] || it.entity_type;
          const styleLabel = it.mask_style === "stars" ? "星号掩码" : "占位符";
          const rulesHtml = (it.rules_matched || [])
            .map((r) => `<span class="badge">${esc(r)}</span>`)
            .join("");
          return `
            <div class="sr-history-row">
              <div class="sr-history-main">
                <div class="sr-finding-meta">
                  <span class="sr-sev-badge sr-sev-${esc(it.max_severity || "medium")}">${esc(SEVERITY_LABELS[it.max_severity] || "已脱敏")}</span>
                  <span class="badge">${esc(etypeLabel)}</span>
                  <span class="badge">${esc(styleLabel)}</span>
                  <span class="sr-loc-tag">脱敏 ${Number(it.redacted_count || 0)} 处</span>
                  <span class="sr-loc-tag">${esc(uiCtx.formatTimeShort(it.redacted_at || ""))}</span>
                </div>
                <div class="sr-finding-title">
                  <a href="${esc(it.href || "#/")}" class="sr-entity-link">${esc(it.entity_title || it.entity_id)}</a>
                </div>
                <div class="sr-history-rules">${rulesHtml}</div>
              </div>
              <a class="btn btn-sm" href="${esc(it.href || "#/")}">查看文档 →</a>
            </div>
          `;
        })
        .join("");

      uiCtx.renderPagination(paginationEl, {
        page: data.page || 1,
        pageSize: data.page_size || state.historyPageSize,
        total: data.total || 0,
        onPageChange: (nextPage) => loadHistory(nextPage),
      });
    }

    async function runScan(targetPage = 1) {
      state.page = Math.max(1, targetPage);
      state.scanning = true;
      scanBtn.disabled = true;
      scanBtn.textContent = "⏳ 扫描中…";

      const params = new URLSearchParams({
        severity: state.severity,
        entity_type: state.entityType,
        page: String(state.page),
        page_size: String(state.pageSize),
      });
      if (state.searchQuery) params.set("q", state.searchQuery);
      if (state.scanPii !== null) params.set("scan_pii", String(state.scanPii));
      if (state.scanInternalNet !== null) params.set("scan_internal_net", String(state.scanInternalNet));

      try {
        const res = await uiCtx.api.get(`scan?${params.toString()}`);
        state.scanData = res;
        if (state.scanPii === null && res.config) {
          state.scanPii = Boolean(res.config.scan_pii);
          optPii.checked = state.scanPii;
        }
        if (state.scanInternalNet === null && res.config) {
          state.scanInternalNet = Boolean(res.config.scan_internal_net);
          optNet.checked = state.scanInternalNet;
        }
        updateSummaryCards();
        if (state.activeTab === "findings") {
          renderFindingsPanel();
        }
      } catch (err) {
        if (state.activeTab === "findings") {
          panelBody.innerHTML = `<div class="sr-empty" style="color:var(--color-danger)">扫描失败: ${esc(err.message)}</div>`;
        }
        uiCtx.showToast(`安全扫描失败: ${err.message}`, "error");
      } finally {
        state.scanning = false;
        scanBtn.disabled = false;
        scanBtn.textContent = "🔍 全库安全扫描";
      }
    }

    async function loadHistory(targetPage = 1) {
      state.historyPage = Math.max(1, targetPage);
      try {
        const params = new URLSearchParams({
          page: String(state.historyPage),
          page_size: String(state.historyPageSize),
        });
        if (state.searchQuery) params.set("q", state.searchQuery);
        state.historyData = await uiCtx.api.get(`history?${params.toString()}`);
        if (state.activeTab === "history") {
          renderHistoryPanel();
        }
      } catch (err) {
        if (state.activeTab === "history") {
          panelBody.innerHTML = `<div class="sr-empty" style="color:var(--color-danger)">加载日志失败: ${esc(err.message)}</div>`;
        }
        uiCtx.showToast(`加载脱敏日志失败: ${err.message}`, "error");
      }
    }

    function renderTextCheckResult() {
      const res = state.textCheckData;
      if (!res) {
        textOutput.value = "";
        copyOutputBtn.disabled = true;
        textFindingsEl.innerHTML = "";
        return;
      }

      textOutput.value = res.redacted_text || "";
      copyOutputBtn.disabled = !res.redacted_text;

      const list = res.findings || [];
      if (!list.length) {
        textFindingsEl.innerHTML = `<div class="sr-clean">✨ 未在该文本片段中发现敏感信息，可直接安全分享。</div>`;
        return;
      }

      textFindingsEl.innerHTML = `
        <div class="sr-text-findings-head">
          <span>共检出 <strong>${list.length}</strong> 处潜在敏感信息（以下仅展示掩码预览）：</span>
        </div>
        <div class="sr-text-findings-list">
          ${list
            .map(
              (f) => `
            <div class="sr-text-finding-item">
              <span class="sr-sev-badge sr-sev-${esc(f.severity)}">${esc(f.severity.toUpperCase())}</span>
              <span class="sr-rule-name">${esc(f.rule_name)}</span>
              <span class="sr-loc-tag">第 ${f.line} 行</span>
              <code>${esc(f.masked_value)}</code>
            </div>
          `
            )
            .join("")}
        </div>
      `;
    }

    async function runTextCheck() {
      const raw = textInput.value;
      if (!raw || !raw.trim()) {
        uiCtx.showToast("请先输入或粘贴需要检测的文本", "warning");
        return;
      }
      checkTextBtn.disabled = true;
      checkTextBtn.textContent = "⏳ 检测中…";
      try {
        state.textCheckData = await uiCtx.api.post("text-check", {
          text: raw,
          mask_style: state.maskStyle,
          scan_pii: state.scanPii,
          scan_internal_net: state.scanInternalNet,
        });
        renderTextCheckResult();
        const cnt = state.textCheckData.findings_count || 0;
        uiCtx.showToast(
          cnt > 0 ? `检测完成：发现并脱敏 ${cnt} 处敏感信息` : "检测完成：未发现敏感信息",
          cnt > 0 ? "success" : "info"
        );
      } catch (err) {
        uiCtx.showToast(`文本检测失败: ${err.message}`, "error");
      } finally {
        checkTextBtn.disabled = false;
        checkTextBtn.textContent = "🔎 检测并脱敏";
      }
    }

    maskStyleSelect.addEventListener("change", () => {
      state.maskStyle = maskStyleSelect.value;
      if (textInput.value.trim() && state.textCheckData) {
        runTextCheck();
      }
    });

    severityFilter.addEventListener("change", () => {
      state.severity = severityFilter.value;
      runScan(1);
    });

    entityFilter.addEventListener("change", () => {
      state.entityType = entityFilter.value;
      runScan(1);
    });

    optPii.addEventListener("change", () => {
      state.scanPii = optPii.checked;
      runScan(1);
    });

    optNet.addEventListener("change", () => {
      state.scanInternalNet = optNet.checked;
      runScan(1);
    });

    if (searchInput) {
      let srTimer = null;
      searchInput.addEventListener("input", () => {
        clearTimeout(srTimer);
        srTimer = setTimeout(() => {
          state.searchQuery = searchInput.value.trim();
          if (state.activeTab === "findings") runScan(1);
          else loadHistory(1);
        }, 220);
      });
    }

    if (clearHistoryBtn) {
      clearHistoryBtn.addEventListener("click", async () => {
        const ok = await uiCtx.confirmDialog({
          title: "清空脱敏审计日志",
          message: "确定清空全部脱敏历史审计日志？（不会还原已脱敏的文档内容）",
          confirmText: "清空日志",
          dangerLevel: "medium",
        });
        if (!ok) return;
        try {
          await uiCtx.api.del("history");
          await loadHistory(1);
          uiCtx.showToast("脱敏审计日志已清空", "success");
        } catch (err) {
          uiCtx.showToast(err.message || "清空审计日志失败", "error");
        }
      });
    }

    container.querySelectorAll(".sr-stat-card.is-clickable").forEach((card) => {
      card.addEventListener("click", () => {
        const nextSev = card.dataset.srSev || "all";
        state.severity = nextSev;
        severityFilter.value = nextSev;
        state.activeTab = "findings";
        runScan(1);
      });
    });

    container.querySelectorAll("[data-sr-tab]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        state.activeTab = btn.dataset.srTab;
        if (state.activeTab === "findings") {
          renderFindingsPanel();
        } else {
          syncTabs();
          await loadHistory(state.historyPage);
        }
      });
    });

    scanBtn.addEventListener("click", () => runScan(1));
    checkTextBtn.addEventListener("click", runTextCheck);

    fillSampleBtn.addEventListener("click", () => {
      textInput.value = [
        "# 示例配置（仅用于脱敏演示）",
        'OPENAI_API_KEY="sk-demoFakeKey000000001234"',
        "DATABASE_URL=postgres://admin:DemoPass123!@10.20.30.40:5432/worklog",
        "CONTACT_PHONE=13800138000",
        "CONTACT_EMAIL=dev_user@example.com",
      ].join("\n");
      runTextCheck();
    });

    clearTextBtn.addEventListener("click", () => {
      textInput.value = "";
      state.textCheckData = null;
      renderTextCheckResult();
    });

    copyOutputBtn.addEventListener("click", async () => {
      const ok = await copyToClipboard(textOutput.value);
      uiCtx.showToast(ok ? "已复制脱敏后的文本" : "复制失败，请手动全选复制", ok ? "success" : "warning");
    });

    await runScan(1);
  }

  uiCtx.registerRoute("secret-redactor", {
    label: "敏感信息体检",
    icon: "🛡️",
    render: renderSecretRedactor,
  });

  uiCtx.registerDashboardWidget({
    id: "secret-widget",
    title: "🛡️ 敏感信息安全体检",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">正在扫描敏感信息…</div>`;
      try {
        const res = await uiCtx.api.get("scan?page=1&page_size=5");
        const sum = res.summary || {};
        const total = Number(sum.findings_count || 0);
        const crit = Number(sum.critical_count || 0);
        const high = Number(sum.high_count || 0);
        const med = Number(sum.medium_count || 0);
        const badgeColor =
          crit > 0 ? "var(--color-danger)" : total > 0 ? "var(--color-warning)" : "var(--color-success)";

        el.innerHTML = `
          <div style="display:flex;gap:12px;align-items:baseline;margin-bottom:8px;font-size:13px">
            <span>已扫描 <strong>${Number(sum.scanned_entities || 0)}</strong> 篇</span>
            <span>潜在隐患 <strong style="color:${badgeColor}">${total}</strong> 处</span>
          </div>
          <div style="font-size:12px;color:var(--color-text-muted);margin-bottom:10px">
            Critical ${crit} · High ${high} · Medium ${med}
          </div>
          <a href="#/secret-redactor" class="btn btn-sm btn-primary">进入安全体检 →</a>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${esc(err.message)}</div>`;
      }
    },
  });

  const inspectEntitySecrets = async (entityType, entity) => {
    const rawParts =
      entityType === "problem"
        ? [entity?.title, entity?.phenomenon, entity?.root_cause, entity?.solution]
        : [entity?.title, entity?.content];
    const combined = rawParts.filter(Boolean).join("\n\n").trim();
    if (!combined) {
      uiCtx.showToast("当前条目正文为空，无需脱敏检查", "info");
      return;
    }
    try {
      const res = await uiCtx.api.post("text-check", { text: combined, mask_style: "placeholder" });
      const list = res.findings || [];
      const canAutoRedact = (entityType === "record" || entityType === "knowledge") && entity?.id && list.length > 0;
      uiCtx.openModal({
        title: `🛡️ 敏感信息检查 (${list.length} 处命中)`,
        bodyHtml: list.length
          ? `<div style="font-size:13px;margin-bottom:8px">发现以下潜在密钥/敏感凭证（仅展示脱敏掩码）：</div>
             <div style="display:flex;flex-direction:column;gap:6px;max-height:260px;overflow-y:auto">
               ${list
                 .map(
                   (f) => `<div style="font-size:12px;padding:6px 8px;border:1px solid var(--color-border);border-radius:6px">
                     <span class="badge">${esc(f.severity || "high")}</span>
                     <strong>${esc(f.rule_name)}</strong> · 第 ${Number(f.line || 1)} 行 · <code>${esc(f.masked_value)}</code>
                   </div>`
                 )
                 .join("")}
             </div>`
          : `<div style="font-size:13px;color:var(--color-success)">✨ 未检测到泄露的密钥、令牌或敏感 PII，可以安全分享。</div>`,
        footerHtml: `
          ${canAutoRedact ? `<button type="button" class="btn btn-sm btn-primary" id="sr-ent-redact">🔒 一键就地脱敏保存</button>` : ""}
          <button type="button" class="btn btn-sm" id="sr-ent-close">关闭</button>
        `,
        onMount: (box, close) => {
          box.querySelector("#sr-ent-close").onclick = close;
          const actBtn = box.querySelector("#sr-ent-redact");
          if (actBtn) {
            actBtn.onclick = async () => {
              const ok = await uiCtx.confirmDialog({
                title: "确认就地脱敏保存",
                message: `确定将当前条目中检测到的 ${list.length} 处敏感信息替换为占位符？系统会自动保留旧版本快照。`,
                confirmText: "脱敏保存",
                dangerLevel: "high",
              });
              if (!ok) return;
              actBtn.disabled = true;
              try {
                const r = await uiCtx.api.post("redact-entity", {
                  entity_type: entityType,
                  entity_id: entity.id,
                  mask_style: "placeholder",
                });
                uiCtx.showToast(`已就地脱敏替换 ${r.redacted_count || 0} 处敏感信息`, "success");
                close();
              } catch (err) {
                uiCtx.showToast(err.message || "脱敏保存失败", "error");
                actBtn.disabled = false;
              }
            };
          }
        },
      });
    } catch (err) {
      uiCtx.showToast(err.message || "敏感信息扫描失败", "error");
    }
  };

  uiCtx.registerEntityAction("record", {
    id: "scan-secrets",
    label: "🛡️ 脱敏检查",
    title: "检测并就地脱敏当前工作记录中的密钥或隐私信息",
    onClick: (rec) => inspectEntitySecrets("record", rec),
  });
  uiCtx.registerEntityAction("knowledge", {
    id: "scan-secrets",
    label: "🛡️ 脱敏检查",
    title: "检测并就地脱敏当前知识文档中的密钥或隐私信息",
    onClick: (art) => inspectEntitySecrets("knowledge", art),
  });
  uiCtx.registerEntityAction("problem", {
    id: "scan-secrets",
    label: "🛡️ 脱敏检查",
    title: "扫描当前问题记录中是否包含敏感凭证",
    onClick: (prob) => inspectEntitySecrets("problem", prob),
  });
}
