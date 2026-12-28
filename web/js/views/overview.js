// 总览看板：产能、质量、成本、通道与待处理队列的第一屏。
import { ws } from "../api.js";
import {
  CHANNEL, MODULE, POSITION, bars, esc, fmt, meter, sparkline, statusChip, table, trend,
} from "../ui.js";
import { openTask } from "./taskDetail.js";
import { createSoutuiOverview } from "./soutuiOverview.js";

let ctxRef = null;
let lastSignature = "";

export async function render(root, ctx) {
  ctxRef = ctx;
  const data = await ws.overview();
  if (!root.isConnected) return;
  paint(root, ctx, data);
  return data;
}

export function onPoll(data) {
  if (!ctxRef || !data) return;
  const signature = JSON.stringify(data.kpi || {}) + JSON.stringify(data.counts || {});
  if (signature === lastSignature) return;
  const root = document.getElementById("view");
  if (root && ctxRef) paint(root, ctxRef, data);
}

function queueRows(counts) {
  const rows = [
    { label: "排队中", value: counts.pending || 0, preset: { status: "active" } },
    { label: "取素材", value: counts.fetching || 0, preset: { status: "active" } },
    { label: "生成中", value: counts.generating || 0, preset: { status: "active" }, kind: "warn" },
    { label: "待确认积分", value: counts.credit_required || 0, preset: { status: "credit_required" } },
    { label: "待检查", value: counts.review || 0, preset: { status: "review" } },
    { label: "待发布", value: counts.ready || 0, preset: { status: "ready" }, kind: "accent" },
    { label: "发布中", value: counts.publishing || 0, preset: { status: "active" } },
    {
      label: "需人工处理",
      value: (counts.needs_attention || 0) + (counts.failed || 0) + (counts.circuit_open || 0),
      preset: { status: "attention" }, kind: "danger",
    },
  ];
  const peak = Math.max(...rows.map((row) => row.value), 1);
  return `<div class="queue-list">${rows.map((row) => `
    <button class="queue-row" type="button" data-queue="${esc(JSON.stringify(row.preset))}"
      ${row.value ? "" : "disabled"}>
      <span class="queue-label">${esc(row.label)}</span>
      <span class="bar-track"><span class="bar-fill ${esc(row.kind || "")}"
        style="width:${Math.max(2, (row.value / peak) * 100).toFixed(1)}%"></span></span>
      <span class="queue-value">${fmt.n(row.value)}</span>
      <span class="queue-go">${row.value ? "去处理 →" : ""}</span>
    </button>`).join("")}</div>`;
}

