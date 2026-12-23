"use strict";

// 「拉素材分类」按分类筛选翻页（2026-12-21）：
//   config 给出 code↔中文名 → 四个分类各自的 condition（照抓包抄的真参数）→ 分开翻页 →
//   按「这一行是哪个分类筛出来的」打标签，再和 config 自己报的条数对账。
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = readFileSync(path.join(__dirname, "../product-page-extension/background.js"), "utf8");
const block = source.slice(
  source.indexOf("const FLYWHEEL_SLOTS_API ="),
  source.indexOf("\nasync function readFlywheelSlotsPage("),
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
  return vm.runInNewContext(`${block}\n({flywheelCategoryMap, flywheelCategoryFilters,
    flywheelCategoryExpect, flywheelCategoryRow, collectFlywheelCategories,
    flywheelInventoryRow, collectFlywheelInventory,
    FLYWHEEL_CATEGORIES, FLYWHEEL_CATE_PAGE_SIZE})`, {
    request: () => Promise.resolve({}),
    report: () => Promise.resolve({}),
    chrome: {},
    setTimeout,
    Date,
  });
}

function slotPage({shop = "测试店", rows = [], pageText = "", afterSubmit = ""} = {}) {
  const script = source.slice(source.indexOf("async function readFlywheelSlotsPage("),
    source.indexOf("\nasync function runFlywheelSlots("));
  const events = [];
  const visible = {getClientRects: () => [1]};
  let elapsed = 0;
  let submitted = false;
  class Input {
    get value() { return this.text; }
    set value(text) { this.text = text; }
    dispatchEvent(event) {
      events.push(event.type);
      if (event.type === "keydown" && event.key === "Enter") submitted = true;
    }
    getClientRects() { return [1]; }
  }
  class PageEvent {
    constructor(type, options) { Object.assign(this, {type}, options); }
  }
  const field = new Input();
  const document = {
    get body() { return {innerText: submitted ? afterSubmit : pageText}; },
    querySelector(selector) { return selector === "input#itemIds" ? field : null; },
    querySelectorAll(selector) {
      if (selector.includes("shopName--")) return [{...visible, innerText: shop}];
      if (selector !== "table tbody tr" || !submitted) return [];
      return rows.map(([id, cards]) => ({...visible,
        cells: [{innerText: `标题\n商品ID\n${id}`}, {}, {
          querySelector: () => ({children: cards.map((kind) => ({
            classList: {contains: (value) => value === "feeds-single-goods-content-item"},
            querySelector: () => kind === "free" ? {} : null,
            innerText: kind === "used" ? "ID\n1234567890\n曝光" : "",
          }))}),
        }],
      }));
    },
  };
  const run = vm.runInNewContext(`${script}\nreadFlywheelSlotsPage`, {
    document, HTMLInputElement: Input, Event: PageEvent, KeyboardEvent: PageEvent,
    Date: {now: () => elapsed}, setTimeout: (callback, delay) => { elapsed += delay; callback(); },
  });
  return {events, run: (ids) => run(ids, "测试店", "访问太频繁|安全验证", 1000)};
}

test("原生商品筛选读取空位及满位，提交一次且允许店铺名空白差异", async () => {
  const page = slotPage({shop: "测试 店", rows: [["100001", ["used", "free"]], ["100002", ["used"]]]});
  const result = await page.run(["100001", "100002"]);
  assert.deepEqual(page.events, ["input", "keydown"]);
  assert.deepEqual(plain(result.slots), [
    {product_id: "100001", used_slots: 1, max_slots: 2},
    {product_id: "100002", used_slots: 1, max_slots: 1},
  ]);
});

test("校验弹窗、错店、缺商品或未知卡片都不会产出坑位快照", async () => {
  const blocked = slotPage({pageText: "请完成安全验证"});
  assert.equal((await blocked.run(["100001"])).throttled, true);
  assert.deepEqual(blocked.events, []);
  const wrongShop = slotPage({shop: "其他店"});
  assert.match((await wrongShop.run(["100001"])).why, /店铺/);
  assert.deepEqual(wrongShop.events, []);
  const duringQuery = slotPage({afterSubmit: "亲，访问太频繁"});
  assert.equal((await duringQuery.run(["100001"])).throttled, true);
  const partial = slotPage({rows: [["100001", ["free"]]]});
  assert.equal((await partial.run(["100001", "100002"])).slots, undefined);
  const broken = slotPage({rows: [["100001", ["unknown"]]]});
  assert.equal((await broken.run(["100001"])).slots, undefined);
});

