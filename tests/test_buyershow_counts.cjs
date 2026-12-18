// 临时验收：生图中心「商品ID + 套数」解析（含 ID*3 / ID 3 显式写法）+ 预览文案 + 批次统计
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
  const mod = await import("data:text/javascript;base64," + Buffer.from(source
    + "\nexport { parseProducts, parsePreviewText, parseCounts, totalPostsOf, countLabelOf };"
  ).toString("base64"));
  const { parseProducts, parsePreviewText, totalPostsOf, countLabelOf } = mod;

  // 1) 显式写法
  assert.deepEqual(parseProducts("1068905091417*3")[0], { product_id: "1068905091417", image: "", count: 3 });
  assert.deepEqual(parseProducts("1068905091417×3")[0].count, 3);
  assert.deepEqual(parseProducts("1068905091417=3")[0].count, 3);
  // 2) 空格/制表符写法仍然认
  assert.deepEqual(parseProducts("1097022831204 3")[0].count, 3);
  assert.deepEqual(parseProducts("1097022831204\t3")[0].count, 3);
  // 3) 带主图地址
  const withImg = parseProducts("1082163925154*2 https://img.alicdn.com/a.jpg")[0];
  assert.equal(withImg.image, "https://img.alicdn.com/a.jpg");
  assert.equal(withImg.count, 2);
  // 4) 不写套数 = 0（交给默认套数）
  assert.equal(parseProducts("1097022831204")[0].count, 0);
  // 5) 一行多个商品，套数各跟各的
  const multi = parseProducts("1097022831204*3, 1097022831206 2, 1097022831208");
  assert.deepEqual(multi.map((r) => [r.product_id, r.count]), [
    ["1097022831204", 3], ["1097022831206", 2], ["1097022831208", 0]]);
  // 6) 主图地址里的数字不能被当套数
  const urlDigits = parseProducts("1097022831204 https://img.alicdn.com/imgextra/1234567890.jpg")[0];
  assert.equal(urlDigits.count, 0);
  assert.equal(urlDigits.image, "https://img.alicdn.com/imgextra/1234567890.jpg");
  // 7) 预览文案把「行内 / 默认」讲清楚
  const preview = parsePreviewText(parseProducts("1097022831204*3\n1082163925154"), 4);
  assert.ok(preview.includes("1097022831204→3 套（行内写的）"), preview);
  assert.ok(preview.includes("1082163925154→4 套（用默认套数）"), preview);
  assert.ok(preview.includes("共 2 个商品 · 7 篇 · 28 张图"), preview);
  assert.ok(parsePreviewText([], 4).includes("还没识别到商品 ID"));
  // 8) 批次统计：套数不一致要列出来，总篇数按各自套数求和
  const run = { product_ids: '["1097022831204","1082163925154"]', count: 4,
    counts: '{"1097022831204":3}' };
  assert.equal(totalPostsOf(run), 7);
  assert.equal(countLabelOf(run), "1097022831204×3 1082163925154×4");
  const same = { product_ids: '["1","2"]', count: 2, counts: "" };
  assert.equal(totalPostsOf(same), 4);
  assert.equal(countLabelOf(same), "2 套");

  console.log("生图中心套数解析 12 项断言全部通过");
})().catch((error) => { console.error(error); process.exit(1); });
