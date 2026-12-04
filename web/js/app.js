// 应用外壳：路由、导航、全局店铺筛选、调度状态与新建任务入口。
import { api, ws } from "./api.js";
import { esc, fmt, modal, toast, drawer } from "./ui.js";
import * as overview from "./views/overview.js";
import * as tasks from "./views/tasks.js";
import * as materials from "./views/materials.js";
import * as outputs from "./views/outputs.js";
import * as buyershow from "./views/buyershow.js";
import * as videos from "./views/videos.js";
import * as publish from "./views/publish.js";
import * as channels from "./views/channels.js";
import * as specs from "./views/specs.js";
import * as readiness from "./views/readiness.js";
import * as modules from "./views/modules.js";
import * as insights from "./views/insights.js";
import * as settings from "./views/settings.js";

const ROUTES = [
  { group: "生产", code: "overview", label: "总览看板", icon: "◧", view: overview, subtitle: "共享能力层与五大业务模块的实时状态" },
  { group: "生产", code: "tasks", label: "视频成片任务", icon: "▤", view: tasks, subtitle: "内容中心/搜推视频那条老链路 · 任务状态机 · 变体轨道 · 位置规格" },
  { group: "生产", code: "outputs", label: "成片与查重", icon: "◫", view: outputs, subtitle: "帧级画面相似度与文案相似度预检" },
  { group: "资源", code: "materials", label: "素材中心", icon: "⊞", view: materials, subtitle: "L1–L4 素材获取降级链与缺素材队列" },
  { group: "资源", code: "publish", label: "发布中心", icon: "↗", view: publish, subtitle: "频控校验 · RPA/协议双通道 · 回执回查" },
  { group: "资源", code: "buyershow", label: "买家秀", icon: "❁", view: buyershow, subtitle: "AI 出图 4 张套图 + 文案 · 人工审核后发布" },
  { group: "资源", code: "videos", label: "视频仓库", icon: "▶", view: videos, subtitle: "生成的短视频集中管理 · 按坑位一键发布" },
  { group: "治理", code: "channels", label: "通道与风控", icon: "◈", view: channels, subtitle: "CLOSED / OPEN / HALF_OPEN 状态机与切换预算" },
  { group: "治理", code: "specs", label: "规格矩阵", icon: "▦", view: specs, subtitle: "4.9 视频规格矩阵：按内容位置定义时长与画幅" },
  { group: "治理", code: "readiness", label: "准入检查", icon: "☑", view: readiness, subtitle: "六项 Definition of Ready，未通过不进入排期" },
  { group: "治理", code: "modules", label: "内容任务", icon: "◇", view: modules, subtitle: "成片 · 光合 · 搜推 · 主图视频 · 商机发现" },
  { group: "分析", code: "insights", label: "成本与回流", icon: "∿", view: insights, subtitle: "模型成本、按位置分层耗时与数据回流" },
  { group: "系统", code: "settings", label: "系统设置", icon: "⚙", view: settings, subtitle: "店铺授权 · 即梦/方舟 · 发布服务 · 阈值" },
];

const state = {
  route: "overview",
  shop: localStorage.getItem("contentops.shop") || "",
  health: null,
  overview: null,
  timer: null,
};

const routeOf = (code) => ROUTES.find((route) => route.code === code) || ROUTES[0];

function navBadges() {
  const counts = state.overview?.counts || {};
  const attention = (counts.needs_attention || 0) + (counts.failed || 0) + (counts.circuit_open || 0);
  const ready = (counts.ready || 0) + (counts.review || 0);
  const queued = (counts.pending || 0) + (counts.fetching || 0) + (counts.generating || 0);
  return { attention, ready, queued };
}

function renderNav() {
  const host = document.getElementById("nav");
  const badges = navBadges();
  const groups = [];
  ROUTES.forEach((route) => {
    if (!groups.includes(route.group)) groups.push(route.group);
  });
  host.innerHTML = groups.map((group) => `
    <div class="nav-group">${esc(group)}</div>
    ${ROUTES.filter((route) => route.group === group).map((route) => {
      let badge = "";
      if (route.code === "tasks" && badges.queued) badge = `<span class="nav-badge calm">${badges.queued}</span>`;
      if (route.code === "publish" && badges.ready) badge = `<span class="nav-badge calm">${badges.ready}</span>`;
      if (route.code === "channels" && badges.attention) badge = `<span class="nav-badge">${badges.attention}</span>`;
      return `<button class="nav-item ${route.code === state.route ? "active" : ""}" data-route="${route.code}" type="button">
        <span class="nav-ico">${route.icon}</span><span>${esc(route.label)}</span>${badge}
      </button>`;
    }).join("")}`).join("");
}

