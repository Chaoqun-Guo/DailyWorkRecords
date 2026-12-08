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

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">🤝 协作者与 1v1 沟通档案</h1>
          <div style="font-size:12px;color:var(--color-text-muted)">以人为轴管理 1v1 纪要、待办承诺跟踪、超期跟进预警与会前 AI 简报</div>
        </div>
        <div style="display:flex;gap:8px">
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
          <div style="display:grid;grid-template-columns:1fr 120px;gap:6px;margin-bottom:8px">
            <input id="pc-q" class="input" placeholder="搜索姓名/角色/备忘…" />
            <select id="pc-rel-filter" class="select">
              <option value="">全部关系</option>
              <option value="manager">上级</option>
              <option value="peer">同事</option>
              <option value="report">成员</option>
              <option value="client">客户</option>
              <option value="mentor">导师</option>
            </select>
          </div>
          <label style="font-size:12px;display:flex;align-items:center;gap:6px;margin-bottom:10px">
            <input type="checkbox" id="pc-overdue-only" /> 仅看超期未跟进联系人
          </label>
          <div id="pc-list"><div style="font-size:13px;color:var(--color-text-muted)">加载中…</div></div>
        </div>

        <div class="card" id="pc-detail-card">
          <div style="font-size:13px;color:var(--color-text-muted)">点击左侧联系人查看 1v1 沟通档案与会前简报</div>
        </div>
      </div>
    `;

    container.querySelector("#pc-settings-btn").onclick = () => {
      window.location.hash = "#/settings";
    };

    const qEl = container.querySelector("#pc-q");
    const relEl = container.querySelector("#pc-rel-filter");
    const overdueEl = container.querySelector("#pc-overdue-only");
    const listEl = container.querySelector("#pc-list");
    const detailEl = container.querySelector("#pc-detail-card");

    function renderDetail() {
      const c = contacts.find((x) => x.id === selectedId);
      if (!c) {
        detailEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">点击左侧联系人查看 1v1 沟通档案与会前简报</div>`;
        return;
      }
      detailEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:10px;margin-bottom:12px">
          <div>
            <h3 style="margin:0;font-size:17px">${esc(c.name)} <span class="badge">${esc(REL_LABELS[c.relation] || c.relation)}</span></h3>
            <div style="font-size:12px;color:var(--color-text-muted);margin-top:4px">${esc(c.role || "未设置职位")} · 建议每 ${c.followup_days} 天跟进 · 上次联系 ${esc(c.last_contact_date || "暂无")}</div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            <button type="button" class="btn btn-sm" id="pc-brief-btn">✨ 会前简报</button>
            <button type="button" class="btn btn-primary btn-sm" id="pc-add-inter-btn">+ 记录 1v1</button>
            <button type="button" class="btn btn-sm" id="pc-del-contact-btn">删除</button>
          </div>
        </div>
        ${c.notes ? `<div style="font-size:13px;padding:8px 10px;background:var(--color-bg-subtle);border-radius:var(--radius-sm);margin-bottom:10px">${esc(c.notes)}</div>` : ""}
        <div id="pc-brief-box" class="hidden" style="padding:10px;border:1px solid var(--color-primary);border-radius:var(--radius-md);margin-bottom:12px;font-size:13px"></div>
        <h4 style="margin:8px 0;font-size:14px">历史 1v1 互动 (${(c.interactions || []).length})</h4>
        <div id="pc-inter-list">
          ${
            (c.interactions || []).length
              ? c.interactions
                  .map(
                    (it) => `
                      <div class="pc-inter-card">
                        <div style="display:flex;justify-content:space-between;align-items:center">
                          <b>${esc(it.date)} · ${esc(it.topic)}</b>
                          <button type="button" class="btn btn-sm pc-del-inter-btn" data-iid="${esc(it.id)}">删</button>
                        </div>
                        <div style="font-size:13px;margin:6px 0;white-space:pre-wrap">${esc(it.summary)}</div>
                        ${(it.commitments || [])
                          .map(
                            (cm) => `
                              <div style="display:flex;justify-content:space-between;align-items:center;font-size:12px;padding:4px 0;border-top:1px dashed var(--color-border)">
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
              : `<div style="font-size:13px;color:var(--color-text-muted)">暂无沟通记录，点击上方「+ 记录 1v1」添加</div>`
          }
        </div>
      `;

      detailEl.querySelector("#pc-del-contact-btn").onclick = async () => {
        await uiCtx.api.del(`contacts/${encodeURIComponent(c.id)}`);
        selectedId = null;
        await loadContacts();
        uiCtx.showToast("已删除联系人", "success");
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
          footerHtml: `<button class="btn" id="pc-i-cancel">取消</button><button class="btn btn-primary" id="pc-i-save">保存</button>`,
          onMount: (box, close) => {
            box.querySelector("#pc-i-cancel").onclick = close;
            box.querySelector("#pc-i-save").onclick = async () => {
              const topic = box.querySelector("#pc-i-topic").value.trim();
              const summary = box.querySelector("#pc-i-summary").value.trim();
              if (!topic || !summary) return;
              const commitments = box
                .querySelector("#pc-i-commits")
                .value.split("\n")
                .map((s) => s.trim())
                .filter(Boolean);
              await uiCtx.api.post(`contacts/${encodeURIComponent(c.id)}/interactions`, {
                topic,
                summary,
                commitments,
                sync_to_record: box.querySelector("#pc-i-sync").checked,
              });
              close();
              await loadContacts();
              uiCtx.showToast("已保存 1v1 沟通记录", "success");
            };
          },
        });
      };

      detailEl.querySelectorAll(".pc-del-inter-btn").forEach((b) => {
        b.onclick = async () => {
          await uiCtx.api.del(`contacts/${encodeURIComponent(c.id)}/interactions/${encodeURIComponent(b.dataset.iid)}`);
          await loadContacts();
        };
      });

      detailEl.querySelectorAll(".pc-commit-task-btn").forEach((b) => {
        b.onclick = async () => {
          await uiCtx.api.post(`contacts/${encodeURIComponent(c.id)}/commitment-to-task`, {
            commitment: b.dataset.cm,
            priority: "P2",
          });
          uiCtx.showToast("已转为待办任务", "success");
          await uiCtx.refreshLookups?.();
        };
      });
    }

    function renderList() {
      container.querySelector("#pc-count-badge").textContent = `${contacts.length} 人`;
      if (!contacts.length) {
        listEl.innerHTML = `<div style="font-size:13px;color:var(--color-text-muted)">暂无匹配联系人</div>`;
        renderDetail();
        return;
      }
      if (!selectedId || !contacts.some((x) => x.id === selectedId)) {
        selectedId = contacts[0].id;
      }
      listEl.innerHTML = contacts
        .map(
          (c) => `
            <div class="pc-contact-item ${c.id === selectedId ? "active" : ""}" data-id="${esc(c.id)}">
              <div style="display:flex;justify-content:space-between;align-items:center">
                <b>${esc(c.name)}</b>
                ${c.is_overdue ? `<span class="badge" style="background:rgba(239,68,68,0.12);color:#dc2626">待跟进</span>` : `<span class="badge">${esc(REL_LABELS[c.relation] || c.relation)}</span>`}
              </div>
              <div style="font-size:12px;color:var(--color-text-muted);margin-top:4px">${esc(c.role || "")} · 互动 ${c.interaction_count} 次</div>
            </div>
          `
        )
        .join("");

      listEl.querySelectorAll(".pc-contact-item").forEach((el) => {
        el.onclick = () => {
          selectedId = el.dataset.id;
          renderList();
          renderDetail();
        };
      });
      renderDetail();
    }

    async function loadContacts() {
      const qs = new URLSearchParams();
      if (qEl.value.trim()) qs.set("q", qEl.value.trim());
      if (relEl.value) qs.set("relation", relEl.value);
      if (overdueEl.checked) qs.set("overdue_only", "true");
      const res = await uiCtx.api.get(`contacts?${qs.toString()}`);
      contacts = res?.items || [];
      renderList();
    }

    container.querySelector("#pc-add-btn").onclick = () => {
      uiCtx.openModal({
        title: "🤝 新建协作者档案",
        bodyHtml: `
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
            <div class="form-group"><label class="form-label">姓名 *</label><input id="pc-f-name" class="input" /></div>
            <div class="form-group"><label class="form-label">职位/团队</label><input id="pc-f-role" class="input" /></div>
          </div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
            <div class="form-group">
              <label class="form-label">关系定位</label>
              <select id="pc-f-rel" class="select">
                <option value="peer">平级同事</option>
                <option value="manager">上级</option>
                <option value="report">下属成员</option>
                <option value="client">客户/合作方</option>
                <option value="mentor">导师/顾问</option>
              </select>
            </div>
            <div class="form-group"><label class="form-label">跟进周期 (天)</label><input id="pc-f-days" type="number" class="input" value="14" /></div>
          </div>
          <div class="form-group"><label class="form-label">备忘</label><textarea id="pc-f-notes" class="textarea" rows="2"></textarea></div>
        `,
        footerHtml: `<button class="btn" id="pc-f-cancel">取消</button><button class="btn btn-primary" id="pc-f-save">创建</button>`,
        onMount: (box, close) => {
          box.querySelector("#pc-f-cancel").onclick = close;
          box.querySelector("#pc-f-save").onclick = async () => {
            const name = box.querySelector("#pc-f-name").value.trim();
            if (!name) return;
            const created = await uiCtx.api.post("contacts", {
              name,
              role: box.querySelector("#pc-f-role").value.trim(),
              relation: box.querySelector("#pc-f-rel").value,
              followup_days: Number(box.querySelector("#pc-f-days").value || 14),
              notes: box.querySelector("#pc-f-notes").value.trim(),
            });
            selectedId = created.id;
            close();
            await loadContacts();
          };
        },
      });
    };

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
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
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

  uiCtx.registerRoute("people-crm", { label: "1v1档案", icon: "🤝", render: renderPage });
  uiCtx.registerDashboardWidget({ id: "people-crm-widget", title: "🤝 协作者与 1v1 跟进", defaultHidden: true, render: renderWidget });
}
