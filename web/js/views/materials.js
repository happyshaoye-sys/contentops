// 素材中心：L1–L4 素材获取降级链、缺素材队列、浏览器扩展采集归档与素材资产台账。
import { ws } from "../api.js";
import {
  LEVEL, POSITION, chip, esc, fmt, guard, moduleChip, notice, shiftRange, statusChip, table, toast,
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
const view = {
  level: "all",
  busy: false,
  data: null,
  // 本地文件夹扫描
  localPath: "",
  localRecursive: false,
  localFiles: [],
  localInfo: null,
  localPicked: new Set(),
  localBusy: false,
  localError: "",
  localKind: "all",       // 本地扫描结果的图片/视频筛选
};

// 本地扫描的 change 监听只挂一次（guard() 管的是 click/data-act）
const localWired = new WeakSet();

export async function render(root, ctx) {
  const data = await ws.materials();
  if (!root.isConnected) return;
  view.data = data;
  paint(root, ctx);
}

function thumbUrl(path, size) {
  return `/api/materials/local/thumb?path=${encodeURIComponent(path)}${size ? `&size=${size}` : ""}`;
}

function fileUrl(path) {
  return `/api/materials/local/file?path=${encodeURIComponent(path)}`;
}

function humanSize(bytes) {
  const value = Number(bytes) || 0;
  if (value >= 1048576) return `${(value / 1048576).toFixed(1)} MB`;
  if (value >= 1024) return `${Math.round(value / 1024)} KB`;
  return `${value} B`;
}

async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return true;
  }
  // 兜底：本地 http 下 clipboard API 可能不可用
  const area = document.createElement("textarea");
  area.value = text;
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.select();
  const ok = document.execCommand("copy");
  document.body.removeChild(area);
  return ok;
}

function localKindCount(kind) {
  return view.localFiles.filter((row) => row.kind === kind).length;
}

/** 按「全部 / 图片 / 视频」筛选后的行（勾选状态跨筛选保留） */
function visibleLocalRows() {
  if (view.localKind === "all") return view.localFiles;
  return view.localFiles.filter((row) => row.kind === view.localKind);
}

function localRows() {
  return visibleLocalRows().map((row) => ({ ...row, picked: view.localPicked.has(row.path) }));
}

