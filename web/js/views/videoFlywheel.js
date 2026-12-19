// 视频飞轮（一级菜单）：每天到点扫视频目录 → 款号匹配商品 ID（一对多取近 7 日 GMV 最高）→ 自动发光合。
import { api } from "../api.js";
import { chip, confirmAction, esc, field, fmt, notice, table, toast } from "../ui.js";

let cached = null;   // { status, plan }

const RESULT_CHIP = {
  queued: ["pass", "已发光合"], checked: ["plain", "只填不发"], publish: ["pass", "待发"],
  failed: ["fail", "失败"], skip: ["warn", "跳过"],
};

function resultChip(row) {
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
          ${chip(state.ran_today ? "pass" : "plain",
            state.ran_today ? `今天已跑（${esc(state.day)}）` : `今天还没跑（${esc(state.day)}）`)}
          ${chip(state.latest_gmv_day ? "plain" : "warn", `GMV 最新到 ${esc(state.latest_gmv_day || "无")}`)}
          ${chip("plain", `已发 ${fmt.n(state.counts?.queued || 0)} · 失败 ${fmt.n(state.counts?.failed || 0)} · 跳过 ${fmt.n(state.counts?.skip || 0)}`)}
        </div>
        ${run ? `<small class="hint">今天这次（${esc((run.ran_at || "").slice(11, 16))}）：扫描 ${fmt.n(run.scanned)} 个
          ／匹配 ${fmt.n(run.matched)} 个／已发 ${fmt.n(run.queued)} 条／跳过 ${fmt.n(run.skipped)} 个 ·
          ${esc(run.detail || "")}</small>` : ""}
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
            value="${esc(String(policy.lookback_days || 1))}" style="max-width:100px">`,
            "1 = 只看当天；想补发前几天积压就调大（最多 14）。")}
        </div>
        ${field("扫描目录（一行一个）",
          `<textarea data-vf-dirs rows="5" spellcheck="false">${esc((policy.dirs || []).join("\n"))}</textarea>`,
          "共享盘/本机绝对路径都行。")}
        <div class="toolbar">
          <button class="btn" type="button" data-act="vf-plan">预览（只扫不发）</button>
          <button class="btn btn-sm" type="button" data-act="vf-plan7"
            title="按最近 7 天扫一遍（会跟着把上面的回溯天数改成 7）">看最近 7 天</button>
          <button class="btn" type="button" data-act="vf-save">保存设置</button>
          <button class="btn btn-primary" type="button" data-act="vf-run">立即跑一次</button>
          <button class="btn" type="button" data-act="vf-policy">${policy.auto ? "暂停自动" : "开启自动"}</button>
          <button class="btn btn-sm" type="button" data-act="vf-dry">
            ${policy.dry_run ? "改成真发" : "改成只填不发"}
          </button>
        </div>
        <small class="hint">预览只算不发，能看到每个视频认出的款号、匹配到的商品 ID、近 7 日 GMV 和跳过原因。
          「立即跑一次」会真的登记进视频仓库并排队发光合（除非开了「只填不发」）。</small>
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
        ${table([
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

function recentMarkup(state) {
  const rows = (state.recent || []).map((row) => ({
    ...row, name: String(row.path || "").split(/[\\/]/).pop(),
    at: String(row.updated_at || "").slice(5, 16).replace("T", " "),
  }));
  return `
    <div class="card">
      <div class="card-head"><div><h3>最近处理过的视频</h3>
        <p>同一个文件只发一次（按文件路径记着），所以重跑不会重复发光合。</p>
      </div></div>
      <div class="card-body">
        ${table([
          { label: "处理时间", key: "at" },
          { label: "文件名", render: (row) => `<span class="truncate" title="${esc(row.path)}">${esc(row.name)}</span>` },
          { label: "款号", render: (row) => esc(row.style_code || "—") },
          { label: "商品 ID", render: (row) => esc(row.product_id || "—") },
          { label: "近 7 日 GMV", render: (row) => esc(row.gmv || "—"), align: "right" },
          { label: "结果", render: resultChip },
          { label: "原因", render: (row) => esc(row.reason || "") },
        ], rows, { empty: "还没有处理过任何视频" })}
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
  cached = { status: await api.get(url), plan: null };
  if (ctx.state.route !== "video-flywheel" || ctx.state.shop !== shop) return;
  if (cached.status?.error) {
    root.innerHTML = notice(esc(cached.status.error), "warn");
    return;
  }

  const paint = () => {
    root.innerHTML = `
      <section class="grid" data-video-flywheel>
        ${statusMarkup(cached.status)}
        ${settingsMarkup(cached.status)}
        ${planMarkup(cached.plan)}
        ${recentMarkup(cached.status)}
      </section>`;
  };
  paint();

  const section = () => root.querySelector("[data-video-flywheel]");
  const readDirs = () => (section().querySelector("[data-vf-dirs]")?.value || "")
    .split("\n").map((line) => line.trim()).filter(Boolean);
  const readLookback = () => Number(section().querySelector("[data-vf-lookback]")?.value || 1);
  const refresh = async () => {
    cached.status = await api.get(url);
    paint();
  };

  // 事件绑在最外层（重画不会丢监听）：用 root 委托，切换菜单后 root 会被换掉
  if (!root.dataset.vfBound) {
    root.dataset.vfBound = "1";
    root.addEventListener("click", async (event) => {
      const control = event.target.closest("[data-act]");
      if (!control || control.disabled || !cached) return;
      const action = control.dataset.act;
      if (!String(action || "").startsWith("vf-")) return;
      control.disabled = true;
      try {
        if (action === "vf-refresh") {
          await refresh();
        } else if (action === "vf-save") {
          await api.post("/api/video-flywheel/policy", {
            shop, dirs: readDirs(), lookback_days: readLookback(),
            at_time: section().querySelector("[data-vf-time]").value.trim() || "23:00",
          });
          toast("视频飞轮设置已保存", "ok");
          await refresh();
        } else if (action === "vf-plan" || action === "vf-plan7") {
          // 「看最近 7 天」= 把回溯天数顺手改成 7 再预览（页面上那个输入框也跟着变）
          if (action === "vf-plan7") {
            const box = section().querySelector("[data-vf-lookback]");
            if (box) box.value = "7";
          }
          cached.plan = await api.post("/api/video-flywheel/plan", {
            shop, lookback_days: readLookback(), dirs: readDirs(),
          });
          paint();
          toast(`扫到 ${fmt.n(cached.plan.scanned)} 个视频，能发 ${fmt.n(cached.plan.matched)} 条`, "ok");
        } else if (action === "vf-run") {
          const dry = Boolean(cached.status?.policy?.dry_run);
          const accepted = await confirmAction(
            dry ? "现在扫一遍：匹配到的视频会登记进视频仓库并排队（只填不发，不真提交）。"
                : "现在扫一遍：匹配到的视频会登记进视频仓库并**真发到光合**。要继续吗？",
            { okText: dry ? "只填不发" : "发光合" });
          if (!accepted || ctx.state.route !== "video-flywheel") return;
          const result = await api.post("/api/video-flywheel/run", {
            shop, dry_run: dry, lookback_days: readLookback(), dirs: readDirs(), rescan: true,
          });
          cached.plan = { ...result, ran: true };
          toast(`已排队 ${fmt.n((result.queued || []).length)} 条，跳过 ${fmt.n(result.skipped)}，`
            + `失败 ${fmt.n((result.failed || []).length)}`, "ok");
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
}
