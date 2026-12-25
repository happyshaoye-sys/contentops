// 买家秀：中台直连平台后端出图（场景规划 → 4 张套图 + 文案），出完进人工审核。
// 数据源：GET /api/buyershow/state（不传 run_id 列出最近批次，传了给单个批次的全量明细）
import { ws } from "../api.js";
import {
  chip, confirmAction, esc, fmt, guard, notice, shiftRange, table, toast,
} from "../ui.js";

const view = { busy: false, runId: "", images: {}, titles: {}, picks: {},
  find: { kind: "soutui_failed", q: "", days: 0 } };

/** 表格缩略图走 &thumb=1（40 多行 × 4 张，原图太大）。 */
const thumbSrc = (url) => {
  const text = String(url || "");
  if (!text.startsWith("/api/buyershow/image")) return text;
  return text + (text.includes("?") ? "&" : "?") + "thumb=1";
};

const picksForPost = (root, productId, idx) => {
  const boxes = [...root.querySelectorAll(
    `input[data-bs-img][data-key="${productId}:${idx}"]`)];
  if (!boxes.length) return null;
  const checked = boxes.filter((box) => box.checked)
    .map((box) => Number(box.dataset.i) || 0)
    .sort((left, right) => left - right);
  if (!checked.length) return [];
  return checked.length === boxes.length ? null : checked;
};

const STATUS_LABEL = {
  running: "出图中", done: "已出图", reviewed: "已提交审核", discarded: "这批不发",
};
const POST_LABEL = {
  new: "排队中", submitted: "出图中", generating: "出图中", generated: "已出图",
  failed: "失败", unconfirmed: "待确认",
};
// 排队 = 还没下单：调度器最多同时跑 3 篇，前面出完才轮到它
const POST_HINT = { new: "等前面篇出完（并发 3）再下单" };
// 发布进度：中台只做到「图进图片空间」，之后的发布是人工在发布页做
const PUBLISH_LABEL = {
  pending: "待提交", uploading: "上传图片空间", upload_failed: "上传失败",
  space_ready: "已在图片空间", uploaded: "已上传", published: "已发布",
  guanghe_selfcheck: "光合自检中", guanghe_publishing: "光合发布中",
  soutui_only: "仅搜推",
};

const statusChip = (status) => chip(status === "done" ? "pass"
  : status === "running" ? "warn"
    : status === "discarded" ? "plain" : "plain", STATUS_LABEL[status] || status);

export async function render(root, ctx) {
  const providerInfo = await ws.buyershowProvider().catch(() => ({ provider: "platform" }));
  const provider = providerInfo.provider || "platform";
  // 平台通道的单价与余额（即梦通道不扣中台点数）
  const unitPoints = provider === "platform" ? (Number(providerInfo.unit_points) || 4) : 4;
  const balance = Number(providerInfo.balance) || 0;
  const genInfo = await ws.buyershowGen().catch(() => ({}));
  const gen = {
    model: genInfo.model || "seedream_4.7",
    ratio: genInfo.ratio || "3:4",
    resolution: genInfo.resolution || "2K",
    style_extra: genInfo.style_extra || "",
  };
  const genModels = Array.isArray(genInfo.models) && genInfo.models.length
    ? genInfo.models : [{ value: "seedream_4.7", label: "Seedream 4.7（默认）" }];
  const genRatios = Array.isArray(genInfo.ratios) && genInfo.ratios.length
    ? genInfo.ratios : ["3:4", "1:1", "4:3", "9:16"];
  const genResolutions = Array.isArray(genInfo.resolutions) && genInfo.resolutions.length
    ? genInfo.resolutions : ["1K", "2K", "4K"];
  const list = view.runId ? null : await ws.buyershowList();
  const runs = list ? (Array.isArray(list.runs) ? list.runs : []) : [];
  const detail = view.runId ? await ws.buyershowState(view.runId) : null;
  // 跨批次找篇：只在批次列表页查（进了单个批次就不查）
  const found = view.runId ? null : await ws.buyershowFind(view.find)
    .catch((error) => ({ kinds: [], rows: [], total: 0, error: error.message || "查询失败" }));

  root.innerHTML = `
    ${notice(`生图流程：场景规划 → 每个商品出 N 套（每套 4 张图）+ 文案 → 落「待审核」，人工确认后才发。
      <strong>当前通道：${provider === "jimeng"
        ? "即梦图生图（走即梦积分，不扣中台点数）"
        : `平台后端（单篇 ${unitPoints} 点，余额 ${balance} 点，失败自动退点）`}</strong>；
      已建单的篇不会重建（防重复扣点）。`)}

    <div class="card">
      <div class="card-head">
        <div><h3>开一批生图</h3>
          <p>每行一个商品：<code>商品ID [套数] [主图地址]</code>（空格/逗号/制表符都行，可直接整列粘贴）。
            <strong>行内写了套数就按行内的</strong>；没写的才用下面的「默认套数」。写完看输入框下面那行进图数量</p></div>
      </div>
      <div class="card-body">
        <div class="field-row">
          <label class="field">
            <span>商品 ID（每行一个，可带这个商品自己的套数与主图）
              格式：<code>商品ID</code> / <code>商品ID*3</code>（或 <code>商品ID 3</code>）/
              <code>商品ID*3 主图地址</code>。行内这个数字 = 这个商品出几套，优先于默认套数</span>
            <textarea id="bs-products" rows="6"
              placeholder="1068905091417*3&#10;1082163925154*2 https://img.alicdn.com/...jpg&#10;1097022831204"></textarea>
            <div class="hint" id="bs-parse-preview" style="margin-top:6px"></div>
          </label>
        </div>
        <div class="field-row three">
          <label class="field"><span>默认套数（只给「行内没写套数」的商品用；当前 <strong id="bs-count-now">4</strong> 套）</span>
            <input id="bs-count" type="number" min="1" max="20" value="4" />
          </label>
          <label class="field"><span>生图通道</span>
            <select id="bs-provider">
              <option value="platform"${provider === "platform" ? " selected" : ""}>平台后端（${unitPoints} 点/篇）</option>
              <option value="jimeng"${provider === "jimeng" ? " selected" : ""}>即梦图生图（不扣点）</option>
            </select>
          </label>
          <label class="field"><span>风格</span>
            <select id="bs-style">
              <option value="model" selected>真人穿着（模特上身，默认）</option>
              <option value="product">静物（只拍商品，不出人）</option>
            </select>
          </label>
          <label class="field"><span>每套提示词（可选，中英文均可，逗号分隔；英文会原样交给模型）</span>
            <input id="bs-prompts" type="text"
              placeholder="卧室窗边,阳台晾晒 或 bedroom window,sunlit cafe patio" />
          </label>
        </div>
        <div class="field-row four mt-12">
          <label class="field"><span>即梦模型</span>
            <select id="bs-gen-model">
              ${genModels.map((item) => `<option value="${esc(item.value)}"
                ${item.value === gen.model ? "selected" : ""}>${esc(item.label)}</option>`).join("")}
            </select>
          </label>
          <label class="field"><span>画幅</span>
            <select id="bs-gen-ratio">
              ${genRatios.map((item) => `<option value="${esc(item)}"
                ${item === gen.ratio ? "selected" : ""}>${esc(item)}</option>`).join("")}
            </select>
          </label>
          <label class="field"><span>清晰度</span>
            <select id="bs-gen-resolution">
              ${genResolutions.map((item) => `<option value="${esc(item)}"
                ${item === gen.resolution ? "selected" : ""}>${esc(item)}</option>`).join("")}
            </select>
          </label>
          <label class="field"><span>风格补充词（追加到提示词尾部，中英文均可）</span>
            <input id="bs-gen-style" type="text" value="${esc(gen.style_extra || "")}"
              placeholder="film grain, soft window light 或 胶片颗粒感, 柔光" />
          </label>
        </div>
        <div class="toolbar mt-12">
          <span class="hint">开批时会用「平台 token」把主图登记到素材库（素材大师）——没读过就点一次「读平台 token」；
            即梦出图本身不用 token，也不扣中台点数。</span>
          <div class="spacer"></div>
          <button class="btn btn-sm" data-act="bs-token" type="button">读平台 token</button>
          <button class="btn btn-primary btn-sm" data-act="bs-start" type="button">开跑（出图）</button>
          ${view.runId ? '<button class="btn btn-sm" data-act="bs-back" type="button">返回批次列表</button>' : ""}
        </div>
      </div>
    </div>

    ${view.runId ? detailCard(detail) : findCard(found) + runsCard(runs)}
  `;

  bind(root, ctx, { provider, unitPoints, balance, detail });
  if (view.runId && view.focus) focusPost(root, view.focus);
  view.focus = null;
}

/** 批次详情里滚到指定篇并高亮几秒（表格行 + 图墙里同一篇的图）。 */
function focusPost(root, focus) {
  const pid = String(focus.pid || "").replace(/[^\w-]/g, "");
  const idx = String(focus.idx || "").replace(/[^\d]/g, "");
  const box = root.querySelector(`input[data-bs-pick][data-pid="${pid}"][data-idx="${idx}"]`);
  const row = box?.closest("tr");
  if (!row) {
    toast(`这一批里没找到商品 ${pid} 第 ${idx} 篇`, "warn");
    return;
  }
  // 表格这一行 + 图墙里同一篇的图
  const figures = [...root.querySelectorAll(`input[data-bs-img][data-key="${pid}:${idx}"]`)]
    .map((node) => node.closest("figure")).filter(Boolean);
  const marked = [row, ...new Set(figures)];
  marked.forEach((node) => {
    node.style.transition = "background-color .4s, box-shadow .4s";
    node.style.backgroundColor = "#fef3c7";
    node.style.boxShadow = "inset 4px 0 0 #f59e0b";
  });
  requestAnimationFrame(() => row.scrollIntoView({ behavior: "smooth", block: "center" }));
  setTimeout(() => marked.forEach((node) => {
    node.style.backgroundColor = "";
    node.style.boxShadow = "";
  }), 6000);
}

// ------------------------------------------------------------ 跨批次找篇
const FIND_SOUTUI = { published: "已发布", failed: "失败", slot_full: "坑位已满",
  queued: "发布中", selfcheck: "仅自检", "": "未发" };

/** 这一篇自动重发时保留哪几张（0 起）：去掉被标劣质的图。 */
const findKeep = (row) => Array.from({ length: row.images || 0 }, (_, i) => i)
  .filter((i) => !(row.bad || []).includes(i + 1));

