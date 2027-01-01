// 视频仓库：所有生成的短视频集中在这里，按坑位勾选后一键发布。
// 数据源：GET /api/videos（含每个坑位的发布状态）、POST /api/videos/publish、
//        POST /api/videos/local/import（把本地一批视频登记进仓库）
import { ws } from "../api.js";
import {
  chip, confirmAction, esc, fmt, guard, notice, shiftRange, table, toast,
} from "../ui.js";

const view = { busy: false, guangheFilter: "", batchId: "" };

const STATUS_LABEL = {
  idle: "未发布", queued: "已排队", running: "执行中", done: "已挂载",
  submitted: "已提交", published: "已发布", review: "待核对", occupied: "坑位已有视频", checked: "已自检",
  available: "可追加", full: "视频位已满", pending_attach: "待挂载",
  waiting_review: "等待千牛审核", rejected: "审核未通过",
  failed: "失败", deleted: "已删除", gone: "平台已无", cancelled: "已取消", unsupported: "未接入",
};
const statusChip = (status) => chip(
  ["done", "submitted", "published"].includes(status) ? "pass" : ["failed", "rejected"].includes(status) ? "err"
    : ["queued", "running", "review", "occupied", "available", "full", "pending_attach", "waiting_review"].includes(status) ? "warn" : "plain",
  STATUS_LABEL[status] || status || "未发布");
const SOURCE_LABEL = { local_import: "本地导入", jimeng: "即梦", video_flywheel: "视频飞轮" };
const BATCH_SOURCE_LABEL = { ...SOURCE_LABEL, manual: "手动创建" };
const PRODUCT_ID = /^[0-9]{6,20}$/;

/** 批次台账：主数据在视频仓库；飞轮和本地导入只是创建批次的入口。 */
function batchMarkup(info, current) {
  const batches = Array.isArray(info.batches) ? info.batches : [];
  const unbatched = info.unbatched || {};
  const rows = [...batches];
  if (Number(unbatched.videos || 0) > 0) rows.push(unbatched);
  const selected = String(current || "");
  const progress = (row) => {
    // 一个视频登记时会带主图/搜推/光合三个坑位；飞轮批次实际只发其中部分坑位，
    // 不能拿三坑位总和当分母（80 个视频显示成 240 个任务，看起来像扫了 240 条）。
    const short = { main: "主图", soutui: "搜推", guanghe: "光合" };
    const entries = Object.entries(row.targets || {});
    const used = entries.filter(([, target]) => ["published", "failed", "active", "review", "deleted", "gone"]
      .some((key) => Number(target[key] || 0) > 0));
    if (!used.length) return "未开始（三个坑位都尚未发布）";
    return used.map(([key, target]) => {
      const parts = [`${short[key] || target.label || key} 已完成${fmt.n(target.published || 0)}/${fmt.n(target.total || 0)}`];
      if (target.active) parts.push(`进行中${fmt.n(target.active)}`);
      if (target.review) parts.push(`待核对${fmt.n(target.review)}`);
      if (target.failed) parts.push(`失败${fmt.n(target.failed)}`);
      if (target.deleted) parts.push(`已删除${fmt.n(target.deleted)}`);
      if (target.gone) parts.push(`平台已无${fmt.n(target.gone)}`);
      return parts.join(" · ");
    }).join(" ｜ ");
  };
  const options = [`<option value="">全部批次</option>`]
    .concat(batches.map((row) => `<option value="${esc(row.batch_id)}"${
      selected === row.batch_id ? " selected" : ""}>${esc(row.name || row.batch_id)}</option>`))
    .concat(Number(unbatched.videos || 0) > 0
      ? [`<option value="none"${selected === "none" ? " selected" : ""}>未分批（${fmt.n(unbatched.videos)} 条）</option>`]
      : []);
  return `<div class="card" id="vs-batch-card">
    <div class="card-head">
      <div><h3>批次管理</h3><p>飞轮、本地导入自动归批；这里看每批的视频数和三个坑位的完成情况。
        清空筛选就是全部视频。</p></div>
      <span class="spacer"></span>
      <label class="field" style="margin:0;min-width:260px">
        <select id="vs-batch-filter" aria-label="按批次筛选">${options.join("")}</select>
      </label>
    </div>
    <div class="card-body">
      ${table([
        { label: "批次", render: (row) => `<strong>${esc(row.name || "未分批")}</strong>
          <div class="hint">${row.batch_id ? esc(row.batch_id) : "历史视频 / 尚未建批"}${
            row.note ? ` · ${esc(row.note)}` : ""}</div>` },
        { label: "来源", render: (row) => esc(BATCH_SOURCE_LABEL[row.source] || row.source || "—") },
        { label: "创建时间", render: (row) => esc(fmt.time(row.created_at)) },
        { label: "视频", render: (row) => fmt.n(row.videos || 0), align: "right" },
        { label: "任务进度", render: (row) => `<span title="只统计本批实际用到的发布坑位；未开始的三个坑位不计入分母">${progress(row)}</span>` },
        { label: "操作", render: (row) => `<button class="btn btn-sm" type="button"
          data-act="vs-batch-view" data-id="${esc(row.batch_id || "none")}">查看</button>` },
      ], rows, { empty: "还没有批次。跑一次视频飞轮或在下面导入本地视频后会自动建批。" })}
    </div>
  </div>`;
}

