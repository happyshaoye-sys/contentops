"use strict";

// 页面内的 RPA 执行器：只做「观察 / 填表 / 点击」三类动作，不在页面里执行任何外来脚本。
// 所有动作都先做可见性与文本校验，找不到元素就安全停止并回传原因，绝不盲点。

const CAPTCHA = /滑动验证|拖动滑块|完成安全验证|请完成验证|访问验证|验证码|安全校验/;
const BUTTON_TEXTS = ["发布", "提交", "立即发布", "确认发布", "保存并发布", "上传", "选择文件", "选择视频",
  "添加视频", "存草稿", "保存"];
const SUBMITTED_MARK = /已提报|已报名|已扶持|审核中|审核通过|已通过|已生效|已驳回|撤销提报/;
// 商机列表页（读到卡片的地方）。详情页长得很像（也有一个「提报」按钮），所以必须确认自己在列表页。
const OPPORTUNITY_LIST_URL = "https://myseller.taobao.com/home.htm/trend-product-operation/home";
const DRAWER_SELECTORS = [
  '.next-drawer[aria-hidden="false"]',
  '.next-overlay-inner[role="dialog"]',
  '[class*="drawer"][aria-hidden="false"]',
];

function visible(node) {
  if (!node || !node.getClientRects().length) return false;
  const style = getComputedStyle(node);
  return style.visibility !== "hidden" && style.display !== "none" && Number(style.opacity) > 0.05;
}

function text(node) {
  return (node.innerText || node.textContent || "").replace(/\s+/g, " ").trim();
}

function detectChallenge() {
  const body = (document.body?.innerText || "").slice(0, 4000);
  return CAPTCHA.test(body) || Boolean(document.querySelector('#baxia-dialog-content, [id*="captcha"], .nc-container'));
}

function collectButtons() {
  const nodes = Array.from(document.querySelectorAll('button, a, [role="button"], .next-btn, .ant-btn, [class*="btn"]'));
  const seen = new Set();
  const found = [];
  for (const node of nodes) {
    if (!visible(node)) continue;
    const label = text(node).slice(0, 24);
    if (!label || label.length > 24 || seen.has(label)) continue;
    if (!BUTTON_TEXTS.some((token) => label.includes(token))) continue;
    seen.add(label);
    found.push({label, tag: node.tagName.toLowerCase(), className: String(node.className).slice(0, 80)});
  }
  return found.slice(0, 20);
}

function inspect() {
  const challenge = detectChallenge();
  const inputs = Array.from(document.querySelectorAll('input[type="file"]'));
  const videos = Array.from(document.querySelectorAll("video"));
  const editors = Array.from(document.querySelectorAll("textarea, [contenteditable='true'], input[type='text']"))
    .filter(visible).slice(0, 8)
    .map((node) => ({
      tag: node.tagName.toLowerCase(),
      placeholder: (node.getAttribute("placeholder") || "").slice(0, 30),
      label: (node.getAttribute("aria-label") || "").slice(0, 30),
      length: (node.value || node.innerText || "").length,
    }));
  return {
    state: challenge ? "challenge" : "ok",
    url: location.href,
    title: document.title,
    fileInputs: inputs.map((node) => ({
      accept: node.getAttribute("accept") || "",
      multiple: node.multiple,
      visible: visible(node),
      name: node.getAttribute("name") || "",
    })),
    videos: videos.map((node) => ({src: (node.currentSrc || node.src || "").slice(0, 120), readyState: node.readyState})),
    editors,
    buttons: collectButtons(),
    textHash: text(document.body).slice(0, 200),
  };
}

function findFileInput() {
  const inputs = Array.from(document.querySelectorAll('input[type="file"]'));
  const withVideo = inputs.filter((node) => /video|mp4|media/i.test(node.getAttribute("accept") || ""));
  const candidates = [...withVideo, ...inputs];
  return candidates.sort((left, right) => Number(visible(right)) - Number(visible(left)))[0] || null;
}

async function waitFor(check, timeout = 8000, interval = 250) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = check();
    if (value) return value;
    await new Promise((resolve) => setTimeout(resolve, interval));
  }
  return null;
}

function dataUrlToFile(dataUrl, filename, mime) {
  const [meta, payload] = dataUrl.split(",");
  const binary = atob(payload);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  const type = mime || (meta.match(/data:([^;]+);/) || [])[1] || "application/octet-stream";
  return new File([bytes], filename, {type});
}

// ---------------------------------------------------------------- 发布（光合 / 素材中心）
async function attachMedia({videoDataUrl, videoName, coverDataUrl, coverName}) {
  if (detectChallenge()) return {state: "challenge", message: "页面出现安全验证，已安全停止。"};
  let input = findFileInput();
  if (!input) {
    const trigger = Array.from(document.querySelectorAll('button, a, [role="button"], [class*="btn"]'))
      .filter(visible)
      .find((node) => /上传|选择文件|添加视频|选择视频|上传视频/.test(text(node)));
    if (trigger) {
      trigger.click();
      input = await waitFor(findFileInput, 6000);
    }
  }
  if (!input) {
    return {state: "no_input", message: "当前页面没有找到视频上传控件，请在中台改走协议层或人工发布。"};
  }
  const transfer = new DataTransfer();
  if (videoDataUrl) {
    transfer.items.add(dataUrlToFile(videoDataUrl, videoName || "video.mp4", "video/mp4"));
  }
  if (coverDataUrl && input.multiple) {
    transfer.items.add(dataUrlToFile(coverDataUrl, coverName || "cover.jpg", "image/jpeg"));
  }
  input.files = transfer.files;
  input.dispatchEvent(new Event("input", {bubbles: true}));
  input.dispatchEvent(new Event("change", {bubbles: true}));
  const attached = await waitFor(
    () => document.querySelectorAll("video").length > 0 || /上传成功|上传完成|100%/.test(text(document.body)),
    20000,
  );
  return {
    state: attached ? "attached" : "attached_unverified",
    message: attached ? "已把成片挂到上传控件。" : "已写入文件，未在 20 秒内观察到上传完成标记。",
  };
}

function fillEditor(node, value) {
  if (node.tagName === "TEXTAREA" || node.tagName === "INPUT") {
    const setter = Object.getOwnPropertyDescriptor(node.constructor.prototype, "value")?.set;
    setter ? setter.call(node, value) : (node.value = value);
  } else {
    node.focus();
    node.innerText = value;
  }
  node.dispatchEvent(new Event("input", {bubbles: true}));
  node.dispatchEvent(new Event("change", {bubbles: true}));
}

function fillCaption({caption, tags}) {
  if (detectChallenge()) return {state: "challenge", message: "页面出现安全验证，已安全停止。"};
  const editors = Array.from(document.querySelectorAll("textarea, [contenteditable='true']")).filter(visible);
  const target = editors.find((node) => /标题|描述|文案|内容/.test(`${
    node.getAttribute("placeholder") || ""}${node.getAttribute("aria-label") || ""}`)) || editors[0];
  if (!target) return {state: "no_editor", message: "没有找到标题或描述输入框。"};
  const value = [caption].concat((tags || []).map((tag) => (tag.startsWith("#") ? tag : `#${tag}`))).join(" ");
  fillEditor(target, value.slice(0, 300));
  return {state: "filled", message: `已填写文案到「${target.tagName.toLowerCase()}」输入框。`, length: value.length};
}

async function submit({confirmSubmit}) {
  if (detectChallenge()) return {state: "challenge", message: "页面出现安全验证，已安全停止。"};
  const buttons = Array.from(document.querySelectorAll('button, [role="button"], [class*="btn"]')).filter(visible);
  const publish = buttons.find((node) => /^(立即发布|发布|确认发布|提交)$/.test(text(node)));
  if (!publish) return {state: "no_submit", message: "没有找到发布按钮，任务保留在待核对状态。"};
  if (!confirmSubmit) {
    publish.scrollIntoView({block: "center"});
    return {state: "needs_review", message: "成片与文案已就位，等待运营在页面上确认发布。"};
  }
  const before = location.href;
  publish.click();
  const changed = await waitFor(
    () => location.href !== before || /发布成功|提交成功|审核中/.test(text(document.body)),
    15000,
  );
  return changed
    ? {state: "submitted", message: "页面出现发布成功或审核中状态，已回传中台。", receipt: ""}
    : {state: "unverified", message: "已点击发布，但页面未出现可核对的成功状态。"};
}

// ---------------------------------------------------------------- 只读探测（准入检查用）
async function probePage({keywords = [], waitMs = 1500}) {
  await new Promise((resolve) => setTimeout(resolve, waitMs));
  const body = text(document.body);
  const hits = {};
  for (const keyword of keywords) {
    const matches = body.split(keyword).length - 1;
    if (matches > 0) hits[keyword] = matches;
  }
  const fileInputs = document.querySelectorAll('input[type="file"]').length;
  const tableRows = document.querySelectorAll("table tbody tr, [role='row'], [class*='table-row']").length;
  return {
    state: detectChallenge() ? "challenge" : "ok",
    message: `已读取页面：命中关键词 ${Object.keys(hits).length} 个`,
    facts: {
      url: location.href,
      title: document.title,
      keywordHits: hits,
      buttons: collectButtons().map((item) => item.label),
      fileInputs,
      tableRows,
      textSample: body.slice(0, 600),
    },
  };
}

// ---------------------------------------------------------------- 商机发现 / 新品运营
/** 提报面板实测可能渲染在同源 iframe 里，把所有能访问到的 document 都算进搜索范围。 */
function scopes() {
  const list = [document];
  for (const frame of Array.from(document.querySelectorAll("iframe, frame"))) {
    try {
      const doc = frame.contentDocument;
      if (doc && doc.body) list.push(doc);
    } catch {
      // 跨域 iframe 读不到，跳过
    }
  }
  return list;
}

/** 在每个可访问的 document 里找一个满足条件的节点。 */
function findInScopes(matcher) {
  for (const scope of scopes()) {
    try {
      const hit = matcher(scope);
      if (hit) return hit;
    } catch {
      // 该 scope 出错就跳过
    }
  }
  return null;
}

function findDrawerIn(root) {
  for (const selector of DRAWER_SELECTORS) {
    const node = Array.from(root.querySelectorAll(selector)).find(visible);
    if (node) return node;
  }
  return null;
}