function findCard(found) {
  const data = found || { kinds: [], rows: [], total: 0 };
  const current = view.find.kind;
  const rows = data.rows || [];
  return `
    <div class="card">
      <div class="card-head">
        <div><h3>跨批次找篇</h3><p>按问题类型把所有批次里的篇一次捞出来，勾选后直接批量处理</p></div>
        <span class="chip plain">${fmt.n(data.total || 0)} 篇${(data.total || 0) > rows.length
          ? `（显示最近 ${fmt.n(rows.length)} 篇）` : ""}</span>
      </div>
      <div class="card-body">
        <div class="toolbar" style="flex-wrap:wrap;gap:6px">
          ${(data.kinds || []).map((item) => `<button class="btn btn-sm${item.key === current ? " btn-primary" : ""}"
            data-act="bs-find-kind" data-kind="${esc(item.key)}">${esc(item.label)}（${fmt.n(item.count)}）</button>`).join("")}
        </div>
        <div class="toolbar mt-12" style="flex-wrap:wrap;gap:8px;align-items:center">
          <input id="bs-find-q" type="text" value="${esc(view.find.q)}" placeholder="商品 ID / 批次号（可留空）"
            style="width:220px;flex:0 0 auto;margin:0" />
          <select id="bs-find-days" style="width:auto;flex:0 0 auto;margin:0">
            ${[[0, "全部时间"], [1, "近 1 天"], [3, "近 3 天"], [7, "近 7 天"], [30, "近 30 天"]]
              .map(([value, label]) => `<option value="${value}"${Number(view.find.days) === value ? " selected" : ""}>${label}</option>`).join("")}
          </select>
          <button class="btn btn-sm" data-act="bs-find-go">筛选</button>
          <label style="margin:0 0 0 8px;display:inline-flex;align-items:center;gap:4px;flex:0 0 auto;
            white-space:nowrap;cursor:pointer"><input id="bs-find-all" type="checkbox" style="width:auto;margin:0" />
            <span>全选本页</span></label>
          <div class="spacer"></div>
          <button class="btn btn-primary btn-sm" data-act="bs-find-soutui">批量搜推重发</button>
          <button class="btn btn-sm" data-act="bs-find-regen">批量重出坏图 / 重排出图失败</button>
          <button class="btn btn-sm" data-act="bs-find-rewrite">批量按商品标题重写文案</button>
          <button class="btn btn-sm" data-act="bs-find-copyids">复制商品 ID</button>
          <button class="btn btn-sm" data-act="bs-find-archive"
            title="归档的篇不再计入看板「需要人工处理」，也不出现在找篇的其它分类里（在「已归档」那一档能找回来）">标记为不再处理（归档）</button>
          ${current === "archived" ? '<button class="btn btn-sm" data-act="bs-find-restore">恢复处理（取消归档）</button>' : ""}
        </div>
        ${data.error ? `<div class="hint" style="color:#dc2626">${esc(data.error)}（重启中台后再试）</div>` : ""}
      </div>
      ${table([
        { label: "", render: (row) => `<input type="checkbox" data-bs-find="1" data-id="${esc(row.run_id)}"
            data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}" />` },
        { label: "图", render: (row) => (row.thumb ? `<img src="${esc(thumbSrc(row.thumb))}" alt=""
            style="width:44px;height:58px;object-fit:cover;border-radius:4px" loading="lazy" />` : '<span class="dim">—</span>') },
        { label: "商品 / 篇", render: (row) => `<span class="mono">${esc(row.product_id)}</span>
            <div class="hint">第 ${fmt.n(row.idx)} 篇 · ${fmt.n(row.images)} 张</div>` },
        { label: "问题", render: (row) => `<div style="max-width:360px">
            ${row.reason ? `<div>${esc(row.reason)}</div>` : '<div class="dim">（回执没写原因）</div>'}
            ${row.copy_issue ? `<div class="hint" style="color:#dc2626">⚠ ${esc(row.copy_issue.slice(0, 50))}</div>` : ""}
            ${row.auto_state ? `<div class="hint" style="color:${row.auto_state === "manual" ? "#dc2626" : "#b45309"}">自动处理：${esc(row.auto_note || row.auto_state)}</div>` : ""}
            ${row.regen_plan ? '<div class="hint">补图排队中</div>' : ""}</div>` },
        { label: "状态", render: (row) => `<div>${POST_LABEL[row.status] || esc(row.status)}</div>
            <div class="hint">搜推：${esc(FIND_SOUTUI[row.soutui_status] ?? row.soutui_status)}
              · 光合：${esc(PUBLISH_LABEL[row.publish] || row.publish || "—")}</div>` },
        { label: "批次", render: (row) => `<span class="mono">${esc(String(row.run_id).slice(-10))}</span>
            <div class="hint">${esc(fmt.time(row.run_created))}</div>` },
        { label: "", render: (row) => `<button class="btn btn-sm" data-act="bs-open" data-id="${esc(row.run_id)}"
            data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}"
            title="打开这一篇所在的批次，自动滚到这一篇：可以逐张看图、手动挑图再发">打开所在批次</button>` },
      ], rows, { onEmpty: "这一类没有篇。" })}
    </div>`;
}

function runsCard(runs) {
  return `
    <div class="card">
      <div class="card-head">
        <div><h3>最近批次</h3><p>点一行看每篇的出图结果与文案</p></div>
        <span class="chip plain">${fmt.n(runs.length)} 批</span>
          <button class="btn btn-primary btn-sm" data-act="bs-batch-runs-soutui">批量排队搜推发布（选中批次）</button>
      </div>
      ${table([
          {
            label: "",
            render: (row) => `<input type="checkbox" data-bs-run="${esc(row.run_id)}" />`,
          },
        {
          label: "批次",
          render: (row) => `<span class="strong mono">${esc(String(row.run_id).slice(0, 22))}</span>
            <div class="hint">${esc(row.mode)} · ${esc(row.style)} · ${esc(row.publish_mode)}
              · ${row.provider === "jimeng" ? "即梦" : "平台后端"}</div>`,
        },
        { label: "商品", render: (row) => esc(parseIds(row.product_ids).join(" / ")) },
        { label: "套数", render: (row) => esc(countLabelOf(row)) },
          { label: "总篇数", align: "right", render: (row) => `${fmt.n(totalPostsOf(row))} 篇` },
        { label: "点数", render: (row) => (Number(row.points) ? `${fmt.n(row.points)} 点`
          : (row.provider === "jimeng" ? '<span class="dim">即梦</span>' : "0 点")) },
        { label: "状态", render: (row) => statusChip(row.status) },
        { label: "时间", render: (row) => `<span class="dim">${esc(fmt.time(row.created_at))}</span>` },
        {
          label: "",
          render: (row) => `<button class="btn btn-sm" data-act="bs-open"
            data-id="${esc(row.run_id)}">查看</button>`,
        },
      ], runs, { onEmpty: "还没有生图批次：在上面填商品后点「开跑（出图）」。" })}
    </div>`;
}

function soutuiIssue(post) {
  if (isSoutuiMerge(post) && post.soutui_status === "queued") return post.soutui_detail || {};
  if (!["failed", "selfcheck", "slot_full"].includes(post.soutui_status)) return {};
  return post.soutui_detail || {};
}

function isLowQualityAi(label) {
  return /劣质\s*AI/i.test(label || "");
}

// 勾选代表保留。只默认排除已匹配到原图的劣质 AI 角标，同商品的不同批次独立。
function imageSelection(post) {
  const key = `${post.product_id}:${post.idx}`;
  const merged = isSoutuiMerge(post);
  const flags = soutuiIssue(post).images || {};
  const version = JSON.stringify([post.run_id, post.image_revision, post.image_keys,
    ...(merged ? [] : [post.soutui_at, post.soutui_status, flags])]);
  const cached = view.picks[key];
  if (!merged && cached?.version === version) return cached;
  const candidates = cached?.version === version ? cached.keep : (post.image_urls || []).map((_, i) => i);
  const keep = candidates
    .filter(i => !isLowQualityAi(flags[i + 1]));
  return { version, keep };
}

function regenLabel(remaining, total) {
  return remaining > 0 && remaining < total ? `补图 ${total - remaining} 张` : "重出整篇";
}

function isSoutuiMerge(post) {
  return post.publish === "soutui_only";
}

function postLabel(post) {
  const idx = fmt.n(post.idx);
  return isSoutuiMerge(post) ? `合并篇 ${idx}` : `第 ${idx} 篇`;
}

function postImageLabel(post, index, reason) {
  const source = post.soutui_sources?.[index];
  return `${postLabel(post)} · 第 ${index + 1} 张`
    + (source ? ` · 来自第 ${source.idx} 篇第 ${source.image_number} 张` : "")
    + (reason ? ` · 搜推提示：${reason}` : "");
}

function soutuiButtons(row) {
  return `<button class="btn btn-sm" data-act="bs-soutui-image" data-id="${esc(row.run_id)}"
    data-pid="${esc(row.product_id)}" data-idx="${esc(row.idx)}" data-dry="1">搜推图文自检</button>
    <button class="btn btn-sm" data-act="bs-soutui-image" data-id="${esc(row.run_id)}"
    data-pid="${esc(row.product_id)}" data-idx="${esc(row.idx)}" data-dry="0">搜推发图文</button>`;
}

function postThumbs(post) {
  const urls = post.image_urls || [];
  if (!urls.length) return "";
  const images = soutuiIssue(post).images || {};
  const { keep } = imageSelection(post);
  const key = `${post.product_id}:${post.idx}`;
  return `<div class="bs-thumbs">${urls.map((url, i) => {
    const reason = images[i + 1];
    const label = postImageLabel(post, i, reason);
    return `<div class="bs-thumb"><button type="button" data-bs-preview="${esc(url)}" data-bs-pid="${esc(post.product_id)}"
      title="商品 ${esc(post.product_id)} · ${esc(label)}" aria-label="放大${esc(label)}"
      class="${reason ? "bs-flagged" : ""}">
      <img src="${esc(thumbSrc(url))}" alt="${esc(label)}" loading="lazy" />
      ${reason ? `<span>第${i + 1}张</span>` : ""}</button>
      <label title="${isSoutuiMerge(post) ? "勾选参与搜推发布" : "勾选保留，取消勾选可补图"}">
        <input type="checkbox" data-bs-thumb data-key="${esc(key)}" data-i="${i}"
          aria-label="保留${esc(label)}" ${keep.includes(i) ? "checked" : ""}
          ${post.status === "generated" ? "" : "disabled"} />
      </label></div>`;
  }).join("")}</div>`;
}

