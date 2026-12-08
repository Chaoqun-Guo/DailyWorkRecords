export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  async function renderPage(container) {
    let items = [];

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🔀 外部 Issue / 工单双向同步</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">拉取 GitHub / Gitea / GitLab Issues（含离线 JSON 导入）· 幂等映射为待办任务或问题单 · 一键回写关闭远端状态</div>
        </div>
        <button type="button" class="btn btn-sm" id="its-settings-btn">⚙️ 平台 Token 配置</button>
      </div>

      <div class="its-grid">
        <div class="card">
          <h3 class="card-title">1. 拉取远端或导入离线 Issue JSON</h3>
          <div style="display:grid;grid-template-columns:120px 1fr;gap:8px;margin-bottom:8px">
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
          <div style="display:grid;grid-template-columns:1fr 110px;gap:8px;margin-bottom:10px">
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
            <div style="display:flex;gap:8px;justify-content:space-between;margin-top:8px">
              <button type="button" class="btn btn-sm" id="its-sample-btn">填入示例 JSON</button>
              <button type="button" class="btn btn-sm" id="its-json-btn">📥 解析导入 JSON</button>
            </div>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>2. 已同步 Issue 列表 (<span id="its-count">0</span>)</span>
            <div style="display:flex;gap:6px">
              <button type="button" class="btn btn-sm" id="its-imp-tasks">全部导入为任务</button>
              <button type="button" class="btn btn-sm" id="its-clear-btn">🗑️ 清空</button>
            </div>
          </h3>
          <div id="its-list"><div style="font-size:13px;color:var(--color-text-muted)">加载中…</div></div>
        </div>
      </div>
    `;

    container.querySelector("#its-settings-btn").onclick = () => {
      window.location.hash = "#/settings";
    };

    function renderItems() {
      container.querySelector("#its-count").textContent = String(items.length);
      const listEl = container.querySelector("#its-list");
      if (!items.length) {
        listEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">暂无已同步 Issue，可从左侧拉取或点击「填入示例 JSON」测试导入</div>`;
        return;
      }
      listEl.innerHTML = items
        .map(
          (it) => `
            <div class="its-item">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
                <div>
                  <span class="badge">${esc(it.remote_state)}</span>
                  <b style="margin-left:6px;font-size:13px">${esc(it.ext_key)} · ${esc(it.title)}</b>
                </div>
                <div style="display:flex;gap:6px">
                  <button type="button" class="btn btn-sm its-to-task" data-key="${esc(it.ext_key)}">${it.entity_id ? "🔄 同步任务" : "+ 转任务"}</button>
                  <button type="button" class="btn btn-sm its-close-remote" data-key="${esc(it.ext_key)}">回写关闭</button>
                </div>
              </div>
              ${it.entity_id ? `<div style="font-size:12px;color:var(--color-primary);margin-top:4px">已映射至 ${esc(it.entity_type)}: ${esc(it.entity_id.slice(0, 8))}…</div>` : ""}
            </div>
          `
        )
        .join("");

      listEl.querySelectorAll(".its-to-task").forEach((b) => {
        b.onclick = async () => {
          const res = await uiCtx.api.post("import-issues", { keys: [b.dataset.key], target: "task" });
          uiCtx.showToast(`导入完成（新增 ${res.created} / 更新 ${res.updated}）`, "success");
          await loadItems();
          await uiCtx.refreshLookups?.();
        };
      });

      listEl.querySelectorAll(".its-close-remote").forEach((b) => {
        b.onclick = async () => {
          try {
            await uiCtx.api.post("push-status", { key: b.dataset.key, target_state: "closed" });
            uiCtx.showToast("已回写远端状态 closed", "success");
            await loadItems();
          } catch (err) {
            uiCtx.showToast(err.message || "回写失败（需配置有效远程仓库与 Token）", "error");
          }
        };
      });
    }

    async function loadItems() {
      const res = await uiCtx.api.get("items");
      items = res?.items || [];
      if (res?.default_repo && !container.querySelector("#its-repo").value) {
        container.querySelector("#its-repo").value = res.default_repo;
      }
      renderItems();
    }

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
      if (!raw) return;
      const res = await uiCtx.api.post("import-json", {
        repo: container.querySelector("#its-repo").value.trim() || "local/demo",
        raw_json: raw,
      });
      items = res?.items || [];
      renderItems();
      uiCtx.showToast(`已载入 ${items.length} 条 Issues`, "success");
    };

    container.querySelector("#its-imp-tasks").onclick = async () => {
      if (!items.length) return;
      const res = await uiCtx.api.post("import-issues", {
        keys: items.map((x) => x.ext_key),
        target: "task",
      });
      uiCtx.showToast(`批量同步完成（新增 ${res.created} / 更新 ${res.updated}）`, "success");
      await loadItems();
      await uiCtx.refreshLookups?.();
    };

    container.querySelector("#its-clear-btn").onclick = async () => {
      await uiCtx.api.del("items");
      await loadItems();
      uiCtx.showToast("已清空 Issue 同步缓存", "success");
    };

    await loadItems();
  }

  async function renderWidget(bodyEl) {
    try {
      const res = await uiCtx.api.get("items");
      bodyEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center">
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
