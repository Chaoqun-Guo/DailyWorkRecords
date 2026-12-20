export function register(uiCtx) {
  async function renderClipper(container, { query }) {
    const initialUrl = query?.get("url") || "";
    let inputMode = "url"; // url | paste
    let previewData = null;

    container.innerHTML = `
      <div class="page-header">
        <h1 class="page-title">✂️ 网页智能剪藏</h1>
        <span class="badge badge-primary">插件扩展</span>
      </div>

      <div class="clipper-layout">
        <div>
          <div class="card" style="margin-bottom:16px">
            <div class="clipper-mode-tabs">
              <button class="btn btn-sm btn-primary" id="wc-tab-url">🔗 网页 URL 抓取</button>
              <button class="btn btn-sm" id="wc-tab-paste">📋 粘贴 HTML / 文本正文</button>
            </div>

            <div id="wc-url-panel">
              <div class="form-group">
                <label class="form-label">目标网页 URL（仅限公网 http/https，自动过滤脚本/导航栏）</label>
                <div style="display:flex;gap:8px;flex-wrap:wrap">
                  <input id="wc-url" class="input" style="flex:1;min-width:220px" value="${uiCtx.escapeHtml(initialUrl)}" placeholder="https://example.com/article..." />
                  <button class="btn btn-primary btn-sm" id="wc-fetch-btn">抓取并提取预览</button>
                </div>
              </div>
            </div>

            <div id="wc-paste-panel" class="hidden">
              <div class="form-group">
                <label class="form-label">来源 URL（可选，用于标注出处）</label>
                <input id="wc-paste-url" class="input" placeholder="https://..." />
              </div>
              <div class="form-group">
                <label class="form-label">粘贴网页 HTML 源码或纯文本正文（适合需登录/防爬虫页面）</label>
                <textarea id="wc-paste-body" class="textarea" rows="6" placeholder="粘贴 HTML 片段或正文内容…"></textarea>
              </div>
              <button class="btn btn-primary btn-sm" id="wc-parse-btn">解析并提炼预览</button>
            </div>

            <label class="settings-check-label" style="margin-top:8px">
              <input type="checkbox" id="wc-use-ai" checked />
              启用 DeepSeek AI 提炼核心摘要与推荐标签（未配置时自动降级本地解析）
            </label>

            <div class="clipper-banner" style="margin-top:12px;margin-bottom:0;display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
              <span>🔖 <strong>浏览器快捷书签 (Bookmarklet)</strong>：拖入书签栏，在任意网页点一下直接剪藏：</span>
              <div style="display:flex;gap:8px;align-items:center">
                <a class="btn btn-sm" id="wc-bookmarklet-link" href="#">✂️ 剪藏到 Worklog</a>
                <button type="button" class="btn btn-sm" id="wc-copy-bookmarklet">复制代码</button>
              </div>
            </div>
          </div>

          <div class="card hidden" id="wc-preview-card">
            <h3 class="card-title">📝 剪藏预览与保存</h3>
            <div class="clipper-banner hidden" id="wc-ai-banner"></div>

            <div class="grid-2">
              <div class="form-group">
                <label class="form-label">标题 *</label>
                <input id="wc-save-title" class="input" />
              </div>
              <div class="form-group">
                <label class="form-label">保存目标</label>
                <select id="wc-save-target" class="select">
                  <option value="knowledge">🧠 知识库（技术文章）</option>
                  <option value="record">📝 工作记录（笔记）</option>
                </select>
              </div>
            </div>

            <div class="grid-2">
              <div class="form-group">
                <label class="form-label">关联项目</label>
                <select id="wc-save-proj" class="select">
                  <option value="">不关联项目</option>
                  ${(uiCtx.store.projects || [])
                    .map((p) => `<option value="${p.id}">${uiCtx.escapeHtml(p.name)}</option>`)
                    .join("")}
                </select>
              </div>
              <div class="form-group" id="wc-rstat-wrap">
                <label class="form-label">阅读状态</label>
                <select id="wc-save-rstat" class="select">
                  <option value="unread">未读 unread</option>
                  <option value="reading">在读 reading</option>
                  <option value="read">已读 read</option>
                </select>
              </div>
            </div>

            <div class="form-group">
              <label class="form-label">标签（逗号分隔）</label>
              <input id="wc-save-tags" class="input" />
            </div>

            <div class="form-group">
              <label class="form-label">核心摘要（可选）</label>
              <textarea id="wc-save-summary" class="textarea" rows="3"></textarea>
            </div>

            <div class="form-group">
              <label class="form-label">提取正文 (Markdown)</label>
              <textarea id="wc-save-content" class="textarea" rows="10"></textarea>
            </div>

            <div style="display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap">
              <button class="btn" id="wc-reset-btn">清空</button>
              <button class="btn btn-primary" id="wc-save-btn">确认保存到系统</button>
            </div>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>🗂 最近剪藏历史</span>
            <button class="btn btn-sm btn-danger" id="wc-clear-history">清空历史</button>
          </h3>
          <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:10px">
            <input id="wc-hist-q" class="input" placeholder="筛选标题或链接…" style="flex:1;min-width:130px" />
            <select id="wc-hist-target" class="select" style="width:105px">
              <option value="">全部目标</option>
              <option value="knowledge">知识库</option>
              <option value="record">工作记录</option>
            </select>
            <label style="font-size:12px;display:flex;align-items:center;gap:4px;cursor:pointer">
              <input type="checkbox" id="wc-hist-select-all" /> 全选
            </label>
            <button type="button" class="btn btn-sm btn-danger hidden" id="wc-hist-batch-del">🗑 批量删 (<span id="wc-hist-sel-count">0</span>)</button>
          </div>
          <div id="wc-history-list"><div style="color:var(--color-text-muted);font-size:13px">加载中…</div></div>
        </div>
      </div>
    `;

    const tabUrlBtn = container.querySelector("#wc-tab-url");
    const tabPasteBtn = container.querySelector("#wc-tab-paste");
    const urlPanel = container.querySelector("#wc-url-panel");
    const pastePanel = container.querySelector("#wc-paste-panel");
    const targetSel = container.querySelector("#wc-save-target");
    const rstatWrap = container.querySelector("#wc-rstat-wrap");

    function switchMode(mode) {
      inputMode = mode;
      tabUrlBtn.classList.toggle("btn-primary", mode === "url");
      tabPasteBtn.classList.toggle("btn-primary", mode === "paste");
      urlPanel.classList.toggle("hidden", mode !== "url");
      pastePanel.classList.toggle("hidden", mode !== "paste");
    }
    tabUrlBtn.onclick = () => switchMode("url");
    tabPasteBtn.onclick = () => switchMode("paste");
    targetSel.onchange = () => {
      rstatWrap.classList.toggle("hidden", targetSel.value !== "knowledge");
    };

    const selectedClipIds = new Set();
    let wcHistoryItems = [];
    const wcHistQ = container.querySelector("#wc-hist-q");
    const wcHistTarget = container.querySelector("#wc-hist-target");
    const wcSelAll = container.querySelector("#wc-hist-select-all");
    const wcBatchDel = container.querySelector("#wc-hist-batch-del");
    const wcSelCount = container.querySelector("#wc-hist-sel-count");

    function updateWcBatchBar() {
      const visibleIds = wcHistoryItems.map((it) => it.clip_id).filter(Boolean);
      for (const id of Array.from(selectedClipIds)) {
        if (!visibleIds.includes(id)) selectedClipIds.delete(id);
      }
      const n = selectedClipIds.size;
      if (wcSelCount) wcSelCount.textContent = String(n);
      if (wcBatchDel) wcBatchDel.classList.toggle("hidden", n === 0);
      if (wcSelAll) wcSelAll.checked = visibleIds.length > 0 && visibleIds.every((id) => selectedClipIds.has(id));
    }

    async function loadHistory() {
      const box = container.querySelector("#wc-history-list");
      try {
        const params = new URLSearchParams();
        const q = (wcHistQ?.value || "").trim();
        const target = (wcHistTarget?.value || "").trim();
        if (q) params.set("q", q);
        if (target) params.set("target", target);
        const qs = params.toString();
        const res = await uiCtx.api.get(qs ? `history?${qs}` : "history");
        const items = res.items || [];
        wcHistoryItems = items;
        updateWcBatchBar();
        if (!items.length) {
          box.innerHTML = `<div style="color:var(--color-text-muted);font-size:13px">暂无匹配的剪藏记录</div>`;
          return;
        }
        box.innerHTML = items
          .map(
            (it) => `
          <div class="clipper-history-item">
            <div style="display:flex;align-items:flex-start;gap:8px;min-width:0;flex:1">
              <input type="checkbox" class="wc-hist-cb" data-id="${uiCtx.escapeHtml(it.clip_id)}" ${selectedClipIds.has(it.clip_id) ? "checked" : ""} style="margin-top:3px" />
              <div style="min-width:0;flex:1">
                <a href="${uiCtx.escapeHtml(it.href || "#/knowledge")}" style="font-weight:600;display:block;word-break:break-word">${uiCtx.escapeHtml(it.title)}</a>
                <div style="font-size:11px;color:var(--color-text-muted);margin-top:2px">
                  <span class="badge">${it.target === "knowledge" ? "知识库" : "工作记录"}</span>
                  ${uiCtx.escapeHtml(uiCtx.formatTimeShort(it.created_at))}
                </div>
              </div>
            </div>
            <button class="btn btn-sm btn-danger" data-del-clip="${uiCtx.escapeHtml(it.clip_id)}">移除</button>
          </div>`
          )
          .join("");

        box.querySelectorAll(".wc-hist-cb").forEach((cb) => {
          cb.onchange = () => {
            if (cb.checked) selectedClipIds.add(cb.dataset.id);
            else selectedClipIds.delete(cb.dataset.id);
            updateWcBatchBar();
          };
        });

        box.querySelectorAll("[data-del-clip]").forEach((btn) => {
          btn.onclick = async () => {
            const ok = await uiCtx.confirmDialog({
              title: "移除剪藏记录",
              message: "确定从剪藏历史中移除该条记录？（不会删除已保存的知识库或工作记录）",
              confirmText: "移除",
              dangerLevel: "medium",
            });
            if (!ok) return;
            try {
              await uiCtx.api.del(`history/${encodeURIComponent(btn.dataset.delClip)}`);
              selectedClipIds.delete(btn.dataset.delClip);
              uiCtx.showToast("已从剪藏历史移除", "info");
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

    if (wcHistQ) {
      let wcTimer = null;
      wcHistQ.oninput = () => {
        clearTimeout(wcTimer);
        wcTimer = setTimeout(() => loadHistory(), 220);
      };
    }
    if (wcHistTarget) wcHistTarget.onchange = () => loadHistory();
    if (wcSelAll) {
      wcSelAll.onchange = () => {
        if (wcSelAll.checked) wcHistoryItems.forEach((it) => it.clip_id && selectedClipIds.add(it.clip_id));
        else selectedClipIds.clear();
        loadHistory();
      };
    }
    if (wcBatchDel) {
      wcBatchDel.onclick = async () => {
        const ids = Array.from(selectedClipIds);
        if (!ids.length) return;
        const ok = await uiCtx.confirmDialog({
          title: "批量移除剪藏历史",
          message: `确定从剪藏历史中移除选中的 ${ids.length} 条记录？`,
          confirmText: "移除",
          dangerLevel: "medium",
        });
        if (!ok) return;
        try {
          await uiCtx.api.post("history/batch", { action: "delete", clip_ids: ids });
          selectedClipIds.clear();
          uiCtx.showToast(`已移除 ${ids.length} 条剪藏记录`, "success");
          await loadHistory();
        } catch (err) {
          uiCtx.showToast(err.message || "批量移除失败", "error");
        }
      };
    }

    async function runPreview(payload, triggerBtn, origLabel) {
      triggerBtn.disabled = true;
      triggerBtn.textContent = "处理中…";
      try {
        const data = await uiCtx.api.post("preview", payload);
        previewData = data;
        const card = container.querySelector("#wc-preview-card");
        card.classList.remove("hidden");
        const banner = container.querySelector("#wc-ai-banner");
        if (data.ai_message || data.word_count !== undefined) {
          banner.classList.remove("hidden");
          const limitNote = data.truncated
            ? ` · 已按上限 ${data.max_content_chars} 字符截断`
            : data.max_content_chars === 0
              ? " · 上限: 不限制"
              : "";
          banner.textContent = `提取字数: ${data.word_count}${limitNote} · ${data.ai_message || (data.ai_used ? "AI 摘要已生成" : "本地解析完成")}`;
        }
        container.querySelector("#wc-save-title").value = data.title || "";
        container.querySelector("#wc-save-target").value = data.default_target || "knowledge";
        targetSel.onchange();
        container.querySelector("#wc-save-tags").value = (data.tags || []).join(", ");
        container.querySelector("#wc-save-summary").value = data.summary || "";
        container.querySelector("#wc-save-content").value = data.markdown || "";
        uiCtx.showToast("已提取网页正文，请确认后保存", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "抓取失败", "error");
      } finally {
        if (triggerBtn.isConnected) {
          triggerBtn.disabled = false;
          triggerBtn.textContent = origLabel;
        }
      }
    }

    container.querySelector("#wc-fetch-btn").onclick = () => {
      const url = container.querySelector("#wc-url").value.trim();
      if (!url) return uiCtx.showToast("请输入目标网页 URL", "warning");
      const use_ai = container.querySelector("#wc-use-ai").checked;
      runPreview({ url, use_ai }, container.querySelector("#wc-fetch-btn"), "抓取并提取预览");
    };

    container.querySelector("#wc-parse-btn").onclick = () => {
      const rawInput = container.querySelector("#wc-paste-body").value;
      const url = container.querySelector("#wc-paste-url").value.trim();
      if (!rawInput.trim()) return uiCtx.showToast("请先粘贴 HTML 源码或文本正文", "warning");
      const isHtml = /<\s*(html|body|article|div|p|h[1-6])\b/i.test(rawInput);
      const use_ai = container.querySelector("#wc-use-ai").checked;
      runPreview(
        isHtml ? { url, raw_html: rawInput, use_ai } : { url, raw_text: rawInput, use_ai },
        container.querySelector("#wc-parse-btn"),
        "解析并提炼预览"
      );
    };

    container.querySelector("#wc-reset-btn").onclick = () => {
      previewData = null;
      container.querySelector("#wc-preview-card").classList.add("hidden");
    };

    container.querySelector("#wc-save-btn").onclick = async () => {
      const title = container.querySelector("#wc-save-title").value.trim();
      if (!title) return uiCtx.showToast("标题不能为空", "warning");
      const saveBtn = container.querySelector("#wc-save-btn");
      saveBtn.disabled = true;
      saveBtn.textContent = "保存中…";
      try {
        const tags = container
          .querySelector("#wc-save-tags")
          .value.split(/[,，]/)
          .map((s) => s.trim())
          .filter(Boolean);
        const source_url =
          previewData?.source_url ||
          (inputMode === "url" ? container.querySelector("#wc-url").value.trim() : container.querySelector("#wc-paste-url").value.trim());
        const saved = await uiCtx.api.post("save", {
          target: targetSel.value,
          title,
          summary: container.querySelector("#wc-save-summary").value,
          content: container.querySelector("#wc-save-content").value,
          source_url,
          tags,
          project_id: container.querySelector("#wc-save-proj").value || null,
          reading_status: container.querySelector("#wc-save-rstat").value,
        });
        await uiCtx.refreshLookups();
        if (saved.event_failed) {
          uiCtx.showToast("剪藏已保存，部分订阅动作失败，请检查事件日志，勿重复保存", "warning");
        } else {
          uiCtx.showToast("剪藏已保存并建立索引", "success");
        }
        loadHistory();
        if (saved.href) {
          window.location.hash = saved.href;
        }
      } catch (err) {
        uiCtx.showToast(err.message || "保存剪藏失败", "error");
      } finally {
        if (saveBtn.isConnected) {
          saveBtn.disabled = false;
          saveBtn.textContent = "确认保存到系统";
        }
      }
    };

    container.querySelector("#wc-clear-history").onclick = async () => {
      const ok = await uiCtx.confirmDialog({
        title: "清空剪藏历史",
        message: "仅清空剪藏记录列表，不会删除已存入知识库或工作记录中的正式文档。",
        confirmText: "确认清空",
      });
      if (!ok) return;
      try {
        await uiCtx.api.del("history");
        selectedClipIds.clear();
        uiCtx.showToast("剪藏历史已清空", "info");
        await loadHistory();
      } catch (err) {
        uiCtx.showToast(err.message || "清空历史失败", "error");
      }
    };

    const bookmarkletCode = `javascript:void(window.open('${window.location.origin}/#/clipper?url='+encodeURIComponent(location.href),'_blank'))`;
    const bmAnchor = container.querySelector("#wc-bookmarklet-link");
    if (bmAnchor) {
      bmAnchor.href = bookmarkletCode;
      bmAnchor.onclick = (e) => {
        e.preventDefault();
        uiCtx.showToast("请将此按钮拖拽到浏览器书签栏，或点击右侧「复制代码」手动创建书签", "info");
      };
    }
    container.querySelector("#wc-copy-bookmarklet")?.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(bookmarkletCode);
        uiCtx.showToast("Bookmarklet 书签代码已复制", "success");
      } catch (_) {
        uiCtx.showToast("请手动右键复制「剪藏到 Worklog」链接地址", "warning");
      }
    });

    await loadHistory();
    if (initialUrl) {
      container.querySelector("#wc-fetch-btn").click();
    }
  }

  uiCtx.registerRoute("clipper", {
    label: "网页剪藏",
    icon: "✂️",
    render: renderClipper,
  });

  uiCtx.registerDashboardWidget({
    id: "web-clipper-quick",
    title: "✂️ 快捷网页剪藏",
    render: (el) => {
      el.innerHTML = `
        <p style="font-size:12px;color:var(--color-text-secondary);margin:0 0 8px 0">
          粘贴文章网址，一键抓取正文、提取摘要并归档到知识库。
        </p>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <input id="dash-clip-url" class="input" style="flex:1;min-width:140px" placeholder="https://..." />
          <button class="btn btn-primary btn-sm" id="dash-clip-go">剪藏</button>
        </div>
      `;
      el.querySelector("#dash-clip-go").onclick = () => {
        const u = el.querySelector("#dash-clip-url").value.trim();
        window.location.hash = u ? `#/clipper?url=${encodeURIComponent(u)}` : "#/clipper";
      };
    },
  });
}