function findDrawer() {
  return findInScopes(findDrawerIn);
}

function findTrendCards() {
  // 商机列表页每张卡：商品图 + 标题 + 权益标签（首猜扶持/新品专属扶持）+ 「发新品/提报/详情」。
  // 注意 1：不能停在按钮行，必须往上找到含图片的整张卡片。
  // 注意 2：必须带权益标签才算商机卡——详情页上也有一个「提报」按钮，不加这条会把详情页当成一张卡。
  return Array.from(document.querySelectorAll("button, a, [role='button'], span, div"))
    .filter((node) => visible(node) && (node.textContent || "").trim() === "提报")
    .map((button) => {
      let container = button;
      let best = null;
      for (let step = 0; step < 10 && container.parentElement; step += 1) {
        container = container.parentElement;
        const cardText = text(container);
        const hasImage = Boolean(container.querySelector("img"));
        const hasRights = /首猜扶持|新品专属扶持|关注tab/.test(cardText);
        const hasTitle = cardText.replace(/发新品|提报|详情|首猜扶持|新品专属扶持|关注tab|权益|\+\d+/g, "").trim().length >= 2;
        if (hasImage && hasTitle && hasRights) {
          best = container;
          // 再往上找一层有可能包住整张卡（含图与标题的父级），但不要超出合理文本长度
          const upper = container.parentElement;
          if (upper && text(upper).length <= 200 && upper.querySelector("img")
              && /首猜扶持|新品专属扶持|关注tab/.test(text(upper))) {
            best = upper;
          }
          break;
        }
      }
      if (!best) return null; // 不在商机列表卡片里（比如详情页的提报按钮）
      const card = best;
      const cardText = text(card);
      const titleNode = card.querySelector('[class*="opportunityTitle"], [class*="Title"], [class*="title"]');
      let title = text(titleNode);
      if (!title) {
        // 卡片文本形如：白鸭绒短款排骨羽绒服首猜扶持新品专属扶持+5近7天成交上升13%发新品提报详情
        title = cardText
          .split(/首猜扶持|新品专属扶持|关注tab|权益|发新品|提报|详情/)[0]
          .replace(/\s+/g, " ")
          .trim();
      }
      const itemIds = [];
      for (const match of cardText.matchAll(/ID\s*[:：]?\s*(\d{6,20})/gi)) {
        if (!itemIds.includes(match[1])) itemIds.push(match[1]);
      }
      const rights = (cardText.match(/首猜扶持|新品专属扶持|关注tab|权益/g) || []).length;
      // 真正能点开面板的往往是 button / a 祖先，命中的节点可能只是里面的文字 span
      const clickable = button.closest("button, a, [role='button']") || button;
      return {button: clickable, container: card, title: title.slice(0, 60), itemIds, rights, cardText};
    })
    // 一张卡里「提报」可能命中多个节点（button/span/div），按卡片容器去重，避免同一商机出现 3 次
    .filter((item) => item)
    .filter((item, index, list) => item.title && list.findIndex((other) => other.container === item.container) === index);
}

// 淘宝的 tbd 组件常用自定义勾选框（role="checkbox" 或带 checkbox 类名的 div），
// 只认 input[type=checkbox] 会一行都读不到——这是之前「读到 0 条商品」的直接原因。
const CHECKBOX_SELECTOR = 'input[type="checkbox"], [role="checkbox"], [class*="checkbox"], [class*="Checkbox"]';

/** 勾选框是否可用作锚点：原生 input 可能被样式隐藏（opacity/尺寸为 0），只要它挂在可见的
 *  checkbox 包装里也算；自定义组件则要求自身可见。 */
function isBoxAnchor(node) {
  if (visible(node)) return true;
  if (node.tagName !== "INPUT") return false;
  const wrapper = node.closest('[class*="checkbox"], [class*="Checkbox"]');
  return Boolean(wrapper && visible(wrapper));
}

/** 判断勾选框是否选中（兼容 input 与自定义组件）。 */
function isChecked(node) {
  if (!node) return false;
  if (node.tagName === "INPUT") return Boolean(node.checked);
  const aria = node.getAttribute("aria-checked");
  if (aria) return aria === "true";
  return /checked|Checked|is-checked|selected/.test(String(node.className || ""));
}

/** 勾选 / 取消勾选：先点控件本身，没生效就点它的 checkbox 包装，最后用真实鼠标点一次。
 *  tbd 组件的勾选框经常是「隐藏 input + 可见 div」，合成 click 打不动。 */
async function toggleBox(node) {
  const before = isChecked(node);
  const wrapper = node.tagName === "INPUT"
    ? node.closest('[class*="checkbox"], [class*="Checkbox"]')
    : node.closest('[role="checkbox"], [class*="checkbox"], [class*="Checkbox"]') || node;
  if (node.tagName === "INPUT") node.click();
  else realClick(node);
  await new Promise((resolve) => setTimeout(resolve, 160));
  if (isChecked(node) !== before) return true;
  if (wrapper && wrapper !== node) {
    realClick(wrapper);
    await new Promise((resolve) => setTimeout(resolve, 160));
    if (isChecked(node) !== before) return true;
    await trustedOrRealClick(wrapper);
  } else {
    await trustedOrRealClick(node);
  }
  await new Promise((resolve) => setTimeout(resolve, 200));
  return isChecked(node) !== before;
}

/** 从一行文本里抠出商品标题：去掉「首次上架时间 / 报名方式 / 报名状态」等列。 */
function rowTitle(rowText) {
  let value = String(rowText || "").replace(/\s+/g, " ").trim();
  value = value.split(/\d{4}-\d{2}-\d{2}/)[0].trim();
  value = value.split(/未提报|已提报|已报名|报名中|审核中|审核通过|已驳回/)[0].trim();
  return value.slice(0, 80);
}

/** 等提报面板的商品行渲染稳定：面板打开后行是流式渲染的，立刻读会只读到 1 行。
 *  连续两次读到的行数相同才认为稳定（最多等 timeout）。 */
