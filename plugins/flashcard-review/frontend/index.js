export function register(uiCtx) {
  async function renderFlashcardReview(container) {
    let cards = [];
    let stats = { total_articles: 0, due_count: 0, reviewed_today: 0, mastered_count: 0 };
    let currentIndex = 0;
    let currentQuiz = null;
    let revealed = false;
    let showHint = false;

    container.innerHTML = `
      <div class="page-header">
        <h1 class="page-title">📇 知识闪卡间隔回顾</h1>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <button type="button" class="btn btn-sm" id="fc-progress-btn">🗂️ 进度管理</button>
          <button type="button" class="btn btn-sm" id="fc-reload-btn">🔄 刷新待复习队列</button>
          <span class="badge badge-primary">SM-2 记忆曲线</span>
        </div>
      </div>

      <div class="fc-filter-bar">
        <input id="fc-filter-q" type="search" class="input" placeholder="按标题、项目或标签过滤复习队列…" />
        <select id="fc-filter-type" class="select select-sm">
          <option value="">全部知识类型</option>
          <option value="article">技术文章 (article)</option>
          <option value="memory">长期记忆 (memory)</option>
        </select>
      </div>

      <div class="fc-stats-grid" id="fc-stats-grid">
        <div class="card fc-stat-card">
          <div class="fc-stat-label">待复习</div>
          <div class="fc-stat-value" id="fc-stat-due">-</div>
        </div>
        <div class="card fc-stat-card">
          <div class="fc-stat-label">今日已刷</div>
          <div class="fc-stat-value" id="fc-stat-today">-</div>
        </div>
        <div class="card fc-stat-card">
          <div class="fc-stat-label">已掌握</div>
          <div class="fc-stat-value" id="fc-stat-mastered">-</div>
        </div>
        <div class="card fc-stat-card">
          <div class="fc-stat-label">知识库总数</div>
          <div class="fc-stat-value" id="fc-stat-total">-</div>
        </div>
      </div>

      <div id="fc-stage">
        <div class="card"><div style="color:var(--color-text-muted);font-size:13px">正在加载待复习卡片…</div></div>
      </div>
    `;

    const statDueEl = container.querySelector("#fc-stat-due");
    const statTodayEl = container.querySelector("#fc-stat-today");
    const statMasteredEl = container.querySelector("#fc-stat-mastered");
    const statTotalEl = container.querySelector("#fc-stat-total");
    const stageEl = container.querySelector("#fc-stage");

    function renderStats() {
      statDueEl.textContent = String(stats.due_count ?? 0);
      statTodayEl.textContent = String(stats.reviewed_today ?? 0);
      statMasteredEl.textContent = String(stats.mastered_count ?? 0);
      statTotalEl.textContent = String(stats.total_articles ?? 0);
    }

    async function loadQuizForCurrent(forceAi = null) {
      const card = cards[currentIndex];
      if (!card) return;
      currentQuiz = null;
      revealed = false;
      showHint = false;
      renderStage(true);
      try {
        currentQuiz = await uiCtx.api.post("quiz", {
          article_id: card.article_id,
          use_ai: forceAi,
        });
      } catch (err) {
        currentQuiz = {
          question: `请回忆《${card.title}》的核心概念与实践要点？`,
          hint: "加载自测题失败：" + (err.message || "未知错误"),
          key_points: ["点击标题可前往知识库查看原文。"],
          answer_preview: "",
          used_ai: false,
        };
      }
      renderStage(false);
    }

    function renderStage(loadingQuiz = false) {
      if (!cards.length || currentIndex >= cards.length) {
        const emptyMsg =
          stats.total_articles === 0
            ? "知识库中还没有文章或长期记忆，先去记录或剪藏一篇吧！"
            : "太棒了！今日到期的知识卡片已全部复习完毕 🎉";
        stageEl.innerHTML = `
          <div class="card fc-empty-card">
            <div style="font-size:36px;margin-bottom:8px">${stats.total_articles === 0 ? "📚" : "🎉"}</div>
            <h3 style="margin:0 0 8px 0">${uiCtx.escapeHtml(emptyMsg)}</h3>
            <p style="font-size:13px;color:var(--color-text-secondary);margin:0 0 16px 0">
              SM-2 算法会根据你的掌握程度自动安排下次复习时间，避免无效重复。
            </p>
            <div style="display:flex;gap:8px;justify-content:center;flex-wrap:wrap">
              <a class="btn btn-primary btn-sm" href="#/knowledge">前往知识库</a>
              <button class="btn btn-sm" id="fc-empty-reload">重新检查队列</button>
            </div>
          </div>
        `;
        stageEl.querySelector("#fc-empty-reload").onclick = loadDueCards;
        return;
      }

      const card = cards[currentIndex];
      const tagsHtml = (card.tags || [])
        .map((t) => `<span class="badge">${uiCtx.escapeHtml(t)}</span>`)
        .join(" ");
      const typeLabel = card.type === "memory" ? "长期记忆" : "技术文章";
      const sm2Label = card.is_new
        ? "新卡片"
        : `已复习 ${card.repetitions} 次 · 间隔 ${card.interval_days} 天 · EF ${Number(card.ease_factor || 2.5).toFixed(2)}`;

      const quizQuestion = loadingQuiz
        ? "正在生成自测问题…"
        : currentQuiz?.question || `请回忆《${card.title}》的核心内容。`;
      const quizHint = currentQuiz?.hint || "";
      const keyPointsHtml = (currentQuiz?.key_points || [])
        .map((pt) => `<li>${uiCtx.escapeHtml(pt)}</li>`)
        .join("");
      const answerHtml = currentQuiz?.answer_preview
        ? uiCtx.renderSafeMarkdown(currentQuiz.answer_preview)
        : `<p style="color:var(--color-text-muted);font-size:13px">该文档正文为空，可点击上方标题补充内容。</p>`;

      stageEl.innerHTML = `
        <div class="card fc-flashcard">
          <div class="fc-card-topbar">
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
              <span class="badge badge-primary">卡片 ${currentIndex + 1} / ${cards.length}</span>
              <span class="badge">${uiCtx.escapeHtml(typeLabel)}</span>
              ${card.project_name ? `<span class="badge">📁 ${uiCtx.escapeHtml(card.project_name)}</span>` : ""}
              ${tagsHtml}
            </div>
            <span class="fc-sm2-meta">${uiCtx.escapeHtml(sm2Label)}</span>
          </div>

          <h2 class="fc-card-title">
            <a href="#/knowledge/${uiCtx.escapeHtml(card.article_id)}">${uiCtx.escapeHtml(card.title)}</a>
          </h2>

          <div class="fc-question-box">
            <div class="fc-question-head">
              <span>❓ 主动回忆自测题</span>
              <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
                ${currentQuiz ? `<span class="badge">${currentQuiz.used_ai ? "DeepSeek 出题" : "本地提炼"}</span>` : ""}
                <button type="button" class="btn btn-sm" id="fc-hint-btn" ${loadingQuiz ? "disabled" : ""}>💡 ${showHint ? "隐藏提示" : "看点提示"}</button>
                <button type="button" class="btn btn-sm" id="fc-requiz-btn" ${loadingQuiz ? "disabled" : ""}>🎲 换一题</button>
              </div>
            </div>
            <div class="fc-question-text">${uiCtx.escapeHtml(quizQuestion)}</div>
            ${showHint && quizHint ? `<div class="fc-hint-box">💡 ${uiCtx.escapeHtml(quizHint)}</div>` : ""}
          </div>

          ${
            !revealed
              ? `
                <div class="fc-reveal-bar">
                  <button type="button" class="btn btn-primary" id="fc-reveal-btn" ${loadingQuiz ? "disabled" : ""}>👁️ 显示原文答案与要点</button>
                </div>
              `
              : `
                <div class="fc-answer-panel">
                  <h4 style="margin:0 0 8px 0">📌 核心要点</h4>
                  <ul class="fc-keypoints-list">${keyPointsHtml}</ul>
                  <h4 style="margin:14px 0 8px 0">📖 原文参考</h4>
                  <div class="fc-answer-markdown markdown-body">${answerHtml}</div>
                </div>

                <div class="fc-grade-bar">
                  <div style="font-size:12px;color:var(--color-text-secondary);margin-bottom:8px">
                    根据回忆顺畅度评分，系统将按 SM-2 曲线安排下次复习：
                  </div>
                  <div class="fc-grade-buttons">
                    <button type="button" class="btn btn-sm fc-grade-0" data-grade="0">😵 忘记 (重学)</button>
                    <button type="button" class="btn btn-sm fc-grade-3" data-grade="3">🤔 模糊 (短期)</button>
                    <button type="button" class="btn btn-sm fc-grade-4" data-grade="4">🙂 熟悉 (递增)</button>
                    <button type="button" class="btn btn-sm fc-grade-5" data-grade="5">⚡ 秒懂 (长间隔)</button>
                  </div>
                </div>
              `
          }
        </div>
      `;

      stageEl.querySelector("#fc-hint-btn")?.addEventListener("click", () => {
        showHint = !showHint;
        renderStage(false);
      });

      stageEl.querySelector("#fc-requiz-btn")?.addEventListener("click", () => {
        loadQuizForCurrent(null);
      });

      stageEl.querySelector("#fc-reveal-btn")?.addEventListener("click", () => {
        revealed = true;
        renderStage(false);
      });

      stageEl.querySelectorAll("[data-grade]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const quality = Number(btn.dataset.grade);
          stageEl.querySelectorAll("[data-grade]").forEach((b) => {
            b.disabled = true;
          });
          try {
            const res = await uiCtx.api.post("grade", {
              article_id: card.article_id,
              quality,
            });
            uiCtx.showToast(
              `已记录！下次复习：${res.due_date}（间隔 ${res.interval_days} 天）`,
              "success"
            );
            currentIndex += 1;
            if (currentIndex < cards.length) {
              stats.due_count = Math.max(0, (stats.due_count || 1) - 1);
              stats.reviewed_today = (stats.reviewed_today || 0) + 1;
              renderStats();
              await loadQuizForCurrent(null);
            } else {
              await loadDueCards();
            }
          } catch (err) {
            uiCtx.showToast(err.message || "提交评分失败", "error");
            stageEl.querySelectorAll("[data-grade]").forEach((b) => {
              b.disabled = false;
            });
          }
        });
      });
    }

    const filterQEl = container.querySelector("#fc-filter-q");
    const filterTypeEl = container.querySelector("#fc-filter-type");

    async function loadDueCards() {
      const qs = new URLSearchParams();
      if (filterQEl?.value.trim()) qs.set("q", filterQEl.value.trim());
      if (filterTypeEl?.value) qs.set("art_type", filterTypeEl.value);
      const qStr = qs.toString();
      try {
        const res = await uiCtx.api.get(qStr ? `due?${qStr}` : "due");
        cards = res.cards || [];
        stats = res.stats || stats;
        currentIndex = 0;
        currentQuiz = null;
        revealed = false;
        showHint = false;
        renderStats();
        if (cards.length > 0) {
          await loadQuizForCurrent(null);
        } else {
          renderStage(false);
        }
      } catch (err) {
        stageEl.innerHTML = `<div class="card" style="color:var(--color-danger)">${uiCtx.escapeHtml(err.message || "加载闪卡队列失败")}</div>`;
      }
    }

    filterQEl.oninput = () => loadDueCards();
    filterTypeEl.onchange = () => loadDueCards();

    container.querySelector("#fc-progress-btn").onclick = async () => {
      try {
        const res = await uiCtx.api.get("progress");
        const pItems = res.items || [];
        const sel = new Set();
        uiCtx.openModal({
          title: `🗂️ SM-2 复习进度管理 (${pItems.length})`,
          bodyHtml: pItems.length
            ? `
              <div style="font-size:12px;color:var(--color-text-muted);margin-bottom:8px">勾选卡片可批量重置间隔记忆状态，使其立即重新进入待复习队列。</div>
              <div style="max-height:280px;overflow-y:auto">
                ${pItems
                  .map(
                    (p) => `
                  <label style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;padding:6px 0;border-bottom:1px solid var(--color-border);font-size:12.5px;cursor:pointer">
                    <span style="display:inline-flex;align-items:center;gap:6px">
                      <input type="checkbox" class="fc-prog-cb" data-aid="${uiCtx.escapeHtml(p.article_id)}" />
                      <code>${uiCtx.escapeHtml(String(p.article_id).slice(0, 8))}</code>
                    </span>
                    <span style="color:var(--color-text-secondary)">复习 ${p.repetitions || 0} 次 · 下次 ${uiCtx.escapeHtml(p.due_date || "-")}</span>
                  </label>`
                  )
                  .join("")}
              </div>
            `
            : `<div style="font-size:13px;color:var(--color-text-muted)">暂无已记录的 SM-2 复习进度。</div>`,
          footerHtml: `
            <button type="button" class="btn" id="fc-prog-close">关闭</button>
            ${pItems.length ? `<button type="button" class="btn btn-sm" id="fc-prog-reset-sel">重置选中</button><button type="button" class="btn btn-sm btn-danger" id="fc-prog-reset-all">全部重置</button>` : ""}
          `,
          onMount: (box, close) => {
            box.querySelector("#fc-prog-close").onclick = close;
            box.querySelectorAll(".fc-prog-cb").forEach((cb) => {
              cb.onchange = () => {
                if (cb.checked) sel.add(cb.dataset.aid);
                else sel.delete(cb.dataset.aid);
              };
            });
            box.querySelector("#fc-prog-reset-sel")?.addEventListener("click", async () => {
              if (!sel.size) {
                uiCtx.showToast("请先勾选需要重置的卡片", "warning");
                return;
              }
              await uiCtx.api.post("progress/reset", { article_ids: Array.from(sel), reset_all: false });
              uiCtx.showToast("已重置选中卡片进度", "success");
              close();
              await loadDueCards();
            });
            box.querySelector("#fc-prog-reset-all")?.addEventListener("click", async () => {
              const ok = await uiCtx.confirmDialog({
                title: "重置全部闪卡进度",
                message: "确认清空所有卡片的 SM-2 间隔重复记忆状态？",
                confirmText: "确认重置",
                dangerLevel: "medium",
              });
              if (!ok) return;
              await uiCtx.api.post("progress/reset", { reset_all: true });
              uiCtx.showToast("已重置全部闪卡进度", "info");
              close();
              await loadDueCards();
            });
          },
        });
      } catch (err) {
        uiCtx.showToast(err.message || "加载复习进度失败", "error");
      }
    };

    container.querySelector("#fc-reload-btn").onclick = loadDueCards;
    await loadDueCards();
  }

  uiCtx.registerRoute("flashcard-review", {
    label: "闪卡回顾",
    icon: "📇",
    render: renderFlashcardReview,
  });

  uiCtx.registerDashboardWidget({
    id: "flashcard-review-due",
    title: "📇 闪卡间隔复习",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">加载中…</div>`;
      try {
        const res = await uiCtx.api.get("due");
        const cards = res.cards || [];
        const st = res.stats || {};
        const topHtml = cards.slice(0, 2)
          .map(
            (c) => `<div style="font-size:12px;padding:3px 0;border-bottom:1px solid var(--color-border)">
              <strong>${uiCtx.escapeHtml(c.title || "知识卡片")}</strong>
            </div>`
          )
          .join("");
        el.innerHTML = `
          <div style="display:flex;gap:12px;flex-wrap:wrap;font-size:12px;margin-bottom:8px">
            <span>今日待复习 <strong>${cards.length}</strong></span>
            <span>今日已完成 <strong>${st.reviewed_today || 0}</strong></span>
            <span>已掌握 <strong>${st.mastered_count || 0}</strong></span>
          </div>
          ${topHtml || `<div style="font-size:12px;color:var(--color-text-muted)">今日复习队列已清空 🎉</div>`}
          <div style="margin-top:10px"><a href="#/flashcard-review" class="btn btn-sm btn-primary">开始今日复习 →</a></div>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      }
    },
  });

  const openFlashcardFromKnowledge = async (articleId, title) => {
    try {
      const quiz = await uiCtx.api.post("quiz", { article_id: articleId });
      const points = quiz.key_points || [];
      uiCtx.openModal({
        title: `🃏 闪卡自测：${title || "知识卡片"}`,
        bodyHtml: `
          <div style="font-size:13.5px;font-weight:600;margin-bottom:8px">${uiCtx.escapeHtml(quiz.question || "")}</div>
          ${quiz.hint ? `<div style="font-size:12px;color:var(--color-text-muted);margin-bottom:8px">💡 提示：${uiCtx.escapeHtml(quiz.hint)}</div>` : ""}
          ${
            points.length
              ? `<ul style="font-size:12.5px;padding-left:18px;margin:0">${points.map((pt) => `<li>${uiCtx.escapeHtml(pt)}</li>`).join("")}</ul>`
              : ""
          }
        `,
        footerHtml: `
          <button type="button" class="btn btn-sm" id="fc-ent-close">关闭</button>
          <a href="#/flashcard-review" class="btn btn-sm btn-primary" id="fc-ent-go">进入闪卡复习</a>
        `,
        onMount: (box, close) => {
          box.querySelector("#fc-ent-close").onclick = close;
          box.querySelector("#fc-ent-go").onclick = () => close();
        },
      });
    } catch (err) {
      uiCtx.showToast(err.message || "生成闪卡失败", "error");
    }
  };

  uiCtx.registerEntityAction("knowledge", {
    id: "make-flashcard",
    label: "🃏 制成闪卡",
    title: "为当前知识条目生成间隔复习测试卡",
    onClick: (art) => openFlashcardFromKnowledge(art.id, art.title),
  });

  uiCtx.registerEntityAction("record", {
    id: "make-flashcard",
    label: "🃏 沉淀为闪卡",
    title: "将当前工作记录沉淀为知识记忆卡并生成闪卡",
    onClick: async (rec) => {
      try {
        const created = await uiCtx.api.post("/knowledge/articles", {
          type: "memory",
          title: rec?.title || `记录要点 (${rec?.record_date || ""})`,
          content: rec?.content || rec?.title || "",
          tags: Array.isArray(rec?.tags) && rec.tags.length ? rec.tags : ["闪卡沉淀"],
        });
        await uiCtx.refreshLookups?.();
        uiCtx.showToast("已沉淀为知识记忆卡片，正在生成闪卡…", "success");
        await openFlashcardFromKnowledge(created.id, created.title);
      } catch (err) {
        uiCtx.showToast(err.message || "沉淀闪卡失败", "error");
      }
    },
  });
}