function renderShopSwitch() {
  const host = document.getElementById("shop-switch");
  const shops = state.overview?.shops || [];
  host.dataset.empty = shops.length ? "0" : "1";
  if (!shops.length) {
    host.innerHTML = "";
    return;
  }
  host.innerHTML = shops.map((shop) => `
    <button type="button" data-shop="${esc(shop.shop_id)}" class="${state.shop === shop.shop_id ? "on" : ""}">
      ${esc(shop.label)}
    </button>`).join("");
}

function renderEngineHealth() {
  const health = state.health || {};
  const pulse = document.getElementById("engine-pulse");
  const text = document.getElementById("engine-text");
  const online = Boolean(health.ok);
  pulse.classList.toggle("off", !online);
  pulse.classList.toggle("warn", online && health.rpa_online === false);
  text.textContent = online
    ? `调度引擎在线 · ${health.rpa_online ? "RPA 已连接" : "RPA 未连接"}`
    : "调度引擎未连接";
  document.getElementById("sidebar-meta").innerHTML = online
    ? `${esc(health.version || "V2.4")} · ${fmt.n(health.shops || 0)} 个店铺<br>${esc(fmt.time(health.time))}`
    : "请确认 python server.py 正在运行";
}

function setBanner() {
  const banner = document.getElementById("banner");
  const kpi = state.overview?.kpi;
  if (!kpi) {
    banner.hidden = true;
    return;
  }
  const messages = [];
  if (kpi.active && !kpi.rpa_online) {
    messages.push("浏览器扩展未连接：RPA 通道的发布任务会排队等待，可在「通道与风控」查看队列与心跳。");
  }
  if (kpi.attention) {
    // 这里的 attention 是「生产任务表 + 买家秀/搜推链路」的合计，
    // 生产任务页只显示 tasks 那部分，所以必须把构成写出来，否则两边数字对不上
    const tasks = Number(kpi.attention_tasks || 0);
    const buyershow = Number(kpi.attention_buyershow || 0);
    const parts = [];
    if (tasks) parts.push(`视频成片任务 ${fmt.n(tasks)} 条（去「视频成片任务」页看）`);
    if (buyershow) parts.push(`买家秀/搜推 ${fmt.n(buyershow)} 条（去「买家秀」或「内容任务」页看）`);
    messages.push(`有 ${fmt.n(kpi.attention)} 条需要人工处理${parts.length ? `：${parts.join(" · ")}` : ""}。`);
  }
  if (messages.length) {
    banner.innerHTML = messages.map((text) => `<div>· ${esc(text)}</div>`).join("");
    banner.hidden = false;
  } else {
    banner.hidden = true;
  }
}

async function loadShell() {
  try {
    const [health, overviewData] = await Promise.all([api.get("/api/health"), ws.overview()]);
    state.health = health;
    state.overview = overviewData;
  } catch (error) {
    state.health = null;
    toast(error.message || "无法连接本机中台服务", "err");
  }
  renderEngineHealth();
  renderNav();
  renderShopSwitch();
  renderAccount();
  setBanner();
}

/** 侧栏底部：当前账号 + 改密码 / 退出登录（登录闸门的出口） */
async function renderAccount() {
  const host = document.getElementById("sidebar-meta");
  if (!host) return;
  let me = null;
  try { me = await ws.me(); } catch { me = null; }
  if (!me || !me.ok) return;
  let box = document.getElementById("sidebar-user");
  if (!box) {
    box = document.createElement("div");
    box.id = "sidebar-user";
    box.className = "sidebar-user";
    host.parentElement.appendChild(box);
  }
  box.innerHTML = `
    <span>账号 <span class="mono">${esc(me.username)}</span></span>
    <span class="grow"></span>
    <button type="button" data-account="password">改密码</button>
    <button type="button" data-account="logout">退出</button>`;
  if (!box.dataset.bound) {
    box.dataset.bound = "1";
    box.addEventListener("click", (event) => {
      const action = event.target.closest("[data-account]")?.dataset.account;
      if (action === "logout") logout();
      if (action === "password") openPasswordDialog();
    });
  }
}

async function logout() {
  try { await ws.logout(); } catch { /* 忽略：跳转本身就是退出 */ }
  location.href = "/login";
}

