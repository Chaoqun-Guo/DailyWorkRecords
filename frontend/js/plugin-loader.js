import { api } from "./api.js";
import { confirmDialog, openModal } from "./components/modal.js";
import { renderPagination } from "./components/pagination.js";
import { showToast } from "./components/toast.js";
import { parseHash, registerRoute, unregisterRoute } from "./router.js";
import { refreshLookups, refreshProjects, store } from "./state.js";
import { escapeHtml, formatTimeShort, renderSafeMarkdown } from "./utils.js";

const DEFAULT_CATEGORIES = [
  { id: "capture", label: "采集与同步", icon: "📥" },
  { id: "media", label: "文档与多媒体", icon: "🎨" },
  { id: "knowledge", label: "知识与 AI", icon: "🧠" },
  { id: "personal", label: "个人与隐私", icon: "👤" },
  { id: "automation", label: "自动化与工程", icon: "⚙️" },
];

const registeredRoutes = new Set();
const registeredRouteMeta = [];
const registeredWidgets = [];
const entityActions = new Map();
const loadedPlugins = new Map();

let pluginPrefs = {
  customized: false,
  pinned: [],
  hidden: [],
  collapsed_groups: DEFAULT_CATEGORIES.map((c) => c.id),
  recent: [],
  categories: DEFAULT_CATEGORIES.slice(),
};
let sidebarFilterQuery = "";
let pluginsBootstrapped = false;
let sidebarDndBound = false;
let sidebarEventsBound = false;
let savingSidebarOrder = false;
let lastSidebarOrderKey = "";
let recentSyncTimer = null;
let flushRecent = null;

function readSidebarPluginOrder() {
  const nav = document.getElementById("nav-list");
  if (!nav) return [];
  return Array.from(nav.querySelectorAll(".nav-plugin-item[data-plugin-nav]"))
    .map((el) => el.dataset.pluginNav)
    .filter(Boolean);
}

function syncActiveRouteHighlight() {
  const { route } = parseHash();
  document.querySelectorAll("[data-route]").forEach((el) => {
    el.classList.toggle("active", el.dataset.route === route);
  });
}

export function getPluginPrefs() {
  return {
    customized: Boolean(pluginPrefs.customized),
    pinned: [...(pluginPrefs.pinned || [])],
    hidden: [...(pluginPrefs.hidden || [])],
    collapsed_groups: [...(pluginPrefs.collapsed_groups || [])],
    recent: [...(pluginPrefs.recent || [])],
    categories: (pluginPrefs.categories || DEFAULT_CATEGORIES).map((c) => ({ ...c })),
    defaults: pluginPrefs.defaults ? { ...pluginPrefs.defaults } : undefined,
  };
}

function applyServerPrefs(res) {
  if (!res || typeof res !== "object") return;
  pluginPrefs = {
    customized: Boolean(res.customized),
    pinned: Array.isArray(res.pinned) ? [...res.pinned] : [],
    hidden: Array.isArray(res.hidden) ? [...res.hidden] : [],
    collapsed_groups: Array.isArray(res.collapsed_groups) ? [...res.collapsed_groups] : [],
    recent: Array.isArray(res.recent) ? [...res.recent] : [],
    categories:
      Array.isArray(res.categories) && res.categories.length
        ? res.categories.map((c) => ({ ...c }))
        : DEFAULT_CATEGORIES.slice(),
    defaults: res.defaults || undefined,
  };
}

export async function updatePluginPrefs(patch) {
  const res = await api.put("/plugins/preferences", patch || {});
  applyServerPrefs(res);
  renderSidebarPlugins();
  syncActiveRouteHighlight();
  window.dispatchEvent(new CustomEvent("worklog:plugin-prefs-changed", { detail: getPluginPrefs() }));
  return getPluginPrefs();
}

