"""页面加载诊断：开 tab + CDP Network，记录失败/非 2xx 请求，判断 SPA 卡在哪一步。

动作 `buyershow_page_diag`，payload: {url, seconds}
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")


def patch(path, pairs):
    file = pathlib.Path(path)
    text = file.read_text(encoding="utf-8")
    for old, new, label in pairs:
        assert old in text, f"{path} 锚点没找到：{label}"
        text = text.replace(old, new, 1)
        print(f"  ✓ {path} {label}")
    file.write_text(text, encoding="utf-8")


impl = '''/** 页面加载诊断：抓失败/非 2xx 请求，定位 SPA 卡住的原因。 */
async function runBuyershowPageDiag(item, config, payload) {
  const url = String(payload.url || "https://qn.taobao.com/home.htm/content-center/unifiedPublishContent");
  const seconds = Math.max(5, Math.min(90, Number(payload.seconds) || 20));
  const events = [];
  let tabId = 0;
  const onEvent = (source, method, params) => {
    if (source.tabId !== tabId) return;
    try {
      if (method === "Network.responseReceived") {
        const status = params.response && params.response.status;
        if (status && status >= 400) {
          events.push({kind: "http", status, url: String(params.response.url || "").slice(0, 150),
            type: params.type || ""});
        }
      } else if (method === "Network.loadingFailed") {
        events.push({kind: "failed", error: String(params.errorText || "").slice(0, 80),
          type: params.type || ""});
      } else if (method === "Network.requestWillBeSent") {
        const target = String(params.request && params.request.url || "");
        if (events.length < 120) {
          events.push({kind: "req", method: params.request.method, url: target.slice(0, 150)});
        }
      }
    } catch (error) { /* 忽略 */ }
  };
  try {
    const tab = await chrome.tabs.create({url, active: true});
    tabId = tab.id;
    await waitForTab(tabId, 45000).catch(() => {});
    await chrome.debugger.attach({tabId}, "1.3");
    chrome.debugger.onEvent.addListener(onEvent);
    await chrome.debugger.sendCommand({tabId}, "Network.enable", {}).catch(() => {});
    await chrome.debugger.sendCommand({tabId}, "Page.enable").catch(() => {});
    await chrome.windows.update(tab.windowId, {focused: true}).catch(() => {});
    await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
    await chrome.debugger.sendCommand({tabId}, "Emulation.setFocusEmulationEnabled",
      {enabled: true}).catch(() => {});
    // 重载一次，从导航开始抓
    await chrome.tabs.reload(tabId).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, seconds * 1000));
    const state = await chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const body = (document.body.innerText || "").replace(/\\s+/g, " ");
        return {url: location.href, readyState: document.readyState,
          loading: /加载中/.test(body), hasTitle: Boolean(document.querySelector('input[placeholder*="标题"]')),
          sample: body.slice(0, 200)};
      },
    }).then((rows) => (rows || [])[0]?.result || {}).catch(() => ({}));
    chrome.debugger.onEvent.removeListener(onEvent);
    try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
    const failures = events.filter((row) => row.kind !== "req");
    const interesting = events.filter((row) => row.kind === "req"
      && /content|publish|microapp|unified|seed|pcdc|api/i.test(String(row.url || "")));
    await report(config, item.rpa_id, {
      state: "ok",
      message: `页面诊断：${state.loading ? "仍卡加载中" : "已就绪"}"
        + `｜请求 ${events.filter((row) => row.kind === "req").length} 条，失败 ${failures.length} 条`,
      facts: {url, state, failures: failures.slice(0, 25),
        requests: interesting.slice(0, 30)},
    });
  } catch (error) {
    try {
      chrome.debugger.onEvent.removeListener(onEvent);
      await chrome.debugger.detach({tabId}).catch(() => {});
    } catch { /* 忽略 */ }
    await report(config, item.rpa_id, {
      state: "failed", error_type: "buyershow_diag_failed",
      message: `诊断失败：${String(error.message || error).slice(0, 160)}`,
      facts: {url, events: events.slice(-20)},
    });
  }
}

'''

patch("product-page-extension/background.js", [
    ("""/** 买家秀 · 种草发布页填表。dry_run=true 只填表不发布。 */""",
     impl + """/** 买家秀 · 种草发布页填表。dry_run=true 只填表不发布。 */""", "实现"),
    ("""  if (item.action === "buyershow_publish") {""",
     """  if (item.action === "buyershow_page_diag") {
    await runBuyershowPageDiag(item, config, payload);
    return;
  }
  if (item.action === "buyershow_publish") {""", "分发"),
])

patch("contentops/engine.py", [
    ("""def enqueue_buyershow_publish(connection, shop_id, product_id, keyword, title, body,""",
     '''def enqueue_buyershow_page_diag(connection, shop_id, url, seconds=20):
    """买家秀：诊断某个页面加载（抓失败请求）。"""
    payload = {"module": "content", "shop_id": shop_id, "url": str(url), "seconds": int(seconds)}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'buyershow_page_diag', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "买家秀 · 页面诊断", "排队", detail=str(url)[:160])
    return rpa_id


def finish_buyershow_page_diag(connection, row, result):
    state = str((result or {}).get("state") or "failed")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state != "failed" else "failed",
                        json.dumps(_trim_result(result), ensure_ascii=False)[:60000], db.now(),
                        row["rpa_id"]))
    db.log(connection, row["shop_id"], "rpa", "买家秀 · 页面诊断",
           "成功" if state != "failed" else "失败",
           detail=str((result or {}).get("message") or "")[:300])
    return state != "failed", str((result or {}).get("message") or "")[:200]


def enqueue_buyershow_publish(connection, shop_id, product_id, keyword, title, body,''', "enqueue/finish"),
    ("""    if row["action"] == "buyershow_publish":""",
     """    if row["action"] == "buyershow_page_diag":
        return finish_buyershow_page_diag(connection, dict(row), result)
    if row["action"] == "buyershow_publish":""", "分发"),
])
print("done")
