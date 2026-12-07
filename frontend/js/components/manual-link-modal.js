import { api } from "../api.js";
import { openModal } from "./modal.js";
import { skeletonLines } from "./skeleton.js";
import { showToast } from "./toast.js";
import { entityHref, escapeHtml } from "../utils.js";

export const ENTITY_TYPE_META = {
  knowledge: { icon: "🧠", label: "知识库" },
  record: { icon: "📝", label: "工作记录" },
  problem: { icon: "🐛", label: "问题排查" },
  project: { icon: "📁", label: "项目" },
};

export function renderOutgoingLinksHtml(
  links,
  {
    unlinkPrefix = "data-ml-unlink",
    emptyText = "暂无手动/双向关联，点击右侧「+ 添加手动关联」选择目标内容",
  } = {}
) {
  if (!links || !links.length) {
    return `<span style="font-size:12px;color:var(--color-text-muted)">${escapeHtml(emptyText)}</span>`;
  }
  return links
    .map((lk) => {
      const meta = ENTITY_TYPE_META[lk.target_type] || { icon: "🔗", label: "未解析" };
      const label = lk.display_title || lk.target_title;
      const inner =
        lk.resolved && lk.target_type && lk.target_id
          ? `<a href="${entityHref(lk.target_type, lk.target_id)}" style="color:var(--color-primary);text-decoration:none">${meta.icon} ${escapeHtml(label)}</a>`
          : `<span>🔗 ${escapeHtml(label)}</span>`;
      return `<span class="tag-pill" style="display:inline-flex;align-items:center;gap:4px">
        ${inner}
        <button type="button" class="icon-btn" ${unlinkPrefix}-title="${escapeHtml(lk.target_title)}" ${unlinkPrefix}-id="${escapeHtml(lk.target_id || "")}" title="取消关联" style="font-size:11px;line-height:1;padding:0 2px">✕</button>
      </span>`;
    })
    .join("");
}

export function openManualLinkPicker({
  title,
  currentEntityType,
  currentEntityId,
  getExistingLinks,
  linkEndpoint,
  onLinked,
}) {
  let currentFilterType = "";
  let searchTimer = null;

  openModal({
    title,
    bodyHtml: `
      <div style="display:flex;gap:8px;margin-bottom:10px;flex-wrap:wrap">
        <input type="text" class="input" id="ml-link-q" placeholder="搜索知识文档、工作记录、问题或项目标题…" style="flex:1;min-width:200px" />
        <select class="select" id="ml-link-type" style="width:130px">
          <option value="">全部类型</option>
          <option value="knowledge">🧠 知识库</option>
          <option value="record">📝 工作记录</option>
          <option value="problem">🐛 问题排查</option>
          <option value="project">📁 项目</option>
        </select>
      </div>
      <div id="ml-link-results" style="max-height:340px;overflow:auto">${skeletonLines(3)}</div>
    `,
    footerHtml: `<button type="button" class="btn" id="ml-link-close">完成</button>`,
    onMount: (box, close) => {
      box.querySelector("#ml-link-close").onclick = close;
      const qInput = box.querySelector("#ml-link-q");
      const typeSel = box.querySelector("#ml-link-type");
      const resBox = box.querySelector("#ml-link-results");

      const isAlreadyLinked = (cand) => {
        const existing = getExistingLinks() || [];
        return existing.some(
          (lk) =>
            (lk.target_type === cand.entity_type && lk.target_id === cand.entity_id) ||
            lk.target_title === cand.title
        );
      };

      const loadCandidates = async () => {
        const qs = new URLSearchParams({ limit: "30" });
        if (qInput.value.trim()) qs.set("q", qInput.value.trim());
        if (currentFilterType) qs.set("entity_type", currentFilterType);
        try {
          const data = await api.get(`/knowledge/link-suggest?${qs.toString()}`);
          const list = (data.items || []).filter(
            (it) => !(it.entity_type === currentEntityType && it.entity_id === currentEntityId)
          );
          if (!list.length) {
            resBox.innerHTML = `<div style="padding:16px;text-align:center;color:var(--color-text-muted);font-size:13px">未找到可关联的目标条目</div>`;
            return;
          }
          resBox.innerHTML = list
            .map((it) => {
              const meta = ENTITY_TYPE_META[it.entity_type] || { icon: "🔗", label: it.entity_type };
              const linked = isAlreadyLinked(it);
              return `
                <div class="settings-row">
                  <div class="settings-row-main">
                    <div class="settings-row-title">
                      <span>${meta.icon} <strong>${escapeHtml(it.title)}</strong></span>
                      <span class="badge">${escapeHtml(meta.label)}</span>
                    </div>
                    <div class="settings-row-meta">${escapeHtml(it.subtitle || "")}</div>
                  </div>
                  <div class="settings-row-actions">
                    <button type="button" class="btn btn-sm ${linked ? "" : "btn-primary"}" data-pick-link="${escapeHtml(it.entity_id)}" data-pick-type="${escapeHtml(it.entity_type)}" data-pick-title="${escapeHtml(it.title)}" ${linked ? "disabled" : ""}>
                      ${linked ? "已关联" : "+ 关联"}
                    </button>
                  </div>
                </div>`;
            })
            .join("");

          resBox.querySelectorAll("[data-pick-link]").forEach((pbtn) => {
            pbtn.onclick = async () => {
              pbtn.disabled = true;
              pbtn.textContent = "关联中…";
              try {
                const res = await api.post(linkEndpoint, {
                  target_type: pbtn.dataset.pickType,
                  target_id: pbtn.dataset.pickLink,
                  target_title: pbtn.dataset.pickTitle,
                });
                await onLinked(res);
                pbtn.classList.remove("btn-primary");
                pbtn.textContent = "已关联";
                showToast(`已手动关联「${res.target_title}」`, "success");
              } catch (err) {
                pbtn.disabled = false;
                pbtn.textContent = "+ 关联";
                showToast(err.message || "关联失败", "error");
              }
            };
          });
        } catch (err) {
          resBox.innerHTML = `<div style="color:var(--color-danger);font-size:12px">${escapeHtml(err.message)}</div>`;
        }
      };

      qInput.addEventListener("input", () => {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(loadCandidates, 180);
      });
      typeSel.addEventListener("change", () => {
        currentFilterType = typeSel.value;
        loadCandidates();
      });
      qInput.focus();
      loadCandidates();
    },
  });
}
