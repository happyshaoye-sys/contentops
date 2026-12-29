// 内容任务看板：成片 / 光合 / 搜推 / 主图视频 / 商机发现 五块看板的真实状态、准入进度与数据回流登记。
import { ws } from "../api.js";
import {
  POSITION, STATUS, bars, chip, confirmAction, drawer, esc, fmt, guard, meter, modal, notice, shiftRange,
  table, toast,
} from "../ui.js";

const VIEW = "modules";
// 不产出素材、只做批量提报/报名的模块（文档 5.4 / 5.5）
const BATCH_CODES = ["opportunity", "newproduct"];
// 状态分布的进度条配色：异常走红色、已发布走青色、生成中走橙色。
const KIND = {
  failed: "danger", needs_attention: "danger", circuit_open: "danger",
  published: "accent", submitted: "accent",
  generating: "warn", publishing: "warn", credit_required: "warn",
};

const wired = new WeakSet();
let cache = { modules: [], metrics: [], limits: {} };
let handler = null;
let reloadView = null;

export async function render(root, ctx) {
  const data = await ws.modules();
  if (!root.isConnected) return;
  reloadView = ctx.reload;
  cache = {
    modules: data.modules || [],
    metrics: data.metrics || [],
    limits: data.limits || {},
  };
  paint(root);
  handler = (action, target) => act(action, target, ctx);
  if (!wired.has(root)) {
    wired.add(root);
    guard(root, (action, target, event) => {
      if (root.querySelector("[data-view]")?.dataset.view !== VIEW) return undefined;
      return handler ? handler(action, target, event) : undefined;
    });
  }
}

function paint(root) {
  const { modules, metrics, limits } = cache;
  const safe = limits.product_daily_safe;
  const cap = limits.product_daily_cap;

  root.innerHTML = `
    <span hidden data-view="${VIEW}"></span>

    <div class="grid cols-3">
      ${modules.length
        ? modules.map((item) => moduleCard(item)).join("")
        : '<div class="card"><div class="empty-row">尚未返回模块定义。</div></div>'}
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>模块硬约束</h3>
          <p>来自系统设置，超出即阻断或进入人工复核</p>
        </div>
      </div>
      <div class="card-body">
        ${notice("以下是排期与发布的硬约束，调整入口在「系统设置 → 阈值与预算」，本节只读。"
          + "五块看板各读自己的事实表（成片/光合/搜推读买家秀，主图视频读任务队列，商机发现读提报台账），"
          + "同一篇帖子会先后出现在成片 → 光合 → 搜推，属于链路的不同环节。")}
        <dl class="kv mt-8">
          <dt>单品单位置</dt>
          <dd>${fmt.n(safe)} 条安全线、${fmt.n(cap)} 条硬上限；达到安全线继续放行并提示，超过硬上限阻断发布</dd>
          <dt>商机提报</dt>
          <dd>每日 ${fmt.n(limits.opportunity_quota)} 条配额，超出需次日补提</dd>
          <dt>关注触达</dt>
          <dd>同一人群 ${fmt.n(limits.follow_cooldown)} 天冷却，冷却期内不重复触达</dd>
        </dl>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>数据回流</h3>
          <p>按日期 / 店铺 / 内容位置登记线上表现，成本与效果按位置分层核算</p>
        </div>
        <button class="btn btn-primary btn-sm" type="button" data-act="metrics">登记回流数据</button>
      </div>
      ${table([
        { label: "日期", render: (row) => `<span class="mono">${esc(fmt.date(row.metric_date))}</span>` },
        { label: "店铺", render: (row) => esc(row.shop_id) },
        { label: "位置", render: (row) => esc(POSITION[row.position_type] || row.position_type) },
        { label: "发布", align: "right", render: (row) => fmt.n(row.published) },
        { label: "曝光", align: "right", render: (row) => fmt.n(row.views) },
        { label: "点击", align: "right", render: (row) => fmt.n(row.clicks) },
        { label: "互动", align: "right", render: (row) => fmt.n(row.interactions) },
        { label: "精选", align: "right", render: (row) => fmt.n(row.featured) },
        { label: "转化", align: "right", render: (row) => fmt.pct(row.conversion, 2) },
        { label: "成本", align: "right", render: (row) => fmt.money(row.cost) },
        { label: "来源", render: (row) => `<span class="hint">${esc(row.source || "—")}</span>` },
      ], metrics, { empty: "还没有回流数据。点右上角「登记回流数据」录入当日的曝光、点击与转化。" })}
    </div>
  `;
}

function moduleCard(item) {
  const counts = item.counts || {};
  const labels = item.labels || {};
  const total = Object.values(counts).reduce((sum, value) => sum + (Number(value) || 0), 0);
  const readiness = item.readiness;
  const blocked = (readiness && readiness.blocked) || [];
  const ratio = readiness && readiness.total ? Number(readiness.passed || 0) / readiness.total : 0;
  const rows = Object.entries(counts)
    .filter(([, value]) => Number(value) > 0)
    .sort((a, b) => Number(b[1]) - Number(a[1]))
    .map(([code, value]) => ({
      label: labels[code] || STATUS[code] || code, value: Number(value), kind: KIND[code] || "",
    }));
  const positions = (item.positions || []).map((row) => row.label).join(" · ");
  const batch = BATCH_CODES.includes(item.code);
  const link = item.link || {};

  return `
    <div class="card">
      <div class="card-head">
        <div>
          <h3>${esc(item.label)}</h3>
          <p class="mono">${esc(item.host || "—")}</p>
        </div>
        ${batch ? chip("pending", "批量提报") : chip("pass", "素材生产")}
      </div>
      <div class="card-body">
        ${batch ? `<div class="notice">不产出视频素材：走「接口读取清单 → 勾选商机 → 批量提报 → 回查审核」。
          读取与提报都直接调平台接口（商机列表 / 可提报商品 / item.report），中台负责候选、额度、去重与台账。</div>` : ""}
        <dl class="kv">
          <dt>${esc(item.today_label || "今日提交")}</dt><dd>${item.code === "opportunity"
            ? `${fmt.n(item.published_today)} 个 · ${fmt.n(item.published_today_items || 0)} 件`
            : `${fmt.n(item.published_today)} 条`}</dd>
          <dt>${item.code === "opportunity" ? "当前批总数" : "在册总数"}</dt><dd>${fmt.n(total)} 条</dd>
          <dt>口径</dt><dd class="hint">${esc(item.metric || "—")}</dd>
          ${positions ? `<dt>覆盖位置</dt><dd class="hint">${esc(positions)}</dd>` : ""}
        </dl>

        <div class="section-label mt-12">状态分布</div>
        ${item.code === "opportunity"
          ? '<div class="hint" style="margin-bottom:6px">状态分布按当前批统计；今日成功提报按今天的成功提报任务回执统计（同一商机可分多次提交）；执行日志是历次操作记录。</div>'
          : ""}
        ${rows.length ? bars(rows, { format: (value) => `${fmt.n(value)}` }) : '<div class="empty-row">该模块还没有记录。</div>'}

        ${readiness ? `
        <div class="section-label mt-12">准入进度</div>
        <div class="kpi-foot">
          ${fmt.n(readiness.passed)} / ${fmt.n(readiness.total)} 项已通过
          ${blocked.length ? chip("block", `未通过 ${fmt.n(blocked.length)} 项`) : chip("pass", "无阻塞项")}
        </div>
        ${meter(ratio, blocked.length ? "warn" : "")}` : ""}
      </div>
      <div class="card-foot">
        <div class="inline-actions">
          ${batch
            ? `<button class="btn btn-primary btn-sm" type="button" data-act="submit-panel"
                 data-module="${esc(item.code)}" data-label="${esc(item.label)}">打开提报面板</button>`
            : link.href
              ? `<a class="btn btn-sm" href="${esc(link.href)}">${esc(link.label || "查看明细")}</a>`
              : ""}
          ${readiness
            ? `<button class="btn btn-sm" type="button" data-act="readiness" data-module="${esc(item.code)}">准入检查</button>`
            : ""}
        </div>
      </div>
    </div>`;
}

