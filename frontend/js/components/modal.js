import { api } from "../api.js";
import { escapeHtml } from "../utils.js";

export function closeModal() {
  const root = document.getElementById("modal-root");
  if (root) root.innerHTML = "";
}

export function openModal({ title, bodyHtml, footerHtml = "", onMount }) {
  const root = document.getElementById("modal-root");
  if (!root) return;

  root.innerHTML = `
    <div class="modal-backdrop" id="active-modal-backdrop">
      <div class="modal-box" role="dialog" aria-modal="true">
        <div class="modal-header">
          <span>${escapeHtml(title)}</span>
          <button class="icon-btn" id="modal-close-x" aria-label="关闭">✕</button>
        </div>
        <div class="modal-body">${bodyHtml}</div>
        ${footerHtml ? `<div class="modal-footer">${footerHtml}</div>` : ""}
      </div>
    </div>
  `;

  root.querySelector("#modal-close-x").onclick = closeModal;
  root.querySelector("#active-modal-backdrop").onclick = (e) => {
    if (e.target.id === "active-modal-backdrop") closeModal();
  };
  onMount?.(root.querySelector(".modal-box"), closeModal);
}

export function dualVerifyHtml({
  requireWord = "DELETE",
  requirePassword = true,
  wordId = "confirm-word-input",
  pwId = "confirm-pw-input",
  errId = "confirm-err-msg",
} = {}) {
  const wordPart = requireWord
    ? `<div class="form-group" style="margin-top:12px">
         <label class="form-label" for="${wordId}">请输入 <code>${escapeHtml(requireWord)}</code> 以确认高风险不可逆操作 *</label>
         <input id="${wordId}" class="input" autocomplete="off" placeholder="${escapeHtml(requireWord)}" />
       </div>`
    : "";
  const pwPart = requirePassword
    ? `<div class="form-group" style="margin-top:10px;margin-bottom:4px">
         <label class="form-label" for="${pwId}">管理员密码双重验证 *</label>
         <input id="${pwId}" type="password" class="input" autocomplete="current-password" placeholder="请输入管理员登录密码" />
         <div id="${errId}" style="color:var(--color-danger);font-size:12px;margin-top:4px;min-height:16px"></div>
       </div>`
    : "";
  return `${wordPart}${pwPart}`;
}

export function bindDualVerify(
  box,
  {
    requireWord = "DELETE",
    requirePassword = true,
    wordId = "confirm-word-input",
    pwId = "confirm-pw-input",
    errId = "confirm-err-msg",
    okBtnSelector = "#confirm-ok-btn",
    onVerified,
  }
) {
  const okBtn = box.querySelector(okBtnSelector);
  const wordInp = requireWord ? box.querySelector(`#${wordId}`) : null;
  const pwInp = requirePassword ? box.querySelector(`#${pwId}`) : null;
  const errEl = box.querySelector(`#${errId}`);

  const syncReady = () => {
    if (!okBtn) return;
    const wordOk = !requireWord || (wordInp?.value.trim() || "") === requireWord;
    const pwOk = !requirePassword || (pwInp?.value || "").length > 0;
    okBtn.disabled = !(wordOk && pwOk);
    if (errEl) errEl.textContent = "";
  };

  if (wordInp) wordInp.addEventListener("input", syncReady);
  if (pwInp) pwInp.addEventListener("input", syncReady);
  syncReady();

  const submit = async () => {
    if (!okBtn || okBtn.disabled) return;
    const origText = okBtn.textContent;
    if (requirePassword) {
      okBtn.disabled = true;
      okBtn.textContent = "验证密码中…";
      if (errEl) errEl.textContent = "";
      try {
        await api.post("/auth/verify-password", { password: pwInp?.value || "" }, { skipAuthRedirect: true });
      } catch (err) {
        if (errEl) errEl.textContent = err.message || "管理员密码校验失败";
        if (pwInp) {
          pwInp.value = "";
          pwInp.focus();
        }
        if (okBtn.isConnected) {
          okBtn.textContent = origText;
          syncReady();
        }
        return;
      }
    }
    if (okBtn.isConnected) {
      okBtn.textContent = origText;
    }
    await onVerified?.({
      word: wordInp?.value.trim() || "",
      password: pwInp?.value || "",
    });
  };

  if (okBtn) okBtn.onclick = submit;
  const onEnter = (ev) => {
    if (ev.key === "Enter" && okBtn && !okBtn.disabled) {
      ev.preventDefault();
      submit();
    }
  };
  wordInp?.addEventListener("keydown", onEnter);
  pwInp?.addEventListener("keydown", onEnter);
}

export function confirmDialog({
  title,
  message,
  confirmText = "确认",
  dangerLevel = "low",
  requireWord,
  requirePassword,
  returnVerification = false,
}) {
  const effectiveWord = requireWord !== undefined ? requireWord : dangerLevel === "high" ? "DELETE" : "";
  const effectivePassword = requirePassword !== undefined ? requirePassword : dangerLevel === "high";

  return new Promise((resolve) => {
    const btnClass = dangerLevel === "high" ? "btn btn-danger" : "btn btn-primary";
    const verifyBlock = dualVerifyHtml({
      requireWord: effectiveWord,
      requirePassword: effectivePassword,
    });

    openModal({
      title,
      bodyHtml: `<p>${escapeHtml(message)}</p>${verifyBlock}`,
      footerHtml: `
        <button class="btn" id="confirm-cancel-btn">取消</button>
        <button class="${btnClass}" id="confirm-ok-btn" ${effectiveWord || effectivePassword ? "disabled" : ""}>${escapeHtml(confirmText)}</button>
      `,
      onMount: (box, close) => {
        const cancelBtn = box.querySelector("#confirm-cancel-btn");
        cancelBtn.onclick = () => {
          close();
          resolve(false);
        };
        box.querySelector("#modal-close-x").onclick = cancelBtn.onclick;
        box.parentElement.onclick = event => {
          if (event.target === box.parentElement) cancelBtn.click();
        };
        bindDualVerify(box, {
          requireWord: effectiveWord,
          requirePassword: effectivePassword,
          okBtnSelector: "#confirm-ok-btn",
          onVerified: (proof) => {
            close();
            resolve(returnVerification ? proof : true);
          },
        });
      },
    });
  });
}
