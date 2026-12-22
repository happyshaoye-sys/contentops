// 生产任务：**视频成片任务**的状态机视图（tasks 表）、快速建单、变体轨道与位置规格。
// 注意：买家秀图文/搜推/光合/主图视频走的是 buyershow_posts + rpa_queue，不在这张表里，
// 所以本页数字只反映"视频成片任务"，跟横幅里的全局待处理数不是一回事（横幅已按来源拆开）。
// 2026-12-04：原「发布中心」页并入本页——待发布（ready）任务、频控台账、RPA 队列、买家秀待办都在下面。
import { ws } from "../api.js";
import {
  GENERATOR, MODULE, POSITION, chip, confirmAction, esc, fmt, guard, modal, notice, shiftRange,
  statusChip, table, toast,
} from "../ui.js";
import { openTask } from "./taskDetail.js";

const filter = { status: "all", module: "", position: "", q: "" };
let cache = { tasks: [], counts: {}, shops: [], positionTargets: {} };
// 内容中心批量发布：勾选的任务 ID（跨刷新保留）
const picked = new Set();

export async function render(root, ctx) {
  const { state } = ctx;
  // 其它视图（总览/发布中心/五大模块）跳过来时带的预设筛选
  try {
    const preset = JSON.parse(sessionStorage.getItem("contentops.taskPreset") || "null");
    if (preset && typeof preset === "object") {
      if (preset.status) filter.status = preset.status;
      if (preset.module) filter.module = preset.module;
      if (preset.position) filter.position = preset.position;
      if (preset.q) filter.q = preset.q;
      sessionStorage.removeItem("contentops.taskPreset");
    }
  } catch { /* 忽略损坏的预设 */ }
  const query = new URLSearchParams();
  if (filter.status === "active") query.set("status", "active");
  else if (filter.status === "attention") query.set("status", "attention");
  else if (filter.status !== "all") query.set("status", filter.status);
  if (filter.module) query.set("module", filter.module);
  if (filter.position) query.set("position", filter.position);
  if (state.shop) query.set("shop", state.shop);
  if (filter.q) query.set("q", filter.q);
  const data = await ws.tasks(`?${query.toString()}`);
  // 待发布与频控（原「发布中心」）：同一张 tasks 表，合到本页显示
  let publish = { ready: [], queue: [], quotas: [], rpa_online: false, density: 0 };
  let todo = [];
  try { publish = await ws.publishes(); } catch { /* 老后端没有就跳过 */ }
  try { todo = (await ws.buyershowTodo()).posts || []; } catch { todo = []; }
  cache = {
    ...data,
    publish,
    buyershowTodo: todo,
    positionTargets: data.position_targets || {},
    materialModules: data.material_modules || [],
    batchModules: data.batch_modules || [],
  };
  paint(root, ctx);
}

