// 验证 mtop.js（后台直连版）：md5、签名、商机列表 matrix、商品、提报拆批、额度。
// 用假的 chrome.cookies + fetch，在 Node 里跑通，不需要浏览器。
// 用法：node tools/mtop_test.mjs
import {createHash} from "node:crypto";
import {listOpportunities, itemsOf, reportItems, quotaOf, md5} from "../product-page-extension/mtop.js";

const problems = [];
const check = (ok, name, extra = "") => {
  console.log(`${ok ? "ok  " : "FAIL"}  ${name}${extra ? ` · ${extra}` : ""}`);
  if (!ok) problems.push(name);
};

// 1) md5 与 Node crypto 一致
for (const sample of ["", "abc", "token&1795600000000&12574478&{\"moduleType\":14}"]) {
  const expect = createHash("md5").update(sample).digest("hex");
  check(md5(sample) === expect, `md5 一致：${sample.slice(0, 24) || "(空)"}`, md5(sample));
}

// 2) 假环境
const calls = [];
const trend = "白鸭绒短款排骨羽绒服";
const owner = {opportunityId: "167726277", opportunityTitle: trend, opportunityType: 14};
let candidates = null;
const submitted = new Set();
let quotaData = {quota: 200, used: 67, remaining: 133};
globalThis.chrome = {
  cookies: {get: async () => ({name: "_m_h5_tk", value: "abcdef123456_1795600000000"})},
};
globalThis.fetch = async (url) => {
  const parsed = new URL(url);
  const api = parsed.searchParams.get("api");
  const data = JSON.parse(parsed.searchParams.get("data") || "{}");
  calls.push({api, data, sign: parsed.searchParams.get("sign"), t: parsed.searchParams.get("t")});
  const reply = (body) => ({ok: true, json: async () => body});
  if (api === "mtop.alibaba.spo.opportunity.list.query") {
    if (Number(data.moduleType) !== 1) {
      return reply({ret: ["SUCCESS::调用成功"], data: null,
        // 平台对错误 moduleType 的返回：HTTP 200 但没有 data
        ...{}});
    }
    return reply({ret: ["SUCCESS::调用成功"], data: {data: [
      {opportunityId: "167726277", opportunityTitle: "白鸭绒短款排骨羽绒服", opportunityType: 14,
        labelList: [{name: "首猜扶持"}, {name: "新品专属扶持"}],
        operations: [{name: "提报", url: "REPORT"}]},
      {opportunityId: "167726301", opportunityTitle: "环保皮草短款外套", opportunityType: 14,
        labelList: [{name: "首猜扶持"}]},
    ]}});
  }
  if (api === "mtop.alibaba.spo.opportunity.related.item.list.query") {
    const start = (data.pageNo - 1) * data.pageSize;
    if (data.itemId) return reply({data: {data: candidates.filter((row) => row.itemId === data.itemId)
      .map((row) => ({...row, reportStatusName: submitted.has(row.itemId) ? "审核中" : "未提报"}))}});
    if (candidates) return reply({ret: ["SUCCESS::调用成功"], data: {
      success: true, data: {data: candidates.slice(start, start + data.pageSize)}}});
    return reply({ret: ["SUCCESS::调用成功"], data: {data: [
      {...owner, itemId: 1090506359491, itemTitle: "百家好撞色拼接羽绒服", itemPic: "//img.alicdn.com/item.jpg",
        reportStatus: -1, reportStatusName: "未提报", operations: []},
      {...owner, itemId: 1085430147946, itemTitle: "百家好轻薄排骨羽绒服", reportStatus: 1, reportStatusName: "审核中",
        operations: [{url: "CANCEL_REPORT", name: "撤销提报"}]},
    ]}});
  }
  if (api === "mtop.alibaba.spo.opportunity.item.report") {
    const count = String(data.itemIds).split(",").length;
    // 模拟今日额度已超：HTTP 层 SUCCESS，但业务层失败
    if (globalThis.__quotaExceeded) {
      return reply({ret: ["SUCCESS::调用成功"], data: {
        headers: {}, httpStatusCode: 200,
        msgCode: "OPPORTUNITY_REPORT_QUOTA_EXCEEDED", msgInfo: "本次提报超过今日额度", success: false}});
    }
    data.itemIds.split(",").forEach((id) => submitted.add(id));
    return reply({ret: ["SUCCESS::调用成功"], data: {data: true, success: true, count}});
  }
  if (api === "mtop.alibaba.spo.opportunity.seller.report.quota.query") {
    return reply({ret: ["SUCCESS::调用成功"], data: {success: true, data: quotaData}});
  }
  return reply({ret: ["FAIL_SYS_API_NOT_FOUNDED::API 不存在"], data: null});
};

