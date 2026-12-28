// 通道与风控：CLOSED / OPEN / HALF_OPEN 状态机、切换预算、熔断恢复与告警留痕。
import { ws } from "../api.js";
import {
  CHANNEL, ERRORS, chip, confirmAction, esc, fmt, guard, meter, modal, notice, table, toast,
} from "../ui.js";

const VIEW = "channels";
// 通道固定三条：协议层、页面自动化（RPA）、官方读取。
const CHANNEL_CODES = ["protocol", "rpa", "official_read"];
const LEVEL_CLASS = { critical: "block", warning: "warn", info: "plain" };
const LEVEL_LABEL = { critical: "严重", warning: "预警", info: "提示" };
// 与后端 const.STATE_LABEL 一致，仅作为缺字段时的兜底。
const STATE_LABEL = { CLOSED: "正常", OPEN: "熔断中", HALF_OPEN: "试探中" };

const wired = new WeakSet();
let cache = {
  shops: [],
  rpa_online: false,
  switches: [],
  errors: [],
  alerts: [],
  budgets: { switch_per_hour: 0, cooldown: {} },
};
let handler = null;

export async function render(root, ctx) {
  const data = await ws.channels();
  if (!root.isConnected) return;
  const view = data.channels || {};
  const focus = ctx.state.shop || "";
  const shops = (view.shops || []).slice();
  // 顶部店铺筛选命中的店铺排在最前，便于先处理当前店铺。
  if (focus) shops.sort((a, b) => Number(b.shop_id === focus) - Number(a.shop_id === focus));
  cache = {
    shops,
    rpa_online: Boolean(view.rpa_online),
    rpa: data.rpa || {},
    queue: data.queue || [],
    switches: data.switches || [],
    errors: data.errors || [],
    alerts: data.alerts || [],
    budgets: data.budgets || { switch_per_hour: 0, cooldown: {} },
  };
  paint(root, focus);
  handler = (action, target) => act(action, target, ctx);
  if (!wired.has(root)) {
    wired.add(root);
    guard(root, (action, target, event) => {
      // 视图切换后 root 上会残留旧监听，用渲染标记确认当前内容归属本视图。
      if (root.querySelector("[data-view]")?.dataset.view !== VIEW) return undefined;
      return handler ? handler(action, target, event) : undefined;
    });
  }
}

