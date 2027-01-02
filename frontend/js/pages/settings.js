import { bindImports, recoveryReady } from "../import-recovery.js";
import { api, getSyncOverview } from "../api.js";
import { clearToken } from "../auth.js";
import { bindDualVerify, confirmDialog, dualVerifyHtml, openModal } from "../components/modal.js";
import { skeletonLines } from "../components/skeleton.js";
import { showToast } from "../components/toast.js";
import { enablePointerDragSort, loadActivePlugins, resetWithPluginHistory, unloadAllPlugins } from "../plugin-loader.js";
import { refreshLookups } from "../state.js";
import { copyToClipboard, escapeHtml, formatTimeShort, syncStatusLabel } from "../utils.js";

const CHANNEL_TYPE_META = {
  feishu: { label: "飞书机器人", badge: "飞书" },
  dingtalk: { label: "钉钉机器人", badge: "钉钉" },
  webhook: { label: "自定义 Webhook", badge: "Webhook" },
  email: { label: "SMTP 邮件", badge: "邮件" },
};

const EVENT_TYPE_LABELS = {
  daily_summary: "每日汇总",
  overdue_reminder: "任务提醒",
  plugin_event: "插件事件",
  sync_alert: "同步告警",
  backup_alert: "备份告警",
  system_alert: "系统告警",
  test: "测试发送",
};

function safeGet(path, fallback) {
  return api.get(path).catch((err) => ({ ...fallback, _error: err.message }));
}

async function runWithGuard(btn, busyLabel, fn) {
  if (!btn || btn.disabled) return;
  const origText = btn.textContent;
  btn.disabled = true;
  btn.textContent = busyLabel;
  try {
    return await fn();
  } finally {
    if (btn.isConnected) {
      btn.disabled = false;
      btn.textContent = origText;
    }
  }
}

const SHARE_ENTITY_LABELS = {
  record: "工作记录",
  knowledge: "知识文档",
  report: "工作报告",
};

const SETTINGS_OPEN_MODULES_KEY = "worklog_settings_open_modules";
const shareFilterState = { q: "", entity_type: "", status: "", has_password: "" };

function loadOpenSettingsModules() {
  try {
    const raw = sessionStorage.getItem(SETTINGS_OPEN_MODULES_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return new Set(Array.isArray(parsed) ? parsed : []);
  } catch (_) {
    return new Set();
  }
}

function saveOpenSettingsModules(openSet) {
  try {
    sessionStorage.setItem(SETTINGS_OPEN_MODULES_KEY, JSON.stringify(Array.from(openSet)));
  } catch (_) {
    // ignore storage quota errors
  }
}

function renderModuleCard(id, title, badgeText, bodyHtml, { cardId = "", openSet } = {}) {
  const isOpen = openSet && openSet.has(id);
  return `
    <details class="card settings-module-card" ${cardId ? `id="${cardId}"` : ""} data-settings-module="${escapeHtml(id)}" ${isOpen ? "open" : ""}>
      <summary class="settings-module-summary" data-toggle-module="${escapeHtml(id)}">
        <span class="settings-module-title">
          <span class="settings-module-chevron">▸</span>
          <span>${title}</span>
        </span>
        <span class="settings-module-meta">
          ${badgeText ? `<span class="badge">${escapeHtml(badgeText)}</span>` : ""}
        </span>
      </summary>
      <div class="settings-module-body">
        ${bodyHtml}
      </div>
    </details>
  `;
}

function buildShareFilterQuery(filters) {
  const qs = new URLSearchParams();
  if (filters.q && filters.q.trim()) qs.set("q", filters.q.trim());
  if (filters.entity_type) qs.set("entity_type", filters.entity_type);
  if (filters.status) qs.set("status", filters.status);
  if (filters.has_password !== "") qs.set("has_password", filters.has_password);
  const str = qs.toString();
  return str ? `/shares?${str}` : "/shares";
}

function renderShareStatusBadge(share) {
  if (share.revoked_at) {
    return `<span class="badge badge-danger">已吊销</span>`;
  }
  if (share.suspended) return '<span class="badge badge-warning">目标不可用</span>';
  if (!share.is_active) {
    return `<span class="badge badge-warning">已过期</span>`;
  }
  return `<span class="badge badge-success">生效中</span>`;
}

function renderSharesSection(sharesRes) {
  if (sharesRes._error) {
    return `<div class="settings-row-meta">分享链接列表加载失败: ${escapeHtml(sharesRes._error)}</div>`;
  }
  const items = sharesRes.items || [];
  if (!items.length) {
    return `<div style="color:var(--color-text-muted);font-size:13px">暂无分享链接，可在工作记录、知识文档或报告详情页点击「🔗 分享」创建只读访问链接。</div>`;
  }
  return items
    .map((s) => {
      const typeLabel = SHARE_ENTITY_LABELS[s.entity_type] || s.entity_type;
      return `
      <div class="settings-row">
        <label style="display:flex;align-items:center;cursor:pointer;margin-right:4px">
          <input type="checkbox" class="share-row-cb" data-share-cb="${escapeHtml(s.id)}" aria-label="选择分享链接" />
        </label>
        <div class="settings-row-main">
          <div class="settings-row-title">
            <span>${escapeHtml(s.title_snapshot || s.entity_id)}</span>
            <span class="badge badge-primary">${escapeHtml(typeLabel)}</span>
            <code>${escapeHtml(s.share_code)}</code>
            <span class="badge">${s.has_password ? "🔐 加密" : "公开"}</span>
            ${renderShareStatusBadge(s)}
          </div>
          <div class="settings-row-meta">
            浏览 ${Number(s.view_count || 0)} 次 ·
            创建于 ${escapeHtml(formatTimeShort(s.created_at))} ·
            过期时间: ${escapeHtml(s.expires_at ? formatTimeShort(s.expires_at) : "永不过期")}
          </div>
        </div>
        <div class="settings-row-actions">
          ${
            s.is_active
              ? `<button class="btn btn-sm" data-copy-share="${escapeHtml(s.share_code)}">复制链接</button>`
              : ""
          }
          ${
            s.is_active || s.suspended
              ? `<button class="btn btn-sm" data-revoke-share="${escapeHtml(s.id)}" data-share-title="${escapeHtml(s.title_snapshot || s.share_code)}">吊销</button>`
              : ""
          }
          <button class="btn btn-sm btn-danger" data-delete-share="${escapeHtml(s.id)}" data-share-title="${escapeHtml(s.title_snapshot || s.share_code)}">删除</button>
        </div>
      </div>`;
    })
    .join("");
}

const systemArchivesPath = "/backup/system-archives";

function drillSummary(result) {
  if (result._error) return `无法读取系统包列表。 ${escapeHtml(result._error)}`;
  const notices = (result.warnings || []).map(text =>
    `<p role="alert" style="color:var(--color-danger)">${escapeHtml(text)}</p>`).join("");
  const history = (result.drills || []).map(d =>
    `<li style="overflow-wrap:anywhere">${escapeHtml(d.time)} · ${d.verified ? "通过" : "未通过"} · ${escapeHtml(d.filename)} ${escapeHtml(d.sha256)}</li>`).join("");
  return notices + `<details data-drills><summary>恢复演练记录（最近 20 次）</summary>
    ${history ? `<ol>${history}</ol>` : "暂无记录"}</details>`;
}

function systemArchiveRows(result) {
  const summary = `<div data-drill-summary>${drillSummary(result)}</div>`;
  if (!result.items?.length) return summary + "还没有加密系统包。";
  return summary + result.items.map(({ filename, size_bytes }) => `
    <div style="display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin:8px 0">
      <span style="flex:1;min-width:180px;overflow-wrap:anywhere">${escapeHtml(filename)}
        <small> · ${(size_bytes / 1048576).toFixed(2)} MB</small>
      </span>
      <button class="btn btn-sm" data-verify-system="${escapeHtml(filename)}">验真</button>
      <button class="btn btn-sm" data-rehearse-system="${escapeHtml(filename)}">隔离恢复演练</button>
      <button class="btn btn-sm" data-download-system="${escapeHtml(filename)}">验真并下载</button>
    </div>`).join("");
}

function bindSystemArchives(container) {
  const verifiedDigests = new Map();
  const panel = container.querySelector("#system-archives");
  const rows = panel.querySelector("[data-system-list]");
  const status = panel.querySelector("[role=status]");
  let busy = false;

  async function refresh() {
    const result = await api.get(systemArchivesPath);
    if (panel.isConnected) rows.innerHTML = systemArchiveRows(result);
  }

  panel.onclick = async event => {
    const btn = event.target.closest("button");
    if (!btn || busy) return;
    busy = true;
    panel.querySelectorAll("button").forEach(b => b.disabled = true);
    const filename = btn.dataset.verifySystem || btn.dataset.downloadSystem || btn.dataset.rehearseSystem;
    status.textContent = filename ? "正在解密验真…" : "正在处理…";
    try {
      if (!filename) {
        const created = btn.id === "system-create" ? await api.post(systemArchivesPath) : null;
        await refresh();
        status.textContent = created ? `已创建 ${created.filename}，SHA-256 为 ${created.sha256}` : "列表已刷新";
        return;
      }
      const base = systemArchivesPath + "/" + encodeURIComponent(filename);
      if (btn.dataset.rehearseSystem) {
        status.textContent = "正在临时目录恢复并核对文件、数据库和索引…";
        let digest = verifiedDigests.get(filename);
        if (!digest) {
          const check = await api.post(base + "/verify");
          if (!check.valid || check.db_integrity !== "ok" || !check.sha256) throw new Error("请先核对备份");
          digest = check.sha256;
          verifiedDigests.set(filename, digest);
        }
        if (!panel.isConnected) return;
        const drill = await api.post(base + "/rehearse?expected_sha256=" + encodeURIComponent(digest));
        if (!drill?.verified || drill.sha256 !== digest || !drill.isolated || drill.restored_counts?.db !== 1) throw new Error("演练未确认通过");
        const counts = drill.restored_counts;
        status.textContent = `${filename} 隔离恢复演练通过。正文与附件等 ${counts.worklog} 个文件，插件数据 ${counts.plugins_data} 个文件。未覆盖现用业务数据，外部服务未验证。请重新巡检更新快照。`;
        return;
      }
      const verified = await api.post(base + "/verify");
      if (!verified.valid || verified.db_integrity !== "ok" || !verified.sha256) {
        throw new Error("系统包完整性检查未通过");
      }
      if (!panel.isConnected) return;
      verifiedDigests.set(filename, verified.sha256);
      if (btn.dataset.downloadSystem) {
        if (!globalThis.crypto?.subtle) throw new Error("请通过 HTTPS 或 localhost 访问以校验下载摘要");
        const { blob } = await api.download(base + "/download");
        const digest = await crypto.subtle.digest("SHA-256", await blob.arrayBuffer());
        const hex = Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2, "0")).join("");
        if (hex !== verified.sha256) throw new Error("下载摘要不符，已停止保存");
        if (!panel.isConnected) return;
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = filename;
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 30000);
      }
      status.textContent = `${filename} 验真通过，数据库 v${verified.db_user_version}，SHA-256 为 ${verified.sha256}` +
        (btn.dataset.downloadSystem ? "。已发起下载，请确认文件已保存。" : "");
    } catch (err) {
      status.textContent = (btn.id === "system-create" ? "请先刷新列表核实是否已创建，再决定是否重试。" : "") +
        (err.message || "系统包操作失败");
    } finally {
      if (btn.dataset.rehearseSystem) {
        try {
          const result = await api.get(systemArchivesPath);
          if (panel.isConnected) rows.querySelector("[data-drill-summary]").innerHTML = drillSummary(result);
        } catch { status.textContent += " 履历刷新失败，请重试刷新列表。"; }
      }
      busy = false;
      panel.querySelectorAll("button").forEach(b => b.disabled = false);
    }
  };
}

function renderArchivesSection(archivesRes) {
  if (archivesRes._error) {
    return `<div class="settings-row-meta">本地快照列表加载失败: ${escapeHtml(archivesRes._error)}</div>`;
  }
  const items = archivesRes.items || [];
  if (!items.length) {
    return `<div style="color:var(--color-text-muted);font-size:12px">暂无本地快照归档，可点击上方「📦 生成本地快照」创建。</div>`;
  }
  return items
    .map(
      (a) => `
      <div class="settings-row">
        <div class="settings-row-main">
          <div class="settings-row-title">
            <code>${escapeHtml(a.filename)}</code>
            <span class="badge">${(Number(a.size_bytes || 0) / 1024).toFixed(1)} KB</span>
          </div>
          <div class="settings-row-meta">创建时间: ${escapeHtml(formatTimeShort(a.created_at))}</div>
        </div>
        <div class="settings-row-actions">
          <button class="btn btn-sm" data-dl-archive="${escapeHtml(a.filename)}">下载</button>
          <button class="btn btn-sm btn-primary" data-restore-archive="${escapeHtml(a.filename)}">恢复</button>
          <button class="btn btn-sm btn-danger" data-del-archive="${escapeHtml(a.filename)}">删除</button>
        </div>
      </div>`
    )
    .join("");
}

function openRemotePreviewModal(res) {
  const groups = [
    { key: "remote_only", title: "仅远端存在（可拉取）", badge: "badge-primary", items: res.remote_only || [] },
    { key: "remote_newer", title: "远端有更新（本地未修改）", badge: "badge-success", items: res.remote_newer || [] },
    { key: "conflicts_potential", title: "潜在冲突（双端均有变更）", badge: "badge-warning", items: res.conflicts_potential || [] },
    { key: "local_only", title: "仅本地存在（待同步上传）", badge: "", items: res.local_only || [] },
  ];
  const bodyHtml = groups
    .map(
      (g) => `
      <div style="margin-bottom:12px">
        <div style="display:flex;align-items:center;gap:6px;margin-bottom:6px">
          <strong style="font-size:13px">${escapeHtml(g.title)}</strong>
          <span class="badge ${g.badge}">${g.items.length}</span>
        </div>
        ${
          g.items.length
            ? `<div style="max-height:130px;overflow:auto;border:1px solid var(--color-border);border-radius:6px;padding:6px 10px;background:var(--color-bg-secondary)">
                ${g.items.map((it) => `<div style="font-size:12px;font-family:var(--font-mono);padding:2px 0">${escapeHtml(it.rel_path)}</div>`).join("")}
               </div>`
            : `<div style="font-size:12px;color:var(--color-text-muted)">无</div>`
        }
      </div>`
    )
    .join("");

  openModal({
    title: "🔍 WebDAV 远端差异预览",
    bodyHtml: `<div style="max-height:65vh;overflow-y:auto">${bodyHtml}</div>`,
    onMount: (box) => {
      box.style.maxWidth = "680px";
    },
  });
}

function openConflictDiffModal(res) {
  let contentHtml;
  if (res.is_binary) {
    contentHtml = `
      <div class="ai-offline-banner">
        二进制文件无法进行文本逐行对比：本地原版 ${Number(res.orig_size || 0)} 字节 · 冲突副本 ${Number(res.conflict_size || 0)} 字节。
      </div>
    `;
  } else {
    const lines = res.lines || [];
    const rowsHtml = lines.length
      ? lines
          .map((ln) => {
            const kind = ln.kind === "add" ? "add" : ln.kind === "del" ? "del" : "equal";
            const sign = kind === "add" ? "+" : kind === "del" ? "-" : " ";
            return `
              <tr class="diff-line diff-line--${kind}">
                <td class="diff-lno">${ln.orig_line != null ? ln.orig_line : ""}</td>
                <td class="diff-lno">${ln.conf_line != null ? ln.conf_line : ""}</td>
                <td class="diff-text">${sign} ${escapeHtml(ln.text || "")}</td>
              </tr>`;
          })
          .join("")
      : `<tr><td class="diff-text" colspan="3" style="text-align:center;color:var(--color-text-muted);padding:16px">两份文件内容完全一致</td></tr>`;

    contentHtml = `
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px;font-size:12px">
        <span class="badge">原文件: ${escapeHtml(res.original_path)}</span>
        <span class="badge">冲突副本: ${escapeHtml(res.conflict_path)}</span>
        <span class="badge badge-success">+${Number(res.stats?.added || 0)}</span>
        <span class="badge badge-danger">-${Number(res.stats?.deleted || 0)}</span>
        <span class="badge">相同 ${Number(res.stats?.equal || 0)} 行</span>
      </div>
      <div class="diff-wrap">
        <table class="diff-table"><tbody>${rowsHtml}</tbody></table>
      </div>
    `;
  }

  openModal({
    title: `对比 Diff：${res.conflict_path || ""}`,
    bodyHtml: contentHtml,
    onMount: (box) => {
      box.style.maxWidth = "860px";
    },
  });
}

function maskWebhookPreview(rawUrl) {
  try {
    const u = new URL(rawUrl);
    const segs = u.pathname.split("/").filter(Boolean);
    const prefix = segs.length > 0 ? `/${segs[0]}/***` : "";
    return `${u.origin}${prefix}`;
  } catch (_) {
    return rawUrl ? `${String(rawUrl).slice(0, 24)}...` : "-";
  }
}

function renderTokenStatusBadge(token) {
  if (token.revoked_at) {
    return `<span class="badge badge-danger">已吊销</span>`;
  }
  if (!token.is_active) {
    return `<span class="badge badge-warning">已过期</span>`;
  }
  return `<span class="badge badge-success">生效中</span>`;
}

