// 4.9 规格矩阵：时长 / 画幅 / 清晰度的唯一权威定义、本机渲染约束与变体矩阵。
import { ws } from "../api.js";
import { POSITION, confirmAction, esc, fmt, guard, notice, table, toast } from "../ui.js";

const VIEW = "specs";
// specs.RATIO_SIZES 的合法画幅；后端只接受这几个键，前端不额外扩展。
const RATIO_FALLBACK = ["3:4", "1:1", "9:16", "16:9", "4:3"];

const wired = new WeakSet();
let cache = {
  specs: [],
  matrix: [],
  render_cap: {},
  generated: {},
  ratios: [],
  ratioKeys: RATIO_FALLBACK,
  variants: [],
};
let handler = null;

export async function render(root, ctx) {
  const data = await ws.specs();
  if (!root.isConnected) return;
  const ratioKeys = (data.ratios || []).map((row) => row.code).filter(Boolean);
  cache = {
    specs: data.specs || [],
    matrix: data.matrix || [],
    render_cap: data.render_cap || {},
    generated: data.generated || {},
    ratios: data.ratios || [],
    ratioKeys: ratioKeys.length ? ratioKeys : RATIO_FALLBACK,
    variants: data.variants || [],
  };
  paint(root);
  markDirty(root);
  handler = (action, data, event) => act(action, data, event, ctx);
  if (!wired.has(root)) {
    wired.add(root);
    guard(root, (action, data, event) => {
      if (root.querySelector("[data-view]")?.dataset.view !== VIEW) return undefined;
      return handler ? handler(action, data, event) : undefined;
    });
  }
}

function labelOf(position) {
  const spec = cache.specs.find((row) => row.position_type === position);
  return spec ? spec.label : POSITION[position] || position;
}

function paint(root) {
  const { specs, matrix, render_cap, generated, ratios, ratioKeys, variants } = cache;
  const specCount = specs.length;

  root.innerHTML = `
    <span hidden data-view="${VIEW}"></span>

    ${notice(`本节是<strong>时长 / 画幅 / 清晰度的唯一权威定义</strong>：其他模块只引用 <span class="mono">spec_id</span> 与规格字段，不重复定义数字。改动会立即作用于新建任务与发布前的规格校验。`)}
    <div class="banner" id="spec-dirty" hidden></div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>引用口径（只读）</h3>
          <p>文档口径，便于与其他模块对齐；实际校验以上方可编辑规格为准</p>
        </div>
      </div>
      ${table([
        { label: "内容位置", render: (row) => `<span class="strong">${esc(row.label)}</span><div class="hint mono">${esc(row.position)}</div>` },
        { label: "时长口径", render: (row) => esc(row.duration) },
        { label: "画幅口径", render: (row) => esc(row.ratio) },
        { label: "备注", render: (row) => `<span class="hint">${esc(row.note)}</span>` },
      ], matrix, { empty: "尚未生成引用口径表。" })}
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>位置规格（可编辑）</h3>
          <p>共 ${fmt.n(specCount)} 个位置；画幅只接受 ${esc(ratioKeys.join(" / "))}。保存只影响当前行，重启服务不会覆盖你的修改</p>
        </div>
        <div class="inline-actions">
          <button class="btn btn-sm" type="button" data-act="reset-all">全部恢复默认</button>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data editable">
          <thead><tr>
            <th>位置</th><th>时长下限（秒）</th><th>时长上限（秒）</th><th>推荐时长（秒）</th>
            <th>允许画幅</th><th>默认画幅</th><th>最低清晰度</th><th>附加规则</th><th class="num">操作</th>
          </tr></thead>
          <tbody>
            ${specs.length
              ? specs.map((spec) => specRow(spec, ratioKeys)).join("")
              : '<tr><td colspan="9"><div class="empty-row">还没有规格记录，请确认中台已初始化规格矩阵。</div></td></tr>'}
          </tbody>
        </table>
      </div>
      <div class="card-foot">时长上限留空表示不设上限；本机一次渲染仍受下方「本机渲染上限」约束。</div>
    </div>

    <div class="grid cols-3">
      <div class="card">
        <div class="card-head"><div><h3>本机渲染上限</h3><p>一次生成的最大秒数</p></div></div>
        ${table([
          { label: "位置", render: (row) => esc(labelOf(row.position)) },
          { label: "上限", align: "right", render: (row) => `${fmt.n(row.seconds)} 秒` },
        ], Object.entries(render_cap || {}).map(([position, seconds]) => ({ position, seconds })), {
          empty: "尚未配置本机渲染上限。",
        })}
      </div>
      <div class="card">
        <div class="card-head"><div><h3>生成参数</h3><p>本机渲染默认输出</p></div></div>
        <div class="card-body">
          <dl class="kv">
            <dt>输出高度</dt><dd>${generated.height ? `${fmt.n(generated.height)} px` : '<span class="dim">—</span>'}</dd>
            <dt>输出帧率</dt><dd>${generated.fps ? `${fmt.n(generated.fps)} fps` : '<span class="dim">—</span>'}</dd>
            <dt>清晰度校验</dt><dd class="hint">低于位置的「最低清晰度」会在发布前被拦截</dd>
          </dl>
        </div>
      </div>
      <div class="card">
        <div class="card-head"><div><h3>画幅像素</h3><p>画幅到输出尺寸的映射</p></div></div>
        ${table([
          { label: "画幅", render: (row) => `<span class="mono">${esc(row.code)}</span>` },
          { label: "像素", align: "right", render: (row) => `${fmt.n(row.size[0])} × ${fmt.n(row.size[1])}` },
        ], (ratios || []).map((row) => ({ code: row.code, size: row.size || [0, 0] })), {
          empty: "尚未返回画幅像素表。",
        })}
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>变体矩阵（${fmt.n(variants.length)} 个维度）</h3>
          <p>生成前按变体矩阵分配轨道，保证同一商品的多条成片不撞画面</p>
        </div>
      </div>
      <div class="card-body">
        ${variants.length
          ? `<div class="grid cols-3">${variants.map((dimension) => `
            <div class="card">
              <div class="card-head">
                <div>
                  <h3>${esc(dimension.label)}</h3>
                  <p class="mono">${esc(dimension.dimension)}</p>
                </div>
                <span class="chip plain">${fmt.n((dimension.options || []).length)} 项</span>
              </div>
              <div class="card-body">
                <div class="gap-12">
                  ${(dimension.options || []).map((option) => `<span class="tag" title="${esc(option.code)}">${esc(option.label)}</span>`).join("")}
                </div>
              </div>
            </div>`).join("")}</div>`
          : '<div class="empty-row">尚未返回变体矩阵。</div>'}
      </div>
    </div>
  `;
}

