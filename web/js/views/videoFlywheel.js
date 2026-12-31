// 视频飞轮（一级菜单）：每天到点扫视频目录 → 款号匹配商品 ID（一对多取近 7 日 GMV 最高）→ 自动发光合。
// 交互一律走 ui.js 的 guard()：它管「一个 #view 只挂一个 listener + 用最新 handler」，
// 并且每次点完都会把按钮 disabled 还原（自己写 addEventListener 时忘了还原，
// 按钮点一下之后就永远是灰的，再点「没反应」——2026-12-19 真实踩过）。
import { api } from "../api.js";
import { chip, confirmAction, esc, field, fmt, guard, notice, shiftRange, table, toast } from "../ui.js";

let cached = null;   // { status, plan, picked: Set }
// 回溯天数的「草稿值」：改了输入框 / 点「看最近 7 天」都记在这儿，重画页面不会被 policy 里的旧值盖回去
// （2026-12-19 踩过：点「看最近 7 天」预览出 49 条，但紧接着重画把输入框刷回 1，
//  再点「发布勾选」就按 1 天扫 → 扫到 0 个 → 看着像没反应）。
let lookbackDraft = null;
// 扫描目录的草稿值（2026-12-21）：同样的坑——以前目录框只从 service 里返回的 policy 渲染，
// 刷新/预览/任何一次 paint() 都会把你刚敲进去的目录冲掉，看着像「手动改不了」。
// 现在目录一改就记在 dirsDraft 里，重画照草稿渲染；没保存时页面上明说「已改，未保存」。
let dirsDraft = null;

function catalogLine(state) {
  const catalog = state.catalog || {};
  const synced = String(catalog.synced_at || "").slice(5, 16).replace("T", " ");
  const pieces = [
    `款号映射 ${fmt.n(catalog.mappings || 0)} 条 / ${fmt.n(catalog.codes || 0)} 个款号`,
    `商品标题 ${fmt.n(catalog.titles || 0)} 条`,
    `生意参谋 ${esc(catalog.sycm_day || "没读到")}`,
    synced ? `上次同步 ${esc(synced)}` : "还没同步过",
  ];
  const warn = (!catalog.jst_ok ? "聚水潭商品资料读不到；" : "")
    + (!catalog.sycm_ok ? "生意参谋商品表读不到；" : "");
  return `<small class="hint">${pieces.join(" · ")}${warn ? `　⚠️ ${esc(warn)}` : ""}</small>`;
}

const RESULT_CHIP = {
  queued: ["pass", "已发光合"], published: ["pass", "已发布"],
  checked: ["plain", "只填不发"], publish: ["pass", "待发"],
  failed: ["fail", "失败"], skip: ["warn", "跳过"],
};

function resultChip(row) {
  if (row.published) return chip("pass", "已发布");
  if (row.pending) return chip("plain", "已排队");
  const key = row.action === "publish" ? "publish" : row.status;
  const [kind, text] = RESULT_CHIP[key] || ["plain", row.status || "—"];
  return chip(kind, text);
}

