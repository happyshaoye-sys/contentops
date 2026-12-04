"""幂等探测顺便把「视频格」里的控件也 dump 出来：看看已有视频时能不能自动替换/删除。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old = """        return {ok: media.length > 0, has_video: media.length > 0, media,
          cell_text: textOf(cell).slice(0, 40),
          cell_html: String(cell.innerHTML || "").replace(/\\s+/g, " ").slice(0, 400)};"""
new = """        const controls = [...cell.querySelectorAll("i, span, button, div, a")]
          .map((node) => {
            const box = node.getBoundingClientRect();
            return {tag: node.tagName.toLowerCase(),
              cls: String(node.className || "").slice(0, 42),
              title: String(node.getAttribute("title") || node.getAttribute("aria-label") || "").slice(0, 20),
              text: textOf(node).slice(0, 14),
              w: Math.round(box.width), h: Math.round(box.height),
              x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2)};
          })
          .filter((row) => row.w > 4 && row.h > 4)
          .filter((row) => /delete|remove|del\\b|trash|edit|replace|change|icon/i.test(row.cls)
            || /删除|替换|修改|更换|编辑/.test(row.title + row.text))
          .slice(0, 12);
        return {ok: media.length > 0, has_video: media.length > 0, media, controls,
          cell_text: textOf(cell).slice(0, 40),
          cell_html: String(cell.innerHTML || "").replace(/\\s+/g, " ").slice(0, 1200)};"""
assert old in text, "slot 锚点没找到"
text = text.replace(old, new, 1)
PATH.write_text(text, encoding="utf-8")
print("ok")
