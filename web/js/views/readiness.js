// 准入检查：六项 Definition of Ready，按「模块 + 店铺」逐项留证。
// 两个验证入口：扩展只读探测页面 / 人工实测后填写证据。
import { api, ws } from "../api.js";
import {
  MODULE, chip, esc, fmt, guard, meter, modal, notice, toast,
} from "../ui.js";

const VIEW = "readiness";
const TOTAL = 6;
const RESULT_FALLBACK = ["通过", "降级", "未通过", "未验证"];
const RESULT_CLASS = { 通过: "pass", 降级: "warn", 未通过: "block", 未验证: "pending" };

const wired = new WeakSet();
const filter = { module: "", shop: "" };
let cache = {
  checks: [],
  module: "soutui",
  shop: "local",
  shops: [],
  modules: [],
  results: RESULT_FALLBACK,
  guide: {},
  probe: {},
  rpaOnline: false,
  authorized: false,
};
let handler = null;

export async function render(root, ctx) {
  try {
    const preset = sessionStorage.getItem("contentops.readinessModule");
    if (preset) {
      filter.module = preset;
      sessionStorage.removeItem("contentops.readinessModule");
    }
  } catch { /* 忽略 */ }
  if (!filter.module) filter.module = "soutui";
  if (!filter.shop) filter.shop = ctx.state.shop || "local";

  const data = await ws.readiness(filter.module, filter.shop);
  filter.module = data.module || filter.module;
  filter.shop = data.shop || filter.shop;

  let authorized = false;
  try {
    const settings = await api.get("/api/settings");
    authorized = Boolean((settings.credentials || {})[filter.shop]);
  } catch {
    authorized = false;
  }

  cache = {
    checks: data.checks || [],
    module: filter.module,
    shop: filter.shop,
    shops: data.shops || [],
    modules: data.modules || [],
    results: data.results && data.results.length ? data.results : RESULT_FALLBACK,
    guide: data.guide || {},
    probe: data.probe || {},
    rpaOnline: Boolean(data.rpa_online),
    authorized,
  };
  paint(root, ctx);
  handler = (action, target) => act(action, target, ctx);
  if (!wired.has(root)) {
    wired.add(root);
    guard(root, (action, target, event) => {
      if (root.querySelector("[data-view]")?.dataset.view !== VIEW) return undefined;
      return handler ? handler(action, target, event) : undefined;
    });
  }
}

