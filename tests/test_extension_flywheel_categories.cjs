"use strict";

// 「拉素材分类」改成走 mtop 整表翻页之后（2026-12-21）的用例：
//   config 给出 code↔中文分类名 → item.list 每行自带 itemCateList + 坑位 → 本地翻页归类。
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = readFileSync(path.join(__dirname, "../product-page-extension/background.js"), "utf8");
const block = source.slice(
  source.indexOf("const FLYWHEEL_SLOTS_API ="),
  source.indexOf("\nfunction flywheelSlotParams("),
);
const tags = ["搜推高价值", "店铺优选", "超级新品", "重点待新增精选素材"];
// 2026-12-21 从 mtop.taobao.feeds.material.item.config 实测到的结构（截短）
const config = {
  itemCateQuickOptions: [
    {code: "highValue", name: "搜推高价值", count: 269},
    {code: "shopRecommend", name: "店铺优选", count: 46},
    {code: "super", name: "超级新品", count: 0},
  ],
  quickOptions: [{code: "highValueNeedSa", name: "重点待新增精选素材", count: 108}],
};

// vm 里的 Array/Object 和外面不是同一 realm，deepStrictEqual 要先转成本 realm 的普通对象
const plain = (value) => JSON.parse(JSON.stringify(value));

function load() {
  return vm.runInNewContext(`${block}\n({flywheelCategoryMap, flywheelCategoryRow, collectFlywheelCategories,
    FLYWHEEL_CATEGORIES, FLYWHEEL_CATE_PAGE_SIZE})`, {
    request: () => Promise.resolve({}),
    report: () => Promise.resolve({}),
    chrome: {},
    setTimeout,
    Date,
  });
}

const row = (itemId, itemCateList, extra = {}) => ({
  itemId, itemCateList, maxSlotLimit: 9, selfContentCount: 0, ...extra,
});

test("分类 code 从 config 的 itemCateQuickOptions/quickOptions 里读出来", () => {
  const {flywheelCategoryMap} = load();
  const map = flywheelCategoryMap(config);
  assert.deepEqual(plain([...map.entries()]), [
    ["highValue", tags[0]], ["shopRecommend", tags[1]], ["super", tags[2]], ["highValueNeedSa", tags[3]],
  ]);
});

test("config 读不到时用兜底映射顶上，但四个分类一个都不能少", () => {
  const {flywheelCategoryMap} = load();
  const map = flywheelCategoryMap(null);
  assert.equal(map.size, 4);
  assert.equal(map.get("highValueNeedSa"), tags[3]);
});

test("一行列表数据 → 分类快照行：标签、坑位、已用超上限按满了算", () => {
  const {flywheelCategoryMap, flywheelCategoryRow} = load();
  const map = flywheelCategoryMap(config);
  assert.deepEqual(plain(flywheelCategoryRow(row("1101945472671", ["highValue", "promote", "permanentP0P1"]), map)), {
    product_id: "1101945472671", used_slots: 0, max_slots: 9, tags: [tags[0]],
  });
  assert.deepEqual(plain(flywheelCategoryRow(row("1100591308198", ["highValue", "highValueNeedSa"]), map)), {
    product_id: "1100591308198", used_slots: 0, max_slots: 9, tags: [tags[0], tags[3]],
  });
  assert.deepEqual(
    plain(flywheelCategoryRow(row("1090506359491", ["shopRecommend"], {maxSlotLimit: 3, selfContentCount: 9}), map)),
    {product_id: "1090506359491", used_slots: 3, max_slots: 3, tags: [tags[1]]});
  // selfContentCount 缺失时退 selfContents 长度（projectSlotRows 的老口径）
  assert.deepEqual(
    plain(flywheelCategoryRow({itemId: "100001", itemCateList: ["super"], maxSlotLimit: 9, selfContentLen: 2}, map)),
    {product_id: "100001", used_slots: 2, max_slots: 9, tags: [tags[2]]});
  assert.equal(flywheelCategoryRow(row("1101945472671", ["promote"]), map), null);
  assert.equal(flywheelCategoryRow(row("1101945472671", null), map), null);
  assert.equal(flywheelCategoryRow(row("abc", ["highValue"]), map), null);
  assert.equal(flywheelCategoryRow(row("1101945472671", ["highValue"], {maxSlotLimit: null}), map), null);
});