const row = (itemId, itemCateList, extra = {}) => ({
  itemId, itemCateList, maxSlotLimit: 9, selfContentCount: 0, ...extra,
});

test("四个分类的筛选条件是抓包抄来的真参数：三个用 {code:1}，标签用 {\"tags\":[code]}", () => {
  const {flywheelCategoryFilters} = load();
  assert.deepEqual(plain(flywheelCategoryFilters(config)), [
    {label: tags[0], condition: {highValue: 1}},
    {label: tags[1], condition: {shopRecommend: 1}},
    {label: tags[2], condition: {super: 1}},
    {label: tags[3], condition: {tags: ["highValueNeedSa"]}},
  ]);
  // config 读不到时兜底映射也得给出同样四个条件
  assert.deepEqual(plain(flywheelCategoryFilters(null)), [
    {label: tags[0], condition: {highValue: 1}},
    {label: tags[1], condition: {shopRecommend: 1}},
    {label: tags[2], condition: {super: 1}},
    {label: tags[3], condition: {tags: ["highValueNeedSa"]}},
  ]);
});

test("分类 code 从 config 的 itemCateQuickOptions/quickOptions 里读出来", () => {
  const {flywheelCategoryMap} = load();
  assert.deepEqual(plain([...flywheelCategoryMap(config).entries()]), [
    ["highValue", tags[0]], ["shopRecommend", tags[1]], ["super", tags[2]], ["highValueNeedSa", tags[3]],
  ]);
  assert.equal(flywheelCategoryMap(null).size, 4);
});

test("config 里每个分类自己报的条数 → 对账用的期望值", () => {
  const {flywheelCategoryExpect} = load();
  assert.deepEqual(plain(flywheelCategoryExpect(config)),
    {[tags[0]]: 269, [tags[1]]: 46, [tags[2]]: 0, [tags[3]]: 108});
});

test("一行列表数据 → 分类快照行：查询分类必打标，itemCateList 里的别的分类取并集", () => {
  const {flywheelCategoryMap, flywheelCategoryRow} = load();
  const map = flywheelCategoryMap(config);
  assert.deepEqual(
    plain(flywheelCategoryRow(row("1101945472671", ["highValue", "promote"]), tags[0], map)), {
      product_id: "1101945472671", used_slots: 0, max_slots: 9, tags: [tags[0]],
    });
  // 从「店铺优选」筛出来的行，itemCateList 说它也是搜推高价值 → 两个标签都留
  assert.deepEqual(
    plain(flywheelCategoryRow(row("1100000000001", ["highValue"]), tags[1], map)), {
      product_id: "1100000000001", used_slots: 0, max_slots: 9, tags: [tags[0], tags[1]],
    });
  // 「重点待新增精选素材」是标签不是分类码：itemCateList 里没有它也得打上
  assert.deepEqual(
    plain(flywheelCategoryRow(row("1100000000002", ["highValue", "highValueNeedSa"]), tags[3], map)), {
      product_id: "1100000000002", used_slots: 0, max_slots: 9, tags: [tags[0], tags[3]],
    });
  // 已用 > 上限按满了算（2026-12-18 实测平台会给这种脏数据）
  assert.deepEqual(
    plain(flywheelCategoryRow(row("1090506359491", [], {maxSlotLimit: 3, selfContentCount: 9}), tags[1], map)), {
      product_id: "1090506359491", used_slots: 3, max_slots: 3, tags: [tags[1]],
    });
  // selfContentCount 缺失时退 selfContents 长度。
  assert.deepEqual(
    plain(flywheelCategoryRow({itemId: "100001", maxSlotLimit: 9, selfContentLen: 2}, tags[2], map)), {
      product_id: "100001", used_slots: 2, max_slots: 9, tags: [tags[2]],
    });
  assert.equal(flywheelCategoryRow(row("abc", ["highValue"]), tags[0], map), null);
  assert.equal(flywheelCategoryRow(row("1101945472671", ["highValue"], {maxSlotLimit: null}), tags[0], map), null);
});

// 四个分类各自的假数据（pageSize=2）
const DATA = {
  [tags[0]]: [row("100001", ["highValue"]), row("100002", ["highValue"]), row("100003", ["highValue"])],
  [tags[1]]: [row("100001", ["shopRecommend", "highValue"])],
  [tags[2]]: [],
  [tags[3]]: [row("100002", ["highValue"]), row("100004", ["promote"])],
};
const EXPECT = {[tags[0]]: 3, [tags[1]]: 1, [tags[2]]: 0, [tags[3]]: 2};