function specRow(spec, ratioKeys) {
  const position = esc(spec.position_type);
  const ratios = Array.isArray(spec.aspect_ratios) ? spec.aspect_ratios : [];
  const intInput = (key, value, placeholder = "") => `<input id="spec-${position}-${key}" type="number"
    min="1" step="1" value="${value == null ? "" : esc(value)}" placeholder="${esc(placeholder)}">`;

  return `<tr data-row="${position}">
    <td>
      <div class="strong">${esc(spec.label)}</div>
      <div class="hint mono">${esc(spec.spec_id)}</div>
    </td>
    <td>${intInput("duration_min", spec.duration_min)}</td>
    <td>${intInput("duration_max", spec.duration_max, "不限")}</td>
    <td>${intInput("duration_recommended", spec.duration_recommended)}</td>
    <td>
      <div class="inline-actions">
        ${ratioKeys.map((ratio) => `<label class="hint"><input type="checkbox" data-ratio="${esc(ratio)}" value="${esc(ratio)}"
          style="width:auto;margin-right:4px" ${ratios.includes(ratio) ? "checked" : ""}>${esc(ratio)}</label>`).join("")}
      </div>
    </td>
    <td>
      <select id="spec-${position}-default_ratio">
        ${ratioKeys.map((ratio) => `<option value="${esc(ratio)}" ${spec.default_ratio === ratio ? "selected" : ""}>${esc(ratio)}</option>`).join("")}
      </select>
    </td>
    <td>${intInput("min_resolution", spec.min_resolution)}<div class="hint">P</div></td>
    <td><textarea id="spec-${position}-extra_rules" rows="2" maxlength="500">${esc(spec.extra_rules || "")}</textarea></td>
    <td class="num nowrap">
      <button class="btn btn-primary btn-sm" type="button" data-act="save"
        data-spec="${esc(spec.spec_id)}" data-position="${position}">保存</button>
      <button class="btn btn-sm" type="button" data-act="reset"
        data-spec="${esc(spec.spec_id)}" data-position="${position}" title="恢复文档 4.9 的默认口径">默认</button>
      <div class="hint" data-state="${position}"></div>
    </td>
  </tr>`;
}

function markDirty(root) {
  root.querySelectorAll("tr[data-row]").forEach((row) => {
    const state = row.querySelector("[data-state]");
    const touch = (event) => {
      if (event.target.closest('button[data-act]')) return;
      row.dataset.dirty = "1";
      if (state) state.innerHTML = '<span class="trend flat">未保存</span>';
      updateDirtyBanner(root);
    };
    row.addEventListener("input", touch);
    row.addEventListener("change", touch);
  });
}

function updateDirtyBanner(root) {
  const dirty = [...root.querySelectorAll('tr[data-row][data-dirty="1"]')]
    .map((row) => row.dataset.row)
    .filter(Boolean);
  const host = root.querySelector("#spec-dirty");
  if (!host) return;
  if (!dirty.length) {
    host.hidden = true;
    host.innerHTML = "";
    return;
  }
  host.hidden = false;
  host.innerHTML = `有 ${dirty.length} 行修改尚未保存：${dirty.map((row) => `<span class="tag">${esc(labelOf(row))}</span>`).join("")}`
    + `<button class="btn btn-sm" type="button" data-act="save-dirty">逐行保存</button>`;
}

