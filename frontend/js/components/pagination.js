export function renderPagination(container, { page, pageSize, total, onPageChange }) {
  if (!container) return;
  const totalPages = Math.max(1, Math.ceil((total || 0) / (pageSize || 20)));
  if (total <= pageSize) {
    container.innerHTML = total > 0 ? `<div style="font-size:12px;color:var(--color-text-muted);padding:8px 0">共 ${total} 条</div>` : "";
    return;
  }
  container.innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px 4px;font-size:12px">
      <button class="btn btn-sm" id="pg-prev" ${page <= 1 ? "disabled" : ""}>← 上一页</button>
      <span style="color:var(--color-text-secondary)">第 ${page} / ${totalPages} 页 · 共 ${total} 条</span>
      <button class="btn btn-sm" id="pg-next" ${page >= totalPages ? "disabled" : ""}>下一页 →</button>
    </div>
  `;
  container.querySelector("#pg-prev").onclick = () => {
    if (page > 1) onPageChange(page - 1);
  };
  container.querySelector("#pg-next").onclick = () => {
    if (page < totalPages) onPageChange(page + 1);
  };
}
