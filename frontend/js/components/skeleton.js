import { escapeHtml } from "../utils.js";

export function skeletonLines(count = 4) {
  return `<div class="card">${Array.from({ length: count })
    .map((_, i) => `<div class="skeleton" style="width:${i % 2 === 0 ? "90%" : "65%"}"></div>`)
    .join("")}</div>`;
}

export function emptyState(icon, text, actionLabel = "", actionId = "") {
  return `
    <div class="empty-state card">
      <div style="font-size:32px;margin-bottom:8px">${icon}</div>
      <p style="margin:0 0 12px">${escapeHtml(text)}</p>
      ${actionLabel ? `<button class="btn btn-primary btn-sm" id="${actionId}">${escapeHtml(actionLabel)}</button>` : ""}
    </div>
  `;
}