function statusMarkup(state) {
  const policy = state.policy || {};
  const run = state.run;
  return `
    <div class="card">
      <div class="card-head">
        <div><h3>运行状态</h3>
          <p>每天北京时间到点扫一遍这些文件夹里的新成片：文件名里的<strong>款号</strong> → 商品 ID
            （一个款号对多个商品时取最近 7 天 GMV 最高的）→ 进视频仓库并发光合。认不出款号的文件直接忽略。</p>
        </div>
        <span class="spacer"></span>
        <button class="btn btn-sm" type="button" data-act="vf-refresh">刷新</button>
      </div>
      <div class="card-body grid">
        <div class="toolbar">
          ${chip(policy.auto ? "pass" : "plain", policy.auto ? `自动已开启（每天 ${esc(policy.at_time)}）` : "自动已关闭")}
          ${chip(policy.dry_run ? "warn" : "plain", policy.dry_run ? "只填不发（不真提交）" : "会真发光合")}
          ${chip(state.auto_ran_today ? "pass" : "plain",
            state.auto_ran_today ? `今天已自动跑（${esc(state.day)}）`
              : (state.ran_today ? `今天手动跑过（${esc(state.day)}），到点还会自动跑`
                : `今天还没跑（${esc(state.day)}）`))}
          ${chip(state.latest_gmv_day ? "plain" : "warn", `GMV 最新到 ${esc(state.latest_gmv_day || "无")}`)}
          ${chip("plain", `已发 ${fmt.n(state.counts?.queued || 0)} · 失败 ${fmt.n(state.counts?.failed || 0)} · 跳过 ${fmt.n(state.counts?.skip || 0)}`)}
        </div>
        ${run ? `<small class="hint">今天这次（${esc((run.ran_at || "").slice(11, 16))}）：扫描 ${fmt.n(run.scanned)} 个
          ／匹配 ${fmt.n(run.matched)} 个／已发 ${fmt.n(run.queued)} 条／跳过 ${fmt.n(run.skipped)} 个 ·
          ${esc(run.detail || "")}</small>` : ""}
        ${run?.batch_id ? `<div class="toolbar" style="padding:8px 0 0">
          <button class="btn btn-sm" type="button" data-act="vf-goto-batch"
            data-id="${esc(run.batch_id)}">查看本批（在视频仓库）</button>
          <span class="hint">本批的任务进度、失败和待核对都统一在视频仓库查看</span>
        </div>` : ""}
      </div>
    </div>`;
}

function settingsMarkup(state) {
  const policy = state.policy || {};
  return `
    <div class="card">
      <div class="card-head"><div><h3>扫描设置</h3>
        <p>目录会递归找视频文件；「回溯天数」= 只扫最近 N 天产生（按文件修改时间）的成片，1 就是只看当天。</p>
      </div></div>
      <div class="card-body grid">
        <div class="field-row">
          ${field("每天触发时间", `<input type="text" data-vf-time value="${esc(policy.at_time || "23:00")}"
            placeholder="23:00" style="max-width:110px">`,
            "北京时间 24 小时制。到点后如果中台没在跑，下次启动会补跑一次。")}
          ${field("回溯天数", `<input type="number" min="1" max="14" data-vf-lookback
            value="${esc(String(lookbackDraft || policy.lookback_days || 1))}" style="max-width:100px">`,
            "1 = 只看当天；想补发前几天积压就调大（最多 14）。")}
        </div>
        ${field("扫描目录（一行一个）",
          `<textarea data-vf-dirs rows="5" spellcheck="false">${esc((dirsDraft || policy.dirs || []).join("\n"))}</textarea>`,
          "共享盘/本机绝对路径都行（\\\\服务器\\共享 或 D:\\目录），最多 20 个；改完点「保存设置」才生效。")}
        <small class="hint" data-vf-dirs-dirty hidden></small>
        <div class="toolbar">
          <button class="btn" type="button" data-act="vf-plan">预览（只扫不发）</button>
          <button class="btn btn-sm" type="button" data-act="vf-plan7"
            title="按最近 7 天扫一遍（会跟着把上面的回溯天数改成 7）">看最近 7 天</button>
          <button class="btn btn-sm" type="button" data-act="vf-catalog"
            title="从聚水潭商品资料 + 生意参谋商品表重读款号↔商品ID 和商品标题">刷新款号映射</button>
          <button class="btn" type="button" data-act="vf-save">保存设置</button>
          <button class="btn btn-primary" type="button" data-act="vf-run">立即跑一次</button>
          <button class="btn" type="button" data-act="vf-policy">${policy.auto ? "暂停自动" : "开启自动"}</button>
          <button class="btn btn-sm" type="button" data-act="vf-dry">
            ${policy.dry_run ? "改成真发" : "改成只填不发"}
          </button>
        </div>
        <small class="hint">预览只算不发，能看到每个视频认出的款号、匹配到的商品 ID、近 7 日 GMV 和跳过原因。
          预览里可以勾选要发的条目，「发布勾选」只发勾中的那几条。</small>
        ${catalogLine(state)}
      </div>
    </div>`;
}