function paint(root, ctx, data) {
  lastSignature = JSON.stringify(data.kpi || {}) + JSON.stringify(data.counts || {});
  const kpi = data.kpi || {};
  const counts = data.counts || {};
  const target = kpi.target || 100;
  const progress = target ? Math.min(1, (kpi.produced_today || 0) / target) : 0;
  const budgetRatio = kpi.budget ? Math.min(1, (kpi.cost_today || 0) / kpi.budget) : 0;
  const queueTotal = (counts.pending || 0) + (counts.fetching || 0) + (counts.generating || 0);
  const history = data.history || [];
  const funnel = data.buyershow_funnel || {};
  const funnelTotal = Math.max(1, Number(funnel.total) || 0);
  const funnelRows = [
    { label: "光合图文", value: funnel.guanghe || 0, note: "publish = published（发布端确认）" },
    { label: "搜推图文", value: funnel.soutui || 0, note: "soutui_status = published（发布端确认）" },
    { label: "主图视频", value: funnel.video_main || 0, note: "video_targets 已发（发布端确认）" },
    { label: "光合视频", value: funnel.video_guanghe || 0, note: "已并入「光合发布」，不重复计" },
    { label: "搜推视频", value: funnel.video_soutui || 0, note: "video_targets 已发（发布端确认）" },
    { label: "图文待发布", value: funnel.ready || 0, note: "已出图，两边都没发（篇）" },
    { label: "视频未发布", value: funnel.video_backlog || 0, note: "一条视频三个坑位都没发（条）" },
    { label: "出图中", value: funnel.generating || 0, note: "图文排队 / 生成中（篇）" },
    { label: "需人工", value: funnel.attention || 0, note: "执行失败 + 搜推坑位已满（次）" },
  ];
  // 行名 → 明细接口的 bucket（点「出口」在新标签打开具体记录）
  const funnelKey = {
    "光合图文": "guanghe", "搜推图文": "soutui",
    "主图视频": "video_main", "光合视频": "video_guanghe", "搜推视频": "video_soutui",
    "图文待发布": "ready", "视频未发布": "video_backlog",
    "视频排队中": "video", "需人工": "attention",
  };

  let kpiHost = root.querySelector("[data-overview-kpis]");
  if (!kpiHost) {
    root.innerHTML = '<div class="grid cols-4" data-overview-kpis></div><div class="overview-details"></div>';
    kpiHost = root.querySelector("[data-overview-kpis]");
    kpiHost.after(createSoutuiOverview());
  }
  const details = root.querySelector(".overview-details");
  kpiHost.innerHTML = `
      <div class="card"><div class="kpi">
        <span class="kpi-label">今日成片产出</span>
        <div class="kpi-value">${fmt.n(kpi.produced_today)}<small>/ ${fmt.n(target)} 条</small></div>
        ${meter(progress)}
        <div class="kpi-foot">${trend(kpi.produced_today, kpi.produced_yesterday)} 较昨日 · 目标完成 ${fmt.pct(progress)}</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">今日发布 / 提交</span>
        <div class="kpi-value">${fmt.n(kpi.published_today)}<small>条</small></div>
        <div class="kpi-foot">${trend(kpi.published_today, kpi.published_yesterday)} 较昨日 · 待发布 ${fmt.n(counts.ready || 0)} 条</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">单条合格成片综合成本</span>
        <div class="kpi-value">${kpi.unit_cost ? fmt.money(kpi.unit_cost) : "—"}</div>
        ${meter(budgetRatio, budgetRatio > 0.8 ? "warn" : "")}
        <div class="kpi-foot">今日模型费 ${fmt.money(kpi.cost_today)} / 预算 ${fmt.money(kpi.budget)}（${fmt.pct(budgetRatio)}）</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">查重拦截率</span>
        <div class="kpi-value">${fmt.pct(kpi.block_rate, 1)}</div>
        <div class="kpi-foot">今日预检 ${fmt.n(kpi.checks_today)} 条 · 需处理 ${fmt.n(kpi.attention)} 条</div>
      </div></div>
  `;
  details.innerHTML = `
    <div class="grid split">
      <section class="card">
        <div class="card-head">
          <div><h3>内容产出分层</h3><p>按出口统计：光合图文 / 搜推图文 / 待发布 / 出图中 / 需人工</p></div>
          <span class="chip plain">${esc(data.today)}</span>
        </div>
        ${table([
          { label: "出口", render: (row) => `<a class="strong" target="_blank" rel="noopener" href="/api/funnel/detail?bucket=${encodeURIComponent(funnelKey[row.label] || "")}&limit=500">${esc(row.label)}</a>` },
          { label: "篇数", align: "right", render: (row) => fmt.n(row.value) },
          { label: "占比", align: "right", render: (row) => fmt.pct(row.value / funnelTotal, 1) },
          { label: "说明", render: (row) => esc(row.note) },
          { label: "占比条", align: "right", render: (row) => meter(row.value / funnelTotal) },
          { label: " ", align: "right", render: () => "" },
        ], funnelRows, { onEmpty: "还没有买家秀记录。" })}
        <div class="card-foot">光合与搜推各自独立计数，同一篇两边都发过会各记一次；「待发布」只算已出图且两边都没发的。</div>
      </section>

      <section class="card">
        <div class="card-head"><div><h3>生产队列</h3><p>点任意一行直接跳到对应任务列表处理</p></div></div>
        <div class="card-body">
          ${queueRows(counts)}
          <div class="mt-12 hint">待处理合计 ${fmt.n(kpi.attention)} 条（需人工处理）· 待确认积分 ${fmt.n(counts.credit_required || 0)} 条 · 待发布 ${fmt.n(counts.ready || 0)} 条 · 已发布累计 ${fmt.n(counts.published || 0)} 条</div>
          <div class="inline-actions mt-12">
            <button class="btn btn-sm" data-goto="tasks">查看全部任务</button>
            <button class="btn btn-sm" data-goto="tasks">待发布与频控</button>
          </div>
        </div>
      </section>
    </div>

    <div class="grid cols-2">
      <section class="card">
        <div class="card-head">
          <div><h3>近 7 日产能</h3><p>成片产出 / 发布 / 查重拦截</p></div>
          <div class="legend">
            <span><i style="background:#4f46e5"></i>成片</span>
            <span><i style="background:#0d9488"></i>发布</span>
            <span><i style="background:#ef4444"></i>拦截</span>
          </div>
        </div>
        <div class="card-body">
          ${sparkline(history.map((row) => row.produced))}
          ${table([
            { label: "日期", render: (row) => `<span class="mono">${esc(row.date)}</span>` },
            { label: "成片", align: "right", render: (row) => fmt.n(row.produced) },
            { label: "发布", align: "right", render: (row) => fmt.n(row.published) },
            { label: "拦截", align: "right", render: (row) => row.blocked ? `<span class="trend down">${row.blocked}</span>` : "0" },
            { label: "模型费", align: "right", render: (row) => fmt.money(row.cost) },
          ], history.slice().reverse())}
        </div>
      </section>

      <section class="card">
        <div class="card-head">
          <div><h3>通道健康</h3><p>协议层 / 页面自动化 / 官方读取</p></div>
          <span class="chip ${kpi.rpa_online ? "pass" : "block"}">${kpi.rpa_online ? "扩展已连接" : "扩展未连接"}</span>
        </div>
        <div class="card-body">
          ${(data.channels?.shops || []).map((shop) => `
            <div class="list-row" style="padding:10px 0">
              <div class="grow">
                <div class="strong">${esc(shop.label)}</div>
                <div class="sub">本小时通道切换 ${esc(shop.switches_hour)} 次${shop.suspended ? ` · 已挂起：${esc(shop.suspend_reason || "")}` : ""}</div>
              </div>
              <div class="gap-8">
                ${Object.entries(shop.channels || {}).map(([code, info]) => `
                  <span class="chip ${esc(info.state)}" title="${esc(info.reason || "")}">${esc(CHANNEL[code] || code)} ${esc(info.state)}</span>`).join("")}
              </div>
            </div>`).join("") || '<div class="empty-row">还没有登记店铺</div>'}
          <div class="inline-actions mt-12">
            <button class="btn btn-sm" data-goto="channels">通道与风控</button>
            <button class="btn btn-sm" data-goto="readiness">准入检查</button>
          </div>
        </div>
      </section>
    </div>

    <div class="grid split">
      <section class="card">
        <div class="card-head">
          <div><h3>最近任务</h3><p>点击查看素材来源、查重记录与执行日志</p></div>
          <button class="btn btn-sm" data-goto="tasks">全部任务</button>
        </div>
        <div class="list">
          ${(data.recent || []).map((row) => `
            <div class="list-row link-row" data-task="${esc(row.id)}">
              ${row.status === "published" || row.status === "submitted" ? "" : ""}
              <div class="grow">
                <div class="truncate strong">${esc(String(row.title || row.product_id).slice(0, 52))}</div>
                <div class="sub">${esc(row.product_id)} · ${esc(row.style_code || "—")} · ${esc(MODULE[row.module] || row.module)} · ${esc(POSITION[row.position_type] || row.position_type)}</div>
              </div>
              ${statusChip(row.status, row.status_label)}
              <span class="sub nowrap">${esc(fmt.ago(row.updated_at))}</span>
            </div>`).join("") || '<div class="empty-row">还没有任务</div>'}
        </div>
      </section>

      <section class="card">
        <div class="card-head">
          <div><h3>告警与阻断</h3><p>安全停止 / 连续失败 / 风控页面</p></div>
          <button class="btn btn-sm" data-act="ack-all">全部已读</button>
        </div>
        <div class="list">
          ${(data.alerts || []).map((row) => `
            <div class="list-row">
              <span class="chip ${row.level === "critical" ? "block" : row.level === "warning" ? "warn" : "pass"}">${esc(row.level === "critical" ? "严重" : row.level === "warning" ? "预警" : "提示")}</span>
              <div class="grow"><div class="truncate">${esc(row.message)}</div>
                <div class="sub">${esc(fmt.time(row.created_at))}</div></div>
            </div>`).join("") || '<div class="empty-row">没有未处理告警</div>'}
        </div>
      </section>
    </div>
  `;

  details.querySelectorAll("[data-goto]").forEach((button) => {
    button.addEventListener("click", () => {
      window.location.hash = `#${button.dataset.goto}`;
    });
  });
  details.querySelectorAll("[data-queue]").forEach((button) => {
    button.addEventListener("click", () => {
      sessionStorage.setItem("contentops.taskPreset", button.dataset.queue || "{}");
      window.location.hash = "#tasks";
    });
  });
  details.querySelectorAll("[data-task]").forEach((row) => {
    row.addEventListener("click", () => openTask(row.dataset.task, { onChange: ctx.refreshShell }));
  });
  const ack = details.querySelector('[data-act="ack-all"]');
  if (ack) {
    ack.addEventListener("click", async () => {
      await ws.ackAll();
      ctx.reload();
    });
  }
}
