// 图文飞轮（原「业务飞轮」）：滚动 GMV + 搜推空位 → 建买家秀批（生图中心）→ 逐篇提交搜推。
// 内部标识一律叫 flywheel（接口 /api/flywheel*、表 flywheel_*、路由 code text-flywheel），
// 只有显示名是「图文飞轮」。
import { api } from "../api.js";
import { chip, confirmAction, esc, field, fmt, notice, shiftRange, table, toast } from "../ui.js";

const drafts = new Map();
const phases = {
  queued: ["plain", "待开批"], running: ["warn", "处理中"], done: ["pass", "已完成"],
  attention: ["fail", "需核对"], skipped: ["plain", "无可排商品"],
};

function phaseChip(phase) {
  const [kind, label] = phases[phase] || ["plain", "待核对"];
  return chip(kind, label);
}

// 文件原样以 base64 交给中台：CSV 和 .xlsx 都由后端按内容判断，前端不再猜编码
// （之前在这里用 TextDecoder 解 Excel，二进制解不出来就抛出英文的 decode 报错）
// 另外 File 只是「文件引用」，选完之后文件被改名/移动/覆盖，arrayBuffer() 会抛
// NotReadableError（浏览器自带中文：请求的文件无法读取…），这里全换成能照着做的中文提示。
const UNREADABLE = "读不到这个文件了：多半是选完之后文件被改名、移动或重新导出覆盖过。请在 Excel 里关掉它，然后点文件框重新选一次。";

async function filePayload(file) {
  if (!file) return null;
  if (file.size >= 3 * 1024 * 1024) {
    throw new Error("单个文件需小于 3 MB，请只保留商品 ID 和匹配所需列");
  }
  if (!file.size) throw new Error("选的文件是空的（0 字节）：请确认导出成功后重新选一次");
  let bytes = null;
  for (let attempt = 0; attempt < 2 && !bytes; attempt += 1) {
    try {
      bytes = new Uint8Array(await file.arrayBuffer());
    } catch (error) {
      // 文件刚被 Excel 写完/正在被占用时，第一次读可能失败；隔一下再试一次
      if (attempt) throw new Error(UNREADABLE);
      await new Promise((resolve) => setTimeout(resolve, 200));
    }
  }
  if (!bytes.length) throw new Error("选的文件是空的");
  let binary = "";
  for (let index = 0; index < bytes.length; index += 0x8000) {
    binary += String.fromCharCode.apply(null, bytes.subarray(index, index + 0x8000));
  }
  return { name: file.name, base64: btoa(binary) };
}

function fileField(label, name, draft, hint) {
  const picked = draft.files?.[name];
  const size = picked ? `${fmt.n(Math.max(1, Math.round(picked.size / 1024)))} KB` : "";
  // 分类兜底文件也收 .xlsx（2026-12-22：素材中心导出的经营数据表两种格式都有）
  const accept = name === "categories"
    ? ".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    : ".csv,.xlsx,.xls,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
  return field(label, `
    <small data-fw-source="${name}"></small>
    <input type="file" accept="${accept}" data-fw-file="${name}">
    <small data-fw-name="${name}">${esc(picked ? `已选 ${picked.name}（${size}）` : "")}</small>`, hint);
}

// 候选 0 时把原因写清楚（2026-12-22：运营截图只看到「没有符合条件的商品」，不知道该动哪里）
function skips(preview, eligible, full, missingSlots) {
  const win = preview.window || {};
  const matchedGmv = Number(win.matched_gmv) || 0;
  if (!matchedGmv) {
    return "商品池里的商品在所选 GMV 范围里都没有数据：换一个统计截止日/统计范围，或检查 GMV 文件";
  }
  if (!eligible) {
    return `商品池里有 GMV 的 ${fmt.n(matchedGmv)} 个商品，没有一个超过门槛 ${fmt.money(win.min_gmv)}：`
      + "把设置页「图文飞轮 GMV 门槛」调低，或把统计范围改成近 7 天累计";
  }
  if (missingSlots && missingSlots >= eligible) {
    return `超门槛的 ${fmt.n(eligible)} 个商品都没有坑位数据。请换一份含「商品素材坑位」或「空余坑位」的表再预览。`;
  }
  if (full) {
    // 坑位被「今天已经排过的批次」占掉也是这个现象，要把话说明白
    const done = Number(preview.already_scheduled_count) || 0;
    return `超门槛的 ${fmt.n(eligible)} 个商品里，${fmt.n(full)} 个搜推坑位已满（空余 0），所以排不出期：`
      + (done ? `其中 ${fmt.n(done)} 个今天已经排过或已提交（下面有清单），明天再来或把 GMV 门槛调低换一批商品`
        : "等坑位空出来再排，或把 GMV 门槛调低换一批商品");
  }
  return "没有符合条件的商品";
}

