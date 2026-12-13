export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");

  const REL_LABELS = {
    manager: "上级/汇报对象",
    peer: "平级同事",
    report: "下属成员",
    client: "客户/合作方",
    mentor: "导师/顾问",
    other: "其他关系",
  };

  async function renderPage(container) {
    let contacts = [];
    let selectedId = null;
    let interFilterQ = "";
    const checkedIds = new Set();

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🤝 协作者与 1v1 沟通档案</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">以人为轴管理 1v1 纪要、待办承诺跟踪、超期跟进预警与会前 AI 简报</div>
        </div>
        <div class="pc-header-actions">
          <button type="button" class="btn btn-primary btn-sm" id="pc-add-btn">+ 新建联系人</button>
          <button type="button" class="btn btn-sm" id="pc-settings-btn">⚙️ 参数</button>
        </div>
      </div>

      <div class="pc-layout">
        <div class="card">
          <h3 class="card-title">
            <span>联系人列表</span>
            <span id="pc-count-badge" class="badge">0 人</span>
          </h3>
          <div class="pc-filter-grid">
            <input id="pc-q" class="input" placeholder="搜索姓名/角色/备忘…" />
            <select id="pc-rel-filter" class="select">
              <option value="">全部关系</option>
              <option value="manager">上级</option>
              <option value="peer">同事</option>
              <option value="report">成员</option>
              <option value="client">客户</option>
              <option value="mentor">导师</option>
              <option value="other">其他</option>
            </select>
          </div>
          <label style="font-size:12px;display:flex;align-items:center;gap:6px;margin-bottom:8px">
            <input type="checkbox" id="pc-overdue-only" /> 仅看超期未跟进联系人
          </label>
          <div class="pc-batch-bar" id="pc-batch-bar">
            <label style="font-size:12px;display:inline-flex;align-items:center;gap:5px;cursor:pointer">
              <input type="checkbox" id="pc-select-all" /> 全选
            </label>
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
              <span class="badge" id="pc-sel-count">已选 0 人</span>
              <button type="button" class="btn btn-sm btn-danger" id="pc-batch-del-btn" disabled>🗑️ 批量删除</button>
            </div>
          </div>
          <div id="pc-list"><div style="font-size:13px;color:var(--color-text-muted)">加载中…</div></div>
        </div>

        <div class="card" id="pc-detail-card">
          <div style="font-size:13px;color:var(--color-text-muted)">点击左侧联系人查看 1v1 沟通档案与会前简报</div>
        </div>
      </div>
    `;

    container.querySelector("#pc-settings-btn").onclick = () => {
      window.location.hash = "#/settings?plugin=people-crm";
    };

    const qEl = container.querySelector("#pc-q");
    const relEl = container.querySelector("#pc-rel-filter");
    const overdueEl = container.querySelector("#pc-overdue-only");
    const selectAllEl = container.querySelector("#pc-select-all");
    const selCountEl = container.querySelector("#pc-sel-count");
    const batchDelBtn = container.querySelector("#pc-batch-del-btn");
    const listEl = container.querySelector("#pc-list");
    const detailEl = container.querySelector("#pc-detail-card");

    function syncBatchUi() {
      const visibleIds = contacts.map((c) => c.id);
      const checkedVisible = visibleIds.filter((id) => checkedIds.has(id)).length;
      selCountEl.textContent = `已选 ${checkedIds.size} 人`;
      batchDelBtn.disabled = checkedIds.size === 0;
      selectAllEl.checked = visibleIds.length > 0 && checkedVisible === visibleIds.length;
      selectAllEl.indeterminate = checkedVisible > 0 && checkedVisible < visibleIds.length;
    }

    function openContactModal(existing) {
      const isEdit = Boolean(existing);
      const init = existing || { name: "", role: "", relation: "peer", followup_days: 14, notes: "" };
      uiCtx.openModal({
        title: isEdit ? `✏️ 编辑联系人：${init.name}` : "🤝 新建协作者档案",
        bodyHtml: `
          <div class="pc-form-grid-2">
            <div class="form-group"><label class="form-label">姓名 *</label><input id="pc-f-name" class="input" value="${esc(init.name)}" /></div>
            <div class="form-group"><label class="form-label">职位/团队</label><input id="pc-f-role" class="input" value="${esc(init.role || "")}" /></div>
          </div>
          <div class="pc-form-grid-2">
            <div class="form-group">
              <label class="form-label">关系定位</label>
              <select id="pc-f-rel" class="select">
                <option value="peer" ${init.relation === "peer" ? "selected" : ""}>平级同事</option>
                <option value="manager" ${init.relation === "manager" ? "selected" : ""}>上级</option>
                <option value="report" ${init.relation === "report" ? "selected" : ""}>下属成员</option>
                <option value="client" ${init.relation === "client" ? "selected" : ""}>客户/合作方</option>
                <option value="mentor" ${init.relation === "mentor" ? "selected" : ""}>导师/顾问</option>
                <option value="other" ${init.relation === "other" ? "selected" : ""}>其他关系</option>
              </select>
            </div>
            <div class="form-group"><label class="form-label">跟进周期 (天)</label><input id="pc-f-days" type="number" min="1" max="365" class="input" value="${esc(String(init.followup_days || 14))}" /></div>
          </div>
          <div class="form-group"><label class="form-label">备忘</label><textarea id="pc-f-notes" class="textarea" rows="2">${esc(init.notes || "")}</textarea></div>
        `,
        footerHtml: `<button type="button" class="btn" id="pc-f-cancel">取消</button><button type="button" class="btn btn-primary" id="pc-f-save">${isEdit ? "保存修改" : "创建"}</button>`,
        onMount: (box, close) => {
          box.querySelector("#pc-f-cancel").onclick = close;
          const saveBtn = box.querySelector("#pc-f-save");
          saveBtn.onclick = async () => {
            const name = box.querySelector("#pc-f-name").value.trim();
            if (!name) {
              uiCtx.showToast("请填写联系人姓名", "warning");
              return;
            }
            const payload = {
              name,
              role: box.querySelector("#pc-f-role").value.trim(),
              relation: box.querySelector("#pc-f-rel").value,
              followup_days: Math.max(1, Number(box.querySelector("#pc-f-days").value || 14)),
              notes: box.querySelector("#pc-f-notes").value.trim(),
            };
            saveBtn.disabled = true;
            try {
              if (isEdit) {
                await uiCtx.api.patch(`contacts/${encodeURIComponent(existing.id)}`, payload);
                uiCtx.showToast("联系人资料已更新", "success");
              } else {
                const created = await uiCtx.api.post("contacts", payload);
                selectedId = created.id;
                uiCtx.showToast("已创建联系人档案", "success");
              }
              close();
              await loadContacts();
            } catch (err) {
              uiCtx.showToast(err.message || "保存联系人失败", "error");
            } finally {
              saveBtn.disabled = false;
            }
          };
        },
      });
    }

    function renderDetail() {
      const c = contacts.find((x) => x.id === selectedId);
      if (!c) {
        detailEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">点击左侧联系人查看 1v1 沟通档案与会前简报</div>`;
        return;
      }
      const allInters = c.interactions || [];
      const iq = interFilterQ.trim().toLowerCase();
      const filteredInters = iq
        ? allInters.filter(
            (it) =>
              String(it.topic || "").toLowerCase().includes(iq) ||
              String(it.summary || "").toLowerCase().includes(iq) ||
              String(it.date || "").toLowerCase().includes(iq)
          )
        : allInters;

      detailEl.innerHTML = `
        <div class="pc-detail-head" style="margin-bottom:12px">
          <div style="min-width:0;flex:1">
            <h3 style="margin:0;font-size:17px">${esc(c.name)} <span class="badge">${esc(REL_LABELS[c.relation] || c.relation)}</span></h3>
            <div style="font-size:12px;color:var(--color-text-muted);margin-top:4px">${esc(c.role || "未设置职位")} · 建议每 ${esc(String(c.followup_days))} 天跟进 · 上次联系 ${esc(c.last_contact_date || "暂无")}</div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            <button type="button" class="btn btn-sm" id="pc-brief-btn">✨ 会前简报</button>
            <button type="button" class="btn btn-sm" id="pc-edit-contact-btn">✏️ 编辑</button>
            <button type="button" class="btn btn-primary btn-sm" id="pc-add-inter-btn">+ 记录 1v1</button>
            <button type="button" class="btn btn-sm btn-danger" id="pc-del-contact-btn">删除</button>
          </div>
        </div>
        ${c.notes ? `<div style="font-size:13px;padding:8px 10px;background:var(--color-bg-secondary);border-radius:var(--radius-sm);margin-bottom:10px">${esc(c.notes)}</div>` : ""}
        <div id="pc-brief-box" class="hidden" style="padding:10px;border:1px solid var(--color-primary);border-radius:var(--radius-md);margin-bottom:12px;font-size:13px"></div>
        <div class="pc-inter-top" style="margin:8px 0">
          <h4 style="margin:0;font-size:14px">历史 1v1 互动 (${allInters.length})</h4>
          ${allInters.length ? `<input id="pc-inter-filter-q" type="search" class="input" style="max-width:220px" placeholder="过滤沟通主题或纪要…" value="${esc(interFilterQ)}" />` : ""}
        </div>
        <div id="pc-inter-list">
          ${
            filteredInters.length
              ? filteredInters
                  .map(
                    (it) => `
                      <div class="pc-inter-card">
                        <div class="pc-inter-top">
                          <b>${esc(it.date)} · ${esc(it.topic)}</b>
                          <button type="button" class="btn btn-sm pc-del-inter-btn" data-iid="${esc(it.id)}">删</button>
                        </div>
                        <div style="font-size:13px;margin:6px 0;white-space:pre-wrap">${esc(it.summary)}</div>
                        ${(it.commitments || [])
                          .map(
                            (cm) => `
                              <div class="pc-commit-row" style="font-size:12px;padding:4px 0;border-top:1px dashed var(--color-border)">
                                <span>☑️ ${esc(cm)}</span>
                                <button type="button" class="btn btn-sm pc-commit-task-btn" data-cm="${esc(cm)}">+ 转为任务</button>
                              </div>
                            `
                          )
                          .join("")}
                      </div>
                    `
                  )
                  .join("")
              : `<div style="font-size:13px;color:var(--color-text-muted)">${allInters.length ? "未找到匹配的沟通记录" : "暂无沟通记录，点击上方「+ 记录 1v1」添加"}</div>`
          }
        </div>
      `;

      const interFilterEl = detailEl.querySelector("#pc-inter-filter-q");
      if (interFilterEl) {
        interFilterEl.oninput = () => {
          const pos = interFilterEl.selectionStart || interFilterEl.value.length;
          interFilterQ = interFilterEl.value;
          renderDetail();
          const next = detailEl.querySelector("#pc-inter-filter-q");
          if (next) {
            next.focus();
            next.setSelectionRange?.(pos, pos);
          }
        };
      }

      detailEl.querySelector("#pc-edit-contact-btn").onclick = () => openContactModal(c);

      detailEl.querySelector("#pc-del-contact-btn").onclick = async () => {
        const ok = await uiCtx.confirmDialog({
          title: "删除联系人档案",
          message: `确认删除联系人「${c.name}」及其全部 1v1 沟通记录？此操作不可撤销。`,
          confirmText: "确认删除",
          dangerLevel: "medium",
        });
        if (!ok) return;
        try {
          await uiCtx.api.del(`contacts/${encodeURIComponent(c.id)}`);
          checkedIds.delete(c.id);
          selectedId = null;
          await loadContacts();
          uiCtx.showToast("已删除联系人", "success");
        } catch (err) {
          uiCtx.showToast(err.message || "删除联系人失败", "error");
        }
      };

      detailEl.querySelector("#pc-brief-btn").onclick = async () => {
        const box = detailEl.querySelector("#pc-brief-box");
        box.classList.remove("hidden");
        box.textContent = "生成会前简报中…";
        try {
          const res = await uiCtx.api.post(`contacts/${encodeURIComponent(c.id)}/prep-brief`, {});
          box.innerHTML = uiCtx.renderSafeMarkdown(res.brief || "");
        } catch (err) {
          box.textContent = err.message || "生成失败";
          uiCtx.showToast(err.message || "生成会前简报失败", "error");
        }
      };

      detailEl.querySelector("#pc-add-inter-btn").onclick = () => {
        uiCtx.openModal({
          title: `📝 记录与「${esc(c.name)}」的 1v1 沟通`,
          bodyHtml: `
            <div class="form-group">
              <label class="form-label">沟通主题 *</label>
              <input id="pc-i-topic" class="input" placeholder="例如：Q4 目标对齐与阻塞协调" />
            </div>
            <div class="form-group">
              <label class="form-label">核心纪要 *</label>
              <textarea id="pc-i-summary" class="textarea" rows="4" placeholder="记录讨论结论与关注点…"></textarea>
            </div>
            <div class="form-group">
              <label class="form-label">我方承诺 / 待跟进事项（每行一条，可选）</label>
              <textarea id="pc-i-commits" class="textarea" rows="2" placeholder="例如：周五前输出设计评审文档"></textarea>
            </div>
            <label style="font-size:13px;display:flex;align-items:center;gap:6px"><input type="checkbox" id="pc-i-sync" checked /> 同步保存为「会议记录」到工作库</label>
          `,
          footerHtml: `<button type="button" class="btn" id="pc-i-cancel">取消</button><button type="button" class="btn btn-primary" id="pc-i-save">保存</button>`,
          onMount: (box, close) => {
            box.querySelector("#pc-i-cancel").onclick = close;
            const saveBtn = box.querySelector("#pc-i-save");
            saveBtn.onclick = async () => {
              const topic = box.querySelector("#pc-i-topic").value.trim();
              const summary = box.querySelector("#pc-i-summary").value.trim();
              if (!topic || !summary) {
                uiCtx.showToast("请填写沟通主题与核心纪要", "warning");
                return;
              }
              const commitments = box
                .querySelector("#pc-i-commits")
                .value.split("\n")
                .map((s) => s.trim())
                .filter(Boolean);
              saveBtn.disabled = true;
              try {
                await uiCtx.api.post(`contacts/${encodeURIComponent(c.id)}/interactions`, {
                  topic,
                  summary,
                  commitments,
                  sync_to_record: box.querySelector("#pc-i-sync").checked,
                });
                close();
                await loadContacts();
                uiCtx.showToast("已保存 1v1 沟通记录", "success");
              } catch (err) {
                uiCtx.showToast(err.message || "保存沟通记录失败", "error");
              } finally {
                saveBtn.disabled = false;
              }
            };
          },
        });
      };

      detailEl.querySelectorAll(".pc-del-inter-btn").forEach((b) => {
        b.onclick = async () => {
          const ok = await uiCtx.confirmDialog({
            title: "删除沟通记录",
            message: "确认删除这条 1v1 沟通记录？",
            confirmText: "确认删除",
            dangerLevel: "medium",
          });
          if (!ok) return;
          try {
            await uiCtx.api.del(`contacts/${encodeURIComponent(c.id)}/interactions/${encodeURIComponent(b.dataset.iid)}`);
            await loadContacts();
            uiCtx.showToast("已删除沟通记录", "success");
          } catch (err) {
            uiCtx.showToast(err.message || "删除沟通记录失败", "error");
          }
        };
      });

      detailEl.querySelectorAll(".pc-commit-task-btn").forEach((b) => {
        b.onclick = async () => {
          try {
            await uiCtx.api.post(`contacts/${encodeURIComponent(c.id)}/commitment-to-task`, {
              commitment: b.dataset.cm,
              priority: "P2",
            });
            uiCtx.showToast("已转为待办任务", "success");
            await uiCtx.refreshLookups?.();
          } catch (err) {
            uiCtx.showToast(err.message || "转为待办任务失败", "error");
          }
        };
      });
    }

    function renderList() {
      container.querySelector("#pc-count-badge").textContent = `${contacts.length} 人`;
      if (!contacts.length) {
        listEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">暂无匹配联系人</div>`;
        syncBatchUi();
        renderDetail();
        return;
      }
      if (!selectedId || !contacts.some((x) => x.id === selectedId)) {
        selectedId = contacts[0].id;
        interFilterQ = "";
      }
      listEl.innerHTML = contacts
        .map(
          (c) => `
            <div class="pc-contact-item ${c.id === selectedId ? "active" : ""}" data-id="${esc(c.id)}">
              <div class="pc-contact-top">
                <div class="pc-contact-left">
                  <input type="checkbox" class="pc-contact-cb" data-id="${esc(c.id)}" ${checkedIds.has(c.id) ? "checked" : ""} aria-label="选择 ${esc(c.name)}" />
                  <b style="min-width:0;word-break:break-word">${esc(c.name)}</b>
                </div>
                ${c.is_overdue ? `<span class="badge badge-danger">待跟进</span>` : `<span class="badge">${esc(REL_LABELS[c.relation] || c.relation)}</span>`}
              </div>
              <div style="font-size:12px;color:var(--color-text-muted);margin-top:4px">${esc(c.role || "")} · 互动 ${c.interaction_count} 次</div>
            </div>
          `
        )
        .join("");

      listEl.querySelectorAll(".pc-contact-cb").forEach((cb) => {
        cb.onclick = (e) => e.stopPropagation();
        cb.onchange = () => {
          const cid = cb.dataset.id;
          if (cb.checked) checkedIds.add(cid);
          else checkedIds.delete(cid);
          syncBatchUi();
        };
      });

      listEl.querySelectorAll(".pc-contact-item").forEach((el) => {
        el.onclick = () => {
          if (selectedId !== el.dataset.id) {
            selectedId = el.dataset.id;
            interFilterQ = "";
          }
          renderList();
        };
      });
      syncBatchUi();
      renderDetail();
    }

    async function loadContacts() {
      const qs = new URLSearchParams();
      if (qEl.value.trim()) qs.set("q", qEl.value.trim());
      if (relEl.value) qs.set("relation", relEl.value);
      if (overdueEl.checked) qs.set("overdue_only", "true");
      try {
        const res = await uiCtx.api.get(`contacts?${qs.toString()}`);
        contacts = res?.items || [];
        renderList();
      } catch (err) {
        uiCtx.showToast(err.message || "加载联系人失败", "error");
        listEl.innerHTML = `<div style="font-size:13px;color:var(--color-danger)">加载失败：${esc(err.message || "未知错误")}</div>`;
      }
    }

    selectAllEl.onchange = () => {
      contacts.forEach((c) => {
        if (selectAllEl.checked) checkedIds.add(c.id);
        else checkedIds.delete(c.id);
      });
      renderList();
    };

    batchDelBtn.onclick = async () => {
      const ids = Array.from(checkedIds);
      if (!ids.length) return;
      const ok = await uiCtx.confirmDialog({
        title: "批量删除联系人",
        message: `确认永久删除选中的 ${ids.length} 位联系人及其 1v1 档案？此操作不可撤销。`,
        confirmText: `确认删除 (${ids.length})`,
        dangerLevel: "medium",
      });
      if (!ok) return;
      batchDelBtn.disabled = true;
      try {
        const res = await uiCtx.api.post("contacts/batch", { ids, action: "delete" });
        ids.forEach((id) => checkedIds.delete(id));
        if (selectedId && ids.includes(selectedId)) selectedId = null;
        uiCtx.showToast(`已批量删除 ${res.affected || 0} 位联系人`, "success");
        await loadContacts();
      } catch (err) {
        uiCtx.showToast(err.message || "批量删除失败", "error");
        syncBatchUi();
      }
    };

    container.querySelector("#pc-add-btn").onclick = () => openContactModal(null);
    qEl.oninput = () => loadContacts();
    relEl.onchange = () => loadContacts();
    overdueEl.onchange = () => loadContacts();

    await loadContacts();
  }

  async function renderWidget(bodyEl) {
    bodyEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">加载中…</div>`;
    try {
      const res = await uiCtx.api.get("contacts");
      const items = res?.items || [];
      bodyEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px">
          <span class="badge">联系人 ${items.length} · 待跟进 ${Number(res?.overdue_count || 0)}</span>
          <a href="#/people-crm" class="btn btn-sm btn-primary">打开人脉档案</a>
        </div>
        ${items
          .slice(0, 3)
          .map((c) => `<div style="font-size:12px;padding:4px 0;border-bottom:1px dashed var(--color-border)">🤝 ${esc(c.name)} (${esc(c.role || c.relation)})</div>`)
          .join("") || `<div style="font-size:12px;color:var(--color-text-muted)">暂无联系人档案</div>`}
      `;
    } catch (err) {
      bodyEl.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
    }
  }

  uiCtx.registerRoute("people-crm", { label: "协作者 CRM", icon: "🤝", render: renderPage });
  uiCtx.registerDashboardWidget({ id: "people-crm-widget", title: "🤝 协作者跟进看板", defaultHidden: true, render: renderWidget });
}
