import { isAuthenticated } from "./auth.js";
import { pendingMarkdownEditors } from "./markdown-editor.js";

const routes = Object.create(null);
let navigationId = 0;
let displayedHash = "";

window.addEventListener("beforeunload", event => {
  if (!pendingMarkdownEditors(document.getElementById("main-content")).length) return;
  event.preventDefault();
  event.returnValue = true;
});

export function registerRoute(name, handler) {
  routes[name] = handler;
}

export function unregisterRoute(name) {
  delete routes[name];
}

export function parseHash() {
  const raw = window.location.hash.replace(/^#\/?/, "");
  const [pathPart, queryPart] = raw.split("?");
  const segments = (pathPart || "dashboard").split("/").filter(Boolean);
  const route = segments[0] || "dashboard";
  const param = segments[1] || "";
  const query = new URLSearchParams(queryPart || "");
  return { route, param, query };
}

export async function navigate() {
  const id = ++navigationId;
  const hash = window.location.hash;
  const { route, param, query } = parseHash();
  const authed = isAuthenticated();

  const topbar = document.getElementById("topbar");
  const sidebar = document.getElementById("sidebar");
  const statusbar = document.getElementById("statusbar");
  const mobileNav = document.getElementById("mobile-nav");
  const mobileFab = document.getElementById("mobile-fab");

  if (!authed && route !== "login" && route !== "share") {
    try {
      if (window.location.hash && window.location.hash.startsWith("#/")) {
        sessionStorage.setItem("worklog_post_login_hash", window.location.hash);
      }
    } catch (_) {}
    window.location.hash = "#/login";
    return;
  }

  const main = document.getElementById("main-content");
  if (!main) return false;
  if (authed) {
    for (const guard of pendingMarkdownEditors(main)) {
      const ok = await guard.flush();
      if (id !== navigationId || hash !== window.location.hash || !isAuthenticated()) return false;
      if (!ok) {
        history.replaceState(history.state, "", displayedHash || "#/dashboard");
        return false;
      }
    }
  }

  const showShell = authed && route !== "login" && route !== "share";
  [topbar, sidebar, statusbar, mobileNav, mobileFab].forEach((el) => {
    if (el) el.classList.toggle("hidden", !showShell);
  });

  document.querySelectorAll("[data-route]").forEach((el) => {
    el.classList.toggle("active", el.dataset.route === route);
  });

  sidebar?.classList.remove("mobile-open");
  document.getElementById("sidebar-backdrop")?.classList.add("hidden");

  displayedHash = hash;
  const handler = routes[route];
  if (!handler) {
    main.innerHTML = '<p class="empty-state">页面不存在或应用未启用。<a href="#/dashboard">返回工作台</a></p>';
    return;
  }
  // A late response can only modify its own detached subtree.
  const page = document.createElement("div");
  main.replaceChildren(page);
  try {
    await handler(page, { route, param, query });
    return id === navigationId && hash === window.location.hash;
  } catch (err) {
    if (id === navigationId && page.isConnected) {
      const alert = document.createElement("p");
      alert.setAttribute("role", "alert");
      alert.textContent = "页面加载失败，请刷新后重试。";
      page.replaceChildren(alert);
      console.error("Route render failed", route, err?.name);
    }
    return false;
  }
}
