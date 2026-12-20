import { api } from "../api.js";
import { showToast } from "../components/toast.js";
import {
  applySidebarPreset,
  getPluginPrefs,
  getRegisteredRoutes,
  loadActivePlugins,
  updatePluginPrefs,
} from "../plugin-loader.js";
import { escapeHtml } from "../utils.js";

export async function renderApps(container) {
  container.innerHTML = `<div class="card"><div class="loading-text">正在加载插件应用中心...</div></div>`;

  let pluginsRes = { items: [] };
  let prefs = getPluginPrefs();
  try {
    const [pRes, prefRes] = await Promise.all([
      api.get("/plugins"),
      api.get("/plugins/preferences").catch(() => null),
    ]);
    pluginsRes = pRes || { items: [] };
    if (prefRes) prefs = prefRes;
  } catch (err) {
    container.innerHTML = `<div class="card"><div style="color:var(--color-danger)">加载插件列表失败: ${escapeHtml(err.message)}</div></div>`;
    return;
  }

  let activeCat = "all";
  let statusFilter = "all";
  let searchQ = "";

  const draw = () => {
    const allPlugins = pluginsRes.items || [];
    const routeMetaMap = new Map(getRegisteredRoutes().map((r) => [r.pluginId, r]));
    const pinnedSet = new Set(prefs.pinned || []);
    const hiddenSet = new Set(prefs.hidden || []);
    const categories = prefs.categories || [];
    const pluginById = new Map(allPlugins.map((p) => [p.id, p]));

    const filtered = allPlugins.filter((p) => {
      if (activeCat !== "all" && (p.category || "other") !== activeCat) return false;
      if (statusFilter === "pinned" && !pinnedSet.has(p.id)) return false;
      if (statusFilter === "hidden" && !hiddenSet.has(p.id)) return false;
      if (statusFilter === "enabled" && (!p.enabled || p.load_error)) return false;
      if (statusFilter === "disabled" && (p.enabled || p.load_error)) return false;
      if (searchQ) {
        const ql = searchQ.toLowerCase();
        const hay = `${p.name} ${p.id} ${p.description || ""} ${p.category_label || ""}`.toLowerCase();
        if (!hay.includes(ql)) return false;
      }
      return true;
    });

    const catCount = (cid) =>
      cid === "all"
        ? allPlugins.length
        : allPlugins.filter((p) => (p.category || "other") === cid).length;

    const recentHtml = (prefs.recent || [])
      .map((pid) => {
        const p = pluginById.get(pid);
        const rm = routeMetaMap.get(pid);
        if (!p || !rm) return "";
        return `<a href="#/${escapeHtml(rm.route)}" class="btn btn-sm apps-recent-chip">${escapeHtml(rm.icon || p.category_icon || "🧩")} ${escapeHtml(p.name)}</a>`;
      })
      .filter(Boolean)
      .join("");

    const tabsHtml = [
      `<button type="button" class="tab-btn ${activeCat === "all" ? "active" : ""}" data-app-cat="all">全部 (${catCount("all")})</button>`,
      ...categories.map(
        (c) =>
          `<button type="button" class="tab-btn ${activeCat === c.id ? "active" : ""}" data-app-cat="${escapeHtml(c.id)}">${escapeHtml(c.icon)} ${escapeHtml(c.label)} (${catCount(c.id)})</button>`
      ),
    ].join("");

    const cardsHtml = filtered.length
      ? filtered
          .map((p) => {
            const rm = routeMetaMap.get(p.id);
            const isPinned = pinnedSet.has(p.id);
            const isHidden = hiddenSet.has(p.id);
            const icon = rm?.icon || p.category_icon || "🧩";
            const statusBadges = [
              p.load_error
                ? `<span class="badge badge-danger">加载异常</span>`
                : p.enabled
                  ? isPinned
                    ? `<span class="badge badge-primary">⭐ 已置顶</span>`
                    : isHidden
                      ? `<span class="badge badge-warning">🙈 仅后台运行</span>`
                      : `<span class="badge badge-success">✅ 侧栏展示</span>`
                  : `<span class="badge">已停用</span>`,
              `<span class="badge">${escapeHtml(p.category_icon || "🧩")} ${escapeHtml(p.category_label || "扩展")}</span>`,
            ].join("");

            return `
              <div class="card apps-plugin-card ${!p.enabled ? "is-disabled" : ""}" data-app-card="${escapeHtml(p.id)}">
                <div class="apps-card-head">
                  <div class="apps-card-title-wrap">
                    <span class="apps-card-icon">${escapeHtml(icon)}</span>
                    <div class="apps-card-titles">
                      <div class="apps-card-name">${escapeHtml(p.name)}</div>
                      <div class="apps-card-id"><code>${escapeHtml(p.id)}@${escapeHtml(p.version)}</code></div>
                    </div>
                  </div>
                </div>
                <div class="apps-card-badges">${statusBadges}</div>
                <p class="apps-card-desc" title="${escapeHtml(p.description || "")}">${escapeHtml(p.description || "暂无简介")}</p>
                <div class="apps-card-actions">
                  ${
                    rm && p.enabled && !p.load_error
                      ? `<a href="#/${escapeHtml(rm.route)}" class="btn btn-sm btn-primary" data-app-open="${escapeHtml(p.id)}">打开</a>`
                      : ""
                  }
                  ${
                    p.enabled && !p.load_error
                      ? `<button type="button" class="btn btn-sm" data-app-pin="${escapeHtml(p.id)}">${isPinned ? "取消置顶" : "📌 置顶"}</button>
                         <button type="button" class="btn btn-sm" data-app-hide="${escapeHtml(p.id)}">${isHidden ? "👁️ 恢复侧栏" : "🙈 隐藏出侧栏"}</button>`
                      : ""
                  }
                  ${
                    !p.load_error && (p.settings_schema || []).length > 0
                      ? `<a href="#/settings?plugin=${encodeURIComponent(p.id)}" class="btn btn-sm" data-app-config="${escapeHtml(p.id)}">⚙️ 配置</a>`
                      : ""
                  }
                  ${
                    !p.load_error
                      ? `<button type="button" class="btn btn-sm ${p.enabled ? "" : "btn-primary"}" data-app-toggle="${escapeHtml(p.id)}">${p.enabled ? "停用" : "启用"}</button>`
                      : ""
                  }
                </div>
              </div>
            `;
          })
          .join("")
      : `<div class="card" style="grid-column:1/-1;text-align:center;color:var(--color-text-muted)">没有符合条件的插件</div>`;

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🧩 全部插件应用中心</h1>
          <p class="page-subtitle">集中浏览、搜索与管理全部 ${allPlugins.length} 个扩展插件；将低频或后台型插件隐藏出侧边栏后，定时任务、Event Bus 与 ⌘K 直达依然正常生效。</p>
        </div>
        <div class="apps-preset-actions">
          <button type="button" class="btn btn-sm" id="apps-preset-default" title="恢复精选 7 项置顶与 5 个分组默认折叠">✨ 默认推荐</button>
          <button type="button" class="btn btn-sm" id="apps-preset-minimal" title="仅保留常用置顶项，其余后台插件收出侧边栏">🎯 极简模式</button>
          <button type="button" class="btn btn-sm" id="apps-preset-expand" title="全部启用插件展示并展开左侧所有分类分组">📂 展开全部分组</button>
          <a href="#/settings" class="btn btn-sm">⚙️ 系统配置</a>
        </div>
      </div>

      ${
        recentHtml
          ? `<div class="card apps-recent-bar">
               <span class="apps-recent-label">🕒 最近访问：</span>
               <div class="apps-recent-list">${recentHtml}</div>
             </div>`
          : ""
      }

      <div class="card apps-filter-card">
        <div class="apps-cat-tabs" role="tablist">${tabsHtml}</div>
        <div class="apps-filter-controls">
          <input type="search" id="apps-search-q" class="input" placeholder="搜索插件名称、ID 或描述..." value="${escapeHtml(searchQ)}" />
          <select id="apps-status-filter" class="select select-sm">
            <option value="all" ${statusFilter === "all" ? "selected" : ""}>全部状态 (${allPlugins.length})</option>
            <option value="pinned" ${statusFilter === "pinned" ? "selected" : ""}>⭐ 常用置顶 (${prefs.pinned?.length || 0})</option>
            <option value="hidden" ${statusFilter === "hidden" ? "selected" : ""}>🙈 仅后台隐藏 (${prefs.hidden?.length || 0})</option>
            <option value="enabled" ${statusFilter === "enabled" ? "selected" : ""}>✅ 已启用 (${allPlugins.filter((p) => p.enabled && !p.load_error).length})</option>
            <option value="disabled" ${statusFilter === "disabled" ? "selected" : ""}>⏸️ 已停用 (${allPlugins.filter((p) => !p.enabled && !p.load_error).length})</option>
          </select>
          <span id="apps-match-count" class="plugin-filter-count">显示 ${filtered.length} / ${allPlugins.length}</span>
        </div>
      </div>

      <div id="apps-grid" class="apps-grid">${cardsHtml}</div>
    `;

    bindEvents();
  };

  const bindEvents = () => {
    container.querySelectorAll("[data-app-cat]").forEach((btn) => {
      btn.onclick = () => {
        activeCat = btn.dataset.appCat;
        draw();
      };
    });

    const searchInp = container.querySelector("#apps-search-q");
    if (searchInp) {
      searchInp.oncompositionend = () => searchInp.oninput();
      searchInp.oninput = (event) => {
        if (event?.isComposing || !searchInp.isConnected) return;
        const pos = searchInp.selectionStart ?? searchInp.value.length;
        searchQ = searchInp.value.trim();
        draw();
        const nextInp = container.querySelector("#apps-search-q");
        if (nextInp) {
          nextInp.focus();
          nextInp.setSelectionRange?.(pos, pos);
        }
      };
    }

    const statusSel = container.querySelector("#apps-status-filter");
    if (statusSel) {
      statusSel.onchange = () => {
        statusFilter = statusSel.value;
        draw();
      };
    }

    container.querySelector("#apps-preset-default")?.addEventListener("click", async () => {
      prefs = await applySidebarPreset("default");
      showToast("已恢复默认精选置顶与分类折叠配置", "success");
      draw();
    });

    container.querySelector("#apps-preset-minimal")?.addEventListener("click", async () => {
      prefs = await applySidebarPreset("minimal");
      showToast("已切换为极简侧边栏模式（非置顶插件仅后台运行）", "success");
      draw();
    });

    container.querySelector("#apps-preset-expand")?.addEventListener("click", async () => {
      prefs = await applySidebarPreset("expand_all");
      showToast("已展开全部左侧插件分类分组", "success");
      draw();
    });

    container.querySelectorAll("[data-app-pin]").forEach((btn) => {
      btn.onclick = async () => {
        const pid = btn.dataset.appPin;
        const isPinned = (prefs.pinned || []).includes(pid);
        const nextPinned = isPinned
          ? (prefs.pinned || []).filter((id) => id !== pid)
          : [...(prefs.pinned || []), pid];
        prefs = await updatePluginPrefs({ pinned: nextPinned });
        showToast(isPinned ? "已取消侧栏置顶" : "已置顶到侧边栏常用区", "success");
        draw();
      };
    });

    container.querySelectorAll("[data-app-hide]").forEach((btn) => {
      btn.onclick = async () => {
        const pid = btn.dataset.appHide;
        const isHidden = (prefs.hidden || []).includes(pid);
        const nextHidden = isHidden
          ? (prefs.hidden || []).filter((id) => id !== pid)
          : Array.from(new Set([...(prefs.hidden || []), pid]));
        prefs = await updatePluginPrefs({ hidden: nextHidden });
        showToast(isHidden ? "已在侧边栏恢复显示" : "已从侧栏隐藏（后台继续运行）", "info");
        draw();
      };
    });

    container.querySelectorAll("[data-app-toggle]").forEach((btn) => {
      btn.onclick = async () => {
        const pid = btn.dataset.appToggle;
        const target = (pluginsRes.items || []).find((p) => p.id === pid);
        if (!target) return;
        const action = target.enabled ? "disable" : "enable";
        btn.disabled = true;
        try {
          await api.post(`/plugins/${encodeURIComponent(pid)}/${action}`);
          pluginsRes = await api.get("/plugins");
          await loadActivePlugins();
          prefs = getPluginPrefs();
          showToast(action === "enable" ? `插件「${target.name}」已启用` : `插件「${target.name}」已停用`, "success");
          draw();
        } catch (err) {
          showToast(err.message || "切换插件状态失败", "error");
          btn.disabled = false;
        }
      };
    });
  };

  draw();
}
