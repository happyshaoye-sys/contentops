// 在扩展 Service Worker 里直接调用淘宝 mtop 接口：
// - 自己算 sign（md5(token&t&appKey&data)），token 取 _m_h5_tk cookie
// - 用扩展的 host 权限直接 fetch，不需要打开或跳转任何标签页
// 这样提报/读取都不会再把浏览器切到商机发现页。

const APP_KEY = "12574478";
const OPPORTUNITY_TYPE = 14;
const HOST = "https://h5api.m.taobao.com";

export const md5 = (text) => {
  const safeAdd = (x, y) => {
    const lsw = (x & 0xffff) + (y & 0xffff);
    const msw = (x >> 16) + (y >> 16) + (lsw >> 16);
    return (msw << 16) | (lsw & 0xffff);
  };
  const rol = (num, cnt) => (num << cnt) | (num >>> (32 - cnt));
  const cmn = (q, a, b, x, s, t) => safeAdd(rol(safeAdd(safeAdd(a, q), safeAdd(x, t)), s), b);
  const ff = (a, b, c, d, x, s, t) => cmn((b & c) | (~b & d), a, b, x, s, t);
  const gg = (a, b, c, d, x, s, t) => cmn((b & d) | (c & ~d), a, b, x, s, t);
  const hh = (a, b, c, d, x, s, t) => cmn(b ^ c ^ d, a, b, x, s, t);
  const ii = (a, b, c, d, x, s, t) => cmn(c ^ (b | ~d), a, b, x, s, t);
  const toWords = (input) => {
    const utf8 = unescape(encodeURIComponent(String(input)));
    const words = [];
    for (let index = 0; index < utf8.length; index += 1) {
      words[index >> 2] = (words[index >> 2] || 0) | ((utf8.charCodeAt(index) & 0xff) << ((index % 4) * 8));
    }
    return words;
  };
  const core = (input, bitLen) => {
    const words = toWords(input);
    words[bitLen >> 5] = (words[bitLen >> 5] || 0) | (0x80 << (bitLen % 32));
    words[(((bitLen + 64) >>> 9) << 4) + 14] = bitLen;
    let a = 1732584193;
    let b = -271733879;
    let c = -1732584194;
    let d = 271733878;
    for (let index = 0; index < words.length; index += 16) {
      const olda = a; const oldb = b; const oldc = c; const oldd = d;
      a = ff(a, b, c, d, words[index] | 0, 7, -680876936);
      d = ff(d, a, b, c, words[index + 1] | 0, 12, -389564586);
      c = ff(c, d, a, b, words[index + 2] | 0, 17, 606105819);
      b = ff(b, c, d, a, words[index + 3] | 0, 22, -1044525330);
      a = ff(a, b, c, d, words[index + 4] | 0, 7, -176418897);
      d = ff(d, a, b, c, words[index + 5] | 0, 12, 1200080426);
      c = ff(c, d, a, b, words[index + 6] | 0, 17, -1473231341);
      b = ff(b, c, d, a, words[index + 7] | 0, 22, -45705983);
      a = ff(a, b, c, d, words[index + 8] | 0, 7, 1770035416);
      d = ff(d, a, b, c, words[index + 9] | 0, 12, -1958414417);
      c = ff(c, d, a, b, words[index + 10] | 0, 17, -42063);
      b = ff(b, c, d, a, words[index + 11] | 0, 22, -1990404162);
      a = ff(a, b, c, d, words[index + 12] | 0, 7, 1804603682);
      d = ff(d, a, b, c, words[index + 13] | 0, 12, -40341101);
      c = ff(c, d, a, b, words[index + 14] | 0, 17, -1502002290);
      b = ff(b, c, d, a, words[index + 15] | 0, 22, 1236535329);
      a = gg(a, b, c, d, words[index + 1] | 0, 5, -165796510);
      d = gg(d, a, b, c, words[index + 6] | 0, 9, -1069501632);
      c = gg(c, d, a, b, words[index + 11] | 0, 14, 643717713);
      b = gg(b, c, d, a, words[index] | 0, 20, -373897302);
      a = gg(a, b, c, d, words[index + 5] | 0, 5, -701558691);
      d = gg(d, a, b, c, words[index + 10] | 0, 9, 38016083);
      c = gg(c, d, a, b, words[index + 15] | 0, 14, -660478335);
      b = gg(b, c, d, a, words[index + 4] | 0, 20, -405537848);
      a = gg(a, b, c, d, words[index + 9] | 0, 5, 568446438);
      d = gg(d, a, b, c, words[index + 14] | 0, 9, -1019803690);
      c = gg(c, d, a, b, words[index + 3] | 0, 14, -187363961);
      b = gg(b, c, d, a, words[index + 8] | 0, 20, 1163531501);
      a = gg(a, b, c, d, words[index + 13] | 0, 5, -1444681467);
      d = gg(d, a, b, c, words[index + 2] | 0, 9, -51403784);
      c = gg(c, d, a, b, words[index + 7] | 0, 14, 1735328473);
      b = gg(b, c, d, a, words[index + 12] | 0, 20, -1926607734);
      a = hh(a, b, c, d, words[index + 5] | 0, 4, -378558);
      d = hh(d, a, b, c, words[index + 8] | 0, 11, -2022574463);
      c = hh(c, d, a, b, words[index + 11] | 0, 16, 1839030562);
      b = hh(b, c, d, a, words[index + 14] | 0, 23, -35309556);
      a = hh(a, b, c, d, words[index + 1] | 0, 4, -1530992060);
      d = hh(d, a, b, c, words[index + 4] | 0, 11, 1272893353);
      c = hh(c, d, a, b, words[index + 7] | 0, 16, -155497632);
      b = hh(b, c, d, a, words[index + 10] | 0, 23, -1094730640);
      a = hh(a, b, c, d, words[index + 13] | 0, 4, 681279174);
      d = hh(d, a, b, c, words[index] | 0, 11, -358537222);
      c = hh(c, d, a, b, words[index + 3] | 0, 16, -722521979);
      b = hh(b, c, d, a, words[index + 6] | 0, 23, 76029189);
      a = hh(a, b, c, d, words[index + 9] | 0, 4, -640364487);
      d = hh(d, a, b, c, words[index + 12] | 0, 11, -421815835);
      c = hh(c, d, a, b, words[index + 15] | 0, 16, 530742520);
      b = hh(b, c, d, a, words[index + 2] | 0, 23, -995338651);
      a = ii(a, b, c, d, words[index] | 0, 6, -198630844);
      d = ii(d, a, b, c, words[index + 7] | 0, 10, 1126891415);
      c = ii(c, d, a, b, words[index + 14] | 0, 15, -1416354905);
      b = ii(b, c, d, a, words[index + 5] | 0, 21, -57434055);
      a = ii(a, b, c, d, words[index + 12] | 0, 6, 1700485571);
      d = ii(d, a, b, c, words[index + 3] | 0, 10, -1894986606);
      c = ii(c, d, a, b, words[index + 10] | 0, 15, -1051523);
      b = ii(b, c, d, a, words[index + 1] | 0, 21, -2054922799);
      a = ii(a, b, c, d, words[index + 8] | 0, 6, 1873313359);
      d = ii(d, a, b, c, words[index + 15] | 0, 10, -30611744);
      c = ii(c, d, a, b, words[index + 6] | 0, 15, -1560198380);
      b = ii(b, c, d, a, words[index + 13] | 0, 21, 1309151649);
      a = ii(a, b, c, d, words[index + 4] | 0, 6, -145523070);
      d = ii(d, a, b, c, words[index + 11] | 0, 10, -1120210379);
      c = ii(c, d, a, b, words[index + 2] | 0, 15, 718787259);
      b = ii(b, c, d, a, words[index + 9] | 0, 21, -343485551);
      a = safeAdd(a, olda);
      b = safeAdd(b, oldb);
      c = safeAdd(c, oldc);
      d = safeAdd(d, oldd);
    }
    return [a, b, c, d];
  };
  const hex = (words) => words.map((word) => {
    let out = "";
    for (let index = 0; index < 4; index += 1) {
      out += ((word >> (index * 8 + 4)) & 0x0f).toString(16) + ((word >> (index * 8)) & 0x0f).toString(16);
    }
    return out;
  }).join("");
  const bitLen = unescape(encodeURIComponent(String(text))).length * 8;
  return hex(core(text, bitLen));
};

