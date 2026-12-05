import { api } from "../api.js";
import { setToken } from "../auth.js";
import { showToast } from "../components/toast.js";
import { loadActivePlugins } from "../plugin-loader.js";
import { refreshLookups } from "../state.js";

export async function renderLogin(container) {
  container.innerHTML = `
    <div class="login-wrap">
      <form class="login-card" id="login-form">
        <div style="text-align:center;margin-bottom:20px">
          <div style="font-size:36px">📓</div>
          <h2 style="margin:8px 0 4px">Worklog 个人工作记录</h2>
          <p style="margin:0;color:var(--color-text-secondary);font-size:13px">Local-first · Markdown-first</p>
        </div>
        <div class="form-group">
          <label class="form-label">管理员密码</label>
          <input id="login-password" type="password" class="input" placeholder="请输入密码" required autofocus />
        </div>
        <button type="submit" class="btn btn-primary btn-block" id="login-submit">登录系统</button>
      </form>
    </div>
  `;

  const form = container.querySelector("#login-form");
  form.onsubmit = async (e) => {
    e.preventDefault();
    const pwd = container.querySelector("#login-password").value;
    const btn = container.querySelector("#login-submit");
    btn.disabled = true;
    btn.textContent = "登录中…";
    try {
      const res = await api.post("/auth/login", { password: pwd }, { skipAuthRedirect: true });
      setToken(res.access_token);
      await refreshLookups();
      await loadActivePlugins();
      showToast("登录成功", "success");
      let nextHash = "#/dashboard";
      try {
        const saved = sessionStorage.getItem("worklog_post_login_hash");
        sessionStorage.removeItem("worklog_post_login_hash");
        if (saved && saved.startsWith("#/") && !saved.startsWith("#/login")) {
          nextHash = saved;
        }
      } catch (_) {}
      window.location.hash = nextHash;
    } catch (err) {
      showToast(err.message || "登录失败", "error");
      btn.disabled = false;
      btn.textContent = "登录系统";
    }
  };
}
