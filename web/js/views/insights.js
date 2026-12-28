// 成本与回流：14 日成本趋势、按模型通道与内容位置分层的单条成本、失败分布与变体区分度。
import { ws } from "../api.js";
import { ERRORS, bars, esc, fmt, meter, notice, sparkline, table } from "../ui.js";

const VIEW = "insights";
let cache = {
  daily: [],
  by_model: [],
  by_position: [],
  variants: [],
  failures: [],
  budget: { daily: 0, spend_today: 0 },
};

export async function render(root, ctx) {
  const data = await ws.insights();
  if (!root.isConnected) return;
  cache = {
    daily: data.daily || [],
    by_model: data.by_model || [],
    by_position: data.by_position || [],
    variants: data.variants || [],
    failures: data.failures || [],
    budget: data.budget || { daily: 0, spend_today: 0 },
  };
  paint(root, ctx);
}

function totals() {
  const { daily } = cache;
  const last = daily.length ? daily[daily.length - 1] : {};
  const previous = daily.length > 1 ? daily[daily.length - 2] : {};
  const cost = daily.reduce((sum, row) => sum + (Number(row.cost) || 0), 0);
  const published = daily.reduce((sum, row) => sum + (Number(row.published) || 0), 0);
  const produced = daily.reduce((sum, row) => sum + (Number(row.produced) || 0), 0);
  return {
    last,
    previous,
    cost,
    published,
    produced,
    unit: published ? cost / published : 0,
  };
}