/** 「待发布与频控」：原「发布中心」页并入这里（同一张 tasks 表，状态机 + 发布动作在一页） */
function publishCard() {
  const publish = cache.publish || {};
  const ready = Array.isArray(publish.ready) ? publish.ready : [];
  const queue = Array.isArray(publish.queue) ? publish.queue : [];
  const quotas = Array.isArray(publish.quotas) ? publish.quotas : [];
  const todo = Array.isArray(cache.buyershowTodo) ? cache.buyershowTodo : [];
  return `
    <div class="card">
      <div class="card-head">
        <div>
          <h3>待发布与频控</h3>
          <p>检查通过的成片任务可自选 RPA（页面自动化）或协议层提交；超过商品×位置上限会被阻断</p>
        </div>
        <div class="toolbar">
          <span class="chip ${publish.rpa_online ? "published" : "block"}">
            扩展${publish.rpa_online ? "在线" : "离线"}</span>
          <span class="hint">RPA 队列 ${fmt.n(queue.length)} 条 ·
            当前小时发布 ${fmt.n(publish.density || 0)} 条</span>
          ${ready.length ? `<button class="btn btn-primary btn-sm" data-act="publish-all-rpa"
            data-count="${fmt.n(ready.length)}">全部走 RPA（${fmt.n(ready.length)}）</button>` : ""}
          <button class="btn btn-sm" data-act="refresh-publish">刷新</button>
        </div>
      </div>
      ${table([
        { label: "标题", render: (row) => `<div class="strong">${esc(String(row.title || row.product_id || "—").slice(0, 34))}</div>
            <div class="hint mono">${esc(row.product_id || "")}${row.style_code ? ` · ${esc(row.style_code)}` : ""}</div>` },
        { label: "位置", render: (row) => esc(POSITION[row.position_type] || row.position_type || "—") },
        { label: "文案", render: (row) => `<span class="hint" title="${esc(row.caption || "")}">${esc(String(row.caption || "—").slice(0, 40))}</span>` },
        { label: "重复率", align: "right", render: (row) => (row.similarity == null ? '<span class="dim">—</span>'
            : `<span class="trend ${row.check_result === "block" ? "down" : row.check_result === "warn" ? "flat" : "up"}">${fmt.pct(row.similarity, 1)}</span>`) },
        { label: "成片", render: (row) => (row.has_output ? '<span class="chip plain">可预览</span>' : '<span class="dim">—</span>') },
        {
          label: "",
          align: "right",
          render: (row) => `<div class="inline-actions">
            <button class="btn btn-primary btn-sm" data-act="publish-rpa" data-id="${esc(row.id)}">走 RPA</button>
            <button class="btn btn-sm" data-act="publish-protocol" data-id="${esc(row.id)}">走协议层</button>
            <button class="btn btn-sm" data-act="open" data-id="${esc(row.id)}">详情</button>
          </div>`,
        },
      ], ready, { onEmpty: "没有待发布的成片任务：任务出片并检查通过后会自动出现在这里（状态 ready）。" })}
      <div class="card-body">
        <div class="section-label">频控台账（今日 商品 × 位置）</div>
        ${table([
          { label: "商品", render: (row) => `<span class="mono">${esc(row.product_id || "—")}</span>` },
          { label: "位置", render: (row) => esc(POSITION[row.position_type] || row.position_type || "—") },
          { label: "已提交", align: "right", render: (row) => fmt.n(row.total) },
        ], quotas, { onEmpty: "今天还没有提交记录。" })}

        <div class="section-label mt-12">RPA 队列（等待浏览器扩展领取）</div>
        ${table([
          { label: "动作", render: (row) => esc(row.action_label || row.action) },
          { label: "对象", render: (row) => esc(String(row.target || "").slice(0, 40)) },
          { label: "状态", render: (row) => chip(row.status === "claimed" ? "publishing" : "ready",
            row.status === "claimed" ? `已被 ${row.claimed_by || "扩展"} 领取` : "等待领取") },
          { label: "入队", render: (row) => `<span class="dim">${esc(fmt.ago(row.created_at))}</span>` },
        ], queue, { onEmpty: "队列为空：扩展在线且没有排队任务。" })}

        <div class="section-label mt-12">买家秀待办（图已进图片空间，等人工发布）</div>
        ${table([
          { label: "商品", render: (row) => `<span class="mono">${esc(row.product_id)}</span>` },
          { label: "篇", render: (row) => `第 ${fmt.n(row.idx)} 篇` },
          { label: "关键词", render: (row) => `<span class="mono hint">${esc(row.space_keyword || "—")}</span>` },
          {
            label: "",
            align: "right",
            render: (row) => `<a class="btn btn-sm" href="#imagegen">去生图中心处理</a>`,
          },
        ], todo, { onEmpty: "没有待发布的图：在「生图中心」开一批并提交审核后，图会自动传到图片空间并出现在这里。" })}
      </div>
    </div>`;
}

function counts() {
  const source = cache.counts || {};
  const total = Object.values(source).reduce((sum, value) => sum + value, 0);
  // 需处理要和后端 `status=attention` 的筛选口径一致（含 unknown），否则卡片数字会小于点进去的条数
  const attention = (source.needs_attention || 0) + (source.failed || 0)
    + (source.circuit_open || 0) + (source.unknown || 0);
  const queue = (source.pending || 0) + (source.fetching || 0) + (source.generating || 0);
  const review = source.review || 0;
  const ready = source.ready || 0;
  const done = (source.published || 0) + (source.submitted || 0) + (source.publishing || 0);
  const closed = (source.cancelled || 0) + (source.removed || 0);
  // 兜底：各状态里有但上面没归类的，别让"全部"和分项对不上
  const other = Math.max(0, total - attention - queue - review - ready - done - closed);
  return { total, attention, queue, review, ready, done, closed, other, source };
}