export async function resetPluginPrefs() {
  const res = await api.del("/plugins/preferences");
  applyServerPrefs(res);
  renderSidebarPlugins();
  syncActiveRouteHighlight();
  window.dispatchEvent(new CustomEvent("worklog:plugin-prefs-changed", { detail: getPluginPrefs() }));
  return getPluginPrefs();
}

export async function applySidebarPreset(mode) {
  if (mode === "default") {
    return resetPluginPrefs();
  }
  const allIds = registeredRouteMeta.map((r) => r.pluginId);
  const pinnedSet = new Set(pluginPrefs.pinned || []);
  const allCats = (pluginPrefs.categories || DEFAULT_CATEGORIES).map((c) => c.id);
  if (mode === "minimal") {
    const hidden = allIds.filter((pid) => !pinnedSet.has(pid));
    return updatePluginPrefs({ hidden, collapsed_groups: allCats });
  }
  if (mode === "expand_all") {
    return updatePluginPrefs({ hidden: [], collapsed_groups: [] });
  }
  return getPluginPrefs();
}

let resettingHistory = false;
const pendingRecent = new Set();

export async function resetWithPluginHistory(resources, initialize) {
  const clearData = resources.includes("plugins_data");
  const clearConfig = resources.includes("plugins_config");
  const clearRecent = clearData || resources.includes("system_prefs");
  if (!clearRecent && !clearConfig) return initialize();
  if (resettingHistory) throw new Error("正在重置插件资源");
  resettingHistory = true;
  try {
    if (flushRecent) {
      clearTimeout(recentSyncTimer);
      flushRecent();
    }
    await Promise.allSettled([...pendingRecent]);
    const result = await initialize();
    const ids = new Set(clearData ? result?.plugin_data_ids : []);
    if (clearRecent) {
      pluginPrefs.recent = resources.includes("system_prefs") ? []
        : (pluginPrefs.recent || []).filter(id => !ids.has(id));
    }
    const keys = [];
    if (ids.has("audio-transcriber")) keys.push(["localStorage", "worklog_audio_to_meeting_text"]);
    if (ids.has("diagram-studio")) keys.push(["sessionStorage", "worklog_diagram_handoff"]);
    if (ids.has("data-studio")) keys.push(["sessionStorage", "worklog_data_handoff"]);
    if (clearConfig) keys.push(["sessionStorage", "worklog_hs_sidebar_open"]);
    for (const [store, key] of keys) {
      try {
        window[store].removeItem(key);
      } catch {
        showToast("浏览器限制存储访问，请手动清理所选插件暂存", "warning");
      }
    }
    return result;
  } finally {
    resettingHistory = false;
  }
}

export function recordRecentPluginByRoute(route) {
  if (!route || resettingHistory) return;
  const hit = registeredRouteMeta.find((r) => r.route === route);
  if (!hit) return;
  const nextRecent = [hit.pluginId, ...(pluginPrefs.recent || []).filter((id) => id !== hit.pluginId)].slice(0, 5);
  const unchanged = pluginPrefs.recent?.[0] === hit.pluginId;
  pluginPrefs.recent = nextRecent;

  // Auto-expand collapsed group visually if navigating directly into a grouped plugin
  const navEl = document.querySelector(`#nav-list .nav-plugin-item[data-plugin-nav="${CSS.escape(hit.pluginId)}"]`);
  const groupEl = navEl?.closest(".nav-plugin-group");
  if (groupEl && groupEl.classList.contains("is-collapsed")) {
    groupEl.classList.remove("is-collapsed");
  }

  if (unchanged) return;
  clearTimeout(recentSyncTimer);
  flushRecent = () => {
    flushRecent = null;
    const request = api.put("/plugins/preferences", { record_recent: hit.pluginId }).then(
      (res) => {
        applyServerPrefs(res);
        window.dispatchEvent(new CustomEvent("worklog:plugin-prefs-changed", { detail: getPluginPrefs() }));
      },
      () => {}
    );
    pendingRecent.add(request);
    request.finally(() => pendingRecent.delete(request));
  };
  recentSyncTimer = setTimeout(flushRecent, 250);
}

