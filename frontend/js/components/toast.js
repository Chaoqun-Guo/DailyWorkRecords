const ICONS = {
  success: "✓",
  error: "✕",
  warning: "⚠",
  info: "ℹ",
};

export function showToast(message, type = "info") {
  const container = document.getElementById("toast-container");
  if (!container) return;

  while (container.children.length >= 3) {
    container.firstElementChild.remove();
  }

  const el = document.createElement("div");
  el.className = `toast toast-${type}`;
  el.innerHTML = `
    <span><strong>${ICONS[type] || "ℹ"}</strong> </span>
    <button class="toast-close" aria-label="关闭">×</button>
  `;
  el.querySelector("span").append(document.createTextNode(String(message)));
  el.querySelector(".toast-close").onclick = () => el.remove();
  container.appendChild(el);

  if (type !== "error") {
    const ttl = type === "warning" ? 5000 : 3000;
    setTimeout(() => el.remove(), ttl);
  }
}