function collect({data = DATA, expect = EXPECT, failures = {}, pageSize = 2} = {}) {
  const {collectFlywheelCategories, flywheelCategoryMap, flywheelCategoryFilters} = load();
  const asked = [];
  const readWave = async (requests) => {
    asked.push(...requests.map((one) => `${one.label}#${one.pageNo}`));
    return requests.map((one) => {
      const key = `${one.label}#${one.pageNo}`;
      if (failures[key] > 0) {
        failures[key] -= 1;
        return {ok: false, why: "FAIL_SYS_TRAFFIC_LIMIT"};
      }
      const rows = data[one.label] || [];
      return {ok: true, why: "OK", model: {
        data: rows.slice((one.pageNo - 1) * pageSize, one.pageNo * pageSize),
        totalCount: rows.length,
      }};
    });
  };
  return collectFlywheelCategories(readWave, {
    codeMap: flywheelCategoryMap(config), filters: flywheelCategoryFilters(config),
    expect, pageSize, wave: 4, deadline: 60000,
  }).then((result) => ({result: plain(result), asked: plain(asked)}));
}

test("按分类分开翻页：只翻到各自 totalCount 算出来的页数，标签按分类打", async () => {
  const {result, asked} = await collect();
  assert.deepEqual(asked, [
    `${tags[0]}#1`, `${tags[1]}#1`, `${tags[2]}#1`, `${tags[3]}#1`, `${tags[0]}#2`]);
  // 行序是按「四个分类的第 1 页 → 各自剩下的页」来的：100001、100002（第 1 页）→ 100004 → 100003
  assert.deepEqual(result.rows, [
    {product_id: "100001", used_slots: 0, max_slots: 9, tags: [tags[0], tags[1]]},
    {product_id: "100002", used_slots: 0, max_slots: 9, tags: [tags[0], tags[3]]},
    {product_id: "100004", used_slots: 0, max_slots: 9, tags: [tags[3]]},
    {product_id: "100003", used_slots: 0, max_slots: 9, tags: [tags[0]]},
  ]);
  assert.deepEqual(result.counts, {
    [tags[0]]: {listed: 3, total: 3, expected: 3},
    [tags[1]]: {listed: 1, total: 1, expected: 1},
    [tags[2]]: {listed: 0, total: 0, expected: 0},
    [tags[3]]: {listed: 2, total: 2, expected: 2},
  });
  assert.equal(result.pages, 1 + 1 + 1 + 2);
  assert.equal(result.scanned, 6);
});

test("读回来的行数和平台自己报的条数对不上 → 报错，不当成功", async () => {
  await assert.rejects(collect({expect: {...EXPECT, [tags[0]]: 5}}),
    /分类对不上账：搜推高价值 读到 3 个（平台报 5 个）/);
});

test("某一页打空了会重试一次，重试成功就照常完成", async () => {
  const {result, asked} = await collect({failures: {[`${tags[0]}#2`]: 1}});
  assert.deepEqual([...result.rows.map((item) => item.product_id)].sort(),
    ["100001", "100002", "100003", "100004"]);
  assert.equal(asked.filter((one) => one === `${tags[0]}#2`).length, 2);
});

test("重试还失败就报错，不写残缺快照", async () => {
  await assert.rejects(collect({failures: {[`${tags[0]}#2`]: 5}}),
    /搜推高价值 第 2 页读不到：FAIL_SYS_TRAFFIC_LIMIT/);
});

test("第 1 页就读不到，直接报错", async () => {
  await assert.rejects(collect({failures: {[`${tags[1]}#1`]: 5}}),
    /店铺优选 第 1 页读不到：FAIL_SYS_TRAFFIC_LIMIT/);
});

test("条件认不全 / 四个分类一个商品都没有，都要报错", async () => {
  const {collectFlywheelCategories, flywheelCategoryMap} = load();
  await assert.rejects(
    collectFlywheelCategories(async () => [], {
      codeMap: flywheelCategoryMap(config),
      filters: [{label: tags[0], condition: null}],
    }),
    /认不出这些分类怎么筛：搜推高价值/);
  await assert.rejects(
    collectFlywheelCategories(async (requests) => requests.map(() => ({
      ok: true, why: "OK", model: {data: [], totalCount: 0}})), {
      codeMap: flywheelCategoryMap(config),
      filters: load().flywheelCategoryFilters(config),
    }),
    /四个分类一个商品都没读到/);
});

