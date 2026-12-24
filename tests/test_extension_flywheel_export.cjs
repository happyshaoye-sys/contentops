"use strict";

// 素材中心「导出数据」（2026-12-23）：5 张表**一起建任务、轮着查**。
// 为什么：原来「建一张 → 等它好 → 再建下一张」，前 4 张小表吃掉 40 秒~3.5 分钟，
// 最慢的「全量」只剩一点点预算，两次都「等生成超时」，快照缺的正是全量。
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = readFileSync(path.join(__dirname, "../product-page-extension/background.js"), "utf8");
const block = source.slice(
  source.indexOf("function flywheelExportPage("),
  source.indexOf("/** 诊断：开素材管理页"),
);

const EXPORTS = [
  {prefix: "高价值", condition: '{"highValue":1}', statWindow: "1d"},
  {prefix: "优选", condition: '{"shopRecommend":1}', statWindow: "1d"},
  {prefix: "重点", condition: '{"tags":["highValueNeedSa"]}', statWindow: "1d"},
  {prefix: "超级新品", condition: '{"super":1}', statWindow: "1d"},
  {prefix: "全量", condition: "{}", statWindow: "30d"},
];

function load(handler) {
  const calls = [];
  const context = vm.createContext({
    window: {
      lib: {mtop: {request: (args) => {
        calls.push(args.api);
        return Promise.resolve().then(() => handler(args));
      }}},
    },
    document: {querySelector: () => ({innerText: "测试店"})},
    setTimeout,
    clearTimeout,
    Date,
    console,
  });
  const fn = vm.runInContext(`${block}\nflywheelExportPage`, context);
  return {fn, calls};
}

const created = (value) => String(value && value.api !== undefined ? value.api : value)
  .endsWith("download.task.create");

test("五张表一起建任务、轮着查：全量慢也轮得到它", async () => {
  const polls = {};
  const params = [];
  const {fn, calls} = load((args) => {
    if (created(args)) {
      params.push(args.data.params);
      return {data: {model: {taskId: `t-${args.data.params}`}}};
    }
    const id = args.data.taskId;
    polls[id] = (polls[id] || 0) + 1;
    const slow = id.includes('"{}"');            // 全量：condition 是 "{}"
    if (slow ? polls[id] >= 4 : polls[id] >= 1) {
      return {data: {model: {fileName: "搜推素材数据经营数据.xlsx",
        fileUrl: `https://x/${id}/${polls[id]}`}}};
    }
    return {data: {model: {status: 1}}};
  });
  const result = await fn(EXPORTS, 1, 8000);
  assert.equal(calls.slice(0, 5).filter(created).length, 5, "前 5 次调用应该全是 create");
  // 统计窗口照页面发：四个分类 1d、全量 30d（实测定死 1d 会让全量任务卡在 status=1）
  assert.equal(params.filter((one) => one.includes('"statWindow":"30d"')).length, 1);
  assert.equal(params.filter((one) => one.includes('"statWindow":"1d"')).length, 4);
  assert.ok(params.some((one) => one.includes('"condition":"{}"')
    && one.includes('"statWindow":"30d"')));
  assert.equal(result.shop, "测试店");
  assert.equal(result.exports.filter((one) => one.fileUrl).length, 5);
  assert.deepEqual([...result.exports.map((one) => one.prefix)],
    ["高价值", "优选", "重点", "超级新品", "全量"]);
  const full = result.exports.find((one) => one.prefix === "全量");
  assert.ok(polls[full.taskId] >= 4, "全量应该被轮询到时才给文件");
  assert.equal(full.why, "");
});

test("一直不给文件：回执写清楚轮询了几次、最后 status 是什么", async () => {
  const {fn} = load((args) => {
    if (created(args)) return {data: {model: {taskId: `t-${args.data.params}`}}};
    if (args.data.taskId.includes('"{}"')) return {data: {model: {status: 1}}};
    return {data: {model: {fileName: "a.xlsx", fileUrl: "https://x/a"}}};
  });
  const result = await fn(EXPORTS, 1, 400);
  const full = result.exports.find((one) => one.prefix === "全量");
  assert.equal(full.fileUrl, undefined);
  assert.match(full.why, /等生成超时（轮询 \d+ 次，最后一次 status=1）/);
  assert.equal(result.exports.filter((one) => one.fileUrl).length, 4);
});

test("建任务就失败的表：原因照抄平台返回，不影响其它表", async () => {
  const {fn} = load((args) => {
    if (created(args)) {
      if (args.data.params.includes("shopRecommend")) {
        throw Object.assign(new Error("boom"), {ret: ["FAIL_SYS_ILLEGAL_ACCESS"]});
      }
      return {data: {model: {taskId: `t-${args.data.params}`}}};
    }
    return {data: {model: {fileName: "a.xlsx", fileUrl: "https://x/a"}}};
  });
  const result = await fn(EXPORTS, 1, 600);
  const failed = result.exports.find((one) => one.prefix === "优选");
  assert.equal(failed.taskId, undefined);
  assert.match(failed.why, /FAIL_SYS_ILLEGAL_ACCESS/);
  assert.equal(result.exports.filter((one) => one.fileUrl).length, 4);
});
