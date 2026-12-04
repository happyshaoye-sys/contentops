// 素材中心：L1–L4 素材获取降级链、缺素材队列、浏览器扩展采集归档与素材资产台账。
import { ws } from "../api.js";
import {
  LEVEL, POSITION, chip, esc, fmt, guard, moduleChip, statusChip, table, toast,
} from "../ui.js";
import { openTask } from "./taskDetail.js";

// 各级别对应的获取手段说明（与 contentops/const.py 的 SOURCE_LEVELS 一一对应）
const MEANS = {
  L1: "增强接口 taobao.item.get.pro · 需企业实名认证且开发者评分 ≥ 80",
  L2: "基础接口 taobao.item.seller.get · 主图与详情图兜底读取",
  L3: "浏览器扩展页面采集 · 商品页主图与详情图直推中台",
  L4: "本机素材目录人工补充 · data/materials/<店铺>/ 手工放入",
};
const LEVEL_CODES = ["L1", "L2", "L3", "L4"];

// 视图局部状态：来源级别筛选（本地过滤，不重新请求接口）与提交中标记
const view = { level: "all", busy: false, data: null };

export async function render(root, ctx) {
  view.data = await ws.materials();
  paint(root, ctx);
}

function paint(root, ctx) {
  const data = view.data || {};
  const all = Array.isArray(data.assets) ? data.assets : [];
  const assets = shopScoped(all, ctx.state.shop);
  const missing = Array.isArray(data.missing) ? data.missing : [];
  const browser = Array.isArray(data.browser) ? data.browser : [];
  const chain = chainRows(data.source_levels);
  const shopLabels = new Map(
    (Array.isArray(data.shops) ? data.shops : []).map((shop) => [shop.shop_id, shop.label]),
  );

  // KPI 口径来自 levels（全量计数，不受 200 条资产列表与店铺筛选影响）
  const levelTotals = {};
  (Array.isArray(data.levels) ? data.levels : []).forEach((row) => {
    levelTotals[row.source_level] = (levelTotals[row.source_level] || 0) + (Number(row.total) || 0);
  });
  const total = Object.values(levelTotals).reduce((sum, value) => sum + value, 0);
  const official = (levelTotals.L1 || 0) + (levelTotals.L2 || 0);
  const covered = (Array.isArray(data.coverage) ? data.coverage : [])
    .reduce((sum, row) => sum + (Number(row.products) || 0), 0);

  const assetCounts = {};
  assets.forEach((row) => { assetCounts[row.source_level] = (assetCounts[row.source_level] || 0) + 1; });
  const segments = [
    { code: "all", label: "全部", count: assets.length },
    ...LEVEL_CODES.map((code) => ({ code, label: code, count: assetCounts[code] || 0 })),
  ];
  const shown = levelScoped(assets);

  root.innerHTML = `
    <div class="card">
      <div class="card-body">
        <div class="toolbar">
          <div class="segmented" id="level-filter">
            ${segments.map((segment) => `<button type="button" data-level="${segment.code}" class="${view.level === segment.code ? "on" : ""}">
              ${esc(segment.label)}<span class="count">${fmt.n(segment.count)}</span></button>`).join("")}
          </div>
          <div class="spacer"></div>
          <span class="hint">扩展与官方接口的素材都会归档到 data/materials/&lt;店铺&gt;/；级别筛选与下方计数只针对资产列表，KPI 为全量统计。</span>
        </div>
      </div>
    </div>

    <div class="grid cols-4">
      <div class="card"><div class="kpi">
        <span class="kpi-label">素材资产总数</span>
        <div class="kpi-value">${fmt.n(total)}<small>条</small></div>
        <div class="kpi-foot">款号映射覆盖 ${fmt.n(covered)} 个商品</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">L1 / L2 官方接口占比</span>
        <div class="kpi-value">${fmt.pct(total ? official / total : 0)}</div>
        <div class="kpi-foot">L1 ${fmt.n(levelTotals.L1 || 0)} 条 · L2 ${fmt.n(levelTotals.L2 || 0)} 条</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">L3 页面采集</span>
        <div class="kpi-value">${fmt.n(levelTotals.L3 || 0)}<small>条</small></div>
        <div class="kpi-foot">扩展已归档 ${fmt.n(browser.length)} 个商品页</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">L4 人工补充</span>
        <div class="kpi-value">${fmt.n(levelTotals.L4 || 0)}<small>条</small></div>
        <div class="kpi-foot">本机素材目录放入后自动归档</div>
      </div></div>
    </div>

    <div class="grid split">
      <div class="card">
        <div class="card-head">
          <div><h3>素材获取降级链</h3><p>L1 → L4 逐级降级，上一级不可用时自动切换</p></div>
        </div>
        <div class="card-body tight">
          ${table([
            { label: "级别", render: (row) => `<span class="strong">${esc(row.code)}</span><br><span class="hint">${esc(row.label)}</span>` },
            { label: "可用性", render: (row) => (levelTotals[row.code] ? chip("published", "可用") : chip("plain", "待用")) },
            { label: "条数", align: "right", render: (row) => fmt.n(levelTotals[row.code] || 0) },
            { label: "获取手段", render: (row) => `<span class="hint">${esc(row.mean || "—")}</span>` },
          ], chain, { onEmpty: "接口未返回来源级别定义。" })}
        </div>
        <div class="card-foot">L1/L2 需开放平台授权，L3 依赖浏览器扩展在线，L4 为人工兜底；缺素材任务会落到右侧队列。</div>
      </div>

      <div class="card">
        <div class="card-head">
          <div><h3>缺素材队列</h3><p>素材缺失或不足导致失败的任务</p></div>
          <span class="chip pending">${fmt.n(missing.length)} 条</span>
        </div>
        ${missing.length ? `<div class="list">${missing.map((row) => `
          <div class="list-row">
            <div class="grow">
              <div class="strong mono">${esc(row.product_id || "—")}</div>
              <div class="sub">${esc(row.style_code || "—")} · ${moduleChip(row.module)} ${esc(POSITION[row.position_type] || row.position_type || "—")}</div>
              <div class="sub truncate" title="${esc(row.notes || "")}">${esc(row.notes || "缺少可用素材")}</div>
              <div class="sub">${esc(fmt.ago(row.updated_at))}</div>
            </div>
            ${statusChip(row.status)}
            <div class="inline-actions">
              <button class="btn btn-sm" data-act="collect" data-id="${esc(row.id)}">采集素材</button>
              <button class="btn btn-sm" data-act="retry" data-id="${esc(row.id)}">重新排队</button>
            </div>
          </div>`).join("")}</div>`
      : '<div class="empty-row">暂无缺素材任务：素材读取失败或数量不足的任务会进入这里。点「采集素材」会让浏览器扩展打开商品页抓主图，采到后自动重新排队。</div>'}
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <div><h3>浏览器已采集</h3><p>来自扩展 L3 通道的商品页素材归档</p></div>
        <span class="chip plain">${fmt.n(browser.length)} 个商品页</span>
      </div>
      ${table([
        { label: "店铺", render: (row) => esc(shopLabels.get(row.shop_id) || row.shop_id || "—") },
        { label: "商品", render: (row) => `<span class="strong mono">${esc(row.product_id || "—")}</span>` },
        { label: "标题", render: (row) => `<span class="dim" title="${esc(row.title || "")}">${esc(String(row.title || "—").slice(0, 40))}</span>` },
        { label: "采集数量", align: "right", render: (row) => `${fmt.n(row.count)} 张` },
        { label: "采集时间", render: (row) => `<span class="dim">${esc(fmt.time(row.captured_at))}</span>` },
      ], browser, { onEmpty: "还没有扩展采集记录：在集团店浏览器打开商品页，用扩展采集一次即可归档。" })}
      <div class="card-foot">L3 通道由浏览器扩展 product-page-extension 直推，落盘到 data/browser-materials/。</div>
    </div>

    <div class="card">
      <div class="card-head">
        <div><h3>素材资产</h3><p>按创建时间倒序，最多展示 200 条；点击行打开任务详情</p></div>
        <span class="hint" id="asset-count">当前筛选 ${fmt.n(shown.length)} 条</span>
      </div>
      <div class="card-body tight" id="asset-host">
        ${assetTable(shown, shopLabels)}
      </div>
    </div>
  `;

  const host = root.querySelector("#asset-host");
  const counter = root.querySelector("#asset-count");
  root.querySelector("#level-filter").addEventListener("click", (event) => {
    const button = event.target.closest("[data-level]");
    if (!button) return;
    view.level = button.dataset.level;
    root.querySelectorAll("#level-filter [data-level]").forEach((node) => {
      node.classList.toggle("on", node.dataset.level === view.level);
    });
    const visible = levelScoped(assets);
    host.innerHTML = assetTable(visible, shopLabels);
    counter.textContent = `当前筛选 ${fmt.n(visible.length)} 条`;
  });

  guard(root, async (action, data2) => {
    if (view.busy) return;
    view.busy = true;
    try {
      if (action === "retry") {
        await ws.retryTask(data2.id);
        toast("已重新排队", "ok");
        await ctx.reload();
      } else if (action === "collect") {
        const result = await ws.taskCollect(data2.id);
        toast(result.message || "已派浏览器采集素材，采到后会自动重新排队", "ok");
        await ctx.reload();
      } else if (action === "open-asset") {
        await openTask(data2.id, { onChange: ctx.refreshShell });
      }
    } finally {
      view.busy = false;
    }
  });
}

