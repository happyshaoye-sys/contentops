"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {collectProductPage} = require("../product-page-extension/extractor.js");
const {registerProductMessages} = require("../product-page-extension/background.js");
const {readWorkbenchShop, identifyActiveShop} = require("../product-page-extension/sidepanel.js");
const manifest = require("../product-page-extension/manifest.json");

const productId = "979734579639";
const otherId = "979734579638";
const itemUrl = (id = productId) => `https://detail.tmall.com/item.htm?id=${id}`;
const imageUrl = (name) => `https://img.alicdn.com/${name}.jpg`;
const titleSelector = '[class^="mainTitle--"]';
const gallerySelector = '[class*="mainPic"] img';
const detailSelector = '[class*="descV8"] img';

function element({attributes = {}, text = "", visible = true, excluded = false} = {}) {
  return {
    getAttribute: key => attributes[key] ?? null,
    getClientRects: () => visible ? [{}] : [],
    closest: () => excluded ? {} : null,
    textContent: text,
  };
}

function image(name, options) {
  return element({attributes: {src: imageUrl(name)}, ...options});
}

function productPage(overrides = {}) {
  return {
    [titleSelector]: [element({text: " 羊毛双面呢大衣 "})],
    [gallerySelector]: [image("coat-front")],
    [detailSelector]: [image("coat-detail")],
    ...overrides,
  };
}

function collect(matches, {href = itemUrl(), bodyText = "", page = {}} = {}) {
  const doc = {
    title: "天猫商品详情",
    body: {innerText: bodyText},
    querySelectorAll: (selector) => selector.split(",").flatMap(key => matches[key.trim()] || []),
    querySelector(selector) { return this.querySelectorAll(selector)[0]; },
  };
  return collectProductPage(doc, {href}, page);
}

test("collects a rendered product page without an embedded ID", () => {
  const response = collect(productPage());
  assert.deepEqual(response, {state: "ready", result: {
    product_id: productId,
    page_url: itemUrl(),
    title: "羊毛双面呢大衣",
    main_images: [imageUrl("coat-front")],
    detail_images: [imageUrl("coat-detail")],
  }});
});

test("the URL alone, hidden titles, and unqualified gallery images do not identify the product", () => {
  assert.equal(collect({}).state, "pending");
  assert.equal(collect(productPage({[titleSelector]: []})).state, "pending");
  assert.equal(collect(productPage({[titleSelector]: [element({text: "大衣", visible: false})]})).state, "pending");
  assert.equal(collect(productPage({[gallerySelector]: [
    image("placeholder"), image("hidden", {visible: false}), image("recommendation", {excluded: true}),
  ]})).state, "pending");
});

test("login, security checks, and unavailable items stop collection", () => {
  const login = productPage({"#login-form": [element()]});
  const captcha = productPage({"#baxia-dialog-content": [element()]});
  assert.equal(collect(login).state, "blocked");
  assert.equal(collect(captcha).state, "blocked");
  assert.equal(collect(productPage(), {bodyText: "商品已下架"}).state, "invalid");
  assert.equal(collect(productPage(), {href: "https://login.taobao.com/"}).state, "invalid");
});

test("conflicting product IDs and ambiguous URLs stop collection", () => {
  const mismatch = productPage({'meta[property="og:url"]': [element({attributes: {content: itemUrl(otherId)}})]});
  assert.equal(collect(mismatch).state, "invalid");
  assert.equal(collect(productPage(), {page: {__INIT_DATA__: {item: {itemId: otherId}}}}).state, "invalid");
  assert.equal(collect(productPage(), {href: itemUrl() + "&id=" + otherId}).state, "invalid");
});

test("a matching explicit ID still supports details without a main gallery", () => {
  const response = collect({[detailSelector]: [image("coat-detail")]}, {
    page: {__INIT_DATA__: {item: {itemId: productId, title: "羊毛双面呢大衣"}}},
  });
  assert.equal(response.state, "ready");
  assert.deepEqual(response.result.main_images, []);
  assert.deepEqual(response.result.detail_images, [imageUrl("coat-detail")]);
});

test("returns only the supported number of images and excludes other products", () => {
  const gallery = Array.from({length: 13}, (_, i) => image(`main-${i}`));
  const detail = Array.from({length: 18}, (_, i) => image(`detail-${i}`));
  const response = collect(productPage({
    [gallerySelector]: [image("other-product", {excluded: true}), ...gallery],
    [detailSelector]: [image("main-0"), ...detail],
  }));
  assert.equal(response.state, "ready");
  assert.deepEqual(response.result.main_images, Array.from({length: 10}, (_, i) => imageUrl(`main-${i}`)));
  assert.deepEqual(response.result.detail_images, Array.from({length: 15}, (_, i) => imageUrl(`detail-${i}`)));
});

test("the workbench receives the installed manifest version", () => {
  let listener;
  registerProductMessages({runtime: {
    id: "extension",
    getManifest: () => manifest,
    onMessage: {addListener: callback => { listener = callback; }},
  }});
  let response;
  listener({source: "content-workbench", type: "CONTENT_BROWSER_PING", request_id: "test-ping"}, {
    id: "extension", frameId: 0, tab: {id: 1}, url: "http://127.0.0.1:18765/",
  }, value => { response = value; });
  assert.deepEqual(response, {ok: true, result: {version: manifest.version}});
});

test("reads the platform shop ID without using the account ID", () => {
  const page = {
    location: {origin: "https://qn.taobao.com"},
    QN_WORKBENCH_CFG: {user: {userid: "12345678"}, shopInfo: {shopId: 183654511, shopName: " 集团店 "}},
  };
  assert.deepEqual(readWorkbenchShop(page), {shopId: "183654511", shopName: "集团店"});
  assert.equal(readWorkbenchShop({...page, location: {origin: "https://item.taobao.com"}}), null);
  assert.equal(readWorkbenchShop({...page, QN_WORKBENCH_CFG: {shopInfo: page.QN_WORKBENCH_CFG.shopInfo}}), null);
  page.QN_WORKBENCH_CFG.shopInfo.shopId = "";
  assert.equal(readWorkbenchShop(page), null);
});

test("checks the live workbench tab and discards results after a tab switch", async () => {
  const tab = {id: 9, url: "https://qn.taobao.com/home.htm", status: "complete"};
  let active = tab;
  let switchTo;
  let result = {shopId: "183654511", shopName: "集团店"};
  const api = {
    tabs: {query: query => {
      assert.deepEqual(query, {active: true, windowId: 7});
      return [active];
    }},
    scripting: {executeScript: options => {
      assert.deepEqual(options, {target: {tabId: 9}, world: "MAIN", func: readWorkbenchShop});
      if (switchTo) active = switchTo;
      return [{frameId: 0, result}];
    }},
  };
  assert.equal((await identifyActiveShop(api, 7)).state, "matched");
  result = {shopId: "183654512", shopName: "其他店"};
  assert.equal((await identifyActiveShop(api, 7)).state, "different");
  result = null;
  assert.equal((await identifyActiveShop(api, 7)).state, "unverified");
  switchTo = {id: 10, url: "https://creator.guanghe.taobao.com/", status: "complete"};
  assert.equal((await identifyActiveShop(api, 7)).state, "loading");
  assert.equal((await identifyActiveShop(api, 7)).state, "open-workbench");
});
