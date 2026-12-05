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

export function confirmDialog({
  title,
  message,
  confirmText = "确认",
  dangerLevel = "low",
  requireWord = "",
}) {
  return new Promise((resolve) => {
    const btnClass = dangerLevel === "high" ? "btn btn-danger" : "btn btn-primary";
    const extraInput = requireWord
      ? `<div class="form-group" style="margin-top:12px">
           <label class="form-label">请输入 <code>${escapeHtml(requireWord)}</code> 以确认不可逆操作</label>
           <input id="confirm-word-input" class="input" placeholder="${escapeHtml(requireWord)}" />
         </div>`
      : "";

    openModal({
      title,
      bodyHtml: `<p>${escapeHtml(message)}</p>${extraInput}`,
      footerHtml: `
        <button class="btn" id="confirm-cancel-btn">取消</button>
        <button class="${btnClass}" id="confirm-ok-btn" ${requireWord ? "disabled" : ""}>${escapeHtml(confirmText)}</button>
      `,
      onMount: (box, close) => {
        const okBtn = box.querySelector("#confirm-ok-btn");
        const cancelBtn = box.querySelector("#confirm-cancel-btn");
        if (requireWord) {
          const inp = box.querySelector("#confirm-word-input");
          inp.oninput = () => {
            okBtn.disabled = inp.value.trim() !== requireWord;
          };
        }
        cancelBtn.onclick = () => {
          close();
          resolve(false);
        };
        okBtn.onclick = () => {
          close();
          resolve(true);
        };
      },
    });
  });
}
