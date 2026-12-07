export function register(uiCtx) {
  async function renderRssDigest(container) {
    let feeds = [];
    let items = [];
    let selectedFeedId = "";
    let lastDigest = null;

    container.innerHTML = `
      <div class="page-header">
        <h1 class="page-title">📰 RSS 订阅与每日简报</h1>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <button class="btn btn-sm" id="rss-fetch-all-btn">🔄 拉取全部订阅</button>
          <button class="btn btn-sm btn-primary" id="rss-digest-btn">✨ 生成 AI 精选简报</button>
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
            <h3 class="card-title">
              <span>📡 已订阅源</span>
              <button class="btn btn-sm" id="rss-show-all-feeds">全部显示</button>
            </h3>
            <div id="rss-feeds-list">
              <div style="color:var(--color-text-muted);font-size:13px">加载中…</div>
            </div>
          </div>
        </div>

        <div class="rss-main-col">
          <div class="card hidden" id="rss-digest-card" style="margin-bottom:16px">
            <h3 class="card-title">
              <span>✨ 每日技术精选简报</span>
              <div style="display:flex;gap:6px;align-items:center">
                <span class="badge" id="rss-digest-mode">本地规则</span>
                <button class="btn btn-sm" id="rss-save-digest-btn">存入知识库</button>
              </div>
            </h3>
            <div class="rss-digest-body markdown-body" id="rss-digest-body"></div>
          </div>

          <div class="card">
            <h3 class="card-title">
              <span id="rss-items-heading">🗂 近期订阅文章</span>
              <span class="badge" id="rss-items-count">0 篇</span>
            </h3>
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

    function parseTags(raw) {
      return (raw || "")
        .split(/[,，]/)
        .map((s) => s.trim())
        .filter(Boolean);
    }

    function renderFeeds() {
      if (!feeds.length) {
        feedsListEl.innerHTML = `<div style="color:var(--color-text-muted);font-size:13px">还没有添加订阅源，请在上方表单添加。</div>`;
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
                <button type="button" class="rss-feed-name-btn" data-select-feed="${uiCtx.escapeHtml(f.id)}">
                  ${uiCtx.escapeHtml(f.name || f.url)}
                </button>
                <span class="badge">${Number(f.item_count || 0)} 篇</span>
              </div>
              <div class="rss-feed-url">${uiCtx.escapeHtml(f.url)}</div>
              <div class="rss-feed-meta">
                <span>${fetchedText}</span>
                <div style="display:flex;gap:4px;flex-wrap:wrap">${tagsHtml}</div>
              </div>
              ${errHtml}
              <div class="rss-feed-actions">
                <button type="button" class="btn btn-sm" data-fetch-feed="${uiCtx.escapeHtml(f.id)}">🔄 拉取</button>
                <button type="button" class="btn btn-sm btn-danger" data-del-feed="${uiCtx.escapeHtml(f.id)}">删除</button>
              </div>
            </div>
          `;
        })
        .join("");

      feedsListEl.querySelectorAll("[data-select-feed]").forEach((btn) => {
        btn.onclick = async () => {
          const fid = btn.dataset.selectFeed;
          selectedFeedId = selectedFeedId === fid ? "" : fid;
          renderFeeds();
          await loadItems();
        };
      });

      feedsListEl.querySelectorAll("[data-fetch-feed]").forEach((btn) => {
        btn.onclick = async () => {
          const fid = btn.dataset.fetchFeed;
          btn.disabled = true;
          btn.textContent = "拉取中…";
          try {
            const res = await uiCtx.api.post("fetch", { feed_id: fid });
            if ((res.failed_feeds || 0) > 0) {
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
            if (selectedFeedId === fid) selectedFeedId = "";
            uiCtx.showToast("订阅源已删除", "info");
            await refreshAll();
          } catch (err) {
            uiCtx.showToast(err.message || "删除失败", "error");
          }
        };
      });
    }

    function renderItems() {
      const activeFeed = feeds.find((f) => f.id === selectedFeedId);
      itemsHeadingEl.textContent = activeFeed
        ? `🗂 ${activeFeed.name || activeFeed.url} 的文章`
        : "🗂 近期订阅文章";
      itemsCountEl.textContent = `${items.length} 篇`;

      if (!items.length) {
        itemsListEl.innerHTML = `<div style="color:var(--color-text-muted);font-size:13px">暂无缓存文章，点击「拉取全部订阅」获取最新更新。</div>`;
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
                ${titleNode}
                <span class="badge badge-primary">${uiCtx.escapeHtml(it.feed_name || "")}</span>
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
    }

    async function loadFeeds() {
      const res = await uiCtx.api.get("feeds");
      feeds = res.items || [];
      renderFeeds();
    }

    async function loadItems() {
      const q = selectedFeedId ? `?feed_id=${encodeURIComponent(selectedFeedId)}&limit=0` : "?limit=0";
      const res = await uiCtx.api.get(`items${q}`);
      items = res.items || [];
      renderItems();
    }

    async function refreshAll() {
      await loadFeeds();
      await loadItems();
    }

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
          `，新增 ${res.new_items || 0} 篇`;
        uiCtx.showToast(msg, res.failed_feeds ? "warning" : "success");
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