function paint(root, ctx) {
  const { total, attention, queue, review, ready, done, closed, other, source } = counts();
  // 分段必须能加回"全部"：以前漏了「已取消」（1 条），23 = 15+4+3 只有 22，看着像算错
  const segments = [
    { code: "all", label: "全部", count: total },
    { code: "active", label: "进行中", count: queue + review + ready },
    { code: "attention", label: "需处理", count: attention },
    { code: "generating", label: "生成中", count: source.generating || 0 },
    { code: "review", label: "待检查", count: review },
    { code: "ready", label: "待发布", count: ready },
    { code: "published", label: "已发布", count: done },
    { code: "cancelled", label: "已取消", count: closed },
    ...(other ? [{ code: "unknown", label: "其它", count: other }] : []),
  ];

  root.innerHTML = `
    ${notice(`本页只统计「<strong>视频成片任务</strong>」（${esc("tasks")} 表，内容中心/搜推视频那条链路）。
      买家秀图文、搜推图文、光合发布、主图视频走的是买家秀与 RPA 队列，不在这里，
      请到「买家秀」或「内容任务」页查看——顶部横幅里的待处理数是这两边的合计。`)}
    <div class="grid cols-4">
      <div class="card"><div class="kpi">
        <span class="kpi-label">任务总数</span>
        <div class="kpi-value">${fmt.n(total)}<small>条</small></div>
        <div class="kpi-foot">在队列 ${fmt.n(queue)} · 待检查 ${fmt.n(review)} · 待发布 ${fmt.n(ready)}
          · 已取消 ${fmt.n(closed)}</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">需人工处理</span>
        <div class="kpi-value">${fmt.n(attention)}<small>条</small></div>
        <div class="kpi-foot">失败 ${fmt.n(source.failed || 0)} · 熔断 ${fmt.n(source.circuit_open || 0)} · 待核对 ${fmt.n(source.unknown || 0)}</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">待确认积分</span>
        <div class="kpi-value">${fmt.n(source.credit_required || 0)}<small>条</small></div>
        <div class="kpi-foot">即梦通道需人工确认报价后才会扣费生成</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">已提交 / 已发布</span>
        <div class="kpi-value">${fmt.n(done)}<small>条</small></div>
        <div class="kpi-foot">发布成功 ${fmt.n(source.published || 0)} · 待审核 ${fmt.n(source.submitted || 0)}</div>
      </div></div>
    </div>

    <div class="card">
      <div class="card-body">
        <div class="toolbar">
          <div class="segmented" id="task-status">
            ${segments.map((segment) => `<button type="button" data-status="${segment.code}" class="${filter.status === segment.code ? "on" : ""}">
              ${esc(segment.label)}<span class="count">${fmt.n(segment.count)}</span></button>`).join("")}
          </div>
          <div class="spacer"></div>
          <select id="task-module" style="width:150px">
            <option value="">全部模块</option>
            ${Object.entries(MODULE).map(([code, label]) => `<option value="${code}" ${filter.module === code ? "selected" : ""}>${esc(label)}</option>`).join("")}
          </select>
          <select id="task-position" style="width:132px">
            <option value="">全部位置</option>
            ${Object.entries(POSITION).filter(([code]) => code !== "all").map(([code, label]) => `<option value="${code}" ${filter.position === code ? "selected" : ""}>${esc(label)}</option>`).join("")}
          </select>
          <div class="search"><input id="task-search" type="text" placeholder="商品 ID / 款号 / 标题" value="${esc(filter.q)}"></div>
          <button class="btn btn-primary btn-sm" data-act="new">＋ 新建任务</button>
        </div>
      </div>
      ${contentBatchBar()}
      ${table([
        { label: "商品", render: productCell },
        { label: "模块 / 位置", render: (row) => `${chip("plain", MODULE[row.module] || row.module)}<br><span class="hint">${esc(POSITION[row.position_type] || row.position_type)} · ${esc(row.batch_id || "—")}</span>` },
        { label: "状态", render: (row) => statusChip(row.status, row.status_label) },
        { label: "生成通道", render: (row) => `${esc(GENERATOR[row.generator] || row.generator)}${row.ai_label ? '<br><span class="hint">含 AI 标识</span>' : ""}` },
        { label: "查重", render: (row) => row.similarity == null ? '<span class="dim">—</span>' : `<span class="${row.check_result === "block" ? "trend down" : row.check_result === "warn" ? "trend flat" : "trend up"}">${fmt.pct(row.similarity, 0)}</span>` },
        { label: "成片", render: (row) => row.has_output ? '<span class="chip plain">可预览</span>' : '<span class="dim">—</span>' },
        { label: "更新", render: (row) => `<span class="dim">${esc(fmt.ago(row.updated_at))}</span>` },
        { label: "", align: "right", render: (row) => `<button class="btn btn-sm" data-act="open" data-id="${esc(row.id)}">详情</button>` },
      ], cache.tasks, {
        onEmpty: filter.status === "all" && !filter.q ? "还没有任务。点右上角「新建生产任务」粘贴商品 ID 即可，默认配置会直接建单。" : "当前筛选下没有任务。",
      })}
    </div>

    ${publishCard()}
  `;

  root.querySelector("#task-status").addEventListener("click", (event) => {
    const button = event.target.closest("[data-status]");
    if (!button) return;
    filter.status = button.dataset.status;
    ctx.reload();
  });
  root.querySelector("#task-module").addEventListener("change", (event) => {
    filter.module = event.target.value;
    ctx.reload();
  });
  root.querySelector("#task-position").addEventListener("change", (event) => {
    filter.position = event.target.value;
    ctx.reload();
  });
  let timer = null;
  root.querySelector("#task-search").addEventListener("input", (event) => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      filter.q = event.target.value.trim();
      ctx.reload();
    }, 320);
  });
  guard(root, async (action, data) => {
    if (action === "open") await openTask(data.id, { onChange: ctx.refreshShell });
    if (action === "new") await openCreateTask({}, { shops: cache.shops, shop: ctx.state.shop, onDone: ctx.reload });
    if (action === "refresh-publish") await ctx.reload();
    if (action === "publish-rpa" || action === "publish-protocol") {
      const channel = action === "publish-rpa" ? "rpa" : "protocol";
      try {
        const result = await ws.publishTask(data.id, { channel });
        toast(result.message || `已按${channel === "rpa" ? "页面自动化" : "协议层"}提交发布`, "ok");
      } catch (error) {
        toast(error.message || "提交发布失败", "err");
      }
      await ctx.reload();
    }
    if (action === "publish-all-rpa") {
      const targets = (cache.publish || {}).ready || [];
      if (!targets.length) return;
      const ok = await confirmAction(
        `把 ${targets.length} 条待发布任务全部按 RPA 通道排队？频控已达上限的商品会被阻断并留在待发布。`,
        { okText: "全部提交" });
      if (!ok) return;
      let queued = 0;
      const blocked = [];
      for (const row of targets) {
        try {
          await ws.publishTask(row.id, { channel: "rpa" });
          queued += 1;
        } catch (error) {
          blocked.push(`${row.product_id} ${error.message}`);
        }
      }
      toast(blocked.length
        ? `已排队 ${queued} 条，${blocked.length} 条被阻断：${blocked[0]}`
        : `已排队 ${queued} 条，等待浏览器扩展领取`,
        blocked.length ? "warn" : "ok");
      await ctx.reload();
    }
  });

  // ---------------------------------------------------------- 内容中心批量发布
  const syncCount = () => {
    for (const id of ["batch-count", "batch-count-2"]) {
      const node = root.querySelector(`#${id}`);
      if (node) node.textContent = String(picked.size);
    }
  };
  root.querySelectorAll("[data-pick]").forEach((box) => {
    box.addEventListener("change", () => {
      if (box.checked) picked.add(box.dataset.pick);
      else picked.delete(box.dataset.pick);
      syncCount();
    });
  });
  // Shift+点击区间多选（2026-12-22）：和视频仓库那套一致
  shiftRange(root, "[data-pick]");
  root.querySelector('[data-act="batch-all"]')?.addEventListener("click", () => {
    (cache.tasks || []).filter((row) => row.module === "content").forEach((row) => picked.add(row.id));
    root.querySelectorAll("[data-pick]").forEach((box) => { box.checked = true; });
    syncCount();
  });
  root.querySelector('[data-act="batch-none"]')?.addEventListener("click", () => {
    picked.clear();
    root.querySelectorAll("[data-pick]").forEach((box) => { box.checked = false; });
    syncCount();
  });
  root.querySelector('[data-act="batch-dry"]')?.addEventListener("click", () => runBatch(ctx, true));
  root.querySelector('[data-act="batch-publish"]')?.addEventListener("click", () => runBatch(ctx, false));
  syncCount();
}