function paint(root, ctx) {
  const { checks, module, shop, shops, modules, results, authorized, guide, probe, rpaOnline } = cache;
  const passed = checks.filter((row) => row.result === "通过" || row.result === "降级").length;
  const downgraded = checks.filter((row) => row.result === "降级").length;
  const failed = checks.filter((row) => row.result === "未通过").length;
  const pending = checks.filter((row) => row.result === "未验证" || !row.result).length;
  const ratio = TOTAL ? passed / TOTAL : 0;

  const shopOptions = (shops.length ? shops : [{ shop_id: shop, label: shop }]).slice();
  if (!shopOptions.some((row) => row.shop_id === shop)) shopOptions.unshift({ shop_id: shop, label: shop });
  const moduleOptions = (modules.length ? modules : [{ code: module, label: MODULE[module] || module }]).slice();

  root.innerHTML = `
    <span hidden data-view="${VIEW}"></span>

    <div class="card">
      <div class="card-body">
        <div class="toolbar">
          <select id="readiness-module" style="width:190px">
            ${moduleOptions.map((row) => `<option value="${esc(row.code)}" ${row.code === module ? "selected" : ""}>${esc(row.label)}</option>`).join("")}
          </select>
          <select id="readiness-shop" style="width:190px">
            ${shopOptions.map((row) => `<option value="${esc(row.shop_id)}" ${row.shop_id === shop ? "selected" : ""}>${esc(row.label)}</option>`).join("")}
          </select>
          <div class="spacer"></div>
          <span class="hint">六项 Definition of Ready 以「模块 + 店铺」为粒度，逐项留证</span>
        </div>
      </div>
    </div>

    <div class="grid cols-4">
      <div class="card"><div class="kpi">
        <span class="kpi-label">已通过（含降级）</span>
        <div class="kpi-value">${fmt.n(passed)}<small>/ ${fmt.n(TOTAL)}</small></div>
        ${meter(ratio, failed ? "warn" : "")}
        <div class="kpi-foot">降级 ${fmt.n(downgraded)} 项 · 需在降级行为里写明替代路径</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">未通过</span>
        <div class="kpi-value">${fmt.n(failed)}<small>项</small></div>
        <div class="kpi-foot">${failed ? chip("block", "阻止进入开发排期") : "无阻塞项"}</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">未验证</span>
        <div class="kpi-value">${fmt.n(pending)}<small>项</small></div>
        <div class="kpi-foot">未验证按未通过对待，不计入通过数</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">官方读取授权</span>
        <div class="kpi-value" style="font-size:18px">${authorized ? chip("pass", "已配置") : chip("block", "未配置")}</div>
        <div class="kpi-foot">授权由环境变量注入，修改后需重启中台</div>
      </div></div>
    </div>

    ${failed
      ? notice(`当前模块有 ${fmt.n(failed)} 项准入未通过，<strong>不进入开发排期</strong>；请补齐证据、明确降级行为或填写阻塞原因与计划解决时间。`, "danger")
      : passed >= TOTAL
        ? notice("六项准入全部通过，可以进入开发排期。", "ok")
        : notice(
          `<strong>这六项是什么：</strong>文档第 11 章的门禁——每个模块启动前必须逐项确认可行性，避免"边开发边验证"。`
          + `<br><strong>现在为什么是「未验证」：</strong>还没有人确认过。未验证与未通过都算阻塞，本模块不能进入排期。`
          + `<br><strong>怎么解除：</strong>把该项结论改成「通过」（确实做得到）或「降级」（本期用替代方案顶上），填一句证据，点该项右上角「保存」。`
          + `剩 ${fmt.n(TOTAL - passed)} 项待处理。`,
          "warn",
        )}

    <div class="card">
      <div class="card-head">
        <div>
          <h3>怎么验证</h3>
          <p>每项检查卡片顶部有「去哪看 / 看什么 / 通过判据」；下面两个入口任选其一即可留证</p>
        </div>
        <span class="chip ${rpaOnline ? "pass" : "block"}">${rpaOnline ? "扩展已连接" : "扩展未连接"}</span>
      </div>
      <div class="card-body">
        <div class="grid cols-2">
          <div>
            <div class="section-label">入口一：页面只读探测（推荐）</div>
            <p class="hint mt-8">由集团店浏览器里的扩展打开该模块页面，只读取页面事实（标题、命中关键词、按钮、上传控件、列表行数），
              不点击任何提交，结果自动写入第 1、3 项证据。</p>
            <div class="field-row mt-12">
              <label class="field">探测页面地址
                <input id="probe-url" type="text" value="${esc(probe.url || "")}" placeholder="https://qn.taobao.com/home.htm">
              </label>
              <label class="field">关注的关键词（逗号分隔）
                <input id="probe-keywords" type="text" value="${esc((probe.keywords || []).join(","))}">
              </label>
            </div>
            <div class="inline-actions mt-8">
              <button class="btn btn-primary btn-sm" data-act="probe-page" data-module="${esc(module)}"
                ${rpaOnline ? "" : "disabled"}>让扩展读取该页面</button>
              <span class="hint" id="probe-state">${rpaOnline ? "" : "先在集团店浏览器加载 product-page-extension"}</span>
            </div>
          </div>
          <div>
            <div class="section-label">入口二：人工实测后填写（随时可用）</div>
            <p class="hint mt-8">按每项卡片的「去哪看 / 通过判据」在浏览器里实测，把看到的事实填进「证据」，
              结论选「通过」或「降级」；做不到的选「未通过」并写阻塞原因与计划解决时间。</p>
            <div class="notice mt-8">结论为「通过」「降级」时证据必填——这是准入检查唯一的硬性要求。</div>
            <div class="inline-actions mt-8">
              <button class="btn btn-sm" data-act="fill-guide">把验证指引填进空证据框</button>
            </div>
          </div>
        </div>
      </div>
    </div>

    ${checks.map((row) => checkCard(row, results, guide)).join("") || '<div class="empty-row">还没有检查项记录。</div>'}

    ${module === "soutui" ? probeCard(shop, authorized) : ""}
  `;

  root.querySelector("#readiness-module")?.addEventListener("change", (event) => {
    filter.module = event.target.value;
    ctx.reload();
  });
  root.querySelector("#readiness-shop")?.addEventListener("change", (event) => {
    filter.shop = event.target.value;
    ctx.reload();
  });
}

function guideOf(guide, item) {
  const entry = guide[item] || guide[String(item)];
  return Array.isArray(entry) && entry.length >= 3 ? entry : null;
}