function renderTokensSection(tokensRes) {
  if (tokensRes._error) {
    return `<div class="settings-row-meta">Token 列表加载失败: ${escapeHtml(tokensRes._error)}</div>`;
  }
  const items = tokensRes.items || [];
  if (!items.length) {
    return `<div style="color:var(--color-text-muted);font-size:13px">暂无采集 Token，点击右上角「+ 新建采集 Token」创建后即可从快捷指令 / Webhook 写入收件箱。</div>`;
  }
  return items
    .map(
      (t) => `
      <div class="settings-row">
        <div class="settings-row-main">
          <div class="settings-row-title">
            <span>${escapeHtml(t.name)}</span>
            <code>${escapeHtml(t.token_prefix)}...</code>
            ${(t.scopes || [t.scope]).map((sc) => `<span class="badge">${escapeHtml(sc)}</span>`).join("")}
            ${renderTokenStatusBadge(t)}
          </div>
          <div class="settings-row-meta">
            最近使用: ${escapeHtml(t.last_used_at ? formatTimeShort(t.last_used_at) : "未使用")} ·
            过期时间: ${escapeHtml(t.expires_at ? formatTimeShort(t.expires_at) : "永不过期")}
          </div>
        </div>
        <div class="settings-row-actions">
          ${
            t.is_active
              ? `<button class="btn btn-sm" data-revoke-token="${escapeHtml(t.id)}" data-token-name="${escapeHtml(t.name)}">吊销</button>`
              : ""
          }
          <button class="btn btn-sm btn-danger" data-delete-token="${escapeHtml(t.id)}" data-token-name="${escapeHtml(t.name)}">删除</button>
        </div>
      </div>`
    )
    .join("");
}

function renderChannelMeta(ch) {
  const cfg = ch.config || {};
  if (ch.channel_type === "email") {
    return `SMTP: ${escapeHtml(cfg.smtp_host)}:${escapeHtml(cfg.smtp_port)} · 发件: ${escapeHtml(cfg.smtp_user)} → 收件: ${escapeHtml(cfg.to_email)} · 密码: ${escapeHtml(cfg.smtp_pass_masked || "未配置")}`;
  }
  const preview = maskWebhookPreview(cfg.webhook_url);
  const secretHint = cfg.secret_configured ? cfg.secret_masked || "已配置" : "未加签";
  return `目标: ${escapeHtml(preview)} · 秘钥: ${escapeHtml(secretHint)}`;
}

function renderChannelsSection(channelsRes) {
  if (channelsRes._error) {
    return `<div class="settings-row-meta">推送渠道加载失败: ${escapeHtml(channelsRes._error)}</div>`;
  }
  const items = channelsRes.items || [];
  if (!items.length) {
    return `<div style="color:var(--color-text-muted);font-size:13px">暂未配置推送渠道，点击右上角「+ 添加推送渠道」添加飞书、钉钉、Webhook 或邮件通知。</div>`;
  }
  return items
    .map((ch) => {
      const typeInfo = CHANNEL_TYPE_META[ch.channel_type] || { badge: ch.channel_type };
      return `
      <div class="settings-row">
        <div class="settings-row-main">
          <div class="settings-row-title">
            <span>${escapeHtml(ch.name)}</span>
            <span class="badge badge-primary">${escapeHtml(typeInfo.badge)}</span>
            ${
              ch.is_enabled
                ? `<span class="badge badge-success">已启用</span>`
                : `<span class="badge">已停用</span>`
            }
          </div>
          <div class="settings-row-meta">${renderChannelMeta(ch)}</div>
        </div>
        <div class="settings-row-actions">
          <button class="btn btn-sm" data-toggle-channel="${escapeHtml(ch.id)}">${ch.is_enabled ? "停用" : "启用"}</button>
          <button class="btn btn-sm" data-test-channel="${escapeHtml(ch.id)}">测试发送</button>
          <button class="btn btn-sm" data-edit-channel="${escapeHtml(ch.id)}">编辑</button>
          <button class="btn btn-sm btn-danger" data-delete-channel="${escapeHtml(ch.id)}" data-channel-name="${escapeHtml(ch.name)}">删除</button>
        </div>
      </div>`;
    })
    .join("");
}

function openOneTimeTokenModal(res) {
  const ingestUrl = `${window.location.origin}/api/v1/ingest/inbox`;
  const curlCmd = [
    `curl -X POST "${ingestUrl}" \\`,
    `  -H "Content-Type: application/json" \\`,
    `  -H "X-Worklog-Token: ${res.token}" \\`,
    `  -d '{"title":"随手记","content":"来自外部脚本的采集内容","tags":["inbox"]}'`,
  ].join("\n");

  openModal({
    title: `采集 Token 已创建：${res.name || ""}`,
    bodyHtml: `
      <div class="ai-offline-banner">
        ⚠️ Token 仅在此处显示一次，关闭后无法再次查看完整内容，请立即复制妥善保管。
      </div>
      <div class="form-group">
        <label class="form-label">API Token（请妥善保存）</label>
        <div class="code-block-copy">
          <code>${escapeHtml(res.token)}</code>
          <div class="code-block-copy-actions">
            <button class="btn btn-primary btn-sm" id="tk-copy-raw">复制 Token</button>
          </div>
        </div>
      </div>
      <div class="form-group" style="margin-bottom:0">
        <label class="form-label">curl 调用示例（${escapeHtml(ingestUrl)}）</label>
        <div class="code-block-copy">
          <pre>${escapeHtml(curlCmd)}</pre>
          <div class="code-block-copy-actions">
            <button class="btn btn-sm" id="tk-copy-curl">复制 curl 示例</button>
          </div>
        </div>
      </div>
    `,
    footerHtml: `<button class="btn btn-primary" id="tk-done-btn">我已保存</button>`,
    onMount: (box, close) => {
      box.querySelector("#tk-copy-raw").onclick = async () => {
        try {
          await copyToClipboard(res.token);
          showToast("Token 已复制到剪贴板", "success");
        } catch (_) {
          showToast("复制失败，请手动选中复制", "warning");
        }
      };
      box.querySelector("#tk-copy-curl").onclick = async () => {
        try {
          await copyToClipboard(curlCmd);
          showToast("curl 示例已复制到剪贴板", "success");
        } catch (_) {
          showToast("复制失败，请手动选中复制", "warning");
        }
      };
      box.querySelector("#tk-done-btn").onclick = close;
    },
  });
}

function openCreateTokenModal(onCreated) {
  openModal({
    title: "新建采集 Token",
    bodyHtml: `
      <div class="form-group">
        <label class="form-label">Token 名称</label>
        <input id="tk-name" class="input" maxlength="64" placeholder="例如：iOS 快捷指令 / n8n / 浏览器插件" />
      </div>
      <div class="form-group">
        <label class="form-label">有效期（天，留空表示永不过期）</label>
        <input id="tk-expires" type="number" min="1" max="3650" class="input" placeholder="永不过期" />
      </div>
      <div class="form-group" style="margin-bottom:0">
        <label class="form-label">权限范围 (Scopes)</label>
        <div style="display:flex;flex-wrap:wrap;gap:8px;font-size:12px">
          <label><input type="checkbox" class="tk-scope-cb" value="ingest:write" checked /> ingest:write (收件箱)</label>
          <label><input type="checkbox" class="tk-scope-cb" value="clipper:write" /> clipper:write (扩展剪藏)</label>
          <label><input type="checkbox" class="tk-scope-cb" value="mcp:read" /> mcp:read (AI只读检索)</label>
          <label><input type="checkbox" class="tk-scope-cb" value="mcp:write" /> mcp:write (AI读写执行)</label>
          <label><input type="checkbox" class="tk-scope-cb" value="bot:chat" /> bot:chat (IM机器人)</label>
        </div>
      </div>
    `,
    footerHtml: `
      <button class="btn" id="tk-cancel">取消</button>
      <button class="btn btn-primary" id="tk-submit">生成 Token</button>
    `,
    onMount: (box, close) => {
      box.querySelector("#tk-cancel").onclick = close;
      const submitBtn = box.querySelector("#tk-submit");
      submitBtn.onclick = async () => {
        if (submitBtn.disabled) return;
        const name = box.querySelector("#tk-name").value.trim();
        const expRaw = box.querySelector("#tk-expires").value.trim();
        if (!name) {
          showToast("请输入 Token 名称", "warning");
          return;
        }
        const selectedScopes = Array.from(box.querySelectorAll(".tk-scope-cb:checked")).map((el) => el.value);
        const payload = { name, scopes: selectedScopes.length ? selectedScopes : ["ingest:write"] };
        if (expRaw !== "") {
          const days = Number(expRaw);
          if (!Number.isInteger(days) || days < 1 || days > 3650) {
            showToast("有效期需为 1-3650 之间的整数", "warning");
            return;
          }
          payload.expires_days = days;
        }
        const origText = submitBtn.textContent;
        submitBtn.disabled = true;
        submitBtn.textContent = "创建中…";
        try {
          const res = await api.post("/tokens", payload);
          close();
          openOneTimeTokenModal(res);
          onCreated();
        } catch (err) {
          showToast(err.message, "error");
        } finally {
          if (submitBtn.isConnected) {
            submitBtn.disabled = false;
            submitBtn.textContent = origText;
          }
        }
      };
    },
  });
}

function openChannelModal(existing, onSaved) {
  const isEdit = Boolean(existing);
  const ctype = existing?.channel_type || "feishu";
  const cfg = existing?.config || {};
  const secretPlaceholder =
    isEdit && cfg.secret_configured ? "留空保留原秘钥" : "留空则不加签";
  const passPlaceholder =
    isEdit ? "留空保留原密码" : "请输入 SMTP 密码或授权码";

  openModal({
    title: isEdit ? `编辑推送渠道：${existing.name}` : "添加推送渠道",
    bodyHtml: `
      <div class="form-group">
        <label class="form-label">渠道名称</label>
        <input id="ch-name" class="input" maxlength="64" value="${escapeHtml(existing?.name || "")}" placeholder="例如：工作群飞书机器人" />
      </div>
      <div class="form-group">
        <label class="form-label">渠道类型</label>
        <select id="ch-type" class="select" ${isEdit ? "disabled" : ""}>
          ${Object.entries(CHANNEL_TYPE_META)
            .map(
              ([val, meta]) =>
                `<option value="${escapeHtml(val)}" ${val === ctype ? "selected" : ""}>${escapeHtml(meta.label)}</option>`
            )
            .join("")}
        </select>
      </div>

      <div id="ch-webhook-fields">
        <div class="form-group">
          <label class="form-label">Webhook URL</label>
          <input id="ch-webhook-url" class="input" value="${escapeHtml(cfg.webhook_url || "")}" placeholder="https://..." />
        </div>
        <div class="form-group">
          <label class="form-label">签名秘钥 (Secret)</label>
          <input id="ch-secret" type="password" class="input" autocomplete="new-password" placeholder="${escapeHtml(secretPlaceholder)}" />
        </div>
      </div>

      <div id="ch-email-fields" class="hidden">
        <div class="grid-2">
          <div class="form-group">
            <label class="form-label">SMTP 服务器</label>
            <input id="ch-smtp-host" class="input" value="${escapeHtml(cfg.smtp_host || "")}" placeholder="smtp.qq.com" />
          </div>
          <div class="form-group">
            <label class="form-label">SMTP 端口</label>
            <input id="ch-smtp-port" type="number" min="1" max="65535" class="input" value="${escapeHtml(cfg.smtp_port ?? 465)}" />
          </div>
        </div>
        <div class="form-group">
          <label class="settings-check-label">
            <input id="ch-use-ssl" type="checkbox" ${cfg.use_ssl !== false ? "checked" : ""} />
            使用 SSL/TLS 加密连接
          </label>
          <label class="settings-check-label">
            <input id="ch-starttls" type="checkbox" ${cfg.use_starttls !== false ? "checked" : ""} />
            未启用 SSL 时使用 STARTTLS
          </label>
          <small>同时关闭两项会明文传输账号和邮件内容。</small>
        </div>
        <div class="grid-2">
          <div class="form-group">
            <label class="form-label">SMTP 用户名</label>
            <input id="ch-smtp-user" class="input" value="${escapeHtml(cfg.smtp_user || "")}" placeholder="user@example.com" />
          </div>
          <div class="form-group">
            <label class="form-label">SMTP 密码 / 授权码</label>
            <input id="ch-smtp-pass" type="password" class="input" autocomplete="new-password" placeholder="${escapeHtml(passPlaceholder)}" />
          </div>
        </div>
        <div class="grid-2">
          <div class="form-group">
            <label class="form-label">发件人邮箱（可选，默认同用户名）</label>
            <input id="ch-from-email" class="input" value="${escapeHtml(cfg.from_email || "")}" placeholder="可选" />
          </div>
          <div class="form-group">
            <label class="form-label">收件人邮箱</label>
            <input id="ch-to-email" class="input" value="${escapeHtml(cfg.to_email || "")}" placeholder="target@example.com" />
          </div>
        </div>
      </div>

      <div class="form-group" style="margin-bottom:0">
        <label class="settings-check-label">
          <input id="ch-enabled" type="checkbox" ${existing ? (existing.is_enabled ? "checked" : "") : "checked"} />
          启用该推送渠道
        </label>
      </div>
    `,
    footerHtml: `
      <button class="btn" id="ch-cancel">取消</button>
      <button class="btn btn-primary" id="ch-save">${isEdit ? "保存修改" : "添加渠道"}</button>
    `,
    onMount: (box, close) => {
      const typeEl = box.querySelector("#ch-type");
      const webhookFields = box.querySelector("#ch-webhook-fields");
      const emailFields = box.querySelector("#ch-email-fields");

      const syncTypeFields = () => {
        const isEmail = typeEl.value === "email";
        webhookFields.classList.toggle("hidden", isEmail);
        emailFields.classList.toggle("hidden", !isEmail);
      };
      syncTypeFields();
      typeEl.onchange = syncTypeFields;

      box.querySelector("#ch-cancel").onclick = close;
      const saveBtn = box.querySelector("#ch-save");
      saveBtn.onclick = async () => {
        if (saveBtn.disabled) return;
        const name = box.querySelector("#ch-name").value.trim();
        const selectedType = typeEl.value;
        const isEnabled = box.querySelector("#ch-enabled").checked;

        if (!name) {
          showToast("请输入渠道名称", "warning");
          return;
        }

        let configPayload;
        if (selectedType === "email") {
          const smtpHost = box.querySelector("#ch-smtp-host").value.trim();
          const smtpPort = Number(box.querySelector("#ch-smtp-port").value);
          const useSsl = box.querySelector("#ch-use-ssl").checked;
          const smtpUser = box.querySelector("#ch-smtp-user").value.trim();
          const smtpPass = box.querySelector("#ch-smtp-pass").value;
          const fromEmail = box.querySelector("#ch-from-email").value.trim();
          const toEmail = box.querySelector("#ch-to-email").value.trim();

          if (!smtpHost || !smtpUser || !toEmail) {
            showToast("请完整填写 SMTP 服务器、用户名和收件人邮箱", "warning");
            return;
          }
          if (!Number.isInteger(smtpPort) || smtpPort < 1 || smtpPort > 65535) {
            showToast("SMTP 端口需为 1-65535 的整数", "warning");
            return;
          }
          if (!isEdit && !smtpPass.trim()) {
            showToast("请输入 SMTP 密码或授权码", "warning");
            return;
          }

          configPayload = {
            smtp_host: smtpHost,
            smtp_port: smtpPort,
            use_ssl: useSsl,
            use_starttls: box.querySelector("#ch-starttls").checked,
            smtp_user: smtpUser,
            from_email: fromEmail,
            to_email: toEmail,
          };
          if (smtpPass !== "") {
            configPayload.smtp_pass = smtpPass;
          }
        } else {
          const webhookUrl = box.querySelector("#ch-webhook-url").value.trim();
          const secretVal = box.querySelector("#ch-secret").value;
          if (!/^https?:\/\//i.test(webhookUrl)) {
            showToast("Webhook URL 必须以 http:// 或 https:// 开头", "warning");
            return;
          }
          configPayload = { webhook_url: webhookUrl };
          if (secretVal !== "") {
            configPayload.secret = secretVal;
          }
        }

        const origText = saveBtn.textContent;
        saveBtn.disabled = true;
        saveBtn.textContent = "保存中…";
        try {
          if (isEdit) {
            await api.put(`/notifications/channels/${existing.id}`, {
              name,
              config: configPayload,
              is_enabled: isEnabled,
            });
            showToast("推送渠道已更新", "success");
          } else {
            await api.post("/notifications/channels", {
              name,
              channel_type: selectedType,
              config: configPayload,
              is_enabled: isEnabled,
            });
            showToast("推送渠道已添加", "success");
          }
          close();
          onSaved();
        } catch (err) {
          showToast(err.message, "error");
        } finally {
          if (saveBtn.isConnected) {
            saveBtn.disabled = false;
            saveBtn.textContent = origText;
          }
        }
      };
    },
  });
}

