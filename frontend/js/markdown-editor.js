import { api } from "./api.js";
import { updateSaveStatus } from "./state.js";
import { debounce, escapeHtml, renderSafeMarkdown } from "./utils.js";
import { showToast } from "./components/toast.js";

// Only mounted editors participate. Detached pages must not retain drafts globally.
const navigationGuards = new WeakMap();

export function pendingMarkdownEditors(root) {
  if (!root) return [];
  return [...root.querySelectorAll(".md-editor")]
    .map(node => navigationGuards.get(node)).filter(guard => guard?.dirty());
}

// Keep the old scope visible until every pending write has succeeded.
export async function leaveProject(root, select, previous) {
  const pending = pendingMarkdownEditors(root);
  if (!pending.length) return true;
  select.value = previous;
  if (root.inert) return false;
  root.inert = true;
  try {
    for (const guard of pending) if (!await guard.flush()) return false;
    return root.isConnected;
  } finally {
    root.inert = false;
  }
}

const ENTITY_TYPE_LABELS = {
  knowledge: "知识",
  record: "记录",
  problem: "问题",
  project: "项目",
};

const WIKI_NAV_KEYS = new Set(["ArrowUp", "ArrowDown", "Enter", "Tab", "Escape"]);

/**
 * Extract ATX headings (H1..H4) from Markdown while ignoring fenced code blocks.
 * @param {string} markdown
 * @returns {{ level: number, text: string, lineIndex: number, headingIndex: number }[]}
 */
