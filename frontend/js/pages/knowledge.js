import { api } from "../api.js";
import { renderKnowledgeGraph } from "../components/graph-view.js";
import { confirmDialog, openModal } from "../components/modal.js";
import { renderPagination } from "../components/pagination.js";
import { emptyState, skeletonLines } from "../components/skeleton.js";
import { showToast } from "../components/toast.js";
import { mountMarkdownEditor } from "../markdown-editor.js";
import { mountEntityActions } from "../plugin-loader.js";
import { refreshLookups, store } from "../state.js";
import { entityHref, escapeHtml } from "../utils.js";
import { openCreateShareModal } from "./share.js";

export async function renderKnowledge(container, { param, query }) {
  let tab = "memory"; // memory | articles | projects | tags | resolved | graph
  let filterReading = "";
  let filterProject = "";
  let selectedArticleId = param && param !== "graph" ? param : "";
  let centerType = "";
  let centerId = "";
  let page = 1;
  const pageSize = 20;

  if (param === "graph") {
    tab = "graph";
    const centerRaw = query?.get("center") || "";
    const colonIdx = centerRaw.indexOf(":");
    if (colonIdx > 0) {
      centerType = centerRaw.slice(0, colonIdx);
      centerId = centerRaw.slice(colonIdx + 1);
    }
  } else if (selectedArticleId) {
    try {
      const pre = await api.get(`/knowledge/articles/${selectedArticleId}`);
      tab = pre.type === "memory" ? "memory" : "articles";
    } catch (_) {}
  }

  container.innerHTML = `
    <div class="page-header">
      <h1 class="page-title">个人知识库</h1>
      <button class="btn btn-primary btn-sm" id="km-new-btn">+ 新建知识文档</button>
    </div>
    <div class="tabs">
      <button class="tab-btn ${tab === "memory" ? "active" : ""}" data-ktab="memory">长期记忆</button>
      <button class="tab-btn ${tab === "articles" ? "active" : ""}" data-ktab="articles">技术资料</button>
      <button class="tab-btn ${tab === "projects" ? "active" : ""}" data-ktab="projects">项目索引</button>
      <button class="tab-btn ${tab === "tags" ? "active" : ""}" data-ktab="tags">标签管理</button>
      <button class="tab-btn ${tab === "resolved" ? "active" : ""}" data-ktab="resolved">已解决问题库</button>
      <button class="tab-btn ${tab === "graph" ? "active" : ""}" data-ktab="graph">关系图谱</button>
    </div>
    <div id="km-body">${skeletonLines(4)}</div>
  `;

  container.querySelector("#km-new-btn").onclick = () => {
    openModal({
      title: "新建知识文档",
      bodyHtml: `
        <div class="grid-2">
          <div class="form-group">
            <label class="form-label">文档类型</label>
            <select id="km-type" class="select">
              <option value="memory">长期记忆 memory</option>
              <option value="article">技术资料 article</option>
            </select>
          </div>
          <div class="form-group">
            <label class="form-label">阅读状态</label>
            <select id="km-rstat" class="select">
              <option value="unread">未读 unread</option>
              <option value="reading">在读 reading</option>
              <option value="read">已读 read</option>
            </select>
          </div>
        </div>
        <div class="form-group">
          <label class="form-label">标题 *</label>
          <input id="km-title" class="input" />
        </div>
        <div class="form-group">
          <label class="form-label">来源 URL（可选）</label>
          <input id="km-url" class="input" placeholder="https://..." />
        </div>
        <div class="form-group">
          <label class="form-label">关联项目</label>
          <select id="km-proj" class="select">
            <option value="">无</option>
            ${store.projects.map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join("")}
          </select>
        </div>
        <div class="form-group">
          <label class="form-label">标签（逗号分隔）</label>
          <input id="km-tags" class="input" />
        </div>
        <div class="form-group">
          <label class="form-label">正文</label>
          <textarea id="km-content" class="textarea" rows="5"></textarea>
        </div>
      `,
      footerHtml: `<button class="btn btn-primary" id="km-save">创建</button>`,
      onMount: (box, close) => {
        box.querySelector("#km-save").onclick = async () => {
          const title = box.querySelector("#km-title").value.trim();
          if (!title) return showToast("请填写标题", "warning");
          const created = await api.post("/knowledge/articles", {
            type: box.querySelector("#km-type").value,
            reading_status: box.querySelector("#km-rstat").value,
            title,
            source_url: box.querySelector("#km-url").value.trim(),
            project_id: box.querySelector("#km-proj").value || null,
            tags: box.querySelector("#km-tags").value.split(/[,，]/).map((s) => s.trim()).filter(Boolean),
            content: box.querySelector("#km-content").value,
          });
          close();
          selectedArticleId = created.id;
          tab = created.type === "memory" ? "memory" : "articles";
          await refreshLookups();
          showToast("知识文档已创建", "success");
          loadTab();
        };
      },
    });
  };

  async function openArticleDetail(id, detContainer) {
    const art = await api.get(`/knowledge/articles/${id}`);
    detContainer.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:12px;flex-wrap:wrap">
        <h3 style="margin:0;flex:1">${escapeHtml(art.title)}</h3>
        <select id="ka-rstat" class="select" style="width:120px">
          <option value="unread" ${art.reading_status === "unread" ? "selected" : ""}>unread</option>
          <option value="reading" ${art.reading_status === "reading" ? "selected" : ""}>reading</option>
          <option value="read" ${art.reading_status === "read" ? "selected" : ""}>read</option>
        </select>
        <button class="btn btn-sm" id="ka-ai-sum" title="LLM 自动摘要">🤖 AI 摘要</button>
        <button class="btn btn-sm" id="ka-share" title="创建只读分享链接">🔗 分享</button>
        <span id="ka-plugin-actions" style="display:contents"></span>
        <button class="btn btn-sm btn-danger" id="ka-del">删除</button>
      </div>
      ${art.source_url ? `<p style="font-size:12px">来源: <a href="${escapeHtml(art.source_url)}" target="_blank" style="color:var(--color-primary)">${escapeHtml(art.source_url)}</a></p>` : ""}
      <div id="ka-ed-mount"></div>
      <div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--color-border)">
        <strong style="font-size:12px">反向链接 (${art.backlinks?.length || 0})</strong>
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:4px">
          ${(art.backlinks || []).map((b) => `<a href="${entityHref(b.source_type, b.source_id)}" class="tag-pill" style="color:var(--color-primary)">← ${escapeHtml(b.title)}</a>`).join("") || "<span style='font-size:12px;color:var(--color-text-muted)'>暂无引用</span>"}
        </div>
      </div>
      <details open class="local-graph-card">
        <summary class="local-graph-header">
          <strong>🕸️ 关系预览（1 跳图谱）</strong>
          <a href="#/knowledge/graph?center=${encodeURIComponent(`knowledge:${id}`)}" class="btn btn-sm btn-ghost">在全局图谱中查看 →</a>
        </summary>
        <div id="ka-local-graph"></div>
      </details>
    `;
    detContainer.querySelector("#ka-rstat").onchange = async (e) => {
      await api.put(`/knowledge/articles/${art.id}`, { reading_status: e.target.value });
      showToast("阅读状态已更新", "success");
    };
    detContainer.querySelector("#ka-share").onclick = () => {
      openCreateShareModal({
        entityType: "knowledge",
        entityId: art.id,
        title: art.title,
      });
    };
    mountEntityActions(detContainer.querySelector("#ka-plugin-actions"), "knowledge", art);
    detContainer.querySelector("#ka-del").onclick = async () => {
      const ok = await confirmDialog({
        title: "删除知识文档",
        message: "文档将移入回收站，可在回收站中恢复。",
        confirmText: "移入回收站",
      });
      if (!ok) return;
      await api.del(`/knowledge/articles/${art.id}`);
      selectedArticleId = "";
      showToast("文档已移入回收站", "success");
      loadTab();
    };
    const kaEd = mountMarkdownEditor(detContainer.querySelector("#ka-ed-mount"), {
      initialValue: art.content,
      onSave: async (val) => {
        await api.put(`/knowledge/articles/${art.id}`, { content: val });
      },
    });
    detContainer.querySelector("#ka-ai-sum").onclick = async () => {
      const res = await api.post("/knowledge/llm/assist", {
        action: "summarize",
        content: kaEd.getValue() || art.title,
      });
      if (!res.available || !res.result) {
        showToast(res.message || "LLM 服务未配置", "info");
        return;
      }
      openModal({
        title: "🤖 AI 知识要点摘要",
        bodyHtml: `<pre style="white-space:pre-wrap;font-size:13px">${escapeHtml(res.result)}</pre>`,
        footerHtml: `<button class="btn btn-primary" id="ka-sum-ins">插入到正文顶部</button>`,
        onMount: (box, close) => {
          box.querySelector("#ka-sum-ins").onclick = async () => {
            const nextVal = `## AI 摘要\n\n${res.result}\n\n---\n\n${kaEd.getValue()}`;
            kaEd.setValue(nextVal);
            await kaEd.saveNow();
            close();
            showToast("摘要已插入并保存", "success");
          };
        },
      });
    };

    renderKnowledgeGraph(detContainer.querySelector("#ka-local-graph"), {
      centerType: "knowledge",
      centerId: id,
      depth: 1,
      compact: true,
      height: 240,
    });
  }

  async function loadTab() {
    const body = container.querySelector("#km-body");
    body.innerHTML = skeletonLines(4);

    if (tab === "memory" || tab === "articles") {
      const qs = new URLSearchParams({
        type: tab === "memory" ? "memory" : "article",
        page: String(page),
        page_size: String(pageSize),
      });
      if (tab === "articles" && filterReading) qs.set("reading_status", filterReading);
      if (filterProject) qs.set("project_id", filterProject);

      const res = await api.get(`/knowledge/articles?${qs.toString()}`);
      const filterBar = `
        <div style="display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap">
          ${
            tab === "articles"
              ? `<select id="ka-filter-read" class="select" style="width:150px">
                  <option value="">全部阅读状态</option>
                  <option value="unread" ${filterReading === "unread" ? "selected" : ""}>未读 unread</option>
                  <option value="reading" ${filterReading === "reading" ? "selected" : ""}>在读 reading</option>
                  <option value="read" ${filterReading === "read" ? "selected" : ""}>已读 read</option>
                </select>`
              : ""
          }
          <select id="ka-filter-proj" class="select" style="width:170px">
            <option value="">全部项目</option>
            ${store.projects.map((p) => `<option value="${p.id}" ${filterProject === p.id ? "selected" : ""}>${escapeHtml(p.name)}</option>`).join("")}
          </select>
        </div>
      `;

      if (!res.items.length) {
        body.innerHTML = `${filterBar}${emptyState("🧠", `暂无${tab === "memory" ? "长期记忆" : "技术资料"}文档`)}`;
      } else {
        body.innerHTML = `
          ${filterBar}
          <div class="split-2">
            <div>
              <div class="list-panel" id="ka-list">
                ${res.items
                  .map(
                    (a) => `
                  <div class="list-item ${a.id === selectedArticleId ? "selected" : ""}" data-ka-id="${a.id}">
                    <div style="display:flex;justify-content:space-between">
                      <strong>${escapeHtml(a.title)}</strong>
                      <span class="badge">${a.reading_status}</span>
                    </div>
                    <div style="font-size:12px;color:var(--color-text-secondary);margin-top:4px">
                      ${(a.tags || []).map((t) => `#${escapeHtml(t)}`).join(" ")}
                    </div>
                  </div>`
                  )
                  .join("")}
              </div>
              <div id="ka-pagination"></div>
            </div>
            <div id="ka-detail" class="card">${emptyState("👈", "选择左侧知识文档编辑与查看反向链接")}</div>
          </div>
        `;
        renderPagination(body.querySelector("#ka-pagination"), {
          page,
          pageSize,
          total: res.total,
          onPageChange: (p) => { page = p; loadTab(); },
        });
        body.querySelectorAll("[data-ka-id]").forEach((el) => {
          el.onclick = () => {
            selectedArticleId = el.dataset.kaId;
            body.querySelectorAll("[data-ka-id]").forEach((x) => x.classList.toggle("selected", x === el));
            openArticleDetail(selectedArticleId, body.querySelector("#ka-detail"));
          };
        });
        if (selectedArticleId && res.items.some((x) => x.id === selectedArticleId)) {
          await openArticleDetail(selectedArticleId, body.querySelector("#ka-detail"));
        }
      }

      body.querySelector("#ka-filter-read")?.addEventListener("change", (e) => {
        filterReading = e.target.value;
        page = 1;
        loadTab();
      });
      body.querySelector("#ka-filter-proj")?.addEventListener("change", (e) => {
        filterProject = e.target.value;
        page = 1;
        loadTab();
      });
    } else if (tab === "projects") {
      const res = await api.get("/knowledge/index?group_by=project");
      body.innerHTML = res.items.length
        ? res.items
            .map(
              (g) => `
            <div class="card" style="margin-bottom:12px">
              <h3 class="card-title"><a href="#/projects/${g.project.id}">📁 ${escapeHtml(g.project.name)}</a></h3>
              <div style="font-size:13px;color:var(--color-text-secondary);margin-bottom:8px">
                关联记录 ${g.records.length} 条 · 知识文档 ${g.articles.length} 篇 · 已解决问题 ${g.resolved_problems.length} 个
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                ${g.articles.map((a) => `<a href="#/knowledge/${a.id}" class="tag-pill" style="color:var(--color-primary)">🧠 ${escapeHtml(a.title)}</a>`).join("")}
                ${g.resolved_problems.map((p) => `<a href="#/problems/${p.id}" class="tag-pill">🟢 ${escapeHtml(p.title)}</a>`).join("")}
              </div>
            </div>`
            )
            .join("")
        : emptyState("📁", "暂无项目索引");
    } else if (tab === "tags") {
      const [res, idxRes] = await Promise.all([
        api.get("/knowledge/tags"),
        api.get("/knowledge/index?group_by=tag"),
      ]);
      const tagGroups = new Map(
        (idxRes.items || []).map((g) => [g.tag.name, g])
      );
      body.innerHTML = `
        <div class="card">
          <div style="display:flex;gap:8px;margin-bottom:16px;flex-wrap:wrap">
            <input id="new-tag-name" class="input" style="max-width:220px" placeholder="新标签名称" />
            <input id="new-tag-color" type="color" value="#2563eb" style="width:44px;height:36px;border:none;background:transparent" />
            <button class="btn btn-primary btn-sm" id="add-tag-btn">新增标签</button>
          </div>
          <div style="display:flex;gap:10px;flex-wrap:wrap">
            ${res.items
              .map(
                (t) => `
              <div class="tag-pill" style="padding:6px 10px">
                <span style="display:inline-block;width:10px;height:10px;border-radius:50%;background:${escapeHtml(t.color)}"></span>
                <button class="icon-btn" style="padding:0 4px;font-weight:700" data-view-tag="${escapeHtml(t.name)}" title="查看该标签关联文档">${escapeHtml(t.name)} (${t.total_count})</button>
                <button class="icon-btn" data-edit-tag="${t.id}" data-cur="${escapeHtml(t.name)}" data-color="${escapeHtml(t.color)}" title="编辑名称与颜色">✏️</button>
                <button class="icon-btn" data-merge-tag="${t.id}" data-cur="${escapeHtml(t.name)}" title="合并到其他标签">🔀</button>
                <button class="icon-btn" data-del-tag="${t.id}" title="删除">✕</button>
              </div>`
              )
              .join("")}
          </div>
          <div id="tag-index-detail" style="margin-top:16px"></div>
        </div>
      `;
      body.querySelectorAll("[data-view-tag]").forEach((btn) => {
        btn.onclick = () => {
          const tName = btn.dataset.viewTag;
          const g = tagGroups.get(tName);
          const out = body.querySelector("#tag-index-detail");
          if (!g) {
            out.innerHTML = `<p style="font-size:13px;color:var(--color-text-muted)">标签「${escapeHtml(tName)}」暂无关联内容</p>`;
            return;
          }
          out.innerHTML = `
            <div style="padding-top:12px;border-top:1px solid var(--color-border)">
              <h4 style="margin:0 0 8px">🏷 标签索引：${escapeHtml(tName)}</h4>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                ${g.records.map((r) => `<a href="#/notes/${r.id}" class="tag-pill" style="color:var(--color-primary)">📝 ${escapeHtml(r.title || r.record_date)}</a>`).join("")}
                ${g.articles.map((a) => `<a href="#/knowledge/${a.id}" class="tag-pill" style="color:var(--color-primary)">🧠 ${escapeHtml(a.title)}</a>`).join("")}
              </div>
            </div>
          `;
        };
      });
      body.querySelector("#add-tag-btn").onclick = async () => {
        const name = body.querySelector("#new-tag-name").value.trim();
        const color = body.querySelector("#new-tag-color").value;
        if (!name) return;
        await api.post("/knowledge/tags", { name, color });
        await refreshLookups();
        loadTab();
      };
      body.querySelectorAll("[data-edit-tag]").forEach((btn) => {
        btn.onclick = () => {
          openModal({
            title: "编辑标签",
            bodyHtml: `
              <div class="form-group"><label class="form-label">标签名称</label><input id="et-name" class="input" value="${escapeHtml(btn.dataset.cur)}" /></div>
              <div class="form-group"><label class="form-label">标签颜色</label><input id="et-color" type="color" value="${escapeHtml(btn.dataset.color)}" /></div>
            `,
            footerHtml: `<button class="btn btn-primary" id="et-save">保存</button>`,
            onMount: (box, close) => {
              box.querySelector("#et-save").onclick = async () => {
                const name = box.querySelector("#et-name").value.trim();
                const color = box.querySelector("#et-color").value;
                if (!name) return;
                await api.put(`/knowledge/tags/${btn.dataset.editTag}`, { name, color });
                close();
                await refreshLookups();
                showToast("标签已更新", "success");
                loadTab();
              };
            },
          });
        };
      });
      body.querySelectorAll("[data-merge-tag]").forEach((btn) => {
        btn.onclick = () => {
          const sourceId = Number(btn.dataset.mergeTag);
          const candidates = res.items.filter((x) => x.id !== sourceId);
          if (!candidates.length) return showToast("没有可合并的目标标签", "warning");
          openModal({
            title: `合并标签「${btn.dataset.cur}」`,
            bodyHtml: `
              <div class="form-group">
                <label class="form-label">将所有引用迁移并合并到目标标签：</label>
                <select id="mt-target" class="select">
                  ${candidates.map((c) => `<option value="${c.id}">${escapeHtml(c.name)} (${c.total_count})</option>`).join("")}
                </select>
              </div>
            `,
            footerHtml: `<button class="btn btn-primary" id="mt-ok">确认合并</button>`,
            onMount: (box, close) => {
              box.querySelector("#mt-ok").onclick = async () => {
                const targetId = box.querySelector("#mt-target").value;
                await api.del(`/knowledge/tags/${sourceId}?merge_into_id=${targetId}`);
                close();
                await refreshLookups();
                showToast("标签已合并", "success");
                loadTab();
              };
            },
          });
        };
      });
      body.querySelectorAll("[data-del-tag]").forEach((btn) => {
        btn.onclick = async () => {
          await api.del(`/knowledge/tags/${btn.dataset.delTag}`);
          await refreshLookups();
          loadTab();
        };
      });
    } else if (tab === "resolved") {
      const res = await api.get("/problems?status=resolved&page_size=50");
      body.innerHTML = res.items.length
        ? res.items
            .map(
              (p) => `
            <div class="card" style="margin-bottom:10px">
              <h4 style="margin:0 0 6px"><a href="#/problems/${p.id}">🟢 ${escapeHtml(p.title)}</a></h4>
              <p style="margin:4px 0;font-size:13px"><strong>现象：</strong>${escapeHtml(p.phenomenon)}</p>
              <p style="margin:4px 0;font-size:13px"><strong>根因：</strong>${escapeHtml(p.root_cause)}</p>
              <p style="margin:4px 0;font-size:13px"><strong>方案：</strong>${escapeHtml(p.solution)}</p>
            </div>`
            )
            .join("")
        : emptyState("🟢", "暂无已解决的问题沉淀");
    } else if (tab === "graph") {
      await renderKnowledgeGraph(body, {
        centerType,
        centerId,
        depth: 1,
        onFocusCenter: (nextType, nextId) => {
          const nextHash =
            nextType && nextId
              ? `#/knowledge/graph?center=${encodeURIComponent(`${nextType}:${nextId}`)}`
              : "#/knowledge/graph";
          if (window.location.hash !== nextHash) {
            window.location.hash = nextHash;
          } else {
            centerType = nextType || "";
            centerId = nextId || "";
            loadTab();
          }
        },
      });
    }
  }

  container.querySelectorAll("[data-ktab]").forEach((btn) => {
    btn.onclick = () => {
      tab = btn.dataset.ktab;
      if (tab !== "graph") {
        centerType = "";
        centerId = "";
      }
      page = 1;
      container.querySelectorAll("[data-ktab]").forEach((b) => b.classList.toggle("active", b === btn));
      loadTab();
    };
  });

  await loadTab();
}
