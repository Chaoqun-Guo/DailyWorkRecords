import { getRegisteredRoutes } from "../plugin-loader.js";
import { escapeHtml } from "../utils.js";

const CORE_COMMANDS = [
  { id: "nav-dashboard", icon: "🏠", label: "工作台概览", keywords: "dashboard home gailan", route: "#/dashboard", group: "核心视图" },
  { id: "nav-notes", icon: "📝", label: "工作记录与 Inbox", keywords: "notes records jilu", route: "#/notes", group: "核心视图" },
  { id: "nav-tasks", icon: "✅", label: "任务看板", keywords: "tasks kanban renwu", route: "#/tasks", group: "核心视图" },
  { id: "nav-projects", icon: "📁", label: "项目管理", keywords: "projects milestones xiangmu", route: "#/projects", group: "核心视图" },
  { id: "nav-problems", icon: "🔧", label: "问题追踪", keywords: "problems bugs wenti", route: "#/problems", group: "核心视图" },
  { id: "nav-reports", icon: "📊", label: "报告中心", keywords: "reports weekly baogao", route: "#/reports", group: "核心视图" },
  { id: "nav-knowledge", icon: "🧠", label: "知识库与图谱", keywords: "knowledge memory graph zhishi", route: "#/knowledge", group: "核心视图" },
  { id: "nav-search", icon: "🔍", label: "全文与混合语义检索", keywords: "search hybrid semantic fts sousuo", route: "#/search", group: "核心视图" },
  { id: "nav-apps", icon: "🧩", label: "全部插件应用中心", keywords: "apps plugins center yingyong chajian", route: "#/apps", group: "核心视图" },
  { id: "nav-settings", icon: "⚙️", label: "系统配置与插件管理", keywords: "settings plugins config shezhi", route: "#/settings", group: "核心视图" },
];

let backdropEl = null;

export function closeCommandPalette() {
  if (backdropEl) {
    backdropEl.remove();
    backdropEl = null;
  }
}

export function isCommandPaletteOpen() {
  return Boolean(backdropEl && backdropEl.isConnected);
}

