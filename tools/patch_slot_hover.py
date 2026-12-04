"""空坑位改成「CDP 真鼠标悬停 → 在下拉里点『视频上传』」。

运营实测：鼠标放到空坑位（⊕）上才会浮出「AI视频制作 / 视频上传」下拉，直接点坑位不会弹弹层。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

start_marker = "      const slotClick = await chrome.scripting.executeScript({"
end_marker = "      }).then((rows) => (rows || [])[0]?.result || {clicked: false}).catch(() => ({clicked: false}));"
start = text.index(start_marker)
end = text.index(end_marker, start) + len(end_marker)

new = '''      // 空坑位：鼠标悬停才浮出「AI视频制作 / 视频上传」下拉 → 必须 CDP 真鼠标 hover 再点菜单
      const slotHover = await chrome.scripting.executeScript({
        target: {tabId},
        func: () => {
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const slots = [...document.querySelectorAll(
            "[class*='ImageItem_imageItem'], [class*='material-image-item']")]
            .filter(visible)
            .filter((node) => {
              const box = node.getBoundingClientRect();
              return box.left > window.innerWidth * 0.4 && box.width >= 60 && box.height >= 60;
            })
            .map((node) => ({box: node.getBoundingClientRect(), cls: String(node.className || "")}))
            .sort((left, right) => left.box.left - right.box.left);
          const candidates = slots.map((row) => ({cls: row.cls.slice(0, 56),
            x: Math.round(row.box.left + row.box.width / 2),
            empty: /placeholder-src/.test(row.cls) && !/has-src/.test(row.cls)}));
          const empty = slots.find((row) => /placeholder-src/.test(row.cls) && !/has-src/.test(row.cls));
          if (!empty) return {ok: false, why: "右侧没找到空视频坑位", candidates};
          return {ok: true, candidates, cls: empty.cls.slice(0, 56),
            x: Math.round(empty.box.left + empty.box.width / 2),
            y: Math.round(empty.box.top + empty.box.height / 2)};
        },
      }).then((rows) => (rows || [])[0]?.result || {ok: false}).catch(() => ({ok: false}));
      let slotClick = {...slotHover, clicked: false};
      if (slotHover.ok) {
        try {
          await chrome.debugger.attach({tabId}, "1.3");
          const mouse = async (type, x, y, press) => {
            await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
              press ? {type, x, y, button: "left", clickCount: 1, buttons: 1}
                : {type, x, y, buttons: 0}).catch(() => {});
          };
          await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
          await mouse("mouseMoved", slotHover.x, slotHover.y);
          await new Promise((resolve) => setTimeout(resolve, 900));
          const menu = await chrome.scripting.executeScript({
            target: {tabId}, args: ["视频上传"],
            func: (label) => {
              const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
              const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
              const hits = [...document.querySelectorAll("li, [role='menuitem'], div, span, a, button")]
                .filter(visible).filter((node) => textOf(node) === label)
                .sort((left, right) => {
                  const a = left.getBoundingClientRect();
                  const b = right.getBoundingClientRect();
                  return a.width * a.height - b.width * b.height;
                });
              const node = hits[0];
              const menuTexts = [...document.querySelectorAll("li, [role='menuitem'], div, span")]
                .filter(visible).map((item2) => textOf(item2))
                .filter((item2) => item2 && item2.length <= 12 && /视频上传|AI视频|删除|替换|编辑/.test(item2))
                .slice(0, 8);
              if (!node) return {ok: false, why: "悬停后没出现「视频上传」", menu_texts: menuTexts};
              const box = node.getBoundingClientRect();
              return {ok: true, x: Math.round(box.left + box.width / 2),
                y: Math.round(box.top + box.height / 2),
                menu_cls: String(node.className || "").slice(0, 50), menu_texts: menuTexts};
            },
          }).then((rows) => (rows || [])[0]?.result || {ok: false}).catch(() => ({ok: false}));
          if (menu.ok) {
            await mouse("mouseMoved", menu.x, menu.y);
            await new Promise((resolve) => setTimeout(resolve, 200));
            await mouse("mousePressed", menu.x, menu.y, true);
            await new Promise((resolve) => setTimeout(resolve, 90));
            await mouse("mouseReleased", menu.x, menu.y, true);
            slotClick = {...slotClick, ...menu, clicked: true, via: "cdp-menu"};
          } else {
            slotClick = {...slotClick, ...menu, clicked: false};
          }
        } catch (error) {
          slotClick = {...slotClick, clicked: false,
            why: `调试器出错：${String(error.message || error).slice(0, 70)}`};
        } finally {
          try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
        }
      }'''

PATH.write_text(text[:start] + new + text[end:], encoding="utf-8")
print("ok")
