export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  function parseQueryTarget() {
    const hash = window.location.hash || "";
    const qIdx = hash.indexOf("?");
    if (qIdx === -1) return { type: "", id: "" };
    const sp = new URLSearchParams(hash.slice(qIdx + 1));
    return { type: sp.get("type") || "", id: sp.get("id") || "" };
  }

  async function renderPage(container) {
    let entities = [];
    const qs = parseQueryTarget();
    let activeEntity = qs.type && qs.id ? { entity_type: qs.type, id: qs.id } : null;
    let versions = [];

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🕒 文档历史快照与行级 Diff</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">工作记录原生版本 + 知识库里程碑快照 · 逐行红绿 Diff 对比 · 安全备份回滚</div>
        </div>
        <button type="button" class="btn btn-sm" id="nh-settings-btn">⚙️ 参数</button>
      </div>

      <div class="nh-layout">
        <div class="card">
          <h3 class="card-title">1. 选择对比文档</h3>
          <div style="display:grid;grid-template-columns:1fr 110px;gap:6px;margin-bottom:10px">
            <input id="nh-q" class="input" placeholder="搜索记录或文章标题…" />
            <select id="nh-type-filter" class="select">
              <option value="">全部</option>
              <option value="record">工作记录</option>
              <option value="knowledge">知识库</option>
            </select>
          </div>
          <div id="nh-entity-list"><div style="font-size:13px;color:var(--color-text-muted)">加载中…</div></div>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span id="nh-doc-title">2. 版本快照与逐行对比</span>
            <button type="button" class="btn btn-primary btn-sm hidden" id="nh-snap-btn">📸 拍一张新快照</button>
          </h3>

          <div id="nh-controls" class="hidden" style="display:grid;grid-template-columns:1fr 1fr auto;gap:8px;align-items:end;margin-bottom:12px">
            <div class="form-group" style="margin:0">
              <label class="form-label">左侧旧版本</label>
              <select id="nh-left-sel" class="select"></select>
            </div>
            <div class="form-group" style="margin:0">
              <label class="form-label">右侧对比版本</label>
              <select id="nh-right-sel" class="select"></select>
            </div>
            <div style="display:flex;gap:6px">
              <button type="button" class="btn btn-primary btn-sm" id="nh-diff-btn">🔍 对比</button>
              <button type="button" class="btn btn-sm" id="nh-restore-btn">↩️ 回滚至左版</button>
            </div>
          </div>

          <div id="nh-diff-stats" style="font-size:12px;margin-bottom:8px;color:var(--color-text-muted)"></div>
          <div id="nh-diff-wrap" class="nh-diff-wrap">
            <div style="padding:18px;font-size:13px;color:var(--color-text-muted)">请从左侧选择一篇工作记录或知识文章</div>
          </div>
        </div>
      </div>
    `;

    container.querySelector("#nh-settings-btn").onclick = () => {
      window.location.hash = "#/settings";
    };

    const qEl = container.querySelector("#nh-q");
    const typeEl = container.querySelector("#nh-type-filter");
    const listEl = container.querySelector("#nh-entity-list");
    const titleEl = container.querySelector("#nh-doc-title");
    const snapBtn = container.querySelector("#nh-snap-btn");
    const ctrlEl = container.querySelector("#nh-controls");
    const leftSel = container.querySelector("#nh-left-sel");
    const rightSel = container.querySelector("#nh-right-sel");
    const statsEl = container.querySelector("#nh-diff-stats");
    const diffWrap = container.querySelector("#nh-diff-wrap");

    async function runDiff() {
      if (!activeEntity || !leftSel.value) return;
      const res = await uiCtx.api.post("diff", {
        entity_type: activeEntity.entity_type,
        entity_id: activeEntity.id,
        left_version: leftSel.value,
        right_version: rightSel.value || "current",
      });
      statsEl.innerHTML = `对比结果：<span style="color:#16a34a">+${res.stats.added} 新增行</span> · <span style="color:#dc2626">-${res.stats.deleted} 删除行</span> · 未变更 ${res.stats.unchanged} 行`;
      diffWrap.innerHTML = `
        <table class="nh-diff-table">
          <tbody>
            ${(res.lines || [])
              .map((ln) => {
                const cls = ln.kind === "insert" ? "nh-row-insert" : ln.kind === "delete" ? "nh-row-delete" : "";
                const mark = ln.kind === "insert" ? "+" : ln.kind === "delete" ? "-" : " ";
                const txt = ln.kind === "delete" ? ln.left_text : ln.right_text;
                return `<tr class="${cls}">
                  <td class="nh-diff-ln">${ln.left_line ?? ""}</td>
                  <td class="nh-diff-ln">${ln.right_line ?? ""}</td>
                  <td class="nh-diff-code">${mark} ${esc(txt)}</td>
                </tr>`;
              })
              .join("")}
          </tbody>
        </table>
      `;
    }

    async function loadSnapshots() {
      if (!activeEntity) return;
      const res = await uiCtx.api.get(`snapshots/${encodeURIComponent(activeEntity.entity_type)}/${encodeURIComponent(activeEntity.id)}`);
      titleEl.textContent = `${activeEntity.entity_type === "knowledge" ? "📚" : "📝"} ${res.current?.title || "文档"} (${res.total} 个版本)`;
      snapBtn.classList.remove("hidden");
      versions = res.items || [];
      if (!versions.length) {
        ctrlEl.classList.add("hidden");
        statsEl.textContent = "该文档尚无历史版本或快照，可点击右上角「📸 拍一张新快照」建立基线。";
        diffWrap.innerHTML = `<pre style="padding:12px;margin:0;white-space:pre-wrap;font-size:12px">${esc(res.current?.content || "")}</pre>`;
        return;
      }
      ctrlEl.classList.remove("hidden");
      const vOpts = versions.map((v) => `<option value="${esc(v.version_id)}">${esc(v.label)} (${esc(v.created_at)})</option>`).join("");
      leftSel.innerHTML = vOpts;
      rightSel.innerHTML = `<option value="current">当前最新版本</option>${vOpts}`;
      await runDiff();
    }

    function renderEntities() {
      if (!entities.length) {
        listEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">暂无文档</div>`;
        return;
      }
      listEl.innerHTML = entities
        .map(
          (it) => `
            <div class="nh-entity-item ${activeEntity && activeEntity.id === it.id && activeEntity.entity_type === it.entity_type ? "active" : ""}" data-type="${esc(it.entity_type)}" data-id="${esc(it.id)}">
              <div style="font-weight:600;font-size:13px">${it.entity_type === "knowledge" ? "📚" : "📝"} ${esc(it.title)}</div>
              <div style="font-size:11px;color:var(--color-text-muted)">${esc(it.updated_at)}</div>
            </div>
          `
        )
        .join("");
      listEl.querySelectorAll(".nh-entity-item").forEach((el) => {
        el.onclick = async () => {
          activeEntity = { entity_type: el.dataset.type, id: el.dataset.id };
          renderEntities();
          await loadSnapshots();
        };
      });
    }

    async function loadEntities() {
      const sp = new URLSearchParams();
      if (qEl.value.trim()) sp.set("q", qEl.value.trim());
      if (typeEl.value) sp.set("entity_type", typeEl.value);
      const res = await uiCtx.api.get(`entities?${sp.toString()}`);
      entities = res?.items || [];
      if (!activeEntity && entities[0]) {
        activeEntity = { entity_type: entities[0].entity_type, id: entities[0].id };
      }
      renderEntities();
      if (activeEntity) await loadSnapshots();
    }

    snapBtn.onclick = async () => {
      if (!activeEntity) return;
      await uiCtx.api.post(`snapshots/${encodeURIComponent(activeEntity.entity_type)}/${encodeURIComponent(activeEntity.id)}`, {
        note: "手工快照",
      });
      uiCtx.showToast("已保存当前版本快照", "success");
      await loadSnapshots();
    };

    container.querySelector("#nh-diff-btn").onclick = runDiff;

    container.querySelector("#nh-restore-btn").onclick = () => {
      if (!activeEntity || !leftSel.value) return;
      uiCtx.confirmDialog({
        title: "确认回滚文档版本？",
        message: "系统将在回滚前自动为当前正文拍一张安全备份快照，然后再恢复至所选左侧版本。",
        confirmText: "确认回滚",
        onConfirm: async () => {
          await uiCtx.api.post("rollback", {
            entity_type: activeEntity.entity_type,
            entity_id: activeEntity.id,
            version_id: leftSel.value,
          });
          uiCtx.showToast("文档已安全回滚至所选版本", "success");
          await loadSnapshots();
        },
      });
    };

    qEl.oninput = () => loadEntities();
    typeEl.onchange = () => loadEntities();

    await loadEntities();
  }

  async function renderWidget(bodyEl) {
    try {
      const res = await uiCtx.api.get("entities");
      const items = (res?.items || []).slice(0, 3);
      bodyEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
          <span class="badge">可对比文档 ${items.length}+</span>
          <a href="#/note-history" class="btn btn-sm btn-primary">打开历史对比</a>
        </div>
        ${items.map((it) => `<div style="font-size:12px;padding:4px 0;border-bottom:1px dashed var(--color-border)">🕒 <a href="#/note-history?type=${esc(it.entity_type)}&id=${esc(it.id)}">${esc(it.title)}</a></div>`).join("")}
      `;
    } catch (err) {
      bodyEl.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
    }
  }

  uiCtx.registerRoute("note-history", { label: "历史对比", icon: "🕒", render: renderPage });
  uiCtx.registerDashboardWidget({ id: "note-history-widget", title: "🕒 文档历史快照与 Diff", defaultHidden: true, render: renderWidget });

  uiCtx.registerEntityAction("record", {
    id: "open-note-history",
    label: "🕒 历史对比",
    title: "查看此工作记录的版本快照与行级 Diff",
    onClick: (rec) => {
      window.location.hash = `#/note-history?type=record&id=${encodeURIComponent(rec.id)}`;
    },
  });

  uiCtx.registerEntityAction("knowledge", {
    id: "open-note-history",
    label: "🕒 历史对比",
    title: "查看此知识文章的快照与行级 Diff",
    onClick: (art) => {
      window.location.hash = `#/note-history?type=knowledge&id=${encodeURIComponent(art.id)}`;
    },
  });
}
