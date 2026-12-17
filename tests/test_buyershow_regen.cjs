// 直接绑定看板的渲染和点击逻辑，拦截确认框和网络请求。
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

async function main() {
  const web = path.join(__dirname, "../web/js");
  const ui = pathToFileURL(path.join(web, "ui.js")).href;
  const source = fs.readFileSync(path.join(web, "views/buyershow.js"), "utf8");
  const code = `
    import {chip, esc, fmt, notice, table} from ${JSON.stringify(ui)};
    export const test = { ws: {}, notices: [] };
    const guard = (_, fn) => test.click = fn, ws = test.ws;
    const confirmAction = message => (test.message = message, true);
    const toast = msg => test.notices.push(msg);
    ${source.slice(source.indexOf("const view ="))}
    export { detailCard, bind, imageSelection, view };
  `;
  const { test, detailCard, bind, imageSelection, view } = await import("data:text/javascript;base64,"
    + Buffer.from(code).toString("base64"));
  const run = { run_id: "bs", provider: "jimeng" };
  const post = { run_id: "bs", product_id: "101", idx: 1, status: "generated", publish: "pending",
    image_keys: [1, 2, 3, 4], image_urls: ["1.jpg", "2.jpg", "3.jpg", "4.jpg"],
    soutui_status: "failed", soutui_detail: { images: { 2: "疑似劣质 AI", 3: "疑似劣质AI" } } };
  const detail = { run, posts: [post], summary: {} };
  const html = detailCard(detail);
  const original = "/api/buyershow/image?key=local%3A1.jpg";
  const preview = detailCard({ run, posts: [{ ...post, image_urls: [original] }] });
  assert.ok(preview.includes(`data-bs-preview="${original}"`));
  assert.ok(preview.includes(`src="${original}&amp;thumb=1"`));
  assert.ok(!preview.includes(`href="${original}"`));
  assert.deepEqual([...html.matchAll(/data-bs-preview="([^"]+)"/g)].map(m => m[1]), post.image_urls);
  const boxes = [...html.matchAll(/<input [^>]*data-bs-(thumb|img)\b[^>]*>/g)].map(([tag, type]) => ({
    type, checked: /\bchecked\b/.test(tag), dataset: { key: "101:1", i: tag.match(/data-i="(\d)"/)[1] },
    addEventListener(name, handler) { this[name] = handler; },
  }));
  const wall = boxes.filter(b => b.type === "img");
  assert.deepEqual(boxes.map(b => b.checked), [true, false, false, true, true, false, false, true]);
  assert.ok(html.includes("补图 2 张"));
  const button = { dataset: { id: "bs", pid: "101", idx: "1", provider: "jimeng", revision: "" } };
  const root = {
    querySelector: selector => selector.includes("bs-regen") ? button : null,
    querySelectorAll(selector) {
      if (selector.includes("data-bs-thumb")) return boxes;
      if (selector.includes("data-bs-img")) return wall;
      if (selector.includes("data-i=")) return boxes.filter(b => selector.includes('data-i="' + b.dataset.i + '"'));
      return [];
    },
  };
  bind(root, { reload() {} }, { detail });
  let request;
  test.ws.buyershowRegenerate = body => (request = body);
  await test.click("bs-regen", button.dataset);
  assert.equal(request, undefined);
  assert.match(test.notices.pop(), /重启中台/);
  post.replace_indices = [];
  await test.click("bs-regen", button.dataset);
  assert.deepEqual(request.replace_indices, [1, 2]);
  assert.match(test.message, /保留第 1、4 张，只重出第 2、3 张/);
  boxes[1].checked = true;
  boxes[1].change();
  assert.ok(wall[1].checked);
  assert.equal(button.textContent, "补图 1 张");
  test.ws.buyershowSoutuiImage = body => (request = body);
  await test.click("bs-soutui-image", button.dataset);
  assert.deepEqual(request.picks, [0, 1, 3]);
  await test.click("bs-regen", button.dataset);
  assert.deepEqual(request.replace_indices, [2]);
  wall[0].checked = false;
  wall[0].change();
  assert.ok(!boxes[0].checked);
  assert.deepEqual(imageSelection(post).keep, [1, 3]);
  assert.deepEqual(imageSelection({ ...post, run_id: "other" }).keep, [0, 3]);
  assert.deepEqual(imageSelection({ ...post, image_revision: "next", soutui_detail: {} }).keep, [0, 1, 2, 3]);
  const failed = { ...post, status: "failed", replace_indices: [1, 2] };
  const failedDetail = { run, posts: [failed], summary: {} };
  assert.match(detailCard(failedDetail), /重试补图 2 张/);
  bind(root, { reload() {} }, { detail: failedDetail });
  test.ws.buyershowRetry = body => {
    request = body;
    return { retried_posts: 0, failed: [{ product_id: "101", error: "没有完整参考图" }] };
  };
  await test.click("bs-retry", { id: "bs", pid: "101", idx: "1" });
  assert.deepEqual(request, { run_id: "bs", products: ["101"], idx: 1, collect: true });
  assert.match(test.message, /只重试第 2、3 张/);
  assert.match(test.notices.pop(), /没有完整参考图/);
  await test.click("bs-retry", { id: "bs" });
  assert.deepEqual(request, { run_id: "bs", collect: true });

  const flags = Object.fromEntries([1, 2, 3, 4].map(i => [i, "疑似劣质 AI"]));
  const sourcePost = (idx, keep) => ({ ...post, product_id: "707", idx, image_revision: `rev-${idx}`,
    soutui_detail: { images: Object.fromEntries(Object.entries(flags).filter(([i]) => !keep.includes(Number(i)))) } });
  const first = sourcePost(5, [2]);
  const second = sourcePost(8, [1, 4]);
  const noPhotos = sourcePost(4, []);
  const mergeDetail = { run, posts: [second, noPhotos, first], summary: {} };
  const selected = mergeDetail.posts.map(row => ({ dataset: { pid: row.product_id, idx: String(row.idx) },
    checked: true, addEventListener() {} }));
  let reloaded = 0;
  const mergeRoot = {
    querySelector: selector => selector === "#bs-link-product" ? { value: "999" } : null,
    querySelectorAll: selector => selector.startsWith("input[data-bs-pick]") ? selected.filter(box => box.checked) : [],
  };
  bind(mergeRoot, { reload() { reloaded += 1; } }, { detail: mergeDetail });
  test.ws.buyershowSoutuiMerge = body => (request = body, { idx: 9, count: 3 });
  selected[0].dataset.pid = "999";
  request = undefined;
  await test.click("bs-soutui-merge", {});
  assert.equal(request, undefined);
  assert.match(test.notices.pop(), /同一商品/);
  selected[0].dataset.pid = "707";
  view.picks["707:5"] = { ...imageSelection(first), keep: [0, 1] };
  await test.click("bs-soutui-merge", {});
  assert.equal(request, undefined);
  assert.match(test.notices.pop(), /劣质 AI/);
  delete view.picks["707:5"];
  view.soutuiFilter = "failed";
  await test.click("bs-soutui-merge", {});
  assert.deepEqual(request, { run_id: "bs", product_id: "707", sources: [
    { idx: 5, picks: [2], image_revision: "rev-5" },
    { idx: 8, picks: [1, 4], image_revision: "rev-8" },
  ] });
  assert.match(test.message, /第 5 篇第 2 张.*第 8 篇第 1、4 张.*文案取第 5 篇/);
  assert.equal(reloaded, 1);
  assert.equal(view.soutuiFilter, "");

  const combined = { ...first, idx: 9, publish: "soutui_only", soutui_status: "",
    image_urls: ["1.jpg", "2.jpg", "3.jpg", "4.jpg", "5.jpg"],
    soutui_sources: [{ idx: 5, image_number: 2 }, { idx: 8, image_number: 1 }] };
  const combinedDetail = { run, posts: [combined], summary: {} };
  const combinedHtml = detailCard(combinedDetail);
  assert.match(combinedHtml, /合并篇 9/);
  assert.match(combinedHtml, /来源 第 5 篇第 2 张、第 8 篇第 1 张/);
  assert.doesNotMatch(combinedHtml, /data-act="bs-(?:regen|guanghe|video|mark)"/);
  bind(mergeRoot, { reload() {} }, { detail: combinedDetail });
  await test.click("bs-soutui-image", { id: "bs", pid: "707", idx: "9", dry: "1" });
  assert.match(test.message, /合并篇 9，5 张图/);
  assert.deepEqual(request, { run_id: "bs", product_id: "707", idx: 9, dry_run: true,
    link_product_id: "", picks: [0, 1, 2, 3, 4] });

  const { modal, confirmAction } = await import(ui);
  const confirm = { dataset: { answer: "1" }, addEventListener(_, callback) { this.click = callback; } };
  const modalRoot = { querySelector: () => ({ classList: { toggle() {} } }),
    querySelectorAll: () => [confirm] };
  const elements = { modal: modalRoot, "modal-title": {}, "modal-foot": {},
    "modal-body": { closest: () => modalRoot } };
  globalThis.document = { getElementById: id => elements[id] };
  const cancelled = confirmAction("重排？");
  modal.close();
  assert.equal(await cancelled, false);
  const accepted = confirmAction("重排？");
  confirm.click();
  assert.equal(await accepted, true);
  console.log("缩略图与图墙双向联动、按勾选发布、按图位补图及跨篇合并通过");
}

main().catch(error => { console.error(error.message, error.stack?.slice(-450)); process.exitCode = 1; });
