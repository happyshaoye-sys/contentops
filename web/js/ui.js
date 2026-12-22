// UI 基础件：转义、格式化、徽标、表格、图表、弹窗与抽屉。
export const esc = (value) => String(value ?? "")
  .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
  .replaceAll('"', "&quot;").replaceAll("'", "&#39;");

// guard 用：每个根节点只挂一个 click listener，handler 始终取最新的
const guardHandlers = new WeakMap();
const guardBound = new WeakSet();

export const STATUS = {
  pending: "待获取", fetching: "查找素材", generating: "生成中", credit_required: "待确认积分",
  review: "待检查", ready: "待发布", publishing: "发布中", submitted: "已提交待审核",
  published: "已发布", failed: "失败", circuit_open: "已熔断", needs_attention: "需人工处理",
  unknown: "待核对", cancelled: "已取消",
};
export const POSITION = {
  guangguang: "逛逛", main: "主图", detail: "详情页", micro_detail: "微详情", subscription: "订阅", all: "全部位置",
};
export const MODULE = {
  soutui: "搜推素材运营", content: "内容中心", follow: "关注运营", opportunity: "商机发现", newproduct: "新品运营",
  // 内容任务看板的 5 块看板（成片/光合/主图视频是链路环节，不是任务模块）
  piece: "成片", guanghe: "光合", main_video: "主图视频",
};
export const GENERATOR = { template: "商品图剪辑", jimeng: "即梦图生视频", seedance: "方舟 Seedance" };
export const CHANNEL = { protocol: "协议层", rpa: "页面自动化", official_read: "官方读取" };
export const LEVEL = { L1: "L1 增强接口", L2: "L2 基础接口", L3: "L3 页面采集", L4: "L4 人工补充", 生成: "生成成片" };
export const ERRORS = {
  "": "无", locate_failed: "定位失败", captcha: "验证码", signature_rejected: "签名被拒",
  readback_failed: "回查异常", login_expired: "登录失效", spec_mismatch: "规格不匹配",
  quota_blocked: "频控阻断", materials_missing: "素材缺失", rpa_offline: "扩展未连接",
  timeout: "超时", switch_exhausted: "切换后失败", no_channel: "无可用通道", no_service: "发布服务未配置",
  generation_failed: "生成失败", dedupe_blocked: "查重拦截", render: "渲染失败", failed: "执行失败",
  jimeng_failed: "即梦失败", shop_suspended: "店铺挂起", budget: "预算上限", review_rejected: "人工退回",
  materials_insufficient: "素材不足",
  // 旧版执行日志沿用的错误码，保留可读翻译
  missing_credentials: "缺少授权凭证", read_failed: "读取失败", official_read_paused: "读取通道暂停",
  production_error: "生产异常", task_stale: "生成超时", no_input: "未找到上传控件",
};

export const fmt = {
  n: (value) => new Intl.NumberFormat("zh-CN").format(Number(value) || 0),
  money: (value) => `¥${(Number(value) || 0).toFixed(2)}`,
  pct: (value, digits = 0) => `${((Number(value) || 0) * 100).toFixed(digits)}%`,
  seconds: (value) => {
    const total = Math.max(0, Math.round(Number(value) || 0));
    if (total < 60) return `${total} 秒`;
    const minutes = Math.floor(total / 60);
    return `${minutes} 分 ${total % 60} 秒`;
  },
  ago(value) {
    if (!value) return "—";
    const then = new Date(value).getTime();
    if (Number.isNaN(then)) return "—";
    const diff = Math.max(0, Date.now() - then) / 1000;
    if (diff < 60) return "刚刚";
    if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
    if (diff < 86400 * 8) return `${Math.floor(diff / 86400)} 天前`;
    return value.slice(0, 10);
  },
  time(value) {
    if (!value) return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return value;
    return date.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
  },
  date(value) { return value ? String(value).slice(0, 10) : "—"; },
};

export const chip = (code, label) =>
  `<span class="chip ${esc(code)}">${esc(label || STATUS[code] || code)}</span>`;

export const statusChip = (status, label) => chip(status, label || STATUS[status] || status);

export const moduleChip = (code) => `<span class="chip plain">${esc(MODULE[code] || code || "—")}</span>`;

export const tagList = (tags, limit = 4) => {
  const list = Array.isArray(tags) ? tags.slice(0, limit) : [];
  if (!list.length) return '<span class="dim">—</span>';
  return list.map((tag) => `<span class="tag">${esc(tag)}</span>`).join("");
};

export function trend(current, previous, { reverse = false, suffix = "" } = {}) {
  const now = Number(current) || 0;
  const before = Number(previous) || 0;
  if (!before && !now) return `<span class="trend flat">—</span>`;
  const delta = before ? (now - before) / before : (now ? 1 : 0);
  const good = reverse ? delta < 0 : delta > 0;
  const kind = delta === 0 ? "flat" : good ? "up" : "down";
  const arrow = delta > 0 ? "▲" : delta < 0 ? "▼" : "•";
  const text = before ? `${Math.abs(delta * 100).toFixed(0)}%` : "新增";
  return `<span class="trend ${kind}">${arrow} ${text}${suffix}</span>`;
}

