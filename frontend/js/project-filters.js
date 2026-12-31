import { isAuthenticated } from "./auth.js";
import { refreshProjects, store } from "./state.js";
import { showToast } from "./components/toast.js";

const selector = "select[data-project-filter]";

// Updating choices must never turn a scoped result into an unfiltered one.
export function syncProjectOptions(select, projects, value = select.value) {
  const fixed = Array.from(select.options).filter(o => !o.value || o.value === "__none__");
  const options = [...fixed, ...projects.map(p => new Option(p.name, p.id))];
  if (value && !options.some(o => o.value === value)) {
    options.push(new Option("指定项目（未载入）", value));
  }
  if (options.length !== select.options.length || options.some((o, i) =>
      o.value !== select.options[i].value || o.text !== select.options[i].text)) {
    select.replaceChildren(...options);
  }
  if (select.value !== value) select.value = value;
}

export function defaultProject(select, scope) {
  const id = scope && scope !== "__none__" ? scope : "";
  syncProjectOptions(select, store.projects, id);
}

async function reload() {
  try {
    await refreshProjects();
    for (const el of document.querySelectorAll(selector)) syncProjectOptions(el, store.projects);
  } catch {
    if (isAuthenticated()) showToast("项目列表刷新失败，已保留原选项。重新聚焦筛选框可重试。", "warning");
  }
}

export function withProjectFilters(render) {
  return async (page, params) => {
    await reload();
    if (page.isConnected && isAuthenticated()) return render(page, params);
  };
}

export function bindProjectFilters() {
  let refreshing = false;
  async function update() {
    if (refreshing || document.hidden || !isAuthenticated() || !document.querySelector(selector)) return;
    refreshing = true;
    try { await reload(); } finally { refreshing = false; }
  }
  window.addEventListener("focus", update);
  document.addEventListener("visibilitychange", update);
  for (const event of ["focusin", "pointerenter"]) {
    document.addEventListener(event, e => {
      if (e.target.matches?.(selector)) update();
    }, true);
  }
}