export function enablePointerDragSort({
  container,
  itemSelector,
  idAttr,
  handleSelector = "",
  ignoreSelector = "button, a, input, select, textarea, label",
  draggingClass = "is-dragging",
  scrollContainer = null,
  onOrderChange,
}) {
  if (!container) return;

  const getIds = () =>
    Array.from(container.querySelectorAll(itemSelector))
      .map((el) => el.dataset[idAttr])
      .filter(Boolean);

  container.addEventListener("dragstart", (e) => {
    if (e.target.closest(itemSelector)) {
      e.preventDefault();
    }
  });

  container.addEventListener("pointerdown", (e) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    const item = e.target.closest(itemSelector);
    if (!item || !container.contains(item)) return;

    const onHandle = Boolean(handleSelector && e.target.closest(handleSelector));
    const ignoredTarget = ignoreSelector ? e.target.closest(ignoreSelector) : null;
    if (!onHandle && ignoredTarget) {
      if (ignoredTarget !== item || !item.matches("a")) return;
    }

    const startX = e.clientX;
    const startY = e.clientY;
    const initialKey = getIds().join(",");
    const threshold = onHandle ? 2 : 5;
    let active = false;

    if (onHandle) {
      e.preventDefault();
    }

    const scroller = scrollContainer || container.closest(".nav-plugins-region, .sidebar, .main-content");

    const onMove = (mv) => {
      const dx = mv.clientX - startX;
      const dy = mv.clientY - startY;
      if (!active) {
        if (Math.hypot(dx, dy) < threshold) return;
        active = true;
        item.classList.add(draggingClass);
        document.body.classList.add("worklog-sorting");
        window.getSelection?.()?.removeAllRanges?.();
      }
      mv.preventDefault();

      if (scroller && scroller.scrollHeight > scroller.clientHeight) {
        const sr = scroller.getBoundingClientRect();
        if (mv.clientY < sr.top + 36) scroller.scrollTop -= 12;
        else if (mv.clientY > sr.bottom - 36) scroller.scrollTop += 12;
      }

      const parent = item.parentElement;
      if (!parent) return;
      const siblings = Array.from(container.querySelectorAll(itemSelector)).filter(
        (el) => el !== item && el.parentElement === parent
      );

      let insertBeforeNode = null;
      for (const sib of siblings) {
        const rect = sib.getBoundingClientRect();
        if (mv.clientY < rect.top + rect.height / 2) {
          insertBeforeNode = sib;
          break;
        }
      }

      if (insertBeforeNode) {
        if (item.nextSibling !== insertBeforeNode) {
          parent.insertBefore(item, insertBeforeNode);
        }
      } else {
        const lastSib = siblings[siblings.length - 1];
        const afterLast = lastSib ? lastSib.nextSibling : null;
        if (lastSib && item !== lastSib && item.previousSibling !== lastSib) {
          parent.insertBefore(item, afterLast);
        }
      }
    };

    const cleanup = (isCancel = false) => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onCancel);
      if (!active) return;

      item.classList.remove(draggingClass);
      document.body.classList.remove("worklog-sorting");

      const blockClick = (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
      };
      container.addEventListener("click", blockClick, { capture: true, once: true });
      setTimeout(() => container.removeEventListener("click", blockClick, { capture: true }), 120);

      if (!isCancel) {
        const newIds = getIds();
        if (newIds.length && newIds.join(",") !== initialKey) {
          onOrderChange?.(newIds);
        }
      }
    };

    const onUp = () => cleanup(false);
    const onCancel = () => cleanup(true);

    window.addEventListener("pointermove", onMove, { passive: false });
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onCancel);
  });
}

