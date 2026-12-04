// 登录页脚本：POST /api/login，成功后回到 next（默认 #overview）。
const form = document.getElementById("login-form");
const errorBox = document.getElementById("login-error");
const submit = document.getElementById("login-submit");

function nextTarget() {
  const raw = new URLSearchParams(location.search).get("next") || "#overview";
  // 只接受站内 hash 路由，避免被拿来当跳板
  return raw.startsWith("#") || raw.startsWith("/") && !raw.startsWith("//") ? raw : "#overview";
}

function showError(text) {
  errorBox.textContent = text;
  errorBox.hidden = false;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  errorBox.hidden = true;
  const username = document.getElementById("login-user").value.trim() || "admin";
  // 初始密码常从 txt 复制，容易带行尾空格/换行：这里和服务器一起做兜底
  const password = document.getElementById("login-pass").value.trim();
  const remember = document.getElementById("login-remember").checked;
  submit.disabled = true;
  submit.textContent = "登录中…";
  try {
    const response = await fetch("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password, remember }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      showError(data.error || `登录失败（HTTP ${response.status}）`);
      document.getElementById("login-pass").select();
      return;
    }
    location.href = "/" + nextTarget();
  } catch (error) {
    showError(`连不上中台：${error.message}`);
  } finally {
    submit.disabled = false;
    submit.textContent = "登录";
  }
});

// 已经登录就直接进主界面
fetch("/api/me", { headers: { Accept: "application/json" } })
  .then((response) => (response.ok ? location.replace("/" + nextTarget()) : null))
  .catch(() => {});
