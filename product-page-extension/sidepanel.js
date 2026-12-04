"use strict";

// 侧栏：连接状态、执行设置、手动动作与执行日志。
const send = (type, payload) =>
  chrome.runtime.sendMessage({type, payload}).then((response) => {
    if (!response?.ok) throw new Error(response?.error || "执行端未响应");
    return response;
  });

const elements = {
  server: document.getElementById("server"),
  shop: document.getElementById("shop"),
  autoRun: document.getElementById("auto-run"),
  autoSubmit: document.getElementById("auto-submit"),
  statusText: document.getElementById("status-text"),
  statusDot: document.getElementById("status-dot"),
  identity: document.getElementById("identity"),
  log: document.getElementById("log"),
};

function setStatus(kind, text) {
  elements.statusDot.className = `dot ${kind}`;
  elements.statusText.textContent = text;
}

function renderLog(entries) {
  elements.log.innerHTML = (entries || []).slice(0, 40).map((entry) => `
    <li class="${String(entry.kind || "").replace(/[^a-z_]/g, "")}">
      <time>${new Date(entry.at).toLocaleTimeString("zh-CN")}</time>
      ${String(entry.message || "").replace(/[<>&]/g, (character) => ({"<": "&lt;", ">": "&gt;", "&": "&amp;"}[character]))}
    </li>`).join("") || '<li class="hint">暂无日志</li>';
}

async function refresh() {
  const state = await send("state");
  const settings = state.settings || {};
  elements.server.value = settings.serverUrl || "";
  elements.shop.value = settings.shopId || "";
  elements.autoRun.checked = Boolean(settings.autoRun);
  elements.autoSubmit.checked = Boolean(settings.autoSubmit);
  const connection = state.connection || {};
  if (connection.ok) {
    setStatus(state.running ? "busy" : "ok", state.running ? "正在执行任务…" : "已连接本机中台");
  } else {
    setStatus("off", connection.error ? `未连接：${connection.error}` : "未连接本机中台");
  }
  renderLog(state.log);
}

async function act(button, task) {
  button.disabled = true;
  try {
    await task();
  } catch (error) {
    setStatus("off", String(error.message || error));
  } finally {
    button.disabled = false;
    refresh().catch(() => {});
  }
}

document.getElementById("save").addEventListener("click", (event) => act(event.currentTarget, async () => {
  await send("save-settings", {
    serverUrl: elements.server.value.trim(),
    shopId: elements.shop.value.trim(),
    autoRun: elements.autoRun.checked,
    autoSubmit: elements.autoSubmit.checked,
  });
  setStatus("ok", "设置已保存");
}));

document.getElementById("ping").addEventListener("click", (event) => act(event.currentTarget, async () => {
  await send("heartbeat");
  setStatus("ok", "连接正常");
}));

document.getElementById("poll").addEventListener("click", (event) => act(event.currentTarget, async () => {
  setStatus("busy", "正在领取任务…");
  const result = await send("poll");
  setStatus(result.item ? "busy" : "ok", result.item ? "任务已执行，结果已回传" : "队列为空");
}));

document.getElementById("collect").addEventListener("click", (event) => act(event.currentTarget, async () => {
  const result = await send("collect");
  setStatus("ok", `已回传商品 ${result.product_id}：主图 ${result.main_count} 张 / 详情图 ${result.detail_count} 张`);
}));

document.getElementById("identify").addEventListener("click", (event) => act(event.currentTarget, async () => {
  const identity = await send("identify-shop");
  elements.identity.textContent = `当前登录店铺：${identity.shopName || "（未命名）"} · 平台店铺 ID ${identity.shopId}`;
}));

refresh().catch((error) => setStatus("off", String(error.message || error)));
setInterval(() => refresh().catch(() => {}), 5000);