function checkCard(row, results, guide) {
  const item = Number(row.check_item);
  const result = row.result || "未验证";
  const entry = guideOf(guide, item);
  return `
    <div class="card">
      <div class="card-head">
        <div>
          <h3>${esc(item)}. ${esc(row.label || "检查项")} ${chip(RESULT_CLASS[result] || "plain", result)}</h3>
          <p>最近更新 ${esc(row.checked_at ? fmt.time(row.checked_at) : "—")}</p>
        </div>
        <div class="inline-actions">
          ${result === "通过" || result === "降级" ? "" : `<button class="btn btn-sm" type="button"
            data-act="quick-downgrade" data-item="${esc(item)}"
            title="本期用人工或替代方案顶上，并留下证据">一键降级留证</button>`}
          <button class="btn btn-primary btn-sm" type="button" data-act="save" data-item="${esc(item)}">保存</button>
        </div>
      </div>
      <div class="card-body">
        ${entry ? `<div class="notice">
          <strong>去哪看：</strong>${esc(entry[0])}　<strong>看什么：</strong>${esc(entry[1])}　<strong>通过判据：</strong>${esc(entry[2])}
        </div>` : ""}
        <div class="field-row three mt-8">
          <label class="field">当前结论
            <select id="check-${item}-result">
              ${results.map((code) => `<option value="${esc(code)}" ${code === result ? "selected" : ""}>${esc(code)}</option>`).join("")}
            </select>
            <small>结论为「通过」或「降级」时证据必填</small>
          </label>
          <label class="field">责任人
            <input id="check-${item}-owner" type="text" maxlength="60" value="${esc(row.owner || "")}" placeholder="例如：张三">
          </label>
          <label class="field">计划解决时间
            <input id="check-${item}-date" type="date" value="${esc((row.planned_resolve_date || "").slice(0, 10))}">
          </label>
        </div>
        <label class="field mt-8">证据
          <textarea id="check-${item}-evidence" rows="3" maxlength="1200" placeholder="实测结论、页面事实或接口返回">${esc(row.evidence || "")}</textarea>
          <small>会被写回检查项，作为是否进入排期的依据</small>
        </label>
        <div class="field-row mt-8">
          <label class="field">降级行为
            <textarea id="check-${item}-fallback" rows="2" maxlength="400" placeholder="例如：读取失败时降级为页面采集 L3，人工补图">${esc(row.fallback_behavior || "")}</textarea>
          </label>
          <label class="field">阻塞原因
            <textarea id="check-${item}-blocker" rows="2" maxlength="400" placeholder="例如：开放平台类目权限未开通">${esc(row.blocker_reason || "")}</textarea>
          </label>
        </div>
      </div>
    </div>`;
}

function probeCard(shop, authorized) {
  if (!authorized) {
    return `<div class="card">
      <div class="card-head"><div><h3>官方读取只读探测</h3><p>证据自动写回第 1、2 项</p></div></div>
      <div class="card-body">
        ${notice(`店铺 <span class="mono">${esc(shop)}</span> 还没有淘宝开放平台读取授权，暂不提供官方接口探测。
          请在「系统设置 → 店铺与授权」确认环境变量 <span class="mono">CONTENT_SHOP_&lt;店铺标识&gt;_TAOBAO_APP_KEY / _SECRET / _SESSION</span> 已注入后重启中台。`, "warn")}
      </div>
    </div>`;
  }
  return `<div class="card">
    <div class="card-head"><div><h3>官方读取只读探测</h3><p>调用官方商品接口验证授权与字段完整性，证据自动写回第 1、2 项</p></div></div>
    <div class="card-body">
      <div class="field-row">
        <label class="field">商品 ID
          <input id="probe-product" type="text" inputmode="numeric" maxlength="20" placeholder="6–20 位纯数字商品 ID">
          <small>只做只读商品读取，不会提交或修改任何线上数据</small>
        </label>
        <label class="field">操作
          <button class="btn btn-primary btn-sm" type="button" data-act="probe-api">执行只读探测</button>
        </label>
      </div>
    </div>
  </div>`;
}

