// 成片与查重：成片库、查重预检记录与拦截阈值口径。
import { ws } from "../api.js";
import {
  GENERATOR, POSITION, chip, esc, fmt, guard, notice, statusChip, table,
} from "../ui.js";
import { openTask } from "./taskDetail.js";

const RESULT_LABEL = { pass: "查重通过", warn: "查重预警", block: "查重拦截" };

// 视图局部状态：预览动作提交中，避免刷新后重复绑定的委托被触发两次
const view = { busy: false };

export async function render(root, ctx) {
  const payload = await ws.outputs();
  if (!root.isConnected) return;
  const outputs = Array.isArray(payload.outputs) ? payload.outputs : [];
  const checks = Array.isArray(payload.checks) ? payload.checks : [];
  const summary = payload.summary || {};
  const thresholds = payload.thresholds || {};
  const warn = ratioOf(thresholds.warn, 0.5);
  const block = ratioOf(thresholds.block, 0.8);
  const frames = Number(thresholds.frames) || 6;

  const pass = Number(summary.pass) || 0;
  const warned = Number(summary.warn) || 0;
  const blocked = Number(summary.block) || 0;
  const checked = pass + warned + blocked;
  const withCover = outputs.filter((row) => Array.isArray(row.files) && row.files[1]).length;
  const withPackage = outputs.filter((row) => Array.isArray(row.files) && row.files[2]).length;

  root.innerHTML = `
    ${notice(`查重口径：同 item_id + style_code + position_type 两两比对，重复率 ≥ <strong>${esc(fmt.pct(block))}</strong> 判定废片并拦截，<strong>${esc(fmt.pct(warn))}–${esc(fmt.pct(block))}</strong> 为预警区间；主图与微详情之间另行交叉比对。每条成片抽取 ${esc(fmt.n(frames))} 帧做画面相似度，并叠加文案相似度。`)}

    <div class="grid cols-4">
      <div class="card"><div class="kpi">
        <span class="kpi-label">成片总数</span>
        <div class="kpi-value">${fmt.n(outputs.length)}<small>条</small></div>
        <div class="kpi-foot">封面 ${fmt.n(withCover)} 条 · 发布包 ${fmt.n(withPackage)} 条</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">查重通过</span>
        <div class="kpi-value">${fmt.n(pass)}<small>条</small></div>
        <div class="kpi-foot">已检 ${fmt.n(checked)} 条 · 通过率 ${fmt.pct(checked ? pass / checked : 0)}</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">预警</span>
        <div class="kpi-value">${fmt.n(warned)}<small>条</small></div>
        <div class="kpi-foot">重复率 ≥ ${fmt.pct(warn)} 进入预警区间</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">拦截</span>
        <div class="kpi-value">${fmt.n(blocked)}<small>条</small></div>
        <div class="kpi-foot">重复率 ≥ ${fmt.pct(block)} 判定废片 · 拦截阈值</div>
      </div></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div><h3>成片库</h3><p>按更新时间倒序，最多展示 120 条；重复率为最近一次查重得分</p></div>
        <span class="chip plain">${fmt.n(outputs.length)} 条</span>
      </div>
      ${table([
        { label: "封面", render: coverCell },
        {
          label: "成片",
          render: (row) => `<div class="strong">${esc(String(row.caption || `商品 ${row.product_id || "—"}`).slice(0, 36))}</div>
            <div class="hint mono">${esc(row.product_id || "—")} · ${esc(row.style_code || "—")}</div>`,
        },
        { label: "位置", render: (row) => esc(row.position_label || POSITION[row.position_type] || row.position_type || "—") },
        {
          label: "生成通道",
          render: (row) => `${esc(row.generator_label || GENERATOR[row.generator] || row.generator || "—")}${row.ai_label ? '<br><span class="hint">含 AI 标识</span>' : ""}`,
        },
        { label: "时长", align: "right", render: (row) => (row.duration_target ? `${esc(row.duration_target)} 秒` : '<span class="dim">—</span>') },
        { label: "重复率", align: "right", render: (row) => similarityCell(row.similarity, row.check_result, row.compared) },
        { label: "状态", render: (row) => statusChip(row.status, row.status_label) },
        {
          label: "",
          align: "right",
          render: (row) => `<div class="inline-actions">
            <button class="btn btn-sm" data-act="preview" data-id="${esc(row.id)}">预览</button>
            ${hasFile(row, 0) ? `<a class="btn btn-sm" href="/api/tasks/${esc(row.id)}/video.mp4" download>下载 MP4</a>` : ""}
            ${hasFile(row, 2) ? `<a class="btn btn-sm" href="/api/tasks/${esc(row.id)}/package.zip" download>下载发布包</a>` : ""}
          </div>`,
        },
      ], outputs, { onEmpty: "暂无成片，先在生产任务里生成；生成并通过查重预检后会自动出现在这里。" })}
    </div>

    <div class="card">
      <div class="card-head">
        <div><h3>查重记录</h3><p>画面相似度取最差比对项，文案相似度按 0.6 权重折算</p></div>
        <span class="chip plain">${fmt.n(checks.length)} 条</span>
      </div>
      ${table([
        { label: "时间", render: (row) => `<span class="dim">${esc(fmt.time(row.created_at))}</span>` },
        {
          label: "商品 / 位置",
          render: (row) => `<span class="strong mono">${esc(row.product_id || "—")}</span>
            <div class="hint">${esc(POSITION[row.position_type] || row.position_type || "—")}</div>`,
        },
        {
          label: "重复率",
          align: "right",
          render: (row) => `<span class="trend ${row.check_result === "block" ? "down" : row.check_result === "warn" ? "flat" : "up"}">${fmt.pct(row.similarity_score, 1)}</span>`,
        },
        { label: "结论", render: (row) => chip(row.check_result, RESULT_LABEL[row.check_result] || row.check_result) },
        {
          label: "比对基准",
          render: (row) => {
            const detail = row.detail || {};
            const compared = Number(detail.compared) || 0;
            const base = String(row.compared_with || detail.worst_asset || "");
            return `${compared ? `同主键 ${fmt.n(compared)} 条` : '<span class="dim">无同主键成片</span>'}
              ${base ? `<div class="hint mono" title="${esc(base)}">${esc(base.slice(0, 12))}</div>` : ""}`;
          },
        },
        {
          label: "画面 / 文案",
          render: (row) => {
            const detail = row.detail || {};
            return `${fmt.pct(detail.frame_similarity, 1)} / ${fmt.pct(detail.caption_similarity, 1)}`;
          },
        },
        {
          label: "备注",
          render: (row) => {
            const detail = row.detail || {};
            const parts = [];
            if (Array.isArray(detail.cross_position) && detail.cross_position.length) {
              parts.push(chip("plain", "主图与微详情交叉比对"));
            }
            if (Array.isArray(detail.reasons) && detail.reasons.length) {
              parts.push(`<span class="hint">${esc(detail.reasons[0])}</span>`);
            }
            return parts.length ? parts.join(" ") : '<span class="dim">—</span>';
          },
        },
        {
          label: "",
          align: "right",
          render: (row) => `<button class="btn btn-sm" data-act="preview" data-id="${esc(row.task_id)}">详情</button>`,
        },
      ], checks, { onEmpty: "暂无查重记录：成片生成后会自动执行帧级预检，并在超过阈值时给出预警或拦截。" })}
    </div>
  `;

  guard(root, async (action, data) => {
    if (action !== "preview" || view.busy) return;
    view.busy = true;
    try {
      await openTask(data.id, { onChange: ctx.refreshShell });
    } finally {
      view.busy = false;
    }
  });
}

function coverCell(row) {
  if (!hasFile(row, 1)) {
    return '<div class="thumb" style="display:grid;place-items:center;color:#b6bfd2">无图</div>';
  }
  return `<img class="thumb" src="/api/tasks/${esc(row.id)}/cover.jpg" alt="封面">`;
}

function similarityCell(value, result, compared) {
  if (value == null || value === "") return '<span class="dim">未预检</span>';
  if (Number(compared) === 0 && result === "pass") return '<span class="dim">无对比对象</span>';
  const kind = result === "block" ? "down" : result === "warn" ? "flat" : "up";
  return `<span class="trend ${kind}">${fmt.pct(value, 1)}</span>`;
}

function hasFile(row, index) {
  return Array.isArray(row.files) && Boolean(row.files[index]);
}

// 阈值可能被存成 0.5 或 50 两种写法，统一折算成占比
function ratioOf(value, fallback) {
  const number = Number(value);
  if (!Number.isFinite(number) || number <= 0) return fallback;
  return number > 1 ? number / 100 : number;
}