function ensureSidebarDragOrdering() {
  const nav = document.getElementById("nav-list");
  if (!nav || sidebarDndBound) return;
  sidebarDndBound = true;

  const persistSidebarOrder = async (visibleOrder) => {
    if (savingSidebarOrder) return;
    const key = visibleOrder.join(",");
    if (!visibleOrder.length || key === lastSidebarOrderKey) return;
    savingSidebarOrder = true;
    const region = document.getElementById("nav-plugins-region");
    const prevScroll = region ? region.scrollTop : 0;
    try {
      const pinnedIds = Array.from(nav.querySelectorAll('#nav-group-pinned .nav-plugin-item[data-plugin-nav]'))
        .map((el) => el.dataset.pluginNav)
        .filter(Boolean);
      const seen = new Set(visibleOrder);
      const fullOrder = [...visibleOrder, ...registeredRouteMeta.map((r) => r.pluginId).filter((id) => !seen.has(id))];
      const savedRes = await api.put("/plugins/order", { order: fullOrder });
      if (pinnedIds.length) {
        const prefRes = await api.put("/plugins/preferences", { pinned: pinnedIds });
        applyServerPrefs(prefRes);
      }
      const normalized = savedRes?.order || fullOrder;
      lastSidebarOrderKey = visibleOrder.join(",");
      await loadActivePlugins();
      syncActiveRouteHighlight();
      const dashGrid = document.getElementById("dash-modules-grid");
      const dashWidgets = document.getElementById("dash-plugin-widgets");
      if (dashGrid) {
        window.dispatchEvent(new CustomEvent("worklog:dashboard-refresh"));
      } else if (dashWidgets) {
        mountDashboardWidgets(dashWidgets);
      }
      if (region) {
        region.scrollTop = prevScroll;
      }
      window.dispatchEvent(new CustomEvent("worklog:plugin-order-changed", { detail: { order: normalized } }));
      showToast("左侧栏插件顺序已保存", "success");
    } catch (err) {
      showToast(err.message || "保存插件顺序失败", "error");
      await loadActivePlugins();
      syncActiveRouteHighlight();
    } finally {
      savingSidebarOrder = false;
    }
  };

  enablePointerDragSort({
    container: nav,
    itemSelector: ".nav-plugin-item",
    idAttr: "pluginNav",
    handleSelector: ".nav-drag-handle",
    ignoreSelector: "button, .nav-mini-btn",
    draggingClass: "nav-dragging",
    scrollContainer: document.getElementById("nav-plugins-region"),
    onOrderChange: persistSidebarOrder,
  });
}

