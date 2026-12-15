// 使用看板实际渲染函数做离线验证，不触发网络和发布。
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

async function main() {
  const web = path.join(__dirname, "../web");
  const url = (file) => pathToFileURL(path.join(web, file)).href;
  const source = fs.readFileSync(path.join(web, "js/views/buyershow.js"), "utf8")
    .replace('"../api.js"', JSON.stringify(url("js/api.js")))
    .replace('"../ui.js"', JSON.stringify(url("js/ui.js")));
  const { detailCard } = await import("data:text/javascript;base64,"
    + Buffer.from(source + "\nexport { detailCard };").toString("base64"));
  const label = "疑似劣质 AI";
  const post = { product_id: "101", idx: 1, status: "generated", publish: "pending",
    title: "测试商品", image_keys: [1, 2, 3, 4],
    image_urls: [1, 2, 3, 4].map(i => "image" + i + ".jpg"), soutui_status: "failed",
    soutui_detail: { reason: "第 1、3、4 张" + label, images: { 1: label, 3: label, 4: label } } };
  const render = (...posts) => detailCard({ posts, run: { run_id: "示例批次" },
    summary: { line: "买家秀 · 出图 2/2 篇" } });
  const html = render(post);
  assert.ok(html.includes(post.soutui_detail.reason));
  assert.equal(html.match(/class="bs-flagged"/g).length, 3);
  assert.equal(html.match(/搜推 · 疑似劣质 AI/g).length, 3);
  assert.ok(!html.includes("第2张 · 搜推"));
  assert.ok(!render({ ...post, soutui_status: "published" }).includes(label));
  const other = { ...post, idx: 2, soutui_detail: { reason: "浏览器调试通道被占用，未能连接搜推发布页" } };
  assert.ok(!render(other).includes("bs-flagged"));
  assert.ok(render({ ...post, soutui_detail: { reason: "<script>" } }).includes("&lt;script&gt;"));
  if (process.argv[2]) {
    fs.writeFileSync(process.argv[2], '<meta charset="utf-8"><link rel="stylesheet" href="'
      + url("css/style.css") + '">' + render(post, other));
  }
  console.log("搜推失败明细、单图标记与成功清除通过");
}

main().catch(error => { console.error(error.message, error.stack?.slice(-500)); process.exitCode = 1; });
