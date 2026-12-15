const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

const source = fs.readFileSync(path.join(__dirname, "../product-page-extension/background.js"), "utf8");
const probe = source.slice(source.indexOf("function readSoutuiQuality("),
  source.indexOf("async function scanQualityBadges("));
const label = "疑似劣质 AI";
const prefix = "搜推abcdp1";

function scan({ ordered = true, toast = false, count = 4 } = {}) {
  const nodes = [];
  function add(innerText, left, top, width, height, props = {}) {
    nodes.push({ innerText, children: [], childNodes: [], backgroundImage: "none",
      getBoundingClientRect: () => ({ left, top, width, height, right: left + width, bottom: top + height }),
      ...props });
  }
  add("", 40, 100, 300, 500, { src: "preview.jpg" });
  add("", 440, 170, 120, 120, { src: "product.jpg" });
  add("添加图片 *", 440, 350, 85, 22);
  add("添加标题", 440, 690, 85, 22);
  const picker = [];
  for (const [i, n] of [4, 2, 1, 3].entries()) {
    const left = 440 + 200 * i;
    const src = "//img.test/photo" + n + ".jpg";
    picker.push({ src: src + "_100x100.jpg", name: prefix + "-" + n + ".jpg" });
    add("", left, 400, 180, 240, i % 2 ? { src } : { backgroundImage: 'url("' + src + '")' });
    if (!toast && i !== 1) add(label, left + 6, 600, 168, 28);
  }
  if (toast) add("请删除或修改疑似劣质AI图片后再提交", 595, 40, 410, 50);
  else add(label.repeat(3), 440, 400, 800, 240);
  const document = { body: { innerText: nodes.map(n => n.innerText).join(" ") },
    querySelectorAll: () => nodes };
  const context = { document, getComputedStyle: n => n, prefix, picker: ordered ? picker : [], count };
  return JSON.parse(JSON.stringify(vm.runInNewContext(probe + "\nreadSoutuiQuality(prefix,picker,count)", context)));
}

test("排除预览与商品，识别背景图及逐图角标，按图片空间文件名还原乱序", () => {
  const quality = scan();
  assert.equal(quality.total, 4);
  assert.equal(quality.indexBasis, "upload");
  assert.deepEqual(quality.flagged.map(f => f.index), [4, 1, 3]);
});
test("未匹配文件名或数量不符只给出发布页图号", () => {
  for (const quality of [scan({ordered: false}), scan({count: 3})]) {
    assert.equal(quality.indexBasis, "drawer");
    assert.deepEqual(quality.flagged.map(f => f.index), [1, 3, 4]);
  }
});
test("只出现整篇提示时不推测具体图号", () => {
  const quality = scan({toast: true});
  assert.equal(quality.flagged.length, 0);
  assert.ok(quality.textHits.includes("疑似劣质AI"));
});