function bindSidebarControlsOnce() {
  if (sidebarEventsBound) return;
  sidebarEventsBound = true;

  const filterInp = document.getElementById("sidebar-plugin-filter");
  if (filterInp) {
    filterInp.value = sidebarFilterQuery;
    filterInp.addEventListener("input", () => {
      sidebarFilterQuery = filterInp.value.trim();
      renderSidebarPlugins();
      syncActiveRouteHighlight();
    });
    filterInp.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && filterInp.value) {
        e.preventDefault();
        filterInp.value = "";
        sidebarFilterQuery = "";
        renderSidebarPlugins();
        syncActiveRouteHighlight();
      }
    });
  }

  const nav = document.getElementById("nav-list");
  if (nav) {
    nav.addEventListener("click", async (e) => {
      const pinBtn = e.target.closest("[data-plugin-pin]");
      if (pinBtn) {
        e.preventDefault();
        e.stopPropagation();
        const pid = pinBtn.dataset.pluginPin;
        const currentlyPinned = (pluginPrefs.pinned || []).includes(pid);
        const nextPinned = currentlyPinned
          ? (pluginPrefs.pinned || []).filter((id) => id !== pid)
          : [...(pluginPrefs.pinned || []), pid];
        try {
          await updatePluginPrefs({ pinned: nextPinned });
          showToast(currentlyPinned ? "已取消侧栏置顶" : "已置顶到常用区", "success");
        } catch (err) {
          showToast(err.message || "更新置顶状态失败", "error");
        }
        return;
      }

      const hideBtn = e.target.closest("[data-plugin-hide]");
      if (hideBtn) {
        e.preventDefault();
        e.stopPropagation();
        const pid = hideBtn.dataset.pluginHide;
        const nextHidden = Array.from(new Set([...(pluginPrefs.hidden || []), pid]));
        try {
          await updatePluginPrefs({ hidden: nextHidden });
          showToast("已从侧栏隐藏（插件仍在后台启用，可通过 ⌘K 或全部插件访问）", "info");
        } catch (err) {
          showToast(err.message || "隐藏插件失败", "error");
        }
        return;
      }

      const toggleGroupBtn = e.target.closest("[data-toggle-plugin-group]");
      if (toggleGroupBtn) {
        e.preventDefault();
        const gid = toggleGroupBtn.dataset.togglePluginGroup;
        if (!gid || sidebarFilterQuery) return;
        const groupEl = toggleGroupBtn.closest(".nav-plugin-group");
        const collapsed = new Set(pluginPrefs.collapsed_groups || []);
        const currentlyCollapsed = groupEl ? groupEl.classList.contains("is-collapsed") : collapsed.has(gid);
        const nextCollapsed = !currentlyCollapsed;
        if (nextCollapsed) {
          collapsed.add(gid);
        } else {
          collapsed.delete(gid);
        }
        pluginPrefs.collapsed_groups = Array.from(collapsed);
        groupEl?.classList.toggle("is-collapsed", nextCollapsed);
        toggleGroupBtn.setAttribute("aria-expanded", nextCollapsed ? "false" : "true");
        api.put("/plugins/preferences", { collapsed_groups: pluginPrefs.collapsed_groups }).then(
          (res) => applyServerPrefs(res),
          () => {}
        );
      }
    });
  }
}

function buildNavItemHtml(item, { isPinned = false, isHiddenMatch = false } = {}) {
  const pinTitle = isPinned ? "取消置顶" : "置顶到常用区";
  const pinLabel = isPinned ? "✕" : "📌";
  return `
    <a href="#/${escapeHtml(item.route)}" class="nav-item nav-plugin-item" draggable="false" data-route="${escapeHtml(item.route)}" data-plugin-nav="${escapeHtml(item.pluginId)}">
      <span class="nav-icon">${escapeHtml(item.icon || "🧩")}</span>
      <span class="nav-label">${escapeHtml(item.label || item.route)}</span>
      <span class="nav-item-actions">
        ${isHiddenMatch ? `<span class="badge" style="font-size:10px;padding:0 4px">隐藏</span>` : ""}
        <button type="button" class="nav-mini-btn" data-plugin-pin="${escapeHtml(item.pluginId)}" title="${pinTitle}" aria-label="${pinTitle}">${pinLabel}</button>
        ${
          !isPinned && !isHiddenMatch
            ? `<button type="button" class="nav-mini-btn" data-plugin-hide="${escapeHtml(item.pluginId)}" title="从侧边栏隐藏（保持后台运行）" aria-label="从侧边栏隐藏">🙈</button>`
            : ""
        }
      </span>
      <span class="nav-drag-handle" title="按住鼠标上下拖拽调整顺序" aria-hidden="true">⋮⋮</span>
    </a>
  `;
}

function renderGroupBlock({ id, title, icon, items, collapsed, isPinnedGroup = false, isFiltering = false }) {
  if (!items.length) return "";
  const isCollapsed = !isFiltering && collapsed;
  return `
    <div class="nav-plugin-group ${isCollapsed ? "is-collapsed" : ""}" id="nav-group-${escapeHtml(id)}" data-plugin-group="${escapeHtml(id)}">
      <button type="button" class="nav-group-header" data-toggle-plugin-group="${escapeHtml(id)}" aria-expanded="${isCollapsed ? "false" : "true"}">
        <span class="nav-group-chevron">▸</span>
        <span class="nav-group-title">${escapeHtml(icon)} ${escapeHtml(title)}</span>
        <span class="nav-group-count">${items.length}</span>
      </button>
      <div class="nav-group-items">
        ${items.map((it) => buildNavItemHtml(it, { isPinned: isPinnedGroup, isHiddenMatch: Boolean(it._hiddenMatch) })).join("")}
      </div>
    </div>
  `;
}

