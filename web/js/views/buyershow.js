// 买家秀：中台直连平台后端出图（场景规划 → 4 张套图 + 文案），出完进人工审核。
// 数据源：GET /api/buyershow/state（不传 run_id 列出最近批次，传了给单个批次的全量明细）
import { ws } from "../api.js";
import {
  chip, confirmAction, esc, fmt, guard, notice, table, toast,
} from "../ui.js";

const view = { busy: false, runId: "", images: {}, titles: {}, picks: {} };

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

  root.innerHTML = `
    ${notice(`买家秀出图流程：场景规划 → 一单固定 4 张套图 + 文案 → 落「待审核」，人工确认后才发。
      <strong>当前通道：${provider === "jimeng"
        ? "即梦图生图（走即梦积分，不扣中台点数）"
        : `平台后端（单篇 ${unitPoints} 点，余额 ${balance} 点，失败自动退点）`}</strong>；
      已建单的篇不会重建（防重复扣点）。`)}

    <div class="card">
      <div class="card-head">
        <div><h3>开一批买家秀</h3><p>主图可以是本地路径或 http(s) 图片地址；每篇固定出 4 张</p></div>
      </div>
      <div class="card-body">
        <div class="field-row">
          <label class="field">
            <span>商品 ID（每行一个；主图可留空，会自动从已采集的素材库里取）
              格式：<code>商品ID</code> 或 <code>商品ID 主图地址</code></span>
            <textarea id="bs-products" rows="3"
              placeholder="1068905091417 https://img.alicdn.com/...jpg&#10;1082163925154"></textarea>
          </label>
        </div>
        <div class="field-row three">
          <label class="field"><span>套数（每商品篇数）</span>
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
              <option value="product">产品买家秀（只拍商品）</option>
              <option value="model">模特买家秀（真人穿着）</option>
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
          <span class="hint">新用户先点「读平台 token」：中台要用它才能直连后端出图。</span>
          <div class="spacer"></div>
          <button class="btn btn-sm" data-act="bs-token" type="button">读平台 token</button>
          <button class="btn btn-primary btn-sm" data-act="bs-start" type="button">开跑（出图）</button>
          ${view.runId ? '<button class="btn btn-sm" data-act="bs-back" type="button">返回批次列表</button>' : ""}
        </div>
      </div>
    </div>

    ${view.runId ? detailCard(detail) : runsCard(runs)}
  `;

  bind(root, ctx, { provider, unitPoints, balance, detail });
}

function runsCard(runs) {
  return `
    <div class="card">
      <div class="card-head">
        <div><h3>最近批次</h3><p>点一行看每篇的出图结果与文案</p></div>
        <span class="chip plain">${fmt.n(runs.length)} 批</span>
      </div>
      ${table([
        {
          label: "批次",
          render: (row) => `<span class="strong mono">${esc(String(row.run_id).slice(0, 22))}</span>
            <div class="hint">${esc(row.mode)} · ${esc(row.style)} · ${esc(row.publish_mode)}
              · ${row.provider === "jimeng" ? "即梦" : "平台后端"}</div>`,
        },
        { label: "商品", render: (row) => esc(parseIds(row.product_ids).join(" / ")) },
        { label: "篇数", render: (row) => `${fmt.n(row.count)} 篇` },
        { label: "点数", render: (row) => (Number(row.points) ? `${fmt.n(row.points)} 点`
          : (row.provider === "jimeng" ? '<span class="dim">即梦</span>' : "0 点")) },
        { label: "状态", render: (row) => statusChip(row.status) },
        { label: "时间", render: (row) => `<span class="dim">${esc(fmt.time(row.created_at))}</span>` },
        {
          label: "",
          render: (row) => `<button class="btn btn-sm" data-act="bs-open"
            data-id="${esc(row.run_id)}">查看</button>`,
        },
      ], runs, { onEmpty: "还没有买家秀批次：在上面填商品后点「开跑（出图）」。" })}
    </div>`;
}