function paint(root, focus) {
  const { shops, rpa_online, rpa, queue, switches, errors, alerts, budgets } = cache;
  const switchBudget = Number(budgets.switch_per_hour) || 10;
  const cooldowns = budgets.cooldown || {};

  root.innerHTML = `
    <span hidden data-view="${VIEW}"></span>

    ${notice(`<strong>单向降级原则</strong>：任务级最多切换 1 次通道，禁止 A→B→A 反向切换；协议层与页面自动化同时 OPEN 时整店挂起。冷却期结束的通道自动转 HALF_OPEN，只放行 1 个试探任务。`)}

    ${rpa_online
      ? notice("页面自动化（RPA）通道已连接，扩展心跳正常。", "ok")
      : notice(`页面自动化（RPA）通道未连接：请在集团店浏览器加载 <span class="mono">product-page-extension</span> 扩展并保持店铺登录；心跳超时后该通道的发布任务只会排队等待，不会自动降级。`, "warn")}

    ${shops.length
      ? `<div class="grid cols-2">${shops.map((shop) => shopCard(shop, switchBudget, cooldowns, focus)).join("")}</div>`
      : notice("还没有登记店铺，请先在「系统设置 → 店铺与授权」登记店铺，通道状态会在登记后自动初始化。", "warn")}

    <div class="card">
      <div class="card-head">
        <div>
          <h3>执行队列</h3>
          <p>等待扩展领取或正在执行的任务（发布、提报、报名、读取清单都在这里）</p>
        </div>
        <div class="gap-8">
          <span class="chip ${rpa_online ? (rpa.outdated ? "warn" : "pass") : "block"}">
            ${rpa_online ? `执行端 ${esc(rpa.version || "在线")}` : "执行端未连接"}</span>
          <span class="chip plain">${fmt.n(queue.length)} 条</span>
        </div>
      </div>
      ${rpa_online && rpa.outdated
        ? notice(`执行端版本过旧（${esc(rpa.version || "未知")} < ${esc(rpa.min_version)}），请到 chrome://extensions 重新加载扩展。`, "danger")
        : ""}
      ${table([
        { label: "动作", render: (row) => esc(row.action_label || row.action) },
        { label: "对象", render: (row) => esc(String(row.target || "—").slice(0, 40)) },
        { label: "店铺", render: (row) => `<span class="mono">${esc(row.shop_id)}</span>` },
        {
          label: "状态",
          render: (row) => chip(row.status === "claimed" ? "publishing" : "ready",
            row.status === "claimed" ? `已领取：${row.claimed_by || "扩展"}` : "等待扩展领取"),
        },
        { label: "入队", render: (row) => `<span class="dim">${esc(fmt.ago(row.created_at))}</span>` },
      ], queue, { empty: "队列为空：当前没有等待执行的任务。" })}
    </div>

    <div class="grid split">
      <div class="card">
        <div class="card-head">
          <div>
            <h3>切换记录</h3>
            <p>最近 24 小时通道切换，任务级最多 1 次</p>
          </div>
          <span class="chip plain">${fmt.n(switches.length)} 条</span>
        </div>
        ${table([
          { label: "时间", render: (row) => `<span class="dim">${esc(fmt.time(row.created_at))}</span>` },
          { label: "店铺", render: (row) => `<span class="mono">${esc(row.shop_id)}</span>` },
          { label: "商品", render: (row) => (row.product_id ? `<span class="mono">${esc(row.product_id)}</span>` : '<span class="dim">—</span>') },
          { label: "切换", render: (row) => `${esc(CHANNEL[row.from_channel] || row.from_channel)} → ${esc(CHANNEL[row.to_channel] || row.to_channel)}` },
          { label: "原因", render: (row) => (row.reason ? esc(row.reason) : '<span class="dim">—</span>') },
        ], switches, { empty: "最近 24 小时没有通道切换记录。" })}
      </div>

      <div class="card">
        <div class="card-head">
          <div>
            <h3>告警</h3>
            <p>熔断、挂起与预算类提醒</p>
          </div>
          <button class="btn btn-sm" type="button" data-act="ack-all">全部已读</button>
        </div>
        <div class="card-body tight">
          <div class="list">
            ${alerts.length
              ? alerts.map(alertRow).join("")
              : '<div class="empty-row">暂无告警，通道状态平稳。</div>'}
          </div>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>错误日志</h3>
          <p>最近 24 小时带错误类型的执行记录，用于定位通道问题</p>
        </div>
        <span class="chip plain">${fmt.n(errors.length)} 条</span>
      </div>
      ${table([
        { label: "时间", render: (row) => `<span class="dim">${esc(fmt.time(row.created_at))}</span>` },
        { label: "店铺", render: (row) => `<span class="mono">${esc(row.shop_id)}</span>` },
        { label: "通道", render: (row) => esc(CHANNEL[row.channel] || row.channel) },
        { label: "动作", render: (row) => esc(row.action || "—") },
        { label: "状态", render: (row) => esc(row.status || "—") },
        { label: "错误类型", render: (row) => chip("block", ERRORS[row.error_type] || row.error_type || "未分类") },
        { label: "详情", render: (row) => (row.detail ? `<span class="hint">${esc(String(row.detail).slice(0, 80))}</span>` : '<span class="dim">—</span>') },
      ], errors, { empty: "最近 24 小时没有错误记录。" })}
    </div>
  `;
}

function shopCard(shop, switchBudget, cooldowns, focus) {
  const suspended = Boolean(shop.suspended);
  const switches = Number(shop.switches_hour) || 0;
  const ratio = switchBudget ? switches / switchBudget : 0;
  const channels = shop.channels || {};
  const rows = CHANNEL_CODES.map((code) => ({
    code,
    label: CHANNEL[code] || (channels[code] || {}).channel_label || code,
    state: channels[code] || {},
  }));

  return `
    <div class="card">
      <div class="card-head">
        <div>
          <h3>${esc(shop.label || shop.shop_id)} ${suspended ? chip("block", "店铺挂起") : chip("CLOSED", "正常调度")}</h3>
          <p class="mono">${esc(shop.shop_id)}${focus === shop.shop_id ? " · 当前店铺筛选" : ""}</p>
        </div>
        <div class="inline-actions">
          ${suspended
            ? `<button class="btn btn-danger btn-sm" type="button" data-act="resume" data-shop="${esc(shop.shop_id)}" data-channel="protocol">解除挂起</button>`
            : ""}
        </div>
      </div>
      <div class="card-body">
        ${suspended
          ? notice(`店铺已挂起：${esc(shop.suspend_reason || "双通道熔断或每小时切换超限")}。挂起期间所有通道不参与调度，任务转为已熔断，需人工介入后解除。`, "danger")
          : ""}
        <div class="table-wrap">
          <table class="data">
            <thead><tr>
              <th>通道</th><th>状态</th><th>熔断原因</th><th>冷却到期</th><th>冷却规则</th><th class="num">操作</th>
            </tr></thead>
            <tbody>${rows.map((row) => channelRow(row, shop.shop_id, cooldowns)).join("")}</tbody>
          </table>
        </div>
      </div>
      <div class="card-foot">
        <div class="kpi-foot">
          本小时切换 ${fmt.n(switches)} / ${fmt.n(switchBudget)} 次
          ${ratio >= 0.8 ? chip("warn", "接近切换预算") : ""}
        </div>
        ${meter(ratio, ratio >= 0.8 ? "warn" : "")}
      </div>
    </div>`;
}

function channelRow(row, shopId, cooldowns) {
  const state = row.state || {};
  const code = row.code;
  const current = state.state || "CLOSED";
  const halfOpen = current === "HALF_OPEN";
  const reason = state.reason
    ? `<span>${esc(state.reason)}</span>${state.half_open_test_task ? '<div class="hint">已占用 1 个试探任务</div>' : ""}`
    : '<span class="dim">—</span>';
  const rule = Number(cooldowns[code]);
  return `<tr>
    <td class="strong">${esc(row.label)}</td>
    <td>${chip(current, state.label || STATE_LABEL[current] || current)}</td>
    <td>${reason}</td>
    <td>${cooldownCell(state.cooldown_until)}</td>
    <td class="hint">${rule ? `默认 ${Math.round(rule / 60)} 分钟` : "—"}</td>
    <td class="num">
      <div class="inline-actions" style="justify-content:flex-end">
        <button class="btn btn-sm" type="button" data-act="open" data-shop="${esc(shopId)}" data-channel="${esc(code)}" ${current === "OPEN" ? "disabled" : ""}>熔断</button>
        <button class="btn btn-sm" type="button" data-act="close" data-shop="${esc(shopId)}" data-channel="${esc(code)}">恢复</button>
        <button class="btn btn-sm" type="button" data-act="probe" data-shop="${esc(shopId)}" data-channel="${esc(code)}" ${halfOpen ? "disabled" : ""}>试探</button>
      </div>
    </td>
  </tr>`;
}

function cooldownCell(value) {
  if (!value) return '<span class="dim">—</span>';
  const until = new Date(value).getTime();
  if (Number.isNaN(until)) return esc(value);
  const left = Math.round((until - Date.now()) / 1000);
  return `${esc(fmt.time(value))}<div class="hint">${left > 0 ? `剩余 ${esc(fmt.seconds(left))}` : "已到期，待转试探"}</div>`;
}

function alertRow(row) {
  const acked = Boolean(row.acked_at);
  return `<div class="list-row">
    <div class="grow">
      <div>${chip(LEVEL_CLASS[row.level] || "plain", LEVEL_LABEL[row.level] || row.level || "提示")} ${esc(row.message)}</div>
      <div class="sub">${esc(fmt.time(row.created_at))}${row.shop_id ? ` · ${esc(row.shop_id)}` : ""}${acked ? " · 已读" : ""}</div>
    </div>
  </div>`;
}

// 熔断原因必填：用弹窗代替浏览器 prompt，原因会写入通道状态与执行日志。
function askReason({ title, message, okText = "确认熔断" }) {
  return new Promise((resolve) => {
    const body = modal.open({
      title,
      body: `
        <p>${esc(message)}</p>
        <label class="field">熔断原因
          <textarea id="reason-input" rows="3" maxlength="200" placeholder="例如：连续 3 次签名被拒，暂停协议层待复核"></textarea>
          <small>原因会写入通道状态、告警与执行日志，冷却期结束后可人工恢复或试探。</small>
        </label>`,
      footer: `<button class="btn" type="button" data-answer="0">取消</button>
               <button class="btn btn-danger" type="button" data-answer="1">${esc(okText)}</button>`,
    });
    const card = body.closest(".modal");
    const input = card.querySelector("#reason-input");
    card.querySelectorAll("[data-answer]").forEach((button) => {
      button.addEventListener("click", () => {
        const ok = button.dataset.answer === "1";
        const text = input.value.trim();
        modal.close();
        resolve(ok ? text : null);
      });
    });
    input.focus();
  });
}

async function act(action, target, ctx) {
  const shop = target.shop || "";
  const channel = target.channel || "protocol";
  const channelLabel = CHANNEL[channel] || channel;

  if (action === "ack-all") {
    await ws.ackAll();
    toast("告警已全部标记为已读", "ok");
    await ctx.reload();
    return;
  }

  if (action === "open") {
    const reason = await askReason({
      title: `熔断 ${channelLabel} 通道`,
      message: `店铺 ${shop} 的${channelLabel}通道将进入 OPEN 状态，冷却期内不再参与调度；若协议层与 RPA 同时熔断，整店会被挂起。`,
    });
    if (reason === null) return;
    if (!reason) {
      toast("熔断必须填写原因", "warn");
      return;
    }
    await ws.channelAction(shop, channel, { action: "open", reason });
    toast(`${channelLabel}通道已熔断`, "ok");
    await ctx.reload();
    return;
  }

  if (action === "close") {
    const ok = await confirmAction(
      `确认恢复店铺 ${shop} 的「${channelLabel}」通道？恢复后该通道立即参与调度。`,
      { okText: "恢复通道" },
    );
    if (!ok) return;
    await ws.channelAction(shop, channel, { action: "close", reason: "人工恢复" });
    toast(`${channelLabel}通道已恢复`, "ok");
    await ctx.reload();
    return;
  }

  if (action === "probe") {
    const ok = await confirmAction(
      `确认对「${channelLabel}」通道发起试探？进入 HALF_OPEN 后只放行 1 个任务验证稳定性。`,
      { okText: "开始试探" },
    );
    if (!ok) return;
    await ws.channelAction(shop, channel, { action: "probe" });
    toast(`${channelLabel}通道已进入试探`, "ok");
    await ctx.reload();
    return;
  }

  if (action === "resume") {
    const ok = await confirmAction(
      `解除店铺 ${shop} 的挂起会把三条通道重置为 CLOSED 并重新参与调度，确认继续？`,
      { danger: true, okText: "解除挂起" },
    );
    if (!ok) return;
    await ws.channelAction(shop, channel, { action: "resume", reason: "人工解除挂起" });
    toast("店铺已解除挂起", "ok");
    await ctx.reload();
  }
}