async function tokenFromCookie() {
  try {
    const cookie = await chrome.cookies.get({url: `${HOST}/`, name: "_m_h5_tk"});
    if (!cookie || !cookie.value) return "";
    return String(cookie.value).split("_")[0];
  } catch {
    return "";
  }
}

/** 后台直接调用 mtop（GET，自己签名）。返回 {ok, result, ret, via:"bg"}。 */
export async function mtopRequest(api, data, {timeout = 15000, retried = false} = {}) {
  const token = await tokenFromCookie();
  const t = String(Date.now());
  const dataText = JSON.stringify(data || {});
  const sign = md5(`${token}&${t}&${APP_KEY}&${dataText}`);
  const query = new URLSearchParams({
    jsv: "2.6.1", appKey: APP_KEY, t, sign, api, v: "1.0",
    type: "originaljson", dataType: "json", data: dataText,
  });
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    const response = await fetch(`${HOST}/h5/${api}/1.0/?${query.toString()}`,
      {credentials: "include", signal: controller.signal});
    const body = await response.json().catch(() => null);
    const ret = body && Array.isArray(body.ret) ? String(body.ret[0]) : "";
    if (!retried && /TOKEN_EMPTY|TOKEN_EXPIRED|TOKEN_EXOIRED|FAIL_SYS_TOKEN/i.test(ret)) {
      await new Promise((resolve) => setTimeout(resolve, 400));
      return mtopRequest(api, data, {timeout, retried: true});
    }
    return {ok: Boolean(body && body.data), result: body, ret, via: "bg"};
  } catch (error) {
    return {ok: false, error: "bg_fetch_failed", detail: String(error && error.message || error), via: "bg"};
  } finally {
    clearTimeout(timer);
  }
}