// ---------------------------------------------------------------- 整表翻页（全量商品池，2026-12-21）
test("整表的一行 → 库存快照行：没有分类标签也要留（全量池靠它）", () => {
  const {flywheelCategoryMap, flywheelInventoryRow} = load();
  const map = flywheelCategoryMap(config);
  assert.deepEqual(plain(flywheelInventoryRow(row("1101945472671", ["highValue", "promote"]), map)), {
    product_id: "1101945472671", used_slots: 0, max_slots: 9, tags: [tags[0]],
  });
  assert.deepEqual(plain(flywheelInventoryRow(row("1100000000009", ["promote"]), map)), {
    product_id: "1100000000009", used_slots: 0, max_slots: 9, tags: [],
  });
  assert.deepEqual(plain(flywheelInventoryRow(row("1100000000010", null), map)), {
    product_id: "1100000000010", used_slots: 0, max_slots: 9, tags: [],
  });
  assert.equal(flywheelInventoryRow(row("1100000000011", ["highValue"], {maxSlotLimit: null}), map), null);
});

test("整表翻页：按 totalCount 翻完、空标签的行也收进来、四个分类条数跟平台对账", async () => {
  const {collectFlywheelInventory, flywheelCategoryMap} = load();
  const pages = [
    [row("100001", ["highValue"]), row("100002", ["promote"])],
    [row("100003", ["shopRecommend"]), row("100004", ["highValueNeedSa"])],
    [row("100005", null)],
  ];
  const asked = [];
  const result = await collectFlywheelInventory(async (numbers) => {
    asked.push(...numbers);
    return numbers.map((no) => ({ok: true, why: "OK",
      model: {data: pages[no - 1] || [], totalCount: 5}}));
  }, {codeMap: flywheelCategoryMap(config), pageSize: 2, wave: 2, deadline: 60000,
      expect: {[tags[0]]: 1, [tags[1]]: 1, [tags[2]]: 0, [tags[3]]: 1}});
  assert.deepEqual(asked, [1, 2, 3]);
  assert.deepEqual(plain(result.rows.map((one) => one.product_id)),
    ["100001", "100002", "100003", "100004", "100005"]);
  assert.deepEqual(plain(result.counts), {
    [tags[0]]: {listed: 1, expected: 1}, [tags[1]]: {listed: 1, expected: 1},
    [tags[2]]: {listed: 0, expected: 0}, [tags[3]]: {listed: 1, expected: 1},
  });
  assert.equal(result.total, 5);
  assert.equal(result.pages, 3);
  assert.equal(result.dropped, 0);
});

test("整表翻页：分类条数对不上账就报错（说明漏页）", async () => {
  const {collectFlywheelInventory, flywheelCategoryMap} = load();
  await assert.rejects(
    collectFlywheelInventory(async (numbers) => numbers.map(() => ({ok: true, why: "OK",
      model: {data: [row("100001", ["highValue"])], totalCount: 1}})), {
      codeMap: flywheelCategoryMap(config), pageSize: 1, wave: 2, deadline: 60000,
      expect: {[tags[0]]: 269}}),
    /分类对不上账：搜推高价值 读到 1 个（平台报 269 个）/);
});

test("整表翻页：某页打空重试一次；第 1 页读不到就报错", async () => {
  const {collectFlywheelInventory, flywheelCategoryMap} = load();
  const asked = [];
  let failed = 1;
  const result = await collectFlywheelInventory(async (numbers) => {
    asked.push(...numbers);
    return numbers.map((no) => {
      if (no === 2 && failed > 0) { failed -= 1; return {ok: false, why: "FAIL_SYS_TRAFFIC_LIMIT"}; }
      return {ok: true, why: "OK", model: {data: [row(`10000${no}`, null)], totalCount: 2}};
    });
  }, {codeMap: flywheelCategoryMap(config), pageSize: 1, wave: 2, deadline: 60000});
  assert.deepEqual(plain(result.rows.map((one) => one.product_id)), ["100001", "100002"]);
  assert.deepEqual(asked, [1, 2, 2]);
  await assert.rejects(
    collectFlywheelInventory(async (numbers) => numbers.map(() => ({ok: false, why: "打不动了"})), {
      codeMap: flywheelCategoryMap(config)}),
    /素材中心商品列表第 1 页读不到：打不动了/);
});
