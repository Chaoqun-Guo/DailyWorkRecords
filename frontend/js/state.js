import { api } from "./api.js";

export const store = {
  projects: [],
  tags: [],
  tasks: [],
  problems: [],
  saveStatus: "已保存",
  syncStatus: null,
};

async function allChoices(path) {
  const first = await api.get(`${path}?page_size=100`);
  const items = first.items || [];
  for (let page = 2; page <= Math.ceil(first.total / 100); page++) {
    const next = await api.get(`${path}?page_size=100&page=${page}`);
    items.push(...next.items);
  }
  return { items };
}

let lookupGeneration = 0;

export async function refreshLookups() {
  const generation = ++lookupGeneration;
  try {
    const [projRes, tagRes, taskRes, probRes] = await Promise.all([
      api.get("/projects"),
      api.get("/knowledge/tags"),
      allChoices("/tasks"),
      allChoices("/problems"),
    ]);
    if (generation !== lookupGeneration) return;
    store.projects = projRes.items || [];
    store.tags = tagRes.items || [];
    store.tasks = taskRes.items || [];
    store.problems = probRes.items || [];
  } catch (_) {}
}

export function updateSaveStatus(text) {
  store.saveStatus = text;
  const el = document.getElementById("status-save");
  if (el) el.textContent = `保存状态: ${text}`;
}
