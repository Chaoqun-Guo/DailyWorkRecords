export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  async function renderPage(container, { query } = {}) {
    const originProject = query?.get("project_id");
    let items = [];
    const selectedKeys = new Set();

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🔀 外部 Issue / 工单双向同步</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">拉取 GitHub / Gitea / GitLab Issues（含离线 JSON 导入）· 幂等映射为待办任务或问题单 · 一键回写关闭远端状态</div>
        </div>
        <button type="button" class="btn btn-sm" id="its-settings-btn">⚙️ 平台 Token 配置</button>
      </div>

      <label>新导入任务或问题的归属项目
        <select class="select" id="its-project"><option value="">不关联项目</option>
          ${(uiCtx.store.projects || []).map(p => `<option value="${esc(p.id)}" ${p.id === originProject ? "selected" : ""}>${esc(p.name)}</option>`).join("")}
        </select>
      </label>
      <div class="its-grid">
        <div class="card">
          <h3 class="card-title">1. 拉取远端或导入离线 Issue JSON</h3>
          <div class="its-form-row-1">
            <div class="form-group">
              <label class="form-label">平台</label>
              <select id="its-prov" class="select">
                <option value="github">GitHub</option>
                <option value="gitea">Gitea</option>
                <option value="gitlab">GitLab</option>
              </select>
            </div>
            <div class="form-group">
              <label class="form-label">仓库路径 (owner/repo)</label>
              <input id="its-repo" class="input" placeholder="例如：octocat/Hello-World" />
            </div>
          </div>
          <div class="its-form-row-2">
            <input id="its-base-url" class="input" placeholder="自定义实例地址（GitHub 留空默认官方）" />
            <select id="its-state" class="select">
              <option value="open">open</option>
              <option value="closed">closed</option>
              <option value="all">all</option>
            </select>
          </div>
          <button type="button" class="btn btn-primary btn-sm" id="its-fetch-btn" style="margin-bottom:14px">🌐 拉取远端 Issues</button>

          <div style="border-top:1px solid var(--color-border);padding-top:12px">
            <label class="form-label">离线演示 / 粘贴 JSON Issues 数组</label>
            <textarea id="its-json" class="textarea" rows="5" placeholder='[{"number": 101, "title": "示例Issue", "state": "open", "labels": ["bug"]}]'></textarea>
            <div style="display:flex;gap:8px;flex-wrap:wrap;justify-content:space-between;margin-top:8px">
              <button type="button" class="btn btn-sm" id="its-sample-btn">填入示例 JSON</button>
              <button type="button" class="btn btn-sm" id="its-json-btn">📥 解析导入 JSON</button>
            </div>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title" style="flex-wrap:wrap;gap:8px">
            <span>2. 已同步 Issue 列表 (<span id="its-count">0</span>)</span>
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              <button type="button" class="btn btn-sm" id="its-imp-tasks">全部导入为任务</button>
              <button type="button" class="btn btn-sm btn-danger" id="its-clear-btn">🗑️ 清空</button>
            </div>
          </h3>
          <div class="its-filter-bar" id="its-filter-bar">
            <input id="its-filter-q" type="search" class="input" placeholder="搜索 Issue 标题、Key 或正文…" />
            <select id="its-filter-state" class="select select-sm">
              <option value="">全部状态</option>
              <option value="open">open</option>
              <option value="closed">closed</option>
            </select>
            <select id="its-filter-prov" class="select select-sm">
              <option value="">全部平台</option>
              <option value="github">GitHub</option>
              <option value="gitea">Gitea</option>
              <option value="gitlab">GitLab</option>
            </select>
          </div>
          <div class="its-batch-bar">
            <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
              <input type="checkbox" id="its-sel-all" /> 全选 (<span id="its-sel-count">0</span>)
            </label>
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              <button type="button" class="btn btn-sm" id="its-batch-tasks" disabled>+ 批量转任务</button>
              <button type="button" class="btn btn-sm" id="its-batch-problems" disabled>+ 批量转故障</button>
              <button type="button" class="btn btn-sm btn-danger" id="its-batch-del" disabled>🗑️ 批量删除</button>
            </div>
          </div>
          <div id="its-list"><div style="font-size:13px;color:var(--color-text-muted)">加载中…</div></div>
        </div>
      </div>
    `;

    const filterQEl = container.querySelector("#its-filter-q");
    const filterStateEl = container.querySelector("#its-filter-state");
    const filterProvEl = container.querySelector("#its-filter-prov");
    const selAllEl = container.querySelector("#its-sel-all");
    const selCountEl = container.querySelector("#its-sel-count");
    const batchTasksBtn = container.querySelector("#its-batch-tasks");
    const batchProblemsBtn = container.querySelector("#its-batch-problems");
    const batchDelBtn = container.querySelector("#its-batch-del");

    container.querySelector("#its-settings-btn").onclick = () => {
      window.location.hash = "#/settings?plugin=issue-tracker-sync";
    };

    function syncBatchUi() {
      const visibleKeys = items.map((x) => x.ext_key);
      const checkedVis = visibleKeys.filter((k) => selectedKeys.has(k)).length;
      selCountEl.textContent = String(selectedKeys.size);
      batchTasksBtn.disabled = selectedKeys.size === 0;
      batchProblemsBtn.disabled = selectedKeys.size === 0;
      batchDelBtn.disabled = selectedKeys.size === 0;
      selAllEl.checked = visibleKeys.length > 0 && checkedVis === visibleKeys.length;
      selAllEl.indeterminate = checkedVis > 0 && checkedVis < visibleKeys.length;
    }

    function renderItems() {
      container.querySelector("#its-count").textContent = String(items.length);
      const listEl = container.querySelector("#its-list");
      if (!items.length) {
        listEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">暂无匹配 Issue，可从左侧拉取或点击「填入示例 JSON」测试导入</div>`;
        syncBatchUi();
        return;
      }
      listEl.innerHTML = items
        .map(
          (it) => `
            <div class="its-item">
              <div class="its-item-top">
                <div class="its-item-main">
                  <input type="checkbox" class="its-item-cb" data-key="${esc(it.ext_key)}" ${selectedKeys.has(it.ext_key) ? "checked" : ""} aria-label="选择 ${esc(it.ext_key)}" />
                  <span class="badge">${esc(it.remote_state)}</span>
                  <b style="font-size:13px">${esc(it.ext_key)} · ${esc(it.title)}</b>
                </div>
                <div style="display:flex;gap:6px;flex-wrap:wrap;flex-shrink:0">
                  <button type="button" class="btn btn-sm its-to-task" data-key="${esc(it.ext_key)}">${it.entity_id ? "🔄 同步任务" : "+ 转任务"}</button>
                  <button type="button" class="btn btn-sm its-close-remote" data-key="${esc(it.ext_key)}">回写关闭</button>
                </div>
              </div>
              ${it.entity_id ? `<div style="font-size:12px;color:var(--color-primary);margin-top:4px">已映射至 ${esc(it.entity_type)}: ${esc(it.entity_id.slice(0, 8))}…</div>` : ""}
            </div>
          `
        )
        .join("");

      listEl.querySelectorAll(".its-item-cb").forEach((cb) => {
        cb.onchange = () => {
          if (cb.checked) selectedKeys.add(cb.dataset.key);
          else selectedKeys.delete(cb.dataset.key);
          syncBatchUi();
        };
      });

      listEl.querySelectorAll(".its-to-task").forEach((b) => {
        b.onclick = async () => {
          try {
            const res = await uiCtx.api.post("import-issues", { keys: [b.dataset.key], target: "task", project_id: container.querySelector("#its-project").value || null });
            uiCtx.showToast(`导入完成（新增 ${res.created} / 更新 ${res.updated}）`, "success");
            await loadItems();
            await uiCtx.refreshLookups?.();
          } catch (err) {
            uiCtx.showToast(err.message || "导入为任务失败", "error");
          }
        };
      });

      listEl.querySelectorAll(".its-close-remote").forEach((b) => {
        b.onclick = async () => {
          const ok = await uiCtx.confirmDialog({
            title: "回写关闭远端 Issue",
            message: `确认将远端 Issue「${b.dataset.key}」的状态更新为 closed？`,
            confirmText: "确认回写",
            dangerLevel: "medium",
          });
          if (!ok) return;
          try {
            await uiCtx.api.post("push-status", { key: b.dataset.key, target_state: "closed" });
            uiCtx.showToast("已回写远端状态 closed", "success");
            await loadItems();
          } catch (err) {
            uiCtx.showToast(err.message || "回写失败（需配置有效远程仓库与 Token）", "error");
          }
        };
      });
      syncBatchUi();
    }

    async function loadItems() {
      const qs = new URLSearchParams();
      if (filterQEl.value.trim()) qs.set("q", filterQEl.value.trim());
      if (filterStateEl.value) qs.set("state", filterStateEl.value);
      if (filterProvEl.value) qs.set("provider", filterProvEl.value);
      const qStr = qs.toString();
      try {
        const res = await uiCtx.api.get(qStr ? `items?${qStr}` : "items");
        items = res?.items || [];
        if (res?.default_repo && !container.querySelector("#its-repo").value) {
          container.querySelector("#its-repo").value = res.default_repo;
        }
        renderItems();
      } catch (err) {
        uiCtx.showToast(err.message || "加载 Issue 列表失败", "error");
      }
    }

    filterQEl.oninput = () => loadItems();
    filterStateEl.onchange = () => loadItems();
    filterProvEl.onchange = () => loadItems();

    selAllEl.onchange = () => {
      items.forEach((it) => {
        if (selAllEl.checked) selectedKeys.add(it.ext_key);
        else selectedKeys.delete(it.ext_key);
      });
      renderItems();
    };

    const batchImport = async (target) => {
      const keys = Array.from(selectedKeys);
      if (!keys.length) return;
      try {
        const res = await uiCtx.api.post("import-issues", { keys, target, project_id: container.querySelector("#its-project").value || null });
        uiCtx.showToast(`批量同步完成（新增 ${res.created} / 更新 ${res.updated}）`, "success");
        await loadItems();
        await uiCtx.refreshLookups?.();
      } catch (err) {
        uiCtx.showToast(err.message || "批量导入失败", "error");
      }
    };
    batchTasksBtn.onclick = () => batchImport("task");
    batchProblemsBtn.onclick = () => batchImport("problem");
    batchDelBtn.onclick = async () => {
      const keys = Array.from(selectedKeys);
      if (!keys.length) return;
      const ok = await uiCtx.confirmDialog({
        title: "批量删除缓存 Issue",
        message: `确认从本地缓存移除选中的 ${keys.length} 条 Issue？`,
        confirmText: `确认删除 (${keys.length})`,
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        const res = await uiCtx.api.post("items/batch", { keys, action: "delete" });
        keys.forEach((k) => selectedKeys.delete(k));
        uiCtx.showToast(`已移除 ${res.deleted || 0} 条缓存 Issue`, "success");
        await loadItems();
      } catch (err) {
        uiCtx.showToast(err.message || "批量删除失败", "error");
      }
    };

    container.querySelector("#its-fetch-btn").onclick = async () => {
      const repo = container.querySelector("#its-repo").value.trim();
      if (!repo) {
        uiCtx.showToast("请输入 owner/repo", "error");
        return;
      }
      try {
        const res = await uiCtx.api.post("fetch", {
          provider: container.querySelector("#its-prov").value,
          repo,
          api_base_url: container.querySelector("#its-base-url").value.trim(),
          state: container.querySelector("#its-state").value,
        });
        items = res?.items || [];
        renderItems();
        uiCtx.showToast(`已拉取 ${res.fetched} 条 Issues`, "success");
      } catch (err) {
        uiCtx.showToast(err.message || "拉取失败", "error");
      }
    };

    container.querySelector("#its-sample-btn").onclick = () => {
      container.querySelector("#its-json").value = JSON.stringify(
        [
          { number: 101, title: "优化大文件切片上传并发控制", state: "open", labels: ["P1", "enhancement"] },
          { number: 102, title: "修复移动端暗色主题表格边框对比度", state: "open", labels: ["bug"] },
        ],
        null,
        2
      );
    };

    container.querySelector("#its-json-btn").onclick = async () => {
      const raw = container.querySelector("#its-json").value.trim();
      if (!raw) {
        uiCtx.showToast("请先输入或填入示例 JSON", "warning");
        return;
      }
      try {
        const res = await uiCtx.api.post("import-json", {
          repo: container.querySelector("#its-repo").value.trim() || "local/demo",
          raw_json: raw,
        });
        items = res?.items || [];
        renderItems();
        uiCtx.showToast(`已载入 ${items.length} 条 Issues`, "success");
      } catch (err) {
        uiCtx.showToast(err.message || "JSON 导入失败", "error");
      }
    };

    container.querySelector("#its-imp-tasks").onclick = async () => {
      if (!items.length) return;
      try {
        const res = await uiCtx.api.post("import-issues", {
          project_id: container.querySelector("#its-project").value || null,
          keys: items.map((x) => x.ext_key),
          target: "task",
        });
        uiCtx.showToast(`批量同步完成（新增 ${res.created} / 更新 ${res.updated}）`, "success");
        await loadItems();
        await uiCtx.refreshLookups?.();
      } catch (err) {
        uiCtx.showToast(err.message || "全部导入失败", "error");
      }
    };

    container.querySelector("#its-clear-btn").onclick = async () => {
      const ok = await uiCtx.confirmDialog({
        title: "清空 Issue 同步缓存",
        message: "确认清空所有已同步的外部 Issue 本地缓存吗？",
        confirmText: "确认清空",
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        await uiCtx.api.del("items");
        selectedKeys.clear();
        await loadItems();
        uiCtx.showToast("已清空 Issue 同步缓存", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "清空失败", "error");
      }
    };

    await loadItems();
  }

  async function renderWidget(bodyEl) {
    try {
      const res = await uiCtx.api.get("items");
      bodyEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <span class="badge">已缓存 Issue ${Number(res?.total || 0)} 条</span>
          <a href="#/issue-tracker-sync" class="btn btn-sm btn-primary">打开同步中心</a>
        </div>
      `;
    } catch (err) {
      bodyEl.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
    }
  }

  uiCtx.registerRoute("issue-tracker-sync", { label: "Issue同步", icon: "🔀", render: renderPage });
  uiCtx.registerDashboardWidget({ id: "issue-tracker-sync-widget", title: "🔀 外部 Issue 同步", defaultHidden: true, render: renderWidget });
}
