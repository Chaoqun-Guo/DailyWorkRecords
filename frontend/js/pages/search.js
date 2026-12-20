import { api } from "../api.js";
import { renderPagination } from "../components/pagination.js";
import { emptyState, skeletonLines } from "../components/skeleton.js";
import { showToast } from "../components/toast.js";
import { store } from "../state.js";
import { debounce, entityHref, escapeHtml, renderSafeMarkdown, sanitizeSnippet } from "../utils.js";

const ENTITY_LABELS = {
  record: "工作记录",
  task: "任务",
  problem: "问题",
  knowledge: "知识库",
  report: "报告",
};

export async function renderSearch(container, { query }) {
  const initQ = query.get("q") || "";
  const initMode = query.get("mode") || "fts";
  let page = 1;
  const pageSize = 20;
  let ragMessages = [];
  let ragLoading = false;
  let ragProjDirty = false;
  let ragTypesDirty = false;

  const typeOptionsHtml = `
    <option value="">全部类型</option>
    <option value="record">工作记录</option>
    <option value="task">任务</option>
    <option value="problem">问题</option>
    <option value="knowledge">知识库</option>
    <option value="report">报告</option>
  `;
  const projOptionsHtml = `
    <option value="">全部项目</option>
    ${store.projects.map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join("")}
  `;

  container.innerHTML = `
    <div class="page-header">
      <h1 class="page-title">全文搜索</h1>
    </div>
    <div class="card" style="margin-bottom:16px">
      <div style="display:flex;gap:8px;margin-bottom:10px;flex-wrap:wrap">
        <input id="sr-q" class="input" style="flex:1;min-width:220px" value="${escapeHtml(initQ)}" placeholder="输入关键词搜索工作记录、任务、问题、知识文档…" autofocus />
        <select id="sr-mode" class="select" style="width:155px" title="检索模式">
          <option value="fts" ${initMode === "fts" ? "selected" : ""}>精准全文 (FTS5)</option>
          <option value="hybrid" ${initMode === "hybrid" ? "selected" : ""}>混合语义 (Hybrid)</option>
          <option value="semantic" ${initMode === "semantic" ? "selected" : ""}>纯语义向量</option>
        </select>
        <button id="sr-btn" class="btn btn-primary btn-sm">搜索</button>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
        <select id="sr-types" class="select" style="width:140px">${typeOptionsHtml}</select>
        <select id="sr-proj" class="select" style="width:150px">${projOptionsHtml}</select>
        <select id="sr-tag" class="select" style="width:150px">
          <option value="">全部标签</option>
          ${store.tags.map((t) => `<option value="${escapeHtml(t.name)}">${escapeHtml(t.name)}</option>`).join("")}
        </select>
        <input id="sr-start" type="date" class="input" style="width:145px" title="开始日期" />
        <span>~</span>
        <input id="sr-end" type="date" class="input" style="width:145px" title="结束日期" />
      </div>
    </div>

    <details class="card rag-panel" id="rag-panel" open>
      <summary class="rag-panel-summary">
        <span>🤖 AI 知识问答</span>
        <span style="font-size:12px;font-weight:400;color:var(--color-text-muted)">基于本地工作记录、任务、问题与知识库多轮问答</span>
      </summary>
      <div class="rag-panel-body">
        <div class="rag-scope-bar">
          <label style="font-size:12px;color:var(--color-text-secondary)">检索范围:</label>
          <select id="rag-types" class="select select-sm" style="width:140px">${typeOptionsHtml}</select>
          <select id="rag-proj" class="select select-sm" style="width:150px">${projOptionsHtml}</select>
        </div>
        <div id="rag-messages" class="rag-messages"></div>
        <div class="rag-input-row">
          <textarea id="rag-question" class="textarea" rows="2" placeholder="向个人知识库提问，支持多轮追问… (Ctrl+Enter 发送)"></textarea>
          <div class="rag-actions">
            <button type="button" class="btn btn-sm" id="rag-clear-btn">清空对话</button>
            <button type="button" class="btn btn-primary btn-sm" id="rag-send-btn">发送提问 (Ctrl+Enter)</button>
          </div>
        </div>
      </div>
    </details>

    <div id="sr-results"></div>
    <div id="sr-pagination"></div>
  `;

  function renderRagMessages() {
    const box = container.querySelector("#rag-messages");
    if (!box) return;
    if (!ragMessages.length && !ragLoading) {
      box.innerHTML = `<div class="rag-empty-hint">输入问题开始基于本地知识库的问答，支持引用来源跳转与多轮追问。</div>`;
      return;
    }
    const itemsHtml = ragMessages
      .map((msg) => {
        if (msg.role === "user") {
          return `<div class="rag-msg rag-msg--user">${escapeHtml(msg.content)}</div>`;
        }
        if (msg.isError) {
          return `<div class="rag-msg rag-msg--assistant"><div class="ai-offline-banner">${escapeHtml(msg.answer)}</div></div>`;
        }
        const offlineBanner =
          msg.available === false
            ? `<div class="ai-offline-banner">当前处于离线/降级模式（未启用 LLM），以下为基于本地检索原文摘录：</div>`
            : "";
        const citations = Array.isArray(msg.citations) ? msg.citations : [];
        const citationsHtml = citations.length
          ? `<div class="rag-citations">${citations
              .map((c) => {
                const typeLabel = ENTITY_LABELS[c.entity_type] || c.entity_type || "";
                const typePart = typeLabel ? `${escapeHtml(typeLabel)} · ` : "";
                const datePart = c.date ? ` · ${escapeHtml(c.date)}` : "";
                return `<a href="${escapeHtml(entityHref(c.entity_type, c.id))}" class="rag-citation-chip" title="${escapeHtml(c.snippet || "")}">[${escapeHtml(c.index)}] ${typePart}${escapeHtml(c.title)}${datePart}</a>`;
              })
              .join("")}</div>`
          : "";
        return `
          <div class="rag-msg rag-msg--assistant">
            ${offlineBanner}
            <div class="markdown-body">${renderSafeMarkdown(msg.answer)}</div>
            ${citationsHtml}
          </div>`;
      })
      .join("");
    const loadingHtml = ragLoading
      ? `<div class="rag-msg rag-msg--assistant" style="color:var(--color-text-muted)">正在检索本地资料并生成回答…</div>`
      : "";
    box.innerHTML = itemsHtml + loadingHtml;
    box.scrollTop = box.scrollHeight;
  }

  async function sendRagQuestion() {
    if (ragLoading) return;
    const questionEl = container.querySelector("#rag-question");
    const sendBtn = container.querySelector("#rag-send-btn");
    const clearBtn = container.querySelector("#rag-clear-btn");
    const question = questionEl.value.trim();
    if (!question) {
      showToast("请输入提问内容", "warning");
      questionEl.focus();
      return;
    }

    const history = ragMessages
      .filter((m) => !m.isError && m.content && m.content.trim())
      .slice(-6)
      .map((m) => ({
        role: m.role,
        content: m.content.trim().slice(0, 2000),
      }));

    ragMessages.push({ role: "user", content: question });
    questionEl.value = "";
    ragLoading = true;
    questionEl.disabled = true;
    sendBtn.disabled = true;
    clearBtn.disabled = true;
    sendBtn.textContent = "思考中…";
    renderRagMessages();

    try {
      const proj = container.querySelector("#rag-proj").value || null;
      const types = container.querySelector("#rag-types").value || null;
      const res = await api.post("/knowledge/rag-ask", {
        question: question.slice(0, 2000),
        history,
        project_id: proj,
        types,
      });
      if (!questionEl.isConnected) return;
      const answerText = res?.answer || "";
      ragMessages.push({
        role: "assistant",
        content: answerText,
        answer: answerText,
        available: res?.available,
        citations: Array.isArray(res?.citations) ? res.citations : [],
        message: res?.message || "",
      });
    } catch (err) {
      if (!questionEl.isConnected) return;
      const msg = `问答请求失败：${err.message || "未知错误"}`;
      ragMessages.push({ role: "assistant", isError: true, content: "", answer: msg });
      showToast(err.message || "AI 问答请求失败", "error");
    } finally {
      ragLoading = false;
      if (!questionEl.isConnected) return;
      questionEl.disabled = false;
      sendBtn.disabled = false;
      clearBtn.disabled = false;
      sendBtn.textContent = "发送提问 (Ctrl+Enter)";
      renderRagMessages();
      questionEl.focus();
    }
  }

  let searchSequence = 0;
  async function runSearch() {
    const sequence = ++searchSequence;
    const q = container.querySelector("#sr-q").value.trim();
    const out = container.querySelector("#sr-results");
    const pagEl = container.querySelector("#sr-pagination");
    pagEl.innerHTML = "";
    if (!q) {
      out.innerHTML = emptyState("🔍", "输入至少 1 个字符开始检索");
      return;
    }
    out.innerHTML = skeletonLines(4);
    const qs = new URLSearchParams({ q, page: String(page), page_size: String(pageSize) });
    const mode = container.querySelector("#sr-mode")?.value || "fts";
    if (mode !== "fts") qs.set("mode", mode);
    const types = container.querySelector("#sr-types").value;
    const proj = container.querySelector("#sr-proj").value;
    const tag = container.querySelector("#sr-tag").value;
    const start = container.querySelector("#sr-start").value;
    const end = container.querySelector("#sr-end").value;
    if (types) qs.set("types", types);
    if (proj) qs.set("project_id", proj);
    if (tag) qs.set("tags", tag);
    if (start) qs.set("start_date", start);
    if (end) qs.set("end_date", end);

    try {
      const res = await api.get(`/search?${qs.toString()}`);
      if (sequence !== searchSequence) return;
      renderPagination(pagEl, {
        page,
        pageSize,
        total: res.total,
        onPageChange: (p) => { page = p; runSearch(); },
      });
      if (!res.items.length) {
        out.innerHTML = emptyState("🔍", "未找到匹配结果，试试调整关键词或筛选条件");
        return;
      }
      out.innerHTML = `
        <div style="font-size:12px;color:var(--color-text-secondary);margin-bottom:8px">共找到 ${res.total} 条结果</div>
        ${res.items
          .map((it) => {
            const href = entityHref(it.entity_type, it.id);
            return `
              <a href="${href}" class="card" style="display:block;margin-bottom:10px">
                <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
                  <strong><span class="badge">${escapeHtml(it.entity_type)}</span> ${escapeHtml(it.title)}</strong>
                  <span style="font-size:12px;color:var(--color-text-muted)">${escapeHtml(it.date)}</span>
                </div>
                <div style="font-size:13px;color:var(--color-text-secondary)">${sanitizeSnippet(it.snippet)}</div>
              </a>`;
          })
          .join("")}
      `;
    } catch (err) {
      if (sequence !== searchSequence) return;
      out.innerHTML = `<div class="card">搜索失败: ${escapeHtml(err.message)}</div>`;
    }
  }

  const resetAndSearch = () => { page = 1; runSearch(); };
  container.querySelector("#sr-q").addEventListener("input", debounce(resetAndSearch, 300));
  container.querySelector("#sr-btn").onclick = resetAndSearch;
  container.querySelector("#sr-mode").onchange = resetAndSearch;
  container.querySelector("#sr-types").onchange = () => {
    if (!ragTypesDirty) {
      container.querySelector("#rag-types").value = container.querySelector("#sr-types").value;
    }
    resetAndSearch();
  };
  container.querySelector("#sr-proj").onchange = () => {
    if (!ragProjDirty) {
      container.querySelector("#rag-proj").value = container.querySelector("#sr-proj").value;
    }
    resetAndSearch();
  };
  container.querySelector("#sr-tag").onchange = resetAndSearch;
  container.querySelector("#sr-start").onchange = resetAndSearch;
  container.querySelector("#sr-end").onchange = resetAndSearch;

  container.querySelector("#rag-types").onchange = () => { ragTypesDirty = true; };
  container.querySelector("#rag-proj").onchange = () => { ragProjDirty = true; };
  container.querySelector("#rag-send-btn").onclick = sendRagQuestion;
  container.querySelector("#rag-clear-btn").onclick = () => {
    if (ragLoading) return;
    ragMessages = [];
    renderRagMessages();
  };
  container.querySelector("#rag-question").addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      sendRagQuestion();
    }
  });

  renderRagMessages();
  for (const [id, key] of [["types", "types"], ["proj", "project_id"], ["tag", "tags"],
                           ["start", "start_date"], ["end", "end_date"]]) {
    const control = container.querySelector("#sr-" + id);
    control.value = query.get(key) || "";
    if (!control.value) control.value = "";
    const rag = container.querySelector("#rag-" + id);
    if (rag) rag.value = control.value;
  }
  container.querySelector("#sr-q")?.focus();
  await runSearch();
}
