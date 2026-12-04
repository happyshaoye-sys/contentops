"""空坑位点选：整段替换 slotClick 的注入代码（按坑位容器判空，不再点遮罩层）。"""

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

new = '''      const slotClick = await chrome.scripting.executeScript({
        target: {tabId},
        func: () => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          // 坑位容器：右侧「商品视频」那一排；有视频的坑位里一定有 img/video/ImageItem，空坑位没有
          const slots = [...document.querySelectorAll(
            "[class*='multiMediaWrapper'], [class*='MultiMediaWrapper'], [class*='multiMedia'], [class*='MultiMedia']")]
            .filter(visible)
            .filter((node) => {
              const box = node.getBoundingClientRect();
              return box.left > window.innerWidth * 0.4 && box.width >= 40 && box.width <= 300
                && box.height >= 40 && box.height <= 300;
            })
            .map((node) => ({node, box: node.getBoundingClientRect()}))
            .sort((left, right) => left.box.width * left.box.height - right.box.width * right.box.height);
          const candidates = slots.slice(0, 10).map((row) => ({
            cls: String(row.node.className || "").slice(0, 50),
            w: Math.round(row.box.width), h: Math.round(row.box.height),
            x: Math.round(row.box.left + row.box.width / 2), y: Math.round(row.box.top + row.box.height / 2),
            filled: Boolean(row.node.querySelector("img, video, [class*='ImageItem'], [class*='imageItem']")),
            text: textOf(row.node).slice(0, 20)}));
          const empties = slots.filter((row) => !row.node.querySelector(
            "img, video, [class*='ImageItem'], [class*='imageItem']"));
          if (!empties.length) {
            return {clicked: false, why: "右侧没找到空视频坑位", candidates};
          }
          const holder = empties[0];
          const target = [...holder.node.querySelectorAll(
            "i, svg, [class*='add'], [class*='Add'], [class*='plus'], [class*='upload'], [class*='empty'], button")]
            .filter(visible)
            .filter((node) => {
              const box = node.getBoundingClientRect();
              return box.width >= 8 && box.height >= 8;
            })[0] || holder.node;
          const box = target === holder.node ? holder.box : target.getBoundingClientRect();
          const base = {bubbles: true, cancelable: true, composed: true,
            clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
          for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
            const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
            target.dispatchEvent(new EventType(type, base));
          }
          if (typeof target.click === "function") target.click();
          return {clicked: true, cls: String(target.className || "").slice(0, 46),
            holder: String(holder.node.className || "").slice(0, 50), candidates,
            x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2)};
        },
      }).then((rows) => (rows || [])[0]?.result || {clicked: false}).catch(() => ({clicked: false}));'''

PATH.write_text(text[:start] + new + text[end:], encoding="utf-8")
print("slot 点选已整段替换")