function paint(root, ctx) {
  const { daily, by_model, by_position, variants, failures, budget } = cache;
  const stat = totals();
  const dailyBudget = Number(budget.daily) || 0;
  const spendToday = Number(budget.spend_today ?? stat.last.cost ?? 0) || 0;
  const usage = dailyBudget ? spendToday / dailyBudget : 0;
  const failuresTotal = failures.reduce((sum, row) => sum + (Number(row.total) || 0), 0);

  root.innerHTML = `
    <span hidden data-view="${VIEW}"></span>

    <div class="grid cols-4">
      <div class="card"><div class="kpi">
        <span class="kpi-label">今日模型成本</span>
        <div class="kpi-value">${fmt.money(stat.last.cost)}</div>
        <div class="kpi-foot">昨日 ${fmt.money(stat.previous.cost)} · 今日产出 ${fmt.n(stat.last.produced)} 条</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">14 日累计成本</span>
        <div class="kpi-value">${fmt.money(stat.cost)}</div>
        <div class="kpi-foot">日均 ${fmt.money(stat.cost / Math.max(1, daily.length))}</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">单条合格成片成本</span>
        <div class="kpi-value">${fmt.money(stat.unit)}</div>
        <div class="kpi-foot">14 日成本 / 发布 ${fmt.n(stat.published)} 条，仅统计已提交或已发布</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">预算占用</span>
        <div class="kpi-value">${dailyBudget ? fmt.pct(usage) : "未设置"}</div>
        ${meter(usage, usage >= 0.8 ? "warn" : "")}
        <div class="kpi-foot">今日 ${fmt.money(spendToday)} / 上限 ${fmt.money(dailyBudget)}</div>
      </div></div>
    </div>

    ${dailyBudget
      ? usage >= 0.8
        ? notice(`今日模型成本已占用单日预算的 ${fmt.pct(usage)}（${fmt.money(spendToday)} / ${fmt.money(dailyBudget)}）。超过上限后即梦与方舟通道会停止调用，如需继续请在「系统设置 → 阈值与预算」上调。`, "warn")
        : notice(`单日模型成本上限 ${fmt.money(dailyBudget)}，今日已用 ${fmt.money(spendToday)}（${fmt.pct(usage)}）。达到上限后自动停止调用即梦与方舟通道。`)
      : notice("尚未设置单日模型成本上限，建议在「系统设置 → 阈值与预算」配置 daily_budget 以约束模型费用。", "warn")}

    <div class="card">
      <div class="card-head">
        <div>
          <h3>14 日产出与发布趋势</h3>
          <p>成片产出（上）与发布数量（下），右侧为逐日明细</p>
        </div>
      </div>
      <div class="card-body">
        <div class="grid cols-2">
          <div>
            <div class="section-label">产出（成片数）</div>
            ${sparkline(daily.map((row) => row.produced))}
            <div class="hint">14 日累计 ${fmt.n(stat.produced)} 条 · 峰值 ${fmt.n(Math.max(0, ...daily.map((row) => Number(row.produced) || 0)))} 条</div>
          </div>
          <div>
            <div class="section-label">发布（已提交 + 已发布）</div>
            ${sparkline(daily.map((row) => row.published), { accent: true })}
            <div class="hint">14 日累计 ${fmt.n(stat.published)} 条 · 峰值 ${fmt.n(Math.max(0, ...daily.map((row) => Number(row.published) || 0)))} 条</div>
          </div>
        </div>
      </div>
      ${table([
        { label: "日期", render: (row) => `<span class="mono">${esc(fmt.date(row.date))}</span>` },
        { label: "产出", align: "right", render: (row) => fmt.n(row.produced) },
        { label: "发布", align: "right", render: (row) => fmt.n(row.published) },
        { label: "拦截", align: "right", render: (row) => (Number(row.blocked) ? `<span class="trend down">${fmt.n(row.blocked)}</span>` : fmt.n(row.blocked)) },
        { label: "查重总数", align: "right", render: (row) => fmt.n(row.checks) },
        { label: "成本", align: "right", render: (row) => fmt.money(row.cost) },
        { label: "单条成本", align: "right", render: (row) => (Number(row.unit_cost) ? fmt.money(row.unit_cost) : '<span class="dim">—</span>') },
      ], daily, { empty: "还没有 14 日内的产出与发布记录。" })}
    </div>

    <div class="grid cols-2">
      <div class="card">
        <div class="card-head">
          <div>
            <h3>按模型通道分摊</h3>
            <p>调用次数、成功率与耗时</p>
          </div>
        </div>
        ${table([
          { label: "通道", render: (row) => `<span class="strong">${esc(row.label)}</span>` },
          { label: "调用", align: "right", render: (row) => fmt.n(row.total) },
          { label: "成功", align: "right", render: (row) => fmt.n(row.succeeded) },
          { label: "成功率", align: "right", render: (row) => fmt.pct(row.success_rate, 1) },
          { label: "平均耗时", align: "right", render: (row) => (row.average_seconds ? fmt.seconds(row.average_seconds) : '<span class="dim">—</span>') },
          { label: "成本", align: "right", render: (row) => fmt.money(row.cost) },
        ], by_model, { empty: "14 日内没有模型调用记录。" })}
        <div class="card-body">
          <div class="section-label">成本占比</div>
          ${by_model.length
            ? bars(
              by_model
                .slice()
                .sort((a, b) => Number(b.cost) - Number(a.cost))
                .map((row) => ({ label: row.label, value: Number(row.cost) || 0, kind: "accent" })),
              { format: (value) => fmt.money(value) },
            )
            : '<div class="empty-row">暂无成本数据。</div>'}
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <div>
            <h3>按内容位置分层</h3>
            <p>时长越长、位置越高，单条成本差异需分开核算</p>
          </div>
        </div>
        ${table([
          { label: "位置", render: (row) => `<span class="strong">${esc(row.label)}</span>` },
          { label: "生成次数", align: "right", render: (row) => fmt.n(row.total) },
          { label: "平均耗时", align: "right", render: (row) => (row.average_seconds ? fmt.seconds(row.average_seconds) : '<span class="dim">—</span>') },
          { label: "成本", align: "right", render: (row) => fmt.money(row.cost) },
          { label: "单次成本", align: "right", render: (row) => (Number(row.total) ? fmt.money((Number(row.cost) || 0) / Number(row.total)) : '<span class="dim">—</span>') },
        ], by_position, { empty: "14 日内没有成功的生成记录。" })}
        <div class="card-foot">单条成本按位置分层核算：主图 / 详情页短版与逛逛、订阅长版不在同一成本档位，横向比较前先确认口径。</div>
      </div>
    </div>

    <div class="grid cols-2">
      <div class="card">
        <div class="card-head">
          <div>
            <h3>失败原因分布</h3>
            <p>最近 7 天执行日志的错误类型</p>
          </div>
          <span class="chip plain">${fmt.n(failuresTotal)} 次</span>
        </div>
        <div class="card-body">
          ${failures.length
            ? bars(
              failures.map((row) => ({ label: ERRORS[row.error_type] || row.error_type || "未分类", value: Number(row.total) || 0, kind: "danger" })),
              { format: (value) => `${fmt.n(value)} 次` },
            )
            : '<div class="empty-row">最近 7 天没有失败记录。</div>'}
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <div>
            <h3>变体效果</h3>
            <p>相似度越低，说明变体区分度越好</p>
          </div>
        </div>
        ${table([
          { label: "变体组合", render: (row) => `<span class="hint">${esc(row.label || "（未记录变体）")}</span>` },
          { label: "任务数", align: "right", render: (row) => fmt.n(row.tasks) },
          { label: "平均重复率", align: "right", render: (row) => (Number(row.similarity) ? `<span class="trend ${Number(row.similarity) >= 0.5 ? "down" : "up"}">${fmt.pct(row.similarity, 1)}</span>` : '<span class="dim">—</span>') },
        ], variants, { empty: "还没有带变体配置的任务。" })}
        <div class="card-foot">重复率接近查重预警线时，说明该变体组合的素材或文案过于集中，建议换轨道或补充素材。</div>
      </div>
    </div>
  `;
}
