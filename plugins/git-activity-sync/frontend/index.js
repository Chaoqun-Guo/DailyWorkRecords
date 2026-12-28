export function register(uiCtx) {
  const esc = uiCtx.escapeHtml;

  function localDateOffset(daysOffset) {
    const d = new Date(Date.now() + daysOffset * 86400000);
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  async function renderGitSync(container, { query } = {}) {
    const originProject = query?.get("project_id");
    let sourceTab = "remote"; // remote | paste
    let groups = [];
    let selectedKeys = new Set();
    let filterKw = "";
    let activeRepo = "";
    let activeDate = localDateOffset(0);

    const projOpts = (uiCtx.store.projects || [])
      .map((p) => `<option value="${esc(p.id)}" ${p.id === originProject ? "selected" : ""}>${esc(p.name)}</option>`)
      .join("");

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🐙 Git 提交动态转工作记录</h1>
          <div class="gas-subtitle">从 GitHub / Gitea / GitLab 拉取提交或解析本地 git log，按日期分组勾选并 AI 提炼为工作日志</div>
        </div>
        <span class="badge badge-primary" id="gas-provider-badge">Git 同步</span>
      </div>

      <div class="card gas-source-card">
        <div class="gas-tabs">
          <button type="button" class="btn btn-sm btn-primary" data-gas-tab="remote">🌐 远程仓库拉取</button>
          <button type="button" class="btn btn-sm" data-gas-tab="paste">📋 粘贴 git log 日志</button>
        </div>

        <div id="gas-remote-pane">
          <div class="gas-form-grid">
            <div class="form-group" style="margin:0">
              <label class="form-label">目标仓库 (owner/repo) *</label>
              <input id="gas-repo" class="input" placeholder="例如：octocat/Hello-World" />
            </div>
            <div class="form-group" style="margin:0">
              <label class="form-label">开始日期</label>
              <input id="gas-since" type="date" class="input" value="${esc(localDateOffset(-6))}" />
            </div>
            <div class="form-group" style="margin:0">
              <label class="form-label">结束日期</label>
              <input id="gas-until" type="date" class="input" value="${esc(localDateOffset(0))}" />
            </div>
            <div class="gas-action-cell">
              <button type="button" class="btn btn-primary" id="gas-fetch-btn">🔄 拉取提交记录</button>
            </div>
          </div>
          <div class="gas-hint" id="gas-remote-hint">加载平台配置中…</div>
        </div>

        <div id="gas-paste-pane" class="hidden">
          <div class="gas-paste-top">
            <div class="form-group" style="margin:0;flex:1;min-width:220px">
              <label class="form-label">仓库名称（可选）</label>
              <input id="gas-paste-repo" class="input" placeholder="例如：daily-work-records" />
            </div>
            <button type="button" class="btn btn-sm" id="gas-sample-btn">填入示例格式</button>
            <button type="button" class="btn btn-primary" id="gas-parse-btn">✨ 解析提交日志</button>
          </div>
          <div class="form-group" style="margin-top:8px;margin-bottom:0">
            <textarea id="gas-raw-log" class="textarea gas-mono" rows="6" placeholder="支持三种格式：&#10;1) git log --oneline: abc1234 feat: 新增日历同步&#10;2) 管道格式: abc1234|2026-12-03|Alice|fix: 修复边界问题&#10;3) 标准 git log 多行格式: commit <hash> / Author: / Date:"></textarea>
          </div>
        </div>
      </div>

      <div class="gas-main-grid">
        <div class="card">
          <h3 class="card-title">
            <span>📌 提交清单（按日期分组）</span>
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
              <span class="badge" id="gas-sel-count">已选 0 条</span>
              <button type="button" class="btn btn-sm" id="gas-sel-all-btn">全选</button>
              <button type="button" class="btn btn-sm" id="gas-sel-none-btn">清空</button>
            </div>
          </h3>
          <div style="margin-bottom:10px">
            <input id="gas-filter-q" type="search" class="input" placeholder="按提交信息、分类、SHA 或作者过滤…" />
          </div>
          <div id="gas-groups-box" class="gas-groups-box">
            <div class="gas-empty">请先拉取远程仓库或粘贴解析 git log 日志</div>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title">
            <span>✍️ 工作进度提炼与归档</span>
            <button type="button" class="btn btn-sm btn-primary" id="gas-synth-btn">🤖 AI 提炼工作进度</button>
          </h3>

          <div id="gas-ai-banner" class="gas-ai-banner hidden"></div>

          <div class="gas-draft-meta">
            <div class="form-group" style="margin:0">
              <label class="form-label">记录日期</label>
              <input id="gas-draft-date" type="date" class="input" value="${esc(activeDate)}" />
            </div>
            <div class="form-group" style="margin:0">
              <label class="form-label">关联项目</label>
              <select id="gas-draft-proj" class="select">
                <option value="">不关联项目</option>
                ${projOpts}
              </select>
            </div>
          </div>

          <div class="form-group">
            <label class="form-label">记录标题</label>
            <input id="gas-draft-title" class="input" placeholder="YYYY-MM-DD Git 开发进展" />
          </div>

          <div class="form-group">
            <label class="form-label">标签（逗号分隔）</label>
            <input id="gas-draft-tags" class="input" value="Git动态, 开发进度" />
          </div>

          <div class="form-group">
            <label class="form-label">Markdown 草稿（支持自由编辑）</label>
            <textarea id="gas-draft-content" class="textarea" rows="12" placeholder="勾选左侧提交记录后点击「AI 提炼工作进度」…"></textarea>
          </div>

          <label class="gas-check-label">
            <input type="checkbox" id="gas-use-ai" checked />
            提炼时启用 LLM 智能润色（未配置密钥时自动降级本地分类归档）
          </label>

          <div class="gas-save-footer">
            <div id="gas-saved-banner" class="gas-saved-banner hidden"></div>
            <button type="button" class="btn btn-primary" id="gas-save-btn">💾 存为当日工作记录</button>
          </div>
        </div>
      </div>
    `;

    const providerBadge = container.querySelector("#gas-provider-badge");
    const repoInput = container.querySelector("#gas-repo");
    const sinceInput = container.querySelector("#gas-since");
    const untilInput = container.querySelector("#gas-until");
    const fetchBtn = container.querySelector("#gas-fetch-btn");
    const remoteHint = container.querySelector("#gas-remote-hint");
    const pasteRepoInput = container.querySelector("#gas-paste-repo");
    const rawLogInput = container.querySelector("#gas-raw-log");
    const parseBtn = container.querySelector("#gas-parse-btn");
    const groupsBox = container.querySelector("#gas-groups-box");
    const filterQInput = container.querySelector("#gas-filter-q");
    const selCountEl = container.querySelector("#gas-sel-count");
    const synthBtn = container.querySelector("#gas-synth-btn");
    const aiBanner = container.querySelector("#gas-ai-banner");
    const draftDateInput = container.querySelector("#gas-draft-date");
    const draftProjSelect = container.querySelector("#gas-draft-proj");
    const draftTitleInput = container.querySelector("#gas-draft-title");
    const draftTagsInput = container.querySelector("#gas-draft-tags");
    const draftContentInput = container.querySelector("#gas-draft-content");
    const useAiCheck = container.querySelector("#gas-use-ai");
    const saveBtn = container.querySelector("#gas-save-btn");
    const savedBanner = container.querySelector("#gas-saved-banner");

    function commitKey(gDate, idx, c) {
      return `${gDate}::${idx}::${c.sha || c.short_sha || c.message}`;
    }

    function getSelectedCommits() {
      const out = [];
      for (const g of groups) {
        g.commits.forEach((c, idx) => {
          if (selectedKeys.has(commitKey(g.date, idx, c))) {
            out.push(c);
          }
        });
      }
      return out;
    }

    function updateSelCount() {
      const count = getSelectedCommits().length;
      selCountEl.textContent = `已选 ${count} 条`;
    }

    function renderGroups() {
      if (!groups.length) {
        groupsBox.innerHTML = `<div class="gas-empty">暂无解析到的提交记录</div>`;
        updateSelCount();
        return;
      }
      const kw = filterKw.trim().toLowerCase();
      const filteredGroups = groups
        .map((g) => {
          const indexedCommits = g.commits
            .map((c, idx) => ({ c, idx }))
            .filter(
              ({ c }) =>
                !kw ||
                String(c.message || "").toLowerCase().includes(kw) ||
                String(c.category || "").toLowerCase().includes(kw) ||
                String(c.author || "").toLowerCase().includes(kw) ||
                String(c.short_sha || "").toLowerCase().includes(kw)
            );
          return { date: g.date, indexedCommits };
        })
        .filter((g) => g.indexedCommits.length > 0);
      if (!filteredGroups.length) {
        groupsBox.innerHTML = `<div class="gas-empty">当前筛选关键词下无匹配提交记录</div>`;
        updateSelCount();
        return;
      }
      groupsBox.innerHTML = filteredGroups
        .map((g) => {
          const allChecked = g.indexedCommits.every(({ c, idx }) => selectedKeys.has(commitKey(g.date, idx, c)));
          const rows = g.indexedCommits
            .map(({ c, idx }) => {
              const key = commitKey(g.date, idx, c);
              const checked = selectedKeys.has(key) ? "checked" : "";
              return `
                <label class="gas-commit-row">
                  <input type="checkbox" class="gas-commit-chk" data-ckey="${esc(key)}" ${checked} />
                  <span class="gas-cat-tag cat-${esc(c.category)}">${esc(c.category)}</span>
                  <code class="gas-sha">${esc(c.short_sha || "commit")}</code>
                  <span class="gas-msg">${esc(c.message)}</span>
                  ${c.author ? `<span class="gas-author">${esc(c.author)}</span>` : ""}
                </label>
              `;
            })
            .join("");

          return `
            <div class="gas-day-group">
              <div class="gas-day-header">
                <label class="gas-day-toggle">
                  <input type="checkbox" class="gas-day-chk" data-gdate="${esc(g.date)}" ${allChecked ? "checked" : ""} />
                  <strong>📅 ${esc(g.date)}</strong>
                  <span class="badge">${g.indexedCommits.length} 次提交</span>
                </label>
                <button type="button" class="btn btn-sm" data-focus-date="${esc(g.date)}">以此日提炼</button>
              </div>
              <div class="gas-commit-list">${rows}</div>
            </div>
          `;
        })
        .join("");

      groupsBox.querySelectorAll(".gas-commit-chk").forEach((chk) => {
        chk.addEventListener("change", () => {
          const key = chk.dataset.ckey;
          if (chk.checked) selectedKeys.add(key);
          else selectedKeys.delete(key);
          updateSelCount();
        });
      });

      groupsBox.querySelectorAll(".gas-day-chk").forEach((chk) => {
        chk.addEventListener("change", () => {
          const gd = chk.dataset.gdate;
          const grp = groups.find((x) => x.date === gd);
          if (!grp) return;
          grp.commits.forEach((c, idx) => {
            const k = commitKey(gd, idx, c);
            if (chk.checked) selectedKeys.add(k);
            else selectedKeys.delete(k);
          });
          renderGroups();
        });
      });

      groupsBox.querySelectorAll("[data-focus-date]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const gd = btn.dataset.focusDate;
          const grp = groups.find((x) => x.date === gd);
          if (!grp) return;
          selectedKeys.clear();
          grp.commits.forEach((c, idx) => selectedKeys.add(commitKey(gd, idx, c)));
          activeDate = gd;
          draftDateInput.value = gd;
          draftTitleInput.value = `${gd} Git 开发进展${activeRepo ? " - " + activeRepo : ""}`;
          renderGroups();
        });
      });

      updateSelCount();
    }

    if (filterQInput) {
      filterQInput.addEventListener("input", () => {
        filterKw = filterQInput.value || "";
        if (groups.length) renderGroups();
      });
    }

    function applyParsedGroups(res, repoLabel) {
      groups = res.groups || [];
      activeRepo = repoLabel || "";
      selectedKeys.clear();
      groups.forEach((g) => {
        g.commits.forEach((c, idx) => selectedKeys.add(commitKey(g.date, idx, c)));
      });
      if (groups.length) {
        activeDate = groups[0].date;
        draftDateInput.value = activeDate;
      }
      draftTitleInput.value = `${draftDateInput.value} Git 开发进展${activeRepo ? " - " + activeRepo : ""}`;
      renderGroups();
    }

    async function loadStatus() {
      try {
        const s = await uiCtx.api.get("status");
        providerBadge.textContent = `${String(s.provider || "github").toUpperCase()} · ${
          s.token_configured ? "已配置 PAT" : "匿名/公开仓库"
        }`;
        if (s.default_repo && !repoInput.value) {
          repoInput.value = s.default_repo;
        }
        remoteHint.textContent = `当前平台：${s.provider} (${s.api_base}) · ${
          s.token_configured ? "已配置 PAT 令牌，可访问私有仓库" : "未配置 PAT 令牌，仅限公开仓库或前往「设置 → 插件管理」配置"
        }`;
      } catch (err) {
        remoteHint.textContent = `配置加载失败: ${err.message}`;
      }
    }

    container.querySelectorAll("[data-gas-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        sourceTab = btn.dataset.gasTab;
        container.querySelectorAll("[data-gas-tab]").forEach((b) => b.classList.toggle("btn-primary", b === btn));
        container.querySelector("#gas-remote-pane").classList.toggle("hidden", sourceTab !== "remote");
        container.querySelector("#gas-paste-pane").classList.toggle("hidden", sourceTab !== "paste");
      });
    });

    fetchBtn.addEventListener("click", async () => {
      const repo = repoInput.value.trim();
      if (!repo) return uiCtx.showToast("请输入目标仓库 owner/repo", "warning");
      fetchBtn.disabled = true;
      fetchBtn.textContent = "⏳ 拉取中…";
      try {
        const res = await uiCtx.api.post("fetch-remote", {
          repo,
          since_date: sinceInput.value,
          until_date: untilInput.value,
        });
        applyParsedGroups(res, res.repo);
        uiCtx.showToast(`拉取到 ${res.total} 条提交记录`, "success");
      } catch (err) {
        uiCtx.showToast(`拉取失败: ${err.message}`, "error");
      } finally {
        fetchBtn.disabled = false;
        fetchBtn.textContent = "🔄 拉取提交记录";
      }
    });

    container.querySelector("#gas-sample-btn").addEventListener("click", () => {
      const today = localDateOffset(0);
      pasteRepoInput.value = pasteRepoInput.value || "DailyWorkRecords";
      rawLogInput.value = [
        `a1b2c3d|${today}|dev|feat: 新增 iCalendar 日程订阅与对齐视图`,
        `e4f5a6b|${today}|dev|fix: 修复任务时区偏移导致日期差一天的问题`,
        `9876543|${today}|dev|docs: 更新插件开发与部署说明文档`,
      ].join("\n");
    });

    parseBtn.addEventListener("click", async () => {
      const raw_log = rawLogInput.value.trim();
      if (!raw_log) return uiCtx.showToast("请先粘贴 git log 内容", "warning");
      parseBtn.disabled = true;
      try {
        const res = await uiCtx.api.post("parse-log", {
          raw_log,
          repo_name: pasteRepoInput.value.trim(),
        });
        applyParsedGroups(res, res.repo_name);
        uiCtx.showToast(`成功解析 ${res.total} 条提交`, "success");
      } catch (err) {
        uiCtx.showToast(`解析失败: ${err.message}`, "error");
      } finally {
        parseBtn.disabled = false;
      }
    });

    container.querySelector("#gas-sel-all-btn").addEventListener("click", () => {
      groups.forEach((g) => g.commits.forEach((c, idx) => selectedKeys.add(commitKey(g.date, idx, c))));
      renderGroups();
    });

    container.querySelector("#gas-sel-none-btn").addEventListener("click", () => {
      selectedKeys.clear();
      renderGroups();
    });

    synthBtn.addEventListener("click", async () => {
      const commits = getSelectedCommits();
      if (!commits.length) return uiCtx.showToast("请至少勾选一条提交记录", "warning");
      synthBtn.disabled = true;
      synthBtn.textContent = "⏳ 提炼中…";
      try {
        const res = await uiCtx.api.post("synthesize", {
          repo_name: activeRepo,
          date: draftDateInput.value || activeDate,
          commits,
          use_ai: useAiCheck.checked,
        });
        draftContentInput.value = res.markdown || "";
        aiBanner.textContent = `${res.ai_used ? "🤖 " : "ℹ️ "}${res.ai_message}`;
        aiBanner.classList.toggle("is-warn", !res.ai_used);
        aiBanner.classList.remove("hidden");
        uiCtx.showToast(res.ai_used ? "AI 工作进度提炼完成" : "已生成本地归档草稿", "success");
      } catch (err) {
        uiCtx.showToast(`提炼失败: ${err.message}`, "error");
      } finally {
        synthBtn.disabled = false;
        synthBtn.textContent = "🤖 AI 提炼工作进度";
      }
    });

    saveBtn.addEventListener("click", async () => {
      const content = draftContentInput.value.trim();
      if (!content) return uiCtx.showToast("请先提炼或输入工作记录正文", "warning");
      const tags = draftTagsInput.value
        .replace(/，/g, ",")
        .split(",")
        .map((t) => t.trim().replace(/^#/, ""))
        .filter(Boolean);

      saveBtn.disabled = true;
      try {
        const saved = await uiCtx.api.post("save", {
          repo_name: activeRepo,
          date: draftDateInput.value || activeDate,
          title: draftTitleInput.value.trim(),
          content,
          project_id: draftProjSelect.value || null,
          tags,
        });
        await uiCtx.refreshLookups();
        savedBanner.innerHTML = `
          <span>✅ 已存为工作记录（${esc(saved.record_date)}）</span>
          <a class="btn btn-sm btn-primary" href="${esc(saved.href)}">查看记录 →</a>
        `;
        savedBanner.classList.remove("hidden");
        uiCtx.showToast("工作记录保存成功", "success");
      } catch (err) {
        uiCtx.showToast(`保存失败: ${err.message}`, "error");
      } finally {
        saveBtn.disabled = false;
      }
    });

    await loadStatus();
  }

  uiCtx.registerRoute("git-activity-sync", {
    label: "Git 动态",
    icon: "🐙",
    render: renderGitSync,
  });

  uiCtx.registerDashboardWidget({
    id: "git-activity-status",
    title: "🐙 Git 提交同步",
    defaultHidden: true,
    render: async (el) => {
      el.innerHTML = `<div style="font-size:12px;color:var(--color-text-muted)">加载中…</div>`;
      try {
        const st = await uiCtx.api.get("status");
        el.innerHTML = `
          <div style="font-size:12px;display:flex;flex-direction:column;gap:4px;margin-bottom:10px">
            <div>平台：<strong>${uiCtx.escapeHtml(st.provider || "github")}</strong> · 令牌：<span class="badge ${st.token_configured ? "badge-success" : ""}">${st.token_configured ? "已配置" : "未配置"}</span></div>
            <div style="color:var(--color-text-muted)">默认仓库：${uiCtx.escapeHtml(st.default_repo || "未指定（支持粘贴 git log）")}</div>
          </div>
          <a href="#/git-activity-sync" class="btn btn-sm btn-primary">同步提交生成日志 →</a>
        `;
      } catch (err) {
        el.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">加载失败: ${uiCtx.escapeHtml(err.message)}</div>`;
      }
    },
  });
}
