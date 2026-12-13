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
    let allVersions = [];
    const selectedSnapIds = new Set();

    container.innerHTML = `
      <div class="page-header" style="flex-wrap:wrap;gap:10px">
        <div style="min-width:0">
          <h1 class="page-title">🕒 文档历史快照与行级 Diff</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">工作记录原生版本 + 知识库里程碑快照 · 逐行红绿 Diff 对比 · 安全备份回滚</div>
        </div>
        <button type="button" class="btn btn-sm" id="nh-settings-btn">⚙️ 参数</button>
      </div>

      <div class="nh-layout">
        <div class="card">
          <h3 class="card-title">1. 选择对比文档</h3>
          <div class="nh-search-row">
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
          <h3 class="card-title" style="flex-wrap:wrap;gap:8px">
            <span id="nh-doc-title" style="min-width:0">2. 版本快照与逐行对比</span>
            <button type="button" class="btn btn-primary btn-sm hidden" id="nh-snap-btn">📸 拍一张新快照</button>
          </h3>

          <div id="nh-controls" class="nh-controls hidden">
            <div class="form-group" style="margin:0">
              <label class="form-label">左侧旧版本</label>
              <select id="nh-left-sel" class="select"></select>
            </div>
            <div class="form-group" style="margin:0">
              <label class="form-label">右侧对比版本</label>
              <select id="nh-right-sel" class="select"></select>
            </div>
            <div class="nh-ctrl-actions">
              <button type="button" class="btn btn-primary btn-sm" id="nh-diff-btn">🔍 对比</button>
              <button type="button" class="btn btn-sm" id="nh-restore-btn">↩️ 回滚至左版</button>
            </div>
          </div>

          <div id="nh-diff-stats" style="font-size:12px;margin-bottom:8px;color:var(--color-text-muted)"></div>
          <div id="nh-diff-wrap" class="nh-diff-wrap">
            <div style="padding:18px;font-size:13px;color:var(--color-text-muted)">请从左侧选择一篇工作记录或知识文章</div>
          </div>

          <div id="nh-snap-section" class="nh-snap-section hidden">
            <div class="nh-snap-toolbar">
              <div class="nh-snap-toolbar-left">
                <strong style="font-size:13px">📚 版本与快照清单</strong>
                <input id="nh-snap-q" class="input input-sm" placeholder="筛选版本标签/备注…" />
              </div>
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                <label style="display:inline-flex;align-items:center;gap:4px;font-size:12px;cursor:pointer">
                  <input type="checkbox" id="nh-snap-select-all" />
                  <span>全选快照</span>
                </label>
                <span class="badge" id="nh-snap-sel-count">已选 0</span>
                <button type="button" class="btn btn-sm btn-danger" id="nh-snap-batch-del" disabled>批量删除</button>
              </div>
            </div>
            <div id="nh-snap-list" class="nh-snap-list"></div>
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
    const snapSection = container.querySelector("#nh-snap-section");
    const snapQEl = container.querySelector("#nh-snap-q");
    const snapSelectAllCb = container.querySelector("#nh-snap-select-all");
    const snapSelCountEl = container.querySelector("#nh-snap-sel-count");
    const snapBatchDelBtn = container.querySelector("#nh-snap-batch-del");
    const snapListEl = container.querySelector("#nh-snap-list");

    function syncSnapBatchUi() {
      const deletableIds = versions.filter((v) => v.source === "snapshot").map((v) => v.version_id);
      const validSet = new Set(deletableIds);
      for (const id of [...selectedSnapIds]) {
        if (!validSet.has(id)) selectedSnapIds.delete(id);
      }
      const checkedCount = deletableIds.filter((id) => selectedSnapIds.has(id)).length;
      snapSelCountEl.textContent = `已选 ${selectedSnapIds.size}`;
      snapSelectAllCb.checked = deletableIds.length > 0 && checkedCount === deletableIds.length;
      snapSelectAllCb.indeterminate = checkedCount > 0 && checkedCount < deletableIds.length;
      snapSelectAllCb.disabled = deletableIds.length === 0;
      snapBatchDelBtn.disabled = selectedSnapIds.size === 0;
    }

    function renderSnapshotList() {
      if (!activeEntity) {
        snapSection.classList.add("hidden");
        return;
      }
      snapSection.classList.remove("hidden");
      if (!versions.length) {
        snapListEl.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">${snapQEl.value.trim() ? "无匹配的版本或快照" : "暂无历史版本或快照"}</div>`;
        syncSnapBatchUi();
        return;
      }
      snapListEl.innerHTML = versions
        .map((v) => {
          const isSnap = v.source === "snapshot";
          const checked = selectedSnapIds.has(v.version_id);
          return `
            <div class="nh-snap-item">
              <div class="nh-snap-item-main">
                ${isSnap ? `<input type="checkbox" class="nh-snap-cb" data-snap-cb="${esc(v.version_id)}" ${checked ? "checked" : ""} />` : `<span class="badge">原生</span>`}
                <div style="min-width:0;flex:1">
                  <div style="font-weight:600;word-break:break-word">${esc(v.label)}</div>
                  <div style="font-size:11px;color:var(--color-text-muted)">${esc(v.created_at)}</div>
                </div>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                ${isSnap ? `<button type="button" class="btn btn-sm btn-danger" data-del-snap="${esc(v.version_id)}">删除</button>` : ""}
              </div>
            </div>
          `;
        })
        .join("");

      snapListEl.querySelectorAll("[data-snap-cb]").forEach((cb) => {
        cb.onchange = () => {
          const vid = cb.dataset.snapCb;
          if (cb.checked) selectedSnapIds.add(vid);
          else selectedSnapIds.delete(vid);
          syncSnapBatchUi();
        };
      });

      snapListEl.querySelectorAll("[data-del-snap]").forEach((btn) => {
        btn.onclick = async () => {
          const vid = btn.dataset.delSnap;
          const ok = await uiCtx.confirmDialog({
            title: "删除文档快照",
            message: "确认删除该条手工/自动快照吗？删除后无法恢复（不影响当前文档正文）。",
            confirmText: "确认删除",
            dangerLevel: "medium",
          });
          if (!ok) return;
          try {
            await uiCtx.api.del(`snapshots/${encodeURIComponent(vid)}`);
            selectedSnapIds.delete(vid);
            uiCtx.showToast("已删除快照", "info");
            await loadSnapshots();
          } catch (err) {
            uiCtx.showToast(err.message || "删除快照失败", "error");
          }
        };
      });

      syncSnapBatchUi();
    }

    async function runDiff() {
      if (!activeEntity || !leftSel.value) return;
      try {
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
      } catch (err) {
        uiCtx.showToast(err.message || "对比版本失败", "error");
      }
    }

    async function loadSnapshots({ filterOnly = false } = {}) {
      if (!activeEntity) return;
      try {
        const sp = new URLSearchParams();
        const snapQ = snapQEl.value.trim();
        if (snapQ) sp.set("q", snapQ);
        const qsStr = sp.toString() ? `?${sp.toString()}` : "";
        const res = await uiCtx.api.get(
          `snapshots/${encodeURIComponent(activeEntity.entity_type)}/${encodeURIComponent(activeEntity.id)}${qsStr}`
        );
        versions = res.items || [];
        if (!snapQ) {
          allVersions = versions;
        }
        if (!filterOnly) {
          titleEl.textContent = `${activeEntity.entity_type === "knowledge" ? "📚" : "📝"} ${res.current?.title || "文档"} (${res.total} 个版本)`;
          snapBtn.classList.remove("hidden");
          const diffVersions = snapQ ? allVersions : versions;
          if (!diffVersions.length) {
            ctrlEl.classList.add("hidden");
            statsEl.textContent = "该文档尚无历史版本或快照，可点击右上角「📸 拍一张新快照」建立基线。";
            diffWrap.innerHTML = `<pre style="padding:12px;margin:0;white-space:pre-wrap;font-size:12px">${esc(res.current?.content || "")}</pre>`;
          } else {
            ctrlEl.classList.remove("hidden");
            const vOpts = diffVersions
              .map((v) => `<option value="${esc(v.version_id)}">${esc(v.label)} (${esc(v.created_at)})</option>`)
              .join("");
            leftSel.innerHTML = vOpts;
            rightSel.innerHTML = `<option value="current">当前最新版本</option>${vOpts}`;
            await runDiff();
          }
        }
        renderSnapshotList();
      } catch (err) {
        uiCtx.showToast(err.message || "加载版本快照失败", "error");
      }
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
              <div style="font-weight:600;font-size:13px;word-break:break-word">${it.entity_type === "knowledge" ? "📚" : "📝"} ${esc(it.title)}</div>
              <div style="font-size:11px;color:var(--color-text-muted)">${esc(it.updated_at)}</div>
            </div>
          `
        )
        .join("");
      listEl.querySelectorAll(".nh-entity-item").forEach((el) => {
        el.onclick = async () => {
          activeEntity = { entity_type: el.dataset.type, id: el.dataset.id };
          selectedSnapIds.clear();
          snapQEl.value = "";
          renderEntities();
          await loadSnapshots();
        };
      });
    }

    async function loadEntities() {
      try {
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
      } catch (err) {
        listEl.innerHTML = `<div style="font-size:13px;color:var(--color-danger)">加载文档失败: ${esc(err.message)}</div>`;
        uiCtx.showToast(err.message || "加载文档列表失败", "error");
      }
    }

    snapBtn.onclick = async () => {
      if (!activeEntity) return;
      try {
        await uiCtx.api.post(`snapshots/${encodeURIComponent(activeEntity.entity_type)}/${encodeURIComponent(activeEntity.id)}`, {
          note: "手工快照",
        });
        uiCtx.showToast("已保存当前版本快照", "success");
        await loadSnapshots();
      } catch (err) {
        uiCtx.showToast(err.message || "保存快照失败", "error");
      }
    };

    container.querySelector("#nh-diff-btn").onclick = runDiff;

    container.querySelector("#nh-restore-btn").onclick = async () => {
      if (!activeEntity || !leftSel.value) return;
      const ok = await uiCtx.confirmDialog({
        title: "确认回滚文档版本？",
        message: "系统将在回滚前自动为当前正文拍一张安全备份快照，然后再恢复至所选左侧版本。",
        confirmText: "确认回滚",
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        await uiCtx.api.post("rollback", {
          entity_type: activeEntity.entity_type,
          entity_id: activeEntity.id,
          version_id: leftSel.value,
        });
        uiCtx.showToast("文档已安全回滚至所选版本", "success");
        await loadSnapshots();
      } catch (err) {
        uiCtx.showToast(err.message || "版本回滚失败", "error");
      }
    };

    snapSelectAllCb.onchange = () => {
      const deletableIds = versions.filter((v) => v.source === "snapshot").map((v) => v.version_id);
      if (snapSelectAllCb.checked) {
        deletableIds.forEach((id) => selectedSnapIds.add(id));
      } else {
        deletableIds.forEach((id) => selectedSnapIds.delete(id));
      }
      renderSnapshotList();
    };

    snapBatchDelBtn.onclick = async () => {
      const ids = [...selectedSnapIds];
      if (!ids.length) return;
      const ok = await uiCtx.confirmDialog({
        title: "批量删除快照",
        message: `确认删除已选中的 ${ids.length} 条文档快照吗？删除后无法恢复。`,
        confirmText: "确认删除",
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        await uiCtx.api.post("snapshots/batch", {
          ids,
          action: "delete",
          entity_type: activeEntity?.entity_type || null,
          entity_id: activeEntity?.id || null,
        });
        selectedSnapIds.clear();
        uiCtx.showToast(`已批量删除 ${ids.length} 条快照`, "info");
        await loadSnapshots();
      } catch (err) {
        uiCtx.showToast(err.message || "批量删除快照失败", "error");
      }
    };

    qEl.oninput = () => loadEntities();
    typeEl.onchange = () => loadEntities();
    snapQEl.oninput = () => loadSnapshots({ filterOnly: true });

    await loadEntities();
  }

  async function renderWidget(bodyEl) {
    try {
      const res = await uiCtx.api.get("entities");
      const items = (res?.items || []).slice(0, 3);
      bodyEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;margin-bottom:8px">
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