function openPasswordDialog() {
  const body = modal.open({
    title: "修改密码",
    body: `
      <label class="field">原密码<input id="pw-old" type="password" autocomplete="current-password"></label>
      <label class="field">新密码<input id="pw-new" type="password" autocomplete="new-password">
        <small>至少 8 位，改完请记牢；忘记只能在服务器上跑 tools/reset_admin.py</small></label>
      <label class="field">再输一次<input id="pw-new2" type="password" autocomplete="new-password"></label>`,
    footer: `<button class="btn" data-close-modal>取消</button>
             <button class="btn btn-primary" id="pw-save">保存</button>`,
  });
  body.closest(".modal").querySelectorAll("[data-close-modal]").forEach((node) =>
    node.addEventListener("click", () => modal.close()));
  document.getElementById("pw-save").addEventListener("click", async (event) => {
    const oldValue = document.getElementById("pw-old").value;
    const newValue = document.getElementById("pw-new").value;
    const again = document.getElementById("pw-new2").value;
    if (newValue !== again) { toast("两次输入的新密码不一致", "warn"); return; }
    event.currentTarget.disabled = true;
    try {
      await ws.changePassword({ old: oldValue, new: newValue });
      toast("密码已修改", "ok");
      modal.close();
    } catch (error) {
      toast(error.message || "修改失败", "err");
    } finally {
      event.currentTarget.disabled = false;
    }
  });
}

async function renderRoute({ scroll = true } = {}) {
  const route = routeOf(state.route);
  document.getElementById("view-title").textContent = route.label;
  document.getElementById("view-subtitle").textContent = route.subtitle;
  const host = document.getElementById("view");
  host.innerHTML = '<div class="skeleton" style="height:220px"></div>';
  renderNav();
  try {
    await route.view.render(host, { state, reload: () => renderRoute({ scroll: false }), refreshShell: loadShell });
  } catch (error) {
    host.innerHTML = `<div class="notice danger">加载失败：${esc(error.message)}</div>`;
  }
  if (scroll) window.scrollTo({ top: 0, behavior: "smooth" });
  history.replaceState(null, "", `#${route.code}`);
}

export function goto(code) {
  if (!ROUTES.some((route) => route.code === code)) return;
  state.route = code;
  renderRoute();
}

export async function openCreateTask(preset = {}) {
  await tasks.openCreateTask(preset, {
    shops: state.overview?.shops || [],
    shop: state.shop,
    onDone: async () => {
      await loadShell();
      if (state.route !== "tasks") goto("tasks");
      else renderRoute({ scroll: false });
    },
  });
}

function wireShell() {
  document.getElementById("nav").addEventListener("click", (event) => {
    const button = event.target.closest("[data-route]");
    if (!button) return;
    goto(button.dataset.route);
  });
  document.getElementById("shop-switch").addEventListener("click", (event) => {
    const button = event.target.closest("[data-shop]");
    if (!button) return;
    state.shop = state.shop === button.dataset.shop ? "" : button.dataset.shop;
    localStorage.setItem("contentops.shop", state.shop);
    renderShopSwitch();
    renderRoute({ scroll: false });
  });
  document.getElementById("btn-refresh").addEventListener("click", async () => {
    await loadShell();
    await renderRoute({ scroll: false });
    toast("已刷新", "ok");
  });
  document.getElementById("btn-new-task").addEventListener("click", () => openCreateTask());
  document.querySelectorAll("[data-close-modal]").forEach((node) =>
    node.addEventListener("click", () => modal.close()));
  document.querySelectorAll("[data-close-drawer]").forEach((node) =>
    node.addEventListener("click", () => drawer.close()));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      modal.close();
      drawer.close();
    }
  });
  window.addEventListener("hashchange", () => {
    const code = location.hash.replace("#", "");
    if (code && code !== state.route) {
      state.route = code;
      renderRoute({ scroll: false });
    }
  });
}

function startPolling() {
  const tick = async () => {
    if (document.hidden) return;
    try {
      state.health = await api.get("/api/health");
      state.overview = await ws.overview();
      renderEngineHealth();
      renderNav();
      renderShopSwitch();
      setBanner();
      if (state.route === "overview" && typeof overview.onPoll === "function") {
        overview.onPoll(state.overview);
      }
    } catch {
      state.health = null;
      renderEngineHealth();
    }
  };
  state.timer = setInterval(tick, 7000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) tick();
  });
}

async function boot() {
  wireShell();
  const initial = location.hash.replace("#", "");
  if (ROUTES.some((route) => route.code === initial)) state.route = initial;
  await loadShell();
  await renderRoute({ scroll: false });
  startPolling();
}

boot();

export { state, ROUTES, loadShell, renderRoute };