function detailCard(detail) {
  if (!detail) return `<div class="card"><div class="card-body">批次不存在。</div></div>`;
  const run = detail.run || {};
  const summary = detail.summary || {};
  const posts = Array.isArray(detail.posts) ? detail.posts : [];
  // 搜推状态筛选（2026-12-08）：批次头只汇总出图状态，搜推成败得单独筛出来看
  const soutuiFilter = view.soutuiFilter || "";
  const shownPosts = soutuiFilter
    ? posts.filter((row) => (String(row.soutui_status || "") || "__empty__") === soutuiFilter)
    : posts;
  const soutuiCounts = posts.reduce((acc, row) => {
    const key = String(row.soutui_status || "") || "__empty__";
    acc[key] = (acc[key] || 0) + 1;
    return acc;
  }, {});
  const SOUTUI_LABEL = { published: "已发布", failed: "失败", slot_full: "坑位已满",
    queued: "发布中", selfcheck: "仅自检", __empty__: "未发" };
  const items = Array.isArray(detail.items) ? detail.items : [];
  const reviewable = posts.filter((post) => post.status === "generated" && post.publish === "pending");
  const failedCount = posts.filter((post) => post.status === "failed").length;
  // 文案面料和商品标题对不上的篇（发布时会被拦下）
  const copyIssueCount = posts.filter((post) => post.copy_issue
    && !isSoutuiMerge(post) && post.publish !== "published" && post.soutui_status !== "published").length;
  // 还在跑/还可能开跑的篇：终止按钮只在有活干的时候出现
  const liveCount = posts.filter((post) => ["new", "submitted", "generating"].includes(post.status)).length;
  // 被「终止这批」取消掉的篇：可以原地恢复（暂停 → 继续）
  const cancelledCount = posts.filter((post) => post.status === "cancelled").length;
  // 已归档（标记为不再处理）的篇：不计入看板「需要人工处理」，行里给「恢复」按钮
  const archivedCount = posts.filter((post) => post.archived_at).length;
  const preview = items.map((item) => {
    const scenes = Array.isArray(item.scenes) ? item.scenes : [];
    const copies = Array.isArray(item.copies) ? item.copies : [];
    return `
      <div class="card">
        <div class="card-head">
          <div><h3>商品 ${esc(item.product_id)}</h3>
            <p>主图 key：${esc(String(item.input_oss_key || "—").slice(0, 28))}</p></div>
          <span class="chip plain">场景 ${scenes.length} · 文案 ${copies.length}</span>
        </div>
        <div class="card-body">
          ${scenes.map((scene, index) => `
            <div class="hint mt-8">
              <strong>场景 ${index + 1}</strong>：${esc(scene.zh || "—")}
              <div class="dim mono">${esc(String(scene.en || "").slice(0, 220))}</div>
            </div>`).join("") || '<span class="hint">场景还没规划好。</span>'}
          ${item.error ? `<div class="hint" style="color:#dc2626">${esc(item.error)}</div>` : ""}
        </div>
      </div>`;
  }).join("");

  const spaceReady = posts.filter((post) => post.publish === "space_ready");

  return `
    ${spaceReady.length ? notice(`这 ${spaceReady.length} 篇的图已经在<strong>淘宝图片空间</strong>里了（关键词见下表）。
      两条路：① 勾选后点 <strong>「批量光合发布」</strong>，中台会逐篇开编辑器填图填文案并点发布；
      ② 人工到发布页选图发布，发完回「发布中心 → 买家秀待办」点「标记已发布」。
      想先看效果就点「批量光合自检」——只填不点发布。`) : ""}
    <div class="card">
      <div class="card-head">
        <div><h3>批次 ${esc(String(run.run_id || "").slice(0, 22))}</h3>
          <p>${esc(summary.line || "")}${summary.merged ? ` · 搜推合并 ${fmt.n(summary.merged)} 篇` : ""}</p>
          <p>勾选保留，搜推标出的劣质 AI 图默认不选。${run.provider === "jimeng" ? "补图只替换未勾选的图片。" : "平台通道仅支持整篇重出。"}</p></div>
        <div class="toolbar">
          ${spaceReady.length ? `<a class="btn btn-sm" target="_blank" rel="noopener"
            href="https://qn.taobao.com/home.htm/material-center/mine-material/sucai-tu">打开图片空间</a>` : ""}
          <label class="field" style="margin:0;min-width:220px">
            <input id="bs-video-prompt" type="text"
              placeholder="视频提示词（生视频用，可留空）" />
          </label>
          <label class="field" style="margin:0;min-width:200px">
            <input id="bs-link-product" type="text" placeholder="关联商品ID（光合发布用，可留空）" />
          </label>
          <label class="field" style="margin:0;display:flex;align-items:center;gap:6px">
            <input id="bs-all-pick" type="checkbox" />
            <span class="hint">全选可发篇</span>
          </label>
          <button class="btn btn-sm" data-act="bs-batch-guanghe" data-dry="1">批量光合自检<span
            id="bs-pick-count"></span></button>
          <button class="btn btn-primary btn-sm" data-act="bs-batch-guanghe" data-dry="0">批量光合发布<span
            id="bs-pick-count2"></span></button>
          <button class="btn btn-primary btn-sm" data-act="bs-guanghe-all" data-dry="0"
            title="不用一篇篇勾：整批已出图、还没发过光合的篇都用（被标劣质 AI 的图自动不选）">一键发布光合（整批）</button>
          <button class="btn btn-sm" data-act="bs-guanghe-all" data-dry="1"
            title="整批自检：只填不点发布">一键光合自检（整批）</button>
            <select id="bs-soutui-filter" class="btn btn-sm" style="min-width:170px">
              <option value="">搜推：全部（${fmt.n(posts.length)}）</option>
              ${Object.entries(soutuiCounts).sort((a, b) => b[1] - a[1])
                .map(([key, total]) => `<option value="${esc(key)}">${esc(SOUTUI_LABEL[key] || key)}（${fmt.n(total)}）</option>`)
                .join("")}
            </select>
          <button class="btn btn-primary btn-sm" data-act="bs-batch-soutui">批量搜推发布<span
            id="bs-pick-count3"></span></button>
          <button class="btn btn-sm" data-act="bs-soutui-merge"
            title="勾选同商品的多篇及其可用图片，合成一篇搜推草稿">合并选图</button>
          ${reviewable.length ? `<button class="btn btn-sm" data-act="bs-publish"
            data-id="${esc(run.run_id)}">整套上传图片空间</button>` : ""}
          ${reviewable.length ? `<button class="btn btn-sm" data-act="bs-discard"
            data-id="${esc(run.run_id)}">这批不发</button>` : ""}
          ${failedCount ? `<button class="btn btn-sm" data-act="bs-retry"
            data-id="${esc(run.run_id)}">重排失败篇（${fmt.n(failedCount)}）</button>` : ""}
          ${liveCount ? `<button class="btn btn-sm" data-act="bs-stop"
            data-id="${esc(run.run_id)}" data-live="${fmt.n(liveCount)}">终止这批（${fmt.n(liveCount)} 篇在跑）</button>` : ""}
          ${cancelledCount ? `<button class="btn btn-primary btn-sm" data-act="bs-resume"
            data-id="${esc(run.run_id)}" data-cancelled="${fmt.n(cancelledCount)}">恢复这批（${fmt.n(cancelledCount)} 篇已取消）</button>` : ""}
          ${copyIssueCount ? `<button class="btn btn-sm" data-act="bs-rewrite" data-id="${esc(run.run_id)}"
            style="color:#dc2626" title="这些篇的文案面料和商品标题对不上，发布时会被拦下">按商品标题重写面料不符的文案（${fmt.n(copyIssueCount)} 篇）</button>` : ""}
          ${archivedCount ? `<span class="chip plain" title="归档的篇不计入看板「需要人工处理」">已归档 ${fmt.n(archivedCount)} 篇</span>` : ""}
          <button class="btn btn-sm" data-act="bs-batch-archive" data-id="${esc(run.run_id)}"
            title="把勾选的篇标记为不再处理：不再计入看板「需要人工处理」，也不出现在跨批次找篇的各类列表里（可在行内点「恢复」拿回来）">标记为不再处理（归档）</button>
          <button class="btn btn-sm" data-act="bs-refresh">刷新</button>
        </div>
      </div>
      ${table([
        {
          label: "",
          render: (row) => {
            // 只有「光合正在发」和「没出图」不能勾；光合已发布的篇仍然可以发搜推
            const locked = ["guanghe_publishing"].includes(row.publish);
            const can = row.status === "generated" && !isSoutuiMerge(row);
            const soutui = String(row.soutui_status || "");
            return `<input type="checkbox" data-bs-pick="1" data-pid="${esc(row.product_id)}"
              data-idx="${esc(row.idx)}" data-pub="${esc(row.publish)}"
              data-soutui="${esc(soutui)}" data-copy="${row.copy_issue ? "1" : ""}"
              ${locked || !can ? "disabled" : ""} />`;
          },
        },
        { label: "篇", render: postLabel },
        {
          label: "商品",
          render: (row) => isSoutuiMerge(row) ? `<span class="mono">${esc(row.product_id)}</span>`
            : `<label class="bs-pick" title="勾选=这个商品的这一篇一起选中"
            style="display:inline-flex;align-items:center;gap:4px;cursor:pointer">
            <input type="checkbox" data-bs-pick-product="1" data-pid="${esc(row.product_id)}" />
            <span class="mono">${esc(row.product_id)}</span></label>`,
        },
        { label: "出图", render: (row) => `<div>${isSoutuiMerge(row) ? "已合并" : POST_LABEL[row.status] || row.status}
          ${row.soutui_sources?.length ? `<div class="hint">来源 ${row.soutui_sources.map(source =>
            `第 ${esc(source.idx)} 篇第 ${esc(source.image_number)} 张`).join("、")}</div>` : ""}
          ${row.replace_indices?.length ? `<div class="hint">重出第 ${row.replace_indices.map(i => i + 1).join("、")} 张</div>` : ""}
          ${POST_HINT[row.status] ? `<div class="hint">${esc(POST_HINT[row.status])}</div>` : ""}
          ${row.error ? `<div class="hint" style="color:#dc2626">${esc(String(row.error).slice(0, 60))}</div>` : ""}
          </div>${postThumbs(row)}` },
        { label: "张数", render: (row) => `<span data-bs-count="${esc(row.product_id)}:${row.idx}"></span>` },
        { label: "标题", render: (row) => `<span class="dim">${esc(String(row.title || "—").slice(0, 24))}</span>
          ${row.copy_issue ? `<div class="hint" style="color:#dc2626" title="发布时会被拦下：${esc(row.copy_issue)}">⚠ ${esc(String(row.copy_issue).slice(0, 40))}</div>` : ""}
          ${row.copy_issue && !isSoutuiMerge(row) ? `
            <button class="btn btn-sm" data-act="bs-rewrite" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}"
              title="按商品标题重写这一篇的标题、正文和话题（面料只用商品标题里的词）">按商品标题重写文案</button>` : ""}` },
        { label: "发布", render: (row) => `${PUBLISH_LABEL[row.publish] || esc(row.publish)}
          ${row.archived_at ? `<div class="hint">
            <span class="chip plain">已归档（不再处理）</span>
            <button class="hint" data-act="bs-unarchive" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}"
              style="border:0;background:none;padding:0;margin-left:4px;cursor:pointer">恢复</button></div>` : ""}
          ${row.soutui_status ? `<div class="hint">搜推
            <span class="chip ${row.soutui_status === "published" ? "pass"
              : (row.soutui_status === "failed" ? "err" : "warn")}">${
              {published: "已发布", queued: "发布中", failed: "失败", selfcheck: "自检",
                slot_full: "坑位已满", deleted: "已删除"}[row.soutui_status]
              || esc(row.soutui_status)}</span>
            ${row.soutui_status === "published" && row.soutui_content_id ? `<button class="hint"
              data-act="bs-soutui-delete" data-id="${esc(row.run_id)}" data-pid="${esc(row.product_id)}"
              data-idx="${fmt.n(row.idx)}" style="border:0;background:none;padding:0;cursor:pointer;color:#dc2626"
              title="到搜推素材管理删掉这篇已发布的图文（素材ID ${esc(row.soutui_content_id)}）；删后可重新提交">删除搜推帖</button>` : ""}
            ${row.soutui_content_id ? `<div class="hint">素材ID <span class="mono">${esc(row.soutui_content_id)}</span></div>` : ""}</div>` : ""}
          ${soutuiIssue(row).reason ? `<div class="bs-soutui-reason">${esc(soutuiIssue(row).reason)}</div>` : ""}
          ${row.auto_fix && row.auto_fix.state ? `<div class="hint" title="${esc((row.auto_fix.log || []).join("\n"))}"
            style="color:${row.auto_fix.state === "manual" ? "#dc2626" : (row.auto_fix.state === "done" ? "#16a34a" : "#b45309")}">
            ${{ republished: "自动重发中", regen: "自动重新生图中", manual: "需人工", done: "自动处理完成" }[row.auto_fix.state] || "自动处理"}：${esc(String(row.auto_fix.note || "").slice(0, 60))}</div>` : ""}
          ${row.guanghe_work_id ? `<div class="hint">光合作品
            <span class="mono">${esc(row.guanghe_work_id)}</span>
            <span class="chip ${row.guanghe_work_status === "审核通过" || row.guanghe_work_status === "已发布"
              ? "pass" : (row.guanghe_work_status === "未通过" ? "err" : "warn")}"
              style="margin-left:4px">${esc(row.guanghe_work_status || "未核对")}</span></div>` : ""}
          ${row.publish === "space_ready" ? '<div class="hint">待人工发布</div>' : ""}
          ${row.publish === "upload_failed" && row.error ? `<div class="hint" style="color:#dc2626">${esc(String(row.error).slice(0, 50))}</div>` : ""}
          ${row.video_status ? `<div class="hint">视频：${row.video_status === "ready" ? "已生成" : (row.video_status === "generating" ? "生成中…" : "失败")}${
            row.video_key ? ` <a href="/api/buyershow/image?key=${encodeURIComponent(row.video_key)}"
              target="_blank" rel="noopener">播放</a>` : ""}</div>
            ${row.video_status === "ready" ? `<div class="hint">发到：
              <button class="hint" data-act="bs-video-publish" data-target="guanghe"
                data-id="${esc(row.run_id)}" data-pid="${esc(row.product_id)}"
                data-idx="${fmt.n(row.idx)}" style="border:0;background:none;padding:0;cursor:pointer">光合</button>
              ·
              <button class="hint" data-act="bs-video-publish" data-target="main"
                data-id="${esc(row.run_id)}" data-pid="${esc(row.product_id)}"
                data-idx="${fmt.n(row.idx)}" style="border:0;background:none;padding:0;cursor:pointer">主图视频位</button>
              ·
              <button class="hint" data-act="bs-video-publish" data-target="soutui"
                data-id="${esc(row.run_id)}" data-pid="${esc(row.product_id)}"
                data-idx="${fmt.n(row.idx)}" style="border:0;background:none;padding:0;cursor:pointer"
                title="走素材中心 → 发布素材 ▾ → 发视频 → 确认">搜推素材位</button>
            </div>` : ""}` : ""}
          ${row.archive_dir ? `<button class="hint" data-act="bs-copy-path"
            data-path="${esc(row.archive_dir)}" title="点击复制：${esc(row.archive_dir)}"
            style="border:0;background:none;padding:0;cursor:pointer;text-align:left">📁 ${esc(String(row.archive_dir).split("\\").pop() || "共享盘")}</button>` : ""}` },
        {
          label: "操作",
          render: (row) => (isSoutuiMerge(row) ? (
            ["published", "queued"].includes(row.soutui_status) ? '<span class="dim">—</span>'
              : `<div class="toolbar">${soutuiButtons(row)}</div>`
          ) : row.status === "generated" ? `<div class="toolbar">
            <button class="btn btn-sm" data-act="bs-copy" data-channel="soutui" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}">复制搜推</button>
            <button class="btn btn-sm" data-act="bs-copy" data-channel="guanghe" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}">复制光合</button>
            ${row.publish === "space_ready" ? `<a class="btn btn-sm" target="_blank" rel="noopener"
              href="https://qn.taobao.com/home.htm/material-center/mine-material/sucai-tu">图片空间</a>` : ""}
            <button class="btn btn-sm" data-act="bs-video" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}">生视频</button>
            <button class="btn btn-sm" data-act="bs-regen" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}"
              data-revision="${esc(row.image_revision || "")}" data-provider="${esc(run.provider)}"
              title="生成会消耗积分，确认前可核对图号">${run.provider === "jimeng"
                ? regenLabel(imageSelection(row).keep.length, (row.image_urls || []).length) : "重出整篇"}</button>
            <button class="btn btn-sm" data-act="bs-guanghe" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}"
              data-dry="1">光合自检</button>
            <button class="btn btn-sm" data-act="bs-guanghe" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}"
              data-dry="0">光合发布</button>
            ${soutuiButtons(row)}
            <button class="btn btn-primary btn-sm" data-act="bs-mark" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}">标记已发布</button>
          </div>` : row.status === "failed" ? `<button class="btn btn-sm" data-act="bs-retry"
            data-id="${esc(row.run_id)}" data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}">${
            row.replace_indices?.length ? `重试补图 ${row.replace_indices.length} 张` : "重排本篇"}</button>`
            : '<span class="dim">—</span>'),
        },
      ], shownPosts, { onEmpty: soutuiFilter ? "没有符合该搜推状态的篇。" : "这批还没有篇。" })}
    </div>

    <div class="card">
      <div class="card-head">
        <div><h3>出图结果</h3>
          <p>与上方出图列同步，只有勾选的图片参与发布。点图放大，← → 切换，Esc 关闭。</p></div>
        <span class="chip plain">${fmt.n(posts.reduce((sum, row) => sum + (row.image_keys || []).length, 0))} 张</span>
      </div>
      <div class="card-body">
        <div class="bs-wall">
          ${posts.flatMap((post) => {
            const key = `${post.product_id}:${post.idx}`;
            const { keep } = imageSelection(post);
            const images = soutuiIssue(post).images || {};
            return (post.image_urls || []).map((url, index) => `
            <figure class="bs-item" data-pid="${esc(post.product_id)}" data-idx="${esc(post.idx)}" title="${index === 0 ? '商品 ' + esc(post.product_id) + ' · ' + esc(postLabel(post)) + ' · 共 ' + fmt.n((post.image_urls || []).length) + ' 张' : ''}"${index === 0 ? ' style="cursor:help"' : ''}>
              <label class="bs-pick" title="勾选这张一起发布">
                <input type="checkbox" data-bs-img="1" data-key="${esc(key)}"
                  data-i="${fmt.n(index)}"
                  ${keep.includes(index) ? "checked" : ""} ${post.status === "generated" ? "" : "disabled"} />
              </label>
              <img src="${esc(url)}" alt="商品 ${esc(post.product_id)} · ${esc(postImageLabel(post, index, images[index + 1]))}" loading="lazy" />
              <figcaption>商品 ${esc(post.product_id)} · ${esc(postLabel(post))} · ${fmt.n(index + 1)}/${fmt.n((post.image_urls || []).length)}
                <span class="hint" data-bs-count="${esc(key)}"></span>
                ${images[index + 1] ? `<strong class="bs-soutui-reason">搜推 · ${esc(images[index + 1])}</strong>` : ""}
              </figcaption>
            </figure>`);
          }).join("") || '<span class="hint">还没有出图。</span>'}
        </div>
      </div>
    </div>
    ${preview}
  `;
}