function soutuiIssue(post) {
  if (!["failed", "selfcheck", "slot_full"].includes(post.soutui_status)) return {};
  return post.soutui_detail || {};
}

// 勾选代表保留。只默认排除已匹配到原图的劣质 AI 角标，同商品的不同批次独立。
function imageSelection(post) {
  const key = `${post.product_id}:${post.idx}`;
  const version = JSON.stringify([post.run_id, post.image_revision, post.soutui_at, post.image_keys,
    post.soutui_status, soutuiIssue(post).images]);
  const cached = view.picks[key];
  if (cached?.version === version) return cached;
  const flags = soutuiIssue(post).images || {};
  const keep = (post.image_urls || []).map((_, i) => i)
    .filter(i => !/劣质\s*AI/i.test(flags[i + 1] || ""));
  return { version, keep };
}

function regenLabel(remaining, total) {
  return remaining > 0 && remaining < total ? `补图 ${total - remaining} 张` : "重出整篇";
}

function postThumbs(post) {
  const urls = post.image_urls || [];
  if (!urls.length) return "";
  const images = soutuiIssue(post).images || {};
  const { keep } = imageSelection(post);
  const key = `${post.product_id}:${post.idx}`;
  return `<div class="bs-thumbs">${urls.map((url, i) => {
    const reason = images[i + 1];
    const label = `第${post.idx}篇第${i + 1}张` + (reason ? ` · 搜推提示：${reason}` : "");
    return `<div class="bs-thumb"><button type="button" data-bs-preview="${esc(url)}"
      title="商品 ${esc(post.product_id)} · ${esc(label)}" aria-label="放大${esc(label)}"
      class="${reason ? "bs-flagged" : ""}">
      <img src="${esc(thumbSrc(url))}" alt="${esc(label)}" loading="lazy" />
      ${reason ? `<span>第${i + 1}张</span>` : ""}</button>
      <label title="勾选保留，取消勾选可补图">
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
  const items = Array.isArray(detail.items) ? detail.items : [];
  const reviewable = posts.filter((post) => post.status === "generated" && post.publish === "pending");
  const failedCount = posts.filter((post) => post.status === "failed").length;
  // 还在跑/还可能开跑的篇：终止按钮只在有活干的时候出现
  const liveCount = posts.filter((post) => ["new", "submitted", "generating"].includes(post.status)).length;
  // 被「终止这批」取消掉的篇：可以原地恢复（暂停 → 继续）
  const cancelledCount = posts.filter((post) => post.status === "cancelled").length;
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
          <p>${esc(summary.line || "")}</p>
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
          <button class="btn btn-primary btn-sm" data-act="bs-batch-soutui">批量搜推发布<span
            id="bs-pick-count3"></span></button>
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
          <button class="btn btn-sm" data-act="bs-refresh">刷新</button>
        </div>
      </div>
      ${table([
        {
          label: "",
          render: (row) => {
            // 只有「光合正在发」和「没出图」不能勾；光合已发布的篇仍然可以发搜推
            const locked = ["guanghe_publishing"].includes(row.publish);
            const can = row.status === "generated";
            const soutui = String(row.soutui_status || "");
            return `<input type="checkbox" data-bs-pick="1" data-pid="${esc(row.product_id)}"
              data-idx="${fmt.n(row.idx)}" data-pub="${esc(row.publish)}"
              data-soutui="${esc(soutui)}"
              ${locked || !can ? "disabled" : ""} />`;
          },
        },
        { label: "篇", render: (row) => `第 ${fmt.n(row.idx)} 篇` },
        {
          label: "商品",
          render: (row) => `<label class="bs-pick" title="勾选=这个商品的这一篇一起选中"
            style="display:inline-flex;align-items:center;gap:4px;cursor:pointer">
            <input type="checkbox" data-bs-pick-product="1" data-pid="${esc(row.product_id)}" />
            <span class="mono">${esc(row.product_id)}</span></label>`,
        },
        { label: "出图", render: (row) => `<div>${POST_LABEL[row.status] || row.status}
          ${row.replace_indices?.length ? `<div class="hint">重出第 ${row.replace_indices.map(i => i + 1).join("、")} 张</div>` : ""}
          ${POST_HINT[row.status] ? `<div class="hint">${esc(POST_HINT[row.status])}</div>` : ""}
          ${row.error ? `<div class="hint" style="color:#dc2626">${esc(String(row.error).slice(0, 60))}</div>` : ""}
          </div>${postThumbs(row)}` },
        { label: "张数", render: (row) => `<span data-bs-count="${esc(row.product_id)}:${row.idx}"></span>` },
        { label: "标题", render: (row) => `<span class="dim">${esc(String(row.title || "—").slice(0, 24))}</span>` },
        { label: "发布", render: (row) => `${PUBLISH_LABEL[row.publish] || esc(row.publish)}
          ${row.soutui_status ? `<div class="hint">搜推
            <span class="chip ${row.soutui_status === "published" ? "pass"
              : (row.soutui_status === "failed" ? "err" : "warn")}">${
              {published: "已发布", queued: "发布中", failed: "失败", selfcheck: "自检",
                slot_full: "坑位已满"}[row.soutui_status]
              || esc(row.soutui_status)}</span></div>` : ""}
          ${soutuiIssue(row).reason ? `<div class="bs-soutui-reason">${esc(soutuiIssue(row).reason)}</div>` : ""}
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
          render: (row) => (row.status === "generated" ? `<div class="toolbar">
            <button class="btn btn-sm" data-act="bs-copy" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}">复制文案</button>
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
            <button class="btn btn-sm" data-act="bs-soutui-image" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}"
              data-dry="1">搜推图文自检</button>
            <button class="btn btn-sm" data-act="bs-soutui-image" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}"
              data-dry="0">搜推发图文</button>
            <button class="btn btn-primary btn-sm" data-act="bs-mark" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}">标记已发布</button>
          </div>` : row.status === "failed" ? `<button class="btn btn-sm" data-act="bs-retry"
            data-id="${esc(row.run_id)}" data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}">${
            row.replace_indices?.length ? `重试补图 ${row.replace_indices.length} 张` : "重排本篇"}</button>`
            : '<span class="dim">—</span>'),
        },
      ], posts, { onEmpty: "这批还没有篇。" })}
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
            <figure class="bs-item">
              <label class="bs-pick" title="勾选这张一起发布">
                <input type="checkbox" data-bs-img="1" data-key="${esc(key)}"
                  data-i="${fmt.n(index)}"
                  ${keep.includes(index) ? "checked" : ""} ${post.status === "generated" ? "" : "disabled"} />
              </label>
              <img src="${esc(url)}" alt="第${fmt.n(post.idx)}篇-${fmt.n(index + 1)}" loading="lazy" />
              <figcaption>第 ${fmt.n(post.idx)} 篇 · ${fmt.n(index + 1)}/${fmt.n((post.image_urls || []).length)}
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

function parseProducts(text) {
  const rows = [];
  String(text || "").split(/\n+/).forEach((line) => {
    const trimmed = line.trim();
    if (!trimmed) return;
    const [productId, image] = trimmed.split(/\s+/);
    if (!/^[0-9]{6,20}$/.test(productId)) return;
    rows.push({ product_id: productId, image: image || "" });
  });
  return rows;
}

function bind(root, ctx, info = {}) {
  // 通道/单价/余额在 render 里查过，这里只读：bind 是模块级函数，拿不到 render 的局部变量
  const currentProvider = info.provider || "platform";
  const unitPoints = Number(info.unitPoints) || 4;
  const balance = Number(info.balance) || 0;
  guard(root, async (action, data) => {
    if (view.busy) {
      // 不要静默返回：静默会被当成「点了没反应」
      toast("上一步还在处理，等它回执后再点", "warn");
      return;
    }
    try {
      if (action === "bs-open") {
        view.runId = data.id;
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
        const products = parseProducts(root.querySelector("#bs-products").value);
        if (!products.length) {
          toast("请填商品 ID（主图可留空）", "err");
          return;
        }
        const count = Number(root.querySelector("#bs-count").value) || 4;
        const style = root.querySelector("#bs-style").value;
        const prompts = root.querySelector("#bs-prompts").value
          .split(/[,，]/).map((item) => item.trim()).filter(Boolean);
        const providerChoice = root.querySelector("#bs-provider");
        const chosen = (providerChoice || {}).value || currentProvider;
        const quote = chosen === "jimeng"
          ? "消耗即梦积分，不扣中台点数"
          : `按 ${unitPoints} 点/篇，预计 ${products.length * count * unitPoints} 点（余额 ${balance} 点）`;
        const ok = await confirmAction(
          `给 ${products.length} 个商品各出 ${count} 篇（每篇 4 张）？${quote}。`,
          { okText: "开始出图" });
        if (!ok) return;
        view.busy = true;
        if (providerChoice && providerChoice.value !== currentProvider) {
          await ws.buyershowSetProvider(providerChoice.value);
        }
        const started = await ws.buyershowStart({
          products, count, style, prompts, publish_mode: "review", mode: "free",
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
      if (action === "bs-batch-guanghe") {
        const dryRun = data.dry === "1";
        const picked = [...root.querySelectorAll("input[data-bs-pick]:checked")]
          .filter((box) => box.dataset.pub !== "published" && box.dataset.pub !== "guanghe_publishing")
          .map((box) => ({ product_id: box.dataset.pid, idx: Number(box.dataset.idx) }));
        if (!picked.length) {
          toast("先勾选要发（或自检）的篇", "err");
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
      if (action === "bs-batch-soutui") {
        const boxes = [...root.querySelectorAll("input[data-bs-pick]:checked")];
        const picked = boxes
          .filter((box) => !["queued", "published"].includes(String(box.dataset.soutui || "")))
          .map((box) => ({ product_id: box.dataset.pid, idx: Number(box.dataset.idx) }));
        const skipSoutui = boxes.length - picked.length;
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
        const picks = picksForPost(root, data.pid, Number(data.idx));
        if (picks && picks.length < 3) {
          toast("搜推至少需勾选 3 张，请先补图", "err");
          return;
        }
        const linkInput = root.querySelector("#bs-link-product");
        const linkId = (linkInput && linkInput.value || "").trim();
        const count = picks ? picks.length : 4;
        const ok = await confirmAction(
          `${dryRun ? "只填不点确认（自检）" : "真的点「确认」发到搜推素材"}` +
          `：商品 ${data.pid} 第 ${data.idx} 篇，${count} 张图 + 标题 + 正文` +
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
      if (action === "bs-copy") {
        const detail = await ws.buyershowState(data.id);
        const post = (detail.posts || []).find((row) => String(row.product_id) === data.pid
          && String(row.idx) === String(data.idx));
        if (!post) {
          toast("找不到这一篇", "err");
          return;
        }
        const topics = (post.topics || []).join(" ");
        const text = `${post.title || ""}\n${post.body || ""}\n${topics}`.trim();
        try {
          await navigator.clipboard.writeText(text);
          toast("文案已复制（标题+正文+话题）", "ok");
        } catch {
          toast("剪贴板不可用，请手动从下方正文复制", "err");
        }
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
  bindGallery(root.querySelectorAll("[data-bs-preview]"), node => ({
    src: node.dataset.bsPreview, alt: node.title,
  }));
  bindGallery(root.querySelectorAll(".bs-item img"), node => {
    const caption = node.closest("figure")?.querySelector("figcaption");
    const text = (caption?.innerText || node.alt || "").replace(/\s+/g, " ").trim();
    return {src: node.src, alt: text};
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
  lightboxNode.querySelector(".bs-lb-caption").textContent =
    `${item.alt || ""}　${lightboxAt + 1} / ${lightboxItems.length}　（← → 切换，Esc 关闭）`;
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
