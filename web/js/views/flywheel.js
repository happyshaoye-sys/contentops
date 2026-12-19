import { api } from "../api.js";
import { chip, confirmAction, esc, field, fmt, notice, table, toast } from "../ui.js";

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
  const accept = name === "categories" ? ".csv,text/csv" : ".csv,.xlsx,.xls,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
  return field(label, `
    <input type="file" accept="${accept}" data-fw-file="${name}">
    <small data-fw-name="${name}">${esc(picked ? `${picked.name}（${size}）` : "尚未选择")}</small>`, hint);
}

function previewMarkup(preview, selected) {
  const { products, total, matched, missing_slots: missingSlots, window: win } = preview;
  const deferred = preview.deferred_products || 0;
  const rolling = win.days > 1;
  const period = rolling ? `${win.start} 至 ${win.end}` : win.end;
  const coverage = rolling ? ` · 已有 ${fmt.n(win.covered_days)}/${fmt.n(win.days)} 天 GMV 数据${win.covered_days < win.days ? "，按已入库日期累计" : ""}` : "";
  return `
    <div class="card">
      <div class="card-head"><div><h3>排期预览</h3>
        <p>${esc(period)} ${rolling ? "累计" : "单日"} GMV 超过 ${fmt.money(win.min_gmv)}${coverage}</p>
        <p>候选 ${fmt.n(products.length)} 个商品 · 共 ${fmt.n(total)} 套 · 查到坑位 ${fmt.n(matched)} 个 · 缺坑位数据 ${fmt.n(missingSlots)} 个${deferred ? ` · 超单批上限待后续 ${fmt.n(deferred)} 个` : ""}</p>
        <p data-fw-selection aria-live="polite"></p>
      </div>${products.length ? `<label class="check-field"><input type="checkbox" data-fw-pick-all> 全选候选商品</label>` : ""}</div>
      ${table([
        { label: "勾选", render: (row) => `<input type="checkbox" data-fw-pick="${esc(row.product_id)}" aria-label="勾选商品 ${esc(row.product_id)}"${selected.has(row.product_id) ? " checked" : ""}>` },
        { label: "商品 ID", key: "product_id" },
        { label: "素材中心标签", render: (row) => esc((row.tags || []).join("、")) },
        { label: rolling ? "近 7 天 GMV" : "单日 GMV", align: "right", render: (row) => fmt.money(row.gmv) },
        { label: "快照空位", key: "available", align: "right" },
        { label: "已预留", key: "reserved", align: "right" },
        { label: "计划套数", key: "count", align: "right" },
      ], products, { empty: "没有符合条件的商品" })}
    </div>`;
}

// ---------------------------------------------------------------- 视频飞轮
const videoStatus = { data: null, plan: null };