function previewMarkup(preview, selected) {
  const { products, total, matched, missing_slots: missingSlots, window: win } = preview;
  const eligible = preview.eligible ?? null;
  const full = preview.full_slots || 0;
  const deferred = preview.deferred_products || 0;
  const rolling = win.days > 1;
  const period = rolling ? `${win.start} 至 ${win.end}` : win.end;
  const coverage = rolling ? ` · 已有 ${fmt.n(win.covered_days)}/${fmt.n(win.days)} 天 GMV 数据${win.covered_days < win.days ? "，按已入库日期累计" : ""}` : "";
  // 2026-12-23 运营口径（方案 A）：高价值 ∪ 重点待新增 去重后先排，全量里剩下的排后面
  const groups = preview.priority_groups || null;
  const groupLine = groups
    ? `<p>优先级：<strong>${esc(groups.first.label)} ${fmt.n(groups.first.products)} 个 / ${fmt.n(groups.first.count)} 套</strong>`
      + ` → ${esc(groups.second.label)} ${fmt.n(groups.second.products)} 个 / ${fmt.n(groups.second.count)} 套</p>`
    : "";
  // 2026-12-24 用户问「自动任务排过的商品 ID，人工预览会不会有提示」：现在会，下面是摊开的清单
  const done = preview.already_scheduled || [];
  const doneCount = preview.already_scheduled_count ?? done.length;
  const doneSets = done.reduce((sum, row) => sum + (row.planned || 0), 0);
  const donePublished = done.reduce((sum, row) => sum + (row.published || 0), 0);
  const doneBlock = doneCount ? `<details class="steps" data-fw-already>
      <summary>今天已经排过 / 已提交过的商品 <strong>${fmt.n(doneCount)} 个</strong>
        （已排 ${fmt.n(doneSets)} 套、已提交 ${fmt.n(donePublished)} 篇）—— 本次预览已自动避开</summary>
      ${table([
        { label: "商品 ID", key: "product_id" },
        { label: "第几批", render: (row) => esc((row.batches || []).map((seq) => `第 ${seq} 批`).join("、") || "—") },
        { label: "批次状态", render: (row) => phaseChip(row.phase) },
        { label: "已排套数", key: "planned", align: "right" },
        { label: "已提交篇数", key: "published", align: "right" },
      ], done)}
    </details>` : "";
  return `
    <div class="card">
      <div class="card-head"><div><h3>排期预览</h3>
        <p><strong>${fmt.n(products.length)} 个候选商品 · ${fmt.n(total)} 套</strong></p>
        <p>${esc(period)} ${rolling ? "累计" : "单日"} GMV 超过 ${fmt.money(win.min_gmv)}${coverage}</p>
        ${groupLine}
        <p>商品池 ${fmt.n(win.pool || win.tagged_products || 0)} 个 · 匹配到 GMV ${fmt.n(win.matched_gmv || 0)} 个 · 查到坑位 ${fmt.n(matched)} 个${missingSlots ? ` · 缺坑位数据 ${fmt.n(missingSlots)} 个` : ""}${full ? ` · 坑位已满 ${fmt.n(full)} 个` : ""}${deferred ? ` · 超单批上限待后续 ${fmt.n(deferred)} 个` : ""}</p>
        ${products.length ? "" : `<p class="hint">${esc(skips(preview, eligible, full, missingSlots))}</p>`}
      </div></div>
      ${doneBlock}
      ${products.length ? `<div class="card-body toolbar">
        <label class="check-field"><input type="checkbox" data-fw-pick-all> 全选候选商品</label>
        <span class="hint" data-fw-selection aria-live="polite"></span>
        <span class="spacer"></span>
        <button class="btn" type="button" data-act="fw-start" disabled>启动今天的排期</button>
      </div>` : ""}
      ${table([
        { label: "勾选", render: (row) => `<input type="checkbox" data-fw-pick="${esc(row.product_id)}" aria-label="勾选商品 ${esc(row.product_id)}"${selected.has(row.product_id) ? " checked" : ""}>` },
        { label: "优先级", render: (row) => (row.priority === 1 ? esc("① 高价值/重点") : esc("② 全量")) },
        { label: "商品 ID", key: "product_id" },
        { label: "素材中心标签", render: (row) => esc((row.tags || []).join("、") || "—") },
        { label: rolling ? "近 7 天 GMV" : "单日 GMV", align: "right", render: (row) => fmt.money(row.gmv) },
        { label: "快照空位", key: "available", align: "right" },
        { label: "已预留", key: "reserved", align: "right" },
        { label: "计划套数", key: "count", align: "right" },
      ], products, { empty: "没有符合条件的商品" })}
    </div>`;
}