function clearRowState(root, position, text) {
  const row = root.querySelector(`tr[data-row="${position}"]`);
  if (!row) return;
  delete row.dataset.dirty;
  const state = row.querySelector("[data-state]");
  if (state) state.innerHTML = `<span class="trend up">${esc(text)}</span>`;
  updateDirtyBanner(root);
}

// 注意：guard 契约是 (action, dataset, event) —— 第二个参数是 data-* 集合，不是元素本身。
async function act(action, data, event, ctx) {
  const root = document.getElementById("view");

  if (action === "reset") {
    const ok = await confirmAction(
      `把「${labelOf(data.position)}」恢复为文档 4.9 的默认口径？当前自定义值会被覆盖。`,
      { danger: true, okText: "恢复默认" },
    );
    if (!ok) return;
    const result = await ws.resetSpec(data.spec);
    toast(`${labelOf(data.position)} 已恢复默认值`, "ok");
    await ctx.reload();
    return result;
  }

  if (action === "reset-all") {
    const ok = await confirmAction(
      "把全部 5 个位置恢复为文档 4.9 的默认口径？所有自定义规格都会被覆盖。",
      { danger: true, okText: "全部恢复" },
    );
    if (!ok) return;
    await ws.resetSpecsAll();
    toast("全部位置已恢复文档默认值", "ok");
    await ctx.reload();
    return;
  }

  if (action === "save-dirty") {
    const dirty = [...root.querySelectorAll('tr[data-row][data-dirty="1"]')].map((row) => row.dataset.row);
    if (!dirty.length) {
      toast("没有待保存的修改", "warn");
      return;
    }
    let saved = 0;
    const failed = [];
    for (const position of dirty) {
      const button = root.querySelector(`tr[data-row="${position}"] [data-act="save"]`);
      try {
        await saveRow(position, button?.dataset.spec, root);
        saved += 1;
      } catch (error) {
        failed.push(`${labelOf(position)}：${error.message}`);
      }
    }
    toast(failed.length ? `已保存 ${saved} 行，${failed.length} 行失败：${failed[0]}` : `已保存 ${saved} 行规格`,
      failed.length ? "err" : "ok");
    await ctx.reload();
    return;
  }

  if (action !== "save") return;
  const position = data.position;
  try {
    const saved = await saveRow(position, data.spec, root);
    toast(`${labelOf(position)} 规格已保存（${saved.stamp}）`, "ok");
  } catch (error) {
    toast(error.message || "保存失败", "err");
    return;
  }
  await ctx.reload();
}

async function saveRow(position, specId, root) {
  if (!position) throw new Error("缺少内容位置");
  const readInt = (key, label, { allowEmpty = false } = {}) => {
    const input = document.getElementById(`spec-${position}-${key}`);
    const raw = (input?.value || "").trim();
    if (!raw) {
      if (allowEmpty) return { value: null };
      throw new Error(`${label}不能为空`);
    }
    const value = Number(raw);
    if (!Number.isFinite(value) || value <= 0) throw new Error(`${label}必须是大于 0 的整数`);
    return { value: Math.round(value) };
  };

  const durationMin = readInt("duration_min", "时长下限");
  const durationMax = readInt("duration_max", "时长上限", { allowEmpty: true });
  const durationRecommended = readInt("duration_recommended", "推荐时长");
  const minResolution = readInt("min_resolution", "最低清晰度");
  const row = root?.querySelector(`tr[data-row="${position}"]`)
    || document.querySelector(`tr[data-row="${position}"]`);
  const aspectRatios = [...(row?.querySelectorAll("input[data-ratio]:checked") || [])].map((input) => input.value);
  if (!aspectRatios.length) throw new Error("至少选择一个允许画幅");
  const defaultRatio = document.getElementById(`spec-${position}-default_ratio`)?.value || "";
  if (!aspectRatios.includes(defaultRatio)) throw new Error("默认画幅必须包含在允许画幅之内");
  if (durationMax.value != null && durationMin.value > durationMax.value) {
    throw new Error("时长下限不能大于时长上限");
  }
  const extraRules = document.getElementById(`spec-${position}-extra_rules`)?.value || "";

  await ws.updateSpec(specId, {
    duration_min: durationMin.value,
    duration_max: durationMax.value,
    duration_recommended: durationRecommended.value,
    aspect_ratios: aspectRatios,
    default_ratio: defaultRatio,
    min_resolution: minResolution.value,
    extra_rules: extraRules.trim(),
  });
  const stamp = new Date().toLocaleTimeString("zh-CN", {hour: "2-digit", minute: "2-digit"});
  if (root) clearRowState(root, position, `已保存 ${stamp}`);
  return {stamp};
}
