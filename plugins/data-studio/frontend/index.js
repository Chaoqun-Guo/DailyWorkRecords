export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  async function downloadWithAuth(url, filename) {
    const token = localStorage.getItem("worklog_access_token") || "";
    const resp = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
    if (!resp.ok) throw new Error(`下载失败 (${resp.status})`);
    const blob = await resp.blob();
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objUrl;
    a.download = filename || "export.xlsx";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objUrl), 5000);
  }

  async function renderPage(container) {
    let selectedFile = null;
    let currentDataset = null;
    let activeSheet = "";
    let currentPivot = null;
    let historyItems = [];
    let defaultTarget = "knowledge";

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">📊 表格与数据透视工坊</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">XLSX(多Sheet)/CSV/JSON/Markdown 表格导入 · 列统计 · 筛选排序 · 透视聚合 · SVG 图表与导出归档</div>
        </div>
        <button type="button" class="btn btn-sm" id="ds-settings-btn">⚙️ 插件参数</button>
      </div>

      <div class="ds-grid">
        <div class="card">
          <h3 class="card-title">1. 导入数据表</h3>
          <div class="ds-dropzone" id="ds-dropzone">
            <div style="font-size:22px;margin-bottom:4px">📑</div>
            <div id="ds-file-label" style="font-size:13px;font-weight:500">点击或拖拽文件到此 (.xlsx / .csv / .tsv / .json / .md)</div>
            <input id="ds-file-input" type="file" accept=".xlsx,.csv,.tsv,.json,.md" style="display:none" />
          </div>
          <div class="form-group">
            <label class="form-label">数据集名称</label>
            <input id="ds-title" class="input" placeholder="例如：Q4 研发工时与缺陷台账" />
          </div>
          <div class="form-group">
            <label class="form-label">或粘贴 CSV / TSV / JSON / Markdown 表格文本</label>
            <textarea id="ds-paste" class="textarea" rows="5" placeholder="模块,负责人,工时\n后端API,张伟,12.5\n前端页面,王磊,10"></textarea>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;justify-content:space-between;margin-bottom:12px">
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              <button type="button" class="btn btn-sm" id="ds-sample-btn">填入示例数据</button>
              <button type="button" class="btn btn-sm" id="ds-vault-btn">从工作库导入表格</button>
            </div>
            <button type="button" class="btn btn-primary btn-sm" id="ds-import-btn">🚀 解析并载入</button>
          </div>

          <div id="ds-vault-box" class="hidden" style="border-top:1px solid var(--color-border);padding-top:10px;margin-top:8px">
            <div style="font-size:12px;font-weight:600;margin-bottom:6px">含 Markdown 表格的记录与知识文档：</div>
            <div style="display:flex;gap:8px;flex-wrap:wrap">
              <select id="ds-vault-select" class="select" style="flex:1;min-width:180px"></select>
              <button type="button" class="btn btn-sm btn-primary" id="ds-vault-load">载入此表</button>
            </div>
          </div>

          <div id="ds-filter-box" class="hidden" style="border-top:1px solid var(--color-border);padding-top:12px;margin-top:10px">
            <h3 class="card-title">2. 筛选、排序与透视配置</h3>
            <div id="ds-sheets" class="ds-sheets"></div>
            <div class="ds-form-grid-2">
              <div class="form-group">
                <label class="form-label">全表关键词过滤</label>
                <input id="ds-filter-kw" class="input" placeholder="输入关键词…" />
              </div>
              <div class="form-group">
                <label class="form-label">按列排序</label>
                <select id="ds-sort-col" class="select"><option value="">默认顺序</option></select>
              </div>
            </div>
            <div class="ds-form-grid-4">
              <div class="form-group">
                <label class="form-label">分组列 (Group)</label>
                <select id="ds-group-col" class="select"></select>
              </div>
              <div class="form-group">
                <label class="form-label">指标列 (Value)</label>
                <select id="ds-val-col" class="select"><option value="">仅计数</option></select>
              </div>
              <div class="form-group">
                <label class="form-label">聚合方式</label>
                <select id="ds-agg" class="select">
                  <option value="sum">求和 (sum)</option>
                  <option value="count">计数 (count)</option>
                  <option value="avg">均值 (avg)</option>
                  <option value="max">最大 (max)</option>
                  <option value="min">最小 (min)</option>
                </select>
              </div>
              <div class="form-group">
                <label class="form-label">图表类型</label>
                <select id="ds-chart-type" class="select">
                  <option value="bar">柱状图</option>
                  <option value="line">折线图</option>
                  <option value="pie">环形图</option>
                </select>
              </div>
            </div>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
              <label style="font-size:12px;display:flex;align-items:center;gap:5px"><input type="checkbox" id="ds-with-ai" /> AI 生成数据洞察结论</label>
              <button type="button" class="btn btn-primary btn-sm" id="ds-pivot-btn">📊 执行透视与绘图</button>
            </div>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>3. 列画像、预览、图表与归档</span>
            <span id="ds-status-badge" class="badge">等待导入</span>
          </h3>
          <div id="ds-profiles" class="ds-profiles"></div>
          <div id="ds-insight" style="font-size:13px;padding:8px 10px;border-radius:var(--radius-sm);background:var(--color-bg-secondary);margin-bottom:10px" class="hidden"></div>
          <div id="ds-chart-box" class="ds-chart-box hidden"></div>
          <div id="ds-pivot-table-wrap" class="ds-table-wrap hidden"></div>
          <div id="ds-preview-wrap" class="ds-table-wrap hidden"></div>

          <div id="ds-export-bar" class="hidden" style="display:flex;flex-wrap:wrap;gap:8px;justify-content:space-between;align-items:center">
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              <button type="button" class="btn btn-sm ds-exp-btn" data-fmt="xlsx">⬇️ XLSX</button>
              <button type="button" class="btn btn-sm ds-exp-btn" data-fmt="csv">⬇️ CSV</button>
              <button type="button" class="btn btn-sm ds-exp-btn" data-fmt="md">⬇️ Markdown</button>
              <button type="button" class="btn btn-sm ds-exp-btn" data-fmt="svg">⬇️ SVG 图表</button>
            </div>
            <div style="display:flex;gap:6px;align-items:center">
              <select id="ds-save-target" class="select" style="width:110px">
                <option value="knowledge">知识库</option>
                <option value="record">工作记录</option>
              </select>
              <button type="button" class="btn btn-primary btn-sm" id="ds-save-vault">💾 图表+表归档入库</button>
            </div>
          </div>
        </div>
      </div>

      <div class="card" style="margin-top:16px">
        <h3 class="card-title">
          <span>4. 已载入数据集历史</span>
          <button type="button" class="btn btn-sm btn-danger" id="ds-clear-history">🗑️ 清空历史</button>
        </h3>
        <div class="ds-history-toolbar">
          <input id="ds-hist-q" class="input" placeholder="按名称或文件名筛选数据集…" style="flex:1;min-width:180px" />
          <label style="font-size:12px;display:flex;align-items:center;gap:4px;cursor:pointer">
            <input type="checkbox" id="ds-hist-select-all" /> 全选
          </label>
          <button type="button" class="btn btn-sm btn-danger hidden" id="ds-hist-batch-del">🗑 批量删除 (<span id="ds-hist-sel-count">0</span>)</button>
        </div>
        <div id="ds-history-list" class="ds-history-list"><div style="font-size:13px;color:var(--color-text-muted)">加载中…</div></div>
      </div>
    `;

    const dropzone = container.querySelector("#ds-dropzone");
    const fileInput = container.querySelector("#ds-file-input");
    const fileLabel = container.querySelector("#ds-file-label");
    const titleEl = container.querySelector("#ds-title");
    const pasteEl = container.querySelector("#ds-paste");
    const filterBox = container.querySelector("#ds-filter-box");
    const sheetsEl = container.querySelector("#ds-sheets");
    const groupColEl = container.querySelector("#ds-group-col");
    const valColEl = container.querySelector("#ds-val-col");
    const sortColEl = container.querySelector("#ds-sort-col");
    const badgeEl = container.querySelector("#ds-status-badge");
    const profilesEl = container.querySelector("#ds-profiles");
    const insightEl = container.querySelector("#ds-insight");
    const chartBox = container.querySelector("#ds-chart-box");
    const pivotWrap = container.querySelector("#ds-pivot-table-wrap");
    const previewWrap = container.querySelector("#ds-preview-wrap");
    const exportBar = container.querySelector("#ds-export-bar");
    const targetEl = container.querySelector("#ds-save-target");
    const histListEl = container.querySelector("#ds-history-list");

    container.querySelector("#ds-settings-btn").onclick = () => { window.location.hash = "#/settings"; };

    dropzone.onclick = () => fileInput.click();
    dropzone.ondragover = (e) => {
      e.preventDefault();
      dropzone.classList.add("dragover");
    };
    dropzone.ondragleave = () => dropzone.classList.remove("dragover");
    dropzone.ondrop = (e) => {
      e.preventDefault();
      dropzone.classList.remove("dragover");
      const f = e.dataTransfer?.files?.[0];
      if (f) {
        selectedFile = f;
        fileLabel.textContent = `已选择文件：${f.name}`;
      }
    };
    fileInput.onchange = () => {
      const f = fileInput.files?.[0];
      if (f) {
        selectedFile = f;
        fileLabel.textContent = `已选择文件：${f.name}`;
      }
    };

    container.querySelector("#ds-sample-btn").onclick = () => {
      titleEl.value = "研发模块工时示例";
      pasteEl.value =
        "模块,负责人,工时,状态\n后端API,张伟,12.5,完成\n后端API,李敏,7.5,完成\n前端页面,王磊,10,进行中\n自动化测试,李敏,6,完成\n文档沉淀,陈晨,4,完成";
    };

    container.querySelector("#ds-vault-btn").onclick = async () => {
      const box = container.querySelector("#ds-vault-box");
      const sel = container.querySelector("#ds-vault-select");
      box.classList.remove("hidden");
      try {
        const res = await uiCtx.api.get("vault-sources");
        const items = res?.items || [];
        if (!items.length) {
          sel.innerHTML = `<option value="">未发现含 Markdown 表格的记录或文章</option>`;
          return;
        }
        sel.innerHTML = items
          .map(
            (it) =>
              `<option value="${esc(it.entity_type)}:${esc(it.id)}">[${it.entity_type === "knowledge" ? "知识" : "记录"}] ${esc(it.title)} (${it.table_count}张表)</option>`
          )
          .join("");
      } catch (err) {
        uiCtx.showToast(err.message || "扫描失败", "error");
      }
    };

    container.querySelector("#ds-vault-load").onclick = async () => {
      const val = container.querySelector("#ds-vault-select").value;
      if (!val || !val.includes(":")) return;
      const [etype, eid] = val.split(":");
      try {
        const res = await uiCtx.api.get(`vault-source/${encodeURIComponent(etype)}/${encodeURIComponent(eid)}`);
        const t = res?.tables?.[0];
        if (!t) return;
        const md = [
          "| " + t.headers.join(" | ") + " |",
          "| " + t.headers.map(() => "---").join(" | ") + " |",
          ...t.rows.map((r) => "| " + r.join(" | ") + " |"),
        ].join("\n");
        titleEl.value = res.title || "站内表格";
        pasteEl.value = md;
        selectedFile = null;
        uiCtx.showToast("已载入表格文本，点击「解析并载入」即可分析", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "载入失败", "error");
      }
    };

    function populateColumnControls(headers, columns) {
      const opts = headers.map((h) => `<option value="${esc(h)}">${esc(h)}</option>`).join("");
      groupColEl.innerHTML = opts;
      const numCol = columns.find((c) => c.inferred_type === "number")?.name || "";
      valColEl.innerHTML = `<option value="">仅计数</option>${opts}`;
      if (numCol) valColEl.value = numCol;
      sortColEl.innerHTML = `<option value="">默认顺序</option>${opts}`;
    }

    function renderTableHtml(headers, rows, caption) {
      return `
        <div style="font-size:12px;font-weight:600;padding:6px 8px;background:var(--color-bg-secondary);border-bottom:1px solid var(--color-border)">${esc(caption)}</div>
        <table class="ds-table">
          <thead><tr>${headers.map((h) => `<th>${esc(h)}</th>`).join("")}</tr></thead>
          <tbody>${rows.map((r) => `<tr>${headers.map((_, i) => `<td>${esc(r[i] ?? "")}</td>`).join("")}</tr>`).join("")}</tbody>
        </table>
      `;
    }

    function renderColumns(columns) {
      profilesEl.innerHTML = columns
        .map(
          (c) =>
            `<span class="ds-col-pill"><b>${esc(c.name)}</b> · ${esc(c.inferred_type)} · 缺失${c.missing}${
              c.sum !== undefined ? ` · Σ${c.sum}` : ""
            }</span>`
        )
        .join("");
    }

    function renderSheets(sheets) {
      sheetsEl.innerHTML = sheets
        .map(
          (s) =>
            `<button type="button" class="ds-sheet-btn ${s === activeSheet ? "active" : ""}" data-sheet="${esc(s)}">${esc(s)}</button>`
        )
        .join("");
      sheetsEl.querySelectorAll(".ds-sheet-btn").forEach((b) => {
        b.onclick = () => {
          activeSheet = b.dataset.sheet;
          renderSheets(sheets);
          runPivot(true);
        };
      });
    }

    async function runPivot(refreshCols = false) {
      if (!currentDataset) return;
      try {
        const res = await uiCtx.api.post("pivot", {
          job_id: currentDataset.job_id,
          sheet_name: activeSheet,
          filter_text: container.querySelector("#ds-filter-kw").value.trim(),
          sort_col: sortColEl.value,
          group_by: groupColEl.value,
          value_col: valColEl.value,
          agg: container.querySelector("#ds-agg").value,
          chart_type: container.querySelector("#ds-chart-type").value,
          with_insight: container.querySelector("#ds-with-ai").checked,
        });
        currentPivot = res;
        if (refreshCols) populateColumnControls(res.headers || [], res.columns || []);
        renderColumns(res.columns || []);
        badgeEl.textContent = `${res.sheet_name} · ${res.filtered_count} 行`;

        if (res.insight) {
          insightEl.classList.remove("hidden");
          insightEl.textContent = res.insight;
        }
        chartBox.classList.remove("hidden");
        chartBox.innerHTML = res.chart_svg || "";

        pivotWrap.classList.remove("hidden");
        pivotWrap.innerHTML = renderTableHtml(
          [groupColEl.value || res.headers?.[0] || "分组", "样本数", "聚合值"],
          (res.rows || []).map((r) => [r.group, r.count, r.value]),
          "透视汇总表"
        );

        previewWrap.classList.remove("hidden");
        previewWrap.innerHTML = renderTableHtml(
          res.headers || [],
          (res.preview_rows || []).slice(0, 60),
          `明细预览（展示前 ${Math.min(60, (res.preview_rows || []).length)} / ${res.filtered_count} 行）`
        );
        exportBar.classList.remove("hidden");
      } catch (err) {
        uiCtx.showToast(err.message || "透视分析失败", "error");
      }
    }

    async function loadDatasetView(dsItem) {
      currentDataset = dsItem;
      activeSheet = dsItem.active_sheet || dsItem.sheets?.[0] || "Sheet1";
      filterBox.classList.remove("hidden");
      renderSheets(dsItem.sheets || [activeSheet]);
      if (dsItem.headers && dsItem.columns) {
        populateColumnControls(dsItem.headers, dsItem.columns);
      }
      await runPivot(!dsItem.headers);
      renderHistoryList();
    }

    container.querySelector("#ds-import-btn").onclick = async () => {
      const raw = pasteEl.value.trim();
      if (!selectedFile && !raw) {
        uiCtx.showToast("请先选择表格文件或粘贴表格内容", "error");
        return;
      }
      const btn = container.querySelector("#ds-import-btn");
      btn.disabled = true;
      btn.textContent = "⏳ 解析中…";
      try {
        const fd = new FormData();
        if (selectedFile) fd.append("file", selectedFile);
        fd.append("raw_text", raw);
        fd.append("title", titleEl.value.trim());
        const res = await uiCtx.api.upload("import", fd);
        await loadHistory();
        await loadDatasetView(res);
        uiCtx.showToast(`已载入「${res.title}」(${res.row_count} 行)`, "success");
      } catch (err) {
        uiCtx.showToast(err.message || "导入失败", "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "🚀 解析并载入";
      }
    };

    container.querySelector("#ds-pivot-btn").onclick = () => runPivot(false);

    container.querySelectorAll(".ds-exp-btn").forEach((btn) => {
      btn.onclick = async () => {
        if (!currentDataset) return;
        const fmt = btn.dataset.fmt;
        try {
          const res = await uiCtx.api.post("export", {
            job_id: currentDataset.job_id,
            sheet_name: activeSheet,
            format: fmt,
            use_pivot: true,
            filter_text: container.querySelector("#ds-filter-kw").value.trim(),
            group_by: groupColEl.value,
            value_col: valColEl.value,
            agg: container.querySelector("#ds-agg").value,
            chart_type: container.querySelector("#ds-chart-type").value,
          });
          await downloadWithAuth(res.download_url, `${currentDataset.title || "data"}.${fmt}`);
        } catch (err) {
          uiCtx.showToast(err.message || "导出失败", "error");
        }
      };
    });

    container.querySelector("#ds-save-vault").onclick = async () => {
      if (!currentDataset) return;
      try {
        const res = await uiCtx.api.post("save-to-vault", {
          job_id: currentDataset.job_id,
          target: targetEl.value,
          title: `${currentDataset.title} - 透视报告`,
          sheet_name: activeSheet,
          group_by: groupColEl.value,
          value_col: valColEl.value,
          agg: container.querySelector("#ds-agg").value,
          chart_type: container.querySelector("#ds-chart-type").value,
          summary_note: currentPivot?.insight || "",
          attach_svg: true,
          tags: ["数据分析"],
        });
        uiCtx.showToast(`已归档至${res.entity_type === "knowledge" ? "知识库" : "工作记录"}`, "success");
        await uiCtx.refreshLookups?.();
      } catch (err) {
        uiCtx.showToast(err.message || "归档失败", "error");
      }
    };

    function resetRightPane() {
      currentDataset = null;
      currentPivot = null;
      filterBox.classList.add("hidden");
      profilesEl.innerHTML = "";
      insightEl.classList.add("hidden");
      chartBox.classList.add("hidden");
      pivotWrap.classList.add("hidden");
      previewWrap.classList.add("hidden");
      exportBar.classList.add("hidden");
      badgeEl.textContent = "等待导入";
    }

    const selectedHistoryIds = new Set();
    const histQEl = container.querySelector("#ds-hist-q");
    const histSelAllEl = container.querySelector("#ds-hist-select-all");
    const histBatchDelBtn = container.querySelector("#ds-hist-batch-del");
    const histSelCountEl = container.querySelector("#ds-hist-sel-count");

    function updateHistoryBatchBar() {
      const visibleIds = historyItems.map((it) => it.job_id);
      for (const id of Array.from(selectedHistoryIds)) {
        if (!visibleIds.includes(id)) selectedHistoryIds.delete(id);
      }
      const n = selectedHistoryIds.size;
      if (histSelCountEl) histSelCountEl.textContent = String(n);
      if (histBatchDelBtn) histBatchDelBtn.classList.toggle("hidden", n === 0);
      if (histSelAllEl) histSelAllEl.checked = visibleIds.length > 0 && visibleIds.every((id) => selectedHistoryIds.has(id));
    }

    function renderHistoryList() {
      updateHistoryBatchBar();
      if (!historyItems.length) {
        histListEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">暂无匹配的数据集历史</div>`;
        return;
      }
      histListEl.innerHTML = historyItems
        .map(
          (it) => `
            <div class="ds-history-item ${currentDataset && currentDataset.job_id === it.job_id ? "active" : ""}" data-id="${esc(it.job_id)}">
              <div style="display:flex;align-items:center;gap:8px;min-width:0;flex:1">
                <input type="checkbox" class="ds-hist-cb" data-id="${esc(it.job_id)}" ${selectedHistoryIds.has(it.job_id) ? "checked" : ""} />
                <div style="min-width:0;flex:1">
                  <div style="font-weight:600;font-size:13px;word-break:break-word">${esc(it.title)}</div>
                  <div style="font-size:12px;color:var(--color-text-muted)">${esc(it.filename)} · ${it.row_count} 行 · ${(it.sheets || []).length} Sheet</div>
                </div>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                <button type="button" class="btn btn-sm ds-edit-btn" data-id="${esc(it.job_id)}">✏️ 重命名</button>
                <button type="button" class="btn btn-sm btn-danger ds-del-btn" data-id="${esc(it.job_id)}">删除</button>
              </div>
            </div>
          `
        )
        .join("");
      histListEl.querySelectorAll(".ds-hist-cb").forEach((cb) => {
        cb.onclick = (e) => e.stopPropagation();
        cb.onchange = () => {
          if (cb.checked) selectedHistoryIds.add(cb.dataset.id);
          else selectedHistoryIds.delete(cb.dataset.id);
          updateHistoryBatchBar();
        };
      });
      histListEl.querySelectorAll(".ds-history-item").forEach((el) => {
        el.onclick = (e) => {
          if (e.target.closest(".ds-del-btn, .ds-edit-btn, .ds-hist-cb")) return;
          const found = historyItems.find((x) => x.job_id === el.dataset.id);
          if (found) loadDatasetView(found);
        };
      });
      histListEl.querySelectorAll(".ds-edit-btn").forEach((btn) => {
        btn.onclick = async (e) => {
          e.stopPropagation();
          const item = historyItems.find((x) => x.job_id === btn.dataset.id);
          if (!item) return;
          const nextTitle = window.prompt("输入新的数据集名称：", item.title || "");
          if (nextTitle === null) return;
          const trimmed = nextTitle.trim();
          if (!trimmed) {
            uiCtx.showToast("名称不能为空", "error");
            return;
          }
          try {
            await uiCtx.api.patch(`history/${encodeURIComponent(btn.dataset.id)}`, { title: trimmed });
            if (currentDataset && currentDataset.job_id === btn.dataset.id) currentDataset.title = trimmed;
            await loadHistory();
            uiCtx.showToast("已重命名数据集", "success");
          } catch (err) {
            uiCtx.showToast(err.message || "重命名失败", "error");
          }
        };
      });
      histListEl.querySelectorAll(".ds-del-btn").forEach((btn) => {
        btn.onclick = async (e) => {
          e.stopPropagation();
          const ok = await uiCtx.confirmDialog({
            title: "删除数据集",
            message: "确定删除该数据集分析记录及导出文件？",
            confirmText: "删除",
            dangerLevel: "medium",
          });
          if (!ok) return;
          try {
            await uiCtx.api.del(`history/${encodeURIComponent(btn.dataset.id)}`);
            selectedHistoryIds.delete(btn.dataset.id);
            if (currentDataset && currentDataset.job_id === btn.dataset.id) resetRightPane();
            await loadHistory();
            uiCtx.showToast("已删除数据集", "success");
          } catch (err) {
            uiCtx.showToast(err.message || "删除失败", "error");
          }
        };
      });
    }

    async function loadHistory() {
      try {
        const q = (histQEl?.value || "").trim();
        const res = await uiCtx.api.get(q ? `history?q=${encodeURIComponent(q)}` : "history");
        historyItems = res?.items || [];
        defaultTarget = res?.default_target || "knowledge";
        targetEl.value = defaultTarget;
        renderHistoryList();
      } catch (err) {
        histListEl.innerHTML = `<div style="color:var(--color-danger);font-size:13px">加载失败：${esc(err.message)}</div>`;
      }
    }

    if (histQEl) {
      let dsTimer = null;
      histQEl.oninput = () => {
        clearTimeout(dsTimer);
        dsTimer = setTimeout(() => loadHistory(), 220);
      };
    }
    if (histSelAllEl) {
      histSelAllEl.onchange = () => {
        if (histSelAllEl.checked) historyItems.forEach((it) => selectedHistoryIds.add(it.job_id));
        else selectedHistoryIds.clear();
        renderHistoryList();
      };
    }
    if (histBatchDelBtn) {
      histBatchDelBtn.onclick = async () => {
        const ids = Array.from(selectedHistoryIds);
        if (!ids.length) return;
        const ok = await uiCtx.confirmDialog({
          title: "批量删除数据集",
          message: `确定删除选中的 ${ids.length} 份数据集历史记录？`,
          confirmText: "删除",
          dangerLevel: "medium",
        });
        if (!ok) return;
        try {
          await uiCtx.api.post("history/batch", { action: "delete", job_ids: ids });
          if (currentDataset && selectedHistoryIds.has(currentDataset.job_id)) resetRightPane();
          selectedHistoryIds.clear();
          await loadHistory();
          uiCtx.showToast(`已删除 ${ids.length} 份数据集`, "success");
        } catch (err) {
          uiCtx.showToast(err.message || "批量删除失败", "error");
        }
      };
    }

    container.querySelector("#ds-clear-history").onclick = async () => {
      const ok = await uiCtx.confirmDialog({
        title: "清空数据集历史",
        message: "确定清空全部已载入的数据集历史与导出文件？",
        confirmText: "清空",
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        await uiCtx.api.del("history");
        selectedHistoryIds.clear();
        resetRightPane();
        await loadHistory();
        uiCtx.showToast("已清空数据集历史", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "清空失败", "error");
      }
    };

    await loadHistory();

    try {
      const rawHandoff = sessionStorage.getItem("worklog_data_handoff");
      if (rawHandoff) {
        sessionStorage.removeItem("worklog_data_handoff");
        const hd = JSON.parse(rawHandoff);
        if (hd?.title) titleEl.value = String(hd.title).slice(0, 100);
        if (hd?.content) pasteEl.value = String(hd.content);
        uiCtx.showToast("已带入工作库表格/数据文本，点击「🚀 解析并载入」即可分析", "info");
      }
    } catch (_) {}
  }

  async function renderWidget(bodyEl) {
    bodyEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">加载中…</div>`;
    try {
      const res = await uiCtx.api.get("history");
      const items = (res?.items || []).slice(0, 3);
      bodyEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
          <span class="badge">数据集 ${Number(res?.total || 0)} 份</span>
          <a href="#/data-studio" class="btn btn-sm btn-primary">打开透视工坊</a>
        </div>
        ${
          items.length
            ? items
                .map((it) => `<div style="font-size:12px;padding:4px 0;border-bottom:1px dashed var(--color-border)">📊 ${esc(it.title)} (${it.row_count}行)</div>`)
                .join("")
            : `<div style="font-size:12px;color:var(--color-text-muted)">支持 Excel/CSV/Markdown 表格透视与图表生成</div>`
        }
      `;
    } catch (err) {
      bodyEl.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
    }
  }

  uiCtx.registerRoute("data-studio", {
    label: "表格透视",
    icon: "📊",
    render: renderPage,
  });

  uiCtx.registerDashboardWidget({
    id: "data-studio-widget",
    title: "📊 表格与数据透视工坊",
    defaultHidden: true,
    render: renderWidget,
  });

  const handoffToDataStudio = (entity, fallbackTitle) => {
    const title = (entity?.title || fallbackTitle || "工作库数据表").slice(0, 80);
    const content = (entity?.content || "").trim();
    try {
      sessionStorage.setItem(
        "worklog_data_handoff",
        JSON.stringify({ title, content })
      );
    } catch (_) {}
    window.location.hash = "#/data-studio";
  };

  uiCtx.registerEntityAction("record", {
    id: "to-data-studio",
    label: "📊 提取表格分析",
    title: "将当前工作记录中的表格/文本带入数据透视工坊分析",
    onClick: (rec) => handoffToDataStudio(rec, `记录数据 (${rec?.record_date || ""})`),
  });
  uiCtx.registerEntityAction("knowledge", {
    id: "to-data-studio",
    label: "📊 提取表格分析",
    title: "将当前知识文档中的表格/文本带入数据透视工坊分析",
    onClick: (art) => handoffToDataStudio(art, "知识文档数据"),
  });
}