export function renderSidebarPlugins() {
  const nav = document.getElementById("nav-list");
  if (!nav) return;
  bindSidebarControlsOnce();
  ensureSidebarDragOrdering();

  const appsCountEl = document.getElementById("sidebar-apps-count");
  if (appsCountEl) {
    appsCountEl.textContent = String(registeredRouteMeta.length);
  }

  const q = sidebarFilterQuery.toLowerCase();
  const routeMap = new Map(registeredRouteMeta.map((r) => [r.pluginId, r]));
  const hiddenSet = new Set(pluginPrefs.hidden || []);
  const pinnedIds = (pluginPrefs.pinned || []).filter((id) => routeMap.has(id) && !hiddenSet.has(id));
  const pinnedSet = new Set(pinnedIds);
  const collapsedSet = new Set(pluginPrefs.collapsed_groups || []);

  const matchesFilter = (r) => {
    if (!q) return true;
    const hay = `${r.label || ""} ${r.pluginId} ${r.route} ${r.categoryLabel || ""}`.toLowerCase();
    return hay.includes(q);
  };

  let html = "";

  const pinnedItems = pinnedIds.map((id) => routeMap.get(id)).filter((it) => it && matchesFilter(it));
  if (pinnedItems.length) {
    html += renderGroupBlock({
      id: "pinned",
      title: "常用置顶",
      icon: "⭐",
      items: pinnedItems,
      collapsed: collapsedSet.has("pinned"),
      isPinnedGroup: true,
      isFiltering: Boolean(q),
    });
  }

  const categories = pluginPrefs.categories || DEFAULT_CATEGORIES;
  for (const cat of categories) {
    const catItems = registeredRouteMeta
      .filter((r) => {
        if ((r.category || "other") !== cat.id) return false;
        if (pinnedSet.has(r.pluginId)) return false;
        if (hiddenSet.has(r.pluginId)) {
          return Boolean(q) && matchesFilter(r);
        }
        return matchesFilter(r);
      })
      .map((r) => (hiddenSet.has(r.pluginId) ? { ...r, _hiddenMatch: true } : r));

    if (catItems.length) {
      html += renderGroupBlock({
        id: cat.id,
        title: cat.label,
        icon: cat.icon,
        items: catItems,
        collapsed: collapsedSet.has(cat.id),
        isPinnedGroup: false,
        isFiltering: Boolean(q),
      });
    }
  }

  if (!html) {
    html = q
      ? `<div class="nav-plugins-empty">未找到匹配「${escapeHtml(sidebarFilterQuery)}」的插件</div>`
      : `<div class="nav-plugins-empty">已开启极简侧栏，点击下方「全部插件」管理</div>`;
  }

  nav.innerHTML = html;
  lastSidebarOrderKey = readSidebarPluginOrder().join(",");
  syncActiveRouteHighlight();
}

let generation = 0;
let reload = Promise.resolve();

export function unloadAllPlugins() {
  generation++;
  clearRegistrations();
}

function clearRegistrations() {
  for (const [, cleanup] of loadedPlugins.entries()) {
    if (typeof cleanup === "function") {
      try {
        cleanup();
      } catch (_) {}
    }
  }
  loadedPlugins.clear();

  for (const route of registeredRoutes) {
    unregisterRoute(route);
  }
  registeredRoutes.clear();
  registeredRouteMeta.length = 0;
  registeredWidgets.length = 0;
  entityActions.clear();
  pluginsBootstrapped = false;

  const nav = document.getElementById("nav-list");
  if (nav) {
    nav.innerHTML = "";
  }
  const appsCountEl = document.getElementById("sidebar-apps-count");
  if (appsCountEl) {
    appsCountEl.textContent = "0";
  }
  document.querySelectorAll("link[data-plugin-style]").forEach((el) => el.remove());
}