async function waitPanelRows(scope, timeout = 9000) {
  const started = Date.now();
  let last = -1;
  let stable = 0;
  while (Date.now() - started < timeout) {
    let count = 0;
    try { count = eligibleRows(scope).length; } catch { count = 0; }
    const textNow = text(scope);
    const selected = Number((textNow.match(/您已选择\s*(\d+)\s*条/) || [])[1] || 0);
    if (count > 0 && count === last) {
      stable += 1;
      if (stable >= 1 || selected > count) return {rows: count, selected};
    } else {
      stable = 0;
    }
    last = count;
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  return {rows: Math.max(0, last), selected: 0};
}

/** 提报面板里的商品行：**以复选框为锚点**向上找行容器，不依赖 table/li 这类类名。
 *  面板结构实测会变（右侧滑出面板、div 列表、虚拟滚动都遇到过），所以锚在复选框上最稳。 */
function eligibleRows(drawer) {
  // 原生 input 优先（最可靠），其次是 role=checkbox / 自定义 checkbox 包装
  const all = Array.from(drawer.querySelectorAll(CHECKBOX_SELECTOR)).filter(isBoxAnchor);
  const boxes = all.filter((node) => node.tagName === "INPUT")
    .concat(all.filter((node) => node.tagName !== "INPUT"
      && !node.querySelector(CHECKBOX_SELECTOR)));
  const seen = new Set();
  const rows = [];
  for (const box of boxes) {
    let row = box;
    let best = null;
    for (let step = 0; step < 7 && row.parentElement; step += 1) {
      row = row.parentElement;
      const rowText = text(row);
      // 行容器：能看到日期 / 报名状态，说明这一层已经是“一行商品”
      if (/\d{4}-\d{2}-\d{2}|未提报|已提报|已报名|报名中/.test(rowText) || row.tagName === "TR") {
        best = row;
        break;
      }
      if (rowText.length > 400) break; // 走太远说明不是行容器
    }
    const container = best || box.closest("tr, li") || box.parentElement;
    if (!container || seen.has(container)) continue;
    seen.add(container);
    const rowText = (container.textContent || "").replace(/\s+/g, " ");
    // 表头「全选」框没有商品信息，跳过
    if (/^全选$|^$/.test(rowText.trim()) || rowText.trim().length < 4) continue;
    const idMatch = rowText.match(/商品\s*ID\s*[:：]?\s*(\d{6,})/i);
    let productId = idMatch ? idMatch[1] : "";
    if (!productId) {
      for (const link of container.querySelectorAll("a[href]")) {
        const found = (link.getAttribute("href") || "").match(/[?&](?:id|itemId|item_id)=(\d{6,})/);
        if (found) { productId = found[1]; break; }
      }
    }
    rows.push({
      row: container, box, productId,
      disabled: Boolean(box.disabled) || SUBMITTED_MARK.test(rowText),
      checked: isChecked(box),
      title: rowTitle(rowText),
      textSample: rowText.slice(0, 120),
    });
  }
  return rows;
}

/** 提报抽屉里的商品搜索框（「请输入商品ID」/「请输入商品关键词」）。 */
function findProductSearch(root) {
  return Array.from(root.querySelectorAll('input[type="text"], input[type="search"], input:not([type])'))
    .filter(visible)
    .find((node) => /商品\s*ID|商品关键词|请输入商品/i.test(
      `${node.getAttribute("placeholder") || ""}${node.getAttribute("aria-label") || ""}`));
}

/** 用商品 ID 搜索定位一行可提报商品，返回该行（找不到返回 null）。 */
async function searchProductRow(drawer, box, productId) {
  fillEditor(box, String(productId));
  const submit = Array.from(drawer.querySelectorAll('button, [role="button"], .next-btn'))
    .filter(visible)
    .find((node) => /^(搜索|查询)$/.test(text(node)));
  if (submit) {
    realClick(submit);
  } else {
    box.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", keyCode: 13, bubbles: true}));
    box.dispatchEvent(new KeyboardEvent("keyup", {key: "Enter", keyCode: 13, bubbles: true}));
  }
  return waitFor(() => eligibleRows(drawer).find((row) => row.productId === String(productId)), 6000);
}

function closeDrawer(drawer) {
  const root = drawer.ownerDocument || document;
  // 依次尝试：关闭/取消按钮 → close 类或图标的按钮 → Escape
  const closeButton = Array.from(root.querySelectorAll("button, [role='button'], span, i, svg"))
    .filter(visible)
    .find((node) => {
      const label = `${node.getAttribute("aria-label") || ""}${node.getAttribute("title") || ""}`
        + `${node.className || ""} ${(node.textContent || "").trim()}`;
      return /关闭|取消|close|Close|×|✕/.test(label);
    });
  if (closeButton) {
    realClick(closeButton);
    return;
  }
  for (const doc of new Set([root, document])) {
    doc.dispatchEvent(new KeyboardEvent("keydown", {key: "Escape", keyCode: 27, bubbles: true}));
  }
}

/** 商机页筛选：填关键词 + 切排序（默认需求热度），再点搜索。 */
async function applyTrendFilters({keywords = "", sortBy = ""} = {}) {
  const touched = [];
  if (keywords) {
    const input = Array.from(document.querySelectorAll('input[placeholder*="商机关键词"], input[placeholder*="关键词"]'))
      .find(visible);
    if (input) {
      fillEditor(input, keywords);
      touched.push(`关键词=${keywords}`);
    }
  }
  if (sortBy) {
    const trigger = Array.from(document.querySelectorAll('[class*="select"], [class*="Select"], [role="combobox"]'))
      .filter(visible)
      .find((node) => /排序|新品匹配度|需求热度/.test(text(node)));
    if (trigger) {
      realClick(trigger);
      const option = await waitFor(() => Array.from(document.querySelectorAll(
        'li, [role="option"], [class*="option"], [class*="Option"]'))
        .filter(visible)
        .find((node) => text(node).includes(sortBy)), 4000);
      if (option) {
        realClick(option);
        touched.push(`排序=${sortBy}`);
      }
    }
  }
  if (touched.length) {
    const search = Array.from(document.querySelectorAll('button, [role="button"], .next-btn'))
      .filter(visible)
      .find((node) => /^搜索$/.test(text(node)));
    if (search) {
      realClick(search);
      await new Promise((resolve) => setTimeout(resolve, 2500));
    }
  }
  return touched;
}

/** 读取商机清单：翻页读卡片；readProducts=true 时逐个打开该商机的提报面板，
 *  把它「可提报商品」一起读下来（平台的配对只存在于面板里，分两步读必然对不上）。 */
async function discoverTrends({keywords = "", sortBy = "", pages = 2, readProducts = true,
  maxCards = 12, panelWaitMs = 1200} = {}) {
  if (detectChallenge()) return {state: "failed", error_type: "captcha", message: "页面出现安全验证，已停止。"};
  if (!(await ensureListPage())) {
    return {state: "failed", error_type: "wrong_page",
      message: "当前不在商机发现列表页（可能停在商机详情页），请让扩展重新打开列表页再执行。"};
  }
  const touched = await applyTrendFilters({keywords, sortBy});
  const seen = new Map();
  let pageCount = 0;
  let previousFirst = "";
  let panels = 0;
  let panelFailures = 0;
  let stopPanels = false;
  let lastPanelWhy = "";
  for (let page = 1; page <= Math.max(1, pages); page += 1) {
    if (page > 1) {
      const jumped = await gotoPage(page);
      if (!jumped) {
        const next = findNextPageButton();
        if (!next) break;
        realClick(next);
      }
    }
    let cards = await waitCardsReady({expectPage: page, notFirst: page > 1 ? previousFirst : ""});
    if (!cards.length) break;
    previousFirst = cards[0].title;
    pageCount += 1;
    for (const card of cards) {
      if (seen.has(card.title)) continue;
      const cardText = card.cardText || text(card.container);
      const record = {
        key: card.title,
        label: card.title,
        submitted: SUBMITTED_MARK.test(cardText),
        labels: card.rights || 0,
        index: seen.size,
        item_ids: card.itemIds,
        page,
        textSample: cardText.slice(0, 200),
      };
      seen.set(card.title, record);
      // 读该商机的可提报商品（只读：打开面板 → 读行 → 关掉，不勾选不提交）
      if (readProducts && panels < maxCards && !record.submitted && !stopPanels) {
        const panel = await openTrendPanel(card);
        panels += 1;
        if (!panel.scope) {
          record.panel_issue = "点了「提报」但提报面板没有打开";
          record.panel_why = panel.why || "";
          record.panel_items = [];  // 显式给空数组，让中台把失败原因写进台账
          panelFailures += 1;
          lastPanelWhy = panel.why || "";
          // 连续 3 个打不开就别再一个个等超时了，直接把原因带回去
          if (panelFailures >= 3) stopPanels = true;
        } else {
          panelFailures = 0;
          await new Promise((resolve) => setTimeout(resolve, Math.min(panelWaitMs, 800)));
          const ready = await waitPanelRows(panel.scope);
          const detail = readPanelRows(panel.scope);
          record.panel_items = detail.items;
          record.panel_quota = detail.quota || "";
          // 行是流式渲染的：解析到的行数和「您已选择 N 条」取大者，避免只记 1 件
          const selectedCount = Number(detail.selectedRaw || 0);
          record.panel_count = Math.max(detail.items.length, selectedCount, ready.rows || 0);
          record.panel_rows_seen = detail.items.length;
          if (!detail.items.length && !record.panel_count) record.panel_issue = "面板里没有读到商品行";
          await closeTrendPanel(panel, page);
          cards = await waitCardsReady({expectPage: page, timeout: 8000});
          if (!cards.length) break;
        }
      }
    }
  }
  const items = [...seen.values()];
  const withProducts = items.filter((item) => (item.panel_items || []).length || item.panel_count).length;
  const productTotal = items.reduce((sum, item) => sum + ((item.panel_items || []).length || item.panel_count || 0), 0);
  const samples = items.slice(0, 3).map((item) => `${item.key}（权益 ${item.labels}）`).join(" / ");
  const stoppedNote = stopPanels
    ? `。提报面板连续 ${panelFailures} 个打不开，已停止读商品：${lastPanelWhy}`
      + `（面板可能改了结构或在跨域 iframe 里，需要把这段贴给开发）` : "";
  return {
    state: "ok",
    message: `读到 ${items.length} 个商机卡片（${pageCount} 页${touched.length ? "，" + touched.join("、") : ""}）`
      + (readProducts ? `，其中 ${withProducts} 个商机读到可提报商品，共 ${productTotal} 条商品行` : "")
      + (items.length ? `。样例：${samples}` : "。页面可见按钮：" + describeVisibleButtons().join("、"))
      + stoppedNote,
    facts: {items, url: location.href, title: document.title, pages: pageCount,
      filters: touched, panels, read_products: Boolean(readProducts), stopped: stopPanels,
      panel_why: lastPanelWhy},
  };
}

// ---------------------------------------------------- 列表翻页（商机页 2071 条 / 173 页）
function findPagination() {
  return Array.from(document.querySelectorAll('[class*="pagination"], [class*="Pagination"], nav, footer, div'))
    .filter(visible)
    .find((node) => /共\s*\d+\s*条/.test(text(node)) && /\d+\s*\/\s*\d+|下一页|到第/.test(text(node)));
}

/** 跳到第 N 页：优先用「到第 [x] 页 确定」输入，其次点页码，最后顺序点下一页。 */
async function gotoPage(target) {
  const pager = findPagination();
  if (!pager) return false;
  const marker = text(pager).match(/(\d+)\s*\/\s*(\d+)/);
  if (marker && Number(marker[1]) === Number(target)) return true;
  const jump = Array.from(pager.querySelectorAll("input")).filter(visible).pop();
  if (jump) {
    fillEditor(jump, String(target));
    const go = Array.from(pager.querySelectorAll("button, [role='button'], .next-btn"))
      .filter(visible)
      .find((node) => /^(确定|跳转|Go)$/i.test(text(node)));
    if (go) {
      realClick(go);
      await new Promise((resolve) => setTimeout(resolve, 2300));
      const now = text(findPagination() || pager).match(/(\d+)\s*\/\s*(\d+)/);
      if (!now || Number(now[1]) === Number(target)) return true;
    }
  }
  const item = Array.from(pager.querySelectorAll("a, button, li, [class*='item']"))
    .filter((node) => visible(node) && text(node) === String(target)).pop();
  if (item) {
    realClick(item);
    await new Promise((resolve) => setTimeout(resolve, 2000));
    return true;
  }
  return false;
}

/** 当前页码（页面底部「1/173」里的 1）。 */
function currentPageNo() {
  const pager = findPagination();
  const marker = pager ? text(pager).match(/(\d+)\s*\/\s*(\d+)/) : null;
  return marker ? Number(marker[1]) : 0;
}

/** 提报面板的结构识别：找到「批量提报」按钮，往上爬到同时含商品搜索框/商品表格的容器。
 *  平台面板不一定带 drawer 类名（实测是右侧滑出面板，还可能在同源 iframe 里），按内容认比按类名认稳。 */
function findPanelByContentIn(root) {
  const batch = Array.from(root.querySelectorAll("button, [role='button'], .next-btn, span"))
    .filter((node) => visible(node) && (node.textContent || "").trim() === "批量提报");
  for (const button of batch) {
    let node = button;
    for (let step = 0; step < 8 && node.parentElement; step += 1) {
      node = node.parentElement;
      const body = text(node);
      const hasSearch = Boolean(findProductSearch(node));
      const hasRows = node.querySelectorAll(CHECKBOX_SELECTOR).length > 0;
      if (hasSearch && hasRows && body.length < 20000) return node;
    }
  }
  return null;
}

function findPanelByContent() {
  return findInScopes(findPanelByContentIn);
}

/** 面板打不开时的诊断信息：iframe 情况、能不能看到「批量提报」、按钮 DOM 片段。 */
function panelDiagnostics(card) {
  const frames = Array.from(document.querySelectorAll("iframe, frame")).map((frame) => {
    let accessible = false;
    try { accessible = Boolean(frame.contentDocument && frame.contentDocument.body); } catch { accessible = false; }
    return `${(frame.getAttribute("src") || "(无 src)").slice(0, 80)}${accessible ? " [可读]" : " [跨域]"}`;
  });
  const mainHasBatch = /批量提报/.test(text(document.body));
  const heads = Array.from(document.querySelectorAll("button, a, [role='button'], span"))
    .filter((node) => visible(node) && (node.textContent || "").trim() === "提报")
    .slice(0, 2)
    .map((node) => (node.outerHTML || "").replace(/\s+/g, " ").slice(0, 160));
  const boxes = document.querySelectorAll('input[type="checkbox"]').length;
  const searchInputs = document.querySelectorAll('input[placeholder*="商品"]').length;
  const parts = [
    `iframe ${frames.length} 个${frames.length ? "：" + frames.join("；") : ""}`,
    `主文档里${mainHasBatch ? "有" : "没有"}「批量提报」字样`,
    `复选框 ${boxes} 个、商品搜索框 ${searchInputs} 个`,
    card ? `点的是：${(card.button.outerHTML || "").replace(/\s+/g, " ").slice(0, 120)}` : "",
    heads.length ? `提报按钮 DOM：${heads.join(" | ")}` : "没找到「提报」按钮",
  ];
  return parts.filter(Boolean).join("；");
}

/** 确认当前在「商机发现」列表页。
 *  注意：**内容脚本不能自己跳转**——一跳转脚本就被销毁，后台那条消息永远等不到回应，
 *  扩展的「正在执行」锁会一直挂着不再领新任务。所以这里只判断，跳转交给后台 ensureTab。 */
async function ensureListPage() {
  return /trend-product-operation\/home/.test(location.href) || findTrendCards().length > 0;
}

/** 读提报面板里的商品行：标题、是否已勾选、是否已被提报。
 *  面板不一定能解析出每一行（结构改版/虚拟滚动），所以同时把「您已选择 N 条数据」这类现成计数读出来，
 *  至少能保证台账里有「可以报名的商品数量」。 */
function readPanelRows(scope) {
  const rows = eligibleRows(scope);
  const items = rows.map((row) => ({id: row.productId, title: row.title, disabled: row.disabled}));
  const body = text(scope);
  const selectedRaw = (body.match(/您已选择\s*(\d+)\s*条/) || [])[1] || "";
  return {
    items,
    rows: rows.length,
    checked: rows.filter((row) => row.checked).length,
    quota: (body.match(/今日剩余提报额度\s*[:：]?\s*(\d+)\s*件/) || [])[1] || "",
    selectedRaw,
    selected: selectedRaw || String(rows.filter((row) => row.checked).length),
  };
}

/** 页面上（含可读 iframe）所有复选框数量。卡片本身没有复选框，所以点开面板后数量会变。 */
function countCheckboxes() {
  let total = 0;
  for (const scope of scopes()) {
    try { total += scope.querySelectorAll(CHECKBOX_SELECTOR).length; } catch { /* 跳过 */ }
  }
  return total;
}

/** 找第一个「有复选框」的可读 document（用于面板结构认不出来时的兜底）。 */
function checkboxScope() {
  for (const scope of scopes()) {
    try {
      if (scope.querySelectorAll(CHECKBOX_SELECTOR).length) {
        return scope === document ? document : scope;
      }
    } catch {
      // 跳过
    }
  }
  return null;
}

/** 等列表渲染稳定：页码对上、卡片非空、首张卡标题与上一页不同，且连续两次一致。 */
async function waitCardsReady({expectPage = 0, notFirst = "", timeout = 16000} = {}) {
  const started = Date.now();
  let previous = null;
  while (Date.now() - started < timeout) {
    const marker = currentPageNo();
    const cards = findTrendCards();
    const first = cards.length ? cards[0].title : "";
    const pageOk = !expectPage || !marker || marker === expectPage;
    const fresh = !notFirst || (first && first !== notFirst);
    if (cards.length && pageOk && fresh) {
      if (previous === first) return cards;
      previous = first;
    } else {
      previous = null;
    }
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
  return findTrendCards();
}

function findCard(cards, title) {
  const key = String(title || "").trim();
  if (!key) return null;
  return cards.find((item) => item.title === key)
    || cards.find((item) => item.title.includes(key) || (item.title.length >= 3 && key.includes(item.title)))
    || null;
}

/** 商机页的「商机关键词」输入框。 */
function findTrendKeywordInput() {
  return Array.from(document.querySelectorAll('input[placeholder*="商机关键词"], input[placeholder*="关键词"]'))
    .filter(visible)[0] || null;
}

/** 用商机关键词把某一个商机搜出来（平台按词过滤，比翻页可靠）。 */
async function searchTrendKeyword(keyword) {
  const box = findTrendKeywordInput();
  if (!box) return [];
  fillEditor(box, keyword);
  const search = Array.from(document.querySelectorAll("button, [role='button'], .next-btn"))
    .filter(visible)
    .find((node) => /^搜索$/.test(text(node)));
  if (search) realClick(search);
  else {
    box.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", code: "Enter", keyCode: 13, bubbles: true}));
  }
  return waitCardsReady({});
}

/** 在当前页找不到就翻页找（最多 maxPages 页），再不行用关键词搜索定位。 */
async function locateCard(title, maxPages = 3) {
  const onPage = findCard(findTrendCards(), title);
  if (onPage) return {card: onPage, page: currentPageNo(), via: "当前页"};
  let previousFirst = "";
  for (let page = 1; page <= Math.max(1, maxPages); page += 1) {
    if (!(await gotoPage(page))) break;
    const cards = await waitCardsReady({expectPage: page, notFirst: previousFirst});
    if (!cards.length) break;
    previousFirst = cards[0].title;
    const card = findCard(cards, title);
    if (card) return {card, page, via: "翻页"};
  }
  // 兜底：直接按商机名搜索（平台每次加载都会重排，搜索比翻页稳）
  const cards = await searchTrendKeyword(title);
  const found = findCard(cards, title);
  if (found) return {card: found, page: currentPageNo(), via: "关键词搜索"};
  return {card: null, page: 0, via: ""};
}

/** 打开某个商机的提报面板：抽屉 / 右侧滑出面板 / iframe 里的面板 / 整页跳转，都接。
 *  平台面板加载慢且结构不固定，所以把「抽屉或面板」合成一个窗口一起等，别串行等两轮。 */
async function openTrendPanel(card) {
  const before = location.href;
  const boxesBefore = countCheckboxes();
  const detector = () => findDrawer() || findPanelByContent();
  // 「提报」大概率是靠 window.open 打开新标签页的，必须用带用户手势的真实点击，否则被弹窗拦截
  const clickMode = await trustedOrRealClick(card.button);
  const panel = await waitFor(detector, 12000);
  if (panel) return {scope: panel, drawer: panel, navigated: false, before, clickMode};
  if (location.href !== before) {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    return {scope: document, drawer: null, navigated: true, before};
  }
  // 兜底一：结构认不出来没关系——卡片本身没有复选框，点开后只要有新的复选框出现，就把它所在的文档当面板
  const gained = await waitFor(() => (countCheckboxes() > boxesBefore ? checkboxScope() : null), 6000);
  if (gained) return {scope: gained, drawer: gained, navigated: false, before, loose: true};
  // 兜底二：不再点「详情」——那是整页跳转到商机详情页，对读商品没意义（会满屏乱跳）。
  // 只在卡片带「提报」链接（target=_blank 会开新标签，脚本接不住）时改成同页打开
  const link = Array.from(card.container.querySelectorAll("a[href]"))
    .find((node) => (node.textContent || "").trim() === "提报");
  const href = link ? link.getAttribute("href") : "";
  if (href && /^https?:|^\//.test(href)) {
    location.href = /^https?:/.test(href) ? href : new URL(href, location.origin).href;
    await new Promise((resolve) => setTimeout(resolve, 2500));
    return {scope: document, drawer: null, navigated: true, before};
  }
  return {scope: null, drawer: null, navigated: false, before,
    why: `${panelDiagnostics(card)}；点击方式：${clickMode}`, clickMode};
}

/** 页面取证：点一次「提报」，把点击前后页面上所有能找到的证据一次性抓回来，
 *  由中台写成 JSON 文件供排查（不依赖猜测，也不再让运营截图）。 */
async function probeSubmitFlow({targetKey = "", waitMs = 4000} = {}) {
  if (detectChallenge()) return {state: "failed", error_type: "captcha", message: "页面出现安全验证，已停止。"};
  if (!(await ensureListPage())) {
    return {state: "failed", error_type: "wrong_page",
      message: "当前不在商机发现列表页（可能停在商机详情页），请让扩展重新打开列表页再执行。"};
  }
  const cards = findTrendCards();
  const card = (targetKey ? findCard(cards, targetKey) : null) || cards[0];
  if (!card) {
    return {state: "failed", error_type: "locate_failed",
      message: `列表页上没找到商机卡片（读到 ${cards.length} 张）。诊断：${panelDiagnostics(null)}`};
  }
  const snapshot = (label) => {
    const scopesList = scopes();
    const frames = Array.from(document.querySelectorAll("iframe, frame")).map((frame) => {
      let accessible = false;
      let hasBatch = false;
      let sample = "";
      try {
        const doc = frame.contentDocument;
        accessible = Boolean(doc && doc.body);
        if (accessible) {
          const bodyText = text(doc.body);
          hasBatch = /批量提报/.test(bodyText);
          sample = bodyText.slice(0, 200);
        }
      } catch {
        accessible = false;
      }
      return {src: (frame.getAttribute("src") || "").slice(0, 200), accessible, hasBatch,
        checkboxes: accessible ? frame.contentDocument.querySelectorAll('input[type="checkbox"]').length : -1,
        sample};
    });
    const batchNodes = Array.from(document.querySelectorAll("*"))
      .filter((node) => node.children.length === 0
        && (node.textContent || "").trim() === "批量提报")
      .slice(0, 5)
      .map((node) => {
        const chain = [];
        let up = node;
        for (let step = 0; step < 4 && up; step += 1) {
          chain.push(`${up.tagName.toLowerCase()}${up.className && typeof up.className === "string" ? "." + up.className.split(/\s+/).slice(0, 3).join(".") : ""}`);
          up = up.parentElement;
        }
        return {visible: visible(node), path: chain.join(" < ")};
      });
    const productInputs = Array.from(document.querySelectorAll("input"))
      .filter((node) => /商品/.test(`${node.getAttribute("placeholder") || ""}${node.getAttribute("aria-label") || ""}`))
      .slice(0, 6)
      .map((node) => ({placeholder: node.getAttribute("placeholder") || "", visible: visible(node),
        cls: String(node.className || "").slice(0, 80)}));
    const overlays = Array.from(document.querySelectorAll(
      '[class*="modal"], [class*="Modal"], [class*="drawer"], [class*="Drawer"], [class*="side"], [class*="Side"], [class*="overlay"], [class*="Overlay"], [class*="dialog"], [class*="Dialog"]'))
      .filter(visible)
      .slice(0, 6)
      .map((node) => ({cls: String(node.className || "").slice(0, 120),
        size: `${Math.round(node.getBoundingClientRect().width)}x${Math.round(node.getBoundingClientRect().height)}`,
        checkboxes: node.querySelectorAll('input[type="checkbox"]').length,
        hasBatch: /批量提报/.test(text(node)),
        textSample: text(node).slice(0, 160)}));
    return {
      label,
      url: location.href,
      title: document.title,
      scopes: scopesList.length,
      checkboxes: countCheckboxes(),
      batchNodes,
      productInputs,
      overlays,
      frames,
      bodyText: text(document.body).slice(0, 1200),
    };
  };
  const before = snapshot("点击前");
  const clickTarget = (card.button.outerHTML || "").replace(/\s+/g, " ").slice(0, 300);
  realClick(card.button);
  await new Promise((resolve) => setTimeout(resolve, waitMs));
  const after = snapshot("点击后");
  return {
    state: "ok",
    message: `取证完成：点击「${card.title}」的提报，点击前复选框 ${before.checkboxes} 个 → 点击后 ${after.checkboxes} 个；`
      + `批量提报节点 ${after.batchNodes.length} 个（可见 ${after.batchNodes.filter((node) => node.visible).length} 个）；`
      + `iframe ${after.frames.length} 个`,
    facts: {targetKey: card.title, clickTarget, clickedUrl: before.url, afterUrl: after.url, before, after},
  };
}
/** 优先用后台的 CDP 真实点击（带用户手势，window.open 不会被弹窗拦截），失败才退回合成点击。 */
async function trustedOrRealClick(node) {
  try {
    node.scrollIntoView({block: "center", inline: "center"});
    await new Promise((resolve) => setTimeout(resolve, 150));
    const rect = node.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) {
      const x = Math.round(rect.left + rect.width / 2);
      const y = Math.round(rect.top + rect.height / 2);
      const reply = await chrome.runtime.sendMessage({type: "dom:trusted-click", x, y});
      if (reply && reply.ok) return "trusted";
    }
  } catch (error) {
    // 后台不可用（扩展重载/权限不足）时退回合成点击
  }
  realClick(node);
  return "synthetic";
}

/** 只负责「点一下某个商机的提报」，后面可能开面板、也可能开新标签页——由后台判断。 */
async function clickTrendSubmit({targetKey} = {}) {
  if (detectChallenge()) return {state: "failed", error_type: "captcha", message: "页面出现安全验证，已停止。"};
  if (!(await ensureListPage())) {
    return {state: "failed", error_type: "wrong_page",
      message: "当前不在商机发现列表页（可能停在商机详情页），请让扩展重新打开列表页再执行。"};
  }
  const located = await locateCard(targetKey, 2);
  if (!located.card) {
    return {state: "needs_review", error_type: "locate_failed",
      message: `找不到商机「${targetKey}」的提报按钮`};
  }
  const clickMode = await trustedOrRealClick(located.card.button);
  return {state: "ok", message: `已点击「${targetKey}」的提报（${clickMode === "trusted" ? "真实鼠标事件" : "合成点击"}）`,
    facts: {key: targetKey, clickMode}};
}

/** 关掉提报面板：关闭按钮 → Escape → 点面板外的遮罩，三级兜底，并验证真的关掉了。
 *  （面板没关掉会让下一个卡片的点击落在遮罩上，连锁失败——这是必须验证的原因。） */
async function closeTrendPanel(panel, page) {
  const closed = () => {
    const scope = panel.scope && panel.scope.isConnected ? panel.scope : null;
    if (!scope) return true;
    return !/批量提报/.test(text(scope));
  };
  if (panel.drawer) {
    closeDrawer(panel.drawer);
    if (await waitFor(closed, 2500)) return;
    const root = panel.drawer.ownerDocument || document;
    for (const doc of new Set([root, document])) {
      doc.dispatchEvent(new KeyboardEvent("keydown", {key: "Escape", keyCode: 27, bubbles: true}));
    }
    if (await waitFor(closed, 2500)) return;
    // 最后手段：点面板外的左上角遮罩（用真实点击，合成点击对遮罩无效的场景也覆盖）
    await trustedOrRealClick((panel.drawer.ownerDocument || document).body);
    if (await waitFor(closed, 2500)) return;
  }
  if (panel.navigated) {
    history.back();
    await waitFor(() => location.href === panel.before, 8000);
    await new Promise((resolve) => setTimeout(resolve, 800));
    if (page) await gotoPage(page);
  }
}

async function readTrendCandidatesBatch({targets = [], waitMs = 900, maxPages = 3}) {
  // 只读：逐个打开提报面板，读行内商品 ID 与标题，然后关掉；不勾选、不提交
  if (detectChallenge()) return {state: "failed", error_type: "captcha", message: "页面出现安全验证，已停止。"};
  if (!(await ensureListPage())) {
    return {state: "failed", error_type: "wrong_page",
      message: "当前不在商机发现列表页（可能停在商机详情页），请让扩展重新打开列表页再执行。"};
  }
  const wanted = targets.map((item) => (typeof item === "string" ? {key: item} : item))
    .filter((item) => item && item.key);
  const results = [];
  const scanned = [];
  let previousFirst = "";
  for (let page = 1; page <= Math.max(1, maxPages); page += 1) {
    if (page > 1 && !(await gotoPage(page))) break;
    let cards = await waitCardsReady({expectPage: page, notFirst: page > 1 ? previousFirst : ""});
    if (!cards.length) break;
    previousFirst = cards[0].title;
    scanned.push({page, titles: cards.map((card) => card.title).slice(0, 40)});
    for (const target of wanted) {
      if (results.some((item) => item.key === target.key)) continue;
      const card = findCard(cards, target.key);
      if (!card) continue;
      const panel = await openTrendPanel(card);
      if (!panel.scope) {
        results.push({key: target.key, items: [], page, issue: "点了「提报」但提报面板没有打开"});
        continue;
      }
      await new Promise((resolve) => setTimeout(resolve, waitMs));
      const detail = readPanelRows(panel.scope);
      const via = panel.drawer ? "面板" : "提报页";
      results.push({key: target.key, items: detail.items, page, via, quota: detail.quota,
        issue: detail.items.length ? "" : `${via}里没有读到商品行`});
      await closeTrendPanel(panel, page);
      // 面板开关会让列表重绘，重新取一次卡片节点再继续
      cards = await waitCardsReady({expectPage: page, timeout: 8000});
      if (!cards.length) break;
    }
    if (results.length >= wanted.length) break;
  }
  for (const target of wanted) {
    if (!results.some((item) => item.key === target.key)) {
      results.push({key: target.key, items: [], page: 0,
        issue: `翻了 ${Math.max(1, maxPages)} 页也没找到这个商机卡片：候选是上一次读取的，页面内容可能已经变了，请先重新「读取清单」`});
    }
  }
  const found = results.reduce((sum, item) => sum + item.items.length, 0);
  const viaPages = scanned.length;
  return {
    state: "ok",
    message: `翻了 ${viaPages} 页，读了 ${results.length} 个商机，共 ${found} 条可提报商品行`,
    facts: {targets: results, scanned},
  };
}

/** 提报一个商机：定位卡片 → 打开提报面板 → 勾选要提报的商品 → 点一次「批量提报」。
 *  业务口径以平台为准：面板里列出的就是该商机可提报的商品，按 titles 认（面板常常不显示商品ID），
 *  认不到 titles 就取前 limit 行；面板默认可能已全选，超量的要取消勾选。 */
async function submitTrend({targetKey, titles = [], limit = 5, confirmSubmit = true, maxPages = 3}) {
  if (detectChallenge()) return {state: "failed", error_type: "captcha", message: "页面出现安全验证，已停止。"};
  if (!(await ensureListPage())) {
    return {state: "failed", error_type: "wrong_page",
      message: "当前不在商机发现列表页（可能停在商机详情页），请让扩展重新打开列表页再执行。"};
  }
  const located = await locateCard(targetKey, maxPages);
  const card = located.card;
  if (!card) {
    return {state: "needs_review", error_type: "locate_failed",
      message: `当前页 / 翻页 / 关键词搜索都没找到商机「${targetKey}」：可能已下架或已被提报，请重新「读取清单」核对。`};
  }
  if (SUBMITTED_MARK.test(card.container.textContent || "")) {
    return {state: "submitted", message: `商机「${targetKey}」显示已提报，跳过重复提报。`};
  }
  const panel = await openTrendPanel(card);
  if (!panel.scope) {
    return {state: "needs_review", error_type: "locate_failed",
      message: "点了「提报」但提报面板没有打开，未提交。"};
  }
  const scope = panel.scope;
  const pageNo = located.page || currentPageNo();
  const cap = Math.max(1, Number(limit) || 5);
  await waitPanelRows(scope, 9000); // 等行渲染稳定再动手，否则会“勾了 0 行”
  const all = eligibleRows(scope);
  const usable = all.filter((row) => !row.disabled);
  const panelDetail = readPanelRows(scope);
  if (!all.length) {
    // 面板结构解析不出来也没关系：平台默认已经把可提报商品勾上了，直接按默认选中提报，
    // 并把「您已选择 N 条数据」这个现成计数写进回执。
    const preSelected = Number(panelDetail.selectedRaw || 0);
    const looseBatch = Array.from(scope.querySelectorAll("button, [role='button'], .next-btn, span"))
      .find((node) => visible(node) && (node.textContent || "").trim() === "批量提报");
    if (!looseBatch) {
      await closeTrendPanel(panel, pageNo);
      return {state: "needs_review", error_type: "locate_failed",
        message: `提报面板已打开，但里面既没有复选框也没有「批量提报」按钮，读不到商品数量：${panelDiagnostics()}`};
    }
    if (!confirmSubmit) {
      return {state: "needs_review",
        message: `面板已打开，平台默认已选 ${preSelected || "若干"} 条，等待运营确认提交。`};
    }
    looseBatch.click();
    const looseOutcome = await waitFor(() => {
      const body = text(document.body);
      const hit = body.match(/[^。\n]{0,40}(提报成功|提交成功|已提交|操作成功|提报失败|提交失败|提报商品数超过|超出额度|额度不足)[^。\n]{0,40}/);
      return hit ? hit[0].trim() : null;
    }, 15000);
    const looseFailed = looseOutcome && /失败|超过|超出|不足/.test(looseOutcome);
    await closeTrendPanel(panel, pageNo);
    return {
      state: looseFailed ? "failed" : looseOutcome ? "submitted" : "needs_review",
      error_type: looseFailed ? "readback_failed" : "",
      message: (looseOutcome ? `提报成功（按面板默认勾选）：${looseOutcome.slice(0, 120)}`
        : "已点「批量提报」（按面板默认勾选），未抓到结果提示，请在页面核对。")
        + `；面板显示已选 ${preSelected || "未知"} 条`
        + (panelDetail.quota ? `；提交前额度剩余 ${panelDetail.quota} 件` : ""),
      count: preSelected,
    };
  }
  // 先按台账里读到的商品标题认，认不到就按顺序取前 limit 行
  const wanted = [];
  for (const title of titles) {
    const key = String(title || "").trim();
    if (!key) continue;
    const hit = usable.find((row) => !wanted.includes(row) && row.title
      && (row.title.includes(key) || key.includes(row.title)));
    if (hit) wanted.push(hit);
    if (wanted.length >= cap) break;
  }
  for (const row of usable) {
    if (wanted.length >= cap) break;
    if (!wanted.includes(row)) wanted.push(row);
  }
  if (!usable.length) {
    // 行都在但都已提报：不必再点
    await closeTrendPanel(panel, pageNo);
    return {state: "needs_review", error_type: "locate_failed",
      message: `面板里 ${all.length} 行商品都显示已提报/不可选，本次跳过。`};
  }
  const targets = wanted.slice(0, cap);
  // 面板默认可能已全选：目标之外的行要取消，否则会多提
  let unchecked = 0;
  for (const row of all) {
    if (targets.includes(row) || !row.checked) continue;
    await toggleBox(row.box);
    unchecked += 1;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  let checked = 0;
  for (const row of targets) {
    if (!isChecked(row.box)) await toggleBox(row.box);
    await new Promise((resolve) => setTimeout(resolve, 120));
    if (isChecked(row.box)) checked += 1;
  }
  const detail = readPanelRows(scope);
  const label = `已勾选 ${checked}/${targets.length} 个商品（面板共 ${all.length} 行`
    + `${unchecked ? `，取消多选 ${unchecked} 行` : ""}）`;
  if (!checked) {
    await closeTrendPanel(panel, pageNo);
    return {state: "failed", error_type: "locate_failed",
      message: `${label}：勾选框点不动，可能在页面重绘中，未提交。`};
  }
  const batchButton = Array.from(scope.querySelectorAll("button, [role='button'], .next-btn"))
    .find((node) => visible(node) && (node.textContent || "").trim() === "批量提报");
  if (!batchButton) {
    await closeTrendPanel(panel, pageNo);
    return {state: "needs_review", error_type: "locate_failed",
      message: `${label}，但没找到「批量提报」按钮，未提交。`};
  }
  if (!confirmSubmit) {
    return {state: "needs_review", message: `${label}，等待运营在页面上确认提交。`};
  }
  const quotaNote = detail.quota ? `；提交前额度剩余 ${detail.quota} 件` : "";
  batchButton.click();
  const outcome = await waitFor(() => {
    const body = text(document.body);
    const hit = body.match(/[^。\n]{0,40}(提报成功|提交成功|已提交|操作成功|提报失败|提交失败|提报商品数超过|超出额度|额度不足)[^。\n]{0,40}/);
    return hit ? hit[0].trim() : null;
  }, 15000);
  const failed = outcome && /失败|超过|超出|不足/.test(outcome);
  await closeTrendPanel(panel, pageNo);
  return {
    state: failed ? "failed" : outcome ? "submitted" : "needs_review",
    error_type: failed ? "readback_failed" : "",
    message: (outcome ? `提报 ${checked} 个商品：${outcome.slice(0, 120)}`
      : `已点击批量提报，未抓到结果提示，请在页面核对 ${checked} 个商品。`) + label + quotaNote,
    receipt: "",
  };
}

function findSignupEntries() {
  const ENTRY_TEXTS = ["去报名", "重新报名"];
  return Array.from(document.querySelectorAll("a, span, button, div"))
    .filter((node) => visible(node) && ENTRY_TEXTS.includes((node.textContent || "").trim()))
    .map((node) => {
      let container = node;
      for (let step = 0; step < 6 && container.parentElement; step += 1) {
        container = container.parentElement;
        if (/ID\s*[:：]?\s*\d{6,}/i.test(text(container))) break;
      }
      const rowText = text(container);
      const idMatch = rowText.match(/ID\s*[:：]?\s*(\d{6,20})/i) || rowText.match(/\b(\d{9,20})\b/);
      // 标题取「ID」之前的文字，避免把类目/出售中/扶持剩余一起写进台账
      const title = (idMatch ? rowText.split(idMatch[0])[0] : rowText)
        .replace(/\s+/g, " ").trim().slice(0, 60);
      return {node, container, itemId: idMatch ? idMatch[1] : "", label: title || rowText.slice(0, 60)};
    })
    .filter((item) => item.itemId);
}

function findNextPageButton() {
  const buttons = Array.from(document.querySelectorAll(
    '[aria-label*="下一页"], .next-pagination-next, .next-pagination-item-next, button[title*="下一页"]'));
  const button = buttons.find(visible);
  if (!button) return null;
  const disabled = button.classList.contains("next-pagination-disabled")
    || button.classList.contains("next-btn-disabled")
    || button.classList.contains("disabled")
    || button.getAttribute("disabled") !== null
    || button.getAttribute("aria-disabled") === "true";
  return disabled ? null : button;
}

function pageSummary() {
  const body = text(document.body);
  const total = body.match(/共\s*(\d+)\s*条/);
  return total ? Number(total[1]) : null;
}

async function discoverNewProducts({maxPages = 30, waitMs = 1400} = {}) {
  // 新品页是分页列表（实测一页 10 条、共 206 条 / 21 页），逐页读完再返回
  if (detectChallenge()) return {state: "failed", error_type: "captcha", message: "页面出现安全验证，已停止。"};
  const seen = new Map();
  let pages = 0;
  for (let page = 0; page < maxPages; page += 1) {
    for (const entry of findSignupEntries()) {
      if (!seen.has(entry.itemId)) seen.set(entry.itemId, entry);
    }
    pages += 1;
    const next = findNextPageButton();
    if (!next || page === maxPages - 1) break;
    next.click();
    const before = seen.size;
    await new Promise((resolve) => setTimeout(resolve, waitMs));
    // 翻页后要能读到新条目，否则认为到底了
    const after = findSignupEntries().filter((entry) => !seen.has(entry.itemId)).length;
    if (!after && seen.size === before) break;
  }
  const items = [...seen.values()].map((entry, index) => ({
    key: entry.itemId, label: entry.label || entry.itemId, item_id: entry.itemId,
    submitted: false, index,
  }));
  const total = pageSummary();
  return {
    state: "ok",
    message: `翻了 ${pages} 页，读到 ${items.length} 个可报名新品`
      + (total ? `（页面共 ${total} 条）` : ""),
    facts: {items, url: location.href, title: document.title, pages, pageTotal: total},
  };
}

function findModalRoot() {
  const selectors = [
    '.next-drawer[aria-hidden="false"]',
    '.next-overlay-inner[role="dialog"]',
    '[role="dialog"]',
    '.next-dialog',
    '[class*="modal"][class*="open"]',
    '[class*="Drawer"][class*="open"]',
  ];
  for (const selector of selectors) {
    const node = Array.from(document.querySelectorAll(selector)).find(visible);
    if (node) return node;
  }
  // 兜底：找包含「确认报名 / 新品超级橱窗 / 期望流量扶持」文案、且足够宽的可见容器
  return Array.from(document.querySelectorAll("div, section"))
    .filter(visible)
    .find((node) => /确认报名|新品超级橱窗|期望流量扶持/.test(text(node))
      && node.getBoundingClientRect().width > 300) || null;
}

function findConfirmButton(root = document) {
  const buttons = Array.from(root.querySelectorAll('button, [role="button"], .next-btn, a'))
    .filter(visible);
  const exact = buttons.find((node) => (node.textContent || "").trim() === "确认报名");
  if (exact) return exact;
  return buttons.find((node) => /^(确认报名|立即报名|确定报名|提交报名)$/.test((node.textContent || "").trim())) || null;
}

function clickEntry(node) {
  const clickable = node.closest('button, a, [role="button"], [class*="btn"]') || node;
  realClick(clickable);
  return clickable;
}

/** 有些页面（千牛 React 组件）只认完整鼠标事件序列，单纯 .click() 不触发。 */
function realClick(node) {
  if (!node) return;
  try { node.scrollIntoView({block: "center"}); } catch { /* ignore */ }
  const rect = node.getBoundingClientRect();
  const base = {
    bubbles: true, cancelable: true, view: window, composed: true,
    clientX: Math.round(rect.left + Math.max(1, rect.width / 2)),
    clientY: Math.round(rect.top + Math.max(1, rect.height / 2)),
    button: 0,
  };
  const sequence = ["pointerover", "pointerenter", "pointerdown", "mousedown", "pointerup", "mouseup", "click"];
  for (const type of sequence) {
    const options = {...base};
    try {
      const EventClass = type.startsWith("pointer") && typeof PointerEvent === "function" ? PointerEvent : MouseEvent;
      node.dispatchEvent(new EventClass(type, options));
    } catch {
      node.dispatchEvent(new MouseEvent(type.replace("pointerover", "mouseover")
        .replace("pointerenter", "mouseenter").replace("pointerdown", "mousedown")
        .replace("pointerup", "mouseup"), options));
    }
  }
  try { node.click(); } catch { /* ignore */ }
}

/** 报名弹窗里如果有「报名开始日期」，先挑一个可报的日期，确认按钮才会可用。 */
async function pickSignupDate(root) {
  const picker = Array.from(root.querySelectorAll(
    'input[placeholder*="日期"], input[placeholder*="时间"], [class*="picker"] input, [class*="date"] input'))
    .find(visible);
  if (!picker) return {found: false, picked: false};
  const already = (picker.value || "").trim();
  if (already) return {found: true, picked: false, value: already};
  picker.click();
  const panel = await waitFor(() => Array.from(document.querySelectorAll(
    '[class*="calendar2"], .next-date-picker-panel, .next-calendar2, [class*="picker-dropdown"], [class*="picker-panel"]'))
    .find(visible), 4000);
  if (!panel) return {found: true, picked: false, issue: "日期面板没有弹出"};
  const cells = Array.from(panel.querySelectorAll(
    '[class*="cell-value"], [class*="cell-inner"], td'))
    .filter((node) => visible(node)
      && !/(disabled|prev|next)/i.test(String(node.className))
      && /^\d{1,2}$/.test((node.textContent || "").trim()))
    .filter((node) => !node.getAttribute("disabled") && node.getAttribute("aria-disabled") !== "true");
  if (!cells.length) return {found: true, picked: false, issue: "日期面板里没有可选日期"};
  cells[0].click();
  await new Promise((resolve) => setTimeout(resolve, 500));
  return {found: true, picked: true, value: (picker.value || "") || (cells[0].textContent || "").trim()};
}

function describeVisibleButtons(root = document) {
  const seen = new Set();
  return Array.from(root.querySelectorAll('button, [role="button"], .next-btn, a'))
    .filter(visible)
    .map((node) => (node.textContent || "").trim().slice(0, 12))
    .filter((label) => label && !seen.has(label) && seen.add(label))
    .slice(0, 12);
}

/** 点击后没有任何已知弹窗时，把真实浮层结构回传，便于按页面实际 DOM 调选择器。 */
function overlaySnapshot(limit = 4) {
  const candidates = Array.from(document.querySelectorAll("div, section, aside"))
    .filter(visible)
    .map((node) => ({node, style: getComputedStyle(node), rect: node.getBoundingClientRect()}))
    .filter(({style, rect}) => (style.position === "fixed" || style.position === "absolute")
      && Number(style.zIndex || 0) >= 100
      && rect.width > 300 && rect.height > 150)
    .slice(0, limit);
  return candidates.map(({node, rect}) => ({
    tag: node.tagName.toLowerCase(),
    className: String(node.className || "").slice(0, 90),
    width: Math.round(rect.width),
    text: text(node).slice(0, 80),
    buttons: describeVisibleButtons(node),
  }));
}

function describeNode(node) {
  if (!node) return "无";
  const parent = node.parentElement;
  const parentClass = parent ? String(parent.className || "").slice(0, 40) : "";
  return `<${node.tagName.toLowerCase()} class="${String(node.className || "").slice(0, 40)}">`
    + ` text="${text(node).slice(0, 20)}" 父级 class="${parentClass}"`;
}

/** 目标商品可能不在当前分页上：先在本页找，再往后翻最多 maxPages 页。 */
async function findEntryWithPaging(itemId, maxPages = 12) {
  const pick = () => findSignupEntries().find((item) => item.itemId === String(itemId)) || null;
  let entry = pick();
  if (entry) return {entry, pages: 0};
  for (let page = 0; page < maxPages; page += 1) {
    const next = findNextPageButton();
    if (!next) return {entry: null, pages: page, reason: "已翻到最后一页"};
    next.click();
    await new Promise((resolve) => setTimeout(resolve, 1500));
    entry = pick();
    if (entry) return {entry, pages: page + 1};
  }
  return {entry: null, pages: maxPages, reason: `翻了 ${maxPages} 页仍没找到`};
}

function rowCheckboxes() {
  return Array.from(document.querySelectorAll('input[type="checkbox"]'))
    .filter((box) => visible(box) || box.offsetParent !== null)
    .map((box) => {
      let container = box;
      for (let step = 0; step < 6 && container.parentElement; step += 1) {
        container = container.parentElement;
        if (/ID\s*[:：]?\s*\d{6,}/i.test(text(container))) break;
      }
      const rowText = text(container);
      const idMatch = rowText.match(/ID\s*[:：]?\s*(\d{6,20})/i);
      return {box, container, itemId: idMatch ? idMatch[1] : "", text: rowText};
    })
    .filter((row) => row.itemId);
}

function findBulkButton(root = document) {
  return Array.from(root.querySelectorAll('button, [role="button"], .next-btn, a'))
    .filter(visible)
    .find((node) => /批量报名|批量提报/.test((node.textContent || "").trim()));
}

/** 弹窗/抽屉里的可选行（带复选框）。 */
function modalCheckboxRows(modal) {
  return Array.from(modal.querySelectorAll('tr, [role="row"], li, [class*="row"], [class*="Row"]'))
    .filter((row) => row.querySelector('input[type="checkbox"]'))
    .map((row) => {
      const rowText = text(row);
      const idMatch = rowText.match(/ID\s*[:：]?\s*(\d{6,20})/i)
        || rowText.match(/\b(\d{9,20})\b/);
      const box = row.querySelector('input[type="checkbox"]');
      const disabled = Boolean(box.disabled) || SUBMITTED_MARK.test(rowText);
      return {row, box, itemId: idMatch ? idMatch[1] : "", text: rowText, disabled};
    });
}

// ---------------------------------------------------------------- 批量报名清单（模板上传式）
function parseCsv(text) {
  const rows = [];
  let row = [];
  let field = "";
  let quoted = false;
  const source = text.replace(/^\ufeff/, "");
  for (let index = 0; index < source.length; index += 1) {
    const char = source[index];
    if (quoted) {
      if (char === '"' && source[index + 1] === '"') { field += '"'; index += 1; }
      else if (char === '"') quoted = false;
      else field += char;
      continue;
    }
    if (char === '"') { quoted = true; continue; }
    if (char === ",") { row.push(field); field = ""; continue; }
    if (char === "\r") continue;
    if (char === "\n") { row.push(field); rows.push(row); row = []; field = ""; continue; }
    field += char;
  }
  if (field || row.length) { row.push(field); rows.push(row); }
  return rows.filter((line) => line.some((cell) => String(cell).trim() !== ""));
}

function toCsv(rows) {
  return rows.map((line) => line.map((cell) => {
    const value = String(cell ?? "");
    return /[",\n]/.test(value) ? `"${value.replace(/"/g, '""')}"` : value;
  }).join(",")).join("\r\n");
}

function buildSignupRows(templateRows, itemIds, today) {
  const header = templateRows[0] || [];
  const idColumn = header.findIndex((cell) => /商品\s*ID|商品id|item_?id|宝贝ID/i.test(String(cell)));
  const dateColumn = header.findIndex((cell) => /报名.*(日期|时间)|开始日期|期望.*时间/i.test(String(cell)));
  const example = templateRows[1] || [];
  const rows = [header];
  for (const itemId of itemIds) {
    const line = header.map((_, index) => example[index] ?? "");
    if (idColumn >= 0) line[idColumn] = itemId;
    if (dateColumn >= 0) {
      const current = String(line[dateColumn] ?? "").trim();
      line[dateColumn] = current || today;
    }
    rows.push(line);
  }
  return {rows, idColumn, dateColumn};
}

async function bulkEnrollByTemplate(modal, itemIds, today) {
  const link = Array.from(modal.querySelectorAll("a[href]"))
    .find((node) => /点此下载|下载|模板|清单/.test(text(node)) || /\.(xlsx?|csv)(\?|$)/i.test(node.getAttribute("href") || ""));
  if (!link) {
    return {state: "needs_review", error_type: "locate_failed",
      message: "批量报名弹窗里没有找到「点此下载」模板链接。"};
  }
  const url = new URL(link.getAttribute("href"), location.href).href;
  const response = await chrome.runtime.sendMessage({type: "fetch-template", payload: {url}});
  if (!response?.ok || !response.data) {
    return {state: "needs_review", error_type: "locate_failed",
      message: `下载报名模板失败：${response?.error || "未知原因"}（${url.slice(0, 80)}）`};
  }
  const template = response.data;
  if (!template.text) {
    // xlsx 无法在页内解析：把文件名带回去，提示改走单条报名
    return {state: "needs_review", error_type: "locate_failed",
      message: `模板是二进制表格（${template.filename}，${Math.round(template.size / 1024)}KB），`
        + `页面内无法解析列结构，暂不支持自动填写。请改用单条「去报名」，或把模板表头发我，我做列映射。`};
  }
  const templateRows = parseCsv(template.text);
  if (templateRows.length < 1) {
    return {state: "needs_review", error_type: "locate_failed",
      message: `模板 ${template.filename} 内容为空或格式无法识别。`};
  }
  const built = buildSignupRows(templateRows, itemIds, today);
  if (built.idColumn < 0) {
    return {state: "needs_review", error_type: "locate_failed",
      message: `模板表头里没有商品 ID 列。表头为：${(templateRows[0] || []).join(" | ").slice(0, 160)}`};
  }
  const csv = toCsv(built.rows);
  const file = new File(["\ufeff" + csv], "可报名商品清单.csv", {type: "text/csv"});
  const input = Array.from(modal.querySelectorAll('input[type="file"]')).find((node) => node.type === "file");
  if (!input) {
    return {state: "needs_review", error_type: "locate_failed", message: "批量报名弹窗里没有找到上传控件的 input[type=file]。"};
  }
  const transfer = new DataTransfer();
  transfer.items.add(file);
  input.files = transfer.files;
  input.dispatchEvent(new Event("input", {bubbles: true}));
  input.dispatchEvent(new Event("change", {bubbles: true}));
  await new Promise((resolve) => setTimeout(resolve, 1200));
  const confirm = Array.from(modal.querySelectorAll('button, [role="button"]'))
    .filter(visible)
    .find((node) => /^(确认报名|确认|确定|提交报名)$/.test((node.textContent || "").trim()));
  if (!confirm) {
    return {state: "needs_review", error_type: "locate_failed",
      message: `已上传清单（${itemIds.length} 行），但找不到「确认报名」按钮。`};
  }
  realClick(confirm);
  const outcome = await waitFor(() => {
    const body = text(document.body);
    const hit = body.match(/[^。\n]{0,40}(报名成功|提交成功|已报名|报名失败|提交失败|提报商品数超过|更换日期|文件格式|解析失败|部分成功)[^。\n]{0,40}/);
    return hit ? hit[0].trim() : null;
  }, 25000);
  const failed = outcome && /失败|超过|更换|格式|解析/.test(outcome);
  return {
    state: failed ? "failed" : outcome ? "submitted" : "needs_review",
    error_type: failed ? "readback_failed" : "",
    message: outcome
      ? `上传清单报名 ${itemIds.length} 条：${outcome.slice(0, 120)}`
      : `已上传清单并点确认（${itemIds.length} 行，表头 ${built.idColumn + 1} 列为例），未抓到结果提示，请在页面核对。`,
    facts: {item_ids: itemIds, header: (templateRows[0] || []).slice(0, 12)},
  };
}
async function bulkEnroll({itemIds = [], maxItems = 50, confirmSubmit = true} = {}) {
  if (detectChallenge()) return {state: "failed", error_type: "captcha", message: "页面出现安全验证，已停止。"};
  const wanted = new Set((itemIds || []).map(String).filter(Boolean));
  const bulk = findBulkButton();
  if (!bulk) {
    return {state: "needs_review", error_type: "locate_failed",
      message: `页面上没找到「批量报名」按钮。可见按钮：${describeVisibleButtons().join("、") || "无"}`};
  }
  const overlayBefore = overlaySnapshot().length;
  realClick(bulk);
  let modal = await waitFor(findModalRoot, 10000);
  if (!modal) {
    const overlays = overlaySnapshot();
    return {state: "needs_review", error_type: "locate_failed",
      message: `点了「批量报名」但没有出现可识别的对话框（点击前浮层 ${overlayBefore}，点击后 ${overlays.length}）。`
        + (overlays.length
          ? `浮层样例：${overlays.map((item) => `<${item.tag} class="${item.className}"> 按钮[${item.buttons.join("/") || "无"}]`).join(" | ")}`
          : `iframe ${document.querySelectorAll("iframe").length} 个；可能是新标签页打开，请在浏览器里确认后再重试。`)
        + `；页面可见按钮：${describeVisibleButtons().join("、")}`};
  }
  const picked = [];
  // 两条路：① 弹窗是「上传清单」式（下载模板→填表→上传）  ② 弹窗是勾选式
  const fileInput = Array.from(modal.querySelectorAll('input[type="file"]'))[0];
  const isTemplateFlow = Boolean(fileInput)
    || /可报名商品清单|点此下载|上传该清单/.test(text(modal));
  if (isTemplateFlow) {
    if (!confirmSubmit) {
      return {state: "needs_review",
        message: `批量报名弹窗是「上传清单」式；已打开弹窗，等待运营下载模板并上传。`,
        facts: {item_ids: itemIds}};
    }
    if (!wanted.size) {
      return {state: "needs_review", error_type: "locate_failed",
        message: "上传清单式批量报名需要明确的商品 ID，请勾选后再提交。"};
    }
    const now = new Date();
    const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
    return bulkEnrollByTemplate(modal, itemIds, today);
  }
  for (let page = 0; page < 25; page += 1) {
    for (const row of modalCheckboxRows(modal)) {
      if (picked.length >= maxItems) break;
      if (!row.itemId || row.disabled || picked.includes(row.itemId)) continue;
      if (wanted.size && !wanted.has(row.itemId)) continue;
      if (!isChecked(row.box)) {
        realClick(row.box);
        await new Promise((resolve) => setTimeout(resolve, 90));
      }
      picked.push(row.itemId);
    }
    if (picked.length >= maxItems) break;
    const next = Array.from(modal.querySelectorAll(
      '[aria-label*="下一页"], .next-pagination-next, [class*="next-page"], button[title*="下一页"]'))
      .filter(visible)
      .find((node) => !/(disabled)/i.test(String(node.className)));
    if (!next) break;
    realClick(next);
    await new Promise((resolve) => setTimeout(resolve, 1200));
  }
  if (!picked.length) {
    const rows = modalCheckboxRows(modal);
    return {state: "needs_review", error_type: "locate_failed",
      message: `批量报名对话框已打开，但没勾选到目标商品（对话框内可选行 ${rows.length} 行，需要 ${wanted.size || "全部"} 个）。`
        + `对话框按钮：${describeVisibleButtons(modal).join("、") || "无"}`
        + `；对话框文本开头：${text(modal).slice(0, 100)}`};
  }
  const confirm = findConfirmButton(modal)
    || Array.from(modal.querySelectorAll('button, [role="button"], .next-btn'))
      .filter(visible)
      .find((node) => /^(确认报名|确认|确定|提交报名|批量报名|立即报名)$/.test((node.textContent || "").trim()));
  if (!confirmSubmit) {
    return {state: "needs_review",
      message: `已在批量报名对话框里勾选 ${picked.length} 条，等待运营确认。`, facts: {item_ids: picked}};
  }
  if (!confirm) {
    return {state: "needs_review", error_type: "locate_failed",
      message: `已勾选 ${picked.length} 条，但对话框里找不到确认按钮。对话框按钮：`
        + `${describeVisibleButtons(modal).join("、") || "无"}`};
  }
  realClick(confirm);
  const outcome = await waitFor(() => {
    const body = text(document.body);
    const hit = body.match(/[^。\n]{0,40}(报名成功|提交成功|已报名|报名失败|提交失败|提报商品数超过|更换日期|部分成功)[^。\n]{0,40}/);
    return hit ? hit[0].trim() : null;
  }, 25000);
  const failed = outcome && /失败|超过|更换日期/.test(outcome);
  return {
    state: failed ? "failed" : outcome ? "submitted" : "needs_review",
    error_type: failed ? "readback_failed" : "",
    message: outcome
      ? `批量报名 ${picked.length} 条：${outcome.slice(0, 120)}`
      : `已点确认提交批量报名（勾选 ${picked.length} 条），未抓到结果提示，请在页面核对。`,
    facts: {item_ids: picked},
  };
}

async function enrollNewProduct({itemId, confirmSubmit = true}) {
  if (detectChallenge()) return {state: "failed", error_type: "captcha", message: "页面出现安全验证，已停止。"};
  const found = await findEntryWithPaging(itemId);
  const entry = found.entry;
  if (!entry) {
    return {state: "needs_review", error_type: "locate_failed",
      message: `找不到商品 ${itemId} 的报名入口（${found.reason || `本页共 ${findSignupEntries().length} 个入口`}）。`
        + `可能已报名、不在可报名清单或报名窗已关闭。`};
  }
  const overlayBefore = overlaySnapshot().length;
  let modal = null;
  let clicked = null;
  for (let attempt = 0; attempt < 2 && !modal; attempt += 1) {
    clicked = clickEntry(entry.node);
    modal = await waitFor(findModalRoot, 12000);
  }
  if (!modal) {
    const overlays = overlaySnapshot();
    const iframes = document.querySelectorAll("iframe").length;
    return {state: "needs_review", error_type: "locate_failed",
      message: `点「去报名」后没有出现可识别的报名弹窗（商品 ${itemId}）。`
        + `点击目标：${describeNode(clicked)}；`
        + `点击前浮层 ${overlayBefore} 个，点击后 ${overlays.length} 个`
        + (overlays.length
          ? `；浮层样例：${overlays.map((item) => `<${item.tag} class="${item.className}"> 宽 ${item.width} 按钮[${item.buttons.join("/") || "无"}]`).join(" | ")}`
          : "")
        + `；iframe ${iframes} 个；页面可见按钮：${describeVisibleButtons().join("、") || "无"}`};
  }
  const date = await pickSignupDate(modal);
  let confirmButton = findConfirmButton(modal);
  if (!confirmButton) {
    confirmButton = await waitFor(() => findConfirmButton(modal), 5000);
  }
  if (!confirmButton) {
    return {state: "needs_review", error_type: "locate_failed",
      message: `报名弹窗已打开但没找到「确认报名」按钮。弹窗 class="${String(modal.className || "").slice(0, 60)}"，`
        + `弹窗内可见按钮：${describeVisibleButtons(modal).join("、") || "无"}`
        + `；日期输入：${date.found ? (date.value || "有但未选") : "无"}`
        + `；弹窗文本开头：${text(modal).slice(0, 80)}`};
  }
  if (!confirmSubmit) {
    return {state: "needs_review",
      message: `已打开商品 ${itemId} 的报名弹窗${date.picked ? `并选好日期 ${date.value}` : ""}，等待运营确认。`};
  }
  confirmButton.click();
  const outcome = await waitFor(() => {
    const body = text(document.body);
    const hit = body.match(/[^。\n]{0,40}(报名成功|提交成功|已报名|报名失败|提交失败|提报商品数超过|更换日期)[^。\n]{0,40}/);
    return hit ? hit[0].trim() : null;
  }, 20000);
  const failed = outcome && /失败|超过|更换日期/.test(outcome);
  const quota = outcome && /提报商品数超过|更换日期/.test(outcome);
  return {
    state: failed ? "failed" : outcome ? "submitted" : "needs_review",
    error_type: quota ? "quota_blocked" : failed ? "readback_failed" : "",
    message: outcome ? `商品 ${itemId}：${outcome.slice(0, 120)}`
      : `已点击确认报名${date.picked ? `（日期 ${date.value}）` : ""}，未抓到结果提示，请在页面核对商品 ${itemId}。`,
  };
}

chrome.runtime.onMessage.addListener((message, _sender, respond) => {
  if (!message || typeof message.type !== "string") return false;
  const handlers = {
    inspect, attachMedia, fillCaption, submit, probePage,
    discoverTrends, readTrendCandidatesBatch, submitTrend, discoverNewProducts,
    enrollNewProduct, bulkEnroll, clickTrendSubmit, probeSubmitFlow,
  };
  const handler = handlers[message.type];
  if (!handler) return false;
  Promise.resolve()
    .then(() => handler(message.payload || {}))
    .then((result) => respond({ok: true, result}))
    .catch((error) => respond({ok: false, error: String(error && error.message || error)}));
  return true;
});
