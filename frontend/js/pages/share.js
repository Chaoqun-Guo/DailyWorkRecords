import { api } from "../api.js";
import { openModal } from "../components/modal.js";
import { skeletonLines } from "../components/skeleton.js";
import { showToast } from "../components/toast.js";
import { copyToClipboard, escapeHtml, formatTimeShort, renderSafeMarkdown } from "../utils.js";

const ENTITY_TYPE_LABELS = {
  record: "工作记录",
  knowledge: "知识文档",
  report: "工作报告",
};

function shareTokenKey(shareCode) {
  return `worklog_share_token_${shareCode}`;
}

function getStoredShareToken(shareCode) {
  try {
    return sessionStorage.getItem(shareTokenKey(shareCode)) || "";
  } catch (_) {
    return "";
  }
}

function setStoredShareToken(shareCode, token) {
  try {
    if (token) {
      sessionStorage.setItem(shareTokenKey(shareCode), token);
    } else {
      sessionStorage.removeItem(shareTokenKey(shareCode));
    }
  } catch (_) {}
}

function renderUnavailableCard(container, message = "分享链接不存在或已失效") {
  container.innerHTML = `
    <div class="share-wrap">
      <div class="share-card share-card--narrow" style="text-align:center">
        <div style="font-size:34px;margin-bottom:10px">🔗</div>
        <h2 style="margin:0 0 8px">${escapeHtml(message)}</h2>
        <p style="margin:0;color:var(--color-text-secondary);font-size:13px">
          该分享可能已被吊销、已过期，或原内容已被删除。
        </p>
      </div>
    </div>
  `;
}

function renderPasswordGate(container, share, shareCode, onUnlocked) {
  const typeLabel = ENTITY_TYPE_LABELS[share.entity_type] || share.entity_type || "内容";
  container.innerHTML = `
    <div class="share-wrap">
      <form class="share-card share-card--narrow" id="share-unlock-form">
        <div style="text-align:center;margin-bottom:18px">
          <div style="font-size:32px;margin-bottom:8px">🔐</div>
          <span class="badge badge-primary">${escapeHtml(typeLabel)}</span>
          <h2 style="margin:10px 0 4px">${escapeHtml(share.title || "受保护的分享内容")}</h2>
          <p style="margin:0;color:var(--color-text-secondary);font-size:13px">
            请输入访问密码以解锁阅读${share.expires_at ? ` · 有效期至 ${escapeHtml(formatTimeShort(share.expires_at))}` : ""}
          </p>
        </div>
        <div class="form-group">
          <label class="form-label" for="share-pw-input">访问密码</label>
          <input id="share-pw-input" type="password" class="input" placeholder="请输入分享密码" autocomplete="current-password" required autofocus />
        </div>
        <div id="share-pw-err" class="share-error hidden"></div>
        <button type="submit" class="btn btn-primary btn-block" id="share-pw-submit">解锁阅读</button>
      </form>
    </div>
  `;

  const form = container.querySelector("#share-unlock-form");
  const pwInput = container.querySelector("#share-pw-input");
  const errEl = container.querySelector("#share-pw-err");
  const submitBtn = container.querySelector("#share-pw-submit");

  form.onsubmit = async (e) => {
    e.preventDefault();
    if (submitBtn.disabled) return;
    const password = pwInput.value;
    if (!password) {
      errEl.textContent = "请输入访问密码";
      errEl.classList.remove("hidden");
      return;
    }

    const origText = submitBtn.textContent;
    submitBtn.disabled = true;
    submitBtn.textContent = "验证中…";
    errEl.classList.add("hidden");
    try {
      // Use native fetch() directly to avoid api.js 401 admin-auth redirect
      const resp = await fetch(`/api/v1/public/shares/${encodeURIComponent(shareCode)}/verify`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }),
      });
      const payload = await resp.json().catch(() => ({}));
      if (!resp.ok || (payload.code !== undefined && payload.code !== 0)) {
        if (resp.status === 404) {
          renderUnavailableCard(container, "分享链接不存在或已失效");
          return;
        }
        errEl.textContent = payload.message || (resp.status === 401 ? "访问密码错误" : `验证失败 (${resp.status})`);
        errEl.classList.remove("hidden");
        return;
      }
      const token = payload.data?.share_token || "";
      if (!token) {
        errEl.textContent = "未能获取访问凭证，请重试";
        errEl.classList.remove("hidden");
        return;
      }
      setStoredShareToken(shareCode, token);
      await onUnlocked();
    } catch (_) {
      if (errEl.isConnected) {
        errEl.textContent = "网络请求失败，请稍后重试";
        errEl.classList.remove("hidden");
      }
    } finally {
      if (submitBtn.isConnected) {
        submitBtn.disabled = false;
        submitBtn.textContent = origText;
      }
    }
  };
}

