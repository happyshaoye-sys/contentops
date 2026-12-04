"""补丁：真鼠标点选改成「先悬停让勾选框出现 → 再点勾选框」三步走。

千牛这个弹层的卡片勾选框默认是隐藏的（hover 才显形），一次性 move+click 常常点空。
"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

start = text.index("    const pickByTrustedMouse = async () => {")
end = text.index("    for (let waited = 0; waited < 45; waited += 1) {")
old = text[start:end]

new = '''    const pickByTrustedMouse = async () => {
      const [frameOffset] = await chrome.scripting.executeScript({
        target: {tabId},
        func: () => {
          const frame = [...document.querySelectorAll("iframe")]
            .find((node) => /video-selector/.test(node.src || ""));
          if (!frame) return null;
          const rect = frame.getBoundingClientRect();
          return {x: Math.round(rect.left), y: Math.round(rect.top)};
        },
      }).catch(() => []);
      const base = (frameOffset || {}).result;
      if (!base) return {ok: false, why: "主帧里没找到弹层 iframe"};
      const pointOf = async (wantCheckbox) => {
        const [rows] = await chrome.scripting.executeScript({
          target: {tabId, allFrames: true}, args: [wantStem, Boolean(wantCheckbox)],
          func: (label, checkbox) => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
            const card = [...document.querySelectorAll("[class*='videoItem']")].filter(visible)
              .filter((node) => textOf(node).includes(label))[0];
            if (!card) return null;
            const target = checkbox
              ? (card.querySelector('input[type="checkbox"]') || card.querySelector('label[class*="checkbox"]') || card)
              : (card.querySelector("[class*='itemCover']") || card);
            const rect = target.getBoundingClientRect();
            return {x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2),
              w: Math.round(rect.width), h: Math.round(rect.height),
              at: document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2)?.className?.slice?.(0, 40) || ""};
          },
        }).catch(() => []);
        return (rows || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}))
          .find((row) => row.x !== undefined) || null;
      };
      try {
        await chrome.debugger.attach({tabId}, "1.3");
        await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
        const mouse = async (type, x, y, click) => {
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
            click ? {type, x, y, button: "left", clickCount: 1} : {type, x, y}).catch(() => {});
        };
        // ① 先把鼠标移到卡片封面上（触发 hover，勾选框才显形）
        const cover = await pointOf(false);
        if (!cover) {
          try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
          return {ok: false, why: "帧内没算到卡片位置"};
        }
        const coverX = Math.round(base.x + cover.x);
        const coverY = Math.round(base.y + cover.y);
        await mouse("mouseMoved", coverX, coverY, false);
        await new Promise((resolve) => setTimeout(resolve, 700));
        // ② 再取勾选框的位置（此时应该已显形）
        const box = await pointOf(true);
        const target = box && box.w > 4 ? box : cover;
        const x = Math.round(base.x + target.x);
        const y = Math.round(base.y + target.y);
        // ③ 真鼠标按下抬起
        await mouse("mouseMoved", x, y, false);
        await new Promise((resolve) => setTimeout(resolve, 120));
        await mouse("mousePressed", x, y, true);
        await new Promise((resolve) => setTimeout(resolve, 90));
        await mouse("mouseReleased", x, y, true);
        await chrome.debugger.detach({tabId}).catch(() => {});
        return {ok: true, x, y, boxed: Boolean(box && box.w > 4), cover: {x: coverX, y: coverY}};
      } catch (error) {
        try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
        return {ok: false, why: String(error.message || error).slice(0, 90)};
      }
    };
'''
text = text[:start] + new + text[end:]
PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| len", len(old), "->", len(new))
