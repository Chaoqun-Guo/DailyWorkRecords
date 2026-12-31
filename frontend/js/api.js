import { clearToken, getToken } from "./auth.js";

async function request(method, path, body = null, opts = {}) {
  const headers = new Headers(opts.headers || {});
  const token = getToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  let fetchBody = body;
  if (body && !(body instanceof FormData) && typeof body === "object") {
    headers.set("Content-Type", "application/json");
    fetchBody = JSON.stringify(body);
  }

  const resp = await fetch(`/api/v1${path}`, {
    method,
    headers,
    body: fetchBody,
    signal: opts.signal,
  });

  if (resp.status === 401 && !opts.skipAuthRedirect) {
    clearToken();
    if (window.location.hash !== "#/login") {
      window.location.hash = "#/login";
    }
  }

  if (opts.rawBlob) {
    if (!resp.ok) {
      throw new Error(`下载失败 (${resp.status})`);
    }
    const cd = resp.headers.get("Content-Disposition") || "";
    const blob = await resp.blob();
    return { blob, contentDisposition: cd };
  }

  const data = await resp.json().catch(() => ({}));
  if (!resp.ok || (data.code !== undefined && data.code !== 0)) {
    const fields = resp.status === 422 && Array.isArray(data.fields) ? data.fields.join("、") : "";
    const message = data.message || `请求失败 (${resp.status})`;
    if (resp.status === 409 && data.code === "E-CROSS-PROJECT" && body && !body.confirm_cross_project) {
      if (window.confirm(message + " 确认本次操作涉及的跨项目关联？")) {
        return request(method, path, { ...body, confirm_cross_project: true }, opts);
      }
      throw new Error("已取消跨项目关联，本次修改未保存");
    }
    const err = new Error(fields ? `${message}（${fields}）` : message);
    err.code = data.code;
    err.detail = data.detail;
    err.status = resp.status;
    throw err;
  }
  return data.data;
}

export async function getSyncOverview() {
  const opts = { signal: AbortSignal.timeout?.(10000) };
  let data;
  try {
    data = await api.get("/sync/overview", opts);
  } catch (err) {
    // A cached client may still be paired with a pre-overview backend.
    if (err.status !== 404) throw err;
    data = await api.get("/sync/status", opts);
  }
  if (typeof data?.sync_enabled !== "boolean" || typeof data.status !== "string") {
    throw new Error("同步状态响应不完整");
  }
  return data;
}

export const api = {
  get: (path, opts) => request("GET", path, null, opts),
  post: (path, body, opts) => request("POST", path, body, opts),
  put: (path, body) => request("PUT", path, body),
  patch: (path, body) => request("PATCH", path, body),
  del: (path) => request("DELETE", path),
  upload: (path, formData, opts) => request("POST", path, formData, opts),
  download: (path, method = "GET") => request(method, path, null, { rawBlob: true }),
};