function planMarkup(plan) {
  if (!plan) return "";
  return `
    <div class="card">
      <div class="card-head"><div>
        <h3>${plan.ran ? "本次执行结果" : "预览结果"}（${esc(plan.day)} · 回溯 ${fmt.n(plan.lookback_days)} 天）</h3>
        <p>扫到 ${fmt.n(plan.scanned)} 个视频 · 能发 ${fmt.n(plan.matched)} 条 · 跳过 ${fmt.n(plan.skipped)} 个
          ${plan.published ? `（其中已发布 ${fmt.n(plan.published)} 条）` : ""}
          ${plan.pending ? `（已排队等回执 ${fmt.n(plan.pending)} 条）` : ""}
          · 其中缺标题 ${fmt.n(plan.no_title)} 条（照发，用通用文案）
          ${plan.ran ? `· 已排队 ${fmt.n((plan.queued || []).length)} 条 · 失败 ${fmt.n((plan.failed || []).length)} 条` : ""}</p>
      </div></div>
      <div class="card-body">
        ${(plan.problems || []).map((line) => notice(esc(line), "warn")).join("")}
        ${plan.scanned === 0 && plan.newest ? notice(
          `这段时间里没有新视频（扫描本身正常，四个目录一共能扫到文件）。目录里最新的一条是 `
          + `${esc(plan.newest.mtime_text)} 的「${esc(plan.newest.name)}」`
          + `${plan.newest.days_back > plan.lookback_days
            ? `，把回溯天数调到 ${fmt.n(plan.newest.days_back)} 天以上才扫得到` : ""}。`
          + "素材是运营当天陆续丢进来的，白天点预览通常还没有当天的新片；23:00 自动跑批扫的就是当天。", "warn") : ""}
        ${(plan.failed || []).length ? notice(
          "没发出去的：" + (plan.failed || []).slice(0, 5).map(
            (row) => `${esc(String(row.path || "").split(/[\\/]/).pop())} → ${esc(row.reason)}`).join("；"),
          "warn") : ""}
        ${publishable(plan).length ? `<div class="toolbar">
          <button class="btn btn-sm" type="button" data-act="vf-pick-all">全选可发（${fmt.n(publishable(plan).length)}）</button>
          <button class="btn btn-sm" type="button" data-act="vf-pick-none">清空勾选</button>
          <button class="btn btn-primary btn-sm" type="button" data-act="vf-run-picked">发布勾选</button>
          ${blockedCopy(plan).length ? `<button class="btn btn-sm" type="button" data-act="vf-rewrite"
            title="被「文案和商品不符」拦下的那几条，按商品标题重写文案">按商品标题重写被拦文案（${fmt.n(blockedCopy(plan).length)}）</button>` : ""}
          <span class="hint" data-vf-picked>已勾选 ${fmt.n(pickedOf(plan).length)} 条</span>
        </div>` : ""}
        ${table([
          { label: "选", render: (row) => (row.action === "publish"
            ? `<input type="checkbox" data-vf-pick value="${esc(row.path)}"${(cached.picked || new Set()).has(row.path) ? " checked" : ""}>`
            : "") },
          { label: "时间", key: "mtime_text" },
          { label: "文件名", render: (row) => `<span class="truncate" title="${esc(row.path)}">${esc(row.name)}</span>` },
          { label: "款号", render: (row) => esc(row.style_code || "—") },
          { label: "商品 ID", render: (row) => esc(row.product_id || "—") },
          { label: "近 7 日 GMV", render: (row) => esc(row.gmv || "—"), align: "right" },
          { label: "结果", render: resultChip },
          { label: "原因", render: (row) => esc(row.reason || "") },
        ], plan.files, { empty: "这段时间里没有视频文件" })}
      </div>
    </div>`;
}

function publishable(plan) {
  return (plan?.files || []).filter((row) => row.action === "publish");
}

function pickedOf(plan) {
  const picked = cached?.picked || new Set();
  return publishable(plan).filter((row) => picked.has(row.path)).map((row) => row.path);
}

/** 被「文案和商品不符」拦下的条（「按商品标题重写被拦文案」按钮用）。 */
function blockedCopy(plan) {
  return (plan?.files || []).filter((row) => String(row.reason || "").includes("文案和商品不符"));
}

