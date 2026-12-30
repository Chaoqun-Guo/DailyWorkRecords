import { api } from "../api.js";
import { store } from "../state.js";
import { entityHref, escapeHtml } from "../utils.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const GOLDEN_ANGLE = 2.399963229728653;
const MAX_TICKS = 180;
const MIN_SCALE = 0.3;
const MAX_SCALE = 3.0;

const TYPE_META = {
  knowledge: { label: "知识文档", colorVar: "var(--color-primary)" },
  record: { label: "工作记录", colorVar: "var(--color-success)" },
  problem: { label: "问题追踪", colorVar: "var(--color-warning)" },
  project: { label: "项目", colorVar: "var(--color-accent)" },
};

function truncateLabel(text, maxLen = 18) {
  const s = String(text || "").trim();
  if (s.length <= maxLen) return s;
  return `${s.slice(0, maxLen - 1)}…`;
}

function nodeRadius(node) {
  const deg = Math.max(0, Number(node.degree) || 0);
  return Math.min(22, Math.max(10, 10 + Math.sqrt(deg) * 3.1));
}

function createSvgEl(tag, attrs = {}) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    el.setAttribute(k, String(v));
  }
  return el;
}

/**
 * Render an interactive SVG force-directed knowledge graph into `container`.
 */
export async function renderKnowledgeGraph(container, options = {}) {
  if (!container) return;
  if (typeof container._graphCleanup === "function") {
    container._graphCleanup();
  }

  const {
    centerType = "",
    centerId = "",
    depth = 1,
    compact = false,
    height = 560,
    onFocusCenter = null,
  } = options;

  let destroyed = false;
  let rafId = 0;
  let activeDragCleanup = null;

  const cleanup = () => {
    destroyed = true;
    if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    }
    if (activeDragCleanup) {
      activeDragCleanup();
      activeDragCleanup = null;
    }
  };
  container._graphCleanup = cleanup;

  const state = {
    centerType: centerType || "",
    centerId: centerId || "",
    depth: depth || 1,
    entityType: "",
    projectId: "",
    includeIsolated: true,
    includeProjectEdges: true,
    searchQuery: "",
  };

  let simNodes = [];
  let simEdges = [];
  let nodeById = new Map();
  let neighborsMap = new Map();
  let nodeEls = new Map();
  let edgeEls = [];
  let selectedNodeId = "";
  let hoveredId = "";
  let ticks = 0;
  let alpha = 1.0;

  let svgEl = null;
  let viewportEl = null;
  let tx = 0;
  let ty = 0;
  let scale = 1;
  let fetchToken = 0;

  const projectOptions = (store.projects || [])
    .map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)}</option>`)
    .join("");

  container.innerHTML = compact
    ? `
      <div class="graph-shell graph-shell--compact">
        <div class="graph-body graph-body--compact">
          <div class="graph-stage" data-g="stage" style="height:${Number(height) || 230}px">
            <div class="graph-empty">正在加载关系图谱…</div>
          </div>
          <div class="graph-sidecard graph-sidecard--compact hidden" data-g="sidecard"></div>
        </div>
      </div>
    `
    : `
      <div class="graph-shell">
        <div class="graph-toolbar">
          <select class="select graph-filter-select" data-g="type" aria-label="按实体类型筛选">
            <option value="">全部类型</option>
            <option value="knowledge">知识文档</option>
            <option value="record">工作记录</option>
            <option value="problem">问题追踪</option>
            <option value="project">项目</option>
          </select>
          <select class="select graph-filter-select" data-project-filter data-g="project" aria-label="按项目筛选">
            <option value="">全部项目</option>
            ${projectOptions}
          </select>
          <label class="graph-check">
            <input type="checkbox" data-g="isolated" checked />
            <span>显示孤立节点</span>
          </label>
          <label class="graph-check">
            <input type="checkbox" data-g="project-edges" checked />
            <span>显示项目连线</span>
          </label>
          <input type="search" class="input graph-search-input" data-g="search" placeholder="搜索节点标题…" />
          <div class="graph-focus-area hidden" data-g="focus-area"></div>
          <div class="graph-actions">
            <button type="button" class="btn btn-sm" data-g="zoom-in" title="放大">+</button>
            <button type="button" class="btn btn-sm" data-g="zoom-out" title="缩小">-</button>
            <button type="button" class="btn btn-sm" data-g="fit">适应画布</button>
            <button type="button" class="btn btn-sm" data-g="relayout">重新布局</button>
          </div>
        </div>
        <div class="graph-legend">
          <div class="graph-legend-items">
            ${Object.entries(TYPE_META)
              .map(
                ([key, meta]) => `
              <span class="graph-legend-item" data-legend-type="${key}">
                <span class="graph-legend-dot" style="background:${meta.colorVar}"></span>
                <span>${meta.label}</span>
              </span>`
              )
              .join("")}
            <span class="graph-legend-item">
              <span class="graph-legend-line graph-legend-line--wikilink"></span>
              <span>双向链接</span>
            </span>
            <span class="graph-legend-item">
              <span class="graph-legend-line graph-legend-line--project"></span>
              <span>项目关联</span>
            </span>
          </div>
          <span class="graph-stats" data-g="stats"></span>
        </div>
        <div class="graph-body">
          <div class="graph-stage" data-g="stage" style="height:${Number(height) || 560}px">
            <div class="graph-empty">正在加载关系图谱…</div>
          </div>
          <aside class="graph-sidecard" data-g="sidecard"></aside>
        </div>
      </div>
    `;

  const stageEl = container.querySelector('[data-g="stage"]');
  const sidecardEl = container.querySelector('[data-g="sidecard"]');
  const statsEl = container.querySelector('[data-g="stats"]');
  const focusAreaEl = container.querySelector('[data-g="focus-area"]');

  function stageSize() {
    const rect = stageEl.getBoundingClientRect();
    return {
      width: rect.width > 40 ? rect.width : compact ? 420 : 720,
      height: rect.height > 40 ? rect.height : Number(height) || (compact ? 230 : 560),
    };
  }

  function applyTransform() {
    if (!viewportEl) return;
    viewportEl.setAttribute(
      "transform",
      `translate(${tx.toFixed(2)}, ${ty.toFixed(2)}) scale(${scale.toFixed(4)})`
    );
  }

  function zoomBy(factor, cx = null, cy = null) {
    if (!svgEl) return;
    const { width, height: h } = stageSize();
    const anchorX = cx !== null ? cx : width / 2;
    const anchorY = cy !== null ? cy : h / 2;
    const nextScale = Math.max(MIN_SCALE, Math.min(MAX_SCALE, scale * factor));
    if (nextScale === scale) return;
    tx = anchorX - ((anchorX - tx) / scale) * nextScale;
    ty = anchorY - ((anchorY - ty) / scale) * nextScale;
    scale = nextScale;
    applyTransform();
  }

  function fitCanvas() {
    if (!simNodes.length || !viewportEl) return;
    const { width, height: h } = stageSize();
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (const n of simNodes) {
      const pad = n.r + 24;
      if (n.x - pad < minX) minX = n.x - pad;
      if (n.x + pad > maxX) maxX = n.x + pad;
      if (n.y - pad < minY) minY = n.y - pad;
      if (n.y + pad > maxY) maxY = n.y + pad;
    }
    const boxW = Math.max(80, maxX - minX);
    const boxH = Math.max(80, maxY - minY);
    const padRatio = compact ? 0.84 : 0.88;
    const nextScale = Math.max(
      MIN_SCALE,
      Math.min(1.6, Math.min((width * padRatio) / boxW, (h * padRatio) / boxH))
    );
    const midX = (minX + maxX) / 2;
    const midY = (minY + maxY) / 2;
    scale = nextScale;
    tx = width / 2 - midX * scale;
    ty = h / 2 - midY * scale;
    applyTransform();
  }

  function focusNode(entityType, entityId) {
    if (typeof onFocusCenter === "function") {
      onFocusCenter(entityType, entityId);
      return;
    }
    if (entityType && entityId) {
      window.location.hash = `#/knowledge/graph?center=${encodeURIComponent(`${entityType}:${entityId}`)}`;
    } else {
      state.centerType = "";
      state.centerId = "";
      loadAndRender();
    }
  }

  function renderSidecard(node) {
    if (!sidecardEl) return;
    if (!node) {
      if (compact) {
        sidecardEl.classList.add("hidden");
        sidecardEl.innerHTML = "";
        return;
      }
      sidecardEl.innerHTML = `
        <div class="graph-sidecard-placeholder">
          <div style="font-size:24px;margin-bottom:6px">🕸️</div>
          <div style="font-weight:600;margin-bottom:4px">节点详情面板</div>
          <p style="margin:0;font-size:12px;color:var(--color-text-secondary);line-height:1.5">
            点击节点查看元信息与操作，双击节点直接跳转到详情页，拖拽可微调布局。
          </p>
        </div>
      `;
      return;
    }

    const meta = TYPE_META[node.entity_type] || { label: node.entity_type, colorVar: "var(--color-primary)" };
    const href = entityHref(node.entity_type, node.entity_id);
    sidecardEl.classList.remove("hidden");
    sidecardEl.innerHTML = `
      <div class="graph-sidecard-head">
        <span class="graph-type-badge">
          <span class="graph-legend-dot" style="background:${meta.colorVar}"></span>
          <span>${escapeHtml(meta.label)}</span>
        </span>
        ${compact ? `<button type="button" class="icon-btn" data-g="close-card" title="关闭">✕</button>` : ""}
      </div>
      <h4 class="graph-sidecard-title">${escapeHtml(node.title || "未命名")}</h4>
      ${node.subtitle ? `<div class="graph-sidecard-sub">${escapeHtml(node.subtitle)}</div>` : ""}
      <div class="graph-sidecard-meta">关联度数 (Degree): <strong>${Number(node.degree) || 0}</strong></div>
      <div class="graph-sidecard-actions">
        <a href="${escapeHtml(href)}" class="btn btn-primary btn-sm">打开详情</a>
        <button type="button" class="btn btn-sm" data-g="focus-node">聚焦邻接图</button>
      </div>
    `;
    sidecardEl.querySelector('[data-g="focus-node"]')?.addEventListener("click", () => {
      focusNode(node.entity_type, node.entity_id);
    });
    sidecardEl.querySelector('[data-g="close-card"]')?.addEventListener("click", () => {
      selectedNodeId = "";
      applyVisualStates();
      renderSidecard(null);
    });
  }

  function updateFocusBanner() {
    if (!focusAreaEl) return;
    if (!state.centerType || !state.centerId) {
      focusAreaEl.classList.add("hidden");
      focusAreaEl.innerHTML = "";
      return;
    }
    const centerKey = `${state.centerType}:${state.centerId}`;
    const centerNode = nodeById.get(centerKey);
    const label = centerNode ? centerNode.title : centerKey;
    focusAreaEl.classList.remove("hidden");
    focusAreaEl.innerHTML = `
      <span class="graph-focus-pill">
        <span>当前聚焦: <strong>${escapeHtml(truncateLabel(label, 20))}</strong></span>
        <button type="button" class="btn btn-sm btn-ghost" data-g="reset-center">查看全局</button>
      </span>
    `;
    focusAreaEl.querySelector('[data-g="reset-center"]')?.addEventListener("click", () => {
      focusNode("", "");
    });
  }

  function applyVisualStates() {
    const q = state.searchQuery.trim().toLowerCase();
    let matchedIds = null;
    if (q) {
      matchedIds = new Set();
      for (const n of simNodes) {
        const hay = `${n.title || ""} ${n.subtitle || ""}`.toLowerCase();
        if (hay.includes(q)) matchedIds.add(n.id);
      }
    }

    const hoverNeighbors = hoveredId ? neighborsMap.get(hoveredId) || new Set() : null;

    for (const n of simNodes) {
      const el = nodeEls.get(n.id);
      if (!el) continue;
      el.classList.toggle("is-selected", n.id === selectedNodeId);

      let highlighted = false;
      let searchMatch = false;
      let dimmed = false;

      if (hoveredId) {
        highlighted = n.id === hoveredId || hoverNeighbors.has(n.id);
        dimmed = !highlighted;
      } else if (matchedIds) {
        searchMatch = matchedIds.has(n.id);
        dimmed = !searchMatch;
      }

      el.classList.toggle("is-highlighted", highlighted);
      el.classList.toggle("is-search-match", searchMatch);
      el.classList.toggle("is-dimmed", dimmed);
    }

    for (const item of edgeEls) {
      const { el, edge } = item;
      let highlighted = false;
      let dimmed = false;

      if (hoveredId) {
        highlighted = edge.source === hoveredId || edge.target === hoveredId;
        dimmed = !highlighted;
      } else if (matchedIds) {
        highlighted = matchedIds.has(edge.source) || matchedIds.has(edge.target);
        dimmed = !highlighted;
      }

      el.classList.toggle("is-highlighted", highlighted);
      el.classList.toggle("is-dimmed", dimmed);
    }
  }

  function syncPositions() {
    for (const n of simNodes) {
      const el = nodeEls.get(n.id);
      if (el) {
        el.setAttribute("transform", `translate(${n.x.toFixed(2)}, ${n.y.toFixed(2)})`);
      }
    }
    for (const item of edgeEls) {
      const { el, sourceNode, targetNode } = item;
      el.setAttribute("x1", sourceNode.x.toFixed(2));
      el.setAttribute("y1", sourceNode.y.toFixed(2));
      el.setAttribute("x2", targetNode.x.toFixed(2));
      el.setAttribute("y2", targetNode.y.toFixed(2));
    }
  }

  function initPositions() {
    const centerKey = state.centerType && state.centerId ? `${state.centerType}:${state.centerId}` : "";
    let spiralIdx = 0;
    for (const n of simNodes) {
      n.vx = 0;
      n.vy = 0;
      if (centerKey && n.id === centerKey) {
        n.x = 0;
        n.y = 0;
      } else {
        const angle = spiralIdx * GOLDEN_ANGLE;
        const dist = 54 + 30 * Math.sqrt(spiralIdx + 1);
        n.x = Math.cos(angle) * dist;
        n.y = Math.sin(angle) * dist;
        spiralIdx += 1;
      }
    }
  }

  function stepSimulation() {
    const count = simNodes.length;
    if (!count) return 0;

    // Pairwise repulsion
    const repulsion = compact ? 3200 : 4600;
    for (let i = 0; i < count; i += 1) {
      const a = simNodes[i];
      for (let j = i + 1; j < count; j += 1) {
        const b = simNodes[j];
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        if (dx === 0 && dy === 0) {
          dx = (j - i) * 0.15;
          dy = (i % 2 === 0 ? 1 : -1) * 0.15;
        }
        const distSq = Math.max(dx * dx + dy * dy, 64);
        const dist = Math.sqrt(distSq);
        const f = (repulsion / distSq) * alpha;
        const fx = (dx / dist) * f;
        const fy = (dy / dist) * f;
        a.vx -= fx;
        a.vy -= fy;
        b.vx += fx;
        b.vy += fy;
      }
    }

    // Spring attraction along edges
    for (const e of simEdges) {
      const a = e.sourceNode;
      const b = e.targetNode;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const dist = Math.max(1, Math.sqrt(dx * dx + dy * dy));
      const targetLen = e.kind === "wikilink" ? (compact ? 88 : 112) : (compact ? 115 : 148);
      const k = e.kind === "wikilink" ? 0.085 : 0.045;
      const force = (dist - targetLen) * k * alpha;
      const fx = (dx / dist) * force;
      const fy = (dy / dist) * force;
      a.vx += fx;
      a.vy += fy;
      b.vx -= fx;
      b.vy -= fy;
    }

    // Gentle centering gravity & integration
    const centerKey = state.centerType && state.centerId ? `${state.centerType}:${state.centerId}` : "";
    let totalMotion = 0;
    for (const n of simNodes) {
      if (n.isDragging) {
        n.vx = 0;
        n.vy = 0;
        continue;
      }
      const gravity = n.id === centerKey ? 0.06 : 0.018;
      n.vx -= n.x * gravity * alpha;
      n.vy -= n.y * gravity * alpha;
      n.vx *= 0.78;
      n.vy *= 0.78;
      const speed = Math.sqrt(n.vx * n.vx + n.vy * n.vy);
      if (speed > 18) {
        n.vx = (n.vx / speed) * 18;
        n.vy = (n.vy / speed) * 18;
      }
      n.x += n.vx;
      n.y += n.vy;
      totalMotion += Math.abs(n.vx) + Math.abs(n.vy);
    }

    alpha = Math.max(0.02, alpha * 0.972);
    ticks += 1;
    return totalMotion;
  }

  function startSimulationLoop() {
    if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    }
    const tickFrame = () => {
      if (destroyed || !svgEl || !svgEl.isConnected) {
        cleanup();
        return;
      }
      const motion = stepSimulation();
      syncPositions();
      const anyDragging = simNodes.some((n) => n.isDragging);
      if (ticks < MAX_TICKS && (motion > 0.08 || ticks < 35 || anyDragging)) {
        rafId = requestAnimationFrame(tickFrame);
      } else {
        rafId = 0;
      }
    };
    rafId = requestAnimationFrame(tickFrame);
  }

  function reheat(minAlpha = 0.35, targetTicks = 120) {
    alpha = Math.max(alpha, minAlpha);
    ticks = Math.min(ticks, targetTicks);
    if (!rafId && !destroyed && svgEl && svgEl.isConnected) {
      startSimulationLoop();
    }
  }

  function buildSvgGraph() {
    stageEl.innerHTML = "";
    nodeEls = new Map();
    edgeEls = [];

    if (!simNodes.length) {
      stageEl.innerHTML = `
        <div class="graph-empty">
          <div style="font-size:28px;margin-bottom:6px">🕸️</div>
          <div>暂无图谱关联节点</div>
        </div>
      `;
      svgEl = null;
      viewportEl = null;
      return;
    }

    const svg = createSvgEl("svg", {
      class: "graph-svg",
      width: "100%",
      height: "100%",
    });
    const viewport = createSvgEl("g", { class: "graph-viewport" });
    const edgesGroup = createSvgEl("g", { class: "graph-edges" });
    const nodesGroup = createSvgEl("g", { class: "graph-nodes" });

    const centerKey = state.centerType && state.centerId ? `${state.centerType}:${state.centerId}` : "";

    for (const e of simEdges) {
      const line = createSvgEl("line", {
        class: `graph-edge graph-edge--${e.kind === "project" ? "project" : "wikilink"}`,
      });
      edgesGroup.appendChild(line);
      edgeEls.push({ el: line, edge: e, sourceNode: e.sourceNode, targetNode: e.targetNode });
    }

    for (const n of simNodes) {
      const isCenter = Boolean(centerKey && n.id === centerKey);
      const meta = TYPE_META[n.entity_type] || { label: n.entity_type, colorVar: "var(--color-primary)" };
      const g = createSvgEl("g", {
        class: `graph-node${isCenter ? " is-center" : ""}`,
        "data-node-id": n.id,
      });

      const titleEl = createSvgEl("title");
      titleEl.textContent = n.subtitle ? `${n.title} · ${n.subtitle}` : n.title;
      g.appendChild(titleEl);

      if (isCenter) {
        const ring = createSvgEl("circle", {
          class: "graph-node-ring",
          cx: 0,
          cy: 0,
          r: (n.r + 4).toFixed(1),
        });
        g.appendChild(ring);
      }

      const circle = createSvgEl("circle", {
        class: "graph-node-circle",
        cx: 0,
        cy: 0,
        r: n.r.toFixed(1),
      });
      circle.style.fill = meta.colorVar;
      g.appendChild(circle);

      const label = createSvgEl("text", {
        class: "graph-node-label",
        x: 0,
        y: (n.r + 13).toFixed(1),
        "text-anchor": "middle",
      });
      label.textContent = truncateLabel(n.title, compact ? 14 : 18);
      g.appendChild(label);

      // Hover 1-hop highlight
      g.addEventListener("pointerenter", () => {
        hoveredId = n.id;
        applyVisualStates();
      });
      g.addEventListener("pointerleave", () => {
        if (hoveredId === n.id) {
          hoveredId = "";
          applyVisualStates();
        }
      });

      // Drag node (or click if movement <= 4px)
      g.addEventListener("pointerdown", (downEvt) => {
        if (downEvt.button !== 0) return;
        downEvt.stopPropagation();
        if (activeDragCleanup) activeDragCleanup();

        const startX = downEvt.clientX;
        const startY = downEvt.clientY;
        const origX = n.x;
        const origY = n.y;
        let moved = false;
        n.isDragging = true;
        n.vx = 0;
        n.vy = 0;

        const onMove = (moveEvt) => {
          const dx = moveEvt.clientX - startX;
          const dy = moveEvt.clientY - startY;
          if (!moved && Math.hypot(dx, dy) > 4) {
            moved = true;
          }
          if (moved) {
            n.x = origX + dx / scale;
            n.y = origY + dy / scale;
            n.vx = 0;
            n.vy = 0;
            syncPositions();
            reheat(0.32, 130);
          }
        };

        const finishDrag = () => {
          n.isDragging = false;
          n.vx = 0;
          n.vy = 0;
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", finishDrag);
          window.removeEventListener("pointercancel", finishDrag);
          activeDragCleanup = null;
          if (!moved) {
            selectedNodeId = n.id;
            applyVisualStates();
            renderSidecard(n);
          }
        };

        activeDragCleanup = () => {
          n.isDragging = false;
          n.vx = 0;
          n.vy = 0;
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", finishDrag);
          window.removeEventListener("pointercancel", finishDrag);
        };

        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", finishDrag);
        window.addEventListener("pointercancel", finishDrag);
      });

      // Double-click navigates to entity detail
      g.addEventListener("dblclick", (dblEvt) => {
        dblEvt.stopPropagation();
        window.location.hash = entityHref(n.entity_type, n.entity_id);
      });

      nodesGroup.appendChild(g);
      nodeEls.set(n.id, g);
    }

    viewport.appendChild(edgesGroup);
    viewport.appendChild(nodesGroup);
    svg.appendChild(viewport);
    stageEl.appendChild(svg);

    if (compact) {
      const miniCtrls = document.createElement("div");
      miniCtrls.className = "graph-mini-controls";
      miniCtrls.innerHTML = `
        <button type="button" class="btn btn-sm" data-g="mini-zoom-in" title="放大">+</button>
        <button type="button" class="btn btn-sm" data-g="mini-zoom-out" title="缩小">-</button>
        <button type="button" class="btn btn-sm" data-g="mini-fit" title="适应画布">适应</button>
      `;
      miniCtrls.querySelector('[data-g="mini-zoom-in"]').onclick = () => zoomBy(1.22);
      miniCtrls.querySelector('[data-g="mini-zoom-out"]').onclick = () => zoomBy(0.82);
      miniCtrls.querySelector('[data-g="mini-fit"]').onclick = () => fitCanvas();
      stageEl.appendChild(miniCtrls);

      if (simEdges.length === 0) {
        const hint = document.createElement("div");
        hint.className = "graph-compact-hint";
        hint.textContent = "当前节点暂无跨实体连线";
        stageEl.appendChild(hint);
      }
    }

    svgEl = svg;
    viewportEl = viewport;

    // Pan on empty canvas drag
    svg.addEventListener("pointerdown", (downEvt) => {
      if (downEvt.button !== 0) return;
      if (downEvt.target.closest(".graph-node")) return;
      if (activeDragCleanup) activeDragCleanup();

      const startX = downEvt.clientX;
      const startY = downEvt.clientY;
      const origTx = tx;
      const origTy = ty;
      let moved = false;
      svg.classList.add("is-panning");

      const onMove = (moveEvt) => {
        const dx = moveEvt.clientX - startX;
        const dy = moveEvt.clientY - startY;
        if (!moved && Math.hypot(dx, dy) > 4) {
          moved = true;
        }
        if (moved) {
          tx = origTx + dx;
          ty = origTy + dy;
          applyTransform();
        }
      };

      const finishPan = () => {
        svg.classList.remove("is-panning");
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", finishPan);
        window.removeEventListener("pointercancel", finishPan);
        activeDragCleanup = null;
        if (!moved && compact && selectedNodeId) {
          selectedNodeId = "";
          applyVisualStates();
          renderSidecard(null);
        }
      };

      activeDragCleanup = () => {
        svg.classList.remove("is-panning");
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", finishPan);
        window.removeEventListener("pointercancel", finishPan);
      };

      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", finishPan);
      window.addEventListener("pointercancel", finishPan);
    });

    // Wheel zoom centered at pointer
    svg.addEventListener(
      "wheel",
      (wheelEvt) => {
        wheelEvt.preventDefault();
        const rect = svg.getBoundingClientRect();
        const cx = wheelEvt.clientX - rect.left;
        const cy = wheelEvt.clientY - rect.top;
        const factor = wheelEvt.deltaY < 0 ? 1.12 : 0.89;
        zoomBy(factor, cx, cy);
      },
      { passive: false }
    );

    runWarmLayout();
    applyVisualStates();
    startSimulationLoop();
  }

  function runWarmLayout() {
    initPositions();
    // Warm up initial layout deterministically before first paint
    ticks = 0;
    alpha = 1.0;
    for (let i = 0; i < 24; i += 1) {
      stepSimulation();
    }
    syncPositions();
    fitCanvas();
  }

  async function loadAndRender() {
    const token = ++fetchToken;
    hoveredId = "";
    if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    }
    stageEl.innerHTML = `<div class="graph-empty">正在加载关系图谱…</div>`;

    const qs = new URLSearchParams();
    if (state.centerType && state.centerId) {
      qs.set("center_type", state.centerType);
      qs.set("center_id", state.centerId);
      qs.set("depth", String(state.depth || 1));
    }
    if (!compact) {
      if (state.entityType) qs.set("entity_type", state.entityType);
      if (state.projectId) qs.set("project_id", state.projectId);
      qs.set("include_isolated", String(state.includeIsolated));
      qs.set("include_project_edges", String(state.includeProjectEdges));
    } else {
      qs.set("include_isolated", "true");
      qs.set("include_project_edges", "true");
    }

    let data;
    try {
      data = await api.get(`/knowledge/graph?${qs.toString()}`);
    } catch (err) {
      if (destroyed || token !== fetchToken) return;
      if (!stageEl.isConnected) {
        cleanup();
        return;
      }
      simNodes = [];
      simEdges = [];
      nodeById = new Map();
      neighborsMap = new Map();
      selectedNodeId = "";
      updateFocusBanner();
      renderSidecard(null);
      if (statsEl) statsEl.textContent = "";
      stageEl.innerHTML = `<div class="graph-empty">${escapeHtml(err.message || "暂无图谱关联节点")}</div>`;
      return;
    }

    if (destroyed || token !== fetchToken) return;
    if (!stageEl.isConnected) {
      cleanup();
      return;
    }

    const rawNodes = data?.nodes || [];
    const rawEdges = data?.edges || [];
    const stats = data?.stats || { total_nodes: rawNodes.length, total_edges: rawEdges.length };

    simNodes = rawNodes.map((n) => ({
      ...n,
      r: nodeRadius(n),
      x: 0,
      y: 0,
      vx: 0,
      vy: 0,
      isDragging: false,
    }));
    nodeById = new Map(simNodes.map((n) => [n.id, n]));
    neighborsMap = new Map(simNodes.map((n) => [n.id, new Set()]));
    simEdges = [];

    for (const e of rawEdges) {
      const sNode = nodeById.get(e.source);
      const tNode = nodeById.get(e.target);
      if (!sNode || !tNode) continue;
      simEdges.push({ ...e, sourceNode: sNode, targetNode: tNode });
      neighborsMap.get(e.source)?.add(e.target);
      neighborsMap.get(e.target)?.add(e.source);
    }

    if (statsEl) {
      const trunc = stats.truncated ? "（已截断）" : "";
      statsEl.textContent = `节点 ${stats.total_nodes ?? simNodes.length} · 连线 ${stats.total_edges ?? simEdges.length}${trunc}`;
    }

    updateFocusBanner();

    const centerKey = state.centerType && state.centerId ? `${state.centerType}:${state.centerId}` : "";
    if (!compact && centerKey && nodeById.has(centerKey)) {
      selectedNodeId = centerKey;
    } else if (selectedNodeId && !nodeById.has(selectedNodeId)) {
      selectedNodeId = "";
    } else if (compact) {
      selectedNodeId = "";
    }

    renderSidecard(selectedNodeId ? nodeById.get(selectedNodeId) : null);
    buildSvgGraph();
  }

  if (!compact) {
    container.querySelector('[data-g="type"]')?.addEventListener("change", (e) => {
      state.entityType = e.target.value;
      loadAndRender();
    });
    container.querySelector('[data-g="project"]')?.addEventListener("change", (e) => {
      state.projectId = e.target.value;
      loadAndRender();
    });
    container.querySelector('[data-g="isolated"]')?.addEventListener("change", (e) => {
      state.includeIsolated = Boolean(e.target.checked);
      loadAndRender();
    });
    container.querySelector('[data-g="project-edges"]')?.addEventListener("change", (e) => {
      state.includeProjectEdges = Boolean(e.target.checked);
      loadAndRender();
    });
    container.querySelector('[data-g="search"]')?.addEventListener("input", (e) => {
      state.searchQuery = e.target.value;
      applyVisualStates();
    });
    container.querySelector('[data-g="zoom-in"]')?.addEventListener("click", () => zoomBy(1.25));
    container.querySelector('[data-g="zoom-out"]')?.addEventListener("click", () => zoomBy(0.8));
    container.querySelector('[data-g="fit"]')?.addEventListener("click", () => fitCanvas());
    container.querySelector('[data-g="relayout"]')?.addEventListener("click", () => {
      if (!simNodes.length) return;
      runWarmLayout();
      startSimulationLoop();
    });
  }

  await loadAndRender();
}