function renderUnlockedShare(container, share) {
  const typeLabel = ENTITY_TYPE_LABELS[share.entity_type] || share.entity_type || "内容";
  const tags = Array.isArray(share.tags) ? share.tags : [];
  container.innerHTML = `
    <div class="share-wrap">
      <article class="share-card">
        <header class="share-header">
          <div class="share-meta">
            <span class="badge badge-primary">${escapeHtml(typeLabel)}</span>
            ${share.updated_at ? `<span>更新于 ${escapeHtml(formatTimeShort(share.updated_at))}</span>` : ""}
            <span>浏览 ${Number(share.view_count || 0)} 次</span>
            ${share.expires_at ? `<span>有效期至 ${escapeHtml(formatTimeShort(share.expires_at))}</span>` : ""}
          </div>
          <h1 class="share-title">${escapeHtml(share.title || "未命名分享")}</h1>
          ${
            tags.length
              ? `<div class="share-tags">${tags.map((t) => `<span class="tag-pill">#${escapeHtml(t)}</span>`).join("")}</div>`
              : ""
          }
        </header>
        <div class="markdown-body">${renderSafeMarkdown(share.content || "")}</div>
      </article>
    </div>
  `;
}

/** Render anonymous read-only share reader page using native fetch() without admin auth hooks. */
export async function renderShare(container, { param } = {}) {
  const shareCode = (param || "").trim();
  if (!shareCode) {
    renderUnavailableCard(container, "分享链接不存在或已失效");
    return;
  }

  const loadShare = async () => {
    container.innerHTML = `
      <div class="share-wrap">
        <div class="share-card">${skeletonLines(6)}</div>
      </div>
    `;
    try {
      const headers = {};
      const storedToken = getStoredShareToken(shareCode);
      if (storedToken) {
        headers["X-Share-Token"] = storedToken;
      }
      // Use native fetch() directly so 401/404 never triggers admin token clear or #/login redirect
      const resp = await fetch(`/api/v1/public/shares/${encodeURIComponent(shareCode)}`, {
        method: "GET",
        headers,
      });
      const payload = await resp.json().catch(() => ({}));
      if (!resp.ok || (payload.code !== undefined && payload.code !== 0) || !payload.data) {
        renderUnavailableCard(container, resp.status === 404 || resp.status === 410
          ? "分享链接不存在或已失效" : "分享服务暂不可用，请稍后重试");
        return;
      }

      const share = payload.data;
      if (share.requires_password && !share.unlocked) {
        if (storedToken) {
          setStoredShareToken(shareCode, "");
        }
        renderPasswordGate(container, share, shareCode, loadShare);
        return;
      }

      renderUnlockedShare(container, share);
    } catch (_) {
      renderUnavailableCard(container, "分享链接加载失败，请稍后重试");
    }
  };

  await loadShare();
}

