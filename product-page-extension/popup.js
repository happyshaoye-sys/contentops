"use strict";

// 工具栏弹窗：三个高频动作，其余操作在侧栏面板。
const status = document.getElementById("status");
const hint = document.getElementById("hint");

const send = (type, payload) =>
  chrome.runtime.sendMessage({type, payload}).then((response) => {
    if (!response?.ok) throw new Error(response?.error || "执行端未响应");
    return response;
  });

async function describeTab() {
  const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
  let url = null;
  try { url = new URL(tab?.url || ""); } catch { url = null; }
  const isProduct = url && ["https://item.taobao.com", "https://detail.tmall.com"].includes(url.origin)
    && url.pathname === "/item.htm";
  const id = isProduct ? (url.searchParams.getAll("id")[0] || "") : "";
  return {tab, isProduct, id};
}

async function boot() {
  document.getElementById("hint").textContent = `版本 ${chrome.runtime.getManifest().version}`;
  try {
    const state = await send("state");
    const connection = state.connection || {};
    status.textContent = connection.ok ? "已连接本机中台" : "未连接本机中台";
    const {isProduct, id, tab} = await describeTab();
    if (isProduct && id) {
      status.textContent += ` · 当前商品 ${id}`;
    } else {
      status.textContent += " · 当前不是商品详情页";
    }
    document.getElementById("collect").disabled = !(isProduct && id);
    document.getElementById("panel").addEventListener("click", async () => {
      try {
        if (Number.isInteger(tab?.windowId)) await chrome.sidePanel.open({windowId: tab.windowId});
        else hint.textContent = "请从浏览器侧边栏菜单打开执行端面板。";
        window.close();
      } catch {
        hint.textContent = "侧栏暂时无法打开，请从浏览器侧边栏菜单打开。";
      }
    });
  } catch (error) {
    status.textContent = `未连接：${error.message}`;
  }
}

document.getElementById("collect").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const result = await send("collect");
    status.textContent = `已回传商品 ${result.product_id}：主图 ${result.main_count} 张 / 详情图 ${result.detail_count} 张`;
  } catch (error) {
    status.textContent = `采集失败：${error.message}`;
  } finally {
    button.disabled = false;
  }
});

document.getElementById("poll").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  status.textContent = "正在领取任务…";
  try {
    const result = await send("poll");
    status.textContent = result.item ? "任务已执行，结果已回传中台" : "队列为空";
  } catch (error) {
    status.textContent = `执行失败：${error.message}`;
  } finally {
    button.disabled = false;
  }
});

document.getElementById("open").addEventListener("click", async () => {
  const state = await send("state");
  chrome.tabs.create({url: state.settings?.serverUrl || "http://127.0.0.1:18765/"});
  window.close();
});

boot();
