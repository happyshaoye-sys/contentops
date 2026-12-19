// 应用外壳：路由、导航、全局店铺筛选、调度状态与新建任务入口。
import { api, ws } from "./api.js";
import { esc, fmt, modal, toast, drawer } from "./ui.js";
import * as overview from "./views/overview.js";
import * as tasks from "./views/tasks.js";
import * as materials from "./views/materials.js";
import * as outputs from "./views/outputs.js";
import * as imagegen from "./views/buyershow.js";
// 图文飞轮（原「业务飞轮」）与视频飞轮：两个页面，各自的接口 /api/flywheel* 与 /api/video-flywheel*
import * as textFlywheel from "./views/textFlywheel.js";
import * as videoFlywheel from "./views/videoFlywheel.js";
// ⚠️ 文件名不能叫 buyerShow.js：Windows 不区分大小写，会直接覆盖上面的 buyershow.js（已踩过一次）
import * as buyerShow from "./views/imageLab.js";
import * as videos from "./views/videos.js";
import * as channels from "./views/channels.js";
import * as specs from "./views/specs.js";
import * as readiness from "./views/readiness.js";
import * as modules from "./views/modules.js";
import * as insights from "./views/insights.js";
import * as settings from "./views/settings.js";

const ROUTES = [
  { group: "生产", code: "overview", label: "总览看板", icon: "◧", view: overview, subtitle: "共享能力层与五大业务模块的实时状态" },
  { group: "生产", code: "text-flywheel", label: "图文飞轮", icon: "↻", view: textFlywheel, subtitle: "按商品 GMV 和搜推空位排期出图，跟踪提交搜推的结果" },
  { group: "生产", code: "video-flywheel", label: "视频飞轮", icon: "⇄", view: videoFlywheel, subtitle: "每天定点扫视频目录 · 款号→商品ID→近7日GMV · 自动发光合" },
  { group: "生产", code: "tasks", label: "视频成片任务", icon: "▤", view: tasks, subtitle: "内容中心/搜推视频那条老链路 · 任务状态机 · 变体轨道 · 位置规格" },
  { group: "生产", code: "outputs", label: "成片与查重", icon: "◫", view: outputs, subtitle: "帧级画面相似度与文案相似度预检" },
  { group: "资源", code: "materials", label: "素材中心", icon: "⊞", view: materials, subtitle: "L1–L4 素材获取降级链 · 本地文件夹扫描 · 缺素材队列" },
  // 原来叫「买家秀」的那页其实是出图生产线（批量 4 张套图 + 文案），改名「生图中心」名副其实；
  // 真正的买家秀（渠道用图口径不同：中模脸 / 打码 / 标签）独立到 code=buyer 的实验台，
  // 两套表、两套 worker、两个页面，实验台怎么改都不碰生产线。
  { group: "资源", code: "imagegen", label: "生图中心", icon: "❁", view: imagegen, subtitle: "AI 出图 4 张套图 + 文案 · 人工审核后发布（原「买家秀」生产线）" },
  { group: "资源", code: "buyer", label: "买家秀", icon: "❀", view: buyerShow, subtitle: "参考图优先白底平铺 · 商品锁定提示词 · 中模脸验证（和生图中心分画布、分目录）" },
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
      // 「视频成片任务」页现在同时承担待发布与频控（原发布中心已并入）
    if (route.code === "tasks" && badges.ready) badge = `<span class="nav-badge calm">${badges.ready}</span>`;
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
    : ("请确认 python server.py 正在运行" + (state.healthError ? "｜真实错误：" + state.healthError : ""));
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
    const detail = kpi.attention_buyershow_detail || {};
    const parts = [];
    if (tasks) parts.push(`视频成片任务 ${fmt.n(tasks)} 条（去「视频成片任务」页看）`);
    if (buyershow) {
      // 明细写出来，不然页面上的数字对不上号（用户 2026-12-17 反馈「100 条没办法定位」）
      const slotFull = Number(detail.slot_full || 0);
      const genFailed = Number(detail.failed || 0);
      const breakdown = [
        slotFull ? `坑位已满 ${fmt.n(slotFull)}` : "",
        genFailed ? `出图失败 ${fmt.n(genFailed)}` : "",
      ].filter(Boolean).join(" + ");
      parts.push(`买家秀/搜推 ${fmt.n(buyershow)} 条`
        + (breakdown ? `（${breakdown}）` : "")
        + "（去「生图中心 → 跨批次找篇」点对应按钮看）");
    }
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

// 渲染序号：每个页面的 render 都是「先 await 取数据，再往 #view 里写」。
// 2026-12-15 实测：在「买家秀」和「生图中心」之间快速切换时，生图中心要连取 3~4 个接口、
// 买家秀只取 1 个，先点的页面数据后到，就把刚切过去的页面整个盖掉了——左栏和标题是「生图中心」，
// 内容却是买家秀（连点击处理也被换成了买家秀的）。所以每次渲染领一个序号，
// 过期的渲染写完后发现自己不是最新的，而最新那次已经画完，就把当前页重画一遍纠正回来。
let renderSeq = 0;
let paintedSeq = 0;

async function renderRoute({ scroll = true } = {}) {
  const mySeq = ++renderSeq;
  const route = routeOf(state.route);
  document.getElementById("view-title").textContent = route.label;
  document.getElementById("view-subtitle").textContent = route.subtitle;
  const host = document.getElementById("view");
  host.innerHTML = '<div class="skeleton" style="height:220px"></div>';
  renderNav();
  let failure = null;
  try {
    await route.view.render(host, { state, reload: () => renderRoute({ scroll: false }), refreshShell: loadShell });
  } catch (error) {
    failure = error;
  }
  if (mySeq !== renderSeq) {
    // 过期渲染：最新那次已经画完的话，这次刚把它盖掉了 → 重画当前页；还没画完就等它自己画
    if (paintedSeq === renderSeq) renderRoute({ scroll: false });
    return;
  }
  paintedSeq = mySeq;
  if (failure) host.innerHTML = `<div class="notice danger">加载失败：${esc(failure.message)}</div>`;
  if (scroll) window.scrollTo({ top: 0, behavior: "smooth" });
  history.replaceState(null, "", `#${route.code}`);
}

/** 旧链接/code 兼容：publish → tasks；buyershow（原买家秀生产线）→ imagegen */
const ALIASES = { publish: "tasks", buyershow: "imagegen", "buyer-show": "buyer",
  flywheel: "text-flywheel" };

export function goto(code) {
  code = ALIASES[code] || code;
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
    let code = location.hash.replace("#", "");
    if (!code) return;
    code = ALIASES[code] || code;   // 旧链接兼容（publish / buyershow）
    if (code !== state.route) {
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
    } catch (error) {
      state.health = null;
      // 记下真实原因：是 health 挂了、overview 挂了、还是整个服务断了。
      // 原来这里只置空，界面一律显示「请确认 python server.py 正在运行」，把真因掩盖了。
      state.healthError = (error && (error.message || String(error))) || "未知错误";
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
  let initial = location.hash.replace("#", "");
  initial = ALIASES[initial] || initial;   // 旧链接兼容（publish / buyershow）
  if (ROUTES.some((route) => route.code === initial)) state.route = initial;
  await loadShell();
  await renderRoute({ scroll: false });
  startPolling();
}

boot();

export { state, ROUTES, loadShell, renderRoute };
