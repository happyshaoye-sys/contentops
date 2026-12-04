"use strict";

// 商品详情页取图：自包含函数，Chrome 会序列化后在页面 MAIN 世界执行。
export function collectProductPage(doc = document, loc = location, page = globalThis) {
  const nodes = (selector, root = doc) => Array.from(root.querySelectorAll(selector));
  const idFromUrl = (value) => {
    try {
      const url = new URL(value, loc.href);
      const ids = url.searchParams.getAll("id");
      return ["https://item.taobao.com", "https://detail.tmall.com"].includes(url.origin) &&
        url.pathname === "/item.htm" && !url.username && !url.password &&
        ids.length === 1 && /^[0-9]{6,20}$/.test(ids[0]) ? ids[0] : "";
    } catch { return ""; }
  };
  const locationId = idFromUrl(loc.href);
  if (!locationId) return {state: "invalid", error: "当前页面不是可读取的淘宝或天猫商品详情页。"};
  const text = (doc.body?.innerText || "").slice(0, 8000);
  const isVisible = (node) => node.getClientRects().length > 0 &&
    !["hidden", "collapse"].includes(doc.defaultView?.getComputedStyle(node).visibility);
  const visible = (selector) => nodes(selector).some(isVisible);
  if (visible('#baxia-dialog-content, #nc_1_wrapper, [id*="captcha"], [class*="Captcha"]') ||
      /滑动验证|拖动滑块|完成安全验证|请完成验证|访问验证|验证码验证/.test(text)) {
    return {state: "blocked", error: "商品页需要安全验证，已保留标签页。请在浏览器完成验证后重试。"};
  }
  if (visible('#login, #login-form, iframe[src*="login.taobao.com"]') ||
      (/请先登录|登录后查看商品|登录后查看更多/.test(text) && !nodes('#J_ImgBooth, .tb-gallery, [class*="PicGallery"], [class*="picGallery"]').length)) {
    return {state: "blocked", error: "商品页需要登录，已保留标签页。请在浏览器登录后重试。"};
  }
  if (/宝贝已下架|商品已下架|宝贝不存在|商品不存在|商品已失效|商品无法查看|您查看的商品找不到了/.test(text)) {
    return {state: "invalid", error: "商品已下架或无法查看，未抓取其他商品的图片。"};
  }

  const identityIds = new Set();
  for (const node of nodes('link[rel="canonical"], meta[property="og:url"]')) {
    const id = idFromUrl(node.getAttribute("href") || node.getAttribute("content"));
    if (id) identityIds.add(id);
  }
  for (const node of nodes('input[name="item_id"], input[name="num_iid"], meta[name="item-id"]')) {
    const id = node.value || node.getAttribute("content");
    if (/^[0-9]{6,20}$/.test(String(id || ""))) identityIds.add(String(id));
  }

  const itemRecords = [];
  const visited = new Set();
  const wrappers = ["data", "item", "itemDO", "itemInfo", "itemInfoModel", "globalData", "root", "loaderData", "serverData", "appContext"];
  const inspect = (value, depth = 0, itemContext = false) => {
    if (!value || typeof value !== "object" || visited.has(value) || depth > 6 || visited.size >= 120) return;
    visited.add(value);
    const rawId = value.itemId ?? value.item_id ?? value.num_iid ?? value.productID ?? (itemContext ? value.id : undefined);
    const id = String(rawId ?? "");
    if (/^[0-9]{6,20}$/.test(id)) {
      identityIds.add(id);
      itemRecords.push({id, value});
    }
    for (const key of wrappers) inspect(value[key], depth + 1, ["item", "itemDO", "itemInfo", "itemInfoModel"].includes(key));
  };
  for (const key of ["g_config", "__INIT_DATA__", "__INITIAL_STATE__", "__ICE_APP_CONTEXT__", "__NEXT_DATA__", "_DATA_Detail"]) inspect(page[key]);
  for (const script of nodes('script[type="application/ld+json"], script#__NEXT_DATA__')) {
    try {
      const data = JSON.parse((script.textContent || "").slice(0, 2_000_000));
      for (const value of Array.isArray(data) ? data : [data]) {
        if (value?.["@type"] === "Product" || script.id === "__NEXT_DATA__") inspect(value);
      }
    } catch { /* 页面脚本仅作数据来源，不执行。 */ }
  }
  if ([...identityIds].some(id => id !== locationId)) {
    return {state: "invalid", error: "页面实际商品 ID 与打开的商品不一致，已停止取图。"};
  }
  const hasPageId = identityIds.has(locationId);
  const excluded = '[class*="recommend"], [class*="Recommend"], [class*="sku"], [class*="Sku"], [class*="avatar"], [class*="Avatar"]';
  const titleSelector = '#J_Title h1, #J_Title h3, .tb-main-title, [class*="ItemTitle"], [class^="mainTitle--"], [class*=" mainTitle--"], [data-role="item-title"]';
  const renderedTitle = nodes(titleSelector)
    .find(node => isVisible(node) && !node.closest(excluded) && node.textContent?.trim())?.textContent.trim();
  const normalize = (value) => {
    if (typeof value !== "string") return "";
    try {
      const url = new URL(value.startsWith("//") ? "https:" + value : value, loc.href);
      if (url.protocol === "http:") url.protocol = "https:";
      if (url.protocol !== "https:" || url.username || url.password || (url.port && url.port !== "443") ||
          !["alicdn.com", "taobaocdn.com", "taobao.net", "tbcdn.cn", "tmall.com"].some(host => url.hostname === host || url.hostname.endsWith("." + host)) ||
          /(?:avatar|placeholder|qrcode|sprite|\/logo[/.])/i.test(url.pathname)) return "";
      url.pathname = url.pathname.replace(/(\.(?:jpe?g|png|webp))_.+$/i, "$1");
      url.hash = "";
      return url.href;
    } catch { return ""; }
  };
  const main = [], details = [], seen = new Set();
  const add = (target, value) => {
    if (target.length >= (target === main ? 10 : 15)) return;
    const url = normalize(value);
    if (url && !seen.has(url)) { seen.add(url); target.push(url); }
  };
  const fromValues = (target, value, depth = 0) => {
    if (depth > 3) return;
    if (typeof value === "string") add(target, value);
    else if (Array.isArray(value)) value.slice(0, 30).forEach(entry => fromValues(target, entry, depth + 1));
    else if (value && typeof value === "object") {
      for (const key of ["url", "imageUrl", "picUrl", "src", "image", "images", "item_img"]) {
        if (value[key]) fromValues(target, value[key], depth + 1);
      }
    }
  };
  let title = "";
  for (const {id, value} of itemRecords) {
    if (id !== locationId) continue;
    title ||= typeof value.title === "string" ? value.title : "";
    for (const key of ["images", "imageUrls", "itemImages", "itemImgs", "item_imgs", "pics", "picUrl", "pic_url", "mainPic", "mainImage", "image"]) fromValues(main, value[key]);
    for (const key of ["detailImages", "detail_images", "descImages", "descriptionImages"]) fromValues(details, value[key]);
  }
  const fromImages = (target, selector, root = doc, visibleOnly = false) => {
    for (const image of nodes(selector, root)) {
      if (image.closest(excluded) || (visibleOnly && !isVisible(image))) continue;
      const source = ["data-ks-lazyload", "data-src", "data-original", "data-lazy-src", "src"]
        .map(key => image.getAttribute(key)).find(value => value && !value.startsWith("data:"));
      add(target, source || image.currentSrc);
    }
  };
  const gallerySelector = '#J_ImgBooth, #J_UlThumb img, .tb-gallery img, [class*="PicGallery"] img, [class*="picGallery"] img, [class*="MainPic"] img, [class*="mainPic"] img, [data-role="item-gallery"] img';
  fromImages(main, gallerySelector, doc, !hasPageId);
  if (!hasPageId && (!renderedTitle || !main.length)) {
    return {state: "pending", error: "商品页尚未显示可核对的商品 ID，或完整的商品标题和主图。"};
  }
  const detailSelector = '#description img, #J_DivItemDesc img, [class*="descV8"] img, [class*="DescV8"] img, [class*="itemDesc"] img, [class*="ItemDesc"] img, [data-role="item-description"] img';
  fromImages(details, detailSelector);
  for (const frame of nodes('#description iframe, #J_DivItemDesc iframe')) {
    try { if (frame.contentDocument) fromImages(details, "img", frame.contentDocument); } catch { /* 跨域 frame。 */ }
  }
  // 标题：内嵌数据、渲染标题、og:title、页面 title 都收集，挑最像商品标题的那个
  // （淘宝页上还有「用户评价·1」这类模块标题，短标题会被误当商品名）
  const ogTitle = doc.querySelector('meta[property="og:title"]')?.getAttribute("content") || "";
  const candidates = [title, renderedTitle, ogTitle, doc.title]
    .map(value => String(value || "").trim())
    .filter(Boolean);
  const finalTitle = candidates.find(value => value.length >= 12)
    || candidates.sort((left, right) => right.length - left.length)[0]
    || "";
  if (!main.length && !details.length) return {state: "pending", error: "商品页尚未加载出该商品主图或详情图。"};
  return {state: "ready", result: {product_id: locationId, page_url: loc.href,
    title: finalTitle.slice(0, 160), main_images: main, detail_images: details}};
}
