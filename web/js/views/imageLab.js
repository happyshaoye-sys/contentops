// 买家秀：参考图策略 + 脸处理 + 场景，出「能直接用来发」的买家秀图。
//
// 「生图中心」是整条出图生产线（批量 4 张 + 文案 + 审核 + 三渠道发布）；
// 这一页专门解决买家秀自己关心的事：参考图怎么选、脸露不露、场景够不够真。
// 数据源：GET /api/image-lab/refs（参考图排行）、POST /api/image-lab/start、
//        GET /api/image-lab/runs（结果对照）、POST /api/image-lab/stop
import { ws } from "../api.js";
import { chip, confirmAction, esc, fmt, guard, notice, toast } from "../ui.js";

const FACE_MODES = [
  { code: "face", label: "露脸（中模脸）" },
  { code: "nohead", label: "无头风（画面里完全不出现头部）" },
  { code: "mask", label: "戴口罩" },
  { code: "sticker", label: "卡通贴纸整张遮脸" },
  { code: "doodle", label: "涂鸦风（脸部浅色画笔涂掉）" },
];

const view = {
  productId: "",
  title: "",
  refs: [],
  pickedRef: "",
  suggested: "",
  strategies: { face: true, noface: false, twostep: false, t2i: false },
  faceMode: "face",
  count: 1,
  runs: [],
  canvas: null,
  timer: null,
  busy: false,
};

// 「策略」= 拿哪张图当参考图，只此一处不同
const STRATEGY_LABEL = {
  face: "标准出图（推荐）",
  noface: "指定一张参考图",
  twostep: "先做白底图再出图",
  t2i: "不给参考图（仅诊断）",
};
const STRATEGY_HELP = {
  face: "系统自动挑一张「白底 / 平铺 / 正面全身」的主图当参考，直接出图。平均 4 积分/篇，日常就用这个",
  noface: "你手动点一张图当参考（比如商品平铺图、背面图）。批量出图时不建议用",
  twostep: "先把主图「去人留衣」做成白底平铺图，再用它出图。商品还原最稳，但要跑两次即梦（首跑 8 积分，之后有缓存 4 积分）",
  t2i: "完全不给参考图，只用来验证「文字能不能决定脸」；商品必然跑偏，不要用于生产",
};

const STATE_LABEL = {
  queued: "排队中", running: "出图中", done: "已完成", failed: "失败", stopped: "已停止",
  dry: "只排场景（未出图）",
};
const stateChip = (status) => chip(
  status === "done" ? "pass" : status === "failed" ? "err"
    : status === "queued" || status === "running" ? "warn" : "plain",
  STATE_LABEL[status] || status || "—");

const imageUrl = (path, thumb = false) =>
  `/api/materials/local/${thumb ? "thumb" : "file"}?path=${encodeURIComponent(path)}`;

export async function render(root, ctx) {
  const data = await ws.imageLabRuns(20).then((payload) => payload).catch(() => ({}));
  if (!root.isConnected) return;
  view.runs = data.runs || [];
  view.canvas = data.canvas || null;
  // 兜底：一个策略都没勾时默认勾「face」，否则点开跑只会弹「至少勾一个策略」
  if (!Object.values(view.strategies).some(Boolean)) view.strategies.face = true;
  root.innerHTML = `
    ${notice(`这一页就是<strong>买家秀</strong>：同一商品、同一批场景，
      用不同<strong>参考图策略</strong>出图，挑出「商品不走样 + 中模脸」的做法。<br>
      商品还原靠三件事：① <strong>参考图按「白底/平铺/正面全身」优先挑</strong>（纯品牌字样的白底占位图会被排除）；
      ② 提示词里有<strong>商品锁定段</strong>（颜色/图案/图案位置/版型/细节都必须和参考图一致）；
      ③ 场景轴保持生活化（镜子自拍、举手机、微距特写这些真实买家场景照旧保留）。<br>
      出图画布：<strong>${esc(canvasLabel(view.canvas))}</strong>（和生图中心分开，两边产物/积分不混）；
      动一次就真花即梦积分：1 篇 = 4 张 ≈ 4 积分，两步策略首跑 8 分、之后有白底图缓存就只要 4 分。`)}
    ${view.canvas && view.canvas.found === false
      ? notice(`没找到画布「${esc(view.canvas.name)}」：${esc(view.canvas.error || "")}。
        可以在系统设置里用 <code>lab_jimeng_project</code> 指定画布 ID，或在即梦里新建同名画布。`, "danger")
      : ""}
    ${formCard()}
    ${resultsCard()}
  `;
  bind(root, ctx);
  if (view.runs.some((run) => ["queued", "running"].includes(run.status))) startPolling(ctx);
}

