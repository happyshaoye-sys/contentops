"""空坑位选择器修正：按「坑位容器」挑，别再挑到已有视频的遮罩层。

上次点中的是 `ImageItem_mask__tDpq6`（已有视频的遮罩），因为选择池把 ImageItem 的后代也算进去了。
现在：先找坑位容器（multiMediaWrapper / multiMedia），只保留「里面没有 img/video/ImageItem」的，
那就是空坑位；再点它内部的加号图标（没有就点容器本身）。
同时把候选结构 dump 进回执，便于下一轮定位。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

start = text.index("          const pool = [...document.querySelectorAll(")
end = text.index("          return {clicked: true, cls: String(node.className || \"\").slice(0, 46),", start)
old = text[start:end]

new = '''          const textOf2 = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const wrappers = [...document.querySelectorAll(
            "[class*='multiMediaWrapper'], [class*='MultiMediaWrapper'], [class*='multiMedia'], [class*='MultiMedia']")]
            .filter(visible)
            .filter((node) => {
              const box = node.getBoundingClientRect();
              return box.left > window.innerWidth * 0.4 && box.width >= 40 && box.width <= 300
                && box.height >= 40 && box.height <= 300;
            })
            .map((node) => ({node, box: node.getBoundingClientRect()}))
            .sort((left, right) => left.box.width * left.box.height - right.box.width * right.box.height);
          const dump = wrappers.slice(0, 10).map((row) => ({
            cls: String(row.node.className || "").slice(0, 50),
            w: Math.round(row.box.width), h: Math.round(row.box.height),
            x: Math.round(row.box.left + row.box.width / 2), y: Math.round(row.box.top + row.box.height / 2),
            filled: Boolean(row.node.querySelector("img, video, [class*='ImageItem'], [class*='imageItem']")),
            text: textOf2(row.node).slice(0, 20)}));
          const empties = wrappers.filter((row) => !row.node.querySelector(
            "img, video, [class*='ImageItem'], [class*='imageItem']"));
          if (!empties.length) {
            return {clicked: false, why: "右侧没找到空视频坑位", candidates: dump};
          }
          const holder = empties[0];
          // 空坑位里那个加号/上传图标才是可点的，没有就点容器
          const inner = [...holder.node.querySelectorAll("i, svg, [class*='add'], [class*='Add'], [class*='plus'], [class*='upload'], [class*='empty'], button")]
            .filter(visible)[0] || holder.node;
          const node = inner;
          const box = inner === holder.node ? holder.box : inner.getBoundingClientRect();
          const base = {bubbles: true, cancelable: true, composed: true,
            clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
          for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
            const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
            node.dispatchEvent(new EventType(type, base));
          }
          if (typeof node.click === "function") node.click();
'''
text = text[:start] + new + text[end:]

# 返回值也带上候选结构
text = text.replace('''          return {clicked: true, cls: String(node.className || "").slice(0, 46),
            x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2)};''',
                    '''          return {clicked: true, cls: String(node.className || "").slice(0, 46),
            holder: String(holder.node.className || "").slice(0, 50), candidates: dump,
            x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2)};''', 1)

PATH.write_text(text, encoding="utf-8")
print("ok")
