"""补丁：弹层打开后先勾选「进入视频空间」切到自己的视频库，再搜索 + 选片；失败时留截图。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

# 1) 在轮询循环的第一次动作里先切「进入视频空间」
old = """      if ([6, 14, 22, 30, 38].includes(waited) && pickTries < 4) {
        pickTries += 1;"""
new = """      if (waited === 3) {
        // 弹层默认列的是推荐/公域视频，要勾上「进入视频空间」才是自己素材库的视频
        const enter = await chrome.scripting.executeScript({
          target: {tabId, allFrames: true},
          func: () => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
            const hit = [...document.querySelectorAll("div, span, label, li")]
              .filter(visible).filter((node) => textOf(node) === "进入视频空间")[0];
            if (!hit) {
              return {clicked: false, cards: document.querySelectorAll("[class*='videoItem']").length,
                at: location.href.slice(0, 40)};
            }
            const box = (hit.closest("label") || hit).getBoundingClientRect();
            const base = {bubbles: true, cancelable: true, composed: true,
              clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
            for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
              const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
              hit.dispatchEvent(new EventType(type, base));
            }
            if (typeof hit.click === "function") hit.click();
            const checkbox = hit.closest("label")?.querySelector('input[type="checkbox"]');
            if (checkbox && !checkbox.checked) checkbox.click();
            return {clicked: true, cards: document.querySelectorAll("[class*='videoItem']").length,
              at: location.href.slice(0, 40)};
          },
        }).catch(() => []);
        progress("切到视频空间", (enter || []).some((row) => row?.result?.clicked),
          JSON.stringify((enter || []).map((row) => row?.result || {}).slice(0, 2)).slice(0, 150));
      }
      if ([6, 14, 22, 30, 38].includes(waited) && pickTries < 4) {
        pickTries += 1;"""
if old in text:
    text = text.replace(old, new, 1)

# 2) 失败截图：snapShot 需要 debugger，attach 一下再拍
old2 = """    if (!(ready && ready.count)) {
      await snapShot(config, {tabId}, "attach-pick-failed").catch(() => "");
    }"""
new2 = """    if (!(ready && ready.count)) {
      let shotAttached = false;
      try {
        await chrome.debugger.attach({tabId}, "1.3");
        shotAttached = true;
        await chrome.debugger.sendCommand({tabId}, "Page.enable").catch(() => {});
      } catch { shotAttached = false; }
      if (shotAttached) {
        const saved = await snapShot(config, {tabId}, "attach-pick-failed").catch(() => "");
        try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
        if (saved) cardPick = {...(cardPick || {}), shot: saved};
      }
    }"""
if old2 in text:
    text = text.replace(old2, new2, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| enter space:", "进入视频空间" in text, "| shot:", "attach-pick-failed" in text)