function canvasLabel(canvas) {
  if (!canvas) return "（取不到画布信息）";
  if (canvas.found) return `${canvas.name}（${canvas.project_id.slice(0, 8)}…）`;
  return `${canvas.name} · 未找到`;
}

function formCard() {
  return `
    <div class="card">
      <div class="card-head">
        <div><h3>开一组对照</h3><p>填商品 ID → 选参考图 → 勾策略 → 开跑（同一批场景，三组结果并排比）</p></div>
        <div class="toolbar">
          <button class="btn btn-sm" data-act="lab-load-refs">读这个商品的主图</button>
          <button class="btn btn-sm" data-act="lab-refresh">刷新结果</button>
        </div>
      </div>
      <div class="grid-2">
        <label class="field">商品 ID（可一次粘多个）
          <textarea id="lab-pid" rows="3" placeholder="1101595318882 1104384712420&#10;也可以逗号/换行分隔"
            >${esc(view.productId)}</textarea>
          <small>每个商品 × 每个策略各出一条；只支持已经采集过素材的商品（素材中心能看到主图）</small></label>
        <label class="field">商品标题（可留空，用来定品类/季节）
          <input id="lab-title" type="text" placeholder="例如 深棕羊毛混纺圆领刺绣毛衣"
            value="${esc(view.title)}"></label>
        <label class="field">套数（每个策略各出几篇）
          <select id="lab-count">
            ${[1, 2, 3, 4].map((n) => `<option value="${n}" ${view.count === n ? "selected" : ""}>${n} 篇</option>`).join("")}
          </select></label>
        <label class="field">脸怎么处理
          <select id="lab-face-mode">
            ${FACE_MODES.map((row) => `<option value="${esc(row.code)}" ${view.faceMode === row.code ? "selected" : ""}>${esc(row.label)}</option>`).join("")}
          </select>
          <small>无头风＝画面里完全不出现头部；贴纸＝整张脸被卡通贴纸盖满；涂鸦＝拿浅色画笔随手把脸划掉（最像真实买家打码）</small></label>
      </div>
      <div id="lab-refs">${refsBlock()}</div>
      <div class="card-head" style="margin-top:8px">
        <div><h3>出图方式</h3>
          <p>「策略」只决定<strong>用哪张图当参考</strong>，其它（场景、商品锁定、脸处理）四档完全一样。
            日常只勾<strong>标准出图</strong>就行。</p></div>
      </div>
      <label class="check-field">
        <input type="checkbox" data-lab-strategy="face" ${view.strategies.face ? "checked" : ""}>
        <span class="check-text"><strong>标准出图（推荐）· 4 积分/篇</strong>
          <span class="hint">${esc(STRATEGY_HELP.face)}</span></span>
      </label>
      <details style="margin-top:6px">
        <summary class="hint" style="cursor:pointer">进阶选项（一般不用勾）</summary>
        ${["noface", "twostep", "t2i"].map((code) => `
          <label class="check-field">
            <input type="checkbox" data-lab-strategy="${code}" ${view.strategies[code] ? "checked" : ""}>
            <span class="check-text"><strong>${esc(STRATEGY_LABEL[code] || code)}</strong>
              <span class="hint">${esc(STRATEGY_HELP[code])}</span></span>
          </label>`).join("")}
      </details>
      <div class="toolbar" style="margin-top:10px">
        <button class="btn btn-primary" data-act="lab-start">开跑（花即梦积分）</button>
        <button class="btn btn-sm" data-act="lab-dry">只排场景不花钱</button>
      </div>
    </div>`;
}