function openPushLogsModal(items) {
  const bodyHtml = items.length
    ? items
        .map((log) => {
          const ok = log.status === "success";
          const evLabel = EVENT_TYPE_LABELS[log.event_type] || log.event_type;
          return `
            <div class="settings-row">
              <div class="settings-row-main">
                <div class="settings-row-title">
                  <span class="badge ${ok ? "badge-success" : "badge-danger"}">${ok ? "成功" : "失败"}</span>
                  <span>${escapeHtml(log.channel_name || log.channel_id)}</span>
                  <span class="badge">${escapeHtml(evLabel)}</span>
                  <span style="font-weight:400;font-size:12px;color:var(--color-text-muted)">${escapeHtml(formatTimeShort(log.created_at))}</span>
                </div>
                <div class="settings-row-meta">
                  ${escapeHtml(log.summary || "")}
                  ${log.error_message ? `<div style="color:var(--color-danger);margin-top:2px">错误: ${escapeHtml(log.error_message)}</div>` : ""}
                </div>
              </div>
            </div>`;
        })
        .join("")
    : `<div style="color:var(--color-text-muted);font-size:13px">暂无推送投递日志</div>`;

  openModal({
    title: `推送投递日志 (${items.length})`,
    bodyHtml: `<div id="push-logs-body" style="max-height:420px;overflow-y:auto">${bodyHtml}</div>`,
    footerHtml: `
      ${items.length ? `<button class="btn btn-danger btn-sm" id="push-logs-clear">清空日志</button>` : ""}
      <button class="btn btn-sm" id="push-logs-close">关闭</button>
    `,
    onMount: (box, close) => {
      box.querySelector("#push-logs-close").onclick = close;
      const clearBtn = box.querySelector("#push-logs-clear");
      if (clearBtn) {
        clearBtn.onclick = async () => {
          const ok = await confirmDialog({
            title: "清空推送日志",
            message: "确定清空全部消息推送历史日志吗？",
            confirmText: "确认清空",
            dangerLevel: "high",
          });
          if (!ok) return;
          const res = await api.del("/notifications/logs");
          showToast(`已清空 ${res.removed ?? 0} 条推送日志`, "success");
          close();
        };
      }
    },
  });
}