/** 批量把勾选的内容任务排进光合（dryRun=true 只自检不提交）。 */
async function runBatch(ctx, dryRun) {
  const ids = [...picked];
  if (!ids.length) {
    toast("先勾选要处理的内容任务", "warn");
    return;
  }
  if (!dryRun) {
    const ok = window.confirm(`确认真实发布选中的 ${ids.length} 条？\n\n`
      + "执行端会逐条在光合提交，发布后对外可见；建议先跑一次「批量自检」。");
    if (!ok) return;
  }
  try {
    const result = await ws.contentBatch({ task_ids: ids, dry_run: dryRun });
    toast(result.message || "已排队", "ok");
    picked.clear();
    ctx.reload();
  } catch (error) {
    toast(error.message || "批量排队失败", "err");
  }
}

/** 内容中心批量条：列出当前列表里的内容任务，勾选后批量自检/发布。 */
function contentBatchBar() {
  const rows = (cache.tasks || []).filter((row) => row.module === "content");
  if (!rows.length) return "";
  return `<div class="card" style="margin-bottom:12px">
    <div class="card-body">
      <div class="toolbar" style="gap:8px;flex-wrap:wrap">
        <strong>批量发到光合</strong>
        <span class="hint">执行端按顺序逐条处理（每条约 1–2 分钟）；先自检、确认无误再发布</span>
        <div class="spacer"></div>
        <button class="btn btn-sm" type="button" data-act="batch-all">全选</button>
        <button class="btn btn-sm" type="button" data-act="batch-none">清空</button>
        <button class="btn btn-sm" type="button" data-act="batch-dry">批量自检（<span id="batch-count">0</span>）</button>
        <button class="btn btn-primary btn-sm" type="button" data-act="batch-publish">批量发布（<span id="batch-count-2">0</span>）</button>
      </div>
      <div style="display:flex;flex-wrap:wrap;gap:8px;margin-top:10px">
        ${rows.map((row) => `<label class="chip plain" style="cursor:pointer;display:inline-flex;align-items:center">
          <input type="checkbox" data-pick="${esc(row.id)}" ${picked.has(row.id) ? "checked" : ""} style="margin-right:6px">
          <span class="mono">${esc(row.product_id)}</span>
          <span class="hint" style="margin-left:6px">${esc(row.status_label || row.status)}</span>
        </label>`).join("")}
      </div>
    </div>
  </div>`;
}

