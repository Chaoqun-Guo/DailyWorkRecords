import { api } from "../api.js";
import { entityHref, escapeHtml } from "../utils.js";

const labels = {record:"记录", task:"任务", problem:"问题", knowledge:"知识", report:"报告", project:"项目"};

export function bindRelated(panel, kind, key, version) {
  const snapshot = kind === "report";
  const button = document.createElement("button");
  button.type = "button";
  button.className = "btn btn-sm";
  button.textContent = snapshot ? "查看生成来源" : "查看关联与追溯";
  panel.append(button);
  const list = document.createElement("div");
  panel.append(list);
  const load = async page => {
    button.disabled = true;
    list.textContent = "正在查询…";
    try {
      const path = snapshot ? `/reports/${encodeURIComponent(key)}/sources?page=${page}`
        : "/search/trace?" + new URLSearchParams({kind, key, page});
      const data = await api.get(path);
      if (snapshot && !data.known) { list.textContent = "此版本没有生成来源记录。"; return; }
      if (snapshot && data.version !== version) { list.textContent = "报告已变化，请刷新后重查。"; return; }
      const more = snapshot ? data.total > page * 30 : data.more;
      list.innerHTML = (snapshot ? `<p>生成输入共 ${data.total} 项，显示当前标题。手工编辑不改变原始清单。</p>` : "") +
        (data.items.map(item => {
          const type = item.kind || item.entity_type;
          const label = labels[type] || "条目";
          if (item.available === false) return `<p>${label} · 已不可用</p>`;
          const href = entityHref(type, encodeURIComponent(item.id));
          return `<p><a href="${escapeHtml(href)}">${escapeHtml(item.reason || "来源")} · ${label} · ${escapeHtml(item.title || item.id)}</a></p>`;
        }).join("") || "暂无关联") +
        (page > 1 ? '<button class="btn btn-sm" data-prev>上一页</button>' : "") +
        (more ? '<button class="btn btn-sm" data-more>下一页</button>' : "");
      list.querySelector("[data-prev]")?.addEventListener("click", () => load(page - 1));
      list.querySelector("[data-more]")?.addEventListener("click", () => load(page + 1));
    } catch (err) { list.textContent = "追溯失败。" + err.message; }
    finally { button.disabled = false; }
  };
  button.onclick = () => list.textContent ? list.replaceChildren() : load(1);
}
