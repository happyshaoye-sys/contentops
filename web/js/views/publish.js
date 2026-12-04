// 发布中心：待发布任务、频控台账、RPA 队列与发布记录回执。
import { ws } from "../api.js";
import {
  CHANNEL, ERRORS, POSITION, chip, confirmAction, esc, fmt, guard, meter, notice, statusChip, table, toast,
} from "../ui.js";
import { openTask } from "./taskDetail.js";

// 视图局部状态：发布动作提交中，避免刷新后重复绑定的委托被触发两次
const view = { busy: false };
let cache = { ready: [] };

export async function render(root, ctx) {
  const payload = await ws.publishes();
  const todo = await ws.buyershowTodo().catch(() => ({posts: []}));
  const buyershowTodo = Array.isArray(todo.posts) ? todo.posts : [];
  const publishes = Array.isArray(payload.publishes) ? payload.publishes : [];
  const ready = Array.isArray(payload.ready) ? payload.ready : [];
  cache = { ready };
  const queue = Array.isArray(payload.queue) ? payload.queue : [];
  const quotas = Array.isArray(payload.quotas) ? payload.quotas : [];
  const channels = Array.isArray(payload.channels) ? payload.channels : [];
  const limits = payload.limits || {};
  const safe = Number(limits.safe) || 3;
  const cap = Number(limits.cap) || 5;
  const online = Boolean(payload.rpa_online);
  const density = Number(payload.density) || 0;

  const submitted = quotas.reduce((sum, row) => sum + (Number(row.total) || 0), 0);
  const queued = queue.filter((item) => item.status === "queued").length;
  const claimed = queue.length - queued;
  const channelLabels = channels.length
    ? channels.map((item) => item.label)
    : Object.values(CHANNEL);

  root.innerHTML = `
    <div class="card">
      <div class="card-body">
        ${notice("RPA 通道依赖浏览器扩展 <strong>product-page-extension</strong>：加载到集团店浏览器并保持登录，扩展会主动领取队列任务；扩展离线时发布只会在队列中等待，不会绕过频控。")}
        <div class="toolbar mt-12">
          <span class="hint">当前 RPA 扩展：${online ? "已连接" : "未连接"} · 队列 ${fmt.n(queue.length)} 条 · 频控安全线 ${fmt.n(safe)} / 上限 ${fmt.n(cap)}（单商品单位置）</span>
          <div class="spacer"></div>
          <button class="btn btn-sm" data-act="refresh-queue">刷新队列</button>
        </div>
      </div>
      <div class="card-foot">可执行通道：${channelLabels.map((label) => chip("plain", label)).join(" ")}</div>
    </div>

    <div class="grid cols-4">
      <div class="card"><div class="kpi">
        <span class="kpi-label">今日提交</span>
        <div class="kpi-value">${fmt.n(submitted)}<small>条</small></div>
        <div class="kpi-foot">频控台账 ${fmt.n(quotas.length)} 项 · 按商品 × 位置统计</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">待发布任务</span>
        <div class="kpi-value">${fmt.n(ready.length)}<small>条</small></div>
        <div class="kpi-foot">RPA 队列 ${fmt.n(queue.length)} 条待领取</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">RPA 队列</span>
        <div class="kpi-value">${fmt.n(queue.length)}<small>条</small></div>
        <div class="kpi-foot">排队中 ${fmt.n(queued)} · 已领取 ${fmt.n(claimed)}</div>
      </div></div>
      <div class="card"><div class="kpi">
        <span class="kpi-label">当前小时发布密度</span>
        <div class="kpi-value">${fmt.n(density)}<small>条</small></div>
        <div class="kpi-foot">扩展 ${chip(online ? "published" : "failed", online ? "在线" : "未连接")} · 近 60 分钟</div>
      </div></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div><h3>待发布</h3><p>检查通过的任务，可自行选择 RPA 或协议层提交</p></div>
        <div class="inline-actions">
          <span class="chip plain">${fmt.n(ready.length)} 条</span>
          <button class="btn btn-primary btn-sm" data-act="publish-all-rpa"
            ${ready.length ? "" : "disabled"}>全部走 RPA</button>
        </div>
      </div>
      ${table([
        {
          label: "标题",
          render: (row) => `<div class="strong">${esc(String(row.title || `商品 ${row.product_id || "—"}`).slice(0, 36))}</div>
            <div class="hint mono">${esc(row.product_id || "—")} · ${esc(row.style_code || "—")}</div>`,
        },
        { label: "位置", render: (row) => esc(row.position_label || POSITION[row.position_type] || row.position_type || "—") },
        {
          label: "文案",
          render: (row) => `<span class="dim" title="${esc(row.caption || "")}">${esc(String(row.caption || "未填写文案").slice(0, 42))}</span>`,
        },
        { label: "重复率", align: "right", render: (row) => similarityCell(row.similarity, row.check_result) },
        { label: "成片", render: (row) => (row.has_output ? '<span class="chip plain">可预览</span>' : '<span class="dim">—</span>') },
        {
          label: "",
          align: "right",
          render: (row) => `<div class="inline-actions">
            <button class="btn btn-primary btn-sm" data-act="publish-rpa" data-id="${esc(row.id)}">走 RPA</button>
            <button class="btn btn-sm" data-act="publish-protocol" data-id="${esc(row.id)}">走协议层</button>
            <button class="btn btn-sm" data-act="detail" data-id="${esc(row.id)}">详情</button>
          </div>`,
        },
      ], ready, { onEmpty: "暂无待发布任务：任务在「生产任务」里通过检查后会自动进入这里。" })}
    </div>

    <div class="grid split">
      <div class="card">
        <div class="card-head">
          <div><h3>频控台账</h3><p>今日已提交条数，达到上限会阻断后续提交</p></div>
          <span class="chip plain">安全线 ${fmt.n(safe)} / 上限 ${fmt.n(cap)}</span>
        </div>
        ${table([
          { label: "商品", render: (row) => `<span class="strong mono">${esc(row.product_id || "—")}</span>` },
          { label: "位置", render: (row) => esc(POSITION[row.position_type] || row.position_type || "—") },
          { label: "已提交", align: "right", render: (row) => fmt.n(row.total) },
          {
            label: "占用比",
            render: (row) => {
              const total = Number(row.total) || 0;
              return `${meter(cap ? total / cap : 0, total >= cap ? "warn" : "")}
                <div class="hint mt-8">${fmt.n(total)} / ${fmt.n(cap)} 条</div>`;
            },
          },
          {
            label: "状态",
            render: (row) => {
              const total = Number(row.total) || 0;
              if (total >= cap) return chip("block", "阻断");
              if (total >= safe) return chip("warn", "达安全线");
              return chip("pass", "正常");
            },
          },
        ], quotas, { onEmpty: "今日暂无提交记录：台账按商品 × 位置统计今日已提交（含发布中）条数。" })}
      </div>

      <div class="card">
        <div class="card-head">
          <div><h3>RPA 队列</h3><p>等待集团店浏览器中的扩展领取</p></div>
          <span class="chip plain">${fmt.n(queue.length)} 条</span>
        </div>
        ${table([
          {
            label: "商品",
            render: (row) => {
              const item = row.payload || {};
              return `<span class="strong mono">${esc(item.product_id || "—")}</span>
                <div class="hint">${esc(POSITION[item.position_type] || item.position_type || "—")} · ${esc(item.style_code || "—")}</div>`;
            },
          },
          {
            label: "文案",
            render: (row) => {
              const item = row.payload || {};
              return `<span class="dim" title="${esc(item.caption || "")}">${esc(String(item.caption || "—").slice(0, 28))}</span>`;
            },
          },
          {
            label: "状态",
            render: (row) => `${chip(row.status, row.status === "claimed" ? "已领取" : "排队中")}
              <div class="hint">${row.status === "claimed"
                ? `由 ${esc(row.claimed_by || "扩展")} 领取`
                : "等待集团店浏览器中的扩展领取"}</div>`,
          },
          {
            label: "领取时间",
            render: (row) => `<span class="dim">${esc(row.claimed_at ? fmt.time(row.claimed_at) : "—")}</span>`,
          },
        ], queue, { onEmpty: "队列为空：在「待发布」点「走 RPA」后，动作会在这里排队等待扩展领取。" })}
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <div><h3>买家秀待办</h3>
          <p>图已在淘宝图片空间、等人工到发布页选图发布；发完点「标记已发布」回写回执</p></div>
        <div class="toolbar">
          <a class="btn btn-sm" target="_blank" rel="noopener"
            href="https://qn.taobao.com/home.htm/material-center/mine-material/sucai-tu">打开图片空间</a>
          <span class="chip plain">${fmt.n(buyershowTodo.length)} 篇</span>
        </div>
      </div>
      ${table([
        {
          label: "商品 / 篇",
          render: (row) => `<span class="strong mono">${esc(row.product_id)}</span>
            <div class="hint">第 ${fmt.n(row.idx)} 篇 · ${esc(row.publish === "space_ready" ? "图已就绪" : "上传待核对")}</div>`,
        },
        {
          label: "图片空间关键词",
          render: (row) => `<span class="mono">${esc(row.space_keyword || "—")}</span>
            <div class="hint">图片空间搜这个关键词 → 选中 4 张</div>`,
        },
        {
          label: "标题",
          render: (row) => `<span class="dim" title="${esc(row.text || "")}">${esc(String(row.title || "—").slice(0, 26))}</span>`,
        },
        {
          label: "操作",
          render: (row) => `<div class="toolbar">
            <button class="btn btn-sm" data-act="bs-todo-copy" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}">复制文案</button>
            ${row.publish === "space_ready" ? "" : `<button class="btn btn-sm" data-act="bs-todo-verify"
              data-kw="${esc(row.space_keyword || "")}">重新核对</button>`}
            <button class="btn btn-primary btn-sm" data-act="bs-todo-mark" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}">标记已发布</button>
          </div>`,
        },
      ], buyershowTodo, { onEmpty: "没有待发布的买家秀：在「买家秀」页开跑并提交审核后，图会自动传到图片空间并出现在这里。" })}
    </div>

    <div class="card">
      <div class="card-head">
        <div><h3>发布记录</h3><p>按时间倒序，最多展示 200 条；回执用于结果回查</p></div>
        <span class="chip plain">${fmt.n(publishes.length)} 条</span>
      </div>
      ${table([
        {
          label: "标题",
          render: (row) => `<div class="strong">${esc(String(row.title || `商品 ${row.product_id || "—"}`).slice(0, 32))}</div>
            <div class="hint mono">${esc(row.product_id || "—")} · ${esc(row.style_code || "—")}</div>`,
        },
        { label: "位置", render: (row) => esc(row.position_label || POSITION[row.position_type] || row.position_type || "—") },
        { label: "通道", render: (row) => `${esc(row.exec_label || CHANNEL[row.exec_channel] || row.exec_channel || "—")}<br><span class="hint">第 ${esc(row.attempt)} 次</span>` },
        { label: "状态", render: (row) => statusChip(row.status) },
        {
          label: "回执",
          render: (row) => `<span class="mono" title="${esc(row.receipt || "")}">${esc(String(row.receipt || "—").slice(0, 24))}</span>`,
        },
        {
          label: "错误",
          render: (row) => (row.error_type
            ? `<span class="chip block">${esc(ERRORS[row.error_type] || row.error_type)}</span>`
            : '<span class="dim">无</span>'),
        },
        { label: "时间", render: (row) => `<span class="dim">${esc(fmt.time(row.created_at))}</span>` },
      ], publishes, { onEmpty: "暂无发布记录：提交发布后，通道、回执与错误类型都会记录在这里。" })}
    </div>
  `;

  guard(root, async (action, data) => {
    if (view.busy) return;
    view.busy = true;
    try {
      if (action === "detail") {
        await openTask(data.id, { onChange: ctx.refreshShell });
      } else if (action === "bs-todo-copy") {
        const row = buyershowTodo.find((item) => String(item.run_id) === data.id
          && String(item.product_id) === data.pid && String(item.idx) === String(data.idx));
        if (!row) return;
        try {
          await navigator.clipboard.writeText(row.text || "");
          toast("文案已复制", "ok");
        } catch {
          toast("剪贴板不可用，请到「买家秀」页查看文案", "err");
        }
      } else if (action === "bs-todo-verify") {
        await ws.buyershowReverify({ keyword: data.kw, expect: 4 });
        toast("已排队重新核对（只读，不扣点），约 1 分钟后刷新", "ok");
      } else if (action === "bs-todo-mark") {
        const ok = await confirmAction(`确认第 ${data.idx} 篇已在平台发布成功？`, { okText: "标记已发布" });
        if (!ok) return;
        await ws.buyershowMark({ run_id: data.id, product_id: data.pid, idx: Number(data.idx),
          note: "发布中心确认已发布" });
        toast("已标记已发布", "ok");
        await ctx.reload();
      } else if (action === "refresh-queue") {
        await ctx.reload();
      } else if (action === "publish-all-rpa") {
        const targets = cache.ready || [];
        if (!targets.length) return;
        const ok = await confirmAction(
          `把 ${targets.length} 条待发布任务全部按 RPA 通道排队？频控已达上限的商品会被自动阻断并留在待发布。`,
          { okText: "全部提交" },
        );
        if (!ok) return;
        let queued = 0;
        const blocked = [];
        for (const row of targets) {
          try {
            await ws.publishTask(row.id, { channel: "rpa" });
            queued += 1;
          } catch (error) {
            blocked.push(`${row.product_id} ${error.message}`);
          }
        }
        toast(blocked.length
          ? `已排队 ${queued} 条，${blocked.length} 条被阻断：${blocked[0]}`
          : `已排队 ${queued} 条，等待浏览器扩展领取`,
          blocked.length ? "warn" : "ok");
        await ctx.reload();
      } else if (action === "publish-rpa" || action === "publish-protocol") {
        const channel = action === "publish-rpa" ? "rpa" : "protocol";
        try {
          const result = await ws.publishTask(data.id, { channel });
          toast(result.message || `已按${CHANNEL[channel]}提交发布`, "ok");
        } catch (error) {
          toast(error.message || "提交发布失败", "err");
        }
        await ctx.reload();
      }
    } finally {
      view.busy = false;
    }
  });
}

function similarityCell(value, result) {
  if (value == null || value === "") return '<span class="dim">未预检</span>';
  const kind = result === "block" ? "down" : result === "warn" ? "flat" : "up";
  return `<span class="trend ${kind}">${fmt.pct(value, 1)}</span>`;
}
