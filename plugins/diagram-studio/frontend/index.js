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
    a.download = filename || "diagram.png";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objUrl), 5000);
  }

  async function fetchAuthJson(url) {
    const token = localStorage.getItem("worklog_access_token") || "";
    const resp = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
    if (!resp.ok) throw new Error(`读取失败 (${resp.status})`);
    return resp.json();
  }

  async function fetchAuthText(url) {
    const token = localStorage.getItem("worklog_access_token") || "";
    const resp = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
    if (!resp.ok) throw new Error(`读取失败 (${resp.status})`);
    return resp.text();
  }

  async function renderPage(container) {
    let activeTab = "code";
    let templates = [];
    let currentResult = null;
    let historyItems = [];
    let defaultTheme = "slate";
    let defaultTarget = "knowledge";

    // Whiteboard state
    const WB_W = 900;
    const WB_H = 500;
    let wbTool = "rect";
    let wbStroke = "#2563eb";
    let wbFill = "#eff6ff";
    let wbElements = [
      { id: "init-1", type: "rect", x: 90, y: 180, w: 160, h: 64, text: "业务入口", stroke: "#2563eb", fill: "#eff6ff" },
      { id: "init-2", type: "diamond", x: 350, y: 174, w: 150, h: 76, text: "核心处理", stroke: "#7c3aed", fill: "#f5f3ff" },
      { id: "init-3", type: "arrow", x1: 250, y1: 212, x2: 350, y2: 212, stroke: "#334155" },
    ];
    let wbUndoStack = [];
    let wbRedoStack = [];
    let wbSelectedId = null;
    let wbDrawing = false;
    let wbDragMode = "";
    let wbStartX = 0;
    let wbStartY = 0;
    let wbTempEl = null;

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🧩 图表与架构白板</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">离线结构图编译 (Flowchart / Sequence / ER / Mindmap) · AI 辅助生图 · 原生交互白板与 PNG/SVG 归档</div>
        </div>
        <button type="button" class="btn btn-sm" id="dg-settings-btn">⚙️ 插件参数</button>
      </div>

      <div class="dg-tabs" id="dg-tabs">
        <button type="button" class="dg-tab active" data-tab="code">📐 结构图源码与 AI 生成</button>
        <button type="button" class="dg-tab" data-tab="whiteboard">🎨 自由架构白板画布</button>
      </div>

      <div id="dg-pane-code" class="dg-code-grid">
        <div class="card">
          <h3 class="card-title">1. 编辑源码或 AI 描述生图</h3>
          <div class="dg-title-row">
            <div class="form-group">
              <label class="form-label">图表标题</label>
              <input id="dg-title" class="input" value="系统架构流程图" />
            </div>
            <div class="form-group">
              <label class="form-label">配色主题</label>
              <select id="dg-theme" class="select">
                <option value="slate">Slate 简洁白</option>
                <option value="blueprint">Blueprint 深蓝图</option>
                <option value="warm">Warm 暖砂纸</option>
              </select>
            </div>
          </div>
          <div class="form-group">
            <label class="form-label">预置模板快选</label>
            <div id="dg-tpl-btns" style="display:flex;flex-wrap:wrap;gap:6px"></div>
          </div>
          <div class="form-group">
            <label class="form-label">AI / 需求描述生图（支持从站内文档提取）</label>
            <div class="dg-ai-row">
              <select id="dg-ai-type" class="select" style="width:120px">
                <option value="flowchart">流程图</option>
                <option value="sequence">时序图</option>
                <option value="er">ER/类图</option>
                <option value="mindmap">思维导图</option>
              </select>
              <input id="dg-ai-prompt" class="input" placeholder="输入流程/架构描述，例如：用户登录后查询知识库并返回RAG结果" style="flex:1;min-width:160px" />
              <button type="button" class="btn btn-sm" id="dg-ai-btn">✨ 生成</button>
            </div>
            <div class="dg-vault-row">
              <select id="dg-vault-select" class="select" style="flex:1;min-width:160px"><option value="">可选：从记录/知识库导入描述…</option></select>
              <button type="button" class="btn btn-sm" id="dg-vault-load">载入文本</button>
            </div>
          </div>
          <div class="form-group">
            <label class="form-label">图表源码 (Mermaid 风格语法)</label>
            <textarea id="dg-code" class="textarea" rows="10" style="font-family:monospace;font-size:12px"></textarea>
          </div>
          <div style="display:flex;justify-content:flex-end">
            <button type="button" class="btn btn-primary" id="dg-render-btn">🎨 编译并渲染图表</button>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>2. 实时渲染预览与归档</span>
            <span id="dg-code-badge" class="badge">准备就绪</span>
          </h3>
          <div id="dg-svg-preview" class="dg-svg-preview">
            <div style="font-size:13px;color:var(--color-text-muted)">点击左侧「编译并渲染图表」即可在此预览 SVG</div>
          </div>
          <div id="dg-export-bar" class="hidden" style="display:flex;flex-wrap:wrap;gap:8px;justify-content:space-between;align-items:center">
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              <button type="button" class="btn btn-sm" id="dg-dl-svg">⬇️ 下载 SVG</button>
              <button type="button" class="btn btn-sm" id="dg-dl-png">⬇️ 下载 PNG</button>
              <button type="button" class="btn btn-sm" id="dg-copy-mmd">📋 复制源码</button>
            </div>
            <div style="display:flex;gap:6px;align-items:center">
              <select id="dg-save-target" class="select" style="width:110px">
                <option value="knowledge">知识库</option>
                <option value="record">工作记录</option>
              </select>
              <button type="button" class="btn btn-primary btn-sm" id="dg-save-vault">💾 存入工作库</button>
            </div>
          </div>
        </div>
      </div>

      <div id="dg-pane-whiteboard" class="hidden">
        <div class="card">
          <h3 class="card-title">
            <span>自由架构白板画布</span>
            <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
              <input id="dg-wb-title" class="input" value="自由架构白板草图" style="width:220px;max-width:100%" />
              <button type="button" class="btn btn-primary btn-sm" id="dg-wb-save">💾 保存白板并生成 PNG/SVG</button>
            </div>
          </h3>
          <div class="dg-wb-toolbar" id="dg-wb-toolbar">
            <button type="button" class="btn btn-sm dg-tool-btn" data-tool="select">✋ 拖拽移动</button>
            <button type="button" class="btn btn-sm dg-tool-btn active" data-tool="rect">▭ 矩形</button>
            <button type="button" class="btn btn-sm dg-tool-btn" data-tool="round">▢ 圆角框</button>
            <button type="button" class="btn btn-sm dg-tool-btn" data-tool="diamond">◇ 菱形</button>
            <button type="button" class="btn btn-sm dg-tool-btn" data-tool="circle">◯ 圆形</button>
            <button type="button" class="btn btn-sm dg-tool-btn" data-tool="note">🗒️ 便签</button>
            <button type="button" class="btn btn-sm dg-tool-btn" data-tool="arrow">➔ 箭头</button>
            <button type="button" class="btn btn-sm dg-tool-btn" data-tool="pen">✏️ 画笔</button>
            <label style="font-size:12px;margin-left:6px">描边 <input type="color" id="dg-wb-stroke" value="#2563eb" /></label>
            <label style="font-size:12px">填充 <input type="color" id="dg-wb-fill" value="#eff6ff" /></label>
            <input id="dg-wb-node-text" class="input" placeholder="选中图元文字…" style="width:140px;height:30px;font-size:12px" />
            <button type="button" class="btn btn-sm" id="dg-wb-apply-text">改字</button>
            <button type="button" class="btn btn-sm" id="dg-wb-undo">↩ 撤销</button>
            <button type="button" class="btn btn-sm" id="dg-wb-redo">↪ 重做</button>
            <button type="button" class="btn btn-sm" id="dg-wb-clear">🗑️ 清空</button>
          </div>
          <div class="dg-canvas-wrap">
            <canvas id="dg-wb-canvas" width="${WB_W}" height="${WB_H}"></canvas>
          </div>
          <div id="dg-wb-actions" class="hidden" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
            <div style="display:flex;gap:6px">
              <button type="button" class="btn btn-sm" id="dg-wb-dl-png">⬇️ 下载白板 PNG</button>
              <button type="button" class="btn btn-sm" id="dg-wb-dl-svg">⬇️ 下载白板 SVG</button>
            </div>
            <button type="button" class="btn btn-primary btn-sm" id="dg-wb-to-vault">💾 将白板图存入工作库</button>
          </div>
        </div>
      </div>

      <div class="card" style="margin-top:16px">
        <h3 class="card-title">
          <span>3. 图表与白板历史图稿</span>
          <button type="button" class="btn btn-sm btn-danger" id="dg-clear-history">🗑️ 清空历史</button>
        </h3>
        <div class="dg-history-toolbar">
          <input id="dg-hist-q" class="input" placeholder="搜索标题或图型…" style="flex:1;min-width:160px" />
          <select id="dg-hist-mode" class="select" style="width:130px">
            <option value="">全部来源</option>
            <option value="code">代码生图</option>
            <option value="whiteboard">自由白板</option>
          </select>
          <label style="font-size:12px;display:flex;align-items:center;gap:4px;cursor:pointer">
            <input type="checkbox" id="dg-hist-select-all" /> 全选
          </label>
          <button type="button" class="btn btn-sm btn-danger hidden" id="dg-hist-batch-del">🗑 批量删除 (<span id="dg-hist-sel-count">0</span>)</button>
        </div>
        <div id="dg-history-list" class="dg-history-list"><div style="font-size:13px;color:var(--color-text-muted)">加载中…</div></div>
      </div>
    `;

    const tabsEl = container.querySelector("#dg-tabs");
    const paneCode = container.querySelector("#dg-pane-code");
    const paneWb = container.querySelector("#dg-pane-whiteboard");
    const titleEl = container.querySelector("#dg-title");
    const themeEl = container.querySelector("#dg-theme");
    const codeEl = container.querySelector("#dg-code");
    const svgPrevEl = container.querySelector("#dg-svg-preview");
    const codeBadge = container.querySelector("#dg-code-badge");
    const exportBar = container.querySelector("#dg-export-bar");
    const targetEl = container.querySelector("#dg-save-target");
    const histListEl = container.querySelector("#dg-history-list");

    const canvas = container.querySelector("#dg-wb-canvas");
    const ctx2d = canvas.getContext("2d");
    const wbTextInp = container.querySelector("#dg-wb-node-text");
    const wbActions = container.querySelector("#dg-wb-actions");

    container.querySelector("#dg-settings-btn").onclick = () => { window.location.hash = "#/settings"; };

    tabsEl.querySelectorAll(".dg-tab").forEach((btn) => {
      btn.onclick = () => {
        activeTab = btn.dataset.tab;
        tabsEl.querySelectorAll(".dg-tab").forEach((b) => b.classList.toggle("active", b === btn));
        paneCode.classList.toggle("hidden", activeTab !== "code");
        paneWb.classList.toggle("hidden", activeTab !== "whiteboard");
        if (activeTab === "whiteboard") drawCanvas();
      };
    });

    function drawCanvas() {
      ctx2d.clearRect(0, 0, WB_W, WB_H);
      ctx2d.fillStyle = "#ffffff";
      ctx2d.fillRect(0, 0, WB_W, WB_H);

      // Subtle grid
      ctx2d.strokeStyle = "#f1f5f9";
      ctx2d.lineWidth = 1;
      for (let gx = 20; gx < WB_W; gx += 20) {
        ctx2d.beginPath();
        ctx2d.moveTo(gx, 0);
        ctx2d.lineTo(gx, WB_H);
        ctx2d.stroke();
      }
      for (let gy = 20; gy < WB_H; gy += 20) {
        ctx2d.beginPath();
        ctx2d.moveTo(0, gy);
        ctx2d.lineTo(WB_W, gy);
        ctx2d.stroke();
      }

      const list = wbTempEl ? [...wbElements, wbTempEl] : wbElements;
      for (const el of list) {
        ctx2d.save();
        ctx2d.strokeStyle = el.stroke || "#334155";
        ctx2d.fillStyle = el.fill || "#eff6ff";
        ctx2d.lineWidth = el.id === wbSelectedId ? 3 : 2;
        if (el.type === "rect" || el.type === "round" || el.type === "note") {
          const fill = el.type === "note" && !el.fill ? "#fef3c7" : el.fill || "#f8fafc";
          ctx2d.fillStyle = fill;
          ctx2d.beginPath();
          if (el.type === "round" && ctx2d.roundRect) {
            ctx2d.roundRect(el.x, el.y, el.w, el.h, 12);
          } else {
            ctx2d.rect(el.x, el.y, el.w, el.h);
          }
          ctx2d.fill();
          ctx2d.stroke();
          if (el.text) {
            ctx2d.fillStyle = "#0f172a";
            ctx2d.font = "600 13px sans-serif";
            ctx2d.textAlign = "center";
            ctx2d.textBaseline = "middle";
            ctx2d.fillText(el.text, el.x + el.w / 2, el.y + el.h / 2, el.w - 10);
          }
        } else if (el.type === "diamond") {
          const cx = el.x + el.w / 2;
          const cy = el.y + el.h / 2;
          ctx2d.beginPath();
          ctx2d.moveTo(cx, el.y);
          ctx2d.lineTo(el.x + el.w, cy);
          ctx2d.lineTo(cx, el.y + el.h);
          ctx2d.lineTo(el.x, cy);
          ctx2d.closePath();
          ctx2d.fill();
          ctx2d.stroke();
          if (el.text) {
            ctx2d.fillStyle = "#0f172a";
            ctx2d.font = "600 13px sans-serif";
            ctx2d.textAlign = "center";
            ctx2d.textBaseline = "middle";
            ctx2d.fillText(el.text, cx, cy, el.w - 20);
          }
        } else if (el.type === "circle") {
          const cx = el.x + el.w / 2;
          const cy = el.y + el.h / 2;
          ctx2d.beginPath();
          ctx2d.ellipse(cx, cy, Math.abs(el.w / 2), Math.abs(el.h / 2), 0, 0, Math.PI * 2);
          ctx2d.fill();
          ctx2d.stroke();
          if (el.text) {
            ctx2d.fillStyle = "#0f172a";
            ctx2d.font = "600 13px sans-serif";
            ctx2d.textAlign = "center";
            ctx2d.textBaseline = "middle";
            ctx2d.fillText(el.text, cx, cy, el.w - 10);
          }
        } else if (el.type === "arrow") {
          ctx2d.beginPath();
          ctx2d.moveTo(el.x1, el.y1);
          ctx2d.lineTo(el.x2, el.y2);
          ctx2d.stroke();
          const ang = Math.atan2(el.y2 - el.y1, el.x2 - el.x1);
          const head = 11;
          ctx2d.beginPath();
          ctx2d.moveTo(el.x2, el.y2);
          ctx2d.lineTo(el.x2 - head * Math.cos(ang - Math.PI / 6), el.y2 - head * Math.sin(ang - Math.PI / 6));
          ctx2d.lineTo(el.x2 - head * Math.cos(ang + Math.PI / 6), el.y2 - head * Math.sin(ang + Math.PI / 6));
          ctx2d.closePath();
          ctx2d.fillStyle = el.stroke || "#334155";
          ctx2d.fill();
        } else if (el.type === "pen" && Array.isArray(el.points) && el.points.length) {
          ctx2d.beginPath();
          ctx2d.moveTo(el.points[0][0], el.points[0][1]);
          for (let i = 1; i < el.points.length; i += 1) {
            ctx2d.lineTo(el.points[i][0], el.points[i][1]);
          }
          ctx2d.stroke();
        }
        ctx2d.restore();
      }
    }

    function pushUndo() {
      wbUndoStack.push(JSON.parse(JSON.stringify(wbElements)));
      if (wbUndoStack.length > 30) wbUndoStack.shift();
      wbRedoStack = [];
    }

    function hitElement(px, py) {
      for (let i = wbElements.length - 1; i >= 0; i -= 1) {
        const el = wbElements[i];
        if (el.w !== undefined && el.h !== undefined) {
          if (px >= el.x && px <= el.x + el.w && py >= el.y && py <= el.y + el.h) return el;
        }
      }
      return null;
    }

    function canvasXY(ev) {
      const rect = canvas.getBoundingClientRect();
      return [
        Math.round(((ev.clientX - rect.left) / rect.width) * WB_W),
        Math.round(((ev.clientY - rect.top) / rect.height) * WB_H),
      ];
    }

    canvas.onpointerdown = (ev) => {
      const [px, py] = canvasXY(ev);
      wbStartX = px;
      wbStartY = py;
      wbDrawing = true;
      if (wbTool === "select") {
        const hit = hitElement(px, py);
        wbSelectedId = hit ? hit.id : null;
        wbTextInp.value = hit?.text || "";
        wbDragMode = hit ? "move" : "";
        if (hit) pushUndo();
        drawCanvas();
        return;
      }
      pushUndo();
      wbStroke = container.querySelector("#dg-wb-stroke").value;
      wbFill = container.querySelector("#dg-wb-fill").value;
      const nid = `el-${Date.now()}`;
      if (wbTool === "pen") {
        wbTempEl = { id: nid, type: "pen", points: [[px, py]], stroke: wbStroke };
      } else if (wbTool === "arrow") {
        wbTempEl = { id: nid, type: "arrow", x1: px, y1: py, x2: px, y2: py, stroke: wbStroke };
      } else {
        wbTempEl = {
          id: nid,
          type: wbTool,
          x: px,
          y: py,
          w: 120,
          h: 60,
          text: wbTool === "note" ? "待定便签" : "节点",
          stroke: wbStroke,
          fill: wbTool === "note" ? "#fef3c7" : wbFill,
        };
      }
      drawCanvas();
    };

    canvas.onpointermove = (ev) => {
      if (!wbDrawing) return;
      const [px, py] = canvasXY(ev);
      if (wbTool === "select" && wbDragMode === "move" && wbSelectedId) {
        const el = wbElements.find((e) => e.id === wbSelectedId);
        if (el) {
          el.x += px - wbStartX;
          el.y += py - wbStartY;
          wbStartX = px;
          wbStartY = py;
          drawCanvas();
        }
        return;
      }
      if (!wbTempEl) return;
      if (wbTempEl.type === "pen") {
        wbTempEl.points.push([px, py]);
      } else if (wbTempEl.type === "arrow") {
        wbTempEl.x2 = px;
        wbTempEl.y2 = py;
      } else {
        const dx = px - wbStartX;
        const dy = py - wbStartY;
        if (Math.abs(dx) > 12 || Math.abs(dy) > 12) {
          wbTempEl.x = dx >= 0 ? wbStartX : px;
          wbTempEl.y = dy >= 0 ? wbStartY : py;
          wbTempEl.w = Math.max(40, Math.abs(dx));
          wbTempEl.h = Math.max(32, Math.abs(dy));
        }
      }
      drawCanvas();
    };

    canvas.onpointerup = () => {
      if (!wbDrawing) return;
      wbDrawing = false;
      wbDragMode = "";
      if (wbTempEl) {
        wbElements.push(wbTempEl);
        wbSelectedId = wbTempEl.id;
        wbTextInp.value = wbTempEl.text || "";
        wbTempEl = null;
        drawCanvas();
      }
    };

    container.querySelectorAll(".dg-tool-btn").forEach((btn) => {
      btn.onclick = () => {
        wbTool = btn.dataset.tool;
        container.querySelectorAll(".dg-tool-btn").forEach((b) => b.classList.toggle("active", b === btn));
      };
    });

    container.querySelector("#dg-wb-apply-text").onclick = () => {
      if (!wbSelectedId) {
        uiCtx.showToast("请先用「拖拽移动」工具点击选中一个节点", "error");
        return;
      }
      const el = wbElements.find((e) => e.id === wbSelectedId);
      if (el) {
        pushUndo();
        el.text = wbTextInp.value;
        drawCanvas();
      }
    };

    container.querySelector("#dg-wb-undo").onclick = () => {
      if (!wbUndoStack.length) return;
      wbRedoStack.push(JSON.parse(JSON.stringify(wbElements)));
      wbElements = wbUndoStack.pop();
      drawCanvas();
    };

    container.querySelector("#dg-wb-redo").onclick = () => {
      if (!wbRedoStack.length) return;
      wbUndoStack.push(JSON.parse(JSON.stringify(wbElements)));
      wbElements = wbRedoStack.pop();
      drawCanvas();
    };

    container.querySelector("#dg-wb-clear").onclick = async () => {
      if (wbElements.length) {
        const ok = await uiCtx.confirmDialog({
          title: "清空画布",
          message: "确定清空当前白板画布上的所有图元？（可通过撤销恢复）",
          confirmText: "清空",
          dangerLevel: "low",
        });
        if (!ok) return;
      }
      pushUndo();
      wbElements = [];
      wbSelectedId = null;
      drawCanvas();
    };

    async function renderCodeDiagram() {
      const code = codeEl.value.trim();
      if (!code) {
        uiCtx.showToast("图表源码不能为空", "error");
        return;
      }
      try {
        const res = await uiCtx.api.post("render", {
          title: titleEl.value.trim() || "架构图表",
          code,
          theme: themeEl.value,
        });
        currentResult = res;
        svgPrevEl.innerHTML = res.svg || "";
        codeBadge.textContent = `${res.diagram_type} · 已渲染`;
        exportBar.classList.remove("hidden");
        await loadHistory();
        uiCtx.showToast("图表渲染成功", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "渲染失败", "error");
      }
    }

    container.querySelector("#dg-render-btn").onclick = renderCodeDiagram;

    container.querySelector("#dg-ai-btn").onclick = async () => {
      const prompt = container.querySelector("#dg-ai-prompt").value.trim();
      if (!prompt) {
        uiCtx.showToast("请先输入或导入需求描述", "error");
        return;
      }
      const btn = container.querySelector("#dg-ai-btn");
      btn.disabled = true;
      btn.textContent = "⏳…";
      try {
        const res = await uiCtx.api.post("ai-generate", {
          prompt,
          diagram_type: container.querySelector("#dg-ai-type").value,
          theme: themeEl.value,
        });
        codeEl.value = res.code || "";
        svgPrevEl.innerHTML = res.svg || "";
        codeBadge.textContent = res.used_ai ? "AI 生成草稿" : "离线模板生成";
        uiCtx.showToast(res.used_ai ? "AI 图表已生成，可点击渲染保存" : "未配置 LLM，已按类型填入参考模板", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "生成失败", "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "✨ 生成";
      }
    };

    container.querySelector("#dg-vault-load").onclick = async () => {
      const val = container.querySelector("#dg-vault-select").value;
      if (!val || !val.includes(":")) return;
      const [etype, eid] = val.split(":");
      try {
        const res = await uiCtx.api.get(`vault-source/${encodeURIComponent(etype)}/${encodeURIComponent(eid)}`);
        container.querySelector("#dg-ai-prompt").value = `${res.title}: ${(res.content || "").slice(0, 600)}`;
        if (!titleEl.value.trim()) titleEl.value = res.title || "文档衍生架构图";
        uiCtx.showToast("已载入文档摘要到描述框", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "读取失败", "error");
      }
    };

    container.querySelector("#dg-dl-svg").onclick = async () => {
      if (!currentResult?.svg_url) return;
      try {
        await downloadWithAuth(currentResult.svg_url, `${currentResult.title || "diagram"}.svg`);
      } catch (err) {
        uiCtx.showToast(err.message || "下载 SVG 失败", "error");
      }
    };

    container.querySelector("#dg-dl-png").onclick = async () => {
      if (!currentResult?.png_url) return;
      try {
        await downloadWithAuth(currentResult.png_url, `${currentResult.title || "diagram"}.png`);
      } catch (err) {
        uiCtx.showToast(err.message || "下载 PNG 失败", "error");
      }
    };

    container.querySelector("#dg-copy-mmd").onclick = async () => {
      try {
        await navigator.clipboard.writeText(codeEl.value);
        uiCtx.showToast("已复制图表源码", "success");
      } catch (_) {
        uiCtx.showToast("复制失败", "error");
      }
    };

    async function saveDiagramToVault(jobId, titleVal, targetVal) {
      if (!jobId) return;
      try {
        const res = await uiCtx.api.post("save-to-vault", {
          job_id: jobId,
          target: targetVal,
          title: titleVal || "架构图稿",
          attach_format: "png",
          tags: ["架构图表"],
        });
        uiCtx.showToast(`已成功存入${res.entity_type === "knowledge" ? "知识库" : "工作记录"}`, "success");
        await uiCtx.refreshLookups?.();
      } catch (err) {
        uiCtx.showToast(err.message || "归档失败", "error");
      }
    }

    container.querySelector("#dg-save-vault").onclick = () =>
      saveDiagramToVault(currentResult?.job_id, titleEl.value.trim(), targetEl.value);

    container.querySelector("#dg-wb-save").onclick = async () => {
      try {
        const res = await uiCtx.api.post("save-whiteboard", {
          title: container.querySelector("#dg-wb-title").value.trim() || "自由白板草图",
          whiteboard: { width: WB_W, height: WB_H, background: "#ffffff", elements: wbElements },
        });
        currentResult = res;
        wbActions.classList.remove("hidden");
        await loadHistory();
        uiCtx.showToast("白板已保存并生成 SVG / PNG", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "保存白板失败", "error");
      }
    };

    container.querySelector("#dg-wb-dl-png").onclick = async () => {
      if (!currentResult?.png_url) return;
      try {
        await downloadWithAuth(currentResult.png_url, "whiteboard.png");
      } catch (err) {
        uiCtx.showToast(err.message || "下载白板 PNG 失败", "error");
      }
    };
    container.querySelector("#dg-wb-dl-svg").onclick = async () => {
      if (!currentResult?.svg_url) return;
      try {
        await downloadWithAuth(currentResult.svg_url, "whiteboard.svg");
      } catch (err) {
        uiCtx.showToast(err.message || "下载白板 SVG 失败", "error");
      }
    };
    container.querySelector("#dg-wb-to-vault").onclick = () =>
      saveDiagramToVault(
        currentResult?.job_id,
        container.querySelector("#dg-wb-title").value.trim() || "架构白板",
        defaultTarget
      );

    const selectedHistoryIds = new Set();
    const histQEl = container.querySelector("#dg-hist-q");
    const histModeEl = container.querySelector("#dg-hist-mode");
    const histSelAllEl = container.querySelector("#dg-hist-select-all");
    const histBatchDelBtn = container.querySelector("#dg-hist-batch-del");
    const histSelCountEl = container.querySelector("#dg-hist-sel-count");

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
        histListEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">暂无匹配的图稿历史</div>`;
        return;
      }
      histListEl.innerHTML = historyItems
        .map(
          (it) => `
            <div class="dg-history-item ${currentResult && currentResult.job_id === it.job_id ? "active" : ""}" data-id="${esc(it.job_id)}">
              <div style="display:flex;align-items:center;gap:8px;min-width:0;flex:1">
                <input type="checkbox" class="dg-hist-cb" data-id="${esc(it.job_id)}" ${selectedHistoryIds.has(it.job_id) ? "checked" : ""} />
                <div style="min-width:0;flex:1">
                  <div style="font-weight:600;font-size:13px;word-break:break-word">${esc(it.title)}</div>
                  <div style="font-size:12px;color:var(--color-text-muted)">${esc(it.diagram_type)} · ${esc(it.created_at || "")}</div>
                </div>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                <button type="button" class="btn btn-sm dg-edit-btn" data-id="${esc(it.job_id)}">✏️ 重命名</button>
                <button type="button" class="btn btn-sm btn-danger dg-del-btn" data-id="${esc(it.job_id)}">删除</button>
              </div>
            </div>
          `
        )
        .join("");

      histListEl.querySelectorAll(".dg-hist-cb").forEach((cb) => {
        cb.onclick = (e) => e.stopPropagation();
        cb.onchange = () => {
          if (cb.checked) selectedHistoryIds.add(cb.dataset.id);
          else selectedHistoryIds.delete(cb.dataset.id);
          updateHistoryBatchBar();
        };
      });

      histListEl.querySelectorAll(".dg-history-item").forEach((el) => {
        el.onclick = async (e) => {
          if (e.target.closest(".dg-del-btn, .dg-edit-btn, .dg-hist-cb")) return;
          const found = historyItems.find((x) => x.job_id === el.dataset.id);
          if (!found) return;
          currentResult = found;
          if (found.mode === "whiteboard" && found.json_url) {
            try {
              const wbData = await fetchAuthJson(found.json_url);
              if (Array.isArray(wbData?.elements)) wbElements = wbData.elements;
              container.querySelector("#dg-wb-title").value = found.title || "白板草图";
              tabsEl.querySelector('[data-tab="whiteboard"]').click();
              wbActions.classList.remove("hidden");
              drawCanvas();
            } catch (err) {
              uiCtx.showToast(err.message || "加载白板数据失败", "error");
            }
          } else {
            titleEl.value = found.title || "";
            codeEl.value = found.code || "";
            if (found.svg_url) {
              try {
                svgPrevEl.innerHTML = await fetchAuthText(found.svg_url);
                exportBar.classList.remove("hidden");
              } catch (err) {
                uiCtx.showToast(err.message || "加载图稿预览失败", "error");
              }
            }
            tabsEl.querySelector('[data-tab="code"]').click();
          }
          renderHistoryList();
        };
      });

      histListEl.querySelectorAll(".dg-edit-btn").forEach((btn) => {
        btn.onclick = async (e) => {
          e.stopPropagation();
          const item = historyItems.find((x) => x.job_id === btn.dataset.id);
          if (!item) return;
          const nextTitle = window.prompt("输入新的图稿名称：", item.title || "");
          if (nextTitle === null) return;
          const trimmed = nextTitle.trim();
          if (!trimmed) {
            uiCtx.showToast("名称不能为空", "error");
            return;
          }
          try {
            await uiCtx.api.patch(`history/${encodeURIComponent(btn.dataset.id)}`, { title: trimmed });
            if (currentResult && currentResult.job_id === btn.dataset.id) currentResult.title = trimmed;
            await loadHistory();
            uiCtx.showToast("已重命名图稿", "success");
          } catch (err) {
            uiCtx.showToast(err.message || "重命名失败", "error");
          }
        };
      });

      histListEl.querySelectorAll(".dg-del-btn").forEach((btn) => {
        btn.onclick = async (e) => {
          e.stopPropagation();
          const ok = await uiCtx.confirmDialog({
            title: "删除图稿",
            message: "确定删除该图稿历史记录及 SVG/PNG 产物？",
            confirmText: "删除",
            dangerLevel: "medium",
          });
          if (!ok) return;
          try {
            await uiCtx.api.del(`history/${encodeURIComponent(btn.dataset.id)}`);
            selectedHistoryIds.delete(btn.dataset.id);
            if (currentResult && currentResult.job_id === btn.dataset.id) {
              currentResult = null;
              svgPrevEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">已删除当前图稿</div>`;
              exportBar.classList.add("hidden");
              wbActions.classList.add("hidden");
            }
            await loadHistory();
            uiCtx.showToast("已删除图稿", "success");
          } catch (err) {
            uiCtx.showToast(err.message || "删除失败", "error");
          }
        };
      });
    }

    async function loadHistory() {
      try {
        const params = new URLSearchParams();
        const q = (histQEl?.value || "").trim();
        const mode = (histModeEl?.value || "").trim();
        if (q) params.set("q", q);
        if (mode) params.set("mode", mode);
        const qs = params.toString();
        const res = await uiCtx.api.get(qs ? `history?${qs}` : "history");
        historyItems = res?.items || [];
        defaultTheme = res?.default_theme || "slate";
        defaultTarget = res?.default_target || "knowledge";
        themeEl.value = defaultTheme;
        targetEl.value = defaultTarget;
        renderHistoryList();
      } catch (err) {
        histListEl.innerHTML = `<div style="color:var(--color-danger);font-size:13px">加载失败：${esc(err.message)}</div>`;
      }
    }

    if (histQEl) {
      let dgTimer = null;
      histQEl.oninput = () => {
        clearTimeout(dgTimer);
        dgTimer = setTimeout(() => loadHistory(), 220);
      };
    }
    if (histModeEl) histModeEl.onchange = () => loadHistory();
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
          title: "批量删除图稿",
          message: `确定删除选中的 ${ids.length} 条图稿历史记录？`,
          confirmText: "删除",
          dangerLevel: "medium",
        });
        if (!ok) return;
        try {
          await uiCtx.api.post("history/batch", { action: "delete", job_ids: ids });
          if (currentResult && selectedHistoryIds.has(currentResult.job_id)) {
            currentResult = null;
            svgPrevEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">点击左侧「编译并渲染图表」即可在此预览 SVG</div>`;
            exportBar.classList.add("hidden");
            wbActions.classList.add("hidden");
          }
          selectedHistoryIds.clear();
          await loadHistory();
          uiCtx.showToast(`已删除 ${ids.length} 条图稿`, "success");
        } catch (err) {
          uiCtx.showToast(err.message || "批量删除失败", "error");
        }
      };
    }

    container.querySelector("#dg-clear-history").onclick = async () => {
      const ok = await uiCtx.confirmDialog({
        title: "清空图表历史",
        message: "确定清空全部图表与白板历史图稿？",
        confirmText: "清空",
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        await uiCtx.api.del("history");
        selectedHistoryIds.clear();
        currentResult = null;
        svgPrevEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">点击左侧「编译并渲染图表」即可在此预览 SVG</div>`;
        exportBar.classList.add("hidden");
        wbActions.classList.add("hidden");
        await loadHistory();
        uiCtx.showToast("已清空图表历史", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "清空失败", "error");
      }
    };

    try {
      const [tplRes, vsRes] = await Promise.all([uiCtx.api.get("templates"), uiCtx.api.get("vault-sources"), loadHistory()]);
      templates = tplRes?.items || [];
      const tplWrap = container.querySelector("#dg-tpl-btns");
      tplWrap.innerHTML = templates
        .map((t) => `<button type="button" class="btn btn-sm dg-tpl-btn" data-id="${esc(t.id)}">${esc(t.title)}</button>`)
        .join("");
      tplWrap.querySelectorAll(".dg-tpl-btn").forEach((b) => {
        b.onclick = () => {
          const found = templates.find((t) => t.id === b.dataset.id);
          if (found) {
            titleEl.value = found.title;
            codeEl.value = found.code;
            renderCodeDiagram();
          }
        };
      });
      if (templates[0] && !codeEl.value.trim()) {
        titleEl.value = templates[0].title;
        codeEl.value = templates[0].code;
      }

      const sel = container.querySelector("#dg-vault-select");
      const opts = [
        `<option value="">可选：从记录/知识库导入描述…</option>`,
        ...(vsRes?.knowledge || []).map((k) => `<option value="knowledge:${esc(k.id)}">[知识] ${esc(k.title)}</option>`),
        ...(vsRes?.records || []).map((r) => `<option value="record:${esc(r.id)}">[记录] ${esc(r.title)}</option>`),
      ];
      sel.innerHTML = opts.join("");
    } catch (_) {}

    try {
      const rawHandoff = sessionStorage.getItem("worklog_diagram_handoff");
      if (rawHandoff) {
        sessionStorage.removeItem("worklog_diagram_handoff");
        const hd = JSON.parse(rawHandoff);
        if (hd?.title && titleEl) titleEl.value = String(hd.title).slice(0, 100);
        const promptEl = container.querySelector("#dg-ai-prompt");
        if (hd?.prompt && promptEl) promptEl.value = String(hd.prompt).slice(0, 600);
        container.querySelector('#dg-tabs [data-tab="code"]')?.click();
        uiCtx.showToast("已带入工作库文档，点击「✨ 生成」即可创建架构图", "info");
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
          <span class="badge">图稿 ${Number(res?.total || 0)} 份</span>
          <a href="#/diagram-studio" class="btn btn-sm btn-primary">打开白板工坊</a>
        </div>
        ${
          items.length
            ? items
                .map((it) => `<div style="font-size:12px;padding:4px 0;border-bottom:1px dashed var(--color-border)">🧩 ${esc(it.title)} (${esc(it.diagram_type)})</div>`)
                .join("")
            : `<div style="font-size:12px;color:var(--color-text-muted)">支持 Flowchart/Sequence/ER/Mindmap 与 Canvas 白板</div>`
        }
      `;
    } catch (err) {
      bodyEl.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
    }
  }

  uiCtx.registerRoute("diagram-studio", {
    label: "图表白板",
    icon: "🧩",
    render: renderPage,
  });

  uiCtx.registerDashboardWidget({
    id: "diagram-studio-widget",
    title: "🧩 图表与架构白板",
    defaultHidden: true,
    render: renderWidget,
  });

  const handoffToDiagram = (entity, fallbackTitle) => {
    const title = (entity?.title || fallbackTitle || "架构流程图").slice(0, 80);
    const body = (entity?.content || entity?.phenomenon || title).trim().replace(/\s+/g, " ");
    try {
      sessionStorage.setItem(
        "worklog_diagram_handoff",
        JSON.stringify({ title: `${title} - 图解`, prompt: `${title}：${body.slice(0, 420)}` })
      );
    } catch (_) {}
    window.location.hash = "#/diagram-studio";
  };

  uiCtx.registerEntityAction("record", {
    id: "to-diagram",
    label: "📐 生成架构图",
    title: "携带当前工作记录描述跳转到图表白板生成结构图",
    onClick: (rec) => handoffToDiagram(rec, `记录图解 (${rec?.record_date || ""})`),
  });
  uiCtx.registerEntityAction("knowledge", {
    id: "to-diagram",
    label: "📐 生成架构图",
    title: "携带当前知识文档描述跳转到图表白板生成结构图",
    onClick: (art) => handoffToDiagram(art, "知识结构图"),
  });
}
