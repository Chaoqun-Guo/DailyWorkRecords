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

let projectGeneration = 0;

export async function refreshProjects() {
  const generation = ++projectGeneration;
  const { items } = await api.get("/projects", { signal: AbortSignal.timeout?.(10000) });
  if (!Array.isArray(items)) throw new Error("项目列表响应异常");
  if (generation === projectGeneration) store.projects = items;
}

let lookupGeneration = 0;

export async function refreshLookups() {
  const generation = ++lookupGeneration;
  const [, tags, tasks, problems] = await Promise.allSettled([
    refreshProjects(), api.get("/knowledge/tags"), allChoices("/tasks"), allChoices("/problems"),
  ]);
  if (generation !== lookupGeneration) return;
  for (const [key, result] of Object.entries({ tags, tasks, problems })) {
    if (result.status === "fulfilled" && Array.isArray(result.value?.items)) {
      store[key] = result.value.items;
    }
  }
}

export function updateSaveStatus(text) {
  store.saveStatus = text;
  const el = document.getElementById("status-save");
  if (el) el.textContent = `保存状态: ${text}`;
}
