import { escapeHtml } from "./utils.js";
import { api } from "./api.js";
import { confirmDialog } from "./components/modal.js";
import { showToast } from "./components/toast.js";

const pendingKey = "worklog.pendingImport";
const pending = () => sessionStorage.getItem(pendingKey);
const describe = err => [err.code, err.message].filter(Boolean).join(" · ");

async function timed(send, ms) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), ms);
  try {
    return await send({ signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function readStatus(id) {
  const url = "/system/recovery/status" + (id ? "?tx_id=" + encodeURIComponent(id) : "");
  const state = await timed(opts => api.get(url, opts), 15000);
  if (typeof state?.recovery_locked !== "boolean" || !("active_tx" in state)
      || typeof state.gate?.maintenance_active !== "boolean") throw new Error("状态响应不完整");
  return state;
}

function panel(container, message, reload, locked) {
  container.innerHTML = `
    <section class="card" id="recovery-freeze-banner">
      <h2 class="page-title">导入与恢复状态</h2>
      <p role="status"></p>
      <button class="btn" id="btn-recovery-refresh">刷新状态</button>
      <button class="btn btn-danger" id="btn-recovery-unlock" hidden>核验人工恢复结果并解除冻结</button>
    </section>`;
  const status = container.querySelector('[role="status"]');
  const refresh = container.querySelector("#btn-recovery-refresh");
  const unlock = container.querySelector("#btn-recovery-unlock");
  status.textContent = message;
  refresh.onclick = () => { refresh.disabled = true; reload(); };
  unlock.hidden = !locked;
  unlock.disabled = !locked;
  unlock.onclick = async () => {
    if (unlock.disabled) return;
    unlock.disabled = refresh.disabled = true;
    try {
      const result = await timed(opts => api.post("/system/recovery/unlock", null, opts), 120000);
      if (result?.unlocked !== true || result.recovery_locked !== false) throw new Error("解锁结果未知");
      showToast("已通过核验并解除冻结", "success");
      reload();
    } catch (err) {
      status.textContent = message + "。未确认解锁，请刷新状态。" + describe(err);
      refresh.disabled = false;
    }
  };
}

// Do not start other settings requests until the recovery endpoint confirms admission.
export async function recoveryReady(container, reload, reason = "", rejected = false) {
  const id = pending();
  const marker = container.firstElementChild;
  const current = () => marker === container.firstElementChild && id === pending();
  let state;
  try {
    state = await readStatus(id);
  } catch (err) {
    if (current()) panel(container, reason + " 状态查询失败，结果未知，请勿重试。" + describe(err), reload, false);
    return false;
  }
  if (!current()) return false;
  const tx = state.transaction;
  const match = id && tx?.tx_id === id;
  const manual = match && tx.state === "FAILED_NEEDS_MANUAL_RECOVERY";
  if (rejected && tx === null) sessionStorage.removeItem(pendingKey);
  if (state.recovery_locked || manual) {
    const info = state.lock_info;
    if (info?.operation === "system.initialize") {
      const message = "初始化未完成，已冻结写入。保留现场和恢复点，禁止重复初始化或删锁。" +
        (info.snapshot_filename || "缺少恢复点，请人工检查。") +
        (info.snapshot_filename && !info.check_available ? " 缺少关联摘要，请人工核对。" : "");
      panel(container, message, reload, false);
      if (info.snapshot_filename && info.check_available) {
        const check = document.createElement("button");
        check.className = "btn";
        check.id = "init-check-backup";
        check.textContent = "隔离核查初始化恢复点";
        const banner = container.querySelector("#recovery-freeze-banner");
        banner.append(check);
        check.onclick = async () => {
          check.disabled = true;
          const status = banner.querySelector("[role=status]");
          status.textContent = message + " 正在核查…";
          try {
            const report = await api.get("/system/recovery/initialization-check");
            if (!report?.verified || !report.isolated) throw new Error("未确认演练通过");
            status.textContent = message + " 恢复点隔离演练通过。仍需人工恢复，写入继续冻结。";
          } catch (err) {
            status.textContent = message + " 核查未通过。" + describe(err);
          } finally {
            check.disabled = false;
          }
        };
      }
      return false;
    }
    panel(container, [reason, "写入已冻结，需要人工恢复。", id, info?.reason, info?.snapshot_filename]
      .filter(Boolean).join(" "), reload, state.recovery_locked);
    return false;
  }
  if (state.active_tx !== null || state.gate.maintenance_active) {
    panel(container, reason + " 维护或事务执行中，请稍后刷新。" + (state.active_tx?.state || ""), reload, false);
    return false;
  }
  if (id) {
    if (match && tx.state === "COMMITTED") {
      showToast("已核实事务提交成功 " + id, "success");
    } else if (match && tx.state === "ROLLED_BACK") {
      showToast("事务未提交，已回滚 " + id + " " + escapeHtml(reason), "error");
    } else if (rejected && tx === null) {
      showToast("请求被拒绝。" + escapeHtml(reason), "error");
    } else {
      panel(container, reason + " 事务结果未知，请勿重复提交。请刷新核验 " + id, reload, false);
      return false;
    }
    sessionStorage.removeItem(pendingKey);
  }
  return true;
}

export function bindImports(container, reload) {
  const input = container.querySelector("#set-zip-import");
  const modeSelect = container.querySelector("#set-zip-import-mode");
  const status = container.querySelector("#set-zip-import-status");
  const archives = [...container.querySelectorAll("[data-restore-archive]")];
  let busy = false;
  const guard = value => {
    busy = value;
    for (const control of [input, modeSelect, ...archives]) control.disabled = value;
  };
  modeSelect.value = "merge";
  async function submit(file, archive) {
    if (busy || pending() || !input.isConnected) return;
    const replace = modeSelect.value === "replace";
    const mode = replace ? "replace" : "merge";
    guard(true);
    modeSelect.value = "merge";
    input.value = "";
    status.textContent = "等待确认，请求尚未发送。";
    try {
      const confirmed = await confirmDialog({
        title: replace ? "全量替换确认" : "合并恢复确认",
        message: (archive || file.name) + (replace
          ? " 将移除包外的现有文件。系统会先创建加密快照。"
          : " 将合并到现有工作区，保留包外文件。系统会先创建加密快照。"),
        confirmText: replace ? "确认全量替换" : "确认合并",
        dangerLevel: "high", requireWord: "RESTORE",
      });
      if (!confirmed || !input.isConnected || pending()) {
        status.textContent = "已取消，请求未发送。";
        return;
      }
      const id = "tx-" + Array.from(crypto.getRandomValues(new Uint8Array(16)),
        n => n.toString(16).padStart(2, "0")).join("");
      const query = "?" + new URLSearchParams({ tx_id: id, mode, confirm_replace: String(replace) });
      const data = new FormData();
      if (file) data.append("file", file);
      sessionStorage.setItem(pendingKey, id);
      status.textContent = "正在执行事务 " + id;
      let reason = "", rejected = false;
      try {
        const result = await timed(opts => archive
          ? api.post("/backup/archives/" + encodeURIComponent(archive) + "/restore" + query, null, opts)
          : api.upload("/backup/import" + query, data, opts), 120000);
        if (result?.tx_id !== id || result.status !== "COMMITTED") reason = "响应未确认提交。";
      } catch (err) {
        rejected = [400, 403, 404, 409, 413, 422, 503].includes(err.status) && Boolean(err.code);
        const hint = err.name === "AbortError" ? "请求超时" : !err.status ? "网络中断"
          : err.status === 409 && err.code === "E-4007" ? "维护繁忙"
          : err.status === 503 ? "服务暂不可用，正在核验冻结状态" : "请求异常";
        reason = hint + " " + describe(err);
      }
      if (!input.isConnected || pending() !== id) return;
      status.textContent = reason + " 正在核验事务结果…";
      if (await recoveryReady(container, reload, reason, rejected)) reload();
    } catch (err) {
      status.textContent = "请核对导入状态。" + describe(err);
    } finally {
      if (input.isConnected && !pending()) guard(false);
    }
  }
  input.onchange = () => input.files?.[0] && submit(input.files[0], null);
  for (const btn of archives) btn.onclick = () => submit(null, btn.dataset.restoreArchive);
  container.querySelector("#btn-recovery-refresh").onclick = () => { if (!busy) reload(); };
}
