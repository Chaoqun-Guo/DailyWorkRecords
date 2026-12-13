export function register(uiCtx) {
  const esc = (v) => uiCtx.escapeHtml(v ?? "");
  const VERIFIER_TEXT = "WORKLOG_PRIVATE_VAULT_OK_V1";

  function bytesToB64(bytes) {
    let bin = "";
    const arr = new Uint8Array(bytes);
    for (let i = 0; i < arr.length; i += 1) bin += String.fromCharCode(arr[i]);
    return btoa(bin);
  }

  function b64ToBytes(b64) {
    const bin = atob(b64);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i);
    return out;
  }

  async function deriveAesKey(password, saltBytes, iterations = 200000) {
    const enc = new TextEncoder();
    const baseKey = await window.crypto.subtle.importKey("raw", enc.encode(password), { name: "PBKDF2" }, false, ["deriveKey"]);
    return window.crypto.subtle.deriveKey(
      { name: "PBKDF2", salt: saltBytes, iterations, hash: "SHA-256" },
      baseKey,
      { name: "AES-GCM", length: 256 },
      false,
      ["encrypt", "decrypt"]
    );
  }

  async function encryptJson(aesKey, obj) {
    const iv = window.crypto.getRandomValues(new Uint8Array(12));
    const plain = new TextEncoder().encode(JSON.stringify(obj));
    const cipherBuf = await window.crypto.subtle.encrypt({ name: "AES-GCM", iv }, aesKey, plain);
    return { iv_b64: bytesToB64(iv), ciphertext_b64: bytesToB64(cipherBuf) };
  }

  async function decryptJson(aesKey, ivB64, cipherB64) {
    const iv = b64ToBytes(ivB64);
    const data = b64ToBytes(cipherB64);
    const plainBuf = await window.crypto.subtle.decrypt({ name: "AES-GCM", iv }, aesKey, data);
    return JSON.parse(new TextDecoder().decode(plainBuf));
  }

  async function renderPage(container) {
    let statusData = null;
    let unlockedKey = null;
    let unlockedNotes = [];
    let activeNoteId = null;
    let idleTimer = null;
    let filterQ = "";
    let filterCat = "";
    const selectedNoteIds = new Set();

    function resetIdleLock() {
      if (idleTimer) clearTimeout(idleTimer);
      const mins = Number(statusData?.auto_lock_minutes || 0);
      if (unlockedKey && mins > 0) {
        idleTimer = setTimeout(() => {
          unlockedKey = null;
          unlockedNotes = [];
          selectedNoteIds.clear();
          renderCurrentView();
        }, mins * 60 * 1000);
      }
    }

    function hasCrypto() {
      return Boolean(window.crypto && window.crypto.subtle);
    }

    async function renderCurrentView() {
      if (!hasCrypto()) {
        container.innerHTML = `
          <div class="page-header"><h1 class="page-title">🔒 私密加密保险箱</h1></div>
          <div class="card pv-lock-card">
            <div style="color:var(--color-danger);font-size:14px">当前浏览器上下文不支持 Web Crypto API（需通过 localhost 或 HTTPS 访问以启用 AES-GCM 客户端端到端加密）。</div>
          </div>
        `;
        return;
      }

      if (!statusData) {
        try {
          statusData = await uiCtx.api.get("vault/status");
        } catch (err) {
          container.innerHTML = `<div class="card pv-lock-card" style="color:var(--color-danger)">加载保险箱状态失败：${esc(err.message || "未知错误")}</div>`;
          return;
        }
      }

      if (!statusData.initialized) {
        container.innerHTML = `
          <div class="page-header">
            <div>
              <h1 class="page-title">🔒 私密加密保险箱 (E2EE)</h1>
              <div style="font-size:12px;color:var(--color-text-muted)">主密码仅在浏览器端派生密钥 · 明文不离开浏览器 · 不进全文搜索与 RAG 索引</div>
            </div>
          </div>
          <div class="card pv-lock-card">
            <h3 class="card-title">初始化私密保险箱主密码</h3>
            <div class="form-group">
              <label class="form-label">设置主密码（至少 6 位，请妥善牢记，忘记无法找回）</label>
              <input id="pv-init-pw1" type="password" class="input" placeholder="输入主密码…" />
            </div>
            <div class="form-group">
              <label class="form-label">确认主密码</label>
              <input id="pv-init-pw2" type="password" class="input" placeholder="再次输入主密码…" />
            </div>
            <button type="button" class="btn btn-primary" id="pv-init-btn" style="width:100%">🔐 初始化并解锁保险箱</button>
          </div>
        `;
        container.querySelector("#pv-init-btn").onclick = async () => {
          const p1 = container.querySelector("#pv-init-pw1").value;
          const p2 = container.querySelector("#pv-init-pw2").value;
          if (p1.length < 6) {
            uiCtx.showToast("主密码长度至少 6 位", "error");
            return;
          }
          if (p1 !== p2) {
            uiCtx.showToast("两次输入的主密码不一致", "error");
            return;
          }
          const btn = container.querySelector("#pv-init-btn");
          btn.disabled = true;
          try {
            const salt = window.crypto.getRandomValues(new Uint8Array(16));
            const key = await deriveAesKey(p1, salt, 200000);
            const verifier = await encryptJson(key, { check: VERIFIER_TEXT });
            await uiCtx.api.post("vault/init", {
              kdf: { alg: "PBKDF2-SHA256", iterations: 200000, salt_b64: bytesToB64(salt) },
              verifier,
            });
            unlockedKey = key;
            statusData = await uiCtx.api.get("vault/status");
            unlockedNotes = [];
            uiCtx.showToast("私密保险箱已初始化并解锁", "success");
            resetIdleLock();
            await renderCurrentView();
          } catch (err) {
            uiCtx.showToast(err.message || "初始化失败", "error");
            btn.disabled = false;
          }
        };
        return;
      }

      if (!unlockedKey) {
        container.innerHTML = `
          <div class="page-header">
            <div>
              <h1 class="page-title">🔒 私密加密保险箱 (已锁定)</h1>
              <div style="font-size:12px;color:var(--color-text-muted)">当前保管 ${statusData.note_count} 条端到端密文条目 · 解密仅在本地浏览器内存进行</div>
            </div>
          </div>
          <div class="card pv-lock-card">
            <h3 class="card-title">输入主密码解锁</h3>
            <div class="form-group">
              <label class="form-label">主密码</label>
              <input id="pv-unlock-pw" type="password" class="input" placeholder="请输入保险箱主密码…" />
            </div>
            <button type="button" class="btn btn-primary" id="pv-unlock-btn" style="width:100%">🔓 客户端解密进入</button>
          </div>
        `;
        const doUnlock = async () => {
          const pw = container.querySelector("#pv-unlock-pw").value;
          if (!pw) {
            uiCtx.showToast("请输入主密码", "warning");
            return;
          }
          const btn = container.querySelector("#pv-unlock-btn");
          btn.disabled = true;
          try {
            const kdf = statusData.kdf;
            const key = await deriveAesKey(pw, b64ToBytes(kdf.salt_b64), kdf.iterations || 200000);
            try {
              const verified = await decryptJson(key, statusData.verifier.iv_b64, statusData.verifier.ciphertext_b64);
              if (verified?.check !== VERIFIER_TEXT) throw new Error("BAD_MASTER_PW");
            } catch (_) {
              uiCtx.showToast("主密码错误，无法解密", "error");
              btn.disabled = false;
              return;
            }
            const res = await uiCtx.api.get("vault/notes");
            const decList = [];
            for (const row of res?.items || []) {
              const plain = await decryptJson(key, row.iv_b64, row.ciphertext_b64);
              decList.push({ id: row.id, created_at: row.created_at, updated_at: row.updated_at, ...plain });
            }
            unlockedKey = key;
            unlockedNotes = decList;
            activeNoteId = decList[0]?.id || null;
            resetIdleLock();
            await renderCurrentView();
          } catch (err) {
            uiCtx.showToast(err.message || "加载密文列表失败", "error");
            btn.disabled = false;
          }
        };
        container.querySelector("#pv-unlock-btn").onclick = doUnlock;
        container.querySelector("#pv-unlock-pw").onkeydown = (e) => {
          if (e.key === "Enter") doUnlock();
        };
        return;
      }

      const categories = Array.from(new Set(unlockedNotes.map((n) => n.category || "私密备忘").filter(Boolean)));
      const qNorm = filterQ.trim().toLowerCase();
      const filteredNotes = unlockedNotes.filter((n) => {
        if (filterCat && (n.category || "私密备忘") !== filterCat) return false;
        if (qNorm) {
          const hay = `${n.title || ""}\n${n.category || ""}\n${n.content || ""}`.toLowerCase();
          if (!hay.includes(qNorm)) return false;
        }
        return true;
      });
      const activeNote = unlockedNotes.find((n) => n.id === activeNoteId) || null;

      container.innerHTML = `
        <div class="page-header">
          <div>
            <h1 class="page-title">🔓 私密加密保险箱 (已解锁)</h1>
            <div style="font-size:12px;color:var(--color-text-muted)">客户端 AES-GCM-256 加密 · 密文存储于插件隔离区 · 本地内存过滤检索</div>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button type="button" class="btn btn-primary btn-sm" id="pv-new-btn">+ 新建私密笔记</button>
            <button type="button" class="btn btn-sm" id="pv-rekey-btn">🔑 更换主密码</button>
            <button type="button" class="btn btn-sm" id="pv-lock-btn">🔒 立即锁定</button>
          </div>
        </div>

        <div class="pv-layout">
          <div class="card">
            <h3 class="card-title">密文条目 (${filteredNotes.length}/${unlockedNotes.length})</h3>
            <div class="pv-filter-bar">
              <input id="pv-search-q" type="search" class="input" placeholder="客户端本地搜索标题/正文…" value="${esc(filterQ)}" />
              <select id="pv-cat-filter" class="select select-sm">
                <option value="">全部分类</option>
                ${categories.map((c) => `<option value="${esc(c)}" ${filterCat === c ? "selected" : ""}>${esc(c)}</option>`).join("")}
              </select>
            </div>
            <div class="pv-batch-bar">
              <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
                <input type="checkbox" id="pv-sel-all" /> 全选 (<span id="pv-sel-count">${selectedNoteIds.size}</span>)
              </label>
              <button type="button" class="btn btn-sm btn-danger" id="pv-batch-del" ${selectedNoteIds.size === 0 ? "disabled" : ""}>🗑️ 批量删除</button>
            </div>
            <div id="pv-note-list">
              ${
                filteredNotes.length
                  ? filteredNotes
                      .map(
                        (n) => `
                          <div class="pv-note-item ${n.id === activeNoteId ? "active" : ""}" data-id="${esc(n.id)}">
                            <div class="pv-note-row">
                              <input type="checkbox" class="pv-note-cb" data-id="${esc(n.id)}" ${selectedNoteIds.has(n.id) ? "checked" : ""} aria-label="选择 ${esc(n.title || "无标题")}" />
                              <div style="min-width:0;flex:1">
                                <div style="font-weight:600;font-size:13px;word-break:break-word">${esc(n.title || "无标题")}</div>
                                <div style="font-size:11px;color:var(--color-text-muted)">${esc(n.category || "私密备忘")} · ${esc(n.updated_at || "")}</div>
                              </div>
                            </div>
                          </div>
                        `
                      )
                      .join("")
                  : `<div style="font-size:13px;color:var(--color-text-muted)">${unlockedNotes.length ? "无匹配密文条目" : "暂无条目，点击上方「+ 新建私密笔记」"}</div>`
              }
            </div>
          </div>

          <div class="card">
            <h3 class="card-title">
              <span>${activeNote ? "编辑密文笔记" : "新建密文笔记"}</span>
              ${activeNote ? `<button type="button" class="btn btn-sm btn-danger" id="pv-del-btn">删除</button>` : ""}
            </h3>
            <div class="form-group">
              <label class="form-label">标题 *</label>
              <input id="pv-ed-title" class="input" value="${esc(activeNote?.title || "")}" placeholder="私密标题（仅密文存储）" />
            </div>
            <div class="form-group">
              <label class="form-label">分类标签</label>
              <input id="pv-ed-cat" class="input" value="${esc(activeNote?.category || "私密备忘")}" />
            </div>
            <div class="form-group">
              <label class="form-label">加密正文 *</label>
              <textarea id="pv-ed-content" class="textarea" rows="10" placeholder="记录敏感凭据、财务信息或私密日记…">${esc(activeNote?.content || "")}</textarea>
            </div>
            <div style="display:flex;justify-content:flex-end">
              <button type="button" class="btn btn-primary" id="pv-save-btn">🔐 加密并保存</button>
            </div>
          </div>
        </div>
      `;

      const searchEl = container.querySelector("#pv-search-q");
      searchEl.oninput = () => {
        const pos = searchEl.selectionStart || searchEl.value.length;
        filterQ = searchEl.value;
        renderCurrentView().then(() => {
          const nxt = container.querySelector("#pv-search-q");
          if (nxt) {
            nxt.focus();
            nxt.setSelectionRange?.(pos, pos);
          }
        });
      };
      container.querySelector("#pv-cat-filter").onchange = (e) => {
        filterCat = e.target.value;
        renderCurrentView();
      };

      const selAllEl = container.querySelector("#pv-sel-all");
      const visibleIds = filteredNotes.map((n) => n.id);
      const checkedVis = visibleIds.filter((id) => selectedNoteIds.has(id)).length;
      selAllEl.checked = visibleIds.length > 0 && checkedVis === visibleIds.length;
      selAllEl.indeterminate = checkedVis > 0 && checkedVis < visibleIds.length;
      selAllEl.onchange = () => {
        filteredNotes.forEach((n) => {
          if (selAllEl.checked) selectedNoteIds.add(n.id);
          else selectedNoteIds.delete(n.id);
        });
        renderCurrentView();
      };

      container.querySelectorAll(".pv-note-cb").forEach((cb) => {
        cb.onclick = (e) => e.stopPropagation();
        cb.onchange = () => {
          if (cb.checked) selectedNoteIds.add(cb.dataset.id);
          else selectedNoteIds.delete(cb.dataset.id);
          renderCurrentView();
        };
      });

      container.querySelector("#pv-batch-del").onclick = async () => {
        const ids = Array.from(selectedNoteIds);
        if (!ids.length) return;
        const ok = await uiCtx.confirmDialog({
          title: "批量删除加密笔记",
          message: `确认永久删除选中的 ${ids.length} 条密文笔记？此操作不可撤销。`,
          confirmText: `确认删除 (${ids.length})`,
          dangerLevel: "medium",
        });
        if (!ok) return;
        try {
          await uiCtx.api.post("vault/notes/batch", { ids, action: "delete" });
          unlockedNotes = unlockedNotes.filter((n) => !selectedNoteIds.has(n.id));
          if (activeNoteId && selectedNoteIds.has(activeNoteId)) {
            activeNoteId = unlockedNotes[0]?.id || null;
          }
          selectedNoteIds.clear();
          statusData.note_count = unlockedNotes.length;
          uiCtx.showToast("已批量删除选中密文", "success");
          renderCurrentView();
        } catch (err) {
          uiCtx.showToast(err.message || "批量删除失败", "error");
        }
      };

      container.querySelector("#pv-lock-btn").onclick = () => {
        unlockedKey = null;
        unlockedNotes = [];
        activeNoteId = null;
        selectedNoteIds.clear();
        renderCurrentView();
      };

      container.querySelector("#pv-new-btn").onclick = () => {
        activeNoteId = null;
        renderCurrentView();
      };

      container.querySelectorAll(".pv-note-item").forEach((el) => {
        el.onclick = () => {
          activeNoteId = el.dataset.id;
          resetIdleLock();
          renderCurrentView();
        };
      });

      container.querySelector("#pv-save-btn").onclick = async () => {
        const title = container.querySelector("#pv-ed-title").value.trim();
        const category = container.querySelector("#pv-ed-cat").value.trim() || "私密备忘";
        const content = container.querySelector("#pv-ed-content").value;
        if (!title || !content.trim()) {
          uiCtx.showToast("标题与正文不能为空", "error");
          return;
        }
        const btn = container.querySelector("#pv-save-btn");
        btn.disabled = true;
        try {
          const payload = await encryptJson(unlockedKey, { title, category, content });
          if (activeNote) {
            const updated = await uiCtx.api.put(`vault/notes/${encodeURIComponent(activeNote.id)}`, payload);
            Object.assign(activeNote, { title, category, content, updated_at: updated.updated_at });
          } else {
            const created = await uiCtx.api.post("vault/notes", payload);
            const item = { id: created.id, created_at: created.created_at, updated_at: created.updated_at, title, category, content };
            unlockedNotes.unshift(item);
            activeNoteId = item.id;
          }
          statusData.note_count = unlockedNotes.length;
          resetIdleLock();
          uiCtx.showToast("已端到端加密保存", "success");
          renderCurrentView();
        } catch (err) {
          uiCtx.showToast(err.message || "加密保存失败", "error");
          btn.disabled = false;
        }
      };

      const delBtn = container.querySelector("#pv-del-btn");
      if (delBtn && activeNote) {
        delBtn.onclick = async () => {
          const ok = await uiCtx.confirmDialog({
            title: "删除私密笔记",
            message: `确认永久删除密文笔记「${activeNote.title || "无标题"}」？此操作不可撤销。`,
            confirmText: "确认删除",
            dangerLevel: "medium",
          });
          if (!ok) return;
          try {
            await uiCtx.api.del(`vault/notes/${encodeURIComponent(activeNote.id)}`);
            selectedNoteIds.delete(activeNote.id);
            unlockedNotes = unlockedNotes.filter((n) => n.id !== activeNote.id);
            activeNoteId = unlockedNotes[0]?.id || null;
            statusData.note_count = unlockedNotes.length;
            uiCtx.showToast("已删除私密笔记", "success");
            renderCurrentView();
          } catch (err) {
            uiCtx.showToast(err.message || "删除失败", "error");
          }
        };
      }

      container.querySelector("#pv-rekey-btn").onclick = () => {
        uiCtx.openModal({
          title: "🔑 更换主密码（全量客户端重加密）",
          bodyHtml: `
            <div class="form-group"><label class="form-label">新主密码（至少 6 位）</label><input id="pv-rk-1" type="password" class="input" /></div>
            <div class="form-group"><label class="form-label">确认新主密码</label><input id="pv-rk-2" type="password" class="input" /></div>
          `,
          footerHtml: `<button type="button" class="btn" id="pv-rk-cancel">取消</button><button type="button" class="btn btn-primary" id="pv-rk-ok">执行换密</button>`,
          onMount: (box, close) => {
            box.querySelector("#pv-rk-cancel").onclick = close;
            const okBtn = box.querySelector("#pv-rk-ok");
            okBtn.onclick = async () => {
              const p1 = box.querySelector("#pv-rk-1").value;
              const p2 = box.querySelector("#pv-rk-2").value;
              if (p1.length < 6 || p1 !== p2) {
                uiCtx.showToast("新密码至少 6 位且两次需一致", "error");
                return;
              }
              okBtn.disabled = true;
              try {
                const newSalt = window.crypto.getRandomValues(new Uint8Array(16));
                const newKey = await deriveAesKey(p1, newSalt, 200000);
                const newVerifier = await encryptJson(newKey, { check: VERIFIER_TEXT });
                const reEncrypted = [];
                for (const n of unlockedNotes) {
                  const enc = await encryptJson(newKey, { title: n.title, category: n.category, content: n.content });
                  reEncrypted.push({ id: n.id, ...enc });
                }
                await uiCtx.api.post("vault/rekey", {
                  kdf: { alg: "PBKDF2-SHA256", iterations: 200000, salt_b64: bytesToB64(newSalt) },
                  verifier: newVerifier,
                  notes: reEncrypted,
                });
                unlockedKey = newKey;
                statusData = await uiCtx.api.get("vault/status");
                close();
                uiCtx.showToast("全部密文已重加密完成", "success");
              } catch (err) {
                uiCtx.showToast(err.message || "换密失败", "error");
                okBtn.disabled = false;
              }
            };
          },
        });
      };
    }

    await renderCurrentView();
  }

  async function renderWidget(bodyEl) {
    try {
      const s = await uiCtx.api.get("vault/status");
      bodyEl.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <span class="badge">${s.initialized ? `🔒 已加密 (${s.note_count}条密文)` : "未初始化"}</span>
          <a href="#/private-vault" class="btn btn-sm btn-primary">解锁查看</a>
        </div>
      `;
    } catch (err) {
      bodyEl.innerHTML = `<div style="font-size:12px;color:var(--color-danger)">${esc(err.message)}</div>`;
    }
  }

  uiCtx.registerRoute("private-vault", { label: "加密保险箱", icon: "🔒", render: renderPage });
  uiCtx.registerDashboardWidget({ id: "private-vault-widget", title: "🔒 私密加密保险箱", defaultHidden: true, render: renderWidget });
}
