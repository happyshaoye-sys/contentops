"""发布页就绪：延长到 60s，失败时用 CDP 截图存证（data/_shots），并 dump 每帧 URL。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")


def sub(old, new, label):
    global text
    assert old in text, f"锚点没找到：{label}"
    text = text.replace(old, new, 1)
    print(f"  ✓ {label}")


sub("""    for (let tick = 0; tick < 12 && !ready.ok; tick += 1) {""",
    """    for (let tick = 0; tick < 24 && !ready.ok; tick += 1) {""", "延长到 60s")

sub("""    if (!ready.ok) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "buyershow_publish_not_ready",
        message: `种草发布页 30s 内没就绪：${(framesInfo[0] || {}).sample || ""}`.slice(0, 400),
        facts: {url, tab_url: "", frames: framesInfo.slice(0, 6), steps},
      });
      return;
    }""",
    """    if (!ready.ok) {
      // 失败取证：截一张图 + 每帧 URL，便于判断是卡加载还是入口不对
      let shot = "";
      try {
        await chrome.debugger.attach({tabId}, "1.3");
        await chrome.debugger.sendCommand({tabId}, "Page.enable").catch(() => {});
        shot = await snapShot(config, {tabId}, "buyershow-publish-not-ready").catch(() => "");
      } catch { /* 截图失败不影响回执 */ }
      try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
      const frameUrls = await chrome.scripting.executeScript({
        target: {tabId},
        func: () => ({
          url: location.href,
          iframes: [...document.querySelectorAll("iframe")].map((node) => String(node.src || "").slice(0, 90)),
          readyState: document.readyState,
          modal: Boolean(document.querySelector("[class*='dialog'], [class*='Dialog'], [class*='modal']")),
        }),
      }).then((rows) => (rows || [])[0]?.result || {}).catch(() => ({}));
      await report(config, item.rpa_id, {
        state: "failed", error_type: "buyershow_publish_not_ready",
        message: (`种草发布页 60s 内没就绪：${(framesInfo[0] || {}).sample || ""}`).slice(0, 400),
        facts: {url, page: frameUrls, shot, frames: framesInfo.slice(0, 6), steps},
      });
      return;
    }""", "失败截图")

PATH.write_text(text, encoding="utf-8")
print("done")
