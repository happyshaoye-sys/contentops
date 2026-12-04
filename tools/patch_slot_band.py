"""把「商品视频」那一行的结构整排 dump 出来（不点），用来认空坑位的真实类名。

行范围：以找到的槽位为锚（y ± 40），x 在右半屏，宽高 20~320 的全部元素，去掉重复。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old = """          const candidates = slots.slice(0, 10).map((row) => ({
            cls: String(row.node.className || "").slice(0, 50),
            w: Math.round(row.box.width), h: Math.round(row.box.height),
            x: Math.round(row.box.left + row.box.width / 2), y: Math.round(row.box.top + row.box.height / 2),
            filled: Boolean(row.node.querySelector("img, video, [class*='ImageItem'], [class*='imageItem']")),
            text: textOf(row.node).slice(0, 20)}));"""
new = """          const anchorY = slots.length ? (slots[0].box.top + slots[0].box.height / 2) : 0;
          const band = [...document.querySelectorAll("div, li, span, i, svg, img, button")]
            .filter(visible)
            .map((node) => ({node, box: node.getBoundingClientRect()}))
            .filter((row) => row.box.left > window.innerWidth * 0.4
              && row.box.width >= 20 && row.box.width <= 320
              && row.box.height >= 20 && row.box.height <= 320
              && (anchorY ? Math.abs(row.box.top + row.box.height / 2 - anchorY) < 60 : true))
            .filter((row) => /media|Media|material|Material|slot|Slot|add|Add|plus|upload|Upload|empty|Empty|ImageItem/i
              .test(String(row.node.className || "")))
            .slice(0, 24)
            .map((row) => ({
              tag: row.node.tagName.toLowerCase(),
              cls: String(row.node.className || "").slice(0, 56),
              w: Math.round(row.box.width), h: Math.round(row.box.height),
              x: Math.round(row.box.left + row.box.width / 2),
              filled: Boolean(row.node.querySelector("img, video, [class*='ImageItem'], [class*='imageItem']")),
              text: textOf(row.node).slice(0, 16)}));
          const candidates = band;"""
assert old in text, "candidates 锚点没找到"
text = text.replace(old, new, 1)
PATH.write_text(text, encoding="utf-8")
print("ok")