export function extractMarkdownHeadings(markdown) {
  const lines = String(markdown ?? "").split("\n");
  const headings = [];
  let inFence = false;
  let fenceChar = "";
  let fenceLen = 0;

  for (let lineIndex = 0; lineIndex < lines.length; lineIndex += 1) {
    const line = lines[lineIndex].replace(/\r$/, "");
    const fenceMatch = line.match(/^ {0,3}(`{3,}|~{3,})/);
    if (fenceMatch) {
      const marker = fenceMatch[1];
      if (!inFence) {
        inFence = true;
        fenceChar = marker[0];
        fenceLen = marker.length;
        continue;
      }
      if (
        marker[0] === fenceChar &&
        marker.length >= fenceLen &&
        /^ {0,3}(`{3,}|~{3,})[ \t]*$/.test(line)
      ) {
        inFence = false;
        fenceChar = "";
        fenceLen = 0;
        continue;
      }
    }
    if (inFence) continue;

    const m = line.match(/^(#{1,4})\s+(.+?)(?:\s+#+)?\s*$/);
    if (!m) continue;
    const text = m[2].trim();
    if (!text) continue;
    headings.push({
      level: m[1].length,
      text,
      lineIndex,
      headingIndex: headings.length,
    });
  }

  return headings;
}

/**
 * Detect an unclosed `[[query` token on the current line before the cursor.
 * @param {string} beforeCursor
 * @returns {{ startOffset: number, query: string } | null}
 */
export function findActiveWikilinkQuery(beforeCursor) {
  const text = String(beforeCursor ?? "");
  const lastNewline = text.lastIndexOf("\n");
  const lineStart = lastNewline === -1 ? 0 : lastNewline + 1;
  const currentLine = text.slice(lineStart);
  const m = currentLine.match(/\[\[([^\]\[\n]{0,60})$/);
  if (!m) return null;
  return {
    startOffset: lineStart + m.index,
    query: m[1].trim(),
  };
}

function hasDraggedFiles(event) {
  const types = Array.from(event.dataTransfer?.types || []);
  return types.includes("Files");
}

export function mountMarkdownEditor(
  container,
  { initialValue = "", onSave, onAttachmentUploaded, mode = "split", placeholder = "开始编写 Markdown..." } = {}
) {
  let currentMode = mode;
  let isFullscreen = false;
  let dragDepth = 0;
  let wikiSuggestState = null;
  let wikiSeq = 0;

  container.innerHTML = `
    <div class="md-editor" data-mode="${currentMode}">
      <div class="md-toolbar">
        <div class="md-toolbar-group">
          <button type="button" class="md-tool-btn" data-act="bold" title="加粗 (Ctrl+B)"><b>B</b></button>
          <button type="button" class="md-tool-btn" data-act="italic" title="斜体 (Ctrl+I)"><i>I</i></button>
          <button type="button" class="md-tool-btn" data-act="h2">H2</button>
          <button type="button" class="md-tool-btn" data-act="link">链接</button>
          <button type="button" class="md-tool-btn" data-act="code">代码</button>
          <button type="button" class="md-tool-btn" data-act="quote">引用</button>
          <button type="button" class="md-tool-btn" data-act="list">列表</button>
          <button type="button" class="md-tool-btn" data-act="todo">任务</button>
          <button type="button" class="md-tool-btn" data-act="wiki">[[双链]]</button>
          <label class="md-tool-btn" title="上传图片/附件">
            📎<input type="file" class="hidden" data-role="file-input" />
          </label>
        </div>
        <div class="md-toolbar-group">
          <button type="button" class="md-tool-btn" data-role="toc-btn" title="大纲目录">📑 大纲</button>
          <button type="button" class="md-tool-btn ${currentMode === "edit" ? "active" : ""}" data-mode-btn="edit">编辑</button>
          <button type="button" class="md-tool-btn ${currentMode === "split" ? "active" : ""}" data-mode-btn="split">分屏</button>
          <button type="button" class="md-tool-btn ${currentMode === "preview" ? "active" : ""}" data-mode-btn="preview">预览</button>
          <button type="button" class="md-tool-btn" data-role="fs-btn" title="全屏专注编辑">⛶ 全屏</button>
        </div>
      </div>
      <div class="md-body">
        <aside class="md-toc" data-role="toc" aria-label="大纲目录"></aside>
        <div class="md-panes">
          <textarea class="md-textarea" placeholder="${escapeHtml(placeholder)}"></textarea>
          <div class="md-preview markdown-body"></div>
        </div>
      </div>
      <div class="md-wiki-suggest hidden" data-role="wiki-suggest" role="listbox"></div>
      <div class="md-dropzone hidden" data-role="dropzone">释放文件即可上传并插入 Markdown 引用</div>
      <div class="md-statusbar">
        <span data-role="counts">字数: 0 | 行数: 1</span>
        <span data-role="save-label">就绪</span>
      </div>
    </div>
  `;

  const editor = container.querySelector(".md-editor");
  const toolbar = container.querySelector(".md-toolbar");
  const ta = container.querySelector(".md-textarea");
  const preview = container.querySelector(".md-preview");
  const tocEl = container.querySelector('[data-role="toc"]');
  const tocBtn = container.querySelector('[data-role="toc-btn"]');
  const fsBtn = container.querySelector('[data-role="fs-btn"]');
  const wikiSuggestEl = container.querySelector('[data-role="wiki-suggest"]');
  const dropzoneEl = container.querySelector('[data-role="dropzone"]');
  const counts = container.querySelector('[data-role="counts"]');
  const saveLabel = container.querySelector('[data-role="save-label"]');
  const fileInput = container.querySelector('[data-role="file-input"]');

  ta.value = initialValue || "";

  function renderToc(markdownText) {
    const headings = extractMarkdownHeadings(markdownText);
    if (!headings.length) {
      tocEl.innerHTML = `
        <div class="md-toc-header">大纲目录</div>
        <div class="md-toc-empty">暂无标题（支持 # ~ ####）</div>
      `;
      return;
    }
    const itemsHtml = headings
      .map(
        (h) => `
          <button
            type="button"
            class="md-toc-item"
            data-level="${h.level}"
            data-line="${h.lineIndex}"
            data-heading-idx="${h.headingIndex}"
            title="${escapeHtml(h.text)}"
          >${escapeHtml(h.text)}</button>
        `
      )
      .join("");
    tocEl.innerHTML = `<div class="md-toc-header">大纲目录</div>${itemsHtml}`;
  }

  function refreshMetaAndPreview() {
    const val = ta.value;
    const lines = val ? val.split("\n").length : 1;
    counts.textContent = `字数: ${val.length} | 行数: ${lines}`;
    if (currentMode !== "edit") {
      preview.innerHTML = renderSafeMarkdown(val);
    }
    renderToc(val);
  }

  function wrapSelection(prefix, suffix = prefix) {
    const start = ta.selectionStart;
    const end = ta.selectionEnd;
    const selected = ta.value.slice(start, end);
    const replacement = `${prefix}${selected}${suffix}`;
    ta.setRangeText(replacement, start, end, "end");
    ta.focus();
    triggerChange();
  }

  let saveTimer;
  let saveQueue = Promise.resolve();
  let revision = 0;
  let savedRevision = 0;
  let queuedRevision = 0;
  let unconfirmed = false;

  if (onSave) navigationGuards.set(editor, {
    dirty: () => revision !== savedRevision,
    flush: async () => {
      if (unconfirmed) return window.confirm("润色稿尚未确认保存，确定放弃并离开？");
      const ok = await (queuedRevision === revision ? saveQueue : doSave());
      return ok && revision === savedRevision;
    },
  });

  function doSave() {
    clearTimeout(saveTimer);
    if (!onSave) return Promise.resolve(true);
    const value = ta.value;
    const current = ++revision;
    queuedRevision = current;
    unconfirmed = false;
    saveLabel.textContent = "保存中…";
    updateSaveStatus("保存中…");
    saveQueue = saveQueue.then(async () => {
      try {
        await onSave(value);
        savedRevision = current;
        if (current === revision) {
          saveLabel.textContent = "✓ 已保存";
          if (container.isConnected) updateSaveStatus("已保存");
        }
        return true;
      } catch (err) {
        if (queuedRevision === current) queuedRevision = 0;
        saveLabel.textContent = "✕ 保存失败";
        if (container.isConnected) updateSaveStatus("保存失败");
        showToast(err.message || "保存失败", "error");
        return false;
      }
    });
    return saveQueue;
  }

  function triggerChange() {
    refreshMetaAndPreview();
    if (onSave) {
      unconfirmed = false;
      saveLabel.textContent = "未保存…";
      updateSaveStatus("编辑中");
      ++revision;
      clearTimeout(saveTimer);
      saveTimer = setTimeout(doSave, 2000);
    }
  }

  function closeWikiSuggest() {
    wikiSuggestState = null;
    wikiSuggestEl.classList.add("hidden");
    wikiSuggestEl.innerHTML = "";
  }

  function positionWikiSuggest() {
    const toolbarBottom = (toolbar?.offsetHeight || 38) + 4;
    const beforeCursor = ta.value.slice(0, ta.selectionStart);
    const linesBefore = beforeCursor.split("\n");
    const lineNum = linesBefore.length - 1;
    const colLen = linesBefore[linesBefore.length - 1].length;

    const tocOffset = tocEl.classList.contains("open") ? tocEl.offsetWidth : 0;
    const approxLineHeight = 21;
    const approxCharWidth = 7.5;

    const rawTop = toolbarBottom + 12 + (lineNum + 1) * approxLineHeight - ta.scrollTop;
    const maxTop = Math.max(toolbarBottom, editor.clientHeight - 230);
    const clampedTop = Math.min(Math.max(toolbarBottom, rawTop), maxTop);

    const menuWidth = Math.min(300, Math.max(180, editor.clientWidth - 16));
    const rawLeft = tocOffset + 12 + colLen * approxCharWidth;
    const maxLeft = Math.max(8, editor.clientWidth - menuWidth - 8);
    const clampedLeft = Math.min(Math.max(8, rawLeft), maxLeft);

    wikiSuggestEl.style.top = `${Math.round(clampedTop)}px`;
    wikiSuggestEl.style.left = `${Math.round(clampedLeft)}px`;
  }

  function renderWikiSuggest() {
    if (!wikiSuggestState) {
      closeWikiSuggest();
      return;
    }
    const { items, activeIndex } = wikiSuggestState;
    if (!items.length) {
      wikiSuggestEl.innerHTML = `<div class="md-wiki-suggest-empty">未找到匹配的双链条目</div>`;
    } else {
      wikiSuggestEl.innerHTML = items
        .map((item, idx) => {
          const typeLabel = ENTITY_TYPE_LABELS[item.entity_type] || item.entity_type || "";
          return `
            <button
              type="button"
              class="md-wiki-suggest-item ${idx === activeIndex ? "active" : ""}"
              data-wiki-idx="${idx}"
              role="option"
              aria-selected="${idx === activeIndex}"
            >
              <div class="md-wiki-suggest-main">
                <div class="md-wiki-suggest-title">${escapeHtml(item.title || item.insert_text)}</div>
                ${item.subtitle ? `<div class="md-wiki-suggest-sub">${escapeHtml(item.subtitle)}</div>` : ""}
              </div>
              <span class="md-wiki-suggest-type">${escapeHtml(typeLabel)}</span>
            </button>
          `;
        })
        .join("");
    }
    positionWikiSuggest();
    wikiSuggestEl.classList.remove("hidden");
    wikiSuggestEl.querySelector(".md-wiki-suggest-item.active")?.scrollIntoView({ block: "nearest" });
  }

  function applyWikiSuggestion(item) {
    if (!wikiSuggestState || !item) return;
    const start = wikiSuggestState.startOffset;
    const end = ta.selectionStart;
    const insertion = `[[${item.insert_text}]]`;
    ta.focus();
    ta.setRangeText(insertion, start, end, "end");
    const caretPos = start + insertion.length;
    ta.setSelectionRange(caretPos, caretPos);
    ++wikiSeq;
    closeWikiSuggest();
    triggerChange();
  }

  const debouncedWikiSuggest = debounce(async () => {
    if (document.activeElement !== ta || currentMode === "preview") {
      closeWikiSuggest();
      return;
    }
    const active = findActiveWikilinkQuery(ta.value.slice(0, ta.selectionStart));
    if (!active) {
      closeWikiSuggest();
      return;
    }
    const reqSeq = ++wikiSeq;
    try {
      const data = await api.get(`/knowledge/link-suggest?q=${encodeURIComponent(active.query)}&limit=10`);
      if (reqSeq !== wikiSeq) return;
      if (document.activeElement !== ta || currentMode === "preview") {
        closeWikiSuggest();
        return;
      }
      const latestActive = findActiveWikilinkQuery(ta.value.slice(0, ta.selectionStart));
      if (
        !latestActive ||
        latestActive.startOffset !== active.startOffset ||
        latestActive.query !== active.query
      ) {
        closeWikiSuggest();
        return;
      }
      wikiSuggestState = {
        startOffset: latestActive.startOffset,
        query: latestActive.query,
        items: Array.isArray(data?.items) ? data.items : [],
        activeIndex: 0,
      };
      renderWikiSuggest();
    } catch (_) {
      if (reqSeq === wikiSeq) closeWikiSuggest();
    }
  }, 150);

  function scheduleWikiSuggestCheck() {
    if (currentMode === "preview") {
      ++wikiSeq;
      closeWikiSuggest();
      return;
    }
    const active = findActiveWikilinkQuery(ta.value.slice(0, ta.selectionStart));
    if (!active) {
      ++wikiSeq;
      closeWikiSuggest();
      return;
    }
    debouncedWikiSuggest();
  }

  wikiSuggestEl.addEventListener("mousedown", (e) => {
    const itemBtn = e.target.closest("[data-wiki-idx]");
    if (!itemBtn || !wikiSuggestState) return;
    e.preventDefault();
    const idx = Number(itemBtn.dataset.wikiIdx);
    const item = wikiSuggestState.items[idx];
    if (item) applyWikiSuggestion(item);
  });

  tocBtn.addEventListener("click", () => {
    const isOpen = tocEl.classList.toggle("open");
    tocBtn.classList.toggle("active", isOpen);
  });

  tocEl.addEventListener("click", (e) => {
    const btn = e.target.closest(".md-toc-item");
    if (!btn) return;
    const lineIndex = Number(btn.dataset.line);
    const headingIndex = Number(btn.dataset.headingIdx);

    if (currentMode !== "edit") {
      const targetHeading = preview.querySelectorAll("h1,h2,h3,h4")[headingIndex];
      targetHeading?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }

    if (currentMode !== "preview") {
      const lines = ta.value.split("\n");
      let charOffset = 0;
      for (let i = 0; i < lineIndex && i < lines.length; i += 1) {
        charOffset += lines[i].length + 1;
      }
      ta.focus();
      ta.setSelectionRange(charOffset, charOffset);
      const totalLines = Math.max(1, lines.length);
      const ratio = lineIndex / totalLines;
      ta.scrollTop = Math.max(0, ratio * ta.scrollHeight - ta.clientHeight * 0.25);
    }
  });

  function setFullscreen(next) {
    isFullscreen = Boolean(next);
    editor.classList.toggle("md-editor--fullscreen", isFullscreen);
    fsBtn.classList.toggle("active", isFullscreen);
    fsBtn.textContent = isFullscreen ? "⛶ 退出全屏" : "⛶ 全屏";
  }

  fsBtn.addEventListener("click", () => {
    setFullscreen(!isFullscreen);
  });

  function onDocumentKeydown(e) {
    if (!editor.isConnected) {
      document.removeEventListener("keydown", onDocumentKeydown);
      return;
    }
    if (e.key === "Escape" && isFullscreen && !wikiSuggestState) {
      e.preventDefault();
      setFullscreen(false);
    }
  }
  document.addEventListener("keydown", onDocumentKeydown);

  ta.addEventListener("input", () => {
    triggerChange();
    scheduleWikiSuggestCheck();
  });
  ta.addEventListener("click", scheduleWikiSuggestCheck);
  ta.addEventListener("keyup", (e) => {
    if (wikiSuggestState && WIKI_NAV_KEYS.has(e.key)) return;
    if (e.key === "Escape") return;
    scheduleWikiSuggestCheck();
  });
  ta.addEventListener("blur", () => {
    ++wikiSeq;
    closeWikiSuggest();
  });

  ta.addEventListener("keydown", (e) => {
    if (wikiSuggestState) {
      if (e.key === "ArrowDown") {
        if (wikiSuggestState.items.length > 0) {
          e.preventDefault();
          wikiSuggestState.activeIndex = (wikiSuggestState.activeIndex + 1) % wikiSuggestState.items.length;
          renderWikiSuggest();
        }
        return;
      }
      if (e.key === "ArrowUp") {
        if (wikiSuggestState.items.length > 0) {
          e.preventDefault();
          wikiSuggestState.activeIndex =
            (wikiSuggestState.activeIndex - 1 + wikiSuggestState.items.length) % wikiSuggestState.items.length;
          renderWikiSuggest();
        }
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        if (wikiSuggestState.items.length > 0) {
          e.preventDefault();
          applyWikiSuggestion(wikiSuggestState.items[wikiSuggestState.activeIndex]);
          return;
        }
      }
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        ++wikiSeq;
        closeWikiSuggest();
        return;
      }
    }

    if (e.key === "Tab") {
      e.preventDefault();
      ta.setRangeText("  ", ta.selectionStart, ta.selectionEnd, "end");
      triggerChange();
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      doSave();
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "b") {
      e.preventDefault();
      wrapSelection("**");
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "i") {
      e.preventDefault();
      wrapSelection("*");
    } else if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "v") {
      e.preventDefault();
      const order = ["edit", "split", "preview"];
      const next = order[(order.indexOf(currentMode) + 1) % order.length];
      container.querySelector(`[data-mode-btn="${next}"]`)?.click();
    }
  });

  async function handleFileUpload(file) {
    const fd = new FormData();
    fd.append("file", file);
    try {
      const att = await api.upload("/attachments/upload", fd);
      const isImg = att.mime_type.startsWith("image/");
      const mdSnippet = isImg
        ? `![${att.original_name}](${att.url})`
        : `[📎 ${att.original_name}](${att.url})`;
      ta.setRangeText(`\n${mdSnippet}\n`, ta.selectionStart, ta.selectionEnd, "end");
      triggerChange();
      if (onAttachmentUploaded && !(await onAttachmentUploaded(att))) return;
      showToast(`附件 ${att.original_name} 上传成功`, "success");
    } catch (err) {
      showToast(err.message || "附件上传失败", "error");
    }
  }

  fileInput.addEventListener("change", () => {
    if (fileInput.files?.[0]) {
      handleFileUpload(fileInput.files[0]);
      fileInput.value = "";
    }
  });

  ta.addEventListener("paste", (e) => {
    const item = Array.from(e.clipboardData?.items || []).find((i) => i.kind === "file");
    if (item) {
      e.preventDefault();
      const f = item.getAsFile();
      if (f) handleFileUpload(f);
    }
  });

  editor.addEventListener("dragenter", (e) => {
    if (!hasDraggedFiles(e)) return;
    e.preventDefault();
    dragDepth += 1;
    dropzoneEl.classList.remove("hidden");
  });

  editor.addEventListener("dragover", (e) => {
    if (!hasDraggedFiles(e)) return;
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
    dropzoneEl.classList.remove("hidden");
  });

  editor.addEventListener("dragleave", () => {
    if (dragDepth === 0) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) {
      dropzoneEl.classList.add("hidden");
    }
  });

  editor.addEventListener("drop", async (e) => {
    const files = Array.from(e.dataTransfer?.files || []);
    if (!files.length && dragDepth === 0) return;
    e.preventDefault();
    dragDepth = 0;
    dropzoneEl.classList.add("hidden");
    for (const file of files) {
      await handleFileUpload(file);
    }
  });

  container.querySelectorAll("[data-act]").forEach((btn) => {
    btn.onclick = () => {
      const act = btn.dataset.act;
      if (act === "bold") wrapSelection("**");
      else if (act === "italic") wrapSelection("*");
      else if (act === "h2") wrapSelection("\n## ", "\n");
      else if (act === "link") wrapSelection("[", "](https://)");
      else if (act === "code") wrapSelection("\n```\n", "\n```\n");
      else if (act === "quote") wrapSelection("\n> ", "\n");
      else if (act === "list") wrapSelection("\n- ", "");
      else if (act === "todo") wrapSelection("\n- [ ] ", "");
      else if (act === "wiki") wrapSelection("[[", "]]");
    };
  });

  container.querySelectorAll("[data-mode-btn]").forEach((btn) => {
    btn.onclick = () => {
      currentMode = btn.dataset.modeBtn;
      editor.setAttribute("data-mode", currentMode);
      container.querySelectorAll("[data-mode-btn]").forEach((b) =>
        b.classList.toggle("active", b.dataset.modeBtn === currentMode)
      );
      if (currentMode === "preview") {
        ++wikiSeq;
        closeWikiSuggest();
      }
      refreshMetaAndPreview();
    };
  });

  refreshMetaAndPreview();

  return {
    getValue: () => ta.value,
    setValue: (v, { requireConfirmation = false } = {}) => {
      if (requireConfirmation) {
        clearTimeout(saveTimer);
        unconfirmed = true;
        ++revision;
        saveLabel.textContent = "待确认保存";
      }
      ta.value = v || "";
      ++wikiSeq;
      closeWikiSuggest();
      refreshMetaAndPreview();
    },
    saveNow: doSave,
  };
}
