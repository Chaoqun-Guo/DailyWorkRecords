import { bindProjectFilters, withProjectFilters } from "./project-filters.js";
import { api, getSyncOverview } from "./api.js";
import { clearToken, isAuthenticated } from "./auth.js";
import { closeCommandPalette, isCommandPaletteOpen, openCommandPalette } from "./components/command-palette.js";
import { closeModal, openModal } from "./components/modal.js";
import { showToast } from "./components/toast.js";
import { loadActivePlugins, recordRecentPluginByRoute, unloadAllPlugins } from "./plugin-loader.js";
import { navigate, parseHash, registerRoute } from "./router.js";
import { refreshLookups, store } from "./state.js";
import { escapeHtml, syncStatusLabel, todayISO } from "./utils.js";

import { renderApps } from "./pages/apps.js";
import { renderDashboard } from "./pages/dashboard.js";
import { renderKnowledge } from "./pages/knowledge.js";
import { renderLogin } from "./pages/login.js";
import { renderNotes } from "./pages/notes.js";
import { renderProblems } from "./pages/problems.js";
import { renderProjects } from "./pages/projects.js";
import { renderReports } from "./pages/reports.js";
import { renderSearch } from "./pages/search.js";
import { renderSettings } from "./pages/settings.js";
import { renderShare } from "./pages/share.js";
import { renderTasks } from "./pages/tasks.js";

registerRoute("login", renderLogin);
registerRoute("share", renderShare);
registerRoute("dashboard", renderDashboard);
registerRoute("apps", renderApps);
registerRoute("notes", withProjectFilters(renderNotes));
registerRoute("tasks", withProjectFilters(renderTasks));
registerRoute("projects", renderProjects);
registerRoute("problems", withProjectFilters(renderProblems));
registerRoute("reports", withProjectFilters(renderReports));
registerRoute("knowledge", withProjectFilters(renderKnowledge));
registerRoute("search", withProjectFilters(renderSearch));
registerRoute("settings", renderSettings);

export function openQuickRecordModal(onCreated) {
  const projOpts = store.projects
    .map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`)
    .join("");

  openModal({
    title: "⚡ 快速记录 (Ctrl+Enter 提交)",
    bodyHtml: `
      <div class="form-group">
        <label class="form-label">标题（留空可作为 Inbox 碎片捕获）</label>
        <input id="qr-title" class="input" placeholder="可选标题…" />
      </div>
      <div class="form-group">
        <label class="form-label">内容 (支持 Markdown 与 #标签 [[双向链接]])</label>
        <textarea id="qr-content" class="textarea" rows="5" placeholder="记下此刻的想法、进展或排查线索…"></textarea>
      </div>
      <div class="grid-2">
        <div class="form-group">
          <label class="form-label">关联项目</label>
          <select id="qr-project" class="select">
            <option value="">放入 Inbox（不选项目）</option>
            ${projOpts}
          </select>
        </div>
        <div class="form-group">
          <label class="form-label">记录日期（支持补记）</label>
          <input id="qr-date" type="date" class="input" value="${todayISO()}" />
        </div>
      </div>
      <div class="form-group">
        <label class="form-label">标签（逗号分隔）</label>
        <input id="qr-tags" class="input" placeholder="例如: Python, 复盘" />
      </div>
    `,
    footerHtml: `
      <button class="btn" id="qr-cancel">取消</button>
      <button class="btn btn-primary" id="qr-submit">保存记录</button>
    `,
    onMount: (box, close) => {
      const contentEl = box.querySelector("#qr-content");
      contentEl.focus();
      const submit = async () => {
        const title = box.querySelector("#qr-title").value.trim();
        const content = contentEl.value;
        const project_id = box.querySelector("#qr-project").value || null;
        const record_date = box.querySelector("#qr-date").value || todayISO();
        const tags = box.querySelector("#qr-tags").value
          .split(/[,，]/)
          .map((s) => s.trim())
          .filter(Boolean);
        if (!title && !content.trim()) {
          showToast("请输入记录标题或内容", "warning");
          return;
        }
        const submitBtn = box.querySelector("#qr-submit");
        if (submitBtn.disabled) return;
        submitBtn.disabled = true;
        const isInbox = !project_id && !title;
        try {
          const rec = await api.post("/records", {
            title,
            content,
            project_id,
            record_date,
            tags,
            source: isInbox ? "inbox" : record_date === todayISO() ? "manual" : "backfill",
            status: isInbox ? "inbox" : "active",
          });
          showToast(isInbox ? "已保存到 Inbox 收件箱" : "工作记录已保存", "success");
          close();
          onCreated?.(rec);
        } catch (err) {
          showToast(err.message, "error");
        } finally {
          submitBtn.disabled = false;
        }
      };
      box.querySelector("#qr-cancel").onclick = close;
      box.querySelector("#qr-submit").onclick = submit;
      contentEl.addEventListener("keydown", (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
          e.preventDefault();
          submit();
        }
      });
    },
  });
}

export function openQuickTaskModal(onCreated) {
  const projOpts = store.projects
    .map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`)
    .join("");
  openModal({
    title: "✅ 新建任务 (Ctrl+Shift+T)",
    bodyHtml: `
      <div class="form-group"><label class="form-label">任务标题 *</label><input id="qt-title" class="input" placeholder="要做什么任务？" /></div>
      <div class="form-group"><label class="form-label">描述</label><textarea id="qt-desc" class="textarea" rows="3"></textarea></div>
      <div class="grid-2">
        <div class="form-group"><label class="form-label">优先级</label><select id="qt-prio" class="select"><option value="P0">P0</option><option value="P1">P1</option><option value="P2" selected>P2</option><option value="P3">P3</option></select></div>
        <div class="form-group"><label class="form-label">截止日期</label><input id="qt-due" type="date" class="input" /></div>
      </div>
      <div class="form-group"><label class="form-label">所属项目</label><select id="qt-proj" class="select"><option value="">无</option>${projOpts}</select></div>
    `,
    footerHtml: `<button class="btn" id="qt-cancel">取消</button><button class="btn btn-primary" id="qt-submit">创建任务</button>`,
    onMount: (box, close) => {
      box.querySelector("#qt-title").focus();
      box.querySelector("#qt-cancel").onclick = close;
      box.querySelector("#qt-submit").onclick = async () => {
        const title = box.querySelector("#qt-title").value.trim();
        if (!title) return showToast("请输入任务标题", "warning");
        try {
          const task = await api.post("/tasks", {
            title,
            description: box.querySelector("#qt-desc").value,
            priority: box.querySelector("#qt-prio").value,
            due_date: box.querySelector("#qt-due").value || null,
            project_id: box.querySelector("#qt-proj").value || null,
          });
          await refreshLookups();
          showToast("任务已创建", "success");
          close();
          onCreated?.(task);
        } catch (err) {
          showToast(err.message, "error");
        }
      };
    },
  });
}