function recentMarkup(state) {
  // 2026-12-19 运营定了：视频飞轮只做「扫描 + 发布」的入口，发出去的每一条明细放视频仓库看
  // （视频仓库里本来就有 video_assets / video_targets / 光合状态回采）。这里只留一句指路 + 今日跑批。
  const counts = state.counts || {};
  return `
    <div class="card">
      <div class="card-head"><div><h3>发布明细去哪看</h3>
        <p>视频飞轮只负责扫目录和排队发光合；已经发出去的每一条（来源 = <strong>视频飞轮</strong>）、
          光合状态（已提交／已发布／失败）和回采都在「视频仓库」里看。</p>
      </div></div>
      <div class="card-body">
        <div class="toolbar">
          ${chip("plain", `已发光合 ${fmt.n(counts.queued || 0)} 条`)}
          ${chip("pass", `已发布 ${fmt.n(counts.published || 0)} 条`)}
          ${chip("fail", `失败 ${fmt.n(counts.failed || 0)} 条`)}
          ${chip("warn", `跳过 ${fmt.n(counts.skip || 0)} 条`)}
          <button class="btn btn-sm" type="button" data-act="vf-goto-videos">去视频仓库看</button>
        </div>
        <small class="hint">同一个文件只发一次（按文件路径记着），重跑不会重复发光合。</small>
      </div>
    </div>`;
}