function paintStatus(section, status) {
  section.querySelector("[data-fw-status]").innerHTML = `
    <div class="card">
      <div class="card-head">
        <div><h3>执行记录</h3><p>中国业务日 ${esc(status.day)}</p></div>
        <span class="spacer"></span>
        <button class="btn btn-sm" type="button" data-act="fw-refresh">刷新状态</button>
      </div>
      ${table([
        { label: "业务日期", key: "day" },
        // 2026-12-23：同一天可以排多批，得能一眼分清是第几批
        { label: "批次", render: (row) => `第 ${row.seq || 1} 批` },
        { label: "生图批次", key: "run_id" },
        { label: "状态", render: (row) => phaseChip(row.phase) },
        { label: "计划套数", key: "planned", align: "right" },
        { label: "搜推提交成功", key: "published", align: "right" },
        { label: "详情", key: "detail" },
      ], status.runs, { empty: "暂无执行记录" })}
    </div>`;
  const auto = status.policy?.auto;
  // 2026-12-24 用户要求：自动排期的时刻让运营自己定（原来写死北京 19 点）
  const autoHour = Number.isInteger(status.policy?.hour) ? status.policy.hour : 19;
  const hourOptions = Array.from({length: 24}, (_, hour) =>
    `<option value="${hour}"${hour === autoHour ? " selected" : ""}>${String(hour).padStart(2, "0")}:00</option>`)
    .join("");
  section.querySelector("[data-fw-policy]").innerHTML = `
    <div class="toolbar">
      ${chip(auto ? "pass" : "plain", auto ? `自动排期已开启 · 每天 ${String(autoHour).padStart(2, "0")}:00` : "自动排期已关闭")}
      <button class="btn btn-sm" type="button" data-act="fw-policy">
        ${auto ? "暂停自动排期" : "开启自动排期"}
      </button>
      <label class="check-field">
        <span class="check-text">每天
          <select data-fw-auto-hour aria-label="自动排期时刻（北京时间）">${hourOptions}</select>
          （北京时间）跑自动排期
        </span>
      </label>
      <small class="hint">到点后自动导出素材中心 → 排当天这一批（最多 200 个商品）；当天已排过就不会再排。</small>
    </div>
    ${status.source?.error ? notice(esc(status.source.error), "warn") : ""}`;
}

