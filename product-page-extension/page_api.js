// 页面主世界（MAIN world）里运行的商机接口实现：注入页面后优先用页面自带的 mtop SDK（自动签名），
// 没有 SDK 时自己用 _m_h5_tk cookie + md5 算 sign 直接 fetch，两条路都能拿到数据。
// 注意：本函数会被 chrome.scripting.executeScript({world:"MAIN"}) 序列化执行，不能引用外部变量。

export function pageOpportunityApi(payload) {
  const OPTYPE = 14; // 商机发现
  const APP_KEY = "12574478";
  const log = [];
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  // ---------------- 标准 MD5（mtop sign = md5(token&t&appKey&data)） ----------------
  const md5 = (text) => {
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
        words[index >> 2] |= (utf8.charCodeAt(index) & 0xff) << ((index % 4) * 8);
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
        b = gg(b, c, d, a, words[index + 0] | 0, 20, -373897302);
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
        d = hh(d, a, b, c, words[index + 0] | 0, 11, -358537222);
        c = hh(c, d, a, b, words[index + 3] | 0, 16, -722521979);
        b = hh(b, c, d, a, words[index + 6] | 0, 23, 76029189);
        a = hh(a, b, c, d, words[index + 9] | 0, 4, -640364487);
        d = hh(d, a, b, c, words[index + 12] | 0, 11, -421815835);
        c = hh(c, d, a, b, words[index + 15] | 0, 16, 530742520);
        b = hh(b, c, d, a, words[index + 2] | 0, 23, -995338651);
        a = ii(a, b, c, d, words[index + 0] | 0, 6, -198630844);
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

  const cookieValue = (name) => {
    const match = String(document.cookie || "").match(new RegExp(`(?:^|;\\s*)${name}=([^;]*)`));
    return match ? decodeURIComponent(match[1]) : "";
  };

  /** 直接 fetch mtop（自己算 sign），不依赖页面是否有 SDK。 */
  const fetchMtop = async (api, data, retried = false) => {
    try {
      const rawToken = cookieValue("_m_h5_tk");
      const token = rawToken ? rawToken.split("_")[0] : "";
      const t = String(Date.now());
      const dataText = JSON.stringify(data || {});
      const sign = md5(`${token}&${t}&${APP_KEY}&${dataText}`);
      const query = new URLSearchParams({
        jsv: "2.6.1", appKey: APP_KEY, t, sign, api, v: "1.0",
        type: "originaljson", dataType: "json", data: dataText,
      });
      const response = await fetch(`https://h5api.m.taobao.com/h5/${api}/1.0/?${query.toString()}`,
        {credentials: "include"});
      const body = await response.json().catch(() => null);
      const ret = body && Array.isArray(body.ret) ? String(body.ret[0]) : "";
      if (!retried && /TOKEN_EMPTY|TOKEN_EXPIRED|TOKEN_EXOIRED|FAIL_SYS_TOKEN/i.test(ret)) {
        await sleep(400);
        return fetchMtop(api, data, true);
      }
      return {ok: Boolean(body && body.data), result: body, via: "fetch", ret};
    } catch (error) {
      return {error: "fetch_failed", detail: String((error && error.message) || error)};
    }
  };

  const sdk = () => globalThis.lib && globalThis.lib.mtop;

  const callMtop = async (api, data, timeout = 12000) => {
    const mtop = sdk();
    if (mtop && typeof mtop.request === "function") {
      const viaSdk = await new Promise((resolve) => {
        let done = false;
        const finish = (value) => { if (!done) { done = true; resolve(value); } };
        setTimeout(() => finish({error: "timeout"}), timeout);
        try {
          mtop.request(
            {api, v: "1.0", data, type: "GET", dataType: "json", timeout},
            (result) => finish({ok: true, result, via: "sdk"}),
            (error) => finish({error: "sdk_error",
              detail: String((error && (error.message || error.ret || error)) || "")}),
          );
        } catch (error) {
          finish({error: "throw", detail: String((error && error.message) || error)});
        }
      });
      if (viaSdk.ok) return viaSdk;
      const viaFetch = await fetchMtop(api, data);
      if (viaFetch.ok) return viaFetch;
      return viaSdk;
    }
    return fetchMtop(api, data);
  };

  // 1) 嗅探：包一层 mtop.request，点一次「搜索」把平台的列表接口名抓出来
  const sniffListApi = async () => {
    const mtop = sdk();
    const seen = [];
    let original = null;
    if (mtop && typeof mtop.request === "function") {
      original = mtop.request;
      mtop.request = function patched(params, ...rest) {
        try {
          if (params && params.api) {
            seen.push({api: String(params.api), data: JSON.stringify(params.data || {}).slice(0, 300)});
          }
        } catch { /* 忽略 */ }
        return original.apply(this, [params, ...rest]);
      };
    }
    try {
      const button = Array.from(document.querySelectorAll("button"))
        .find((node) => (node.textContent || "").trim() === "搜索" && node.offsetParent !== null);
      if (button) button.click();
      await sleep(4000);
    } finally {
      if (original) sdk().request = original;
    }
    const interesting = seen.filter((row) => /opportunity|trend/i.test(row.api)
      && !/related\.item|detail\.query|report|quota/i.test(row.api));
    return {calls: seen, candidates: interesting};
  };

  // 2) 商机列表：用嗅探到的接口名，或按候选名字逐个探
  const LIST_CANDIDATES = [
    "mtop.alibaba.spo.opportunity.list.query",
    "mtop.alibaba.spo.opportunity.query",
    "mtop.alibaba.spo.opportunity.page.query",
    "mtop.alibaba.spo.opportunity.search.query",
    "mtop.alibaba.spo.opportunity.card.list.query",
    "mtop.alibaba.spo.trend.opportunity.query",
    "mtop.alibaba.spo.opportunity.recommend.query",
  ];

  const extractOpportunities = (result) => {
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
          && (node.opportunityType === undefined || Number(node.opportunityType) === OPTYPE)) {
        const labelNames = node.labelNames || node.rights || node.labels || null;
        found.push({
          opportunityId: String(id),
          name: String(name),
          labels: Number(node.labelCount ?? node.rightNum ?? node.rightsCount ?? 0) || 0,
          labelNames: Array.isArray(labelNames) ? labelNames.map((row) => String(row)).slice(0, 6) : null,
        });
      }
      for (const key of Object.keys(node)) walk(node[key], depth + 1);
    };
    walk(result, 0);
    const seen = new Set();
    return found.filter((row) => (seen.has(row.opportunityId) ? false : seen.add(row.opportunityId)));
  };

  const listOpportunities = async (pageSize = 20) => {
    const sniff = await sniffListApi();
    const apis = [];
    for (const row of (sniff.candidates || [])) if (!apis.includes(row.api)) apis.push(row.api);
    for (const api of LIST_CANDIDATES) if (!apis.includes(api)) apis.push(api);
    // moduleType 是平台的必填业务参数，先按最可能的几种取值试，命中就用
    const MODULE_TYPES = [1, 3, 2];
    const tried = [];
    for (const api of apis.slice(0, 10)) {
      for (const moduleType of MODULE_TYPES) {
        const reply = await callMtop(api, {moduleType, opportunityType: OPTYPE,
          pageNo: 1, pageSize});
        const retText = Array.isArray(reply.result?.ret) ? String(reply.result.ret[0]) : "";
        const rows = reply.ok ? extractOpportunities(reply.result) : [];
        tried.push({api, moduleType, via: reply.via || "", ok: Boolean(reply.ok),
          error: reply.error || retText, found: rows.length});
        if (rows.length) return {api, moduleType, rows, tried, sniffCalls: (sniff.calls || []).length};
        // 参数不对就别在这个 moduleType 上耗时间：只有“参数缺失”类错误才继续试下一个
        if (!/BIZPARAM|PARAM_MISSED|moduleType/i.test(retText) && !reply.ok) break;
      }
    }
    return {api: "", moduleType: "", rows: [], tried, sniffCalls: (sniff.calls || []).length};
  };

  // 3) 某个商机的可提报商品（带平台审核状态）
  const itemsOf = async (opportunityId, pageSize = 50) => {
    const reply = await callMtop("mtop.alibaba.spo.opportunity.related.item.list.query",
      {opportunityType: OPTYPE, opportunityId: String(opportunityId), pageNo: 1, pageSize});
    if (!reply.ok) return {error: reply.error || reply.ret || "call_failed", items: []};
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
          ? node.operations.map((row) => String(row && (row.url || row.name) || "")).slice(0, 4) : [];
        items.push({
          itemId: String(id),
          title: String(title || "").slice(0, 80),
          reportStatus: node.reportStatus === undefined ? null : Number(node.reportStatus),
          reportStatusName: String(node.reportStatusName || ""),
          autoAuditPassed: node.autoAuditPassed === undefined ? "" : String(node.autoAuditPassed),
          operations,
          reported: Boolean(node.reported || node.reportStatus === 1),
        });
      }
      for (const key of Object.keys(node)) walk(node[key], depth + 1);
    };
    walk(reply.result, 0);
    const seen = new Set();
    return {items: items.filter((row) => (seen.has(row.itemId) ? false : seen.add(row.itemId))),
      error: "", via: reply.via || ""};
  };

  // 3b) 审核状态汇总 + 平台额度（用于回查，不需要再人工点通过/驳回）
  const statusOf = async (opportunityIds) => {
    const out = [];
    for (const opportunityId of opportunityIds) {
      const detail = await itemsOf(opportunityId, Number(payload.pageSize || 50));
      const counts = {};
      let reported = 0;
      for (const item of detail.items || []) {
        const name = item.reportStatusName || (item.reportStatus === null ? "未提报" : `状态${item.reportStatus}`);
        counts[name] = (counts[name] || 0) + 1;
        if ((item.operations || []).some((op) => /CANCEL_REPORT|撤销/.test(op))) reported += 1;
        else if (item.reportStatus && Number(item.reportStatus) !== 0) reported += 1;
      }
      out.push({opportunityId, counts, reported,
        sample: (detail.items || []).slice(0, 5).map((item) => `${item.itemId}:${item.reportStatusName || "-"}`)});
      await sleep(120);
    }
    const quotaReply = await callMtop("mtop.alibaba.spo.opportunity.seller.report.quota.query",
      {opportunityType: OPTYPE});
    const quotaData = (quotaReply.result && quotaReply.result.data) || {};
    return {rows: out, quota: {
      limit: Number(quotaData.quota || 0), used: Number(quotaData.used || 0),
      remaining: Number(quotaData.remaining || 0),
    }};
  };

  // 4) 提报：平台单次 item.report 最多 50 个 itemIds，超出就由这里自动拆批，前端不感知
  const reportItems = async (opportunityId, itemIds) => {
    const CHUNK = 50;
    const chunks = [];
    for (let index = 0; index < itemIds.length; index += CHUNK) {
      chunks.push(itemIds.slice(index, index + CHUNK));
    }
    const results = [];
    for (const chunk of chunks) {
      const reply = await callMtop("mtop.alibaba.spo.opportunity.item.report",
        {itemIds: chunk.join(","), opportunityIds: String(opportunityId), opportunityType: OPTYPE}, 20000);
      const body = reply.result || {};
      const dataNode = body.data || {};
      // 业务层判定：ret=SUCCESS 只代表 HTTP 通了，额度超了之类要看 data.msgCode / data.success
      const msgCode = String(dataNode.msgCode || "");
      const msgInfo = String(dataNode.msgInfo || "");
      const badCode = msgCode && !/^(SUCCESS|0)$/i.test(msgCode);
      const success = !badCode && dataNode.success !== false
        && (dataNode.success === true || dataNode.data === true || Boolean(reply.ok));
      results.push({count: chunk.length, ok: Boolean(reply.ok) && success,
        ret: Array.isArray(body.ret) ? String(body.ret[0]) : "",
        msgCode, msgInfo, data: dataNode || null});
      if (!results[results.length - 1].ok) break;
    }
    const okAll = results.length > 0 && results.every((row) => row.ok);
    const firstBad = results.find((row) => !row.ok) || {};
    return {ok: okAll, batches: results.length, total: results.reduce((sum, row) => sum + row.count, 0),
      results, result: results[results.length - 1]?.data || null,
      msgCode: firstBad.msgCode || "", msgInfo: firstBad.msgInfo || "",
      ret: results[results.length - 1]?.ret || ""};
  };

  // 4b) 从卡片 DOM 的 React 数据里取商机 ID（列表接口拿不到时的第二条路）
  const opportunityIdsFromDom = (titles) => {
    const buttons = Array.from(document.querySelectorAll("button"))
      .filter((node) => (node.textContent || "").trim() === "提报" && node.offsetParent !== null);
    const findId = (node, depth) => {
      if (!node || depth > 5) return "";
      if (typeof node === "object") {
        try {
          if (node.opportunityId) return String(node.opportunityId);
          if (node.opportunity_id) return String(node.opportunity_id);
        } catch { /* 忽略 */ }
        for (const key of Object.keys(node)) {
          if (key === "return" || key === "child" || key === "sibling" || key === "stateNode") continue;
          const found = findId(node[key], depth + 1);
          if (found) return found;
        }
      }
      return "";
    };
    const out = [];
    for (let index = 0; index < buttons.length; index += 1) {
      const button = buttons[index];
      let id = "";
      for (let node = button; node && node !== document.body && !id; node = node.parentElement) {
        for (const key of Object.keys(node)) {
          if (!key.startsWith("__reactProps") && !key.startsWith("__reactFiber")) continue;
          id = findId(node[key], 0);
          if (id) break;
        }
      }
      // 卡片标题：向上找到包含权益标签的容器，取第一段文字
      let title = "";
      let container = button;
      for (let step = 0; step < 8 && container.parentElement; step += 1) {
        container = container.parentElement;
        const textNow = (container.textContent || "").replace(/\s+/g, " ").trim();
        if (/首猜扶持|新品专属扶持|关注tab/.test(textNow)) {
          title = textNow.split(/首猜扶持|新品专属扶持|关注tab/)[0].trim().slice(0, 60);
          break;
        }
      }
      out.push({index, opportunityId: id, title});
    }
    return {buttons: out.length, rows: out,
      wanted: (titles || []).length};
  };

  const run = async () => {
    const mode = payload.mode || "discover";
    if (mode === "ids") {
      return {ok: true, ...opportunityIdsFromDom(payload.titles || [])};
    }
    if (mode === "discover") {
      const listed = await listOpportunities(Number(payload.pageSize || 20));
      log.push(`列表接口：${listed.api || "未找到"}（嗅探到 ${listed.sniffCalls} 个 SDK 调用）`);
      const out = [];
      const maxCards = Number(payload.maxCards || 12);
      for (const row of listed.rows.slice(0, maxCards)) {
        const detail = payload.readProducts ? await itemsOf(row.opportunityId) : {items: [], error: ""};
        out.push({key: row.name, opportunityId: row.opportunityId, labels: row.labels,
          items: detail.items || [], error: detail.error || ""});
        await sleep(120);
      }
      return {ok: true, api: listed.api, tried: listed.tried, rows: out, total: listed.rows.length, log};
    }
    if (mode === "items") {
      const detail = await itemsOf(payload.opportunityId, Number(payload.pageSize || 50));
      return {ok: true, items: detail.items, error: detail.error, via: detail.via || ""};
    }
    if (mode === "status") {
      const result = await statusOf(payload.opportunityIds || []);
      return {ok: true, ...result};
    }
    if (mode === "report") {
      const reply = await reportItems(payload.opportunityId, payload.itemIds || []);
      return {ok: Boolean(reply.ok), batches: reply.batches || 0, total: reply.total || 0,
        results: reply.results || [], result: reply.result || null,
        error: reply.error || "", via: reply.via || "", ret: reply.ret || ""};
    }
    // 通用探索：payload.calls = [{api, data, label}]，逐个调用并把平台原始返回带回来。
    // 这样参数试错在服务端就能完成，不用反复改扩展。
    if (mode === "explore") {
      const results = [];
      for (const entry of (payload.calls || [])) {
        const reply = await callMtop(entry.api, entry.data || {}, Number(payload.timeout || 12000));
        const body = reply.result || {};
        const retText = Array.isArray(body.ret) ? String(body.ret[0]) : "";
        const dataNode = body.data || null;
        results.push({
          label: entry.label || entry.api,
          api: entry.api,
          data: entry.data || {},
          via: reply.via || "",
          ok: Boolean(reply.ok),
          ret: retText || reply.ret || reply.error || "",
          keys: dataNode && typeof dataNode === "object" ? Object.keys(dataNode).slice(0, 12) : [],
          sample: dataNode ? JSON.stringify(dataNode).slice(0, 600) : "",
        });
        await sleep(150);
      }
      return {ok: true, results};
    }
    return {error: "unknown_mode"};
  };

  return run();
}