function assetTable(rows, shopLabels) {
  return table([
    { label: "类型", render: (row) => chip("plain", row.asset_type || "—") },
    { label: "来源级别", render: (row) => `<span class="hint">${esc(LEVEL[row.source_level] || row.source_level || "—")}</span>` },
    {
      label: "引用",
      render: (row) => `<span class="mono" title="${esc(row.reference || "")}">${esc(truncate(row.reference, 44))}</span>`,
    },
    {
      label: "商品",
      render: (row) => `<div class="strong">${esc(String(row.title || row.product_id || "—").slice(0, 28))}</div>
        <div class="hint mono">${esc(row.product_id || "—")} · ${esc(row.style_code || "—")}</div>`,
    },
    { label: "店铺", render: (row) => esc(shopLabels.get(row.shop_id) || row.shop_id || "—") },
    { label: "大小", align: "right", render: (row) => bytesText(row.bytes) },
    { label: "创建时间", render: (row) => `<span class="dim">${esc(fmt.time(row.created_at))}</span>` },
  ], rows, {
    rowClass: () => "link-row",
    rowAttrs: (row) => `data-act="open-asset" data-id="${esc(row.task_id)}"`,
    onEmpty: "当前筛选下暂无素材资产：先在生产任务里读取商品素材，或用浏览器扩展采集一次商品页。",
  });
}

function shopScoped(rows, shop) {
  return shop ? rows.filter((row) => row.shop_id === shop) : rows;
}

function levelScoped(rows) {
  return view.level === "all" ? rows : rows.filter((row) => row.source_level === view.level);
}

function chainRows(sourceLevels) {
  const list = Array.isArray(sourceLevels) && sourceLevels.length
    ? sourceLevels
    : Object.entries(LEVEL).filter(([code]) => code.startsWith("L")).map(([code, label]) => ({ code, label }));
  return list.map((row) => ({
    code: row.code,
    label: row.label || LEVEL[row.code] || row.code,
    mean: MEANS[row.code] || "",
  }));
}

function truncate(value, max) {
  const text = String(value ?? "");
  return text.length > max ? `…${text.slice(-max)}` : text;
}

function bytesText(value) {
  const size = Number(value) || 0;
  if (!size) return '<span class="dim">—</span>';
  if (size >= 1048576) return `${(size / 1048576).toFixed(1)} MB`;
  return `${Math.round(size / 1024)} KB`;
}