export function meter(ratio, kind = "") {
  const value = Math.max(0, Math.min(1, Number(ratio) || 0));
  return `<div class="meter ${kind}"><span style="width:${(value * 100).toFixed(1)}%"></span></div>`;
}

export function bars(rows, { max, format = (value) => fmt.n(value) } = {}) {
  if (!rows.length) return '<div class="empty-row">暂无数据</div>';
  const peak = max || Math.max(...rows.map((row) => Number(row.value) || 0), 1);
  return `<div class="bars">${rows.map((row) => `
    <div class="bar-row">
      <span class="truncate" title="${esc(row.label)}">${esc(row.label)}</span>
      <div class="bar-track"><div class="bar-fill ${esc(row.kind || "")}" style="width:${Math.max(2, ((Number(row.value) || 0) / peak) * 100).toFixed(1)}%"></div></div>
      <span class="bar-value">${format(row.value)}</span>
    </div>`).join("")}</div>`;
}

export function sparkline(values, { height = 42, accent = false } = {}) {
  const data = (values || []).map((value) => Number(value) || 0);
  if (data.length < 2) return '<div class="empty-row">数据不足</div>';
  const peak = Math.max(...data, 1);
  const width = 100;
  const step = width / (data.length - 1);
  const points = data.map((value, index) => [index * step, height - 4 - (value / peak) * (height - 10)]);
  const line = points.map(([x, y], index) => `${index ? "L" : "M"}${x.toFixed(2)},${y.toFixed(2)}`).join(" ");
  const area = `${line} L${width},${height} L0,${height} Z`;
  return `<svg class="spark" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" aria-hidden="true">
    <defs><linearGradient id="sparkGrad" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="${accent ? "#0d9488" : "#4f46e5"}" stop-opacity=".55"/>
      <stop offset="100%" stop-color="${accent ? "#0d9488" : "#4f46e5"}" stop-opacity="0"/>
    </linearGradient></defs>
    <path class="area" d="${area}"/>
    <path class="line" d="${line}" ${accent ? 'style="stroke:#0d9488"' : ""}/>
  </svg>`;
}

