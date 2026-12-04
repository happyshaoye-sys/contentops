"""删除副本改用 CDP 真鼠标：合成 pointerover/mousemove 不触发 CSS :hover，
卡片底部那排图标（qn_delete_bold 等）一直是 0 尺寸，所以「点了但没点到」。

素材库页面在主帧里，坐标就是视口坐标，不用折算 iframe。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

start = text.index("      // 悬停让删除按钮显形，再点它")
end = text.index("      await new Promise((resolve) => setTimeout(resolve, 1200));\n      // 确认弹窗", start)

new = '''      // 悬停让删除图标显形（合成事件不行，必须 CDP 真鼠标），再点它
      const findDelete = async (x, y) => chrome.scripting.executeScript({
        target: {tabId}, args: [x, y, keepShorts],
        func: (cx, cy, keepList) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const hit = document.elementFromPoint(cx, cy);
          const card = hit ? hit.closest("[class*='card'], [class*='Card'], [class*='item'], [class*='Item']") : null;
          if (!card) return {ok: false, why: "坐标上没有卡片"};
          const text = textOf(card).slice(0, 60);
          if ((keepList || []).some((name) => text.includes(name))) {
            return {ok: false, why: `命中了保留项：${text}`};
          }
          const controls = [...card.querySelectorAll("i, span, button, [class*='icon'], [class*='Icon']")]
            .filter((child) => /delete|trash|remove/i.test(String(child.className || ""))
              || /删除/.test(String(child.getAttribute("aria-label") || ""))
              || /删除/.test(String(child.getAttribute("title") || "")));
          const node = controls[0];
          if (!node) return {ok: false, why: "卡片里找不到删除控件", text};
          const box = node.getBoundingClientRect();
          // 图标本身可能还是 0 尺寸（动画后才给宽高），就退回它父级的位置
          let rect = box;
          if (box.width < 4 || box.height < 4) {
            const parentBox = (node.parentElement || node).getBoundingClientRect();
            rect = parentBox;
          }
          return {ok: rect.width >= 2 && rect.height >= 2, text,
            cls: String(node.className || "").slice(0, 60),
            w: Math.round(rect.width), h: Math.round(rect.height),
            x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2)};
        },
      }).then((rows) => (rows || [])[0]?.result || {ok: false}).catch(() => ({ok: false}));
      let hovered = null;
      let clicked = null;
      try {
        await chrome.debugger.attach({tabId}, "1.3");
        const mouse = async (type, x, y, press) => {
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
            press ? {type, x, y, button: "left", clickCount: 1, buttons: 1}
              : {type, x, y, buttons: 0}).catch(() => {});
        };
        await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
        await mouse("mouseMoved", target.x, target.y);
        await new Promise((resolve) => setTimeout(resolve, 900));
        hovered = await findDelete(target.x, target.y);
        if (hovered.ok) {
          await mouse("mouseMoved", hovered.x, hovered.y);
          await new Promise((resolve) => setTimeout(resolve, 250));
          await mouse("mousePressed", hovered.x, hovered.y, true);
          await new Promise((resolve) => setTimeout(resolve, 90));
          await mouse("mouseReleased", hovered.x, hovered.y, true);
          clicked = {ok: true, x: hovered.x, y: hovered.y, cls: hovered.cls};
        } else {
          clicked = {ok: false, why: hovered.why};
        }
      } catch (error) {
        clicked = {ok: false, why: `调试器出错：${String(error.message || error).slice(0, 70)}`};
      } finally {
        try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
      }
      if (!clicked || !clicked.ok) {
        failed.push({card: target.text, hover: hovered, click: clicked});
        progress("删除副本", false, `${target.text.slice(0, 30)} → 没点到删除图标：${clicked?.why || "未知"}`.slice(0, 180));
        break;
      }
'''
PATH.write_text(text[:start] + new + text[end:], encoding="utf-8")
print("ok")
