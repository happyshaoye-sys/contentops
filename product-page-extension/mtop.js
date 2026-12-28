import {pageOpportunityApi} from "./page_api.js";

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

// 两种通道共用同一份商机解析、提交前复核和回执判断，后台只替换请求方式。
export function extractOpportunities(body) {
  return pageOpportunityApi({mode: "parseList", body});
}

export function extractItems(body, opportunityId, targetKey) {
  return pageOpportunityApi({mode: "parseItems", body, opportunityId, targetKey});
}

export function judgeMtopResult(body) {
  return pageOpportunityApi({mode: "verdict", body});
}

export function listOpportunities({pageSize = 20, pages = 3} = {}) {
  return pageOpportunityApi({mode: "list", pageSize, pages}, mtopRequest);
}

export function itemsOf(opportunityId, pageSize = 50, targetKey = "") {
  return pageOpportunityApi({mode: "items", opportunityId, pageSize, targetKey}, mtopRequest);
}

export function reportItems(opportunityId, itemIds, targetKey, productTitles) {
  return pageOpportunityApi({mode: "report", opportunityId, itemIds, targetKey, productTitles}, mtopRequest);
}

const QUOTA_API = "mtop.alibaba.spo.opportunity.seller.report.quota.query";

export async function quotaOf() {
  const reply = await mtopRequest(QUOTA_API, {opportunityType: OPPORTUNITY_TYPE});
  const data = (reply.result && reply.result.data) || {};
  return {limit: Number(data.quota || 0), used: Number(data.used || 0),
    remaining: Number(data.remaining || 0)};
}