function parseIds(raw) {
  try {
    const value = JSON.parse(raw || "[]");
    return Array.isArray(value) ? value.map(String) : [];
  } catch {
    return [];
  }
}

/** 解析商品输入：每行 `商品ID [套数] [主图地址]`（空格/制表符/逗号/分号分隔都认）。
 *  第一个数字 token = 商品ID；后面纯数字（1~20）= 该商品自己的套数；http(s)/路径 = 主图。
 *  套数还可以写成显式形式：`商品ID*3` / `商品ID×3` / `商品ID=3` —— 一眼不会看错（2026-12-18 加）。
 *  同一行写多个商品也行（逗号/分号隔开），但套数只跟在自己那个商品 ID 后面。
 *  **行内写了套数就按行内**，没写才用页面上的「默认套数」。 */
function parseProducts(text) {
  const rows = [];
  String(text || "").split(/\n+/).forEach((line) => {
    const trimmed = line.trim();
    if (!trimmed) return;
    // 先把 `ID*3` / `ID×3` / `ID=3` 拆成两个 token，后面按同一套规则走
    const expanded = trimmed
      .replace(/([0-9]{6,20})\s*[*×=]\s*([0-9]{1,2})(?![0-9])/g, "$1 $2")
      .replace(/\s+/g, " ");
    const tokens = expanded.split(/[\s,，;；]+/).filter(Boolean);
    let index = 0;
    while (index < tokens.length) {
      const token = tokens[index];
      if (!/^[0-9]{6,20}$/.test(token)) { index += 1; continue; }
      const row = { product_id: token, image: "", count: 0 };
      let cursor = index + 1;
      while (cursor < tokens.length) {
        const next = tokens[cursor];
        if (/^[0-9]{6,20}$/.test(next)) break;                        // 下一个商品 ID
        if (/^https?:\/\//i.test(next) || /[\\/]/.test(next)) {        // 主图地址 / 本地路径
          row.image = next;
        } else if (/^[0-9]{1,2}$/.test(next) && Number(next) >= 1) {   // 这个商品的套数
          row.count = Math.min(20, Number(next));
        }
        cursor += 1;
      }
      rows.push(row);
      index = cursor;
    }
  });
  return rows;
}

/** 把「这次到底要出多少」写清楚：开批前先看一眼，免得「行内 3 / 默认 4」到底算哪个说不清。 */
function parsePreviewText(rows, defaultCount) {
  if (!rows.length) return "还没识别到商品 ID：每行要以商品 ID 开头（如 1097022831204 或 1097022831204*3）";
  const fallback = Math.max(1, Number(defaultCount) || 4);
  const parts = rows.map((row) => (row.count
    ? `${row.product_id}→${row.count} 套（行内写的）`
    : `${row.product_id}→${fallback} 套（用默认套数）`));
  const total = rows.reduce((sum, row) => sum + (row.count || fallback), 0);
  return `将出图：${parts.join("、")}｜共 ${rows.length} 个商品 · ${total} 篇 · ${total * 4} 张图（每篇 4 张）`;
}

