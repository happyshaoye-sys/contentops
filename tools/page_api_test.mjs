// 验证 page_api.js：md5 正确性 + 三条接口（列表/商品/提报）+ 无 SDK 时的 fetch 兜底。
// 用法：node tools/page_api_test.mjs
import {createHash} from "node:crypto";
import {pageOpportunityApi} from "../product-page-extension/page_api.js";

const problems = [];
const check = (ok, name, extra = "") => {
  console.log(`${ok ? "ok  " : "FAIL"}  ${name}${extra ? ` · ${extra}` : ""}`);
  if (!ok) problems.push(name);
};

// ---- 假页面：mtop SDK + fetch + cookie ----
const calls = [];
const fetchLog = [];
globalThis.document = {
  get cookie() { return "_m_h5_tk=abcdef123456_1795600000000; other=1"; },
  querySelectorAll: () => [],
};

const owner = {opportunityId: "167530321", opportunityTitle: "复古运动风", opportunityType: 14};
let candidates = null;
const submitted = new Set();
function fakeSuccess(api, params) {
  if (api.endsWith("seller.report.quota.query")) {
    return {data: {quota: 200, used: 10, remaining: 190}};
  }
  if (api === "mtop.alibaba.spo.opportunity.list.query") {
    return {ret: ["SUCCESS::调用成功"], data: {result: {opportunityList: [
      {opportunityId: "167530321", opportunityName: "复古运动风", labelCount: 2, opportunityType: 14},
      {opportunityId: "167530322", opportunityName: "费尔岛风", labelCount: 2, opportunityType: 14},
    ]}}};
  }
  if (api === "mtop.alibaba.spo.opportunity.related.item.list.query") {
    const start = (params.pageNo - 1) * params.pageSize;
    const binding = {...owner, opportunityId: params.opportunityId, reportStatusName: "未提报",
      opportunityTitle: params.opportunityId === owner.opportunityId ? "复古运动风" : "费尔岛风"};
    const pool = candidates || [
      {...binding, itemId: "1014417112783", itemTitle: "百家好毛色简约长袖T恤女秋冬内搭"},
      {...binding, itemId: "979734579639", itemTitle: "百家好连帽长袖T恤女士秋冬假两件"},
      {...binding, itemId: "989171709858", itemTitle: "百家好轻薄羽绒半身裙冬季新款"},
    ];
    const itemList = params.itemId ? pool.filter((row) => row.itemId === params.itemId)
      .map((row) => ({...row, reportStatusName: submitted.has(row.itemId) ? "审核中" : "未提报"}))
      : pool.slice(start, start + params.pageSize);
    return {ret: ["SUCCESS::调用成功"], data: {result: {itemList}}};
  }
  if (api === "mtop.alibaba.spo.opportunity.item.report") {
    params.itemIds.split(",").forEach((id) => submitted.add(id));
    return {ret: ["SUCCESS::调用成功"], data: {success: true, reportedCount: params.itemIds.split(",").length}};
  }
  return null;
}

globalThis.fetch = async (url) => {
  fetchLog.push(url);
  const parsed = new URL(url);
  const api = parsed.searchParams.get("api");
  const body = fakeSuccess(api, JSON.parse(parsed.searchParams.get("data")));
  return {ok: true, json: async () => body || {ret: ["FAIL_SYS_API_NOT_FOUNDED::API 不存在"], data: null},
    text: async () => JSON.stringify(body || {ret: ["FAIL_SYS_API_NOT_FOUNDED::API 不存在"]})};
};

globalThis.lib = {mtop: {request(params, onSuccess, onError) {
  calls.push({api: params.api, data: params.data, via: "sdk"});
  const body = fakeSuccess(String(params.api), params.data);
  if (body) onSuccess(body);
  else onError({ret: ["FAIL_SYS_API_NOT_FOUNDED::API 不存在"], message: "api not found"});
}}};

// 1) 读取：列表 + 商品
const discover = await pageOpportunityApi({mode: "discover", readProducts: true, maxCards: 5});
check(!discover.error, "接口版读取没有报错", discover.error || "");
check(discover.api === "mtop.alibaba.spo.opportunity.list.query", "自动找到商机列表接口", discover.api);
check((discover.rows || []).length === 2, "读到 2 个商机", `${(discover.rows || []).length} 个`);
const first = (discover.rows || [])[0] || {};
check(discover.quota?.remaining === 190 && !calls.some(({data}) => data.itemTitle),
  "风格商机保留原始候选池并读取平台额度");
check(first.opportunityId === "167530321", "商机带 opportunityId", first.opportunityId);
check((first.items || []).length === 3, "首个商机读到 3 条商品", `${(first.items || []).length} 条`);
check((first.items || [])[0]?.itemId === "1014417112783", "商品带真实 itemId",
  (first.items || [])[0]?.itemId || "");
check((first.items || [])[0]?.title?.includes("百家好"), "商品带标题",
  (first.items || [])[0]?.title || "");
check((discover.tried || []).length >= 1 && (discover.tried || [])[0].found > 0,
  "记录候选接口探测结果", (discover.tried || []).map((row) => `${row.api.split(".").pop()}:${row.found}`).join(","));

// 2) 提报
const report = await pageOpportunityApi({mode: "report", opportunityId: "167530321", daily_max: 150,
  targetKey: "复古运动风", productTitles: first.items.slice(0, 2).map((row) => row.title),
  itemIds: ["1014417112783", "979734579639"]});
check(report.ok === true, "提报接口返回成功", JSON.stringify(report.result || {}).slice(0, 80));
const reportCall = calls.filter((row) => row.api.endsWith("item.report")).pop();
check(reportCall?.data?.itemIds === "1014417112783,979734579639", "提报参数是逗号分隔商品 ID",
  reportCall?.data?.itemIds || "");