function taskRow(row) {
  return `<div class="list-row">
    <div class="grow">
      <div class="truncate strong">${esc(String(row.title || row.product_id).slice(0, 40))}</div>
      <div class="sub mono">${esc(row.product_id)} · ${esc(POSITION[row.position_type] || row.position_type)} · ${esc(fmt.ago(row.updated_at))}</div>
    </div>
    ${chip(row.status, row.status_label || STATUS[row.status] || row.status)}
  </div>`;
}

async function peekModule(code, label) {
  drawer.open({
    title: `${label} · 最近任务`,
    subtitle: "读取中…",
    body: '<div class="skeleton" style="height:180px"></div>',
  });
  try {
    const data = await ws.tasks(`?module=${encodeURIComponent(code)}&limit=8`);
    const rows = data.tasks || [];
    drawer.open({
      title: `${label} · 最近任务`,
      subtitle: `最近更新的 ${fmt.n(rows.length)} 条任务`,
      body: `
        <div class="notice">这里只列出该模块最近更新的 8 条任务，批量筛选与操作在任务视图完成。</div>
        ${rows.length
          ? `<div class="list">${rows.map(taskRow).join("")}</div>`
          : '<div class="empty-row">该模块还没有任务。</div>'}
        <div class="inline-actions">
          <a class="btn btn-primary btn-sm" href="#tasks" data-goto-tasks>在任务视图查看全部</a>
        </div>
      `,
    });
    // 跳到任务视图时关闭速览抽屉，避免遮挡。
    drawer.body.querySelector("[data-goto-tasks]")?.addEventListener("click", () => drawer.close());
  } catch (error) {
    drawer.body.innerHTML = `<div class="notice danger">读取失败：${esc(error.message)}</div>`;
  }
}