function productCell(row) {
  const thumb = row.has_cover
    ? `<img class="thumb" src="/api/tasks/${esc(row.id)}/cover.jpg" alt="">`
    : '<div class="thumb" style="display:grid;place-items:center;color:#b6bfd2">无图</div>';
  return `<div class="gap-8">${thumb}<div>
    <div class="strong">${esc(String(row.title || row.product_id).slice(0, 40))}</div>
    <div class="hint mono">${esc(row.product_id)} · ${esc(row.style_code || "—")}</div>
  </div></div>`;
}

// ---------------------------------------------------------------- 快速建单
const PRESET_KEY = "contentops.lastPreset";
const POSITION_HINT = {
  main: "主图视频 · 千牛基础素材",
  guangguang: "逛逛短视频 · 光合",
  micro_detail: "微详情 · 搜推素材（出包）",
  detail: "详情页短视频（出包）",
  subscription: "订阅视频（出包）",
};

function loadPreset(shops, shop) {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(PRESET_KEY) || "{}") || {}; } catch { saved = {}; }
  const shopIds = shops.map((item) => item.shop_id);
  return {
    shop_id: shopIds.includes(saved.shop_id) ? saved.shop_id : (shop || shopIds[0] || "local"),
    module: MODULE[saved.module] ? saved.module : "soutui",
    position_type: POSITION[saved.position_type] && saved.position_type !== "all" ? saved.position_type : "main",
    generator: GENERATOR[saved.generator] ? saved.generator : "template",
    count: Number(saved.count) >= 1 && Number(saved.count) <= 5 ? Number(saved.count) : 1,
    batch_id: "",
  };
}

