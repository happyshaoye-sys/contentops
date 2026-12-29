// 系统设置：阈值与预算、店铺与授权、即梦/方舟生成通道、发布服务与扩展接入。
import { ws } from "../api.js";
import { chip, esc, field, fmt, guard, notice, table, toast } from "../ui.js";

const VIEW = "settings";
// 协议层发布渠道来自 workflow.CHANNELS，与后端保持一致。
const PUBLISH_LABEL = { guanghe: "光合视频", soutui: "搜推单品素材", basic: "千牛基础素材 · 视频" };
const LEVEL_CLASS = { L1: "pass", L2: "pass", L3: "warn", L4: "plain" };

// key / 中文名 / 说明 / 类型：int 走整型，float 走小数。
const SETTING_FIELDS = [
  ["daily_target", "每日产出目标", "整店每日成片目标条数，用于总览达标率", "int"],
  ["product_daily_safe", "单商品单位置安全线", "达到该条数仍放行，但会提示接近上限", "int"],
  ["product_daily_cap", "单商品单位置硬上限", "超过即阻断发布，避免同商品刷量", "int"],
  ["dedupe_warn", "查重预警阈值", "0–1，画面与文案综合重复率超过该值进入人工检查", "float"],
  ["dedupe_block", "查重拦截阈值", "0–1，超过该值直接拦截，不进入发布", "float"],
  ["dedupe_frames", "查重抽帧数", "每条成片参与比对的帧数，越多越严格也越慢", "int"],
  ["max_retry", "生成重试上限", "同一任务失败后最多重试次数", "int"],
  ["daily_budget", "单日模型成本上限（元）", "达到上限后停止调用即梦与方舟，模板剪辑不受影响", "float"],
  ["render_height", "默认输出高度（px）", "主图 3:4 默认 1080×1440 的高度基准", "int"],
  ["render_fps", "默认输出帧率", "成片输出帧率，24 为标准值", "int"],
  ["shop_switch_budget", "店铺每小时切换上限", "超过后店铺自动挂起，需人工解除；任务级仍只允许切换 1 次", "int"],
  ["rpa_heartbeat_timeout", "扩展心跳超时（秒）", "超过该时长未收到心跳即判定 RPA 通道离线", "int"],
  ["publish_daily_cap", "单商品每日发布上限", "同商品跨位置每日发布条数上限", "int"],
  ["opportunity_daily_quota", "商机每日提报配额", "商机发现模块每日可提报条数", "int"],
  ["opportunity_per_trend", "每商机默认提报件数", "未逐行手填时的默认件数；页面现在按每行可提报件数预填，可手改", "int"],
  ["opportunity_batch_max", "单批最多提报件数", "平台接口单批上限 50 件，一批累计不超过该值", "int"],
  ["opportunity_auto", "商机自动提报开关", "1=每天自动读 200 个趋势并提交「候选」商机，0=关闭；失败/需人工核对不会自动重提", "int"],
  ["opportunity_auto_hour", "商机自动提报时间（北京时间，整点）", "0–23，例如 9 = 每天 09:00；到点自动读一次清单，读完自动排候选", "int"],
  ["follow_cooldown_days", "关注触达冷却天数", "同一人群在该天数内不重复触达", "int"],
  ["flywheel_min_gmv", "图文飞轮 GMV 门槛（元）", "滚动窗口内 GMV 超过该值的商品才排图，默认 500", "float"],
  ["flywheel_gmv_days", "图文飞轮 GMV 滚动天数", "1 = 只看当天；7 = 近 7 日累计（默认）", "int"],
  ["buyershow_copy_wait", "素材大师文案等待预算（秒）", "到点没回就用本地稿补齐缺的几套，10–180 秒；默认 45", "int"],
];

const wired = new WeakSet();
let cache = {
  settings: {},
  shops: [],
  jimeng: {},
  publishers: {},
  seedance: {},
  catalog: {},
  credentials: {},
  channels: [],
  source_levels: [],
  topic: {},
};
let handler = null;

