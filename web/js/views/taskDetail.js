// 任务详情抽屉：媒体预览、状态流转、发布执行、查重与执行留痕。共用给多个视图。
import { ws } from "../api.js";
import {
  CHANNEL, ERRORS, GENERATOR, LEVEL, MODULE, POSITION, STATUS, chip, drawer, esc, fmt,
  notice, statusChip, tagList, toast, confirmAction,
} from "../ui.js";

const mediaUrl = (id, name) => `/api/tasks/${id}/${name}`;

export async function openTask(taskId, { onChange } = {}) {
  drawer.open({ title: "任务详情", subtitle: "读取中…", body: '<div class="skeleton" style="height:180px"></div>' });
  const render = async () => {
    const { task } = await ws.task(taskId);
    paint(task, render, onChange);
    return task;
  };
  try {
    await render();
  } catch (error) {
    drawer.body.innerHTML = `<div class="notice danger">读取失败：${esc(error.message)}</div>`;
  }
  return { reload: render };
}

function variantText(config) {
  if (!config || typeof config !== "object") return "—";
  const parts = Object.entries(config)
    .filter(([, value]) => value && typeof value === "object" && value.label)
    .map(([, value]) => value.label);
  return parts.length ? parts.join(" · ") : "—";
}

function paint(task, reload, onChange) {
  document.getElementById("drawer-title").textContent = task.title || `商品 ${task.product_id}`;
  document.getElementById("drawer-subtitle").textContent =
    `${task.product_id} · ${task.style_code} · ${MODULE[task.module] || task.module} · ${POSITION[task.position_type] || task.position_type}`;

  const hasVideo = task.has_output;
  const jimeng = task.jimeng || null;
  const canApprove = task.status === "review";
  const canRetry = ["failed", "needs_attention", "circuit_open", "unknown", "review"].includes(task.status);
  const canPublish = task.status === "ready";
  const canCancel = !["published", "cancelled"].includes(task.status);
  const latestCheck = task.checks?.[0];
  const jimengConfirm = task.status === "credit_required" && jimeng?.quote != null;
  const form = task.module || "";
  const contentForm = String((task.variant_config || {}).form || "image") === "video" ? "video" : "image";
  // product_ids 从 API 出来可能是 JSON 字符串，也可能是数组，统一成数组再用
  const linkedIds = (() => {
    const raw = task.product_ids;
    if (Array.isArray(raw)) return raw;
    try { return JSON.parse(raw || "[]"); } catch { return []; }
  })();
  const tagList = Array.isArray(task.tags) ? task.tags : (() => {
    try { return JSON.parse(task.tags || "[]"); } catch { return []; }
  })();

  const actions = [
    canApprove ? '<button class="btn btn-primary btn-sm" data-act="approve">通过检查 → 待发布</button>' : "",
    canApprove ? '<button class="btn btn-sm" data-act="reject">退回重做</button>' : "",
    canPublish ? '<button class="btn btn-primary btn-sm" data-act="publish">提交发布</button>' : "",
    canPublish ? '<button class="btn btn-sm" data-act="publish-protocol">走协议层发布</button>' : "",
    canRetry ? '<button class="btn btn-sm" data-act="retry">重新排队</button>' : "",
    jimengConfirm ? `<button class="btn btn-primary btn-sm" data-act="jimeng-approve" data-points="${esc(jimeng.quote)}">确认 ${esc(jimeng.quote)} 积分</button>` : "",
    jimeng?.phase === "preparing" || jimeng?.phase === "submitting" || jimeng?.phase === "processing"
      ? '<button class="btn btn-sm" data-act="jimeng-recheck">按原编号回查</button>' : "",
    canCancel ? '<button class="btn btn-danger btn-sm" data-act="cancel">取消任务</button>' : "",
  ].filter(Boolean).join("");

  drawer.body.innerHTML = `
    <div class="detail-head">
      ${hasVideo ? `<img class="thumb" src="${mediaUrl(task.id, "cover.jpg")}" alt="封面">` : '<div class="thumb"></div>'}
      <div class="grow">
        <div class="detail-title">${esc(task.title || "（未取得商品标题）")}</div>
        <div class="detail-meta">
          ${statusChip(task.status, task.status_label)}
          ${chip("plain", MODULE[task.module] || task.module)}
          ${chip("plain", POSITION[task.position_type] || task.position_type)}
          ${chip("plain", GENERATOR[task.generator] || task.generator)}
          ${task.ai_label ? chip("plain", "含 AI 生成内容") : ""}
          ${latestCheck ? chip(latestCheck.check_result, latestCheck.check_result === "pass" ? "查重通过" : latestCheck.check_result === "warn" ? "查重预警" : "查重拦截") : ""}
        </div>
      </div>
    </div>

    ${task.notes ? notice(esc(task.notes), task.status === "failed" || task.status === "needs_attention" ? "warn" : "") : ""}
    ${task.terminal_reason ? notice(`终态原因：${esc(ERRORS[task.terminal_reason] || task.terminal_reason)}`, "danger") : ""}

    <div class="inline-actions">${actions || '<span class="hint">当前状态无可用操作</span>'}</div>

    ${hasVideo ? `
      <div class="section-label">成片</div>
      <video class="preview-video" controls playsinline preload="metadata" src="${mediaUrl(task.id, "video.mp4")}"></video>
      <div class="inline-actions">
        <a class="btn btn-sm" href="${mediaUrl(task.id, "video.mp4")}" download>下载 MP4</a>
        <a class="btn btn-sm" href="${mediaUrl(task.id, "cover.jpg")}" download>下载封面</a>
        ${task.has_package ? `<a class="btn btn-sm" href="${mediaUrl(task.id, "package.zip")}" download>下载发布包</a>` : ""}
      </div>` : ""}

    <div class="section-label">主键与规格</div>
    <dl class="kv">
      <dt>item_id</dt><dd class="mono">${esc(task.product_id)}</dd>
      <dt>款号编码</dt><dd class="mono">${esc(task.style_code || "—")}</dd>
      <dt>批次</dt><dd>${esc(task.batch_id || "—")}</dd>
      <dt>位置规格</dt><dd>${esc(task.spec_id)} · ${esc(task.ratio || "—")} · ${task.duration_target ? `${esc(task.duration_target)} 秒` : "—"}</dd>
      <dt>变体轨道</dt><dd>${esc(variantText(task.variant))}</dd>
      <dt>发布渠道</dt><dd>${esc(CHANNEL[task.channel_pref] || task.channel_pref || "—")} · ${esc(task.publish_channel || "—")}</dd>
      <dt>切换记录</dt><dd>${task.switch_count ? `${task.switch_count} 次 · ${esc((task.channel_history || []).map((item) => `${item.from}→${item.to}`).join("，"))}` : "未切换"}</dd>
      <dt>回执</dt><dd class="mono">${esc(task.receipt || "—")}</dd>
      <dt>更新时间</dt><dd>${esc(fmt.time(task.updated_at))}</dd>
    </dl>

    <div class="section-label">内容与文案</div>
    ${form === "content" ? `<label class="field">内容形式
      <select id="detail-form">
        <option value="image" ${contentForm === "image" ? "selected" : ""}>图文（图片 ≥720×720，标题 ≤30 字，正文 ≤1000 字）</option>
        <option value="video" ${contentForm === "video" ? "selected" : ""}>视频（标题 ≤15 字，正文 ≤1000 字）</option>
      </select>
      <small>图文走「发图文」编辑器：图片、标题、正文、# 话题、关联商品、创作者声明；视频走「发视频」</small>
    </label>
    <label class="field">标题（图文 ≤30 字 / 视频 ≤15 字）<input id="detail-title" type="text" maxlength="30" value="${esc(task.title || "")}"></label>` : ""}
    <label class="field">正文<span class="hint" id="caption-count"></span>
      <textarea id="detail-caption" maxlength="1000" rows="6">${esc(task.caption || "")}</textarea>
      <small>${form === "content" ? "首句就是标题（建议 ≤15 字），后面分段写卖点/场景/收尾" : "发布文案"}</small>
    </label>
    <label class="field">内容标签 / 话题（1–6 个，逗号分隔）
      <input id="detail-tags" type="text" value="${esc(tagList.join(","))}"></label>
    ${form === "content" ? `<label class="field">关联商品（1–6 个商品 ID，逗号分隔）
      <input id="detail-linked" type="text" value="${esc(linkedIds.join(","))}"></label>` : ""}
    <div class="inline-actions">
      <button class="btn btn-primary btn-sm" data-act="save-copy">保存内容</button>
      ${form === "content" ? `<button class="btn btn-sm" data-act="regen-copy">按商品重新生成</button>
      <button class="btn btn-sm" data-act="content-dry">填充到光合（自检，不提交）</button>
      <button class="btn btn-primary btn-sm" data-act="content-publish">发布到光合（真实提交）</button>` : ""}
      <span class="hint" id="copy-hint"></span>
    </div>

    ${jimeng ? `
      <div class="section-label">即梦通道</div>
      <dl class="kv">
        <dt>当前阶段</dt><dd>${esc(jimeng.phase || "—")}</dd>
        <dt>报价积分</dt><dd>${jimeng.quote == null ? "—" : esc(jimeng.quote)}</dd>
        <dt>扣费空间</dt><dd>${esc(jimeng.subject_label || "—")}</dd>
        <dt>画布</dt><dd>${jimeng.canvas_url ? `<a href="${esc(jimeng.canvas_url)}" target="_blank" rel="noreferrer">打开即梦画布 ↗</a>` : "—"}</dd>
      </dl>` : ""}

    ${latestCheck ? `
      <div class="section-label">查重预检</div>
      <dl class="kv">
        <dt>重复率</dt><dd>${fmt.pct(Number(latestCheck.similarity_score), 1)}（预警 ${fmt.pct(Number(latestCheck.detail?.warn || 0.5))} / 拦截 ${fmt.pct(Number(latestCheck.detail?.block || 0.8))}）</dd>
        <dt>比对条数</dt><dd>${esc(latestCheck.detail?.compared ?? 0)} 条同主键成片</dd>
        <dt>画面相似</dt><dd>${fmt.pct(Number(latestCheck.detail?.frame_similarity || 0), 1)} · 文案相似 ${fmt.pct(Number(latestCheck.detail?.caption_similarity || 0), 1)}</dd>
        <dt>结论</dt><dd>${chip(latestCheck.check_result, latestCheck.check_result)}</dd>
      </dl>` : ""}

    ${task.generations?.length ? `
      <div class="section-label">生成记录</div>
      <div class="table-wrap"><table class="data"><thead><tr>
        <th>通道</th><th>状态</th><th class="num">耗时</th><th class="num">成本</th><th>时间</th>
      </tr></thead><tbody>${task.generations.map((row) => `<tr>
        <td>${esc(GENERATOR[row.model_channel] || row.model_channel)}</td>
        <td>${esc(row.status)}${row.error_type ? ` · ${esc(ERRORS[row.error_type] || row.error_type)}` : ""}</td>
        <td class="num">${row.duration_ms ? `${(row.duration_ms / 1000).toFixed(1)}s` : "—"}</td>
        <td class="num">${fmt.money(row.cost)}</td>
        <td>${esc(fmt.time(row.started_at))}</td>
      </tr>`).join("")}</tbody></table></div>` : ""}

    ${task.publishes?.length ? `
      <div class="section-label">发布记录</div>
      <div class="table-wrap"><table class="data"><thead><tr>
        <th>通道</th><th>状态</th><th>回执</th><th>时间</th>
      </tr></thead><tbody>${task.publishes.map((row) => `<tr>
        <td>${esc(CHANNEL[row.exec_channel] || row.exec_channel)} · 第 ${esc(row.attempt)} 次</td>
        <td>${esc(row.status)}${row.error_type ? ` · ${esc(ERRORS[row.error_type] || row.error_type)}` : ""}</td>
        <td class="mono">${esc(row.receipt || "—")}</td>
        <td>${esc(fmt.time(row.created_at))}</td>
      </tr>`).join("")}</tbody></table></div>` : ""}

    ${task.assets?.length ? `
      <div class="section-label">素材与成片资产</div>
      <div class="table-wrap"><table class="data"><thead><tr>
        <th>类型</th><th>来源级别</th><th>引用</th><th class="num">大小</th>
      </tr></thead><tbody>${task.assets.map((row) => `<tr>
        <td>${esc(row.asset_type)}</td>
        <td>${esc(LEVEL[row.source_level] || row.source_level)}</td>
        <td class="dim" title="${esc(row.reference)}">${esc(String(row.reference).slice(-48))}</td>
        <td class="num">${row.bytes ? `${Math.round(row.bytes / 1024)}KB` : "—"}</td>
      </tr>`).join("")}</tbody></table></div>` : ""}

    <div class="section-label">状态流转</div>
    <div class="timeline">${(task.events || []).map((event) => `
      <div class="timeline-item">
        <span class="timeline-dot ${event.to_status === "failed" || event.to_status === "needs_attention" ? "red" : event.to_status === "published" ? "green" : ""}"></span>
        <div class="timeline-body">
          <div>${esc(STATUS[event.from_status] || event.from_status || "开始")} → <strong>${esc(STATUS[event.to_status] || event.to_status)}</strong>
            ${event.channel ? `<span class="tag gray">${esc(event.channel)}</span>` : ""}</div>
          ${event.detail || event.reason ? `<div class="sub">${esc(event.detail || event.reason)}</div>` : ""}
          <div class="when">${esc(fmt.time(event.created_at))}</div>
        </div>
      </div>`).join("") || '<div class="hint">暂无流转记录</div>'}</div>

    ${task.logs?.length ? `
      <div class="section-label">执行日志</div>
      <div class="timeline">${task.logs.map((log) => `
        <div class="timeline-item">
          <span class="timeline-dot gray"></span>
          <div class="timeline-body">
            <div>${esc(log.action)} · ${esc(log.status)} <span class="tag gray">${esc(log.channel)}</span>
              ${log.error_type ? `<span class="chip block">${esc(ERRORS[log.error_type] || log.error_type)}</span>` : ""}</div>
            ${log.detail ? `<div class="sub">${esc(log.detail)}</div>` : ""}
            <div class="when">${esc(fmt.time(log.created_at))}</div>
          </div>
        </div>`).join("")}</div>` : ""}
  `;

  const panel = drawer.body;
  const refresh = async () => {
    await reload();
    if (onChange) await onChange();
  };

  panel.onclick = async (event) => {
    const button = event.target.closest("[data-act]");
    if (!button) return;
    const action = button.dataset.act;
    button.disabled = true;
    try {
      if (action === "approve") {
        await ws.reviewTask(task.id, { result: "pass" });
        toast("已放行到待发布", "ok");
      } else if (action === "reject") {
        const ok = await confirmAction("退回后任务会换变体轨道重新生成，确认继续？", { danger: true, okText: "退回重做" });
        if (!ok) return;
        await ws.reviewTask(task.id, { result: "reject" });
        toast("已退回重做");
      } else if (action === "retry") {
        await ws.retryTask(task.id);
        toast("已重新排队", "ok");
      } else if (action === "cancel") {
        const ok = await confirmAction("确认取消该任务？", { danger: true, okText: "取消任务" });
        if (!ok) return;
        await ws.cancelTask(task.id);
        toast("任务已取消");
      } else if (action === "publish" || action === "publish-protocol") {
        const channel = action === "publish-protocol" ? "protocol" : "rpa";
        const result = await ws.publishTask(task.id, { channel });
        toast(result.message || "已提交发布", "ok");
      } else if (action === "save-copy") {
        const payload = {
          caption: document.getElementById("detail-caption").value,
          tags: document.getElementById("detail-tags").value,
        };
        const titleInput = document.getElementById("detail-title");
        if (titleInput) payload.title = titleInput.value;
        const linkedInput = document.getElementById("detail-linked");
        if (linkedInput) payload.product_ids = linkedInput.value;
        await ws.updateTask(task.id, payload);
        toast("内容已保存", "ok");
      } else if (action === "regen-copy") {
        const formSelect = document.getElementById("detail-form");
        const result = await ws.taskCopy(task.id, { form: formSelect ? formSelect.value : undefined });
        toast(result.problems?.length ? `已生成，但有 ${result.problems.length} 个待确认项` : "已按商品重新生成", "ok");
      } else if (action === "content-dry" || action === "content-publish") {
        const dryRun = action === "content-dry";
        if (!dryRun) {
          const ok = window.confirm("确认真实发布？\n\n会在「光合」正式提交这条图文："
            + "图片、标题、正文、话题、关联商品、创作者声明都会按当前内容提交，发布后对外可见。");
          if (!ok) return;
        }
        const formSelect = document.getElementById("detail-form");
        const result = await ws.taskContentPublish(task.id, {
          dry_run: dryRun,
          form: formSelect ? formSelect.value : undefined,
        });
        toast(result.message || (dryRun ? "已排队自检填充" : "已排队发布"), "ok");
      } else if (action === "jimeng-approve") {
        await ws.jimengApprove(task.id, { points: Number(button.dataset.points), quote_id: task.jimeng?.quote_id });
        toast("积分上限已确认", "ok");
      } else if (action === "jimeng-recheck") {
        const result = await ws.jimengRecheck(task.id);
        toast(result.message || "已回查");
      }
      await refresh();
    } catch (error) {
      toast(error.message || "操作失败", "err");
    } finally {
      button.disabled = false;
    }
  };
}
