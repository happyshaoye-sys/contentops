// 视频仓库：所有生成的短视频集中在这里，按坑位勾选后一键发布。
// 数据源：GET /api/videos（含每个坑位的发布状态），POST /api/videos/publish
import { ws } from "../api.js";
import {
  chip, confirmAction, esc, fmt, guard, notice, table, toast,
} from "../ui.js";

const view = { busy: false, picks: {} };

const STATUS_LABEL = {
  idle: "未发布", queued: "已排队", running: "发布中", done: "已发布",
  failed: "失败", unsupported: "未接入",
};
const statusChip = (status) => chip(
  status === "done" ? "pass" : status === "failed" ? "err"
    : status === "queued" || status === "running" ? "warn" : "plain",
  STATUS_LABEL[status] || status || "未发布");

export async function render(root, ctx) {
  const info = await ws.videos().catch(() => ({ videos: [], targets: [] }));
  const videos = Array.isArray(info.videos) ? info.videos : [];
  const targets = Array.isArray(info.targets) && info.targets.length
    ? info.targets
    : [{ key: "main", label: "主图视频位", supported: true },
       { key: "soutui", label: "搜推素材位", supported: true },
       { key: "guanghe", label: "光合视频", supported: true }];

  root.innerHTML = `
    ${notice(`这里放所有生成过的短视频。左边是坑位：<strong>${targets.map((item) => item.label).join(" · ")}</strong>；
      勾选要发的坑位，点「一键发布勾选的坑位」。搜推素材位会走「发布素材 ▾ → 发视频 → 上传 → 确认」，
      抽屉里必须关联商品，系统会自动搜商品ID勾选并绑定。`)}

    <div class="card">
      <div class="card-head">
        <div><h3>视频仓库</h3><p>共 ${fmt.n(videos.length)} 条；生图 → 买家秀页「生视频」</p></div>
        <div class="toolbar">
          <label class="field" style="margin:0;min-width:200px">
            <input id="vs-link-product" type="text" placeholder="关联商品ID（光合用，可留空）" />
          </label>
          <button class="btn btn-sm" data-act="vs-refresh">刷新</button>
          <button class="btn btn-primary btn-sm" data-act="vs-publish">一键发布勾选的坑位<span
            id="vs-pick-count"></span></button>
        </div>
      </div>
      ${table([
        {
          label: "",
          render: (row) => `<input type="checkbox" data-vs-video="1" data-id="${esc(row.video_id)}" />`,
        },
        {
          label: "视频",
          render: (row) => {
            const name = String(row.path).split("/").pop();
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
            const linked = Boolean(row.run_id && row.product_id);
            return `<span class="mono">${esc(row.product_id || "—")}</span>
              <div class="hint">${linked ? `第 ${fmt.n(row.idx)} 篇` : "即梦补下载 · 无批次，不能自动发布"} · ${esc(row.source || "jimeng")}</div>`;
          },
        },
        ...targets.map((target) => ({
          label: target.label,
          render: (row) => {
            const state = (row.targets || {})[target.key] || {};
            const linked = Boolean(row.run_id && row.product_id);
            const disabled = !target.supported || !row.exists || !linked;
            const why = !row.exists ? "文件缺失" : (!linked ? "无批次" : (!target.supported ? "执行端未接入" : ""));
            return `<label class="hint" style="display:flex;gap:6px;align-items:center"
                ${why ? `title="${why}，不能勾选"` : ""}>
              <input type="checkbox" data-vs-target="1" data-id="${esc(row.video_id)}"
                data-target="${esc(target.key)}" ${disabled ? "disabled" : ""} />
              ${statusChip(state.status)}
            </label>${state.message ? `<div class="hint">${esc(String(state.message).slice(0, 40))}</div>` : ""}`;
          },
        })),
        {
          label: "时间",
          render: (row) => `<span class="dim">${esc(fmt.time(row.created_at))}</span>`,
        },
      ], videos, { onEmpty: "还没有视频：去「买家秀」勾几张图点「生视频」。" })}
    </div>
  `;

  guard(root, async (action, data) => {
    if (view.busy) {
      toast("上一步还在处理，等它回执后再点", "warn");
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
      const linkId = (linkInput && linkInput.value || "").trim();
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
        toast("勾选的坑位都被跳过了，先看下面的原因", "err");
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
}
