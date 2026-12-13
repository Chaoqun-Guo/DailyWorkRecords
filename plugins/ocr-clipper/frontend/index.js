import { authMediaUrl } from "/js/utils.js";

export function register(uiCtx) {
  const cfg = uiCtx.plugin?.config || {};

  async function renderOcrClipper(container) {
    let selectedFile = null;
    let extractData = null;

    const defaultAi = cfg.ai_refine !== undefined ? Boolean(cfg.ai_refine) : true;
    const defaultTarget = cfg.default_target || "record";

    container.innerHTML = `
      <div class="page-header">
        <h1 class="page-title">🖼️ 截图 OCR 转笔记</h1>
        <span class="badge badge-primary">插件扩展</span>
      </div>

      <div class="ocr-layout">
        <div>
          <div class="card" style="margin-bottom:16px">
            <h3 class="card-title">1. 上传或粘贴截图</h3>

            <div class="ocr-dropzone" id="oc-dropzone" tabindex="0">
              <input type="file" id="oc-file-input" class="hidden" accept="image/png,image/jpeg,image/webp,image/gif,.png,.jpg,.jpeg,.webp,.gif" />
              <div id="oc-drop-prompt">
                <div style="font-size:28px;margin-bottom:6px">🖼️</div>
                <div style="font-weight:600;margin-bottom:4px">拖拽截图到此、点击选择文件，或直接 Ctrl/Cmd+V 粘贴剪贴板图片</div>
                <div style="font-size:12px;color:var(--color-text-muted)">支持 PNG / JPG / WEBP / GIF，原图将自动作为附件托管</div>
              </div>
              <div id="oc-preview-box" class="hidden ocr-thumb-wrap">
                <img id="oc-thumb-img" class="ocr-thumb-img" alt="截图预览" />
                <div class="ocr-thumb-meta">
                  <div id="oc-file-name" style="font-weight:600;word-break:break-all"></div>
                  <div id="oc-file-size" style="font-size:12px;color:var(--color-text-muted)"></div>
                  <button type="button" class="btn btn-sm" id="oc-clear-file" style="margin-top:8px">移除图片</button>
                </div>
              </div>
            </div>

            <div class="form-group" style="margin-top:12px">
              <label class="form-label">手动识别文本 / 补充说明（可选；未配置视觉模型时可直接粘贴文字）</label>
              <textarea id="oc-manual-text" class="textarea" rows="4" placeholder="粘贴截图中的文字，或输入补充上下文…"></textarea>
            </div>

            <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap">
              <label class="settings-check-label" style="margin:0">
                <input type="checkbox" id="oc-use-ai" ${defaultAi ? "checked" : ""} />
                启用 DeepSeek AI 结构化润色（提取标题、摘要与标签）
              </label>
              <button class="btn btn-primary" id="oc-extract-btn">上传并识别</button>
            </div>
          </div>

          <div class="card hidden" id="oc-editor-card">
            <h3 class="card-title">2. 编辑并保存为笔记</h3>
            <div class="ocr-banner hidden" id="oc-status-banner"></div>
            <div class="hidden ocr-uploaded-preview" id="oc-uploaded-wrap">
              <img id="oc-uploaded-img" alt="已托管原图" />
            </div>

            <div class="grid-2">
              <div class="form-group">
                <label class="form-label">笔记标题 *</label>
                <input id="oc-save-title" class="input" />
              </div>
              <div class="form-group">
                <label class="form-label">保存目标</label>
                <select id="oc-save-target" class="select">
                  <option value="record" ${defaultTarget === "record" ? "selected" : ""}>📝 工作记录（笔记）</option>
                  <option value="knowledge" ${defaultTarget === "knowledge" ? "selected" : ""}>🧠 知识库（文章）</option>
                </select>
              </div>
            </div>

            <div class="grid-2">
              <div class="form-group">
                <label class="form-label">关联项目</label>
                <select id="oc-save-proj" class="select">
                  <option value="">不关联项目</option>
                  ${(uiCtx.store.projects || [])
                    .map((p) => `<option value="${uiCtx.escapeHtml(p.id)}">${uiCtx.escapeHtml(p.name)}</option>`)
                    .join("")}
                </select>
              </div>
              <div class="form-group ${defaultTarget === "knowledge" ? "" : "hidden"}" id="oc-rstat-wrap">
                <label class="form-label">阅读状态</label>
                <select id="oc-save-rstat" class="select">
                  <option value="unread">未读 unread</option>
                  <option value="reading">在读 reading</option>
                  <option value="read">已读 read</option>
                </select>
              </div>
            </div>

            <div class="form-group">
              <label class="form-label">标签（逗号分隔）</label>
              <input id="oc-save-tags" class="input" placeholder="ocr, screenshot" />
            </div>

            <div class="form-group">
              <label class="form-label">核心摘要（可选）</label>
              <textarea id="oc-save-summary" class="textarea" rows="2"></textarea>
            </div>

            <div class="form-group">
              <label class="form-label">正文内容 (Markdown)</label>
              <textarea id="oc-save-content" class="textarea" rows="10"></textarea>
            </div>

            <div style="display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap">
              <button class="btn" id="oc-reset-btn">重置</button>
              <button class="btn btn-primary" id="oc-save-btn">保存到系统</button>
            </div>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>🗂 最近 OCR 记录</span>
            <button class="btn btn-sm btn-danger" id="oc-clear-history">清空历史</button>
          </h3>
          <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:10px">
            <input id="oc-hist-q" class="input" placeholder="筛选 OCR 标题…" style="flex:1;min-width:130px" />
            <select id="oc-hist-target" class="select" style="width:105px">
              <option value="">全部目标</option>
              <option value="record">工作记录</option>
              <option value="knowledge">知识库</option>
            </select>
            <label style="font-size:12px;display:flex;align-items:center;gap:4px;cursor:pointer">
              <input type="checkbox" id="oc-hist-select-all" /> 全选
            </label>
            <button type="button" class="btn btn-sm btn-danger hidden" id="oc-hist-batch-del">🗑 批量删 (<span id="oc-hist-sel-count">0</span>)</button>
          </div>
          <div id="oc-history-list"><div style="color:var(--color-text-muted);font-size:13px">加载中…</div></div>
        </div>
      </div>
    `;

    const dropzone = container.querySelector("#oc-dropzone");
    const fileInput = container.querySelector("#oc-file-input");
    const dropPrompt = container.querySelector("#oc-drop-prompt");
    const previewBox = container.querySelector("#oc-preview-box");
    const thumbImg = container.querySelector("#oc-thumb-img");
    const fileNameEl = container.querySelector("#oc-file-name");
    const fileSizeEl = container.querySelector("#oc-file-size");
    const targetSel = container.querySelector("#oc-save-target");
    const rstatWrap = container.querySelector("#oc-rstat-wrap");

    function setSelectedFile(file) {
      if (!file) {
        selectedFile = null;
        fileInput.value = "";
        thumbImg.src = "";
        previewBox.classList.add("hidden");
        dropPrompt.classList.remove("hidden");
        return;
      }
      selectedFile = file;
      fileNameEl.textContent = file.name || "screenshot.png";
      const kb = (file.size / 1024).toFixed(1);
      fileSizeEl.textContent = `${kb} KB · ${file.type || "image"}`;
      const reader = new FileReader();
      reader.onload = (ev) => {
        thumbImg.src = String(ev.target?.result || "");
        dropPrompt.classList.add("hidden");
        previewBox.classList.remove("hidden");
      };
      reader.readAsDataURL(file);
    }

    dropzone.addEventListener("click", (e) => {
      if (e.target.closest("#oc-clear-file")) return;
      fileInput.click();
    });
    container.querySelector("#oc-clear-file").onclick = (e) => {
      e.stopPropagation();
      setSelectedFile(null);
    };
    fileInput.onchange = () => {
      if (fileInput.files && fileInput.files[0]) {
        setSelectedFile(fileInput.files[0]);
      }
    };
    dropzone.addEventListener("dragover", (e) => {
      e.preventDefault();
      dropzone.classList.add("drag-over");
    });
    dropzone.addEventListener("dragleave", () => {
      dropzone.classList.remove("drag-over");
    });
    dropzone.addEventListener("drop", (e) => {
      e.preventDefault();
      dropzone.classList.remove("drag-over");
      const file = e.dataTransfer?.files?.[0];
      if (file) setSelectedFile(file);
    });
    dropzone.addEventListener("paste", (e) => {
      const items = e.clipboardData?.items || [];
      for (const item of items) {
        if (item.type && item.type.startsWith("image/")) {
          const blob = item.getAsFile();
          if (blob) {
            const ext = item.type.split("/")[1] || "png";
            const namedFile = new File([blob], `clipboard-${Date.now()}.${ext}`, { type: item.type });
            setSelectedFile(namedFile);
            uiCtx.showToast("已从剪贴板读取截图", "info");
            break;
          }
        }
      }
    });

    targetSel.onchange = () => {
      rstatWrap.classList.toggle("hidden", targetSel.value !== "knowledge");
    };

    const selectedOcrIds = new Set();
    let ocHistoryItems = [];
    const ocHistQ = container.querySelector("#oc-hist-q");
    const ocHistTarget = container.querySelector("#oc-hist-target");
    const ocSelAll = container.querySelector("#oc-hist-select-all");
    const ocBatchDel = container.querySelector("#oc-hist-batch-del");
    const ocSelCount = container.querySelector("#oc-hist-sel-count");

    function updateOcBatchBar() {
      const visibleIds = ocHistoryItems.map((it) => it.item_id).filter(Boolean);
      for (const id of Array.from(selectedOcrIds)) {
        if (!visibleIds.includes(id)) selectedOcrIds.delete(id);
      }
      const n = selectedOcrIds.size;
      if (ocSelCount) ocSelCount.textContent = String(n);
      if (ocBatchDel) ocBatchDel.classList.toggle("hidden", n === 0);
      if (ocSelAll) ocSelAll.checked = visibleIds.length > 0 && visibleIds.every((id) => selectedOcrIds.has(id));
    }

    async function loadHistory() {
      const box = container.querySelector("#oc-history-list");
      try {
        const params = new URLSearchParams();
        const q = (ocHistQ?.value || "").trim();
        const target = (ocHistTarget?.value || "").trim();
        if (q) params.set("q", q);
        if (target) params.set("target", target);
        const qs = params.toString();
        const res = await uiCtx.api.get(qs ? `history?${qs}` : "history");
        const items = res.items || [];
        ocHistoryItems = items;
        updateOcBatchBar();
        if (!items.length) {
          box.innerHTML = `<div style="color:var(--color-text-muted);font-size:13px">暂无匹配的 OCR 保存记录</div>`;
          return;
        }
        box.innerHTML = items
          .map(
            (it) => `
          <div class="ocr-history-item">
            <div style="display:flex;align-items:flex-start;gap:8px;min-width:0;flex:1">
              <input type="checkbox" class="oc-hist-cb" data-id="${uiCtx.escapeHtml(it.item_id)}" ${selectedOcrIds.has(it.item_id) ? "checked" : ""} style="margin-top:3px" />
              <div style="min-width:0;flex:1">
                <a href="${uiCtx.escapeHtml(it.href || "#/notes")}" style="font-weight:600;display:block;word-break:break-word">${uiCtx.escapeHtml(it.title)}</a>
                <div style="font-size:11px;color:var(--color-text-muted);margin-top:2px">
                  <span class="badge">${it.target === "knowledge" ? "知识库" : "工作记录"}</span>
                  ${uiCtx.escapeHtml(uiCtx.formatTimeShort(it.created_at))}
                </div>
              </div>
            </div>
            <button class="btn btn-sm btn-danger" data-del-item="${uiCtx.escapeHtml(it.item_id)}">移除</button>
          </div>`
          )
          .join("");

        box.querySelectorAll(".oc-hist-cb").forEach((cb) => {
          cb.onchange = () => {
            if (cb.checked) selectedOcrIds.add(cb.dataset.id);
            else selectedOcrIds.delete(cb.dataset.id);
            updateOcBatchBar();
          };
        });

        box.querySelectorAll("[data-del-item]").forEach((btn) => {
          btn.onclick = async () => {
            const ok = await uiCtx.confirmDialog({
              title: "移除 OCR 历史",
              message: "确定从历史中移除该条记录？（不会删除已保存到系统的笔记或附件）",
              confirmText: "移除",
              dangerLevel: "medium",
            });
            if (!ok) return;
            try {
              await uiCtx.api.del(`history/${encodeURIComponent(btn.dataset.delItem)}`);
              selectedOcrIds.delete(btn.dataset.delItem);
              uiCtx.showToast("已移除历史条目", "info");
              await loadHistory();
            } catch (err) {
              uiCtx.showToast(err.message || "移除失败", "error");
            }
          };
        });
      } catch (err) {
        box.innerHTML = `<div style="color:var(--color-danger);font-size:12px">${uiCtx.escapeHtml(err.message)}</div>`;
      }
    }

    if (ocHistQ) {
      let ocTimer = null;
      ocHistQ.oninput = () => {
        clearTimeout(ocTimer);
        ocTimer = setTimeout(() => loadHistory(), 220);
      };
    }
    if (ocHistTarget) ocHistTarget.onchange = () => loadHistory();
    if (ocSelAll) {
      ocSelAll.onchange = () => {
        if (ocSelAll.checked) ocHistoryItems.forEach((it) => it.item_id && selectedOcrIds.add(it.item_id));
        else selectedOcrIds.clear();
        loadHistory();
      };
    }
    if (ocBatchDel) {
      ocBatchDel.onclick = async () => {
        const ids = Array.from(selectedOcrIds);
        if (!ids.length) return;
        const ok = await uiCtx.confirmDialog({
          title: "批量移除 OCR 历史",
          message: `确定移除选中的 ${ids.length} 条 OCR 历史记录？`,
          confirmText: "移除",
          dangerLevel: "medium",
        });
        if (!ok) return;
        try {
          await uiCtx.api.post("history/batch", { action: "delete", item_ids: ids });
          selectedOcrIds.clear();
          uiCtx.showToast(`已移除 ${ids.length} 条历史记录`, "success");
          await loadHistory();
        } catch (err) {
          uiCtx.showToast(err.message || "批量移除失败", "error");
        }
      };
    }

    container.querySelector("#oc-extract-btn").onclick = async () => {
      const manualText = container.querySelector("#oc-manual-text").value;
      if (!selectedFile && !manualText.trim()) {
        return uiCtx.showToast("请先选择截图或输入文字内容", "warning");
      }
      const btn = container.querySelector("#oc-extract-btn");
      btn.disabled = true;
      btn.textContent = "识别处理中…";
      try {
        const fd = new FormData();
        if (selectedFile) {
          fd.append("file", selectedFile);
        }
        fd.append("manual_text", manualText);
        fd.append("use_ai", container.querySelector("#oc-use-ai").checked ? "true" : "false");

        const data = await uiCtx.api.upload("extract", fd);
        extractData = data;

        const editorCard = container.querySelector("#oc-editor-card");
        editorCard.classList.remove("hidden");

        const banner = container.querySelector("#oc-status-banner");
        const msgs = [data.ocr_message, data.ai_message].filter(Boolean);
        if (msgs.length) {
          banner.classList.remove("hidden");
          banner.textContent = msgs.join(" · ");
        } else {
          banner.classList.add("hidden");
        }

        const upWrap = container.querySelector("#oc-uploaded-wrap");
        const upImg = container.querySelector("#oc-uploaded-img");
        if (data.attachment_url) {
          upImg.src = authMediaUrl(data.attachment_url);
          upWrap.classList.remove("hidden");
        } else {
          upImg.src = "";
          upWrap.classList.add("hidden");
        }

        container.querySelector("#oc-save-title").value = data.title || "";
        container.querySelector("#oc-save-target").value = data.default_target || defaultTarget;
        targetSel.onchange();
        container.querySelector("#oc-save-tags").value = (data.tags || []).join(", ");
        container.querySelector("#oc-save-summary").value = data.summary || "";
        container.querySelector("#oc-save-content").value = data.markdown || "";
        uiCtx.showToast(data.ocr_used ? "截图 OCR 识别完成" : "已准备好编辑保存", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "上传识别失败", "error");
      } finally {
        if (btn.isConnected) {
          btn.disabled = false;
          btn.textContent = "上传并识别";
        }
      }
    };

    container.querySelector("#oc-reset-btn").onclick = () => {
      extractData = null;
      setSelectedFile(null);
      container.querySelector("#oc-manual-text").value = "";
      container.querySelector("#oc-editor-card").classList.add("hidden");
    };

    container.querySelector("#oc-save-btn").onclick = async () => {
      const title = container.querySelector("#oc-save-title").value.trim();
      if (!title) return uiCtx.showToast("标题不能为空", "warning");
      const btn = container.querySelector("#oc-save-btn");
      btn.disabled = true;
      btn.textContent = "保存中…";
      try {
        const tags = container
          .querySelector("#oc-save-tags")
          .value.split(/[,，]/)
          .map((s) => s.trim())
          .filter(Boolean);

        const saved = await uiCtx.api.post("save", {
          target: targetSel.value,
          title,
          summary: container.querySelector("#oc-save-summary").value,
          content: container.querySelector("#oc-save-content").value,
          attachment_id: extractData?.attachment_id || null,
          tags,
          project_id: container.querySelector("#oc-save-proj").value || null,
          reading_status: container.querySelector("#oc-save-rstat").value,
        });
        await uiCtx.refreshLookups();
        uiCtx.showToast("OCR 笔记已保存", "success");
        await loadHistory();
        if (saved.href) {
          window.location.hash = saved.href;
        }
      } catch (err) {
        uiCtx.showToast(err.message || "保存失败", "error");
      } finally {
        if (btn.isConnected) {
          btn.disabled = false;
          btn.textContent = "保存到系统";
        }
      }
    };

    container.querySelector("#oc-clear-history").onclick = async () => {
      const ok = await uiCtx.confirmDialog({
        title: "清空 OCR 历史记录",
        message: "仅清空历史列表，不会删除已存入系统的工作记录、知识文章或图片附件。",
        confirmText: "确认清空",
      });
      if (!ok) return;
      try {
        await uiCtx.api.del("history");
        selectedOcrIds.clear();
        uiCtx.showToast("OCR 历史已清空", "info");
        await loadHistory();
      } catch (err) {
        uiCtx.showToast(err.message || "清空失败", "error");
      }
    };

    await loadHistory();
  }

  uiCtx.registerRoute("ocr-clipper", {
    label: "OCR 截图",
    icon: "🖼️",
    render: renderOcrClipper,
  });

  uiCtx.registerDashboardWidget({
    id: "ocr-clipper-recent",
    title: "🖼️ OCR 截图识别",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">加载中…</div>`;
      try {
        const res = await uiCtx.api.get("history");
        const items = (res.items || []).slice(0, 2);
        const listHtml = items.length
          ? items
              .map(
                (it) => `<div style="font-size:12px;padding:3px 0;border-bottom:1px solid var(--color-border)">
                  <strong>${uiCtx.escapeHtml(it.title || it.filename || "识别记录")}</strong>
                </div>`
              )
              .join("")
          : `<div style="font-size:12px;color:var(--color-text-muted)">暂无截图 OCR 记录</div>`;
        el.innerHTML = `
          <div style="font-size:13px;margin-bottom:8px">历史识别条目：<strong>${res.total || 0}</strong></div>
          ${listHtml}
          <div style="margin-top:10px"><a href="#/ocr-clipper" class="btn btn-sm btn-primary">上传截图提取文字 →</a></div>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      }
    },
  });
}
