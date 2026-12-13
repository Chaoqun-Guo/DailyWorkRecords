export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  const MODES = [
    { id: "convert", label: "📐 格式转换与压缩", multi: false },
    { id: "transform", label: "✂️ 缩放裁剪与旋转", multi: false },
    { id: "beautify", label: "🎨 水印滤镜与相框", multi: false },
    { id: "compose", label: "🧩 拼接切图与 PDF", multi: true },
    { id: "exif", label: "🛡️ EXIF 隐私体检", multi: false },
  ];

  function fmtBytes(n) {
    const v = Number(n || 0);
    if (v < 1024) return `${v} B`;
    if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
    return `${(v / (1024 * 1024)).toFixed(2)} MB`;
  }

  async function downloadWithAuth(url, filename) {
    const token = localStorage.getItem("worklog_access_token") || "";
    const resp = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
    if (!resp.ok) throw new Error(`下载失败 (${resp.status})`);
    const blob = await resp.blob();
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objUrl;
    a.download = filename || "output.png";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objUrl), 5000);
  }

  async function renderPage(container) {
    let activeMode = "convert";
    let selectedFiles = [];
    let inspectedInfo = null;
    let currentResult = null;
    let historyItems = [];
    const selectedHistIds = new Set();

    const getMode = () => MODES.find((m) => m.id === activeMode) || MODES[0];

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🖼️ 图片全能工坊</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">本地一站式处理 · 支持多格式压缩、尺寸裁剪旋转、中文水印滤镜相框、长图/宫格拼接切图及 EXIF 脱敏</div>
        </div>
        <button type="button" class="btn btn-sm" id="img-settings-btn">⚙️ 插件参数</button>
      </div>

      <div id="img-mode-tabs" class="img-tabs"></div>

      <div class="img-workspace">
        <div class="card" id="img-work-card">
          <h3 class="card-title">
            <span id="img-active-title">格式转换与压缩</span>
            <span class="badge">支持 Ctrl+V 粘贴图片</span>
          </h3>

          <div class="img-dropzone" id="img-dropzone">
            <div style="font-weight:600;margin-bottom:4px">点击选择、拖拽上传或直接 Ctrl/Cmd+V 粘贴图片</div>
            <div id="img-drop-hint" style="font-size:12px;color:var(--color-text-muted)">支持 PNG / JPG / WebP / GIF / BMP / TIFF / ICO</div>
            <input id="img-file-input" type="file" accept="image/*" class="hidden" />
          </div>

          <div id="img-file-list" class="img-file-list"></div>
          <div id="img-options-host"></div>

          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
            <button type="button" class="btn btn-primary" id="img-run-btn">⚡ 开始处理</button>
            <button type="button" class="btn" id="img-inspect-btn">🔍 读取 EXIF 与属性</button>
          </div>

          <div id="img-inspect-host"></div>
        </div>

        <div>
          <div class="card" id="img-result-card" style="margin-bottom:16px">
            <h3 class="card-title">
              <span>✨ 处理结果预览</span>
              <span class="badge" id="img-result-badge">等待处理</span>
            </h3>
            <div id="img-result-panel">
              <div style="font-size:13px;color:var(--color-text-muted)">上传图片并点击处理后，预览图、体积对比与归档入口将在此展示。</div>
            </div>
          </div>

          <div class="card" id="img-history-card">
            <h3 class="card-title" style="flex-wrap:wrap;gap:8px">
              <span>🕘 最近处理记录</span>
              <button type="button" class="btn btn-sm btn-danger" id="img-clear-history" disabled>清空历史</button>
            </h3>
            <div class="img-history-toolbar">
              <input id="img-hist-q" type="search" class="input" style="flex:1 1 160px;min-width:0" placeholder="搜索图片标题或文件名…" />
            </div>
            <div class="img-history-batch">
              <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
                <input type="checkbox" id="img-hist-sel-all" /> 全选 (<span id="img-hist-sel-cnt">0</span>)
              </label>
              <button type="button" class="btn btn-sm btn-danger" id="img-hist-batch-del" disabled>🗑️ 批量删除</button>
            </div>
            <div id="img-history-list">
              <div style="font-size:12px;color:var(--color-text-muted)">暂无处理记录</div>
            </div>
          </div>
        </div>
      </div>
    `;

    const tabsEl = container.querySelector("#img-mode-tabs");
    const activeTitleEl = container.querySelector("#img-active-title");
    const dropzoneEl = container.querySelector("#img-dropzone");
    const dropHintEl = container.querySelector("#img-drop-hint");
    const fileInputEl = container.querySelector("#img-file-input");
    const fileListEl = container.querySelector("#img-file-list");
    const optionsHostEl = container.querySelector("#img-options-host");
    const runBtn = container.querySelector("#img-run-btn");
    const inspectBtn = container.querySelector("#img-inspect-btn");
    const inspectHostEl = container.querySelector("#img-inspect-host");
    const resultBadgeEl = container.querySelector("#img-result-badge");
    const resultPanelEl = container.querySelector("#img-result-panel");
    const historyListEl = container.querySelector("#img-history-list");
    const clearHistBtn = container.querySelector("#img-clear-history");
    const histQEl = container.querySelector("#img-hist-q");
    const histSelAllEl = container.querySelector("#img-hist-sel-all");
    const histSelCntEl = container.querySelector("#img-hist-sel-cnt");
    const histBatchDelBtn = container.querySelector("#img-hist-batch-del");

    function paintTabs() {
      tabsEl.innerHTML = MODES.map(
        (m) => `<button type="button" class="img-tab ${activeMode === m.id ? "active" : ""}" data-imode="${m.id}">${esc(m.label)}</button>`
      ).join("");
      tabsEl.querySelectorAll("[data-imode]").forEach((btn) => {
        btn.onclick = () => {
          activeMode = btn.dataset.imode;
          if (!getMode().multi && selectedFiles.length > 1) {
            selectedFiles = [selectedFiles[0]];
          }
          paintTabs();
          paintModeOptions();
          paintFileList();
        };
      });
    }

    function paintFileList() {
      const m = getMode();
      fileInputEl.multiple = Boolean(m.multi);
      dropHintEl.textContent = m.multi
        ? "支持上传多张图片进行长图/宫格拼接或合成 PDF（可调整前后顺序）"
        : "支持 PNG / JPG / WebP / GIF / BMP / TIFF / ICO";
      if (!selectedFiles.length) {
        fileListEl.innerHTML = "";
        return;
      }
      fileListEl.innerHTML = selectedFiles
        .map(
          (f, idx) => `
          <div class="img-file-row">
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;min-width:0">${idx + 1}. ${esc(f.name)} (${fmtBytes(f.size)})</span>
            <div style="display:flex;gap:4px">
              ${m.multi && idx > 0 ? `<button type="button" class="btn btn-sm" data-iup="${idx}">↑</button>` : ""}
              ${m.multi && idx < selectedFiles.length - 1 ? `<button type="button" class="btn btn-sm" data-idown="${idx}">↓</button>` : ""}
              <button type="button" class="btn btn-sm btn-danger" data-idel="${idx}">✕</button>
            </div>
          </div>`
        )
        .join("");
      fileListEl.querySelectorAll("[data-iup]").forEach((b) => {
        b.onclick = () => {
          const i = Number(b.dataset.iup);
          [selectedFiles[i - 1], selectedFiles[i]] = [selectedFiles[i], selectedFiles[i - 1]];
          paintFileList();
        };
      });
      fileListEl.querySelectorAll("[data-idown]").forEach((b) => {
        b.onclick = () => {
          const i = Number(b.dataset.idown);
          [selectedFiles[i], selectedFiles[i + 1]] = [selectedFiles[i + 1], selectedFiles[i]];
          paintFileList();
        };
      });
      fileListEl.querySelectorAll("[data-idel]").forEach((b) => {
        b.onclick = () => {
          selectedFiles.splice(Number(b.dataset.idel), 1);
          inspectedInfo = null;
          inspectHostEl.innerHTML = "";
          paintFileList();
        };
      });
    }

    const FORMAT_OPTIONS = `
      <option value="png">PNG (无损透明)</option>
      <option value="webp">WebP (高压缩比)</option>
      <option value="jpg">JPEG (通用照片)</option>
      <option value="gif">GIF</option>
      <option value="bmp">BMP</option>
      <option value="tiff">TIFF</option>
      <option value="ico">ICO 图标</option>
    `;

    function paintModeOptions() {
      const m = getMode();
      activeTitleEl.textContent = m.label;
      runBtn.textContent = activeMode === "exif" ? "🧹 一键清除 EXIF 隐私元数据" : `⚡ 执行：${m.label.replace(/^[^\s]+\s/, "")}`;

      if (activeMode === "convert") {
        optionsHostEl.innerHTML = `
          <div class="grid-2">
            <div class="form-group"><label class="form-label">目标格式</label><select id="img-c-fmt" class="select">${FORMAT_OPTIONS}</select></div>
            <div class="form-group"><label class="form-label">导出质量 (10-100)</label><input id="img-c-qual" type="number" min="10" max="100" value="85" class="input" /></div>
            <div class="form-group"><label class="form-label">限制最长边 px（0=保持原尺寸）</label><input id="img-c-maxside" type="number" min="0" max="8000" value="0" class="input" /></div>
            <div class="form-group"><label class="form-label">透明转底色（导出 JPG/BMP 生效）</label><input id="img-c-bg" type="color" value="#ffffff" class="input" /></div>
          </div>`;
        container.querySelector("#img-c-fmt").value = "webp";
      } else if (activeMode === "transform") {
        optionsHostEl.innerHTML = `
          <div class="grid-2">
            <div class="form-group"><label class="form-label">目标宽度 px（0=自动）</label><input id="img-t-w" type="number" min="0" max="8000" value="0" class="input" /></div>
            <div class="form-group"><label class="form-label">目标高度 px（0=自动）</label><input id="img-t-h" type="number" min="0" max="8000" value="0" class="input" /></div>
            <div class="form-group"><label class="form-label">等比缩放百分比 (%)</label><input id="img-t-scale" type="number" min="5" max="400" value="100" class="input" /></div>
            <div class="form-group"><label class="form-label">预设比例居中裁剪</label>
              <select id="img-t-aspect" class="select"><option value="">不按比例裁剪</option><option value="1:1">1:1 头像正方形</option><option value="16:9">16:9 宽屏</option><option value="4:3">4:3 标准</option><option value="3:2">3:2 摄影</option><option value="9:16">9:16 竖屏</option></select>
            </div>
            <div class="form-group"><label class="form-label">顺时针旋转角度</label>
              <select id="img-t-rot" class="select"><option value="0">0°</option><option value="90">90°</option><option value="180">180°</option><option value="270">270°</option></select>
            </div>
            <div class="form-group"><label class="form-label">导出格式</label><select id="img-t-fmt" class="select">${FORMAT_OPTIONS}</select></div>
          </div>
          <div style="display:flex;gap:14px;flex-wrap:wrap">
            <label class="settings-check-label"><input type="checkbox" id="img-t-aspect-keep" checked /> 保持宽高比</label>
            <label class="settings-check-label"><input type="checkbox" id="img-t-fliph" /> 水平镜像翻转</label>
            <label class="settings-check-label"><input type="checkbox" id="img-t-flipv" /> 垂直翻转</label>
          </div>`;
      } else if (activeMode === "beautify") {
        optionsHostEl.innerHTML = `
          <div class="grid-2">
            <div class="form-group"><label class="form-label">艺术滤镜预设</label>
              <select id="img-b-filter" class="select">
                <option value="none">原图无滤镜</option><option value="grayscale">黑白灰度</option><option value="autocontrast">自动对比增强</option><option value="sepia">复古暖棕</option><option value="sharpen">高清锐化</option><option value="blur">柔和虚化</option><option value="invert">反色效果</option><option value="emboss">浮雕轮廓</option>
              </select>
            </div>
            <div class="form-group"><label class="form-label">导出格式</label><select id="img-b-fmt" class="select">${FORMAT_OPTIONS}</select></div>
            <div class="form-group"><label class="form-label">亮度 (0.2-2.0)</label><input id="img-b-bright" type="number" step="0.1" min="0.2" max="2.0" value="1.0" class="input" /></div>
            <div class="form-group"><label class="form-label">对比度 / 饱和度</label>
              <div style="display:flex;gap:6px"><input id="img-b-cont" type="number" step="0.1" min="0.2" max="2.0" value="1.0" class="input" title="对比度" /><input id="img-b-sat" type="number" step="0.1" min="0" max="2.5" value="1.0" class="input" title="饱和度" /></div>
            </div>
            <div class="form-group"><label class="form-label">中文/英文水印文字（可选）</label><input id="img-b-wm" class="input" placeholder="如：内部技术文档 @Worklog" /></div>
            <div class="form-group"><label class="form-label">水印分布与颜色</label>
              <div style="display:flex;gap:6px"><select id="img-b-wmpos" class="select"><option value="tiled">全图斜铺</option><option value="bottom-right">右下角</option><option value="center">居中</option></select><input id="img-b-wmcol" type="color" value="#334155" class="input" style="width:60px" /></div>
            </div>
            <div class="form-group"><label class="form-label">圆角半径 (px)</label><input id="img-b-radius" type="number" min="0" max="200" value="0" class="input" /></div>
            <div class="form-group"><label class="form-label">相框留白 (px) 与底色</label>
              <div style="display:flex;gap:6px"><input id="img-b-pad" type="number" min="0" max="120" value="0" class="input" /><input id="img-b-padcol" type="color" value="#f1f5f9" class="input" style="width:60px" /></div>
            </div>
          </div>`;
      } else if (activeMode === "compose") {
        optionsHostEl.innerHTML = `
          <div class="grid-2">
            <div class="form-group"><label class="form-label">组合处理动作</label>
              <select id="img-p-act" class="select"><option value="stitch">多图拼接 (长图/宫格)</option><option value="split_grid">九宫格 / 四宫格切图</option><option value="to_pdf">多图合成为 PDF</option></select>
            </div>
            <div class="form-group" id="img-p-dir-wrap"><label class="form-label">拼接方式</label>
              <select id="img-p-dir" class="select"><option value="vertical">纵向长图拼接</option><option value="horizontal">横向拼接</option><option value="grid2">2×2 网格拼图</option><option value="grid3">3×3 网格拼图</option></select>
            </div>
            <div class="form-group hidden" id="img-p-grid-wrap"><label class="form-label">切分规格</label>
              <select id="img-p-griddim" class="select"><option value="3">3×3 九宫格 (9张)</option><option value="2">2×2 四宫格 (4张)</option></select>
            </div>
            <div class="form-group"><label class="form-label">图片间距 (px) 与底色</label>
              <div style="display:flex;gap:6px"><input id="img-p-gap" type="number" min="0" max="60" value="8" class="input" /><input id="img-p-bg" type="color" value="#ffffff" class="input" style="width:60px" /></div>
            </div>
            <div class="form-group"><label class="form-label">输出格式</label><select id="img-p-fmt" class="select">${FORMAT_OPTIONS}</select></div>
          </div>`;
        const actSel = container.querySelector("#img-p-act");
        actSel.onchange = () => {
          container.querySelector("#img-p-dir-wrap").classList.toggle("hidden", actSel.value !== "stitch");
          container.querySelector("#img-p-grid-wrap").classList.toggle("hidden", actSel.value !== "split_grid");
        };
      } else {
        optionsHostEl.innerHTML = `
          <div class="form-group"><label class="form-label">脱敏后导出格式</label><select id="img-e-fmt" class="select">${FORMAT_OPTIONS}</select></div>
          <div style="font-size:12px;color:var(--color-text-muted)">先点击「读取 EXIF 与属性」可核查设备型号、拍摄时间与 GPS 经纬度；点击上方主按钮可彻底剥离所有 EXIF 隐私标签。</div>`;
      }
    }

    async function runInspectImage() {
      if (!selectedFiles.length) return uiCtx.showToast("请先上传图片", "warning");
      inspectBtn.disabled = true;
      try {
        const fd = new FormData();
        fd.append("file", selectedFiles[0]);
        const info = await uiCtx.api.upload("inspect", fd);
        inspectedInfo = info;
        const entries = Object.entries(info.exif || {});
        inspectHostEl.innerHTML = `
          <div style="margin-top:12px;padding:10px;border:1px solid var(--color-border);border-radius:var(--radius-sm);background:var(--color-bg-secondary)">
            <div style="font-size:12.5px;font-weight:600">
              ${esc(info.filename)} · ${info.oriented_width}×${info.oriented_height} · ${esc(info.format || info.mode)} · ${fmtBytes(info.size_bytes)}
              ${info.has_gps ? `<span class="badge badge-danger" style="margin-left:6px">⚠️ 含 GPS 定位隐私</span>` : info.has_exif ? `<span class="badge" style="margin-left:6px">含 ${entries.length} 项 EXIF</span>` : `<span class="badge badge-success" style="margin-left:6px">无 EXIF 隐私</span>`}
            </div>
            <div class="img-preview-box"><img src="${info.preview_b64}" alt="原图预览" /></div>
            ${entries.length
              ? `<table class="img-exif-table"><thead><tr><th>EXIF 标签</th><th>值</th></tr></thead><tbody>${entries
                  .slice(0, 16)
                  .map(([k, v]) => `<tr><td><code>${esc(k)}</code></td><td>${esc(v)}</td></tr>`)
                  .join("")}</tbody></table>`
              : ""}
          </div>`;
      } catch (err) {
        uiCtx.showToast(err.message || "读取图片失败", "error");
      } finally {
        inspectBtn.disabled = false;
      }
    }

    function paintResult(res) {
      currentResult = res;
      if (!res) {
        resultBadgeEl.textContent = "等待处理";
        resultPanelEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">上传图片并点击处理后，预览图、体积对比与归档入口将在此展示。</div>`;
        return;
      }
      resultBadgeEl.textContent = res.tool || "完成";
      const previewHtml = res.preview_b64
        ? `<div class="img-preview-box"><img src="${res.preview_b64}" alt="${esc(res.filename)}" /></div>`
        : Array.isArray(res.thumbs) && res.thumbs.length
          ? `<div class="img-tiles-grid">${res.thumbs.map((t) => `<img src="${t}" alt="切图" />`).join("")}</div>`
          : "";
      const canArchive = res.mime_type !== "application/zip";
      resultPanelEl.innerHTML = `
        <div style="font-size:13px;font-weight:600">${esc(res.title || res.filename)}</div>
        <div style="font-size:12px;color:var(--color-text-muted);margin-top:4px">
          文件：<code>${esc(res.filename)}</code> · ${fmtBytes(res.size_bytes)}
          ${res.width ? ` · ${res.width}×${res.height}` : ""}
          ${res.saved_pct !== undefined ? ` · 体积变化 <strong style="color:var(--color-success)">-${res.saved_pct}%</strong>` : ""}
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
          <button type="button" class="btn btn-sm btn-primary" id="img-res-dl">⬇️ 下载结果</button>
          ${canArchive ? `<button type="button" class="btn btn-sm" id="img-res-save-rec">📝 存入工作记录</button>` : ""}
          ${canArchive ? `<button type="button" class="btn btn-sm" id="img-res-save-know">📥 存入知识库</button>` : ""}
        </div>
        ${previewHtml}
      `;

      resultPanelEl.querySelector("#img-res-dl").onclick = () => {
        downloadWithAuth(res.download_url, res.filename).catch((err) => uiCtx.showToast(err.message, "error"));
      };
      const doArchive = async (target) => {
        try {
          const out = await uiCtx.api.post("save-to-vault", {
            job_id: res.job_id,
            target,
            title: res.title || res.filename,
          });
          await uiCtx.refreshLookups();
          uiCtx.showToast(target === "record" ? "已存入工作记录" : "已存入知识库", "success");
          if (out.href) window.location.hash = out.href;
        } catch (err) {
          uiCtx.showToast(err.message || "归档失败", "error");
        }
      };
      resultPanelEl.querySelector("#img-res-save-rec")?.addEventListener("click", () => doArchive("record"));
      resultPanelEl.querySelector("#img-res-save-know")?.addEventListener("click", () => doArchive("knowledge"));
    }

    function syncHistBatchUi() {
      const ids = historyItems.map((h) => h.job_id);
      const chkVis = ids.filter((id) => selectedHistIds.has(id)).length;
      histSelCntEl.textContent = String(selectedHistIds.size);
      histBatchDelBtn.disabled = selectedHistIds.size === 0;
      histSelAllEl.checked = ids.length > 0 && chkVis === ids.length;
      histSelAllEl.indeterminate = chkVis > 0 && chkVis < ids.length;
    }

    async function refreshHistory() {
      const q = histQEl.value.trim();
      try {
        const res = await uiCtx.api.get(q ? `history?q=${encodeURIComponent(q)}` : "history");
        historyItems = res.items || [];
        clearHistBtn.disabled = historyItems.length === 0 && !q;
        if (!historyItems.length) {
          historyListEl.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">${q ? "无匹配处理记录" : "暂无处理记录"}</div>`;
          syncHistBatchUi();
          return;
        }
        historyListEl.innerHTML = historyItems
          .map(
            (h) => `
            <div class="img-history-item ${currentResult?.job_id === h.job_id ? "active" : ""}">
              <input type="checkbox" class="img-hist-cb" data-ihcb="${esc(h.job_id)}" ${selectedHistIds.has(h.job_id) ? "checked" : ""} aria-label="选择 ${esc(h.title || h.filename)}" />
              <div style="min-width:0;flex:1">
                <div style="font-size:12.5px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(h.title || h.filename)}</div>
                <div style="font-size:11px;color:var(--color-text-muted)">${fmtBytes(h.size_bytes)} · ${esc(uiCtx.formatTimeShort(h.created_at))}</div>
              </div>
              <div style="display:flex;gap:4px;flex-shrink:0">
                <button type="button" class="btn btn-sm" data-ihdl="${esc(h.job_id)}">⬇️</button>
                <button type="button" class="btn btn-sm btn-danger" data-ihdel="${esc(h.job_id)}">✕</button>
              </div>
            </div>`
          )
          .join("");
        historyListEl.querySelectorAll(".img-hist-cb").forEach((cb) => {
          cb.onchange = () => {
            if (cb.checked) selectedHistIds.add(cb.dataset.ihcb);
            else selectedHistIds.delete(cb.dataset.ihcb);
            syncHistBatchUi();
          };
        });
        historyListEl.querySelectorAll("[data-ihdl]").forEach((b) => {
          b.onclick = () => {
            const it = historyItems.find((x) => x.job_id === b.dataset.ihdl);
            if (it) downloadWithAuth(it.download_url, it.filename).catch((err) => uiCtx.showToast(err.message, "error"));
          };
        });
        historyListEl.querySelectorAll("[data-ihdel]").forEach((b) => {
          b.onclick = async () => {
            const jid = b.dataset.ihdel;
            const ok = await uiCtx.confirmDialog({
              title: "删除图片记录",
              message: "确认删除该条图片处理记录及输出文件？",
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
        uiCtx.showToast(err.message || "加载处理历史失败", "error");
      }
    }

    histQEl.oninput = () => refreshHistory();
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
        title: "批量删除图片记录",
        message: `确认永久删除选中的 ${ids.length} 条图片记录？`,
        confirmText: `确认删除 (${ids.length})`,
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        await uiCtx.api.post("history/batch", { action: "delete", job_ids: ids });
        if (currentResult && ids.includes(currentResult.job_id)) paintResult(null);
        ids.forEach((id) => selectedHistIds.delete(id));
        uiCtx.showToast("已批量删除选中记录", "success");
        await refreshHistory();
      } catch (err) {
        uiCtx.showToast(err.message || "批量删除失败", "error");
      }
    };

    runBtn.onclick = async () => {
      if (!selectedFiles.length) return uiCtx.showToast("请先选择或粘贴图片", "warning");
      runBtn.disabled = true;
      const origTxt = runBtn.textContent;
      runBtn.textContent = "处理中…";
      try {
        let res;
        if (activeMode === "convert") {
          const fd = new FormData();
          fd.append("file", selectedFiles[0]);
          fd.append("target_format", container.querySelector("#img-c-fmt").value);
          fd.append("quality", container.querySelector("#img-c-qual").value || "85");
          fd.append("max_side", container.querySelector("#img-c-maxside").value || "0");
          fd.append("bg_hex", container.querySelector("#img-c-bg").value || "#ffffff");
          res = await uiCtx.api.upload("convert", fd);
        } else if (activeMode === "transform") {
          const fd = new FormData();
          fd.append("file", selectedFiles[0]);
          fd.append("width", container.querySelector("#img-t-w").value || "0");
          fd.append("height", container.querySelector("#img-t-h").value || "0");
          fd.append("scale_pct", container.querySelector("#img-t-scale").value || "100");
          fd.append("crop_aspect", container.querySelector("#img-t-aspect").value || "");
          fd.append("rotate_deg", container.querySelector("#img-t-rot").value || "0");
          fd.append("target_format", container.querySelector("#img-t-fmt").value);
          fd.append("keep_aspect", container.querySelector("#img-t-aspect-keep").checked ? "true" : "false");
          fd.append("flip_h", container.querySelector("#img-t-fliph").checked ? "true" : "false");
          fd.append("flip_v", container.querySelector("#img-t-flipv").checked ? "true" : "false");
          res = await uiCtx.api.upload("transform", fd);
        } else if (activeMode === "beautify") {
          const fd = new FormData();
          fd.append("file", selectedFiles[0]);
          fd.append("filter_preset", container.querySelector("#img-b-filter").value);
          fd.append("target_format", container.querySelector("#img-b-fmt").value);
          fd.append("brightness", container.querySelector("#img-b-bright").value || "1.0");
          fd.append("contrast", container.querySelector("#img-b-cont").value || "1.0");
          fd.append("saturation", container.querySelector("#img-b-sat").value || "1.0");
          fd.append("watermark_text", container.querySelector("#img-b-wm").value || "");
          fd.append("wm_position", container.querySelector("#img-b-wmpos").value);
          fd.append("wm_color_hex", container.querySelector("#img-b-wmcol").value);
          fd.append("corner_radius", container.querySelector("#img-b-radius").value || "0");
          fd.append("frame_padding", container.querySelector("#img-b-pad").value || "0");
          fd.append("frame_bg_hex", container.querySelector("#img-b-padcol").value || "#f1f5f9");
          res = await uiCtx.api.upload("beautify", fd);
        } else if (activeMode === "compose") {
          const act = container.querySelector("#img-p-act").value;
          if (act === "stitch" && selectedFiles.length < 2) throw new Error("多图拼接至少需要上传 2 张图片");
          const fd = new FormData();
          fd.append("action", act);
          selectedFiles.forEach((f) => fd.append("files", f));
          fd.append("direction", container.querySelector("#img-p-dir").value);
          fd.append("grid_dim", container.querySelector("#img-p-griddim").value);
          fd.append("gap", container.querySelector("#img-p-gap").value || "8");
          fd.append("bg_hex", container.querySelector("#img-p-bg").value || "#ffffff");
          fd.append("target_format", container.querySelector("#img-p-fmt").value);
          res = await uiCtx.api.upload("compose", fd);
        } else {
          const fd = new FormData();
          fd.append("action", "strip_exif");
          fd.append("files", selectedFiles[0]);
          fd.append("target_format", container.querySelector("#img-e-fmt").value);
          res = await uiCtx.api.upload("compose", fd);
        }

        paintResult(res);
        uiCtx.showToast("图片处理完成", "success");
        await refreshHistory();
      } catch (err) {
        uiCtx.showToast(err.message || "处理失败", "error");
      } finally {
        if (runBtn.isConnected) {
          runBtn.disabled = false;
          runBtn.textContent = origTxt;
        }
      }
    };

    inspectBtn.onclick = runInspectImage;
    dropzoneEl.onclick = () => fileInputEl.click();
    dropzoneEl.ondragover = (e) => { e.preventDefault(); dropzoneEl.classList.add("is-dragover"); };
    dropzoneEl.ondragleave = () => dropzoneEl.classList.remove("is-dragover");
    dropzoneEl.ondrop = (e) => {
      e.preventDefault();
      dropzoneEl.classList.remove("is-dragover");
      const files = Array.from(e.dataTransfer?.files || []);
      if (!files.length) return;
      selectedFiles = getMode().multi ? [...selectedFiles, ...files] : [files[0]];
      paintFileList();
    };
    fileInputEl.onchange = () => {
      const files = Array.from(fileInputEl.files || []);
      if (!files.length) return;
      selectedFiles = getMode().multi ? [...selectedFiles, ...files] : [files[0]];
      fileInputEl.value = "";
      paintFileList();
    };
    container.addEventListener("paste", (e) => {
      const imgs = Array.from(e.clipboardData?.files || []).filter((f) => (f.type || "").startsWith("image/"));
      if (!imgs.length) return;
      selectedFiles = getMode().multi ? [...selectedFiles, ...imgs] : [imgs[0]];
      paintFileList();
      uiCtx.showToast(`已从剪贴板载入 ${imgs.length} 张图片`, "info");
    });

    clearHistBtn.onclick = async () => {
      const ok = await uiCtx.confirmDialog({
        title: "清空图片处理历史",
        message: "确定删除所有历史输出图片记录吗？",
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

    container.querySelector("#img-settings-btn").onclick = () => {
      window.location.hash = "#/settings?plugin=image-studio";
    };

    paintTabs();
    paintModeOptions();
    await refreshHistory();
  }

  uiCtx.registerRoute("image-studio", {
    label: "图片工坊",
    icon: "🖼️",
    render: renderPage,
  });

  uiCtx.registerDashboardWidget({
    id: "image-studio-widget",
    title: "🖼️ 图片全能工坊",
    defaultHidden: true,
    render: async (el) => {
      try {
        const res = await uiCtx.api.get("history");
        const items = res.items || [];
        el.innerHTML = `
          <div style="font-size:12.5px;color:var(--color-text-secondary);margin-bottom:8px">
            格式转换压缩、缩放裁剪、中文水印滤镜、拼接切图、EXIF 脱敏 · <a href="#/image-studio">打开工坊 →</a>
          </div>
          ${items.length
            ? items.slice(0, 3).map((h) => `<div style="font-size:12px;padding:4px 0;border-bottom:1px solid var(--color-border)">${esc(h.title || h.filename)}</div>`).join("")
            : `<div style="font-size:12px;color:var(--color-text-muted)">暂无最近处理的图片任务</div>`}
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
      }
    },
  });
}
