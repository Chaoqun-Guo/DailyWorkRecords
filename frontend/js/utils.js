import { getToken } from "./auth.js";

export function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function syncStatusLabel(st) {
  if (!st.sync_enabled) return "本地模式";
  if (st.status === "failed") {
    switch (st.error_code) {
      case "SOURCE_ANOMALOUS_SHRINK": return "已暂停（文件骤减）";
      case "SOURCE_EMPTY": return "已暂停（源文件过少）";
      case "REMOTE_DELETE_THRESHOLD_EXCEEDED": return "已暂停（删除超限）";
      case "REMOTE_VERIFY_FAILED": return "远端复核失败";
      default: return "同步失败";
    }
  }
  if (st.status === "success") return "同步成功";
  if (st.status === "running") return "同步中";
  return st.status === "idle" ? "等待同步" : "同步状态未知";
}

export function debounce(fn, delay = 300) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), delay);
  };
}

export function todayISO() {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

export function currentWeekBounds() {
  const now = new Date();
  const day = now.getDay(); // 0=Sun..6=Sat
  const diffToMon = day === 0 ? -6 : 1 - day;
  const mon = new Date(now);
  mon.setDate(now.getDate() + diffToMon);
  const sun = new Date(mon);
  sun.setDate(mon.getDate() + 6);
  const fmt = (d) =>
    `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  return { start: fmt(mon), end: fmt(sun) };
}

export function sourceRecordLink({ source_record_id: id, source_record_available }) {
  if (source_record_available === false) return '<span class="badge">原记录不可用</span>';
  if (!id || typeof id !== "string") return "";
  return `<a class="btn btn-sm" data-source-record href="#/notes/${encodeURIComponent(id)}">← 查看原记录</a>`;
}

export function entityHref(entityType, id) {
  if (entityType === "record") return `#/notes/${id}`;
  if (entityType === "project") return `#/projects/${id}`;
  if (entityType === "problem") return `#/problems/${id}`;
  if (entityType === "task") return `#/tasks/${id}`;
  if (entityType === "knowledge") return `#/knowledge/${id}`;
  if (entityType === "report") return `#/reports/${id}`;
  return "#/dashboard";
}

export function formatTimeShort(isoStr) {
  if (!isoStr) return "";
  return isoStr.replace("T", " ").slice(0, 16);
}

export function authMediaUrl(url) {
  if (!url) return "";
  if (!/^\/api\/v1\/attachments\/[a-zA-Z0-9_-]+(?:[?#].*)?$/.test(url)) return url;
  const token = getToken();
  if (!token) return url;
  const parsed = new URL(url, "https://local.invalid");
  parsed.searchParams.set("token", token);
  return parsed.pathname + parsed.search + parsed.hash;
}

let mdInstance = null;
function getMd() {
  if (mdInstance) return mdInstance;
  if (window.markdownit) {
    mdInstance = window.markdownit({
      html: false,
      linkify: true,
      breaks: true,
      highlight: (str, lang) => {
        if (window.hljs && lang && window.hljs.getLanguage(lang)) {
          try {
            return window.hljs.highlight(str, { language: lang }).value;
          } catch (_) {}
        }
        return "";
      },
    });
  }
  return mdInstance;
}

export function renderSafeMarkdown(rawText) {
  const text = String(rawText || "");
  // Convert [[target|label]] or [[target]] to safe internal search links before render
  const withWiki = text.replace(/\[\[([^\[\]]+)\]\]/g, (_, inner) => {
    const parts = inner.split("|");
    const target = parts[0].trim();
    const label = (parts[1] || parts[0]).trim();
    return `[${label}](#/search?q=${encodeURIComponent(target)})`;
  });

  const md = getMd();
  const rawHtml = md ? md.render(withWiki) : `<pre>${escapeHtml(text)}</pre>`;
  if (window.DOMPurify) {
    const content = window.DOMPurify.sanitize(rawHtml, {
      FORBID_TAGS: ["script", "iframe", "object", "embed", "style"],
      FORBID_ATTR: ["onerror", "onload", "onclick", "onmouseover"],
      RETURN_DOM_FRAGMENT: true,
    });
    // Only attach credentials to a complete local URL, never Markdown text or external links.
    for (const node of content.querySelectorAll("img[src], a[href]")) {
      const attr = node.matches("img") ? "src" : "href";
      const original = node.getAttribute(attr);
      const target = authMediaUrl(original);
      if (target !== original) node.setAttribute(attr, target);
    }
    const wrapper = document.createElement("template");
    wrapper.content.append(content);
    return wrapper.innerHTML;
  }
  return escapeHtml(text).replace(/\n/g, "<br>");
}

export function sanitizeSnippet(snippetHtml) {
  if (window.DOMPurify) {
    return window.DOMPurify.sanitize(String(snippetHtml || ""), {
      ALLOWED_TAGS: ["mark"],
      ALLOWED_ATTR: [],
    });
  }
  return escapeHtml(snippetHtml);
}

export async function copyToClipboard(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    await navigator.clipboard.writeText(text);
    return true;
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  document.body.appendChild(ta);
  ta.select();
  document.execCommand("copy");
  ta.remove();
  return true;
}

export function isSpeechSupported() {
  return Boolean(window.SpeechRecognition || window.webkitSpeechRecognition);
}

export function startVoiceDictation({ onResult, onEnd, onError }) {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) {
    onError?.("当前浏览器不支持 Web Speech API 语音识别");
    return null;
  }
  const rec = new SR();
  rec.lang = "zh-CN";
  rec.continuous = true;
  rec.interimResults = true;
  rec.onresult = (event) => {
    let transcript = "";
    for (let i = event.resultIndex; i < event.results.length; i++) {
      transcript += event.results[i][0].transcript;
    }
    onResult?.(transcript, event.results[event.results.length - 1].isFinal);
  };
  rec.onerror = (e) => onError?.(e.error || "语音识别出错");
  rec.onend = () => onEnd?.();
  rec.start();
  return rec;
}