export {OPPORTUNITY_TYPE};

const LIST_API = "mtop.alibaba.spo.opportunity.list.query";
const ITEMS_API = "mtop.alibaba.spo.opportunity.related.item.list.query";
const REPORT_API = "mtop.alibaba.spo.opportunity.item.report";
const QUOTA_API = "mtop.alibaba.spo.opportunity.seller.report.quota.query";

export function extractOpportunities(result) {
  const found = [];
  const walk = (node, depth) => {
    if (!node || depth > 6 || found.length > 300) return;
    if (Array.isArray(node)) {
      for (const entry of node) walk(entry, depth + 1);
      return;
    }
    if (typeof node !== "object") return;
    const id = node.opportunityId ?? node.oppId;
    const name = node.opportunityName ?? node.opportunityTitle ?? node.name;
    if (id && name && String(name).trim().length >= 2 && String(name).length <= 60
        && (node.opportunityType === undefined || Number(node.opportunityType) === OPPORTUNITY_TYPE)) {
      const labels = Array.isArray(node.labelList) ? node.labelList.length : 0;
      // tfPics 是商机图样（平台判「图片风格相同」的参照），顺手把它和商机解读一起带出去
      const pics = (Array.isArray(node.tfPics) ? node.tfPics : [])
        .map((url) => String(url || "").replace(/^https:/, "https:")).filter(Boolean).slice(0, 3);
      found.push({opportunityId: String(id), name: String(name),
        labels: labels || Number(node.labelCount ?? node.rightNum ?? node.rightsCount ?? 0) || 0,
        cover: pics[0] || "",
        pics,
        desc: String(node.opportunityDesc || "").slice(0, 200)});
    }
    for (const key of Object.keys(node)) walk(node[key], depth + 1);
  };
  walk(result, 0);
  const seen = new Set();
  return found.filter((row) => (seen.has(row.opportunityId) ? false : seen.add(row.opportunityId)));
}

export function extractItems(result) {
  const items = [];
  const walk = (node, depth) => {
    if (!node || depth > 6) return;
    if (Array.isArray(node)) {
      for (const entry of node) walk(entry, depth + 1);
      return;
    }
    if (typeof node !== "object") return;
    const id = node.itemId ?? node.itemID;
    const title = node.itemTitle ?? node.title ?? node.name;
    if (id && /^\d{6,}$/.test(String(id))) {
      const operations = Array.isArray(node.operations)
        ? node.operations.map((row) => String((row && (row.url || row.name)) || "")) : [];
      // 「未通过」的原因各版本字段名不一样，能捞到的都带上（回采后用来调匹配词表）
      const reasonHit = ["auditReason", "rejectReason", "reportReason", "reason",
        "feedbackRemark", "statusDesc", "failReason", "auditMsg"]
        .map((key) => String(node[key] || "").trim()).find((text) => text && text.length >= 2) || "";
      items.push({
        itemId: String(id),
        title: String(title || "").slice(0, 80),
        reportStatus: node.reportStatus === undefined ? null : Number(node.reportStatus),
        reportStatusName: String(node.reportStatusName || ""),
        reason: reasonHit.slice(0, 120),
        operations,
        reported: Boolean(node.reported) || operations.some((op) => /CANCEL_REPORT|撤销/.test(op)),
      });
    }
    for (const key of Object.keys(node)) walk(node[key], depth + 1);
  };
  walk(result, 0);
  const seen = new Set();
  return items.filter((row) => (seen.has(row.itemId) ? false : seen.add(row.itemId)));
}

// 实测（2026-11-26）：moduleType=1 是「商机发现」的商机列表；3 是趋势品模块；2 为空；
// 14/"14" 会返回 msgCode B0001 module类型错误；字符串类型会直接报参数类型错误。
const MODULE_TYPES = [1, 3, 2];

