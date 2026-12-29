export function register(uiCtx) {
  async function renderRssDigest(container) {
    let feeds = [];
    let items = [];
    let selectedFeedId = "";
    let lastDigest = null;
    let feedsSeq = 0;
    let itemsSeq = 0;
    const selFeedIds = new Set();
    const selItemIds = new Set();

    container.innerHTML = `
      <div class="page-header">
        <h1 class="page-title">📰 RSS 订阅与每日简报</h1>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <button type="button" class="btn btn-sm" id="rss-fetch-all-btn">🔄 拉取全部订阅</button>
          <button type="button" class="btn btn-sm btn-primary" id="rss-digest-btn">✨ 生成 AI 精选简报</button>
          <span class="badge badge-primary">插件扩展</span>
        </div>
      </div>

      <div class="rss-layout">
        <div class="rss-sidebar-col">
          <div class="card" style="margin-bottom:16px">
            <h3 class="card-title">➕ 添加 RSS / Atom 订阅</h3>
            <form id="rss-add-form">
              <div class="form-group">
                <label class="form-label">订阅源名称（可选）</label>
                <input id="rss-feed-name" class="input" placeholder="如：Rust Blog / 阮一峰的网络日志" />
              </div>
              <div class="form-group">
                <label class="form-label">Feed URL *</label>
                <input id="rss-feed-url" class="input" required placeholder="https://example.com/feed.xml" />
              </div>
              <div class="form-group">
                <label class="form-label">默认标签（逗号分隔）</label>
                <input id="rss-feed-tags" class="input" placeholder="技术博客, AI, 后端" />
              </div>
              <button type="submit" class="btn btn-primary btn-sm" id="rss-add-btn">添加订阅源</button>
            </form>
          </div>

          <div class="card">
            <h3 class="card-title" style="flex-wrap:wrap;gap:8px">
              <span>📡 已订阅源</span>
              <button type="button" class="btn btn-sm" id="rss-show-all-feeds">全部显示</button>
            </h3>
            <div class="rss-batch-bar">
              <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
                <input type="checkbox" id="rss-feed-sel-all" /> 全选 (<span id="rss-feed-sel-cnt">0</span>)
              </label>
              <button type="button" class="btn btn-sm btn-danger" id="rss-feed-batch-del" disabled>🗑️ 批量删除</button>
            </div>
            <div id="rss-feeds-list">
              <div style="color:var(--color-text-muted);font-size:13px">加载中…</div>
            </div>
          </div>
        </div>

        <div class="rss-main-col">
          <div class="card hidden" id="rss-digest-card" style="margin-bottom:16px">
            <h3 class="card-title" style="flex-wrap:wrap;gap:8px">
              <span>✨ 每日技术精选简报</span>
              <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
                <span class="badge" id="rss-digest-mode">本地规则</span>
                <button type="button" class="btn btn-sm" id="rss-save-digest-btn">存入知识库</button>
              </div>
            </h3>
            <div class="rss-digest-body markdown-body" id="rss-digest-body"></div>
          </div>

          <div class="card">
            <h3 class="card-title" style="flex-wrap:wrap;gap:8px">
              <span id="rss-items-heading">🗂 近期订阅文章</span>
              <span class="badge" id="rss-items-count">0 篇</span>
            </h3>
            <div class="rss-filter-bar">
              <input id="rss-search-q" type="search" class="input" style="flex:1 1 200px" placeholder="搜索文章标题、摘要、订阅源或标签…" />
            </div>
            <div class="rss-batch-bar">
              <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
                <input type="checkbox" id="rss-item-sel-all" /> 全选 (<span id="rss-item-sel-cnt">0</span>)
              </label>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                <button type="button" class="btn btn-sm btn-primary" id="rss-item-batch-save" disabled>🧠 批量存入知识库</button>
                <button type="button" class="btn btn-sm btn-danger" id="rss-item-batch-del" disabled>🗑️ 批量移除</button>
              </div>
            </div>
            <div id="rss-items-list">
              <div style="color:var(--color-text-muted);font-size:13px">暂无订阅文章</div>
            </div>
          </div>
        </div>
      </div>
    `;

    const feedsListEl = container.querySelector("#rss-feeds-list");
    const itemsListEl = container.querySelector("#rss-items-list");
    const itemsHeadingEl = container.querySelector("#rss-items-heading");
    const itemsCountEl = container.querySelector("#rss-items-count");
    const digestCardEl = container.querySelector("#rss-digest-card");
    const digestBodyEl = container.querySelector("#rss-digest-body");
    const digestModeEl = container.querySelector("#rss-digest-mode");

    const feedSelAllEl = container.querySelector("#rss-feed-sel-all");
    const feedSelCntEl = container.querySelector("#rss-feed-sel-cnt");
    const feedBatchDelBtn = container.querySelector("#rss-feed-batch-del");
    const searchQEl = container.querySelector("#rss-search-q");
    const itemSelAllEl = container.querySelector("#rss-item-sel-all");
    const itemSelCntEl = container.querySelector("#rss-item-sel-cnt");
    const itemBatchSaveBtn = container.querySelector("#rss-item-batch-save");
    const itemBatchDelBtn = container.querySelector("#rss-item-batch-del");

    function parseTags(raw) {
      return (raw || "")
        .split(/[,，]/)
        .map((s) => s.trim())
        .filter(Boolean);
    }

    function syncBatchUi() {
      const fIds = feeds.map((f) => f.id);
      const fChk = fIds.filter((id) => selFeedIds.has(id)).length;
      feedSelCntEl.textContent = String(selFeedIds.size);
      feedBatchDelBtn.disabled = selFeedIds.size === 0;
      feedSelAllEl.checked = fIds.length > 0 && fChk === fIds.length;
      feedSelAllEl.indeterminate = fChk > 0 && fChk < fIds.length;

      const iIds = items.map((it) => it.id);
      const iChk = iIds.filter((id) => selItemIds.has(id)).length;
      itemSelCntEl.textContent = String(selItemIds.size);
      itemBatchSaveBtn.disabled = selItemIds.size === 0;
      itemBatchDelBtn.disabled = selItemIds.size === 0;
      itemSelAllEl.checked = iIds.length > 0 && iChk === iIds.length;
      itemSelAllEl.indeterminate = iChk > 0 && iChk < iIds.length;
    }

    function openEditFeedModal(feed) {
      uiCtx.openModal({
        title: `✏️ 编辑订阅源：${feed.name || feed.url}`,
        bodyHtml: `
          <div class="form-group">
            <label class="form-label">订阅源名称</label>
            <input id="rss-ef-name" class="input" value="${uiCtx.escapeHtml(feed.name || "")}" />
          </div>
          <div class="form-group">
            <label class="form-label">Feed URL *</label>
            <input id="rss-ef-url" class="input" value="${uiCtx.escapeHtml(feed.url || "")}" />
          </div>
          <div class="form-group">
            <label class="form-label">默认标签（逗号分隔）</label>
            <input id="rss-ef-tags" class="input" value="${uiCtx.escapeHtml((feed.tags || []).join(", "))}" />
          </div>
        `,
        footerHtml: `<button type="button" class="btn" id="rss-ef-cancel">取消</button><button type="button" class="btn btn-primary" id="rss-ef-save">保存修改</button>`,
        onMount: (box, close) => {
          box.querySelector("#rss-ef-cancel").onclick = close;
          const saveBtn = box.querySelector("#rss-ef-save");
          saveBtn.onclick = async () => {
            const url = box.querySelector("#rss-ef-url").value.trim();
            if (!url) {
              uiCtx.showToast("Feed URL 不能为空", "warning");
              return;
            }
            saveBtn.disabled = true;
            try {
              await uiCtx.api.patch(`feeds/${encodeURIComponent(feed.id)}`, {
                name: box.querySelector("#rss-ef-name").value.trim(),
                url,
                tags: parseTags(box.querySelector("#rss-ef-tags").value),
              });
              close();
              uiCtx.showToast("订阅源已更新", "success");
              await refreshAll();
            } catch (err) {
              uiCtx.showToast(err.message || "更新订阅源失败", "error");
            } finally {
              saveBtn.disabled = false;
            }
          };
        },
      });
    }

    function renderFeeds() {
      if (!feeds.length) {
        feedsListEl.innerHTML = `<div style="color:var(--color-text-muted);font-size:13px">还没有添加订阅源，请在上方表单添加。</div>`;
        syncBatchUi();
        return;
      }
      feedsListEl.innerHTML = feeds
        .map((f) => {
          const isActive = selectedFeedId === f.id;
          const tagsHtml = (f.tags || [])
            .map((t) => `<span class="badge">${uiCtx.escapeHtml(t)}</span>`)
            .join(" ");
          const errHtml = f.last_error
            ? `<div class="rss-feed-error">⚠️ ${uiCtx.escapeHtml(f.last_error)}</div>`
            : "";
          const fetchedText = f.last_fetched_at
            ? `上次拉取：${uiCtx.escapeHtml(uiCtx.formatTimeShort(f.last_fetched_at))}`
            : "尚未拉取";
          return `
            <div class="rss-feed-item ${isActive ? "active" : ""}">
              <div class="rss-feed-head">
                <input type="checkbox" class="rss-feed-cb" data-fid="${uiCtx.escapeHtml(f.id)}" ${selFeedIds.has(f.id) ? "checked" : ""} aria-label="选择 ${uiCtx.escapeHtml(f.name || f.url)}" />
                <button type="button" class="rss-feed-name-btn" data-select-feed="${uiCtx.escapeHtml(f.id)}">
                  ${uiCtx.escapeHtml(f.name || f.url)}
                </button>
                <span class="badge" style="flex-shrink:0">${Number(f.item_count || 0)} 篇</span>
              </div>
              <div class="rss-feed-url">${uiCtx.escapeHtml(f.url)}</div>
              <div class="rss-feed-meta">
                <span>${fetchedText}</span>
                <div style="display:flex;gap:4px;flex-wrap:wrap">${tagsHtml}</div>
              </div>
              ${errHtml}
              <div class="rss-feed-actions">
                <button type="button" class="btn btn-sm" data-fetch-feed="${uiCtx.escapeHtml(f.id)}">🔄 拉取</button>
                <button type="button" class="btn btn-sm" data-edit-feed="${uiCtx.escapeHtml(f.id)}">✏️ 编辑</button>
                <button type="button" class="btn btn-sm btn-danger" data-del-feed="${uiCtx.escapeHtml(f.id)}">删除</button>
              </div>
            </div>
          `;
        })
        .join("");

      feedsListEl.querySelectorAll(".rss-feed-cb").forEach((cb) => {
        cb.onchange = () => {
          if (cb.checked) selFeedIds.add(cb.dataset.fid);
          else selFeedIds.delete(cb.dataset.fid);
          syncBatchUi();
        };
      });

      feedsListEl.querySelectorAll("[data-select-feed]").forEach((btn) => {
        btn.onclick = async () => {
          const fid = btn.dataset.selectFeed;
          selectedFeedId = selectedFeedId === fid ? "" : fid;
          renderFeeds();
          await loadItems();
        };
      });

      feedsListEl.querySelectorAll("[data-edit-feed]").forEach((btn) => {
        btn.onclick = () => {
          const target = feeds.find((f) => f.id === btn.dataset.editFeed);
          if (target) openEditFeedModal(target);
        };
      });

      feedsListEl.querySelectorAll("[data-fetch-feed]").forEach((btn) => {
        btn.onclick = async () => {
          const fid = btn.dataset.fetchFeed;
          btn.disabled = true;
          btn.textContent = "拉取中…";
          try {
            const res = await uiCtx.api.post("fetch", { feed_id: fid });
            if (res.discarded_feeds) {
              uiCtx.showToast("订阅已变更或有更新的拉取请求，本次结果已忽略", "warning");
            } else if ((res.failed_feeds || 0) > 0) {
              const errMsg = res.errors?.[0]?.error || "部分拉取失败";
              uiCtx.showToast(`拉取失败：${errMsg}`, "warning");
            } else {
              uiCtx.showToast(`拉取成功，新增 ${res.new_items || 0} 篇文章`, "success");
            }
            await refreshAll();
          } catch (err) {
            uiCtx.showToast(err.message || "拉取订阅失败", "error");
          } finally {
            btn.disabled = false;
            btn.textContent = "🔄 拉取";
          }
        };
      });

      feedsListEl.querySelectorAll("[data-del-feed]").forEach((btn) => {
        btn.onclick = async () => {
          const fid = btn.dataset.delFeed;
          const ok = await uiCtx.confirmDialog({
            title: "删除订阅源",
            message: "确定删除该订阅源及其缓存文章吗？",
            confirmText: "确认删除",
            dangerLevel: "high",
          });
          if (!ok) return;
          try {
            await uiCtx.api.del(`feeds/${encodeURIComponent(fid)}`);
            selFeedIds.delete(fid);
            if (selectedFeedId === fid) selectedFeedId = "";
            uiCtx.showToast("订阅源已删除", "info");
            await refreshAll();
          } catch (err) {
            uiCtx.showToast(err.message || "删除失败", "error");
          }
        };
      });
      syncBatchUi();
    }

    function renderItems() {
      const activeFeed = feeds.find((f) => f.id === selectedFeedId);
      itemsHeadingEl.textContent = activeFeed
        ? `🗂 ${activeFeed.name || activeFeed.url} 的文章`
        : "🗂 近期订阅文章";
      itemsCountEl.textContent = `${items.length} 篇`;

      if (!items.length) {
        itemsListEl.innerHTML = `<div style="color:var(--color-text-muted);font-size:13px">${searchQEl.value.trim() ? "无匹配订阅文章" : "暂无缓存文章，点击「拉取全部订阅」获取最新更新。"}</div>`;
        syncBatchUi();
        return;
      }

      itemsListEl.innerHTML = items
        .map((it) => {
          const safeLink = (it.link || "").trim();
          const titleNode = safeLink
            ? `<a class="rss-item-title" href="${uiCtx.escapeHtml(safeLink)}" target="_blank" rel="noopener noreferrer">${uiCtx.escapeHtml(it.title)}</a>`
            : `<span class="rss-item-title">${uiCtx.escapeHtml(it.title)}</span>`;
          const tagsHtml = (it.tags || [])
            .map((t) => `<span class="badge">${uiCtx.escapeHtml(t)}</span>`)
            .join(" ");
          const pubText = it.published || uiCtx.formatTimeShort(it.fetched_at) || "";
          const clipBtn = safeLink
            ? `<button type="button" class="btn btn-sm" data-clip-url="${uiCtx.escapeHtml(safeLink)}">✂️ 用网页剪藏深读</button>`
            : "";
          return `
            <article class="rss-article-item">
              <div class="rss-article-header">
                <div style="display:flex;align-items:flex-start;gap:8px;min-width:0;flex:1">
                  <input type="checkbox" class="rss-item-cb" data-iid="${uiCtx.escapeHtml(it.id)}" ${selItemIds.has(it.id) ? "checked" : ""} aria-label="选择 ${uiCtx.escapeHtml(it.title)}" />
                  ${titleNode}
                </div>
                <span class="badge badge-primary" style="flex-shrink:0">${uiCtx.escapeHtml(it.feed_name || "")}</span>
              </div>
              <div class="rss-article-meta">
                <span>${uiCtx.escapeHtml(pubText)}</span>
                <div style="display:flex;gap:4px;flex-wrap:wrap">${tagsHtml}</div>
              </div>
              ${it.summary ? `<p class="rss-article-summary">${uiCtx.escapeHtml(it.summary)}</p>` : ""}
              <div class="rss-article-actions">
                <button type="button" class="btn btn-sm btn-primary" data-save-item="${uiCtx.escapeHtml(it.id)}">🧠 存入知识库</button>
                ${clipBtn}
              </div>
            </article>
          `;
        })
        .join("");

      itemsListEl.querySelectorAll(".rss-item-cb").forEach((cb) => {
        cb.onchange = () => {
          if (cb.checked) selItemIds.add(cb.dataset.iid);
          else selItemIds.delete(cb.dataset.iid);
          syncBatchUi();
        };
      });

      itemsListEl.querySelectorAll("[data-save-item]").forEach((btn) => {
        btn.onclick = async () => {
          const itemId = btn.dataset.saveItem;
          const item = items.find((x) => x.id === itemId);
          if (!item) return;
          btn.disabled = true;
          btn.textContent = "保存中…";
          try {
            await uiCtx.api.post("save-item", {
              title: item.title,
              link: item.link || "",
              summary: item.summary || "",
              tags: item.tags || [],
              reading_status: "unread",
              feed_name: item.feed_name || "",
              published: item.published || "",
            });
            uiCtx.showToast("已存入知识库（未读）", "success");
            btn.textContent = "✅ 已存入知识库";
          } catch (err) {
            uiCtx.showToast(err.message || "保存失败", "error");
            btn.disabled = false;
            btn.textContent = "🧠 存入知识库";
          }
        };
      });

      itemsListEl.querySelectorAll("[data-clip-url]").forEach((btn) => {
        btn.onclick = () => {
          const url = btn.dataset.clipUrl || "";
          if (!url) return;
          window.location.hash = `#/clipper?url=${encodeURIComponent(url)}`;
        };
      });
      syncBatchUi();
    }

    async function loadFeeds() {
      const seq = ++feedsSeq;
      try {
        const res = await uiCtx.api.get("feeds");
        if (seq !== feedsSeq) return;
        feeds = res.items || [];
        if (selectedFeedId && !feeds.some((f) => f.id === selectedFeedId)) selectedFeedId = "";
        renderFeeds();
      } catch (err) {
        if (seq !== feedsSeq) return;
        uiCtx.showToast(err.message || "加载订阅源失败", "error");
        feedsListEl.innerHTML = `<div style="color:var(--color-danger);font-size:13px">加载失败：${uiCtx.escapeHtml(err.message || "未知错误")}</div>`;
      }
    }

    async function loadItems() {
      const seq = ++itemsSeq;
      const qs = new URLSearchParams();
      if (selectedFeedId) qs.set("feed_id", selectedFeedId);
      if (searchQEl.value.trim()) qs.set("q", searchQEl.value.trim());
      try {
        const extra = qs.toString();
        const res = await uiCtx.api.get(`items?limit=0${extra ? "&" + extra : ""}`);
        if (seq !== itemsSeq) return;
        items = res.items || [];
        renderItems();
      } catch (err) {
        if (seq !== itemsSeq) return;
        uiCtx.showToast(err.message || "加载订阅文章失败", "error");
        itemsListEl.innerHTML = `<div style="color:var(--color-danger);font-size:13px">加载失败：${uiCtx.escapeHtml(err.message || "未知错误")}</div>`;
      }
    }

    async function refreshAll() {
      await loadFeeds();
      await loadItems();
    }

    searchQEl.oninput = () => loadItems();

    feedSelAllEl.onchange = () => {
      feeds.forEach((f) => {
        if (feedSelAllEl.checked) selFeedIds.add(f.id);
        else selFeedIds.delete(f.id);
      });
      renderFeeds();
    };
    feedBatchDelBtn.onclick = async () => {
      const ids = Array.from(selFeedIds);
      if (!ids.length) return;
      const ok = await uiCtx.confirmDialog({
        title: "批量删除订阅源",
        message: `确认永久删除选中的 ${ids.length} 个订阅源及其缓存文章？`,
        confirmText: `确认删除 (${ids.length})`,
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        const res = await uiCtx.api.post("feeds/batch", { ids, action: "delete" });
        if (selectedFeedId && selFeedIds.has(selectedFeedId)) selectedFeedId = "";
        selFeedIds.clear();
        uiCtx.showToast(`已删除 ${res.deleted || 0} 个订阅源`, "success");
        await refreshAll();
      } catch (err) {
        uiCtx.showToast(err.message || "批量删除失败", "error");
      }
    };

    itemSelAllEl.onchange = () => {
      items.forEach((it) => {
        if (itemSelAllEl.checked) selItemIds.add(it.id);
        else selItemIds.delete(it.id);
      });
      renderItems();
    };
    itemBatchSaveBtn.onclick = async () => {
      const ids = Array.from(selItemIds);
      if (!ids.length) return;
      itemBatchSaveBtn.disabled = true;
      try {
        const res = await uiCtx.api.post("items/batch", { ids, action: "save_knowledge" });
        selItemIds.clear();
        uiCtx.showToast(`已批量存入 ${res.affected || 0} 篇到知识库`, "success");
        await uiCtx.refreshLookups?.();
        renderItems();
      } catch (err) {
        uiCtx.showToast(err.message || "批量存库失败", "error");
        syncBatchUi();
      }
    };
    itemBatchDelBtn.onclick = async () => {
      const ids = Array.from(selItemIds);
      if (!ids.length) return;
      const ok = await uiCtx.confirmDialog({
        title: "批量移除订阅文章",
        message: `确认从缓存列表移除选中的 ${ids.length} 篇文章？`,
        confirmText: `确认移除 (${ids.length})`,
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        const res = await uiCtx.api.post("items/batch", { ids, action: "delete" });
        selItemIds.clear();
        uiCtx.showToast(`已移除 ${res.affected || 0} 篇文章`, "success");
        await refreshAll();
      } catch (err) {
        uiCtx.showToast(err.message || "批量移除失败", "error");
      }
    };

    container.querySelector("#rss-add-form").onsubmit = async (e) => {
      e.preventDefault();
      const nameEl = container.querySelector("#rss-feed-name");
      const urlEl = container.querySelector("#rss-feed-url");
      const tagsEl = container.querySelector("#rss-feed-tags");
      const addBtn = container.querySelector("#rss-add-btn");
      addBtn.disabled = true;
      try {
        await uiCtx.api.post("feeds", {
          name: nameEl.value.trim(),
          url: urlEl.value.trim(),
          tags: parseTags(tagsEl.value),
        });
        nameEl.value = "";
        urlEl.value = "";
        tagsEl.value = "";
        uiCtx.showToast("订阅源添加成功", "success");
        await refreshAll();
      } catch (err) {
        uiCtx.showToast(err.message || "添加订阅源失败", "error");
      } finally {
        addBtn.disabled = false;
      }
    };

    container.querySelector("#rss-show-all-feeds").onclick = async () => {
      selectedFeedId = "";
      renderFeeds();
      await loadItems();
    };

    container.querySelector("#rss-fetch-all-btn").onclick = async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      btn.textContent = "🔄 拉取中…";
      try {
        const res = await uiCtx.api.post("fetch", {});
        const msg =
          `拉取完成：成功 ${res.fetched_feeds || 0} 个源` +
          (res.failed_feeds ? `，失败 ${res.failed_feeds} 个` : "") +
          (res.discarded_feeds ? `，忽略过期结果 ${res.discarded_feeds} 个` : "") +
          `，新增 ${res.new_items || 0} 篇`;
        uiCtx.showToast(msg, res.failed_feeds || res.discarded_feeds ? "warning" : "success");
        await refreshAll();
      } catch (err) {
        uiCtx.showToast(err.message || "批量拉取失败", "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "🔄 拉取全部订阅";
      }
    };

    container.querySelector("#rss-digest-btn").onclick = async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      btn.textContent = "✨ 生成中…";
      try {
        const res = await uiCtx.api.post("summarize-digest", {
          feed_id: selectedFeedId || null,
        });
        lastDigest = res;
        digestCardEl.classList.remove("hidden");
        digestModeEl.textContent = res.used_ai ? "DeepSeek AI 提炼" : "本地规则简报";
        digestBodyEl.innerHTML = uiCtx.renderSafeMarkdown(res.digest_markdown || "");
        uiCtx.showToast(res.used_ai ? "AI 精选简报已生成" : "已生成本地精选简报", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "生成简报失败", "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "✨ 生成 AI 精选简报";
      }
    };

    container.querySelector("#rss-save-digest-btn").onclick = async () => {
      if (!lastDigest?.digest_markdown) return;
      const now = new Date();
      const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
      try {
        await uiCtx.api.post("save-item", {
          title: `${today} RSS 技术订阅精选简报`,
          link: "",
          summary: lastDigest.digest_markdown,
          tags: ["RSS简报", "每日技术"],
          reading_status: "read",
        });
        uiCtx.showToast("简报已存入知识库", "success");
      } catch (err) {
        uiCtx.showToast(err.message || "存入知识库失败", "error");
      }
    };

    await refreshAll();
  }

  uiCtx.registerRoute("rss-digest", {
    label: "RSS 简报",
    icon: "📰",
    render: renderRssDigest,
  });

  uiCtx.registerDashboardWidget({
    id: "rss-digest-latest",
    title: "📰 RSS 技术简报",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">加载中…</div>`;
      try {
        const res = await uiCtx.api.get("items");
        const items = (res.items || []).slice(0, 2);
        const listHtml = items.length
          ? items
              .map(
                (it) => `<div style="font-size:12px;padding:3px 0;border-bottom:1px solid var(--color-border)">
                  <strong>${uiCtx.escapeHtml(it.title || "")}</strong>
                </div>`
              )
              .join("")
          : `<div style="font-size:12px;color:var(--color-text-muted)">暂未拉取订阅文章</div>`;
        el.innerHTML = `
          <div style="font-size:13px;margin-bottom:8px">已抓取订阅条目：<strong>${res.total || 0}</strong></div>
          ${listHtml}
          <div style="margin-top:10px"><a href="#/rss-digest" class="btn btn-sm btn-primary">阅读简报与配置订阅 →</a></div>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      }
    },
  });
}