export async function openCreateTask(preset = {}, { shops = [], shop = "", onDone } = {}) {
  const shopList = shops.length ? shops : [{ shop_id: "local", label: "本机默认店铺" }];
  const defaults = { ...loadPreset(shopList, shop), ...preset };
  const positions = Object.entries(POSITION).filter(([code]) => code !== "all");

  const body = modal.open({
    title: "新建生产任务",
    wide: true,
    body: `
      <label class="field">商品 ID / 商品链接（每行一个，最多 50 个）
        <textarea id="new-ids" rows="5" placeholder="直接粘贴，支持商品链接；Ctrl+Enter 立即创建"
          style="font-family:var(--mono)"></textarea>
        <small>素材永远取该商品的主图/详情图，下面选的「内容位置」只决定成片规格与发布去向。</small>
      </label>

      <div class="segmented" id="new-position" data-multi="1">
        ${positions.map(([code, label]) => `<button type="button" data-value="${code}"
          class="${defaults.position_type === code ? "on" : ""}">${esc(label)}</button>`).join("")}
      </div>
      <div class="hint" id="new-position-hint"></div>

      <div class="field-row three">
        <label class="field">生成通道<select id="new-generator">
          ${Object.entries(GENERATOR).map(([code, label]) => `<option value="${code}" ${defaults.generator === code ? "selected" : ""}>${esc(label)}</option>`).join("")}
        </select></label>
        <label class="field">每个商品建几条<select id="new-count">
          ${[1, 2, 3, 4, 5].map((value) => `<option value="${value}" ${defaults.count === value ? "selected" : ""}>${value} 条</option>`).join("")}
        </select></label>
        <label class="field">店铺<select id="new-shop">
          ${shopList.map((item) => `<option value="${esc(item.shop_id)}" ${defaults.shop_id === item.shop_id ? "selected" : ""}>${esc(item.label)}</option>`).join("")}
        </select></label>
      </div>

      <details>
        <summary class="hint" style="cursor:pointer">更多设置：批次 / 画幅 / 时长</summary>
        <div class="field-row three mt-12">
          <label class="field">画幅<select id="new-ratio">
            <option value="">按位置默认</option>
            ${["3:4", "1:1", "9:16", "16:9"].map((ratio) => `<option value="${ratio}">${ratio}</option>`).join("")}
          </select></label>
          <label class="field">目标时长（秒）<input id="new-duration" type="number" min="5" max="60" step="1" placeholder="按位置推荐值"></label>
          <label class="field">批次编码<input id="new-batch" type="text" maxlength="40" placeholder="留空自动生成"></label>
        </div>
        <p class="hint mt-8">业务模块由内容位置自动决定（逛逛/详情页→内容中心，主图/微详情→搜推素材，订阅→关注运营），不用再选。
          商机发现不产出素材，属于批量提报，在「内容任务」页处理。</p>
      </details>

      <div class="notice" id="new-summary"></div>
    `,
    footer: `<button class="btn" data-close-modal>取消</button>
             <button class="btn btn-primary" id="new-submit">创建任务（Ctrl+Enter）</button>`,
  });

  const state = { positions: [defaults.position_type], targets: cache.positionTargets || {} };
  const POSITION_MODULE = {
    guangguang: "content", detail: "content", main: "soutui", micro_detail: "soutui", subscription: "follow",
  };

  const summary = () => {
    const count = Number(document.getElementById("new-count").value) || 1;
    const generator = document.getElementById("new-generator").value;
    const perPosition = state.positions.map((code) => state.targets[code] || {});
    const hint = state.positions
      .map((code) => `${POSITION[code] || code} → ${(state.targets[code] || {}).label || "按位置默认"}`)
      .join("；");
    const modules = [...new Set(state.positions.map((code) => MODULE[POSITION_MODULE[code]] || "搜推素材运营"))];
    document.getElementById("new-position-hint").textContent = hint;
    const manual = perPosition.filter((target) => target.auto === false).length;
    document.getElementById("new-summary").innerHTML = [
      `将创建 <strong>${state.positions.length * count} 条</strong>（${state.positions.length} 个位置 × ${count} 条）`,
      `归类：<strong>${esc(modules.join(" / "))}</strong>`,
      `通道：<strong>${esc(GENERATOR[generator] || generator)}</strong>`,
      manual ? `<span class="chip warn">${manual} 个位置当前只出发布包</span>` : "",
    ].filter(Boolean).join(" · ");
  };

  document.getElementById("new-position").addEventListener("click", (event) => {
    const button = event.target.closest("[data-value]");
    if (!button) return;
    const code = button.dataset.value;
    const active = new Set(state.positions);
    if (active.has(code)) {
      if (active.size === 1) {
        toast("至少保留一个内容位置", "warn");
        return;
      }
      active.delete(code);
    } else {
      active.add(code);
    }
    state.positions = [...active];
    document.querySelectorAll("#new-position button").forEach((node) =>
      node.classList.toggle("on", state.positions.includes(node.dataset.value)));
    summary();
  });
  ["new-count", "new-generator"].forEach((id) =>
    document.getElementById(id).addEventListener("change", summary));
  summary();

  const submit = async () => {
    const productIds = document.getElementById("new-ids").value.trim();
    if (!productIds) {
      toast("先粘贴商品 ID 或链接", "warn");
      document.getElementById("new-ids").focus();
      return;
    }
    const button = document.getElementById("new-submit");
    button.disabled = true;
    try {
      const payload = {
        product_ids: productIds,
        shop_id: document.getElementById("new-shop").value,
        position_types: state.positions,
        // 模块由后端按每个内容位置推导，前端不再传，避免多位置被归到同一个模块
        generator: document.getElementById("new-generator").value,
        count: Number(document.getElementById("new-count").value),
        batch_id: document.getElementById("new-batch").value.trim(),
        ratio: document.getElementById("new-ratio").value,
        duration: document.getElementById("new-duration").value
          ? Number(document.getElementById("new-duration").value) : null,
      };
      const result = await ws.createTasks(payload);
      const created = result.created?.length || 0;
      if (!created && result.missing?.length) {
        const shown = result.missing.slice(0, 3).join("、");
        const more = result.missing.length > 3 ? ` 等 ${result.missing.length} 个` : "";
        toast(`创建 0 条：${shown}${more} 缺少款号映射。去「系统设置 → 导入款号映射」贴上 item_id,style_code 再重试。`, "err");
        button.disabled = false;
        return;
      }
      localStorage.setItem(PRESET_KEY, JSON.stringify({
        shop_id: payload.shop_id, module: payload.module, position_type: state.positions[0],
        generator: payload.generator, count: payload.count,
      }));
      toast(`已创建 ${created} 条${result.duplicates?.length ? `，${result.duplicates.length} 条重复跳过` : ""}`
        + `${result.missing?.length ? `，${result.missing.length} 个商品缺款号` : ""}`, "ok");
      if (result.message) toast(result.message, "warn");
      modal.close();
      if (onDone) await onDone();
    } catch (error) {
      toast(error.message || "创建失败", "err");
      button.disabled = false;
    }
  };

  document.getElementById("new-submit").addEventListener("click", submit);
  document.getElementById("new-ids").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      submit();
    }
  });
  body.closest(".modal").querySelectorAll("[data-close-modal]").forEach((node) =>
    node.addEventListener("click", () => modal.close()));
  document.getElementById("new-ids").focus();
}
