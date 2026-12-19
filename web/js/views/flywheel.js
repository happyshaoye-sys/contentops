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

function previewMarkup(preview) {
  const { products, total, matched, missing_slots: missingSlots, window: win } = preview;
  const deferred = preview.deferred_products || 0;
  return `
    <div class="card">
      <div class="card-head"><div><h3>排期预览</h3>
        <p>${esc(win?.end || "")} 商品 GMV 超过 ${fmt.money(win?.min_gmv ?? 0)}，查到坑位 ${fmt.n(matched)} 个 · 缺坑位数据 ${fmt.n(missingSlots)} 个 · 计划 ${fmt.n(total)} 套${deferred ? ` · 超单批上限待后续 ${fmt.n(deferred)} 个` : ""}</p>
        <p>${fmt.n(win?.tagged_products || 0)} 个带标签商品 · ${fmt.n(win?.matched_gmv || 0)} 个匹配到当日 GMV。实际生图前复查空位。</p>
      </div></div>
      ${table([
        { label: "商品 ID", key: "product_id" },
        { label: "素材中心标签", render: (row) => esc((row.tags || []).join("、")) },
        { label: "单日 GMV", align: "right", render: (row) => fmt.money(row.gmv) },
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
  root.innerHTML = `
    <section class="grid" data-flywheel>
      <div class="card">
        <div class="card-head"><div><h3>手动排期</h3>
          <p>按商品 ID 合并素材中心的四类标签，筛选单日 GMV 超过 500 元且有空位的商品。一个空位排一套图。</p>
        </div></div>
        <div class="card-body grid">
          <div class="field-row">
            ${field("分类和坑位快照日期",
              `<input type="date" data-fw-day max="${esc(status.day)}" value="${esc(draft.day)}">`)}
            ${field("GMV 统计日",
              `<input type="date" data-fw-gmv-day max="${esc(draft.day)}" value="${esc(draft.gmvDay)}">`,
              "选择要匹配的单日，同一天重新上传会覆盖该日 GMV。")}
          </div>
          <div class="field-row">
            ${fileField("商品 GMV（CSV 或 .xlsx）", "gmv", draft,
              "需要商品 ID、商品 GMV 两列；Excel 数字 ID 也认。传过一次就落库了，当天可不重传；也可放到 data/flywheel/<店铺>/<日期>/gmv.csv")}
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
    </section>`;

  const section = root.querySelector("[data-flywheel]");
  const previewHost = section.querySelector("[data-fw-preview]");
  let busy = false;
  let notes = [];

  function syncControls() {
    const startedToday = status.runs?.some((run) => run.day === status.day);
    const dated = draft.day && draft.gmvDay && draft.gmvDay <= draft.day;
    section.querySelector('[data-act="fw-categories"]').disabled = busy || draft.day !== status.day;
    section.querySelector('[data-act="fw-preview"]').disabled = busy || !dated;
    section.querySelector('[data-act="fw-slots"]').disabled = busy || !dated;
    section.querySelector('[data-act="fw-start"]').disabled =
      busy || startedToday || draft.day !== status.day || !(draft.preview?.total > 0);
    section.querySelectorAll('input, [data-act="fw-policy"], [data-act="fw-refresh"]')
      .forEach((control) => { control.disabled = busy; });
  }

  function paintPreview() {
    previewHost.hidden = !draft.preview;
    previewHost.innerHTML = draft.preview ? previewMarkup(draft.preview) : "";
    syncControls();
  }

  section.addEventListener("change", async (event) => {
    const input = event.target;
    if (input.matches("[data-fw-day]")) {
      draft.day = input.value;
      section.querySelector("[data-fw-gmv-day]").max = draft.day;
    } else if (input.matches("[data-fw-gmv-day]")) {
      draft.gmvDay = input.value;
    } else if (input.matches("[data-fw-file]")) {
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
    const body = { shop, day: draft.day, gmv_day: draft.gmvDay, ...extra };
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
        draft.preview = await api.post("/api/flywheel/plan", await payload());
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
        toast(result.message || "已排队读取坑位快照", "ok");
        await refresh();
      } else if (action === "fw-start") {
        const accepted = await confirmAction("启动 " + draft.day + " 的排期？计划生成 "
          + fmt.n(draft.preview.total) + " 套，出图后将排队提交搜推。", { okText: "启动排期" });
        if (!accepted || !section.isConnected) return;
        await api.post("/api/flywheel/start", { ...await payload(), plan_id: draft.preview.plan_id });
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