export function getRegisteredRoutes() {
  const pinnedSet = new Set(pluginPrefs.pinned || []);
  const hiddenSet = new Set(pluginPrefs.hidden || []);
  return registeredRouteMeta.map((r) => ({
    ...r,
    pinned: pinnedSet.has(r.pluginId),
    hidden: hiddenSet.has(r.pluginId),
  }));
}

export function getRegisteredWidgets() {
  return registeredWidgets.map((w) => ({
    moduleId: w.moduleId,
    pluginId: w.pluginId,
    id: w.id || "",
    title: w.title || "扩展组件",
    defaultHidden: Boolean(w.defaultHidden),
    render: w.render,
  }));
}

export function mountDashboardWidgets(containerEl, opts = {}) {
  if (!containerEl) return;
  const slots = Array.from(containerEl.querySelectorAll("[data-plugin-slot]"));
  if (slots.length || opts.slotMode || containerEl.id === "dash-modules-grid") {
    const widgetMap = new Map(registeredWidgets.map((w) => [w.moduleId, w]));
    for (const slot of slots) {
      const modId = slot.dataset.pluginSlot;
      const body = slot.querySelector(".plugin-widget-body");
      const w = widgetMap.get(modId);
      if (!w || !body) continue;
      try {
        w.render(body);
      } catch (err) {
        body.innerHTML = `<div style="color:var(--color-danger);font-size:12px">插件渲染异常: ${escapeHtml(err.message)}</div>`;
      }
    }
    return;
  }

  containerEl.innerHTML = "";
  if (!registeredWidgets.length) {
    containerEl.classList.add("hidden");
    return;
  }
  containerEl.classList.remove("hidden");
  containerEl.className = "grid-2";
  containerEl.style.marginTop = "16px";
  for (const w of registeredWidgets) {
    const card = document.createElement("div");
    card.className = "card dash-plugin-card";
    card.innerHTML = `<h3 class="card-title">${escapeHtml(w.title || "扩展组件")}</h3><div class="plugin-widget-body"></div>`;
    containerEl.appendChild(card);
    try {
      w.render(card.querySelector(".plugin-widget-body"));
    } catch (err) {
      card.querySelector(".plugin-widget-body").innerHTML = `<div style="color:var(--color-danger);font-size:12px">插件渲染异常: ${escapeHtml(err.message)}</div>`;
    }
  }
}

export function getEntityActions(entityType) {
  return entityActions.get(entityType) || [];
}

export function mountEntityActions(hostEl, entityType, entityData) {
  if (!hostEl) return;
  hostEl.innerHTML = "";
  const actions = getEntityActions(entityType);
  if (!actions.length) return;
  for (const act of actions) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn btn-sm";
    btn.dataset.pluginEntityAction = `${act.pluginId}:${act.id || act.label || "act"}`;
    btn.textContent = act.label || "扩展操作";
    if (act.title) btn.title = act.title;
    btn.onclick = () => {
      try {
        act.onClick?.(entityData);
      } catch (err) {
        showToast(err.message || "插件动作执行失败", "error");
      }
    };
    hostEl.appendChild(btn);
  }
}