function collect(pages, {pageSize = 2, total = null, failures = {}} = {}) {
  const {collectFlywheelCategories, flywheelCategoryMap} = load();
  const asked = [];
  const readWave = async (numbers) => {
    asked.push(...numbers);
    return numbers.map((no) => {
      const fail = failures[no];
      if (fail && fail > 0) {
        failures[no] -= 1;
        return {ok: false, why: "FAIL_SYS_TRAFFIC_LIMIT"};
      }
      return {ok: true, why: "OK", model: {
        data: pages[no - 1] || [], totalCount: total == null ? pages.length * pageSize : total}};
    });
  };
  return collectFlywheelCategories(readWave, {
    codeMap: flywheelCategoryMap(config), pageSize, wave: 2, deadline: 60000,
  }).then((result) => ({result: plain(result), asked: plain(asked)}));
}

test("整表翻页：按 totalCount 翻完、只在标签命中的行上留快照", async () => {
  const pages = [
    [row("100001", ["highValue"]), row("100002", ["promote"])],
    [row("100003", ["shopRecommend"]), row("100004", ["highValueNeedSa", "highValue"])],
    [row("100005", ["super"])],
  ];
  const {result, asked} = await collect(pages, {total: 5});
  assert.deepEqual(result.rows, [
    {product_id: "100001", used_slots: 0, max_slots: 9, tags: [tags[0]]},
    {product_id: "100003", used_slots: 0, max_slots: 9, tags: [tags[1]]},
    {product_id: "100004", used_slots: 0, max_slots: 9, tags: [tags[0], tags[3]]},
    {product_id: "100005", used_slots: 0, max_slots: 9, tags: [tags[2]]},
  ]);
  assert.deepEqual(result.counts, {
    [tags[0]]: {listed: 2}, [tags[1]]: {listed: 1}, [tags[2]]: {listed: 1}, [tags[3]]: {listed: 1},
  });
  assert.equal(result.total, 5);
  assert.equal(result.pages, 3);
  assert.equal(result.scanned, 5);
  assert.deepEqual(asked, [1, 2, 3]);   // 只翻到 totalCount 算出来的页数，不多打一页
});

test("同一商品在不同页重复出现时标签取并集，不产生两行", async () => {
  const pages = [[row("100001", ["highValue"])], [row("100001", ["super"])]];
  const {result} = await collect(pages, {total: 2, pageSize: 1});
  assert.deepEqual(result.rows, [
    {product_id: "100001", used_slots: 0, max_slots: 9, tags: [tags[0], tags[2]]},
  ]);
});

test("某一页打空了会重试一次，重试成功就照常完成", async () => {
  const pages = [[row("100001", ["highValue"])], [row("100002", ["shopRecommend"])]];
  const {result, asked} = await collect(pages, {total: 2, failures: {2: 1}});
  assert.deepEqual(result.rows.map((item) => item.product_id), ["100001", "100002"]);
  assert.deepEqual(asked, [1, 2, 2]);   // 第 2 页打一次失败 → 单独重试
});

test("重试还失败就报错，不写残缺快照", async () => {
  const pages = [[row("100001", ["highValue"])], [row("100002", ["shopRecommend"])]];
  await assert.rejects(collect(pages, {total: 2, failures: {2: 5}}),
    /素材中心第 2 页读不到：FAIL_SYS_TRAFFIC_LIMIT/);
});

test("整表扫完一个带标签的都没有，报错而不是写空快照", async () => {
  const pages = [[row("100001", ["promote"])], [row("100002", ["permanentP0P1"])]];
  await assert.rejects(collect(pages, {total: 2}), /扫完没有一行带分类标签/);
});

test("第 1 页就读不到 / 总数缺失，直接报错", async () => {
  await assert.rejects(collect([], {total: 0, failures: {1: 5}}), /素材中心商品列表第 1 页读不到/);
  const {collectFlywheelCategories, flywheelCategoryMap} = load();
  await assert.rejects(
    collectFlywheelCategories(async () => [{ok: true, why: "OK", model: {data: [], totalCount: 0}}],
      {codeMap: flywheelCategoryMap(config)}),
    /没有给出商品总数/);
});