/** 批次里的每个商品套数（JSON 存在 buyershow_runs.counts）：{"商品ID": 篇数}。 */
function parseCounts(value) {
  if (value && typeof value === "object") return value;
  try {
    const parsed = JSON.parse(String(value || "{}"));
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

/** 这个批次总共多少篇：每个商品自己的套数相加（没配的用 run.count）。 */
function totalPostsOf(row) {
  const ids = parseIds(row.product_ids);
  const counts = parseCounts(row.counts);
  const fallback = Number(row.count) || 0;
  return ids.reduce((sum, pid) => sum + (Number(counts[pid]) || fallback), 0);
}

/** 套数列的展示：大家一样就写「4 套」，不一样就列出来（1097022831204×3）。 */
function countLabelOf(row) {
  const ids = parseIds(row.product_ids);
  const counts = parseCounts(row.counts);
  const used = ids.map((pid) => Number(counts[pid]) || Number(row.count) || 0);
  const unique = [...new Set(used)];
  if (unique.length <= 1) return `${fmt.n(unique[0] || 0)} 套`;
  return ids.map((pid, i) => `${pid}×${used[i]}`).join(" ");
}

function bind(root, ctx, info = {}) {
  // 通道/单价/余额在 render 里查过，这里只读：bind 是模块级函数，拿不到 render 的局部变量
  const currentProvider = info.provider || "platform";
  const unitPoints = Number(info.unitPoints) || 4;
  const balance = Number(info.balance) || 0;
  // 搜推状态筛选：选中值存在模块级 view 里，reload 后仍然保留
  const findAll = root.querySelector("#bs-find-all");
  if (findAll) {
    findAll.addEventListener("change", () => {
      root.querySelectorAll("input[data-bs-find]").forEach((box) => { box.checked = findAll.checked; });
    });
  }
  const findQuery = root.querySelector("#bs-find-q");
  if (findQuery) {
    findQuery.addEventListener("keydown", (event) => {
      if (event.key === "Enter") root.querySelector('[data-act="bs-find-go"]')?.click();
    });
  }
  const soutuiSelect = root.querySelector("#bs-soutui-filter");
  if (soutuiSelect) {
    soutuiSelect.value = view.soutuiFilter || "";
    soutuiSelect.addEventListener("change", async (event) => {
      view.soutuiFilter = event.target.value || "";
      await ctx.reload();
    });
  }
  // 商品输入的实时解析：把「每个商品到底出几套、总共几篇」直接写在输入框下面，
  // 免得「行内有 3 套、默认又是 4 套」到底算哪个说不清（2026-12-18 用户提的歧义）
  const paintParsePreview = () => {
    const box = root.querySelector("#bs-parse-preview");
    const input = root.querySelector("#bs-products");
    const defaultBox = root.querySelector("#bs-count");
    if (!box || !input) return;
    const defaultCount = Math.max(1, Math.min(20, Number(defaultBox && defaultBox.value) || 4));
    const now = root.querySelector("#bs-count-now");
    if (now) now.textContent = String(defaultCount);
    const rows = parseProducts(input.value);
    box.textContent = parsePreviewText(rows, defaultCount);
    box.style.color = rows.length ? "" : "#b45309";
    // 行内都写了套数 → 默认套数用不上，用 tooltip 说明一下
    const overridden = rows.length > 0 && rows.every((row) => row.count);
    if (defaultBox) {
      defaultBox.title = overridden ? "本批每个商品都在行内写了套数，这个默认值用不上" : "";
    }
  };
  const productsBox = root.querySelector("#bs-products");
  const countBox = root.querySelector("#bs-count");
  if (productsBox) {
    productsBox.addEventListener("input", paintParsePreview);
    productsBox.addEventListener("change", paintParsePreview);
  }
  if (countBox) countBox.addEventListener("input", paintParsePreview);
  paintParsePreview();
  guard(root, async (action, data) => {
    if (view.busy) {
      // 不要静默返回：静默会被当成「点了没反应」
      toast("上一步还在处理，等它回执后再点", "warn");
      return;
    }
    try {
      if (action === "bs-open") {
        view.runId = data.id;
        // 从「跨批次找篇」点进来：进去后滚到这一篇并高亮；搜推筛选清空，免得这篇被筛掉看不见
        view.focus = data.pid ? { pid: data.pid, idx: String(data.idx) } : null;
        if (view.focus) view.soutuiFilter = "";
        await ctx.reload();
        return;
      }
      if (action === "bs-back") {
        view.runId = "";
        await ctx.reload();
        return;
      }
      if (action === "bs-refresh") {
        await ctx.reload();
        return;
      }
      if (action === "bs-token") {
        view.busy = true;
        const started = await ws.buyershowToken();
        toast(started.message || "已排队读 token，等执行端回执（约 10 秒）", "ok");
        view.busy = false;
        return;
      }
      if (action === "bs-start") {
        const parsed = parseProducts(root.querySelector("#bs-products").value);
        if (!parsed.length) {
          toast("请填商品 ID（主图可留空）", "err");
          return;
        }
        const count = Number(root.querySelector("#bs-count").value) || 4;
        // 每个商品自己的套数：输入里写了就用它，没写的落到默认套数
        const counts = {};
        parsed.forEach((row) => { if (row.count) counts[row.product_id] = row.count; });
        const products = parsed.map((row) => ({ product_id: row.product_id, image: row.image }));
        const totalPosts = parsed.reduce((sum, row) => sum + (row.count || count), 0);
        const perProduct = parsed.map((row) => (row.count
          ? `${row.product_id}×${row.count}（行内）`
          : `${row.product_id}×${count}（默认）`)).join("、");
        const style = root.querySelector("#bs-style").value;
        const prompts = root.querySelector("#bs-prompts").value
          .split(/[,，]/).map((item) => item.trim()).filter(Boolean);
        const providerChoice = root.querySelector("#bs-provider");
        const chosen = (providerChoice || {}).value || currentProvider;
        const quote = chosen === "jimeng"
          ? "消耗即梦积分，不扣中台点数"
          : `按 ${unitPoints} 点/篇，预计 ${totalPosts * unitPoints} 点（余额 ${balance} 点）`;
        const ok = await confirmAction(
          `给 ${parsed.length} 个商品共出 ${totalPosts} 篇（每篇 4 张，${style === "model" ? "真人穿着" : "静物"}）？`
          + `${quote}。\n${perProduct}`,
          { okText: "开始出图" });
        if (!ok) return;
        view.busy = true;
        if (providerChoice && providerChoice.value !== currentProvider) {
          await ws.buyershowSetProvider(providerChoice.value);
        }
        const started = await ws.buyershowStart({
          products, count, style, prompts, publish_mode: "review", mode: "free",
          counts: Object.keys(counts).length ? counts : null,
          shop: (ctx && ctx.state && ctx.state.shop) || "",
        });
        view.busy = false;
        if (started.ok) {
          view.runId = started.run_id;
          const spent = (started.provider === "jimeng" || Number(started.unit_points) === 0)
            ? "即梦积分，不扣中台点数" : `报价 ${started.quote_points} 点`;
          const collecting = started.collecting || [];
          toast(`已开跑：${started.run_id}（${spent}）`, "ok");
          if (collecting.length) {
            toast(`其中 ${collecting.length} 个商品素材库里没有主图：已自动派「采集商品素材」，`
              + "采完会自动重排出图，不用手工补采", "warn");
          }
          await ctx.reload();
        }
        return;
      }
      if (action === "bs-publish") {
        const detail = await ws.buyershowState(data.id);
        const selected = (detail.posts || [])
          .filter((post) => post.status === "generated" && post.publish === "pending")
          .filter((post) => imageSelection(post).keep.length === 4)
          .map((post) => `${post.product_id}:${post.idx}`);
        if (!selected.length) {
          toast("图片空间仅上传整套 4 张，当前没有符合条件的篇", "err");
          return;
        }
        const ok = await confirmAction(
          `上传勾满 4 张的 ${selected.length} 篇到图片空间？未勾满的篇会跳过。`,
          { okText: "提交发布" });
        if (!ok) return;
        view.busy = true;
        const result = await ws.buyershowReview({ run_id: data.id, action: "publish", selected });
        view.busy = false;
        toast(`已排队上传图片空间 ${result.queued || 0} 篇；执行端会逐篇回执`, "ok");
        await ctx.reload();
        return;
      }
      if (action === "bs-copy-path") {
        const path = data.path || "";
        if (!path) return;
        try {
          await navigator.clipboard.writeText(path);
          toast(`共享盘路径已复制：${String(path).split("\\").pop()}`, "ok");
        } catch {
          toast(`共享盘路径：${path}`, "err");
        }
        return;
      }
      if (action === "bs-video-publish") {
        const target = data.target || "guanghe";
        const label = { guanghe: "光合「发视频」", main: "千牛主图视频位", soutui: "搜推素材位" }[target] || target;
        if (target === "soutui") {
          toast("搜推素材位还没接入执行端（只能出发布包），需要人工上传", "err");
          return;
        }
        const ok = await confirmAction(
          `把商品 ${data.pid} 第 ${data.idx} 篇的视频发到「${label}」？`,
          { okText: "排队", danger: target === "guanghe" });
        if (!ok) return;
        view.busy = true;
        try {
          const result = await ws.buyershowVideoPublish({
            run_id: data.id || view.runId, product_id: data.pid, idx: Number(data.idx),
            target, dry_run: false,
          });
          toast(result.message || "已排队", "ok");
        } finally {
          view.busy = false;
        }
        await ctx.reload();
        return;
      }
      if (action === "bs-video") {
        const picks = picksForPost(root, data.pid, Number(data.idx));
        if (picks && picks.length === 0) {
          toast("先在出图结果里勾要用的图（1~9 张），再点生视频", "err");
          return;
        }
        const promptInput = root.querySelector("#bs-video-prompt");
        const prompt = (promptInput && promptInput.value || "").trim();
        const count = picks ? picks.length : 4;
        const ok = await confirmAction(
          `用商品 ${data.pid} 第 ${data.idx} 篇的 ${count} 张图生成一条短视频？`
          + `（即梦 Seedance 2.5，3:4 / 720p / 8 秒，实测约 100 即梦积分/条）`
          + (prompt ? `提示词：${prompt.slice(0, 40)}` : "（没填提示词，按画面自然运动生成）"),
          { okText: "开始生成", danger: true });
        if (!ok) return;
        view.busy = true;
        try {
          const result = await ws.buyershowVideo({
            run_id: data.id || view.runId, product_id: data.pid, idx: Number(data.idx),
            picks, prompt, duration: 8,
          });
          toast(`已开跑：${result.images} 张图 → 视频（后台生成，约 1~3 分钟）`, "ok");
        } finally {
          view.busy = false;
        }
        await ctx.reload();
        return;
      }
      if (action === "bs-guanghe-all") {
        // 2026-12-21 运营要求：一批里已经发过搜推的篇，再发光合不用一篇篇勾图 → 一键整批发。
        // 规则：已出图 + 没发过光合（也不是合并篇）+ 有能用的图；被标劣质 AI 的图自动不选。
        const dryRun = data.dry === "1";
        const allPosts = Array.isArray(info.detail?.posts) ? info.detail.posts : [];
        const plan = [];
        const skipped = [];
        const name = (row) => `${row.product_id}#${row.idx}`;
        for (const post of allPosts) {
          const urls = Array.isArray(post.image_urls) ? post.image_urls : [];
          const keep = imageSelection(post).keep;
          if (post.archived_at) { skipped.push(`${name(post)}：已归档`); continue; }
          if (isSoutuiMerge(post)) { skipped.push(`${name(post)}：合并篇只发搜推`); continue; }
          if (post.status !== "generated" || post.regen_plan) {
            skipped.push(`${name(post)}：还没出完图`); continue;
          }
          if (["published", "guanghe_publishing", "uploading", "guanghe_selfcheck"].includes(post.publish)) {
            skipped.push(`${name(post)}：已经发过/在发`); continue;
          }
          if (!keep.length) { skipped.push(`${name(post)}：没有能用的图`); continue; }
          if (!dryRun && post.copy_issue) { skipped.push(`${name(post)}：文案面料不符，先重写文案`); continue; }
          plan.push({ post, picks: keep.length === urls.length ? null : keep });
        }
        if (!plan.length) {
          toast(`整批没有可发光合的篇：${skipped.slice(0, 3).join("；")}`, "err");
          return;
        }
        const linkInput = root.querySelector("#bs-link-product");
        const linkId = (linkInput && linkInput.value || "").trim();
        const totalImages = plan.reduce((sum, item) => sum + (item.picks ? item.picks.length : 4), 0);
        const ok = await confirmAction(
          `${dryRun ? "整批光合自检：只填不点发布" : "整批一键发到淘宝光合"}，共 ${plan.length} 篇 / `
          + `${totalImages} 张图（被标劣质 AI 的图自动不选，约 1.5 分钟/篇）`
          + (skipped.length ? `；跳过 ${skipped.length} 篇` : "")
          + `${linkId ? `，关联商品 ${linkId}` : ""}${dryRun ? "" : "。继续吗？"}`,
          { okText: dryRun ? "开始自检" : "一键发布", danger: !dryRun });
        if (!ok) return;
        view.busy = true;
        const done = [];
        const failed = [];
        for (const item of plan) {
          try {
            const result = await ws.buyershowGuanghe({
              run_id: info.detail?.run?.run_id || view.runId, product_id: item.post.product_id,
              idx: item.post.idx, dry_run: dryRun, link_product_id: linkId, picks: item.picks,
            });
            done.push(`${name(item.post)}（${String(result.rpa_id || "").slice(0, 8)}）`);
          } catch (error) {
            failed.push(`${name(item.post)}：${error.message || "排队失败"}`);
          }
        }
        view.busy = false;
        toast(`已排队 ${done.length} 篇${failed.length ? `，失败 ${failed.length} 篇` : ""}`
          + `${skipped.length ? `，跳过 ${skipped.length} 篇` : ""}`, failed.length ? "err" : "ok");
        if (failed.length) console.warn("[bs-guanghe-all] 失败：", failed);
        await ctx.reload();
        return;
      }
      if (action === "bs-batch-guanghe") {
        const dryRun = data.dry === "1";
        const pickedBoxes = [...root.querySelectorAll("input[data-bs-pick]:checked")]
          .filter((box) => box.dataset.pub !== "published" && box.dataset.pub !== "guanghe_publishing");
        // 真发布：面料不符的篇后端也会拦，这里先剔掉并说清楚；自检照常
        const copyBlocked = dryRun ? 0 : pickedBoxes.filter((box) => box.dataset.copy === "1").length;
        const picked = pickedBoxes.filter((box) => dryRun || box.dataset.copy !== "1")
          .map((box) => ({ product_id: box.dataset.pid, idx: Number(box.dataset.idx) }));
        if (copyBlocked) toast(`跳过 ${copyBlocked} 篇：文案面料和商品不符，先点「按商品标题重写文案」`, "warn");
        if (!picked.length) {
          if (!copyBlocked) toast("先勾选要发（或自检）的篇", "err");
          return;
        }
        const plan = picked.map((item) => ({ ...item, picks: picksForPost(root, item.product_id, item.idx) }));
        const empty = plan.filter((item) => item.picks && item.picks.length === 0);
        if (empty.length === plan.length) {
          toast("这些篇都没勾图，至少勾一张再发", "err");
          return;
        }
        const linkInput = root.querySelector("#bs-link-product");
        const linkId = (linkInput && linkInput.value || "").trim();
        const totalImages = plan.reduce((sum, item) => sum + (item.picks ? item.picks.length : 4), 0);
        const ok = await confirmAction(
          `${dryRun ? "批量自检：只填不点发布" : "批量真发布到淘宝光合"}` +
          `，共 ${plan.length} 篇 / ${totalImages} 张图（每篇一篇一张地做，约 1.5 分钟/篇）` +
          `${linkId ? `，关联商品 ${linkId}` : ""}。`,
          { okText: dryRun ? "开始自检" : "开始发布", danger: !dryRun });
        if (!ok) return;
        view.busy = true;
        const done = [];
        const failed = [];
        for (const item of plan) {
          if (item.picks && item.picks.length === 0) {
            failed.push(`${item.product_id}#${item.idx}：没勾图`);
            continue;
          }
          try {
            const result = await ws.buyershowGuanghe({
              run_id: data.id || view.runId, product_id: item.product_id, idx: item.idx,
              dry_run: dryRun, link_product_id: linkId, picks: item.picks,
            });
            done.push(`${item.product_id}#${item.idx}（${String(result.rpa_id || "").slice(0, 8)}）`);
          } catch (error) {
            failed.push(`${item.product_id}#${item.idx}：${error.message || "排队失败"}`);
          }
        }
        view.busy = false;
        toast(`已排队 ${done.length} 篇${failed.length ? `，失败 ${failed.length} 篇` : ""}`,
          failed.length ? "err" : "ok");
        if (failed.length) console.warn("[bs-batch-guanghe] 失败：", failed);
        await ctx.reload();
        return;
      }
      if (action === "bs-batch-runs-soutui") {
        // 跨批次批量排队搜推发布（2026-12-09 需求）
        // 只跳过「已发布」和「坑位已满」；其余已出图的篇全部排队，不限篇数、不限单商品条数。
        const runIds = [...root.querySelectorAll("input[data-bs-run]:checked")]
          .map((box) => box.dataset.bsRun).filter(Boolean);
        if (!runIds.length) {
          toast("先勾选要处理的批次", "warn");
          return;
        }
        const confirmed = await confirmAction(
          `对选中的 ${runIds.length} 个批次批量排队搜推发布？`
          + "会自动挑出「已出图、且搜推未发或失败」的篇，逐篇串行排队；"
          + "已发布、坑位已满或勾选不足 3 张的篇会跳过。", { okText: "开始排队", danger: true });
        if (!confirmed) return;
        view.busy = true;
        let queued = 0, failed = 0, skipped = 0, batches = 0, copyBlocked = 0;
        const failures = [];
        try {
          for (const runId of runIds) {
            let detail = null;
            try {
              detail = await ws.buyershowState(runId);
            } catch (error) {
              failures.push(`${runId}：读取失败 ${error.message || ""}`);
              continue;
            }
              try {
            batches += 1;
            const all = Array.isArray(detail.posts) ? detail.posts : [];
            const todo = (Array.isArray(all) ? all : []).filter((post) => post && post.status === "generated"
              && !isSoutuiMerge(post)
              && !["published", "slot_full"].includes(String(post.soutui_status || "")));
            skipped += all.length - todo.length;
            for (const post of todo) {
              if (!post || !post.product_id) { failed += 1; continue; }
              if (post.copy_issue) { copyBlocked += 1; continue; }
              const { keep } = imageSelection(post);
              if (keep.length < 3) { skipped += 1; continue; }
              try {
                await ws.buyershowSoutuiImage({
                  run_id: runId, product_id: post.product_id, idx: post.idx,
                  dry_run: false, picks: keep.length === post.image_urls.length ? null : keep,
                });
                queued += 1;
              } catch (error) {
                failed += 1;
                if (failures.length < 10) {
                  failures.push(`${runId} ${post.product_id}#${post.idx}：${error.message || "排队失败"}`);
                }
              }
            }
              } catch (error) {
                // 单个批次出错不影响后面的批次
                failures.push(`${runId}：该批次处理异常，已跳过（${error.message || ""}）`);
                continue;
              }
          }
        } finally {
          view.busy = false;
        }
        toast(`已排队 ${queued} 篇｜跳过 ${skipped} 篇（已发布、坑位满或选图不足）`
          + (copyBlocked ? `｜面料不符拦下 ${copyBlocked} 篇（进批次点「按商品标题重写」）` : "")
          + `｜失败 ${failed} 篇｜处理 ${batches} 个批次`, failed || copyBlocked ? "warn" : "ok");
        if (failures.length) console.warn("[bs-batch-runs-soutui]", failures);
        await ctx.reload();
        return;
      }
      if (action === "bs-soutui-merge") {
        const detail = info.detail;
        const boxes = [...root.querySelectorAll("input[data-bs-pick]:checked")];
        if (boxes.length < 2) {
          toast("请先勾选同一商品的至少两篇，再勾选要合并的图片", "warn");
          return;
        }
        const productId = boxes[0].dataset.pid;
        if (boxes.some(box => box.dataset.pid !== productId)) {
          toast("每次只能合并同一商品的篇，请取消其他商品的勾选", "warn");
          return;
        }
        const selected = new Set(boxes.map(box => Number(box.dataset.idx)));
        const sources = [];
        const ordered = detail.posts.filter(post => post.product_id === productId && selected.has(post.idx))
          .sort((left, right) => left.idx - right.idx);
        for (const post of ordered) {
          const picks = imageSelection(post).keep.map(index => index + 1);
          if (!picks.length) continue;
          if (post.status !== "generated" || post.replace_indices?.length || isSoutuiMerge(post)
              || ["queued", "published"].includes(post.soutui_status)) {
            toast(`第 ${post.idx} 篇暂不可用于合并，请取消勾选该篇`, "warn");
            return;
          }
          const flags = soutuiIssue(post).images || {};
          const flagged = picks.filter(position => isLowQualityAi(flags[position]));
          if (flagged.length) {
            toast(`第 ${post.idx} 篇第 ${flagged.join("、")} 张被搜推标为疑似劣质 AI，请取消这些图片的勾选`, "warn");
            return;
          }
          sources.push({ idx: post.idx, picks, image_revision: post.image_revision || "" });
        }
        if (sources.length < 2) {
          toast("至少从两篇各勾选一张可用图片", "warn");
          return;
        }
        const count = sources.reduce((sum, source) => sum + source.picks.length, 0);
        if (count < 3 || count > 9) {
          toast(`合并搜推需要 3–9 张图，当前选了 ${count} 张，请调整勾选`, "warn");
          return;
        }
        const positions = sources.map(source => `第 ${source.idx} 篇第 ${source.picks.join("、")} 张`).join("，");
        const ok = await confirmAction(
          `将商品 ${productId} 的 ${count} 张图合成一篇搜推草稿（${positions}）。文案取第 ${sources[0].idx} 篇。`,
          { okText: "创建搜推草稿" });
        if (!ok) return;
        view.busy = true;
        try {
          const result = await ws.buyershowSoutuiMerge({
            run_id: detail.run.run_id, product_id: productId, sources,
          });
          view.soutuiFilter = "";
          view.focus = { pid: productId, idx: result.idx };
          toast(`已创建合并篇 ${result.idx}，共 ${result.count} 张图，可在本篇自检或发布`, "ok");
          await ctx.reload();
        } finally {
          view.busy = false;
        }
        return;
      }
      if (action === "bs-batch-archive") {
        // 批次详情里勾选几篇 → 标记为不再处理（归档）
        const boxes = [...root.querySelectorAll("input[data-bs-pick]:checked")];
        if (!boxes.length) {
          toast("先勾选要归档的篇（左边的复选框）", "err");
          return;
        }
        const rows = boxes.map((box) => ({
          run_id: data.id, product_id: box.dataset.pid, idx: Number(box.dataset.idx),
        }));
        const ok = await confirmAction(
          `把这 ${rows.length} 篇标记为「不再处理（归档）」？归档后不再计入看板「需要人工处理」，`
          + "也不出现在跨批次找篇的各类列表里（行内点「恢复」可以拿回来）。",
          { okText: "归档" });
        if (!ok) return;
        view.busy = true;
        const result = await ws.buyershowFindArchive({ rows, archive: true });
        view.busy = false;
        toast(result.message || `已归档 ${result.updated ?? rows.length} 篇`, "ok");
        await ctx.reload();
        return;
      }
      if (action === "bs-unarchive") {
        view.busy = true;
        const result = await ws.buyershowFindArchive({
          rows: [{ run_id: data.id, product_id: data.pid, idx: Number(data.idx) }], archive: false,
        });
        view.busy = false;
        toast(result.message || "已恢复处理", "ok");
        await ctx.reload();
        return;
      }
      if (action === "bs-batch-soutui") {
        const boxes = [...root.querySelectorAll("input[data-bs-pick]:checked")];
        const copyBlocked = boxes.filter((box) => box.dataset.copy === "1"
          && !["queued", "published"].includes(String(box.dataset.soutui || ""))).length;
        if (copyBlocked) toast(`跳过 ${copyBlocked} 篇：文案面料和商品不符，先点「按商品标题重写文案」`, "warn");
        const picked = boxes
          .filter((box) => !["queued", "published"].includes(String(box.dataset.soutui || "")))
          .filter((box) => box.dataset.copy !== "1")
          .map((box) => ({ product_id: box.dataset.pid, idx: Number(box.dataset.idx) }));
        const skipSoutui = boxes.length - picked.length - copyBlocked;
        if (!picked.length && copyBlocked) return;
        if (!picked.length) {
          toast(skipSoutui
            ? `勾选的 ${skipSoutui} 篇都已经发过搜推了`
            : "先勾选要发搜推的篇（可以点商品列的勾一次选中该商品 4 篇）", "err");
          return;
        }
        if (skipSoutui) toast(`跳过 ${skipSoutui} 篇（已发过搜推）`, "ok");
        const plan = picked.map((item) => ({
          ...item, picks: picksForPost(root, item.product_id, item.idx),
        })).filter(item => !item.picks || item.picks.length >= 3);
        const short = picked.length - plan.length;
        if (!plan.length) {
          toast("搜推至少需勾选 3 张，请先补图", "err");
          return;
        }
        const ok = await confirmAction(
          `批量真发布到「搜推素材 · 发图文」，共 ${plan.length} 篇`
          + (short ? `，跳过不足 3 张的 ${short} 篇` : "")
          + `（走图片空间选图 + 关联商品，逐篇执行，约 2 分钟/篇）。`,
          { okText: "开始发布", danger: true });
        if (!ok) return;
        view.busy = true;
        const done = [];
        const failed = [];
        for (const item of plan) {
          try {
            const result = await ws.buyershowSoutuiImage({
              run_id: data.id || view.runId, product_id: item.product_id, idx: item.idx,
              dry_run: false, picks: item.picks,
            });
            done.push(`${item.product_id}#${item.idx}（${String(result.rpa_id || "").slice(0, 8)}）`);
          } catch (error) {
            failed.push(`${item.product_id}#${item.idx}：${error.message || "排队失败"}`);
          }
        }
        view.busy = false;
        toast(`已排队搜推 ${done.length} 篇${failed.length ? `，失败 ${failed.length} 篇` : ""}`,
          failed.length ? "err" : "ok");
        if (failed.length) console.warn("[bs-batch-soutui] 失败：", failed);
        await ctx.reload();
        return;
      }
      if (action === "bs-guanghe") {
        const dryRun = data.dry === "1";
        const picks = picksForPost(root, data.pid, Number(data.idx));
        if (picks && picks.length === 0) {
          toast("这张图墙里没勾任何图，至少勾一张再发", "err");
          return;
        }
        const linkInput = root.querySelector("#bs-link-product");
        const linkId = (linkInput && linkInput.value || "").trim();
        const count = picks ? picks.length : 4;
        const ok = await confirmAction(
          `${dryRun ? "只填不点发布（自检）" : "真的点「立即发布」发到淘宝光合公域"}` +
          `：商品 ${data.pid} 第 ${data.idx} 篇，${count} 张图 + 文案` +
          (picks ? `（按勾选：第 ${picks.map((i) => i + 1).join("/")} 张）` : "（整套）") +
          `${linkId ? `，关联商品 ${linkId}` : ""}。`,
          { okText: dryRun ? "开始自检" : "发布", danger: !dryRun });
        if (!ok) return;
        view.busy = true;
        const result = await ws.buyershowGuanghe({
          run_id: data.id, product_id: data.pid, idx: Number(data.idx),
          dry_run: dryRun, link_product_id: linkId, picks,
        });
        view.busy = false;
        toast(result.message || "已排队", "ok");
        await ctx.reload();
        return;
      }
      if (action === "bs-soutui-image") {
        const dryRun = data.dry === "1";
        const post = (info.detail?.posts || []).find(row => row.product_id === data.pid
          && row.idx === Number(data.idx));
        const merged = post && isSoutuiMerge(post);
        const picks = merged ? imageSelection(post).keep : picksForPost(root, data.pid, Number(data.idx));
        if (picks && picks.length < 3) {
          toast(merged ? "搜推至少需勾选 3 张合格图片" : "搜推至少需勾选 3 张，请先补图", "err");
          return;
        }
        if (merged && picks.some(index => isLowQualityAi(soutuiIssue(post).images?.[index + 1]))) {
          toast("请先取消搜推标为疑似劣质 AI 的图片", "warn");
          return;
        }
        const linkInput = root.querySelector("#bs-link-product");
        const linkId = merged ? "" : (linkInput && linkInput.value || "").trim();
        const count = picks ? picks.length : 4;
        const ok = await confirmAction(
          `${dryRun ? "只填不点确认（自检）" : "真的点「确认」发到搜推素材"}` +
          `：商品 ${data.pid} ${merged ? postLabel(post) : `第 ${data.idx} 篇`}，${count} 张图 + 标题 + 正文` +
          (picks ? `（按勾选：第 ${picks.map((i) => i + 1).join("/")} 张）` : "（整套）") +
          `${linkId ? `，关联商品 ${linkId}` : ""}。`,
          { okText: dryRun ? "开始自检" : "发布", danger: !dryRun });
        if (!ok) return;
        view.busy = true;
        const result = await ws.buyershowSoutuiImage({
          run_id: data.id, product_id: data.pid, idx: Number(data.idx),
          dry_run: dryRun, link_product_id: linkId, picks,
        });
        view.busy = false;
        toast(result.message || "已排队", "ok");
        await ctx.reload();
        return;
      }
      if (action === "bs-soutui-delete") {
        const ok = await confirmAction(
          `到搜推素材管理里删掉这篇已发布的图文？商品 ${data.pid} 第 ${data.idx} 篇。` +
          "平台那条会真的删掉（不可恢复），中台记为「已删除」，之后可以重新提交。",
          { okText: "删除搜推帖", danger: true });
        if (!ok) return;
        view.busy = true;
        const result = await ws.buyershowSoutuiDelete({
          run_id: data.id, product_id: data.pid, idx: Number(data.idx),
        });
        view.busy = false;
        toast(result.message || "已排队删除", "ok");
        await ctx.reload();
        return;
      }
      if (action === "bs-copy") {
        const detail = await ws.buyershowState(data.id);
        const post = (detail.posts || []).find((row) => String(row.product_id) === data.pid
          && String(row.idx) === String(data.idx));
        if (!post) {
          toast("找不到这一篇", "err");
          return;
        }
        const guanghe = data.channel === "guanghe";
        const title = String(post.title || "").slice(0, guanghe ? 30 : 20);
        const body = String(post.body || "");
        const topics = guanghe ? (post.topics || [])
          .map((topic) => String(topic).trim().replace(/^#+\s*/, ""))
          .filter(Boolean).map((topic) => `#${topic}`).slice(0, 6).join(" ") : "";
        const text = [title, body, topics].filter(Boolean).join("\n").trim();
        try {
          await navigator.clipboard.writeText(text);
          toast(guanghe ? "已复制光合文案" : "已复制搜推文案", "ok");
        } catch {
          toast("剪贴板不可用，请手动从下方正文复制", "err");
        }
        return;
      }
      if (action === "bs-find-kind" || action === "bs-find-go") {
        if (action === "bs-find-kind") view.find.kind = data.kind;
        view.find.q = (root.querySelector("#bs-find-q")?.value || "").trim();
        view.find.days = Number(root.querySelector("#bs-find-days")?.value || 0);
        await ctx.reload();
        return;
      }
      if (action.startsWith("bs-find-")) {
        // 归档 / 恢复：直接按勾选框操作，不需要先把整页行字典捞回来
        if (action === "bs-find-archive" || action === "bs-find-restore") {
          const archive = action === "bs-find-archive";
          const boxes = [...root.querySelectorAll("input[data-bs-find]:checked")];
          if (!boxes.length) {
            toast("先勾选要处理的篇（可以点「全选本页」）", "err");
            return;
          }
          const rows = boxes.map((box) => ({
            run_id: box.dataset.id, product_id: box.dataset.pid, idx: Number(box.dataset.idx),
          }));
          const ok = await confirmAction(
            archive
              ? `把这 ${rows.length} 篇标记为「不再处理（归档）」？归档后不再计入看板「需要人工处理」，`
                + "也不出现在找篇的其它分类里（可在「已归档」那一档找回来）。"
              : `把这 ${rows.length} 篇恢复处理（取消归档）？`,
            { okText: archive ? "归档" : "恢复" });
          if (!ok) return;
          view.busy = true;
          const result = await ws.buyershowFindArchive({ rows, archive });
          view.busy = false;
          toast(result.message || `已处理 ${result.updated ?? rows.length} 篇`, "ok");
          await ctx.reload();
          return;
        }
        const found = await ws.buyershowFind(view.find);
        const byKey = new Map((found.rows || []).map((row) => [`${row.run_id}|${row.product_id}|${row.idx}`, row]));
        const chosen = [...root.querySelectorAll("input[data-bs-find]:checked")]
          .map((box) => byKey.get(`${box.dataset.id}|${box.dataset.pid}|${box.dataset.idx}`))
          .filter(row => row && !isSoutuiMerge(row));
        if (!chosen.length) {
          toast("先勾选要处理的篇（可以点「全选」）", "err");
          return;
        }
        if (action === "bs-find-copyids") {
          const ids = [...new Set(chosen.map((row) => row.product_id))];
          try {
            await navigator.clipboard.writeText(ids.join("\n"));
            toast(`已复制 ${ids.length} 个商品 ID`, "ok");
          } catch {
            toast("剪贴板不可用", "err");
          }
          return;
        }
        const results = { done: 0, skipped: [], failed: [] };
        const name = (row) => `${row.product_id}#${row.idx}`;
        let plan = [];
        let question = "";
        if (action === "bs-find-soutui") {
          for (const row of chosen) {
            const keep = findKeep(row);
            if (row.status !== "generated" || row.regen_plan) results.skipped.push(`${name(row)}：还没出完图`);
            else if (["published", "queued"].includes(row.soutui_status)) results.skipped.push(`${name(row)}：已发过/发布中`);
            else if (row.copy_issue) results.skipped.push(`${name(row)}：面料不符，先重写文案`);
            else if (keep.length < 3) results.skipped.push(`${name(row)}：好图不够 3 张，先重出坏图`);
            else plan.push({ row, picks: keep.length === row.images ? null : keep });
          }
          question = `把 ${plan.length} 篇排进搜推图文真发布（被标劣质的图自动不勾）`;
        } else if (action === "bs-find-regen") {
          const retryRuns = new Set();
          for (const row of chosen) {
            if (["failed", "unconfirmed"].includes(row.status)) retryRuns.add(row.run_id);
            else if (row.status === "generated" && row.bad.length && row.provider === "jimeng" && !row.regen_plan) {
              plan.push({ row, slots: row.bad.map((n) => n - 1) });
            } else results.skipped.push(`${name(row)}：没有定位到坏图（或不是即梦通道）`);
          }
          plan = plan.concat([...retryRuns].map((runId) => ({ retryRun: runId })));
          const images = plan.reduce((sum, item) => sum + (item.slots ? item.slots.length : 0), 0);
          question = `重出 ${plan.filter((item) => item.slots).length} 篇里被标劣质的 ${images} 张`
            + (retryRuns.size ? `，并重排 ${retryRuns.size} 个批次里出图失败的篇` : "")
            + "（会消耗即梦积分）";
        } else if (action === "bs-find-rewrite") {
          for (const row of chosen) {
            if (row.status !== "generated") results.skipped.push(`${name(row)}：还没出完图`);
            else if (row.soutui_status === "published" || row.publish === "published") results.skipped.push(`${name(row)}：已发布，不改`);
            else plan.push({ row });
          }
          question = `按商品标题重写 ${plan.length} 篇的标题、正文和话题（原文案会被替换）`;
        }
        // 上次点过「确认」但没确认成功的：可能已经发出去了，单独问一次（默认不重发，免得重复发布）
        if (action === "bs-find-soutui") {
          const risky = plan.filter((item) => /确认」?没点成|确认没点成/.test(item.row.reason || ""));
          if (risky.length) {
            const also = await confirmAction(`其中 ${risky.length} 篇上次已经点过「确认」但没确认成功，`
              + "可能其实已经发出去了，重发可能重复。也一起重发吗？（建议先去平台搜推素材列表核对）",
            { okText: "也重发", cancelText: "跳过这些" });
            if (!also) {
              plan = plan.filter((item) => !risky.includes(item));
              risky.forEach((item) => results.skipped.push(`${name(item.row)}：上次点过确认，已跳过`));
            }
          }
        }
        if (!plan.length) {
          toast(`没有可处理的篇：${results.skipped.slice(0, 3).join("；")}`, "err");
          return;
        }
        const ok = await confirmAction(question
          + (results.skipped.length ? `；跳过 ${results.skipped.length} 篇（${results.skipped.slice(0, 2).join("；")}…）` : "")
          + "。", { okText: "开始", danger: action !== "bs-find-rewrite" });
        if (!ok) return;
        view.busy = true;
        try {
          for (const item of plan) {
            const row = item.row;
            try {
              if (action === "bs-find-soutui") {
                await ws.buyershowSoutuiImage({ run_id: row.run_id, product_id: row.product_id, idx: row.idx,
                  dry_run: false, picks: item.picks });
              } else if (action === "bs-find-regen" && item.retryRun) {
                await ws.buyershowRetry({ run_id: item.retryRun, collect: true });
              } else if (action === "bs-find-regen") {
                await ws.buyershowRegenerate({ run_id: row.run_id, product_id: row.product_id, idx: row.idx,
                  replace_indices: item.slots, image_revision: row.image_revision });
              } else {
                await ws.buyershowRewriteCopy({ run_id: row.run_id, product_id: row.product_id, idx: row.idx, all: true });
              }
              results.done += 1;
            } catch (error) {
              results.failed.push(`${row ? name(row) : item.retryRun}：${error.message || "失败"}`);
            }
          }
        } finally {
          view.busy = false;
        }
        toast(`完成 ${results.done} 项`
          + (results.skipped.length ? `，跳过 ${results.skipped.length} 篇` : "")
          + (results.failed.length ? `，失败 ${results.failed.length} 项：${results.failed.slice(0, 2).join("；")}` : ""),
        results.failed.length ? "err" : "ok");
        if (results.skipped.length || results.failed.length) {
          console.warn("[跨批次处理]", { skipped: results.skipped, failed: results.failed });
        }
        await ctx.reload();
        return;
      }
      if (action === "bs-rewrite") {
        const single = Boolean(data.pid);
        const ok = await confirmAction(single
          ? `按商品标题重写第 ${data.idx} 篇的标题、正文和话题？面料只用商品标题里的词，原文案会被替换。`
          : "把这批里面料和商品标题对不上的篇全部按商品标题重写？已发布的篇不动。",
        { okText: "重写" });
        if (!ok) return;
        view.busy = true;
        try {
          const result = await ws.buyershowRewriteCopy(single
            ? { run_id: data.id, product_id: data.pid, idx: Number(data.idx) }
            : { run_id: data.id || view.runId });
          toast(result.message || "已重写", result.skipped && result.skipped.length ? "warn" : "ok");
        } finally {
          view.busy = false;
        }
        await ctx.reload();
        return;
      }
      if (action === "bs-mark") {
        const ok = await confirmAction(
          `确认第 ${data.idx} 篇已经在平台发布成功？会记回执并把这篇标成已发布。`, { okText: "已发布" });
        if (!ok) return;
        view.busy = true;
        const result = await ws.buyershowMark({
          run_id: data.id, product_id: data.pid, idx: Number(data.idx), note: "人工确认已发布",
        });
        view.busy = false;
        toast(`已标记（还剩 ${result.remaining ?? 0} 篇未发）`, "ok");
        await ctx.reload();
        return;
      }
      if (action === "bs-retry") {
        const idx = Number(data.idx);
        const post = idx ? info.detail?.posts?.find(row =>
          String(row.product_id) === data.pid && Number(row.idx) === idx) : null;
        const slots = post?.replace_indices || [];
        const scope = idx ? `商品 ${data.pid} 第 ${idx} 篇` : "这批失败的篇";
        const ok = await confirmAction(
          `重排${scope}？` + (slots.length ? `只重试第 ${slots.map(i => i + 1).join("、")} 张。` : "")
          + "缺主图时会尝试采集，出图会消耗对应通道的积分。", { okText: "重排" });
        if (!ok) return;
        view.busy = true;
        toast("正在检查参考图并重排…");
        const result = await ws.buyershowRetry({ run_id: data.id, collect: true,
          ...(idx ? { products: [data.pid], idx } : {}) });
        const queued = (result.collect || []).filter((row) => row.rpa_id).length;
        const pending = (result.collect_skipped || []).filter(row => row.reason === "采集已排队").length;
        const retried = result.retried_posts;
        const messages = [];
        if (retried) messages.push(`已重排 ${fmt.n(retried)} 篇`);
        else if (result.retried?.length) messages.push(`已重排 ${fmt.n(result.retried.length)} 个商品`);
        if (queued || pending) messages.push(`${fmt.n(queued + pending)} 个商品等待采集`);
        else if (result.missing?.length) messages.push(`${fmt.n(result.missing.length)} 个商品缺少主图`);
        const failures = [...(result.failed || []), ...(result.collect || []).filter(row => row.error)];
        failures.slice(0, 2).forEach(row => messages.push(`${row.product_id}：${row.error}`));
        if (failures.length > 2) messages.push(`另有 ${failures.length - 2} 个商品未能重排或采集`);
        toast(messages.join("｜") || "没有可重排的失败篇，请核对当前状态",
          failures.length || !retried ? "warn" : "ok");
        view.busy = false;
        await ctx.reload();
        return;
      }
      if (action === "bs-regen") {
        const post = info.detail?.posts?.find(row =>
          String(row.product_id) === data.pid && Number(row.idx) === Number(data.idx));
        if (!Array.isArray(post?.replace_indices)) {
          toast("中台尚未加载按张补图功能，请重启中台并刷新页面后再试", "err");
          return;
        }
        const picks = picksForPost(root, data.pid, Number(data.idx));
        const partial = data.provider === "jimeng" && picks?.length > 0;
        const slots = [0, 1, 2, 3].filter(i => !partial || !picks.includes(i));
        const positions = list => list.map(i => i + 1).join("、");
        const ok = await confirmAction(
          `商品 ${data.pid} 第 ${data.idx} 篇，` + (partial
            ? `保留第 ${positions(picks)} 张，只重出第 ${positions(slots)} 张。`
            : "整篇 4 张全部重新生成。")
          + "结果写回原篇，会消耗积分，是否继续？",
          { danger: true, okText: partial ? `补图 ${slots.length} 张` : "重出 4 张" });
        if (!ok) return;
        view.busy = true;
        try {
          const result = await ws.buyershowRegenerate({
            run_id: data.id || view.runId, product_id: data.pid, idx: Number(data.idx),
            replace_indices: slots, image_revision: data.revision,
          });
          toast(result.message || "已打回重出", "ok");
          await ctx.reload();
        } finally {
          view.busy = false;
        }
        return;
      }
      if (action === "bs-stop") {
        const ok = await confirmAction(
          `终止这批？没提交的 ${data.live} 篇会立刻取消，本批排队的采集任务一起撤掉；`
          + "已经提交给平台、正在生成的篇叫不回来（点数不退），但不会再往后接。",
          { danger: true, okText: "终止这批" });
        if (!ok) return;
        view.busy = true;
        const result = await ws.buyershowStop({ run_id: data.id });
        view.busy = false;
        toast(`已终止：取消 ${fmt.n(result.cancelled_posts)} 篇｜撤销采集 ${fmt.n(result.cancelled_jobs)} 个`
          + (result.inflight ? `｜${fmt.n(result.inflight)} 篇平台侧在生成，点数不退` : ""), "ok");
        await ctx.reload();
        return;
      }
      if (action === "bs-resume") {
        const ok = await confirmAction(
          `恢复这批？被终止取消的 ${data.cancelled} 篇会重新排队生成`
          + "（只有素材库里有主图的商品会恢复；即梦通道消耗即梦积分）。",
          { okText: "恢复这批" });
        if (!ok) return;
        view.busy = true;
        const result = await ws.buyershowResume({ run_id: data.id });
        view.busy = false;
        toast(`已放回队列 ${fmt.n(result.restored)} 篇`
          + (result.left ? `｜仍有 ${fmt.n(result.left)} 篇缺主图没恢复` : ""), "ok");
        await ctx.reload();
        return;
      }
      if (action === "bs-discard") {
        const ok = await confirmAction("这批不发？图和点数都会保留，只是不再进审核队列。",
          { danger: true, okText: "这批不发" });
        if (!ok) return;
        view.busy = true;
        await ws.buyershowReview({ run_id: data.id, action: "discard" });
        view.busy = false;
        toast("已标记这批不发", "ok");
        await ctx.reload();
      }
    } catch (error) {
      view.busy = false;
      toast(error.message || "操作失败", "err");
    }
  });
  // 生图参数：改完立刻存（不用等开跑）
  const genFields = [
    ["#bs-gen-model", "model", "模型"],
    ["#bs-gen-ratio", "ratio", "画幅"],
    ["#bs-gen-resolution", "resolution", "清晰度"],
  ];
  const saveGen = async (payload, label) => {
    try {
      await ws.buyershowSetGen(payload);
      toast(`${label}已保存`, "ok");
    } catch (error) {
      toast(error.message || `${label}保存失败`, "err");
    }
  };
  for (const [selector, key, label] of genFields) {
    const node = root.querySelector(selector);
    if (!node) continue;
    node.addEventListener("change", () => saveGen({ [key]: node.value }, label));
  }
  const styleNode = root.querySelector("#bs-gen-style");
  if (styleNode) {
    styleNode.addEventListener("change", () => saveGen({ style_extra: styleNode.value }, "风格补充词"));
  }
  bindImagePicks(root, info.detail);
  // Shift+点击区间多选（2026-12-22）：和视频仓库那套一个行为。同一篇的 4 张图按 data-key 分组，
  // 不会跨篇乱连；篇、批次、跨批次找篇各自一组。
  shiftRange(root, "input[data-bs-pick]");
  shiftRange(root, "input[data-bs-run]");
  shiftRange(root, "input[data-bs-find]");
  shiftRange(root, "input[data-bs-pick-product]");
  shiftRange(root, "input[data-bs-img]", { group: "data-key" });
  shiftRange(root, "input[data-bs-thumb]", { group: "data-key" });
  // 勾选联动：全选 / 计数（批量光合发布用）
  const pickBoxes = () => [...root.querySelectorAll("input[data-bs-pick]:not(:disabled)")];
  const syncPickCount = () => {
    const boxes = pickBoxes();
    const checked = boxes.filter((box) => box.checked).length;
    const all = root.querySelector("#bs-all-pick");
    if (all) {
      all.checked = checked > 0 && checked === boxes.length;
      all.indeterminate = checked > 0 && checked < boxes.length;
    }
    for (const id of ["#bs-pick-count", "#bs-pick-count2", "#bs-pick-count3"]) {
      const label = root.querySelector(id);
      if (label) label.textContent = checked ? `（${checked}）` : "";
    }
  };
  const productBoxes = () => [...root.querySelectorAll("input[data-bs-pick-product]")];
  const syncProductBoxes = () => {
    for (const box of productBoxes()) {
      const rows = [...root.querySelectorAll(`input[data-bs-pick][data-pid="${box.dataset.pid}"]`)]
        .filter((row) => !row.disabled);
      const checked = rows.filter((row) => row.checked).length;
      box.checked = rows.length > 0 && checked === rows.length;
      box.indeterminate = checked > 0 && checked < rows.length;
    }
  };
  root.querySelectorAll("input[data-bs-pick]").forEach((box) => {
    box.addEventListener("change", () => {
      syncPickCount();
      syncProductBoxes();
    });
  });
  productBoxes().forEach((box) => {
    box.addEventListener("change", () => {
      const rows = [...root.querySelectorAll(`input[data-bs-pick][data-pid="${box.dataset.pid}"]`)];
      rows.forEach((row) => {
        if (!row.disabled) row.checked = box.checked;
      });
      syncPickCount();
      syncProductBoxes();
    });
  });
  syncProductBoxes();
  const allBox = root.querySelector("#bs-all-pick");
  if (allBox) {
    allBox.addEventListener("change", () => {
      pickBoxes().forEach((box) => {
        box.checked = allBox.checked;
      });
      syncPickCount();
      syncProductBoxes();
    });
  }
  syncPickCount();
  // 表格按筛选后的可见顺序浏览，图墙仍浏览整批。两处都展示原图。
  // 放大图的底部信息必须带商品信息（商品ID + 第几篇 + 第几张），两处口径统一。
  bindGallery(root.querySelectorAll("[data-bs-preview]"), node => ({
    src: node.dataset.bsPreview, alt: node.title, pid: node.dataset.bsPid || "",
  }));
  bindGallery(root.querySelectorAll(".bs-item img"), node => {
    const figure = node.closest("figure");
    const count = figure?.querySelector("[data-bs-count]")?.textContent;
    const pid = figure?.dataset.pid || "";
    const label = String(node.alt || "");
    const withProduct = pid && !label.startsWith("商品 ") ? `商品 ${pid} · ${label}` : label;
    return { src: node.src, pid, alt: withProduct + (count ? ` · ${count}` : "") };
  });
  void view.images;
  void view.titles;
}

function bindImagePicks(root, detail) {
  const posts = new Map((detail?.posts || []).map(post => [`${post.product_id}:${post.idx}`, post]));
  const update = (key, keep) => {
    const post = posts.get(key);
    const total = (post.image_urls || []).length;
    root.querySelectorAll(`[data-bs-count="${key}"]`).forEach(label => {
      label.textContent = `已选 ${keep.length}/${total}`;
    });
    const button = root.querySelector(`[data-act="bs-regen"][data-pid="${post.product_id}"][data-idx="${post.idx}"]`);
    if (button?.dataset.provider === "jimeng") button.textContent = regenLabel(keep.length, total);
  };
  for (const [key, post] of posts) update(key, imageSelection(post).keep);
  root.querySelectorAll("input[data-bs-img], input[data-bs-thumb]").forEach(box => {
    box.addEventListener("change", () => {
      const { key, i } = box.dataset;
      const post = posts.get(key);
      if (isSoutuiMerge(post) && box.checked && isLowQualityAi(soutuiIssue(post).images?.[Number(i) + 1])) {
        box.checked = false;
        toast("这张图已被搜推标为疑似劣质 AI", "warn");
        return;
      }
      const { version, keep } = imageSelection(post);
      const chosen = new Set(keep);
      if (box.checked) chosen.add(Number(i));
      else chosen.delete(Number(i));
      const list = [...chosen].sort((a, b) => a - b);
      view.picks[key] = { version, keep: list };
      root.querySelectorAll(`input[data-key="${key}"][data-i="${i}"]`).forEach(other => {
        other.checked = box.checked;
      });
      update(key, list);
    });
  });
}

/* ---------------------------------------------------------------- 审片灯箱
 * 批次表格和出图结果共用本页预览，方向键左右切换、Esc 关闭。
 * 只建一个 DOM 节点反复复用（批次刷新后重新绑定时也不会堆积）。
 */
let lightboxNode = null;
let lightboxItems = [];
let lightboxAt = 0;
let lightboxKeyHandler = null;

function bindGallery(nodes, getItem) {
  const items = Array.from(nodes, getItem);
  nodes.forEach((node, index) => {
    node.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      openLightbox(items, index);
    });
  });
}

function ensureLightbox() {
  if (lightboxNode && document.body.contains(lightboxNode)) return lightboxNode;
  const box = document.createElement("div");
  box.className = "bs-lightbox";
  box.innerHTML = `
    <button class="bs-lb-close" type="button" aria-label="关闭">×</button>
    <button class="bs-lb-prev" type="button" aria-label="上一张">‹</button>
    <img alt="" />
    <button class="bs-lb-next" type="button" aria-label="下一张">›</button>
    <div class="bs-lb-caption"></div>`;
  // 点背景空白处关闭；点图片本身不关（方便细看）
  box.addEventListener("click", (event) => {
    if (event.target === box) closeLightbox();
  });
  box.querySelector(".bs-lb-close").addEventListener("click", closeLightbox);
  box.querySelector(".bs-lb-prev").addEventListener("click", () => stepLightbox(-1));
  box.querySelector(".bs-lb-next").addEventListener("click", () => stepLightbox(1));
  document.body.appendChild(box);
  lightboxNode = box;
  return box;
}

function paintLightbox() {
  if (!lightboxNode) return;
  const item = lightboxItems[lightboxAt];
  if (!item) return;
  const img = lightboxNode.querySelector("img");
  img.src = item.src;
  img.alt = item.alt || "";
  // 商品信息一律带上（老数据/别处传进来的 alt 没写商品ID 时这里兜底补）
  const label = String(item.alt || "");
  const text = item.pid && !label.includes("商品")
    ? `商品 ${item.pid} · ${label}`.trim()
    : label;
  lightboxNode.querySelector(".bs-lb-caption").textContent =
    `${text}　${lightboxAt + 1} / ${lightboxItems.length}　（← → 切换，Esc 关闭）`;
}

function stepLightbox(delta) {
  if (!lightboxItems.length) return;
  lightboxAt = (lightboxAt + delta + lightboxItems.length) % lightboxItems.length;
  paintLightbox();
}

function closeLightbox() {
  if (lightboxNode) lightboxNode.classList.remove("open");
  if (lightboxKeyHandler) {
    document.removeEventListener("keydown", lightboxKeyHandler, true);
    lightboxKeyHandler = null;
  }
}

function openLightbox(items, startAt) {
  if (!items || !items.length) return;
  ensureLightbox();
  lightboxItems = items;
  lightboxAt = Math.max(0, Math.min(Number(startAt) || 0, items.length - 1));
  paintLightbox();
  lightboxNode.classList.add("open");
  if (!lightboxKeyHandler) {
    // 捕获阶段拦截，避免被页面其他快捷键先吃掉
    lightboxKeyHandler = (event) => {
      if (event.key === "Escape") { event.preventDefault(); closeLightbox(); return; }
      if (event.key === "ArrowLeft") { event.preventDefault(); stepLightbox(-1); return; }
      if (event.key === "ArrowRight") { event.preventDefault(); stepLightbox(1); }
    };
    document.addEventListener("keydown", lightboxKeyHandler, true);
  }
}