function createPluginUiContext(plugin) {
  const pid = plugin.id;
  return {
    pluginId: pid,
    plugin,
    api: {
      get: (path, opts) => api.get(path.startsWith("/") ? path : `/plugins/${pid}/${path}`, opts),
      post: (path, body, opts) => api.post(path.startsWith("/") ? path : `/plugins/${pid}/${path}`, body, opts),
      put: (path, body) => api.put(path.startsWith("/") ? path : `/plugins/${pid}/${path}`, body),
      patch: (path, body) => api.patch(path.startsWith("/") ? path : `/plugins/${pid}/${path}`, body),
      del: (path) => api.del(path.startsWith("/") ? path : `/plugins/${pid}/${path}`),
      download: (path, method) => api.download(path.startsWith("/") ? path : `/plugins/${pid}/${path}`, method),
      upload: (path, formData, opts) => api.upload(path.startsWith("/") ? path : `/plugins/${pid}/${path}`, formData, opts),
    },
    openModal,
    confirmDialog,
    renderPagination,
    showToast,
    escapeHtml,
    renderSafeMarkdown,
    formatTimeShort,
    refreshLookups,
    store,
    registerRoute: (route, opts) => {
      registeredRoutes.add(route);
      registeredRouteMeta.push({
        pluginId: pid,
        route,
        label: opts?.label || plugin.name || route,
        icon: opts?.icon || "🧩",
        description: plugin.description || "",
        category: plugin.category || "other",
        categoryLabel: plugin.category_label || "其他扩展",
        categoryIcon: plugin.category_icon || "🧩",
      });
      // The router owns a fresh subtree for every page, including plugin routes.
      registerRoute(route, async (page, params) => {
        const project = params.query?.get("project_id");
        // Retro validates against its own live list and provides an explicit reselection UI.
        if (project && pid !== "project-retro-aggregator") {
          try {
            await refreshProjects();
            if (!store.projects.some(p => p.id === project)) throw new Error();
          } catch {
            page.textContent = "无法确认来源项目，请刷新重试或返回项目管理重新选择。";
            return;
          }
        }
        if (page.isConnected) return opts.render(page, params);
      });
      if (pluginsBootstrapped) {
        renderSidebarPlugins();
      }
    },
    registerDashboardWidget: (opts) => {
      const moduleId = `plugin:${pid}:${opts.id || opts.title || "widget"}`;
      registeredWidgets.push({ pluginId: pid, moduleId, defaultHidden: Boolean(opts.defaultHidden), ...opts });
    },
    registerEntityAction: (entityType, action) => {
      const list = entityActions.get(entityType) || [];
      list.push({ pluginId: pid, ...action });
      entityActions.set(entityType, list);
    },
  };
}

export function loadActivePlugins() {
  const session = generation;
  reload = reload.catch(() => {}).then(() => session === generation && refreshPlugins(session));
  return reload;
}

async function refreshPlugins(session) {
  let res;
  let prefRes = null;
  try {
    const [activeRes, prefs] = await Promise.all([
      api.get("/plugins/active"),
      api.get("/plugins/preferences").catch(() => null),
    ]);
    res = activeRes;
    prefRes = prefs;
    if (!Array.isArray(res?.items)) throw new Error("插件列表无效");
  } catch (err) {
    if (session === generation) showToast("插件列表刷新失败，请重试", "error");
    return false;
  }
  if (session !== generation) return false;
  clearRegistrations();
  if (prefRes) {
    applyServerPrefs(prefRes);
  }

  const items = res.items || [];
  let failures = 0;
  const cacheBust = Date.now();
  for (const plugin of items) {
    if (plugin.frontend_style) {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = `${plugin.frontend_style}?v=${cacheBust}`;
      link.dataset.pluginStyle = plugin.id;
      document.head.appendChild(link);
    }
    if (plugin.frontend_entry) {
      try {
        const mod = await import(`${plugin.frontend_entry}?v=${cacheBust}`);
        if (session !== generation) return false;
        if (typeof mod.register !== "function") throw new Error("缺少 register");
        {
          const cleanup = await mod.register(createPluginUiContext(plugin));
          if (session !== generation) {
            if (typeof cleanup === "function") cleanup();
            clearRegistrations();
            return false;
          }
          loadedPlugins.set(plugin.id, cleanup);
        }
      } catch (err) {
        failures++;
        console.warn(`Plugin ${plugin.id} frontend failed to load:`, err);
      }
    }
  }
  if (session !== generation) return false;
  pluginsBootstrapped = true;
  renderSidebarPlugins();
  if (failures) showToast(`${failures} 个插件加载失败，请刷新后重试`, "warning");
  return !failures;
}