check(reportCall?.data?.opportunityIds === "167530321", "提报参数带商机 ID",
  reportCall?.data?.opportunityIds || "");
check(Number(reportCall?.data?.opportunityType) === 14, "提报参数带 opportunityType=14",
  String(reportCall?.data?.opportunityType));

// 2b) 超过 50 件要自动拆批
const manyIds = Array.from({length: 120}, (_, index) => String(1800000000000 + index));
candidates = manyIds.map((itemId) => ({...owner, itemId, itemTitle: "商品" + itemId, operations: [{url: "REPORT"}]}));
const batchReport = await pageOpportunityApi({mode: "report", opportunityId: "167530321", itemIds: manyIds, daily_max: 150,
  targetKey: "复古运动风", productTitles: candidates.map((row) => row.itemTitle)});
check(batchReport.batches === 3, "120 件自动拆成 3 批", `${batchReport.batches} 批`);
check(batchReport.total === 120, "拆批后总件数不变", String(batchReport.total));
const chunkSizes = (batchReport.results || []).map((row) => row.count);
check(JSON.stringify(chunkSizes) === JSON.stringify([50, 50, 20]), "每批不超过 50 件", JSON.stringify(chunkSizes));

// 仅一件计划商品也需要翻页。平台回执成功，回查串号、状态不明确或超时均不可确认或重写。
const target = {...owner, opportunityTitle: "撞色羽绒服"};
const pool = Array.from({length: 305}, (_, i) => ({...target, itemId: String(1000000 + i),
  itemTitle: "撞色羽绒服" + i, reportStatus: -1}));
const plan = {mode: "report", opportunityId: target.opportunityId, targetKey: target.opportunityTitle,
  itemIds: [pool[235].itemId], productTitles: [pool[235].itemTitle], daily_max: 100};
let reads = [], writes = 0, scenario = "normal";
const mock = async (api, data) => {
  if (api.endsWith(".item.report")) {
    writes++;
    return scenario === "timeout" ? {error: "timeout"} : {ok: true, result: {data: {success: true}}};
  }
  if (api.endsWith("quota.query")) return {ok: true, result: {data: {quota: 200, used: 0, remaining: 200}}};
  if (!api.endsWith("related.item.list.query")) return {ok: true, result: {data: {data: [target]}}};
  if (data.itemId) {
    const item = scenario === "wrong" ? pool[0] : pool[235];
    const reportStatusName = scenario === "pending" ? "未提报" : "审核中";
    return {ok: true, result: {data: {data: [{...item, reportStatusName, reportStatus: 0}]}}};
  }
  reads.push(data);
  const start = (data.pageNo - 1) * data.pageSize;
  const list = scenario === "empty" ? (data.itemTitle ? [] : pool.slice(0, 2)) : pool.slice(start, start + data.pageSize);
  if (scenario === "mismatch") list[0] = {...list[0], opportunityId: "789"};
  return {ok: true, result: {data: {data: list}}};
};
const lateItem = await pageOpportunityApi(plan, mock);
check(lateItem.verified && reads.length === 3 && reads.every((row) => row.itemTitle === "撞色" && row.pageSize === 100),
  "一件商品也能复核到第三页，并且最多三页");
for (scenario of ["wrong", "pending", "timeout", "mismatch"]) {
  const before = writes;
  const result = await pageOpportunityApi(plan, mock);
  check(!result.ok && !result.verified && !result.unavailable && writes - before === (scenario === "mismatch" ? 0 : 1),
    "错配或回执不确定不确认成功，不切换通道重写 · " + scenario);
}
scenario = "empty";
reads = [];
const emptySearch = await pageOpportunityApi({...plan, mode: "items"}, mock);
check(emptySearch.items.length === 2 && reads.length === 2 && reads[0].itemTitle && !reads[1].itemTitle,
  "特征词查空回到同一商机原始候选池");

// 3) 没有 SDK 时走 fetch 兜底，并且 sign 必须是 md5(token&t&appKey&data)
const savedLib = globalThis.lib;
globalThis.lib = {};
const noSdk = await pageOpportunityApi({mode: "discover", readProducts: false, maxCards: 2});
check((noSdk.rows || []).length === 2, "没有 SDK 时用 fetch 兜底也能读到列表", `${(noSdk.rows || []).length} 个`);
check(fetchLog.length > 0, "确实发起了 fetch", `${fetchLog.length} 次`);
const sample = new URL(fetchLog[0]);
const dataText = sample.searchParams.get("data");
const expectSign = createHash("md5")
  .update(`abcdef123456&${sample.searchParams.get("t")}&12574478&${dataText}`)
  .digest("hex");
check(sample.searchParams.get("sign") === expectSign, "sign 与标准 md5 一致", sample.searchParams.get("sign"));
check(sample.searchParams.get("appKey") === "12574478", "appKey 正确", sample.searchParams.get("appKey"));

// 4) 商机列表不可用时不再从无关模块或近似接口拼凑。
globalThis.lib = savedLib;
const before = calls.length;
globalThis.lib = {mtop: {request(params, onSuccess) {
  calls.push(params);
  onSuccess({data: {success: false, msgInfo: "列表失败"}});
}}};
const fallback = await pageOpportunityApi({mode: "discover", readProducts: true});
check(fallback.error === "列表失败" && calls.length === before + 1, "列表失败时拒绝跨模块回退");
console.log();
console.log(problems.length ? `有 ${problems.length} 项不通过：${problems.join(" / ")}` : "接口逻辑全部通过");
process.exitCode = problems.length ? 1 : 0;
