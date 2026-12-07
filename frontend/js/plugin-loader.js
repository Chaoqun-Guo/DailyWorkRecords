import { api } from "./api.js";
import { confirmDialog, openModal } from "./components/modal.js";
import { renderPagination } from "./components/pagination.js";
import { showToast } from "./components/toast.js";
import { parseHash, registerRoute, unregisterRoute } from "./router.js";
import { refreshLookups, store } from "./state.js";
import { escapeHtml, formatTimeShort, renderSafeMarkdown } from "./utils.js";

const registeredRoutes = new Set();
const registeredWidgets = [];
const entityActions = new Map();
const loadedPlugins = new Map();
let sidebarDndBound = false;
let savingSidebarOrder = false;
let lastSidebarOrderKey = "";

function readSidebarPluginOrder() {
  const nav = document.getElementById("nav-list");
  if (!nav) return [];
  return Array.from(nav.querySelectorAll('.nav-plugin-item[data-plugin-nav]'))
    .map((el) => el.dataset.pluginNav)
    .filter(Boolean);
}

function syncActiveRouteHighlight() {
  const { route } = parseHash();
  document.querySelectorAll("[data-route]").forEach((el) => {
    el.classList.toggle("active", el.dataset.route === route);
  });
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
    if (!onHandle && ignoreSelector && e.target.closest(ignoreSelector)) {
      // Allow dragging <a href> nav items unless ignoring interactive buttons inside them
      if (!item.matches("a")) return;
    }

    const startX = e.clientX;
    const startY = e.clientY;
    const initialKey = getIds().join(",");
    const threshold = onHandle ? 2 : 5;
    let active = false;

    if (onHandle) {
      e.preventDefault();
    }

    const scroller = scrollContainer || container.closest(".sidebar, .main-content");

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

  const persistSidebarOrder = async (order) => {
    if (savingSidebarOrder) return;
    const key = order.join(",");
    if (!order.length || key === lastSidebarOrderKey) return;
    savingSidebarOrder = true;
    const sidebar = document.getElementById("sidebar");
    const prevScroll = sidebar ? sidebar.scrollTop : 0;
    try {
      const savedRes = await api.put("/plugins/order", { order });
      const normalized = savedRes?.order || order;
      lastSidebarOrderKey = normalized.join(",");
      await loadActivePlugins();
      syncActiveRouteHighlight();
      const dashGrid = document.getElementById("dash-modules-grid");
      const dashWidgets = document.getElementById("dash-plugin-widgets");
      if (dashGrid) {
        window.dispatchEvent(new CustomEvent("worklog:dashboard-refresh"));
      } else if (dashWidgets) {
        mountDashboardWidgets(dashWidgets);
      }
      if (sidebar) {
        sidebar.scrollTop = prevScroll;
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
    ignoreSelector: "",
    draggingClass: "nav-dragging",
    scrollContainer: document.getElementById("sidebar"),
    onOrderChange: persistSidebarOrder,
  });
}

function insertSidebarNavItem(pluginId, route, label, icon) {
  const nav = document.getElementById("nav-list");
  if (!nav) return;
  ensureSidebarDragOrdering();
  const settingsEl = nav.querySelector('[data-route="settings"]');
  if (!nav.querySelector('[data-plugin-nav="divider"]')) {
    const divider = document.createElement("div");
    divider.className = "nav-plugin-divider";
    divider.dataset.pluginNav = "divider";
    divider.innerHTML = '<span>扩展插件</span><span class="nav-plugin-hint" title="支持按住鼠标上下拖拽自定义顺序">可拖拽</span>';
    if (settingsEl) {
      nav.insertBefore(divider, settingsEl);
    } else {
      nav.appendChild(divider);
    }
  }
  const link = document.createElement("a");
  link.href = `#/${route}`;
  link.className = "nav-item nav-plugin-item";
  link.draggable = false;
  link.dataset.route = route;
  link.dataset.pluginNav = pluginId;
  link.innerHTML = `<span class="nav-icon">${escapeHtml(icon || "🧩")}</span><span class="nav-label">${escapeHtml(label || route)}</span><span class="nav-drag-handle" title="按住鼠标上下拖拽调整顺序" aria-hidden="true">⋮⋮</span>`;

  if (settingsEl) {
    nav.insertBefore(link, settingsEl);
  } else {
    nav.appendChild(link);
  }
}

export function unloadAllPlugins() {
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
  registeredWidgets.length = 0;
  entityActions.clear();

  document.querySelectorAll("[data-plugin-nav]").forEach((el) => el.remove());
  document.querySelectorAll("link[data-plugin-style]").forEach((el) => el.remove());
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
      get: (path) => api.get(path.startsWith("/") ? path : `/plugins/${pid}/${path}`),
      post: (path, body, opts) => api.post(path.startsWith("/") ? path : `/plugins/${pid}/${path}`, body, opts),
      put: (path, body) => api.put(path.startsWith("/") ? path : `/plugins/${pid}/${path}`, body),
      patch: (path, body) => api.patch(path.startsWith("/") ? path : `/plugins/${pid}/${path}`, body),
      del: (path) => api.del(path.startsWith("/") ? path : `/plugins/${pid}/${path}`),
      upload: (path, formData) => api.upload(path.startsWith("/") ? path : `/plugins/${pid}/${path}`, formData),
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
      registerRoute(route, opts.render);
      insertSidebarNavItem(pid, route, opts.label, opts.icon);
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

export async function loadActivePlugins() {
  unloadAllPlugins();
  let res;
  try {
    res = await api.get("/plugins/active");
  } catch (_) {
    return;
  }
  const items = res.items || [];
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
        if (typeof mod.register === "function") {
          const cleanup = await mod.register(createPluginUiContext(plugin));
          loadedPlugins.set(plugin.id, cleanup);
        }
      } catch (err) {
        console.warn(`Plugin ${plugin.id} frontend failed to load:`, err);
      }
    }
  }
  lastSidebarOrderKey = readSidebarPluginOrder().join(",");
  syncActiveRouteHighlight();
}
