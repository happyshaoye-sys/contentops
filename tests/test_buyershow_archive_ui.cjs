// 临时验收：批次详情页能渲染出「归档」按钮 / 已归档标记 / 恢复按钮
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

(async () => {
  const web = path.join(__dirname, "../web");
  const url = (file) => pathToFileURL(path.join(web, file)).href;
  const source = fs.readFileSync(path.join(web, "js/views/buyershow.js"), "utf8")
    .replace('"../api.js"', JSON.stringify(url("js/api.js")))
    .replace('"../ui.js"', JSON.stringify(url("js/ui.js")));
  const { detailCard } = await import("data:text/javascript;base64," + Buffer.from(
    source + "\nexport { detailCard };").toString("base64"));
  const post = { run_id: "bs-1", product_id: "1070227229324", idx: 1, status: "generated",
    publish: "pending", soutui_status: "slot_full", image_keys: [], image_urls: [],
    soutui_detail: { reason: "坑位已满" } };
  const render = (posts) => detailCard({ run: { run_id: "bs-1", provider: "jimeng" },
    items: [], posts, summary: { line: "示例" } });
  const html = render([post]);
  assert.ok(html.includes('data-act="bs-batch-archive"'), "批次详情里没有归档按钮");
  assert.ok(html.includes("标记为不再处理（归档）"));
  const archived = render([{ ...post, archived_at: "2026-12-18T00:00:00+00:00" }]);
  assert.ok(archived.includes("已归档（不再处理）"), "已归档的篇没标出来");
  assert.ok(archived.includes('data-act="bs-unarchive"'), "已归档的篇没有恢复按钮");
  assert.ok(archived.includes("已归档 1 篇"), "头部没显示已归档计数");
  console.log("批次详情页归档相关渲染 5 项断言通过");
})().catch((error) => { console.error(error); process.exit(1); });