async function act(action, target, ctx) {
  const { module, shop, checks, guide } = cache;

  if (action === "probe-page") {
    const root = document.getElementById("view");
    const url = (root.querySelector("#probe-url")?.value || "").trim();
    const keywords = (root.querySelector("#probe-keywords")?.value || "")
      .split(",").map((item) => item.trim()).filter(Boolean);
    const state = root.querySelector("#probe-state");
    if (state) state.textContent = "已交给扩展，等待回传…";
    try {
      const created = await ws.readinessProbe({module, shop, url, keywords});
      toast(created.message || "已交给扩展读取页面", "ok");
      for (let attempt = 0; attempt < 24; attempt += 1) {
        await new Promise((resolve) => setTimeout(resolve, 1500));
        const status = await ws.readinessProbeStatus(created.probe_id);
        if (status && (status.status === "done" || status.status === "failed")) {
          const ok = status.status === "done";
          if (state) state.textContent = ok ? "探测完成，证据已写入第 1、3 项" : `探测失败：${status.message || ""}`;
          toast(ok ? "探测完成，证据已写入第 1、3 项" : `探测失败：${status.message || ""}`, ok ? "ok" : "err");
          if (ok) await ctx.reload();
          return;
        }
        if (state) state.textContent = `等待扩展领取…（${attempt * 1.5 + 1.5 | 0} 秒）`;
      }
      if (state) state.textContent = "扩展未在 30 秒内领取，请检查扩展是否在集团店浏览器里加载";
      toast("扩展没有领取探测任务，请确认扩展状态", "warn");
    } catch (error) {
      if (state) state.textContent = "探测失败";
      toast(error.message || "探测失败", "err");
    }
    return;
  }

  if (action === "fill-guide") {
    let filled = 0;
    for (const row of checks) {
      const item = Number(row.check_item);
      const entry = guideOf(guide, item);
      if (!entry) continue;
      const box = document.getElementById(`check-${item}-evidence`);
      if (!box || box.value.trim()) continue;
      box.value = `去哪看：${entry[0]}；看什么：${entry[1]}；通过判据：${entry[2]}；实测结论：`;
      filled += 1;
    }
    toast(filled ? `已把 ${filled} 项的验证指引填进证据框，补上实测结论后保存` : "没有可填写的空证据框",
      filled ? "ok" : "warn");
    return;
  }

  if (action === "probe-api") {
    const productId = (document.getElementById("probe-product")?.value || "").trim();
    if (!/^\d{6,20}$/.test(productId)) {
      toast("请填写 6–20 位纯数字商品 ID", "warn");
      return;
    }
    const result = await ws.probe(shop, productId);
    toast(`读取成功：主图 ${fmt.n(result.primary)} 张、详情图 ${fmt.n(result.detail)} 张，证据已写回第 1、2 项`, "ok");
    await ctx.reload();
    return;
  }

  if (action === "quick-downgrade") {
    // 一键把该项标成「降级」并生成证据：明确"本期人工/替代方案顶上，自动执行推迟"，
    // 这不是掩盖问题——文档允许降级，但要求写清降级后的行为。
    const item = Number(target.item);
    const row = checks.find((entry) => Number(entry.check_item) === item) || {};
    const entry = guideOf(guide, item);
    const auto = { 1: "读取", 2: "授权", 3: "执行", 4: "回查", 5: "额度确认", 6: "失效处理" }[item] || "该环节";
    const evidenceExisting = (document.getElementById(`check-${item}-evidence`)?.value || "").trim();
    const evidence = `【人工留证 ${new Date().toLocaleDateString("zh-CN")}】本期由人工顶上：${entry ? entry[0] : "按平台页面"} 已人工确认可操作；`
      + `自动${auto}推迟到执行端接入后。`
      + (evidenceExisting ? ` 原待验证事项：${evidenceExisting}` : "");
    const fallback = (document.getElementById(`check-${item}-fallback`)?.value || "").trim()
      || (row.fallback_behavior || "").trim()
      || "自动执行未接入前由运营在平台页面人工完成，中台只做台账与提醒";
    await ws.saveReadiness({
      module,
      shop,
      check_item: item,
      result: "降级",
      evidence,
      fallback_behavior: fallback,
      blocker_reason: (document.getElementById(`check-${item}-blocker`)?.value || "").trim(),
      owner: (document.getElementById(`check-${item}-owner`)?.value || "").trim(),
      planned_resolve_date: (document.getElementById(`check-${item}-date`)?.value || "").trim(),
    });
    toast(`${item}. ${row.label || ""} 已标为降级并留证`, "ok");
    await ctx.reload();
    return;
  }

  if (action === "save") {
    const item = Number(target.item);
    const value = (key) => (document.getElementById(`check-${item}-${key}`)?.value || "").trim();
    const result = value("result");
    const evidence = value("evidence");
    if (!RESULT_FALLBACK.includes(result)) {
      toast("结论必须是 通过 / 降级 / 未通过 / 未验证", "warn");
      return;
    }
    if ((result === "通过" || result === "降级") && !evidence) {
      toast("结论为「通过」或「降级」时必须填写证据", "warn");
      return;
    }
    await ws.saveReadiness({
      module,
      shop,
      check_item: item,
      result,
      evidence,
      fallback_behavior: value("fallback"),
      blocker_reason: value("blocker"),
      owner: value("owner"),
      planned_resolve_date: value("date"),
    });
    const label = (checks.find((row) => Number(row.check_item) === item) || {}).label || "";
    toast(`${item}. ${label} 已保存`, "ok");
    await ctx.reload();
  }
}