function refsBlock() {
  if (!view.refs.length) {
    return `<div class="empty-row">还没读主图：填商品 ID 后点右上角「读这个商品的主图」。
      系统会按「白底/平铺/正面全身」自动选一张当参考；跑「无人物参考图」策略时也可以手动点一张。</div>`;
  }
  const picked = view.pickedRef || view.suggested || "";
  return `
    <div class="hint" style="margin:6px 0">共 ${fmt.n(view.refs.length)} 张主图，按「当参考图的合适度」排序（白底占比 → 主体占比 → 画幅 → 贴图噪声）。
      点一张可覆盖自动选择${picked ? `；当前用：<span class="mono">${esc(shortName(picked))}</span>` : ""}</div>
    <div style="display:flex;gap:10px;flex-wrap:wrap">
      ${view.refs.map((row, index) => {
        const value = row.path || row.url;
        const on = picked === value;
        return `
        <button type="button" data-act="lab-pick-ref" data-ref="${esc(value)}"
          title="${esc(`${row.why || ""}｜评分 ${row.score ?? "—"}`)}"
          style="padding:0;border:2px solid ${on ? "#6d5efc" : "transparent"};
            border-radius:8px;background:none;cursor:pointer;text-align:center">
          ${row.thumb
            ? `<img src="${esc(row.thumb)}" alt="第${index + 1}张" loading="lazy"
                style="width:96px;height:128px;object-fit:cover;border-radius:6px;display:block">`
            : `<div style="width:96px;height:128px;border-radius:6px;background:#eef2f7;
                display:flex;align-items:center;justify-content:center">无本地文件</div>`}
          <div class="hint" style="max-width:96px">
            第 ${index + 1} 张${on ? " · 用这张" : ""}<br>
            ${esc(row.why || "")}${row.score != null ? ` ${row.score}` : ""}
          </div>
        </button>`;
      }).join("")}
    </div>`;
}

const shortName = (value) => String(value || "").split(/[\\/]/).pop().slice(0, 14);

function resultsCard() {
  if (!view.runs.length) {
    return `<div class="card"><div class="empty-row">还没有实验记录。跑一组后，这里会按策略并排显示 4 张图。</div></div>`;
  }
  return `
    <div class="card">
      <div class="card-head">
        <div><h3>实验结果</h3><p>同一条记录的 4 张图点开看大图；提示词可展开核对</p></div>
      </div>
      ${view.runs.map(runRow).join("")}
    </div>`;
}

const faceModeLabel = (code) =>
  (FACE_MODES.find((row) => row.code === (code || "face")) || {}).label || "露脸（中模脸）";