export function openCommandPalette({ onQuickRecord, onQuickTask, onQuickProblem, onCycleTheme } = {}) {
  if (isCommandPaletteOpen()) {
    closeCommandPalette();
    return;
  }

  const pluginCommands = getRegisteredRoutes().map((r) => ({
    id: `plugin-${r.pluginId}-${r.route}`,
    icon: r.icon || "🧩",
    label: `${r.label || r.route}`,
    keywords: `${r.pluginId} ${r.route} ${r.label} ${r.categoryLabel || ""}`,
    route: `#/${r.route}`,
    group: r.categoryLabel || "扩展插件",
    sub: `${r.categoryLabel || r.pluginId}${r.hidden ? " · 仅后台" : r.pinned ? " · ⭐置顶" : ""}`,
  }));

  const actionCommands = [
    { id: "act-today", icon: "📋", label: "打开今日待办", keywords: "today focus", route: "#/tasks?view=today", group: "快捷动作" },
    { id: "act-overdue", icon: "⏰", label: "查看逾期任务", keywords: "overdue", route: "#/tasks?view=overdue", group: "快捷动作" },
    { id: "act-inspect", icon: "🔎", label: "数据巡检与资源监控", keywords: "backup inspection metrics", route: "#/settings?module=backup", group: "快捷动作" },
    { id: "act-record", icon: "⚡", label: "新建快速工作记录 (Ctrl+N)", keywords: "new record quick jilu", group: "快捷动作", run: () => onQuickRecord?.() },
    { id: "act-task", icon: "✅", label: "新建待办任务 (Ctrl+Shift+T)", keywords: "new task todo renwu", group: "快捷动作", run: () => onQuickTask?.() },
    { id: "act-problem", icon: "🔧", label: "登记问题排查 (Ctrl+Shift+P)", keywords: "new problem bug wenti", group: "快捷动作", run: () => onQuickProblem?.() },
    { id: "act-theme", icon: "🎨", label: "切换浅色 / 深色 / 系统主题", keywords: "theme dark light zhuti", group: "快捷动作", run: () => onCycleTheme?.() },
  ];

  const allStatic = [...actionCommands, ...CORE_COMMANDS, ...pluginCommands];
  let selectedIdx = 0;
  let currentMatches = allStatic;

  backdropEl = document.createElement("div");
  backdropEl.id = "cmd-palette-backdrop";
  backdropEl.className = "cmd-palette-backdrop";
  backdropEl.innerHTML = `
    <div class="cmd-palette-box" role="dialog" aria-label="全局命令面板">
      <div class="cmd-palette-head">
        <span style="font-size:15px">⌘</span>
        <input id="cmd-palette-input" class="cmd-palette-input" placeholder="输入插件名、功能、动作或关键词进行检索… (↑↓ 选择 · Enter 跳转 · Esc 关闭)" autocomplete="off" />
      </div>
      <div id="cmd-palette-list" class="cmd-palette-list"></div>
    </div>
  `;
  document.body.appendChild(backdropEl);

  const inp = backdropEl.querySelector("#cmd-palette-input");
  const listEl = backdropEl.querySelector("#cmd-palette-list");

  function executeItem(item) {
    closeCommandPalette();
    if (!item) return;
    if (typeof item.run === "function") {
      item.run();
    } else if (item.route) {
      window.location.hash = item.route;
    }
  }

  function renderItems() {
    const q = inp.value.trim();
    const ql = q.toLowerCase();
    const filtered = ql
      ? allStatic.filter(
          (c) =>
            c.label.toLowerCase().includes(ql) ||
            (c.keywords || "").toLowerCase().includes(ql) ||
            (c.sub || "").toLowerCase().includes(ql)
        )
      : allStatic;

    const searchTail = q
      ? [
          {
            id: "search-hybrid",
            icon: "✨",
            label: `混合语义检索：“${q}”`,
            group: "全库检索",
            route: `#/search?q=${encodeURIComponent(q)}&mode=hybrid`,
          },
          {
            id: "search-fts",
            icon: "🔍",
            label: `全文精确搜索：“${q}”`,
            group: "全库检索",
            route: `#/search?q=${encodeURIComponent(q)}&mode=fts`,
          },
        ]
      : [];

    currentMatches = [...filtered.slice(0, 32), ...searchTail];
    if (selectedIdx >= currentMatches.length) selectedIdx = Math.max(0, currentMatches.length - 1);

    if (!currentMatches.length) {
      listEl.innerHTML = `<div class="cmd-palette-empty">未找到匹配指令或插件</div>`;
      return;
    }

    listEl.innerHTML = currentMatches
      .map(
        (it, idx) => `
          <div class="cmd-palette-item ${idx === selectedIdx ? "active" : ""}" data-idx="${idx}">
            <span class="cmd-palette-icon">${escapeHtml(it.icon)}</span>
            <span class="cmd-palette-label">${escapeHtml(it.label)}</span>
            <span class="cmd-palette-meta">${escapeHtml(it.sub || it.group)}</span>
          </div>
        `
      )
      .join("");

    listEl.querySelectorAll(".cmd-palette-item").forEach((el) => {
      el.onclick = () => executeItem(currentMatches[Number(el.dataset.idx)]);
      el.onmouseenter = () => {
        selectedIdx = Number(el.dataset.idx);
        listEl.querySelectorAll(".cmd-palette-item").forEach((r, i) => r.classList.toggle("active", i === selectedIdx));
      };
    });
  }

  inp.oninput = () => {
    selectedIdx = 0;
    renderItems();
  };

  inp.onkeydown = (e) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (currentMatches.length) {
        selectedIdx = (selectedIdx + 1) % currentMatches.length;
        renderItems();
      }
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      if (currentMatches.length) {
        selectedIdx = (selectedIdx - 1 + currentMatches.length) % currentMatches.length;
        renderItems();
      }
    } else if (e.key === "Enter") {
      e.preventDefault();
      executeItem(currentMatches[selectedIdx]);
    } else if (e.key === "Escape") {
      e.preventDefault();
      closeCommandPalette();
    }
  };

  backdropEl.onclick = (e) => {
    if (e.target === backdropEl) closeCommandPalette();
  };

  renderItems();
  inp.focus();
}