function openShareResultModal(res, title) {
  const shareUrl = `${window.location.origin}/#/share/${res.share_code}`;
  openModal({
    title: `🔗 分享链接已创建：${title || res.title_snapshot || ""}`,
    bodyHtml: `
      <p style="font-size:13px;color:var(--color-text-secondary);margin-top:0">
        该链接为只读访问入口，${res.has_password ? "已开启密码保护" : "无需密码即可访问"}${res.expires_at ? `，有效期至 ${escapeHtml(formatTimeShort(res.expires_at))}` : "，永久有效"}。
      </p>
      <div class="form-group" style="margin-bottom:0">
        <label class="form-label">分享链接</label>
        <div class="code-block-copy">
          <code>${escapeHtml(shareUrl)}</code>
          <div class="code-block-copy-actions">
            <button type="button" class="btn btn-primary btn-sm" id="share-copy-url">复制分享链接</button>
          </div>
        </div>
      </div>
    `,
    footerHtml: `<button type="button" class="btn btn-primary" id="share-done-btn">完成</button>`,
    onMount: (box, close) => {
      box.querySelector("#share-copy-url").onclick = async () => {
        try {
          await copyToClipboard(shareUrl);
          showToast("分享链接已复制到剪贴板", "success");
        } catch (_) {
          showToast("复制失败，请手动选中复制", "warning");
        }
      };
      box.querySelector("#share-done-btn").onclick = close;
    },
  });
}

/** Open reusable modal to create a read-only share link for record, knowledge, or report. */
export function openCreateShareModal({ entityType, entityId, title = "" }) {
  const typeLabel = ENTITY_TYPE_LABELS[entityType] || entityType;
  openModal({
    title: "🔗 创建只读分享链接",
    bodyHtml: `
      <div class="form-group">
        <label class="form-label">分享内容</label>
        <div style="font-size:13px;color:var(--color-text)">
          <span class="badge badge-primary">${escapeHtml(typeLabel)}</span>
          <strong style="margin-left:6px">${escapeHtml(title || entityId)}</strong>
        </div>
      </div>
      <div class="form-group">
        <label class="form-label" for="share-exp-days">有效期（天，1~3650，留空表示永久）</label>
        <input id="share-exp-days" type="number" min="1" max="3650" class="input" placeholder="永久有效" />
      </div>
      <div class="form-group" style="margin-bottom:0">
        <label class="form-label" for="share-create-pw">访问密码（可选，留空表示公开只读）</label>
        <input id="share-create-pw" type="password" maxlength="64" class="input" autocomplete="new-password" placeholder="留空不设密码，首尾空格会保留" />
      </div>
    `,
    footerHtml: `
      <button type="button" class="btn" id="share-create-cancel">取消</button>
      <button type="button" class="btn btn-primary" id="share-create-submit">生成分享链接</button>
    `,
    onMount: (box, close) => {
      box.querySelector("#share-create-cancel").onclick = close;
      const submitBtn = box.querySelector("#share-create-submit");
      submitBtn.onclick = async () => {
        if (submitBtn.disabled) return;
        const expRaw = box.querySelector("#share-exp-days").value.trim();
        const password = box.querySelector("#share-create-pw").value;
        const payload = {
          entity_type: entityType,
          entity_id: entityId,
        };
        if (expRaw !== "") {
          const days = Number(expRaw);
          if (!Number.isInteger(days) || days < 1 || days > 3650) {
            showToast("有效期需为 1-3650 之间的整数", "warning");
            return;
          }
          payload.expires_days = days;
        }
        if (password && /^[\s\u001c-\u001f\u0085]+$/u.test(password)) {
          showToast("分享密码不能全为空白", "warning");
          return;
        }
        if (password) {
          payload.password = password;
        }

        const origText = submitBtn.textContent;
        submitBtn.disabled = true;
        submitBtn.textContent = "生成中…";
        try {
          const res = await api.post("/shares", payload);
          close();
          openShareResultModal(res, title);
        } catch (err) {
          showToast(err.message || "创建分享链接失败", "error");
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