function runRow(run) {
  const images = (run.images || []).filter((row) => row.exists);
  const intermediate = (run.posts || []).map((post) => post.intermediate).filter(Boolean);
  return `
    <div style="border-top:1px solid #eef0f5;padding:12px 0">
      <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
        ${stateChip(run.status)}
        <strong>${esc(run.label || run.strategy)}</strong>
        <span class="mono">${esc(run.product_id || "")}</span>
        <span class="hint">${fmt.n(run.count || 0)} 篇 · ${fmt.n(images.length)} 张
          ${run.points ? ` · ${fmt.n(run.points)} 积分` : ""}
          · 脸：${esc(faceModeLabel(run.face_mode))}
          · ${esc(fmt.time ? fmt.time(run.created_at) : run.created_at || "")}</span>
        <span class="grow"></span>
        ${images.length
          ? `<a class="btn btn-sm" href="/api/image-lab/zip/${encodeURIComponent(run.run_id)}">打包下载这 ${images.length} 张</a>`
          : ""}
        ${["queued", "running"].includes(run.status)
          ? `<button class="btn btn-sm" data-act="lab-stop" data-run-id="${esc(run.run_id)}">停止</button>` : ""}
      </div>
      <div class="hint" style="margin:4px 0">参考图：${esc(run.ref_note || "—")}</div>
      ${run.archive_dir ? `<div class="hint">已归档共享盘：<span class="mono">${esc(run.archive_dir)}</span></div>` : ""}
      ${run.error ? `<div class="notice danger">${esc(run.error)}</div>` : ""}
      ${intermediate.length
        ? `<div class="hint">第一步产物：${intermediate.map((path) =>
            `<a href="${esc(imageUrl(path))}" target="_blank">去人留衣图</a>`).join(" · ")}</div>`
        : ""}
      <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:8px">
        ${images.map((row, index) => `
          <div style="display:flex;flex-direction:column;gap:4px;align-items:center">
            <a href="${esc(imageUrl(row.path))}" target="_blank" title="点开看大图">
              <img src="${esc(imageUrl(row.path, true))}" alt="产出" loading="lazy"
                style="width:128px;height:170px;object-fit:cover;border-radius:8px;display:block">
            </a>
            <a class="hint" href="${esc(imageUrl(row.path))}"
              download="${esc(`${run.strategy}-${run.product_id || "product"}-${index + 1}.jpg`)}">⬇ 下载这张</a>
          </div>`).join("") || `<div class="hint">还没有图</div>`}
      </div>
      ${(run.posts || []).filter((post) => post.image_prompt).length
        ? `<details style="margin-top:8px"><summary class="hint">展开提示词（核对用）</summary>
            ${(run.posts || []).filter((post) => post.image_prompt).map((post) => `
              <pre class="hint" style="white-space:pre-wrap;margin:6px 0">第 ${fmt.n(post.idx)} 篇：${esc(String(post.image_prompt).slice(0, 1200))}</pre>`).join("")}
          </details>`
        : ""}
    </div>`;
}

function bind(root, ctx) {
  const pid = root.querySelector("#lab-pid");
  const title = root.querySelector("#lab-title");
  pid?.addEventListener("input", () => { view.productId = pid.value.trim(); });
  title?.addEventListener("input", () => { view.title = title.value.trim(); });
  root.querySelector("#lab-count")?.addEventListener("change", (event) => {
    view.count = Number(event.target.value) || 1;
  });
  root.querySelector("#lab-face-mode")?.addEventListener("change", (event) => {
    view.faceMode = event.target.value || "face";
  });
  root.querySelectorAll("[data-lab-strategy]").forEach((node) => {
    node.addEventListener("change", () => {
      view.strategies[node.dataset.labStrategy] = node.checked;
    });
  });

  // 注意 ui.guard 的约定：只拦 [data-act]，回调签名是 (action, data, event)
  guard(root, async (action, data) => {
    const pidValue = (root.querySelector("#lab-pid")?.value || "").trim();

    if (action === "lab-pick-ref") {
      view.pickedRef = data.ref || "";
      // 选了无人物参考图就顺手把那个策略勾上：不然用户选了图却没勾策略会一脸问号
      view.strategies.noface = true;
      await ctx.reload();
      return;
    }

    if (action === "lab-load-refs") {
      // 只读取第一个商品的主图（多商品时逐个读太慢，批量开跑会用各自的白底优先自动选）
      const first = parseIds(pidValue)[0] || "";
      if (!first) { toast("先填数字商品 ID（可一次粘多个，空格/逗号/换行分隔）", "warn"); return; }
      try {
        const result = await ws.imageLabRefs(first, ctx.state?.shop || "");
        view.productId = pidValue;
        view.refs = (result.refs || []).filter((row) => row.exists);
        // 默认用系统推荐的「白底/平铺/正面全身」那张；用户点别的就覆盖
        view.suggested = result.suggested || "";
        view.pickedRef = view.suggested;
        if (!view.refs.length) toast(`商品 ${first} 还没采集到主图，先去「素材中心」采一次`, "warn");
        await ctx.reload();
      } catch (error) {
        toast(error.message || "读主图失败", "err");
      }
      return;
    }

    if (action === "lab-refresh") { await ctx.reload(); return; }

    if (action === "lab-stop") {
      const ok = await confirmAction("停止这条实验？已经在生成的那一篇会跑完。");
      if (!ok) return;
      try {
        await ws.imageLabStop({ run_id: data.runId || "" });
        toast("已标记停止", "ok");
        await ctx.reload();
      } catch (error) { toast(error.message || "停止失败", "err"); }
      return;
    }

    if (action === "lab-start" || action === "lab-dry") {
      const dryRun = action === "lab-dry";
      const ids = parseIds(pidValue);
      if (!ids.length) {
        toast("先填数字商品 ID（可一次粘多个，空格/逗号/换行分隔）", "warn");
        return;
      }
      const picked = Object.keys(view.strategies).filter((code) => view.strategies[code]);
      if (!picked.length) { toast("至少勾一个策略", "warn"); return; }
      if (picked.includes("noface") && !view.pickedRef) {
        toast("「指定参考图」要先在上面点一张图（默认会用推荐的那张）", "warn");
        return;
      }
      const perProduct = picked.reduce((sum, code) => sum + (code === "twostep" ? 8 : 4), 0);
      const units = perProduct * view.count * ids.length;
      if (!dryRun) {
        const ok = await confirmAction(
          `这会真的调即梦出图：\n${ids.length} 个商品 × ${picked.join(" / ")} × ${view.count} 篇`
          + `\n预计 ${ids.length * picked.length * view.count} 条记录、约 ${units} 积分。继续？`);
        if (!ok) return;
      }
      const body = {
        product_ids: ids,
        shop: ctx.state?.shop || "",
        title: (root.querySelector("#lab-title")?.value || "").trim(),
        count: view.count,
        strategies: picked,
        // 指定参考图只对第一个商品有意义；批量时其余商品各自用「白底/平铺」自动优选
        refs: (view.pickedRef && ids.length === 1) ? { noface: { path: view.pickedRef } } : {},
        face_mode: view.faceMode || "face",
        dry_run: dryRun,
      };
      try {
        const result = await ws.imageLabStart(body);
        const runs = (result.runs || []).length;
        const skipped = (result.skipped || []).length;
        toast(dryRun
          ? `只排场景：${runs} 条（不花积分）`
          : `已开跑 ${runs} 条${skipped ? `，跳过 ${skipped} 个商品` : ""}，出图约 1 分钟/条`,
        skipped && !runs ? "warn" : "ok");
        if (skipped) {
          console.warn("跳过的商品", result.skipped);
        }
        await ctx.reload();
      } catch (error) { toast(error.message || "开跑失败", "err"); }
    }
  });
}