function paint(root, ctx) {
  const data = view.data || {};
  const all = Array.isArray(data.assets) ? data.assets : [];
  const assets = shopScoped(all, ctx.state.shop);
  const missing = Array.isArray(data.missing) ? data.missing : [];
  const browser = Array.isArray(data.browser) ? data.browser : [];
  const summary = data.browser_summary || {};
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
        <span class="kpi-label">L3 采集库存（出图用）</span>
        <div class="kpi-value">${fmt.n(summary.products)}<small>个商品页</small></div>
        <div class="kpi-foot">主图 ${fmt.n(summary.main_images)} 张 ·
          ${summary.latest_capture ? `最近采集 ${esc(fmt.time(summary.latest_capture))}` : "还没有采集记录"}</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">L3 详情图</span>
        <div class="kpi-value">${fmt.n(summary.detail_images)}<small>张</small></div>
        <div class="kpi-foot">视频链路取图用；买家秀出图只用主图</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">L1 / L2 官方接口</span>
        <div class="kpi-value" style="font-size:20px">${data.official_ready
          ? chip("pass", "已授权") : chip("block", "未授权")}</div>
        <div class="kpi-foot">${data.official_ready
          ? `接口素材 ${fmt.n(official)} 条`
          : "缺 TAOBAO_APP_KEY/SECRET/SESSION，两级都用不了（不是素材丢了）"}</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">缺素材队列</span>
        <div class="kpi-value">${fmt.n(missing.length)}<small>条</small></div>
        <div class="kpi-foot">素材资产台账 ${fmt.n(total)} 条 · 款号覆盖 ${fmt.n(covered)} 个商品</div>
      </div></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>本地文件夹扫描</h3>
          <p>只读扫描：列出本地图片/视频，勾选后复制路径（不改名、不移动、不删除）</p>
        </div>
        <span class="chip plain" id="local-count">${view.localInfo
          ? `${fmt.n(view.localFiles.length)} 个文件` : "尚未扫描"}</span>
      </div>
      <div class="card-body">
        <div class="filter-bar">
          <label for="local-path">文件夹</label>
          <input id="local-path" type="text" style="min-width:420px"
                 placeholder="E:\\素材\\1204（绝对路径）" value="${esc(view.localPath)}">
          <label class="hint" style="display:flex;align-items:center;gap:6px">
            <input id="local-recursive" type="checkbox" ${view.localRecursive ? "checked" : ""}>
            含子文件夹
          </label>
          <button class="btn btn-primary btn-sm" data-act="local-scan"
            ${view.localBusy ? "disabled" : ""}>${view.localBusy ? "扫描中…" : "扫描"}</button>
          <span class="grow"></span>
          <button class="btn btn-sm" data-act="local-all">全选</button>
          <button class="btn btn-sm" data-act="local-none">清空选择</button>
          <button class="btn btn-sm" data-act="local-copy-path">复制选中路径</button>
          <button class="btn btn-sm" data-act="local-copy-name">复制选中文件名</button>
        </div>
        ${view.localError ? notice(esc(view.localError), "danger") : ""}
        <div class="filter-bar mt-12">
          <div class="segmented" id="local-kind">
            ${[["all", "全部", view.localFiles.length],
               ["image", "图片", localKindCount("image")],
               ["video", "视频", localKindCount("video")]]
              .map(([code, label, count]) => `<button type="button" data-local-kind="${code}"
                class="${view.localKind === code ? "on" : ""}">${label}<span class="count">${fmt.n(count)}</span></button>`)
              .join("")}
          </div>
          <span class="grow"></span>
          <span class="hint" id="local-summary">扫描结果 ${fmt.n(visibleLocalRows().length)}/${fmt.n(view.localFiles.length)} 个 ·
            已勾选 <span id="local-picked-label">${fmt.n(view.localPicked.size)}</span></span>
          <span class="hint" id="local-truncated" style="color:#b45309">${view.localInfo && view.localInfo.truncated
            ? `已达 ${fmt.n(view.localInfo.limit)} 个上限，只显示前 ${fmt.n(view.localInfo.limit)} 个；可按子文件夹分批扫描`
            : ""}</span>
        </div>
        <div id="local-host">${localTable()}</div>
        <p class="hint mt-8">支持 jpg/jpeg/png/webp/gif/bmp 与 mp4/mov/webm/mkv/avi/m4v；
          视频缩略图取第 0.5 秒一帧（首次生成约 1~2 秒，之后走缓存）。
          点缩略图可在新标签页打开原文件；勾选可跨筛选保留。</p>
      </div>
    </div>

    <div class="grid split">
      <div class="card">
        <div class="card-head">
          <div><h3>素材获取降级链</h3><p>L1 → L4 逐级降级，上一级不可用时自动切换</p></div>
        </div>
        <div class="card-body tight">
          ${table([
            { label: "级别", render: (row) => `<span class="strong">${esc(row.code)}</span><br><span class="hint">${esc(row.label)}</span>` },
            { label: "可用性", render: (row) => {
              if (row.code === "L1" || row.code === "L2") {
                return data.official_ready
                  ? chip("published", "可用") : chip("block", "未授权");
              }
              return levelTotals[row.code] ? chip("published", "可用") : chip("plain", "待用");
            } },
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

  // 勾选框用 change 事件（不是 click）：guard() 只处理 data-act 的点击
  if (!localWired.has(root)) {
    localWired.add(root);
    // Shift+点击区间多选（2026-12-22）：区间里的框由 shiftRange 改 checked 并补发 change，
    // 下面的 change 监听照常把它们记进 localPicked
    shiftRange(root, "[data-local-pick]");
    root.addEventListener("change", (event) => {
      const pick = event.target.closest("[data-local-pick]");
      if (pick) {
        if (pick.checked) view.localPicked.add(pick.dataset.localPick);
        else view.localPicked.delete(pick.dataset.localPick);
        const label = root.querySelector("#local-picked-label");
        if (label) label.textContent = `${fmt.n(view.localPicked.size)}`;
        return;
      }
      const recursive = event.target.closest("#local-recursive");
      if (recursive) view.localRecursive = recursive.checked;
    });
    root.addEventListener("click", (event) => {
      const kind = event.target.closest("[data-local-kind]");
      if (kind) {
        view.localKind = kind.dataset.localKind || "all";
        refreshLocal(root);
        return;
      }
      // 2026-12-25：点图不开新标签页，在本页开灯箱（和「出图结果」同一套；← → 翻页，Esc 关闭）
      const img = event.target.closest("#local-host .bs-item img");
      if (img) {
        event.preventDefault();
        const figure = img.closest(".bs-item");
        const items = localLightboxItems();
        const index = Math.max(0, items.findIndex((row) => row.path === (figure?.dataset.localRow || "")));
        openLocalLightbox(items, index);
      }
    });
  }

  guard(root, async (action, data2) => {
    // 本地扫描相关的动作不占用 view.busy（扫描可能几秒，别把其它按钮一起锁住）
    if (action === "local-scan") {
      const input = root.querySelector("#local-path");
      const recursive = Boolean(root.querySelector("#local-recursive")?.checked);
      view.localPath = (input?.value || "").trim();
      view.localRecursive = recursive;
      view.localError = "";
      view.localBusy = true;
      view.localPicked.clear();
      const button = root.querySelector('[data-act="local-scan"]');
      if (button) { button.disabled = true; button.textContent = "扫描中…"; }
      try {
        // 2026-12-25：默认上限 800 张，昨天一批就有 2936 张 → 扫不全。后端最多支持 5000，这里直接要 5000。
        const result = await ws.materialsScan({ path: view.localPath, recursive, limit: 5000 });
        view.localFiles = Array.isArray(result.files) ? result.files : [];
        view.localInfo = { folder: result.folder, truncated: result.truncated, limit: result.limit };
        toast(`扫描到 ${fmt.n(view.localFiles.length)} 个文件（图片 ${fmt.n(result.images)} · 视频 ${fmt.n(result.videos)}）`, "ok");
      } catch (error) {
        view.localFiles = [];
        view.localInfo = null;
        view.localError = error.message || "扫描失败";
        toast(view.localError, "err");
      } finally {
        view.localBusy = false;
        if (button) { button.disabled = false; button.textContent = "扫描"; }
        refreshLocal(root);
      }
      return;
    }
    if (action === "local-all") {
      view.localFiles.forEach((row) => view.localPicked.add(row.path));
      refreshLocal(root);
      return;
    }
    if (action === "local-none") {
      view.localPicked.clear();
      refreshLocal(root);
      return;
    }
    if (action === "local-copy-path" || action === "local-copy-name") {
      const picked = view.localFiles.filter((row) => view.localPicked.has(row.path));
      if (!picked.length) {
        toast("先勾选文件（或点「全选」）", "warn");
        return;
      }
      const asPath = action === "local-copy-path";
      const text = picked.map((row) => (asPath ? row.path : row.name)).join("\r\n");
      try {
        const ok = await copyText(text);
        toast(ok ? `已复制 ${picked.length} 个${asPath ? "路径" : "文件名"}`
          : "复制失败：浏览器不允许写剪贴板", ok ? "ok" : "err");
      } catch (error) {
        toast(`复制失败：${error.message}`, "err");
      }
      return;
    }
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

function localTable() {
  const rows = localRows();
  if (!rows.length) {
    const reason = view.localFiles.length
      ? `当前筛选（${view.localKind === "image" ? "图片" : "视频"}）下没有文件。`
      : (view.localError
        ? "扫描失败，见上面的提示。"
        : "还没扫描：填上面的文件夹路径，点「扫描」。只读扫描，不会改动任何文件。");
    return `<div class="empty-row">${reason}</div>`;
  }
  // 2026-12-25 运营：做成「出图结果」那种图墙（大图 + 左上角勾选 + 图上描边），不再是窄窄的列表行。
  return `<div class="bs-wall">${rows.map((row) => `
    <figure class="bs-item" data-local-row="${esc(row.path)}" title="${esc(row.path)}">
      <label class="bs-pick" title="勾选这个文件（可复制路径 / 文件名）">
        <input type="checkbox" data-local-pick="${esc(row.path)}" ${row.picked ? "checked" : ""}>
      </label>
      <img src="${esc(thumbUrl(row.path))}" alt="${esc(row.name)}" loading="lazy"
           title="点击放大查看（← → 翻页，Esc 关闭）">
      <figcaption>
        <div class="strong truncate" title="${esc(row.name)}">${esc(row.name)}</div>
        <div class="hint">${row.kind === "video" ? "视频" : "图片"} · ${humanSize(row.size)}</div>
        <div class="hint truncate" style="font-size:11px" title="${esc(row.path)}">${esc(row.path)}</div>
      </figcaption>
    </figure>`).join("")}</div>`;
}

/* ---------------------------------------------------------------- 本地图墙的审片灯箱
 * 2026-12-25 运营：「可以在本页面点开大图，支持方向键翻页，点开后的大图和出图结果点开后的大图信息一致」。
 * 和 buyershow.js 的 bindGallery 同一个 .bs-lightbox 样式、同一套键位（← → 切换，Esc 关闭）；
 * 图注就是卡片上的信息（文件名 · 图片/视频 · 大小 · 路径）+「第几张 / 总数」。
 */
let localLightboxNode = null;
let localLightboxItems = [];
let localLightboxAt = 0;
let localLightboxKeyHandler = null;

function localLightboxList() {
  const byPath = new Map(view.localFiles.map((row) => [row.path, row]));
  return [...document.querySelectorAll("#local-host .bs-item")].map((figure) => {
    const path = figure.dataset.localRow || "";
    const row = byPath.get(path) || {};
    const kind = row.kind === "video" ? "视频" : "图片";
    const parts = [row.name || path, kind];
    if (row.size != null) parts.push(humanSize(row.size));
    parts.push(path);
    return {
      path,
      // 图片看原图；视频没有可放大的帧图，用 960 的封面图代替
      src: row.kind === "video" ? thumbUrl(path, 960) : fileUrl(path),
      alt: parts.join(" · "),
    };
  });
}

function ensureLocalLightbox() {
  if (localLightboxNode && document.body.contains(localLightboxNode)) return localLightboxNode;
  const box = document.createElement("div");
  box.className = "bs-lightbox";
  box.innerHTML = `
    <button class="bs-lb-close" type="button" aria-label="关闭">×</button>
    <button class="bs-lb-prev" type="button" aria-label="上一张">‹</button>
    <img alt="" />
    <button class="bs-lb-next" type="button" aria-label="下一张">›</button>
    <div class="bs-lb-caption"></div>`;
  box.addEventListener("click", (event) => {
    if (event.target === box) closeLocalLightbox();
  });
  box.querySelector(".bs-lb-close").addEventListener("click", closeLocalLightbox);
  box.querySelector(".bs-lb-prev").addEventListener("click", () => stepLocalLightbox(-1));
  box.querySelector(".bs-lb-next").addEventListener("click", () => stepLocalLightbox(1));
  document.body.appendChild(box);
  localLightboxNode = box;
  return box;
}

function paintLocalLightbox() {
  if (!localLightboxNode) return;
  const item = localLightboxItems[localLightboxAt];
  if (!item) return;
  const img = localLightboxNode.querySelector("img");
  img.src = item.src;
  img.alt = item.alt || "";
  localLightboxNode.querySelector(".bs-lb-caption").textContent =
    `${item.alt || ""}　${localLightboxAt + 1} / ${localLightboxItems.length}　（← → 切换，Esc 关闭）`;
}

function stepLocalLightbox(delta) {
  if (!localLightboxItems.length) return;
  localLightboxAt = (localLightboxAt + delta + localLightboxItems.length) % localLightboxItems.length;
  paintLocalLightbox();
}

function closeLocalLightbox() {
  if (localLightboxNode) localLightboxNode.classList.remove("open");
  if (localLightboxKeyHandler) {
    document.removeEventListener("keydown", localLightboxKeyHandler, true);
    localLightboxKeyHandler = null;
  }
}

function openLocalLightbox(items, startAt) {
  if (!items || !items.length) return;
  ensureLocalLightbox();
  localLightboxItems = items;
  localLightboxAt = Math.max(0, Math.min(Number(startAt) || 0, items.length - 1));
  paintLocalLightbox();
  localLightboxNode.classList.add("open");
  if (!localLightboxKeyHandler) {
    localLightboxKeyHandler = (event) => {
      if (event.key === "Escape") { event.preventDefault(); closeLocalLightbox(); return; }
      if (event.key === "ArrowLeft") { event.preventDefault(); stepLocalLightbox(-1); return; }
      if (event.key === "ArrowRight") { event.preventDefault(); stepLocalLightbox(1); }
    };
    document.addEventListener("keydown", localLightboxKeyHandler, true);
  }
}

function refreshLocal(root) {
  const host = root.querySelector("#local-host");
  if (host) host.innerHTML = localTable();
  const counter = root.querySelector("#local-count");
  if (counter) {
    counter.textContent = view.localInfo
      ? `${fmt.n(view.localFiles.length)} 个文件` : "尚未扫描";
  }
  // 分段按钮的计数与选中态一起刷新
  const segmented = root.querySelector("#local-kind");
  if (segmented) {
    segmented.innerHTML = [["all", "全部", view.localFiles.length],
      ["image", "图片", localKindCount("image")],
      ["video", "视频", localKindCount("video")]]
      .map(([code, label, count]) => `<button type="button" data-local-kind="${code}"
        class="${view.localKind === code ? "on" : ""}">${label}<span class="count">${fmt.n(count)}</span></button>`)
      .join("");
  }
  const truncated = root.querySelector("#local-truncated");
  if (truncated) {
    truncated.textContent = view.localInfo && view.localInfo.truncated
      ? `已达 ${fmt.n(view.localInfo.limit)} 个上限，只显示前 ${fmt.n(view.localInfo.limit)} 个；可按子文件夹分批扫描`
      : "";
  }
  const summary = root.querySelector("#local-summary");
  if (summary) {
    summary.innerHTML = `扫描结果 ${fmt.n(visibleLocalRows().length)}/${fmt.n(view.localFiles.length)} 个 ·
      已勾选 <span id="local-picked-label">${fmt.n(view.localPicked.size)}</span>`;
  } else {
    const label = root.querySelector("#local-picked-label");
    if (label) label.textContent = `${fmt.n(view.localPicked.size)}`;
  }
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