async function openMetricsModal(ctx) {
  let shops = [];
  try {
    const data = await ws.shops();
    shops = data.shops || [];
  } catch {
    shops = [];
  }
  if (!shops.length) shops = [{ shop_id: "local", label: "本机默认店铺" }];
  const positions = Object.entries(POSITION).filter(([code]) => code !== "all");
  const today = new Date();
  const dateValue = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, "0")}-${String(today.getDate()).padStart(2, "0")}`;

  const body = modal.open({
    title: "登记回流数据",
    wide: true,
    body: `
      <div class="field-row three">
        <label class="field">日期<input id="mx-date" type="date" value="${esc(dateValue)}"></label>
        <label class="field">店铺<select id="mx-shop">
          ${shops.map((row) => `<option value="${esc(row.shop_id)}">${esc(row.label || row.shop_id)}</option>`).join("")}
        </select></label>
        <label class="field">内容位置<select id="mx-pos">
          ${positions.map(([code, label]) => `<option value="${esc(code)}" ${code === "main" ? "selected" : ""}>${esc(label)}</option>`).join("")}
        </select></label>
      </div>
      <div class="field-row three">
        <label class="field">发布数<input id="mx-published" type="number" min="0" step="1" value="0"></label>
        <label class="field">曝光<input id="mx-views" type="number" min="0" step="1" value="0"></label>
        <label class="field">点击<input id="mx-clicks" type="number" min="0" step="1" value="0"></label>
      </div>
      <div class="field-row three">
        <label class="field">互动<input id="mx-interactions" type="number" min="0" step="1" value="0"></label>
        <label class="field">精选<input id="mx-featured" type="number" min="0" step="1" value="0"></label>
        <label class="field">转化<input id="mx-conversion" type="number" min="0" step="0.01" value="0"><small>按 0–1 的小数填写，例如 0.03</small></label>
      </div>
      <div class="field-row">
        <label class="field">成本（元）<input id="mx-cost" type="number" min="0" step="0.01" value="0"></label>
        <label class="field">来源<input id="mx-source" type="text" maxlength="60" value="手工回流"></label>
      </div>
      <div class="notice">同一天 / 店铺 / 位置再次提交会覆盖旧记录，建议按线上后台口径逐日回填。</div>
    `,
    footer: `<button class="btn" type="button" data-close-modal>取消</button>
             <button class="btn btn-primary" type="button" id="mx-submit">提交</button>`,
  });

  body.closest(".modal").querySelectorAll("[data-close-modal]").forEach((node) =>
    node.addEventListener("click", () => modal.close()));

  document.getElementById("mx-submit").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    const count = (id) => Math.max(0, Math.trunc(Number(document.getElementById(id).value) || 0));
    const float = (id) => Math.max(0, Number(document.getElementById(id).value) || 0);
    const payload = {
      metric_date: document.getElementById("mx-date").value,
      shop_id: document.getElementById("mx-shop").value,
      position_type: document.getElementById("mx-pos").value,
      published: count("mx-published"),
      views: count("mx-views"),
      clicks: count("mx-clicks"),
      interactions: count("mx-interactions"),
      featured: count("mx-featured"),
      conversion: float("mx-conversion"),
      cost: float("mx-cost"),
      source: document.getElementById("mx-source").value.trim() || "手工回流",
    };
    if (!/^\d{4}-\d{2}-\d{2}$/.test(payload.metric_date)) {
      toast("请填写回流日期", "warn");
      return;
    }
    button.disabled = true;
    try {
      await ws.saveMetrics(payload);
      toast("回流数据已保存", "ok");
      modal.close();
      await ctx.reload();
    } catch (error) {
      toast(error.message || "保存失败", "err");
    } finally {
      button.disabled = false;
    }
  });
}

async function act(action, target, ctx) {
  if (action === "peek") {
    await peekModule(target.module, target.label || target.module);
    return;
  }
  if (action === "submit-panel") {
    await openSubmitPanel(target.module, target.label || target.module, ctx);
    return;
  }
  if (action === "readiness") {
    // 带上模块，准入检查页直接定位到该模块，避免落回默认的搜推素材
    sessionStorage.setItem("contentops.readinessModule", target.module || "soutui");
    window.location.hash = "#readiness";
    return;
  }
  if (action === "metrics") {
    await openMetricsModal(ctx);
  }
}

// ---------------------------------------------------------------- 批量提报面板
// 只显示「提报状态」：审核结果不再同步（平台侧自己看），所以 approved/rejected 一律显示为已提报
const SUBMIT_STATUS = {
  candidate: "候选", queued: "已排队", submitting: "提报中", submitted: "已提报",
  approved: "已提报", rejected: "已提报", needs_review: "需人工核对", failed: "失败",
};
const STATUS_CLASS = {
  candidate: "pending", queued: "ready", submitting: "publishing", submitted: "submitted",
  approved: "submitted", rejected: "submitted", needs_review: "warn", failed: "failed",
};
const STATUS_HINT = {
  candidate: "待提报：勾选后可提交",
  queued: "已进队列，等集团店浏览器里的扩展来领取",
  submitting: "扩展正在调用平台接口",
  submitted: "已提交给平台",
  approved: "已提交给平台",
  rejected: "已提交给平台",
  needs_review: "结果不明，需人工在平台核对",
  failed: "执行失败，可重新勾选再提",
};

// 提报类模块在集团店浏览器里执行，默认落到「真实店铺」而不是本机默认店铺 local
function batchShop(ctx) {
  if (ctx.state.shop) return ctx.state.shop;
  const shops = (ctx.state.overview && ctx.state.overview.shops) || [];
  const real = shops.find((row) => row.shop_id && row.shop_id !== "local");
  return (real && real.shop_id) || "local";
}

async function openSubmitPanel(module, label, ctx) {
  if (!ctx.state.shop && !ctx.state.overview) await ctx.refreshShell();
  const shop = batchShop(ctx);
  const selected = new Set();
  let pollTimer = null;
  let keywordTimer = null;
  // 商机清单的读取条件：排序 / 页数 / 关键词（关键词同时用于页面搜索和下面的表格筛选）
  let sortBy = "";
  let pages = 0;
  let readProducts = null;
  let keyword = null;
  // 2026-12-29 运营：「筛选出来这么多但是能用的不多，加一道门槛，只显示能提报的商机趋势」——
  // 默认只看「可提报 > 0」的商机；取消勾选可看全部（含无商品的）。
  let onlyMatched = true;
  const manualCounts = {};   // 运营手填的「本次提报件数」，key=submission_id
  // 打开面板不展示上一次的历史台账：必须手动点「接口读取清单」重新读一遍
  let loaded = false;
  const panel = drawer.open({title: `${label} · 提报面板`, subtitle: "读取中…",
    body: '<div><div class="skeleton" style="height:200px"></div></div>'}).firstElementChild;
  const active = () => panel.isConnected && !document.getElementById("drawer").hidden;
  let refreshSeq = 0;
  let displayedBatch = "";
  let reading = false;

  const refresh = async () => {
    if (!active() || reading) return;
    const seq = ++refreshSeq;
    const data = await ws.submissions(module, shop);
    if (!active() || seq !== refreshSeq) return;
    const defaults = data.filter_defaults || {};
    if (keyword === null) keyword = String(defaults.keywords || "");
    if (!sortBy) sortBy = String(defaults.sort_by || "需求热度");
    if (!pages) pages = Number(defaults.pages || 2) || 2;
    if (readProducts === null) readProducts = defaults.read_products !== false;
    const stats = data.stats || {};
    const quota = stats.quota || {};
    const limits = data.limits || {};
    const job = data.discover_job;
    if (module === "opportunity" && job && job.status !== "done") loaded = false;
    const rows = loaded ? (data.rows || []) : [];
    const batch = rows[0]?.batch_id || "";
    if (batch !== displayedBatch) {
      selected.clear();
      Object.keys(manualCounts).forEach((id) => delete manualCounts[id]);
      displayedBatch = batch;
    }
    const platformQuota = data.platform_quota || {};
    const needle = module === "opportunity" ? keyword.trim().toLowerCase() : "";
    const keywordRows = needle
      ? rows.filter((row) => [row.target_label, row.target_key, row.item_id]
        .some((value) => String(value || "").toLowerCase().includes(needle)))
      : rows;
    const selectable = (row) => Number(row.match_count) > 0 && !["queued", "submitting"].includes(row.status)
      && (module !== "opportunity" || (row.opportunity_id && batch && row.batch_id === batch));
    const visibleRows = module === "opportunity" && onlyMatched
      ? keywordRows.filter((row) => Number(row.match_count) > 0)
      : keywordRows;
    const eligible = new Set(visibleRows.filter(selectable).map((row) => row.submission_id));
    for (const id of selected) if (!eligible.has(id)) selected.delete(id);
    const candidates = visibleRows.filter((row) => row.status === "candidate"
      && (module !== "opportunity" || selectable(row)));
    const waiting = visibleRows.filter((row) => row.status === "queued");
    const running = visibleRows.filter((row) => row.status === "submitting");
    // 2026-12-29：每行「本次提报」默认填满可提报；上面的批量输入也默认取本屏最大可提报，
    // 点「应用到勾选的商机」时各行仍按自己的可提报上限自动压低。
    const maxMatchCount = visibleRows.reduce((peak, row) =>
      (selectable(row) ? Math.max(peak, Number(row.match_count) || 0) : peak), 0);
    const bulkCount = maxMatchCount || Number(limits.opportunity_per_trend || 10);
    document.getElementById("drawer-subtitle").textContent =
      (loaded
        ? `候选 ${candidates.length} 条 · 排队 ${waiting.length} 条 · 执行中 ${running.length} 条 · `
        : "尚未读取（点「接口读取清单」）· ")
      + `待审核 ${fmt.n(stats.awaiting_review)} 条`
        + ` · 今日成功提报 ${fmt.n(stats.today_submitted)} 个 / ${fmt.n(stats.today_items || 0)} 件`
      + (quota.limit ? ` · 商机额度 ${fmt.n(quota.used)}/${fmt.n(quota.limit)}` : "")
      + (platformQuota.limit ? ` · 平台额度 剩 ${fmt.n(platformQuota.remaining)}/${fmt.n(platformQuota.limit)}` : "")
      + (loaded && needle ? ` · 关键词「${keyword}」筛出 ${visibleRows.length}/${rows.length} 条` : "")
      + ` · 店铺 ${shop}`;
    // 面板会整体重绘（含 3 秒轮询），正在输入关键词时要把焦点和光标位置还回去
    const focused = panel.contains(document.activeElement) ? document.activeElement : null;
    const restore = focused && focused.id === "trend-kw"
      ? {caret: focused.selectionStart, end: focused.selectionEnd} : null;
    panel.innerHTML = `
      ${data.rpa && data.rpa.outdated
        ? notice(`执行端版本过旧（当前 ${esc(data.rpa.version || "未知")}，需要 ≥ ${esc(data.rpa.min_version)}）：
            请在集团店浏览器 chrome://extensions 里对「内容运营中台 · 集团店执行端」点刷新图标重新加载。`
            + ` 旧版不认识「分析匹配 / 批量提报」这些动作，会误当成发布任务去取成片。`, "danger")
        : data.rpa_online ? "" : notice("浏览器扩展未连接：先在集团店浏览器加载 product-page-extension 并保持打开，读取与提报都需要它。"
            + " 扩展离线时任务会一直停在「已排队」，不会被领取。", "warn")}
      ${module === "opportunity" ? `<div class="notice">商机与商品直接走平台接口读取（<span class="mono">opportunity.list.query</span> /
        <span class="mono">related.item.list.query</span>），提报走 <span class="mono">item.report</span>，不再点页面。
        <strong>每次打开面板都不显示上一次的台账，点「接口读取清单」重新读一遍</strong>；
        「可提报」只计入已核对商机 ID 和商品匹配关系的商品，提交前会再次向平台核对；
        「本次提报」可以逐行手填，或用上面的「本次提报数量」批量设，想报多少填多少
        （平台单次调用上限 50 件，超出的由后台自动拆成多批）。
        今日已提报按真实提交时间统计，商机额度按商机个数算。
        <div class="hint" style="margin-top:6px">自动提报：${esc(data.auto_run?.text || "未开启")}
          （开关和时间在「系统设置 → 阈值与预算」里改）</div></div>
      <details class="steps">
        <summary>使用顺序（3 步，点开看）</summary>
        <ol>
          <li><strong>接口读取清单</strong>：调平台接口拿最近可提报的商机与每个商机的商品。
            默认读 10 页共 200 个趋势（按当前可提报商品逐个核对），约 1–4 分钟；读完台账里只有这一批商机（历史台账不再展示）。</li>
          <li><strong>勾选 → 批量提报选中</strong>：勾几个商机，按钮上会显示「N 个 · 合计 M 件」；
            也可以用「本次提报数量」一次把所有勾选行的件数设成同一个值。</li>
          <li><strong>回查审核</strong>：状态到「已提报待审核」后，平台审完在台账点「通过 / 驳回」留档。
            失败原因看「执行日志」。</li>
        </ol>
      </details>
      <div class="filter-bar">
        <label for="trend-kw">关键词</label>
        <input type="text" id="trend-kw" placeholder="筛选商机，如 羽绒服（回车即筛）" value="${esc(keyword)}">
        <button class="btn btn-sm" data-panel="clear-kw" ${keyword ? "" : "disabled"}>清除</button>
        ${module === "opportunity" ? `<label class="hint" style="display:flex;align-items:center;gap:6px;margin-left:8px"
          title="只显示「可提报」数量大于 0 的商机；取消勾选可看全部（含无商品）">
          <input type="checkbox" id="trend-only" ${onlyMatched ? "checked" : ""}> 只看可提报
        </label>` : ""}
        <span class="grow"></span>
        <span class="hint">关键词只筛台账，不影响平台数据</span>
      </div>` : ""}
      <div class="inline-actions">
        ${module === "opportunity"
          ? `<button class="btn btn-primary btn-sm" ${data.rpa_online ? "" : "disabled"} data-panel="api">接口读取清单</button>`
          : `<button class="btn btn-primary btn-sm" ${data.rpa_online ? "" : "disabled"} data-panel="discover">读取清单</button>`}
        <button class="btn ${selected.size ? "btn-primary" : ""} btn-sm" data-panel="submit"
          ${selected.size ? "" : "disabled"}>批量提报选中（<span id="sel-count">0</span>）</button>
        <button class="btn btn-sm" data-panel="all" ${candidates.length ? "" : "disabled"}
          title="只提交当前列表里状态为「候选」的商机；已提报、失败、需人工核对不会自动重提">全部候选提报</button>
        <button class="btn btn-sm" data-panel="refresh">刷新</button>
        <button class="btn btn-sm" data-panel="logs">执行日志</button>
        <span class="hint" id="count-state"></span>
        <span class="hint" id="panel-state">${waiting.length || running.length ? "队列有任务，面板每 3 秒自动刷新" : ""}</span>
      </div>
      ${module === "opportunity" ? `<div class="filter-bar">
        <label for="bulk-count">本次提报数量</label>
        <input type="number" id="bulk-count" min="1" max="${Math.max(1, Number(bulkCount) || 1)}"
          value="${Number(bulkCount) || 1}" style="width:88px">
        <button class="btn btn-sm" data-panel="apply-count" ${selected.size || rows.length ? "" : "disabled"}>应用到勾选的商机</button>
        <span class="grow"></span>
        <span class="hint">默认已填满各行「可提报」；这里统一改件数时各行仍受自己的可提报上限限制</span>
      </div>` : ""}
      <div class="section-label mt-12">候选与台账（${loaded
        ? `最近一次读取：${fmt.n(rows.length)} 条`
          + (module === "opportunity" && onlyMatched ? `，只看可提报 ${fmt.n(visibleRows.length)} 条` : `，显示 ${fmt.n(visibleRows.length)} 条`)
          + (needle ? `，按「${esc(keyword)}」筛选` : "")
        : "尚未读取"}）</div>
      ${table([
        {
          label: "",
          render: (row) => {
            // 只要有可提报商品就能再勾选提报（已提报的商机可能还有剩余商品）
            if (!selectable(row)) return '<span class="dim">—</span>';
            return `<input type="checkbox" data-pick="${esc(row.submission_id)}" ${selected.has(row.submission_id) ? "checked" : ""}>`;
          },
        },
        {
          label: module === "opportunity" ? "商机" : "商品",
          render: (row) => `<div class="strong">${esc(String(row.target_label || row.target_key).slice(0, 40))}</div>
            <div class="hint mono">${esc(row.opportunity_id ? `商机 ${row.opportunity_id}` : (row.item_id || ""))}</div>`,
        },
        ...(module === "opportunity" ? [
          {
            label: "可提报",
            align: "right",
            render: (row) => (Number(row.match_count) > 0
              ? `<span class="trend up">${fmt.n(row.match_count)} 件</span>`
              : '<span class="hint">无商品</span>'),
          },
          {
            label: "本次提报",
            align: "right",
            render: (row) => {
              const max = Math.max(0, Number(row.match_count) || 0);
              if (!selectable(row)) return '<span class="dim">—</span>';
              const preset = manualCounts[row.submission_id];
              const value = preset === undefined
                ? max
                : Math.min(preset, max);
              return `<input type="number" min="0" max="${max}" value="${value}"
                data-count="${esc(row.submission_id)}" data-max="${max}"
                style="width:64px;padding:3px 6px;font-size:12px">`;
            },
          },
        ] : []),
        {
          label: "状态",
          render: (row) => `${chip(STATUS_CLASS[row.status] || "plain", SUBMIT_STATUS[row.status] || row.status)}
            <div class="hint">${esc(row.queue_state || STATUS_HINT[row.status] || "")}</div>`,
        },
        {
          label: "回执/说明",
          render: (row) => {
            const note = String(row.note || row.receipt || "—");
            return `<span class="hint" title="${esc(note)}">${esc(note.slice(0, 120))}${note.length > 120 ? "…" : ""}</span>`;
          },
        },
        { label: "更新", render: (row) => `<span class="dim">${esc(fmt.ago(row.updated_at))}</span>` },
        {
          label: "",
          align: "right",
          render: (row) => (row.status === "queued"
            ? `<button class="btn btn-sm" data-cancel="${esc(row.submission_id)}">取消排队</button>`
            : ""),
        },
      ], visibleRows, { onEmpty: !loaded
        ? (module === "opportunity"
          ? "尚未读取：点上方「接口读取清单」从平台拉取最新商机（不会展示上一次的历史台账）。"
          : "尚未读取：点上方「读取清单」从平台拉取。")
        : needle
          ? `没有匹配「${keyword}」的商机，点「清除」看全部。`
          : "这次读取没有拿到商机，可以换个关键词或稍后重试。" })}
      <div class="section-label mt-12">缓存队列（${fmt.n((data.queue || []).length)} 条在等扩展）</div>
      ${table([
        { label: "动作", render: (row) => esc(row.action_label || row.action) },
        { label: "对象", render: (row) => esc(String(row.target || "").slice(0, 40)) },
        { label: "状态", render: (row) => chip(row.status === "claimed" ? "publishing" : "ready",
          row.status === "claimed" ? `已被 ${row.claimed_by || "扩展"} 领取` : "等待扩展领取") },
        { label: "入队", render: (row) => `<span class="dim">${esc(fmt.ago(row.created_at))}</span>` },
      ], (data.queue || []), { onEmpty: "队列为空：没有等待扩展执行的任务。" })}
      <div class="hint mt-12">状态含义：候选（待提报）→ 已排队（等扩展领取）→ 提报中（调用平台接口）→ 已提报。
        「本次提报」默认填满每行「可提报」的剩余件数（可手改，最多到「可提报」）。
        「只看可提报」按剩余件数筛：已提报但仍有剩余商品的商机会保留；本次填满可提报并全部提交后，可提报变成 0 就会自动消失。
        一直停在「已排队」说明扩展没在线：到「通道与风控」确认 RPA 是否 CLOSED，并打开扩展侧栏看心跳。</div>
    `;

    // 有排队/执行中的任务时，每 3 秒自动刷新，方便盯进度
    if (pollTimer) clearTimeout(pollTimer);
    if (waiting.length || running.length) {
      pollTimer = setTimeout(() => { refresh().catch(() => {}); }, 3000);
    }
    if (restore) {
      const input = panel.querySelector("#trend-kw");
      if (input) {
        input.focus();
        try { input.setSelectionRange(restore.caret, restore.end); } catch (error) { /* 忽略 */ }
      }
    }
    // 只在商机模块显示「本次提报」列：数量由运营自己填，默认取平台剩余可报件数
    const updateCountSummary = () => {
      const host = panel.querySelector("#count-state");
      if (!host) return;
      let total = 0;
      let roww = 0;
      panel.querySelectorAll("[data-count]").forEach((input) => {
        const value = Number(input.value || 0);
        if (value > 0) {
          total += value;
          roww += 1;
        }
      });
      host.textContent = roww
        ? `合计 ${total} 件 / ${roww} 个商机（平台单次上限 50 件，超出会自动拆成多批提交）`
        : "";
    };
    updateCountSummary();
    // 勾选了多少个商机、合计多少件，实时显示在「批量提报选中」按钮上
    const refreshSelLabel = () => {
      const node = panel.querySelector("#sel-count");
      if (!node) return;
      if (!selected.size) {
        node.textContent = "0";
        return;
      }
      let total = 0;
      panel.querySelectorAll("[data-count]").forEach((input) => {
        if (selected.has(input.dataset.count)) total += Number(input.value || 0);
      });
      node.textContent = `${selected.size} 个 · ${total} 件`;
    };
    refreshSelLabel();
    const collectCounts = () => {
      const counts = {};
      panel.querySelectorAll("[data-count]").forEach((input) => {
        const value = Number(input.value || 0);
        if (value > 0) counts[input.dataset.count] = value;
      });
      return counts;
    };
    panel.oninput = (event) => {
      if (event.target.id === "trend-kw") {
        keyword = event.target.value;
        if (keywordTimer) clearTimeout(keywordTimer);
        keywordTimer = setTimeout(() => { refresh().catch(() => {}); }, 350);
        return;
      }
      const countInput = event.target.closest("[data-count]");
      if (countInput) {
        const id = countInput.dataset.count;
        const max = Number(countInput.dataset.max || 0);
        let value = Number(countInput.value || 0);
        if (!Number.isFinite(value) || value < 0) value = 0;
        if (value > max) {
          value = max;
          countInput.value = String(max);
        }
        manualCounts[id] = value;
        updateCountSummary();
        refreshSelLabel();
      }
    };
    panel.onkeydown = (event) => {
      if (event.target.id === "trend-kw" && event.key === "Enter") {
        event.preventDefault();
        keyword = event.target.value;
        refresh().catch(() => {});
      }
    };
    panel.onchange = async (event) => {
      const pick = event.target.closest("[data-pick]");
      if (pick) {
        if (pick.checked) selected.add(pick.dataset.pick);
        else selected.delete(pick.dataset.pick);
        refreshSelLabel();
        const submitButton = panel.querySelector('[data-panel="submit"]');
        submitButton.disabled = selected.size === 0;
        submitButton.classList.toggle("btn-primary", selected.size > 0);
        return;
      }
      if (event.target.id === "trend-only") {
        onlyMatched = Boolean(event.target.checked);
        await refresh().catch(() => {});
        return;
      }
      if (event.target.id === "trend-sort") sortBy = event.target.value;
      else if (event.target.id === "trend-pages") pages = Number(event.target.value) || 2;
      else if (event.target.id === "trend-read-products") {
        readProducts = Boolean(event.target.checked);
        return; // 勾选不用重绘，下次读取清单生效
      } else return;
      await refresh().catch(() => {});
    };

    // Shift+点击区间多选（2026-12-22）：和视频仓库那套一致；区间里的其它框由 shiftRange 改
    // checked 并补发 change，所以选中集合要挂在 change 上收（onclick 只管被点的那一个）。
    shiftRange(panel, "[data-pick]");
    panel.onclick = async (event) => {
      if (reading || event.target.closest("[data-pick]")) return;
      const review = event.target.closest("[data-review]");
      if (review) {
        try {
          await ws.submissionsReview(review.dataset.id, {status: review.dataset.review === "approved" ? "approved" : "rejected"});
          toast(review.dataset.review === "approved" ? "已标记审核通过" : "已标记驳回", "ok");
          await refresh();
        } catch (error) {
          toast(error.message, "err");
        }
        return;
      }
      const retry = event.target.closest("[data-retry]");
      if (retry) {
        try {
          const result = await ws.submissionsRetry(retry.dataset.retry);
          toast(result.message || "已重新排队", "ok");
          await refresh();
        } catch (error) {
          toast(error.message, "err");
        }
        return;
      }
      const cancel = event.target.closest("[data-cancel]");
      if (cancel) {
        try {
          await ws.submissionsCancel(cancel.dataset.cancel);
          toast("已取消排队，回到候选", "ok");
          await refresh();
        } catch (error) {
          toast(error.message, "err");
        }
        return;
      }
      const clearKw = event.target.closest('[data-panel="clear-kw"]');
      if (clearKw) {
        keyword = "";
        await refresh();
        return;
      }
      const button = event.target.closest("[data-panel]");
      if (!button) return;
      const state = panel.querySelector("#panel-state");
      button.disabled = true;
      try {
        if (button.dataset.panel === "discover") {
          const condition = module === "opportunity"
            ? `按「${sortBy}」读前 ${pages} 页${keyword.trim() ? `，关键词「${keyword.trim()}」` : ""}`
              + `${readProducts ? "，并逐个读取商机的可提报商品" : ""}…`
            : "已让扩展读取清单…";
          if (state) state.textContent = condition;
          const created = await ws.submissionsDiscover({
            module,
            shop,
            keywords: module === "opportunity" ? keyword.trim() : "",
            sort_by: sortBy,
            pages,
            read_products: readProducts !== false,
          });
          let failures = 0;
          let settled = false;
          for (let attempt = 0; attempt < 90 && !settled; attempt += 1) {
            await new Promise((resolve) => setTimeout(resolve, 1500));
            try {
              const latest = await ws.submissions(module, shop);
              failures = 0;
              const rowsNow = latest.rows || [];
              const matchedNow = rowsNow.filter((row) => Number(row.match_count) > 0).length;
              const discoverJob = latest.discover_job || {};
              if (state) {
                state.textContent = discoverJob.status === "claimed"
                  ? `扩展正在读卡片与提报面板… 候选 ${rowsNow.length} 条，已读到商品的商机 ${matchedNow} 个`
                    + `（第 ${attempt + 1} 次轮询，一个面板约 2 秒）`
                  : discoverJob.status === "queued"
                    ? "已排队，等扩展领取…（扩展没在线的话会一直等，去「通道与风控」确认）"
                    : `读取中… 候选 ${rowsNow.length} 条，已读到商品的商机 ${matchedNow} 个`;
              }
              if (discoverJob.status === "done" || discoverJob.status === "failed") {
                const why = String(latest.discover_message || "").slice(0, 200);
                if (state) {
                  state.textContent = discoverJob.status === "done"
                    ? `读取完成：候选 ${rowsNow.length} 条，其中 ${matchedNow} 个商机读到可提报商品`
                    : "读取任务失败，点「执行日志」看原因";
                }
                if (discoverJob.status === "failed") toast("读取任务失败，点「执行日志」看原因", "err");
                else if (matchedNow) toast(`读取完成：${matchedNow} 个商机读到可提报商品`, "ok");
                else toast(`读取完成但没读到商品：${why || "提报面板没打开，详见执行日志"}`, "warn");
                settled = true;
                break;
              }
            } catch (error) {
              failures += 1;
              if (state) state.textContent = `中台连接不稳，正在重试…（${failures}/5）`;
              if (failures >= 5) throw error;
              continue;
            }
          }
          if (!settled && state) {
            state.textContent = "还没收到扩展的读取结果：到「执行日志」看任务是否被领取，"
              + "或在集团店浏览器打开扩展侧栏看心跳。";
          }
        } else if (button.dataset.panel === "probe") {
          if (state) state.textContent = "已让扩展做页面取证：点一次提报，抓点击前后的 DOM / iframe / 新标签页…";
          const created = await ws.submissionsProbe({shop, target_key: candidates[0]?.target_key || ""});
          toast(created.message || "已排队取证", "ok");
          let done = false;
          for (let attempt = 0; attempt < 40 && !done; attempt += 1) {
            await new Promise((resolve) => setTimeout(resolve, 1500));
            const latest = await ws.submissions(module, shop);
            const job = latest.discover_job || {};
            const logs = latest.logs || [];
            const hit = logs.find((log) => String(log.action || "").includes("页面取证"));
            if (state && attempt % 3 === 0) state.textContent = `取证中…（第 ${attempt + 1} 次轮询）`;
            if (hit) {
              done = true;
              if (state) state.textContent = `取证完成：${String(hit.detail || "").slice(0, 180)}`;
              toast(`取证完成，证据文件已写入 data/_shots/：${String(hit.detail || "").slice(0, 80)}`, "ok");
            }
            if (job.status === "failed") break;
          }
          if (!done && state) state.textContent = "取证还没回来：到「执行日志」看任务状态。";
        } else if (button.dataset.panel === "sync") {
          if (state) state.textContent = "正在回查平台审核状态…";
          const created = await ws.submissionsSyncStatus({shop});
          toast(created.message || "已排队回查", "ok");
          let finished = false;
          for (let attempt = 0; attempt < 30 && !finished; attempt += 1) {
            await new Promise((resolve) => setTimeout(resolve, 1500));
            let latest = null;
            try { latest = await ws.submissions(module, shop); } catch { continue; }
            const logs = latest.logs || [];
            const hit = logs.find((log) => String(log.action || "").includes("回查审核状态"));
            if (state && attempt % 2 === 0) state.textContent = `回查中…（第 ${attempt + 1} 次轮询）`;
            if (hit) {
              finished = true;
              if (state) state.textContent = `回查完成：${String(hit.detail || "").slice(0, 140)}`;
              toast(`审核状态已同步：${String(hit.detail || "").slice(0, 80)}`, "ok");
            }
          }
          if (!finished && state) state.textContent = "回查还没回来，点「执行日志」看任务状态";
        } else if (button.dataset.panel === "api") {
          // 手动重读：读完才展示台账（打开面板时不显示历史）
          reading = true;
          loaded = false;
          ++refreshSeq;
          clearTimeout(pollTimer);
          clearTimeout(keywordTimer);
          panel.querySelectorAll("input,button").forEach((el) => { el.disabled = true; });
          selected.clear();
          Object.keys(manualCounts).forEach((key) => delete manualCounts[key]);
          if (state) state.textContent = "接口读取中：后台直连平台接口（列表翻 10 页共 200 个趋势 + 每个商机的商品，约 1–4 分钟）…";
          // 2026-12-29：匹配口径不动，放开读取量（60→200 个趋势，等于扩展 10 页×20）。
          const created = await ws.submissionsApiDiscover({shop, max_cards: 200, pages: 10, read_products: true});
          toast(created.message || "已排队接口读取", "ok");
          let done = false;
          // 200 个趋势每个都要回读商品，轮询上限从 3 分钟放宽到 10 分钟，避免读完前就误报“尚未完成”。
          for (let attempt = 0; attempt < 400 && !done; attempt += 1) {
            await new Promise((resolve) => setTimeout(resolve, 1500));
            if (!active()) return;
            let latest = null;
            try {
              latest = await ws.submissions(module, shop);
            } catch { continue; }
            if (!active()) return;
            const job = latest.discover_job || {};
            if (job.rpa_id !== created.probe_id) throw new Error("读取任务已变化，请刷新台账核对最新批次。");
            if (job.status === "cancelled") throw new Error("本次读取已取消。");
            if (job.status !== "done" && job.status !== "failed") continue;
            const rowsNow = latest.rows || [];
            const matchedNow = rowsNow.filter((row) => Number(row.match_count) > 0).length;
            loaded = job.status === "done";
            if (job.status === "done" || job.status === "failed") {
              done = true;
              const why = String(latest.discover_message || "").slice(0, 220);
              if (state) {
                state.textContent = job.status === "done"
                  ? `接口读取完成：候选 ${rowsNow.length} 条，其中 ${matchedNow} 个商机有可提报商品`
                  : "接口读取失败，点「执行日志」看原因";
              }
              toast(job.status === "done"
                ? (matchedNow ? `接口读取完成：${matchedNow} 个商机读到商品` : `接口读取完成但没拿到商品：${why}`)
                : `接口读取失败：${why}`, job.status === "done" && matchedNow ? "ok" : "warn");
            }
          }
          if (!done) toast("读取尚未完成，稍后刷新台账查看。", "warn");
          reading = false;
        } else if (button.dataset.panel === "refresh") {
          // 「刷新」也算一次手动读取：允许看当前台账
          loaded = true;
          if (state) state.textContent = "正在刷新台账…";
        } else if (button.dataset.panel === "record") {
          const created = await ws.submissionsRecord({shop, seconds: 90});
          modal.open({
            title: "录制提报接口（90 秒）",
            body: `<div class="notice">已开始录制。请<strong>现在到集团店浏览器里手工操作一次</strong>：
              点某个商机的「提报」→ 勾选商品 → 点「批量提报」→ 看到结果提示即可。
              页面别关，录制会自动结束并把接口写进 <span class="mono">data/_shots/submit-record-*.json</span>。</div>
              <p class="hint mt-8">目的：拿到平台真正的提报接口（含请求体），之后中台直接调接口提报，不再依赖页面点击。</p>`,
            footer: `<button class="btn" data-close-modal>知道了</button>`,
          });
          document.querySelectorAll("[data-close-modal]").forEach((node) =>
            node.addEventListener("click", () => modal.close()));
          toast(created.message || "已进入录制模式", "ok");
        } else if (button.dataset.panel === "analyze") {
          if (state) state.textContent = "正在读取每个商机的可提报商品…";
          // 关键词筛选生效时，只分析筛出来的这些商机，避免把历史候选一起翻一遍
          const analyzePayload = {module, shop};
          if (needle) analyzePayload.keys = candidates.map((row) => row.target_key);
          const created = await ws.submissionsAnalyze(analyzePayload);
          toast(created.message || "已开始匹配", "ok");
          let failures = 0;
          for (let attempt = 0; attempt < 90; attempt += 1) {
            await new Promise((resolve) => setTimeout(resolve, 1500));
            let latest = null;
            try {
              latest = await ws.submissions(module, shop);
              failures = 0;
            } catch (error) {
              // 中台重启/瞬时断连时不要直接判死，最多容忍 5 次连续失败
              failures += 1;
              if (state) state.textContent = `中台连接不稳，正在重试…（${failures}/5）`;
              if (failures >= 5) throw error;
              continue;
            }
            const job = latest.analyze_job || {};
            const matched = (latest.rows || []).filter((row) => Number(row.match_count) > 0);
            if (state) {
              state.textContent = job.status === "claimed"
                ? `扩展正在逐个打开提报面板读取商品…（第 ${attempt + 1} 次轮询）`
                : job.status === "queued" ? "正在等扩展领取…" : "";
            }
            if (job.status === "done" || job.status === "failed") {
              if (job.status === "failed") {
                toast("读取失败，点「执行日志」看原因", "err");
              } else if (matched.length) {
                toast(`匹配完成：${matched.length} 个商机读到了可提报商品`, "ok");
              } else {
                // 0 条匹配一定是「候选与页面不一致」或「提报面板打不开」，把扩展写回的原因直接摆出来
                const why = (latest.rows || [])
                  .map((row) => String(row.note || "").trim())
                  .find((text) => text);
                toast(`0 个商机读到商品${why ? `：${why.slice(0, 70)}` : ""}。`
                  + "多数情况是候选还是上次读取的、页面内容已经变了——先点「读取清单」按当前页面重建候选，再匹配。", "warn");
              }
              if (state) state.textContent = "";
              break;
            }
          }
        } else if (button.dataset.panel === "logs") {
          const logs = (await ws.submissionsLogs(module, shop)).logs || [];
          const previousTitle = document.getElementById("drawer-title").textContent || `${label} · 提报面板`;
          const previousSubtitle = document.getElementById("drawer-subtitle").textContent || "";
          const timeline = logs.length ? `<div class="timeline">${logs.map((log) => `
            <div class="timeline-item">
              <span class="timeline-dot ${log.status === "失败" || log.status === "已驳回" ? "red" : log.status === "成功" || log.status === "已提报待审核" ? "green" : "gray"}"></span>
              <div class="timeline-body">
                <div>${esc(log.action)} · ${esc(log.status)} <span class="tag gray">${esc(log.channel)}</span>
                  ${log.error_type ? `<span class="chip block">${esc(log.error_type)}</span>` : ""}</div>
                ${log.detail ? `<div class="sub">${esc(log.detail)}</div>` : ""}
                <div class="when">${esc(fmt.time(log.created_at))}</div>
              </div>
            </div>`).join("")}</div>` : '<div class="empty-row">还没有执行记录</div>';
          const host = drawer.open({
            title: `${label} · 执行日志`,
            subtitle: `${logs.length} 条 · 历次读取/匹配/提报记录`
              + (module === "opportunity" ? "（历史操作，不等于当前批状态分布）" : ""),
            body: `<div id="logs-view">
              <div class="inline-actions" style="margin-bottom:12px">
                <button class="btn btn-sm" type="button" data-logs-back>← 返回提报面板</button>
                <span class="hint">点这里或右上角 ✕ 都会回到提报面板</span>
              </div>
              ${timeline}
            </div>`,
          });
          // 执行日志是同一个抽屉里的子页：关闭（X/遮罩）先退回提报面板，不把面板状态丢掉。
          const cleanup = () => document.removeEventListener("click", intercept, true);
          const back = async () => {
            if (!host.querySelector("#logs-view")) return;
            cleanup();
            const backHost = drawer.open({title: previousTitle, subtitle: previousSubtitle, body: ""});
            backHost.appendChild(panel);
            Promise.resolve((reloadView || ctx.reload)()).catch(() => {});
            await refresh().catch(() => {});
          };
          const intercept = (event) => {
            if (!host.querySelector("#logs-view")) {
              cleanup();
              return;
            }
            if (!event.target.closest?.("[data-close-drawer]")) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            back();
          };
          document.addEventListener("click", intercept, true);
          host.querySelector("[data-logs-back]")?.addEventListener("click", back);
          return;
        } else if (button.dataset.panel === "simulate") {
          modal.open({
            title: "规则试算（只计算，不提报）",
            wide: true,
            body: `
              <label class="field">趋势标题
                <input id="sim-trend" type="text" value="${esc(rows[0]?.target_label || "")}"
                  placeholder="例如 polo领撞色针织衫">
              </label>
              <label class="field">商品标题（每行一个）
                <textarea id="sim-titles" rows="4" placeholder="把商品标题贴进来，或直接用抽屉里读到的标题"></textarea>
              </label>
              <label class="field">用哪个模式试算
                <select id="sim-mode">
                  <option value="">按当前设置（${esc(limits.opportunity_match_mode === "loose" ? "宽松" : "严格")}）</option>
                  <option value="strict">严格：全部字组都要命中</option>
                  <option value="loose">宽松：命中比例达标即可</option>
                </select>
              </label>
              <div id="sim-result" class="hint">填写后点「试算」。</div>`,
            footer: `<button class="btn" data-close-modal>关闭</button>
                     <button class="btn btn-primary" id="sim-run">试算</button>`,
          });
          document.querySelectorAll("[data-close-modal]").forEach((node) =>
            node.addEventListener("click", () => modal.close()));
          document.getElementById("sim-run").addEventListener("click", async () => {
            const trend = document.getElementById("sim-trend").value.trim();
            const titles = document.getElementById("sim-titles").value;
            const mode = document.getElementById("sim-mode").value;
            const host = document.getElementById("sim-result");
            host.innerHTML = '<div class="skeleton" style="height:60px"></div>';
            try {
              const data = await ws.submissionsSimulate({trend, titles, mode});
              host.innerHTML = `
                <div class="notice">拆词结果：名词=<strong>${esc(data.noun || "无")}</strong>
                  （别名 ${esc((data.aliases || []).join("/") || "—")}）· 修饰词=<strong>${esc(data.feature)}</strong>
                  · 字组=<span class="mono">${esc((data.grams || []).join(" / "))}</span>
                  · 模式=${esc(data.mode === "loose" ? `宽松(${(data.threshold * 100).toFixed(0)}%)` : "严格")}</div>
                ${table([
                  { label: "商品标题", render: (row) => esc(String(row.item).slice(0, 44)) },
                  { label: "命中", render: (row) => (row.matched ? chip("pass", "是") : chip("block", "否")) },
                  { label: "命中字组", render: (row) => `<span class="mono">${esc((row.hit_grams || []).join("/") || "—")}</span>` },
                  { label: "原因", render: (row) => `<span class="hint">${esc((row.reasons || []).join("；") || "全部条件满足")}</span>` },
                ], data.results || [])}`;
            } catch (error) {
              host.innerHTML = notice(esc(error.message), "danger");
            }
          });
          return;
        } else if (button.dataset.panel === "apply-count") {
          const input = document.getElementById("bulk-count");
          const value = Number(input?.value || 0);
          const targets = selected.size ? [...selected] : rows.map((row) => row.submission_id);
          if (!targets.length) {
            toast("先勾选商机，或先点「接口读取清单」", "warn");
            return;
          }
          if (!value || value < 1) {
            toast("先填一个大于 0 的件数", "warn");
            return;
          }
          targets.forEach((id) => { manualCounts[id] = value; });
          const capped = targets.filter((id) => {
            const row = rows.find((item) => item.submission_id === id);
            return row && Number(row.match_count) > 0 && value > Number(row.match_count);
          }).length;
          await refresh();
          toast(`已把 ${targets.length} 个商机设为每商机 ${value} 件`
            + (capped ? `（其中 ${capped} 个受「可提报」限制会自动压低）` : ""), "ok");
        } else if (button.dataset.panel === "submit" || button.dataset.panel === "all") {
          if (!loaded) {
            toast("先点「接口读取清单」读取商机，再提报", "warn");
            return;
          }
          const keys = button.dataset.panel === "submit" ? [...selected] : undefined;
          if (button.dataset.panel === "submit" && !keys.length) {
            toast("先勾选要提报的商机", "warn");
            return;
          }
          const counts = collectCounts();
          const ids = (keys || candidates.map((row) => row.submission_id))
            .filter((id) => module !== "opportunity" || (eligible.has(id) && counts[id] > 0));
          if (!ids.length) return toast("没有可提报的选中商品，请检查本次提报件数", "warn");
          const count = ids.length;
          const pickedCounts = Object.fromEntries(Object.entries(counts).filter(([id]) => ids.includes(id)));
          const totalItems = Object.values(pickedCounts).reduce((sum, value) => sum + Number(value || 0), 0);
          // 商机一次提交最多按平台当日剩余额度和中台每日上限排队；扩展内部再按 50 件拆批。
          const platformRemaining = Number(platformQuota.limit)
            ? Math.max(0, Number(platformQuota.remaining) || 0) : null;
          const dailyCap = Math.max(1, Math.min(200, Number(limits.opportunity_daily_max) || 200));
          const submitLimit = Math.max(1, Math.min(dailyCap,
            platformRemaining === null ? dailyCap : platformRemaining));
          if (module === "opportunity" && platformRemaining !== null && platformRemaining <= 0) {
            return toast("平台今日商机额度已用完，明天再提", "warn");
          }
          const chosenRows = ids.map((id) => rows.find((row) => row.submission_id === id)).filter(Boolean);
          const chosenText = chosenRows.slice(0, 6).map((row) =>
            `${row.target_label}（${pickedCounts[row.submission_id]} 件）`).join("、")
            + (chosenRows.length > 6 ? ` 等 ${chosenRows.length} 个` : "");
          if (button.dataset.panel === "all") {
            const ok = await confirmAction(
              module === "opportunity"
                ? `当前列表里状态为「候选」的 ${count} 个商机：${chosenText}。`
                  + `按每行「本次提报」件数提交，合计 ${totalItems} 件；本次最多排队 ${submitLimit} 件，`
                  + `超出或平台额度不足的部分会留在列表里。`
                  + `已提报、失败、需人工核对的行不会自动重提（要一起提请勾选后点「批量提报选中」）。`
                : `把 ${count} 个新品全部排队报名？今日上限 ${limits.newproduct_daily_max || 50} 条，超出的顺延到明天。`,
              { okText: "全部提报" },
            );
            if (!ok) return;
          }
          const payload = {module, shop, limit: module === "opportunity" ? submitLimit : 200, counts: pickedCounts};
          if (!active() || batch !== displayedBatch || reading) return;
          if (module === "opportunity") {
            payload.submission_ids = ids;
            payload.batch_id = batch;
          } else if (keys) {
            payload.keys = rows.filter((row) => keys.includes(row.submission_id)).map((row) => row.target_key);
          } else if (needle) {
            // 「全部候选提报」也遵守关键词筛选，只提现在看得到的这些
            payload.keys = candidates.map((row) => row.target_key);
          }
          const result = await ws.submissionsSubmit(payload);
          toast(result.message || "已排队", "ok");
          selected.clear();
          Object.keys(manualCounts).forEach((key) => delete manualCounts[key]);
          // 状态分布按当前批统计；提交入队后顺手刷新背后的看板，关掉面板时不再看到旧数字。
          Promise.resolve((reloadView || ctx.reload)()).catch(() => {});
          await new Promise((resolve) => setTimeout(resolve, 2500));
        }
        await refresh();
      } catch (error) {
        toast(error.message || "操作失败", "err");
        if (state) state.textContent = "";
      } finally {
        button.disabled = false;
        if (button.dataset.panel === "api" && reading) {
          reading = false;
          await refresh().catch(() => { panel.innerHTML = notice("读取异常，请重新打开提报面板。", "warn"); });
        }
      }
    };
  };

  try {
    await refresh();
  } catch (error) {
    panel.innerHTML = notice(`读取失败：${esc(error.message)}`, "danger");
  }
}