/** 从文本框里解析商品 ID 列表（和后端同一套规则：空格/逗号/顿号/换行） */
function parseIds(text) {
  const rows = String(text || "")
    .replace(/[，、;；|\t\r\n]/g, " ")
    .split(" ")
    .map((token) => token.trim())
    .filter((token) => /^\d{6,20}$/.test(token));
  return Array.from(new Set(rows));
}

function startPolling(ctx) {
  if (view.timer) clearInterval(view.timer);
  view.timer = setInterval(async () => {
    if (document.hidden) return;
    // 已经离开买家秀页（#view 里没有买家秀的输入框）就停掉：以前这个定时器不停，
    // 切到「生图中心」后每 8 秒把那边最后一张卡片换成买家秀的「实验结果」。回到本页 render 会重新起。
    if (!document.querySelector("#view #lab-pid")) {
      clearInterval(view.timer);
      view.timer = null;
      return;
    }
    try {
      const data = await ws.imageLabRuns(20);
      const runs = data.runs || [];
      const busy = runs.some((run) => ["queued", "running"].includes(run.status));
      if (!busy) {
        clearInterval(view.timer);
        view.timer = null;
      }
      view.runs = runs;
      const host = document.getElementById("view");
      if (!host?.querySelector("#lab-pid")) return;   // 取数据期间切走了：别往别的页面里写
      // 只换结果区，避免整页重渲染把用户正在填的输入框冲掉
      if (host && runs.length) {
        const wrapper = document.createElement("div");
        wrapper.innerHTML = resultsCard();
        const fresh = wrapper.firstElementChild;
        const existing = host.lastElementChild;
        if (fresh && existing && existing.classList.contains("card")) existing.replaceWith(fresh);
      }
    } catch { /* 轮询失败不管，下次再来 */ }
  }, 8000);
}
