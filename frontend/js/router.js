import { isAuthenticated } from "./auth.js";

const routes = Object.create(null);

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

  const showShell = authed && route !== "login" && route !== "share";
  [topbar, sidebar, statusbar, mobileNav, mobileFab].forEach((el) => {
    if (el) el.classList.toggle("hidden", !showShell);
  });

  document.querySelectorAll("[data-route]").forEach((el) => {
    el.classList.toggle("active", el.dataset.route === route);
  });

  sidebar?.classList.remove("mobile-open");
  document.getElementById("sidebar-backdrop")?.classList.add("hidden");

  const main = document.getElementById("main-content");
  const handler = routes[route];
  if (!handler && main) {
    main.innerHTML = '<p class="empty-state">页面不存在或应用未启用。<a href="#/dashboard">返回工作台</a></p>';
    return;
  }
  if (handler && main) {
    await handler(main, { route, param, query });
  }
}