export async function render(root, ctx) {
  const shop = ctx.state.shop;
  if (!shop || shop === "local") {
    root.innerHTML = notice("请先选择实际店铺，再上传该店铺的商品 GMV。");
    return;
  }

  const url = "/api/flywheel?shop=" + encodeURIComponent(shop);
  let status = await api.get(url);
  if (!root.isConnected || ctx.state.route !== "text-flywheel" || ctx.state.shop !== shop) return;
  if (!drafts.has(shop)) drafts.set(shop, { day: status.day, files: {} });
  const draft = drafts.get(shop);
  // 业务日只能是今天：素材中心接口不给历史分类，启动排期也只认当天（flywheel.queue_day）
  draft.day = status.day;
  const yesterday = new Date(Date.parse(status.day) - 86400000).toISOString().slice(0, 10);
  draft.gmvDay ||= status.latest_gmv_day || yesterday;
  draft.gmvDays ||= 1;
  draft.selected ||= new Set();
  // 商品分类（商品池）草稿：'全量' 或四个搜推后台标签里的某几个
  if (!Array.isArray(draft.labels) || !draft.labels.length) draft.labels = ["全量"];
  const tagChoices = ["搜推高价值", "店铺优选", "超级新品", "重点待新增精选素材"];
  const labelBox = (name) => `<label class="check-field">
    <input type="checkbox" data-fw-label="${esc(name)}"${draft.labels.includes(name) ? " checked" : ""}> ${esc(name)}</label>`;
  root.innerHTML = `
    <section class="grid" data-flywheel>
      <div class="card">
        <div class="card-head"><div><h3>本地文件排期</h3>
          <p>按商品 GMV 和搜推空位筛选，一个空位排一套图。业务日 ${esc(draft.day)}</p>
        </div></div>
        <div class="card-body grid">
          <div class="field-row">
            <div class="grid">
              ${fileField("商品分类和坑位（CSV 或 XLSX）", "categories", draft,
                "优先上传素材中心导出的原始 XLSX。使用 CSV 时，商品 ID 须保留完整数字，快照表还需包含分类标签和空余坑位。")}
              <div class="toolbar">
                <button class="btn btn-primary" type="button" data-act="fw-export">导出数据（推荐）</button>
                <button class="btn" type="button" data-act="fw-slot-preview">核对坑位</button>
                <small class="hint">导出走素材中心的「导出数据」接口（5 张表，约 5 分钟），不碰会被限流的列表接口；完成后自动变成当天快照。</small>
              </div>
              <div class="hint" data-fw-export-status role="status"></div>
            </div>
            ${fileField("商品 GMV（CSV 或 Excel）", "gmv", draft,
              "需要商品 ID 和 GMV。多天数据需带统计日期。同一天重新上传会覆盖该日 GMV。")}
          </div>
          <div class="field-row">
            ${field("GMV 统计截止日",
              `<input type="date" data-fw-gmv-day max="${esc(draft.day)}" value="${esc(draft.gmvDay)}">`,
              "单日只查这一天。近 7 天包含截止日及前 6 天。")}
            ${field("GMV 统计范围", `<select data-fw-gmv-days>
              <option value="1"${draft.gmvDays === 1 ? " selected" : ""}>单日</option>
              <option value="7"${draft.gmvDays === 7 ? " selected" : ""}>近 7 天累计</option>
            </select>`)}
          </div>
          <div role="group" aria-label="商品标签">
            <strong>商品标签</strong>
            <div class="toolbar">
              <label class="check-field"><input type="checkbox" data-fw-label="全量"${draft.labels.includes("全量") ? " checked" : ""}> 快照内全部商品</label>
              ${tagChoices.map(labelBox).join("")}
            </div>
          </div>
          <div class="toolbar">
            <button class="btn btn-primary" type="button" data-act="fw-preview">预览排期</button>
            <small class="hint">预览后可逐个勾选商品。启动排期需另行确认。</small>
          </div>
        </div>
      </div>
      <div data-fw-slot-summary hidden></div>
      <div data-fw-preview hidden></div>
      <details class="steps">
        <summary>旧方式：逐个商品拉取分类和坑位</summary>
        <div class="card-body grid">
          <div class="toolbar">
            <button class="btn" type="button" data-act="fw-categories">拉素材分类</button>
            <span class="hint" data-fw-online-status role="status"></span>
          </div>
          <label class="check-field"><input type="checkbox" data-fw-lite>
            <span class="check-text">只查 GMV 达标商品
              <small class="hint">减少请求。此模式无法读取「重点待新增精选素材」标签。</small>
            </span>
          </label>
        </div>
      </details>
      <div class="card">
        <div class="card-head"><div><h3>每日自动排期</h3>
          <p>中台匹配当天从素材中心读取的商品分类和上一日 GMV，生图前复查空位。</p>
        </div></div>
        <div class="card-body grid">
          <span class="hint">数据目录 <code>data/flywheel/${esc(shop)}/&lt;YYYY-MM-DD&gt;/</code></span>
          <div data-fw-policy></div>
        </div>
      </div>
      <div data-fw-status></div>
    </section>`;

  const section = root.querySelector("[data-flywheel]");
  const previewHost = section.querySelector("[data-fw-preview]");
  const slotHost = section.querySelector("[data-fw-slot-summary]");
  let busy = false;
  let notes = [];

  function selectedProducts() {
    return (draft.preview?.products || []).filter((row) => draft.selected.has(row.product_id));
  }

  /** 导出到底成没成：队列状态 + 回执原话 + 几张表落盘 + 快照多少商品（刷新页面也看得见）。 */
  function paintExportStatus(text) {
    const host = section.querySelector("[data-fw-export-status]");
    if (!host) return;
    if (text) {
      host.textContent = text;
      return;
    }
    const info = status.export || {};
    const snap = info.snapshot || {};
    const files = Number(info.file_count) || 0;
    const total = Number(info.total_files) || 5;
    const missing = (info.missing || []).join("/");
    const state = String(info.state || "");
    if (!state) {
      host.textContent = "还没导出过。点「导出数据（推荐）」，5 张表约 5 分钟。";
      return;
    }
    const when = info.at ? `（${String(info.at).slice(5, 16)}）` : "";
    if (state === "done") {
      host.textContent = `上次导出成功${when}：${info.message || "已写入当天快照"}`
        + (snap.exists ? `｜快照 ${fmt.n(snap.rows || 0)} 个商品、${fmt.n(snap.tagged || 0)} 个带标签` : "");
    } else if (state === "failed") {
      host.textContent = `上次导出失败${when}：${info.message || "原因未知"}`
        + (snap.exists ? `｜快照仍是 ${fmt.n(snap.rows || 0)} 个商品（没被覆盖）` : "");
    } else {
      host.textContent = `导出进行中${when}：已落盘 ${files}/${total} 张表`
        + (missing ? `，还差 ${missing}` : "");
    }
  }

  function syncControls() {
    // 2026-12-23 用户拍板：不限制每天只排一次，人工可以反复排（自动排期仍每天一次）
    const runsToday = (status.runs || []).filter((run) => run.day === status.day);
    const dated = draft.day && draft.gmvDay && draft.gmvDay <= draft.day;
    // 当天快照刚拉过就别再点：一次 45 个素材中心请求，连点会被平台限流
    const snapshot = status.categories || {};
    // 2026-12-22：拉取失败（第 15/36 批被限流）没有快照文件，但也要冷却，不然立刻能再点一次、越点越凉
    const cooldown = Math.max(Number(snapshot.cooldown_minutes) || 0,
      Number(snapshot.blocked_minutes) || 0);
    const categoriesButton = section.querySelector('[data-act="fw-categories"]');
    categoriesButton.disabled = busy || draft.day !== status.day || cooldown > 0;
    categoriesButton.textContent = cooldown > 0 ? `拉素材分类（${cooldown} 分钟后再拉）` : "拉素材分类";
    section.querySelector('[data-fw-source="categories"]').textContent = draft.files.categories
      ? "本次使用所选分类表"
      : snapshot.exists ? `当天快照可用 · ${fmt.n(snapshot.rows ?? 0)} 个商品` : "暂无当天快照，可选择本地文件";
    section.querySelector('[data-fw-source="gmv"]').textContent = draft.files.gmv
      ? "本次读取所选 GMV 文件"
      : status.latest_gmv_day ? `已入库 GMV 最新到 ${status.latest_gmv_day}` : "暂无已入库 GMV";
    section.querySelector("[data-fw-online-status]").textContent = snapshot.blocked_minutes > 0
      ? snapshot.blocked_reason || "上次拉取失败"
      : "拉取结果保存为当天快照";
    paintExportStatus();
    section.querySelector('[data-act="fw-preview"]').disabled = busy || !dated;
    section.querySelector('[data-act="fw-slot-preview"]').disabled = busy;
    const exportButton = section.querySelector('[data-act="fw-export"]');
    if (exportButton) exportButton.disabled = busy || draft.day !== status.day;
    const rows = selectedProducts();
    const startButton = previewHost.querySelector('[data-act="fw-start"]');
    if (startButton) {
      startButton.textContent = runsToday.length
        ? `再排一批（今天已排 ${runsToday.length} 批）` : "启动今天的排期";
      startButton.disabled = busy || draft.day !== status.day
        || !draft.preview?.supports_selection || !rows.length;
    }
    section.querySelectorAll('input, select, [data-act="fw-policy"], [data-act="fw-refresh"]')
      .forEach((control) => { control.disabled = busy; });
    const summary = previewHost.querySelector("[data-fw-selection]");
    const all = previewHost.querySelector("[data-fw-pick-all]");
    if (summary) summary.textContent = `已勾选 ${fmt.n(rows.length)} 个商品 · 计划 ${fmt.n(rows.reduce((sum, row) => sum + row.count, 0))} 套`;
    if (all) {
      all.checked = rows.length === draft.preview.products.length;
      all.indeterminate = rows.length > 0 && !all.checked;
    }
  }

  function paintPreview() {
    previewHost.hidden = !draft.preview;
    previewHost.innerHTML = draft.preview ? previewMarkup(draft.preview, draft.selected) : "";
    syncControls();
  }

  function paintSlots(report) {
    slotHost.hidden = !report;
    slotHost.innerHTML = report ? `
      <div class="card">
        <div class="card-head"><div><h3>坑位核对</h3>
          <p><strong>${fmt.n(report.products.length)} 个商品 · ${fmt.n(report.total_available)} 个空位 · ${fmt.n(report.full_products)} 个商品已满</strong></p>
          <p>数据来源 ${esc(report.source)}</p>
        </div></div>
        <details class="steps">
          <summary>逐个查看商品空位</summary>
          ${table([
            { label: "商品 ID", key: "product_id" },
            { label: "空余坑位", key: "available", align: "right" },
          ], report.products)}
        </details>
      </div>` : "";
  }

  section.addEventListener("change", async (event) => {
    const input = event.target;
    if (input.matches("[data-fw-pick-all]")) {
      for (const box of previewHost.querySelectorAll("[data-fw-pick]")) box.checked = input.checked;
      draft.selected = new Set(input.checked ? draft.preview.products.map((row) => row.product_id) : []);
      syncControls();
      return;
    } else if (input.matches("[data-fw-pick]")) {
      if (input.checked) draft.selected.add(input.dataset.fwPick);
      else draft.selected.delete(input.dataset.fwPick);
      syncControls();
      return;
    } else if (input.matches("[data-fw-gmv-day]")) {
      draft.gmvDay = input.value;
    } else if (input.matches("[data-fw-gmv-days]")) {
      draft.gmvDays = Number(input.value);
    } else if (input.matches("[data-fw-auto-hour]")) {
      // 2026-12-24：自动排期时刻，选完立刻存（不用再点保存）
      const hour = Number(input.value);
      try {
        await api.post("/api/flywheel/policy", { shop, hour });
        toast(`自动排期改成每天 ${String(hour).padStart(2, "0")}:00（北京时间）`, "ok");
      } catch (error) {
        toast(error.message || "保存自动排期时刻失败", "err");
      }
      await refresh();
      return;
    } else if (input.matches("[data-fw-label]")) {
      // 全量 与 四个标签 互斥：勾全量就清掉标签，勾标签就取消全量
      const name = input.dataset.fwLabel;
      const picked = new Set(draft.labels || []);
      if (input.checked) {
        if (name === "全量") picked.clear();
        else picked.delete("全量");
        picked.add(name);
      } else {
        picked.delete(name);
      }
      if (!picked.size) picked.add("全量");   // 不能一个都不选：没选就当全量
      draft.labels = ["全量", "搜推高价值", "店铺优选", "超级新品", "重点待新增精选素材"]
        .filter((item) => picked.has(item));
      for (const box of section.querySelectorAll("[data-fw-label]")) {
        box.checked = draft.labels.includes(box.dataset.fwLabel);
      }
    } else if (input.matches("[data-fw-file]")) {
      draft.preview = null;
      paintPreview();
      const name = input.dataset.fwFile;
      if (name === "categories") paintSlots(null);
      const file = input.files[0] || null;
      const label = section.querySelector('[data-fw-name="' + name + '"]');
      draft.files[name] = file;
      draft.read = draft.read || {};
      delete draft.read[name];
      if (file) {
        // 选完立刻试读一次：文件权限/被改的问题当场暴露，别等到点预览才报错；
        // 顺手把内容留在内存里，万一待会儿文件引用失效还能顶上
        try {
          draft.read[name] = await filePayload(file);
          label.textContent = `已选 ${file.name}（${fmt.n(Math.max(1, Math.round(file.size / 1024)))} KB）`;
        } catch (error) {
          draft.files[name] = null;
          input.value = "";
          label.textContent = "";
          toast(error.message || "文件读取失败", "err");
        }
      } else {
        label.textContent = "";
      }
    } else {
      return;
    }
    draft.preview = null;
    paintPreview();
  });

  async function payload(extra = {}, keys = ["gmv", "categories"]) {
    const body = { shop, day: draft.day, gmv_day: draft.gmvDay, gmv_days: draft.gmvDays,
      category_labels: draft.labels || ["全量"], ...extra };
    const read = draft.read || {};
    for (const [key, field] of [["gmv", "gmv_file"], ["categories", "categories_file"]]) {
      if (!keys.includes(key)) continue;
      const file = draft.files[key];
      if (!file) continue;
      try {
        body[field] = await filePayload(file);   // 能重读就用最新的内容
      } catch (error) {
        if (!String(error.message || "").includes("读不到这个文件")) throw error;
        if (!read[key]) {
          // 引用失效又没留底：把选择清掉，用户重新选一次即可（不用刷新页面）
          draft.files[key] = null;
          const input = section.querySelector(`[data-fw-file="${key}"]`);
          const label = section.querySelector(`[data-fw-name="${key}"]`);
          if (input) input.value = "";
          if (label) label.textContent = "";
          throw error;
        }
        // 留底能顶上：用选它时读到的内容，并且明说
        body[field] = read[key];
        notes.push(`${read[key].name} 现在读不到了（被改名/移动/占用），用的是选它时读到的内容`);
      }
    }
    if (new TextEncoder().encode(JSON.stringify(body)).length > 4 * 1024 * 1024) {
      throw new Error("文件合计超出中台 4 MB 上传限制，请只保留匹配所需列");
    }
    return body;
  }

  async function refresh() {
    status = await api.get(url);
    if (draft.day !== status.day) paintSlots(null);
    draft.day = status.day;
    paintStatus(section, status);
    paintExportStatus();
    syncControls();
  }

  paintStatus(section, status);
  paintPreview();
  // Shift+点击区间多选（2026-12-22）：预览表里的商品勾选框，和视频仓库那套一致
  shiftRange(section, "input[data-fw-pick]");
  section.addEventListener("click", async (event) => {
    const control = event.target.closest("[data-act]");
    if (!control || control.disabled || busy) return;
    const action = control.dataset.act;
    busy = true;
    notes = [];
    syncControls();
    try {
      if (action === "fw-slot-preview") {
        paintSlots(null);
        const { categories_file } = await payload({}, ["categories"]);
        paintSlots(await api.post("/api/flywheel/slot-preview", { shop, day: draft.day, categories_file }));
        slotHost.scrollIntoView({ block: "nearest" });
      } else if (action === "fw-preview") {
        const preview = await api.post("/api/flywheel/plan", await payload());
        if (!preview.supports_selection || preview.window.days !== draft.gmvDays) {
          draft.preview = null;
          throw new Error("中台尚未加载新版排期，请重启中台后刷新页面");
        }
        draft.preview = preview;
        draft.selected.clear();
      } else if (action === "fw-export") {
        // 2026-12-23：素材中心「导出数据」（download.task.create/status 两个接口，5 张表），
        // 不碰会被限流的列表接口；扩展只回 fileUrl，中台下载落盘并合并成当天快照
        const result = await api.post("/api/flywheel/export", { shop, day: draft.day });
        toast(result.message || "已排队导出", "ok");
        draft.preview = null;
        const startedAt = Date.now();
        const end = startedAt + 12 * 60 * 1000;
        const taskUrl = `/api/flywheel/categories/${encodeURIComponent(result.rpa_id)}?shop=${encodeURIComponent(shop)}`;
        while (section.isConnected && Date.now() < end) {
          // 干等 5~10 分钟什么也看不见，所以在按钮下面实时显示等了多久、几张表到了
          const waited = Math.floor((Date.now() - startedAt) / 1000);
          paintExportStatus(`导出中…已等 ${Math.floor(waited / 60)} 分 ${waited % 60} 秒`
            + "（5 张表串行：高价值/优选/重点/超级新品/全量，全量最慢约 1 分钟）");
          const task = await api.get(taskUrl);
          if (task.status === "failed" || task.status === "cancelled") {
            await refresh();
            throw new Error(task.message || "素材中心导出未完成");
          }
          if (task.status === "done") {
            toast(task.message, "ok");
            await refresh();
            return;
          }
          await new Promise((resolve) => setTimeout(resolve, 4000));
        }
        if (section.isConnected) {
          paintExportStatus("导出仍在后台进行，稍后点「刷新」看结果");
          toast("导出仍在后台进行", "warn");
        }
      } else if (action === "fw-categories") {
        // 把当前选的 GMV 截止日/范围带上：拉的是「这个窗口里 GMV 达标的商品」的标签和坑位
        // 省电模式（2026-12-22 被限流之后加的）：跳过四分类筛选，只要 36 个请求
        const lite = Boolean(section.querySelector("[data-fw-lite]")?.checked);
        const result = await api.post("/api/flywheel/categories", {
          shop, day: draft.day, gmv_day: draft.gmvDay, gmv_days: draft.gmvDays,
          ...(lite ? { mode: "ids" } : {}),
        });
        toast(result.message || "已排队读取分类", "ok");
        draft.preview = null;
        // 全量翻页 807 页、限速约 3 请求/秒：等最多 20 分钟
        const end = Date.now() + 20 * 60 * 1000;
        const taskUrl = `/api/flywheel/categories/${encodeURIComponent(result.rpa_id)}?shop=${encodeURIComponent(shop)}`;
        while (section.isConnected && Date.now() < end) {
          const task = await api.get(taskUrl);
          if (task.status === "failed" || task.status === "cancelled") {
            await refresh();
            throw new Error(task.message || "素材分类读取未完成");
          }
          if (task.status === "done") {
            toast(task.message, "ok");
            if (!draft.files.categories) paintSlots(null);
            await refresh();  // 更新当天快照和冷却状态
            return;
          }
          await new Promise((resolve) => setTimeout(resolve, 4000));
        }
        if (section.isConnected) toast("分类读取仍在后台进行", "warn");
      } else if (action === "fw-start") {
        const rows = selectedProducts();
        const total = rows.reduce((sum, row) => sum + row.count, 0);
        const made = (status.runs || []).filter((run) => run.day === status.day).length;
        const accepted = await confirmAction(
          `启动 ${draft.day} 的第 ${made + 1} 批排期？已勾选 ${fmt.n(rows.length)} 个商品，`
          + `计划生成 ${fmt.n(total)} 套，出图后将排队提交搜推。`
          + (made ? "（同一天可以排多批，已提交的篇和已占的坑位会自动避开）" : ""),
          { okText: "启动排期" });
        if (!accepted || !section.isConnected) return;
        await api.post("/api/flywheel/start", await payload({
          plan_id: draft.preview.plan_id, selected_product_ids: rows.map((row) => row.product_id),
        }));
        draft.preview = null;
        toast("已提交当天排期", "ok");
        await refresh();
      } else if (action === "fw-policy") {
        const auto = !status.policy?.auto;
        if (auto) {
          const accepted = await confirmAction("开启后，中台会根据当天目录的数据自动生成图片，出图后排队提交搜推。",
            { okText: "开启每日排期" });
          if (!accepted || !section.isConnected) return;
        }
        await api.post("/api/flywheel/policy", { shop, auto });
        await refresh();
      } else if (action === "fw-refresh") {
        await refresh();
      }
      if (notes.length) toast(notes.join("；"), "warn");
    } catch (error) {
      if (action === "fw-start" && error.status === 409) draft.preview = null;
      const message = action === "fw-slot-preview" && error.status === 404
        ? "中台尚未加载坑位核对功能。请重启中台并刷新页面。"
        : error.message || "操作失败";
      toast(message, "err");
    } finally {
      busy = false;
      paintPreview();
    }
  });
}
