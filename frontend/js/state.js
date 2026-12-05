import { api } from "./api.js";

export const store = {
  projects: [],
  tags: [],
  tasks: [],
  problems: [],
  saveStatus: "已保存",
  syncStatus: null,
};

export async function refreshLookups() {
  try {
    const [projRes, tagRes, taskRes, probRes] = await Promise.all([
      api.get("/projects"),
      api.get("/knowledge/tags"),
      api.get("/tasks?page_size=100"),
      api.get("/problems?page_size=100"),
    ]);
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