export async function render(root, ctx) {
  const [data, topic] = await Promise.all([
    ws.settings(), ws.guangheTopic().catch(() => ({ topic: "", has_topic: false })),
  ]);
  if (!root.isConnected) return;
  cache = {
    settings: data.settings || {},
    shops: data.shops || [],
    jimeng: data.jimeng || {},
    publishers: data.publishers || {},
    seedance: data.seedance || {},
    catalog: data.catalog || {},
    credentials: data.credentials || {},
    channels: data.channels || [],
    source_levels: data.source_levels || [],
    topic: topic || {},
  };
  paint(root);
  handler = (action, target) => act(action, target, ctx, root);
  if (!wired.has(root)) {
    wired.add(root);
    guard(root, (action, target, event) => {
      if (root.querySelector("[data-view]")?.dataset.view !== VIEW) return undefined;
      return handler ? handler(action, target, event) : undefined;
    });
  }
}

function paint(root) {
  const { settings, shops, jimeng, publishers, seedance, catalog, credentials, channels,
    source_levels, topic } = cache;

  root.innerHTML = `
    <span hidden data-view="${VIEW}"></span>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>阈值与预算</h3>
          <p>影响查重、发布频控、通道切换与模型成本</p>
        </div>
        <button class="btn btn-primary btn-sm" type="button" data-act="save-settings">保存</button>
      </div>
      <div class="card-body">
        <div class="field-row three">
          ${SETTING_FIELDS.slice(0, 9).map(([key, label, hint, type]) => numberField(key, label, hint, type, settings)).join("")}
        </div>
        <div class="field-row three mt-8">
          ${SETTING_FIELDS.slice(9).map(([key, label, hint, type]) => numberField(key, label, hint, type, settings)).join("")}
          ${field("查重通过后放行方式",
            `<select id="set-auto_approve">
              <option value="1" ${Number(settings.auto_approve) === 1 ? "selected" : ""}>预检通过自动进入待发布</option>
              <option value="0" ${Number(settings.auto_approve) === 0 ? "selected" : ""}>100% 人工抽检</option>
            </select>`,
            "关闭自动放行后，每条成片都要人工确认才会进入待发布")}
          ${field("通过后是否自动排队发布",
            `<select id="set-auto_publish">
              <option value="0" ${Number(settings.auto_publish) === 0 ? "selected" : ""}>不自动，留在待发布由人工提交</option>
              <option value="1" ${Number(settings.auto_publish) === 1 ? "selected" : ""}>自动排队（仅主图/逛逛）</option>
            </select>`,
            "自动排队仍受频控与通道状态机约束；扩展未连接时会等在队列里")}
          ${field("允许自动发布的内容位置",
            `<input id="set-autopublish_positions" type="text" value="${esc(settings.autopublish_positions || "main,guangguang")}" placeholder="main,guangguang">`,
            "英文逗号分隔。微详情/详情页/订阅目前只有发布包，不会被自动排队")}
        </div>
      </div>
      <div class="card-foot">保存后立即生效；成本与频控按本地时区的自然日统计。</div>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>店铺与授权</h3>
          <p>店铺是任务、通道与准入的主键，登记后自动初始化三条通道与六项准入</p>
        </div>
      </div>
      ${table([
        { label: "店铺标识", render: (row) => `<span class="mono">${esc(row.shop_id)}</span>` },
        { label: "店铺名称", render: (row) => `<span class="strong">${esc(row.label)}</span>` },
        { label: "平台店铺 ID", render: (row) => (row.platform_shop_id ? `<span class="mono">${esc(row.platform_shop_id)}</span>` : '<span class="dim">—</span>') },
        { label: "款号映射", align: "right", render: (row) => `${fmt.n(row.mappings)} 条` },
        { label: "淘宝读取授权", render: (row) => (credentials[row.shop_id] ? chip("pass", "已配置") : chip("block", "未配置")) },
        { label: "登记时间", render: (row) => `<span class="dim">${esc(fmt.time(row.created_at))}</span>` },
      ], shops, { empty: "还没有登记店铺。先在下方填写店铺标识与名称登记。" })}
      <div class="card-body">
        ${notice(`淘宝开放平台读取授权通过环境变量注入：<span class="mono">CONTENT_SHOP_&lt;店铺标识&gt;_TAOBAO_APP_KEY / _TAOBAO_APP_SECRET / _TAOBAO_SESSION</span>（本机默认店铺 <span class="mono">local</span> 直接使用 <span class="mono">TAOBAO_APP_KEY / TAOBAO_APP_SECRET / TAOBAO_SESSION</span>）。授权未配置时只能走页面采集 L3 与人工补充 L4，修改环境变量后需重启中台。`, "warn")}

        <div class="section-label mt-12">登记店铺</div>
        <div class="field-row three">
          <label class="field">店铺标识
            <input id="shop-id" type="text" maxlength="32" placeholder="小写字母开头，如 jituan_main">
            <small>仅小写字母、数字与下划线，登记后不可修改</small>
          </label>
          <label class="field">店铺名称
            <input id="shop-label" type="text" maxlength="60" placeholder="如 集团旗舰店">
          </label>
          <label class="field">平台店铺 ID
            <input id="shop-platform" type="text" maxlength="32" placeholder="选填，天猫/淘宝店铺数字 ID">
          </label>
        </div>
        <div class="field-row mt-8">
          <label class="field">备注
            <input id="shop-note" type="text" maxlength="200" placeholder="选填，如 集团店 · 主力店铺">
          </label>
          <label class="field">操作
            <div class="inline-actions"><button class="btn btn-primary btn-sm" type="button" data-act="add-shop">登记店铺</button></div>
            <small>登记后请在准入检查里逐项留证，未通过不进入开发排期</small>
          </label>
        </div>

        <div class="section-label mt-12">导入款号映射</div>
        <div class="field-row">
          <label class="field">目标店铺
            <select id="map-shop">
              ${shops.map((row) => `<option value="${esc(row.shop_id)}">${esc(row.label)}（${esc(row.shop_id)}）</option>`).join("") || '<option value="local">本机默认店铺</option>'}
            </select>
          </label>
          <label class="field">CSV 内容
            <textarea id="map-csv" rows="4" maxlength="20000">item_id,style_code</textarea>
            <small>两列 CSV，表头固定 item_id,style_code；一次 1–500 条，重复商品以最新款号为准</small>
          </label>
        </div>
        <div class="inline-actions mt-8">
          <button class="btn btn-sm" type="button" data-act="import-mappings">导入映射</button>
          <span class="pill-note">主键为 item_id + style_code + position_type，缺映射的商品不会建单</span>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>视频生成通道</h3>
          <p>即梦图生视频与火山方舟 Seedance，密钥只写入本机，不回显</p>
        </div>
      </div>
      <div class="card-body">
        <div class="section-label">即梦图生视频</div>
        <dl class="kv mt-8">
          <dt>CLI</dt><dd>${jimeng.installed ? chip("pass", "已安装") : chip("block", "未安装")}</dd>
          <dt>连接状态</dt><dd>${jimeng.ready ? chip("pass", "已验证") : chip("warn", "待验证")}</dd>
          <dt>画布</dt><dd>${jimeng.canvas_id ? `<span class="mono">${esc(jimeng.canvas_id)}</span>` : '<span class="dim">未保存</span>'}</dd>
          <dt>模型</dt><dd>${jimeng.model_id ? `<span class="mono">${esc(jimeng.model_id)}</span>` : '<span class="dim">未保存</span>'}</dd>
          <dt>说明</dt><dd class="hint">${esc(jimeng.reason || "—")}</dd>
        </dl>
        <div class="field-row mt-8">
          <label class="field">画布
            <select id="jimeng-canvas">
              ${jimeng.canvas_id ? `<option value="${esc(jimeng.canvas_id)}" selected>${esc(jimeng.canvas_id)}</option>` : '<option value="">未读取</option>'}
            </select>
            <small>点「读取画布与模型」从当前即梦账号拉取可编辑画布</small>
          </label>
          <label class="field">图生视频模型
            <select id="jimeng-model">
              ${jimeng.model_id ? `<option value="${esc(jimeng.model_id)}" selected>${esc(jimeng.model_id)}</option>` : '<option value="">未读取</option>'}
            </select>
            <small>只列出支持首帧图生视频的模型</small>
          </label>
        </div>
        <div class="inline-actions mt-8">
          <button class="btn btn-sm" type="button" data-act="jimeng-discover">读取画布与模型</button>
          <button class="btn btn-sm" type="button" data-act="jimeng-save">保存</button>
          <button class="btn btn-sm" type="button" data-act="jimeng-verify">验证连接</button>
        </div>

        <div class="section-label mt-12">火山方舟 Seedance</div>
        <div class="kpi-foot mt-8">
          ${seedance.enabled ? chip("pass", "已启用") : chip("plain", "未启用")}
          ${seedance.configurable ? chip("pass", "可写入本机配置") : chip("warn", "当前环境无法加密写入")}
        </div>
        <div class="field-row mt-8">
          <label class="field">API Key
            <input id="seedance-key" type="password" autocomplete="off" placeholder="不显示已保存值，需重新填写">
            <small>加密写入本机凭据文件，界面不回显</small>
          </label>
          <label class="field">模型 ID / 推理接入点 ID
            <input id="seedance-model" type="text" maxlength="128" placeholder="如 ep-20240101-xxxx">
          </label>
        </div>
        <div class="inline-actions mt-8">
          <button class="btn btn-sm" type="button" data-act="seedance-save">保存方舟配置</button>
          <span class="pill-note">素材目录已收录 ${fmt.n(catalog.count)} 个商品${catalog.sample ? `，例如 ${esc(catalog.sample)}` : ""}</span>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>发布服务（协议层）</h3>
          <p>协议层发布与回查接口，当前对光合视频渠道生效</p>
        </div>
      </div>
      ${table([
        { label: "发布渠道", render: (row) => `<span class="strong">${esc(PUBLISH_LABEL[row.code] || row.code)}</span><div class="hint mono">${esc(row.code)}</div>` },
        { label: "协议层服务", render: (row) => (row.configured ? chip("pass", "已配置") : chip("block", "未配置")) },
        { label: "说明", render: (row) => `<span class="hint">${row.code === "guanghe" ? "发布与回查走 HTTPS 服务，填写下方地址与令牌后立即启用" : "该渠道走页面自动化（RPA）提交，无需协议层服务"}</span>` },
      ], Object.entries(publishers).map(([code, configured]) => ({ code, configured })), {
        empty: "尚未返回发布渠道列表。",
      })}
      <div class="card-body">
        <div class="field-row three">
          <label class="field">发布接口地址
            <input id="pub-url" type="text" maxlength="300" placeholder="https://...">
            <small>必须是 HTTPS，用于提交成片</small>
          </label>
          <label class="field">回查接口地址
            <input id="pub-status" type="text" maxlength="300" placeholder="https://...（选填）">
            <small>用于回查提交结果与回执</small>
          </label>
          <label class="field">访问令牌
            <input id="pub-token" type="password" autocomplete="off" placeholder="不显示已保存值，需重新填写">
            <small>加密写入本机，界面不回显</small>
          </label>
        </div>
        <div class="inline-actions mt-8">
          <button class="btn btn-primary btn-sm" type="button" data-act="publisher-save">保存发布服务</button>
          <span class="pill-note">未配置协议层时，发布中心只会使用页面自动化（RPA）通道</span>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>光合话题活动</h3>
          <p>光合发图文 / 发视频时自动挂的官方话题</p>
        </div>
        <div>${topic.has_topic ? chip("pass", "已设置") : chip("block", "未设置（跳过）")}</div>
      </div>
      <div class="card-body">
        <div class="field-row">
          <label class="field">话题名
            <input id="gh-topic" type="text" maxlength="40" value="${esc(topic.topic || "")}"
                   placeholder="例如 秋冬时髦新穿搭">
            <small>必须是平台「话题选择」里真实存在的官方话题名；留空则发布时跳过选话题</small>
          </label>
        </div>
        <div class="inline-actions mt-8">
          <button class="btn btn-primary btn-sm" type="button" data-act="guanghe-topic-save">保存话题</button>
          <button class="btn btn-sm" type="button" data-act="guanghe-topic-clear">清空（不挂话题）</button>
          <span class="pill-note">当前：${topic.has_topic ? esc(topic.topic) : "未设置"}</span>
        </div>
        <p class="hint mt-8">发布时的流程：点「点击添加话题」→ 搜索该话题 → 点结果行 → 确认提交。
          找不到只记一步失败（<span class="mono">ok=false</span>），<strong>不会阻断发布</strong>。
          话题名要去平台「话题选择」弹层里抄——中台读不到官方列表（要读列表得改扩展）。</p>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>扩展与接入</h3>
          <p>页面自动化（RPA）通道依赖集团店浏览器中的本地扩展</p>
        </div>
      </div>
      <div class="card-body">
        ${notice(`在集团店浏览器安装扩展：打开 <span class="mono">chrome://extensions</span> → 右上角开启「开发者模式」→「加载已解压的扩展程序」→ 选择项目下的 <span class="mono">product-page-extension</span> 目录，并保持淘宝/天猫后台已登录。`)}
        <div class="notice mt-8">扩展会把采集到的素材（L3 页面采集）与发布回执回传本机 <span class="mono">http://127.0.0.1:18765</span>；心跳断开超过设定秒数即判定 RPA 离线，发布任务排队等待。</div>
        <div class="grid cols-2 mt-12">
          ${table([
            { label: "执行通道", render: (row) => `<span class="strong">${esc(row.label)}</span>` },
            { label: "编码", render: (row) => `<span class="mono">${esc(row.code)}</span>` },
          ], channels, { empty: "尚未返回通道定义。" })}
          ${table([
            { label: "素材来源级别", render: (row) => `${chip(LEVEL_CLASS[row.code] || "plain", row.code)} ${esc(row.label)}` },
          ], source_levels, { empty: "尚未返回素材来源级别。" })}
        </div>
      </div>
    </div>
  `;
}

function numberField(key, label, hint, type, settings) {
  const value = settings[key];
  const control = `<input id="set-${key}" type="number" min="0" step="${type === "float" ? "0.01" : "1"}"
    value="${value == null ? "" : esc(value)}">`;
  return field(label, control, hint);
}

function fillJimengPickers(root, data) {
  const canvas = root.querySelector("#jimeng-canvas");
  const model = root.querySelector("#jimeng-model");
  const canvases = data.canvases || [];
  const models = data.models || [];
  if (canvas) {
    canvas.innerHTML = canvases.length
      ? canvases.map((row) => `<option value="${esc(row.id)}" ${row.id === data.suggested_canvas_id ? "selected" : ""}>${esc(row.name)}（${esc(row.id)}）</option>`).join("")
      : '<option value="">无可用画布</option>';
  }
  if (model) {
    model.innerHTML = models.length
      ? models.map((row) => `<option value="${esc(row.id)}" ${row.id === data.suggested_model_id ? "selected" : ""}>${esc(row.name)}（${esc(row.id)}）</option>`).join("")
      : '<option value="">无可用模型</option>';
  }
}

async function act(action, target, ctx, root) {
  const value = (id) => (root.querySelector(`#${id}`)?.value || "").trim();

  if (action === "save-settings") {
    const payload = {};
    for (const [key, label, , type] of SETTING_FIELDS) {
      const raw = value(`set-${key}`);
      if (!raw) {
        toast(`${label}不能为空`, "warn");
        return;
      }
      const number = Number(raw);
      if (!Number.isFinite(number) || number < 0) {
        toast(`${label}必须是非负数字`, "warn");
        return;
      }
      payload[key] = type === "int" ? Math.trunc(number) : number;
    }
    payload.auto_approve = Number(value("set-auto_approve") || 0) ? 1 : 0;
    payload.auto_publish = Number(value("set-auto_publish") || 0) ? 1 : 0;
    const positions = value("set-autopublish_positions") || "main,guangguang";
    const allowed = positions.split(",").map((item) => item.trim()).filter(Boolean);
    const valid = ["main", "guangguang", "micro_detail", "detail", "subscription"];
    if (allowed.some((item) => !valid.includes(item))) {
      toast(`自动发布位置只能填 ${valid.join(" / ")}`, "warn");
      return;
    }
    payload.autopublish_positions = allowed.join(",");
    if (payload.product_daily_safe > payload.product_daily_cap) {
      toast("单商品安全线不能大于硬上限", "warn");
      return;
    }
    if (payload.dedupe_warn > payload.dedupe_block) {
      toast("查重预警阈值不能大于拦截阈值", "warn");
      return;
    }
    if (![0, 1].includes(payload.opportunity_auto)) {
      toast("商机自动提报开关只能是 0 或 1", "warn");
      return;
    }
    if (payload.opportunity_auto_hour > 23) {
      toast("商机自动提报时间必须是 0–23 的整点", "warn");
      return;
    }
    await ws.saveSettings(payload);
    toast("设置已保存", "ok");
    await ctx.reload();
    return;
  }

  if (action === "add-shop") {
    const shopId = value("shop-id");
    const label = value("shop-label");
    if (!/^[a-z][a-z0-9_]{0,31}$/.test(shopId)) {
      toast("店铺标识需小写字母开头，仅含小写字母、数字与下划线", "warn");
      return;
    }
    if (!label || label.length > 60) {
      toast("店铺名称需 1–60 字", "warn");
      return;
    }
    await ws.addShop({
      shop_id: shopId,
      label,
      platform_shop_id: value("shop-platform"),
      note: value("shop-note"),
    });
    toast(`店铺 ${label} 已登记`, "ok");
    await ctx.reload();
    return;
  }

  if (action === "import-mappings") {
    const shop = value("map-shop") || "local";
    const csv = root.querySelector("#map-csv")?.value.trim() || "";
    const lines = csv.split(/\r?\n/).filter((line) => line.trim());
    if (lines.length < 2) {
      toast("请粘贴至少一条 item_id,style_code 映射", "warn");
      return;
    }
    if (!/^item_id\s*,\s*style_code$/i.test(lines[0].trim())) {
      toast("CSV 表头应为 item_id,style_code", "warn");
      return;
    }
    const result = await ws.importMappings(shop, csv);
    toast(`已导入 ${fmt.n(result.imported)} 条款号映射`, "ok");
    await ctx.reload();
    return;
  }

  if (action === "jimeng-discover") {
    const result = await ws.jimengDiscover();
    fillJimengPickers(root, result);
    toast(`读取到 ${fmt.n((result.canvases || []).length)} 个画布、${fmt.n((result.models || []).length)} 个可用模型，确认后请保存`, "ok");
    return;
  }

  if (action === "jimeng-save") {
    const canvasId = value("jimeng-canvas");
    const modelId = value("jimeng-model");
    if (!canvasId || !modelId) {
      toast("请先读取并选择画布与图生视频模型", "warn");
      return;
    }
    await ws.jimengSave({ canvas_id: canvasId, model_id: modelId });
    toast("即梦配置已保存，请点「验证连接」确认账号与画布权限", "ok");
    await ctx.reload();
    return;
  }

  if (action === "jimeng-verify") {
    const result = await ws.jimengVerify();
    const state = result.jimeng || {};
    toast(state.reason || "验证完成", state.ready ? "ok" : "warn");
    await ctx.reload();
    return;
  }

  if (action === "seedance-save") {
    const apiKey = value("seedance-key");
    const model = value("seedance-model");
    if (apiKey.length < 8) {
      toast("请填写火山方舟 API Key", "warn");
      return;
    }
    if (!model) {
      toast("请填写已开通的模型 ID 或推理接入点 ID", "warn");
      return;
    }
    await ws.seedanceSave({ api_key: apiKey, model });
    toast("方舟 Seedance 配置已保存", "ok");
    await ctx.reload();
    return;
  }

  if (action === "guanghe-topic-save") {
    const next = value("gh-topic").trim();
    try {
      const result = await ws.setGuangheTopic({ topic: next });
      toast(result.message || "话题已保存", "ok");
      await ctx.reload();
    } catch (error) {
      toast(error.message || "保存失败", "err");
    }
    return;
  }
  if (action === "guanghe-topic-clear") {
    try {
      const result = await ws.setGuangheTopic({ topic: "" });
      toast(result.message || "已清空，发布时跳过选话题", "ok");
      await ctx.reload();
    } catch (error) {
      toast(error.message || "清空失败", "err");
    }
    return;
  }
  if (action === "publisher-save") {
    const publishUrl = value("pub-url");
    const statusUrl = value("pub-status");
    if (!/^https:\/\//i.test(publishUrl)) {
      toast("发布接口地址必须以 https:// 开头", "warn");
      return;
    }
    if (statusUrl && !/^https:\/\//i.test(statusUrl)) {
      toast("回查接口地址必须以 https:// 开头", "warn");
      return;
    }
    const result = await ws.publisherSave({ publish_url: publishUrl, status_url: statusUrl, token: value("pub-token") });
    toast(result.configured ? "发布服务已保存并启用" : "发布服务已保存", "ok");
    await ctx.reload();
  }
}
