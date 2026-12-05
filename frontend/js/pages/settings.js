import { api } from "../api.js";
import { clearToken } from "../auth.js";
import { confirmDialog, openModal } from "../components/modal.js";
import { skeletonLines } from "../components/skeleton.js";
import { showToast } from "../components/toast.js";
import { enablePointerDragSort, loadActivePlugins, unloadAllPlugins } from "../plugin-loader.js";
import { refreshLookups } from "../state.js";
import { copyToClipboard, escapeHtml, formatTimeShort } from "../utils.js";

const CHANNEL_TYPE_META = {
  feishu: { label: "飞书机器人", badge: "飞书" },
  dingtalk: { label: "钉钉机器人", badge: "钉钉" },
  webhook: { label: "自定义 Webhook", badge: "Webhook" },
  email: { label: "SMTP 邮件", badge: "邮件" },
};

const EVENT_TYPE_LABELS = {
  daily_summary: "每日汇总",
  overdue_reminder: "任务提醒",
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

function renderShareStatusBadge(share) {
  if (share.revoked_at) {
    return `<span class="badge badge-danger">已吊销</span>`;
  }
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
              ? `<button class="btn btn-sm" data-copy-share="${escapeHtml(s.share_code)}">复制链接</button>
                 <button class="btn btn-sm" data-revoke-share="${escapeHtml(s.id)}" data-share-title="${escapeHtml(s.title_snapshot || s.share_code)}">吊销</button>`
              : ""
          }
          <button class="btn btn-sm btn-danger" data-delete-share="${escapeHtml(s.id)}" data-share-title="${escapeHtml(s.title_snapshot || s.share_code)}">删除</button>
        </div>
      </div>`;
    })
    .join("");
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
            <span class="badge">${escapeHtml(t.scope)}</span>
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
      <div class="form-group" style="margin-bottom:0">
        <label class="form-label">有效期（天，留空表示永不过期）</label>
        <input id="tk-expires" type="number" min="1" max="3650" class="input" placeholder="永不过期" />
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
        const payload = { name };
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

function renderPluginsSection(pluginsRes) {
  if (pluginsRes._error) {
    return `<div class="settings-row-meta">插件列表加载失败: ${escapeHtml(pluginsRes._error)}</div>`;
  }
  const items = pluginsRes.items || [];
  if (!items.length) {
    return `<div style="color:var(--color-text-muted);font-size:13px">暂未发现已安装插件，可将插件包放入 <code>plugins/&lt;plugin-id&gt;/</code> 目录后刷新。</div>`;
  }
  const rowsHtml = items
    .map((p, idx) => {
      const schemaLen = (p.settings_schema || []).length;
      const perms = (p.permissions || []).map((perm) => `<span class="badge">${escapeHtml(perm)}</span>`).join(" ");
      return `
      <div class="settings-row plugin-order-row" data-plugin-id="${escapeHtml(p.id)}">
        <div class="settings-row-main" style="display:flex;align-items:flex-start;gap:10px">
          <span class="plugin-drag-handle" title="按住鼠标上下拖拽排序" aria-label="拖拽排序">⋮⋮</span>
          <div style="flex:1;min-width:0">
            <div class="settings-row-title">
              <span>${escapeHtml(p.name)}</span>
              <code>${escapeHtml(p.id)}@${escapeHtml(p.version)}</code>
              ${p.source === "custom" ? `<span class="badge badge-primary">自定义</span>` : ""}
              ${
                p.load_error
                  ? `<span class="badge badge-danger">加载异常</span>`
                  : p.enabled
                    ? `<span class="badge badge-success">已启用</span>`
                    : `<span class="badge">已停用</span>`
              }
            </div>
            <div class="settings-row-meta">
              ${escapeHtml(p.description || "")}
              ${perms ? `<div style="margin-top:4px;display:flex;gap:4px;flex-wrap:wrap">${perms}</div>` : ""}
              ${p.load_error ? `<div style="color:var(--color-danger);margin-top:4px">错误: ${escapeHtml(p.load_error)}</div>` : ""}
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
  return `<div style="font-size:12px;color:var(--color-text-muted);margin-bottom:8px">提示：按住左侧 <code>⋮⋮</code> 鼠标上下拖拽，或点击 <code>↑ / ↓</code> 即可自定义插件显示顺序，侧边栏、工作台挂件与详情操作同步更新。</div><div id="plugin-order-list">${rowsHtml}</div>`;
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

export async function renderSettings(container) {
  container.innerHTML = skeletonLines(6);
  try {
    const [cfg, syncSt, conflicts, tokensRes, channelsRes, schedule, bkSchedule, archivesRes, sharesRes, pluginsRes] = await Promise.all([
      api.get("/system/config"),
      api.get("/sync/status"),
      api.get("/sync/conflicts"),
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
      safeGet("/shares", { items: [], total: 0 }),
      safeGet("/plugins", { items: [], total: 0 }),
    ]);

    const channelsMap = new Map((channelsRes.items || []).map((c) => [c.id, c]));
    const pluginsMap = new Map((pluginsRes.items || []).map((p) => [p.id, p]));
    const inactiveTokensCount = (tokensRes.items || []).filter((t) => !t.is_active).length;
    const inactiveSharesCount = (sharesRes.items || []).filter((s) => !s.is_active).length;

    container.innerHTML = `
      <div class="page-header">
        <h1 class="page-title">系统配置与数据安全</h1>
      </div>

      <div class="grid-2" style="margin-bottom:16px">
        <div class="card">
          <h3 class="card-title">🔄 WebDAV 自动同步 (rclone)</h3>
          <p style="font-size:13px;color:var(--color-text-secondary)">
            同步开关: <strong>${cfg.sync_enabled ? "已启用" : "未启用"}</strong> ·
            间隔: ${cfg.sync_interval}s ·
            状态: <span class="badge">${escapeHtml(syncSt.status)}</span>
          </p>
          <p style="font-size:12px;color:var(--color-text-muted)">
            WebDAV: ${escapeHtml(cfg.webdav_url || "未配置")} · 用户: ${escapeHtml(cfg.webdav_user || "-")} · 密码: ${escapeHtml(cfg.webdav_pass_masked || "-")}
          </p>
          <p style="font-size:12px;color:var(--color-text-muted)">
            最近同步: ${escapeHtml(syncSt.last_sync_at || "尚未同步")} · 已同步 ${syncSt.files_synced || 0} 文件 · 失败 ${syncSt.files_failed || 0}
            ${syncSt.error_message ? `<br/>提示: ${escapeHtml(syncSt.error_message)}` : ""}
          </p>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button class="btn btn-primary btn-sm" id="set-sync-trigger">手动同步</button>
            <button class="btn btn-sm" id="set-sync-test">测试连接</button>
            <button class="btn btn-sm" id="set-sync-preview">🔍 检查远端差异</button>
            <button class="btn btn-sm" id="set-sync-pull">⬇️ 双向拉取合并</button>
            <button class="btn btn-sm" id="set-sync-logs">查看同步日志</button>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title">💾 数据备份与恢复</h3>
          <p style="font-size:13px;color:var(--color-text-secondary)">
            SQLite 大小: ${(cfg.db_size_bytes / 1024).toFixed(1)} KB · 业务文件数: ${cfg.total_files}
          </p>
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px">
            <button class="btn btn-primary btn-sm" id="set-zip-export">📦 导出 ZIP 备份</button>
            <label class="btn btn-sm">
              📥 导入 ZIP 恢复
              <input type="file" id="set-zip-import" accept=".zip" class="hidden" />
            </label>
            <button class="btn btn-sm" id="bk-archive-now">📦 生成本地快照</button>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px">
            <button class="btn btn-sm" id="set-rebuild">🔧 重建 SQLite 索引</button>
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
                <button class="btn btn-primary btn-sm" id="bk-sched-save">保存备份计划</button>
              </div>
            </div>
            <div class="settings-row-meta">
              ${
                bkSchedule.last_auto_backup_date
                  ? `上次自动备份: ${escapeHtml(bkSchedule.last_auto_backup_date)}`
                  : `按时区 (${escapeHtml(cfg.tz)}) 每日定时创建本地 ZIP 快照并自动清理旧档`
              }
            </div>
          </div>

          <div style="font-size:12px;font-weight:600;color:var(--color-text-secondary);margin-bottom:6px">
            本地快照归档 (${(archivesRes.items || []).length})
          </div>
          <div id="bk-archives-area">${renderArchivesSection(archivesRes)}</div>
        </div>
      </div>

      <div class="card" style="margin-bottom:16px">
        <h3 class="card-title">
          <span>📥 外部采集 (API Token & Webhook)</span>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            ${inactiveTokensCount > 0 ? `<button class="btn btn-sm" id="set-tokens-clean">清理已失效 (${inactiveTokensCount})</button>` : ""}
            <button class="btn btn-primary btn-sm" id="set-token-new">+ 新建采集 Token</button>
          </div>
        </h3>
        <p style="font-size:12px;color:var(--color-text-muted);margin:0 0 10px 0">
          外部快捷指令、脚本或自动化工具可通过 <code>POST ${escapeHtml(window.location.origin)}/api/v1/ingest/inbox</code> 携带请求头 <code>X-Worklog-Token</code> 直接写入收件箱。
        </p>
        <div id="tokens-area">${renderTokensSection(tokensRes)}</div>
      </div>

      <div class="card" style="margin-bottom:16px">
        <h3 class="card-title">
          <span>📣 消息推送与定时提醒</span>
          <button class="btn btn-primary btn-sm" id="set-channel-add">+ 添加推送渠道</button>
        </h3>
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
      </div>

      <div class="card" style="margin-bottom:16px">
        <h3 class="card-title">⚠️ 同步冲突文件 (${conflicts.total})</h3>
        <div id="conflicts-area">
          ${
            conflicts.items.length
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
              : `<div style="color:var(--color-text-muted);font-size:13px">暂无冲突文件</div>`
          }
        </div>
      </div>

      <div class="card" style="margin-bottom:16px">
        <h3 class="card-title">
          <span>🔗 只读分享链接管理 (${(sharesRes.items || []).length})</span>
          ${inactiveSharesCount > 0 ? `<button class="btn btn-sm" id="set-shares-clean">清理已失效 (${inactiveSharesCount})</button>` : ""}
        </h3>
        <div id="shares-area">${renderSharesSection(sharesRes)}</div>
      </div>

      <div class="card" style="margin-bottom:16px">
        <h3 class="card-title">
          <span>🧩 插件扩展管理 (${(pluginsRes.items || []).length})</span>
          <span style="display:flex;gap:8px;flex-wrap:wrap">
            <label class="btn btn-sm" style="cursor:pointer">
              📦 上传安装插件 (.zip)
              <input type="file" id="plugin-zip-input" accept=".zip" class="hidden" />
            </label>
            <button class="btn btn-sm" id="plugin-order-reset-btn" title="恢复插件默认字母排序">↺ 默认顺序</button>
            <button class="btn btn-sm" id="plugin-sched-btn">⏱️ 定时任务监控</button>
          </span>
        </h3>
        <div id="plugins-area">${renderPluginsSection(pluginsRes)}</div>
      </div>

      <div class="card">
        <h3 class="card-title">🔐 账户安全与系统信息</h3>
        <p style="font-size:13px;color:var(--color-text-secondary)">
          版本: v${escapeHtml(cfg.version)} · 时区: ${escapeHtml(cfg.tz)} · LLM 扩展: ${cfg.llm_configured ? "已配置" : "未配置（已降级）"}
        </p>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button class="btn btn-sm" id="set-change-pw">修改管理员密码</button>
          <button class="btn btn-sm btn-danger" id="set-logout">退出登录</button>
        </div>
      </div>
    `;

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
      runWithGuard(pullBtn, "拉取合并中…", async () => {
        try {
          const res = await api.post("/sync/pull-merge");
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

    container.querySelector("#set-zip-import").onchange = async (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      const ok = await confirmDialog({
        title: "数据恢复确认",
        message: "导入 ZIP 将覆盖同名业务文件并自动重建 SQLite 索引，建议先导出当前备份。",
        confirmText: "确认导入",
        dangerLevel: "high",
      });
      if (!ok) return;
      const fd = new FormData();
      fd.append("file", file);
      const res = await api.upload("/backup/import", fd);
      showToast(`已恢复 ${res.extracted_files} 个文件并重建索引`, "success");
      renderSettings(container);
    };

    container.querySelector("#set-rebuild").onclick = async () => {
      const ok = await confirmDialog({
        title: "重建 SQLite 索引",
        message: "将扫描全部 Markdown 文件重建元数据与 FTS5 搜索索引。",
        confirmText: "开始重建",
        dangerLevel: "medium",
      });
      if (!ok) return;
      const res = await api.post("/backup/rebuild-index");
      showToast(`索引重建完成：${res.records} 条记录，耗时 ${res.duration_ms}ms`, "success");
      renderSettings(container);
    };

    container.querySelector("#set-integrity").onclick = async () => {
      const res = await api.get("/system/integrity-check");
      openModal({
        title: "数据完整性检查报告",
        bodyHtml: `
          <p>一致性状态：<strong>${res.is_consistent ? "✅ 完全一致" : "⚠️ 发现异常"}</strong></p>
          <p>磁盘 Markdown 文件总数：${res.total_md_files}</p>
          <p>磁盘缺失文件：${res.missing_files_in_disk.length}</p>
          <p>未建索引文件：${res.unindexed_files_in_disk.length}</p>
          <p>断链关联：${res.broken_relations.length}</p>
          <p>Frontmatter 损坏：${res.corrupted_frontmatter.length}</p>
        `,
      });
    };

    container.querySelector("#set-trash-clean").onclick = async () => {
      const res = await api.del("/backup/trash/cleanup?older_than_days=30");
      showToast(`已清理 ${res.removed} 个超过 30 天的回收站文件`, "info");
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

    container.querySelectorAll("[data-restore-archive]").forEach((btn) => {
      btn.onclick = async () => {
        const filename = btn.dataset.restoreArchive;
        const ok = await confirmDialog({
          title: "高风险恢复确认",
          message: `确定从本地快照「${filename}」恢复吗？恢复将覆盖同名业务文件并重建 SQLite 索引。`,
          confirmText: "确认恢复",
          dangerLevel: "high",
        });
        if (!ok || !btn.isConnected) return;
        await runWithGuard(btn, "恢复中…", async () => {
          try {
            const res = await api.post(`/backup/archives/${encodeURIComponent(filename)}/restore`);
            if (!btn.isConnected) return;
            await refreshLookups();
            if (!btn.isConnected) return;
            showToast(`已恢复 ${res.extracted_files} 个文件并重建索引`, "success");
            renderSettings(container);
          } catch (err) {
            if (btn.isConnected) {
              showToast(err.message || "恢复快照失败", "error");
            }
          }
        });
      };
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
        showToast(err.message, "error");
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

    // Conflicts, Shares & Auth handlers
    container.querySelectorAll("[data-diff-conf]").forEach((btn) => {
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
    container.querySelectorAll("[data-res-orig]").forEach((btn) => {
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
    container.querySelectorAll("[data-res-conf]").forEach((btn) => {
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
            renderSettings(container);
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
            renderSettings(container);
          } catch (err) {
            if (btn.isConnected) {
              showToast(err.message || "删除分享链接失败", "error");
            }
          }
        });
      };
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
        try {
          await api.post(`/plugins/${encodeURIComponent(plg.id)}/${action}`);
          await loadActivePlugins();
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
      btn.onclick = async () => {
        const pid = btn.dataset.uninstallPlugin;
        const pname = btn.dataset.pluginName || pid;
        const ok = await confirmDialog({
          title: "卸载自定义插件",
          message: `确定永久移除自定义插件「${pname} (${pid})」吗？`,
          confirmText: "确认卸载",
          dangerLevel: "high",
        });
        if (!ok) return;
        try {
          await api.del(`/plugins/${encodeURIComponent(pid)}`);
          await loadActivePlugins();
          showToast(`自定义插件「${pname}」已卸载`, "success");
          renderSettings(container);
        } catch (err) {
          showToast(err.message || "卸载插件失败", "error");
        }
      };
    });

    const pluginOrderList = container.querySelector("#plugin-order-list");
    const syncMoveButtonsDisabled = () => {
      if (!pluginOrderList) return;
      const rows = Array.from(pluginOrderList.querySelectorAll(".plugin-order-row"));
      rows.forEach((row, idx) => {
        const upBtn = row.querySelector('[data-move-plugin="up"]');
        const downBtn = row.querySelector('[data-move-plugin="down"]');
        if (upBtn) upBtn.disabled = idx === 0;
        if (downBtn) downBtn.disabled = idx === rows.length - 1;
      });
    };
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
                    <button type="button" class="btn btn-sm btn-primary" data-run-job="${escapeHtml(j.plugin_id)}">立即执行</button>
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
                    await api.post(`/plugins/scheduler/jobs/${encodeURIComponent(btn.dataset.runJob)}/run`);
                    const [j2, l2] = await Promise.all([
                      api.get("/plugins/scheduler/jobs"),
                      api.get("/plugins/scheduler/logs"),
                    ]);
                    box.querySelector(".modal-body").innerHTML = renderJobsBody(j2.items, l2.items);
                    bindRun();
                    showToast("插件定时任务已执行完毕", "success");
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
  } catch (err) {
    container.innerHTML = `<div class="card">加载配置失败: ${escapeHtml(err.message)}</div>`;
  }
}
