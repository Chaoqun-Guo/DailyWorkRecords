export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  const TOOL_CATEGORIES = [
    { id: "organize", label: "📑 页面组织" },
    { id: "edit", label: "✏️ 编辑与签章" },
    { id: "convert", label: "🔄 格式互转" },
    { id: "security", label: "🔐 安全与压缩" },
  ];

  const TOOLS = [
    // Organize
    { id: "merge", cat: "organize", title: "合并 PDF", desc: "多文档顺序合并（保留目录）", multi: true, accept: ".pdf,application/pdf" },
    { id: "split", cat: "organize", title: "拆分 PDF", desc: "按页段或固定页数拆包", multi: false, accept: ".pdf,application/pdf" },
    { id: "extract", cat: "organize", title: "提取页面", desc: "导出指定页为新 PDF", multi: false, accept: ".pdf,application/pdf" },
    { id: "delete_pages", cat: "organize", title: "删除页面", desc: "剔除多余或空白页", multi: false, accept: ".pdf,application/pdf" },
    { id: "reorder_rotate", cat: "organize", title: "重排与旋转", desc: "调整页序及 90/180/270° 旋转", multi: false, accept: ".pdf,application/pdf" },
    { id: "nup", cat: "organize", title: "多页合一 (N-Up)", desc: "2/4/6/9 页拼版打印", multi: false, accept: ".pdf,application/pdf" },
    { id: "inspect", cat: "organize", title: "PDF 阅读体检", desc: "高清预览、书签与页面体检", multi: false, accept: ".pdf,application/pdf" },
    // Edit
    { id: "page_numbers", cat: "edit", title: "添加页码", desc: "自定义位置、格式与字号", multi: false, accept: ".pdf,application/pdf" },
    { id: "watermark", cat: "edit", title: "文字水印", desc: "中文斜铺或居中防伪水印", multi: false, accept: ".pdf,application/pdf" },
    { id: "header_footer", cat: "edit", title: "页眉与页脚", desc: "批量追加标题与分割线", multi: false, accept: ".pdf,application/pdf" },
    { id: "crop", cat: "edit", title: "裁剪边距", desc: "按比例精准去除白边", multi: false, accept: ".pdf,application/pdf" },
    { id: "color_transform", cat: "edit", title: "反色 / 护眼改色", desc: "深色反色、灰度或暖色背景", multi: false, accept: ".pdf,application/pdf" },
    { id: "fill_flatten", cat: "edit", title: "表单填写扁平化", desc: "读取 AcroForm 并回填固化", multi: false, accept: ".pdf,application/pdf" },
    { id: "sign", cat: "edit", title: "手写电子签章", desc: "画板手写签名或文字印章", multi: false, accept: ".pdf,application/pdf" },
    // Convert
    { id: "images_to_pdf", cat: "convert", title: "图片转 PDF", desc: "多张 PNG/JPG/WebP 合成 PDF", multi: true, accept: "image/*" },
    { id: "text_to_pdf", cat: "convert", title: "MD/HTML 转 PDF", desc: "Markdown/HTML 或笔记排版导出", noFile: true },
    { id: "pdf_to_images", cat: "convert", title: "PDF 转图片", desc: "高清导出 PNG/JPG 打包", multi: false, accept: ".pdf,application/pdf" },
    { id: "pdf_to_md", cat: "convert", title: "提取 Markdown/文本", desc: "解析 PDF 文字并一键存库", multi: false, accept: ".pdf,application/pdf" },
    { id: "extract_images", cat: "convert", title: "提取内嵌图片", desc: "抽离 PDF 内置图片打包下载", multi: false, accept: ".pdf,application/pdf" },
    // Security
    { id: "compress", cat: "security", title: "体积压缩优化", desc: "三档瘦身并压缩内嵌大图", multi: false, accept: ".pdf,application/pdf" },
    { id: "encrypt", cat: "security", title: "AES-256 加密", desc: "设置打开密码及打印复制权限", multi: false, accept: ".pdf,application/pdf" },
    { id: "decrypt", cat: "security", title: "密码解密解锁", desc: "凭密码移除 PDF 加密限制", multi: false, accept: ".pdf,application/pdf" },
    { id: "metadata", cat: "security", title: "元数据编辑/脱敏", desc: "修改或清空作者标题隐私属性", multi: false, accept: ".pdf,application/pdf" },
  ];

  function fmtBytes(n) {
    const v = Number(n || 0);
    if (v < 1024) return `${v} B`;
    if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
    return `${(v / (1024 * 1024)).toFixed(2)} MB`;
  }

  // Older hosts can ignore signal. Bound the whole wait, including JSON parsing.
  async function withDeadline(request, { ms = 120000, message = "等待解析超时，请稍后重试", stopButton } = {}) {
    const controller = new AbortController();
    let timer;
    const interrupted = new Promise((_, reject) => {
      const stop = (reason) => {
        reject(new Error(reason));
        controller.abort();
      };
      timer = setTimeout(() => stop(message), ms);
      if (stopButton) {
        stopButton.classList.remove("hidden");
        stopButton.onclick = () => stop("已停止等待。服务端可能仍在执行，请先刷新历史，确认结果后再重试。");
      }
    });
    try {
      return await Promise.race([request({ signal: controller.signal }), interrupted]);
    } finally {
      clearTimeout(timer);
      if (stopButton) {
        stopButton.classList.add("hidden");
        stopButton.onclick = null;
      }
    }
  }

  async function downloadWithAuth(url, filename) {
    const token = localStorage.getItem("worklog_access_token") || "";
    const resp = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
    if (!resp.ok) throw new Error(`下载失败 (${resp.status})`);
    const blob = await resp.blob();
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objUrl;
    a.download = filename || "output.pdf";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objUrl), 5000);
  }

  async function renderPage(container) {
    let activeCat = "organize";
    let activeToolId = "merge";
    let selectedFiles = [];
    let currentResult = null;
    let inspectedInfo = null;
    let historyItems = [];
    let histFilterQ = "";
    let histFilterTool = "";
    const selectedHistIds = new Set();
    let viewerPage = 1;
    let signDirty = false;

    const getTool = () => TOOLS.find((t) => t.id === activeToolId) || TOOLS[0];

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">📄 PDF 全能工具箱</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">对标 BentoPDF 工具集 · 全链路本地隐私处理，支持页面管理、水印签章、格式互转与 AES-256 加解密</div>
        </div>
        <button type="button" class="btn btn-sm" id="pdf-settings-btn">⚙️ 插件参数</button>
      </div>

      <div id="pdf-cat-tabs" class="pdf-cat-tabs"></div>
      <div id="pdf-tool-grid" class="pdf-tool-grid"></div>

      <div class="pdf-workspace">
        <div class="card" id="pdf-work-card">
          <h3 class="card-title">
            <span id="pdf-active-title">合并 PDF</span>
            <span class="badge" id="pdf-active-cat-badge">页面组织</span>
          </h3>
          <div id="pdf-drop-wrap">
            <div class="pdf-dropzone" id="pdf-dropzone">
              <div style="font-weight:600;margin-bottom:4px">点击或拖拽上传文件到此区域</div>
              <div id="pdf-drop-hint" style="font-size:12px;color:var(--color-text-muted)">支持多个 PDF 文件</div>
              <input id="pdf-file-input" type="file" class="hidden" />
            </div>
            <div id="pdf-file-list" class="pdf-file-list"></div>
          </div>

          <div id="pdf-tool-options"></div>

          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
            <button type="button" class="btn btn-primary" id="pdf-run-btn">⚡ 开始处理</button>
            <button type="button" class="btn hidden" id="pdf-inspect-btn">🔍 解析页面与表单</button>
            <button type="button" class="btn hidden" id="pdf-stop-btn">停止等待</button>
          </div>
          <div id="pdf-run-status" role="status" style="font-size:13px;margin-top:8px"></div>
          <div id="pdf-inspect-stage"></div>
        </div>

        <div>
          <div class="card" id="pdf-result-card" style="margin-bottom:16px">
            <h3 class="card-title">
              <span>📦 处理结果与预览</span>
              <span class="badge" id="pdf-result-badge">等待处理</span>
            </h3>
            <div id="pdf-result-panel">
              <div style="font-size:13px;color:var(--color-text-muted)">选择左侧工具并上传文件后，结果与缩略图预览将在此展示，支持下载或一键归档至知识库/工作记录。</div>
            </div>
          </div>

          <div class="card" id="pdf-history-card">
            <h3 class="card-title">
              <span>🕘 最近产出记录</span>
              <button type="button" class="btn btn-sm btn-danger" id="pdf-clear-history-btn" disabled>清空历史</button>
            </h3>
            <div class="pdf-history-toolbar">
              <input id="pdf-hist-q" type="search" class="input" style="flex:1 1 130px" placeholder="搜索文件名/标题…" aria-label="搜索 PDF 历史" />
              <button type="button" class="btn btn-sm" id="pdf-refresh-history-btn">刷新历史</button>
              <select id="pdf-hist-tool" class="select select-sm" style="width:auto" aria-label="按工具筛选">
                <option value="">全部工具</option>
                ${TOOLS.map((t) => `<option value="${esc(t.id)}">${esc(t.title)}</option>`).join("")}
              </select>
            </div>
            <div class="pdf-history-batch">
              <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
                <input type="checkbox" id="pdf-hist-sel-all" /> 全选
              </label>
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                <span class="badge" id="pdf-hist-sel-count">已选 0</span>
                <button type="button" class="btn btn-sm btn-danger" id="pdf-hist-batch-del" disabled>🗑️ 批量删除</button>
              </div>
            </div>
            <div id="pdf-history-list">
              <div style="font-size:12px;color:var(--color-text-muted)">暂无处理记录</div>
            </div>
          </div>
        </div>
      </div>
    `;

    const catTabsEl = container.querySelector("#pdf-cat-tabs");
    const toolGridEl = container.querySelector("#pdf-tool-grid");
    const activeTitleEl = container.querySelector("#pdf-active-title");
    const activeCatBadge = container.querySelector("#pdf-active-cat-badge");
    const dropWrapEl = container.querySelector("#pdf-drop-wrap");
    const dropzoneEl = container.querySelector("#pdf-dropzone");
    const dropHintEl = container.querySelector("#pdf-drop-hint");
    const fileInputEl = container.querySelector("#pdf-file-input");
    const fileListEl = container.querySelector("#pdf-file-list");
    const optionsEl = container.querySelector("#pdf-tool-options");
    const runBtn = container.querySelector("#pdf-run-btn");
    const inspectBtn = container.querySelector("#pdf-inspect-btn");
    const inspectStageEl = container.querySelector("#pdf-inspect-stage");
    const resultBadgeEl = container.querySelector("#pdf-result-badge");
    const resultPanelEl = container.querySelector("#pdf-result-panel");
    const historyListEl = container.querySelector("#pdf-history-list");
    const clearHistBtn = container.querySelector("#pdf-clear-history-btn");
    const histQEl = container.querySelector("#pdf-hist-q");
    const histToolEl = container.querySelector("#pdf-hist-tool");
    const histSelAllEl = container.querySelector("#pdf-hist-sel-all");
    const histSelCountEl = container.querySelector("#pdf-hist-sel-count");
    const histBatchDelBtn = container.querySelector("#pdf-hist-batch-del");

    const statusEl = container.querySelector("#pdf-run-status");
    const waitForProcessing = (request) => withDeadline(request, {
      message: "等待处理超时，服务端可能仍在执行。请先刷新历史，确认结果后再重试。",
      stopButton: container.querySelector("#pdf-stop-btn"),
    });
    const upload = (path, data) => waitForProcessing((opts) => uiCtx.api.upload(path, data, opts));
    const openPassword = () => optionsEl.querySelector("#pdf-open-pw, #pdf-dec-pw")?.value || "";

    function setBusy(busy) {
      runBtn.disabled = inspectBtn.disabled = busy;
      for (const el of [catTabsEl, toolGridEl, dropWrapEl, optionsEl]) el.inert = busy;
      if (busy) statusEl.textContent = "";
    }

    function showError(message) {
      statusEl.textContent = message;
      statusEl.style.color = "var(--color-danger)";
      if (statusEl.isConnected) uiCtx.showToast(esc(message), "error");
    }

    function paintCategoryAndTools() {
      catTabsEl.innerHTML = TOOL_CATEGORIES.map(
        (c) => `<button type="button" class="pdf-cat-tab ${activeCat === c.id ? "active" : ""}" data-cat="${c.id}">${esc(c.label)}</button>`
      ).join("");
      catTabsEl.querySelectorAll("[data-cat]").forEach((btn) => {
        btn.onclick = () => {
          activeCat = btn.dataset.cat;
          const first = TOOLS.find((t) => t.cat === activeCat);
          if (first) activeToolId = first.id;
          selectedFiles = [];
          inspectedInfo = null;
          paintCategoryAndTools();
          paintWorkspaceForTool();
        };
      });

      const catTools = TOOLS.filter((t) => t.cat === activeCat);
      toolGridEl.innerHTML = catTools
        .map(
          (t) => `
          <button type="button" class="pdf-tool-btn ${activeToolId === t.id ? "active" : ""}" data-tool="${t.id}">
            <span class="pdf-tool-title">${esc(t.title)}</span>
            <span class="pdf-tool-desc">${esc(t.desc)}</span>
          </button>`
        )
        .join("");
      toolGridEl.querySelectorAll("[data-tool]").forEach((btn) => {
        btn.onclick = () => {
          const prevTool = getTool();
          activeToolId = btn.dataset.tool;
          const nextTool = getTool();
          if (prevTool.accept !== nextTool.accept || nextTool.noFile) {
            selectedFiles = [];
            inspectedInfo = null;
          }
          paintCategoryAndTools();
          paintWorkspaceForTool();
        };
      });
    }

    function paintFileList() {
      if (!selectedFiles.length) {
        fileListEl.innerHTML = "";
        return;
      }
      const tool = getTool();
      fileListEl.innerHTML = selectedFiles
        .map(
          (f, idx) => `
          <div class="pdf-file-row">
            <span class="pdf-file-name">${idx + 1}. ${esc(f.name)} (${fmtBytes(f.size)})</span>
            <div style="display:flex;gap:4px">
              ${tool.multi && idx > 0 ? `<button type="button" class="btn btn-sm" data-fup="${idx}">↑</button>` : ""}
              ${tool.multi && idx < selectedFiles.length - 1 ? `<button type="button" class="btn btn-sm" data-fdown="${idx}">↓</button>` : ""}
              <button type="button" class="btn btn-sm btn-danger" data-fdel="${idx}">✕</button>
            </div>
          </div>`
        )
        .join("");

      fileListEl.querySelectorAll("[data-fup]").forEach((b) => {
        b.onclick = () => {
          const i = Number(b.dataset.fup);
          [selectedFiles[i - 1], selectedFiles[i]] = [selectedFiles[i], selectedFiles[i - 1]];
          paintFileList();
        };
      });
      fileListEl.querySelectorAll("[data-fdown]").forEach((b) => {
        b.onclick = () => {
          const i = Number(b.dataset.fdown);
          [selectedFiles[i], selectedFiles[i + 1]] = [selectedFiles[i + 1], selectedFiles[i]];
          paintFileList();
        };
      });
      fileListEl.querySelectorAll("[data-fdel]").forEach((b) => {
        b.onclick = () => {
          selectedFiles.splice(Number(b.dataset.fdel), 1);
          inspectedInfo = null;
          inspectStageEl.innerHTML = "";
          paintFileList();
        };
      });
    }

    async function runInspectPdf() {
      if (runBtn.disabled) return;
      if (!selectedFiles.length) return showError("请先选择 PDF 文件");
      setBusy(true);
      inspectBtn.textContent = "解析中…";
      try {
        const fd = new FormData();
        fd.append("file", selectedFiles[0]);
        fd.append("password", openPassword());
        const info = await upload("inspect", fd);
        if (!inspectBtn.isConnected) return;
        if (!info || !Array.isArray(info.pages)) throw new Error("解析响应不完整，请重试");
        inspectedInfo = info;
        viewerPage = 1;
        paintInspectStage();
        if (activeToolId === "fill_flatten") paintFormInputs();
        if (activeToolId === "metadata" && info.metadata) {
          const m = info.metadata;
          const tEl = container.querySelector("#pdf-meta-title");
          const aEl = container.querySelector("#pdf-meta-author");
          const sEl = container.querySelector("#pdf-meta-subject");
          const kEl = container.querySelector("#pdf-meta-keywords");
          if (tEl) tEl.value = m.title || "";
          if (aEl) aEl.value = m.author || "";
          if (sEl) sEl.value = m.subject || "";
          if (kEl) kEl.value = m.keywords || "";
        }
      } catch (err) {
        showError(err.message || "解析 PDF 失败");
      } finally {
        setBusy(false);
        inspectBtn.textContent = "🔍 解析页面与表单";
      }
    }

    async function loadViewerPage(pnum) {
      if (!selectedFiles.length) return;
      const stage = container.querySelector("#pdf-viewer-img-wrap");
      if (!stage) return;
      stage.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">正在渲染第 ${pnum} 页…</div>`;
      try {
        const fd = new FormData();
        fd.append("file", selectedFiles[0]);
        fd.append("page", String(pnum));
        fd.append("dpi", "144");
        fd.append("password", openPassword());
        const res = await withDeadline((opts) => uiCtx.api.upload("render-page", fd, opts));
        if (!stage.isConnected) return;
        if (!res?.image_b64) throw new Error("页面响应不完整，请重试");
        viewerPage = res.page_num;
        stage.innerHTML = `<img src="${res.image_b64}" alt="第 ${viewerPage} 页" />`;
        const ind = container.querySelector("#pdf-viewer-ind");
        if (ind) ind.textContent = `第 ${res.page_num} / ${res.page_count} 页 (${res.width}×${res.height} pt)`;
      } catch (err) {
        stage.innerHTML = `<div style="color:var(--color-danger);font-size:12px">${esc(err.message)}</div>`;
      }
    }

    function paintInspectStage() {
      if (!inspectedInfo) {
        inspectStageEl.innerHTML = "";
        return;
      }
      if (inspectedInfo.locked) {
        inspectStageEl.innerHTML = `<div style="margin-top:10px;color:var(--color-warning);font-size:13px">🔒 该文档受密码保护，请在上方输入打开密码后重新解析。</div>`;
        return;
      }
      const tocHtml = (inspectedInfo.toc || []).length
        ? `<details style="margin-top:8px"><summary style="cursor:pointer;font-size:12px;font-weight:600">📑 目录书签 (${inspectedInfo.toc.length})</summary><ul style="font-size:12px;margin:6px 0 0 18px">${inspectedInfo.toc
            .slice(0, 20)
            .map((t) => `<li>${esc(t.title)} (p.${t.page})</li>`)
            .join("")}</ul></details>`
        : "";
      const thumbsHtml = (inspectedInfo.pages || [])
        .map(
          (pg) => `
          <div class="pdf-thumb-card" data-jump-page="${pg.page_num}" style="cursor:pointer" title="点击高清预览第 ${pg.page_num} 页">
            <img src="${pg.thumb_b64}" alt="p.${pg.page_num}" />
            <div class="pdf-thumb-cap">第 ${pg.page_num} 页 · ${pg.rotation}°</div>
          </div>`
        )
        .join("");

      inspectStageEl.innerHTML = `
        <div style="margin-top:12px;padding:10px;border:1px solid var(--color-border);border-radius:var(--radius-sm);background:var(--color-bg-secondary)">
          <div style="font-size:12.5px;font-weight:600">文档体检：${esc(inspectedInfo.filename)} · 共 ${inspectedInfo.page_count} 页 · ${fmtBytes(inspectedInfo.size_bytes)}${inspectedInfo.is_encrypted ? " · 🔐 已加密" : ""}</div>
          ${tocHtml}
          <div class="pdf-viewer-stage">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px">
              <button type="button" class="btn btn-sm" id="pdf-vp-prev">◀ 上一页</button>
              <span id="pdf-viewer-ind" style="font-size:12px;color:var(--color-text-secondary)">点击缩略图或翻页高清查看</span>
              <button type="button" class="btn btn-sm" id="pdf-vp-next">下一页 ▶</button>
            </div>
            <div id="pdf-viewer-img-wrap">
              ${inspectedInfo.pages?.[0] ? `<img src="${inspectedInfo.pages[0].thumb_b64}" alt="第1页" />` : ""}
            </div>
          </div>
          <div class="pdf-thumbs-grid">${thumbsHtml}</div>
        </div>
      `;

      inspectStageEl.querySelector("#pdf-vp-prev")?.addEventListener("click", () => {
        if (viewerPage > 1) loadViewerPage(viewerPage - 1);
      });
      inspectStageEl.querySelector("#pdf-vp-next")?.addEventListener("click", () => {
        if (viewerPage < inspectedInfo.page_count) loadViewerPage(viewerPage + 1);
      });
      inspectStageEl.querySelectorAll("[data-jump-page]").forEach((card) => {
        card.onclick = () => loadViewerPage(Number(card.dataset.jumpPage));
      });
    }

    function paintFormInputs() {
      const host = container.querySelector("#pdf-form-inputs");
      if (!host) return;
      const fields = inspectedInfo?.form_fields || [];
      if (!fields.length) {
        host.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">未检测到交互式 AcroForm 表单字段（可直接执行扁平化固化现有批注）。</div>`;
        return;
      }
      host.innerHTML = fields
        .map(
          (f) => `
          <div class="form-group">
            <label class="form-label">${esc(f.name)} (第 ${f.page_num} 页 · ${esc(f.type)})</label>
            <input class="input pdf-acro-field" data-fname="${esc(f.name)}" value="${esc(f.value)}" />
          </div>`
        )
        .join("");
    }

    function bindSignCanvas() {
      const canvas = container.querySelector("#pdf-sign-canvas");
      if (!canvas) return;
      const dpr = window.devicePixelRatio || 1;
      const rect = canvas.getBoundingClientRect();
      canvas.width = Math.max(320, Math.floor((rect.width || 420) * dpr));
      canvas.height = Math.floor(130 * dpr);
      const ctx2 = canvas.getContext("2d");
      ctx2.scale(dpr, dpr);
      ctx2.strokeStyle = "#0f172a";
      ctx2.lineWidth = 2.4;
      ctx2.lineCap = "round";
      ctx2.lineJoin = "round";
      signDirty = false;

      let drawing = false;
      const getPos = (ev) => {
        const b = canvas.getBoundingClientRect();
        const pt = ev.touches ? ev.touches[0] : ev;
        return { x: pt.clientX - b.left, y: pt.clientY - b.top };
      };
      const start = (ev) => {
        drawing = true;
        signDirty = true;
        const p = getPos(ev);
        ctx2.beginPath();
        ctx2.moveTo(p.x, p.y);
      };
      const move = (ev) => {
        if (!drawing) return;
        const p = getPos(ev);
        ctx2.lineTo(p.x, p.y);
        ctx2.stroke();
      };
      const end = () => { drawing = false; };

      canvas.onmousedown = start;
      canvas.onmousemove = move;
      window.addEventListener("mouseup", end, { once: false });
      canvas.ontouchstart = (e) => { e.preventDefault(); start(e); };
      canvas.ontouchmove = (e) => { e.preventDefault(); move(e); };
      canvas.ontouchend = end;

      container.querySelector("#pdf-sign-clear").onclick = () => {
        ctx2.clearRect(0, 0, canvas.width, canvas.height);
        signDirty = false;
      };
    }

    function paintWorkspaceForTool() {
      const tool = getTool();
      const cat = TOOL_CATEGORIES.find((c) => c.id === tool.cat);
      statusEl.textContent = "";
      activeTitleEl.textContent = tool.title;
      activeCatBadge.textContent = cat?.label || tool.cat;
      inspectStageEl.innerHTML = "";

      dropWrapEl.classList.toggle("hidden", Boolean(tool.noFile));
      if (!tool.noFile) {
        fileInputEl.multiple = Boolean(tool.multi);
        fileInputEl.accept = tool.accept || ".pdf";
        dropHintEl.textContent = tool.multi
          ? tool.id === "images_to_pdf"
            ? "支持多选 PNG / JPG / WebP / GIF / BMP 图片，可上下调整顺序"
            : "合并至少需要 2 个 PDF 文件，可多次添加并调整顺序"
          : "选择或拖入单个 PDF 文件";
      }
      paintFileList();

      const showInspect = !tool.noFile && tool.accept !== "image/*" && tool.id !== "merge";
      inspectBtn.classList.toggle("hidden", !showInspect);
      runBtn.textContent = tool.id === "inspect" ? "🔍 立即解析体检 PDF" : `⚡ 执行：${tool.title}`;

      const pwField = !tool.noFile && tool.accept !== "image/*" && tool.id !== "decrypt"
        ? `<div class="form-group"><label class="form-label">打开密码（若文档已加密可填写，可选）</label><input id="pdf-open-pw" type="password" class="input" placeholder="未加密留空" /></div>`
        : "";

      let html = pwField;
      switch (tool.id) {
        case "merge":
          html += `<label class="settings-check-label"><input type="checkbox" id="pdf-keep-toc" checked /> 保留并自动偏移合并原文档目录书签</label>`;
          break;
        case "split":
          html += `
            <div class="grid-2">
              <div class="form-group"><label class="form-label">按页段拆分（留空则按每 N 页均分）</label><input id="pdf-page-spec" class="input" placeholder="如：1-2, 3-5" /></div>
              <div class="form-group"><label class="form-label">固定每几页一份</label><input id="pdf-split-chunk" type="number" min="1" value="1" class="input" /></div>
            </div>`;
          break;
        case "extract":
        case "delete_pages":
          html += `<div class="form-group"><label class="form-label">目标页码范围 *</label><input id="pdf-page-spec" class="input" placeholder="例如：1-3, 5" value="1" /></div>`;
          break;
        case "reorder_rotate":
          html += `
            <div class="grid-2">
              <div class="form-group"><label class="form-label">新页面顺序（留空保持原顺序）</label><input id="pdf-order-spec" class="input" placeholder="如：3,1,2" /></div>
              <div class="form-group"><label class="form-label">统一顺时针旋转角度</label>
                <select id="pdf-rot-all" class="select"><option value="0">不旋转 (0°)</option><option value="90">顺时针 90°</option><option value="180">旋转 180°</option><option value="270">逆时针 90° (270°)</option></select>
              </div>
            </div>`;
          break;
        case "nup":
          html += `
            <div class="grid-2">
              <div class="form-group"><label class="form-label">每张拼版页数</label>
                <select id="pdf-nup-layout" class="select"><option value="2">2 合 1</option><option value="4" selected>4 合 1</option><option value="6">6 合 1</option><option value="9">9 合 1</option></select>
              </div>
              <div class="form-group" style="display:flex;flex-direction:column;justify-content:flex-end;gap:6px">
                <label class="settings-check-label" style="margin:0"><input type="checkbox" id="pdf-nup-land" /> 横向纸张</label>
                <label class="settings-check-label" style="margin:0"><input type="checkbox" id="pdf-nup-border" checked /> 绘制页面边框</label>
              </div>
            </div>`;
          break;
        case "page_numbers":
          html += `
            <div class="grid-2">
              <div class="form-group"><label class="form-label">页码位置</label>
                <select id="pdf-pn-pos" class="select"><option value="bottom-center">底部居中</option><option value="bottom-right">底部靠右</option><option value="bottom-left">底部靠左</option><option value="top-center">顶部居中</option><option value="top-right">顶部靠右</option></select>
              </div>
              <div class="form-group"><label class="form-label">页码格式（{n}当前/{total}总页）</label><input id="pdf-pn-tpl" class="input" value="第 {n} / {total} 页" /></div>
              <div class="form-group"><label class="form-label">起始编号</label><input id="pdf-pn-start" type="number" value="1" class="input" /></div>
              <div class="form-group"><label class="form-label">字号 (pt)</label><input id="pdf-font-size" type="number" value="11" min="7" max="36" class="input" /></div>
            </div>`;
          break;
        case "watermark":
          html += `
            <div class="grid-2">
              <div class="form-group"><label class="form-label">水印文本 *</label><input id="pdf-wm-text" class="input" value="内部资料 请勿外传" /></div>
              <div class="form-group"><label class="form-label">水印颜色</label><input id="pdf-color-hex" type="color" class="input" value="#475569" /></div>
              <div class="form-group"><label class="form-label">不透明度 (0.05-0.9)</label><input id="pdf-wm-opacity" type="number" step="0.05" min="0.05" max="0.9" value="0.25" class="input" /></div>
              <div class="form-group"><label class="form-label">字号与倾角</label>
                <div style="display:flex;gap:6px"><input id="pdf-font-size" type="number" value="28" min="10" max="96" class="input" title="字号" /><input id="pdf-wm-angle" type="number" value="-35" class="input" title="角度" /></div>
              </div>
            </div>
            <label class="settings-check-label"><input type="checkbox" id="pdf-wm-tiled" checked /> 全页斜铺平铺水印</label>`;
          break;
        case "header_footer":
          html += `
            <div class="grid-2">
              <div class="form-group"><label class="form-label">页眉内容（支持 {n} / {total}）</label><input id="pdf-hf-head" class="input" placeholder="如：项目技术方案" /></div>
              <div class="form-group"><label class="form-label">页脚内容（支持 {n} / {total}）</label><input id="pdf-hf-foot" class="input" placeholder="如：第 {n} 页 · 保密文档" /></div>
            </div>
            <label class="settings-check-label"><input type="checkbox" id="pdf-hf-div" checked /> 添加分割细线</label>`;
          break;
        case "crop":
          html += `
            <div class="grid-2">
              <div class="form-group"><label class="form-label">上边距裁去 (%)</label><input id="pdf-crop-t" type="number" min="0" max="40" value="6" class="input" /></div>
              <div class="form-group"><label class="form-label">右边距裁去 (%)</label><input id="pdf-crop-r" type="number" min="0" max="40" value="6" class="input" /></div>
              <div class="form-group"><label class="form-label">下边距裁去 (%)</label><input id="pdf-crop-b" type="number" min="0" max="40" value="6" class="input" /></div>
              <div class="form-group"><label class="form-label">左边距裁去 (%)</label><input id="pdf-crop-l" type="number" min="0" max="40" value="6" class="input" /></div>
            </div>
            <div class="form-group"><label class="form-label">应用页码范围（留空全部）</label><input id="pdf-page-spec" class="input" placeholder="如：1-5" /></div>`;
          break;
        case "color_transform":
          html += `
            <div class="grid-2">
              <div class="form-group"><label class="form-label">色彩变换模式</label>
                <select id="pdf-ct-mode" class="select"><option value="invert">反色夜间模式 (Invert)</option><option value="grayscale">灰度黑白模式</option><option value="tint">自定义护眼底色</option></select>
              </div>
              <div class="form-group"><label class="form-label">背景底色（tint 模式生效）</label><input id="pdf-ct-bg" type="color" value="#fffbeb" class="input" /></div>
            </div>`;
          break;
        case "fill_flatten":
          html += `
            <div style="font-size:12px;color:var(--color-text-muted);margin-bottom:8px">点击「解析页面与表单」可识别文档 AcroForm 字段并编辑回填：</div>
            <div id="pdf-form-inputs"></div>
            <label class="settings-check-label"><input type="checkbox" id="pdf-ff-flatten" checked /> 扁平化固化表单与批注（不可再编辑）</label>`;
          break;
        case "sign":
          html += `
            <div class="form-group">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:4px">
                <label class="form-label" style="margin:0">手写签名画板（可选，留空则使用文字印章）</label>
                <button type="button" class="btn btn-sm" id="pdf-sign-clear">清空画板</button>
              </div>
              <canvas id="pdf-sign-canvas" class="pdf-sign-canvas"></canvas>
            </div>
            <div class="grid-2">
              <div class="form-group"><label class="form-label">文字印章备选</label><input id="pdf-sign-stamp" class="input" placeholder="如：已审核确认" /></div>
              <div class="form-group"><label class="form-label">签章所在页码</label><input id="pdf-sign-page" type="number" min="1" value="1" class="input" /></div>
              <div class="form-group"><label class="form-label">水平位置 (%)</label><input id="pdf-sign-x" type="number" min="2" max="90" value="66" class="input" /></div>
              <div class="form-group"><label class="form-label">垂直位置 (%)</label><input id="pdf-sign-y" type="number" min="2" max="90" value="76" class="input" /></div>
            </div>`;
          break;
        case "images_to_pdf":
          html += `
            <div class="grid-2">
              <div class="form-group"><label class="form-label">纸张规格</label>
                <select id="pdf-i2p-size" class="select"><option value="a4">标准 A4 自适应</option><option value="fit">按原图尺寸</option></select>
              </div>
              <div class="form-group"><label class="form-label">页边距 (pt)</label><input id="pdf-i2p-margin" type="number" min="0" max="72" value="18" class="input" /></div>
            </div>`;
          break;
        case "text_to_pdf":
          html += `
            <div style="display:flex;gap:8px;align-items:center;margin-bottom:8px;flex-wrap:wrap">
              <button type="button" class="btn btn-sm" id="pdf-pick-vault-btn">📚 从工作记录/知识库导入文本</button>
              <label class="settings-check-label" style="margin:0"><input type="checkbox" id="pdf-t2p-is-html" /> 按 HTML 源码排版</label>
            </div>
            <div class="grid-2">
              <div class="form-group"><label class="form-label">文档标题</label><input id="pdf-t2p-title" class="input" value="工作汇报文档" /></div>
              <div class="form-group"><label class="form-label">纸张规格</label><select id="pdf-t2p-size" class="select"><option value="a4">A4</option><option value="letter">Letter</option></select></div>
            </div>
            <div class="form-group"><label class="form-label">Markdown 或 HTML 正文 *</label><textarea id="pdf-t2p-content" class="textarea" rows="7" placeholder="# 标题&#10;&#10;正文段落内容…"></textarea></div>`;
          break;
        case "pdf_to_images":
          html += `
            <div class="grid-2">
              <div class="form-group"><label class="form-label">输出格式</label><select id="pdf-p2i-fmt" class="select"><option value="png">PNG 无损高清</option><option value="jpg">JPG 轻量</option></select></div>
              <div class="form-group"><label class="form-label">分辨率 DPI</label><select id="pdf-p2i-dpi" class="select"><option value="72">72 DPI</option><option value="150" selected>150 DPI</option><option value="200">200 DPI</option><option value="300">300 DPI</option></select></div>
            </div>
            <div class="form-group"><label class="form-label">页码范围（留空全部）</label><input id="pdf-page-spec" class="input" placeholder="如：1-3" /></div>`;
          break;
        case "pdf_to_md":
          html += `
            <div class="grid-2">
              <div class="form-group"><label class="form-label">提取格式</label><select id="pdf-ext-mode" class="select"><option value="markdown">结构化 Markdown (.md)</option><option value="text">纯文本 (.txt)</option></select></div>
              <div class="form-group"><label class="form-label">页码范围（留空全部）</label><input id="pdf-page-spec" class="input" placeholder="如：1-5" /></div>
            </div>`;
          break;
        case "extract_images":
          html += `<div class="form-group"><label class="form-label">提取页码范围（留空全部）</label><input id="pdf-page-spec" class="input" placeholder="如：1-10" /></div>`;
          break;
        case "compress":
          html += `<div class="form-group"><label class="form-label">压缩强度</label><select id="pdf-comp-lvl" class="select"><option value="low">轻度无损结构清理</option><option value="medium" selected>均衡压缩（推荐）</option><option value="high">强力瘦身（重采样内嵌图片）</option></select></div>`;
          break;
        case "encrypt":
          html += `
            <div class="grid-2">
              <div class="form-group"><label class="form-label">打开密码 (User Password) *</label><input id="pdf-enc-upw" type="password" class="input" /></div>
              <div class="form-group"><label class="form-label">权限管理密码（留空同打开密码）</label><input id="pdf-enc-opw" type="password" class="input" /></div>
            </div>
            <div style="display:flex;gap:14px;flex-wrap:wrap">
              <label class="settings-check-label"><input type="checkbox" id="pdf-enc-print" checked /> 允许打印</label>
              <label class="settings-check-label"><input type="checkbox" id="pdf-enc-copy" checked /> 允许复制文本</label>
            </div>`;
          break;
        case "decrypt":
          html += `<div class="form-group"><label class="form-label">当前 PDF 打开密码 *</label><input id="pdf-dec-pw" type="password" class="input" placeholder="输入密码解除加密保护" /></div>`;
          break;
        case "metadata":
          html += `
            <div class="grid-2">
              <div class="form-group"><label class="form-label">文档标题 (Title)</label><input id="pdf-meta-title" class="input" /></div>
              <div class="form-group"><label class="form-label">作者 (Author)</label><input id="pdf-meta-author" class="input" /></div>
              <div class="form-group"><label class="form-label">主题 (Subject)</label><input id="pdf-meta-subject" class="input" /></div>
              <div class="form-group"><label class="form-label">关键词 (Keywords)</label><input id="pdf-meta-keywords" class="input" /></div>
            </div>
            <label class="settings-check-label"><input type="checkbox" id="pdf-meta-clear" /> 彻底清空所有隐私元数据（含 XML 元数据）</label>`;
          break;
        default:
          break;
      }
      optionsEl.innerHTML = html;

      if (tool.id === "sign") bindSignCanvas();
      if (tool.id === "text_to_pdf") {
        container.querySelector("#pdf-pick-vault-btn").onclick = openVaultSourceModal;
      }
    }

    async function openVaultSourceModal() {
      try {
        const res = await uiCtx.api.get("vault-sources");
        const items = [
          ...(res.records || []).map((r) => ({ ...r, type: "record", badge: "工作记录" })),
          ...(res.knowledge || []).map((k) => ({ ...k, type: "knowledge", badge: "知识库" })),
        ];
        uiCtx.openModal({
          title: "📚 选择要导入排版的记录或知识文档",
          bodyHtml: items.length
            ? items
                .map(
                  (it) => `<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;padding:8px 0;border-bottom:1px solid var(--color-border)">
                    <span style="min-width:0;flex:1;word-break:break-word"><span class="badge">${esc(it.badge)}</span> ${esc(it.title)}</span>
                    <button type="button" class="btn btn-sm btn-primary" data-pick-src="${esc(it.type)}:${esc(it.id)}">导入</button>
                  </div>`
                )
                .join("")
            : `<div style="font-size:13px;color:var(--color-text-muted)">暂无工作记录或知识文章</div>`,
          footerHtml: `<button type="button" class="btn" id="pdf-v-close">关闭</button>`,
          onMount: (box, close) => {
            box.querySelector("#pdf-v-close").onclick = close;
            box.querySelectorAll("[data-pick-src]").forEach((b) => {
              b.onclick = async () => {
                try {
                  const [et, eid] = b.dataset.pickSrc.split(":");
                  const docData = await uiCtx.api.get(`vault-source/${et}/${eid}`);
                  container.querySelector("#pdf-t2p-title").value = docData.title || "工作文档";
                  container.querySelector("#pdf-t2p-content").value = docData.content || "";
                  close();
                  uiCtx.showToast("已导入正文内容", "success");
                } catch (err) {
                  uiCtx.showToast(err.message || "导入失败", "error");
                }
              };
            });
          },
        });
      } catch (err) {
        uiCtx.showToast(err.message || "获取列表失败", "error");
      }
    }

    function paintResult(res) {
      currentResult = res;
      if (!res) {
        resultBadgeEl.textContent = "等待处理";
        resultPanelEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">选择左侧工具并上传文件后，结果与缩略图预览将在此展示，支持下载或一键归档至知识库/工作记录。</div>`;
        return;
      }
      resultBadgeEl.textContent = res.tool || "完成";
      const statsHtml = `
        <div style="font-size:13px;font-weight:600">${esc(res.title || res.filename)}</div>
        <div style="font-size:12px;color:var(--color-text-muted);margin-top:4px">
          文件名：<code>${esc(res.filename)}</code> · 大小：${fmtBytes(res.size_bytes)}
          ${res.page_count ? ` · ${res.page_count} 页` : ""}
          ${res.saved_pct !== undefined ? ` · 压缩率 <strong style="color:var(--color-success)">-${res.saved_pct}%</strong>` : ""}
        </div>`;

      const textPreview = res.text_content !== undefined
        ? `<textarea id="pdf-extracted-text" class="textarea" rows="8" style="margin-top:10px">${esc(res.text_content)}</textarea>`
        : "";
      const thumbsHtml = (res.thumbs || []).length
        ? `<div class="pdf-thumbs-grid">${res.thumbs
            .map((t) => `<div class="pdf-thumb-card"><img src="${t.thumb_b64}" alt="p.${t.page_num}" /><div class="pdf-thumb-cap">第 ${t.page_num} 页</div></div>`)
            .join("")}</div>`
        : "";

      const canArchive = res.mime_type === "application/pdf" || res.text_content !== undefined;
      resultPanelEl.innerHTML = `
        ${statsHtml}
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
          <button type="button" class="btn btn-sm btn-primary" id="pdf-res-dl">⬇️ 下载结果</button>
          ${canArchive ? `<button type="button" class="btn btn-sm" id="pdf-res-save-know">📥 存入知识库</button>` : ""}
          ${canArchive ? `<button type="button" class="btn btn-sm" id="pdf-res-save-rec">📝 存入工作记录</button>` : ""}
        </div>
        ${textPreview}
        ${thumbsHtml}
      `;

      resultPanelEl.querySelector("#pdf-res-dl").onclick = async () => {
        try {
          await downloadWithAuth(res.download_url, res.filename);
        } catch (err) {
          uiCtx.showToast(err.message, "error");
        }
      };

      const doArchive = async (target) => {
        try {
          const out = await uiCtx.api.post("save-to-vault", {
            job_id: res.job_id,
            target,
            title: res.title || res.filename,
            text_content: res.text_content || "",
          });
          await uiCtx.refreshLookups();
          uiCtx.showToast(target === "record" ? "已归档至工作记录" : "已归档至知识库", "success");
          if (out.href) window.location.hash = out.href;
        } catch (err) {
          uiCtx.showToast(err.message || "归档失败", "error");
        }
      };
      resultPanelEl.querySelector("#pdf-res-save-know")?.addEventListener("click", () => doArchive("knowledge"));
      resultPanelEl.querySelector("#pdf-res-save-rec")?.addEventListener("click", () => doArchive("record"));
    }

    function syncHistBatchUi() {
      const visibleIds = historyItems.map((h) => h.job_id);
      const checkedVisible = visibleIds.filter((id) => selectedHistIds.has(id)).length;
      if (histSelCountEl) histSelCountEl.textContent = `已选 ${selectedHistIds.size}`;
      if (histBatchDelBtn) histBatchDelBtn.disabled = selectedHistIds.size === 0;
      if (histSelAllEl) {
        histSelAllEl.checked = visibleIds.length > 0 && checkedVisible === visibleIds.length;
        histSelAllEl.indeterminate = checkedVisible > 0 && checkedVisible < visibleIds.length;
      }
    }

    let historyVersion = 0;
    async function refreshHistory() {
      const version = ++historyVersion;
      try {
        const qs = new URLSearchParams({ compact: "true" });
        if (histFilterQ) qs.set("q", histFilterQ);
        if (histFilterTool) qs.set("tool", histFilterTool);
        const res = await withDeadline(
          (opts) => uiCtx.api.get(`history?${qs}`, opts), { ms: 15000, message: "加载处理历史超时，请稍后刷新" }
        );
        if (version !== historyVersion || !historyListEl.isConnected) return;
        if (!Array.isArray(res?.items)) throw new Error("处理历史响应不完整");
        historyItems = res.items;
        clearHistBtn.disabled = historyItems.length === 0 && !histFilterQ && !histFilterTool;
        if (!historyItems.length) {
          historyListEl.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">${histFilterQ || histFilterTool ? "无匹配处理记录" : "暂无处理记录"}</div>`;
          syncHistBatchUi();
          return;
        }
        historyListEl.innerHTML = historyItems
          .map(
            (h) => `
            <div class="pdf-history-item ${currentResult?.job_id === h.job_id ? "active" : ""}" data-hjob="${esc(h.job_id)}">
              <input type="checkbox" class="pdf-hist-cb" data-hcb="${esc(h.job_id)}" ${selectedHistIds.has(h.job_id) ? "checked" : ""} aria-label="选择 ${esc(h.title || h.filename)}" />
              <div style="min-width:0;flex:1">
                <div style="font-size:12.5px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(h.title || h.filename)}</div>
                <div style="font-size:11px;color:var(--color-text-muted)">${fmtBytes(h.size_bytes)} · ${esc(uiCtx.formatTimeShort(h.created_at))}</div>
              </div>
              <div style="display:flex;gap:4px;flex-shrink:0">
                <button type="button" class="btn btn-sm" data-hdl="${esc(h.job_id)}">⬇️</button>
                <button type="button" class="btn btn-sm btn-danger" data-hdel="${esc(h.job_id)}">✕</button>
              </div>
            </div>`
          )
          .join("");

        historyListEl.querySelectorAll(".pdf-hist-cb").forEach((cb) => {
          cb.onclick = (e) => e.stopPropagation();
          cb.onchange = () => {
            if (cb.checked) selectedHistIds.add(cb.dataset.hcb);
            else selectedHistIds.delete(cb.dataset.hcb);
            syncHistBatchUi();
          };
        });
        historyListEl.querySelectorAll("[data-hdl]").forEach((b) => {
          b.onclick = (e) => {
            e.stopPropagation();
            const item = historyItems.find((x) => x.job_id === b.dataset.hdl);
            if (item) downloadWithAuth(item.download_url, item.filename).catch((err) => uiCtx.showToast(err.message, "error"));
          };
        });
        historyListEl.querySelectorAll("[data-hdel]").forEach((b) => {
          b.onclick = async (e) => {
            e.stopPropagation();
            const jid = b.dataset.hdel;
            const ok = await uiCtx.confirmDialog({
              title: "删除产出记录",
              message: "确认删除该条 PDF 处理记录及输出文件？",
              confirmText: "确认删除",
              dangerLevel: "medium",
            });
            if (!ok) return;
            try {
              await uiCtx.api.del(`history/${encodeURIComponent(jid)}`);
              selectedHistIds.delete(jid);
              if (currentResult?.job_id === jid) paintResult(null);
              await refreshHistory();
              uiCtx.showToast("已删除处理记录", "success");
            } catch (err) {
              uiCtx.showToast(err.message || "删除失败", "error");
            }
          };
        });
        syncHistBatchUi();
      } catch (err) {
        if (version === historyVersion && historyListEl.isConnected) {
          uiCtx.showToast(esc(err.message || "加载处理历史失败"), "error");
        }
      }
    }

    runBtn.onclick = async () => {
      if (runBtn.disabled) return;
      const tool = getTool();
      if (tool.id === "inspect") return runInspectPdf();
      if (!tool.noFile && !selectedFiles.length) return showError("请先上传文件");

      setBusy(true);
      if (currentResult) resultBadgeEl.textContent = "上次结果";
      const origTxt = runBtn.textContent;
      runBtn.textContent = "处理中…";
      try {
        let res;
        const pw = openPassword();
        if (tool.id === "text_to_pdf") {
          const content = container.querySelector("#pdf-t2p-content").value.trim();
          if (!content) throw new Error("请输入正文内容");
          res = await waitForProcessing((opts) => uiCtx.api.post("convert/text-to-pdf", {
            title: container.querySelector("#pdf-t2p-title").value.trim() || "导出文档",
            content,
            is_html: container.querySelector("#pdf-t2p-is-html").checked,
            page_size: container.querySelector("#pdf-t2p-size").value,
          }, opts));
        } else if (tool.id === "images_to_pdf") {
          const fd = new FormData();
          selectedFiles.forEach((f) => fd.append("files", f));
          fd.append("page_size", container.querySelector("#pdf-i2p-size").value);
          fd.append("margin_pt", container.querySelector("#pdf-i2p-margin").value || "18");
          res = await upload("convert/images-to-pdf", fd);
        } else if (["merge", "split", "extract", "delete_pages", "reorder_rotate", "nup"].includes(tool.id)) {
          if (tool.id === "merge" && selectedFiles.length < 2) throw new Error("合并 PDF 至少上传 2 个文件");
          const fd = new FormData();
          fd.append("action", tool.id);
          selectedFiles.forEach((f) => fd.append("files", f));
          fd.append("password", pw);
          if (tool.id === "merge") {
            fd.append("keep_bookmarks", container.querySelector("#pdf-keep-toc").checked ? "true" : "false");
          } else if (tool.id === "split") {
            fd.append("page_spec", container.querySelector("#pdf-page-spec").value);
            fd.append("split_chunk", container.querySelector("#pdf-split-chunk").value || "1");
          } else if (tool.id === "extract" || tool.id === "delete_pages") {
            fd.append("page_spec", container.querySelector("#pdf-page-spec").value);
          } else if (tool.id === "reorder_rotate") {
            fd.append("order_spec", container.querySelector("#pdf-order-spec").value);
            fd.append("rotations_json", JSON.stringify({ all: Number(container.querySelector("#pdf-rot-all").value || 0) }));
          } else if (tool.id === "nup") {
            fd.append("nup_layout", container.querySelector("#pdf-nup-layout").value);
            fd.append("landscape", container.querySelector("#pdf-nup-land").checked ? "true" : "false");
            fd.append("draw_border", container.querySelector("#pdf-nup-border").checked ? "true" : "false");
          }
          res = await upload("organize", fd);
        } else if (["page_numbers", "watermark", "header_footer", "crop", "color_transform", "fill_flatten", "sign"].includes(tool.id)) {
          const fd = new FormData();
          fd.append("action", tool.id);
          fd.append("file", selectedFiles[0]);
          fd.append("password", pw);
          if (tool.id === "page_numbers") {
            fd.append("position", container.querySelector("#pdf-pn-pos").value);
            fd.append("format_tpl", container.querySelector("#pdf-pn-tpl").value);
            fd.append("start_num", container.querySelector("#pdf-pn-start").value || "1");
            fd.append("font_size", container.querySelector("#pdf-font-size").value || "11");
          } else if (tool.id === "watermark") {
            fd.append("watermark_text", container.querySelector("#pdf-wm-text").value);
            fd.append("color_hex", container.querySelector("#pdf-color-hex").value);
            fd.append("opacity", container.querySelector("#pdf-wm-opacity").value || "0.25");
            fd.append("font_size", container.querySelector("#pdf-font-size").value || "28");
            fd.append("angle", container.querySelector("#pdf-wm-angle").value || "-35");
            fd.append("tiled", container.querySelector("#pdf-wm-tiled").checked ? "true" : "false");
          } else if (tool.id === "header_footer") {
            fd.append("header_text", container.querySelector("#pdf-hf-head").value);
            fd.append("footer_text", container.querySelector("#pdf-hf-foot").value);
            fd.append("divider", container.querySelector("#pdf-hf-div").checked ? "true" : "false");
          } else if (tool.id === "crop") {
            fd.append("top_pct", container.querySelector("#pdf-crop-t").value || "0");
            fd.append("right_pct", container.querySelector("#pdf-crop-r").value || "0");
            fd.append("bottom_pct", container.querySelector("#pdf-crop-b").value || "0");
            fd.append("left_pct", container.querySelector("#pdf-crop-l").value || "0");
            fd.append("page_spec", container.querySelector("#pdf-page-spec").value);
          } else if (tool.id === "color_transform") {
            fd.append("color_mode", container.querySelector("#pdf-ct-mode").value);
            fd.append("bg_hex", container.querySelector("#pdf-ct-bg").value);
          } else if (tool.id === "fill_flatten") {
            const fdict = {};
            container.querySelectorAll(".pdf-acro-field").forEach((inp) => {
              fdict[inp.dataset.fname] = inp.value;
            });
            fd.append("fields_json", JSON.stringify(fdict));
            fd.append("flatten", container.querySelector("#pdf-ff-flatten").checked ? "true" : "false");
          } else if (tool.id === "sign") {
            const canvas = container.querySelector("#pdf-sign-canvas");
            fd.append("signature_b64", signDirty && canvas ? canvas.toDataURL("image/png") : "");
            fd.append("stamp_text", container.querySelector("#pdf-sign-stamp").value);
            fd.append("sign_page", container.querySelector("#pdf-sign-page").value || "1");
            fd.append("x_pct", container.querySelector("#pdf-sign-x").value || "66");
            fd.append("y_pct", container.querySelector("#pdf-sign-y").value || "76");
          }
          res = await upload("edit", fd);
        } else if (["pdf_to_images", "pdf_to_md", "extract_images"].includes(tool.id)) {
          const fd = new FormData();
          fd.append("file", selectedFiles[0]);
          fd.append("password", pw);
          fd.append("page_spec", container.querySelector("#pdf-page-spec")?.value || "");
          if (tool.id === "pdf_to_images") {
            fd.append("mode", "images");
            fd.append("img_format", container.querySelector("#pdf-p2i-fmt").value);
            fd.append("dpi", container.querySelector("#pdf-p2i-dpi").value);
          } else if (tool.id === "pdf_to_md") {
            fd.append("mode", container.querySelector("#pdf-ext-mode").value);
          } else {
            fd.append("mode", "extract_images");
          }
          res = await upload("convert/from-pdf", fd);
        } else {
          // security: compress, encrypt, decrypt, metadata
          const fd = new FormData();
          fd.append("action", tool.id);
          fd.append("file", selectedFiles[0]);
          fd.append("password", pw);
          if (tool.id === "compress") {
            fd.append("level", container.querySelector("#pdf-comp-lvl").value);
          } else if (tool.id === "encrypt") {
            fd.append("user_password", container.querySelector("#pdf-enc-upw").value);
            fd.append("owner_password", container.querySelector("#pdf-enc-opw").value);
            fd.append("allow_print", container.querySelector("#pdf-enc-print").checked ? "true" : "false");
            fd.append("allow_copy", container.querySelector("#pdf-enc-copy").checked ? "true" : "false");
          } else if (tool.id === "metadata") {
            fd.append("meta_title", container.querySelector("#pdf-meta-title").value);
            fd.append("meta_author", container.querySelector("#pdf-meta-author").value);
            fd.append("meta_subject", container.querySelector("#pdf-meta-subject").value);
            fd.append("meta_keywords", container.querySelector("#pdf-meta-keywords").value);
            fd.append("clear_all", container.querySelector("#pdf-meta-clear").checked ? "true" : "false");
          }
          res = await upload("security", fd);
        }

        if (!runBtn.isConnected) return;
        if (!res?.job_id || !res.filename || res.download_url !== `/api/v1/plugins/pdf-toolkit/files/${res.job_id}`) {
          throw new Error("处理响应不完整，请先刷新处理历史，确认结果后再重试。");
        }
        paintResult(res);
        uiCtx.showToast("处理完成", "success");
        void refreshHistory();
      } catch (err) {
        showError(err.message || "处理失败");
      } finally {
        setBusy(false);
        runBtn.textContent = origTxt;
      }
    };

    inspectBtn.onclick = runInspectPdf;

    function addFiles(files) {
      if (runBtn.disabled || !files.length) return;
      selectedFiles = getTool().multi ? [...selectedFiles, ...files] : [files[0]];
      inspectedInfo = null;
      inspectStageEl.innerHTML = "";
      statusEl.textContent = "";
      if (activeToolId === "fill_flatten") paintFormInputs();
      paintFileList();
    }

    dropzoneEl.onclick = (e) => {
      if (e.target !== fileInputEl) fileInputEl.click();
    };
    dropzoneEl.ondragover = (e) => { e.preventDefault(); dropzoneEl.classList.add("is-dragover"); };
    dropzoneEl.ondragleave = () => dropzoneEl.classList.remove("is-dragover");
    dropzoneEl.ondrop = (e) => {
      e.preventDefault();
      dropzoneEl.classList.remove("is-dragover");
      addFiles(Array.from(e.dataTransfer?.files || []));
    };
    fileInputEl.onchange = () => {
      addFiles(Array.from(fileInputEl.files || []));
      fileInputEl.value = "";
    };

    container.querySelector("#pdf-refresh-history-btn").onclick = refreshHistory;
    histQEl.oninput = () => {
      histFilterQ = histQEl.value.trim();
      refreshHistory();
    };
    histToolEl.onchange = () => {
      histFilterTool = histToolEl.value;
      refreshHistory();
    };
    histSelAllEl.onchange = () => {
      historyItems.forEach((h) => {
        if (histSelAllEl.checked) selectedHistIds.add(h.job_id);
        else selectedHistIds.delete(h.job_id);
      });
      refreshHistory();
    };
    histBatchDelBtn.onclick = async () => {
      const ids = Array.from(selectedHistIds);
      if (!ids.length) return;
      const ok = await uiCtx.confirmDialog({
        title: "批量删除产出记录",
        message: `确认永久删除选中的 ${ids.length} 条 PDF 处理记录？`,
        confirmText: `确认删除 (${ids.length})`,
        dangerLevel: "medium",
      });
      if (!ok) return;
      histBatchDelBtn.disabled = true;
      try {
        await uiCtx.api.post("history/batch", { action: "delete", job_ids: ids });
        if (currentResult && ids.includes(currentResult.job_id)) paintResult(null);
        ids.forEach((id) => selectedHistIds.delete(id));
        uiCtx.showToast("已批量删除选中记录", "success");
        await refreshHistory();
      } catch (err) {
        uiCtx.showToast(err.message || "批量删除失败", "error");
        syncHistBatchUi();
      }
    };

    clearHistBtn.onclick = async () => {
      const ok = await uiCtx.confirmDialog({
        title: "清空 PDF 产出历史",
        message: "确定删除所有历史处理产物文件吗？",
        confirmText: "确认清空",
      });
      if (!ok) return;
      try {
        await uiCtx.api.del("history");
        selectedHistIds.clear();
        paintResult(null);
        await refreshHistory();
        uiCtx.showToast("已清空历史记录", "info");
      } catch (err) {
        uiCtx.showToast(err.message || "清空失败", "error");
      }
    };

    container.querySelector("#pdf-settings-btn").onclick = () => {
      window.location.hash = "#/settings?plugin=pdf-toolkit";
    };

    paintCategoryAndTools();
    paintWorkspaceForTool();
    await refreshHistory();
  }

  uiCtx.registerRoute("pdf-toolkit", {
    label: "PDF 工具箱",
    icon: "📄",
    render: renderPage,
  });

  uiCtx.registerDashboardWidget({
    id: "pdf-toolkit-widget",
    title: "📄 PDF 全能工具箱",
    defaultHidden: true,
    render: async (el) => {
      try {
        const res = await withDeadline((opts) => uiCtx.api.get("history?compact=true", opts), { ms: 15000, message: "加载处理历史超时" });
        const items = res.items || [];
        el.innerHTML = `
          <div style="font-size:12.5px;color:var(--color-text-secondary);margin-bottom:8px">
            覆盖合并拆分、重排旋转、页码水印、签章加密、格式互转 · <a href="#/pdf-toolkit">打开工具箱 →</a>
          </div>
          ${items.length
            ? items.slice(0, 3).map((h) => `<div style="font-size:12px;padding:4px 0;border-bottom:1px solid var(--color-border)">${esc(h.title || h.filename)}</div>`).join("")
            : `<div style="font-size:12px;color:var(--color-text-muted)">暂无最近处理的 PDF 任务</div>`}
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
      }
    },
  });

  const exportPdfFromEntity = async (entity, defaultTitle) => {
    const title = (entity?.title || defaultTitle || "导出文档").slice(0, 120);
    const body = (entity?.content || entity?.markdown || "").trim();
    if (!body) {
      uiCtx.showToast("当前内容为空，无法导出 PDF", "warning");
      return;
    }
    try {
      const res = await uiCtx.api.post("convert/text-to-pdf", {
        title,
        content: body,
        is_html: false,
        page_size: "a4",
      });
      uiCtx.showToast("已生成 PDF，可前往工具箱预览或下载", "success");
      uiCtx.openModal({
        title: "📄 PDF 导出成功",
        bodyHtml: `
          <div style="font-size:13px;line-height:1.6">
            <div>文件名：<code>${esc(res.filename || `${title}.pdf`)}</code></div>
            <div>页数：${Number(res.page_count || 1)} 页</div>
          </div>
        `,
        footerHtml: `
          <button type="button" class="btn btn-sm" id="pdf-ent-close">关闭</button>
          <a href="#/pdf-toolkit" class="btn btn-sm btn-primary" id="pdf-ent-goto">打开 PDF 工具箱</a>
        `,
        onMount: (box, close) => {
          box.querySelector("#pdf-ent-close").onclick = close;
          box.querySelector("#pdf-ent-goto").onclick = () => close();
        },
      });
    } catch (err) {
      uiCtx.showToast(err.message || "导出 PDF 失败", "error");
    }
  };

  uiCtx.registerEntityAction("record", {
    id: "export-pdf",
    label: "📄 导出 PDF",
    title: "将当前工作记录一键排版导出为 PDF",
    onClick: (rec) => exportPdfFromEntity(rec, `工作记录-${rec?.record_date || ""}`),
  });
  uiCtx.registerEntityAction("knowledge", {
    id: "export-pdf",
    label: "📄 导出 PDF",
    title: "将当前知识文档一键排版导出为 PDF",
    onClick: (art) => exportPdfFromEntity(art, "知识文档"),
  });
  uiCtx.registerEntityAction("report", {
    id: "export-pdf",
    label: "📄 导出 PDF",
    title: "将当前报告一键排版导出为 PDF",
    onClick: (rep) => exportPdfFromEntity(rep, "工作报告"),
  });
}
