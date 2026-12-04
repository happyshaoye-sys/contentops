"""按用户给的实况改：勾选框只在 hover 时出现，位置在卡片缩略图右上角。

真鼠标流程：悬停卡片右上角 → 等勾选框显形 → 取勾选框实际矩形中心 → 点它 → 截图存证。
"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

start = text.index("    const pickByTrustedMouse = async () => {")
end = text.index("    for (let waited = 0; waited < 80; waited += 1) {")
old = text[start:end]

new = '''    const pickByTrustedMouse = async () => {
      const [frameOffset] = await chrome.scripting.executeScript({
        target: {tabId},
        func: () => {
          const frames = [...document.querySelectorAll("iframe")]
            .filter((node) => /video-selector/.test(node.src || ""));
          if (!frames.length) return null;
          frames.sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return b.width * b.height - a.width * a.height;
          });
          const frame = frames[0];
          const rect = frame.getBoundingClientRect();
          const innerWidth = frame.offsetWidth || rect.width || 1;
          return {x: Math.round(rect.left), y: Math.round(rect.top),
            scale: Number((rect.width / innerWidth).toFixed(3)) || 1};
        },
      }).catch(() => []);
      const base = (frameOffset || {}).result;
      if (!base) return {ok: false, why: "主帧里没找到弹层 iframe"};
      const scale = Number(base.scale || 1);
      // 找卡片 + 卡片的右上角（勾选框出现的位置）
      const locate = async () => {
        const [rows] = await chrome.scripting.executeScript({
          target: {tabId, allFrames: true}, args: [wantStem],
          func: (label) => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
            const holders = [...document.querySelectorAll(
              "[class*='card'], [class*='Card'], [class*='item'], [class*='Item']")]
              .filter(visible)
              .filter((node) => textOf(node).includes(label))
              .map((node) => ({node, box: node.getBoundingClientRect()}))
              .filter((row) => row.box.width >= 120 && row.box.height >= 120)
              .sort((left, right) => right.box.width * right.box.height - left.box.width * left.box.height);
            if (!holders.length) return null;
            const card = holders[0].node;
            const box = holders[0].box;
            // 缩略图矩形（点右上角热区用）
            const img = card.querySelector("img");
            const thumb = img ? img.getBoundingClientRect() : box;
            const checkbox = card.querySelector('input[type="checkbox"]')
              || card.querySelector('label[class*="checkbox"]');
            const boxRect = checkbox ? checkbox.getBoundingClientRect() : null;
            return {
              corner: {x: Math.round(thumb.right - 16), y: Math.round(thumb.top + 16)},
              checkbox: boxRect ? {x: Math.round(boxRect.left + boxRect.width / 2),
                y: Math.round(boxRect.top + boxRect.height / 2),
                w: Math.round(boxRect.width), h: Math.round(boxRect.height)} : null,
              thumb: {w: Math.round(thumb.width), h: Math.round(thumb.height)},
              at_corner: String((document.elementFromPoint(thumb.right - 16, thumb.top + 16) || {}).className || "").slice(0, 40),
            };
          },
        }).catch(() => []);
        return (rows || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}))
          .find((row) => row.corner) || null;
      };
      try {
        await chrome.debugger.attach({tabId}, "1.3");
        await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
        const mouse = async (type, x, y, click) => {
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
            click ? {type, x, y, button: "left", clickCount: 1} : {type, x, y}).catch(() => {});
        };
        const start = await locate();
        if (!start) {
          try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
          return {ok: false, why: "帧内没定位到卡片"};
        }
        // ① 悬停在缩略图右上角（勾选框就是在这里显形的）
        const hoverX = Math.round(base.x + start.corner.x * scale);
        const hoverY = Math.round(base.y + start.corner.y * scale);
        await mouse("mouseMoved", hoverX, hoverY, false);
        await new Promise((resolve) => setTimeout(resolve, 800));
        // ② 重新取勾选框（悬停后才有尺寸）
        const after = await locate();
        const target = after?.checkbox && after.checkbox.w > 4 ? after.checkbox : after?.corner || start.corner;
        const x = Math.round(base.x + target.x * scale);
        const y = Math.round(base.y + target.y * scale);
        // ③ 点勾选框
        await mouse("mouseMoved", x, y, false);
        await new Promise((resolve) => setTimeout(resolve, 150));
        await mouse("mousePressed", x, y, true);
        await new Promise((resolve) => setTimeout(resolve, 90));
        await mouse("mouseReleased", x, y, true);
        await chrome.debugger.detach({tabId}).catch(() => {});
        return {ok: true, x, y, scale, hover: {x: hoverX, y: hoverY},
          checkbox_before: start.checkbox, checkbox_after: after?.checkbox,
          at_corner: start.at_corner, thumb: start.thumb};
      } catch (error) {
        try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
        return {ok: false, why: String(error.message || error).slice(0, 90)};
      }
    };
'''
text = text[:start] + new + text[end:]
PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| len", len(old), "->", len(new))