function matchesPluginFilter(plugin, { q, status, source, cat }) {
  if (!plugin) return false;
  if (q) {
    const haystack = [
      plugin.name,
      plugin.id,
      plugin.description,
      plugin.source,
      plugin.load_error,
      ...(plugin.permissions || []),
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    if (!haystack.includes(q)) return false;
  }
  if (status === "enabled" && (!plugin.enabled || plugin.load_error)) return false;
  if (status === "disabled" && (plugin.enabled || plugin.load_error)) return false;
  if (status === "error" && !plugin.load_error && !plugin.health?.issues?.length) return false;

  const src = plugin.source || "builtin";
  if (source === "builtin" && src !== "builtin") return false;
  if (source === "custom" && src === "builtin") return false;

  const perms = plugin.permissions || [];
  if (cat === "ai" && !perms.includes("llm:invoke")) return false;
  if (cat === "network" && !perms.includes("network:outbound")) return false;
  if (cat === "scheduler" && !perms.includes("scheduler:register")) return false;
  if (
    cat === "capture" &&
    !perms.includes("records:write") &&
    !perms.includes("attachments:write") &&
    !perms.includes("tasks:write")
  ) {
    return false;
  }
  if (
    cat === "analysis" &&
    !perms.includes("knowledge:read") &&
    !perms.includes("knowledge:write") &&
    !perms.includes("problems:read") &&
    !perms.includes("reports:read")
  ) {
    return false;
  }
  if (cat === "configurable" && !(plugin.settings_schema || []).length) return false;

  return true;
}

function renderPluginsSection(pluginsRes, prefsRes = { pinned: [], hidden: [] }) {
  if (pluginsRes._error) {
    return `<div class="settings-row-meta">插件列表加载失败: ${escapeHtml(pluginsRes._error)}</div>`;
  }
  const items = pluginsRes.items || [];
  if (!items.length) {
    return `<div style="color:var(--color-text-muted);font-size:13px">暂未发现已安装插件，可将插件包放入 <code>plugins/&lt;plugin-id&gt;/</code> 目录后刷新。</div>`;
  }
  const pinnedSet = new Set(prefsRes?.pinned || []);
  const hiddenSet = new Set(prefsRes?.hidden || []);
  const rowsHtml = items
    .map((p, idx) => {
      const schemaLen = (p.settings_schema || []).length;
      const perms = (p.permissions || []).map((perm) => `<span class="badge">${escapeHtml(perm)}</span>`).join(" ");
      const sidebarBadge = pinnedSet.has(p.id)
        ? `<span class="badge badge-primary">⭐ 已置顶</span>`
        : hiddenSet.has(p.id)
          ? `<span class="badge badge-warning">🙈 仅后台运行</span>`
          : "";
      return `
      <div class="settings-row plugin-order-row" data-plugin-id="${escapeHtml(p.id)}">
        <div class="settings-row-main" style="display:flex;align-items:flex-start;gap:10px">
          <span class="plugin-drag-handle" title="按住鼠标上下拖拽排序" aria-label="拖拽排序">⋮⋮</span>
          <div style="flex:1;min-width:0">
            <div class="settings-row-title">
              <span>${escapeHtml(p.name)}</span>
              <code>${escapeHtml(p.id)}@${escapeHtml(p.version)}</code>
              ${p.category_label ? `<span class="badge">${escapeHtml(p.category_icon || "🧩")} ${escapeHtml(p.category_label)}</span>` : ""}
              ${p.source === "custom" ? `<span class="badge badge-primary">自定义</span>` : `<span class="badge">内置</span>`}
              ${
                p.load_error
                  ? `<span class="badge badge-danger">加载异常</span>`
                  : p.enabled
                    ? `<span class="badge badge-success">已启用</span>`
                    : `<span class="badge">已停用</span>`
              }
              ${sidebarBadge}
            </div>
            <div class="settings-row-meta">
              ${escapeHtml(p.description || "")}
              ${p.health ? `<div data-plugin-health style="overflow-wrap:anywhere">
                ${escapeHtml(({ready:"已就绪", disabled:"已停用", warning:"需核查", error:"加载失败"})[p.health.state] || "未知")}
                · 主程序 ${escapeHtml(p.health.host || "未知")}（最低 ${escapeHtml(String(p.min_app_version || "未声明"))}） · 依赖与版本${p.health.compatible ? "检查通过" : "需核查"}
                · 作业 ${escapeHtml(p.health.job || "无")} ${escapeHtml(p.health.last_run || "")}
                · 最近事件 ${p.health.event_ok == null ? "暂无" : p.health.event_ok ? "成功" : "失败"}
                ${p.depends_on?.length ? `<div>依赖 · ${escapeHtml(p.depends_on.join("、"))}</div>` : ""}
                ${p.affected_plugins?.length ? `<div>停用影响（含间接依赖） · ${escapeHtml(p.affected_plugins.join("、"))}</div>` : ""}
                ${p.required_by?.length ? `<div>被依赖 · ${escapeHtml(p.required_by.join("、"))}</div>` : ""}
                ${p.health.issues.map(msg => `<div style="color:var(--color-danger)">${escapeHtml(msg)}</div>`).join("")}
              </div>` : ""}
              ${p.event_topics?.length ? `<div data-event-topics style="overflow-wrap:anywhere">事件订阅${p.enabled ? "" : "（已暂停）"} · ${p.event_topics.map(topic => escapeHtml(topic === "*" ? "全部事件" : topic)).join("、")}</div>` : ""}
              ${perms ? `<div style="margin-top:4px;display:flex;gap:4px;flex-wrap:wrap">${perms}</div>` : ""}
              ${p.load_error ? `<div style="color:var(--color-danger);margin-top:4px">错误: ${p.recovery_failed ? "恢复失败，插件已隔离，需检查恢复记录" : escapeHtml(p.load_error)}</div>` : ""}
            </div>
          </div>
        </div>
        <div class="settings-row-actions">
          <button type="button" class="btn btn-sm btn-ghost" data-move-plugin="up" data-plugin-id="${escapeHtml(p.id)}" title="上移"${idx === 0 ? " disabled" : ""}>↑</button>
          <button type="button" class="btn btn-sm btn-ghost" data-move-plugin="down" data-plugin-id="${escapeHtml(p.id)}" title="下移"${idx === items.length - 1 ? " disabled" : ""}>↓</button>
          ${
            !p.load_error && schemaLen > 0
              ? `<button class="btn btn-sm" data-config-plugin="${escapeHtml(p.id)}">配置</button>`
              : ""
          }
          ${
            !p.load_error
              ? `<button class="btn btn-sm ${p.enabled ? "" : "btn-primary"}" data-toggle-plugin="${escapeHtml(p.id)}">${p.enabled ? "停用" : "启用"}</button>`
              : ""
          }
          ${
            p.removable
              ? `<button class="btn btn-sm btn-danger" data-uninstall-plugin="${escapeHtml(p.id)}" data-plugin-name="${escapeHtml(p.name)}">卸载</button>`
              : ""
          }
        </div>
      </div>`;
    })
    .join("");
  return `
    <div class="plugin-filter-bar" role="search" aria-label="插件筛选">
      <input
        type="search"
        id="plugin-filter-q"
        class="input plugin-filter-search"
        placeholder="搜索插件名称、ID、描述或权限..."
        aria-label="搜索插件"
      />
      <select id="plugin-filter-status" class="select select-sm plugin-filter-select" aria-label="按状态筛选">
        <option value="all">全部状态</option>
        <option value="enabled">已启用</option>
        <option value="disabled">已禁用</option>
        <option value="error">加载或运行异常</option>
      </select>
      <select id="plugin-filter-source" class="select select-sm plugin-filter-select" aria-label="按来源筛选">
        <option value="all">全部来源</option>
        <option value="builtin">内置插件</option>
        <option value="custom">自定义上传</option>
      </select>
      <select id="plugin-filter-cat" class="select select-sm plugin-filter-select" aria-label="按能力筛选">
        <option value="all">全部能力</option>
        <option value="ai">AI 增强</option>
        <option value="network">联网抓取</option>
        <option value="scheduler">定时任务</option>
        <option value="capture">采集录入</option>
        <option value="analysis">知识与复盘</option>
        <option value="configurable">可配置参数</option>
      </select>
      <span id="plugin-filter-count" class="plugin-filter-count">显示 ${items.length} / ${items.length}</span>
      <button type="button" id="plugin-filter-reset" class="btn btn-sm" disabled>↺ 清空筛选</button>
    </div>
    <div id="plugin-order-hint" style="font-size:12px;color:var(--color-text-muted);margin-bottom:8px">提示：按住左侧 <code>⋮⋮</code> 鼠标上下拖拽，或点击 <code>↑ / ↓</code> 即可自定义插件显示顺序，侧边栏、工作台挂件与详情操作同步更新。</div>
    <div id="plugin-order-list" class="plugin-order-list">${rowsHtml}</div>
    <div id="plugin-filter-empty" class="plugin-filter-empty hidden">
      <span>没有符合当前筛选条件的插件</span>
      <button type="button" class="btn btn-sm" data-clear-plugin-filter>清空筛选条件</button>
    </div>`;
}

function openPluginSettingsModal(plugin, onSaved) {
  const schema = plugin.settings_schema || [];
  const cfg = plugin.config || {};
  const fieldsHtml = schema
    .map((item) => {
      const key = item.key;
      const label = item.label || key;
      const ftype = item.type || "string";
      const val = cfg[key];
      if (ftype === "boolean") {
        return `
          <div class="form-group">
            <label class="settings-check-label">
              <input type="checkbox" data-plg-field="${escapeHtml(key)}" data-ftype="boolean" ${val ? "checked" : ""} />
              ${escapeHtml(label)}
            </label>
          </div>`;
      }
      if (ftype === "select") {
        const opts = (item.options || [])
          .map((opt) => `<option value="${escapeHtml(opt)}" ${val === opt ? "selected" : ""}>${escapeHtml(opt)}</option>`)
          .join("");
        return `
          <div class="form-group">
            <label class="form-label">${escapeHtml(label)}</label>
            <select class="select" data-plg-field="${escapeHtml(key)}" data-ftype="select">${opts}</select>
          </div>`;
      }
      if (ftype === "secret") {
        const configured = Boolean(cfg[`${key}_configured`]);
        const ph = configured ? `已配置 (${cfg[`${key}_masked`] || "●●●●●"})，留空保留原值` : "请输入秘钥（加密保存）";
        return `
          <div class="form-group">
            <label class="form-label">${escapeHtml(label)}</label>
            <input type="password" class="input" autocomplete="new-password" data-plg-field="${escapeHtml(key)}" data-ftype="secret" placeholder="${escapeHtml(ph)}" />
          </div>`;
      }
      if (ftype === "number") {
        const minAttr = item.min !== undefined && item.min !== null ? `min="${escapeHtml(item.min)}"` : "";
        const maxAttr = item.max !== undefined && item.max !== null ? `max="${escapeHtml(item.max)}"` : "";
        const phAttr = item.min === 0 && (item.max === undefined || item.max === null) ? `placeholder="0 表示不限制"` : "";
        return `
          <div class="form-group">
            <label class="form-label">${escapeHtml(label)}</label>
            <input type="number" class="input" ${minAttr} ${maxAttr} ${phAttr} data-plg-field="${escapeHtml(key)}" data-ftype="number" value="${escapeHtml(val ?? item.default ?? "")}" />
          </div>`;
      }
      return `
        <div class="form-group">
          <label class="form-label">${escapeHtml(label)}</label>
          <input type="text" class="input" data-plg-field="${escapeHtml(key)}" data-ftype="string" value="${escapeHtml(val ?? item.default ?? "")}" />
        </div>`;
    })
    .join("");

  openModal({
    title: `插件配置：${plugin.name}`,
    bodyHtml: fieldsHtml || "<p>该插件无配置项</p>",
    footerHtml: `<button class="btn" id="plg-cfg-cancel">取消</button><button class="btn btn-primary" id="plg-cfg-save">保存配置</button>`,
    onMount: (box, close) => {
      box.querySelector("#plg-cfg-cancel").onclick = close;
      box.querySelector("#plg-cfg-save").onclick = async () => {
        const payload = {};
        box.querySelectorAll("[data-plg-field]").forEach((el) => {
          const k = el.dataset.plgField;
          const ft = el.dataset.ftype;
          if (ft === "boolean") payload[k] = el.checked;
          else if (ft === "number") payload[k] = Number(el.value);
          else if (ft === "secret") {
            if (el.value.trim() !== "") payload[k] = el.value.trim();
          } else payload[k] = el.value;
        });
        try {
          await api.put(`/plugins/${encodeURIComponent(plugin.id)}/settings`, { config: payload });
          close();
          showToast("插件配置已保存", "success");
          onSaved();
        } catch (err) {
          showToast(err.message || "保存插件配置失败", "error");
        }
      };
    },
  });
}

// These reads do not authorize writes. A failed or slow request must not replace the page.
function bindSyncReads(container, cfg) {
  const label = container.querySelector("#sync-state-label");
  const detail = container.querySelector("#sync-state-detail");
  const syncBadge = container.querySelector('[data-settings-module="sync"] summary .badge');
  const prefix = cfg.sync_enabled ? "已启用" : "未启用";
  const area = container.querySelector("#conflicts-area");
  const count = container.querySelector('[data-settings-module="conflicts"] summary .badge');

  async function readStatus() {
    detail.textContent = "正在读取同步状态…";
    try {
      const syncSt = await getSyncOverview();
      if (!detail.isConnected) return;
      label.textContent = syncStatusLabel(syncSt);
      detail.innerHTML = `最近同步: ${escapeHtml(syncSt.last_sync_at || "尚未同步")} · 已同步 ${escapeHtml(syncSt.files_synced ?? "未知")} 文件 · 失败 ${escapeHtml(syncSt.files_failed ?? "未知")}
        ${syncSt.error_message ? `<br/>提示: ${escapeHtml(syncSt.error_message)}` : ""}
        ${syncSt.error_code === "SOURCE_ANOMALOUS_SHRINK" ? "<br/>请先检查本地挂载和远端差异。清空后重新使用时，可配置无删除上传模式，保留远端独有文件。" : ""}`;
    } catch {
      label.textContent = "状态未知";
      detail.innerHTML = '无法读取同步状态，请检查连接。 <button id="retry-sync-status" class="btn btn-sm">重试</button>';
      detail.querySelector("button").onclick = readStatus;
    }
    syncBadge.textContent = `${prefix} · ${label.textContent}`;
  }

  async function readConflicts() {
    area.textContent = "正在读取冲突列表…";
    count.textContent = "读取中…";
    let conflicts;
    try {
      conflicts = await api.get("/sync/conflicts", { signal: AbortSignal.timeout?.(15000) });
      if (!Array.isArray(conflicts?.items) || conflicts.total !== conflicts.items.length) {
        throw new Error("冲突列表响应不完整");
      }
    } catch {
      count.textContent = "未读取";
      area.innerHTML = '无法读取同步冲突列表。 <button id="retry-conflicts" class="btn btn-sm">重试</button>';
      area.querySelector("button").onclick = readConflicts;
      return;
    }
    if (!area.isConnected) return;
    count.textContent = conflicts.total ? `${conflicts.total} 待处理` : "无冲突";
    area.innerHTML = conflicts.items.length
      ? conflicts.items
          .map(
            (c) => `
          <div style="padding:10px 0;border-bottom:1px solid var(--color-border);display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
            <div>
              <strong>${escapeHtml(c.conflict_path)}</strong>
              <div style="font-size:12px;color:var(--color-text-muted)">原文件: ${escapeHtml(c.original_path)}</div>
            </div>
            <div style="display:flex;gap:6px">
              <button class="btn btn-sm" data-diff-conf="${escapeHtml(c.conflict_path)}">对比 Diff</button>
              <button class="btn btn-sm" data-res-orig="${escapeHtml(c.conflict_path)}">保留本地原版</button>
              <button class="btn btn-sm btn-primary" data-res-conf="${escapeHtml(c.conflict_path)}">采用冲突副本</button>
            </div>
          </div>`
          )
          .join("")
      : `<div style="color:var(--color-text-muted);font-size:13px">暂无冲突文件</div>`;
    area.querySelectorAll("[data-diff-conf]").forEach((btn) => {
      btn.onclick = () =>
        runWithGuard(btn, "加载中…", async () => {
          try {
            const res = await api.get(`/sync/conflicts/diff?conflict_path=${encodeURIComponent(btn.dataset.diffConf)}`);
            openConflictDiffModal(res);
          } catch (err) {
            showToast(err.message || "获取 Diff 失败", "error");
          }
        });
    });
    area.querySelectorAll("[data-res-orig]").forEach((btn) => {
      btn.onclick = () =>
        runWithGuard(btn, "处理中…", async () => {
          try {
            await api.post("/sync/conflicts/resolve", { conflict_path: btn.dataset.resOrig, keep: "original" });
            if (!btn.isConnected) return;
            showToast("已保留本地原版并清理冲突副本", "success");
            renderSettings(container);
          } catch (err) {
            if (btn.isConnected) {
              showToast(err.message || "处理冲突失败", "error");
            }
          }
        });
    });
    area.querySelectorAll("[data-res-conf]").forEach((btn) => {
      btn.onclick = () =>
        runWithGuard(btn, "处理中…", async () => {
          try {
            await api.post("/sync/conflicts/resolve", { conflict_path: btn.dataset.resConf, keep: "conflict" });
            if (!btn.isConnected) return;
            await refreshLookups();
            if (!btn.isConnected) return;
            showToast("已采用冲突副本并已同步重建索引", "success");
            renderSettings(container);
          } catch (err) {
            if (btn.isConnected) {
              showToast(err.message || "处理冲突失败", "error");
            }
          }
        });
    });
  }

  readStatus();
  readConflicts();
}

export async function renderSettings(container, { query } = {}) {
  container.innerHTML = skeletonLines(6);
  const marker = container.firstElementChild;
  let settingsHeader = null;
  const reload = () => renderSettings(container, { query });
  try {
    if (!await recoveryReady(container, reload)) return;
    const [cfg, llmCfg, tokensRes, channelsRes, schedule, bkSchedule, archivesRes, systemArchives, sharesRes, pluginsRes, pluginPrefsRes, uninstalledRes, initPreviewRes] = await Promise.all([
      api.get("/system/config", { signal: AbortSignal.timeout?.(15000) }),
      safeGet("/system/llm-config", {
        api_url: "https://api.deepseek.com",
        raw_api_url: "",
        model: "deepseek-chat",
        raw_model: "",
        configured: false,
        api_key_masked: "",
        key_source: "none",
        has_db_key: false,
      }),
      safeGet("/tokens", { items: [], total: 0 }),
      safeGet("/notifications/channels", { items: [], total: 0 }),
      safeGet("/notifications/schedule", {
        daily_summary_enabled: false,
        daily_summary_time: "21:00",
        overdue_reminder_enabled: false,
        overdue_reminder_time: "09:30",
        last_daily_push_date: "",
        last_overdue_push_date: "",
      }),
      safeGet("/backup/schedule", {
        auto_backup_enabled: false,
        auto_backup_time: "03:00",
        auto_backup_keep: 7,
        last_auto_backup_date: "",
      }),
      safeGet("/backup/archives", { items: [], total: 0 }),
      safeGet(systemArchivesPath, { items: [] }),
      safeGet(buildShareFilterQuery(shareFilterState), { items: [], total: 0 }),
      safeGet("/plugins", { items: [], total: 0 }),
      safeGet("/plugins/preferences", { pinned: [], hidden: [], categories: [] }),
      safeGet("/plugins/uninstalled", { items: [], total: 0 }),
      safeGet("/system/initialize/preview", { resources: [] }),
    ]);

    if (marker !== container.firstElementChild) return;
    if (!cfg?.version || typeof cfg.sync_enabled !== "boolean") throw new Error("系统配置响应不完整");
    const channelsMap = new Map((channelsRes.items || []).map((c) => [c.id, c]));
    const pluginsMap = new Map((pluginsRes.items || []).map((p) => [p.id, p]));
    const initResourceMap = new Map((initPreviewRes.resources || []).map((r) => [r.id, r]));
    const openModules = loadOpenSettingsModules();
    if (["sync","backup"].includes(query?.get?.("module"))) openModules.add(query.get("module"));
    const requestedPluginId = query?.get?.("plugin") || "";
    if (requestedPluginId) {
      openModules.add("plugins");
    }
    const inactiveTokensCount = (tokensRes.items || []).filter((t) => !t.is_active).length;
    const inactiveSharesCount = (sharesRes.items || []).filter((s) => !s.is_active && !s.suspended).length;

    const syncBodyHtml = `
      <p style="font-size:13px;color:var(--color-text-secondary)">
        同步开关: <strong>${cfg.sync_enabled ? "已启用" : "未启用"}</strong> ·
        间隔: ${cfg.sync_interval}s ·
        状态: <span class="badge" id="sync-state-label">读取中…</span>
      </p>
      <p style="font-size:12px;color:var(--color-text-muted)">
        WebDAV: ${escapeHtml(cfg.webdav_url || "未配置")} · 用户: ${escapeHtml(cfg.webdav_user || "-")} · 密码: ${escapeHtml(cfg.webdav_pass_masked || "-")}
      </p>
      <p id="sync-state-detail" role="status" class="settings-row-meta"></p>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button class="btn btn-primary btn-sm" id="set-sync-trigger">手动同步</button>
        <button class="btn btn-sm" id="set-sync-test">测试连接</button>
        <button class="btn btn-sm" id="set-sync-preview">🔍 检查远端差异</button>
        <button class="btn btn-sm" id="set-sync-pull">⬇️ 双向拉取合并</button>
        <button class="btn btn-sm" id="set-sync-logs">查看同步日志</button>
      </div>
    `;

    const backupBodyHtml = `
      <section id="inspection" style="margin-bottom:18px">
        <h4>数据巡检</h4>
        <p class="settings-row-meta">按系统时区每天 04:00 后检查原库、文件和索引，并解密验真最新系统包。期间暂停写入，请预留内存和临时空间。仅在站内提醒。</p>
        <button class="btn btn-sm" id="inspect-policy" disabled>读取计划中</button>
        <button class="btn btn-sm" id="inspect-now">立即巡检</button>
        <p id="inspect-result" role="status" style="overflow-wrap:anywhere"></p>
        <button class="btn btn-sm" id="inspect-cost">查看查询与资源</button>
        <div id="inspect-metrics" role="status"></div>
      </section>
      <section id="system-archives" style="margin-bottom:18px">
        <h4>加密系统备份</h4>
        <p class="settings-row-meta">包含 SQLite、正文、附件和插件数据。密钥与环境配置须另行保管。系统包仅在独立空目录恢复，不能用下方 ZIP 导入。</p>
        <button class="btn btn-primary btn-sm" id="system-create">创建加密系统包</button>
        <button class="btn btn-sm" id="system-refresh">刷新列表</button>
        <div role="status" style="overflow-wrap:anywhere;margin:8px 0"></div>
        <div data-system-list>${systemArchiveRows(systemArchives)}</div>
      </section>
      <h4>内容 ZIP 与本地快照</h4>
      <p class="settings-row-meta">只包含工作区文件，不含原数据库和插件私有数据。</p>
      <p style="font-size:13px;color:var(--color-text-secondary)">
        SQLite 大小: ${(cfg.db_size_bytes / 1024).toFixed(1)} KB · 业务文件数: ${cfg.total_files}
      </p>
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:10px">
        <button class="btn btn-primary btn-sm" id="set-zip-export">📦 导出 ZIP 备份</button>
        <select id="set-zip-import-mode" class="select" style="width:190px;height:32px;padding:4px 8px" title="选择 ZIP 导入或快照恢复模式">
          <option value="merge" selected>合并导入 (merge · 保留包外文件)</option>
          <option value="replace">全量替换 (replace · 移除包外文件)</option>
        </select>
        <label class="btn btn-sm">
          📥 导入 ZIP 恢复
          <input type="file" id="set-zip-import" accept=".zip" class="hidden" />
        </label>
        <button class="btn btn-sm" id="bk-archive-now">📦 生成本地快照</button>
      </div>
      <div id="set-zip-import-status" role="status" style="font-size:12px;color:var(--color-text-muted);margin-bottom:10px"></div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px">
        <button class="btn btn-sm" id="set-rebuild">🔧 重建 SQLite 索引</button>
        <button class="btn btn-sm" id="set-governance">数据治理预览</button>
        <button class="btn btn-sm" id="set-integrity">🔍 数据完整性检查</button>
        <button class="btn btn-sm" id="set-trash-clean">🗑 清理 30 天前回收站</button>
        <a href="#/notes?view=trash" class="btn btn-sm">🗂 查看回收站</a>
      </div>
      ${
        bkSchedule._error
          ? `<div class="settings-row-meta" style="margin-bottom:8px">自动备份配置加载失败: ${escapeHtml(bkSchedule._error)}</div>`
          : ""
      }
      <div class="settings-sched-row" style="margin-bottom:12px">
        <div class="settings-sched-head">
          <label class="settings-check-label">
            <input type="checkbox" id="bk-sched-en" ${bkSchedule.auto_backup_enabled ? "checked" : ""} />
            每日自动本地备份
          </label>
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
            <input id="bk-sched-time" type="time" class="input settings-time-input" value="${escapeHtml(bkSchedule.auto_backup_time || "03:00")}" title="备份时间" />
            <label style="font-size:12px;color:var(--color-text-secondary);display:inline-flex;align-items:center;gap:4px">
              保留
              <input id="bk-sched-keep" type="number" min="1" max="90" class="input" style="width:68px;height:32px;padding:4px 8px" value="${Number(bkSchedule.auto_backup_keep || 7)}" />
              份
            </label>
            <button class="btn btn-sm" id="bk-preview">预览下次轮换</button>
            <button class="btn btn-primary btn-sm" id="bk-sched-save">保存备份计划</button>
          </div>
        </div>
        <div class="settings-row-meta">
          按 ${escapeHtml(cfg.tz)} 时间执行。错过计划时间后，当天补跑一次，不补往日。到点后启用也会触发。
          手动与自动 ZIP 共用保留份数，超出后删除最旧的 ZIP。加密系统备份独立保留。
          ${bkSchedule.last_auto_backup_date ? `<div>上次自动备份: ${escapeHtml(bkSchedule.last_auto_backup_date)}</div>` : ""}
        </div>
      </div>
      <div style="font-size:12px;font-weight:600;color:var(--color-text-secondary);margin-bottom:6px">
        本地快照归档 (${(archivesRes.items || []).length})
      </div>
      <div id="bk-archives-area">${renderArchivesSection(archivesRes)}</div>
    `;

    const tokensBodyHtml = `
      <div class="settings-module-toolbar">
        ${inactiveTokensCount > 0 ? `<button class="btn btn-sm" id="set-tokens-clean">清理已失效 (${inactiveTokensCount})</button>` : ""}
        <button class="btn btn-primary btn-sm" id="set-token-new">+ 新建采集 Token</button>
      </div>
      <p style="font-size:12px;color:var(--color-text-muted);margin:0 0 10px 0">
        外部快捷指令、脚本或自动化工具可通过 <code>POST ${escapeHtml(window.location.origin)}/api/v1/ingest/inbox</code> 携带请求头 <code>X-Worklog-Token</code> 直接写入收件箱。
      </p>
      <div id="tokens-area">${renderTokensSection(tokensRes)}</div>
    `;

    const notificationsBodyHtml = `
      <div class="settings-module-toolbar">
        <button class="btn btn-primary btn-sm" id="set-channel-add">+ 添加推送渠道</button>
      </div>
      ${
        schedule._error
          ? `<div class="settings-row-meta" style="margin-bottom:10px">定时配置加载失败: ${escapeHtml(schedule._error)}</div>`
          : ""
      }
      <div class="settings-sched-grid">
        <div class="settings-sched-row">
          <div class="settings-sched-head">
            <label class="settings-check-label">
              <input type="checkbox" id="push-daily-en" ${schedule.daily_summary_enabled ? "checked" : ""} />
              每日工作汇总
            </label>
            <input id="push-daily-time" type="time" class="input settings-time-input" value="${escapeHtml(schedule.daily_summary_time || "21:00")}" />
          </div>
          ${
            schedule.last_daily_push_date
              ? `<div class="settings-row-meta">上次自动推送: ${escapeHtml(schedule.last_daily_push_date)}</div>`
              : `<div class="settings-row-meta">按时区 (${escapeHtml(cfg.tz)}) 每日定时触发</div>`
          }
        </div>
        <div class="settings-sched-row">
          <div class="settings-sched-head">
            <label class="settings-check-label">
              <input type="checkbox" id="push-overdue-en" ${schedule.overdue_reminder_enabled ? "checked" : ""} />
              今日与逾期任务提醒
            </label>
            <input id="push-overdue-time" type="time" class="input settings-time-input" value="${escapeHtml(schedule.overdue_reminder_time || "09:30")}" />
          </div>
          ${
            schedule.last_overdue_push_date
              ? `<div class="settings-row-meta">上次自动推送: ${escapeHtml(schedule.last_overdue_push_date)}</div>`
              : `<div class="settings-row-meta">仅在存在到期或逾期任务时推送</div>`
          }
        </div>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px">
        <button class="btn btn-primary btn-sm" id="set-push-save-sched">保存定时设置</button>
        <button class="btn btn-sm" id="set-push-now-daily">立即推送日报摘要</button>
        <button class="btn btn-sm" id="set-push-now-overdue">立即推送逾期提醒</button>
        <button class="btn btn-sm" id="set-push-logs">查看推送日志</button>
      </div>
      <div id="channels-area">${renderChannelsSection(channelsRes)}</div>
    `;

    const sharesBodyHtml = `
      <div class="share-filter-bar">
        <input id="share-filter-q" class="input" style="flex:1;min-width:180px" placeholder="搜索分享标题或分享码…" value="${escapeHtml(shareFilterState.q)}" />
        <select id="share-filter-type" class="select" style="width:120px">
          <option value="">全部类型</option>
          <option value="record" ${shareFilterState.entity_type === "record" ? "selected" : ""}>工作记录</option>
          <option value="knowledge" ${shareFilterState.entity_type === "knowledge" ? "selected" : ""}>知识文档</option>
          <option value="report" ${shareFilterState.entity_type === "report" ? "selected" : ""}>工作报告</option>
        </select>
        <select id="share-filter-status" class="select" style="width:115px">
          <option value="">全部状态</option>
          <option value="active" ${shareFilterState.status === "active" ? "selected" : ""}>生效中</option>
          <option value="revoked" ${shareFilterState.status === "revoked" ? "selected" : ""}>已吊销</option>
          <option value="expired" ${shareFilterState.status === "expired" ? "selected" : ""}>已过期</option>
          <option value="inactive" ${shareFilterState.status === "inactive" ? "selected" : ""}>已失效</option>
        </select>
        <select id="share-filter-pw" class="select" style="width:115px">
          <option value="">全部权限</option>
          <option value="true" ${shareFilterState.has_password === "true" ? "selected" : ""}>🔐 加密</option>
          <option value="false" ${shareFilterState.has_password === "false" ? "selected" : ""}>公开</option>
        </select>
        <button type="button" class="btn btn-sm" id="share-filter-reset">重置</button>
      </div>
      <div class="share-batch-bar">
        <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
          <label class="settings-check-label">
            <input type="checkbox" id="share-select-all" />
            全选当前 (<span id="share-total-count">${(sharesRes.items || []).length}</span>)
          </label>
          <span id="share-selected-count" style="font-size:12px;color:var(--color-text-muted)">已选 0 项</span>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          <button type="button" class="btn btn-sm btn-danger" id="share-batch-revoke" disabled>批量吊销</button>
          <button type="button" class="btn btn-sm btn-danger" id="share-batch-delete" disabled>批量永久删除</button>
          ${inactiveSharesCount > 0 ? `<button type="button" class="btn btn-sm" id="set-shares-clean">清理已失效 (${inactiveSharesCount})</button>` : ""}
        </div>
      </div>
      <div id="shares-area">${renderSharesSection(sharesRes)}</div>
    `;

    const llmBodyHtml = `
      <p style="font-size:12px;color:var(--color-text-muted);margin:0 0 10px">
        支持任何兼容 OpenAI Chat Completions 协议的模型服务（DeepSeek、OpenAI、SiliconFlow、Ollama 等）。保存后全局（智能总结、早报、标签建议、RAG 问答、各扩展插件）即时生效，密钥经主密钥加密保存在本地数据库。
      </p>
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px">
        <span style="font-size:12px;color:var(--color-text-secondary);align-self:center">快速预设：</span>
        <button type="button" class="btn btn-sm btn-ghost" data-llm-preset="deepseek">DeepSeek</button>
        <button type="button" class="btn btn-sm btn-ghost" data-llm-preset="openai">OpenAI</button>
        <button type="button" class="btn btn-sm btn-ghost" data-llm-preset="siliconflow">SiliconFlow</button>
        <button type="button" class="btn btn-sm btn-ghost" data-llm-preset="ollama">Ollama 本地</button>
      </div>
      <div class="grid-3" style="gap:10px;margin-bottom:10px">
        <div class="form-group" style="margin:0">
          <label class="form-label" for="llm-api-url">API Base URL</label>
          <input type="text" class="input" id="llm-api-url" value="${escapeHtml(llmCfg.raw_api_url || llmCfg.api_url || "https://api.deepseek.com")}" placeholder="https://api.deepseek.com" />
        </div>
        <div class="form-group" style="margin:0">
          <label class="form-label" for="llm-model">模型名称 (Model)</label>
          <input type="text" class="input" id="llm-model" value="${escapeHtml(llmCfg.raw_model || llmCfg.model || "deepseek-chat")}" placeholder="deepseek-chat" />
        </div>
        <div class="form-group" style="margin:0">
          <label class="form-label" for="llm-api-key">API Key（本地 Ollama 可填 ollama）</label>
          <input type="password" class="input" id="llm-api-key" autocomplete="new-password" placeholder="${escapeHtml(llmCfg.configured ? `已配置 (${llmCfg.api_key_masked || "●●●●●"})，留空保持不变` : "sk-...")}" />
        </div>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
        <button type="button" class="btn btn-sm btn-primary" id="llm-save-btn">💾 保存 AI 配置</button>
        <button type="button" class="btn btn-sm" id="llm-test-btn">🔌 测试连通性</button>
        ${llmCfg.has_db_key ? `<button type="button" class="btn btn-sm btn-danger" id="llm-clear-key-btn">🗑️ 清除已存密钥</button>` : ""}
        <span id="llm-test-result" style="font-size:12px;color:var(--color-text-secondary)"></span>
      </div>
    `;

    const pluginsBodyHtml = `
      <div class="settings-module-toolbar">
        <a href="#/apps" class="btn btn-sm btn-primary" id="settings-open-apps-btn">🧩 全部插件应用中心（置顶/隐藏/分组）</a>
        <label class="btn btn-sm" style="cursor:pointer">
          📦 上传安装插件 (.zip)
          <input type="file" id="plugin-zip-input" accept=".zip" class="hidden" />
        </label>
        ${
          (uninstalledRes.items || []).length > 0
            ? `<button class="btn btn-sm" id="plugin-restore-btn">↺ 已卸载内置插件 (${(uninstalledRes.items || []).length})</button>`
            : ""
        }
        <button class="btn btn-sm" id="plugin-order-reset-btn" title="恢复插件默认字母排序">↺ 默认顺序</button>
        <button class="btn btn-sm" id="plugin-sched-btn">⏱️ 定时任务监控</button>
      </div>
      <div id="plugins-area">${renderPluginsSection(pluginsRes, pluginPrefsRes)}</div>
    `;

    const resetPlugins = initResourceMap.get("plugins_data")?.plugins || [];
    const pluginPicker = `
      <section id="init-plugin-picker" hidden>
        <p>选择要清理运行数据的插件。默认保留下方列出的规则和订阅。另选「插件配置」会重置所有插件的设置和密钥。</p>
        <div class="settings-module-toolbar">
          <input type="search" class="form-input" id="init-plugin-search" placeholder="按名称或 ID 筛选插件" aria-label="筛选插件" />
          <button type="button" class="btn btn-sm" id="init-plugin-add">选中筛选结果</button>
          <button type="button" class="btn btn-sm" id="init-plugin-clear">清空插件选择</button>
          <span id="init-plugin-count" role="status"></span>
        </div>
        <div class="sys-init-grid">
          ${resetPlugins.map(p => `
            <div class="init-plugin-row">
              <label><input type="checkbox" data-init-plugin="${escapeHtml(p.id)}" ${p.unavailable ? "disabled" : ""} />
                <strong>${escapeHtml(p.name)}</strong> · ${escapeHtml(p.id)}</label>
              ${p.unavailable ? "声明异常，无法初始化" : p.definitions
                ? `<label class="init-definitions"><input type="checkbox" disabled /> 同时清除 ${escapeHtml(p.definitions)}</label>`
                : '<div class="sys-init-item-desc">将清空此插件全部私有文件</div>'}
            </div>`).join("")}
        </div>
        ${resetPlugins.length ? "" : "没有可用插件，请刷新预览并检查服务版本。"}
      </section>`;
    const sysInitBodyHtml = `
      <div class="settings-module-toolbar">
        <button type="button" class="btn btn-sm" id="sys-init-sel-business">仅业务数据</button>
        <button type="button" class="btn btn-sm" id="sys-init-sel-all">全选</button>
        <button type="button" class="btn btn-sm" id="sys-init-sel-none">清空选择</button>
        <button type="button" class="btn btn-sm btn-danger" id="sys-init-run" disabled>🧹 初始化所选资源 (0)</button>
      </div>
      <p style="font-size:12px;color:var(--color-text-muted);margin:0 0 8px 0">
        勾选要重置的资源，输入 <code>INIT</code> 与管理员密码确认。插件运行数据和插件配置可分别勾选。请先核对影响范围和恢复点，卸载自定义插件会同时移除该插件设置。
      </p>
      ${
        initPreviewRes._error
          ? `<div class="settings-row-meta">资源状态加载失败: ${escapeHtml(initPreviewRes._error)}</div>`
          : [
              ["business", "核心业务数据"],
              ["plugins", "插件与扩展"],
              ["system", "备份、集成与偏好设置"],
            ]
              .map(([catKey, catTitle]) => {
                const groupItems = (initPreviewRes.resources || []).filter((r) => r.category === catKey);
                if (!groupItems.length) return "";
                return `
                  <div class="sys-init-group-title">${escapeHtml(catTitle)}</div>
                  <div class="sys-init-grid">
                    ${groupItems
                      .map(
                        (item) => `
                      <label class="sys-init-item">
                        <input type="checkbox" class="sys-init-cb" data-init-res="${escapeHtml(item.id)}" data-init-cat="${escapeHtml(item.category)}" />
                        <div class="sys-init-item-main">
                          <div class="sys-init-item-head">
                            <span>${escapeHtml(item.label)}</span>
                            <span class="badge">${Number(item.count || 0)} ${escapeHtml(item.unit || "")}</span>
                          </div>
                          <div class="sys-init-item-desc">${escapeHtml(item.description)}</div>
                        </div>
                      </label>`
                      )
                      .join("")}
                  </div>
                  ${catKey === "plugins" ? pluginPicker : ""}`;
              })
              .join("")
      }
    `;

    const securityBodyHtml = `
      <p style="font-size:13px;color:var(--color-text-secondary)">
        版本: v${escapeHtml(cfg.version)} · 时区: ${escapeHtml(cfg.tz)} · LLM 扩展: ${llmCfg.configured ? `已配置 (${escapeHtml(llmCfg.model)})` : "未配置（已降级）"}
      </p>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button class="btn btn-sm" id="set-change-pw">修改管理员密码</button>
        <button class="btn btn-sm btn-danger" id="set-logout">退出登录</button>
      </div>
    `;

    container.innerHTML = `
      <div class="page-header">
        <h1 class="page-title">系统配置与数据安全</h1>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="button" class="btn btn-sm" id="settings-expand-all">展开全部模块</button>
          <button type="button" class="btn btn-sm" id="settings-collapse-all">全部折叠</button>
        </div>
      </div>

      <button class="btn btn-sm" id="btn-recovery-refresh">刷新恢复状态</button>
      <button class="btn btn-sm" id="gate-inspect">查看写入状态</button>
      <span id="gate-status" role="status"></span>

      ${renderModuleCard("sync", "🔄 WebDAV 自动同步 (rclone)", `${cfg.sync_enabled ? "已启用" : "未启用"} · 读取中…`, syncBodyHtml, { openSet: openModules })}
      ${renderModuleCard("backup", "💾 数据备份与恢复", `${cfg.total_files} 文件 · ${(archivesRes.items || []).length} 快照`, backupBodyHtml, { openSet: openModules })}
      ${renderModuleCard("tokens", "📥 外部采集 (API Token & Webhook)", `${(tokensRes.items || []).length} 个 Token`, tokensBodyHtml, { openSet: openModules })}
      ${renderModuleCard("notifications", "📣 消息推送与定时提醒", `${(channelsRes.items || []).length} 个渠道`, notificationsBodyHtml, { openSet: openModules })}
      ${renderModuleCard("conflicts", "⚠️ 同步冲突文件", "读取中…", '<div id="conflicts-area" role="status"></div>', { openSet: openModules })}
      ${renderModuleCard("shares", "🔗 只读分享链接管理", `${(sharesRes.items || []).length} 条分享`, sharesBodyHtml, { cardId: "shares-module-card", openSet: openModules })}
      ${renderModuleCard("llm", "🤖 AI 大模型与推理服务配置", llmCfg.configured ? "已启用" : "未配置", llmBodyHtml, { cardId: "llm-config-card", openSet: openModules })}
      ${renderModuleCard("plugins", `🧩 插件扩展管理 (${(pluginsRes.items || []).length})`, `${(pluginsRes.items || []).length} 个插件`, pluginsBodyHtml, { openSet: openModules })}
      ${renderModuleCard("sys-init", "🧹 系统初始化（按勾选资源重置）", initPreviewRes._error ? "预览失败" : `${initResourceMap.size} 类可勾选资源`, sysInitBodyHtml, { cardId: "sys-init-card", openSet: openModules })}
      ${renderModuleCard("security", "🔐 账户安全与系统信息", `v${cfg.version} · ${cfg.tz}`, securityBodyHtml, { openSet: openModules })}
    `;

    settingsHeader = container.firstElementChild;
    const allModuleEls = Array.from(container.querySelectorAll("details[data-settings-module]"));
    allModuleEls.forEach((det) => {
      det.addEventListener("toggle", () => {
        const mid = det.dataset.settingsModule;
        if (!mid) return;
        if (det.open) openModules.add(mid);
        else openModules.delete(mid);
        saveOpenSettingsModules(openModules);
      });
    });
    container.querySelector("#settings-expand-all")?.addEventListener("click", () => {
      allModuleEls.forEach((det) => {
        det.open = true;
        openModules.add(det.dataset.settingsModule);
      });
      saveOpenSettingsModules(openModules);
    });
    container.querySelector("#settings-collapse-all")?.addEventListener("click", () => {
      allModuleEls.forEach((det) => {
        det.open = false;
      });
      openModules.clear();
      saveOpenSettingsModules(openModules);
    });

    // WebDAV & Backup handlers
    container.querySelector("#set-sync-trigger").onclick = async () => {
      const res = await api.post("/sync/trigger");
      showToast(res.error_message || "同步请求已触发", res.status === "idle" ? "info" : "success");
      renderSettings(container);
    };

    container.querySelector("#set-sync-test").onclick = async () => {
      const res = await api.post("/sync/test-connection");
      showToast(res.message, res.ok ? "success" : "warning");
    };

    const previewBtn = container.querySelector("#set-sync-preview");
    previewBtn.onclick = () =>
      runWithGuard(previewBtn, "检查中…", async () => {
        try {
          const res = await api.get("/sync/remote-preview");
          openRemotePreviewModal(res);
        } catch (err) {
          showToast(err.message || "远端差异检查失败", "error");
        }
      });

    const pullBtn = container.querySelector("#set-sync-pull");
    pullBtn.onclick = () =>
      runWithGuard(pullBtn, "检查远端差异…", async () => {
        try {
          const { summary } = await api.get("/sync/remote-preview");
          if (!pullBtn.isConnected) return;
          const proof = await confirmDialog({
            title: "确认从 WebDAV 拉取合并",
            message: `预估仅远端 ${summary.remote_only} 项，远端较新 ${summary.remote_newer} 项，潜在冲突 ${summary.conflicts_potential} 项。将按执行时的远端内容写入本地，可能重新导入已清空的历史、更新文件和重建索引。冲突会保留副本。此操作不改变自动上传模式。`,
            confirmText: "确认拉取合并",
            requireWord: "PULL",
            returnVerification: true,
          });
          if (!proof || !pullBtn.isConnected) return;
          pullBtn.textContent = "拉取合并中…";
          const res = await api.post("/sync/pull-merge", { confirm_text: proof.word });
          if (!pullBtn.isConnected) return;
          const msg = `拉取 ${res.pulled || 0}, 更新 ${res.updated || 0}, 冲突 ${res.conflicted || 0}`;
          showToast(msg, res.conflicted > 0 ? "warning" : "success");
          if (res.pulled > 0 || res.updated > 0 || res.conflicted > 0) {
            await refreshLookups();
            if (pullBtn.isConnected) {
              renderSettings(container);
            }
          }
        } catch (err) {
          if (pullBtn.isConnected) {
            showToast(err.message || "双向拉取合并失败", "error");
          }
        }
      });

    container.querySelector("#set-sync-logs").onclick = async () => {
      const res = await api.get("/sync/logs?lines=100");
      openModal({
        title: "rclone / 同步日志（已脱敏）",
        bodyHtml: `<pre style="max-height:400px;overflow:auto;font-size:12px;background:var(--color-bg-secondary);padding:10px;border-radius:6px">${escapeHtml(res.lines.join("\n") || "暂无同步日志")}</pre>`,
      });
    };

    container.querySelector("#set-zip-export").onclick = async () => {
      const { blob } = await api.download("/backup/export", "POST");
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `worklog-backup.zip`;
      a.click();
      URL.revokeObjectURL(url);
      showToast("ZIP 备份导出成功", "success");
    };

    container.querySelector("#gate-inspect").onclick = async ({currentTarget: button}) => {
      const out = container.querySelector("#gate-status");
      const labels = {
        "scheduler.notification": "通知调度", "scheduler.backup": "备份调度",
        "scheduler.plugins": "插件调度", "health.probe": "健康探针",
        "db.transaction": "数据库事务", "plugins.runtime": "插件运行",
        startup: "启动", http: "接口请求", other: "其他写入",
      };
      button.disabled = true;
      out.textContent = "读取中…";
      try {
        const state = await api.get("/system/recovery/status");
        const gate = state.gate;
        const phase = state.recovery_locked ? "写入冻结" : state.active_tx || gate.maintenance_active ? "维护中"
          : gate.active_writers ? "有写入" : "空闲";
        const details = gate.writers.map(w => (labels[w.source] || "其他") + " " + w.elapsed_ms + " ms");
        out.textContent = `当前进程${phase} · ${gate.active_writers} 个写入` + (details.length ? " · " + details.join("，") : "");
      } catch {
        out.textContent = "无法核实写入状态，请稍后刷新";
      } finally {
        button.disabled = false;
      }
    };

    bindImports(container, async () => {
      if (container.querySelector("#recovery-freeze-banner")) return reload();
      try {
        await refreshLookups();
      } catch (err) {
        showToast("关联数据刷新失败。" + escapeHtml(err.message), "error");
      }
      if (container.querySelector("#set-zip-import")) reload();
    });

    container.querySelector("#set-rebuild").onclick = async () => {
      const ok = await confirmDialog({
        title: "重建 SQLite 索引",
        message: "将扫描全部 Markdown 文件重建元数据与 FTS5 搜索索引。",
        confirmText: "开始重建",
        dangerLevel: "medium",
      });
      if (!ok) return;
      try {
        const res = await api.post("/backup/rebuild-index");
        showToast(`索引重建完成：${res.records} 条记录，耗时 ${res.duration_ms}ms`, "success");
        renderSettings(container);
      } catch (err) {
        showToast(escapeHtml(err.message || "索引重建失败"), "error");
      }
    };

    container.querySelector("#set-governance").onclick = async function () {
      this.disabled = true;
      this.textContent = "正在核查…";
      try {
        const preview = await api.get("/system/governance-preview");
        if (!this.isConnected) return;
        const groups = preview.groups.map(g => `<details class="card" style="overflow-wrap:anywhere">
          <summary>${escapeHtml(g.severity)} · ${escapeHtml(g.label)}（${Number(g.count)}）</summary>
          <p>建议处理方式 · ${escapeHtml(g.action)}</p>
          <ol>${g.samples.map(v => "<li>" + escapeHtml(v) + "</li>").join("")}</ol>
          ${g.samples.length < g.count ? "仅显示前 50 项" : ""}</details>`).join("");
        openModal({title:"数据治理预览", bodyHtml:`<div id="governance-preview"><p>只读核查，未修改数据。分组可能重叠，提示项须人工核对。操作前请验真备份。</p>
          <p>严格检查 · ${preview.consistent ? "通过" : "存在异常"}</p>
          ${groups || (preview.plans?.length ? "" : "当前规则未发现待核查项目")}
          ${(preview.plans || []).map(p=>`<p>项目计划 · ${escapeHtml(p.name)} · ${p.count == null ?
            "原件不可读或格式异常，请保留原件并核对备份" :
            `${p.baseline_error ? "历史基线异常 · " : ""}失效引用 ${Number(p.count)} 项 <a data-plan-review href="#/projects/${encodeURIComponent(p.id)}?tab=plan">定位并核对</a>`}</p>`).join("")}</div>`,
          onMount(modal, close) {
            modal.querySelectorAll("[data-plan-review]").forEach(a=>a.onclick=close);
          }});
      } catch (err) { showToast(err.message || "预览不可用，请重新核查", "error"); }
      finally { this.disabled = false; this.textContent = "数据治理预览"; }
    };

    container.querySelector("#set-integrity").onclick = async () => {
      let res;
      try {
        res = await api.get("/system/integrity-check?strict=true");
      } catch (err) {
        showToast(err.message || "完整性检查失败", "error");
        return;
      }
      openModal({
        title: "数据完整性检查报告",
        bodyHtml: `
          <p>一致性状态：<strong>${res.is_consistent ? "✅ 完全一致" : "⚠️ 发现异常"}</strong></p>
          <p>SQLite：${escapeHtml(res.sqlite_integrity || "未核验")} · 外键异常：${res.foreign_key_violations.length}</p>
          <p>附件缺失：${res.missing_attachment_files.length} · 全文索引异常：${res.fts5_mismatches.length}</p>
          <p>异常分类：${escapeHtml(res.error_categories.join("、") || "无")}</p>
          <p>磁盘 Markdown 文件总数：${res.total_md_files}</p>
          <p>磁盘缺失文件：${res.missing_files_in_disk.length}</p>
          <p>未建索引文件：${res.unindexed_files_in_disk.length}</p>
          <p>断链关联：${res.broken_relations.length}</p>
          <details><summary>跨项目关联（仅提示，含已确认）：${res.cross_project_links?.length || 0}</summary>
            ${(res.cross_project_links || []).map(link =>
              `<a href="#/notes/${encodeURIComponent(link.record_id)}">记录 ${escapeHtml(link.record_id)}</a> → ${link.kind === "task" ? "任务" : "问题"} ${escapeHtml(link.target_id)}<br>`).join("")}
          </details>
          <p>Frontmatter 损坏：${res.corrupted_frontmatter.length}</p>
        `,
      });
    };

    container.querySelector("#set-trash-clean").onclick = async () => {
      const res = await api.del("/backup/trash/cleanup?older_than_days=30");
      showToast(`已清理 ${res.removed} 个超过 30 天的回收站文件`, "info");
    };

    container.querySelector("#bk-preview").onclick = async () => {
      const keep = container.querySelector("#bk-sched-keep").valueAsNumber;
      if (!Number.isInteger(keep) || keep < 1 || keep > 90) return showToast("保留份数应为 1 至 90", "error");
      try {
        const { items } = await api.get("/backup/archives");
        const expired = items.slice(keep - 1);
        window.alert(`按保留 ${keep} 份估算，新包排首且安全检查通过时，下次创建将移除 ${expired.length} 份旧 ZIP。\n` +
          expired.map(row => row.filename).join("\n") + "\n本次预览未保存设置或删除文件。");
      } catch (err) { showToast("预览失败。" + err.message, "error"); }
    };
    const bkSaveSchedBtn = container.querySelector("#bk-sched-save");
    bkSaveSchedBtn.onclick = () => {
      const keepVal = Number(container.querySelector("#bk-sched-keep").value);
      const timeVal = container.querySelector("#bk-sched-time").value || "03:00";
      if (!Number.isInteger(keepVal) || keepVal < 1 || keepVal > 90) {
        showToast("保留份数需为 1-90 之间的整数", "warning");
        return;
      }
      const payload = {
        auto_backup_enabled: container.querySelector("#bk-sched-en").checked,
        auto_backup_time: timeVal,
        auto_backup_keep: keepVal,
      };
      runWithGuard(bkSaveSchedBtn, "保存中…", async () => {
        try {
          await api.put("/backup/schedule", payload);
          if (!bkSaveSchedBtn.isConnected) return;
          showToast("自动备份计划已保存", "success");
          renderSettings(container);
        } catch (err) {
          if (bkSaveSchedBtn.isConnected) {
            showToast(err.message || "保存自动备份计划失败", "error");
          }
        }
      });
    };

    bindSystemArchives(container);
    const policy = container.querySelector("#inspect-policy");
    const run = container.querySelector("#inspect-now");
    const result = container.querySelector("#inspect-result");
    async function inspection(action) {
      policy.disabled = run.disabled = true;
      result.textContent = action === "run" ? "正在巡检，请稍候…" : "正在读取…";
      const url = "/backup/inspection";
      try {
        const data = action === "run" ? await api.post(url) : action === "toggle"
          ? await api.put(url, { enabled: policy.dataset.enabled !== "true" }) : await api.get(url);
        policy.dataset.enabled = String(data.enabled);
        policy.textContent = data.enabled ? "停用每日巡检" : "启用每日巡检";
        result.textContent = (data.time ? "最近巡检 " + data.time : "尚无巡检结果") +
          (data.alerts.length ? " · " + data.alerts.join(" · ") : data.time ? " · 一致性及验真通过" : "");
        if (data.archive) {
          const labels = {matched:"隔离演练摘要一致", pending:"尚无匹配演练，请在下方选择对应包演练",
            failed:"演练失败", changed:"演练摘要失效", unknown:"演练记录不可用"};
          result.textContent += " · 巡检时最新包 " + data.archive.filename + " · " + labels[data.archive.drill];
        }
        policy.disabled = false;
      } catch (err) {
        policy.textContent = "请刷新核对";
        result.textContent = "未确认巡检状态，请刷新页面。" + err.message;
      } finally { run.disabled = false; }
    }
    policy.onclick = () => inspection("toggle");
    run.onclick = () => inspection("run");
    inspection("read");
    if (query?.get?.("module") === "backup") policy.scrollIntoView({block:"center"});
    const cost = container.querySelector("#inspect-cost");
    cost.onclick = async () => {
      const panel = container.querySelector("#inspect-metrics");
      cost.disabled = true;
      try {
        const m = await api.get("/system/performance");
        panel.replaceChildren();
        const summary = document.createElement("p");
        summary.textContent = `进程累计 SQLite 调用 ${m.calls} 次，≥ ${m.threshold_ms} ms 共 ${m.slow} 次。当前连接 ${m.active_connections}，事务 ${m.active_transactions}，游标 ${m.open_cursors}。峰值内存 ${m.peak_mib ?? "未知"} MiB，CPU 累计 ${m.cpu_seconds} 秒。`;
        panel.append(summary);
        for (const row of m.samples) {
          const sample = document.createElement("div");
          sample.textContent = new Date(row.at * 1000).toLocaleString() + " · " + row.operation +
            " · " + row.verb + " · " + row.duration_ms + " ms";
          panel.append(sample);
        }
      } catch (err) { panel.textContent = "监控读取失败。" + err.message; }
      finally { cost.disabled = false; }
    };
    const bkArchiveNowBtn = container.querySelector("#bk-archive-now");
    bkArchiveNowBtn.onclick = () =>
      runWithGuard(bkArchiveNowBtn, "生成中…", async () => {
        try {
          const res = await api.post("/backup/archives");
          if (!bkArchiveNowBtn.isConnected) return;
          showToast(`已生成快照 ${res.filename}`, "success");
          renderSettings(container);
        } catch (err) {
          if (bkArchiveNowBtn.isConnected) {
            showToast(err.message || "生成本地快照失败", "error");
          }
        }
      });

    container.querySelectorAll("[data-dl-archive]").forEach((btn) => {
      btn.onclick = () =>
        runWithGuard(btn, "下载中…", async () => {
          const filename = btn.dataset.dlArchive;
          try {
            const { blob } = await api.download(`/backup/archives/${encodeURIComponent(filename)}/download`);
            const url = URL.createObjectURL(blob);
            const a = document.createElement("a");
            a.href = url;
            a.download = filename;
            a.click();
            URL.revokeObjectURL(url);
            if (btn.isConnected) {
              showToast("快照下载成功", "success");
            }
          } catch (err) {
            if (btn.isConnected) {
              showToast(err.message || "下载快照失败", "error");
            }
          }
        });
    });

    container.querySelectorAll("[data-del-archive]").forEach((btn) => {
      btn.onclick = async () => {
        const filename = btn.dataset.delArchive;
        const ok = await confirmDialog({
          title: "删除本地快照",
          message: `确定删除本地快照「${filename}」吗？删除后无法找回。`,
          confirmText: "确认删除",
          dangerLevel: "high",
        });
        if (!ok || !btn.isConnected) return;
        await runWithGuard(btn, "删除中…", async () => {
          try {
            await api.del(`/backup/archives/${encodeURIComponent(filename)}`);
            if (!btn.isConnected) return;
            showToast("本地快照已删除", "success");
            renderSettings(container);
          } catch (err) {
            if (btn.isConnected) {
              showToast(err.message || "删除快照失败", "error");
            }
          }
        });
      };
    });

    // External Ingest Tokens handlers
    container.querySelector("#set-token-new").onclick = () => {
      openCreateTokenModal(() => renderSettings(container));
    };

    container.querySelector("#set-tokens-clean")?.addEventListener("click", async () => {
      const ok = await confirmDialog({
        title: "清理已失效 Token",
        message: "确定永久删除所有已吊销或已过期的 API Token 记录吗？",
        confirmText: "确认清理",
        dangerLevel: "high",
      });
      if (!ok) return;
      const res = await api.del("/tokens/inactive");
      showToast(`已清理 ${res.removed} 个失效 Token`, "success");
      renderSettings(container);
    });

    container.querySelectorAll("[data-revoke-token]").forEach((btn) => {
      btn.onclick = async () => {
        const tokenId = btn.dataset.revokeToken;
        const tokenName = btn.dataset.tokenName || tokenId;
        const ok = await confirmDialog({
          title: "吊销采集 Token",
          message: `确定吊销 Token「${tokenName}」吗？吊销后所有使用该 Token 的外部采集将立即失效且无法恢复。`,
          confirmText: "确认吊销",
          dangerLevel: "high",
        });
        if (!ok) return;
        try {
          await api.del(`/tokens/${tokenId}`);
          showToast("Token 已吊销", "success");
          renderSettings(container);
        } catch (err) {
          showToast(err.message, "error");
        }
      };
    });

    container.querySelectorAll("[data-delete-token]").forEach((btn) => {
      btn.onclick = async () => {
        const tokenId = btn.dataset.deleteToken;
        const tokenName = btn.dataset.tokenName || tokenId;
        const ok = await confirmDialog({
          title: "删除采集 Token",
          message: `确定永久删除 Token「${tokenName}」吗？删除后该 Token 及记录将立即彻底清除。`,
          confirmText: "确认删除",
          dangerLevel: "high",
        });
        if (!ok) return;
        try {
          await api.del(`/tokens/${encodeURIComponent(tokenId)}?permanent=true`);
          showToast("Token 已永久删除", "success");
          renderSettings(container);
        } catch (err) {
          showToast(err.message, "error");
        }
      };
    });

    // Notification Schedule & Trigger handlers
    const saveSchedBtn = container.querySelector("#set-push-save-sched");
    saveSchedBtn.onclick = async () => {
      if (saveSchedBtn.disabled) return;
      const payload = {
        daily_summary_enabled: container.querySelector("#push-daily-en").checked,
        daily_summary_time: container.querySelector("#push-daily-time").value || "21:00",
        overdue_reminder_enabled: container.querySelector("#push-overdue-en").checked,
        overdue_reminder_time: container.querySelector("#push-overdue-time").value || "09:30",
      };
      const origText = saveSchedBtn.textContent;
      saveSchedBtn.disabled = true;
      saveSchedBtn.textContent = "保存中…";
      try {
        await api.put("/notifications/schedule", payload);
        showToast("定时推送设置已保存", "success");
        renderSettings(container);
      } catch (err) {
        showToast(err.message, "error");
      } finally {
        if (saveSchedBtn.isConnected) {
          saveSchedBtn.disabled = false;
          saveSchedBtn.textContent = origText;
        }
      }
    };

    const dailyPushBtn = container.querySelector("#set-push-now-daily");
    const overduePushBtn = container.querySelector("#set-push-now-overdue");
    const handleTriggerPush = async (eventType, activeBtn) => {
      const triggerBtns = [dailyPushBtn, overduePushBtn].filter(Boolean);
      if (activeBtn.disabled) return;
      const origText = activeBtn.textContent;
      triggerBtns.forEach((btn) => {
        btn.disabled = true;
      });
      activeBtn.textContent = "推送中…";
      try {
        const res = await api.post("/notifications/trigger", { event_type: eventType });
        const level =
          res.total_channels === 0 || res.failed_count > 0 ? "warning" : "success";
        showToast(`已推送 ${res.sent_count}/${res.total_channels} 个渠道`, level);
      } catch (err) {
        showToast(escapeHtml(err.message), "error");
      } finally {
        triggerBtns.forEach((btn) => {
          if (btn.isConnected) {
            btn.disabled = false;
          }
        });
        if (activeBtn.isConnected) {
          activeBtn.textContent = origText;
        }
      }
    };

    dailyPushBtn.onclick = () => handleTriggerPush("daily_summary", dailyPushBtn);
    overduePushBtn.onclick = () => handleTriggerPush("overdue_reminder", overduePushBtn);

    container.querySelector("#set-push-logs").onclick = async () => {
      try {
        const res = await api.get("/notifications/logs?limit=50");
        openPushLogsModal(res.items || []);
      } catch (err) {
        showToast(err.message, "error");
      }
    };

    // Notification Channels handlers
    container.querySelector("#set-channel-add").onclick = () => {
      openChannelModal(null, () => renderSettings(container));
    };

    container.querySelectorAll("[data-toggle-channel]").forEach((btn) => {
      btn.onclick = async () => {
        const ch = channelsMap.get(btn.dataset.toggleChannel);
        if (!ch) return;
        try {
          await api.put(`/notifications/channels/${ch.id}`, {
            is_enabled: !ch.is_enabled,
          });
          showToast(ch.is_enabled ? "已停用渠道" : "已启用渠道", "success");
          renderSettings(container);
        } catch (err) {
          showToast(err.message, "error");
        }
      };
    });

    container.querySelectorAll("[data-test-channel]").forEach((btn) => {
      btn.onclick = async () => {
        const chId = btn.dataset.testChannel;
        btn.disabled = true;
        try {
          const res = await api.post(`/notifications/channels/${chId}/test`);
          showToast(res.message, res.ok ? "success" : "warning");
        } catch (err) {
          showToast(err.message, "error");
        } finally {
          btn.disabled = false;
        }
      };
    });

    container.querySelectorAll("[data-edit-channel]").forEach((btn) => {
      btn.onclick = () => {
        const ch = channelsMap.get(btn.dataset.editChannel);
        if (ch) openChannelModal(ch, () => renderSettings(container));
      };
    });

    container.querySelectorAll("[data-delete-channel]").forEach((btn) => {
      btn.onclick = async () => {
        const chId = btn.dataset.deleteChannel;
        const chName = btn.dataset.channelName || chId;
        const ok = await confirmDialog({
          title: "删除推送渠道",
          message: `确定删除推送渠道「${chName}」吗？删除后将无法恢复。`,
          confirmText: "确认删除",
          dangerLevel: "high",
        });
        if (!ok) return;
        try {
          await api.del(`/notifications/channels/${chId}`);
          showToast("推送渠道已删除", "success");
          renderSettings(container);
        } catch (err) {
          showToast(err.message, "error");
        }
      };
    });

    bindSyncReads(container, cfg);

    // Shares & Auth handlers
    let shareSearchTimer = null;
    let shareReloadSeq = 0;

    const bindShareSectionEvents = () => {
      const sharesArea = container.querySelector("#shares-area");
      const selectAllEl = container.querySelector("#share-select-all");
      const selCountEl = container.querySelector("#share-selected-count");
      const totalCountEl = container.querySelector("#share-total-count");
      const batchRevokeBtn = container.querySelector("#share-batch-revoke");
      const batchDeleteBtn = container.querySelector("#share-batch-delete");
      const rowCbs = Array.from(sharesArea?.querySelectorAll(".share-row-cb") || []);

      const syncShareBatchUi = () => {
        const selected = rowCbs.filter((cb) => cb.checked).map((cb) => cb.dataset.shareCb);
        if (selCountEl) selCountEl.textContent = `已选 ${selected.length} 项`;
        if (totalCountEl) totalCountEl.textContent = String(rowCbs.length);
        if (selectAllEl) {
          selectAllEl.checked = rowCbs.length > 0 && selected.length === rowCbs.length;
          selectAllEl.indeterminate = selected.length > 0 && selected.length < rowCbs.length;
        }
        if (batchRevokeBtn) batchRevokeBtn.disabled = selected.length === 0;
        if (batchDeleteBtn) batchDeleteBtn.disabled = selected.length === 0;
        return selected;
      };

      rowCbs.forEach((cb) => cb.addEventListener("change", syncShareBatchUi));
      if (selectAllEl) {
        selectAllEl.onchange = () => {
          const checked = selectAllEl.checked;
          rowCbs.forEach((cb) => {
            cb.checked = checked;
          });
          syncShareBatchUi();
        };
      }
      syncShareBatchUi();

      if (batchRevokeBtn) {
        batchRevokeBtn.onclick = async () => {
          const ids = syncShareBatchUi();
          if (!ids.length) return;
          const ok = await confirmDialog({
            title: "批量吊销分享链接",
            message: `确定批量吊销选中的 ${ids.length} 条只读分享链接吗？吊销后外部访问将立即失效。`,
            confirmText: "确认批量吊销",
            dangerLevel: "high",
            requireWord: "DELETE",
          });
          if (!ok || !batchRevokeBtn.isConnected) return;
          await runWithGuard(batchRevokeBtn, "吊销中…", async () => {
            const res = await api.post("/shares/batch", { ids, action: "revoke" });
            showToast(`已批量吊销 ${res.affected} 条分享链接`, "success");
            await reloadSharesList();
          });
          if (batchRevokeBtn.isConnected) {
            batchRevokeBtn.disabled = container.querySelectorAll("#shares-area .share-row-cb:checked").length === 0;
          }
        };
      }

      if (batchDeleteBtn) {
        batchDeleteBtn.onclick = async () => {
          const ids = syncShareBatchUi();
          if (!ids.length) return;
          const ok = await confirmDialog({
            title: "批量永久删除分享链接",
            message: `确定永久删除选中的 ${ids.length} 条只读分享链接吗？删除后不可恢复。`,
            confirmText: "确认批量删除",
            dangerLevel: "high",
            requireWord: "DELETE",
          });
          if (!ok || !batchDeleteBtn.isConnected) return;
          if (batchDeleteBtn.disabled) batchDeleteBtn.disabled = false;
          await runWithGuard(batchDeleteBtn, "删除中…", async () => {
            const res = await api.post("/shares/batch", { ids, action: "delete" });
            showToast(`已批量删除 ${res.affected} 条分享链接`, "success");
            await reloadSharesList();
          });
          if (batchDeleteBtn.isConnected) {
            batchDeleteBtn.disabled = container.querySelectorAll("#shares-area .share-row-cb:checked").length === 0;
          }
        };
      }

      container.querySelectorAll("[data-copy-share]").forEach((btn) => {
        btn.onclick = async () => {
          const shareUrl = `${window.location.origin}/#/share/${btn.dataset.copyShare}`;
          try {
            await copyToClipboard(shareUrl);
            showToast("分享链接已复制到剪贴板", "success");
          } catch (_) {
            showToast("复制失败，请手动复制", "warning");
          }
        };
      });

      container.querySelectorAll("[data-revoke-share]").forEach((btn) => {
        btn.onclick = async () => {
          const shareId = btn.dataset.revokeShare;
          const shareTitle = btn.dataset.shareTitle || shareId;
          const ok = await confirmDialog({
            title: "吊销分享链接",
            message: `确定吊销「${shareTitle}」的分享链接吗？吊销后外部访问将立即失效。`,
            confirmText: "确认吊销",
            dangerLevel: "high",
          });
          if (!ok || !btn.isConnected) return;
          await runWithGuard(btn, "吊销中…", async () => {
            try {
              await api.del(`/shares/${encodeURIComponent(shareId)}`);
              if (!btn.isConnected) return;
              showToast("分享链接已吊销", "success");
              await reloadSharesList();
            } catch (err) {
              if (btn.isConnected) {
                showToast(err.message || "吊销分享链接失败", "error");
              }
            }
          });
        };
      });

      container.querySelectorAll("[data-delete-share]").forEach((btn) => {
        btn.onclick = async () => {
          const shareId = btn.dataset.deleteShare;
          const shareTitle = btn.dataset.shareTitle || shareId;
          const ok = await confirmDialog({
            title: "删除分享链接",
            message: `确定永久删除「${shareTitle}」的分享链接记录吗？删除后对应外链立即失效且不可恢复。`,
            confirmText: "确认删除",
            dangerLevel: "high",
          });
          if (!ok || !btn.isConnected) return;
          await runWithGuard(btn, "删除中…", async () => {
            try {
              await api.del(`/shares/${encodeURIComponent(shareId)}?permanent=true`);
              if (!btn.isConnected) return;
              showToast("分享链接已删除", "success");
              await reloadSharesList();
            } catch (err) {
              if (btn.isConnected) {
                showToast(err.message || "删除分享链接失败", "error");
              }
            }
          });
        };
      });
    };

    const reloadSharesList = async () => {
      clearTimeout(shareSearchTimer);
      shareSearchTimer = null;
      const sharesArea = container.querySelector("#shares-area");
      if (!sharesArea) return;
      const seq = ++shareReloadSeq;
      const latest = await safeGet(buildShareFilterQuery(shareFilterState), { items: [], total: 0 });
      if (seq !== shareReloadSeq || !sharesArea.isConnected) return;
      sharesArea.innerHTML = renderSharesSection(latest);
      bindShareSectionEvents();
    };

    container.querySelector("#share-filter-q")?.addEventListener("input", (e) => {
      shareFilterState.q = e.target.value;
      clearTimeout(shareSearchTimer);
      shareSearchTimer = setTimeout(reloadSharesList, 180);
    });
    container.querySelector("#share-filter-type")?.addEventListener("change", (e) => {
      shareFilterState.entity_type = e.target.value;
      reloadSharesList();
    });
    container.querySelector("#share-filter-status")?.addEventListener("change", (e) => {
      shareFilterState.status = e.target.value;
      reloadSharesList();
    });
    container.querySelector("#share-filter-pw")?.addEventListener("change", (e) => {
      shareFilterState.has_password = e.target.value;
      reloadSharesList();
    });
    container.querySelector("#share-filter-reset")?.addEventListener("click", () => {
      shareFilterState.q = "";
      shareFilterState.entity_type = "";
      shareFilterState.status = "";
      shareFilterState.has_password = "";
      const qEl = container.querySelector("#share-filter-q");
      const tEl = container.querySelector("#share-filter-type");
      const sEl = container.querySelector("#share-filter-status");
      const pEl = container.querySelector("#share-filter-pw");
      if (qEl) qEl.value = "";
      if (tEl) tEl.value = "";
      if (sEl) sEl.value = "";
      if (pEl) pEl.value = "";
      reloadSharesList();
    });

    bindShareSectionEvents();

    container.querySelector("#set-shares-clean")?.addEventListener("click", async () => {
      const ok = await confirmDialog({
        title: "清理已失效分享链接",
        message: "确定永久删除所有已吊销或已过期的只读分享链接记录吗？",
        confirmText: "确认清理",
        dangerLevel: "high",
      });
      if (!ok) return;
      const res = await api.del("/shares/inactive");
      showToast(`已清理 ${res.removed} 条失效分享链接`, "success");
      renderSettings(container);
    });

    container.querySelector("#set-change-pw").onclick = () => {
      openModal({
        title: "修改管理员密码",
        bodyHtml: `
          <div class="form-group"><label class="form-label">旧密码</label><input id="cp-old" type="password" class="input" /></div>
          <div class="form-group"><label class="form-label">新密码（至少 8 位）</label><input id="cp-new" type="password" class="input" /></div>
        `,
        footerHtml: `<button class="btn btn-primary" id="cp-ok">确认修改</button>`,
        onMount: (box, close) => {
          box.querySelector("#cp-ok").onclick = async () => {
            try {
              await api.post("/auth/change-password", {
                old_password: box.querySelector("#cp-old").value,
                new_password: box.querySelector("#cp-new").value,
              });
              close();
              clearToken();
              showToast("密码已修改，请重新登录", "success");
              window.location.hash = "#/login";
            } catch (err) {
              showToast(err.message, "error");
            }
          };
        },
      });
    };

    container.querySelectorAll("[data-config-plugin]").forEach((btn) => {
      btn.onclick = () => {
        const plg = pluginsMap.get(btn.dataset.configPlugin);
        if (plg) openPluginSettingsModal(plg, () => renderSettings(container));
      };
    });

    container.querySelectorAll("[data-toggle-plugin]").forEach((btn) => {
      btn.onclick = async () => {
        const plg = pluginsMap.get(btn.dataset.togglePlugin);
        if (!plg) return;
        const action = plg.enabled ? "disable" : "enable";
        if (plg.enabled && (plg.affected_plugins ?? plg.required_by)?.length &&
            !window.confirm("停用可能影响 " + (plg.affected_plugins ?? plg.required_by).join("、") + "。确认停用？")) return;
        if (!plg.enabled && plg.health?.compatible === false &&
            !window.confirm("依赖或版本检查未通过，仍要启用？")) return;
        try {
          await api.post(`/plugins/${encodeURIComponent(plg.id)}/${action}`);
          if (!await loadActivePlugins()) {
            showToast("启停已生效，请刷新页面重新加载插件入口", "warning");
            return;
          }
          showToast(plg.enabled ? `插件「${plg.name}」已停用` : `插件「${plg.name}」已启用`, "success");
          renderSettings(container);
        } catch (err) {
          showToast(err.message || "切换插件状态失败", "error");
        }
      };
    });

    container.querySelector("#plugin-zip-input")?.addEventListener("change", async (e) => {
      const f = e.target.files?.[0];
      if (!f) return;
      const fd = new FormData();
      fd.append("file", f);
      fd.append("overwrite", "true");
      try {
        const res = await api.upload("/plugins/install-zip", fd);
        await loadActivePlugins();
        showToast(`插件「${res.name || res.id}」已热安装并加载`, "success");
        renderSettings(container);
      } catch (err) {
        showToast(err.message || "安装插件压缩包失败", "error");
      } finally {
        e.target.value = "";
      }
    });

    container.querySelectorAll("[data-uninstall-plugin]").forEach((btn) => {
      btn.onclick = () => {
        const pid = btn.dataset.uninstallPlugin;
        const pname = btn.dataset.pluginName || pid;
        const pinfo = pluginsMap.get(pid);
        const isCustom = pinfo?.source === "custom";
        openModal({
          title: `卸载插件：${pname}`,
          bodyHtml: `
            <p style="margin:0 0 10px">
              ${(pinfo?.affected_plugins ?? pinfo?.required_by)?.length ? `卸载可能影响 ${escapeHtml((pinfo.affected_plugins ?? pinfo.required_by).join("、"))}。` : ""}
              确定要卸载${isCustom ? "自定义" : "内置"}插件 <strong>${escapeHtml(pname)}</strong> (<code>${escapeHtml(pid)}</code>) 吗？
            </p>
            <p style="font-size:12px;color:var(--color-text-muted);margin:0 0 12px">
              ${
                isCustom
                  ? "卸载后将立即停用其路由与定时任务，并永久删除自定义插件目录。"
                  : "卸载后将立即停用其路由、定时任务并从导航栏移除（后续可在「已卸载内置插件」中随时恢复安装）。"
              }
            </p>
            <label class="settings-check-label">
              <input type="checkbox" id="plg-uninstall-purge" />
              同时清理该插件在本地存储的私有缓存数据
            </label>
            ${dualVerifyHtml({
              requireWord: "DELETE",
              requirePassword: true,
              wordId: "plg-uninst-word",
              pwId: "plg-uninst-pw",
              errId: "plg-uninst-err",
            })}
          `,
          footerHtml: `<button type="button" class="btn" id="plg-uninst-cancel">取消</button><button type="button" class="btn btn-danger" id="plg-uninst-confirm" disabled>确认卸载</button>`,
          onMount: (box, close) => {
            box.querySelector("#plg-uninst-cancel").onclick = close;
            bindDualVerify(box, {
              requireWord: "DELETE",
              requirePassword: true,
              wordId: "plg-uninst-word",
              pwId: "plg-uninst-pw",
              errId: "plg-uninst-err",
              okBtnSelector: "#plg-uninst-confirm",
              onVerified: async () => {
                const purge = Boolean(box.querySelector("#plg-uninstall-purge")?.checked);
                const okBtn = box.querySelector("#plg-uninst-confirm");
                if (okBtn) okBtn.disabled = true;
                try {
                  await api.del(`/plugins/${encodeURIComponent(pid)}?purge_data=${purge ? "true" : "false"}`);
                  close();
                  await loadActivePlugins();
                  showToast(`插件「${pname}」已卸载`, "success");
                  renderSettings(container);
                } catch (err) {
                  showToast(err.message || "卸载插件失败", "error");
                  if (okBtn) okBtn.disabled = false;
                }
              },
            });
          },
        });
      };
    });

    container.querySelector("#plugin-restore-btn")?.addEventListener("click", () => {
      const items = uninstalledRes.items || [];
      openModal({
        title: `已卸载的内置插件 (${items.length})`,
        bodyHtml: items.length
          ? items
              .map(
                (it) => `
              <div class="settings-row">
                <div class="settings-row-main">
                  <div class="settings-row-title">
                    <strong>${escapeHtml(it.name)}</strong>
                    <code>${escapeHtml(it.id)}@${escapeHtml(it.version)}</code>
                  </div>
                  <div class="settings-row-meta">${escapeHtml(it.description || "")}</div>
                </div>
                <div class="settings-row-actions">
                  <button type="button" class="btn btn-sm btn-primary" data-restore-plugin="${escapeHtml(it.id)}" data-plugin-name="${escapeHtml(it.name)}">↺ 恢复安装</button>
                </div>
              </div>`
              )
              .join("")
          : `<p style="color:var(--color-text-muted)">暂无可恢复的已卸载内置插件。</p>`,
        footerHtml: `<button type="button" class="btn" id="plg-restore-close">关闭</button>`,
        onMount: (box, close) => {
          box.querySelector("#plg-restore-close").onclick = close;
          box.querySelectorAll("[data-restore-plugin]").forEach((rbtn) => {
            rbtn.onclick = async () => {
              const pid = rbtn.dataset.restorePlugin;
              const pname = rbtn.dataset.pluginName || pid;
              rbtn.disabled = true;
              rbtn.textContent = "恢复中…";
              try {
                await api.post(`/plugins/${encodeURIComponent(pid)}/restore`);
                await loadActivePlugins();
                close();
                showToast(`插件「${pname}」已恢复并热加载`, "success");
                renderSettings(container);
              } catch (err) {
                showToast(err.message || "恢复插件失败", "error");
                rbtn.disabled = false;
                rbtn.textContent = "↺ 恢复安装";
              }
            };
          });
        },
      });
    });

    const pluginOrderList = container.querySelector("#plugin-order-list");
    const filterQEl = container.querySelector("#plugin-filter-q");
    const filterStatusEl = container.querySelector("#plugin-filter-status");
    const filterSourceEl = container.querySelector("#plugin-filter-source");
    const filterCatEl = container.querySelector("#plugin-filter-cat");
    const filterCountEl = container.querySelector("#plugin-filter-count");
    const filterResetEl = container.querySelector("#plugin-filter-reset");
    const filterEmptyEl = container.querySelector("#plugin-filter-empty");
    const pluginOrderHintEl = container.querySelector("#plugin-order-hint");
    const defaultOrderHintHtml =
      "提示：按住左侧 <code>⋮⋮</code> 鼠标上下拖拽，或点击 <code>↑ / ↓</code> 即可自定义插件显示顺序，侧边栏、工作台挂件与详情操作同步更新。";

    const syncMoveButtonsDisabled = () => {
      if (!pluginOrderList) return;
      const filtered = pluginOrderList.classList.contains("is-filtered");
      const rows = Array.from(pluginOrderList.querySelectorAll(".plugin-order-row"));
      rows.forEach((row, idx) => {
        const upBtn = row.querySelector('[data-move-plugin="up"]');
        const downBtn = row.querySelector('[data-move-plugin="down"]');
        if (upBtn) upBtn.disabled = filtered || idx === 0;
        if (downBtn) downBtn.disabled = filtered || idx === rows.length - 1;
      });
    };

    const applyPluginFilters = () => {
      if (!pluginOrderList) return;
      const criteria = {
        q: (filterQEl?.value || "").trim().toLowerCase(),
        status: filterStatusEl?.value || "all",
        source: filterSourceEl?.value || "all",
        cat: filterCatEl?.value || "all",
      };
      const isFiltered = Boolean(
        criteria.q ||
          criteria.status !== "all" ||
          criteria.source !== "all" ||
          criteria.cat !== "all"
      );
      const rows = Array.from(pluginOrderList.querySelectorAll(".plugin-order-row"));
      let visibleCount = 0;
      for (const row of rows) {
        const p = pluginsMap.get(row.dataset.pluginId);
        const matched = !isFiltered || matchesPluginFilter(p, criteria);
        row.classList.toggle("hidden", !matched);
        if (matched) visibleCount += 1;
      }
      pluginOrderList.classList.toggle("is-filtered", isFiltered);
      if (filterCountEl) {
        filterCountEl.textContent = `显示 ${visibleCount} / ${rows.length}`;
      }
      if (filterResetEl) {
        filterResetEl.disabled = !isFiltered;
      }
      if (filterEmptyEl) {
        filterEmptyEl.classList.toggle("hidden", visibleCount > 0 || rows.length === 0);
      }
      if (pluginOrderHintEl) {
        pluginOrderHintEl.innerHTML = isFiltered
          ? `当前处于筛选视图（显示 <b>${visibleCount}</b> / ${rows.length} 个插件），清空筛选后可拖拽或上下调整顺序。`
          : defaultOrderHintHtml;
      }
      syncMoveButtonsDisabled();
    };

    const resetPluginFilters = () => {
      if (filterQEl) filterQEl.value = "";
      if (filterStatusEl) filterStatusEl.value = "all";
      if (filterSourceEl) filterSourceEl.value = "all";
      if (filterCatEl) filterCatEl.value = "all";
      applyPluginFilters();
    };

    filterQEl?.addEventListener("input", applyPluginFilters);
    [filterStatusEl, filterSourceEl, filterCatEl].forEach((el) => {
      el?.addEventListener("change", applyPluginFilters);
    });
    filterResetEl?.addEventListener("click", resetPluginFilters);
    container.querySelector("[data-clear-plugin-filter]")?.addEventListener("click", resetPluginFilters);
    const readDomPluginOrder = () =>
      pluginOrderList
        ? Array.from(pluginOrderList.querySelectorAll(".plugin-order-row"))
            .map((el) => el.dataset.pluginId)
            .filter(Boolean)
        : [];
    let lastSavedOrderKey = readDomPluginOrder().join(",");
    let savingOrder = false;

    const persistPluginOrder = async () => {
      if (savingOrder) return;
      const order = readDomPluginOrder();
      const key = order.join(",");
      if (!order.length || key === lastSavedOrderKey) return;
      savingOrder = true;
      try {
        await api.put("/plugins/order", { order });
        lastSavedOrderKey = key;
        syncMoveButtonsDisabled();
        await loadActivePlugins();
        showToast("插件顺序已保存并同步", "success");
      } catch (err) {
        showToast(err.message || "保存插件顺序失败", "error");
        renderSettings(container);
      } finally {
        savingOrder = false;
      }
    };

    if (pluginOrderList) {
      enablePointerDragSort({
        container: pluginOrderList,
        itemSelector: ".plugin-order-row",
        idAttr: "pluginId",
        handleSelector: ".plugin-drag-handle",
        ignoreSelector: "button, a, input, select, textarea, label, code",
        draggingClass: "plugin-dragging",
        onOrderChange: persistPluginOrder,
      });

      pluginOrderList.querySelectorAll("[data-move-plugin]").forEach((btn) => {
        btn.onclick = async () => {
          if (pluginOrderList.classList.contains("is-filtered")) return;
          const row = btn.closest(".plugin-order-row");
          if (!row) return;
          if (btn.dataset.movePlugin === "up" && row.previousElementSibling) {
            pluginOrderList.insertBefore(row, row.previousElementSibling);
            await persistPluginOrder();
          } else if (btn.dataset.movePlugin === "down" && row.nextElementSibling) {
            pluginOrderList.insertBefore(row.nextElementSibling, row);
            await persistPluginOrder();
          }
        };
      });

      const onExternalOrderChanged = (evt) => {
        if (!pluginOrderList.isConnected) {
          window.removeEventListener("worklog:plugin-order-changed", onExternalOrderChanged);
          return;
        }
        const newOrder = evt?.detail?.order;
        if (!Array.isArray(newOrder) || !newOrder.length) return;
        const rowMap = new Map(
          Array.from(pluginOrderList.querySelectorAll(".plugin-order-row")).map((el) => [el.dataset.pluginId, el])
        );
        for (const pid of newOrder) {
          const r = rowMap.get(pid);
          if (r) pluginOrderList.appendChild(r);
        }
        lastSavedOrderKey = readDomPluginOrder().join(",");
        syncMoveButtonsDisabled();
      };
      window.addEventListener("worklog:plugin-order-changed", onExternalOrderChanged);
    }

    container.querySelector("#plugin-order-reset-btn")?.addEventListener("click", async () => {
      try {
        await api.del("/plugins/order");
        await loadActivePlugins();
        showToast("已恢复默认插件顺序", "success");
        renderSettings(container);
      } catch (err) {
        showToast(err.message || "恢复默认顺序失败", "error");
      }
    });

    container.querySelector("#plugin-sched-btn")?.addEventListener("click", async () => {
      try {
        const [jobsRes, logsRes] = await Promise.all([
          api.get("/plugins/scheduler/jobs"),
          api.get("/plugins/scheduler/logs"),
        ]);
        const renderJobsBody = (jobs, logs) => {
          const jHtml = (jobs || []).length
            ? jobs
                .map(
                  (j) => `
                <div class="settings-row">
                  <div class="settings-row-main">
                    <div class="settings-row-title">
                      <strong>${escapeHtml(j.plugin_name)}</strong>
                      <code>${escapeHtml(j.job_name)}</code>
                      <span class="badge">${j.interval_seconds}s</span>
                      <span class="badge ${j.last_status === "ok" ? "badge-success" : j.last_status === "error" ? "badge-danger" : ""}">${escapeHtml(j.last_status)}</span>
                    </div>
                    <div class="settings-row-meta">
                      累计执行 ${j.run_count} 次 · 上次: ${escapeHtml(j.last_run_at ? formatTimeShort(j.last_run_at) : "尚未执行")} · 耗时 ${j.last_duration_ms}ms
                      ${j.last_error ? `<div style="color:var(--color-danger)">${escapeHtml(j.last_error)}</div>` : ""}
                    </div>
                  </div>
                  <div class="settings-row-actions">
                    <button type="button" class="btn btn-sm btn-primary" data-run-job="${escapeHtml(j.plugin_id)}" ${j.running || !j.enabled ? "disabled" : ""}>${j.running ? "执行中" : j.enabled ? "立即执行" : "已停用"}</button>
                  </div>
                </div>`
                )
                .join("")
            : `<p style="color:var(--color-text-muted);font-size:13px">当前暂无插件注册后台定时任务。</p>`;
          const lHtml = (logs || []).length
            ? logs
                .slice(0, 15)
                .map(
                  (lg) => `<div style="font-size:12px;padding:4px 0;border-bottom:1px solid var(--color-border)">
                    <code>${escapeHtml(formatTimeShort(lg.ran_at))}</code>
                    <span class="badge ${lg.status === "ok" ? "badge-success" : "badge-danger"}">${escapeHtml(lg.status)}</span>
                    <strong>${escapeHtml(lg.plugin_id)}</strong> (${escapeHtml(lg.trigger)}, ${lg.duration_ms}ms)
                    ${lg.error ? `- ${escapeHtml(lg.error)}` : ""}
                  </div>`
                )
                .join("")
            : `<div style="color:var(--color-text-muted);font-size:12px">暂无执行日志</div>`;
          return `<div><h4 style="margin:0 0 8px">已注册任务 (${(jobs || []).length})</h4>${jHtml}<h4 style="margin:14px 0 8px">近期执行记录</h4>${lHtml}</div>`;
        };

        openModal({
          title: "⏱️ 插件后台定时任务监控",
          bodyHtml: renderJobsBody(jobsRes.items, logsRes.items),
          footerHtml: `<button class="btn" id="plg-sched-close">关闭</button>`,
          onMount: (box, close) => {
            box.querySelector("#plg-sched-close").onclick = close;
            const bindRun = () => {
              box.querySelectorAll("[data-run-job]").forEach((btn) => {
                btn.onclick = async () => {
                  btn.disabled = true;
                  btn.textContent = "执行中…";
                  try {
                    const result = await api.post(`/plugins/scheduler/jobs/${encodeURIComponent(btn.dataset.runJob)}/run`);
                    const [j2, l2] = await Promise.all([
                      api.get("/plugins/scheduler/jobs"),
                      api.get("/plugins/scheduler/logs"),
                    ]);
                    box.querySelector(".modal-body").innerHTML = renderJobsBody(j2.items, l2.items);
                    bindRun();
                    if (result?.status === "ok") showToast("插件定时任务已执行完毕", "success");
                    else showToast("插件定时任务失败，请核对近期执行记录", "error");
                  } catch (err) {
                    showToast(err.message || "触发执行失败", "error");
                    btn.disabled = false;
                    btn.textContent = "立即执行";
                  }
                };
              });
            };
            bindRun();
          },
        });
      } catch (err) {
        showToast(err.message || "加载定时任务状态失败", "error");
      }
    });

    container.querySelector("#set-logout").onclick = async () => {
      try { await api.post("/auth/logout"); } catch (_) {}
      unloadAllPlugins();
      clearToken();
      window.location.hash = "#/login";
    };

    // System runtime LLM configuration handlers
    const LLM_PRESETS = {
      deepseek: { api_url: "https://api.deepseek.com", model: "deepseek-chat" },
      openai: { api_url: "https://api.openai.com/v1", model: "gpt-4o-mini" },
      siliconflow: { api_url: "https://api.siliconflow.cn/v1", model: "Qwen/Qwen2.5-72B-Instruct" },
      ollama: { api_url: "http://localhost:11434/v1", model: "qwen2.5:7b" },
    };
    const llmUrlEl = container.querySelector("#llm-api-url");
    const llmModelEl = container.querySelector("#llm-model");
    const llmKeyEl = container.querySelector("#llm-api-key");
    const llmTestResultEl = container.querySelector("#llm-test-result");

    container.querySelectorAll("[data-llm-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const preset = LLM_PRESETS[btn.dataset.llmPreset];
        if (!preset) return;
        if (llmUrlEl) llmUrlEl.value = preset.api_url;
        if (llmModelEl) llmModelEl.value = preset.model;
        if (btn.dataset.llmPreset === "ollama" && llmKeyEl && !llmKeyEl.value && !llmCfg.configured) {
          llmKeyEl.value = "ollama";
        }
        showToast(`已填充 ${btn.textContent.trim()} 预设参数`, "info");
      });
    });

    container.querySelector("#llm-save-btn")?.addEventListener("click", async () => {
      const payload = {
        api_url: (llmUrlEl?.value || "").trim(),
        model: (llmModelEl?.value || "").trim(),
      };
      const typedKey = (llmKeyEl?.value || "").trim();
      if (typedKey) payload.api_key = typedKey;
      try {
        await api.put("/system/llm-config", payload);
        showToast("AI 模型配置已保存并即时生效", "success");
        renderSettings(container);
      } catch (err) {
        showToast(err.message || "保存 AI 配置失败", "error");
      }
    });

    container.querySelector("#llm-test-btn")?.addEventListener("click", async () => {
      const btn = container.querySelector("#llm-test-btn");
      if (btn) btn.disabled = true;
      if (llmTestResultEl) llmTestResultEl.textContent = "正在探测连通性…";
      try {
        const res = await api.post("/system/llm-config/test", {
          api_url: (llmUrlEl?.value || "").trim(),
          model: (llmModelEl?.value || "").trim(),
          api_key: (llmKeyEl?.value || "").trim() || null,
        });
        if (llmTestResultEl) {
          llmTestResultEl.style.color = res.ok ? "var(--color-success)" : "var(--color-danger)";
          llmTestResultEl.textContent = res.ok ? `${res.message} · 响应: ${res.reply || "OK"}` : res.message;
        }
        showToast(res.message || (res.ok ? "连接成功" : "连接失败"), res.ok ? "success" : "warning");
      } catch (err) {
        if (llmTestResultEl) {
          llmTestResultEl.style.color = "var(--color-danger)";
          llmTestResultEl.textContent = err.message || "测试请求失败";
        }
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    container.querySelector("#llm-clear-key-btn")?.addEventListener("click", async () => {
      const ok = await confirmDialog({
        title: "清除 AI 密钥确认",
        message: "确定清除数据库中加密保存的 AI API Key 吗？清除后将回退为环境变量或本地规则模式。",
        confirmText: "确认清除",
        dangerLevel: "high",
        requireWord: "DELETE",
      });
      if (!ok) return;
      try {
        await api.put("/system/llm-config", { clear_api_key: true });
        showToast("已清除数据库中保存的 AI 密钥", "success");
        renderSettings(container);
      } catch (err) {
        showToast(err.message || "清除密钥失败", "error");
      }
    });

    const sysInitCbs = Array.from(container.querySelectorAll(".sys-init-cb"));
    const sysInitRunBtn = container.querySelector("#sys-init-run");
    const picker = container.querySelector("#init-plugin-picker");
    const search = container.querySelector("#init-plugin-search");
    const rows = Array.from(container.querySelectorAll(".init-plugin-row"), (row, i) => ({
      row, plugin: resetPlugins[i], box: row.querySelector("[data-init-plugin]"),
      extra: row.querySelector(".init-definitions input"),
    }));
    const runtimeSelected = () => sysInitCbs.some(cb => cb.dataset.initRes === "plugins_data" && cb.checked);
    const selectedRows = () => rows.filter(({ box }) => box.checked && !box.disabled);
    const syncInitRunLabel = () => {
      const n = sysInitCbs.filter((cb) => cb.checked).length;
      const runtime = runtimeSelected();
      if (picker) {
        picker.hidden = !runtime;
        if (!runtime) search.value = "";
        const query = search.value.trim().toLowerCase();
        for (const { row, plugin, box, extra } of rows) {
          row.hidden = !`${plugin.name} ${plugin.id}`.toLowerCase().includes(query);
          if (!runtime) box.checked = false;
          if (extra) {
            extra.disabled = !box.checked;
            if (!box.checked) extra.checked = false;
          }
        }
        const visible = rows.filter(({ row }) => !row.hidden);
        picker.querySelector("#init-plugin-add").disabled = !visible.some(({ box }) => !box.disabled);
        picker.querySelector("#init-plugin-count").textContent =
          `匹配 ${visible.length} 个，已选 ${selectedRows().length} 个（含筛选外）`;
      }
      if (sysInitRunBtn) {
        sysInitRunBtn.disabled = n === 0 || (runtime && !selectedRows().length);
        sysInitRunBtn.textContent = `🧹 初始化所选资源 (${n})`;
      }
    };
    const selectPlugins = (mode) => {
      for (const { row, box, extra } of rows) {
        if (mode === "visible" && row.hidden) continue;
        box.checked = mode !== "none" && !box.disabled;
        if (extra && mode !== "visible") extra.checked = false;
      }
      syncInitRunLabel();
    };
    picker?.addEventListener("change", syncInitRunLabel);
    search?.addEventListener("input", syncInitRunLabel);
    picker?.querySelector("#init-plugin-add").addEventListener("click", () => selectPlugins("visible"));
    picker?.querySelector("#init-plugin-clear").addEventListener("click", () => selectPlugins("none"));
    sysInitCbs.forEach((cb) => cb.addEventListener("change", syncInitRunLabel));
    for (const mode of ["business", "all", "none"]) {
      container.querySelector("#sys-init-sel-" + mode)?.addEventListener("click", () => {
        sysInitCbs.forEach(cb => {
          cb.checked = mode === "all" || (mode === "business" && cb.dataset.initCat === "business");
        });
        if (search) search.value = "";
        selectPlugins(mode === "all" ? "all" : "none");
      });
    }
    syncInitRunLabel();
    sysInitRunBtn?.addEventListener("click", async () => {
      const chosen = sysInitCbs.filter((cb) => cb.checked).map((cb) => cb.dataset.initRes);
      if (!chosen.length) {
        showToast("请至少勾选一项要初始化的资源", "warning");
        return;
      }
      const picked = selectedRows();
      if (chosen.includes("plugins_data") && !picked.length) return;
      const targets = picked.map(({ plugin, extra }) => ({
        id: plugin.id, revision: plugin.revision, clear_definitions: Boolean(extra?.checked),
      }));
      const resources = chosen.map(id => id === "plugins_data" ? { id, targets } : id);
      const summaryLabels = chosen
        .map((id) => {
          if (id === "plugins_data") {
            const detail = picked.map(({ plugin, extra }) => {
              const scope = plugin.definitions
                ? (extra.checked ? "同时清除 " : "保留 ") + plugin.definitions : "清空私有文件";
              return `${plugin.name}（${plugin.id}，${scope}）`;
            });
            return `插件运行数据（${picked.length} 个）包括 ${detail.join("、")}`;
          }
          if (id === "plugins_config") return "插件配置（所有插件，含密钥）";
          const meta = initResourceMap.get(id);
          return meta ? `${meta.label}（${meta.count} ${meta.unit}）` : id;
        })
        .join("、");
      const pluginImpact = chosen
        .filter((id) => initResourceMap.get(id)?.category === "plugins")
        .map((id) => initResourceMap.get(id).description)
        .join("。");
      const ok = await confirmDialog({
        title: "确认执行系统初始化",
        message: `即将永久清理并重置以下 ${chosen.length} 类资源：${summaryLabels}。${pluginImpact ? pluginImpact + "。" : ""}此操作无法直接撤销，是否继续？`,
        confirmText: "确认初始化",
        dangerLevel: "high",
        requireWord: "INIT",
        returnVerification: true,
      });
      if (!ok || !sysInitRunBtn.isConnected) return;
      await runWithGuard(sysInitRunBtn, "初始化中…", async () => {
        try {
          const res = await resetWithPluginHistory(chosen, () => api.post("/system/initialize", {
            resources,
            confirm_text: ok.word,
            admin_password: ok.password,
          }));
          await refreshLookups();
          if (chosen.some(key => ["plugins_data", "plugins_config", "custom_plugins", "system_prefs"].includes(key))) {
            await loadActivePlugins();
          }
          if (!res?.integrity?.is_consistent) {
            showToast("初始化后未通过完整性核验，请停止写入并检查恢复状态", "error");
            return;
          }
          showToast(`已完成 ${chosen.length} 项资源初始化（数据一致性正常）`, "success");
          if (container.isConnected) {
            renderSettings(container);
          }
        } catch (err) {
          if (sysInitRunBtn.isConnected) {
            showToast(err.message || "系统初始化失败", "error");
          }
        }
      });
    });

    if (requestedPluginId && pluginsMap.has(requestedPluginId)) {
      const targetPlugin = pluginsMap.get(requestedPluginId);
      const row = container.querySelector(`[data-plugin-id="${CSS.escape(requestedPluginId)}"]`);
      row?.scrollIntoView({ behavior: "smooth", block: "center" });
      if ((targetPlugin.settings_schema || []).length > 0 && !targetPlugin.load_error) {
        openPluginSettingsModal(targetPlugin, () => renderSettings(container));
      }
    }
  } catch (err) {
    if (marker !== container.firstElementChild && !container.contains(settingsHeader)) return;
    const message = err instanceof TypeError || err.name === "TimeoutError"
      ? "未能读取系统配置，请检查服务和网络连接。" : err.message;
    container.innerHTML = `<div class="card" role="alert">加载配置失败 · ${escapeHtml(message)}
      <button id="retry-settings" class="btn btn-sm">重新加载</button></div>`;
    container.querySelector("#retry-settings").onclick = reload;
  }
}
