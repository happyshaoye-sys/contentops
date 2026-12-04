"""加「接口录制钩子」：在弹层 iframe 的 MAIN world 里包一层 fetch/XHR，
把选片时触发的请求记下来（URL/method/body），给后续重放用。

注意：必须在 MAIN world 注入才拦得到页面自己的请求；isolated world 的 window.fetch 是另一个。
"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

anchor = "      if (waited === 2) {"
addition = """      if (waited === 1) {
        // 在弹层 iframe 的 MAIN world 里装接口录制器：人工点选那一刻的请求都会被记下来
        await chrome.scripting.executeScript({
          target: {tabId, allFrames: true},
          world: "MAIN",
          func: () => {
            if (window.__dshRecorder) return;
            window.__dshRecorder = [];
            const push = (entry) => {
              try {
                window.__dshRecorder.push(entry);
                if (window.__dshRecorder.length > 40) window.__dshRecorder.shift();
              } catch (error) { /* 忽略 */ }
            };
            const originalFetch = window.fetch;
            window.fetch = function (...args) {
              try {
                const target = args[0];
                const url = typeof target === "string" ? target : (target && target.url) || "";
                const init = args[1] || {};
                push({kind: "fetch", url: String(url).slice(0, 220), method: init.method || "GET",
                  body: String(init.body || "").slice(0, 400), at: Date.now()});
              } catch (error) { /* 忽略 */ }
              return originalFetch.apply(this, args);
            };
            const originalOpen = window.XMLHttpRequest.prototype.open;
            const originalSend = window.XMLHttpRequest.prototype.send;
            window.XMLHttpRequest.prototype.open = function (method, url, ...rest) {
              this.__dsh = {kind: "xhr", method: String(method || "GET"), url: String(url || "").slice(0, 220)};
              return originalOpen.call(this, method, url, ...rest);
            };
            window.XMLHttpRequest.prototype.send = function (body) {
              if (this.__dsh) push({...this.__dsh, body: String(body || "").slice(0, 400), at: Date.now()});
              return originalSend.call(this, body);
            };
          },
        }).catch(() => []);
      }
      if (waited === 2) {"""
if anchor in text and "__dshRecorder" not in text:
    text = text.replace(anchor, addition, 1)

# 收尾时把录到的请求写进回执
old2 = """    progress("勾选成片", Boolean(ready && ready.count),"""
new2 = """    const recorded = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      world: "MAIN",
      func: () => (window.__dshRecorder || []).slice(-12),
    }).then((rows) => (rows || []).map((row) => ({frameId: row.frameId, calls: row.result || []}))
      .filter((row) => (row.calls || []).length)).catch(() => []);
    progress("勾选成片", Boolean(ready && ready.count),"""
if old2 in text:
    text = text.replace(old2, new2, 1)

text = text.replace("        facts: {product_id: productId, video_path: videoPath, state: ready,\n          injected, card_pick: cardPick,",
                    "        facts: {product_id: productId, video_path: videoPath, state: ready,\n          injected, card_pick: cardPick, recorded,")

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| recorder:", text.count("__dshRecorder"), "| recorded:", text.count("recorded,"))
