"use strict";

// 中台执行端后台：心跳、RPA 队列领取与执行、素材回传、回执上报。
import {collectProductPage} from "./extractor.js";
import {pageOpportunityApi} from "./page_api.js";
import {listOpportunities, itemsOf, reportItems, quotaOf, mtopRequest} from "./mtop.js";
import {compareVersions as compareVersionsImpl, shouldAutoReload} from "./version.js";
import {MAIN_VIDEO_CAPACITY, readMainVideoSlot, finishMainVideoFileUpload, selectUploadedMainVideo} from "./main-video.js";

const DEFAULTS = {
  serverUrl: "http://127.0.0.1:18765",
  shopId: "basichouse_jituan",
  autoSubmit: false,
  autoRun: true,
};
const CHANNEL_ORIGINS = {
  guanghe: "https://creator.guanghe.taobao.com/page/unify/creation-tool/batch-publish",
  basic: "https://qn.taobao.com/home.htm/material-center/material-management?tab=basic",
  soutui: "https://qn.taobao.com/home.htm/material-center/material-management?tab=recommend",
};
// 各模块的真实功能页（不是商家中心首页）——改版时只需要改这一处
const PAGE_URLS = {
  opportunity: "https://myseller.taobao.com/home.htm/trend-product-operation/home",
  newproduct: "https://qn.taobao.com/home.htm/new-product-operation/home?firstTab=grow&secondTab=await",
  guanghe: "https://creator.guanghe.taobao.com/page/unify/creation-tool/batch-publish",
  basic: "https://qn.taobao.com/home.htm/material-center/material-management?tab=basic",
  soutui: "https://qn.taobao.com/home.htm/material-center/material-management?tab=recommend",
};
const BATCH_URLS = {
  opportunity_discover: PAGE_URLS.opportunity,
  newproduct_discover: PAGE_URLS.newproduct,
  opportunity_submit: PAGE_URLS.opportunity,
  newproduct_enroll: PAGE_URLS.newproduct,
};
const PROBE_URLS = {
  opportunity: PAGE_URLS.opportunity,
  newproduct: PAGE_URLS.newproduct,
  soutui: PAGE_URLS.soutui,
  content: PAGE_URLS.guanghe,
  follow: PAGE_URLS.soutui,
};
const LOG_LIMIT = 60;
let pendingReload = "";
let lastHeartbeat = 0;

/* 业务分道（2026-12-12）：
 * - image：生图批次（主要靠中台接口，不驱动浏览器）
 * - video：所有"驱动浏览器"的发布动作（主图视频位 / 搜推 / 光合）
 *
 * ⚠️ 视频各坑位**不能**再细分并发：2026-12-12 实测，两条页面驱动任务同时跑会抢
 * 焦点与前台标签（回执里出现 聚焦=false），搜推流程直接报「没找到发布素材按钮」，
 * 而这条流程此前 906 次成功。所以视频侧保持单通道串行，只让「生图 ↔ 视频」并行。
 */
const LANE_ACTIONS = {
  video: ["attach_basic_video", "reference_material", "itemvideo_sync",
    "content_publish", "soutui_video", "soutui_image"],
};
const VIDEO_LANE_NAMES = Object.keys(LANE_ACTIONS);
const VIDEO_LANE_ACTIONS = new Set(VIDEO_LANE_NAMES.flatMap((name) => LANE_ACTIONS[name]));
const laneOfAction = (action) => (VIDEO_LANE_ACTIONS.has(String(action || "")) ? "video" : "image");
const LANES = {
  image: {running: false, since: 0, lastPoll: 0},
  video: {running: false, since: 0, lastPoll: 0},
};
// 各通道正在跑的商品（跨通道互斥用）
const IN_FLIGHT_PRODUCTS = new Map(); // lane -> productId
const otherProducts = (lane) => [...IN_FLIGHT_PRODUCTS.entries()]
  .filter(([name]) => name !== lane).map(([, product]) => product).filter(Boolean);
// 兼容旧代码里对 running / lastPoll 的引用（弹窗状态展示等）
const runningState = () => Object.values(LANES).some((state) => state.running);
let running = false;
let runningSince = 0;
let lastPoll = 0;

const log = [];

function remember(entry) {
  log.unshift({at: new Date().toISOString(), ...entry});
  log.length = Math.min(log.length, LOG_LIMIT);
  chrome.storage.local.set({log});
}

async function settings() {
  const stored = await chrome.storage.local.get(DEFAULTS);
  return {...DEFAULTS, ...stored};
}

async function saveSettings(patch) {
  await chrome.storage.local.set(patch);
  return settings();
}

function server(settingsValue, path) {
  return `${String(settingsValue.serverUrl).replace(/\/+$/, "")}${path}`;
}

async function request(settingsValue, path, options = {}) {
  const response = await fetch(server(settingsValue, path), {
    headers: {"Content-Type": "application/json"},
    ...options,
  });
  const text = await response.text();
  let payload = {};
  try { payload = text ? JSON.parse(text) : {}; } catch { payload = {error: text.slice(0, 200)}; }
  if (!response.ok) throw Object.assign(new Error(payload.error || `HTTP ${response.status}`), {status: response.status});
  return payload;
}

async function heartbeat() {
  const config = await settings();
  const version = chrome.runtime.getManifest().version;
  try {
    const payload = await request(config, "/api/rpa/heartbeat", {
      method: "POST",
      body: JSON.stringify({
        client: "chrome-extension",
        shop_id: config.shopId,
        version,
      }),
    });
    lastHeartbeat = Date.now();
    await chrome.storage.local.set({
      connection: {ok: true, at: lastHeartbeat, shops: payload.shops || [], version},
    });
    chrome.action.setBadgeText({text: payload.queued ? String(payload.queued) : ""});
    chrome.action.setBadgeBackgroundColor({color: "#4f46e5"});
    // 中台期望版本比本地新 → 自动重载扩展，省掉人工点「刷新」（带冷却，避免版本对不上时来回重载）
    const expected = String(payload.expected_version || "").trim();
    const store = await chrome.storage.local.get("autoReload");
    const lastReloadAt = Number((store.autoReload || {}).at || 0);
    if (shouldAutoReload({expected, current: version, lastReloadAt})) {
      if (!runningState()) {
        await chrome.storage.local.set({autoReload: {at: Date.now(), from: version, to: expected}});
        chrome.runtime.reload();
      } else {
        pendingReload = expected;
      }
    } else if (pendingReload && !runningState()) {
      pendingReload = "";
      chrome.runtime.reload();
    }
    return true;
  } catch (error) {
    await chrome.storage.local.set({connection: {ok: false, at: Date.now(), error: String(error.message)}});
    chrome.action.setBadgeText({text: "!"});
    chrome.action.setBadgeBackgroundColor({color: "#dc2626"});
    return false;
  }
}

function waitForTab(tabId, timeout = 30000) {
  return new Promise((resolve, reject) => {
    const deadline = Date.now() + timeout;
    const check = async () => {
      const tab = await chrome.tabs.get(tabId).catch(() => null);
      if (!tab) return reject(new Error("发布页标签已关闭"));
      if (tab.status === "complete") return resolve(tab);
      if (Date.now() > deadline) return resolve(tab);
      setTimeout(check, 400);
    };
    check();
  });
}

function samePath(currentUrl, targetUrl) {
  try {
    const current = new URL(currentUrl);
    const target = new URL(targetUrl);
    if (current.origin !== target.origin) return false;
    if (current.pathname !== target.pathname) return false;
    const targetTab = target.searchParams.get("tab");
    return !targetTab || current.searchParams.get("tab") === targetTab;
  } catch {
    return false;
  }
}

/** 复用同一个「素材中心」标签页，避免每条任务都新开页（用户 2026-12-12 要求）。
 *
 *  上传必须借页面能力（阿里云上传 SDK 的授权在页面里），但页面可以只有**一个**：
 *  每次把同一个标签导航回素材中心 = 干净状态，跑完不关，下一条接着用。
 */
const MATERIAL_TAB_KEY = "materialTabId";
async function ensureMaterialTab(url) {
  const store = await chrome.storage.local.get(MATERIAL_TAB_KEY).catch(() => ({}));
  const wanted = Number(store[MATERIAL_TAB_KEY] || 0);
  if (wanted) {
    const tab = await chrome.tabs.get(wanted).catch(() => null);
    if (tab && tab.id) {
      // 命中就把它导航回素材中心（相当于刷新成干净页），不新建标签
      await chrome.tabs.update(tab.id, {url, active: true}).catch(() => {});
      return tab;
    }
  }
  const tab = await chrome.tabs.create({url, active: true});
  if (tab.id) await chrome.storage.local.set({[MATERIAL_TAB_KEY]: tab.id}).catch(() => {});
  return tab;
}

async function ensureTab(url) {
  const origin = new URL(url).origin;
  const tabs = await chrome.tabs.query({});
  // 同源但是首页（例如商家中心 home.htm）不算命中，必须落到具体功能页
  const exact = tabs.find((tab) => tab.url && samePath(tab.url, url));
  if (exact) {
    await chrome.tabs.update(exact.id, {active: true});
    return chrome.tabs.get(exact.id);
  }
  const sameOrigin = tabs.find((tab) => tab.url && tab.url.startsWith(origin));
  if (sameOrigin) {
    await chrome.tabs.update(sameOrigin.id, {url, active: true});
    return waitForTab(sameOrigin.id);
  }
  const tab = await chrome.tabs.create({url, active: true});
  return waitForTab(tab.id);
}

async function send(tabId, type, payload = {}, timeoutMs = 0) {
  // 内容脚本可能被导航/重载打断，消息会永远不返回——加超时，避免 running 卡死后再也不领任务
  const limit = timeoutMs || (type === "discoverTrends" || type === "probeSubmitFlow" ? 8 * 60 * 1000 : 3 * 60 * 1000);
  let lastError = null;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try {
      const response = await Promise.race([
        chrome.tabs.sendMessage(tabId, {type, payload}),
        sleep(limit).then(() => ({ok: false, error: `页面执行器超时（${Math.round(limit / 1000)} 秒无响应）`})),
      ]);
      if (response?.ok) return response.result;
      lastError = new Error(response?.error || "页面执行器未响应");
    } catch (error) {
      lastError = error;
      // 内容脚本可能尚未注入，直接注入一次后重试。
      await chrome.scripting.executeScript({target: {tabId}, files: ["rpa_agent.js"]}).catch(() => {});
    }
    await new Promise((resolve) => setTimeout(resolve, 700));
  }
  throw lastError || new Error("页面执行器未响应");
}

async function toDataUrl(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`无法取回成片（HTTP ${response.status}）`);
  const buffer = new Uint8Array(await response.arrayBuffer());
  let binary = "";
  const chunk = 0x8000;
  for (let index = 0; index < buffer.length; index += chunk) {
    binary += String.fromCharCode.apply(null, buffer.subarray(index, index + chunk));
  }
  return `data:application/octet-stream;base64,${btoa(binary)}`;
}

/** 抓当前调试标签页的截图并回传中台（排查页面用，落 data/_shots）。 */
async function snapShot(config, target, label) {
  try {
    const shot = await chrome.debugger.sendCommand(target, "Page.captureScreenshot", {format: "png"});
    if (!shot?.data) return "截图为空";
    const saved = await request(config, "/api/content/shot", {
      method: "POST",
      body: JSON.stringify({label, png: shot.data}),
    });
    return saved.path || "已保存";
  } catch (error) {
    return `截图失败：${String(error.message || error).slice(0, 80)}`;
  }
}

async function report(settingsValue, rpaId, result, retries = 0) {
  let accepted = false;
  for (let attempt = 0; ; attempt += 1) {
    try {
      await request(settingsValue, `/api/rpa/${rpaId}/result`, {method: "POST", body: JSON.stringify(result)});
      accepted = true;
      break;
    } catch (error) {
      if (attempt >= retries || (error.status && error.status < 500)) {
        remember({kind: "error", message: `回传失败：${error.message}`});
        break;
      }
      await new Promise(resolve => setTimeout(resolve, 1200 * (attempt + 1)));
    }
  }
  remember({kind: result.state, message: result.message || result.state, task: result.task_id});
  return accepted;
}

/** 纯协议挂位：不弹层、不点卡片、不碰 DOM，直接用 materialId 打
 *  mtop.taobao.seller.content.material.reference。
 *  目的：验证「还在审核中的视频能不能提前落进主图视频位」——审核中的卡在弹层里勾不了，
 *  但这条接口本身不检查卡片可点性，所以是有机会绕过去的。 */
async function runReferenceMaterial(item, config, payload) {
  const materialId = String(payload.material_id || "").trim();
  const business = String(payload.business || "pc_sell_detailfirstvideo");
  const steps = [];
  const step = (name, ok, detail) => steps.push(
    {name, ok: Boolean(ok), detail: String(detail || "").slice(0, 400)});
  if (!/^\d{10,20}$/.test(materialId)) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "bad_material_id",
      message: `material_id 不合法：${materialId || "(空)"}`,
    });
    return;
  }
  const reply = await mtopRequest("mtop.taobao.seller.content.material.reference",
    {materialId: Number(materialId), business}, {timeout: 20000});
  const body = JSON.stringify(reply.result || {});
  step("调用 material.reference", reply.ok,
    `${reply.ret || reply.error || ""}｜${body.slice(0, 300)}`);
  await report(config, item.rpa_id, {
    state: reply.ok ? "ok" : "failed",
    error_type: reply.ok ? "" : "reference_failed",
    message: reply.ok
      ? `协议挂位已提交：materialId=${materialId}｜${reply.ret}`
      : `协议挂位失败：${reply.ret || reply.error || "未知"}｜${body.slice(0, 200)}`,
    facts: {material_id: materialId, business, ret: reply.ret,
      response: body.slice(0, 1200), steps},
  });
}

/** 从抓到的调用里取出 material.reference 带的 materialId（URL 里是 urlencode 过的）。 */
function materialIdFromCalls(calls) {
  for (const row of calls || []) {
    const url = String(row.url || "");
    if (!/material\.reference/i.test(url)) continue;
    let decoded = url;
    try { decoded = decodeURIComponent(url); } catch (error) { /* 保持原样 */ }
    const match = decoded.match(/materialId"?\s*[:="]+(\d{6,20})/) || url.match(/materialId%22%3A(\d{6,20})/);
    if (match) return match[1];
  }
  return "";
}

/** 从抽屉 DOM 上读「类型 X」标签，按出现顺序返回（和视频网格同序）。
 *  平台的 itemvideo.save 要求每条视频都带 videoType（errorCode 303 实测），
 *  而列表接口不给类型，只能从页面上拿。 */
async function readVideoTypesFromDom(tabId) {
  if (!tabId) return [];
  const rows = await chrome.scripting.executeScript({
    target: {tabId, allFrames: true},
    func: () => {
      const found = [];
      for (const node of document.querySelectorAll("*")) {
        const text = String(node.innerText || "").replace(/\s+/g, " ").trim();
        if (!text || text.length > 24) continue;
        const match = text.match(/^类型\s*([\u4e00-\u9fa5]{2,8})$/);
        if (match) found.push(match[1]);
      }
      return found;
    },
  }).catch(() => []);
  // 每个帧各返回一份，同一个弹层可能被多个帧重复渲染（曾读到 9 个类型、实际只有 5 条）。
  // 所以按"每个帧一份列表"返回，由调用方挑长度最接近现有视频数的那份；
  // 不能在帧内按相邻去重——两条连续同类型（如都是穿搭展示）会被误删导致错位。
  return (rows || []).map((row) => row.result || []).filter((list) => list.length > 0);
}

/** 从多帧候选里挑一份和现有视频条数最贴切的类型列表。 */
function pickTypeSequence(lists, expected) {
  if (!lists || !lists.length) return [];
  let best = lists[0];
  let bestScore = Infinity;
  for (const list of lists) {
    const score = Math.abs(list.length - expected);
    if (score < bestScore) { bestScore = score; best = list; }
  }
  return best;
}

/** 点「完成」之后平台才真正建立视频记录：拦 video.upload.complete 之类的响应，
 *  从里面抓**数字 videoId / materialId**（reference 和 itemvideo.save 用的就是它）。
 *  注意别抓成 `quick.video.cover.gen` 返回的任务 id —— 那是封面任务号（踩过）。 */
async function captureCompleteVideoId(tabId, waitMs = 30000) {
  if (!tabId) return {id: "", bodies: []};
  let attached = false;
  const hits = [];
  const onEvent = (source, method, params) => {
    if (source.tabId !== tabId) return;
    if (method !== "Network.responseReceived") return;
    const url = String((params.response || {}).url || "");
    // 「完成」之后平台会发 seller.content.video.publish（真正建视频记录），
    // 数字 videoId 就在它的响应里；顺带也看 upload.complete / material 类接口。
    if (!/seller\.content\.video\.publish|video\.upload\.complete|seller\.content\.material/i.test(url)) return;
    if (hits.length < 20) hits.push({requestId: params.requestId, url: url.slice(0, 200)});
  };
  try {
    await chrome.debugger.attach({tabId}, "1.3");
    attached = true;
    chrome.debugger.onEvent.addListener(onEvent);
    await chrome.debugger.sendCommand({tabId}, "Network.enable");
  } catch (error) {
    attached = false;
  }
  const deadline = Date.now() + waitMs;
  let found = "";
  const bodies = [];
  while (Date.now() < deadline && !found) {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    for (const hit of hits.splice(0)) {
      try {
        const body = await chrome.debugger.sendCommand({tabId}, "Network.getResponseBody",
          {requestId: hit.requestId});
        const text = String((body && body.body) || "");
        if (!text) continue;
        // 原样留一段，字段名一次看清，不再靠猜
        if (bodies.length < 6) bodies.push({url: hit.url, body: text.slice(0, 700)});
        const match = text.match(/"(?:videoId|materialId|contentId|workId|mediaId|itemVideoId)"\s*:\s*"?(\d{10,20})"?/);
        if (match) { found = match[1]; break; }
      } catch (error) { /* 响应体可能已丢 */ }
    }
  }
  try { chrome.debugger.onEvent.removeListener(onEvent); } catch (error) { /* 忽略 */ }
  if (attached) {
    try { await chrome.debugger.detach({tabId}); } catch (error) { /* 已断开 */ }
  }
  return {id: found, bodies};
}

/** 从「视频选择」弹层里那张卡片的 React 数据上挖素材 ID。
 *
 *  审核中的卡勾不动、也没有 reference 请求可抓，但卡片本身在 DOM 里（流程已能识别
 *  「我的成片 审核中」），React props/fiber 里通常带着 videoId / materialId。
 *  拿到它就能直接走协议 save 挂位 —— 审核中也不影响落位。 */
async function videoIdFromCardDom(tabId, wantStem) {
  if (!tabId) return "";
  const rows = await chrome.scripting.executeScript({
    target: {tabId, allFrames: true}, args: [String(wantStem || "")],
    func: (stem) => {
      if (!/video-selector/.test(location.href)) return "";
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const wanted = String(stem || "").toLowerCase().replace(/\s+/g, "").slice(0, 10);
      if (!wanted) return "";
      const cards = [...document.querySelectorAll("div, li")].filter((node) => {
        const text = textOf(node);
        if (!text || text.length > 200) return false;
        return text.toLowerCase().replace(/\s+/g, "").includes(wanted);
      });
      const looseIds = new Set();
      for (const card of cards.slice(0, 6)) {
        let node = card;
        for (let depth = 0; depth < 6 && node; depth += 1, node = node.parentElement) {
          for (const key of Object.keys(node)) {
            if (!/^__react(Props|Fiber)\$/.test(key)) continue;
            let blob = "";
            try {
              blob = JSON.stringify(node[key], (name, value) =>
                ((typeof value === "function" || name === "children") ? undefined : value));
            } catch (error) { blob = ""; }
            if (!blob) continue;
            const named = blob.match(/"(?:videoId|materialId|vid|mediaId)"\s*:\s*"?(\d{12,20})"?/);
            if (named) return named[1];
            for (const item of (blob.match(/"(\d{15,17})"/g) || [])) {
              const digits = item.replace(/\D/g, "");
              if (digits) looseIds.add(digits);
            }
          }
        }
      }
      // 兜底：只有一个候选时才认，避免把 shopId/itemId 当成素材ID
      return looseIds.size === 1 ? [...looseIds][0] : "";
    },
  }).catch(() => []);
  for (const row of rows || []) {
    if (row && row.result) return String(row.result);
  }
  return "";
}

/** 读不到视频类型时的兜底值：平台要求每条必填（缺了报 errorCode 303），
 *  而类型只能从页面 DOM 上读，读不全时宁可给默认值也别整条拒绝。 */
const FALLBACK_VIDEO_TYPE = "穿搭展示";

/** 协议补「发布」：页面点「确认上传」只发 reference（把视频放进【草图位】），
 *  真正落库要 itemvideo.save。这里读现有列表 → 追加 → save，把草稿提交掉。
 *  ⚠️ save 是全量覆盖：读不到现有列表就拒绝写入（会冲掉原有视频）。
 *  ⚠️ 每条都必须带 videoType（errorCode 303 实测），类型只能从抽屉 DOM 上读。 */
async function saveItemVideosProtocol(itemId, newVideoId, videoType = "宝贝讲解", tabId = 0) {
  const steps = [];
  const step = (name, ok, detail) => steps.push(
    {name, ok: Boolean(ok), detail: String(detail || "").slice(0, 300)});
  if (!/^\d{6,20}$/.test(String(itemId)) || !/^\d{6,20}$/.test(String(newVideoId))) {
    return {ok: false, why: `参数不合法：itemId=${itemId} videoId=${newVideoId}`, steps};
  }
  let tbToken = "";
  for (const host of ["https://sale.taobao.com/", "https://qn.taobao.com/", "https://taobao.com/"]) {
    try {
      const cookie = await chrome.cookies.get({url: host, name: "_tb_token_"});
      if (cookie && cookie.value) { tbToken = String(cookie.value); break; }
    } catch (error) { /* 换下一个域 */ }
  }
  const listUrl = "https://sale.taobao.com/dpss/yinhe/list/query.do"
    + "?code=sellerMaterialDataListV2&useNewForm=true&sceneId=23&productionConfigId=45"
    + `&RESERVED_SCENE_SELECT=23&itemIdOrName=${itemId}&currentPage=1`
    + (tbToken ? `&_tb_token_=${tbToken}` : "");
  let listText = "";
  try {
    const response = await fetch(listUrl, {credentials: "include"});
    listText = await response.text();
    step("读取现有视频列表", response.ok, `HTTP ${response.status}｜${listText.length} 字节`);
  } catch (error) {
    step("读取现有视频列表", false, String((error && error.message) || error));
  }
  const existing = [];
  const seen = new Set();
  const videoRe = /\{"bizId":"(\d{6,20})","picUrl":"[^"]*","status":(\d+),"type":"video"\}/g;
  let hit;
  while ((hit = videoRe.exec(listText)) !== null) {
    if (seen.has(hit[1])) continue;
    seen.add(hit[1]);
    existing.push({videoId: hit[1], status: Number(hit[2])});
  }
  step("解析现有视频", existing.length > 0,
    `${existing.length} 条：${existing.map((row) => row.videoId).join("、")}`);
  // 商品本来就没有视频时，"0 条"是合法结果（列表接口照样返回结构空壳）。
  // 只有连结构都读不到才拒绝写入，避免把"空商品"误判成"读失败"。
  const listUsable = /"currentPage"|"itemVideo"|"groupName"|"formVOList"/.test(listText);
  if (!existing.length && !listUsable) {
    return {ok: false, why: "列表接口没返回可解析结构，拒绝 save（避免冲掉原有视频）",
      steps, list_len: listText.length, list_head: listText.slice(0, 400)};
  }
  // 类型必须齐全（平台对缺类型的条目报 errorCode 303）。
  // 读不到的就用「穿搭展示」兜底，而不是整条拒绝——拒绝会让这个商品永远挂不上。
  const typeLists = await readVideoTypesFromDom(tabId);
  const domTypes = pickTypeSequence(typeLists, existing.length);
  step("读取视频类型（DOM）", domTypes.length >= existing.length,
    `${domTypes.length} 个：${domTypes.join("、") || "无"}`);
  existing.forEach((row, index) => { row.videoType = domTypes[index] || ""; });
  const missing = existing.filter((row) => !row.videoType);
  if (missing.length) {
    missing.forEach((row) => { row.videoType = FALLBACK_VIDEO_TYPE; });
    step("类型兜底", true,
      `${missing.length} 条读不到类型，按「${FALLBACK_VIDEO_TYPE}」写入：`
      + missing.map((row) => row.videoId).join("、"));
  }
  const merged = existing.filter((row) => row.videoId !== String(newVideoId))
    .map((row) => ({videoId: row.videoId, videoType: row.videoType}))
    .concat([{videoId: String(newVideoId), videoType}]);
  const videosText = JSON.stringify(merged);
  const reply = await mtopRequest("mtop.com.alibaba.yinhe.itemvideo.save",
    {itemId: Number(itemId), videos: videosText}, {timeout: 20000});
  const replyText = JSON.stringify(reply.result || {});
  // 这条接口的成败看 data.errorCode，不能只看 mtopRequest 的 ok（它只判断有没有 data，
  // 平台报 UNKNOWN_FAIL_CODE 时也算 true，会把失败报成已挂载）。
  const payloadData = (reply.result && reply.result.data) || {};
  const saved = Number(payloadData.errorCode) === 0;
  step("调用 itemvideo.save", saved,
    `${merged.length} 条｜errorCode=${payloadData.errorCode ?? "-"}`
    + `${payloadData.errorMessage ? `｜${payloadData.errorMessage}` : ""}`
    + `｜${reply.ret || ""}`);
  return {ok: saved, saved, ret: reply.ret, steps, existing_count: existing.length,
    merged_count: merged.length, videos_sent: videosText.slice(0, 1500),
    response: replyText.slice(0, 800), error_code: payloadData.errorCode,
    error_message: payloadData.errorMessage};
}

/** 协议挂商品视频位：读当前视频列表 → 追加一条 → 调 itemvideo.save 落库。
 *
 *  关键事实（2026-12-12 实抓）：
 *    - 弹层点「确认上传」只发 material.reference（把视频放进【草图位】），返回 SUCCESS 但不落库；
 *    - 点「发布」才发 mtop.com.alibaba.yinhe.itemvideo.save，参数 itemId + videos 全量列表，这一步才落库。
 *    - videoId 就是 materialId。
 *  ⚠️ save 是**全量覆盖**：列表读不全就会把原有视频冲掉，所以 dry_run 先把读到的列表摊开看清楚。 */
async function runItemVideoSync(item, config, payload) {
  const itemId = String(payload.item_id || "").trim();
  const addVideoId = String(payload.video_id || "").trim();
  const videoType = String(payload.video_type || "宝贝讲解");
  const dryRun = Boolean(payload.dry_run);
  const steps = [];
  const step = (name, ok, detail) => steps.push(
    {name, ok: Boolean(ok), detail: String(detail || "").slice(0, 500)});

  if (!/^\d{6,20}$/.test(itemId)) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "bad_item_id",
      message: `item_id 不合法：${itemId || "(空)"}`,
    });
    return;
  }

  let tbToken = "";
  for (const host of ["https://sale.taobao.com/", "https://qn.taobao.com/", "https://taobao.com/"]) {
    try {
      const cookie = await chrome.cookies.get({url: host, name: "_tb_token_"});
      if (cookie && cookie.value) { tbToken = String(cookie.value); break; }
    } catch (error) { /* 换下一个域 */ }
  }

  const listUrl = "https://sale.taobao.com/dpss/yinhe/list/query.do"
    + "?code=sellerMaterialDataListV2&useNewForm=true&sceneId=23&productionConfigId=45"
    + `&RESERVED_SCENE_SELECT=23&itemIdOrName=${itemId}&currentPage=1`
    + (tbToken ? `&_tb_token_=${tbToken}` : "");
  let listText = "";
  try {
    const response = await fetch(listUrl, {credentials: "include"});
    listText = await response.text();
    step("读取素材列表", response.ok,
      `HTTP ${response.status}｜${listText.length} 字节｜_tb_token_ ${tbToken ? "有" : "无"}`);
  } catch (error) {
    step("读取素材列表", false, String((error && error.message) || error).slice(0, 200));
  }

  // 视频在 list 返回里长这样：{"bizId":"539243859284","picUrl":"...","status":3,"type":"video"}
  // 字段名是 bizId 不是 videoId（踩过），按 "type":"video" 过滤出视频项。
  const existing = [];
  const seenIds = new Set();
  const videoRe = /\{"bizId":"(\d{6,20})","picUrl":"([^"]{0,400})","status":(\d+),"type":"video"\}/g;
  let hit;
  while ((hit = videoRe.exec(listText)) !== null) {
    if (seenIds.has(hit[1])) continue;
    seenIds.add(hit[1]);
    existing.push({videoId: hit[1], status: Number(hit[3]), cover: hit[2]});
  }
  step("解析已有视频", existing.length > 0,
    `抠到 ${existing.length} 条：${existing.map((row) => `${row.videoId}(${row.status})`).join("、").slice(0, 400)}`);

  // videoType（宝贝讲解/穿搭展示）不在列表接口里，只在抽屉 DOM 上有：
  // 按「类型 X」标签的先后顺序配对（两边都是同一网格顺序）。
  const typesFromDom = [];
  if (payload.with_types) {
    try {
      const rows = await chrome.scripting.executeScript({
        target: {tabId: Number(payload.tab_id || 0) || undefined, allFrames: true},
        func: () => {
          const text = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ");
          const found = [];
          for (const node of document.querySelectorAll("*")) {
            const value = text(node);
            if (!value || value.length > 40) continue;
            const match = value.match(/类型\s*([\u4e00-\u9fa5]{2,8})/);
            if (match) found.push(match[1]);
          }
          return [...new Set(found)];
        },
      }).catch(() => []);
      for (const row of rows || []) {
        for (const item of row.result || []) typesFromDom.push(item);
      }
      step("读取视频类型（DOM）", typesFromDom.length > 0, typesFromDom.join("、").slice(0, 200));
    } catch (error) {
      step("读取视频类型（DOM）", false, String((error && error.message) || error).slice(0, 120));
    }
  }
  for (let index = 0; index < existing.length; index += 1) {
    existing[index].videoType = typesFromDom[index] || "";
  }

  if (dryRun) {
    // 视频列表的结构还没摸清：把原始报文和 video 关键词上下文一起带回去
    const windows = [];
    const lower = listText.toLowerCase();
    let at = lower.indexOf("video");
    while (at >= 0 && windows.length < 10) {
      windows.push(listText.slice(Math.max(0, at - 120), at + 220));
      at = lower.indexOf("video", at + 5);
    }
    await report(config, item.rpa_id, {
      state: "ok",
      message: `只读模式：商品 ${itemId} 现有视频 ${existing.length} 条｜报文 ${listText.length} 字节`
        + `｜video 关键词出现 ${(lower.match(/video/g) || []).length} 次`,
      facts: {item_id: itemId, dry_run: true, existing_count: existing.length, existing,
        list_len: listText.length, list_head: listText.slice(0, 2500),
        video_windows: windows.slice(0, 3), steps},
    });
    return;
  }

  if (!/^\d{6,20}$/.test(addVideoId)) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "bad_video_id",
      message: `video_id 不合法：${addVideoId || "(空)"}`,
    });
    return;
  }
  // 安全闸：列表没读出来就绝不 save，否则全量覆盖会把原有视频冲掉。
  // 但「商品本来没有视频」是合法的 0 条，只要接口结构正常就允许写。
  const listUsable = /"currentPage"|"itemVideo"|"groupName"|"formVOList"/.test(listText);
  if (!existing.length && !listUsable) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "list_unreadable",
      message: `读不到商品 ${itemId} 的现有视频列表，拒绝保存（save 是全量覆盖，会冲掉原有视频）`,
      facts: {item_id: itemId, list_len: listText.length, list_head: listText.slice(0, 2000), steps},
    });
    return;
  }

  // 类型读不到就不带 videoType 字段（带空串等于把类型改成空，属于脏写）
  const packVideo = (row) => (row.videoType
    ? {videoId: row.videoId, videoType: row.videoType} : {videoId: row.videoId});
  const merged = existing.filter((row) => row.videoId !== addVideoId).map(packVideo)
    .concat([{videoId: addVideoId, videoType}]);
  const videosText = JSON.stringify(merged);
  const body = {itemId: Number(itemId), videos: videosText};
  const reply = await mtopRequest("mtop.com.alibaba.yinhe.itemvideo.save", body, {timeout: 20000});
  const replyText = JSON.stringify(reply.result || {});
  step("调用 itemvideo.save", reply.ok,
    `写入 ${merged.length} 条（新增 ${addVideoId}/${videoType}）｜${reply.ret || reply.error || ""}｜${replyText.slice(0, 300)}`);

  await report(config, item.rpa_id, {
    state: reply.ok ? "ok" : "failed",
    error_type: reply.ok ? "" : "itemvideo_save_failed",
    message: reply.ok
      ? `协议落位已提交：商品 ${itemId}｜新增 videoId=${addVideoId}（${videoType}）｜${reply.ret}`
      : `协议落位失败：${reply.ret || reply.error || "未知"}｜${replyText.slice(0, 200)}`,
    facts: {item_id: itemId, video_id: addVideoId, video_type: videoType,
      existing_count: existing.length, merged_count: merged.length,
      videos_sent: videosText.slice(0, 2000), ret: reply.ret,
      response: replyText.slice(0, 1000), steps},
  });
}

async function runItem(item) {
  const config = await settings();
  const payload = item.payload || {};
  const base = {task_id: item.task_id, publish_id: payload.publish_id || ""};
  // 领取即上报一次：万一后面卡死/被浏览器终止，后台也能看到「领了但没跑起来」
  request(config, "/api/content/progress", {
    method: "POST",
    body: JSON.stringify({rpa_id: item.rpa_id, steps: [{
      name: "领取任务", ok: true,
      detail: `action=${item.action} channel=${payload.channel || ""} 商品=${payload.product_id || ""}`,
    }]}),
  }).catch(() => {});
  if (item.action === "probe_module") {
    await runProbe(item, config, payload);
    return;
  }
  if (item.action === "opportunity_probe") {
    await runProbeSubmit(item, config, payload);
    return;
  }
  if (item.action === "opportunity_record") {
    await runRecordSubmit(item, config, payload);
    return;
  }
  if (item.action === "opportunity_api_probe") {
    await runApiProbe(item, config, payload);
    return;
  }
  if (item.action === "opportunity_api_explore") {
    await runApiExplore(item, config, payload);
    return;
  }
  if (item.action === "content_probe" && payload && payload.debug_entry) {
    await runContentEntryDebug(item, config, payload);
    return;
  }
  if (item.action === "content_probe") {
    await runContentProbe(item, config, payload);
    return;
  }
  if (item.action === "content_publish") {
    await runContentPublish(item, config, payload);
    return;
  }
  if (item.action === "collect_product") {
    await runCollectProduct(item, config, payload);
    return;
  }
  if (item.action === "guanghe_work_status") {
    await runGuangheWorkStatus(item, config, payload);
    return;
  }
  if (item.action === "guanghe_work_delete") {
    await runGuangheWorkDelete(item, config, payload);
    return;
  }
  if (item.action === "editor_reset") {
    await runEditorReset(item, config, payload);
    return;
  }
  if (item.action === "style_code_fetch") {
    await runStyleCodeFetch(item, config, payload);
    return;
  }
  if (item.action === "mtop_probe") {
    await runMtopProbe(item, config, payload);
    return;
  }
  if (item.action === "detail_fetch") {
    await runDetailFetch(item, config, payload);
    return;
  }
  if (item.action === "probe_links") {
    await runProbeLinks(item, config, payload);
    return;
  }
  if (item.action === "attach_basic_video") {
    await runAttachBasicVideo(item, config, payload);
    return;
  }
  if (item.action === "reference_material") {
    await runReferenceMaterial(item, config, payload);
    return;
  }
  if (item.action === "itemvideo_sync") {
    await runItemVideoSync(item, config, payload);
    return;
  }
  if (item.action === "buyershow_page_diag") {
    await runBuyershowPageDiag(item, config, payload);
    return;
  }
  if (item.action === "buyershow_publish") {
    await runBuyershowPublish(item, config, payload);
    return;
  }
  if (item.action === "buyershow_space_upload") {
    await runBuyershowSpaceUpload(item, config, payload);
    return;
  }
  if (item.action === "buyershow_token") {
    await runBuyershowToken(item, config, payload);
    return;
  }
  if (item.action === "gemini_video") {
    await runGeminiVideo(item, config, payload);
    return;
  }
  if (item.action === "soutui_publish") {
    await runSoutuiPublish(item, config, payload);
    return;
  }
  if (item.action === "soutui_record") {
    await runSoutuiRecord(item, config, payload);
    return;
  }
  if (item.action === "soutui_edit_probe") {
    await runSoutuiEditProbe(item, config, payload);
    return;
  }
  if (item.action === "soutui_delete") {
    await runSoutuiDelete(item, config, payload);
    return;
  }
  if (item.action === "soutui_video" || item.action === "soutui_image") {
    await runSoutuiVideo(item, config, payload);
    return;
  }
  if (item.action === "page_mtop") {
    // 诊断：在素材中心页面里用 lib.mtop 打任意接口（只读）
    await runPageMtop(item, config, payload);
    return;
  }
  if (item.action === "flywheel_slots") {
    // 图文飞轮：批量读搜推坑位（mtop 接口，不开标签页）
    await runFlywheelSlots(item, config, payload);
    return;
  }
  if (item.action === "flywheel_categories") {
    await runFlywheelCategories(item, config, payload);
    return;
  }
  if (item.action === "flywheel_export") {
    // 2026-12-23：素材中心「导出数据」——按分类条件调 download.task.create / status，
    // 拿到 fileUrl 回传中台下载（不碰会被限流的 item.list）
    await runFlywheelExport(item, config, payload);
    return;
  }
  if (item.action === "flywheel_cate_probe") {
    // 诊断：开素材管理页，勾上一个分类，把页面自己发的请求抓下来（看分类筛选参数长什么样）
    await runFlywheelCateProbe(item, config, payload);
    return;
  }
  if (item.action === "soutui_slots") {
    // 只读：探测这些商品的搜推坑位还能不能挂（不传图、不提交）
    await runSoutuiVideo(item, config, {...payload, form: "image", slot_probe: true});
    return;
  }
  if (item.action === "soutui_api_probe") {
    // 协议通道实验：不开标签页，直接在 Service Worker 里打图片空间上传接口
    await runSoutuiApiProbe(item, config, payload);
    return;
  }
  if (item.action === "soutui_api_publish") {
    // 协议通道发布：不开标签页，直接 mtop 发布
    await runSoutuiApiPublish(item, config, payload);
    return;
  }
  if (item.action === "soutui_menu") {
    await runSoutuiMenu(item, config, payload);
    return;
  }
  if (item.action === "soutui_inspect") {
    await runSoutuiInspect(item, config, payload);
    return;
  }
  if (item.action === "soutui_scan") {
    await runSoutuiScan(item, config, payload);
    return;
  }
  if (item.action === "materials_cleanup") {
    await runMaterialsCleanup(item, config, payload);
    return;
  }
  if (item.action === "opportunity_api_status") {
    await runApiStatus(item, config, payload);
    return;
  }
  if (item.action === "opportunity_api_discover") {
    await runApiDiscover(item, config, payload);
    return;
  }
  if (item.action === "opportunity_api_submit" || item.action === "opportunity_submit") {
    await runApiSubmit(item, config, payload);
    return;
  }
  if (item.action === "opportunity_discover" || item.action === "newproduct_discover") {
    await runDiscover(item, config, payload);
    return;
  }
  if (item.action === "opportunity_analyze") {
    await runAnalyze(item, config, payload);
    return;
  }
  if (item.action === "newproduct_enroll"
      || item.action === "newproduct_bulk_enroll") {
    await runSubmission(item, config, payload);
    return;
  }
  const known = ["publish_submit"];
  if (!known.includes(item.action)) {
    // 未知动作不能落到发布分支：多半是中台比扩展新，提示重新加载扩展
    await report(config, item.rpa_id, {
      state: "failed",
      error_type: "unsupported_action",
      message: `执行端不认识动作「${item.action}」。请在 chrome://extensions 重新加载本扩展（需要 v`
        + `${chrome.runtime.getManifest().version} 之上与中台匹配的版本）。`,
    });
    return;
  }
  const url = CHANNEL_ORIGINS[payload.channel] || CHANNEL_ORIGINS.guanghe;
  if (payload.channel === "basic") {
    // 主图视频走千牛素材中心，和光合完全不同的页面结构
    await runPublishBasic(item, config, payload);
    return;
  }
  try {
    const tab = await ensureTab(url);
    await new Promise((resolve) => setTimeout(resolve, 1200));
    const inspection = await send(tab.id, "inspect");
    if (inspection.state === "challenge") {
      await report(config, item.rpa_id, {...base, state: "failed", error_type: "captcha",
        message: "页面出现安全验证，已安全停止，未提交任何内容。"});
      return;
    }
    let videoDataUrl = "";
    try {
      videoDataUrl = await toDataUrl(payload.video_url);
    } catch (error) {
      await report(config, item.rpa_id, {...base, state: "failed", error_type: "locate_failed",
        message: `取回成片失败：${error.message}`});
      return;
    }
    const attached = await send(tab.id, "attachMedia", {
      videoDataUrl,
      videoName: `${payload.product_id || item.task_id}-${payload.position_type || "main"}.mp4`,
    });
    if (attached.state === "challenge") {
      await report(config, item.rpa_id, {...base, state: "failed", error_type: "captcha", message: attached.message});
      return;
    }
    if (attached.state === "no_input") {
      await report(config, item.rpa_id, {...base, state: "needs_review", error_type: "locate_failed",
        message: `${attached.message} 成片可在中台下载，任务保持待核对。`});
      return;
    }
    const filled = await send(tab.id, "fillCaption", {
      caption: payload.caption || "",
      tags: payload.tags || [],
    });
    const submitted = await send(tab.id, "submit", {confirmSubmit: Boolean(config.autoSubmit)});
    const message = [attached.message, filled.message, submitted.message].filter(Boolean).join(" ");
    if (submitted.state === "submitted") {
      await report(config, item.rpa_id, {...base, state: "submitted", receipt: submitted.receipt || "", message});
    } else if (submitted.state === "needs_review" || attached.state === "attached_unverified") {
      await report(config, item.rpa_id, {...base, state: "needs_review", error_type: "readback_failed", message});
    } else {
      await report(config, item.rpa_id, {...base, state: "failed", error_type: "locate_failed", message});
    }
  } catch (error) {
    await report(config, item.rpa_id, {...base, state: "failed", error_type: "locate_failed",
      message: `执行中断：${String(error.message || error).slice(0, 300)}`});
  }
}

/** 主图视频：千牛素材中心「我的图片/视频 → 上传文件」，上传后回「商品素材管理」采纳到商品视频位。
 *  这个页面和光合完全不同：没有独立编辑器，是素材库 + 商品矩阵两步。 */
async function runPublishBasic(item, config, payload) {
  const base = {task_id: item.task_id, publish_id: payload.publish_id || ""};
  const steps = [];
  const record = (name, ok, detail) => {
    const step = {name, ok: Boolean(ok), detail: String(detail || "").slice(0, 300)};
    steps.push(step);
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, step, steps: steps.slice(-30)}),
    }).catch(() => {});
  };
  const uploadUrl = "https://qn.taobao.com/home.htm/material-center/mine-material/sucai-tu";
  const videoPath = String(payload.video_path || "");
  const target = {tabId: 0};
  let attached = false;
  const chooserWaiters = [];
  const onEvent = (source, method, params) => {
    if (source.tabId !== target.tabId) return;
    if (method === "Page.javascriptDialogOpening") {
      chrome.debugger.sendCommand({tabId: source.tabId}, "Page.handleJavaScriptDialog", {accept: true})
        .catch(() => {});
      return;
    }
    if (method !== "Page.fileChooserOpened") return;
    for (const waiter of chooserWaiters.splice(0)) waiter(params);
  };
  chrome.debugger.onEvent.addListener(onEvent);
  try {
    record("开始执行", true, `主图视频上传：商品 ${payload.product_id}｜${videoPath ? videoPath.split("\\").pop() : "无本地视频"}`);
    if (!videoPath) {
      await report(config, item.rpa_id, {...base, state: "failed", error_type: "materials_missing",
        message: "任务没有本地成片路径（video_path），无法上传主图视频", facts: {steps}});
      return;
    }
    const tab = await ensureTab(uploadUrl);
    target.tabId = tab.id;
    await waitForTab(tab.id, 40000).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 3500));
    record("打开素材库", true, String(tab.url || uploadUrl).slice(0, 90));
    const attach = await withDeadline(chrome.debugger.attach({tabId: tab.id}, "1.3"), 8000, "attach");
    if (!attach.ok) {
      record("调试通道", false, `attach 失败：${attach.error || "超时"}`);
    } else {
      attached = true;
      await withDeadline(chrome.debugger.sendCommand({tabId: tab.id}, "Page.enable"), 6000, "Page.enable");
      await chrome.windows.update(tab.windowId, {focused: true}).catch(() => {});
      await chrome.tabs.update(tab.id, {active: true}).catch(() => {});
      await withDeadline(chrome.debugger.sendCommand({tabId: tab.id}, "Page.bringToFront"), 6000, "前置");
      await chrome.debugger.sendCommand({tabId: tab.id}, "Page.setInterceptFileChooserDialog", {enabled: true})
        .catch(() => {});
      record("调试通道", true, "已 attach 并前端化，选文件框已拦截");
    }
    // 素材库默认停在「图片」tab（上传面板只收图片），先切到「视频」tab
    const switchTab = await chrome.scripting.executeScript({
      target: {tabId: tab.id},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const node = [...document.querySelectorAll("li, [role='tab'], span, a")]
          .filter(visible).filter((item2) => textOf(item2) === "视频")
          .sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return a.width * a.height - b.width * b.height;
          })[0];
        if (!node) return null;
        const rect = node.getBoundingClientRect();
        const base = {bubbles: true, cancelable: true, composed: true,
          clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2, view: window};
        for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
          const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
          node.dispatchEvent(new EventType(type, base));
        }
        if (typeof node.click === "function") node.click();
        return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
      },
    }).then((rows) => rows?.[0]?.result).catch(() => null);
    record("切到视频素材", Boolean(switchTab), switchTab ? "已点击「视频」tab" : "没找到「视频」tab");
    if (switchTab) await new Promise((resolve) => setTimeout(resolve, 2500));
    const trigger = await chrome.scripting.executeScript({
      target: {tabId: tab.id},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const node = [...document.querySelectorAll("button, div, span, a")]
          .filter(visible).filter((item2) => textOf(item2) === "上传文件")
          .sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return a.width * a.height - b.width * b.height;
          })[0];
        if (!node) return null;
        node.scrollIntoView({block: "center"});
        const rect = node.getBoundingClientRect();
        return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
          tag: node.tagName.toLowerCase()};
      },
    }).then((rows) => rows?.[0]?.result).catch(() => null);
    if (!trigger) {
      record("上传文件按钮", false, "没找到「上传文件」按钮");
    } else {
      const chooser = new Promise((resolve) => chooserWaiters.push(resolve));
      const base2 = {x: trigger.x, y: trigger.y, button: "left", clickCount: 1};
      await chrome.debugger.sendCommand({tabId: tab.id}, "Input.dispatchMouseEvent",
        {type: "mouseMoved", x: trigger.x, y: trigger.y}).catch(() => {});
      await chrome.debugger.sendCommand({tabId: tab.id}, "Input.dispatchMouseEvent",
        {type: "mousePressed", ...base2}).catch(() => {});
      await new Promise((resolve) => setTimeout(resolve, 90));
      await chrome.debugger.sendCommand({tabId: tab.id}, "Input.dispatchMouseEvent",
        {type: "mouseReleased", ...base2}).catch(() => {});
      const params = await Promise.race([chooser, new Promise((resolve) => setTimeout(() => resolve(null), 6000))]);
      let uploaded = false;
      if (params?.backendNodeId) {
        await chrome.debugger.sendCommand({tabId: tab.id}, "DOM.setFileInputFiles",
          {files: [videoPath], backendNodeId: params.backendNodeId});
        record("选择文件", true, `已塞入 ${videoPath.split("\\").pop()}`);
        uploaded = true;
      } else {
        // 没弹系统选文件框：页面用 file input 自己接管。
        // 注意不能靠页面内 fetch 本地成片（https 页面拉 http 会被混合内容拦掉），
        // 直接用 CDP 的 DOM 域把本地文件塞进 input。
        let domInjected = null;
        try {
          await chrome.debugger.sendCommand({tabId: tab.id}, "DOM.enable").catch(() => {});
          const doc = await chrome.debugger.sendCommand({tabId: tab.id}, "DOM.getDocument", {depth: 1});
          const found = await chrome.debugger.sendCommand({tabId: tab.id}, "DOM.querySelector",
            {nodeId: doc?.root?.nodeId, selector: 'input[type="file"]'});
          if (found?.nodeId) {
            await chrome.debugger.sendCommand({tabId: tab.id}, "DOM.setFileInputFiles",
              {files: [videoPath], nodeId: found.nodeId});
            domInjected = {ok: true, nodeId: found.nodeId};
          }
        } catch (error) {
          domInjected = {ok: false, why: String(error.message || error).slice(0, 120)};
        }
        record("DOM 塞视频", Boolean(domInjected?.ok),
          domInjected?.ok ? `已把 ${videoPath.split("\\").pop()} 塞进页面文件框` : `失败：${domInjected?.why || "没有 file input"}`);
        if (domInjected?.ok) {
          // 让 React 收到 change 事件
          await chrome.scripting.executeScript({
            target: {tabId: tab.id},
            func: () => {
              const input = document.querySelector('input[type="file"]');
              if (!input) return false;
              input.dispatchEvent(new Event("input", {bubbles: true}));
              input.dispatchEvent(new Event("change", {bubbles: true}));
              return input.files?.length || 0;
            },
          }).catch(() => {});
          uploaded = true;
        }
        if (!uploaded) {
          // 兜底：让后台把本地成片读成 base64，再在所有帧里找 file input 塞进去。
          // （后台不受混合内容限制；页面内 fetch http 会被拦，所以不能走页内 fetch）
          const localUrl = `${String(config.serverUrl || "http://127.0.0.1:18765").replace(/\/$/, "")}`
            + `/api/materials/raw?path=${encodeURIComponent(videoPath)}`;
          const framesResult = await chrome.scripting.executeScript({
            target: {tabId: tab.id, allFrames: true},
            args: [localUrl, videoPath.split("\\").pop() || "video.mp4"],
            func: (url, name) => new Promise((resolve) => {
              const inputs = [...document.querySelectorAll('input[type="file"]')];
              if (!inputs.length) {
                resolve({ok: false, why: "这一帧没有 file input", at: location.href.slice(0, 60)});
                return;
              }
              chrome.runtime.sendMessage({type: "dsh:read-file", url}, (reply) => {
                const error = chrome.runtime.lastError;
                if (error || !reply?.base64) {
                  resolve({ok: false, why: `后台没取到文件：${error?.message || reply?.error || "空"}`});
                  return;
                }
                try {
                  const binary = atob(reply.base64);
                  const bytes = new Uint8Array(binary.length);
                  for (let index = 0; index < binary.length; index += 1) {
                    bytes[index] = binary.charCodeAt(index);
                  }
                  const target2 = inputs.find((node) => /video|mp4/i.test(node.getAttribute("accept") || ""))
                    || inputs[0];
                  const transfer = new DataTransfer();
                  transfer.items.add(new File([bytes], name, {type: "video/mp4"}));
                  target2.files = transfer.files;
                  target2.dispatchEvent(new Event("input", {bubbles: true}));
                  target2.dispatchEvent(new Event("change", {bubbles: true}));
                  resolve({ok: true, size: bytes.length, accept: target2.getAttribute("accept") || "",
                    at: location.href.slice(0, 60)});
                } catch (err2) {
                  resolve({ok: false, why: String(err2.message || err2).slice(0, 90)});
                }
              });
            }),
          }).catch(() => []);
          const injectRows = (framesResult || []).map((row) => ({...row.result, frame: row.frameId}));
          const filled = injectRows.find((row) => row.ok) || injectRows[0]
            || {ok: false, why: "没有返回"};
          record("页内塞视频", Boolean(filled.ok), filled.ok
            ? `已写入 ${Math.round((filled.size || 0) / 1024)}KB（${filled.at || ""}）`
            : String(filled.why || "失败"));
          uploaded = Boolean(filled.ok);
        }
      }
      if (uploaded) {
        // 上传面板底部「确定」
        const confirmed = await chrome.scripting.executeScript({
          target: {tabId: tab.id},
          func: () => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
            const node = [...document.querySelectorAll("button")]
              .filter(visible).filter((item2) => textOf(item2) === "确定")
              .sort((left, right) => {
                const a = left.getBoundingClientRect();
                const b = right.getBoundingClientRect();
                return b.bottom - a.bottom;
              })[0];
            if (!node) return false;
            node.click();
            return true;
          },
        }).then((rows) => rows?.[0]?.result).catch(() => false);
        record("确认上传", Boolean(confirmed), confirmed ? "已点「确定」" : "没找到「确定」按钮");
        await new Promise((resolve) => setTimeout(resolve, 2500));
        // 等上传完成：素材列表里出现文件名，或上传中提示消失。
        // 注意总时长要压在 Service Worker 生命周期内（轮询太久 SW 会被 Chrome 终止，
        // 任务就永远停在 claimed），所以最多等 75 秒，并且每 25 秒写一次中间回执。
        const fileName = videoPath.split("\\").pop();
        const deadline = Date.now() + 75000;
        let state = {};
        let seenUploading = false;
        let tick = 0;
        while (Date.now() < deadline) {
          tick += 1;
          state = await chrome.scripting.executeScript({
            target: {tabId: tab.id},
            args: [fileName],
            func: (name) => {
              const text = (document.body.innerText || "").replace(/\s+/g, " ");
              return {uploading: /上传中|正在上传|\d+%/.test(text),
                listed: name ? text.includes(name) : false,
                done: /上传成功|已上传|上传完成/.test(text),
                sample: text.slice(0, 120)};
            },
          }).then((rows) => rows?.[0]?.result || {}).catch(() => ({}));
          if (state?.uploading) seenUploading = true;
          if (state?.listed || (state?.done && !state?.uploading) || (seenUploading && !state?.uploading)) break;
          if (tick % 8 === 0) record("上传进度", true, `第 ${tick} 次检查：${String(state?.sample || "").slice(0, 60)}`);
          await new Promise((resolve) => setTimeout(resolve, 3000));
        }
        await snapShot(config, target, "basic-uploaded");
        record("上传到素材库", Boolean(state?.listed || state?.done), state?.listed
          ? `素材库里已出现 ${fileName}` : (state?.done ? "页面提示已上传" : `未等到素材库出现（${String(state?.sample || "").slice(0, 60)}）`));
      }
    }
    const failed = steps.filter((step) => !step.ok);
    await report(config, item.rpa_id, {
      ...base,
      state: failed.length ? "needs_review" : "submitted",
      error_type: failed.length ? "field_missing" : "",
      message: (failed.length ? "主图视频上传未完成：" : "主图视频已上传到素材库：")
        + steps.map((step) => `${step.ok ? "✓" : "✗"}${step.name}(${step.detail})`).join("；").slice(0, 500),
      facts: {steps, channel: "basic", uploaded: !failed.some((s) => s.name === "上传到素材库")},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      ...base, state: "failed", error_type: "publish_basic_failed",
      message: `主图视频上传失败：${String(error.message || error).slice(0, 180)}`,
      facts: {steps},
    });
  } finally {
    chrome.debugger.onEvent.removeListener(onEvent);
    if (attached) {
      try { await chrome.debugger.detach(target); } catch { /* 已断开 */ }
    }
  }
}

async function runProbe(item, config, payload) {
  const url = payload.url || PROBE_URLS[payload.module] || "https://qn.taobao.com/home.htm";
  try {
    const tab = await ensureTab(url);
    await new Promise((resolve) => setTimeout(resolve, 1500));
    const result = await send(tab.id, "probePage", {
      keywords: payload.keywords || [],
      waitMs: 800,
    });
    await report(config, item.rpa_id, {
      state: result.state === "challenge" ? "failed" : "done",
      error_type: result.state === "challenge" ? "captcha" : "",
      message: result.message,
      facts: result.facts,
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed",
      error_type: "locate_failed",
      message: `页面探测失败：${String(error.message || error).slice(0, 200)}`,
    });
  }
}

/** 页面取证（网络级）：用 CDP 直接找按钮、发真实点击，并记录点击期间的所有网络请求、
 *  页面导航、新标签页，以及点击前后的 DOM 状态。用来判断「点了提报之后平台到底做了什么」。 */
async function runProbeSubmit(item, config, payload) {
  const url = payload.url || PAGE_URLS.opportunity;
  const target = {};
  let attached = false;
  const requests = [];
  const navs = [];
  const targets = [];
  const evalRaw = async (expression) => {
    const reply = await chrome.debugger.sendCommand(target, "Runtime.evaluate",
      {expression, returnByValue: true, awaitPromise: true});
    return reply?.result?.value;
  };
  const onEvent = (source, method, params) => {
    if (source.tabId !== target.tabId) return;
    if (method === "Network.requestWillBeSent") {
      const request = params.request || {};
      requests.push({method: request.method, url: String(request.url || "").slice(0, 220), type: params.type});
    } else if (method === "Page.frameNavigated") {
      navs.push(String(params.frame?.url || "").slice(0, 220));
    } else if (method === "Target.targetCreated") {
      targets.push({type: params.targetInfo?.type, url: String(params.targetInfo?.url || "").slice(0, 220)});
    }
  };
  try {
    const tab = await ensureTab(url);
    target.tabId = tab.id;
    await new Promise((resolve) => setTimeout(resolve, 1800));
    await chrome.debugger.attach(target, "1.3");
    attached = true;
    chrome.debugger.onEvent.addListener(onEvent);
    await chrome.debugger.sendCommand(target, "Network.enable");
    await chrome.debugger.sendCommand(target, "Page.enable");
    await chrome.debugger.sendCommand(target, "Runtime.enable");
    await sleep(400);

    const probeState = `(() => {
      const boxes = document.querySelectorAll('input[type=checkbox]').length;
      const customBoxes = document.querySelectorAll('[role=checkbox], [class*=checkbox], [class*=Checkbox]').length;
      const body = document.body ? (document.body.innerText || '') : '';
      const batchNodes = [...document.querySelectorAll('button,span,div,a')]
        .filter((n) => (n.textContent || '').trim() === '批量提报').length;
      const tbd = [...document.querySelectorAll('[class*="tbd-"]')]
        .filter((n) => n.getBoundingClientRect().width > 1)
        .map((n) => String(n.className).slice(0, 60));
      return {url: location.href, boxes, customBoxes, hasBatch: body.includes('批量提报'),
        hasSelected: /您已选择/.test(body), batchNodes,
        htmlLen: document.documentElement.outerHTML.length,
        tbd: [...new Set(tbd)].slice(0, 12)};
    })()`;

    const located = await evalRaw(`(() => {
      const buttons = [...document.querySelectorAll('button')]
        .filter((node) => (node.textContent || '').trim() === '提报' && node.getBoundingClientRect().width > 1)
        .slice(0, 5)
        .map((button, index) => {
          const card = button.closest('div[class*="card"], li, article') || button.parentElement?.parentElement || button;
          return {
            index,
            cardText: (card.textContent || '').replace(/\\s+/g, ' ').slice(0, 80),
            outer: button.outerHTML.slice(0, 160),
          };
        });
      return buttons;
    })()`);
    // 每次点击前重新滚动 + 重新量坐标（枚举时统一滚动会让前面按钮的坐标全部作废）
    const measure = async (index) => evalRaw(`(() => {
      const button = [...document.querySelectorAll('button')]
        .filter((node) => (node.textContent || '').trim() === '提报' && node.getBoundingClientRect().width > 1)[${index}];
      if (!button) return null;
      button.scrollIntoView({block: 'center'});
      const rect = button.getBoundingClientRect();
      const x = Math.round(rect.left + rect.width / 2);
      const y = Math.round(rect.top + rect.height / 2);
      const hit = document.elementFromPoint(x, y);
      return {x, y, rect: Math.round(rect.width) + 'x' + Math.round(rect.height),
        hitTag: hit ? hit.tagName.toLowerCase() : '',
        hitClass: hit ? String(hit.className || '').slice(0, 80) : '',
        hitIsButton: Boolean(hit && (hit === button || button.contains(hit) || hit.contains(button)))};
    })()`);
    const before = await evalRaw(probeState);
    if (!located || !located.length) {
      return await report(config, item.rpa_id, {
        state: "failed", error_type: "locate_failed",
        message: `页面上没有可见的「提报」按钮。当前状态：${JSON.stringify(before)}`,
        facts: {before},
      });
    }
    // 逐个按钮试点击：能定位到底是「坐标被遮挡」还是「某个按钮才管用」
    const trials = [];
    for (const entry of located) {
      const requestsBefore = requests.length;
      const spot = await measure(entry.index);
      if (!spot) continue;
      await sleep(250);
      const base = {x: spot.x, y: spot.y, button: "left", clickCount: 1};
      await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent",
        {type: "mouseMoved", x: spot.x, y: spot.y});
      await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mousePressed", ...base});
      await sleep(80);
      await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mouseReleased", ...base});
      await sleep(Number(payload.wait_ms || 3000));
      const state = await evalRaw(probeState);
      trials.push({
        button: {index: entry.index, x: spot.x, y: spot.y, rect: spot.rect,
          hitIsButton: spot.hitIsButton, hitTag: spot.hitTag, hitClass: spot.hitClass,
          cardText: entry.cardText},
        requests: requests.length - requestsBefore,
        newRequests: requests.slice(requestsBefore).map((row) => `${row.method} ${row.url}`),
        boxes: state?.boxes, customBoxes: state?.customBoxes, hasBatch: state?.hasBatch,
        hasSelected: state?.hasSelected, htmlLen: state?.htmlLen, url: state?.url,
      });
      // 一旦出现面板就停（说明后面的按钮不用试了）
      if (state?.hasBatch || state?.hasSelected || (state?.customBoxes || 0) > (before?.customBoxes || 0)) break;
    }
    const after = await evalRaw(probeState);
    const afterTabs = await chrome.tabs.query({});
    const facts = {
      buttons: located,
      trials,
      before, after,
      requests: requests.slice(-40),
      navs,
      targets,
      tabCount: afterTabs.length,
    };
    const hitSummary = trials.map((row) => `#${row.button.index}${row.button.hitIsButton ? "命中" : "被遮挡(" + row.button.hitTag + ")"}`
      + `请求${row.requests}${row.hasBatch ? "/出面板" : ""}`).join("，");
    await report(config, item.rpa_id, {
      state: "ok",
      message: `逐个按钮取证完成：${hitSummary}；点击期间总请求 ${requests.length} 个、导航 ${navs.length} 次、新目标 ${targets.length} 个`,
      facts,
    });
    return {ok: true};
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "probe_failed",
      message: `网络级取证失败：${String(error.message || error).slice(0, 200)}`
        + (requests.length ? `；期间请求：${requests.slice(-8).map((row) => row.url).join(" | ").slice(0, 400)}` : ""),
    });
    return {ok: false};
  } finally {
    if (attached) {
      chrome.debugger.onEvent.removeListener(onEvent);
      try { await chrome.debugger.detach(target); } catch { /* 已断开 */ }
    }
  }
}

/** 录制模式：不点任何东西，只盯着网络，把运营手工操作期间发出的接口（含请求体）全部记下来。
 *  目的是拿到平台真正的「提报」接口，之后直接调接口提报，彻底不依赖 DOM 点击。 */
/** 接口侦察：重载页面 + 点一次「搜索」，把期间所有 mtop 接口（api 名 + data 参数）记下来，
 *  同时检查页面主世界有没有 mtop SDK（有的话就能在页面里直接调接口，自动带签名）。 */
async function runApiProbe(item, config, payload) {
  const url = payload.url || PAGE_URLS.opportunity;
  const target = {};
  let attached = false;
  const apis = [];
  const onEvent = (source, method, params) => {
    if (source.tabId !== target.tabId) return;
    if (method !== "Network.requestWillBeSent") return;
    const request = params.request || {};
    const full = String(request.url || "");
    if (!/h5api\.m\.taobao\.com/.test(full)) return;
    let api = "";
    let data = "";
    try {
      const parsed = new URL(full);
      api = parsed.searchParams.get("api") || "";
      data = parsed.searchParams.get("data") || "";
    } catch { /* 忽略 */ }
    if (!api) return;
    if (apis.some((row) => row.api === api && row.data === data)) return;
    apis.push({api, method: request.method, data: data.slice(0, 400)});
  };
  const evalRaw = async (expression) => {
    const reply = await chrome.debugger.sendCommand(target, "Runtime.evaluate",
      {expression, returnByValue: true, awaitPromise: true});
    return reply?.result?.value;
  };
  try {
    const tab = await ensureTab(url);
    target.tabId = tab.id;
    await new Promise((resolve) => setTimeout(resolve, 1200));
    await chrome.debugger.attach(target, "1.3");
    attached = true;
    chrome.debugger.onEvent.addListener(onEvent);
    await chrome.debugger.sendCommand(target, "Network.enable");
    await chrome.debugger.sendCommand(target, "Page.enable");
    await chrome.debugger.sendCommand(target, "Runtime.enable");
    const sdk = await evalRaw(`(() => ({
      libMtop: Boolean(window.lib && window.lib.mtop),
      libKeys: window.lib ? Object.keys(window.lib).slice(0, 12) : [],
      hasMtopRequest: Boolean(window.lib && window.lib.mtop && typeof window.lib.mtop.request === "function"),
      hasGoldlog: Boolean(window.goldlog),
      appKeyCandidates: Object.keys(window).filter((key) => /mtop|mtopapi|_mtop/i.test(key)).slice(0, 8),
    }))()`);
    await chrome.debugger.sendCommand(target, "Page.reload", {ignoreCache: false});
    await sleep(7000);
    const clicked = await evalRaw(`(() => {
      const button = [...document.querySelectorAll('button')]
        .find((node) => (node.textContent || '').trim() === '搜索' && node.getBoundingClientRect().width > 1);
      if (!button) return false;
      button.scrollIntoView({block: 'center'});
      button.click();
      return true;
    })()`);
    await sleep(5000);
    await report(config, item.rpa_id, {
      state: "ok",
      message: `接口侦察完成：抓到 ${apis.length} 个 mtop 接口；mtop SDK ${sdk?.libMtop ? "可用" : "不可用"}；`
        + `搜索按钮 ${clicked ? "已点" : "没找到"}。接口：${apis.map((row) => row.api.replace("mtop.alibaba.spo.", "")).slice(0, 10).join(" / ")}`,
      facts: {sdk, apis, clicked},
    });
    return {ok: true};
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "api_probe_failed",
      message: `接口侦察失败：${String(error.message || error).slice(0, 200)}`,
    });
    return {ok: false};
  } finally {
    if (attached) {
      chrome.debugger.onEvent.removeListener(onEvent);
      try { await chrome.debugger.detach(target); } catch { /* 已断开 */ }
    }
  }
}

async function runRecordSubmit(item, config, payload) {
  const url = payload.url || PAGE_URLS.opportunity;
  const target = {};
  let attached = false;
  const calls = [];
  const onEvent = (source, method, params) => {
    if (source.tabId !== target.tabId) return;
    if (method !== "Network.requestWillBeSent") return;
    const request = params.request || {};
    const url = String(request.url || "");
    if (!/mtop|h5api|\.taobao\.com\/h5/.test(url)) return;
    if (/mmstat|alicdn|\.png|\.jpg|\.js$|\.css/.test(url)) return;
    let api = "";
    try { api = new URL(url).searchParams.get("api") || ""; } catch { api = ""; }
    calls.push({
      api: api || url.slice(0, 120),
      method: request.method,
      url: url.slice(0, 600),
      body: String(request.postData || "").slice(0, 1200),
    });
  };
  try {
    const tab = await ensureTab(url);
    target.tabId = tab.id;
    await new Promise((resolve) => setTimeout(resolve, 1500));
    await chrome.debugger.attach(target, "1.3");
    attached = true;
    chrome.debugger.onEvent.addListener(onEvent);
    await chrome.debugger.sendCommand(target, "Network.enable");
    const seconds = Math.min(180, Math.max(20, Number(payload.seconds || 90)));
    const deadline = Date.now() + seconds * 1000;
    while (Date.now() < deadline) {
      await sleep(2000);
      const interesting = calls.filter((row) => /report|submit|apply|sign|join/i.test(row.api));
      if (interesting.length && Date.now() > deadline - seconds * 500) break;
    }
    const uniq = [];
    const seen = new Set();
    for (const call of calls) {
      const key = call.api + "|" + call.method;
      if (seen.has(key)) continue;
      seen.add(key);
      uniq.push(call);
    }
    await report(config, item.rpa_id, {
      state: "ok",
      message: `录制完成（${seconds} 秒）：抓到 ${calls.length} 个接口调用，去重后 ${uniq.length} 个。`
        + (uniq.length ? `涉及：${uniq.map((row) => row.api).slice(0, 8).join(" / ")}` : "（这期间没有平台接口调用）"),
      facts: {calls: uniq.slice(0, 40), seconds, tabUrl: url},
    });
    return {ok: true};
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "record_failed",
      message: `录制失败：${String(error.message || error).slice(0, 200)}`,
    });
    return {ok: false};
  } finally {
    if (attached) {
      chrome.debugger.onEvent.removeListener(onEvent);
      try { await chrome.debugger.detach(target); } catch { /* 已断开 */ }
    }
  }
}

/** 光合发布页取证：把页面所有输入框/编辑器/上传控件/按钮/关键区块文本导出，
 *  用于确定「上传图片 / 正文 / # 内容标签 / 添加商品 / 创作者声明」各自的控件形态。
 *  只读，不点任何提交按钮。 */
/** 内容中心发布：填充光合发布页（图片/标题/正文/话题/商品/创作者声明），可选直接发布。
 *  dry_run=true 时只填充并回读校验，不点发布——用于自检。 */
async function runContentPublish(item, config, payload) {
  const url = payload.url || "https://creator.guanghe.taobao.com/";
  const form = payload.form === "video" ? "video" : "image";
  const doSubmit = Boolean(payload.do_submit);
  const task = payload.task || {};
  const target = {tabId: 0};
  const steps = [];
  const record = (name, ok, detail) => {
    const step = {name, ok: Boolean(ok), detail: String(detail || "").slice(0, 700)};
    steps.push(step);
    // 增量上报（带最近若干步）：卡住时也能看到停在哪一步，不用等最终回执
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, step, steps: steps.slice(-40)}),
    }).catch(() => {});
  };
  let attached = false;
  const shots = {};
  let submitted = false;
  let workId = "";
  try {
    record("开始执行", true, `form=${form}，商品 ${payload.product_id || task.product_id || "-"}`);
    // 每次都用干净的标签页：复用旧页面会遇到「离开此网站？」、上一轮残留正文、卡死的子帧，
    // 代价是启动慢一点，但可重复、可无人值守。
    await closeStaleEditorTabs();
    const tab = await chrome.tabs.create({url: "about:blank", active: true});
    record("打开标签页", true, `tab=${tab.id}｜${String(tab.url || "").slice(0, 80)}`);
    // 标签页被「丢弃/冻结」时，注入脚本会一直超时（表现为表单永远没就绪），必须先唤醒或重建
    const before = await chrome.tabs.get(tab.id).catch(() => tab);
    record("标签页状态", true,
      `status=${before?.status || "?"} discarded=${Boolean(before?.discarded)} `
      + `title=${String(before?.title || "").slice(0, 24)}`);
    if (before?.discarded || before?.status === "unloaded") {
      await withDeadline(chrome.tabs.reload(tab.id), 12000, "唤醒标签页");
      await withDeadline(waitForTab(tab.id), 25000, "等待唤醒");
      const after = await chrome.tabs.get(tab.id).catch(() => null);
      record("唤醒标签页", after?.status === "complete",
        `刷新后 status=${after?.status || "?"}`);
    }
    await new Promise((resolve) => setTimeout(resolve, 2000));
    // 编辑器里有未保存内容时导航会弹「离开此网站？」，chrome.tabs.update 会一直等它，
    // 导致整轮执行永久挂起：所以监听要在导航之前装好，并提前把 beforeunload 拆掉。
    const chooserWaiters = [];
    const onChooser = (source, method, params) => {
      if (source.tabId !== target.tabId) return;
      if (method === "Page.javascriptDialogOpening") {
        chrome.debugger.sendCommand({tabId: source.tabId}, "Page.handleJavaScriptDialog", {accept: true})
          .catch(() => {});
        return;
      }
      if (method !== "Page.fileChooserOpened") return;
      for (const waiter of chooserWaiters.splice(0)) waiter(params);
    };
    chrome.debugger.onEvent.addListener(onChooser);
    const attachOutcome = await withDeadline(chrome.debugger.attach({tabId: tab.id}, "1.3"), 8000, "attach");
    if (!attachOutcome.ok) {
      record("调试通道", false, `attach 失败：${attachOutcome.error || "超时（可能有别的调试会话占用）"}`.slice(0, 160));
    } else {
      attached = true;
      await withDeadline(chrome.debugger.sendCommand({tabId: tab.id}, "Page.enable"), 6000, "Page.enable");
      // 清掉上一轮被打断时留下的页面级对话框
      const cleared = await withDeadline(
        chrome.debugger.sendCommand({tabId: tab.id}, "Page.handleJavaScriptDialog", {accept: true}),
        6000, "处理对话框");
      // 关键：后台标签会被 Chrome 冻结，注入脚本会直接超时（表现为「表单没就绪/blocked」）。
      // 探测之前必须把标签页和窗口都拉到前台。
      await chrome.windows.update(tab.windowId, {focused: true}).catch(() => {});
      await chrome.tabs.update(tab.id, {active: true}).catch(() => {});
      await withDeadline(chrome.debugger.sendCommand({tabId: tab.id}, "Page.bringToFront"), 6000, "bringToFront");
      record("调试通道", true, `已 attach${cleared.ok ? "，已处理残留对话框" : ""}，已把标签页拉到前台`);
    }
    const opened = await ensureContentEditor(tab.id, config, form, 16000,
      (name, detail) => record(name, true, detail));
    const workTabId = opened.tabId;
    target.tabId = workTabId;
    record("进入编辑器", opened.ready, opened.ready ? `${opened.how}｜${String(opened.state.url || "").slice(0, 80)}`
      : `未进入（${opened.how}）：${JSON.stringify(opened.state).slice(0, 120)}`);
    // 定位承载表单的帧（编辑器在跨域 iframe 里）
    const frameResults = await chrome.scripting.executeScript({
      target: {tabId: workTabId, allFrames: true}, func: editorLinked,
    }).catch(() => []);
    const frameList = (frameResults || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
    const editorFrame = frameList.find((row) => row.ready) || null;
    const frameTarget = editorFrame?.frameId !== undefined
      ? {tabId: workTabId, frameIds: [editorFrame.frameId]} : {tabId: workTabId};
    // iframe 在顶层页面里的偏移：CDP 鼠标坐标是顶层视口坐标，必须加上它
    const [offsetRaw] = await chrome.scripting.executeScript({
      target: {tabId: workTabId},
      func: () => {
        const row = [...document.querySelectorAll("iframe")].map((node) => {
          const rect = node.getBoundingClientRect();
          return {src: String(node.src || ""), left: rect.left, top: rect.top, width: rect.width};
        }).find((item) => /huodong\.taobao\.com/.test(item.src) && item.width > 200);
        return {left: Math.round(row?.left || 0), top: Math.round(row?.top || 0)};
      },
    }).catch(() => [{result: {left: 0, top: 0}}]);
    const offset = offsetRaw?.result || {left: 0, top: 0};

    /** 2026-12-31 光合夜间批次：46 条成功后，平台"淘宝甜橙内容电商Agent"促销浮层出现，
     *  挡住上传区和添加商品按钮，后面 32 条全部报「点了上传区但没有弹出选文件框」。
     *  提示词没出问题，是页面被浮层遮住；这里按浮层内独有的活动文案找到整个推广层，
     *  隐藏后再做上传/加商品（不点"点击免费体验"，也不误伤编辑器表单）。 */
    const dismissContentPromo = async () => {
      try {
        const results = await chrome.scripting.executeScript({
          target: {tabId: workTabId, allFrames: true},
          func: () => {
            const promoText = /淘宝甜橙内容电商Agent|甜橙发节日好内容|瓜分千万流量池|点击免费体验/;
            const formText = /发布视频|视频描述|添加商品|选择商品/;
            const visible = (node) => {
              if (!node) return false;
              const rect = node.getBoundingClientRect();
              const style = getComputedStyle(node);
              return rect.width > 4 && rect.height > 4 && style.display !== "none"
                && style.visibility !== "hidden" && Number(style.opacity) > 0;
            };
            const hits = [...document.querySelectorAll("body *")].filter((node) => {
              if (!visible(node)) return false;
              const text = (node.innerText || "").trim();
              return Boolean(text) && text.length <= 3000 && promoText.test(text) && !formText.test(text);
            });
            const roots = new Set();
            for (const hit of hits) {
              let root = hit;
              while (root.parentElement && root.parentElement !== document.body) {
                const parent = root.parentElement;
                const text = (parent.innerText || "").trim();
                if (!text || text.length > 4000 || formText.test(text)) break;
                root = parent;
              }
              if (root && root !== document.body && root !== document.documentElement) roots.add(root);
            }
            for (const root of roots) root.style.setProperty("display", "none", "important");
            return {hidden: roots.size, matches: hits.length};
          },
        }).catch(() => []);
        return (results || []).reduce((best, row) => {
          const value = row?.result || {};
          return Number(value.hidden || 0) > Number(best.hidden || 0) ? value : best;
        }, {hidden: 0, matches: 0});
      } catch {
        return {hidden: 0, matches: 0};
      }
    };

    // debugger 已经在导航前 attach 过，这里只补 DOM 域和前台化
    await chrome.debugger.sendCommand(target, "DOM.enable").catch(() => {});
    await chrome.debugger.sendCommand(target, "Page.handleJavaScriptDialog", {accept: true}).catch(() => {});
    await chrome.windows.update((await chrome.tabs.get(workTabId)).windowId, {focused: true}).catch(() => {});
    await chrome.debugger.sendCommand(target, "Page.bringToFront").catch(() => {});
    try {
      await chrome.debugger.sendCommand(target, "Page.setInterceptFileChooserDialog", {enabled: true}).catch(() => {});
      // 上一次执行可能留下弹层，先按 Esc 清干净再动手
      for (const type of ["keyDown", "keyUp"]) {
        await chrome.debugger.sendCommand(target, "Input.dispatchKeyEvent",
          {type, key: "Escape", code: "Escape", windowsVirtualKeyCode: 27}).catch(() => {});
      }
      await new Promise((resolve) => setTimeout(resolve, 600));
      // 编辑器帧会在页面内部重建（frameId 会变），注入失败要自动换新帧重试
      let currentTarget = frameTarget;
      let currentFrameId = editorFrame?.frameId;
      const refreshFrame = async () => {
        const results = await chrome.scripting.executeScript({
          target: {tabId: workTabId, allFrames: true}, func: editorLinked,
        }).catch(() => []);
        const rows = (results || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
        const hit = rows.find((row) => row.ready) || null;
        currentFrameId = hit?.frameId;
        currentTarget = hit?.frameId !== undefined
          ? {tabId: workTabId, frameIds: [hit.frameId]} : {tabId: workTabId};
        return currentTarget;
      };
      const runInFrame = async (func, args = []) => {
        for (let attempt = 0; attempt < 3; attempt += 1) {
          try {
            const [out] = await chrome.scripting.executeScript({target: currentTarget, args, func});
            return out?.result;
          } catch (error) {
            const message = String(error.message || error);
            if (attempt < 2 && /No frame with id|frame was removed|Frame with ID/i.test(message)) {
              await refreshFrame();
              continue;
            }
            throw error;
          }
        }
        return null;
      };
      /** 重新量编辑器 iframe 在顶层视口里的位置和缩放：页面一滚、或 iframe 被 CSS 缩放，
       *  之前记的偏移就失效了。缩放比必须带上，否则小目标（勾选框）会点空。 */
      const refreshOffset = async () => {
        const [fresh] = await chrome.scripting.executeScript({
          target: {tabId: workTabId},
          func: () => {
            const row = [...document.querySelectorAll("iframe")].map((node) => {
              const rect = node.getBoundingClientRect();
              return {src: String(node.src || ""), left: rect.left, top: rect.top,
                width: rect.width, height: rect.height};
            }).find((item) => /huodong\.taobao\.com/.test(item.src) && item.width > 200);
            return row ? {left: Math.round(row.left), top: Math.round(row.top),
              width: Math.round(row.width), height: Math.round(row.height)} : null;
          },
        }).catch(() => [{result: null}]);
        if (fresh?.result) {
          offset.left = fresh.result.left;
          offset.top = fresh.result.top;
          offset.width = fresh.result.width;
          offset.height = fresh.result.height;
        }
        // 帧内视口尺寸：显示宽 / 帧内宽 = 缩放比
        const inner = await runInFrame(() => ({w: window.innerWidth, h: window.innerHeight}))
          .catch(() => null);
        if (inner?.w && offset.width) {
          offset.scaleX = offset.width / inner.w;
          offset.scaleY = offset.height && inner.h ? offset.height / inner.h : offset.scaleX;
        }
        return offset;
      };
      /** 帧内坐标 → 顶层视口坐标（含 iframe 位置与缩放）。 */
      const toTopLevel = (base, x, y) => ({
        x: Math.round((base?.left || 0) + x * (base?.scaleX || 1)),
        y: Math.round((base?.top || 0) + y * (base?.scaleY || 1)),
      });
      const clickAt = async (x, y) => {
        await refreshOffset();
        const point = toTopLevel(offset, x, y);
        const base = {...point, button: "left", clickCount: 1};
        await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent",
          {type: "mouseMoved", x: base.x, y: base.y});
        await new Promise((resolve) => setTimeout(resolve, 120));
        await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mousePressed", ...base});
        await new Promise((resolve) => setTimeout(resolve, 80));
        await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mouseReleased", ...base});
      };
      const insertText = async (text) => {
        await chrome.debugger.sendCommand(target, "Input.insertText", {text: String(text)});
      };
      /** 发一个真实按键（keyDown+char+keyUp）。带 text 才会触发 keypress，很多按钮只认这个。 */
      const pressKey = async (key, code, keyCode, modifiers = 0) => {
        const text = key === "Enter" ? "\r" : key === " " ? " " : "";
        await chrome.debugger.sendCommand(target, "Input.dispatchKeyEvent",
          {type: text ? "keyDown" : "rawKeyDown", key, code, windowsVirtualKeyCode: keyCode,
            nativeVirtualKeyCode: keyCode, modifiers, ...(text ? {text} : {})}).catch(() => {});
        if (text) {
          await chrome.debugger.sendCommand(target, "Input.dispatchKeyEvent",
            {type: "char", text, modifiers}).catch(() => {});
        }
        await chrome.debugger.sendCommand(target, "Input.dispatchKeyEvent",
          {type: "keyUp", key, code, windowsVirtualKeyCode: keyCode, nativeVirtualKeyCode: keyCode, modifiers})
          .catch(() => {});
        await new Promise((resolve) => setTimeout(resolve, 150));
      };
      /** 清空当前聚焦的输入框/富文本（先全选再删除）。 */
      const clearFocused = async () => {
        await chrome.debugger.sendCommand(target, "Input.dispatchKeyEvent",
          {type: "rawKeyDown", key: "a", code: "KeyA", windowsVirtualKeyCode: 65, modifiers: 2}).catch(() => {});
        await chrome.debugger.sendCommand(target, "Input.dispatchKeyEvent",
          {type: "keyUp", key: "a", code: "KeyA", windowsVirtualKeyCode: 65, modifiers: 2}).catch(() => {});
        await new Promise((resolve) => setTimeout(resolve, 200));
        await pressKey("Backspace", "Backspace", 8);
        await new Promise((resolve) => setTimeout(resolve, 300));
      };
      /** 用 Tab 把焦点移到某个按钮上（不依赖坐标，弹层遮罩/偏移都不影响）。 */
      const pressTabUntil = async (label, maxTabs = 40) => {
        for (let index = 0; index < maxTabs; index += 1) {
          await pressKey("Tab", "Tab", 9);
          const rows = await chrome.scripting.executeScript({
            target: {tabId: workTabId, allFrames: true},
            func: () => {
              const node = document.activeElement;
              if (!node) return null;
              const text = String(node.innerText || node.value || "").replace(/\s+/g, " ").trim().slice(0, 24);
              return {tag: String(node.tagName || "").toLowerCase(), text};
            },
          }).catch(() => []);
          const active = (rows || []).map((row) => row.result).filter(Boolean)
            .find((row) => row.text && row.text.includes(label));
          if (active) return {ok: true, tabs: index + 1, active};
        }
        return {ok: false};
      };

      const dialogInfo = async (titles = ["选择图片"]) => {
        const results = await chrome.scripting.executeScript({
          target: {tabId: workTabId, allFrames: true},
          args: [titles],
          func: (wanted) => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 1
              && node.getBoundingClientRect().width > 2);
            const hit = [...document.querySelectorAll("div, section, aside, main, form")]
              .filter(visible)
              .filter((node) => {
                const text = textOf(node);
                if (!wanted.some((title) => text.includes(title))) return false;
                // 选品弹层的独有文案：用来和「编辑器里的关联商品区块」区分开，
                // 否则弹层关了还会被页面文案骗成「还开着」
                const isProductDialog = wanted.some((title) => /关联商品|选择商品|商品列表/.test(title));
                if (isProductDialog) return /已选商品|最多添加/.test(text);
                return /确定|取消|完成|添加|下一步|保存/.test(text) && text.length > 8;
              })
              .map((node) => {
                const rect = node.getBoundingClientRect();
                return {node, area: Math.round(rect.width * rect.height), width: Math.round(rect.width)};
              })
              .filter((row) => row.width > 200)
              .sort((left, right) => left.area - right.area)[0];
            if (!hit) return null;
            const box = hit.node;
            const rectOf = (node) => {
              const rect = node.getBoundingClientRect();
              return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
                w: Math.round(rect.width), h: Math.round(rect.height)};
            };
            const buttons = [];
            const actions = [];
            const seen = new Set();
            // 元素中心点可能被别的层盖住（弹层动画/隐藏模板），必须用 elementFromPoint 验证落点
            const verifiedPoint = (node) => {
              const rect = node.getBoundingClientRect();
              const x0 = rect.left;
              const y0 = rect.top;
              const w = rect.width;
              const h = rect.height;
              const probes = [
                [x0 + w / 2, y0 + h / 2], [x0 + w * 0.3, y0 + h / 2], [x0 + w * 0.7, y0 + h / 2],
                [x0 + w / 2, y0 + h * 0.3], [x0 + w / 2, y0 + h * 0.7],
              ];
              for (const [x, y] of probes) {
                const hit = document.elementFromPoint(x, y);
                if (hit && (hit === node || node.contains(hit))) {
                  return {x: Math.round(x), y: Math.round(y), w: Math.round(w), h: Math.round(h)};
                }
              }
              return null;
            };
            for (const node of box.querySelectorAll("button, [role='button'], div, span, a")) {
              if (!visible(node)) continue;
              const text = textOf(node);
              if (!text || text.length > 14) continue;
              const pos = verifiedPoint(node);
              const fallback = rectOf(node);
              const key = `${text}@${fallback.x},${fallback.y}`;
              if (seen.has(key)) continue;
              seen.add(key);
              const row = {text, pos: pos || fallback, verified: Boolean(pos),
                cls: String(node.className || "").slice(0, 40)};
              buttons.push(row);
              // 操作按钮单独一份，避免被左侧文件夹列表挤掉
              if (/确定|本地上传|取消|下一步|保存|搜索/.test(text)) actions.push(row);
            }
            const inputs = [...box.querySelectorAll("input")].filter(visible).map((node) => ({
              placeholder: node.getAttribute("placeholder") || "", value: String(node.value || "").slice(0, 30),
              pos: rectOf(node),
            }));
            return {url: location.href, text: textOf(box).slice(0, 240),
              buttons: buttons.slice(0, 40), actions: actions.slice(0, 20), inputs,
              rows: box.querySelectorAll("img").length,
              selected: (textOf(box).match(/确定\s*[（(](\d+)[）)]/) || [])[1] || ""};
          },
        }).catch(() => []);
        const hit = (results || []).find((row) => row.result);
        if (!hit) return {open: false};
        const state = hit.result;
        // 弹层多半在编辑器帧里再嵌的跨域 iframe（素材库）里：在编辑器帧里找同名 iframe 的矩形，
        // 叠加编辑器帧自身在顶层页面的偏移，才能算出顶层视口坐标。
        let framePos = {left: 0, top: 0};
        if (hit.frameId === currentFrameId) {
          await refreshOffset();
          framePos = {left: offset.left, top: offset.top,
            scaleX: offset.scaleX, scaleY: offset.scaleY, width: offset.width, height: offset.height};
        } else {
          let host = "";
          try { host = new URL(String(state.url || "")).host; } catch { host = ""; }
          const nested = host ? await runInFrame((hint) => {
            const rows = [...document.querySelectorAll("iframe")].map((node) => {
              const rect = node.getBoundingClientRect();
              return {src: String(node.src || ""), left: Math.round(rect.left), top: Math.round(rect.top),
                width: Math.round(rect.width)};
            }).filter((row) => row.width > 100);
            return rows.find((row) => row.src.includes(hint)) || null;
          }, [host]) : null;
          framePos = nested
            ? {left: offset.left + nested.left, top: offset.top + nested.top}
            : await frameOffset(hit.frameId);
        }
        return {open: true, frameId: hit.frameId, offset: framePos, ...state};
      };
      /** 用 DOM.getFrameOwner + getBoxModel 算某个帧在顶层视口里的偏移（嵌套跨域 iframe 也能算对）。 */
      const frameOffset = async (frameId) => {
        if (frameId === undefined) return {left: 0, top: 0};
        try {
          const owner = await chrome.debugger.sendCommand(target, "DOM.getFrameOwner", {frameId});
          const model = await chrome.debugger.sendCommand(target, "DOM.getBoxModel",
            {backendNodeId: owner?.backendNodeId});
          const quad = model?.model?.content || model?.model?.border || [];
          if (quad.length >= 2) {
            return {left: Math.round(quad[0]), top: Math.round(quad[1])};
          }
        } catch { /* 跨域或已卸载，退回 0 偏移 */ }
        return {left: 0, top: 0};
      };
      /** 找到元素 → 滚到中间 → 等滚动停 → 重新量坐标 → 真实点击。 */
      const clickText = async (label, exact = true) => {
        const measure = (scroll) => runInFrame((args) => {
          const {want, isExact, doScroll} = args;
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 1
            && node.getBoundingClientRect().width > 2 && node.getBoundingClientRect().height > 2);
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const candidates = [...document.querySelectorAll("div, span, button, a")]
            .filter(visible)
            .filter((item) => (isExact ? textOf(item) === want : textOf(item).includes(want)));
          if (!candidates.length) return null;
          const pointOf = (node) => {
            const rect = node.getBoundingClientRect();
            const probes = [
              [rect.left + rect.width / 2, rect.top + rect.height / 2],
              [rect.left + rect.width * 0.3, rect.top + rect.height / 2],
              [rect.left + rect.width * 0.7, rect.top + rect.height / 2],
            ];
            for (const [x, y] of probes) {
              const hit = document.elementFromPoint(x, y);
              if (hit && (hit === node || node.contains(hit))) {
                return {x: Math.round(x), y: Math.round(y)};
              }
            }
            return null;
          };
          let chosen = null;
          let point = null;
          for (const node of candidates) {
            point = pointOf(node);
            if (point) { chosen = node; break; }
          }
          if (!chosen) {
            chosen = candidates.sort((left, right) => {
              const a = left.getBoundingClientRect();
              const b = right.getBoundingClientRect();
              return b.width * b.height - a.width * a.height;
            })[0];
            const rect = chosen.getBoundingClientRect();
            point = {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
          }
          if (doScroll) chosen.scrollIntoView({block: "center"});
          return point;
        }, [{want: label, isExact: exact, doScroll: scroll}]);
        const first = await measure(true);
        if (!first) return null;
        await new Promise((resolve) => setTimeout(resolve, 600));
        const settled = (await measure(false)) || first;
        await clickAt(settled.x, settled.y);
        return settled;
      };
      const clickInDialog = async (dialog, pos) => {
        const point = toTopLevel(dialog.offset || {}, pos.x, pos.y);
        const base = {...point, button: "left", clickCount: 1};
        await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent",
          {type: "mouseMoved", x: base.x, y: base.y});
        await new Promise((resolve) => setTimeout(resolve, 120));
        await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mousePressed", ...base});
        await new Promise((resolve) => setTimeout(resolve, 80));
        await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mouseReleased", ...base});
      };
      /** 在指定帧里用页面内事件点某个文字（不依赖坐标，规避 zoom/缩放造成的偏移）。 */
      const jsClickInFrame = async (frameId, label) => {
        const [out] = await chrome.scripting.executeScript({
          target: {tabId: workTabId, frameIds: [frameId]},
          args: [label],
          func: (want) => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 1
              && node.getBoundingClientRect().width > 2);
            const candidates = [...document.querySelectorAll("button, [role='button'], div, span, a")]
              .filter(visible).filter((node) => textOf(node) === want);
            if (!candidates.length) return {ok: false, why: "没找到"};
            const node = candidates.sort((left, right) => {
              const a = left.getBoundingClientRect();
              const b = right.getBoundingClientRect();
              return b.width * b.height - a.width * a.height;
            })[0];
            node.scrollIntoView({block: "center"});
            const rect = node.getBoundingClientRect();
            const base = {bubbles: true, cancelable: true,
              clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2, view: window};
            for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
              const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
              node.dispatchEvent(new EventType(type, base));
            }
            if (typeof node.click === "function") node.click();
            return {ok: true, text: textOf(node).slice(0, 12),
              pos: {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)}};
          },
        }).catch(() => [null]);
        return out?.result || {ok: false, why: "注入失败"};
      };
      /** 取某帧里若干文字目标的「已验证点」：元素中心必须能通过 elementFromPoint 命中自己。 */
      const verifiedTargets = async (frameId, labels) => {
        const [out] = await chrome.scripting.executeScript({
          target: {tabId: workTabId, frameIds: [frameId]},
          args: [labels],
          func: (wanted) => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
            const clean = (node) => {
              if (!node) return false;
              const rect = node.getBoundingClientRect();
              if (rect.width < 2 || rect.height < 2) return false;
              const style = getComputedStyle(node);
              return style.visibility !== "hidden" && style.display !== "none" && style.opacity !== "0";
            };
            const pointOf = (node) => {
              const rect = node.getBoundingClientRect();
              const probes = [
                [rect.left + rect.width / 2, rect.top + rect.height / 2],
                [rect.left + rect.width * 0.35, rect.top + rect.height / 2],
                [rect.left + rect.width * 0.65, rect.top + rect.height / 2],
                [rect.left + rect.width / 2, rect.top + rect.height * 0.35],
                [rect.left + rect.width / 2, rect.top + rect.height * 0.65],
              ];
              for (const [x, y] of probes) {
                const hit = document.elementFromPoint(x, y);
                if (hit && (hit === node || node.contains(hit))) return {x: Math.round(x), y: Math.round(y)};
              }
              return null;
            };
            const result = {};
            const debug = {};
            for (const label of wanted) {
              // 平台按钮常带计数，例如「确定（1）」，所以按前缀匹配（限制长度防止误抓父容器）
              const nodes = [...document.querySelectorAll("button, [role='button'], div, span, a")]
                .filter(clean).filter((node) => {
                  const text = textOf(node);
                  return text === label || (text.startsWith(label) && text.length <= label.length + 6);
                });
              const rows = [];
              let point = null;
              const collect = (nodes, doScroll) => {
                let found = null;
                for (const node of nodes) {
                  if (doScroll) {
                    try { node.scrollIntoView({block: "center"}); } catch { /* 忽略 */ }
                  }
                  const rect = node.getBoundingClientRect();
                  const hit = pointOf(node);
                  rows.push({tag: node.tagName.toLowerCase(), w: Math.round(rect.width), h: Math.round(rect.height),
                    x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
                    ok: Boolean(hit), cls: String(node.className || "").slice(0, 26)});
                  if (hit && !found) found = hit;
                }
                return found;
              };
              // 先按当前布局量（滚动会改变位置，把已量好的点弄失效）；都不行才滚动查找
              point = collect(nodes, false);
              if (!point && nodes.length) point = collect(nodes, true);
              result[label] = point;
              debug[label] = {count: nodes.length, rows: rows.slice(0, 4),
                viewport: {w: window.innerWidth, h: window.innerHeight}};
            }
            return {points: result, debug, url: location.href};
          },
        }).catch((error) => [{result: {points: {}, debug: {error: String(error.message || error).slice(0, 120)}}}]);
        return out?.result || {points: {}, debug: {}};
      };
      /** 弹层里前 N 张图片缩略图的已验证点（本地上传走不通时，直接从素材库选图）。 */
      const thumbnailPoints = async (frameId, limit = 3) => {
        const [out] = await chrome.scripting.executeScript({
          target: {tabId: workTabId, frameIds: [frameId]},
          args: [limit],
          func: (max) => {
            const points = [];
            for (const node of document.querySelectorAll("img")) {
              const rect = node.getBoundingClientRect();
              if (rect.width < 40 || rect.height < 40) continue;
              const style = getComputedStyle(node);
              if (style.visibility === "hidden" || style.display === "none") continue;
              const cx = rect.left + rect.width / 2;
              const cy = rect.top + rect.height / 2;
              const hit = document.elementFromPoint(cx, cy);
              if (!hit || !(hit === node || node.parentElement?.contains(hit) || hit.contains(node))) continue;
              if (points.some((row) => Math.abs(row.x - cx) < 8 && Math.abs(row.y - cy) < 8)) continue;
              points.push({x: Math.round(cx), y: Math.round(cy), w: Math.round(rect.width),
                alt: String(node.alt || "").slice(0, 20)});
              if (points.length >= max) break;
            }
            return points;
          },
        }).catch(() => [null]);
        return out?.result || [];
      };
      /** 用 CDP DOM 域直接定位元素并按其 quad 中心点击：
       *  坐标由浏览器给，不受我这边的 iframe 偏移计算影响。 */
      const clickByDomText = async (texts) => {
        const list = Array.isArray(texts) ? texts : [texts];
        for (const text of list) {
          let search = null;
          try {
            search = await chrome.debugger.sendCommand(target, "DOM.performSearch", {query: text});
          } catch { continue; }
          if (!search?.resultCount) {
            if (search?.searchId) {
              await chrome.debugger.sendCommand(target, "DOM.discardSearchResults", {searchId: search.searchId})
                .catch(() => {});
            }
            continue;
          }
          let nodeIds = [];
          try {
            const got = await chrome.debugger.sendCommand(target, "DOM.getSearchResults",
              {searchId: search.searchId, fromIndex: 0, toIndex: Math.min(search.resultCount, 20)});
            nodeIds = got?.nodeIds || [];
          } catch { nodeIds = []; }
          await chrome.debugger.sendCommand(target, "DOM.discardSearchResults", {searchId: search.searchId})
            .catch(() => {});
          for (const nodeId of nodeIds) {
            const box = await chrome.debugger.sendCommand(target, "DOM.getBoxModel", {nodeId})
              .catch(() => null);
            const quad = box?.model?.content || box?.model?.border;
            if (!quad || quad.length < 8) continue;
            const cx = Math.round((quad[0] + quad[2] + quad[4] + quad[6]) / 4);
            const cy = Math.round((quad[1] + quad[3] + quad[5] + quad[7]) / 4);
            if (cx <= 0 || cy <= 0) continue;
            const base = {x: cx, y: cy, button: "left", clickCount: 1};
            await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent",
              {type: "mouseMoved", x: cx, y: cy}).catch(() => {});
            await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent",
              {type: "mousePressed", ...base}).catch(() => {});
            await new Promise((resolve) => setTimeout(resolve, 90));
            await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent",
              {type: "mouseReleased", ...base}).catch(() => {});
            return {ok: true, text, x: cx, y: cy, nodes: nodeIds.length};
          }
        }
        return {ok: false};
      };
      /** 在弹层所在帧里用完整鼠标序列激活某个按钮（有些组件只认 pointerdown/click，不认坐标点击）。 */
      const activateInFrame = async (frameId, label) => {
        const [out] = await chrome.scripting.executeScript({
          target: {tabId: workTabId, frameIds: [frameId]},
          args: [label],
          func: (want) => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
            const nodes = [...document.querySelectorAll("button, [role='button'], div, span, a")]
              .filter((node) => {
                const text = textOf(node);
                return text === want || (text.startsWith(want) && text.length <= want.length + 6);
              })
              .filter((node) => {
                const rect = node.getBoundingClientRect();
                return rect.width > 1 && rect.height > 1;
              })
              .sort((left, right) => {
                const a = left.getBoundingClientRect();
                const b = right.getBoundingClientRect();
                return b.width * b.height - a.width * a.height;
              });
            // 优先真正的 button（弹层确认按钮就是 button），别点到里面那个 28×14 的文字 span
            const buttons = nodes.filter((node) => node.tagName === "BUTTON");
            const node = (buttons.length ? buttons : nodes)[0];
            if (!node) return {ok: false, why: "没找到"};
            node.scrollIntoView({block: "center"});
            const rect = node.getBoundingClientRect();
            const base = {bubbles: true, cancelable: true, composed: true,
              clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2,
              view: window, button: 0, buttons: 1, pointerId: 1, pointerType: "mouse", isPrimary: true};
            for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown",
              "pointerup", "mouseup", "click"]) {
              const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
              node.dispatchEvent(new EventType(type, base));
            }
            if (typeof node.click === "function") node.click();
            return {ok: true, text: textOf(node).slice(0, 12),
              w: Math.round(rect.width), h: Math.round(rect.height), tag: node.tagName.toLowerCase()};
          },
        }).catch(() => [null]);
        return out?.result || {ok: false, why: "注入失败"};
      };
      /** 跨所有帧找按钮并用真实鼠标点它（弹层可能在任意嵌套 iframe 里，帧 id 还会变）。 */
      const clickLabelEverywhere = async (labels) => {
        const frames = await chrome.scripting.executeScript({
          target: {tabId: workTabId, allFrames: true}, func: editorLinked,
        }).catch(() => []);
        const metas = (frames || []).map((row) => ({frameId: row.frameId, url: String(row.result?.url || "")}));
        const ordered = [{frameId: currentFrameId, url: ""}, ...metas].filter((row) => row.frameId !== undefined);
        for (const meta of ordered) {
          await new Promise((resolve) => setTimeout(resolve, 250));
          const probed = await verifiedTargets(meta.frameId, labels);
          const points = probed.points || {};
          for (const label of labels) {
            const point = points[label];
            if (!point) continue;
            let base = {left: 0, top: 0};
            if (meta.frameId === currentFrameId) {
              await refreshOffset();
              base = {left: offset.left, top: offset.top, scaleX: offset.scaleX, scaleY: offset.scaleY};
            } else {
              let host = "";
              try { host = new URL(meta.url).host; } catch { host = ""; }
              const nested = host ? await runInFrame((hint) => {
                const rows = [...document.querySelectorAll("iframe")].map((node) => {
                  const rect = node.getBoundingClientRect();
                  return {src: String(node.src || ""), left: Math.round(rect.left), top: Math.round(rect.top),
                    width: Math.round(rect.width)};
                }).filter((row) => row.width > 100);
                return rows.find((row) => row.src.includes(hint)) || null;
              }, [host]) : null;
              base = nested ? {left: offset.left + nested.left, top: offset.top + nested.top}
                : await frameOffset(meta.frameId);
            }
            await clickInDialog({offset: base}, point);
            return {frameId: meta.frameId, label, point, offset: base};
          }
        }
        return null;
      };
      /** 坐标兜底：多倍率探测找能真正命中目标的点，再发真实鼠标事件。 */
      const probeClickInFrame = async (frameId, label) => {
        const probes = await chrome.scripting.executeScript({
          target: {tabId: workTabId, frameIds: [frameId]},
          args: [label],
          func: (want) => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 1
              && node.getBoundingClientRect().width > 2);
            const node = [...document.querySelectorAll("button, [role='button'], div, span, a")]
              .filter(visible).filter((item) => textOf(item) === want)
              .sort((left, right) => {
                const a = left.getBoundingClientRect();
                const b = right.getBoundingClientRect();
                return b.width * b.height - a.width * a.height;
              })[0];
            if (!node) return null;
            const rect = node.getBoundingClientRect();
            const cx = rect.left + rect.width / 2;
            const cy = rect.top + rect.height / 2;
            for (const scale of [1, 0.5, 0.6, 0.67, 0.75, 0.8, 0.9, 1.1, 1.25, 1.33, 1.5, 2]) {
              const hit = document.elementFromPoint(cx * scale, cy * scale);
              if (hit && (hit === node || node.contains(hit))) {
                return {x: Math.round(cx * scale), y: Math.round(cy * scale), scale};
              }
            }
            return {x: Math.round(cx), y: Math.round(cy), scale: 1, unverified: true};
          },
        }).catch(() => [null]);
        const point = probes?.[0]?.result;
        if (!point) return null;
        const base = {x: offset.left + point.x, y: offset.top + point.y, button: "left", clickCount: 1};
        await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent",
          {type: "mouseMoved", x: base.x, y: base.y});
        await new Promise((resolve) => setTimeout(resolve, 100));
        await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mousePressed", ...base});
        await new Promise((resolve) => setTimeout(resolve, 80));
        await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mouseReleased", ...base});
        return point;
      };

      // 1) 视频：点上传区 → 拦下选文件框 → 塞本地 mp4 → 等转码/封面就绪
      if (form === "video") {
        const promo = await dismissContentPromo();
        if (promo.hidden) record("关闭平台促销浮层", true,
          `已隐藏 ${promo.hidden} 个遮住上传区的平台活动浮层（命中文案 ${promo.matches} 处）`);
        const videoPath = String(payload.video_path || "");
        const spot = await runInFrame(() => {
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const node = [...document.querySelectorAll("div, span, button")]
            .filter(visible)
            .filter((item) => {
              const text = textOf(item);
              return /点击上传视频/.test(text) || /^上传视频$/.test(text);
            })
            .sort((left, right) => {
              const a = left.getBoundingClientRect();
              const b = right.getBoundingClientRect();
              return a.width * a.height - b.width * b.height;
            })[0];
          if (!node) return null;
          node.scrollIntoView({block: "center"});
          const rect = node.getBoundingClientRect();
          return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
            w: Math.round(rect.width), h: Math.round(rect.height)};
        });
        if (!videoPath) {
          record("上传视频", false, "任务没有可用的本地视频文件（video.mp4）");
        } else if (!spot) {
          record("上传视频", false, "没找到上传视频区域");
        } else {
          const chooser = new Promise((resolve) => chooserWaiters.push(resolve));
          await new Promise((resolve) => setTimeout(resolve, 500));
          await clickAt(spot.x, spot.y);
          let params = await Promise.race([chooser, new Promise((resolve) => setTimeout(() => resolve(null), 5000))]);
          let directInput = false;
          if (!params?.backendNodeId) {
            // 有的版本点上传区不弹选文件框，直接找隐藏的 file input 塞
            const injected = await chrome.scripting.executeScript({
              target: {tabId: workTabId, allFrames: true},
              func: () => {
                const input = document.querySelector('input[type="file"]');
                if (!input) return false;
                input.setAttribute("data-dsh-video-input", "1");
                return true;
              },
            }).catch(() => []);
            const marked = (injected || []).find((row) => row.result);
            if (marked) {
              // 2026-12-31：原来这里只是打了标记却没把文件真正塞进去，导致后续整批
              // 「点了上传区但没有弹出选文件框」。改为在标记所在 frame 建隔离上下文，
              // 取 input 的 objectId，再用 DOM.setFileInputFiles 直接写本地视频路径。
              try {
                const world = await chrome.debugger.sendCommand(target, "Page.createIsolatedWorld",
                  {frameId: marked.frameId, worldName: "dsh-video-upload"});
                const picked = await chrome.debugger.sendCommand(target, "Runtime.evaluate", {
                  contextId: world.executionContextId, returnByValue: false,
                  expression: 'document.querySelector(\'input[type="file"][data-dsh-video-input="1"]\')',
                });
                if (picked?.result?.objectId) {
                  params = {objectId: picked.result.objectId};
                  directInput = true;
                }
              } catch { /* 下面仍按失败记录，不阻断其它步骤留证据 */ }
            }
          }
          if (params?.backendNodeId || params?.objectId) {
            const fileTarget = params.backendNodeId
              ? {backendNodeId: params.backendNodeId} : {objectId: params.objectId};
            await chrome.debugger.sendCommand(target, "DOM.setFileInputFiles",
              {files: [videoPath], ...fileTarget});
            record("上传视频-选文件", true,
              `已塞入 ${videoPath.split("\\").pop()}（${directInput ? "直接写入隐藏 file input" : `${spot.w}×${spot.h}`}）`);
          } else {
            record("上传视频-选文件", false, "点了上传区但没有弹出选文件框");
          }
          // 等上传/转码：页面从「等待视频上传」变成有封面/时长
          const deadline = Date.now() + 120000;
          let state = {};
          while (Date.now() < deadline) {
            state = await runInFrame(() => {
              const text = (document.body.innerText || "").replace(/\s+/g, " ");
              const uploading = /等待视频上传|上传中|转码中|处理中/.test(text);
              const hasCover = /视频封面/.test(text) && !/等待视频上传/.test(text);
              const video = document.querySelector("video");
              return {uploading, hasCover, videoSrc: Boolean(video && video.currentSrc),
                duration: video ? Math.round(video.duration || 0) : 0, sample: text.slice(0, 120)};
            }).catch(() => ({}));
            if (!state?.uploading && (state?.hasCover || state?.videoSrc)) break;
            await new Promise((resolve) => setTimeout(resolve, 3000));
          }
          shots.videoUploaded = await snapShot(config, target, "editor-video-uploaded");
          record("上传视频", Boolean(state?.hasCover || state?.videoSrc),
            `封面${state?.hasCover ? "已生成" : "未生成"}｜时长 ${state?.duration || 0}s｜${String(state?.sample || "").slice(0, 60)}`);
        }
      }

      // 1) 图片：点上传区 → 平台弹出「选择图片」素材库 → 本地上传 / 确定
      if (form === "image") {
        const imagePath = String(payload.image_path || "");
        // 买家秀要一次传 4 张：image_paths 优先，多个文件一起塞进 file input
        const imagePaths = (Array.isArray(payload.image_paths) ? payload.image_paths : [])
          .map((value) => String(value || "")).filter(Boolean);
        const uploadFiles = imagePaths.length ? imagePaths : (imagePath ? [imagePath] : []);
        const box = await runInFrame(() => {
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 1
            && node.getBoundingClientRect().width > 2);
          const node = document.querySelector("#picture-upload-wrapper")
            || [...document.querySelectorAll("div, span, button")]
              .filter(visible).find((item) => /^(点击上传图片|上传图片)$/.test(
                (item.innerText || "").replace(/\s+/g, " ").trim()));
          if (!node) return null;
          node.scrollIntoView({block: "center"});
          const rect = node.getBoundingClientRect();
          return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
        });
        if (!box) {
          record("上传图片", false, "没找到上传图片区域");
        } else {
          const chooser = new Promise((resolve) => chooserWaiters.push(resolve));
          await new Promise((resolve) => setTimeout(resolve, 600));
          const settled = (await runInFrame(() => {
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 1
              && node.getBoundingClientRect().width > 2);
            const node = document.querySelector("#picture-upload-wrapper")
              || [...document.querySelectorAll("div, span, button")]
                .filter(visible).find((item) => /^(点击上传图片|上传图片)$/.test(
                  (item.innerText || "").replace(/\s+/g, " ").trim()));
            if (!node) return null;
            const rect = node.getBoundingClientRect();
            return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
          })) || box;
          await clickAt(settled.x, settled.y);
          await new Promise((resolve) => setTimeout(resolve, 2600));
          const dialog = await dialogInfo(["选择图片"]);
          shots.imageDialog = await snapShot(config, target, "editor-image-dialog");
          if (!dialog?.open) {
            record("上传图片", false, "点了上传区但没弹出素材库");
          } else {
            record("上传图片-弹层", true, `弹层：${String(dialog.text).slice(0, 60)}｜操作 ${(dialog.actions || []).map((row) => row.text).join("/")}｜图片 ${dialog.rows} 个｜已选 ${dialog.selected || 0}｜帧 ${String(dialog.url || "").slice(0, 60)}`);
            const uploadButton = (dialog.actions || []).filter((row) => /本地上传/.test(row.text))
              .sort((left, right) => (right.verified ? 1 : 0) - (left.verified ? 1 : 0))[0];
            // 诊断：把该帧里所有「本地上传」候选与几何信息打出来，坐标对不上时一眼能看出来
            const geo = await chrome.scripting.executeScript({
              target: {tabId: workTabId, frameIds: [dialog.frameId]},
              args: ["本地上传"],
              func: (want) => {
                const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
                const rows = [...document.querySelectorAll("button, [role='button'], div, span, a")]
                  .filter((node) => textOf(node) === want)
                  .map((node) => {
                    const rect = node.getBoundingClientRect();
                    const cx = Math.round(rect.left + rect.width / 2);
                    const cy = Math.round(rect.top + rect.height / 2);
                    const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
                    return {tag: node.tagName.toLowerCase(), w: Math.round(rect.width), h: Math.round(rect.height),
                      cx, cy, cls: String(node.className || "").slice(0, 30),
                      hit: hit ? `${hit.tagName.toLowerCase()}|${textOf(hit).slice(0, 8)}` : "空"};
                  });
                return {viewport: {w: window.innerWidth, h: window.innerHeight, dpr: window.devicePixelRatio},
                  scroll: {x: window.scrollX, y: window.scrollY}, candidates: rows.slice(0, 6)};
              },
            }).catch(() => [null]);
            record("弹层几何", true, JSON.stringify(geo?.[0]?.result || {}).slice(0, 300));
            // 本地上传会把弹层挂上遮罩（上传/处理中），遮罩在就点不动里面的按钮，
            // 所以默认直接从素材库选图；只有显式要上传时才走本地上传。
            const preferUpload = Boolean(payload.prefer_upload) || imagePaths.length > 0;
            if (preferUpload && uploadFiles.length && uploadButton) {
              // 「本地上传」必须用真实鼠标点击（浏览器要求用户手势才弹选文件框），
              // 坐标在弹层所在帧里整篇文档验证落点，避免拿到被遮挡的隐藏按钮。
              let how = "";
              const probed = await verifiedTargets(dialog.frameId, ["本地上传"]);
              const point = (probed.points || {})["本地上传"] || uploadButton.pos;
              await clickInDialog(dialog, point);
              how = `坐标 (${point.x},${point.y})`;
              let params = await Promise.race([chooser, new Promise((resolve) => setTimeout(() => resolve(null), 5000))]);
              if (params?.backendNodeId) {
                await chrome.debugger.sendCommand(target, "DOM.setFileInputFiles",
                  {files: uploadFiles, backendNodeId: params.backendNodeId});
                await new Promise((resolve) => setTimeout(resolve, 8000));
                record("上传图片-本地上传", true,
                  `已塞入 ${uploadFiles.length} 张：${uploadFiles.map((row) => row.split("\\").pop()).join("、").slice(0, 160)}（${how}）`);
                // 多图：塞完文件会弹「上传结果」层，右下角「完成」回到素材库（不点它素材库拿不到这 4 张）
                if (imagePaths.length >= 1) {
                  let finished = null;
                  for (let attempt = 0; attempt < 10 && !finished; attempt += 1) {
                    await new Promise((resolve) => setTimeout(resolve, 2500));
                    finished = await clickLabelEverywhere(["完成"]);
                  }
                  record("上传图片-上传完成", Boolean(finished),
                    finished ? `点「完成」帧 ${finished.frameId}（${finished.point.x},${finished.point.y}）`
                      : "没找到「完成」按钮");
                  await new Promise((resolve) => setTimeout(resolve, 2600));
                }
              } else {
                record("上传图片-本地上传", false, `点了本地上传但没有弹出选文件框（${how}）`);
              }
            }
            let afterUpload = await dialogInfo(["选择图片"]);
            // 多图：素材库里把刚传的 4 张勾上（新传的排最前），再点「确定（N）」
            if (afterUpload.open && imagePaths.length >= 1) {
              const thumbs = await thumbnailPoints(afterUpload.frameId, imagePaths.length);
              for (const point of thumbs) {
                await clickInDialog(afterUpload, point);
                await new Promise((resolve) => setTimeout(resolve, 800));
              }
              afterUpload = await dialogInfo(["选择图片"]);
              record("上传图片-勾选", Number(afterUpload.selected || 0) > 0,
                `点了 ${thumbs.length} 张，弹层「已选」${afterUpload.selected || 0}`);
            }
            if (afterUpload.open && imagePaths.length === 0) {
              const thumbs = await thumbnailPoints(afterUpload.frameId, 2);
              if (thumbs.length) {
                for (const point of thumbs) {
                  await clickInDialog(afterUpload, point);
                  await new Promise((resolve) => setTimeout(resolve, 900));
                }
                const picked = await dialogInfo(["选择图片"]);
                record("上传图片-选图", Number(picked.selected || 0) > 0,
                  `点选了 ${thumbs.length} 张，弹层「已选」${picked.selected || 0}`);
              } else {
                record("上传图片-选图", false, "素材库里没找到可点的图片");
              }
            }
            // 确定：候选点逐个试（弹层底部按钮常被遮挡/在视口外），以「弹层关闭 + 编辑器里图片数 > 0」为准
            let confirmed = false;
            let lastProbe = null;
            // 多图先跨帧真点一次「确定（N）」，比按坐标靠谱（底部按钮会被遮罩挡）
            if (afterUpload.open && imagePaths.length >= 1) {
              const byLabel = await clickLabelEverywhere(["确定"]);
              record("上传图片-确定-文本点", Boolean(byLabel),
                byLabel ? `点「确定」帧 ${byLabel.frameId}（${byLabel.point.x},${byLabel.point.y}）`
                  : "没找到「确定」");
              await new Promise((resolve) => setTimeout(resolve, 2400));
              confirmed = !(await dialogInfo(["选择图片"])).open;
            }
            const candidates = [];
            const probed = await verifiedTargets(afterUpload.frameId ?? dialog.frameId, ["确定"]);
            lastProbe = probed;
            if ((probed.points || {})["确定"]) candidates.push((probed.points || {})["确定"]);
            for (const row of afterUpload.actions || []) {
              if (/确定/.test(row.text) && row.pos) candidates.push(row.pos);
            }
            for (const point of candidates.slice(0, 5)) {
              if (confirmed) break;
              // 弹层高度会变（选完图后 footer 位置会动），每次点击前重新算一遍帧偏移
              const fresh = await dialogInfo(["选择图片"]);
              if (!fresh.open) {
                confirmed = true;
                break;
              }
              await clickInDialog(fresh, point);
              await new Promise((resolve) => setTimeout(resolve, 2400));
              confirmed = !(await dialogInfo(["选择图片"])).open;
            }
            if (!confirmed) {
              // 兜底：回车（带 text 才是真实按键），再按底部右侧的可见位置点一次
              await pressKey("Enter", "Enter", 13);
              await new Promise((resolve) => setTimeout(resolve, 2200));
              confirmed = !(await dialogInfo(["选择图片"])).open;
              if (!confirmed && (dialog.offset?.left || dialog.offset?.top)) {
                const visible = {x: (dialog.offset?.left || 0) + 963, y: (dialog.offset?.top || 0) + 700};
                await clickInDialog({offset: {left: 0, top: 0}}, visible);
                await new Promise((resolve) => setTimeout(resolve, 2600));
                confirmed = !(await dialogInfo(["选择图片"])).open;
              }
            }
            if (!confirmed) {
              // 再来几轮：上传刚结束时「确定」常被进度遮罩挡一次，等于空点
              for (let round = 0; round < 3 && !confirmed; round += 1) {
                await new Promise((resolve) => setTimeout(resolve, 2500));
                const fresh = await dialogInfo(["选择图片"]);
                if (!fresh.open) {
                  confirmed = true;
                  break;
                }
                const again = await verifiedTargets(fresh.frameId ?? dialog.frameId, ["确定"]);
                const point = (again.points || {})["确定"];
                if (!point) continue;
                await clickInDialog(fresh, point);
                await new Promise((resolve) => setTimeout(resolve, 2200));
                confirmed = !(await dialogInfo(["选择图片"])).open;
              }
            }
            if (!confirmed) {
              record("上传图片-确定", false,
                `点不到「确定」：${JSON.stringify(lastProbe?.debug || {}).slice(0, 420)}`);
            }
            if (confirmed) record("上传图片-确定", true, "已点「确定」并关闭弹层");
            const state = await runInFrame(() => {
              const text = (document.body.innerText || "").replace(/\s+/g, " ");
              const count = text.match(/\((\d+)\/9\)/);
              const dialogOpen = [...document.querySelectorAll(".next-dialog, [role='dialog']")]
                .some((node) => node.getBoundingClientRect().width > 1
                  && /选择图片|本地上传/.test(node.innerText || ""));
              return {count: count ? Number(count[1]) : 0, dialogOpen};
            });
            record("上传图片", (state?.count || 0) > 0, `图片 ${state?.count ?? 0}/9，弹层${state?.dialogOpen ? "还开着" : "已关闭"}`);
          }
        }
      }

      // 2) 标题（限 30 字，超了平台会截断）
      const title = String(task.title || "").slice(0, 30);
      if (title) {
        const ok = await runInFrame((value) => {
          const node = document.querySelector('input[placeholder*="标题"]');
          if (!node) return false;
          node.scrollIntoView({block: "center"});
          node.focus();
          node.select();
          return true;
        }, [title]);
        await new Promise((resolve) => setTimeout(resolve, 300));
        if (ok) await insertText(title);
        await new Promise((resolve) => setTimeout(resolve, 500));
        const actual = await runInFrame(() => {
          const node = document.querySelector('input[placeholder*="标题"]');
          return node ? node.value : "";
        });
        record("标题", String(actual || "") === title, `期望「${title}」，页面读到「${String(actual || "").slice(0, 40)}」`);
      }

      // 3) 正文 + 话题（Cangjie 富文本：聚焦隐藏 textarea 后用原生 insertText 输入）
      const caption = String(task.caption || "").slice(0, 1000);
      const tags = (task.tags || []).map((tag) => String(tag).replace(/^#/, "").trim()).filter(Boolean).slice(0, 6);
      // 2026-12-19：正文里已经带的话题别再拼一遍（服务端以前 guanghe_caption 会把话题补到正文末尾，
      // 这里又按 tags 拼一次 → 光合正文出现「#简约 #羽绒服 …」两行）。现在服务端只给纯正文，
      // 这里再做一次幂等兜底：正文里已有的 #话题 直接跳过。
      const present = new Set([...caption.matchAll(/#[^#\s，。,.!！?？；;]{1,16}/g)]
        .map((match) => match[0].toLowerCase()));
      const extra = tags.map((tag) => `#${tag}`).filter((tag) => !present.has(tag.toLowerCase()));
      const bodyText = caption + (extra.length ? "\n" + extra.join(" ") : "");
      if (bodyText.trim()) {
        const focused = await runInFrame((text) => {
          const box = document.querySelector(".richText-container") || document.querySelector('[data-cangjie-content]');
          if (!box) return {ok: false, why: "没有富文本容器"};
          box.scrollIntoView({block: "center"});
          const proxy = box.querySelector("textarea") || document.querySelector("textarea");
          if (proxy) proxy.focus();
          const content = box.querySelector("[data-cangjie-content]") || box;
          content.dispatchEvent(new PointerEvent("pointerdown", {bubbles: true}));
          content.dispatchEvent(new MouseEvent("mousedown", {bubbles: true}));
          content.dispatchEvent(new PointerEvent("pointerup", {bubbles: true}));
          content.dispatchEvent(new MouseEvent("mouseup", {bubbles: true}));
          content.dispatchEvent(new MouseEvent("click", {bubbles: true}));
          if (proxy) proxy.focus();
          return {ok: true, hasProxy: Boolean(proxy), want: text.length};
        }, [bodyText]);
        await new Promise((resolve) => setTimeout(resolve, 400));
        if (!focused?.ok) {
          record("正文", false, focused?.why || "聚焦失败");
        } else {
          // 复用的页面上可能还留着上一轮的文字，先全选删掉再输入，避免叠加
          const existing = await runInFrame(() => {
            const content = document.querySelector(".richText-container [data-cangjie-content]")
              || document.querySelector("[data-cangjie-content]");
            if (!content) return 0;
            const text = (content.innerText || "").replace(/\s+/g, " ").trim();
            // 占位提示不算内容
            return /^展开说说|说点什么|添加正文|写点什么/.test(text) ? 0 : text.length;
          });
          if (existing > 0) {
            await clearFocused();
            const left = await runInFrame(() => {
              const content = document.querySelector(".richText-container [data-cangjie-content]")
                || document.querySelector("[data-cangjie-content]");
              if (!content) return 0;
              const text = (content.innerText || "").replace(/\s+/g, " ").trim();
              return /^展开说说|说点什么|添加正文|写点什么/.test(text) ? 0 : text.length;
            });
            record("清空旧正文", left === 0, `原有 ${existing} 字，清空后 ${left} 字`);
          }
          await insertText(bodyText);
          await new Promise((resolve) => setTimeout(resolve, 900));
          const read = await runInFrame(() => {
            const content = document.querySelector(".richText-container [data-cangjie-content]")
              || document.querySelector("[data-cangjie-content]");
            const text = content ? (content.innerText || "").replace(/\s+/g, "") : "";
            const counter = (document.body.innerText || "").match(/(\d+)\/1000/);
            return {text, length: text.length, counter: counter ? Number(counter[1]) : null};
          });
          const wanted = bodyText.replace(/\s+/g, "").length;
          const got = read?.counter ?? read?.length ?? 0;
          record("正文", got >= Math.max(5, Math.floor(wanted * 0.9)), `期望 ${wanted} 字，页面 ${got} 字`);
          if (tags.length) {
            const hit = tags.filter((tag) => (read?.text || "").includes(tag)).length;
            record("话题", hit > 0, `话题 ${tags.join("/")}，正文命中 ${hit} 个`);
          }
        }
      }

      // 4) 创作者声明（必填，默认「含AI生成内容」）
      const declaration = String(payload.declaration || "含AI生成内容");
      const declared = await runInFrame((label) => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const radios = [...document.querySelectorAll('input[type="radio"]')];
        const hit = radios.find((node) => textOf(node.closest("label") || node.parentElement).includes(label));
        if (!hit) return {ok: false, options: radios.map((node) => textOf(node.closest("label") || node.parentElement)).slice(0, 8)};
        hit.scrollIntoView({block: "center"});
        const target = hit.closest("label") || hit.parentElement;
        const rect = target.getBoundingClientRect();
        const base = {bubbles: true, cancelable: true, clientX: rect.left + rect.width / 2,
          clientY: rect.top + rect.height / 2, view: window};
        for (const type of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
          target.dispatchEvent(new (type.startsWith("pointer") ? PointerEvent : MouseEvent)(type, base));
        }
        return {ok: true, checked: hit.checked};
      }, [declaration]);
      await new Promise((resolve) => setTimeout(resolve, 600));
      const declaredNow = await runInFrame((label) => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const hit = [...document.querySelectorAll('input[type="radio"]')]
          .find((node) => textOf(node.closest("label") || node.parentElement).includes(label));
        return Boolean(hit && hit.checked);
      }, [declaration]);
      record("创作者声明", declaredNow, declaredNow ? `已选「${declaration}」`
        : (declared?.ok ? `点了但未勾上（原状态 ${declared.checked}）` : `没找到「${declaration}」：${(declared?.options || []).join("/")}`));

      // 5) 添加商品
      const productId = String(payload.product_id || task.product_id || "");
      if (productId) {
        // 先把可能残留的弹层关掉，否则点击会落在弹层上
        const lingering = await dialogInfo(["选择图片", "选择商品", "添加商品"]);
        if (lingering?.open) {
          for (const type of ["keyDown", "keyUp"]) {
            await chrome.debugger.sendCommand(target, "Input.dispatchKeyEvent",
              {type, key: "Escape", code: "Escape", windowsVirtualKeyCode: 27}).catch(() => {});
          }
          await new Promise((resolve) => setTimeout(resolve, 1500));
          record("关闭残留弹层", true, `按 Esc 关掉「${String(lingering.text).slice(0, 24)}」`);
        }
        // 「添加商品」在页面上有多个同文字元素：要的是那个小方块卡片（宽 ≤ 160），
        // 别点到隐藏布局里的同名占位。
        const spot = await runInFrame(() => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const candidates = [...document.querySelectorAll("div, span, button")]
            .filter((node) => textOf(node) === "添加商品")
            .map((node) => {
              const rect = node.getBoundingClientRect();
              return {node, rect};
            })
            .filter((row) => row.rect.width > 20 && row.rect.width <= 170 && row.rect.height > 20)
            .sort((left, right) => left.rect.width - right.rect.width);
          const picked = candidates[0];
          if (!picked) return null;
          picked.node.scrollIntoView({block: "center"});
          const rect = picked.node.getBoundingClientRect();
          return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
            w: Math.round(rect.width)};
        });
        if (spot) {
          const promo = await dismissContentPromo();
          if (promo.hidden) record("关闭平台促销浮层", true,
            `已隐藏 ${promo.hidden} 个遮住「添加商品」的平台活动浮层`);
          await new Promise((resolve) => setTimeout(resolve, 700));
          await clickAt(spot.x, spot.y);
        }
        if (!spot) {
          record("添加商品", false, "没找到「添加商品」入口");
        } else {
          await new Promise((resolve) => setTimeout(resolve, 2800));
          let dialog = await dialogInfo(["选择商品", "添加商品", "选择关联商品", "商品列表", "关联商品"]);
          if (!dialog?.open) {
            // 点「添加商品」会先弹出小菜单（本店商品 / 品类…），选「本店商品」才进选品弹窗
            const picked = await clickLabelEverywhere(["本店商品"]);
            await new Promise((resolve) => setTimeout(resolve, 2600));
            if (picked) dialog = await dialogInfo(["选择商品", "添加商品", "选择关联商品", "商品列表", "关联商品"]);
          }
          shots.productDialog = await snapShot(config, target, "editor-product-dialog");
          // 诊断：把点击后新出现的短文本块列出来（弹层可能不是标准的「确定/取消」弹窗）
          const panelTexts = await runInFrame(() => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
            const rows = [];
            for (const node of document.querySelectorAll("div, span, button, input")) {
              const text = node.tagName === "INPUT" ? (node.getAttribute("placeholder") || "") : textOf(node);
              if (!text || text.length > 14) continue;
              const rect = node.getBoundingClientRect();
              if (rect.width < 8 || rect.height < 8) continue;
              rows.push({text, x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)});
              if (rows.length >= 60) break;
            }
            const seen = new Set();
            return rows.filter((row) => {
              const key = `${row.text}@${row.x},${row.y}`;
              if (seen.has(key)) return false;
              seen.add(key);
              return true;
            }).slice(0, 24);
          }).catch(() => []);
          // 诊断：点击点下面到底是什么元素、各帧分别有什么弹层
          const diag = await chrome.scripting.executeScript({
            target: {tabId: workTabId, allFrames: true},
            args: [spot],
            func: (point) => {
              const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
              const under = point ? document.elementFromPoint(point.x, point.y) : null;
              const dialogs = [...document.querySelectorAll("div, section")]
                .filter((node) => node.getBoundingClientRect().width > 200)
                .filter((node) => /选择商品|添加商品|搜索商品|商品ID/.test(textOf(node)))
                .map((node) => textOf(node).slice(0, 60)).slice(0, 3);
              return {host: (() => { try { return new URL(location.href).host; } catch { return "top"; } })(),
                inner: `${window.innerWidth}x${window.innerHeight}`,
                under: under ? `${under.tagName.toLowerCase()}|${textOf(under).slice(0, 12)}` : "空",
                dialogs};
            },
          }).catch(() => []);
          record("添加商品-弹层", Boolean(dialog?.open), dialog?.open
            ? `弹层：${String(dialog.text).slice(0, 80)}｜输入框 ${(dialog.inputs || []).map((row) => row.placeholder || row.value).join("/")}`
            : `点了添加商品但没弹出弹层（点 ${spot.x},${spot.y}）｜面板 ${JSON.stringify(panelTexts || []).slice(0, 500)}｜诊断 ${JSON.stringify((diag || []).map((row) => row.result).filter(Boolean)).slice(0, 300)}`);
          if (dialog?.open && (dialog.inputs || []).length) {
            const titles = ["选择商品", "添加商品", "选择关联商品", "商品列表", "关联商品"];
            const search = (dialog.inputs || []).find((row) => /商品|ID|链接|搜索|关键词|名称/.test(row.placeholder))
              || (dialog.inputs || [])[0];
            const reload = await dialogInfo(titles);
            await clickInDialog(reload.open ? reload : dialog, search.pos);
            await new Promise((resolve) => setTimeout(resolve, 400));
            await insertText(productId);
            // 这个搜索框是即输即筛，不要按回车（回车会把浮层关掉）
            await new Promise((resolve) => setTimeout(resolve, 1500));
            // 回读输入框：没进去就用原生 setter + input 事件补一次（React 受控输入）
            const typed = await runInFrame((value) => {
              const node = [...document.querySelectorAll("input")]
                .find((item) => /商品|ID|关键词/.test(item.getAttribute("placeholder") || ""));
              if (!node) return {ok: false, why: "没有搜索框"};
              if (String(node.value || "").includes(value)) return {ok: true, value: node.value};
              const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
              if (setter) setter.call(node, value); else node.value = value;
              node.dispatchEvent(new Event("input", {bubbles: true}));
              node.dispatchEvent(new Event("change", {bubbles: true}));
              return {ok: true, value: node.value, filled: true};
            }, [productId]);
            await new Promise((resolve) => setTimeout(resolve, 2600));
            // 搜索框右侧有放大镜，点它才真正执行筛选（只输入不搜索，列表不会变）
            const magnifier = await runInFrame(() => {
              const input = [...document.querySelectorAll("input")]
                .find((item) => /商品|ID|关键词/.test(item.getAttribute("placeholder") || ""));
              if (!input) return null;
              const rect = input.getBoundingClientRect();
              return {x: Math.round(rect.right - 18), y: Math.round(rect.top + rect.height / 2)};
            });
            if (magnifier) {
              const fresh = await dialogInfo(titles);
              await clickInDialog(fresh.open ? fresh : dialog, magnifier);
              await new Promise((resolve) => setTimeout(resolve, 2600));
            }
            // 放大镜点了还是没筛（列表里依旧没有这个 ID）→ 试试按回车 / 点「搜索」按钮
            {
              let probe = await dialogInfo(titles);
              if (!String(probe?.text || "").includes(productId)) {
                await runInFrame((value) => {
                  const node = [...document.querySelectorAll("input")]
                    .find((item) => /商品|ID|关键词/.test(item.getAttribute("placeholder") || ""));
                  if (!node) return false;
                  node.focus();
                  for (const type of ["keydown", "keypress", "keyup"]) {
                    node.dispatchEvent(new KeyboardEvent(type,
                      {key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true}));
                  }
                  return true;
                }, [productId]).catch(() => null);
                await new Promise((resolve) => setTimeout(resolve, 1800));
                probe = await dialogInfo(titles);
                if (!String(probe?.text || "").includes(productId)) {
                  const searched = await clickLabelEverywhere(["搜索"]);
                  if (searched) {
                    record("添加商品-点搜索", true, `点了「搜索」（${searched.point.x},${searched.point.y}）`);
                    await new Promise((resolve) => setTimeout(resolve, 2600));
                  }
                }
              }
            }
            shots.productSearch = await snapShot(config, target, "editor-product-search");
            let listed = await dialogInfo(titles);
            let found = String(listed?.text || "").includes(productId);
            record("添加商品-搜索", found || Boolean(typed?.ok), `输入框「${typed?.value || ""}」`
              + (found ? `，列表里出现 ${productId}` : `，列表里没直接出现商品ID（${String(listed?.text || "").slice(0, 60)}）`));
            if (!listed?.open) {
              // 浮层被关掉了就重新打开一次再搜
              const again = await clickLabelEverywhere(["添加商品", "本店商品"]);
              await new Promise((resolve) => setTimeout(resolve, 2600));
              listed = await dialogInfo(titles);
              if (again && listed?.open) record("添加商品-重开弹层", true, `重新打开（点了「${again.label}」）`);
            }
            if (listed?.open) {
              // 商品卡左上角有勾选框：按标题与任务标题的重合度挑最像的一张
              const cards = await runInFrame((hint, productHint) => {
                const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
                const clean = (text) => String(text || "").replace(/[^\u4e00-\u9fa5A-Za-z0-9]/g, "");
                const want = clean(hint);
                const grams = new Set();
                for (let index = 0; index + 2 <= want.length; index += 1) grams.add(want.slice(index, index + 2));
                // 只在选品弹层里找卡片：编辑器页面本身也有带价格的预览卡，混进来会选错商品
                const dialog = [...document.querySelectorAll("div, section")]
                  .filter((node) => /最多添加|已选商品/.test(textOf(node)))
                  .sort((left, right) => {
                    const a = left.getBoundingClientRect();
                    const b = right.getBoundingClientRect();
                    return a.width * a.height - b.width * b.height;
                  })[0];
                const scope = dialog || document;
                const rows = [];
                for (const img of scope.querySelectorAll("img")) {
                  const rect = img.getBoundingClientRect();
                  if (rect.width < 80 || rect.height < 80) continue;
                  let card = img.parentElement;
                  for (let step = 0; step < 5 && card; step += 1) {
                    const text = textOf(card);
                    if (/¥|\d+\.\d{2}/.test(text) && text.length > 12) break;
                    card = card.parentElement;
                  }
                  if (!card) continue;
                  const box = card.getBoundingClientRect();
                  if (box.width < 100 || box.height < 100) continue;
                  const title = textOf(card).slice(0, 80);
                  let score = 0;
                  for (const gram of grams) if (title.includes(gram)) score += 1;
                  // 给卡片打标记：之后按标记滚动/测量，避免虚拟列表里按文本重新找
                  const index = rows.length;
                  card.setAttribute("data-dsh-card", String(index));
                  const boxNode = card.querySelector('[class*="checkbox"], [class*="Checkbox"], '
                    + '[role="checkbox"], input[type="checkbox"]');
                  rows.push({title, score, index, hasCheckbox: Boolean(boxNode)});
                }
                rows.sort((left, right) => right.score - left.score);
                // 兜底：按 ID 搜出来的结果卡片可能没有大图（或图还没加载），img 探测会一张都找不到，
                // 这时按「含商品 ID 的容器」往上找到一个够大的卡片，并给它打标记
                if (!rows.length && productHint) {
                  const holders = [...scope.querySelectorAll("div, li, label, section")]
                    .filter((node) => textOf(node).includes(String(productHint)))
                    .sort((left, right) => {
                      const a = left.getBoundingClientRect();
                      const b = right.getBoundingClientRect();
                      return a.width * a.height - b.width * b.height;
                    });
                  let card = holders[0] || null;
                  for (let step = 0; step < 6 && card; step += 1) {
                    const box = card.getBoundingClientRect();
                    if (box.width >= 100 && box.height >= 80) break;
                    card = card.parentElement;
                  }
                  if (card) {
                    const box = card.getBoundingClientRect();
                    if (box.width >= 100 && box.height >= 60) {
                      card.setAttribute("data-dsh-card", "0");
                      rows.push({title: textOf(card).slice(0, 80), score: 99, index: 0, hasCheckbox: true});
                    }
                  }
                }
                return {inDialog: Boolean(dialog), total: rows.length, rows: rows.slice(0, 4)};
              }, [String(task.title || ""), payload.buyershow ? String(productId) : ""]).catch(() => null);
              const candidates = (cards && cards.rows) || [];
              let selectedCount = "0";
              // 搜索过滤后只剩一张卡，说明是精确命中，直接选；否则要求标题重合度够高。
              // 选错商品比不选更糟，所以宁可不选。
              const single = cards?.total === 1 && candidates.length === 1 ? candidates[0] : null;
              // 买家秀的「任务标题」是文案标题，跟商品名对不上，按相似度挑必然挑错；
              // 这种情况下只认「列表里真的出现了这个商品 ID」，否则宁可不挂商品。
              const exactId = String(listed?.text || "").includes(productId);
              // 运营显式指定了关联商品 ID（image 拍 A、挂 B 发）时，只要搜索收敛到唯一一张卡就认它
              const explicitLink = Boolean(payload.link_product_id);
              const best = (payload.buyershow && !exactId && !explicitLink)
                ? (single && single.title.includes(productId) ? single : null)
                : (single
                  || (candidates[0] && candidates[0].score >= 2 ? candidates[0] : null));
              if (!best) {
                record("添加商品-选中卡片", false,
                  `标题「${String(task.title || "").slice(0, 14)}」与商品卡匹配不足`
                  + `（弹层内卡片 ${cards?.total || 0} 个，最高分 ${candidates[0]?.score ?? "—"}）`
                  + `｜候选：${candidates.map((row) => row.title.slice(0, 16)).join(" / ") || "无"}`);
              }
              // 卡片上的「勾选框」可能只是视觉方块，真正的可点区域可能是整张卡/覆盖层。
              // 逐个点法试，以「已选商品 N」真的变大为准。
              if (best) {
                const variants = ["card-topright", "card-corner", "checkbox", "card-center", "card-left"];
                for (const variant of variants) {
                  // 先取帧偏移（dialogInfo 内部可能会滚动，必须放在测量之前）
                  const fresh = await dialogInfo(titles);
                  const point = await runInFrame((index, mode) => {
                    const card = document.querySelector(`[data-dsh-card="${index}"]`);
                    if (!card) return null;
                    card.scrollIntoView({block: "center"});
                    const box = card.getBoundingClientRect();
                    if (box.width < 20 || box.height < 20) return null;
                    const mark = card.querySelector('input[type="checkbox"], [role="checkbox"], '
                      + '[class*="checkbox"], [class*="Checkbox"]');
                    let x = box.left + box.width / 2;
                    let y = box.top + box.height / 2;
                    if (mode === "card-topright") { x = box.left + box.width - 16; y = box.top + 16; }
                    else if (mode === "checkbox" && mark) {
                      const rect = mark.getBoundingClientRect();
                      x = rect.left + rect.width / 2;
                      y = rect.top + rect.height / 2;
                    } else if (mode === "card-corner") { x = box.left + 12; y = box.top + 12; }
                    else if (mode === "card-left") { x = box.left + box.width * 0.5; y = box.top + box.height * 0.8; }
                    const hit = document.elementFromPoint(x, y);
                    return {x: Math.round(x), y: Math.round(y),
                      inside: x > 0 && y > 0 && x < window.innerWidth - 2 && y < window.innerHeight - 2,
                      viewport: `${window.innerWidth}x${window.innerHeight}`,
                      card: {left: Math.round(box.left), top: Math.round(box.top),
                        w: Math.round(box.width), h: Math.round(box.height)},
                      markRect: mark ? (() => {
                        const r = mark.getBoundingClientRect();
                        return {left: Math.round(r.left), top: Math.round(r.top),
                          w: Math.round(r.width), h: Math.round(r.height)};
                      })() : null,
                      hit: hit ? `${hit.tagName.toLowerCase()}.${String(hit.className || "").slice(0, 24)}` : "空",
                    };
                  }, [best.index, variant]).catch(() => null);
                  if (!point) continue;
                  await clickInDialog(fresh.open ? fresh : listed, point);
                  const abs = {x: (fresh.offset?.left || 0) + point.x, y: (fresh.offset?.top || 0) + point.y};
                  shots[`productPick_${variant}`] = await snapShot(config, target, `editor-pick-${variant}`);
                  await new Promise((resolve) => setTimeout(resolve, 1000));
                  // 选中状态：勾选框 checked / 卡片里出现 checked|selected class（文本里那个徽标数字读不准）
                  const picked = await runInFrame((index) => {
                    const card = document.querySelector(`[data-dsh-card="${index}"]`);
                    if (!card) return {checked: null, marked: false};
                    const box = card.querySelector('input[type="checkbox"]');
                    const marked = [...card.querySelectorAll("*")]
                      .some((node) => /(^|[-_ ])(checked|selected|active)/i.test(String(node.className || "")));
                    return {checked: box ? Boolean(box.checked) : null, marked};
                  }, [best.index]).catch(() => null);
                  const isPicked = Boolean(picked?.checked || picked?.marked);
                  selectedCount = isPicked ? "1" : "0";
                  record(`选卡-${variant}`, isPicked,
                    `帧内(${point.x},${point.y})命中${point.hit}｜顶层(${abs.x},${abs.y})`
                    + `｜勾选状态 ${JSON.stringify(picked)}`);
                  if (Number(selectedCount) === 0) {
                    // 坐标点不动就换成「帧内直接激活」：勾选框本体 → 外层容器 → 原生 setter + change
                    const forced = await runInFrame((index) => {
                      const card = document.querySelector(`[data-dsh-card="${index}"]`);
                      if (!card) return {ok: false, why: "卡片没了"};
                      const mark = card.querySelector('input[type="checkbox"], [role="checkbox"], '
                        + '[class*="checkbox"], [class*="Checkbox"]');
                      const selectedText = () => ((document.body.innerText || "")
                        .match(/已选商品\s*(\d+)/) || [])[1] || "0";
                      const log = [];
                      const clickNode = (node, label) => {
                        if (!node) { log.push(`${label}:无`); return; }
                        const rect = node.getBoundingClientRect();
                        const base = {bubbles: true, cancelable: true, composed: true,
                          clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2,
                          view: window, button: 0, buttons: 1, pointerId: 1, pointerType: "mouse", isPrimary: true};
                        for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown",
                          "pointerup", "mouseup", "click"]) {
                          const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
                          node.dispatchEvent(new EventType(type, base));
                        }
                        if (typeof node.click === "function") node.click();
                        log.push(`${label}:已派发`);
                      };
                      clickNode(mark, "勾选框");
                      let selected = selectedText();
                      if (selected === "0") {
                        clickNode(mark?.closest("label") || mark?.parentElement, "外层");
                        selected = selectedText();
                      }
                      if (selected === "0" && mark && "checked" in mark) {
                        // React 受控复选框：原生 setter + change 事件
                        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "checked")?.set;
                        if (setter) setter.call(mark, !mark.checked); else mark.checked = !mark.checked;
                        mark.dispatchEvent(new Event("input", {bubbles: true}));
                        mark.dispatchEvent(new Event("change", {bubbles: true}));
                        selected = selectedText();
                        log.push(`setter:checked=${mark.checked}`);
                      }
                      return {ok: selected !== "0", selected, log,
                        checked: mark && "checked" in mark ? Boolean(mark.checked) : null};
                    }, [best.index]).catch(() => null);
                    record("选卡-帧内激活", Boolean(forced?.ok),
                      JSON.stringify(forced || {}).slice(0, 240));
                    if (forced?.ok) selectedCount = String(forced.selected);
                  }
                  if (Number(selectedCount) > 0) {
                    record("添加商品-选中卡片", true,
                      `勾选「${best.title.slice(0, 36)}」（点法 ${variant}，已选 ${selectedCount}）`);
                    break;
                  }
                }
                if (Number(selectedCount) === 0) {
                  record("添加商品-选中卡片", false,
                    `4 种点法都没选中：「${best.title.slice(0, 30)}」（已选 ${selectedCount}）`);
                }
              }
              const afterPick = await dialogInfo(titles);
              // 诊断：勾选是否生效、确定按钮是否被禁用
              const pickState = await runInFrame(() => {
                const body = (document.body.innerText || "").replace(/\s+/g, " ");
                const selected = (body.match(/已选商品\s*(\d+)/) || [])[1] || "";
                const buttons = [...document.querySelectorAll("button")]
                  .filter((node) => /确定/.test((node.innerText || "").trim()));
                const btn = buttons[0];
                return {selected,
                  buttons: buttons.map((node) => ({text: (node.innerText || "").trim().slice(0, 10),
                    disabled: Boolean(node.disabled), cls: String(node.className || "").slice(0, 50),
                    w: Math.round(node.getBoundingClientRect().width)}))};
              }).catch(() => null);
              record("添加商品-弹层状态", Boolean(pickState), JSON.stringify(pickState || {}).slice(0, 260));
              const confirmProbe = afterPick.open
                ? await verifiedTargets(afterPick.frameId, ["确定", "完成"]) : {points: {}};
              const confirmPoint = (confirmProbe.points || {})["确定"] || (confirmProbe.points || {})["完成"];
              const confirm = confirmPoint ? {text: "确定", pos: confirmPoint}
                : (afterPick.actions || []).filter((row) => /^(确定|完成|添加)/.test(row.text))
                  .sort((left, right) => (right.verified ? 1 : 0) - (left.verified ? 1 : 0))[0];
              if (confirm && afterPick.open) {
                // 这个弹层的「确定」只认帧内派发的完整事件序列（坐标点击无效），所以先走它
                const activated = await activateInFrame(afterPick.frameId, "确定");
                await new Promise((resolve) => setTimeout(resolve, 2200));
                let closed = !(await dialogInfo(titles)).open;
                if (activated.ok) {
                  record("确定-帧内激活", closed,
                    `派发到 ${activated.tag} ${activated.w}×${activated.h}｜弹层${closed ? "已关闭" : "仍开着"}`);
                }
                if (!closed) {
                  // 兜底：坐标点击（先测一次让滚动发生，再测一次拿稳定坐标）
                  await verifiedTargets(afterPick.frameId, ["确定"]);
                  await new Promise((resolve) => setTimeout(resolve, 500));
                  const probe = await verifiedTargets(afterPick.frameId, ["确定"]);
                  const point = (probe.points || {})["确定"];
                  if (point) {
                    const fresh = await dialogInfo(titles);
                    await clickInDialog(fresh.open ? fresh : afterPick, point);
                    await new Promise((resolve) => setTimeout(resolve, 2200));
                    closed = !(await dialogInfo(titles)).open;
                    record("确定-坐标点击", closed, `帧内(${point.x},${point.y})｜弹层${closed ? "已关闭" : "仍开着"}`);
                  }
                }
                if (!closed) {
                  await clickInDialog(afterPick, confirm.pos);
                  await new Promise((resolve) => setTimeout(resolve, 1800));
                  closed = !(await dialogInfo(titles)).open;
                  record("确定-退到候选点", closed, `弹层${closed ? "已关闭" : "仍开着"}`);
                }
              }
              // 仍然开着就走键盘：Tab 到「确定」再回车（不依赖坐标，遮罩也挡不住）
              if ((await dialogInfo(titles)).open) {
                const tabbed = await pressTabUntil("确定");
                if (tabbed.ok) {
                  await pressKey("Enter", "Enter", 13);
                  await new Promise((resolve) => setTimeout(resolve, 2500));
                  record("添加商品-键盘确认", true,
                    `Tab ${tabbed.tabs} 次到「${tabbed.active.text}」后回车`
                    + ((await dialogInfo(titles)).open ? "，弹层仍开着" : "，弹层已关闭"));
                } else {
                  record("添加商品-键盘确认", false, "Tab 40 次没走到「确定」");
                }
              }
              // 弹层还开着就按 Esc 关掉，再到编辑器里看「关联商品」是不是真有商品图
              if ((await dialogInfo(titles)).open) {
                for (const type of ["keyDown", "keyUp"]) {
                  await chrome.debugger.sendCommand(target, "Input.dispatchKeyEvent",
                    {type, key: "Escape", code: "Escape", windowsVirtualKeyCode: 27}).catch(() => {});
                }
                await new Promise((resolve) => setTimeout(resolve, 1500));
              }
              const linked = await runInFrame(() => {
                const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
                const body = textOf(document.body);
                // 编辑器的关联商品区块会显示「N/M」计数（M 是上限 6），比数图片可靠得多：
                // 页面别处（视频预览、封面）也有图片，数 img 会被骗
                const counter = body.match(/关联商品[\s\S]{0,120}?(\d+)\s*\/\s*(\d+)/);
                const linked = counter ? Number(counter[1]) : 0;
                return {ok: linked > 0, linked, limit: counter ? Number(counter[2]) : 0,
                  text: counter ? counter[0].slice(0, 40) : "没读到 N/M 计数"};
              });
              shots.productLinked = await snapShot(config, target, "editor-product-linked");
              const pickedTitle = best ? best.title.slice(0, 30) : "未选到";
              record("添加商品", Boolean(linked?.ok), linked?.ok
                ? `已关联 ${linked.linked}/${linked.limit || 6}（${pickedTitle}）`
                : `关联商品计数还是 0（${String(linked?.text || "").slice(0, 40)}）；勾选的是「${pickedTitle}」`);
            }
          }
        }
      }

      /** 「话题选择」弹层探针：跨帧找弹层，返回搜索框/搜索按钮/话题行/确认提交的真实坐标。 */
      const topicDialogProbe = async (want) => {
        const rows = await chrome.scripting.executeScript({
          target: {tabId: workTabId, allFrames: true}, args: [String(want || "")],
          func: (needle) => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
            const flat = (value) => String(value || "").replace(/\s+/g, "");
            const visible = (node) => {
              const rect = node.getBoundingClientRect();
              if (rect.width < 2 || rect.height < 2) return false;
              const style = getComputedStyle(node);
              return style.visibility !== "hidden" && style.display !== "none"
                && Number(style.opacity || 1) > 0.05;
            };
            const pointOf = (node) => {
              const rect = node.getBoundingClientRect();
              for (const [x, y] of [[rect.left + rect.width / 2, rect.top + rect.height / 2],
                [rect.left + rect.width * 0.35, rect.top + rect.height / 2],
                [rect.left + rect.width * 0.65, rect.top + rect.height / 2],
                [rect.left + rect.width / 2, rect.top + rect.height * 0.3]]) {
                const hit = document.elementFromPoint(x, y);
                if (hit && (hit === node || node.contains(hit))) {
                  return {x: Math.round(x), y: Math.round(y),
                    w: Math.round(rect.width), h: Math.round(rect.height)};
                }
              }
              return null;
            };
            const bodyText = textOf(document.body);
            if (!/话题选择/.test(bodyText)) return null;
            // 弹层容器：包含「话题选择」且含「确认提交/取消」的最小块
            const boxes = [...document.querySelectorAll("div, section")]
              .filter(visible)
              .filter((node) => {
                const text = textOf(node);
                return /话题选择/.test(text) && /确认提交|取消/.test(text);
              })
              .map((node) => ({node, rect: node.getBoundingClientRect()}))
              .filter((row) => row.rect.width > 300)
              .sort((left, right) => left.rect.width * left.rect.height
                - right.rect.width * right.rect.height);
            const box = boxes[0] && boxes[0].node;
            if (!box) return null;
            const searchInput = [...box.querySelectorAll("input")].filter(visible)
              .sort((left, right) => right.getBoundingClientRect().width
                - left.getBoundingClientRect().width)[0] || null;
            const buttons = new Map();
            for (const node of box.querySelectorAll("button, [role='button'], div, span, a")) {
              if (!visible(node)) continue;
              const text = textOf(node);
              if (!text || text.length > 8) continue;
              if (!/^(搜索|重置|确认提交|取消|关闭)$/.test(text)) continue;
              const point = pointOf(node);
              if (!point) continue;
              const key = `${text}@${point.x},${point.y}`;
              if (!buttons.has(key)) buttons.set(key, {text, ...point});
            }
            const buttonList = [...buttons.values()];
            const pick = (label) => buttonList.find((row) => row.text === label) || null;
            // 结果行：包含关键词、且不是搜索框/按钮的那些块
            const hits = [];
            if (needle) {
              for (const node of box.querySelectorAll("div, li, a, span, p")) {
                if (!visible(node)) continue;
                const text = textOf(node);
                if (!text || text.length > 60) continue;
                if (!flat(text).includes(flat(needle))) continue;
                hits.push({node, text});
              }
            }
            hits.sort((left, right) => {
              const a = left.node.getBoundingClientRect();
              const b = right.node.getBoundingClientRect();
              const leftExact = flat(left.text).startsWith(flat(needle));
              const rightExact = flat(right.text).startsWith(flat(needle));
              if (leftExact !== rightExact) return leftExact ? -1 : 1;
              return a.width * a.height - b.width * b.height;
            });
            let rowPoint = null;
            let rowText = "";
            for (const row of hits) {
              const point = pointOf(row.node);
              if (point) {
                rowPoint = point;
                rowText = row.text.slice(0, 40);
                break;
              }
            }
            return {text: bodyText.slice(-200), search: searchInput ? pointOf(searchInput) : null,
              searchValue: searchInput ? String(searchInput.value || "") : "",
              searchButton: pick("搜索"), confirm: pick("确认提交"), cancel: pick("取消"),
              closeButton: pick("关闭"), row: rowPoint, rowText, rowCandidates: hits.length,
              box: {w: Math.round(box.getBoundingClientRect().width),
                h: Math.round(box.getBoundingClientRect().height)}};
          },
        }).catch(() => []);
        const hit = (rows || []).find((row) => row.result);
        return hit ? {frameId: hit.frameId, ...hit.result} : null;
      };

      // 5.5) 参与话题活动：点「点击添加话题」→ 输入关键词 → 搜索 → **选中话题行** → 确认提交
      //  实测顺序由运营确认：搜索 → 选中话题 → 提交；三步都要在「话题选择」弹层里完成。
      const topicName = String(payload.topic || "").trim();
      if (topicName) {
        const bare = topicName.replace(/^#\s*/, "");
        const entry = await clickLabelEverywhere(["点击添加话题", "参与话题活动"]);
        let dialog = null;
        for (let attempt = 0; attempt < 12 && !dialog; attempt += 1) {
          await new Promise((resolve) => setTimeout(resolve, 900));
          dialog = await topicDialogProbe(bare);
        }
        record("话题活动-入口", Boolean(dialog),
          entry ? `点了「${entry.label}」（${entry.point.x},${entry.point.y}）` : "没找到「点击添加话题」");
        if (dialog) {
          record("话题活动-弹层", true,
            `帧 ${dialog.frameId}｜${dialog.box.w}×${dialog.box.h}`
            + `｜搜索框=${Boolean(dialog.search)} 搜索按钮=${Boolean(dialog.searchButton)}`
            + ` 确认提交=${Boolean(dialog.confirm)}`);
          // ① 输入关键词（先点进去，Ctrl+A 清空，再用真实输入法打字）
          if (dialog.search) {
            await clickAt(dialog.search.x, dialog.search.y);
            await new Promise((resolve) => setTimeout(resolve, 300));
            for (const type of ["rawKeyDown", "keyUp"]) {
              await chrome.debugger.sendCommand(target, "Input.dispatchKeyEvent",
                {type, key: "a", code: "KeyA", windowsVirtualKeyCode: 65, modifiers: 2})
                .catch(() => {});
            }
            for (const type of ["rawKeyDown", "keyUp"]) {
              await chrome.debugger.sendCommand(target, "Input.dispatchKeyEvent",
                {type, key: "Backspace", code: "Backspace", windowsVirtualKeyCode: 8})
                .catch(() => {});
            }
            await chrome.debugger.sendCommand(target, "Input.insertText", {text: bare})
              .catch(() => {});
            await new Promise((resolve) => setTimeout(resolve, 600));
          }
          dialog = await topicDialogProbe(bare);
          record("话题活动-输入", dialog?.searchValue === bare,
            `搜索框回读「${String(dialog?.searchValue || "")}」`);
          // ② 点「搜索」（限定在弹层里，别点页面别处的搜索）
          if (dialog?.searchButton) {
            const point = dialog.searchButton;
            if (dialog.frameId === currentFrameId) {
              await clickAt(point.x, point.y);
            } else {
              await press(dialog.frameId, point, "点弹层「搜索」");
            }
            await new Promise((resolve) => setTimeout(resolve, 1500));
          }
          record("话题活动-搜索", Boolean(dialog?.searchButton),
            dialog?.searchButton ? "已点弹层里的「搜索」" : "弹层里没找到「搜索」按钮");
          // ③ 轮询话题行并选中（平台要"选中话题"）
          let chosen = null;
          let lastProbe = dialog;
          for (let attempt = 0; attempt < 14 && !chosen; attempt += 1) {
            await new Promise((resolve) => setTimeout(resolve, 1000));
            lastProbe = await topicDialogProbe(bare) || lastProbe;
            if (lastProbe?.row) {
              if (lastProbe.frameId === currentFrameId) {
                await clickAt(lastProbe.row.x, lastProbe.row.y);
              } else {
                await press(lastProbe.frameId, lastProbe.row, `选中话题「${lastProbe.rowText}」`);
              }
              await new Promise((resolve) => setTimeout(resolve, 900));
              chosen = {text: lastProbe.rowText, point: lastProbe.row};
              break;
            }
          }
          record("话题活动-选中", Boolean(chosen),
            chosen ? `选中「${chosen.text}」`
              : `搜索结果里没有「${bare}」（候选 ${lastProbe?.rowCandidates ?? 0} 个）`);
          // ④ 确认提交
          if (chosen) {
            let confirmed = null;
            for (let attempt = 0; attempt < 6 && !confirmed; attempt += 1) {
              const now = await topicDialogProbe(bare);
              if (now?.confirm) {
                if (now.frameId === currentFrameId) await clickAt(now.confirm.x, now.confirm.y);
                else await press(now.frameId, now.confirm, "点「确认提交」");
                confirmed = now.confirm;
              }
              if (!confirmed) await new Promise((resolve) => setTimeout(resolve, 900));
            }
            record("话题活动-确认提交", Boolean(confirmed),
              confirmed ? "已点「确认提交」" : "没找到「确认提交」");
            let applied = {ok: false, open: true};
            for (let attempt = 0; attempt < 10; attempt += 1) {
              await new Promise((resolve) => setTimeout(resolve, 900));
              applied = await runInFrame((want) => {
                const body = (document.body.innerText || "").replace(/\s+/g, " ");
                return {ok: body.includes(want) && !/话题选择/.test(body),
                  open: /话题选择/.test(body)};
              }, [bare]).catch(() => ({ok: false, open: true}));
              if (applied?.ok) break;
            }
            if (applied?.open) {
              await clickLabelEverywhere(["取消"]) || await clickLabelEverywhere(["关闭"]);
              await new Promise((resolve) => setTimeout(resolve, 1200));
              applied = await runInFrame((want) => {
                const body = (document.body.innerText || "").replace(/\s+/g, " ");
                return {ok: body.includes(want) && !/话题选择/.test(body), open: /话题选择/.test(body)};
              }, [bare]).catch(() => applied);
              record("话题活动-关弹层", !applied?.open,
                applied?.open ? "弹层还在（取消/Esc 都没关掉）" : "弹层已关");
            }
            record("话题活动", Boolean(applied?.ok),
              applied?.ok ? `已带上话题「${bare}」` : `没带上话题「${bare}」`);
            shots.topic = await snapShot(config, target, "editor-topic");
          } else {
            await clickLabelEverywhere(["取消"]) || await clickLabelEverywhere(["关闭"]);
            await new Promise((resolve) => setTimeout(resolve, 1000));
            record("话题活动", false, `搜索结果里没有「${bare}」，已关掉弹层`);
          }
        }
      }

      shots.filled = await snapShot(config, target, "editor-filled");

      // 6) 提交（dry-run 只定位按钮不点，真实发布才点）
      // 安全阀：要求关联商品但没关联成功时，绝不点发布——宁可失败也不要发出一条没商品的图文
      const productStep = steps.find((step) => step.name === "添加商品");
      const needProduct = Boolean(payload.product_id || task.product_id);
      if (doSubmit && needProduct && !(productStep && productStep.ok)) {
        record("立即发布", false,
          `已阻止发布：关联商品未成功（${productStep ? productStep.detail.slice(0, 60) : "没有执行"}）`);
      } else if (doSubmit) {
        // 前置检查：话题选择/选择图片这类弹层还开着就先关掉，否则点不到「立即发布」
        const blocked = await runInFrame(() => {
          const body = (document.body.innerText || "").replace(/\s+/g, " ");
          return {topic: /话题选择/.test(body), image: /选择图片/.test(body)};
        }).catch(() => null);
        if (blocked?.topic || blocked?.image) {
          for (const type of ["keyDown", "keyUp"]) {
            await chrome.debugger.sendCommand(target, "Input.dispatchKeyEvent",
              {type, key: "Escape", code: "Escape", windowsVirtualKeyCode: 27}).catch(() => {});
          }
          await new Promise((resolve) => setTimeout(resolve, 1500));
          const after = await runInFrame(() => (document.body.innerText || "").replace(/\s+/g, " "))
            .catch(() => "");
          record("发布前清弹层", !/话题选择|选择图片/.test(String(after)),
            blocked.topic ? "关掉残留的话题选择弹层" : "关掉残留的选图片弹层");
        }
        const topicStep = steps.find((step) => step.name === "话题活动");
        const topicSkipped = steps.find((step) => step.name === "话题活动-跳过");
        const topicWanted = Boolean(String(payload.topic || "").trim());
        const requireTopic = payload.require_topic !== false;
        if (topicWanted && requireTopic && (!topicStep || !topicStep.ok)) {
          record("立即发布", false,
            `已阻止发布：话题「${String(payload.topic || "").trim()}」没带上`
            + `（${topicSkipped ? topicSkipped.detail.slice(0, 60) : "话题步骤未成功"}）`);
          shots.afterSubmit = await snapShot(config, target, "editor-topic-missing");
          submitted = false;
        } else {
        const spot = await clickText("立即发布");
        if (!spot) {
          record("立即发布", false, "没找到「立即发布」按钮");
        } else {
          await new Promise((resolve) => setTimeout(resolve, 5000));
          const after = await runInFrame(() => (document.body.innerText || "").replace(/\s+/g, " ").slice(0, 400));
          const hit = String(after || "").match(/[^。 ]{0,30}(发布成功|提交成功|已发布|审核中|发布失败|请填写|请选择|不能为空)[^。 ]{0,30}/);
          submitted = Boolean(hit) && !/失败|请填写|请选择|不能为空/.test(hit[0]);
          record("立即发布", submitted, hit ? hit[0].slice(0, 80) : "点了发布，未抓到提示");
        }
        }
        shots.afterSubmit = await snapShot(config, target, "editor-submitted");
          if (submitted) {
            // 发布后平台会跳到「我的作品」列表，抓一下作品 ID 便于回溯/删除
            await new Promise((resolve) => setTimeout(resolve, 2500));
            const work = await runInFrame((wantTitle) => {
              const textOf = (node) => (node && node.innerText ? node.innerText : "")
                .replace(/\s+/g, " ").trim();
              const body = textOf(document.body);
              const idOf = (text) => {
                const hit = String(text || "").match(/ID[:：]\s*(\d{10,24})/);
                return hit ? hit[1] : "";
              };
              // 作品列表里按标题定位这一篇，取它自己那一行的 ID（别抓页面第一个 ID）
              const needle = String(wantTitle || "").slice(0, 10);
              let id = "";
              let how = "未按标题匹配";
              if (needle) {
                const rows = [...document.querySelectorAll("div, li, tr, article")].filter((node) => {
                  const rect = node.getBoundingClientRect();
                  if (rect.width < 100 || rect.height < 40) return false;
                  const text = textOf(node);
                  return text.includes(needle) && /ID[:：]\s*\d{10,24}/.test(text);
                }).sort((left, right) => {
                  const a = left.getBoundingClientRect();
                  const b = right.getBoundingClientRect();
                  return a.width * a.height - b.width * b.height;
                });
                if (rows.length) {
                  id = idOf(textOf(rows[0]));
                  how = `按标题「${needle}」命中作品行`;
                }
              }
              if (!id) {
                id = idOf(body);
                if (id) how = "按标题没匹配到，退回页面第一个 ID（可能不准）";
              }
              return {url: location.href, id, how, sample: body.slice(0, 160)};
            }, [String(payload.title || task.title || "")]).catch(() => null);
            if (work) {
              record("发布回执", Boolean(work.id),
                work.id ? `作品 ID ${work.id}｜${work.how || ""}｜${String(work.url).slice(0, 80)}`
                  : `未读到作品 ID｜${String(work.url).slice(0, 80)}`);
              if (work.id) {
                submitted = true;
                workId = work.id;
              }
            }
          }
      } else {
        // 自检也要确认「立即发布」能找到，否则真实发布那一步会盲点
        const probe = await runInFrame(() => {
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 1);
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const node = [...document.querySelectorAll("button, div, span")]
            .filter(visible).find((item) => textOf(item) === "立即发布");
          if (!node) return null;
          const rect = node.getBoundingClientRect();
          return {w: Math.round(rect.width), h: Math.round(rect.height),
            disabled: Boolean(node.disabled)};
        });
        record("立即发布（仅定位）", Boolean(probe),
          probe ? `按钮 ${probe.w}×${probe.h}，disabled=${probe.disabled}（自检不点）` : "没找到按钮");
      }
    } finally {
      chrome.debugger.onEvent.removeListener(onChooser);
    }
    const failed = steps.filter((step) => !step.ok);
    await report(config, item.rpa_id, {
      state: doSubmit ? (submitted ? "submitted" : "needs_review") : "needs_review",
      error_type: failed.length ? "field_missing" : "",
      message: (doSubmit ? (submitted ? "已提交发布：" : "填充完成但发布未确认：") : "自检填充完成（未提交）：")
        + steps.map((step) => `${step.ok ? "✓" : "✗"}${step.name}(${step.detail})`).join("；").slice(0, 600),
      facts: {form, submitted, work_id: workId, steps, editor_how: opened.how, editor_url: opened.state?.url || "",
        editor_frame: editorFrame?.url || "", shots,
        filled: await chrome.scripting.executeScript({target: frameTarget, func: () => ({
          title: document.querySelector('input[placeholder*="标题"]')?.value || "",
          caption: (document.querySelector(".richText-container [data-cangjie-content]")?.innerText || "").slice(0, 300),
          images: ((document.body.innerText || "").match(/\((\d+)\/9\)/) || [])[1] || "",
          declaration: [...document.querySelectorAll('input[type="radio"]')]
            .filter((node) => node.checked)
            .map((node) => (node.closest("label") || node.parentElement)?.innerText?.trim() || "").join("/"),
        })}).then((rows) => rows?.[0]?.result || {}).catch(() => ({})),
      },
    });
    return {ok: true};
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "content_publish_failed",
      message: `内容发布失败：${String(error.message || error).slice(0, 200)}；已完成 ${steps.length} 步`,
      facts: {form, submitted, work_id: workId, steps, shots},
    });
    return {ok: false};
  } finally {
    if (attached) {
      try { await chrome.debugger.detach(target); } catch { /* 已断开 */ }
    }
  }
}

/** 找「发布作品」入口的坐标（精确到可点元素，找不到就退到父级）。 */
async function findPublishEntry(tabId) {
  const [found] = await chrome.scripting.executeScript({
    target: {tabId},
    func: () => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 1
        && node.getBoundingClientRect().width > 2);
      const matches = [...document.querySelectorAll("button, a, li, div, span")]
        .filter(visible)
        .filter((node) => /发布作品/.test(textOf(node)) && textOf(node).length <= 12);
      for (const node of matches) {
        for (const candidate of [node, node.closest("button, a, li"), node.parentElement]) {
          if (!candidate) continue;
          const rect = candidate.getBoundingClientRect();
          if (rect.width > 20 && rect.height > 12) {
            return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
              tag: candidate.tagName.toLowerCase(), cls: String(candidate.className || "").slice(0, 70),
              text: textOf(candidate).slice(0, 20)};
          }
        }
      }
      return null;
    },
  });
  return found?.result || null;
}

/** 判断页面里是否已经出现「发布作品」编辑器（有上传图片区或正文编辑器）。 */
async function editorReady(tabId) {
  const [check] = await chrome.scripting.executeScript({
    target: {tabId},
    func: () => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const body = textOf(document.body);
      return {
        hasUploadImage: /上传图片/.test(body),
        hasCaption: /展开说说|说点什么|添加正文|写点什么/.test(body),
        hasContentTag: /内容标签/.test(body),
        hasAddProduct: /添加商品/.test(body),
        editableCount: document.querySelectorAll("[contenteditable='true']").length,
        fileInputs: document.querySelectorAll('input[type="file"]').length,
      };
    },
  });
  const state = check?.result || {};
  return {ready: Boolean(state.hasUploadImage || state.editableCount > 0), state};
}

/** 进「发布作品」编辑器：CDP 真实点击（合成点击对光合导航无效）。返回承载编辑器的 tabId。 */
async function openGuangheEditor(tabId, waitMs = 4000) {
  const entry = await findPublishEntry(tabId);
  const before = new Set((await chrome.tabs.query({})).map((tab) => tab.id));
  if (entry) {
    try {
      await trustedClick(tabId, entry.x, entry.y);
    } catch {
      const [fallback] = await chrome.scripting.executeScript({
        target: {tabId},
        args: [entry],
        func: (spot) => {
          const node = document.elementFromPoint(spot.x, spot.y);
          if (!node) return false;
          node.click();
          return true;
        },
      });
      void fallback;
    }
  }
  await new Promise((resolve) => setTimeout(resolve, waitMs));
  const created = (await chrome.tabs.query({})).filter((tab) => !before.has(tab.id));
  const targetTab = created[0];
  const workTabId = targetTab?.id || tabId;
  if (targetTab?.id) await new Promise((resolve) => setTimeout(resolve, 2500));
  const {ready, state} = await editorReady(workTabId);
  return {clicked: Boolean(entry), tabId: workTabId, newTab: Boolean(targetTab?.id),
    ready, state, entry: entry || null, url: String(targetTab?.url || "")};
}

/** 入口调试：把「发布作品」按钮的 DOM 结构、点击后的页面变化全抓回来，用来确定正确的进入方式。 */
async function runContentEntryDebug(item, config, payload) {
  const url = payload.url || "https://creator.guanghe.taobao.com/";
  const collect = () => {
    const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
    const dialogs = [...document.querySelectorAll("[role='dialog'], [class*='modal'], [class*='Modal'], [class*='drawer'], [class*='Drawer']")]
      .filter((node) => node.getBoundingClientRect().width > 1)
      .map((node) => String(node.className || "").slice(0, 60));
    return {
      url: location.href,
      title: document.title,
      editableCount: document.querySelectorAll("[contenteditable='true']").length,
      textareas: document.querySelectorAll("textarea").length,
      fileInputs: document.querySelectorAll('input[type="file"]').length,
      dialogs,
      hasUploadImage: /上传图片/.test(textOf(document.body)),
      hasContentTag: /内容标签/.test(textOf(document.body)),
      hasAddProduct: /添加商品/.test(textOf(document.body)),
      hasDeclaration: /创作者声明/.test(textOf(document.body)),
    };
  };
  const target = {tabId: 0};
  const events = [];
  const nets = [];
  const onEvent = (source, method, params) => {
    if (source.tabId !== target.tabId) return;
    if (method === "Network.requestWillBeSent") {
      const url = String(params?.request?.url || "");
      if (nets.length < 40 && /creator\.guanghe|h5api\.m\.taobao|mtop/.test(url)) nets.push(url.slice(0, 160));
      return;
    }
    if (method === "Runtime.exceptionThrown") {
      const detail = params?.exceptionDetails || {};
      events.push({method, params: {
        text: String(detail.text || "").slice(0, 160),
        url: String(detail.url || "").slice(0, 120),
        line: detail.lineNumber,
        sample: String(detail.exception?.description || "").slice(0, 300),
      }});
      return;
    }
    if (method === "Runtime.consoleAPICalled") {
      const type = String(params?.type || "");
      if (!/error|warning|assert/.test(type)) return;
      const text = (params?.args || []).map((arg) => String(arg.value ?? arg.description ?? "")).join(" ");
      if (events.length < 40) events.push({method, params: {type, text: text.slice(0, 240)}});
      return;
    }
    if (method === "Log.entryAdded") {
      const entry = params?.entry || {};
      if (events.length < 40 && /error|warning/.test(String(entry.level || ""))) {
        events.push({method, params: {level: entry.level, text: String(entry.text || "").slice(0, 240),
          url: String(entry.url || "").slice(0, 120)}});
      }
      return;
    }
    if (!/^Page\.(fileChooserOpened|frameNavigated|navigatedWithinDocument|frameRequestedNavigation|javascriptDialogOpening)$/.test(method)) return;
    let safe = {};
    try {
      safe = JSON.parse(JSON.stringify(params || {}));
    } catch { safe = {note: "params 不可序列化"}; }
    if (safe.frame && safe.frame.url !== undefined) safe.frame = {url: safe.frame.url};
    if (safe.request) safe.request = {url: safe.request.url};
    if (safe.message !== undefined) safe.message = String(safe.message).slice(0, 120);
    events.push({method, params: safe});
  };
  let attached = false;
  try {
    const tab = await ensureTab(url);
    target.tabId = tab.id;
    await new Promise((resolve) => setTimeout(resolve, 3200));
    const spot = await findPublishEntry(tab.id);
    const [detail] = await chrome.scripting.executeScript({
      target: {tabId: tab.id},
      args: [spot],
      func: (entry) => {
        const files = [...document.querySelectorAll('input[type="file"]')].map((node) => ({
          accept: node.getAttribute("accept") || "",
          multiple: node.hasAttribute("multiple"),
          name: node.getAttribute("name") || "",
          cls: String(node.className || "").slice(0, 50),
          outer: (node.outerHTML || "").replace(/\s+/g, " ").slice(0, 160),
        }));
        if (!entry) return {chain: [], files};
        const node = document.elementFromPoint(entry.x, entry.y);
        const chain = [];
        let up = node;
        for (let step = 0; step < 4 && up; step += 1) {
          chain.push({
            tag: up.tagName.toLowerCase(),
            cls: String(up.className || "").slice(0, 70),
            href: up.getAttribute ? (up.getAttribute("href") || "") : "",
            outer: (up.outerHTML || "").replace(/\s+/g, " ").slice(0, 200),
          });
          up = up.parentElement;
        }
        return {at: {x: entry.x, y: entry.y}, chain, files};
      },
    });
    const before = await chrome.scripting.executeScript({target: {tabId: tab.id}, func: collect});
    await chrome.debugger.attach(target, "1.3");
    attached = true;
    chrome.debugger.onEvent.addListener(onEvent);
    await chrome.debugger.sendCommand(target, "Page.enable");
    await chrome.debugger.sendCommand(target, "DOM.enable");
    await chrome.debugger.sendCommand(target, "Runtime.enable").catch(() => {});
    try {
      await chrome.debugger.sendCommand(target, "Network.enable");
    } catch { /* 老版本 Chrome 可能不支持 */ }
    try {
      await chrome.debugger.sendCommand(target, "Log.enable");
    } catch { /* 忽略 */ }
    // 关键：把标签页与其所在窗口真正拉到前台，否则 CDP 输入事件不会送到渲染进程的隐藏帧。
    try {
      if (tab.windowId) await chrome.windows.update(tab.windowId, {focused: true});
      await chrome.tabs.update(tab.id, {active: true});
      await chrome.debugger.sendCommand(target, "Page.bringToFront");
    } catch { /* 前台化失败不阻断取证 */ }
    const focusState = await chrome.debugger.sendCommand(target, "Runtime.evaluate", {
      expression: "JSON.stringify({visibility: document.visibilityState, focus: document.hasFocus(), w: window.innerWidth, h: window.innerHeight, dpr: window.devicePixelRatio})",
      returnByValue: true,
    });
    let interceptError = "";
    try {
      await chrome.debugger.sendCommand(target, "Page.setInterceptFileChooserDialog", {enabled: true});
    } catch (error) {
      interceptError = String(error.message || error).slice(0, 120);
    }
    // 页面内埋点：记录 file input 的 click 次数，用来判断「发布作品」是否只是在触发选文件。
    await chrome.debugger.sendCommand(target, "Runtime.evaluate", {
      expression: `(() => {
        window.__fileClicks = 0;
        document.querySelectorAll('input[type="file"]').forEach((node) => {
          node.addEventListener('click', () => { window.__fileClicks += 1; }, true);
        });
        window.__cdpClicks = [];
        window.addEventListener('click', (event) => {
          const node = event.target;
          window.__cdpClicks.push({
            x: event.clientX, y: event.clientY,
            tag: node && node.tagName ? node.tagName.toLowerCase() : '',
            cls: node ? String(node.className || '').slice(0, 50) : '',
            trusted: Boolean(event.isTrusted),
          });
        }, true);
        window.__cdpDowns = 0;
        window.addEventListener('mousedown', () => { window.__cdpDowns += 1; }, true);
        window.addEventListener('pointerdown', () => { window.__cdpDowns += 1000; }, true);
        window.__mutations = 0;
        new MutationObserver((rows) => { window.__mutations += rows.length; })
          .observe(document.body, {childList: true, subtree: true});
        return true;
      })()`,
      returnByValue: true,
    });
    let clickError = "";
    const tabsBefore = new Set((await chrome.tabs.query({})).map((row) => row.id));
    let hooks = {};
    const readHooks = async () => {
      try {
        const reply = await chrome.debugger.sendCommand(target, "Runtime.evaluate", {
          expression: "JSON.stringify({clicks: window.__cdpClicks || [], downs: window.__cdpDowns || 0, fileClicks: window.__fileClicks || 0, mutations: window.__mutations || 0})",
          returnByValue: true,
        });
        hooks = JSON.parse(reply?.result?.value || "{}");
      } catch { /* 页面已跳转或调试会话已断开 */ }
    };
    const shotBefore = await snapShot(config, target, "guanghe-before-click");
    // 「发布作品」是悬停展开的菜单：先悬停，等子菜单渲染出来，再点「发图文 / 发视频」。
    const findSubmenu = async () => {
      const [found] = await chrome.scripting.executeScript({
        target: {tabId: tab.id},
        func: () => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 1
            && node.getBoundingClientRect().width > 2 && node.getBoundingClientRect().height > 2);
          const items = [];
          for (const node of document.querySelectorAll("div, li, a, span, button")) {
            const text = textOf(node);
            if (!text || text.length > 12) continue;
            if (!/^(发视频|发图文|视频批量发布|AIGC智能创作|发布作品)$/.test(text)) continue;
            if (!visible(node)) continue;
            const rect = node.getBoundingClientRect();
            items.push({text, x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
              cls: String(node.className || "").slice(0, 60)});
          }
          return items;
        },
      });
      return found?.result || [];
    };
    let clickStep = "";
    if (spot) {
      try {
        await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent",
          {type: "mouseMoved", x: spot.x, y: spot.y});
        await new Promise((resolve) => setTimeout(resolve, 1000));
      } catch (error) {
        clickError = `悬停失败：${String(error.message || error).slice(0, 100)}`;
      }
    }
    let submenu = await findSubmenu();
    const shotMenu = await snapShot(config, target, "guanghe-submenu");
    const wanted = String(payload.form || "image") === "video" ? "发视频" : "发图文";
    const picked = submenu.find((row) => row.text === wanted)
      || submenu.find((row) => /发图文|发视频/.test(row.text));
    if (picked) {
      try {
        const base = {x: picked.x, y: picked.y, button: "left", clickCount: 1};
        await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent",
          {type: "mouseMoved", x: picked.x, y: picked.y});
        await new Promise((resolve) => setTimeout(resolve, 250));
        await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mousePressed", ...base});
        await new Promise((resolve) => setTimeout(resolve, 90));
        await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mouseReleased", ...base});
        clickStep = `已点 ${picked.text}(${picked.x},${picked.y})`;
      } catch (error) {
        clickStep = `点菜单失败：${String(error.message || error).slice(0, 100)}`;
      }
    } else {
      clickStep = `子菜单未展开（识别到 ${submenu.map((row) => row.text).join("/") || "空"}）`;
    }
    await readHooks();
    await new Promise((resolve) => setTimeout(resolve, 5000));
    const tabsNow = await chrome.tabs.query({});
    const fresh = tabsNow.find((row) => !tabsBefore.has(row.id));
    let editorTabId = tab.id;
    let editorShot = "";
    if (fresh?.id) {
      editorTabId = fresh.id;
      try {
        await chrome.debugger.detach(target).catch(() => {});
        attached = false;
        const freshTarget = {tabId: fresh.id};
        await new Promise((resolve) => setTimeout(resolve, 2500));
        await chrome.debugger.attach(freshTarget, "1.3");
        attached = true;
        await chrome.debugger.sendCommand(freshTarget, "Page.enable").catch(() => {});
        await chrome.windows.update(fresh.windowId, {focused: true}).catch(() => {});
        await chrome.debugger.sendCommand(freshTarget, "Page.bringToFront").catch(() => {});
        await new Promise((resolve) => setTimeout(resolve, 1800));
        editorShot = await snapShot(config, freshTarget, "guanghe-editor");
      } catch (error) {
        editorShot = `新标签截图失败：${String(error.message || error).slice(0, 100)}`;
      }
    } else if (attached) {
      editorShot = await snapShot(config, target, "guanghe-editor");
    }
    submenu = [...submenu];
    const [editorState] = await chrome.scripting.executeScript({target: {tabId: editorTabId}, func: collect})
      .catch(() => [{result: {}}]);
    const state = editorState?.result || {};
    const editorUrl = fresh?.url || state.url || "";
    let fileNode = null;
    if (attached && state.fileInputs) {
      const [firstFile] = await chrome.scripting.executeScript({
        target: {tabId: editorTabId},
        func: () => {
          const node = document.querySelector('input[type="file"]');
          if (!node) return null;
          return {accept: node.getAttribute("accept") || "", multiple: node.hasAttribute("multiple"),
            outer: (node.outerHTML || "").replace(/\s+/g, " ").slice(0, 200)};
        },
      }).catch(() => [null]);
      fileNode = firstFile?.result || null;
    }
    await report(config, item.rpa_id, {
      state: "ok",
      message: `入口调试：${clickStep}`
        + `｜子菜单 ${submenu.map((row) => row.text).join("/") || "空"}`
        + `｜新标签页 ${fresh ? "有" : "无"}`
        + `｜地址 ${editorUrl.slice(0, 120)}`
        + `｜编辑器 ${state.editableCount ?? "?"}｜上传图片区 ${state.hasUploadImage ? "有" : "无"}`
        + `｜内容标签 ${state.hasContentTag ? "有" : "无"}｜添加商品 ${state.hasAddProduct ? "有" : "无"}`
        + `｜声明 ${state.hasDeclaration ? "有" : "无"}｜file input ${state.fileInputs ?? "?"}`
        + `｜截图 ${editorShot || shotMenu || shotBefore}`
        + (clickError ? `｜${clickError}` : ""),
      facts: {entry: spot, detail: detail?.result || null, before: before[0]?.result || {},
        after: state, editorUrl, submenu, fileNode, events, nets, hooks,
        focus: focusState?.result?.value || "",
        shots: {before: shotBefore, menu: shotMenu, editor: editorShot},
        interceptError, clickError, tabCount: tabsNow.length},
    });
    return {ok: true};
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "entry_debug_failed",
      message: `入口调试失败：${String(error.message || error).slice(0, 200)}`,
    });
    return {ok: false};
  } finally {
    chrome.debugger.onEvent.removeListener(onEvent);
    if (attached) {
      try { await chrome.debugger.detach(target); } catch { /* 已断开 */ }
    }
  }
}

/** 光合发布编辑器地址：图文的真实入口是 /page/pubNew/pic（必须带 pub_url/pub_scene，否则会被踢回首页）。 */
const EDITOR_URLS = {
  image: "https://creator.guanghe.taobao.com/page/pubNew/pic"
    + "?pub_url=https%3A%2F%2Fhuodong.taobao.com%2Fwow%2Fz%2Fguang%2Fgg_publish%2Fgg-picture"
    + "%3Fugc_scene%3Dpc_newcreator_pic%26pageType%3Darticle%26site%3Dguangguang&pub_scene=gg",
  video: "https://creator.guanghe.taobao.com/page/pubNew/video"
    + "?pub_url=https%3A%2F%2Fhuodong.taobao.com%2Fwow%2Fz%2Fguang%2Fgg_publish%2Fgg-video"
    + "%3Fugc_scene%3Dpc_newcreator_video%26pageType%3Dvideo%26site%3Dguangguang&pub_scene=gg",
};

/** 页面内判断编辑器是否已经渲染出来（Cangjie 富文本 + 标题输入框都在才算）。 */
function editorLinked() {
  const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
  const body = textOf(document.body);
  const caption = document.querySelector(".richText-container") || document.querySelector("[data-cangjie-content]");
  const title = document.querySelector('input[placeholder*="标题"]');
  const captionNode = document.querySelector(".richText-container [data-cangjie-content]")
    || document.querySelector("[data-cangjie-content]");
  const captionText = captionNode ? (captionNode.innerText || "").replace(/\s+/g, " ").trim() : "";
  return {
    url: location.href,
    upload: /上传图片|上传视频/.test(body),
    title: Boolean(title),
    caption: Boolean(caption),
    // 复用页面时用来判断「这页已经有内容了」；占位提示不算内容
    captionLen: /展开说说|说点什么|添加正文|写点什么/.test(captionText) ? 0 : captionText.length,
    titleValue: title ? String(title.value || "") : "",
    images: Number(((body.match(/\((\d+)\/9\)/) || [])[1]) || 0),
    ready: Boolean(caption && title),
  };
}

/** 关掉上一次执行遗留的光合编辑器/首页标签页（每个动作都新开页，不清理会越堆越多）。
 *  关闭前先拆 beforeunload，避免弹「离开此网站？」。
 *
 *  2026-12-23：**跳过别的通道正在驱动的标签页**。这个函数被 image 通道的采集商品
 *  （runCollectProduct）调用，而光合发布（content_publish）同时在 video 通道跑时
 *  它自己的标签页正是 creator.guanghe.taobao.com —— 一关就把正在发布的那一篇打死。
 *  判断办法：正在被驱动的页面一定 attach 了调试通道（chrome.debugger.getTargets）。 */
async function closeStaleEditorTabs() {
  const tabs = await chrome.tabs.query({}).catch(() => []);
  const busy = new Set();
  const targets = await chrome.debugger.getTargets().catch(() => []);
  for (const target of targets || []) {
    if (target && target.attached && target.tabId) busy.add(target.tabId);
  }
  for (const tab of tabs) {
    const url = String(tab.url || "");
    if (!/creator\.guanghe\.taobao\.com|huodong\.taobao\.com/.test(url)) continue;
    if (busy.has(tab.id)) continue;
    await clearBeforeUnload(tab.id);
    await withDeadline(chrome.tabs.remove(tab.id), 6000, "关闭旧标签页");
  }
}

/** 给任意 promise 加超时：CDP 命令在页面被对话框阻塞时会永远不返回，必须兜底。 */
function withDeadline(promise, ms = 8000, label = "cdp") {
  return Promise.race([
    Promise.resolve(promise).then((value) => ({value, ok: true}))
      .catch((error) => ({ok: false, error: String(error.message || error)})),
    new Promise((resolve) => setTimeout(() => resolve({ok: false, timeout: true, label}), ms)),
  ]);
}

/** 编辑器里有未保存内容时，导航会弹「离开此网站？」并阻塞整轮执行。
 *  这里提前把 beforeunload 拆掉（捕获阶段拦掉），让导航能正常完成。 */
async function clearBeforeUnload(tabId) {
  const outcome = await withDeadline(chrome.scripting.executeScript({
    target: {tabId, allFrames: true},
    func: () => {
      try {
        window.onbeforeunload = null;
        window.addEventListener("beforeunload", (event) => {
          event.stopImmediatePropagation();
          delete event.returnValue;
        }, true);
      } catch { /* 跨域帧忽略 */ }
    },
  }), 5000, "拆 beforeunload");
  return outcome.ok;
}

/** 打开发布编辑器：已经在编辑器页就直接复用（不重复导航，避免未保存提示把执行卡死）；
 *  否则直连编辑器 URL，失败再退回「发布作品 → 发图文/发视频」菜单点击。
 *  onStep(name, detail) 用来把内部进展实时上报（卡住时能定位到具体环节）。 */
async function ensureContentEditor(tabId, config, form = "image", waitMs = 16000, onStep = null) {
  const step = (name, detail = "") => {
    if (typeof onStep === "function") onStep(name, detail);
  };
  const wanted = form === "video" ? "video" : "image";
  const poll = async (limitMs) => {
    const deadline = Date.now() + limitMs;
    let state = {};
    while (Date.now() < deadline) {
      // 先只探主帧：子帧（素材库弹层所在帧）万一卡死，allFrames 注入会整体挂住
      const mainProbe = await withDeadline(
        chrome.scripting.executeScript({target: {tabId}, func: editorLinked}), 3000, "主帧探测");
      if (!mainProbe.ok) {
        state = {blocked: true, main: false};
        await new Promise((resolve) => setTimeout(resolve, 1200));
        continue;
      }
      const mainState = mainProbe.value?.[0]?.result || {};
      if (mainState.ready) return mainState;
      const frameProbe = await withDeadline(chrome.scripting.executeScript({
        target: {tabId, allFrames: true}, func: editorLinked,
      }), 4000, "子帧探测");
      const rows = frameProbe.ok ? (frameProbe.value || []).map((row) => row.result || {}) : [];
      state = rows.find((row) => row.ready) || rows[0] || {main: true, frames: false};
      if (state.ready) break;
      await new Promise((resolve) => setTimeout(resolve, 1200));
    }
    return state;
  };
  // 已经在编辑器页就复用：反复导航会触发「离开此网站？」把整轮执行卡死
  const current = await chrome.tabs.get(tabId).catch(() => null);
  step("检查当前页", String(current?.url || "无").slice(0, 90));
  const editorPath = form === "video" ? "/page/pubNew/video" : "/page/pubNew/pic";
  if (current?.url && current.url.includes(editorPath)) {
    const reuse = await poll(4000);
    step("复用编辑器页", reuse.ready ? "已在编辑器页，直接复用" : `页在编辑器但表单没就绪：${JSON.stringify(reuse).slice(0, 80)}`);
    if (reuse.ready) return {tabId, ready: true, state: reuse, how: "复用已打开的编辑器", form: wanted};
  }
  await clearBeforeUnload(tabId);
  step("拆 beforeunload", "已尝试移除页面离开提示");
  // 导航可能被页面级对话框卡住（chrome.tabs.update 会一直等），加超时兜底
  const withTimeout = (promise, ms, label) => Promise.race([
    promise.catch(() => null),
    new Promise((resolve) => setTimeout(() => resolve(`${label} 超时`), ms)),
  ]);
  try {
    await withTimeout(chrome.tabs.update(tabId, {url: EDITOR_URLS[wanted], active: true}), 15000, "打开编辑器");
    await withTimeout(waitForTab(tabId), 20000, "等待加载");
    step("导航到编辑器", "已导航并发起加载等待");
  } catch { /* 导航失败就退回菜单路径 */ }
  let state = await poll(waitMs);
  step("探测编辑器表单", state.ready ? "表单已就绪" : `未就绪：${JSON.stringify(state).slice(0, 100)}`);
  let how = "直接打开编辑器地址";
  if (!state.ready) {
    // 上一轮可能留下弹层/滚动状态：强制刷新一次编辑器页再认（刷新前同样要拆 beforeunload）
    try {
      await clearBeforeUnload(tabId);
      await withTimeout(chrome.tabs.reload(tabId), 12000, "刷新编辑器");
      await withTimeout(waitForTab(tabId), 20000, "等待刷新");
      await new Promise((resolve) => setTimeout(resolve, 2500));
      step("刷新编辑器页", "已刷新并等待");
    } catch { /* 刷新失败就继续走菜单路径 */ }
    state = await poll(Math.round(waitMs / 2));
    if (state.ready) how = "直接打开编辑器地址（刷新后）";
  }
  if (!state.ready) {
    how = "菜单点击";
    step("改用菜单入口", "编辑器页没就绪，回首页点「发布作品」");
    await clearBeforeUnload(tabId);
    await withTimeout(chrome.tabs.update(tabId, {url: "https://creator.guanghe.taobao.com/", active: true}),
      15000, "回首页");
    await withTimeout(waitForTab(tabId), 20000, "等待首页");
    await new Promise((resolve) => setTimeout(resolve, 3000));
    const viaMenu = await openPublishViaMenu(tabId, wanted);
    step("菜单点击结果", String(viaMenu?.step || "").slice(0, 100));
    state = await poll(waitMs);
    state.menu = viaMenu;
  }
  return {tabId, ready: Boolean(state.ready), state, how, form: wanted};
}

/** 悬停「发布作品」展开菜单，再点「发图文 / 发视频」（CDP 真实鼠标）。 */
async function openPublishViaMenu(tabId, form = "image") {
  const target = {tabId};
  const entry = await findPublishEntry(tabId);
  if (!entry) return {ok: false, step: "没找到「发布作品」入口"};
  let attached = false;
  try {
    await chrome.windows.update((await chrome.tabs.get(tabId)).windowId, {focused: true}).catch(() => {});
    await chrome.debugger.attach(target, "1.3");
    attached = true;
    await chrome.debugger.sendCommand(target, "Page.enable").catch(() => {});
    await chrome.debugger.sendCommand(target, "Page.bringToFront").catch(() => {});
    await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mouseMoved", x: entry.x, y: entry.y});
    // 子菜单是悬停展开的动画，给足时间并轮询，别一次读不到就放弃
    let items = [];
    for (let round = 0; round < 6; round += 1) {
      await new Promise((resolve) => setTimeout(resolve, 600));
      const [found] = await chrome.scripting.executeScript({
        target: {tabId},
        func: () => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const seen = new Set();
          const items = [];
          for (const node of document.querySelectorAll("div, li, a, span, button")) {
            const text = textOf(node);
            if (!/^(发视频|发图文|视频批量发布|AIGC智能创作)$/.test(text)) continue;
            const rect = node.getBoundingClientRect();
            if (rect.width < 2 || rect.height < 2) continue;
            const key = `${text}@${Math.round(rect.left)},${Math.round(rect.top)}`;
            if (seen.has(key)) continue;
            seen.add(key);
            items.push({text, x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)});
          }
          return items;
        },
      });
      items = found?.result || [];
      if (items.some((row) => row.text === (form === "video" ? "发视频" : "发图文"))) break;
      // 鼠标轻微抖动，部分前端要 mousemove 变化才触发菜单
      await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent",
        {type: "mouseMoved", x: entry.x + 2 + round, y: entry.y + 1});
    }
    const wanted = form === "video" ? "发视频" : "发图文";
    const item = items.find((row) => row.text === wanted);
    if (!item) return {ok: false, step: `子菜单没有「${wanted}」（识别到 ${items.map((row) => row.text).join("/") || "空"}）`};
    const base = {x: item.x, y: item.y, button: "left", clickCount: 1};
    await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mouseMoved", x: item.x, y: item.y});
    await new Promise((resolve) => setTimeout(resolve, 250));
    await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mousePressed", ...base});
    await new Promise((resolve) => setTimeout(resolve, 90));
    await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mouseReleased", ...base});
    return {ok: true, step: `已点「${wanted}」(${item.x},${item.y})`};
  } catch (error) {
    return {ok: false, step: `菜单点击失败：${String(error.message || error).slice(0, 120)}`};
  } finally {
    if (attached) {
      try { await chrome.debugger.detach(target); } catch { /* 已断开 */ }
    }
  }
}

/** 探针用：把每个 iframe 里跟「上传」有关的入口和 file input 都捞出来。
 *  千牛素材中心点「视频」格弹出的「该商品素材」抽屉在跨域 iframe 里，主帧看不到它的控件。 */
async function dumpFrames(tabId) {
  const results = await chrome.scripting.executeScript({
    target: {tabId, allFrames: true},
    func: () => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const want = /本地上传|上传文件|上传视频|选择文件|从素材库|素材库选择|替换|添加视频|上传/;
      const hits = [...document.querySelectorAll(
        "button, a, div, span, li, label, input, [class*='btn'], [class*='upload']")]
        .filter(visible)
        .filter((node) => {
          if (node.tagName === "INPUT") return node.type === "file";
          const text = textOf(node);
          return Boolean(text) && text.length <= 20 && want.test(text);
        })
        .slice(0, 24)
        .map((node) => {
          const rect = node.getBoundingClientRect();
          return {tag: node.tagName.toLowerCase(), text: textOf(node).slice(0, 20),
            type: node.type || "", accept: node.getAttribute("accept") || "",
            x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
            cls: String(node.className || "").slice(0, 40)};
        });
      const files = [...document.querySelectorAll('input[type="file"]')].map((node) => ({
        accept: node.getAttribute("accept") || "", multiple: node.hasAttribute("multiple"),
        visible: visible(node)}));
      // 右侧抽屉（「该商品素材」）里的槽位卡片没有文字，靠 cursor:pointer + 类名捞坐标
      const rightSide = [...document.querySelectorAll("div, li, button, i, svg, img, span")]
        .filter(visible)
        .filter((node) => {
          const rect = node.getBoundingClientRect();
          return rect.left > window.innerWidth * 0.55 && rect.top > 90;
        })
        .filter((node) => {
          const cls = String(node.className || "");
          if (/slot|card|video|add|plus|upload|empty|item|thumb/i.test(cls)) return true;
          try { return getComputedStyle(node).cursor === "pointer"; } catch { return false; }
        })
        .slice(0, 120)
        .map((node) => {
          const rect = node.getBoundingClientRect();
          return {tag: node.tagName.toLowerCase(), cls: String(node.className || "").slice(0, 34),
            text: textOf(node).slice(0, 16), w: Math.round(rect.width), h: Math.round(rect.height),
            x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
        })
        .filter((row) => row.w > 8 && row.h > 8);
      return {url: location.href.slice(0, 130), title: document.title.slice(0, 40), files, hits, rightSide,
        body: (document.body.innerText || "").replace(/\s+/g, " ").slice(0, 500)};
    },
  }).catch(() => []);
  return (results || [])
    .map((entry) => ({frameId: entry.frameId, ...(entry.result || {})}))
    .filter((frame) => frame.url && (frame.frameId === 0 || (frame.files || []).length
      || (frame.hits || []).length));
}

/** 页面结构探针：导出链接、菜单、上传控件与关键区块文本，用来定位真实入口
 *  （千牛素材中心这类 SPA 看不到直接的上传按钮，要先找到「视频生产」之类的入口）。 */
async function runProbeLinks(item, config, payload) {
  const url = payload.url || "https://qn.taobao.com/home.htm";
  let chooserSeen = null;
  let chooserTouched = false;
  let clickJsResult = null;
  const onFileChooser = (source, method, params) => {
    if (method !== "Page.fileChooserOpened") return;
    chooserTouched = true;
    chooserSeen = {mode: params.mode || "", backendNodeId: params.backendNodeId || 0,
      frameId: params.frameId || ""};
  };
  try {
    const tab = await ensureTab(url);
    await waitForTab(tab.id, 40000).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 3000));
    // 按「表格格」点：坐标受窗口尺寸影响太大，改成按表头文字定位列、按行文字定位行
    const clickFind = payload.click_find && typeof payload.click_find === "object" ? payload.click_find : null;
    const clickPoint = payload.click_point || null;
    const wantPoint = Boolean(clickPoint && Number.isFinite(Number(clickPoint.x))
      && Number.isFinite(Number(clickPoint.y)));
    let probeClicked = null;
    let shotsProbe = "";
    let chooserFacts = null;
    let framesProbe = null;
    let cdpAttached = false;
    // 只要会有「点开再点」的动作，就先挂上调试器并拦截系统文件框（弹层里的上传入口常常直接开文件选择）
    if (clickFind || wantPoint || payload.hover_text) {
      try {
        await chrome.debugger.attach({tabId: tab.id}, "1.3");
        cdpAttached = true;
        await chrome.debugger.sendCommand({tabId: tab.id}, "Page.enable").catch(() => {});
        await chrome.debugger.sendCommand({tabId: tab.id}, "Page.setInterceptFileChooserDialog",
          {enabled: true}).catch(() => {});
        chrome.debugger.onEvent.addListener(onFileChooser);
        await chrome.windows.update(tab.windowId, {focused: true}).catch(() => {});
        await chrome.tabs.update(tab.id, {active: true}).catch(() => {});
        await chrome.debugger.sendCommand({tabId: tab.id}, "Page.bringToFront").catch(() => {});
      } catch { cdpAttached = false; }
    }
    // 悬停（不点）：千牛左侧一级菜单要 hover 才展开二级面板，靠它才能拿到「内容/发布」的真实入口
    let hoverFacts = null;
    if (payload.hover_text) {
      const label = String(payload.hover_text);
      const target = await chrome.scripting.executeScript({
        target: {tabId: tab.id},
        args: [label],
        func: (text) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const nodes = [...document.querySelectorAll("a, li, [role='menuitem'], button, span, div")]
            .filter(visible)
            .filter((node) => {
              const value = textOf(node);
              return value === text || (value.includes(text) && value.length <= text.length + 6);
            });
          if (!nodes.length) return {ok: false, error: `没找到「${text}」`};
          nodes.sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return a.width * a.height - b.width * b.height;
          });
          const node = nodes[0];
          const rect = node.getBoundingClientRect();
          return {ok: true, tag: node.tagName.toLowerCase(),
            cls: String(node.className || "").slice(0, 50), text: textOf(node).slice(0, 20),
            href: String(node.getAttribute("href") || "").slice(0, 120),
            x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
        },
      }).then((rows) => (rows || [])[0]?.result || {}).catch((err) => ({ok: false, error: String(err.message || err)}));
      hoverFacts = target;
      if (target && target.ok) {
        if (cdpAttached) {
          // 真鼠标移动：React 的 mouseenter 只认真实指针事件
          for (const pause of [0, 180, 180]) {
            await new Promise((resolve) => setTimeout(resolve, pause));
            await chrome.debugger.sendCommand({tabId: tab.id}, "Input.dispatchMouseEvent",
              {type: "mouseMoved", x: target.x, y: target.y, pointerType: "mouse", buttons: 0}
            ).catch(() => {});
          }
        } else {
          await chrome.scripting.executeScript({
            target: {tabId: tab.id},
            args: [target.x, target.y],
            func: (x, y) => {
              const node = document.elementFromPoint(x, y);
              if (!node) return false;
              for (const type of ["pointerover", "mouseenter", "mouseover", "pointermove", "mousemove"]) {
                const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
                node.dispatchEvent(new EventType(type,
                  {bubbles: true, cancelable: true, clientX: x, clientY: y, view: window}));
              }
              return true;
            },
          }).catch(() => {});
        }
        await new Promise((resolve) => setTimeout(resolve, 1400));
      }
      // 悬停展开面板里的第二级：面板项常是 div/span，不是 button/a，按文字找到后真鼠标点
      if (payload.then_click_text && hoverFacts && hoverFacts.ok) {
        const second = await chrome.scripting.executeScript({
          target: {tabId: tab.id},
          args: [String(payload.then_click_text)],
          func: (text) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          // 千牛新版左侧导航的展开面板在 shadow DOM 里，普通 querySelectorAll 穿不过去
          const deepAll = (root, selector, out = []) => {
            try { out.push(...root.querySelectorAll(selector)); } catch (error) { /* 忽略 */ }
            const hosts = [];
            try { hosts.push(...root.querySelectorAll("*")); } catch (error) { /* 忽略 */ }
            for (const node of hosts) {
              if (node.shadowRoot) deepAll(node.shadowRoot, selector, out);
            }
            return out;
          };
          const nodes = deepAll(document, "a, li, div, span, button, [role='menuitem']")
            .filter(visible)
            .filter((node) => {
              const value = textOf(node);
              return value === text || (value.includes(text) && value.length <= text.length + 4);
            });
          if (!nodes.length) return {ok: false, error: `面板里没找到「${text}」`};
            nodes.sort((left, right) => {
              const a = left.getBoundingClientRect();
              const b = right.getBoundingClientRect();
              return a.width * a.height - b.width * b.height;
            });
            const node = nodes[0];
            const rect = node.getBoundingClientRect();
            return {ok: true, tag: node.tagName.toLowerCase(),
              cls: String(node.className || "").slice(0, 40), text: textOf(node).slice(0, 20),
              href: String(node.getAttribute("href") || "").slice(0, 120),
              x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
          },
        }).then((rows) => (rows || [])[0]?.result || {}).catch((err) => ({ok: false, error: String(err.message || err)}));
        hoverFacts.then_click = second;
        if (second && second.ok) {
          const point = {x: second.x, y: second.y};
          await chrome.debugger.sendCommand({tabId: tab.id}, "Input.dispatchMouseEvent",
            {type: "mouseMoved", x: point.x, y: point.y, pointerType: "mouse", buttons: 0}).catch(() => {});
          await new Promise((resolve) => setTimeout(resolve, 180));
          const base = {...point, button: "left", clickCount: 1};
          await chrome.debugger.sendCommand({tabId: tab.id}, "Input.dispatchMouseEvent",
            {type: "mousePressed", ...base}).catch(() => {});
          await new Promise((resolve) => setTimeout(resolve, 90));
          await chrome.debugger.sendCommand({tabId: tab.id}, "Input.dispatchMouseEvent",
            {type: "mouseReleased", ...base}).catch(() => {});
          await new Promise((resolve) => setTimeout(resolve, 5200));
        }
      }
    }
    if (clickFind) {
      const [clicked] = await chrome.scripting.executeScript({
        target: {tabId: tab.id},
        args: [clickFind],
        func: (spec) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const rows = [...document.querySelectorAll(".next-table-row, tr")].filter(visible);
          const headWord = String(spec.header || "");
          const head = rows.find((row) => textOf(row).includes(headWord)
            && (!spec.head_also || textOf(row).includes(String(spec.head_also))));
          if (!head) return {clicked: false, error: "没找到表头行"};
          const headCells = [...head.querySelectorAll(".next-table-cell, td, th")];
          const column = headCells.findIndex((cell) => textOf(cell).startsWith(headWord));
          if (column < 0) return {clicked: false, error: `表头里没有「${headWord}」列`};
          const dataRows = rows.filter((row) => row !== head && /ID\s?\d{6,}|¥/.test(textOf(row)));
          const row = dataRows[Number(spec.row_index || 0)];
          if (!row) return {clicked: false, error: `没有第 ${Number(spec.row_index || 0) + 1} 行数据`};
          const cells = [...row.querySelectorAll(".next-table-cell, td, th")];
          const cell = cells[column];
          if (!cell) return {clicked: false, error: "这一行没有对应列"};
          const node = (spec.inner && cell.querySelector(String(spec.inner))) || cell;
          const rect = node.getBoundingClientRect();
          const base = {bubbles: true, cancelable: true, composed: true,
            clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2, view: window};
          for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
            const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
            node.dispatchEvent(new EventType(type, base));
          }
          if (typeof node.click === "function") node.click();
          return {clicked: true, column, row: textOf(row).slice(0, 60), tag: node.tagName.toLowerCase(),
            cls: String(node.className || "").slice(0, 60), text: textOf(node).slice(0, 60),
            x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
        },
      }).catch((err) => [{result: {clicked: false, error: String(err.message || err)}}]);
      clickJsResult = (clicked || {}).result || null;
      await new Promise((resolve) => setTimeout(resolve, 1500));
      // 二级点击：格子点开的小菜单（AI视频制作 / 视频上传）再按文字点一下
      if (clickFind.next_text) {
        const [second] = await chrome.scripting.executeScript({
          target: {tabId: tab.id},
          args: [String(clickFind.next_text)],
          func: (label) => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
            const matches = [...document.querySelectorAll("li, [role='menuitem'], button, a, div, span")]
              .filter(visible)
              .filter((node) => textOf(node) === label);
            if (!matches.length) return {clicked: false, error: `没找到「${label}」`};
            matches.sort((left, right) => {
              const a = left.getBoundingClientRect();
              const b = right.getBoundingClientRect();
              return a.width * a.height - b.width * b.height;
            });
            const node = matches[0].closest("li, [role='menuitem'], button, a") || matches[0];
            const rect = node.getBoundingClientRect();
            const base = {bubbles: true, cancelable: true, composed: true,
              clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2, view: window};
            for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
              const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
              node.dispatchEvent(new EventType(type, base));
            }
            if (typeof node.click === "function") node.click();
            return {clicked: true, tag: node.tagName.toLowerCase(), text: textOf(node).slice(0, 30),
              cls: String(node.className || "").slice(0, 50),
              x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
          },
        }).catch((err) => [{result: {clicked: false, error: String(err.message || err)}}]);
        clickJsResult = {...(clickJsResult || {}), next: (second || {}).result || null};
        await new Promise((resolve) => setTimeout(resolve, 5000));
      }
    }
    // 按坐标真实点击（CDP 鼠标）：表格里的「视频」格这类没有文字的入口只能靠坐标点
    if (wantPoint) {
      const point = {x: Math.round(Number(clickPoint.x)), y: Math.round(Number(clickPoint.y))};
      try {
        const base = {...point, button: "left", clickCount: 1};
        await chrome.debugger.sendCommand({tabId: tab.id}, "Input.dispatchMouseEvent",
          {type: "mouseMoved", x: point.x, y: point.y}).catch(() => {});
        await chrome.debugger.sendCommand({tabId: tab.id}, "Input.dispatchMouseEvent",
          {type: "mousePressed", ...base}).catch(() => {});
        await new Promise((resolve) => setTimeout(resolve, 90));
        await chrome.debugger.sendCommand({tabId: tab.id}, "Input.dispatchMouseEvent",
          {type: "mouseReleased", ...base}).catch(() => {});
        probeClicked = true;
      } catch { probeClicked = false; }
      await new Promise((resolve) => setTimeout(resolve, 5200));
    }
    if (cdpAttached) {
      // 抽屉/弹层的控件要在点开之后立刻抓：等截图和 detach 走完，SPA 可能已经把抽屉收起来了
      framesProbe = await dumpFrames(tab.id);
      chooserFacts = chooserTouched ? {...chooserSeen} : null;
    }
    const [dump] = await chrome.scripting.executeScript({
      target: {tabId: tab.id},
      args: [String(payload.click_text || ""), String(payload.dump_text || "")],
      func: (clickText, dumpText) => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        if (clickText) {
          // 点在菜单文字最贴近的那个元素上（li/button 本体，别点到内部 span）
          const candidates = [...document.querySelectorAll(
            "li, button, a, [role='tab'], [role='menuitem'], [class*='btn'], [class*='Btn'], [class*='button']")]
            .filter(visible)
            .filter((node) => textOf(node).includes(clickText))
            .sort((left, right) => {
              const a = left.getBoundingClientRect();
              const b = right.getBoundingClientRect();
              return a.width * a.height - b.width * b.height;
            });
          const node = candidates[0];
          if (node) {
            const rect = node.getBoundingClientRect();
            const base = {bubbles: true, cancelable: true, composed: true,
              clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2, view: window};
            for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
              const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
              node.dispatchEvent(new EventType(type, base));
            }
            if (typeof node.click === "function") node.click();
          }
          return {clicked: Boolean(node), clickedText: node ? textOf(node).slice(0, 20) : ""};
        }
        return {clicked: false};
      },
    });
    if (payload.click_text) {
      await new Promise((resolve) => setTimeout(resolve, 4000));
    }
    const [after] = await chrome.scripting.executeScript({
      target: {tabId: tab.id},
      args: [Boolean(payload.dump_rows), String(payload.dump_text || "")],
      func: (dumpRows, dumpText) => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const links = [...document.querySelectorAll("a[href]")]
          .map((node) => ({text: textOf(node).slice(0, 24), href: String(node.getAttribute("href") || "").slice(0, 160)}))
          .filter((row) => row.text || row.href)
          .slice(0, 60);
        const clickable = [...document.querySelectorAll("button, [role='tab'], [role='menuitem'], li, [class*='menu'], [class*='btn'], [class*='upload']")]
          .filter(visible)
          .map((node) => {
            const rect = node.getBoundingClientRect();
            return {text: textOf(node).slice(0, 24), tag: node.tagName.toLowerCase(),
              x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
              cls: String(node.className || "").slice(0, 40)};
          })
          .filter((row) => row.text)
          .slice(0, 70);
        const fileInputs = [...document.querySelectorAll('input[type="file"]')]
          .map((node) => ({accept: node.getAttribute("accept") || "", multiple: node.hasAttribute("multiple"),
            visible: visible(node)}));
        // 表格行：每行取商品名与各单元格坐标，用来定位「视频」格
        // 千牛素材中心是 Fusion 的 div 表格（.next-table-row/.next-table-cell），没有 tr/td，
        // 所以 row/cell 的类名也要认，并且带出格子里的小控件坐标（下载/上传/加号这些图标）。
        const rowsDump = [];
        if (dumpRows) {
          const tables = [...document.querySelectorAll("table, [role='table'], [class*='table']")].filter(visible);
          for (const table of tables) {
            const trs = [...table.querySelectorAll("tr, [role='row'], [class*='table-row']")]
              .filter(visible).slice(0, 8);
            for (const tr of trs) {
              const cells = [...tr.querySelectorAll("td, th, [role='cell'], [role='gridcell'], [class*='table-cell']")]
                .filter(visible)
                .map((cell) => {
                  const rect = cell.getBoundingClientRect();
                  if (rect.width < 12 || rect.height < 12) return null;
                  const inner = [...cell.querySelectorAll("button, i, svg, img, a, [class*='btn'], [class*='upload'], [class*='add'], [class*='icon']")]
                    .filter(visible)
                    .slice(0, 4)
                    .map((node) => {
                      const box = node.getBoundingClientRect();
                      return {tag: node.tagName.toLowerCase(), cls: String(node.className || "").slice(0, 26),
                        x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2)};
                    });
                  return {text: textOf(cell).slice(0, 30), w: Math.round(rect.width), h: Math.round(rect.height),
                    x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
                    cls: String(cell.className || "").slice(0, 30), inner};
                })
                .filter(Boolean)
                .slice(0, 16);
              if (cells.length) rowsDump.push({row: textOf(tr).slice(0, 70), cells});
              if (rowsDump.length >= 6) break;
            }
            if (rowsDump.length) break;
          }
        }
        // 右侧抽屉（「该商品素材」）里的槽位卡片没有文字，靠 cursor:pointer + 类名捞坐标
        const rightSide = [...document.querySelectorAll("div, li, button, i, svg, img, span")]
          .filter(visible)
          .filter((node) => {
            const rect = node.getBoundingClientRect();
            return rect.left > window.innerWidth * 0.55 && rect.top > 90;
          })
          .filter((node) => {
            const cls = String(node.className || "");
            if (/slot|card|video|add|plus|upload|empty|item|thumb/i.test(cls)) return true;
            try { return getComputedStyle(node).cursor === "pointer"; } catch { return false; }
          })
          .slice(0, 120)
          .map((node) => {
            const rect = node.getBoundingClientRect();
            return {tag: node.tagName.toLowerCase(), cls: String(node.className || "").slice(0, 34),
              text: textOf(node).slice(0, 16), w: Math.round(rect.width), h: Math.round(rect.height),
              x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
          })
          .filter((row) => row.w > 8 && row.h > 8);
        // 按文字定位一个容器，把它的 outerHTML 打出来：抽屉/弹层的结构只能靠这个看清
        let nodeHtml = "";
        if (dumpText) {
          const pool = [...document.querySelectorAll("div, section, aside, main, form")]
            .filter(visible)
            .filter((node) => textOf(node).includes(dumpText));
          const inner = pool[pool.length - 1];
          const holder = inner
            ? (inner.closest("[class*='drawer'], [class*='Drawer'], [class*='panel'], [class*='Panel'],"
              + " [class*='modal'], [class*='Modal'], [class*='dialog']") || inner.parentElement)
            : null;
          nodeHtml = holder ? holder.outerHTML.replace(/\s+/g, " ").slice(0, 9000) : "";
        }
        // 悬停展开的菜单面板：短文本 + 类名带 menu/item/nav/sub 的节点都捞出来
        const menuItems = [...document.querySelectorAll("a, li, button, span, div")]
          .filter(visible)
          .map((node) => {
            const text2 = textOf(node);
            if (!text2 || text2.length < 2 || text2.length > 12) return null;
            const cls = String(node.className || "");
            if (!/menu|item|nav|sub|Menu|Item|Nav|Sub/.test(cls)) return null;
            const rect = node.getBoundingClientRect();
            if (rect.width < 8 || rect.height < 8) return null;
            return {text: text2, tag: node.tagName.toLowerCase(), cls: cls.slice(0, 40),
              href: String(node.getAttribute("href") || "").slice(0, 120),
              x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
          })
          .filter(Boolean)
          .slice(0, 120);
        return {url: location.href, title: document.title, links, clickable, fileInputs, rows: rowsDump,
          rightSide, nodeHtml, menuItems,
          viewport: {w: window.innerWidth, h: window.innerHeight, scrollY: Math.round(window.scrollY)},
          bodySample: (document.body.innerText || "").replace(/\s+/g, " ").slice(0, 1200)};
      },
    });
    const facts = {...(after?.result || {}), click: dump?.result || null,
      hover: hoverFacts,
      click_point: clickPoint || null, click_point_ok: probeClicked, shot: shotsProbe,
      click_js_result: clickJsResult,
      file_chooser: chooserFacts, file_chooser_opened: Boolean(chooserFacts),
      frames: framesProbe || await dumpFrames(tab.id)};
    // 截图与断开放到取证之后：千牛的点开抽屉在调试器断开后会自己收起来
    if (cdpAttached) {
      shotsProbe = await snapShot(config, {tabId: tab.id}, "probe-after-click");
      facts.shot = shotsProbe;
      chrome.debugger.onEvent.removeListener(onFileChooser);
      try { await chrome.debugger.detach({tabId: tab.id}); } catch { /* 已断开 */ }
    }
    const menuHit = (facts.clickable || []).filter((row) => /视频|上传|制作|商品|采纳|确认/.test(row.text));
    await report(config, item.rpa_id, {
      state: "ok",
      message: `页面探针：${String(facts.url || url).slice(0, 90)}`
        + (payload.hover_text ? `｜悬停「${payload.hover_text}」(${facts.hover?.ok ? "成功" : "没找到"})` : "")
        + (payload.then_click_text
          ? `｜面板点「${payload.then_click_text}」(${facts.hover?.then_click?.ok ? "成功" : "没找到"})` : "")
        + (payload.click_text ? `｜已点「${payload.click_text}」(${facts.click?.clicked ? "成功" : "没找到"})` : "")
        + (clickPoint ? `｜坐标点击(${clickPoint.x},${clickPoint.y}) ${probeClicked ? "已执行" : "失败"}` : "")
        + (chooserFacts ? `｜弹了选择文件（${chooserFacts.mode || "?"}，node ${chooserFacts.backendNodeId}）` : "")
        + `｜可点控件 ${(facts.clickable || []).length} 个（相关：${menuHit.map((row) => row.text).slice(0, 8).join("/") || "无"}）`
        + `｜上传控件 ${(facts.fileInputs || []).length} 个`
        + (shotsProbe ? `｜截图 ${shotsProbe}` : ""),
      facts,
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "probe_links_failed",
      message: `页面探针失败：${String(error.message || error).slice(0, 160)}`,
    });
  }
}

/** 页面加载诊断：抓失败/非 2xx 请求，定位 SPA 卡住的原因。 */
async function runBuyershowPageDiag(item, config, payload) {
  const url = String(payload.url || "https://qn.taobao.com/home.htm/content-center/unifiedPublishContent");
  const seconds = Math.max(5, Math.min(90, Number(payload.seconds) || 20));
  const events = [];
  const urls = new Map();
  let tabId = 0;
  const onEvent = (source, method, params) => {
    if (source.tabId !== tabId) return;
    try {
      if (method === "Network.responseReceived") {
        const status = params.response && params.response.status;
        if (status && status >= 400) {
          events.push({kind: "http", status, url: String(params.response.url || "").slice(0, 150),
            type: params.type || ""});
        }
      } else if (method === "Network.loadingFailed") {
        events.push({kind: "failed", error: String(params.errorText || "").slice(0, 60),
          type: params.type || "",
          url: String(urls.get(params.requestId) || "").slice(0, 160)});
      } else if (method === "Network.requestWillBeSent") {
        const target = String(params.request && params.request.url || "");
        urls.set(params.requestId, target);
        if (events.length < 200) {
          events.push({kind: "req", method: params.request.method, url: target.slice(0, 160)});
        }
      }
    } catch (error) { /* 忽略 */ }
  };
  try {
    const tab = await chrome.tabs.create({url, active: true});
    tabId = tab.id;
    await waitForTab(tabId, 45000).catch(() => {});
    await chrome.debugger.attach({tabId}, "1.3");
    chrome.debugger.onEvent.addListener(onEvent);
    await chrome.debugger.sendCommand({tabId}, "Network.enable", {}).catch(() => {});
    await chrome.debugger.sendCommand({tabId}, "Page.enable").catch(() => {});
    await chrome.windows.update(tab.windowId, {focused: true}).catch(() => {});
    await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
    await chrome.debugger.sendCommand({tabId}, "Emulation.setFocusEmulationEnabled",
      {enabled: true}).catch(() => {});
    // 重载一次，从导航开始抓
    await chrome.tabs.reload(tabId).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, seconds * 1000));
    const state = await chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const body = (document.body.innerText || "").replace(/\s+/g, " ");
        return {url: location.href, readyState: document.readyState,
          loading: /加载中/.test(body), hasTitle: Boolean(document.querySelector('input[placeholder*="标题"]')),
          sample: body.slice(0, 200)};
      },
    }).then((rows) => (rows || [])[0]?.result || {}).catch(() => ({}));
    chrome.debugger.onEvent.removeListener(onEvent);
    try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
    // 按域名汇总失败（判断是本机网络/拦截，还是千牛自己挂了）
    const hosts = {};
    for (const row of events) {
      if (row.kind === "req") continue;
      let host = "unknown";
      try { host = new URL(row.url || "http://unknown").host; } catch (error) { host = "unknown"; }
      hosts[host] = (hosts[host] || 0) + 1;
    }
    const failures = events.filter((row) => row.kind !== "req");
    const interesting = events.filter((row) => row.kind === "req"
      && /content|publish|microapp|unified|seed|pcdc|api/i.test(String(row.url || "")));
    await report(config, item.rpa_id, {
      state: "ok",
      message: ("页面诊断：" + (state.loading ? "仍卡加载中" : "已就绪")
        + "｜请求 " + events.filter((row) => row.kind === "req").length
        + " 条，失败 " + failures.length + " 条"),
      facts: {url, state, hosts, failures: failures.slice(0, 25),
        requests: interesting.slice(0, 30)},
    });
  } catch (error) {
    try {
      chrome.debugger.onEvent.removeListener(onEvent);
      await chrome.debugger.detach({tabId}).catch(() => {});
    } catch { /* 忽略 */ }
    await report(config, item.rpa_id, {
      state: "failed", error_type: "buyershow_diag_failed",
      message: `诊断失败：${String(error.message || error).slice(0, 160)}`,
      facts: {url, events: events.slice(-20)},
    });
  }
}

/** 买家秀 · 种草发布页填表。dry_run=true 只填表不发布。 */
async function runBuyershowPublish(item, config, payload) {
  const url = "https://qn.taobao.com/home.htm/content-center/unifiedPublishContent";
  const productId = String(payload.product_id || "");
  const keyword = String(payload.keyword || "");
  const wantCount = Math.max(1, Math.min(9, Number(payload.count) || 4));
  const title = String(payload.title || "").slice(0, 30);
  const body = String(payload.body || "").slice(0, 1000);
  const dryRun = Boolean(payload.dry_run);
  const steps = [];
  const record = (name, ok, detail) => steps.push({
    name, ok: Boolean(ok), detail: String(detail || "").slice(0, 240)});
  const progress = (name, ok, detail) => {
    record(name, ok, detail);
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, steps}),
    }).catch(() => {});
  };
  const run = async (func, args, label) => {
    const rows = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true}, args: args || [], func,
    }).catch((error) => [{result: {ok: false, why: String(error.message || error)}}]);
    const list = (rows || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
    const hit = list.find((row) => row.ok) || list[0] || {ok: false, why: "没有返回"};
    const row = Array.isArray(hit) ? hit[0] : hit;
    record(label, row.ok, row.ok ? (row.detail || row.note || "") : (row.why || "失败"));
    return row;
  };
  let tabId = 0;
  try {
    const tab = await chrome.tabs.create({url, active: true});
    tabId = tab.id;
    await waitForTab(tabId, 45000).catch(() => {});
    // 后台标签会被降频，SPA 会一直停在「加载中」：窗口前置 + CDP 焦点模拟（sucai-filler 的做法）
    let focusHeld = false;
    try {
      await chrome.windows.update(tab.windowId, {focused: true}).catch(() => {});
      await chrome.tabs.update(tabId, {active: true, autoDiscardable: false}).catch(() => {});
      await chrome.debugger.attach({tabId}, "1.3");
      focusHeld = true;
      await chrome.debugger.sendCommand({tabId}, "Page.enable").catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Emulation.setFocusEmulationEnabled",
        {enabled: true}).catch(() => {});
      record("窗口前置与焦点模拟", true, "已 bringToFront + setFocusEmulationEnabled");
    } catch (error) {
      record("窗口前置与焦点模拟", false, String(error.message || error).slice(0, 90));
    }
    await new Promise((resolve) => setTimeout(resolve, 2500));
    // 就绪检查：轮询 30 秒，逐帧看有没有标题输入框 / 上传图片图位
    let ready = {ok: false};
    let framesInfo = [];
    for (let tick = 0; tick < 24 && !ready.ok; tick += 1) {
      const rows = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        func: () => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const body = textOf(document.body);
          const title = document.querySelector('input[placeholder*="标题"]');
          const tile = /上传图片|图文描述|点击上传图片/.test(body);
          return {ok: Boolean(title) || tile, title: Boolean(title), tile,
            at: location.href.slice(0, 90), sample: body.slice(0, 160),
            textareas: document.querySelectorAll("textarea").length,
            inputs: document.querySelectorAll("input").length};
        },
      }).catch(() => []);
      framesInfo = (rows || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
      ready = framesInfo.find((row) => row.ok) || {ok: false};
      if (ready.ok) break;
      // 深链接会一直停在「加载中」：退到工作台首页，按左侧菜单点进去
      if (tick === 6) {
        record("深链接卡加载，改走菜单入口", true, "回首页点「内容创作」");
        await chrome.tabs.update(tabId, {url: "https://qn.taobao.com/home.htm"}).catch(() => {});
        await new Promise((resolve) => setTimeout(resolve, 6000));
        const entered = await chrome.scripting.executeScript({
          target: {tabId},
          func: () => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
            const labels = ["内容创作", "统一图文发布", "图文发布", "内容中心"];
            const hits = [];
            for (const label of labels) {
              const node = [...document.querySelectorAll("div, span, a, li")]
                .filter(visible).filter((item2) => textOf(item2) === label)
                .sort((left, right) => {
                  const a = left.getBoundingClientRect();
                  const b = right.getBoundingClientRect();
                  return a.width * a.height - b.width * b.height;
                })[0];
              if (!node) continue;
              const box = node.getBoundingClientRect();
              const base = {bubbles: true, cancelable: true, composed: true,
                clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
              for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown",
                "pointerup", "mouseup", "click"]) {
                const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
                node.dispatchEvent(new EventType(type, base));
              }
              if (typeof node.click === "function") node.click();
              hits.push(label);
            }
            return {clicked: hits};
          },
        }).then((rows) => (rows || [])[0]?.result || {}).catch(() => ({}));
        record("点菜单入口", Boolean(entered.clicked), JSON.stringify(entered.clicked || []));
        await new Promise((resolve) => setTimeout(resolve, 6000));
      }
      await new Promise((resolve) => setTimeout(resolve, 2500));
    }
    if (focusHeld) {
      await chrome.debugger.sendCommand({tabId}, "Emulation.setFocusEmulationEnabled",
        {enabled: false}).catch(() => {});
      await chrome.debugger.detach({tabId}).catch(() => {});
    }
    progress("表单就绪", ready.ok, ready.ok
      ? `在帧 ${ready.frameId}（${String(ready.at || "").slice(0, 60)}）`
      : `30s 未就绪｜帧 ${framesInfo.length} 个`);
    if (!ready.ok) {
      // 失败取证：截一张图 + 每帧 URL，便于判断是卡加载还是入口不对
      let shot = "";
      try {
        await chrome.debugger.attach({tabId}, "1.3");
        await chrome.debugger.sendCommand({tabId}, "Page.enable").catch(() => {});
        shot = await snapShot(config, {tabId}, "buyershow-publish-not-ready").catch(() => "");
      } catch { /* 截图失败不影响回执 */ }
      try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
      const frameUrls = await chrome.scripting.executeScript({
        target: {tabId},
        func: () => ({
          url: location.href,
          iframes: [...document.querySelectorAll("iframe")].map((node) => String(node.src || "").slice(0, 90)),
          readyState: document.readyState,
          modal: Boolean(document.querySelector("[class*='dialog'], [class*='Dialog'], [class*='modal']")),
        }),
      }).then((rows) => (rows || [])[0]?.result || {}).catch(() => ({}));
      await report(config, item.rpa_id, {
        state: "failed", error_type: "buyershow_publish_not_ready",
        message: (`种草发布页 60s 内没就绪：${(framesInfo[0] || {}).sample || ""}`).slice(0, 400),
        facts: {url, page: frameUrls, shot, frames: framesInfo.slice(0, 6), steps},
      });
      return;
    }
    // ① 选图：点开图片位的弹层，在弹层里按关键词搜选
    const opened = await run((word) => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const tile = [...document.querySelectorAll("div, span, a, button")]
        .filter(visible).filter((node) => /点击上传图片|上传图片/.test(textOf(node)))
        .sort((left, right) => {
          const a = left.getBoundingClientRect();
          const b = right.getBoundingClientRect();
          return a.width * a.height - b.width * b.height;
        })[0];
      if (!tile) return {ok: false, why: "没找到「上传图片」图位"};
      tile.click();
      return {ok: true, detail: `已点图位（${textOf(tile).slice(0, 12)}）`, keyword: word};
    }, [keyword], "点开图片位");
    await new Promise((resolve) => setTimeout(resolve, 3500));
    // 弹层里按关键词搜索
    const searched = await run((word) => {
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const inputs = [...document.querySelectorAll("input")].filter(visible)
        .filter((node) => /搜索|关键词|名称/.test(String(node.getAttribute("placeholder") || "")));
      const input = inputs[0];
      if (!input) {
        return {ok: false, why: "弹层里没有搜索框",
          frames: location.href.slice(0, 80)};
      }
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
      setter.call(input, word);
      input.dispatchEvent(new Event("input", {bubbles: true}));
      input.dispatchEvent(new Event("change", {bubbles: true}));
      for (const type of ["keydown", "keypress", "keyup"]) {
        input.dispatchEvent(new KeyboardEvent(type, {key: "Enter", code: "Enter",
          keyCode: 13, which: 13, bubbles: true, cancelable: true}));
      }
      return {ok: true, detail: `已搜「${word}」`, at: location.href.slice(0, 70)};
    }, [keyword], "弹层搜索");
    await new Promise((resolve) => setTimeout(resolve, 4000));
    // 勾选图卡：按关键词匹配，点它的 checkbox / 缩略图
    const picked = await run((word, count) => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const cards = [...document.querySelectorAll(
        "[class*='item'], [class*='Item'], [class*='card'], [class*='Card']")]
        .filter(visible)
        .filter((node) => {
          const box = node.getBoundingClientRect();
          return box.width >= 80 && box.height >= 80;
        })
        .filter((node) => textOf(node).includes(word)
          || [...node.querySelectorAll("img")].some((img) => String(img.getAttribute("alt") || img.getAttribute("title") || "").includes(word)));
      const chosen = [];
      for (const card of cards.slice(0, count)) {
        const input = card.querySelector('input[type="checkbox"]');
        const label = input ? input.closest("label") : card.querySelector("label[class*='checkbox']");
        const img = card.querySelector("img") || card;
        const target = label || input || img;
        if (!target) continue;
        const box = target.getBoundingClientRect();
        const base = {bubbles: true, cancelable: true, composed: true,
          clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
        for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
          const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
          target.dispatchEvent(new EventType(type, base));
        }
        if (typeof target.click === "function") target.click();
        chosen.push(textOf(card).slice(0, 24));
      }
      return {ok: chosen.length > 0, picked: chosen.length, texts: chosen,
        why: chosen.length ? "" : "没匹配到关键词图片卡"};
    }, [keyword, wantCount], "选图");
    await new Promise((resolve) => setTimeout(resolve, 1500));
    // 弹层「确定/确认」
    const confirmed = await run(() => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const button = [...document.querySelectorAll("button, [role='button'], div, span")]
        .filter(visible).filter((node) => /^(确定|确认|完成|使用)$/.test(textOf(node)))
        .sort((left, right) => {
          const a = left.getBoundingClientRect();
          const b = right.getBoundingClientRect();
          return b.bottom - a.bottom;
        })[0];
      if (!button) return {ok: false, why: "弹层里没有确定按钮"};
      button.click();
      return {ok: true, detail: `已点「${textOf(button).slice(0, 8)}」`};
    }, [], "确认选图");
    await new Promise((resolve) => setTimeout(resolve, 2500));
    // ② 填标题与正文
    await run((value) => {
      const input = document.querySelector('input[placeholder*="标题"]');
      if (!input) return {ok: false, why: "没有标题输入框"};
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
      input.focus();
      setter.call(input, value);
      input.dispatchEvent(new Event("input", {bubbles: true}));
      input.dispatchEvent(new Event("change", {bubbles: true}));
      return {ok: true, detail: `标题 ${value.length} 字`};
    }, [title], "填标题");
    await run((value) => {
      const area = document.querySelector("textarea");
      if (!area) return {ok: false, why: "没有正文输入框"};
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
      area.focus();
      setter.call(area, value);
      area.dispatchEvent(new Event("input", {bubbles: true}));
      area.dispatchEvent(new Event("change", {bubbles: true}));
      return {ok: true, detail: `正文 ${value.length} 字`};
    }, [body], "填正文");
    // ③ 挂商品
    const goods = await run((pid) => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const trigger = [...document.querySelectorAll("div, span, a, button")]
        .filter(visible).filter((node) => textOf(node) === "添加商品")
        .sort((left, right) => {
          const a = left.getBoundingClientRect();
          const b = right.getBoundingClientRect();
          return a.width * a.height - b.width * b.height;
        })[0];
      if (!trigger) return {ok: false, why: "没找到「添加商品」"};
      trigger.click();
      return {ok: true, detail: "已点「添加商品」", pid};
    }, [productId], "添加商品入口");
    await new Promise((resolve) => setTimeout(resolve, 2500));
    if (goods.ok) {
      await run((pid) => {
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const input = [...document.querySelectorAll("input")].filter(visible)
          .find((node) => /商品关键词|商品ID|商品/.test(String(node.getAttribute("placeholder") || "")));
        if (!input) return {ok: false, why: "商品搜索框没出现"};
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
        setter.call(input, pid);
        input.dispatchEvent(new Event("input", {bubbles: true}));
        input.dispatchEvent(new Event("change", {bubbles: true}));
        for (const type of ["keydown", "keypress", "keyup"]) {
          input.dispatchEvent(new KeyboardEvent(type, {key: "Enter", code: "Enter",
            keyCode: 13, which: 13, bubbles: true, cancelable: true}));
        }
        return {ok: true, detail: `已搜商品 ${pid}`};
      }, [productId], "搜商品");
      await new Promise((resolve) => setTimeout(resolve, 3500));
      await run((pid) => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const result = [...document.querySelectorAll("div, li, span")]
          .filter(visible).filter((node) => textOf(node).includes(pid))
          .sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return a.width * a.height - b.width * b.height;
          })[0];
        if (!result) return {ok: false, why: `搜索结果里没有 ${pid}`};
        result.click();
        return {ok: true, detail: "已选商品结果"};
      }, [productId], "选商品");
      await new Promise((resolve) => setTimeout(resolve, 1500));
      await run(() => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const button = [...document.querySelectorAll("button, [role='button']")]
          .filter(visible).filter((node) => /^(确定|确认|添加)$/.test(textOf(node)))[0];
        if (!button) return {ok: false, why: "商品弹窗没有确定按钮"};
        button.click();
        return {ok: true, detail: "已确认商品"};
      }, [], "确认商品");
    }
    // ④ 内容无需标注
    await run(() => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const option = [...document.querySelectorAll("div, span, label")]
        .filter(visible).filter((node) => textOf(node) === "内容无需标注")[0];
      if (!option) return {ok: false, why: "没有「内容无需标注」选项（可能已默认）"};
      option.click();
      return {ok: true, detail: "已选「内容无需标注」"};
    }, [], "创作者声明");
    await new Promise((resolve) => setTimeout(resolve, 1200));
    if (dryRun) {
      await report(config, item.rpa_id, {
        state: "ok", message: "dry-run：表单已填完，未点发布",
        facts: {url, product_id: productId, keyword, title, body_len: body.length,
          dry_run: true, steps},
      });
      return;
    }
    // ⑤ 发布 + 二次确认
    const published = await run(() => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const button = [...document.querySelectorAll("button, [role='button'], div, span")]
        .filter(visible).filter((node) => textOf(node) === "发布内容")
        .sort((left, right) => {
          const a = left.getBoundingClientRect();
          const b = right.getBoundingClientRect();
          return a.width * a.height - b.width * b.height;
        })[0];
      if (!button) return {ok: false, why: "没找到「发布内容」"};
      button.click();
      return {ok: true, detail: "已点「发布内容」"};
    }, [], "点发布");
    await new Promise((resolve) => setTimeout(resolve, 2500));
    await run(() => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const button = [...document.querySelectorAll("button, [role='button']")]
        .filter(visible).filter((node) => /^(确认|确定|确认发布)$/.test(textOf(node)))[0];
      if (!button) return {ok: false, why: "没有二次确认按钮（可能直接发布了）"};
      button.click();
      return {ok: true, detail: `已点「${textOf(button).slice(0, 6)}」`};
    }, [], "二次确认");
    // ⑥ 等成功信号
    let done = {ok: false};
    for (let tick = 0; tick < 12 && !done.ok; tick += 1) {
      await new Promise((resolve) => setTimeout(resolve, 3000));
      done = await run(() => {
        const body = (document.body.innerText || "").replace(/\s+/g, " ");
        const hit = /发布成功|已发布|提交成功|审核中/.test(body);
        return {ok: hit, detail: hit ? "页面出现成功信号" : "",
          why: hit ? "" : `未出现成功信号（${location.href.slice(-40)}）`};
      }, [], "等发布结果");
      if (done.ok) break;
    }
    await report(config, item.rpa_id, {
      state: done.ok ? "ok" : "needs_review",
      error_type: done.ok ? "" : "buyershow_publish_unconfirmed",
      message: done.ok
        ? `买家秀已发布：商品 ${productId}｜标题「${title}」`
        : `点了发布但没读到成功信号，请人工确认（结果未确认，不会自动重发）`,
      facts: {url, product_id: productId, keyword, title, body_len: body.length,
        picked: picked.picked || 0, published: published.ok, steps},
    });
  } catch (error) {
    try {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "buyershow_publish_failed",
        message: `种草发布失败：${String(error.message || error).slice(0, 160)}`,
        facts: {url, product_id: productId, steps},
      });
    } catch { /* 已回执 */ }
  }
}

/** 买家秀 · 把 4 张图传进图片空间（文件名 种草<尾号>-N.jpg），并按关键词回查数量。 */
async function runBuyershowSpaceUpload(item, config, payload) {
  const url = "https://qn.taobao.com/home.htm/material-center/mine-material/sucai-tu";
  const keyword = String(payload.keyword || "").trim();
  const urls = (payload.urls || []).map((value) => String(value)).filter(Boolean);
  const names = (payload.names || []).map((value) => String(value)).filter(Boolean);
  const steps = [];
  const record = (name, ok, detail) => steps.push({
    name, ok: Boolean(ok), detail: String(detail || "").slice(0, 200)});
  const progress = (name, ok, detail) => {
    record(name, ok, detail);
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, steps}),
    }).catch(() => {});
  };
  let tabId = 0;
  try {
    if (!keyword || !urls.length) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "buyershow_space_bad_args",
        message: "缺少 keyword 或 urls（需要 4 张图与 种草<尾号> 关键词）",
      });
      return;
    }
    const verifyOnly = Boolean(payload.verify_only);
    const tab = await ensureTab(url);
    tabId = tab.id;
    await waitForTab(tabId, 40000).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 3500));
    record("打开图片空间", true, url);
    let state2 = {};
    let hit = null;
    if (verifyOnly) {
      steps.push({name: "只读回查", ok: true, detail: "跳过上传，仅按关键词回查"});
    } else {
    // 切到「图片」tab（素材库默认可能停在视频）
    const switched = await chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const node = [...document.querySelectorAll("li, [role='tab'], span, a")]
          .filter(visible).filter((item2) => textOf(item2) === "图片")
          .sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return a.width * a.height - b.width * b.height;
          })[0];
        if (!node) return false;
        node.click();
        return true;
      },
    }).then((rows) => (rows || [])[0]?.result).catch(() => false);
    record("切到图片素材", switched, switched ? "已点「图片」tab" : "没找到「图片」tab");
    await new Promise((resolve) => setTimeout(resolve, 2000));
    // 点「上传文件」，把 4 张图一次性塞进 file input
    const injected = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      args: [urls, names],
      func: (imageUrls, fileNames) => new Promise((resolve) => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const trigger = [...document.querySelectorAll("button, div, span, a")]
          .filter(visible).filter((node) => textOf(node) === "上传文件")
          .sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return a.width * a.height - b.width * b.height;
          })[0];
        if (trigger && typeof trigger.click === "function") trigger.click();
        const pick = () => [...document.querySelectorAll('input[type="file"]')]
          .filter((node) => !/video|mp4/i.test(node.getAttribute("accept") || ""))[0]
          || document.querySelector('input[type="file"]');
        const attempt = (left) => {
          const input = pick();
          if (!input) {
            if (left <= 0) {
              resolve({ok: false, why: "页面里没有 file input"});
              return;
            }
            setTimeout(() => attempt(left - 1), 700);
            return;
          }
          let done = 0;
          const files = [];
          const errors = [];
          imageUrls.forEach((url, index) => {
            chrome.runtime.sendMessage({type: "dsh:read-file", url}, (reply) => {
              const error = chrome.runtime.lastError;
              if (error || !reply?.base64) {
                errors.push(`${index + 1}:${error?.message || reply?.error || "空"}`);
              } else {
                try {
                  const binary = atob(reply.base64);
                  const bytes = new Uint8Array(binary.length);
                  for (let cursor = 0; cursor < binary.length; cursor += 1) {
                    bytes[cursor] = binary.charCodeAt(cursor);
                  }
                  files.push(new File([bytes], fileNames[index] || `image-${index + 1}.jpg`,
                    {type: "image/jpeg"}));
                } catch (err2) {
                  errors.push(`${index + 1}:${String(err2.message || err2).slice(0, 40)}`);
                }
              }
              done += 1;
              if (done < imageUrls.length) return;
              if (!files.length) {
                resolve({ok: false, why: `4 张都没取到：${errors.join(" / ").slice(0, 120)}`});
                return;
              }
              try {
                const transfer = new DataTransfer();
                files.forEach((file) => transfer.items.add(file));
                input.files = transfer.files;
                input.dispatchEvent(new Event("input", {bubbles: true}));
                input.dispatchEvent(new Event("change", {bubbles: true}));
                resolve({ok: true, count: files.length, names: files.map((file) => file.name),
                  errors, at: location.href.slice(0, 60)});
              } catch (err3) {
                resolve({ok: false, why: String(err3.message || err3).slice(0, 90)});
              }
            });
          });
        };
        attempt(6);
      }),
    }).catch((error) => [{result: {ok: false, why: String(error.message || error)}}]);
    const rows = (injected || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
    hit = rows.find((row) => row.ok) || rows[0] || {ok: false, why: "没有返回"};
    progress("塞入 4 张图", hit.ok, hit.ok
      ? `已塞入 ${hit.count} 张：${(hit.names || []).join(", ")}`
      : String(hit.why || "失败"));
    await new Promise((resolve) => setTimeout(resolve, 4000));
    // 上传面板底部「确定」
    const confirmed = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const node = [...document.querySelectorAll("button, [role='button']")]
          .filter(visible).filter((item2) => /^(确定|确认|开始上传|完成)$/.test(textOf(item2)))
          .sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return b.bottom - a.bottom;
          })[0];
        if (!node) return false;
        node.click();
        return true;
      },
    }).then((rows2) => (rows2 || []).some((row) => row.result === true)).catch(() => false);
    record("确认上传", confirmed, confirmed ? "已点「确定」" : "没找到「确定」按钮");
    // 等上传完成：页面出现「N 个文件上传成功」或列表里出现关键词
    for (let tick = 0; tick < 20; tick += 1) {
      await new Promise((resolve) => setTimeout(resolve, 3000));
      state2 = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        args: [keyword],
        func: (word) => {
          const body = (document.body.innerText || "").replace(/\s+/g, " ");
          const match = body.match(/(\d+)\s*个文件上传成功/);
          return {uploaded: match ? Number(match[1]) : 0, uploading: /上传中|正在上传|\d+%/.test(body),
            mentioned: word ? body.includes(word) : false, sample: body.slice(0, 120)};
        },
      }).then((rows3) => (rows3 || []).map((row) => row.result || {})
        .sort((left, right) => (right.uploaded || 0) - (left.uploaded || 0))[0] || {})
        .catch(() => ({}));
      if ((state2.uploaded || 0) >= urls.length) break;
      if (!state2.uploading && tick > 4 && state2.uploaded) break;
    }
    progress("等待上传完成", (state2.uploaded || 0) >= urls.length,
      `已上传 ${state2.uploaded || 0}/${urls.length} 张｜${String(state2.sample || "").slice(0, 80)}`);
    }
    // 回查：按关键词搜索，确认 4 张都在
    const verified = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      args: [keyword],
      func: (word) => {
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const inputs = [...document.querySelectorAll("input")].filter(visible)
          .filter((node) => /搜索|名称|关键词|文件/i.test(String(node.getAttribute("placeholder") || "")));
        const input = inputs[0];
        if (!input) return {searched: false, why: "没有搜索框"};
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
        setter.call(input, word);
        input.dispatchEvent(new Event("input", {bubbles: true}));
        input.dispatchEvent(new Event("change", {bubbles: true}));
        for (const type of ["keydown", "keypress", "keyup"]) {
          input.dispatchEvent(new KeyboardEvent(type, {key: "Enter", code: "Enter",
            keyCode: 13, which: 13, bubbles: true, cancelable: true}));
        }
        return {searched: true, value: String(input.value || "")};
      },
    }).then((rows4) => (rows4 || []).map((row) => row.result || {}).find((row) => row.searched)
      || {searched: false}).catch(() => ({searched: false}));
    await new Promise((resolve) => setTimeout(resolve, 4000));
    const found = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      args: [keyword],
      func: (word) => {
        // 数「不同文件名」：列表卡片会把多个文件渲染在一块，按卡片数会少算
        const body = (document.body.innerText || "").replace(/\s+/g, " ");
        const pattern = new RegExp(word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
          + "-\\d+(?:\\.(?:jpg|jpeg|png|webp))?", "gi");
        const names = [...new Set((body.match(pattern) || []).map((hit) => hit.toLowerCase()))];
        return {names, count: names.length, sample: body.slice(0, 100)};
      },
    }).then((rows5) => (rows5 || []).map((row) => row.result || {})
      .sort((left, right) => (right.count || 0) - (left.count || 0))[0] || {count: 0, names: []})
      .catch(() => ({count: 0, names: []}));
    const ok = (found.names || []).length >= urls.length;
    progress("按关键词回查", ok,
      `搜「${keyword}」命中 ${(found.names || []).length} 个文件名：`
      + `${(found.names || []).join(", ")}`);
    await report(config, item.rpa_id, {
      state: ok ? "ok" : "needs_review",
      error_type: ok ? "" : "buyershow_space_unverified",
      message: ok
        ? `已把 ${urls.length} 张图传进图片空间（关键词 ${keyword}）`
        : `上传后按关键词只查到 ${found.count || 0} 张（应 ${urls.length} 张），需要人工核对`,
      facts: {keyword, urls, names, injected: hit, uploaded: state2, verify: found,
        keyword_search: verified, steps},
    });
  } catch (error) {
    try {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "buyershow_space_failed",
        message: `图片空间上传失败：${String(error.message || error).slice(0, 160)}`,
        facts: {keyword, urls, steps},
      });
    } catch { /* 已回执 */ }
  }
}

/** 买家秀：读平台 token（ps_token cookie）并回传中台，后续生图由中台直连后端。
 *  顺便打一次 /api/me 验证 token 与额度，回执里带上余额与单价。 */
async function ensureSoutuiTab(url) {
  /** 复用已经打开的素材中心标签页（优先当前激活的那个），没有才新开。
   *  人在自己那个标签页里点「发布素材」，如果我们另开一个，就永远抓不到抽屉。
   */
  try {
    const tabs = await chrome.tabs.query({url: "https://myseller.taobao.com/*"});
    const usable = (tabs || []).filter((row) => row.id && /material-management/.test(String(row.url || "")));
    const pick = usable.find((row) => row.active) || usable[0];
    if (pick) {
      await chrome.tabs.update(pick.id, {active: true}).catch(() => {});
      await chrome.windows.update(pick.windowId, {focused: true}).catch(() => {});
      return pick;
    }
  } catch (error) { /* 忽略 */ }
  return ensureTab(url);
}


async function runSoutuiScan(item, config, payload) {
  /** 扫所有 myseller/taobao 标签页 × 所有帧，找「发视频 / 上传 / 添加标题」出现在哪。 */
  const seconds = Math.max(15, Math.min(180, Number(payload.seconds) || 60));
  const steps = [];
  const record = (name, ok, detail) => {
    steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 600)});
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, steps: steps.slice(-40)}),
    }).catch(() => {});
  };
  const probeOne = async (tabId) => chrome.scripting.executeScript({
    target: {tabId, allFrames: true},
    func: () => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const body = textOf(document.body);
      const inputs = [...document.querySelectorAll("input")].map((node) => ({
        placeholder: node.getAttribute("placeholder") || "",
        maxlength: node.getAttribute("maxlength") || "",
        type: node.getAttribute("type") || "text",
      })).filter((row) => row.placeholder || row.maxlength);
      const textareas = [...document.querySelectorAll("textarea")].map((node) => ({
        placeholder: node.getAttribute("placeholder") || "",
        maxlength: node.getAttribute("maxlength") || "",
      }));
      const buttons = [...document.querySelectorAll("button")]
        .map((node) => textOf(node).slice(0, 12)).filter(Boolean).slice(0, 30);
      return {
        href: location.href,
        signals: {
          faVideo: /发视频/.test(body),
          shangchuan: /上传视频|点击上传|添加图片|上传/.test(body),
          biaoti: /添加标题/.test(body),
          miaoshu: /内容描述/.test(body),
          queren: /确认|确定/.test(body),
        },
        bodyHead: body.slice(0, 160),
        inputs: inputs.slice(0, 12),
        textareas: textareas.slice(0, 6),
        buttons,
        files: [...document.querySelectorAll('input[type="file"]')].length,
      };
    },
  }).catch(() => []);

  try {
    const all = await chrome.tabs.query({url: ["https://myseller.taobao.com/*", "https://*.taobao.com/*"]});
    const tabs = (all || []).filter((row) => row.id && /material|myseller|qn\.taobao/.test(String(row.url || "")));
    record("候选标签页", Boolean(tabs.length),
      tabs.map((row) => `${row.id}:${String(row.url).slice(0, 70)}`).join(" | ") || "没有匹配的标签页");
    const deadline = Date.now() + seconds * 1000;
    let best = null;
    while (Date.now() < deadline) {
      for (const tab of tabs) {
        const frames = await probeOne(tab.id);
        for (const frame of frames || []) {
          const data = frame?.result || {};
          const s = data.signals || {};
          const score = [s.faVideo, s.shangchuan, s.biaoti, s.miaoshu].filter(Boolean).length;
          if (score >= 2) {
            best = {tabId: tab.id, tabUrl: String(tab.url || ""), frameId: frame.frameId, ...data};
            break;
          }
        }
        if (best) break;
      }
      if (best) break;
      await new Promise((resolve) => setTimeout(resolve, 4000));
    }
    if (best) {
      record("找到抽屉", true,
        `tab ${best.tabId}｜frame ${best.frameId}｜${String(best.href).slice(0, 80)}`);
      record("抽屉字段", true,
        `inputs=${JSON.stringify(best.inputs).slice(0, 300)}｜`
        + `textarea=${JSON.stringify(best.textareas).slice(0, 200)}｜`
        + `按钮=${(best.buttons || []).join("/")}｜file=${best.files}`);
    } else {
      record("找到抽屉", false, `窗口 ${seconds} 秒内所有标签页/帧都没出现「发视频+上传」信号`);
    }
    await report(config, item.rpa_id, {
      state: best ? "ok" : "failed",
      message: best
        ? `找到发视频抽屉：tab ${best.tabId} / frame ${best.frameId}`
        : "没找到抽屉（请确认点的是「发布素材 → 发视频」）",
      facts: {steps, best},
    });
  } catch (error) {
    try {
      await report(config, item.rpa_id, {
        state: "failed", message: `扫描出错：${String(error.message || error).slice(0, 200)}`,
        facts: {steps},
      });
    } catch (inner) { /* 忽略 */ }
  }
}


async function runSoutuiMenu(item, config, payload) {
  /** 诊断：「发布素材 ▾」的下拉到底怎么出。
   *  逐个候选元素做 悬停 → 点击，每一步都记录「新增了哪些文本 / 出现了哪些浮层 / iframe 状态」。
   */
  const url = String(payload.url
    || "https://myseller.taobao.com/home.htm/material-center/material-management?tab=recommend");
  const steps = [];
  let tabId = 0;
  let attached = false;
  const record = (name, ok, detail) => {
    steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 700)});
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, steps: steps.slice(-40)}),
    }).catch(() => {});
  };
  const snapshot = async () => chrome.scripting.executeScript({
    target: {tabId},
    func: () => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const visible = (node) => {
        const rect = node.getBoundingClientRect();
        const style = getComputedStyle(node);
        return rect.width > 2 && rect.height > 2 && style.display !== "none"
          && style.visibility !== "hidden" && Number(style.opacity || 1) > 0.05;
      };
      const boxOf = (node) => {
        const rect = node.getBoundingClientRect();
        return [Math.round(rect.left), Math.round(rect.top), Math.round(rect.width),
          Math.round(rect.height)];
      };
      const rows = [...document.querySelectorAll("*")].filter(visible)
        .filter((node) => node.children.length === 0 || ["BUTTON", "LI", "A"].includes(node.tagName))
        .map((node) => ({text: textOf(node).slice(0, 20), tag: String(node.tagName || "").toLowerCase(),
          cls: String(node.className || "").slice(0, 50), box: boxOf(node)}))
        .filter((row) => row.text);
      const floats = [...document.querySelectorAll("[class*='next-menu'], [role='menu'], "
        + "[class*='next-overlay'], [class*='popup'], [class*='Popup'], [class*='overlay'], "
        + "[class*='dropdown'], [class*='Dropdown'], [class*='popover']")]
        .filter(visible)
        .map((node) => ({cls: String(node.className || "").slice(0, 60),
          text: textOf(node).slice(0, 60), box: boxOf(node)}));
      const iframes = [...document.querySelectorAll("iframe")].map((node) => {
        const style = getComputedStyle(node);
        return {src: String(node.src || "").slice(0, 90), box: boxOf(node),
          visibility: style.visibility, opacity: style.opacity, display: style.display};
      });
      return {rows, floats, iframes, viewport: {w: window.innerWidth, h: window.innerHeight}};
    },
  }).then((rows) => rows?.[0]?.result
    || {rows: [], floats: [], iframes: []}).catch(() => ({rows: [], floats: [], iframes: []}));

  try {
    const tab = await ensureSoutuiTab(url);
    tabId = tab.id;
    if (tab.status && tab.status !== "complete") await waitForTab(tabId, 60000).catch(() => {});
    await chrome.windows.update(tab.windowId, {focused: true}).catch(() => {});
    await chrome.tabs.update(tabId, {active: true}).catch(() => {});
    await sleep(2000);
    try {
      await chrome.debugger.attach({tabId}, "1.3");
      attached = true;
      await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
      record("调试通道", true, `attach｜${String(tab.url || "").slice(0, 80)}`);
    } catch (error) {
      record("调试通道", false, String(error.message || error).slice(0, 140));
      throw new Error("调试通道没接上");
    }
    const scan = await chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => {
          const rect = node.getBoundingClientRect();
          return rect.width > 2 && rect.height > 2;
        };
        return [...document.querySelectorAll("*")].filter(visible)
          .filter((node) => /发布素材/.test(textOf(node)) && textOf(node).length <= 16)
          .map((node) => {
            const rect = node.getBoundingClientRect();
            const chain = [];
            let current = node;
            for (let index = 0; index < 5 && current; index += 1) {
              chain.push(`${current.tagName.toLowerCase()}.${String(current.className || "").slice(0, 40)}`);
              current = current.parentElement;
            }
            return {tag: String(node.tagName || "").toLowerCase(),
              cls: String(node.className || "").slice(0, 50), text: textOf(node).slice(0, 20),
              box: [Math.round(rect.left), Math.round(rect.top), Math.round(rect.width),
                Math.round(rect.height)],
              chain: chain.join(" < ")};
          });
      },
    }).then((rows) => rows?.[0]?.result || []).catch(() => []);
    record("候选元素", Boolean(scan.length), scan.slice(0, 8).map((row, index) =>
      `#${index} ${row.tag}.${row.cls} box=${row.box.join("/")} 「${row.text}」 chain=${row.chain}`
    ).join(" ‖ ").slice(0, 900));
    const base = await snapshot();
    const seen = new Set(base.rows.map((row) => row.text));
    record("基线", true, `元素 ${base.rows.length}｜浮层 ${base.floats.length}｜iframe `
      + `${base.iframes.length}｜viewport ${JSON.stringify(base.viewport)}｜`
      + (base.iframes || []).map((row) => `${row.box.join("x")} ${row.visibility}/${row.opacity}/`
        + `${row.display} ${row.src.slice(0, 40)}`).join(" | ").slice(0, 300));

    for (let index = 0; index < Math.min(scan.length, 4); index += 1) {
      const row = scan[index];
      const x = Math.round(row.box[0] + row.box[2] / 2);
      const y = Math.round(row.box[1] + row.box[3] / 2);
      await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
        {type: "mouseMoved", x, y}).catch(() => {});
      await sleep(1500);
      const afterHover = await snapshot();
      const hoverNew = afterHover.rows.map((item) => item.text).filter((text) => !seen.has(text));
      record(`#${index} 悬停(${x},${y})`, Boolean(hoverNew.length || afterHover.floats.length),
        `新增：${hoverNew.slice(0, 20).join("/") || "无"}｜浮层：${(afterHover.floats || [])
          .map((item) => `${item.text}[${item.cls}]`).join(" / ") || "无"}`);
      await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
        {type: "mousePressed", x, y, button: "left", clickCount: 1}).catch(() => {});
      await sleep(90);
      await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
        {type: "mouseReleased", x, y, button: "left", clickCount: 1}).catch(() => {});
      await sleep(2200);
      const afterClick = await snapshot();
      const clickNew = afterClick.rows.map((item) => item.text).filter((text) => !seen.has(text));
      record(`#${index} 点击`, Boolean(clickNew.length || afterClick.floats.length),
        `新增：${clickNew.slice(0, 20).join("/") || "无"}｜浮层：${(afterClick.floats || [])
          .map((item) => `${item.text}[${item.cls}]`).join(" / ") || "无"}`);
      const menuHit = afterClick.rows.find((item) => /发视频|发图文/.test(item.text));
      if (menuHit) {
        record("找到菜单项", true, `「${menuHit.text}」box=${menuHit.box.join("/")}`);
        break;
      }
      for (const type of ["keyDown", "keyUp"]) {
        await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
          {type, key: "Escape", code: "Escape", windowsVirtualKeyCode: 27}).catch(() => {});
      }
      await sleep(900);
    }
    const shot = await snapShot(config, {tabId}, "soutui-menu");
    await report(config, item.rpa_id,
      {state: "ok", message: "「发布素材」下拉诊断完成", facts: {steps, shot}});
  } catch (error) {
    try {
      await report(config, item.rpa_id, {state: "failed",
        message: `下拉诊断出错：${String(error.message || error).slice(0, 200)}`, facts: {steps}});
    } catch (inner) { /* 忽略 */ }
  } finally {
    if (attached) {
      try { await chrome.debugger.detach({tabId}); } catch (error) { /* 已断开 */ }
    }
  }
}


async function runSoutuiInspect(item, config, payload) {
  /** 只读快照：等人点开「发布素材 → 发视频」，把抽屉里的输入框/按钮/文案结构抓回来。 */
  const url = String(payload.url
    || "https://myseller.taobao.com/home.htm/material-center/material-management?tab=recommend");
  const seconds = Math.max(20, Math.min(180, Number(payload.seconds) || 60));
  let tabId = 0;
  let tabUrl = "";
  const steps = [];
  const record = (name, ok, detail) => {
    steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 300)});
  };
  const runInPage = async (func, args = []) => chrome.scripting.executeScript(
    {target: {tabId}, args, func}
  ).then((rows) => (rows || [])[0]?.result).catch(() => null);
  try {
    const tab = await ensureSoutuiTab(url);
    tabId = tab.id;
    tabUrl = String(tab.url || "");
    if (tab.status && tab.status !== "complete") {
      await waitForTab(tabId, 45000).catch(() => {});
      await new Promise((resolve) => setTimeout(resolve, 3000));
    }
    await chrome.windows.update(tab.windowId, {focused: true}).catch(() => {});
    await chrome.tabs.update(tabId, {active: true}).catch(() => {});
    record("复用标签页", true, tabUrl.slice(0, 90));
    await runInPage(() => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ");
      const pick = [...document.querySelectorAll("div, section, span")]
        .filter((node) => /素材管理列表/.test(textOf(node))).pop();
      if (pick) { pick.scrollIntoView({block: "start"}); window.scrollBy(0, 120); }
      return true;
    });
    record("已滚动到素材列表", true, `请在 ${seconds} 秒内点：发布素材 → 发视频`);
    const samples = [];
    const deadline = Date.now() + seconds * 1000;
    while (Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, 5000));
      const snap = await runInPage(() => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const drawer = [...document.querySelectorAll("[class*='drawer'], [class*='Drawer'], [class*='modal'], [class*='Modal'], [class*='dialog'], [class*='Dialog'], [class*='panel'], [class*='Panel']")]
          .filter(visible)
          .filter((node) => /上传|标题|描述|关联商品|确认/.test(textOf(node)))
          .sort((left, right) => right.getBoundingClientRect().width * right.getBoundingClientRect().height
            - left.getBoundingClientRect().width * left.getBoundingClientRect().height)[0];
        const holder = drawer || document.body;
        return {
          body: textOf(document.body).slice(-300),
          drawer: Boolean(drawer),
          drawerText: drawer ? textOf(drawer).slice(0, 600) : "",
          inputs: [...holder.querySelectorAll("input")].map((node) => ({
            type: node.getAttribute("type") || "text",
            placeholder: node.getAttribute("placeholder") || "",
            maxlength: node.getAttribute("maxlength") || "",
            cls: String(node.className || "").slice(0, 40),
          })).slice(0, 20),
          textareas: [...holder.querySelectorAll("textarea")].map((node) => ({
            placeholder: node.getAttribute("placeholder") || "",
            maxlength: node.getAttribute("maxlength") || "",
          })).slice(0, 8),
          buttons: [...holder.querySelectorAll("button")].filter(visible)
            .map((node) => textOf(node).slice(0, 14)).filter(Boolean).slice(0, 24),
          files: [...holder.querySelectorAll('input[type="file"]')].map((node) => ({
            accept: node.getAttribute("accept") || ""})),
          uploadHints: [...holder.querySelectorAll("[class*='upload'], [class*='Upload']")]
            .filter(visible).map((node) => textOf(node).slice(0, 20)).filter(Boolean).slice(0, 10),
        };
      }) || {};
      if (snap && snap.drawer) {
        samples.push(snap);
        if (samples.length >= 1) break;
      }
    }
    const found = samples[0] || {};
    record("抓抽屉", Boolean(found.drawer),
      found.drawer ? `抽屉文本：${String(found.drawerText).slice(0, 200)}` : "窗口期没抓到抽屉");
    await report(config, item.rpa_id, {
      state: found.drawer ? "ok" : "failed",
      message: found.drawer ? "已抓到发视频抽屉结构" : "窗口期内没检测到抽屉",
      facts: {steps, snapshot: found, seconds},
    });
  } catch (error) {
    try {
      await report(config, item.rpa_id, {state: "failed",
        message: `快照失败：${String(error.message || error).slice(0, 200)}`, facts: {steps}});
    } catch (inner) { /* 忽略 */ }
  }
}


/** 全帧按文字找可点元素（面积最小者优先）；返回帧内坐标，交给真实鼠标去点。 */
function soutuiTextProbe(list, wantExact, longest) {
  const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
  const visible = (node) => {
    const rect = node.getBoundingClientRect();
    return rect.width > 2 && rect.height > 2 && rect.top > -800 && rect.top < window.innerHeight + 300;
  };
  const nodes = [...document.querySelectorAll("button, [role='button'], li, a, span, div, label")]
    .filter(visible)
    .filter((node) => {
      const value = textOf(node);
      if (!value || value.length > longest) return false;
      return list.some((text) => (wantExact ? value === text : value.includes(text)));
    })
    .sort((left, right) => {
      const a = left.getBoundingClientRect();
      const b = right.getBoundingClientRect();
      return a.width * a.height - b.width * b.height;
    });
  const node = nodes[0];
  if (!node) return null;
  node.scrollIntoView({block: "center", inline: "center", behavior: "instant"});
  const rect = node.getBoundingClientRect();
  return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
    text: textOf(node).slice(0, 20), tag: String(node.tagName || "").toLowerCase(),
    w: Math.round(rect.width), h: Math.round(rect.height)};
}


// 注入到发布抽屉。只认添加图片区域的缩略图，角标按中心点归属，不能读整组父节点文字。
function readSoutuiQuality(prefix, pickerImages, expected) {
  const text = node => String(node.innerText || "").replace(/\s+/g, " ").trim();
  const bad = /疑似\s*劣质\s*AI|劣质\s*AI|疑似\s*AI|疑似劣质|劣质图像|质量待优化|待优化/i;
  const nodes = [...document.querySelectorAll("div,span,label,p,strong,b,em,i,section,h3,h4,img,a")];
  const visible = nodes.filter(node => {
    const rect = node.getBoundingClientRect();
    return rect.width && rect.height && getComputedStyle(node).visibility !== "hidden";
  });
  const heading = pattern => visible.find(node => pattern.test(text(node))
    || [...node.childNodes].some(child => child.nodeType === 3 && pattern.test(child.textContent.trim()))
  )?.getBoundingClientRect();
  const start = heading(/^\*?\s*添加图片\s*\*?$/);
  const end = heading(/^\*?\s*添加标题\s*\*?$/);
  const tiles = [];
  const baseName = src => String(src || "").split(/[?#]/)[0].split("/").pop()
    .replace(/(\.(?:jpe?g|png|webp))_.+$/i, "$1");
  if (start && end) {
    for (const node of visible) {
      const rect = node.getBoundingClientRect();
      if (rect.width < 40 || rect.height < 40 || rect.left < start.left - 12
          || rect.top < start.top || rect.bottom > end.top + 2) continue;
      const bg = getComputedStyle(node).backgroundImage || "";
      const src = node.currentSrc || node.src || bg.match(/url\(["']?([^"')]+)/)?.[1];
      if (!src) continue;
      if (tiles.some(t => Math.abs(t.rect.left - rect.left) < 6 && Math.abs(t.rect.top - rect.top) < 6)) continue;
      tiles.push({rect, src: baseName(src), name: [node.alt, node.title, baseName(src)].join(" ")});
    }
  }
  tiles.sort((a, b) => Math.abs(a.rect.top - b.rect.top) < 10
    ? a.rect.left - b.rect.left : a.rect.top - b.rect.top);
  const flagged = [];
  const textHits = [];
  for (const node of visible) {
    const value = text(node);
    if (!value || value.length > 80) continue;
    const hit = value.match(bad);
    if (!hit || [...node.children].some(child => bad.test(text(child)))) continue;
    const box = node.getBoundingClientRect();
    const x = box.left + box.width / 2, y = box.top + box.height / 2;
    const matches = tiles.filter(({rect}) => box.width <= rect.width + 8
      && x >= rect.left && x < rect.right && y >= rect.top && y < rect.bottom);
    if (matches.length !== 1 && !/疑似|劣质/.test(hit[0])) continue;
    if (!textHits.includes(hit[0])) textHits.push(hit[0]);
    if (matches.length !== 1 || /请删除|请修改|再提交/.test(value)) continue;
    const index = tiles.indexOf(matches[0]) + 1;
    if (!flagged.some(f => f.index === index)) flagged.push({index, text: hit[0]});
  }
  // 有些提示是抽屉外的短时浮层，未能确定图片时只返回篇级原因。
  const general = text(document.body).match(/疑似\s*劣质\s*AI|劣质\s*AI|疑似\s*AI|劣质图像/i);
  if (general && !textHits.includes(general[0])) textHits.push(general[0]);
  // 图片空间可能倒序。通过同一张 CDN 图片及其文件名前缀还原上传序号。
  const indices = tiles.map(tile => {
    if (!prefix) return 0;
    const names = [tile.name, ...pickerImages.filter(p => tile.src && baseName(p.src) === tile.src)
      .map(p => p.name)];
    const numbers = new Set();
    for (const name of names) {
      for (const tail of String(name).split(prefix + "-").slice(1)) {
        const number = Number(tail.match(/^(\d+)\b/)?.[1]);
        if (number > 0 && number <= expected) numbers.add(number);
      }
    }
    return numbers.size === 1 ? [...numbers][0] : 0;
  });
  const mapped = tiles.length === expected && !indices.includes(0) && new Set(indices).size === expected;
  if (mapped) for (const flag of flagged) flag.index = indices[flag.index - 1];
  return {total: tiles.length, flagged, textHits, indexBasis: mapped ? "upload" : "drawer"};
}

async function scanQualityBadges(tabId, frameId, prefix, pickerImages, expected) {
  const target = Number.isFinite(frameId) ? {tabId, frameIds: [frameId]} : {tabId};
  const rows = await chrome.scripting.executeScript({
    target, func: readSoutuiQuality, args: [prefix, pickerImages, expected],
  }).catch(() => []);
  return rows?.[0]?.result || {total: 0, flagged: [], textHits: []};
}

/** 质量预检有没有问题：逐张命中，或者抽屉正文里就出现了「疑似劣质 AI」字样（没对上具体哪张）。 */
function hasQualityProblem(quality) {
  const value = quality || {};
  return Boolean((value.flagged || []).length || (value.textHits || []).length);
}

/** 质量预检的一句话结论：回执、日志、任务提示都用它，免得各处各写一份还漏掉 textHits。 */
function qualityProblemText(quality) {
  const value = quality || {};
  const flagged = value.flagged || [];
  if (flagged.length) {
    return `${flagged.length}/${value.total || 0} 张图被平台标「${flagged[0].text}」`;
  }
  const hits = value.textHits || [];
  if (hits.length) return `抽屉里出现 ${hits.length} 处质量提示（${hits[0].slice(0, 24)}）`;
  return "";
}

function exactSoutuiCards(thumbs, prefix, expected) {
  const cards = new Map();
  const marker = prefix + "-";
  for (const card of thumbs) {
    if (!card.src) continue;
    const names = String(card.name || "").split(/[\s：:"']+/).filter(name => name.startsWith(marker));
    const numbers = new Set(names.map(name => Number(name.slice(marker.length).match(/^(\d+)\.(?:jpe?g|png|webp)$/i)?.[1]))
      .filter(number => number > 0 && number <= expected));
    if (numbers.size !== 1) continue;
    const [number] = numbers;
    if (!cards.has(number)) cards.set(number, card);
  }
  return cards;
}

async function runSoutuiVideo(item, config, payload) {
  /** 搜推素材 → 发视频 / 发图文：发布素材 ▾ → 发视频|发图文 → 抽屉里上传素材 + 标题 + 内容描述 → 确认。
   *
   *  form=video 走视频（单个 mp4），form=image 走图文（image_paths 多个文件）。
   *
   *  坑：抽屉内容不在顶层页面，而是在 huodong.taobao.com/wow/z/guang/publish-feeds/videoPreview
   *  这个跨域 iframe 里（frame 1870）。只扫顶层帧永远找不到「上传视频 / 添加标题 / 确认」。
   *  所以这里所有定位都走 allFrames 扫描，点击坐标 = 逐级 iframe 偏移 × 缩放 + 帧内坐标。
   */
  const url = String(payload.url
    || "https://myseller.taobao.com/home.htm/material-center/material-management?tab=recommend");
  const form = payload.form === "image" ? "image" : "video";
  const videoPath = String(payload.video_path || "");
  const imagePaths = (Array.isArray(payload.image_paths) ? payload.image_paths : [])
    .map((row) => String(row || "")).filter(Boolean);
  const uploadFiles = form === "image"
    ? (imagePaths.length ? imagePaths : (videoPath ? [videoPath] : []))
    : (videoPath ? [videoPath] : []);
  const requireExactImages = form === "image" && payload.require_exact_images === true;
  const localKeyword = String(payload.local_keyword || "").trim();
  const need = Math.max(3, Math.min(uploadFiles.length || 3, 9));
  const title = String(payload.title || "").slice(0, 20);
  const caption = String(payload.caption || "").slice(0, 1000);
  const productId = String(payload.product_id || "");
  const confirm = Boolean(payload.confirm);
  const skipLink = Boolean(payload.skip_link);
  const forceConfirm = Boolean(payload.force_confirm);
  let qualityPrefix = requireExactImages ? localKeyword : String(payload.space_keyword || localKeyword);
  const pickerImages = [];
  const inspectQuality = () => scanQualityBadges(tabId, drawerFrameId, qualityPrefix, pickerImages, uploadFiles.length);
  const fileName = uploadFiles.length ? String(uploadFiles[0]).split("\\").pop() : "";
  const menuLabels = form === "image"
    ? ["发图文", "上传图片素材"] : ["发视频", "上传视频素材"];
  const uploadHint = form === "image"
    ? ["点击上传图片", "上传图片", "点击上传", "上传"] : ["点击上传视频", "上传视频", "点击上传", "上传"];
  const steps = [];
  const calls = [];
  // 协议通道取证：把「发布/上传/图片空间」几个接口的**完整请求体**和响应都存下来，
  // 以后就能不开标签页直接打 mtop（capture_api=true 时才收集）
  const captureApi = Boolean(payload.capture_api);
  const apiTraces = [];
  const tracesById = new Map();
  // 2026-12-25：发布成功要记下 contentId（以后删搜推帖/删图都要用）。
  // 不开 capture_api（那套会改流程），只在请求里记住 requestId，提交成功后按 id 取响应体找 contentId。
  const contentIds = new Map();
  // 2026-12-26：contentId 只认「发布接口」的响应。之前从最近 40 个 mtop 响应里随便找，
  // 大多抓到的是 feeds.material.item.list 里的一个 contentId（2848864801170120）→ 284 篇素材ID 全一样。
  const publishIds = new Map();
  let tabId = 0;
  let attached = false;
  let drawerFrameId = null;
  const chooserWaiters = [];
  const record = (name, ok, detail) => {
    steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 500)});
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, steps: steps.slice(-40)}),
    }).catch(() => {});
  };

  const onEvent = (source, method, params) => {
    if (source.tabId !== tabId) return;
    if (method === "Page.fileChooserOpened") {
      for (const waiter of chooserWaiters.splice(0)) waiter(params);
      return;
    }
    // 浏览器原生对话框（「重新加载此网站？」这类 beforeunload 确认）只有 debugger 能放行，
    // 没人点就永远卡住 → 自动确认掉。
    if (method === "Page.javascriptDialogOpening") {
      const type = String(params.type || "");
      const message = String(params.message || "").replace(/\s+/g, " ").slice(0, 60);
      chrome.debugger.sendCommand({tabId}, "Page.handleJavaScriptDialog", {accept: true})
        .catch(() => {});
      record("自动放行对话框", true, `${type}「${message}」→ 已点确认（不需要人工了）`);
      return;
    }
    if (method === "Network.responseReceived" && captureApi) {
      const respUrl = String((params.response || {}).url || "");
      if (/spongebob|picturecenter|upload\.api|material/i.test(respUrl)) {
        const row = tracesById.get(params.requestId);
        if (row) row.status = (params.response || {}).status;
      }
      return;
    }
    if (method !== "Network.requestWillBeSent") return;
    const req = params.request || {};
    const reqUrl = String(req.url || "");
    if (/mmstat|alicdn|\.png|\.jpg|\.jpeg|\.webp|\.js$|\.css|\.woff/.test(reqUrl)) return;
    if (!/mtop|h5api|material|upload|publish|sucai|video/i.test(reqUrl)) return;
    let api = "";
    try { api = new URL(reqUrl).searchParams.get("api") || ""; } catch { api = ""; }
    if (calls.length < 120) {
      calls.push({api, method: req.method || "GET", url: reqUrl.slice(0, 300),
        body: String(req.postData || "").slice(0, 300)});
    }
    if (api) contentIds.set(params.requestId, api);
    if (/spongebob\.item\.material\.publish/i.test(api)) publishIds.set(params.requestId, api);
    // capture_api：整包存下来（mtop 的 sign/参数/body 全都要，才能脱离标签页重放）。
    // GET 请求没有 postData，但 data 在 URL 里，所以照样存整条 URL。
    if (captureApi && /spongebob|picturecenter|upload\.api|material/i.test(reqUrl)
      && (req.postData || /picturecenter|spongebob/i.test(reqUrl))) {
      const row = {requestId: params.requestId, method: req.method || "GET",
        url: reqUrl.slice(0, 4000), api, postData: String(req.postData || "").slice(0, 8000)};
      tracesById.set(params.requestId, row);
      apiTraces.push(row);
    }
  };

  /** 把 capture_api 攒下来的请求体 + 响应体整理成可读的回执（响应体要另外去取）。 */
  const dumpTraces = async () => {
    const out = [];
    for (const row of apiTraces.slice(0, 30)) {
      let response = "";
      try {
        const body = await chrome.debugger.sendCommand({tabId}, "Network.getResponseBody",
          {requestId: row.requestId});
        response = String((body && (body.body || "")) || "").slice(0, 1500);
      } catch (error) { /* 响应体可能已经丢了 */ }
      out.push({api: row.api, method: row.method, url: row.url, status: row.status,
        postData: row.postData, response});
    }
    return out;
  };

  // ---------- 帧工具：全帧清单 / 帧偏移 / 真实鼠标 ----------
  let frameList = [];
  /** 给任何 await 加超时：跨域 iframe 卡住时，allFrames 注入会一直挂着把整条链路拖死。 */
  const withTimeout = (promise, ms, fallback) => Promise.race([
    Promise.resolve(promise).catch(() => fallback),
    new Promise((resolve) => setTimeout(() => resolve(fallback), ms)),
  ]);
  const refreshFrames = async () => {
    const rows = await withTimeout(chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => ({href: String(location.href || ""), w: Math.round(window.innerWidth),
        h: Math.round(window.innerHeight),
        hasTitle: Boolean(document.querySelector('input[maxlength="20"]')),
        hasCaption: Boolean(document.querySelector("textarea")),
        files: document.querySelectorAll('input[type="file"]').length}),
    }), 15000, []);
    const next = (rows || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
    // 超时拿不到不要清空旧清单（旧的总比没有强）
    if (next.length) frameList = next;
    return frameList;
  };
  const frameLine = () => frameList
    .map((row) => `${row.frameId}:${String(row.href || "").slice(0, 56)}`).join(" | ").slice(0, 600);
  const markerOf = (href) => {
    try {
      const segments = new URL(String(href || "")).pathname.split("/").filter(Boolean);
      if (segments.length >= 2) return `${segments[segments.length - 2]}/${segments[segments.length - 1]}`;
      const last = segments[0] || "";
      return last.includes(".") ? "" : last;
    } catch (error) { return ""; }
  };
  /** 逐级往上找承载该帧的 iframe，累加它在顶层视口里的坐标（带显示缩放）。 */
  const frameOffset = async (frameId) => {
    let current = frameId;
    let left = 0;
    let top = 0;
    let scaleX = 1;
    let scaleY = 1;
    const chain = [];
    for (let hop = 0; hop < 4; hop += 1) {
      if (current === undefined || current === null || current === 0) break;
      const meta = frameList.find((row) => row.frameId === current);
      const marker = markerOf(meta?.href);
      if (!marker) break;
      const rows = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true}, args: [marker],
        func: (needle) => {
          const hits = [...document.querySelectorAll("iframe, frame")].map((node) => {
            const rect = node.getBoundingClientRect();
            return {src: String(node.src || "").slice(0, 200), left: Math.round(rect.left),
              top: Math.round(rect.top), width: Math.round(rect.width),
              height: Math.round(rect.height)};
          }).filter((row) => row.src.includes(needle) && row.width > 30 && row.height > 30);
          return hits[0] || null;
        },
      }).catch(() => []);
      const owners = (rows || []).filter((row) => row.result && row.frameId !== current)
        .map((row) => ({frameId: row.frameId, rect: row.result}));
      const owner = owners.find((row) => row.frameId === 0) || owners[0];
      if (!owner) break;
      chain.unshift({owner: owner.frameId, rect: owner.rect});
      left += owner.rect.left;
      top += owner.rect.top;
      if (!hop && meta?.w && owner.rect.width) {
        scaleX = owner.rect.width / meta.w;
        scaleY = meta?.h && owner.rect.height ? owner.rect.height / meta.h : scaleX;
      }
      current = owner.frameId;
      if (current === 0) break;
    }
    return {left, top, scaleX, scaleY, chain};
  };
  /** 帧偏移兜底：图片空间弹层是「抽屉帧里再嵌一层」，URL 带 query 时按路径marker 会匹配不上，
   *  这时直接按 host 在抽屉帧里找它的 iframe，把抽屉自己的偏移叠上去。 */
  const frameOffsetEx = async (frameId) => {
    if (!frameList.some((row) => row.frameId === frameId)) await refreshFrames().catch(() => {});
    const base = await frameOffset(frameId);
    if (base.chain.length || !drawerFrameId || frameId === drawerFrameId) return base;
    const meta = frameList.find((row) => row.frameId === frameId) || {};
    let host = "";
    try { host = new URL(String(meta.href || "")).host; } catch (error) { host = ""; }
    if (!host) return base;
    const inner = await chrome.scripting.executeScript({
      target: {tabId, frameIds: [drawerFrameId]}, args: [host],
      func: (needle) => {
        const row = [...document.querySelectorAll("iframe")].map((node) => {
          const rect = node.getBoundingClientRect();
          return {src: String(node.src || "").slice(0, 120), left: Math.round(rect.left),
            top: Math.round(rect.top), width: Math.round(rect.width),
            height: Math.round(rect.height)};
        }).filter((item) => item.width > 80 && item.src.includes(needle))[0];
        return row || null;
      },
    }).then((rows) => rows?.[0]?.result || null).catch(() => null);
    if (!inner) return base;
    const drawerOffset = await frameOffset(drawerFrameId);
    return {left: drawerOffset.left + inner.left, top: drawerOffset.top + inner.top,
      scaleX: drawerOffset.scaleX, scaleY: drawerOffset.scaleY,
      chain: [...(drawerOffset.chain || []), {owner: drawerFrameId, rect: inner}]};
  };
  const toTop = async (frameId, x, y) => {
    const base = await frameOffsetEx(frameId);
    return {x: Math.round(base.left + x * base.scaleX), y: Math.round(base.top + y * base.scaleY),
      base};
  };
  const moveTo = async (frameId, x, y) => {
    const point = await toTop(frameId, x, y);
    await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
      {type: "mouseMoved", x: point.x, y: point.y}).catch(() => {});
    return point;
  };
  const clickAt = async (frameId, x, y) => {
    const point = await toTop(frameId, x, y);
    const press = {x: point.x, y: point.y, button: "left", clickCount: 1};
    await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
      {type: "mouseMoved", x: point.x, y: point.y}).catch(() => {});
    await sleep(120);
    await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
      {type: "mousePressed", ...press}).catch(() => {});
    await sleep(90);
    await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
      {type: "mouseReleased", ...press}).catch(() => {});
    await sleep(250);
    return point;
  };
  const findText = async (wanted, options = {}) => {
    const {exact = false, maxLen = 24} = options;
    // 顶层先扫，再逐个帧扫：allFrames 注入遇上卡死的跨域 iframe（千牛「服务大厅」那种）会整批挂住，
    // 返回空数组 → 明明出下拉了却判成「没出」。逐帧注入带超时就不会被一颗老鼠屎拖死。
    const probeFrame = async (frameId) => {
      const rows = await withTimeout(chrome.scripting.executeScript({
        target: {tabId, frameIds: [frameId]}, args: [wanted, exact, maxLen],
        func: soutuiTextProbe,
      }), 4000, []);
      const hit = (rows || [])[0];
      return hit && hit.result ? {frameId, ...hit.result} : null;
    };
    const topHit = await probeFrame(0);
    if (topHit) return topHit;
    const ids = frameList.map((row) => row.frameId).filter((id) => id !== 0);
    for (const frameId of ids) {
      const hit = await probeFrame(frameId);
      if (hit) return hit;
    }
    return null;
  };
  const findTextIn = async (frameId, wanted, options = {}) => {
    const {exact = false, maxLen = 24} = options;
    const rows = await chrome.scripting.executeScript({
      target: {tabId, frameIds: [frameId]}, args: [wanted, exact, maxLen], func: soutuiTextProbe,
    }).catch(() => []);
    const hit = (rows || []).find((row) => row.result);
    return hit ? {frameId, ...hit.result} : null;
  };
  const findSelector = async (frameId, selector) => {
    const rows = await chrome.scripting.executeScript({
      target: {tabId, frameIds: [frameId]}, args: [selector],
      func: (sel) => {
        const node = [...document.querySelectorAll(sel)].find((item) => {
          const rect = item.getBoundingClientRect();
          return rect.width > 2 && rect.height > 2;
        });
        if (!node) return null;
        node.scrollIntoView({block: "center"});
        const rect = node.getBoundingClientRect();
        return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
          w: Math.round(rect.width), h: Math.round(rect.height)};
      },
    }).catch(() => []);
    return rows?.[0]?.result || null;
  };
  const findSelectorAny = async (selector) => {
    const rows = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true}, args: [selector],
      func: (sel) => {
        const node = [...document.querySelectorAll(sel)].find((item) => {
          const rect = item.getBoundingClientRect();
          return rect.width > 2 && rect.height > 2;
        });
        if (!node) return null;
        const rect = node.getBoundingClientRect();
        return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
          placeholder: String(node.getAttribute("placeholder") || "")};
      },
    }).catch(() => []);
    const hit = (rows || []).find((row) => row.result);
    return hit ? {frameId: hit.frameId, ...hit.result} : null;
  };
  const shortTexts = async () => {
    const rows = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => {
          const rect = node.getBoundingClientRect();
          return rect.width > 2 && rect.height > 2;
        };
        return [...new Set([...document.querySelectorAll("li, [role='menuitem'], button, a, span, div")]
          .filter(visible).map(textOf).filter((text) => text && text.length <= 10))];
      },
    }).catch(() => []);
    const all = (rows || []).flatMap((row) => row.result || []);
    return [...new Set(all)].filter((text) => /发图文|发视频|素材|批量/.test(text)).slice(0, 24);
  };
  /** 顶层页面上所有短文本元素（带类名/坐标），用来做「hover/点击后新增了什么」的差分取证。 */
  const visibleTexts = async () => {
    const rows = await chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => {
          const rect = node.getBoundingClientRect();
          const style = getComputedStyle(node);
          return rect.width > 2 && rect.height > 2 && style.display !== "none"
            && style.visibility !== "hidden" && Number(style.opacity || 1) > 0.05;
        };
        return [...document.querySelectorAll("li, [role='menuitem'], button, a, span, div, label")]
          .filter(visible)
          .map((node) => {
            const rect = node.getBoundingClientRect();
            return {text: textOf(node).slice(0, 24), tag: String(node.tagName || "").toLowerCase(),
              cls: String(node.className || "").slice(0, 60),
              x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
              w: Math.round(rect.width), h: Math.round(rect.height)};
          })
          .filter((row) => row.text && row.text.length <= 24).slice(0, 500);
      },
    }).catch(() => []);
    return rows?.[0]?.result || [];
  };
  /** 下拉里的「发视频」项（包含匹配、取面积最小的那个）。 */
  const findVideoMenu = async () => findText(menuLabels, {maxLen: 30});
  /** 「发布素材 ▾」的全部候选（全帧），带 elementFromPoint 可达性。
   *
   *  为什么不能只取第一个：`soutuiTextProbe` 按面积最小取，量到的是按钮里的文字 span（48×12），
   *  一旦页面有几份副本/被遮罩压住，坐标就打到别处（「悬停不出下拉」就是这么来的）。
   *  这里把候选全列出来，按「能点到 → 是按钮容器 → 面积大」排序，逐个试。
   */
  const publishCandidates = async () => {
    const rows = await withTimeout(chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => {
          const rect = node.getBoundingClientRect();
          const style = getComputedStyle(node);
          return rect.width > 2 && rect.height > 2 && style.display !== "none"
            && style.visibility !== "hidden" && Number(style.opacity || 1) > 0.05;
        };
        /** 被祖先 overflow:hidden/auto 裁掉后，真正露在外面的那部分（表格横向滚动时常发生）。 */
        const visibleRect = (node) => {
          const rect = node.getBoundingClientRect();
          let left = rect.left;
          let top = rect.top;
          let right = rect.right;
          let bottom = rect.bottom;
          let parent = node.parentElement;
          for (let index = 0; index < 12 && parent; index += 1) {
            const style = getComputedStyle(parent);
            if (/hidden|auto|scroll|clip/.test(`${style.overflow}${style.overflowX}${style.overflowY}`)) {
              const box = parent.getBoundingClientRect();
              left = Math.max(left, box.left);
              top = Math.max(top, box.top);
              right = Math.min(right, box.right);
              bottom = Math.min(bottom, box.bottom);
            }
            parent = parent.parentElement;
          }
          left = Math.max(left, 0);
          top = Math.max(top, 0);
          right = Math.min(right, window.innerWidth);
          bottom = Math.min(bottom, window.innerHeight);
          return {left, top, right, bottom, w: Math.max(0, right - left),
            h: Math.max(0, bottom - top)};
        };
        const out = [];
        const seen = new Set();
        for (const node of document.querySelectorAll("button, [role='button'], a, span, div")) {
          const text = textOf(node);
          if (!text || text.length > 16 || !/发布素材/.test(text)) continue;
          if (!visible(node)) continue;
          const rect = node.getBoundingClientRect();
          if (rect.bottom < -600 || rect.top > window.innerHeight + 600) continue;
          const box = visibleRect(node);
          const x = Math.round(box.left + box.w / 2);
          const y = Math.round(box.top + box.h / 2);
          const key = `${Math.round(rect.left)},${Math.round(rect.top)},${Math.round(rect.width)}`;
          if (seen.has(key)) continue;
          seen.add(key);
          // 只认「点下去真的落在它身上」：点到的如果是祖先（说明这点被裁掉了/被挡了）不算
          const hit = document.elementFromPoint(x, y);
          const reachable = Boolean(hit && (hit === node || node.contains(hit)));
          let btnCls = "";
          let host = node;
          for (let index = 0; index < 4 && host; index += 1) {
            const cls = String(host.className || "");
            if (/next-btn|btn-|Button|button/.test(cls)) { btnCls = cls.slice(0, 60); break; }
            host = host.parentElement;
          }
          out.push({x, y, w: Math.round(rect.width), h: Math.round(rect.height),
            vw: Math.round(box.w), vh: Math.round(box.h),
            clipped: box.w < rect.width - 4 || box.h < rect.height - 4,
            tag: String(node.tagName || "").toLowerCase(), btnCls, text: text.slice(0, 16),
            reachable,
            blocker: reachable ? "" : (hit
              ? `${String(hit.tagName || "").toLowerCase()}.${String(hit.className || "").slice(0, 40)}`
                + `「${textOf(hit).slice(0, 16)}」`
              : "elementFromPoint=null")});
        }
        return {rows: out.slice(0, 12), viewport: {w: window.innerWidth, h: window.innerHeight},
          scrollY: Math.round(window.scrollY), scrollX: Math.round(window.scrollX)};
      },
    }), 8000, []);
    const flat = [];
    for (const row of rows || []) {
      for (const item of ((row.result || {}).rows || [])) flat.push({frameId: row.frameId, ...item});
    }
    // 可点到的、露出面积大的优先（叶子 span 48×12 常常是量到的文字节点；被裁到只剩几像素的排最后）
    flat.sort((left, right) => (Number(right.reachable) - Number(left.reachable))
      || ((right.vw * right.vh) - (left.vw * left.vh)));
    return {candidates: flat, viewport: (rows || [])[0]?.result?.viewport || null,
      scroll: (rows || [])[0]?.result || null};
  };
  /** 兜底点法：遮罩/引导层挡住时真鼠标打不到按钮，直接对「离该点最近的发布素材节点」发指针序列。 */
  const syntheticTextClick = async (frameId, x, y) => chrome.scripting.executeScript({
    target: {tabId, frameIds: [frameId]}, args: [x, y],
    func: (px, py) => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const nodes = [...document.querySelectorAll("button, [role='button'], a, span, div")]
        .filter((node) => {
          const text = textOf(node);
          return Boolean(text) && text.length <= 16 && /发布素材/.test(text);
        })
        .map((node) => {
          const rect = node.getBoundingClientRect();
          return {node,
            d: Math.abs(rect.left + rect.width / 2 - px) + Math.abs(rect.top + rect.height / 2 - py)};
        })
        .sort((left, right) => left.d - right.d);
      const node = nodes[0]?.node;
      if (!node) return null;
      const rect = node.getBoundingClientRect();
      const cx = rect.left + rect.width / 2;
      const cy = rect.top + rect.height / 2;
      const init = {bubbles: true, cancelable: true, composed: true, view: window,
        clientX: cx, clientY: cy, button: 0, buttons: 1, pointerId: 1, pointerType: "mouse",
        isPrimary: true};
      // 悬停一遍（balloon 的 mouseenter 监听挂在按钮上）
      for (const type of ["pointerover", "mouseover", "pointerenter", "mouseenter",
        "pointermove", "mousemove"]) {
        const Ctor = type.startsWith("pointer") ? PointerEvent : MouseEvent;
        node.dispatchEvent(new Ctor(type, init));
      }
      // 再点一遍（运营实测：悬停不出、点「发布素材」会出）
      for (const type of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
        const Ctor = type.startsWith("pointer") ? PointerEvent : MouseEvent;
        node.dispatchEvent(new Ctor(type, init));
      }
      if (typeof node.click === "function") node.click();
      return {text: textOf(node).slice(0, 12), x: Math.round(cx), y: Math.round(cy),
        tag: String(node.tagName || "").toLowerCase()};
    },
  }).then((rows) => (rows || [])[0]?.result || null).catch(() => null);
  /** 抽屉帧内的可交互状态：输入框/上传区/按钮是否真的可见。 */
  const drawerProbe = async (frameId) => chrome.scripting.executeScript({
    target: {tabId, frameIds: [frameId]},
    func: () => {
      const body = document.body;
      if (!body) return {open: false, why: "无 body"};
      const text = (body.innerText || "").replace(/\s+/g, " ");
      const pick = (selector) => [...document.querySelectorAll(selector)].find((node) => {
        const rect = node.getBoundingClientRect();
        const style = getComputedStyle(node);
        return rect.width > 2 && rect.height > 2 && style.display !== "none"
          && style.visibility !== "hidden" && Number(style.opacity || 1) > 0.05;
      }) || null;
      const title = pick('input[maxlength="20"]') || pick('input[type="text"]');
      const area = pick("textarea");
      const rect = body.getBoundingClientRect();
      return {open: Boolean(title || area), w: Math.round(rect.width), h: Math.round(rect.height),
        hasUpload: /上传视频|点击上传/.test(text), sample: text.slice(0, 200),
        buttons: [...document.querySelectorAll("button")]
          .map((node) => (node.innerText || "").replace(/\s+/g, " ").trim())
          .filter(Boolean).slice(0, 12),
        files: document.querySelectorAll('input[type="file"]').length};
    },
  }).then((rows) => rows?.[0]?.result || {open: false}).catch(() => ({open: false}));
  /** 找「真的打开着」的抽屉帧（iframe 常驻，光按 URL 找会拿到隐藏的那份）。 */
  const findOpenDrawer = async () => {
    await refreshFrames();
    const candidates = frameList.filter((row) => /publish-feeds|videoPreview/i
      .test(String(row.href || "")) || (row.frameId !== 0 && row.hasTitle && row.files > 0));
    for (const row of candidates) {
      const probe = await drawerProbe(row.frameId);
      if (probe.open) return {frame: row, probe};
    }
    return null;
  };
  /** 顶层看 iframe 的真实几何（抽屉常被祖先 transform 平移出屏，这时真鼠标点不到）。 */
  const iframeGeo = async (frameId) => {
    // 弹层是新建的 iframe，帧清单可能还没刷新 → 找不到就刷新一次
    if (!frameList.some((row) => row.frameId === frameId)) await refreshFrames().catch(() => {});
    const meta = frameList.find((row) => row.frameId === frameId) || {};
    const marker = markerOf(meta?.href);
    if (!marker) return null;
    const rows = await chrome.scripting.executeScript({
      target: {tabId}, args: [marker],
      func: (needle) => {
        const node = [...document.querySelectorAll("iframe")]
          .find((item) => String(item.src || "").includes(needle));
        if (!node) return null;
        const chain = [];
        let current = node;
        for (let index = 0; index < 7 && current; index += 1) {
          const style = getComputedStyle(current);
          const rect = current.getBoundingClientRect();
          chain.push({tag: current.tagName.toLowerCase(),
            cls: String(current.className || "").slice(0, 36),
            box: [Math.round(rect.left), Math.round(rect.top), Math.round(rect.width),
              Math.round(rect.height)],
            transform: String(style.transform || "").slice(0, 36), visibility: style.visibility,
            opacity: style.opacity, display: style.display, position: style.position,
            overflow: style.overflow.slice(0, 20)});
          current = current.parentElement;
        }
        return {viewport: {w: window.innerWidth, h: window.innerHeight}, chain};
      },
    }).catch(() => []);
    return rows?.[0]?.result || null;
  };
  const onScreen = async (frameId) => {
    const geo = await iframeGeo(frameId);
    if (!geo) return {visible: false, why: "顶层没找到 iframe 元素"};
    const box = geo.chain?.[0]?.box || [0, 0, 0, 0];
    const view = geo.viewport || {w: 0, h: 0};
    const transformed = (geo.chain || []).some((row) => row.transform && row.transform !== "none");
    const hidden = (geo.chain || []).some((row) => row.visibility === "hidden"
      || row.display === "none" || Number(row.opacity) < 0.2);
    const inside = box[0] >= -2 && box[1] >= -2 && box[0] + box[2] <= view.w + 2
      && box[1] + 40 < view.h;
    const why = transformed ? "祖上有 transform（抽屉被平移出屏）"
      : (hidden ? "被 visibility/opacity 隐藏" : (inside ? "" : "在视口外"));
    return {visible: inside && !transformed && !hidden, inside, transformed, hidden, box, view, why,
      chain: (geo.chain || []).map((row) => `${row.tag}.${row.cls}@${row.box.join(",")}`
        + `${row.transform !== "none" ? ` transform=${row.transform}` : ""}`).join(" < ")};
  };
  /** 在帧内用 elementFromPoint 找元素，发完整指针序列 + click（iframe 不可见时唯一可行点法）。 */
  const syntheticClickAt = async (frameId, x, y) => chrome.scripting.executeScript({
    target: {tabId, frameIds: [frameId]}, args: [x, y],
    func: (px, py) => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const point = document.elementFromPoint(px, py);
      if (!point) return null;
      let host = point;
      for (let index = 0; index < 5 && host; index += 1) {
        if (["BUTTON", "A", "LI", "LABEL"].includes(host.tagName)) break;
        host = host.parentElement;
      }
      const node = host || point;
      const init = {bubbles: true, cancelable: true, composed: true, view: window,
        clientX: px, clientY: py, button: 0, buttons: 1, pointerId: 1, pointerType: "mouse",
        isPrimary: true};
      for (const type of ["pointerover", "mouseover", "pointerenter", "mouseenter", "pointermove",
        "mousemove", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
        const Ctor = type.startsWith("pointer") ? PointerEvent : MouseEvent;
        node.dispatchEvent(new Ctor(type, init));
      }
      if (typeof node.click === "function") node.click();
      return {tag: node.tagName.toLowerCase(), text: textOf(node).slice(0, 16),
        hit: `${point.tagName.toLowerCase()}|${textOf(point).slice(0, 10)}`};
    },
  }).then((rows) => rows?.[0]?.result || null).catch(() => null);
  /** 点一个目标：可见就真鼠标，不可见（或被 transform 平移）就合成点击。 */
  const press = async (frameId, point, label) => {
    const geo = await onScreen(frameId).catch(() => ({visible: false, why: "判定失败"}));
    const route = [];
    let usedMouse = false;
    let visible = geo.visible;
    if (!visible && drawerFrameId && frameId !== drawerFrameId) {
      // 弹层（图片空间）嵌在抽屉帧里，顶层扫不到它的 iframe：只要抽屉在视口内就用真鼠标
      const drawerGeo = await onScreen(drawerFrameId).catch(() => ({visible: false}));
      if (drawerGeo.visible) {
        visible = true;
        route.push("抽屉在视口内，弹层按抽屉偏移点");
      }
    }
    if (visible) {
      const top = await clickAt(frameId, point.x, point.y);
      route.push(`真鼠标(${top.x},${top.y})`);
      usedMouse = true;
    } else {
      route.push(`跳过真鼠标（${geo.why}）`);
    }
    if (!usedMouse) {
      const hit = await syntheticClickAt(frameId, point.x, point.y);
      route.push(hit ? `合成点击「${hit.text || hit.hit}」` : "合成点击没命中");
    }
    record(label, true, route.join(" → "));
    return {usedMouse, route, geo};
  };
  /** 抓所有帧里的弹层结构（关联商品弹窗用）。 */
  const scanDialog = async () => {
    const rows = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => {
          const rect = node.getBoundingClientRect();
          const style = getComputedStyle(node);
          return rect.width > 2 && rect.height > 2 && style.display !== "none"
            && style.visibility !== "hidden";
        };
        const inputs = [...document.querySelectorAll("input, textarea")].filter(visible)
          .map((node) => {
            const rect = node.getBoundingClientRect();
            return {type: String(node.getAttribute("type") || node.tagName.toLowerCase()),
              placeholder: String(node.getAttribute("placeholder") || ""),
              value: String(node.value || "").slice(0, 24),
              x: Math.round(rect.left + rect.width / 2),
              y: Math.round(rect.top + rect.height / 2)};
          }).slice(0, 16);
        const buttons = [...new Set([...document.querySelectorAll("button, [role='button'], a, span")]
          .filter(visible).map(textOf).filter((text) => text && text.length <= 10))].slice(0, 40);
        return {text: textOf(document.body).slice(-300), inputs, buttons};
      },
    }).catch(() => []);
    return (rows || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}))
      .filter((row) => (row.inputs || []).length || /商品|选择/.test(String(row.text || "")));
  };
  /** 抽屉帧：优先按 videoPreview 域名特征找，其次按「有标题输入框 + 有 file input」找。 */
  const findDrawerFrame = async () => {
    await refreshFrames();
    const byUrl = frameList.find((row) => /publish-feeds|videoPreview/i.test(String(row.href || "")));
    if (byUrl) return byUrl;
    const byField = frameList.find((row) => row.frameId !== 0 && row.hasTitle && row.files > 0);
    if (byField) return byField;
    return frameList.find((row) => row.frameId !== 0 && row.hasTitle) || null;
  };
  /** 平台「选择图片」弹层（图片空间）：按钮、缩略图、搜索框都带 elementFromPoint 验证过的坐标。 */
  const pickerInfo = async () => {
    const rows = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => {
          const rect = node.getBoundingClientRect();
          const style = getComputedStyle(node);
          return rect.width > 2 && rect.height > 2 && style.display !== "none"
            && style.visibility !== "hidden";
        };
        const point = (node) => {
          const rect = node.getBoundingClientRect();
          const probes = [
            [rect.left + rect.width / 2, rect.top + rect.height / 2],
            [rect.left + rect.width * 0.3, rect.top + rect.height / 2],
            [rect.left + rect.width * 0.7, rect.top + rect.height / 2],
          ];
          for (const [x, y] of probes) {
            const hit = document.elementFromPoint(x, y);
            if (hit && (hit === node || node.contains(hit))) {
              return {x: Math.round(x), y: Math.round(y), w: Math.round(rect.width),
                h: Math.round(rect.height)};
            }
          }
          return null;
        };
        const boxes = [...document.querySelectorAll("div, section")]
          .filter(visible)
          // 图片空间弹层有两种形态：①「选择图片」列表；②本地上传的「上传结果」面板（只有它才有「完成」）
          .filter((node) => /选择图片|图片空间|上传结果|上传至|文件上传成功/.test(textOf(node))
            && /本地上传|确定|完成|图片要求|全部图片|上传文件/.test(textOf(node)))
          .map((node) => ({node, rect: node.getBoundingClientRect()}))
          .sort((left, right) => right.rect.width * right.rect.height
            - left.rect.width * left.rect.height);
        const box = boxes[0] && boxes[0].node;
        if (!box) return null;
        const actions = [];
        const seen = new Set();
        for (const node of box.querySelectorAll("button, [role='button'], div, span, a")) {
          if (!visible(node)) continue;
          const text = textOf(node);
          if (!text || text.length > 12) continue;
          if (!/^(本地上传|确定.*|完成|取消|搜索)$/.test(text)) continue;
          const pos = point(node);
          if (!pos) continue;
          const key = `${text}@${pos.x},${pos.y}`;
          if (seen.has(key)) continue;
          seen.add(key);
          actions.push({text, ...pos});
        }
        const thumbs = [];
        const addThumb = (node, kind) => {
          const rect = node.getBoundingClientRect();
          if (rect.width < 40 || rect.height < 40) return;
          const pos = point(node);
          if (!pos) return;
          if (thumbs.some((row) => Math.abs(row.x - pos.x) < 8 && Math.abs(row.y - pos.y) < 8)) return;
          // 文件名可能在图片旁边。保留最小卡片内的文件名，不把相邻图片的名字算进来。
          const src = node.currentSrc || node.src || getComputedStyle(node).backgroundImage.match(/url\(["']?([^"')]+)/)?.[1] || "";
          const names = [node.alt, node.title];
          let card = node;
          for (let depth = 0; card && depth < 5; depth++, card = card.parentElement) {
            if (card.getBoundingClientRect().width > rect.width * 1.8) break;
            names.push(card.title, textOf(card).slice(0, 120));
            for (const child of card.querySelectorAll("[title]")) names.push(child.title);
          }
          thumbs.push({...pos, kind, alt: String(node.alt || "").slice(0, 20),
            src, name: names.filter(Boolean).join(" ").slice(0, 400)});
        };
        // 图片空间里的图为两种渲染：<img> 或 div + background-image，两种都要认
        for (const node of box.querySelectorAll("img")) addThumb(node, "img");
        for (const node of box.querySelectorAll("div, a, span")) {
          const style = getComputedStyle(node);
          if (!/url\(/.test(String(style.backgroundImage || ""))) continue;
          addThumb(node, "bg");
        }
        const search = [...box.querySelectorAll("input")]
          .filter(visible)
          .find((node) => /搜索图片|图片名称|图片文件|文件名/.test(String(node.getAttribute("placeholder") || "")))
          || null;
        const text = textOf(box);
        // 取证用：弹层里的候选（含未通过 elementFromPoint 的），排查「按钮/缩略图找不到」
        const dump = [...box.querySelectorAll("button, [role='button'], a, span, div, img")]
          .filter(visible)
          .map((node) => {
            const rect = node.getBoundingClientRect();
            if (rect.width < 12 || rect.height < 12) return null;
            const style = getComputedStyle(node);
            return {tag: String(node.tagName || "").toLowerCase(),
              cls: String(node.className || "").slice(0, 34),
              text: textOf(node).slice(0, 16), w: Math.round(rect.width), h: Math.round(rect.height),
              bg: /url\(/.test(String(style.backgroundImage || "")) ? 1 : 0};
          })
          .filter(Boolean)
          .slice(0, 40);
        const bgCount = [...box.querySelectorAll("div, a, span")].filter(visible)
          .filter((node) => /url\(/.test(String(getComputedStyle(node).backgroundImage || ""))).length;
        const inner = [...document.querySelectorAll("iframe")].map((node) => ({
          src: String(node.src || "").slice(0, 90),
          w: Math.round(node.getBoundingClientRect().width)}));
        return {text: text.slice(0, 220), actions: actions.slice(0, 16),
          thumbs: thumbs.slice(0, 24), searchSpot: search ? point(search) : null, dump, bgCount,
          innerIframes: inner,
          selected: (text.match(/确定\s*[（(](\d+)[）)]/) || [])[1] || ""};
      },
    }).catch(() => []);
    // 弹层被拆在多个帧里（tips 一个帧、图片空间 app 另一个帧），取「控件最全」的那个
    const scored = (rows || []).filter((row) => row.result)
      .map((row) => ({frameId: row.frameId, ...row.result,
        score: ((row.result.actions || []).length * 10) + (row.result.thumbs || []).length
          + Math.min(8, row.result.bgCount || 0)}))
      .sort((left, right) => right.score - left.score);
    const hit = scored[0];
    if (!hit) return {open: false};
    // 有搜索框也算「开了」：搜索这一招不依赖缩略图先出来
    const usable = (hit.actions || []).length > 0 || (hit.thumbs || []).length > 0
      || Boolean(hit.searchSpot);
    return {open: usable, frameId: hit.frameId, frames: scored.length,
      skeleton: !usable, perFrame: scored.map((row) => ({frameId: row.frameId,
        actions: (row.actions || []).length, thumbs: (row.thumbs || []).length,
        bg: row.bgCount || 0})), ...hit};
  };
  const drawerState = async () => chrome.scripting.executeScript({
    target: {tabId, frameIds: [drawerFrameId]},
    func: () => {
      const text = (document.body.innerText || "").replace(/\s+/g, " ");
      const video = document.querySelector("video");
      return {sample: text.slice(0, 240),
        uploading: /上传中|转码中|处理中|等待视频上传|视频上传中/.test(text),
        hasCover: /视频封面|更换封面/.test(text),
        duration: video ? Math.round(Number(video.duration) || 0) : 0,
        hasVideo: Boolean(video && (video.currentSrc || video.src)),
        fileName: (text.match(/[\w\u4e00-\u9fa5().-]+\.(mp4|mov|jpg|jpeg|png|webp)/i) || [""])[0]};
    },
  }).then((rows) => rows?.[0]?.result || {}).catch(() => ({}));
  /** 兜底：直接给抽屉里的 file input 塞文件（DOM 树 pierce 能穿同进程 iframe）。 */
  const setFileViaDom = async (file) => {
    const files = Array.isArray(file) ? file : [file];
    const doc = await chrome.debugger.sendCommand({tabId}, "DOM.getDocument",
      {depth: -1, pierce: true}).catch(() => null);
    const stack = doc?.root ? [doc.root] : [];
    let found = null;
    while (stack.length) {
      const node = stack.pop();
      const attrs = node.attributes || [];
      const map = {};
      for (let index = 0; index + 1 < attrs.length; index += 2) {
        map[String(attrs[index]).toLowerCase()] = attrs[index + 1];
      }
      if (String(node.nodeName || "").toUpperCase() === "INPUT" && map.type === "file") {
        found = node;
        break;
      }
      for (const child of node.children || []) stack.push(child);
      if (node.contentDocument) stack.push(node.contentDocument);
    }
    if (!found?.backendNodeId) return false;
    await chrome.debugger.sendCommand({tabId}, "DOM.setFileInputFiles",
      {files, backendNodeId: found.backendNodeId}).catch(() => {});
    return true;
  };
  /** 点一下输入框，清空，再用真实输入法打字；回读不到就走原生 setter 兜底。 */
  const fillField = async (frameId, selector, value, label) => {
    if (!value) return false;
    const spot = await findSelector(frameId, selector);
    if (!spot) {
      record(label, false, `没找到 ${selector}`);
      return false;
    }
    await press(frameId, spot, `聚焦 ${selector}`);
    await sleep(400);
    // 先原生清空一次：Ctrl+A 在富文本/自动补全框里经常选不中，直接输入就会变成两段重复
    const cleared = await chrome.scripting.executeScript({
      target: {tabId, frameIds: [frameId]}, args: [selector],
      func: (sel) => {
        const node = document.querySelector(sel);
        if (!node) return null;
        const proto = node.tagName.toLowerCase() === "textarea"
          ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
        if (setter) setter.call(node, ""); else node.value = "";
        node.dispatchEvent(new Event("input", {bubbles: true}));
        node.focus();
        return String(node.value || "").length;
      },
    }).then((rows) => rows?.[0]?.result ?? null).catch(() => null);
    await sleep(300);
    for (const type of ["rawKeyDown", "keyUp"]) {
      await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
        {type, key: "a", code: "KeyA", windowsVirtualKeyCode: 65, modifiers: 2}).catch(() => {});
    }
    await sleep(150);
    for (const type of ["rawKeyDown", "keyUp"]) {
      await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
        {type, key: "Backspace", code: "Backspace", windowsVirtualKeyCode: 8}).catch(() => {});
    }
    await sleep(200);
    await chrome.debugger.sendCommand({tabId}, "Input.insertText", {text: String(value)})
      .catch(() => {});
    await sleep(600);
    let readback = await chrome.scripting.executeScript({
      target: {tabId, frameIds: [frameId]}, args: [selector],
      func: (sel) => {
        const node = document.querySelector(sel);
        return node ? String(node.value || "").slice(0, 400) : "";
      },
    }).then((rows) => rows?.[0]?.result || "").catch(() => "");
    let ok = Boolean(readback) && readback.includes(String(value).slice(0, 5))
      && readback.length <= String(value).length + 20;
    if (!ok) {
      const forced = await chrome.scripting.executeScript({
        target: {tabId, frameIds: [frameId]}, args: [selector, String(value)],
        func: (sel, text) => {
          const node = document.querySelector(sel);
          if (!node) return false;
          const proto = node.tagName.toLowerCase() === "textarea"
            ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
          const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
          node.focus();
          if (setter) setter.call(node, text); else node.value = text;
          node.dispatchEvent(new Event("input", {bubbles: true}));
          node.dispatchEvent(new Event("change", {bubbles: true}));
          return true;
        },
      }).then((rows) => Boolean(rows?.[0]?.result)).catch(() => false);
      if (forced) {
        readback = await chrome.scripting.executeScript({
          target: {tabId, frameIds: [frameId]}, args: [selector],
          func: (sel) => {
            const node = document.querySelector(sel);
            return node ? String(node.value || "").slice(0, 80) : "";
          },
        }).then((rows) => rows?.[0]?.result || "").catch(() => "");
        ok = Boolean(readback);
      }
    }
    record(label, ok, ok ? `回读「${String(readback).slice(0, 24)}」`
      : `回读为空/不匹配：${String(readback).slice(0, 40)}`);
    return ok;
  };
  /** 关联商品的弹层：只认「看得见的那个」（同一弹层会被挂多份，隐藏那份坐标是错的）。
   *  判据：标题「选择商品」能被 elementFromPoint 点到，再从它往上找 overlay 容器。 */
  const probeLinkDialog = async (frameId) => chrome.scripting.executeScript({
    target: {tabId, frameIds: [frameId]},
    func: () => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const visible = (node) => {
        const rect = node.getBoundingClientRect();
        const style = getComputedStyle(node);
        return rect.width > 1 && rect.height > 1 && style.display !== "none"
          && style.visibility !== "hidden" && Number(style.opacity || 1) > 0.05;
      };
      const boxOf = (node) => {
        const rect = node.getBoundingClientRect();
        return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
          left: Math.round(rect.left), top: Math.round(rect.top),
          w: Math.round(rect.width), h: Math.round(rect.height)};
      };
      const onTopAt = (left, top, width, height) => {
        const el = document.elementFromPoint(left + width / 2, top + height / 2);
        return Boolean(el);
      };
      const onTop = (node) => {
        const rect = node.getBoundingClientRect();
        const el = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
        return Boolean(el && (el === node || node.contains(el) || el.contains(node)));
      };
      const headings = [...document.querySelectorAll("div, span, h1, h2, h3, h4, p")]
        .filter(visible)
        .filter((node) => /^选择商品$/.test(textOf(node)))
        .filter(onTop);
      let dialog = null;
      if (headings.length) {
        let current = headings[headings.length - 1];
        for (let index = 0; index < 12 && current && current !== document.body; index += 1) {
          if (/dialog|modal|popup|overlay/i.test(String(current.className || ""))) dialog = current;
          current = current.parentElement;
        }
      }
      const fieldOf = (scope) => [...scope.querySelectorAll("input")].filter(visible)
        .find((node) => /商品关键词|商品ID/.test(String(node.getAttribute("placeholder") || ""))) || null;
      let search = dialog ? fieldOf(dialog) : null;
      if (!search) search = fieldOf(document);
      if (!dialog && search) {
        let current = search;
        for (let index = 0; index < 12 && current && current !== document.body; index += 1) {
          if (/dialog|modal|popup|overlay/i.test(String(current.className || ""))) dialog = current;
          current = current.parentElement;
        }
      }
      if (!dialog && !search) return {found: false};
      const holder = dialog || document.body;
      const cardOf = (node) => {
        let card = node;
        for (let index = 0; index < 7 && card; index += 1) {
          const rect = card.getBoundingClientRect();
          if (rect.width >= 120 && rect.height >= 60) return card;
          card = card.parentElement;
        }
        return null;
      };
      const boxes = [...holder.querySelectorAll('input[type="checkbox"]')].map((node) => {
        const card = cardOf(node);
        const spot = boxOf(node);
        const pickSpots = [{x: spot.x, y: spot.y, w: 16, h: 16, how: "勾选框坐标"}];
        const img = card ? card.querySelector("img") : null;
        if (img) {
          const rect = img.getBoundingClientRect();
          pickSpots.push({x: Math.round(rect.right - 9), y: Math.round(rect.top + 9), w: 18, h: 18,
            how: "缩略图右上角"});
        }
        if (card) {
          // 单选型弹层点卡片本身也算选中（勾选框被挡住时靠这一下）
          const rect = card.getBoundingClientRect();
          pickSpots.push({x: Math.round(rect.left + rect.width / 2),
            y: Math.round(rect.top + rect.height / 2), w: 20, h: 20, how: "商品卡片中间"});
        }
        return {checked: Boolean(node.checked), text: textOf(card || node).slice(0, 70),
          x: spot.x, y: spot.y, onTop: onTop(node), pickSpots,
          card: card ? {...boxOf(card), text: textOf(card).slice(0, 70)} : null};
      }).slice(0, 12);
      const buttons = [...holder.querySelectorAll("button, [role='button']")]
        .filter(visible)
        .map((node) => ({text: textOf(node).slice(0, 12), tag: String(node.tagName || "").toLowerCase(),
          disabled: Boolean(node.disabled) || /disabled/i.test(String(node.className || "")),
          onTop: onTop(node), ...boxOf(node)}))
        .filter((row) => row.text).slice(0, 16);
      const countText = textOf(holder).match(/已选商品\s*(\d+)/);
      return {found: true, hasSearch: Boolean(search),
        dialogCls: dialog ? String(dialog.className).slice(0, 50) : "(没找到弹层容器)",
        search: search ? boxOf(search) : null, text: textOf(holder).slice(-320), boxes, buttons,
        checkedCount: boxes.filter((row) => row.checked).length,
        selectedCount: countText ? Number(countText[1]) : (/已选商品/.test(textOf(holder)) ? 0 : -1)};
    },
  }).then((rows) => rows?.[0]?.result || {found: false}).catch(() => ({found: false}));
  /** 勾一个商品卡片：先点 checkbox，没勾上再点整张卡片；返回勾选状态。 */
  const pickProductCard = async (frameId) => chrome.scripting.executeScript({
    target: {tabId, frameIds: [frameId]},
    func: () => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const cardOf = (node) => {
        let card = node;
        for (let index = 0; index < 7 && card; index += 1) {
          const rect = card.getBoundingClientRect();
          if (rect.width >= 120 && rect.height >= 60) return card;
          card = card.parentElement;
        }
        return null;
      };
      const boxes = [...document.querySelectorAll('input[type="checkbox"]')];
      const rows = boxes.map((node) => ({node, card: cardOf(node)})).filter((row) => row.card);
      const first = rows[0];
      if (!first) return {ok: false, why: `没有可用商品卡片（checkbox ${boxes.length} 个）`};
      const before = Boolean(first.node.checked);
      // 已经勾上的不要再点，否则会取消勾选
      if (before) {
        return {before, after: true, text: textOf(first.card).slice(0, 70), cards: rows.length,
          checked: rows.filter((row) => row.node.checked).length};
      }
      first.node.click();
      let after = Boolean(first.node.checked);
      if (!after) {
        const label = first.node.closest("label");
        if (label) { label.click(); after = Boolean(first.node.checked); }
      }
      if (!after && first.card) {
        for (const type of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
          const Ctor = type.startsWith("pointer") ? PointerEvent : MouseEvent;
          first.card.dispatchEvent(new Ctor(type, {bubbles: true, cancelable: true, view: window,
            button: 0, buttons: 1, pointerId: 1, pointerType: "mouse", isPrimary: true}));
        }
        after = Boolean(first.node.checked);
      }
      return {before, after: Boolean(after), text: textOf(first.card).slice(0, 70),
        cards: rows.length, checked: rows.filter((row) => row.node.checked).length};
    },
  }).then((rows) => rows?.[0]?.result || {}).catch(() => ({}));

  /** 商品弹层里的勾选框「真能点到」的那些点。
   *
   *  平台会把「选择商品」弹层挂多份（历史残留 + 当前），残留那份的坐标和当前那份差 100 多像素，
   *  按残留那份量出来的坐标点下去只会点空（现象：点了 N 次勾选状态还是 false）。
   *  所以这里只返回 elementFromPoint 真的落在 checkbox 上的那些点。
   */
  const checkboxHits = async (frameId) => withTimeout(chrome.scripting.executeScript({
    target: {tabId, frameIds: [frameId]},
    func: () => {
      const out = [];
      for (const node of document.querySelectorAll('input[type="checkbox"]')) {
        const rect = node.getBoundingClientRect();
        if (rect.width < 2 || rect.height < 2) continue;
        const x = rect.left + rect.width / 2;
        const y = rect.top + rect.height / 2;
        const hit = document.elementFromPoint(x, y);
        if (!hit) continue;
        const ok = hit === node || node.contains(hit) || hit.contains(node);
        if (!ok) continue;
        out.push({x: Math.round(x), y: Math.round(y), w: Math.round(rect.width),
          h: Math.round(rect.height), checked: Boolean(node.checked)});
      }
      return out.slice(0, 10);
    },
  }).then((rows) => (rows || [])[0]?.result || []), 5000, []);

  /** 商品弹层底部的确认按钮候选（绑定/确定/确认/完成），带禁用状态与坐标。 */  const dialogConfirmInfo = async (frameId) => chrome.scripting.executeScript({
    target: {tabId, frameIds: [frameId]},
    func: () => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const visible = (node) => {
        const rect = node.getBoundingClientRect();
        const style = getComputedStyle(node);
        return rect.width > 1 && rect.height > 1 && style.display !== "none"
          && style.visibility !== "hidden" && Number(style.opacity || 1) > 0.05;
      };
      const spot = (node) => {
        const rect = node.getBoundingClientRect();
        return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
          w: Math.round(rect.width), h: Math.round(rect.height)};
      };
      const search = [...document.querySelectorAll("input")]
        .find((node) => /商品关键词|商品ID/.test(String(node.getAttribute("placeholder") || "")));
      const searchSpot = search ? spot(search) : null;
      const all = [...document.querySelectorAll("button, [role='button'], a, span")]
        .filter(visible).map((node) => ({node, text: textOf(node)})).filter((row) => row.text);
      const hits = all.filter((row) => /^(绑定|确定|确认|完成)$/.test(row.text))
        .map((row) => ({text: row.text, tag: String(row.node.tagName || "").toLowerCase(),
          disabled: Boolean(row.node.disabled) || /disabled/i.test(String(row.node.className || "")),
          onTop: (() => {
            const rect = row.node.getBoundingClientRect();
            const el = document.elementFromPoint(rect.left + rect.width / 2,
              rect.top + rect.height / 2);
            return Boolean(el && (el === row.node || row.node.contains(el) || el.contains(row.node)));
          })(),
          ...spot(row.node)}))
        .filter((row) => !searchSpot || row.y > searchSpot.y + 30);
      return {search: searchSpot, candidates: hits,
        texts: [...new Set(all.filter((row) => row.text.length <= 8).map((row) => row.text))].slice(0, 30)};
    },
  }).then((rows) => rows?.[0]?.result || {candidates: [], texts: []}).catch(() => ({candidates: [], texts: []}));

  /** 关联商品那一块里能点的东西（缩略图/添加位都可能是开关，文案不固定）。 */
  const linkAreaCandidates = async (frameId) => chrome.scripting.executeScript({
    target: {tabId, frameIds: [frameId]},
    func: () => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const visible = (node) => {
        const rect = node.getBoundingClientRect();
        const style = getComputedStyle(node);
        return rect.width > 1 && rect.height > 1 && style.display !== "none"
          && style.visibility !== "hidden" && Number(style.opacity || 1) > 0.05;
      };
      const label = [...document.querySelectorAll("div, span, label, h3, h4")]
        .filter(visible)
        .filter((node) => /^关联商品/.test(textOf(node)))
        .sort((left, right) => {
          const a = left.getBoundingClientRect();
          const b = right.getBoundingClientRect();
          return a.width * a.height - b.width * b.height;
        })[0];
      if (!label) return {found: false};
      let holder = label;
      for (let index = 0; index < 6 && holder; index += 1) {
        const rect = holder.getBoundingClientRect();
        if (rect.width >= 200 && rect.height >= 120) break;
        holder = holder.parentElement;
      }
      if (!holder) return {found: false};
      const rows = [...holder.querySelectorAll("img, div, span, button, a, svg")]
        .filter(visible)
        .map((node) => {
          const rect = node.getBoundingClientRect();
          return {tag: String(node.tagName || "").toLowerCase(),
            cls: String(node.className || "").slice(0, 40), text: textOf(node).slice(0, 16),
            w: Math.round(rect.width), h: Math.round(rect.height),
            x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
        })
        .filter((row) => row.w >= 24 && row.h >= 24 && row.w <= 420 && row.h <= 420)
        .filter((row) => !/请关联/.test(row.text))
        .slice(0, 8);
      return {found: true, text: textOf(holder).slice(0, 180), rows};
    },
  }).then((rows) => rows?.[0]?.result || {found: false, rows: []})
    .catch(() => ({found: false, rows: []}));

  /** 关联商品区到底关联上了没：有商品缩略图 + 商品标题就算关联上了
   *  （平台文案「请关联1个商品」会一直挂着，光看字会误判成没关联）。 */
  const linkChipState = async (frameId) => chrome.scripting.executeScript({
    target: {tabId, frameIds: [frameId]},
    func: () => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const visible = (node) => {
        const rect = node.getBoundingClientRect();
        return rect.width > 1 && rect.height > 1;
      };
      const label = [...document.querySelectorAll("div, span, label, h3, h4")]
        .filter(visible)
        .filter((node) => /^关联商品/.test(textOf(node)))
        .sort((left, right) => {
          const a = left.getBoundingClientRect();
          const b = right.getBoundingClientRect();
          return a.width * a.height - b.width * b.height;
        })[0];
      if (!label) return {found: false, chip: false, text: ""};
      let holder = label;
      for (let index = 0; index < 6 && holder; index += 1) {
        const rect = holder.getBoundingClientRect();
        if (rect.width >= 200 && rect.height >= 120) break;
        holder = holder.parentElement;
      }
      if (!holder) return {found: false, chip: false, text: ""};
      const text = textOf(holder);
      const thumb = [...holder.querySelectorAll("img")].some((node) => {
        const rect = node.getBoundingClientRect();
        return rect.width >= 40 && rect.height >= 40;
      });
      const title = /(百家好|Basic ?House|￥|元|主推|优选)/.test(text);
      return {found: true, need: /请关联1个商品/.test(text), thumb, title,
        chip: thumb && title, text: text.slice(0, 200)};
    },
  }).then((rows) => rows?.[0]?.result || {found: false, chip: false}).catch(() => ({found: false, chip: false}));

  try {
    if (requireExactImages && (!localKeyword || imagePaths.length !== need
      || !imagePaths.every((file, index) => {
        const name = file.split(/[\\/]/).pop();
        return /\.(?:jpe?g|png|webp)$/i.test(name)
          && name.replace(/\.[^.]+$/, "") === localKeyword + "-" + (index + 1);
      }))) {
      throw new Error("合并篇须提供 3–9 张带本次上传编号的图片");
    }
    const tab = await ensureSoutuiTab(url);
    tabId = tab.id;
    if (tab.status && tab.status !== "complete") await waitForTab(tabId, 60000).catch(() => {});
    await chrome.windows.update(tab.windowId, {focused: true}).catch(() => {});
    await chrome.tabs.update(tabId, {active: true}).catch(() => {});
    await sleep(2500);

    /** 页面必须是「可见」状态：标签页被切到后台、窗口最小化或被别的窗口挡住时，
     *  Chrome 把 document.visibilityState 标成 hidden —— next-balloon 这类靠
     *  requestAnimationFrame 定位的浮层就不渲染，表现就是「悬停/点击发布素材都不出下拉」。
     *  这里把窗口还原 + 置前 + 激活标签页，并回读 visibilityState。 */
    const visibilityNow = async () => withTimeout(chrome.scripting.executeScript({
      target: {tabId},
      func: () => ({state: document.visibilityState, focus: document.hasFocus()}),
    }).then((rows) => (rows || [])[0]?.result || null), 4000, null);
    /**
     * 2026-12-15：等素材中心真的渲染出来（「素材管理列表」或「发布素材」按钮出现），最多 maxMs。
     * 以前刷新后固定 sleep(4000) 就去找：网速慢时列表还在加载，就被当成「没有」→ 再刷新一次 →
     * 这篇失败 → 下一篇又刷新，22:07 那批 8 篇 3 分钟全挂、标签页刷了十几次就是这么来的。
     * 返回实际等了多少毫秒（没等到返回 -1）。
     */
    const waitMaterialReady = async (maxMs = 30000) => {
      const started = Date.now();
      await sleep(1500);
      while (Date.now() - started < maxMs) {
        const ready = await chrome.scripting.executeScript({
          target: {tabId},
          func: () => {
            const text = (document.body && document.body.innerText) || "";
            if (/素材管理列表/.test(text)) return true;
            return Boolean(document.querySelector('[class*="publishButton"]'))
              || /发布素材/.test(text);
          },
        }).then((rows) => Boolean(rows?.[0]?.result)).catch(() => false);
        if (ready) return Date.now() - started;
        await sleep(1500);
      }
      return -1;
    };
    const ensureVisible = async (label) => {
      for (let attempt = 0; attempt < 3; attempt += 1) {
        const now = await visibilityNow();
        if (now && now.state === "visible") {
          // 窗口别太小：视口一窄，抽屉和「选择图片」弹层里的按钮会被裁掉/量不到
          const win = await chrome.windows.get(tab.windowId).catch(() => null);
          if (win && win.state === "normal" && (win.width || 0) < 1200) {
            await chrome.windows.update(tab.windowId, {state: "maximized", focused: true})
              .catch(() => {});
            await sleep(1200);
          }
          if (label) {
            const sized = await chrome.windows.get(tab.windowId).catch(() => null);
            record(label, true, `visibilityState=visible 聚焦=${now.focus}`
              + `｜窗口 ${sized?.state || "?"} ${sized?.width || "?"}×${sized?.height || "?"}`);
          }
          return true;
        }
        // hidden：窗口最小化（或被别的窗口整块挡住）→ 还原 + 最大化 + 激活标签页
        const win = await chrome.windows.get(tab.windowId).catch(() => null);
        const target = win && win.state === "minimized" ? "normal" : "maximized";
        await chrome.windows.update(tab.windowId, {focused: true, state: target}).catch(() => {});
        await chrome.tabs.update(tabId, {active: true}).catch(() => {});
        if (attached) {
          await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
          await chrome.debugger.sendCommand({tabId}, "Emulation.setFocusEmulationEnabled",
            {enabled: true}).catch(() => {});
        }
        await sleep(1500);
      }
      const last = await visibilityNow();
      if (label) {
        record(label, false, `页面不可见（visibilityState=${last?.state || "?"}）：窗口被最小化/被别的`
          + "窗口挡住时，下拉浮层不会渲染（这次大概率还是会失败，请把 Chrome 窗口露出来）");
      }
      return false;
    };
    chrome.debugger.onEvent.addListener(onEvent);
    try {
      await chrome.debugger.attach({tabId}, "1.3");
      attached = true;
      await chrome.debugger.sendCommand({tabId}, "Page.enable").catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "DOM.enable").catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Network.enable").catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Page.setInterceptFileChooserDialog",
        {enabled: true}).catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
      record("调试通道", true, `attach + 拦文件框 + 抓包｜${String(tab.url || "").slice(0, 70)}`);
    } catch (error) {
      record("调试通道", false, String(error.message || error).slice(0, 160));
      throw new Error("调试通道没接上，后面点不了");
    }

    // 想从干净的页面开始（抽屉/弹层都清掉）就带上 reload_first。
    // ⚠️ 必须在 attach 之后刷新：抽屉里有未保存内容时页面会 register beforeunload，
    //    Chrome 会弹「重新加载此网站？」——那个对话框只有 debugger（onEvent 里 auto-accept）
    //    才能放行，attach 之前刷新就是「弹个框等人点」，整条链路就卡在那儿了。
    if (payload.reload_first || requireExactImages) {
      const stripped = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        func: () => {
          try {
            window.onbeforeunload = null;
            if (window.__dshNoUnload) return true;
            window.__dshNoUnload = true;
            window.addEventListener("beforeunload", (event) => {
              // 只是别让页面弹确认框：真正的导航照常进行
              try {
                event.stopImmediatePropagation();
              } catch (error) { /* 忽略 */ }
            }, true);
          } catch (error) { /* 忽略 */ }
          return true;
        },
      }).then((rows) => (rows || []).length).catch(() => 0);
      await chrome.tabs.reload(tabId).catch(() => {});
      await waitForTab(tabId, 60000).catch(() => {});
      const readyIn = await waitMaterialReady(30000);
      record("刷新页面", true, `已重新加载素材中心（清 beforeunload：${stripped} 帧）`
        + (readyIn >= 0 ? `｜列表 ${Math.round(readyIn / 1000)}s 后出来` : "｜等了 30s 列表还没出来（网速慢？）"));
    }

    await refreshFrames();
    record("帧清单", frameList.length > 1, frameLine());
    // 关掉平滑滚动：平滑滚动时 scrollIntoView 之后立刻量坐标，量到的是滚动前的位置，
    // 真实鼠标就会点空（「发布素材」下拉一直出不来就是这个原因）。
    await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        try {
          document.documentElement.style.scrollBehavior = "auto";
          document.body.style.scrollBehavior = "auto";
        } catch (error) { /* 忽略 */ }
        return true;
      },
    }).catch(() => []);
    // 先把「素材管理列表」滚进视野，发布素材按钮在那儿
    const scrolled = await chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ");
        const pick = [...document.querySelectorAll("div, section, span")]
          .filter((node) => /素材管理列表/.test(textOf(node))).pop();
        if (pick) { pick.scrollIntoView({block: "start", behavior: "instant"}); window.scrollBy(0, 120); }
        return Boolean(pick);
      },
    }).then((rows) => Boolean(rows?.[0]?.result)).catch(() => false);
    record("滚到素材列表", scrolled, scrolled ? "已定位「素材管理列表」" : "没找到标题");
    await sleep(1200);
    await ensureVisible("页面可见性");

    // ① 抽屉：iframe 常驻，先看是不是已经开着；没开才走「发布素材 ▾ → 发视频」
    let drawer = await findDrawerFrame();
    let opened = await findOpenDrawer();
    if (opened) {
      drawer = opened.frame;
      drawerFrameId = opened.frame.frameId;
      record("复用已打开的抽屉", true,
        `frame ${drawerFrameId}｜${String(drawer.href).slice(0, 84)}`
        + `｜上传区=${opened.probe.hasUpload}｜按钮=${(opened.probe.buttons || []).join("/")}`);
    } else if (drawer) {
      record("抽屉帧存在但没开", false,
        `frame ${drawer.frameId}（iframe 预载，隐藏状态）｜${String(drawer.href).slice(0, 80)}`);
    }
    if (!opened) {
      // 「发布素材 ▾」是 next-balloon 的下拉，正常悬停就出；运营实测：悬停不出时**点一下也会出**。
      // 三个坑（都在这段里处理）：
      //   ① 探针按面积最小取，量到的是按钮里的文字 span（48×12），坐标容易落在文字上 → 候选全列出来排序试；
      //   ② 页面 scroll-behavior: smooth 时 scrollIntoView 后立刻量坐标是滚动前的位置 → 每轮重新量；
      //   ③ 偶发引导层/遮罩压在按钮上，真鼠标打不到 → 合成事件兜底；还不行就整页刷新重来一轮。
      let videoItem = await findVideoMenu();
      const tries = [];
      let lateWaits = 0;       // 「页面晚出来、不刷新再试」的次数，最多 2 次
      let publishPoint = null;
      for (let round = 0; round < 2 && !videoItem; round += 1) {
        // 每轮都确认页面是「可见」的：hidden 时浮层不渲染，点了也白点
        await ensureVisible();
        if (round) {
          await chrome.tabs.reload(tabId).catch(() => {});
          await waitForTab(tabId, 60000).catch(() => {});
          await waitMaterialReady(30000);
          await refreshFrames();
          await chrome.scripting.executeScript({
            target: {tabId},
            func: () => {
              const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ");
              const pick = [...document.querySelectorAll("div, section, span")]
                .filter((node) => /素材管理列表/.test(textOf(node))).pop();
              if (pick) {
                pick.scrollIntoView({block: "start", behavior: "instant"});
                window.scrollBy(0, 120);
              }
              return true;
            },
          }).catch(() => []);
          await sleep(1500);
          record("重新加载素材中心", true, "上一轮没出下拉（可能被引导层挡着），整页刷新后再试");
        }
        const scan = await publishCandidates();
        const cands = (scan.candidates || []).slice(0, 3);
        record(`发布素材候选（第 ${round + 1} 轮）`, cands.length > 0,
          (scan.viewport ? `视口 ${scan.viewport.w}×${scan.viewport.h}`
            + ` scroll=${scan.scroll?.scrollX},${scan.scroll?.scrollY}｜` : "")
          + (cands.map((row, index) => `#${index} 帧${row.frameId} ${row.tag}${row.w}×${row.h}`
            + `${row.btnCls ? `[${row.btnCls}]` : ""}(${row.x},${row.y})`
            + `露${row.vw}×${row.vh}${row.clipped ? "·被裁" : ""}`
            + `${row.reachable ? "可点" : `被挡:${row.blocker}`}`).join(" / ")
            || `没找到「发布素材」按钮（帧：${frameLine()}）`));
        if (!cands.length) {
          if (round) {
            throw new Error(`没找到「发布素材」按钮（帧：${frameLine()}）`
              + "｜素材中心等了 30s 还没加载出来，多半是网速慢，稍后重发即可");
          }
          // 第 1 轮没找到：先再等页面加载（最多 20s），真加载出来了就不用整页刷新
          const lateIn = await waitMaterialReady(20000);
          if (lateIn >= 0 && lateWaits < 2) {
            lateWaits += 1;
            record("等素材中心加载", true, `又等了 ${Math.round(lateIn / 1000)}s 列表出来了，不刷新直接重试`);
            round -= 1;          // 这一轮不算：下一轮仍是「第 1 轮」（不会触发刷新）
          }
          continue;
        }
        for (const cand of cands) {
          // 每次动作前重新量一遍（滚动/动画会让上一轮的坐标失效）
          const fresh = await publishCandidates();
          const again = (fresh.candidates || []).find((row) => row.reachable)
            || (fresh.candidates || [])[0];
          publishPoint = again || cand;
          await moveTo(publishPoint.frameId, publishPoint.x, publishPoint.y);
          await sleep(1600);
          // 鼠标到底落在谁身上（真鼠标没到按钮上 = 后面全白搭）
          const under = await withTimeout(chrome.scripting.executeScript({
            target: {tabId}, args: [publishPoint.x, publishPoint.y],
            func: (px, py) => {
              const hit = document.elementFromPoint(px, py);
              const hovering = [...document.querySelectorAll(":hover")]
                .filter((node) => /publishButton|next-btn/i.test(String(node.className || "")))
                .length;
              return {hit: hit ? `${String(hit.tagName || "").toLowerCase()}.${
                String(hit.className || "").slice(0, 36)}「${String(hit.innerText || "")
                .replace(/\s+/g, " ").slice(0, 12)}」` : "null", hovering};
            },
          }).then((rows) => (rows || [])[0]?.result || null), 3000, null);
          tries.push(`鼠标下=${under ? under.hit : "探针超时"}${under?.hovering ? "·有hover态" : ""}`);
          videoItem = await findVideoMenu();
          tries.push(`悬停(${publishPoint.x},${publishPoint.y})${videoItem ? "→出菜单" : "→无"}`);
          if (videoItem) break;
          // 悬停不出来就直接点（不是重试，是另一条路）
          await clickAt(publishPoint.frameId, publishPoint.x, publishPoint.y);
          await sleep(1800);
          videoItem = await findVideoMenu();
          tries.push(`点击(${publishPoint.x},${publishPoint.y})${videoItem ? "→出菜单" : "→无"}`);
          if (videoItem) break;
          const synth = await syntheticTextClick(publishPoint.frameId, publishPoint.x,
            publishPoint.y);
          await sleep(1800);
          videoItem = await findVideoMenu();
          tries.push(`合成(${synth ? `「${synth.text}」@${synth.x},${synth.y}` : "没找到节点"})`
            + `${videoItem ? "→出菜单" : "→无"}`);
          if (videoItem) break;
        }
      }
      record("悬停/点击下拉", Boolean(videoItem), tries.join("｜"));
      if (!videoItem) {
        // 取证：鼠标到底有没有进到按钮里（:hover）、页面是否聚焦、菜单项有没有渲染出来但被藏掉
        const diag = await withTimeout(chrome.scripting.executeScript({
          target: {tabId},
          func: () => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
            const hovered = [...document.querySelectorAll(":hover")]
              .map((node) => `${String(node.tagName || "").toLowerCase()}.${
                String(node.className || "").slice(0, 30)}「${textOf(node).slice(0, 14)}」`)
              .slice(-6);
            const menuish = [...document.querySelectorAll("li, [role='menuitem'], button, a, span, div")]
              .filter((node) => /发图文|发视频/.test(textOf(node)) && textOf(node).length <= 20)
              .map((node) => {
                const rect = node.getBoundingClientRect();
                const style = getComputedStyle(node);
                return `${String(node.tagName || "").toLowerCase()}「${textOf(node).slice(0, 12)}」`
                  + `@${Math.round(rect.left)},${Math.round(rect.top)} ${Math.round(rect.width)}×`
                  + `${Math.round(rect.height)} display=${style.display} visibility=${style.visibility}`
                  + ` opacity=${style.opacity}`;
              }).slice(0, 8);
            const big = [...document.querySelectorAll("div")].map((node) => {
              const rect = node.getBoundingClientRect();
              const style = getComputedStyle(node);
              const cls = String(node.className || "");
              return {cls, rect, style};
            }).filter((row) => /mask|guide|intro|overlay|Modal|Dialog|popover|balloon/i
              .test(row.cls))
              .map((row) => `${row.cls.slice(0, 44)}@${Math.round(row.rect.left)},`
                + `${Math.round(row.rect.top)} ${Math.round(row.rect.width)}×${Math.round(row.rect.height)}`
                + ` pe=${row.style.pointerEvents} z=${row.style.zIndex}`)
              .slice(0, 8);
            return {viewport: {w: window.innerWidth, h: window.innerHeight},
              scrollY: Math.round(window.scrollY), scrollX: Math.round(window.scrollX),
              hasFocus: document.hasFocus(),
              visibility: document.visibilityState, hovered, menuish, overlays: big};
          },
        }).then((rows) => (rows || [])[0]?.result || {}), 8000, {});
        record("下拉取证", Boolean(diag && diag.viewport),
          `视口 ${JSON.stringify(diag?.viewport)} scroll=${diag?.scrollX},${diag?.scrollY}`
          + ` 聚焦=${diag?.hasFocus} 可见性=${diag?.visibility}`
          + `｜鼠标下：${(diag?.hovered || []).join(" < ") || "无"}`
          + `｜页面里的菜单项：${(diag?.menuish || []).join(" / ") || "无"}`
          + `｜遮罩/浮层：${(diag?.overlays || []).join(" / ") || "无"}`);
        const shot = await snapShot(config, {tabId}, `soutui-menu-${form}`).catch(() => "");
        if (shot) record("截图", true, shot);
        const before = new Set((await visibleTexts()).map((row) => row.text));
        const after = await visibleTexts();
        const fresh = after.filter((row) => !before.has(row.text))
          .map((row) => `${row.text}[${row.tag}@${row.x},${row.y}]`).slice(0, 20);
        const floats = after.filter((row) => /menu|popup|overlay|dropdown|popover/i
          .test(String(row.cls || ""))).map((row) => `${row.text}[${row.cls}]`).slice(0, 8);
        record(`下拉「${menuLabels[0]}」`, false, `没出现｜浮层：${floats.join(" / ") || "无"}`
          + `｜新增：${fresh.join(" / ") || "无"}`);
        throw new Error(`「发布素材」下拉没出现「${menuLabels[0]}」（${tries.join("｜")}）`);
      }
      record(`下拉「${menuLabels[0]}」`, true,
        `帧 ${videoItem.frameId}｜「${videoItem.text}」(${videoItem.x},${videoItem.y})`);
      // 点菜单项；抽屉没出来就再拉一次下拉重试（第一次可能点在动画中途）
      for (let attempt = 0; attempt < 2 && !opened; attempt += 1) {
        if (attempt) {
          videoItem = (await findVideoMenu()) || null;
          if (!videoItem && publishPoint) {
            await moveTo(publishPoint.frameId, publishPoint.x, publishPoint.y).catch(() => {});
            await sleep(1200);
            videoItem = await findVideoMenu();
          }
          if (!videoItem) {
            record(`点「${menuLabels[0]}」`, false, "抽屉没出来，下拉也没了，放弃重试");
            break;
          }
        }
        const clicked = await clickAt(videoItem.frameId, videoItem.x, videoItem.y);
        record(`点「${menuLabels[0]}」`, true,
          `${attempt ? "重试 " : ""}顶层坐标 (${clicked.x},${clicked.y})`);
        for (let poll = 0; poll < 16 && !opened; poll += 1) {
          await sleep(1500);
          opened = await findOpenDrawer();
        }
      }
      if (opened) {
        drawer = opened.frame;
        drawerFrameId = opened.frame.frameId;
      }
    }
    if (!opened) throw new Error(`抽屉没打开（帧：${frameLine()}）`);
    record("抽屉就绪", true,
      `frame ${drawerFrameId}｜${String(drawer?.href || "").slice(0, 84)}`
      + `｜${drawer?.w}×${drawer?.h}｜上传区=${opened.probe.hasUpload}`
      + `｜按钮=${(opened.probe.buttons || []).join("/")}`);
    // 抽屉里到底有什么字（关联商品区在哪个状态，一眼看清）
    const drawerText = await chrome.scripting.executeScript({
      target: {tabId, frameIds: [drawerFrameId]},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => {
          const rect = node.getBoundingClientRect();
          return rect.width > 2 && rect.height > 2;
        };
        const body = textOf(document.body);
        return {full: body.slice(0, 700),
          shorts: [...new Set([...document.querySelectorAll("div, span, button, label, a")]
            .filter(visible).map(textOf).filter((text) => text && text.length <= 16))].slice(0, 60)};
      },
    }).then((rows) => rows?.[0]?.result || {}).catch(() => ({}));
    record("抽屉文本", true, `全文尾：${String(drawerText.full || "").slice(-260)}`);
    record("抽屉短文本", true, (drawerText.shorts || []).join(" / ").slice(0, 600));
    const offsetInfo = await frameOffset(drawerFrameId);
    record("抽屉偏移", true, `left=${offsetInfo.left} top=${offsetInfo.top}`
      + ` scale=${offsetInfo.scaleX.toFixed(3)}×${offsetInfo.scaleY.toFixed(3)}`
      + ` 链路=${JSON.stringify(offsetInfo.chain).slice(0, 200)}`);

    // 只读探坑：不传图、不提交，只逐个搜商品 ID 读卡片上的「坑位已满」
    if (payload.slot_probe) {
      const ids = (Array.isArray(payload.product_ids) ? payload.product_ids : [])
        .map((row) => String(row || "").trim()).filter(Boolean);
      if (!ids.length) throw new Error("slot_probe 没带 product_ids");
      const slots = [];
      let dialog = await probeLinkDialog(drawerFrameId);
      if (!dialog.found) {
        for (const label of ["请关联1个商品", "添加商品", "关联商品"]) {
          const entry = await findTextIn(drawerFrameId, [label], {maxLen: 12});
          if (!entry) continue;
          await press(drawerFrameId, entry, `点「${entry.text}」`);
          await sleep(2600);
          dialog = await probeLinkDialog(drawerFrameId);
          if (dialog.found) break;
        }
      }
      record("商品弹层", dialog.found, dialog.found
        ? `搜索框=${Boolean(dialog.hasSearch)}｜已选=${dialog.selectedCount}`
        : "「选择商品」弹层没打开（探测不了）");
      for (const pid of ids) {
        const again = await probeLinkDialog(drawerFrameId);
        if (!again.found || !again.hasSearch || !again.search) {
          record(`坑位·${pid}`, false, "弹层/搜索框没了，停止探测");
          break;
        }
        await press(drawerFrameId, again.search, `搜商品 ${pid}`);
        await sleep(400);
        for (const type of ["rawKeyDown", "keyUp"]) {
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
            {type, key: "a", code: "KeyA", windowsVirtualKeyCode: 65, modifiers: 2}).catch(() => {});
        }
        for (const type of ["rawKeyDown", "keyUp"]) {
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
            {type, key: "Backspace", code: "Backspace", windowsVirtualKeyCode: 8}).catch(() => {});
        }
        await chrome.debugger.sendCommand({tabId}, "Input.insertText", {text: pid}).catch(() => {});
        await sleep(600);
        for (const type of ["rawKeyDown", "char", "keyUp"]) {
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
            {type, key: "Enter", code: "Enter", windowsVirtualKeyCode: 13,
              ...(type === "char" ? {text: "\r"} : {})}).catch(() => {});
        }
        await sleep(3200);
        const info = await probeLinkDialog(drawerFrameId);
        const cards = info.boxes || [];
        const first = cards.find((row) => row.onTop) || cards[0] || null;
        const text = String(first?.text || "");
        const slotFull = /坑位已满|已达上限|无可发坑位|不可选择/.test(text)
          || cards.some((row) => /坑位已满|已达上限|无可发坑位/.test(String(row.text || "")));
        slots.push({product_id: pid, slot_full: slotFull, cards: cards.length,
          text: text.slice(0, 160)});
        record(`坑位·${pid}`, !slotFull, slotFull
          ? `坑位已满（平台卡片：${text.slice(0, 60)}）`
          : `可挂（卡片 ${cards.length} 张：${text.slice(0, 40)}）`);
      }
      const full = slots.filter((row) => row.slot_full).map((row) => row.product_id);
      await report(config, item.rpa_id, {
        state: "ok",
        message: `坑位探测完成：${slots.length} 个商品，其中 ${full.length} 个已满`
          + `${full.length ? `（${full.join("/")}）` : ""}`,
        facts: {steps, slots},
      });
      return;
    }

    // 取证模式：开一次「选择图片」弹层，把所有帧里的可点元素全 dump 出来，然后就收工
    if (payload.dump_picker) {
      const spot = await findTextIn(drawerFrameId, uploadHint, {maxLen: 14});
      if (spot) await press(drawerFrameId, spot, `点上传区「${spot.text}」`);
      await sleep(4000);
      const dump = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        func: () => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const visible = (node) => {
            const rect = node.getBoundingClientRect();
            const style = getComputedStyle(node);
            return rect.width > 2 && rect.height > 2 && style.display !== "none"
              && style.visibility !== "hidden";
          };
          const items = [...document.querySelectorAll("button, [role='button'], a, span, div, img")]
            .filter(visible)
            .map((node) => {
              const rect = node.getBoundingClientRect();
              const style = getComputedStyle(node);
              return {tag: String(node.tagName || "").toLowerCase(),
                cls: String(node.className || "").slice(0, 30),
                text: textOf(node).slice(0, 16), w: Math.round(rect.width),
                h: Math.round(rect.height), x: Math.round(rect.left + rect.width / 2),
                y: Math.round(rect.top + rect.height / 2),
                bg: /url\(/.test(String(style.backgroundImage || "")) ? 1 : 0};
            })
            .filter((row) => row.w >= 16 && row.h >= 16)
            .slice(0, 400);
          return {href: String(location.href || "").slice(0, 100),
            frames: [...document.querySelectorAll("iframe")].map((node) => ({
              src: String(node.src || "").slice(0, 90),
              w: Math.round(node.getBoundingClientRect().width)})),
            body: textOf(document.body).slice(-200), items};
        },
      }).catch(() => []);
      for (const row of dump || []) {
        const data = row.result;
        if (!data) continue;
        if (!data.items?.length && !data.frames?.length) continue;
        const items = data.items || [];
        // 只关心「像控件」的：按钮/带文字/带背景图的
        const controls = items.filter((item) => /button|a$/.test(item.tag)
          || item.bg || (item.text && item.w >= 30));
        record(`帧${row.frameId} ${String(data.href).slice(0, 54)}`, true,
          `内嵌 ${(data.frames || []).map((item) => `${item.src.slice(0, 46)}(${item.w})`).join(" | ") || "无"}`
          + `｜共 ${items.length} 项，控件 ${controls.length}：${controls.slice(0, 26)
            .map((item) => `${item.tag}${item.w}×${item.h}${item.bg ? "·bg" : ""}`
              + `${item.text ? `「${item.text}」` : ""}`).join(" / ").slice(0, 900)}`);
      }
      await report(config, item.rpa_id, {state: "ok",
        message: "「选择图片」弹层取证完成", facts: {steps, dump: (dump || []).length,
          traces: captureApi ? await dumpTraces() : []}});
      return;
    }

    // 取证模式：本地上传塞完文件之后，平台到底怎么给反馈（每 2 秒一帧，30 秒收工）
    if (payload.local_probe) {
      // 上一轮可能留了个半截弹层：先 Esc 关掉，再从头开一次
      for (const type of ["keyDown", "keyUp"]) {
        await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
          {type, key: "Escape", code: "Escape", windowsVirtualKeyCode: 27}).catch(() => {});
      }
      await sleep(1500);
      const spot = await findTextIn(drawerFrameId, uploadHint, {maxLen: 14});
      if (spot) await press(drawerFrameId, spot, `点上传区「${spot.text}」`);
      await sleep(3500);
      let picker = await pickerInfo();
      record("弹层", picker.open, `帧 ${picker.frameId}`
        + `｜按钮 ${(picker.actions || []).map((row) => row.text).join("/") || "无"}`
        + `｜缩略图 ${(picker.thumbs || []).length}｜已选 ${picker.selected || 0}`);
      const uploadBtn = (picker.actions || []).find((row) => /本地上传/.test(row.text));
      if (!uploadBtn) {
        record("本地上传", false, `弹层里没有「本地上传」｜按钮 ${
          (picker.actions || []).map((row) => row.text).join("/") || "无"}`
          + `｜文本尾 ${String(picker.text || "").slice(-160)}`);
        const shot = await snapShot(config, {tabId}, "local-probe-noupload").catch(() => "");
        if (shot) record("截图", true, shot);
      } else {
        const chooser = new Promise((resolve) => chooserWaiters.push(resolve));
        await press(picker.frameId, uploadBtn, "点「本地上传」");
        const params = await Promise.race([chooser,
          new Promise((resolve) => setTimeout(() => resolve(null), 9000))]);
        record("拦文件框", Boolean(params?.backendNodeId),
          params?.backendNodeId ? "拦到选文件框" : "没拦到（后面 DOM 直塞）");
        if (params?.backendNodeId) {
          await chrome.debugger.sendCommand({tabId}, "DOM.setFileInputFiles",
            {files: uploadFiles, backendNodeId: params.backendNodeId}).catch(() => {});
        } else {
          await setFileViaDom(uploadFiles);
        }
        for (let step = 0; step < 15; step += 1) {
          await sleep(2000);
          const snaps = await withTimeout(chrome.scripting.executeScript({
            target: {tabId, allFrames: true},
            func: () => {
              const textOf = (node) => (node && node.innerText ? node.innerText : "")
                .replace(/\s+/g, " ").trim();
              const visible = (node) => {
                const rect = node.getBoundingClientRect();
                const style = getComputedStyle(node);
                return rect.width > 2 && rect.height > 2 && style.display !== "none"
                  && style.visibility !== "hidden";
              };
              const buttons = [...document.querySelectorAll("button, [role='button']")]
                .filter(visible).map((node) => {
                  const rect = node.getBoundingClientRect();
                  return `${textOf(node).slice(0, 10)}@${Math.round(rect.left)},`
                    + `${Math.round(rect.top)}${node.disabled ? "(禁用)" : ""}`;
                }).slice(0, 14);
              const uploadish = [...document.querySelectorAll("*")]
                .filter(visible)
                .filter((node) => /upload|progress|loading|mask|spin|tip/i
                  .test(String(node.className || "")))
                .map((node) => `${String(node.className || "").slice(0, 32)}`
                  + `「${textOf(node).slice(0, 24)}」`).slice(0, 8);
              return {href: String(location.href || "").slice(0, 60),
                boxes: document.querySelectorAll('input[type="checkbox"]').length,
                thumbs: [...document.querySelectorAll("img")].filter((node) => {
                  const rect = node.getBoundingClientRect();
                  return rect.width >= 40 && rect.height >= 40;
                }).length,
                buttons, uploadish, tail: textOf(document.body).slice(-160)};
            },
          }), 8000, []);
          const rows = (snaps || []).filter((row) => (row.result || {}).boxes
            || (row.result || {}).buttons?.length || (row.result || {}).thumbs);
          record(`塞文件后 ${(step + 1) * 2}s`, true, rows.map((row) => `帧${row.frameId}`
            + `[勾选框 ${row.result.boxes}｜缩略图 ${row.result.thumbs}`
            + `｜按钮 ${(row.result.buttons || []).join("、") || "无"}`
            + `｜上传类 ${(row.result.uploadish || []).join("、") || "无"}`
            + `｜尾 ${String(row.result.tail || "").slice(-90)}]`).join(" ‖ ").slice(0, 1200));
          const hitDone = rows.some((row) => (row.result.buttons || [])
            .some((text) => /^完成@|^确定@/.test(text)));
          if (hitDone) break;
        }
      }
      await report(config, item.rpa_id,
        {state: "ok", message: "本地上传取证完成", facts: {steps}});
      return;
    }

    // ② 上传素材（视频 / 图片）：抽屉里已经是这个文件就不折腾了
    const uploadLabel = form === "image" ? "上传图片" : "上传视频";
    let uploaded = false;
    // 图文抽屉里已经选好 ≥3 张就别再选一遍（会变成 8/9），这篇就当"已上传"
    const pickedInDrawer = form === "image"
      ? await chrome.scripting.executeScript({
          target: {tabId, frameIds: [drawerFrameId]},
          func: () => {
            const text = (document.body.innerText || "").replace(/\s+/g, " ");
            const hit = text.match(/点击上传图片\s*(\d+)\/9/) || text.match(/(\d+)\/9/);
            return hit ? Number(hit[1]) : -1;
          },
        }).then((rows) => Number(rows?.[0]?.result ?? -1)).catch(() => -1)
      : 0;
    const alreadyUploaded = fileName
      ? await chrome.scripting.executeScript({
          target: {tabId, frameIds: [drawerFrameId]}, args: [fileName],
          func: (name) => (document.body.innerText || "").includes(name),
        }).then((rows) => Boolean(rows?.[0]?.result)).catch(() => false)
      : false;
    if (requireExactImages && pickedInDrawer > 0) {
      throw new Error(`合并篇的发布抽屉已有 ${pickedInDrawer} 张图片，请重新执行`);
    }
    if (form === "image" && !requireExactImages && pickedInDrawer >= 3) {
      uploaded = true;
      record(uploadLabel, true, `抽屉里已经选好 ${pickedInDrawer} 张图，跳过选择`);
    } else if (!uploadFiles.length && form !== "image") {
      record(uploadLabel, false, `任务没带${form === "image" ? "图片" : "视频"}文件`);
    } else if (alreadyUploaded && !requireExactImages) {
      uploaded = true;
      record(uploadLabel, true, `抽屉里已经有 ${fileName}，跳过上传`);
    } else if (form === "image") {
      // 图片走平台「选择图片」弹层（图片空间）：点上传区 → 本地上传 → 塞图 → 完成 → 勾选 → 确定
      let how = "";
      let picker = await pickerInfo();
      if (!picker.open) {
        // 残留的「选择图片/上传结果」面板会挡住上传区：先 Esc 关干净，再点「上传图片」；
        // 一轮没开出来就再来一轮（最多 3 轮），比直接放弃强。
        for (let attempt = 0; attempt < 3 && !picker.open; attempt += 1) {
          for (const type of ["keyDown", "keyUp"]) {
            await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
              {type, key: "Escape", code: "Escape", windowsVirtualKeyCode: 27}).catch(() => {});
          }
          await sleep(1200);
          const spot = await findTextIn(drawerFrameId, uploadHint, {maxLen: 14});
          if (spot) {
            await press(drawerFrameId, spot, `点上传区「${spot.text}」（第 ${attempt + 1} 轮）`);
            how = `点「${spot.text}」`;
          } else {
            how = "没找到上传区";
          }
          for (let poll = 0; poll < 10 && !picker.open; poll += 1) {
            await sleep(1200);
            picker = await pickerInfo();
          }
        }
      } else {
        how = "弹层已经开着";
      }
      // 2026-12-15：弹层「开了」≠「加载完」。批次 bs-1797213388 开头连续 5 篇：弹层标题已出来，
      // 但图片空间列表还是 0 张、「本地上传」按钮没渲染（或渲染了、点了却不弹选文件框），
      // 扩展立刻往下走 → 「抽屉出来了但图片没上传成功」。同批成功的篇此时都是「本地上传 + 缩略图 24」。
      // 所以这里等到「本地上传」和缩略图都出来（每轮最多约 14 秒）；还不行就 Esc 关掉重开一次。
      // 图片空间真的是空的店铺缩略图永远是 0：等满后只要有「本地上传」照常往下走。
      if (form === "image" && picker.open) {
        const pickerReady = (row) => Boolean(row && row.open)
          && (row.actions || []).some((action) => /本地上传/.test(action.text))
          && (row.thumbs || []).length > 0;
        if (!pickerReady(picker)) {
          const started = Date.now();
          let reopened = false;
          for (let round = 0; round < 2 && !pickerReady(picker); round += 1) {
            for (let poll = 0; poll < 12 && !pickerReady(picker); poll += 1) {
              await sleep(1200);
              const fresh = await pickerInfo();
              if (fresh.open) picker = fresh;
            }
            if (pickerReady(picker) || round === 1) break;
            reopened = true;
            for (const type of ["keyDown", "keyUp"]) {
              await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
                {type, key: "Escape", code: "Escape", windowsVirtualKeyCode: 27}).catch(() => {});
            }
            await sleep(1500);
            const spot = await findTextIn(drawerFrameId, uploadHint, {maxLen: 14});
            if (spot) {
              await press(drawerFrameId, spot, `点上传区「${spot.text}」（弹层没加载完，重开）`);
            }
            for (let poll = 0; poll < 10; poll += 1) {
              await sleep(1200);
              const fresh = await pickerInfo();
              if (fresh.open) { picker = fresh; break; }
            }
          }
          record("弹层加载", pickerReady(picker),
            `等了 ${Math.round((Date.now() - started) / 1000)}s${reopened ? "（中途 Esc 重开过一次）" : ""}`
            + `｜按钮 ${(picker.actions || []).map((row) => row.text).join("/") || "无"}`
            + `｜缩略图 ${(picker.thumbs || []).length}`);
        }
      }
      record("选择图片弹层", picker.open, picker.open
        ? `帧 ${picker.frameId}｜按钮 ${(picker.actions || []).map((row) => row.text).join("/")}`
          + `｜缩略图 ${(picker.thumbs || []).length}｜已选 ${picker.selected || 0}`
          + `｜背景图 ${picker.bgCount ?? "?"}｜内嵌 ${(picker.innerIframes || [])
            .map((row) => row.src.slice(0, 60)).join(" | ") || "无"}`
          + `｜候选 ${(picker.dump || []).slice(0, 14)
            .map((row) => `${row.tag}${row.w}×${row.h}${row.text ? `「${row.text}」` : ""}`)
            .join(" / ")}`
        : `没弹出「选择图片」（${how || "没找到上传区"}）`);
      if (picker.open) {
        // A 路线：在「图片空间」里按关键词搜这批图（光合传过的都在），不重复上传
        let spaceKeyword = String(payload.space_keyword || "").trim();
        let picked = Number(picker.selected) || 0;
        if (requireExactImages && picked) throw new Error("合并篇的图片弹层已有选中项，请重新执行");
        // 没有 space_keyword（光合那一步没记关键词）时，先用 mtop 读接口查一下图片空间里
        // 有没有「<local_keyword>-N.jpg」。命中 ≥3 张就直接当 A 路线搜回来（零上传）；
        // 查不到才走本地上传。这一步就是为了不再把同一批图传第二遍。
        let reuseCount = 0;
        if (!requireExactImages && !spaceKeyword && localKeyword) {
          const scan = await scanPictureSpace(localKeyword, need).catch((error) => ({
            count: 0, numbers: [], why: String(error.message || error)}));
          reuseCount = scan.count;
          record("图片空间预查", reuseCount >= 3,
            reuseCount >= 3
              ? `命中 ${reuseCount} 张「${localKeyword}-*」（${scan.numbers.join("/")}），`
                + "跳过本地上传，直接按关键词搜回来"
              : `只命中 ${reuseCount} 张「${localKeyword}-*」${scan.why ? `（${scan.why}）` : ""}，`
                + "改走本地上传");
          if (reuseCount >= 3) spaceKeyword = localKeyword;
        }
        // 没有 space_keyword（这批图没走过光合，图片空间里根本没有）→ 只能本地上传；
        // local_upload=true 时强制走本地上传（就算图片空间里已经有一份也重传，图个可控）
        const forceLocal = requireExactImages
          || ((Boolean(payload.local_upload) || !spaceKeyword) && !reuseCount);
        qualityPrefix = forceLocal ? localKeyword : spaceKeyword;
        /** 在弹层里按关键词搜图（图片空间按文件名搜），返回是否搜到。 */
        const searchInPicker = async (keyword, tag) => {
          const fresh = await pickerInfo();
          if (fresh.open && Number.isInteger(fresh.frameId)) picker = fresh;
          const frameId = Number.isInteger(picker.frameId) ? picker.frameId : undefined;
          const spot = fresh.searchSpot || picker.searchSpot;
          if (!Number.isInteger(frameId)) {
            record(`${tag}-搜索`, false, `弹层帧 id 拿不到（帧清单过期），没法搜「${keyword}」`);
            return false;
          }
          if (!spot) {
            // 探针漏了（弹层被别的层挡着量不到）就按选择器直接量一次
            const direct = await findSelector(frameId, 'input[placeholder*="搜索图片"]');
            if (direct) {
              await press(frameId, direct, `点搜索框（${tag}·按选择器）`);
            } else {
              record(`${tag}-搜索`, false, "弹层里没有「搜索图片名称」输入框，只能按顺序勾选");
              return false;
            }
          } else {
            await press(frameId, spot, `点搜索框（${tag}）`);
          }
          await sleep(500);
          for (const type of ["rawKeyDown", "keyUp"]) {
            await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
              {type, key: "a", code: "KeyA", windowsVirtualKeyCode: 65, modifiers: 2}).catch(() => {});
          }
          await sleep(150);
          await chrome.debugger.sendCommand({tabId}, "Input.insertText", {text: keyword})
            .catch(() => {});
          await sleep(900);
          const searchButton = ((await pickerInfo()).actions || [])
            .find((row) => /^搜索$/.test(row.text));
          if (searchButton) {
            await press(frameId, searchButton, "点「搜索」");
          } else {
            for (const type of ["rawKeyDown", "char", "keyUp"]) {
              await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
                {type, key: "Enter", code: "Enter", windowsVirtualKeyCode: 13,
                  ...(type === "char" ? {text: "\r"} : {})}).catch(() => {});
            }
          }
          await sleep(4000);
          picker = await pickerInfo();
          // 回读要读「搜索框」本身，别读成素材卡的 checkbox value
          const typed = await chrome.scripting.executeScript({
            target: {tabId, frameIds: [frameId]},
            func: () => {
              const node = [...document.querySelectorAll("input")]
                .find((item) => /搜索图片|图片名称|文件名/.test(
                  String(item.getAttribute("placeholder") || "")));
              return node ? String(node.value || "") : "";
            },
          }).then((rows) => rows?.[0]?.result || "").catch(() => "");
          const found = (picker.thumbs || []).length;
          record(`${tag}-搜索`, found > 0 && typed.includes(keyword.slice(0, 4)),
            `关键词「${keyword}」→ 图 ${found} 个｜搜索框回读「${typed.slice(0, 24)}」`
            + `｜已选 ${picker.selected || 0}｜弹层文本尾 ${String(picker.text || "").slice(-90)}`);
          return found > 0;
        };
        if (spaceKeyword && !forceLocal && picker.searchSpot) {
          await press(picker.frameId, picker.searchSpot, "点图片搜索框");
          await sleep(400);
          for (const type of ["rawKeyDown", "keyUp"]) {
            await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
              {type, key: "a", code: "KeyA", windowsVirtualKeyCode: 65, modifiers: 2}).catch(() => {});
          }
          await chrome.debugger.sendCommand({tabId}, "Input.insertText", {text: spaceKeyword})
            .catch(() => {});
          await sleep(900);
          const searchButton = (picker.actions || []).find((row) => /^搜索$/.test(row.text));
          if (searchButton) {
            await press(picker.frameId, searchButton, "点「搜索」");
          } else {
            for (const type of ["rawKeyDown", "char", "keyUp"]) {
              await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
                {type, key: "Enter", code: "Enter", windowsVirtualKeyCode: 13,
                  ...(type === "char" ? {text: "\r"} : {})}).catch(() => {});
            }
          }
          await sleep(4000);
          picker = await pickerInfo();
          const readback = await chrome.scripting.executeScript({
            target: {tabId, frameIds: [picker.frameId]},
            func: () => [...document.querySelectorAll("input")]
              .map((node) => String(node.value || "")).filter(Boolean).slice(0, 4),
          }).then((rows) => rows?.[0]?.result || []).catch(() => []);
          record("图片空间搜索", (picker.thumbs || []).length > 0,
            `关键词「${spaceKeyword}」→ 图 ${(picker.thumbs || []).length} 个`
            + `（${(picker.thumbs || []).slice(0, 6).map((row) => row.kind).join("/") || "-"}）`
            + `｜已选 ${picker.selected || 0}｜输入框回读 ${JSON.stringify(readback).slice(0, 80)}`
            + `｜弹层文本尾 ${String(picker.text || "").slice(-120)}`
            + `｜大块候选 ${(picker.dump || []).filter((row) => row.w >= 60 && row.h >= 60)
              .slice(0, 8).map((row) => `${row.tag}${row.w}×${row.h}${row.bg ? "·bg" : ""}`
                + `${row.text ? `「${row.text.slice(0, 8)}」` : ""}`).join(" / ")}`);
        } else if (forceLocal) {
          record("图片空间搜索", false, spaceKeyword
            ? `local_upload=true（关键词「${spaceKeyword}」忽略），走本地上传`
            : "这篇没有 space_keyword（图还没进图片空间），走本地上传");
        } else {
          record("图片空间搜索", false, "弹层里没有搜索框，没法按关键词找图");
        }
        // 本地上传：塞文件 → 结果层点「完成」→ 按文件名关键词搜回来 → 勾选 → 确定
        // ⚠️ 别在这里先按关键词「预搜」：搜过之后弹层停在「搜索结果」状态，那时点「本地上传」
        //    会走成千牛的「上传素材」面板（file input 不弹、系统文件框把页面卡死），
        //    表现就是后面点「上传图片」「添加商品」全都没反应。上传必须从干净弹层开始。
        let filesInLocal = false;
        if (forceLocal) {
          const uploadBtn = (picker.actions || []).find((row) => /本地上传/.test(row.text));
          if (!uploadBtn) {
            how += `｜弹层里没有「本地上传」（按钮：${
              (picker.actions || []).map((row) => row.text).join("/") || "无"}）`;
            record("本地上传", false, how);
          } else {
            const beforeThumbs = (picker.thumbs || []).length;
            if (!Number.isInteger(picker.frameId)) picker = await pickerInfo();
            const uploadFrame = Number.isInteger(picker.frameId) ? picker.frameId : null;
            const chooser = new Promise((resolve) => chooserWaiters.push(resolve));
            if (uploadFrame === null) {
              record("本地上传", false, "弹层帧 id 丢了，没法点「本地上传」");
            } else {
              await press(uploadFrame, uploadBtn, "点「本地上传」");
            }
            const params = uploadFrame === null ? null
              : await Promise.race([chooser,
                new Promise((resolve) => setTimeout(resolve, 9000, null))]);
            let setHow;
            let filesIn = false;
            if (params?.backendNodeId) {
              await chrome.debugger.sendCommand({tabId}, "DOM.setFileInputFiles",
                {files: uploadFiles, backendNodeId: params.backendNodeId}).catch(() => {});
              filesIn = true;
              setHow = `拦到选文件框 → 塞 ${uploadFiles.length} 张`;
            } else if (await setFileViaDom(uploadFiles)) {
              filesIn = true;
              setHow = `没拦到选文件框 → DOM 直塞 file input ${uploadFiles.length} 张`;
            } else {
              setHow = "点了「本地上传」但既没拦到选文件框、也没找到 file input";
            }
            record("本地上传-塞文件", filesIn, `${setHow}｜文件 ${
              uploadFiles.map((row) => String(row).split("\\").pop()).join("、").slice(0, 140)}`);
            filesInLocal = filesIn;
            if (filesIn) {
              // 上传结果面板：右下角「完成」不点，素材库拿不到这几张。
              // 面板可能落在任何一帧（顶层的图片空间上传弹窗 / 弹层帧里），所以用全帧 findText 找，
              // 不要用 pickerInfo（它只认「选择图片」那棵树）。
              // 2026-12-15：「完成」按钮在上传结果面板一出来就有，**不代表传完了**。
              // 以前看到「完成」就点：网速慢时 4 张只传完 1 张就被关掉，回搜只剩 1 张 →
              // 「抽屉出来了但图片没上传成功」（批次 bs-1797213388 22:46 实测，回执「上传回执 未读到」）。
              // 现在等到「N 个文件上传成功」里的 N ≥ 塞进去的张数再点；出现「失败」且没在传了也点；
              // 最多等 150 秒，等满也点（让后面的回搜/勾选去判断够不够 3 张）。
              let doneClicked = false;
              let lastSeen = "";
              let okCount = 0;
              const wantCount = uploadFiles.length;
              const waitStart = Date.now();
              let doneWhy = "";
              for (let attempt = 0; attempt < 200 && !doneClicked && Date.now() - waitStart < 180000; attempt += 1) {
                await sleep(2000);
                const done = await findText(["完成"], {exact: true, maxLen: 4});
                const uploadedText = await findText(["个文件上传成功"], {maxLen: 20});
                if (uploadedText) {
                  lastSeen = `「${uploadedText.text}」（帧 ${uploadedText.frameId}）`;
                  const hit = String(uploadedText.text || "").match(/(\d+)\s*个文件上传成功/);
                  if (hit) okCount = Math.max(okCount, Number(hit[1]) || 0);
                }
                const uploading = await findText(["上传中", "正在上传"], {maxLen: 12});
                const failed = await findText(["上传失败", "个文件上传失败"], {maxLen: 20});
                const waited = Math.round((Date.now() - waitStart) / 1000);
                let ready = false;
                if (okCount >= wantCount) {
                  ready = true;
                  doneWhy = `${okCount}/${wantCount} 张传完（等了 ${waited}s）`;
                } else if (failed && !uploading) {
                  ready = true;
                  doneWhy = `有失败：「${failed.text}」，成功 ${okCount}/${wantCount}（等了 ${waited}s）`;
                } else if (waited >= 150) {
                  ready = true;
                  doneWhy = `等满 ${waited}s 还没传完，成功 ${okCount}/${wantCount}（网速慢？）`;
                }
                if (done && ready) {
                  await press(done.frameId, done, "点上传结果面板「完成」");
                  doneClicked = true;
                  break;
                }
              }
              record("本地上传-完成", doneClicked && okCount >= wantCount,
                doneClicked ? `已点「完成」｜${doneWhy}｜上传回执 ${lastSeen || "未读到"}`
                  : "180 秒内没出现「完成」按钮");
              await sleep(3000);
              picker = await pickerInfo();
              const fields = await chrome.scripting.executeScript({
                target: {tabId, frameIds: [Number.isInteger(picker.frameId) ? picker.frameId : 0]},
                func: () => [...document.querySelectorAll("input, textarea")]
                  .filter((node) => String(node.getAttribute("type") || "") !== "checkbox")
                  .map((node) => ({type: String(node.getAttribute("type") || node.tagName.toLowerCase()),
                    ph: String(node.getAttribute("placeholder") || ""),
                    value: String(node.value || "").slice(0, 24)})).slice(0, 12),
              }).then((rows) => rows?.[0]?.result || []).catch(() => []);
              record("本地上传-回列表", (picker.thumbs || []).length > 0,
                `缩略图 ${beforeThumbs} → ${(picker.thumbs || []).length}`
                + `｜已选 ${picker.selected || 0}｜按钮 ${
                  (picker.actions || []).map((row) => row.text).join("/") || "无"}`
                + `｜输入框 ${fields.map((row) => `${row.type}:${row.ph || row.value}`)
                  .join(" / ") || "无"}`);
              // 按文件名关键词把这 4 张搜回来：只有这样才确实勾的是刚传的图，不会勾到别人的
              if (localKeyword) {
                // 刚传完的图进图片空间索引可能慢半拍：不够张数就隔几秒再搜，最多 3 次
                let foundCount = 0;
                for (let round = 0; round < 3; round += 1) {
                  if (round) await sleep(4000);
                  await searchInPicker(localKeyword, round ? `本地上传回搜（第 ${round + 1} 次）` : "本地上传回搜");
                  foundCount = requireExactImages
                    ? exactSoutuiCards(picker.thumbs || [], localKeyword, need).size
                    : (picker.thumbs || []).length;
                  if (foundCount >= Math.min(need, uploadFiles.length || need)) break;
                }
              } else {
                record("本地上传回搜", false, "没有 local_keyword，只能按顺序勾选前几张");
              }
            }
          }
        }
        // 勾选：一张一张点、每点一次回读「已选」，到数就停（重复点会把已选的取消）
        // 本地上传没成功就**别勾**：弹层里只剩别人家的旧图，勾了就发错图。
        const pickBlocked = forceLocal && !filesInLocal;
        if (pickBlocked) {
          record("图片勾选", false, "本地上传没成功（file input 没塞进去），跳过勾选，"
            + "不去勾弹层里的旧图");
        }
        let cards = pickBlocked ? [] : (picker.thumbs || []).slice(0, 9);
        if (requireExactImages && !pickBlocked) {
          const exactCards = exactSoutuiCards(picker.thumbs || [], localKeyword, need);
          cards = [...exactCards].sort(([left], [right]) => left - right).map(([, card]) => card);
        }
        if (requireExactImages && (cards.length !== need || Number(picker.selected) > 0)) {
          throw new Error(`合并篇需要 ${need} 张，图片空间找到 ${cards.length} 张可核对的图片，已选 ${picker.selected || 0} 张`);
        }
        // 记住最近一次「探到过的」弹层帧 id：探针偶尔会返回 open 但没有 frameId，
        // 直接拿来用会报 frameIds invalid，所以只接受整数帧 id
        if (!requireExactImages) {
          for (const {src, name} of cards) {
            if (src && name) pickerImages.push({src, name});
          }
        }
        let goodFrame = Number.isInteger(picker.frameId) ? picker.frameId : undefined;
        for (const [index, card] of cards.entries()) {
          if (picked >= need) break;
          let spot = card;
          try {
            const fresh = await pickerInfo();
            if (Number.isInteger(fresh?.frameId)) goodFrame = fresh.frameId;
            if (requireExactImages) {
              spot = exactSoutuiCards(fresh.thumbs || [], localKeyword, need).get(index + 1);
              if (!fresh.open || !spot) break;
            } else if (fresh?.open && (fresh.thumbs || []).length) {
              spot = fresh.thumbs[index] || card;
            }
          } catch (error) {
            if (requireExactImages) break;
          }
          const frameId = requireExactImages || !Number.isInteger(picker.frameId)
            ? goodFrame : picker.frameId;
          if (!Number.isInteger(frameId)) {
            // frameIds 传 undefined 会直接抛「frameIds Error at index 0」，宁可停手也不瞎点
            record(`勾选第 ${index + 1} 张`, false, "弹层帧 id 丢了（帧清单过期），停止勾选");
            break;
          }
          try {
            await press(frameId, spot, `勾选第 ${index + 1} 张（${spot.kind || "img"}）`);
          } catch (error) {
            record(`勾选第 ${index + 1} 张`, false,
              `注入失败（帧 ${frameId}）：${String(error.message || error).slice(0, 100)}`);
            continue;
          }
          await sleep(1000);
          picker = await pickerInfo();
          if (Number.isInteger(picker.frameId)) goodFrame = picker.frameId;
          if (requireExactImages) {
            if (!picker.open || Number(picker.selected) !== picked + 1) break;
            pickerImages.push({src: spot.src, name: spot.name});
          }
          picked = Number(picker.selected) || picked;
          if (!picker.open) {
            // 选完一张弹层有时会自己关掉：重新点「上传图片」把它叫回来
            const again = await findTextIn(drawerFrameId, uploadHint, {maxLen: 14});
            if (again) {
              await press(drawerFrameId, again, "重新打开「选择图片」");
              for (let attempt = 0; attempt < 8 && !picker.open; attempt += 1) {
                await sleep(1200);
                picker = await pickerInfo();
              }
              picked = Number(picker.selected) || picked;
              record(`重新打开弹层（第 ${index + 1} 张后）`, picker.open,
                picker.open ? `已选 ${picked} 张` : "弹层没再出现，停止勾选");
              if (!picker.open) break;
            }
          }
        }
        const selectionReady = requireExactImages ? picked === need : picked >= 3;
        record("图片勾选", selectionReady,
          `可选 ${(picker.thumbs || []).length} 张，已选 ${picked} 张（平台要求 3-9 张）`);
        // 「确定」有多个（上传结果层一个、弹层一个）：优先带张数的「确定（N）」
        const okButtons = (picker.actions || []).filter((row) => /^确定/.test(row.text));
        const okButton = okButtons.find((row) => /确定\s*[（(]\s*\d/.test(row.text)) || okButtons[0];
        if (okButton && selectionReady) {
          await press(okButton.frameId || picker.frameId, okButton, `点「${okButton.text}」`);
          await sleep(3000);
        } else {
          record("图片确定", false, !selectionReady
            ? `只勾到 ${picked} 张（需要 ${requireExactImages ? need : 3} 张），不点确定`
            : `弹层里没找到「确定」按钮（按钮：${
              (picker.actions || []).map((row) => row.text).join("/") || "无"}）`);
        }
        // 回抽屉确认图片真的进去了
        const thumbsInDrawer = await chrome.scripting.executeScript({
          target: {tabId, frameIds: [drawerFrameId]},
          func: () => [...document.querySelectorAll("img")].filter((node) => {
            const rect = node.getBoundingClientRect();
            return rect.width >= 40 && rect.height >= 40;
          }).length,
        }).then((rows) => Number(rows?.[0]?.result || 0)).catch(() => 0);
        if (requireExactImages && okButton && selectionReady) {
          for (let attempt = 0; attempt < 5 && !uploaded; attempt += 1) {
            if (attempt) await sleep(700);
            const verified = await inspectQuality();
            uploaded = verified.total === need && verified.indexBasis === "upload";
          }
        } else if (!requireExactImages) {
          uploaded = thumbsInDrawer >= Math.min(uploadFiles.length, 3);
        }
        record(uploadLabel, uploaded,
          `${uploadFiles.length} 张｜${how}｜勾选 ${picked} 张｜抽屉里缩略图 ${thumbsInDrawer} 个`
          + (uploaded ? "" : "（平台要求最少 3 张）"));
      }
    } else {
      let how = "";
      const spot = await findTextIn(drawerFrameId, uploadHint, {maxLen: 14});
      if (spot) {
        const chooser = new Promise((resolve) => chooserWaiters.push(resolve));
        await press(drawerFrameId, spot, `点上传区「${spot.text}」`);
        how = `点「${spot.text}」(${spot.x},${spot.y})`;
        const params = await Promise.race([chooser,
          new Promise((resolve) => setTimeout(() => resolve(null), 7000))]);
        if (params?.backendNodeId) {
          await chrome.debugger.sendCommand({tabId}, "DOM.setFileInputFiles",
            {files: uploadFiles, backendNodeId: params.backendNodeId}).catch(() => {});
          uploaded = true;
          how += `→拦到选文件框（${uploadFiles.length} 个文件）`;
        }
      } else {
        how = "没找到上传区";
      }
      if (!uploaded) {
        const domOk = await setFileViaDom(uploadFiles);
        uploaded = domOk;
        how += domOk ? "→再塞 file input 成功" : "→file input 也没塞进去";
      }
      record(uploadLabel, uploaded, uploaded
        ? `${uploadFiles.map((row) => String(row).split("\\").pop()).join("、").slice(0, 160)}｜${how}`
        : how);
      if (uploaded) {
        const deadline = Date.now() + 180000;
        let state = {};
        while (Date.now() < deadline) {
          await sleep(3000);
          state = await drawerState();
          if (!state.uploading && (state.hasCover || state.hasVideo || state.fileName)) break;
        }
        record("视频就绪", Boolean(state.hasCover || state.hasVideo || state.fileName),
          `封面=${state.hasCover}｜时长=${state.duration}s｜文件=${state.fileName || "-"}`
          + `｜上传中=${state.uploading}｜${String(state.sample || "").slice(0, 80)}`);
      }
    }

    if (requireExactImages && !uploaded) {
      throw new Error(`发布抽屉未能核对齐 ${need} 张合并篇图片，已停止提交流程`);
    }

    // 平台角标异步出现。图片进抽屉后先短等，已命中就结束本篇并原样回传图位。
    const stopOnImageQuality = async (stage, rechecks = 0) => {
      if (form !== "image" || !confirm || captureApi || forceConfirm) return false;
      let quality = await inspectQuality();
      for (let attempt = 0; uploaded && attempt < rechecks && !hasQualityProblem(quality); attempt += 1) {
        await sleep(700);
        quality = await inspectQuality();
      }
      if (!hasQualityProblem(quality)) return false;

      const reason = qualityProblemText(quality);
      record("质量预检", false, `${stage}拦截：${reason}`);
      const shot = await snapShot(config, {tabId}, "soutui-image-quality");
      try {
        const cancel = await findTextIn(drawerFrameId, ["取消"], {exact: true, maxLen: 4});
        if (cancel) await press(drawerFrameId, cancel, "质量预检命中：取消本篇");
      } catch (error) {
        record("清理现场", false, String(error.message || error));
      }
      await report(config, item.rpa_id, {
        state: "needs_review",
        message: `搜推素材：${reason}，已在${stage}停止本篇`,
        facts: {steps, frames: frameList.map(row => ({frameId: row.frameId,
          href: String(row.href || "").slice(0, 120)})), drawerFrameId, uploaded, linked: false,
          submitted: false, quality, payload_title: title, calls: calls.slice(0, 60), shot},
      });
      return true;
    };
    if (await stopOnImageQuality("填写文案前", 2)) return;

    // ③ 标题 + 内容描述
    const titleOk = await fillField(drawerFrameId, 'input[maxlength="20"]', title, "标题");
    if (!titleOk) await fillField(drawerFrameId, 'input[type="text"]:not([type="hidden"])', title, "标题（兜底）");
    await fillField(drawerFrameId, "textarea", caption, "内容描述");
    if (productId && !skipLink && await stopOnImageQuality("关联商品前")) return;

    // ④ 关联商品（必填：抽屉里写着「请关联1个商品」）；skip_link=true 时不动它
    let linked = false;
    // 商品搜推坑位已满（平台在商品卡片上标「坑位已满」）时，勾选框根本选不动，
    // 这不是我们的 bug，得把话说清楚，别让人以为勾选逻辑坏了。
    let slotFull = false;
    // 2026-12-29：搜到的商品卡标「已下架」→ 勾选框点不动（不是勾选逻辑的问题）。
    let delisted = false;
    if (productId && skipLink) {
      record("关联商品", false, "skip_link=true：这次不动关联商品");
    }
    if (productId && !skipLink) {
      const geoLine = await onScreen(drawerFrameId);
      record("抽屉可见性", geoLine.visible, `${geoLine.why || "在视口内"}`
        + `｜box=${JSON.stringify(geoLine.box)} viewport=${JSON.stringify(geoLine.view)}`
        + `｜${String(geoLine.chain || "").slice(0, 200)}`);
      // 已经关联过就不再点一次（避免重复加商品）
      const chip = await linkChipState(drawerFrameId);
      if (chip.chip) {
        linked = true;
        record("关联商品", true, "关联商品区已经有商品缩略图+标题，视为已关联"
          + `（${String(chip.text || "").slice(0, 80)}）`);
      } else {
        record("关联商品现状", false, `缩略图=${chip.thumb} 标题=${chip.title}`
          + `｜仍提示请关联=${chip.need}｜${String(chip.text || "").slice(-100)}`);
      }
      // 弹层可能已经开着（上一次执行点的入口没关），先直接用；否则依次试几个入口文案
      let dialog = linked ? {found: false} : await probeLinkDialog(drawerFrameId);
      let entry = null;
      if (!dialog.found && !linked) {
        for (const label of ["请关联1个商品", "添加商品", "关联商品", "选择商品"]) {
          entry = await findTextIn(drawerFrameId, [label], {maxLen: 12});
          if (!entry) continue;
          await press(drawerFrameId, entry, `点「${entry.text}」`);
          await sleep(2600);
          dialog = await probeLinkDialog(drawerFrameId);
          if (dialog.found) break;
          record(`入口试探·${label}`, false, "点了但没出商品弹层");
        }
      }
      // 文案入口都不行：关联商品那块里的缩略图/空位也算开关，挨个试
      if (!dialog.found && !linked) {
        const area = await linkAreaCandidates(drawerFrameId);
        record("关联商品区域", area.found, `区域文本「${String(area.text || "").slice(0, 80)}」`
          + `｜可点 ${(area.rows || []).length}：${(area.rows || [])
            .map((row) => `${row.tag}${row.w}×${row.h}${row.text ? `「${row.text}」` : ""}`).join(" / ")}`);
        for (const row of (area.rows || []).slice(0, 6)) {
          await press(drawerFrameId, row, `点关联商品区 ${row.tag}${row.w}×${row.h}`);
          await sleep(2400);
          dialog = await probeLinkDialog(drawerFrameId);
          if (dialog.found) {
            entry = {text: "区域候选"};
            record("入口试探·区域候选", true, `用 ${row.tag}${row.w}×${row.h} 打开了商品弹层`);
            break;
          }
        }
      }
      if (!entry && dialog.found) {
        record("复用开着的商品弹层", true,
          `容器=${dialog.dialogCls || "-"}｜搜索框=${Boolean(dialog.hasSearch)}`
          + `｜勾选框 ${(dialog.boxes || []).length}（已勾 ${dialog.checkedCount || 0}）`);
      }
      if (linked) {
        // 已经关联好了，不再动弹层
      } else if (!entry && !dialog.found) {
        record("关联商品", false, "抽屉里既没有「添加商品」入口，也没有开着的商品弹层");
      } else {
        record("关联商品弹层", dialog.found,
          `找到弹层=${dialog.found}｜容器=${dialog.dialogCls || "-"}`
          + `｜搜索框=${Boolean(dialog.hasSearch)}`
          + `｜勾选框 ${(dialog.boxes || []).length}（已勾 ${dialog.checkedCount || 0}）`
          + `｜按钮 ${(dialog.buttons || []).map((row) => row.text).join("/")}`
          + `｜文本尾 ${String(dialog.text || "").slice(-140)}`);
        if (!dialog.found) {
          const any = await scanDialog();
          record("关联商品弹层-兜底", false, "没找到商品弹层；各帧输入："
            + `${(any || []).map((row) => `帧${row.frameId}[`
              + `${(row.inputs || []).map((item) => item.placeholder || item.type).join(",")}]`)
              .join(" ‖ ").slice(0, 300)}`);
        } else {
          if (!dialog.hasSearch) {
            record("关联商品-搜索框", false, "弹层里没有商品搜索框（可能已到「已选商品」步骤）");
          } else {
          await press(drawerFrameId, dialog.search, "点商品搜索框");
          await sleep(400);
          for (const type of ["rawKeyDown", "keyUp"]) {
            await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
              {type, key: "a", code: "KeyA", windowsVirtualKeyCode: 65, modifiers: 2}).catch(() => {});
          }
          await sleep(150);
          for (const type of ["rawKeyDown", "keyUp"]) {
            await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
              {type, key: "Backspace", code: "Backspace", windowsVirtualKeyCode: 8}).catch(() => {});
          }
          await sleep(200);
          await chrome.debugger.sendCommand({tabId}, "Input.insertText", {text: productId})
            .catch(() => {});
          await sleep(1200);
          const searchButton = (dialog.buttons || []).find((row) => /^搜索$/.test(String(row.text)));
          if (searchButton) {
            await press(drawerFrameId, searchButton, "点「搜索」");
          } else {
            for (const type of ["rawKeyDown", "char", "keyUp"]) {
              await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
                {type, key: "Enter", code: "Enter", windowsVirtualKeyCode: 13,
                  ...(type === "char" ? {text: "\r"} : {})}).catch(() => {});
            }
          }
          await sleep(3500);
          dialog = await probeLinkDialog(drawerFrameId);
          const typed = await chrome.scripting.executeScript({
            target: {tabId, frameIds: [drawerFrameId]},
            func: () => [...document.querySelectorAll("input")]
              .map((node) => String(node.value || ""))
              .find((value) => /\d{8,}/.test(value)) || "",
          }).then((rows) => rows?.[0]?.result || "").catch(() => "");
          record("关联商品-搜索", Boolean(typed), `搜索框回读「${String(typed).slice(0, 26)}」`
            + `｜卡片 ${(dialog.boxes || []).length}｜已勾 ${dialog.checkedCount || 0}`
            + `｜首卡「${String((dialog.boxes || [])[0]?.text || "-").slice(0, 40)}」`);
          const cardTexts = (dialog.boxes || []).map((row) => String(row.text || "")).join(" ");
          delisted = /已下架/.test(cardTexts);
          if (delisted) record("关联商品-下架", false,
            `商品 ${productId} 在平台已下架（卡片标「已下架」），无法勾选关联 → 不能提报`);
          // 平台把「坑位已满」直接印在商品卡片上：这种卡片勾不动（不是勾选逻辑的问题）
          slotFull = /坑位已满|已达上限|无可发坑位|不可选择/
            .test((dialog.boxes || []).map((row) => String(row.text || "")).join(" "));
          if (slotFull) {
            record("关联商品-坑位", false,
              `商品 ${productId} 的搜推坑位已满（卡片标注「坑位已满」）：平台不允许再挂这个商品，`
              + "这批要发就得先在平台侧删掉旧素材腾坑位");
          }
          // 勾选只点一次、点完立刻回读状态就停：多点一下会把勾去掉（这个坑踩过）
          const readChecked = async () => {
            const again = await probeLinkDialog(drawerFrameId);
            const boxes = again.boxes || [];
            const first = boxes.find((row) => row.onTop) || boxes[0] || null;
            return {checked: Boolean(first?.checked), first, dialog: again};
          };
          let picked = await readChecked();
          record("关联商品-初始选中", picked.checked,
            `勾选状态=${picked.checked}｜已选=${picked.dialog.selectedCount}`
            + `｜可点位置 ${(picked.first?.pickSpots || []).length} 个：`
            + `${(picked.first?.pickSpots || []).map((row) => `${row.how}(${row.x},${row.y})`)
              .join(" / ")}`
            + `｜选中项在顶层=${picked.first?.onTop}`);
          if (!picked.checked && slotFull) {
            record("关联商品-选中", false, "坑位已满，跳过勾选尝试（点了也不会生效）");
          } else if (!picked.checked) {
            for (const spot of (picked.first?.pickSpots || [])) {
              await press(drawerFrameId, spot, `勾选商品（${spot.how}）`);
              await sleep(1200);
              picked = await readChecked();
              record(`勾选·${spot.how}`, picked.checked,
                `(${spot.x},${spot.y})｜勾选状态=${picked.checked}｜已选=${picked.dialog.selectedCount}`);
              if (picked.checked) break;
            }
          }
          // 还不行就换个思路：① 只点「elementFromPoint 真的落在勾选框上」的那些点（弹层可能挂了多份）
          //                    ② 重新搜一次这个商品，再点一遍
          if (!picked.checked && !slotFull) {
            const hits = await checkboxHits(drawerFrameId);
            record("勾选兜底", hits.length > 0,
              `能点到的勾选框 ${hits.length} 个：${hits.map((row) => `(${row.x},${row.y})`
                + `${row.checked ? "✓" : ""}`).join(" / ") || "无（都被挡住）"}`);
            for (const hit of hits) {
              if (picked.checked) break;
              await press(drawerFrameId, {x: hit.x, y: hit.y, w: hit.w, h: hit.h, how: "兜底"},
                `勾选商品·兜底(${hit.x},${hit.y})`);
              await sleep(1300);
              picked = await readChecked();
              record(`勾选兜底·(${hit.x},${hit.y})`, picked.checked,
                `勾选状态=${picked.checked}｜已选=${picked.dialog.selectedCount}`);
            }
          }
          if (!picked.checked && !slotFull) {
            record("勾选重试", true, "所有位置都没勾上：重新搜一次商品再点");
            const again = await probeLinkDialog(drawerFrameId);
            if (again.hasSearch && again.search) {
              await press(drawerFrameId, again.search, "重新点商品搜索框");
              await sleep(400);
              for (const type of ["rawKeyDown", "char", "keyUp"]) {
                await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
                  {type, key: "Enter", code: "Enter", windowsVirtualKeyCode: 13,
                    ...(type === "char" ? {text: "\r"} : {})}).catch(() => {});
              }
              await sleep(3500);
              picked = await readChecked();
              for (const spot of (picked.first?.pickSpots || [])) {
                if (picked.checked) break;
                await press(drawerFrameId, spot, `勾选商品·重试（${spot.how}）`);
                await sleep(1400);
                picked = await readChecked();
                record(`勾选重试·${spot.how}`, picked.checked,
                  `(${spot.x},${spot.y})｜勾选状态=${picked.checked}`
                  + `｜已选=${picked.dialog.selectedCount}`);
              }
            }
          }
          record("关联商品-选中", picked.checked,
            picked.checked ? "已勾上，不再点（避免取消勾选）" : "四个位置 + 重搜都试过，还是没勾上");

          // 弹层确认：确定 / 绑定，只点一下能点到的那个，点完看弹层关没关
          const info = await dialogConfirmInfo(drawerFrameId);
          record("弹层按钮", Boolean((info.candidates || []).length),
            (info.candidates || []).map((row) => `${row.text}${row.disabled ? "(禁用)" : ""}`
              + `@${row.x},${row.y}${row.onTop === false ? "(被挡)" : ""}`).join(" / ")
            || `候选文本：${(info.texts || []).join("/")}`);
          const order = ["绑定", "确定", "确认", "完成"];
          const buttons = (info.candidates || [])
            .filter((row) => !row.disabled)
            .filter((row) => row.onTop !== false)
            .slice()
            .sort((left, right) => order.indexOf(left.text) - order.indexOf(right.text));
          let bound = false;
          if (slotFull && !linked) {
            record("关联商品-提交弹层", false,
              "坑位已满：不点「确定」（点了也只会弹「至少选择1个商品」）");
          }
          for (const candidate of (slotFull && !linked) ? [] : buttons.slice(0, 2)) {
            await press(drawerFrameId, candidate, `点弹层「${candidate.text}」`);
            await sleep(2600);
            const chipAfter = await linkChipState(drawerFrameId);
            const modalAfter = await chrome.scripting.executeScript({
              target: {tabId, frameIds: [drawerFrameId]},
              func: () => Boolean([...document.querySelectorAll("input")]
                .find((node) => /商品关键词|商品ID/
                  .test(String(node.getAttribute("placeholder") || "")))),
            }).then((rows) => Boolean(rows?.[0]?.result)).catch(() => false);
            record(`点「${candidate.text}」的结果`, chipAfter.chip || !modalAfter,
              `弹层还在=${modalAfter}｜缩略图=${chipAfter.thumb} 标题=${chipAfter.title}`
              + `｜${String(chipAfter.text || "").slice(-70)}`);
            if (chipAfter.chip || !modalAfter) { bound = true; break; }
          }
          if (!bound && !(info.candidates || []).length) {
            record("关联商品-提交弹层", false, "弹层里没找到绑定/确定/确认按钮");
          }
          const chipFinal = await linkChipState(drawerFrameId);
          linked = Boolean(chipFinal.chip);
          record("关联商品", linked, linked
            ? `已关联（${String(chipFinal.text || "").slice(-70)}）`
            : "关联商品区还是空的（没关联上）");
          }
        }
      }
    }

    // ⑤ 确认（不是「发布」）
    if (captureApi) {
      // 取证模式：先把「选择商品」等弹层关掉，保证点到的是抽屉自己的「确认」
      for (const type of ["keyDown", "keyUp"]) {
        await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
          {type, key: "Escape", code: "Escape", windowsVirtualKeyCode: 27}).catch(() => {});
      }
      await sleep(1500);
    }
    let submitted = false;
    let closed = false;
    let quality = {total: 0, flagged: []};
    let qualityBlocked = false;
    // 质量预检（2026-12-14 用户要求）：平台会把个别图标成「疑似劣质 AI」，
    // 提交时才弹「请删除或修改疑似劣质AI图片后再提交」。角标在提交前就在缩略图上。
    // 2026-12-15 挪到 confirm 分支外面：**自检（confirm=false）也要报角标**，
    // 这样「这套图会不会被拦」不用真发就能看出来（点「搜推图文自检」看回执里的这一步）。
    if (form === "image" && !captureApi) {
      quality = await inspectQuality();
      const flaggedNote = quality.flagged.length
        ? `${quality.flagged.length}/${quality.total} 张命中「${quality.flagged[0].text}」：`
          + quality.flagged.map((row) => `第${row.index}张`).join("、")
          + (confirm ? "｜未点确认（请删除或换图后再提交）" : "｜本次只填不发")
        : ((quality.textHits || []).length
          ? `抽屉正文里出现 ${(quality.textHits || []).length} 处「${quality.textHits[0].slice(0, 24)}」`
            + `（共 ${quality.total} 个 img，没对上具体哪张）`
          : `共 ${quality.total} 张，未发现质量角标`);
      record("质量预检", !hasQualityProblem(quality), flaggedNote);
    }
    if (confirm) {
      // 先看还有没有必填没配好（商品没关联就点确认只会被平台拦下来）
      const blocker = await chrome.scripting.executeScript({
        target: {tabId, frameIds: [drawerFrameId]},
        func: () => {
          const text = (document.body.innerText || "").replace(/\s+/g, " ");
          const need = text.match(/请\S{0,6}(商品|上传|标题|描述|选择)\S{0,4}/g) || [];
          return {need: [...new Set(need)].slice(0, 6), tail: text.slice(-200)};
        },
      }).then((rows) => rows?.[0]?.result || {}).catch(() => ({}));
      let hit = null;
      const chipNow = await linkChipState(drawerFrameId);
      const blocked = Boolean(chipNow.need) && !chipNow.chip;
      record("提交前检查", !blocked, blocked ? "关联商品区还是空的，先不点确认"
        : `关联商品已就绪（缩略图=${chipNow.thumb} 标题=${chipNow.title}）`);
      if (blocked && (forceConfirm || captureApi)) {
        record("提交前检查", true, `抽屉还提示「${(blocker.need || []).join("/")}」，`
          + `但任务带了 ${captureApi ? "capture_api" : "force_confirm"}，照样点确认`);
      }
      // 质量预检结果已经在上面的 confirm 分支外扫好了：命中就**不点确认**（不自动重出图）
      qualityBlocked = hasQualityProblem(quality) && !forceConfirm && !captureApi;
      if (qualityBlocked) {
        record("提交", false,
          `质量预检命中（${qualityProblemText(quality)}），没点确认`);
      }
      for (let attempt = 0; attempt < 4 && !hit
        && !(blocked && !forceConfirm && !captureApi) && !qualityBlocked; attempt += 1) {
        hit = await findTextIn(drawerFrameId, ["确认", "确定"], {exact: true, maxLen: 8})
          || await findText(["确认", "确定"], {exact: true, maxLen: 8});
        if (!hit) await sleep(1500);
      }
      if (!hit && !qualityBlocked) {
        record("提交", false, `没点确认（提示：${(blocker.need || []).join("/") || "无"}`
          + `｜候选：${(await shortTexts()).join("/")}）`);
      } else if (hit) {
        if (requireExactImages) {
          const verified = await inspectQuality();
          if (verified.total !== need || verified.indexBasis !== "upload") {
            throw new Error(`提交前未能核对齐 ${need} 张合并篇图片，已停止提交`);
          }
        }
        await press(hit.frameId, hit, `点「${hit.text}」`);
        // 有些角标在点击后才出现。趁提示还在读取，已被拦截时不再补点。
        const checkRejection = async (checkOuter = false) => {
          if (form !== "image" || captureApi) return false;
          const latest = await inspectQuality();
          if (checkOuter && !hasQualityProblem(latest)) {
            const warning = await findTextIn(0, ["疑似劣质AI", "疑似劣质 AI"], {maxLen: 60}).catch(() => null);
            if (warning) latest.textHits.push("疑似劣质 AI");
          }
          if (!hasQualityProblem(latest)) return false;
          quality = latest;
          qualityBlocked = true;
          record("提交后质量提示", false, qualityProblemText(quality));
          return true;
        };
        await sleep(700);
        if (!await checkRejection(true)) await sleep(2800);
        for (let attempt = 0; attempt < 10 && !closed && !qualityBlocked; attempt += 1) {
          await sleep(1500);
          const still = await findOpenDrawer();
          closed = !still;
          if (!closed && await checkRejection()) break;
          if (!closed && attempt === 4) {
            // 还开着：可能真鼠标/合成点击没生效，再补一刀合成点击
            const retry = await syntheticClickAt(hit.frameId, hit.x, hit.y);
            record("提交-补点", Boolean(retry), retry ? `补点「${retry.text || retry.hit}」` : "补点没命中");
          }
        }
        const toast = await findText(["发布成功", "提交成功", "上传成功", "已提交", "审核中"],
          {maxLen: 14});
        submitted = !qualityBlocked && (closed || Boolean(toast));
        record("提交结果", submitted, qualityBlocked ? qualityProblemText(quality) : closed ? "抽屉已关闭"
          : (toast ? `页面提示「${toast.text}」` : "抽屉还在（可能校验没通过）"));
      }
    } else {
      record("提交", false, "confirm=false：只填不提交（自检）");
    }


    // 2026-12-25：提交成功以后，从接口响应里拿 contentId（删搜推帖 / 删单图都要靠它）。
    // 只翻最近 40 个 mtop 的响应体，找到一个 contentId 就停；拿不到也不影响发布结果。
    let contentId = "";
    if (submitted) {
      await sleep(2500);
      const recent = [...publishIds.entries()].reverse();
      for (const [requestId, api] of recent) {
        try {
          const body = await chrome.debugger.sendCommand({tabId}, "Network.getResponseBody", {requestId});
          const text = String((body && body.body) || "");
          const found = text.match(/"contentId"\s*:\s*"?(\d{10,20})"?/);
          if (found) {
            contentId = found[1];
            record("contentId", true, `${api} → contentId=${found[1]}`);
            break;
          }
        } catch (error) { /* 响应体可能已经丢了 */ }
      }
      if (!contentId) record("contentId", false, "发布响应里没取到 contentId");
    }

    // 坑位已满：不提交，但要把抽屉/弹层收干净——留着脏状态，下次刷新页面就会弹
    // 「重新加载此网站？」那种要人工点的框
    if (slotFull && !linked) {
      for (const type of ["keyDown", "keyUp"]) {
        await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
          {type, key: "Escape", code: "Escape", windowsVirtualKeyCode: 27}).catch(() => {});
      }
      await sleep(1200);
      const cancelSpot = await findTextIn(drawerFrameId, ["取消"], {exact: true, maxLen: 4});
      if (cancelSpot) {
        await press(drawerFrameId, cancelSpot, "坑位已满：点「取消」关掉抽屉（不留脏状态）");
        await sleep(1800);
      }
      record("清理现场", true, "坑位已满 → 已 Esc + 取消抽屉，页面回到干净状态");
    }

    const shot = await snapShot(config, {tabId}, "soutui-video");
    const state = !uploaded ? "needs_review"
      : (confirm ? (submitted ? "ok" : "needs_review") : "ok");
    const thing = form === "image" ? "图片" : "视频";
    // 协议通道取证：提交后再等 4 秒，把发布请求的完整包体 + 响应抓下来
    let traces = [];
    if (captureApi) {
      await sleep(4000);
      traces = await dumpTraces();
      const publish = traces.filter((row) => /spongebob|publish/i.test(`${row.url} ${row.api}`));
      record("接口取证", publish.length > 0,
        `抓到 ${traces.length} 个接口包，其中发布相关 ${publish.length} 个：`
        + (publish.map((row) => row.api || row.url.slice(0, 40)).join(" / ") || "无"));
    }
    await report(config, item.rpa_id, {
      state,
      message: !uploaded
        ? `搜推素材：抽屉出来了但${thing}没上传成功`
        : (slotFull
          ? `搜推素材：商品 ${productId} 搜推坑位已满（平台卡片标注「坑位已满」），${thing}已上传但挂不上商品，没有提交`
          : (confirm
            ? (qualityBlocked
              ? `搜推素材：${qualityProblemText(quality)}，已停止提交（请删除或换图后重发）`
              : (submitted ? `搜推素材：${thing}已上传并点「确认」`
                : (delisted ? `搜推素材：${thing}已上传，但商品 ${productId} 已在平台下架，关联不了商品，没有提交`
                  : (!linked ? `搜推素材：${thing}已上传，但关联商品没成功，没有提交`
                    : `搜推素材：${thing}已上传，但「确认」没点成`))))
            : `搜推素材：抽屉已填好（confirm=false，未提交）`
              + (hasQualityProblem(quality)
                ? `｜质量预检：${qualityProblemText(quality)}`
                : ""))),
      facts: {steps, frames: frameList.map((row) => ({frameId: row.frameId,
        href: String(row.href || "").slice(0, 120)})), drawerFrameId, uploaded, linked,
        submitted, quality, payload_title: title, content_id: contentId, calls: calls.slice(0, 60), traces, shot},
    });
  } catch (error) {
    try {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "soutui_video_error",
        message: `搜推素材发${form === "image" ? "图文" : "视频"}出错：${String(error.message || error).slice(0, 220)}`,
        facts: {steps, frames: frameList.map((row) => ({frameId: row.frameId,
          href: String(row.href || "").slice(0, 120)})), drawerFrameId, calls: calls.slice(0, 60)},
      });
    } catch (inner) { /* 忽略 */ }
  } finally {
    chrome.debugger.onEvent.removeListener(onEvent);
    if (attached) {
      try { await chrome.debugger.detach({tabId}); } catch (error) { /* 已断开 */ }
    }
  }
}


/* ------------------------------------------------------------------ 搜推协议通道（不开标签页）
 *
 * 目标：整个「搜推发图文」不用开任何标签页 —— 图片走 stream-upload 的 upload.api 上传，
 * 发布走 h5api 的 mtop.taobao.spongebob.item.material.publish。
 * 签名/token 复用 mtop.js（md5(token & t & appKey & data) + _m_h5_tk cookie）。
 * 2026-12-03 已抓到真发布的整包，字段见 docs/买家秀.md「十九·五」。
 */

const STREAM_UPLOAD = "https://stream-upload.taobao.com/api/upload.api";
const PUBLISH_API = "mtop.taobao.spongebob.item.material.publish";
const UPLOAD_CONFIG_APIS = [
  "mtop.taobao.picturecenter.console.user.upload.config.query",
  "mtop.taobao.mediacenter.pc.image.upload.config",
];
const UPLOAD_FIELDS = ["file", "pic", "image", "uploadFile", "Filedata", "img"];

/** 拼一个 mtop POST（query 形态跟页面抓到的一模一样），用于「在页面上下文里发」。 */
async function h5apiPost(api, dataObj, {version = "1.0", appKey = "12574478"} = {}) {
  const cookie = await chrome.cookies.get({url: "https://h5api.m.taobao.com/", name: "_m_h5_tk"});
  const token = String(cookie?.value || "").split("_")[0];
  const t = String(Date.now());
  const data = JSON.stringify(dataObj);
  const sign = md5Hex(`${token}&${t}&${appKey}&${data}`);
  const query = new URLSearchParams({
    jsv: "2.6.1", appKey, t, sign, v: version, timeout: "120000", api,
    type: "originaljson", preventFallback: "true", dataType: "jsonp",
  });
  return {url: `https://h5api.m.taobao.com/h5/${api}/${version}/?${query.toString()}`,
    body: `data=${encodeURIComponent(data)}`};
}

/** 把 mtop 的响应文本解析成 {ok, ret, data, why}（兼容 jsonp 包一层 callback）。 */
function parseMtopText(text) {
  const raw = String(text || "");
  let json = null;
  try {
    json = JSON.parse(raw);
  } catch (error) {
    const hit = raw.match(/^[^(]*\((.*)\)\s*;?\s*$/s);
    if (hit) {
      try { json = JSON.parse(hit[1]); } catch (inner) { json = null; }
    }
  }
  if (!json) return {ok: false, ret: "", data: null, why: `非 JSON（${raw.slice(0, 120)}）`};
  const ret = String((json.ret || [])[0] || "");
  return {ok: /SUCCESS/i.test(ret), ret, data: json.data, why: ""};
}

/** 找已经打开的卖家后台标签页（协议通道只复用，不新开）。 */
async function findMysellerTab() {
  const tabs = await chrome.tabs.query({url: "https://myseller.taobao.com/*"}).catch(() => []);
  const usable = (tabs || []).filter((row) => row.id)
    .sort((left, right) => Number(right.active) - Number(left.active));
  return usable[0] || null;
}

let PICTURE_SPACE_FOLDER = "";
const escapeRegExp = (text) => String(text || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** 图片空间里图片实际所在的目录 id（页面是传到「批量导入」这个目录的）。 */
async function pictureSpaceFolder() {
  if (PICTURE_SPACE_FOLDER) return PICTURE_SPACE_FOLDER;
  const dirs = await mtopCall("mtop.taobao.picturecenter.console.dir.query", {});
  const children = (dirs.data && dirs.data.dirs && dirs.data.dirs.children) || [];
  const hit = children.find((row) => /批量导入/.test(String(row.name || "")))
    || children.find((row) => /素材|图片/.test(String(row.name || ""))) || children[0];
  PICTURE_SPACE_FOLDER = String((hit || {}).id || "");
  return PICTURE_SPACE_FOLDER;
}

/** 图片空间里按文件名前缀数一数有几张（走 mtop 读接口，不开标签页、不传图）。
 *
 *  用途：搜推发图文前先查一遍 —— 这批图若是光合发布时已经传过（现在光合也用同一套关键词命名），
 *  就直接按关键词在弹层里搜回来，**不再重复上传**。参数形如
 *  `<prefix>-1.jpg`…`<prefix>-4.jpg`。
 */
async function scanPictureSpace(prefix, need = 3) {
  const folder = await pictureSpaceFolder().catch(() => "");
  const base = {catId: folder || "0", page: 1, orderBy: "0", deleted: 0, status: 0,
    ignoreCat: folder ? 1 : 0, clientType: 0, type: 1, skipPermissionCheck: false};
  const pattern = new RegExp(`^${escapeRegExp(prefix)}-(\\d+)\\b`);
  const numbers = new Set();
  let why = "";
  for (let page = 1; page <= 3; page += 1) {
    const reply = await mtopCall("mtop.taobao.picturecenter.console.file.query",
      {...base, page});
    const rows = (reply.data && reply.data.fileModule) || [];
    if (!rows.length) {
      why = `第 ${page} 页为空（ret=${reply.ret || reply.why || "?"}）`;
      break;
    }
    for (const row of rows) {
      const hit = String(row.name || "").match(pattern);
      if (hit) numbers.add(Number(hit[1]));
    }
    if (numbers.size >= need) break;
  }
  return {count: numbers.size, numbers: [...numbers].sort((left, right) => left - right), why,
    folder};
}

/** 从中台把图取回来（扩展读不了本地文件，只能走这个同源代理）。 */
async function fetchImageBlob(url) {
  const response = await fetch(url, {cache: "no-store"});
  if (!response.ok) throw new Error(`取图失败 ${response.status}`);
  const blob = await response.blob();
  if (!blob.size) throw new Error("取到的图是空的");
  return blob;
}

/** 试着把一张图塞进图片空间：字段名不确定，候选挨个试，谁返回 fileId 就用谁。 */
async function uploadOneImage(blob, fileName, folderId) {
  const query = new URLSearchParams({
    _input_charset: "utf-8", appkey: "tu", picCompress: "false", watermark: "false",
  });
  if (folderId) query.set("folderId", folderId);
  const attempts = [];
  for (const field of UPLOAD_FIELDS) {
    const form = new FormData();
    form.append(field, blob, fileName);
    let status = 0;
    let text = "";
    try {
      const response = await fetch(`${STREAM_UPLOAD}?${query.toString()}`,
        {method: "POST", body: form, credentials: "include"});
      status = response.status;
      text = (await response.text()).slice(0, 600);
    } catch (error) {
      attempts.push({field, status: 0, text: `fetch 失败：${String(error.message || error)}`});
      continue;
    }
    const fileId = (text.match(/"?(?:fileId|file_id|id|fileIdStr)"?\s*[:=]\s*"?(\d{8,})/) || [])[1] || "";
    attempts.push({field, status, text, fileId});
    if (fileId) return {ok: true, attempts, fileId, field};
  }
  return {ok: false, attempts};
}

/** 摸清上传接口：先拿 upload.config（里面有 folderId / 命名空间），再逐字段试传一张。 */
async function runSoutuiApiProbe(item, config, payload) {
  const steps = [];
  const record = (name, ok, detail) => {
    steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 600)});
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, steps: steps.slice(-40)}),
    }).catch(() => {});
  };
  try {
    const configs = [];
    for (const api of UPLOAD_CONFIG_APIS) {
      const reply = await mtopCall(api, {});
      configs.push({api, ret: reply.ret, data: reply.data});
      record(`上传配置·${api.split(".").slice(-2).join(".")}`, Boolean(reply.ok),
        `ret=${reply.ret || reply.why || "?"}｜${JSON.stringify(reply.data || {}).slice(0, 260)}`);
    }
    const folderId = String(payload.folder_id || "")
      || (JSON.stringify(configs).match(/"(?:folderId|folder_id|dirId)"\s*:\s*"?(\d{10,})/) || [])[1]
      || "";
    record("folderId", Boolean(folderId), folderId || "配置里没读到，先不带 folderId 试");
    // 图片空间的「按名字搜图」接口：参数是猜的，mtop 会告诉我们缺什么（缺啥补啥）
    if (payload.probe_mtop) {
      const keyword = String(payload.file_prefix || "搜推");
      const candidates = [
        ["file.query", "mtop.taobao.picturecenter.console.file.query", {}],
        ["file.query+bizCode", "mtop.taobao.picturecenter.console.file.query", {bizCode: 30}],
        ["file.query+分页", "mtop.taobao.picturecenter.console.file.query",
          {bizCode: 30, pageSize: 20, currentPage: 1}],
        ["file.query+name", "mtop.taobao.picturecenter.console.file.query",
          {bizCode: 30, pageSize: 20, currentPage: 1, name: keyword}],
        ["file.query+fileName", "mtop.taobao.picturecenter.console.file.query",
          {bizCode: 30, pageSize: 20, currentPage: 1, fileName: keyword}],
        ["file.query+keyword", "mtop.taobao.picturecenter.console.file.query",
          {bizCode: 30, pageSize: 20, currentPage: 1, keyword}],
        ["file.query+searchKey", "mtop.taobao.picturecenter.console.file.query",
          {bizCode: 30, pageSize: 20, currentPage: 1, searchKey: keyword}],
        ["dir.query", "mtop.taobao.picturecenter.console.dir.query", {}],
        ["dir.query+bizCode", "mtop.taobao.picturecenter.console.dir.query", {bizCode: 30}],
      ];
      const found = [];
      for (const [label, api, data] of candidates) {
        const reply = await mtopCall(api, data);
        const body = JSON.stringify(reply.data || {}).slice(0, 220);
        found.push({label, api, data, ok: Boolean(reply.ok), ret: reply.ret, body});
        record(`mtop·${label}`, Boolean(reply.ok) && !/BIZPARAM|PARAM/i.test(String(reply.ret)),
          `${reply.ret || reply.why || "?"}｜${body}`);
        if (/fileId|fileList|"name"/.test(body)) {
          record(`mtop·${label} 命中`, true, body);
          break;
        }
      }
      // 把 file.query 的第一条完整打出来（要看清楚有没有 id / name / 宽高）
      const probe = await mtopCall("mtop.taobao.picturecenter.console.file.query",
        {bizCode: 30, pageSize: 50, currentPage: 1});
      const module = (probe.data && probe.data.fileModule) || [];
      const first = module[0] || {};
      const page2 = await mtopCall("mtop.taobao.picturecenter.console.file.query",
        {bizCode: 30, pageSize: 50, currentPage: 2});
      const module2 = (page2.data && page2.data.fileModule) || [];
      record("file.query 结构", module.length > 0,
        `第 1 页 ${module.length} 个，第 2 页 ${module2.length} 个`
        + `｜第一条字段：${Object.keys(first).join(",")}`
        + `｜第一条：${JSON.stringify(first).slice(0, 400)}`
        + `｜末条名字：${String((module[module.length - 1] || {}).name || "-")}`
        + `｜第2页首条名字：${String((module2[0] || {}).name || "-")}`);
      // 翻页/排序参数是猜的：挨个试，谁的「第 2 页首条」跟第 1 页不一样就说明用对了
      const baseFirst = String((module[0] || {}).name || "-");
      const pagingCandidates = ["pageNo", "pageNum", "page", "pageIndex", "pageNumber",
        "start", "offset", "currentPageNum"];
      const pagingHits = [];
      for (const param of pagingCandidates) {
        const reply = await mtopCall("mtop.taobao.picturecenter.console.file.query",
          {bizCode: 30, pageSize: 10, [param]: 2});
        const rows = (reply.data && reply.data.fileModule) || [];
        const head = String((rows[0] || {}).name || "-");
        pagingHits.push({param, count: rows.length, head, changed: head !== baseFirst});
        record(`翻页参数·${param}`, head !== baseFirst,
          `${rows.length} 个｜首条「${head}」${head !== baseFirst ? "（变了→这就是翻页参数）" : ""}`);
      }
      const sortCandidates = [
        ["gmtCreate desc", {bizCode: 30, pageSize: 10, orderBy: "gmtCreate desc"}],
        ["sortField", {bizCode: 30, pageSize: 10, sortField: "gmtCreate", sortOrder: "desc"}],
        ["orderType desc", {bizCode: 30, pageSize: 10, orderBy: "desc", orderColumn: "gmtCreate"}],
        ["pageSize 大", {bizCode: 30, pageSize: 200}],
      ];
      for (const [label, data] of sortCandidates) {
        const reply = await mtopCall("mtop.taobao.picturecenter.console.file.query", data);
        const rows = (reply.data && reply.data.fileModule) || [];
        record(`排序·${label}`, rows.length > 0,
          `${rows.length} 个｜首条「${String((rows[0] || {}).name || "-")}」`);
      }
      // 发布配置：看平台自己怎么算坑位（也许直接给 maxSlotLimit / 每日上限）
      for (const [label, data] of [
        ["contentType", {contentType: "article"}],
        ["contentType+scene", {contentType: "article", ugcScene: "qn_material_manager"}],
        ["contentType+biz", {contentType: "article", ugcScene: "qn_material_manager",
          bizCode: "s_upload_feeds"}],
        ["contentType+biz+item", {contentType: "article", ugcScene: "qn_material_manager",
          bizCode: "s_upload_feeds", itemId: String(payload.item_id || "1085430147946")}],
      ]) {
        const reply = await mtopCall("mtop.taobao.spongebob.item.material.publish.config", data);
        record(`配置·publish.config（${label}）`, Boolean(reply.ok),
          `ret=${reply.ret || reply.why || "?"}｜${JSON.stringify(reply.data || {}).slice(0, 700)}`);
      }
      // 图是传到「批量导入」那个目录里的（folderId=1194618650965830178），目录参数名也得试
      const dirFolderId = String(payload.folder_id || "1194618650965830178");
      const dirCandidates = [
        ["pictureCategoryId", {bizCode: 30, page: 1, orderBy: "gmtCreate desc",
          pictureCategoryId: dirFolderId}],
        ["dirId", {bizCode: 30, page: 1, orderBy: "gmtCreate desc", dirId: dirFolderId}],
        ["catalogId", {bizCode: 30, page: 1, orderBy: "gmtCreate desc", catalogId: dirFolderId}],
        ["picturePath", {bizCode: 30, page: 1, orderBy: "gmtCreate desc", picturePath: dirFolderId}],
        ["folderId", {bizCode: 30, page: 1, orderBy: "gmtCreate desc", folderId: dirFolderId}],
      ];
      for (const [label, data] of dirCandidates) {
        const reply = await mtopCall("mtop.taobao.picturecenter.console.file.query", data);
        const rows = (reply.data && reply.data.fileModule) || [];
        const names = rows.map((row) => String(row.name || ""));
        const hits = names.filter((name) => /搜推/.test(name));
        record(`目录·${label}`, hits.length > 0,
          `${rows.length} 个｜搜推* ${hits.length} 个｜首条「${names[0] || "-"}」`
          + `${hits.length ? `｜示例 ${hits.slice(0, 3).join("／")}` : ""}`);
      }
      await report(config, item.rpa_id, {state: "ok",
        message: `mtop 探参完成：${found.filter((row) => row.ok).length}/${found.length} 通`,
        facts: {steps, folderId, mtop: found, configs}});
      return;
    }
    const urls = (Array.isArray(payload.image_urls) ? payload.image_urls : []).map(String);
    record("取图", urls.length > 0, urls.length ? urls[0].slice(0, 120) : "任务没带 image_urls");
    const results = [];
    for (const [index, url] of urls.slice(0, 2).entries()) {
      const name = String(payload.file_prefix || "probe") + `-${index + 1}.jpg`;
      try {
        const blob = await fetchImageBlob(url);
        const outcome = await uploadOneImage(blob, name, folderId);
        results.push({name, size: blob.size, ...outcome});
        record(`试传 ${name}`, outcome.ok,
          outcome.ok
            ? `字段「${outcome.field}」成功 → fileId=${outcome.fileId}｜${String(
              (outcome.attempts.find((row) => row.fileId) || {}).text || "").slice(0, 200)}`
            : "6 个字段都没拿到 fileId｜" + outcome.attempts.map((row) => `${
              row.field}:${row.status}:${String(row.text).slice(0, 60)}`).join(" ‖ ").slice(0, 500));
      } catch (error) {
        record(`试传 ${name}`, false, String(error.message || error).slice(0, 200));
      }
    }
    await report(config, item.rpa_id, {
      state: results.some((row) => row.ok) ? "ok" : "failed",
      message: results.some((row) => row.ok)
        ? `上传接口打通：字段「${(results.find((row) => row.ok) || {}).field}」，`
          + `fileId=${(results.find((row) => row.ok) || {}).fileId}`
        : "上传接口没打通（字段名都不对或需要额外鉴权），看 facts.attempts",
      facts: {steps, folderId, results, configs},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", message: `上传接口实验出错：${String(error.message || error).slice(0, 200)}`,
      facts: {steps},
    }).catch(() => {});
  }
}

/** 协议发布：图片空间找图 → 组包 → mtop 发布（全程不开标签页）。
 *
 *  payload: {product_id, title, caption, file_prefix, need?, confirm, topics?}
 *
 *  ⚠️ 图片上传（stream-upload.taobao.com）在 Service Worker 里会被风控拦：
 *     `FAIL_SYS_USER_VALIDATE / RGV587_ERROR::SM:哎哟喂,被挤爆啦`（x5sec 滑块），
 *     所以协议通道只发「已经在图片空间里的图」——图片空间的 file.query 是通的，按文件名把
 *     `<file_prefix>-N.jpg` 找回来即可。光合发布现在也用同一套前缀命名，所以必然能找到。
 */
async function runSoutuiApiPublish(item, config, payload) {
  const steps = [];
  const calls = [];
  const record = (name, ok, detail) => {
    steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 600)});
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, steps: steps.slice(-40)}),
    }).catch(() => {});
  };
  const productId = String(payload.product_id || "");
  const title = String(payload.caption || payload.title || "").slice(0, 1000);
  const shortTitle = String(payload.title || "").slice(0, 40);
  const prefix = String(payload.file_prefix || "");
  const need = Math.max(3, Math.min(9, Number(payload.need) || 4));
  const confirm = payload.confirm !== false;
  try {
    if (!prefix) throw new Error("没带 file_prefix（图片空间里这批图的名字前缀）");
    // ① 图片空间找图：查询参数照页面抓到的（catId=批量导入目录, orderBy=0 新的在前）
    let folderId = String(payload.folder_id || "");
    if (!folderId) {
      const dirs = await mtopCall("mtop.taobao.picturecenter.console.dir.query", {});
      const children = (dirs.data && dirs.data.dirs && dirs.data.dirs.children) || [];
      const hit = children.find((row) => /批量导入/.test(String(row.name || "")))
        || children.find((row) => /素材|图片/.test(String(row.name || ""))) || children[0];
      folderId = String((hit || {}).id || "");
      record("图片空间目录", Boolean(folderId),
        `${folderId || "没找到"}｜可选：${children.map((row) => row.name).join("/").slice(0, 120)}`);
    }
    const base = {catId: folderId || "0", page: 1, orderBy: "0", deleted: 0, status: 0,
      ignoreCat: folderId ? 1 : 0, clientType: 0, type: 1, skipPermissionCheck: false};
    const pickNumber = (name) => {
      const hit = String(name || "").match(
        new RegExp(`${prefix.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}-(\\d+)`));
      return hit ? Number(hit[1]) : 0;
    };
    let files = [];
    for (let page = 1; page <= 4; page += 1) {
      const reply = await mtopCall("mtop.taobao.picturecenter.console.file.query",
        {...base, page});
      const rows = (reply.data && reply.data.fileModule) || [];
      record(`图片空间第 ${page} 页`, rows.length > 0,
        `ret=${reply.ret}｜${rows.length} 个｜命中 ${rows.filter((row) => pickNumber(row.name) > 0).length}`
        + `｜首条「${String((rows[0] || {}).name || "-")}」`);
      files = files.concat(rows);
      if (!rows.length) break;
      if (files.filter((row) => pickNumber(row.name) > 0).length >= need) break;
    }
    // 同一个序号可能有多份副本（重试传过多次）：每个序号只留最新的一份
    const byNumber = new Map();
    for (const row of files) {
      const number = pickNumber(row.name);
      if (!number) continue;
      const previous = byNumber.get(number);
      if (!previous || String(row.gmtCreate || "") > String(previous.gmtCreate || "")) {
        byNumber.set(number, row);
      }
    }
    const named = [...byNumber.keys()].sort((left, right) => left - right)
      .map((number) => byNumber.get(number)).slice(0, need);
    record("按名字命中", named.length >= 3,
      named.length ? named.map((row) => row.name).join("／").slice(0, 220)
        : `图片空间里没找到「${prefix}-*」（前缀不对，或图还没进图片空间）`);
    if (named.length < 3) {
      throw new Error(`图片空间里只找到 ${named.length} 张「${prefix}-*」，不足 3 张`);
    }
    const dims = (row) => {
      const pixel = row.pixel;
      if (typeof pixel === "string" && /^\d+x\d+$/.test(pixel)) {
        const [width, height] = pixel.split("x").map(Number);
        return {width, height};
      }
      if (pixel && typeof pixel === "object") {
        return {width: Number(pixel.width || pixel.w) || 1080,
          height: Number(pixel.height || pixel.h) || 1440};
      }
      return {width: 1080, height: 1440};
    };
    const pics = named.map((row, index) => {
      const size = dims(row);
      return {id: Date.now() + index, width: size.width, height: size.height,
        url: String(row.fullUrl || ""), size: 0,
        fileId: String(row.pictureId || row.id || "")};
    });
    record("图组好", pics.length > 0,
      pics.map((row) => `${row.fileId}(${row.width}×${row.height})`).join(" / ").slice(0, 300));
    // ② 组包（字段照 2026-12-03 抓到的真发布整包；页面的 items[] 还带 title/picUrl/price）
    let itemMeta = {};
    try {
      const detail = await mtopCall("mtop.taobao.pcdetail.data.get",
        {id: String(productId), detail_v: "3.3.2", exParams: "{}"}, {});
      if (detail.ok) {
        const picked = typeof pickItemImages === "function" ? pickItemImages(detail.data) : {};
        const priceHit = JSON.stringify(detail.data || {}).match(
          /"(?:price|priceShow|priceMoney|promotionPrice)"\s*:\s*"?([\d.]+)/);
        let priceText = priceHit ? String(priceHit[1]) : "";
        // pcdetail 给的常是「分」；页面发布包里是元（"929.0"）
        if (priceText && !priceText.includes(".") && priceText.length >= 6) {
          priceText = (Number(priceText) / 100).toFixed(1);
        }
        itemMeta = {title: String(picked.title || "").slice(0, 80),
          picUrl: String((picked.images || [])[0] || "").replace(/^https?:/, ""),
          price: priceText};
      }
      record("商品信息", Boolean(itemMeta.picUrl || itemMeta.price),
        `标题「${String(itemMeta.title).slice(0, 20)}」｜价 ${itemMeta.price || "-"}`
        + `｜主图 ${String(itemMeta.picUrl).slice(0, 60)}`);
    } catch (error) {
      record("商品信息", false, `商品详情没取到：${String(error.message || error).slice(0, 120)}`);
    }
    const request_data = {
      id: "",
      bizCode: "s_upload_feeds",
      requestId: crypto.randomUUID(),
      // 页面发布包里 title/shortTitle 是 **URL 编码**过的（items[].title 保持原文），照抄
      title: encodeURIComponent(title),
      shortTitle: encodeURIComponent(shortTitle),
      contentType: "article",
      ugcScene: "qn_material_manager",
      shareResult: "",
      topics: Array.isArray(payload.topics) ? payload.topics : [],
      items: [{
        title: itemMeta.title || "",
        itemId: productId,
        itemUrl: `https://item.taobao.com/item.htm?id=${productId}`,
        mainRecommend: "true",
        picUrl: itemMeta.picUrl || "",
        recommendItem: "true",
        price: itemMeta.price || "",
        upShelf: "true",
        // 页面发布包里带这两个（已用坑位 / 坑位上限），不带平台可能直接 system_busy
        selfContentCount: String(payload.self_content_count ?? "0"),
        maxSlotLimit: String(payload.max_slot_limit ?? "9"),
      }],
      pics,
    };
    record("组包", true, `pics ${pics.length} 张｜标题 ${shortTitle.length} 字`
      + `｜正文 ${title.length} 字｜商品 ${productId}`);
    if (!confirm) {
      await report(config, item.rpa_id, {state: "ok",
        message: "协议发布自检：图已找齐、包已组好，confirm=false 没有提交",
        facts: {steps, request: request_data}});
      return;
    }
    // 页面在发布前会先开一次「发布会话」（mtop.taobao.media.guang.session.generate），
    // 不让平台认这个会话的话，publish 会直接回 system_busy。
    const session = await mtopCall("mtop.taobao.media.guang.session.generate",
      {request: JSON.stringify({ugcScene: "qn_material_manager"})});
    record("发布会话", Boolean(session.ok),
      `ret=${session.ret || session.why || "?"}｜${JSON.stringify(session.data || {}).slice(0, 200)}`);
    // ③ 发：先在卖家后台页面里用**页面自己的 mtop SDK** 发（它内部会补风控参数），
    //    不行再退回页面内 fetch，最后退回 Service Worker 直发
    const post = await h5apiPost(PUBLISH_API, {request: JSON.stringify(request_data)});
    let reply = null;
    if (payload.via_page !== false) {
      const tab = await findMysellerTab();
      if (!tab) {
        record("页面内 mtop SDK", false, "没有打开着的卖家后台标签页");
      } else {
        const viaSdk = await Promise.race([
          chrome.scripting.executeScript({
            target: {tabId: tab.id}, world: "MAIN",
            args: [PUBLISH_API, JSON.stringify({request: JSON.stringify(request_data)})],
            func: async (api, dataText) => {
              const lib = window.lib || {};
              const mtop = lib.mtop;
              if (!mtop || typeof mtop.request !== "function") {
                return {ok: false, why: `页面没有 lib.mtop（有这些：${
                  Object.keys(window).filter((key) => /mtop|lib/i.test(key)).slice(0, 6).join("/") || "无"}）`};
              }
              try {
                const result = await new Promise((resolve, reject) => {
                  const timer = setTimeout(() => reject(new Error("SDK 20 秒没回")), 20000);
                  mtop.request({
                    api, v: "1.0", type: "originaljson", dataType: "json",
                    data: JSON.parse(dataText), timeout: 15000, ecode: 1, H5Request: true,
                    success: (res) => { clearTimeout(timer); resolve(res); },
                    fail: (err) => { clearTimeout(timer); reject(err); },
                  });
                });
                return {ok: true, text: JSON.stringify(result).slice(0, 6000)};
              } catch (error) {
                return {ok: false,
                  why: String((error && (error.message || error.ret || error.errorMsg)) || error)
                    .slice(0, 300)};
              }
            },
          }),
          new Promise((resolve) => setTimeout(
            () => resolve([{result: {ok: false, why: "页面内 SDK 调用超时（25 秒）"}}]), 25000)),
        ]).catch((error) => [{result: {ok: false,
          why: `注入失败：${String(error.message || error).slice(0, 160)}`}}]);
        const sdkOutcome = (viaSdk || [])[0]?.result || {};
        if (sdkOutcome.text) reply = parseMtopText(sdkOutcome.text);
        record("页面内 mtop SDK", Boolean(reply && reply.ok),
          `ret=${(reply && reply.ret) || sdkOutcome.why || "?"}`
          + `｜${String(sdkOutcome.text || sdkOutcome.why || "").slice(0, 240)}`);
      }
    }
    if ((!reply || !reply.ok) && payload.via_page !== false) {
      const tab = await findMysellerTab();
      if (tab) {
        const injected = await chrome.scripting.executeScript({
          target: {tabId: tab.id}, world: "MAIN", args: [post.url, post.body],
          func: async (targetUrl, payloadBody) => {
            try {
              const response = await fetch(targetUrl, {
                method: "POST",
                credentials: "include",
                headers: {"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
                body: payloadBody,
              });
              const text = await response.text();
              return {ok: response.ok, status: response.status, text: text.slice(0, 6000)};
            } catch (error) {
              return {ok: false, status: 0, text: `fetch 失败：${String(error && error.message || error)}`};
            }
          },
        }).catch((error) => [{result: {ok: false, status: 0,
          text: `注入失败：${String(error.message || error).slice(0, 160)}`}}]);
        const outcome = (injected || [])[0]?.result || {};
        const pageReply = parseMtopText(outcome.text);
        record("页面内 fetch", Boolean(pageReply.ok),
          `HTTP ${outcome.status}｜ret=${pageReply.ret || pageReply.why || "?"}`
          + `｜${String(outcome.text || "").slice(0, 260)}`);
        if (!reply || (!reply.ok && pageReply.ok)) reply = pageReply;
      }
    }
    if (!reply || !reply.ok) {
      const fallback = await mtopCall(PUBLISH_API, {request: JSON.stringify(request_data)});
      record("SW 直发", Boolean(fallback.ok), `ret=${fallback.ret || fallback.why || "?"}`);
      if (!reply || (!reply.ok && fallback.ok)) {
        reply = {ok: fallback.ok, ret: fallback.ret, data: fallback.data,
          why: fallback.why, via: "sw"};
      } else if (!reply.ret) {
        reply = fallback;
      }
    }
    calls.push({api: PUBLISH_API, ret: reply.ret, data: reply.data});
    const contentId = (reply.data && reply.data.contentId) || "";
    record("mtop 发布", Boolean(contentId),
      `ret=${reply.ret || reply.why || "?"}｜contentId=${contentId || "-"}`
      + `｜${JSON.stringify(reply.data || {}).slice(0, 200)}`);
    await report(config, item.rpa_id, {
      state: contentId ? "ok" : "failed",
      message: contentId
        ? `协议发布成功：contentId=${contentId}（商品 ${productId}，${pics.length} 张图，没开标签页）`
        : `协议发布失败：${reply.ret || reply.why || "平台没返回 contentId"}`,
      facts: {steps, calls, request: request_data, contentId},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", message: `协议发布出错：${String(error.message || error).slice(0, 220)}`,
      facts: {steps, calls},
    }).catch(() => {});
  }
}

async function runSoutuiRecord(item, config, payload) {
  /** 录制搜推素材页的平台接口：窗口期内不点任何东西，只观察网络。
   *
   *  入口页面：myseller.taobao.com/home.htm/material-center/material-management?tab=recommend
   *  典型候选接口：mtop.taobao.*material* / *publish* / *upload* / /api/material/…
   */
  const url = String(payload.url
    || "https://myseller.taobao.com/home.htm/material-center/material-management?tab=recommend");
  const seconds = Math.max(30, Math.min(300, Number(payload.seconds) || 90));
  const calls = [];
  const steps = [];
  const record = (name, ok, detail) => {
    steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 300)});
  };
  let tabId = 0;
  let attached = false;
  const onEvent = (source, method, params) => {
    if (source.tabId !== tabId) return;
    if (method !== "Network.requestWillBeSent") return;
    const request = params.request || {};
    const requestUrl = String(request.url || "");
    if (/mmstat|alicdn|\.png|\.jpg|\.jpeg|\.webp|\.js$|\.css|\.woff/.test(requestUrl)) return;
    if (!/mtop|h5api|myseller\.taobao|qn\.taobao|material|upload|publish|sucai/i.test(requestUrl)) return;
    let api = "";
    try {
      api = new URL(requestUrl).searchParams.get("api") || "";
    } catch (error) {
      api = "";
    }
    if (calls.length < 300) {
      // data 参数单独解出来存全：URL 只留 500 字会被截断，condition 这些关键参数就看不见了
      let dataParam = "";
      try {
        const raw = new URL(requestUrl).searchParams.get("data");
        if (raw) dataParam = raw.slice(0, 4000);
      } catch (error) { dataParam = ""; }
      calls.push({
        api: api || "",
        method: request.method || "GET",
        url: requestUrl.slice(0, 500),
        data: dataParam,
        body: String(request.postData || "").slice(0, 3000),
        at: new Date().toISOString(),
      });
    }
  };
  try {
    const tab = await ensureTab(url);
    tabId = tab.id;
    await waitForTab(tabId, 45000).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 3500));
    try {
      await chrome.debugger.attach({tabId}, "1.3");
      attached = true;
      await chrome.debugger.sendCommand({tabId}, "Network.enable", {}).catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Page.enable", {}).catch(() => {});
      chrome.debugger.onEvent.addListener(onEvent);
      await chrome.windows.update(tab.windowId, {focused: true}).catch(() => {});
      await chrome.tabs.update(tabId, {active: true}).catch(() => {});
      record("录制通道", true, `已 attach，开录 ${seconds} 秒`);
    } catch (error) {
      record("录制通道", false, String(error.message || error).slice(0, 120));
    }
    // 边录边滚动到「素材管理列表」，避免运营找不到发布入口
    for (let step = 0; step < 3; step += 1) {
      await chrome.scripting.executeScript({
        target: {tabId},
        func: () => window.scrollBy(0, 600),
      }).catch(() => {});
      await new Promise((resolve) => setTimeout(resolve, 1200));
    }
    await new Promise((resolve) => setTimeout(resolve, seconds * 1000));
    record("录制结束", calls.length > 0, `抓到 ${calls.length} 条候选调用`);
    const interesting = calls.filter((row) => /material|upload|publish|sucai|video/i.test(row.url));
    await report(config, item.rpa_id, {
      state: "ok",
      message: `搜推素材接口录制：${calls.length} 条（相关 ${interesting.length} 条）`,
      facts: {steps, seconds, calls: calls.slice(0, 120), interesting: interesting.slice(0, 60)},
    });
  } catch (error) {
    try {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "soutui_record_error",
        message: `录制失败：${String(error.message || error).slice(0, 200)}`,
        facts: {steps, calls},
      });
    } catch (inner) { /* 忽略 */ }
  } finally {
    chrome.debugger.onEvent.removeListener(onEvent);
    if (attached) {
      try { await chrome.debugger.detach({tabId}); } catch (error) { /* 已断开 */ }
    }
  }
}


async function runSoutuiDelete(item, config, payload) {
  /** 2026-12-25：删掉一篇已发布的搜推图文。
   *  contentId 由中台传过来（新发布成功时从发布响应里记下的 soutui_content_id）；
   *  接口来自运营手动点「删除」的抓包：
   *    mtop.taobao.spongebob.item.material.delete {contentId: 830025828676728, contentType: "article"}
   */
  const steps = [];
  const record = (name, ok, detail) => steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 300)});
  try {
    const contentId = String(payload.content_id || "").trim();
    if (!/^\d{10,20}$/.test(contentId)) throw new Error("没有 contentId（旧发布没记，不处理）");
    const reply = await mtopCall("mtop.taobao.spongebob.item.material.delete",
      {contentId: Number(contentId), contentType: "article"},
      {version: "1.0", flags: false, ttid: "11320@taobao_WEB_9.9.99", syncCookie: true});
    record("删除", Boolean(reply.ok),
      `ret=${reply.ret || reply.why || "?"}｜${JSON.stringify(reply.data || {}).slice(0, 200)}`);
    if (!reply.ok) throw new Error(`平台返回：${reply.ret || reply.why || "未知"}`);
    await report(config, item.rpa_id, {state: "ok",
      message: `搜推素材已删除：contentId=${contentId}`,
      facts: {content_id: contentId, steps}});
  } catch (error) {
    await report(config, item.rpa_id, {state: "failed", error_type: "soutui_delete_error",
      message: `删搜推帖失败：${String(error.message || error).slice(0, 200)}`, facts: {steps}});
  }
}

async function runSoutuiEditProbe(item, config, payload) {
  /** 2026-12-25 v2：抓「⋮ → 编辑 → 删一张图 → 确认」的完整请求体 + 关键响应。
   *  v1 把 postData 截在 2000 字：material.edit 的 request JSON 只看了开头 391 字（见到 items 就断了）。
   *  这里对 material.edit 保留完整 postData（<=20000），并抓 item.list / material.get 的响应片段（<=2500）
   *  用来回答「这条搜推内容对应中台哪一篇（contentId 怎么找）」。
   */
  const seconds = Math.max(30, Math.min(600, Number(payload.seconds) || 300));
  const calls = [];
  const steps = [];
  const record = (name, ok, detail) => {
    steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 300)});
  };
  let tabId = 0;
  let attached = false;
  const byId = new Map();
  const NOISE = /duplicate\.get|aigc\.pic\.detect|getusersimple|getUserSimple|user\.userinfo|\.png|\.jpg|\.jpeg|\.webp|\.js$|\.css|\.woff|mmstat/i;
  const onEvent = (source, method, params) => {
    if (source.tabId !== tabId) return;
    if (method === "Network.requestWillBeSent") {
      const request = params.request || {};
      const requestUrl = String(request.url || "");
      if (!/h5api|mtop/i.test(requestUrl) || /\.js(\?|$)/.test(requestUrl)) return;
      let api = "";
      let data = "";
      try {
        const u = new URL(requestUrl);
        api = u.searchParams.get("api") || "";
        data = u.searchParams.get("data") || "";
      } catch (error) { api = ""; }
      if (NOISE.test(api)) return;
      const full = /item\.material\.edit$/i.test(api);
      if (calls.length < 50) {
        const call = {
          api: api || requestUrl.slice(0, 160),
          method: request.method || "GET",
          data: String(data || "").slice(0, full ? 20000 : 300),
          postData: full ? String(request.postData || "").slice(0, 20000) : "",
          at: new Date().toISOString(),
        };
        calls.push(call);
        byId.set(params.requestId, call);
      }
      return;
    }
    if (method === "Network.loadingFinished") {
      const call = byId.get(params.requestId);
      if (call && /feeds\.material\.item\.list|item\.material\.get|item\.material\.edit/i.test(call.api)) {
        chrome.debugger.sendCommand({tabId}, "Network.getResponseBody", {requestId: params.requestId})
          .then((r) => { call.response = String((r && r.body) || "").slice(0, 2500); })
          .catch(() => {});
      }
    }
  };
  try {
    const tabs = await chrome.tabs.query({});
    const tab = tabs.find((one) => one.url && /myseller\.taobao\.com\/home\.htm\/material-center/.test(one.url));
    if (!tab) throw new Error("没找到已打开的素材管理页：先打开 素材中心「搜推素材」列表");
    tabId = tab.id;
    await chrome.tabs.update(tabId, {active: true}).catch(() => {});
    await chrome.windows.update(tab.windowId, {focused: true}).catch(() => {});
    await chrome.debugger.attach({tabId}, "1.3");
    attached = true;
    await chrome.debugger.sendCommand({tabId}, "Network.enable", {});
    chrome.debugger.onEvent.addListener(onEvent);
    record("录制通道", true, `已 attach，开录 ${seconds} 秒（edit 留完整请求体，抓 list/get 响应片段）`);
    await new Promise((resolve) => setTimeout(resolve, seconds * 1000));
    await new Promise((resolve) => setTimeout(resolve, 1500));
    record("录制结束", calls.length > 0, `抓到 ${calls.length} 条（已去掉加载噪声）`);
    await report(config, item.rpa_id, {
      state: "ok",
      message: `编辑流程抓包 v2：${calls.length} 条`,
      facts: {steps, seconds, calls},
    });
  } catch (error) {
    try {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "soutui_edit_probe_error",
        message: `编辑流程抓包失败：${String(error.message || error).slice(0, 200)}`,
        facts: {steps, calls},
      });
    } catch (inner) { /* ignore */ }
  } finally {
    chrome.debugger.onEvent.removeListener(onEvent);
    if (attached) {
      try { await chrome.debugger.detach({tabId}); } catch (error) { /* 已断开 */ }
    }
  }
}

async function runSoutuiPublish(item, config, payload) {
  /** 搜推素材位发布（v2）：滚到列表 → 真鼠标点「发布素材」→ 抓包 → 塞视频 → 可选提交。 */
  const url = String(payload.url
    || "https://myseller.taobao.com/home.htm/material-center/material-management?tab=recommend");
  const productId = String(payload.product_id || "");
  const videoPath = String(payload.video_path || "");
  const confirm = Boolean(payload.confirm);
  const steps = [];
  const calls = [];
  const record = (name, ok, detail) => {
    steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 400)});
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, steps: steps.slice(-40)}),
    }).catch(() => {});
  };
  let tabId = 0;
  let attached = false;
  const chooserWaiters = [];
  const onEvent = (source, method, params) => {
    if (source.tabId !== tabId) return;
    if (method === "Page.fileChooserOpened") {
      for (const waiter of chooserWaiters.splice(0)) waiter(params);
      return;
    }
    if (method !== "Network.requestWillBeSent") return;
    const request = params.request || {};
    const requestUrl = String(request.url || "");
    if (/mmstat|alicdn|\.png|\.jpg|\.jpeg|\.webp|\.js$|\.css|\.woff/.test(requestUrl)) return;
    if (!/mtop|h5api|material|upload|publish|sucai|video/i.test(requestUrl)) return;
    let api = "";
    try { api = new URL(requestUrl).searchParams.get("api") || ""; } catch { api = ""; }
    if (calls.length < 200) {
      calls.push({api, method: request.method || "GET", url: requestUrl.slice(0, 420),
        body: String(request.postData || "").slice(0, 1200)});
    }
  };
  const runInPage = async (func, args = []) => chrome.scripting.executeScript(
    {target: {tabId}, args, func}
  ).then((rows) => (rows || [])[0]?.result).catch(() => null);
  const mouseClick = async (x, y) => {
    const base = {x, y, button: "left", clickCount: 1};
    await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
      {type: "mouseMoved", x, y}).catch(() => {});
    await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
      {type: "mousePressed", ...base}).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 90));
    await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
      {type: "mouseReleased", ...base}).catch(() => {});
  };
  try {
    const tab = await ensureTab(url);
    tabId = tab.id;
    await waitForTab(tabId, 45000).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 4000));
    chrome.debugger.onEvent.addListener(onEvent);
    try {
      await chrome.debugger.attach({tabId}, "1.3");
      attached = true;
      await chrome.debugger.sendCommand({tabId}, "Page.enable", {}).catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Network.enable", {}).catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Page.setInterceptFileChooserDialog",
        {enabled: true}).catch(() => {});
      await chrome.windows.update(tab.windowId, {focused: true}).catch(() => {});
      await chrome.tabs.update(tabId, {active: true}).catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Page.bringToFront", {}).catch(() => {});
      record("调试通道", true, "attach + Network.enable + 拦截文件框");
    } catch (error) {
      record("调试通道", false, String(error.message || error).slice(0, 120));
    }

    // ① 滚到「素材管理列表」并确认商品在列表里
    const list = await runInPage((pid) => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ");
      const pick = [...document.querySelectorAll("div, section, h2, h3, span")]
        .filter((node) => /素材管理列表/.test(textOf(node)))
        .pop();
      if (pick) pick.scrollIntoView({block: "start"});
      window.scrollBy(0, 120);
      const rows = [...document.querySelectorAll("tr, [role='row'], [class*='table-row'], [class*='SingleRow'], [class*='Row']")]
        .filter((node) => node.getBoundingClientRect().width > 200);
      const hit = rows.find((node) => textOf(node).includes(pid));
      if (hit) hit.scrollIntoView({block: "center"});
      const body = document.body.innerText || "";
      return {scrolled: Boolean(pick), found: Boolean(hit),
        scrollY: Math.round(window.scrollY), publishText: /发布素材/.test(body)};
    }, [productId]);
    record("滚动到素材列表", Boolean(list?.scrolled), JSON.stringify(list || {}).slice(0, 200));

    // ② 真鼠标点「发布素材」
    const button = await runInPage(() => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ");
      const visible = (node) => {
        const rect = node.getBoundingClientRect();
        return rect.width > 2 && rect.height > 2 && rect.top > 0 && rect.top < window.innerHeight;
      };
      const nodes = [...document.querySelectorAll("button")]
        .filter(visible)
        .filter((node) => textOf(node).trim() === "发布素材");
      if (!nodes.length) return null;
      const node = nodes[nodes.length - 1];
      const rect = node.getBoundingClientRect();
      return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
    });
    let opened = false;
    if (button && attached) {
      await mouseClick(button.x, button.y);
      opened = true;
      await new Promise((resolve) => setTimeout(resolve, 3500));
    }
    const afterClick = await runInPage(() => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ");
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const modal = [...document.querySelectorAll("[class*='modal'], [class*='Modal'], [class*='dialog'], [class*='Dialog'], [class*='drawer'], [class*='Drawer']")]
        .filter(visible)
        .find((node) => /上传|选择|素材|商品/.test(textOf(node)));
      return {
        modal: Boolean(modal),
        modalText: modal ? textOf(modal).slice(0, 300) : "",
        inputs: [...document.querySelectorAll('input[type="file"]')].length,
        uploads: [...document.querySelectorAll("button, [class*='upload'], [class*='Upload'], label")]
          .filter(visible)
          .map((node) => textOf(node).slice(0, 16))
          .filter((text) => /上传|选择|点击/.test(text))
          .slice(0, 10),
        pageTail: textOf(document.body).slice(-200),
        modalHtml: modal ? String(modal.outerHTML || "").replace(/\s+/g, " ").slice(0, 4000) : "",
        allButtons: [...document.querySelectorAll("button")]
          .filter(visible)
          .map((node) => {
            const rect = node.getBoundingClientRect();
            return `${textOf(node).slice(0, 12)}@${Math.round(rect.left + rect.width / 2)},`
              + `${Math.round(rect.top + rect.height / 2)}`;
          })
          .filter((text) => text && !/第\d|上一页|下一页/.test(text))
          .slice(0, 40),
      };
    }) || {};
    record("点发布素材", Boolean(opened),
      `modal=${afterClick.modal}｜fileInput=${afterClick.inputs}｜`
      + `上传类按钮：${(afterClick.uploads || []).join(" / ")}`);
    if (afterClick.modalText) record("弹层内容", true, afterClick.modalText);
    if ((afterClick.allButtons || []).length) {
      record("弹层按钮", true, afterClick.allButtons.join(" / "));
    }

    // ③ 找上传入口并塞视频
    let uploaded = false;
    if (videoPath) {
      const chooser = new Promise((resolve) => chooserWaiters.push(resolve));
      const clicked = await runInPage(() => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ");
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const node = [...document.querySelectorAll("button, div, span, label, [class*='upload'], [class*='Upload']")]
          .filter(visible)
          .filter((item) => /上传视频|上传素材|点击上传|本地上传|选择视频|上传文件/.test(textOf(item)))
          .sort((left, right) => left.getBoundingClientRect().width * left.getBoundingClientRect().height
            - right.getBoundingClientRect().width * right.getBoundingClientRect().height)[0];
        if (!node) return false;
        node.scrollIntoView({block: "center"});
        node.click();
        return true;
      });
      const params = clicked ? await Promise.race([chooser,
        new Promise((resolve) => setTimeout(resolve, 7000))]) : null;
      if (params?.backendNodeId) {
        await chrome.debugger.sendCommand({tabId}, "DOM.setFileInputFiles",
          {files: [videoPath], backendNodeId: params.backendNodeId}).catch(() => {});
        uploaded = true;
        await new Promise((resolve) => setTimeout(resolve, 9000));
      }
      record("上传视频", uploaded,
        uploaded ? String(videoPath).split("\\").pop()
          : (clicked ? "点了上传入口但没弹文件框" : "没找到上传入口"));
    }

    // ④ 提交（只有 confirm 才点）
    let submitted = false;
    if (confirm && uploaded) {
      submitted = await runInPage(() => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ");
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const node = [...document.querySelectorAll("button")]
          .filter(visible)
          .filter((item) => /^(确定|提交|发布)$/.test(textOf(item).trim()))
          .pop();
        if (!node) return false;
        node.click();
        return true;
      }) || false;
      await new Promise((resolve) => setTimeout(resolve, 5000));
      record("提交", submitted, submitted ? "已点提交" : "没找到提交按钮");
    }
    const shots = await snapShot(config, {tabId}, "soutui-publish");
    await report(config, item.rpa_id, {
      state: uploaded ? "ok" : (calls.length ? "needs_review" : "failed"),
      message: uploaded
        ? (submitted ? "搜推素材：视频已上传并提交" : "搜推素材：视频已上传（未提交）")
        : `搜推素材：没走完上传；抓到 ${calls.length} 条接口`,
      facts: {steps, calls: calls.slice(0, 120), afterClick, uploaded, submitted, shots,
        tab_url: await chrome.tabs.get(tabId).then((row) => String(row?.url || "")).catch(() => "")},
    });
  } catch (error) {
    try {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "soutui_error",
        message: `搜推素材流程出错：${String(error.message || error).slice(0, 200)}`,
        facts: {steps, calls},
      });
    } catch (inner) { /* 忽略 */ }
  } finally {
    chrome.debugger.onEvent.removeListener(onEvent);
    if (attached) {
      try { await chrome.debugger.detach({tabId}); } catch (error) { /* 已断开 */ }
    }
  }
}


async function runGeminiVideo(item, config, payload) {
  /** Gemini 网页生成视频：点「+」→「上传文件」塞首帧 → 填提示词 → 发送 → 等出片 → 下载。
   *
   *  实测 UI（2026-12-01）：composer 左侧「+」会弹出菜单
   *    [上传文件 / 从云端硬盘添加 / 更多上传选项 ▸ / 在 Google 上搜索 / 制作图片 / 制作视频 …]
   *  点「上传文件」才弹文件选择框；出片后视频右下角有下载箭头（会触发保存对话框，
   *  所以必须先 Page.setDownloadBehavior 把下载目录钉死）。
   */
  const url = String(payload.conversation_url || payload.url
    || "https://gemini.google.com/app");
  const prompt = String(payload.prompt || "镜头缓慢推近，衣料自然摆动，光线自然");
  const imagePath = String(payload.image_path || "");
  const maxMinutes = Math.max(2, Math.min(15, Number(payload.timeout_min) || 8));
  const downloadDir = String(payload.download_dir || "");
  const steps = [];
  const record = (name, ok, detail) => {
    steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 400)});
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, steps: steps.slice(-40)}),
    }).catch(() => {});
  };
  let tabId = 0;
  let attached = false;
  const chooserWaiters = [];
  const onEvent = (source, method, params) => {
    if (source.tabId !== tabId) return;
    if (method === "Page.fileChooserOpened") {
      for (const waiter of chooserWaiters.splice(0)) waiter(params);
    }
  };
  const mouseClick = async (x, y) => {
    const base = {x, y, button: "left", clickCount: 1};
    await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
      {type: "mouseMoved", x, y}).catch(() => {});
    await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
      {type: "mousePressed", ...base}).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 90));
    await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
      {type: "mouseReleased", ...base}).catch(() => {});
  };
  const runInPage = async (func, args = []) => chrome.scripting.executeScript(
    {target: {tabId}, args, func}
  ).then((rows) => (rows || [])[0]?.result).catch(() => null);
  try {
    // 复用已经开着的 Gemini 标签页（同一个对话框），没有才开新的
    let tab = null;
    try {
      const existing = await chrome.tabs.query({url: "https://gemini.google.com/*"});
      const usable = (existing || []).filter((row) => row.id && /\/app/.test(String(row.url || "")));
      if (usable.length) {
        tab = usable[0];
        await chrome.tabs.update(tab.id, {active: true}).catch(() => {});
        record("复用已有对话框", true, String(tab.url || "").slice(0, 80));
      }
    } catch (error) { /* 忽略 */ }
    if (!tab) tab = await ensureTab(url);
    tabId = tab.id;
    if (tab.status && tab.status !== "complete") await waitForTab(tabId, 45000).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 3500));
    record("打开 Gemini", true, url);
    chrome.debugger.onEvent.addListener(onEvent);
    try {
      await chrome.debugger.attach({tabId}, "1.3");
      attached = true;
      await chrome.debugger.sendCommand({tabId}, "Page.enable").catch(() => {});
      await chrome.windows.update(tab.windowId, {focused: true}).catch(() => {});
      await chrome.tabs.update(tabId, {active: true}).catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
      // 下载目录钉死：不钉的话点下载会弹「另存为」对话框，自动化点不了
      if (downloadDir) {
        await chrome.debugger.sendCommand({tabId}, "Page.setDownloadBehavior",
          {behavior: "allow", downloadPath: downloadDir}).catch(() => {});
      }
      record("调试通道", true, `已 attach${downloadDir ? "，下载目录已钉死" : ""}`);
    } catch (error) {
      record("调试通道", false, String(error.message || error).slice(0, 120));
    }

    const state = await runInPage(() => {
      const body = (document.body.innerText || "").replace(/\s+/g, " ");
      return {
        loggedIn: !/登录即可保存/.test(body) && !/(^| )登录( |$)/.test(body),
        composer: Boolean(document.querySelector(
          'rich-textarea div[contenteditable="true"], div[contenteditable="true"][role="textbox"],'
          + ' textarea[placeholder], .ql-editor[contenteditable="true"]')),
        sample: body.slice(0, 160),
      };
    }) || {};
    record("登录与输入框", Boolean(state.loggedIn && state.composer),
      `loggedIn=${state.loggedIn}｜composer=${state.composer}｜${String(state.sample || "").slice(0, 80)}`);
    if (!state.loggedIn) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "gemini_not_logged_in",
        message: "Gemini 未登录：请先在集团店浏览器里登录 Gemini 再重试",
        facts: {steps, sample: state.sample},
      });
      return;
    }


    // ① 上传图片：中台已把图放进 Windows 剪贴板，这里用 CDP 发**真实** Ctrl+V
    //    （伪造的 paste 事件 isTrusted=false，Gemini 会忽略，所以必须用可信按键）
    let uploaded = false;
    if (imagePath) {
      const focusBox = await runInPage(() => {
        const box = document.querySelector('rich-textarea div[contenteditable="true"]')
          || document.querySelector('div[contenteditable="true"][role="textbox"]')
          || document.querySelector("div.xap-uploader-dropzone");
        if (!box) return false;
        box.focus();
        const range = document.createRange();
        range.selectNodeContents(box);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        return true;
      });
      record("聚焦输入区", Boolean(focusBox), focusBox ? "已聚焦并选中" : "找不到输入区");
      if (focusBox && attached) {
        for (const type of ["keyDown", "keyUp"]) {
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
            {type, key: "v", code: "KeyV", windowsVirtualKeyCode: 86, nativeVirtualKeyCode: 86,
             modifiers: 2}).catch(() => {});
        }
        record("粘贴图片", true, "已发 Ctrl+V（真实按键）");
        // 等缩略图出现 + 上传完成
        for (let attempt = 0; attempt < 14; attempt += 1) {
          await new Promise((resolve) => setTimeout(resolve, 1500));
          const chip = await runInPage(() => {
            const box = document.querySelector("div.xap-uploader-dropzone")
              || document.querySelector("rich-textarea")?.closest("div");
            const images = [...document.querySelectorAll("img")].filter((node) => {
              const rect = node.getBoundingClientRect();
              if (rect.width < 16 || rect.width > 260) return false;
              return box ? box.contains(node) : false;
            });
            const body = document.body.innerText || "";
            return {chips: images.length, uploading: /正在上传|上传中/.test(body)};
          }) || {};
          if (chip.chips > 0 && !chip.uploading) {
            uploaded = true;
            break;
          }
        }
        record("图片已就位", uploaded, uploaded ? "输入区已出现缩略图" : "等缩略图超时（剪贴板可能被覆盖）");
      }
    }

    // 没图就别发了：Gemini 只会回「请上传图片」，白等 8 分钟
    if (imagePath && !uploaded) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "gemini_image_not_uploaded",
        message: "图片没粘进 Gemini（剪贴板可能被别的程序覆盖），已中止，未发送提示词",
        facts: {steps},
      });
      return;
    }

    // ①-b 兜底：粘贴不行就走「+ → 上传文件」的文件选择框
    if (imagePath && !uploaded) {
      const plus = await runInPage(() => {
        const composer = document.querySelector("div.xap-uploader-dropzone")
          || document.querySelector("rich-textarea")?.closest("div");
        if (!composer) return null;
        const buttons = [...composer.querySelectorAll('button, [role="button"]')]
          .filter((node) => node.getBoundingClientRect().width > 8);
        if (!buttons.length) return null;
        buttons.sort((left, right) => left.getBoundingClientRect().left - right.getBoundingClientRect().left);
        const node = buttons[0];
        const rect = node.getBoundingClientRect();
        return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
          label: `${node.getAttribute("aria-label") || ""}|${(node.innerText || "").slice(0, 12)}`};
      });
      record("点开「+」", Boolean(plus), plus ? `(${plus.x},${plus.y}) ${plus.label}` : "没找到 composer 里的按钮");
      if (plus && attached) {
        await mouseClick(plus.x, plus.y);
        await new Promise((resolve) => setTimeout(resolve, 1500));
        const items = await runInPage(() => [...document.querySelectorAll("button, [role='menuitem'], li, div, span")]
          .filter((node) => node.getBoundingClientRect().width > 2)
          .map((node) => (node.innerText || "").replace(/\s+/g, " ").trim())
          .filter((text) => text && text.length <= 12)
          .slice(0, 30));
        record("菜单项", true, (items || []).join(" / ").slice(0, 200));
        // 点「上传文件」
        const uploadItem = await runInPage(() => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const nodes = [...document.querySelectorAll("button, [role='menuitem'], li, div, span")]
            .filter((node) => node.getBoundingClientRect().width > 2)
            .filter((node) => /上传文件|Upload file/i.test(textOf(node)));
          if (!nodes.length) return null;
          nodes.sort((left, right) => left.getBoundingClientRect().width
            * left.getBoundingClientRect().height - right.getBoundingClientRect().width
            * right.getBoundingClientRect().height);
          const node = nodes[0];
          const rect = node.getBoundingClientRect();
          return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
            text: textOf(node).slice(0, 16)};
        });
        if (!uploadItem) {
          // 菜单可能还在动画里：等 2 秒再点一次「+」
          await new Promise((resolve) => setTimeout(resolve, 2000));
          if (attached) await mouseClick(plus.x, plus.y);
          await new Promise((resolve) => setTimeout(resolve, 2500));
        }
        if (uploadItem) {
          const chooser = new Promise((resolve) => chooserWaiters.push(resolve));
          if (attached) await mouseClick(uploadItem.x, uploadItem.y);
          else await runInPage(() => {
            const node = [...document.querySelectorAll("button, [role='menuitem'], li, div, span")]
              .find((item) => /上传文件/.test((item.innerText || "")));
            if (node) node.click();
          });
          const params = await Promise.race([chooser,
            new Promise((resolve) => setTimeout(() => resolve(null), 6000))]);
          if (params?.backendNodeId) {
            await chrome.debugger.sendCommand({tabId}, "DOM.setFileInputFiles",
              {files: [imagePath], backendNodeId: params.backendNodeId}).catch(() => {});
            uploaded = true;
            // 等缩略图出现在 composer 里
            for (let attempt = 0; attempt < 12; attempt += 1) {
              await new Promise((resolve) => setTimeout(resolve, 1500));
              const chip = await runInPage(() => {
                const box = document.querySelector("div.xap-uploader-dropzone");
                const images = [...document.querySelectorAll("img")].filter((node) => {
                  const rect = node.getBoundingClientRect();
                  return rect.width > 20 && rect.width < 200 && (!box || box.contains(node));
                });
                return {chips: images.length,
                  uploading: /正在上传|上传中/.test(document.body.innerText || "")};
              }) || {};
              if (chip.chips > 0 && !chip.uploading) break;
            }
            record("上传首帧", true, `${String(imagePath).split("\\").pop()}（${uploadItem.text}）`);
          } else {
            record("上传首帧", false, "点了「上传文件」但没弹出文件选择框");
          }
        } else {
          record("上传首帧", false, "菜单里没找到「上传文件」");
        }
      }
    }

    // ② 填提示词
    const typed = await runInPage((text) => {
      const box = document.querySelector(
        'rich-textarea div[contenteditable="true"], div[contenteditable="true"][role="textbox"],'
        + ' textarea[placeholder], .ql-editor[contenteditable="true"]');
      if (!box) return {ok: false, error: "没有输入框"};
      box.focus();
      if (box.tagName.toLowerCase() === "textarea") {
        const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set;
        if (setter) setter.call(box, text); else box.value = text;
        box.dispatchEvent(new Event("input", {bubbles: true}));
      } else {
        document.execCommand("insertText", false, text);
        box.dispatchEvent(new Event("input", {bubbles: true}));
      }
      return {ok: true, value: (box.innerText || box.value || "").slice(0, 60)};
    }, [prompt]) || {ok: false};
    record("填提示词", Boolean(typed.ok), typed.value || typed.error || "");
    await new Promise((resolve) => setTimeout(resolve, 900));

    // ③ 发送
    const sent = await runInPage(() => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ");
      const button = [...document.querySelectorAll("button")]
        .filter((node) => node.getBoundingClientRect().width > 2)
        .find((node) => /发送|Send/i.test(`${node.getAttribute("aria-label") || ""} ${textOf(node)}`));
      if (!button) return false;
      button.click();
      return true;
    });
    if (!sent && attached) {
      await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
        {type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13}).catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Input.dispatchKeyEvent",
        {type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13}).catch(() => {});
    }
    record("发送", true, sent ? "点了「发送」" : "按了回车");
    await new Promise((resolve) => setTimeout(resolve, 8000));

    // ④ 等出片：video 元素 / 「你的视频已准备就绪」/「下载」按钮，任一出现即算
    let evidence = null;
    const deadline = Date.now() + maxMinutes * 60000;
    while (Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, 8000));
      const probe = await runInPage(() => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ");
        const body = textOf(document.body);
        const videos = [...document.querySelectorAll("video")].filter(
          (node) => node.getBoundingClientRect().width > 80);
        const ready = /已准备就绪|视频已生成|Your video is ready/i.test(body);
        const blacklisted = /不符合|无法|不支持|安全|抱歉/.test(body);
        // 「下载应用」在侧栏、封面图下载也不是视频，都不能当出片证据
        const inMain = (node) => !node.closest("nav, aside, header, [role='navigation']");
        const videoDownload = [...document.querySelectorAll("button, [role='button']")]
          .filter((node) => node.getBoundingClientRect().width > 2)
          .filter(inMain)
          .filter((node) => {
            const label = `${node.getAttribute("aria-label") || ""} ${node.getAttribute("title") || ""} ${textOf(node)}`;
            if (/下载应用|Download app/i.test(label)) return false;
            return /视频|video/i.test(label) && /下载|download/i.test(label);
          });
        return {videos: videos.length, ready, blacklisted,
          download: videoDownload.length > 0, tail: body.slice(-160)};
      }) || {};
      const ok = Boolean(probe.videos || probe.ready);
      record("等待出片", ok, `videos=${probe.videos}｜ready=${probe.ready}｜video下载=${probe.download}`);
      if (ok) {
        evidence = probe;
        break;
      }
      if (probe.blacklisted) {
        evidence = null;
        record("出片被拒", false, String(probe.tail).slice(0, 160));
        break;
      }
    }

    // ⑤ 下载
    let clicked = false;
    if (evidence) {
      await new Promise((resolve) => setTimeout(resolve, 2500));
      const target = await runInPage(() => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ");
        const inMain = (node) => !node.closest("nav, aside, header, [role='navigation']");
        const nodes = [...document.querySelectorAll("button, [role='button']")]
          .filter((node) => node.getBoundingClientRect().width > 2)
          .filter(inMain)
          .filter((node) => {
            const label = `${node.getAttribute("aria-label") || ""} ${node.getAttribute("title") || ""} ${textOf(node)}`;
            if (/下载应用|Download app/i.test(label)) return false;
            if (!/下载|Download/i.test(label)) return false;
            // 有「视频」字样的优先（Gemini 的视频卡片带"下载视频"），没有就退回普通下载
            return true;
          })
          .sort((left, right) => {
            const labelOf = (node) => `${node.getAttribute("aria-label") || ""} ${textOf(node)}`;
            const score = (node) => (/视频|video/i.test(labelOf(node)) ? 0 : 1);
            return score(left) - score(right);
          });
        if (!nodes.length) return null;
        const rect = nodes[nodes.length - 1].getBoundingClientRect();
        return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
      });
      if (target && attached) {
        await mouseClick(target.x, target.y);
        clicked = true;
      } else {
        clicked = await runInPage(() => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ");
          const node = [...document.querySelectorAll("button, [role='button']")]
            .filter((item) => item.getBoundingClientRect().width > 2)
            .find((item) => /下载|Download/i.test(
              `${item.getAttribute("aria-label") || ""} ${textOf(item)}`));
          if (!node) return false;
          node.click();
          return true;
        }) || false;
      }
      record("点下载", clicked, clicked ? `目录 ${downloadDir || "浏览器默认"}` : "没找到下载按钮");
    }

    await report(config, item.rpa_id, {
      state: evidence ? "ok" : "failed",
      error_type: evidence ? "" : "gemini_video_no_evidence",
      message: evidence
        ? (clicked ? "Gemini 出片并点了下载（等中台收文件）" : "出片了但没找到下载按钮")
        : `等了 ${maxMinutes} 分钟没看到出片证据（videos/ready/download 都没有）`,
      facts: {steps, uploaded, evidence, download_dir: downloadDir, tab_id: tabId,
        tab_url: await chrome.tabs.get(tabId).then((row) => String(row?.url || "")).catch(() => "")},
    });
  } catch (error) {
    try {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "gemini_video_error",
        message: `Gemini 视频流程出错：${String(error.message || error).slice(0, 200)}`,
        facts: {steps},
      });
    } catch (inner) { /* 忽略 */ }
  } finally {
    chrome.debugger.onEvent.removeListener(onEvent);
    if (attached) {
      try { await chrome.debugger.detach({tabId}); } catch (error) { /* 已断开 */ }
    }
  }
}


async function runBuyershowToken(item, config, payload) {
  const origin = String(payload.origin || "https://app.petermiao1996.top").replace(/\/$/, "");
  try {
    const cookie = await chrome.cookies.get({url: `${origin}/`, name: "ps_token"}).catch(() => null);
    if (!cookie || !cookie.value) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "buyershow_no_token",
        message: `浏览器里没有 ${origin} 的 ps_token，请先在浏览器登录素材大师`,
        facts: {origin},
      });
      return;
    }
    let me = null;
    let meError = "";
    try {
      const response = await fetch(`${origin}/api/me`, {
        headers: {Authorization: `Bearer ${cookie.value}`}, credentials: "omit",
      });
      const body = await response.text();
      if (response.ok) {
        const parsed = JSON.parse(body || "{}");
        me = {
          balance: Number(parsed.balance_points) || 0,
          unit_points: Number(parsed.buyer_show_grid4_points) || 4,
          unlimited: Boolean(parsed.unlimited),
        };
      } else {
        meError = `HTTP ${response.status} ${body.slice(0, 120)}`;
      }
    } catch (error) {
      meError = String(error.message || error).slice(0, 120);
    }
    await report(config, item.rpa_id, {
      state: me ? "ok" : "failed",
      error_type: me ? "" : "buyershow_token_invalid",
      message: me
        ? `已读到 token（余额 ${me.balance} 点，单价 ${me.unit_points} 点/篇）`
        : `读到 token 但 /api/me 校验失败：${meError}`,
      facts: {origin, token: cookie.value, me, me_error: meError,
        domain: cookie.domain || "", expires: cookie.expirationDate || 0},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "buyershow_token_failed",
      message: `读 token 失败：${String(error.message || error).slice(0, 160)}`,
    });
  }
}

/** 素材库清理：「我的图片/视频 → 视频」里删掉同名前缀的多余副本（保留 keep 里那几条）。 */
async function runMaterialsCleanup(item, config, payload) {
  const url = "https://qn.taobao.com/home.htm/material-center/mine-material/sucai-tu";
  const prefix = String(payload.prefix || "");
  const keep = (payload.keep || []).map((name) => String(name));
  const dryRun = Boolean(payload.dry_run);
  const maxDelete = Math.max(1, Math.min(30, Number(payload.max_delete) || 10));
  const steps = [];
  const record = (name, ok, detail) => steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 200)});
  const progress = (name, ok, detail) => {
    record(name, ok, detail);
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, steps}),
    }).catch(() => {});
  };
  let tabId = 0;
  try {
    const tab = await ensureTab(url);
    tabId = tab.id;
    await waitForTab(tabId, 40000).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 3500));
    record("打开素材库", true, url);
    // 切到「视频」tab
    const switched = await chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const node = [...document.querySelectorAll("li, [role='tab'], span, a")]
          .filter(visible).filter((item2) => textOf(item2) === "视频")
          .sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return a.width * a.height - b.width * b.height;
          })[0];
        if (!node) return false;
        node.click();
        return true;
      },
    }).then((rows) => (rows || [])[0]?.result).catch(() => false);
    record("切到视频素材", switched, switched ? "已点「视频」tab" : "没找到「视频」tab");
    await new Promise((resolve) => setTimeout(resolve, 3000));
    /** 列出候选卡片：名字含前缀，跳过 keep */
    const listCards = async () => chrome.scripting.executeScript({
      target: {tabId}, args: [prefix, keep],
      func: (pre, keepList) => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        // 卡片标题是截断的（20 字、无扩展名），保留名单也得按同样口径裁一刀再比
        const short = (name) => String(name || "").replace(/\.[A-Za-z0-9]{1,5}$/, "").slice(0, 20);
        const keepShorts = (keepList || []).map(short).filter(Boolean);
        const cards = [...document.querySelectorAll(
          "[class*='card'], [class*='Card'], [class*='item'], [class*='Item']")]
          .filter(visible)
          .filter((node) => {
            const box = node.getBoundingClientRect();
            return box.width >= 100 && box.height >= 100 && textOf(node).includes(pre);
          })
          .map((node) => {
            const box = node.getBoundingClientRect();
            const img = node.querySelector("img");
            const controls = [...node.querySelectorAll("i, span, button, div")]
              .filter(visible)
              .filter((child) => /delete|Delete|del|remove/i.test(String(child.className || ""))
                || /删除/.test(String(child.getAttribute("aria-label") || ""))
                || /删除/.test(String(child.getAttribute("title") || "")))
              .slice(0, 4)
              .map((child) => ({cls: String(child.className || "").slice(0, 50), tag: child.tagName.toLowerCase()}));
            return {text: textOf(node).slice(0, 60),
              cls: String(node.className || "").slice(0, 46),
              w: Math.round(box.width), h: Math.round(box.height),
              x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2),
              has_img: Boolean(img), controls,
              title_seen: [...node.querySelectorAll("[title]")].map((child) => String(child.getAttribute("title") || "")).filter(Boolean).slice(0, 3)};
          })
          .sort((left, right) => left.w * left.h - right.w * right.h);
        return {cards, keep_list: keepList, keep_shorts: keepShorts,
          matched: cards.filter((row) => !keepShorts.some((name) => row.text.includes(name))).length};
      },
    }).then((rows) => (rows || [])[0]?.result || {cards: []}).catch(() => ({cards: []}));
    let snapshot = await listCards();
    progress("列出候选", true,
      `含「${prefix}」的卡片 ${(snapshot.cards || []).length} 张，要删 ${snapshot.matched || 0} 张`
      + `｜样例 ${JSON.stringify((snapshot.cards || []).slice(0, 3).map((row) => row.text))}`.slice(0, 380));
    if (dryRun) {
      await report(config, item.rpa_id, {
        state: "ok", message: `素材库预检：含「${prefix}」的卡片 ${(snapshot.cards || []).length} 张`
          + `（保留 ${keep.join("、") || "无"}），实际未删除`,
        facts: {dry_run: true, prefix, keep, cards: snapshot.cards, steps},
      });
      return;
    }
    const deleted = [];
    const failed = [];
    let guard = 0;
    while (deleted.length < maxDelete && guard < maxDelete * 3) {
      guard += 1;
      snapshot = await listCards();
      const keepShorts = (snapshot.keep_shorts || keep.map((name) => String(name)
        .replace(/\.[A-Za-z0-9]{1,5}$/, "").slice(0, 20))).filter(Boolean);
      const target = (snapshot.cards || []).find((row) => !keepShorts.some((name) => row.text.includes(name)));
      if (!target) break;
      // 悬停让删除图标显形（合成事件不行，必须 CDP 真鼠标），再点它
      const findDelete = async (x, y) => chrome.scripting.executeScript({
        target: {tabId}, args: [x, y, keepShorts],
        func: (cx, cy, keepList) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const hit = document.elementFromPoint(cx, cy);
          const card = hit ? hit.closest("[class*='card'], [class*='Card'], [class*='item'], [class*='Item']") : null;
          if (!card) return {ok: false, why: "坐标上没有卡片"};
          const text = textOf(card).slice(0, 60);
          if ((keepList || []).some((name) => text.includes(name))) {
            return {ok: false, why: `命中了保留项：${text}`};
          }
          const controls = [...card.querySelectorAll("i, span, button, [class*='icon'], [class*='Icon']")]
            .filter((child) => /delete|trash|remove/i.test(String(child.className || ""))
              || /删除/.test(String(child.getAttribute("aria-label") || ""))
              || /删除/.test(String(child.getAttribute("title") || "")));
          const node = controls[0];
          if (!node) return {ok: false, why: "卡片里找不到删除控件", text};
          const box = node.getBoundingClientRect();
          // 图标本身可能还是 0 尺寸（动画后才给宽高），就退回它父级的位置
          let rect = box;
          if (box.width < 4 || box.height < 4) {
            const parentBox = (node.parentElement || node).getBoundingClientRect();
            rect = parentBox;
          }
          return {ok: rect.width >= 2 && rect.height >= 2, text,
            cls: String(node.className || "").slice(0, 60),
            w: Math.round(rect.width), h: Math.round(rect.height),
            x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
        },
      }).then((rows) => (rows || [])[0]?.result || {ok: false}).catch(() => ({ok: false}));
      let hovered = null;
      let clicked = null;
      try {
        await chrome.debugger.attach({tabId}, "1.3");
        const mouse = async (type, x, y, press) => {
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
            press ? {type, x, y, button: "left", clickCount: 1, buttons: 1}
              : {type, x, y, buttons: 0}).catch(() => {});
        };
        await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
        await mouse("mouseMoved", target.x, target.y);
        await new Promise((resolve) => setTimeout(resolve, 900));
        hovered = await findDelete(target.x, target.y);
        if (hovered.ok) {
          await mouse("mouseMoved", hovered.x, hovered.y);
          await new Promise((resolve) => setTimeout(resolve, 250));
          await mouse("mousePressed", hovered.x, hovered.y, true);
          await new Promise((resolve) => setTimeout(resolve, 90));
          await mouse("mouseReleased", hovered.x, hovered.y, true);
          clicked = {ok: true, x: hovered.x, y: hovered.y, cls: hovered.cls};
        } else {
          clicked = {ok: false, why: hovered.why};
        }
      } catch (error) {
        clicked = {ok: false, why: `调试器出错：${String(error.message || error).slice(0, 70)}`};
      } finally {
        try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
      }
      if (!clicked || !clicked.ok) {
        failed.push({card: target.text, hover: hovered, click: clicked});
        progress("删除副本", false, `${target.text.slice(0, 30)} → 没点到删除图标：${clicked?.why || "未知"}`.slice(0, 180));
        break;
      }
      await new Promise((resolve) => setTimeout(resolve, 1200));
      // 确认弹窗
      const confirmed = await chrome.scripting.executeScript({
        target: {tabId},
        func: () => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const node = [...document.querySelectorAll("button, [role='button']")]
            .filter(visible)
            .filter((item2) => /^(确定|确认|删除|确定删除|继续删除)$/.test(textOf(item2)))
            .sort((left, right) => {
              const a = left.getBoundingClientRect();
              const b = right.getBoundingClientRect();
              return b.top - a.top;
            })[0];
          if (!node) return {ok: false, why: "没有确认弹窗按钮"};
          node.click();
          return {ok: true, text: textOf(node).slice(0, 12)};
        },
      }).then((rows) => (rows || [])[0]?.result || {ok: false}).catch(() => ({ok: false}));
      await new Promise((resolve) => setTimeout(resolve, 2500));
      const after = await listCards();
      const nonKeepCount = (snapshotRows) => (snapshotRows.cards || [])
        .filter((row) => !keepShorts.some((name) => row.text.includes(name))).length;
      const beforeCount = nonKeepCount(snapshot);
      const afterCount = nonKeepCount(after);
      const gone = afterCount < beforeCount;
      deleted.push({card: target.text, clicked, confirmed, gone,
        before: beforeCount, after: afterCount});
      progress("删除副本", gone,
        `${target.text.slice(0, 34)} → 副本 ${beforeCount} → ${afterCount}`
        + `${gone ? "（已删掉一条）" : "（数量没变，可能没真删）"}`
        + `${confirmed.ok ? "" : `｜确认弹窗：${confirmed.why || "没点到"}`}`.slice(0, 180));
      if (!gone) break;
    }
    await report(config, item.rpa_id, {
      state: "ok",
      message: `素材库清理：删掉 ${deleted.length} 条多余副本，保留 ${keep.join("、") || "全部"}`,
      facts: {dry_run: false, prefix, keep, deleted, failed, steps,
        remaining: (await listCards()).cards},
    });
  } catch (error) {
    try { await report(config, item.rpa_id, {
      state: "failed", error_type: "materials_cleanup_failed",
      message: `素材库清理失败：${String(error.message || error).slice(0, 160)}`, facts: {steps},
    }); } catch { /* 已回执 */ }
  }
}

/** 主图视频直达通道：素材中心 → 该商品「视频」格 → 视频上传 → 本地上传/选已有 → 确认上传。
 *  比「我的素材库上传 + 商品位采纳」少一大圈：这条弹层就是商品位的选片口。 */
async function runAttachBasicVideo(item, config, payload) {
  const productId = String(payload.product_id || "");
  const videoPath = String(payload.video_path || "");
  const url = "https://qn.taobao.com/home.htm/material-center/material-management?tab=basic";
  const resumeUploaded = Boolean(payload.resume_uploaded);
  const reportResult = result => report(config, item.rpa_id, {
    ...result, review_poll_attempt: payload.review_poll_attempt ?? 0,
  }, 2);
  if (!/^[0-9]{6,20}$/.test(productId)) {
    await reportResult({
      state: "failed", error_type: "attach_bad_id",
      message: `商品 ID 不合法：${productId || "空"}`,
    });
    return;
  }
  let tabId = 0;
  let closeTabAfterRun = resumeUploaded;
  const uploadReceiptKey = `mainVideoUploadReceipt:${item.rpa_id}`;
  // 视频位里已有素材的探测结果（幂等判断 + 失败取证都要用，所以在函数顶部声明）
  let slotInfo = null;
  // 进度上报：只写进队列的 progress，不覆盖最终回执（服务端有「没有 message 才写」的条件）。
  // 3.67.2：以前每次只发「领取任务 + 当前这一步」，前面的步骤全被顶掉；改成累积后整条发。
  const stepLog = [{name: "领取任务", ok: true, detail: `attach 商品=${productId}`}];
  const progress = (name, ok, detail) => {
    stepLog.push({name: String(name || "").slice(0, 60), ok: Boolean(ok),
      detail: String(detail || "").slice(0, 200)});
    if (stepLog.length > 30) stepLog.shift();
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, steps: stepLog}),
    }).catch(() => {});
  };
  try {
    const stored = await chrome.storage.local.get(uploadReceiptKey).catch(() => ({}));
    if (stored[uploadReceiptKey]) {
      if (resumeUploaded || await reportResult(stored[uploadReceiptKey])) {
        await chrome.storage.local.remove(uploadReceiptKey).catch(() => {});
      }
      if (!resumeUploaded) return;
    }
    // 每次开干净标签页：素材中心被弹层污染过（探针留下的「视频选择」）就找不到表格了
    // 复用常驻标签（A2，2026-12-12）：不再每条任务新开页。
    // 原来这里会把所有 material-management 标签全关掉再新建一个，
    // 结果是每条任务都闪一个新页；现在改为导航同一个标签回素材中心（等于刷新），跑完不关。
    await closeStaleEditorTabs().catch(() => {});
    const tab = await ensureMaterialTab(url);
    tabId = tab.id;
    await waitForTab(tabId, 45000).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 3600));

    // 1. 先在当前页找商品；找不到再按商品 ID 搜索（1833 页，靠翻页找不到）
    let cellInfo = null;
    let searched = false;
    const findRow = async () => {
      const [cell] = await chrome.scripting.executeScript({
        target: {tabId}, args: [productId],
        func: (pid) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const rows = [...document.querySelectorAll(".next-table-row, tr")].filter(visible);
          const head = rows.find((row) => /卖点介绍/.test(textOf(row)) && /视频/.test(textOf(row)));
          if (!head) return {found: false, why: "没找到表头行", row_count: rows.length,
            sample: rows.slice(0, 3).map((row) => textOf(row).slice(0, 40))};
          const column = [...head.querySelectorAll(".next-table-cell, td, th")]
            .findIndex((item) => textOf(item).startsWith("视频"));
          if (column < 0) return {found: false, why: "表头没有视频列"};
          const row = rows.find((item) => item !== head && textOf(item).includes(pid));
          if (!row) return {found: false, why: `表格里没有商品 ${pid}`, row_count: rows.length};
          const target = [...row.querySelectorAll(".next-table-cell, td, th")][column];
          if (!target) return {found: false, why: "这一行没有视频格"};
          const icon = target.querySelector("i, svg, img") || target;
          const box = icon.getBoundingClientRect();
          const base = {bubbles: true, cancelable: true, composed: true,
            clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
          for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
            const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
            icon.dispatchEvent(new EventType(type, base));
          }
          if (typeof icon.click === "function") icon.click();
          return {found: true, column, x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2)};
        },
      }).catch(() => [{result: {found: false, why: "执行失败"}}]);
      return (cell || {}).result || {};
    };
    cellInfo = await findRow();
    if (!cellInfo.found) {
      searched = true;
      await chrome.scripting.executeScript({
        target: {tabId}, args: [productId],
        func: (pid) => {
          const box = [...document.querySelectorAll("input")]
            .find((node) => /商品|ID|名称/i.test(node.getAttribute("placeholder") || ""));
          if (!box) return {searched: false, why: "没有搜索框"};
          const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
          setter.call(box, pid);
          box.dispatchEvent(new Event("input", {bubbles: true}));
          box.dispatchEvent(new Event("change", {bubbles: true}));
          box.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", code: "Enter",
            keyCode: 13, which: 13, bubbles: true}));
          box.blur();
          return {searched: true};
        },
      }).catch(() => {});
      await new Promise((resolve) => setTimeout(resolve, 4200));
      cellInfo = await findRow();
    }
    // 还没找到就重搜：表格有时还在加载，第一次注入的搜索会被顶掉（偶发，不能一次就判死）
    const searchLogTable = [];
    for (let attempt = 0; !cellInfo.found && attempt < 3; attempt += 1) {
      const injectedSearch = await chrome.scripting.executeScript({
        target: {tabId}, args: [productId],
        func: (pid) => {
          const box = [...document.querySelectorAll("input")]
            .find((node) => /商品|ID|名称/i.test(node.getAttribute("placeholder") || ""));
          if (!box) {
            return {searched: false, why: "没有搜索框",
              placeholders: [...document.querySelectorAll("input")]
                .map((node) => String(node.getAttribute("placeholder") || "")).slice(0, 8)};
          }
          box.focus();
          const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
          setter.call(box, "");
          box.dispatchEvent(new Event("input", {bubbles: true}));
          setter.call(box, pid);
          box.dispatchEvent(new Event("input", {bubbles: true}));
          box.dispatchEvent(new Event("change", {bubbles: true}));
          for (const type of ["keydown", "keypress", "keyup"]) {
            box.dispatchEvent(new KeyboardEvent(type, {key: "Enter", code: "Enter",
              keyCode: 13, which: 13, bubbles: true, cancelable: true}));
          }
          box.blur();
          return {searched: true, value: String(box.value || ""),
            placeholder: String(box.getAttribute("placeholder") || "")};
        },
      }).then((rows) => (rows || [])[0]?.result || {}).catch(() => ({}));
      await new Promise((resolve) => setTimeout(resolve, 5000));
      cellInfo = await findRow();
      searchLogTable.push({attempt: attempt + 1, injected: injectedSearch,
        found: Boolean(cellInfo.found), why: cellInfo.why || ""});
      if (cellInfo.found) break;
    }
    progress("定位商品行", cellInfo.found,
      cellInfo.found ? `视频列下标 ${cellInfo.column}`
        + (searchLogTable.length ? `（重搜 ${searchLogTable.length} 次后找到）` : "")
        : `${cellInfo.why || "未知"}｜重搜 ${searchLogTable.length} 次仍未出现`);
    if (!cellInfo.found) {
      await reportResult({
        state: "failed", error_type: "attach_no_row",
        message: `素材中心里没找到商品 ${productId}：${cellInfo.why || "未知"}`
          + (searched ? "（已按 ID 搜索）" : ""),
        facts: {product_id: productId, cell_info: cellInfo, table_search: searchLogTable},
      });
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, 1600));

    const readSlot = async () => chrome.scripting.executeScript({
      target: {tabId}, args: [productId], func: readMainVideoSlot,
    }).then(([row]) => row?.result || {count: null, why: "视频位读数为空"})
      .catch(() => ({count: null, why: "读取视频位失败"}));
    slotInfo = await readSlot();
    const previousCount = slotInfo.count;
    progress("检查主图视频位", previousCount !== null,
      previousCount === null ? slotInfo.why : `已用 ${previousCount}/${MAIN_VIDEO_CAPACITY}`);
    if (previousCount === null) {
      await reportResult({
        state: "failed", error_type: "attach_slot_unknown",
        message: `无法确认商品 ${productId} 的主图视频位数量，请刷新后重试`,
        facts: {product_id: productId, slot: slotInfo},
      });
      return;
    }
    if (previousCount >= MAIN_VIDEO_CAPACITY && !payload.inspect_only) {
      await reportResult({
        state: "ok",
        message: `商品 ${productId} 的主图视频位已满（${previousCount}/${MAIN_VIDEO_CAPACITY}）`,
        facts: {product_id: productId, video_path: videoPath, slot_full: true, slot: slotInfo},
      });
      return;
    }

    // 4. 点小菜单里的「视频上传」
    let menu = null;
    for (let tryIndex = 0; (previousCount === 0 || payload.inspect_only) && tryIndex < 3; tryIndex += 1) {
      if (tryIndex > 0) {
        // 菜单没弹就再点一次「视频」格里的图标
        await chrome.scripting.executeScript({
          target: {tabId}, args: [productId],
          func: (pid) => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
            const rows = [...document.querySelectorAll(".next-table-row, tr")].filter(visible);
            const head = rows.find((row) => /卖点介绍/.test(textOf(row)) && /视频/.test(textOf(row)));
            if (!head) return false;
            const column = [...head.querySelectorAll(".next-table-cell, td, th")]
              .findIndex((item) => textOf(item).startsWith("视频"));
            const row = rows.find((item) => item !== head && textOf(item).includes(pid));
            if (!row) return false;
            const cell = [...row.querySelectorAll(".next-table-cell, td, th")][column];
            const icon = cell && (cell.querySelector("i, svg, img") || cell);
            if (!icon) return false;
            icon.click();
            return true;
          },
        }).catch(() => {});
        await new Promise((resolve) => setTimeout(resolve, 1500));
      }
    const [attempt] = await chrome.scripting.executeScript({
      target: {tabId}, args: ["视频上传"],
      func: (label) => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const hit = [...document.querySelectorAll("li, [role='menuitem'], span, div")]
          .filter(visible).filter((node) => textOf(node) === label)
          .sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return a.width * a.height - b.width * b.height;
          })[0];
        if (!hit) return {clicked: false};
        const node = hit.closest("li, [role='menuitem']") || hit;
        const box = node.getBoundingClientRect();
        const base = {bubbles: true, cancelable: true, composed: true,
          clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
        for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
          const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
          node.dispatchEvent(new EventType(type, base));
        }
        if (typeof node.click === "function") node.click();
        return {clicked: true};
      },
    }).catch(() => [{result: {clicked: false}}]);
    menu = attempt;
    if (((menu || {}).result || {}).clicked) break;
    await new Promise((resolve) => setTimeout(resolve, 1200));
    }
    let menuOpened = Boolean(((menu || {}).result || {}).clicked);
    progress("点开视频上传菜单", menuOpened, "视频上传");
    // 视频格里已经有视频时这一格不弹菜单（老坑）：改点右侧「商品视频」里的空坑位（⊕）
    let slotOpen = null;
    if (!menuOpened) {
      // 空坑位：鼠标悬停才浮出「AI视频制作 / 视频上传」下拉 → 必须 CDP 真鼠标 hover 再点菜单
      const slotHover = await chrome.scripting.executeScript({
        target: {tabId},
        func: () => {
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const textOf0 = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          // 先按「商品视频」标题定位它下面那一排：右侧抽屉里主图/白底图/透明图/视频共用同一套类名
          const head = [...document.querySelectorAll("div, span, h3, h4, p")]
            .filter(visible).filter((node) => /^商品视频/.test(textOf0(node)))
            .sort((left, right) => textOf0(left).length - textOf0(right).length)[0];
          const headBottom = head ? head.getBoundingClientRect().bottom : 0;
          // 空视频坑位：VideoMaterial_addVideoItem__*（运营 DevTools 抓的真实类名）
          const raw = [...document.querySelectorAll("[class*='VideoMaterial_addVideoItem']")]
            .filter(visible)
            .map((node) => ({node, box: node.getBoundingClientRect()}))
            .filter((row) => row.box.width >= 60 && row.box.height >= 60)
            .sort((left, right2) => left.box.left - right2.box.left);
          const candidates = raw.slice(0, 6).map((row) => ({
            cls: String(row.node.className || "").slice(0, 56),
            x: Math.round(row.box.left + row.box.width / 2),
            y: Math.round(row.box.top + row.box.height / 2),
            w: Math.round(row.box.width), h: Math.round(row.box.height),
            head_bottom: Math.round(headBottom)}));
          const slots = raw;
          const empty = slots[0];
          if (!empty) return {ok: false, why: "右侧没找到空视频坑位", candidates};
          return {ok: true, candidates, head_bottom: Math.round(headBottom),
            cls: String(empty.node.className || "").slice(0, 56),
            x: Math.round(empty.box.left + empty.box.width / 2),
            y: Math.round(empty.box.top + empty.box.height / 2)};
        },
      }).then((rows) => (rows || [])[0]?.result || {ok: false}).catch(() => ({ok: false}));
      let slotClick = {...slotHover, clicked: false};
      if (slotHover.ok) {
        try {
          await chrome.debugger.attach({tabId}, "1.3");
          const mouse = async (type, x, y, press) => {
            const payloadArg = press
              ? {type, x, y, button: "left", clickCount: 1, buttons: 1, pointerType: "mouse"}
              : {type, x, y, buttons: 0, pointerType: "mouse"};
            await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent", payloadArg)
              .catch(() => {});
          };
          await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
          await new Promise((resolve) => setTimeout(resolve, 350));
          // ① 先挪到窗口空白处，让「上一次」的 hover 状态清掉
          await mouse("mouseMoved", 40, 40);
          await new Promise((resolve) => setTimeout(resolve, 220));
          // ② 分两小步移进坑位（一步跳过去有时不触发下拉）
          await mouse("mouseMoved", slotHover.x - 14, slotHover.y - 14);
          await new Promise((resolve) => setTimeout(resolve, 160));
          await mouse("mouseMoved", slotHover.x, slotHover.y);
          await new Promise((resolve) => setTimeout(resolve, 260));
          await mouse("mouseMoved", slotHover.x + 2, slotHover.y + 2);
          await new Promise((resolve) => setTimeout(resolve, 900));
          const menu = await chrome.scripting.executeScript({
            target: {tabId}, args: ["视频上传"],
            func: (label) => {
              const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
              const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
              const hits = [...document.querySelectorAll("li, [role='menuitem'], div, span, a, button")]
                .filter(visible).filter((node) => textOf(node) === label)
                .sort((left, right) => {
                  const a = left.getBoundingClientRect();
                  const b = right.getBoundingClientRect();
                  return a.width * a.height - b.width * b.height;
                });
              const node = hits[0];
              const menuTexts = [...document.querySelectorAll("li, [role='menuitem'], div, span")]
                .filter(visible).map((item2) => textOf(item2))
                .filter((item2) => item2 && item2.length <= 12 && /视频上传|AI视频|删除|替换|编辑/.test(item2))
                .slice(0, 8);
              if (!node) return {ok: false, why: "悬停后没出现「视频上传」", menu_texts: menuTexts};
              const box = node.getBoundingClientRect();
              return {ok: true, x: Math.round(box.left + box.width / 2),
                y: Math.round(box.top + box.height / 2),
                menu_cls: String(node.className || "").slice(0, 50), menu_texts: menuTexts};
            },
          }).then((rows) => (rows || [])[0]?.result || {ok: false}).catch(() => ({ok: false}));
          if (menu.ok) {
            await mouse("mouseMoved", menu.x, menu.y);
            await new Promise((resolve) => setTimeout(resolve, 200));
            await mouse("mousePressed", menu.x, menu.y, true);
            await new Promise((resolve) => setTimeout(resolve, 90));
            await mouse("mouseReleased", menu.x, menu.y, true);
            slotClick = {...slotClick, ...menu, clicked: true, via: "cdp-menu"};
          } else {
            slotClick = {...slotClick, ...menu, clicked: false};
          }
        } catch (error) {
          slotClick = {...slotClick, clicked: false,
            why: `调试器出错：${String(error.message || error).slice(0, 70)}`};
        } finally {
          try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
        }
      }
      slotOpen = slotClick;
      progress("点空视频坑位", Boolean(slotClick.clicked),
        slotClick.clicked ? `已点空坑位（${slotClick.cls}）` : `没点到：${slotClick.why || "未知"}`);
      if (slotClick.clicked) {
        // 空坑位点开同样是「视频选择」弹层，等它出现
        for (let beat = 0; beat < 8 && !menuOpened; beat += 1) {
          await new Promise((resolve) => setTimeout(resolve, 1500));
          const [ready] = await chrome.scripting.executeScript({
            target: {tabId},
            func: () => [...document.querySelectorAll("iframe")].some((node) => /video-selector/.test(node.src || "")),
          }).catch(() => []);
          menuOpened = Boolean((ready || {}).result);
        }
        progress("空坑位弹层", menuOpened, menuOpened ? "「视频选择」弹层已出现" : "等不到弹层");
      }
    }
    if (!menuOpened) {
      await reportResult({
        state: "failed", error_type: "attach_no_menu",
        message: `商品 ${productId} 的视频格没弹出「视频上传」菜单，空坑位也没打开弹层`,
        facts: {product_id: productId, slot_open: slotOpen, slot: slotInfo},
      });
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, 5000));

    // 4. 传文件：真鼠标点弹层里的「本地上传」→ 拦 Page.fileChooserOpened → DOM.setFileInputFiles
    //    把本地成片路径直接交给平台。
    //    ⚠️ 3.78.1 之前是「在弹层里找现成的 input[type=file]，造 File 塞进去」，但现在的
    //    「视频选择」弹层根本没这个 input（点「本地上传」平台才创建），于是一次都没传上去过：
    //    2026-12-04 实测回执固定为「这一帧没有 file input」。图片那条链路早就是拦选文件框的做法。
    const fileName = videoPath.split(/[\\/]/).pop() || "video.mp4";
    /** 兜底：把成片从后台读成 base64，在 frame 里造 File 塞进 input[type=file]。 */
    const stuffFileViaDom = async (filePath, name) => {
      const localUrl = `${String(config.serverUrl || "http://127.0.0.1:18765").replace(/\/$/, "")}`
        + `/api/materials/raw?path=${encodeURIComponent(filePath)}`;
      let hit = {ok: false, why: "未塞入"};
      for (let attempt = 0; attempt < 3 && !hit.ok; attempt += 1) {
        const framesResult = await chrome.scripting.executeScript({
          target: {tabId, allFrames: true},
          args: [localUrl, name],
          func: (url, fileNameArg) => new Promise((resolve) => {
            const input = document.querySelector('input[type="file"]');
            if (!input) {
              resolve({ok: false, why: "这一帧没有 file input", at: location.href.slice(0, 60)});
              return;
            }
            chrome.runtime.sendMessage({type: "dsh:read-file", url}, (reply) => {
              const error = chrome.runtime.lastError;
              if (error || !reply?.base64) {
                resolve({ok: false, why: `后台没取到文件：${error?.message || reply?.error || "空"}`,
                  at: location.href.slice(0, 60)});
                return;
              }
              try {
                const binary = atob(reply.base64);
                const bytes = new Uint8Array(binary.length);
                for (let index = 0; index < binary.length; index += 1) {
                  bytes[index] = binary.charCodeAt(index);
                }
                const file = new File([bytes], fileNameArg, {type: "video/mp4"});
                const transfer = new DataTransfer();
                transfer.items.add(file);
                input.files = transfer.files;
                input.dispatchEvent(new Event("input", {bubbles: true}));
                input.dispatchEvent(new Event("change", {bubbles: true}));
                resolve({ok: true, size: bytes.length, name: fileNameArg, at: location.href.slice(0, 60)});
              } catch (err) {
                resolve({ok: false, why: String(err.message || err).slice(0, 90)});
              }
            });
          }),
        }).catch((error) => [{result: {ok: false, why: String(error.message || error)}}]);
        const rows = (framesResult || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
        hit = rows.find((row) => row.ok) || rows[0] || {ok: false, why: "没有返回"};
        if (!hit.ok) await new Promise((resolve) => setTimeout(resolve, 2000));
      }
      return hit.ok
        ? {ok: true, size: hit.size, how: `DOM 造 File 塞进 input（${hit.at || ""}）`}
        : {ok: false, why: String(hit.why || "未塞入").slice(0, 140)};
    };
    /** 主链路：点「本地上传」+ 拦选文件框 + DOM.setFileInputFiles（塞真实路径，不读 base64）。 */
    const uploadLocalFile = async (filePath, name) => {
      const frameRect = await chrome.scripting.executeScript({
        target: {tabId},
        func: () => {
          const frame = [...document.querySelectorAll("iframe")]
            .filter((node) => /video-selector/.test(node.src || ""))
            .sort((left, right) => right.getBoundingClientRect().width - left.getBoundingClientRect().width)[0];
          if (!frame) return null;
          const box = frame.getBoundingClientRect();
          return {left: box.left, top: box.top,
            scale: Number((box.width / (frame.offsetWidth || box.width || 1)).toFixed(3)) || 1};
        },
      }).then((rows) => (rows || [])[0]?.result || null).catch(() => null);
      if (!frameRect) return {ok: false, why: "主帧里没找到「视频选择」iframe"};
      const located = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        func: () => {
          if (!/video-selector/.test(location.href)) return null;
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const hits = [...document.querySelectorAll("button, [role='button'], label, div, span, a")]
            .filter(visible)
            .filter((node) => textOf(node) === "本地上传")
            .map((node) => ({node, box: node.getBoundingClientRect()}))
            .filter((row) => row.box.width > 10 && row.box.height > 10)
            .sort((left, right) => left.box.width * left.box.height - right.box.width * right.box.height);
          if (!hits.length) {
            return {ok: false, why: "弹层里没有「本地上传」",
              texts: [...document.querySelectorAll("button, [role='button'], [class*='btn']")]
                .filter(visible).map((node) => textOf(node))
                .filter((text) => text && text.length <= 12).slice(0, 12)};
          }
          const box = hits[0].box;
          return {ok: true, x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2),
            cls: String(hits[0].node.className || "").slice(0, 50)};
        },
      }).then((rows) => (rows || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}))
        .find((row) => row.ok) || {ok: false, why: "没有帧返回「本地上传」定位"}).catch(() => ({ok: false, why: "定位脚本失败"}));
      if (!located.ok) return {ok: false, why: located.why};
      const scale = Number(frameRect.scale || 1);
      const x = Math.round(frameRect.left + located.x * scale);
      const y = Math.round(frameRect.top + located.y * scale);
      // 不拦选文件框的话平台会弹系统对话框，自动化点不了（图片链路同款做法）
      let chooser = null;
      const uploadUrls = [];
      const allUrls = [];
      let netEnabled = false;
      const onChooser = (source, method, params) => {
        if (source.tabId !== tabId) return;
        if (method === "Page.fileChooserOpened") { chooser = params; return; }
        if (method === "Network.requestWillBeSent") {
          const url = String((params.request || {}).url || "");
          if (/gm\.mmstat|\.png|\.jpg|\.jpeg|\.webp|\.css|\.js$/i.test(url)) return;
          if (allUrls.length < 40) allUrls.push(url.slice(0, 140));
          if (!/upload|material|video|sucai|vod|media|create|object|aliyun/i.test(url)) return;
          const req = params.request || {};
          const headers = req.headers || {};
          const keepHeaders = {};
          for (const key of Object.keys(headers)) {
            if (/^(content-type|content-length|authorization|x-oss|x-.*sign.*|referer|origin)$/i.test(key)) {
              keepHeaders[key] = String(headers[key]).slice(0, 200);
            }
          }
          if (uploadUrls.length < 30) {
            uploadUrls.push({
              requestId: params.requestId,
              url: url.slice(0, 300),
              method: req.method || "GET",
              // 上传参数：纯协议复现要靠它（init/second/complete 的 body、OSS 的 PUT 头）
              post_data: String(req.postData || "").slice(0, 3000),
              has_post_data: Boolean(req.postData),
              post_len: String(req.postData || "").length,
              headers: keepHeaders,
              body: "",
            });
          }
        }
      };
      const cdp = async (method, params) => chrome.debugger.sendCommand({tabId}, method, params)
        .then((value) => ({value})).catch((error) => ({error: String(error.message || error).slice(0, 90)}));
      try {
        await chrome.debugger.attach({tabId}, "1.3");
      } catch (error) {
        return {ok: false, why: `调试器没挂上：${String(error.message || error).slice(0, 70)}`};
      }
      try {
        await cdp("Page.enable");
        await cdp("DOM.enable");
        await cdp("Page.bringToFront");
        await cdp("Page.setInterceptFileChooserDialog", {enabled: true});
        chrome.debugger.onEvent.addListener(onChooser);
        netEnabled = !(await cdp("Network.enable")).error;
        await cdp("Input.dispatchMouseEvent", {type: "mouseMoved", x, y});
        await new Promise((resolve) => setTimeout(resolve, 120));
        await cdp("Input.dispatchMouseEvent",
          {type: "mousePressed", x, y, button: "left", clickCount: 1, buttons: 1});
        await new Promise((resolve) => setTimeout(resolve, 90));
        await cdp("Input.dispatchMouseEvent",
          {type: "mouseReleased", x, y, button: "left", clickCount: 1, buttons: 1});
        for (let beat = 0; beat < 40 && !chooser; beat += 1) {
          await new Promise((resolve) => setTimeout(resolve, 250));
        }
        if (chooser && chooser.backendNodeId) {
          const set = await cdp("DOM.setFileInputFiles",
            {files: [filePath], backendNodeId: chooser.backendNodeId});
          if (!set.error) {
            // 上传已经开跑：从上传/素材接口的响应里刨这次新素材的 materialId。
            // 拿到它就能直接按协议 save 挂位，不用等审核通过后卡片可选。
            let materialId = "";
            const tried = new Set();
            const idRe = /"(?:videoId|materialId)"\s*:\s*"?(\d{10,20})"?/;
            for (let beat = 0; beat < 18 && !materialId && netEnabled; beat += 1) {
              await new Promise((resolve) => setTimeout(resolve, 2000));
              for (const row of uploadUrls.slice(-10)) {
                if (materialId) break;
                const body = await cdp("Network.getResponseBody", {requestId: row.requestId});
                const text = String((body.value && body.value.body) || "");
                if (!text) continue;
                row.body = text.slice(0, 300);
                // 只认明确的 videoId/materialId 字段：之前放宽到 id/objectId，
                // 结果抓成了「封面生成任务 id」（192761962618），review/save 全被平台拒。
                const match = text.match(idRe);
                if (match) materialId = match[1];
                tried.add(row.requestId);
              }
            }
            return {ok: true, how: `点「本地上传」→ 拦到选文件框 → 塞 ${name}`,
              chooser: true, material_id: materialId, net: netEnabled,
              upload_urls: uploadUrls.map((row) => `${row.method || "GET"} ${row.url}`).slice(0, 10),
              // 纯协议复现的素材：每个上传接口的请求体 + 关键头
              requests: uploadUrls.slice(0, 10).map((row) => ({
                method: row.method, url: row.url,
                post_len: row.post_len, post_data: row.post_data, headers: row.headers,
              })),
              all_urls: allUrls.slice(0, 40),
              bodies: uploadUrls.filter((row) => row.body).map((row) => `${row.url.slice(0, 60)} → ${row.body}`).slice(0, 6),
              tried: tried.size};
          }
        }
        const fallback = await stuffFileViaDom(filePath, name);
        return fallback.ok
          ? {...fallback, how: `没拦到选文件框 → ${fallback.how}`}
          : {ok: false, why: `点了「本地上传」但没拦到选文件框（${chooser ? "无 backendNodeId" : "无事件"}）`};
      } finally {
        try { chrome.debugger.onEvent.removeListener(onChooser); } catch { /* 忽略 */ }
        try {
          await chrome.debugger.sendCommand({tabId}, "Page.setInterceptFileChooserDialog", {enabled: false});
        } catch { /* 忽略 */ }
        try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
      }
    };
    const readUploadedCard = async (evidence = {}) => chrome.scripting.executeScript({
      target: {tabId, allFrames: true}, args: [fileName, evidence], func: selectUploadedMainVideo,
    }).then(rows => rows.map(row => row.result).find(result => result?.found) || null).catch(() => null);
    let beforeUpload = null;
    let injected = {ok: false, skipped: Boolean(payload.skip_upload || resumeUploaded), how: "skip_upload"};
    if (!injected.skipped) {
      for (let attempt = 0; attempt < 5; attempt += 1) {
        beforeUpload = await readUploadedCard();
        if (beforeUpload && !beforeUpload.loading) break;
        await new Promise(resolve => setTimeout(resolve, 900));
      }
      injected = await uploadLocalFile(videoPath, fileName);
      if (!injected.ok) {
        await reportResult({
          state: "failed", error_type: "attach_file_input",
          message: `没能把文件交给千牛上传：${fileName}（${injected.why || "未打开本地上传"}）`,
          facts: {product_id: productId, injected, slot: slotInfo},
        });
        return;
      }
    }
    progress("弹层本地上传", injected.ok,
      injected.skipped ? "查找已上传的素材" : `已选择 ${fileName}`);
    // 协议直挂：不等审核通过、不选卡片，上传拿到 videoId 就直接 save 落位。
    if (payload.protocol_direct) {
      if (injected.material_id) {
        progress("协议直挂（不等审核）", true,
          `上传得到 videoId=${injected.material_id} → 直接 save`);
        const direct = await saveItemVideosProtocol(productId, injected.material_id,
          payload.video_type || "宝贝讲解", tabId);
        await reportResult({
          state: direct.ok ? "ok" : "failed",
          error_type: direct.ok ? "" : "protocol_direct_failed",
          message: direct.ok
            ? `协议直挂已提交：商品 ${productId}｜videoId=${injected.material_id}｜${direct.ret || ""}`
            : `协议直挂失败：${direct.why || direct.ret || "未知"}`,
          facts: {product_id: productId, protocol_direct: true, video_id: injected.material_id,
            save: direct, injected, slot: slotInfo, steps: stepLog},
        });
        return;
      }
      progress("协议直挂（不等审核）", false,
        `没从上传响应里拿到 videoId（net=${injected.net}｜候选 ${(injected.upload_urls || []).length} 个）`);
    }
    const uploadMode = Boolean(injected.ok);
    const exactFile = uploadMode || resumeUploaded;

    // 本地文件先等素材库确认上传。下次领取原任务时再选择视频并挂到商品位。
    // 千牛素材用实际文件名识别，payload.video_name 仅用于旧的免上传任务。
    const wantName = uploadMode
      ? fileName
      : (String(payload.video_name || "") || fileName);
  // 搜索框里填什么、以及要不要按文件名匹配卡片：按视频ID找素材时用 search_key + pick_any
  // 备用搜索词（视频ID）：弹层里商品ID搜不到时再用它
  const searchAlt = String(payload.search_key || "");
  const pickAny = Boolean(payload.pick_any);
    // 弹层里卡片名可能被截断（也常不带扩展名），匹配时用去掉后缀的主干
    const wantStem = wantName.replace(/\.[A-Za-z0-9]{1,5}$/, "").slice(0, 16);
    let cardPick = null;
    let pickTries = 0;
    let cardClickedOnce = false;
    let stagedBeat = -1;
    let ready = null;
    let uploadCompleted = false;
    let uploadPanelClosed = false;
    let completeVideoId = "";
    let completeCapture = {id: "", bodies: []};
    let pickerReadyBeat = resumeUploaded ? 0 : -1;
    let uploadCovers = Array.isArray(payload.upload_covers) ? payload.upload_covers : [];
    let uploadCardKey = String(payload.upload_card_key || "");
    let uploadTitle = String(payload.upload_title || "");
    let selectedAll = false;
    let searchedFilename = false;
    let foundUploadTitleSearch = false;
    /** 用 CDP 真鼠标点弹层里那张卡片的勾选框：跨域 iframe 里合成点击不进 React state，
     *  坐标 = 主帧里 iframe 的左上角 + 帧内勾选框中心（都是 CSS px，不含缩放）。 */
    const pickByTrustedMouse = async () => {
      const [frameOffset] = await chrome.scripting.executeScript({
        target: {tabId},
        func: () => {
          const frames = [...document.querySelectorAll("iframe")]
            .filter((node) => /video-selector/.test(node.src || ""));
          if (!frames.length) return null;
          frames.sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return b.width * b.height - a.width * a.height;
          });
          const frame = frames[0];
          const rect = frame.getBoundingClientRect();
          const innerWidth = frame.offsetWidth || rect.width || 1;
          return {x: Math.round(rect.left), y: Math.round(rect.top),
            scale: Number((rect.width / innerWidth).toFixed(3)) || 1};
        },
      }).catch(() => []);
      const base = (frameOffset || {}).result;
      if (!base) return {ok: false, why: "主帧里没找到弹层 iframe"};
      const scale = Number(base.scale || 1);
      // 找卡片 + 卡片的右上角（勾选框出现的位置）
      const locate = async () => {
        // 注意：executeScript 返回的是「每帧一条结果」的数组，这里不能写成 const [rows] = ...
        // （3.66 就是解构错了，rows 变成单条结果对象，.map 直接抛错 → 悬停一次都没真的发出去）
        const rows = await chrome.scripting.executeScript({
          target: {tabId, allFrames: true}, args: [wantStem, pickAny],
          func: (label, pickAnyFlag) => {
            if (!/video-selector/.test(location.href)) return null;

            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
            const holders = [...document.querySelectorAll(
              "[class*='card'], [class*='Card'], [class*='item'], [class*='Item']")]
              .filter(visible)
              .filter((node) => pickAnyFlag || textOf(node).includes(label))
              // 必须自带缩略图/勾选框：命中的最小层常常是文件名标题（VideoList--card-title），
              // 那层里既没有 img 也没有 checkbox，点它当然什么都不会发生。
              .filter((node) => node.querySelector("img") || node.querySelector('input[type="checkbox"]'))
              .filter((node) => !node.querySelector('input[type="file"]'))   // 上传面板里也有文件名，但它带 file input，不是卡片
              .map((node) => ({node, box: node.getBoundingClientRect()}))
              .filter((row) => row.box.width >= 120 && row.box.height >= 120)
              .sort((left, right) => right.box.width * right.box.height - left.box.width * left.box.height);
            if (!holders.length) return null;
            const card = holders[0].node;
            const box = holders[0].box;
            // 缩略图矩形（点右上角热区用）
            const img = card.querySelector("img");
            const thumb = img ? img.getBoundingClientRect() : box;
            // Fusion(next) 的 checkbox：label.next-checkbox-wrapper > span > input[type=checkbox]，
            // input 本身常常是 0×0（视觉上由 .next-checkbox-inner 画），所以优先取 label 的矩形。
            const input = card.querySelector('input[type="checkbox"]');
            const labelEl = card.querySelector("label[class*='checkbox']")
              || (input ? input.closest("label") : null);
            const rectOf = (node) => {
              if (!node) return null;
              const r = node.getBoundingClientRect();
              if (r.width <= 4 || r.height <= 4) return null;
              return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2),
                w: Math.round(r.width), h: Math.round(r.height)};
            };
            const checkbox = rectOf(labelEl) || rectOf(input);
            return {
              corner: {x: Math.round(thumb.right - 16), y: Math.round(thumb.top + 16)},
              center: {x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2)},
              checkbox,
              checkbox_raw: {input: rectOf(input), label: rectOf(labelEl)},
              thumb: {w: Math.round(thumb.width), h: Math.round(thumb.height)},
              at_corner: String((document.elementFromPoint(thumb.right - 16, thumb.top + 16) || {}).className || "").slice(0, 40),
            };
          },
        }).catch(() => []);
        return (rows || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}))
          .find((row) => row.corner) || null;
      };
      try {
        // CDP 调用一律带超时：调试器被占住时 sendCommand 可能永远不落地，
        // 那样整条任务会静默卡死（这一轮就踩过「分步试选片一直不返回」）。
        const withTimeout = (promise, ms, label) => Promise.race([
          promise.then((value) => ({value})).catch((error) => ({error: `${label}:${String(error.message || error).slice(0, 70)}`})),
          new Promise((resolve) => setTimeout(() => resolve({error: `${label}:timeout`}), ms)),
        ]);
        const attached = await withTimeout(chrome.debugger.attach({tabId}, "1.3"), 5000, "attach");
        if (attached.error) {
          return {ok: false, why: `调试器没挂上（${attached.error}）`};
        }
        await withTimeout(chrome.debugger.sendCommand({tabId}, "Page.bringToFront"), 3000, "bringToFront");
        // CDP 的每一步都单独记错：以前 sendCommand 的异常被 .catch 吞掉，
        // 结果「鼠标其实没动」也照样返回 ok:true，回执上完全看不出来。
        const cdp = {moved: 0, errors: []};
        const mouse = async (type, x, y, click) => {
          const buttons = type === "mousePressed" ? 1 : 0;
          const sent = await withTimeout(chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
            click ? {type, x, y, button: "left", clickCount: 1, buttons}
              : {type, x, y, buttons}), 3000, type);
          if (sent.error) cdp.errors.push(sent.error);
          else cdp.moved += 1;
        };
        const start = await locate();
        if (!start) {
          try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
          return {ok: false, why: "帧内没定位到卡片"};
        }
        // ① 悬停在缩略图右上角（勾选框就是在这里显形的）；先移到卡片中心再移到角落，
        //    只发一次 mouseMoved 有些实现不会触发 mouseenter/mouseover。
        await mouse("mouseMoved", Math.round(base.x + start.center.x * scale),
          Math.round(base.y + start.center.y * scale), false);
        await new Promise((resolve) => setTimeout(resolve, 250));
        const hoverX = Math.round(base.x + start.corner.x * scale);
        const hoverY = Math.round(base.y + start.corner.y * scale);
        await mouse("mouseMoved", hoverX, hoverY, false);
        await new Promise((resolve) => setTimeout(resolve, 1200));
        // ② 重新取勾选框（悬停后才有尺寸）
        const after = await locate();
        const target = after?.checkbox && after.checkbox.w > 4 ? after.checkbox : after?.corner || start.corner;
        const x = Math.round(base.x + target.x * scale);
        const y = Math.round(base.y + target.y * scale);
        // ③ 点勾选框
        await mouse("mouseMoved", x, y, false);
        await new Promise((resolve) => setTimeout(resolve, 150));
        await mouse("mousePressed", x, y, true);
        await new Promise((resolve) => setTimeout(resolve, 90));
        await mouse("mouseReleased", x, y, true);
        await chrome.debugger.detach({tabId}).catch(() => {});
        return {ok: true, x, y, scale, hover: {x: hoverX, y: hoverY}, frame: base, cdp,
          checkbox_before: start.checkbox, checkbox_after: after?.checkbox,
          at_corner: start.at_corner, at_corner_after: after?.at_corner, thumb: start.thumb,
          // 悬停没让勾选框显形时标记出来：说明 hover 没生效，不是点击没命中
          hover_revealed: Boolean(after?.checkbox && after.checkbox.w > 4)};
      } catch (error) {
        try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
        return {ok: false, why: String(error.message || error).slice(0, 90)};
      }
    };
    // ---- 分步试选片（3.67.2）----
    // 以前是「一种点法反复试 20 次」，看不出到底哪种点法真的进了 React state。
    // 现在一次运行里按 5 种点法依次试，每种点完都读回「确认上传(N) + input.checked」，
    // 谁让 N 变 1 谁就是答案，全都失败时回执里也留着每一拍的读数。
    const pickCardStaged = async () => {
      const attempts = [];
      const frameRect = await chrome.scripting.executeScript({
        target: {tabId},
        func: () => {
          const frame = [...document.querySelectorAll("iframe")]
            .filter((node) => /video-selector/.test(node.src || ""))
            .sort((left, right) => right.getBoundingClientRect().width - left.getBoundingClientRect().width)[0];
          if (!frame) return null;
          const rect = frame.getBoundingClientRect();
          return {left: Math.round(rect.left), top: Math.round(rect.top),
            scale: Number((rect.width / (frame.offsetWidth || rect.width || 1)).toFixed(3)) || 1};
        },
      }).then((rows) => (rows || [])[0]?.result || null).catch(() => null);
      const readState = async (frameId) => {
        const rows = await chrome.scripting.executeScript({
          target: frameId ? {tabId, frameIds: [frameId]} : {tabId, allFrames: true},
          args: [wantStem, pickAny],
          func: (stem, pickAnyFlag) => {
            if (!/video-selector/.test(location.href)) return null;

            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
            const cards = [...document.querySelectorAll(
              "[class*='card'], [class*='Card'], [class*='item'], [class*='Item']")]
              .filter(visible).filter((node) => node.getBoundingClientRect().width >= 120);
            const card = cards.filter((node) => pickAnyFlag || textOf(node).includes(stem))
              // 必须自带缩略图或勾选框：最小的一层往往是文件名标题（VideoList--card-title），
              // 那层点下去什么都不会发生（3.67.3 就是被这层骗了）。
              .filter((node) => node.querySelector("img") || node.querySelector('input[type="checkbox"]'))
              .filter((node) => !node.querySelector('input[type="file"]'))   // 上传面板里也有文件名，但它带 file input，不是卡片
              .sort((left, right) => {
                const a = left.getBoundingClientRect();
                const b = right.getBoundingClientRect();
                return a.width * a.height - b.width * b.height;
              })[0];
            const button = [...document.querySelectorAll("button, div, span, [class*='btn']")]
              .filter(visible).filter((node) => /确认上传\s*[（(]?\s*\d+/.test(textOf(node)))
              .sort((left, right) => textOf(left).length - textOf(right).length)[0];
            const match = button ? textOf(button).match(/确认上传\s*[（(]?\s*(\d+)/) : null;
            const boxes = card ? [...card.querySelectorAll("input[type='checkbox'], [class*='checkbox']")]
              .map((node) => {
                const box = node.getBoundingClientRect();
                return {tag: node.tagName.toLowerCase(), cls: String(node.className || "").slice(0, 44),
                  checked: typeof node.checked === "boolean" ? node.checked : null,
                  disabled: node.disabled === true || /disabled/i.test(String(node.className || "")),
                  w: Math.round(box.width), h: Math.round(box.height),
                  x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2)};
              }) : [];
            return {card: Boolean(card), count: match ? Number(match[1]) : -1, boxes,
              checked: boxes.map((row) => row.checked),
              disabled: boxes.map((row) => row.disabled),
              loading: /数据加载中|加载中/.test(document.body.innerText || ""),
              empty: /暂无数据|暂无视频|没有找到/.test(document.body.innerText || ""),
              text: card ? textOf(card).slice(0, 60) : "",
              cls: card ? String(card.className || "").slice(0, 70) : "",
              html: card ? String(card.outerHTML || "").replace(/\s+/g, " ").slice(0, 2400) : "",
              at: location.href.slice(0, 80)};
          },
        }).catch(() => []);
        const list = (rows || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}))
          .filter((row) => row.card);
        return list[0] || null;
      };
      const act = async (frameId, mode) => {
        const [row] = await chrome.scripting.executeScript({
          target: {tabId, frameIds: [frameId]}, args: [wantStem, mode, pickAny],
          func: (stem, action, pickAnyFlag) => {
            if (!/video-selector/.test(location.href)) return {ok: false, why: "不是弹层帧"};

            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
            const cards = [...document.querySelectorAll(
              "[class*='card'], [class*='Card'], [class*='item'], [class*='Item']")]
              .filter(visible).filter((node) => node.getBoundingClientRect().width >= 120);
            const card = cards.filter((node) => pickAnyFlag || textOf(node).includes(stem))
              // 和图上一处同理：必须自带缩略图/勾选框，别被文件名标题那一层骗走
              .filter((node) => node.querySelector("img") || node.querySelector('input[type="checkbox"]'))
              .filter((node) => !node.querySelector('input[type="file"]'))   // 上传面板里也有文件名，但它带 file input，不是卡片
              .sort((left, right) => {
                const a = left.getBoundingClientRect();
                const b = right.getBoundingClientRect();
                return a.width * a.height - b.width * b.height;
              })[0];
            if (!card) return {ok: false, why: "这一帧里没有目标卡片"};
            const input = card.querySelector("input[type='checkbox']");
            const label = input ? input.closest("label") : card.querySelector("label[class*='checkbox']");
            const img = card.querySelector("img");
            const cover = card.querySelector("[class*='itemCover']") || img || card;
            const boxOf = (node) => {
              const box = node.getBoundingClientRect();
              return {x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2),
                w: Math.round(box.width), h: Math.round(box.height)};
            };
            const before = input ? input.checked : null;
            if (action === "input") {
              if (!input) return {ok: false, why: "卡片里没有 input[type=checkbox]"};
              input.click();
              return {ok: true, action, before, after: input.checked,
                input_rect: boxOf(input), img_rect: img ? boxOf(img) : null};
            }
            if (action === "label") {
              if (!label) return {ok: false, why: "input 外面没有 label"};
              label.click();
              return {ok: true, action, before, after: input ? input.checked : null};
            }
            if (action === "cover") {
              const rect = boxOf(cover);
              const at = document.elementFromPoint(rect.x, rect.y) || cover;
              const base = {bubbles: true, cancelable: true, composed: true,
                clientX: rect.x, clientY: rect.y, view: window};
              for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
                const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
                at.dispatchEvent(new EventType(type, base));
              }
              if (typeof at.click === "function") at.click();
              return {ok: true, action, before, after: input ? input.checked : null,
                at: String(at.className || at.tagName || "").slice(0, 50)};
            }
            // react：React 把 props 挂在 DOM 节点上，直接调它的 onClick（绕过浏览器手势判定）
            let called = "";
            let cursor = input || img || card;
            for (let depth = 0; depth < 7 && cursor; depth += 1) {
              const key = Object.keys(cursor).find((name) => name.startsWith("__reactProps$"));
              const props = key ? cursor[key] || {} : {};
              const handler = props.onClick || props.onChange || props.onSelect;
              if (typeof handler === "function") {
                try {
                  handler({nativeEvent: {}, target: cursor, currentTarget: cursor,
                    preventDefault() {}, stopPropagation() {}, button: 0});
                  called = `${cursor.tagName.toLowerCase()}.${String(cursor.className || "").slice(0, 24)}`;
                  break;
                } catch (error) { /* 处理函数自己抛错就换上一层 */ }
              }
              cursor = cursor.parentElement;
            }
            return {ok: Boolean(called), action: "react", called, before,
              after: input ? input.checked : null};
          },
        }).catch((error) => [{result: {ok: false, why: String(error.message || error).slice(0, 90)}}]);
        return (row || {}).result || {ok: false, why: "注入没返回"};
      };
      const step = async (label, run, waitMs) => {
        const result = await run().catch((error) => ({ok: false, why: String(error.message || error).slice(0, 80)}));
        await new Promise((resolve) => setTimeout(resolve, waitMs || 900));
        const next = await readState(result && result.frameId ? result.frameId : (state ? state.frameId : 0));
        attempts.push({step: label, result, count: next ? next.count : null,
          checked: next ? next.checked : null, text: next ? next.text : ""});
        if (next) state = next;
        return Boolean(next && next.count > 0);
      };
      let state = await readState(0);
      attempts.push({step: "read0", count: state ? state.count : null, checked: state ? state.checked : null,
        card: Boolean(state), html: state ? state.html : ""});
      if (!state) return {ok: false, why: "帧里没定位到目标卡片", attempts};
      const frameId = state.frameId;
      if (state.count > 0) return {ok: true, winner: "本来就已选中", attempts};
      // ① CDP 真鼠标：悬停缩略图右上角 → 勾选框显形 → 点它（最接近人手，放第一位）
      if (await step("cdp_mouse_checkbox", () => pickByTrustedMouse(), 1200)) {
        return {ok: true, winner: "cdp_mouse_checkbox", attempts};
      }
      // ② input 原生 click：受控组件的 onChange 会正常触发，也不会被 label 再翻一次
      if (await step("input.click", () => act(frameId, "input"))) return {ok: true, winner: "input.click", attempts};
      // ③ label.click()
      if (await step("label.click", () => act(frameId, "label"))) return {ok: true, winner: "label.click", attempts};
      // ④ 缩略图/封面上的合成点击
      if (await step("cover.click", () => act(frameId, "cover"))) return {ok: true, winner: "cover.click", attempts};
      // ⑤ React props.onClick 直接调用
      if (await step("react_props", () => act(frameId, "react"))) return {ok: true, winner: "react_props", attempts};
      return {ok: false, why: "五种点法都没让「确认上传」变成 1",
        frame: frameRect, frameId, attempts, html: state.html,
        loading: state.loading, empty: state.empty};
    };
    // ---- 弹层诊断与搜索（3.67.0）----
    // has_target 为 false 时回执里什么都看不到，只能靠猜；这里把「搜了什么 / 列表长什么样」
    // 每一步都记进 listLog / searchLog，失败回执里带出去。
    const listLog = [];
    const searchLog = [];
    let searchTries = 0;
    let listLoadedOnce = false;
    let lastSearchWord = "";
    const logList = (entry) => {
      listLog.push(entry);
      if (listLog.length > 8) listLog.shift();
    };
    /** 在弹层 iframe 的 MAIN world 里装接口录制器（只装一次）：搜索/点选那一刻的请求全记下来，可重放。 */
    const installRecorder = async () => {
      const rows = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        world: "MAIN",
        func: () => {
          if (window.__dshRecorder) return {already: true, at: location.href.slice(0, 60)};
          window.__dshRecorder = [];
          const push = (entry) => {
            try {
              window.__dshRecorder.push(entry);
              if (window.__dshRecorder.length > 300) window.__dshRecorder.shift();
            } catch (error) { /* 忽略 */ }
          };
          window.__dshPush = push;
          // bind(window)：不绑的话某些调用方会把 this 丢成 undefined，原生 fetch 直接抛 Illegal invocation，
          // 那一抛就把弹层的取数请求全打断了（列表会永远停在「数据加载中」）。
          const nativeFetch = window.fetch;
          if (typeof nativeFetch === "function") {
            const boundFetch = nativeFetch.bind(window);
            window.fetch = function (...args) {
              try {
                const target = args[0];
                const url = typeof target === "string" ? target : (target && target.url) || "";
                const init = args[1] || {};
                push({kind: "fetch", url: String(url).slice(0, 240), method: init.method || "GET",
                  body: String(init.body || "").slice(0, 6000), at: Date.now()});
              } catch (error) { /* 忽略 */ }
              const pending = boundFetch(...args);
              // publish 类请求要连响应一起留：只抓请求体只知道"发了什么"，
              // 抓不到 ret 就永远不知道平台为什么不让落位。
              try {
                // url 在上面那个 try 块里是块级作用域，这里必须重新取
                const watchUrl = typeof args[0] === "string" ? args[0] : (args[0] && args[0].url) || "";
                if (/publish|material|attach/i.test(String(watchUrl))) {
                  pending.then((response) => {
                    try {
                      response.clone().text().then((text) => push({kind: "fetch-resp",
                        url: String(watchUrl).slice(0, 240), resp: String(text).slice(0, 1500),
                        at: Date.now()})).catch(() => {});
                    } catch (error) { /* 忽略 */ }
                  }).catch(() => {});
                }
              } catch (error) { /* 忽略 */ }
              return pending;
            };
          }
          const proto = window.XMLHttpRequest && window.XMLHttpRequest.prototype;
          if (proto && !proto.__dshWrapped) {
            const originalOpen = proto.open;
            const originalSend = proto.send;
            proto.__dshWrapped = true;
            proto.open = function (method, url, ...rest) {
              this.__dsh = {kind: "xhr", method: String(method || "GET"), url: String(url || "").slice(0, 240)};
              return originalOpen.call(this, method, url, ...rest);
            };
            proto.send = function (body) {
              try {
                if (this.__dsh) push({...this.__dsh, body: String(body || "").slice(0, 6000), at: Date.now()});
                if (this.__dsh && /publish|material|attach/i.test(String(this.__dsh.url))) {
                  this.addEventListener("load", () => {
                    try {
                      push({kind: "xhr-resp", url: String(this.__dsh.url).slice(0, 240),
                        resp: String(this.responseText || "").slice(0, 1500), at: Date.now()});
                    } catch (error) { /* 忽略 */ }
                  });
                }
              } catch (error) { /* 忽略 */ }
              return originalSend.call(this, body);
            };
          }
          return {installed: true, at: location.href.slice(0, 80)};
        },
      }).catch(() => []);
      return (rows || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
    };
    /** 在录制器里打一个时间标记：能和录制到的请求按先后对齐（判断搜索到底有没有发请求）。 */
    const recorderMark = async (label) => {
      await chrome.scripting.executeScript({
        target: {tabId, allFrames: true}, world: "MAIN", args: [String(label)],
        func: (tag) => {
          try {
            if (typeof window.__dshPush === "function") window.__dshPush({kind: "mark", label: tag, at: Date.now()});
          } catch (error) { /* 忽略 */ }
          return true;
        },
      }).catch(() => []);
    };
    /** 弹层快照：还在「数据加载中」就别急着搜（搜了也会被后到的默认数据顶掉）。 */
    const readDialog = async () => {
      const rows = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        func: () => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const body = textOf(document.body);
          const cards = [...document.querySelectorAll(
            "[class*='card'], [class*='Card'], [class*='item'], [class*='Item']")]
            .filter(visible).filter((node) => node.getBoundingClientRect().width >= 120);
          return {
            at: location.href.slice(0, 90),
            dialog: /视频选择/.test(body),
            loading: /数据加载中|加载中/.test(body),
            empty: /暂无数据|暂无视频|没有找到|无相关内容/.test(body),
            tabs: [...document.querySelectorAll("li, div, span, [role='tab']")]
              .filter(visible).filter((node) => /^(全部|未分组|我的视频|官方)/.test(textOf(node)))
              .slice(0, 8)
              .map((node) => ({text: textOf(node).slice(0, 12),
                active: /active|selected|current/i.test(String(node.className || ""))})),
            buttons: [...document.querySelectorAll("button, [class*='btn']")].filter(visible)
              .map((node) => textOf(node).slice(0, 16)).filter(Boolean).slice(0, 8),
            cards: cards.length,
            card_texts: cards.map((node) => textOf(node).slice(0, 40)).filter(Boolean).slice(0, 5),
            inputs: [...document.querySelectorAll("input")].filter(visible)
              .map((node) => ({type: node.type || "", ph: String(node.getAttribute("placeholder") || "").slice(0, 20),
                value: String(node.value || "").slice(0, 30)})).slice(0, 6),
          };
        },
      }).catch(() => []);
      const list = (rows || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
      return list.find((row) => row.dialog) || (list.length ? list[0] : {dialog: false});
    };
    /** 点弹层左侧分组（默认可能停在「官方-客服视频」这种公域组，自己素材库的视频不在里面）。 */
    const clickGroup = async (label, selectorOnly = false) => {
      const rows = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true}, args: [String(label), selectorOnly],
        func: (name, selectorFrameOnly) => {
          if (selectorFrameOnly && !/video-selector/.test(location.href)) return {clicked: false};
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const hits = [...document.querySelectorAll("li, div, span, [role='tab'], [class*='menu'], [class*='item']")]
            .filter(visible).filter((node) => textOf(node) === name)
            .sort((left, right) => textOf(left).length - textOf(right).length);
          const node = hits[0];
          if (!node) return {clicked: false};
          const box = node.getBoundingClientRect();
          const base = {bubbles: true, cancelable: true, composed: true,
            clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
          for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
            const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
            node.dispatchEvent(new EventType(type, base));
          }
          if (typeof node.click === "function") node.click();
          return {clicked: true, text: textOf(node).slice(0, 16)};
        },
      }).catch(() => []);
      return (rows || []).map((row) => row.result || {}).find((row) => row.clicked) || {clicked: false};
    };
    /** 在弹层搜索框里填关键词，并把「填完后的实际 value」记下来（React 受控组件常见填不进去）。 */
    const searchDialog = async (word, why, selectorOnly = false) => {
      const rows = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true}, args: [String(word), selectorOnly],
        func: (text, selectorFrameOnly) => {
          if (selectorFrameOnly && !/video-selector/.test(location.href)) return {ok: false};
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const inputs = [...document.querySelectorAll("input")].filter(visible)
            .filter((node) => !/^(hidden|checkbox|radio|file|submit)$/i.test(String(node.type || "")));
          const input = inputs.find((node) => /搜索视频|视频名称|视频ID|名称|搜索/i
            .test(String(node.getAttribute("placeholder") || ""))) || inputs[0];
          if (!input) {
            return {ok: false, why: "这一帧没有搜索框", at: location.href.slice(0, 80),
              seen: inputs.map((node) => String(node.getAttribute("placeholder") || node.type || "")).slice(0, 6)};
          }
          const before = String(input.value || "");
          const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
          input.focus();
          setter.call(input, text);
          input.dispatchEvent(new Event("input", {bubbles: true}));
          input.dispatchEvent(new Event("change", {bubbles: true}));
          for (const type of ["keydown", "keypress", "keyup"]) {
            input.dispatchEvent(new KeyboardEvent(type, {key: "Enter", code: "Enter",
              keyCode: 13, which: 13, bubbles: true, cancelable: true}));
          }
          // 搜索框后面常有个放大镜图标；按 Enter 不生效时补点一下它
          let iconClicked = false;
          const holder = input.closest("div, form");
          if (holder) {
            const icon = [...holder.querySelectorAll("i, svg, button, span")].filter(visible)
              .find((node) => /search|suffix|icon/i.test(String(node.className || "")));
            if (icon) {
              const box = icon.getBoundingClientRect();
              icon.dispatchEvent(new MouseEvent("click", {bubbles: true, cancelable: true,
                clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window}));
              iconClicked = true;
            }
          }
          return {ok: String(input.value || "") === text, value: String(input.value || ""),
            placeholder: String(input.getAttribute("placeholder") || ""), before,
            cls: String(input.className || "").slice(0, 40), icon_clicked: iconClicked,
            at: location.href.slice(0, 90)};
        },
      }).catch(() => []);
      const list = (rows || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
      const hit = list.find((row) => row.ok) || list.find((row) => row.value !== undefined) || list[0] || {ok: false};
      searchLog.push({why, word, tries: searchTries, ...hit});
      if (searchLog.length > 8) searchLog.shift();
      await recorderMark(`search#${searchTries}:${String(word).slice(0, 20)}`);
      return hit;
    };
    const enterVideoSpace = async () => {
      const enter = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        func: () => {
          if (!/video-selector/.test(location.href)) return null;
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const hit = [...document.querySelectorAll("div, span, label, li")]
            .filter(visible).filter((node) => textOf(node) === "进入视频空间")[0];
          if (!hit) {
            return {clicked: false, cards: document.querySelectorAll("[class*='videoItem']").length,
              at: location.href.slice(0, 40)};
          }
          const checkbox = hit.closest("label")?.querySelector('input[type="checkbox"]');
          if (checkbox?.checked) return {clicked: true, already_checked: true};
          const box = (hit.closest("label") || hit).getBoundingClientRect();
          const base = {bubbles: true, cancelable: true, composed: true,
            clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
          for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
            const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
            hit.dispatchEvent(new EventType(type, base));
          }
          if (typeof hit.click === "function") hit.click();
          if (checkbox && !checkbox.checked) checkbox.click();
          return {clicked: true,
            cards: document.querySelectorAll("[class*='videoItem']").length,
            at: location.href.slice(0, 40)};
        },
      }).catch(() => []);
      const enterRows = (enter || []).map((row) => row?.result || {});
      progress("切到视频空间", enterRows.some((row) => row.clicked),
        JSON.stringify(enterRows.slice(0, 2)).slice(0, 150));
      return enterRows;
    };
    for (let waited = 0; waited < 80; waited += 1) {
      await new Promise((resolve) => setTimeout(resolve, 3000));
      if (exactFile) {
        if (uploadMode && !uploadPanelClosed) {
          const finishRows = await chrome.scripting.executeScript({
            target: {tabId, allFrames: true}, func: finishMainVideoFileUpload,
          }).catch(() => []);
          const upload = finishRows.map(row => row.result).find(result => result?.uploaded);
          if (upload) {
            if (upload.clicked || !uploadCompleted) {
              progress("完成本地上传", upload.clicked, upload.clicked ? "已点击「完成」" : "等待「完成」按钮可用");
            }
            uploadCompleted = true;
            uploadCovers = upload.covers;
            if (upload.clicked) {
              uploadPanelClosed = true;
              pickerReadyBeat = waited;
              // 「完成」之后平台才建立视频记录 → 紧接着抓 publish 接口拿数字 videoId
              completeCapture = await captureCompleteVideoId(tabId)
                .catch(() => ({id: "", bodies: []}));
              completeVideoId = completeCapture.id || "";
              progress("读到视频ID", Boolean(completeVideoId),
                completeVideoId
                  ? `videoId=${completeVideoId}`
                  : `没取到｜抓到 ${completeCapture.bodies.length} 个相关响应`);
            }
            continue;
          }
        }
        ready = await readUploadedCard({pick: resumeUploaded, covers: uploadCovers, freshUpload: uploadMode,
          cardKey: uploadCardKey, uploadTitle: foundUploadTitleSearch ? uploadTitle : "",
          previousCovers: beforeUpload && !beforeUpload.loading ? beforeUpload.keys : null});
        if (uploadMode && !uploadCompleted && ready?.newly_visible_exact) uploadCompleted = true;
        if (!resumeUploaded && !uploadCompleted) continue;
        if (pickerReadyBeat < 0) pickerReadyBeat = waited;
        if (ready?.has_target) {
          uploadCardKey = ready.key || uploadCardKey;
          uploadTitle = ready.title || uploadTitle;
        }
        if (ready?.selected || ready?.reviewing || ready?.rejected
          || (uploadMode && ready?.has_target && !ready.loading)) break;
        // 新上传时先检查当前列表。审核中的文件可能还无法通过搜索找到。
        const pickerWait = waited - pickerReadyBeat;
        if (!resumeUploaded && pickerWait >= 4) break;
        if (resumeUploaded && pickerWait >= 9) break;
        if (resumeUploaded && ready?.found && !ready.loading && !ready.has_target && pickerWait >= 2) {
          if (!selectedAll) {
            selectedAll = true;
            await clickGroup("全部", true);
            continue;
          }
          if (searchedFilename) continue;
          searchedFilename = true;
          const searchName = uploadTitle || fileName.replace(/\.[A-Za-z0-9]{2,5}$/, "");
          const result = await searchDialog(searchName, "按原文件名查找", true);
          foundUploadTitleSearch = Boolean(uploadTitle && result.ok);
          progress("按原文件名查找", result.ok, searchName);
        }
        continue;
      }
      const framesResult = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        args: [wantStem, cardClickedOnce, pickAny, uploadMode],
        func: (stem, alreadyClicked, pickAnyFlag, uploadModeFlag) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          // 本地上传面板里的卡片比素材库列表小（约 100px 宽），uploadMode 下把门槛降到 60 才认得出
          const minWidth = uploadModeFlag ? 60 : 120;
          const cards = [...document.querySelectorAll(
            "[class*='card'], [class*='Card'], [class*='item'], [class*='Item'], [class*='videoItem'], [class*='Video']")]
            .filter(visible).filter((node) => node.getBoundingClientRect().width >= minWidth);
          const hasTarget = pickAnyFlag
            ? cards.some((node) => (node.querySelector("img") || node.querySelector('input[type="checkbox"]'))
              && !node.querySelector('input[type="file"]'))
            : (stem ? cards.some((node) => textOf(node).includes(stem)) : false);
          // 自己刚传的那张卡片：还在「审核中」时平台不给勾，必须等它过审
          const mineNode = stem
            ? cards.filter((node) => textOf(node).includes(stem))
              .sort((left, right) => {
                const a = left.getBoundingClientRect();
                const b = right.getBoundingClientRect();
                return a.width * a.height - b.width * b.height;
              })[0]
            : null;
          const mine = mineNode ? {
            text: textOf(mineNode).slice(0, 60),
            reviewing: /审核中|转码中|处理中/.test(textOf(mineNode)),
            has_checkbox: Boolean(mineNode.querySelector('input[type="checkbox"]')),
            w: Math.round(mineNode.getBoundingClientRect().width),
          } : null;
          // 和判定同一瞬间就把卡片点掉：先按文字挑最小的一层卡片，点它中心偏上（缩略图）
          let clickedCard = false;
          let cardCls = "";
          let reviewing = false;
          let cardSnap = "";
          if (hasTarget) {
            const sample = cards.filter((node) => pickAnyFlag || textOf(node).includes(stem))
              .sort((left, right) => {
                const a = left.getBoundingClientRect();
                const b = right.getBoundingClientRect();
                return b.width * b.height - a.width * a.height;
              })[0];
            if (sample) {
              cardSnap = String(sample.outerHTML || "")
                .replace(/\s+/g, " ")
                .replace(/(class|style)="[^"]{60,}"/g, "$1=\"…\"")
                .slice(0, 500);
            }
          }
          if (hasTarget) {
            // 只观测（判断是不是审核中），点击交给编排层的「分步试选片」，
            // 否则一拍里的合成点击会先把 cardClickedOnce 置真，分步试选片就再也不会跑。
            const target = cards
              .filter((node) => pickAnyFlag || textOf(node).includes(stem))
              .filter((node) => node.querySelector("img"))
              .sort((left, right) => {
                const a = left.getBoundingClientRect();
                const b = right.getBoundingClientRect();
                return a.width * a.height - b.width * b.height;
              })[0];
            if (target) {
              reviewing = /审核中|转码中|处理中/.test(textOf(target));
              cardCls = String(target.className || "").slice(0, 40);
            }
          }
          const button = [...document.querySelectorAll("button, div, span, [class*='btn']")]
            .filter(visible)
            .filter((node) => /确认上传\s*[（(]?\s*\d+/.test(textOf(node)))
            .sort((left, right) => textOf(left).length - textOf(right).length)[0];
          if (!button) {
            return {found: false, has_target: hasTarget, mine, reviewing, clicked_card: clickedCard, card_cls: cardCls, card_snap: cardSnap,
              at: location.href.slice(0, 70), card_count: cards.length,
              loading: /数据加载中|加载中/.test(document.body.innerText || ""),
              dialog: /视频选择|全部/.test(document.body.innerText || "")};
          }
          const match = textOf(button).match(/确认上传\s*[（(]?\s*(\d+)/);
          const count = match ? Number(match[1]) : 0;
          const disabled = /disabled/i.test(String(button.className || ""))
            || button.disabled === true || button.getAttribute("aria-disabled") === "true";
          const box = button.getBoundingClientRect();
          return {found: true, count, disabled, has_target: hasTarget, mine, reviewing, clicked_card: clickedCard, card_cls: cardCls, card_snap: cardSnap, dialog: true,
            at: location.href.slice(0, 70), card_count: cards.length,
            loading: /数据加载中|加载中/.test(document.body.innerText || ""),
            empty: /暂无数据|暂无视频|没有找到/.test(document.body.innerText || ""),
            x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2),
            text: textOf(button).slice(0, 20),
            grid: [...document.querySelectorAll("[class*='card'], [class*='Card'], [class*='item'], [class*='Item']")]
              .filter(visible).slice(0, 4)
              .map((node) => textOf(node).slice(0, 40)),
            uploading: /上传中|%/.test(document.body.innerText || "")};
        },
      }).catch(() => []);
      const rows = (framesResult || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
      ready = rows.find((row) => row.found) || rows.find((row) => row.dialog)
        || {found: false};
      logList({beat: waited, phase: "beat", found: Boolean(ready.found), has_target: Boolean(ready.has_target),
        count: ready.count, disabled: ready.disabled, reviewing: Boolean(ready.reviewing),
        cards: ready.card_count, loading: Boolean(ready.loading), empty: Boolean(ready.empty),
        frame: ready.frameId, at: ready.at || ""});
      if (ready.clicked_card) cardClickedOnce = true;
      if (ready.found && ready.count > 0 && !ready.disabled) break;
      // 硬门槛：列表里还没有目标卡片时绝不进选片分支（点空的卡片只会白烧时间）
      if (!uploadMode && !ready.has_target && waited % 5 === 4 && waited > 2) {
        progress("等目标卡片出现", false,
          `列表里还没出现名字含「${wantStem}」的卡片：卡片 ${ready.card_count || 0} 张`
          + `${ready.loading ? "｜仍在加载" : ""}${ready.empty ? "｜列表空" : ""}`
          + `｜已搜 ${searchTries} 次｜${String(ready.at || "").slice(0, 60)}`);
      }
      if (ready.has_target && waited % 10 === 5) {
        progress("等你点一下卡片", false,
          "视频已在列表里（已按商品ID搜索），点一下卡片缩略图即可；扩展会自动点「确认上传」并回查");
      }
      if (waited === 0) {
        // 录制器越早装越好：搜索/点选那一刻的请求都要能录下来（人工点一次就能出样本，之后按 URL+body 重放）
        const installed = await installRecorder();
        logList({beat: waited, phase: "recorder",
          frames: installed.map((row) => ({frame: row.frameId, ok: Boolean(row.installed || row.already)}))});
      }
      // 列表还在「数据加载中」就别搜：这时候搜，默认数据一回来就把搜索结果顶掉，has_target 永远是 false
      if (!listLoadedOnce && waited >= 1) {
        const snapshot = await readDialog();
        if (snapshot && snapshot.dialog && !snapshot.loading) {
          listLoadedOnce = true;
          logList({beat: waited, phase: "list_loaded", cards: snapshot.cards,
            tabs: (snapshot.tabs || []).map((row) => row.text), card_texts: snapshot.card_texts});
        } else if (waited % 6 === 0) {
          logList({beat: waited, phase: "still_loading", dialog: Boolean(snapshot && snapshot.dialog),
            loading: Boolean(snapshot && snapshot.loading), cards: (snapshot || {}).cards || 0});
        }
      }
      // 目标卡片没出现就隔 10 拍重搜一次（最多 4 次）：一次没搜到就放弃是 3.66 的老毛病
      // 第一搜无条件做：pick_any 下 has_target 一开始就为真，靠它判断就永远不会去填搜索框
      const needSearch = !uploadMode && ((searchTries === 0 && waited >= 2)
        || (!ready.has_target && searchTries < 4 && waited > 2 && waited % 10 === 2));
      if (needSearch) {
        searchTries += 1;
        const group = await clickGroup("全部");
        await new Promise((resolve) => setTimeout(resolve, 900));
        // 指定了视频ID且要「直接挑第一条」时，第一次就用视频ID（商品ID会把该商品所有视频搜出来，挑错）
        const videoFirst = Boolean(searchAlt) && pickAny;
        const searchWord = videoFirst
          ? (searchTries === 1 ? searchAlt : productId)
          : ((searchTries % 2 === 1 || !searchAlt) ? productId : searchAlt);
        const searched = await searchDialog(searchWord, searchTries === 1 ? "首搜" : "重搜");
        progress("搜索商品ID", Boolean(searched.ok),
          `第 ${searchTries} 次填「${searchWord}」${searchWord === searchAlt ? "（视频ID）" : "（商品ID）"}`
          + `→ 框内「${String(searched.value || "")}」`
          + (group.clicked ? "（已点左侧「全部」）" : "（左侧没点到「全部」）")
          + (searched.why ? `｜${searched.why}` : ""));
        lastSearchWord = searchWord;
        await new Promise((resolve) => setTimeout(resolve, 2800));
        // --inspect：只把搜到的卡片名字 dump 出来，不选不传
        if (payload.inspect_only) {
          const dumped = await chrome.scripting.executeScript({
            target: {tabId, allFrames: true},
            func: () => {
              if (!/video-selector/.test(location.href)) return null;
              const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
              const cards = [...document.querySelectorAll(
                "[class*='videoItem'], [class*='card'], [class*='Card'], [class*='item']")]
                .filter((node) => {
                  const box = node.getBoundingClientRect();
                  return box.width >= 100 && box.height >= 100;
                })
                .map((node) => ({
                  text: textOf(node).slice(0, 40),
                  titles: [...node.querySelectorAll("[title], img[alt]")]
                    .map((child) => String(child.getAttribute("title") || child.getAttribute("alt") || ""))
                    .filter(Boolean).slice(0, 3),
                  cls: String(node.className || "").slice(0, 40)}))
                .filter((row) => row.text)
                .slice(0, 12);
              return {cards, at: location.href.slice(0, 70)};
            },
          }).then((rows) => (rows || []).map((row) => row.result).find(Boolean) || {})
            .catch(() => ({}));
          await reportResult({
            state: "ok",
            message: `只查不挂：按「${lastSearchWord}」搜到 ${(dumped.cards || []).length} 张卡片`,
            facts: {inspect_only: true, search_word: lastSearchWord, dumped},
          });
          return;
        }
        const after = await readDialog();
        logList({beat: waited, phase: "after_search", tries: searchTries, loading: after.loading,
          empty: after.empty, cards: after.cards, card_texts: after.card_texts,
          value: searched.value, icon_clicked: searched.icon_clicked});
      }
      if (waited === 1) {
        const enterRows = await enterVideoSpace();
        logList({beat: waited, phase: "enter_space", rows: enterRows.slice(0, 2)});
      }
      // 选片：分步试（input.click → CDP 真鼠标 → label → 合成覆盖层 → React props），
      // 一次运行就能看出哪种点法真的让「确认上传(N)」变成 1。
      const listReady = Boolean(ready && ready.has_target);
      if (listReady && ready.reviewing) {
        // 新上传的素材先是「审核中」，点它只会弹提示层；等过审后再跑第二段即可
        progress("素材审核中", false, "列表里的成片还在审核中/转码中，这次不点；过审后重跑第二段");
        break;
      }
      // pick_any 时必须先让搜索跑完再选，否则选中的是弹层默认列表第一条
      // uploadMode 下：自己刚传的成片还在「审核中」时平台不给勾，点了也白点，等它过审
      if (listReady && !cardClickedOnce && (!pickAny || searchTries > 0)
        && !(uploadMode && ready.mine && ready.mine.reviewing)) {
        cardClickedOnce = true;
        stagedBeat = waited;
        const staged = await pickCardStaged();
        cardPick = {...(cardPick || {}), staged};
        progress("分步试选片", staged.ok,
          staged.ok ? `成功：${staged.winner}` : String(staged.why || "") + "｜"
            + (staged.attempts || []).map((row) => `${row.step}=${row.count}`).join(" / "));
      }
      // 分步试完再等两拍还没变 1 就收工：不然后面几十拍全是空转（一次迭代多花 3 分钟）
      if (cardClickedOnce && stagedBeat >= 0 && waited > stagedBeat + 2 && !(ready && ready.count > 0)) {
        break;
      }
      // uploadMode 下不能因为「这一拍没读到确认上传按钮」就收工：上传/转码期间弹层会短暂换样子
      if (!ready.found && waited > (uploadMode ? 55 : 12)) break;
      if (uploadMode && waited % 4 === 3) {
        progress("等上传完成", false,
          `确认上传(${ready.count || 0})｜uploading=${Boolean(ready.uploading)}`
          + `｜卡片 ${ready.card_count || 0} 张`
          + (ready.mine
            ? `｜我的成片「${String(ready.mine.text || "").slice(0, 30)}」${ready.mine.reviewing ? "审核中" : "可勾选"}`
            : "｜列表里还没出现我的成片"));
      }
    }
    const uploadEvidence = {
      upload_ui_confirmed: resumeUploaded || uploadCompleted,
      upload_title: uploadTitle,
      upload_covers: uploadCovers,
      upload_card_key: uploadCardKey,
    };
    if (exactFile && uploadEvidence.upload_ui_confirmed && (uploadMode || !ready?.selected)) {
      const waitingForReview = uploadMode || (!ready?.ambiguous && (ready?.reviewing || !ready?.selectable));
      if (ready?.rejected || waitingForReview) {
        closeTabAfterRun = true;
        // 审核中不等于不能挂：平台对 itemvideo.save 不校验素材审核状态（2026-12-12 实测
        // 素材还在审核中，save 依然 errorCode 0、坑位 4→5）。所以这里先试协议直挂，
        // 拿不到 videoId 才退回「等审核」。
        let reviewVideoId = completeVideoId || (injected && injected.material_id) || "";
        if (!reviewVideoId) {
          // 续传轮不会上传，也就没有上传响应可抓 → 直接从那张「审核中」的卡片上取 ID
          reviewVideoId = await videoIdFromCardDom(tabId, wantStem);
          progress("从卡片读素材ID", Boolean(reviewVideoId),
            reviewVideoId ? `videoId=${reviewVideoId}` : "卡片 DOM 里没找到素材ID");
        }
        if (!ready?.rejected && reviewVideoId) {
          progress("协议直挂（审核中）", true,
            `素材审核中，直接用 videoId=${reviewVideoId} 走 reference + save`);
          // 顺序很重要：先 reference 把视频放进该商品的【草稿位】，再 save 落库。
          // 之前只发 save 被平台拒（UNKNOWN_FAIL_CODE），因为视频还没进这条商品的草稿集。
          const refReply = await mtopRequest("mtop.taobao.seller.content.material.reference",
            {materialId: Number(reviewVideoId), business: "pc_sell_detailfirstvideo"},
            {timeout: 20000});
          const refOk = /SUCCESS/i.test(String(refReply.ret || ""));
          progress("协议 reference（草稿位）", refOk, refReply.ret || refReply.error || "未知");
          const saveNow = await saveItemVideosProtocol(productId, reviewVideoId,
            payload.video_type || "宝贝讲解", tabId);
          const okNow = Boolean(saveNow.ok);
          await reportResult({
            state: okNow ? "ok" : "awaiting_review",
            error_type: okNow ? "" : "attach_review_waiting",
            message: okNow
              ? `商品 ${productId} 的主图视频已挂载（素材审核中，协议 reference+save 完成）｜videoId=${reviewVideoId}`
              : `素材审核中，协议挂位未完成：save errorCode=${saveNow.error_code ?? "-"}`
                + `${saveNow.error_message ? `｜${saveNow.error_message}` : ""}`
                + `｜reference ${refOk ? "成功" : "失败： " + (refReply.ret || "")}`,
            ...uploadEvidence,
            facts: {product_id: productId, state: ready, save: saveNow,
              reference: {ok: refOk, ret: refReply.ret, response: JSON.stringify(refReply.result || {}).slice(0, 500)},
              video_id: reviewVideoId, slot: slotInfo, steps: stepLog,
              complete_capture: completeCapture,
              injected: {ok: injected.ok, material_id: injected.material_id, net: injected.net,
                upload_urls: injected.upload_urls, all_urls: injected.all_urls,
                bodies: injected.bodies, requests: injected.requests}},
          });
          return;
        }
        const receipt = {
          state: ready?.rejected ? "review_rejected" : "awaiting_review",
          error_type: ready?.rejected ? "attach_review_rejected" : "attach_review_waiting",
          message: ready?.rejected ? "千牛显示该视频审核未通过"
            : ready?.reviewing ? "千牛仍在审核或转码，等待素材可选"
            : "视频已上传，稍后检查素材并挂载",
          ...uploadEvidence,
          facts: {product_id: productId, state: ready, slot: slotInfo, steps: stepLog,
            injected: {ok: injected.ok, material_id: injected.material_id, net: injected.net,
              upload_urls: injected.upload_urls, all_urls: injected.all_urls,
              bodies: injected.bodies, tried: injected.tried}},
        };
        // 素材已进千牛。即使本机回执暂时发不出去，重领原任务时也先补回执。
        if (uploadMode) await chrome.storage.local.set({[uploadReceiptKey]: receipt}).catch(() => {});
        if (await reportResult(receipt) && uploadMode) {
          await chrome.storage.local.remove(uploadReceiptKey).catch(() => {});
        }
        return;
      }
    }
    if (!(ready && ready.count)) {
      let shotAttached = false;
      try {
        await chrome.debugger.attach({tabId}, "1.3");
        shotAttached = true;
        await chrome.debugger.sendCommand({tabId}, "Page.enable").catch(() => {});
      } catch { shotAttached = false; }
      if (shotAttached) {
        const saved = await snapShot(config, {tabId}, "attach-pick-failed").catch(() => "");
        try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
        if (saved) cardPick = {...(cardPick || {}), shot: saved};
      }
    }
    const recorded = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      world: "MAIN",
      func: () => (window.__dshRecorder || []).slice(-12),
    }).then((rows) => (rows || []).map((row) => ({frameId: row.frameId, calls: row.result || []}))
      .filter((row) => (row.calls || []).length)).catch(() => []);
    progress("勾选成片", Boolean(ready && ready.count),
      `确认上传(${(ready && ready.count) || 0})｜${String(ready && ready.grid ? ready.grid.join(" / ") : "")}`.slice(0, 180));
    if (exactFile && (!uploadEvidence.upload_ui_confirmed || !ready?.selected)) {
      const reason = ready?.reviewing ? "素材仍在审核或转码"
        : ready?.collisions > 1 ? "找到多条相似素材，无法确认本次文件"
        : ready?.has_target ? "找到对应素材，千牛尚未确认勾选"
        : uploadMode && !uploadCompleted ? "未取得千牛的上传完成确认"
        : "视频选择列表中未找到能确认身份的素材";
      await reportResult({
        state: "pending_attach", error_type: "attach_upload_pending",
        message: `${reason}（${fileName}），可以再次按原文件补挂`,
        ...uploadEvidence,
        facts: {product_id: productId, video_path: videoPath, upload_completed: uploadCompleted,
          upload_covers: uploadCovers, injected, slot: slotInfo, state: ready, shot: cardPick?.shot, steps: stepLog},
      });
      return;
    }
    if (!ready || !ready.found || !ready.count || ready.disabled) {
      const structure = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        func: () => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          return [...document.querySelectorAll("[class*='video'], [class*='Video'], [class*='card'], [class*='Card'], [class*='check']")]
            .filter(visible)
            .slice(0, 26)
            .map((node) => {
              const box = node.getBoundingClientRect();
              return {tag: node.tagName.toLowerCase(), cls: String(node.className || "").slice(0, 46),
                text: textOf(node).slice(0, 24), w: Math.round(box.width), h: Math.round(box.height),
                x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2),
                at: location.href.slice(0, 40)};
            });
        },
      }).catch(() => []);
      const human = Boolean(ready && ready.has_target);
      await reportResult({
        state: human ? "needs_human_pick" : "failed",
        error_type: human ? "waiting_human_pick" : "attach_upload_pending",
        message: human
          ? `视频已在「视频选择」列表里（商品 ${productId}，已按商品ID/视频ID搜索），但自动选中没成功：`
            + `请在弹层里点一下卡片缩略图，扩展会自动完成确认上传与回查。`
          : (uploadMode
            ? `本地上传已塞入，但弹层没出现可确认的视频（确认上传(${(ready && ready.count) || 0})`
              + `｜uploading=${Boolean(ready && ready.uploading)}｜弹层状态：${JSON.stringify(ready || {})}）`
            : `视频没传完或没选中（弹层状态：${JSON.stringify(ready || {})}）`),
        facts: {product_id: productId, video_path: videoPath, state: ready,
          injected, card_pick: cardPick, recorded, slot: slotInfo, steps: stepLog,
          want_stem: wantStem, search_tries: searchTries, list_loaded_once: listLoadedOnce,
          search_log: searchLog, list_log: listLog,
          // 卡片已经在列表里时结构 dump 没用了，留着只会把回执撑到截断
          structure: (ready && ready.has_target) ? []
            : (structure || []).map((row) => ({frameId: row.frameId, nodes: row.result}))},
      });
      return;
    }

    // 7. 提交：弹层在选中成片后会切到「视频检测 / 视频擦除」优化页，
    //    直接点「确认上传(N)」不落地，要先点「无需优化，直接上传」。
    // 弹层 iframe 在主帧里的位置（CDP 真鼠标的坐标基准）
    const selectorFrames = async () => chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const viewport = {w: window.innerWidth, h: window.innerHeight};
        const frames = [...document.querySelectorAll("iframe")]
          .filter((node) => /video-selector/.test(node.src || ""))
          .map((node) => {
            const rect = node.getBoundingClientRect();
            return {left: Math.round(rect.left), top: Math.round(rect.top),
              width: Math.round(rect.width), height: Math.round(rect.height),
              scale: Number((rect.width / (node.offsetWidth || rect.width || 1)).toFixed(3)) || 1};
          })
          // 只看真正露在窗口里的那个：屏幕上可能叠着好几个 video-selector iframe
          .filter((row) => row.width > 40 && row.height > 40)
          .sort((left, right) => right.width * right.height - left.width * left.height);
        return {viewport, frames};
      },
    }).then((rows) => (rows || [])[0]?.result || {frames: [], viewport: {w: 0, h: 0}})
      .catch(() => ({frames: [], viewport: {w: 0, h: 0}}));
    /** 在弹层 iframe 里按文字找真正的按钮元素（<button>/[role=button]/<a>），返回中心坐标 */
    const findDialogButton = async (pattern) => chrome.scripting.executeScript({
      target: {tabId, allFrames: true}, args: [String(pattern)],
      func: (want) => {
        if (!/video-selector/.test(location.href)) return null;
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const re = new RegExp(want);
        const button = [...document.querySelectorAll("button, [role='button'], a")]
          .filter(visible).filter((node) => re.test(textOf(node)))
          .sort((left, right) => textOf(left).length - textOf(right).length)[0];
        if (!button) return null;
        const box = button.getBoundingClientRect();
        return {text: textOf(button).slice(0, 26), tag: button.tagName.toLowerCase(),
          cls: String(button.className || "").slice(0, 60),
          disabled: /disabled/i.test(String(button.className || "")) || button.disabled === true,
          x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2),
          w: Math.round(box.width), h: Math.round(box.height), frame_w: window.innerWidth};
      },
    }).then((rows) => (rows || []).map((row) => row.result).find(Boolean) || null).catch(() => null);
    const clickDialogJs = async (pattern) => chrome.scripting.executeScript({
      target: {tabId, allFrames: true}, args: [String(pattern)],
      func: (want) => {
        if (!/video-selector/.test(location.href)) return {clicked: false};
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const re = new RegExp(want);
        const button = [...document.querySelectorAll("button, [role='button'], a")]
          .filter(visible).filter((node) => re.test(textOf(node)))
          .sort((left, right) => textOf(left).length - textOf(right).length)[0];
        if (!button) return {clicked: false, why: `没有文字匹配 ${want} 的按钮`};
        button.click();
        return {clicked: true, js: true, text: textOf(button).slice(0, 26)};
      },
    }).then((rows) => (rows || []).map((row) => row.result || {}).find((row) => row.clicked)
      || {clicked: false}).catch(() => ({clicked: false}));
    /** 先 JS 点真正的按钮（React 的 onClick 不认 isTrusted，够用），不行再用 CDP 真鼠标 */
    const clickDialogButton = async (pattern) => {
      const found = await findDialogButton(pattern);
      if (!found) return {clicked: false, why: `弹层里没有文字匹配 ${pattern} 的按钮`};
      const first = await clickDialogJs(pattern);
      await new Promise((resolve) => setTimeout(resolve, 2000));
      if (!(await dialogOpen())) return {...found, ...first, clicked: true, via: "js", closed: true};
      const {frames, viewport} = await selectorFrames();
      const tried = [];
      for (const frame of frames) {
        const x = Math.round(frame.left + found.x * frame.scale);
        const y = Math.round(frame.top + found.y * frame.scale);
        if (x < 0 || y < 0 || x > viewport.w || y > viewport.h) {
          tried.push({x, y, skip: "越界"});
          continue;
        }
        try {
          await chrome.debugger.attach({tabId}, "1.3");
          const base = {button: "left", clickCount: 1, buttons: 1};
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent", {type: "mouseMoved", x, y, buttons: 0});
          await new Promise((resolve) => setTimeout(resolve, 120));
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent", {type: "mousePressed", x, y, ...base});
          await new Promise((resolve) => setTimeout(resolve, 90));
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
            {type: "mouseReleased", x, y, ...base, buttons: 0});
          tried.push({x, y, sent: true});
        } catch (error) {
          tried.push({x, y, error: String(error.message || error).slice(0, 60)});
        } finally {
          try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
        }
        await new Promise((resolve) => setTimeout(resolve, 2000));
        if (!(await dialogOpen())) return {...found, clicked: true, via: "cdp", x, y, closed: true, tried};
      }
      return {...found, ...first, clicked: false, via: "none", tried,
        why: "JS 和真鼠标都点了，弹层没关"};
    };

    /** 提交推进：① 确认上传(N) → ② 优化页出现就点「无需优化，直接上传」→ ③ 还开着再确认一次 */
    const dialogOpen = async () => chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => /video-selector/.test(location.href)
        && /确认上传|无需优化|重选视频/.test((document.body.innerText || "").replace(/\s+/g, " ")),
    }).then((rows) => (rows || []).some((row) => row.result === true)).catch(() => false);
    const readOptimizePanel = async () => chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        if (!/video-selector/.test(location.href)) return null;
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const body = textOf(document.body);
        return {has_optimize: /视频检测|视频擦除|一键过审|一键擦除|无需优化/.test(body),
          skip_text: [...document.querySelectorAll("button, a, span, div")].filter(visible)
            .map((node) => textOf(node))
            .filter((item) => item && item.length <= 26 && /无需优化|直接上传/.test(item)).slice(0, 4),
          buttons: [...document.querySelectorAll("button")].filter(visible)
            .map((node) => textOf(node).slice(0, 22)).filter(Boolean).slice(0, 10),
          body: body.slice(0, 160)};
      },
    }).then((rows) => (rows || []).map((row) => row.result).find(Boolean) || null).catch(() => null);
    /** 所有帧里和「提交」相关的可点文字（按钮/链接/文本层都收） */
    const dumpSubmitTargets = async () => chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        if (!/^https?:/.test(location.href)) return null;
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const items = [...document.querySelectorAll("button, a, [role='button'], span, div")]
          .filter(visible)
          .map((node) => ({text: textOf(node), tag: node.tagName.toLowerCase(),
            cls: String(node.className || "").slice(0, 34)}))
          .filter((row) => row.text && row.text.length <= 26
            && /无需优化|直接上传|确认上传|一键过审|重选视频|手动优化/.test(row.text))
          .slice(0, 10);
        return {url: location.href.slice(0, 90), items};
      },
    }).then((rows) => (rows || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}))
      .filter((row) => row && (row.items || []).length)).catch(() => []);
    /** 按文字点（span/div/a/button 都试，取文字最短那层，再往上找可点容器） */
    const clickText = async (patterns) => chrome.scripting.executeScript({
      target: {tabId, allFrames: true}, args: [patterns],
      func: (wanted) => {
        if (!/^https?:/.test(location.href)) return {clicked: false};
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const hits = [];
        for (const node of document.querySelectorAll("button, a, [role='button'], span, div")) {
          if (!visible(node)) continue;
          const text = textOf(node);
          if (!text || text.length > 26) continue;
          if (!wanted.some((pattern) => new RegExp(pattern).test(text))) continue;
          hits.push({node, text});
        }
        hits.sort((left, right) => left.text.length - right.text.length);
        const hit = hits[0];
        if (!hit) return {clicked: false, why: `没有文字匹配 ${wanted.join("/")} 的元素`};
        const clickable = hit.node.closest("button, [role='button'], a") || hit.node;
        clickable.click();
        return {clicked: true, text: hit.text.slice(0, 26), tag: clickable.tagName.toLowerCase(),
          cls: String(clickable.className || "").slice(0, 50), at: location.href.slice(0, 60)};
      },
    }).then((rows) => (rows || []).map((row) => row.result || {}).find((row) => row.clicked)
      || {clicked: false}).catch(() => ({clicked: false}));
    const dialogStillOpen = async () => {
      const frames = await dumpSubmitTargets();
      return frames.some((row) => (row.items || []).some((item) => /确认上传|无需优化|重选视频/.test(item.text)));
    };
    // 场景判断：弹层自己给的提示里带「待优化 / 优化后即可上传 / N 个问题」就是需要优化那种
    const scenario = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        if (!/video-selector/.test(location.href)) return null;
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const body = textOf(document.body);
        if (!/确认上传/.test(body)) return null;
        const needOptimize = /待优化|优化后即可上传|封面主体不完整|画质清晰度|\d+\s*个问题/.test(body);
        const hint = (body.match(/[^ ]{0,26}(待优化|优化后即可上传|封面主体不完整|画质清晰度|\d+\s*个问题)[^ ]{0,26}/)
          || [""])[0].slice(0, 90);
        return {needs_optimize: needOptimize, hint,
          confirm_text: (body.match(/确认上传\s*\(\s*\d+\s*\)/) || [""])[0]};
      },
    }).then((rows) => (rows || []).map((row) => row.result).find(Boolean)
      || {needs_optimize: false, hint: ""}).catch(() => ({needs_optimize: false, hint: ""}));
    progress("判断视频场景", true, scenario.needs_optimize
      ? `需要优化场景（${scenario.hint || "检测到质量问题"}）→ 提交后要走「无需优化，直接上传」`
      : "无需优化场景 → 直接点「确认上传(N)」即可");
    let confirmClick = {clicked: false};
    let skipOptimize = {clicked: false};
    let submitTrace = [];
    let submitDone = false;
    let confirmTries = 0;
    let skipTries = 0;
    // 用 CDP 的 Network 域抓 publish 整包：页面（mtop SDK）可能缓存了原生 fetch 引用，
    // MAIN world 包一层 window.fetch 不一定拦得住，所以两条路都留，CDP 优先。
    const netTraces = [];
    let netAttached = false;
    let netAttachError = "";
    let netTotal = 0;
    const netSeen = [];
    const onNetEvent = (source, method, params) => {
      if (source.tabId !== tabId) return;
      if (method === "Network.requestWillBeSent") {
        const req = params.request || {};
        const reqUrl = String(req.url || "");
        netTotal += 1;
        if (netSeen.length < 12) netSeen.push(reqUrl.slice(0, 120));
        if (/gm\.mmstat\.com|\.png|\.jpg|\.jpeg|\.webp|\.css|\.js$/.test(reqUrl)) return;
        if (!/mtop\.taobao\.seller|h5api\.m\.taobao\.com|seller_rapid|sucai|material|publish|attach|video|sale\.taobao\.com|qn\.taobao\.com|yinhe/i
          .test(reqUrl)) return;
        netTraces.push({requestId: params.requestId, method: req.method || "GET",
          url: reqUrl.slice(0, 3000), postData: String(req.postData || "").slice(0, 9000)});
      } else if (method === "Network.responseReceived") {
        const hit = netTraces.find((row) => row.requestId === params.requestId);
        if (hit) hit.status = (params.response || {}).status;
      } else if (method === "Network.loadingFailed") {
        const hit = netTraces.find((row) => row.requestId === params.requestId);
        if (hit) hit.status = `failed:${params.errorText || ""}`.slice(0, 60);
      }
    };
    const startNetCapture = async () => {
      // attach 经常被「上一步刚用完调试器、detach 还没落地」挡住 → 重试几次再放弃。
      for (let attempt = 0; attempt < 5 && !netAttached; attempt += 1) {
        try {
          await chrome.debugger.attach({tabId}, "1.3");
          netAttached = true;
          chrome.debugger.onEvent.addListener(onNetEvent);
          await chrome.debugger.sendCommand({tabId}, "Network.enable");
        } catch (error) {
          netAttached = false;
          netAttachError = `第${attempt + 1}次：${String((error && error.message) || error).slice(0, 120)}`;
          await new Promise((resolve) => setTimeout(resolve, 600));
        }
      }
    };
    const stopNetCapture = async () => {
      const out = [];
      // 过滤器放宽后会抓到很多接口，而真正要看的（itemvideo.save / reference / 视频列表）
      // 往往排在后面 → 按重要度排序再取前 20 条，并压缩字段避免撑爆回执上限。
      const rank = (url) => (/itemvideo\.save/i.test(url) ? 0
        : /material\.reference/i.test(url) ? 1
          : /video/i.test(url) ? 2 : 3);
      const ordered = netTraces.slice().sort((left, right) => rank(left.url) - rank(right.url));
      for (const row of ordered.slice(0, 20)) {
        let response = "";
        try {
          const body = await chrome.debugger.sendCommand({tabId}, "Network.getResponseBody",
            {requestId: row.requestId});
          response = String((body && body.body) || "").slice(0, 900);
        } catch (error) { /* 响应体可能已丢 */ }
        out.push({method: row.method, url: row.url.slice(0, 800), status: row.status,
          postData: String(row.postData || "").slice(0, 2500), response});
      }
      try { chrome.debugger.onEvent.removeListener(onNetEvent); } catch (error) { /* 忽略 */ }
      if (netAttached) {
        try { await chrome.debugger.detach({tabId}); } catch (error) { /* 已断开 */ }
      }
      return out;
    };
    await startNetCapture();
    if (payload.manual_capture) {
      // 人工确认抓包：弹层已开、卡已勾好，等人点一下「确认上传」，这一步能拿到
      // 真正会落位的请求（自动合成点击发出的是同一接口但平台不认）。
      progress("等待人工确认", true,
        "请依次点「确认上传」→「发布」，两步都抓到就结束（最多等 240 秒）");
      const manualDeadline = Date.now() + 240000;
      while (Date.now() < manualDeadline) {
        await new Promise((resolve) => setTimeout(resolve, 2500));
        // 等到「发布」那一下真发出 itemvideo.save 才收工；只看到 reference 不算完。
        if (netTraces.some((row) => /itemvideo\.save/i.test(String(row.url || "")))) {
          await new Promise((resolve) => setTimeout(resolve, 4000));
          break;
        }
      }
      const manualCalls = await stopNetCapture();
      await reportResult({
        state: "ok", message: `人工确认抓包：抓到 ${manualCalls.length} 条相关请求`,
        facts: {product_id: productId, video_path: videoPath, manual_capture: true,
          publish_calls: manualCalls, slot: slotInfo,
          seen_urls: netSeen.slice(0, 12),
          net_diag: {attached: netAttached, error: netAttachError, total_seen: netTotal}},
      });
      return;
    }
    await installRecorder();
    for (let beat = 0; beat < 14 && !submitDone; beat += 1) {
      const frames = await dumpSubmitTargets();
      submitTrace.push({beat, scenario: scenario.needs_optimize ? "need_optimize" : "direct",
        frames: frames.map((row) => ({frame: row.frameId, url: row.url,
          items: (row.items || []).slice(0, 6).map((item) => item.text)}))});
      const hasSkip = frames.some((row) => (row.items || []).some((item) => /无需优化|直接上传/.test(item.text)));
      const hasConfirm = frames.some((row) => (row.items || []).some((item) => /确认上传/.test(item.text)));
      if (hasSkip && skipTries < 2) {
        // 被检测出要优化：这一页的真正提交口是「无需优化，直接上传」
        skipTries += 1;
        skipOptimize = await clickText(["无需优化，直接上传", "无需优化,直接上传", "无需优化", "直接上传"]);
      } else if (hasConfirm && confirmTries < 2) {
        // 没在优化页就点「确认上传(N)」；最多点两次，避免卡在某一页时反复提交
        confirmTries += 1;
        confirmClick = await clickText(["确认上传"]);
      } else if (!hasConfirm && !hasSkip) {
        submitDone = true;
        break;
      }
      await new Promise((resolve) => setTimeout(resolve, 2600));
      submitDone = !(await dialogStillOpen());
    }
    const afterConfirm = {frames: (submitTrace[submitTrace.length - 1] || {}).frames || [],
      dialog_closed: submitDone};
    progress("提交到商品视频位", submitDone,
      `${scenario.needs_optimize ? "需要优化场景" : "无需优化场景"}｜按「${skipOptimize.clicked
        ? `无需优化，直接上传(${skipOptimize.tag})`
        : confirmClick.clicked ? `确认上传(${confirmClick.tag})` : "没点到"}"`
      + `｜弹层${submitDone ? "已关" : "还开着"}`.slice(0, 200));

    // 必须在「回查刷新页面」之前抓 publish 整包：一刷新，MAIN world 录制器就被清空。
    const grabPublishCalls = async () => chrome.scripting.executeScript({
      target: {tabId, allFrames: true}, world: "MAIN",
      func: () => (window.__dshRecorder || [])
        .filter((row) => /publish|material|attach/i.test(String(row.url || "")))
        .slice(-10)
        .map((row) => ({kind: row.kind, url: String(row.url || "").slice(0, 300),
          method: row.method, body: String(row.body || "").slice(0, 4500),
          resp: String(row.resp || "").slice(0, 1200)})),
    }).then((rows) => (rows || []).flatMap((row) => row.result || [])).catch(() => []);
    const publishCallsFromPage = await grabPublishCalls();
    // CDP 抓包不停在这里：reference 之后可能还有后续调用，延到回查结束再收
    let publishCallsAfterSubmit = publishCallsFromPage;
    // 页面点「确认上传」只发 reference（把视频放进草图位），不点「发布」就不落库。
    // 从 reference 请求里取出 materialId，按协议补一次 itemvideo.save，把草稿提交掉。
    const protocolMaterialId = materialIdFromCalls(publishCallsAfterSubmit)
      || materialIdFromCalls(netTraces);
    let protocolSave = {skipped: true};
    if (protocolMaterialId) {
      protocolSave = await saveItemVideosProtocol(productId, protocolMaterialId,
        payload.video_type || "宝贝讲解", tabId);
      progress("补发布（协议 save）", Boolean(protocolSave.ok),
        protocolSave.ok
          ? `已 save ${protocolSave.merged_count} 条（新增 ${protocolMaterialId}）｜${protocolSave.ret || ""}`
          : `save 未成功：${protocolSave.why || protocolSave.ret || "未知"}`);
    } else {
      progress("补发布（协议 save）", false, "没从 reference 请求里取到 materialId，跳过");
    }

    // 8. 回查：先关弹层 + 刷新页面，再按商品 ID 找回那一行读「视频」格
    const closeDialog = async () => {
      await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        func: () => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const node = [...document.querySelectorAll("[class*='close'], [class*='Close'], i, span, button")]
            .filter(visible)
            .filter((item) => /close/i.test(String(item.className || ""))
              || textOf(item) === "×" || textOf(item) === "✕")[0];
          if (!node) return false;
          const box = node.getBoundingClientRect();
          const base = {bubbles: true, cancelable: true, composed: true,
            clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
          for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
            const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
            node.dispatchEvent(new EventType(type, base));
          }
          if (typeof node.click === "function") node.click();
          return true;
        },
      }).catch(() => []);
    };
    const searchTable = async () => {
      await chrome.scripting.executeScript({
        target: {tabId}, args: [productId],
        func: (pid) => {
          const box = [...document.querySelectorAll("input")]
            .find((node) => /商品|ID|名称/i.test(node.getAttribute("placeholder") || ""));
          if (!box) return false;
          const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
          setter.call(box, pid);
          box.dispatchEvent(new Event("input", {bubbles: true}));
          box.dispatchEvent(new Event("change", {bubbles: true}));
          box.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", code: "Enter",
            keyCode: 13, which: 13, bubbles: true}));
          box.blur();
          return true;
        },
      }).catch(() => []);
      await new Promise((resolve) => setTimeout(resolve, 4200));
    };
    const expectedCount = previousCount + 1;
    let checked = {count: null};
    for (let attempt = 0; attempt < 8 && checked.count !== expectedCount; attempt += 1) {
      await new Promise((resolve) => setTimeout(resolve, attempt === 0 ? 3000 : 5000));
      if (attempt === 1) {
        await closeDialog();
        await new Promise((resolve) => setTimeout(resolve, 1200));
        await chrome.tabs.reload(tabId).catch(() => {});
        await waitForTab(tabId, 45000).catch(() => {});
        await new Promise((resolve) => setTimeout(resolve, 3600));
      }
      checked = await readSlot();
      if (checked.need_search) {
        await searchTable();
        checked = await readSlot();
      }
      progress("回查商品视频位", checked.count === expectedCount,
        `${attempt + 1} 次：${previousCount} → ${checked.count ?? checked.why ?? "未知"}（预期 ${expectedCount}）`);
    }
    // publish 整包优先用「提交后立刻抓」的那份（刷新前的），拿不到再补一次
    // 先收 CDP 抓包再算 publishCalls（顺序反了会导致抓到的东西永远进不了回执）
    const netCallsAfterVerify = await stopNetCapture();
    if (netCallsAfterVerify.length) publishCallsAfterSubmit = netCallsAfterVerify;
    const publishCalls = publishCallsAfterSubmit.length
      ? publishCallsAfterSubmit : await grabPublishCalls();
    const submitted = confirmClick.clicked || skipOptimize.clicked;
    const verify = {...checked, ok: submitted && checked.count === expectedCount,
      previous_count: previousCount, expected_count: expectedCount};
    await reportResult({
      state: verify.ok ? "ok" : "needs_review",
      error_type: verify.ok ? "" : "attach_unverified",
      message: verify.ok
        ? `商品 ${productId} 的主图视频已挂载（${previousCount} → ${expectedCount}/${MAIN_VIDEO_CAPACITY}）`
        : `挂载待核对：原有 ${previousCount} 个，回查 ${verify.count ?? "未知"} 个`,
      facts: {product_id: productId, video_path: videoPath, verify: verify, confirm_click: confirmClick,
        publish_calls: publishCalls,
        protocol_save: protocolSave,
        protocol_material_id: protocolMaterialId,
        net_diag: {attached: netAttached, error: netAttachError, total_seen: netTotal,
          sample: netSeen.slice(0, 12)},
        after_confirm: afterConfirm, confirm_text: ready.text, upload_count: ready.count,
        skip_optimize: skipOptimize, submit_trace: submitTrace, scenario,
        pick: (cardPick || {}).staged ? {winner: cardPick.staged.winner, attempts: cardPick.staged.attempts} : cardPick,
        slot: slotInfo, steps: stepLog},
    });
  } catch (error) {
    await reportResult({
      state: "failed", error_type: "attach_basic_video_failed",
      message: `主图视频直传失败：${String(error.message || error).slice(0, 160)}`,
    });
  } finally {
    // A2：素材中心标签**保留复用**，跑完不关（下一条任务会把它导航回干净页）。
    // 只在明确标记要关、且不是常驻标签时才关，避免把复用的标签删掉。
    if (tabId && closeTabAfterRun) {
      const store = await chrome.storage.local.get(MATERIAL_TAB_KEY).catch(() => ({}));
      if (Number(store[MATERIAL_TAB_KEY] || 0) !== tabId) {
        await chrome.tabs.remove(tabId).catch(() => {});
      }
    }
  }
}

/** 诊断用：在素材中心页面里用页面自带的 lib.mtop 打任意 mtop 接口（只读、不改数据）。
 *  payload: {api, data?, url?, version?, type?, timeout?, wait?}
 *  为什么要它：Service Worker 直打 h5api 对 feeds.* 这类接口会被判 ILLEGAL_ACCESS，
 *  页面通道才是通的；有了这个动作，摸新接口（比如商品分类）不用每次改代码。 */
async function runPageMtop(item, config, payload) {
  const api = String(payload.api || "").trim();
  const url = String(payload.url || FLYWHEEL_SLOTS_PAGE);
  const version = String(payload.version || "1.0");
  const data = payload.data && typeof payload.data === "object" ? payload.data : {};
  const type = String(payload.type || "GET");
  const timeoutMs = Math.max(5000, Math.min(60000, Number(payload.timeout) || 20000));
  const waitMs = Math.max(1000, Math.min(30000, Number(payload.wait) || 12000));
  try {
    if (!/^mtop\.[A-Za-z0-9._]+$/.test(api)) throw new Error("api 名字不合法（要 mtop.xxx）");
    const tab = await ensureSoutuiTab(url);
    const tabId = tab && tab.id;
    if (!tabId) throw new Error("打不开素材中心标签页");
    if (tab.status && tab.status !== "complete") await waitForTab(tabId, 45000).catch(() => {});
    const reply = await chrome.scripting.executeScript({
      target: {tabId}, world: "MAIN", args: [api, version, data, type, timeoutMs, waitMs],
      func: (apiName, v, dataObj, method, timeout, waitLimit) => new Promise((resolve) => {
        const ready = () => {
          const lib = window.lib && window.lib.mtop;
          if (lib && typeof lib.request === "function") return lib;
          if (window.mtop && typeof window.mtop.request === "function") return window.mtop;
          return null;
        };
        const started = Date.now();
        const wait = () => new Promise((done) => {
          const mtop = ready();
          if (mtop) { done(mtop); return; }
          if (Date.now() - started > waitLimit) { done(null); return; }
          setTimeout(() => wait().then(done), 500);
        });
        wait().then((mtop) => {
          if (!mtop) { resolve({ok: false, why: "页面里没有 lib.mtop（素材中心没加载完或缺权限）", text: ""}); return; }
          const timer = setTimeout(() => resolve({ok: false, why: "页面 mtop 请求超时", text: ""}), timeout + 5000);
          mtop.request({api: apiName, v, data: dataObj, type: method, dataType: "json", timeout})
            .then((res) => {
              clearTimeout(timer);
              let text = "";
              try { text = JSON.stringify(res); } catch (error) { text = String(res); }
              const ret = (res && res.ret && res.ret[0]) || "SUCCESS";
              resolve({ok: true, ret: String(ret), text});
            })
            .catch((error) => {
              clearTimeout(timer);
              const list = error && error.ret;
              const ret = list ? (Array.isArray(list) ? list.join("|") : String(list))
                : String((error && (error.message || error)) || "ERR");
              let text = "";
              try { text = JSON.stringify(error); } catch (e2) { text = String(error); }
              resolve({ok: false, ret, text: `${ret}｜${String(text).slice(0, 400)}`});
            });
        });
      }),
    }).then((list) => (list && list[0] && list[0].result) || {ok: false, why: "页面脚本没返回", text: ""})
      .catch((error) => ({ok: false, why: String(error.message || error), text: ""}));
    const response = String((reply && reply.text) || "");
    await report(config, item.rpa_id, {
      state: reply && reply.ok ? "ok" : "failed",
      error_type: reply && reply.ok ? "" : "page_mtop_failed",
      message: reply && reply.ok
        ? `${api} 返回成功（${response.length} 字）`
        : `${api} 失败：${String((reply && (reply.ret || reply.why)) || "无返回").slice(0, 140)}`,
      facts: {api, version, url, data, ret: (reply && reply.ret) || "",
        response: response.slice(0, 60000)},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "page_mtop_failed",
      message: `页面接口探测失败：${String(error.message || error).slice(0, 160)}`,
      facts: {api, data},
    });
  }
}


/** 图文飞轮 · 坑位快照：读商品在素材中心「搜推素材」的坑位（已用/上限），只读。
 *  接口 mtop.taobao.feeds.material.item.list：condition.itemIds 一批最多 10 个，
 *  data.model.data[] 带 maxSlotLimit / selfContentCount。 */
const FLYWHEEL_SLOTS_API = "mtop.taobao.feeds.material.item.list";
const FLYWHEEL_SLOTS_PAGE = "https://myseller.taobao.com/home.htm/material-center/material-management?tab=recommend";
const FLYWHEEL_CATEGORIES = ["搜推高价值", "店铺优选", "超级新品", "重点待新增精选素材"];
const FLYWHEEL_BLOCK_PATTERNS = {
  reply: /RGV587|USER_VALIDATE|TOO_MANY|FLOW_?LIMIT|TRAFFIC_?LIMIT|访问太频繁|访问过于频繁|操作过于频繁|请稍后重试|限流|被挤爆|滑块验证/i.source,
  page: /访问太频繁|访问过于频繁|操作过于频繁|请(?:先)?(?:完成|进行)安全验证|(?:拖动|滑动)(?:下方)?滑块/.source,
};

function flywheelBlockedMessage(reply) {
  return `素材中心要求验证或提示访问频繁，已停止读取（${String(reply.why || "平台限制").slice(0, 100)}）`;
}

/* 2026-12-21 实测（探针 tools/_fw_cate_probe*.py + 抓包 tools/_fw_cate_capture.py）：
 *   ① 分类 code ↔ 中文名在 mtop.taobao.feeds.material.item.config 里
 *      （itemCateQuickOptions：highValue/shopRecommend/super；
 *        quickOptions：highValueNeedSa → 重点待新增精选素材）；
 *   ② 按分类筛选的真实请求参数（抓页面自己发的请求拿到的，别再猜）：
 *      搜推高价值        condition = {"highValue":1}
 *      店铺优选          condition = {"shopRecommend":1}
 *      超级新品          condition = {"super":1}
 *      重点待新增精选素材 condition = {"tags":["highValueNeedSa"]}
 *   ③ 每行自带 itemCateList（分类码）+ 坑位 maxSlotLimit / selfContentCount，
 *      所以整表翻页一次能同时拿到「全店商品 + 分类标签 + 坑位」；
 *   ④ 整表 condition 里塞分类键会被忽略；pageSize 上限 14（≥15 回空 model）。
 * 两条路：
 *   mode=all  整表翻页（11289 ÷ 14 = 807 页）——运营要「全量商品池」用这个；
 *   mode=tags 四个分类各翻页（27+5+1+11 = 44 页）——只拿带标签的 279 个，备急用。
 * 教训：807 页如果不限速（4 并发 + 40ms ≈ 每秒十几二十个请求）会立刻被千牛拦
 *      「亲，访问太频繁，请稍后重试。」（2026-12-21 03:32 实测中招）。
 *      所以整表模式限速到约 3 个请求/秒（2 并发 + 每请求 300ms），全程 5~8 分钟。 */
const FLYWHEEL_CATE_CONFIG_API = "mtop.taobao.feeds.material.item.config";
const FLYWHEEL_CATE_SCENE = {scene: "material_center", source: "qn_material_center"};
const FLYWHEEL_CATE_PAGE_SIZE = 10;          // 分类筛选每页 10（照页面自己的请求抄的）
const FLYWHEEL_CATE_ALL_PAGE_SIZE = 14;      // 整表翻页用平台允许的最大页大小
const FLYWHEEL_CATE_WAVE = 10;               // 每次注入页面读多少页（内部 3 并发）
const FLYWHEEL_CATE_ALL_WAVE = 28;           // 整表模式每次注入读多少页（2 并发 × 约 3 请求/秒）
const FLYWHEEL_CATE_ALL_DELAY = 300;         // 整表模式每个请求后的等待（毫秒），限速用
const FLYWHEEL_CATE_DEADLINE = 6 * 60 * 1000;
const FLYWHEEL_CATE_ALL_DEADLINE = 16 * 60 * 1000;
// 兜底映射：config 读不到某个分类时用它顶上（kind=quick 走 tags 筛选，cate 走 {code:1}）
const FLYWHEEL_CATE_CODES = [["highValue", "搜推高价值", "cate"],
  ["shopRecommend", "店铺优选", "cate"], ["super", "超级新品", "cate"],
  ["highValueNeedSa", "重点待新增精选素材", "quick"]];

/** config 的 itemCateQuickOptions / quickOptions → Map(分类 code → 中文分类名)，只留四个分类。 */
function flywheelCategoryMap(model) {
  const wanted = new Set(FLYWHEEL_CATEGORIES);
  const map = new Map();
  const entries = [...((model && model.itemCateQuickOptions) || []), ...((model && model.quickOptions) || [])];
  for (const entry of entries) {
    const code = String((entry && entry.code) || "").trim();
    const name = String((entry && entry.name) || "").trim();
    if (code && wanted.has(name)) map.set(code, name);
  }
  for (const [code, name] of FLYWHEEL_CATE_CODES) {
    if (!map.has(code) && wanted.has(name) && ![...map.values()].includes(name)) map.set(code, name);
  }
  return map;
}

/** 四个分类各自的筛选条件（顺序同 FLYWHEEL_CATEGORIES）。condition 是照着抓包抄的真参数：
 *  分类码在 itemCateQuickOptions 里的用 {code:1}；在 quickOptions 里的用 {"tags":[code]}。 */
function flywheelCategoryFilters(model) {
  const byLabel = new Map();
  const add = (code, name, kind) => {
    const label = String(name || "").trim();
    if (!code || byLabel.has(label) || !FLYWHEEL_CATEGORIES.includes(label)) return;
    byLabel.set(label, kind === "quick" ? {tags: [code]} : {[code]: 1});
  };
  for (const entry of (model && model.itemCateQuickOptions) || []) {
    add(String((entry && entry.code) || "").trim(), (entry && entry.name) || "", "cate");
  }
  for (const entry of (model && model.quickOptions) || []) {
    add(String((entry && entry.code) || "").trim(), (entry && entry.name) || "", "quick");
  }
  for (const [code, name, kind] of FLYWHEEL_CATE_CODES) add(code, name, kind);
  return FLYWHEEL_CATEGORIES.map((label) => ({label, condition: byLabel.get(label) || null}));
}

/** config 里每个分类自己报的条数（用来交叉校验读回来的行数，可选）。 */
function flywheelCategoryExpect(model) {
  const expect = {};
  for (const entry of [...((model && model.itemCateQuickOptions) || []), ...((model && model.quickOptions) || [])]) {
    const label = String((entry && entry.name) || "").trim();
    const count = Number(entry && entry.count);
    if (FLYWHEEL_CATEGORIES.includes(label) && Number.isFinite(count)) expect[label] = count;
  }
  return expect;
}

/** 整表的一行 → 库存快照的一行（标签可以是空的：全量池里大部分商品没进四个分类）。
 *  坑位读不到返回 null（宁可少数几个商品，也不要 0/0 的假坑位）。 */
function flywheelInventoryRow(raw, map) {
  const product_id = String((raw && raw.itemId) != null ? raw.itemId : "").trim();
  const limit = raw && raw.maxSlotLimit != null ? Number(raw.maxSlotLimit) : NaN;
  const usedRaw = raw && raw.selfContentCount != null ? Number(raw.selfContentCount)
    : (raw && raw.selfContentLen != null ? Number(raw.selfContentLen) : NaN);
  if (!/^[0-9]{6,20}$/.test(product_id) || !Number.isFinite(limit) || !Number.isFinite(usedRaw)
    || limit < 0 || usedRaw < 0) return null;
  const codes = Array.isArray(raw && raw.itemCateList) ? raw.itemCateList : [];
  const tags = FLYWHEEL_CATEGORIES.filter((name) =>
    codes.some((code) => map.get(String(code)) === name));
  return {product_id, used_slots: Math.min(usedRaw, limit), max_slots: limit, tags};
}

/** 整表翻页：readWave([页号…]) → 等长的 [{ok, why, model}]，model = {data, totalCount}。
 *  第 1 页拿 totalCount 定页数，剩下按 wave 批次翻；失败页重试一次，仍失败就报错。
 *  四个分类的条数跟 config 报的 count 对账（对不上说明漏页，不能当成功）。 */
async function collectFlywheelInventory(readWave, options = {}) {
  const pageSize = Number(options.pageSize) || FLYWHEEL_CATE_ALL_PAGE_SIZE;
  const wave = Number(options.wave) || FLYWHEEL_CATE_ALL_WAVE;
  const map = options.codeMap || flywheelCategoryMap(null);
  const expect = options.expect || {};
  const onProgress = typeof options.onProgress === "function" ? options.onProgress : () => {};
  const deadline = Date.now() + (Number(options.deadline) || FLYWHEEL_CATE_ALL_DEADLINE);
  const byId = new Map();
  let scanned = 0;
  let dropped = 0;
  const why = (reply, fallback) => String((reply && reply.why) || fallback || "无返回").slice(0, 120);
  const absorb = (reply) => {
    const rows = (reply && reply.model && Array.isArray(reply.model.data) && reply.model.data) || [];
    for (const raw of rows) {
      scanned += 1;
      const row = flywheelInventoryRow(raw, map);
      if (!row) { dropped += 1; continue; }
      const existing = byId.get(row.product_id);
      if (!existing) { byId.set(row.product_id, row); continue; }
      existing.tags = FLYWHEEL_CATEGORIES.filter(
        (tag) => existing.tags.includes(tag) || row.tags.includes(tag));
    }
    return rows.length;
  };
  const head = (await readWave([1])) || [];
  if (head[0]?.throttled) throw new Error(flywheelBlockedMessage(head[0]));
  if (!head[0] || !head[0].ok) throw new Error(`素材中心商品列表第 1 页读不到：${why(head[0])}`);
  const firstRows = absorb(head[0]);
  const total = Number((head[0].model && head[0].model.totalCount) || 0);
  if (!total) throw new Error("素材中心商品列表没有给出商品总数");
  const size = firstRows || pageSize;
  const pages = Math.max(1, Math.ceil(total / size));
  onProgress(`第 1/${pages} 页`, true, `整表 ${total} 个商品｜已读 ${byId.size} 个`);
  for (let start = 2; start <= pages; start += wave) {
    if (Date.now() > deadline) {
      throw new Error(`翻素材中心超时（读到第 ${start - 1}/${pages} 页，已读 ${byId.size} 个）`);
    }
    const batch = [];
    for (let no = start; no <= Math.min(pages, start + wave - 1); no += 1) batch.push(no);
    const replies = (await readWave(batch)) || [];
    const blocked = replies.find((reply) => reply?.throttled);
    if (blocked) throw new Error(flywheelBlockedMessage(blocked));
    for (let index = 0; index < batch.length; index += 1) {
      const reply = replies[index];
      if (reply && reply.ok) { absorb(reply); continue; }
      const retry = ((await readWave([batch[index]])) || [])[0];
      if (retry?.throttled) throw new Error(flywheelBlockedMessage(retry));
      if (retry && retry.ok) { absorb(retry); continue; }
      throw new Error(`素材中心第 ${batch[index]} 页读不到：${why(retry || reply)}`);
    }
    onProgress(`第 ${batch[0]}–${batch[batch.length - 1]}/${pages} 页`, true,
      `已读 ${byId.size} 个商品（扫过 ${scanned} 行）`);
  }
  const counts = {};
  const mismatch = [];
  for (const label of FLYWHEEL_CATEGORIES) {
    const listed = [...byId.values()].filter((row) => row.tags.includes(label)).length;
    counts[label] = {listed, ...(expect[label] != null ? {expected: expect[label]} : {})};
    if (expect[label] != null && listed !== expect[label]) {
      mismatch.push(`${label} 读到 ${listed} 个（平台报 ${expect[label]} 个）`);
    }
  }
  if (mismatch.length) throw new Error(`分类对不上账：${mismatch.join("；")}`);
  if (!byId.size) throw new Error("整表扫完一个商品都没读到（素材中心的字段可能变了）");
  return {rows: [...byId.values()], counts, total, pages, scanned, dropped};
}

/** 按商品 ID 查坑位+标签（10 个一批，condition.itemIds）。readChunk(chunk) → [{ok, why, model}]。
 *  2026-12-21：整表 807 页实测在 108 页被打断（TIMEOUT::接口超时，千牛「访问太频繁」），
 *  所以「拉素材分类」改成只查 GMV 达标的商品：全店里 99% 是 GMV=0 的商品，本来就排不到。 */
async function collectFlywheelByIds(readChunk, chunks, options = {}) {
  const map = options.codeMap || flywheelCategoryMap(null);
  const onProgress = typeof options.onProgress === "function" ? options.onProgress : () => {};
  const deadline = Date.now() + (Number(options.deadline) || 12 * 60 * 1000);
  const byId = new Map();
  let scanned = 0;
  let dropped = 0;
  const why = (reply, fallback) => String((reply && reply.why) || fallback || "无返回").slice(0, 120);
  const absorb = (reply) => {
    const rows = (reply && reply.model && Array.isArray(reply.model.data) && reply.model.data) || [];
    for (const raw of rows) {
      scanned += 1;
      const row = flywheelInventoryRow(raw, map);
      if (!row) { dropped += 1; continue; }
      const existing = byId.get(row.product_id);
      if (!existing) { byId.set(row.product_id, row); continue; }
      existing.tags = FLYWHEEL_CATEGORIES.filter(
        (tag) => existing.tags.includes(tag) || row.tags.includes(tag));
    }
    return rows.length;
  };
  for (let index = 0; index < chunks.length; index += 1) {
    if (Date.now() > deadline) {
      throw new Error(`查素材中心超时（第 ${index + 1}/${chunks.length} 批，已读 ${byId.size} 个）`);
    }
    let reply = ((await readChunk(chunks[index])) || [])[0];
    if (reply?.throttled) throw new Error(flywheelBlockedMessage(reply));
    if (!reply || !reply.ok) {
      // 失败批等 4 秒再重试一次（连着重打等于自己加码，2026-12-22 就是这么凉的）
      await new Promise((done) => setTimeout(done, 4000));
      reply = ((await readChunk(chunks[index])) || [])[0];   // 失败批单独重试一次
      if (reply?.throttled) throw new Error(flywheelBlockedMessage(reply));
      if (!reply || !reply.ok) {
        throw new Error(`第 ${index + 1}/${chunks.length} 批（${chunks[index].length} 个商品）读不到：`
          + why(reply));
      }
    }
    absorb(reply);
    if ((index + 1) % 10 === 0 || index + 1 === chunks.length) {
      onProgress(`查标签和坑位 ${index + 1}/${chunks.length} 批`, true, `已读到 ${byId.size} 个商品`);
    }
  }
  if (!byId.size) throw new Error("按商品 ID 一个都没读到（素材中心接口可能变了）");
  return {rows: [...byId.values()], scanned, dropped, batches: chunks.length};
}

/** 列表的一行 → 分类快照的一行。label = 这一行是从哪个分类筛出来的（权威来源），
 *  itemCateList 里若还带别的分类就取并集。坑位读不到返回 null。 */
function flywheelCategoryRow(raw, label, map) {
  const codes = Array.isArray(raw && raw.itemCateList) ? raw.itemCateList : [];
  const tags = FLYWHEEL_CATEGORIES.filter((name) => name === label ||
    codes.some((code) => map.get(String(code)) === name));
  if (!tags.length) return null;
  const product_id = String((raw && raw.itemId) != null ? raw.itemId : "").trim();
  // 缺字段（null/undefined）＝读不到，不能当成 0 个坑位（Number(null) 是 0，要挡掉）
  const limit = raw && raw.maxSlotLimit != null ? Number(raw.maxSlotLimit) : NaN;
  const usedRaw = raw && raw.selfContentCount != null ? Number(raw.selfContentCount)
    : (raw && raw.selfContentLen != null ? Number(raw.selfContentLen) : NaN);
  if (!/^[0-9]{6,20}$/.test(product_id) || !Number.isFinite(limit) || !Number.isFinite(usedRaw)
    || limit < 0 || usedRaw < 0) return null;
  // 平台偶尔给出「已用 > 上限」（2026-12-18 实测）：按满了处理，和中台 write_slots 一个口径
  return {product_id, used_slots: Math.min(usedRaw, limit), max_slots: limit, tags};
}

/** 按分类筛选翻页收集。readWave([{label, condition, pageNo}…]) → 等长的 [{ok, why, model}]，
 *  model = {data:[行…], totalCount}。
 *  每个分类先读第 1 页拿 totalCount/pageCount，再翻剩下的页；失败页重试一次，
 *  仍有失败就报错（宁可失败也不要写残缺快照）；读回来的行数还跟 config 报的条数对账。 */
async function collectFlywheelCategories(readWave, options = {}) {
  const pageSize = Number(options.pageSize) || FLYWHEEL_CATE_PAGE_SIZE;
  const wave = Number(options.wave) || FLYWHEEL_CATE_WAVE;
  const filters = options.filters || flywheelCategoryFilters(null);
  const map = options.codeMap || flywheelCategoryMap(null);
  const expect = options.expect || {};
  const onProgress = typeof options.onProgress === "function" ? options.onProgress : () => {};
  const deadline = Date.now() + (Number(options.deadline) || FLYWHEEL_CATE_DEADLINE);
  const byId = new Map();
  const listed = {};
  const totals = {};
  let scanned = 0;
  let pages = 0;
  const why = (reply, fallback) => String((reply && reply.why) || fallback || "无返回").slice(0, 120);
  const absorb = (label, reply) => {
    const rows = (reply && reply.model && Array.isArray(reply.model.data) && reply.model.data) || [];
    for (const raw of rows) {
      scanned += 1;
      const row = flywheelCategoryRow(raw, label, map);
      if (!row) continue;
      listed[label] = (listed[label] || 0) + 1;
      const existing = byId.get(row.product_id);
      if (!existing) { byId.set(row.product_id, row); continue; }
      existing.tags = FLYWHEEL_CATEGORIES.filter(
        (tag) => existing.tags.includes(tag) || row.tags.includes(tag));
    }
    return rows.length;
  };
  const missing = filters.filter((filter) => !filter.condition);
  if (missing.length) {
    throw new Error(`认不出这些分类怎么筛：${missing.map((filter) => filter.label).join("、")}`);
  }
  // 四个分类的第 1 页一起读
  const heads = (await readWave(filters.map((filter) => ({
    label: filter.label, condition: filter.condition, pageNo: 1})))) || [];
  const blockedHead = heads.find((reply) => reply?.throttled);
  if (blockedHead) throw new Error(flywheelBlockedMessage(blockedHead));
  const plans = filters.map((filter, index) => {
    const reply = heads[index];
    if (!reply || !reply.ok) throw new Error(`${filter.label} 第 1 页读不到：${why(reply)}`);
    const got = absorb(filter.label, reply);
    const total = Number((reply.model && reply.model.totalCount) || 0);
    const size = got || pageSize;
    pages += Math.max(1, total ? Math.ceil(total / size) : 1);
    totals[filter.label] = total;
    return {...filter, total, pages: Math.max(1, total ? Math.ceil(total / size) : 1)};
  });
  onProgress("分类第 1 页", true,
    plans.map((plan) => `${plan.label} ${plan.total} 个`).join("｜"));
  for (const plan of plans) {
    for (let start = 2; start <= plan.pages; start += wave) {
      if (Date.now() > deadline) {
        throw new Error(`翻素材中心超时（${plan.label} 读到第 ${start - 1}/${plan.pages} 页）`);
      }
      const batch = [];
      for (let no = start; no <= Math.min(plan.pages, start + wave - 1); no += 1) batch.push(no);
      const replies = (await readWave(batch.map((no) => ({
        label: plan.label, condition: plan.condition, pageNo: no})))) || [];
      const blocked = replies.find((reply) => reply?.throttled);
      if (blocked) throw new Error(flywheelBlockedMessage(blocked));
      for (let index = 0; index < batch.length; index += 1) {
        const reply = replies[index];
        if (reply && reply.ok) { absorb(plan.label, reply); continue; }
        await new Promise((done) => setTimeout(done, 4000));
        const retry = ((await readWave([{label: plan.label, condition: plan.condition,
          pageNo: batch[index]}])) || [])[0];
        if (retry?.throttled) throw new Error(flywheelBlockedMessage(retry));
        if (retry && retry.ok) { absorb(plan.label, retry); continue; }
        throw new Error(`${plan.label} 第 ${batch[index]} 页读不到：${why(retry || reply)}`);
      }
      onProgress(`${plan.label} 第 ${batch[0]}–${batch[batch.length - 1]}/${plan.pages} 页`, true,
        `该分类已读 ${listed[plan.label] || 0}/${plan.total} 个`);
    }
  }
  // 和平台自己报的条数对账：对不上说明有页没读到或平台字段变了，不能当成功
  const counts = {};
  const mismatch = [];
  for (const label of FLYWHEEL_CATEGORIES) {
    const got = listed[label] || 0;
    counts[label] = {listed: got, total: totals[label] || 0,
      ...(expect[label] != null ? {expected: expect[label]} : {})};
    if (expect[label] != null && got !== expect[label]) {
      mismatch.push(`${label} 读到 ${got} 个（平台报 ${expect[label]} 个）`);
    }
  }
  if (mismatch.length) throw new Error(`分类对不上账：${mismatch.join("；")}`);
  if (!byId.size) throw new Error("四个分类一个商品都没读到（素材中心的分类条件可能变了）");
  return {rows: [...byId.values()], counts, totals, pages, scanned};
}

/** 页面里读分类配置 + 核对店铺身份（lib.mtop 可能还没加载完，轮询等它出来）。 */
function flywheelCategoryConfigPage(api, scene, expectedShop, timeoutMs, blockPatterns) {
  return new Promise((resolve) => {
    const started = Date.now();
    const replyPattern = new RegExp(blockPatterns.reply, "i");
    const pagePattern = new RegExp(blockPatterns.page);
    const blocked = (why) => {
      const match = replyPattern.exec(String(why || "")) || pagePattern.exec(document.body?.innerText || "");
      return match ? {ok: false, why: match[0], throttled: true} : null;
    };
    const pick = () => {
      const lib = window.lib && window.lib.mtop;
      if (lib && typeof lib.request === "function") return lib;
      if (window.mtop && typeof window.mtop.request === "function") return window.mtop;
      return null;
    };
    const shopName = () => {
      const node = document.querySelector('[class^="shopName--"],[class*="shopName--"]');
      return ((node && node.innerText) || "").trim();
    };
    const wait = (done) => {
      const restriction = blocked();
      if (restriction) { resolve(restriction); return; }
      const mtop = pick();
      if (mtop && shopName()) { done(mtop); return; }
      if (Date.now() - started > timeoutMs) { done(null); return; }
      setTimeout(() => wait(done), 500);
    };
    wait((mtop) => {
      if (!mtop) { resolve({ok: false, why: "素材中心页里没有 lib.mtop（页面没加载完或被登出）"}); return; }
      const shop = shopName();
      if (!shop) { resolve({ok: false, why: "没读到素材中心登录的店铺名"}); return; }
      if (expectedShop && shop !== expectedShop) {
        resolve({ok: false, why: `素材中心登录的是「${shop}」，与飞轮选的「${expectedShop}」不一致`});
        return;
      }
      const timer = setTimeout(() => resolve(blocked() || {ok: false, why: "分类配置请求超时"}), timeoutMs + 5000);
      mtop.request({api, v: "1.0", data: scene, type: "GET", dataType: "json", timeout: timeoutMs})
        .then((res) => {
          clearTimeout(timer);
          const model = (res && res.data && (res.data.model || res.data)) || null;
          resolve(blocked(res?.ret) || {ok: Boolean(model), why: model ? "OK" : "分类配置没有返回 model",
            model: model || null, shop});
        })
        .catch((error) => {
          clearTimeout(timer);
          const ret = error && error.ret
            ? (Array.isArray(error.ret) ? error.ret.join("|") : String(error.ret)) : "";
          const why = ret || String((error && (error.message || error)) || "无返回");
          resolve(blocked(why) || {ok: false, why});
        });
    });
  });
}

/** 页面里批量读商品列表页（并发 + 每个请求之间等 delayMs），只回传需要的字段，避免几 MB 消息体。 */
function flywheelCategoryListPage(api, paramsList, timeoutMs, delayMs, workers, blockPatterns, expectedShop = "") {
  return new Promise((resolve) => {
    const replyPattern = new RegExp(blockPatterns.reply, "i");
    const pagePattern = new RegExp(blockPatterns.page);
    let stopped;
    // Chrome 只注入当前函数。识别规则随参数传入，页面内的 worker 共用停止状态。
    const blocked = (why) => {
      const match = replyPattern.exec(String(why || "")) || pagePattern.exec(document.body?.innerText || "");
      if (match && !stopped) stopped = {ok: false, why: match[0], throttled: true};
      return stopped;
    };
    const list = Array.isArray(paramsList) ? paramsList : [];
    if (blocked()) { resolve(list.map(() => stopped)); return; }
    if (expectedShop) {
      const shop = document.querySelector('[class^="shopName--"],[class*="shopName--"]');
      if (shop?.innerText.trim() !== expectedShop) {
        resolve(list.map(() => ({ok: false, why: "素材中心登录的店铺与预期不一致"})));
        return;
      }
    }
    const lib = window.lib && window.lib.mtop;
    const mtop = (lib && typeof lib.request === "function") ? lib
      : ((window.mtop && typeof window.mtop.request === "function") ? window.mtop : null);
    if (!mtop) { resolve(list.map(() => ({ok: false, why: "页面里没有 lib.mtop"}))); return; }
    const slim = (rows) => (Array.isArray(rows) ? rows : []).map((row) => ({
      itemId: row && row.itemId,
      itemCateList: (row && row.itemCateList) || null,
      maxSlotLimit: row && row.maxSlotLimit,
      selfContentCount: row && row.selfContentCount,
      selfContentLen: row && Array.isArray(row.selfContents) ? row.selfContents.length : null,
    }));
    const one = (data) => new Promise((done) => {
      const timer = setTimeout(() => done(blocked() || {ok: false, why: "列表请求超时"}), timeoutMs + 5000);
      mtop.request({api, v: "1.0", data, type: "GET", dataType: "json", timeout: timeoutMs})
        .then((res) => {
          clearTimeout(timer);
          const restriction = blocked(res?.ret);
          if (restriction) { done(restriction); return; }
          const model = (res && res.data && (res.data.model || res.data)) || null;
          if (!model) { done({ok: false, why: "列表没有返回 model"}); return; }
          done({ok: true, why: "OK", model: {data: slim(model.data), totalCount: model.totalCount}});
        })
        .catch((error) => {
          clearTimeout(timer);
          const ret = error && error.ret
            ? (Array.isArray(error.ret) ? error.ret.join("|") : String(error.ret)) : "";
          const why = ret || String((error && (error.message || error)) || "无返回");
          done(blocked(why) || {ok: false, why});
        });
    });
    const out = new Array(list.length);
    let next = 0;
    const pause = Math.max(0, Math.min(2000, Number(delayMs) || 0));
    const worker = async () => {
      for (;;) {
        if (blocked()) return;
        const mine = next;
        next += 1;
        if (mine >= list.length) return;
        out[mine] = await one(list[mine]);
        if (pause) await new Promise((done) => setTimeout(done, pause));   // 限速：别把 mtop 打太急
      }
    };
    const lanes = Math.max(1, Math.min(8, Number(workers) || 1));
    Promise.all(Array.from({length: Math.min(lanes, list.length)}, worker))
      .then(() => resolve(Array.from(out, (reply) => reply || stopped)))
      .catch((error) => resolve(list.map(() => stopped || {ok: false, why: String(error.message || error)})));
  });
}

async function runFlywheelCategories(item, config, payload) {
  let tab;
  const steps = [];
  const progress = (name, ok, detail) => {
    steps.push({name: String(name || "").slice(0, 60), ok: Boolean(ok),
      detail: String(detail || "").slice(0, 200)});
    if (steps.length > 40) steps.shift();
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, steps: steps.slice(-40)}),
    }).catch(() => {});
  };
  try {
    if (!payload.shop_name) throw new Error("缺少要核对的店铺名称");
    tab = await chrome.tabs.create({url: FLYWHEEL_SLOTS_PAGE, active: false});
    const loaded = await waitForTab(tab.id, 25000);
    if (!samePath(loaded.url, FLYWHEEL_SLOTS_PAGE)) {
      throw new Error("没有进入素材管理列表，请检查执行端所在浏览器的千牛登录");
    }
    const run = async (func, args) => {
      const [entry] = await chrome.scripting.executeScript(
        {target: {tabId: tab.id}, world: "MAIN", args: [...args, FLYWHEEL_BLOCK_PATTERNS], func});
      return (entry && entry.result) || null;
    };
    const cfg = await run(flywheelCategoryConfigPage,
      [FLYWHEEL_CATE_CONFIG_API, FLYWHEEL_CATE_SCENE, payload.shop_name, 20000]);
    if (cfg?.throttled) throw new Error(flywheelBlockedMessage(cfg));
    if (!cfg || !cfg.ok) throw new Error(`分类配置读不到：${String((cfg && cfg.why) || "无返回").slice(0, 120)}`);
    const codeMap = flywheelCategoryMap(cfg.model);
    const expect = flywheelCategoryExpect(cfg.model);
    // 读法（2026-12-21）：
    //   ① 四个分类筛选（44 个请求）：拿准四个标签——「重点待新增精选素材」只在按标签筛时才知道，
    //      它不在 itemCateList 里，所以按 GMV 达标查的那一遍拿不到它（实测那一列全是 0）；
    //   ② GMV 达标商品（payload.product_ids，10 个/请求）：补全量池 + 坑位（GMV 达标但不在四个分类里的）；
    //   ③ all：整表 807 页 —— 实测第 108 页就被千牛打断（TIMEOUT），只有显式 mode="all" 才走。
    // 默认 ① + ② 合并成一份快照：~80 个请求 / 2~3 分钟。
    const wanted = (Array.isArray(payload && payload.product_ids) ? payload.product_ids : [])
      .map((one) => String(one == null ? "" : one).trim())
      .filter((id) => /^[0-9]{6,20}$/.test(id));
    const rawMode = String((payload && payload.mode) || "");
    if (rawMode !== "all") {
      const filters = flywheelCategoryFilters(cfg.model);
      if (filters.some((filter) => !filter.condition)) {
        throw new Error("素材中心的分类配置里认不全这四个分类的筛选条件");
      }
      progress("四分类筛选", true, filters.map((filter) =>
        `${filter.label}=${JSON.stringify(filter.condition)}`).join("｜"));
      // 2026-12-22：限流期间给一条「便宜」的路 —— mode=ids 跳过四分类（省 44 个请求），
      // 只按 GMV 达标商品读标签+坑位（36 个请求）。代价：「重点待新增精选素材」拿不到
      // （那个标签不在 itemCateList 里，只有按标签筛才知道）。
      let tagged = {rows: [], counts: {}, totals: {}, pages: 0, scanned: 0};
      if (rawMode === "ids") {
        progress("跳过四分类筛选", true,
          "只按 GMV 达标商品读标签和坑位（省掉 44 个请求，今天被限流时的省电模式）");
      } else {
        tagged = await collectFlywheelCategories(
          (requests) => run(flywheelCategoryListPage,
            [FLYWHEEL_SLOTS_API, requests.map((one) => ({
              pageNo: one.pageNo, pageSize: FLYWHEEL_CATE_PAGE_SIZE, scene: "material_center",
              condition: JSON.stringify(one.condition), orderBys: "", statWindow: "30d",
              source: "qn_material_center"})), 20000, 250, 2]),
          {codeMap, filters, expect, onProgress: progress});
      }
      const merged = new Map();
      for (const row of tagged.rows) merged.set(row.product_id, {...row, tags: [...row.tags]});
      let extra = {rows: [], batches: 0, asked: 0, scanned: 0, dropped: 0};
      if (wanted.length) {
        const batch = 10;
        const chunks = [];
        for (let start = 0; start < wanted.length; start += batch) {
          chunks.push(wanted.slice(start, start + batch));
        }
        progress("按 GMV 达标商品补全量池", true,
          `${wanted.length} 个商品 / ${chunks.length} 个请求（每批 10 个，每批之间等 0.9 秒）`);
        extra = await collectFlywheelByIds(
          (chunk) => run(flywheelCategoryListPage,
            [FLYWHEEL_SLOTS_API, [{
              pageNo: 1, pageSize: chunk.length, scene: "material_center",
              condition: JSON.stringify({itemIds: chunk}), orderBys: "", statWindow: "30d",
              source: "qn_material_center"}], 20000, 900, 1]),
          chunks, {codeMap, onProgress: progress});
        for (const row of extra.rows) {
          const existing = merged.get(row.product_id);
          if (!existing) { merged.set(row.product_id, row); continue; }
          existing.tags = FLYWHEEL_CATEGORIES.filter(
            (tag) => existing.tags.includes(tag) || row.tags.includes(tag));
        }
      }
      const rows = [...merged.values()];
      const counts = {};
      for (const label of FLYWHEEL_CATEGORIES) {
        counts[label] = {listed: rows.filter((row) => row.tags.includes(label)).length};
      }
      return await report(config, item.rpa_id, {
        state: "ok",
        message: `读到 ${rows.length} 个商品（四分类筛选 ${tagged.rows.length} 个 + GMV 达标补充 `
          + `${extra.rows.length} 个；四类标签 `
          + `${FLYWHEEL_CATEGORIES.map((label) => counts[label].listed).join("/")} 个｜`
          + `${rawMode === "ids" ? "只按 ID 读" : "两段合计"} `
          + `${(rawMode === "ids" ? 0 : 44) + extra.batches} 个请求左右）`,
        facts: {rows, counts, categories: FLYWHEEL_CATEGORIES,
          platform_shop_id: payload.platform_shop_id,
          mode: rawMode === "ids" ? "ids" : "tags+gmv",
          scan: {tagged: tagged.rows.length, asked: wanted.length, batches: extra.batches,
            scanned: tagged.scanned + extra.scanned, dropped: extra.dropped},
        },
      });
    }
    progress("整表翻页", true, `全店商品逐页读（限速约 3 请求/秒，807 页要 5~8 分钟）`);
    const inventory = await collectFlywheelInventory(
      (pages) => run(flywheelCategoryListPage,
        [FLYWHEEL_SLOTS_API, pages.map((no) => ({
          pageNo: no, pageSize: FLYWHEEL_CATE_ALL_PAGE_SIZE, scene: "material_center",
          condition: "{}", orderBys: "", statWindow: "30d", source: "qn_material_center"})),
          20000, FLYWHEEL_CATE_ALL_DELAY, 2]),
      {codeMap, expect, onProgress: progress});
    await report(config, item.rpa_id, {
      state: "ok",
      message: `全量读到 ${inventory.rows.length} 个商品（四个分类 `
        + `${FLYWHEEL_CATEGORIES.map((label) => inventory.counts[label].listed).join("/")} 个｜`
        + `共 ${inventory.pages} 页）`,
      facts: {rows: inventory.rows, counts: inventory.counts, categories: FLYWHEEL_CATEGORIES,
        platform_shop_id: payload.platform_shop_id, mode: "all",
        scan: {total: inventory.total, pages: inventory.pages, scanned: inventory.scanned,
          dropped: inventory.dropped},
      },
    });
    return;
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", message: `素材中心分类读取失败：${String(error.message || error).slice(0, 200)}`,
    });
  } finally {
    if (tab?.id) await chrome.tabs.remove(tab.id).catch(() => {});
  }
}

/** 图文飞轮 · 素材中心「导出数据」（2026-12-23 attach 抓包实测的两个 mtop 接口）：
 *   ① mtop.taobao.guangguang.creator.download.task.create
 *        data = {scene:"search_rcmd_material_data",
 *                params:"{pageNo:1,pageSize:10,condition:'<分类条件>',statWindow:'1d'}",
 *                source:"qn_material_center"} → model.taskId
 *   ② mtop.taobao.guangguang.creator.download.task.status  data = {taskId, source}
 *        status 0（排队）→ 1（生成中）→ 完成时直接给 fileName + fileUrl
 *        （fileUrl 是约 2 分钟过期的签名 OSS 链接，中台拿到立刻下载）
 * 导出**不碰** mtop.taobao.feeds.material.item.list，所以不会触发「亲，访问太频繁」。
 * 全量那张表最大（1.4 MB、全店上万个商品）生成得最慢：5 个任务**一起建、轮着查**，
 * 总耗时约等于最慢那张，而不是 5 张相加（2026-12-23 两次实测：串行等法前 4 张小表
 * 吃掉 40 秒~3.5 分钟，全量只剩一点点预算，两次都「等生成超时」，快照缺的正是全量）。
 */
async function runFlywheelExport(item, config, payload) {
  let tab;
  try {
    const exports = Array.isArray(payload.exports) && payload.exports.length
      ? payload.exports
      : [{prefix: "高价值", condition: '{"highValue":1}', statWindow: "1d"},
         {prefix: "优选", condition: '{"shopRecommend":1}', statWindow: "1d"},
         {prefix: "重点", condition: '{"tags":["highValueNeedSa"]}', statWindow: "1d"},
         {prefix: "超级新品", condition: '{"super":1}', statWindow: "1d"},
         {prefix: "全量", condition: "{}", statWindow: "30d"}];
    tab = await chrome.tabs.create({url: FLYWHEEL_SLOTS_PAGE, active: false});
    const loaded = await waitForTab(tab.id, 25000);
    if (!samePath(loaded.url, FLYWHEEL_SLOTS_PAGE)) {
      throw new Error("没有进入素材管理列表，请检查执行端所在浏览器的千牛登录");
    }
    const [entry] = await chrome.scripting.executeScript({
      target: {tabId: tab.id}, world: "MAIN",
      args: [exports, 2500, 600000],
      func: flywheelExportPage,
    });
    const result = (entry && entry.result) || {};
    if (result.error) throw new Error(result.error);
    const done = (result.exports || []).filter((one) => one.fileUrl);
    await report(config, item.rpa_id, {
      state: done.length ? "ok" : "failed",
      message: `导出完成 ${done.length}/${(result.exports || []).length} 张表`
        + (result.error ? `（${String(result.error).slice(0, 80)}）` : ""),
      facts: {exports: result.exports || [], shop: result.shop || ""},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", message: `素材中心导出失败：${String(error.message || error).slice(0, 200)}`,
    });
  } finally {
    if (tab?.id) await chrome.tabs.remove(tab.id).catch(() => {});
  }
}

/** 注入页面：逐个条件 create → 轮询 status 到拿到 fileUrl → 回传列表。 */
function flywheelExportPage(exports, pollMs, totalMs) {
  return new Promise((resolve) => {
    const lib = (window.lib && window.lib.mtop) || window.mtop;
    if (!lib || typeof lib.request !== "function") {
      resolve({error: "页面里没有 lib.mtop（素材中心还没加载完或被登出）", exports: []});
      return;
    }
    const shopOf = () => ((document.querySelector('[class^="shopName--"],[class*="shopName--"]') || {}).innerText || "").trim();
    const call = (api, data, timeout) => new Promise((done) => {
      const timer = setTimeout(() => done({ok: false, why: "接口超时"}), timeout + 5000);
      lib.request({api, v: "1.0", data, type: "GET", dataType: "json", timeout})
        .then((res) => {
          clearTimeout(timer);
          const model = (res && res.data && (res.data.model || res.data)) || null;
          done(model ? {ok: true, model} : {ok: false, why: "没有返回 model"});
        })
        .catch((error) => {
          clearTimeout(timer);
          const ret = error && error.ret ? (Array.isArray(error.ret) ? error.ret.join("|") : String(error.ret)) : "";
          done({ok: false, why: ret || String((error && (error.message || error)) || "无返回")});
        });
    });
    const paused = (ms) => new Promise((done) => setTimeout(done, ms));
    (async () => {
      const started = Date.now();
      const deadline = started + totalMs;
      const records = [];
      // ① 先把 5 个导出任务一次性全建起来：生成在平台那一侧排队，我们只是等。
      //    2026-12-23 实测教训：原来是「建一张 → 等它好 → 再建下一张」，5 张串起来跑，
      //    前 4 张吃掉 ~3.5 分钟，最后那张「全量」（全店 11289 个商品、1.4 MB）
      //    只剩 180 秒预算 → 直接「等生成超时」，而当天快照缺的就是它。
      for (const item of exports) {
        const record = {prefix: item.prefix, condition: item.condition, polls: 0, ready: false};
        records.push(record);
        try {
          // statWindow 照页面原样发：四个分类标签是 1d，「全量」那张是 30d
          // （2026-12-23 实测：全量一律发 1d 时任务一直卡在 status=1，两次导出都缺全量）
          const created = await call("mtop.taobao.guangguang.creator.download.task.create", {
            scene: "search_rcmd_material_data",
            params: JSON.stringify({pageNo: 1, pageSize: 10, condition: item.condition,
              statWindow: String(item.statWindow || "1d")}),
            source: "qn_material_center",
          }, 20000);
          if (created.ok) record.taskId = created.model.taskId;
          else record.why = created.why;
        } catch (error) {
          record.why = String((error && error.message) || error).slice(0, 100);
        }
      }
      // ② 轮着问每个任务好了没：总耗时 ≈ 最慢那张表，而不是 5 张相加
      while (Date.now() < deadline) {
        const pending = records.filter((one) => one.taskId && !one.ready);
        if (!pending.length) break;
        await paused(pollMs);
        for (const record of pending) {
          if (Date.now() >= deadline) break;
          const status = await call("mtop.taobao.guangguang.creator.download.task.status", {
            taskId: record.taskId, source: "qn_material_center",
          }, 20000);
          record.polls += 1;
          if (!status.ok) { record.why = status.why; continue; }
          const model = status.model || {};
          record.status = model.status;
          if (model.fileUrl) {
            record.fileName = model.fileName || `${record.prefix}.xlsx`;
            record.fileUrl = model.fileUrl;
            record.why = "";
            record.ready = true;
          }
        }
      }
      for (const record of records) {
        if (record.ready || !record.taskId) continue;
        // 说清楚是「还在生成」还是「平台没回」：下次再超时能直接判断是加时间还是查接口
        record.why = `等生成超时（轮询 ${record.polls} 次，最后一次 status=`
          + `${record.status === undefined ? "无" : record.status}）`;
      }
      resolve({exports: records, shop: shopOf(), waited: Math.round((Date.now() - started) / 1000)});
    })();
  });
}

/** 诊断：开素材管理页 → 挂上 mtop/XHR/fetch 的钩子 → 点一个分类勾选框 → 把页面自己发的
 *  请求（含 data / URL / body，以及列表响应的总数与首行标签）抓回来。
 *  为什么要它：整表翻页（807 页）2026-12-21 实测触发「亲，访问太频繁，请稍后重试。」，
 *  得改成「按分类筛选后只翻几十页」——但 condition 里怎么按分类筛，试 30+ 键名都不认，
 *  只能让页面自己发一次、我们照着抄。只点一个勾选框，不会再打整表。 */
async function runFlywheelCateProbe(item, config, payload) {
  let tab;
  let created = false;
  try {
    // label 可以是分类名（点那个勾选框），也可以写成 "button:导出数据"（点那个按钮）
    const label = String(payload.label || FLYWHEEL_CATEGORIES[0]);
    const waitMs = Math.max(3000, Math.min(180000, Number(payload.wait_ms) || 9000));
    // 2026-12-23：attach 模式 —— 不自己开页面，挂在运营已经打开的那个素材管理页上，
    // 让运营自己点「导出数据」（导出要生成 1~2 分钟，还要点下载，得有人在页面上按）。
    const attach = Boolean(payload.attach);
    if (attach) {
      const tabs = await chrome.tabs.query({});
      tab = tabs.find((one) => one.url && samePath(one.url, FLYWHEEL_SLOTS_PAGE));
      if (!tab) {
        throw new Error("没找到已打开的素材管理列表页：先在这个浏览器里打开素材中心「搜推素材」列表页");
      }
      await chrome.tabs.update(tab.id, {active: true}).catch(() => {});
    } else {
      tab = await chrome.tabs.create({url: FLYWHEEL_SLOTS_PAGE, active: false});
      created = true;
      const loaded = await waitForTab(tab.id, 25000);
      if (!samePath(loaded.url, FLYWHEEL_SLOTS_PAGE)) {
        throw new Error("没有进入素材管理列表，请检查执行端所在浏览器的千牛登录");
      }
    }
    const [entry] = await chrome.scripting.executeScript({
      target: {tabId: tab.id}, world: "MAIN", args: [label, waitMs, 14000, !attach],
      func: flywheelCateCapturePage,
    });
    const result = (entry && entry.result) || {};
    if (result.error) throw new Error(result.error);
    await report(config, item.rpa_id, {
      state: "ok",
      message: attach
        ? `抓包 ${waitMs / 1000} 秒（挂在你打开的那个页面上，被抓到 ${result.requests?.length || 0} 条）`
        : `抓到 ${result.requests?.length || 0} 条请求（点了「${label}」）`,
      facts: {label, attach, requests: result.requests || [], clicked: Boolean(result.clicked),
        clickedTag: result.clickedTag || "", shop: result.shop || "", note: result.note || ""},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", message: `分类筛选抓包失败：${String(error.message || error).slice(0, 200)}`,
    });
  } finally {
    if (created && tab?.id) await chrome.tabs.remove(tab.id).catch(() => {});
  }
}

/** 注入页面：挂钩子 → 点分类勾选框 → 等页面自己发请求 → 还钩子 → 回抓到的请求。 */
function flywheelCateCapturePage(label, waitMs, readyMs, clickEnabled = true) {
  return new Promise((resolve) => {
    const requests = [];
    const clip = (value, limit) => {
      const text = typeof value === "string" ? value : String(value == null ? "" : value);
      return text.length > limit ? `${text.slice(0, limit)}…` : text;
    };
    const note = (entry) => { if (requests.length < 120) requests.push(entry); };
    const summary = (res) => {
      const model = res && res.data && (res.data.model || res.data);
      if (!model || !Array.isArray(model.data)) return "";
      const first = model.data[0] || {};
      return `totalCount=${model.totalCount}｜rows=${model.data.length}`
        + `｜首行 itemCateList=${JSON.stringify(first.itemCateList || null)}`;
    };
    const hooked = [];
    const hookMtop = (target, tag) => {
      if (!target || typeof target.request !== "function" || target.__fwCateHooked) return;
      const original = target.request;
      target.request = function (options, ...rest) {
        try {
          note({via: tag, api: String((options && options.api) || ""),
            v: String((options && options.v) || ""), type: String((options && options.type) || ""),
            data: clip(JSON.stringify((options && options.data) || {}), 1200)});
        } catch (error) { /* 抓包失败不能影响页面 */ }
        const out = original.call(this, options, ...rest);
        try {
          if (out && typeof out.then === "function") {
            out.then((res) => {
              const text = summary(res);
              if (text) note({via: `${tag}/响应`, api: String((options && options.api) || ""), data: text});
            }, () => {});
          }
        } catch (error) { /* ignore */ }
        return out;
      };
      target.__fwCateHooked = true;
      hooked.push(() => { target.request = original; target.__fwCateHooked = false; });
    };
    const openOriginal = XMLHttpRequest.prototype.open;
    const sendOriginal = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (method, url, ...rest) {
      this.__fwCate = {method: String(method || ""), url: String(url || "")};
      return openOriginal.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function (body) {
      try {
        const url = (this.__fwCate && this.__fwCate.url) || "";
        const text = `${url} ${String(body == null ? "" : body)}`;
        // 2026-12-23：只抓 mtop/h5api/material 会漏掉「导出数据」——它的地址可能是
        // /export/… 或别的域名，所以这里把**所有** XHR 都记下来（上限 120 条）
        note({via: /mtop|h5api|material/i.test(text) ? "xhr" : "xhr-all",
          method: (this.__fwCate || {}).method || "", url: clip(url, 1200),
          body: clip(body, 400)});
        // 2026-12-23：导出走 download.task.create / download.task.status 两个 mtop 接口，
        // 光有请求参数不够——要拿 status 的**响应**才知道下载链接在哪个字段。
        if (/download\.task/i.test(url)) {
          this.addEventListener("load", () => {
            try {
              note({via: "xhr-resp", api: /download\.task\.[a-z]+/i.exec(url)?.[0] || "",
                url: clip(url, 200), body: clip(this.responseText, 1500)});
            } catch (error) { /* ignore */ }
          });
        }
      } catch (error) { /* ignore */ }
      return sendOriginal.call(this, body);
    };
    const fetchOriginal = window.fetch;
    hookMtop(window.lib && window.lib.mtop, "lib.mtop");
    hookMtop(window.mtop, "window.mtop");
    if (typeof fetchOriginal === "function") {
      window.fetch = function (input, init) {
        try {
          const url = typeof input === "string" ? input : String((input && input.url) || "");
          const body = String((init && init.body) || "");
          note({via: /mtop|h5api|material/i.test(`${url} ${body}`) ? "fetch" : "fetch-all",
            url: clip(url, 1200), body: clip(body, 400)});
        } catch (error) { /* ignore */ }
        return fetchOriginal.apply(this, arguments);
      };
    }
    // 导出也可能是「页面自己造一个 Blob 再点 <a download>」：这两步也记下来
    const createObjectURLOriginal = URL.createObjectURL;
    if (typeof createObjectURLOriginal === "function") {
      URL.createObjectURL = function (blob) {
        try {
          note({via: "blob", url: `createObjectURL ${(blob && blob.size) || 0} 字节`
            + ` ${String((blob && blob.type) || "")}`});
        } catch (error) { /* ignore */ }
        return createObjectURLOriginal.apply(this, arguments);
      };
    }
    const anchorClickOriginal = HTMLAnchorElement.prototype.click;
    HTMLAnchorElement.prototype.click = function () {
      try {
        note({via: "anchor", url: clip(`${this.getAttribute("href") || ""} download=${this.getAttribute("download") || ""}`, 600)});
      } catch (error) { /* ignore */ }
      return anchorClickOriginal.apply(this, arguments);
    };
    const restore = () => {
      XMLHttpRequest.prototype.open = openOriginal;
      XMLHttpRequest.prototype.send = sendOriginal;
      if (typeof fetchOriginal === "function") window.fetch = fetchOriginal;
      if (typeof createObjectURLOriginal === "function") URL.createObjectURL = createObjectURLOriginal;
      HTMLAnchorElement.prototype.click = anchorClickOriginal;
      for (const undo of hooked) { try { undo(); } catch (error) { /* ignore */ } }
    };
    // 点谁：label 写 "button:导出数据" 就点那个按钮，否则点同名的分类勾选框
    const asButton = String(label || "").startsWith("button:");
    const text = asButton ? String(label).slice("button:".length).trim() : String(label || "");
    const findBox = () => {
      if (asButton) {
        const all = [...document.querySelectorAll("button,a,[role='button'],span,div")]
          .filter((node) => node.getClientRects().length && (node.innerText || "").trim() === text);
        if (!all.length) return null;
        // 2026-12-23：原来取文档顺序里第一个（常常是最外层的 div，点了没反应）。
        // 现在优先真按钮（button / role=button），否则取**最内层**那个。
        const buttons = all.filter((node) => node.tagName === "BUTTON"
          || node.getAttribute("role") === "button");
        const pool = buttons.length ? buttons : all;
        return pool[pool.length - 1];
      }
      return [...document.querySelectorAll('label,[role="checkbox"]')]
        .find((node) => node.getClientRects().length &&
          new RegExp(`^${text}\\s*\\d+`).test((node.innerText || node.getAttribute("aria-label") || "").trim()));
    };
    const shopOf = () => {
      const node = document.querySelector('[class^="shopName--"],[class*="shopName--"]');
      return ((node && node.innerText) || "").trim();
    };
    const started = Date.now();
    const waitFor = (test, done) => {
      const value = test();
      if (value || Date.now() - started > readyMs) { done(value); return; }
      setTimeout(() => waitFor(test, done), 300);
    };
    // 导出若是「开新窗口 / 触发下载」，也记下来（不然只能看到 XHR）
    const windowOpenOriginal = window.open;
    window.open = function (url, ...rest) {
      try { note({via: "window.open", url: clip(String(url || ""), 1200)}); } catch (error) { /* ignore */ }
      return windowOpenOriginal.call(this, url, ...rest);
    };
    waitFor(() => ((window.lib && window.lib.mtop) || window.mtop) && (clickEnabled ? findBox() : true),
      (ready) => {
      if (!ready) { restore(); window.open = windowOpenOriginal;
        resolve({requests, note: asButton ? `没等到「${text}」按钮` : "没等到素材列表或分类勾选框",
          shop: shopOf(), clicked: false}); return; }
      let clicked = false;
      let clickedTag = "";
      if (!clickEnabled) {
        // attach 模式：不点按钮，等运营自己点，抓他点出来的请求
        setTimeout(() => {
          restore();
          window.open = windowOpenOriginal;
          resolve({requests, clicked: false, shop: shopOf(), note: "attach 模式：没点按钮"});
        }, waitMs);
        return;
      }
      try {
        const target = findBox();
        clickedTag = target ? `${target.tagName}${target.className ? "." + String(target.className).slice(0, 40) : ""}` : "";
        target.click();
        clicked = true;
      } catch (error) { /* 下面统一报 */ }
      setTimeout(() => {
        restore();
        window.open = windowOpenOriginal;
        resolve({requests, clicked, clickedTag, shop: shopOf(), note: ""});
      }, waitMs);
    });
  });
}

async function readFlywheelSlotsPage(ids, expectedShop, pageBlockPattern, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  const visible = (node) => node.getClientRects().length > 0;
  const pause = () => new Promise((resolve) => setTimeout(resolve, 200));
  const blocked = () => new RegExp(pageBlockPattern).test(document.body?.innerText || "") ||
    [...document.querySelectorAll('iframe[src*="captcha"], iframe[src*="_____tmd_____"], #nc_1_wrapper')].some(visible);
  const normalizeShop = (value) => String(value || "").replace(/\s+/g, "");
  const shopName = () => [...document.querySelectorAll('[class*="shopName--"]')]
    .filter(visible).map((node) => node.innerText.trim()).find(Boolean) || "";

  let submitted = false;
  while (Date.now() < deadline) {
    if (blocked()) return {throttled: true, why: "页面要求验证或暂时限制访问"};
    const shop = shopName();
    if (shop && normalizeShop(shop) !== normalizeShop(expectedShop)) {
      return {why: "千牛当前店铺与排期店铺不一致"};
    }
    const field = document.querySelector('input#itemIds');
    if (!shop || !field || !visible(field) || field.disabled) {
      await pause();
      continue;
    }
    if (!submitted) {
      const value = ids.join(",");
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(field, value);
      field.dispatchEvent(new Event("input", {bubbles: true}));
      await pause();
      if (blocked()) return {throttled: true, why: "页面要求验证或暂时限制访问"};
      if (normalizeShop(shopName()) !== normalizeShop(expectedShop)) return {why: "筛选期间店铺发生变化"};
      const current = document.querySelector('input#itemIds');
      if (!current || current.value !== value) return {why: "千牛未接受商品 ID 筛选条件"};
      current.dispatchEvent(new KeyboardEvent("keydown", {
        key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true,
      }));
      submitted = true;
      await pause();
      continue;
    }

    const rows = [...document.querySelectorAll("table tbody tr")].filter(visible).map((row) => {
      const id = row.cells[0]?.innerText.match(/商品\s*ID[\s:：]*(\d{6,20})(?!\d)/i)?.[1];
      const grid = row.cells[2]?.querySelector('[class*="MaterialCell_container"]');
      return {id, cards: [...(grid?.children || [])]};
    }).filter((row) => row.id);
    if (rows.length !== ids.length || new Set(rows.map((row) => row.id)).size !== ids.length ||
        rows.some((row) => !ids.includes(row.id))) {
      await pause();
      continue;
    }
    const slots = rows.map(({id, cards}) => {
      if (!cards.length || !cards.every((card) => card.classList.contains("feeds-single-goods-content-item"))) return null;
      const free = cards.filter((card) => card.querySelector('button[aria-label="发布素材"], button[aria-label^="发布素材，"]'));
      if (cards.some((card) => !free.includes(card) && !/\bID\s*[：:]?\s*\d{6,20}\b/.test(card.innerText))) return null;
      return {product_id: id, used_slots: cards.length - free.length, max_slots: cards.length};
    });
    if (slots.every(Boolean)) return {ok: true, slots, shop};
    await pause();
  }
  return {why: submitted ? "页面未完整返回所查商品或坑位结构无法确认" : "未找到已登录的素材中心商品筛选框"};
}

async function runFlywheelSlots(item, config, payload) {
  const ids = [];
  const seenIds = new Set();
  for (const raw of (Array.isArray(payload.product_ids) ? payload.product_ids : [])) {
    const id = String(raw == null ? "" : raw).trim();
    if (!/^[0-9]{6,20}$/.test(id) || seenIds.has(id)) continue;
    seenIds.add(id);
    ids.push(id);
  }
  const steps = [];
  const progress = (name, ok, detail) => {
    steps.push({name: String(name || "").slice(0, 60), ok: Boolean(ok),
      detail: String(detail || "").slice(0, 200)});
    if (steps.length > 40) steps.shift();
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, steps: steps.slice(-40)}),
    }).catch(() => {});
  };
  const slots = [];
  let tab;
  const facts = {shop_id: payload.shop_id || "", day: payload.day || "", channel: "material_center_ui", steps};
  try {
    if (!ids.length) throw new Error("没有待查询的商品 ID");
    if (!payload.shop_name) throw new Error("缺少用于核对千牛页面的店铺名称");
    tab = await chrome.tabs.create({url: FLYWHEEL_SLOTS_PAGE, active: false});
    const loaded = await waitForTab(tab.id, 25000);
    if (!samePath(loaded.url, FLYWHEEL_SLOTS_PAGE)) throw new Error("未进入素材中心，请检查千牛登录状态");
    const batch = 10;
    let verifiedShop = "";
    for (let start = 0; start < ids.length; start += batch) {
      const chunk = ids.slice(start, start + batch);
      const [entry] = await chrome.scripting.executeScript({
        target: {tabId: tab.id}, func: readFlywheelSlotsPage,
        args: [chunk, payload.shop_name, FLYWHEEL_BLOCK_PATTERNS.page, 16000],
      });
      const reply = entry?.result || {why: "素材中心页面未返回坑位"};
      progress(`坑位 ${start + 1}–${start + chunk.length}`, reply.ok,
        reply.ok ? `返回 ${reply.slots.length} 个商品` : reply.why);
      if (reply.throttled) {
        return await report(config, item.rpa_id, {
          state: "failed", error_type: "flywheel_slots_platform_blocked",
          message: flywheelBlockedMessage(reply),
          facts: {...facts, slots: [], missing: ids},
        });
      }
      if (!reply.ok) throw new Error(reply.why);
      verifiedShop = payload.shop_name;
      slots.push(...reply.slots);
    }
    await report(config, item.rpa_id, {
      state: "ok", message: `素材中心页面读到 ${slots.length}/${ids.length} 个商品的坑位`,
      facts: {...facts, verified_shop_name: verifiedShop, slots, missing: []},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "flywheel_slots_failed",
      message: `坑位快照失败：${String(error.message || error).slice(0, 160)}`,
      facts: {...facts, slots: [], missing: ids},
    });
  } finally {
    if (tab?.id) await chrome.tabs.remove(tab.id).catch(() => {});
  }
}


/** 纯 JS 的 MD5（16 进制）：淘宝 h5api 的 sign = md5(token&t&appKey&data)，
 *  service worker 里 WebCrypto 没有 MD5，只能自己算。 */
function md5Hex(input) {
  const bytes = new TextEncoder().encode(String(input));
  const length = bytes.length;
  const bitLength = length * 8;
  const size = (((length + 8) >> 6) + 1) * 64;
  const buffer = new Uint8Array(size);
  buffer.set(bytes);
  buffer[length] = 0x80;
  const view = new DataView(buffer.buffer);
  view.setUint32(size - 8, bitLength >>> 0, true);
  view.setUint32(size - 4, Math.floor(bitLength / 4294967296), true);
  const shift = [
    7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22,
    5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20,
    4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23,
    6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21,
  ];
  const K = [];
  for (let index = 0; index < 64; index += 1) {
    K[index] = Math.floor(Math.abs(Math.sin(index + 1)) * 4294967296) >>> 0;
  }
  let a0 = 0x67452301;
  let b0 = 0xefcdab89;
  let c0 = 0x98badcfe;
  let d0 = 0x10325476;
  for (let offset = 0; offset < size; offset += 64) {
    const M = [];
    for (let index = 0; index < 16; index += 1) {
      M[index] = view.getUint32(offset + index * 4, true);
    }
    let A = a0;
    let B = b0;
    let C = c0;
    let D = d0;
    for (let index = 0; index < 64; index += 1) {
      let F = 0;
      let g = 0;
      if (index < 16) { F = (B & C) | (~B & D); g = index; }
      else if (index < 32) { F = (D & B) | (~D & C); g = (5 * index + 1) % 16; }
      else if (index < 48) { F = B ^ C ^ D; g = (3 * index + 5) % 16; }
      else { F = C ^ (B | ~D); g = (7 * index) % 16; }
      F = (F + A + K[index] + M[g]) >>> 0;
      A = D;
      D = C;
      C = B;
      B = (B + (((F << shift[index]) | (F >>> (32 - shift[index]))) >>> 0)) >>> 0;
    }
    a0 = (a0 + A) >>> 0;
    b0 = (b0 + B) >>> 0;
    c0 = (c0 + C) >>> 0;
    d0 = (d0 + D) >>> 0;
  }
  const out = new DataView(new ArrayBuffer(16));
  out.setUint32(0, a0, true);
  out.setUint32(4, b0, true);
  out.setUint32(8, c0, true);
  out.setUint32(12, d0, true);
  return [...new Uint8Array(out.buffer)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}


/** 直接打淘宝 h5api（用的是浏览器登录态 cookie，不需要开放平台授权）。
 *  sign = md5(token & t & appKey & data)，token 来自 cookie `_m_h5_tk`（值形如 token_时间戳）。 */
async function mtopCall(api, dataObj, options = {}) {
  const version = String(options.version || "1.0");
  const appKey = String(options.appKey || "12574478");
  const data = JSON.stringify(dataObj);
  const readToken = async () => {
    const cookie = await chrome.cookies.get({url: "https://h5api.m.taobao.com/", name: "_m_h5_tk"});
    return String(cookie?.value || "").split("_")[0];
  };
  let token = await readToken();
  const useGet = String(options.method || "").toUpperCase() === "GET";
  // 默认沿用老参数（H5Request/AntiCreep/AntiFlood）——图片空间、商品详情那几条通道一直这么调；
  // 有的接口（如 feeds.material.item.list）会被这套参数卡成 FAIL_SYS_ILLEGAL_ACCESS，
  // 那种情况下传 flags:false + ttid，照页面 lib.mtop 的真实参数发。
  const fire = async (useToken) => {
    const t = String(Date.now());
    const sign = md5Hex(`${useToken}&${t}&${appKey}&${data}`);
    const parts = ["jsv=2.6.1", `appKey=${appKey}`, `t=${t}`, `sign=${sign}`, `api=${api}`, `v=${version}`];
    if (options.ttid) parts.push(`ttid=${encodeURIComponent(String(options.ttid))}`);
    parts.push("type=originaljson");
    if (options.syncCookie) parts.push("syncCookieMode=true");
    parts.push("dataType=json");
    if (options.flags !== false) parts.push("H5Request=true", "AntiCreep=true", "AntiFlood=true");
    const url = `https://h5api.m.taobao.com/h5/${api}/${version}/?${parts.join("&")}`;
    const response = await fetch(useGet ? `${url}&data=${encodeURIComponent(data)}` : url, {
      method: useGet ? "GET" : "POST",
      credentials: "include",
      headers: useGet ? undefined : {"Content-Type": "application/x-www-form-urlencoded"},
      body: useGet ? undefined : `data=${encodeURIComponent(data)}`,
    });
    const text = await response.text();
    let json = null;
    try { json = JSON.parse(text); } catch (error) {
      return {ok: false, ret: "", why: `非 JSON（${text.slice(0, 100)}）`, textLength: text.length};
    }
    const ret = String(json?.ret?.[0] || "");
    return {ok: /SUCCESS/i.test(ret), ret, data: json?.data, textLength: text.length};
  };
  let result = await fire(token);
  // 令牌为空/过期时接口会下发新的 _m_h5_tk，重来一次即可
  if (!result.ok && /令牌|TOKEN/i.test(String(result.ret || result.why || ""))) {
    token = await readToken();
    if (token) result = await fire(token);
  }
  result.token = token ? "有" : "无";
  return result;
}


/** 从 mtop 详情响应里刨出主图/标题（不同接口字段名不一样，能刨到就行）。 */
/** 从详情响应里刨「商家编码/款号」候选：淘宝字段名各版本不一样，按关键词+形态双筛。 */
function pickCodeFields(payload) {
  const hits = [];
  const seen = new Set();
  const push = (key, value) => {
    const text = String(value || "").trim();
    if (!text || text.length > 32) return;
    const keyHit = /(outer|code|art|merchant|seller_?code|style|款号|商家编码|货号)/i.test(key);
    const shapeHit = /^[A-Za-z0-9][A-Za-z0-9-]{5,19}$/.test(text) && /[0-9]/.test(text)
      && /[A-Za-z]/.test(text);
    if (!keyHit && !shapeHit) return;
    const signature = `${key}=${text}`;
    if (seen.has(signature)) return;
    seen.add(signature);
    hits.push({key, value: text});
  };
  const walk = (node, path, depth) => {
    if (!node || depth > 8 || hits.length > 40) return;
    if (Array.isArray(node)) {
      for (const item of node.slice(0, 30)) walk(item, path, depth + 1);
      return;
    }
    if (typeof node !== "object") return;
    for (const [key, value] of Object.entries(node)) {
      const nextPath = path ? `${path}.${key}` : key;
      if (typeof value === "string" || typeof value === "number") push(nextPath, value);
      else walk(value, nextPath, depth + 1);
    }
  };
  walk(payload, "", 0);
  return hits.slice(0, 40);
}


/** 取「款号/商家编码」：实测在 plusViewVO.industryParamVO.basicParamList[] 里，
 *  数组项形如 {valueName:"B0626H5D072", ...}。规则：先把所有「长得像款号」的 valueName
 *  收起来，再优先挑同对象里带「商家编码/款号/货号」字样的那个。 */
/** 从详情页 HTML 里捞「款号/商家编码」。
 *
 *  h5api（mtop）这条路今天有一半商品连主图都拿不到，回落成「后台抓 HTML」；
 *  而 HTML 分支以前**根本不解析款号**，于是 `style_mappings` 没记录，
 *  共享盘归档目录只能退化成裸商品 ID（`1086442761865` 而不是 `B0625B5DLY2-1086442761865`）。
 *  淘宝把中文转义成 \\uXXXX 的地方也要能认，所以先做一次反转义再匹配。 */
function pickStyleCodeFromHtml(html) {
  const looksLikeCode = (value) => /^[A-Za-z0-9][A-Za-z0-9-]{5,19}$/.test(String(value || ""))
    && /[A-Za-z]/.test(String(value)) && /[0-9]/.test(String(value));
  const raw = String(html || "");
  const unescaped = raw.replace(/\\u([0-9a-fA-F]{4})/g,
    (_, hex) => String.fromCharCode(parseInt(hex, 16)));
  const patterns = [
    /"?(?:artNo|art_no|artNumber|styleCode|style_code|outerId|outer_id)"?\s*[:=]\s*"?([A-Za-z0-9][A-Za-z0-9-]{5,19})/i,
    /(?:商家编码|货号|款号|货品编码|商品编码)[^A-Za-z0-9]{0,12}([A-Za-z0-9][A-Za-z0-9-]{5,19})/,
  ];
  for (const text of [raw, unescaped]) {
    for (const pattern of patterns) {
      const match = text.match(pattern);
      if (match && looksLikeCode(match[1])) return String(match[1]);
    }
  }
  return "";
}


function pickStyleCode(payload) {
  const looksLikeCode = (value) => /^[A-Za-z0-9][A-Za-z0-9-]{5,19}$/.test(String(value || ""))
    && /[A-Za-z]/.test(String(value)) && /[0-9]/.test(String(value));
  const hits = [];
  const walk = (node, depth) => {
    if (!node || depth > 9 || hits.length > 30) return;
    if (Array.isArray(node)) {
      for (const item of node.slice(0, 40)) walk(item, depth + 1);
      return;
    }
    if (typeof node !== "object") return;
    const value = String(node.valueName || "").trim();
    if (looksLikeCode(value)) {
      const labels = Object.entries(node)
        .filter(([key, item]) => key !== "valueName" && typeof item === "string")
        .map(([, item]) => String(item));
      hits.push({value, labels: labels.slice(0, 4)});
    }
    for (const [, child] of Object.entries(node)) walk(child, depth + 1);
  };
  walk(payload, 0);
  const strong = hits.find((row) => row.labels.some((label) =>
    /商家编码|款号|货号|货品编码|style|art[_.]?no/i.test(label)));
  const picked = strong || hits[0] || null;
  return {code: picked ? picked.value : "",
    from: picked ? (picked.labels.find((label) => /商家编码|款号|货号/.test(label)) || "") : "",
    candidates: hits.slice(0, 5)};
}


function pickItemImages(payload) {
  const urls = [];
  const push = (value) => {
    const text = String(value || "").replace(/\\/g, "");
    if (!/alicdn\.com\//i.test(text)) return;
    if (!/\.(jpg|jpeg|png|webp)/i.test(text)) return;
    const url = text.startsWith("//") ? text : text.replace(/^https?:/, "");
    if (!urls.includes(url)) urls.push(url);
  };
  const title = [];
  const walk = (node, depth) => {
    if (!node || depth > 8 || urls.length > 30) return;
    if (typeof node === "string") {
      push(node);
      return;
    }
    if (Array.isArray(node)) {
      for (const item of node.slice(0, 40)) walk(item, depth + 1);
      return;
    }
    if (typeof node !== "object") return;
    for (const [key, value] of Object.entries(node)) {
      if (/^(title|itemTitle|subtitle|shortTitle)$/i.test(key) && typeof value === "string"
          && value.length > 4) {
        title.push(value.slice(0, 80));
      }
      if (/image|img|pic|photo|thumb/i.test(key)) walk(value, depth + 1);
      else if (typeof value === "object") walk(value, depth + 1);
    }
  };
  walk(payload, 0);
  return {images: urls, title: title[0] || ""};
}


async function runMtopProbe(item, config, payload) {
  /** 诊断：直接用 h5api（浏览器登录态）拉商品详情，看哪些接口/字段能拿到主图。 */
  const productId = String(payload.product_id || "").trim();
  const steps = [];
  const record = (name, ok, detail) => {
    steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 600)});
  };
  const candidates = [
    {api: "mtop.taobao.detail.getdetail", version: "1.0", data: {itemNumId: productId}},
    {api: "mtop.taobao.pcdetail.data.get", version: "1.0",
      data: {id: productId, detail_v: "3.3.2", exParams: "{}"}},
    {api: "mtop.taobao.relationrecommend.wirelessrecommend.recommend", version: "2.0",
      data: {itemid: productId}},
  ];
  try {
    const found = [];
    for (const candidate of candidates) {
      let result = null;
      try {
        result = await mtopCall(candidate.api, candidate.data, {version: candidate.version});
      } catch (error) {
        record(candidate.api, false, `调用异常 ${String(error.message || error).slice(0, 120)}`);
        continue;
      }
      const picked = result.ok ? pickItemImages(result.data) : {images: [], title: ""};
      record(candidate.api, result.ok && picked.images.length > 0,
        `ok=${result.ok}｜ret=${String(result.ret).slice(0, 60)}｜token=${result.token}`
        + `｜响应 ${result.textLength || 0} 字节｜图片 ${picked.images.length} 张`
        + `｜标题「${String(picked.title).slice(0, 30)}」`
        + `｜样例 ${picked.images.slice(0, 3).join(" ").slice(0, 200)}`
        + `｜款号候选 ${(result.ok ? pickCodeFields(result.data) : []).slice(0, 6)
          .map((row) => `${row.key}=${row.value}`).join(" / ").slice(0, 220)}`
        + `｜款号规则命中 ${JSON.stringify(result.ok ? pickStyleCode(result.data) : {})}`
          .slice(0, 260));
      if (result.ok && picked.images.length) {
        found.push({api: candidate.api, version: candidate.version, images: picked.images,
          title: picked.title, codes: pickCodeFields(result.data)});
      }
    }
    const best = found.sort((left, right) => right.images.length - left.images.length)[0];
    await report(config, item.rpa_id, {
      state: best ? "ok" : "failed",
      message: best
        ? `h5api 可用：${best.api} 拿到 ${best.images.length} 张主图`
        : "h5api 三个候选接口都没刨到主图",
      facts: {product_id: productId, steps, best: best || null},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "mtop_probe_error",
      message: `h5api 探测出错：${String(error.message || error).slice(0, 180)}`,
      facts: {product_id: productId, steps},
    });
  }
}


/** 不开标签页的采集：扩展后台带 cookie 直接取商品详情页 HTML，解析主图再回传中台。
 *
 *  实测（2026-12-02）：item.taobao.com 详情页在扩展后台 fetch 能拿到 112KB 完整 HTML、
 *  含 `"images":[...]` 主图数组，没有登录墙 —— 所以「采集必须开一个标签页」不是必须的。
 */
async function collectProductViaFetch(config, productId, shopId) {
  const pageUrl = `https://item.taobao.com/item.htm?id=${productId}`;
  const save = async (page_url, title, images, styleCode) => {
    const saved = await request(config, "/api/materials/browser", {
      method: "POST",
      body: JSON.stringify({
        product_id: productId, shop_id: shopId || config.shopId, page_url,
        title, main_images: images.slice(0, 10), detail_images: [], generator: "template",
        style_code: String(styleCode || ""),
      }),
    });
    return {mains: Number(saved.main_count || 0), details: Number(saved.detail_count || 0)};
  };
  // ① 先打 h5api（结构化 JSON，字段最全；实测 mtop.taobao.pcdetail.data.get 能拿 11 张主图+完整标题）
  try {
    const result = await mtopCall("mtop.taobao.pcdetail.data.get",
      {id: productId, detail_v: "3.3.2", exParams: "{}"}, {version: "1.0"});
    if (result.ok) {
      const picked = pickItemImages(result.data);
      if (picked.images.length) {
        const style = pickStyleCode(result.data);
        const saved = await save(pageUrl, picked.title, picked.images, style.code);
        return {ok: saved.mains > 0, via: "mtop", mains: saved.mains, details: saved.details,
          pageUrl, title: picked.title, parsed: picked.images.length, style_code: style.code,
          why: saved.mains > 0 ? "" : "h5api 拿到图但主图落地 0 张"};
      }
    }
  } catch (error) { /* 落到 HTML 抓取 */ }
  const response = await fetch(pageUrl, {credentials: "include", cache: "no-store"});
  const html = await response.text();
  if (!response.ok || html.length < 20000) {
    return {ok: false, why: `HTTP ${response.status}｜${html.length} 字节（可能是登录墙）`};
  }
  const gallery = html.match(/"images"\s*:\s*\[([^\]]*)\]/);
  const mainImages = [];
  const pushUrl = (value) => {
    const url = String(value || "").replace(/\\/g, "");
    if (!/alicdn\.com\//i.test(url)) return;
    if (!/\.(jpg|jpeg|png|webp)/i.test(url)) return;
    if (mainImages.includes(url)) return;
    mainImages.push(url);
  };
  for (const row of (gallery ? gallery[1].match(/\/\/[^\s"',]+/g) || [] : [])) pushUrl(row);
  if (!mainImages.length) {
    for (const row of (html.match(/"(?:imageUrl|picUrl|pic_url)"\s*:\s*"([^"]+)"/g) || [])) {
      const match = row.match(/:\s*"([^"]+)"/);
      if (match) pushUrl(match[1]);
    }
  }
  const title = String((html.match(/<title>([^<]*)<\/title>/i) || ["", ""])[1] || "")
    .replace(/\s*[-—]\s*(淘宝网|天猫|Tmall).*$/i, "").trim();
  if (!mainImages.length) {
    return {ok: false, why: `取到 HTML（${html.length} 字节）但没解析出主图`};
  }
  // HTML 分支同样要把款号捞出来，否则归档目录只能用裸商品 ID
  const htmlStyle = pickStyleCodeFromHtml(html);
  const saved = await request(config, "/api/materials/browser", {
    method: "POST",
    body: JSON.stringify({
      product_id: productId, shop_id: shopId || config.shopId, page_url: pageUrl,
      title, main_images: mainImages.slice(0, 10), detail_images: [], generator: "template",
      style_code: htmlStyle,
    }),
  });
  const mains = Number(saved.main_count || 0);
  return {ok: mains > 0, via: "html", mains, details: Number(saved.detail_count || 0), pageUrl, title,
    parsed: mainImages.length, style_code: htmlStyle,
    why: mains > 0 ? "" : "回传成功但主图落地 0 张"};
}


async function runDetailFetch(item, config, payload) {
  /** 实验：不打开标签页，直接在扩展后台带 cookie 抓商品详情，看能不能拿到主图。
   *
   *  目的：把「采集素材必须开一个商品页标签」换成无窗口抓取。
   *  三种来源都试：PC 详情页 / h5 详情页 / 手机版聚合接口页面。
   */
  const productId = String(payload.product_id || "").trim();
  const steps = [];
  const record = (name, ok, detail) => {
    steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 600)});
  };
  const urls = [
    `https://item.taobao.com/item.htm?id=${productId}`,
    `https://detail.tmall.com/item.htm?id=${productId}`,
    `https://h5.m.taobao.com/awp/core/detail.htm?id=${productId}`,
  ];
  try {
    const cookies = await chrome.cookies.getAll({domain: "taobao.com"}).catch(() => []);
    const tmallCookies = await chrome.cookies.getAll({domain: "tmall.com"}).catch(() => []);
    record("cookie", cookies.length > 0,
      `taobao.com ${cookies.length} 个（含登录态 ${cookies.some((row) => /cookie2|_tb_token|unb/.test(row.name)) ? "是" : "否"}）`
      + `｜tmall.com ${tmallCookies.length} 个`);
    const results = [];
    for (const url of urls) {
      try {
        const response = await fetch(url, {credentials: "include", cache: "no-store"});
        const text = await response.text();
        const pics = [...new Set((text.match(
          /(?:https?:)?\/\/[a-z0-9.-]*alicdn\.com\/[^"'\s\\]+\.(?:jpg|jpeg|png|webp)/gi) || [])
          .map((row) => row.replace(/\\/g, "")))];
        const keys = [...new Set((text.match(
          /(?:pic_url|picUrl|mainPic|"images"|item_imgs|imageUrl)["']?\s*[:=]/gi) || [])
          .map((row) => row.slice(0, 20)))];
        results.push({url, status: response.status, length: text.length,
          pics: pics.length, sample: pics.slice(0, 4), keys: keys.slice(0, 6),
          loginWall: /登录|login\.taobao|havanaOne/.test(text.slice(0, 4000))});
      } catch (error) {
        results.push({url, error: String(error.message || error).slice(0, 160)});
      }
    }
    for (const row of results) {
      record(`抓取 ${row.url.split("?")[0]}`, !row.error && row.pics > 0,
        row.error ? row.error
          : `HTTP ${row.status}｜${row.length} 字节｜图片 ${row.pics} 张｜字段 ${row.keys.join("/") || "无"}`
            + `｜登录墙 ${row.loginWall}｜样例 ${(row.sample || []).join(" ").slice(0, 200)}`);
    }
    const best = results.filter((row) => row.pics > 0).sort((left, right) => right.pics - left.pics)[0];
    await report(config, item.rpa_id, {
      state: best ? "ok" : "failed",
      message: best
        ? `后台抓取可用：${best.pics} 张图（HTTP ${best.status}，无需开标签页）`
        : "后台抓取拿不到图：三个入口都没返回可用的图片地址",
      facts: {product_id: productId, steps, results},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "detail_fetch_error",
      message: `后台抓取出错：${String(error.message || error).slice(0, 180)}`,
      facts: {product_id: productId, steps},
    });
  }
}


/** 采集商品素材：先试「后台 fetch 不开窗」，不行再打开商品页渲染采集。 */
async function runStyleCodeFetch(item, config, payload) {
  /** 只取「款号/商家编码」：走 h5api 详情，不下载图片，用来给历史商品补映射。
   *
   *  h5api 拿不到（今天有一半商品是这样）就回落成后台抓详情页 HTML 再正则，
   *  两条都不通才报失败。 */
  const productId = String(payload.product_id || "").trim();
  const steps = [];
  try {
    const result = await mtopCall("mtop.taobao.pcdetail.data.get",
      {id: productId, detail_v: "3.3.2", exParams: "{}"}, {version: "1.0"});
    const style = result.ok ? pickStyleCode(result.data) : {code: "", candidates: []};
    const title = result.ok ? pickItemImages(result.data).title : "";
    steps.push({name: "h5api", ok: Boolean(style.code),
      detail: `ret=${String(result.ret).slice(0, 40)}｜款号=${style.code || "未取到"}`
        + `｜来源=${style.from || "-"}｜候选=${(style.candidates || [])
          .map((row) => row.value).join("/").slice(0, 120)}`});
    let code = style.code;
    if (!code) {
      // 兜底：后台抓详情页 HTML（带 cookie，实测 100KB+ 完整页面）
      try {
        const response = await fetch(`https://item.taobao.com/item.htm?id=${productId}`,
          {credentials: "include", cache: "no-store"});
        const html = await response.text();
        code = pickStyleCodeFromHtml(html);
        steps.push({name: "html", ok: Boolean(code),
          detail: `HTTP ${response.status}｜${html.length} 字节｜款号=${code || "未取到"}`});
      } catch (error) {
        steps.push({name: "html", ok: false,
          detail: `抓页面出错：${String(error.message || error).slice(0, 120)}`});
      }
    }
    await report(config, item.rpa_id, {
      state: code ? "ok" : "failed",
      message: code ? `取到款号 ${code}` : "商品详情里没找到款号/商家编码（接口与页面都没取到）",
      facts: {product_id: productId, style_code: code, title: String(title).slice(0, 60),
        steps},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "style_code_error",
      message: `取款号出错：${String(error.message || error).slice(0, 160)}`, facts: {steps},
    });
  }
}


async function clearGuangheWorkFilters(tabId) {
  /** 作品管理页会记住日期/审核状态筛选；不先清掉，旧作品按 ID 也搜不到
   *  （2027-01-01 实测：12/11、12/17 的审核不通过作品全部搜不到，近期作品能搜到）。 */
  return chrome.scripting.executeScript({
    target: {tabId},
    func: () => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "")
        .replace(/\s+/g, " ").trim();
      const visible = (node) => {
        const rect = node.getBoundingClientRect();
        return rect.width > 2 && rect.height > 2 && getComputedStyle(node).display !== "none";
      };
      const node = [...document.querySelectorAll("a, button, span, div")]
        .filter((el) => visible(el) && /^(清除条件|重置|清空筛选)$/.test(textOf(el)))
        .sort((left, right) => textOf(left).length - textOf(right).length)[0];
      if (!node) return "";
      node.click();
      return textOf(node);
    },
  }).then((out) => String(out?.[0]?.result || "")).catch(() => "");
}


async function runGuangheWorkStatus(item, config, payload) {
  /** 回采「我的作品」列表：把每条作品的 ID / 标题 / 状态读回来，供中台回写。
   *
   *  光合后台：https://creator.guanghe.taobao.com/page/workspace/tb
   */
  const url = String(payload.url || "https://creator.guanghe.taobao.com/page/workspace/tb");
  const pages = Math.max(1, Math.min(5, Number(payload.pages) || 2));
  const steps = [];
  const record = (name, ok, detail) => {
    steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 500)});
  };
  let tabId = 0;
  let attached = false;
  const rowsAll = [];
  try {
    const tab = await ensureTab(url);
    tabId = tab.id;
    await waitForTab(tabId, 45000).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 4000));
    try {
      await chrome.debugger.attach({tabId}, "1.3");
      attached = true;
      await chrome.debugger.sendCommand({tabId}, "Page.enable").catch(() => {});
      await chrome.windows.update(tab.windowId, {focused: true}).catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
    } catch (error) {
      record("调试通道", false, String(error.message || error).slice(0, 120));
    }
    const scrape = async () => chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "")
          .replace(/\s+/g, " ").trim();
        const visible = (node) => {
          const rect = node.getBoundingClientRect();
          return rect.width > 60 && rect.height > 30;
        };
        const STATUS = new RegExp("(公域审核中|审核中|审核通过|已通过|审核不通过|未通过|"
          + "发布成功|已发布|仅自己可见|已删除|已下架|草稿|审核异常)");
        const rows = [];
        for (const node of document.querySelectorAll("div, li, tr, article, section")) {
          if (!visible(node)) continue;
          const text = textOf(node);
          if (text.length < 8 || text.length > 400) continue;
          const idMatch = text.match(/ID[:：]\s*(\d{10,24})/);
          if (!idMatch) continue;
          const statusMatch = text.match(STATUS);
          rows.push({id: idMatch[1], status: statusMatch ? statusMatch[1] : "",
            text: text.slice(0, 200)});
        }
        // 同样的作品会出现在父/子容器里，按 id 去重，保留信息最全的那条
        const byId = new Map();
        for (const row of rows) {
          const current = byId.get(row.id);
          if (!current || (row.text.length > current.text.length)) byId.set(row.id, row);
        }
        return {page: location.href, works: [...byId.values()]};
      },
    }).then((out) => out?.[0]?.result || {works: []}).catch(() => ({works: []}));
    // ① 有作品 ID 就逐个用「搜索」定位（最快最准，不受分页/排序影响）
    const cleared = await clearGuangheWorkFilters(tabId);
    if (cleared) {
      record("清除作品筛选", true, `已点「${cleared}」，避免旧作品被日期/状态筛选挡住`);
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
    const ids = (Array.isArray(payload.ids) ? payload.ids : []).map((row) => String(row || "").trim())
      .filter((row) => /^\d{10,24}$/.test(row)).slice(0, 60);
    if (ids.length) {
      const typeSearch = async (value) => chrome.scripting.executeScript({
        target: {tabId}, args: [value],
        func: (want) => {
          const input = [...document.querySelectorAll("input")]
            .find((node) => /作品ID|关键字|请输入/.test(node.getAttribute("placeholder") || ""));
          if (!input) return false;
          const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
          input.focus();
          if (setter) setter.call(input, want); else input.value = want;
          input.dispatchEvent(new Event("input", {bubbles: true}));
          input.dispatchEvent(new Event("change", {bubbles: true}));
          return true;
        },
      }).then((out) => Boolean(out?.[0]?.result)).catch(() => false);
      const clickSearch = async () => chrome.scripting.executeScript({
        target: {tabId},
        func: () => {
          const node = [...document.querySelectorAll("button, [role='button'], span, a")]
            .filter((item) => {
              const rect = item.getBoundingClientRect();
              return rect.width > 10 && rect.height > 10;
            })
            .find((item) => /^搜索$/.test((item.innerText || "").trim()));
          if (!node) return false;
          node.click();
          return true;
        },
      }).then((out) => Boolean(out?.[0]?.result)).catch(() => false);
      const readRow = async (workId) => chrome.scripting.executeScript({
        target: {tabId}, args: [workId, Boolean(payload.probe_actions)],
        func: (want, probe) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "")
            .replace(/\s+/g, " ").trim();
          const STATUS = /(公域审核中|审核中|审核通过|已通过|审核不通过|未通过|发布成功|已发布|仅自己可见|已删除|已下架|草稿|审核异常)/;
          const all = [...document.querySelectorAll("div, li, tr, article, section")]
            .filter((node) => {
              const rect = node.getBoundingClientRect();
              return rect.width > 300 && rect.height > 60;
            })
            .map((node) => ({node, text: textOf(node)}))
            .filter((row) => row.text.includes(want) && /ID[:：]\s*\d{10,24}/.test(row.text));
          if (!all.length) return null;
          // 必须挑「同时含状态词」的那一层容器：作品行外层带审状态，内层只有标题+ID
          const withStatus = all.filter((row) => STATUS.test(row.text));
          const pool = withStatus.length ? withStatus : all;
          pool.sort((left, right) => left.text.length - right.text.length);
          const chosen = pool[0];
          const status = (chosen.text.match(STATUS) || [])[1] || "";
          const result = {id: want, status, text: chosen.text.slice(0, 200), hasStatus: Boolean(status)};
          if (probe) {
            const actions = [];
            let root = chosen.node;
            for (let depth = 0; depth < 6 && root; depth += 1) {
              for (const el of root.querySelectorAll("button, [role='button'], a, [aria-label], [title]")) {
                const label = [textOf(el), el.getAttribute("aria-label") || "",
                  el.getAttribute("title") || "", String(el.className || "").slice(0, 80)]
                  .filter(Boolean).join(" | ");
                if (!label) continue;
                const rect = el.getBoundingClientRect();
                actions.push({text: label.slice(0, 160), x: Math.round(rect.left + rect.width / 2),
                  y: Math.round(rect.top + rect.height / 2), w: Math.round(rect.width),
                  h: Math.round(rect.height), tag: String(el.tagName || "").toLowerCase(),
                  visible: rect.width > 4 && rect.height > 4});
              }
              root = root.parentElement;
            }
            const seen = new Set();
            result.controls = actions.filter((row) => {
              const key = `${row.text}|${row.x}|${row.y}`;
              if (seen.has(key)) return false;
              seen.add(key);
              return true;
            }).slice(0, 40);
            result.deleteCandidates = [...document.querySelectorAll("button, [role='button'], a, div, span")]
              .filter((el) => /删除|更多|管理|操作/.test(
                [textOf(el), el.getAttribute("aria-label") || "", el.getAttribute("title") || ""].join(" ")))
              .map((el) => ({text: textOf(el).slice(0, 80),
                aria: String(el.getAttribute("aria-label") || "").slice(0, 80),
                title: String(el.getAttribute("title") || "").slice(0, 80),
                cls: String(el.className || "").slice(0, 80)}))
              .slice(0, 30);
            result.leafActions = [...chosen.node.querySelectorAll("*")]
              .filter((el) => el.children.length === 0
                && /^(更多|删除|取消优化|编辑|数据|评论|推广|申诉)$/.test(textOf(el)))
              .map((el) => {
                const rect = el.getBoundingClientRect();
                return {text: textOf(el), tag: String(el.tagName || "").toLowerCase(),
                  cls: String(el.className || "").slice(0, 100),
                  x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
                  w: Math.round(rect.width), h: Math.round(rect.height)};
              });
          }
          return result;
        },
      }).then((out) => out?.[0]?.result || null).catch(() => null);
      for (const workId of ids) {
        const typed = await typeSearch(workId);
        if (!typed) {
          record("搜索框", false, "没找到「请输入作品ID或关键字」输入框");
          break;
        }
        await new Promise((resolve) => setTimeout(resolve, 400));
        await clickSearch();
        await new Promise((resolve) => setTimeout(resolve, 2600));
        const row = await readRow(workId);
        if (row) {
          rowsAll.push(row);
          record(`作品 ${workId}`, Boolean(row.status),
            `${row.status || "未读到状态"}｜${row.text.slice(0, 90)}`);
          if (payload.probe_menu) {
            // 调试：只打开「更多」菜单，不点删除。确认删除入口的 DOM/文案。
            const spot = await chrome.scripting.executeScript({
              target: {tabId}, args: [workId],
              func: (want) => {
                const textOf = (node) => (node && node.innerText ? node.innerText : "")
                  .replace(/\s+/g, " ").trim();
                const cards = [...document.querySelectorAll("div")].filter((node) => {
                  const text = textOf(node);
                  return text.includes(want) && text.length < 1000;
                }).sort((left, right) => textOf(left).length - textOf(right).length);
                for (const card of cards) {
                  const more = [...card.querySelectorAll("div")].find((node) =>
                    textOf(node) === "更多" && /PublishingAction_action/.test(String(node.className || "")));
                  if (!more) continue;
                  more.scrollIntoView({block: "center"});
                  const rect = more.getBoundingClientRect();
                  return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
                }
                return null;
              },
            }).then((out) => out?.[0]?.result || null).catch(() => null);
            if (spot) {
              await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
                {type: "mouseMoved", x: spot.x, y: spot.y});
              await new Promise((resolve) => setTimeout(resolve, 350));
              await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
                {type: "mousePressed", x: spot.x, y: spot.y, button: "left", clickCount: 1});
              await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
                {type: "mouseReleased", x: spot.x, y: spot.y, button: "left", clickCount: 1});
              await new Promise((resolve) => setTimeout(resolve, 1200));
              const menu = await chrome.scripting.executeScript({
                target: {tabId},
                func: () => {
                  const textOf = (node) => (node && node.innerText ? node.innerText : "")
                    .replace(/\s+/g, " ").trim();
                  const visible = (node) => {
                    const rect = node.getBoundingClientRect();
                    return rect.width > 2 && rect.height > 2 && getComputedStyle(node).display !== "none";
                  };
                  const labels = [...document.querySelectorAll("body *")].filter((node) =>
                    visible(node) && (node.children.length === 0 || /menuitem/.test(String(node.getAttribute("role") || ""))))
                    .map((node) => ({text: textOf(node).slice(0, 60),
                      cls: String(node.className || "").slice(0, 80),
                      role: String(node.getAttribute("role") || "")}))
                    .filter((item) => item.text && /删除|下架|申诉|隐藏|举报|取消优化|移除/.test(item.text));
                  return [...new Map(labels.map((item) => [item.text + item.cls, item])).values()].slice(0, 30);
                },
              }).then((out) => out?.[0]?.result || []).catch(() => []);
              record("更多菜单", menu.length > 0, JSON.stringify(menu).slice(0, 700));
            } else {
              record("更多菜单", false, "没找到作品行里的「更多」");
            }
          }
        } else {
          record(`作品 ${workId}`, false, "按 ID 搜索后没读到这一行");
        }
      }
      record("按 ID 回采", rowsAll.length > 0, `共 ${rowsAll.length}/${ids.length} 条`);
      await report(config, item.rpa_id, {
        state: rowsAll.length ? "ok" : "needs_review",
        message: rowsAll.length ? `按作品 ID 回采到 ${rowsAll.length} 条状态`
          : "按 ID 搜索没读到作品（可能需要登录或页面结构变了）",
        facts: {url, steps, works: rowsAll.slice(0, 200)},
      });
      return;
    }

    for (let page = 0; page < pages; page += 1) {
      const snap = await scrape();
      const fresh = (snap.works || []).filter((row) => !rowsAll.some((item) => item.id === row.id));
      rowsAll.push(...fresh);
      record(`第 ${page + 1} 屏`, fresh.length > 0, `读到 ${fresh.length} 条作品`);
      if (page + 1 >= pages) break;
      // 往下滚：作品列表可能在内部容器里滚，窗口滚不一定有效
      await chrome.scripting.executeScript({
        target: {tabId},
        func: () => {
          const scrollers = [document.scrollingElement, ...document.querySelectorAll("div, main, section")]
            .filter((node) => node && node.scrollHeight > node.clientHeight + 200)
            .sort((left, right) => right.scrollHeight - left.scrollHeight);
          for (const node of scrollers.slice(0, 3)) {
            node.scrollTop = node.scrollTop + Math.round(node.clientHeight * 0.85);
          }
          window.scrollBy(0, Math.round(window.innerHeight * 0.85));
          return true;
        },
      }).catch(() => []);
      await new Promise((resolve) => setTimeout(resolve, 2500));
      const next = await chrome.scripting.executeScript({
        target: {tabId},
        func: () => {
          const node = [...document.querySelectorAll("button, a, li, span")]
            .filter((item) => {
              const rect = item.getBoundingClientRect();
              return rect.width > 10 && rect.height > 10;
            })
            .find((item) => /^(下一页|下页|›|>)$/.test((item.innerText || "").trim()));
          if (!node) return false;
          node.click();
          return true;
        },
      }).then((out) => Boolean(out?.[0]?.result)).catch(() => false);
      if (next) record(`第 ${page + 1} 屏-翻页`, true, "点了「下一页」");
      await new Promise((resolve) => setTimeout(resolve, 3000));
    }
    record("作品总数", rowsAll.length > 0,
      rowsAll.slice(0, 6).map((row) => `${row.id}:${row.status || "?"}`).join(" / "));
    await report(config, item.rpa_id, {
      state: rowsAll.length ? "ok" : "needs_review",
      message: rowsAll.length ? `读到 ${rowsAll.length} 条光合作品状态`
        : "作品列表没读到（可能需要登录或页面结构变了）",
      facts: {url, steps, works: rowsAll.slice(0, 200)},
    });
  } catch (error) {
    try {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "work_status_error",
        message: `回采作品状态出错：${String(error.message || error).slice(0, 180)}`,
        facts: {steps},
      });
    } catch (inner) { /* 忽略 */ }
  } finally {
    if (attached) {
      try { await chrome.debugger.detach({tabId}); } catch (error) { /* 已断开 */ }
    }
  }
}


async function runGuangheWorkDelete(item, config, payload) {
  /** 2026-12-31：批量删除光合「公域审核不通过」的作品。
   *
   * 只删：按作品 ID 搜到、页面状态明确是不通过/违规、且点了「更多 → 删除」成功的。
   * 审核中/通过/找不到的都不动；删除前验证状态，删除后再按 ID 搜一次确认。
   */
  const url = String(payload.url || "https://creator.guanghe.taobao.com/page/workspace/tb");
  const ids = [...new Set((Array.isArray(payload.ids) ? payload.ids : [])
    .map((row) => String(row || "").trim()).filter((row) => /^\d{10,24}$/.test(row)))].slice(0, 100);
  const steps = [];
  const record = (name, ok, detail) => {
    steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 500)});
  };
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  let tabId = 0;
  let attached = false;
  const results = [];
  const onDialog = (source, method) => {
    if (source.tabId === tabId && method === "Page.javascriptDialogOpening") {
      chrome.debugger.sendCommand({tabId}, "Page.handleJavaScriptDialog", {accept: true}).catch(() => {});
    }
  };
  try {
    if (!ids.length) {
      await report(config, item.rpa_id, {state: "failed", error_type: "no_work_id",
        message: "没有可删除的作品 ID"});
      return;
    }
    const tab = await ensureTab(url);
    tabId = tab.id;
    await waitForTab(tabId, 45000).catch(() => {});
    await wait(3000);
    try {
      await chrome.debugger.attach({tabId}, "1.3");
      attached = true;
      chrome.debugger.onEvent.addListener(onDialog);
      await chrome.debugger.sendCommand({tabId}, "Page.enable").catch(() => {});
      await chrome.windows.update(tab.windowId, {focused: true}).catch(() => {});
      await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
    } catch (error) {
      record("调试通道", false, String(error.message || error).slice(0, 120));
    }
    const cleared = await clearGuangheWorkFilters(tabId);
    if (cleared) {
      record("清除作品筛选", true, `已点「${cleared}」，避免旧作品被日期/状态筛选挡住`);
      await wait(1000);
    }
    const clickAt = async (point) => {
      await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
        {type: "mouseMoved", x: point.x, y: point.y});
      await wait(180);
      await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
        {type: "mousePressed", x: point.x, y: point.y, button: "left", clickCount: 1});
      await wait(70);
      await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
        {type: "mouseReleased", x: point.x, y: point.y, button: "left", clickCount: 1});
    };
    const typeSearch = async (value) => chrome.scripting.executeScript({
      target: {tabId}, args: [value],
      func: (want) => {
        const input = [...document.querySelectorAll("input")]
          .find((node) => /作品ID|关键字|请输入/.test(node.getAttribute("placeholder") || ""));
        if (!input) return false;
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
        input.focus();
        if (setter) setter.call(input, want); else input.value = want;
        input.dispatchEvent(new Event("input", {bubbles: true}));
        input.dispatchEvent(new Event("change", {bubbles: true}));
        return true;
      },
    }).then((out) => Boolean(out?.[0]?.result)).catch(() => false);
    const clickSearch = async () => chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const node = [...document.querySelectorAll("button, [role='button'], span, a")]
          .filter((item) => {
            const rect = item.getBoundingClientRect();
            return rect.width > 10 && rect.height > 10;
          })
          .find((item) => /^搜索$/.test((item.innerText || "").trim()));
        if (!node) return false;
        node.click();
        return true;
      },
    }).then((out) => Boolean(out?.[0]?.result)).catch(() => false);
    const readCard = async (workId) => chrome.scripting.executeScript({
      target: {tabId}, args: [workId],
      func: (want) => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "")
          .replace(/\s+/g, " ").trim();
        const visible = (node) => {
          const rect = node.getBoundingClientRect();
          return rect.width > 2 && rect.height > 2 && getComputedStyle(node).display !== "none";
        };
        const STATUS = /(公域审核不通过|审核不通过|未通过|作品违规|公域审核通过|审核通过|公域审核中|审核中|已删除|已下架|发布成功|已发布)/;
        const cards = [...document.querySelectorAll("div")].filter((node) => {
          const text = textOf(node);
          return text.includes(want) && /ID[:：]\s*\d{10,24}/.test(text) && text.length < 1500
            && [...node.querySelectorAll("div")].some((el) => textOf(el) === "更多"
              && /PublishingAction_action/.test(String(el.className || "")));
        }).sort((left, right) => textOf(left).length - textOf(right).length);
        const card = cards[0];
        if (!card) return null;
        const text = textOf(card);
        const status = (text.match(STATUS) || [])[1] || "";
        const more = [...card.querySelectorAll("div")].find((el) => textOf(el) === "更多"
          && /PublishingAction_action/.test(String(el.className || "")) && visible(el));
        let point = null;
        if (more) {
          more.scrollIntoView({block: "center"});
          const rect = more.getBoundingClientRect();
          point = {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
        }
        return {status, text: text.slice(0, 240), point};
      },
    }).then((out) => out?.[0]?.result || null).catch(() => null);
    const menuDelete = async () => chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "")
          .replace(/\s+/g, " ").trim();
        const visible = (node) => {
          const rect = node.getBoundingClientRect();
          return rect.width > 2 && rect.height > 2 && getComputedStyle(node).display !== "none";
        };
        const candidates = [...document.querySelectorAll("div, li, span, button")]
          .filter((el) => textOf(el) === "删除" && visible(el)
            && /PublishingAction_action/.test(String(el.className || "")))
          .map((el) => {
            const rect = el.getBoundingClientRect();
            return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
          });
        return candidates.length ? candidates[candidates.length - 1] : null;
      },
    }).then((out) => out?.[0]?.result || null).catch(() => null);
    const confirmDelete = async () => chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "")
          .replace(/\s+/g, " ").trim();
        const visible = (node) => {
          const rect = node.getBoundingClientRect();
          return rect.width > 2 && rect.height > 2 && getComputedStyle(node).display !== "none";
        };
        const scopes = [...document.querySelectorAll(
          ".next-dialog, .next-dialog-wrapper, .next-message-box, [role='dialog'], .ant-modal")]
          .filter(visible);
        const fallback = scopes.length ? [] : [document.body];
        for (const scope of [...scopes, ...fallback].reverse()) {
          const buttons = [...scope.querySelectorAll("button, [role='button'], .next-btn, a")]
            .filter(visible);
          const nodes = [...buttons, ...scope.querySelectorAll("div, span")].filter(visible);
          for (const label of ["确认删除", "确定删除", "删除作品", "删除", "确定", "确认"]) {
            const node = buttons.find((el) => textOf(el) === label)
              || nodes.find((el) => textOf(el) === label);
            if (!node) continue;
            const rect = node.getBoundingClientRect();
            return {x: Math.round(rect.left + rect.width / 2),
              y: Math.round(rect.top + rect.height / 2), text: label};
          }
        }
        return null;
      },
    }).then((out) => out?.[0]?.result || null).catch(() => null);

    for (const workId of ids) {
      const typed = await typeSearch(workId);
      if (!typed) {
        record("搜索框", false, "没找到作品 ID 搜索框");
        results.push({id: workId, ok: false, message: "没找到搜索框"});
        continue;
      }
      // 输入框是受控组件，输入后要等 React 状态和防抖刷新再点搜索；
      // 之前直接点，前 25 条全部搜不到，后面的才偶尔成功。
      await wait(450);
      await clickSearch();
      await wait(2600);
      const before = await readCard(workId);
      if (!before) {
        results.push({id: workId, ok: false, missing: true, message: "搜索后没找到作品"});
        record(`作品 ${workId}`, false, "搜索后没找到作品");
        continue;
      }
      if (!/审核不通过|未通过|违规|驳回/.test(before.status)) {
        results.push({id: workId, ok: false, skipped: true,
          message: `当前状态为「${before.status || "未知"}」，不是审核不通过，跳过`});
        record(`作品 ${workId}`, false, `状态「${before.status || "未知"}」不是审核不通过，跳过`);
        continue;
      }
      if (!before.point) {
        results.push({id: workId, ok: false, message: "没找到「更多」菜单"});
        record(`作品 ${workId}`, false, "没找到「更多」菜单");
        continue;
      }
      await clickAt(before.point);
      await wait(800);
      const remove = await menuDelete();
      if (!remove) {
        results.push({id: workId, ok: false, message: "「更多」菜单里没找到删除"});
        record(`作品 ${workId}`, false, "「更多」菜单里没找到删除");
        continue;
      }
      await clickAt(remove);
      await wait(900);
      const confirm = await confirmDelete();
      if (confirm) {
        await clickAt(confirm);
        record("确认删除", true, `点击「${confirm.text}」`);
        await wait(1800);
      } else {
        record("确认删除", true, "未弹确认框，按已点击删除继续核验");
        await wait(1200);
      }
      await typeSearch(workId);
      await wait(450);
      await clickSearch();
      await wait(2400);
      const after = await readCard(workId);
      const gone = !after || /已删除|已下架/.test(after.status);
      results.push({id: workId, ok: gone, message: gone ? "已删除" : `仍可搜到（${after?.status || "未知"}）`});
      record(`作品 ${workId}`, gone, gone ? "已删除" : `仍可搜到（${after?.status || "未知"}）`);
    }
    const deleted = results.filter((row) => row.ok).length;
    const missing = results.filter((row) => row.missing).length;
    const skipped = results.filter((row) => row.skipped).length;
    const failed = results.length - deleted - skipped - missing;
    await report(config, item.rpa_id, {
      state: "ok", message: `删除审核不通过：成功 ${deleted}｜平台已无 ${missing}｜跳过 ${skipped}｜失败 ${failed}`,
      facts: {url, results, steps},
    });
  } catch (error) {
    try {
      await report(config, item.rpa_id, {state: "failed", error_type: "work_delete_error",
        message: `删除审核不通过作品出错：${String(error.message || error).slice(0, 180)}`,
        facts: {results, steps}});
    } catch (inner) { /* 忽略 */ }
  } finally {
    if (attached) {
      try { chrome.debugger.onEvent.removeListener(onDialog); } catch (error) { /* 已断开 */ }
      try { await chrome.debugger.detach({tabId}); } catch (error) { /* 已断开 */ }
    }
  }
}


async function runEditorReset(item, config, payload) {
  /** 清场：把残留在光合/素材编辑器上的「离开此网站？」弹窗放掉、拆掉 beforeunload，再关标签页。
   *
   *  批量发布卡住时基本都是：上一篇编辑器还开着且有未保存内容 → 下一篇要导航/复用标签页 →
   *  beforeunload 弹窗把导航卡死（debugger 已 detach，没人放行）。 */
  const steps = [];
  const record = (name, ok, detail) => {
    steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 400)});
  };
  try {
    const tabs = await chrome.tabs.query({});
    const targets = (tabs || []).filter((tab) => tab.id
      && /guanghe|huodong\.taobao\.com|gg_publish|publish-feeds|item\.taobao\.com/i
        .test(String(tab.url || "")));
    record("候选标签页", targets.length > 0,
      targets.map((tab) => `${tab.id}:${String(tab.url).slice(0, 60)}`).join(" | ") || "没有");
    const handled = [];
    for (const tab of targets) {
      const row = {tabId: tab.id, url: String(tab.url || "").slice(0, 70), dialog: false,
        stripped: false, closed: false};
      try {
        await chrome.debugger.attach({tabId: tab.id}, "1.3").catch(() => {});
        await chrome.debugger.sendCommand({tabId: tab.id}, "Page.enable").catch(() => {});
        // ① 先把挂着的原生对话框放掉（接受＝离开）
        const ok = await chrome.debugger.sendCommand({tabId: tab.id},
          "Page.handleJavaScriptDialog", {accept: true}).catch(() => null);
        row.dialog = Boolean(ok);
        // ② capture 阶段拦掉 beforeunload，让接下来的 remove 不再弹
        const out = await chrome.scripting.executeScript({
          target: {tabId: tab.id},
          func: () => {
            try {
              window.onbeforeunload = null;
              window.addEventListener("beforeunload", (event) => {
                event.stopImmediatePropagation();
                try { event.returnValue = undefined; } catch (error) { /* 忽略 */ }
              }, true);
              return true;
            } catch (error) {
              return false;
            }
          },
        }).catch(() => []);
        row.stripped = Boolean(out?.[0]?.result);
        await chrome.debugger.detach({tabId: tab.id}).catch(() => {});
      } catch (error) {
        row.error = String(error.message || error).slice(0, 80);
      }
      row.closed = await chrome.tabs.remove(tab.id).then(() => true).catch(() => false);
      handled.push(row);
    }
    record("清场结果", handled.every((row) => row.closed),
      handled.map((row) => `${row.tabId}：对话框${row.dialog ? "已放行" : "无"}`
        + `/${row.stripped ? "已拆 beforeunload" : "未拆"}`
        + `/${row.closed ? "已关" : "没关掉"}`).join(" | ") || "无需处理");
    await report(config, item.rpa_id, {
      state: "ok",
      message: handled.length ? `已清掉 ${handled.filter((row) => row.closed).length} 个编辑器标签页`
        : "没有残留的编辑器标签页",
      facts: {steps, handled},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "editor_reset_error",
      message: `清场失败：${String(error.message || error).slice(0, 180)}`, facts: {steps},
    });
  }
}


async function runCollectProduct(item, config, payload) {
  const productId = String(payload.product_id || "");
  if (!/^[0-9]{6,20}$/.test(productId)) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "collect_bad_id",
      message: `商品 ID 不合法：${productId || "空"}`,
    });
    return;
  }
  const url = `https://item.taobao.com/item.htm?id=${productId}`;
  let openedTabId = 0;
  try {
    // ① 先走「后台 fetch，不开窗」；拿到主图就直接收工
    if (payload.prefer_fetch !== false) {
      const fetched = await collectProductViaFetch(config, productId,
        String(payload.shop_id || config.shopId || "")).catch((error) => ({
          ok: false, why: String(error.message || error).slice(0, 160)}));
      if (fetched.ok) {
        const viaLabel = fetched.via === "mtop" ? "h5api 接口" : "后台抓页面";
        await report(config, item.rpa_id, {
          state: "ok",
          message: `采集完成（${viaLabel}，未开标签页）：主图 ${fetched.mains} 张｜`
            + `${String(fetched.title || "").slice(0, 40)}`,
          facts: {product_id: productId, via: fetched.via || "fetch", page_url: fetched.pageUrl,
            main_count: fetched.mains, detail_count: fetched.details, parsed: fetched.parsed,
            style_code: fetched.style_code || "",
            title: String(fetched.title || "").slice(0, 80)},
        });
        return;
      }
      console.warn("后台抓取没成功，回落到开标签页：", fetched.why);
    }
    await closeStaleEditorTabs();
    const tab = await chrome.tabs.create({url, active: true});
    openedTabId = tab.id;
    await waitForTab(tab.id, 45000).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 2600));
    let outcome = null;
    for (let attempt = 0; attempt < 3 && !outcome; attempt += 1) {
      const results = await chrome.scripting.executeScript({
        target: {tabId: tab.id}, world: "MAIN", func: collectProductPage,
      }).catch(() => []);
      const found = results.find((entry) => entry.frameId === 0)?.result;
      if (found?.state === "ready") {
        outcome = found;
        break;
      }
      // 详情图/主图是懒加载的，滚一遍再读
      await chrome.scripting.executeScript({
        target: {tabId: tab.id},
        func: () => {
          window.scrollTo(0, document.body.scrollHeight * 0.4);
          setTimeout(() => window.scrollTo(0, 0), 400);
          return true;
        },
      }).catch(() => {});
      await new Promise((resolve) => setTimeout(resolve, 2500));
    }
    if (!outcome) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "materials_missing",
        message: `商品页没读到素材（打开 ${url}，可能未登录或页面结构变了）`,
        facts: {product_id: productId, url},
      });
      return;
    }
    const body = {...outcome.result, shop_id: payload.shop_id || config.shopId, generator: "template"};
    const saved = await request(config, "/api/materials/browser", {method: "POST", body: JSON.stringify(body)});
    const mains = Number(saved.main_count || 0);
    const details = Number(saved.detail_count || 0);
    await report(config, item.rpa_id, {
      state: mains > 0 ? "ok" : "failed",
      error_type: mains > 0 ? "" : "materials_missing",
      message: mains > 0
        ? `采集完成（开商品页）：主图 ${mains} 张 / 详情图 ${details} 张｜${String(body.title || "").slice(0, 40)}`
        : `商品页可读但没有主图（详情图 ${details} 张）`,
      facts: {product_id: productId, via: "tab", main_count: mains, detail_count: details,
        title: String(body.title || "").slice(0, 80), url},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "collect_failed",
      message: `采集失败：${String(error.message || error).slice(0, 180)}`,
      facts: {product_id: productId, url},
    });
  } finally {
    // 采完就关掉商品页标签：不然每采一个商品就留一个标签，重排点几次就堆一排
    if (openedTabId) await chrome.tabs.remove(openedTabId).catch(() => {});
  }
}

async function runContentProbe(item, config, payload) {
  const url = payload.url || "https://creator.guanghe.taobao.com/";
  const target = {tabId: 0};
  let attached = false;
  const shots = {};
  try {
    const tab = await ensureTab(url);
    target.tabId = tab.id;
    await new Promise((resolve) => setTimeout(resolve, 2500));
    const opened = payload.enter_editor === false
      ? {tabId: tab.id, ready: false, state: {}, how: "未进编辑器", form: "image"}
      : await ensureContentEditor(tab.id, config, String(payload.form || "image"));
    const workTabId = opened.tabId || tab.id;
    target.tabId = workTabId;
    const dump = () => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 1
        && node.getBoundingClientRect().width > 0);
      const at = (node) => {
        const rect = node.getBoundingClientRect();
        return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
          w: Math.round(rect.width), h: Math.round(rect.height)};
      };
      const describe = (node) => ({
        tag: node.tagName.toLowerCase(),
        type: node.getAttribute("type") || "",
        placeholder: node.getAttribute("placeholder") || "",
        name: node.getAttribute("name") || "",
        className: String(node.className || "").slice(0, 80),
        maxLength: node.getAttribute("maxlength") || "",
        value: String(node.value || "").slice(0, 40),
        visible: visible(node),
        pos: visible(node) ? at(node) : null,
      });
      const inputs = [...document.querySelectorAll("input, textarea, [contenteditable='true']")].map(describe);
      const buttons = [...document.querySelectorAll("button, [role='button'], a, span")]
        .filter((node) => visible(node) && /^(上传图片|点击上传图片|立即发布|发布|存草稿|定时发布|添加商品|添加话题|# 内容标签|@ 好友|牌标签|内容标签|选择音乐|下一步|确定|取消)$/.test(textOf(node)))
        .map((node) => ({text: textOf(node).slice(0, 16), pos: at(node),
          cls: String(node.className || "").slice(0, 50)}));
      const keywords = ["上传图片", "上传视频", "图文描述", "推荐标题", "内容标签", "参与话题活动", "添加商品",
        "创作者声明", "含AI生成内容", "立即发布", "存草稿", "定时发布", "选择音乐", "内容声明"];
      const sections = keywords.map((keyword) => ({keyword, found: textOf(document.body).includes(keyword)}));
      const radios = [...document.querySelectorAll('input[type="radio"]')].map((node) => {
        const label = node.closest("label") || node.parentElement;
        return {value: node.getAttribute("value") || "", checked: node.checked,
          label: textOf(label).slice(0, 40)};
      });
      // 正文编辑器的真实落点：有的站点用 contenteditable，有的用富文本编辑器容器
      const editables = [...document.querySelectorAll("[contenteditable]")].map((node) => ({
        tag: node.tagName.toLowerCase(), attr: node.getAttribute("contenteditable"),
        cls: String(node.className || "").slice(0, 60), text: textOf(node).slice(0, 40),
        pos: visible(node) ? at(node) : null,
      }));
      const placeholderNode = [...document.querySelectorAll("div, span, p")]
        .find((node) => /^展开说说/.test(textOf(node)) && node.children.length <= 1) || null;
      const chainOf = (node) => {
        const out = [];
        let up = node;
        for (let step = 0; step < 4 && up; step += 1) {
          out.push({tag: up.tagName.toLowerCase(), cls: String(up.className || "").slice(0, 60),
            attr: up.getAttribute("contenteditable") || up.getAttribute("role") || "",
            outer: (up.outerHTML || "").replace(/\s+/g, " ").slice(0, 220)});
          up = up.parentElement;
        }
        return out;
      };
      return {url: location.href, title: document.title, inputs, buttons, radios, sections, editables,
        captionChain: placeholderNode ? chainOf(placeholderNode) : [],
        richTextOuter: (document.querySelector(".richText-container")?.outerHTML || "").replace(/\s+/g, " ").slice(0, 1500),
        productOuter: (document.querySelector('[class*="product"], [class*="Product"]')?.outerHTML || "").replace(/\s+/g, " ").slice(0, 400),
        toolbarTexts: [...document.querySelectorAll("div, span, button")]
          .filter((node) => visible(node) && /^(#|品牌标签|内容标签|好友|@好友|添加话题)$/.test(textOf(node)))
          .map((node) => ({text: textOf(node).slice(0, 12), pos: at(node),
            cls: String(node.className || "").slice(0, 50)})),
        captionOuter: placeholderNode && placeholderNode.parentElement
          ? (placeholderNode.parentElement.outerHTML || "").replace(/\s+/g, " ").slice(0, 600) : "",
        fileInputs: [...document.querySelectorAll('input[type="file"]')].map(describe),
        scrollTop: Math.round(window.scrollY),
        scrollHeight: Math.round(document.documentElement.scrollHeight),
        bodySample: textOf(document.body).slice(0, 900)};
    };
    await chrome.debugger.attach(target, "1.3");
    attached = true;
    await chrome.debugger.sendCommand(target, "Page.enable").catch(() => {});
    await chrome.windows.update((await chrome.tabs.get(workTabId)).windowId, {focused: true}).catch(() => {});
    await chrome.debugger.sendCommand(target, "Page.bringToFront").catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 1500));
    shots.top = await snapShot(config, target, "editor-top");
    // 编辑器很可能是跨域 iframe：先看每帧的控件，锁定真正承载表单的那一帧。
    const frameResults = await chrome.scripting.executeScript({
      target: {tabId: workTabId, allFrames: true},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
        const body = textOf(document.body || {});
        return {
          url: location.href,
          hasUpload: /上传图片|上传视频/.test(body),
          hasCaption: /展开说说|图文描述/.test(body),
          inputs: document.querySelectorAll("input, textarea, [contenteditable='true']").length,
          iframes: [...document.querySelectorAll("iframe")].map((node) => ({
            src: String(node.src || "").slice(0, 200), id: node.id, name: node.name,
          })),
          sample: body.slice(0, 120),
        };
      },
    }).catch(() => []);
    const frameList = (frameResults || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
    const editorFrame = frameList.find((row) => row.hasUpload || (row.hasCaption && row.inputs > 1)) || null;
    const dumpTarget = editorFrame?.frameId !== undefined
      ? {tabId: workTabId, frameIds: [editorFrame.frameId]}
      : {tabId: workTabId};
    const [topDump] = await chrome.scripting.executeScript({target: dumpTarget, func: dump});
    // 滚到底，把「添加商品 / 创作者声明 / 发布」这些下半部分也抓进来
    await chrome.scripting.executeScript({
      target: dumpTarget,
      func: () => {
        const scrollers = [document.scrollingElement, ...document.querySelectorAll("div, main, section")]
          .filter((node) => node && node.scrollHeight > node.clientHeight + 40);
        for (const node of scrollers.slice(0, 4)) node.scrollTop = node.scrollHeight;
        window.scrollTo(0, document.documentElement.scrollHeight);
        return true;
      },
    });
    await new Promise((resolve) => setTimeout(resolve, 1500));
    shots.bottom = await snapShot(config, target, "editor-bottom");
    const [bottomDump] = await chrome.scripting.executeScript({target: dumpTarget, func: dump});
    let clickAfter = null;
    if (payload.probe_click) {
      const [clicked] = await chrome.scripting.executeScript({
        target: dumpTarget,
        args: [String(payload.probe_click)],
        func: (label) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 1
            && node.getBoundingClientRect().width > 2);
          const node = [...document.querySelectorAll("div, span, button, a")]
            .filter(visible).find((item) => textOf(item) === label)
            || [...document.querySelectorAll("div, span, button, a")].filter(visible)
              .find((item) => textOf(item).includes(label) && textOf(item).length <= label.length + 4);
          if (!node) return false;
          node.scrollIntoView({block: "center"});
          const rect = node.getBoundingClientRect();
          const base = {bubbles: true, cancelable: true, clientX: rect.left + rect.width / 2,
            clientY: rect.top + rect.height / 2, view: window};
          for (const type of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
            node.dispatchEvent(new (type.startsWith("pointer") ? PointerEvent : MouseEvent)(type, base));
          }
          return true;
        },
      }).catch(() => [null]);
      await new Promise((resolve) => setTimeout(resolve, 2600));
      shots.click = await snapShot(config, target, `editor-click-${String(payload.probe_click).slice(0, 10)}`);
      const [after] = await chrome.scripting.executeScript({target: dumpTarget, func: dump}).catch(() => [null]);
      clickAfter = {clicked: Boolean(clicked?.result), state: after?.result || {}};
    }
    const facts = {...(topDump?.result || {})};
    facts.bottom = bottomDump?.result || {};
    facts.frames = frameList;
    facts.editor_frame = editorFrame?.url || frameList[0]?.url || "";
    facts.click_after = clickAfter;
    facts.editor_ready = Boolean(opened.ready);
    facts.editor_how = opened.how;
    facts.form = opened.form;
    facts.editor_state = opened.state || {};
    facts.shots = shots;
    const hits = (facts.sections || []).filter((row) => row.found).map((row) => row.keyword);
    const bottomHits = (facts.bottom?.sections || []).filter((row) => row.found).map((row) => row.keyword);
    await report(config, item.rpa_id, {
      state: "ok",
      message: `发布页取证：${opened.ready ? "已进编辑器" : "未进编辑器"}（${opened.how}）`
        + `｜${String(facts.url || url).slice(0, 110)}`
        + `｜上半命中 ${hits.slice(0, 6).join("、") || "无"}`
        + `｜下半命中 ${bottomHits.slice(0, 6).join("、") || "无"}`
        + `｜输入 ${(facts.inputs || []).length} 个｜截图 ${shots.top ? "有" : "无"}`,
      facts,
    });
    return {ok: true};
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "content_probe_failed",
      message: `发布页取证失败：${String(error.message || error).slice(0, 200)}`,
    });
    return {ok: false};
  } finally {
    if (attached) {
      try { await chrome.debugger.detach(target); } catch { /* 已断开 */ }
    }
  }
}

async function runDiscover(item, config, payload) {
  const url = payload.url || BATCH_URLS[item.action];
  try {
    const tab = await ensureTab(url);
    await new Promise((resolve) => setTimeout(resolve, 1800));
    const isTrend = item.action === "opportunity_discover";
    const type = isTrend ? "discoverTrends" : "discoverNewProducts";
    const args = isTrend
      ? {
        keywords: payload.keywords || "",
        sortBy: payload.sort_by || "需求热度",
        pages: Number(payload.pages || 2),
        readProducts: payload.read_products !== false,
        maxCards: Number(payload.max_cards || 12),
      }
      : {};
    const result = await send(tab.id, type, args, 8 * 60 * 1000);
    if (isTrend && result.state !== "failed") {
      const rows = result.facts?.items || [];
      if (!rows.length) throw new Error("未能从卡片确认商机 ID，请使用接口读取清单");
      if (args.readProducts) {
        for (const row of rows.slice(0, args.maxCards)) {
          Object.assign(row, await readOpportunityPanel(row, tab.id));
        }
      }
      result.facts.quota = await quotaOf() || (await runPageApi(tab.id, {mode: "quota"})).quota;
    }
    await report(config, item.rpa_id, {
      state: result.state === "failed" ? "failed" : "ok",
      error_type: result.error_type || "",
      message: result.message,
      facts: result.facts,
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "locate_failed",
      message: `读取清单失败：${String(error.message || error).slice(0, 200)}`,
    });
  }
}

function opportunityPanel(detail) {
  const rows = (detail.items || []).map((entry) => ({
    id: entry.itemId, title: entry.title, opportunity_id: entry.opportunityId,
    image_url: entry.image_url || "", disabled: Boolean(entry.disabled),
    reported: Boolean(entry.reported), status: entry.reportStatusName || "",
  }));
  const pending = rows.filter((row) => !row.reported && !row.disabled).length;
  return {
    panel_opportunity_id: detail.panelOpportunityId || detail.opportunityId || "",
    panel_items: rows, panel_total: rows.length, panel_count: pending,
    panel_issue: detail.error || (pending ? "" : rows.length ? "该商机的商品都已提报或不可提报" : "没有可核对的商品"),
  };
}

// 页面筛选和台账补读均按商机 ID 请求，禁止从默认勾选、其他标签页或近似标题推断商品。
async function readOpportunityPanel(row, tabId) {
  if (!row.key || !row.opportunity_id) return opportunityPanel({error: "缺少趋势名或商机 ID"});
  let detail = await itemsOf(row.opportunity_id, 100, row.key);
  if (detail.unavailable) {
    const id = tabId || (await ensureTab(PAGE_URLS.opportunity)).id;
    detail = await runPageApi(id, {mode: "items", opportunityId: row.opportunity_id, targetKey: row.key});
  }
  return opportunityPanel(detail);
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** 在页面主世界里跑商机接口（页面自带 mtop SDK 负责签名，不需要点 DOM）。 */
async function runPageApi(tabId, args) {
  const results = await chrome.scripting.executeScript({
    target: {tabId},
    world: "MAIN",
    args: [args],
    func: pageOpportunityApi,
  });
  const outcome = results.find((entry) => entry.frameId === 0)?.result;
  if (!outcome) throw new Error("页面接口执行没有返回结果");
  return outcome;
}

/** 通用接口探索：把服务端给的 {api,data} 矩阵在页面主世界里逐个调一遍，把平台原始返回带回去。 */
async function runApiExplore(item, config, payload) {
  const url = payload.url || PAGE_URLS.opportunity;
  try {
    const tab = await ensureTab(url);
    await new Promise((resolve) => setTimeout(resolve, 2500));
    const outcome = await runPageApi(tab.id, {
      mode: "explore",
      calls: payload.calls || [],
      timeout: Number(payload.timeout || 12000),
    });
    const results = outcome.results || [];
    const hits = results.filter((row) => row.ok && row.keys.length);
    await report(config, item.rpa_id, {
      state: outcome.error ? "failed" : "ok",
      error_type: outcome.error ? "api_" + outcome.error : "",
      message: outcome.error
        ? `接口探索失败：${outcome.error}`
        : `接口探索完成：试了 ${results.length} 个调用，${hits.length} 个有数据。`
          + hits.map((row) => `${row.label}=${row.ret.slice(0, 40)}`).join(" / "),
      facts: {results},
    });
    return {ok: true};
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "explore_failed",
      message: `接口探索异常：${String(error.message || error).slice(0, 200)}`,
    });
    return {ok: false};
  }
}

/** 回查平台审核状态：后台直连优先，失败回退页面。 */
async function runApiStatus(item, config, payload) {
  try {
    const ids = (payload.opportunity_ids || []).slice(0, 30);
    if (!ids.length) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "bad_payload", message: "没有需要回查的商机 ID"});
      return;
    }
    let rows = [];
    let quota = {};
    let source = "bg";
    try {
      for (const opportunityId of ids) {
        const detail = await itemsOf(opportunityId, 50);
        if (detail.error) throw new Error(detail.error);
        const counts = {};
        const reasons = [];
        for (const item of detail.items || []) {
          const name = item.reportStatusName || "未知";
          counts[name] = (counts[name] || 0) + 1;
          // 「未通过」的原因能捞到就带上（台账里会写进 detail.reject_reasons，用来调匹配词表）
          if (item.reason && reasons.length < 20) {
            reasons.push({itemId: item.itemId, status: name,
              reason: String(item.reason).slice(0, 120)});
          }
        }
        rows.push({opportunityId, counts, reasons});
      }
      quota = await quotaOf();
    } catch (error) {
      rows = [];
    }
    if (!rows.length) {
      const url = payload.url || PAGE_URLS.opportunity;
      const tab = await ensureTab(url);
      await new Promise((resolve) => setTimeout(resolve, 1600));
      source = "page";
      const outcome = await runPageApi(tab.id, {mode: "status", opportunityIds: ids});
      rows = outcome.rows || [];
      quota = outcome.quota;
    }
    const summary = rows.map((row) => {
      const text = Object.entries(row.counts || {}).map(([name, count]) => `${name}${count}`).join("/");
      return `${row.opportunityId}:${text || "无数据"}`;
    }).join(" · ");
    await report(config, item.rpa_id, {
      state: "ok",
      message: `审核状态回查完成（${source === "bg" ? "后台直连" : "页面注入"}）：${rows.length} 个商机；`
        + (quota ? `平台额度 已用 ${quota.used}/${quota.limit}，剩余 ${quota.remaining} 件。` : "未读取到平台额度。")
        + summary.slice(0, 260),
      facts: {rows, quota},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "status_failed",
      message: `审核状态回查失败：${String(error.message || error).slice(0, 200)}`,
    });
  }
}

/** 接口版读取清单：**优先在后台直接调接口**（不打开/不跳转任何页面），失败才回退页面注入。 */
async function runApiDiscover(item, config, payload) {
  const readProducts = payload.read_products !== false;
  const maxCards = Number(payload.max_cards || 60);
  const pages = Number(payload.pages || 3);
  try {
    // 1) 后台直连（无页面）
    let bgRows = [];
    let bgTried = [];
    let bgError = "";
    try {
      const listed = await listOpportunities({pageSize: 20, pages});
      bgTried = listed.tried || [];
      if (listed.rows.length) {
        for (const row of listed.rows.slice(0, maxCards)) {
          const detail = readProducts ? await itemsOf(row.opportunityId, 100, row.name) : {items: [], error: ""};
          bgRows.push({key: row.name, opportunityId: row.opportunityId, labels: row.labels,
            panelOpportunityId: detail.opportunityId || "", page: row.page,
            cover: row.cover || "", pics: row.pics || [], desc: row.desc || "",
            items: detail.items || [], error: detail.error || ""});
        }
      } else {
        bgError = (bgTried[bgTried.length - 1] || {}).error || "后台直连没有拿到商机列表";
      }
    } catch (error) {
      bgError = String(error && error.message || error).slice(0, 160);
    }

    let rows = bgRows;
    let source = "bg";
    let outcome = {api: bgRows.length ? "mtop.alibaba.spo.opportunity.list.query" : "", tried: bgTried};
    if (!rows.length) {
      // 2) 回退：页面内注入执行（会用到商机发现页）
      const url = payload.url || PAGE_URLS.opportunity;
      const tab = await ensureTab(url);
      await new Promise((resolve) => setTimeout(resolve, 2200));
      outcome = await runPageApi(tab.id, {mode: "discover", readProducts, maxCards, pages});
      source = "page";
      if (outcome.error) {
        await report(config, item.rpa_id, {
          state: "failed", error_type: "api_" + outcome.error,
          message: `接口版读取失败：后台直连（${bgError}）与页面注入（${outcome.error}）都没拿到数据`,
          facts: {log: outcome.log || [], tried: bgTried},
        });
        return;
      }
      rows = outcome.rows || [];
    }
    if (!rows.length) throw new Error("未读取到有明确 ID 和趋势名称的商机，请重新读取清单");
    const items = rows.map((row, index) => ({
      key: row.key,
      label: row.key,
      labels: row.labels || 0,
      index,
      page: row.page || 1,
      opportunity_id: row.opportunityId,
      // 商机图样（平台判「图片风格相同」的参照）+ 商机解读，落进台账 detail 里给图像匹配/人工用
      cover: row.cover || "",
      pics: row.pics || [],
      desc: row.desc || "",
      ...opportunityPanel({items: row.items, opportunityId: row.panelOpportunityId,
        error: readProducts ? row.error : "未请求商品明细"}),
    }));
    const total = items.reduce((sum, row) => sum + (row.panel_count || 0), 0);
    // 2026-12-30：这里的 total 是「未提报候选在 200 个趋势里出现的次数」，
    // 同一件商品常同时出现在几十上百个趋势下。之前直接写成「共 N 件商品」，
    // 会让人误以为扫到了 5 万件货。明确区分出现次数与按商品 ID 去重后的件数。
    const unreportedIds = new Set();
    for (const row of items) {
      for (const item of row.panel_items || []) {
        if (!item.reported && !item.disabled && item.id) unreportedIds.add(String(item.id));
      }
    }
    await report(config, item.rpa_id, {
      state: "ok",
      message: `接口读取完成（${source === "bg" ? "后台直连，未切换页面" : "页面注入"}）：`
        + `读到 ${items.length} 个商机；未提报候选出现 ${total} 次，`
        + `按商品 ID 去重后 ${unreportedIds.size} 件商品`
        + `（同一商品会同时命中多个趋势，出现次数不等于商品数）`
        + (outcome.moduleType ? `（moduleType=${outcome.moduleType}）` : "")
        + (bgRows.length ? "" : `；后台直连失败原因：${bgError}`),
      facts: {items, api: outcome.api, tried: outcome.tried, log: outcome.log, source,
        occurrences: total, unique_items: unreportedIds.size,
        quota: source === "bg" ? await quotaOf() : outcome.quota},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "api_failed",
      message: `接口版读取异常：${String(error.message || error).slice(0, 200)}`,
    });
  }
}

/** 接口版提报：**优先后台直连**（不打开页面），失败才回退页面注入。 */
async function runApiSubmit(item, config, payload) {
  const itemIds = payload.item_ids || [];
  try {
    if (!payload.opportunity_id || !itemIds.length) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "bad_payload",
        message: `接口提报缺少参数：opportunity_id=${payload.opportunity_id || "空"}，商品 ${itemIds.length} 个`,
      });
      return;
    }
    let outcome = null;
    let source = "bg";
    try {
      outcome = await reportItems(payload.opportunity_id, itemIds, payload.target_key, payload.product_titles, payload.daily_max);
    } catch (error) {
      outcome = {ok: false, error: String(error && error.message || error).slice(0, 120)};
    }
    if (outcome?.unavailable) {
      // 只允许在写入前因读取不可用而切换通道，拒绝错配、平台拒绝、超时或部分成功后重复提交。
      const url = payload.url || PAGE_URLS.opportunity;
      const tab = await ensureTab(url);
      await new Promise((resolve) => setTimeout(resolve, 1500));
      source = "page";
      outcome = await runPageApi(tab.id, {mode: "report",
        opportunityId: payload.opportunity_id, itemIds, targetKey: payload.target_key, productTitles: payload.product_titles,
        daily_max: payload.daily_max});
    }
    const verifiedItemIds = outcome.verifiedItemIds || [];
    const success = outcome.ok === true && outcome.verified === true && outcome.total === itemIds.length
      && verifiedItemIds.length === itemIds.length && itemIds.every((id, i) => id === verifiedItemIds[i]);
    const quota = outcome.quota || null;
    const reason = outcome.error || outcome.msgInfo || outcome.msgCode || "未收到经核验的完整回执";
    const message = success
      ? `接口提报成功：${outcome.total || itemIds.length} 个商品 → 商机 ${payload.target_key || payload.opportunity_id}`
        + (Number(outcome.batches) > 1 ? `（平台单次上限 50 件，已自动拆成 ${outcome.batches} 批）` : "")
        + `（${source === "bg" ? "后台直连" : "页面注入"}）`
        + (quota ? `；平台额度剩余 ${quota.remaining}/${quota.limit} 件` : "")
      : `接口提报失败：${reason}`
        + `（本次计划 ${itemIds.length} 件，未确认全部成功`
        + (quota ? `；平台额度剩余 ${quota.remaining}/${quota.limit} 件` : "") + `）`;
    const exhausted = outcome.msgCode === "OPPORTUNITY_REPORT_QUOTA_EXCEEDED";
    await report(config, item.rpa_id, {
      state: success ? "submitted" : exhausted && !verifiedItemIds.length ? "failed" : "needs_review",
      error_type: success ? "" : exhausted ? "quota_exceeded" : outcome.batches ? "receipt_unconfirmed" : "trend_binding_failed",
      message,
      facts: {response: outcome.results || outcome.result || null, itemIds, verifiedItemIds,
        targetKey: payload.target_key, verified: success,
        opportunityId: payload.opportunity_id, source, msgCode: outcome.msgCode || "", quota},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "needs_review", error_type: "receipt_unconfirmed",
      message: `接口提报异常：${String(error.message || error).slice(0, 200)}`,
    });
  }
}

/** 用 CDP 派发「真实」鼠标事件：脚本合成的 click 不带用户手势，window.open 会被弹窗拦截，
 *  而平台「提报」正是靠新窗口/新标签页打开商品明细的。CDP 输入事件带用户手势，不会被拦。 */
async function trustedClick(tabId, x, y) {
  const target = {tabId};
  await chrome.debugger.attach(target, "1.3");
  try {
    const base = {x, y, button: "left", clickCount: 1};
    await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mouseMoved", x, y});
    await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mousePressed", ...base});
    await sleep(70);
    await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {type: "mouseReleased", ...base});
    return true;
  } finally {
    try { await chrome.debugger.detach(target); } catch { /* 已断开 */ }
  }
}

async function runAnalyze(item, config, payload) {
  try {
    const targets = [];
    for (const row of payload.targets || []) {
      const panel = await readOpportunityPanel(row);
      targets.push({key: row.key, opportunity_id: row.opportunity_id,
        panel_opportunity_id: panel.panel_opportunity_id, items: panel.panel_items, issue: panel.panel_issue});
    }
    const count = targets.filter((row) => row.panel_opportunity_id).length;
    await report(config, item.rpa_id, {
      state: count ? "ok" : "failed",
      error_type: count ? "" : "trend_binding_failed",
      message: "已核对 " + count + "/" + targets.length + " 个商机，未核对的商品不回填",
      facts: {targets, batch_id: payload.batch_id, quota: await quotaOf()},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "locate_failed",
      message: `读取趋势商品失败：${String(error.message || error).slice(0, 200)}`,
    });
  }
}

async function runSubmission(item, config, payload) {
  const url = payload.url || BATCH_URLS[item.action] || PAGE_URLS.newproduct;
  try {
    const tab = await ensureTab(url);
    await new Promise((resolve) => setTimeout(resolve, 1800));
    let result;
    if (item.action === "newproduct_bulk_enroll") {
      result = await send(tab.id, "bulkEnroll", {
        itemIds: payload.item_ids || [],
        maxItems: (payload.item_ids || []).length || 50,
        confirmSubmit: Boolean(config.autoSubmit),
      });
    } else {
      result = await send(tab.id, "enrollNewProduct", {
        itemId: payload.item_id,
        confirmSubmit: Boolean(config.autoSubmit),
      });
    }
    await report(config, item.rpa_id, {
      state: result.state,
      error_type: result.error_type || "",
      message: result.message,
      receipt: result.receipt || "",
      facts: result.facts || null,
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "locate_failed",
      message: `提报执行失败：${String(error.message || error).slice(0, 200)}`,
    });
  }
}

async function pollLane(lane, force = false) {
  const state = LANES[lane];
  if (!state) return {busy: false, lane, error: "未知通道"};
  // 看门狗：上一次执行卡住（页面级对话框阻塞、导航打断消息）时不能让 running 一直挂着，
  // 否则这条通道既不再领任务、也不会触发自动重载，只能人工刷新扩展。
  if (state.running && state.since && Date.now() - state.since > 5 * 60 * 1000) {
    remember({kind: "error", message: `${lane} 通道上一轮执行超时，已强制解锁`});
    state.running = false;
    chrome.tabs.query({}).then((tabs) => {
      for (const tab of tabs) {
        if (!tab.id || !/guanghe|huodong/.test(String(tab.url || ""))) continue;
        chrome.debugger.attach({tabId: tab.id}, "1.3").then(() => {
          chrome.debugger.sendCommand({tabId: tab.id}, "Page.handleJavaScriptDialog", {accept: true})
            .catch(() => {})
            .finally(() => chrome.debugger.detach({tabId: tab.id}).catch(() => {}));
        }).catch(() => {});
      }
    }).catch(() => {});
  }
  if (state.running) return {busy: true, lane};
  if (!force && Date.now() - state.lastPoll < 5000) return {busy: false, lane, skipped: true};
  state.running = true;
  state.since = Date.now();
  state.lastPoll = Date.now();
  let claimed = null;
  try {
    const config = await settings();
    if (!config.autoRun && !force) return {busy: false, lane, disabled: true};
    const others = otherProducts(lane);
    const payload = await request(config,
      `/api/rpa/next?shop_id=${encodeURIComponent(config.shopId)}&client=extension&lane=${lane}&exact_images=1&trend_binding=1&trend_precise=1`
      + (others.length ? `&exclude_products=${encodeURIComponent(others.join(","))}` : ""));
    if (!payload.item) return {busy: false, lane, item: null};
    claimed = payload.item;
    IN_FLIGHT_PRODUCTS.set(lane, String(payload.item.payload?.product_id || ""));
    remember({kind: "claim",
      message: `[${lane}] 领取任务 ${payload.item.payload.product_id || payload.item.task_id}`});
    await runItem(payload.item);
    return {busy: false, lane, item: payload.item};
  } catch (error) {
    remember({kind: "error", message: `[${lane}] ${String(error.message)}`});
    // 领了就抛异常的任务不能留在 claimed：直接把异常回传成失败，后台才看得见
    if (claimed?.rpa_id) {
      await report(await settings(), claimed.rpa_id, {
        state: "failed", error_type: "extension_exception",
        message: `执行端异常：${String(error.message || error).slice(0, 300)}`,
        review_poll_attempt: claimed.payload?.review_poll_attempt,
      }).catch(() => {});
    }
    return {busy: false, lane, error: String(error.message)};
  } finally {
    state.running = false;
    state.since = 0;
    IN_FLIGHT_PRODUCTS.delete(lane);
  }
}

async function pollQueue(force = false) {
  // 所有通道同时领：谁有任务谁跑，互相不等待（同商品跨通道互斥由 exclude_products 保证）
  const lanes = Object.keys(LANES);
  const outcomes = await Promise.allSettled(
    lanes.map((lane) => pollLane(lane, force)));
  for (const outcome of outcomes) {
    if (outcome.status === "fulfilled" && outcome.value?.item) return outcome.value;
  }
  const first = outcomes.find((outcome) => outcome.status === "fulfilled");
  return first ? first.value : {busy: false};
}

async function collectActiveTab() {
  const config = await settings();
  const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
  if (!tab?.id) throw new Error("没有可读取的活动标签页。");
  const results = await chrome.scripting.executeScript({
    target: {tabId: tab.id},
    world: "MAIN",
    func: collectProductPage,
  });
  const outcome = results.find((entry) => entry.frameId === 0)?.result;
  if (!outcome || outcome.state !== "ready") {
    throw new Error(outcome?.error || "未能从当前页面读取商品素材。");
  }
  const payload = {...outcome.result, shop_id: config.shopId, generator: "template"};
  const saved = await request(config, "/api/materials/browser", {method: "POST", body: JSON.stringify(payload)});
  remember({kind: "collect",
    message: `已回传商品 ${payload.product_id}：主图 ${saved.main_count} 张 / 详情图 ${saved.detail_count} 张`});
  return {...saved, product_id: payload.product_id};
}

async function identifyShop() {
  const tabs = await chrome.tabs.query({url: "https://qn.taobao.com/*"});
  if (!tabs.length) throw new Error("请先在集团店浏览器打开千牛工作台页面。");
  const results = await chrome.scripting.executeScript({
    target: {tabId: tabs[0].id},
    world: "MAIN",
    func: () => {
      const config = globalThis.QN_WORKBENCH_CFG;
      const info = config?.shopInfo;
      if (!config?.user || !info) return null;
      const id = String(info.shopId ?? "");
      if (!/^[1-9][0-9]{5,19}$/.test(id)) return null;
      return {shopId: id, shopName: String(info.shopName || info.nick || "").slice(0, 100)};
    },
  });
  const identity = results.find((entry) => entry.frameId === 0)?.result;
  if (!identity) throw new Error("未能读到千牛工作台的店铺身份，请确认已登录。");
  return identity;
}

chrome.runtime.onInstalled.addListener(async () => {
  const config = await settings();
  await chrome.storage.local.set(config);
  chrome.alarms.create("heartbeat", {periodInMinutes: 0.5});
  remember({kind: "info", message: "执行端已安装，正在连接本机中台…"});
});

chrome.runtime.onStartup?.addListener(() => {
  chrome.alarms.create("heartbeat", {periodInMinutes: 0.5});
});

/** 版本号比较：a>b 返回 1，相等 0，小于 -1。用于「中台期望版本 vs 本地版本」判断是否自动重载。 */
function compareVersions(a, b) {
  return compareVersionsImpl(a, b);
}

async function drainQueue(round = 0) {
  const outcome = await pollQueue();
  // 队列里还有任务就接着领，别等下一次 30 秒心跳；最多连续 20 轮防止异常时死循环
  if (outcome && outcome.item && round < 20) {
    await new Promise((resolve) => setTimeout(resolve, 400));
    return drainQueue(round + 1);
  }
  return outcome;
}

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name !== "heartbeat" && alarm.name !== "drain") return;
  heartbeat().then((ok) => (ok ? drainQueue() : null));
});

/** Service Worker 每次启动都补齐闹钟并立刻清一次队列。
 *  扩展被自动重载后 onInstalled / onStartup 不一定触发，光靠闹钟会导致「心跳在跑但从不领任务」。 */
function armScheduler() {
  chrome.alarms.get("heartbeat").then((alarm) => {
    if (!alarm) chrome.alarms.create("heartbeat", {periodInMinutes: 0.5});
  }).catch(() => {});
  chrome.alarms.create("heartbeat", {periodInMinutes: 0.5});
  setTimeout(() => {
    heartbeat().then((ok) => (ok ? drainQueue() : null)).catch(() => {});
  }, 1200);
}

armScheduler();

async function fetchTemplate(url) {
  const response = await fetch(url, {credentials: "include"});
  if (!response.ok) throw new Error(`下载模板失败（HTTP ${response.status}）`);
  const buffer = new Uint8Array(await response.arrayBuffer());
  const disposition = response.headers.get("content-disposition") || "";
  const nameMatch = disposition.match(/filename\*?=(?:UTF-8'')?"?([^";]+)"?/i);
  const filename = nameMatch ? decodeURIComponent(nameMatch[1]) : url.split("/").pop().split("?")[0];
  let binary = "";
  const chunk = 0x8000;
  for (let index = 0; index < buffer.length; index += chunk) {
    binary += String.fromCharCode.apply(null, buffer.subarray(index, index + chunk));
  }
  const isText = /\.csv$/i.test(filename) || response.headers.get("content-type")?.includes("text");
  return {
    filename: filename || "template",
    size: buffer.length,
    text: isText ? new TextDecoder("utf-8").decode(buffer) : "",
    base64: btoa(binary),
  };
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (!message || typeof message.type !== "string") return false;
  const finish = (promise) => {
    promise
      .then((value) => respond({ok: true, ...value}))
      .catch((error) => respond({ok: false, error: String(error.message || error)}));
    return true;
  };
  switch (message.type) {
    case "dom:trusted-click": {
      // 内容脚本请求「真实鼠标点击」（内容脚本没有 debugger 权限，必须转到后台）
      const tabId = sender?.tab?.id;
      if (!tabId) return finish(Promise.reject(new Error("取不到标签页 id")));
      const x = Number(message.x || 0);
      const y = Number(message.y || 0);
      return finish(trustedClick(tabId, x, y).then((ok) => ({clicked: ok})));
    }
    case "dsh:read-file": {
      // 页面/iframe 里读不到本地文件（PNA、混合内容、无文件系统权限），统一由后台代取
      const url = String(message.url || "");
      return finish((async () => {
        const response = await fetch(url);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const buffer = new Uint8Array(await response.arrayBuffer());
        let binary = "";
        const chunk = 0x8000;
        for (let index = 0; index < buffer.length; index += chunk) {
          binary += String.fromCharCode.apply(null, buffer.subarray(index, index + chunk));
        }
        return {base64: btoa(binary), size: buffer.length};
      })().catch((error) => ({error: String(error.message || error).slice(0, 120)})));
    }
    case "fetch-template":
      return finish(fetchTemplate(message.payload?.url || "").then((data) => ({data})));
    case "state":
      return finish((async () => ({
        settings: await settings(),
        connection: (await chrome.storage.local.get("connection")).connection || null,
        log: (await chrome.storage.local.get("log")).log || log,
        running,
        lastHeartbeat,
      }))());
    case "save-settings":
      return finish(saveSettings(message.payload || {}));
    case "heartbeat":
      return finish(heartbeat().then((ok) => ({ok})));
    case "poll":
      return finish(pollQueue(true));
    case "collect":
      return finish(collectActiveTab());
    case "identify-shop":
      return finish(identifyShop());
    case "open-server":
      return finish(settings().then((config) => chrome.tabs.create({url: config.serverUrl})).then(() => ({})));
    default:
      return false;
  }
});

heartbeat();
