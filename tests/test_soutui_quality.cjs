const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

const source = fs.readFileSync(path.join(__dirname, "../product-page-extension/background.js"), "utf8");
const probe = source.slice(source.indexOf("function readSoutuiQuality("),
  source.indexOf("async function scanQualityBadges("));
const exactPicker = source.slice(source.indexOf("function exactSoutuiCards("),
  source.indexOf("async function runSoutuiVideo("));
const label = "疑似劣质 AI";
const prefix = "搜推abcdp1";

function scan({ ordered = true, toast = false, count = 4, order = [4, 2, 1, 3] } = {}) {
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
  for (const [i, n] of order.entries()) {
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

test("合并篇从倒序结果里按文件编号找足图片，排除其他图和带混淆文件名的图", () => {
  const cards = [
    {src: "foreign", name: "other-" + prefix + "-5.jpg"},
    {src: "six", name: prefix + "-6.jpg"},
    {src: "one", name: prefix + "-1.jpg"},
    {src: "duplicate", name: prefix + "-1.jpg"},
    {src: "two", name: "图片名称：" + prefix + "-2.png"},
    {src: "invalid-ext", name: prefix + "-3.jpg.mp4"},
    {src: "wrong-round", name: prefix + "s23-3.jpg"},
    {src: "out-of-range", name: prefix + "-7.jpg"},
  ];
  const hits = vm.runInNewContext(exactPicker + "\nexactSoutuiCards(cards, prefix, 6)", {cards, prefix});
  assert.deepEqual([...hits.keys()], [6, 1, 2]);
  assert.deepEqual([...hits.values()].map(row => row.src), ["six", "one", "two"]);
});

test("合并篇超过四张时仍按上传编号回传质量角标", () => {
  const quality = scan({count: 6, order: [6, 4, 2, 5, 3, 1]});
  assert.equal(quality.total, 6);
  assert.equal(quality.indexBasis, "upload");
  assert.deepEqual(quality.flagged.map(f => f.index), [6, 2, 5, 3, 1]);
});

async function runBeforeLink(readings, overrides = {}) {
  const events = [];
  const receipts = [];
  const clean = { total: 4, flagged: [], textHits: [] };
  const context = {
    form: "image", uploaded: true, confirm: true, captureApi: false, forceConfirm: false,
    requireExactImages: false, need: 6,
    skipLink: false, productId: "101", title: "标题", caption: "描述",
    tabId: 1, drawerFrameId: 2, config: {}, item: { rpa_id: "job" }, steps: [], calls: [], frameList: [],
    inspectQuality: () => { events.push("检查图片"); return readings.shift() || clean; },
    sleep: () => {}, record: (...step) => context.steps.push(step), snapShot: () => "截图",
    findTextIn: () => ({ x: 1, y: 2 }), press: () => events.push("取消"),
    report: (_, __, result) => receipts.push(result),
    fillField: (_, __, ___, label) => { events.push(label); return true; },
    enterLink: () => events.push("关联商品"), ...overrides,
  };
  const helpers = source.slice(source.indexOf("function hasQualityProblem("),
    source.indexOf("async function runSoutuiVideo("));
  const beforeLink = source.slice(source.indexOf("    if (requireExactImages && !uploaded)"),
    source.indexOf("    // ④ 关联商品（必填"));
  await vm.runInNewContext(helpers + "\n(async () => {" + beforeLink + "\nenterLink(); })()", context);
  return { events, receipts };
}

test("合并篇有图片未核对成功时在填写文案前停止", async () => {
  const events = [];
  for (const confirm of [false, true]) {
    await assert.rejects(runBeforeLink([], {
      requireExactImages: true, uploaded: false, confirm,
      fillField: () => events.push("填文案"),
      enterLink: () => events.push("关联商品"),
    }), /未能核对齐 6 张/);
  }
  assert.deepEqual(events, []);
});

test("图片角标延迟出现时也在填写文案和关联商品前停止并回传原图位", async () => {
  const quality = scan();
  const { events, receipts } = await runBeforeLink([null, quality]);
  assert.deepEqual(events, ["检查图片", "检查图片", "取消"]);
  assert.equal(receipts.length, 1);
  assert.equal(receipts[0].state, "needs_review");
  assert.equal(receipts[0].facts.submitted, false);
  assert.equal(receipts[0].facts.quality, quality);
});

test("填文案期间出现质量提示时跳过关联商品", async () => {
  const { events, receipts } = await runBeforeLink([null, null, null, scan({toast: true})]);
  assert.deepEqual(events, ["检查图片", "检查图片", "检查图片", "标题", "内容描述", "检查图片", "取消"]);
  assert.match(receipts[0].message, /关联商品前/);
});

test("无质量提示的图文继续，视频与自检不进入提前拦截", async () => {
  const normal = await runBeforeLink([]);
  assert.equal(normal.events.at(-1), "关联商品");
  assert.equal(normal.receipts.length, 0);
  for (const options of [{form: "video"}, {confirm: false}, {forceConfirm: true}, {captureApi: true}]) {
    const { events, receipts } = await runBeforeLink([scan()], options);
    assert.deepEqual(events, ["标题", "内容描述", "关联商品"]);
    assert.equal(receipts.length, 0);
  }
});
