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
    export { detailCard, bind, imageSelection };
  `;
  const { test, detailCard, bind, imageSelection } = await import("data:text/javascript;base64,"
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
  console.log("缩略图与图墙双向联动、按勾选发布和按图位补图通过");
}

main().catch(error => { console.error(error.message, error.stack?.slice(-450)); process.exitCode = 1; });