// 3) 商机列表：moduleType=1 直接命中
const listed = await listOpportunities({pageSize: 20});
check(listed.rows.length === 2, "后台直连读到 2 个商机", `${listed.rows.length} 个`);
check(Number(listed.moduleType) === 1, "使用 moduleType=1（商机列表）", String(listed.moduleType));
check(listed.rows[0].labels === 2, "权益标签数从 labelList 取", String(listed.rows[0].labels));
const listCall = calls.find((row) => row.api.endsWith("list.query") && row.data.moduleType);
const expectSign = createHash("md5")
  .update(`abcdef123456&${listCall.t}&12574478&${JSON.stringify(listCall.data)}`).digest("hex");
check(listCall.sign === expectSign, "后台请求的 sign 正确", listCall.sign);

// 3b) 翻页：pageSize=20 时第 2 页返回不足 20 条应停止，且去重
const paged = await listOpportunities({pageSize: 20, pages: 3});
check(paged.rows.length >= 2, "翻页后商机不重复", `${paged.rows.length} 个`);
const uniqueIds = new Set(paged.rows.map((row) => row.opportunityId));
check(uniqueIds.size === paged.rows.length, "按 opportunityId 去重", `${uniqueIds.size} 个唯一`);

// 4) 商品：reported 标记按 operations 判定
const detail = await itemsOf("167726277");
check(detail.items.length === 2, "读到 2 个商品", `${detail.items.length} 个`);
check(detail.items[0].reported === false, "未提报商品 reported=false");
check(detail.items[1].reported === true, "有撤销操作的商品视为已提报", detail.items[1].operations.join(","));
check(detail.items[0].image_url === "https://img.alicdn.com/item.jpg" && !detail.items[1].image_url,
  "只保留平台商品主图，不补造图片");

// 5) 提报：120 件拆 3 批
const ids = Array.from({length: 120}, (_, index) => String(1800000000000 + index));
candidates = ids.map((itemId) => ({...owner, itemId, itemTitle: "羽绒服" + itemId, reportStatusName: "未提报"}));
const report = await reportItems("167726277", ids, trend, candidates.map((row) => row.itemTitle), 200);
check(report.batches === 3, "120 件拆成 3 批", `${report.batches} 批`);
check(JSON.stringify(report.results.map((row) => row.count)) === JSON.stringify([50, 50, 20]),
  "每批不超过 50 件", JSON.stringify(report.results.map((row) => row.count)));
check(report.ok === true, "汇总结果成功");
check(calls.some(({data}) => data.pageNo === 2 && data.pageSize === 100 && data.itemTitle === "白鸭绒短款排骨"
  && data.opportunityId === owner.opportunityId), "按商机 ID 和特征词翻页");
check(calls.filter(({data}) => data.itemId).length === 120 && report.verifiedItemIds.join() === ids.join(),
  "逐件按 ID 回查提交结果");

// 6) 额度
const quota = await quotaOf();
check(quota.remaining === 133 && quota.limit === 200, "读到平台额度", JSON.stringify(quota));

// 7) 业务层失败必须判失败：今日额度超了（mtop ret 仍是 SUCCESS）
submitted.clear();
const submitOne = (dailyMax = 150) => reportItems("167726277", ["1800000000001"], trend, ["羽绒服1800000000001"], dailyMax);
const writes = () => calls.filter(({api}) => api.endsWith(".item.report")).length;
const before = writes();
check(!(await submitOne(67)).ok && writes() === before, "本地上限扣除平台已用额度后不够，零写入");
quotaData = {quota: 200, used: 200, remaining: 0};
check(!(await submitOne(300)).ok && writes() === before, "最新平台剩余额度为零，零写入");
quotaData = {quota: 200, remaining: 30};
check(!(await submitOne()).ok && writes() === before, "平台已用额度缺失，零写入");
quotaData = {quota: 200, used: 67, remaining: 133};
globalThis.__quotaExceeded = true;
const rejected = await submitOne();
check(rejected.ok === false, "额度超了要判失败（不能因为 ret=SUCCESS 就当成成功）",
  `${rejected.msgCode} / ${rejected.msgInfo}`);
check(rejected.msgCode === "OPPORTUNITY_REPORT_QUOTA_EXCEEDED", "带回平台的 msgCode", rejected.msgCode);
globalThis.__quotaExceeded = false;
const okAgain = await submitOne();
check(okAgain.ok === true, "正常情况仍判成功", JSON.stringify(okAgain.results?.[0]?.data || {}));

console.log();
console.log(problems.length ? `有 ${problems.length} 项不通过：${problems.join(" / ")}` : "后台直连逻辑全部通过");
process.exitCode = problems.length ? 1 : 0;