/** 后台直连读商机列表：支持翻页，pageSize × pages 条。 */
export async function listOpportunities({pageSize = 20, pages = 3} = {}) {
  const tried = [];
  for (const moduleType of MODULE_TYPES) {
    const collected = [];
    const seen = new Set();
    let firstReplyOk = false;
    for (let pageNo = 1; pageNo <= Math.max(1, pages); pageNo += 1) {
      const reply = await mtopRequest(LIST_API,
        {moduleType, opportunityType: OPPORTUNITY_TYPE, pageNo, pageSize});
      if (!reply.ok) {
        tried.push({api: LIST_API, moduleType, pageNo, found: 0,
          ok: false, error: reply.error || reply.ret || ""});
        if (pageNo === 1) break;
        continue;
      }
      firstReplyOk = true;
      const rows = extractOpportunities(reply.result);
      tried.push({api: LIST_API, moduleType, pageNo, found: rows.length, ok: true, error: ""});
      let added = 0;
      for (const row of rows) {
        if (seen.has(row.opportunityId)) continue;
        seen.add(row.opportunityId);
        collected.push(row);
        added += 1;
      }
      // 这一页不足 pageSize 说明已经到底
      if (rows.length < pageSize || !added) break;
      await new Promise((resolve) => setTimeout(resolve, 120));
    }
    if (firstReplyOk && collected.length) {
      return {rows: collected, moduleType, tried};
    }
    if (!firstReplyOk && tried.some((row) => row.moduleType === moduleType
        && !/BIZPARAM|PARAM_MISSED|moduleType/i.test(String(row.error || "")))) {
      break;
    }
  }
  return {rows: [], moduleType: null, tried};
}

export async function itemsOf(opportunityId, pageSize = 50) {
  const reply = await mtopRequest(ITEMS_API,
    {opportunityType: OPPORTUNITY_TYPE, opportunityId: String(opportunityId), pageNo: 1, pageSize});
  if (!reply.ok) return {items: [], error: reply.error || reply.ret || "call_failed"};
  return {items: extractItems(reply.result), error: ""};
}

/** 判断平台业务层是否真的成功：mtop 的 ret=SUCCESS 只代表 HTTP 层通了，
 *  业务层要看 data.success / data.msgCode（例如 OPPORTUNITY_REPORT_QUOTA_EXCEEDED 就是额度超了）。 */
export function judgeMtopResult(body) {
  const data = body && body.data;
  if (!data || typeof data !== "object") {
    return {ok: false, msgCode: "", msgInfo: "平台无返回数据"};
  }
  const msgCode = String(data.msgCode || "");
  const msgInfo = String(data.msgInfo || "");
  const badCode = msgCode && !/^(SUCCESS|0)$/i.test(msgCode);
  if (data.success === false || badCode) {
    return {ok: false, msgCode, msgInfo: msgInfo || msgCode || "平台返回失败"};
  }
  if (data.success === true || data.data === true) return {ok: true, msgCode, msgInfo};
  return {ok: Boolean(data.data), msgCode, msgInfo};
}

/** 提报：平台单次最多 50 个 itemIds，超出自动拆批；额度超了要如实报失败。 */
export async function reportItems(opportunityId, itemIds) {
  const CHUNK = 50;
  const results = [];
  for (let index = 0; index < itemIds.length; index += CHUNK) {
    const chunk = itemIds.slice(index, index + CHUNK);
    const reply = await mtopRequest(REPORT_API,
      {itemIds: chunk.join(","), opportunityIds: String(opportunityId),
        opportunityType: OPPORTUNITY_TYPE}, {timeout: 25000});
    const body = reply.result || {};
    const verdict = judgeMtopResult(body);
    results.push({count: chunk.length, ok: Boolean(reply.ok) && verdict.ok,
      ret: Array.isArray(body.ret) ? String(body.ret[0]) : "",
      msgCode: verdict.msgCode, msgInfo: verdict.msgInfo,
      error: reply.error || "", data: body.data || null});
    if (!results[results.length - 1].ok) break;
  }
  const okAll = results.length > 0 && results.every((row) => row.ok);
  const firstBad = results.find((row) => !row.ok) || {};
  return {ok: okAll, batches: results.length, total: results.reduce((sum, row) => sum + row.count, 0),
    results, ret: results[results.length - 1]?.ret || "",
    msgCode: firstBad.msgCode || "", msgInfo: firstBad.msgInfo || "",
    error: firstBad.error || ""};
}

export async function quotaOf() {
  const reply = await mtopRequest(QUOTA_API, {opportunityType: OPPORTUNITY_TYPE});
  const data = (reply.result && reply.result.data) || {};
  return {limit: Number(data.quota || 0), used: Number(data.used || 0),
    remaining: Number(data.remaining || 0)};
}

