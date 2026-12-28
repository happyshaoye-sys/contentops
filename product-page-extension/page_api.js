// 页面主世界（MAIN world）里运行的商机接口实现：注入页面后优先用页面自带的 mtop SDK（自动签名），
// 没有 SDK 时自己用 _m_h5_tk cookie + md5 算 sign 直接 fetch，两条路都能拿到数据。
// 注意：本函数会被 chrome.scripting.executeScript({world:"MAIN"}) 序列化执行，不能引用外部变量。

export function pageOpportunityApi(payload, directRequest) {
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
    if (directRequest) return directRequest(api, data, {timeout});
    const mtop = sdk();
    if (mtop && typeof mtop.request === "function") {
      const viaSdk = await new Promise((resolve) => {
        let done = false;
        const finish = (value) => { if (!done) { done = true; clearTimeout(timer); resolve(value); } };
        const timer = setTimeout(() => finish({error: "timeout"}), timeout);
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
      if (viaSdk.ok || api.endsWith(".item.report")) return viaSdk;
      const viaFetch = await fetchMtop(api, data);
      if (viaFetch.ok) return viaFetch;
      return viaSdk;
    }
    return fetchMtop(api, data);
  };

  // 直连与 MAIN world 共用解析和校验。只读取已知列表容器，避免误收推荐、关联卡片等嵌套数据。
  const listApi = "mtop.alibaba.spo.opportunity.list.query";
  const itemApi = "mtop.alibaba.spo.opportunity.related.item.list.query";
  const reportApi = "mtop.alibaba.spo.opportunity.item.report";
  const quotaApi = "mtop.alibaba.spo.opportunity.seller.report.quota.query";
  const clean = (value) => typeof value === "string" ? value.trim() : "";
  const idOf = (value) => (typeof value === "string" || Number.isSafeInteger(value))
    && /^[1-9]\d*$/.test(String(value)) ? String(value) : "";
  const responseError = (body) => {
    const data = body?.data;
    const ret = String(body?.ret?.[0] || "");
    if (ret && !/^SUCCESS\b/i.test(ret)) return ret;
    if (!data || data.success === false || (data.msgCode && !/^(SUCCESS|0)$/i.test(data.msgCode))) {
      return data?.msgInfo || data?.msgCode || "平台没有返回有效数据";
    }
    return "";
  };
  const listOf = (body, field) => {
    const data = body?.data;
    const entries = [data?.data, data?.result, data].flatMap((node) =>
      [node, node?.[field], node?.list, node?.data]).filter(Array.isArray);
    const lists = [...new Set(entries)];
    return lists.length === 1 ? lists[0] : null;
  };
  const ownerId = (row) => idOf(row?.opportunityId ?? row?.oppId);
  const ownerName = (row) => clean(row?.opportunityTitle ?? row?.opportunityName);
  const sameOwner = (node, id, name) =>
    [node?.opportunityId, node?.oppId].every((value) => value === undefined || idOf(value) === id)
    && [node?.opportunityTitle, node?.opportunityName].every((value) =>
      value === undefined || !name || clean(value) === name)
    && (node?.opportunityType === undefined || Number(node.opportunityType) === OPTYPE);

  const extractOpportunities = (body) => {
    const rows = [];
    for (const node of listOf(body, "opportunityList") || []) {
      const opportunityId = ownerId(node);
      const name = ownerName(node) || clean(node?.name);
      if (!opportunityId || !name || !sameOwner(node, opportunityId, name)) continue;
      const pics = Array.isArray(node.tfPics) ? node.tfPics.map(clean).filter(Boolean).slice(0, 3) : [];
      rows.push({opportunityId, name, cover: pics[0] || "", pics,
        desc: clean(node.opportunityDesc).slice(0, 200),
        labels: node.labelList?.length || Number(node.labelCount ?? node.rightNum ?? node.rightsCount) || 0});
    }
    return rows;
  };
  const listOpportunities = async (pageSize, pages) => {
    const tried = [];
    const rows = new Map();
    const result = {api: listApi, moduleType: 1, tried, rows: []};
    for (let pageNo = 1; pageNo <= Math.min(10, Math.max(1, pages)); pageNo++) {
      const reply = await callMtop(listApi, {moduleType: 1, opportunityType: OPTYPE, pageNo, pageSize});
      const error = reply.error || responseError(reply.result);
      const list = error ? [] : extractOpportunities(reply.result);
      tried.push({api: listApi, moduleType: 1, pageNo, found: list.length, ok: !error, error});
      if (error) return {...result, error, unavailable: true};
      const size = rows.size;
      for (const row of list) {
        if (rows.has(row.opportunityId) && rows.get(row.opportunityId).name !== row.name) {
          return {...result, error: "同一商机 ID 对应多个趋势名称，请重新读取"};
        }
        rows.set(row.opportunityId, {...row, page: pageNo});
      }
      if (list.length < pageSize || rows.size === size) break;
      await sleep(120);
    }
    return {...result, rows: [...rows.values()]};
  };

  const extractDetail = (body, opportunityId, targetKey) => {
    const invalid = (error) => ({items: [], error});
    const list = listOf(body, "itemList");
    if (!list) return invalid("未识别商机商品列表");
    const data = body.data;
    const items = new Map();
    let name = targetKey;
    for (const node of list) {
      name ||= ownerName(node);
      // 以平台逐行回显为依据。请求参数不能充当商品归属证据。
      if (!opportunityId || !name || ownerId(node) !== opportunityId || ownerName(node) !== name
          || !sameOwner(node, opportunityId, name)) {
        return invalid("候选商品缺少商机归属或与目标趋势不符，请重新读取");
      }
      const itemId = idOf(node.itemId ?? node.itemID);
      const title = clean(node.itemTitle ?? node.title ?? node.name);
      if (itemId.length < 6 || !title || items.has(itemId)
          || (node.itemID !== undefined && idOf(node.itemID) !== itemId)) {
        return invalid("候选商品 ID 或标题缺失、冲突或重复，请重新读取");
      }
      const operations = Array.isArray(node.operations)
        ? node.operations.map((row) => String(row?.url || row?.name || "")) : [];
      const reportStatusName = clean(node.reportStatusName);
      const reason = ["auditReason", "rejectReason", "reportReason", "reason", "feedbackRemark",
        "statusDesc", "failReason", "auditMsg", "itemAuditDesc"].map((key) => clean(node[key])).find(Boolean) || "";
      const disabled = Boolean(node.disabled) || node.canReport === false;
      const reported = Boolean(node.reported) || operations.some((op) => /CANCEL_REPORT|撤销/.test(op))
        || (reportStatusName ? reportStatusName !== "未提报"
          : String(node.reportStatus) !== "-1" && !operations.some((op) => /^(REPORT|提报)$/.test(op)));
      const picture = [node.itemPic, node.itemPicUrl, node.mainPicUrl, node.itemImageUrl, node.picUrl]
        .map(clean).find((url) => /^(?:https?:)?\/\/[^/\s]+\/\S+$/i.test(url)) || "";
      items.set(itemId, {opportunityId: ownerId(node), itemId, title, operations, reported, disabled,
        image_url: picture.startsWith("//") ? "https:" + picture : picture,
        reportStatus: node.reportStatus ?? null, reportStatusName, reason: reason.slice(0, 120)});
    }
    if (![body, data, data.data, data.result].every((node) => sameOwner(node, opportunityId, name))) {
      return invalid("平台返回的商机与目标趋势不符，请重新读取");
    }
    return {items: [...items.values()], opportunityId, error: ""};
  };
  // 只做检索词拆分，品类、同义词及风格匹配由中台统一判定。
  const searchFeature = (title) => {
    const name = clean(title).toLowerCase().replace(/\s+/g, "");
    const noun = name.match(/(?:保暖内衣|肌底衣|塑身衣|三角裤|平角裤|家居服|家居裤|打底衫|连衣裙|半身裙|牛仔裤|阔腿裤|羽绒服|针织衫|羊毛衫|文胸|内衣|胸贴|抹胸|内裤|睡衣|睡裙|睡袍|棉服|大衣|风衣|外套|夹克|卫衣|毛衣|衬衫|t恤|马甲|西装|套装|背心|吊带|开衫|上衣|袜|裙|裤|鞋|靴|包|帽)$/);
    return noun ? name.slice(0, noun.index) || name : "";
  };
  const itemsOf = async (opportunityId, pageSize = 100, targetKey = "", itemId = "") => {
    if (!idOf(opportunityId)) return {items: [], error: "商机 ID 无效"};
    const rows = new Map();
    let itemTitle = itemId ? "" : searchFeature(targetKey);
    let pageNo = 1;
    pageSize = itemId ? 10 : Math.min(100, Math.max(1, Math.floor(pageSize) || 100));
    for (let request = 0; request < 3; request++) {
      const query = {opportunityType: OPTYPE, opportunityId, pageNo, pageSize};
      if (itemTitle) query.itemTitle = itemTitle;
      if (itemId) query.itemId = itemId;
      const reply = await callMtop(itemApi, query);
      const error = reply.error || responseError(reply.result);
      if (error) {
        if (pageNo === 1 && pageSize > 50 && /page.?size|每页|分页大小/i.test(error)) {
          pageSize = 50;
          continue;
        }
        return {items: [], error, unavailable: true};
      }
      const detail = extractDetail(reply.result, opportunityId, targetKey);
      if (detail.error || itemId || !targetKey) return {...detail, via: reply.via};
      if (!detail.items.length && pageNo === 1 && itemTitle) {
        itemTitle = "";
        continue;
      }
      for (const row of detail.items) {
        const previous = rows.get(row.itemId);
        if (previous && (previous.title !== row.title || previous.reported !== row.reported
            || previous.disabled !== row.disabled || previous.reportStatusName !== row.reportStatusName)) {
          return {items: [], error: "同一商品在不同页的标题或提报状态冲突，请重新读取"};
        }
        rows.set(row.itemId, row);
      }
      const data = reply.result.data;
      const meta = data.data || data.result || data;
      const size = Number(meta.pageSize || data.pageSize || pageSize);
      const total = Number(meta.total ?? data.total);
      if (!detail.items.length || meta.hasNext === false || rows.size >= total
          || (detail.items.length < size && !(total > rows.size || meta.hasNext === true))) break;
      if (size > 0 && size < pageSize) pageSize = size;
      pageNo++;
      if (request < 2) await sleep(120);
    }
    return {items: [...rows.values()], opportunityId, error: ""};
  };
  const quotaOf = async () => {
    const reply = await callMtop(quotaApi, {opportunityType: OPTYPE});
    if (reply.error || responseError(reply.result)) return null;
    const data = reply.result.data;
    const node = data.data ?? data.result ?? data;
    const values = [node.quota ?? node.limit, node.used, node.remaining];
    if (!values.every((v) => /^\d+$/.test(String(v)) && Number.isSafeInteger(Number(v)))) return null;
    const [limit, used, remaining] = values.map(Number);
    return used + remaining <= limit ? {limit, used, remaining} : null;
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
    return {rows: out, quota: await quotaOf()};
  };

  const verdict = (body) => {
    const error = responseError(body);
    const data = body?.data;
    const ok = !error && data?.data !== false && (data?.success === true || data?.data === true);
    return {ok, msgCode: String(data?.msgCode || ""), msgInfo: error || data?.msgInfo || (ok ? "" : "未收到成功回执")};
  };
  const reportItems = async () => {
    const {itemIds, productTitles} = payload;
    const dailyMax = Number(payload.daily_max);
    const opportunityId = idOf(payload.opportunityId);
    const targetKey = clean(payload.targetKey);
    const stop = (error, unavailable = false) => ({ok: false, verified: false, error, unavailable});
    if (!opportunityId || !targetKey || !Array.isArray(itemIds) || !itemIds.length
        || !Array.isArray(productTitles) || itemIds.length !== productTitles.length
        || new Set(itemIds).size !== itemIds.length
        || itemIds.some((id, i) => typeof id !== "string" || idOf(id).length < 6 || !clean(productTitles[i]))) {
      return stop("缺少准确的趋势名、商机 ID 或一一对应的商品 ID 和标题，请重新读取清单后提报");
    }
    if (!Number.isSafeInteger(dailyMax) || dailyMax <= 0) return stop("缺少有效的每日提报上限");
    // 先核对完整计划，全部通过后才拆批，避免前一批已写入，后一批才发现串错。
    const listed = await listOpportunities(20, 10);
    if (listed.error) return stop(listed.error, listed.unavailable);
    if (!listed.rows.some((row) => row.opportunityId === opportunityId && row.name === targetKey)) {
      return stop("当前商机列表中未找到完全对应的趋势名和商机 ID，请重新读取清单");
    }
    const detail = await itemsOf(opportunityId, 100, targetKey);
    if (detail.error) return stop(detail.error, detail.unavailable);
    const candidates = new Map(detail.items.map((row) => [row.itemId, row]));
    for (const [i, id] of itemIds.entries()) {
      const row = candidates.get(id);
      if (!row || row.disabled || row.reported || clean(productTitles[i]) !== row.title) {
        return stop("商品 " + id + " 未找到、不可提报或标题与任务不一致，请重新读取");
      }
    }
    const results = [];
    const verifiedItemIds = [];
    const failed = (error, extra = {}) => ({...stop(error), results, verifiedItemIds,
      batches: results.length, total: verifiedItemIds.length, ...extra});
    for (let i = 0; i < itemIds.length; i += 50) {
      const quota = await quotaOf();
      if (!quota) return failed("未取得有效的平台额度，已停止提报", {unavailable: i === 0});
      if (Math.min(quota.remaining, dailyMax - quota.used) < itemIds.length - i) {
        return failed("平台剩余额度或每日上限不足，已停止提报",
          {quota, msgCode: "OPPORTUNITY_REPORT_QUOTA_EXCEEDED"});
      }
      const chunk = itemIds.slice(i, i + 50);
      const reply = await callMtop(reportApi,
        {itemIds: chunk.join(","), opportunityIds: opportunityId, opportunityType: OPTYPE}, 25000);
      const body = reply.result || {};
      const status = verdict(body);
      results.push({...status, count: chunk.length, ok: Boolean(reply.ok) && status.ok,
        ret: String(body.ret?.[0] || ""), error: reply.error || "", data: body.data || null});
      if (!results.at(-1).ok) {
        return failed(reply.error || status.msgInfo, {msgCode: status.msgCode, msgInfo: reply.error || status.msgInfo});
      }
      // 写入仅执行一次。每个商品都须由同一趋势的按 ID 查询确认，不能从批次总数推断成功。
      for (const id of chunk) {
        const checked = await itemsOf(opportunityId, 10, targetKey, id);
        const row = checked.items.find((entry) => entry.itemId === id);
        if (!row || row.title !== candidates.get(id).title
            || !/^(已提报|审核中|待审核|已通过|未通过|审核通过|审核未通过|已驳回)$/.test(row.reportStatusName)) {
          return failed("商品 " + id + " 提报后未能按 ID 确认，请人工核对，勿重复提报");
        }
        verifiedItemIds.push(id);
      }
    }
    const last = results.at(-1);
    return {...last, verified: true, verifiedItemIds, results, batches: results.length,
      result: last.data, quota: await quotaOf(), total: verifiedItemIds.length};
  };

  // 纯解析入口供后台复用，保证序列化到页面的函数不依赖外部闭包。
  if (payload.mode === "parseList") return extractOpportunities(payload.body);
  if (payload.mode === "parseItems") return extractDetail(payload.body, payload.opportunityId, payload.targetKey).items;
  if (payload.mode === "verdict") return verdict(payload.body);

  const run = async () => {
    const mode = payload.mode || "discover";
    if (mode === "list" || mode === "discover") {
      const listed = await listOpportunities(Number(payload.pageSize || 20), Number(payload.pages || 3));
      if (mode === "list" || listed.error) return listed;
      const rows = [];
      for (const row of listed.rows.slice(0, Number(payload.maxCards || 12))) {
        const detail = payload.readProducts ? await itemsOf(row.opportunityId, 100, row.name) : {items: []};
        rows.push({...row, key: row.name, items: detail.items, error: detail.error || "",
          panelOpportunityId: detail.opportunityId || ""});
        await sleep(120);
      }
      return {...listed, rows, ok: true, total: listed.rows.length, quota: await quotaOf(), log};
    }
    if (mode === "items") {
      const detail = await itemsOf(payload.opportunityId, Number(payload.pageSize || 100), payload.targetKey);
      return {...detail, ok: !detail.error};
    }
    if (mode === "quota") return {quota: await quotaOf()};
    if (mode === "status") return {ok: true, ...await statusOf(payload.opportunityIds || [])};
    if (mode === "report") return reportItems();
    // 通用探索：payload.calls = [{api, data, label}]，逐个调用并把平台原始返回带回来。
    // 这样参数试错在服务端就能完成，不用反复改扩展。
    if (mode === "explore") {
      const results = [];
      for (const entry of (payload.calls || [])) {
        if (/\.item\.report$/i.test(String(entry.api).trim())) return {error: "请通过商机提报任务校验后提交"};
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