function paintVideoFlywheel(section) {
  const host = section.querySelector("[data-vf]");
  if (!host) return;
  const state = videoStatus.data;
  if (!state) {
    host.innerHTML = "";
    return;
  }
  const policy = state.policy || {};
  const run = state.run;
  const plan = videoStatus.plan;
  const resultChip = (row) => {
    const map = {
      queued: ["pass", "已发光合"], checked: ["plain", "只填不发"],
      failed: ["fail", "失败"], skip: ["warn", "跳过"], publish: ["pass", "待发"],
    };
    const [kind, text] = map[row.action === "publish" ? "publish" : row.status] || ["plain", row.status || "—"];
    return chip(kind, text);
  };
  host.innerHTML = `
    <div class="card">
      <div class="card-head">
        <div><h3>视频飞轮</h3>
          <p>每天北京时间到点扫指定文件夹里的新成片：文件名里的<strong>款号</strong> → 商品 ID（一个款号对多个商品时取
            最近 7 天 GMV 最高的）→ 自动进视频仓库并发光合。认不出款号的文件直接忽略。</p>
        </div>
        <span class="spacer"></span>
        <button class="btn btn-sm" type="button" data-act="vf-refresh">刷新</button>
      </div>
      <div class="card-body grid">
        <div class="toolbar">
          ${chip(policy.auto ? "pass" : "plain", policy.auto ? `自动已开启（每天 ${esc(policy.at_time)}）` : "自动已关闭")}
          ${chip(policy.dry_run ? "warn" : "plain", policy.dry_run ? "只填不发（不真提交）" : "会真发光合")}
          ${chip(state.ran_today ? "pass" : "plain", state.ran_today ? `今天已跑（${esc(state.day)}）` : `今天还没跑（${esc(state.day)}）`)}
          ${chip(state.latest_gmv_day ? "plain" : "warn",
            `GMV 最新到 ${esc(state.latest_gmv_day || "无")}`)}
        </div>
        <div class="field-row">
          ${field("每天触发时间", `<input type="text" data-vf-time value="${esc(policy.at_time || "23:00")}"
            placeholder="23:00" style="max-width:110px">`, "北京时间 24 小时制。到点后如果中台没在跑，下次启动会补跑一次。")}
          ${field("回溯天数", `<input type="number" min="1" max="14" data-vf-lookback
            value="${esc(String(policy.lookback_days || 1))}" style="max-width:100px">`,
            "只扫最近 N 天产生（文件修改时间）的视频。设 1 = 只看当天。")}
        </div>
        ${field("扫描目录（一行一个）",
          `<textarea data-vf-dirs rows="4" spellcheck="false">${esc((policy.dirs || []).join("\n"))}</textarea>`,
          "共享盘/本机绝对路径都行；会递归子目录找视频文件。")}
        <div class="toolbar">
          <button class="btn" type="button" data-act="vf-plan">预览（只扫不发）</button>
          <button class="btn" type="button" data-act="vf-save">保存设置</button>
          <button class="btn btn-primary" type="button" data-act="vf-run">立即跑一次</button>
          <button class="btn btn-sm" type="button" data-act="vf-policy">${policy.auto ? "暂停自动" : "开启自动"}</button>
          <button class="btn btn-sm" type="button" data-act="vf-dry">
            ${policy.dry_run ? "改成真发" : "改成只填不发"}
          </button>
        </div>
        ${run ? `<small class="hint">今天这次：扫描 ${fmt.n(run.scanned)} 个／匹配 ${fmt.n(run.matched)} 个／
          已发 ${fmt.n(run.queued)} 条／跳过 ${fmt.n(run.skipped)} 个 · ${esc(run.detail || "")}（${esc((run.ran_at || "").slice(11, 16))}）</small>` : ""}
      </div>
    </div>
    ${plan ? `<div class="card">
      <div class="card-head"><div><h3>预览结果（${esc(plan.day)} · 回溯 ${fmt.n(plan.lookback_days)} 天）</h3>
        <p>扫到 ${fmt.n(plan.scanned)} 个视频，能发 ${fmt.n(plan.matched)} 条，跳过 ${fmt.n(plan.skipped)} 个，
          其中缺标题 ${fmt.n(plan.no_title)} 条（照发，用通用文案）</p></div></div>
      <div class="card-body">
        ${(plan.problems || []).map((line) => notice(esc(line), "warn")).join("")}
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
    </div>` : ""}`;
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
    root.innerHTML = notice("请先选择实际店铺，再导入该店铺的商品 GMV 与搜推坑位快照。");
    return;
  }

  const url = "/api/flywheel?shop=" + encodeURIComponent(shop);
  let status = await api.get(url);
  if (ctx.state.route !== "flywheel" || ctx.state.shop !== shop) return;
  if (!drafts.has(shop)) drafts.set(shop, { day: status.day, files: {} });
  const draft = drafts.get(shop);
  const yesterday = new Date(Date.parse(status.day) - 86400000).toISOString().slice(0, 10);
  draft.gmvDay ||= status.latest_gmv_day || yesterday;
  draft.gmvDays ||= 1;
  draft.selected ||= new Set();
  root.innerHTML = `
    <section class="grid" data-flywheel>
      <div class="card">
        <div class="card-head"><div><h3>手动排期</h3>
          <p>匹配素材中心标签，筛选 GMV 超过 500 元且有空位的商品。一个空位排一套图。</p>
        </div></div>
        <div class="card-body grid">
          <div class="field-row">
            ${field("分类和坑位快照日期",
              `<input type="date" data-fw-day max="${esc(status.day)}" value="${esc(draft.day)}">`)}
            ${field("GMV 统计截止日",
              `<input type="date" data-fw-gmv-day max="${esc(draft.day)}" value="${esc(draft.gmvDay)}">`,
              "单日只查这一天。近 7 天包含截止日及前 6 天。")}
            ${field("GMV 统计范围", `<select data-fw-gmv-days>
              <option value="1"${draft.gmvDays === 1 ? " selected" : ""}>单日</option>
              <option value="7"${draft.gmvDays === 7 ? " selected" : ""}>近 7 天累计</option>
            </select>`)}
          </div>
          <div class="field-row">
            ${fileField("商品 GMV（CSV 或 .xlsx）", "gmv", draft,
              "需要商品 ID 和商品 GMV。上传多天数据时加上统计日期，每个商品每天一行。同一天重新上传会覆盖该日数据。")}
            ${fileField("搜推坑位快照（可留空）", "slots", draft,
              "一般不用传：点「拉坑位快照」自动生成。手动传需要 商品 ID + 空余坑位，或 已用坑位 + 坑位上限；不传就用当天目录的 slots.csv")}
            ${fileField("商品分类 CSV（可留空）", "categories", draft,
              "点「拉素材分类」获取，或上传含商品 ID 和四个标签列的采集表。")}
          </div>
          <div class="toolbar">
            <button class="btn" type="button" data-act="fw-categories">拉素材分类</button>
            <button class="btn" type="button" data-act="fw-slots">拉坑位快照</button>
            <button class="btn" type="button" data-act="fw-preview">预览排期</button>
            <button class="btn btn-primary" type="button" data-act="fw-start">启动今天的排期</button>
          </div>
          <small class="hint">预览只计算计划。拉坑位快照只查已匹配标签且 GMV 达标的商品。</small>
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
      <div data-vf></div>
    </section>`;

  const section = root.querySelector("[data-flywheel]");
  const previewHost = section.querySelector("[data-fw-preview]");
  let busy = false;
  let notes = [];

  const loadVideoStatus = async () => {
    if (ctx.state.route !== "flywheel") return;
    videoStatus.data = await api.get("/api/video-flywheel?shop=" + encodeURIComponent(shop));
    paintVideoFlywheel(section);
  };
  await loadVideoStatus();

  function selectedProducts() {
    return (draft.preview?.products || []).filter((row) => draft.selected.has(row.product_id));
  }

  function syncControls() {
    const startedToday = status.runs?.some((run) => run.day === status.day);
    const dated = draft.day && draft.gmvDay && draft.gmvDay <= draft.day;
    section.querySelector('[data-act="fw-categories"]').disabled = busy || draft.day !== status.day;
    section.querySelector('[data-act="fw-preview"]').disabled = busy || !dated;
    section.querySelector('[data-act="fw-slots"]').disabled = busy || !dated;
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
    } else if (input.matches("[data-fw-day]")) {
      draft.day = input.value;
      section.querySelector("[data-fw-gmv-day]").max = draft.day;
    } else if (input.matches("[data-fw-gmv-day]")) {
      draft.gmvDay = input.value;
    } else if (input.matches("[data-fw-gmv-days]")) {
      draft.gmvDays = Number(input.value);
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

  async function payload(extra = {}, keys = ["gmv", "slots", "categories"]) {
    const body = { shop, day: draft.day, gmv_day: draft.gmvDay, gmv_days: draft.gmvDays, ...extra };
    const read = draft.read || {};
    for (const [key, field] of [["gmv", "gmv_file"], ["slots", "slots_file"], ["categories", "categories_file"]]) {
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
    section.querySelector("[data-fw-day]").max = status.day;
    paintStatus(section, status);
  }

  paintStatus(section, status);
  paintPreview();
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
        const result = await api.post("/api/flywheel/categories", { shop, day: draft.day });
        toast(result.message, "ok");
        draft.preview = null;
        const end = Date.now() + 180000;
        const taskUrl = `/api/flywheel/categories/${encodeURIComponent(result.rpa_id)}?shop=${encodeURIComponent(shop)}`;
        while (section.isConnected && Date.now() < end) {
          const task = await api.get(taskUrl);
          if (task.status === "failed") throw new Error(task.message);
          if (task.status === "done") {
            toast(task.message, "ok");
            return;
          }
          await new Promise((resolve) => setTimeout(resolve, 2500));
        }
        if (section.isConnected) toast("分类读取仍在后台进行", "warn");
      } else if (action === "fw-slots") {
        // 只要 GMV（坑位快照是这条链路自己去读的），带上上传的 GMV 让中台算达标商品
        const body = await payload({}, ["gmv", "categories"]);
        const result = await api.post("/api/flywheel/slots", body);
        draft.preview = null;
        toast(result.message || "已排队读取坑位快照", "ok");
        await refresh();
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
      } else if (action === "vf-refresh") {
        await loadVideoStatus();
      } else if (action === "vf-save") {
        const dirs = section.querySelector("[data-vf-dirs]").value.split("\n")
          .map((line) => line.trim()).filter(Boolean);
        const at_time = section.querySelector("[data-vf-time]").value.trim() || "23:00";
        const lookback_days = Number(section.querySelector("[data-vf-lookback]").value || 1);
        await api.post("/api/video-flywheel/policy", { shop, dirs, at_time, lookback_days });
        toast("视频飞轮设置已保存", "ok");
        await loadVideoStatus();
      } else if (action === "vf-plan") {
        const result = await api.post("/api/video-flywheel/plan", {
          shop,
          lookback_days: Number(section.querySelector("[data-vf-lookback]").value || 1),
          dirs: section.querySelector("[data-vf-dirs]").value.split("\n")
            .map((line) => line.trim()).filter(Boolean),
        });
        videoStatus.plan = result;
        paintVideoFlywheel(section);
        toast(`扫到 ${fmt.n(result.scanned)} 个视频，能发 ${fmt.n(result.matched)} 条`, "ok");
      } else if (action === "vf-run") {
        const dry = Boolean(videoStatus.data?.policy?.dry_run);
        const accepted = await confirmAction(
          dry ? "现在扫一遍：匹配到的视频会登记进视频仓库并排队（只填不发，不真提交）。"
              : "现在扫一遍：匹配到的视频会登记进视频仓库并**真发到光合**。要继续吗？",
          { okText: dry ? "只填不发" : "发光合" });
        if (!accepted || !section.isConnected) return;
        const result = await api.post("/api/video-flywheel/run", {
          shop,
          dry_run: dry,
          lookback_days: Number(section.querySelector("[data-vf-lookback]").value || 1),
          dirs: section.querySelector("[data-vf-dirs]").value.split("\n")
            .map((line) => line.trim()).filter(Boolean),
          rescan: true,
        });
        videoStatus.plan = result;
        toast(`已排队 ${fmt.n((result.queued || []).length)} 条，跳过 ${fmt.n(result.skipped)}，失败 ${fmt.n((result.failed || []).length)}`, "ok");
        await loadVideoStatus();
        paintVideoFlywheel(section);
      } else if (action === "vf-dry") {
        const dry_run = !videoStatus.data?.policy?.dry_run;
        await api.post("/api/video-flywheel/policy", { shop, dry_run });
        toast(dry_run ? "已切到「只填不发」" : "已切到「真发光合」", "ok");
        await loadVideoStatus();
      } else if (action === "vf-policy") {
        const auto = !videoStatus.data?.policy?.auto;
        if (auto) {
          const accepted = await confirmAction("开启后，中台每天到点自动扫这些文件夹，匹配到的视频会直接发到光合。",
            { okText: "开启自动" });
          if (!accepted || !section.isConnected) return;
        }
        await api.post("/api/video-flywheel/policy", { shop, auto });
        await loadVideoStatus();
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