export function table(columns, rows, { empty = "暂无数据", rowClass = () => "", rowAttrs = () => "", onEmpty } = {}) {
  if (!rows || !rows.length) {
    return `<div class="empty-row">${esc(typeof onEmpty === "string" ? onEmpty : empty)}</div>`;
  }
  const head = columns.map((column) => `<th class="${column.align === "right" ? "num" : ""}">${esc(column.label)}</th>`).join("");
  const body = rows.map((row, index) => {
    const cells = columns.map((column) => {
      const value = column.render ? column.render(row, index) : esc(row[column.key] ?? "—");
      return `<td class="${column.align === "right" ? "num" : ""} ${column.className || ""}">${value}</td>`;
    }).join("");
    return `<tr class="${rowClass(row, index)}" ${rowAttrs(row, index)}>${cells}</tr>`;
  }).join("");
  return `<div class="table-wrap"><table class="data"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

export function toast(message, kind = "") {
  const host = document.getElementById("toasts");
  if (!host) return;
  const node = document.createElement("div");
  node.className = `toast ${kind}`;
  node.textContent = message;
  host.appendChild(node);
  setTimeout(() => {
    node.style.transition = "opacity .3s";
    node.style.opacity = "0";
    setTimeout(() => node.remove(), 320);
  }, kind === "err" ? 6500 : 3600);
}

export const drawer = {
  open({ title, subtitle = "", body }) {
    const root = document.getElementById("drawer");
    document.getElementById("drawer-title").textContent = title;
    document.getElementById("drawer-subtitle").textContent = subtitle;
    const host = document.getElementById("drawer-body");
    host.innerHTML = body;
    root.hidden = false;
    return host;
  },
  close() {
    document.getElementById("drawer").hidden = true;
  },
  get body() { return document.getElementById("drawer-body"); },
};

let onModalDismiss;

export const modal = {
  open({ title, body, footer = "", wide = false, onDismiss }) {
    onModalDismiss?.();
    onModalDismiss = onDismiss;
    const root = document.getElementById("modal");
    document.getElementById("modal-title").textContent = title;
    document.getElementById("modal-body").innerHTML = body;
    document.getElementById("modal-foot").innerHTML = footer;
    document.getElementById("modal-foot").hidden = !footer;
    root.querySelector(".modal-card").classList.toggle("wide", Boolean(wide));
    root.hidden = false;
    return document.getElementById("modal-body");
  },
  close() {
    document.getElementById("modal").hidden = true;
    const dismiss = onModalDismiss;
    onModalDismiss = undefined;
    dismiss?.();
  },
  get body() { return document.getElementById("modal-body"); },
  get foot() { return document.getElementById("modal-foot"); },
};

export function confirmAction(message, { danger = false, okText = "确认", cancelText = "取消" } = {}) {
  return new Promise((resolve) => {
    const body = modal.open({
      title: "请确认",
      onDismiss: () => resolve(false),
      body: `<p>${esc(message)}</p>`,
      footer: `<button class="btn" data-answer="0">${esc(cancelText)}</button>
               <button class="btn ${danger ? "btn-danger" : "btn-primary"}" data-answer="1">${esc(okText)}</button>`,
    });
    body.closest(".modal").querySelectorAll("[data-answer]").forEach((button) => {
      button.addEventListener("click", () => {
        resolve(button.dataset.answer === "1");
        modal.close();
      });
    });
  });
}

export function skeleton(count = 4) {
  return `<div class="grid cols-4">${Array.from({ length: count }, () => '<div class="skeleton"></div>').join("")}</div>`;
}

/** 行内动作委托。
 *  契约：handler(action, dataset, event)
 *    action  —— 被点击元素的 data-act
 *    dataset —— 该元素的 data-* 集合（DOMStringMap，含 act 本身）
 *    event   —— 原始点击事件，需要元素时用 event.target.closest(...)
 */
export function guard(el, handler) {
  // #view 是常驻节点：每次 render 都会重新 guard 一次。若每次都挂一个新 listener，
  // 点一下会跑 N 个 handler（N = 渲染次数），并弹出 N 个确认框互相顶掉，
  // 用户看到的就是「点了没反应」。所以只挂一个 listener，永远执行最新的 handler。
  guardHandlers.set(el, handler);
  if (guardBound.has(el)) return;
  guardBound.add(el);
  el.addEventListener("click", async (event) => {
    const target = event.target.closest("[data-act]");
    if (!target || !el.contains(target)) return;
    const current = guardHandlers.get(el);
    if (!current) return;
    event.preventDefault();
    event.stopPropagation();
    target.disabled = true;
    try {
      await current(target.dataset.act, target.dataset, event);
    } catch (error) {
      // 控制台保留堆栈，便于定位前端交互问题；界面只提示可读信息。
      console.error(`[action:${target.dataset.act}]`, error?.stack || error);
      toast(error?.message || "操作失败", "err");
    } finally {
      target.disabled = false;
    }
  });
}

/** Shift+点击区间多选（2026-12-22）：和视频仓库那套一个行为。
 *
 *  点一个框 → 记成「锚点」；按住 Shift 再点另一个框 → 两个框之间（含两端）全部跟着
 *  后点那个框的勾选状态走。多个页面共用这一份实现，别再各写一遍。
 *    · selector —— 这一组框的选择器，例如 'input[data-bs-pick]'
 *    · group    —— 可选的分组属性名（如 'data-key'）：只有同一分组才互相连
 *                  （批次详情里同一篇的 4 张图是一组；视频仓库三个坑位列也是一组一个）
 *    · disabled 的框跳过；改完补发 change 事件，页面上的「已选 N 条」计数跟着刷新
 *  每个 root + selector 只绑一次；锚点按「组内序号」记，重画表格后仍然接得上。
 */
const shiftAnchors = new WeakMap();

export function shiftRange(root, selector, {group = null} = {}) {
  if (!root) return;
  let bound = shiftAnchors.get(root);
  if (!bound) { bound = new Map(); shiftAnchors.set(root, bound); }
  const bindKey = `${selector}|${group || ""}`;
  if (bound.has(bindKey)) return;
  const memory = new Map();      // 分组值 → 上一次点的框在组里的序号
  bound.set(bindKey, memory);
  root.addEventListener("click", (event) => {
    const box = event.target.closest ? event.target.closest(selector) : null;
    if (!box || box.disabled || !root.contains(box)) return;
    const key = group ? String(box.getAttribute(group) || "") : "";
    const all = [...root.querySelectorAll(selector)].filter((node) => !node.disabled
      && (!group || String(node.getAttribute(group) || "") === key));
    const index = all.indexOf(box);
    if (index < 0) return;
    const anchor = memory.get(key);
    if (event.shiftKey && Number.isInteger(anchor) && anchor >= 0 && anchor < all.length) {
      const from = Math.min(anchor, index);
      const to = Math.max(anchor, index);
      for (let at = from; at <= to; at += 1) {
        const node = all[at];
        if (node.checked === box.checked) continue;
        node.checked = box.checked;
        node.dispatchEvent(new Event("change", {bubbles: true}));
      }
    }
    memory.set(key, index);
  });
}

export const field = (label, control, hint = "") => `
  <label class="field">${esc(label)}${control}${hint ? `<small>${esc(hint)}</small>` : ""}</label>`;

export const notice = (text, kind = "") => `<div class="notice ${kind}">${text}</div>`;