export async function render(root, ctx) {
  const shop = ctx.state.shop;
  if (!shop || shop === "local") {
    root.innerHTML = notice("请先在左上角选择实际店铺，视频飞轮按店铺存设置与记录。");
    return;
  }
  const url = "/api/video-flywheel?shop=" + encodeURIComponent(shop);
  const status = await api.get(url);
  if (!root.isConnected || ctx.state.route !== "video-flywheel" || ctx.state.shop !== shop) return;
  cached = { status, plan: null, picked: new Set() };
  if (cached.status?.error) {
    root.innerHTML = notice(esc(cached.status.error), "warn");
    return;
  }
  lookbackDraft = Number(cached.status?.policy?.lookback_days || 1);
  dirsDraft = null;   // 每次进页面以服务端存的目录为准；改了才写草稿

  const savedDirs = () => (cached?.status?.policy?.dirs || []);
  const sameDirs = (left, right) => left.length === right.length
    && left.every((item, index) => item === right[index]);
  // 目录改了没保存就明说：以前这里没提示，改完点「预览」一重画又变回旧目录，看着像改不了
  const paintDirsDirty = () => {
    const box = root.querySelector("[data-vf-dirs-dirty]");
    if (!box) return;
    const draft = dirsDraft || savedDirs();
    const dirty = !sameDirs(draft, savedDirs());
    box.hidden = !dirty;
    box.textContent = dirty
      ? `目录已改（现在 ${fmt.n(draft.length)} 个，保存着的是 ${fmt.n(savedDirs().length)} 个），还没保存 —— 点「保存设置」才生效`
      : "";
  };
  const paint = () => {
    root.innerHTML = `
      <section class="grid" data-video-flywheel>
        ${statusMarkup(cached.status)}
        ${settingsMarkup(cached.status)}
        ${planMarkup(cached.plan)}
        ${recentMarkup(cached.status)}
      </section>`;
    paintDirsDirty();
  };
  paint();
  // Shift+点击区间多选（2026-12-22）：预览表里「发布勾选」用的勾选框
  shiftRange(root, "input[data-vf-pick]");

  const section = () => root.querySelector("[data-video-flywheel]");
  const parseDirs = (text) => String(text || "")
    .split("\n").map((line) => line.trim()).filter(Boolean);
  const readDirs = () => parseDirs(section().querySelector("[data-vf-dirs]")?.value || "");
  const readLookback = () => Number(
    lookbackDraft || section().querySelector("[data-vf-lookback]")?.value || 1);
  const refresh = async () => {
    cached.status = await api.get(url);
    paint();
  };
  const syncPicked = () => {
    if (!cached) return;
    const boxes = [...root.querySelectorAll("[data-vf-pick]")];
    cached.picked = new Set(boxes.filter((box) => box.checked).map((box) => box.value));
    const label = root.querySelector("[data-vf-picked]");
    if (label) label.textContent = `已勾选 ${fmt.n(cached.picked.size)} 条`;
  };

  // 点「发布勾选」→ 发布表里勾中的那几条；没有勾就先提示（以前这里会把按钮留在 disabled，
  // 再点就没反应了，所以统一交给 guard()：它一定会在 finally 里把按钮还原）。
  if (!root.dataset.vfChangeBound) {
    root.dataset.vfChangeBound = "1";
    root.addEventListener("change", (event) => {
      if (event.target.matches?.("[data-vf-pick]")) syncPicked();
      if (event.target.matches?.("[data-vf-lookback]")) {
        lookbackDraft = Number(event.target.value || 1);
      }
      if (event.target.matches?.("[data-vf-dirs]")) {
        // 目录敲完先记草稿（重画不会冲掉），再提示「还没保存」
        dirsDraft = parseDirs(event.target.value);
        paintDirsDirty();
      }
    });
    // 边打字边记草稿：不然「预览 / 刷新」那一下会把你正在敲的目录冲回旧值
    root.addEventListener("input", (event) => {
      if (!event.target.matches?.("[data-vf-dirs]")) return;
      dirsDraft = parseDirs(event.target.value);
      paintDirsDirty();
    });
  }
  guard(root, async (action, data) => {
    if (!String(action || "").startsWith("vf-") || !cached) return;
    try {
      if (action === "vf-refresh") {
        await refresh();
      } else if (action === "vf-save") {
        const wanted = readDirs();
        if (!wanted.length) {
          toast("至少要有一个视频目录", "warn");
          return;
        }
        const saved = await api.post("/api/video-flywheel/policy", {
          shop, dirs: wanted, lookback_days: readLookback(),
          at_time: section().querySelector("[data-vf-time]").value.trim() || "23:00",
        });
        // 以服务端存下的为准（它会去重、校验绝对路径）
        dirsDraft = null;
        lookbackDraft = Number(saved?.policy?.lookback_days || readLookback());
        toast(`视频飞轮设置已保存（扫描目录 ${fmt.n((saved?.policy?.dirs || wanted).length)} 个）`, "ok");
        await refresh();
      } else if (action === "vf-plan" || action === "vf-plan7") {
        // 「看最近 7 天」= 把回溯天数顺手改成 7 再预览（页面上那个输入框也跟着变）
        if (action === "vf-plan7") {
          const box = section().querySelector("[data-vf-lookback]");
          if (box) box.value = "7";
          lookbackDraft = 7;
        }
        cached.plan = await api.post("/api/video-flywheel/plan", {
          shop, lookback_days: readLookback(), dirs: readDirs(),
        });
        cached.picked = new Set();
        paint();
        if (cached.plan.scanned === 0) {
          const newest = cached.plan.newest || {};
          toast(`这 ${fmt.n(cached.plan.lookback_days)} 天里没有扫到视频`
            + (newest.name ? `（最新一条是 ${newest.mtime_text} 的「${newest.name}」，`
              + `回溯天数调到 ${fmt.n(newest.days_back)} 以上才扫得到）` : "")
            + "。点「看最近 7 天」可以直接按 7 天再扫一次。", "warn");
        } else {
          toast(`扫到 ${fmt.n(cached.plan.scanned)} 个视频，能发 ${fmt.n(cached.plan.matched)} 条`, "ok");
        }
      } else if (action === "vf-rewrite") {
        const paths = blockedCopy(cached.plan).map((row) => row.path);
        if (!paths.length) {
          toast("当前没有被文案拦下的条目", "warn");
          return;
        }
        const result = await api.post("/api/video-flywheel/rewrite", { shop, paths });
        const done = (result.rewritten || []).length;
        const skipped = (result.skipped || []).length;
        toast(`按商品标题重写了 ${fmt.n(done)} 条文案${skipped ? `，${fmt.n(skipped)} 条没改成（看日志）` : ""}；`
          + "重新点一次「预览 / 立即跑一次」再发", done ? "ok" : "warn");
        await refresh();
      } else if (action === "vf-goto-videos") {
        location.hash = "#videos";
      } else if (action === "vf-goto-batch") {
        const batchId = String(data?.id || cached.status?.run?.batch_id || cached.plan?.batch_id || "");
        if (batchId) sessionStorage.setItem("video-batch-focus", batchId);
        location.hash = "#videos";
      } else if (action === "vf-catalog") {
        const result = await api.post("/api/video-flywheel/catalog", { shop });
        const catalog = result.catalog || {};
        toast(`款号映射 ${fmt.n(catalog.codes || 0)} 个款号 / 新增 ${fmt.n(catalog.new_mappings || 0)} 条`
          + `${catalog.sycm_day ? ` · 生意参谋 ${catalog.sycm_day}` : ""}`, "ok");
        await refresh();
      } else if (action === "vf-pick-all") {
        for (const box of root.querySelectorAll("[data-vf-pick]")) box.checked = true;
        syncPicked();
      } else if (action === "vf-pick-none") {
        for (const box of root.querySelectorAll("[data-vf-pick]")) box.checked = false;
        syncPicked();
      } else if (action === "vf-run" || action === "vf-run-picked") {
        const picked = action === "vf-run-picked" ? pickedOf(cached.plan) : [];
        if (action === "vf-run-picked" && !picked.length) {
          toast("先在预览表里勾选要发的视频", "warn");
          return;
        }
        const dry = Boolean(cached.status?.policy?.dry_run);
        const scope = picked.length ? `勾选的 ${fmt.n(picked.length)} 条` : "能匹配到的全部";
        const accepted = await confirmAction(
          dry ? `把${scope}登记进视频仓库并排队（只填不发，不真提交）。`
              : `把${scope}登记进视频仓库，并真的发到光合（每条会排一个光合发布任务）。要继续吗？`,
          { okText: dry ? "只填不发" : "发光合" });
        if (!accepted || ctx.state.route !== "video-flywheel") return;
        // 用刚才**预览时那个时间窗口**去发：不然输入框被重画刷回 1 天，勾选的 49 条一条都扫不到
        const scopeWindow = {
          lookback_days: Number(cached.plan?.lookback_days || readLookback()),
          dirs: cached.plan?.dirs || readDirs(),
        };
        lookbackDraft = scopeWindow.lookback_days;
        toast(`正在登记并发光合（${scope}，逐条入队，可能要十几秒）…`, "");
        const result = await api.post("/api/video-flywheel/run", {
          shop, dry_run: dry, rescan: true, ...scopeWindow,
          ...(picked.length ? { paths: picked } : {}),
        });
        cached.plan = { ...result, ran: true };
        cached.picked = new Set();
        if (result.scanned === 0) {
          // 扫到 0 个时别只说「已排队 0 条」：说清楚是回溯天数窗口内没有新片，并给出下一步
          const newest = result.newest || {};
          toast(`这 ${fmt.n(result.lookback_days)} 天里没有扫到视频`
            + (newest.name ? `（目录里最新一条是 ${newest.mtime_text} 的「${newest.name}」`
              + `，把「回溯天数」调到 ${fmt.n(newest.days_back)} 以上才扫得到）` : "")
            + "。要看以前的成片，把回溯天数调大再点「预览」。", "warn");
        } else {
          toast(`已排队 ${fmt.n((result.queued || []).length)} 条，跳过 ${fmt.n(result.skipped)}，`
            + `失败 ${fmt.n((result.failed || []).length)}`, "ok");
        }
        await refresh();
      } else if (action === "vf-policy") {
        const auto = !cached.status?.policy?.auto;
        if (auto) {
          const accepted = await confirmAction(
            "开启后，中台每天到点自动扫这些文件夹，匹配到的视频会直接发到光合。", { okText: "开启自动" });
          if (!accepted || ctx.state.route !== "video-flywheel") return;
        }
        await api.post("/api/video-flywheel/policy", { shop, auto });
        await refresh();
      } else if (action === "vf-dry") {
        const dry_run = !cached.status?.policy?.dry_run;
        await api.post("/api/video-flywheel/policy", { shop, dry_run });
        toast(dry_run ? "已切到「只填不发」" : "已切到「真发光合」", "ok");
        await refresh();
      }
    } catch (error) {
      toast(error.message || "操作失败", "err");
    }
  });
}
