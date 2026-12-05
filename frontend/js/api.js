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
    const err = new Error(data.message || `请求失败 (${resp.status})`);
    err.code = data.code;
    err.detail = data.detail;
    err.status = resp.status;
    throw err;
  }
  return data.data;
}

export const api = {
  get: (path) => request("GET", path),
  post: (path, body, opts) => request("POST", path, body, opts),
  put: (path, body) => request("PUT", path, body),
  patch: (path, body) => request("PATCH", path, body),
  del: (path) => request("DELETE", path),
  upload: (path, formData) => request("POST", path, formData),
  download: (path, method = "GET") => request(method, path, null, { rawBlob: true }),
};