export async function render(root, ctx) {
  const focused = sessionStorage.getItem("video-batch-focus");
  if (focused) {
    view.batchId = focused;
    sessionStorage.removeItem("video-batch-focus");
  }
  const info = await ws.videos(view.batchId).catch(() => ({
    videos: [], targets: [], batches: [], unbatched: { videos: 0 },
  }));
  if (!root.isConnected) return;
  const videos = Array.isArray(info.videos) ? info.videos : [];
  const batches = Array.isArray(info.batches) ? info.batches : [];
  // 光合视频状态筛选（2026-12-09 需求）：按 row.targets.guanghe.status 过滤
  const guangheOf = (row) => String(((row.targets || {}).guanghe || {}).status || "");
  const guangheCounts = videos.reduce((acc, row) => {
    const key = guangheOf(row) || "__empty__";
    acc[key] = (acc[key] || 0) + 1;
    return acc;
  }, {});
  const guangheFilter = view.guangheFilter || "";
  const shownVideos = !guangheFilter
    ? videos
    : videos.filter((row) => (guangheOf(row) || "__empty__") === guangheFilter);
  const targets = Array.isArray(info.targets) && info.targets.length
    ? info.targets
    : [{ key: "main", label: "主图视频位", supported: true },
       { key: "soutui", label: "搜推素材位", supported: true },
       { key: "guanghe", label: "光合视频", supported: true }];
  // 2026-12-24：被「文案和商品不符」拦下的那些条 —— 页面上要有一个按钮能按商品标题重写
  const blockedCopy = videos.filter((row) => {
    const guanghe = (row.targets || {}).guanghe || {};
    const soutui = (row.targets || {}).soutui || {};
    const hit = (state) => String(state.message || "").includes("文案");
    return (guanghe.status === "failed" && hit(guanghe))
      || (soutui.status === "failed" && hit(soutui));
  });

  root.innerHTML = `
      ${batchMarkup(info, view.batchId)}
      <div class="card" id="vs-local-scanner"></div>
      <div class="toolbar" style="padding:8px 16px 0">
          <select id="vs-guanghe-filter" class="btn btn-sm" style="min-width:190px">
            <option value="">光合视频：全部（${fmt.n(videos.length)}）</option>
            ${Object.entries(guangheCounts).sort((a, b) => b[1] - a[1])
              .map(([key, total]) => `<option value="${esc(key)}">${
                esc(key === "__empty__" ? "未发布" : (STATUS_LABEL[key] || key))}（${fmt.n(total)}）</option>`)
              .join("")}
          </select>
      </div>

    <div class="card">
      <div class="card-head">
        <div><h3>视频仓库</h3><p>当前筛选 ${fmt.n(videos.length)} 条 · 关联商品后可勾选发布坑位${
          view.batchId ? ` · 批次：${esc(view.batchId === "none" ? "未分批"
            : ((batches.find((row) => row.batch_id === view.batchId) || {}).name || view.batchId))}` : ""}</p></div>
        <div class="toolbar">
          <label class="field" style="margin:0;min-width:200px">
            <input id="vs-link-product" type="text" placeholder="关联商品ID（光合用，可留空）" />
          </label>
          <button class="btn btn-sm" data-act="vs-import">导入本地视频</button>
          <button class="btn btn-sm" data-act="vs-refresh">刷新</button>
          <button class="btn btn-sm" data-act="vs-sync-guanghe">回采光合状态</button>
          ${Number(info.rejected_count || 0) ? `<button class="btn btn-sm" data-act="vs-delete-rejected"
            title="只删除已回采确认公域审核不通过且带回作品 ID 的光合作品">删除审核不通过（${fmt.n(info.rejected_count)}）</button>` : ""}
          <button class="btn btn-primary btn-sm" data-act="vs-publish">一键发布勾选的坑位<span
            id="vs-pick-count"></span></button>
        </div>
      </div>
      <div class="toolbar" style="padding:10px 16px 0;flex-wrap:wrap">
        <button class="btn btn-sm" data-act="vs-check-all">全选所有坑位</button>
        <button class="btn btn-sm" data-act="vs-check-none">全不选</button>
        <span class="hint">按坑位批量勾选（只勾还没发布的）：</span>
        <button class="btn btn-sm" data-act="vs-check-target" data-target="main">主图视频位</button>
        <button class="btn btn-sm" data-act="vs-check-target" data-target="soutui">搜推素材位</button>
        <button class="btn btn-sm" data-act="vs-check-target" data-target="guanghe">光合视频</button>
        ${blockedCopy.length ? `<button class="btn btn-sm" data-act="vs-rewrite-copy"
          title="被「文案和商品不符」拦下的那几条，按商品标题重写文案">按商品标题重写被拦文案（${fmt.n(blockedCopy.length)}）</button>` : ""}
      </div>
      ${table([
        {
          label: "",
          render: (row) => `<input type="checkbox" data-vs-video="1" data-id="${esc(row.video_id)}" />`,
        },
        {
          label: "视频",
          render: (row) => {
            const name = row.name || String(row.path || "").split(/[\\/]/).pop();
            const poster = row.poster_url
              ? `<img src="${esc(row.poster_url + "&thumb=1")}" alt="封面" loading="lazy"
                  style="width:64px;height:80px;object-fit:cover;border-radius:6px;display:block" />`
              : `<div style="width:64px;height:80px;border-radius:6px;background:#eef2f7;
                  display:flex;align-items:center;justify-content:center;font-size:20px">▶</div>`;
            return `<div style="display:flex;gap:10px;align-items:center">
              <a href="#" data-act="vs-play" data-url="${esc(row.url || "")}"
                data-name="${esc(name)}" title="点击播放"
                style="position:relative;text-decoration:none">${poster}
                <span style="position:absolute;inset:0;display:flex;align-items:center;
                  justify-content:center;color:#fff;font-size:20px;text-shadow:0 1px 4px #0008">▶</span>
              </a>
              <div><span class="mono">${esc(name)}</span>
                <div class="hint">${row.exists ? `${fmt.n(row.size_kb)} KB` : "文件缺失"}${row.archive_dir ? " · 已归档共享盘" : ""}</div>
              </div>
            </div>`;
          },
        },
        {
          label: "商品 / 篇",
          render: (row) => {
            const source = SOURCE_LABEL[row.source] || row.source || "即梦";
            const detail = row.run_id ? `第 ${fmt.n(row.idx)} 篇 · ${source}` : source;
            // 2026-12-24 用户要求：把「发光合用的标题」也显示在这一列
            // 优先显示那条发布任务里实际带出去的标题；还没发过就用视频仓库里存的标题
            const gh = (row.targets || {}).guanghe || {};
            const title = gh.title || row.title || "";
            return `<span class="mono">${esc(row.product_id || "—")}</span>
              <div class="hint">${esc(detail)}${!PRODUCT_ID.test(row.product_id || "") ? " · 缺少有效商品 ID" : ""}</div>
              ${title ? `<div class="hint" title="${esc(title)}">光合标题：${esc(title)}</div>` : ""}`;
          },
        },
        ...targets.map((target) => ({
          label: target.label,
          render: (row) => {
            const state = (row.targets || {})[target.key] || {};
            const why = !row.exists ? "文件缺失"
              : !PRODUCT_ID.test(row.product_id || "") ? "缺少有效商品 ID"
              : !target.supported ? "执行端未接入"
              : state.can_publish === false || (state.can_publish == null && ["queued", "running", "done", "waiting_review", "rejected"].includes(state.status))
                ? STATUS_LABEL[state.status] || "请先核对执行回执" : "";
            return `<label class="hint" style="display:flex;gap:6px;align-items:center"
                ${why ? `title="${esc(why)}"` : ""}>
              <input type="checkbox" data-vs-target="1" data-id="${esc(row.video_id)}"
                data-target="${esc(target.key)}" ${why ? "disabled" : ""} />
              ${statusChip(state.status)}
            </label>
            ${state.work_id ? `<div class="hint" title="回写的光合作品 ID">作品ID
              <span class="mono">${esc(state.work_id)}</span></div>` : ""}
            ${state.message ? `<div class="hint" title="${esc(state.message)}">${esc(String(state.message).slice(0, 64))}</div>` : ""}
            ${state.status === "waiting_review" && state.next_review_at ? `<div class="hint">下次检查 ${esc(fmt.time(state.next_review_at))}</div>` : ""}
            ${state.status === "review" ? `<button class="btn btn-sm" type="button" data-act="vs-reset-target"
              data-id="${esc(row.video_id)}" data-target="${esc(target.key)}"
              title="去平台确认这条确实没发出去之后点这里，坑位会退回可发布状态">核实没发出去 → 退回重试</button>` : ""}`;
          },
        })),
        {
          label: "时间",
          render: (row) => {
            const gh = (row.targets || {}).guanghe || {};
            const published = gh.published_at || "";
            const recent = gh.work_id ? gh.updated_at : "";
            // 2026-12-31：旧视频重试成功后，入库时间仍是原日期（如 12/29），
            // 光合发布时间却是今天。两个时间分开显示，避免把入库日当成发布日。
            if (published) return `<div>光合发布 ${esc(fmt.time(published))}</div>
              <div class="hint">入库 ${esc(fmt.time(row.created_at))}</div>`;
            if (recent) return `<div>最近状态 ${esc(fmt.time(recent))}</div>
              <div class="hint">入库 ${esc(fmt.time(row.created_at))}</div>`;
            return `<span class="dim">入库 ${esc(fmt.time(row.created_at))}</span>`;
          },
        },
      ], shownVideos, { onEmpty: guangheFilter ? "没有符合该光合状态的视频。" : "暂无视频，可从上方扫描并导入。" })}
    </div>
  `;

  const scanner = root.querySelector("#vs-local-scanner");
  bindLocalVideoScanner(scanner, ctx);
  // 光合视频状态筛选：选中值存模块级 view，刷新后保留
  const guangheSelect = root.querySelector("#vs-guanghe-filter");
  if (guangheSelect) {
    guangheSelect.value = view.guangheFilter || "";
    guangheSelect.addEventListener("change", async (event) => {
      view.guangheFilter = event.target.value || "";
      await ctx.reload();
    });
  }
  const batchSelect = root.querySelector("#vs-batch-filter");
  if (batchSelect) {
    batchSelect.value = view.batchId || "";
    batchSelect.addEventListener("change", async (event) => {
      view.batchId = event.target.value || "";
      await ctx.reload();
    });
  }
  guard(root, async (action, data) => {
    if (action === "vs-import") {
      scanner.scrollIntoView({ block: "start" });
      scanner.querySelector("#vi-path").focus();
      return;
    }
    if (view.busy) {
      toast("上一步还在处理，等它回执后再点", "warn");
      return;
    }
    if (action === "vs-batch-view") {
      view.batchId = data.id || "";
      await render(root, ctx);
      return;
    }
    if (action === "vs-reset-target") {
      // 2026-12-24：待核对（填充完成但发布未确认）的坑位勾选框是灰的，这里是人工退出口
      const videoId = data.id || "";
      const target = data.target || "";
      const ok = await confirmAction(
        "确认这一条在平台上确实没有发出去吗？\n\n"
        + "点「退回重试」后，这个坑位会退回未发布，可以重新勾选再点「一键发布勾选的坑位」。\n"
        + "如果其实已经发布成功，请不要退回（会重复发一条），先去「回采光合状态」。",
        { okText: "核实没发出去，退回重试", danger: true });
      if (!ok) return;
      try {
        const result = await ws.videosResetTarget({ video_id: videoId, target });
        toast(result.message || "已退回可发布状态", "ok");
      } catch (error) {
        toast(error.message || "退回失败", "err");
      }
      await render(root, ctx);
      return;
    }
    if (action === "vs-rewrite-copy") {
      // 2026-12-24：被「文案和商品不符」拦下的那几条，按商品标题重写文案（重写完坑位退回可选）
      view.busy = true;
      try {
        const result = await ws.videosRewriteCopy({
          shop: (ctx.state && ctx.state.shop) || "",
          paths: blockedCopy.map((row) => row.path),
        });
        toast(result.message || `已重写 ${fmt.n(result.count || 0)} 条文案`, "ok");
      } catch (error) {
        toast(error.message || "重写文案失败", "err");
      } finally {
        view.busy = false;
      }
      await render(root, ctx);
      return;
    }
    if (action === "vs-sync-guanghe") {
      // 手动回采光合视频的真实发布状态（页面按钮，2026-12-09）
      view.busy = true;
      const pickedVideos = [...root.querySelectorAll("input[data-vs-video]:checked")]
        .map((box) => box.dataset.id).filter(Boolean);
      if (!pickedVideos.length) {
        view.busy = false;
        toast("先勾选要回采的视频（左侧方框）", "warn");
        return;
      }
      let started = null;
      try {
        started = await ws.videosSyncGuanghe({
          shop: (ctx.state && ctx.state.shop) || "", video_ids: pickedVideos,
        });
      } catch (error) {
        view.busy = false;
        toast(error.message || "回采排队失败", "err");
        return;
      }
      if (!started || !started.queued) {
        view.busy = false;
        toast((started && started.message)
          || "选中的视频里没有待回采的光合视频（已确认发布或没有作品 ID）", "warn");
        return;
      }
      toast(started.message || "已排队回采，等待执行端…", "ok");
      try {
        for (let attempt = 0; attempt < 40; attempt += 1) {
          await new Promise((resolve) => setTimeout(resolve, 5000));
          let state = null;
          try {
            state = await ws.videosSyncGuangheState(started.rpa_id, pickedVideos);
          } catch {
            continue;
          }
          if (state && state.status === "done") {
            toast(`回采完成：已发布 ${state.published}｜失败 ${state.failed}`
              + `｜审核中 ${state.submitted}｜未采到 ${state.missing}`, "ok");
            await ctx.reload();
            return;
          }
          if (state && state.status === "failed") {
            toast(state.message || "回采失败", "err");
            return;
          }
        }
        toast("回采超时（执行端没在 3 分钟内回执），稍后刷新看结果", "warn");
        await ctx.reload();
      } finally {
        view.busy = false;
      }
      return;
    }
    if (action === "vs-delete-rejected") {
      const count = Number(info.rejected_count || 0);
      if (!count) {
        toast("当前没有已回采确认审核不通过、且带作品 ID 的光合视频", "warn");
        return;
      }
      const accepted = await confirmAction(
        `将删除 ${fmt.n(count)} 个光合「公域审核不通过」的作品。\n\n`
        + "只处理已经回采确认审核不通过且有作品 ID 的作品；审核中、审核通过、"
        + "没有作品 ID 的都不会动。删除后平台不再展示，这个动作不能撤回。要继续吗？",
        { okText: `删除 ${fmt.n(count)} 个作品`, danger: true });
      if (!accepted) return;
      view.busy = true;
      let started = null;
      try {
        started = await ws.videosDeleteRejected({
          shop: (ctx.state && ctx.state.shop) || "",
        });
      } catch (error) {
        view.busy = false;
        toast(error.message || "删除排队失败", "err");
        return;
      }
      if (!started || !started.queued) {
        view.busy = false;
        toast((started && started.message) || "没有可删除的审核不通过作品", "warn");
        await ctx.reload();
        return;
      }
      toast(started.message || `已排队删除 ${fmt.n(started.works || 0)} 个作品`, "ok");
      try {
        for (let attempt = 0; attempt < 96; attempt += 1) {
          await new Promise((resolve) => setTimeout(resolve, 5000));
          let state = null;
          try {
            state = await ws.videosDeleteRejectedState(started.rpa_id);
          } catch {
            continue;
          }
          if (state && state.status === "done") {
            toast(`删除完成：已删除 ${fmt.n(state.deleted || 0)}｜平台已无 ${fmt.n(state.missing || 0)}`
              + `｜跳过 ${fmt.n(state.skipped || 0)}｜失败 ${fmt.n(state.failed || 0)}`, "ok");
            await ctx.reload();
            return;
          }
          if (state && state.status === "failed") {
            toast(state.message || "删除失败", "err");
            await ctx.reload();
            return;
          }
        }
        toast("删除任务还在执行，稍后刷新看结果", "warn");
        await ctx.reload();
      } finally {
        view.busy = false;
      }
      return;
    }
    if (action === "vs-check-all") {
      // 批量勾选：视频行 + 所有「可发布」的坑位（disabled 的说明还没法发，跳过）
      root.querySelectorAll("input[data-vs-video], input[data-vs-target]:not([disabled])")
        .forEach((box) => { box.checked = true; });
      syncCount();
      return;
    }
    if (action === "vs-check-none") {
      root.querySelectorAll("input[data-vs-video], input[data-vs-target]")
        .forEach((box) => { box.checked = false; });
      syncCount();
      return;
    }
    if (action === "vs-check-target") {
      // 只勾某一列坑位（主图视频位 / 搜推素材位 / 光合视频）
      root.querySelectorAll(`input[data-vs-target][data-target="${data.target}"]:not([disabled])`)
        .forEach((box) => { box.checked = true; });
      syncCount();
      return;
    }
    if (action === "vs-refresh") {
      await ctx.reload();
      return;
    }
    if (action === "vs-play") {
      const url = data.url || "";
      if (!url) {
        toast("这条视频找不到文件", "err");
        return;
      }
      // 页面内播放（代理支持 Range，可拖动进度条）
      const overlay = document.createElement("div");
      overlay.style.cssText = "position:fixed;inset:0;background:rgba(15,23,42,.82);z-index:9999;"
        + "display:flex;align-items:center;justify-content:center;flex-direction:column;gap:12px;padding:24px";
      overlay.innerHTML = `
        <video controls autoplay playsinline src="${esc(url)}"
          style="max-width:min(92vw,960px);max-height:80vh;border-radius:10px;background:#000"></video>
        <div style="color:#e5e7eb;font-size:13px">${esc(data.name || "")}
          · 点空白处或按 Esc 关闭 ·
          <a href="${esc(url)}" target="_blank" rel="noopener" style="color:#93c5fd">在新窗口打开</a></div>`;
      const close = () => {
        overlay.remove();
        document.removeEventListener("keydown", onKey);
      };
      const onKey = (event) => {
        if (event.key === "Escape") close();
      };
      overlay.addEventListener("click", (event) => {
        if (event.target === overlay) close();
      });
      document.addEventListener("keydown", onKey);
      document.body.appendChild(overlay);
      return;
    }
    if (action === "vs-publish") {
      const chosen = [...root.querySelectorAll("input[data-vs-target]:checked")]
        .map((box) => ({ video_id: box.dataset.id, target: box.dataset.target }));
      if (!chosen.length) {
        toast("先勾选视频的坑位（每个视频可勾多个坑位）", "err");
        return;
      }
      const linkInput = root.querySelector("#vs-link-product");
      const linkId = chosen.some((item) => item.target === "guanghe") ? (linkInput?.value || "").trim() : "";
      if (linkId && !PRODUCT_ID.test(linkId)) {
        toast("光合关联商品 ID 必须是 6–20 位数字", "warn");
        return;
      }
      const ok = await confirmAction(
        `发布 ${chosen.length} 个坑位？` + (linkId ? `（光合挂商品 ${linkId}）` : ""),
        { okText: "发布", danger: true });
      if (!ok) return;
      view.busy = true;
      const grouped = {};
      for (const item of chosen) {
        grouped[item.video_id] = grouped[item.video_id] || [];
        grouped[item.video_id].push(item.target);
      }
      const queued = [];
      const skipped = [];
      const failed = [];
      try {
        for (const [videoId, targetList] of Object.entries(grouped)) {
          try {
            const result = await ws.videosPublish({ video_id: videoId, targets: targetList,
              link_product_id: linkId, dry_run: false });
            queued.push(...(result.queued || []));
            skipped.push(...(result.skipped || []));
          } catch (error) {
            // 单条失败不影响其它视频：收集起来最后一起报
            failed.push({ video_id: videoId, targets: targetList,
              reason: error.message || "发布失败" });
          }
        }
      } finally {
        view.busy = false;
      }
      if (queued.length) {
        toast(`已排队 ${queued.length} 个坑位`
          + (skipped.length ? `，跳过 ${skipped.length}（${skipped[0].reason || ""}）` : ""),
          skipped.length || failed.length ? "warn" : "ok");
      }
      if (failed.length) {
        toast(`${failed.length} 条视频没发出去：${failed[0].reason}`, "err");
        console.warn("[videos] failed:", failed);
      }
      if (!queued.length && !failed.length) {
        toast(skipped[0]?.reason || "勾选的坑位都被跳过了", "warn");
      }
      await ctx.reload();
    }
  });
  // 勾选计数
  const syncCount = () => {
    const total = root.querySelectorAll("input[data-vs-target]").length;
    const checked = root.querySelectorAll("input[data-vs-target]:checked").length;
    const label = root.querySelector("#vs-pick-count");
    if (label) label.textContent = checked ? `（${checked}/${total}）` : "";
  };
  root.querySelectorAll("input[data-vs-target]").forEach((box) => {
    box.addEventListener("change", syncCount);
  });
  syncCount();

  // Shift+点击区间选择（2026-12-09 需求）
  //   · 左侧「视频」框：整行区间
  //   · 三个坑位列：各自独立区间（不会跨列乱连）
  // checkbox 的 click 事件触发时 checked 已是新值，所以以 box.checked 为准。
  let lastRowBox = null;
  const lastTargetBox = {};
  root.addEventListener("click", (event) => {
    const box = event.target.closest("input[data-vs-video], input[data-vs-target]");
    if (!box || box.disabled) return;
    if (box.matches("input[data-vs-video]")) {
      if (event.shiftKey && lastRowBox) {
        const all = [...root.querySelectorAll("input[data-vs-video]")];
        const from = all.indexOf(lastRowBox);
        const to = all.indexOf(box);
        if (from >= 0 && to >= 0) {
          all.slice(Math.min(from, to), Math.max(from, to) + 1)
            .forEach((node) => { node.checked = box.checked; });
        }
      }
      lastRowBox = box;
      return;
    }
    const target = box.dataset.target || "";
    const previous = lastTargetBox[target];
    if (event.shiftKey && previous) {
      const all = [...root.querySelectorAll(
        `input[data-vs-target][data-target="${target}"]:not([disabled])`)];
      const from = all.indexOf(previous);
      const to = all.indexOf(box);
      if (from >= 0 && to >= 0) {
        all.slice(Math.min(from, to), Math.max(from, to) + 1)
          .forEach((node) => { node.checked = box.checked; });
        syncCount();
      }
    }
    lastTargetBox[target] = box;
  });
}

// ---------------------------------------------------------------- 导入本地视频
const PRODUCT_RE = /(?<!\d)(\d{6,20})(?!\d)/;

function guessedProductId(name) {
  const match = String(name || "").match(PRODUCT_RE);
  return match ? match[1] : "";
}

function thumbUrl(path) {
  return `/api/materials/local/thumb?path=${encodeURIComponent(path)}`;
}

/** 复用素材中心的扫描与预览，选中后登记视频路径和商品。 */
function bindLocalVideoScanner(scanner, ctx) {
  const state = { rows: [], picked: new Set(), busy: false, error: "", filter: "", notes: {} };
  scanner.innerHTML = `
    <div class="card-head">
      <div><h3>本地文件夹扫描</h3><p>扫描视频，核对商品 ID 后导入仓库。</p></div>
      <button class="btn btn-primary btn-sm" data-vi="import" disabled>导入选中的 0 条</button>
    </div>
    <div class="card-body">
      <div class="filter-bar">
        <label for="vi-path">文件夹</label>
        <input id="vi-path" type="text" style="min-width:360px"
               placeholder="E:\\素材\\1204（绝对路径）">
        <label class="hint" style="display:flex;align-items:center;gap:6px">
          <input id="vi-recursive" type="checkbox"> 含子文件夹
        </label>
        <button class="btn btn-primary btn-sm" data-vi="scan">扫描</button>
        <span class="grow"></span>
        <label class="field" style="margin:0;min-width:150px">统一商品ID
          <input id="vi-bulk-pid" type="text" placeholder="应用到全部" maxlength="20">
        </label>
        <button class="btn btn-sm" data-vi="apply-pid">应用到全部</button>
      </div>
      <div class="field-row">
        <label class="field">默认标题（留空自动）
          <input id="vi-title" type="text" maxlength="30" placeholder="留空 = 复用买家秀文案 / 本地生成">
        </label>
        <label class="field">默认描述（留空自动）
          <input id="vi-caption" type="text" maxlength="200" placeholder="留空 = 自动生成">
        </label>
      </div>
      <div class="toolbar mt-8">
        <span class="hint grow" id="vi-state" aria-live="polite">填写绝对路径后扫描。导入只登记原文件路径。</span>
        <label class="field" style="margin:0;min-width:200px">筛选视频名称
          <input id="vi-filter" type="text" placeholder="输入文件名关键字，如 1204 或 毛衣">
        </label>
        <button class="btn btn-sm" data-vi="apply-pid-filtered">应用到筛选结果</button>
        <button class="btn btn-sm" data-vi="match-pid" disabled
                title="按文件名里的款号查商品 ID；一对多按近 7 日 GMV 最高预选，无 GMV 按近期视频/最小 ID 兜底，可在候选下拉改选">按文件名匹配商品ID</button>
        <button class="btn btn-sm" data-vi="toggle-paste"
                title="粘贴「文件名,商品ID」一次填满，不依赖款号">粘贴批量填ID</button>
        <button class="btn btn-sm" data-vi="select-all" disabled>全选</button>
        <button class="btn btn-sm" data-vi="select-none" disabled>取消全选</button>
      </div>
      <div class="field-row mt-8" id="vi-paste-wrap" hidden>
        <label class="field grow">粘贴「文件名 → 商品ID」批量填
          <textarea id="vi-paste-pid" rows="3" maxlength="20000"
            placeholder="每行一条：文件名,商品ID&#10;B1476F58242FlowAI12月10日.mp4,1096514734143"></textarea>
          <small>支持逗号 / Tab / 空格分隔，顺序任意（商品ID 是纯数字那一列会自动认出来）；文件名可写全名，也可只写去掉扩展名的主干</small>
        </label>
        <div class="inline-actions">
          <button class="btn btn-sm btn-primary" data-vi="apply-pasted">填入</button>
          <button class="btn btn-sm" data-vi="close-pasted">收起</button>
        </div>
      </div>
      <div id="vi-host" class="mt-8" style="max-height:420px;overflow:auto"></div>
    </div>`;
  const host = scanner.querySelector("#vi-host");
  const stateNode = scanner.querySelector("#vi-state");
  const importButton = scanner.querySelector('[data-vi="import"]');
  const scanButton = scanner.querySelector('[data-vi="scan"]');

  // 按视频文件名筛选（2026-12-09 需求）：筛完可以对筛选结果统一改商品 ID
  const visibleRows = () => {
    const keyword = String(state.filter || "").trim().toLowerCase();
    if (!keyword) return state.rows;
    return state.rows.filter((row) => String(row.name || "").toLowerCase().includes(keyword));
  };
  scanner.addEventListener("input", (event) => {
    if (event.target && event.target.id === "vi-filter") {
      state.filter = event.target.value || "";
      paintRows();
      refreshButtons();
    }
  });

  const paintRows = () => {
    if (!state.rows.length) {
      host.innerHTML = state.error
        ? notice(esc(state.error), "danger")
        : "";
      return;
    }
    const shown = visibleRows();
    if (!shown.length) {
      host.innerHTML = notice(`没有名称包含「${esc(state.filter)}」的视频`, "warn");
      return;
    }
    host.innerHTML = `<div class="list">${shown.map((row) => {
      const index = state.rows.indexOf(row);
      const picked = state.picked.has(row.path);
      const pid = row.product_id || "";
      const bad = !PRODUCT_ID.test(pid);
      const candidates = Array.isArray(row.candidates) ? row.candidates : [];
      const candidateOptions = candidates.map((item) => {
        const gmv = Number(item.gmv || 0);
        return `<option value="${esc(item.product_id)}"${item.product_id === pid ? " selected" : ""}>${
          esc(item.product_id)}${gmv > 0 ? ` · GMV ¥${esc(String(item.gmv))}` : ""}</option>`;
      }).join("");
      return `<div class="list-row" style="align-items:center;gap:10px">
        <input type="checkbox" data-vi-pick="${index}" ${picked ? "checked" : ""}>
        <img src="${esc(thumbUrl(row.path))}" alt="${esc(row.name)}" loading="lazy"
             style="width:60px;height:80px;object-fit:contain;background:#0f172a;border-radius:6px">
        <div class="grow" style="min-width:0">
          <div class="strong truncate" title="${esc(row.path)}">${esc(row.name)}</div>
          <div class="hint">${Math.round((row.size || 0) / 1024)} KB</div>
          ${state.notes[row.path] ? `<div class="hint">${esc(state.notes[row.path])}</div>` : ""}
        </div>
        <div style="width:190px;display:flex;flex-direction:column;gap:6px">
          <label class="field" style="margin:0;width:190px">
            <input data-vi-pid="${index}" type="text" maxlength="20" value="${esc(pid)}"
                   placeholder="商品ID（必填）"
                   style="${bad ? "border-color:#dc2626" : ""}">
          </label>
          ${candidates.length > 1 ? `<select data-vi-candidate="${index}"
              style="max-width:190px" title="同款号对应多个商品，可在这里改选">
            <option value="">手选候选（${candidates.length}）</option>${candidateOptions}
          </select>` : ""}
        </div>
      </div>`;
    }).join("")}</div>`;
  };

  const refreshButtons = () => {
    const count = state.picked.size;
    importButton.disabled = state.busy || count === 0;
    importButton.textContent = `导入选中的 ${count} 条`;
    scanButton.disabled = state.busy;
    scanner.querySelector('[data-vi="select-all"]').disabled = state.busy || count === state.rows.length;
    scanner.querySelector('[data-vi="select-none"]').disabled = state.busy || count === 0;
    const matchButton = scanner.querySelector('[data-vi="match-pid"]');
    if (matchButton) matchButton.disabled = state.busy || state.rows.length === 0;
  };

  /** 按文件名里的款号匹配商品 ID（后端查 style_mappings）。
   *  唯一命中直接填；一对多按近 7 日 GMV 最高预选，无 GMV 按近期视频/最小 ID 兜底，
   *  所有一对多都保留候选手动改选；已经手填过的行不覆盖。 */
  const matchProductIds = async () => {
    if (!state.rows.length) {
      toast("先扫描出视频再匹配", "warn");
      return;
    }
    state.busy = true;
    refreshButtons();
    stateNode.textContent = "按文件名匹配商品 ID…";
    try {
      const result = await ws.videosLocalMatch({
        names: state.rows.map((row) => row.name),
        shop: (ctx && ctx.state && ctx.state.shop) || "",
      });
      const byName = new Map((result.results || []).map((item) => [item.name, item]));
      let filled = 0, multiFilled = 0, unresolved = 0, missing = 0;
      const notes = {};
      state.rows = state.rows.map((row) => {
        const hit = byName.get(row.name);
        if (!hit) return row;
        const ids = hit.product_ids || [];
        const candidates = Array.isArray(hit.candidates) && hit.candidates.length
          ? hit.candidates
          : ids.map((product_id) => ({ product_id, gmv: "" }));
        const base = { ...row, product_ids: ids, candidates,
          match_reason: hit.match_reason || "" };
        if (ids.length === 1) {
          if (PRODUCT_ID.test(row.product_id || "")) return base;   // 手填过的不覆盖
          filled += 1;
          notes[row.path] = `款号 ${hit.style_code} → ${ids[0]}`;
          return { ...base, product_id: ids[0] };
        }
        if (ids.length > 1) {
          if (PRODUCT_ID.test(row.product_id || "")) {
            notes[row.path] = `${hit.match_reason || "同款号多个商品"}；已有手填ID，未覆盖`;
            return base;
          }
          if (hit.auto_fill && hit.suggested_product_id) {
            filled += 1;
            multiFilled += 1;
            notes[row.path] = `${hit.match_reason || "同款号已按规则预选"}`
              + ` → ${hit.suggested_product_id}；可在下拉候选中改选`;
            return { ...base, product_id: hit.suggested_product_id };
          }
          unresolved += 1;
          notes[row.path] = `${hit.match_reason || "同款号多个商品"}；请从下拉候选选择`;
          return base;
        }
        missing += 1;
        notes[row.path] = hit.style_code
          ? `款号 ${hit.style_code} 没有商品映射` : "文件名里没有可识别的款号";
        return base;
      });
      state.notes = notes;
      stateNode.textContent = `匹配完成：已填好 ${filled} 条`
        + (multiFilled ? `（其中一对多已按规则预选 ${multiFilled} 条）` : "")
        + (unresolved ? `｜一对多待手选 ${unresolved} 条（请用每行下拉候选）` : "")
        + (missing ? `｜未匹配 ${missing} 条` : "");
      toast(`按文件名匹配：填好 ${filled} 条`
        + (multiFilled ? `（其中 ${multiFilled} 条由同款号规则预选）` : "")
        + (unresolved ? `，${unresolved} 条一对多需从下拉候选手选` : "")
        + (missing ? `，${missing} 条没匹配上` : ""),
        filled ? "ok" : "warn");
    } catch (error) {
      stateNode.textContent = error.message || "匹配失败";
      toast(error.message || "匹配失败", "err");
    } finally {
      state.busy = false;
      paintRows();
      refreshButtons();
    }
  };

  /** 粘贴「文件名,商品ID」批量填（不依赖款号，一对多也能精确指定）。
   *  容忍逗号 / Tab / 空格分隔且顺序任意：纯数字那一列当商品 ID，其余当文件名。 */
  const applyPastedIds = () => {
    const box = scanner.querySelector("#vi-paste-pid");
    const lines = String(box.value || "").split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    if (!lines.length) {
      toast("先粘贴内容，每行：文件名,商品ID", "warn");
      return;
    }
    const stemOf = (text) => String(text || "").replace(/\.[A-Za-z0-9]{2,5}$/, "").toLowerCase();
    const pairs = new Map();   // 主干(小写) -> 商品ID
    const bad = [];
    lines.forEach((line) => {
      const parts = line.split(/[,，\t]+|\s{1,}/).map((item) => item.trim()).filter(Boolean);
      if (parts.length < 2) {
        bad.push(line);
        return;
      }
      const pidPart = parts.find((item) => PRODUCT_ID.test(item));
      if (!pidPart) {
        bad.push(line);
        return;
      }
      const namePart = parts.filter((item) => item !== pidPart).join(" ").trim();
      if (!namePart) {
        bad.push(line);
        return;
      }
      pairs.set(stemOf(namePart), pidPart);
    });
    if (!pairs.size) {
      toast(`没解析出内容（${bad.length} 行格式不对），应为「文件名,商品ID」`, "err");
      return;
    }
    let filled = 0;
    const missed = [];
    state.rows = state.rows.map((row) => {
      const hit = pairs.get(stemOf(row.name)) || pairs.get(stemOf(row.path));
      if (!hit) {
        missed.push(row.name);
        return row;
      }
      filled += 1;
      return { ...row, product_id: hit };
    });
    state.notes = {};
    paintRows();
    toast(`已按粘贴内容填好 ${filled} 条`
      + (bad.length ? `｜${bad.length} 行格式不对` : "")
      + (missed.length ? `｜${missed.length} 条没在粘贴里出现` : ""),
      filled ? "ok" : "warn");
    stateNode.textContent = `粘贴填入：命中 ${filled} 条`
      + (missed.length ? `｜未命中 ${missed.length} 条（${missed.slice(0, 3).join("、")}）` : "");
  };

  const scan = async () => {
    const path = scanner.querySelector("#vi-path").value.trim();
    const recursive = scanner.querySelector("#vi-recursive").checked;
    state.error = "";
    state.busy = true;
    refreshButtons();
    stateNode.textContent = "扫描中…";
    try {
      const result = await ws.materialsScan({ path, recursive, kind: "video" });
      state.rows = (result.files || []).filter((row) => row.kind === "video").map((row) => ({
        ...row, product_id: guessedProductId(row.name),
      }));
      state.picked = new Set(state.rows.map((row) => row.path));
      stateNode.textContent = `扫到 ${state.rows.length} 个视频`
        + (result.truncated ? `，达到扫描上限 ${result.limit}，可按子目录分批扫描。` : "")
        + (state.rows.length ? " 请核对商品 ID 后导入。" : "。");
    } catch (error) {
      state.rows = [];
      state.picked = new Set();
      state.error = error.message || "扫描失败";
      stateNode.textContent = "";
    } finally {
      state.busy = false;
      paintRows();
      refreshButtons();
    }
  };

  scanner.addEventListener("click", async (event) => {
    const action = event.target.closest("[data-vi]")?.dataset.vi;
    if (!action || state.busy) return;
    if (action === "scan") {
      await scan();
      return;
    }
    if (action === "select-all" || action === "select-none") {
      state.picked = new Set(action === "select-all" ? visibleRows().map((row) => row.path) : []);
      paintRows();
      refreshButtons();
      return;
    }
    if (action === "apply-pid") {
      const pid = scanner.querySelector("#vi-bulk-pid").value.trim();
      if (!PRODUCT_ID.test(pid)) {
        toast("统一商品 ID 必须是 6–20 位数字", "warn");
        return;
      }
      state.rows = state.rows.map((row) => ({ ...row, product_id: pid }));
      paintRows();
      toast(`已把 ${state.rows.length} 条视频的商品 ID 设为 ${pid}`, "ok");
      return;
    }
    if (action === "match-pid") {
      await matchProductIds();
      return;
    }
    if (action === "toggle-paste") {
      const wrap = scanner.querySelector("#vi-paste-wrap");
      if (wrap) {
        wrap.hidden = !wrap.hidden;
        if (!wrap.hidden) scanner.querySelector("#vi-paste-pid")?.focus();
      }
      return;
    }
    if (action === "close-pasted") {
      const wrap = scanner.querySelector("#vi-paste-wrap");
      if (wrap) wrap.hidden = true;
      return;
    }
    if (action === "apply-pasted") {
      applyPastedIds();
      return;
    }
    if (action === "apply-pid-filtered") {
      const pid = scanner.querySelector("#vi-bulk-pid").value.trim();
      if (!PRODUCT_ID.test(pid)) {
        toast("统一商品 ID 必须是 6–20 位数字", "warn");
        return;
      }
      const targets = new Set(visibleRows().map((row) => row.path));
      if (!targets.size) {
        toast("当前筛选结果为空，先输入文件名关键字", "warn");
        return;
      }
      state.rows = state.rows.map((row) => targets.has(row.path) ? { ...row, product_id: pid } : row);
      paintRows();
      toast(`已把筛选出的 ${targets.size} 条视频商品 ID 设为 ${pid}`, "ok");
      return;
    }
    if (action === "import") {
      const items = state.rows.filter((row) => state.picked.has(row.path))
        .map(({ path, product_id }) => ({ path, product_id }));
      const missing = items.filter((item) => !PRODUCT_ID.test(item.product_id));
      if (missing.length) {
        toast(`还有 ${missing.length} 条没有商品 ID（标红那几行），先填或用「统一商品ID」`, "warn");
        return;
      }
      state.busy = true;
      refreshButtons();
      importButton.textContent = "导入中…";
      try {
        const result = await ws.videosImport({
          items,
          shop: (ctx && ctx.state && ctx.state.shop) || "",
          title: scanner.querySelector("#vi-title").value.trim(),
          caption: scanner.querySelector("#vi-caption").value.trim(),
        });
        const okCount = (result.imported || []).length;
        const skipped = (result.skipped || []);
        toast(`已导入 ${okCount} 条` + (skipped.length
          ? `，跳过 ${skipped.length} 条（${skipped[0].reason || ""}）` : ""),
          skipped.length ? "warn" : "ok");
        if (okCount) await ctx.reload();
      } catch (error) {
        toast(error.message || "导入失败", "err");
      } finally {
        state.busy = false;
        refreshButtons();
      }
    }
  });
  // Shift+点击区间多选（2026-12-22）：本地视频导入这条列表也用同一套
  shiftRange(scanner, "[data-vi-pick]");
  scanner.addEventListener("change", (event) => {
    const pick = event.target.closest("[data-vi-pick]");
    if (pick) {
      const row = state.rows[Number(pick.dataset.viPick)];
      if (!row) return;
      if (pick.checked) state.picked.add(row.path);
      else state.picked.delete(row.path);
      refreshButtons();
      return;
    }
    const candidate = event.target.closest("[data-vi-candidate]");
    if (candidate) {
      const row = state.rows[Number(candidate.dataset.viCandidate)];
      if (row && candidate.value) {
        row.product_id = candidate.value;
        state.notes[row.path] = `已手选候选 ${candidate.value}`;
        paintRows();
        refreshButtons();
      }
      return;
    }
    const pid = event.target.closest("[data-vi-pid]");
    if (pid) {
      const row = state.rows[Number(pid.dataset.viPid)];
      if (row) {
        row.product_id = pid.value.trim();
        pid.style.borderColor = PRODUCT_ID.test(row.product_id) ? "" : "#dc2626";
      }
    }
  });
  refreshButtons();
}