export function openQuickProblemModal(onCreated) {
  const projOpts = store.projects
    .map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`)
    .join("");
  openModal({
    title: "🎯 记录问题 (Ctrl+Shift+P)",
    bodyHtml: `
      <div class="form-group"><label class="form-label">问题标题 *</label><input id="qp-title" class="input" placeholder="简述遇到的问题…" /></div>
      <div class="grid-2">
        <div class="form-group"><label class="form-label">严重程度</label><select id="qp-sev" class="select"><option value="low">low</option><option value="medium" selected>medium</option><option value="high">high</option><option value="critical">critical</option></select></div>
        <div class="form-group"><label class="form-label">所属项目</label><select id="qp-proj" class="select"><option value="">无</option>${projOpts}</select></div>
      </div>
      <div class="form-group"><label class="form-label">问题现象</label><textarea id="qp-phenom" class="textarea" rows="3"></textarea></div>
    `,
    footerHtml: `<button class="btn" id="qp-cancel">取消</button><button class="btn btn-primary" id="qp-submit">创建问题</button>`,
    onMount: (box, close) => {
      box.querySelector("#qp-title").focus();
      box.querySelector("#qp-cancel").onclick = close;
      box.querySelector("#qp-submit").onclick = async () => {
        const title = box.querySelector("#qp-title").value.trim();
        if (!title) return showToast("请输入问题标题", "warning");
        try {
          const prob = await api.post("/problems", {
            title,
            severity: box.querySelector("#qp-sev").value,
            project_id: box.querySelector("#qp-proj").value || null,
            phenomenon: box.querySelector("#qp-phenom").value,
          });
          await refreshLookups();
          showToast("问题已记录", "success");
          close();
          onCreated?.(prob);
        } catch (err) {
          showToast(err.message, "error");
        }
      };
    },
  });
}

async function refreshSyncIndicator() {
  if (!isAuthenticated() || window.location.hash.startsWith("#/share")) return;
  const badge = document.getElementById("sync-badge");
  const text = document.getElementById("sync-badge-text");
  const footerSync = document.getElementById("status-sync");
  try {
    const st = await getSyncOverview();
    const label = syncStatusLabel(st);
    if (badge && text) {
      const failed = st.sync_enabled && st.status === "failed";
      badge.classList.toggle("failed", failed);
      badge.title = failed ? st.error_message || label : "查看同步状态";
      badge.href = "#/settings?module=sync";
      text.textContent = label;
    }
    if (footerSync) {
      footerSync.textContent = st.sync_enabled && st.last_sync_at
        ? `${label} (${st.last_sync_at.slice(0, 16)})`
        : label;
    }
  } catch (_) {
    if (text) text.textContent = "同步状态未知";
    if (footerSync) footerSync.textContent = "同步状态未知";
    if (badge) {
      badge.classList.remove("failed");
      badge.title = "未能读取状态，请在系统配置中重试";
    }
  }
}

const THEME_STORAGE_KEY = "worklog_theme";
const THEME_MODES = ["system", "light", "dark"];
const THEME_LABELS = {
  system: "🖥️ 跟随系统",
  light: "☀️ 浅色",
  dark: "🌙 深色",
};
const colorSchemeQuery = window.matchMedia?.("(prefers-color-scheme: dark)");

function resolveTheme(mode) {
  if (mode === "system") {
    return colorSchemeQuery?.matches ? "dark" : "light";
  }
  return mode === "dark" ? "dark" : "light";
}

/**
 * Apply theme mode ("system" | "light" | "dark"), sync DOM dataset and toggle button,
 * and persist preference to localStorage.
 */
export function applyTheme(mode, { persist = true } = {}) {
  const normalized = THEME_MODES.includes(mode) ? mode : "system";
  const resolved = resolveTheme(normalized);
  document.documentElement.dataset.theme = resolved;
  document.documentElement.dataset.themeMode = normalized;
  if (persist) {
    try {
      localStorage.setItem(THEME_STORAGE_KEY, normalized);
    } catch (_) {}
  }
  const btn = document.getElementById("theme-toggle-btn");
  if (btn) {
    btn.textContent = THEME_LABELS[normalized];
    btn.setAttribute("aria-label", `切换主题（当前：${THEME_LABELS[normalized]}）`);
  }
}

function closeMobileSidebar() {
  document.getElementById("sidebar")?.classList.remove("mobile-open");
  document.getElementById("sidebar-backdrop")?.classList.add("hidden");
}

function bindGlobalEvents() {
  let initialThemeMode = "system";
  try {
    initialThemeMode = localStorage.getItem(THEME_STORAGE_KEY) || "system";
  } catch (_) {}
  applyTheme(initialThemeMode, { persist: false });

  colorSchemeQuery?.addEventListener?.("change", () => {
    if ((document.documentElement.dataset.themeMode || "system") === "system") {
      applyTheme("system", { persist: false });
    }
  });

  document.getElementById("theme-toggle-btn")?.addEventListener("click", () => {
    const current = document.documentElement.dataset.themeMode || "system";
    const next = THEME_MODES[(THEME_MODES.indexOf(current) + 1) % THEME_MODES.length];
    applyTheme(next);
  });

  document.getElementById("menu-toggle-btn")?.addEventListener("click", () => {
    const sidebar = document.getElementById("sidebar");
    const backdrop = document.getElementById("sidebar-backdrop");
    const isOpen = sidebar?.classList.toggle("mobile-open");
    backdrop?.classList.toggle("hidden", !isOpen);
  });

  document.getElementById("sidebar-backdrop")?.addEventListener("click", closeMobileSidebar);

  document.getElementById("sidebar")?.addEventListener("click", (e) => {
    if (e.target.closest(".nav-item")) {
      closeMobileSidebar();
    }
  });

  const triggerQuick = () => {
    closeMobileSidebar();
    openQuickRecordModal(() => navigate());
  };
  document.getElementById("quick-record-btn")?.addEventListener("click", triggerQuick);
  document.getElementById("sidebar-quick-btn")?.addEventListener("click", triggerQuick);
  document.getElementById("mobile-fab")?.addEventListener("click", triggerQuick);

  document.getElementById("logout-btn")?.addEventListener("click", async () => {
    closeMobileSidebar();
    try {
      await api.post("/auth/logout");
    } catch (_) {}
    unloadAllPlugins();
    clearToken();
    window.location.hash = "#/login";
  });

  const searchInp = document.getElementById("global-search-input");
  searchInp?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      const q = searchInp.value.trim();
      if (q) {
        closeMobileSidebar();
        window.location.hash = `#/search?q=${encodeURIComponent(q)}`;
      }
    }
  });

  const openCmd = () =>
    openCommandPalette({
      onQuickRecord: triggerQuick,
      onQuickTask: () => openQuickTaskModal(() => navigate()),
      onQuickProblem: () => openQuickProblemModal(() => navigate()),
      onCycleTheme: () => document.getElementById("theme-toggle-btn")?.click(),
    });
  document.getElementById("cmd-palette-trigger")?.addEventListener("click", openCmd);

  document.addEventListener("keydown", (e) => {
    if (!isAuthenticated()) return;
    if (e.key === "Escape") {
      if (isCommandPaletteOpen()) closeCommandPalette();
      closeModal();
      closeMobileSidebar();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      openCmd();
    } else if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "t") {
      e.preventDefault();
      openQuickTaskModal(() => navigate());
    } else if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "p") {
      e.preventDefault();
      openQuickProblemModal(() => navigate());
    } else if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === "n") {
      e.preventDefault();
      triggerQuick();
    }
  });
}

async function boot() {
  bindGlobalEvents();
  bindProjectFilters();
  window.addEventListener("hashchange", async () => {
    closeMobileSidebar();
    if (await navigate()) recordRecentPluginByRoute(parseHash().route);
  });
  if (isAuthenticated()) {
    await refreshLookups();
    await loadActivePlugins();
    refreshSyncIndicator();
  }
  if (await navigate()) recordRecentPluginByRoute(parseHash().route);
  setInterval(refreshSyncIndicator, 60000);
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
}

boot();
