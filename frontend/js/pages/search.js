import { api } from "../api.js";
import { renderPagination } from "../components/pagination.js";
import { emptyState, skeletonLines } from "../components/skeleton.js";
import { showToast } from "../components/toast.js";
import { store, refreshLookups } from "../state.js";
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
    ${store.projects.map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)}</option>`).join("")}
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
        <select data-project-filter id="sr-proj" class="select" style="width:150px">${projOptionsHtml}</select>
        <select id="sr-tag" class="select" style="width:150px">
          <option value="">全部标签</option>
          ${store.tags.map((t) => `<option value="${escapeHtml(t.name)}">${escapeHtml(t.name)}</option>`).join("")}
        </select>
        <button type="button" id="sr-clear" class="btn btn-sm">清空筛选</button>
        <input id="sr-start" type="date" class="input" style="width:145px" title="开始日期" />
        <span>~</span>
        <input id="sr-end" type="date" class="input" style="width:145px" title="结束日期" />
      </div>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:10px">
        <select class="select" id="sr-saved" aria-label="本机常用搜索" style="max-width:220px"></select>
        <button class="btn btn-sm" id="sr-save">保存到本机</button>
        <button class="btn btn-sm" id="sr-forget">删除所选</button>
        <label><input type="checkbox" id="sr-cross"> 跨页保留勾选（最多 100 条）</label>
        <small>Enter 搜索 · 仅在私人设备保存条件</small>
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
          <select data-project-filter id="rag-proj" class="select select-sm" style="width:150px">${projOptionsHtml}</select>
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

  const fieldIds = ["q","mode","types","proj","tag","start","end"];
  const control = id => container.querySelector("#sr-" + id);
  const saved = control("saved");
  const storageKey = "dwr.search.presets.v1";
  const cross = control("cross");
  const picked = new Set();
  let selectionScope;
  const criteria = () => fieldIds.map(id => control(id).value);
  function readSaved() {
    const rows = JSON.parse(localStorage.getItem(storageKey) || "[]");
    if (!Array.isArray(rows) || !rows.every(row => Array.isArray(row) && row.length === fieldIds.length &&
        row.every(value => typeof value === "string"))) throw new Error("本机条件格式异常");
    return rows;
  }
  function drawSaved(rows, index = -1) {
    saved.replaceChildren(new Option("常用搜索", ""));
    rows.forEach(row => saved.add(new Option(row.filter(Boolean).join(" · "), JSON.stringify(row))));
    saved.selectedIndex = index + 1;
    control("forget").disabled = index < 0;
  }
  try { drawSaved(readSaved()); } catch {
    saved.disabled = control("forget").disabled = control("save").disabled = true;
    saved.add(new Option("本机存储不可用"));
  }
  control("save").onclick = () => {
    if (!control("q").value.trim()) return showToast("请先输入关键词", "warning");
    if (control("start").value > control("end").value && control("end").value) return showToast("日期范围无效", "warning");
    try {
      const rows = readSaved().filter(row => JSON.stringify(row) !== JSON.stringify(criteria()));
      if (rows.length >= 20) return showToast("最多保存 20 组，请先删除旧条件", "warning");
      rows.unshift(criteria());
      localStorage.setItem(storageKey, JSON.stringify(rows));
      drawSaved(rows, 0);
    } catch { showToast("本机保存失败", "error"); }
  };
  control("forget").onclick = () => {
    try {
      const rows = readSaved().filter(row => JSON.stringify(row) !== saved.value);
      localStorage.setItem(storageKey, JSON.stringify(rows));
      drawSaved(rows);
    } catch { showToast("本机删除失败", "error"); }
  };
  saved.onchange = () => {
    control("forget").disabled = !saved.value;
    if (!saved.value) return;
    const row = JSON.parse(saved.value);
    for (const [i, id] of fieldIds.entries()) {
      const probe = control(id).cloneNode(true);
      probe.value = row[i];
      if (probe.value !== row[i]) return showToast("条件已失效，请核对项目或标签", "warning");
    }
    fieldIds.forEach((id, i) => { control(id).value = row[i]; });
    if (!ragTypesDirty) container.querySelector("#rag-types").value = control("types").value;
    if (!ragProjDirty) container.querySelector("#rag-proj").value = control("proj").value;
    return resetAndSearch();
  };
  cross.onchange = () => { picked.clear(); return runSearch(); };
  control("q").onkeydown = event => {
    if (!event.isComposing && event.key === "Enter") { event.preventDefault(); resetAndSearch(); }
  };

  let searchSequence = 0;
  let batchBusy = false;
  function bindRecordTags(out, sequence) {
    const boxes = [...out.querySelectorAll("[data-sr-record]")];
    if (!boxes.length && !picked.size) return;
    boxes.forEach(b => { b.checked = picked.has(b.dataset.srRecord); });
    const bar = document.createElement("div");
    bar.className = "card";
    bar.style.cssText = "display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px";
    bar.innerHTML = `
      <label><input type="checkbox" id="sr-all"> 本页工作记录</label>
      <span id="sr-count" role="status"></span>
      <input id="sr-tags" class="input" style="flex:1;min-width:150px" aria-label="追加标签" placeholder="标签用逗号分隔，保留原标签">
      <button class="btn btn-sm btn-primary" id="sr-apply">追加标签</button>
      <select id="sr-target" class="select" style="max-width:180px" aria-label="改归项目">
        <option value="">选择目标项目</option>
        ${store.projects.map(p => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)}</option>`).join("")}
      </select>
      <button class="btn btn-sm" id="sr-move">改归项目</button>
      <button class="btn btn-sm" id="sr-deselect">清除勾选</button>`;
    out.prepend(bar);
    const all = bar.querySelector("#sr-all");
    const count = bar.querySelector("#sr-count");
    const tags = bar.querySelector("#sr-tags");
    const apply = bar.querySelector("#sr-apply");
    const move = bar.querySelector("#sr-move");
    const target = bar.querySelector("#sr-target");
    target.onchange = update;
    bar.querySelector("#sr-deselect").onclick = () => {
      boxes.forEach(b => { b.checked = false; });
      picked.clear();
      update();
    };
    const selected = () => [...picked];
    const names = () => [...new Set(tags.value.split(/[,，]/).map(s => s.trim()).filter(Boolean))];
    function update() {
      for (const b of boxes) {
        if (b.checked) picked.add(b.dataset.srRecord);
        else picked.delete(b.dataset.srRecord);
      }
      const n = picked.size;
      const here = boxes.filter(b => b.checked).length;
      all.disabled = !boxes.length;
      all.indeterminate = here > 0 && here < boxes.length;
      all.checked = !!here && here === boxes.length;
      count.textContent = cross.checked ? `已选 ${n} 条（本页 ${here}）` + (n > 100 ? "，请减至 100 条" : "") : `已选 ${n}/${boxes.length}`;
      apply.disabled = batchBusy || !n || n > 100 || !names().length;
      move.disabled = batchBusy || !n || n > 100 || !target.value;
    }
    all.onchange = () => { boxes.forEach(b => { b.checked = all.checked; }); update(); };
    boxes.forEach(b => { b.onchange = update; });
    tags.oninput = update;
    apply.onclick = () => submit(false);
    move.onclick = () => submit(true);
    async function submit(moving) {
      if (batchBusy || (moving ? move : apply).disabled || sequence !== searchSequence || !bar.isConnected) return;
      if (JSON.stringify(criteria()) !== selectionScope) return resetAndSearch();
      const ids = selected();
      if (moving && !window.confirm(`确认将所选 ${ids.length} 条记录（包括其他页）改归「${target.selectedOptions[0].text}」？会替换原项目。`)) return;
      if (!moving && cross.checked && !window.confirm(`确认给所选 ${ids.length} 条记录（含其他页）追加标签「${names().join("、")}」？`)) return;
      batchBusy = true;
      out.inert = true;
      update();
      try {
        const result = await api.post("/records/batch", moving
          ? {ids, action:"assign_project", payload:{project_id:target.value}}
          : {ids, action:"add_tags", payload:{tags:names()}});
        if (result?.affected !== ids.length) throw new Error("服务返回数量不符");
        showToast(`已为 ${ids.length} 条工作记录${moving ? "更改项目" : "追加标签"}`, "success");
        await refreshLookups();
        const filter = container.querySelector("#sr-tag");
        if (filter?.isConnected) {
          const known = new Set([...filter.options].map(o => o.value));
          for (const t of store.tags) if (!known.has(t.name)) filter.add(new Option(t.name, t.name));
        }
      } catch (error) {
        showToast("批量编辑未确认，请刷新核对。" + error.message, "error");
      } finally {
        picked.clear();
        batchBusy = false;
        out.inert = false;
        if (out.isConnected) await runSearch();
      }
    }
    update();
  }

  async function runSearch() {
    if (!container.querySelector("#sr-q")) return;
    const scope = JSON.stringify(criteria());
    if (!cross.checked || scope !== selectionScope) picked.clear();
    selectionScope = scope;
    const sequence = ++searchSequence;
    const q = container.querySelector("#sr-q").value.trim();
    const out = container.querySelector("#sr-results");
    const pagEl = container.querySelector("#sr-pagination");
    pagEl.innerHTML = "";
    if (batchBusy) {
      out.innerHTML = skeletonLines(2);
      return;
    }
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
    if (start && end && start > end) {
      out.innerHTML = emptyState("📅", "开始日期不能晚于结束日期");
      return;
    }
    if (types) qs.set("types", types);
    if (proj) qs.set("project_id", proj);
    if (tag) qs.set("tags", tag);
    if (start) qs.set("start_date", start);
    if (end) qs.set("end_date", end);

    try {
      const res = await api.get(`/search?${qs.toString()}`);
      if (sequence !== searchSequence) return;
      if (page > 1 && !res.items.length) {
        page = 1;
        return runSearch();
      }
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
              <div class="card" style="display:flex;align-items:center;gap:12px;margin-bottom:10px">
              ${it.entity_type === "record" ? `<input type="checkbox" aria-label="选择工作记录 ${escapeHtml(it.title)}" data-sr-record="${escapeHtml(it.id)}">` : ""}
              <a href="${escapeHtml(href)}" style="display:block;flex:1;min-width:0;overflow-wrap:anywhere">
                <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
                  <strong><span class="badge">${escapeHtml(it.entity_type)}</span> ${escapeHtml(it.title)}</strong>
                  <span style="font-size:12px;color:var(--color-text-muted)">${escapeHtml(it.date)}</span>
                </div>
                <div style="font-size:13px;color:var(--color-text-secondary)">${sanitizeSnippet(it.snippet)}</div>
              </a>
              <button class="btn btn-sm" data-trace="${escapeHtml(it.id)}" data-kind="${escapeHtml(it.entity_type)}">关联追溯</button>
              </div>`;
          })
          .join("")}
      `;
      bindRecordTags(out, sequence);
      for (const button of out.querySelectorAll("[data-trace]")) {
        const panel = document.createElement("div");
        panel.className = "card";
        panel.hidden = true;
        button.parentElement.after(panel);
        const load = async num => {
          const params = new URLSearchParams({ kind: button.dataset.kind, key: button.dataset.trace, page: num });
          button.disabled = true;
          panel.hidden = false;
          panel.textContent = "正在追溯…";
          try {
            const data = await api.get("/search/trace?" + params);
            panel.innerHTML = `在另一条正文中粘贴此标记并保存即可关联
              <input class="input" aria-label="关联标记" readonly value="${escapeHtml(data.marker)}">
              <p>同项目、当前统计周期仅供对照，不代表原报告已采纳。</p>
              ${data.items.map(row => `<p><a href="${escapeHtml(entityHref(row.entity_type,row.id))}">${escapeHtml(row.reason)} · ${escapeHtml(ENTITY_LABELS[row.entity_type])} · ${escapeHtml(row.title)}</a></p>`).join("") || "暂无可追溯条目"}
              ${num > 1 ? '<button class="btn btn-sm" data-back>上一页</button>' : ""}
              ${data.more ? '<button class="btn btn-sm" data-next>下一页</button>' : ""}`;
            panel.querySelector("input").onclick = e => e.target.select();
            panel.querySelector("[data-back]")?.addEventListener("click", () => load(num - 1));
            panel.querySelector("[data-next]")?.addEventListener("click", () => load(num + 1));
          } catch (err) { panel.textContent = "追溯失败。" + err.message; }
          finally { button.disabled = false; }
        };
        button.onclick = () => panel.hidden ? load(1) : (panel.hidden = true);
      }
    } catch (err) {
      if (sequence !== searchSequence) return;
      out.innerHTML = `<div class="card">搜索失败: ${escapeHtml(err.message)}</div>`;
    }
  }

  const resetAndSearch = () => { picked.clear(); page = 1; return runSearch(); };
  const deferred = debounce(sequence => { if (sequence === searchSequence) resetAndSearch(); }, 300);
  container.querySelector("#sr-q").addEventListener("input", () => {
    picked.clear();
    ++searchSequence;
    container.querySelector("#sr-results").replaceChildren();
    container.querySelector("#sr-pagination").replaceChildren();
    deferred(searchSequence);
  });
  container.querySelector("#sr-clear").onclick = () => {
    for (const key of ["types","proj","tag","start","end"]) container.querySelector("#sr-" + key).value = "";
    if (!ragTypesDirty) container.querySelector("#rag-types").value = "";
    if (!ragProjDirty) container.querySelector("#rag-proj").value = "";
    return resetAndSearch();
  };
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
    const value = query.get(key) || "";
    if (value && ["proj", "tag"].includes(id) && ![...control.options].some(o => o.value === value)) {
      control.add(new Option(id === "proj" ? "指定项目（未载入）" : value, value));
      if (id === "proj") container.querySelector("#rag-proj").add(new Option("指定项目（未载入）", value));
    }
    control.value = value;
    if (!control.value) control.value = "";
    const rag = container.querySelector("#rag-" + id);
    if (rag) rag.value = control.value;
  }
  container.querySelector("#sr-q")?.focus();
  await runSearch();
}
