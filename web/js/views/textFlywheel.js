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
  if (file.size > 2 * 1024 * 1024) {
    throw new Error("单个文件别超过 2 MB（上传上限 4 MB）：请只保留商品 ID 和匹配所需列");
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
    <input type="file" accept="${accept}" data-fw-file="${name}">
    <small data-fw-name="${name}">${esc(picked ? `${picked.name}（${size}）` : "尚未选择")}</small>`, hint);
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
    return `超门槛的 ${fmt.n(eligible)} 个商品都没有坑位数据：快照是旧的或表里没带「空余坑位」列，`
      + "重新拉一次分类或上传带坑位的表";
  }
  if (full) {
    return `超门槛的 ${fmt.n(eligible)} 个商品里，${fmt.n(full)} 个搜推坑位已满（空余 0），所以排不出期：`
      + "等坑位空出来再排，或把 GMV 门槛调低换一批商品";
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
  return `
    <div class="card">
      <div class="card-head"><div><h3>排期预览</h3>
        <p>${esc(period)} ${rolling ? "累计" : "单日"} GMV 超过 ${fmt.money(win.min_gmv)}${coverage}</p>
        <p>商品池 ${fmt.n(win.pool || win.tagged_products || 0)} 个 · 其中匹配到 GMV ${fmt.n(win.matched_gmv || 0)} 个 · 候选 ${fmt.n(products.length)} 个商品 · 共 ${fmt.n(total)} 套 · 查到坑位 ${fmt.n(matched)} 个 · 缺坑位数据 ${fmt.n(missingSlots)} 个${full ? ` · 坑位已满 ${fmt.n(full)} 个` : ""}${win.slots_total ? ` · 坑位表 ${fmt.n(win.slots_total)} 个商品（其中 ${fmt.n(win.slots_in_pool || 0)} 个在商品池里）` : ""}${deferred ? ` · 超单批上限待后续 ${fmt.n(deferred)} 个` : ""}</p>
        ${products.length ? "" : `<p class="hint">${esc(skips(preview, eligible, full, missingSlots))}</p>`}
        <p data-fw-selection aria-live="polite"></p>
      </div>${products.length ? `<label class="check-field"><input type="checkbox" data-fw-pick-all> 全选候选商品</label>` : ""}</div>
      ${table([
        { label: "勾选", render: (row) => `<input type="checkbox" data-fw-pick="${esc(row.product_id)}" aria-label="勾选商品 ${esc(row.product_id)}"${selected.has(row.product_id) ? " checked" : ""}>` },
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
        { label: "生图批次", key: "run_id" },
        { label: "状态", render: (row) => phaseChip(row.phase) },
        { label: "计划套数", key: "planned", align: "right" },
        { label: "搜推提交成功", key: "published", align: "right" },
        { label: "详情", key: "detail" },
      ], status.runs, { empty: "暂无执行记录" })}
    </div>`;
  const auto = status.policy?.auto;
  section.querySelector("[data-fw-policy]").innerHTML = `
    <div class="toolbar">
      ${chip(auto ? "pass" : "plain", auto ? "自动排期已开启" : "自动排期已关闭")}
      <button class="btn btn-sm" type="button" data-act="fw-policy">
        ${auto ? "暂停自动排期" : "开启自动排期"}
      </button>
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
  if (ctx.state.route !== "text-flywheel" || ctx.state.shop !== shop) return;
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
        <div class="card-head"><div><h3>手动排期</h3>
          <p>按商品分类 + GMV + 搜推空位挑商品。一个空位排一套图。</p>
        </div></div>
        <div class="card-body grid">
          <div class="field-row">
            ${field("业务日（分类和坑位快照）",
              `<div class="toolbar">${chip("pass", "今天")}${chip("plain", esc(draft.day))}
                <span data-fw-snapshot></span></div>`,
              "分类和坑位只能读当天：点「拉素材分类」＝四个分类筛选（拿准四个标签）+ 当前 GMV 窗口里达标商品的补充（拿全量池和坑位），合计约 50~80 个请求 / 2~3 分钟。往天的记录看下面的执行记录。")}
            ${field("GMV 统计截止日",
              `<input type="date" data-fw-gmv-day max="${esc(draft.day)}" value="${esc(draft.gmvDay)}">`,
              "单日只查这一天。近 7 天包含截止日及前 6 天。")}
            ${field("GMV 统计范围", `<select data-fw-gmv-days>
              <option value="1"${draft.gmvDays === 1 ? " selected" : ""}>单日</option>
              <option value="7"${draft.gmvDays === 7 ? " selected" : ""}>近 7 天累计</option>
            </select>`)}
          </div>
          ${field("商品分类（决定商品池）",
            `<div class="toolbar" data-fw-labels>
              <label class="check-field"><input type="checkbox" data-fw-label="全量"${draft.labels.includes("全量") ? " checked" : ""}> 全量（全店商品）</label>
              ${tagChoices.map(labelBox).join("")}
            </div>`,
            "「全量」= 不看分类标签，全店商品都能排；只勾某几个标签 = 按搜推后台的分类选（和勾选框互斥，勾了全量就不再按标签筛）。")}
          <div class="field-row">
            ${fileField("商品 GMV（CSV 或 .xlsx）", "gmv", draft,
              "需要商品 ID 和商品 GMV。上传多天数据时加上统计日期，每个商品每天一行。同一天重新上传会覆盖该日数据。")}
            ${fileField("商品分类 CSV（兜底，正常不用传）", "categories", draft,
              "正常走「拉素材分类」。素材中心被限流时才手工传：中台格式（商品 ID + 四个标签列 + 空余坑位），"
              + "也可以直接传素材中心「导出数据」的「…-搜推素材数据经营数据_….csv（或 .xlsx）」——"
              + "按文件名前缀认分类（高价值 → 搜推高价值），「商品素材坑位 已用/上限」自动算成空余坑位。")}
          </div>
          <div class="toolbar">
            <button class="btn" type="button" data-act="fw-categories">拉素材分类</button>
            <button class="btn" type="button" data-act="fw-preview">预览排期</button>
            <button class="btn btn-primary" type="button" data-act="fw-start">启动今天的排期</button>
          </div>
          <label class="hint"><input type="checkbox" data-fw-lite> 省电模式：只按 GMV 达标商品读标签和坑位（省掉 44 个请求，被限流时用；代价是「重点待新增精选素材」这个标签拿不到）</label>
          <small class="hint">预览只计算计划，不落任何数据。空余坑位随分类快照一起读回来，不用单独拉。</small>
        </div>
      </div>
      <div data-fw-preview hidden></div>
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
  let busy = false;
  let notes = [];

  function selectedProducts() {
    return (draft.preview?.products || []).filter((row) => draft.selected.has(row.product_id));
  }

  function syncControls() {
    const startedToday = status.runs?.some((run) => run.day === status.day);
    const dated = draft.day && draft.gmvDay && draft.gmvDay <= draft.day;
    // 当天快照刚拉过就别再点：一次 45 个素材中心请求，连点会被平台限流
    const snapshot = status.categories || {};
    // 2026-12-22：拉取失败（第 15/36 批被限流）没有快照文件，但也要冷却，不然立刻能再点一次、越点越凉
    const cooldown = Math.max(Number(snapshot.cooldown_minutes) || 0,
      Number(snapshot.blocked_minutes) || 0);
    const categoriesButton = section.querySelector('[data-act="fw-categories"]');
    categoriesButton.disabled = busy || draft.day !== status.day || cooldown > 0;
    categoriesButton.textContent = cooldown > 0 ? `拉素材分类（${cooldown} 分钟后再拉）` : "拉素材分类";
    const snapshotLabel = section.querySelector("[data-fw-snapshot]");
    if (snapshotLabel) {
      const tagged = Number(snapshot.tagged) || 0;
      const rows = Number(snapshot.rows) || 0;
      snapshotLabel.innerHTML = snapshot.exists
        ? `${chip("pass", "已拉")}<span class="hint"> ${esc(String(snapshot.pulled_at || "").slice(11))} 拉的 · `
          + `${fmt.n(rows)} 个商品${tagged && tagged < rows ? `（带标签 ${fmt.n(tagged)}）` : ""}</span>`
        : (Number(snapshot.blocked_minutes) > 0
          ? `${chip("warn", "上次失败")}<span class="hint"> ${esc(String(snapshot.blocked_reason || "").slice(0, 80))}`
            + ` · ${Number(snapshot.blocked_minutes)} 分钟后再拉</span>`
          : chip("warn", "今天还没拉"));
    }
    section.querySelector('[data-act="fw-preview"]').disabled = busy || !dated;
    const rows = selectedProducts();
    section.querySelector('[data-act="fw-start"]').disabled =
      busy || startedToday || draft.day !== status.day || !draft.preview?.supports_selection || !rows.length;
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
          label.textContent = `${file.name}（${fmt.n(Math.max(1, Math.round(file.size / 1024)))} KB）`;
        } catch (error) {
          draft.files[name] = null;
          input.value = "";
          label.textContent = "尚未选择";
          toast(error.message || "文件读取失败", "err");
        }
      } else {
        label.textContent = "尚未选择";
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
          if (label) label.textContent = "尚未选择";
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
    draft.day = status.day;
    paintStatus(section, status);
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
      if (action === "fw-preview") {
        const preview = await api.post("/api/flywheel/plan", await payload());
        if (!preview.supports_selection || preview.window.days !== draft.gmvDays) {
          draft.preview = null;
          throw new Error("中台尚未加载新版排期，请重启中台后刷新页面");
        }
        draft.preview = preview;
        draft.selected.clear();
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
          if (task.status === "failed") throw new Error(task.message);
          if (task.status === "done") {
            toast(task.message, "ok");
            await refresh();   // 刷出「已拉 + 几点拉的」和 30 分钟冷却
            return;
          }
          await new Promise((resolve) => setTimeout(resolve, 4000));
        }
        if (section.isConnected) toast("分类读取仍在后台进行", "warn");
      } else if (action === "fw-start") {
        const rows = selectedProducts();
        const total = rows.reduce((sum, row) => sum + row.count, 0);
        const accepted = await confirmAction(`启动 ${draft.day} 的排期？已勾选 ${fmt.n(rows.length)} 个商品，计划生成 ${fmt.n(total)} 套，出图后将排队提交搜推。`, { okText: "启动排期" });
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
      toast(error.message || "操作失败", "err");
    } finally {
      busy = false;
      paintPreview();
    }
  });
}
